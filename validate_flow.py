"""Google Flow renderer against a fake gflow. Isolated SQLite, real ffmpeg, no Google account and no Flow credits."""
import contextlib, io, itertools, json, os, stat, subprocess, tempfile, threading, urllib.error, urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
import checkpoints, fleet, flow_worker as fw, media, server

STUB = r'''#!/usr/bin/env python3
import json, os, subprocess, sys
a = sys.argv[1:]
open(os.environ['FAKE_LOG'], 'a').write(json.dumps(a) + '\n')
mode = open(os.environ['FAKE_MODE']).read().strip()
fail = lambda code, **e: (print(json.dumps({'status': 'fail', 'error': e})), sys.exit(code))
if a[:2] == ['auth', 'status']: sys.exit({'signedout': 1, 'renewable': 1, 'busy': 11}.get(mode, 0))
if a[:2] == ['auth', 'renew']:
    if mode == 'renewable': open(os.environ['FAKE_MODE'], 'w').write('ok')
    sys.exit(0 if mode == 'renewable' else 1)
if a[:2] == ['auth', 'login']: sys.exit(0)
opt = lambda k: a[a.index(k) + 1]
if a[0] == 'image' and mode == 'ok':
    subprocess.run(['ffmpeg', '-y', '-nostdin', '-loglevel', 'error', '-f', 'lavfi', '-i', 'testsrc=size=96x128', '-frames:v', '1', opt('--out-file')], check=True)
    print(json.dumps({'status': 'ok'})); sys.exit(0)
if a[0] == 'video' and (mode == 'cap' or opt('--max-credits') == '0'): fail(45, charged='no', next_action='fix_input', quoted=80, max_credits=int(opt('--max-credits')))
if mode == 'maybe': fail(9, charged='maybe', next_action='reconcile', detail='poll timed out')
if mode == 'auth': fail(3, charged='no', next_action='reauth', detail='session expired')
if mode == 'garbage': print('boom'); sys.exit(1)
if mode == 'transient-once':
    open(os.environ['FAKE_MODE'], 'w').write('ok'); fail(6, charged='no', next_action='retry', detail='network')
if a[1] == 'i2v': assert os.path.getsize(opt('--initial-frame')) > 0
if mode != 'nofile':
    subprocess.run(['ffmpeg', '-y', '-nostdin', '-loglevel', 'error', '-f', 'lavfi', '-i', 'testsrc=size=320x240:rate=24', '-f', 'lavfi', '-i', 'sine=frequency=440',
                    '-t', opt('--duration'), '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-shortest', opt('--out-file')], check=True)
print(json.dumps({'status': 'ok'}))
'''

def probe(path):
    out = subprocess.check_output(['ffprobe', '-v', 'error', '-show_entries', 'stream=codec_type:format=duration', '-of', 'json', str(path)])
    d = json.loads(out)
    return float(d['format']['duration']), {s['codec_type'] for s in d['streams']}

def run():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp); server.DATA = server.KEYS = root; server.setup()
        (root / 'worker-key').write_text('private-test')
        stub = root / 'gflow'; stub.write_text(STUB); stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
        os.environ.update(FAKE_LOG=str(root / 'calls.log'), FAKE_MODE=str(root / 'mode'))
        fw.BIN = str(stub); fw.CAP = 50; fw.RETRY_DELAY = 0; fw.MODEL = 'omni-1.2-flash'
        seq = itertools.count(1)   # creation order = FIFO order
        def mode(m): (root / 'mode').write_text(m); (root / 'calls.log').write_text('')
        def calls(): return [json.loads(l) for l in (root / 'calls.log').read_text().splitlines()]
        def add(jid, rd, shots, route='story', state='queued', prompt='海边的猫', precision='quantized', aspect=None):
            with server.db() as c:
                c.execute("INSERT INTO jobs(id,request,prompt,brief,shots,seconds,state,progress,message,created,updated,route,quality,precision,renderer,aspect) VALUES(?,?,?,?,?,?,?,0,'',?,?,?,'standard',?,?,?)",
                          (jid, 'req-' + jid, prompt, prompt, json.dumps(shots), sum(s['seconds'] for s in shots), state, next(seq), 1, route, precision, rd, aspect))
        def row(jid):
            with server.db() as c: return c.execute('SELECT * FROM jobs WHERE id=?', (jid,)).fetchone()
        shots = [{'seconds': 5, 'prompt': '-远景：海边'}, {'seconds': 5, 'prompt': '切镜', 'cut': True}, {'seconds': 5, 'prompt': '继续动作'}]

        # 1. API: nobody picks a renderer; the server routes. Images exist only on Flow; the owner's videos use Flow while its worker
        #    is signed in; visitors and continuations keep the GPU path; nothing about sign-in state is user-facing.
        http = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler); threading.Thread(target=http.serve_forever, daemon=True).start()
        base = 'http://127.0.0.1:%d/api/' % http.server_port
        with server.db() as c: c.execute('INSERT INTO sessions VALUES(?,?)', (server.digest('owner-token'), 2 ** 31))
        def api(path, body=None, owner=True, status=200, extra=None):
            h = {'Origin': server.ORIGIN, 'Content-Type': 'application/json', **({'Cookie': 'h3_sid=owner-token'} if owner else {'Cookie': 'h3_vid=' + 'a' * 64}), **(extra or {})}
            try: r = urllib.request.urlopen(urllib.request.Request(base + path, data=None if body is None else json.dumps(body).encode(), headers=h), timeout=10)
            except urllib.error.HTTPError as e: r = e
            data = r.read(); assert r.code == status, (path, r.code, status, data[:200]); return data
        req = lambda n, **k: {'prompt': '海边的猫', 'seconds': 15, 'request_id': 'flow-req-%014d' % n, **k}
        health = lambda: json.loads(urllib.request.urlopen(base + 'health', timeout=10).read())
        assert json.loads(api('state'))['flow'] == {'online': False, 'video': None, 'image': None} and health()['flow'] == 'off'
        assert json.loads(api('create', req(1)))['job']['renderer'] == 'h3'                  # no Flow worker: videos keep the GPU path
        api('create', req(2, kind='image', aspect='square'), status=503)                    # images have no GPU fallback
        fw.beat(); assert health()['flow'] == 'signed-out'
        api('create', req(3, kind='image', aspect='square'), status=503)                    # worker up but not signed in
        fw.set_auth(True); assert health()['flow'] == 'ok'
        st = json.loads(api('state'))['flow']
        assert st == {'online': True, 'video': 'Flow Omni 1.2 Flash', 'image': 'Flow Nano Banana 2.1'}, st
        assert json.loads(api('state', owner=False))['flow'] == st                          # model names only, no sign-in detail
        j = json.loads(api('create', req(4, renderer='h3')))['job']                         # a client-sent renderer is ignored
        assert j['renderer'] == 'flow' and 'queue_position' not in j and j['kind'] == 'video'
        assert json.loads(api('create', req(4, renderer='h3')))['job']['id'] == j['id']     # idempotent
        assert json.loads(api('create', req(5), owner=False))['job']['renderer'] == 'h3'    # a visitor never spends the owner's credits
        for n, who, aspect in ((6, True, 'portrait'), (7, False, 'square')):
            im = json.loads(api('create', req(n, kind='image', seconds=0, aspect=aspect), owner=who))['job']
            assert im['kind'] == 'image' and im['renderer'] == 'flow' and 'queue_position' not in im and im['aspect'] == aspect, im
        assert health()['flow'] == 'ok'
        with server.db() as c: c.execute('UPDATE flow_status SET seen=seen-500')
        assert health()['flow'] == 'offline' and json.loads(api('state'))['flow']['online'] is False
        api('create', req(8, kind='image', seconds=0), status=503)                          # a dead worker is not "online"
        assert json.loads(api('create', req(9)))['job']['renderer'] == 'h3'
        fw.beat()
        # An unfinished image job from the old GPU path is adopted by Flow on startup.
        add('legacyimg', None, [{'prompt': '旧', 'h3_prompt': 'old prompt', 'seconds': 0}], precision='image-bf16', aspect='landscape')
        server.setup(); assert row('legacyimg')['renderer'] == 'flow'

        # 2. Isolation: GPU workers never take a Flow job and Flow jobs never create GPU demand.
        with server.db() as c: c.execute("UPDATE jobs SET state='done'")
        add('flowjob1', 'flow', shots)
        add('gpuless-image', None, [{'prompt': 'x', 'h3_prompt': 'y', 'seconds': 0}], precision='image-bf16')   # legacy row, not even migrated
        claim = lambda: json.loads(urllib.request.urlopen(urllib.request.Request(base + 'worker/claim', data=json.dumps(dict(worker_id='w', gpu='A100')).encode(),
                        headers={'Authorization': 'Bearer private-test', 'Content-Type': 'application/json'}), timeout=10).read())
        assert claim()['job'] is None
        try: urllib.request.urlopen(urllib.request.Request(base + 'worker/claim', data=json.dumps(dict(worker_id='w', gpu='A100', precision='image-bf16')).encode(), headers={'Authorization': 'Bearer private-test', 'Content-Type': 'application/json'}), timeout=10); raise SystemExit('image GPU workers must be rejected')
        except urllib.error.HTTPError as e: assert e.code == 400
        with server.db() as c: c.execute("UPDATE jobs SET state='cancelled' WHERE id='gpuless-image'"); c.execute("UPDATE jobs SET state='cancelled' WHERE state='planning'")
        with server.db() as c:
            assert fleet.need(c, 10 ** 10) == [] and fleet.cluster_summary(c, 10 ** 10)['queued_jobs'] == 0
            c.execute("UPDATE jobs SET state='queued' WHERE id='gpuless-image'"); assert fleet.need(c, 10 ** 10) == [], 'image jobs never create GPU demand'; c.execute("UPDATE jobs SET state='cancelled' WHERE id='gpuless-image'")
        add('h3job2', 'h3', shots)
        assert claim()['job']['id'] == 'h3job2'
        with server.db() as c: c.execute("UPDATE jobs SET state='done' WHERE id='h3job2'")
        assert fw.claim()['id'] == 'flowjob1'
        with server.db() as c: c.execute("UPDATE jobs SET state='queued',lease=NULL,wid=NULL,tries=0 WHERE id='flowjob1'")

        # 3. Pipeline: capped clips, continuity frame only for the non-cut shot, stitched into media.py, served with Range.
        mode('ok'); job = fw.claim(); fw.process(job)
        a = calls(); assert [x[1] for x in a] == ['t2v', 't2v', 'i2v'], a
        for x in a:
            assert x[x.index('--max-credits') + 1] == '50' and x[x.index('--duration') + 1] == '5' and x[x.index('--aspect') + 1] == '16:9' and x[-2] == '--'
        assert a[0][-1] == '-远景：海边'    # a prompt that looks like an option stays a prompt
        r = row('flowjob1'); assert r['state'] == 'done' and r['media_sha'] and media.ready(root, r) and media.local(r) and not media.driveid(r)
        dur, kinds = probe(media.path(root, 'flowjob1')); assert abs(dur - 15) < 0.6 and kinds == {'video', 'audio'}, (dur, kinds)
        assert not (root / 'flow-scratch' / 'flowjob1').exists() and not list((root / 'media').glob('put-flow-*'))
        tok = server.watch_token('flowjob1')
        got = urllib.request.urlopen(base + 'media/flowjob1?token=' + tok, timeout=10); assert got.status == 200 and got.headers['Content-Type'] == 'video/mp4'
        part = urllib.request.urlopen(urllib.request.Request(base + 'media/flowjob1?token=' + tok, headers={'Range': 'bytes=0-99'}), timeout=10); assert part.status == 206 and len(part.read()) == 100
        shown = {x['id']: x for x in json.loads(api('state'))['jobs']}['flowjob1']; assert shown['media_ready'] is True and shown['renderer'] == 'flow' and shown['state'] == 'done'

        # 4. A shot that may already be billed is never re-run; finished shots are never re-billed on resume.
        add('flowjob3', 'flow', shots, route='continuous'); mode('maybe'); job = fw.claim(); fw.work(job)
        assert len(calls()) == 1 and row('flowjob3')['state'] == 'failed' and 'maybe' in row('flowjob3')['message']
        with server.db() as c: c.execute("UPDATE jobs SET state='queued' WHERE id='flowjob3'")
        mode('ok'); fw.work(fw.claim())
        assert row('flowjob3')['state'] == 'done'
        add('flowjob4', 'flow', shots); mode('ok'); fw.work(fw.claim()); assert len(calls()) == 3
        with server.db() as c: c.execute("UPDATE jobs SET state='queued',media_sha=NULL WHERE id='flowjob4'")
        media.path(root, 'flowjob4').unlink(); (root / 'calls.log').write_text(''); fw.work(fw.claim())
        assert calls() == [] and row('flowjob4')['state'] == 'done' and media.ready(root, row('flowjob4')), 'resume must not call gflow again'
        # shot 0 survived an earlier crash: only the missing shots are rendered
        add('flowjob5', 'flow', shots); mode('ok'); job = fw.claim()
        out = root / 'seed.mp4'; subprocess.run(['ffmpeg', '-y', '-nostdin', '-loglevel', 'error', '-f', 'lavfi', '-i', 'testsrc=size=320x240:rate=24', '-f', 'lavfi', '-i', 'sine', '-t', '5', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-shortest', str(out)], check=True)
        fw.keep(job, 0, out); (root / 'calls.log').write_text(''); fw.work(job)
        assert [x[1] for x in calls()] == ['t2v', 'i2v'] and row('flowjob5')['state'] == 'done'

        # 5. Failure handling.
        add('flowjob6', 'flow', shots); mode('transient-once'); fw.work(fw.claim())
        assert row('flowjob6')['state'] == 'done' and len(calls()) == 4, 'one charged:no retry, then 3 clips'
        add('flowjob7', 'flow', shots); mode('auth'); fw.work(fw.claim())
        r = row('flowjob7'); assert r['state'] == 'queued' and r['lease'] is None and len(calls()) == 1
        with server.db() as c: assert c.execute('SELECT auth FROM flow_status').fetchone()[0] == 0   # sign-in lost: requeued, worker stops claiming
        fw.set_auth(True)
        with server.db() as c: c.execute("UPDATE jobs SET state='cancelled' WHERE id='flowjob7'")   # keep the FIFO queue clear for the next case
        add('flowjob8', 'flow', shots); mode('cap'); fw.work(fw.claim()); r = row('flowjob8')
        assert r['state'] == 'failed' and '80' in r['message'] and '50' in r['message'] and len(calls()) == 1, (r['state'], r['message'], calls())
        for m in ('garbage', 'nofile'):
            jid = 'flowjob9' if m == 'garbage' else 'flowjob0'; add(jid, 'flow', shots); mode(m); fw.work(fw.claim())
            assert row(jid)['state'] == 'failed' and len(calls()) == 1, m           # unknown outcome counts as maybe billed: no retry
        fw.CAP = 0; add('flowjobA', 'flow', shots); mode('ok'); fw.work(fw.claim())
        assert row('flowjobA')['state'] == 'failed' and calls() == [], 'no cap configured: gflow must not even start'; fw.CAP = 50
        with server.db() as c: c.execute("UPDATE jobs SET state='queued',tries=4 WHERE id='flowjob7'")
        assert fw.claim() is None and row('flowjob7')['state'] == 'failed', 'crash loops stop instead of re-billing'
        add('flowjobB', 'flow', shots); job = fw.claim()
        with server.db() as c: c.execute("UPDATE jobs SET lease='someone-else' WHERE id='flowjobB'")
        try: fw.beat(job); raise SystemExit('lease loss undetected')
        except fw.LeaseLost: pass

        # 5b. Images: Nano Banana via gflow t2i (no credit cap flag exists or is sent), the director's English prompt, per-canvas ratio,
        #     served as PNG, and ahead of queued videos (gflow's profile lock allows one generation at a time).
        shotv = [{'seconds': 0, 'prompt': '中文描述', 'h3_prompt': 'A detailed English visual prompt'}]
        add('vidwait', 'flow', shots)
        for jid, asp in (('img1', 'square'), ('img2', 'landscape'), ('img3', 'portrait')): add(jid, 'flow', shotv, precision='image-bf16', aspect=asp)
        mode('ok')
        for jid, ratio in (('img1', '1:1'), ('img2', '4:3'), ('img3', '3:4')):
            job = fw.claim(); assert job['id'] == jid and row(jid)['gpu'] == 'Flow Nano Banana 2.1', (job['id'], jid)
            fw.work(job); x = calls()[-1]
            assert x[:2] == ['image', 't2i'] and x[x.index('--model') + 1] == 'nano2.1' and x[x.index('--aspect') + 1] == ratio and x[-2:] == ['--', 'A detailed English visual prompt'], x
            assert '--max-credits' not in x and x[x.index('-n') + 1] == '1' and x[x.index('--profile') + 1] == 'studio'
            r = row(jid); assert r['state'] == 'done' and media.ready(root, r) and media.local(r) and media.path(root, jid, True).suffix == '.png'
        png = urllib.request.urlopen(base + 'media/img1?token=' + server.watch_token('img1'), timeout=10)
        assert png.status == 200 and png.headers['Content-Type'] == 'image/png' and png.read(8) == b'\x89PNG\r\n\x1a\n'
        shown = {x['id']: x for x in json.loads(api('state'))['jobs']}['img1']; assert shown['kind'] == 'image' and shown['media_ready'] is True and shown['renderer'] == 'flow'
        assert not list((root / 'media').glob('put-flow-*')) and not (root / 'flow-scratch' / 'img1').exists()
        assert fw.claim()['id'] == 'vidwait'
        with server.db() as c: c.execute("UPDATE jobs SET state='cancelled' WHERE id='vidwait'")
        add('img4', 'flow', shotv, precision='image-bf16', aspect='square'); mode('maybe'); fw.work(fw.claim())
        assert row('img4')['state'] == 'failed' and len(calls()) == 1, 'an image whose billing is unknown is not re-run either'

        # 5c. Session upkeep is automatic: probe, renew when due or failing (rate-limited), never a verdict while the profile is in use.
        L = lambda: [x[:2] for x in calls()]
        mode('renewable'); fw.renewed = float('-inf'); assert fw.check_auth() is True
        assert L() == [['auth', 'status'], ['auth', 'renew'], ['auth', 'status']] and health()['flow'] == 'ok' and calls()[1][-2:] == ['--profile', 'studio']
        (root / 'calls.log').write_text(''); assert fw.check_auth() is True and L() == [['auth', 'status']], 'healthy session: no renew until due'
        mode('signedout'); fw.renewed = float('-inf'); assert fw.check_auth() is False and health()['flow'] == 'signed-out' and L().count(['auth', 'renew']) == 1
        (root / 'calls.log').write_text(''); assert fw.check_auth() is False and L() == [['auth', 'status']], 'failing session: renew retries are rate-limited'
        mode('busy'); assert fw.check_auth() is None and health()['flow'] == 'signed-out'
        mode('ok'); assert fw.check_auth() is True and health()['flow'] == 'ok'

        # 5d. The one human step: login opens the real sign-in flow (Playwright's bundled Chromium) for the stored profile, then verifies it.
        (root / 'calls.log').write_text(''); fw.HOME = str(root / 'flow-home'); geteuid, os.geteuid = os.geteuid, lambda: 1000
        try: fw.login(); raise SystemExit('login must exit')
        except SystemExit as e: assert e.code == 0
        finally: os.geteuid = geteuid
        assert calls()[0] == ['auth', 'login', '--browser', 'internal', '--profile', 'studio'] and L() == [['auth', 'login'], ['auth', 'status']]

        # 6. Quote-only is free by construction; clip lengths follow the model.
        mode('ok'); buf = io.StringIO()
        with contextlib.redirect_stdout(buf): fw.quote(8)
        assert 'quote: 80 credits' in buf.getvalue() and calls()[-1][calls()[-1].index('--max-credits') + 1] == '0', buf.getvalue()
        assert [fw.clip_len(x) for x in (1, 5, 9, 15, 20)] == [3, 5, 9, 15, 15]
        fw.MODEL = 'veo-lite'; assert [fw.clip_len(x) for x in (1, 5, 10, 15)] == [4, 6, 8, 8]; fw.MODEL = 'omni-1.2-flash'
        http.shutdown()
    print('PASS server-side routing (no picker), Flow images + videos isolated from GPU, capped clips, continuity, resume without re-billing, no retry when billing is unknown, session renew/health, media served by media.py')

if __name__ == '__main__':
    run()
