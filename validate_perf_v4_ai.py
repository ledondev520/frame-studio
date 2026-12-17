#!/usr/bin/env python3
"""Regression & benchmark suite for Phase 2 AI/Flow/HTTP-pool/Storyboard/QA performance upgrades."""
import base64
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import random
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import checkpoints
import decision_qa
import director
import director_llm
import flow_pacing
import flow_parallel
import flow_worker as fw
import http_pool
import image_director
import imgapi
import inspire_fast
import media
import openai_tools
import server
import shot_tasks
import storyboard
import storyboard_export as sb_exp
import storyboard_llm
import stream_opt
import videoapi

try:
    from PIL import Image as _PILImage
except ImportError:
    _PILImage = None


class _QuietHTTPServer(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        pass


def _make_valid_mp4(path):
    if shutil.which('ffmpeg'):
        subprocess.run(
            [
                'ffmpeg', '-y', '-nostdin', '-loglevel', 'error',
                '-f', 'lavfi', '-i', 'color=c=black:s=64x64:d=0.4:r=24',
                '-f', 'lavfi', '-i', 'anullsrc=r=48000:cl=stereo:d=0.4',
                '-shortest', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-c:a', 'aac', str(path),
            ],
            check=True, capture_output=True,
        )
        return Path(path).read_bytes()
    raise RuntimeError('ffmpeg required for MP4 fixture')


def test_http_pool_keepalive():
    conns = set()
    req_count = [0]
    drop_once = [False]
    lock = threading.Lock()

    class _H(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def do_POST(self):
            n = int(self.headers.get('Content-Length') or '0')
            _ = self.rfile.read(n)
            with lock:
                conns.add(self.client_address)
                req_count[0] += 1
            if self.path == '/redir':
                self.send_response(302)
                self.send_header('Location', '/ok')
                self.send_header('Content-Length', '0')
                self.end_headers()
                return
            if self.path == '/drop-once':
                with lock:
                    should_drop = not drop_once[0]
                    drop_once[0] = True
                if should_drop:
                    self.close_connection = True
                    return
            body = b'{"ok":true}'
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            if self.headers.get('Connection', '').lower() == 'close':
                self.send_header('Connection', 'close')
                self.close_connection = True
            else:
                self.send_header('Connection', 'keep-alive')
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(('127.0.0.1', 0), _H)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        url = f'http://127.0.0.1:{port}/ok'
        pool = http_pool.KeepAlivePool(max_per_host=4)

        # Warm up 1 connection, then benchmark 20 Keep-Alive POSTs
        with pool.open(urllib.request.Request(url, data=b'{}', method='POST'), timeout=5) as r:
            assert r.read() == b'{"ok":true}'
        t0 = time.monotonic()
        for _ in range(20):
            with pool.open(urllib.request.Request(url, data=b'{"x":1}', method='POST'), timeout=5) as r:
                assert r.status == 200 and r.read() == b'{"ok":true}'
        pool_ms = (time.monotonic() - t0) * 1000.0
        st = pool.stats()
        assert st['reused'] >= 20 and len(conns) == 1, (st, len(conns))

        # Compare against 20 unpooled Connection: close requests
        conns_before = len(conns)
        t1 = time.monotonic()
        for _ in range(20):
            req = urllib.request.Request(url, data=b'{"x":1}', headers={'Connection': 'close'}, method='POST')
            with urllib.request.urlopen(req, timeout=5) as r:
                assert r.read() == b'{"ok":true}'
        unpooled_ms = (time.monotonic() - t1) * 1000.0
        assert len(conns) - conns_before == 20, len(conns) - conns_before

        # 3xx no-redirect check
        try:
            pool.open(urllib.request.Request(f'http://127.0.0.1:{port}/redir', data=b'{}', method='POST'), timeout=5)
            raise AssertionError('302 must raise HTTPError')
        except urllib.error.HTTPError as e:
            assert e.code == 302, e.code

        # Stale keep-alive disconnect transparent 1x retry
        with pool.open(urllib.request.Request(f'http://127.0.0.1:{port}/drop-once', data=b'{"r":1}', method='POST'), timeout=5) as r:
            assert r.status == 200 and r.read() == b'{"ok":true}'
        assert pool.stats()['retries'] >= 1, pool.stats()
        pool.clear()

        # Verify openai_tools uses PooledOpener
        assert isinstance(openai_tools.OPENER, http_pool.PooledOpener)
        print(f'PASS http_pool Keep-Alive: 20 POSTs reused 1 conn (reused={st["reused"]}, pool={pool_ms:.1f}ms vs unpooled={unpooled_ms:.1f}ms, 3xx no-redirect & stale-retry OK)')
    finally:
        srv.shutdown()
        srv.server_close()


def test_director_flow_slim_and_hedger():
    brief = '赛博朋克雨夜茶馆，一位调茶师冲泡发光冷萃乌龙'
    sys_h3, sep_h3, dyn_h3, _ = director._build_plan_prompts(brief, 15, [15], False)
    sys_flow, sep_fl, dyn_fl, _ = director._build_plan_prompts(brief, 15, [15], True)
    h3_b = len((sys_h3 + sep_h3 + dyn_h3).encode('utf-8'))
    flow_b = len((sys_flow + sep_fl + dyn_fl).encode('utf-8'))
    ratio = h3_b / max(1, flow_b)
    assert ratio >= 5.0 and flow_b < 4000 and (h3_b - flow_b) > 15000, (h3_b, flow_b, ratio)

    # Slim & legacy ||| unpack compatibility
    s_slim = director._unpack_flow_shot('10|雨夜冷萃茶滴落慢镜特写，琥珀色光影流转', 0, 'story')
    assert s_slim['seconds'] == 10 and '雨夜冷萃茶' in s_slim['prompt'], s_slim
    s_leg = director._unpack_flow_shot('10|中文分镜描述|||English H3 visual prompt|||rain sfx|||soft piano', 0, 'story')
    assert s_leg['seconds'] == 10 and s_leg['prompt'] == '中文分镜描述' and 'English H3' in s_leg.get('h3_prompt', ''), s_leg

    # Cooled Vertex skip + TTFTAdaptiveHedger fast failover in call_gemini_hedged
    director_llm._vertex_cool.clear()
    director._cool_vertex('test-model', 60)
    assert director._vertex_cooled('test-model') is True
    director_llm._vertex_cool.clear()

    class _SlowFastSSE(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def do_POST(self):
            n = int(self.headers.get('Content-Length') or '0')
            self.rfile.read(n)
            k = self.headers.get('x-goog-api-key', '')
            time.sleep(0.35 if k == 'k-slow' else 0.01)
            payload = 'data: ' + json.dumps({'candidates': [{'content': {'parts': [{'text': '["story","standard","10|fast winner"]'}]}}]}) + '\n\n'
            raw = payload.encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *a):
            pass

    srv = _QuietHTTPServer(('127.0.0.1', 0), _SlowFastSSE)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    old_base = imgapi.GEMINI_BASE
    hedger = stream_opt.TTFTAdaptiveHedger(cold_start_sec=0.05, min_delay_sec=0.04, max_delay_sec=0.2)
    try:
        imgapi.GEMINI_BASE = f'http://127.0.0.1:{port}/v1beta'
        with patch.object(imgapi, 'sticky_gemini_keys', return_value=[('primary', 'k-slow'), ('key2', 'k-fast')]):
            t0 = time.monotonic()
            out = director_llm.call_gemini_hedged(
                {'contents': [{'role': 'user', 'parts': [{'text': 'hi'}]}]},
                model_name='gemini-4-neon', thinking_level='LOW', on_chunk=lambda _: None, hedger=hedger,
            )
            el_ms = (time.monotonic() - t0) * 1000.0
        assert 'fast winner' in out and el_ms < 250.0, (out, el_ms)
        print(f'PASS director Flow slim & hedger: sys_prompt {h3_b}B -> {flow_b}B ({ratio:.1f}x smaller), hedge won in {el_ms:.1f}ms vs 350ms slow primary')
    finally:
        imgapi.GEMINI_BASE = old_base
        srv.shutdown()
        srv.server_close()


def test_media_parallel_and_inspire_affinity():
    with tempfile.TemporaryDirectory() as td:
        files = []
        for i in range(4):
            p = Path(td) / f'ref{i}.png'
            p.write_bytes(b'\x89PNG\r\n\x1a\n' + bytes([i + 1]) * (300 * 1024))
            files.append((p, 'image/png'))

        class _FakeCache:
            def __init__(self):
                self.inflight = 0
                self.peak = 0
                self.lock = threading.Lock()

            def is_supported_base(self, base_url):
                return True

            def get_or_upload(self, api_key, path, mime, base_url, opener=None):
                with self.lock:
                    self.inflight += 1
                    self.peak = max(self.peak, self.inflight)
                time.sleep(0.06)
                with self.lock:
                    self.inflight -= 1
                return f'https://files.example/{Path(path).name}'

        fc = _FakeCache()
        bundle = stream_opt.SharedMediaBundle(files, style='camel')
        assert bundle.has_large_media() is True
        t0 = time.monotonic()
        jb, used_uri = bundle.parts_json_for_key('gk-1', 'https://api.example', file_cache=fc)
        el_ms = (time.monotonic() - t0) * 1000.0
        assert used_uri is True and fc.peak >= 3 and el_ms < 160.0, (fc.peak, el_ms)
        parsed = json.loads('[' + jb.decode('utf-8') + ']')
        assert [x['fileData']['fileUri'].rsplit('/', 1)[-1] for x in parsed] == [f'ref{i}.png' for i in range(4)]

        # Key affinity: same topic/refs/branch pins deterministically to one healthy key across calls
        gkeys = [('k1', 'g1'), ('k2', 'g2'), ('k3', 'g3')]
        d_branch = {'brief': '冷萃茶', 'refs': ['r1'], 'parent_angle': {'title': 'P1'}}
        aff_vals = [inspire_fast._affinity_key_index(d_branch, bundle, len(gkeys)) for _ in range(5)]
        assert len(set(aff_vals)) == 1, aff_vals

        # Non-blocking fast_preview + same-key affinity across all 3 primary tracks
        buf = io.BytesIO()

        class _H:
            close_connection = False
            wfile = buf
            def send_response(self, c): pass
            def send_header(self, k, v): pass
            def end_headers(self): pass

        primary_keys = []

        def _fake_stream_dir(slot_idx, arch_zh, arch_en, arch_desc, lang, shared_prefix, media_bundle, key_order,
                             cancel_ev, register_resp, on_thought, on_partial, on_first_content=None):
            primary_keys.append(key_order[0][0])
            if on_first_content:
                on_first_content(slot_idx)
            item = {
                'tag': f'T{slot_idx}', 'title': f'Dir {slot_idx}', 'slug': f'dir-{slot_idx}',
                'why_unexpected': 'w', 'visual_metaphor': 'v', 'hook_line': 'h',
                'recommended_seconds': 15, 'image_prompt': '', 'video_prompt': '',
            }
            on_partial(slot_idx, item, True, None)
            return item, None

        def _no_prefetch(*a, **k):
            fut = inspire_fast.Future()
            fut.set_result(None)
            return fut

        with patch.object(imgapi, 'sticky_gemini_keys', return_value=gkeys), \
             patch.object(inspire_fast, 'fast_preview', side_effect=lambda *a, **k: (time.sleep(0.7), ({'diagnosis': 'slow', 'style_anchor': 'slow'}, None))[1]), \
             patch.object(inspire_fast, '_prefetch_card_prompts', side_effect=_no_prefetch), \
             patch.object(inspire_fast, '_stream_single_direction', side_effect=_fake_stream_dir):
            t1 = time.monotonic()
            inspire_fast.stream_inspire(
                _H(), {'brief': 'test', 'aspect': '16:9', 'parent_angle': {'title': 'Root'}},
                Path(td), Path(td), None, server.fail, lambda o: json.dumps(o, ensure_ascii=False),
                RuntimeError, lambda *a: None, 'v', '127.0.0.1', t1,
            )
            race_ms = (time.monotonic() - t1) * 1000.0
        evs = [json.loads(ln) for ln in buf.getvalue().decode('utf-8').splitlines() if ln.strip()]
        done_ev = [e for e in evs if e.get('type') == 'done']
        assert done_ev and len(done_ev[-1]['data']['directions']) == 3 and race_ms < 200.0, (done_ev, race_ms)
        assert len(primary_keys) == 3 and len(set(primary_keys)) == 1, primary_keys
        print(f'PASS SharedMediaBundle & inspire_fast: 4-file upload parallel peak={fc.peak} in {el_ms:.1f}ms (~{240 / max(1, el_ms):.1f}x vs 240ms serial), 3-track affinity={primary_keys}, race_done={race_ms:.1f}ms (0ms fast_fut stall)')


def test_image_director_linear_and_cache():
    # Benchmark O(L) IncrementalCardJsonParser vs O(L^2) director.preview on 30KB 200-chunk stream
    big_doc = json.dumps(['中文描述' * 1500, 'Detailed English commercial visual prompt ' * 450, 'tea-house'], ensure_ascii=False)
    step = max(1, len(big_doc) // 200)
    chunks = [big_doc[i:i + step] for i in range(0, len(big_doc), step)]

    seen_lin = []
    cb = director._make_array_chunk_cb(seen_lin.append)
    t0 = time.monotonic()
    for ch in chunks:
        cb(ch)
    lin_ms = (time.monotonic() - t0) * 1000.0

    t1 = time.monotonic()
    acc = []
    for ch in chunks:
        acc.append(ch)
        director.preview(''.join(acc))
    quad_ms = (time.monotonic() - t1) * 1000.0
    assert seen_lin and len(seen_lin[-1]) >= 2 and lin_ms < max(25.0, quad_ms), (lin_ms, quad_ms)

    # Prompt cache (in-process + SQLite prompt_cache)
    with tempfile.TemporaryDirectory() as td:
        old_data, old_keys = server.DATA, server.KEYS
        server.DATA = Path(td) / 'data'
        server.KEYS = Path(td) / 'keys'
        server.KEYS.mkdir(parents=True, exist_ok=True)
        (server.KEYS / 'vertex-api-key').write_text('vkey-test\n')
        server.setup()
        image_director.clear_cache()
        calls = [0]
        fake_json = json.dumps([
            '一座被晨雾包裹的木质山间茶馆，暖光透窗而出',
            'A richly detailed wooden mountain teahouse enveloped in cool dawn mist with warm amber interior glow, crisp architectural grain and soft atmospheric depth. ' * 3,
            'mountain-teahouse',
        ], ensure_ascii=False)
        try:
            with patch.object(imgapi, 'sticky_gemini_keys', return_value=[]), \
                 patch.object(director, 'generate', side_effect=lambda *a, **k: (calls.__setitem__(0, calls[0] + 1), fake_json)[1]):
                r1 = image_director.plan({'prompt': '山间茶馆缓存测试', 'aspect': 'landscape'}, server.KEYS, server.fail)
                r2 = image_director.plan({'prompt': '山间茶馆缓存测试', 'aspect': 'landscape'}, server.KEYS, server.fail)
                assert calls[0] == 1 and r1 == r2, (calls[0], r1, r2)
                # Clear RAM cache -> hits SQLite prompt_cache with 0 LLM calls!
                image_director.clear_cache()
                r3 = image_director.plan({'prompt': '山间茶馆缓存测试', 'aspect': 'landscape'}, server.KEYS, server.fail)
                assert calls[0] == 1 and r3 == r1, calls[0]
                # Retry with avoid bypasses cache
                r4 = image_director.plan({'prompt': '山间茶馆缓存测试', 'aspect': 'landscape', 'avoid': ['old']}, server.KEYS, server.fail)
                assert calls[0] == 2 and r4['route'] == 'image', calls[0]
            print(f'PASS image_director: O(L) stream={lin_ms:.2f}ms vs O(L^2)={quad_ms:.2f}ms ({quad_ms / max(0.05, lin_ms):.1f}x faster), RAM+SQLite prompt_cache 0-call hits OK')
        finally:
            server.DATA, server.KEYS = old_data, old_keys
            image_director.clear_cache()


def test_videoapi_8way_and_imgapi_fast():
    # Class B red-line invariance checks
    import inspect
    sig = inspect.signature(imgapi.render)
    assert sig.parameters['providers'].default == ('openai', 'vertex', 'gemini'), sig
    assert image_director.MODEL == 'gemini-4-hydrogen'
    assert director.INSPIRE_THINKING == 'HIGH'
    assert flow_pacing.DEFAULT_MAX_PER_HOUR == 8 and flow_pacing.DEFAULT_MIN_GAP_SEC == 180

    with tempfile.TemporaryDirectory() as td:
        mp4_bytes = _make_valid_mp4(Path(td) / 'sample.mp4')
        mp4_b64 = base64.b64encode(mp4_bytes).decode('ascii')
        resp_body = json.dumps({
            'status': 'completed',
            'steps': [{'type': 'model_output', 'content': [{'type': 'video', 'mime_type': 'video/mp4', 'data': mp4_b64}]}],
        }).encode('utf-8')

        inflight = [0]
        peak = [0]
        tok_calls = [0]
        lock = threading.Lock()

        class _MockVidTok(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def do_POST(self):
                n = int(self.headers.get('Content-Length') or '0')
                self.rfile.read(n)
                if self.path == '/oauth/token':
                    with lock:
                        tok_calls[0] += 1
                    time.sleep(0.06)
                    raw = json.dumps({'access_token': 'ya29.sf-token', 'expires_in': 3600}).encode('utf-8')
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                with lock:
                    inflight[0] += 1
                    peak[0] = max(peak[0], inflight[0])
                try:
                    time.sleep(0.16)
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(resp_body)))
                    self.end_headers()
                    self.wfile.write(resp_body)
                finally:
                    with lock:
                        inflight[0] -= 1

            def log_message(self, *a):
                pass

        srv = ThreadingHTTPServer(('127.0.0.1', 0), _MockVidTok)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        old = (imgapi.GEMINI_BASE, imgapi.VERTEX_TOKEN_URL, imgapi.VERTEX_KEYS_DIR, imgapi.VERTEX_SA_FILE, imgapi.GEMINI_ENV, videoapi._UPLOAD_SEM, videoapi._GEN_SEM)
        try:
            imgapi.GEMINI_BASE = f'http://127.0.0.1:{port}/v1beta'
            imgapi.VERTEX_TOKEN_URL = f'http://127.0.0.1:{port}/oauth/token'
            imgapi.VERTEX_KEYS_DIR = imgapi.VERTEX_SA_FILE = imgapi.GEMINI_ENV = str(Path(td) / 'none')
            videoapi._UPLOAD_SEM = threading.BoundedSemaphore(4)
            videoapi._GEN_SEM = threading.BoundedSemaphore(8)

            # 1. Verify 8 concurrent videoapi.render() calls execute in 1 wave (not throttled to 4!)
            with patch.dict(os.environ, {'GEMINI_API_KEY': 'gk-conc-test'}), \
                 patch.object(imgapi, '_held', {}):
                t0 = time.monotonic()
                with ThreadPoolExecutor(max_workers=8) as pool:
                    futs = [
                        pool.submit(videoapi.render, f'shot {i}', 8, '16:9', '720p', None, [], Path(td) / f'out_{i}.mp4')
                        for i in range(8)
                    ]
                    outs = [f.result() for f in futs]
                wave_ms = (time.monotonic() - t0) * 1000.0
            assert len(outs) == 8 and peak[0] >= 7 and wave_ms < 300.0, (peak[0], wave_ms)

            # 2. Verify vertex_access_token SingleFlight (8 concurrent threads -> 1 OAuth2 POST)
            from cryptography.hazmat.primitives.asymmetric import rsa
            from cryptography.hazmat.primitives import serialization
            priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
            pem = priv.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode('ascii')
            sa_dict = {'client_email': 't@p.iam.gserviceaccount.com', 'private_key': pem, 'project_id': 'proj-sf'}
            with imgapi._vertex_tok_lock:
                imgapi._vertex_toks.clear()
                imgapi._vertex_tok.update(token='', exp=0.0, src='')
            with ThreadPoolExecutor(max_workers=8) as pool:
                toks = list(pool.map(lambda _: imgapi.vertex_access_token(sa_dict), range(8)))
            assert tok_calls[0] == 1 and all(t == 'ya29.sf-token' for t in toks), (tok_calls[0], toks)

            # 3. Verify Pillow fast save_png_bytes + single-pass SHA-256 (graceful ffmpeg fallback when PIL is absent)
            if _PILImage is not None:
                im = _PILImage.new('RGB', (1024, 1024), (40, 120, 200))
                buf = io.BytesIO()
                im.save(buf, format='JPEG', quality=90)
                jpg_raw = buf.getvalue()
                png_tag = 'Pillow PNG'
            else:
                jpg_raw = subprocess.run(
                    ['ffmpeg', '-y', '-nostdin', '-loglevel', 'error', '-f', 'lavfi', '-i', 'color=c=0x2878c8:s=256x256:d=0.1',
                     '-frames:v', '1', '-f', 'image2pipe', '-vcodec', 'mjpeg', 'pipe:1'],
                    check=True, capture_output=True,
                ).stdout
                png_tag = 'ffmpeg fallback PNG (PIL unavailable)'
            out_png = Path(td) / 'fast.png'
            t2 = time.monotonic()
            sha = imgapi.save_png_bytes(jpg_raw, out_png)
            pil_ms = (time.monotonic() - t2) * 1000.0
            with out_png.open('rb') as f:
                assert media.png_file(f, out_png.stat().st_size)
                assert fw.sha_of(f) == sha
            print(f'PASS videoapi & imgapi: 8-way concurrent gen peak={peak[0]} in {wave_ms:.1f}ms (1 wave, _UPLOAD_SEM=4 decoupled), OAuth SingleFlight=1/8 POSTs, {png_tag}={pil_ms:.1f}ms')
        finally:
            imgapi.GEMINI_BASE, imgapi.VERTEX_TOKEN_URL, imgapi.VERTEX_KEYS_DIR, imgapi.VERTEX_SA_FILE, imgapi.GEMINI_ENV, videoapi._UPLOAD_SEM, videoapi._GEN_SEM = old
            srv.shutdown()
            srv.server_close()


def test_flow_worker_heartbeat_stitch_and_credits():
    with tempfile.TemporaryDirectory() as td:
        old_data, old_keys = server.DATA, server.KEYS
        server.DATA = Path(td) / 'data'
        server.KEYS = Path(td) / 'keys'
        server.KEYS.mkdir(parents=True, exist_ok=True)
        server.setup()
        with fw._beat_lock:
            fw._beat_state.update(sig=None, db_ts=0, db_seen=None)
        old_cap = fw.CAP
        try:
            # 1. Contract B: 50 rapid beats -> 1 SQLite write + atomic .flow-heartbeat.json
            db_writes = [0]
            orig_db = server.db

            def _counting_db():
                db_writes[0] += 1
                return orig_db()

            with patch.object(server, 'db', side_effect=_counting_db):
                for _ in range(50):
                    fw.beat()
                assert db_writes[0] == 1, f'Expected 1 SQLite write for 50 steady beats, got {db_writes[0]}'
                hb_path = server.DATA / fw.HEARTBEAT_FILE
                assert hb_path.is_file()
                hb = json.loads(hb_path.read_text())
                assert hb['pid'] == os.getpid() and hb['seen'] > 0, hb
                # Changing a status field triggers immediate SQLite sync
                fw.CAP = old_cap + 1
                fw.beat()
                assert db_writes[0] == 2, db_writes[0]

            # 2. Async stitch(async_join_report=True): done published BEFORE slow join_report finishes
            jid = 'async-stitch-test'
            mp4_bytes = _make_valid_mp4(Path(td) / 'clip.mp4')
            with server.db() as c:
                c.execute(
                    "INSERT INTO jobs(id,request,prompt,brief,shots,seconds,state,progress,message,created,updated,route,quality,precision,renderer,engine,lease,deadline) "
                    "VALUES(?,?,?,?,?,10,'running',90,'',1,1,'story','standard','quantized','flow','flow','lease-s',?)",
                    (jid, 'req-as', 'p', 'p', json.dumps([{'seconds': 5, 'prompt': 'a'}, {'seconds': 5, 'prompt': 'b'}]), server.now() + 900),
                )
                job = c.execute('SELECT * FROM jobs WHERE id=?', (jid,)).fetchone()
            fp = checkpoints.spec(job)
            (server.DATA / 'media').mkdir(parents=True, exist_ok=True)

            def _fake_stitch(clips, tmp, conts):
                Path(tmp).write_bytes(mp4_bytes)
                return [5.0]

            def _slow_join_report(p, times):
                time.sleep(0.22)
                return {'ok': True, 'jumps': [], 'baseline': 3.2, 'joins': [{'diff': 4.1}]}

            with patch.object(media, 'stitch', side_effect=_fake_stitch), \
                 patch.object(media, 'join_report', side_effect=_slow_join_report):
                t0 = time.monotonic()
                fw.stitch(job, fp, json.loads(job['shots']), async_join_report=True)
                pub_ms = (time.monotonic() - t0) * 1000.0
                with server.ro_db() as c:
                    r_now = c.execute('SELECT state, note FROM jobs WHERE id=?', (jid,)).fetchone()
                assert pub_ms < 120.0 and r_now['state'] == 'done', (pub_ms, dict(r_now))
                # Wait for background join_report to write note
                deadline = time.monotonic() + 1.5
                note_seen = ''
                while time.monotonic() < deadline:
                    with server.ro_db() as c:
                        note_seen = c.execute('SELECT note FROM jobs WHERE id=?', (jid,)).fetchone()[0] or ''
                    if '1 处接缝平滑' in note_seen:
                        break
                    time.sleep(0.03)
                assert '1 处接缝平滑' in note_seen, note_seen

            # 3. Non-blocking check_credits outside slot.busy=True + dynamic wake cooldown
            pacer = flow_pacing.FlowPacer(max_per_hour=8, min_gap_sec=180, waf_cooldown_sec=2400)
            slot = fw.FlowSlot('acc-fast', str(Path(td) / 'h'))
            slot.signed_in = True
            slock = threading.Lock()
            observed = {}

            def _slow_credits(prof, home, update_db=False):
                with slock:
                    observed['busy'] = slot.busy
                observed['pool_all_busy'] = pacer.pool_state([slot], slock)[0]
                time.sleep(0.15)
                return 19800

            t1 = time.monotonic()
            did, _, _ = flow_parallel.run_slot_tick(
                slot, [slot], slock, stopping=threading.Event(),
                next_auth=1e18, next_credits=0.0,
                auth_every=600, signed_out_every=30, credits_every=600, credits_retry=300,
                check_auth_fn=lambda *a, **k: True,
                check_credits_fn=_slow_credits,
                claim_fn=lambda **k: None,
                work_fn=lambda *a, **k: None,
                sync_slots_fn=lambda *a: None,
            )
            tick_ms = (time.monotonic() - t1) * 1000.0
            assert slot._credits_thread is not None
            slot._credits_thread.join(timeout=2.0)
            assert did is False and tick_ms < 80.0 and observed['busy'] is False and observed['pool_all_busy'] is False and slot.credits == 19800, (tick_ms, observed, slot.credits)

            # Dynamic wake delay tracks remaining cooldown (<5s) instead of fixed 5.0s
            clk = [1000.0]
            pacer2 = flow_pacing.FlowPacer(max_per_hour=8, min_gap_sec=10, waf_cooldown_sec=60, now_fn=lambda: clk[0])
            pacer2.note_call('acc-fast')
            clk[0] += 8.8
            rem = pacer2.next_ready_delay('acc-fast')
            assert 1.1 <= rem <= 1.3, rem
            with patch.object(fw, 'PACER', pacer2):
                w = fw._compute_slot_wake(slot)
            assert 1.1 <= w <= 1.3, w
            # Randomized inter-call jitter adds bounded 0..jitter_sec padding on top of min_gap_sec
            clk_j = [5000.0]
            pacer_j = flow_pacing.FlowPacer(
                max_per_hour=8, min_gap_sec=180, jitter_sec=45,
                now_fn=lambda: clk_j[0], jitter_fn=lambda cap: 37.0,
            )
            pacer_j.note_call('acc-j')
            clk_j[0] += 185.0
            assert not pacer_j.can_claim('acc-j') and abs(pacer_j.next_ready_delay('acc-j') - 32.0) < 0.05
            clk_j[0] += 33.0
            assert pacer_j.can_claim('acc-j')
            old_j_env = os.environ.pop('H3_FLOW_JITTER_SEC', None)
            try:
                assert flow_pacing.FlowPacer().jitter_sec == flow_pacing.DEFAULT_JITTER_SEC == 45
            finally:
                if old_j_env is not None:
                    os.environ['H3_FLOW_JITTER_SEC'] = old_j_env
            print(f'PASS flow_worker: Contract B 50 beats -> 1 SQLite write, async stitch delivered in {pub_ms:.1f}ms (vs 220ms join_report), async credits tick={tick_ms:.1f}ms busy=False, dyn_wake={w:.2f}s, jitter=ok')
        finally:
            fw.CAP = old_cap
            server.DATA, server.KEYS = old_data, old_keys
            with fw._beat_lock:
                fw._beat_state.update(sig=None, db_ts=0, db_seen=None)


def test_storyboard_export_qa_and_shot_tasks():
    # 1. storyboard_llm._gemini_stream_plan: includeThoughts=True + on_thought before on_chunk + TTFTAdaptiveHedger
    captured_cfg = {}

    class _MockThoughtSSE(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def do_POST(self):
            n = int(self.headers.get('Content-Length') or '0')
            body = json.loads(self.rfile.read(n).decode('utf-8'))
            captured_cfg['tc'] = (body.get('generationConfig') or {}).get('thinkingConfig')
            e1 = 'data: ' + json.dumps({'candidates': [{'content': {'parts': [{'thought': True, 'text': 'Planning 3 beats'}]}}]}) + '\n\n'
            e2 = 'data: ' + json.dumps({'candidates': [{'content': {'parts': [{'text': '{"director_statement":"Crisp","shots":[{"title":"S1","seconds":10}]}'}]}}]}) + '\n\n'
            raw = (e1 + e2).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(('127.0.0.1', 0), _MockThoughtSSE)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    old_base = imgapi.GEMINI_BASE
    try:
        imgapi.GEMINI_BASE = f'http://127.0.0.1:{port}/v1beta'
        order = []
        hedger = stream_opt.TTFTAdaptiveHedger(cold_start_sec=2.0, min_delay_sec=0.5, max_delay_sec=5.0)
        with patch.object(imgapi, 'sticky_gemini_keys', return_value=[('primary', 'gk-sb')]):
            parsed, usage = storyboard_llm._gemini_stream_plan(
                None,
                {'contents': [{'role': 'user', 'parts': [{'text': 'plan'}]}], 'generationConfig': {'responseMimeType': 'application/json'}},
                model='gemini-4-neon', thinking='MEDIUM',
                on_thought=lambda t: order.append(('thought', t)),
                on_chunk=lambda c: order.append(('chunk', c)),
                hedger=hedger,
            )
        assert captured_cfg['tc'] == {'thinkingLevel': 'MEDIUM', 'includeThoughts': True}, captured_cfg
        assert parsed and order[0][0] == 'thought' and order[1][0] == 'chunk' and hedger.snapshot()['samples'] >= 1, (order, hedger.snapshot())
    finally:
        imgapi.GEMINI_BASE = old_base
        srv.shutdown()
        srv.server_close()

    # 2. storyboard.extract_bible prompt_cache
    storyboard.clear_bible_cache()
    llm_calls = [0]
    fake_bible = {
        'one_liner': 'Matte amber tea bottle', 'location_time': 'Morning studio', 'lighting_spec': 'Soft key',
        'palette_60_30_10': ['#111111', '#DDDDDD', '#CC6600'], 'optics_feel': '50mm', 'audio_bed': 'Glass clink',
        'imperfections': 'Film grain', 'rules': 'Clean bottle',
    }
    with patch.object(storyboard_llm, '_gemini_json_call', side_effect=lambda *a, **k: (llm_calls.__setitem__(0, llm_calls[0] + 1), (fake_bible, None))[1]):
        b1 = storyboard.extract_bible({'brief': '冷萃茶缓存测试', 'style': '暖光'}, None, None, server.fail)
        b2 = storyboard.extract_bible({'brief': '冷萃茶缓存测试', 'style': '暖光'}, None, None, server.fail)
    assert llm_calls[0] == 1 and b2.get('cached') is True and b1['bible'] == b2['bible'], (llm_calls[0], b2)

    # 3. storyboard_export.stitch_smooth_audio parallel ffprobe speedup
    probe_peak = [0]
    probe_cur = [0]
    plock = threading.Lock()

    def _fake_sig(p):
        with plock:
            probe_cur[0] += 1
            probe_peak[0] = max(probe_peak[0], probe_cur[0])
        time.sleep(0.05)
        with plock:
            probe_cur[0] -= 1
        return {'v': str(p), 'a': None, 'w': 640, 'h': 360, 'dur': 2.0}

    with patch.object(media, '_stream_sig', side_effect=_fake_sig), \
         patch.object(sb_exp, '_stitch_fallback_with_sigs', side_effect=lambda clips, dest, sigs, mm: {'sigs': [s['v'] for s in sigs]}):
        t0 = time.monotonic()
        res_st = sb_exp.stitch_smooth_audio([Path(f'c{i}.mp4') for i in range(6)], Path('/tmp/unused.mp4'))
        probe_ms = (time.monotonic() - t0) * 1000.0
    assert probe_peak[0] >= 4 and probe_ms < 160.0 and res_st['sigs'] == [f'c{i}.mp4' for i in range(6)], (probe_peak[0], probe_ms, res_st)

    # 4. decision_qa: large PNG downscale + thumb fast-path + preflight cache + 401 key failover
    with tempfile.TemporaryDirectory() as td:
        old_data, old_keys, old_base_qa = server.DATA, server.KEYS, decision_qa.DECISIONS_BASE
        server.DATA = Path(td) / 'data'
        server.KEYS = Path(td) / 'keys'
        server.KEYS.mkdir(parents=True, exist_ok=True)
        server.setup()
        decision_qa.clear_preflight_cache()

        jid = 'b' * 32
        p_img = media.path(server.DATA, jid, image=True)
        p_img.parent.mkdir(parents=True, exist_ok=True)
        row = {'id': jid, 'precision': 'image-bf16', 'media_sha': 'abc123'}
        if _PILImage is not None:
            rng = random.Random(42)
            im = _PILImage.frombytes('RGB', (1600, 1200), rng.randbytes(1600 * 1200 * 3))
            im.save(p_img, format='PNG', compress_level=1)
            orig_sz = p_img.stat().st_size
            blk, kind = decision_qa._read_media_block(server.DATA, row, resolution='low')
            down_sz = len(base64.b64decode(blk['data']))
            assert kind == 'image' and blk['mime_type'] == 'image/jpeg' and down_sz < orig_sz * 0.15, (orig_sz, down_sz)
            qa_note = f'QA payload {orig_sz // 1024}KB -> {down_sz // 1024}KB ({orig_sz / max(1, down_sz):.1f}x smaller)'
        else:
            subprocess.run(
                ['ffmpeg', '-y', '-nostdin', '-loglevel', 'error', '-f', 'lavfi', '-i', 'testsrc=size=160x120:d=0.1',
                 '-frames:v', '1', str(p_img)],
                check=True, capture_output=True,
            )
            orig_sz = p_img.stat().st_size
            blk, kind = decision_qa._read_media_block(server.DATA, row, resolution='low')
            assert kind == 'image' and blk['mime_type'] == 'image/png' and len(base64.b64decode(blk['data'])) == orig_sz
            qa_note = 'QA fallback (PIL unavailable, thumb fast-path verified)'

        # Existing thumb_path used directly
        tp = media.thumb_path(server.DATA, row, size='lg', fmt='jpg')
        tp.parent.mkdir(parents=True, exist_ok=True)
        thumb_bytes = b'\xff\xd8\xff\xe0' + b'x' * 900
        tp.write_bytes(thumb_bytes)
        blk_t, _ = decision_qa._read_media_block(server.DATA, row, resolution='low')
        assert base64.b64decode(blk_t['data']) == thumb_bytes

        # 401 key failover + preflight cache
        qa_hits = []

        class _MockQA401(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def do_POST(self):
                n = int(self.headers.get('Content-Length') or '0')
                self.rfile.read(n)
                k = self.headers.get('x-goog-api-key', '')
                qa_hits.append(k)
                if k == 'bad-401-key':
                    raw = b'{"error":"invalid key"}'
                    self.send_response(401)
                    self.send_header('Content-Length', str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                raw = json.dumps({
                    'answers': {
                        'safety_policy_risk': {'type': 'noul', 'noul': 0.01},
                        'meta_layout_text_leak': {'type': 'noul', 'noul': 0.02},
                        'anatomy_or_physics_trap': {'type': 'noul', 'noul': 0.03},
                        'prompt_clarity': {'type': 'score', 'score': 2.8},
                    },
                    'usage': {'total_input_tokens': 200},
                }).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *a):
                pass

        qasrv = ThreadingHTTPServer(('127.0.0.1', 0), _MockQA401)
        qaport = qasrv.server_address[1]
        threading.Thread(target=qasrv.serve_forever, daemon=True).start()
        try:
            decision_qa.DECISIONS_BASE = f'http://127.0.0.1:{qaport}/v1beta'
            with patch.object(imgapi, 'gemini_keys', return_value=[('primary', 'bad-401-key'), ('key2', 'good-key')]), \
                 patch.object(imgapi, '_gemini_rr', 0), \
                 patch.object(imgapi, '_gemini_cool', {}):
                pf1 = decision_qa.check_prompt_preflight(server.db, server.ro_db, 'Sunlight over calm porcelain teapot', kind='image')
                assert pf1['ok'] and pf1['preflight']['verdict'] == 'PASS' and qa_hits == ['bad-401-key', 'good-key'], (pf1, qa_hits)
                pf2 = decision_qa.check_prompt_preflight(server.db, server.ro_db, 'Sunlight over calm porcelain teapot', kind='image')
                assert pf2['ok'] and pf2.get('cached') is True and len(qa_hits) == 2, (pf2, qa_hits)

            # 5. shot_tasks.offer single-query checkpoint filtering
            with server.db() as c:
                st_shots = [{'seconds': 5, 'prompt': f's{i}', 'cut': (i in (1, 2, 4))} for i in range(5)]
                c.execute(
                    "INSERT INTO jobs(id,request,prompt,brief,shots,seconds,state,progress,message,created,updated,route,quality,precision,renderer,lease) "
                    "VALUES('st1','req-st1','p','p',?,25,'running',0,'',1,1,'story','standard','quantized','h3','L1')",
                    (json.dumps(st_shots),),
                )
                jrow = c.execute("SELECT * FROM jobs WHERE id='st1'").fetchone()
                sp = checkpoints.spec(jrow)
                c.execute("INSERT INTO shot_checkpoints(job,ix,spec,sha,size,created) VALUES('st1',2,?,'s',10,1)", (sp,))
                shot_tasks.offer(c, jrow)
                offered = [r[0] for r in c.execute("SELECT ix FROM shot_tasks WHERE job_id='st1' ORDER BY ix")]
                assert offered == [1, 4], offered
            print(f'PASS storyboard/export/QA/shot_tasks: includeThoughts+Hedger OK, bible cache 0-call hit, 6x ffprobe parallel={probe_ms:.1f}ms (peak={probe_peak[0]}), {qa_note} + 401 failover + preflight cache OK')
        finally:
            decision_qa.DECISIONS_BASE = old_base_qa
            qasrv.shutdown()
            qasrv.server_close()
            server.DATA, server.KEYS = old_data, old_keys
            decision_qa.clear_preflight_cache()


def main():
    test_http_pool_keepalive()
    test_director_flow_slim_and_hedger()
    test_media_parallel_and_inspire_affinity()
    test_image_director_linear_and_cache()
    test_videoapi_8way_and_imgapi_fast()
    test_flow_worker_heartbeat_stitch_and_credits()
    test_storyboard_export_qa_and_shot_tasks()
    print('ALL PERF V4 AI CHECKS PASSED')


if __name__ == '__main__':
    main()
