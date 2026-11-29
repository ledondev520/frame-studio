#!/usr/bin/env python3
"""Regression tests for clean80 performance, concurrency, and correctness fixes."""
import contextlib, hashlib, http.client, io, json, subprocess, sys, tempfile, threading, time, urllib.error, urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import db_runtime, director, fleet, imgapi, inspire_fast, media, prompt_compiler as pc, server
import storyboard, storyboard_export as sb_exp, usage_ledger


def _req(port, method, path, body=None, headers=None):
    conn = http.client.HTTPConnection('127.0.0.1', port, timeout=15)
    hdrs = {'Origin': server.PUBLIC_ORIGIN}
    if headers:
        hdrs.update(headers)
    raw = None
    if body is not None:
        raw = json.dumps(body).encode('utf-8')
        hdrs['Content-Type'] = 'application/json'
    conn.request(method, path, body=raw, headers=hdrs)
    resp = conn.getresponse()
    data = resp.read()
    sc = resp.getheader('Set-Cookie')
    conn.close()
    return resp.status, data, sc


def _make_mp4(dest, size='160x284', dur='1.2', color='blue'):
    subprocess.run(
        [
            'ffmpeg', '-y', '-nostdin', '-loglevel', 'error',
            '-f', 'lavfi', '-i', f'color=c={color}:s={size}:d={dur}:r=24',
            '-f', 'lavfi', '-i', f'sine=frequency=440:duration={dur}',
            '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-shortest', str(dest),
        ],
        check=True,
    )
    return dest.read_bytes()


def _sample_bible():
    return pc.normalize_bible({
        'one_liner': 'Matte brass bottle in crisp light',
        'product_block': '50ml amber frosted glass bottle with brushed brass cap',
        'lighting_spec': 'Reverse-key directional lighting from camera left',
        'palette_60_30_10': ['#1A1C1E', '#C6C0B4', '#D97724'],
        'rules': 'Bottle upright; label readable.',
    })


def _sample_shot(sid='SHOT-001', title='Opening Hook', vjid=''):
    return {
        'id': sid, 'beat_role': 'hook', 'title': title, 'seconds': 4,
        'shot_size': 'CU', 'angle': 'Eye-Level', 'lens': '85mm',
        'camera_move': 'Dolly-In', 'lighting': 'Reverse-Key', 'transition_out': 'Cut',
        'blocking': 'Bottle centered on slate plinth.', 'gen_mode': 'first_last',
        'keyframe_prompt': 'Amber glass bottle catching side key.',
        'end_keyframe_prompt': 'Tight glow across brass cap rim.',
        'motion_prompt': 'Slow dolly push toward brass cap.',
        'audio': {'mode': 'separate', 'vo': '', 'sfx': 'glass resonance', 'bgm': 'soft cello'},
        'video_job_id': vjid,
    }


def test_prompt_compiler_fast_paths():
    bible = _sample_bible()
    cur_bhash = pc.compute_bible_hash(bible)
    shot = _sample_shot()
    assert pc.compute_shot_hash(shot, bible) == pc.compute_shot_hash(shot, bible_hash=cur_bhash)

    ref_norm = storyboard._normalize_shot(shot, 0, bible, has_refs=True, lang='zh', _normalized_bible=False)
    norm_calls = []
    hash_calls = []
    orig_norm = pc.normalize_bible
    orig_bhash = pc.compute_bible_hash

    with patch.object(pc, 'normalize_bible', side_effect=lambda *a, **kw: (norm_calls.append(1), orig_norm(*a, **kw))[1]), \
         patch.object(pc, 'compute_bible_hash', side_effect=lambda *a, **kw: (hash_calls.append(1), orig_bhash(*a, **kw))[1]):
        fast_norm = storyboard._normalize_shot(shot, 0, bible, has_refs=True, lang='zh', _normalized_bible=True)

    assert len(norm_calls) == 0, f'Expected 0 normalize_bible calls, got {len(norm_calls)}'
    assert len(hash_calls) == 0, f'Expected 0 compute_bible_hash calls, got {len(hash_calls)}'
    for k in ('input_hash', 'compiled_image_prompt', 'compiled_end_image_prompt', 'compiled_video_prompt', 'compiled_h3_prompt'):
        assert fast_norm[k] == ref_norm[k], (k, fast_norm[k], ref_norm[k])
    print('PASS prompt_compiler precomputed bible_hash + _normalized fast path')


def test_gemini_stream_plan_fixes():
    body = {'contents': [{'role': 'user', 'parts': [{'text': 'plan'}]}], 'generationConfig': {'responseMimeType': 'application/json'}}

    # 1. Incremental O(L) chunk parsing (zero _extract_partial_plan calls)
    plan_obj = {
        'director_statement': 'Sharp tabletop lighting.',
        'shots': [
            {'beat_role': 'hook', 'title': f'Shot {i}', 'seconds': 4, 'shot_size': 'CU',
             'angle': 'Eye-Level', 'lens': '50mm', 'camera_move': 'Dolly-In', 'lighting': 'Reverse-Key',
             'transition_out': 'Cut', 'blocking': 'Center', 'gen_mode': 'first_frame',
             'keyframe_prompt': f'Key {i}', 'motion_prompt': f'Move {i}',
             'audio': {'vo': '', 'sfx': 'click', 'bgm': 'pad'}}
            for i in range(1, 5)
        ],
    }
    raw_json = json.dumps(plan_obj, ensure_ascii=False)
    sse_lines = []
    for i in range(0, len(raw_json), 20):
        piece = raw_json[i:i + 20]
        ev = {'candidates': [{'content': {'parts': [{'text': piece}]}}], 'usageMetadata': {'promptTokenCount': 10, 'candidatesTokenCount': 20}}
        sse_lines.append(b'data: ' + json.dumps(ev).encode('utf-8') + b'\n')
    sse_lines.append(b'data: [DONE]\n')

    class _FakeResp:
        def __init__(self, lines):
            self._lines, self.closed = list(lines), False
        def __enter__(self): return self
        def __exit__(self, *a): self.closed = True; return False
        def __iter__(self):
            for ln in self._lines:
                if self.closed: break
                yield ln
        def close(self): self.closed = True

    events = []
    with patch.object(imgapi, 'sticky_gemini_keys', return_value=[('k0', 'secret0')]), \
         patch.object(urllib.request, 'urlopen', side_effect=lambda req, timeout=55: _FakeResp(sse_lines)), \
         patch.object(storyboard, '_extract_partial_plan', side_effect=AssertionError('must not call O(L^2) _extract_partial_plan')):
        res = storyboard.plan_storyboard(
            {'brief': 'Amber perfume', 'direction': {'title': 'Noir'}, 'total_seconds': 15},
            Path('/tmp'), None, server.fail, on_event=events.append,
        )
    assert len(res['shots']) == 4, res
    assert any(e['type'] == 'statement' and e['director_statement'] == 'Sharp tabletop lighting.' for e in events), events
    assert [e['index'] for e in events if e['type'] == 'shot'] == [0, 1, 2, 3], events

    # 2. Client disconnect (BrokenPipeError) -> no key cooling, no fallback _gemini_json_call, open_resps closed
    cooled = []
    fb_called = []
    opened = []

    def _open_disconnect(req, timeout=55):
        r = _FakeResp(sse_lines)
        opened.append(r)
        return r

    def _boom_chunk(_chunk):
        raise BrokenPipeError('client gone')

    with patch.object(imgapi, 'sticky_gemini_keys', return_value=[('k0', 's0'), ('k1', 's1')]), \
         patch.object(imgapi, 'cool_gemini_key', side_effect=lambda lbl, sec=20: cooled.append((lbl, sec))), \
         patch.object(storyboard, '_gemini_json_call', side_effect=lambda *a, **kw: (fb_called.append(1), (None, None))[1]), \
         patch.object(urllib.request, 'urlopen', side_effect=_open_disconnect):
        p_out, u_out = storyboard._gemini_stream_plan(Path('/tmp'), body, on_chunk=_boom_chunk, hedge_delay=5.0)
    assert p_out is None and u_out is None, (p_out, u_out)
    assert cooled == [], f'Client disconnect must not cool healthy keys: {cooled}'
    assert fb_called == [], 'Client disconnect must skip fallback _gemini_json_call'
    time.sleep(0.05)
    assert all(r.closed for r in opened), 'All open responses must be closed'

    # 3. director.BlockedError -> must NOT cool healthy key
    blocked_sse = [b'data: ' + json.dumps({'promptFeedback': {'blockReason': 'SAFETY'}}).encode() + b'\n']
    cooled.clear()
    with patch.object(imgapi, 'sticky_gemini_keys', return_value=[('k0', 's0')]), \
         patch.object(imgapi, 'cool_gemini_key', side_effect=lambda lbl, sec=20: cooled.append((lbl, sec))), \
         patch.object(storyboard, '_gemini_json_call', return_value=(None, None)), \
         patch.object(urllib.request, 'urlopen', side_effect=lambda req, timeout=55: _FakeResp(blocked_sse)):
        storyboard._gemini_stream_plan(Path('/tmp'), body, hedge_delay=5.0)
    assert cooled == [], f'BlockedError must not cool healthy key: {cooled}'

    # 4. Slot 0 fast-fail (429) -> slot 1 wakes immediately without sleeping 5.0s hedge_delay
    call_n = [0]

    def _open_fastfail(req, timeout=55):
        idx = call_n[0]
        call_n[0] += 1
        if idx == 0:
            time.sleep(0.03)
            raise urllib.error.HTTPError(req.full_url, 429, 'rate limit', {}, io.BytesIO(b''))
        return _FakeResp(sse_lines)

    t0 = time.monotonic()
    with patch.object(imgapi, 'sticky_gemini_keys', return_value=[('k0', 's0'), ('k1', 's1')]), \
         patch.object(imgapi, 'cool_gemini_key'), \
         patch.object(inspire_fast, '_next_rot', return_value=0), \
         patch.object(urllib.request, 'urlopen', side_effect=_open_fastfail):
        p_ff, u_ff = storyboard._gemini_stream_plan(Path('/tmp'), body, hedge_delay=5.0)
    elapsed = time.monotonic() - t0
    assert p_ff is not None and elapsed < 1.2, f'Slot 1 should wake fast on slot 0 429, took {elapsed:.2f}s'
    print(f'PASS _gemini_stream_plan O(L) chunk parse, disconnect abort, BlockedError no-cool, fast-fail wakeup ({elapsed*1000:.0f}ms)')


def test_media_qc_and_smooth_stitch():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        c1 = root / 'c1.mp4'
        c2 = root / 'c2.mp4'
        c_hi = root / 'c_hi.mp4'
        out1 = root / 'out1.mp4'
        out2 = root / 'out2.mp4'
        _make_mp4(c1, '160x284', '1.0', 'red')
        _make_mp4(c2, '160x284', '1.0', 'blue')
        _make_mp4(c_hi, '320x568', '1.0', 'green')

        # Track FFMPEG_SLOTS acquisition and ffmpeg args in run_media_qc
        slot_entries = []
        orig_sem = media.FFMPEG_SLOTS

        class _TrackSem:
            def __enter__(self): slot_entries.append('enter'); return orig_sem.__enter__()
            def __exit__(self, *a): slot_entries.append('exit'); return orig_sem.__exit__(*a)

        cmds = []
        orig_run = subprocess.run

        def _spy_run(cmd, *a, **kw):
            cmds.append(list(cmd))
            return orig_run(cmd, *a, **kw)

        with patch.object(media, 'FFMPEG_SLOTS', _TrackSem()), patch.object(subprocess, 'run', side_effect=_spy_run):
            qc = sb_exp.run_media_qc(c1)
        assert qc['checked'] and qc['passed'], qc
        assert slot_entries == ['enter', 'exit'], slot_entries
        ff_cmds = [c for c in cmds if Path(c[0]).name == 'ffmpeg']
        assert len(ff_cmds) == 1, ff_cmds
        for flag in ('-nostdin', '-vn', '-threads'):
            assert flag in ff_cmds[0], ff_cmds[0]
        assert ff_cmds[0][ff_cmds[0].index('-threads') + 1] == '2', ff_cmds[0]

        # Track FFMPEG_SLOTS in stitch_smooth_audio (same spec -> smooth_audio_copy)
        slot_entries.clear()
        with patch.object(media, 'FFMPEG_SLOTS', _TrackSem()):
            info1 = sb_exp.stitch_smooth_audio([c1, c2], out1)
        assert info1['mode'] == 'smooth_audio_copy' and out1.is_file(), info1
        assert slot_entries == ['enter', 'exit'], slot_entries

        # Fallback (mixed resolutions) must NOT re-probe clips (2 _stream_sig calls, not 4!) and uses FFMPEG_SLOTS
        slot_entries.clear()
        probe_calls = []
        orig_sig = media._stream_sig

        def _spy_sig(p):
            probe_calls.append(str(p))
            return orig_sig(p)

        with patch.object(media, 'FFMPEG_SLOTS', _TrackSem()), patch.object(media, '_stream_sig', side_effect=_spy_sig):
            info2 = sb_exp.stitch_smooth_audio([c1, c_hi], out2)
        assert info2['mode'] == 'crf15_master' and info2['w'] == 320 and info2['h'] == 568 and out2.is_file(), info2
        assert len(probe_calls) == 2, f'Expected 2 _stream_sig probes (no re-probe on fallback), got {len(probe_calls)}'
        assert slot_entries == ['enter', 'exit'], slot_entries
    print('PASS storyboard_export run_media_qc (-vn/-nostdin/-threads 2 + FFMPEG_SLOTS) & stitch_smooth_audio no-reprobe')


def test_http_routes_concurrency_and_batching():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        old_data, old_keys, old_orig, old_pub = server.DATA, server.KEYS, server.ORIGIN, server.PUBLIC_ORIGIN
        server.DATA = root / 'data'
        server.KEYS = root / 'keys'
        server.KEYS.mkdir(parents=True, exist_ok=True)
        server.ORIGIN = 'http://127.0.0.1'
        server.PUBLIC_ORIGIN = 'http://127.0.0.1'
        (server.KEYS / 'worker-key').write_text('wk-secret-test-key\n')
        (server.KEYS / 'admin-users.json').write_text(
            json.dumps({'boss': usage_ledger.make_password_hash('pass1234', iterations=10000)})
        )
        server.setup()

        # Verify partial & ordering indexes exist + EXPLAIN QUERY PLAN uses partial covering indexes
        with server.ro_db() as rc:
            idxs = {r[0] for r in rc.execute("SELECT name FROM sqlite_master WHERE type='index'")}
            for want in ('sf_active_ref_idx', 'sn_unresolved_ref_idx', 'sf_sb_created_idx', 'sn_sb_created_idx'):
                assert want in idxs, (want, idxs)
            qp_sf = ' '.join(str(r[3]) for r in rc.execute(
                "EXPLAIN QUERY PLAN SELECT ref_id FROM shot_frames WHERE active=1 AND ref_id IS NOT NULL AND ref_id!=''"
            ).fetchall())
            qp_sn = ' '.join(str(r[3]) for r in rc.execute(
                "EXPLAIN QUERY PLAN SELECT frame_ref FROM shot_notes WHERE resolved=0 AND frame_ref IS NOT NULL AND frame_ref!=''"
            ).fetchall())
            assert 'sf_active_ref_idx' in qp_sf, qp_sf
            assert 'sn_unresolved_ref_idx' in qp_sn, qp_sn

        httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        port = httpd.server_address[1]
        th = threading.Thread(target=httpd.serve_forever, daemon=True)
        th.start()
        try:
            # 1. /api/login: verify_admin MUST run outside write lock (competing rw_db write inside verify_admin succeeds!)
            orig_verify = usage_ledger.verify_admin
            competing_write_ok = []

            def _verify_and_write(keys_dir, u, p):
                with db_runtime.rw_db(server._db_path(), timeout=0.2) as wc:
                    wc.execute("INSERT OR REPLACE INTO drafts(id,data,updated) VALUES(1,'{}',1)")
                competing_write_ok.append(True)
                return orig_verify(keys_dir, u, p)

            with patch.object(usage_ledger, 'verify_admin', side_effect=_verify_and_write):
                st, raw, sc = _req(port, 'POST', '/api/login', {'username': 'boss', 'password': 'pass1234'})
            assert st == 200 and competing_write_ok == [True], (st, raw, competing_write_ok)
            admin_cookie = sc.split(';', 1)[0]

            # 2. /api/admin/me|usage|usage.csv: must NEVER call server.db() (read-only ro_db only)
            with patch.object(server, 'db', side_effect=AssertionError('admin GET must use ro_db, not db')):
                for ep in ('/api/admin/me', '/api/admin/usage', '/api/admin/usage.csv'):
                    st, _, _ = _req(port, 'GET', ep, headers={'Cookie': admin_cookie})
                    assert st == 200, (ep, st)

            # 3. /api/storyboard/plan NDJSON error uses str(exc), NOT exc.message
            with patch.object(storyboard, 'plan_storyboard', side_effect=lambda *a, **kw: server.fail(502, '流式错误测试')):
                st, raw, _ = _req(
                    port, 'POST', '/api/storyboard/plan',
                    {'topic_id': 't1', 'direction_id': 'dir-err-01', 'brief': 'test'},
                    headers={'Cookie': admin_cookie, 'Accept': 'application/x-ndjson'},
                )
            assert st == 200, (st, raw)
            evs = [json.loads(ln) for ln in raw.decode().splitlines() if ln.strip()]
            assert any(e.get('type') == 'error' and e.get('error') == '流式错误测试' for e in evs), evs

            # 4. /api/storyboard/revise preserves concurrent edits + video_job_id bindings on other shots
            bible = _sample_bible()
            st, raw, _ = _req(
                port, 'POST', '/api/storyboard/save',
                {'topic_id': 't-rev', 'direction_id': 'dir-rev-01', 'title': 'RevTest', 'bible': bible,
                 'shots': [_sample_shot('SHOT-001', 'Original 1'), _sample_shot('SHOT-002', 'Original 2')]},
                headers={'Cookie': admin_cookie},
            )
            assert st == 200, (st, raw)
            sb_id = json.loads(raw)['storyboard']['id']

            def _revise_with_concurrent_write(data, shot_id, feedback, b, has_refs, keys, lang, fail):
                # Simulate a concurrent writer modifying SHOT-002 & binding video_job_id while LLM runs
                with server.db() as wc:
                    cur_row = wc.execute('SELECT data FROM storyboards WHERE id=?', (sb_id,)).fetchone()
                    cur_d = json.loads(cur_row['data'])
                    cur_d['shots'][1]['title'] = 'Concurrent Shot 2'
                    cur_d['shots'][1]['video_job_id'] = 'vid-concurrent-02'
                    cur_d['shots'][1]['video_input_hash'] = 'hash-conc-02'
                    wc.execute('UPDATE storyboards SET data=? WHERE id=?', (server.pack(cur_d), sb_id))
                upd = storyboard._normalize_shot({**data['shots'][0], 'title': 'Revised Shot 1'}, 0, b, _normalized_bible=True)
                return upd, {'provider': 'gemini', 'model': 'gemini-3.8-flash', 'key_label': 'k0'}

            with patch.object(storyboard, 'revise_shot_with_ai', side_effect=_revise_with_concurrent_write):
                st, raw, _ = _req(
                    port, 'POST', '/api/storyboard/revise',
                    {'direction_id': 'dir-rev-01', 'shot_id': 'SHOT-001', 'feedback': 'Make shot 1 tighter'},
                    headers={'Cookie': admin_cookie},
                )
            assert st == 200, (st, raw)
            rev_shots = json.loads(raw)['storyboard']['shots']
            assert rev_shots[0]['title'] == 'Revised Shot 1', rev_shots[0]
            assert rev_shots[1]['title'] == 'Concurrent Shot 2', rev_shots[1]
            assert rev_shots[1]['video_job_id'] == 'vid-concurrent-02', rev_shots[1]

            # 5. Batched GET /api/storyboard/topic/<tid>, GET /api/storyboard/<dir>/otio, and _hydrate_sb_jobs fleet_ctx
            mp4_bytes = _make_mp4(root / 'clip.mp4', '160x284', '1.0', 'blue')
            mp4_sha = hashlib.sha256(mp4_bytes).hexdigest()
            t = server.now()
            with server.db() as c:
                for i in range(6):
                    jid = f'otiojob{i:02d}'
                    media.path(server.DATA, jid, False).write_bytes(mp4_bytes)
                    c.execute(
                        "INSERT INTO jobs(id,visitor,brief,prompt,seconds,total_seconds,state,progress,shots,aspect,renderer,engine,precision,media_sha,created,updated) "
                        "VALUES(?,NULL,'clip','clip',4,4,'done',100,'[]','portrait','flow','auto','quantized',?,?,?)",
                        (jid, mp4_sha, t, t),
                    )
                for i in range(3):
                    c.execute(
                        "INSERT INTO jobs(id,visitor,brief,prompt,seconds,total_seconds,state,progress,shots,aspect,renderer,engine,precision,created,updated) "
                        "VALUES(?,NULL,'q','q',5,5,'queued',0,'[]','landscape','h3','h3','quantized',?,?)",
                        (f'qjob{i:02d}', t + i, t + i),
                    )
            for idx in range(8):
                shots_k = [_sample_shot(f'SHOT-{j+1:03d}', f'S{j}', vjid=(f'otiojob{j:02d}' if idx == 0 else f'qjob{j%3:02d}')) for j in range(6)]
                st, raw, _ = _req(
                    port, 'POST', '/api/storyboard/save',
                    {'topic_id': 't-batch', 'direction_id': f'dir-batch-{idx:02d}', 'bible': bible, 'shots': shots_k},
                    headers={'Cookie': admin_cookie},
                )
                assert st == 200, (st, raw)

            sql_log, in_ro, ready_in_ro = [], [False], []
            orig_ro, orig_ready, orig_sctx = server.ro_db, media.ready, fleet.state_context

            @contextlib.contextmanager
            def _track_ro():
                with orig_ro() as c:
                    c.set_trace_callback(sql_log.append)
                    in_ro[0] = True
                    try:
                        yield c
                    finally:
                        in_ro[0] = False
                        c.set_trace_callback(None)

            def _spy_ready(*a, **kw):
                ready_in_ro.append(in_ro[0])
                return orig_ready(*a, **kw)

            ctx_calls = []
            with patch.object(server, 'ro_db', _track_ro), \
                 patch.object(fleet, 'state_context', side_effect=lambda *a, **kw: (ctx_calls.append(1), orig_sctx(*a, **kw))[1]), \
                 patch.object(fleet, 'queue_position', side_effect=AssertionError('must use fleet_ctx, not per-job queue_position')):
                st, raw, _ = _req(port, 'GET', '/api/storyboard/topic/t-batch', headers={'Cookie': admin_cookie})
            assert st == 200 and len(json.loads(raw)['storyboards']) == 8, (st, raw)
            sf_q = [q for q in sql_log if 'FROM shot_frames' in q]
            sn_q = [q for q in sql_log if 'FROM shot_notes' in q]
            assert len(sf_q) == 1 and len(sn_q) == 1, f'Expected 1 batched query each, got frames={len(sf_q)} notes={len(sn_q)}'
            assert len(ctx_calls) == 1, f'Expected 1 fleet.state_context call, got {len(ctx_calls)}'

            # OTIO batched jobs SELECT + media.ready() outside ro_db
            sql_log.clear()
            with patch.object(server, 'ro_db', _track_ro), patch.object(media, 'ready', side_effect=_spy_ready):
                st, raw, _ = _req(port, 'GET', '/api/storyboard/dir-batch-00/otio', headers={'Cookie': admin_cookie})
            assert st == 200, (st, raw)
            job_q = [q for q in sql_log if 'FROM jobs' in q]
            assert len(job_q) == 1 and 'IN (' in job_q[0], job_q
            assert ready_in_ro and not any(ready_in_ro), f'media.ready() must run outside ro_db: {ready_in_ro}'

            # 6. /api/worker/update sets GCS_SYNC_WAKE AFTER commit; /api/worker/media-pending runs media.pending on ro_db
            with server.db() as c:
                c.execute(
                    "INSERT INTO jobs(id,prompt,shots,seconds,state,progress,wid,lease,deadline,created,updated,precision,renderer) "
                    "VALUES('wjob1','p','[]',5,'running',10,'dev1','lease-tok-1',?,?,?,'quantized','h3')",
                    (t + 600, t, t),
                )
            seen_state_on_wake = []
            orig_wake_set = media.GCS_SYNC_WAKE.set

            def _wake_spy():
                with server.ro_db() as rc:
                    r = rc.execute("SELECT state FROM jobs WHERE id='wjob1'").fetchone()
                    seen_state_on_wake.append(r['state'] if r else None)
                orig_wake_set()

            wk_hdr = {'Authorization': 'Bearer wk-secret-test-key'}
            gcs_url = 'gcs://my-bucket/media/' + ('a' * 64) + '.mp4'
            with patch.object(media.GCS_SYNC_WAKE, 'set', side_effect=_wake_spy):
                st, raw, _ = _req(
                    port, 'POST', '/api/worker/update',
                    {'worker_id': 'dev1', 'gpu': 'A100', 'id': 'wjob1', 'lease_token': 'lease-tok-1', 'state': 'done', 'result_url': gcs_url},
                    headers=wk_hdr,
                )
            assert st == 200 and seen_state_on_wake == ['done'], (st, raw, seen_state_on_wake)

            pending_ro = []
            orig_pending = media.pending

            def _spy_pending(c, data):
                pending_ro.append(c.execute('PRAGMA query_only').fetchone()[0])
                return orig_pending(c, data)

            with patch.object(media, 'pending', side_effect=_spy_pending):
                st, raw, _ = _req(port, 'POST', '/api/worker/media-pending', {'worker_id': 'dev1', 'gpu': 'A100'}, headers=wk_hdr)
            assert st == 200 and pending_ro == [1], (st, raw, pending_ro)

            # 7. /api/refine & /api/refine/prewarm UDS wakeup ('refine_gpu' and 'flow')
            with server.db() as c:
                c.execute("INSERT OR REPLACE INTO flow_status(id,seen,auth,model,image_model,cap,video_api,image_gemini,image_openai) VALUES(1,?,1,'omni','nano',50,1,1,1)", (t,))
            with db_runtime.WakeChannel(db_runtime.wake_socket_path(server.DATA, 'refine_gpu')) as ch_rg, \
                 db_runtime.WakeChannel(db_runtime.wake_socket_path(server.DATA, 'flow')) as ch_fl:
                st, raw, _ = _req(port, 'POST', '/api/refine/prewarm', {}, headers={'Cookie': admin_cookie})
                assert st == 200 and ch_rg.wait(0.5), (st, raw)

                st, raw, _ = _req(port, 'POST', '/api/refine', {'source_job_id': 'otiojob00', 'mode': 'upscale', 'target_res': '2k'}, headers={'Cookie': admin_cookie})
                assert st == 200 and ch_rg.wait(0.5), (st, raw)

                with patch.object(inspire_fast, '_call_fast_json', return_value=({'prompts': ['高阶胶片'], 'summary': 'ok'}, {'provider': 'gemini', 'model': 'gemini-4-neon'})):
                    st, raw, _ = _req(port, 'POST', '/api/refine', {'source_job_id': 'otiojob00', 'mode': 'remaster', 'note': 'film'}, headers={'Cookie': admin_cookie})
                assert st == 200 and ch_fl.wait(0.5), (st, raw)

            # 8. /api/director & /api/inspire prompt cache uses cache_peek on ro_db, single db() on hit
            with patch.object(usage_ledger, 'cache_get', side_effect=AssertionError('must use cache_peek on ro_db, not cache_get')):
                with patch.object(director, 'plan', return_value={'shots': [{'prompt': 'p1', 'seconds': 5}], 'model': 'm1', 'route': 'story', 'quality': 'standard'}):
                    st1, raw1, _ = _req(port, 'POST', '/api/director', {'prompt': 'cache-test-dir', 'seconds': 5}, headers={'Cookie': admin_cookie})
                    assert st1 == 200, (st1, raw1)
                with patch.object(director, 'plan', side_effect=AssertionError('cache hit must not call director.plan')):
                    st2, raw2, _ = _req(port, 'POST', '/api/director', {'prompt': 'cache-test-dir', 'seconds': 5}, headers={'Cookie': admin_cookie})
                    assert st2 == 200 and json.loads(raw2)['model'] == 'm1', (st2, raw2)
                insp_res = {'topic_title': 'T', 'diagnosis': 'D', 'style_anchor': '16:9 clean', 'angles': [{'title': 'A1'}]}
                with patch.object(director, 'inspire', return_value=insp_res):
                    sti1, rawi1, _ = _req(port, 'POST', '/api/inspire', {'brief': 'cache-test-insp'}, headers={'Cookie': admin_cookie})
                    assert sti1 == 200, (sti1, rawi1)
                with patch.object(director, 'inspire', side_effect=AssertionError('cache hit must not call director.inspire')):
                    sti2, rawi2, _ = _req(port, 'POST', '/api/inspire', {'brief': 'cache-test-insp'}, headers={'Cookie': admin_cookie})
                    assert sti2 == 200 and json.loads(rawi2)['topic_title'] == 'T', (sti2, rawi2)
            with server.ro_db() as rc:
                hits_d = rc.execute("SELECT hits FROM prompt_cache WHERE action='plan_video'").fetchone()[0]
                hits_i = rc.execute("SELECT hits FROM prompt_cache WHERE action='inspire'").fetchone()[0]
                assert hits_d >= 1 and hits_i >= 1, (hits_d, hits_i)

            # 8b. Verify storyboard post-write hydration (_load_sb_bundle) runs on ro_db (query_only=1) on save/frame/note
            bundle_qo = []
            orig_bundle = storyboard._load_sb_bundle

            def _spy_bundle(c, row, bible=None):
                bundle_qo.append(c.execute('PRAGMA query_only').fetchone()[0])
                return orig_bundle(c, row, bible=bible)

            with patch.object(storyboard, '_load_sb_bundle', side_effect=_spy_bundle):
                st, raw, _ = _req(
                    port, 'POST', '/api/storyboard/save',
                    {'topic_id': 't-qo', 'direction_id': 'dir-qo-01', 'bible': bible, 'shots': [_sample_shot('SHOT-001')]},
                    headers={'Cookie': admin_cookie},
                )
                assert st == 200, (st, raw)
                st, raw, _ = _req(
                    port, 'POST', '/api/storyboard/frame',
                    {'direction_id': 'dir-qo-01', 'shot_id': 'SHOT-001', 'role': 'first', 'job_id': 'j1'},
                    headers={'Cookie': admin_cookie},
                )
                assert st == 200, (st, raw)
                st, raw, _ = _req(
                    port, 'POST', '/api/storyboard/note',
                    {'direction_id': 'dir-qo-01', 'shot_id': 'SHOT-001', 'text': 'Check light'},
                    headers={'Cookie': admin_cookie},
                )
                assert st == 200, (st, raw)
            assert bundle_qo == [1, 1, 1], f'Post-write hydration must run on ro_db (query_only=1): {bundle_qo}'

            # 8c. /api/refs/from-job reads job + active_refs on ro_db and runs media.ready() outside DB
            ready_in_ro.clear()
            with patch.object(server, 'ro_db', _track_ro), patch.object(media, 'ready', side_effect=_spy_ready):
                st, raw, _ = _req(port, 'POST', '/api/refs/from-job', {'job_id': 'otiojob00'}, headers={'Cookie': admin_cookie})
            assert st == 200 and json.loads(raw).get('id'), (st, raw)
            assert ready_in_ro == [False], f'/api/refs/from-job media.ready() must run outside ro_db: {ready_in_ro}'

            # 9. /api/stitch (batched SELECT + ready outside DB) & /api/jobs/archive-batch (1 SELECT + 1 UPDATE)
            sql_log.clear()
            ready_in_ro.clear()
            with patch.object(server, 'ro_db', _track_ro), patch.object(media, 'ready', side_effect=_spy_ready):
                st, raw, _ = _req(port, 'POST', '/api/stitch', {'job_ids': ['otiojob00', 'otiojob01', 'otiojob02']}, headers={'Cookie': admin_cookie})
            assert st == 200, (st, raw)
            st_q = [q for q in sql_log if 'FROM jobs' in q]
            assert len(st_q) == 1 and 'IN (' in st_q[0], st_q
            assert ready_in_ro and not any(ready_in_ro), ready_in_ro

            rw_sql = []
            orig_db = server.db

            @contextlib.contextmanager
            def _trace_rw():
                with orig_db() as c:
                    c.set_trace_callback(rw_sql.append)
                    try:
                        yield c
                    finally:
                        c.set_trace_callback(None)

            with patch.object(server, 'db', _trace_rw):
                st, raw, _ = _req(
                    port, 'POST', '/api/jobs/archive-batch',
                    {'ids': ['otiojob00', 'otiojob01', 'otiojob02', 'otiojob03', 'otiojob04'], 'archived': True},
                    headers={'Cookie': admin_cookie},
                )
            assert st == 200 and len(json.loads(raw)['ids']) == 5, (st, raw)
            sel_j = [q for q in rw_sql if 'SELECT id, visitor, state FROM jobs' in q]
            upd_j = [q for q in rw_sql if 'UPDATE jobs SET archived=' in q]
            assert len(sel_j) == 1 and len(upd_j) == 1, (sel_j, upd_j)

        finally:
            httpd.shutdown()
            httpd.server_close()
            server.DATA, server.KEYS, server.ORIGIN, server.PUBLIC_ORIGIN = old_data, old_keys, old_orig, old_pub
    print('PASS HTTP routes: lock-free login, ro_db admin, plan str(exc), revise race, batched topic/otio/stitch/archive, post-commit GCS wake, UDS wakes, cache_peek')


def main():
    test_prompt_compiler_fast_paths()
    test_gemini_stream_plan_fixes()
    test_media_qc_and_smooth_stitch()
    test_http_routes_concurrency_and_batching()
    print('PASS clean80_perf: all performance, concurrency & correctness regression checks verified')


if __name__ == '__main__':
    main()
