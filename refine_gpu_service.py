#!/usr/bin/env python3
"""On-demand Colab GPU refinement daemon for Feimu (universal lossless 2K / 4K video & image refinement).

Runs on the studio server as h3-refine-gpu.service:
- 0 GPU usage while idle; wakes an isolated Colab GPU (runtimes/rf-*) on demand when refine_gpu jobs arrive.
- Reuses the warm runtime across back-to-back refines and releases automatically after IDLE seconds (default 600s).
- Transfers media over Google backbone via GCS V4 Signed URLs (falls back to RuntimeFiles when GCS is disabled).
- Never falls back to remaster or fake FFmpeg interpolation; never interferes with h3-autowake (h3-*) runtimes.
"""
import hashlib
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "autowake"))

import db_runtime
import gcs_store
import media
import server
import stream_opt
import usage_ledger

DATA = Path(os.environ.get("STUDIO_DATA", "/var/lib/h3-studio"))
KEYS = Path(os.environ.get("STUDIO_KEYS", "/etc/h3-studio"))
DB = DATA / "studio.sqlite"
STATE_DIR = Path(os.environ.get("H3_REFINE_STATE", str(Path.home())))
TOKEN_PATH = Path(os.environ.get("H3_COLAB_TOKEN", "/var/lib/h3-autowake/.config/colab-cli/token.json"))
COLAB_CLI = os.environ.get("H3_COLAB_CLI", "/opt/h3-studio/autowake-venv/bin/colab")
REMOTE_SCRIPT = ROOT / "refine_gpu_remote.py"
RELEASE_LINK = Path(os.environ.get("H3_RELEASE_LINK", "/opt/h3-studio/current"))

IDLE_TTL = int(os.environ.get("H3_REFINE_IDLE_TTL", "600"))
PREWARM_IDLE_TTL = int(os.environ.get("H3_REFINE_PREWARM_IDLE_TTL", "300"))
PREWARM_SIGNAL = DATA / "refine-prewarm.json"
LEASE_TTL = int(os.environ.get("H3_REFINE_LEASE_TTL", "600"))
MAX_JOB_SEC = int(os.environ.get("H3_REFINE_MAX_JOB_SEC", "1800"))
SKU_COOLDOWN_SEC = int(os.environ.get("H3_REFINE_SKU_COOLDOWN", "180"))
GPU_ORDER = [x.strip().upper() for x in os.environ.get("H3_REFINE_GPU_ORDER", "G4,A100,L4,T4,H100").split(",") if x.strip()]
MODEL_2K = os.environ.get("H3_REFINE_MODEL_2K", "span_2x")
MODEL_4K = os.environ.get("H3_REFINE_MODEL_4K", "span_4x")
MODEL_IMG = os.environ.get("H3_REFINE_MODEL_IMG", "nomos8k_sc")
HEARTBEAT_SEC = float(os.environ.get("H3_REFINE_HEARTBEAT_SEC", "30"))
WAKE_WAIT_SEC = float(os.environ.get("H3_REFINE_WAKE_WAIT_SEC", "30"))
ERROR_RESET_TOKENS = ("404", "connection", "timeout", "超时", "launch", "未回报", "cuda", "out of memory")
WID = "refine-gpu"


def db():
    return db_runtime.rw_db(DB, timeout=25.0)


def ro_db():
    return db_runtime.ro_db(DB, timeout=25.0, snapshot=True)


def save_json(path, obj):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, p)


def prewarm_until():
    p = DATA / "refine-prewarm.json"
    if not p.is_file():
        return 0
    try:
        return int(json.loads(p.read_text(encoding="utf-8")).get("until") or 0)
    except Exception:
        return 0


def clear_prewarm_signal():
    try:
        (DATA / "refine-prewarm.json").unlink(missing_ok=True)
    except OSError:
        pass


def short_gpu(name):
    s = str(name or "").strip()
    m = re.search(r"\b(H100|A100|L4|T4|G4|RTX\s+PRO\s+6000)\b", s, re.I)
    return m.group(1).upper() if m else (s[:24] or "GPU")


def claim_next_job():
    # Zero-write-lock precheck: skip BEGIN IMMEDIATE completely when idle
    with ro_db() as rc:
        peek = rc.execute(
            "SELECT id FROM jobs WHERE state='queued' AND renderer='refine_gpu' ORDER BY created, rowid LIMIT 1"
        ).fetchone()
        if not peek:
            return None
    t = int(time.time())
    with db() as c:
        row = c.execute(
            "SELECT * FROM jobs WHERE state='queued' AND renderer='refine_gpu' ORDER BY created, rowid LIMIT 1"
        ).fetchone()
        if not row:
            return None
        lease = secrets.token_urlsafe(24)
        c.execute(
            "UPDATE jobs SET state='running', progress=2, message='正在连接云端 GPU 精修引擎', wid=?, lease=?, deadline=?, updated=?, tries=COALESCE(tries,0)+1 WHERE id=? AND state='queued'",
            (WID, lease, t + LEASE_TTL, t, row["id"]),
        )
        return dict(c.execute("SELECT * FROM jobs WHERE id=?", (row["id"],)).fetchone())


def check_job_lease(jid, lease):
    with ro_db() as c:
        row = c.execute("SELECT state, lease FROM jobs WHERE id=?", (jid,)).fetchone()
        return bool(row and row["state"] == "running" and row["lease"] == lease)


def update_job_progress(jid, lease, pct, msg):
    t = int(time.time())
    with db() as c:
        row = c.execute("SELECT state, lease FROM jobs WHERE id=?", (jid,)).fetchone()
        if not row or row["state"] != "running" or row["lease"] != lease:
            return False
        c.execute(
            "UPDATE jobs SET progress=?, message=?, deadline=?, updated=? WHERE id=? AND state='running' AND lease=?",
            (max(0, min(99, int(pct))), str(msg or "")[:360], t + LEASE_TTL, t, jid, lease),
        )
    return True


class _IterStream:
    """Minimal file-like adapter over requests.Response.iter_content for O(64 KiB) streaming extraction."""

    def __init__(self, chunks):
        self._it = iter(chunks)
        self._buf = b""

    def read(self, n=65536):
        if self._buf:
            out, self._buf = self._buf[:n], self._buf[n:]
            return out
        for chunk in self._it:
            if chunk:
                if len(chunk) > n:
                    self._buf = chunk[n:]
                    return chunk[:n]
                return chunk
        return b""


def _download_runtime_file(sess, base_url, hdr, remote_name, dest_path, prefer_mp4=False):
    """Download remote Colab file in O(1) RAM: raw /files/ stream first, streaming base64 JSON fallback."""
    raw_url = f"{base_url}/files/content/{remote_name}"
    with sess.get(raw_url, headers=hdr, stream=True, allow_redirects=False, timeout=(15, 240)) as dl:
        if dl.status_code == 200 and "text/html" not in (dl.headers.get("Content-Type") or "").lower():
            written = 0
            with Path(dest_path).open("wb") as f:
                for chunk in dl.iter_content(262144):
                    if chunk:
                        f.write(chunk)
                        written += len(chunk)
            if written > 0:
                return written
    api_url = f"{base_url}/api/contents/content/{remote_name}"
    with sess.get(api_url, headers=hdr, params={"content": "1", "format": "base64"}, stream=True, timeout=(15, 240)) as dl:
        dl.raise_for_status()
        res = stream_opt.stream_extract_base64_to_file(
            _IterStream(dl.iter_content(65536)), dest_path, field_names=("content",), prefer_mp4=prefer_mp4,
        )
        if not res.extracted or res.bytes_written <= 0:
            raise RuntimeError("云端精修成品流式下载解析失败")
        return res.bytes_written


def fail_or_requeue(jid, lease, err_msg, retryable=True):
    t = int(time.time())
    with db() as c:
        row = c.execute("SELECT state, lease, tries FROM jobs WHERE id=?", (jid,)).fetchone()
        if not row or row["state"] != "running" or row["lease"] != lease:
            return
        tries = int(row["tries"] or 1)
        if retryable and tries < 3:
            c.execute(
                "UPDATE jobs SET state='queued', progress=0, message=?, lease=NULL, deadline=NULL, wid=NULL, updated=? WHERE id=?",
                (f"云端 GPU 重连中（第 {tries}/3 次），任务已自动重排", t, jid),
            )
        else:
            c.execute(
                "UPDATE jobs SET state='failed', progress=0, message=?, lease=NULL, deadline=NULL, updated=? WHERE id=?",
                (str(err_msg or "云端 GPU 精修失败，请重试")[:360], t, jid),
            )


def finish_job(jid, lease, is_img, tmp_file, gcs_uri, target_res, meta, elapsed_ms):
    n = tmp_file.stat().st_size
    with tmp_file.open("rb") as f:
        ok = media.png_file(f, n) if is_img else media.video_file(f, n)
        if not ok:
            raise RuntimeError("精修输出文件校验失败（结构损坏）")
        f.seek(0)
        sha = hashlib.file_digest(f, "sha256").hexdigest()
        os.fsync(f.fileno())
    dest = media.path(DATA, jid, is_img)
    dest.parent.mkdir(parents=True, exist_ok=True)
    os.replace(tmp_file, dest)
    try:
        os.chmod(dest, 0o640)
    except OSError:
        pass
    if gcs_uri:
        media._mark_synced(DATA, media.media_object(jid, is_img))

    res_tag = "4K" if target_res == "4k" else "2K"
    w, h = int(meta.get("width") or 0), int(meta.get("height") or 0)
    gpu_short = short_gpu(meta.get("gpu") or "")
    dim_txt = f"{w}×{h}，" if (w and h) else ""
    keep_txt = "保 100% 原构图" if is_img else "保留原构图与原声"
    gpu_label = f"GPU {res_tag} 无损精修"
    msg = f"已完成 {res_tag} 无损精修（{dim_txt}{gpu_short}，{keep_txt}）"
    t = int(time.time())
    with db() as c:
        row = c.execute("SELECT state, lease, visitor, client_ip FROM jobs WHERE id=?", (jid,)).fetchone()
        if not row or row["state"] != "running" or row["lease"] != lease:
            dest.unlink(missing_ok=True)
            return False
        c.execute(
            "UPDATE jobs SET state='done', progress=100, media_sha=?, result=?, gpu=?, message=?, lease=NULL, deadline=NULL, updated=? WHERE id=? AND lease=?",
            (sha, gcs_uri or "", gpu_label, msg, t, jid, lease),
        )
        try:
            usage_ledger.record(
                c,
                action="refine_gpu",
                job_id=jid,
                provider="colab_gpu",
                model=f"{meta.get('engine') or 'span'}:{res_tag}:{gpu_short}",
                key_label="colab",
                visitor=row["visitor"],
                client_ip=row["client_ip"],
                cost_usd=0.0,
                elapsed_ms=int(elapsed_ms),
            )
        except Exception:
            pass
    media.signal_preview_wake(DATA)
    return True


class ColabRefinePool:
    """Manages a single warm isolated Colab runtime (runtimes/rf-*) with 10-min idle auto-release."""

    def __init__(self):
        self.state_file = STATE_DIR / "runtime.json"
        self.cli_cfg = STATE_DIR / "colab-state.json"
        self.sess_name = "feimu-refine-gpu"
        self.cache = json.loads(self.state_file.read_text()) if self.state_file.is_file() else {}
        self.sku_cooldown = {}
        self.script_sha_uploaded = ""
        self._auth_sess = None
        self._auth_client_cached = None
        self._auth_token_mtime = None
        self._http = None

    def _http_session(self):
        if self._http is None:
            import requests

            self._http = requests.Session()
        return self._http

    def _close_http(self):
        if self._http is not None:
            try:
                self._http.close()
            except Exception:
                pass
            self._http = None

    def _close_auth(self):
        if self._auth_sess is not None:
            try:
                self._auth_sess.close()
            except Exception:
                pass
            self._auth_sess = None
            self._auth_client_cached = None
            self._auth_token_mtime = None

    def close(self):
        self._close_http()
        self._close_auth()

    def _auth_client(self):
        import colab_rest

        if not TOKEN_PATH.is_file():
            raise RuntimeError(f"Colab token missing: {TOKEN_PATH}")
        mtime = TOKEN_PATH.stat().st_mtime_ns
        if self._auth_client_cached is not None and self._auth_token_mtime == mtime:
            return self._auth_client_cached, colab_rest
        self._close_auth()
        from google.auth.transport.requests import AuthorizedSession
        from google.oauth2.credentials import Credentials

        auth = AuthorizedSession(Credentials.from_authorized_user_file(str(TOKEN_PATH)))
        auth.headers["X-Goog-User-Project"] = colab_rest.PROJECT
        self._auth_sess = auth
        self._auth_client_cached = colab_rest.PublicColab(auth)
        self._auth_token_mtime = mtime
        return self._auth_client_cached, colab_rest

    def _register_cli(self, machine):
        from colab_cli.state import StateStore, SessionState

        info = machine.runtime_proxy_info
        store = StateStore(path=self.cli_cfg)
        st = SessionState(
            name=self.sess_name,
            endpoint=machine.endpoint,
            token=info.token,
            url=info.url,
            accelerator=machine.accelerator.value,
        )
        st.token_expires_at = info.expires_at()
        store.add(st)
        return st

    def _persist(self):
        save_json(self.state_file, self.cache)

    def clear_runtime(self):
        self.cache.pop("endpoint", None)
        self.cache.pop("accelerator", None)
        self.cache.pop("last_use", None)
        self.cache.pop("prewarm_only", None)
        self.script_sha_uploaded = ""
        self._close_http()
        self._persist()

    def release(self, reason="idle"):
        ep = self.cache.get("endpoint")
        if not ep:
            return
        try:
            cl, _ = self._auth_client()
            cl.unassign(ep)
            print(f"[refine-gpu] released {ep} ({reason})", flush=True)
        except Exception as exc:
            print(f"[refine-gpu] release warn {ep}: {type(exc).__name__} {exc}", flush=True)
        self.clear_runtime()
        if reason == "error-reset":
            self._close_auth()

    def _cleanup_remote_job(self, base_url, hdr, jid, ext):
        if not base_url:
            return
        sess = self._http_session()
        for name in (f"in_{jid}{ext}", f"out_{jid}{ext}", f"job_{jid}.json", f"refine_status_{jid}.json", f"refine_{jid}.log"):
            try:
                sess.delete(f"{base_url}/api/contents/content/{name}", headers=hdr, timeout=(5, 10))
            except Exception:
                pass

    def maybe_release_idle(self):
        ep = self.cache.get("endpoint")
        last = float(self.cache.get("last_use") or 0)
        ttl = PREWARM_IDLE_TTL if self.cache.get("prewarm_only") else IDLE_TTL
        if ep and last and (time.time() - last >= ttl):
            self.release("prewarm-idle" if self.cache.get("prewarm_only") else "idle")

    def prewarm(self):
        """Allocate and warm deps + primary weights asynchronously when a user opens #refineModal."""
        had_ep = bool(self.cache.get("endpoint"))
        clear_prewarm_signal()
        print("[refine-gpu] prewarm requested by modal open", flush=True)
        machine, st, colab_rest = self.ensure_runtime(lambda _p, _m: True)
        if not had_ep or self.cache.get("endpoint") != machine.endpoint or not self.script_sha_uploaded:
            if not had_ep:
                self.cache["prewarm_only"] = True
                self._persist()
            rf = colab_rest.RuntimeFiles(st)
            self._upload_remote_script(rf)
            self._launch_remote(None, "refine_prewarm.log", prewarm=True)
            print(f"[refine-gpu] prewarm launched on {machine.endpoint} ({machine.accelerator.value})", flush=True)
        else:
            print(f"[refine-gpu] runtime already warm: {machine.endpoint} ({machine.accelerator.value})", flush=True)

    def sweep_orphans(self):
        try:
            cl, _ = self._auth_client()
            owned = self.cache.get("endpoint")
            for a in cl.list_assignments():
                if re.fullmatch(r"runtimes/rf-[0-9a-f]{16,24}", a.endpoint or "") and a.endpoint != owned:
                    cl.unassign(a.endpoint)
                    print(f"[refine-gpu] reclaimed orphan {a.endpoint}", flush=True)
        except Exception:
            pass

    def ensure_runtime(self, beat_cb):
        cl, colab_rest = self._auth_client()
        ep = self.cache.get("endpoint")
        if ep:
            try:
                machine = cl.get(ep)
                self.cache["last_use"] = time.time()
                self._persist()
                return machine, self._register_cli(machine), colab_rest
            except Exception as exc:
                status = getattr(getattr(exc, "response", None), "status_code", None)
                if status == 404:
                    print(f"[refine-gpu] cached runtime {ep} expired (404), allocating fresh GPU", flush=True)
                    self.clear_runtime()
                else:
                    raise

        now = time.time()
        ordered = [g for g in GPU_ORDER if self.sku_cooldown.get(g, 0) <= now]
        ordered += [g for g in GPU_ORDER if g not in ordered]
        last_err = "Colab GPU 暂无空闲资源"
        for acc in ordered:
            rt_name = "rf-" + uuid.uuid4().hex[:18]
            beat_cb(5, f"正在向云端申请 {acc} GPU 精修节点")
            try:
                op = cl.op(
                    cl.req(
                        "POST",
                        "v1beta/runtimes",
                        params={"runtimeId": rt_name, "requestId": str(uuid.uuid4())},
                        json={"runtimeSpec": {"variant": "VARIANT_GPU", "accelerator": acc, "shape": "SHAPE_STANDARD"}},
                    )
                )
                if op.get("error"):
                    err = op["error"]
                    reason = next((d.get("reason") for d in err.get("details", []) if d.get("reason")), str(err.get("code")))
                    print(f"[refine-gpu] {acc} refused: {reason}", flush=True)
                    self.sku_cooldown[acc] = time.time() + SKU_COOLDOWN_SEC
                    last_err = f"云端 {acc} 暂满（{reason}）"
                    time.sleep(3)
                    continue
                machine = cl.get("runtimes/" + rt_name)
                self.cache.update(endpoint=machine.endpoint, accelerator=machine.accelerator.value, last_use=time.time())
                self.script_sha_uploaded = ""
                self._persist()
                print(f"[refine-gpu] allocated {machine.endpoint} ({machine.accelerator.value})", flush=True)
                return machine, self._register_cli(machine), colab_rest
            except Exception as exc:
                code = getattr(getattr(exc, "response", None), "status_code", None)
                print(f"[refine-gpu] {acc} alloc error ({code}): {type(exc).__name__} {str(exc)[:140]}", flush=True)
                if code == 429:
                    time.sleep(6)
                else:
                    self.sku_cooldown[acc] = time.time() + SKU_COOLDOWN_SEC
                    time.sleep(2)
                last_err = f"云端 {acc} 申请受限（{code or type(exc).__name__}）"
        raise RuntimeError(last_err)

    def _upload_remote_script(self, rf):
        sha = hashlib.sha256(REMOTE_SCRIPT.read_bytes()).hexdigest()
        if self.script_sha_uploaded != sha:
            rf.upload(str(REMOTE_SCRIPT), "feimu_refine_remote.py")
            self.script_sha_uploaded = sha

    def _launch_remote(self, job_json_name, log_name, prewarm=False):
        arg = "'--prewarm'" if prewarm else f"'/content/{job_json_name}'"
        launcher = (
            "import subprocess, sys\n"
            f"log = open('/content/{log_name}', 'wb')\n"
            f"subprocess.Popen([sys.executable, '-u', '/content/feimu_refine_remote.py', {arg}], "
            "stdout=log, stderr=subprocess.STDOUT, start_new_session=True, cwd='/content', stdin=subprocess.DEVNULL)\n"
            "log.close()\n"
            "print('REFINE_LAUNCHED')\n"
        )
        with tempfile.NamedTemporaryFile("w", suffix=".py", dir=STATE_DIR, delete=False) as tf:
            tf.write(launcher)
            lp = Path(tf.name)
        env = os.environ.copy()
        env["HOME"] = str(STATE_DIR)
        env["GOOGLE_APPLICATION_CREDENTIALS"] = str(TOKEN_PATH)
        try:
            p = subprocess.run(
                [COLAB_CLI, "--auth", "adc", "--config", str(self.cli_cfg), "exec", "-s", self.sess_name, "--timeout", "90", "-f", str(lp)],
                env=env, capture_output=True, text=True, timeout=110, stdin=subprocess.DEVNULL,
            )
            if p.returncode != 0 or "REFINE_LAUNCHED" not in (p.stdout + p.stderr):
                raise RuntimeError(f"remote launch failed ({p.returncode}): {(p.stdout + p.stderr)[-300:]}")
        finally:
            lp.unlink(missing_ok=True)

    def run_job(self, job):
        import requests

        jid = job["id"]
        lease = job["lease"]
        is_img = (job.get("precision") or "") == "image-bf16"
        shots = json.loads(job.get("shots") or "[]")
        shot0 = shots[0] if shots and isinstance(shots[0], dict) else {}
        src_id = shot0.get("refine_source") or ""
        target_res = "4k" if (job.get("quality") == "refine_4k" or shot0.get("target_res") == "4k") else "2k"
        res_tag = target_res.upper()
        ctype = "image/png" if is_img else "video/mp4"
        ext = ".png" if is_img else ".mp4"
        t_start = time.monotonic()

        with ro_db() as c:
            src_row = c.execute("SELECT * FROM jobs WHERE id=?", (src_id,)).fetchone()
        if not src_row or src_row["state"] != "done":
            fail_or_requeue(jid, lease, "源作品不存在或尚未完成，无法无损精修", retryable=False)
            return
        src_local = media.ensure_local(DATA, src_row, KEYS)
        if not src_local or not src_local.is_file():
            fail_or_requeue(jid, lease, "源作品文件尚未就绪，请稍后重试", retryable=False)
            return

        last_beat = {"key": None, "mono": 0.0}

        def beat(pct, msg, force=False):
            norm_pct = max(0, min(99, int(pct)))
            norm_msg = str(msg or "")[:360]
            key = (norm_pct, norm_msg)
            now_m = time.monotonic()
            if not force and last_beat["key"] == key and (now_m - last_beat["mono"]) < HEARTBEAT_SEC:
                return check_job_lease(jid, lease)
            ok = update_job_progress(jid, lease, norm_pct, norm_msg)
            if ok:
                last_beat["key"] = key
                last_beat["mono"] = now_m
            return ok

        base_url = ""
        hdr = {}
        remote_touched = False
        try:
            machine, st, colab_rest = self.ensure_runtime(beat)
            self.cache["prewarm_only"] = False
            self._persist()
            hdr = {"X-Colab-Runtime-Proxy-Token": st.token}
            base_url = st.url.rstrip("/")
            rf = colab_rest.RuntimeFiles(st)
            self._upload_remote_script(rf)

            use_gcs = gcs_store.enabled(KEYS)
            src_url = dst_url = gcs_uri = ""
            local_in = local_out = ""
            if use_gcs:
                beat(8, f"正在同步源素材至云端高速通道（{res_tag}）")
                src_obj = media.media_object(src_id, is_img)
                if not media.gcs_ready(DATA, src_obj, KEYS):
                    gcs_store.upload_file(src_local, src_obj, content_type=ctype, keys=KEYS)
                    media._mark_synced(DATA, src_obj)
                dst_obj = media.media_object(jid, is_img)
                src_url = gcs_store.sign_url(src_obj, method="GET", expires=3600, keys=KEYS)
                dst_url = gcs_store.sign_url(dst_obj, method="PUT", expires=3600, content_type=ctype, keys=KEYS)
                gcs_uri = f"gcs://{gcs_store.bucket_name(KEYS)}/{dst_obj}"
            else:
                beat(8, "正在上传源素材至云端 GPU")
                rf.upload(str(src_local), f"in_{jid}{ext}")
                remote_touched = True
                local_in = f"/content/in_{jid}{ext}"
                local_out = f"/content/out_{jid}{ext}"

            status_name = f"refine_status_{jid}.json"
            job_name = f"job_{jid}.json"
            payload = {
                "job_id": jid,
                "is_img": is_img,
                "target_res": target_res,
                "src_url": src_url,
                "dst_url": dst_url,
                "ctype": ctype,
                "local_in": local_in,
                "local_out": local_out,
                "status_path": f"/content/{status_name}",
                "model_2k": MODEL_2K,
                "model_4k": MODEL_4K,
                "model_img": MODEL_IMG,
            }
            with tempfile.NamedTemporaryFile("w", suffix=".json", dir=STATE_DIR, delete=False) as jf:
                json.dump(payload, jf, ensure_ascii=False)
                jp = Path(jf.name)
            try:
                rf.upload(str(jp), job_name)
                remote_touched = True
            finally:
                jp.unlink(missing_ok=True)

            if not beat(10, f"已连接云端 {machine.accelerator.value} GPU，正在启动 {res_tag} 无损精修"):
                return
            self._launch_remote(job_name, f"refine_{jid}.log")

            # Poll status JSON every 2.5s until done/failed/cancelled/timeout
            sess = self._http_session()
            deadline = time.monotonic() + MAX_JOB_SEC
            missing_status_since = time.monotonic()
            poll_errs = 0
            last_meta = {}
            while True:
                time.sleep(2.5)
                if time.monotonic() > deadline:
                    raise RuntimeError("云端 GPU 精修超时，将自动重试")
                try:
                    r = sess.get(
                        f"{base_url}/api/contents/content/{status_name}",
                        headers=hdr, params={"content": "1", "format": "text"}, timeout=(10, 30),
                    )
                    poll_errs = 0
                except requests.RequestException as pe:
                    poll_errs += 1
                    print(f"[refine-gpu] job={jid} transient poll err ({poll_errs}/6): {type(pe).__name__}", flush=True)
                    if poll_errs >= 6:
                        raise
                    if not beat(last_meta.get("pct", 20), last_meta.get("msg") or f"GPU {res_tag} 无损精修中"):
                        print(f"[refine-gpu] job {jid} cancelled during poll error; releasing runtime", flush=True)
                        self.release("cancelled")
                        return
                    continue
                if r.status_code == 404:
                    if not beat(12, f"云端 {machine.accelerator.value} 正在初始化精修进程"):
                        print(f"[refine-gpu] job {jid} cancelled while starting; releasing runtime", flush=True)
                        self.release("cancelled")
                        return
                    if time.monotonic() - missing_status_since > 120:
                        raise RuntimeError("云端精修脚本未回报状态")
                    continue
                if r.status_code in (401, 403):
                    # Refresh runtime proxy token cleanly
                    machine = self._auth_client()[0].get(machine.endpoint)
                    st = self._register_cli(machine)
                    hdr = {"X-Colab-Runtime-Proxy-Token": st.token}
                    base_url = st.url.rstrip("/")
                    continue
                r.raise_for_status()
                raw_txt = r.json().get("content") or ""
                try:
                    st_obj = json.loads(raw_txt)
                except Exception:
                    continue
                last_meta = st_obj
                st_state = st_obj.get("state")
                if st_state == "running":
                    if not beat(st_obj.get("pct", 20), st_obj.get("msg") or f"GPU {res_tag} 无损精修中"):
                        print(f"[refine-gpu] job {jid} cancelled by user; releasing runtime", flush=True)
                        self.release("cancelled")
                        return
                elif st_state == "done":
                    break
                elif st_state == "failed":
                    raise RuntimeError(st_obj.get("error") or st_obj.get("msg") or "云端精修进程异常")

            beat(96, f"正在校验并入库 {res_tag} 无损成品", force=True)
            tmp_dir = DATA / "media"
            tmp_dir.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(prefix=f"put-rf-{jid[:8]}-", suffix=".part", dir=tmp_dir, delete=False) as tf:
                tmp_out = Path(tf.name)
            try:
                if use_gcs:
                    gcs_store.download_to(media.media_object(jid, is_img), tmp_out, keys=KEYS, timeout=300)
                else:
                    _download_runtime_file(sess, base_url, hdr, Path(local_out).name, tmp_out, prefer_mp4=not is_img)
                ok = finish_job(jid, lease, is_img, tmp_out, gcs_uri, target_res, last_meta, (time.monotonic() - t_start) * 1000)
                self.cache["last_use"] = time.time()
                self._persist()
                print(
                    f"[refine-gpu] DONE job={jid} res={res_tag} img={is_img} ok={ok} "
                    f"dim={last_meta.get('width')}x{last_meta.get('height')} gpu={last_meta.get('gpu')} "
                    f"elapsed={time.monotonic()-t_start:.1f}s",
                    flush=True,
                )
            finally:
                tmp_out.unlink(missing_ok=True)
        except Exception as exc:
            msg = str(exc)[:300]
            print(f"[refine-gpu] job={jid} failed: {type(exc).__name__} {msg}", flush=True)
            # Clear potentially hung/dead runtime on timeout/CUDA/transport failures so next retry allocates fresh
            if any(k in msg.lower() for k in ERROR_RESET_TOKENS):
                self.release("error-reset")
            fail_or_requeue(jid, lease, f"云端 GPU {res_tag} 无损精修失败：{msg}", retryable=True)
        finally:
            if remote_touched and self.cache.get("endpoint"):
                self._cleanup_remote_job(base_url, hdr, jid, ext)


def release_changed():
    try:
        return RELEASE_LINK.is_symlink() and Path(sys.argv[0]).resolve().parent != RELEASE_LINK.resolve()
    except OSError:
        return False


def main():
    os.umask(0o077)
    STATE_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    stopping = threading.Event()
    server.DATA = DATA
    server.KEYS = KEYS
    server.setup()

    wake_path = db_runtime.wake_socket_path(DATA, "refine_gpu")
    wake = db_runtime.WakeChannel(wake_path)
    try:
        wake.open()
    except OSError:
        wake = None
    _sig_once = [False]

    def _on_stop(*_):
        if not _sig_once[0]:
            _sig_once[0] = True
            stopping.set()
            if wake is not None:
                db_runtime.notify_wake(wake_path)

    signal.signal(signal.SIGTERM, _on_stop)
    signal.signal(signal.SIGINT, _on_stop)

    pool = ColabRefinePool()
    try:
        pool.sweep_orphans()
        print(f"[refine-gpu] started order={GPU_ORDER} idle={IDLE_TTL}s m2k={MODEL_2K} m4k={MODEL_4K} gcs={gcs_store.enabled(KEYS)}", flush=True)

        last_sweep = time.monotonic()
        while not stopping.is_set():
            try:
                job = claim_next_job()
                if job:
                    pool.run_job(job)
                    continue
                if prewarm_until() > time.time():
                    try:
                        pool.prewarm()
                    except Exception as pexc:
                        print(f"[refine-gpu] prewarm skipped: {type(pexc).__name__} {str(pexc)[:140]}", flush=True)
                        clear_prewarm_signal()
                    continue
                pool.maybe_release_idle()
                if time.monotonic() - last_sweep >= 180:
                    last_sweep = time.monotonic()
                    pool.sweep_orphans()
                if release_changed():
                    print("[refine-gpu] new release detected while idle; exiting for clean systemd restart", flush=True)
                    break
            except Exception as exc:
                print(f"[refine-gpu] loop error: {type(exc).__name__} {exc}", flush=True)
                stopping.wait(10)
            if stopping.is_set():
                break
            if wake is not None:
                try:
                    wake.wait(WAKE_WAIT_SEC)
                except OSError:
                    stopping.wait(WAKE_WAIT_SEC)
            else:
                stopping.wait(WAKE_WAIT_SEC)
    finally:
        if wake is not None:
            wake.close()
        pool.close()
        db_runtime.close_thread_connections()


if __name__ == "__main__":
    main()
