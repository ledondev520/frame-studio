"""Image APIs (OpenAI GPT Image 2.6 -> Vertex AI Nano Banana 2.1 -> Gemini API Nano Banana 2.1) plus shared Vertex OAuth2 helper.
The same prompt and reference images go to every step. Keys come from the environment or key files, travel only as request headers,
and are scrubbed from every message that leaves here."""
import base64, calendar, json, os, re, subprocess, threading, time, urllib.error, urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import stream_opt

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

class Unavailable(Exception): pass   # not configured: the step is skipped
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
_vertex_tok_lock = threading.Lock()
_vertex_tok = {'token': '', 'exp': 0.0, 'src': ''}
_vertex_toks = {}
_usage_tls = threading.local()

def _set_usage(info):
    _usage_tls.last = info

def pop_usage():
    u = getattr(_usage_tls, 'last', None)
    _usage_tls.last = None
    return u

def secret(name, path):
    """A key from this process (see hold_keys), the environment, or its env file. Never logged, never in a URL or a command line."""
    if _held.get(name): return _held[name]
    if os.environ.get(name, '').strip(): return os.environ[name].strip()
    try:
        for line in Path(path).read_text().splitlines():
            m = re.fullmatch(r'\s*(?:export\s+)?' + name + r'\s*=\s*(.*?)\s*', line)
            if m: return m[1].strip('\'"')
    except OSError: pass
    return ''

def hold_keys():
    """Move the keys out of os.environ: gflow, Chromium and ffmpeg children must never inherit them."""
    for n in SECRETS:
        v = os.environ.pop(n, '').strip()
        if v: _held[n] = v

def gemini_keys():
    out = []
    seen = set()
    for i, n in enumerate(GEMINI_KEY_NAMES):
        k = secret(n, GEMINI_ENV)
        if k and k not in seen:
            seen.add(k)
            out.append(('primary' if i == 0 else f'key{i + 1}', k))
    return out

def rotated_gemini_keys():
    """Round-robin starting offset across configured Gemini project keys so load & billing rate limits spread evenly."""
    global _gemini_rr
    keys = gemini_keys()
    if len(keys) <= 1: return keys
    with _rr_lock:
        start = _gemini_rr % len(keys)
        _gemini_rr += 1
    return keys[start:] + keys[:start]

def cool_gemini_key(label, sec=60):
    """Temporarily deprioritize a Gemini API key after 429/401/403 so sticky text traffic moves cleanly to the next healthy key."""
    if not label: return
    with _rr_lock:
        _gemini_cool[label] = time.monotonic() + max(5, int(sec or 60))

def sticky_gemini_keys():
    """Stable key order (healthy primary first, cooled keys last) to maximize per-project implicit prompt cache hits."""
    keys = gemini_keys()
    if len(keys) <= 1: return keys
    now = time.monotonic()
    with _rr_lock:
        hot = [(l, k) for l, k in keys if _gemini_cool.get(l, 0) <= now]
        cool = [(l, k) for l, k in keys if _gemini_cool.get(l, 0) > now]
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
    if not p or not Path(p).is_file():
        return None
    try:
        d = json.loads(Path(p).read_text())
        if d.get('client_email') and d.get('private_key'):
            return d
    except (OSError, ValueError):
        pass
    return None

def _resolve_key_file(kdir, rel):
    if not rel:
        return None
    p = Path(rel)
    return p if p.is_absolute() else Path(kdir) / p

def _vertex_sa_path(keys_dir=None):
    if VERTEX_SA_FILE and keys_dir is None:
        p = Path(VERTEX_SA_FILE)
        return p if p.is_file() else None
    kdir = Path(keys_dir or VERTEX_KEYS_DIR)
    for name in ('vertex-sa.json', 'gcs-sa.json'):
        p = kdir / name
        if p.is_file():
            return p
    return None

def vertex_sa_data(keys_dir=None):
    return _read_sa_file(_vertex_sa_path(keys_dir))

def vertex_project(keys_dir=None):
    for v in (os.environ.get('H3_GCP_PROJECT'), os.environ.get('GOOGLE_CLOUD_PROJECT')):
        if v and v.strip() and v.strip() != 'YOUR_GOOGLE_CLOUD_PROJECT':
            return v.strip()
    try:
        p = Path(keys_dir or VERTEX_KEYS_DIR) / 'gcp-project'
        if p.is_file():
            t = p.read_text().strip()
            if t and t != 'YOUR_GOOGLE_CLOUD_PROJECT':
                return t
    except OSError:
        pass
    sa = vertex_sa_data(keys_dir)
    return str((sa or {}).get('project_id') or '').strip()

def vertex_api_key(keys_dir=None):
    if keys_dir is None:
        if _held.get('H3_VERTEX_API_KEY'):
            return _held['H3_VERTEX_API_KEY']
        if os.environ.get('H3_VERTEX_API_KEY', '').strip():
            return os.environ['H3_VERTEX_API_KEY'].strip()
    try:
        p = Path(keys_dir or VERTEX_KEYS_DIR) / 'vertex-api-key'
        if p.is_file():
            return p.read_text().strip()
    except OSError:
        pass
    return ''

def vertex_slots(keys_dir=None, *, need_sa=False, need_key=False):
    """Ordered Vertex AI slots from optional vertex-pool.json (filenames only, no inline secrets), falling back to legacy single slot."""
    kdir = Path(keys_dir or VERTEX_KEYS_DIR)
    slots = []
    pool_p = kdir / 'vertex-pool.json'
    if pool_p.is_file():
        try:
            raw = json.loads(pool_p.read_text())
        except (OSError, ValueError):
            raw = None
        if isinstance(raw, list):
            seen = set()
            for idx, item in enumerate(raw):
                if not isinstance(item, dict):
                    continue
                kp = _resolve_key_file(kdir, item.get('api_key_file'))
                vkey = ''
                if kp and kp.is_file():
                    try: vkey = kp.read_text().strip()
                    except OSError: vkey = ''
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
            slots.append({'label': 'vertex', 'project': proj, 'api_key': vkey, 'api_key_path': kp if kp.is_file() else None, 'sa': sa})
    if need_sa:
        slots = [s for s in slots if s['sa']]
    if need_key:
        slots = [s for s in slots if s['api_key']]
    return slots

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
    """Mint and cache a GCP OAuth2 Bearer token from the configured service account JSON (stdlib + cryptography)."""
    sa = sa or vertex_sa_data()
    if not sa:
        raise Unavailable('未配置 Vertex Service Account')
    src = f"{sa['client_email']}|{VERTEX_TOKEN_URL}"
    now_t = time.time()
    with _vertex_tok_lock:
        if not _vertex_tok['token'] and not _vertex_tok['src']:
            _vertex_toks.clear()
        cached = _vertex_toks.get(src)
        if cached and cached[0] and cached[1] > now_t + 120:
            return cached[0]
        if _vertex_tok['token'] and _vertex_tok['src'] == src and _vertex_tok['exp'] > now_t + 120:
            return _vertex_tok['token']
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

def scrub(text):
    """Every message that leaves this module (job status, logs) goes through here: known keys, then anything shaped like one."""
    text = str(text)
    known = [*(k for _, k in gemini_keys()), *(k for _, k in openai_keys())]
    vk = vertex_api_key()
    if vk: known.append(vk)
    for s in vertex_slots():
        if s['api_key']: known.append(s['api_key'])
    with _vertex_tok_lock:
        if _vertex_tok.get('token'): known.append(_vertex_tok['token'])
        for tok, _ in _vertex_toks.values():
            if tok: known.append(tok)
    for k in known:
        if k: text = text.replace(k, '***')
    return re.sub(r'\b(?:sk-[A-Za-z0-9_*-]{4,}|AIza[0-9A-Za-z_*-]{8,}|AQ\.[A-Za-z0-9_*-]{8,}|ya29\.[A-Za-z0-9._-]{8,})', '***', text)   # OpenAI/Google key/token prefixes

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k): return None   # urllib would replay the key header on the redirect target
_open = urllib.request.build_opener(_NoRedirect).open

def mime(p): return 'image/png' if str(p).lower().endswith('.png') else 'image/jpeg'

def _parse_retry_after(headers):
    if not headers: return 0
    val = str(headers.get('Retry-After', '')).strip()
    return min(120, int(val)) if val.isdigit() else 0

def open_post(url, headers, body, ctype='application/json', *, attempts=2, timeout=TIMEOUT):
    """POST bytes or a streaming file-like body and return the open HTTP response (no redirects, scrubbed errors)."""
    is_stream = hasattr(body, 'read')
    for attempt in range(attempts):
        if attempt > 0 and is_stream and hasattr(body, 'reset'):
            body.reset()
        try:
            hdrs = {'Content-Type': ctype, **headers}
            if is_stream and not any(k.lower() == 'content-length' for k in hdrs):
                hdrs['Content-Length'] = str(len(body))
            req = urllib.request.Request(url, data=body, headers=hdrs)
            return _open(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            if e.code in (500, 502, 503, 504) and attempt + 1 < attempts: time.sleep(3); continue   # a 429 is a quota verdict (next key), not worth a retry
            try: err = json.loads(e.read()).get('error') or {}
            except Exception: err = {}
            reason = str(err.get('code') or err.get('type') or err.get('status') or '')
            ra = _parse_retry_after(e.headers)
            raise Failed(scrub(f'HTTP {e.code} {reason} {err.get("message") or ""}')[:260], e.code, scrub(reason)[:60], retry_after=ra, retryable=(e.code in (429, 500, 502, 503, 504)))   # scrub first, then cut
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
            raise Failed(scrub(type(e).__name__), retryable=True)

def post(url, headers, body, ctype='application/json', *, attempts=2, timeout=TIMEOUT):
    with open_post(url, headers, body, ctype, attempts=attempts, timeout=timeout) as r:
        try:
            return stream_opt.json_loads(r.read())
        except (OSError, ValueError) as e:
            raise Failed(scrub(type(e).__name__), retryable=True)

def vertex_image(prompt, aspect, refs, model=None, image_size=None):
    """Vertex AI image via ordered vertex_slots (per-slot api-key header first, SA OAuth2 fallback, then next slot)."""
    slots = vertex_image_slots() if has_vertex_image() else []
    if not slots:
        raise Unavailable('未配置 Vertex 图像 API')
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
    for n, (slot, mode, hdrs) in enumerate(attempts):
        proj = slot['project']
        url = f'{VERTEX_BASE}/v1/projects/{proj}/locations/global/publishers/google/models/{mod}:generateContent'
        try:
            if bundle: payload.reset()
            h = hdrs if hdrs is not None else {'Authorization': 'Bearer ' + vertex_access_token(slot['sa']), 'x-goog-user-project': proj}
            d = post(url, h, req_body)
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
            tag = mode if len(slots) == 1 else f"{slot['label']}/{mode}"
            notes.append(f'{tag} 失败（{e}）' if len(attempts) > 1 else str(e))
            if n + 1 == len(attempts) or not (e.code in (401, 403, 429) or re.search(r'quota|billing|insufficient|resource_exhausted', f'{e.reason} {e}', re.I)):
                raise Failed('；'.join(notes), code=e.code, reason=e.reason, retry_after=e.retry_after, retryable=e.retryable)

def gemini_once(key, prompt, aspect, refs, key_label='primary', model=None, image_size=None, _media_bundle=None):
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
    d = post(f'{GEMINI_BASE}/models/{mod}:generateContent', {'x-goog-api-key': key}, payload if bundle else payload.to_bytes())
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
    keys = rotated_gemini_keys()
    if not keys: raise Unavailable('未配置 GEMINI_API_KEY')
    bundle = stream_opt.SharedMediaBundle([(p, mime(p)) for p in refs], style='snake')
    notes = []
    for n, (label, key) in enumerate(keys):
        try:
            return gemini_once(key, prompt, aspect, refs, key_label=label, model=model, image_size=image_size, _media_bundle=bundle), ('' if label == 'primary' else label), notes
        except Failed as e:
            notes.append(f'{label} 失败（{e}）' if len(keys) > 1 else str(e))
            if n + 1 == len(keys) or not (e.code in (401, 403, 429) or re.search(r'quota|billing|insufficient|resource_exhausted', f'{e.reason} {e}', re.I)):
                raise Failed('；'.join(notes), code=e.code, reason=e.reason, retry_after=e.retry_after, retryable=e.retryable)

def openai_once(key, prompt, aspect, refs, key_label='primary', quality=None):
    fields = {'model': OPENAI_MODEL, 'prompt': prompt, 'size': OPENAI_SIZE.get(aspect, '1024x1024'), 'n': 1, **({'quality': quality} if quality else {})}
    auth = {'Authorization': 'Bearer ' + key}
    if refs:   # image-to-image: stream multipart/form-data from disk in 64 KiB chunks with exact Content-Length
        with stream_opt.StreamingMultipartBody(fields, [('image[]', p, mime(p)) for p in refs]) as mp:
            d = post(OPENAI_BASE + '/images/edits', auth, mp, mp.content_type)
    else:
        d = post(OPENAI_BASE + '/images/generations', auth, stream_opt.json_dumps_bytes(fields))
    item = (d.get('data') or [{}])[0]
    if not item.get('b64_json'): raise Failed('没有返回图片')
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
    """Primary key first. On 401/403/429/quota or billing trouble the same request goes to the secondary key; any other failure
    (a refused prompt, a server error) would repeat with the second key, so it stops. Only 'primary'/'secondary' is ever recorded."""
    keys = openai_keys()
    if not keys: raise Unavailable('未配置 H3_OPENAI_API_KEY')
    notes = []
    for n, (label, key) in enumerate(keys):
        try: return openai_once(key, prompt, aspect, refs, key_label=label, quality=quality), label, notes
        except Failed as e:
            notes.append(f'{label} 失败（{e}）')
            if n + 1 == len(keys) or not (e.code in (401, 403, 429) or re.search(r'quota|billing|insufficient', f'{e.reason} {e}', re.I)):
                raise Failed('；'.join(notes), code=e.code, reason=e.reason, retry_after=e.retry_after, retryable=e.retryable)

def save_png(source, out):
    """Publish the native PNG or decode another image format into a PNG."""
    with source.open('rb') as f:
        is_png = f.read(8) == b'\x89PNG\r\n\x1a\n'
    if is_png:
        os.replace(source, out)
    else:
        subprocess.run(['ffmpeg', '-y', '-nostdin', '-loglevel', 'error', '-i', str(source),
                        '-frames:v', '1', str(out)], check=True, capture_output=True)

def render(prompt, aspect, refs, out, providers=('openai', 'vertex', 'gemini')):
    """Try providers in order (default OpenAI -> Vertex AI -> Gemini API). Writes a PNG to `out`; returns (renderer display name, trail).
    Raises Failed when none could."""
    steps = {'vertex': vertex_image, 'gemini': gemini, 'openai': openai}
    trail = []
    any_retryable = False
    any_400 = False
    max_ra = 0
    last_code = 0
    for name in providers:
        step = steps[name]
        try:
            data, label, notes = step(prompt, aspect, refs)
        except Unavailable as e: trail.append(f'{NAMES[name]} 回退未配置（{e}）'); continue
        except Failed as e:
            trail.append(f'{NAMES[name]} 失败（{e}）')
            if e.code == 400:
                any_400 = True
            if e.retryable:
                any_retryable = True
                max_ra = max(max_ra, e.retry_after)
                last_code = e.code or last_code
            continue
        except Exception as e: trail.append(f'{NAMES[name]} 失败（{scrub(type(e).__name__)}）'); continue   # nothing else leaves this module unscrubbed
        trail += [f'{NAMES[name]} {x}' for x in notes]
        source = Path(str(out) + '.src')
        source.write_bytes(data)
        try:
            save_png(source, out)
        except Exception:   # also a missing ffmpeg
            trail.append(f'{NAMES[name]} 返回了无法转换的图片')
            Path(out).unlink(missing_ok=True)
            continue
        finally:
            source.unlink(missing_ok=True)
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
    for disp, fn in chain:
        try:
            data, label, notes = fn()
        except Unavailable as e:
            trail.append(f'{disp} 未配置（{e}）'); continue
        except Failed as e:
            trail.append(f'{disp} 失败（{e}）')
            if e.code == 400: any_400 = True
            if e.retryable: any_retryable, max_ra, last_code = True, max(max_ra, e.retry_after), e.code or last_code
            continue
        except Exception as e:
            trail.append(f'{disp} 失败（{scrub(type(e).__name__)}）'); continue
        trail += [f'{disp} {x}' for x in notes]
        source = Path(str(out) + '.src')
        source.write_bytes(data)
        try:
            save_png(source, out)
        except Exception:
            trail.append(f'{disp} 返回了无法转换的图片')
            Path(out).unlink(missing_ok=True); continue
        finally:
            source.unlink(missing_ok=True)
        return disp + (f' · {label}' if label else ''), trail
    raise Failed('；'.join(trail), code=last_code, retry_after=max_ra, retryable=(any_retryable and not any_400))
