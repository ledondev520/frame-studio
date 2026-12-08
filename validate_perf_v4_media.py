"""Perf v4 regression and micro-benchmark suite for media, GCS, thumbs, packager, refine, colab-worker, autowake, and h3_bf16."""
import ast
import hashlib
import http.client
import io
import json
import os
import runpy
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import types
import zipfile
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import gcs_store
import h3_bf16
import h3_bf16_io
import media
import media_gcs
import media_stitch
import media_thumbs
import packager
import refine
import refine_gpu_remote
import refine_gpu_runtime
import refine_gpu_service
import server
import db_runtime

ROOT = Path(__file__).resolve().parent

try:
    from PIL import Image as _PILImage
except ImportError:
    _PILImage = None


def _make_png(dst, w=120, h=90, rgb=(20, 140, 220)):
    if _PILImage is not None:
        _PILImage.new('RGB', (w, h), rgb).save(dst, 'PNG')
        return
    hx = '0x%02x%02x%02x' % rgb
    subprocess.run([
        'ffmpeg', '-nostdin', '-v', 'error', '-y',
        '-f', 'lavfi', '-i', f'color=c={hx}:s={w}x{h}:d=0.1',
        '-frames:v', '1', str(dst),
    ], check=True)


def _make_clip(dst, duration=2.0, w=160, h=90, color='blue', freq=440, fps=24):
    subprocess.run([
        'ffmpeg', '-nostdin', '-v', 'error', '-y',
        '-f', 'lavfi', '-i', f'color=c={color}:s={w}x{h}:r={fps}:d={duration}',
        '-f', 'lavfi', '-i', f'sine=frequency={freq}:sample_rate=48000:duration={duration}',
        '-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p',
        '-c:a', 'aac', '-b:a', '128k', '-shortest', str(dst),
    ], check=True)


def _ffprobe_dur(path):
    out = subprocess.check_output([
        'ffprobe', '-v', 'error', '-show_entries', 'format=duration',
        '-of', 'default=noprint_wrappers=1:nokey=1', str(path),
    ], text=True).strip()
    return float(out)


def test_media_stitch_v4():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        c1, c2 = root / 'c1.mp4', root / 'c2.mp4'
        _make_clip(c1, duration=1.5, color='navy', freq=440)
        _make_clip(c2, duration=1.5, color='maroon', freq=550)

        # 1. Parallel probe_sigs_parallel runs concurrently and preserves order
        active = [0, 0]
        lock = threading.Lock()
        orig_sig = media_stitch._stream_sig

        def slow_sig(m_mod, p):
            with lock:
                active[0] += 1
                active[1] = max(active[1], active[0])
            try:
                time.sleep(0.04)
                return orig_sig(m_mod, p)
            finally:
                with lock:
                    active[0] -= 1

        clips6 = [c1, c2, c1, c2, c1, c2]
        t0 = time.perf_counter()
        with patch.object(media_stitch, '_stream_sig', side_effect=slow_sig):
            sigs = media_stitch.probe_sigs_parallel(media, clips6)
        par_dt = time.perf_counter() - t0
        assert len(sigs) == 6 and active[1] >= 4 and par_dt < 0.18, (active, par_dt)

        # 2. stitch() fallback reuses probed sigs without redundant ffprobe calls
        c3 = root / 'c3.mp4'
        _make_clip(c3, duration=1.5, w=128, h=72, color='green', freq=660)
        ffprobe_calls = []
        orig_run = media.subprocess.run

        def spy_run(cmd, *a, **kw):
            if cmd and Path(str(cmd[0])).name == 'ffprobe':
                ffprobe_calls.append(cmd)
            return orig_run(cmd, *a, **kw)

        out_fb = root / 'fb.mp4'
        with patch.object(media.subprocess, 'run', side_effect=spy_run):
            media.stitch([c1, c3], out_fb, [False, False])
        assert out_fb.is_file() and len(ffprobe_calls) == 2, len(ffprobe_calls)

        # 3. FFMPEG_SLOTS enforced on stitch / stitch_lossless + hard-cut -c:v copy / pure -c copy
        slot_hits = []
        orig_slots = media.FFMPEG_SLOTS

        class _SlotSpy:
            def __enter__(self):
                slot_hits.append('enter')
                return orig_slots.__enter__()

            def __exit__(self, *a):
                return orig_slots.__exit__(*a)

        cmds = []

        def spy_ffmpeg(cmd, *a, **kw):
            if cmd and Path(str(cmd[0])).name == 'ffmpeg':
                cmds.append(list(cmd))
            return orig_run(cmd, *a, **kw)

        out_hc = root / 'hc.mp4'
        out_ll = root / 'll.mp4'
        out_1 = root / 'single.mp4'
        with patch.object(media, 'FFMPEG_SLOTS', _SlotSpy()), patch.object(media.subprocess, 'run', side_effect=spy_ffmpeg):
            media.stitch([c1, c2], out_hc, [False, False])
            media.stitch_lossless([c1, c2], out_ll)
            media.stitch([c1], out_1, [False])
        assert len(slot_hits) >= 3, slot_hits
        assert any('-c:v' in c and c[c.index('-c:v') + 1] == 'copy' for c in cmds), cmds
        assert any('-c' in c and c[c.index('-c') + 1] == 'copy' for c in cmds), cmds
        assert any('-c:a' in c and c[c.index('-c:a') + 1] == 'copy' for c in cmds), cmds

        # 4. extract_last_frame uses Pillow fast-path for thumb (single ffmpeg call), or 2-call ffmpeg fallback when PIL is absent
        cmds.clear()
        with patch.object(media.subprocess, 'run', side_effect=spy_ffmpeg):
            png_bytes, thumb_b64 = media.extract_last_frame(c1)
        assert png_bytes.startswith(b'\x89PNG') and thumb_b64.startswith('data:image/jpeg;base64,')
        if _PILImage is not None:
            assert len(cmds) == 1, f'Expected 1 ffmpeg call (Pillow thumb), got {len(cmds)}'
            thumb_mode = 'Pillow thumb'
        else:
            assert len(cmds) == 2, f'Expected 2 ffmpeg calls (ffmpeg fallback thumb), got {len(cmds)}'
            thumb_mode = 'ffmpeg fallback thumb (PIL unavailable)'

        # 5. join_report reads seam frames concurrently
        jr_threads = set()
        orig_frames = media_stitch._frames

        def spy_frames(m_mod, p, start, n, size=(64, 36)):
            jr_threads.add(threading.get_ident())
            time.sleep(0.02)
            return orig_frames(m_mod, p, start, n, size=size)

        with patch.object(media_stitch, '_frames', side_effect=spy_frames):
            rep = media.join_report(out_hc, [0.5, 1.0, 1.5, 2.0])
        assert len(rep) == 4 and len(jr_threads) >= 2, (len(rep), len(jr_threads))
    print(f'PASS media_stitch v4: parallel ffprobe (concurrency={active[1]}, {par_dt*1000:.0f}ms), 0 repeat probes, FFMPEG_SLOTS, {thumb_mode}, parallel join_report')


def test_gcs_and_media_gcs_v4():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = priv.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        keys = root / 'keys'
        keys.mkdir()
        (keys / 'gcs-bucket').write_text('unit-test-bucket')
        (keys / 'gcs-sa.json').write_text(json.dumps({'client_email': 'sa@test.iam.gserviceaccount.com', 'private_key': pem}))
        gcs_store._CFG_CACHE.clear()
        gcs_store._SIGN_CACHE.clear()
        gcs_store._KEY_CACHE.update(path=None, mtime=None, email=None, key=None)

        # 1. enabled() TTL cache + directory mtime invalidation
        assert gcs_store.enabled(keys) is True
        for _ in range(200):
            assert gcs_store.enabled(keys) is True
        (keys / 'gcs-bucket').unlink()
        assert gcs_store.enabled(keys) is False
        (keys / 'gcs-bucket').write_text('unit-test-bucket')
        assert gcs_store.enabled(keys) is True

        # 2. 15-min bucket LRU signature cache speedup + single RSA sign
        cold_t0 = time.perf_counter()
        u1 = gcs_store.sign_url('media/demo.mp4', expires=3600, keys=keys)
        cold_ms = (time.perf_counter() - cold_t0) * 1000
        # Measure 500 cached calls
        hit_t0 = time.perf_counter()
        for _ in range(500):
            u2 = gcs_store.sign_url('media/demo.mp4', expires=3600, keys=keys)
        hit_ms = (time.perf_counter() - hit_t0) * 1000 / 500.0
        assert u1 == u2 and 'X-Goog-Signature=' in u1
        # Exact now= still bypasses bucket for deterministic callers
        from datetime import datetime, timezone
        u_exact = gcs_store.sign_url('media/demo.mp4', expires=3600, keys=keys, now=datetime(2023, 11, 14, 22, 15, 23, tzinfo=timezone.utc))
        assert '20231114T221523Z' in u_exact
        sign_speedup = cold_ms / max(hit_ms, 1e-6)
        assert sign_speedup >= 15.0, (cold_ms, hit_ms, sign_speedup)

        # 3. Thread-safe HTTPSConnection Keep-Alive pool reuse
        gcs_store.close_pools()
        class _DummySock:
            def settimeout(self, t): self.t = t
        class _DummyConn:
            def __init__(self):
                self.sock = _DummySock()
                self.timeout = 10
                self.closed = False
            def close(self): self.closed = True
        c_a = _DummyConn()
        gcs_store._release_conn('unit-test.invalid', c_a, True)
        c_b, reused = gcs_store._acquire_conn('unit-test.invalid', 15)
        assert c_b is c_a and reused is True and c_a.sock.t == 15
        gcs_store.close_pools()

        # 4. download_to_hashed computes SHA-256 in a single pass
        payload = b'single-pass-gcs-stream-' * 2000
        expected_sha = hashlib.sha256(payload).hexdigest()

        class _FakeResp:
            status = 200
            will_close = False
            def __init__(self, data):
                self._buf = io.BytesIO(data)
            def read(self, n=-1):
                return self._buf.read(n)

        class _FakeDlConn:
            sock = _DummySock()
            def request(self, m, p, headers=None): pass
            def getresponse(self): return _FakeResp(payload)
            def close(self): pass

        dst_dl = root / 'dl.bin'
        with patch.object(gcs_store, '_acquire_conn', return_value=(_FakeDlConn(), False)), \
             patch.object(gcs_store, '_release_conn'):
            total_sz, got_sha = gcs_store.download_to_hashed('media/dl.bin', dst_dl, keys=keys)
        assert total_sz == len(payload) and got_sha == expected_sha and dst_dl.read_bytes() == payload

        # 5. DATA/.locks/ keeps previews dir mtime untouched + preserves previews/.wake
        data = root / 'data'
        data.mkdir()
        media.initialize(data)
        assert (data / '.locks').is_dir()
        media.signal_preview_wake(data)
        assert (data / 'previews' / '.wake').is_file()
        assert (data / '.locks' / 'preview.wake').is_file()
        pre_mtime = (data / 'previews').stat().st_mtime_ns
        time.sleep(0.02)
        media.signal_preview_wake(data)
        post_mtime = (data / 'previews').stat().st_mtime_ns
        assert pre_mtime == post_mtime, (pre_mtime, post_mtime)

        # 6. run_gcs_sync_once uploads 4 files concurrently
        db = server.db
        server.DATA = data
        server.KEYS = keys
        server.setup()
        jid = '1' * 32
        mp4 = media.path(data, jid, False)
        mp4.parent.mkdir(parents=True, exist_ok=True)
        mp4.write_bytes(b'ftypmp4demo' * 200)
        sha = hashlib.sha256(mp4.read_bytes()).hexdigest()
        with db() as c:
            c.execute(
                "INSERT INTO jobs(id,shots,seconds,state,route,prompt,media_sha,result,updated) VALUES(?,'[]',5,'done','continuous','t',?,?,100)",
                (jid, sha, 'local:' + jid),
            )
            r_sync = c.execute('SELECT * FROM jobs WHERE id=?', (jid,)).fetchone()
        for fp in (
            media.preview_path(data, r_sync),
            media.strip_path(data, r_sync),
            media.thumb_path(data, r_sync, 'sm', 'jpg'),
            media.thumb_path(data, r_sync, 'sm', 'webp'),
            media.thumb_path(data, r_sync, 'lg', 'jpg'),
        ):
            fp.write_bytes(b'x' * 512)
        up_conc = [0, 0]
        up_lock = threading.Lock()

        def fake_up(local_path, object_name, content_type='application/octet-stream', bucket=None, keys=None):
            with up_lock:
                up_conc[0] += 1
                up_conc[1] = max(up_conc[1], up_conc[0])
            try:
                time.sleep(0.04)
                return f'gcs://unit-test-bucket/{object_name}'
            finally:
                with up_lock:
                    up_conc[0] -= 1

        with patch.object(gcs_store, 'upload_file', side_effect=fake_up):
            t_up = time.perf_counter()
            media.run_gcs_sync_once(data, db, keys)
            up_dt = time.perf_counter() - t_up
        assert up_conc[1] >= 3 and up_dt < 0.25, (up_conc, up_dt)

        # 7. serve_thumb early 304 fast-path + no spurious GCS_SYNC_WAKE on cache hit
        img_id = '2' * 32
        img_p = media.path(data, img_id, True)
        _make_png(img_p, 120, 90, (20, 140, 220))
        img_sha = hashlib.sha256(img_p.read_bytes()).hexdigest()
        with db() as c:
            c.execute(
                "INSERT INTO jobs(id,shots,seconds,state,route,precision,renderer,prompt,media_sha,result,updated) VALUES(?,'[]',0,'done','image','image-bf16','flow','t',?,?,100)",
                (img_id, img_sha, 'local:' + img_id),
            )
        with server.ro_db() as c:
            r_img = c.execute('SELECT * FROM jobs WHERE id=?', (img_id,)).fetchone()
        wp = media.make_thumb(data, r_img, 'sm', 'webp')
        assert wp is not None and wp.is_file()

        class _MockHandler:
            def __init__(self, headers):
                self.headers = headers
                self.command = 'GET'
                self.status = None
                self.resp_headers = {}
                self.wfile = io.BytesIO()
            def visitor(self, c): return None
            def send_response(self, code): self.status = code
            def send_header(self, k, v): self.resp_headers[k] = v
            def end_headers(self): pass

        h304 = _MockHandler({'Accept': 'image/webp', 'If-None-Match': f'"{img_sha}-thumb-sm-webp"'})
        with patch.object(media, 'make_thumb', side_effect=AssertionError('304 must skip make_thumb')):
            media.serve_thumb(h304, img_id, data, db, lambda code, msg: (_ for _ in ()).throw(AssertionError((code, msg))), size='sm', keys=keys)
        assert h304.status == 304

        media.GCS_SYNC_WAKE.clear()
        h200 = _MockHandler({'Accept': 'image/webp'})
        media.serve_thumb(h200, img_id, data, db, lambda code, msg: (_ for _ in ()).throw(AssertionError((code, msg))), size='sm', keys=keys)
        assert h200.status == 200 and not media.GCS_SYNC_WAKE.is_set(), 'Existing thumb must not wake GCS sync'

        # 8. serve_bundle: IN (...) batch query + concurrent GCS prefetch + zero-temp streaming ZIP_STORED
        b_ids = ['3' * 32, '4' * 32, '5' * 32]
        b_blobs = {}
        with db() as c:
            for idx, bid in enumerate(b_ids):
                bp = media.path(data, bid, True)
                _make_png(bp, 64, 64, (idx * 70, 90, 180))
                raw = bp.read_bytes()
                b_blobs[bid] = raw
                bsha = hashlib.sha256(raw).hexdigest()
                c.execute(
                    "INSERT INTO jobs(id,shots,seconds,state,route,precision,renderer,prompt,media_sha,result,updated) VALUES(?,'[]',0,'done','image','image-bf16','flow',?,?,?,100)",
                    (bid, f'shot-{idx}', bsha, 'local:' + bid),
                )
        hb = _MockHandler({})
        with patch.object(tempfile, 'NamedTemporaryFile', side_effect=AssertionError('Streaming ZIP must not create temp file')):
            media.serve_bundle(
                hb, b_ids, {}, data, db,
                lambda code, msg: (_ for _ in ()).throw(AssertionError((code, msg))),
                lambda jid, tok: False, keys=keys,
            )
        assert hb.status == 200
        assert hb.resp_headers.get('X-Accel-Buffering') == 'no'
        zip_bytes = hb.wfile.getvalue()
        assert int(hb.resp_headers['Content-Length']) == len(zip_bytes)
        with zipfile.ZipFile(io.BytesIO(zip_bytes), 'r') as zf:
            assert zf.testzip() is None
            names = zf.namelist()
            assert len(names) == 3
            for idx, bid in enumerate(b_ids):
                assert zf.read(names[idx]) == b_blobs[bid]

        # Post-200 streaming OSError closes connection cleanly without bubbling to 500 handler
        hb_err = _MockHandler({})
        hb_err.close_connection = False
        with patch.object(media_gcs, 'stream_zip_stored', side_effect=OSError('Source file truncated')):
            media.serve_bundle(
                hb_err, b_ids[:1], {}, data, db,
                lambda code, msg: (_ for _ in ()).throw(AssertionError((code, msg))),
                lambda jid, tok: False, keys=keys,
            )
        assert hb_err.status == 200 and hb_err.close_connection is True
    print(f'PASS gcs_store & media_gcs v4: sign_url LRU ({cold_ms:.2f}ms -> {hit_ms:.4f}ms, {sign_speedup:.0f}x), Keep-Alive pool, single-pass SHA, parallel upload (conc={up_conc[1]}), early 304, zero-temp streaming ZIP')


def test_media_thumbs_v4():
    # Contract C symbol compatibility check
    for sym in (
        'stitch', 'stitch_lossless', 'extract_last_frame', 'join_report',
        'run_gcs_sync_once', 'run_gcs_sync', 'evict_local_cache', 'serve_bundle',
        'run_preview_once', 'run_previews_only_once', 'run_thumbs_once',
        'make_preview', 'make_thumb', 'make_strip', 'FFMPEG_SLOTS', 'PREVIEW_WAKE', 'GCS_SYNC_WAKE',
    ):
        assert hasattr(media, sym), f'media missing re-export {sym}'
    assert hasattr(media_thumbs, 'run_previews_only_once')

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        media.initialize(root)
        db = server.db
        server.DATA = root
        server.KEYS = root
        server.setup()

        # 1. make_preview uses -threads 2 and single-pass split producing preview.mp4 + sm.jpg + sm.webp
        vid = 'a' * 32
        vp = media.path(root, vid, False)
        _make_clip(vp, duration=2.0, w=320, h=180, color='teal', freq=440)
        vsha = hashlib.sha256(vp.read_bytes()).hexdigest()
        with db() as c:
            c.execute(
                "INSERT INTO jobs(id,shots,seconds,state,route,prompt,media_sha,result,updated) VALUES(?,'[]',2,'done','continuous','t',?,?,100)",
                (vid, vsha, 'local:' + vid),
            )
            r_vid = c.execute('SELECT * FROM jobs WHERE id=?', (vid,)).fetchone()
        cmds = []
        orig_run = media.subprocess.run

        def spy_run(cmd, *a, **kw):
            if cmd and any(Path(str(x)).name == 'ffmpeg' for x in cmd[:4]):
                cmds.append(list(cmd))
            return orig_run(cmd, *a, **kw)

        with patch.object(subprocess, 'run', side_effect=spy_run):
            ok_pv = media.make_preview(root, r_vid)
        pv = media.preview_path(root, r_vid)
        assert ok_pv and pv.is_file()
        assert 1 <= len(cmds) <= 2 and '-threads' in cmds[0] and cmds[0][cmds[0].index('-threads') + 1] == '2', cmds
        assert '-filter_complex' in cmds[0] and 'split=2[vp][vt]' in cmds[0][cmds[0].index('-filter_complex') + 1], cmds[0]
        assert media.thumb_path(root, r_vid, 'sm', 'jpg').is_file()
        assert media.thumb_path(root, r_vid, 'sm', 'webp').is_file()

        # 2. video sm make_thumb prefers preview_path over full video.mp4
        media.thumb_path(root, r_vid, 'sm', 'jpg').unlink()
        cmds.clear()
        with patch.object(subprocess, 'run', side_effect=spy_run):
            t_sm = media.make_thumb(root, r_vid, 'sm', 'jpg')
        assert t_sm is not None and t_sm.is_file()
        assert len(cmds) == 1 and str(pv) in cmds[0], cmds

        # 3. run_previews_only_once skips standalone image jobs
        iid = 'b' * 32
        ip = media.path(root, iid, True)
        _make_png(ip, 100, 100, (180, 40, 40))
        isha = hashlib.sha256(ip.read_bytes()).hexdigest()
        with db() as c:
            c.execute(
                "INSERT INTO jobs(id,shots,seconds,state,route,precision,renderer,prompt,media_sha,result,updated) VALUES(?,'[]',0,'done','image','image-bf16','flow','t',?,?,100)",
                (iid, isha, 'local:' + iid),
            )
        media.run_previews_only_once(root, db)
        assert not (root / 'previews' / f'{isha}-thumb-sm.jpg').exists(), 'Fast preview lane must not process image thumbs'

        # 4. make_strip enables -skip_frame nokey for dur >= 12s
        long_id = 'c' * 32
        lp = media.path(root, long_id, False)
        _make_clip(lp, duration=12.5, w=160, h=90, color='purple', freq=330, fps=12)
        lsha = hashlib.sha256(lp.read_bytes()).hexdigest()
        with db() as c:
            c.execute(
                "INSERT INTO jobs(id,shots,seconds,state,route,prompt,media_sha,result,updated) VALUES(?,'[]',12.5,'done','continuous','t',?,?,100)",
                (long_id, lsha, 'local:' + long_id),
            )
            r_long = c.execute('SELECT * FROM jobs WHERE id=?', (long_id,)).fetchone()
        cmds.clear()
        with patch.object(subprocess, 'run', side_effect=spy_run):
            st = media.make_strip(root, r_long)
        assert st is not None and st.is_file()
        assert any('-skip_frame' in c and 'nokey' in c for c in cmds), cmds
    print('PASS media_thumbs v4: fast/slow lane split, single-pass -threads 2 preview+sm, preview_path thumb pref, nokey strip')


def test_packager_v4():
    # 1. _dispatch_job_async uploads multiple source URLs concurrently while preserving order
    conc = [0, 0]
    lock = threading.Lock()

    def fake_resolve(src_dict, data, keys, watch_token_fn, origin, prefix):
        with lock:
            conc[0] += 1
            conc[1] = max(conc[1], conc[0])
        try:
            time.sleep(0.05)
            return f"https://signed.example/{src_dict['id']}"
        finally:
            with lock:
                conc[0] -= 1

    posted = {}
    def fake_svc_json(keys, method, path, payload=None, timeout=30):
        posted['payload'] = payload
        return 202, {'id': 'pk-' + 'a' * 16}

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        db = server.db
        server.DATA = root
        server.KEYS = root
        server.setup()
        with db() as c:
            packager.setup(c)
            c.execute(
                "INSERT INTO pack_jobs(id,source_job_id,visitor,state,stage,stage_label,created,updated) VALUES('pkg1','clip_0','v1','queued','dispatching','d',1,1)"
            )
        src_dict = {'id': 'clip_0', 'precision': 'quantized'}
        extra_dicts = [{'id': f'clip_{i}', 'precision': 'quantized'} for i in range(1, 4)]
        outro_dict = {'id': 'outro_4', 'precision': 'image-bf16'}
        with patch.object(packager, '_resolve_media_url', side_effect=fake_resolve), \
             patch.object(packager, '_svc_json', side_effect=fake_svc_json), \
             patch.object(packager, 'service_url', return_value='https://svc.example'):
            t0 = time.perf_counter()
            packager._dispatch_job_async(
                'pkg1', db, root, root, lambda jid: 'tok', 'https://studio.example', '',
                src_dict, extra_dicts, outro_dict, {'style': 'cinematic'},
            )
            dt = time.perf_counter() - t0
    assert conc[1] >= 4 and dt < 0.18, (conc, dt)
    assert posted['payload']['video_urls'] == [f'https://signed.example/clip_{i}' for i in range(4)], posted['payload']
    assert posted['payload']['outro_image_url'] == 'https://signed.example/outro_4', posted['payload']

    # 2. _svc_json Keep-Alive connection reuse across multiple requests on same thread
    conn_opens = []

    class _KeepAliveHandler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'
        def setup(self):
            conn_opens.append(self.client_address)
            super().setup()
        def do_GET(self):
            body = b'{"ok":true}'
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        def log_message(self, *a): pass

    srv = ThreadingHTTPServer(('127.0.0.1', 0), _KeepAliveHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    def _clear_local():
        for _, (c, _) in list((getattr(packager._SVC_LOCAL, 'conns', None) or {}).items()):
            try: c.close()
            except Exception: pass
        if hasattr(packager._SVC_LOCAL, 'conns'):
            packager._SVC_LOCAL.conns.clear()
    try:
        base_url = f'http://127.0.0.1:{srv.server_port}'
        _clear_local()
        with patch.object(packager, 'service_url', return_value=base_url), \
             patch.object(packager, 'service_token', return_value='secret'):
            for _ in range(3):
                code, obj = packager._svc_json(Path('/tmp'), 'GET', '/healthz')
                assert code == 200 and obj == {'ok': True}
        assert len(conn_opens) == 1, f'Expected 1 reused Keep-Alive socket, got {len(conn_opens)}'
    finally:
        _clear_local()
        srv.shutdown(); srv.server_close()
    print(f'PASS packager v4: 4-way concurrent upload (conc={conc[1]}, {dt*1000:.0f}ms, order kept), Keep-Alive reuse (1 conn / 3 reqs)')


def test_refine_and_gpu_v4():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        # 1. refine._downscale_jpeg uses Pillow fast-path (0 ffmpeg calls), or ffmpeg fallback when PIL is absent
        src_img = root / 'src.png'
        _make_png(src_img, 640, 360, (40, 180, 90))
        if _PILImage is not None:
            with patch.object(refine.subprocess, 'run', side_effect=AssertionError('Pillow path should not call ffmpeg')):
                jpg_bytes = refine._downscale_jpeg(src_img, max_edge=320)
            assert jpg_bytes and jpg_bytes[:2] == b'\xff\xd8'
            with _PILImage.open(io.BytesIO(jpg_bytes)) as im:
                assert im.size == (320, 180)
            ds_mode = 'Pillow downscale'
        else:
            jpg_bytes = refine._downscale_jpeg(src_img, max_edge=320)
            assert jpg_bytes and jpg_bytes[:2] == b'\xff\xd8'
            out_jpg = root / 'down.jpg'
            out_jpg.write_bytes(jpg_bytes)
            assert refine._image_dims(out_jpg) == (320, 180), refine._image_dims(out_jpg)
            ds_mode = 'ffmpeg fallback downscale (PIL unavailable)'

        # 2. refine._source_continued_flags reads real per-shot continued flags
        db = server.db
        server.DATA = root
        server.KEYS = root
        server.setup()
        shots_json = json.dumps([
            {'seconds': 5, 'prompt': 'a', 'cut': False},
            {'seconds': 5, 'prompt': 'b', 'cut': True},
            {'seconds': 5, 'prompt': 'c', 'cut': False},
        ])
        with db() as c:
            c.execute("INSERT INTO jobs(id,shots,seconds,state,route,prompt) VALUES('srcjob',?,15,'done','story','t')", (shots_json,))
        flags = refine._source_continued_flags(root, 'srcjob', [{'shot_ix': 0}, {'shot_ix': 1}, {'shot_ix': 2}])
        assert flags == [False, False, True], flags

        # 3. refine_gpu_service ColabRefinePool.prewarm() launches resident --daemon --prewarm-models
        launched = []
        fake_machine = SimpleNamespace(endpoint='runtimes/rf-1', accelerator=SimpleNamespace(value='L4'))
        fake_st = SimpleNamespace(endpoint='runtimes/rf-1', url='https://rt.example', token='tok')
        fake_colab = SimpleNamespace(RuntimeFiles=lambda st: SimpleNamespace())
        runner = refine_gpu_service.ColabRefinePool.__new__(refine_gpu_service.ColabRefinePool)
        runner.cache = {}
        runner.script_sha_uploaded = 'sha1'
        runner._persist = lambda: None
        runner.ensure_runtime = lambda cb: (fake_machine, fake_st, fake_colab)
        runner._upload_remote_script = lambda rf: None
        runner._check_daemon_ready = lambda *a: False
        runner._launch_remote = lambda *a, **kw: launched.append((a, kw))
        with patch.object(refine_gpu_service, 'clear_prewarm_signal'), \
             patch.object(refine_gpu_service, 'resident_enabled', return_value=True):
            runner.prewarm()
        assert launched and launched[0][1].get('daemon') is True
        assert launched[0][1].get('prewarm_models') == (refine_gpu_service.MODEL_2K, refine_gpu_service.MODEL_IMG), launched

        # 4. refine_gpu_remote: ModelCache(3), dynamic untiled batch size, OOM step-down, HashingFileReader, prewarm CLI
        mc = refine_gpu_remote.ModelCache()
        assert mc.max_slots == 3
        assert refine_gpu_remote.resolve_video_batch_size(True, 24.0, 1280, 720, '2k') == 4
        assert refine_gpu_remote.resolve_video_batch_size(True, 24.0, 1920, 1080, '4k') == 2
        assert refine_gpu_remote.resolve_video_batch_size(True, 16.0, 1280, 720, '2k') == 2
        assert refine_gpu_remote.resolve_video_batch_size(False, 16.0, 1280, 720, '4k') == 1

        # HashingFileReader single-pass upload SHA-256
        up_file = root / 'up.bin'
        up_data = b'upload-stream-hash-' * 500
        up_file.write_bytes(up_data)
        with up_file.open('rb') as fh:
            reader = refine_gpu_remote._HashingFileReader(fh, len(up_data))
            assert len(reader) == len(up_data)
            got = b''
            while True:
                blk = reader.read(1024)
                if not blk:
                    break
                got += blk
            got_sha = reader.hasher.hexdigest()
        assert got == up_data and got_sha == hashlib.sha256(up_data).hexdigest()

        # parse_cli preserves default dict and parses --prewarm-models
        cfg_default = refine_gpu_remote.parse_cli(['--daemon', '--jobs-dir', '/tmp/j'])
        assert 'prewarm_models' not in cfg_default
        cfg_pw = refine_gpu_remote.parse_cli(['--daemon', '--jobs-dir', '/tmp/j', '--prewarm-models', 'm1,m2'])
        assert cfg_pw['prewarm_models'] == ['m1', 'm2']

        # FrameInferer OOM step-down: B=2 untiled OOM -> B=1 untiled -> tiled fallback
        class _FakeOOM(Exception): pass
        class _FakeTensor:
            def __init__(self, shape):
                self.shape = shape
                self.device = 'cuda'
                self.dtype = 'fp16'
            def __getitem__(self, key):
                if isinstance(key, slice):
                    s = range(*key.indices(self.shape[0]))
                    return _FakeTensor((len(s), *self.shape[1:]))
                return _FakeTensor((self.shape[0], self.shape[1], 4, 4))
            def __setitem__(self, key, val): pass
            def clamp_(self, a, b): return self
        calls = []
        class _FakeModel:
            scale = 2
            def __call__(self, x):
                calls.append(x.shape)
                if x.shape[0] > 1:
                    raise _FakeOOM('batch OOM')
                if x.shape[2] >= 8:
                    raise _FakeOOM('single frame OOM')
                return _FakeTensor((x.shape[0], x.shape[1], x.shape[2] * 2, x.shape[3] * 2))
        fake_torch = SimpleNamespace(
            cuda=SimpleNamespace(OutOfMemoryError=_FakeOOM, empty_cache=lambda: None),
            empty=lambda shape, **kw: _FakeTensor(shape),
            cat=lambda xs, dim=0: _FakeTensor((sum(t.shape[0] for t in xs), *xs[0].shape[1:])),
        )
        inf = refine_gpu_remote.FrameInferer(_FakeModel(), tile=4, pad=0, untiled=True, use_channels_last=False, torch_mod=fake_torch)
        res = inf(_FakeTensor((2, 3, 8, 8)))
        assert res.shape == (2, 3, 16, 16) and inf.single_frame_only is True and inf.untiled is False and inf.oom_fallbacks == 2
        assert calls[0] == (2, 3, 8, 8) and calls[1] == (1, 3, 8, 8) and any(s[2] == 4 for s in calls), calls
    print(f'PASS refine & refine_gpu v4: {ds_mode}, real continued flags, resident prewarm daemon, ModelCache(3), dynamic batch + OOM step-down, streaming SHA upload')


def test_colab_autowake_bf16_v4():
    # 1. colab-worker render_job: H3 17-frame grid outpoint -c:v copy + async ordered checkpoint queue
    cw_src = (ROOT / 'colab-worker.py').read_text(encoding='utf-8')
    assert '_DRIVE_ID_CACHE' in cw_src and 'requests.Session()' in cw_src
    tree = ast.parse(cw_src)
    rj_node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'render_job')
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        # Two 124-frame (5.1667s) H3 native clips targeting 5.0s each -> 10.0s total
        s1, s2 = root / 'src1.mp4', root / 'src2.mp4'
        _make_clip(s1, duration=124 / 24.0, w=160, h=90, color='blue', freq=440, fps=24)
        _make_clip(s2, duration=124 / 24.0, w=160, h=90, color='red', freq=550, fps=24)
        ff_cmds = []
        up_order = []
        prog_at_up = []
        last_prog = [0]

        concat_seen = []

        def fake_ff(*args):
            cmd = ['ffmpeg', '-nostdin', '-loglevel', 'error', '-y', *[str(a) for a in args]]
            if '-f' in cmd and 'concat' in cmd:
                i_idx = cmd.index('-i')
                concat_seen.append(Path(cmd[i_idx + 1]).read_text(encoding='utf-8'))
            ff_cmds.append(cmd)
            subprocess.run(cmd, check=True)

        def fake_render_piece(job_arg, ix, path_arg, piece, prev, upd, skip_check=False, upload_fn=None):
            assert skip_check is True
            shutil.copyfile(s1 if ix == 0 else s2, piece)
            if upload_fn is not None:
                upload_fn(ix, piece)

        def fake_up_cp(job_arg, ix, piece, required=True):
            time.sleep(0.03)
            up_order.append(ix)
            prog_at_up.append(last_prog[0])

        def fake_rpc(endpoint, body):
            if endpoint == '/api/worker/update':
                last_prog[0] = body.get('progress', last_prog[0])
            return {'ok': True}

        active_dir = root / 'active'
        active_dir.mkdir()
        (root / 'videos').mkdir()
        env = {
            'Path': Path, 'hashlib': hashlib, 'PRECISION': 'quantized',
            'ACTIVE_DIR': active_dir, 'videos': root / 'videos',
            'rpc': fake_rpc, 'dimensions': lambda j: (160, 90),
            'restore_pieces': lambda j, pcs, upd: list(range(len(pcs))),
            'render_piece': fake_render_piece, 'checkpoint_piece': fake_up_cp,
            'ff': fake_ff, 'durable': lambda p, v: Path(p).write_text(json.dumps(v)),
            'h3_music_policy': lambda *a: (False, 'original'),
            'h3_continuous_music': lambda *a: (_ for _ in ()).throw(ValueError('skip')),
            'drive_result': lambda p: 'local:' + str(p),
        }
        exec(compile(ast.Module(body=[rj_node], type_ignores=[]), 'colab-worker.py', 'exec'), env)
        job = {
            'id': 'j17grid', 'lease_token': 'l1', 'route': 'story', 'quality': 'standard', 'seconds': 10.0, 'prompt': 'demo',
            'shots': [{'seconds': 5.0, 'prompt': 'a', 'cut': False}, {'seconds': 5.0, 'prompt': 'b', 'cut': True}],
        }
        t0 = time.perf_counter()
        env['render_job'](job)
        copy_ms = (time.perf_counter() - t0) * 1000
        assert up_order == [0, 1] and all(p < 92 for p in prog_at_up), (up_order, prog_at_up)
        assert concat_seen and 'outpoint 5.000000' in concat_seen[0], concat_seen
        assert any('-c:v' in c and c[c.index('-c:v') + 1] == 'copy' for c in ff_cmds), ff_cmds
        hname = hashlib.sha256(b'j17grid').hexdigest()[:24]
        delivery = root / 'videos' / f'studio-{hname}.mp4'
        assert delivery.is_file() and abs(_ffprobe_dur(delivery) - 10.0) < 0.15
        subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-xerror', '-i', str(delivery), '-f', 'null', '-'], check=True)
        # Benchmark same concat with libx264 re-encode for real Before/After comparison
        lst_cmp = root / 'cmp.txt'
        lst_cmp.write_text(f"file '{s1}'\noutpoint 5.000000\nfile '{s2}'\noutpoint 5.000000\n")
        out_re = root / 'out_re.mp4'
        t1 = time.perf_counter()
        subprocess.run([
            'ffmpeg', '-nostdin', '-loglevel', 'error', '-y', '-f', 'concat', '-safe', '0', '-i', str(lst_cmp),
            '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '18', '-af', 'loudnorm=I=-16:TP=-1.5:LRA=11',
            '-c:a', 'aac', '-b:a', '192k', '-t', '10.000000', '-movflags', '+faststart', str(out_re),
        ], check=True)
        re_ms = (time.perf_counter() - t1) * 1000

    # 2. autowake/cold-worker.py tries GCS private cache FIRST before HF fallback
    cw_cold = (ROOT / 'autowake' / 'cold-worker.py').read_text(encoding='utf-8')
    cold_tree = ast.parse(cw_cold)
    prep = next(n for n in ast.walk(cold_tree) if isinstance(n, ast.FunctionDef) and n.name == 'prepare_model')
    order = []
    with tempfile.TemporaryDirectory() as td:
        mroot = Path(td)
        def fake_cache(path, *a):
            order.append('cache')
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'1234567')
            return True
        def fake_hf(**kw):
            order.append('hf')
            raise AssertionError('HF must not be called when GCS cache succeeds')
        env = dict(models=mroot, BASE='https://x.invalid', token='t', did='d', gpu_present='A100',
                   restore_cached_model=fake_cache, hf_hub_download=fake_hf)
        exec(compile(ast.Module(body=[prep], type_ignores=[]), 'cold-worker.py', 'exec'), env)
        env['prepare_model'](('m.safetensors', 7))
        assert order == ['cache']

    # 3. cache_client single-pass SHA-256 (never invokes hashlib.file_digest)
    cc_src = (ROOT / 'autowake' / 'cache_client.py').read_text(encoding='utf-8')
    assert 'file_digest' not in cc_src

    # 4. autowake/controller.py: cached AuthorizedSession, concurrent bootstrap upload, WakeChannel <0.1s
    sys.path.insert(0, str(ROOT / 'autowake'))
    if 'colab_cli' not in sys.modules:
        from enum import Enum
        mc = types.ModuleType('colab_cli.client')
        mc.Variant = Enum('Variant', {'GPU': 'GPU'})
        mc.Accelerator = Enum('Accelerator', {'H100': 'H100', 'A100': 'A100', 'G4': 'G4'})
        ms = types.ModuleType('colab_cli.state')
        ms.StateStore = type('StateStore', (), {'get': lambda s, k: None, 'add': lambda s, v: None, 'remove': lambda s, k: None})
        ms.SessionState = SimpleNamespace
        sys.modules['colab_cli'] = types.ModuleType('colab_cli')
        sys.modules['colab_cli.client'] = mc
        sys.modules['colab_cli.state'] = ms
    if 'google.auth' not in sys.modules:
        try:
            import google.auth  # noqa: F401
        except ImportError:
            ga = types.ModuleType('google.auth'); gat = types.ModuleType('google.auth.transport')
            gatr = types.ModuleType('google.auth.transport.requests')
            class _FakeAS:
                def __init__(self, creds): self.creds = creds; self.headers = {}
            gatr.AuthorizedSession = _FakeAS
            go = types.ModuleType('google.oauth2'); goc = types.ModuleType('google.oauth2.credentials')
            goc.Credentials = type('Credentials', (), {'from_authorized_user_file': staticmethod(lambda p: {'path': p})})
            sys.modules.setdefault('google', types.ModuleType('google'))
            sys.modules['google.auth'] = ga; sys.modules['google.auth.transport'] = gat
            sys.modules['google.auth.transport.requests'] = gatr
            sys.modules['google.oauth2'] = go; sys.modules['google.oauth2.credentials'] = goc
    import controller as ctrl
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        tok = root / 'token.json'
        tok.write_text('{}')
        built = []
        with patch.object(ctrl, 'TOKEN', tok), \
             patch.object(ctrl, 'Credentials') as m_cred, \
             patch.object(ctrl, 'AuthorizedSession', side_effect=lambda c: built.append(c) or SimpleNamespace(headers={})):
            ctrl._CREDS_CACHE.update(key=None, session=None)
            s1 = ctrl.creds(); s2 = ctrl.creds()
            assert s1 is s2 and len(built) == 1
            time.sleep(0.02)
            tok.write_text('{"v":2}')
            s3 = ctrl.creds()
            assert s3 is not s1 and len(built) == 2

        # UDS WakeChannel instant wakeup
        wpath = db_runtime.wake_socket_path(root, 'autowake_test')
        evts = [threading.Event(), threading.Event()]
        stop = threading.Event()
        relay = ctrl.start_wake_relay(wpath, evts, stop, poll_sec=2.0)
        try:
            t_w = time.perf_counter()
            assert db_runtime.notify_wake(wpath)
            assert evts[0].wait(timeout=0.5) and evts[1].wait(timeout=0.5)
            wake_ms = (time.perf_counter() - t_w) * 1000
            assert wake_ms < 200.0, wake_ms
        finally:
            stop.set()
            db_runtime.notify_wake(wpath)
            relay.join(timeout=2.0)

    # 5. h3_bf16: built-in 62-entry manifest (0 HfApi calls), same-dev os.replace, NVENC/veryfast args
    manifest = h3_bf16.resolve_manifest([])
    assert len(manifest) == 62 and 'transformer/diffusion_pytorch_model-00001-of-00014.safetensors' in manifest
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        s_f = root / 'a.bin'
        d_f = root / 'b.bin'
        s_f.write_bytes(b'hello-bf16')
        ino = s_f.stat().st_ino
        assert h3_bf16.copy_file_atomic(s_f, d_f, 10, move=True) is True
        assert not s_f.exists() and d_f.stat().st_ino == ino
    assert h3_bf16.video_codec_args(use_nvenc=True)[1] == 'h264_nvenc'
    v_x264 = h3_bf16.video_codec_args(use_nvenc=False)
    assert v_x264[1] == 'libx264' and 'veryfast' in v_x264
    print(f'PASS colab/autowake/h3_bf16 v4: H3 17f outpoint -c:v copy ({copy_ms:.0f}ms vs libx264 {re_ms:.0f}ms), GCS-cache-first, UDS wake ({wake_ms:.1f}ms), built-in 62-file BF16 manifest, same-dev os.replace')


def main():
    test_media_stitch_v4()
    test_gcs_and_media_gcs_v4()
    test_media_thumbs_v4()
    test_packager_v4()
    test_refine_and_gpu_v4()
    test_colab_autowake_bf16_v4()
    print('ALL PERF V4 MEDIA CHECKS PASSED')


if __name__ == '__main__':
    main()
