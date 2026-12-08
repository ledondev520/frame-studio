"""Colab runtime lifecycle, resident daemon prewarming, and async remote cleanup for refine_gpu_service."""
import concurrent.futures
import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

_CLEANUP_POOL = concurrent.futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix="refine-cleanup")


def build_daemon_launcher(
    svc, log_name, queue_dir=None, idle_exit=None,
    remote_script="/content/feimu_refine_remote.py", log_dir="/content", term_wait=5.0,
    prewarm_models=None,
):
    qdir = str(svc.RESIDENT_QUEUE_DIR if queue_dir is None else queue_dir)
    idle = str(svc.RESIDENT_IDLE_EXIT if idle_exit is None else idle_exit)
    log_path = str(Path(log_dir) / log_name)
    cmd_args = [str(remote_script), "--daemon", "--queue-dir", qdir, "--idle-exit", idle]
    if prewarm_models:
        pw_str = ",".join(prewarm_models) if isinstance(prewarm_models, (list, tuple)) else str(prewarm_models)
        if pw_str.strip():
            cmd_args += ["--prewarm-models", pw_str.strip()]
    return (
        "import json, os, signal, subprocess, sys, time\nfrom pathlib import Path\n"
        f"q = Path({qdir!r}); (q / 'pending').mkdir(parents=True, exist_ok=True); (q / 'processing').mkdir(parents=True, exist_ok=True)\n"
        "df = q / 'daemon.json'\n"
        "if df.is_file():\n"
        "    try:\n"
        "        pid = int(json.loads(df.read_text()).get('pid') or 0)\n"
        "        if pid > 1 and pid != os.getpid():\n"
        "            os.kill(pid, signal.SIGTERM)\n"
        f"            dl = time.monotonic() + {float(term_wait)!r}\n"
        "            while time.monotonic() < dl:\n"
        "                try: os.kill(pid, 0)\n"
        "                except (ProcessLookupError, PermissionError): break\n"
        "                time.sleep(0.1)\n"
        "            else:\n"
        "                try:\n"
        "                    os.kill(pid, signal.SIGKILL)\n"
        "                    kd = time.monotonic() + 2.0\n"
        "                    while time.monotonic() < kd:\n"
        "                        os.kill(pid, 0); time.sleep(0.1)\n"
        "                except (ProcessLookupError, PermissionError): pass\n"
        "    except Exception: pass\n"
        "    df.unlink(missing_ok=True)\n"
        "(q / 'stop').unlink(missing_ok=True)\n"
        f"log = open({log_path!r}, 'wb')\n"
        f"subprocess.Popen([sys.executable, '-u', *{cmd_args!r}], "
        f"stdout=log, stderr=subprocess.STDOUT, start_new_session=True, cwd={str(log_dir)!r}, stdin=subprocess.DEVNULL)\n"
        "log.close(); print('REFINE_LAUNCHED')\n"
    )


def submit_cleanup(fn, *args):
    """Run non-critical remote/GCS cleanup off the main job loop so back-to-back jobs claim immediately."""
    try:
        return _CLEANUP_POOL.submit(fn, *args)
    except RuntimeError:
        try:
            fn(*args)
        except Exception:
            pass
        return None


def cleanup_remote_files(sess, base_url, hdr, jid, ext, minimal=False):
    if not base_url:
        return
    names = (
        (f"refine_status_{jid}.json", f"refine_{jid}.log")
        if minimal else
        (
            f"in_{jid}{ext}", f"out_{jid}{ext}", f"job_{jid}.json",
            f"refine_queue/pending/job_{jid}.json", f"refine_status_{jid}.json", f"refine_{jid}.log",
        )
    )
    for name in names:
        try:
            sess.delete(f"{base_url}/api/contents/content/{name}", headers=hdr, timeout=(5, 10))
        except Exception:
            pass


class ColabRefinePoolMixin:
    """Colab runtime allocation, resident daemon prewarming, and remote transport helpers."""

    def _svc(self):
        import refine_gpu_service
        return refine_gpu_service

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

        svc = self._svc()
        if not svc.TOKEN_PATH.is_file():
            raise RuntimeError(f"Colab token missing: {svc.TOKEN_PATH}")
        mtime = svc.TOKEN_PATH.stat().st_mtime_ns
        if self._auth_client_cached is not None and self._auth_token_mtime == mtime:
            return self._auth_client_cached, colab_rest
        self._close_auth()
        from google.auth.transport.requests import AuthorizedSession
        from google.oauth2.credentials import Credentials

        auth = AuthorizedSession(Credentials.from_authorized_user_file(str(svc.TOKEN_PATH)))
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
        self._svc().save_json(self.state_file, self.cache)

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

    def _cleanup_remote_job(self, base_url, hdr, jid, ext, async_cleanup=True, minimal=False):
        if not base_url:
            return
        sess = self._http_session()
        if async_cleanup:
            submit_cleanup(cleanup_remote_files, sess, base_url, dict(hdr), jid, ext, minimal)
        else:
            cleanup_remote_files(sess, base_url, hdr, jid, ext, minimal=minimal)

    def maybe_release_idle(self):
        svc = self._svc()
        ep = self.cache.get("endpoint")
        last = float(self.cache.get("last_use") or 0)
        ttl = svc.PREWARM_IDLE_TTL if self.cache.get("prewarm_only") else svc.IDLE_TTL
        if ep and last and (svc.time.time() - last >= ttl):
            self.release("prewarm-idle" if self.cache.get("prewarm_only") else "idle")

    def prewarm(self):
        """Allocate runtime and launch resident daemon with VRAM model prewarming on #refineModal open."""
        svc = self._svc()
        had_ep = bool(self.cache.get("endpoint"))
        svc.clear_prewarm_signal()
        print("[refine-gpu] prewarm requested by modal open", flush=True)
        machine, st, colab_rest = self.ensure_runtime(lambda _p, _m: True)
        hdr = {"X-Colab-Runtime-Proxy-Token": st.token}
        base_url = st.url.rstrip("/")
        rf = colab_rest.RuntimeFiles(st)
        self._upload_remote_script(rf)
        if not had_ep:
            self.cache["prewarm_only"] = True
            self._persist()
        if svc.resident_enabled():
            if not self._check_daemon_ready(base_url, hdr, self.script_sha_uploaded):
                pw_models = (svc.MODEL_2K, svc.MODEL_IMG)
                self._launch_remote(None, "refine_daemon.log", daemon=True, prewarm_models=pw_models)
                print(f"[refine-gpu] resident daemon prewarm launched on {machine.endpoint} ({machine.accelerator.value})", flush=True)
            else:
                print(f"[refine-gpu] resident daemon already warm: {machine.endpoint} ({machine.accelerator.value})", flush=True)
        elif not had_ep or self.cache.get("endpoint") != machine.endpoint:
            self._launch_remote(None, "refine_prewarm.log", prewarm=True)
            print(f"[refine-gpu] prewarm launched on {machine.endpoint} ({machine.accelerator.value})", flush=True)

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
        svc = self._svc()
        cl, colab_rest = self._auth_client()
        ep = self.cache.get("endpoint")
        if ep:
            try:
                machine = cl.get(ep)
                self.cache["last_use"] = svc.time.time()
                self._persist()
                return machine, self._register_cli(machine), colab_rest
            except Exception as exc:
                status = getattr(getattr(exc, "response", None), "status_code", None)
                if status == 404:
                    print(f"[refine-gpu] cached runtime {ep} expired (404), allocating fresh GPU", flush=True)
                    self.clear_runtime()
                else:
                    raise

        now = svc.time.time()
        ordered = [g for g in svc.GPU_ORDER if self.sku_cooldown.get(g, 0) <= now]
        ordered += [g for g in svc.GPU_ORDER if g not in ordered]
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
                    self.sku_cooldown[acc] = svc.time.time() + svc.SKU_COOLDOWN_SEC
                    last_err = f"云端 {acc} 暂满（{reason}）"
                    svc.time.sleep(3)
                    continue
                machine = cl.get("runtimes/" + rt_name)
                self.cache.update(endpoint=machine.endpoint, accelerator=machine.accelerator.value, last_use=svc.time.time())
                self.script_sha_uploaded = ""
                self._persist()
                print(f"[refine-gpu] allocated {machine.endpoint} ({machine.accelerator.value})", flush=True)
                return machine, self._register_cli(machine), colab_rest
            except Exception as exc:
                code = getattr(getattr(exc, "response", None), "status_code", None)
                print(f"[refine-gpu] {acc} alloc error ({code}): {type(exc).__name__} {str(exc)[:140]}", flush=True)
                if code == 429:
                    svc.time.sleep(6)
                else:
                    self.sku_cooldown[acc] = svc.time.time() + svc.SKU_COOLDOWN_SEC
                    svc.time.sleep(2)
                last_err = f"云端 {acc} 申请受限（{code or type(exc).__name__}）"
        raise RuntimeError(last_err)

    def _upload_remote_script(self, rf):
        svc = self._svc()
        sha = hashlib.sha256(svc.REMOTE_SCRIPT.read_bytes()).hexdigest()
        if self.script_sha_uploaded != sha:
            rf.upload(str(svc.REMOTE_SCRIPT), "feimu_refine_remote.py")
            self.script_sha_uploaded = sha

    def _check_daemon_ready(self, base_url, hdr, want_sha):
        if not base_url or not want_sha:
            return False
        try:
            r = self._http_session().get(
                f"{base_url}/api/contents/content/refine_queue/daemon.json",
                headers=hdr, params={"content": "1", "format": "text"}, timeout=(5, 10),
            )
            if r.status_code != 200:
                return False
            info = json.loads(r.json().get("content") or "{}")
            return (
                info.get("status") in ("ready", "starting", "busy")
                and info.get("script_sha") == want_sha
                and abs(time.time() - float(info.get("ts") or 0)) < 90.0
            )
        except Exception:
            return False

    def _probe_resident_fallback(self, base_url, hdr, job_name):
        """Delete pending file and check processing dir before one-shot fallback ('clear'|'claimed'|'unknown')."""
        sess = self._http_session()
        try:
            dr = sess.delete(f"{base_url}/api/contents/content/refine_queue/pending/{job_name}", headers=hdr, timeout=(5, 10))
            if getattr(dr, "status_code", 204) not in (200, 204, 404):
                return "unknown"
            pr = sess.get(f"{base_url}/api/contents/content/refine_queue/processing/{job_name}", headers=hdr, params={"content": "0"}, timeout=(5, 10))
            return "claimed" if pr.status_code == 200 else ("clear" if pr.status_code == 404 else "unknown")
        except Exception:
            return "unknown"

    def _delete_gcs_object_quiet(self, obj, async_delete=False):
        if not obj:
            return
        svc = self._svc()

        def _do():
            try:
                del_url = svc.gcs_store.sign_url(obj, method="DELETE", expires=300, keys=svc.KEYS)
                if self._http is not None:
                    self._http.delete(del_url, timeout=(5, 15))
                else:
                    import requests
                    requests.delete(del_url, timeout=(5, 15))
            except Exception:
                pass

        if async_delete:
            submit_cleanup(_do)
        else:
            _do()

    def _upload_json_file(self, rf, payload, remote_name):
        svc = self._svc()
        with tempfile.NamedTemporaryFile("w", suffix=".json", dir=svc.STATE_DIR, delete=False) as jf:
            json.dump(payload, jf, ensure_ascii=False)
            jp = Path(jf.name)
        try:
            rf.upload(str(jp), remote_name)
        finally:
            jp.unlink(missing_ok=True)

    @staticmethod
    def _build_daemon_launcher(log_name, queue_dir=None, idle_exit=None, remote_script="/content/feimu_refine_remote.py", log_dir="/content", term_wait=5.0, prewarm_models=None):
        import refine_gpu_service
        return build_daemon_launcher(
            refine_gpu_service, log_name, queue_dir=queue_dir, idle_exit=idle_exit,
            remote_script=remote_script, log_dir=log_dir, term_wait=term_wait, prewarm_models=prewarm_models,
        )

    def _launch_remote(self, job_json_name, log_name, prewarm=False, daemon=False, prewarm_models=None):
        svc = self._svc()
        if daemon:
            launcher = self._build_daemon_launcher(log_name, prewarm_models=prewarm_models)
        else:
            arg = "'--prewarm'" if prewarm else f"'/content/{job_json_name}'"
            launcher = (
                "import subprocess, sys\n"
                f"log = open('/content/{log_name}', 'wb')\n"
                f"subprocess.Popen([sys.executable, '-u', '/content/feimu_refine_remote.py', {arg}], "
                "stdout=log, stderr=subprocess.STDOUT, start_new_session=True, cwd='/content', stdin=subprocess.DEVNULL)\n"
                "log.close()\n"
                "print('REFINE_LAUNCHED')\n"
            )
        with tempfile.NamedTemporaryFile("w", suffix=".py", dir=svc.STATE_DIR, delete=False) as tf:
            tf.write(launcher)
            lp = Path(tf.name)
        env = os.environ.copy()
        env["HOME"] = str(svc.STATE_DIR)
        env["GOOGLE_APPLICATION_CREDENTIALS"] = str(svc.TOKEN_PATH)
        try:
            p = subprocess.run(
                [svc.COLAB_CLI, "--auth", "adc", "--config", str(self.cli_cfg), "exec", "-s", self.sess_name, "--timeout", "90", "-f", str(lp)],
                env=env, capture_output=True, text=True, timeout=110, stdin=subprocess.DEVNULL,
            )
            if p.returncode != 0 or "REFINE_LAUNCHED" not in (p.stdout + p.stderr):
                raise RuntimeError(f"remote launch failed ({p.returncode}): {(p.stdout + p.stderr)[-300:]}")
        finally:
            lp.unlink(missing_ok=True)

    def _dispatch_remote_job(self, rf, base_url, hdr, payload, job_name, jid):
        svc = self._svc()
        if svc.resident_enabled() and self.script_sha_uploaded:
            try:
                reused = self._check_daemon_ready(base_url, hdr, self.script_sha_uploaded)
                if not reused:
                    self._launch_remote(None, "refine_daemon.log", daemon=True)
                self._upload_json_file(rf, payload, f"refine_queue/pending/{job_name}")
                return "resident", reused
            except Exception as dexc:
                print(f"[refine-gpu] job={jid} resident dispatch fallback to one-shot: {type(dexc).__name__} {str(dexc)[:140]}", flush=True)
        self._upload_json_file(rf, payload, job_name)
        self._launch_remote(job_name, f"refine_{jid}.log")
        return "oneshot", False
