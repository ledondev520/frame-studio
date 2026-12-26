"""Image APIs (OpenAI GPT Image 2.6 -> Vertex AI Nano Banana 2.1 -> Gemini API Nano Banana 2.1) plus shared Vertex OAuth2 helper.
The same prompt and reference images go to every step. Keys come from the environment or key files, travel only as request headers,
and are scrubbed from every message that leaves here."""
import base64, calendar, hashlib, io, json, os, re, subprocess, threading, time, urllib.error, urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import http_pool
import stream_opt

try:
    from PIL import Image as _PILImage
except ImportError:
    _PILImage = None

GEMINI_MODEL = 'gemini-nano-banana-2.1'
PRO_GEMINI_MODEL = os.environ.get('H3_PRO_IMAGE_MODEL', 'gemini-3-pro-image')
GEMINI_BASE = os.environ.get('H3_GEMINI_BASE', 'https://generativelanguage.googleapis.com/v1beta')
VERTEX_BASE = os.environ.get('H3_VERTEX_BASE', 'https://aiplatform.googleapis.com')
VERTEX_TOKEN_URL = os.environ.get('H3_VERTEX_TOKEN_URL', 'https://oauth2.googleapis.com/token')
VERTEX_KEYS_DIR = os.environ.get('STUDIO_KEYS', '/etc/h3-studio')
VERTEX_SA_FILE = os.environ.get('H3_VERTEX_SA_FILE', '')
GEMINI_ENV = os.environ.get('H3_GEMINI_ENV', '/root/.gemini.env')   # systemd also loads it into the unit (EnvironmentFile), the service user cannot open /root
OPENAI_ENV = os.environ.get('H3_OPENAI_ENV', '/root/.openai.env')   # same for H3_OPENAI_API_KEY and H3_OPENAI_API_KEY_2 (root 600)
OPENAI_MODEL = os.environ.get('H3_OPENAI_IMAGE_MODEL', 'gpt-image-2.6-sunburst')   # id from OpenAI's model page; images.generations and images.edits
OPENAI_BASE = os.environ.get('H3_OPENAI_BASE', 'https://api.openai.com/v1')
OPENAI_SIZE = {'1:1': '1024x1024', '4:3': '1536x1024', '3:4': '1024x1536'}
NAMES = {
    'vertex': 'Vertex AI · Nano Banana 2.1',
    'gemini': 'Gemini API · Nano Banana 2.1',
    'openai': 'OpenAI GPT Image 2.6 Sunburst' if OPENAI_MODEL == 'gpt-image-2.6-sunburst' else 'OpenAI ' + OPENAI_MODEL,
}   # what the job status shows
TIMEOUT = 120


class Unavailable(Exception):
    pass   # not configured: the step is skipped


class Failed(Exception):
    def __init__(self, msg, code=0, reason='', retry_after=0, retryable=False):
        super().__init__(msg)
        self.code, self.reason, self.retry_after, self.retryable = code, reason, retry_after, retryable


GEMINI_KEY_NAMES = ('GEMINI_API_KEY', 'GEMINI_API_KEY_2', 'GEMINI_API_KEY_3', 'GEMINI_API_KEY_4')
SECRETS = (*GEMINI_KEY_NAMES, 'H3_VERTEX_API_KEY', 'H3_OPENAI_API_KEY', 'H3_OPENAI_API_KEY_2')   # primary and secondary keys
_held = {}
_rr_lock = threading.Lock()
_gemini_rr = 0
_gemini_cool = {}
_vertex_slot_cool = {}
_vertex_tok_lock = threading.Lock()
_vertex_tok = {'token': '', 'exp': 0.0, 'src': ''}
_vertex_toks = {}
_vertex_tok_inflight = {}
_usage_tls = threading.local()

_fs_cache_lock = threading.Lock()
_env_cache = {}       # path_str -> (sig, {key: val})
_text_cache = {}      # path_str -> (sig, str_or_none)
_sa_cache = {}        # path_str -> (sig, dict_or_none)
_slots_cache = {}     # cache_key -> (sig_tuple, slots_list)

_ENV_LINE_RE = re.compile(r'^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$')


def _file_sig(p):
    try:
        st = Path(p).stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _parse_env_cached(path):
    key = str(path)
    sig = _file_sig(key)
    if sig is None:
        with _fs_cache_lock:
            _env_cache.pop(key, None)
        return {}
    with _fs_cache_lock:
        hit = _env_cache.get(key)
        if hit is not None and hit[0] == sig:
            return hit[1]
    parsed = {}
    try:
        for line in Path(key).read_text().splitlines():
            m = _ENV_LINE_RE.match(line)
            if m:
                parsed[m.group(1)] = m.group(2).strip('\'"')
    except OSError:
        return {}
    with _fs_cache_lock:
        if len(_env_cache) >= 32:
            _env_cache.clear()
        _env_cache[key] = (sig, parsed)
    return parsed


def _read_text_cached(p):
    if not p:
        return ''
    key = str(p)
    sig = _file_sig(key)
    if sig is None:
        with _fs_cache_lock:
            _text_cache.pop(key, None)
        return ''
    with _fs_cache_lock:
        hit = _text_cache.get(key)
        if hit is not None and hit[0] == sig:
            return hit[1]
    try:
        val = Path(key).read_text().strip()
    except OSError:
        return ''
    with _fs_cache_lock:
        if len(_text_cache) >= 64:
            _text_cache.clear()
        _text_cache[key] = (sig, val)
    return val


def _set_usage(info):
    _usage_tls.last = info


def pop_usage():
    u = getattr(_usage_tls, 'last', None)
    _usage_tls.last = None
    return u


def _set_last_sha(sha):
    _usage_tls.last_sha = sha


def pop_last_sha():
    sha = getattr(_usage_tls, 'last_sha', None)
    _usage_tls.last_sha = None
    return sha


def secret(name, path):
    """A key from this process (see hold_keys), the environment, or its mtime-cached env file. Never logged."""
    if _held.get(name):
        return _held[name]
    env_v = os.environ.get(name, '').strip()
    if env_v:
        return env_v
    return _parse_env_cached(path).get(name, '')


def hold_keys():
    """Move the keys out of os.environ: gflow, Chromium and ffmpeg children must never inherit them."""
    for n in SECRETS:
        v = os.environ.pop(n, '').strip()
        if v:
            _held[n] = v


def gemini_keys():
    out = []
    seen = set()
    allowed = os.environ.get('H3_GEMINI_SLOTS')
    labels = None if allowed is None else {x.strip() for x in allowed.split(',')}
    for i, n in enumerate(GEMINI_KEY_NAMES):
        label = 'primary' if i == 0 else f'key{i + 1}'
        if labels is not None and label not in labels:
            continue
        k = secret(n, GEMINI_ENV)
        if k and k not in seen:
            seen.add(k)
            out.append((label, k))
    return out


def rotated_gemini_keys():
    """Pure round-robin across configured Gemini keys so concurrent load spreads evenly across projects."""
    global _gemini_rr
    keys = gemini_keys()
    if len(keys) <= 1:
        return keys
    with _rr_lock:
        start = _gemini_rr % len(keys)
        _gemini_rr += 1
    return keys[start:] + keys[:start]


def healthy_rotated_gemini_keys():
    """Round-robin across healthy Gemini keys first, placing cooled (401/403/429) keys at the tail."""
    keys = rotated_gemini_keys()
    if len(keys) <= 1:
        return keys
    now = time.monotonic()
    with _rr_lock:
        hot = [(l, k) for l, k in keys if _gemini_cool.get(l, 0) <= now]
        cool = [(l, k) for l, k in keys if _gemini_cool.get(l, 0) > now]
    return hot + cool


def cool_gemini_key(label, sec=60):
    """Temporarily deprioritize a Gemini API key after 429/401/403 so traffic moves cleanly to the next healthy key."""
    if not label:
        return
    with _rr_lock:
        _gemini_cool[label] = time.monotonic() + max(5, int(sec or 60))


def sticky_gemini_keys():
    """Stable key order (healthy primary first, cooled keys last) to maximize per-project implicit prompt cache hits."""
    keys = gemini_keys()
    if len(keys) <= 1:
        return keys
    now = time.monotonic()
    with _rr_lock:
        hot = [(l, k) for l, k in keys if _gemini_cool.get(l, 0) <= now]
        cool = [(l, k) for l, k in keys if _gemini_cool.get(l, 0) > now]
    return hot + cool


def cool_vertex_slot(scope, label, project='', sec=60):
    """Temporarily deprioritize a Vertex slot after 401/403/429 in a given quota scope ('image'|'video')."""
    if not label and not project:
        return
    ck = (str(scope or 'default'), str(label or ''), str(project or ''))
    with _rr_lock:
        _vertex_slot_cool[ck] = time.monotonic() + max(5, int(sec or 60))


def clear_vertex_slot_cooldowns():
    with _rr_lock:
        _vertex_slot_cool.clear()


def ordered_vertex_slots(slots, scope='image'):
    """Order Vertex slots with healthy slots first and cooled slots at the tail (or skipped when healthy slots exist)."""
    if len(slots) <= 1:
        return list(slots)
    with _vertex_tok_lock:
        tok_reset = (not _vertex_tok['token'] and not _vertex_tok['src'])
    if tok_reset:
        clear_vertex_slot_cooldowns()
        return list(slots)
    now = time.monotonic()
    with _rr_lock:
        hot = [s for s in slots if _vertex_slot_cool.get((scope, s['label'], s['project']), 0.0) <= now]
        cool = sorted(
            [s for s in slots if _vertex_slot_cool.get((scope, s['label'], s['project']), 0.0) > now],
            key=lambda s: _vertex_slot_cool.get((scope, s['label'], s['project']), 0.0),
        )
    return hot + cool


def gemini_key():
    keys = gemini_keys()
    return keys[0][1] if keys else ''


def _days_until_reset(reset_day, now_dt=None):
    """Days from today (UTC+8) until the next monthly billing/credit reset day (0 = today)."""
    if not reset_day or reset_day < 1:
        return 999
    dt = now_dt or datetime.now(timezone(timedelta(hours=8)))
    y, m, d = dt.year, dt.month, dt.day
    rd = min(31, int(reset_day))
    cur_last = calendar.monthrange(y, m)[1]
    this_reset = min(rd, cur_last)
    if d <= this_reset:
        return this_reset - d
    ny, nm = (y + 1, 1) if m == 12 else (y, m + 1)
    return (cur_last - d) + min(rd, calendar.monthrange(ny, nm)[1])


def openai_keys(now_dt=None):
    items = []
    for idx, (label, n, rn) in enumerate((
        ('primary', 'H3_OPENAI_API_KEY', 'H3_OPENAI_API_KEY_RESET_DAY'),
        ('secondary', 'H3_OPENAI_API_KEY_2', 'H3_OPENAI_API_KEY_2_RESET_DAY'),
    )):
        k = secret(n, OPENAI_ENV)
        if not k:
            continue
        raw_rd = secret(rn, OPENAI_ENV)
        rd = int(raw_rd) if raw_rd.isdigit() else 0
        items.append((idx, label, k, rd))
    if any(rd > 0 for _, _, _, rd in items):
        items.sort(key=lambda x: (_days_until_reset(x[3], now_dt), x[0]))
    return [(label, k) for _, label, k, _ in items]


def _read_sa_file(p):
    if not p:
        return None
    key = str(p)
    sig = _file_sig(key)
    if sig is None:
        with _fs_cache_lock:
            _sa_cache.pop(key, None)
        return None
    with _fs_cache_lock:
        hit = _sa_cache.get(key)
        if hit is not None and hit[0] == sig:
            return hit[1]
    val = None
    try:
        d = json.loads(Path(key).read_text())
        if d.get('client_email') and d.get('private_key'):
            val = d
    except (OSError, ValueError):
        val = None
    with _fs_cache_lock:
        if len(_sa_cache) >= 32:
            _sa_cache.clear()
        _sa_cache[key] = (sig, val)
    return val


def _resolve_key_file(kdir, rel):
    if not rel:
        return None
    p = Path(rel)
    return p if p.is_absolute() else Path(kdir) / p


def _vertex_sa_path(keys_dir=None):
    if VERTEX_SA_FILE and keys_dir is None:
        p = Path(VERTEX_SA_FILE)
        return p if _file_sig(p) is not None else None
    kdir = Path(keys_dir or VERTEX_KEYS_DIR)
    for name in ('vertex-sa.json', 'gcs-sa.json'):
        p = kdir / name
        if _file_sig(p) is not None:
            return p
    return None


def vertex_sa_data(keys_dir=None):
    return _read_sa_file(_vertex_sa_path(keys_dir))


def vertex_project(keys_dir=None):
    for v in (os.environ.get('H3_GCP_PROJECT'), os.environ.get('GOOGLE_CLOUD_PROJECT')):
        if v and v.strip() and v.strip() != 'YOUR_GOOGLE_CLOUD_PROJECT':
            return v.strip()
    t = _read_text_cached(Path(keys_dir or VERTEX_KEYS_DIR) / 'gcp-project')
    if t and t != 'YOUR_GOOGLE_CLOUD_PROJECT':
        return t
    sa = vertex_sa_data(keys_dir)
    return str((sa or {}).get('project_id') or '').strip()


def vertex_api_key(keys_dir=None):
    if keys_dir is None:
        if _held.get('H3_VERTEX_API_KEY'):
            return _held['H3_VERTEX_API_KEY']
        if os.environ.get('H3_VERTEX_API_KEY', '').strip():
            return os.environ['H3_VERTEX_API_KEY'].strip()
    return _read_text_cached(Path(keys_dir or VERTEX_KEYS_DIR) / 'vertex-api-key')


def vertex_slots(keys_dir=None, *, need_sa=False, need_key=False):
    """Ordered Vertex AI slots from optional vertex-pool.json (mtime-cached), falling back to legacy single slot."""
    kdir = Path(keys_dir or VERTEX_KEYS_DIR)
    pool_p = kdir / 'vertex-pool.json'
    pool_sig = _file_sig(pool_p)
    env_sig = (
        os.environ.get('H3_GCP_PROJECT', ''),
        os.environ.get('GOOGLE_CLOUD_PROJECT', ''),
        _held.get('H3_VERTEX_API_KEY', '') or os.environ.get('H3_VERTEX_API_KEY', '') if keys_dir is None else '',
        VERTEX_SA_FILE if keys_dir is None else '',
    )
    if pool_sig is None:
        legacy_sig = (
            str(kdir), None, env_sig,
            _file_sig(kdir / 'gcp-project'),
            _file_sig(kdir / 'vertex-api-key'),
            _file_sig(kdir / 'vertex-sa.json'),
            _file_sig(kdir / 'gcs-sa.json'),
            _file_sig(VERTEX_SA_FILE) if (VERTEX_SA_FILE and keys_dir is None) else None,
        )
        ck = (str(kdir), keys_dir is None)
        with _fs_cache_lock:
            hit = _slots_cache.get(ck)
            if hit is not None and hit[0] == legacy_sig:
                slots = hit[1]
            else:
                slots = None
        if slots is None:
            slots = []
            proj = vertex_project(keys_dir)
            vkey = vertex_api_key(keys_dir)
            sa = vertex_sa_data(keys_dir)
            kp = kdir / 'vertex-api-key'
            if proj and (vkey or sa):
                slots.append({'label': 'vertex', 'project': proj, 'api_key': vkey, 'api_key_path': kp if _file_sig(kp) is not None else None, 'sa': sa})
            with _fs_cache_lock:
                if len(_slots_cache) >= 32:
                    _slots_cache.clear()
                _slots_cache[ck] = (legacy_sig, slots)
    else:
        raw_txt = _read_text_cached(pool_p)
        try:
            raw = json.loads(raw_txt) if raw_txt else None
        except ValueError:
            raw = None
        slots = []
        if isinstance(raw, list):
            seen = set()
            for idx, item in enumerate(raw):
                if not isinstance(item, dict):
                    continue
                kp = _resolve_key_file(kdir, item.get('api_key_file'))
                vkey = _read_text_cached(kp) if kp else ''
                sa = _read_sa_file(_resolve_key_file(kdir, item.get('sa_file')))
                proj = str(item.get('project') or (sa or {}).get('project_id') or '').strip()
                if not proj or proj == 'YOUR_GOOGLE_CLOUD_PROJECT' or not (vkey or sa):
                    continue
                sig = (proj, vkey, (sa or {}).get('client_email', ''))
                if sig in seen:
                    continue
                seen.add(sig)
                label = str(item.get('label') or ('vertex' if idx == 0 else f'vertex{idx + 1}')).strip()[:32]
                slots.append({'label': label, 'project': proj, 'api_key': vkey, 'api_key_path': kp if vkey else None, 'sa': sa})
        if not slots:
            proj = vertex_project(keys_dir)
            vkey = vertex_api_key(keys_dir)
            sa = vertex_sa_data(keys_dir)
            kp = kdir / 'vertex-api-key'
            if proj and (vkey or sa):
                slots.append({'label': 'vertex', 'project': proj, 'api_key': vkey, 'api_key_path': kp if _file_sig(kp) is not None else None, 'sa': sa})
    # Apply after cache lookup and legacy fallback. An empty allowlist pauses Vertex.
    allowed = os.environ.get('H3_VERTEX_PROJECTS')
    if allowed is not None:
        projects = {p.strip() for p in allowed.split(',') if p.strip()}
        slots = [s for s in slots if s['project'] in projects]
    if need_sa:
        return [s for s in slots if s['sa']]
    if need_key:
        return [s for s in slots if s['api_key']]
    return list(slots)


def vertex_image_slots(keys_dir=None):
    return vertex_slots(keys_dir)


def vertex_video_slots(keys_dir=None):
    return vertex_slots(keys_dir, need_sa=True)


def has_vertex_image():
    return bool(vertex_image_slots())


def has_vertex_video():
    return bool(vertex_video_slots())


def _b64u(b):
    return base64.urlsafe_b64encode(b).rstrip(b'=').decode('ascii')


def vertex_access_token(sa=None):
    """Mint and cache a GCP OAuth2 Bearer token with SingleFlight stampede protection."""
    sa = sa or vertex_sa_data()
    if not sa:
        raise Unavailable('未配置 Vertex Service Account')
    src = f"{sa['client_email']}|{VERTEX_TOKEN_URL}"
    while True:
        now_t = time.time()
        with _vertex_tok_lock:
            if not _vertex_tok['token'] and not _vertex_tok['src']:
                _vertex_toks.clear()
                clear_vertex_slot_cooldowns()
            cached = _vertex_toks.get(src)
            if cached and cached[0] and cached[1] > now_t + 120:
                return cached[0]
            if _vertex_tok['token'] and _vertex_tok['src'] == src and _vertex_tok['exp'] > now_t + 120:
                return _vertex_tok['token']
            wait_ev = _vertex_tok_inflight.get(src)
            if wait_ev is None:
                wait_ev = threading.Event()
                _vertex_tok_inflight[src] = wait_ev
                leader = True
            else:
                leader = False
        if not leader:
            wait_ev.wait(timeout=22.0)
            continue
        try:
            from cryptography.hazmat.primitives import hashes, serialization
            from cryptography.hazmat.primitives.asymmetric import padding
            iat = int(now_t)
            hdr = _b64u(json.dumps({'alg': 'RS256', 'typ': 'JWT'}, separators=(',', ':')).encode())
            claim = _b64u(json.dumps({
                'iss': sa['client_email'],
                'scope': 'https://www.googleapis.com/auth/cloud-platform',
                'aud': 'https://oauth2.googleapis.com/token',
                'iat': iat,
                'exp': iat + 3600,
            }, separators=(',', ':')).encode())
            key = serialization.load_pem_private_key(sa['private_key'].encode(), password=None)
            sig = _b64u(key.sign(f'{hdr}.{claim}'.encode('ascii'), padding.PKCS1v15(), hashes.SHA256()))
            body = f'grant_type=urn%3Aietf%3Aparams%3Aoauth%3Agrant-type%3Ajwt-bearer&assertion={hdr}.{claim}.{sig}'.encode('ascii')
            d = post(VERTEX_TOKEN_URL, {}, body, ctype='application/x-www-form-urlencoded', attempts=2, timeout=20)
            tok = str(d.get('access_token') or '').strip()
            if not tok:
                raise Failed('Vertex OAuth2 未返回 access_token', code=401, retryable=True)
            exp = now_t + max(300, int(d.get('expires_in') or 3600))
            with _vertex_tok_lock:
                _vertex_toks[src] = (tok, exp)
                _vertex_tok.update(token=tok, exp=exp, src=src)
            return tok
        finally:
            with _vertex_tok_lock:
                ev = _vertex_tok_inflight.pop(src, None)
            if ev is not None:
                ev.set()


def scrub(text):
    """Every message that leaves this module (job status, logs) goes through here: known keys, then anything shaped like one."""
    text = str(text)
    known = [*(k for _, k in gemini_keys()), *(k for _, k in openai_keys())]
    vk = vertex_api_key()
    if vk:
        known.append(vk)
    for s in vertex_slots():
        if s['api_key']:
            known.append(s['api_key'])
    with _vertex_tok_lock:
        if _vertex_tok.get('token'):
            known.append(_vertex_tok['token'])
        for tok, _ in _vertex_toks.values():
            if tok:
                known.append(tok)
    for k in known:
        if k:
            text = text.replace(k, '***')
    return re.sub(r'\b(?:sk-[A-Za-z0-9_*-]{4,}|AIza[0-9A-Za-z_*-]{8,}|AQ\.[A-Za-z0-9_*-]{8,}|ya29\.[A-Za-z0-9._-]{8,})', '***', text)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None   # urllib would replay the key header on the redirect target


_open = http_pool.open_request


def mime(p):
    return 'image/png' if str(p).lower().endswith('.png') else 'image/jpeg'


def _parse_retry_after(headers):
    if not headers:
        return 0
    val = str(headers.get('Retry-After', '')).strip()
    return min(120, int(val)) if val.isdigit() else 0


def open_post(url, headers, body, ctype='application/json', *, attempts=2, timeout=TIMEOUT, retry_delay=1.0, on_request_sent=None):
    """POST bytes or a streaming file-like body and return the open HTTP response (pooled Keep-Alive, no redirects, scrubbed errors)."""
    is_stream = hasattr(body, 'read')
    for attempt in range(attempts):
        if attempt > 0 and is_stream and hasattr(body, 'reset'):
            body.reset()
        try:
            hdrs = {'Content-Type': ctype, **headers}
            if is_stream and not any(k.lower() == 'content-length' for k in hdrs):
                hdrs['Content-Length'] = str(len(body))
            req = urllib.request.Request(url, data=body, headers=hdrs)
            if _open is http_pool.open_request:
                # A dropped connection can mean that only the receipt was lost.
                # Leave retry decisions to the generation policy above the pool.
                return _open(req, timeout=timeout, on_request_sent=on_request_sent, allow_replay=False)
            try:
                return _open(req, timeout=timeout)
            finally:
                if on_request_sent is not None:
                    on_request_sent()
        except urllib.error.HTTPError as e:
            if e.code in (500, 502, 503, 504) and attempt + 1 < attempts:
                if retry_delay > 0:
                    time.sleep(retry_delay)
                continue   # a 429 is a quota verdict (next key), not worth a retry
            try:
                err = json.loads(e.read()).get('error') or {}
            except Exception:
                err = {}
            reason = str(err.get('code') or err.get('type') or err.get('status') or '')
            ra = _parse_retry_after(e.headers)
            raise Failed(scrub(f'HTTP {e.code} {reason} {err.get("message") or ""}')[:260], e.code, scrub(reason)[:60], retry_after=ra, retryable=(e.code in (429, 500, 502, 503, 504)))
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
            raise Failed(scrub(type(e).__name__), retryable=True)


def post(url, headers, body, ctype='application/json', *, attempts=2, timeout=TIMEOUT, retry_delay=1.0):
    with open_post(url, headers, body, ctype, attempts=attempts, timeout=timeout, retry_delay=retry_delay) as r:
        try:
            return stream_opt.json_loads(r.read())
        except (OSError, ValueError) as e:
            raise Failed(scrub(type(e).__name__), retryable=True)


def vertex_image(prompt, aspect, refs, model=None, image_size=None):
    """Vertex AI image via ordered vertex_slots (healthy slots first, per-slot api-key header first, SA OAuth2 fallback)."""
    raw_slots = vertex_image_slots() if has_vertex_image() else []
    if not raw_slots:
        raise Unavailable('未配置 Vertex 图像 API')
    slots = ordered_vertex_slots(raw_slots, scope='image')
    pinned_text = not refs and os.environ.get('H3_TEXT_IMAGE_VERTEX_ONLY') == '1'
    mod = model or GEMINI_MODEL
    img_cfg = {'aspectRatio': aspect, **({'imageSize': image_size} if image_size else {})}
    bundle = stream_opt.SharedMediaBundle([(p, mime(p)) for p in refs], style='camel')
    media_b = bundle.inline_json_bytes() if bundle else b''
    prompt_b = stream_opt.json_dumps_bytes({'text': prompt})
    gcfg_b = stream_opt.json_dumps_bytes({'responseModalities': ['IMAGE'], 'imageConfig': img_cfg})
    payload = stream_opt.ChunkedBytesBody([
        b'{"contents":[{"role":"user","parts":[', prompt_b, (b',' + media_b if media_b else b''),
        b']}],"generationConfig":', gcfg_b, b'}',
    ])
    req_body = payload if bundle else payload.to_bytes()
    attempts = []
    for slot in slots:
        if slot['api_key']:
            attempts.append((slot, 'api-key', {'X-goog-api-key': slot['api_key']}))
        if slot['sa']:
            attempts.append((slot, 'sa', None))
    notes = []
    limited_projects = set()
    retry_after = 0
    for n, (slot, mode, hdrs) in enumerate(attempts):
        proj = slot['project']
        if proj in limited_projects:
            continue
        url = f'{VERTEX_BASE}/v1/projects/{proj}/locations/global/publishers/google/models/{mod}:generateContent'
        has_next = n + 1 < len(attempts)
        try:
            if bundle:
                payload.reset()
            h = hdrs if hdrs is not None else {'Authorization': 'Bearer ' + vertex_access_token(slot['sa']), 'x-goog-user-project': proj}
            d = post(url, h, req_body, attempts=(1 if pinned_text or has_next else 2))
            for cand in d.get('candidates') or []:
                for part in (cand.get('content') or {}).get('parts') or []:
                    inline = part.get('inlineData') or part.get('inline_data') or {}
                    if inline.get('data'):
                        um = d.get('usageMetadata') if isinstance(d.get('usageMetadata'), dict) else {}
                        in_tok = int(um.get('promptTokenCount') or 0)
                        _set_usage({
                            'provider': 'vertex', 'model': mod, 'key_label': slot['label'],
                            'input_tokens': in_tok,
                            'cached_input_tokens': min(in_tok, max(0, int(um.get('cachedContentTokenCount') or 0))),
                            'output_tokens': int(um.get('candidatesTokenCount') or 0) + int(um.get('thoughtsTokenCount') or 0),
                            'image_count': 1,
                        })
                        return base64.b64decode(inline['data']), ('' if slot['label'] == 'vertex' else slot['label']), notes
            raise Failed('没有返回图片（可能被安全策略拦截）')
        except Failed as e:
            if pinned_text and e.code not in (401, 403, 429):
                # A transport error after submission cannot prove non-acceptance.
                raise
            if pinned_text and e.code == 429:
                # An API key and service account in the same project share
                # its capacity. Never submit again immediately under the other credential.
                limited_projects.add(proj)
                retry_after = max(retry_after, e.retry_after)
                has_next = any(other['project'] not in limited_projects for other, _, _ in attempts[n+1:])
            if e.code in (401, 403, 429):
                cool_vertex_slot('image', slot['label'], proj, 120 if e.code in (401, 403) else 60)
            tag = mode if len(slots) == 1 else f"{slot['label']}/{mode}"
            notes.append(f'{tag} 失败（{e}）' if len(attempts) > 1 else str(e))
            can_next = has_next and (
                e.code in (401, 403, 429, 500, 502, 503, 504)
                or bool(re.search(r'quota|billing|insufficient|resource_exhausted', f'{e.reason} {e}', re.I))
            )
            if not can_next:
                raise Failed('；'.join(notes), code=e.code, reason=e.reason,
                             retry_after=max(retry_after, e.retry_after), retryable=e.retryable)


def gemini_once(key, prompt, aspect, refs, key_label='primary', model=None, image_size=None, _media_bundle=None, _attempts=2):
    mod = model or GEMINI_MODEL
    img_cfg = {'aspectRatio': aspect, **({'imageSize': image_size} if image_size else {})}
    bundle = _media_bundle if _media_bundle is not None else stream_opt.SharedMediaBundle([(p, mime(p)) for p in refs], style='snake')
    media_b, _ = bundle.parts_json_for_key(key, GEMINI_BASE, opener=_open) if bundle else (b'', False)
    prompt_b = stream_opt.json_dumps_bytes({'text': prompt})
    gcfg_b = stream_opt.json_dumps_bytes({'responseModalities': ['IMAGE'], 'imageConfig': img_cfg})
    payload = stream_opt.ChunkedBytesBody([
        b'{"contents":[{"parts":[', prompt_b, (b',' + media_b if media_b else b''),
        b']}],"generationConfig":', gcfg_b, b'}',
    ])
    d = post(f'{GEMINI_BASE}/models/{mod}:generateContent', {'x-goog-api-key': key}, payload if bundle else payload.to_bytes(), attempts=_attempts)
    for cand in d.get('candidates') or []:
        for part in (cand.get('content') or {}).get('parts') or []:
            inline = part.get('inlineData') or part.get('inline_data') or {}
            if inline.get('data'):
                um = d.get('usageMetadata') if isinstance(d.get('usageMetadata'), dict) else {}
                in_tok = int(um.get('promptTokenCount') or 0)
                _set_usage({
                    'provider': 'gemini', 'model': mod, 'key_label': key_label,
                    'input_tokens': in_tok,
                    'cached_input_tokens': min(in_tok, max(0, int(um.get('cachedContentTokenCount') or 0))),
                    'output_tokens': int(um.get('candidatesTokenCount') or 0) + int(um.get('thoughtsTokenCount') or 0),
                    'image_count': 1,
                })
                return base64.b64decode(inline['data'])
    raise Failed('没有返回图片（可能被安全策略拦截）')


def gemini(prompt, aspect, refs, model=None, image_size=None):
    keys = healthy_rotated_gemini_keys()
    if not keys:
        raise Unavailable('未配置 GEMINI_API_KEY')
    bundle = stream_opt.SharedMediaBundle([(p, mime(p)) for p in refs], style='snake')
    notes = []
    for n, (label, key) in enumerate(keys):
        has_next = n + 1 < len(keys)
        try:
            return gemini_once(key, prompt, aspect, refs, key_label=label, model=model, image_size=image_size, _media_bundle=bundle, _attempts=(1 if has_next else 2)), ('' if label == 'primary' else label), notes
        except Failed as e:
            if len(keys) > 1 and e.code in (401, 403, 429, 500, 502, 503, 504):
                cool_gemini_key(label, 300 if e.code in (401, 403) else (60 if e.code == 429 else 20))
            notes.append(f'{label} 失败（{e}）' if len(keys) > 1 else str(e))
            can_next = has_next and (
                e.code in (401, 403, 429, 500, 502, 503, 504)
                or bool(re.search(r'quota|billing|insufficient|resource_exhausted', f'{e.reason} {e}', re.I))
            )
            if not can_next:
                raise Failed('；'.join(notes), code=e.code, reason=e.reason, retry_after=e.retry_after, retryable=e.retryable)


def openai_once(key, prompt, aspect, refs, key_label='primary', quality=None, _attempts=2, *, size=None):
    size = size or OPENAI_SIZE.get(aspect) or ('1536x1024' if aspect == '16:9' else '1024x1536' if aspect == '9:16' else '1024x1024')
    fields = {'model': OPENAI_MODEL, 'prompt': prompt, 'size': size, 'n': 1, **({'quality': quality} if quality else {})}
    auth = {'Authorization': 'Bearer ' + key}
    if refs:   # image-to-image: stream multipart/form-data from disk in 64 KiB chunks with exact Content-Length
        with stream_opt.StreamingMultipartBody(fields, [('image[]', p, mime(p)) for p in refs]) as mp:
            d = post(OPENAI_BASE + '/images/edits', auth, mp, mp.content_type, attempts=_attempts)
    else:
        d = post(OPENAI_BASE + '/images/generations', auth, stream_opt.json_dumps_bytes(fields), attempts=_attempts)
    item = (d.get('data') or [{}])[0]
    if not item.get('b64_json'):
        raise Failed('没有返回图片')
    u = d.get('usage') if isinstance(d.get('usage'), dict) else {}
    det = u.get('input_tokens_details') if isinstance(u.get('input_tokens_details'), dict) else {}
    txt_det = det.get('text_tokens_details') if isinstance(det.get('text_tokens_details'), dict) else {}
    img_det = det.get('image_tokens_details') if isinstance(det.get('image_tokens_details'), dict) else {}
    txt_in = int(det.get('text_tokens') or u.get('input_tokens') or 0)
    img_in = int(det.get('image_tokens') or 0)
    _set_usage({
        'provider': 'openai', 'model': OPENAI_MODEL, 'key_label': key_label,
        'input_tokens': txt_in,
        'cached_input_tokens': min(txt_in, max(0, int(txt_det.get('cached_tokens') or det.get('cached_tokens') or 0))),
        'image_input_tokens': img_in,
        'cached_image_input_tokens': min(img_in, max(0, int(img_det.get('cached_tokens') or 0))),
        'image_output_tokens': int(u.get('output_tokens') or 0),
        'image_count': 1,
    })
    return base64.b64decode(item['b64_json'])


def openai(prompt, aspect, refs, quality=None):
    """Primary key first. On 401/403/429/quota or billing trouble the same request goes to the secondary key."""
    keys = openai_keys()
    if not keys:
        raise Unavailable('未配置 H3_OPENAI_API_KEY')
    notes = []
    for n, (label, key) in enumerate(keys):
        has_next = n + 1 < len(keys)
        try:
            return openai_once(key, prompt, aspect, refs, key_label=label, quality=quality, _attempts=(1 if has_next else 2)), label, notes
        except Failed as e:
            notes.append(f'{label} 失败（{e}）')
            if not has_next or not (e.code in (401, 403, 429) or re.search(r'quota|billing|insufficient', f'{e.reason} {e}', re.I)):
                raise Failed('；'.join(notes), code=e.code, reason=e.reason, retry_after=e.retry_after, retryable=e.retryable)


def save_png(source, out):
    """Publish a native PNG or fast-convert JPEG/WebP into a PNG (in-process Pillow first, ffmpeg fallback)."""
    src_p, out_p = Path(source), Path(out)
    with src_p.open('rb') as f:
        is_png = f.read(8) == b'\x89PNG\r\n\x1a\n'
    if is_png:
        os.replace(src_p, out_p)
        return
    if _PILImage is not None:
        try:
            with _PILImage.open(src_p) as im:
                im.load()
                im.save(out_p, format='PNG', compress_level=1)
            return
        except Exception:
            out_p.unlink(missing_ok=True)
    subprocess.run(['ffmpeg', '-y', '-nostdin', '-loglevel', 'error', '-i', str(src_p),
                    '-frames:v', '1', str(out_p)], check=True, capture_output=True)


def save_png_bytes(data, out):
    """Write image bytes as PNG directly to `out` and return its SHA-256 hex digest (avoids double disk pass)."""
    out_p = Path(out)
    if data[:8] == b'\x89PNG\r\n\x1a\n':
        out_p.write_bytes(data)
        return hashlib.sha256(data).hexdigest()
    if _PILImage is not None:
        try:
            buf = io.BytesIO()
            with _PILImage.open(io.BytesIO(data)) as im:
                im.load()
                im.save(buf, format='PNG', compress_level=1)
            png_bytes = buf.getvalue()
            out_p.write_bytes(png_bytes)
            return hashlib.sha256(png_bytes).hexdigest()
        except Exception:
            out_p.unlink(missing_ok=True)
    source = Path(str(out_p) + '.src')
    source.write_bytes(data)
    try:
        subprocess.run(['ffmpeg', '-y', '-nostdin', '-loglevel', 'error', '-i', str(source),
                        '-frames:v', '1', str(out_p)], check=True, capture_output=True)
        with out_p.open('rb') as f:
            return hashlib.file_digest(f, 'sha256').hexdigest()
    finally:
        source.unlink(missing_ok=True)


def render(prompt, aspect, refs, out, providers=('openai', 'vertex', 'gemini')):
    """Try providers in order (default OpenAI -> Vertex AI -> Gemini API). Writes a PNG to `out`; returns (renderer display name, trail)."""
    steps = {'vertex': vertex_image, 'gemini': gemini, 'openai': openai}
    trail = []
    any_retryable = False
    any_400 = False
    max_ra = 0
    last_code = 0
    _set_last_sha(None)
    for name in providers:
        step = steps[name]
        try:
            data, label, notes = step(prompt, aspect, refs)
        except Unavailable as e:
            trail.append(f'{NAMES[name]} 回退未配置（{e}）')
            continue
        except Failed as e:
            trail.append(f'{NAMES[name]} 失败（{e}）')
            if e.code == 400:
                any_400 = True
            if e.retryable:
                any_retryable = True
                max_ra = max(max_ra, e.retry_after)
                last_code = e.code or last_code
            continue
        except Exception as e:
            trail.append(f'{NAMES[name]} 失败（{scrub(type(e).__name__)}）')
            continue
        trail += [f'{NAMES[name]} {x}' for x in notes]
        try:
            sha = save_png_bytes(data, out)
            _set_last_sha(sha)
        except Exception:
            trail.append(f'{NAMES[name]} 返回了无法转换的图片')
            Path(out).unlink(missing_ok=True)
            continue
        return NAMES[name] + (f' · {label}' if label else ''), trail
    raise Failed('；'.join(trail), code=last_code, retry_after=max_ra, retryable=(any_retryable and not any_400))


def render_pro(prompt, aspect, refs, out):
    """High-tier Pro image refinement: Gemini Nano Banana Pro (2K) -> Vertex Nano Banana 2.1 (2K) -> OpenAI GPT Image 2.6 High."""
    chain = (
        ('Nano Banana Pro · 2K', lambda: gemini(prompt, aspect, refs, model=PRO_GEMINI_MODEL, image_size='2K')),
        ('Vertex AI · Nano Banana 2.1 · 2K', lambda: vertex_image(prompt, aspect, refs, model=GEMINI_MODEL, image_size='2K')),
        ('OpenAI GPT Image 2.6 High', lambda: openai(prompt, aspect, refs, quality='high')),
    )
    trail, any_retryable, any_400, max_ra, last_code = [], False, False, 0, 0
    _set_last_sha(None)
    for disp, fn in chain:
        try:
            data, label, notes = fn()
        except Unavailable as e:
            trail.append(f'{disp} 未配置（{e}）')
            continue
        except Failed as e:
            trail.append(f'{disp} 失败（{e}）')
            if e.code == 400:
                any_400 = True
            if e.retryable:
                any_retryable, max_ra, last_code = True, max(max_ra, e.retry_after), e.code or last_code
            continue
        except Exception as e:
            trail.append(f'{disp} 失败（{scrub(type(e).__name__)}）')
            continue
        trail += [f'{disp} {x}' for x in notes]
        try:
            sha = save_png_bytes(data, out)
            _set_last_sha(sha)
        except Exception:
            trail.append(f'{disp} 返回了无法转换的图片')
            Path(out).unlink(missing_ok=True)
            continue
        return disp + (f' · {label}' if label else ''), trail
    raise Failed('；'.join(trail), code=last_code, retry_after=max_ra, retryable=(any_retryable and not any_400))
