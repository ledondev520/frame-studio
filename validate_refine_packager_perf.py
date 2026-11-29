"""Regression tests for Audit-B perf, concurrency & reliability fixes across packager, refine, refine_gpu, and install.sh."""
import base64
import hashlib
import io
import json
import os
import secrets
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import time
import zlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import db_runtime
import media
import packager
import refine
import refine_gpu_remote
import refine_gpu_service
import server


def make_png(w=64, h=64):
    raw = b"".join(b"\x00" + b"\x40\x80\xc0" * w for _ in range(h))
    ck = lambda k, b: struct.pack(">I", len(b)) + k + b + struct.pack(">I", zlib.crc32(k + b) & 0xFFFFFFFF)
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + ck(b"IHDR", ihdr) + ck(b"IDAT", zlib.compress(raw)) + ck(b"IEND", b"")


def _test_packager():
    with tempfile.TemporaryDirectory(prefix="feimu-pkg-perf-") as td:
        root = Path(td)
        keys, data = root / "keys", root / "data"
        keys.mkdir(); data.mkdir()
        (keys / "packager-url").write_text("http://127.0.0.1:1\n")
        (keys / "packager-token").write_text("tok-test\n")
        server.DATA, server.KEYS = data, keys
        server.setup()

        now = int(time.time())
        vis_tok, adm_tok = secrets.token_hex(32), secrets.token_urlsafe(24)
        vis_dig = server.digest(vis_tok)
        sample_mp4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64
        media.path(data, "src001", False).write_bytes(sample_mp4)
        sha = hashlib.sha256(sample_mp4).hexdigest()

        with server.db() as c:
            c.execute("INSERT INTO sessions(digest,expiry) VALUES(?,?)", (server.digest(adm_tok), now + 3600))
            c.execute(
                "INSERT INTO jobs(id,request,prompt,shots,seconds,state,progress,message,created,updated,visitor,precision,renderer,media_sha,brief) "
                "VALUES('src001','req-src001','test','[]',10,'done',100,'ok',?,?,?,'quantized','flow',?,'test')",
                (now, now, vis_dig, sha),
            )
            for pid, st, cr, up in (
                ("pk-aaaaaaaaaaaaaaaa", "running", now, now - 3),
                ("pk-bbbbbbbbbbbbbbbb", "running", now - 30, now - 20),
                ("pk-cccccccccccccccc", "done", now - 60, now - 50),
            ):
                c.execute(
                    "INSERT INTO pack_jobs(id,visitor,source_job_id,title,voice,four_k,save_to_drive,state,stage,stage_label,progress,created,updated,remote_id) "
                    "VALUES(?,?,'src001','t','auto',0,0,?,?,'ok',40,?,?,?)",
                    (pid, vis_dig, st, st, cr, up, pid),
                )

        # 1. Partial & created indexes exist and SQLite query planner uses them
        with server.ro_db() as rc:
            idx = {r[0] for r in rc.execute("SELECT name FROM sqlite_master WHERE type='index'")}
            assert "pack_jobs_active" in idx and "pack_jobs_created" in idx, idx
            qp_act = " ".join(r[3] for r in rc.execute(
                "EXPLAIN QUERY PLAN SELECT id FROM pack_jobs WHERE state IN ('queued','running') ORDER BY created DESC LIMIT 64"
            ))
            qp_adm = " ".join(r[3] for r in rc.execute("EXPLAIN QUERY PLAN SELECT * FROM pack_jobs ORDER BY created DESC LIMIT 50"))
            qp_vis = " ".join(r[3] for r in rc.execute(
                "EXPLAIN QUERY PLAN SELECT * FROM pack_jobs WHERE visitor=? ORDER BY created DESC LIMIT 50", (vis_dig,)
            ))
            assert "pack_jobs_active" in qp_act and "pack_jobs_created" in qp_adm and "pack_jobs_owner" in qp_vis, (qp_act, qp_adm, qp_vis)

        # 2. Bounded module-level executors
        assert packager._DISPATCH_POOL._max_workers == 4 and packager._SYNC_POOL._max_workers == 4

        # 3. Lock-free unauthenticated /list h.send + all 5 pure reads avoid BEGIN IMMEDIATE
        rw_calls, ro_active, sent_in_ro = [], [False], []
        orig_ro_ctx = db_runtime.ro_ctx

        def tracked_ro(d, fallback):
            cm = orig_ro_ctx(d, fallback)
            class _Wrap:
                def __enter__(self):
                    ro_active[0] = True
                    c = cm.__enter__()
                    assert c.execute("PRAGMA query_only").fetchone()[0] == 1
                    return c
                def __exit__(self, *a):
                    try: return cm.__exit__(*a)
                    finally: ro_active[0] = False
            return _Wrap()

        def fail_if_rw():
            rw_calls.append(1)
            return server.db()

        class FakeHandler:
            def __init__(self, cmd="GET", cookie="", headers=None, body=b""):
                self.command, self.headers = cmd, dict(headers or {})
                if cookie: self.headers["Cookie"] = cookie
                self.client_address, self.rfile, self.wfile, self.sent = ("127.0.0.1", 9999), io.BytesIO(body), io.BytesIO(), []
            def session(self, _c):
                if f"h3_sid={adm_tok}" in self.headers.get("Cookie", ""): return server.digest(adm_tok)
                raise RuntimeError("no session")
            def visitor(self, c):
                try: self.session(c); return None
                except Exception: pass
                if f"h3_vid={vis_tok}" in self.headers.get("Cookie", ""): return vis_dig
                raise RuntimeError("no visitor")
            def send(self, code, payload, hdr=None):
                sent_in_ro.append(ro_active[0]); self.sent.append((code, payload, hdr)); return (code, payload)

        def call_pkg(h, path, qs=None, db_fn=fail_if_rw):
            return packager.handle_http(
                h, path, qs or {}, db_fn, data, keys, lambda c, m: (_ for _ in ()).throw(RuntimeError(f"HTTP {c}: {m}")),
                lambda *a: None, lambda _o: True, lambda _j, _t: False, lambda _j: "tok",
                "https://withkeya.com", "/h3-studio", "https://withkeya.com", server.digest,
            )

        with patch.object(db_runtime, "ro_ctx", side_effect=tracked_ro):
            h1 = FakeHandler()
            call_pkg(h1, "/api/packager/status")
            assert h1.sent[-1][0] == 200 and not rw_calls

            h2 = FakeHandler()
            call_pkg(h2, "/api/packager/list")
            assert h2.sent[-1][0] == 200 and h2.sent[-1][1]["items"] == []
            assert sent_in_ro[-1] is False and not rw_calls

            h3 = FakeHandler(cookie=f"h3_vid={vis_tok}")
            call_pkg(h3, "/api/packager/list")
            h4 = FakeHandler(cookie=f"h3_sid={adm_tok}")
            call_pkg(h4, "/api/packager/list", {"source_job_id": ["src001"]})
            assert len(h3.sent[-1][1]["items"]) == 3 and len(h4.sent[-1][1]["items"]) == 3 and not rw_calls

            packager.SYNC_WAKE.clear()
            svc_calls = []
            with patch.object(packager, "_svc_json", side_effect=lambda *a, **k: (svc_calls.append(a), (200, {}))[1]):
                h5 = FakeHandler(cookie=f"h3_vid={vis_tok}")
                call_pkg(h5, "/api/packager/job/pk-aaaaaaaaaaaaaaaa")
                assert h5.sent[-1][0] == 200 and packager.SYNC_WAKE.is_set() and not svc_calls and not rw_calls
                h6 = FakeHandler(cookie=f"h3_vid={vis_tok}")
                call_pkg(h6, "/api/packager/job/pk-bbbbbbbbbbbbbbbb", db_fn=server.db)
                assert len(svc_calls) == 1

            with patch.object(packager, "_proxy_video", return_value="proxied"):
                h7 = FakeHandler(cookie=f"h3_vid={vis_tok}")
                assert call_pkg(h7, "/api/packager/media/pk-cccccccccccccccc") == "proxied" and not rw_calls

            map_used, orig_map = [], packager._SYNC_POOL.map
            with patch.object(packager, "_svc_json", return_value=(503, {})), \
                 patch.object(packager._SYNC_POOL, "map", side_effect=lambda fn, xs: (map_used.append(len(xs)), orig_map(fn, xs))[1]):
                assert packager.sync_active_once(fail_if_rw, keys, data=data) is True
                assert not rw_calls and map_used == [2]

        submitted = []
        body_sub = json.dumps({"source_job_id": "src001", "auto_plan": True}).encode()
        h_sub = FakeHandler(
            cmd="POST", cookie=f"h3_vid={vis_tok}",
            headers={"Origin": "https://withkeya.com", "Content-Type": "application/json", "Content-Length": str(len(body_sub))},
            body=body_sub,
        )
        with patch.object(packager._DISPATCH_POOL, "submit", side_effect=lambda *a, **k: submitted.append(a)), \
             patch.object(threading, "Thread", side_effect=AssertionError("must not spawn raw Thread")):
            call_pkg(h_sub, "/api/packager/submit", db_fn=server.db)
        assert h_sub.sent[-1][0] == 200 and len(submitted) == 1
        print("PASS packager perf: lock-free h.send, 5 ro_ctx paths, partial index, bounded executors, non-blocking /job")


def _test_refine():
    with tempfile.TemporaryDirectory(prefix="feimu-ref-perf-") as td:
        root = Path(td)
        acct = root / "acct"; acct.mkdir()
        sqlite3.connect(acct / "gflow.db").close()
        closed, orig_connect = [], sqlite3.connect

        class TrackedConn:
            def __init__(self, inner): self._inner = inner
            def execute(self, *a, **k): return self._inner.execute(*a, **k)
            def close(self): closed.append(True); return self._inner.close()

        with patch.object(refine.sqlite3, "connect", side_effect=lambda *a, **k: TrackedConn(orig_connect(*a, **k))):
            assert refine.find_flow_assets("job123", [("p1", str(acct))]) == []
        assert closed == [True], "sqlite3 connection leaked on exception"

        (root / "media").mkdir()
        big_png = media.path(root, "bigimg", True)
        subprocess.run(
            ["ffmpeg", "-y", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=2400x1600:rate=1:duration=1", "-frames:v", "1", str(big_png)],
            check=True,
        )
        assert refine._image_dims(big_png) == (2400, 1600)

        slots_hit, orig_slots, orig_read = [], media.FFMPEG_SLOTS, Path.read_bytes
        class TrackSlots:
            def __enter__(self): slots_hit.append("enter"); return orig_slots.__enter__()
            def __exit__(self, *a): slots_hit.append("exit"); return orig_slots.__exit__(*a)

        def forbid_big_read(self):
            if self == big_png: raise AssertionError("read_bytes() must NOT run on oversized image")
            return orig_read(self)

        with patch.object(media, "FFMPEG_SLOTS", TrackSlots()), patch.object(Path, "read_bytes", forbid_big_read):
            part = refine._extract_source_frame_part({"id": "bigimg", "precision": "image-bf16"}, root)
        assert part and part["inlineData"]["mimeType"] == "image/jpeg"
        jpg_tmp = root / "check.jpg"; jpg_tmp.write_bytes(base64.b64decode(part["inlineData"]["data"]))
        dw, dh = refine._image_dims(jpg_tmp)
        assert 0 < dw <= 1024 and 0 < dh <= 1024 and slots_hit == ["enter", "exit"], (dw, dh, slots_hit)

        huge_fake = root / "huge.png"; huge_fake.write_bytes(make_png(64, 64))
        with patch.object(Path, "stat", return_value=SimpleNamespace(st_size=16 * 1024 * 1024)), \
             patch.object(Path, "read_bytes", side_effect=AssertionError("must not read >12 MiB")), \
             patch.object(refine, "_downscale_jpeg", return_value=b"\xff\xd8\xff" + b"\x00" * 400) as m_ds:
            p2 = refine._image_inline_part(huge_fake, 12 * 1024 * 1024)
        assert p2 and p2["inlineData"]["mimeType"] == "image/jpeg" and m_ds.call_count == 1

        vid = media.path(root, "vid1", False)
        subprocess.run(
            ["ffmpeg", "-y", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=320x180:rate=10:duration=2",
             "-c:v", "libx264", "-pix_fmt", "yuv420p", str(vid)],
            check=True,
        )
        slots_hit.clear()
        with patch.object(media, "FFMPEG_SLOTS", TrackSlots()):
            vpart = refine._extract_source_frame_part({"id": "vid1", "precision": "quantized"}, root)
        assert vpart and vpart["inlineData"]["mimeType"] == "image/jpeg" and slots_hit == ["enter", "exit"]
        print("PASS refine perf: closing() FD safety, stat-before-read downscale <=1024px, FFMPEG_SLOTS guard")


def _test_refine_gpu_service():
    with tempfile.TemporaryDirectory(prefix="feimu-rfsvc-perf-") as td:
        root = Path(td)
        server.DATA = server.KEYS = root
        server.setup()
        refine_gpu_service.DATA = refine_gpu_service.KEYS = root
        refine_gpu_service.DB = root / "studio.sqlite"
        refine_gpu_service.STATE_DIR = root / "state"; refine_gpu_service.STATE_DIR.mkdir()

        # 1. Idle claim_next_job executes ZERO rw_db / BEGIN IMMEDIATE write locks
        with patch.object(refine_gpu_service, "db", side_effect=AssertionError("idle claim must not open rw_db")):
            assert refine_gpu_service.claim_next_job() is None

        # 2. WakeChannel wakes immediately on notify_wake(DATA, 'refine_gpu')
        with db_runtime.WakeChannel(db_runtime.wake_socket_path(root, "refine_gpu")) as ch:
            t0 = time.monotonic()
            threading.Timer(0.05, lambda: db_runtime.notify_wake(root, "refine_gpu")).start()
            assert ch.wait(5.0) is True and (time.monotonic() - t0) < 1.0

        # 3. Streaming download: /files/content primary + /api/contents streaming base64 fallback
        raw_payload = make_png(48, 48)
        b64_json = json.dumps({"name": "out.png", "format": "base64", "content": base64.b64encode(raw_payload).decode()}).encode()

        class FakeResp:
            def __init__(self, status, chunks, headers=None):
                self.status_code, self._chunks, self.headers = status, chunks, headers or {}
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def iter_content(self, _n): yield from self._chunks
            def raise_for_status(self):
                if self.status_code >= 400: raise RuntimeError(f"HTTP {self.status_code}")
            def json(self): raise AssertionError("must not call .json() on large base64 download")

        class FakeSess:
            def __init__(self, raw_status): self.raw_status, self.urls = raw_status, []
            def get(self, url, **kw):
                self.urls.append(url)
                if "/files/content/" in url:
                    return FakeResp(self.raw_status, [raw_payload[:30], raw_payload[30:]], {"Content-Type": "image/png"})
                return FakeResp(200, [b64_json[i:i + 37] for i in range(0, len(b64_json), 37)], {"Content-Type": "application/json"})

        out1, out2 = root / "dl_raw.png", root / "dl_b64.png"
        s1, s2 = FakeSess(200), FakeSess(404)
        refine_gpu_service._download_runtime_file(s1, "https://rt.example", {}, "out_1.png", out1)
        refine_gpu_service._download_runtime_file(s2, "https://rt.example", {}, "out_2.png", out2)
        assert out1.read_bytes() == raw_payload and len(s1.urls) == 1
        assert out2.read_bytes() == raw_payload and len(s2.urls) == 2

        # 4. Prepare source image + jobs for timeout release, throttled heartbeat & cancel release
        t = int(time.time())
        src_png = make_png(64, 64)
        media.path(root, "srcimg", True).write_bytes(src_png)
        with server.db() as c:
            c.execute(
                "INSERT INTO jobs(id,request,prompt,shots,seconds,state,progress,message,created,updated,precision,renderer,media_sha) "
                "VALUES('srcimg','req-s','p','[]',0,'done',100,'ok',?,?,'image-bf16','flow',?)",
                (t, t, hashlib.sha256(src_png).hexdigest()),
            )

        def insert_rf_job(jid):
            with server.db() as c:
                c.execute(
                    "INSERT INTO jobs(id,request,prompt,shots,seconds,state,progress,message,created,updated,precision,renderer,quality) "
                    "VALUES(?,?,?,?,'0','queued',0,'wait',?,?,'image-bf16','refine_gpu','refine_4k')",
                    (jid, "req-" + jid, "p", json.dumps([{"refine_source": "srcimg", "target_res": "4k"}]), t, t),
                )
            return refine_gpu_service.claim_next_job()

        assert "超时" in refine_gpu_service.ERROR_RESET_TOKENS
        fake_machine = SimpleNamespace(endpoint="runtimes/rf-1111111111111111", accelerator=SimpleNamespace(value="L4"))
        fake_st = SimpleNamespace(url="https://rt.example", token="tok")
        fake_rf_mod = SimpleNamespace(RuntimeFiles=lambda _st: SimpleNamespace(upload=lambda *_a: None))

        j_to = insert_rf_job("rftimeout1")
        pool = refine_gpu_service.ColabRefinePool()
        pool.cache["endpoint"] = fake_machine.endpoint
        rel_to = []
        with patch.object(pool, "ensure_runtime", return_value=(fake_machine, fake_st, fake_rf_mod)), \
             patch.object(pool, "_upload_remote_script"), patch.object(pool, "_launch_remote"), \
             patch.object(pool, "release", side_effect=lambda r="idle": (rel_to.append(r), pool.cache.pop("endpoint", None))), \
             patch.object(refine_gpu_service.gcs_store, "enabled", return_value=False), \
             patch.object(refine_gpu_service, "MAX_JOB_SEC", -1), patch.object(refine_gpu_service.time, "sleep"):
            pool.run_job(j_to)
        assert rel_to == ["error-reset"], rel_to

        j_cn = insert_rf_job("rfcancel1")
        pool2 = refine_gpu_service.ColabRefinePool()
        pool2.cache["endpoint"] = "runtimes/rf-2222222222222222"
        rel_cn, upd_calls, poll_n = [], [], [0]
        orig_upd = refine_gpu_service.update_job_progress

        class PollSess:
            def get(self, url, **kw):
                poll_n[0] += 1
                if poll_n[0] == 4:
                    with server.db() as c:
                        c.execute("UPDATE jobs SET state='cancelled' WHERE id=?", (j_cn["id"],))
                body = {"content": json.dumps({"state": "running", "pct": 33, "msg": "GPU 4K 精修中"})}
                return SimpleNamespace(status_code=200, raise_for_status=lambda: None, json=lambda: body)
            def delete(self, *a, **k): return SimpleNamespace(status_code=204)
            def close(self): pass

        pool2._http = PollSess()
        with patch.object(pool2, "ensure_runtime", return_value=(fake_machine, fake_st, fake_rf_mod)), \
             patch.object(pool2, "_upload_remote_script"), patch.object(pool2, "_launch_remote"), \
             patch.object(pool2, "release", side_effect=lambda r="idle": (rel_cn.append(r), pool2.cache.pop("endpoint", None))), \
             patch.object(refine_gpu_service, "update_job_progress", side_effect=lambda j, l, p, m: (upd_calls.append((p, m)), orig_upd(j, l, p, m))[1]), \
             patch.object(refine_gpu_service.gcs_store, "enabled", return_value=False), \
             patch.object(refine_gpu_service.time, "sleep"):
            pool2.run_job(j_cn)
        assert sum(1 for p, _ in upd_calls if p == 33) == 1 and rel_cn == ["cancelled"], (upd_calls, rel_cn)

        closed_n = [0]
        pool2._http = SimpleNamespace(close=lambda: closed_n.__setitem__(0, closed_n[0] + 1))
        pool2._auth_sess = SimpleNamespace(close=lambda: closed_n.__setitem__(0, closed_n[0] + 1))
        pool2.close()
        assert closed_n[0] == 2 and pool2._http is None and pool2._auth_sess is None
        print("PASS refine_gpu_service perf: 0 idle rw locks, WakeChannel, O(1) stream download, throttled heartbeat, timeout+cancel release")


def _test_refine_gpu_remote():
    assert os.environ.get("PYTORCH_CUDA_ALLOC_CONF") == "expandable_segments:True"
    src = (ROOT / "refine_gpu_remote.py").read_text(encoding="utf-8")
    assert src.index("expandable_segments:True") < src.index("import torch")
    assert "urlretrieve" not in src and "memoryview(out_u8)" in src and "out_u8.tobytes()" not in src
    assert "del patch" in src and "del x" in src and "del y" in src

    job_cfg = {"model_2k": "span_2x", "model_4k": "span_4x", "model_img": "nomos8k_sc"}
    assert refine_gpu_remote.select_model_key(1920, 1080, 3840, 2160, "4k", False, job_cfg) == "span_2x"
    assert refine_gpu_remote.select_model_key(1080, 1920, 2160, 3840, "4k", False, job_cfg) == "span_2x"
    assert refine_gpu_remote.select_model_key(1280, 720, 2560, 1440, "2k", False, job_cfg) == "span_2x"
    assert refine_gpu_remote.select_model_key(1280, 720, 3840, 2160, "4k", False, job_cfg) == "span_4x"
    assert refine_gpu_remote.select_model_key(1024, 1024, 4096, 4096, "4k", True, job_cfg) == "nomos8k_sc"

    with tempfile.TemporaryDirectory(prefix="feimu-rem-perf-") as td:
        d = Path(td)
        dec_err, enc_err = d / "dec.err", d / "enc.err"
        dec_err.write_text("Invalid NAL unit size\n"); enc_err.write_text("")
        for rc, partial, want in ((1, False, "ffmpeg decode failed (1)"), (0, True, "truncated")):
            try:
                refine_gpu_remote.verify_ffmpeg_result(SimpleNamespace(returncode=rc), SimpleNamespace(returncode=0), 5, 50, partial, dec_err, enc_err)
                raise AssertionError(f"expected error containing {want}")
            except RuntimeError as exc:
                assert want in str(exc), str(exc)

        class BrokenClose:
            def close(self): raise BrokenPipeError("broken pipe")

        hung = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        fake_enc = SimpleNamespace(stdin=BrokenClose(), stderr=None, poll=lambda: 0, wait=lambda timeout=None: 0)
        refine_gpu_remote.teardown_ffmpeg_pair(hung, fake_enc, had_error=True)
        assert hung.poll() is not None, "hung child process must be reaped"

        f_in, f_out, f_job = d / "in_j99.mp4", d / "out_j99.mp4", d / "job_j99.json"
        for fp in (f_in, f_out, f_job): fp.write_bytes(b"x")
        refine_gpu_remote.cleanup_job_files("j99", str(f_in), str(f_out), str(f_job), clean_out=False, content_dir=d)
        assert not f_in.exists() and not f_job.exists() and f_out.exists()
        refine_gpu_remote.cleanup_job_files("j99", clean_out=True, content_dir=d)
        assert not f_out.exists()

    inst = (ROOT / "deploy" / "install.sh").read_text(encoding="utf-8")
    assert "jiter" in inst and "orjson" in inst and "--break-system-packages" in inst and "|| true" in inst
    print("PASS refine_gpu_remote + install.sh perf: expandable_segments, span_2x 1080p->4K, dec rc/truncation, BrokenPipe/zombie teardown, cleanup")


def run():
    _test_packager()
    _test_refine()
    _test_refine_gpu_service()
    _test_refine_gpu_remote()
    print("PASS validate_refine_packager_perf: all Audit-B perf, concurrency & reliability checks verified")


if __name__ == "__main__":
    run()
