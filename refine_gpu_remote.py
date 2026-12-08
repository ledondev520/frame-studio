#!/usr/bin/env python3
"""Self-contained Colab GPU super-resolution runner for Feimu lossless 2K / 4K video & image refinement.
Uploaded once per warm Colab runtime to /content/feimu_refine_remote.py and invoked per job:
    python3 /content/feimu_refine_remote.py /content/job_<jid>.json
    python3 /content/feimu_refine_remote.py --job-file /content/job_<jid>.json
    python3 /content/feimu_refine_remote.py --daemon --queue-dir /content/refine_queue --idle-exit 900 [--prewarm-models span_2x,nomos8k_sc]
Zero silent fallback: preserves 100% original framing, motion, face identity, and lossless audio (-c:a copy).
"""
from collections import OrderedDict
import contextlib, fcntl, gc, hashlib, json, math, os, queue, shutil, signal, subprocess, sys, threading, time, urllib.request
from pathlib import Path
os.environ["HF_HUB_DISABLE_PROGRESS_BARS"] = "1"
os.environ["TQDM_DISABLE"] = "1"
os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")
MODEL_DIR = Path("/content/feimu-refine-models")
MODEL_CATALOG = {
    "span_2x": {"filename": "2xNomosUni_span_multijpg.pth", "url": "https://github.com/Phhofm/models/releases/download/2xNomosUni_span_multijpg/2xNomosUni_span_multijpg.pth", "label": "NomosUni SPAN 2x"},
    "span_4x": {"filename": "4xNomosUni_span_multijpg.pth", "url": "https://github.com/Phhofm/models/releases/download/4xNomosUni_span_multijpg/4xNomosUni_span_multijpg.pth", "label": "NomosUni SPAN 4x"},
    "nomos8k_sc": {"filename": "4xNomos8kSC.pth", "url": "https://github.com/Phhofm/models/releases/download/4xNomos8kSC/4xNomos8kSC.pth", "label": "Nomos8kSC 4x"},
    "realesr_v3": {"filename": "realesr-general-x4v3.pth", "url": "https://github.com/xinntao/Real-ESRGAN/releases/download/v0.2.5.0/realesr-general-x4v3.pth", "label": "Real-ESRGAN v3"},
}

# ITU-R BT.709 limited-range (Y: 16..235, Cb/Cr: 16..240) from [0, 1] float RGB
_BT709_Y = (16.0, 46.5594, 156.6288, 15.8118)
_BT709_U = (128.0, -25.66415, -86.33585, 112.0)
_BT709_V = (128.0, 112.0, -101.73025, -10.26975)
_NVENC_CACHE = {}

def write_status(path, **fields):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    fields["ts"] = round(time.time(), 2)
    tmp.write_text(json.dumps(fields, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, p)

def sha256_file(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()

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
            check=True, stdout=subprocess.DEVNULL,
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
    try:
        with urllib.request.urlopen(urllib.request.Request(url, method="GET"), timeout=180) as r, tmp.open("wb") as f:
            while chunk := r.read(1024 * 1024):
                f.write(chunk)
        os.replace(tmp, dest)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise

class _HashingFileReader:
    """Streaming file wrapper computing SHA-256 on the fly during HTTP PUT to avoid a second full disk read."""
    def __init__(self, fh, size):
        self._fh = fh
        self._len = int(size)
        self.hasher = hashlib.sha256()
    def __len__(self):
        return self._len
    def read(self, n=-1):
        chunk = self._fh.read(n if (n and n > 0) else 1024 * 1024)
        if chunk:
            self.hasher.update(chunk)
        return chunk

def upload_url(src_path, url, content_type, return_sha=False):
    import requests
    size = Path(src_path).stat().st_size
    with Path(src_path).open("rb") as f:
        body = _HashingFileReader(f, size) if return_sha else f
        r = requests.put(url, data=body, headers={"Content-Type": content_type, "Content-Length": str(size)}, timeout=(15, 600))
    if r.status_code not in (200, 201):
        raise RuntimeError(f"GCS upload failed HTTP {r.status_code}: {r.text[:240]}")
    return body.hasher.hexdigest() if return_sha else None

def target_dims(src_w, src_h, target_res, is_img):
    """Aspect-preserving exact 2K / 4K target dimensions (even integers for H.264 / crisp PNG)."""
    if src_w <= 0 or src_h <= 0:
        raise ValueError("Invalid source dimensions")
    res = "4k" if str(target_res).lower() == "4k" else "2k"
    if is_img:
        scale = max(1.0, (4096 if res == "4k" else 2560) / float(max(src_w, src_h)))
    else:
        want_s, want_l = (2160, 3840) if res == "4k" else (1440, 2560)
        scale = max(1.0, min(want_s / float(min(src_w, src_h)), want_l / float(max(src_w, src_h))))
    tw = max(2, int(round(src_w * scale / 2.0)) * 2)
    th = max(2, int(round(src_h * scale / 2.0)) * 2)
    if is_img and tw * th > 31_000_000:
        shrink = math.sqrt(31_000_000.0 / float(tw * th))
        tw = max(2, int(round(tw * shrink / 2.0)) * 2)
        th = max(2, int(round(th * shrink / 2.0)) * 2)
    return tw, th

def probe_video(path):
    p = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_type,width,height,r_frame_rate,nb_frames", "-of", "json", str(path)],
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
    return (j.get("model_2k") or "span_2x") if scale_need <= 2.05 else (j.get("model_4k") or "span_4x")

def configure_cuda_perf(torch_mod=None):
    """Enable cuDNN autotuner when CUDA is available."""
    if torch_mod is None:
        import torch as torch_mod
    if hasattr(torch_mod, "cuda") and torch_mod.cuda.is_available():
        cudnn = getattr(getattr(torch_mod, "backends", None), "cudnn", None)
        if cudnn is not None:
            cudnn.benchmark = True
            return True
    return False

def enable_channels_last(model, torch_mod=None):
    """Apply channels_last to Spandrel descriptor's inner nn.Module (never outer descriptor.to)."""
    if torch_mod is None:
        import torch as torch_mod
    if hasattr(model, "model"):
        model.model.to(memory_format=torch_mod.channels_last)
        return True
    return False

def should_use_untiled(model_scale, src_w, src_h, env=None):
    """Untiled full-frame is optimal for <=2x models up to 1080p unless disabled via H3_REFINE_UNTILED=0."""
    e = os.environ if env is None else env
    return str(e.get("H3_REFINE_UNTILED", "1")).strip() != "0" and int(model_scale) <= 2 and (int(src_w) * int(src_h) <= 1920 * 1080)

def resolve_video_batch_size(untiled, vram_gb, src_w, src_h, target_res):
    """Scale batch size dynamically by GPU VRAM (L4/A100/G4/H100 run B=2..4 untiled with OOM step-down)."""
    px = int(src_w) * int(src_h)
    vram = float(vram_gb or 0.0)
    if untiled:
        if vram >= 22.0:
            return 4 if px <= 1280 * 720 else 2
        if vram >= 14.0:
            return 2 if px <= 1280 * 720 else 1
        return 1
    big_vram = vram >= 22.0
    return (4 if big_vram else 2) if target_res == "2k" else (2 if big_vram else 1)

def infer_tiled(model, x, tile, pad=24, torch_mod=None):
    """Tiled super-resolution forward with overlap padding to cap peak VRAM."""
    if torch_mod is None:
        import torch as torch_mod
    b, c, h, w = x.shape
    sc = model.scale
    if h <= tile and w <= tile:
        return model(x).clamp_(0, 1)
    out = torch_mod.empty((b, c, h * sc, w * sc), device=x.device, dtype=x.dtype)
    for y in range(0, h, tile):
        for xx in range(0, w, tile):
            y0, y1, x0, x1 = y, min(y + tile, h), xx, min(xx + tile, w)
            py0, py1, px0, px1 = max(0, y0 - pad), min(h, y1 + pad), max(0, x0 - pad), min(w, x1 + pad)
            patch = model(x[:, :, py0:py1, px0:px1]).clamp_(0, 1)
            out[:, :, y0 * sc:y1 * sc, x0 * sc:x1 * sc] = patch[:, :, (y0 - py0) * sc:(y1 - py0) * sc, (x0 - px0) * sc:(x1 - px0) * sc]
            del patch
    return out

class FrameInferer:
    """Runs untiled batched forward with channels_last and automatic OOM step-down (batch->B=1->tiled)."""
    def __init__(self, model, tile, pad=24, untiled=False, use_channels_last=False, torch_mod=None):
        self.model, self.tile, self.pad = model, int(tile), int(pad)
        self.untiled, self.use_channels_last = bool(untiled), bool(use_channels_last)
        self.single_frame_only = False
        self.oom_fallbacks, self._torch = 0, torch_mod
    def _empty_cuda(self, tmod):
        if hasattr(tmod, "cuda") and hasattr(tmod.cuda, "empty_cache"):
            tmod.cuda.empty_cache()
    def _run_untiled_b1(self, x, tmod, oom_cls):
        b = x.shape[0]
        outs = []
        for i in range(b):
            xi = x[i:i + 1]
            if self.untiled:
                try:
                    outs.append(self.model(xi).clamp_(0, 1))
                    continue
                except oom_cls:
                    self.untiled = False
                    self.oom_fallbacks += 1
                    _, _, h, w = xi.shape
                    if h <= self.tile and w <= self.tile:
                        self.tile = max(2, min(h, w) // 2)
                    self._empty_cuda(tmod)
            outs.append(infer_tiled(self.model, xi, tile=self.tile, pad=self.pad, torch_mod=tmod))
        return outs[0] if len(outs) == 1 else tmod.cat(outs, dim=0)
    def __call__(self, x):
        tmod = self._torch
        if tmod is None:
            import torch as tmod
        ctx = tmod.inference_mode() if hasattr(tmod, "inference_mode") else contextlib.nullcontext()
        with ctx:
            if self.use_channels_last:
                x = x.to(memory_format=tmod.channels_last)
            if self.untiled:
                oom_cls = getattr(getattr(tmod, "cuda", None), "OutOfMemoryError", MemoryError)
                if self.single_frame_only and x.shape[0] > 1:
                    return self._run_untiled_b1(x, tmod, oom_cls)
                try:
                    return self.model(x).clamp_(0, 1)
                except oom_cls:
                    self.oom_fallbacks += 1
                    self._empty_cuda(tmod)
                    if x.shape[0] > 1:
                        self.single_frame_only = True
                        return self._run_untiled_b1(x, tmod, oom_cls)
                    self.untiled = False
                    _, _, h, w = x.shape
                    if h <= self.tile and w <= self.tile:
                        self.tile = max(2, min(h, w) // 2)
            return infer_tiled(self.model, x, tile=self.tile, pad=self.pad, torch_mod=tmod)

def resize_output(y, tw, th, torch_mod=None):
    if y.shape[2] == th and y.shape[3] == tw:
        return y
    if torch_mod is None:
        import torch as torch_mod
    F = torch_mod.nn.functional
    ctx = torch_mod.inference_mode() if hasattr(torch_mod, "inference_mode") else contextlib.nullcontext()
    mode = "area" if y.shape[2] > th else "bicubic"
    kw = {} if mode == "area" else {"align_corners": False}
    with ctx:
        if getattr(y, "is_cuda", False):
            try:
                return F.interpolate(y, size=(th, tw), mode=mode, **kw).clamp_(0, 1)
            except RuntimeError:
                pass
        return F.interpolate(y.float(), size=(th, tw), mode=mode, **kw).clamp_(0, 1)

def _rgb_seq_to_yuv420p_bytes(rgb):
    """Pure-Python BT.709 limited-range RGB [0,1] -> yuv420p bytes for dependency-free unit testing."""
    frames = [rgb] if isinstance(rgb[0][0][0], (int, float)) else rgb
    y0, yr, yg, yb = _BT709_Y
    u0, ur, ug, ub = _BT709_U
    v0, vr, vg, vb = _BT709_V
    c01 = lambda v: 0.0 if v < 0.0 else (1.0 if v > 1.0 else float(v))
    cu8 = lambda v, lo, hi: lo if v < lo else (hi if v > hi else int(round(v)))
    out = bytearray()
    for fr in frames:
        h, w = len(fr[0]), len(fr[0][0]) if fr[0] else 0
        ph, pw = h & 1, w & 1
        he, we = h + ph, w + pw
        ch = []
        for plane in fr:
            p = [[c01(v) for v in row] + ([c01(row[-1])] if pw else []) for row in plane]
            if ph:
                p.append(list(p[-1]))
            ch.append(p)
        rp, gp, bp = ch
        y_buf = bytearray(cu8(y0 + yr * rp[r][c] + yg * gp[r][c] + yb * bp[r][c], 16, 235) for r in range(he) for c in range(we))
        u_buf, v_buf = bytearray((he // 2) * (we // 2)), bytearray((he // 2) * (we // 2))
        ci = 0
        for r in range(0, he, 2):
            for c in range(0, we, 2):
                ra = 0.25 * (rp[r][c] + rp[r][c + 1] + rp[r + 1][c] + rp[r + 1][c + 1])
                ga = 0.25 * (gp[r][c] + gp[r][c + 1] + gp[r + 1][c] + gp[r + 1][c + 1])
                ba = 0.25 * (bp[r][c] + bp[r][c + 1] + bp[r + 1][c] + bp[r + 1][c + 1])
                u_buf[ci] = cu8(u0 + ur * ra + ug * ga + ub * ba, 16, 240)
                v_buf[ci] = cu8(v0 + vr * ra + vg * ga + vb * ba, 16, 240)
                ci += 1
        out.extend(y_buf); out.extend(u_buf); out.extend(v_buf)
    return bytes(out)

def rgb_to_yuv420p_buffer(rgb):
    """Zero-copy BT.709 limited-range RGB [0,1] tensor -> contiguous CPU uint8 numpy buffer for memoryview write."""
    if not (hasattr(rgb, "dim") and hasattr(rgb, "cpu")):
        return _rgb_seq_to_yuv420p_bytes(rgb)
    import torch
    import torch.nn.functional as F
    with torch.inference_mode():
        t = (rgb.unsqueeze(0) if rgb.dim() == 3 else rgb).float().clamp(0.0, 1.0)
        b, _, h, w = t.shape
        ph, pw = h & 1, w & 1
        if ph or pw:
            t = F.pad(t, (0, pw, 0, ph), mode="replicate")
        y0, yr, yg, yb = _BT709_Y
        u0, ur, ug, ub = _BT709_U
        v0, vr, vg, vb = _BT709_V
        r, g, bl = t[:, 0], t[:, 1], t[:, 2]
        y_p = (y0 + yr * r + yg * g + yb * bl).clamp_(16.0, 235.0).round().to(torch.uint8)
        uv = F.avg_pool2d(t, kernel_size=2, stride=2)
        cr, cg, cb = uv[:, 0], uv[:, 1], uv[:, 2]
        u_p = (u0 + ur * cr + ug * cg + ub * cb).clamp_(16.0, 240.0).round().to(torch.uint8)
        v_p = (v0 + vr * cr + vg * cg + vb * cb).clamp_(16.0, 240.0).round().to(torch.uint8)
        packed = torch.cat([y_p.reshape(b, -1), u_p.reshape(b, -1), v_p.reshape(b, -1)], dim=1).contiguous()
        cpu_t = packed.cpu()
        return cpu_t.numpy() if hasattr(cpu_t, "numpy") else bytes(cpu_t.reshape(-1).tolist())

def rgb_to_yuv420p_bytes(rgb):
    """Convert [0,1] RGB tensor/sequence to BT.709 limited-range yuv420p uint8 bytes."""
    buf = rgb_to_yuv420p_buffer(rgb)
    return buf if isinstance(buf, bytes) else bytes(memoryview(buf))

def probe_nvenc(ffmpeg_bin="ffmpeg"):
    """Cached 1-frame 64x64 probe for h264_nvenc availability (falls back cleanly on A100 / CPU)."""
    key = str(ffmpeg_bin or "ffmpeg")
    if key in _NVENC_CACHE:
        return _NVENC_CACHE[key]
    cmd = [
        key, "-nostdin", "-v", "error", "-f", "rawvideo", "-pix_fmt", "yuv420p", "-s", "64x64", "-r", "25", "-i", "-",
        "-frames:v", "1", "-c:v", "h264_nvenc", "-preset", "p4", "-rc", "vbr", "-cq", "17", "-b:v", "0", "-f", "null", "-",
    ]
    try:
        ok = subprocess.run(cmd, input=b"\x00" * (64 * 64 * 3 // 2), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15).returncode == 0
    except Exception:
        ok = False
    _NVENC_CACHE[key] = ok
    return ok

def build_video_encoder_cmd(in_path, out_path, tw, th, fps_str, use_nvenc, ffmpeg_bin="ffmpeg"):
    """Build ffmpeg muxer command consuming BT.709 yuv420p stdin with h264_nvenc or libx264 fallback."""
    enc_threads = str(max(2, min(6, (os.cpu_count() or 4) - 2)))
    vcodec = (
        ["-c:v", "h264_nvenc", "-preset", "p4", "-rc", "vbr", "-cq", "17", "-b:v", "0", "-pix_fmt", "yuv420p"]
        if use_nvenc else
        ["-c:v", "libx264", "-preset", "fast", "-crf", "15", "-threads", enc_threads, "-pix_fmt", "yuv420p"]
    )
    return [
        ffmpeg_bin, "-y", "-nostdin", "-v", "error",
        "-f", "rawvideo", "-pix_fmt", "yuv420p", "-s", f"{tw}x{th}", "-r", fps_str, "-i", "-",
        "-i", str(in_path), "-map", "0:v:0", "-map", "1:a:0?", *vcodec,
        "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
        "-c:a", "copy", "-movflags", "+faststart", str(out_path),
    ]

def transcode_preview_360p(src_mp4, dst_mp4, use_nvenc=False, ffmpeg_bin="ffmpeg"):
    """Transcode a faststart <=360p (even dims) preview MP4 in the cloud; prefers nvenc with libx264 fallback."""
    vf = "scale=-2:'trunc(min(ih,360)/2)*2',setsar=1"
    attempts = (
        [["-c:v", "h264_nvenc", "-preset", "p4", "-rc", "vbr", "-cq", "28", "-b:v", "0", "-pix_fmt", "yuv420p"]] if use_nvenc else []
    ) + [["-c:v", "libx264", "-preset", "veryfast", "-crf", "28", "-pix_fmt", "yuv420p"]]
    last_err = None
    for vcodec in attempts:
        cmd = [
            ffmpeg_bin, "-y", "-nostdin", "-v", "error", "-i", str(src_mp4),
            "-map", "0:v:0", "-map", "0:a:0?", "-map_metadata", "-1", "-vf", vf, *vcodec,
            "-force_key_frames", "expr:gte(t,n_forced*2)", "-c:a", "aac", "-b:a", "64k",
            "-movflags", "+faststart", "-f", "mp4", str(dst_mp4),
        ]
        try:
            subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=300)
            if Path(dst_mp4).is_file() and Path(dst_mp4).stat().st_size >= 512:
                return Path(dst_mp4)
        except Exception as exc:
            last_err = exc
    raise RuntimeError(f"360p preview transcode failed: {last_err}")

def cleanup_job_files(jid, local_in="", local_out="", job_json="", clean_out=False, content_dir=Path("/content")):
    """Remove per-job /content temp artifacts so warm runtimes never leak disk space."""
    targets = [Path(p) for p in (local_in, job_json) if p]
    if clean_out and local_out:
        targets.append(Path(local_out))
    if content_dir and Path(content_dir).is_dir():
        cdir = Path(content_dir)
        for pat in ([f"in_{jid}.*", f"out_{jid}.*"] if clean_out else [f"in_{jid}.*"]):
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
    except (BrokenPipeError, OSError, ValueError, RuntimeError):
        pass

def _terminate_proc(proc, term_timeout=5.0, kill_timeout=5.0):
    if proc is None or proc.poll() is not None:
        return
    try:
        proc.terminate(); proc.wait(timeout=term_timeout); return
    except subprocess.TimeoutExpired:
        pass
    except OSError:
        return
    try:
        proc.kill(); proc.wait(timeout=kill_timeout)
    except (OSError, subprocess.TimeoutExpired):
        pass

def teardown_ffmpeg_pair(dec, enc, had_error=False, dec_err_f=None, enc_err_f=None, dec_timeout=30.0, enc_timeout=300.0):
    """Safely close ffmpeg pipes and reap both processes without BrokenPipe masking or zombie leaks."""
    if had_error:
        _terminate_proc(dec); _terminate_proc(enc)
        _close_quiet(getattr(dec, "stdout", None))
        _close_quiet(getattr(enc, "stdin", None))
    else:
        _close_quiet(getattr(dec, "stdout", None))
        _close_quiet(getattr(enc, "stdin", None))
        for proc, wait_s in ((dec, dec_timeout), (enc, enc_timeout)):
            if proc is None:
                continue
            try:
                proc.wait(timeout=wait_s)
            except subprocess.TimeoutExpired:
                _terminate_proc(proc)
    for fh in (getattr(dec, "stderr", None), getattr(enc, "stderr", None), dec_err_f, enc_err_f):
        _close_quiet(fh)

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

def _read_exact(stream, n):
    buf = stream.read(n)
    if not buf or len(buf) >= n:
        return buf
    chunks, got = [buf], len(buf)
    while got < n and (part := stream.read(n - got)):
        chunks.append(part); got += len(part)
    return b"".join(chunks)

def _q_put(q, item, stop_evt):
    while not stop_evt.is_set():
        try:
            q.put(item, timeout=0.05); return True
        except queue.Full:
            continue
    return False

def _q_get(q, stop_evt):
    while not stop_evt.is_set():
        try:
            return True, q.get(timeout=0.05)
        except queue.Empty:
            continue
    return False, None

def run_video_pipeline(dec, enc, frame_bytes, batch_size, process_batch, on_progress=None, dec_err_f=None, enc_err_f=None):
    """3-stage bounded pipeline: reader -> q_in(2) -> GPU -> q_out(2) -> writer with zero-copy memoryview write."""
    q_in, q_out = queue.Queue(maxsize=2), queue.Queue(maxsize=2)
    stop_evt, err_lock, err_box = threading.Event(), threading.Lock(), []
    state = {"written_frames": 0, "partial_frame": False}
    def record_err(exc):
        with err_lock:
            if not err_box:
                err_box.append(exc)
        stop_evt.set()
    def reader():
        buf = []
        try:
            while not stop_evt.is_set():
                raw = _read_exact(dec.stdout, frame_bytes)
                if not raw:
                    break
                if len(raw) < frame_bytes:
                    state["partial_frame"] = True; break
                buf.append(raw)
                if len(buf) >= batch_size:
                    if not _q_put(q_in, buf, stop_evt):
                        return
                    buf = []
            if buf and not stop_evt.is_set() and not _q_put(q_in, buf, stop_evt):
                return
            _q_put(q_in, None, stop_evt)
        except BaseException as exc:
            record_err(exc)
    def writer():
        try:
            while not stop_evt.is_set():
                ok, item = _q_get(q_out, stop_evt)
                if not ok or item is None:
                    break
                out_u8, n_frames = item
                enc.stdin.write(memoryview(out_u8))
                del out_u8
                state["written_frames"] += n_frames
                if on_progress is not None:
                    on_progress(state["written_frames"])
        except BaseException as exc:
            record_err(exc)
    t_read = threading.Thread(target=reader, name="refine-reader", daemon=True)
    t_write = threading.Thread(target=writer, name="refine-writer", daemon=True)
    had_error = True
    try:
        t_read.start(); t_write.start()
        while not stop_evt.is_set():
            ok, batch = _q_get(q_in, stop_evt)
            if not ok or batch is None:
                break
            out_u8, n_frames = process_batch(batch), len(batch)
            del batch
            if not _q_put(q_out, (out_u8, n_frames), stop_evt):
                del out_u8; break
        if not stop_evt.is_set():
            _q_put(q_out, None, stop_evt)
        while (t_read.is_alive() or t_write.is_alive()) and not stop_evt.is_set():
            t_read.join(timeout=0.05); t_write.join(timeout=0.05)
        if err_box:
            raise err_box[0]
        had_error = False
    except BaseException as exc:
        record_err(exc)
        raise
    finally:
        if had_error:
            stop_evt.set()
            _terminate_proc(dec); _terminate_proc(enc)
            if t_read.is_alive():
                t_read.join(timeout=5.0)
            if t_write.is_alive():
                t_write.join(timeout=5.0)
            teardown_ffmpeg_pair(dec, enc, had_error=True, dec_err_f=dec_err_f, enc_err_f=enc_err_f)
        else:
            teardown_ffmpeg_pair(dec, enc, had_error=False, dec_err_f=dec_err_f, enc_err_f=enc_err_f)
    return state["written_frames"], state["partial_frame"]

class ModelCache:
    """LRU GPU model cache (default 3 slots to keep 2K/4K/image SR models hot simultaneously)."""
    def __init__(self, max_slots=3, empty_cache_fn=None):
        self.max_slots = max(1, int(max_slots))
        self._items = OrderedDict()
        self._empty_cache_fn = empty_cache_fn
        self.hits = self.misses = self.evictions = 0
    def _release_vram(self):
        gc.collect()
        if self._empty_cache_fn is not None:
            self._empty_cache_fn(); return
        try:
            import torch
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except Exception:
            pass
    def get(self, key, load_fn):
        if key in self._items:
            self._items.move_to_end(key); self.hits += 1
            return self._items[key]
        while len(self._items) >= self.max_slots:
            _, old = self._items.popitem(last=False)
            del old; self.evictions += 1; self._release_vram()
        model = load_fn()
        self._items[key] = model; self.misses += 1
        return model
    def clear(self):
        if self._items:
            self._items.clear(); self._release_vram()

def _load_spandrel_model(weight_path, torch_mod):
    from spandrel import ModelLoader
    model = ModelLoader(device=torch_mod.device("cuda")).load_from_file(str(weight_path))
    model.eval().cuda().half()
    enable_channels_last(model, torch_mod)
    return model

def _prewarm_one_model(key, cache):
    import torch
    weight_path, _ = ensure_model(key, None, {})
    cache_key = (key, str(weight_path))
    cache.get(cache_key, lambda: _load_spandrel_model(weight_path, torch))

def run_job(job, job_arg=None, model_cache=None, keep_model=False):
    jid, is_img = job["job_id"], bool(job.get("is_img"))
    target_res = "4k" if str(job.get("target_res") or "2k").lower() == "4k" else "2k"
    res_tag = target_res.upper()
    status_path = job.get("status_path") or f"/content/refine_status_{jid}.json"
    work_dir = Path(f"/content/work_{jid}")
    work_dir.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    base_meta = {"job_id": jid, "target_res": target_res, "gpu": "", "engine": "", "width": 0, "height": 0}
    model, encoder_name, preview_uploaded, media_sha = None, ("png" if is_img else "libx264"), False, ""
    pv_thread = None
    pv_state = {"ok": False}
    try:
        import torch
        if not torch.cuda.is_available():
            raise RuntimeError("Colab runtime CUDA GPU unavailable")
        configure_cuda_perf(torch)
        gpu_name = torch.cuda.get_device_name(0)
        vram_gb = round(torch.cuda.get_device_properties(0).total_memory / 1024**3, 1)
        base_meta["gpu"] = gpu_name
        write_status(status_path, state="running", pct=4, msg=f"云端 {gpu_name} 已就绪，准备源素材", **base_meta)
        ensure_deps(status_path, base_meta)
        ext = ".png" if is_img else ".mp4"
        in_path, out_path = work_dir / f"in{ext}", work_dir / f"out{ext}"
        if job.get("src_url"):
            write_status(status_path, state="running", pct=14, msg="正在拉取原片素材至云端 GPU", **base_meta)
            download_url(job["src_url"], in_path)
        else:
            shutil.copyfile(job["local_in"], in_path)
        import cv2
        import numpy as np
        bgr, fps_str, total_frames = None, "24/1", 1
        if is_img:
            bgr = cv2.imread(str(in_path), cv2.IMREAD_COLOR)
            if bgr is None:
                raise RuntimeError("Failed to decode source image")
            src_h, src_w = bgr.shape[:2]
        else:
            src_w, src_h, fps_str, total_frames = probe_video(in_path)
        tw, th = target_dims(src_w, src_h, target_res, is_img=is_img)
        base_meta.update(width=tw, height=th)
        # Overlap 360p cloud preview transcode+upload on CPU from smaller source video while GPU refines frames.
        if not is_img and job.get("preview_dst_url"):
            def _bg_preview():
                pv_path = work_dir / "preview_360p_bg.mp4"
                try:
                    transcode_preview_360p(in_path, pv_path, use_nvenc=False)
                    upload_url(pv_path, job["preview_dst_url"], "video/mp4")
                    pv_state["ok"] = True
                except Exception as exc:
                    print(f"[refine-remote] bg preview_360p skipped: {type(exc).__name__} {str(exc)[:140]}", flush=True)
                finally:
                    pv_path.unlink(missing_ok=True)
            pv_thread = threading.Thread(target=_bg_preview, name="refine-bg-preview", daemon=True)
            pv_thread.start()
        model_key = select_model_key(src_w, src_h, tw, th, target_res, is_img, job)
        try:
            weight_path, engine_label = ensure_model(model_key, status_path, base_meta)
        except Exception:
            model_key = "span_2x"
            weight_path, engine_label = ensure_model("span_2x", status_path, base_meta)
        base_meta["engine"] = engine_label
        cache_key = (model_key, str(weight_path))
        model = model_cache.get(cache_key, lambda: _load_spandrel_model(weight_path, torch)) if model_cache is not None else _load_spandrel_model(weight_path, torch)
        use_cl, big_vram = hasattr(model, "model"), vram_gb >= 22
        if is_img:
            write_status(status_path, state="running", pct=35, msg=f"GPU {res_tag} 无损精修中（{tw}×{th}）", **base_meta)
            rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB); del bgr
            x = torch.from_numpy(rgb).unsqueeze(0).to("cuda").permute(0, 3, 1, 2).half().div_(255.0); del rgb
            infer = FrameInferer(model, tile=(640 if big_vram else 448), pad=24, untiled=should_use_untiled(model.scale, src_w, src_h), use_channels_last=use_cl, torch_mod=torch)
            y = infer(x); del x
            y = resize_output(y, tw, th, torch_mod=torch)
            out_rgb = y[0].mul(255.0).round().byte().permute(1, 2, 0).cpu().numpy(); del y
            write_status(status_path, state="running", pct=82, msg=f"正在无损封装 {res_tag} PNG", **base_meta)
            cv2.imwrite(str(out_path), cv2.cvtColor(out_rgb, cv2.COLOR_RGB2BGR), [cv2.IMWRITE_PNG_COMPRESSION, 3])
        else:
            use_nvenc = probe_nvenc()
            encoder_name = "h264_nvenc" if use_nvenc else "libx264"
            untiled = should_use_untiled(model.scale, src_w, src_h)
            batch_size = resolve_video_batch_size(untiled, vram_gb, src_w, src_h, target_res)
            tile = (640 if big_vram else 512) if model.scale <= 2 else (512 if big_vram else 384)
            infer = FrameInferer(model, tile=tile, pad=24, untiled=untiled, use_channels_last=use_cl, torch_mod=torch)
            write_status(status_path, state="running", pct=18, msg=f"GPU {res_tag} 逐帧无损精修中（0/{total_frames} 帧）", **base_meta)
            dec_err_path, enc_err_path = work_dir / "dec.err", work_dir / "enc.err"
            dec_err_f, enc_err_f = dec_err_path.open("wb"), enc_err_path.open("wb")
            frame_bytes, last_report = src_w * src_h * 3, [time.monotonic()]
            def process_batch(raw_frames):
                arr = np.stack([np.frombuffer(r, dtype=np.uint8).reshape(src_h, src_w, 3) for r in raw_frames], axis=0)
                t_cpu = torch.from_numpy(arr)
                try:
                    t_cpu = t_cpu.pin_memory()
                except Exception:
                    pass
                x = t_cpu.to("cuda", non_blocking=True).permute(0, 3, 1, 2).half().div_(255.0); del arr, t_cpu
                y = infer(x); del x
                y = resize_output(y, tw, th, torch_mod=torch)
                yuv = rgb_to_yuv420p_buffer(y); del y
                return yuv
            def on_progress(written_frames):
                now_m = time.monotonic()
                if now_m - last_report[0] >= 1.5 or written_frames >= total_frames:
                    last_report[0] = now_m
                    frac = min(1.0, written_frames / max(total_frames, 1))
                    write_status(status_path, state="running", pct=int(18 + frac * 68), msg=f"GPU {res_tag} 无损精修中 {int(frac * 100)}%（{written_frames}/{total_frames} 帧）", **base_meta)
            dec = enc = None
            try:
                dec = subprocess.Popen(["ffmpeg", "-nostdin", "-v", "error", "-i", str(in_path), "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], stdout=subprocess.PIPE, stderr=dec_err_f)
                enc = subprocess.Popen(build_video_encoder_cmd(in_path, out_path, tw, th, fps_str, use_nvenc=use_nvenc), stdin=subprocess.PIPE, stderr=enc_err_f)
            except BaseException:
                teardown_ffmpeg_pair(dec, enc, had_error=True, dec_err_f=dec_err_f, enc_err_f=enc_err_f)
                raise
            done_frames, partial_frame = run_video_pipeline(dec, enc, frame_bytes, batch_size, process_batch, on_progress=on_progress, dec_err_f=dec_err_f, enc_err_f=enc_err_f)
            verify_ffmpeg_result(dec, enc, done_frames, total_frames, partial_frame, dec_err_path, enc_err_path)
        if not out_path.is_file() or out_path.stat().st_size < 1024:
            raise RuntimeError("Refined output file is empty")
        out_size = out_path.stat().st_size
        if job.get("dst_url"):
            write_status(status_path, state="running", pct=93, msg=f"正在回传 {res_tag} 无损成片", **base_meta)
            media_sha = upload_url(out_path, job["dst_url"], job.get("ctype") or ("image/png" if is_img else "video/mp4"), return_sha=True)
        else:
            media_sha = sha256_file(out_path)
        if pv_thread is not None:
            pv_thread.join(timeout=120.0)
            preview_uploaded = bool(pv_state["ok"])
        if not is_img and job.get("preview_dst_url") and not preview_uploaded:
            try:
                write_status(status_path, state="running", pct=96, msg="正在云端生成 360p 极速预览", **base_meta)
                pv_path = work_dir / "preview_360p.mp4"
                transcode_preview_360p(out_path, pv_path, use_nvenc=(encoder_name == "h264_nvenc"))
                upload_url(pv_path, job["preview_dst_url"], "video/mp4")
                preview_uploaded = True
                pv_path.unlink(missing_ok=True)
            except Exception as pv_exc:
                print(f"[refine-remote] preview_360p skipped: {type(pv_exc).__name__} {str(pv_exc)[:180]}", flush=True)
        if job.get("dst_url"):
            out_path.unlink(missing_ok=True)
            cleanup_job_files(jid, local_in=job.get("local_in") or "", local_out=job.get("local_out") or "", clean_out=True)
        elif job.get("local_out"):
            shutil.copyfile(out_path, job["local_out"])
        if not keep_model and model is not None:
            del model; model = None
        torch.cuda.empty_cache()
        write_status(
            status_path, state="done", pct=100, msg=f"已完成 {res_tag} 无损精修",
            elapsed_s=round(time.time() - t0, 2), size_bytes=out_size,
            media_sha=media_sha, preview_uploaded=preview_uploaded, encoder=encoder_name, **base_meta,
        )
        return True
    except Exception as exc:
        import traceback
        err = f"{type(exc).__name__}: {str(exc)[:300]}"
        traceback.print_exc()
        write_status(status_path, state="failed", pct=0, msg=err, error=err, elapsed_s=round(time.time() - t0, 2), **base_meta)
        return False
    finally:
        if pv_thread is not None and pv_thread.is_alive():
            pv_thread.join(timeout=5.0)
        shutil.rmtree(work_dir, ignore_errors=True)
        job_json_str = str(job_arg) if (job_arg and str(job_arg).startswith("/content/")) else ""
        cleanup_job_files(jid, local_in=job.get("local_in") or "", local_out=job.get("local_out") or "", job_json=job_json_str, clean_out=bool(job.get("dst_url")))

def _self_script_sha():
    try:
        return sha256_file(__file__)
    except OSError:
        return ""

def _default_daemon_preload():
    ensure_deps(None, {})
    import torch
    import spandrel  # noqa: F401
    configure_cuda_perf(torch)
    probe_nvenc()

def run_daemon(queue_dir, idle_exit=900.0, poll_interval=0.25, job_runner=None, preload_fn=None, model_cache=None, hb_interval=20.0, prewarm_models=None, prewarm_fn=None):
    """Resident daemon polling <queue_dir>/pending/*.json with 3-slot LRU GPU cache and idle model prewarming."""
    qdir = Path(queue_dir)
    pending_dir, proc_dir = qdir / "pending", qdir / "processing"
    pending_dir.mkdir(parents=True, exist_ok=True); proc_dir.mkdir(parents=True, exist_ok=True)
    daemon_file, stop_file = qdir / "daemon.json", qdir / "stop"
    pid, script_sha = os.getpid(), _self_script_sha()
    cache = model_cache if model_cache is not None else ModelCache(max_slots=3)
    runner = job_runner if job_runner is not None else (lambda j, fp, c: run_job(j, job_arg=fp, model_cache=c, keep_model=True))
    prewarm_todo = [k for k in (prewarm_models or ()) if k]
    pw_loader = prewarm_fn if prewarm_fn is not None else _prewarm_one_model
    stopping = [False]
    hb_sec = max(0.02, float(hb_interval))
    def _on_sig(*_):
        stopping[0] = True
    old_term = old_int = None
    if threading.current_thread() is threading.main_thread():
        old_term = signal.signal(signal.SIGTERM, _on_sig)
        old_int = signal.signal(signal.SIGINT, _on_sig)
    write_status(daemon_file, status="starting", pid=pid, script_sha=script_sha, busy=False)
    try:
        if preload_fn is not None:
            preload_fn()
        elif job_runner is None:
            _default_daemon_preload()
        write_status(daemon_file, status="ready", pid=pid, script_sha=script_sha, processed=0, busy=False)
        last_active = last_hb = time.monotonic()
        processed = 0
        while not stopping[0]:
            if stop_file.exists():
                stop_file.unlink(missing_ok=True); break
            claimed = None
            for cand in sorted(pending_dir.glob("*.json"), key=lambda p: (p.stat().st_mtime_ns if p.exists() else 0, p.name)):
                if cand.name.startswith("."):
                    continue
                try:
                    dst = proc_dir / cand.name; os.replace(cand, dst); claimed = dst; break
                except FileNotFoundError:
                    continue
            if claimed is not None:
                hb_stop = threading.Event()
                def _busy_hb():
                    while not hb_stop.wait(hb_sec):
                        try:
                            write_status(daemon_file, status="ready", pid=pid, script_sha=script_sha, processed=processed, busy=True)
                        except OSError:
                            pass
                write_status(daemon_file, status="ready", pid=pid, script_sha=script_sha, processed=processed, busy=True)
                hb_t = threading.Thread(target=_busy_hb, name="refine-daemon-hb", daemon=True)
                hb_t.start()
                try:
                    runner(json.loads(claimed.read_text(encoding="utf-8")), claimed, cache)
                    processed += 1
                except Exception as exc:
                    print(f"[refine-daemon] bad job {claimed.name}: {type(exc).__name__} {exc}", flush=True)
                finally:
                    hb_stop.set()
                    hb_t.join(timeout=2.0)
                    claimed.unlink(missing_ok=True)
                    last_active = last_hb = time.monotonic()
                    write_status(daemon_file, status="ready", pid=pid, script_sha=script_sha, processed=processed, busy=False)
                continue
            if prewarm_todo:
                mk = prewarm_todo.pop(0)
                try:
                    pw_loader(mk, cache)
                except Exception as exc:
                    print(f"[refine-daemon] prewarm skip {mk}: {type(exc).__name__} {str(exc)[:120]}", flush=True)
                last_hb = time.monotonic()
                write_status(daemon_file, status="ready", pid=pid, script_sha=script_sha, processed=processed, busy=False)
                continue
            now_m = time.monotonic()
            if idle_exit > 0 and (now_m - last_active) >= idle_exit:
                break
            if (now_m - last_hb) >= 10.0:
                last_hb = now_m
                write_status(daemon_file, status="ready", pid=pid, script_sha=script_sha, processed=processed, busy=False)
            time.sleep(poll_interval)
        return processed
    finally:
        cache.clear()
        try:
            if daemon_file.is_file() and json.loads(daemon_file.read_text(encoding="utf-8")).get("pid") == pid:
                daemon_file.unlink(missing_ok=True)
        except Exception:
            pass
        if old_term is not None:
            signal.signal(signal.SIGTERM, old_term)
        if old_int is not None:
            signal.signal(signal.SIGINT, old_int)

def parse_cli(argv):
    args = list(argv)
    if not args:
        return {"mode": "usage"}
    if args[0] == "--prewarm":
        return {"mode": "prewarm"}
    if "--daemon" in args:
        qdir, idle_exit, pw_models, i = "/content/refine_queue", 900.0, None, 0
        while i < len(args):
            if args[i] == "--queue-dir" and i + 1 < len(args):
                qdir = args[i + 1]; i += 2
            elif args[i] == "--idle-exit" and i + 1 < len(args):
                idle_exit = float(args[i + 1]); i += 2
            elif args[i] == "--prewarm-models" and i + 1 < len(args):
                pw_models = [x.strip() for x in args[i + 1].split(",") if x.strip()]; i += 2
            else:
                i += 1
        out = {"mode": "daemon", "queue_dir": qdir, "idle_exit": idle_exit}
        if pw_models:
            out["prewarm_models"] = pw_models
        return out
    if args[0] == "--job-file" and len(args) >= 2:
        return {"mode": "job", "job_file": args[1]}
    return {"mode": "job", "job_file": args[0]}

def main():
    parsed = parse_cli(sys.argv[1:])
    mode = parsed["mode"]
    if mode == "usage":
        sys.exit("Usage: feimu_refine_remote.py <job.json|--job-file job.json|--prewarm|--daemon --queue-dir dir [--idle-exit 900] [--prewarm-models k1,k2]>")
    if mode == "prewarm":
        run_prewarm(); return
    if mode == "daemon":
        run_daemon(parsed["queue_dir"], idle_exit=parsed["idle_exit"], prewarm_models=parsed.get("prewarm_models")); return
    job_arg = Path(parsed["job_file"])
    if not run_job(json.loads(job_arg.read_text(encoding="utf-8")), job_arg=job_arg, model_cache=None, keep_model=False):
        sys.exit(1)
if __name__ == "__main__":
    main()
