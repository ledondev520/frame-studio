"""Verification suite for Wave 1 Bottleneck P5 (Balanced SOTA Tier 2).

Validates TTFTAdaptiveHedger, GeminiFileCache (HMAC key isolation + fallback),
IncrementalCardJsonParser (correctness + O(L) <50ms on 150 KB JSON),
stream_extract_base64_to_file (12 MB MP4 byte-for-byte with <2 MiB peak RAM),
StreamingMultipartBody (exact Content-Length + RFC match + live imgapi/videoapi),
and inspire_fast adaptive 3-primary + staggered TTFT hedging.
"""
import base64
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import struct
import tempfile
import threading
import time
import tracemalloc

import director
import imgapi
import inspire_fast
import media
import refs as refs_mod
import stream_opt
import videoapi


class _FakeClock:
    def __init__(self, start=1000.0):
        self.t = float(start)

    def __call__(self):
        return self.t

    def advance(self, dt):
        self.t += float(dt)


def _make_valid_mp4(total_bytes):
    """Build a minimal structurally valid MP4 accepted by media.video_file() of ~total_bytes."""
    def box(kind, payload):
        return struct.pack('>I4s', 8 + len(payload), kind) + payload

    ftyp = box(b'ftyp', b'isom\x00\x00\x02\x00isommp41')
    hdlr = box(b'hdlr', b'\x00' * 8 + b'vide' + b'\x00' * 12)
    mdia = box(b'mdia', hdlr)
    trak = box(b'trak', mdia)
    moov = box(b'moov', trak)
    mdat_payload_len = max(64, total_bytes - len(ftyp) - len(moov) - 8)
    pattern = bytes((i * 37 + 13) & 0xFF for i in range(4096))
    reps, rem = divmod(mdat_payload_len, len(pattern))
    mdat = box(b'mdat', pattern * reps + pattern[:rem])
    return ftyp + mdat + moov


class _StreamingJsonMp4Wrapper:
    """Zero-buffer streaming reader emitting a valid JSON Interactions response around an MP4."""

    def __init__(self, mp4_path, prefix=None, suffix=None):
        self._mp4_path = Path(mp4_path)
        self._prefix = prefix if prefix is not None else (
            b'{"status":"completed","steps":[{"type":"model_output","content":['
            b'{"type":"video","mime_type":"video/mp4","data":"'
        )
        self._suffix = suffix if suffix is not None else b'"}]}],"usageMetadata":{"promptTokenCount":128}}'
        self._phase = 0
        self._buf = bytearray()
        self._fh = self._mp4_path.open('rb')

    def read(self, n=65536):
        while len(self._buf) < n:
            if self._phase == 0:
                self._buf.extend(self._prefix)
                self._phase = 1
            elif self._phase == 1:
                raw = self._fh.read(49152)  # 3 * 16384 -> exact 65536 base64 chars
                if not raw:
                    self._fh.close()
                    self._buf.extend(self._suffix)
                    self._phase = 2
                else:
                    b64 = base64.b64encode(raw).replace(b'/', b'\\/')
                    self._buf.extend(b64)
                    self._buf.extend(b'\n')
            else:
                break
        if not self._buf:
            return b''
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out


# ---- Test 1: TTFTAdaptiveHedger ----

def test_ttft_adaptive_hedger():
    clk = _FakeClock(100.0)
    h = stream_opt.TTFTAdaptiveHedger(
        window_size=128, cold_start_sec=3.0, min_delay_sec=0.5, max_delay_sec=10.0,
        percentile=0.90, min_samples=5, budget_ratio=0.15, bucket_cap=2.0,
        initial_tokens=1.0, cb_cooldown_sec=30.0, timeout_window_sec=10.0,
        timeout_spike_threshold=3, clock=clk,
    )
    assert h.hedge_delay() == 3.0
    for _ in range(80):
        h.record_ttft(9.0)  # evicted once sliding window reaches 128 newer samples
    for _ in range(115):
        h.record_ttft(1.2)
    for i in range(13):
        h.record_ttft(3.5 + i * 0.1)
    snap = h.snapshot()
    assert snap['samples'] == 128, snap
    assert 3.4 <= snap['p90'] <= 3.7, snap
    assert 4.0 <= snap['p95'] <= 4.3, snap

    # Token bucket cap: initial_tokens=1.0 allows 1 hedge, then denies until 7 primaries replenish 1.05
    assert h.try_acquire_hedge() is True
    assert h.try_acquire_hedge() is False
    for _ in range(6):
        h.record_primary()
    assert h.try_acquire_hedge() is False
    h.record_primary()
    assert h.try_acquire_hedge() is True
    assert h.try_acquire_hedge() is False

    for _ in range(30):
        h.record_primary()
    assert h.snapshot()['tokens'] == 2.0

    # 429 circuit breaker suppresses hedging even with full bucket, then resets after cooldown
    h.record_rate_limit(429)
    assert h.is_circuit_open() is True
    assert h.try_acquire_hedge() is False
    clk.advance(29.0)
    assert h.is_circuit_open() is True
    assert h.try_acquire_hedge() is False
    clk.advance(2.0)
    assert h.is_circuit_open() is False
    assert h.try_acquire_hedge() is True

    # Timeout spike circuit breaker: 3 timeouts in window trips CB
    h.record_timeout()
    h.record_timeout()
    assert h.is_circuit_open() is False
    h.record_timeout()
    assert h.is_circuit_open() is True
    assert h.try_acquire_hedge() is False
    clk.advance(31.0)
    assert h.is_circuit_open() is False
    print('PASS TTFTAdaptiveHedger: sliding p90/p95, 15% token bucket cap, 429 & timeout circuit breakers')


# ---- Test 2: GeminiFileCache (HMAC Key Isolation + TTL + Fallback + Prefix Alignment) ----

def test_gemini_file_cache():
    clk = _FakeClock(500.0)
    uploads = []
    mode = {'status': 200}

    class FakeFilesServer(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_POST(self):
            n = int(self.headers.get('Content-Length') or 0)
            body = self.rfile.read(n)
            key = self.headers.get('x-goog-api-key', '')
            uploads.append((self.path, key, len(body)))
            if mode['status'] != 200:
                out = b'{"error":{"code":404,"message":"not found"}}'
                self.send_response(mode['status'])
                self.send_header('Content-Length', str(len(out)))
                self.end_headers()
                self.wfile.write(out)
                return
            ktag = hashlib.sha256(key.encode()).hexdigest()[:8]
            out = json.dumps({'file': {'uri': f'https://generativelanguage.googleapis.com/v1beta/files/{ktag}-{len(uploads)}'}}).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(out)))
            self.end_headers()
            self.wfile.write(out)

    srv = ThreadingHTTPServer(('127.0.0.1', 0), FakeFilesServer)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f'http://127.0.0.1:{srv.server_port}/v1beta'
    try:
        with tempfile.TemporaryDirectory() as td:
            img = Path(td) / 'sample.png'
            img.write_bytes(b'\x89PNG\r\n\x1a\n' + b'X' * 4096)

            strict_fc = stream_opt.GeminiFileCache(min_upload_bytes=0, allow_custom_base=False, clock=clk)
            assert strict_fc.is_supported_base('https://generativelanguage.googleapis.com/v1beta') is True
            assert strict_fc.is_supported_base('https://custom-proxy.example.com/v1beta') is False
            assert strict_fc.is_supported_base(base) is False
            bundle = stream_opt.SharedMediaBundle([(img, 'image/png')], style='camel')
            inline_b1, used_f1 = bundle.parts_json_for_key('gem-dummy-alpha-0001', 'https://custom-proxy.example.com/v1beta', file_cache=strict_fc)
            inline_b2, used_f2 = bundle.parts_json_for_key('gem-dummy-bravo-0002', 'https://custom-proxy.example.com/v1beta', file_cache=strict_fc)
            assert used_f1 is False and used_f2 is False and inline_b1 is inline_b2 and b'inlineData' in inline_b1

            fc = stream_opt.GeminiFileCache(min_upload_bytes=0, allow_custom_base=True, clock=clk)
            KEY_A = 'gem-dummy-alpha-0001'
            KEY_B = 'gem-dummy-bravo-0002'
            uri_a1 = fc.get_or_upload(KEY_A, img, 'image/png', base)
            uri_a2 = fc.get_or_upload(KEY_A, img, 'image/png', base)
            uri_b1 = fc.get_or_upload(KEY_B, img, 'image/png', base)
            assert uri_a1 and uri_a1 == uri_a2, (uri_a1, uri_a2)
            assert uri_b1 and uri_b1 != uri_a1, (uri_a1, uri_b1)
            assert len(uploads) == 2 and uploads[0][0] == '/upload/v1beta/files', uploads

            cache_dump = repr(list(fc._entries.items()))
            assert KEY_A not in cache_dump and KEY_B not in cache_dump

            clk.advance(46 * 3600 + 5)
            uri_a3 = fc.get_or_upload(KEY_A, img, 'image/png', base)
            assert uri_a3 and uri_a3 != uri_a1 and len(uploads) == 3

            fc2 = stream_opt.GeminiFileCache(min_upload_bytes=0, allow_custom_base=True, clock=clk)
            mode['status'] = 404
            fb_bytes, used_files = bundle.parts_json_for_key(KEY_A, base, file_cache=fc2)
            assert used_files is False and fb_bytes is bundle.inline_json_bytes()
            assert fc2.is_supported_base(base) is False

            shared_txt = stream_opt.json_dumps_bytes({'text': 'SHARED_BRIEF'})
            gcfg = stream_opt.json_dumps_bytes({'temperature': 0.8})
            p1 = stream_opt.build_aligned_payload('SYS', bundle, shared_txt, stream_opt.json_dumps_bytes({'text': 'BRANCH_1'}), gcfg).to_bytes()
            p2 = stream_opt.build_aligned_payload('SYS', bundle, shared_txt, stream_opt.json_dumps_bytes({'text': 'BRANCH_2'}), gcfg).to_bytes()
            idx1, idx2 = p1.index(b'BRANCH_1'), p2.index(b'BRANCH_2')
            assert idx1 == idx2 and p1[:idx1] == p2[:idx2]
            assert p1.index(b'inlineData') < p1.index(b'SHARED_BRIEF') < idx1
    finally:
        srv.shutdown()
        srv.server_close()
    print('PASS GeminiFileCache: HMAC key isolation, 46h TTL, 404 auto-disable fallback & byte-identical prefix alignment')


# ---- Test 3: IncrementalCardJsonParser (Exactness + Linear O(L) <50ms on 150 KB) ----

def test_incremental_card_json_parser():
    sample_obj = {
        'topic_title': '山间“茶事”\\演示',
        'diagnosis': '跳出套路，保留原义 "quote" \\\\ path',
        'directions': [
            {'tag': '反差', 'title': '热敏小票高楼', 'visual_metaphor': '雨夜青瓷茶盏', 'recommended_seconds': 15},
            {'tag': '微距', 'title': '茶汤沸腾瞬间', 'visual_metaphor': '气泡破裂慢镜', 'recommended_seconds': 10},
        ],
    }
    raw_bytes = json.dumps(sample_obj, ensure_ascii=False).encode('utf-8')
    p = stream_opt.IncrementalCardJsonParser(min_delta_bytes=16, small_limit=1024)
    mid_snaps = 0
    for i in range(0, len(raw_bytes), 5):
        p.feed(raw_bytes[i:i + 5])
        s = p.snapshot()
        if isinstance(s, dict) and s:
            mid_snaps += 1
    assert mid_snaps >= 10 and p.snapshot(force=True) == sample_obj

    assert stream_opt.close_partial_json('{"a":"hi\\\\') == {'a': 'hi\\'}
    assert stream_opt.close_partial_json('{"a":"hi\\\\\\') == {'a': 'hi\\'}
    assert stream_opt.close_partial_json('{"a":"\\u4e2d\\u4e') == {'a': '中'}
    assert stream_opt.close_partial_json('{"a":1,"b"') == {'a': 1}
    assert stream_opt.close_partial_json('{"a":1,"b":') == {'a': 1, 'b': None}
    assert stream_opt.preview_string_array('["第一句","第二\\u4e') == ['第一句', '第二']

    def bench(num_cards):
        cards = [
            {
                'id': i,
                'tag': f'tag-{i}',
                'title': f'Commercial angle #{i} with sharp visual contrast',
                'why_unexpected': 'Avoids generic slow-mo by foregrounding tactile physics and authentic foley.',
                'visual_metaphor': 'Macro lens tracks condensation rolling down matte ceramic in warm dawn rim light ' * 2,
                'hook_line': f'What actually happens in second {i % 15}?',
                'recommended_seconds': 15 if i % 2 else 10,
            }
            for i in range(num_cards)
        ]
        doc = {'topic_title': 'Benchmark', 'diagnosis': 'Fast streaming test', 'directions': cards}
        payload = json.dumps(doc, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        parser = stream_opt.IncrementalCardJsonParser(min_delta_bytes=256, growth_ratio=0.05, small_limit=1024)
        t0 = time.perf_counter()
        for off in range(0, len(payload), 128):
            parser.feed(payload[off:off + 128])
            parser.snapshot()
        final = parser.snapshot(force=True)
        dt_ms = (time.perf_counter() - t0) * 1000.0
        assert final == doc
        return len(payload), dt_ms

    sz30, ms30 = bench(80)
    sz150, ms150 = bench(400)
    assert sz150 >= 150_000, f'expected >=150KB payload, got {sz150}'
    assert ms150 < 50.0, f'150 KB incremental parse took {ms150:.2f} ms (budget < 50 ms)'
    ratio = ms150 / max(ms30, 0.5)
    assert ratio < 12.0, f'scaling looks super-linear: 30KB={ms30:.2f}ms vs 150KB={ms150:.2f}ms (ratio={ratio:.2f})'
    print(f'PASS IncrementalCardJsonParser: UTF-8/escape edges OK, {sz30//1024}KB={ms30:.2f}ms, {sz150//1024}KB={ms150:.2f}ms (<50ms, linear ratio={ratio:.2f}x)')


# ---- Test 4: stream_extract_base64_to_file (12 MB MP4, <2 MiB Peak RAM) ----

def test_stream_extract_base64_12mb():
    with tempfile.TemporaryDirectory() as td:
        src_mp4 = Path(td) / 'src_12mb.mp4'
        out_mp4 = Path(td) / 'decoded_12mb.mp4'
        mp4_bytes = _make_valid_mp4(12 * 1024 * 1024)
        src_mp4.write_bytes(mp4_bytes)
        expected_sha = hashlib.sha256(mp4_bytes).hexdigest()
        expected_size = len(mp4_bytes)
        del mp4_bytes

        reader = _StreamingJsonMp4Wrapper(src_mp4)
        tracemalloc.start()
        try:
            t0 = time.perf_counter()
            res = stream_opt.stream_extract_base64_to_file(reader, out_mp4, field_names=('bytesBase64Encoded', 'b64_json', 'data'))
            dt_ms = (time.perf_counter() - t0) * 1000.0
            _, peak_bytes = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()

        assert res.extracted is True and res.field_name == 'data', (res.extracted, res.field_name)
        assert res.bytes_written == expected_size and out_mp4.stat().st_size == expected_size
        assert stream_opt.file_sha256(out_mp4) == expected_sha, 'decoded 12 MB MP4 SHA mismatch!'
        assert res.meta and res.meta.get('status') == 'completed'
        with out_mp4.open('rb') as vf:
            assert media.video_file(vf, expected_size) is True, 'decoded MP4 failed box validation'
        peak_mib = peak_bytes / (1024 * 1024)
        assert peak_mib < 2.0, f'peak RAM {peak_mib:.2f} MiB exceeded 2 MiB budget!'

        oai_out = Path(td) / 'oai.bin'
        raw_small = b'\x89PNG\r\n\x1a\nhello-openai-b64'
        oai_json = json.dumps({'created': 1, 'data': [{'b64_json': base64.b64encode(raw_small).decode()}]}).encode()
        r2 = stream_opt.stream_extract_base64_to_file(io.BytesIO(oai_json), oai_out)
        assert r2.extracted is True and r2.field_name == 'b64_json' and oai_out.read_bytes() == raw_small

        err_out = Path(td) / 'err.bin'
        r3 = stream_opt.stream_extract_base64_to_file(io.BytesIO(b'{"status":"failed","error":{"message":"bad"}}'), err_out)
        assert r3.extracted is False and not err_out.exists() and r3.meta['status'] == 'failed'
    print(f'PASS stream_extract_base64_to_file: 12 MB MP4 byte-for-byte match in {dt_ms:.1f}ms, peak RAM={peak_mib:.2f} MiB (<2 MiB)')


# ---- Test 5: StreamingMultipartBody + imgapi.openai_once ----

def test_streaming_multipart_and_imgapi():
    with tempfile.TemporaryDirectory() as td:
        f1 = Path(td) / 'ref1.png'
        f2 = Path(td) / 'ref2.jpg'
        b1 = b'\x89PNG\r\n\x1a\n' + bytes(range(256)) * 1024
        b2 = b'\xff\xd8\xff\xe0' + bytes((i * 19) & 0xFF for i in range(150_000))
        f1.write_bytes(b1)
        f2.write_bytes(b2)
        boundary = 'fixedboundary123456'
        fields = {'model': 'gpt-image-2.6-sunburst', 'prompt': 'teahouse dawn', 'size': '1024x1024', 'n': 1}
        expected = (
            b''.join(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode() for k, v in fields.items())
            + f'--{boundary}\r\nContent-Disposition: form-data; name="image[]"; filename="ref1.png"\r\nContent-Type: image/png\r\n\r\n'.encode() + b1 + b'\r\n'
            + f'--{boundary}\r\nContent-Disposition: form-data; name="image[]"; filename="ref2.jpg"\r\nContent-Type: image/jpeg\r\n\r\n'.encode() + b2 + b'\r\n'
            + f'--{boundary}--\r\n'.encode()
        )
        with stream_opt.StreamingMultipartBody(fields, [('image[]', f1, 'image/png'), ('image[]', f2, 'image/jpeg')], boundary=boundary) as mp:
            assert len(mp) == mp.content_length == len(expected)
            got = bytearray()
            for sz in (137, 4096, 65536):
                got.extend(mp.read(sz))
            while (chunk := mp.read(8192)):
                got.extend(chunk)
            assert bytes(got) == expected, 'chunked multipart read mismatch'
            mp.reset()
            assert mp.read() == expected, 'reset replay mismatch'

        seen = []
        tiny_png = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=')
        K1, K2 = 'oai-dummy-primary-0001', 'oai-dummy-secondary-0002'

        class FakeOai(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_POST(self):
                n = int(self.headers['Content-Length'])
                raw = self.rfile.read(n)
                auth = self.headers.get('Authorization', '')
                seen.append((self.path, auth, self.headers.get('Content-Type', ''), raw))
                if auth.endswith(K1):
                    out = json.dumps({'error': {'code': 'insufficient_quota', 'message': 'bad ' + K1}}).encode()
                    self.send_response(429); self.send_header('Content-Length', str(len(out))); self.end_headers(); self.wfile.write(out)
                    return
                out = json.dumps({'data': [{'b64_json': base64.b64encode(tiny_png).decode()}]}).encode()
                self.send_response(200); self.send_header('Content-Type', 'application/json'); self.send_header('Content-Length', str(len(out))); self.end_headers(); self.wfile.write(out)

        srv = ThreadingHTTPServer(('127.0.0.1', 0), FakeOai)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        old_base, old_env_p = imgapi.OPENAI_BASE, imgapi.OPENAI_ENV
        old_held = dict(imgapi._held)
        old_keys = {k: os.environ.get(k) for k in ('H3_OPENAI_API_KEY', 'H3_OPENAI_API_KEY_2', 'H3_OPENAI_API_KEY_RESET_DAY', 'H3_OPENAI_API_KEY_2_RESET_DAY')}
        try:
            imgapi.OPENAI_BASE = f'http://127.0.0.1:{srv.server_port}/v1'
            imgapi.OPENAI_ENV = str(Path(td) / 'none.env')
            imgapi._held.clear()
            os.environ['H3_OPENAI_API_KEY'] = K1
            os.environ['H3_OPENAI_API_KEY_2'] = K2
            os.environ.pop('H3_OPENAI_API_KEY_RESET_DAY', None)
            os.environ.pop('H3_OPENAI_API_KEY_2_RESET_DAY', None)
            data, label, notes = imgapi.openai('teahouse dawn', '1:1', [f1, f2])
            assert data == tiny_png and label == 'secondary' and len(seen) == 2
            assert all(K1 not in note and K2 not in note for note in notes)
            assert all(x[0].endswith('/images/edits') and x[3].count(b'name="image[]"') == 2 and b1 in x[3] and b2 in x[3] for x in seen)
        finally:
            srv.shutdown(); srv.server_close()
            imgapi.OPENAI_BASE, imgapi.OPENAI_ENV = old_base, old_env_p
            imgapi._held.clear(); imgapi._held.update(old_held)
            for k, v in old_keys.items():
                if v is None: os.environ.pop(k, None)
                else: os.environ[k] = v
    print('PASS StreamingMultipartBody & imgapi.openai: exact Content-Length, RFC match, reset replay & scrubbed failover')


# ---- Test 6: videoapi Streaming Decode + Non-Hedged Billing Semantics ----

def test_videoapi_streaming_and_billing():
    with tempfile.TemporaryDirectory() as td:
        mp4 = _make_valid_mp4(2 * 1024 * 1024)
        mp4_sha = hashlib.sha256(mp4).hexdigest()
        mp4_b64 = base64.b64encode(mp4).decode('ascii')
        ref = Path(td) / 'frame.png'
        ref.write_bytes(b'\x89PNG\r\n\x1a\n' + b'A' * 1024)
        GK1, GK2 = 'gem-dummy-vid-0001', 'gem-dummy-vid-0002'
        state = {'mode': 'ok', 'reqs': []}

        class FakeVideo(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_POST(self):
                n = int(self.headers['Content-Length'])
                body = json.loads(self.rfile.read(n))
                k = self.headers.get('x-goog-api-key', '')
                state['reqs'].append((self.path, k, body))
                m = state['mode']
                if m == '429_then_ok' and k == GK1:
                    out = json.dumps({'error': {'message': 'quota hit ' + GK1}}).encode()
                    self.send_response(429); self.send_header('Content-Length', str(len(out))); self.end_headers(); self.wfile.write(out); return
                if m == '504':
                    out = json.dumps({'error': {'message': 'gateway timeout ' + GK1}}).encode()
                    self.send_response(504); self.send_header('Content-Length', str(len(out))); self.end_headers(); self.wfile.write(out); return
                out = json.dumps({
                    'status': 'completed', 'debug': {'data': 'none'}, 'input': body.get('input', []),
                    'steps': [{'type': 'model_output', 'content': [{'type': 'video', 'mime_type': 'video/mp4', 'data': mp4_b64}]}],
                }).encode()
                self.send_response(200); self.send_header('Content-Type', 'application/json'); self.send_header('Content-Length', str(len(out))); self.end_headers(); self.wfile.write(out)

        srv = ThreadingHTTPServer(('127.0.0.1', 0), FakeVideo)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        old = (imgapi.GEMINI_BASE, imgapi.GEMINI_ENV, imgapi.VERTEX_KEYS_DIR, imgapi.VERTEX_SA_FILE, imgapi._gemini_rr)
        old_held = dict(imgapi._held)
        old_env = {k: os.environ.get(k) for k in imgapi.GEMINI_KEY_NAMES}
        try:
            imgapi.GEMINI_BASE = f'http://127.0.0.1:{srv.server_port}/v1beta'
            imgapi.GEMINI_ENV = imgapi.VERTEX_KEYS_DIR = imgapi.VERTEX_SA_FILE = str(Path(td) / 'none')
            imgapi._held.clear(); imgapi._gemini_rr = 0
            for k in imgapi.GEMINI_KEY_NAMES: os.environ.pop(k, None)
            os.environ['GEMINI_API_KEY'] = GK1
            os.environ['GEMINI_API_KEY_2'] = GK2

            state['mode'] = '429_then_ok'; state['reqs'].clear()
            out_file = Path(td) / 'out1.mp4'
            info = videoapi.render('tea steam', 10, '16:9', '720p', ref, [], out_file)
            assert info['provider'] == 'gemini' and info['key_label'] == 'key2'
            assert len(state['reqs']) == 2 and stream_opt.file_sha256(out_file) == mp4_sha
            assert state['reqs'][0][2]['input'][0]['data'] == state['reqs'][1][2]['input'][0]['data']

            state['mode'] = '504'; state['reqs'].clear()
            imgapi._gemini_rr = 0
            out_file2 = Path(td) / 'out2.mp4'
            try:
                videoapi.render('tea steam', 10, '16:9', '720p', ref, [], out_file2)
                raise AssertionError('Expected imgapi.Failed on 504')
            except imgapi.Failed as exc:
                assert exc.code == 504 and GK1 not in str(exc) and len(state['reqs']) == 1 and not out_file2.exists()
        finally:
            srv.shutdown(); srv.server_close()
            imgapi.GEMINI_BASE, imgapi.GEMINI_ENV, imgapi.VERTEX_KEYS_DIR, imgapi.VERTEX_SA_FILE, imgapi._gemini_rr = old
            imgapi._held.clear(); imgapi._held.update(old_held)
            for k, v in old_env.items():
                if v is None: os.environ.pop(k, None)
                else: os.environ[k] = v
    print('PASS videoapi: streaming 2 MB MP4 decode-to-disk, on-disk box validation, single-attempt 504 billing safety & scrub')


# ---- Test 7: inspire_fast Adaptive 3-Primary + Staggered Hedge + Prefix Alignment ----

def test_inspire_fast_adaptive_hedging():
    with tempfile.TemporaryDirectory() as td:
        data_dir = Path(td) / 'data'
        data_dir.mkdir(parents=True)
        keys_dir = Path(td) / 'keys'
        keys_dir.mkdir(parents=True)
        rid = refs_mod.save_bytes(b'\x89PNG\r\n\x1a\n' + b'P' * 512, data_dir, lambda c, m: (_ for _ in ()).throw(RuntimeError(m)))['id']
        K1, K2, K3 = 'gem-dummy-insp-0001', 'gem-dummy-insp-0002', 'gem-dummy-insp-0003'
        lock = threading.Lock()
        cfg = {'stall_third': False, 'neon_reqs': [], 'flash_reqs': []}

        class FakeGemini(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_POST(self):
                n = int(self.headers['Content-Length'])
                raw = self.rfile.read(n)
                body = json.loads(raw)
                if ':streamGenerateContent' in self.path:
                    with lock:
                        seq = len(cfg['neon_reqs'])
                        cfg['neon_reqs'].append((self.headers.get('x-goog-api-key', ''), body, raw))
                    if cfg['stall_third'] and seq == 2:
                        time.sleep(1.2)
                    direction = {
                        'tag': f'切口{seq}', 'title': f'方向标题{seq}', 'slug': f'angle-{seq}',
                        'why_unexpected': f'反常规理由{seq}', 'visual_metaphor': f'核心画面{seq}',
                        'hook_line': f'开场金句{seq}', 'recommended_seconds': 15,
                    }
                    txt = json.dumps(direction, ensure_ascii=False)
                    ev1 = {'candidates': [{'content': {'parts': [{'text': f'思考{seq}', 'thought': True}]}}]}
                    ev2 = {'candidates': [{'content': {'parts': [{'text': txt[:len(txt) // 2]}]}}]}
                    ev3 = {'candidates': [{'content': {'parts': [{'text': txt[len(txt) // 2:]}]}, 'finishReason': 'STOP'}],
                           'usageMetadata': {'promptTokenCount': 200, 'cachedContentTokenCount': 150, 'candidatesTokenCount': 80}}
                    wire = b''.join(b'data: ' + json.dumps(e, ensure_ascii=False).encode() + b'\n\n' for e in (ev1, ev2, ev3))
                    self.send_response(200)
                    self.send_header('Content-Type', 'text/event-stream')
                    self.send_header('Content-Length', str(len(wire)))
                    self.end_headers()
                    try:
                        self.wfile.write(wire)
                        self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError):
                        pass
                    return
                with lock:
                    cfg['flash_reqs'].append((self.path, self.headers.get('x-goog-api-key', ''), body))
                schema_props = (body.get('generationConfig') or {}).get('responseSchema', {}).get('properties', {})
                if 'image_prompt' in schema_props:
                    ans = {'image_prompt': 'Macro ceramic tea cup in dawn light', 'video_prompt': 'Slow dolly-in as steam curls'}
                else:
                    ans = {'topic_title': '山间茶事', 'diagnosis': '避开常规口播', 'style_anchor': '9:16 竖屏胶片感'}
                out = json.dumps({'candidates': [{'content': {'parts': [{'text': json.dumps(ans, ensure_ascii=False)}]}}],
                                  'usageMetadata': {'promptTokenCount': 80, 'candidatesTokenCount': 40}}).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(out)))
                self.end_headers()
                self.wfile.write(out)

        class DummyHandler:
            def __init__(self):
                self.wfile = io.BytesIO()
                self.close_connection = False
            def send_response(self, code): pass
            def send_header(self, k, v): pass
            def end_headers(self): pass

        srv = ThreadingHTTPServer(('127.0.0.1', 0), FakeGemini)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        old = (imgapi.GEMINI_BASE, imgapi.GEMINI_ENV, inspire_fast._NEON_HEDGER, inspire_fast._FLASH_HEDGER)
        old_held = dict(imgapi._held)
        old_env = {k: os.environ.get(k) for k in imgapi.GEMINI_KEY_NAMES}
        try:
            imgapi.GEMINI_BASE = f'http://127.0.0.1:{srv.server_port}/v1beta'
            imgapi.GEMINI_ENV = str(Path(td) / 'none.env')
            imgapi._held.clear(); imgapi._gemini_cool.clear()
            for k in imgapi.GEMINI_KEY_NAMES: os.environ.pop(k, None)
            os.environ['GEMINI_API_KEY'] = K1
            os.environ['GEMINI_API_KEY_2'] = K2
            os.environ['GEMINI_API_KEY_3'] = K3

            def run_once(stall_third, neon_hedger, flash_hedger):
                cfg['stall_third'] = stall_third
                cfg['neon_reqs'].clear(); cfg['flash_reqs'].clear()
                inspire_fast._NEON_HEDGER = neon_hedger
                inspire_fast._FLASH_HEDGER = flash_hedger
                with inspire_fast._inflight_lock:
                    inspire_fast._inflight_prompts.clear()
                h = DummyHandler()
                inspire_fast.stream_inspire(
                    h, {'brief': '山间茶饮夏季新品短片', 'refs': [rid], 'aspect': 'portrait'},
                    keys_dir, data_dir, None, lambda c, m: (_ for _ in ()).throw(RuntimeError(m)),
                    lambda o: json.dumps(o, ensure_ascii=False), RuntimeError, lambda *a: None,
                    'v', '127.0.0.1', time.monotonic(),
                )
                return [json.loads(ln) for ln in h.wfile.getvalue().decode().splitlines() if ln.strip()]

            # Scenario A: Fast run -> 3 primary Neon (0 hedges!) + 1 Flash preview + 3 winner prefetches + byte-identical prefix
            nh_fast = stream_opt.TTFTAdaptiveHedger(cold_start_sec=0.3, min_delay_sec=0.1, initial_tokens=1.0)
            fh_fast = stream_opt.TTFTAdaptiveHedger(cold_start_sec=0.5, min_delay_sec=0.1, initial_tokens=1.0)
            evs_a = run_once(False, nh_fast, fh_fast)
            time.sleep(0.15)  # allow daemon winner-prefetch threads to settle for exact count check
            assert any(e['type'] == 'status' for e in evs_a) and evs_a[-1]['type'] == 'done'
            assert len(evs_a[-1]['data']['directions']) == 3
            assert len(cfg['neon_reqs']) == 3, f'fast run must launch 3 Neon primaries (0 hedges), got {len(cfg["neon_reqs"])}'
            assert len(cfg['flash_reqs']) <= 4 and fh_fast.snapshot()['hedges_granted'] == 0, (len(cfg['flash_reqs']), fh_fast.snapshot())
            assert nh_fast.snapshot()['hedges_granted'] == 0
            b0, b1, b2 = [r[1] for r in cfg['neon_reqs']]
            assert b0['systemInstruction'] == b1['systemInstruction'] == b2['systemInstruction']
            assert b0['contents'][0]['parts'][:2] == b1['contents'][0]['parts'][:2] == b2['contents'][0]['parts'][:2]
            assert 'inlineData' in b0['contents'][0]['parts'][0]

            # Scenario B: Branch #2 stalls past dynamic TTFT delay -> staggered backup #3 fires and wins
            nh_slow = stream_opt.TTFTAdaptiveHedger(cold_start_sec=0.15, min_delay_sec=0.05, initial_tokens=1.0)
            fh_slow = stream_opt.TTFTAdaptiveHedger(cold_start_sec=0.5, min_delay_sec=0.1, initial_tokens=1.0)
            t0 = time.monotonic()
            evs_b = run_once(True, nh_slow, fh_slow)
            el_b = time.monotonic() - t0
            assert evs_b[-1]['type'] == 'done' and len(evs_b[-1]['data']['directions']) == 3
            assert len(cfg['neon_reqs']) == 4, f'expected 3 primary + 1 staggered hedge, got {len(cfg["neon_reqs"])}'
            assert nh_slow.snapshot()['hedges_granted'] == 1 and el_b < 0.9, (nh_slow.snapshot(), el_b)

            # Scenario C: 429 circuit breaker suppresses hedging even when branch #2 stalls
            nh_cb = stream_opt.TTFTAdaptiveHedger(cold_start_sec=0.10, min_delay_sec=0.05, initial_tokens=2.0, cb_cooldown_sec=30.0)
            nh_cb.record_rate_limit(429)
            evs_c = run_once(True, nh_cb, fh_slow)
            assert evs_c[-1]['type'] == 'done' and len(evs_c[-1]['data']['directions']) == 3
            assert len(cfg['neon_reqs']) == 3 and nh_cb.snapshot()['hedges_granted'] == 0 and nh_cb.snapshot()['hedges_denied'] >= 1
        finally:
            srv.shutdown(); srv.server_close()
            imgapi.GEMINI_BASE, imgapi.GEMINI_ENV, inspire_fast._NEON_HEDGER, inspire_fast._FLASH_HEDGER = old
            imgapi._held.clear(); imgapi._held.update(old_held)
            for k, v in old_env.items():
                if v is None: os.environ.pop(k, None)
                else: os.environ[k] = v
    print('PASS inspire_fast: 3-primary 0-waste fast path, staggered TTFT hedge on stall, 429 CB suppression & prefix alignment')


# ---- Test 8 (Regression #3): Multi-candidate base64 extraction + strict_mode + meta_buf safety ----

def test_stream_extract_multi_candidates_and_strict():
    with tempfile.TemporaryDirectory() as td:
        src_mp4 = Path(td) / 'src_2mb.mp4'
        mp4_bytes = _make_valid_mp4(2 * 1024 * 1024)
        src_mp4.write_bytes(mp4_bytes)
        expected_sha, expected_size = hashlib.sha256(mp4_bytes).hexdigest(), len(mp4_bytes)
        del mp4_bytes
        png_4k = b'\x89PNG\r\n\x1a\n' + bytes((i * 17) & 0xFF for i in range(4088))
        prefix = (
            b'{"status":"completed","debug":{"data":"none","bad":{"data":"not-valid-b64!!!"}},'
            b'"input":[{"type":"image","mime_type":"image/png","data":"' + base64.b64encode(png_4k) + b'"}],'
            b'"steps":[{"type":"model_output","content":[{"type":"video","mime_type":"video/mp4","data":"'
        )
        suffix = b'"}]}],"usageMetadata":{"promptTokenCount":256}}'

        for prefer_mp4 in (True, False):
            out_mp4 = Path(td) / f'out_prefer_{int(prefer_mp4)}.mp4'
            reader = _StreamingJsonMp4Wrapper(src_mp4, prefix=prefix, suffix=suffix)
            tracemalloc.start()
            try:
                res = stream_opt.stream_extract_base64_to_file(
                    reader, out_mp4, field_names=('data', 'bytesBase64Encoded'), prefer_mp4=prefer_mp4,
                )
                _, peak_bytes = tracemalloc.get_traced_memory()
            finally:
                tracemalloc.stop()
            peak_mib = peak_bytes / (1024 * 1024)
            assert res.extracted is True and res.field_name == 'data', (prefer_mp4, res.extracted, res.field_name)
            assert res.bytes_written == expected_size and out_mp4.stat().st_size == expected_size
            assert stream_opt.file_sha256(out_mp4) == expected_sha
            assert res.meta is not None and videoapi._has_completed_video_part(res.meta) is True
            assert res.meta['usageMetadata']['promptTokenCount'] == 256
            assert res.meta['debug']['data'] == '' and res.meta['input'][0]['data'] == ''
            assert peak_mib < 2.0, f'peak RAM {peak_mib:.2f} MiB exceeded 2 MiB'
            with out_mp4.open('rb') as vf:
                assert media.video_file(vf, expected_size) is True

        bad_out = Path(td) / 'bad.bin'
        r_bad = stream_opt.stream_extract_base64_to_file(io.BytesIO(b'{"status":"ok","data":"not-base64!"}'), bad_out)
        assert r_bad.extracted is False and not bad_out.exists() and r_bad.meta == {'status': 'ok', 'data': ''}
        r_pad = stream_opt.stream_extract_base64_to_file(io.BytesIO(b'{"data":"YW==YWJj"}'), bad_out, chunk_size=4)
        assert r_pad.extracted is False and not bad_out.exists()

        # prefer_mp4=True beats a LARGER 600 KB echoed PNG even when mime_type appears AFTER data.
        big_png = b'\x89PNG\r\n\x1a\n' + b'Z' * (600 * 1024)
        small_mp4 = _make_valid_mp4(128 * 1024)
        payload = json.dumps({
            'status': 'completed',
            'input': [{'data': base64.b64encode(big_png).decode('ascii'), 'mime_type': 'image/png'}],
            'steps': [{'type': 'model_output', 'content': [
                {'data': base64.b64encode(small_mp4).decode('ascii'), 'type': 'video', 'mime_type': 'video/mp4'},
            ]}],
        }).encode()
        out_small = Path(td) / 'small_wins.mp4'
        r_small = stream_opt.stream_extract_base64_to_file(io.BytesIO(payload), out_small, prefer_mp4=True)
        assert r_small.extracted is True and out_small.read_bytes() == small_mp4
        assert r_small.meta is not None and videoapi._has_completed_video_part(r_small.meta) is True
    print(f'PASS Regression #3: skipped none/invalid/4KB-PNG, extracted exact 2 MB MP4 (peak={peak_mib:.2f} MiB) & preserved res.meta')


# ---- Test 9 (Regression #13): IncrementalCardJsonParser.reset() + director.plan / inspire mid-stream fallback ----

def test_parser_reset_and_director_fallback():
    clk = _FakeClock(50.0)
    p = stream_opt.IncrementalCardJsonParser(min_delta_bytes=16, small_limit=1024, min_interval_sec=60.0, clock=clk)
    p.feed('{"topic_title":"StaleKey1","directions":[{"tag":"old","title":"half')
    assert isinstance(p.snapshot(), dict) and p.snapshot().get('topic_title') == 'StaleKey1'
    p.reset()
    assert len(p) == 0 and p.raw_text() == '' and p.snapshot() is None and p.snapshot(force=True) is None

    clean_obj = {
        'topic_title': 'CleanKey2', 'diagnosis': 'Fresh fallback output',
        'directions': [{'tag': '新切口', 'title': '干净方向', 'recommended_seconds': 10}],
    }
    raw_obj = json.dumps(clean_obj, ensure_ascii=False).encode('utf-8')
    seen_mid = False
    for i in range(0, len(raw_obj), 9):
        p.feed(raw_obj[i:i + 9])
        s = p.snapshot()
        if isinstance(s, dict) and s.get('topic_title') == 'CleanKey2': seen_mid = True
    assert seen_mid and p.snapshot(force=True) == clean_obj

    p.reset()
    clean_arr = ['story', 'hd|tea-pour', '10|第一镜|||Shot one|||steam|||N/A']
    raw_arr = json.dumps(clean_arr, ensure_ascii=False).encode('utf-8')
    for i in range(0, len(raw_arr), 7):
        p.feed(raw_arr[i:i + 7]); p.snapshot()
    assert p.snapshot(force=True) == clean_arr

    K1, K2 = 'gem-dummy-fb-0001', 'gem-dummy-fb-0002'
    plan_ok = json.dumps(['story', 'hd|clean-tea', '10|新密钥清晰分镜|||Macro steam rises over warm ceramic cup|||soft kettle hiss|||N/A'], ensure_ascii=False)
    insp_ok = json.dumps({
        'topic_title': 'FreshKey2Topic', 'diagnosis': 'Fresh diagnosis', 'style_anchor': '9:16 胶片自然光',
        'directions': [
            {'tag': '反差', 'title': '干净方向一', 'slug': 'clean-one', 'why_unexpected': '原因一', 'visual_metaphor': '画面一', 'hook_line': '金句一', 'recommended_seconds': 10},
            {'tag': '微距', 'title': '干净方向二', 'slug': 'clean-two', 'why_unexpected': '原因二', 'visual_metaphor': '画面二', 'hook_line': '金句二', 'recommended_seconds': 15},
        ],
    }, ensure_ascii=False)
    req_log = []

    class FakeFallbackGemini(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            key = self.headers.get('x-goog-api-key', '')
            is_plan = (body.get('generationConfig') or {}).get('responseSchema', {}).get('type') == 'ARRAY'
            req_log.append((key, is_plan))
            if key == K1:
                broken = '["story","hd|stale-key1","10|旧密钥半截' if is_plan else '{"topic_title":"StaleKey1","directions":[{"tag":"旧","title":"半截'
                evs = [{'candidates': [{'content': {'parts': [{'text': broken}]}}]}, {'error': {'code': 503, 'message': 'mid-stream drop'}}]
            else:
                txt = plan_ok if is_plan else insp_ok
                mid = len(txt) // 2
                evs = [
                    {'candidates': [{'content': {'parts': [{'text': txt[:mid]}]}}]},
                    {'candidates': [{'content': {'parts': [{'text': txt[mid:]}]}, 'finishReason': 'STOP'}],
                     'usageMetadata': {'promptTokenCount': 64, 'candidatesTokenCount': 48}},
                ]
            wire = b''.join(b'data: ' + json.dumps(e, ensure_ascii=False).encode() + b'\n\n' for e in evs)
            self.send_response(200); self.send_header('Content-Type', 'text/event-stream'); self.send_header('Content-Length', str(len(wire))); self.end_headers()
            self.wfile.write(wire); self.wfile.flush()

    srv = ThreadingHTTPServer(('127.0.0.1', 0), FakeFallbackGemini)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    old = (imgapi.GEMINI_BASE, imgapi.GEMINI_ENV)
    old_held, old_cool = dict(imgapi._held), dict(imgapi._gemini_cool)
    old_env = {k: os.environ.get(k) for k in imgapi.GEMINI_KEY_NAMES}
    try:
        with tempfile.TemporaryDirectory() as td:
            keys_dir = Path(td) / 'keys'; keys_dir.mkdir()
            imgapi.GEMINI_BASE = f'http://127.0.0.1:{srv.server_port}/v1beta'
            imgapi.GEMINI_ENV = str(Path(td) / 'none.env')
            for k in imgapi.GEMINI_KEY_NAMES: os.environ.pop(k, None)
            os.environ['GEMINI_API_KEY'], os.environ['GEMINI_API_KEY_2'] = K1, K2

            imgapi._held.clear(); imgapi._gemini_cool.clear()
            plan_partials = []
            plan_res = director.plan(
                {'prompt': '清晨山间煮茶特写', 'seconds': 10, 'aspect': 'landscape'}, keys_dir,
                lambda c, m: (_ for _ in ()).throw(RuntimeError(f'{c}:{m}')),
                emit=lambda shots: plan_partials.append(list(shots)),
            )
            assert plan_res['slug'] == 'clean-tea' and len(plan_res['shots']) == 1
            assert plan_partials and plan_partials[-1] == ['新密钥清晰分镜'], plan_partials
            assert all('旧密钥半截[' not in s for shots in plan_partials for s in shots)

            imgapi._held.clear(); imgapi._gemini_cool.clear()
            insp_events = []
            insp_res = director.inspire(
                {'brief': '山间茶饮夏季新品'}, keys_dir,
                lambda c, m: (_ for _ in ()).throw(RuntimeError(f'{c}:{m}')),
                emit=lambda ev: insp_events.append(ev),
            )
            assert insp_res['topic_title'] == 'FreshKey2Topic' and len(insp_res['directions']) == 2
            partials = [e['data'] for e in insp_events if e.get('type') == 'partial']
            assert partials and partials[-1]['topic_title'] == 'FreshKey2Topic'
            assert partials[-1]['directions'][0]['title'] == '干净方向一' and len(req_log) == 4
    finally:
        srv.shutdown(); srv.server_close()
        imgapi.GEMINI_BASE, imgapi.GEMINI_ENV = old
        imgapi._held.clear(); imgapi._held.update(old_held)
        imgapi._gemini_cool.clear(); imgapi._gemini_cool.update(old_cool)
        for k, v in old_env.items():
            if v is None: os.environ.pop(k, None)
            else: os.environ[k] = v
    print('PASS Regression #13: parser.reset() & director.plan/inspire mid-stream key-rotation fallback clean')


# ---- Test 10 (Regression #14): inspire_fast drops 100% of concurrent late events after done ----

def test_inspire_fast_drops_late_events_after_done():
    class _StrictClosingWFile:
        def __init__(self, done_ev):
            self._buf, self._lock, self._closed, self.late_writes, self._done_ev = bytearray(), threading.Lock(), False, 0, done_ev

        def write(self, b):
            with self._lock:
                if self._closed:
                    self.late_writes += 1
                    raise ValueError('I/O operation on closed file')
                self._buf.extend(b)
                if b'"type": "done"' in b or b'"type":"done"' in b or b'"type": "error"' in b or b'"type":"error"' in b:
                    self._closed = True; self._done_ev.set()
            return len(b)

        def flush(self):
            with self._lock:
                if self._closed and not self._done_ev.is_set(): raise ValueError('flush on closed file')

        def lines(self):
            with self._lock:
                return [json.loads(ln) for ln in self._buf.decode().splitlines() if ln.strip()]

    class _StrictHandler:
        def __init__(self, done_ev):
            self.wfile, self.close_connection = _StrictClosingWFile(done_ev), False
        def send_response(self, code): pass
        def send_header(self, k, v): pass
        def end_headers(self): pass

    # Part A: Classic path with concurrent background threads emitting after 'done' closes wfile.
    done_ev_a, late_threads, late_errors = threading.Event(), [], []
    h_a = _StrictHandler(done_ev_a)
    old_insp, old_sticky = director.inspire, imgapi.sticky_gemini_keys
    try:
        imgapi.sticky_gemini_keys = lambda: [('primary', 'gem-dummy-single-0001')]

        def _fake_inspire(d, keys, fail, data=None, emit=None):
            emit({'type': 'status', 'stage': 'thinking', 'message': 'working'})
            def _late(kind, idx):
                try:
                    done_ev_a.wait(timeout=2.0)
                    emit({'type': kind, 'delta': f'late-{idx}', 'data': {'topic_title': f'late-{idx}'}, 'message': f'late-{idx}'})
                except Exception as exc:
                    late_errors.append(exc)
            for idx, kind in enumerate(('thought', 'partial', 'status', 'fast_preview', 'done', 'error')):
                t = threading.Thread(target=_late, args=(kind, idx), daemon=True)
                t.start(); late_threads.append(t)
            return {'topic_title': 'DoneTitle', 'diagnosis': 'ok', 'style_anchor': '16:9', 'directions': []}

        director.inspire = _fake_inspire
        with tempfile.TemporaryDirectory() as td:
            inspire_fast.stream_inspire(
                h_a, {'brief': '测试晚到事件拦截', 'parent_angle': {'title': 'p'}}, Path(td), Path(td), None,
                lambda c, m: (_ for _ in ()).throw(RuntimeError(m)), lambda o: json.dumps(o, ensure_ascii=False),
                RuntimeError, lambda *a: None, 'v', '127.0.0.1', time.monotonic(),
            )
        for t in late_threads: t.join(timeout=2.0)
        evs_a = h_a.wfile.lines()
        assert done_ev_a.is_set() and evs_a[-1]['type'] == 'done' and sum(1 for e in evs_a if e['type'] == 'done') == 1
        assert h_a.wfile.late_writes == 0 and not late_errors, (h_a.wfile.late_writes, late_errors)
    finally:
        director.inspire, imgapi.sticky_gemini_keys = old_insp, old_sticky

    # Part B: Multi-key race path where winner #2 prefetch & fast_preview complete AFTER 'done' closes wfile.
    done_ev_b, late_done = threading.Event(), threading.Event()
    h_b = _StrictHandler(done_ev_b)
    prefetch_calls, prefetch_lock = [0], threading.Lock()
    saved = (inspire_fast._stream_single_direction, inspire_fast._prefetch_card_prompts, inspire_fast.fast_preview, imgapi.sticky_gemini_keys)
    try:
        imgapi.sticky_gemini_keys = lambda: [('k1', 'gem-1'), ('k2', 'gem-2'), ('k3', 'gem-3')]

        def _slow_fast_preview(*a, **k):
            done_ev_b.wait(timeout=2.0)
            return {'topic_title': 'LateFast', 'diagnosis': 'late', 'style_anchor': '9:16'}, None

        def _delayed_prefetch(*a, **k):
            with prefetch_lock:
                prefetch_calls[0] += 1; c = prefetch_calls[0]
            if c == 2:
                done_ev_b.wait(timeout=2.0); late_done.set()
            fut = inspire_fast.Future(); fut.set_result(None); return fut

        def _fast_stream_dir(slot_idx, arch_zh, arch_en, arch_desc, lang, shared_prefix, media_bundle, key_order,
                             cancel_ev, register_resp, on_thought, on_partial, on_first_content=None):
            if on_first_content: on_first_content(slot_idx)
            on_thought(slot_idx, arch_zh, f'思考{slot_idx}')
            item = {
                'tag': f'切口{slot_idx}', 'title': f'方向{slot_idx}', 'slug': f'dir-{slot_idx}',
                'why_unexpected': 'r', 'visual_metaphor': 'v', 'hook_line': 'h',
                'recommended_seconds': 15, 'image_prompt': '', 'video_prompt': '',
            }
            on_partial(slot_idx, item, True, None)
            return item, None

        inspire_fast.fast_preview, inspire_fast._prefetch_card_prompts, inspire_fast._stream_single_direction = _slow_fast_preview, _delayed_prefetch, _fast_stream_dir
        with tempfile.TemporaryDirectory() as td:
            inspire_fast.stream_inspire(
                h_b, {'brief': '测试并发晚到事件'}, Path(td), Path(td), None,
                lambda c, m: (_ for _ in ()).throw(RuntimeError(m)), lambda o: json.dumps(o, ensure_ascii=False),
                RuntimeError, lambda *a: None, 'v', '127.0.0.1', time.monotonic(),
            )
        late_done.wait(timeout=2.0); time.sleep(0.05)
        evs_b = h_b.wfile.lines()
        assert done_ev_b.is_set() and evs_b[-1]['type'] == 'done' and len(evs_b[-1]['data']['directions']) == 3
        assert h_b.wfile.late_writes == 0, h_b.wfile.late_writes
    finally:
        inspire_fast._stream_single_direction, inspire_fast._prefetch_card_prompts, inspire_fast.fast_preview, imgapi.sticky_gemini_keys = saved
    print('PASS Regression #14: 100% of concurrent late events after done dropped (zero post-done writes/crashes)')


# ---- Test 11 (Clean80 Compat): SINGLE_THINKING, Visual Bible prefix & staggered inspire_hedge metering ----

def test_clean80_compat_and_hedge_metering():
    import contextlib, sqlite3, usage_ledger
    sys_p, sh_b, gcfg_b = inspire_fast._build_shared_neon_prefix(
        {'brief': '茶器新品', 'aspect': 'portrait', '_bible_summary': '青瓷硬锁', '_lineage_text': '第一代演化'}, 'zh',
    )
    assert json.loads(gcfg_b)['thinkingConfig']['thinkingLevel'] == inspire_fast.SINGLE_THINKING
    assert '视觉圣经硬锁' in sh_b.decode('utf-8') and '创意演进谱系' in sh_b.decode('utf-8') and '炸弹' in sys_p

    with tempfile.TemporaryDirectory() as td:
        db_path = Path(td) / 'ledger.sqlite'
        @contextlib.contextmanager
        def _db():
            con = sqlite3.connect(db_path); con.row_factory = sqlite3.Row
            try: yield con; con.commit()
            finally: con.close()
        with _db() as c:
            c.execute("CREATE TABLE jobs(id TEXT PRIMARY KEY, visitor TEXT, client_ip TEXT)")
            c.execute("CREATE TABLE topics(id TEXT PRIMARY KEY, visitor TEXT)")
            usage_ledger.setup(c)
        n_idx, n_lock = [0], threading.Lock()
        class _FakeResp:
            def __init__(self, lines, delay=0.0): self._lines, self._delay, self._closed = list(lines), delay, False
            def __enter__(self): return self
            def __exit__(self, *a): self.close()
            def close(self): self._closed = True
            def read(self): return b''.join(self._lines)
            def __iter__(self):
                for l in self._lines:
                    if self._closed: return
                    if self._delay: time.sleep(self._delay)
                    if self._closed: return
                    yield l
        def _open(req, timeout=30):
            if 'gemini-3.8-flash' in req.full_url:
                ev = {'candidates': [{'finishReason': 'STOP', 'content': {'parts': [{'text': json.dumps(
                    {'topic_title': '计费测试', 'diagnosis': '诊断', 'style_anchor': '9:16', 'image_prompt': '图', 'video_prompt': '片'}, ensure_ascii=False)}]}}],
                    'usageMetadata': {'promptTokenCount': 90, 'candidatesTokenCount': 40}}
                return _FakeResp([json.dumps(ev).encode()])
            with n_lock: idx = n_idx[0]; n_idx[0] += 1
            if idx == 2:
                ev_t = {'candidates': [{'content': {'parts': [{'text': '思考中', 'thought': True}]}}],
                        'usageMetadata': {'promptTokenCount': 700, 'thoughtsTokenCount': 1200}}
                return _FakeResp([b'data: ' + json.dumps(ev_t, ensure_ascii=False).encode() + b'\n\n'] * 10, delay=0.08)
            raw = json.dumps({'tag': f'角{idx}', 'title': f'胜{idx}', 'slug': f'win-{idx}', 'why_unexpected': '反差',
                              'visual_metaphor': f'画面{idx}', 'hook_line': '金句', 'recommended_seconds': 15}, ensure_ascii=False)
            ev = {'candidates': [{'finishReason': 'STOP', 'content': {'parts': [{'text': raw}]}}],
                  'usageMetadata': {'promptTokenCount': 700, 'candidatesTokenCount': 250, 'thoughtsTokenCount': 1000}}
            return _FakeResp([b'data: ' + json.dumps(ev, ensure_ascii=False).encode() + b'\n\n'], delay=0.05)
        class _H:
            def __init__(self): self.wfile, self.close_connection = io.BytesIO(), False
            def send_response(self, c): pass
            def send_header(self, k, v): pass
            def end_headers(self): pass
        old = (imgapi.sticky_gemini_keys, inspire_fast._NEON_HEDGER, inspire_fast.urllib.request.urlopen)
        try:
            imgapi.sticky_gemini_keys = lambda: [('primary', 'k1'), ('key2', 'k2'), ('key3', 'k3'), ('key4', 'k4')]
            inspire_fast._NEON_HEDGER = stream_opt.TTFTAdaptiveHedger(cold_start_sec=0.04, min_delay_sec=0.02, initial_tokens=1.0)
            inspire_fast.urllib.request.urlopen = _open
            inspire_fast.stream_inspire(
                _H(), {'brief': '自适应护航计费核验', 'aspect': 'portrait', 'lang': 'zh'},
                Path(td), Path(td), _db, lambda c, m: (_ for _ in ()).throw(RuntimeError(m)),
                lambda o: json.dumps(o, ensure_ascii=False), RuntimeError, lambda *a: None, None, '198.51.100.88', time.monotonic(),
            )
            time.sleep(0.25)
            with _db() as c:
                h_rows = c.execute("SELECT input_tokens, output_tokens, cost_usd FROM usage_events WHERE client_ip='198.51.100.88' AND action='inspire_hedge'").fetchall()
                w_rows = c.execute("SELECT cost_usd FROM usage_events WHERE client_ip='198.51.100.88' AND action='inspire'").fetchall()
                s_rec = next(x for x in usage_ledger.summary(c, days=7)['by_actor'] if x['actor'] == '198.51.100.88')
            assert len(w_rows) == 3 and len(h_rows) == 1, (len(w_rows), len(h_rows))
            assert h_rows[0]['input_tokens'] == 700 and h_rows[0]['output_tokens'] == 1200 and h_rows[0]['cost_usd'] > 0, dict(h_rows[0])
            assert s_rec['inspires'] == 3 and s_rec['cost_usd'] > sum(r['cost_usd'] for r in w_rows) + 0.015, s_rec
        finally:
            imgapi.sticky_gemini_keys, inspire_fast._NEON_HEDGER, inspire_fast.urllib.request.urlopen = old
    print('PASS Clean80 Compat: SINGLE_THINKING, Visual Bible prefix & staggered inspire_hedge metering verified')


if __name__ == '__main__':
    test_ttft_adaptive_hedger()
    test_gemini_file_cache()
    test_incremental_card_json_parser()
    test_stream_extract_base64_12mb()
    test_streaming_multipart_and_imgapi()
    test_videoapi_streaming_and_billing()
    test_inspire_fast_adaptive_hedging()
    test_stream_extract_multi_candidates_and_strict()
    test_parser_reset_and_director_fallback()
    test_inspire_fast_drops_late_events_after_done()
    test_clean80_compat_and_hedge_metering()
    print('ALL P5 PERF CHECKS PASSED')
