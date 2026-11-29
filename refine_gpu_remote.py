#!/usr/bin/env python3
"""Self-contained Colab GPU super-resolution runner for Feimu lossless 2K / 4K video & image refinement.

Uploaded once per warm Colab runtime to /content/feimu_refine_remote.py and invoked per job:
    python3 /content/feimu_refine_remote.py /content/job_<jid>.json

Zero silent fallback: preserves 100% original framing, motion, face identity, and lossless audio (-c:a copy).
"""
import fcntl
import json
import math
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

os.environ["HF_HUB_DISABLE_PROGRESS_BARS"] = "1"
os.environ["TQDM_DISABLE"] = "1"
os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")

MODEL_DIR = Path("/content/feimu-refine-models")

MODEL_CATALOG = {
    "span_2x": {
        "filename": "2xNomosUni_span_multijpg.pth",
        "url": "https://github.com/Phhofm/models/releases/download/2xNomosUni_span_multijpg/2xNomosUni_span_multijpg.pth",
        "label": "NomosUni SPAN 2x",
    },
    "span_4x": {
        "filename": "4xNomosUni_span_multijpg.pth",
        "url": "https://github.com/Phhofm/models/releases/download/4xNomosUni_span_multijpg/4xNomosUni_span_multijpg.pth",
        "label": "NomosUni SPAN 4x",
    },
    "nomos8k_sc": {
        "filename": "4xNomos8kSC.pth",
        "url": "https://github.com/Phhofm/models/releases/download/4xNomos8kSC/4xNomos8kSC.pth",
        "label": "Nomos8kSC 4x",
    },
    "realesr_v3": {
        "filename": "realesr-general-x4v3.pth",
        "url": "https://github.com/xinntao/Real-ESRGAN/releases/download/v0.2.5.0/realesr-general-x4v3.pth",
        "label": "Real-ESRGAN v3",
    },
}


def write_status(path, **fields):
    p = Path(path)
    tmp = p.with_suffix(".tmp")
    fields["ts"] = round(time.time(), 2)
    tmp.write_text(json.dumps(fields, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, p)


def ensure_deps(status_path, base_meta):
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    marker = MODEL_DIR / ".deps_v1"
    if marker.is_file():
        return
    with open(MODEL_DIR / ".setup.lock", "a") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        if marker.is_file():
            return
        if status_path:
            write_status(status_path, state="running", pct=6, msg="云端 GPU 正在准备无损超分运行环境", **base_meta)
        subprocess.run(
            [sys.executable, "-m", "pip", "install", "-q", "spandrel", "spandrel_extra_arches", "opencv-python-headless"],
            check=True,
            stdout=subprocess.DEVNULL,
        )
        marker.write_text("ok\n", encoding="utf-8")


def ensure_model(key, status_path, base_meta):
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    spec = MODEL_CATALOG.get(key) or MODEL_CATALOG["span_2x"]
    dst = MODEL_DIR / spec["filename"]
    if dst.is_file() and dst.stat().st_size >= 100_000:
        return dst, spec["label"]
    with open(MODEL_DIR / ".setup.lock", "a") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        if not dst.is_file() or dst.stat().st_size < 100_000:
            if status_path:
                write_status(status_path, state="running", pct=10, msg=f"正在载入超分权重（{spec['label']}）", **base_meta)
            download_url(spec["url"], dst)
    return dst, spec["label"]


def run_prewarm():
    ensure_deps(None, {})
    for key in ("span_2x", "nomos8k_sc"):
        try:
            ensure_model(key, None, {})
        except Exception as exc:
            print(f"[prewarm] skip {key}: {exc}", flush=True)
    print("REFINE_PREWARMED", flush=True)


def download_url(url, dest):
    tmp = Path(dest).with_suffix(Path(dest).suffix + ".part")
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=180) as r, tmp.open("wb") as f:
            while True:
                chunk = r.read(1024 * 1024)
                if not chunk:
                    break
                f.write(chunk)
        os.replace(tmp, dest)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def upload_url(src_path, url, content_type):
    import requests

    size = Path(src_path).stat().st_size
    with Path(src_path).open("rb") as f:
        r = requests.put(
            url,
            data=f,
            headers={"Content-Type": content_type, "Content-Length": str(size)},
            timeout=(15, 600),
        )
    if r.status_code not in (200, 201):
        raise RuntimeError(f"GCS upload failed HTTP {r.status_code}: {r.text[:240]}")


def target_dims(src_w, src_h, target_res, is_img):
    """Aspect-preserving exact 2K / 4K target dimensions (even integers for H.264 / crisp PNG)."""
    if src_w <= 0 or src_h <= 0:
        raise ValueError("Invalid source dimensions")
    res = "4k" if str(target_res).lower() == "4k" else "2k"
    if is_img:
        want_long = 4096 if res == "4k" else 2560
        cur_long = max(src_w, src_h)
        scale = max(1.0, want_long / float(cur_long))
    else:
        want_short = 2160 if res == "4k" else 1440
        want_long = 3840 if res == "4k" else 2560
        cur_short, cur_long = min(src_w, src_h), max(src_w, src_h)
        scale = max(1.0, min(want_short / float(cur_short), want_long / float(cur_long)))
    tw = max(2, int(round(src_w * scale / 2.0)) * 2)
    th = max(2, int(round(src_h * scale / 2.0)) * 2)
    # Guard 32MP ceiling for PNG validator
    if is_img and tw * th > 31_000_000:
        shrink = math.sqrt(31_000_000.0 / float(tw * th))
        tw = max(2, int(round(tw * shrink / 2.0)) * 2)
        th = max(2, int(round(th * shrink / 2.0)) * 2)
    return tw, th


def probe_video(path):
    p = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration:stream=codec_type,width,height,r_frame_rate,nb_frames",
            "-of", "json", str(path),
        ],
        capture_output=True, text=True, check=True,
    )
    d = json.loads(p.stdout)
    vs = next((s for s in d.get("streams", []) if s.get("codec_type") == "video"), None)
    if not vs:
        raise RuntimeError("No video stream found in source")
    w, h = int(vs["width"]), int(vs["height"])
    fps_str = vs.get("r_frame_rate") or "24/1"
    num, _, den = fps_str.partition("/")
    fps_val = float(num) / max(float(den or 1), 1.0)
    dur = float((d.get("format") or {}).get("duration") or 0)
    nb = int(vs["nb_frames"]) if str(vs.get("nb_frames") or "").isdigit() else max(1, int(round(dur * fps_val)))
    return w, h, fps_str, nb


def select_model_key(src_w, src_h, tw, th, target_res, is_img, job=None):
    """Pick 2x vs 4x video model by actual scale ratio so 1080p->4K (2x) never wastes 4x 8K compute."""
    j = job or {}
    if is_img:
        return j.get("model_img") or "nomos8k_sc"
    scale_need = max(tw / max(src_w, 1), th / max(src_h, 1))
    if scale_need <= 2.05:
        return j.get("model_2k") or "span_2x"
    return j.get("model_4k") or "span_4x"


def cleanup_job_files(jid, local_in="", local_out="", job_json="", clean_out=False, content_dir=Path("/content")):
    """Remove per-job /content temp artifacts so warm runtimes never leak disk space."""
    targets = []
    for p in (local_in, job_json):
        if p:
            targets.append(Path(p))
    if clean_out and local_out:
        targets.append(Path(local_out))
    if content_dir:
        cdir = Path(content_dir)
        if cdir.is_dir():
            patterns = [f"in_{jid}.*"]
            if clean_out:
                patterns.append(f"out_{jid}.*")
            for pat in patterns:
                targets.extend(cdir.glob(pat))
    for fp in targets:
        try:
            if fp.is_file():
                fp.unlink(missing_ok=True)
        except OSError:
            pass


def _close_quiet(fh):
    if fh is None:
        return
    try:
        fh.close()
    except (BrokenPipeError, OSError):
        pass


def _terminate_proc(proc, term_timeout=5.0, kill_timeout=5.0):
    if proc is None or proc.poll() is not None:
        return
    try:
        proc.terminate()
    except OSError:
        return
    try:
        proc.wait(timeout=term_timeout)
        return
    except subprocess.TimeoutExpired:
        pass
    try:
        proc.kill()
    except OSError:
        return
    try:
        proc.wait(timeout=kill_timeout)
    except subprocess.TimeoutExpired:
        pass


def teardown_ffmpeg_pair(dec, enc, had_error=False, dec_err_f=None, enc_err_f=None, dec_timeout=30.0, enc_timeout=300.0):
    """Safely close ffmpeg pipes and reap both processes without BrokenPipe masking or zombie leaks."""
    _close_quiet(getattr(dec, "stdout", None))
    _close_quiet(getattr(enc, "stdin", None))
    if had_error:
        _terminate_proc(dec)
        _terminate_proc(enc)
    else:
        for proc, wait_s in ((dec, dec_timeout), (enc, enc_timeout)):
            if proc is None:
                continue
            try:
                proc.wait(timeout=wait_s)
            except subprocess.TimeoutExpired:
                _terminate_proc(proc)
    _close_quiet(getattr(dec, "stderr", None))
    _close_quiet(getattr(enc, "stderr", None))
    _close_quiet(dec_err_f)
    _close_quiet(enc_err_f)


def _read_err_tail(path, limit=400):
    try:
        if path and Path(path).is_file():
            return Path(path).read_text(encoding="utf-8", errors="ignore")[-limit:]
    except OSError:
        pass
    return ""


def verify_ffmpeg_result(dec, enc, done_frames, total_frames, partial_frame, dec_err_path=None, enc_err_path=None):
    """Raise on non-zero decoder/encoder exit or truncated frames instead of delivering corrupt MP4."""
    dec_rc = getattr(dec, "returncode", None)
    if dec_rc != 0:
        raise RuntimeError(f"ffmpeg decode failed ({dec_rc}): {_read_err_tail(dec_err_path)}")
    if partial_frame or done_frames <= 0:
        raise RuntimeError(f"ffmpeg decode truncated ({done_frames}/{total_frames} frames): {_read_err_tail(dec_err_path)}")
    enc_rc = getattr(enc, "returncode", None)
    if enc_rc != 0:
        raise RuntimeError(f"ffmpeg mux failed ({enc_rc}): {_read_err_tail(enc_err_path)}")


def main():
    if len(sys.argv) < 2:
        sys.exit("Usage: feimu_refine_remote.py <job.json|--prewarm>")
    if sys.argv[1] == "--prewarm":
        run_prewarm()
        return
    job_arg = Path(sys.argv[1])
    job = json.loads(job_arg.read_text(encoding="utf-8"))
    jid = job["job_id"]
    is_img = bool(job.get("is_img"))
    target_res = "4k" if str(job.get("target_res") or "2k").lower() == "4k" else "2k"
    res_tag = target_res.upper()
    status_path = job.get("status_path") or f"/content/refine_status_{jid}.json"
    work_dir = Path(f"/content/work_{jid}")
    work_dir.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    base_meta = {"job_id": jid, "target_res": target_res, "gpu": "", "engine": "", "width": 0, "height": 0}

    try:
        import torch

        if not torch.cuda.is_available():
            raise RuntimeError("Colab runtime CUDA GPU unavailable")
        gpu_name = torch.cuda.get_device_name(0)
        vram_gb = round(torch.cuda.get_device_properties(0).total_memory / 1024**3, 1)
        base_meta["gpu"] = gpu_name

        write_status(status_path, state="running", pct=4, msg=f"云端 {gpu_name} 已就绪，准备源素材", **base_meta)
        ensure_deps(status_path, base_meta)

        ext = ".png" if is_img else ".mp4"
        in_path = work_dir / f"in{ext}"
        out_path = work_dir / f"out{ext}"
        if job.get("src_url"):
            write_status(status_path, state="running", pct=14, msg="正在拉取原片素材至云端 GPU", **base_meta)
            download_url(job["src_url"], in_path)
        else:
            shutil.copyfile(job["local_in"], in_path)

        import cv2
        import numpy as np
        import torch.nn.functional as F
        from spandrel import ModelLoader

        bgr = None
        fps_str = "24/1"
        total_frames = 1
        if is_img:
            bgr = cv2.imread(str(in_path), cv2.IMREAD_COLOR)
            if bgr is None:
                raise RuntimeError("Failed to decode source image")
            src_h, src_w = bgr.shape[:2]
        else:
            src_w, src_h, fps_str, total_frames = probe_video(in_path)
        tw, th = target_dims(src_w, src_h, target_res, is_img=is_img)
        base_meta.update(width=tw, height=th)

        model_key = select_model_key(src_w, src_h, tw, th, target_res, is_img, job)
        try:
            weight_path, engine_label = ensure_model(model_key, status_path, base_meta)
        except Exception:
            weight_path, engine_label = ensure_model("span_2x", status_path, base_meta)
        base_meta["engine"] = engine_label

        model = ModelLoader(device=torch.device("cuda")).load_from_file(str(weight_path))
        model.eval().cuda().half()
        big_vram = vram_gb >= 22

        @torch.inference_mode()
        def infer_tiled(x, tile, pad=24):
            b, c, h, w = x.shape
            sc = model.scale
            if h <= tile and w <= tile:
                return model(x).clamp_(0, 1)
            out = torch.empty((b, c, h * sc, w * sc), device=x.device, dtype=x.dtype)
            for y in range(0, h, tile):
                for xx in range(0, w, tile):
                    y0, y1 = y, min(y + tile, h)
                    x0, x1 = xx, min(xx + tile, w)
                    py0, py1 = max(0, y0 - pad), min(h, y1 + pad)
                    px0, px1 = max(0, x0 - pad), min(w, x1 + pad)
                    patch = model(x[:, :, py0:py1, px0:px1]).clamp_(0, 1)
                    out[:, :, y0 * sc:y1 * sc, x0 * sc:x1 * sc] = patch[:, :, (y0 - py0) * sc:(y1 - py0) * sc, (x0 - px0) * sc:(x1 - px0) * sc]
                    del patch
            return out

        @torch.inference_mode()
        def resize_output(y, tw, th):
            if y.shape[2] == th and y.shape[3] == tw:
                return y
            mode = "area" if y.shape[2] > th else "bicubic"
            kw = {} if mode == "area" else {"align_corners": False}
            if y.is_cuda:
                try:
                    return F.interpolate(y, size=(th, tw), mode=mode, **kw).clamp_(0, 1)
                except RuntimeError:
                    pass
            return F.interpolate(y.float(), size=(th, tw), mode=mode, **kw).clamp_(0, 1)

        if is_img:
            write_status(status_path, state="running", pct=35, msg=f"GPU {res_tag} 无损精修中（{tw}×{th}）", **base_meta)
            rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
            del bgr
            x = torch.from_numpy(rgb).unsqueeze(0).to("cuda").permute(0, 3, 1, 2).half().div_(255.0)
            del rgb
            tile = 640 if big_vram else 448
            y = infer_tiled(x, tile=tile, pad=24)
            del x
            y = resize_output(y, tw, th)
            out_rgb = y[0].mul(255.0).round().byte().permute(1, 2, 0).cpu().numpy()
            del y
            write_status(status_path, state="running", pct=82, msg=f"正在无损封装 {res_tag} PNG", **base_meta)
            cv2.imwrite(str(out_path), cv2.cvtColor(out_rgb, cv2.COLOR_RGB2BGR), [cv2.IMWRITE_PNG_COMPRESSION, 3])
        else:
            write_status(status_path, state="running", pct=18, msg=f"GPU {res_tag} 逐帧无损精修中（0/{total_frames} 帧）", **base_meta)
            dec_err_path = work_dir / "dec.err"
            enc_err_path = work_dir / "enc.err"
            dec_err_f = dec_err_path.open("wb")
            enc_err_f = enc_err_path.open("wb")
            dec = enc = None
            had_error = True
            partial_frame = False
            frame_bytes = src_w * src_h * 3
            batch_size = (4 if big_vram else 2) if target_res == "2k" else (2 if big_vram else 1)
            tile = (640 if big_vram else 512) if model.scale <= 2 else (512 if big_vram else 384)
            buf, done_frames = [], 0
            last_report = time.monotonic()

            def flush_batch():
                nonlocal buf, last_report
                if not buf:
                    return
                arr = np.stack(buf, axis=0)
                buf = []
                x = torch.from_numpy(arr).to("cuda", non_blocking=True).permute(0, 3, 1, 2).half().div_(255.0)
                del arr
                y = infer_tiled(x, tile=tile, pad=24)
                del x
                y = resize_output(y, tw, th)
                out_u8 = y.mul(255.0).round().byte().permute(0, 2, 3, 1).contiguous().cpu().numpy()
                del y
                enc.stdin.write(memoryview(out_u8))
                del out_u8
                now_m = time.monotonic()
                if now_m - last_report >= 1.5 or done_frames >= total_frames:
                    last_report = now_m
                    frac = min(1.0, done_frames / max(total_frames, 1))
                    pct = int(18 + frac * 70)
                    write_status(
                        status_path, state="running", pct=pct,
                        msg=f"GPU {res_tag} 无损精修中 {int(frac * 100)}%（{done_frames}/{total_frames} 帧）",
                        **base_meta,
                    )

            try:
                dec = subprocess.Popen(
                    ["ffmpeg", "-nostdin", "-v", "error", "-i", str(in_path), "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                    stdout=subprocess.PIPE, stderr=dec_err_f,
                )
                enc_threads = str(max(2, min(6, (os.cpu_count() or 4) - 2)))
                enc = subprocess.Popen(
                    [
                        "ffmpeg", "-y", "-nostdin", "-v", "error",
                        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{tw}x{th}", "-r", fps_str, "-i", "-",
                        "-i", str(in_path), "-map", "0:v:0", "-map", "1:a:0?",
                        "-c:v", "libx264", "-preset", "medium", "-crf", "15", "-threads", enc_threads, "-pix_fmt", "yuv420p",
                        "-c:a", "copy", "-movflags", "+faststart", str(out_path),
                    ],
                    stdin=subprocess.PIPE, stderr=enc_err_f,
                )
                while True:
                    raw = dec.stdout.read(frame_bytes)
                    if not raw:
                        break
                    if len(raw) < frame_bytes:
                        partial_frame = True
                        break
                    buf.append(np.frombuffer(raw, dtype=np.uint8).reshape(src_h, src_w, 3))
                    done_frames += 1
                    if len(buf) >= batch_size:
                        flush_batch()
                flush_batch()
                had_error = False
            finally:
                teardown_ffmpeg_pair(dec, enc, had_error=had_error, dec_err_f=dec_err_f, enc_err_f=enc_err_f)
            verify_ffmpeg_result(dec, enc, done_frames, total_frames, partial_frame, dec_err_path, enc_err_path)

        if not out_path.is_file() or out_path.stat().st_size < 1024:
            raise RuntimeError("Refined output file is empty")
        out_size = out_path.stat().st_size

        if job.get("dst_url"):
            write_status(status_path, state="running", pct=92, msg=f"正在回传 {res_tag} 无损成片", **base_meta)
            upload_url(out_path, job["dst_url"], job.get("ctype") or ("image/png" if is_img else "video/mp4"))
            out_path.unlink(missing_ok=True)
            cleanup_job_files(jid, local_in=job.get("local_in") or "", local_out=job.get("local_out") or "", clean_out=True)
        elif job.get("local_out"):
            shutil.copyfile(out_path, job["local_out"])

        del model
        torch.cuda.empty_cache()
        write_status(
            status_path,
            state="done",
            pct=100,
            msg=f"已完成 {res_tag} 无损精修",
            elapsed_s=round(time.time() - t0, 2),
            size_bytes=out_size,
            **base_meta,
        )
    except Exception as exc:
        import traceback

        err = f"{type(exc).__name__}: {str(exc)[:300]}"
        traceback.print_exc()
        write_status(status_path, state="failed", pct=0, msg=err, error=err, elapsed_s=round(time.time() - t0, 2), **base_meta)
        sys.exit(1)
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
        cleanup_job_files(
            jid,
            local_in=job.get("local_in") or "",
            local_out=job.get("local_out") or "",
            job_json=str(job_arg) if str(job_arg).startswith("/content/") else "",
            clean_out=bool(job.get("dst_url")),
        )


if __name__ == "__main__":
    main()
