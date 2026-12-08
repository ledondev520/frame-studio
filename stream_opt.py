"""Balanced SOTA streaming, prefix-cache, multipart, and O(64 KiB) base64 extraction primitives.

Zero hard external dependencies: auto-uses `orjson` and `jiter` when installed, with fast stdlib fallbacks.
"""
import base64, binascii, hashlib, hmac, json, math, os, re, threading, time, urllib.error, urllib.request, uuid
from collections import OrderedDict, deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit

import http_pool

try: import orjson as _orjson
except ImportError: _orjson = None
try: import jiter as _jiter
except ImportError: _jiter = None

_WS = b' \t\r\n'
_STR_SCAN_RE = re.compile(rb'["\\]')
_STRUCT_SCAN_RE = re.compile(rb'["{}\[\],]')
_HEX_BYTES = frozenset(b'0123456789abcdefABCDEF')
_UNSET = object()


def json_loads(data):
    """Parse JSON bytes/bytearray/str via orjson when available, else stdlib json."""
    if _orjson is not None:
        return _orjson.loads(bytes(data) if isinstance(data, bytearray) else data)
    return json.loads(bytes(data).decode('utf-8') if isinstance(data, (bytes, bytearray)) else data)


def json_dumps_bytes(obj):
    """Serialize obj to compact UTF-8 JSON bytes via orjson when available."""
    if _orjson is not None:
        return _orjson.dumps(obj)
    return json.dumps(obj, ensure_ascii=False, separators=(',', ':')).encode('utf-8')


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k): return None


_DEFAULT_OPENER = http_pool.open_request


# ---- 1. TTFT-Adaptive Hedger (Sliding p90/p95 + 10-15% Token Bucket + 429/Timeout Circuit Breaker) ----

class TTFTAdaptiveHedger:
    """Computes dynamic p90/p95 TTFT hedge delay with a token-bucket cap and 429/timeout circuit breaker."""

    def __init__(
        self, *, window_size=128, cold_start_sec=3.0, min_delay_sec=0.8, max_delay_sec=12.0,
        percentile=0.92, min_samples=5, budget_ratio=0.15, bucket_cap=3.0, initial_tokens=1.0,
        cb_cooldown_sec=30.0, timeout_window_sec=30.0, timeout_spike_threshold=3, clock=time.monotonic,
    ):
        self.cold_start_sec, self.min_delay_sec, self.max_delay_sec = float(cold_start_sec), float(min_delay_sec), float(max_delay_sec)
        self.percentile, self.min_samples = float(percentile), max(1, int(min_samples))
        self.budget_ratio = max(0.01, min(0.5, float(budget_ratio)))
        self.bucket_cap = max(1.0, float(bucket_cap))
        self.cb_cooldown_sec = max(0.01, float(cb_cooldown_sec))
        self.timeout_window_sec = max(0.05, float(timeout_window_sec))
        self.timeout_spike_threshold = max(1, int(timeout_spike_threshold))
        self._clock, self._lock = clock, threading.Lock()
        self._samples = deque(maxlen=max(8, int(window_size)))
        self._tokens = min(self.bucket_cap, max(0.0, float(initial_tokens)))
        self._cb_until = 0.0
        self._timeouts = deque(maxlen=64)
        self._hedges_granted = self._hedges_denied = self._cb_trips = 0

    def record_primary(self):
        with self._lock:
            self._tokens = min(self.bucket_cap, self._tokens + self.budget_ratio)

    def record_ttft(self, ttft_sec):
        try: val = float(ttft_sec)
        except (TypeError, ValueError): return
        if val > 0.0 and math.isfinite(val):
            with self._lock: self._samples.append(val)

    def record_rate_limit(self, code=429, cooldown_sec=None):
        if int(code or 0) != 429: return
        cd = self.cb_cooldown_sec if cooldown_sec is None else max(0.01, float(cooldown_sec))
        now = self._clock()
        with self._lock:
            self._cb_until = max(self._cb_until, now + cd)
            self._cb_trips += 1

    def record_timeout(self):
        now = self._clock()
        with self._lock:
            cutoff = now - self.timeout_window_sec
            while self._timeouts and self._timeouts[0] < cutoff:
                self._timeouts.popleft()
            self._timeouts.append(now)
            if len(self._timeouts) >= self.timeout_spike_threshold:
                self._cb_until = max(self._cb_until, now + self.cb_cooldown_sec)
                self._timeouts.clear()
                self._cb_trips += 1

    def is_circuit_open(self):
        now = self._clock()
        with self._lock: return now < self._cb_until

    def reset_circuit(self):
        with self._lock:
            self._cb_until = 0.0
            self._timeouts.clear()

    def _calc_q(self, ordered, pct):
        if len(ordered) < self.min_samples:
            val = self.cold_start_sec
        else:
            val = ordered[min(len(ordered) - 1, max(0, int(math.ceil(pct * len(ordered))) - 1))]
        return max(self.min_delay_sec, min(self.max_delay_sec, val))

    def quantile(self, q=None):
        pct = self.percentile if q is None else float(q)
        with self._lock:
            ordered = sorted(self._samples) if len(self._samples) >= self.min_samples else ()
        return self._calc_q(ordered, pct)

    def hedge_delay(self, q=None):
        return self.quantile(q)

    def try_acquire_hedge(self):
        now = self._clock()
        with self._lock:
            if now < self._cb_until or self._tokens < 1.0:
                self._hedges_denied += 1
                return False
            self._tokens -= 1.0
            self._hedges_granted += 1
            return True

    def snapshot(self):
        now = self._clock()
        with self._lock:
            ordered = sorted(self._samples)
            return {
                'samples': len(ordered), 'p90': self._calc_q(ordered, 0.90), 'p95': self._calc_q(ordered, 0.95),
                'delay_sec': self._calc_q(ordered, self.percentile), 'tokens': round(self._tokens, 4),
                'circuit_open': now < self._cb_until, 'hedges_granted': self._hedges_granted,
                'hedges_denied': self._hedges_denied, 'cb_trips': self._cb_trips,
            }


# ---- 2. Streaming Multipart & Zero-Copy Chunked Request Bodies ----

class ChunkedBytesBody:
    """File-like request body streaming immutable bytes slices without copying large buffers."""

    def __init__(self, chunks):
        self._chunks = [c for c in chunks if c]
        self.content_length = sum(len(c) for c in self._chunks)
        self._idx = self._off = 0

    def __len__(self): return self.content_length
    def reset(self): self._idx = self._off = 0
    def close(self): return None
    def to_bytes(self): return b''.join(self._chunks)

    def seek(self, offset, whence=0):
        if offset == 0 and whence == 0: self.reset(); return 0
        raise OSError('ChunkedBytesBody only supports seek(0)')

    def read(self, size=-1):
        if self._idx >= len(self._chunks) or size == 0: return b''
        read_all = size is None or size < 0
        rem = None if read_all else int(size)
        out = []
        while self._idx < len(self._chunks) and (read_all or rem > 0):
            cur = self._chunks[self._idx]
            avail = len(cur) - self._off
            take = avail if (read_all or avail <= rem) else rem
            out.append(cur[self._off:self._off + take] if (self._off or take < len(cur)) else cur)
            self._off += take
            if not read_all: rem -= take
            if self._off >= len(cur): self._idx += 1; self._off = 0
        return out[0] if len(out) == 1 else b''.join(out)

    def __iter__(self):
        self.reset()
        while (blk := self.read(65536)): yield blk


class StreamingMultipartBody:
    """Streaming multipart/form-data reader with exact Content-Length and 64 KiB disk reads."""

    def __init__(self, fields, files, boundary=None, chunk_size=65536, subtype='form-data'):
        self.boundary = boundary or uuid.uuid4().hex
        self.chunk_size = max(4096, int(chunk_size))
        self.content_type = f'multipart/{subtype}; boundary={self.boundary}'
        b, segs = self.boundary, []
        for k, v in (fields.items() if isinstance(fields, dict) else fields):
            segs.append(('bytes', f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode('utf-8')))
        for entry in files:
            fname, disp, fpath, ctype = (entry[0], Path(entry[1]).name, entry[1], entry[2]) if len(entry) == 3 else entry
            p = Path(fpath)
            hdr = f'--{b}\r\nContent-Disposition: form-data; name="{fname}"; filename="{disp}"\r\nContent-Type: {ctype}\r\n\r\n'.encode('utf-8')
            segs.extend((('bytes', hdr), ('file', p, p.stat().st_size), ('bytes', b'\r\n')))
        segs.append(('bytes', f'--{b}--\r\n'.encode('utf-8')))
        self._init_segments(segs)

    def _init_segments(self, segs):
        self._segments = segs
        self.content_length = sum(len(s[1]) if s[0] == 'bytes' else s[2] for s in segs)
        self._seg_idx = self._seg_off = 0
        self._fh = None

    @classmethod
    def related(cls, json_meta_bytes, file_path, file_mime, boundary=None, chunk_size=65536):
        inst = cls.__new__(cls)
        inst.boundary = boundary or uuid.uuid4().hex
        inst.chunk_size = max(4096, int(chunk_size))
        inst.content_type = f'multipart/related; boundary={inst.boundary}'
        b, p = inst.boundary, Path(file_path)
        inst._init_segments([
            ('bytes', f'--{b}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n'.encode('utf-8')),
            ('bytes', json_meta_bytes),
            ('bytes', f'\r\n--{b}\r\nContent-Type: {file_mime}\r\n\r\n'.encode('utf-8')),
            ('file', p, p.stat().st_size),
            ('bytes', f'\r\n--{b}--\r\n'.encode('utf-8')),
        ])
        return inst

    def __len__(self): return self.content_length
    def __enter__(self): return self
    def __exit__(self, *a): self.close(); return False

    def close(self):
        if self._fh is not None:
            try: self._fh.close()
            except OSError: pass
            self._fh = None

    def reset(self):
        self.close(); self._seg_idx = self._seg_off = 0

    def seek(self, offset, whence=0):
        if offset == 0 and whence == 0: self.reset(); return 0
        raise OSError('StreamingMultipartBody only supports seek(0)')

    def read(self, size=-1):
        if self._seg_idx >= len(self._segments) or size == 0: return b''
        read_all = size is None or size < 0
        rem = None if read_all else int(size)
        out = []
        while self._seg_idx < len(self._segments) and (read_all or rem > 0):
            seg = self._segments[self._seg_idx]
            if seg[0] == 'bytes':
                buf = seg[1]; avail = len(buf) - self._seg_off
                take = avail if (read_all or avail <= rem) else rem
                out.append(buf[self._seg_off:self._seg_off + take])
                self._seg_off += take
                if not read_all: rem -= take
                if self._seg_off >= len(buf): self._seg_idx += 1; self._seg_off = 0
            else:
                _, path, fsize = seg
                if self._fh is None: self._fh = path.open('rb')
                left = fsize - self._seg_off
                if left <= 0: self.close(); self._seg_idx += 1; self._seg_off = 0; continue
                want = min(left, self.chunk_size) if read_all else min(left, rem, self.chunk_size)
                chunk = self._fh.read(want)
                if not chunk: self.close(); raise OSError(f'unexpected EOF streaming {path.name}')
                out.append(chunk); self._seg_off += len(chunk)
                if not read_all: rem -= len(chunk)
                if self._seg_off >= fsize: self.close(); self._seg_idx += 1; self._seg_off = 0
        return out[0] if len(out) == 1 else b''.join(out)

    def __iter__(self):
        self.reset()
        try:
            while (blk := self.read(self.chunk_size)): yield blk
        finally:
            self.close()


# ---- 3. Single-Copy Immutable Media Cache, GeminiFileCache & Prefix Alignment ----

def file_sha256(path):
    """Stream-compute SHA-256 hex digest in 64 KiB chunks (Python 3.9+ safe)."""
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        while (blk := f.read(65536)): h.update(blk)
    return h.hexdigest()


class EncodedMediaCache:
    """Bounded LRU sharing one immutable base64 string per (path, mtime_ns, size)."""

    def __init__(self, max_entries=32, max_total_bytes=64 * 1024 * 1024):
        self._max_entries = max(4, int(max_entries))
        self._max_total_bytes = max(1024 * 1024, int(max_total_bytes))
        self._lock, self._cache, self._total_bytes = threading.Lock(), OrderedDict(), 0

    def get(self, path, mime_type):
        p = Path(path); st = p.stat()
        key = (str(p.resolve()), st.st_mtime_ns, st.st_size, str(mime_type))
        with self._lock:
            if (hit := self._cache.get(key)) is not None:
                self._cache.move_to_end(key); return hit
        raw = p.read_bytes()
        entry = (hashlib.sha256(raw).hexdigest(), str(mime_type), base64.b64encode(raw).decode('ascii'), len(raw))
        del raw; ebytes = len(entry[2])
        with self._lock:
            if key in self._cache:
                self._cache.move_to_end(key); return self._cache[key]
            if ebytes <= self._max_total_bytes:
                while self._cache and (len(self._cache) >= self._max_entries or self._total_bytes + ebytes > self._max_total_bytes):
                    _, ev = self._cache.popitem(last=False); self._total_bytes -= len(ev[2])
                self._cache[key] = entry; self._total_bytes += ebytes
        return entry

    def clear(self):
        with self._lock: self._cache.clear(); self._total_bytes = 0


MEDIA_CACHE = EncodedMediaCache()


def encode_file_cached(path, mime_type):
    """Return immutable (sha256_hex, mime_type, b64_str, raw_size) shared across retries/branches."""
    return MEDIA_CACHE.get(path, mime_type)


class GeminiFileCache:
    """46h TTL Gemini Files API cache strictly isolated by HMAC-SHA256(api_key, b'gemini-file-cache')."""

    TTL_SEC = 46 * 3600
    DEFAULT_MIN_UPLOAD_BYTES = 256 * 1024

    def __init__(self, *, ttl_sec=TTL_SEC, min_upload_bytes=DEFAULT_MIN_UPLOAD_BYTES, allow_custom_base=False, clock=time.monotonic):
        self.ttl_sec, self.min_upload_bytes = float(ttl_sec), max(0, int(min_upload_bytes))
        self._allow_custom_base, self._clock = bool(allow_custom_base), clock
        self._lock, self._entries, self._disabled_bases, self._inflight = threading.Lock(), OrderedDict(), {}, {}

    @staticmethod
    def key_fingerprint(api_key):
        return hmac.new(str(api_key).encode('utf-8'), b'gemini-file-cache', hashlib.sha256).hexdigest()

    @staticmethod
    def _upload_url(base_url):
        u = urlsplit(str(base_url or '').rstrip('/')); path = u.path.rstrip('/')
        up = (path if path.endswith('/files') else path + '/files') if path.startswith('/upload/') else (f'/upload{path}/files' if path else '/upload/v1beta/files')
        return f'{u.scheme}://{u.netloc}{up}'

    def is_supported_base(self, base_url):
        if os.environ.get('H3_GEMINI_FILE_CACHE', '1').strip() == '0': return False
        base = str(base_url or '').strip().rstrip('/')
        if not base: return False
        if not self._allow_custom_base and (urlsplit(base).hostname or '').lower() != 'generativelanguage.googleapis.com':
            return False
        with self._lock: return self._disabled_bases.get(base, 0.0) <= self._clock()

    def disable_base(self, base_url, sec=3600):
        base = str(base_url or '').strip().rstrip('/')
        if base:
            with self._lock: self._disabled_bases[base] = self._clock() + max(10.0, float(sec))

    def get_or_upload(self, api_key, path, mime_type, base_url, *, opener=None, timeout=45):
        if not api_key or not self.is_supported_base(base_url): return None
        p = Path(path)
        try: st = p.stat()
        except OSError: return None
        if st.st_size < self.min_upload_bytes or st.st_size <= 0: return None
        ckey = (self.key_fingerprint(api_key), file_sha256(p), str(mime_type))
        while True:
            now = self._clock()
            with self._lock:
                hit = self._entries.get(ckey)
                if hit is not None:
                    if hit[1] > now: self._entries.move_to_end(ckey); return hit[0]
                    self._entries.pop(ckey, None)
                wait_ev = self._inflight.get(ckey)
                if wait_ev is None:
                    self._inflight[ckey] = threading.Event(); break
            wait_ev.wait(timeout=min(timeout, 30))

        uri = None
        try:
            mp = StreamingMultipartBody.related(json_dumps_bytes({'file': {'display_name': p.name[:80]}}), p, str(mime_type))
            try:
                req = urllib.request.Request(
                    self._upload_url(base_url), data=mp,
                    headers={'Content-Type': mp.content_type, 'Content-Length': str(len(mp)),
                             'X-Goog-Upload-Protocol': 'multipart', 'x-goog-api-key': api_key},
                )
                with (opener or _DEFAULT_OPENER)(req, timeout=timeout) as resp:
                    payload = json_loads(resp.read())
            finally:
                mp.close()
            fobj = payload.get('file') if isinstance(payload, dict) else None
            cand = str((fobj or payload or {}).get('uri') or '').strip() if isinstance(payload, dict) else ''
            if cand:
                uri, exp = cand, self._clock() + self.ttl_sec
                with self._lock:
                    while len(self._entries) >= 256: self._entries.popitem(last=False)
                    self._entries[ckey] = (uri, exp)
        except urllib.error.HTTPError as e:
            if e.code in (404, 405, 501): self.disable_base(base_url, 3600)
        except Exception:
            pass
        finally:
            with self._lock: ev = self._inflight.pop(ckey, None)
            if ev is not None: ev.set()
        return uri

    def clear(self):
        with self._lock: self._entries.clear(); self._disabled_bases.clear()


GEMINI_FILE_CACHE = GeminiFileCache()


class SharedMediaBundle:
    """Shares one immutable inline base64 encoding + pre-serialized JSON fragment across branches."""

    def __init__(self, file_specs, *, style='camel'):
        self._specs, self._style, self._lock = [(Path(p), str(m)) for p, m in file_specs], style, threading.Lock()
        self._inline_parts = self._inline_json = None

    def __bool__(self): return bool(self._specs)
    def __len__(self): return len(self._specs)

    def inline_parts(self):
        with self._lock:
            if self._inline_parts is not None: return self._inline_parts
        parts = []
        for p, m in self._specs:
            _, mt, b64, _ = encode_file_cached(p, m)
            if self._style == 'snake': parts.append({'inline_data': {'mime_type': mt, 'data': b64}})
            elif self._style == 'interactions': parts.append({'type': 'image', 'mime_type': mt, 'data': b64})
            else: parts.append({'inlineData': {'mimeType': mt, 'data': b64}})
        with self._lock:
            if self._inline_parts is None: self._inline_parts = tuple(parts)
            return self._inline_parts

    def inline_json_bytes(self):
        with self._lock:
            if self._inline_json is not None: return self._inline_json
        joined = b','.join(json_dumps_bytes(p) for p in self.inline_parts())
        with self._lock:
            if self._inline_json is None: self._inline_json = joined
            return self._inline_json

    def has_large_media(self, min_bytes=None):
        thresh = GeminiFileCache.DEFAULT_MIN_UPLOAD_BYTES if min_bytes is None else int(min_bytes)
        for p, _ in self._specs:
            try:
                if p.stat().st_size >= thresh:
                    return True
            except OSError:
                continue
        return False

    def parts_json_for_key(self, api_key, base_url, *, file_cache=None, opener=None):
        if not self._specs: return b'', False
        fc = GEMINI_FILE_CACHE if file_cache is None else file_cache
        if api_key and base_url and fc.is_supported_base(base_url):
            if len(self._specs) >= 2:
                def _up(spec):
                    p, m = spec
                    return m, fc.get_or_upload(api_key, p, m, base_url, opener=opener)
                with ThreadPoolExecutor(max_workers=min(4, len(self._specs))) as pool:
                    results = list(pool.map(_up, self._specs))
                uris = [(m, u) for m, u in results if u] if all(u for _, u in results) else None
            else:
                p, m = self._specs[0]
                u = fc.get_or_upload(api_key, p, m, base_url, opener=opener)
                uris = [(m, u)] if u else None
            if uris:
                if self._style == 'snake': fp = [{'file_data': {'mime_type': m, 'file_uri': u}} for m, u in uris]
                elif self._style == 'interactions': fp = [{'type': 'image', 'mime_type': m, 'uri': u} for m, u in uris]
                else: fp = [{'fileData': {'mimeType': m, 'fileUri': u}} for m, u in uris]
                return b','.join(json_dumps_bytes(p) for p in fp), True
        return self.inline_json_bytes(), False


def align_prefix_parts(media_parts, shared_texts, dynamic_texts=()):
    """Place shared media + shared text FIRST in deterministic order for Gemini implicit prefix cache."""
    out = list(media_parts or ())
    for group in (shared_texts or (), dynamic_texts or ()):
        for t in group:
            if t: out.append({'text': t} if isinstance(t, str) else t)
    return out


def build_aligned_payload(
    system_text, media_bundle, shared_text_bytes, dynamic_text_bytes, gen_cfg_bytes,
    *, api_key='', base_url='', file_cache=None, opener=None, fallback_media_json=b'',
):
    """Assemble byte-identical prefix Gemini generateContent request as a zero-copy ChunkedBytesBody."""
    media_b = fallback_media_json
    if media_bundle:
        media_b, _ = media_bundle.parts_json_for_key(api_key, base_url, file_cache=file_cache, opener=opener)
    chunks = [b'{"systemInstruction":', json_dumps_bytes({'parts': [{'text': system_text}]}), b',"contents":[{"role":"user","parts":[']
    need_comma = False
    for seg in (media_b, shared_text_bytes, dynamic_text_bytes):
        if seg:
            if need_comma: chunks.append(b',')
            chunks.append(seg); need_comma = True
    chunks.extend((b']}],"generationConfig":', gen_cfg_bytes, b'}'))
    return ChunkedBytesBody(chunks)


# ---- 4. True O(L) Incremental Streaming Partial JSON Parser ----

def _trim_incomplete_utf8(b):
    n = len(b)
    if n == 0 or b[-1] < 0x80: return b
    i, limit = n - 1, max(0, n - 4)
    while i >= limit and (b[i] & 0xC0) == 0x80: i -= 1
    if i < limit: return b[:limit]
    lead = b[i]
    need = 2 if (lead & 0xE0) == 0xC0 else (3 if (lead & 0xF0) == 0xE0 else (4 if (lead & 0xF8) == 0xF0 else 0))
    return b if (need and (n - i) >= need) else b[:i]


def _trim_incomplete_escape(b):
    b = _trim_incomplete_utf8(b); n = len(b)
    if not n: return b
    tail_hex = 0
    while tail_hex < 4 and n - 1 - tail_hex >= 0 and b[n - 1 - tail_hex] in _HEX_BYTES: tail_hex += 1
    u_pos = n - 1 - tail_hex
    if tail_hex < 4 and u_pos >= 1 and b[u_pos] == 117 and b[u_pos - 1] == 92:
        bs, k = 0, u_pos - 1
        while k >= 0 and b[k] == 92: bs += 1; k -= 1
        if bs & 1: return b[:u_pos - 1]
    bs, k = 0, n - 1
    while k >= 0 and b[k] == 92: bs += 1; k -= 1
    return b[:-1] if (bs & 1) else b


def _close_partial_bytes(raw):
    """Single-pass O(|raw|) closer for an incomplete JSON object/array/string tail slice."""
    s = bytes(raw).lstrip(_WS)
    if not s: return None
    if _jiter is not None:
        try: return _jiter.from_json(s, partial_mode='trailing-strings')
        except ValueError: pass
    if s[-1] in (125, 93, 34):
        try: return json_loads(s)
        except ValueError: pass

    in_str, stack, safe_cuts, pos, n = False, [], {}, 0, len(s)
    while pos < n:
        if in_str:
            m = _STR_SCAN_RE.search(s, pos)
            if m is None: break
            p = m.start()
            if s[p] == 92:
                if p + 1 < n: pos = p + 2
                else: break
            else:
                in_str = False; pos = p + 1
        else:
            m = _STRUCT_SCAN_RE.search(s, pos)
            if m is None: break
            p = m.start(); ch = s[p]
            if ch == 34: in_str = True
            elif ch in (123, 91): stack.append(125 if ch == 123 else 93); safe_cuts[len(stack)] = p + 1
            elif ch == 44: safe_cuts[len(stack)] = p
            elif ch in (125, 93) and stack and stack[-1] == ch: safe_cuts.pop(len(stack), None); stack.pop()
            pos = p + 1

    base = (_trim_incomplete_escape(s) + b'"') if in_str else s.rstrip(_WS)
    closing = bytes(reversed(stack))
    cands = [base + closing]
    if base.endswith(b','): cands.append(base[:-1] + closing)
    cut_pos = safe_cuts.get(len(stack))
    if cut_pos is not None and cut_pos < len(base): cands.append(s[:cut_pos] + closing)
    for cand in cands:
        try: return json_loads(cand)
        except ValueError: continue
    return None


def close_partial_json(raw):
    """Best-effort parser for an in-progress JSON object streamed from an LLM."""
    if not raw: return None
    s = (raw.encode('utf-8') if isinstance(raw, str) else bytes(raw)).lstrip(_WS)
    if not s or s[0] != 123: return None
    val = _close_partial_bytes(s)
    return val if isinstance(val, dict) else None


def preview_string_array(raw):
    """Decode string items seen so far from an in-progress JSON string array."""
    if not raw: return []
    s = (raw.encode('utf-8') if isinstance(raw, str) else bytes(raw)).lstrip(_WS)
    if not s or s[0] != 91: return []
    val = _close_partial_bytes(s)
    if not isinstance(val, list): return []
    out = []
    for item in val:
        if not isinstance(item, str): break
        out.append(item)
    return out


class IncrementalCardJsonParser:
    """True O(L) streaming partial JSON parser with bytearray buffer and geometric tail throttle."""

    def __init__(self, *, min_delta_bytes=256, growth_ratio=0.05, small_limit=1024, min_interval_sec=0.0, clock=time.monotonic):
        self._min_delta_bytes, self._growth_ratio = max(1, int(min_delta_bytes)), max(0.0, float(growth_ratio))
        self._small_limit, self._min_interval_sec, self._clock = max(0, int(small_limit)), max(0.0, float(min_interval_sec)), clock
        self.reset()

    def reset(self):
        self._buf, self._root = bytearray(), None
        self._scan_pos = self._depth = 0
        self._in_str = self._esc = self._closed = self._skip_until_comma_d1 = False
        self._items, self._item_start = [], -1
        self._obj, self._member_start = {}, -1
        self._arr_key, self._arr_items, self._arr_elem_start = None, [], -1
        self._last_tail_len, self._last_tail_time, self._cached_tail = 0, 0.0, _UNSET
        self._gen, self._snap_gen, self._cached_snap = 0, -1, None

    def __len__(self): return len(self._buf)
    def raw_text(self): return bytes(self._buf).decode('utf-8', 'replace')
    def _reset_tail(self): self._last_tail_len = 0; self._cached_tail = _UNSET; self._gen += 1

    def feed(self, chunk):
        if not chunk: return
        self._buf.extend(chunk.encode('utf-8') if isinstance(chunk, str) else chunk)
        self._advance()

    def _commit_item(self, start, end, dst):
        seg = bytes(self._buf[start:end]).strip(_WS)
        if not seg: return
        try: dst.append(json_loads(seg)); self._reset_tail()
        except ValueError: pass

    def _commit_member(self, start, end):
        seg = bytes(self._buf[start:end]).strip(_WS)
        if not seg: return
        try:
            parsed = json_loads(b'{' + seg + b'}')
            if isinstance(parsed, dict): self._obj.update(parsed); self._reset_tail()
        except ValueError: pass

    def _detect_array_key(self, start, bracket_pos):
        seg = bytes(self._buf[start:bracket_pos]).strip(_WS)
        if not seg.endswith(b':'): return None
        try:
            k = json_loads(seg[:-1].strip(_WS))
            return k if isinstance(k, str) else None
        except ValueError: return None

    def _advance(self):
        buf, n, pos = self._buf, len(self._buf), self._scan_pos
        if self._root is None:
            while pos < n and buf[pos] in _WS: pos += 1
            if pos >= n: self._scan_pos = pos; return
            ch = buf[pos]
            if ch not in (91, 123): self._scan_pos = n; return
            self._root, self._depth = ch, 1; pos += 1
            if ch == 91: self._item_start = pos
            else: self._member_start = pos

        while pos < n and not self._closed:
            if self._in_str:
                if self._esc: self._esc = False; pos += 1; continue
                m = _STR_SCAN_RE.search(buf, pos)
                if m is None: pos = n; break
                p = m.start()
                if buf[p] == 92:
                    if p + 1 < n: pos = p + 2
                    else: self._esc = True; pos = n; break
                else:
                    self._in_str = False; pos = p + 1
            else:
                m = _STRUCT_SCAN_RE.search(buf, pos)
                if m is None: pos = n; break
                p = m.start(); ch = buf[p]
                if ch == 34: self._in_str = True
                elif ch == 123: self._depth += 1
                elif ch == 91:
                    if self._root == 123 and self._depth == 1 and self._arr_key is None and not self._skip_until_comma_d1:
                        k = self._detect_array_key(self._member_start, p)
                        if k is not None:
                            self._arr_key, self._arr_items, self._arr_elem_start = k, [], p + 1; self._reset_tail()
                    self._depth += 1
                elif ch == 44:
                    if self._root == 91 and self._depth == 1:
                        self._commit_item(self._item_start, p, self._items); self._item_start = p + 1
                    elif self._root == 123 and self._depth == 1:
                        if self._skip_until_comma_d1: self._skip_until_comma_d1 = False
                        else: self._commit_member(self._member_start, p)
                        self._member_start = p + 1
                    elif self._root == 123 and self._depth == 2 and self._arr_key is not None:
                        self._commit_item(self._arr_elem_start, p, self._arr_items); self._arr_elem_start = p + 1
                elif ch == 93:
                    if self._root == 91 and self._depth == 1:
                        self._commit_item(self._item_start, p, self._items)
                        self._item_start = p + 1; self._depth = 0; self._closed = True
                    elif self._root == 123 and self._depth == 2 and self._arr_key is not None:
                        self._commit_item(self._arr_elem_start, p, self._arr_items)
                        self._obj[self._arr_key] = self._arr_items
                        self._arr_key, self._arr_items, self._arr_elem_start = None, [], -1
                        self._skip_until_comma_d1 = True; self._reset_tail(); self._depth = 1
                    else:
                        self._depth = max(0, self._depth - 1)
                elif ch == 125:
                    if self._root == 123 and self._depth == 1:
                        if not self._skip_until_comma_d1: self._commit_member(self._member_start, p)
                        self._member_start = p + 1; self._depth = 0; self._closed = True
                    else:
                        self._depth = max(0, self._depth - 1)
                pos = p + 1
        self._scan_pos = pos

    def _parse_tail(self, start_idx, *, wrap_object=False, force=False):
        tlen = len(self._buf) - start_idx
        if tlen <= 0:
            if self._cached_tail is not None:
                self._cached_tail = None; self._gen += 1
            return None
        buf_len = len(self._buf)
        delta = tlen - self._last_tail_len
        if force or (self._cached_tail is _UNSET and buf_len < self._small_limit):
            due = True
        elif buf_len < self._small_limit:
            due = delta > 0
        else:
            bthresh = max(self._min_delta_bytes, int(self._growth_ratio * buf_len))
            time_ok = self._min_interval_sec <= 0.0 or (self._clock() - self._last_tail_time) >= self._min_interval_sec
            due = (delta >= bthresh) and time_ok
        if due:
            tb = bytes(self._buf[start_idx:])
            self._cached_tail = _close_partial_bytes((b'{' + tb) if wrap_object else tb)
            self._last_tail_len, self._last_tail_time = tlen, self._clock()
            self._gen += 1
        return None if self._cached_tail is _UNSET else self._cached_tail

    def snapshot(self, force=False):
        if self._root is None: return None
        if self._root == 91:
            if self._closed:
                if self._snap_gen != self._gen:
                    self._cached_snap = list(self._items); self._snap_gen = self._gen
                return self._cached_snap
            tv = self._parse_tail(self._item_start, force=force)
            if self._snap_gen != self._gen:
                self._cached_snap = self._items + ([tv] if tv is not None else [])
                self._snap_gen = self._gen
            return self._cached_snap
        if self._closed:
            if self._snap_gen != self._gen:
                self._cached_snap = dict(self._obj); self._snap_gen = self._gen
            return self._cached_snap
        if self._arr_key is not None:
            tv = self._parse_tail(self._arr_elem_start, force=force)
            if self._snap_gen != self._gen:
                self._cached_snap = {**self._obj, self._arr_key: self._arr_items + ([tv] if tv is not None else [])}
                self._snap_gen = self._gen
            return self._cached_snap
        if self._skip_until_comma_d1:
            if self._snap_gen != self._gen:
                self._cached_snap = dict(self._obj); self._snap_gen = self._gen
            return self._cached_snap
        tv = self._parse_tail(self._member_start, wrap_object=True, force=force)
        if self._snap_gen != self._gen:
            self._cached_snap = {**self._obj, **tv} if isinstance(tv, dict) else dict(self._obj)
            self._snap_gen = self._gen
        return self._cached_snap


# ---- 5. O(64 KiB) RAM Streaming Base64 Field Extractor to Disk ----

class Base64ExtractResult:
    __slots__ = ('extracted', 'field_name', 'bytes_written', 'meta')

    def __init__(self, extracted=False, field_name='', bytes_written=0, meta=None):
        self.extracted, self.field_name, self.bytes_written, self.meta = extracted, field_name, bytes_written, meta


_IMG_FTYP_BRANDS = frozenset((b'avif', b'avis', b'mif1', b'msf1', b'heic', b'heix', b'hevc', b'hevx'))


def _is_mp4_head(h):
    if len(h) < 12 or h[4:8] != b'ftyp': return False
    sz = int.from_bytes(h[:4], 'big')
    return (sz == 1 or sz >= 8) and bytes(h[8:12]) not in _IMG_FTYP_BRANDS


def _is_image_head(h):
    return (
        h.startswith(b'\x89PNG\r\n\x1a\n')
        or h.startswith(b'\xff\xd8\xff')
        or (len(h) >= 12 and h[:4] == b'RIFF' and h[8:12] == b'WEBP')
        or h.startswith((b'GIF87a', b'GIF89a'))
        or (len(h) >= 12 and h[4:8] == b'ftyp' and bytes(h[8:12]) in _IMG_FTYP_BRANDS)
    )


def stream_extract_base64_to_file(
    stream, out_path, field_names=('bytesBase64Encoded', 'b64_json', 'data'),
    *, chunk_size=65536, max_meta_bytes=512 * 1024, prefer_mp4=False,
):
    """Stream-decode the best JSON base64 field directly to out_path in O(64 KiB) RAM."""
    targets = frozenset(n.encode('utf-8') if isinstance(n, str) else bytes(n) for n in field_names)
    out_p, meta_buf = Path(out_path), bytearray()

    def _meta(b):
        rem = max_meta_bytes - len(meta_buf)
        if rem > 0: meta_buf.extend(b[:rem])

    state = 0  # 0=SCAN, 1=IN_STR, 2=EXPECT_COLON, 3=EXPECT_VAL, 4=B64_STREAM
    str_esc = cur_over = b64_esc = b64_padded = extracted = False
    cur_str, matched_key, fh = bytearray(), None, None
    cand_tmp = best_tmp = best_score = None
    b64_rem, b64_valid, b64_written = b'', True, 0
    cand_head, cand_mime_mp4 = bytearray(), False
    best_written, best_field = 0, ''

    def _key_add(seg):
        nonlocal cur_over
        if not cur_over:
            if len(cur_str) + len(seg) <= 128: cur_str.extend(seg)
            else: cur_over = True

    def _flush_b64(seg):
        nonlocal b64_rem, b64_written, b64_valid, b64_padded
        if not b64_valid or not seg: return
        clean = seg.translate(None, _WS)
        if not clean: return
        if b64_padded: b64_valid = False; return
        data = (b64_rem + clean) if b64_rem else clean
        n4 = len(data) & ~3; b64_rem = data[n4:]
        if n4:
            head4 = data[:n4]
            try: dec = binascii.a2b_base64(head4, strict_mode=True)
            except binascii.Error: b64_valid = False; return
            if head4[-1] == 61:
                b64_padded = True
                if b64_rem: b64_valid = False; return
            if len(cand_head) < 16: cand_head.extend(dec[:16 - len(cand_head)])
            fh.write(dec); b64_written += len(dec)

    try:
        while (chunk := stream.read(chunk_size)):
            pos, n = 0, len(chunk)
            while pos < n:
                if state == 4:
                    if b64_esc:
                        ch = chunk[pos]; b64_esc = False; pos += 1
                        if ch == 47: _flush_b64(b'/')
                        elif ch not in (110, 114, 116): b64_valid = False
                        continue
                    q, bs = chunk.find(b'"', pos), chunk.find(b'\\', pos)
                    if bs != -1 and (q == -1 or bs < q):
                        _flush_b64(chunk[pos:bs]); b64_esc = True; pos = bs + 1
                    elif q != -1:
                        _flush_b64(chunk[pos:q])
                        if b64_valid and b64_rem:
                            if b64_padded or len(b64_rem) == 1 or 61 in b64_rem:
                                b64_valid = False
                            else:
                                try:
                                    dec = binascii.a2b_base64(b64_rem + b'=' * (4 - len(b64_rem)), strict_mode=True)
                                    if len(cand_head) < 16: cand_head.extend(dec[:16 - len(cand_head)])
                                    fh.write(dec); b64_written += len(dec)
                                except binascii.Error: b64_valid = False
                        fh.close(); fh = None
                        if b64_valid and b64_written > 0:
                            is_mp4 = _is_mp4_head(cand_head)
                            is_media = is_mp4 or _is_image_head(cand_head)
                            score = (
                                (1 if is_mp4 else 0, 1 if cand_mime_mp4 else 0, 1 if is_media else 0, b64_written)
                                if prefer_mp4 else (1 if is_media else 0, 1 if cand_mime_mp4 else 0, b64_written)
                            )
                            if best_score is None or score > best_score:
                                if best_tmp is not None: best_tmp.unlink(missing_ok=True)
                                best_tmp, best_score = cand_tmp, score
                                extracted, best_written, best_field = True, b64_written, matched_key.decode('utf-8', 'ignore')
                            else:
                                cand_tmp.unlink(missing_ok=True)
                        else:
                            cand_tmp.unlink(missing_ok=True)
                        cand_tmp = None
                        _meta(b'"'); state = 0; pos = q + 1
                    else:
                        _flush_b64(chunk[pos:n]); pos = n
                elif state == 1:
                    if str_esc:
                        _key_add(chunk[pos:pos + 1]); _meta(chunk[pos:pos + 1]); str_esc = False; pos += 1; continue
                    q, bs = chunk.find(b'"', pos), chunk.find(b'\\', pos)
                    if bs != -1 and (q == -1 or bs < q):
                        _key_add(chunk[pos:bs]); _meta(chunk[pos:bs + 1]); str_esc = True; pos = bs + 1
                    elif q != -1:
                        _key_add(chunk[pos:q]); _meta(chunk[pos:q + 1])
                        kb = bytes(cur_str) if not cur_over else b''
                        state, matched_key = (2, kb) if kb in targets else (0, None)
                        pos = q + 1
                    else:
                        _key_add(chunk[pos:n]); _meta(chunk[pos:n]); pos = n
                elif state == 2:
                    ch = chunk[pos]; _meta(chunk[pos:pos + 1]); pos += 1
                    if ch not in _WS: state = 3 if ch == 58 else 0
                elif state == 3:
                    ch = chunk[pos]; _meta(chunk[pos:pos + 1]); pos += 1
                    if ch in _WS: continue
                    if ch == 34:
                        ob = meta_buf.rfind(b'{')
                        cand_mime_mp4 = b'video/mp4' in (meta_buf[ob:] if ob != -1 else meta_buf)
                        cand_tmp = out_p.with_name(f'.{out_p.name}.{uuid.uuid4().hex[:8]}.cand')
                        fh = cand_tmp.open('wb')
                        cand_head.clear()
                        b64_esc = b64_padded = False
                        b64_rem, b64_valid, b64_written, state = b'', True, 0, 4
                    else:
                        state = 0
                else:
                    q = chunk.find(b'"', pos)
                    if q == -1: _meta(chunk[pos:n]); pos = n
                    else: _meta(chunk[pos:q + 1]); cur_str.clear(); cur_over = str_esc = False; state = 1; pos = q + 1
        if state == 0 and best_tmp is not None:
            os.replace(best_tmp, out_p); best_tmp = None
        elif state != 0:
            extracted, best_written, best_field = False, 0, ''
    finally:
        if fh is not None:
            try: fh.close()
            except OSError: pass
        if cand_tmp is not None: cand_tmp.unlink(missing_ok=True)
        if best_tmp is not None: best_tmp.unlink(missing_ok=True)

    meta = None
    if meta_buf:
        try: meta = json_loads(meta_buf)
        except ValueError: meta = None
    return Base64ExtractResult(extracted=extracted, field_name=best_field, bytes_written=best_written, meta=meta)


def close_responses_async(resps):
    """Close abandoned HTTP responses on a daemon thread so winner delivery is never blocked."""
    if not resps:
        return
    def _do():
        for r in resps:
            try: r.close()
            except Exception: pass
    threading.Thread(target=_do, daemon=True).start()


def request_with_body(url, body_obj, headers):
    """Build urllib Request from bytes or a streaming body, setting Content-Length and resetting cleanly."""
    hdrs = dict(headers)
    if hasattr(body_obj, 'read'):
        if hasattr(body_obj, 'reset'): body_obj.reset()
        hdrs['Content-Length'] = str(len(body_obj))
    return urllib.request.Request(url, data=body_obj, headers=hdrs)


def usage_from_meta(provider, model, key_label, meta, elapsed_ms=0, ttft_ms=None):
    """Extract normalized usage ledger dict from Gemini/Vertex usageMetadata."""
    m = meta if isinstance(meta, dict) else {}
    in_tok = int(m.get('promptTokenCount') or 0)
    out = {
        'provider': provider, 'model': model, 'key_label': key_label,
        'input_tokens': in_tok,
        'cached_input_tokens': min(in_tok, max(0, int(m.get('cachedContentTokenCount') or 0))),
        'output_tokens': int(m.get('candidatesTokenCount') or 0) + int(m.get('thoughtsTokenCount') or 0),
    }
    if elapsed_ms:
        out['elapsed_ms'] = max(1, int(elapsed_ms))
    if ttft_ms is not None:
        out['ttft_ms'] = int(ttft_ms)
    return out

