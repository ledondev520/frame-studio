"""BF16 weight staging, offline manifest resolution, and single-pass NVENC/x264 video encoding."""
import json
import math
import os
import shutil
import subprocess
import tempfile
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REV = "42ed227ee7df40d41602854ae760620d6eb651fe"
DIFFUSERS = "84532a058702c74ae5d1dd6ceb05683fc5d5e768"
REPO = "MiniMaxAI/MiniMax-H3"
PARTS = {"transformer", "text_encoder", "vae", "audio_vae", "scheduler", "audio_scheduler", "tokenizer", "processor"}
FILES = {"LICENSE", "model_index.json", "modular_model_index.json"}
COPY_BUF_BYTES = 8 * 1024 * 1024
DEFAULT_FRAME_CHUNK = 12
_NET_FUSE_FS = frozenset({"fuse", "gcsfuse", "nfs", "nfs4", "cifs", "smb", "smb3", "smbfs", "sshfs", "davfs", "9p"})
_MANIFEST_CACHE_FILE = ".h3-bf16-manifest.json"
_NVENC_CACHE = {}
BUILTIN_MANIFEST_REV = REV
BUILTIN_MANIFEST = {
    "LICENSE": 17604,
    "audio_scheduler/scheduler_config.json": 96,
    "audio_vae/config.json": 2271,
    "audio_vae/diffusion_pytorch_model.safetensors": 605429340,
    "model_index.json": 2936,
    "modular_model_index.json": 2935,
    "processor/chat_template.json": 5499,
    "processor/merges.txt": 1671839,
    "processor/preprocessor_config.json": 390,
    "processor/tokenizer.json": 7032403,
    "processor/tokenizer_config.json": 11003,
    "processor/video_preprocessor_config.json": 385,
    "processor/vocab.json": 2776833,
    "scheduler/scheduler_config.json": 97,
    "text_encoder/chat_template.json": 5499,
    "text_encoder/config.json": 1474,
    "text_encoder/merges.txt": 1671839,
    "text_encoder/model-00001-of-00014.safetensors": 4932328944,
    "text_encoder/model-00002-of-00014.safetensors": 4875990528,
    "text_encoder/model-00003-of-00014.safetensors": 4875990552,
    "text_encoder/model-00004-of-00014.safetensors": 4875990584,
    "text_encoder/model-00005-of-00014.safetensors": 4875990584,
    "text_encoder/model-00006-of-00014.safetensors": 4875990584,
    "text_encoder/model-00007-of-00014.safetensors": 4875990584,
    "text_encoder/model-00008-of-00014.safetensors": 4875990584,
    "text_encoder/model-00009-of-00014.safetensors": 4875990584,
    "text_encoder/model-00010-of-00014.safetensors": 4875990584,
    "text_encoder/model-00011-of-00014.safetensors": 4875990584,
    "text_encoder/model-00012-of-00014.safetensors": 4875990584,
    "text_encoder/model-00013-of-00014.safetensors": 4875990584,
    "text_encoder/model-00014-of-00014.safetensors": 3270697008,
    "text_encoder/model.safetensors.index.json": 97831,
    "text_encoder/preprocessor_config.json": 390,
    "text_encoder/tokenizer.json": 7032403,
    "text_encoder/tokenizer_config.json": 11003,
    "text_encoder/video_preprocessor_config.json": 385,
    "text_encoder/vocab.json": 2776833,
    "tokenizer/merges.txt": 1671839,
    "tokenizer/tokenizer.json": 7032403,
    "tokenizer/tokenizer_config.json": 11003,
    "tokenizer/vocab.json": 2776833,
    "transformer/config.json": 546,
    "transformer/diffusion_pytorch_model-00001-of-00014.safetensors": 4825958704,
    "transformer/diffusion_pytorch_model-00002-of-00014.safetensors": 4702158032,
    "transformer/diffusion_pytorch_model-00003-of-00014.safetensors": 4933368192,
    "transformer/diffusion_pytorch_model-00004-of-00014.safetensors": 4567069608,
    "transformer/diffusion_pytorch_model-00005-of-00014.safetensors": 4702158080,
    "transformer/diffusion_pytorch_model-00006-of-00014.safetensors": 4933368232,
    "transformer/diffusion_pytorch_model-00007-of-00014.safetensors": 4567069608,
    "transformer/diffusion_pytorch_model-00008-of-00014.safetensors": 4702158080,
    "transformer/diffusion_pytorch_model-00009-of-00014.safetensors": 4933368232,
    "transformer/diffusion_pytorch_model-00010-of-00014.safetensors": 4567069608,
    "transformer/diffusion_pytorch_model-00011-of-00014.safetensors": 4702158080,
    "transformer/diffusion_pytorch_model-00012-of-00014.safetensors": 4933368232,
    "transformer/diffusion_pytorch_model-00013-of-00014.safetensors": 4567069608,
    "transformer/diffusion_pytorch_model-00014-of-00014.safetensors": 4644161920,
    "transformer/diffusion_pytorch_model.safetensors.index.json": 64488,
    "vae/config.json": 2011,
    "vae/diffusion_pytorch_model-00001-of-00003.safetensors": 5061033024,
    "vae/diffusion_pytorch_model-00002-of-00003.safetensors": 4955986528,
    "vae/diffusion_pytorch_model-00003-of-00003.safetensors": 398539336,
    "vae/diffusion_pytorch_model.safetensors.index.json": 74228,
}


def probe_nvenc(ffmpeg_bin="ffmpeg"):
    """Cached 1-frame 64x64 probe for h264_nvenc availability (falls back cleanly to libx264 veryfast)."""
    key = str(ffmpeg_bin or "ffmpeg")
    if key in _NVENC_CACHE:
        return _NVENC_CACHE[key]
    flag = os.environ.get("H3_BF16_NVENC", "auto").strip().lower()
    if flag == "0" or shutil.which(key) is None:
        _NVENC_CACHE[key] = False
        return False
    if flag != "1" and shutil.which("nvidia-smi") is None and not Path("/dev/nvidia0").exists():
        _NVENC_CACHE[key] = False
        return False
    cmd = [
        key, "-nostdin", "-v", "error", "-f", "rawvideo", "-pix_fmt", "yuv420p", "-s", "64x64", "-r", "24", "-i", "-",
        "-frames:v", "1", "-c:v", "h264_nvenc", "-preset", "p4", "-rc", "vbr", "-cq", "17", "-b:v", "0", "-f", "null", "-",
    ]
    try:
        ok = subprocess.run(cmd, input=b"\x00" * (64 * 64 * 3 // 2), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15).returncode == 0
    except Exception:
        ok = False
    _NVENC_CACHE[key] = ok
    return ok


def video_codec_args(use_nvenc=None):
    nv = probe_nvenc() if use_nvenc is None else bool(use_nvenc)
    if nv:
        return ["-c:v", "h264_nvenc", "-preset", "p4", "-rc", "vbr", "-cq", "17", "-b:v", "0", "-pix_fmt", "yuv420p"]
    return ["-c:v", "libx264", "-preset", "veryfast", "-crf", "17", "-pix_fmt", "yuv420p"]


def copy_file_atomic(src_path, dst_path, expected_size=None, buf_size=COPY_BUF_BYTES, skip_existing=False, move=False):
    src_path, dst_path = Path(src_path), Path(dst_path)
    if skip_existing and dst_path.is_file() and (expected_size is None or dst_path.stat().st_size == expected_size):
        return False
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    if move:
        try:
            if src_path.parent.stat().st_dev == dst_path.parent.stat().st_dev:
                if expected_size is not None and src_path.stat().st_size != expected_size:
                    raise RuntimeError(f"暂存分片不完整: {dst_path.name}")
                os.replace(src_path, dst_path)
                return True
        except OSError:
            pass
    tmp = dst_path.with_name(dst_path.name + ".partial")
    try:
        with src_path.open("rb") as fin, tmp.open("wb") as fout:
            shutil.copyfileobj(fin, fout, buf_size)
        if expected_size is not None and tmp.stat().st_size != expected_size:
            raise RuntimeError(f"暂存分片不完整: {dst_path.name}")
        os.replace(tmp, dst_path)
        if move:
            src_path.unlink(missing_ok=True)
        return True
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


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


def parallel_stage_weights(src_dir, dst_dir, manifest, max_workers=None, pool_cls=ThreadPoolExecutor, is_net_fn=None):
    src_dir, dst_dir = Path(src_dir), Path(dst_dir)
    todo = [
        f for f, sz in manifest.items()
        if (src_dir / f).is_file() and (src_dir / f).stat().st_size == sz
        and (not (dst_dir / f).is_file() or (dst_dir / f).stat().st_size != sz)
    ]
    if not todo:
        return []
    check_net = _is_network_or_fuse_mount if is_net_fn is None else is_net_fn
    if isinstance(max_workers, int) and not isinstance(max_workers, bool) and max_workers > 0:
        workers = max_workers
    else:
        workers = 8 if check_net(src_dir) else 2
    with pool_cls(max_workers=max(1, min(workers, len(todo)))) as pool:
        list(pool.map(lambda f: copy_file_atomic(src_dir / f, dst_dir / f, manifest[f], skip_existing=True), todo))
    return todo


def stage_from_gcs(gcs_uri, dst_dir):
    dst_dir = Path(dst_dir)
    dst_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["gcloud", "storage", "cp", "-r", gcs_uri.rstrip("/") + "/*", str(dst_dir)], check=True)


def _manifest_valid(manifest):
    return (
        isinstance(manifest, dict)
        and bool(manifest)
        and all(any(f.startswith(d + "/") for f in manifest) for d in PARTS)
        and all(isinstance(v, int) and v >= 0 for v in manifest.values())
    )


def _load_cached_manifest(roots):
    env_p = os.environ.get("H3_BF16_MANIFEST_JSON", "").strip()
    cands = [Path(env_p)] if env_p else []
    cands.extend(Path(r) / _MANIFEST_CACHE_FILE for r in roots if r)
    for p in cands:
        if not p.is_file():
            continue
        try:
            obj = json.loads(p.read_text(encoding="utf-8"))
            if obj.get("rev") == REV and _manifest_valid(obj.get("files")):
                return obj["files"]
        except Exception:
            continue
    return None


def _scan_local_complete_manifest(root):
    """Build manifest directly from a complete local/GCS-staged BF16 directory without calling HuggingFace."""
    root = Path(root)
    if not (root / "model_index.json").is_file():
        return None
    if not all((root / d).is_dir() for d in PARTS):
        return None
    manifest = {}
    for fn in FILES:
        fp = root / fn
        if fp.is_file():
            manifest[fn] = fp.stat().st_size
    for part in PARTS:
        pdir = root / part
        for fp in pdir.rglob("*"):
            if not fp.is_file():
                continue
            if fp.name.startswith(".") or fp.name.endswith((".partial", ".tmp", ".lock")):
                return None
            rel = fp.relative_to(root).as_posix()
            manifest[rel] = fp.stat().st_size
        # Verify sharded safetensors index completeness if present
        for idx_fp in pdir.glob("*.safetensors.index.json"):
            try:
                wmap = json.loads(idx_fp.read_text(encoding="utf-8")).get("weight_map") or {}
                for shard in set(wmap.values()):
                    if not (pdir / shard).is_file():
                        return None
            except Exception:
                return None
    return manifest if _manifest_valid(manifest) else None


def resolve_manifest(roots, fetch_remote_fn=None):
    """Resolve BF16 file manifest from local cache, built-in pinned manifest, or local tree before hitting HfApi."""
    cached = _load_cached_manifest(roots)
    if cached is not None:
        return cached
    if (fetch_remote_fn is None
            and os.environ.get("H3_BF16_FORCE_REMOTE_MANIFEST", "0") != "1"
            and BUILTIN_MANIFEST_REV == REV
            and _manifest_valid(BUILTIN_MANIFEST)):
        return dict(BUILTIN_MANIFEST)
    for r in roots:
        if r:
            scanned = _scan_local_complete_manifest(r)
            if scanned is not None:
                save_manifest_cache(r, scanned)
                return scanned
    if fetch_remote_fn is None:
        from huggingface_hub import HfApi
        manifest = {
            x.rfilename: x.size for x in HfApi().model_info(REPO, revision=REV, files_metadata=True).siblings
            if x.rfilename in FILES or x.rfilename.partition("/")[0] in PARTS
        }
    else:
        manifest = fetch_remote_fn()
    if not _manifest_valid(manifest):
        raise ValueError("权重清单不完整")
    for r in roots:
        if r and Path(r).is_dir():
            save_manifest_cache(r, manifest)
    return manifest


def save_manifest_cache(root, manifest):
    try:
        p = Path(root) / _MANIFEST_CACHE_FILE
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps({"rev": REV, "files": manifest}, sort_keys=True), encoding="utf-8")
        os.replace(tmp, p)
    except OSError:
        pass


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


def build_single_pass_mux_cmd(base, film, seconds, native, target_frames, has_audio: bool = True, use_nvenc=None):
    """Single combined ffmpeg filtergraph pass with bounded finite video and optional audio streams."""
    flt, maps = _build_timeline_filters(seconds, native, target_frames, has_audio=has_audio, fps=24, audio_input_idx=0)
    cmd = ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", str(base), "-filter_complex", flt, *maps]
    cmd += video_codec_args(use_nvenc=use_nvenc)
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
                          seconds=None, native_frames=None, target_frames=None, use_nvenc=None):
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
        cmd += video_codec_args(use_nvenc=use_nvenc)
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
