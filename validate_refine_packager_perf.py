"""Regression tests for Audit-B perf, concurrency & reliability fixes across packager, refine, refine_gpu, and install.sh."""
import base64, hashlib, io, json, os, secrets, signal, sqlite3, struct, subprocess, sys, tempfile, threading, time, zlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import db_runtime, media, packager, refine, refine_gpu_remote, refine_gpu_service, server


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
                "https://studio.withkeya.com", "", "https://studio.withkeya.com", server.digest,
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
            headers={"Origin": "https://studio.withkeya.com", "Content-Type": "application/json", "Content-Length": str(len(body_sub))},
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


def _test_refine_v3_remote():
    # 1. CUDA benchmark + Spandrel channels_last (must call inner model.model.to, NEVER outer model.to)
    class FakeTorch:
        channels_last = "CHANNELS_LAST_FMT"
        class OutOfMemoryError(RuntimeError):
            pass
        class _Cuda:
            def __init__(self, oom_cls):
                self.OutOfMemoryError = oom_cls
                self.empty_calls = 0
            def is_available(self): return True
            def empty_cache(self): self.empty_calls += 1
        class _Cudnn:
            benchmark = False
        class _Backends:
            def __init__(self): self.cudnn = FakeTorch._Cudnn()
        def __init__(self):
            self.cuda = FakeTorch._Cuda(FakeTorch.OutOfMemoryError)
            self.backends = FakeTorch._Backends()
        def inference_mode(self):
            import contextlib
            return contextlib.nullcontext()
        def empty(self, shape, device=None, dtype=None):
            return FakeTensor(shape, device=device, dtype=dtype)

    class FakeTensor:
        def __init__(self, shape, fill=0.5, device="cuda", dtype="fp16", fmt="contiguous"):
            self.shape, self.device, self.dtype, self.fmt = tuple(shape), device, dtype, fmt
            b, c, h, w = self.shape
            self.data = [[[[fill for _ in range(w)] for _ in range(h)] for _ in range(c)] for _ in range(b)]
        def to(self, *a, **kw):
            return FakeTensor(self.shape, device=self.device, dtype=self.dtype, fmt=kw.get("memory_format", self.fmt))
        def clamp_(self, lo, hi):
            return self
        def __getitem__(self, key):
            _, _, ys, xs = key
            b, c, h, w = self.shape
            y0, y1 = ys.start or 0, h if ys.stop is None else ys.stop
            x0, x1 = xs.start or 0, w if xs.stop is None else xs.stop
            out = FakeTensor((b, c, y1 - y0, x1 - x0), device=self.device, dtype=self.dtype, fmt=self.fmt)
            out.data = [[[[self.data[bi][ci][yi][xi] for xi in range(x0, x1)] for yi in range(y0, y1)] for ci in range(c)] for bi in range(b)]
            return out
        def __setitem__(self, key, val):
            _, _, ys, xs = key
            b, c, h, w = self.shape
            y0, y1 = ys.start or 0, h if ys.stop is None else ys.stop
            x0, x1 = xs.start or 0, w if xs.stop is None else xs.stop
            for bi in range(b):
                for ci in range(c):
                    for yi in range(y1 - y0):
                        for xi in range(x1 - x0):
                            self.data[bi][ci][y0 + yi][x0 + xi] = val.data[bi][ci][yi][xi]

    ft = FakeTorch()
    assert refine_gpu_remote.configure_cuda_perf(ft) is True and ft.backends.cudnn.benchmark is True

    inner_formats = []
    class FakeInnerModule:
        def to(self, *a, **kw):
            inner_formats.append(kw.get("memory_format"))
            return self

    class FakeSpandrelDescriptor:
        scale = 2
        def __init__(self):
            self.model = FakeInnerModule()
            self.seen_calls = []
        def to(self, *a, **kw):
            raise TypeError("ImageModelDescriptor.to does not accept memory_format")
        def __call__(self, x):
            self.seen_calls.append((x.shape, x.fmt))
            b, c, h, w = x.shape
            if h == 16 and w == 16:
                raise ft.cuda.OutOfMemoryError("simulated OOM on full frame")
            return FakeTensor((b, c, h * self.scale, w * self.scale), fill=0.75, device=x.device, dtype=x.dtype, fmt=x.fmt)

    desc = FakeSpandrelDescriptor()
    assert refine_gpu_remote.enable_channels_last(desc, torch_mod=ft) is True
    assert inner_formats == ["CHANNELS_LAST_FMT"], inner_formats

    # 2. Untiled eligibility + OOM auto-fallback to infer_tiled for current and subsequent frames
    assert refine_gpu_remote.should_use_untiled(2, 1920, 1080, env={}) is True
    assert refine_gpu_remote.should_use_untiled(2, 1920, 1080, env={"H3_REFINE_UNTILED": "0"}) is False
    assert refine_gpu_remote.should_use_untiled(4, 1920, 1080, env={}) is False
    assert refine_gpu_remote.should_use_untiled(2, 2560, 1440, env={}) is False

    infer = refine_gpu_remote.FrameInferer(desc, tile=8, pad=2, untiled=True, use_channels_last=True, torch_mod=ft)
    out1 = infer(FakeTensor((1, 3, 16, 16)))
    assert out1.shape == (1, 3, 32, 32) and out1.data[0][0][0][0] == 0.75 and out1.data[0][2][31][31] == 0.75
    assert infer.untiled is False and infer.oom_fallbacks == 1 and ft.cuda.empty_calls == 1
    assert all(fmt == "CHANNELS_LAST_FMT" for _, fmt in desc.seen_calls)
    assert desc.seen_calls[0][0] == (1, 3, 16, 16) and len(desc.seen_calls) == 5  # 1 failed untiled + 4 tiles
    out2 = infer(FakeTensor((1, 3, 16, 16)))
    assert out2.shape == (1, 3, 32, 32) and infer.oom_fallbacks == 1 and ft.cuda.empty_calls == 1
    assert len(desc.seen_calls) == 9 and all(sh != (1, 3, 16, 16) for sh, _ in desc.seen_calls[5:])

    # 3. rgb_to_yuv420p_bytes: BT.709 limited-range values, lengths, chroma 2x2 average, and odd dims padding
    def solid_rgb(r, g, b, h=4, w=4):
        return [[[r] * w for _ in range(h)], [[g] * w for _ in range(h)], [[b] * w for _ in range(h)]]

    for rgb_val, want in (
        ((0.0, 0.0, 0.0), (16, 128, 128)),
        ((1.0, 1.0, 1.0), (235, 128, 128)),
        ((1.0, 0.0, 0.0), (63, 102, 240)),
        ((0.0, 1.0, 0.0), (173, 42, 26)),
        ((0.0, 0.0, 1.0), (32, 240, 118)),
    ):
        yuv = refine_gpu_remote.rgb_to_yuv420p_bytes(solid_rgb(*rgb_val, 4, 4))
        assert len(yuv) == 24, len(yuv)
        assert set(yuv[:16]) == {want[0]} and set(yuv[16:20]) == {want[1]} and set(yuv[20:24]) == {want[2]}, (rgb_val, want, list(yuv))

    # 2x2 chroma averaging: 2 red + 2 blue pixels -> avg (0.5, 0.0, 0.5) -> U=171, V=179
    mix_fr = [
        [[1.0, 0.0], [1.0, 0.0]],
        [[0.0, 0.0], [0.0, 0.0]],
        [[0.0, 1.0], [0.0, 1.0]],
    ]
    mix_yuv = refine_gpu_remote.rgb_to_yuv420p_bytes(mix_fr)
    assert len(mix_yuv) == 6 and mix_yuv[4] == 171 and mix_yuv[5] == 179, list(mix_yuv)

    # Odd dimensions 3x5 padded to 4x6 -> 36 bytes/frame; batched B=2 -> 72 bytes
    odd1 = refine_gpu_remote.rgb_to_yuv420p_bytes(solid_rgb(1.0, 1.0, 1.0, 3, 5))
    odd2 = refine_gpu_remote.rgb_to_yuv420p_bytes([solid_rgb(0.0, 0.0, 0.0, 3, 5), solid_rgb(1.0, 1.0, 1.0, 3, 5)])
    assert len(odd1) == 36 and set(odd1[:24]) == {235} and set(odd1[24:]) == {128}
    assert len(odd2) == 72 and set(odd2[:24]) == {16} and set(odd2[36:60]) == {235}

    # 4. probe_nvenc caching + success/failure + encoder command fallback
    refine_gpu_remote._NVENC_CACHE.clear()
    seen_probe_cmds = []
    def fake_probe_run(cmd, **kw):
        seen_probe_cmds.append(cmd)
        return SimpleNamespace(returncode=0 if cmd[0] == "ffmpeg_nv" else 1)

    with patch.object(refine_gpu_remote.subprocess, "run", side_effect=fake_probe_run):
        assert refine_gpu_remote.probe_nvenc("ffmpeg_nv") is True
        assert refine_gpu_remote.probe_nvenc("ffmpeg_nv") is True
        assert refine_gpu_remote.probe_nvenc("ffmpeg_cpu") is False
        assert refine_gpu_remote.probe_nvenc("ffmpeg_cpu") is False
    assert len(seen_probe_cmds) == 2
    assert "h264_nvenc" in seen_probe_cmds[0] and "64x64" in seen_probe_cmds[0] and "p4" in seen_probe_cmds[0] and "17" in seen_probe_cmds[0]
    cmd_nv = refine_gpu_remote.build_video_encoder_cmd("in.mp4", "out.mp4", 3840, 2160, "24/1", True)
    cmd_x264 = refine_gpu_remote.build_video_encoder_cmd("in.mp4", "out.mp4", 3840, 2160, "24/1", False)
    assert "h264_nvenc" in cmd_nv and "yuv420p" in cmd_nv and "-cq" in cmd_nv
    assert "libx264" in cmd_x264 and "fast" in cmd_x264 and "15" in cmd_x264 and "yuv420p" in cmd_x264

    # 5. 3-stage bounded async pipeline: normal flow + writer/reader/GPU fault injection with zero deadlock
    class FakePipeProc:
        def __init__(self, stdout=None, stdin=None):
            self.stdout, self.stdin, self.stderr, self.returncode = stdout, stdin, None, 0
            self.terminated = False
        def poll(self): return self.returncode
        def wait(self, timeout=None): return self.returncode
        def terminate(self): self.terminated = True; self.returncode = -15
        def kill(self): self.terminated = True; self.returncode = -9

    frames_raw = b"".join(bytes([i]) * 12 for i in range(1, 6))
    written_chunks, prog_marks = [], []
    class CollectWriter:
        def write(self, mv): written_chunks.append(bytes(mv))
        def close(self): pass
    dec_ok = FakePipeProc(stdout=io.BytesIO(frames_raw))
    enc_ok = FakePipeProc(stdin=CollectWriter())
    n_wr, part = refine_gpu_remote.run_video_pipeline(
        dec_ok, enc_ok, 12, 2, lambda b: b"".join(bytes([fr[0] + 10]) * 6 for fr in b), on_progress=prog_marks.append
    )
    assert n_wr == 5 and part is False and len(written_chunks) == 3 and prog_marks == [2, 4, 5]
    assert b"".join(written_chunks) == b"".join(bytes([i + 10]) * 6 for i in range(1, 6))

    # Writer BrokenPipe while real decoder process is hung -> must abort quickly and reap decoder
    hung_dec = subprocess.Popen([sys.executable, "-c", "import sys,time; sys.stdout.buffer.write(b'A'*120); sys.stdout.buffer.flush(); time.sleep(30)"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    class FailWriter:
        def write(self, _mv): raise BrokenPipeError("enc pipe broken")
        def close(self): pass
    t_pipe0 = time.monotonic()
    try:
        refine_gpu_remote.run_video_pipeline(hung_dec, FakePipeProc(stdin=FailWriter()), 12, 1, lambda b: b[0][:6])
        raise AssertionError("expected BrokenPipeError")
    except BrokenPipeError:
        pass
    assert (time.monotonic() - t_pipe0) < 3.0 and hung_dec.poll() is not None

    # GPU error + Reader error -> clean propagation without deadlock
    class FailReader:
        def read(self, _n): raise OSError("decode pipe io error")
        def close(self): pass
    for mode_err in ("reader", "gpu"):
        dec_e = FakePipeProc(stdout=FailReader() if mode_err == "reader" else io.BytesIO(frames_raw))
        enc_e = FakePipeProc(stdin=CollectWriter())
        t_e0 = time.monotonic()
        try:
            refine_gpu_remote.run_video_pipeline(
                dec_e, enc_e, 12, 1,
                (lambda _b: (_ for _ in ()).throw(RuntimeError("gpu crash"))) if mode_err == "gpu" else (lambda b: b[0][:6]),
            )
            raise AssertionError(f"expected {mode_err} error")
        except (OSError, RuntimeError):
            pass
        assert (time.monotonic() - t_e0) < 2.0

    # 6. ModelCache LRU eviction + resident daemon queue dispatch, stop signal, idle exit, and CLI parsing
    empty_cnt = [0]
    cache = refine_gpu_remote.ModelCache(max_slots=1, empty_cache_fn=lambda: empty_cnt.__setitem__(0, empty_cnt[0] + 1))
    m_a1 = cache.get("span_2x", lambda: {"m": "2x"})
    m_a2 = cache.get("span_2x", lambda: {"m": "2x-new"})
    assert m_a1 is m_a2 and cache.hits == 1 and cache.misses == 1 and cache.evictions == 0 and empty_cnt[0] == 0
    m_b = cache.get("span_4x", lambda: {"m": "4x"})
    assert m_b["m"] == "4x" and cache.evictions == 1 and empty_cnt[0] == 1
    cache.clear()
    assert empty_cnt[0] == 2

    with tempfile.TemporaryDirectory(prefix="feimu-daemon-") as dtd:
        qdir = Path(dtd) / "q"
        d_cache = refine_gpu_remote.ModelCache(max_slots=1, empty_cache_fn=lambda: None)
        ran_jobs = []
        def fake_runner(job, _fp, mc):
            mdl = mc.get(job["model_key"], lambda: {"k": job["model_key"]})
            ran_jobs.append((job["job_id"], mdl["k"]))
            refine_gpu_remote.write_status(job["status_path"], state="done", pct=100, model=mdl["k"])

        th_d = threading.Thread(
            target=refine_gpu_remote.run_daemon,
            args=(qdir,), kwargs={"idle_exit": 10.0, "poll_interval": 0.02, "job_runner": fake_runner, "preload_fn": lambda: None, "model_cache": d_cache},
            daemon=True,
        )
        th_d.start()
        for _ in range(100):
            if (qdir / "daemon.json").is_file() and json.loads((qdir / "daemon.json").read_text()).get("status") == "ready":
                break
            time.sleep(0.02)
        assert (qdir / "daemon.json").is_file()
        statuses = []
        for idx_j, mk in enumerate(("span_2x", "span_2x", "span_4x")):
            sp = Path(dtd) / f"st_{idx_j}.json"
            statuses.append(sp)
            (qdir / "pending" / f"job_{idx_j}.json").write_text(json.dumps({"job_id": f"dj{idx_j}", "model_key": mk, "status_path": str(sp)}))
            time.sleep(0.03)
        for _ in range(150):
            if all(sp.is_file() for sp in statuses):
                break
            time.sleep(0.02)
        assert all(sp.is_file() and json.loads(sp.read_text())["state"] == "done" for sp in statuses)
        assert ran_jobs == [("dj0", "span_2x"), ("dj1", "span_2x"), ("dj2", "span_4x")]
        assert d_cache.hits == 1 and d_cache.misses == 2 and d_cache.evictions == 1
        assert not list((qdir / "pending").glob("*.json")) and not list((qdir / "processing").glob("*.json"))
        (qdir / "stop").write_text("stop\n")
        th_d.join(timeout=3.0)
        assert not th_d.is_alive() and not (qdir / "daemon.json").exists()

        # Idle auto-exit test
        qdir2 = Path(dtd) / "q_idle"
        t_idle0 = time.monotonic()
        n_idle = refine_gpu_remote.run_daemon(qdir2, idle_exit=0.08, poll_interval=0.02, job_runner=fake_runner, preload_fn=lambda: None)
        assert n_idle == 0 and (time.monotonic() - t_idle0) < 2.0 and not (qdir2 / "daemon.json").exists()

    assert refine_gpu_remote.parse_cli(["--job-file", "/tmp/a.json"]) == {"mode": "job", "job_file": "/tmp/a.json"}
    assert refine_gpu_remote.parse_cli(["/tmp/a.json"]) == {"mode": "job", "job_file": "/tmp/a.json"}
    assert refine_gpu_remote.parse_cli(["--daemon", "--queue-dir", "/tmp/q", "--idle-exit", "600"]) == {"mode": "daemon", "queue_dir": "/tmp/q", "idle_exit": 600.0}
    print("PASS refine V3 remote: channels_last inner-only, untiled OOM->tiled, BT.709 YUV420p+odd dims, probe_nvenc, 3-stage pipeline, daemon+ModelCache")


def _test_refine_v3_service():
    with tempfile.TemporaryDirectory(prefix="feimu-rfv3-svc-") as td:
        root = Path(td)
        server.DATA = server.KEYS = root
        server.setup()
        refine_gpu_service.DATA = refine_gpu_service.KEYS = root
        refine_gpu_service.DB = root / "studio.sqlite"
        refine_gpu_service.STATE_DIR = root / "state"; refine_gpu_service.STATE_DIR.mkdir()

        # 1. Resident daemon dispatch: reuse warm daemon, restart on script hash change, fallback on launch error, H3_REFINE_RESIDENT=0
        pool = refine_gpu_service.ColabRefinePool()
        pool.script_sha_uploaded = "sha_v1"
        uploads, launches = [], []
        fake_rf = SimpleNamespace(upload=lambda lp, rn: uploads.append((rn, json.loads(Path(lp).read_text()))))

        class DaemonSess:
            def __init__(self, daemon_sha): self.daemon_sha = daemon_sha
            def get(self, url, **kw):
                if "daemon.json" in url:
                    return SimpleNamespace(status_code=200, json=lambda: {"content": json.dumps({"status": "ready", "script_sha": self.daemon_sha, "ts": time.time()})})
                return SimpleNamespace(status_code=404, json=lambda: {})
            def close(self): pass

        pool._http = DaemonSess("sha_v1")
        with patch.dict(os.environ, {"H3_REFINE_RESIDENT": "1"}), \
             patch.object(pool, "_launch_remote", side_effect=lambda *a, **kw: launches.append((a, kw))):
            mode1, reused1 = pool._dispatch_remote_job(fake_rf, "https://rt.example", {}, {"job_id": "j1"}, "job_j1.json", "j1")
        assert mode1 == "resident" and reused1 is True and not launches and uploads[-1][0] == "refine_queue/pending/job_j1.json"

        # Script hash changed -> restarts daemon via _launch_remote(..., daemon=True)
        pool._http = DaemonSess("sha_old")
        with patch.dict(os.environ, {"H3_REFINE_RESIDENT": "1"}), \
             patch.object(pool, "_launch_remote", side_effect=lambda *a, **kw: launches.append((a, kw))):
            mode2, reused2 = pool._dispatch_remote_job(fake_rf, "https://rt.example", {}, {"job_id": "j2"}, "job_j2.json", "j2")
        assert mode2 == "resident" and reused2 is False and len(launches) == 1 and launches[0][1].get("daemon") is True

        # Daemon launch failure -> auto-fallback to one-shot
        launches.clear()
        def fail_daemon_only(*a, **kw):
            launches.append((a, kw))
            if kw.get("daemon"):
                raise RuntimeError("daemon launch boom")
        with patch.dict(os.environ, {"H3_REFINE_RESIDENT": "1"}), \
             patch.object(pool, "_launch_remote", side_effect=fail_daemon_only):
            mode3, reused3 = pool._dispatch_remote_job(fake_rf, "https://rt.example", {}, {"job_id": "j3"}, "job_j3.json", "j3")
        assert mode3 == "oneshot" and reused3 is False and uploads[-1][0] == "job_j3.json" and len(launches) == 2

        # H3_REFINE_RESIDENT=0 -> direct one-shot
        launches.clear()
        with patch.dict(os.environ, {"H3_REFINE_RESIDENT": "0"}), \
             patch.object(pool, "_launch_remote", side_effect=lambda *a, **kw: launches.append((a, kw))):
            mode4, _ = pool._dispatch_remote_job(fake_rf, "https://rt.example", {}, {"job_id": "j4"}, "job_j4.json", "j4")
        assert mode4 == "oneshot" and uploads[-1][0] == "job_j4.json" and not launches[0][1].get("daemon")

        # 2. Cloud 360p preview URL passed to remote + skips redundant 4K master pull when preview_uploaded=True
        sample_mp4 = root / "sample.mp4"
        subprocess.run(
            ["ffmpeg", "-y", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=blue:s=320x180:d=0.6:r=10",
             "-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(sample_mp4)],
            check=True,
        )
        mp4_bytes = sample_mp4.read_bytes()
        t = int(time.time())
        media.path(root, "srcvid", False).write_bytes(mp4_bytes)
        with server.db() as c:
            c.execute(
                "INSERT INTO jobs(id,request,prompt,shots,seconds,state,progress,message,created,updated,precision,renderer,media_sha) "
                "VALUES('srcvid','req-sv','p','[]',1,'done',100,'ok',?,?,'quantized','flow',?)",
                (t, t, hashlib.sha256(mp4_bytes).hexdigest()),
            )
            c.execute(
                "INSERT INTO jobs(id,request,prompt,shots,seconds,state,progress,message,created,updated,precision,renderer,quality) "
                "VALUES('rfvid1','req-rfv1','p',?,'1','queued',0,'wait',?,?,'refine-gpu','refine_gpu','refine_4k')",
                (json.dumps([{"refine_source": "srcvid", "target_res": "4k"}]), t, t),
            )
        job_v = refine_gpu_service.claim_next_job()
        fake_4k_sha = "a" * 64
        pv_stage_obj = refine_gpu_service.preview_stage_object("rfvid1")
        master_obj = media.media_object("rfvid1", False)
        signed_reqs, dl_objs, uploaded_payloads = [], [], []

        def fake_sign(obj, method="GET", **kw):
            signed_reqs.append((method, obj))
            return f"https://storage.googleapis.com/feimu-test/{obj}?m={method}"

        def fake_dl(obj, dest, **kw):
            dl_objs.append(obj)
            if obj == master_obj:
                raise AssertionError("VPS must NOT pull 100MB+ 4K master when cloud 360p preview succeeded")
            Path(dest).write_bytes(mp4_bytes)

        class DoneSess:
            def get(self, url, **kw):
                if "daemon.json" in url:
                    return SimpleNamespace(status_code=200, json=lambda: {"content": json.dumps({"status": "ready", "script_sha": pool_v.script_sha_uploaded, "ts": time.time()})})
                return SimpleNamespace(
                    status_code=200, raise_for_status=lambda: None,
                    json=lambda: {"content": json.dumps({
                        "state": "done", "pct": 100, "width": 3840, "height": 2160,
                        "gpu": "Tesla T4", "engine": "NomosUni SPAN 2x", "encoder": "h264_nvenc",
                        "media_sha": fake_4k_sha, "preview_uploaded": True,
                    })},
                )
            def delete(self, *a, **k): return SimpleNamespace(status_code=204)
            def close(self): pass

        pool_v = refine_gpu_service.ColabRefinePool()
        pool_v.cache["endpoint"] = "runtimes/rf-3333333333333333"
        pool_v._http = DoneSess()
        fake_machine = SimpleNamespace(endpoint="runtimes/rf-3333333333333333", accelerator=SimpleNamespace(value="T4"))
        fake_st = SimpleNamespace(url="https://rt.example", token="tok")
        def fake_rf_upload(lp, rn):
            if rn.endswith(".json"):
                uploaded_payloads.append((rn, json.loads(Path(lp).read_text())))
        fake_rf_mod = SimpleNamespace(RuntimeFiles=lambda _st: SimpleNamespace(upload=fake_rf_upload))

        with patch.object(pool_v, "ensure_runtime", return_value=(fake_machine, fake_st, fake_rf_mod)), \
             patch.object(pool_v, "_launch_remote", side_effect=AssertionError("warm daemon must be reused without _launch_remote")), \
             patch.object(refine_gpu_service.gcs_store, "enabled", return_value=True), \
             patch.object(refine_gpu_service.gcs_store, "bucket_name", return_value="feimu-test"), \
             patch.object(refine_gpu_service.gcs_store, "upload_file", return_value="gcs://feimu-test/src"), \
             patch.object(refine_gpu_service.gcs_store, "sign_url", side_effect=fake_sign), \
             patch.object(refine_gpu_service.gcs_store, "download_to", side_effect=fake_dl), \
             patch.object(refine_gpu_service.time, "sleep"):
            pool_v.run_job(job_v)

        assert ("PUT", pv_stage_obj) in signed_reqs and ("DELETE", pv_stage_obj) in signed_reqs, signed_reqs
        assert uploaded_payloads and uploaded_payloads[-1][0] == "refine_queue/pending/job_rfvid1.json"
        assert pv_stage_obj in uploaded_payloads[-1][1]["preview_dst_url"]
        assert dl_objs == [pv_stage_obj], dl_objs
        assert not media.path(root, "rfvid1", False).exists()
        assert media.preview_path(root, {"id": "rfvid1", "media_sha": fake_4k_sha}).is_file()
        assert media.thumb_path(root, {"id": "rfvid1", "media_sha": fake_4k_sha}, "sm", "jpg").is_file()
        with server.ro_db() as rc:
            row_v = rc.execute("SELECT state, media_sha, result FROM jobs WHERE id='rfvid1'").fetchone()
            assert row_v["state"] == "done" and row_v["media_sha"] == fake_4k_sha and row_v["result"] == f"gcs://feimu-test/{master_obj}", dict(row_v)

        # 3. Cloud preview transcode produces <=360p even faststart MP4; preview_uploaded=False falls back to master pull
        pv_out = root / "cloud_360p.mp4"
        refine_gpu_remote.transcode_preview_360p(sample_mp4, pv_out, use_nvenc=False)
        pw, ph, _, _ = refine_gpu_remote.probe_video(pv_out)
        pv_bytes = pv_out.read_bytes()
        assert ph <= 360 and ph % 2 == 0 and pw % 2 == 0 and pv_bytes.index(b"moov") < pv_bytes.index(b"mdat"), (pw, ph)

        with server.db() as c:
            c.execute(
                "INSERT INTO jobs(id,request,prompt,shots,seconds,state,progress,message,created,updated,precision,renderer,quality) "
                "VALUES('rfvid2','req-rfv2','p',?,'1','queued',0,'wait',?,?,'refine-gpu','refine_gpu','refine_2k')",
                (json.dumps([{"refine_source": "srcvid", "target_res": "2k"}]), t, t),
            )
        job_v2 = refine_gpu_service.claim_next_job()
        master_obj2, dl_objs2 = media.media_object("rfvid2", False), []

        class NoPvSess:
            def get(self, url, **kw):
                if "daemon.json" in url:
                    return SimpleNamespace(status_code=200, json=lambda: {"content": json.dumps({"status": "ready", "script_sha": pool_v.script_sha_uploaded, "ts": time.time()})})
                return SimpleNamespace(
                    status_code=200, raise_for_status=lambda: None,
                    json=lambda: {"content": json.dumps({"state": "done", "pct": 100, "width": 2560, "height": 1440, "gpu": "T4", "engine": "SPAN", "encoder": "libx264", "media_sha": "", "preview_uploaded": False})},
                )
            def delete(self, *a, **k): return SimpleNamespace(status_code=204)
            def close(self): pass

        pool_v._http = NoPvSess()
        with patch.object(pool_v, "ensure_runtime", return_value=(fake_machine, fake_st, fake_rf_mod)), \
             patch.object(pool_v, "_launch_remote"), \
             patch.object(refine_gpu_service.gcs_store, "enabled", return_value=True), \
             patch.object(refine_gpu_service.gcs_store, "bucket_name", return_value="feimu-test"), \
             patch.object(refine_gpu_service.gcs_store, "upload_file", return_value="gcs://feimu-test/src"), \
             patch.object(refine_gpu_service.gcs_store, "sign_url", side_effect=fake_sign), \
             patch.object(refine_gpu_service.gcs_store, "download_to", side_effect=lambda o, d, **kw: (dl_objs2.append(o), Path(d).write_bytes(mp4_bytes))), \
             patch.object(refine_gpu_service.time, "sleep"):
            pool_v.run_job(job_v2)
        assert dl_objs2 == [master_obj2] and media.path(root, "rfvid2", False).is_file(), dl_objs2
        print("PASS refine V3 service: resident daemon reuse/restart/fallback, cloud 360p preview URL, zero 4K pull & master fallback")


def _test_track_a_fixes():
    # 1. P0 #1: Real zero-output & stalled subprocesses while reader blocks in dec.stdout.read() -> teardown <2s, zero deadlock
    for exc_cls in (ValueError, RuntimeError):
        refine_gpu_remote._close_quiet(SimpleNamespace(close=lambda c=exc_cls: (_ for _ in ()).throw(c("closed"))))

    z_dec = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    read_done = threading.Event()
    t_blk = threading.Thread(target=lambda: (z_dec.stdout.read(12), read_done.set()), daemon=True)
    t_blk.start(); time.sleep(0.08); t0 = time.monotonic()
    refine_gpu_remote.teardown_ffmpeg_pair(z_dec, None, had_error=True)
    t_blk.join(timeout=1.5)
    assert (time.monotonic() - t0) < 2.0 and z_dec.poll() is not None and read_done.is_set()

    for fault in ("gpu", "writer"):
        s_dec = subprocess.Popen([sys.executable, "-c", "import sys,time; sys.stdout.buffer.write(b'X'*12); sys.stdout.buffer.flush(); time.sleep(30)"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        fake_enc = SimpleNamespace(
            stdin=SimpleNamespace(write=(lambda _m: (_ for _ in ()).throw(BrokenPipeError("enc"))) if fault == "writer" else (lambda _m: None), close=lambda: None),
            stderr=None, poll=lambda: 0, wait=lambda timeout=None: 0, terminate=lambda: None, kill=lambda: None,
        )
        def _proc_batch(_b, f=fault):
            time.sleep(0.08)  # let reader re-enter dec.stdout.read(12) and hold BufferedReader lock
            if f == "gpu": raise RuntimeError("gpu boom")
            return b"Y" * 6
        t1 = time.monotonic()
        try:
            refine_gpu_remote.run_video_pipeline(s_dec, fake_enc, 12, 1, _proc_batch)
            raise AssertionError(f"expected {fault} error")
        except (RuntimeError, BrokenPipeError): pass
        assert (time.monotonic() - t1) < 2.0 and s_dec.poll() is not None

    with tempfile.TemporaryDirectory(prefix="feimu-track-a-") as td:
        root = Path(td)
        # 2. P1 #8a: Daemon long-job background heartbeat (busy=True + ts advances -> busy=False after job/error)
        qdir, seen_hb = root / "dq", []
        def long_runner(job, _fp, _mc):
            for _ in range(5):
                time.sleep(0.05)
                if (qdir / "daemon.json").is_file(): seen_hb.append(json.loads((qdir / "daemon.json").read_text()))
            if job.get("fail"): raise RuntimeError("simulated bad job")
        th_hb = threading.Thread(target=refine_gpu_remote.run_daemon, args=(qdir,), kwargs={"idle_exit": 10.0, "poll_interval": 0.02, "job_runner": long_runner, "preload_fn": lambda: None, "hb_interval": 0.04}, daemon=True)
        th_hb.start()
        for _ in range(100):
            if (qdir / "daemon.json").is_file() and json.loads((qdir / "daemon.json").read_text()).get("status") == "ready": break
            time.sleep(0.02)
        (qdir / "pending" / "job_hb1.json").write_text(json.dumps({"job_id": "hb1", "fail": True}))
        for _ in range(120):
            info = json.loads((qdir / "daemon.json").read_text()) if (qdir / "daemon.json").is_file() else {}
            if seen_hb and info.get("busy") is False: break
            time.sleep(0.02)
        assert any(h.get("busy") is True for h in seen_hb) and len({h.get("ts") for h in seen_hb if h.get("busy")}) >= 2, seen_hb
        assert json.loads((qdir / "daemon.json").read_text()).get("busy") is False
        (qdir / "stop").write_text("1\n"); th_hb.join(timeout=3.0); assert not th_hb.is_alive()

        # 3. P1 #8b: Daemon restart launcher waits for SIGTERM exit and escalates to SIGKILL on stubborn PID
        lq = root / "lq"; lq.mkdir()
        marker, dummy_rem = root / "launched.txt", root / "dummy_rem.py"
        dummy_rem.write_text(f"from pathlib import Path; Path({str(marker)!r}).write_text('ok')\n")
        for kind, code, want_rc in (("coop", "import signal,time,sys; signal.signal(signal.SIGTERM,lambda *a:(time.sleep(0.1),sys.exit(0))); time.sleep(30)", 0), ("stubborn", "import signal,time; signal.signal(signal.SIGTERM,signal.SIG_IGN); time.sleep(30)", -signal.SIGKILL)):
            marker.unlink(missing_ok=True)
            old_p = subprocess.Popen([sys.executable, "-c", code])
            reap = threading.Thread(target=old_p.wait, daemon=True); reap.start(); time.sleep(0.05)
            (lq / "daemon.json").write_text(json.dumps({"pid": old_p.pid, "status": "ready"}))
            l_src = refine_gpu_service.ColabRefinePool._build_daemon_launcher("d.log", queue_dir=lq, idle_exit=60, remote_script=dummy_rem, log_dir=root, term_wait=0.35)
            assert "SIGTERM" in l_src and "os.kill(pid, 0)" in l_src and "SIGKILL" in l_src
            t_r0 = time.monotonic()
            res_l = subprocess.run([sys.executable, "-c", l_src], capture_output=True, text=True, timeout=10)
            reap.join(timeout=2.0)
            assert res_l.returncode == 0 and "REFINE_LAUNCHED" in res_l.stdout and old_p.returncode == want_rc, (kind, old_p.returncode)
            if kind == "stubborn": assert (time.monotonic() - t_r0) >= 0.3
            for _ in range(50):
                if marker.is_file(): break
                time.sleep(0.02)
            assert marker.is_file()

        # 4. Setup DB + sample MP4 for P1 #8c, P1 #9, and P3 #21
        server.DATA = server.KEYS = refine_gpu_service.DATA = refine_gpu_service.KEYS = root
        refine_gpu_service.DB = root / "studio.sqlite"
        refine_gpu_service.STATE_DIR = root / "state"; refine_gpu_service.STATE_DIR.mkdir()
        server.setup()
        sample_mp4 = root / "clip.mp4"
        subprocess.run(["ffmpeg", "-y", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=red:s=160x90:d=0.4:r=10", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(sample_mp4)], check=True)
        mp4_bytes, t_now = sample_mp4.read_bytes(), int(time.time())
        media.path(root, "src_a", False).write_bytes(mp4_bytes)
        with server.db() as c:
            c.execute("INSERT INTO jobs(id,request,prompt,shots,seconds,state,progress,message,created,updated,precision,renderer,media_sha) VALUES('src_a','rs','p','[]',1,'done',100,'ok',?,?,'quantized','flow',?)", (t_now, t_now, hashlib.sha256(mp4_bytes).hexdigest()))
        def new_vid_job(jid):
            with server.db() as c:
                c.execute("INSERT INTO jobs(id,request,prompt,shots,seconds,state,progress,message,created,updated,precision,renderer,quality) VALUES(?,?,?,?,'1','queued',0,'wait',?,?,'refine-gpu','refine_gpu','refine_2k')", (jid, "r-" + jid, "p", json.dumps([{"refine_source": "src_a", "target_res": "2k"}]), t_now, t_now))
            return refine_gpu_service.claim_next_job()

        # 5. P3 #21 line 295 (poster rollback on lease loss; preserve pre-existing) & line 318 (cross-process wake)
        sha_a, j_lost = "b" * 64, new_vid_job("rflost1")
        pv1 = root / "pv1.part"; pv1.write_bytes(mp4_bytes)
        assert refine_gpu_service.finish_job(j_lost["id"], "wrong-lease", False, None, "gcs://b/m", "2k", {"width": 1920, "height": 1080, "gpu": "T4"}, 100, remote_sha=sha_a, preview_tmp=pv1) is False
        assert not media.preview_path(root, {"id": "rflost1", "media_sha": sha_a}).exists() and not media.thumb_path(root, {"id": "rflost1", "media_sha": sha_a}, "sm", "jpg").exists()
        pre_thumb = media.thumb_path(root, {"id": "rflost1", "media_sha": sha_a}, "sm", "jpg")
        pre_thumb.parent.mkdir(parents=True, exist_ok=True); pre_thumb.write_bytes(b"keep-me")
        pv2 = root / "pv2.part"; pv2.write_bytes(mp4_bytes)
        assert refine_gpu_service.finish_job(j_lost["id"], "wrong-lease", False, None, "gcs://b/m", "2k", {"width": 1920, "height": 1080, "gpu": "T4"}, 100, remote_sha=sha_a, preview_tmp=pv2) is False
        assert pre_thumb.read_bytes() == b"keep-me"
        wake_f = root / "previews" / ".wake"; wake_f.unlink(missing_ok=True); media.GCS_SYNC_WAKE.clear()
        pv3 = root / "pv3.part"; pv3.write_bytes(mp4_bytes)
        assert refine_gpu_service.finish_job(j_lost["id"], j_lost["lease"], False, None, "gcs://b/m", "2k", {"width": 1920, "height": 1080, "gpu": "T4"}, 100, remote_sha=sha_a, preview_tmp=pv3) is True
        assert media.GCS_SYNC_WAKE.is_set() and wake_f.is_file()

        # 6. P1 #8c (delete pending + processing guard), P1 #9 (best-effort GCS DELETE on error), P3 #21 (401 rebuilds rf)
        for scenario in ("claimed_skip", "refresh_and_fallback"):
            jid_s = "rf" + scenario[:6]
            job_s = new_vid_job(jid_s)
            pool_s = refine_gpu_service.ColabRefinePool(); pool_s.cache["endpoint"] = "runtimes/rf-4444444444444444"
            ops, rf_tokens, launches, del_urls, clk = [], [], [], [], [100.0]
            def fake_mono(): clk[0] += 8.0; return clk[0]
            class ScenSess:
                def __init__(self): self.n = 0
                def get(self, url, **kw):
                    if "daemon.json" in url: return SimpleNamespace(status_code=200 if self.n == 0 else 404, json=lambda: {"content": json.dumps({"status": "ready", "script_sha": pool_s.script_sha_uploaded, "ts": time.time()})})
                    if "/processing/" in url: ops.append(("GET_PROC", url)); return SimpleNamespace(status_code=200 if scenario == "claimed_skip" else 404)
                    self.n += 1
                    if scenario == "refresh_and_fallback" and self.n == 1: return SimpleNamespace(status_code=401, raise_for_status=lambda: None, json=lambda: {})
                    if self.n <= (2 if scenario == "claimed_skip" else 3): return SimpleNamespace(status_code=404, raise_for_status=lambda: None, json=lambda: {})
                    return SimpleNamespace(status_code=200, raise_for_status=lambda: None, json=lambda: {"content": json.dumps({"state": "done", "pct": 100, "width": 2560, "height": 1440, "gpu": "T4", "engine": "SPAN", "media_sha": sha_a, "preview_uploaded": True})})
                def delete(self, url, **kw):
                    if "/pending/" in url: ops.append(("DEL_PEND", url))
                    if "storage.googleapis.com" in url:
                        del_urls.append(url)
                        if scenario == "refresh_and_fallback": raise RuntimeError("gcs delete transient err")
                    return SimpleNamespace(status_code=204)
                def close(self): pass
            pool_s._http = ScenSess()
            m1 = SimpleNamespace(endpoint="runtimes/rf-4444444444444444", accelerator=SimpleNamespace(value="T4"))
            st1, st2 = SimpleNamespace(url="https://rt.example", token="tok-old"), SimpleNamespace(url="https://rt.example", token="tok-new")
            rf_mod = SimpleNamespace(RuntimeFiles=lambda st: (rf_tokens.append(st.token), SimpleNamespace(upload=lambda _lp, rn, tok=st.token: ops.append(("UPLOAD", tok, rn))))[1])
            pv_obj = refine_gpu_service.preview_stage_object(jid_s)
            def dl_scen(obj, dest, **kw):
                if scenario == "refresh_and_fallback" and obj == pv_obj: raise RuntimeError("corrupt cloud preview")
                Path(dest).write_bytes(mp4_bytes)
            with patch.object(pool_s, "ensure_runtime", return_value=(m1, st1, rf_mod)), \
                 patch.object(pool_s, "_auth_client", return_value=(SimpleNamespace(get=lambda _ep: m1), rf_mod)), \
                 patch.object(pool_s, "_register_cli", return_value=st2), \
                 patch.object(pool_s, "_launch_remote", side_effect=lambda *a, **k: launches.append(a)), \
                 patch.object(refine_gpu_service.gcs_store, "enabled", return_value=True), \
                 patch.object(refine_gpu_service.gcs_store, "bucket_name", return_value="feimu-test"), \
                 patch.object(refine_gpu_service.gcs_store, "upload_file", return_value="gcs://feimu-test/src"), \
                 patch.object(refine_gpu_service.gcs_store, "sign_url", side_effect=lambda o, method="GET", **k: f"https://storage.googleapis.com/b/{o}?m={method}"), \
                 patch.object(refine_gpu_service.gcs_store, "download_to", side_effect=dl_scen), \
                 patch.object(refine_gpu_service.time, "monotonic", side_effect=fake_mono), \
                 patch.object(refine_gpu_service.time, "sleep"):
                pool_s.run_job(job_s)
            p_idx, g_idx = [i for i, x in enumerate(ops) if x[0] == "DEL_PEND"], [i for i, x in enumerate(ops) if x[0] == "GET_PROC"]
            assert p_idx and g_idx and p_idx[0] < g_idx[0] and any(pv_obj in u for u in del_urls), (ops, del_urls)
            if scenario == "claimed_skip": assert not launches, launches
            else: assert rf_tokens == ["tok-old", "tok-new"] and len(launches) == 1 and ("UPLOAD", "tok-new", f"job_{jid_s}.json") in ops, (rf_tokens, launches, ops)
            with server.ro_db() as rc: assert rc.execute("SELECT state FROM jobs WHERE id=?", (jid_s,)).fetchone()["state"] == "done"
    print("PASS Track A fixes: P0 #1 pipe teardown <2s, P1 #8 daemon hb/SIGTERM+SIGKILL/processing-guard, P1 #9 GCS stage DELETE, P3 #21 poster rollback/wake/rf refresh")


def run():
    _test_packager()
    _test_refine()
    _test_refine_gpu_service()
    _test_refine_gpu_remote()
    _test_refine_v3_remote()
    _test_refine_v3_service()
    _test_track_a_fixes()
    print("PASS validate_refine_packager_perf: all Audit-B & Refine V3 perf, concurrency & reliability checks verified")


if __name__ == "__main__":
    run()
