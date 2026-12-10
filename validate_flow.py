"""Google Flow renderer against a fake gflow. Isolated SQLite, real ffmpeg, no Google account and no Flow credits."""
import base64, contextlib, io, itertools, json, os, sqlite3, stat, subprocess, tempfile, threading, urllib.error, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import checkpoints, director, fleet, flow_worker as fw, imgapi, media, refs, server
from unittest.mock import patch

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
if a[:2] == ['credits', 'user']:
    if mode == 'busy': sys.exit(11)
    if mode == 'credits-plain':
        if '--json' in a: fail(31, charged='no', detail='redirect')
        print('Profile: studio\nCredits: 24,451'); sys.exit(0)
    if mode == 'credits-fail': fail(31, charged='no', detail='offline')
    print(json.dumps({'status': 'ok', 'credits': 24451})); sys.exit(0)
opt = lambda k: a[a.index(k) + 1]
if a[0] == 'image' and mode in ('ok', 'jpg', 'jpeg'):
    from pathlib import Path
    output = Path(opt('--out-file'))
    if mode != 'ok': output = output.with_suffix('.' + mode)
    subprocess.run(['ffmpeg', '-y', '-nostdin', '-loglevel', 'error', '-f', 'lavfi', '-i', 'testsrc=size=96x128', '-frames:v', '1', str(output)], check=True)
    print(json.dumps({'status': 'ok'})); sys.exit(0)
if a[0] == 'video':
    assert os.path.samefile(opt('--out-dir'), os.path.dirname(opt('--out-file')))
    if mode.startswith('delivery-'):
        fail(6, type='https://gflow-cli.dev/errors/media-download', charged='yes', next_action='reconcile', operation_id='11111111-1111-4111-8111-111111111111')
if a[:2] == ['data', 'download']:
    if mode == 'delivery-error': fail(6, charged='no', next_action='retry')
    assert a[2] == '11111111-1111-4111-8111-111111111111'
    target = os.path.join(opt('--out'), a[2] + '.mp4')
    subprocess.run(['ffmpeg','-y','-nostdin','-loglevel','error','-f','lavfi','-i','color=size=320x240:rate=24','-t','5','-c:v','libx264',target],check=True)
    sys.exit(0)
if a[0] == 'video' and (mode == 'cap' or opt('--max-credits') == '0'): fail(45, charged='no', next_action='fix_input', quoted=80, max_credits=int(opt('--max-credits')))
if mode == 'terminal':
    print(json.dumps(dict(status='fail', succeeded=False, generation_status='MEDIA_GENERATION_STATUS_FAILED',failure_reasons=['INTERNAL_ERROR'],charged='maybe', next_action='reconcile')));sys.exit(1)
if mode == 'migrated-i2v-4' and a[0] == 'video' and a[1] == 'i2v':
    print(json.dumps(dict(status='fail', succeeded=False, generation_status='MEDIA_GENERATION_STATUS_FAILED',failure_reasons=[],error_message='migrated host reported status 4',charged='maybe', next_action='reconcile')));sys.exit(1)
if mode == 'policy': fail(4, type='https://gflow-cli.dev/errors/content-policy', charged='maybe', next_action='fix_input')
if mode == 'maybe': fail(9, charged='maybe', next_action='reconcile', detail='poll timed out')
if mode == 'auth': fail(3, charged='no', next_action='reauth', detail='session expired')
if mode == 'waf': fail(10, charged='no', next_action='wait', detail='Flow refused 2 submit attempts: PUBLIC_ERROR_UNUSUAL_ACTIVITY')
if mode == 'exit27': fail(27, charged='no', next_action='fix_input', detail='migrated host: upload-terms dialog opened')
if mode == 'exit37': fail(37, charged='no', next_action='fix_input', detail='migrated host: insufficient-credits warning')
if mode == 'garbage': print('boom'); sys.exit(1)
if mode == 'transient-once':
    open(os.environ['FAKE_MODE'], 'w').write('ok'); fail(6, charged='no', next_action='retry', detail='network')
if a[1] == 'i2v': assert os.path.getsize(opt('--initial-frame')) > 0
if a[1] in ('r2v', 'i2i'): assert all(os.path.getsize(a[i + 1]) > 0 for i, x in enumerate(a) if x == '--ref') and '--ref' in a
if mode != 'nofile':
    subprocess.run(['ffmpeg', '-y', '-nostdin', '-loglevel', 'error', '-f', 'lavfi', '-i', 'testsrc=size=320x240:rate=24', '-f', 'lavfi', '-i', 'sine=frequency=440',
                    '-t', opt('--duration'), '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-shortest', opt('--out-file')], check=True)
print(json.dumps({'status': 'ok'}))
'''

# This test runs as root on the production host: it must never read, use or spend the real API keys, nor reach the real endpoints.
for _n in imgapi.SECRETS: os.environ.pop(_n, None)
imgapi.GEMINI_ENV = imgapi.OPENAI_ENV = imgapi.VERTEX_KEYS_DIR = imgapi.VERTEX_SA_FILE = '/nonexistent'
imgapi.GEMINI_BASE = imgapi.OPENAI_BASE = imgapi.VERTEX_BASE = imgapi.VERTEX_TOKEN_URL = 'http://127.0.0.1:9'   # a closed port; section 10 points them at a local fake
imgapi._vertex_tok.update(token='', exp=0.0, src='')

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
        fw.BIN = str(stub); fw.CAP = 50; fw.RETRY_DELAY = 0; fw.VIDEO_API_RPM = 0; fw.MODEL = 'omni-1.2-flash'
        seq = itertools.count(1)   # creation order = FIFO order
        def mode(m): (root / 'mode').write_text(m); (root / 'calls.log').write_text('')
        def calls(): return [json.loads(l) for l in (root / 'calls.log').read_text().splitlines()]
        def add(jid, rd, shots, route='story', state='queued', prompt='海边的猫', precision='quantized', aspect=None):
            with server.db() as c:
                c.execute("INSERT INTO jobs(id,request,prompt,brief,shots,seconds,state,progress,message,created,updated,route,quality,precision,renderer,aspect) VALUES(?,?,?,?,?,?,?,0,'',?,?,?,'standard',?,?,?)",
                          (jid, 'req-' + jid, prompt, prompt, json.dumps(shots), sum(s['seconds'] for s in shots), state, next(seq), 1, route, precision, rd, aspect))
        def colset(jid, **kv):
            with server.db() as c: c.execute('UPDATE jobs SET ' + ','.join(k + '=?' for k in kv) + ' WHERE id=?', (*kv.values(), jid))
        def row(jid):
            with server.db() as c: return c.execute('SELECT * FROM jobs WHERE id=?', (jid,)).fetchone()
        def expire_flow(c=None):
            if c is None:
                with server.db() as c2: c2.execute('UPDATE flow_status SET seen=seen-500')
            else: c.execute('UPDATE flow_status SET seen=seen-500')
            (root / '.flow-heartbeat.json').unlink(missing_ok=True)
        shots = [{'seconds': 5, 'prompt': '-远景：海边'}, {'seconds': 5, 'prompt': '切镜', 'cut': True}, {'seconds': 5, 'prompt': '继续动作'}]

        # 1. API: default engine='auto' routes video Flow -> Gemini API -> H3 GPU for all users (no login required),
        #    and users can explicitly choose engine ('auto'/'flow'/'api'/'h3' for video; 'auto'/'flow'/'gemini'/'openai' for image).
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
        assert json.loads(api('state'))['flow'] == {'online': False, 'video_api': False, 'image_gemini': False, 'image_openai': False, 'credits': None, 'credits_seen': None, 'accounts': [], 'video': None, 'image': None} and health()['flow'] == 'off'
        j1 = json.loads(api('create', req(1)))['job']
        assert j1['renderer'] == 'h3' and j1['engine'] == 'auto' and 'Flow 未启用' in j1['note'] and '改用 H3 GPU' in j1['note'], j1
        for bad in (5, 12, 125, 0): api('create', req(20 + bad, seconds=bad), status=400)  # 10..120 s in 5 s steps only
        for ok in (10, 120): api('create', req(30 + ok, seconds=ok))
        api('create', req(2, kind='image', aspect='square'), status=503)                    # no worker at all: nothing could make the image
        fw.beat(); assert health()['flow'] == 'signed-out'
        api('create', req(3, kind='image', aspect='square'), owner=False, status=503)       # signed out and no image API keys configured
        api('create', req(3, kind='image', aspect='square'), status=503)
        fw.set_auth(True); assert health()['flow'] == 'ok'
        st = json.loads(api('state'))['flow']
        assert st == {'online': True, 'video_api': False, 'image_gemini': False, 'image_openai': False, 'credits': None, 'credits_seen': None, 'accounts': [], 'video': 'Flow Omni 1.2 Flash', 'image': 'Flow Nano Banana 2.1'}, st
        assert json.loads(api('state', owner=False))['flow'] == st
        # Explicit engine picker works; unknown engine rejected with 400.
        api('create', req(39, engine='bogus'), status=400)
        api('create', req(40, kind='image', seconds=0, engine='h3'), status=400)
        j = json.loads(api('create', req(4, engine='h3')))['job']
        assert j['renderer'] == 'h3' and j['engine'] == 'h3' and j['note'] == '' and j['kind'] == 'video', j
        assert json.loads(api('create', req(4, engine='h3')))['job']['id'] == j['id']     # idempotent
        api('create', req(4, engine='flow'), status=409)                                   # same request_id with different engine rejected
        # Anonymous (no-login) visitor defaults to Flow when Flow is online!
        v = json.loads(api('create', req(5), owner=False))['job']
        assert v['renderer'] == 'flow' and v['engine'] == 'auto' and v['note'] == '', v
        v_flow = json.loads(api('create', req(15, engine='flow'), owner=False))['job']
        assert v_flow['renderer'] == 'flow' and v_flow['engine'] == 'flow', v_flow
        api('create', req(16, engine='api'), owner=False, status=503)                      # Gemini video API not configured yet
        for n, who, aspect in ((6, True, 'portrait'), (7, False, 'square')):
            im = json.loads(api('create', req(n, kind='image', seconds=0, aspect=aspect), owner=who))['job']
            assert im['kind'] == 'image' and im['renderer'] == 'flow' and im['engine'] == 'auto' and 'queue_position' not in im and im['aspect'] == aspect, im
        assert health()['flow'] == 'ok'
        expire_flow()
        assert health()['flow'] == 'offline' and json.loads(api('state'))['flow']['online'] is False
        api('create', req(8, kind='image', seconds=0), status=503)                          # a dead worker is not "online"
        api('create', req(18, engine='flow'), status=503)                                   # explicit flow refuses when offline
        j9 = json.loads(api('create', req(9)))['job']; assert j9['renderer'] == 'h3' and 'Flow 未响应' in j9['note'], j9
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
            assert not fleet.device_compatible_with_pending(c, fleet.device('w'), server.now()), 'a queued Flow job is not work a GPU device can serve'
        add('h3job2', 'h3', shots)
        assert claim()['job']['id'] == 'h3job2'
        with server.db() as c: c.execute("UPDATE jobs SET state='done' WHERE id='h3job2'")
        assert server.jobrow(row('flowjob1'))['credits'] == 45 and server.jobrow(row('h3job2'))['credits'] == 0   # 3 x 5 s at 3 credits/s; GPU jobs cost no Flow credits
        assert fw.claim()['id'] == 'flowjob1'
        with server.db() as c: c.execute("UPDATE jobs SET state='queued',lease=NULL,wid=NULL,tries=0 WHERE id='flowjob1'")
        # Flow went down while jobs were queued: after FLOW_WAIT only the stale Flow *videos* move to the GPU, one job at a time, with a note.
        add('stalevid', 'flow', shots); add('freshvid', 'flow', shots); add('stalepic', 'flow', [{'prompt': 'x', 'h3_prompt': 'y', 'seconds': 0}], precision='image-bf16')
        with server.db() as c:
            c.execute("UPDATE jobs SET updated=? WHERE id IN ('stalevid','stalepic')", (server.now() - server.FLOW_WAIT - 5,)); c.execute("UPDATE jobs SET updated=? WHERE id='freshvid'", (server.now(),))
            server.cleanup(c)
        assert row('stalevid')['renderer'] == 'flow', 'Flow is still online here'
        with server.db() as c:
            c.execute('UPDATE flow_status SET auth=0'); server.cleanup(c)
        sv = row('stalevid'); assert sv['renderer'] == 'h3' and 'Flow 未登录' in sv['note'] and sv['state'] == 'queued', dict(sv)
        assert row('freshvid')['renderer'] == 'flow' and row('stalepic')['renderer'] == 'flow', 'only stale videos move; images have no other renderer'
        fw.set_auth(True)
        with server.db() as c: c.execute("UPDATE jobs SET state='cancelled' WHERE id IN ('stalevid','freshvid','stalepic')")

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

        for mode_name, expected in [('delivery-ok', 'done'), ('delivery-error', 'failed')]:
            add(mode_name, 'flow', shots[:1]); mode(mode_name); fw.work(fw.claim())
            recovered = row(mode_name)
            assert recovered['state'] == expected and recovered['renderer'] == 'flow', dict(recovered)
            assert [args[:2] for args in calls()] == [['video', 't2v'], ['data', 'download']]
            if expected == 'done':
                assert media.ready(root, recovered)
            else:
                assert '11111111-1111-4111-8111-111111111111' in recovered['message']

        # 4. A shot that may already be billed is never re-run; finished shots are never re-billed on resume.
        add('flowjob3', 'flow', shots, route='continuous'); mode('maybe'); job = fw.claim(); fw.work(job)
        r3 = row('flowjob3'); assert len(calls()) == 1 and r3['renderer'] == 'flow' and r3['state'] == 'failed' and 'maybe' in r3['message'], dict(r3)
        with server.db() as c: c.execute("UPDATE jobs SET state='queued',renderer='flow' WHERE id='flowjob3'")   # a crash/resume on Flow itself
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
        r = row('flowjob7'); assert r['state'] == 'queued' and r['renderer'] == 'h3' and r['lease'] is None and len(calls()) == 1 and '登录已失效' in r['note'], dict(r)
        assert r['tries'] == 0 and r['gpu'] is None, 'a fallback starts the GPU path clean'
        with server.db() as c: assert c.execute('SELECT auth FROM flow_status').fetchone()[0] == 0   # sign-in lost: requeued, worker stops claiming
        fw.set_auth(True)
        with server.db() as c: c.execute("UPDATE jobs SET state='cancelled' WHERE id='flowjob7'")   # keep the FIFO queue clear for the next case
        add('flowjob8', 'flow', shots); mode('cap'); fw.work(fw.claim()); r = row('flowjob8')
        assert r['renderer'] == 'h3' and r['state'] == 'queued' and '80' in r['note'] and '50' in r['note'] and len(calls()) == 1, (dict(r), calls())
        for m in ('garbage', 'nofile'):
            jid = 'flowjob9' if m == 'garbage' else 'flowjob0'; add(jid, 'flow', shots); mode(m); fw.work(fw.claim())
            assert row(jid)['renderer'] == 'flow' and row(jid)['state'] == 'failed' and len(calls()) == 1, m   # unknown outcome counts as maybe billed: no retry on Flow, GPU takes the job
        fw.CAP = 0; add('flowjobA', 'flow', shots); mode('ok'); fw.work(fw.claim())
        assert row('flowjobA')['renderer'] == 'h3' and calls() == [], 'no cap configured: gflow must not even start'; fw.CAP = 50
        with server.db() as c: c.execute("UPDATE jobs SET state='queued',tries=4,renderer='flow' WHERE id='flowjob7'")
        assert fw.claim() is None and row('flowjob7')['renderer'] == 'h3' and row('flowjob7')['state'] == 'queued', 'crash loops stop re-billing Flow and go to the GPU'
        # SIGTERM in the middle of a job: it ends 'failed' (never left running to be re-run and re-billed) and the worker still exits
        add('flowjobS', 'flow', shots); job = fw.claim(); real_run = fw.run
        def term(*a, **k): raise SystemExit(0)
        fw.run = term
        try: fw.work(job); raise AssertionError('SIGTERM must keep unwinding')
        except SystemExit: pass
        finally: fw.run = real_run
        r = row('flowjobS'); assert r['renderer'] == 'h3' and r['state'] == 'queued' and r['lease'] is None and 'Flow 服务重启' in r['note'], dict(r)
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
            mode({'img1': 'ok', 'img2': 'jpg', 'img3': 'jpeg'}[jid])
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
        assert fw.check_credits() == 24451 and json.loads(api('state'))['flow']['credits'] == 24451
        mode('credits-plain'); assert fw.check_credits() == 24451
        mode('credits-fail'); assert fw.check_credits() is None and json.loads(api('state'))['flow']['credits'] == 24451, 'failed credit read preserves last known balance'
        mode('busy'); assert fw.check_credits() is None
        mode('ok')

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
        # 7. Director: 10 s .. 2 min, split into Flow segments of 10 or 15 s, cheapest first, with continuity rules.
        assert director.ALLOWED_SECONDS == tuple(range(10, 125, 5)) and 125 not in director.ALLOWED_SECONDS
        for total in director.ALLOWED_SECONDS:
            sp = director.flow_split(total); assert sum(sp) == total and set(sp) <= {10, 15} and sp.count(15) == total % 10 // 5 and len(sp) <= 12, (total, sp)
        assert [director.flow_credits(x) for x in (10, 15)] == [30, 60] and sum(map(director.flow_credits, director.flow_split(120))) == 360
        def entry(sec, cut=False):
            return f"{'[CUT]' if cut else ''}{sec}|男人在雨中的街道上走着|||A man walks down a rainy street, same grey coat, neon light.|||Steady rain and traffic hum.|||Slow piano, same tempo."
        def plan_with(total, seconds, renderer='flow', cut=False):
            raw = json.dumps(['story', 'hd'] + [entry(x, cut=cut and i > 0) for i, x in enumerate(seconds)], ensure_ascii=False); seen = []
            with patch('director.generate', side_effect=lambda *a: (seen.append(a[2]), raw)[1]):
                return director.plan({'prompt': '雨夜街头', 'seconds': total, 'renderer': renderer}, root, server.fail, None), seen
        out, seen = plan_with(25, [10, 15], cut=True)
        assert [x['seconds'] for x in out['shots']] == [10, 15] and not any(x.get('cut') for x in out['shots']), 'Flow plans never contain a hard cut'
        rules = seen[0]['systemInstruction']['parts'][0]['text']
        assert '不要使用 [CUT]' in rules and '10 或 15' in rules and '末帧' in rules and '外貌' in rules and '同一首配乐' in rules, 'continuity rules reach the model'
        assert json.loads(seen[0]['contents'][0]['parts'][0]['text'])['参考时长'] == [10, 15]
        out, seen = plan_with(25, [12, 13]); assert [x['seconds'] for x in out['shots']] == [10, 15] and len(seen) == 2, 'lengths repaired to 10/15 after one retry'
        try: plan_with(30, [5] * 6); raise AssertionError('unfixable lengths must not be accepted')
        except server.Problem as e: assert e.code == 502
        out, seen = plan_with(10, [10], renderer='h3'); assert 'FLOW' not in json.dumps(seen[0]) and '不要使用 [CUT]' not in seen[0]['systemInstruction']['parts'][0]['text']
        out, _ = plan_with(25, [12, 13], renderer='h3', cut=True); assert [x['seconds'] for x in out['shots']] == [12, 13] and out['shots'][1].get('cut'), 'GPU plans keep their own rules'

        # 8. Seamless joins are an acceptance criterion: every join of the final video is checked, and a jump is reported, not hidden.
        ff = lambda *a: subprocess.run(['ffmpeg', '-y', '-nostdin', '-loglevel', 'error', *a], check=True)
        enc = ['-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-c:a', 'aac']
        ff('-f', 'lavfi', '-i', 'testsrc2=size=320x240:rate=24', '-f', 'lavfi', '-i', 'sine=frequency=440', *enc, '-t', '9', str(root / 'base.mp4'))
        d1 = 1 / 24
        def piece(name, ss, t): ff('-ss', f'{ss:.4f}', '-i', str(root / 'base.mp4'), '-t', f'{t:.4f}', *enc, str(root / name))
        piece('s1.mp4', 0, 3); piece('s2.mp4', 3 - d1, 3 + d1); piece('s3.mp4', 6 - d1, 3 + d1)   # s2, s3 open with a copy of the previous last frame, like i2v
        ff('-f', 'lavfi', '-i', 'mandelbrot=size=320x240:rate=24', '-f', 'lavfi', '-i', 'sine=frequency=880', '-t', '3', *enc, str(root / 'cut.mp4'))
        ff('-f', 'lavfi', '-i', 'testsrc2=size=640x360:rate=30', '-t', '3', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', str(root / 'odd.mp4'))   # other size and fps, no audio
        def joined(name, parts, cont):
            dest = root / f'{name}.mp4'; t = media.stitch([root / f'{x}.mp4' for x in parts], dest, cont); return dest, t, media.join_report(dest, t)
        dest, t, rep = joined('smooth', ['s1', 's2', 's3'], [False, True, True])
        dur, kinds = probe(dest)
        assert [round(x, 1) for x in t] == [3.0, 6.0] and abs(dur - 9.0) < 0.2 and kinds == {'video', 'audio'}, (t, dur, kinds)
        assert rep['ok'] and rep['jumps'] == [] and all(j['diff'] < 14 for j in rep['joins']), rep         # a continuous scene: no visible join
        assert '2 处接缝平滑' in fw.seam_note(rep)
        _, _, rep = joined('hardcut', ['s1', 'cut', 's3'], [False, False, True])
        assert not rep['ok'] and rep['jumps'] == [1, 2] and all(j['diff'] > 30 for j in rep['joins']), rep    # a hard cut at every join is caught at every join
        assert '第 1、2 处接缝检测到明显跳变' in fw.seam_note(rep)
        dest, t, rep = joined('mixed', ['s1', 'odd', 's3'], [False, False, True])
        dur, kinds = probe(dest); assert kinds == {'video', 'audio'} and abs(dur - 9.0) < 0.2, (dur, kinds)  # other size/fps/no audio is normalised, never a failed stitch
        # end to end through the worker: three continuing segments are stitched, checked, and the result is recorded on the job
        add('seamjob', 'flow', [{'seconds': 10, 'prompt': 'a'}, {'seconds': 10, 'prompt': 'b'}, {'seconds': 10, 'prompt': 'c'}]); mode('ok'); fw.work(fw.claim())
        sj = row('seamjob'); assert sj['state'] == 'done' and '接缝' in sj['note'] and '处接缝平滑' in sj['note'], dict(sj)
        assert server.jobrow(sj)['credits'] == 90 and '衔接检查' in server.jobrow(sj)['note']
        assert all('--resolution' in c and c[c.index('--resolution') + 1] == '720p' for c in calls() if c[0] == 'video'), 'credit math is for 720p: always requested'
        # 9. Image-to-video (first frame), reference-to-video (ingredients) and image-to-image: no login required, still validated.
        ff('-f', 'lavfi', '-i', 'testsrc2=size=64x64', '-frames:v', '1', str(root / 'ref.png')); png = (root / 'ref.png').read_bytes()
        def upload(body, owner=True, status=200):
            h = {'Origin': server.ORIGIN, 'Content-Type': 'image/png', **({'Cookie': 'h3_sid=owner-token'} if owner else {'Cookie': 'h3_vid=' + 'a' * 64})}
            try: r = urllib.request.urlopen(urllib.request.Request(base + 'upload', data=body, headers=h), timeout=10)
            except urllib.error.HTTPError as e: r = e
            data = r.read(); assert r.code == status, (r.code, status, data[:200]); return json.loads(data) if status == 200 else None
        up = lambda: upload(png)['id']
        assert upload(png, owner=False, status=200)['id']                                   # no login required for ref upload
        upload(b'GIF89a not an image', status=415); upload(b'', status=413)
        with patch.object(refs, 'MAX', 40): upload(png, status=413)
        a_id, b_id, c_id = up(), up(), up()
        assert oct((root / 'refs').stat().st_mode & 0o777) == '0o700' and all(oct(f.stat().st_mode & 0o777) == '0o600' for f in (root / 'refs').iterdir())
        fw.set_auth(True); fw.beat()
        jf = json.loads(api('create', req(41, frame=a_id)))['job']
        assert jf['renderer'] == 'flow' and jf['frame'] is True and jf['refs'] == 0 and jf['kind'] == 'video', jf
        jr = json.loads(api('create', req(42, refs=[a_id, b_id, c_id])))['job']; assert jr['renderer'] == 'flow' and jr['refs'] == 3 and jr['frame'] is False
        ji = json.loads(api('create', req(43, kind='image', seconds=0, aspect='square', prompt='把背景换成雨夜', refs=[a_id, b_id])))['job']
        assert ji['kind'] == 'image' and ji['renderer'] == 'flow' and ji['state'] == 'queued' and ji['refs'] == 2, ji            # an edit instruction needs no storyboard
        assert json.loads(row(ji['id'])['shots']) == [{'prompt': '把背景换成雨夜', 'h3_prompt': '把背景换成雨夜', 'seconds': 0}] and row(ji['id'])['route'] == 'image'
        assert json.loads(api('create', req(44, kind='image', seconds=0, aspect='square')))['job']['refs'] == 0                  # no reference: still text-to-image
        api('create', req(45, frame=a_id, refs=[b_id]), status=400)                                                              # a frame and reference images are two different jobs
        api('create', req(46, kind='image', seconds=0, frame=a_id), status=400)
        api('create', req(47, refs=['f' * 32]), status=400); api('create', req(48, refs=['../../etc/passwd']), status=400)         # only ids this server issued
        api('create', req(49, refs=[a_id] * 8), status=400); api('create', req(50, kind='image', seconds=0, refs=[a_id] * 5), status=400)
        api('create', req(51, frame=a_id, engine='h3'), status=400)                                                              # H3 GPU cannot use reference images
        assert json.loads(api('create', req(510, frame=a_id), owner=False))['job']['renderer'] == 'flow'                         # visitor can use frame without login
        api('create', req(52, refs=[a_id], parent='x' * 8), status=400)
        # Custom storyboard submission with per-shot pinned reference frames queues directly without waiting for planning.
        custom = json.loads(api('create', req(511, seconds=15, shots=[
            {'seconds': 5, 'prompt': 'Shot one', 'frame': a_id},
            {'seconds': 10, 'prompt': 'Shot two', 'frame': b_id},
        ]), owner=False))['job']
        assert custom['state'] == 'queued' and custom['renderer'] == 'flow' and custom['seconds'] == 15 and len(custom['shots']) == 2, custom
        assert custom['shots'][0]['frame'] == a_id and custom['shots'][1]['frame'] == b_id
        with server.db() as c: c.execute("UPDATE jobs SET state='failed' WHERE state IN ('queued','planning')")
        expire_flow()
        api('create', req(53, frame=a_id), status=503); api('create', req(54, kind='image', seconds=0, refs=[a_id]), status=503)   # never silently drops the reference
        fw.beat()
        # director: references ride along with the shots
        with patch('director.generate', side_effect=lambda *x: json.dumps(['story', 'hd'] + [entry(10)] * 2, ensure_ascii=False)):
            out = director.plan({'prompt': '雨夜', 'seconds': 20, 'renderer': 'flow', 'frame': a_id, 'refs': json.dumps([b_id])}, root, server.fail, None)
        assert out['shots'][0]['frame'] == a_id and 'frame' not in out['shots'][1] and all(x['refs'] == [b_id] for x in out['shots'])
        # worker: the real argv of every path (the stub asserts the files exist)
        add('i2i', 'flow', [{'prompt': '把背景换成雨夜', 'h3_prompt': '把背景换成雨夜', 'seconds': 0}], precision='image-bf16', aspect='square')
        mode('ok')
        with server.db() as c: c.execute('UPDATE jobs SET refs=? WHERE id=?', (json.dumps([a_id, b_id]), 'i2i'))
        fw.work(fw.claim()); r = row('i2i'); assert r['state'] == 'done', dict(r)
        g = [x for x in calls() if x[0] == 'image']; assert len(g) == 1 and g[0][:2] == ['image', 'i2i'] and g[0].count('--ref') == 2 and g[0][-2:] == ['--', '把背景换成雨夜'], g
        assert [g[0][i + 1] for i, x in enumerate(g[0]) if x == '--ref'] == [str(refs.path(root, a_id)), str(refs.path(root, b_id))] and g[0][g[0].index('--model') + 1] == 'nano2.1'
        vshots = lambda **k: [{'seconds': 10, 'prompt': 'one', **k}, {'seconds': 10, 'prompt': 'two'}]
        add('i2vjob', 'flow', vshots(frame=a_id)); colset('i2vjob', frame=a_id); mode('ok'); fw.work(fw.claim()); r = row('i2vjob'); assert r['state'] == 'done', dict(r)
        g = [x for x in calls() if x[0] == 'video']; assert [x[1] for x in g] == ['i2v', 'i2v'], g
        assert g[0][g[0].index('--initial-frame') + 1] == str(refs.path(root, a_id)) and g[1][g[1].index('--initial-frame') + 1] != str(refs.path(root, a_id)), 'shot 1 starts from the uploaded frame, then each shot from the previous last frame'
        add('r2vjob', 'flow', vshots(refs=[a_id, b_id])); colset('r2vjob', refs=json.dumps([a_id, b_id])); mode('ok')
        with server.db() as c: c.execute("UPDATE jobs SET shots=? WHERE id='r2vjob'", (json.dumps([{'seconds': 10, 'prompt': 'one', 'refs': [a_id, b_id]}, {'seconds': 10, 'prompt': 'two', 'refs': [a_id, b_id]}]),))
        fw.work(fw.claim()); r = row('r2vjob'); assert r['state'] == 'done', dict(r)
        g = [x for x in calls() if x[0] == 'video']; assert [x[1] for x in g] == ['r2v', 'i2v'], g       # references start the video; the last frame keeps every join seamless
        assert g[0].count('--ref') == 2 and '--initial-frame' not in g[0] and all(a[a.index('--max-credits') + 1] == '50' for a in g)
        # a missing reference file is an error, never a silent text-only render; a failed reference video never moves to the GPU (it cannot see the image)
        add('gone', 'flow', vshots(frame='e' * 32)); colset('gone', frame='e' * 32); mode('ok'); fw.work(fw.claim()); r = row('gone')
        assert r['state'] == 'failed' and r['renderer'] == 'flow' and '参考图文件已过期' in r['message'] and not calls(), dict(r)
        add('refbad', 'flow', vshots(frame=a_id)); colset('refbad', frame=a_id); mode('maybe'); fw.work(fw.claim()); r = row('refbad')
        assert r['state'] == 'failed' and r['renderer'] == 'flow' and (r['note'] or '') == '', dict(r)
        add('plainbad', 'flow', vshots()); mode('maybe'); fw.work(fw.claim()); r = row('plainbad'); assert r['renderer'] == 'flow' and r['state'] == 'failed'   # a plain video still falls back
        with server.db() as c:
            c.execute("UPDATE jobs SET state='queued',updated=1,renderer='flow' WHERE id='refbad'")
            expire_flow(c)
        with server.db() as c: server.flow_fallback(c); assert c.execute("SELECT renderer FROM jobs WHERE id='refbad'").fetchone()[0] == 'flow', 'stale reference jobs wait for Flow'
        fw.beat()
        # free quotes of the reference paths (cap 0: refused before submit, nothing charged)
        for kind_, cmd_ in (('i2v', 'i2v'), ('r2v', 'r2v')):
            mode('ok'); fw.quote(8, kind_); g = [x for x in calls() if x[0] == 'video']
            assert len(g) == 1 and g[0][1] == cmd_ and g[0][g[0].index('--max-credits') + 1] == '0', g
        # 10. Image fallback chain: Flow Nano Banana, then Gemini API, then OpenAI (env-gated). Same prompt, same references, silent to the
        #     user, and the job records which renderer actually made the image. A local fake API stands in for both services.
        ff('-f', 'lavfi', '-i', 'testsrc=size=96x128', '-frames:v', '1', str(root / 'out.png')); ff('-f', 'lavfi', '-i', 'testsrc=size=96x128', '-frames:v', '1', str(root / 'out.jpg'))
        outpng, outjpg = (root / 'out.png').read_bytes(), (root / 'out.jpg').read_bytes()
        GKEY, OKEY, VKEY = 'gem-secret-key-0123456789', 'oai-secret-key-0123456789', 'AQ.Ab8R-vtx-secret-key-0123456789'
        VTOK = 'ya29.fake-vertex-oauth-token-0123456789'
        seen_req = []; am = {'vertex': 'ok', 'gemini': 'ok', 'openai': 'ok', 'vvideo': 'ok', 'vtok': 'ok'}
        class Fake(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_POST(self):
                body = self.rfile.read(int(self.headers['Content-Length'])); seen_req.append((self.path, {k.lower(): v for k, v in self.headers.items()}, body))
                def send(code, obj): b = json.dumps(obj).encode(); self.send_response(code); self.send_header('Content-Length', str(len(b))); self.end_headers(); self.wfile.write(b)
                if self.path == '/oauth/token':
                    if am.get('vtok') != 'ok': return send(401, {'error': {'message': 'bad jwt'}})
                    return send(200, {'access_token': VTOK, 'expires_in': 3600})
                if self.path.endswith('/interactions'):
                    is_v = '/projects/' in self.path
                    vm = am.get('vvideo') if is_v else am.get('video')
                    if isinstance(vm, dict): vm = vm.get(self.headers.get('x-goog-user-project', '') if is_v else self.headers.get('x-goog-api-key', ''), 'ok')
                    if vm == 'timeout': return send(504, {'error': {'message': 'timeout'}})
                    if vm == 'quota': return send(429, {'error': {'message': 'quota'}})
                    if vm == '400': return send(400, {'error': {'message': 'safety filter blocked'}})
                    if vm == 'error': return send(500, {'error': {'message': 'internal'}})
                    return send(200, {'status': 'completed', 'steps': [{'type': 'model_output', 'content': [
                        {'type': 'video', 'mime_type': 'video/mp4', 'data': base64.b64encode((root / 'base.mp4').read_bytes()).decode()}]}]})
                kind_ = 'vertex' if ('/projects/' in self.path and 'generateContent' in self.path) else ('gemini' if 'generateContent' in self.path else 'openai')
                m_ = am[kind_]
                if isinstance(m_, dict):
                    m_ = m_.get(self.path.split('/projects/')[1].split('/')[0], 'ok') if kind_ == 'vertex' else m_.get(self.headers.get('Authorization', '').split(' ')[-1], 'ok')
                echo = (self.headers.get('x-goog-api-key', '') or VKEY) if kind_ == 'vertex' else (GKEY if kind_ == 'gemini' else (self.headers.get('Authorization', '').split(' ')[-1] or OKEY))
                if m_ == 'redirect': self.send_response(302); self.send_header('Location', 'http://127.0.0.1:%d/captured' % fake.server_port); self.send_header('Content-Length', '0'); self.end_headers(); return
                if m_ == 'quota': return send(429, {'error': {'code': 'insufficient_quota', 'message': 'You exceeded your current quota'}})
                if m_ in ('401', '403'): return send(int(m_), {'error': {'code': 'invalid_api_key', 'message': 'Incorrect API key provided: ' + echo}})
                if self.path.endswith('/images/generations') and not isinstance(json.loads(body).get('n'), int): return send(400, {'error': {'code': 'invalid_type', 'message': 'Invalid type for n: expected an integer, but got a string instead.'}})   # what the real API does
                if m_ == '400': return send(400, {'error': {'code': 'content_policy_violation', 'message': 'refused'}})
                if m_ == 'straddle': return send(400, {'error': {'message': 'x' * 140 + echo}})
                if m_ == 'error': return send(500, {'error': {'message': 'boom, key=' + echo}})
                if m_ == 'empty': return send(200, {'candidates': [{'content': {'parts': [{'text': 'blocked'}]}}]})
                img = outjpg if m_ == 'jpeg' else outpng
                if kind_ in ('vertex', 'gemini'): return send(200, {'candidates': [{'content': {'parts': [{'text': 'ok'}, {'inlineData': {'mimeType': 'image/png', 'data': base64.b64encode(img).decode()}}]}}]})
                send(200, {'data': [{'b64_json': base64.b64encode(img).decode()}]})
        fake = ThreadingHTTPServer(('127.0.0.1', 0), Fake); threading.Thread(target=fake.serve_forever, daemon=True).start()
        imgapi.GEMINI_BASE = 'http://127.0.0.1:%d/v1beta' % fake.server_port; imgapi.OPENAI_BASE = 'http://127.0.0.1:%d/v1' % fake.server_port
        imgapi.VERTEX_BASE = 'http://127.0.0.1:%d' % fake.server_port; imgapi.VERTEX_TOKEN_URL = 'http://127.0.0.1:%d/oauth/token' % fake.server_port
        os.environ.pop('GEMINI_API_KEY', None); os.environ.pop('H3_OPENAI_API_KEY', None); os.environ.pop('H3_VERTEX_API_KEY', None)
        imgapi.GEMINI_ENV = str(root / 'no-gemini.env'); imgapi.OPENAI_ENV = str(root / 'no-openai.env'); imgapi.VERTEX_KEYS_DIR = str(root / 'no-vertex'); imgapi.VERTEX_SA_FILE = str(root / 'no-sa.json')   # never the host's real key files
        os.environ['GEMINI_API_KEY'] = GKEY
        fw.beat(); fw.set_auth(False)
        with server.db() as c:
            assert server.pick_renderer(c, 'video', None, None) == 'flow'
            assert server.pick_renderer(c, 'video', 'guest', None) == 'flow'   # no-login visitor also defaults to Flow/API chain
            assert server.pick_renderer(c, 'video', 'guest', None, 'h3') == 'h3'
            c.execute("UPDATE jobs SET state='failed' WHERE state='queued' AND id='refbad'")
        def check_video(jid, flow_mode, api_mode, engine='auto', with_frame=True, visitor=None):
            shot = {'seconds': 10, 'prompt': 'a still lake', **({'frame': a_id} if with_frame else {})}
            add(jid, 'flow', [shot]); colset(jid, engine=engine, visitor=visitor)
            fw.set_auth(True); seen_req.clear(); mode(flow_mode); am['video'] = api_mode
            job = fw.claim(); assert job['id'] == jid
            fw.work(job)
            return row(jid)
        # Auto video: Flow fails (auth) -> Gemini API succeeds (even for no-login visitor!), carrying shot frame.
        r = check_video('api-video-ok', 'auth', 'ok', visitor='a' * 64)
        assert r['state'] == 'done' and r['gpu'] == fw.videoapi.NAME and media.ready(root, r), dict(r)
        path_, headers, raw = seen_req[0]; body = json.loads(raw)
        assert len(seen_req) == 1 and path_.endswith('/interactions') and headers['x-goog-api-key'] == GKEY
        assert body['model'] == 'gemini-omni-1.2-flash' and body['response_format']['duration'] == '10s'
        assert body['input'][0]['data'] == base64.b64encode(png).decode() and body['generation_config']['video_config']['task'] == 'image_to_video'
        r = check_video('api-video-unknown', 'maybe', 'ok')
        assert r['state'] == 'failed' and not seen_req
        r = check_video('api-terminal', 'terminal', 'ok')
        assert r['state'] == 'done' and r['gpu'] == fw.videoapi.NAME and len(seen_req) == 1
        # Migrated flow.google.com numeric status (e.g. i2v status 4) falls back to API on engine='auto', surfaces shot index & detail on engine='flow' or API 400 refusal.
        add('mig-auto', 'flow', [{'seconds': 10, 'prompt': 'shot1'}, {'seconds': 10, 'prompt': 'shot2'}])
        fw.set_auth(True); seen_req.clear(); mode('migrated-i2v-4'); am['video'] = 'ok'
        fw.work(fw.claim()); r = row('mig-auto')
        assert r['state'] == 'done' and len(seen_req) == 1 and 'status 4' in (r['note'] or '') and media.ready(root, r), dict(r)
        add('mig-flow', 'flow', [{'seconds': 10, 'prompt': 'shot1'}, {'seconds': 10, 'prompt': 'shot2'}]); colset('mig-flow', engine='flow')
        seen_req.clear(); mode('migrated-i2v-4'); fw.work(fw.claim()); r = row('mig-flow')
        assert r['state'] == 'failed' and not seen_req and '第 2/2 镜' in r['message'] and 'status 4' in r['message'], dict(r)
        add('mig-400', 'flow', [{'seconds': 10, 'prompt': 'shot1'}, {'seconds': 10, 'prompt': 'shot2'}])
        seen_req.clear(); mode('migrated-i2v-4'); am['video'] = '400'; fw.work(fw.claim()); r = row('mig-400')
        assert r['state'] == 'failed' and r['renderer'] == 'flow' and '第 2/2 镜' in r['message'] and 'safety filter blocked' in r['message'], dict(r)
        r = check_video('api-policy', 'policy', 'ok')
        assert r['state'] == 'failed' and not seen_req
        r = check_video('api-video-timeout', 'auth', 'timeout')
        assert r['state'] == 'failed' and len(seen_req) == 1
        with server.db() as c: c.execute("UPDATE jobs SET state='queued' WHERE id='api-video-timeout'")
        mode('ok'); seen_req.clear(); fw.work(fw.claim())
        assert not seen_req and not calls() and row('api-video-timeout')['state'] == 'failed'
        # Auto video: Flow fails (auth) -> Gemini API hits 429 (quota) -> unaccepted reservation cleared, requeues to tail of flow queue (NOT dead H3 GPU!) and recovers on retry!
        r = check_video('api-video-quota', 'auth', 'quota', with_frame=False, visitor='a' * 64)
        assert r['state'] == 'queued' and r['renderer'] == 'flow' and 'HTTP 429' in r['message'] and len(seen_req) == 1, dict(r)
        with server.db() as c:
            assert not fw.api_shots(c, 'api-video-quota', checkpoints.spec(r)), 'confirmed pre-charge 429 must release reservation'
        assert fw._api_cooling('video'), '429 must activate shared video API cooldown'
        # Flow recovers and immediately picks up the requeued job cleanly.
        mode('ok'); fw.set_auth(True); fw.work(fw.claim())
        assert row('api-video-quota')['state'] == 'done' and row('api-video-quota')['gpu'] == fw.VIDEO_NAME, dict(row('api-video-quota'))
        fw._note_api_ok('video')
        # Overflow API 429 (while Flow is online & busy): never marks Flow signed-out, never dumps to H3, requeues to tail behind fresher jobs, and Flow finishes it!
        add('ov-vid-1', 'flow', [{'seconds': 10, 'prompt': 'older'}])
        add('ov-vid-2', 'flow', [{'seconds': 10, 'prompt': 'newer'}])
        fw.set_auth(True); seen_req.clear(); am['video'] = 'quota'
        j_ov1 = fw.claim(api_only=True, allow_overflow=True)
        assert j_ov1 and j_ov1['id'] == 'ov-vid-1'
        fw.work(j_ov1, force_api=True, overflow_reason='Flow 正忙，已并行走 Gemini 视频 API 极速生成')
        r_ov1 = row('ov-vid-1')
        assert r_ov1['state'] == 'queued' and r_ov1['renderer'] == 'flow' and fw.signed_in(), 'API 429 must not mark Flow signed-out'
        assert fw.claim(api_only=True, allow_overflow=True, allow_video=False) is None, 'video cooldown skips video claims in API pool'
        # Multi-key Gemini round-robin + failover on 429 for video API (primary 429 -> key2 succeeds without double-billing).
        GKEY2 = 'gem-secret-key-2-0123456789'
        os.environ['GEMINI_API_KEY_2'] = GKEY2
        imgapi._gemini_rr = 0
        am['video'] = {GKEY: 'quota', GKEY2: 'ok'}
        seen_req.clear()
        j_ov2 = fw.claim(api_only=True, allow_overflow=True)
        assert j_ov2 and j_ov2['id'] == 'ov-vid-2', 'requeued ov-vid-1 moved to tail behind fresher ov-vid-2'
        fw.work(j_ov2, force_api=True)
        assert row('ov-vid-2')['state'] == 'done' and [x[1]['x-goog-api-key'] for x in seen_req] == [GKEY, GKEY2], (dict(row('ov-vid-2')), seen_req)
        # Round-robin advances so the next call starts with key2 directly (even load across accounts/projects).
        assert [k for _, k in imgapi.rotated_gemini_keys()] == [GKEY2, GKEY]
        assert [k for _, k in imgapi.rotated_gemini_keys()] == [GKEY, GKEY2]
        os.environ.pop('GEMINI_API_KEY_2', None)
        with server.db() as c: c.execute("UPDATE jobs SET state='cancelled' WHERE id='ov-vid-1'")
        # Auto video: Flow cap exceeded -> Gemini API returns HTTP 500 -> requeues to flow tail (not dead H3 GPU), reservation cleared.
        r = check_video('api-video-cap-500', 'cap', 'error', with_frame=False, visitor='a' * 64)
        assert r['state'] == 'queued' and r['renderer'] == 'flow' and 'HTTP 500' in r['message'] and len(seen_req) == 1, dict(r)
        with server.db() as c: c.execute("UPDATE jobs SET state='cancelled' WHERE id='api-video-cap-500'")
        fw._note_api_ok('video')
        # Explicit engine='api': skips Flow completely and calls Gemini API directly; on failure does NOT fall back to H3.
        r = check_video('api-only-ok', 'auth', 'ok', engine='api', with_frame=False)
        assert r['state'] == 'done' and r['gpu'] == fw.videoapi.NAME and not calls() and len(seen_req) == 1, dict(r)
        r = check_video('api-only-fail', 'ok', 'quota', engine='api', with_frame=False)
        assert r['state'] == 'failed' and r['renderer'] == 'flow' and not calls() and len(seen_req) == 1, dict(r)
        # Explicit engine='flow': runs Flow only; on failure does NOT call Gemini API and does NOT fall back to H3.
        r = check_video('flow-only-fail', 'terminal', 'ok', engine='flow', with_frame=False)
        assert r['state'] == 'failed' and r['renderer'] == 'flow' and not seen_req, dict(r)
        os.environ.pop('GEMINI_API_KEY'); fw.set_auth(True)
        def img(jid, refs_=(), visitor=None, aspect='square', prompt='a cat, studio light', engine='auto'):
            add(jid, 'flow', [{'prompt': '猫', 'h3_prompt': prompt, 'seconds': 0}], precision='image-bf16', aspect=aspect); colset(jid, refs=json.dumps(list(refs_)) if refs_ else None, visitor=visitor, engine=engine)
        def go(jid, signed=True, **k):
            img(jid, **k); fw.set_auth(signed); seen_req.clear(); mode('ok'); job = fw.claim(owner_images_only=not signed); assert job and job['id'] == jid, jid; fw.work(job); return row(jid)
        with patch.object(imgapi.time, 'sleep'):
            r = go('f-flow', refs_=[a_id]); assert r['state'] == 'done' and r['message'] == '已完成（Google Flow）' and r['gpu'] == 'Flow Nano Banana 2.1' and not (r['note'] or '') and not seen_req
            # /api/refs/from-job turns a finished image job into a reusable ref id (respecting visitor isolation).
            colset('f-flow', visitor=server.digest('a' * 64))
            ref_from = json.loads(api('refs/from-job', {'job_id': 'f-flow'}, owner=False))
            assert refs.path(root, ref_from['id']) is not None
            api('refs/from-job', {'job_id': 'f-flow'}, owner=False, extra={'Cookie': 'h3_vid=' + 'b' * 64}, status=404)
            # Flow signed out: auto image goes straight to Gemini with the same prompt and references (for any user).
            os.environ['GEMINI_API_KEY'] = GKEY
            r = go('f-out', signed=False, refs_=[a_id, b_id], visitor='a' * 64); assert r['state'] == 'done' and r['message'] == '已完成（Gemini API · Nano Banana 2.1）' and r['gpu'] == 'Gemini API · Nano Banana 2.1', dict(r)
            assert server.jobrow(r)['note'] == '' and server.jobrow(r)['gpu'] == r['gpu']
            assert '已自动改用 Gemini API · Nano Banana 2.1（同一提示词与参考图）' in r['note'] and 'Flow 未登录' in r['note'] and not calls(), r['note']
            (path, hdr, body), = seen_req; body = json.loads(body); parts = body['contents'][0]['parts']
            assert path.endswith('/models/gemini-nano-banana-2.1:generateContent') and hdr['x-goog-api-key'] == GKEY and GKEY not in path
            assert parts[0] == {'text': 'a cat, studio light'} and [x['inline_data']['data'] for x in parts[1:]] == [base64.b64encode(png).decode()] * 2 and body['generationConfig']['imageConfig'] == {'aspectRatio': '1:1'}
            with media.path(root, 'f-out', True).open('rb') as f: assert f.read(8) == b'\x89PNG\r\n\x1a\n'
            # Explicit engine='flow' image stays queued when Flow is signed out and does not fall back to API on error.
            img('f-only-signedout', engine='flow'); assert fw.claim(owner_images_only=True) is None and row('f-only-signedout')['state'] == 'queued'
            colset('f-only-signedout', state='failed')
            fw.set_auth(True); img('f-only-err', engine='flow'); mode('maybe'); seen_req.clear(); fw.work(fw.claim()); r = row('f-only-err')
            assert r['state'] == 'failed' and not seen_req and r['gpu'] == 'Flow Nano Banana 2.1', dict(r)
            # Explicit engine='gemini' skips Flow completely.
            r = go('f-gem-only', signed=True, engine='gemini'); assert r['state'] == 'done' and r['gpu'] == 'Gemini API · Nano Banana 2.1' and not calls() and len(seen_req) == 1
            # Flow errors mid-job (auto): falls to Gemini and says why (also for visitors).
            fw.set_auth(True); img('f-err', visitor='a' * 64); mode('maybe'); seen_req.clear(); fw.work(fw.claim()); r = row('f-err')
            assert r['state'] == 'done' and r['gpu'] == 'Gemini API · Nano Banana 2.1' and 'Flow 不可用（Flow 图片生成失败' in r['note'] and len(seen_req) == 1 and sum(1 for x in calls() if x[0] == 'image') == 1, dict(r)
            # Gemini down (500, transient), OpenAI not configured: auto image requeues to tail instead of dying immediately, preserving diagnostics without leaking keys.
            am['gemini'] = 'error'; img('f-none'); mode('maybe'); seen_req.clear(); fw.work(fw.claim()); r = row('f-none')
            assert r['state'] == 'queued' and 'Gemini API · Nano Banana 2.1 失败' in r['message'] and 'OpenAI GPT Image 2.6 Sunburst 回退未配置' in r['message'], dict(r)
            with server.db() as c: c.execute("UPDATE jobs SET state='cancelled' WHERE id='f-none'")
            fw._note_api_ok('image')
            # OpenAI configured, Gemini down: auto image tries OpenAI first (generations for t2i, edits for i2i) and succeeds without calling Gemini.
            os.environ['H3_OPENAI_API_KEY'] = OKEY; img('f-oai'); mode('maybe'); seen_req.clear(); fw.work(fw.claim()); r = row('f-oai')
            assert r['state'] == 'done' and r['gpu'] == 'OpenAI GPT Image 2.6 Sunburst · primary' and '已自动改用 OpenAI GPT Image 2.6 Sunburst' in r['note'] and not any('generateContent' in x[0] for x in seen_req), dict(r)
            # Explicit engine='openai' skips Flow and Gemini completely.
            r = go('f-oai-only', signed=True, engine='openai'); assert r['state'] == 'done' and r['gpu'] == 'OpenAI GPT Image 2.6 Sunburst · primary' and not calls() and len(seen_req) == 1 and seen_req[0][0].endswith('/images/generations')
            # /api/inspire multimodal exploration (text + uploaded reference image) and child branching.
            inspire_mock = json.dumps({
                'topic_title': '一杯咖啡的房租',
                'diagnosis': '常规财经口播容易说教，建议用具体物证制造反差。',
                'style_anchor': '9:16 竖屏，黑白纪实胶片质感，局部荧光黄',
                'directions': [
                    {'tag': '反差切口', 'title': '一杯咖啡里有多少是房租？', 'why_unexpected': '把日常消费拆成商业尽调', 'visual_metaphor': '白色热敏小票卷起化作城市高楼剪影', 'hook_line': '你买一杯咖啡，买的是咖啡，还是在这条街坐一会儿的理由？', 'recommended_seconds': 15, 'image_prompt': '黑白微距白瓷咖啡杯与卷曲空白小票，边缘一点荧光黄', 'video_prompt': '镜头缓推白瓷咖啡杯，热气缓缓升起，街声自然流入'},
                    {'tag': '视觉隐喻', 'title': '打烊前的空椅子', 'why_unexpected': '从无人时刻切入固定成本', 'visual_metaphor': '晨光斜切空咖啡馆的金属桌椅', 'hook_line': '没有客人的时候，房租依然在按秒计费。', 'recommended_seconds': 10, 'image_prompt': '营业前空咖啡馆与晨光，黑白纪实摄影', 'video_prompt': '缓慢横移掠过空座与吧台'}
                ]
            }, ensure_ascii=False)
            seen_inspire = []
            def fake_text_model(keys_, body_):
                seen_inspire.append(body_)
                return inspire_mock
            with patch('director._call_text_model', side_effect=fake_text_model):
                insp = json.loads(api('inspire', {'brief': '帮商业财经IP拍一条咖啡馆商业观察宣传片', 'refs': [a_id]}, owner=False))
                branch = json.loads(api('inspire', {'brief': '咖啡馆商业观察', 'parent_angle': insp['directions'][0], 'steer': '更克制高级'}, owner=False))
            assert insp['topic_title'] == '一杯咖啡的房租' and len(insp['directions']) == 2 and insp['directions'][0]['tag'] == '反差切口', insp
            assert any('inlineData' in p for p in seen_inspire[0]['contents'][0]['parts']), 'uploaded reference image must reach multimodal Gemini'
            assert '更克制高级' in seen_inspire[1]['contents'][0]['parts'][-1]['text'] and len(branch['directions']) == 2, branch
            # Regression: when director.PROJECT is already resolved to the live GCP project at import time, _call_text_model must still use vertex-api-key (not fall through to missing GEMINI_API_KEY).
            (root / 'vertex-api-key').write_text('dummy-vertex-key')
            (root / 'gcp-project').write_text('prod-live-proj\n')
            seen_vertex = []
            with patch.object(director, 'PROJECT', 'prod-live-proj'), patch.dict(os.environ, {'GEMINI_API_KEY': ''}, clear=False), patch('director.generate', side_effect=lambda url_, kp_, b_, em_: (seen_vertex.append((url_, kp_, b_)), inspire_mock)[1]):
                insp_v = director.inspire({'brief': '测试正式环境 Vertex 路由'}, root, server.fail, data=root)
            assert insp_v['topic_title'] == '一杯咖啡的房租' and len(seen_vertex) == 1
            assert '/projects/prod-live-proj/' in seen_vertex[0][0] and '/models/gemini-4-neon:' in seen_vertex[0][0] and seen_vertex[0][1] == root / 'vertex-api-key'
            assert seen_vertex[0][2]['generationConfig'].get('thinkingConfig') == {'thinkingLevel': 'HIGH'}
            # Streaming NDJSON /api/inspire emits status -> thought -> partial -> done events cleanly.
            sse_chunks = [
                '{"topic_title":"黑五宠食","diagnosis":"跳出打折叫卖，',
                '改用谍战偷吃反差","style_anchor":"暗调电影感","directions":[{"tag":"跨界叙事","title":"午夜喵汪大劫案","why_unexpected":"严肃谍战包软萌偷吃","visual_metaphor":"蓝猫戴头套潜入厨房","hook_line":"密谋了364天","recommended_seconds":15,"image_prompt":"暗黑厨房蓝猫","video_prompt":"蓝猫推开冰箱门"}]}',
            ]
            sse_wire = b''.join(
                b'data: ' + json.dumps(ev).encode() + b'\n\n'
                for ev in (
                    [{'candidates': [{'content': {'parts': [{'text': '先拆解宠物主人在黑五的情绪反差…', 'thought': True}]}}]}]
                    + [{'candidates': [{'content': {'parts': [{'text': c}]}}]} for c in sse_chunks]
                )
            )
            real_open = urllib.request.urlopen
            def sse_open(req_, *a, **kw):
                if 'aiplatform.googleapis.com' in getattr(req_, 'full_url', ''):
                    return io.BytesIO(sse_wire)
                return real_open(req_, *a, **kw)
            with patch.object(director, 'PROJECT', 'prod-live-proj'), patch('urllib.request.urlopen', side_effect=sse_open):
                raw_ndjson = api('inspire', {'brief': '宠物零食黑五宣传'}, owner=False, extra={'Accept': 'application/x-ndjson'}).decode()
            evs = [json.loads(ln) for ln in raw_ndjson.splitlines() if ln.strip()]
            assert evs[0]['type'] == 'status' and any(e['type'] == 'thought' and '黑五' in e.get('delta', '') for e in evs) and any(e['type'] == 'partial' for e in evs) and evs[-1]['type'] == 'done', evs
            assert evs[-1]['data']['directions'][0]['title'] == '午夜喵汪大劫案'
            # Direct concept image skips Hydrogen planning; /api/thumb serves lightweight JPEG and caches ETag 304.
            dir_img = json.loads(api('create', req(77, kind='image', seconds=0, direct=True), owner=False))['job']
            assert dir_img['state'] == 'queued' and dir_img['renderer'] == 'flow', dir_img
            import hashlib as _hl
            tiny_png = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=')
            media.path(root, dir_img['id'], True).write_bytes(tiny_png)
            with server.db() as c:
                c.execute("UPDATE jobs SET state='done',media_sha=? WHERE id=?", (_hl.sha256(tiny_png).hexdigest(), dir_img['id']))
            treq = urllib.request.Request(base + 'thumb/' + dir_img['id'] + '?size=sm&token=' + dir_img['watch_token'])
            with urllib.request.urlopen(treq, timeout=10) as tr:
                tbody = tr.read(); tetag = tr.headers['ETag']
                assert tr.headers['Content-Type'] in ('image/jpeg', 'image/png') and len(tbody) > 0
            try:
                urllib.request.urlopen(urllib.request.Request(base + 'thumb/' + dir_img['id'] + '?size=sm&token=' + dir_img['watch_token'], headers={'If-None-Match': tetag}), timeout=10)
                raise AssertionError('Expected 304 on matching ETag')
            except urllib.error.HTTPError as e304:
                assert e304.code == 304
            # Multi-account Flow discovery + busy-overflow parallel API claiming.
            acct_root = root / 'multi-home'
            (acct_root / 'accounts' / 'huangxiuqing051' / 'profile_huangxiuqing051').mkdir(parents=True)
            with patch.object(fw, 'HOME', str(acct_root)), patch.object(fw, 'PROFILE', 'studio-server'), patch.object(fw, 'PROFILES_ENV', ''):
                found_slots = fw.discover_slots()
                assert [n for n, _ in found_slots] == ['studio-server', 'huangxiuqing051'], found_slots
            s1, s2 = fw.FlowSlot('studio-server', str(acct_root)), fw.FlowSlot('huangxiuqing051', str(acct_root / 'accounts' / 'huangxiuqing051'))
            s1.signed_in, s1.credits = True, 24000
            s2.signed_in, s2.credits = True, 12000
            fw.sync_slots([s1, s2])
            st_multi = json.loads(api('state'))['flow']
            assert st_multi['credits'] == 36000 and len(st_multi['accounts']) == 2, st_multi
            # With FLOW_VIDEO_ONLY=True (default): Flow slots stay dedicated to videos (skipping auto images when API keys exist),
            # API pool immediately claims auto images even when Flow is idle (allow_overflow=False), while auto videos stay on Flow until busy (allow_overflow=True) and explicit engine='flow' never overflows.
            os.environ['GEMINI_API_KEY'] = GKEY
            img('ov-flow-only', engine='flow')
            img('ov-auto', engine='auto')
            add('ov-vid-auto', 'flow', shots[:1])
            # Flow slot prioritizes queued video over any image and ignores auto images.
            fl_job = fw.claim(wid='flow:studio-server', flow_only=True)
            assert fl_job and fl_job['id'] == 'ov-vid-auto', dict(fl_job or {})
            with server.db() as c: c.execute("UPDATE jobs SET state='queued',lease=NULL,wid=NULL,tries=0 WHERE id='ov-vid-auto'")
            # API pool claims auto image right away even while Flow is idle, without stealing auto video or explicit flow image.
            ov_job = fw.claim(api_only=True, allow_overflow=False)
            assert ov_job and ov_job['id'] == 'ov-auto' and ov_job['wid'] == 'flow:api', dict(ov_job or {})
            assert fw.claim(api_only=True, allow_overflow=False) is None, 'idle Flow keeps auto videos and explicit engine=flow off API'
            # When Flow is busy (allow_overflow=True), API pool overflows the auto video, still never touching explicit engine='flow'.
            ov_vid = fw.claim(api_only=True, allow_overflow=True)
            assert ov_vid and ov_vid['id'] == 'ov-vid-auto' and ov_vid['wid'] == 'flow:api', dict(ov_vid or {})
            assert fw.claim(api_only=True, allow_overflow=True) is None, 'explicit engine=flow must never overflow to API'
            prev_gem = am['gemini']
            am['gemini'] = 'ok'; fw.work(ov_job, force_api=True, overflow_reason='')
            am['gemini'] = prev_gem
            assert row('ov-auto')['state'] == 'done', dict(row('ov-auto'))
            with server.db() as c: c.execute("UPDATE jobs SET state='cancelled' WHERE id IN ('ov-flow-only','ov-vid-auto')")
            # SQLite topics persistence & visitor isolation (/api/topics/save, /api/state, /api/topics/delete).
            t_guest = {'id': 'topic-guest-1', 'title': '宠物零食', 'brief': '60秒宠物零食主题', 'directions': [{'id': 'd1', 'title': '毛孩子视角'}], 'refs': [{'id': a_id, 'thumb': 'data:image/jpeg;base64,AAA'}], 'updatedAt': 1700000000000}
            assert json.loads(api('topics/save', {'topic': t_guest}, owner=False))['ok'] is True
            st_guest = json.loads(api('state', owner=False))
            assert len(st_guest['topics']) == 1 and st_guest['topics'][0]['id'] == 'topic-guest-1' and st_guest['topics'][0]['refs'][0]['thumb'] == '', st_guest['topics']
            st_owner = json.loads(api('state', owner=True))
            assert not any(t['id'] == 'topic-guest-1' for t in st_owner['topics']), 'guest topics stay isolated from owner'
            api('topics/save', {'topic': {**t_guest, 'title': 'hijack'}}, owner=True, status=403)
            assert json.loads(api('topics/delete', {'id': 'topic-guest-1'}, owner=False))['ok'] is True
            assert json.loads(api('state', owner=False))['topics'] == []
            gen = [x for x in seen_req if x[0].endswith('/images/generations')][0]; assert gen[1]['authorization'] == 'Bearer ' + OKEY
            assert json.loads(gen[2]) == {'model': 'gpt-image-2.6-sunburst', 'prompt': 'a cat, studio light', 'size': '1024x1024', 'n': 1}
            img('f-oai2', refs_=[a_id, b_id], aspect='portrait'); mode('maybe'); seen_req.clear(); fw.work(fw.claim()); r = row('f-oai2'); assert r['state'] == 'done' and r['gpu'] == 'OpenAI GPT Image 2.6 Sunburst · primary', dict(r)
            ed = [x for x in seen_req if x[0].endswith('/images/edits')][0]; assert ed[2].count(b'name="image[]"') == 2 and b'a cat, studio light' in ed[2] and b'1024x1536' in ed[2] and ed[1]['content-type'].startswith('multipart/form-data')
            # an API that answers with JPEG still ends as a PNG; a refusal (no image) on OpenAI moves on to Gemini
            am.update(gemini='jpeg', openai='error'); img('f-jpg'); mode('maybe'); fw.work(fw.claim()); r = row('f-jpg'); assert r['state'] == 'done' and r['gpu'] == 'Gemini API · Nano Banana 2.1'
            with media.path(root, 'f-jpg', True).open('rb') as f: assert f.read(8) == b'\x89PNG\r\n\x1a\n'
            am.update(openai='empty', gemini='ok'); img('f-empty'); mode('maybe'); fw.work(fw.claim()); r = row('f-empty'); assert r['gpu'] == 'Gemini API · Nano Banana 2.1' and '没有返回图片' in r['note'], dict(r)
            # two OpenAI keys: primary first; 401/403/429/quota move the same request to the secondary; a refused prompt does not; only the label is recorded
            OKEY2 = 'oai-secret-key-2-0123456789'; os.environ['H3_OPENAI_API_KEY_2'] = OKEY2; am['gemini'] = 'error'; SEC = 'OpenAI GPT Image 2.6 Sunburst · secondary'
            def oai(jid, modes, **k):
                am['openai'] = modes; img(jid, **k); mode('maybe'); seen_req.clear(); fw.work(fw.claim()); return row(jid), [x for x in seen_req if '/images/' in x[0]]
            r, rq = oai('k-pri', {OKEY: 'ok', OKEY2: 'ok'}); assert r['state'] == 'done' and r['gpu'] == 'OpenAI GPT Image 2.6 Sunburst · primary' and [x[1]['authorization'] for x in rq] == ['Bearer ' + OKEY], dict(r)
            r, rq = oai('k-quota', {OKEY: 'quota', OKEY2: 'ok'}, refs_=[a_id]); assert r['state'] == 'done' and r['gpu'] == SEC and [x[1]['authorization'] for x in rq] == ['Bearer ' + OKEY, 'Bearer ' + OKEY2], dict(r)
            assert all(b'a cat, studio light' in x[2] and x[2].count(b'name="image[]"') == 1 for x in rq), 'same prompt and same reference for both keys'
            assert 'OpenAI GPT Image 2.6 Sunburst primary 失败（HTTP 429 insufficient_quota' in r['note'] and f'已自动改用 {SEC}' in r['note'], r['note']
            for code_ in ('401', '403'):
                r, rq = oai('k-' + code_, {OKEY: code_, OKEY2: 'ok'}); assert r['gpu'] == SEC and len(rq) == 2 and OKEY not in r['note'] and '***' in r['note'], dict(r)   # the key an error echoes is scrubbed
            r, rq = oai('k-400', {OKEY: '400', OKEY2: 'ok'}); assert r['state'] == 'failed' and len(rq) == 1 and 'primary 失败' in r['message'] and 'secondary' not in r['message'], dict(r)
            r, rq = oai('k-both', {OKEY: 'quota', OKEY2: '401'}); assert r['state'] == 'queued' and len(rq) == 2 and 'primary 失败' in r['message'] and 'secondary 失败' in r['message'] and OKEY2 not in r['message'], dict(r)
            with server.db() as c: c.execute("UPDATE jobs SET state='cancelled' WHERE id='k-both'")
            fw._note_api_ok('image')
            os.environ.pop('H3_OPENAI_API_KEY'); r, rq = oai('k-only2', {OKEY2: 'ok'}); assert r['gpu'] == SEC and len(rq) == 1; os.environ['H3_OPENAI_API_KEY'] = OKEY
            assert 'abcd' not in imgapi.scrub('Incorrect API key provided: sk-proj-********************abcd. See docs') and imgapi.scrub('AIzaSyDUMMY0123456789abcdefgh').strip() == '***'
            assert imgapi.scrub(VTOK).strip() == '***' and imgapi.scrub(VKEY).strip() == '***'
            # a redirect is never followed (urllib would replay the key header on the target); a key cut by the length limit is scrubbed first
            am['openai'] = 'redirect'; am['gemini'] = 'ok'; img('k-redir'); mode('maybe'); seen_req.clear(); fw.work(fw.claim()); r = row('k-redir')
            assert r['gpu'] == 'Gemini API · Nano Banana 2.1' and 'HTTP 302' in r['note'] and not any(x[0] == '/captured' for x in seen_req), (dict(r), [x[0] for x in seen_req])
            os.environ['GEMINI_API_KEY'] = GKEY; am['openai'] = 'straddle'; am['gemini'] = 'ok'; img('k-cut'); mode('maybe'); fw.work(fw.claim()); r = row('k-cut')
            assert r['state'] == 'done' and OKEY[:10] not in r['note'] and '***' in r['note'], r['note']; os.environ.pop('GEMINI_API_KEY', None)
            # Vertex AI chain: image (OpenAI -> Vertex API key -> Gemini API) and overflow video (Flow -> Vertex Interactions OAuth2 -> Gemini API).
            from cryptography.hazmat.primitives.asymmetric import rsa as _rsa
            from cryptography.hazmat.primitives import serialization as _ser
            _priv = _rsa.generate_private_key(public_exponent=65537, key_size=2048)
            _pem = _priv.private_bytes(_ser.Encoding.PEM, _ser.PrivateFormat.PKCS8, _ser.NoEncryption()).decode()
            vdir = root / 'vkeys'; vdir.mkdir(exist_ok=True)
            (vdir / 'gcp-project').write_text('demo-vertex-proj\n')
            (vdir / 'vertex-api-key').write_text(VKEY + '\n')
            (vdir / 'gcs-sa.json').write_text(json.dumps({'type': 'service_account', 'project_id': 'demo-vertex-proj', 'client_email': 'sa@demo.iam.gserviceaccount.com', 'private_key': _pem}))
            imgapi.VERTEX_KEYS_DIR = str(vdir); imgapi.VERTEX_SA_FILE = ''; imgapi._vertex_tok.update(token='', exp=0.0, src='')
            os.environ['GEMINI_API_KEY'] = GKEY; am.update(vertex='ok', gemini='ok', openai='ok', vvideo='ok', video='ok', vtok='ok')
            # Auto image: OpenAI runs first even when Vertex & Gemini are configured.
            img('v-img-oai', refs_=[a_id]); mode('maybe'); seen_req.clear(); fw.work(fw.claim(api_only=True, allow_overflow=False), force_api=True); r = row('v-img-oai')
            assert r['state'] == 'done' and r['gpu'] == 'OpenAI GPT Image 2.6 Sunburst · primary' and len(seen_req) == 1 and seen_req[0][0].endswith('/images/edits'), (dict(r), seen_req)
            # Auto image: OpenAI fails -> Vertex AI runs second (via X-goog-api-key header), skipping Gemini Developer API.
            am['openai'] = 'error'; img('v-img-ok', refs_=[a_id]); mode('maybe'); seen_req.clear(); fw.work(fw.claim(api_only=True, allow_overflow=False), force_api=True); r = row('v-img-ok')
            assert r['state'] == 'done' and r['gpu'] == 'Vertex AI · Nano Banana 2.1', (dict(r), seen_req)
            v_reqs = [x for x in seen_req if '/v1/projects/demo-vertex-proj/' in x[0]]
            assert len(v_reqs) == 1 and v_reqs[0][1].get('x-goog-api-key') == VKEY and not any('/v1beta/models/' in x[0] for x in seen_req), seen_req
            with server.db() as c:
                assert c.execute("SELECT provider FROM usage_events WHERE job_id='v-img-ok'").fetchone()[0] == 'vertex'
            # Auto image: OpenAI & Vertex both fail -> falls back to Gemini Developer API.
            am['vertex'] = 'quota'; img('v-img-fb'); mode('maybe'); seen_req.clear(); fw.work(fw.claim(api_only=True, allow_overflow=False), force_api=True); r = row('v-img-fb')
            assert r['state'] == 'done' and r['gpu'] == 'Gemini API · Nano Banana 2.1' and any('/v1beta/models/' in x[0] for x in seen_req), (dict(r), [x[0] for x in seen_req])
            # Overflow video: Vertex Interactions OAuth2 runs first, skips Gemini API, and records provider='vertex'.
            add('v-vid-ok', 'flow', [{'seconds': 10, 'prompt': 'tea steam'}]); fw.set_auth(True); seen_req.clear(); am.update(vvideo='ok', video='ok')
            j_vv = fw.claim(api_only=True, allow_overflow=True); assert j_vv and j_vv['id'] == 'v-vid-ok'
            fw.work(j_vv, force_api=True, overflow_reason='Flow 正忙，已并行走 Vertex AI 视频极速生成'); r = row('v-vid-ok')
            assert r['state'] == 'done' and r['gpu'] == fw.videoapi.VERTEX_NAME, dict(r)
            assert any(x[0] == '/v1beta1/projects/demo-vertex-proj/locations/global/interactions' and x[1].get('authorization') == 'Bearer ' + VTOK and x[1].get('x-goog-user-project') == 'demo-vertex-proj' for x in seen_req), seen_req
            assert not any(x[0] == '/v1beta/interactions' for x in seen_req), 'Vertex success must not touch Gemini Developer API'
            with server.db() as c:
                assert c.execute("SELECT provider FROM usage_events WHERE job_id='v-vid-ok'").fetchone()[0] == 'vertex'
            # Overflow video: Vertex Interactions returns 429 -> seamlessly falls back to Gemini Developer API without double-billing, and updates note accurately.
            add('v-vid-fb', 'flow', [{'seconds': 10, 'prompt': 'rain window'}]); seen_req.clear(); am.update(vvideo='quota', video='ok')
            j_vf = fw.claim(api_only=True, allow_overflow=True); fw.work(j_vf, force_api=True, overflow_reason='Flow 正忙，已并行走 Vertex AI 视频极速生成'); r = row('v-vid-fb')
            assert r['state'] == 'done' and r['gpu'] == fw.videoapi.NAME and 'Gemini API' in (r['note'] or '') and 'Vertex AI 视频极速生成' not in (r['note'] or ''), dict(r)
            assert any(x[0].endswith('/global/interactions') for x in seen_req) and any(x[0] == '/v1beta/interactions' for x in seen_req), [x[0] for x in seen_req]
            with server.db() as c:
                assert c.execute("SELECT provider FROM usage_events WHERE job_id='v-vid-fb'").fetchone()[0] == 'gemini'
            # /api/state?etag=... returns tiny unchanged payload when idle; icon routes return 200 PNG instead of 404.
            st_full = json.loads(api('state'))
            assert st_full.get('etag')
            st_hit = json.loads(api('state?etag=' + st_full['etag']))
            assert st_hit.get('unchanged') is True and st_hit.get('etag') == st_full['etag'], st_hit
            for icon_p in ('favicon.ico', 'apple-touch-icon.png', 'apple-touch-icon-precomposed.png'):
                with urllib.request.urlopen(base.rsplit('api/', 1)[0] + icon_p, timeout=5) as ir:
                    assert ir.status == 200 and ir.headers['Content-Type'] == 'image/png' and len(ir.read()) > 100
            # Overflow video: Vertex 504 timeout must NOT fall through to Gemini API (ambiguous charge state).
            add('v-vid-504', 'flow', [{'seconds': 10, 'prompt': 'mist'}]); seen_req.clear(); am.update(vvideo='timeout', video='ok')
            j_v5 = fw.claim(api_only=True, allow_overflow=True); fw.work(j_v5, force_api=True); r = row('v-vid-504')
            assert r['state'] == 'failed' and not any(x[0] == '/v1beta/interactions' for x in seen_req), (dict(r), [x[0] for x in seen_req])
            # Multi-slot Vertex cascade pool (vertex-pool.json): vertex (slot 1) -> vertex2 (slot 2) -> Gemini API.
            VKEY2 = 'AQ.Ab8R-vtx2-secret-key-9876543210'
            (vdir / 'vertex-api-key-2').write_text(VKEY2 + '\n')
            (vdir / 'vertex-sa-2.json').write_text(json.dumps({'type': 'service_account', 'project_id': 'demo-vertex-proj-2', 'client_email': 'sa2@demo2.iam.gserviceaccount.com', 'private_key': _pem}))
            (vdir / 'vertex-pool.json').write_text(json.dumps([
                {'label': 'vertex', 'project': 'demo-vertex-proj', 'api_key_file': 'vertex-api-key', 'sa_file': 'gcs-sa.json'},
                {'label': 'vertex2', 'project': 'demo-vertex-proj-2', 'api_key_file': 'vertex-api-key-2', 'sa_file': 'vertex-sa-2.json'},
            ]))
            imgapi._vertex_tok.update(token='', exp=0.0, src='')
            assert [s['label'] for s in imgapi.vertex_video_slots()] == ['vertex', 'vertex2']
            assert imgapi.scrub(VKEY2).strip() == '***'
            # Video cascade: slot 1 hits 429 -> slot 2 succeeds cleanly without touching Gemini API, recording key_label='vertex2'.
            add('v-vid-p2', 'flow', [{'seconds': 10, 'prompt': 'amber tea'}]); seen_req.clear(); am.update(vvideo={'demo-vertex-proj': 'quota', 'demo-vertex-proj-2': 'ok'}, video='ok')
            j_vp2 = fw.claim(api_only=True, allow_overflow=True); fw.work(j_vp2, force_api=True); r = row('v-vid-p2')
            assert r['state'] == 'done' and r['gpu'] == fw.videoapi.VERTEX_NAME + ' · vertex2', dict(r)
            assert [x[0] for x in seen_req if x[0].endswith('/interactions')] == ['/v1beta1/projects/demo-vertex-proj/locations/global/interactions', '/v1beta1/projects/demo-vertex-proj-2/locations/global/interactions'], seen_req
            with server.db() as c:
                assert tuple(c.execute("SELECT provider, key_label FROM usage_events WHERE job_id='v-vid-p2'").fetchone()) == ('vertex', 'vertex2')
            # Image cascade: OpenAI fails & slot 1 hits 429 -> slot 2 succeeds without touching Gemini API, recording key_label='vertex2'.
            am.update(openai='error', vertex={'demo-vertex-proj': 'quota', 'demo-vertex-proj-2': 'ok'}, gemini='ok')
            img('v-img-p2', refs_=[a_id]); mode('maybe'); seen_req.clear(); fw.work(fw.claim(api_only=True, allow_overflow=False), force_api=True); r = row('v-img-p2')
            assert r['state'] == 'done' and r['gpu'] == 'Vertex AI · Nano Banana 2.1 · vertex2', dict(r)
            assert not any('/v1beta/models/' in x[0] for x in seen_req), seen_req
            with server.db() as c:
                assert tuple(c.execute("SELECT provider, key_label FROM usage_events WHERE job_id='v-img-p2'").fetchone()) == ('vertex', 'vertex2')
            # Both Vertex slots hit 429 -> video falls back to Gemini Developer API cleanly.
            add('v-vid-pfb', 'flow', [{'seconds': 10, 'prompt': 'rain glass'}]); seen_req.clear(); am.update(vvideo={'demo-vertex-proj': 'quota', 'demo-vertex-proj-2': 'quota'}, video='ok')
            j_vpf = fw.claim(api_only=True, allow_overflow=True); fw.work(j_vpf, force_api=True); r = row('v-vid-pfb')
            assert r['state'] == 'done' and r['gpu'] == fw.videoapi.NAME and any(x[0] == '/v1beta/interactions' for x in seen_req), dict(r)
            imgapi.VERTEX_KEYS_DIR = str(root / 'no-vertex'); imgapi.VERTEX_SA_FILE = str(root / 'no-sa.json'); imgapi._vertex_tok.update(token='', exp=0.0, src='')
            os.environ.pop('GEMINI_API_KEY', None)
            # children never inherit the keys; the saved Google session is owner-only
            os.environ.update(GEMINI_API_KEY=GKEY, H3_OPENAI_API_KEY=OKEY, H3_OPENAI_API_KEY_2=OKEY2); assert not set(imgapi.SECRETS) & set(fw.env())
            imgapi.hold_keys(); assert not set(imgapi.SECRETS) & set(os.environ) and imgapi.gemini_key() == GKEY and [l for l, _ in imgapi.openai_keys()] == ['primary', 'secondary']; imgapi._held.clear()
            prof = root / 'h3flow' / 'profile_studio'; (prof / 'Default').mkdir(parents=True); (prof / 'Default' / 'Cookies').write_text('x'); (prof / 'Default' / 'Cookies').chmod(0o644); prof.chmod(0o755)
            with patch.object(fw, 'HOME', str(root / 'h3flow')): fw.lock_home()
            assert all(not (f.stat().st_mode & 0o077) for f in [prof, prof / 'Default', prof / 'Default' / 'Cookies']), 'no group/other access to the Google profile'
            for n_ in ('GEMINI_API_KEY', 'H3_OPENAI_API_KEY', 'H3_OPENAI_API_KEY_2'): os.environ.pop(n_, None)
            # no OpenAI key anywhere: Gemini runs cleanly even without Vertex or OpenAI configured
            os.environ['GEMINI_API_KEY'] = GKEY; imgapi.OPENAI_ENV = str(root / 'nope-oai.env'); am['gemini'] = 'ok'; img('f-nokey'); mode('maybe'); fw.work(fw.claim()); r = row('f-nokey')
            assert r['gpu'] == 'Gemini API · Nano Banana 2.1' and 'OpenAI GPT Image 2.6 Sunburst 回退未配置' in r['note'] and 'Vertex AI · Nano Banana 2.1 回退未配置' in r['note'], dict(r)
            os.environ.pop('GEMINI_API_KEY', None)
            os.environ.pop('H3_OPENAI_API_KEY', None); os.environ.pop('H3_OPENAI_API_KEY_2', None)
            (root / 'o.env').write_text('H3_OPENAI_API_KEY="from-file-openai"\nexport H3_OPENAI_API_KEY_2=from-file-2\n'); imgapi.OPENAI_ENV = str(root / 'o.env')
            assert imgapi.openai_keys() == [('primary', 'from-file-openai'), ('secondary', 'from-file-2')], 'both keys come from /root/.openai.env'
            from datetime import datetime as _dt, timedelta as _td, timezone as _tz
            (root / 'o-reset.env').write_text('H3_OPENAI_API_KEY=k-27\nH3_OPENAI_API_KEY_2=k-06\nH3_OPENAI_API_KEY_RESET_DAY=27\nH3_OPENAI_API_KEY_2_RESET_DAY=6\n')
            imgapi.OPENAI_ENV = str(root / 'o-reset.env')
            _cst = _tz(_td(hours=8))
            assert [l for l, _ in imgapi.openai_keys(_dt(2026, 11, 25, 22, 0, tzinfo=_cst))] == ['primary', 'secondary']
            assert [l for l, _ in imgapi.openai_keys(_dt(2026, 11, 28, 1, 0, tzinfo=_cst))] == ['secondary', 'primary']
            assert [l for l, _ in imgapi.openai_keys(_dt(2026, 12, 7, 1, 0, tzinfo=_cst))] == ['primary', 'secondary']
            imgapi.OPENAI_ENV = str(root / 'o.env')
            (root / 'g.env').write_text('GEMINI_MODEL=whatever\nexport GEMINI_API_KEY="from-file-key"\n'); imgapi.GEMINI_ENV = str(root / 'g.env'); assert imgapi.gemini_key() == 'from-file-key'
            # Shared admin Bearer Flow-only pool: no Origin/cookie required, archived=1 hidden from web gallery,
            # yields priority to interactive (archived=0) jobs, never claimed by api_only, and preserves exact aspects + model.
            (server.KEYS / 'admin-key').write_text('admin-shared-flow-token-0123456789\n')
            fw.set_auth(True); mode('ok')
            bad_req = urllib.request.Request(base + 'admin/me', headers={'Authorization': 'Bearer wrong-token-00000000'})
            try:
                urllib.request.urlopen(bad_req, timeout=5); raise AssertionError('wrong bearer must 401')
            except urllib.error.HTTPError as he:
                assert he.code == 401
            ok_me = json.loads(urllib.request.urlopen(urllib.request.Request(base + 'admin/me', headers={'Authorization': 'Bearer admin-shared-flow-token-0123456789'}), timeout=5).read())
            assert ok_me.get('ok') is True and ok_me.get('role') == 'owner', ok_me
            up_req = urllib.request.Request(base + 'upload', data=png, method='POST', headers={'Authorization': 'Bearer admin-shared-flow-token-0123456789', 'Content-Type': 'image/png'})
            up_ref = json.loads(urllib.request.urlopen(up_req, timeout=5).read())['id']
            def admin_post(path, payload):
                rq = urllib.request.Request(base + path, data=json.dumps(payload).encode(), method='POST', headers={'Authorization': 'Bearer admin-shared-flow-token-0123456789', 'Content-Type': 'application/json'})
                return json.loads(urllib.request.urlopen(rq, timeout=5).read())
            # Queue archived CLI image (16:9, nano-pro, flow-only) and archived CLI 5s i2v video (16:9, flow-only)
            cli_img = admin_post('create', {'kind': 'image', 'engine': 'flow', 'direct': True, 'aspect': '16:9', 'model': 'nano-pro', 'archived': True, 'slug': 'flow-cli-img', 'prompt': 'cat banner', 'refs': [up_ref], 'request_id': 'cli-flow-img-00000001'})['job']
            cli_vid = admin_post('create', {'kind': 'video', 'engine': 'flow', 'aspect': '16:9', 'archived': True, 'slug': 'flow-cli-vid', 'prompt': 'cat wave', 'shots': [{'prompt': 'cat waves paw', 'seconds': 5, 'frame': up_ref}], 'request_id': 'cli-flow-vid-00000001'})['job']
            assert cli_img['state'] == 'queued' and cli_img['aspect'] == '16:9' and cli_img['engine'] == 'flow'
            assert cli_vid['state'] == 'queued' and cli_vid['aspect'] == '16:9' and cli_vid['seconds'] == 5 and cli_vid['engine'] == 'flow'
            st_chk = json.loads(api('state'))
            assert cli_img['id'] not in {j['id'] for j in st_chk['jobs']} and cli_vid['id'] not in {j['id'] for j in st_chk['jobs']}, 'archived CLI jobs must stay out of main gallery'
            assert fw.claim(api_only=True, allow_overflow=True) is None, 'api_only must never claim engine=flow CLI jobs'
            # Interactive web job (archived=0) submitted AFTER CLI jobs must jump ahead in flow_only claim priority!
            web_vid = json.loads(api('create', {'kind': 'video', 'engine': 'flow', 'aspect': '16:9', 'prompt': 'web priority', 'shots': [{'prompt': 'tea pour', 'seconds': 5}], 'request_id': 'web-prio-vid-00000001'}))['job']
            c1 = fw.claim(flow_only=True); assert c1 and c1['id'] == web_vid['id'], f'web job should preempt archived CLI jobs, got {c1 and c1["id"]}'
            fw.work(c1)
            c2 = fw.claim(flow_only=True); assert c2 and c2['id'] in (cli_img['id'], cli_vid['id']); fw.work(c2)
            c3 = fw.claim(flow_only=True); assert c3 and c3['id'] in (cli_img['id'], cli_vid['id']) and c3['id'] != c2['id']; fw.work(c3)
            assert row(cli_img['id'])['state'] == 'done' and row(cli_vid['id'])['state'] == 'done'
            cr_img = json.loads(urllib.request.urlopen(urllib.request.Request(base + 'creation/' + cli_img['id'], headers={'Authorization': 'Bearer admin-shared-flow-token-0123456789'}), timeout=5).read())['job']
            assert cr_img['state'] == 'done' and cr_img['watch_token']
            png_bytes = urllib.request.urlopen(urllib.request.Request(base + 'media/' + cli_img['id'] + '?download=1', headers={'Authorization': 'Bearer admin-shared-flow-token-0123456789'}), timeout=5).read()
            assert png_bytes.startswith(b'\x89PNG\r\n\x1a\n'), 'admin bearer can download archived CLI image directly'
            logged = calls()
            assert any(a[:2] == ['image', 'i2i'] and '--aspect' in a and a[a.index('--aspect') + 1] == '16:9' and '--model' in a and a[a.index('--model') + 1] == 'nano-pro' for a in logged), logged[-4:]
            assert any(a[:2] == ['video', 'i2v'] and '--duration' in a and a[a.index('--duration') + 1] == '5' and '--aspect' in a and a[a.index('--aspect') + 1] == '16:9' for a in logged), logged[-4:]
            # Gentle Flow pacing, WAF cooldown, and automatic API overflow during cooldown (including engine='flow').
            import flow_pacing, flow_parallel
            clk = [10000.0]
            pc = flow_pacing.FlowPacer(max_per_hour=2, min_gap_sec=180, waf_cooldown_sec=2400, waf_cooldown_max_sec=3600, now_fn=lambda: clk[0])
            assert pc.can_claim('xmj') and pc.slot_status('xmj')['hourly_used'] == 0
            pc.note_call('xmj')
            assert not pc.can_claim('xmj') and pc.slot_status('xmj')['reason'] == '轻缓间隔冷却中'
            clk[0] += 181.0
            assert pc.can_claim('xmj')
            pc.note_call('xmj')
            clk[0] += 200.0
            st_hr = pc.slot_status('xmj')
            assert not st_hr['ready'] and '小时限频冷却中(2/2)' in st_hr['reason'], st_hr
            clk[0] += 3400.0
            assert pc.can_claim('xmj')
            assert pc.note_waf('xmj') == 2400 and not pc.can_claim('xmj') and pc.slot_status('xmj')['reason'] == '风控冷却中'
            clk[0] += 2500.0
            assert pc.can_claim('xmj') and pc.note_waf('xmj') == 3600   # repeat WAF within 2h escalates to 60m
            clk[0] += 3601.0; pc.note_call('xmj'); clk[0] += 181.0
            assert pc.note_waf('xmj') == 2400   # healthy call resets WAF streak
            ps = fw.FlowSlot('xmj', str(root)); ps.signed_in = True; plock = threading.Lock()
            assert pc.pool_state([ps], plock)[:2] == (True, True)
            clk[0] += 2401.0; ps.busy = True
            assert pc.pool_state([ps], plock) == (True, False, '')   # running normally != cooling
            ps.busy = False; assert pc.pool_state([ps], plock) == (False, False, '')
            # run_slot_tick skips Flow claiming while cooling and syncs cooldown status to flow_status.accounts.
            pc.note_waf('xmj'); claim_hits = []
            with patch.object(fw, 'PACER', pc):
                did_c, _, _ = flow_parallel.run_slot_tick(
                    ps, [ps], plock, stopping=threading.Event(), next_auth=9e18, next_credits=9e18,
                    auth_every=600, signed_out_every=30, credits_every=600, credits_retry=300,
                    check_auth_fn=lambda *a, **k: True, check_credits_fn=lambda *a, **k: 24000,
                    claim_fn=lambda **k: claim_hits.append(k) or None, work_fn=lambda *a, **k: None,
                    sync_slots_fn=fw.sync_slots, can_claim_fn=lambda s: pc.can_claim(s.name),
                )
            assert not did_c and not claim_hits
            ac0 = json.loads(api('state'))['flow']['accounts'][0]
            assert ac0['cooldown_reason'] == '风控冷却中' and ac0['cooling_until'] > 0, ac0
            # End-to-end WAF refusal & cooldown API overflow for engine='flow' image (Vertex-first preserves 16:9!) and video.
            imgapi.VERTEX_KEYS_DIR = str(vdir); imgapi.VERTEX_SA_FILE = ''; imgapi._vertex_tok.update(token='', exp=0.0, src='')
            os.environ['GEMINI_API_KEY'] = GKEY; am.update(vertex='ok', gemini='ok', openai='ok', vvideo='ok', video='ok', vtok='ok')
            fw.PACER.reset(); fw.set_auth(True); mode('waf'); seen_req.clear()
            img('waf-flow-img', engine='flow', aspect='16:9')
            j_wi = fw.claim(flow_only=True); assert j_wi and j_wi['id'] == 'waf-flow-img'
            fw.work(j_wi)
            r_wi = row('waf-flow-img')
            assert r_wi['state'] == 'done' and 'Vertex AI' in (r_wi['gpu'] or '') and '风控' in (r_wi['note'] or ''), dict(r_wi)
            assert not any(x[0].endswith('/images/generations') for x in seen_req), 'engine=flow image overflow uses Vertex before OpenAI to keep 16:9'
            assert fw.signed_in() is True and not fw.PACER.can_claim(fw.PROFILE), 'WAF cooldown keeps login valid while pausing Flow slot'
            fw.PACER.reset(); add('waf-flow-vid', 'flow', [{'seconds': 10, 'prompt': 'lantern rain'}]); colset('waf-flow-vid', engine='flow')
            j_wv = fw.claim(flow_only=True); assert j_wv and j_wv['id'] == 'waf-flow-vid'
            fw.work(j_wv)
            r_wv = row('waf-flow-vid')
            assert r_wv['state'] == 'done' and fw.videoapi.VERTEX_NAME in (r_wv['gpu'] or '') and not fw.PACER.can_claim(fw.PROFILE), dict(r_wv)
            # Pre-charge Flow UI/migrated-host exit 27 (image) & exit 37 (video) fail over to API without triggering WAF cooldown or auth loss.
            fw.PACER.reset(); mode('exit27'); img('e27-flow-img', engine='flow', aspect='16:9')
            fw.work(fw.claim(flow_only=True))
            assert row('e27-flow-img')['state'] == 'done' and 'Vertex AI' in (row('e27-flow-img')['gpu'] or '') and fw.PACER.can_claim(fw.PROFILE) and fw.signed_in()
            mode('exit37'); add('e37-flow-vid', 'flow', [{'seconds': 10, 'prompt': 'harbor dusk'}]); colset('e37-flow-vid', engine='flow')
            fw.work(fw.claim(flow_only=True))
            assert row('e37-flow-vid')['state'] == 'done' and fw.videoapi.VERTEX_NAME in (row('e37-flow-vid')['gpu'] or '') and fw.PACER.can_claim(fw.PROFILE) and fw.signed_in()
            # Cooldown overflow claims queued engine='flow' image & video without touching gflow.
            img('cool-flow-img', engine='flow', aspect='16:9')
            add('cool-flow-vid', 'flow', [{'seconds': 10, 'prompt': 'bamboo mist'}]); colset('cool-flow-vid', engine='flow')
            assert fw.claim(api_only=True, allow_overflow=True, allow_cooldown_overflow=False) is None
            j_ci = fw.claim(api_only=True, allow_overflow=True, allow_cooldown_overflow=True)
            assert j_ci and j_ci['id'] == 'cool-flow-img'; fw.work(j_ci, force_api=True, overflow_reason='Flow 风控冷却中，已自动转 Vertex AI / 图像 API 生成')
            assert row('cool-flow-img')['state'] == 'done' and 'Vertex AI' in (row('cool-flow-img')['gpu'] or '')
            j_cv = fw.claim(api_only=True, allow_overflow=True, allow_cooldown_overflow=True)
            assert j_cv and j_cv['id'] == 'cool-flow-vid'; fw.work(j_cv, force_api=True, overflow_reason='Flow 风控冷却中，已自动转 Vertex AI 视频生成')
            assert row('cool-flow-vid')['state'] == 'done' and fw.videoapi.VERTEX_NAME in (row('cool-flow-vid')['gpu'] or '')
            # seed_from_db restores recent 1h Flow calls and ignores stale WAF older than latest OK.
            pc_seed = flow_pacing.FlowPacer(max_per_hour=8, min_gap_sec=180, waf_cooldown_sec=2400)
            pc_seed.seed_from_db(server.ro_db, fw.PROFILE)
            assert pc_seed.slot_status(fw.PROFILE)['hourly_used'] >= 1
            # 16:9 / 9:16 auto images must route Vertex->Gemini first (never OpenAI square fallback); FLOW_IMAGE_VIA_API routes engine='flow' images to API while keeping Flow dedicated to video & 4K refine.
            img('auto-169', engine='auto', aspect='16:9'); img('auto-916', engine='auto', aspect='9:16'); seen_req.clear()
            for jid_w in ('auto-169', 'auto-916'):
                jw = fw.claim(api_only=True, allow_overflow=False); assert jw and jw['id'] == jid_w and 'Vertex AI' in (jw['gpu'] or ''), dict(jw or {})
                fw.work(jw, force_api=True, overflow_reason='')
                assert row(jid_w)['state'] == 'done' and 'Vertex AI' in (row(jid_w)['gpu'] or ''), dict(row(jid_w))
            assert not any('/images/' in x[0] for x in seen_req), '16:9 and 9:16 auto images must skip OpenAI to preserve exact aspect'
            img('fimg-via-api', engine='flow', aspect='16:9'); add('fvid-stay-flow', 'flow', [{'seconds': 5, 'prompt': 'mist river'}]); colset('fvid-stay-flow', engine='flow')
            with patch.object(fw, 'FLOW_IMAGE_VIA_API', True):
                assert fw.claim(flow_only=True)['id'] == 'fvid-stay-flow'
                assert fw.claim(flow_only=True) is None, 'FLOW_IMAGE_VIA_API keeps normal engine=flow images off Flow browser slots'
                j_fa = fw.claim(api_only=True, allow_overflow=False, allow_cooldown_overflow=False)
                assert j_fa and j_fa['id'] == 'fimg-via-api' and 'Vertex AI' in (j_fa['gpu'] or ''), dict(j_fa or {})
                fw.work(j_fa, force_api=True, overflow_reason=flow_pacing.overflow_note('flow', True, True, '', True, True, flow_image_via_api=True))
                assert row('fimg-via-api')['state'] == 'done' and 'Vertex AI' in (row('fimg-via-api')['gpu'] or '') and not row('fimg-via-api')['note'], dict(row('fimg-via-api'))
            with server.db() as c: c.execute("UPDATE jobs SET state='cancelled' WHERE id='fvid-stay-flow'")
            imgapi.VERTEX_KEYS_DIR = str(root / 'no-vertex'); imgapi.VERTEX_SA_FILE = str(root / 'no-sa.json'); imgapi._vertex_tok.update(token='', exp=0.0, src='')
            os.environ.pop('GEMINI_API_KEY', None); fw.PACER.reset()
        dump = json.dumps([list(map(str, x)) for x in sqlite3.connect(root / 'studio.sqlite').execute('SELECT * FROM jobs')], ensure_ascii=False)
        assert not any(k in dump for k in (GKEY, OKEY, OKEY2, VKEY, VKEY2, VTOK)), 'API keys never reach job rows'
        assert not any(k.encode() in p_.encode() for k in (GKEY, OKEY, OKEY2, VKEY, VKEY2, VTOK) for p_ in [x[0] for x in seen_req]), 'keys are never in a URL'
        http.shutdown()
    print('PASS engine picker + Flow->API->H3 auto chain, no-login uploads/refs/inspire/custom shots, capped clips, continuity, resume without re-billing, session renew/health, media served by media.py')

if __name__ == '__main__':
    run()
