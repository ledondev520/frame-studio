"""In-memory cached static asset delivery with precompressed .br/.gz sidecars, strong ETag, and 304 Not Modified."""
import gzip
import hashlib
import os
import re
import threading
from pathlib import Path

_STATIC_NAMES = (
    '/', '/index.html', '/theme.js', '/app.js', '/sw.js', '/manifest.json',
    '/studio-art.svg', '/logo.png', '/admin', '/admin.html', '/admin.js', '/admin.css',
    '/voice', '/voice.html', '/voice.js', '/voice.css',
)
_STATIC_CTYPES = {
    'html': 'text/html; charset=utf-8',
    'js': 'application/javascript; charset=utf-8',
    'css': 'text/css; charset=utf-8',
    'json': 'application/manifest+json; charset=utf-8',
    'svg': 'image/svg+xml',
    'png': 'image/png',
}
_ASSET_RE = re.compile(r'^/(js|css)/([a-z0-9_-]+)\.(js|css)$')

_CACHE_LOCK = threading.Lock()
_CACHE = {}  # abs_path -> (mtime_ns, size, raw, etag, gz_bytes, br_bytes)
_MAX_ENTRIES = 128
_COMPRESSIBLE_PREFIXES = ('text/', 'application/javascript', 'application/json', 'application/manifest+json', 'image/svg+xml')


def _is_compressible(ctype):
    ct = (ctype or '').split(';', 1)[0].strip().lower()
    return any(ct.startswith(p) for p in _COMPRESSIBLE_PREFIXES)


def _etag_matches(inm_header, etag):
    if not inm_header or not etag:
        return False
    norm = etag[2:] if etag.startswith('W/') else etag
    for part in inm_header.split(','):
        tok = part.strip()
        if tok == '*':
            return True
        if tok.startswith('W/'):
            tok = tok[2:]
        if tok == norm:
            return True
    return False


def _read_sidecar(src_path, suffix, src_mtime_ns):
    sc = src_path.with_name(src_path.name + suffix)
    try:
        st = os.stat(sc)
        # Accept sidecars generated alongside the file (bundle_static preserves mtime via os.utime).
        if st.st_size > 0 and st.st_mtime_ns >= src_mtime_ns - 1_000_000_000:
            return sc.read_bytes()
    except OSError:
        pass
    return None


def get_asset(path, ctype):
    """Return (raw, etag, gz_bytes_or_None, br_bytes_or_None) cached by (abs_path, mtime_ns, size)."""
    p = Path(path)
    abs_p = os.path.abspath(str(p))
    st = os.stat(abs_p)
    sig = (st.st_mtime_ns, st.st_size)
    with _CACHE_LOCK:
        hit = _CACHE.get(abs_p)
        if hit is not None and hit[0] == sig[0] and hit[1] == sig[1]:
            return hit[2], hit[3], hit[4], hit[5]

    raw = p.read_bytes()
    etag = '"' + hashlib.sha256(raw).hexdigest()[:16] + '"'
    gz_b = None
    br_b = None
    if _is_compressible(ctype) and len(raw) >= 512:
        br_sc = _read_sidecar(p, '.br', st.st_mtime_ns)
        if br_sc is not None and len(br_sc) < len(raw):
            br_b = br_sc
        gz_sc = _read_sidecar(p, '.gz', st.st_mtime_ns)
        if gz_sc is not None and len(gz_sc) < len(raw):
            gz_b = gz_sc
        else:
            cand = gzip.compress(raw, compresslevel=6, mtime=0)
            if len(cand) < len(raw):
                gz_b = cand

    with _CACHE_LOCK:
        if len(_CACHE) >= _MAX_ENTRIES:
            oldest = next(iter(_CACHE), None)
            if oldest is not None:
                _CACHE.pop(oldest, None)
        _CACHE[abs_p] = (sig[0], sig[1], raw, etag, gz_b, br_b)
    return raw, etag, gz_b, br_b


def clear_cache():
    with _CACHE_LOCK:
        _CACHE.clear()


def _pick_encoding(accept_encoding, raw, gz_b, br_b):
    ae = (accept_encoding or '').lower()
    if br_b is not None and 'br' in ae:
        return br_b, 'br'
    if gz_b is not None and 'gzip' in ae:
        return gz_b, 'gzip'
    return raw, None


def serve_file(h, path, ctype, cache_control, *, extra_hdr=None, csp_header=''):
    """Serve a static file from memory cache with .br/.gz negotiation, ETag, Vary, and 304 Not Modified."""
    try:
        raw, etag, gz_b, br_b = get_asset(path, ctype)
    except OSError:
        return False

    st_ev = getattr(h.server, '_stopping', None)
    if st_ev is not None and st_ev.is_set():
        h.close_connection = True

    base_hdrs = {
        'Cache-Control': cache_control,
        'ETag': etag,
        'Vary': 'Accept-Encoding',
        'X-Content-Type-Options': 'nosniff',
        'Referrer-Policy': 'no-referrer',
        'X-Frame-Options': 'DENY',
    }
    if csp_header:
        base_hdrs['Content-Security-Policy'] = csp_header
    if extra_hdr:
        base_hdrs.update(extra_hdr)

    if _etag_matches(h.headers.get('If-None-Match'), etag):
        try:
            h.send_response(304)
            if h.close_connection:
                h.send_header('Connection', 'close')
            for k, v in base_hdrs.items():
                h.send_header(k, v)
            h.end_headers()
        except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError):
            h.close_connection = True
        return True

    body, enc = _pick_encoding(h.headers.get('Accept-Encoding', ''), raw, gz_b, br_b)
    try:
        h.send_response(200)
        h.send_header('Content-Type', ctype)
        h.send_header('Content-Length', str(len(body)))
        if enc:
            h.send_header('Content-Encoding', enc)
        if h.close_connection:
            h.send_header('Connection', 'close')
        for k, v in base_hdrs.items():
            h.send_header(k, v)
        h.end_headers()
        if h.command != 'HEAD':
            h.wfile.write(body)
    except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError):
        h.close_connection = True
    return True


def serve_route(h, p, qver, root, csp_header=''):
    """Match and serve any static route (HTML, JS/CSS modules, icons, worker downloads); return True if handled."""
    if h.command not in ('GET', 'HEAD'):
        return False
    if p in _STATIC_NAMES:
        name = 'index.html' if p in ('/', '/index.html') else ('admin.html' if p in ('/admin', '/admin.html') else ('voice.html' if p in ('/voice', '/voice.html') else p[1:]))
        cc = 'no-cache' if name in ('index.html', 'admin.html', 'voice.html', 'sw.js') else ('public, max-age=31536000, immutable' if qver else 'public, max-age=3600')
        return serve_file(h, root / name, _STATIC_CTYPES[name.split('.')[-1]], cc, csp_header=csp_header)
    if p in ('/favicon.ico', '/apple-touch-icon.png', '/apple-touch-icon-precomposed.png'):
        return serve_file(h, root / 'logo.png', 'image/png', 'public, max-age=86400', csp_header=csp_header)
    if p in ('/admin/', '/voice/'):
        h.send(302, b'', 'text/plain; charset=utf-8', {'Location': '../' + p.strip('/')})
        return True
    if p in ('/colab-worker.py', '/colab-worker.ipynb', '/colab-worker-bf16.ipynb'):
        return serve_file(h, root / p[1:], 'application/octet-stream', 'no-store', extra_hdr={'Content-Disposition': 'attachment; filename="' + p[1:] + '"'}, csp_header=csp_header)
    asset_m = _ASSET_RE.fullmatch(p)
    if asset_m and asset_m[1] == asset_m[3]:
        asset_path = root / asset_m[1] / f'{asset_m[2]}.{asset_m[3]}'
        if asset_path.is_file():
            cc = 'public, max-age=31536000, immutable' if qver else 'public, max-age=3600'
            ctype = 'application/javascript; charset=utf-8' if asset_m[3] == 'js' else 'text/css; charset=utf-8'
            return serve_file(h, asset_path, ctype, cc, csp_header=csp_header)
    return False
