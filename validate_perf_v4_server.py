#!/usr/bin/env python3
"""Verification & Before/After benchmark suite for Phase-2 Backend Performance V4 optimizations.

Covers:
1. Selectors-multiplexed Keep-Alive (zero 65s threadpool starvation) + transparent Gzip compression
2. Static asset in-memory cache, .br/.gz sidecar negotiation, strong ETag & 0-byte 304
3. Contract A: GET /api/events non-blocking SSE push, : ping, visitor/owner isolation & cross-process detection
4. Contract B: DATA/.flow-heartbeat.json without SQLite pollution + STATE_CACHE SingleFlight + O(1) now splice + active ETag
5. SQLite indexes (zero COALESCE scans), trigram FTS5 search, trigger-maintained job_stats & topics.stub_json
6. Lock-free off-lock purge, Contract C fast/slow thumb-preview worker dispatch, refs.py O(1) path & ref hash cache
7. usage_daily_rollup, route.conf hygiene, parallel QA backfill & QC, and Contract D storyboard batch frames & shot-video
"""
import gzip
import hashlib
import http.client
import json
import os
import socket
import sqlite3
import statistics
import tempfile
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import bg_workers
import db_runtime
import db_schema
import fleet
import http_transport
import media
import media_thumbs
import refs
import server
import sse_hub
import state_cache
import static_assets
import storyboard
import storyboard_export
import studio_query
import usage_ledger

REPO = Path(__file__).resolve().parent


def _http_req(port, method, path, body=None, headers=None, conn=None, timeout=10):
    own = conn is None
    c = http.client.HTTPConnection('127.0.0.1', port, timeout=timeout) if own else conn
    try:
        hdrs = dict(headers or {})
        raw = None
        if body is not None:
            raw = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode('utf-8')
            hdrs.setdefault('Content-Type', 'application/json')
            hdrs.setdefault('Content-Length', str(len(raw)))
        c.request(method, path, body=raw, headers=hdrs)
        r = c.getresponse()
        data = r.read()
        return r.status, {k.lower(): v for k, v in r.getheaders()}, data, r.version
    finally:
        if own:
            c.close()


def test_selectors_keepalive_no_starvation_and_gzip():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        server.DATA = server.KEYS = root
        server.setup()
        owner_tok = 'v4-owner-tok-0001'
        with server.db() as c:
            c.execute('INSERT INTO sessions VALUES(?,?)', (server.digest(owner_tok), server.now() + 3600))
            for i in range(40):
                c.execute(
                    "INSERT INTO jobs(id,request,brief,prompt,shots,seconds,state,progress,message,created,updated,precision,renderer) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (f'ka{i:030x}', f'req-ka-{i:016d}', f'商业创意测试镜头 #{i} ' * 4, f'商业创意测试镜头 #{i} ' * 4,
                     json.dumps([{'prompt': f'Detailed shot {i} ' * 6, 'seconds': 5}]), 15, 'done', 100, 'ok', 1000 + i, 1000 + i, 'quantized', 'flow'),
                )

        with patch.dict(os.environ, {'H3_HTTP_WORKERS': '4', 'H3_KEEPALIVE_TIMEOUT': '30'}):
            srv = server.StudioHTTPServer(('127.0.0.1', 0), server.Handler)
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            port = srv.server_port
            idle_conns = []
            try:
                # Open 32 idle Keep-Alive sockets (8x worker pool size of 4!)
                for _ in range(32):
                    hc = http.client.HTTPConnection('127.0.0.1', port, timeout=10)
                    st, _, _, ver = _http_req(port, 'GET', '/api/health', conn=hc)
                    assert st == 200 and ver == 11
                    idle_conns.append(hc)
                time.sleep(0.05)
                assert srv.idle_count() >= 24, f'Expected idle sockets parked on selector, got {srv.idle_count()}'

                # Request #33 from a fresh client MUST NOT stall (previously stalled 65,000ms!)
                t0 = time.perf_counter()
                st33, _, b33, _ = _http_req(port, 'GET', '/api/health')
                lat_ms = (time.perf_counter() - t0) * 1000
                assert st33 == 200 and json.loads(b33)['ok'] is True
                assert lat_ms < 200.0, f'Keep-Alive starvation detected: {lat_ms:.1f}ms'

                # Reuse an existing parked Keep-Alive socket seamlessly
                st_re, _, _, ver_re = _http_req(port, 'GET', '/api/health', conn=idle_conns[0])
                assert st_re == 200 and ver_re == 11

                # Transparent Gzip on >=1KB JSON API response
                hdr_own = {'Cookie': f'h3_sid={owner_tok}'}
                st_raw, h_raw, raw_b, _ = _http_req(port, 'GET', '/api/state?page_size=24', headers={**hdr_own, 'Accept-Encoding': 'identity'})
                st_gz, h_gz, gz_b, _ = _http_req(port, 'GET', '/api/state?page_size=24', headers={**hdr_own, 'Accept-Encoding': 'gzip'})
                assert st_raw == 200 and st_gz == 200
                assert 'content-encoding' not in h_raw
                assert h_gz.get('content-encoding') == 'gzip' and 'accept-encoding' in h_gz.get('vary', '').lower()
                ratio = len(raw_b) / len(gz_b)
                assert ratio > 4.0 and json.loads(gzip.decompress(gz_b))['etag'] == json.loads(raw_b)['etag']

                # Clean shutdown with 32 parked sockets
                t_sd = time.perf_counter()
                srv.shutdown()
                srv.server_close()
                t.join(timeout=5)
                sd_ms = (time.perf_counter() - t_sd) * 1000
                assert sd_ms < 2000.0, f'Shutdown stalled: {sd_ms:.1f}ms'
            finally:
                for hc in idle_conns:
                    try: hc.close()
                    except Exception: pass
    print(f'PASS Selectors Keep-Alive (32 idle sockets / 4 workers, req#33={lat_ms:.2f}ms vs 65000ms) + Gzip ({len(raw_b)}B->{len(gz_b)}B, {ratio:.1f}x)')


def test_static_assets_memory_cache_br_gz_304():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        static_assets.clear_cache()
        (root / 'js').mkdir()
        raw_js = ('const studioDemo = "hello world repeated content";\n' * 120).encode('utf-8')
        js_p = root / 'js' / 'demo-v4.js'
        js_p.write_bytes(raw_js)
        gz_data = gzip.compress(raw_js, compresslevel=9, mtime=0)
        br_stub = b'BR_PRECOMPRESSED_SIDECAR_PAYLOAD'
        (root / 'js' / 'demo-v4.js.gz').write_bytes(gz_data)
        (root / 'js' / 'demo-v4.js.br').write_bytes(br_stub)
        st_src = js_p.stat()
        os.utime(root / 'js' / 'demo-v4.js.gz', (st_src.st_atime, st_src.st_mtime))
        os.utime(root / 'js' / 'demo-v4.js.br', (st_src.st_atime, st_src.st_mtime))

        orig_root = server.ROOT
        server.ROOT = root
        srv = server.StudioHTTPServer(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        port = srv.server_port
        try:
            # 1. Brotli sidecar preferred when Accept-Encoding includes br
            st1, h1, b1, _ = _http_req(port, 'GET', '/js/demo-v4.js?v=clean99', headers={'Accept-Encoding': 'gzip, br'})
            assert st1 == 200 and h1.get('content-encoding') == 'br' and b1 == br_stub, (st1, h1)
            etag = h1.get('etag')
            assert etag and 'accept-encoding' in h1.get('vary', '').lower() and 'immutable' in h1.get('cache-control', '')

            # 2. Gzip sidecar served when client accepts gzip only
            st2, h2, b2, _ = _http_req(port, 'GET', '/js/demo-v4.js?v=clean99', headers={'Accept-Encoding': 'gzip'})
            assert st2 == 200 and h2.get('content-encoding') == 'gzip' and gzip.decompress(b2) == raw_js

            # 3. ETag If-None-Match -> 0-byte 304 Not Modified
            st3, h3, b3, _ = _http_req(port, 'GET', '/js/demo-v4.js?v=clean99', headers={'Accept-Encoding': 'gzip, br', 'If-None-Match': etag})
            assert st3 == 304 and b3 == b'' and h3.get('etag') == etag

            # 4. Subsequent hit serves strictly from memory (0 disk read_bytes calls)
            with patch.object(Path, 'read_bytes', side_effect=AssertionError('Must serve static asset from RAM cache')):
                st4, _, b4, _ = _http_req(port, 'GET', '/js/demo-v4.js?v=clean99', headers={'Accept-Encoding': 'gzip'})
                assert st4 == 200 and b4 == gz_data
        finally:
            server.ROOT = orig_root
            srv.shutdown()
            srv.server_close()
    print(f'PASS Static asset RAM cache + .br/.gz sidecar ({len(raw_js)}B->{len(gz_data)}B) + 0-byte 304 Not Modified')


def _open_sse_raw(port, cookie=''):
    s = socket.create_connection(('127.0.0.1', port), timeout=5)
    hdr = f'GET /api/events HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n'
    if cookie:
        hdr += f'Cookie: {cookie}\r\n'
    hdr += '\r\n'
    s.sendall(hdr.encode('ascii'))
    return s


def _read_until(sock, marker, timeout=3.0):
    sock.settimeout(timeout)
    buf = bytearray()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            chunk = sock.recv(4096)
            if not chunk:
                break
            buf.extend(chunk)
            if marker in buf:
                return bytes(buf)
        except socket.timeout:
            break
    return bytes(buf)


def test_sse_hub_contract_a_and_isolation():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        server.DATA = server.KEYS = root
        server.setup()
        owner_tok = 'sse-owner-tok-1'
        vis_a = 'a' * 64
        vis_b = 'b' * 64
        vdig_a = server.digest(vis_a)
        vdig_b = server.digest(vis_b)
        with server.db() as c:
            c.execute('INSERT INTO sessions VALUES(?,?)', (server.digest(owner_tok), server.now() + 3600))
            c.execute("INSERT OR REPLACE INTO flow_status(id,seen,auth,model,image_model,cap,video_api,image_gemini,image_openai) VALUES(1,?,1,'omni','nano',100,1,1,1)", (server.now(),))

        with patch.dict(os.environ, {'H3_HTTP_WORKERS': '3'}):
            srv = server.StudioHTTPServer(('127.0.0.1', 0), server.Handler)
            server.ORIGIN = f'http://127.0.0.1:{srv.server_port}'
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            port = srv.server_port
            sockets = []
            try:
                # Open 5 concurrent SSE clients (> H3_HTTP_WORKERS=3 -> proves zero worker threads occupied!)
                s_own = _open_sse_raw(port, f'h3_sid={owner_tok}')
                s_a = _open_sse_raw(port, f'h3_vid={vis_a}')
                s_b = _open_sse_raw(port, f'h3_vid={vis_b}')
                s_x1 = _open_sse_raw(port)
                s_x2 = _open_sse_raw(port)
                sockets.extend([s_own, s_a, s_b, s_x1, s_x2])

                for s_c in (s_own, s_a, s_b):
                    init = _read_until(s_c, b'event: ready\n', timeout=2.0)
                    assert b'text/event-stream' in init and b'X-Accel-Buffering: no' in init and b'event: ready\n' in init, init

                # Normal HTTP endpoint stays instant while 5 SSE clients > 3 HTTP workers are open!
                t0 = time.perf_counter()
                st_h, _, _, _ = _http_req(port, 'GET', '/api/health')
                assert st_h == 200 and (time.perf_counter() - t0) < 0.2

                # In-process write by Guest A -> pushes to Owner & Guest A in <100ms, NEVER Guest B!
                t_push = time.perf_counter()
                st_c, _, raw_c, _ = _http_req(
                    port, 'POST', '/api/create',
                    {'kind': 'image', 'prompt': 'SSE test', 'direct': True, 'request_id': 'sse-test-req-00000001'},
                    headers={'Origin': server.ORIGIN, 'Cookie': f'h3_vid={vis_a}', 'X-Real-IP': '10.0.0.1'},
                )
                assert st_c == 200, raw_c
                jid_a = json.loads(raw_c)['job']['id']
                ev_a = _read_until(s_a, b'\n\n', timeout=1.5)
                push_ms = (time.perf_counter() - t_push) * 1000
                ev_own = _read_until(s_own, b'\n\n', timeout=1.5)
                ev_b = _read_until(s_b, b'\n\n', timeout=0.25)
                assert b'event: state\n' in ev_a and jid_a.encode() in ev_a, ev_a
                assert b'event: state\n' in ev_own and jid_a.encode() in ev_own, ev_own
                assert ev_b == b'', f'Visitor isolation leaked Guest A event to Guest B: {ev_b!r}'

                # Cross-process external SQLite commit (simulating flow_worker.py) updates Guest B -> pushes to Guest B & Owner
                ext = sqlite3.connect(root / 'studio.sqlite', isolation_level=None)
                ext.execute(
                    "INSERT INTO jobs(id,visitor,brief,prompt,shots,seconds,state,progress,message,created,updated,precision,renderer) "
                    "VALUES('ext-b-job-0001',?,'b','b','[]',10,'done',100,'ok',?,?, 'quantized','flow')",
                    (vdig_b, server.now(), server.now()),
                )
                ext.close()
                ev_b2 = _read_until(s_b, b'ext-b-job-0001', timeout=1.5)
                ev_a2 = _read_until(s_a, b'ext-b-job-0001', timeout=0.25)
                assert b'event: state\n' in ev_b2 and b'ext-b-job-0001' in ev_b2, ev_b2
                assert ev_a2 == b'', f'External commit leaked Guest B job to Guest A: {ev_a2!r}'
            finally:
                for sc in sockets:
                    try: sc.close()
                    except Exception: pass
                srv.shutdown()
                srv.server_close()
    print(f'PASS Contract A SSE /api/events: 5 SSE clients on 3 workers (0 thread hold), push={push_ms:.1f}ms, strict visitor/owner isolation + cross-process detect')


def test_state_cache_singleflight_splice_active_etag_and_heartbeat():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        server.DATA = server.KEYS = root
        server.setup()
        owner_tok = 'sc-owner-tok-1'
        now_t = server.now()
        with server.db() as c:
            c.execute('INSERT INTO sessions VALUES(?,?)', (server.digest(owner_tok), now_t + 3600))
            # Contract B: DB flow_status.seen is stale (now - 500), heartbeat file carries fresh seen!
            c.execute("INSERT OR REPLACE INTO flow_status(id,seen,auth,model,image_model,cap,video_api,image_gemini,image_openai) VALUES(1,?,1,'omni','nano',100,1,1,1)", (now_t - 500,))
            rows = [
                (f'sc{i:030x}', f'sc-req-{i:016d}', f'创意 #{i}', f'创意 #{i}', '[{"prompt":"p","seconds":5}]', 15,
                 'running' if i == 0 else 'done', 30 if i == 0 else 100, '生成中' if i == 0 else 'ok',
                 now_t - i, now_t - i, 'quantized', 'flow', 0)
                for i in range(500)
            ]
            c.executemany(
                "INSERT INTO jobs(id,request,brief,prompt,shots,seconds,state,progress,message,created,updated,precision,renderer,archived) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                rows,
            )

        # Verify Contract B before & after .flow-heartbeat.json
        with server.ro_db() as c:
            assert server.flow_state(c)['online'] is False
        assert server.flow_health() == 'offline'
        hb_p = root / '.flow-heartbeat.json'
        v_before_hb = db_runtime.STATE_CACHE.version(root / 'studio.sqlite')
        hb_p.write_text(json.dumps({'seen': now_t, 'pid': os.getpid()}))
        v_after_hb = db_runtime.STATE_CACHE.version(root / 'studio.sqlite')
        assert v_before_hb == v_after_hb, 'Contract B heartbeat file must NOT change SQLite data_version!'
        with server.ro_db() as c:
            assert server.flow_state(c)['online'] is True
        assert server.flow_health() == 'ok'

        srv = server.StudioHTTPServer(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        port = srv.server_port
        hdr = {'Cookie': f'h3_sid={owner_tok}'}
        try:
            # SingleFlight anti-stampede: 16 concurrent cold misses -> exactly 1 fleet.state_context() call!
            ctx_calls = []
            orig_ctx = fleet.state_context
            def spy_ctx(*a, **k):
                ctx_calls.append(1)
                time.sleep(0.02)
                return orig_ctx(*a, **k)

            db_runtime.STATE_CACHE.bump()
            with patch.object(fleet, 'state_context', side_effect=spy_ctx):
                with ThreadPoolExecutor(max_workers=16) as pool:
                    res16 = list(pool.map(lambda _: _http_req(port, 'GET', '/api/state?page_size=24', headers=hdr), range(16)))
            assert all(r[0] == 200 for r in res16)
            assert len(ctx_calls) == 1, f'Expected SingleFlight to coalesce 16 misses into 1 compute, got {len(ctx_calls)}'
            st_obj = json.loads(res16[0][2])
            etag_active = st_obj['etag']

            # O(1) now splice when t advances by 1 second (no json.loads on cached payload!)
            with patch.object(server, 'now', return_value=now_t + 1):
                st_s, _, body_s, _ = _http_req(port, 'GET', '/api/state?page_size=24', headers=hdr)
                assert st_s == 200
                parsed_s = json.loads(body_s)
                assert parsed_s['now'] == now_t + 1 and parsed_s['etag'] == etag_active

            # Active job ETag fast path: clear STATE_CACHE, send matching etag while active_cnt==1 -> unchanged=True WITHOUT calling load_topics_slim!
            db_runtime.STATE_CACHE._entries.clear()
            with patch.object(studio_query, 'load_topics_slim', side_effect=AssertionError('Active ETag must skip full query!')):
                st_u, _, body_u, _ = _http_req(port, 'GET', f'/api/state?page_size=24&etag={etag_active}', headers=hdr)
                assert st_u == 200 and json.loads(body_u).get('unchanged') is True

            # Mutating active job progress busts active ETag immediately!
            with server.db() as c:
                c.execute("UPDATE jobs SET progress=75, updated=? WHERE id=?", (now_t + 5, f'sc{0:030x}'))
            st_chg, _, body_chg, _ = _http_req(port, 'GET', f'/api/state?page_size=24&etag={etag_active}', headers=hdr)
            chg_obj = json.loads(body_chg)
            assert st_chg == 200 and not chg_obj.get('unchanged') and chg_obj['etag'] != etag_active
        finally:
            srv.shutdown()
            srv.server_close()
    print('PASS Contract B heartbeat (0 SQLite invalidation) + SingleFlight (16 misses -> 1 DB pass) + O(1) now splice + Active ETag fast path')


def test_sqlite_indexes_fts5_job_stats_and_topic_stubs():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        server.DATA = server.KEYS = root
        server.setup()
        owner_tok = 'sql-owner-tok'
        vis_g = server.digest('g' * 64)
        now_t = server.now()
        with server.db() as c:
            c.execute('INSERT INTO sessions VALUES(?,?)', (server.digest(owner_tok), now_t + 3600))
            batch = []
            for i in range(3000):
                is_img = (i % 5 < 2)
                arch = 1 if (i % 10 == 0 and i < 2950) else 0
                vis = vis_g if (i % 3 == 0) else None
                st = 'failed' if (i % 25 == 24) else 'done'
                brief = f'商业大片 #{i} 赛博霓虹雨夜 cyberpunk 16:9 镜头' if i == 1501 else f'常规镜头 #{i} 极简质感产品光影'
                sha = f'{i:064x}' if st == 'done' else None
                batch.append((
                    f'sq{i:030x}', f'sq-req-{i:016d}', brief, brief, '[{"prompt":"p","seconds":5}]',
                    0 if is_img else 15, st, 100 if st == 'done' else 0, 'ok', now_t - (3000 - i), now_t - (3000 - i),
                    'image-bf16' if is_img else 'quantized', vis, sha, 'hd_fast', '16:9', 'flow', '', arch,
                ))
            c.executemany(
                "INSERT INTO jobs(id,request,brief,prompt,shots,seconds,state,progress,message,created,updated,precision,visitor,media_sha,quality,aspect,renderer,slug,archived) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                batch,
            )
            # Insert 40 large topics (~20KB each) via stub_json
            for t_i in range(40):
                tobj = {
                    'id': f'top-{t_i:02d}', 'title': f'主题 {t_i}', 'brief': '品牌视频大片' * 5,
                    'kind': 'video', 'aspect': '16:9', 'quality': 'hd_fast', 'seconds': 15,
                    'updatedAt': (now_t - t_i * 10) * 1000, 'refs': [],
                    'directions': [{'id': f'd-{k}', 'title': '方向 ' * 40, 'imageJobs': [{'id': f'sq{t_i:030x}'}], 'videoJobs': []} for k in range(10)],
                }
                c.execute(
                    'INSERT INTO topics(id,visitor,title,data,updated,stub_json) VALUES(?,?,?,?,?,?)',
                    (tobj['id'], None, tobj['title'], server.pack(tobj), tobj['updatedAt'], db_schema.build_topic_stub_json(tobj, tobj['updatedAt'])),
                )
            c.execute('ANALYZE')

        # 1. Verify job_stats trigger accuracy against ground-truth COUNT(*)
        with server.ro_db() as c:
            cnts, tots, arch = studio_query.job_counts(c, None)
            gt_arch = c.execute('SELECT COUNT(*) FROM jobs WHERE archived=1').fetchone()[0]
            gt_vid = c.execute("SELECT COUNT(*) FROM jobs WHERE archived=0 AND precision!='image-bf16'").fetchone()[0]
            gt_img = c.execute("SELECT COUNT(*) FROM jobs WHERE archived=0 AND precision='image-bf16'").fetchone()[0]
            assert arch == gt_arch and tots['video'] == gt_vid and tots['image'] == gt_img, (tots, arch, gt_vid, gt_img, gt_arch)
            # Check plans avoid full SCAN jobs
            p_arch = ' '.join(r[3] for r in c.execute('EXPLAIN QUERY PLAN SELECT rowid,* FROM jobs WHERE archived=1 ORDER BY updated DESC, created DESC LIMIT 100'))
            p_fail = ' '.join(r[3] for r in c.execute("EXPLAIN QUERY PLAN SELECT rowid,* FROM jobs WHERE archived=0 AND state IN ('failed','cancelled') AND updated>=? ORDER BY updated DESC LIMIT 4", (now_t - 180,)))
            p_top = ' '.join(r[3] for r in c.execute('EXPLAIN QUERY PLAN SELECT id, stub_json, updated FROM topics WHERE visitor IS NULL ORDER BY updated DESC LIMIT 40'))
            assert 'SEARCH jobs USING INDEX' in p_arch, p_arch
            assert 'SEARCH jobs USING INDEX idx_jobs_failed_updated' in p_fail, p_fail
            assert 'SEARCH topics USING INDEX' in p_top or 'SCAN topics USING INDEX topics_null_vis' in p_top, p_top

        # Verify job_stats survives archive (apply_archive_stats), state UPDATE trigger, and DELETE trigger cleanly
        with server.db() as c:
            db_schema.apply_archive_stats(c, [f'sq{2999:030x}'], 1, now_t)
            c.execute("UPDATE jobs SET archived=1 WHERE id=?", (f'sq{2999:030x}',))
            c.execute("UPDATE jobs SET state='failed' WHERE id=?", (f'sq{2997:030x}',))
            c.execute("DELETE FROM jobs WHERE id=?", (f'sq{2998:030x}',))
        with server.ro_db() as c:
            cnts2, tots2, arch2 = studio_query.job_counts(c, None)
            gt_fail2 = c.execute("SELECT COUNT(*) FROM jobs WHERE archived=0 AND state IN ('failed','cancelled')").fetchone()[0]
            assert arch2 == gt_arch + 1 and tots2['video'] + tots2['image'] + arch2 == 2999
            assert cnts2['video']['failed'] + cnts2['image']['failed'] == gt_fail2

        # 2. Benchmark FTS5 vs legacy LIKE search on 3,000 jobs + test CJK, 2-char fallback, special chars
        with server.ro_db() as c:
            t0 = time.perf_counter()
            for _ in range(10):
                c.execute("SELECT rowid FROM jobs WHERE archived=0 AND LOWER(COALESCE(brief,'')||' '||COALESCE(prompt,'')||' '||COALESCE(gpu,'')||' '||COALESCE(note,'')||' '||COALESCE(quality,'')||' '||COALESCE(aspect,'')||' '||id) LIKE '%cyberpunk%' ESCAPE '\\'").fetchall()
            like_ms = (time.perf_counter() - t0) * 100.0
            t0 = time.perf_counter()
            for _ in range(10):
                c.execute("SELECT j.rowid FROM jobs_fts JOIN jobs j ON j.rowid=jobs_fts.rowid WHERE jobs_fts MATCH '\"cyberpunk\"' AND j.archived=0").fetchall()
            fts_ms = (time.perf_counter() - t0) * 100.0

        srv = server.StudioHTTPServer(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        port = srv.server_port
        hdr = {'Cookie': f'h3_sid={owner_tok}'}
        try:
            for q_str, expect_min in [('cyberpunk', 1), ('赛博霓虹', 1), ('雨夜', 1), ('16:9 cyberpunk', 1), ('"bad OR (syntax)* -x:', 0)]:
                st_q, _, raw_q, _ = _http_req(port, 'GET', '/api/jobs?kind=all&q=' + urllib.request.quote(q_str), headers=hdr)
                assert st_q == 200, (q_str, st_q, raw_q)
                res_q = json.loads(raw_q)
                assert res_q['total'] >= expect_min, (q_str, res_q)
        finally:
            srv.shutdown()
            srv.server_close()

        # 3. Verify load_topics_slim reads stub_json without parsing 39 inactive blobs
        with server.ro_db() as c:
            t0 = time.perf_counter()
            tlist, pids = studio_query.load_topics_slim(c, None, 'top-00', server)
            stub_ms = (time.perf_counter() - t0) * 1000
            assert len(tlist) == 40 and not tlist[0].get('_stub') and all(x.get('_stub') for x in tlist[1:])
            assert all('_cover_jid' not in x for x in tlist)
    print(f'PASS SQLite indexes + job_stats triggers + FTS5 ({like_ms:.2f}ms->{fts_ms:.2f}ms, {like_ms/max(fts_ms,1e-4):.1f}x) + topics.stub_json ({stub_ms:.2f}ms)')


def test_bg_workers_offlock_purge_contract_c_refs_and_cache_key():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        server.DATA = server.KEYS = root
        server.setup()
        refs_dir = root / 'refs'
        refs_dir.mkdir(exist_ok=True)
        png_stub = b'\x89PNG\r\n\x1a\n' + b'\x01' * 256
        rids = []
        old_t = time.time() - 10 * 86400
        for i in range(1500):
            rid = f'{i:032x}'
            p = refs_dir / f'{rid}.png'
            p.write_bytes(png_stub)
            if i < 1000:
                os.utime(p, (old_t, old_t))
            rids.append(rid)

        # 1. Benchmark O(1) refs.path vs legacy glob
        t0 = time.perf_counter()
        for rid in rids[:40]:
            next(iter(refs_dir.glob(rid + '.*')), None)
        glob_ms = (time.perf_counter() - t0) * 1000 / 40
        t0 = time.perf_counter()
        for rid in rids[:40]:
            assert refs.path(root, rid) is not None
        o1_ms = (time.perf_counter() - t0) * 1000 / 40
        assert o1_ms < glob_ms / 5.0, (glob_ms, o1_ms)

        # 2. _prompt_cache_key caches ref SHA-256 (0 re-reads on repeat call)
        k1 = server._prompt_cache_key('inspire', {'brief': 'test', 'refs': [rids[1200]]}, root)
        with patch.object(server.stream_opt, 'file_sha256', side_effect=AssertionError('Ref hash should be cached')):
            k2 = server._prompt_cache_key('inspire', {'brief': 'test', 'refs': [rids[1200]]}, root)
        assert k1 and k1 == k2

        # 3. Off-lock purge deletes 1,000 expired refs without stalling concurrent rw_db writers
        writer_max_ms = [0.0]
        stop_w = threading.Event()
        def writer_loop():
            n = 0
            while not stop_w.is_set():
                t_w = time.perf_counter()
                with server.db() as c:
                    c.execute('INSERT OR REPLACE INTO workers VALUES(?,?,?)', (f'w-{n % 5}', 'A100', server.now()))
                writer_max_ms[0] = max(writer_max_ms[0], (time.perf_counter() - t_w) * 1000)
                n += 1
                time.sleep(0.002)
        tw = threading.Thread(target=writer_loop)
        tw.start()
        try:
            bg_workers.purge_expired_offlock(server)
        finally:
            stop_w.set()
            tw.join(timeout=5)
        assert not (refs_dir / f'{0:032x}.png').exists()
        assert (refs_dir / f'{1200:032x}.png').exists()
        assert writer_max_ms[0] < 50.0, f'Writer stalled during off-lock purge: {writer_max_ms[0]:.1f}ms'

        # 4. Contract C dispatch helper supports both 2-arg and 3-arg fast/slow thumb & preview callables
        seen_calls = []
        bg_workers._call_media_worker_fn(lambda m, d, db_fn: seen_calls.append(('3arg', m is media, d == root)), root, server.db)
        bg_workers._call_media_worker_fn(lambda d, db_fn: seen_calls.append(('2arg', d == root)), root, server.db)
        assert seen_calls == [('3arg', True, True), ('2arg', True)]
    print(f'PASS refs.path O(1) ({glob_ms:.3f}ms->{o1_ms:.4f}ms, {glob_ms/max(o1_ms,1e-6):.1f}x) + ref hash cache + off-lock purge (max writer={writer_max_ms[0]:.1f}ms) + Contract C dispatch')


def test_usage_rollup_parallel_qa_qc_and_storyboard_contract_d():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        server.DATA = server.KEYS = root
        server.setup()
        owner_tok = 'd-owner-tok'
        vis_a = 'd' * 64
        vis_b = 'e' * 64
        vdig_a = server.digest(vis_a)
        now_t = server.now()

        # 1. usage_daily_rollup same-tx UPSERT matches raw aggregation & accelerates summary()
        with server.db() as c:
            c.execute('INSERT INTO sessions VALUES(?,?)', (server.digest(owner_tok), now_t + 3600))
            for i in range(1200):
                usage_ledger.record(
                    c, action='inspire' if i % 2 == 0 else 'render_image',
                    provider='vertex' if i % 3 else 'flow',
                    model='gemini-3.8-flash', key_label='k1',
                    client_ip=f'10.0.0.{i % 20}', input_tokens=1000, output_tokens=300,
                    elapsed_ms=800, ttft_ms=200, ts=now_t - (i % 15) * 86400,
                )
            t0 = time.perf_counter()
            s_fast = usage_ledger.summary(c, days=7)
            fast_ms = (time.perf_counter() - t0) * 1000
            # Compare against raw non-rollup path
            c.execute('DELETE FROM usage_daily_rollup')
            t0 = time.perf_counter()
            s_raw = usage_ledger.summary(c, days=7)
            raw_ms = (time.perf_counter() - t0) * 1000
            usage_ledger.rebuild_daily_rollup(c)
            for k in ('requests', 'inspires', 'images', 'cost_usd', 'avg_elapsed_ms', 'avg_inspire_ms'):
                assert s_fast['totals']['range'][k] == s_raw['totals']['range'][k], (k, s_fast['totals']['range'][k], s_raw['totals']['range'][k])
                assert s_fast['totals']['all_time'][k] == s_raw['totals']['all_time'][k], (k, s_fast['totals']['all_time'][k], s_raw['totals']['all_time'][k])

        # 2. Verify route.conf nginx optimizations
        rc_txt = (REPO / 'route.conf').read_text(encoding='utf-8')
        assert 'keepalive 32' in rc_txt and 'proxy_set_header Connection ""' in rc_txt
        assert 'location = /api/events' in rc_txt and 'gzip_static on' in rc_txt
        # Main location / must use proxy_buffering on (not global proxy_buffering off)
        loc_root = rc_txt.split('location / {', 1)[1].split('}', 1)[0]
        assert 'proxy_buffering on' in loc_root and 'proxy_buffering off' not in loc_root, loc_root

        # 3. Contract D: POST /api/storyboard/frames (batch single-tx) & POST /api/storyboard/shot-video (localized patch)
        srv = server.StudioHTTPServer(('127.0.0.1', 0), server.Handler)
        server.ORIGIN = f'http://127.0.0.1:{srv.server_port}'
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        port = srv.server_port
        hdr_a = {'Origin': server.ORIGIN, 'Cookie': f'h3_vid={vis_a}'}
        hdr_b = {'Origin': server.ORIGIN, 'Cookie': f'h3_vid={vis_b}'}
        hdr_own = {'Origin': server.ORIGIN, 'Cookie': f'h3_sid={owner_tok}'}
        try:
            st_sv, _, raw_sv, _ = _http_req(
                port, 'POST', '/api/storyboard/save',
                {
                    'topic_id': 'top-d1', 'direction_id': 'dir-d1', 'title': 'Contract D Test',
                    'shots': [
                        {'id': 'sh-1', 'seconds': 5, 'keyframe_prompt': 'shot 1', 'motion_prompt': 'move 1'},
                        {'id': 'sh-2', 'seconds': 5, 'keyframe_prompt': 'shot 2', 'motion_prompt': 'move 2'},
                        {'id': 'sh-3', 'seconds': 5, 'keyframe_prompt': 'shot 3', 'motion_prompt': 'move 3'},
                    ],
                },
                headers=hdr_a,
            )
            assert st_sv == 200, raw_sv
            sb_id = json.loads(raw_sv)['storyboard']['id']

            # Batch bind 3 frames in 1 transaction
            st_bf, _, raw_bf, _ = _http_req(
                port, 'POST', '/api/storyboard/frames',
                {
                    'sb_id': sb_id,
                    'items': [
                        {'shot_idx': 0, 'slot': 'first', 'job_id': 'img-j0', 'ref_id': ''},
                        {'shot_idx': 1, 'slot': 'first', 'job_id': 'img-j1', 'ref_id': ''},
                        {'shot_idx': 1, 'slot': 'last', 'job_id': 'img-j1b', 'ref_id': ''},
                    ],
                },
                headers=hdr_a,
            )
            bf_obj = json.loads(raw_bf)
            assert st_bf == 200 and bf_obj['ok'] is True and bf_obj['count'] == 3, bf_obj

            # Visitor B is strictly blocked (404)
            st_b404, _, _, _ = _http_req(port, 'POST', '/api/storyboard/frames', {'sb_id': sb_id, 'items': [{'shot_idx': 0, 'slot': 'first', 'job_id': 'x'}]}, headers=hdr_b)
            assert st_b404 == 404, st_b404

            # Localized shot-video patch skips prompt compiler & 96-job hydrate
            with patch.object(storyboard, '_load_sb_bundle', side_effect=AssertionError('shot-video must skip full bundle recompile')):
                st_svid, _, raw_svid, _ = _http_req(
                    port, 'POST', '/api/storyboard/shot-video',
                    {'sb_id': sb_id, 'shot_idx': 2, 'video_job_id': 'vid-j2-fast'},
                    headers=hdr_a,
                )
            svid_obj = json.loads(raw_svid)
            assert st_svid == 200 and svid_obj['ok'] is True and svid_obj['video_job_id'] == 'vid-j2-fast', svid_obj
            # Verify persisted cleanly on GET /api/storyboard/<dir_id>
            st_get, _, raw_get, _ = _http_req(port, 'GET', '/api/storyboard/dir-d1', headers=hdr_a)
            got_shots = json.loads(raw_get)['storyboard']['shots']
            assert got_shots[2]['video_job_id'] == 'vid-j2-fast'
            assert len(got_shots[1]['frames']) == 2

            # 4. Verify parallel /api/jobs/qa-backfill & parallel /api/storyboard/qc
            with server.db() as c:
                for i in range(5):
                    jid = f'qa{i:030x}'
                    c.execute(
                        "INSERT INTO jobs(id,visitor,brief,prompt,shots,seconds,state,progress,message,created,updated,precision,renderer,archived) "
                        "VALUES(?,NULL,'qa','qa','[]',5,'done',100,'ok',?,?,'quantized','flow',0)",
                        (jid, now_t + i, now_t + i),
                    )
                media.path(root, f'qa{0:030x}', False).write_bytes(b'0' * 128)

            def slow_eval(db_fn, ro_fn, data_d, jid, **kw):
                time.sleep(0.06)
                return {'ok': True, 'qa': {'verdict': 'PASS', 'score': 2.8, 'cost_usd': 0.0001, 'flags': []}}

            def slow_mqc(p):
                time.sleep(0.06)
                return {'ok': True, 'duration': 5.0}

            with patch.object(server.decision_qa, 'evaluate_job', side_effect=slow_eval):
                t0 = time.perf_counter()
                st_qbf, _, raw_qbf, _ = _http_req(port, 'POST', '/api/jobs/qa-backfill', {'limit': 5}, headers=hdr_own)
                qbf_ms = (time.perf_counter() - t0) * 1000
                assert st_qbf == 200 and json.loads(raw_qbf)['evaluated'] == 5
                assert qbf_ms < 200.0, f'qa-backfill ran serially ({qbf_ms:.1f}ms vs expected <200ms)'

            with patch.object(server.decision_qa, 'enabled', return_value=True), \
                 patch.object(server.decision_qa, 'evaluate_job', side_effect=slow_eval), \
                 patch.object(storyboard_export, 'run_media_qc', side_effect=slow_mqc):
                t0 = time.perf_counter()
                st_qc, _, raw_qc, _ = _http_req(port, 'POST', '/api/storyboard/qc', {'job_id': f'qa{0:030x}'}, headers=hdr_own)
                qc_ms = (time.perf_counter() - t0) * 1000
                qc_obj = json.loads(raw_qc)
                assert st_qc == 200 and qc_obj['media_qc']['ok'] and qc_obj['visual_qa']['verdict'] == 'PASS'
                assert qc_ms < 105.0, f'storyboard/qc ran serially ({qc_ms:.1f}ms vs expected <105ms)'
        finally:
            srv.shutdown()
            srv.server_close()
    print(f'PASS usage_daily_rollup ({raw_ms:.2f}ms->{fast_ms:.2f}ms) + route.conf + Contract D (frames/shot-video) + parallel qa-backfill ({qbf_ms:.0f}ms/5) & qc ({qc_ms:.0f}ms)')


if __name__ == '__main__':
    test_selectors_keepalive_no_starvation_and_gzip()
    test_static_assets_memory_cache_br_gz_304()
    test_sse_hub_contract_a_and_isolation()
    test_state_cache_singleflight_splice_active_etag_and_heartbeat()
    test_sqlite_indexes_fts5_job_stats_and_topic_stubs()
    test_bg_workers_offlock_purge_contract_c_refs_and_cache_key()
    test_usage_rollup_parallel_qa_qc_and_storyboard_contract_d()
    print('ALL PERF V4 SERVER CHECKS PASSED')
