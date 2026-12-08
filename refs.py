"""Reference images for Flow image-to-video, reference-to-video and image-to-image. Private files, 7-day retention, no public URLs."""
import os, re, secrets, shutil, threading, time

MAX = 32 * 1024 * 1024
RETENTION_DAYS = 7
MIN_FREE_BYTES = 5 * 1024 ** 3
MAX_DIR_BYTES = 2 * 1024 ** 3
EVICT_TRIGGER_BYTES = int(MAX_DIR_BYTES * 0.9)
EVICT_TARGET_BYTES = int(MAX_DIR_BYTES * 0.5)
SIGNATURES = {b'\x89PNG\r\n\x1a\n': 'png', b'\xff\xd8\xff': 'jpg'}
_KNOWN_EXTS = ('png', 'jpg', 'jpeg', 'webp')
_RID_RE = re.compile(r'^[a-f0-9]{32}$')

_DIR_LOCK = threading.Lock()
_DIR_STATE = {}  # abs_folder -> [approx_bytes, last_scan_mono]
_SCAN_TTL = 300.0


def _scan(folder):
    items = []
    total = 0
    if not folder.is_dir():
        return 0, items
    for entry in os.scandir(folder):
        try:
            if not entry.is_file():
                continue
            st = entry.stat()
        except OSError:
            continue
        total += st.st_size
        items.append((st.st_mtime, st.st_size, folder / entry.name))
    key = os.path.abspath(str(folder))
    with _DIR_LOCK:
        _DIR_STATE[key] = [total, time.monotonic()]
    return total, items


def needs_reclaim(data, incoming=0):
    """O(1) fast check whether DATA/refs likely needs eviction before fetching _active_refs."""
    folder = data / 'refs'
    if not folder.is_dir():
        return False
    try:
        if shutil.disk_usage(folder).free < MIN_FREE_BYTES + incoming:
            return True
    except OSError:
        pass
    key = os.path.abspath(str(folder))
    now_m = time.monotonic()
    with _DIR_LOCK:
        st = _DIR_STATE.get(key)
    if st is None or (now_m - st[1]) >= _SCAN_TTL:
        total, _ = _scan(folder)
        return total + incoming >= EVICT_TRIGGER_BYTES
    return st[0] + incoming >= EVICT_TRIGGER_BYTES


def _bump_dir_bytes(folder, delta):
    key = os.path.abspath(str(folder))
    with _DIR_LOCK:
        st = _DIR_STATE.get(key)
        if st is not None:
            st[0] = max(0, st[0] + delta)


def _reclaim(data, incoming, keep=None):
    """Auto-evict oldest non-active refs once dir hits 90% cap (1.8 GB) or disk free < 5 GB; never reject uploads."""
    folder = data / 'refs'
    if not needs_reclaim(data, incoming):
        return []
    total, items = _scan(folder)
    free = shutil.disk_usage(folder).free
    need_dir = total + incoming >= EVICT_TRIGGER_BYTES
    need_disk = free < MIN_FREE_BYTES + incoming
    if not (need_dir or need_disk):
        return []
    removed = purge(data, days=RETENTION_DAYS, keep=keep)
    total, items = _scan(folder)
    free = shutil.disk_usage(folder).free
    if total + incoming < EVICT_TRIGGER_BYTES and free >= MIN_FREE_BYTES + incoming:
        return removed
    protected = set(keep or ())
    target_dir = min(EVICT_TARGET_BYTES, max(0, MAX_DIR_BYTES - incoming))
    for _, sz, f in sorted(items, key=lambda x: x[0]):
        if total + incoming <= target_dir and free >= MIN_FREE_BYTES + incoming:
            break
        if f.stem in protected:
            continue
        try:
            f.unlink(missing_ok=True)
            total -= sz
            free += sz
            removed.append(f.stem)
        except OSError:
            pass
    key = os.path.abspath(str(folder))
    with _DIR_LOCK:
        _DIR_STATE[key] = [max(0, total), time.monotonic()]
    return removed


def save_bytes(body, data, fail, keep=None):
    if not 0 < len(body) <= MAX:
        fail(413, '参考图需小于 32 MB')
    ext = next((e for sig, e in SIGNATURES.items() if body.startswith(sig)), None)
    if not ext:
        fail(415, '参考图需要 PNG 或 JPEG')
    folder = data / 'refs'
    folder.mkdir(mode=0o700, exist_ok=True)
    _reclaim(data, len(body), keep=keep)
    rid = secrets.token_hex(16)
    with os.fdopen(os.open(folder / f'{rid}.{ext}', os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as f:
        f.write(body)
    _bump_dir_bytes(folder, len(body))
    return {'id': rid, 'bytes': len(body)}


def save(handler, data, fail, keep=None):
    n = int(handler.headers.get('Content-Length') or '0')
    if not 0 < n <= MAX:
        fail(413, '参考图需小于 32 MB')
    return save_bytes(handler.rfile.read(n), data, fail, keep=keep)


def copy_file(source, data, fail, keep=None):
    if not source or not source.is_file():
        fail(404, '原图文件不存在')
    return save_bytes(source.read_bytes(), data, fail, keep=keep)


def path(data, rid):
    """O(1) direct path probe by known ref extensions (eliminates O(N) directory glob scan)."""
    if not isinstance(rid, str) or not _RID_RE.fullmatch(rid):
        return None
    folder = data / 'refs'
    for ext in _KNOWN_EXTS:
        cand = folder / f'{rid}.{ext}'
        if cand.is_file():
            return cand
    return None


def purge(data, days=RETENTION_DAYS, keep=None):
    folder = data / 'refs'
    if not folder.is_dir():
        return []
    cutoff = time.time() - days * 86400
    protected = set(keep or ())
    removed = []
    freed = 0
    for entry in os.scandir(folder):
        stem = os.path.splitext(entry.name)[0]
        if stem in protected:
            continue
        try:
            st = entry.stat()
            if st.st_mtime < cutoff:
                os.unlink(entry.path)
                removed.append(stem)
                freed += st.st_size
        except OSError:
            pass
    if freed:
        _bump_dir_bytes(folder, -freed)
    return removed
