#!/usr/bin/env python3
"""Verification suite for Track B worker optimizations: h3_bf16, colab-worker, and flow_worker parallel chains."""
import ast, hashlib, io, json, math, os, struct, subprocess, sys, tempfile, threading, time, types
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import checkpoints, flow_parallel, flow_worker as fw, h3_bf16, imgapi, media, server


class _FakeDType:
    def __init__(self, name): self.name = name
    def __repr__(self): return self.name


class _FakeU8Array(bytes):
    """Buffer-compatible uint8 array shim so real ffmpeg rawvideo tests run without numpy."""

    def __new__(cls, data, shape, dtype):
        obj = super().__new__(cls, data)
        obj.shape = tuple(shape)
        obj.ndim = len(obj.shape)
        obj.size = bytes.__len__(obj)
        obj.dtype = dtype
        return obj

    def __len__(self):
        return self.shape[0]

    def __getitem__(self, item):
        if isinstance(item, slice):
            start, stop, step = item.indices(self.shape[0])
            stride = 1
            for d in self.shape[1:]:
                stride *= d
            raw = bytes(self)
            out = bytearray()
            cnt = 0
            for idx in range(start, stop, step):
                out.extend(raw[idx * stride:(idx + 1) * stride])
                cnt += 1
            return _FakeU8Array(bytes(out), (cnt, *self.shape[1:]), self.dtype)
        if isinstance(item, tuple) and item[-1] == slice(None, 3):
            return self
        return super().__getitem__(item)

    def min(self):
        return min(bytes(self)) if self.size else 0


class _FakeFloat1D:
    def __init__(self, vals, dtype):
        self._vals, self.shape, self.ndim, self.size, self.dtype = list(vals), (len(vals),), 1, len(vals), dtype
    def __len__(self): return len(self._vals)
    def __getitem__(self, item):
        if isinstance(item, tuple): return self
        return _FakeFloat1D(self._vals[item], self.dtype) if isinstance(item, slice) else self._vals[item]
    def __mul__(self, factor): return _FakeFloat1D([v * factor for v in self._vals], self.dtype)
    def astype(self, _dt, copy=False): return self
    def tobytes(self):
        return struct.pack(f'<{len(self._vals)}h', *(max(-32768, min(32767, int(round(v)))) for v in self._vals))


def _make_fake_numpy():
    u8, f32 = _FakeDType('uint8'), _FakeDType('float32')
    mod = types.ModuleType('numpy')
    mod.uint8, mod.float32, mod.ndarray = u8, f32, _FakeU8Array
    mod.asarray = lambda x, dtype=None: x if isinstance(x, (_FakeU8Array, _FakeFloat1D)) else _FakeFloat1D(x, f32)
    mod.ascontiguousarray = mod.squeeze = lambda x: x
    mod.clip = lambda x, lo, hi: _FakeFloat1D([max(lo, min(hi, v)) for v in x._vals], f32)
    mod.rint = lambda x: _FakeFloat1D([round(v) for v in x._vals], f32)
    mod.stack, mod.transpose = (lambda xs: xs[0]), (lambda x, axes: x)
    return mod


def _ffprobe_info(path):
    raw = subprocess.check_output(
        ['ffprobe', '-v', 'error', '-count_frames', '-show_entries', 'stream=codec_type,codec_name,pix_fmt,nb_read_frames:format=duration', '-of', 'json', str(path)],
        text=True,
    )
    info = json.loads(raw)
    return float(info['format']['duration']), {s['codec_type']: s for s in info['streams']}


def _make_mp4(dest, dur='1.5', color='blue', size='160x96', fps='24', audio=True, pix_fmt='yuv420p', profile=None):
    cmd = ['ffmpeg', '-y', '-nostdin', '-loglevel', 'error', '-f', 'lavfi', '-i', f'color=c={color}:s={size}:d={dur}:r={fps}']
    if audio: cmd += ['-f', 'lavfi', '-i', f'sine=frequency=440:duration={dur}']
    cmd += ['-c:v', 'libx264', '-preset', 'fast' if profile else 'ultrafast', '-pix_fmt', pix_fmt]
    if profile: cmd += ['-profile:v', profile]
    if audio: cmd += ['-c:a', 'aac', '-b:a', '128k', '-shortest']
    subprocess.run([*cmd, str(dest)], check=True)
    return dest


def test_h3_bf16_chunk_ff():
    split_calls = []

    class _FakeSpan:
        def __init__(self, n):
            self.n = n
            self.copied = None

        def copy_(self, val):
            self.copied = val

    class _FakeTensor:
        def __init__(self, rows):
            self.rows = rows

        def split(self, size, dim=-2):
            split_calls.append((size, dim))
            return [_FakeSpan(min(size, self.rows - i)) for i in range(0, self.rows, size)]

    with patch.dict(os.environ, {}, clear=False):
        os.environ.pop('H3_BF16_FF_CHUNK', None)
        assert h3_bf16._ff_chunk_size() == 4096
        wrapped = h3_bf16.ResidentH3Session._chunk_ff(lambda s: s.n * 2)
        t = _FakeTensor(10000)
        assert wrapped(t) is t
        assert split_calls == [(4096, -2)], split_calls

    split_calls.clear()
    with patch.dict(os.environ, {'H3_BF16_FF_CHUNK': '2048'}):
        assert h3_bf16._ff_chunk_size() == 2048
        wrapped = h3_bf16.ResidentH3Session._chunk_ff(lambda s: s.n)
        wrapped(_FakeTensor(5000))
        assert split_calls == [(2048, -2)], split_calls

    with patch.dict(os.environ, {'H3_BF16_FF_CHUNK': '0'}):
        assert h3_bf16._ff_chunk_size() == 4096
    with patch.dict(os.environ, {'H3_BF16_FF_CHUNK': 'invalid'}):
        assert h3_bf16._ff_chunk_size() == 4096
    print('PASS h3_bf16 _chunk_ff defaults to 4096 with H3_BF16_FF_CHUNK override')


def test_h3_bf16_parallel_stage_weights():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        src, dst = root / 'src', root / 'dst'
        src.mkdir()
        manifest = {}
        for i in range(10):
            name = f'shard-{i:02d}.bin'
            blob = f'payload-{i}'.encode() * 16
            (src / name).write_bytes(blob)
            manifest[name] = len(blob)

        # Mount detection tests: /content/drive + /proc/mounts (fuse, nfs, cifs, gcsfuse vs local ext4)
        mounts = root / 'mounts'
        mounts.write_text(
            '/dev/sda1 / ext4 rw 0 0\n'
            'bucket /mnt/gcs fuse.gcsfuse rw 0 0\n'
            '10.0.0.1:/share /mnt/nfs nfs4 rw 0 0\n'
            '//srv/data /mnt/smb cifs rw 0 0\n'
            '/dev/nvme0 /mnt/gcs/local-nvme ext4 rw 0 0\n',
            encoding='utf-8',
        )
        assert h3_bf16._is_network_or_fuse_mount('/content/drive/MyDrive/MiniMax-H3-BF16', mounts_file=mounts) is True
        assert h3_bf16._is_network_or_fuse_mount('/mnt/gcs/weights', mounts_file=mounts) is True
        assert h3_bf16._is_network_or_fuse_mount('/mnt/nfs/weights', mounts_file=mounts) is True
        assert h3_bf16._is_network_or_fuse_mount('/mnt/smb/weights', mounts_file=mounts) is True
        assert h3_bf16._is_network_or_fuse_mount('/mnt/gcs/local-nvme/weights', mounts_file=mounts) is False
        assert h3_bf16._is_network_or_fuse_mount(src, mounts_file=mounts) is False

        seen_workers = []
        real_pool = ThreadPoolExecutor

        def _spy_pool(*, max_workers=None):
            seen_workers.append(max_workers)
            return real_pool(max_workers=max_workers)

        # Local disk auto-throttles to 2 workers
        with patch.object(h3_bf16, 'ThreadPoolExecutor', side_effect=_spy_pool), \
             patch.object(h3_bf16, '_is_network_or_fuse_mount', return_value=False):
            copied = h3_bf16.parallel_stage_weights(src, dst, manifest)
        assert len(copied) == 10 and seen_workers == [2], (copied, seen_workers)

        # Drive/FUSE mount defaults to 8 workers
        dst2 = root / 'dst2'
        seen_workers.clear()
        with patch.object(h3_bf16, 'ThreadPoolExecutor', side_effect=_spy_pool), \
             patch.object(h3_bf16, '_is_network_or_fuse_mount', return_value=True):
            copied2 = h3_bf16.parallel_stage_weights(src, dst2, manifest)
        assert len(copied2) == 10 and seen_workers == [8], (copied2, seen_workers)

        # Explicit positive max_workers overrides auto-detection
        dst3 = root / 'dst3'
        seen_workers.clear()
        with patch.object(h3_bf16, 'ThreadPoolExecutor', side_effect=_spy_pool), \
             patch.object(h3_bf16, '_is_network_or_fuse_mount', return_value=False):
            h3_bf16.parallel_stage_weights(src, dst3, manifest, max_workers=5)
        assert seen_workers == [5], seen_workers
    print('PASS h3_bf16 parallel_stage_weights local=2 vs Drive/FUSE=8 and explicit override')


def test_h3_bf16_detect_neg1_1():
    fake_np = _make_fake_numpy()
    fake_torch = types.ModuleType('torch')
    fake_torch.uint8 = _FakeDType('torch.uint8')
    fake_torch.float32 = _FakeDType('torch.float32')

    class _Scalar:
        def __init__(self, v):
            self._v = v

        def item(self):
            return self._v

    class _StrictFrame0Tensor:
        def __init__(self, shape, frame0_min, dtype=fake_torch.float32, indexed=None):
            self.shape = tuple(shape)
            self.ndim = len(self.shape)
            self.dtype = dtype
            self._frame0_min = frame0_min
            self._indexed = indexed if indexed is not None else []

        def detach(self):
            return self

        def numel(self):
            n = 1
            for d in self.shape:
                n *= d
            return n

        def min(self):
            if self.ndim >= 4:
                raise AssertionError('must not call .min() on full 4D/5D video tensor')
            return _Scalar(self._frame0_min)

        def __getitem__(self, idx):
            self._indexed.append(idx)
            if self.ndim == 4:
                if idx != 0:
                    raise AssertionError(f'must only inspect frame 0, got index {idx!r}')
                return _StrictFrame0Tensor(self.shape[1:], self._frame0_min, self.dtype, self._indexed)
            if self.ndim == 5:
                if idx == (0, 0):
                    return _StrictFrame0Tensor(self.shape[2:], self._frame0_min, self.dtype, self._indexed)
                if idx == (0, slice(None), 0):
                    return _StrictFrame0Tensor((self.shape[1], self.shape[3], self.shape[4]), self._frame0_min, self.dtype, self._indexed)
                raise AssertionError(f'unexpected 5D slice {idx!r}')
            raise AssertionError(f'unexpected slice on ndim={self.ndim}: {idx!r}')

    with patch.dict(sys.modules, {'numpy': fake_np, 'torch': fake_torch}):
        # 4D [0, 1] tensor must NOT fall through to whole-tensor .min()
        t_pos = _StrictFrame0Tensor((124, 16, 16, 3), 0.12)
        assert h3_bf16._detect_neg1_1(t_pos) is False
        assert t_pos._indexed == [0], t_pos._indexed

        # 4D [-1, 1] tensor returns True from frame 0 alone
        t_neg = _StrictFrame0Tensor((345, 3, 16, 16), -0.75)
        assert h3_bf16._detect_neg1_1(t_neg) is True
        assert t_neg._indexed == [0], t_neg._indexed

        # 5D BCTHW and BTHWC tensors sample only frame 0
        t_5d_ct = _StrictFrame0Tensor((1, 3, 124, 16, 16), -0.5)
        assert h3_bf16._detect_neg1_1(t_5d_ct) is True
        assert t_5d_ct._indexed == [(0, slice(None), 0)], t_5d_ct._indexed

        t_5d_tc = _StrictFrame0Tensor((1, 124, 16, 16, 3), 0.25)
        assert h3_bf16._detect_neg1_1(t_5d_tc) is False
        assert t_5d_tc._indexed == [(0, 0)], t_5d_tc._indexed

        # uint8 skips immediately without indexing
        t_u8 = _StrictFrame0Tensor((124, 16, 16, 3), -1.0, dtype=fake_torch.uint8)
        assert h3_bf16._detect_neg1_1(t_u8) is False
        assert t_u8._indexed == []

        # Sequence of frames: must NEVER touch index >= 1
        class _OnlyFirstSeq:
            def __iter__(self):
                yield _StrictFrame0Tensor((16, 16, 3), 0.05)
                raise AssertionError('must not iterate past frame 0')

        assert h3_bf16._detect_neg1_1(_OnlyFirstSeq()) is False
    print('PASS h3_bf16 _detect_neg1_1 inspects only frame 0 across 4D/5D/sequence inputs')


def test_h3_bf16_single_pass_encode_and_cleanup():
    fake_np = _make_fake_numpy()
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        w, h = 64, 48
        # Case A: 5s target (120 frames) from native=124 frames + audio in ONE ffmpeg pass
        n_frames = 124
        frame_bytes = bytes([40, 120, 200] * (w * h)) * n_frames
        frames = _FakeU8Array(frame_bytes, (n_frames, h, w, 3), fake_np.uint8)
        sr = 8000
        audio = _FakeFloat1D([0.2 * math.sin(2 * math.pi * 440 * i / sr) for i in range(int(sr * 5.2))], fake_np.float32)

        cmds = []
        orig_popen = subprocess.Popen

        def _spy_popen(cmd, *a, **kw):
            cmds.append(list(cmd))
            return orig_popen(cmd, *a, **kw)

        out_a = root / 'single_pass_audio.mp4'
        with patch.dict(sys.modules, {'numpy': fake_np}), patch.object(subprocess, 'Popen', side_effect=_spy_popen):
            h3_bf16.encode_frames_chunked(
                frames, out_a, fps=24, audio=audio, audio_sample_rate=sr,
                chunk_size=16, value_range='0_1', seconds=5.0, native_frames=124, target_frames=120,
            )
        assert len(cmds) == 1, cmds
        fc = cmds[0][cmds[0].index('-filter_complex') + 1]
        assert 'setpts=PTS*' in fc and 'fps=24' in fc and 'tpad=stop_mode=clone' in fc and 'trim=end_frame=120' in fc, fc
        assert '[1:a:0]atempo=' in fc and 'atrim=end=5.000000' in fc, fc
        dur_a, st_a = _ffprobe_info(out_a)
        assert abs(dur_a - 5.0) < 0.15 and 'video' in st_a and 'audio' in st_a, (dur_a, st_a)
        assert int(st_a['video']['nb_read_frames']) == 120, st_a

        # Case B: native < target (stretch ratio=1.2) without audio
        cmds.clear()
        n_short = 40
        frames_b = _FakeU8Array(bytes([200, 80, 40] * (w * h)) * n_short, (n_short, h, w, 3), fake_np.uint8)
        out_b = root / 'single_pass_noaudio.mp4'
        with patch.dict(sys.modules, {'numpy': fake_np}), patch.object(subprocess, 'Popen', side_effect=_spy_popen):
            h3_bf16.encode_frames_chunked(
                frames_b, out_b, fps=24, audio=None, audio_sample_rate=None,
                chunk_size=16, value_range='0_1', seconds=2.0, native_frames=40, target_frames=48,
            )
        dur_b, st_b = _ffprobe_info(out_b)
        assert abs(dur_b - 2.0) < 0.15 and 'video' in st_b and 'audio' not in st_b, (dur_b, st_b)
        assert int(st_b['video']['nb_read_frames']) == 48, st_b

        # Case C: render() skips Pass-2 mux when worker returns single_pass=True; falls back when omitted
        mux_calls = []
        seen_cfgs = []

        class _FakeWorker:
            def __init__(self, single_pass):
                self.single_pass = single_pass

            def request(self, payload, on_tick=None, tick_seconds=25.0):
                cfg = payload['cfg']
                seen_cfgs.append(cfg)
                Path(cfg['output']).write_bytes(out_a.read_bytes())
                res = {'ok': True, 'has_audio': True}
                if self.single_pass:
                    res['single_pass'] = True
                return res

            def close(self):
                pass

        job = {'precision': 'bf16', 'shots': [{'seconds': 5.0, 'prompt': 'dawn ocean'}]}
        piece1 = root / 'p1.mp4'
        with patch.object(h3_bf16, '_get_worker', return_value=_FakeWorker(True)), \
             patch.object(h3_bf16, 'build_single_pass_mux_cmd', side_effect=lambda *a, **kw: mux_calls.append(a)):
            h3_bf16.render(('/bin/python', '/w'), job, 0, piece1, None, lambda *a: None, (64, 48), 123)
        assert piece1.is_file() and mux_calls == [], f'Expected 0 Pass-2 mux calls, got {mux_calls}'
        assert seen_cfgs[-1]['seconds'] == 5.0 and seen_cfgs[-1]['target_frames'] == 120

        piece2 = root / 'p2.mp4'
        orig_mux = h3_bf16.build_single_pass_mux_cmd
        with patch.object(h3_bf16, '_get_worker', return_value=_FakeWorker(False)), \
             patch.object(h3_bf16, 'build_single_pass_mux_cmd', side_effect=lambda *a, **kw: (mux_calls.append(1), orig_mux(*a, **kw))[1]):
            h3_bf16.render(('/bin/python', '/w'), job, 0, piece2, None, lambda *a: None, (64, 48), 123)
        assert piece2.is_file() and len(mux_calls) == 1, mux_calls

    # Case D: dead _maybe_enable_fastsafetensors removed; _configure_offload budget_gb honest handling
    assert not hasattr(h3_bf16, '_maybe_enable_fastsafetensors')
    sess = h3_bf16.ResidentH3Session('/w')
    assert not hasattr(sess, '_fast_st')

    captured = []
    def _offload_no_budget(mod, onload_device='cuda', offload_device='cpu', offload_type='block_level', num_blocks_per_group=1):
        captured.append(('no_budget', num_blocks_per_group))

    def _offload_with_budget(mod, onload_device='cuda', offload_device='cpu', offload_type='block_level',
                             num_blocks_per_group=1, pinned_memory_budget_gb=None):
        captured.append(('with_budget', pinned_memory_budget_gb))

    fake_hooks = types.ModuleType('diffusers.hooks')
    fake_diff = types.ModuleType('diffusers')
    fake_diff.hooks = fake_hooks
    fake_hooks.apply_group_offloading = _offload_no_budget
    pipe1 = types.SimpleNamespace(transformer=types.SimpleNamespace(), components_manager=types.SimpleNamespace(_h3_auto_offload_enabled=False))
    buf1 = io.StringIO()
    with patch.dict(sys.modules, {'diffusers': fake_diff, 'diffusers.hooks': fake_hooks}), \
         patch.object(sys, 'stderr', buf1):
        assert h3_bf16._configure_offload(pipe1, {'group_offload': True, 'pinned_budget_gb': 16.0}, None) is True
    assert 'pinned ring budget <=' not in buf1.getvalue(), buf1.getvalue()
    assert captured[-1] == ('no_budget', 1), captured

    fake_hooks.apply_group_offloading = _offload_with_budget
    pipe2 = types.SimpleNamespace(transformer=types.SimpleNamespace(), components_manager=types.SimpleNamespace(_h3_auto_offload_enabled=False))
    buf2 = io.StringIO()
    with patch.dict(sys.modules, {'diffusers': fake_diff, 'diffusers.hooks': fake_hooks}), \
         patch.object(sys, 'stderr', buf2):
        assert h3_bf16._configure_offload(pipe2, {'group_offload': True, 'pinned_budget_gb': 16.0}, None) is True
    assert captured[-1][0] == 'with_budget' and captured[-1][1] is not None and captured[-1][1] <= 16.0, captured
    assert 'pinned_memory_budget_gb=' in buf2.getvalue(), buf2.getvalue()

    # Case E: real h3_bf16.render_shots_batched pre_encode + before_shot/after_shot hooks
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        reqs = []
        afters = []

        class _BatchWorker:
            def request(self, payload, on_tick=None, tick_seconds=25.0):
                reqs.append(payload)
                if payload['cmd'] == 'pre_encode':
                    return {'ok': True}
                cfg = payload['cfg']
                _make_mp4(Path(cfg['output']), dur='1.0')
                return {'ok': True, 'has_audio': True, 'single_pass': True}

            def close(self):
                pass

        bjob = {'precision': 'bf16', 'shots': [{'seconds': 1.0, 'prompt': 'p0'}, {'seconds': 1.0, 'prompt': 'p1'}, {'seconds': 1.0, 'prompt': 'p2'}]}
        specs = [
            {'ix': 0, 'piece': root / '00.mp4', 'previous': None, 'seed': 1},
            {'ix': 1, 'piece': root / '01.mp4', 'previous': None, 'seed': 2},
            {'ix': 2, 'piece': root / '02.mp4', 'previous': root / '00.mp4', 'seed': 3},
        ]
        with patch.object(h3_bf16, '_get_worker', return_value=_BatchWorker()):
            out_res = h3_bf16.render_shots_batched(
                ('/py', '/w'), bjob, specs, lambda *a: None, (160, 96),
                before_shot=lambda sp: sp['ix'] == 1,
                after_shot=lambda sp, res: afters.append(sp['ix']),
            )
        assert reqs[0]['cmd'] == 'pre_encode' and reqs[0]['prompts'] == ['p0', 'p1'], reqs
        assert afters == [0, 2] and out_res[1].get('skipped') is True, (afters, out_res)
    print('PASS h3_bf16 true single-pass rawvideo+filtergraph+audio encode, batched pre_encode, legacy fallback, and hook cleanup')


def test_colab_worker_perf_and_batched_bf16():
    cw_src = (ROOT / 'colab-worker.py').read_text(encoding='utf-8')
    cold_src = (ROOT / 'autowake' / 'cold-worker.py').read_text(encoding='utf-8')
    cold_bf16_src = (ROOT / 'autowake' / 'cold-bf16.py').read_text(encoding='utf-8')

    # 1. HF_XET_HIGH_PERFORMANCE=1 set early before huggingface_hub import across all worker files and notebooks
    for label, txt in [
        ('colab-worker.py', cw_src),
        ('cold-worker.py', cold_src),
        ('cold-bf16.py', cold_bf16_src),
        ('colab-worker.ipynb', ''.join(next(c for c in json.loads((ROOT / 'colab-worker.ipynb').read_text())['cells'] if c['cell_type'] == 'code')['source'])),
        ('colab-worker-bf16.ipynb', ''.join(next(c for c in json.loads((ROOT / 'colab-worker-bf16.ipynb').read_text())['cells'] if c['cell_type'] == 'code')['source'])),
    ]:
        pos_xet = txt.index('HF_XET_HIGH_PERFORMANCE')
        pos_hf = txt.index('from huggingface_hub import hf_hub_download')
        assert pos_xet < pos_hf, f'{label} must set HF_XET_HIGH_PERFORMANCE before huggingface_hub import'

    # 2. Quantized safetensors concurrent download in colab-worker.py (4-way barrier proves real parallelism)
    tree = ast.parse(cw_src)
    dl_if = next(
        n for n in ast.walk(tree)
        if isinstance(n, ast.If) and isinstance(n.test, ast.Compare)
        and isinstance(n.test.left, ast.Constant) and n.test.left.value == '_preparation'
    )
    with tempfile.TemporaryDirectory() as td:
        models_dir = Path(td)
        barrier = threading.Barrier(4)
        dl_calls = []

        def _fake_hf_dl(**kw):
            barrier.wait(timeout=5)
            p = Path(kw['local_dir']) / kw['filename']
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b'x' * 7)
            dl_calls.append(kw['filename'])

        qfiles = {f'sub/m{i}.safetensors': 7 for i in range(4)}
        env_dl = {'models': models_dir, '_quant_files': qfiles, 'files': qfiles, 'hf_hub_download': _fake_hf_dl}
        exec(compile(ast.Module(body=[dl_if], type_ignores=[]), '<quant_dl>', 'exec'), env_dl)
        assert sorted(dl_calls) == sorted(qfiles) and env_dl['files'] == {}, (dl_calls, env_dl['files'])

    # 3. render_job loudnorm -c:v copy (single-shot + exact-duration multi-shot) vs trim fallback, + BF16 batched wiring
    rj_fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'render_job')

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        act, vids = root / 'act', root / 'vids'
        act.mkdir(); vids.mkdir()

        def _real_ff(*args):
            return subprocess.run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-y', *map(str, args)], check=True, capture_output=True)

        ff_cmds = []

        def _spy_ff(*args):
            ff_cmds.append([str(a) for a in args])
            return _real_ff(*args)

        def _make_rj_env(extra=None):
            base_env = {
                'ACTIVE_DIR': act, 'videos': vids, 'hashlib': hashlib, 'Path': Path,
                'rpc': lambda r, d: {}, 'dimensions': lambda j: (160, 96),
                'restore_pieces': lambda j, pcs, upd: {i for i, p in enumerate(pcs) if not p.is_file()},
                'render_piece': lambda j, ix, p, dst, prev, upd: _make_mp4(dst, dur=str(j['shots'][ix]['seconds'])),
                'drive_result': lambda p: 'https://drive.google.com/file/d/abcdefghijkl/view',
                'h3_music_policy': lambda *a: (False, 'orig'),
                'ff': _spy_ff,
                'durable': lambda p, d: p.write_text(json.dumps(d)),
                'checkpoint_piece': lambda j, ix, p, upload=False: bool(upload),
            }
            if extra:
                base_env.update(extra)
            exec(compile(ast.Module(body=[rj_fn], type_ignores=[]), '<render_job>', 'exec'), base_env)
            return base_env

        # 3a. Single shot -> -c:v copy + loudnorm (zero libx264 re-encode)
        ff_cmds.clear()
        env1 = _make_rj_env()
        env1['render_job']({'id': 'one-shot', 'lease_token': 'L1', 'prompt': 'cat', 'seconds': 1.5, 'shots': [{'seconds': 1.5, 'prompt': 'cat'}]})
        assert len(ff_cmds) == 1 and '-c:v' in ff_cmds[0] and ff_cmds[0][ff_cmds[0].index('-c:v') + 1] == 'copy', ff_cmds
        assert 'libx264' not in ff_cmds[0] and any('loudnorm=' in x for x in ff_cmds[0]), ff_cmds
        out1 = vids / ('studio-' + hashlib.sha256(b'one-shot').hexdigest()[:24] + '.mp4')
        d1, st1 = _ffprobe_info(out1)
        assert abs(d1 - 1.5) < 0.2 and 'video' in st1 and 'audio' in st1, (d1, st1)

        # 3b. Multi-shot exact-duration identical H.264 -> concat demuxer + -c:v copy + loudnorm
        ff_cmds.clear()
        env2 = _make_rj_env()
        env2['render_job']({
            'id': 'two-exact', 'lease_token': 'L2', 'prompt': 'city', 'seconds': 3.0,
            'shots': [{'seconds': 1.5, 'prompt': 'a'}, {'seconds': 1.5, 'prompt': 'b', 'cut': True}],
        })
        assert len(ff_cmds) == 1 and ff_cmds[0][ff_cmds[0].index('-c:v') + 1] == 'copy' and 'concat' in ff_cmds[0], ff_cmds
        out2 = vids / ('studio-' + hashlib.sha256(b'two-exact').hexdigest()[:24] + '.mp4')
        d2, st2 = _ffprobe_info(out2)
        assert abs(d2 - 3.0) < 0.25 and 'video' in st2 and 'audio' in st2, (d2, st2)

        # 3c. Multi-shot over-length clips requiring per-clip trim -> safely falls back to libx264
        ff_cmds.clear()
        env3 = _make_rj_env({
            'render_piece': lambda j, ix, p, dst, prev, upd: _make_mp4(dst, dur='2.2'),
        })
        env3['render_job']({
            'id': 'two-trim', 'lease_token': 'L3', 'prompt': 'city', 'seconds': 3.0,
            'shots': [{'seconds': 1.5, 'prompt': 'a'}, {'seconds': 1.5, 'prompt': 'b', 'cut': True}],
        })
        assert len(ff_cmds) == 1 and ff_cmds[0][ff_cmds[0].index('-c:v') + 1] == 'libx264', ff_cmds

        # 3d. BF16 multi-shot independent prompts -> wires to h3_bf16.render_shots_batched with [indep..., dep...] order
        batched_calls = []
        uploaded_ckpts = []
        fallback_calls = []

        class _FakeBF16:
            @staticmethod
            def render_shots_batched(runtime, job, shot_specs, update, size, before_shot=None, after_shot=None):
                batched_calls.append([s['ix'] for s in shot_specs])
                for sp in shot_specs:
                    if before_shot and before_shot(sp):
                        continue
                    if sp['previous'] is not None:
                        assert Path(sp['previous']).is_file(), f'dep shot {sp["ix"]} missing previous {sp["previous"]}'
                    _make_mp4(sp['piece'], dur=str(job['shots'][sp['ix']]['seconds']))
                    if after_shot:
                        after_shot(sp, {'ok': True})
                return [{'ok': True, 'ix': s['ix']} for s in shot_specs]

        env4 = _make_rj_env({
            'PRECISION': 'bf16',
            'h3_bf16': _FakeBF16,
            'bf16_runtime': ('/py', '/w'),
            'checkpoint_piece': lambda j, ix, p, upload=False: (uploaded_ckpts.append(ix), True)[1] if upload else False,
            'render_piece': lambda *a: fallback_calls.append(a[1]),
        })
        env4['render_job']({
            'id': 'bf16-multi', 'lease_token': 'L4', 'precision': 'bf16', 'checkpoint_spec': 'sp1',
            'prompt': 'story', 'seconds': 4.5, 'route': 'story',
            'shots': [
                {'seconds': 1.5, 'prompt': 'p0'},
                {'seconds': 1.5, 'prompt': 'p1'},
                {'seconds': 1.5, 'prompt': 'p2', 'cut': True},
            ],
        })
        assert batched_calls == [[0, 2, 1]], f'Independent shots [0, 2] must precede continuation [1], got {batched_calls}'
        assert uploaded_ckpts == [0, 2, 1] and fallback_calls == [], (uploaded_ckpts, fallback_calls)

        # 3e. BF16 pure continuous & single-shot & parallel_cuts -> fall back to per-shot render_piece
        batched_calls.clear(); fallback_calls.clear()
        env5 = _make_rj_env({
            'PRECISION': 'bf16', 'h3_bf16': _FakeBF16, 'bf16_runtime': ('/py', '/w'),
            'render_piece': lambda j, ix, p, dst, prev, upd: (fallback_calls.append(ix), _make_mp4(dst, dur=str(j['shots'][ix]['seconds']))),
        })
        env5['render_job']({
            'id': 'bf16-cont', 'lease_token': 'L5', 'precision': 'bf16', 'checkpoint_spec': 'sp2',
            'prompt': 'cont', 'seconds': 3.0, 'route': 'continuous',
            'shots': [{'seconds': 1.5, 'prompt': 'p0'}, {'seconds': 1.5, 'prompt': 'p1', 'cut': True}],
        })
        assert batched_calls == [] and fallback_calls == [0, 1], (batched_calls, fallback_calls)

        # 3f. Cancellation raised by update() aborts batched BF16 immediately
        class _Cancelled(RuntimeError):
            pass

        class _FakeBF16Cancel:
            @staticmethod
            def render_shots_batched(runtime, job, shot_specs, update, size, before_shot=None, after_shot=None):
                update('running', 4, 'pre_encode')
                raise AssertionError('should not reach after cancel')

        rpc_n = [0]

        def _cancel_rpc(route, body):
            rpc_n[0] += 1
            if rpc_n[0] >= 2:
                raise _Cancelled('job cancelled')
            return {}

        env6 = _make_rj_env({
            'PRECISION': 'bf16', 'h3_bf16': _FakeBF16Cancel, 'bf16_runtime': ('/py', '/w'), 'rpc': _cancel_rpc,
        })
        try:
            env6['render_job']({
                'id': 'bf16-cancel', 'lease_token': 'L6', 'precision': 'bf16', 'checkpoint_spec': 'sp3',
                'prompt': 'c', 'seconds': 3.0, 'route': 'story',
                'shots': [{'seconds': 1.5, 'prompt': 'p0'}, {'seconds': 1.5, 'prompt': 'p1', 'cut': True}],
            })
            raise AssertionError('expected cancellation exception')
        except _Cancelled:
            pass
    print('PASS colab-worker HF_XET_HIGH_PERFORMANCE, 4-way download, -c:v copy loudnorm, and BF16 render_shots_batched')


def test_flow_worker_parallel_chains():
    # 1. Dependency chain partitioning
    j_story = {'route': 'story'}
    j_cont = {'route': 'continuous'}
    assert flow_parallel.partition_shot_chains(j_story, [{'prompt': 'a'}, {'prompt': 'b'}, {'prompt': 'c'}], fw.continues) == [[0, 1, 2]]
    assert flow_parallel.partition_shot_chains(
        j_story, [{'prompt': 'a'}, {'prompt': 'b', 'cut': True}, {'prompt': 'c'}, {'prompt': 'd', 'cut': True}], fw.continues
    ) == [[0], [1, 2], [3]]
    assert flow_parallel.partition_shot_chains(
        j_story, [{'prompt': 'a', 'frame': 'r1'}, {'prompt': 'b', 'frame': 'r2'}, {'prompt': 'c', 'frame': 'r3'}], fw.continues
    ) == [[0], [1], [2]]
    assert flow_parallel.partition_shot_chains(
        j_cont, [{'prompt': 'a'}, {'prompt': 'b', 'cut': True}, {'prompt': 'c'}], fw.continues
    ) == [[0, 1, 2]]
    assert flow_parallel.partition_shot_chains(
        j_cont, [{'prompt': 'a'}, {'prompt': 'b', 'frame': 'r2'}, {'prompt': 'c'}], fw.continues
    ) == [[0], [1, 2]]

    # 2. Concurrency resolution: default cap=3, env override, single browser slot degrades to 1
    chains4 = [[0], [1], [2], [3]]
    assert flow_parallel.resolve_shot_concurrency(chains4, is_api=True, video_api_max=8, env={}) == 3
    assert flow_parallel.resolve_shot_concurrency(chains4, is_api=True, video_api_max=8, env={'H3_FLOW_SHOT_CONCURRENCY': '1'}) == 1
    assert flow_parallel.resolve_shot_concurrency(chains4, is_api=True, video_api_max=8, env={'H3_FLOW_SHOT_CONCURRENCY': '5'}) == 4
    assert flow_parallel.resolve_shot_concurrency(chains4, is_api=True, video_api_max=2, env={'H3_FLOW_SHOT_CONCURRENCY': '5'}) == 2
    assert flow_parallel.resolve_shot_concurrency(chains4, is_api=False, extra_slots=0, env={}) == 1
    assert flow_parallel.resolve_shot_concurrency(chains4, is_api=False, extra_slots=2, env={}) == 3
    assert flow_parallel.resolve_shot_concurrency([[0, 1, 2]], is_api=True, video_api_max=8, env={}) == 1

    # 3. Real SQLite + real ffmpeg end-to-end tests of flow_worker.process_video
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        old_data, old_keys, old_slots = server.DATA, server.KEYS, fw._live_slots
        server.DATA = server.KEYS = root
        server.setup()
        try:
            def _mk_job(jid, shots, engine='api', route='story'):
                with server.db() as c:
                    c.execute(
                        "INSERT INTO jobs(id,request,prompt,brief,shots,seconds,state,progress,message,created,updated,route,quality,precision,renderer,engine,lease,deadline) "
                        "VALUES(?,?,?,?,?,?, 'running',0,'',1,1,?,'standard','quantized','flow',?,'lease-1',?)",
                        (jid, 'req-' + jid, 'p', 'p', json.dumps(shots), sum(s['seconds'] for s in shots), route, engine, server.now() + 900),
                    )
                    return c.execute('SELECT * FROM jobs WHERE id=?', (jid,)).fetchone()

            # 3a. API mode: 3 independent chains [[0], [1, 2], [3]] run genuinely concurrently, preserving [1->2] and [0,1,2,3] stitch order
            shots_api = [
                {'seconds': 2, 'prompt': 's0'},
                {'seconds': 2, 'prompt': 's1', 'cut': True},
                {'seconds': 2, 'prompt': 's2'},
                {'seconds': 2, 'prompt': 's3', 'cut': True},
            ]
            job_api = _mk_job('par-api', shots_api, engine='api')
            barrier3 = threading.Barrier(3)
            ev_lock = threading.Lock()
            events = []
            seen_pcts = []
            orig_beat = fw.beat
            stitch_order = []
            orig_stitch = media.stitch

            def _spy_beat(job=None, pct=None, msg=None):
                if pct is not None:
                    with ev_lock:
                        seen_pcts.append(pct)
                return orig_beat(job, pct, msg)

            def _spy_stitch(clips, dest, cont):
                stitch_order.extend([p.name for p in clips])
                return orig_stitch(clips, dest, cont)

            colors = ['red', 'green', 'blue', 'yellow']

            def _mock_render_clip(job, ix, spec, shot, out, aspect, frame=None, profile=None, home=None, force_api=False, overflow_reason=''):
                with ev_lock:
                    events.append(('start', ix, frame is not None, profile))
                if ix in (0, 1, 3):
                    barrier3.wait(timeout=5)
                if ix == 2:
                    assert frame is not None and Path(frame).is_file(), 'continuation shot 2 must receive shot 1 last frame'
                    with ev_lock:
                        assert ('end', 1) in [(e[0], e[1]) for e in events], 'shot 2 started before shot 1 finished'
                _make_mp4(out, dur='2.0', color=colors[ix])
                with ev_lock:
                    events.append(('end', ix))

            with patch.object(fw, 'render_clip', side_effect=_mock_render_clip), \
                 patch.object(fw, 'beat', side_effect=_spy_beat), \
                 patch.object(media, 'stitch', side_effect=_spy_stitch), \
                 patch.dict(os.environ, {'H3_FLOW_SHOT_CONCURRENCY': '3'}):
                fw.process(job_api)

            assert fw._video_api_inflight == 0, fw._video_api_inflight
            assert seen_pcts == sorted(seen_pcts), f'progress must be monotonic: {seen_pcts}'
            assert [int(name.split('-', 1)[0]) for name in stitch_order] == [0, 1, 2, 3], stitch_order
            dur_api, st_api = _ffprobe_info(media.path(root, 'par-api'))
            assert abs(dur_api - 8.0) < 0.6 and 'video' in st_api and 'audio' in st_api, (dur_api, st_api)

            # 3b. Single browser slot (Flow mode, no extra slots) safely degrades to concurrency 1
            job_single = _mk_job('par-single', shots_api[:3], engine='flow')
            active, max_active = [0], [0]

            def _serial_render_clip(job, ix, spec, shot, out, aspect, frame=None, profile=None, home=None, force_api=False, overflow_reason=''):
                with ev_lock:
                    active[0] += 1
                    max_active[0] = max(max_active[0], active[0])
                try:
                    time.sleep(0.03)
                    _make_mp4(out, dur='1.5', color=colors[ix])
                finally:
                    with ev_lock:
                        active[0] -= 1

            fw._live_slots = []
            with patch.object(fw, 'render_clip', side_effect=_serial_render_clip):
                fw.process(job_single)
            assert max_active[0] == 1, f'Single browser slot must run strictly serially, got max_active={max_active[0]}'

            # 3c. Multi-account Flow pool: 2 distinct idle slots run 2 chains concurrently without sharing a profile
            s1, s2 = fw.FlowSlot('acct1', str(root / 'h1')), fw.FlowSlot('acct2', str(root / 'h2'))
            s1.signed_in = s2.signed_in = True
            s1.busy = True  # primary slot already owned by caller
            fw._live_slots = [s1, s2]
            job_multi_slot = _mk_job('par-2slots', [{'seconds': 2, 'prompt': 'a'}, {'seconds': 2, 'prompt': 'b', 'cut': True}], engine='flow')
            barrier2 = threading.Barrier(2)
            used_slots = {}

            def _slot_render_clip(job, ix, spec, shot, out, aspect, frame=None, profile=None, home=None, force_api=False, overflow_reason=''):
                used_slots[ix] = (profile, home)
                barrier2.wait(timeout=5)
                _make_mp4(out, dur='1.5', color=colors[ix])

            with patch.object(fw, 'render_clip', side_effect=_slot_render_clip):
                fw.process(job_multi_slot, profile='acct1', home=str(root / 'h1'))
            assert len(set(used_slots.values())) == 2 and s2.busy is False and s1.busy is True, (used_slots, s1.busy, s2.busy)
            fw._live_slots = []

            # 3d. Partial failure cancels subsequent shots & ClipDeliveryError wins over pre-charge ClipError
            shots_fail = [
                {'seconds': 2, 'prompt': 's0'},
                {'seconds': 2, 'prompt': 's1'},
                {'seconds': 2, 'prompt': 's2', 'cut': True},
                {'seconds': 2, 'prompt': 's3'},
            ]
            job_fail = _mk_job('par-fail', shots_fail, engine='api')
            barrier_f = threading.Barrier(2)
            started_f = []

            def _fail_render_clip(job, ix, spec, shot, out, aspect, frame=None, profile=None, home=None, force_api=False, overflow_reason=''):
                with ev_lock:
                    started_f.append(ix)
                if ix in (0, 2):
                    barrier_f.wait(timeout=5)
                if ix == 0:
                    raise fw.ClipError('pre-charge fail', pre_charge=True)
                if ix == 2:
                    raise fw.ClipDeliveryError('already billed clip')
                raise AssertionError(f'shot {ix} should have been cancelled after peer failure')

            with patch.object(fw, 'render_clip', side_effect=_fail_render_clip):
                try:
                    fw.process(job_fail)
                    raise AssertionError('expected ClipDeliveryError')
                except fw.ClipDeliveryError as exc:
                    assert '第 3/4 镜' in str(exc), str(exc)
            assert sorted(started_f) == [0, 2] and fw._video_api_inflight == 0, (started_f, fw._video_api_inflight)
        finally:
            fw._live_slots = old_slots
            server.DATA, server.KEYS = old_data, old_keys
    print('PASS flow_worker dependency chain partitioning, multi-chain API/multi-slot concurrency, single-slot serial fallback & billing-safe failure handling')


def test_track_b_audit_fixes():
    fake_np = _make_fake_numpy()
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)

        # P1 #3: _PersistentWorker.request kills subprocess on on_tick exception so next request never reads stale IPC
        stub = root / 'slow_worker.py'
        stub.write_text(
            'import json, sys, time\n'
            'for raw in sys.stdin:\n'
            '    req = json.loads(raw)\n'
            '    if req.get("cmd") == "shutdown": break\n'
            '    if req.get("delay"): time.sleep(req["delay"])\n'
            '    print(json.dumps({"event": "done", "id": req.get("id")}), flush=True)\n',
            encoding='utf-8',
        )
        worker = h3_bf16._PersistentWorker(sys.executable, '/w', log_path=root / 'w.log')
        orig_popen = subprocess.Popen
        def _spawn_stub(cmd, *a, **kw):
            return orig_popen([sys.executable, '-u', str(stub)], *a, **kw)
        with patch.object(subprocess, 'Popen', side_effect=_spawn_stub):
            try:
                worker.request({'cmd': 'render', 'id': 'stale-1', 'delay': 0.35}, on_tick=lambda: (_ for _ in ()).throw(RuntimeError('cancelled')), tick_seconds=0.05)
                raise AssertionError('expected cancellation error')
            except RuntimeError as exc:
                assert 'cancelled' in str(exc) and worker.proc is None, (exc, worker.proc)
            reply = worker.request({'cmd': 'render', 'id': 'fresh-2', 'delay': 0.0}, tick_seconds=0.5)
            assert reply == {'event': 'done', 'id': 'fresh-2'}, reply
            worker.close(force=True)

        # P2 #18: encode_frames_chunked uses temp stderr file (no >64KB pipe deadlock) and surfaces tail on error
        noisy = root / 'noisy_ffmpeg.py'
        noisy.write_text(
            'import sys\n'
            'sys.stderr.write("X" * 131072 + "TAIL_MARKER_18\\n"); sys.stderr.flush()\n'
            'sys.stdin.buffer.read()\n'
            'sys.exit(int(sys.argv[1]))\n',
            encoding='utf-8',
        )
        frames = _FakeU8Array(bytes([10, 20, 30] * (16 * 16)) * 4, (4, 16, 16, 3), fake_np.uint8)
        stderr_objs = []
        def _run_noisy(rc):
            def _sp(cmd, *a, **kw):
                stderr_objs.append(kw.get('stderr'))
                return orig_popen([sys.executable, str(noisy), str(rc)], stdin=kw.get('stdin'), stderr=kw.get('stderr'))
            return _sp
        with patch.dict(sys.modules, {'numpy': fake_np}), patch.object(subprocess, 'Popen', side_effect=_run_noisy(0)):
            h3_bf16.encode_frames_chunked(frames, root / 'ok18.mp4', fps=24, chunk_size=2, value_range='0_1')
        assert stderr_objs[-1] is not subprocess.PIPE and hasattr(stderr_objs[-1], 'fileno')
        with patch.dict(sys.modules, {'numpy': fake_np}), patch.object(subprocess, 'Popen', side_effect=_run_noisy(1)):
            try:
                h3_bf16.encode_frames_chunked(frames, root / 'bad18.mp4', fps=24, chunk_size=2, value_range='0_1')
                raise AssertionError('expected ffmpeg failure')
            except RuntimeError as exc:
                assert 'TAIL_MARKER_18' in str(exc), str(exc)

        # P1 #10: render_shots_batched respects before_shot authoritatively even if leftover local piece exists
        p10_0, p10_1 = root / 'b00.mp4', root / 'b01.mp4'
        p10_0.write_bytes(b'leftover-bytes')
        rendered_10, after_10 = [], []
        class _W10:
            def __init__(self, log, dur='1.0'): self.log, self.dur = log, dur
            def request(self, payload, on_tick=None, tick_seconds=25.0):
                if payload['cmd'] == 'pre_encode': return {'ok': True}
                self.log.append(payload['cfg']['prompt'])
                _make_mp4(Path(payload['cfg']['output']), dur=self.dur)
                return {'ok': True, 'has_audio': True, 'single_pass': True}
            def close(self): pass
        j10 = {'precision': 'bf16', 'shots': [{'seconds': 1.0, 'prompt': 'p0'}, {'seconds': 1.0, 'prompt': 'p1'}]}
        with patch.object(h3_bf16, '_get_worker', return_value=_W10(rendered_10)):
            h3_bf16.render_shots_batched(
                ('/py', '/w'), j10,
                [{'ix': 0, 'piece': p10_0, 'previous': None, 'seed': 1}, {'ix': 1, 'piece': p10_1, 'previous': None, 'seed': 2}],
                lambda *a: None, (160, 96), before_shot=lambda _sp: False, after_shot=lambda sp, _r: after_10.append(sp['ix']),
            )
        assert rendered_10 == ['p0', 'p1'] and after_10 == [0, 1], (rendered_10, after_10)

        # P1 #4 & P1 #10 (colab-worker side): single-shot yuv444p re-encode, no-audio anullsrc, profile mismatch, drift >0.12s, leftover piece
        tree = ast.parse((ROOT / 'colab-worker.py').read_text(encoding='utf-8'))
        rj_fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'render_job')
        act, vids = root / 'act4', root / 'vids4'
        act.mkdir(); vids.mkdir(); ff_cmds = []
        def _spy_ff(*args):
            ff_cmds.append([str(a) for a in args])
            return subprocess.run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-y', *map(str, args)], check=True, capture_output=True)
        def _run_rj(jid, shots, mk_fn, extra_env=None, job_extra=None):
            ff_cmds.clear()
            env = {
                'ACTIVE_DIR': act, 'videos': vids, 'hashlib': hashlib, 'Path': Path, 'rpc': lambda *a: {},
                'dimensions': lambda j: (160, 96), 'restore_pieces': lambda j, pcs, u: set(range(len(pcs))),
                'render_piece': lambda j, ix, p, dst, prev, u: mk_fn(ix, dst), 'drive_result': lambda p: 'https://drive.google.com/file/d/abcdefghijkl/view',
                'h3_music_policy': lambda *a: (False, 'orig'), 'ff': _spy_ff, 'durable': lambda p, d: p.write_text(json.dumps(d)),
                'checkpoint_piece': lambda j, ix, p, upload=False: bool(upload), **(extra_env or {}),
            }
            exec(compile(ast.Module(body=[rj_fn], type_ignores=[]), '<rj4>', 'exec'), env)
            env['render_job']({'id': jid, 'lease_token': 'L', 'prompt': 't', 'seconds': sum(s['seconds'] for s in shots), 'shots': shots, **(job_extra or {})})
            return vids / ('studio-' + hashlib.sha256(jid.encode()).hexdigest()[:24] + '.mp4')
        out_444 = _run_rj('one-444', [{'seconds': 1.5, 'prompt': 'a'}], lambda ix, d: _make_mp4(d, dur='1.5', pix_fmt='yuv444p', audio=False))
        assert ff_cmds[0][ff_cmds[0].index('-c:v') + 1] == 'libx264' and 'anullsrc=' in ff_cmds[0][ff_cmds[0].index('-filter_complex') + 1], ff_cmds
        assert _ffprobe_info(out_444)[1]['video']['pix_fmt'] == 'yuv420p' and 'audio' in _ffprobe_info(out_444)[1]
        out_noa = _run_rj('one-noa', [{'seconds': 1.5, 'prompt': 'a'}], lambda ix, d: _make_mp4(d, dur='1.5', audio=False))
        assert ff_cmds[0][ff_cmds[0].index('-c:v') + 1] == 'copy' and 'audio' in _ffprobe_info(out_noa)[1]
        out_mix = _run_rj('two-noa', [{'seconds': 1.5, 'prompt': 'a'}, {'seconds': 1.5, 'prompt': 'b', 'cut': True}], lambda ix, d: _make_mp4(d, dur='1.5', audio=(ix == 1)))
        assert ff_cmds[0][ff_cmds[0].index('-c:v') + 1] == 'copy' and 'audio' in _ffprobe_info(out_mix)[1], ff_cmds
        _run_rj('two-prof', [{'seconds': 1.5, 'prompt': 'a'}, {'seconds': 1.5, 'prompt': 'b', 'cut': True}], lambda ix, d: _make_mp4(d, dur='1.5', profile='baseline' if ix == 0 else 'high'))
        assert ff_cmds[0][ff_cmds[0].index('-c:v') + 1] == 'libx264', ff_cmds
        _run_rj('three-drift', [{'seconds': 1.5, 'prompt': 'a'}, {'seconds': 1.5, 'prompt': 'b', 'cut': True}, {'seconds': 1.5, 'prompt': 'c', 'cut': True}], lambda ix, d: _make_mp4(d, dur='1.56', audio=False))
        assert ff_cmds[0][ff_cmds[0].index('-c:v') + 1] == 'libx264', ff_cmds
        pdir10 = act / hashlib.sha256(b'bf16-leftover').hexdigest()[:24]
        pdir10.mkdir(parents=True, exist_ok=True); _make_mp4(pdir10 / '00.mp4', dur='1.5')
        (pdir10 / '00.checkpoint.json').write_text(json.dumps({'spec': 'sp10'}))
        fb10, up10, rendered_cw10 = [], [], []
        with patch.object(h3_bf16, '_get_worker', return_value=_W10(rendered_cw10, dur='1.5')):
            _run_rj(
                'bf16-leftover', [{'seconds': 1.5, 'prompt': 'q0'}, {'seconds': 1.5, 'prompt': 'q1', 'cut': True}], lambda ix, d: fb10.append(ix),
                extra_env={'PRECISION': 'bf16', 'h3_bf16': h3_bf16, 'bf16_runtime': ('/py', '/w'), 'checkpoint_piece': lambda j, ix, p, upload=False: (up10.append(ix), True)[1] if upload else False},
                job_extra={'precision': 'bf16', 'checkpoint_spec': 'sp10', 'route': 'story'},
            )
        assert rendered_cw10 == ['q1'] and up10 == [0, 1] and fb10 == [], (rendered_cw10, up10, fb10)

        # P0 #2 + P2 #12 + P2 #13: slot locking, monotonic beat() SQL, and borrowed-slot auth_lost attribution
        old_data, old_keys, old_slots = server.DATA, server.KEYS, fw._live_slots
        server.DATA = server.KEYS = root / 'flowdb'; server.setup()
        try:
            lock = threading.Lock()
            s1, s2 = fw.FlowSlot('acct1', str(root / 'h1')), fw.FlowSlot('acct2', str(root / 'h2'))
            s1.signed_in = s2.signed_in = s1.busy = True
            taken = flow_parallel.acquire_extra_slots([s1, s2], lock, s1.name, s1.home, 1)
            assert taken == [s2] and s2.busy is True
            touched, in_auth_borrow = [], []
            tkw = dict(stopping=threading.Event(), next_auth=0.0, auth_every=600, signed_out_every=30, credits_every=600, credits_retry=300, sync_slots_fn=lambda *a: None)
            did, _, _ = flow_parallel.run_slot_tick(
                s2, [s1, s2], lock, next_credits=0.0, check_auth_fn=lambda *a, **k: touched.append('auth'),
                check_credits_fn=lambda *a, **k: touched.append('cred'), claim_fn=lambda *a, **k: touched.append('claim'), work_fn=lambda *a, **k: touched.append('work'), **tkw,
            )
            assert did is False and touched == [] and s2.busy is True, (did, touched, s2.busy)
            flow_parallel.release_extra_slots(taken, lock); assert s2.busy is False
            flow_parallel.run_slot_tick(
                s2, [s1, s2], lock, next_credits=1e9,
                check_auth_fn=lambda *a, **k: (in_auth_borrow.append(flow_parallel.acquire_extra_slots([s1, s2], lock, s1.name, s1.home, 1)), True)[1],
                check_credits_fn=lambda *a, **k: None, claim_fn=lambda *a, **k: None, work_fn=lambda *a, **k: None, **tkw,
            )
            assert in_auth_borrow == [[]] and s2.busy is False, (in_auth_borrow, s2.busy)
            with server.db() as c:
                c.execute(
                    "INSERT INTO jobs(id,request,prompt,brief,shots,seconds,state,progress,message,created,updated,route,quality,precision,renderer,engine,lease,deadline) "
                    "VALUES('mono1','req-m1','p','p',?,4,'running',0,'',1,1,'story','standard','quantized','flow','flow','lease-m',?)",
                    (json.dumps([{'seconds': 2, 'prompt': 'a'}, {'seconds': 2, 'prompt': 'b', 'cut': True}]), server.now() + 900),
                )
                jmono = c.execute("SELECT * FROM jobs WHERE id='mono1'").fetchone()
            for p, m in ((60, 's2'), (25, 'late1'), (None, 'hb'), (75, 's3'), (40, 'older')):
                fw.beat(jmono, p, m)
            with server.ro_db() as rc:
                assert rc.execute("SELECT progress FROM jobs WHERE id='mono1'").fetchone()[0] == 75
            fw._live_slots = [s1, s2]; s1.signed_in = s2.signed_in = True
            def _auth_fail_on_s2(job, ix, spec, shot, out, aspect, frame=None, profile=None, home=None, force_api=False, overflow_reason=''):
                if profile == 'acct2': raise fw.FlowUnavailable('s2 expired', requeue=True)
                _make_mp4(out, dur='1.5')
            with patch.object(fw, 'render_clip', side_effect=_auth_fail_on_s2):
                fw.work(jmono, profile=s1.name, home=s1.home, slot=s1)
            assert s2.signed_in is False and s1.signed_in is True, (s1.signed_in, s2.signed_in)
            fw._mark_auth_lost(fw.ClipError('generic expired', auth_lost=True), fallback_slot=s1)
            assert s1.signed_in is False
        finally:
            fw._live_slots = old_slots
            server.DATA, server.KEYS = old_data, old_keys
    print('PASS Track B audit fixes: P0#2 slot lock, P1#3 IPC reset, P1#4 mux/no-audio/profile/drift, P1#10 leftover piece, P2#12 monotonic beat, P2#13 slot auth_lost, P2#18 stderr temp file')


def main():
    test_h3_bf16_chunk_ff()
    test_h3_bf16_parallel_stage_weights()
    test_h3_bf16_detect_neg1_1()
    test_h3_bf16_single_pass_encode_and_cleanup()
    test_colab_worker_perf_and_batched_bf16()
    test_flow_worker_parallel_chains()
    test_track_b_audit_fixes()
    print('ALL PERF V3 WORKER CHECKS PASSED')


if __name__ == '__main__':
    main()
