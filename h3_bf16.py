"""Official FL2VA BF16 backend for one supported GPU with at least 80 GB. Invoked only by BF16 workers."""
import atexit, collections, copy, gc, importlib, importlib.util, inspect, json, math, os, re, select, shutil, subprocess, sys, tempfile, threading, wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

os.environ.setdefault("HF_XET_HIGH_PERFORMANCE", "1")

REV = "42ed227ee7df40d41602854ae760620d6eb651fe"
DIFFUSERS = "84532a058702c74ae5d1dd6ceb05683fc5d5e768"
REPO = "MiniMaxAI/MiniMax-H3"
PARTS = {"transformer", "text_encoder", "vae", "audio_vae", "scheduler", "audio_scheduler", "tokenizer", "processor"}
FILES = {"LICENSE", "model_index.json", "modular_model_index.json"}
COPY_BUF_BYTES = 8 * 1024 * 1024
DEFAULT_PINNED_BUDGET_GB = 24.0
DEFAULT_FRAME_CHUNK = 12
DEFAULT_FF_CHUNK = 4096
MAX_PROMPT_CACHE = 32
_NET_FUSE_FS = frozenset({"fuse", "gcsfuse", "nfs", "nfs4", "cifs", "smb", "smb3", "smbfs", "sshfs", "davfs", "9p"})

_WORKER_LOCK = threading.Lock()
_WORKERS = {}


class _WorkerCrashError(RuntimeError):
    def __init__(self, message, oom=False):
        super().__init__(message)
        self.oom = oom


def compute_pinned_ring_budget_gb(host_ram_gib, requested_gb=DEFAULT_PINNED_BUDGET_GB):
    """Bound pinned staging ring buffer so we never pin full 144 GB weights on a 145 GiB host."""
    return round(max(2.0, min(float(requested_gb), float(host_ram_gib) * 0.20, 32.0)), 2)


def resolve_accel_mode(env=None):
    """Strict BF16 is default; H3_BF16_STRICT=1 always disables lossy hooks."""
    env = os.environ if env is None else env
    raw_strict = env.get("H3_BF16_STRICT")
    prod_req = env.get("H3_BF16_PROD_ACCEL", "0") == "1"
    strict = (raw_strict != "0") if raw_strict is not None else (not prod_req)
    prod = (not strict) and prod_req
    return {
        "strict": strict,
        "prod_accel": prod,
        "allow_fa3": env.get("H3_BF16_FA3", "1") != "0",
        "allow_sageattn": prod and env.get("H3_BF16_SAGEATTN", "1") != "0",
        "allow_fbcache": prod and env.get("H3_BF16_FBCACHE", "1") != "0",
        "fbcache_rdt": float(env.get("H3_BF16_FBCACHE_RDT", "0.06")),
        "pinned_budget_gb": float(env.get("H3_BF16_PINNED_BUDGET_GB", str(DEFAULT_PINNED_BUDGET_GB))),
        "group_offload": env.get("H3_BF16_GROUP_OFFLOAD", "0") == "1",
    }


def copy_file_atomic(src_path, dst_path, expected_size=None, buf_size=COPY_BUF_BYTES, skip_existing=False):
    src_path, dst_path = Path(src_path), Path(dst_path)
    if skip_existing and dst_path.is_file() and (expected_size is None or dst_path.stat().st_size == expected_size):
        return False
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst_path.with_name(dst_path.name + ".partial")
    try:
        with src_path.open("rb") as fin, tmp.open("wb") as fout:
            shutil.copyfileobj(fin, fout, buf_size)
        if expected_size is not None and tmp.stat().st_size != expected_size:
            raise RuntimeError(f"暂存分片不完整: {dst_path.name}")
        os.replace(tmp, dst_path)
        return True
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _ff_chunk_size(env=None):
    raw = (os.environ if env is None else env).get("H3_BF16_FF_CHUNK", "").strip()
    return int(raw) if raw.isdigit() and int(raw) > 0 else DEFAULT_FF_CHUNK


def _is_network_or_fuse_mount(path, mounts_file="/proc/mounts"):
    """Detect whether path resides on Google Drive / FUSE / network filesystem."""
    cands = [os.path.normpath(str(path)), os.path.abspath(str(path))]
    try:
        cands.append(str(Path(path).resolve()))
    except OSError:
        pass
    if any(c == "/content/drive" or c.startswith("/content/drive/") for c in cands):
        return True
    mp_path = Path(mounts_file)
    if not mp_path.is_file():
        return False
    try:
        lines = mp_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return False
    best_len, best_fs = -1, ""
    for line in lines:
        parts = line.split()
        if len(parts) < 3:
            continue
        mp = os.path.normpath(parts[1].replace("\\040", " ").replace("\\011", "\t"))
        fs = parts[2].lower()
        if len(mp) > best_len and any(c == mp or mp == "/" or c.startswith(mp + "/") for c in cands):
            best_len, best_fs = len(mp), fs
    return best_fs in _NET_FUSE_FS or best_fs.startswith("fuse.")


def parallel_stage_weights(src_dir, dst_dir, manifest, max_workers=None):
    src_dir, dst_dir = Path(src_dir), Path(dst_dir)
    todo = [
        f for f, sz in manifest.items()
        if (src_dir / f).is_file() and (src_dir / f).stat().st_size == sz
        and (not (dst_dir / f).is_file() or (dst_dir / f).stat().st_size != sz)
    ]
    if not todo:
        return []
    if isinstance(max_workers, int) and not isinstance(max_workers, bool) and max_workers > 0:
        workers = max_workers
    else:
        workers = 8 if _is_network_or_fuse_mount(src_dir) else 2
    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(todo)))) as pool:
        list(pool.map(lambda f: copy_file_atomic(src_dir / f, dst_dir / f, manifest[f], skip_existing=True), todo))
    return todo


def stage_from_gcs(gcs_uri, dst_dir):
    dst_dir = Path(dst_dir)
    dst_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["gcloud", "storage", "cp", "-r", gcs_uri.rstrip("/") + "/*", str(dst_dir)], check=True)


def prepare(progress=None):
    import psutil
    from huggingface_hub import HfApi, snapshot_download

    os.environ.setdefault("HF_XET_HIGH_PERFORMANCE", "1")
    os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")
    info = subprocess.check_output(["nvidia-smi", "--query-gpu=name,memory.total,memory.free", "--format=csv,noheader,nounits"], text=True)
    name, total, free = info.splitlines()[0].rsplit(",", 2)
    if not re.search(r"\b(?:[AH]100|G4|RTX\s+PRO\s+6000\s+Blackwell)\b", name) or int(total) < 78000 or int(free) < 73500:
        raise RuntimeError("BF16 需要一张空闲的 A100/H100 80 GB 或 G4 96 GB。")
    ram = psutil.virtual_memory().available
    for cap, used in (("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory.current"),
                      ("/sys/fs/cgroup/memory/memory.limit_in_bytes", "/sys/fs/cgroup/memory/memory.usage_in_bytes")):
        if Path(cap).exists() and Path(used).exists() and (v := Path(cap).read_text().strip()).isdigit():
            stat = Path(used).with_name("memory.stat")
            fields = dict(line.split() for line in stat.read_text().splitlines()) if stat.exists() else {}
            reclaim = int(fields.get("inactive_file", fields.get("total_inactive_file", 0)))
            ram = min(ram, int(v) - int(Path(used).read_text()) + reclaim)
    if ram < 145 * 2**30:
        raise RuntimeError("BF16 工作端支持首帧续拍，请启用高 RAM（建议至少 145 GiB 可用）。")

    data = Path(os.environ.get("H3_BF16_MODEL_DIR", "/content/drive/MyDrive/MiniMax-H3-BF16/models")) / REV
    manifest = {
        x.rfilename: x.size for x in HfApi().model_info(REPO, revision=REV, files_metadata=True).siblings
        if x.rfilename in FILES or x.rfilename.partition("/")[0] in PARTS
    }
    if not all(any(f.startswith(d + "/") for f in manifest) for d in PARTS) or not all(isinstance(v, int) for v in manifest.values()):
        raise ValueError("权重清单不完整")

    def pending(root):
        return [f for f, n in manifest.items() if not (root / f).is_file() or (root / f).stat().st_size != n]

    scratch = Path("/mnt/local-scratch")
    use_scratch = scratch.is_mount() and scratch not in data.parents
    src = (scratch / ("h3-bf16-" + REV[:7])) if use_scratch else data
    src.mkdir(parents=True, exist_ok=True)

    gcs_uri = os.environ.get("H3_BF16_GCS_URI", "").strip()
    missing = pending(src)
    if gcs_uri and missing:
        if shutil.disk_usage(src).free < sum(manifest[f] for f in missing) + 5_000_000_000:
            raise RuntimeError("本地暂存盘空间不足")
        if progress:
            progress.weights(src, manifest, "copying")
        stage_from_gcs(gcs_uri, src)
        missing = pending(src)

    if use_scratch and missing and data.is_dir():
        reusable = {f: manifest[f] for f in missing if (data / f).is_file() and (data / f).stat().st_size == manifest[f]}
        if reusable:
            if shutil.disk_usage(src).free < sum(reusable.values()) + 5_000_000_000:
                raise RuntimeError("本地暂存盘空间不足")
            if progress:
                progress.weights(src, manifest, "copying")
            parallel_stage_weights(data, src, reusable)
            missing = pending(src)

    if missing:
        if progress:
            progress.weights(src, manifest)
        if shutil.disk_usage(src).free < sum(manifest[f] for f in missing) + 5_000_000_000:
            raise RuntimeError("本地暂存盘空间不足" if use_scratch else "Drive 空间不足")
        snapshot_download(REPO, revision=REV, allow_patterns=sorted(missing), local_dir=str(src), max_workers=8)
    elif progress:
        progress.weights(src, manifest)
    if pending(src):
        raise RuntimeError("BF16 权重不完整")

    if use_scratch and os.environ.get("H3_BF16_SYNC_DRIVE") == "1":
        data.mkdir(parents=True, exist_ok=True)
        drive_missing = pending(data)
        if drive_missing and shutil.disk_usage(data).free >= sum(manifest[f] for f in drive_missing) + 5_000_000_000:
            parallel_stage_weights(src, data, {f: manifest[f] for f in drive_missing}, max_workers=4)

    if progress:
        progress.stage("environment")
    venv = Path("/content/minimax-h3-bf16-env")
    py = venv / "bin/python"
    if not py.exists():
        subprocess.run([sys.executable, "-m", "venv", "--without-pip", "--system-site-packages", str(venv)], check=True)
    marker = venv / ("studio-ready-" + DIFFUSERS)
    if not marker.is_file():
        subprocess.run([str(py), "-m", "pip", "install", "--quiet",
                        "diffusers @ git+https://github.com/huggingface/diffusers.git@" + DIFFUSERS,
                        "transformers==5.22.2", "accelerate>=1.6", "huggingface_hub", "av", "safetensors", "sentencepiece"], check=True)
        subprocess.run([str(py), "-c",
                        "import av,torch,torchaudio; from diffusers import ComponentsManager,ModularPipeline; "
                        "from diffusers.utils.export_utils import encode_video; assert torch.cuda.is_bf16_supported()"], check=True)
        marker.touch()
    if progress:
        progress.stage("ready")
    return str(py), str(src)


def frame_plan(seconds):
    target = round(seconds * 24)
    native = max(124, min(345, 5 + 17 * math.ceil((target - 5) / 17)))
    return native, target


def _has_audio_stream(path):
    """Return True if media file contains at least one audio stream (checked via ffprobe)."""
    if shutil.which("ffprobe") is None:
        return True
    try:
        out = subprocess.check_output(
            ["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(path)],
            text=True, timeout=15,
        )
        return bool(out.strip())
    except Exception:
        return False


def _build_timeline_filters(seconds, native, target_frames, has_audio=True, fps=24, audio_input_idx=0):
    ratio = max(1.0, float(target_frames) / max(1, int(native)))
    vf = (
        f"[0:v:0]setpts=PTS*{ratio:.8f},fps={int(fps)},"
        f"tpad=stop_mode=clone:stop_duration=0.2,trim=end_frame={int(target_frames)},setpts=PTS-STARTPTS[v]"
    )
    if not has_audio:
        return vf, ["-map", "[v]"]
    af = f"[{int(audio_input_idx)}:a:0]atempo={1.0 / ratio:.8f},apad=pad_dur=1,atrim=end={float(seconds):.6f},asetpts=PTS-STARTPTS[a]"
    return f"{vf};{af}", ["-map", "[v]", "-map", "[a]"]


def build_single_pass_mux_cmd(base, film, seconds, native, target_frames, has_audio: bool = True):
    """Single combined ffmpeg filtergraph pass with bounded finite video and optional audio streams."""
    flt, maps = _build_timeline_filters(seconds, native, target_frames, has_audio=has_audio, fps=24, audio_input_idx=0)
    cmd = ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", str(base), "-filter_complex", flt, *maps]
    cmd += ["-c:v", "libx264", "-preset", "fast", "-crf", "17", "-pix_fmt", "yuv420p"]
    if has_audio:
        cmd += ["-c:a", "aac", "-b:a", "192k"]
    cmd += ["-movflags", "+faststart", str(film)]
    return cmd


def _write_audio_wav(audio, sample_rate, wav_path):
    import numpy as np
    arr = audio.detach().float().cpu().numpy() if hasattr(audio, "detach") else np.asarray(audio, dtype=np.float32)
    arr = np.squeeze(arr)
    if arr.ndim == 1:
        channels, data = 1, arr[:, None]
    elif arr.shape[0] <= 8 and arr.shape[0] < arr.shape[1]:
        channels, data = arr.shape[0], arr.T
    else:
        channels, data = arr.shape[1], arr
    with wave.open(str(wav_path), "wb") as wf:
        wf.setnchannels(int(channels))
        wf.setsampwidth(2)
        wf.setframerate(int(sample_rate))
        step = max(1, int(sample_rate) * 4)
        for i in range(0, len(data), step):
            wf.writeframes(np.rint(np.clip(data[i:i + step], -1.0, 1.0) * 32767.0).astype("<i2").tobytes())


def _frame0_view(arr):
    """Return frame-0 slice after inspecting actual tensor/ndarray dimensionality."""
    ndim = getattr(arr, "ndim", 0)
    if ndim >= 5:
        return arr[0, :, 0] if (arr.shape[1] in (3, 4) and arr.shape[-1] not in (3, 4)) else arr[0, 0]
    return arr[0] if ndim == 4 else arr


def _detect_neg1_1(frames):
    """Sample only frame 0 to decide whether float frames are in [-1, 1] without full-clip GPU sync."""
    import numpy as np
    if not hasattr(frames, "detach") and not isinstance(frames, np.ndarray):
        frames = frames[0] if isinstance(frames, (list, tuple)) and frames else next(iter(frames), None)
    if frames is None or (hasattr(frames, "mode") and hasattr(frames, "size")):
        return False
    if hasattr(frames, "detach"):
        import torch
        if frames.dtype == torch.uint8 or frames.numel() == 0:
            return False
        sample = _frame0_view(frames.detach())
        return bool(sample.numel()) and float(sample.min().item()) < -0.05
    arr = frames if isinstance(frames, np.ndarray) else np.asarray(frames)
    if arr.dtype == np.uint8 or arr.size == 0:
        return False
    sample = _frame0_view(arr)
    return bool(sample.size) and float(sample.min()) < -0.05


def encode_frames_chunked(frames, output_path, fps=24, audio=None, audio_sample_rate=None,
                          chunk_size=DEFAULT_FRAME_CHUNK, value_range="auto",
                          seconds=None, native_frames=None, target_frames=None):
    """Stream uint8 frame chunks to ffmpeg stdin; optional timeline filtergraph enables true single-pass H.264."""
    import numpy as np
    if value_range not in ("auto", "neg1_1", "0_1"):
        raise ValueError(f"不支持的 value_range: {value_range!r}")
    if shutil.which("ffmpeg") is None:
        from diffusers.utils.export_utils import encode_video
        return encode_video(frames, fps=fps, output_path=output_path, audio=audio, audio_sample_rate=audio_sample_rate)

    total = len(frames)
    if total == 0:
        raise ValueError("空视频帧序列")
    scale_neg1_1 = True if value_range == "neg1_1" else (False if value_range == "0_1" else _detect_neg1_1(frames))

    def to_u8(batch):
        if hasattr(batch, "detach"):
            import torch
            t = batch.detach()
            if t.ndim == 4 and t.shape[1] in (3, 4) and t.shape[-1] not in (3, 4):
                t = t.permute(0, 2, 3, 1)
            t = t[..., :3]
            if t.dtype != torch.uint8:
                t = t.float()
                if scale_neg1_1:
                    t = (t + 1.0) * 0.5
                t = (t.clamp(0.0, 1.0) * 255.0).round().to(torch.uint8)
            return np.ascontiguousarray(t.cpu().numpy())
        arr = np.asarray(batch)
        if arr.ndim == 3:
            arr = arr[None, ...]
        if arr.ndim == 4 and arr.shape[1] in (3, 4) and arr.shape[-1] not in (3, 4):
            arr = np.transpose(arr, (0, 2, 3, 1))
        arr = arr[..., :3]
        if arr.dtype != np.uint8:
            arr = arr.astype(np.float32, copy=False)
            if scale_neg1_1:
                arr = (arr + 1.0) * 0.5
            arr = np.rint(np.clip(arr, 0.0, 1.0) * 255.0).astype(np.uint8)
        return np.ascontiguousarray(arr)

    grab = lambda a, b: np.stack([np.asarray(x) for x in frames[a:b]]) if isinstance(frames, list) else frames[a:b]
    first = to_u8(grab(0, min(chunk_size, total)))
    h, w = int(first.shape[1]), int(first.shape[2])
    audio_wav = None
    try:
        cmd = ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-f", "rawvideo", "-vcodec", "rawvideo",
               "-pix_fmt", "rgb24", "-s", f"{w}x{h}", "-r", str(fps), "-i", "pipe:0"]
        has_audio = audio is not None and bool(audio_sample_rate)
        if has_audio:
            fd, audio_wav = tempfile.mkstemp(suffix=".wav", dir=str(Path(output_path).parent))
            os.close(fd)
            _write_audio_wav(audio, audio_sample_rate, audio_wav)
            cmd += ["-i", audio_wav]
        if seconds is not None or target_frames is not None:
            plan_native, plan_target = frame_plan(float(seconds)) if seconds is not None else (total, int(target_frames))
            eff_native = int(native_frames) if native_frames else plan_native
            eff_target = int(target_frames) if target_frames else plan_target
            eff_seconds = float(seconds) if seconds is not None else (eff_target / float(fps))
            flt, maps = _build_timeline_filters(eff_seconds, eff_native, eff_target, has_audio=has_audio, fps=fps, audio_input_idx=1)
            cmd += ["-filter_complex", flt, *maps]
        elif has_audio:
            cmd += ["-map", "0:v:0", "-map", "1:a:0"]
        cmd += ["-c:v", "libx264", "-preset", "fast", "-crf", "17", "-pix_fmt", "yuv420p"]
        if has_audio:
            cmd += ["-c:a", "aac", "-b:a", "192k"]
        cmd += ["-movflags", "+faststart", str(output_path)]
        with tempfile.TemporaryFile(mode="w+b") as err_fp:
            proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=err_fp)
            try:
                try:
                    proc.stdin.write(memoryview(first).cast("B"))
                    for start in range(first.shape[0], total, chunk_size):
                        proc.stdin.write(memoryview(to_u8(grab(start, min(total, start + chunk_size)))).cast("B"))
                except BrokenPipeError:
                    pass
                finally:
                    try: proc.stdin.close()
                    except OSError: pass
                rc = proc.wait()
            except BaseException:
                if proc.poll() is None:
                    proc.terminate()
                    try: proc.wait(timeout=5)
                    except subprocess.TimeoutExpired: proc.kill(); proc.wait()
                raise
            if rc != 0:
                err_fp.seek(0, os.SEEK_END); err_fp.seek(max(0, err_fp.tell() - 4096))
                raise RuntimeError("chunked ffmpeg encode failed: " + err_fp.read().decode(errors="replace")[-300:])
    finally:
        if audio_wav:
            Path(audio_wav).unlink(missing_ok=True)


def _has_group_offloading():
    try:
        from diffusers.hooks import apply_group_offloading
        return callable(apply_group_offloading)
    except Exception:
        return False


def _configure_offload(pipe, mode, torch_mod):
    """Opt-in stream-overlapped group offload; strictly mutually exclusive with ComponentsManager auto-offload."""
    opt_in = bool(mode.get("group_offload")) if "group_offload" in mode else (os.environ.get("H3_BF16_GROUP_OFFLOAD", "0") == "1")
    transformer, cm = getattr(pipe, "transformer", None), getattr(pipe, "components_manager", None)
    if not opt_in or transformer is None or getattr(transformer, "_h3_group_offloaded", False) or getattr(cm, "_h3_auto_offload_enabled", False):
        return False
    try:
        from diffusers.hooks import apply_group_offloading
    except Exception:
        return False
    try:
        import psutil
        host_gib = psutil.virtual_memory().total / 2**30
    except Exception:
        host_gib = 145.0
    budget_gb = compute_pinned_ring_budget_gb(host_gib, mode.get("pinned_budget_gb", DEFAULT_PINNED_BUDGET_GB))
    sig = inspect.signature(apply_group_offloading)
    kwargs = {"onload_device": "cuda", "offload_device": "cpu", "offload_type": "block_level"}
    for key, val in (("num_blocks_per_group", 1), ("use_stream", True), ("non_blocking", True), ("record_stream", True), ("low_cpu_mem_usage", True)):
        if key in sig.parameters:
            kwargs[key] = val
    budget_key = next((k for k in ("pinned_memory_budget_gb", "max_pinned_memory_gb", "pinned_budget_gb") if k in sig.parameters), None)
    if budget_key:
        kwargs[budget_key] = budget_gb
    apply_group_offloading(transformer, **kwargs)
    transformer._h3_group_offloaded = True
    detail = f"{budget_key}={budget_gb:.1f} GiB" if budget_key else f"block_level, num_blocks_per_group={kwargs.get('num_blocks_per_group', 1)}"
    print(f"[h3_bf16] stream-overlapped group offload enabled ({detail})", file=sys.stderr, flush=True)
    return True


def _apply_attention_and_cache_hooks(pipe, mode, torch_mod):
    """Auto-enable lossless FA3 on Hopper; gate lossy SageAttention2/FBCache behind prod_accel."""
    transformer = getattr(pipe, "transformer", None)
    info = {"backend": "default", "fbcache": False}
    if transformer is None:
        return info
    is_hopper = False
    if hasattr(torch_mod, "cuda") and torch_mod.cuda.is_available():
        try:
            is_hopper = torch_mod.cuda.get_device_capability()[0] >= 9
        except Exception:
            pass
    if mode["prod_accel"]:
        print("[h3_bf16] PROD_ACCEL active: near-lossless video acceleration enabled", file=sys.stderr, flush=True)
        if mode["allow_sageattn"] and importlib.util.find_spec("sageattention") is not None and hasattr(transformer, "set_attention_backend"):
            try:
                transformer.set_attention_backend("sage")
                info["backend"] = "sage"
                print("[h3_bf16] PROD_ACCEL active: SageAttention2 enabled", file=sys.stderr, flush=True)
            except Exception:
                pass
        if mode["allow_fbcache"] and importlib.util.find_spec("para_attn") is not None:
            try:
                from para_attn.first_block_cache.diffusers_adapters import apply_cache_on_pipe
                apply_cache_on_pipe(pipe, residual_diff_threshold=mode["fbcache_rdt"])
                info["fbcache"] = True
                print(f"[h3_bf16] PROD_ACCEL active: FBCache (ParaAttention, rdt={mode['fbcache_rdt']}) enabled", file=sys.stderr, flush=True)
            except Exception:
                pass
    if info["backend"] == "default" and mode["allow_fa3"] and is_hopper and importlib.util.find_spec("flash_attn_interface") is not None:
        if hasattr(transformer, "set_attention_backend"):
            try:
                transformer.set_attention_backend("flash_3")
                info["backend"] = "flash_3"
                print("[h3_bf16] strict BF16: FlashAttention-3 enabled on Hopper SM>=9.0", file=sys.stderr, flush=True)
            except Exception:
                pass
    return info


def _audit_strict_bf16(pipe, torch_mod):
    audit = {}
    for name in ("transformer", "text_encoder", "vae"):
        model = getattr(pipe, name, None)
        if model is None:
            continue
        if getattr(model, "is_quantized", False):
            raise RuntimeError(f"strict BF16 审计失败: {name} 被意外量化")
        dtypes = collections.Counter(str(p.dtype) for p in model.parameters())
        if not all(p.dtype in (torch_mod.bfloat16, torch_mod.float32) for p in model.parameters()):
            raise RuntimeError(f"strict BF16 审计失败: {name} 存在非 BF16/FP32 参数 {dict(dtypes)}")
        audit[name] = dict(dtypes)
    return audit


def _is_pipeline_state(obj):
    if obj is None or isinstance(obj, (tuple, list, dict, str, bytes)):
        return False
    for mod_name in ("diffusers", "diffusers.modular_pipelines", "diffusers.modular_pipelines.modular_pipeline"):
        try:
            cls = getattr(importlib.import_module(mod_name), "PipelineState", None)
            if isinstance(cls, type):
                return isinstance(obj, cls)
        except Exception:
            continue
    return type(obj).__name__ == "PipelineState"


def _to_cpu_detached(val):
    if hasattr(val, "detach") and hasattr(val, "cpu"):
        return val.detach().cpu()
    if isinstance(val, dict):
        return {k: _to_cpu_detached(v) for k, v in val.items()}
    if isinstance(val, list):
        return [_to_cpu_detached(v) for v in val]
    if isinstance(val, tuple):
        return tuple(_to_cpu_detached(v) for v in val)
    return val


def _copy_pipeline_state(state, to_cpu=False):
    cloned = copy.copy(state)
    if hasattr(state, "__dict__"):
        for k, v in state.__dict__.items():
            if to_cpu:
                cloned.__dict__[k] = _to_cpu_detached(v)
            elif isinstance(v, dict):
                cloned.__dict__[k] = {dk: (dict(dv) if isinstance(dv, dict) else (list(dv) if isinstance(dv, list) else dv)) for dk, dv in v.items()}
            elif isinstance(v, list):
                cloned.__dict__[k] = list(v)
    return cloned


class ResidentH3Session:
    """Long-lived GPU pipeline session eliminating per-shot 144 GB cold reloads."""

    def __init__(self, weights):
        self.weights = weights
        self.mode = resolve_accel_mode()
        self.load_count = 0
        self._workflow = None
        self._pipe = None
        self._manager = None
        self._auto_offload_active = False
        self._prompt_cache = collections.OrderedDict()
        self._active_step_file = None
        self._active_counter = 0

    def _make_manager(self):
        from diffusers import ComponentsManager
        m = ComponentsManager()
        if self.mode.get("group_offload") and _has_group_offloading():
            self._auto_offload_active = False
            try:
                m._h3_auto_offload_enabled = False
            except Exception:
                pass
            return m
        sig = inspect.signature(m.enable_auto_cpu_offload)
        kw = {"device": "cuda:0", "memory_reserve_margin": os.environ.get("H3_BF16_RESERVE_MARGIN", "12GB")}
        for opt in ("non_blocking", "use_stream", "record_stream"):
            if opt in sig.parameters:
                kw[opt] = True
        m.enable_auto_cpu_offload(**kw)
        self._auto_offload_active = True
        try:
            m._h3_auto_offload_enabled = True
        except Exception:
            pass
        return m

    @staticmethod
    def _chunk_ff(fn, chunk_size=None):
        step = int(chunk_size) if (isinstance(chunk_size, int) and chunk_size > 0) else _ff_chunk_size()
        def forward(x):
            for span in x.split(step, dim=-2):
                span.copy_(fn(span))
            return x
        return forward

    def _install_hooks(self, pipe, torch_mod):
        vae = getattr(pipe, "vae", None)
        if vae is not None and hasattr(vae, "enable_tiling") and not getattr(vae, "_h3_tiling_enabled", False):
            vae.enable_tiling(tile_sample_min_height=512, tile_sample_min_width=512)
            vae._h3_tiling_enabled = True
        tr = getattr(pipe, "transformer", None)
        if tr is not None and getattr(tr, "_h3_hooks_installed", False):
            return
        if tr is not None and hasattr(tr, "transformer_blocks"):
            for block in tr.transformer_blocks:
                if not getattr(block.ff, "_h3_chunked", False):
                    block.ff.forward = self._chunk_ff(block.ff.forward)
                    block.ff._h3_chunked = True
        if not self._auto_offload_active:
            _configure_offload(pipe, self.mode, torch_mod)
        _apply_attention_and_cache_hooks(pipe, self.mode, torch_mod)
        if self.mode["strict"]:
            _audit_strict_bf16(pipe, torch_mod)
        if tr is not None and hasattr(tr, "register_forward_hook") and not getattr(tr, "_h3_step_hooked", False):
            def _on_step(*_unused):
                self._active_counter += 1
                if self._active_step_file:
                    Path(self._active_step_file).write_text(str(self._active_counter))
            tr.register_forward_hook(_on_step)
            tr._h3_step_hooked = True
        if tr is not None:
            tr._h3_hooks_installed = True

    def ensure_loaded(self, workflow):
        import torch
        from diffusers import ModularPipeline
        if self._pipe is not None and self._workflow == workflow:
            return self._pipe
        shared = {}
        if self._pipe is not None:
            for k in ("transformer", "text_encoder", "vae", "audio_vae", "tokenizer", "processor", "scheduler", "audio_scheduler"):
                if (comp := getattr(self._pipe, k, None)) is not None:
                    shared[k] = comp
        if self._manager is None:
            self._manager = self._make_manager()
        pipe = ModularPipeline.from_pretrained(self.weights, workflow=workflow, components_manager=self._manager, local_files_only=True)
        if shared and hasattr(pipe, "update_components"):
            try:
                pipe.update_components(**shared)
                missing = [k for k in (getattr(pipe, "expected_components", None) or {}) if getattr(pipe, k, None) is None]
                if missing:
                    pipe.load_components(names=missing, dtype=torch.bfloat16)
            except Exception:
                shared = {}
        if not shared:
            if self._pipe is not None:
                del self._pipe
                self._clear_cuda()
            pipe.load_components(dtype=torch.bfloat16)
            self.load_count += 1
        self._install_hooks(pipe, torch)
        self._pipe, self._workflow = pipe, workflow
        return pipe

    @staticmethod
    def _clear_cuda():
        import torch
        gc.collect()
        if hasattr(torch, "cuda") and torch.cuda.is_available():
            torch.cuda.empty_cache()

    def _cache_prompt_state(self, prompt, state):
        if not _is_pipeline_state(state):
            return False
        self._prompt_cache[prompt] = _copy_pipeline_state(state, to_cpu=True)
        self._prompt_cache.move_to_end(prompt)
        while len(self._prompt_cache) > MAX_PROMPT_CACHE:
            self._prompt_cache.popitem(last=False)
        return True

    def _get_cached_prompt_state(self, prompt):
        cached = self._prompt_cache.get(prompt)
        if cached is None or not _is_pipeline_state(cached):
            return None
        self._prompt_cache.move_to_end(prompt)
        return _copy_pipeline_state(cached, to_cpu=False)

    def encode_prompts_stage(self, prompts):
        """Stage 1 of cross-shot batching: pre-encode T2VA prompts only via a PipelineState text-encoder block."""
        import torch
        missing = [p for p in dict.fromkeys(prompts) if p not in self._prompt_cache]
        if not missing:
            return 0
        pipe = self.ensure_loaded("t2va")
        blocks = getattr(pipe, "blocks", None)
        sub_blocks = getattr(blocks, "sub_blocks", None)
        te_block = sub_blocks.get("text_encoder") if isinstance(sub_blocks, dict) else None
        if te_block is None:
            return 0
        if hasattr(te_block, "init_pipeline"):
            encoder = te_block.init_pipeline(self.weights, components_manager=self._manager)
            shared = {k: getattr(pipe, k) for k in ("text_encoder", "tokenizer", "processor") if getattr(pipe, k, None) is not None}
            if shared and hasattr(encoder, "update_components"):
                encoder.update_components(**shared)
        elif callable(te_block):
            encoder = te_block
        else:
            return 0
        cached = 0
        with torch.inference_mode():
            for prompt in missing:
                state = encoder(prompt=prompt)
                if not self._cache_prompt_state(prompt, state):
                    break
                cached += 1
        self._clear_cuda()
        return cached

    def render_one(self, cfg):
        import torch
        from PIL import Image
        workflow = "fl2va" if cfg.get("first") else "t2va"
        pipe = self.ensure_loaded(workflow)
        args = dict(width=cfg["width"], height=cfg["height"], num_frames=cfg["frames"],
                    num_inference_steps=cfg.get("steps", 50), generator=torch.Generator().manual_seed(cfg["seed"]),
                    output=["videos", "audio", "sampling_rate"])
        if workflow == "fl2va":
            args.update(prompt=cfg["prompt"], image=Image.open(cfg["first"]).convert("RGB"))
        else:
            cached_state = self._get_cached_prompt_state(cfg["prompt"])
            if cached_state is not None:
                args["state"] = cached_state
            else:
                args["prompt"] = cfg["prompt"]
        self._active_step_file, self._active_counter = cfg.get("step_file"), 0
        try:
            with torch.inference_mode():
                result = pipe(**args)
            audio_val = result.get("audio")
            audio_clip = audio_val[0] if (audio_val is not None and len(audio_val) > 0) else None
            sample_rate = result.get("sampling_rate")
            has_audio = audio_clip is not None and bool(sample_rate)
            sec, tgt = cfg.get("seconds"), cfg.get("target_frames")
            single_pass = bool((sec is not None or tgt is not None) and shutil.which("ffmpeg") is not None)
            encode_frames_chunked(
                result["videos"][0], output_path=cfg["output"], fps=24,
                audio=audio_clip if has_audio else None,
                audio_sample_rate=sample_rate if has_audio else None,
                seconds=sec,
                native_frames=cfg.get("frames") if (sec is not None or tgt is not None) else None,
                target_frames=tgt,
            )
        finally:
            self._active_step_file = None
            self._clear_cuda()
        return {"ok": True, "output": cfg["output"], "load_count": self.load_count, "workflow": workflow,
                "has_audio": has_audio, "single_pass": single_pass}


def generate(cfg):
    return ResidentH3Session(cfg["weights"]).render_one(cfg)


def _is_oom_error(exc):
    msg = f"{type(exc).__name__}: {exc}".lower()
    return "out of memory" in msg or "cuda error" in msg or "oom" in msg


def _worker_main():
    # Dedicate fd 1 exclusively to JSON-lines IPC; route all prints/library logs to stderr.
    ipc_fd = os.dup(1)
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    ipc_out = os.fdopen(ipc_fd, "w", buffering=1, encoding="utf-8")
    send = lambda obj: (ipc_out.write(json.dumps(obj, ensure_ascii=False) + "\n"), ipc_out.flush())
    session = None
    for raw in sys.stdin:
        if not (line := raw.strip()):
            continue
        req = json.loads(line)
        cmd = req.get("cmd")
        if cmd == "shutdown":
            send({"event": "bye"})
            break
        if cmd == "ping":
            send({"event": "pong", "load_count": session.load_count if session else 0})
            continue
        try:
            if cmd == "pre_encode":
                if session is None or session.weights != req["weights"]:
                    session = ResidentH3Session(req["weights"])
                session.encode_prompts_stage(req.get("prompts", []))
                send({"event": "done", "ok": True, "load_count": session.load_count})
            elif cmd == "render":
                cfg = req["cfg"]
                if session is None or session.weights != cfg["weights"]:
                    session = ResidentH3Session(cfg["weights"])
                send({"event": "done", **session.render_one(cfg)})
            else:
                send({"event": "error", "oom": False, "error": f"unknown cmd: {cmd}"})
        except BaseException as exc:
            oom = _is_oom_error(exc)
            send({"event": "error", "oom": oom, "error": f"{type(exc).__name__}: {exc}"})
            if oom:
                break


class _PersistentWorker:
    """Supervisor handle for one resident BF16 GPU worker subprocess."""

    _WAIT_TIMEOUT = 5.0

    def __init__(self, python_exe, weights_dir, log_path=None):
        self.python_exe, self.weights_dir = python_exe, weights_dir
        self.log_path = Path(log_path or os.environ.get("H3_BF16_WORKER_LOG", "/content/h3-bf16-worker-last.log"))
        self.proc = self._log_fp = None

    def _ensure_started(self):
        if self.proc is not None and self.proc.poll() is None:
            return
        self.close()
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self._log_fp = self.log_path.open("a", encoding="utf-8")
        env = {**os.environ, "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1",
               "PYTORCH_CUDA_ALLOC_CONF": "expandable_segments:True", "HF_XET_HIGH_PERFORMANCE": "1"}
        self.proc = subprocess.Popen(
            [self.python_exe, "-u", str(Path(__file__).resolve()), "--worker"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self._log_fp, text=True, bufsize=1, env=env,
        )

    def request(self, payload, on_tick=None, tick_seconds=25.0):
        self._ensure_started()
        try:
            self.proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
            self.proc.stdin.flush()
        except OSError as exc:
            self.close(force=True)
            raise _WorkerCrashError(f"BF16 常驻工作进程写入失败: {exc}", oom=True) from exc
        completed = False
        try:
            fd = self.proc.stdout.fileno()
            while True:
                if not select.select([fd], [], [], tick_seconds)[0]:
                    if on_tick:
                        on_tick()
                    if self.proc.poll() is not None:
                        rc = self.proc.returncode
                        self.close()
                        raise _WorkerCrashError(f"BF16 常驻工作进程意外退出 (rc={rc})", oom=True)
                    continue
                line = self.proc.stdout.readline()
                if not line:
                    rc, timed_out = "timeout", False
                    try:
                        rc = self.proc.wait(timeout=self._WAIT_TIMEOUT)
                    except subprocess.TimeoutExpired:
                        timed_out = True
                    finally:
                        self.close(force=timed_out)
                    raise _WorkerCrashError(f"BF16 常驻工作进程中断 (rc={rc})", oom=True)
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError as exc:
                    self.close(force=True)
                    raise _WorkerCrashError(f"BF16 常驻工作进程 IPC 损坏: {exc}", oom=True) from exc
                if msg.get("event") == "done":
                    completed = True; return msg
                if msg.get("event") == "error":
                    completed = True; oom = bool(msg.get("oom"))
                    if oom: self.close()
                    raise _WorkerCrashError(msg.get("error", "BF16 生成失败"), oom=oom)
        except BaseException:
            if not completed: self.close(force=True)
            raise

    def close(self, force=False):
        proc, self.proc, log_fp, self._log_fp = self.proc, None, self._log_fp, None
        try:
            if proc is not None:
                try:
                    if proc.poll() is None:
                        if not force:
                            try:
                                proc.stdin.write('{"cmd":"shutdown"}\n'); proc.stdin.flush(); proc.wait(timeout=self._WAIT_TIMEOUT)
                            except Exception:
                                force = True
                        if force and proc.poll() is None:
                            proc.terminate()
                            try: proc.wait(timeout=10)
                            except subprocess.TimeoutExpired: proc.kill(); proc.wait()
                finally:
                    for s in (proc.stdin, proc.stdout):
                        if s:
                            try: s.close()
                            except OSError: pass
        finally:
            if log_fp is not None:
                try: log_fp.close()
                except OSError: pass


def _get_worker(runtime):
    key = (str(runtime[0]), str(runtime[1]))
    with _WORKER_LOCK:
        if key not in _WORKERS:
            _WORKERS[key] = _PersistentWorker(key[0], key[1])
        return _WORKERS[key]


def shutdown_workers():
    with _WORKER_LOCK:
        for worker in list(_WORKERS.values()):
            worker.close()
        _WORKERS.clear()


atexit.register(shutdown_workers)


def _temp_root():
    content = Path("/content")
    return str(content) if content.is_dir() and os.access(content, os.W_OK) else None


def render(runtime, job, ix, piece, previous, update, size, seed):
    if job.get("precision") != "bf16":
        raise ValueError("BF16 执行端拒绝其他模型任务")
    piece = Path(piece)
    seconds = float(job["shots"][ix]["seconds"])
    native, n = frame_plan(seconds)
    worker = _get_worker(runtime)
    with tempfile.TemporaryDirectory(dir=_temp_root()) as td:
        tmp = Path(td)
        base, first, steps = tmp / "original.mp4", tmp / "first.png", tmp / "step"
        if previous and Path(previous).suffix == ".png":
            first.write_bytes(Path(previous).read_bytes())
        elif previous:
            subprocess.run(["ffmpeg", "-loglevel", "error", "-sseof", "-0.18", "-i", str(previous), "-frames:v", "1", str(first)], check=True)
        cfg = dict(weights=runtime[1], first=str(first) if previous else None, seed=seed, frames=native,
                   seconds=seconds, target_frames=n, prompt=job["shots"][ix]["prompt"],
                   width=size[0], height=size[1], step_file=str(steps), output=str(base))
        total_shots = len(job["shots"])

        def on_tick():
            k = steps.read_text().strip() if steps.is_file() else ""
            note = f"去噪 {k}/49" if k.isdigit() else "加载模型"
            update("running", 4, f"BF16 · 第 {ix + 1}/{total_shots} 镜 · {note}")

        result = None
        for attempt in range(2):
            on_tick()
            try:
                result = worker.request({"cmd": "render", "cfg": cfg}, on_tick=on_tick, tick_seconds=25.0)
                break
            except _WorkerCrashError as exc:
                worker.close()
                steps.unlink(missing_ok=True)
                base.unlink(missing_ok=True)
                if attempt == 0 and exc.oom:
                    update("running", 4, f"BF16 · 第 {ix + 1}/{total_shots} 镜 · 显存回收后重启恢复")
                    continue
                raise RuntimeError(f"BF16 生成失败，详见执行端日志: {exc}") from exc

        if isinstance(result, dict) and result.get("single_pass") and base.is_file():
            copy_file_atomic(base, piece)
            return result
        film = tmp / "shot.mp4"
        has_audio = bool(result.get("has_audio")) if (isinstance(result, dict) and "has_audio" in result) else True
        if has_audio and shutil.which("ffprobe") is not None:
            has_audio = _has_audio_stream(base)
        subprocess.run(build_single_pass_mux_cmd(base, film, seconds, native, n, has_audio=has_audio), timeout=900, check=True)
        copy_file_atomic(film, piece)
        return result


def render_shots_batched(runtime, job, shot_specs, update, size, before_shot=None, after_shot=None):
    """Cross-shot stage-batched execution with immediate per-shot checkpointing and OOM resume."""
    if job.get("precision") != "bf16":
        raise ValueError("BF16 执行端拒绝其他模型任务")
    worker = _get_worker(runtime)
    independent_prompts = [
        job["shots"][spec["ix"]]["prompt"] for spec in shot_specs
        if not spec.get("previous") and (before_shot is not None or not (Path(spec["piece"]).is_file() and Path(spec["piece"]).stat().st_size > 0))
    ]
    if len(independent_prompts) > 1:
        def _pre_tick():
            if update:
                update("running", 4, f"BF16 · 预编码 {len(independent_prompts)} 个独立分镜提示词")
        _pre_tick()
        try:
            worker.request({"cmd": "pre_encode", "weights": runtime[1], "prompts": independent_prompts}, on_tick=_pre_tick, tick_seconds=25.0)
        except _WorkerCrashError:
            worker.close()
    results = []
    for spec in shot_specs:
        piece = Path(spec["piece"])
        skip = bool(before_shot(spec)) if before_shot is not None else (piece.is_file() and piece.stat().st_size > 0)
        if skip:
            results.append({"ok": True, "skipped": True, "ix": spec["ix"], "piece": str(piece)})
            continue
        res = render(runtime, job, spec["ix"], piece, spec.get("previous"), spec.get("update") or update, size, spec["seed"])
        if after_shot:
            after_shot(spec, res)
        results.append({**(res or {}), "ix": spec["ix"], "piece": str(piece)})
    return results


if __name__ == "__main__":
    if "--worker" in sys.argv[1:]:
        _worker_main()
    else:
        generate(json.load(sys.stdin))
