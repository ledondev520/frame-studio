"""Verification suite for Track C server & frontend performance v3 optimizations.

Covers:
1. media.stitch() lossless -c:v copy path (same-spec & mixed-audio) and fallback (mixed-spec, xfade, copy error)
2. preview_done/thumbs_done migration, partial indexes (EXPLAIN QUERY PLAN), O(1) skip & media_sha reset trigger
3. GCS-evicted source skip without FileNotFoundError / .failed churn
4. evict_local_cache & run_gcs_sync_once handling of .webp/.avif variants with active/unsynced protection
5. Single-decode thumbnail generation (ffmpeg split filtergraph & Pillow path) and H3_THUMB_AVIF flag
6. studio_query /api/state STATE_CACHE hits, scope isolation, in-process & cross-connection invalidation
7. Frontend JS batch polling fallback (storyboard-pipeline.js) and TopicStore.persist localStorage slimming (core.js)
"""
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import types
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

import db_runtime
import fleet
import gcs_store
import media
import media_thumbs
import server


def _ff(*args):
    subprocess.run(['ffmpeg', '-y', '-nostdin', '-loglevel', 'error', *args], check=True)


def _make_clip(path, size='320x240', fps=24, dur=1.5, audio=True, freq=440):
    args = ['-f', 'lavfi', '-i', f'testsrc2=size={size}:rate={fps}:duration={dur}']
    if audio:
        args += ['-f', 'lavfi', '-i', f'sine=frequency={freq}:sample_rate=48000:duration={dur}',
                 '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-ar', '48000', '-ac', '2']
    else:
        args += ['-c:v', 'libx264', '-pix_fmt', 'yuv420p']
    args += ['-movflags', '+faststart', str(path)]
    _ff(*args)


def _make_png(path, size='1200x800'):
    _ff('-f', 'lavfi', '-i', f'testsrc2=size={size}:duration=1', '-frames:v', '1', str(path))


def _fake_sa(path):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()
    path.write_text(json.dumps({
        'type': 'service_account',
        'client_email': 'perf-v3@test-proj.iam.gserviceaccount.com',
        'private_key': pem,
    }))


def test_stitch_lossless_and_fallback():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        c1 = root / 'c1.mp4'
        c2 = root / 'c2.mp4'
        c_noa = root / 'c_noa.mp4'
        c_diff = root / 'c_diff.mp4'
        _make_clip(c1, size='320x240', fps=24, dur=1.5, audio=True, freq=440)
        _make_clip(c2, size='320x240', fps=24, dur=1.5, audio=True, freq=660)
        _make_clip(c_noa, size='320x240', fps=24, dur=1.5, audio=False)
        _make_clip(c_diff, size='480x270', fps=30, dur=1.5, audio=True, freq=520)

        cmds = []
        orig_run = media.subprocess.run

        def spy_run(cmd, *a, **kw):
            if isinstance(cmd, (list, tuple)) and cmd and os.path.basename(str(cmd[0])) == 'ffmpeg':
                cmds.append(list(cmd))
            return orig_run(cmd, *a, **kw)

        # 1a. Multi-clip same-spec hard cut -> -c:v copy (zero libx264) + lightweight AAC micro-fades + apad
        out_copy = root / 'out_copy.mp4'
        with patch.object(media.subprocess, 'run', side_effect=spy_run):
            times = media.stitch([c1, c2], out_copy, [False, False])
        assert len(times) == 1 and abs(times[0] - 1.5) < 0.15, times
        assert len(cmds) == 1 and '-c:v' in cmds[0] and cmds[0][cmds[0].index('-c:v') + 1] == 'copy', cmds
        assert cmds[0][cmds[0].index('-c:a') + 1] == 'aac' and 'libx264' not in cmds[0], cmds[0]
        fc_1a = cmds[0][cmds[0].index('-filter_complex') + 1]
        assert ':a:0]' in fc_1a and 'apad,atrim=' in fc_1a and 'afade=t=in' in fc_1a and 'afade=t=out' in fc_1a, fc_1a
        assert out_copy.is_file() and out_copy.stat().st_size > 1024
        sig_out = media._stream_sig(out_copy)
        assert sig_out['w'] == 320 and sig_out['h'] == 240 and abs(sig_out['dur'] - 3.0) < 0.25 and sig_out['a'] is not None
        assert sig_out['profile'] and sig_out['time_base'] and sig_out['vfr'] is False, sig_out

        # 1a-single. Single clip with audio -> pure -c:v copy -c:a copy
        cmds.clear()
        out_single = root / 'out_single.mp4'
        with patch.object(media.subprocess, 'run', side_effect=spy_run):
            times_s = media.stitch([c1], out_single, [False])
        assert times_s == [] and len(cmds) == 1
        assert cmds[0][cmds[0].index('-c:v') + 1] == 'copy' and cmds[0][cmds[0].index('-c:a') + 1] == 'copy', cmds[0]

        # 1b. Same video spec + mixed audio (one clip missing audio) -> still -c:v copy, audio encoded to aac
        cmds.clear()
        out_mixa = root / 'out_mixa.mp4'
        with patch.object(media.subprocess, 'run', side_effect=spy_run):
            times_ma = media.stitch([c1, c_noa], out_mixa, [False, False])
        assert len(times_ma) == 1 and len(cmds) == 1
        assert cmds[0][cmds[0].index('-c:v') + 1] == 'copy' and 'libx264' not in cmds[0], cmds[0]
        sig_ma = media._stream_sig(out_mixa)
        assert sig_ma['a'] is not None and abs(sig_ma['dur'] - 3.0) < 0.25

        # 1b-short. Short audio clip (0.4s audio on 1.5s video) -> apad preserves full 3.0s audio sync without drift
        c_shorta = root / 'c_shorta.mp4'
        _ff('-f', 'lavfi', '-i', 'testsrc2=size=320x240:rate=24:duration=1.5',
            '-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=48000:duration=0.4',
            '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-ar', '48000', '-ac', '2',
            '-movflags', '+faststart', str(c_shorta))
        cmds.clear()
        out_shorta = root / 'out_shorta.mp4'
        with patch.object(media.subprocess, 'run', side_effect=spy_run):
            times_sa = media.stitch([c_shorta, c2], out_shorta, [False, False])
        assert len(times_sa) == 1 and len(cmds) == 1 and cmds[0][cmds[0].index('-c:v') + 1] == 'copy', cmds
        adur = float(media._probe(out_shorta, 'stream=duration', 'a:0')[0])
        vdur = float(media._probe(out_shorta, 'stream=duration', 'v:0')[0])
        assert abs(adur - vdur) < 0.15 and abs(adur - 3.0) < 0.2, (adur, vdur)

        # 1c. Different video spec (resolution/fps mismatch) -> fallback to libx264 re-encode
        cmds.clear()
        out_diff = root / 'out_diff.mp4'
        with patch.object(media.subprocess, 'run', side_effect=spy_run):
            times_d = media.stitch([c1, c_diff], out_diff, [False, False])
        assert len(times_d) == 1 and len(cmds) == 1 and 'libx264' in cmds[0], cmds
        assert out_diff.is_file() and media._stream_sig(out_diff)['w'] == 320

        # 1c-tb. Different time_base (Flow vs Gemini API timescale mismatch) -> reject -c:v copy, fallback to libx264
        c_tb = root / 'c_tb.mp4'
        _ff('-f', 'lavfi', '-i', 'testsrc2=size=320x240:rate=24:duration=1.5',
            '-f', 'lavfi', '-i', 'sine=frequency=500:sample_rate=48000:duration=1.5',
            '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-video_track_timescale', '90000',
            '-c:a', 'aac', '-ar', '48000', '-ac', '2', '-movflags', '+faststart', str(c_tb))
        assert media._stream_sig(c_tb)['time_base'] != media._stream_sig(c1)['time_base']
        cmds.clear()
        out_tb = root / 'out_tb.mp4'
        with patch.object(media.subprocess, 'run', side_effect=spy_run):
            media.stitch([c1, c_tb], out_tb, [False, False])
        assert len(cmds) == 1 and 'libx264' in cmds[0], cmds

        # 1c-prof. Different H.264 profile (Baseline vs High) -> reject -c:v copy, fallback to libx264
        c_prof = root / 'c_prof.mp4'
        _ff('-f', 'lavfi', '-i', 'testsrc2=size=320x240:rate=24:duration=1.5',
            '-f', 'lavfi', '-i', 'sine=frequency=500:sample_rate=48000:duration=1.5',
            '-c:v', 'libx264', '-profile:v', 'baseline', '-pix_fmt', 'yuv420p',
            '-c:a', 'aac', '-ar', '48000', '-ac', '2', '-movflags', '+faststart', str(c_prof))
        assert media._stream_sig(c_prof)['profile'] != media._stream_sig(c1)['profile']
        cmds.clear()
        out_prof = root / 'out_prof.mp4'
        with patch.object(media.subprocess, 'run', side_effect=spy_run):
            media.stitch([c1, c_prof], out_prof, [False, False])
        assert len(cmds) == 1 and 'libx264' in cmds[0], cmds

        # 1c-vfr. VFR clip (avg_frame_rate != r_frame_rate) -> _stream_sig marks vfr=True, rejects -c:v copy
        def fake_vfr_run(cmd, *a, **kw):
            if isinstance(cmd, (list, tuple)) and cmd and os.path.basename(str(cmd[0])) == 'ffprobe' and 'json' in cmd and str(c2) in [str(x) for x in cmd]:
                payload = json.dumps({
                    'format': {'duration': '1.5'},
                    'streams': [
                        {'codec_type': 'video', 'codec_name': 'h264', 'profile': 'High', 'width': 320, 'height': 240,
                         'pix_fmt': 'yuv420p', 'r_frame_rate': '24/1', 'avg_frame_rate': '23999/1000', 'time_base': '1/12288', 'duration': '1.5'},
                        {'codec_type': 'audio', 'codec_name': 'aac', 'sample_rate': '48000', 'channels': 2},
                    ],
                })
                return subprocess.CompletedProcess(cmd, 0, payload, '')
            return spy_run(cmd, *a, **kw)

        cmds.clear()
        out_vfr = root / 'out_vfr.mp4'
        with patch.object(media.subprocess, 'run', side_effect=fake_vfr_run):
            assert media._stream_sig(c2)['vfr'] is True
            media.stitch([c1, c2], out_vfr, [False, False])
        assert len(cmds) == 1 and 'libx264' in cmds[0], cmds

        # 1d. xfade (continued[1]=True) -> re-encode xfade path
        cmds.clear()
        out_xf = root / 'out_xf.mp4'
        with patch.object(media.subprocess, 'run', side_effect=spy_run):
            times_xf = media.stitch([c1, c2], out_xf, [False, True])
        assert len(times_xf) == 1 and len(cmds) == 1 and 'libx264' in cmds[0], cmds

        # 1e. Stream-copy failure -> smooth fallback to libx264 re-encode
        cmds.clear()
        out_fb = root / 'out_fb.mp4'
        fail_first = [True]

        def fail_copy_once(cmd, *a, **kw):
            if isinstance(cmd, (list, tuple)) and cmd and os.path.basename(str(cmd[0])) == 'ffmpeg':
                cmds.append(list(cmd))
                if fail_first[0] and '-c:v' in cmd and cmd[cmd.index('-c:v') + 1] == 'copy':
                    fail_first[0] = False
                    return subprocess.CompletedProcess(cmd, 1, b'', b'simulated concat copy fail')
            return orig_run(cmd, *a, **kw)

        with patch.object(media.subprocess, 'run', side_effect=fail_copy_once):
            times_fb = media.stitch([c1, c2], out_fb, [False, False])
        assert len(times_fb) == 1 and len(cmds) == 2
        assert cmds[0][cmds[0].index('-c:v') + 1] == 'copy' and 'libx264' in cmds[1], cmds
        assert out_fb.is_file() and out_fb.stat().st_size > 1024
    print('PASS media.stitch(): -c:v copy fast path, mixed-audio copy, mismatch/xfade/failure fallback')


def test_indexed_previews_and_evicted_gcs_skip():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        server.DATA = server.KEYS = root
        server.setup()
        # Idempotent re-setup must succeed cleanly
        server.setup()

        with server.ro_db() as c:
            cols = {r[1] for r in c.execute('PRAGMA table_info(jobs)')}
            assert 'preview_done' in cols and 'thumbs_done' in cols, cols
            idxs = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='index'")}
            assert 'idx_jobs_preview_pending' in idxs and 'idx_jobs_thumbs_pending' in idxs, idxs
            plan_p = ' '.join(str(r[3]) for r in c.execute(
                "EXPLAIN QUERY PLAN SELECT rowid,id FROM jobs INDEXED BY idx_jobs_preview_pending "
                "WHERE state='done' AND preview_done=0 AND media_sha IS NOT NULL ORDER BY updated DESC LIMIT 32"
            ).fetchall())
            plan_t = ' '.join(str(r[3]) for r in c.execute(
                "EXPLAIN QUERY PLAN SELECT rowid,id FROM jobs INDEXED BY idx_jobs_thumbs_pending "
                "WHERE state='done' AND thumbs_done=0 AND media_sha IS NOT NULL ORDER BY updated DESC LIMIT 32"
            ).fetchall())
            assert 'idx_jobs_preview_pending' in plan_p and 'TEMP B-TREE' not in plan_p, plan_p
            assert 'idx_jobs_thumbs_pending' in plan_t and 'TEMP B-TREE' not in plan_t, plan_t

        clip = root / 'src.mp4'
        _make_clip(clip, size='640x360', fps=24, dur=1.5, audio=True)
        mp4_bytes = clip.read_bytes()
        mp4_sha = hashlib.sha256(mp4_bytes).hexdigest()
        png_p = root / 'src.png'
        _make_png(png_p, size='800x600')
        png_bytes = png_p.read_bytes()
        png_sha = hashlib.sha256(png_bytes).hexdigest()

        with server.db() as c:
            for i in range(80):
                c.execute(
                    "INSERT INTO jobs(id,state,shots,seconds,precision,media_sha,created,updated,preview_done,thumbs_done) "
                    "VALUES(?,'done','[]',2,'quantized',?,?,?,1,1)",
                    (f'hist-{i:03d}', mp4_sha, i, i),
                )
            # Evicted video A (synced marker, no local mp4) + Evicted video B (gcs:// URI, no local mp4)
            c.execute(
                "INSERT INTO jobs(id,state,shots,seconds,precision,media_sha,result,created,updated) "
                "VALUES('evict-vid-a','done','[]',2,'quantized',?,'',100,100)",
                (mp4_sha,),
            )
            c.execute(
                "INSERT INTO jobs(id,state,shots,seconds,precision,media_sha,result,created,updated) "
                "VALUES('evict-vid-b','done','[]',2,'quantized',?,'gcs://test-bkt/media/" + ('a' * 64) + ".mp4',101,101)",
                (mp4_sha,),
            )
            # Evicted image C (synced marker, no local png)
            c.execute(
                "INSERT INTO jobs(id,state,shots,seconds,precision,media_sha,result,created,updated) "
                "VALUES('evict-img-c','done','[]',0,'image-bf16',?,'',102,102)",
                (png_sha,),
            )
        media._mark_synced(root, media.media_object('evict-vid-a', False))
        media._mark_synced(root, media.media_object('evict-img-c', True))

        # Running run_preview_once on evicted jobs must invoke ZERO ffmpeg, create ZERO .failed, and mark done=1!
        ff_calls = []
        orig_run = media.subprocess.run

        def count_ff(cmd, *a, **kw):
            ff_calls.append(cmd)
            return orig_run(cmd, *a, **kw)

        with patch.object(media.subprocess, 'run', side_effect=count_ff):
            assert media.run_preview_once(root, server.db) is False
            assert media.run_preview_once(root, server.db) is False
        assert not ff_calls, f'Evicted GCS jobs must not invoke ffmpeg: {ff_calls}'
        assert not list((root / 'previews').glob('*.failed')), 'Evicted GCS jobs must not touch .failed'
        with server.ro_db() as c:
            for jid in ('evict-vid-a', 'evict-vid-b', 'evict-img-c'):
                row = c.execute('SELECT preview_done, thumbs_done FROM jobs WHERE id=?', (jid,)).fetchone()
                assert (row['preview_done'], row['thumbs_done']) == (1, 1), (jid, dict(row))

        # Now add 1 local video and 1 local image; verify O(1) processing and subsequent O(1) idle skip
        media.path(root, 'live-vid', False).write_bytes(mp4_bytes)
        media.path(root, 'live-img', True).write_bytes(png_bytes)
        with server.db() as c:
            c.execute(
                "INSERT INTO jobs(id,state,shots,seconds,precision,media_sha,created,updated) "
                "VALUES('live-vid','done','[]',2,'quantized',?,200,200)",
                (mp4_sha,),
            )
            c.execute(
                "INSERT INTO jobs(id,state,shots,seconds,precision,media_sha,created,updated) "
                "VALUES('live-img','done','[]',0,'image-bf16',?,201,201)",
                (png_sha,),
            )

        assert media.run_preview_once(root, server.db) is True
        assert media.run_preview_once(root, server.db) is True
        ff_calls.clear()
        with patch.object(media.subprocess, 'run', side_effect=count_ff):
            assert media.run_preview_once(root, server.db) is False
        assert not ff_calls, ff_calls
        with server.ro_db() as c:
            for jid in ('live-vid', 'live-img'):
                row = c.execute('SELECT preview_done, thumbs_done FROM jobs WHERE id=?', (jid,)).fetchone()
                assert (row['preview_done'], row['thumbs_done']) == (1, 1), (jid, dict(row))
            assert c.execute("SELECT COUNT(*) FROM jobs WHERE state='done' AND (preview_done=0 OR thumbs_done=0)").fetchone()[0] == 0
            # Updating media_sha triggers automatic reset of preview_done/thumbs_done to 0
        with server.db() as c:
            c.execute("UPDATE jobs SET media_sha=? WHERE id='live-vid'", ('b' * 64,))
        with server.ro_db() as c:
            row = c.execute("SELECT preview_done, thumbs_done FROM jobs WHERE id='live-vid'").fetchone()
            assert (row['preview_done'], row['thumbs_done']) == (0, 0), dict(row)
    print('PASS O(1) preview_done/thumbs_done indexes, evicted GCS skip, and media_sha reset trigger')


def test_evict_local_cache_webp_avif_and_gcs_sync():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        server.DATA = server.KEYS = root
        server.setup()
        (root / 'gcs-bucket').write_text('v3-evict-bucket')
        _fake_sa(root / 'gcs-sa.json')
        gcs_store._KEY_CACHE.update(path=None, mtime=None, email=None, key=None)

        sha = '1' * 64
        j_done = 'donejob1111111111111111111111111'
        j_act = 'actjob22222222222222222222222222'
        j_unsync = 'unsync33333333333333333333333333'
        j_pend_prev = 'pendpv44444444444444444444444444'
        j_pend_th = 'pendth55555555555555555555555555'
        j_in_prog = 'inprog66666666666666666666666666'
        with server.db() as c:
            c.execute("INSERT INTO jobs(id,state,shots,seconds,precision,media_sha,created,updated,preview_done,thumbs_done) VALUES(?,'done','[]',1,'quantized',?,1,1,1,1)", (j_done, sha))
            c.execute("INSERT INTO jobs(id,state,shots,seconds,precision,media_sha,created,updated) VALUES(?,'running','[]',1,'quantized',?,2,2)", (j_act, sha))
            c.execute("INSERT INTO jobs(id,state,shots,seconds,precision,media_sha,created,updated,preview_done,thumbs_done) VALUES(?,'done','[]',1,'quantized',?,3,3,1,1)", (j_unsync, sha))
            c.execute("INSERT INTO jobs(id,state,shots,seconds,precision,media_sha,created,updated,preview_done,thumbs_done) VALUES(?,'done','[]',1,'quantized',?,4,4,0,1)", (j_pend_prev, sha))
            c.execute("INSERT INTO jobs(id,state,shots,seconds,precision,media_sha,created,updated,preview_done,thumbs_done) VALUES(?,'done','[]',1,'quantized',?,5,5,1,0)", (j_pend_th, sha))
            c.execute("INSERT INTO jobs(id,state,shots,seconds,precision,media_sha,created,updated,preview_done,thumbs_done) VALUES(?,'done','[]',1,'quantized',?,6,6,1,1)", (j_in_prog, sha))

        blob = b'X' * 4096
        r_done = {'id': j_done, 'media_sha': sha}
        r_act = {'id': j_act, 'media_sha': sha}
        done_wp = media.thumb_path(root, r_done, 'sm', 'webp')
        done_av = media.thumb_path(root, r_done, 'sm', 'avif')
        act_wp = media.thumb_path(root, r_act, 'sm', 'webp')
        unsync_mp4 = media.path(root, j_unsync, False)
        pend_prev_mp4 = media.path(root, j_pend_prev, False)
        pend_th_mp4 = media.path(root, j_pend_th, False)
        in_prog_mp4 = media.path(root, j_in_prog, False)
        for jid_s in (j_pend_prev, j_pend_th, j_in_prog):
            media._mark_synced(root, media.media_object(jid_s, False))

        for fp, age in (
            (done_wp, 500), (done_av, 400), (act_wp, 600), (unsync_mp4, 700),
            (pend_prev_mp4, 900), (pend_th_mp4, 850), (in_prog_mp4, 800),
        ):
            fp.write_bytes(blob)
            ts = time.time() - age
            os.utime(fp, (ts, ts))

        # Total = 28672 bytes; cap = 22000 -> target = 19800 -> must evict ONLY done_wp & done_av,
        # while protecting active act_wp, unsynced unsync_mp4, preview_done=0, thumbs_done=0, and _PREVIEW_ACTIVE!
        with media._PREVIEW_LOCK:
            media._PREVIEW_ACTIVE.add(j_in_prog)
        try:
            ev = media.evict_local_cache(root, server.db, keys=root, max_bytes=22000)
        finally:
            with media._PREVIEW_LOCK:
                media._PREVIEW_ACTIVE.discard(j_in_prog)
        assert ev == 2, ev
        assert not done_wp.exists() and not done_av.exists()
        assert act_wp.exists() and unsync_mp4.exists()
        assert pend_prev_mp4.exists() and pend_th_mp4.exists() and in_prog_mp4.exists()

        # Verify run_gcs_sync_once also picks up .webp when present
        done_wp.write_bytes(blob)
        media.thumb_path(root, r_done, 'sm', 'jpg').write_bytes(blob)
        uploaded = []
        with patch.object(gcs_store, 'upload_file', side_effect=lambda fp, obj, **kw: uploaded.append(obj) or f'gcs://v3-evict-bucket/{obj}'):
            assert media.run_gcs_sync_once(root, server.db, keys=root) is True
        assert any(o.endswith('-thumb-sm.jpg') for o in uploaded) and any(o.endswith('-thumb-sm.webp') for o in uploaded), uploaded
    print('PASS evict_local_cache cleans .webp/.avif variants with active/unsynced protection & GCS sync includes .webp')


def test_single_decode_thumbs_and_avif_toggle():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        media.initialize(root)
        jid = 'imgsingledecode00000000000000001'
        png_dst = media.path(root, jid, True)
        _make_png(png_dst, size='1280x960')
        sha = hashlib.sha256(png_dst.read_bytes()).hexdigest()
        r = {'id': jid, 'media_sha': sha, 'precision': 'image-bf16'}

        # 5a. Default (H3_THUMB_AVIF unset): single ffmpeg split decode outputs all 4 jpg+webp variants, 0 avif
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop('H3_THUMB_AVIF', None)
            assert media.thumb_avif_enabled() is False
            assert media.make_thumb(root, r, 'sm', 'avif') is None
            ff_cmds = []
            orig_run = media.subprocess.run

            def spy_run(cmd, *a, **kw):
                ff_cmds.append(list(cmd))
                return orig_run(cmd, *a, **kw)

            with patch.object(media_thumbs, '_pillow_webp_ok', return_value=False), \
                 patch.object(media.subprocess, 'run', side_effect=spy_run):
                did = media.make_thumbs_batch(root, r, sizes=('sm', 'lg'))
            assert did is True
            assert len(ff_cmds) == 1, f'Expected single ffmpeg split invocation, got {len(ff_cmds)}'
            assert '-filter_complex' in ff_cmds[0] and 'split=' in ff_cmds[0][ff_cmds[0].index('-filter_complex') + 1]
            for sz in ('sm', 'lg'):
                jp = media.thumb_path(root, r, sz, 'jpg')
                wp = media.thumb_path(root, r, sz, 'webp')
                av = media.thumb_path(root, r, sz, 'avif')
                assert jp.is_file() and jp.read_bytes()[:2] == b'\xff\xd8'
                assert wp.is_file() and wp.read_bytes()[:4] == b'RIFF' and wp.read_bytes()[8:12] == b'WEBP'
                assert not av.exists(), 'AVIF must be skipped by default'

        # 5b. H3_THUMB_AVIF=1 enables AVIF generation
        with patch.dict(os.environ, {'H3_THUMB_AVIF': '1'}):
            assert media.thumb_avif_enabled() is True
            av_cmds = []

            def spy_av(cmd, *a, **kw):
                av_cmds.append(list(cmd))
                return orig_run(cmd, *a, **kw)

            with patch.object(media.subprocess, 'run', side_effect=spy_av):
                media.make_thumbs_batch(root, r, sizes=('sm', 'lg'))
            assert len(av_cmds) == 1 and 'libsvtav1' in av_cmds[0], av_cmds
            if media.thumb_path(root, r, 'sm', 'avif').is_file():
                assert media.thumb_path(root, r, 'lg', 'avif').is_file()

        # 5c. Pillow single-decode path (mocked PIL if unavailable) runs 0 ffmpeg calls & opens source exactly once
        jid2 = 'imgpillowdecode00000000000000002'
        png_dst2 = media.path(root, jid2, True)
        shutil.copyfile(png_dst, png_dst2)
        r2 = {'id': jid2, 'media_sha': sha, 'precision': 'image-bf16'}
        opens = []

        class _FakeImg:
            width, height = 1280, 960
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def convert(self, mode): return self
            def resize(self, sz, _res):
                c = _FakeImg(); c.width, c.height = sz; return c
            def save(self, dst, format='JPEG', **kw):
                Path(dst).write_bytes(b'\xff\xd8\xff\xe0PIL' if format == 'JPEG' else b'RIFF\x00\x00\x00\x00WEBP')

        fake_pil = types.ModuleType('PIL')
        fake_image = types.ModuleType('PIL.Image')
        fake_image.Resampling = types.SimpleNamespace(LANCZOS=1)
        fake_image.open = lambda p: opens.append(str(p)) or _FakeImg()
        fake_ops = types.ModuleType('PIL.ImageOps')
        fake_ops.exif_transpose = lambda im: im
        fake_feat = types.ModuleType('PIL.features')
        fake_feat.check = lambda name: name == 'webp'
        fake_pil.Image, fake_pil.ImageOps, fake_pil.features = fake_image, fake_ops, fake_feat

        ff_calls_pil = []
        with patch.dict(sys.modules, {'PIL': fake_pil, 'PIL.Image': fake_image, 'PIL.ImageOps': fake_ops, 'PIL.features': fake_feat}), \
             patch.dict(os.environ, {}, clear=False), \
             patch.object(media.subprocess, 'run', side_effect=lambda *a, **kw: ff_calls_pil.append(a)):
            os.environ.pop('H3_THUMB_AVIF', None)
            assert media.make_thumbs_batch(root, r2, sizes=('sm', 'lg')) is True
        assert len(opens) == 1 and not ff_calls_pil, (opens, ff_calls_pil)
        for sz in ('sm', 'lg'):
            assert media.thumb_path(root, r2, sz, 'jpg').is_file()
            assert media.thumb_path(root, r2, sz, 'webp').is_file()
    print('PASS single-decode thumbnails (1 ffmpeg split / 1 PIL open) & H3_THUMB_AVIF default-off toggle')


def test_state_cache_hit_and_invalidation():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        server.DATA = server.KEYS = root
        server.setup()
        vis_a = 'a' * 64
        vis_b = 'b' * 64
        vdig_a = server.digest(vis_a)
        vdig_b = server.digest(vis_b)
        owner_tok = 'owner-v3-cache-tok'
        with server.db() as c:
            c.execute("INSERT INTO sessions VALUES(?,?)", (server.digest(owner_tok), server.now() + 3600))
            c.execute(
                "INSERT INTO jobs(id,visitor,brief,prompt,shots,seconds,state,progress,message,created,updated,precision,renderer) "
                "VALUES('job-a1',?,'alpha','alpha','[]',10,'done',100,'ok',100,100,'quantized','flow')",
                (vdig_a,),
            )

        http = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=http.serve_forever, daemon=True).start()
        base = f'http://127.0.0.1:{http.server_port}/api/'

        def get_state(qs='', cookie=''):
            req = urllib.request.Request(base + 'state' + qs, headers={'Cookie': cookie})
            with urllib.request.urlopen(req, timeout=10) as resp:
                return json.loads(resp.read())

        try:
            ctx_calls = []
            orig_ctx = fleet.state_context

            def spy_ctx(*a, **kw):
                ctx_calls.append(1)
                return orig_ctx(*a, **kw)

            with patch.object(fleet, 'state_context', side_effect=spy_ctx):
                # 1st call -> cache MISS
                st1 = get_state('?page_size=8', 'h3_vid=' + vis_a)
                assert len(ctx_calls) == 1 and any(j['id'] == 'job-a1' for j in st1['jobs'])

                # 2nd call (full payload, same args) -> STATE_CACHE HIT (0 extra state_context calls)
                st2 = get_state('?page_size=8', 'h3_vid=' + vis_a)
                assert len(ctx_calls) == 1 and st2['etag'] == st1['etag'] and len(st2['jobs']) == len(st1['jobs'])

                # 3rd call (matching etag) -> STATE_CACHE HIT returning unchanged=True (0 extra state_context calls)
                st3 = get_state(f"?page_size=8&etag={st1['etag']}", 'h3_vid=' + vis_a)
                assert len(ctx_calls) == 1 and st3.get('unchanged') is True and st3['etag'] == st1['etag']

                # Scope / visitor isolation: visitor B and owner do NOT receive visitor A's cached state
                st_b = get_state('?page_size=8', 'h3_vid=' + vis_b)
                assert len(ctx_calls) == 2 and st_b['jobs'] == []
                st_own = get_state('?page_size=8', 'h3_sid=' + owner_tok)
                assert len(ctx_calls) == 3 and st_own['role'] == 'owner'

                # Pagination arg isolation: different page_size -> cache miss
                st_p4 = get_state('?page_size=4', 'h3_vid=' + vis_a)
                assert len(ctx_calls) == 4 and st_p4['page_size'] == 4

                # In-process write via rw_db (server.db()) -> bumps write_epoch, immediate invalidation
                with server.db() as c:
                    c.execute(
                        "INSERT INTO jobs(id,visitor,brief,prompt,shots,seconds,state,progress,message,created,updated,precision,renderer) "
                        "VALUES('job-a2',?,'beta','beta','[]',10,'done',100,'ok',200,200,'quantized','flow')",
                        (vdig_a,),
                    )
                st_after_rw = get_state(f"?page_size=8&etag={st1['etag']}", 'h3_vid=' + vis_a)
                assert len(ctx_calls) == 5 and not st_after_rw.get('unchanged')
                assert {j['id'] for j in st_after_rw['jobs']} == {'job-a1', 'job-a2'}

                # Cross-connection write (external sqlite3.connect) -> PRAGMA data_version increments, immediate invalidation
                ext = sqlite3.connect(root / 'studio.sqlite', isolation_level=None)
                ext.execute(
                    "INSERT INTO jobs(id,visitor,brief,prompt,shots,seconds,state,progress,message,created,updated,precision,renderer) "
                    "VALUES('job-a3',?,'gamma','gamma','[]',10,'done',100,'ok',300,300,'quantized','flow')",
                    (vdig_a,),
                )
                ext.close()
                st_after_ext = get_state(f"?page_size=8&etag={st_after_rw['etag']}", 'h3_vid=' + vis_a)
                assert len(ctx_calls) == 6 and not st_after_ext.get('unchanged')
                assert 'job-a3' in {j['id'] for j in st_after_ext['jobs']}

                # Verify cached payload stored in STATE_CACHE is immutable bytes (mutation-proof)
                vals = list(db_runtime.STATE_CACHE._entries.values())
                assert vals and all(isinstance(v[2][2], (bytes, type(None))) for v in vals)
        finally:
            http.shutdown()
            http.server_close()
    print('PASS /api/state STATE_CACHE: hit, scope/pagination isolation, rw_db epoch + external data_version invalidation')


def test_frontend_batch_poll_and_topic_store():
    repo = Path(__file__).resolve().parent
    js_script = f"""
const fs = require('fs');
const vm = require('vm');

// 1. Test storyboard-pipeline.js _pollJobsFreshBatch & single-item fallback
const calls = [];
const jobMap = new Map();
let batchMode = 'full';
const ctx1 = {{
  sbState: {{}},
  findJobById: id => jobMap.get(id) || null,
  isActiveState: st => st === 'planning' || st === 'queued' || st === 'running',
  jobToken: id => 'tok-' + id,
  _cacheOneJob: j => jobMap.set(j.id, j),
  api: async p => {{
    calls.push(p);
    if (p.startsWith('jobs?ids=')) {{
      if (batchMode === 'error') throw new Error('batch down');
      const ids = p.slice(9).split(',').map(decodeURIComponent);
      const ret = batchMode === 'partial' ? ids.slice(0, 1) : ids;
      return {{ jobs: ret.map(id => ({{ id, state: 'done', media_ready: true }})) }};
    }}
    if (p.startsWith('creation/')) {{
      const id = decodeURIComponent(p.slice(9).split('?')[0]);
      return {{ job: {{ id, state: 'done', media_ready: true, via: 'single' }} }};
    }}
    return {{}};
  }},
}};
vm.runInNewContext(fs.readFileSync({str(repo / 'js/storyboard-pipeline.js')!r}, 'utf8'), ctx1);

(async () => {{
  // 1a. 3 active jobs -> 1 batch request, 0 single requests
  const r1 = await ctx1._pollJobsFreshBatch(['j1', 'j2', 'j3']);
  if (calls.length !== 1 || !calls[0].startsWith('jobs?ids=j1,j2,j3')) throw new Error('Expected 1 batch call: ' + JSON.stringify(calls));
  if (r1.length !== 3 || !r1.every(x => x && x.media_ready)) throw new Error('Bad batch result');

  // 1b. Settled cached jobs are skipped (0 network calls)
  calls.length = 0;
  await ctx1._pollJobsFreshBatch(['j1', 'j2']);
  if (calls.length !== 0) throw new Error('Expected 0 calls for settled jobs: ' + JSON.stringify(calls));

  // 1c. Partial response -> falls back ONLY for missing job j5
  calls.length = 0;
  batchMode = 'partial';
  const r2 = await ctx1._pollJobsFreshBatch(['j4', 'j5']);
  if (calls.length !== 2 || calls[0] !== 'jobs?ids=j4,j5' || !calls[1].startsWith('creation/j5?token=tok-j5')) {{
    throw new Error('Bad partial fallback: ' + JSON.stringify(calls));
  }}
  if (r2[1].via !== 'single') throw new Error('Missing fallback job');

  // 1d. Batch error -> falls back to single creation/<id> for all active jobs
  calls.length = 0;
  batchMode = 'error';
  const r3 = await ctx1._pollJobsFreshBatch(['j6', 'j7']);
  if (calls.length !== 3 || !calls[1].startsWith('creation/j6') || !calls[2].startsWith('creation/j7')) {{
    throw new Error('Bad error fallback: ' + JSON.stringify(calls));
  }}
  if (r3.length !== 2 || !r3.every(x => x.via === 'single')) throw new Error('Error fallback result mismatch');

  // 2. Test core.js TopicStore.persist strips base64 thumb in localStorage but preserves full payload in IndexedDB
  const lsData = {{}};
  let idbSaved = null;
  const fakeWindow = {{ matchMedia: () => ({{ matches: false }}) }};
  const ctx2 = {{
    window: fakeWindow,
    navigator: {{ language: 'zh-CN' }},
    document: {{ getElementById: () => null }},
    localStorage: {{
      getItem: k => (k in lsData ? lsData[k] : null),
      setItem: (k, v) => {{ lsData[k] = String(v); }},
    }},
    indexedDB: {{
      open: () => {{
        const req = {{}};
        setTimeout(() => {{
          req.result = {{
            objectStoreNames: {{ contains: () => true }},
            transaction: () => {{
              const tx = {{}};
              tx.objectStore = () => ({{
                put: val => {{ idbSaved = val; setTimeout(() => tx.oncomplete && tx.oncomplete(), 0); }},
                get: () => ({{}}),
              }});
              return tx;
            }},
          }};
          req.onsuccess && req.onsuccess();
        }}, 0);
        return req;
      }},
    }},
  }};
  vm.runInNewContext(fs.readFileSync({str(repo / 'js/core.js')!r}, 'utf8') + '; this.__TopicStore = TopicStore;', ctx2);
  const b64 = 'data:image/jpeg;base64,' + 'A'.repeat(20000);
  const payload = {{
    activeId: 't1',
    topics: [{{
      id: 't1', title: 'demo',
      refs: [{{ id: 'r1', thumb: b64 }}, {{ id: 'r2', thumb: 'api/thumb/abc?size=sm' }}],
    }}],
  }};
  await ctx2.__TopicStore.persist(payload);
  const storedLs = JSON.parse(lsData['frame-room:topics']);
  if (storedLs.topics[0].refs[0].thumb !== '') throw new Error('Base64 thumb was not stripped from localStorage');
  if (storedLs.topics[0].refs[1].thumb !== 'api/thumb/abc?size=sm') throw new Error('URL thumb should be preserved');
  if (!idbSaved || idbSaved.topics[0].refs[0].thumb !== b64) throw new Error('IndexedDB must keep full base64 thumb');
  if (payload.topics[0].refs[0].thumb !== b64) throw new Error('Original payload must not be mutated');
}})().catch(e => {{ console.error(e); process.exit(1); }});
"""
    res = subprocess.run(['node', '-e', js_script], capture_output=True, text=True, timeout=15)
    assert res.returncode == 0, f'Node frontend test failed: stdout={res.stdout} stderr={res.stderr}'
    print('PASS frontend JS: _pollJobsFreshBatch (batch + partial/error fallback) & TopicStore.persist localStorage slimming')


def test_cursor_pagination_and_avif_completion():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        server.DATA = server.KEYS = root
        server.setup()

        clip = root / 'src.mp4'
        _make_clip(clip, size='320x180', fps=24, dur=1.0, audio=True)
        mp4_bytes = clip.read_bytes()
        mp4_sha = hashlib.sha256(mp4_bytes).hexdigest()
        png_p = root / 'src.png'
        _make_png(png_p, size='640x480')
        png_bytes = png_p.read_bytes()
        png_sha = hashlib.sha256(png_bytes).hexdigest()

        # Verify cursor query plans use index search without TEMP B-TREE
        with server.ro_db() as c:
            plan_pc = ' '.join(str(r[3]) for r in c.execute(
                "EXPLAIN QUERY PLAN SELECT rowid,id FROM jobs INDEXED BY idx_jobs_preview_pending "
                "WHERE state='done' AND preview_done=0 AND media_sha IS NOT NULL AND (updated,rowid)<(?,?) "
                "ORDER BY updated DESC, rowid DESC LIMIT 32",
                (500, 10),
            ).fetchall())
            plan_tc = ' '.join(str(r[3]) for r in c.execute(
                "EXPLAIN QUERY PLAN SELECT rowid,id FROM jobs INDEXED BY idx_jobs_thumbs_pending "
                "WHERE state='done' AND thumbs_done=0 AND media_sha IS NOT NULL AND (updated,rowid)<(?,?) "
                "ORDER BY updated DESC, rowid DESC LIMIT 32",
                (500, 10),
            ).fetchall())
            assert 'idx_jobs_preview_pending' in plan_pc and 'TEMP B-TREE' not in plan_pc, plan_pc
            assert 'idx_jobs_thumbs_pending' in plan_tc and 'TEMP B-TREE' not in plan_tc, plan_tc

        # Insert 36 newer skipped preview jobs (cooldown .failed or missing source) + 1 older runnable video
        with server.db() as c:
            c.execute(
                "INSERT INTO jobs(id,state,shots,seconds,precision,media_sha,created,updated,preview_done,thumbs_done) "
                "VALUES('older-runnable-vid','done','[]',1,'quantized',?,10,10,0,0)",
                (mp4_sha,),
            )
            for i in range(36):
                jid = f'skip-pv-{i:03d}'
                c.execute(
                    "INSERT INTO jobs(id,state,shots,seconds,precision,media_sha,created,updated,preview_done,thumbs_done) "
                    "VALUES(?,'done','[]',1,'quantized',?,?,?,0,0)",
                    (jid, mp4_sha, 100 + i, 100 + i),
                )
                if i < 18:
                    media.path(root, jid, False).write_bytes(mp4_bytes)
                    media.preview_path(root, {'id': jid, 'media_sha': mp4_sha}).with_suffix('.failed').touch()
        media.path(root, 'older-runnable-vid', False).write_bytes(mp4_bytes)

        assert media.run_preview_once(root, server.db) is True
        with server.ro_db() as c:
            row = c.execute("SELECT preview_done, thumbs_done FROM jobs WHERE id='older-runnable-vid'").fetchone()
            assert (row['preview_done'], row['thumbs_done']) == (1, 1), dict(row)

        # Insert 36 newer skipped thumb jobs (missing source image) + 1 older runnable image
        with server.db() as c:
            c.execute(
                "INSERT INTO jobs(id,state,shots,seconds,precision,media_sha,created,updated,preview_done,thumbs_done) "
                "VALUES('older-runnable-img','done','[]',0,'image-bf16',?,5,5,1,0)",
                (png_sha,),
            )
            for i in range(36):
                c.execute(
                    "INSERT INTO jobs(id,state,shots,seconds,precision,media_sha,created,updated,preview_done,thumbs_done) "
                    "VALUES(?,'done','[]',0,'image-bf16',?,?,?,1,0)",
                    (f'skip-th-{i:03d}', png_sha, 200 + i, 200 + i),
                )
        media.path(root, 'older-runnable-img', True).write_bytes(png_bytes)

        assert media.run_thumbs_once(root, server.db) is True
        with server.ro_db() as c:
            row = c.execute("SELECT thumbs_done FROM jobs WHERE id='older-runnable-img'").fetchone()
            assert row['thumbs_done'] == 1, dict(row)

        # H3_THUMB_AVIF=1 with failing AVIF encoder must NOT mark thumbs_done=1 for video or image
        with server.db() as c:
            c.execute("DELETE FROM jobs")
            c.execute(
                "INSERT INTO jobs(id,state,shots,seconds,precision,media_sha,created,updated,preview_done,thumbs_done) "
                "VALUES('avif-fail-img','done','[]',0,'image-bf16',?,300,300,1,0)",
                (png_sha,),
            )
            c.execute(
                "INSERT INTO jobs(id,state,shots,seconds,precision,media_sha,created,updated,preview_done,thumbs_done) "
                "VALUES('avif-fail-vid','done','[]',1,'quantized',?,299,299,1,0)",
                (mp4_sha,),
            )
        media.path(root, 'avif-fail-img', True).write_bytes(png_bytes)
        media.path(root, 'avif-fail-vid', False).write_bytes(mp4_bytes)
        media.preview_path(root, {'id': 'avif-fail-vid', 'media_sha': mp4_sha}).write_bytes(mp4_bytes)

        orig_run = media.subprocess.run

        def fail_avif(cmd, *a, **kw):
            if isinstance(cmd, (list, tuple)) and 'libsvtav1' in cmd:
                raise subprocess.CalledProcessError(1, cmd, b'', b'simulated avif failure')
            return orig_run(cmd, *a, **kw)

        with patch.dict(os.environ, {'H3_THUMB_AVIF': '1'}), \
             patch.object(media.subprocess, 'run', side_effect=fail_avif):
            assert media.run_thumbs_once(root, server.db) is True
            assert media.run_thumbs_once(root, server.db) is True
        with server.ro_db() as c:
            for jid in ('avif-fail-img', 'avif-fail-vid'):
                row = c.execute('SELECT thumbs_done FROM jobs WHERE id=?', (jid,)).fetchone()
                assert row['thumbs_done'] == 0, (jid, dict(row))
        assert media.thumb_path(root, {'id': 'avif-fail-img', 'media_sha': png_sha}, 'sm', 'jpg').is_file()
        assert not media.thumb_path(root, {'id': 'avif-fail-img', 'media_sha': png_sha}, 'sm', 'avif').exists()
        assert media.thumb_path(root, {'id': 'avif-fail-vid', 'media_sha': mp4_sha}, 'sm', 'jpg').is_file()
        assert not media.thumb_path(root, {'id': 'avif-fail-vid', 'media_sha': mp4_sha}, 'sm', 'avif').exists()
    print('PASS cursor pagination (>=36 skipped rows, no starvation) & H3_THUMB_AVIF=1 failure completion guard')


def test_ro_db_release_before_send_continuation_keys_and_cache_ver():
    import contextlib
    import studio_query

    repo = Path(__file__).resolve().parent
    idx_html = (repo / 'index.html').read_text(encoding='utf-8')
    tree_js = (repo / 'js/explore-tree.js').read_text(encoding='utf-8')
    import re as _re
    assert _re.search(r'js/core\.js\?v=clean(8[3-9]|9\d|\d{3,})', idx_html), 'index.html must bump core.js cache version >= clean83'
    assert _re.search(r'js/explore-tree\.js\?v=clean(8[3-9]|9\d|\d{3,})', idx_html), 'index.html must bump explore-tree.js cache version >= clean83'
    assert _re.search(r'js/storyboard-pipeline\.js\?v=clean(8[3-9]|9\d|\d{3,})', tree_js), 'explore-tree.js must bump storyboard-pipeline.js cache version >= clean83'

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        data_dir = root / 'data'
        keys_dir = root / 'keys'
        data_dir.mkdir()
        keys_dir.mkdir()
        server.DATA = data_dir
        server.KEYS = keys_dir
        server.setup()
        (keys_dir / 'gcs-bucket').write_text('cont-keys-bucket')
        _fake_sa(keys_dir / 'gcs-sa.json')
        gcs_store._KEY_CACHE.update(path=None, mtime=None, email=None, key=None)

        vis = 'c' * 64
        vdig = server.digest(vis)
        prior_id = 'prior-gcs-only-00000000000000001'
        with server.db() as c:
            c.execute(
                "INSERT INTO jobs(id,visitor,brief,prompt,shots,seconds,state,progress,message,created,updated,precision,renderer,result) "
                "VALUES(?,?,'orig','orig','[]',10,'done',100,'ok',100,100,'quantized','flow',?)",
                (prior_id, vdig, 'gcs://cont-keys-bucket/media/' + ('a' * 64) + '.mp4'),
            )
            c.execute(
                "INSERT INTO topics(id,visitor,data,updated) VALUES('topic01',?,?,100)",
                (vdig, json.dumps({'id': 'topic01', 'title': 'Demo', 'directions': []})),
            )

        # Verify ro_db is NEVER held while Handler.send() executes across all studio_query paths
        in_ro = [0]
        send_states = []
        orig_ro = server.ro_db
        orig_send = server.Handler.send

        @contextlib.contextmanager
        def tracked_ro():
            in_ro[0] += 1
            try:
                with orig_ro() as c:
                    yield c
            finally:
                in_ro[0] -= 1

        def tracked_send(self_h, *a, **kw):
            send_states.append((self_h.path, in_ro[0]))
            return orig_send(self_h, *a, **kw)

        http = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=http.serve_forever, daemon=True).start()
        base = f'http://127.0.0.1:{http.server_port}'
        try:
            with patch.object(server, 'ro_db', tracked_ro), patch.object(server.Handler, 'send', tracked_send):
                def _get(path, cookie=''):
                    req = urllib.request.Request(base + path, headers={'Cookie': cookie} if cookie else {})
                    with urllib.request.urlopen(req, timeout=10) as resp:
                        return json.loads(resp.read())

                # Guest without cookie (Problem early branch)
                _get('/api/state')
                # Cold miss + cache hit + unchanged cache hit + fingerprint unchanged
                st1 = _get('/api/state?page_size=8', 'h3_vid=' + vis)
                _get('/api/state?page_size=8', 'h3_vid=' + vis)
                _get(f"/api/state?page_size=8&etag={st1['etag']}", 'h3_vid=' + vis)
                db_runtime.STATE_CACHE._entries.clear()
                _get(f"/api/state?page_size=8&etag={st1['etag']}", 'h3_vid=' + vis)
                # handle_jobs_query: empty/invalid ids, valid ids, paginated query
                _get('/api/jobs?ids=!!!', 'h3_vid=' + vis)
                _get(f'/api/jobs?ids={prior_id}', 'h3_vid=' + vis)
                _get('/api/jobs?kind=video&filter=all', 'h3_vid=' + vis)
                # handle_topic_get
                _get('/api/topics/topic01', 'h3_vid=' + vis)

            assert len(send_states) >= 8 and all(depth == 0 for _, depth in send_states), send_states

            # Verify /api/create continuation passes KEYS to media.ready(DATA, prior, KEYS)
            # Notice DATA != KEYS and prior has NO local file (only gcs:// URI enabled via KEYS)!
            assert media.ready(data_dir, {'id': prior_id, 'state': 'done', 'media_sha': None, 'result': 'gcs://cont-keys-bucket/media/' + ('a' * 64) + '.mp4'}, None) is False
            body = json.dumps({
                'kind': 'video', 'prompt': 'continue shot', 'seconds': 10,
                'parent': prior_id, 'request_id': 'cont-keys-req-00000001',
            }).encode()
            req = urllib.request.Request(
                base + '/api/create', data=body, method='POST',
                headers={'Origin': server.ORIGIN, 'Cookie': 'h3_vid=' + vis, 'Content-Type': 'application/json', 'X-Real-IP': '10.0.0.5'},
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                assert resp.status == 200
                created = json.loads(resp.read())['job']
                assert created['parent'] == prior_id and created['total_seconds'] == 20
        finally:
            http.shutdown()
            http.server_close()
    print('PASS studio_query ro_db release before h.send, /api/create continuation KEYS, and static ?v=clean83')


if __name__ == '__main__':
    test_stitch_lossless_and_fallback()
    test_indexed_previews_and_evicted_gcs_skip()
    test_evict_local_cache_webp_avif_and_gcs_sync()
    test_single_decode_thumbs_and_avif_toggle()
    test_state_cache_hit_and_invalidation()
    test_frontend_batch_poll_and_topic_store()
    test_cursor_pagination_and_avif_completion()
    test_ro_db_release_before_send_continuation_keys_and_cache_ver()
    print('ALL PERF V3 SERVER CHECKS PASSED')
