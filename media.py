"""Private MP4 and PNG copies with optional GCS Signed URL offload and ZIP bundling."""
import contextlib, fractions, hashlib, json, os, re, shutil, subprocess, sys, tempfile, threading, time, zipfile, zlib
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
import db_runtime, gcs_store, media_gcs, media_stitch, media_thumbs
MAX = 512 * 1024 * 1024
HOT_CACHE_MAX = int(os.environ.get('H3_LOCAL_CACHE_MAX_BYTES', str(10 * 1024**3)))
SLOTS = threading.BoundedSemaphore(2)
BUNDLE_SLOTS = threading.BoundedSemaphore(2)
FFMPEG_SLOTS = threading.BoundedSemaphore(max(1, int(os.environ.get('H3_FFMPEG_SLOTS', '4'))))
_MEDIA_SF = db_runtime.SingleFlight()
PREVIEW_WAKE = threading.Event()
GCS_SYNC_WAKE = threading.Event()
_PREVIEW_LOCK = threading.Lock()
_PREVIEW_ACTIVE = set()

# Re-export stitch constants for backwards compatibility (Contract C)
FPS = media_stitch.FPS
EDGE_FADE = media_stitch.EDGE_FADE
SEAM_BLEND = media_stitch.SEAM_BLEND
JUMP_MIN = media_stitch.JUMP_MIN
JUMP_RATIO = media_stitch.JUMP_RATIO
_BRIEF_STOP = frozenset({
    'a', 'an', 'the', 'in', 'on', 'at', 'of', 'to', 'for', 'with', 'by', 'from', 'into', 'onto', 'through', 'across', 'over', 'under',
    'around', 'near', 'inside', 'outside', 'this', 'that', 'these', 'those', 'is', 'are', 'was', 'were', 'be', 'being', 'been',
    'has', 'have', 'had', 'it', 'its', 'their', 'his', 'her', 'there', 'here', 'as', 'while', 'when', 'where', 'then', 'and', 'or',
    'but', 'about', 'very', 'just', 'more', 'most', 'some', 'such', 'make', 'create', 'generate', 'video', 'image', 'picture',
    'photo', 'clip', 'film',
})
_PROMPT_STOP = _BRIEF_STOP | frozenset({
    'shot', 'shots', 'scene', 'scenes', 'frame', 'frames', 'camera', 'photograph', 'photography', 'view', 'angle', 'lens',
    'closeup', 'close', 'wide', 'medium', 'full', 'extreme', 'slow', 'slowly', 'motion', 'cinematic', 'commercial', 'detailed',
    'realistic', 'hyperrealistic', 'photorealistic', 'high', 'resolution', 'quality', 'style', 'lighting', 'light', 'lit',
    'softly', 'gently', 'smoothly', 'subtly', 'begins', 'begin', 'opens', 'open', 'opening', 'starts', 'start', 'starting',
    'shows', 'show', 'showing', 'featuring', 'feature', 'captures', 'capture', 'capturing', 'depicts', 'depict', 'depicting',
    'presents', 'present', 'presenting', 'reveals', 'reveal', 'revealing', 'visible', 'appears', 'appear', 'appearing',
    'moving', 'move', 'pans', 'pan', 'panning', 'tilts', 'tilt', 'tilting', 'tracks', 'track', 'tracking', 'zooms', 'zoom',
    'zooming', 'pushes', 'push', 'pushing', 'pulls', 'pull', 'pulling', 'follows', 'follow', 'following', 'focus', 'focusing',
    'focused', 'foreground', 'background', 'center', 'centered', 'left', 'right', 'top', 'bottom', 'second', 'seconds', 'sec',
    'secs', 'target', 'fully', 'referenced', 'portrait', 'landscape', 'vertical', 'horizontal', 'aspect', 'ratio', '4k', '8k',
    'uhd', 'hd', '24fps', '30fps', 'warm', 'soft', 'diffused', 'dimly', 'illuminates', 'fills', 'serene', 'atmospheric',
    'dramatic', 'subtle', 'vibrant', 'stunning', 'beautiful', 'ultra', 'rich', 'crisp', 'sharp', 'natural', 'setting',
    'atmosphere', 'mood', 'tone', 'palette', 'composition', 'viewpoint', 'establishing', 'handheld', 'steady', 'tracking',
})

def _row_val(r, key, default=''):
    if r is None:
        return default
    if isinstance(r, dict):
        return r.get(key, default)
    return r[key] if key in r.keys() else default

def sanitize_slug(raw, max_words=3, max_len=24):
    if not isinstance(raw, str):
        return ''
    tokens = re.findall(r'[a-z0-9]+', raw.lower())
    out = []
    seen = set()
    for tok in tokens:
        if tok in seen or (len(tok) == 1 and not tok.isdigit()):
            continue
        if len(tok) > 14:
            tok = tok[:14]
        cand = '-'.join([*out, tok])
        if len(cand) > max_len:
            if not out:
                out.append(tok[:max_len])
            break
        out.append(tok)
        seen.add(tok)
        if len(out) >= max_words:
            break
    slug = '-'.join(out).strip('-')
    return slug if re.search(r'[a-z]', slug) else ''

def _extract_words(text, stop, max_words=3, max_len=24):
    tokens = re.findall(r'[a-z0-9]+', text.lower())
    picked = []
    seen = set()
    for tok in tokens:
        if tok in stop or tok in seen:
            continue
        if len(tok) == 1:
            continue
        if tok.isdigit() and not picked:
            continue
        if len(tok) > 14:
            tok = tok[:14]
        cand = '-'.join([*picked, tok])
        if len(cand) > max_len:
            if not picked:
                picked.append(tok[:max_len])
            break
        picked.append(tok)
        seen.add(tok)
        if len(picked) >= max_words:
            break
    slug = '-'.join(picked).strip('-')
    return slug if re.search(r'[a-z]', slug) else ''

def _clean_brief(r):
    txt = str(_row_val(r, 'brief') or _row_val(r, 'prompt') or '').strip()
    if not txt:
        return ''
    txt = re.split(r'接下来发生[：:]', txt)[-1]
    txt = re.split(r'本次修改[^：:]{0,12}[：:]', txt)[-1]
    return txt.strip()

def _clean_h3_visual(text):
    s = str(text or '').strip()
    if not s:
        return ''
    s = re.sub(r'^For the target video,\s*at 0\.00 seconds into the target video,\s*<Picture 1>\s*\(from \[Shot 1\]\)\s*is fully referenced\.\s*', '', s, flags=re.I)
    s = re.split(r'(?i)\b(?:overall_soundscape|non_diegetic_music)\s*:', s, maxsplit=1)[0]
    s = re.sub(r'(?i)integrated_multimodal_description\s*:\s*', '', s)
    s = re.sub(r'\[(?:Shot|Cut)\s*\d*\]', '', s, flags=re.I)
    s = re.sub(r'<(?:Image|Picture|Video|Audio)\s*\d+>', '', s, flags=re.I)
    s = re.sub(r'(?i)\bat\s+\d+(?:\.\d+)?\s*(?:s|sec|seconds?)\b[,:\s]*', '', s)
    s = re.sub(r'(?i)\b\d+(?:\.\d+)?\s*[-–]\s*\d+(?:\.\d+)?\s*(?:s|sec|seconds?)\s*:?', '', s)
    s = re.sub(r'["“][^"”\n]{1,60}["”]', lambda m: m.group(0) if re.search(r'[A-Za-z]{2,}', m.group(0)) else ' ', s)
    return s.strip()

def english_brief_slug(r):
    txt = _clean_brief(r)
    if not txt:
        return ''
    latin = len(re.findall(r'[A-Za-z]', txt))
    cjk = len(re.findall(r'[\u4e00-\u9fff]', txt))
    if latin < 6 or latin < cjk * 2:
        return ''
    slug = _extract_words(txt, _BRIEF_STOP) or sanitize_slug(txt)
    if cjk > 0 and len(slug.split('-')) < 2:
        return ''
    return slug

def topic_slug(r):
    explicit = sanitize_slug(str(_row_val(r, 'slug') or ''))
    if explicit:
        return explicit
    brief_slug = english_brief_slug(r)
    if brief_slug:
        return brief_slug
    raw_shots = _row_val(r, 'shots')
    shots = []
    if isinstance(raw_shots, list):
        shots = raw_shots
    elif isinstance(raw_shots, str) and raw_shots.strip():
        try:
            parsed = json.loads(raw_shots)
            if isinstance(parsed, list):
                shots = parsed
        except Exception:
            pass
    for sh in shots:
        if not isinstance(sh, dict):
            continue
        vis = _clean_h3_visual(sh.get('h3_prompt') or '')
        latin = len(re.findall(r'[A-Za-z]', vis))
        cjk = len(re.findall(r'[\u4e00-\u9fff]', vis))
        if latin >= 12 and latin > cjk * 2:
            slug = _extract_words(vis, _PROMPT_STOP) or _extract_words(vis, _BRIEF_STOP)
            if slug:
                return slug
    txt = _clean_brief(r)
    kw = _extract_words(txt, _BRIEF_STOP, max_words=3, max_len=24)
    if kw and any(len(p) >= 3 and re.search(r'[a-z]', p) for p in kw.split('-')) and len(kw.split('-')) >= 2:
        return kw
    return ''

def needs_llm_slug(r):
    if sanitize_slug(str(_row_val(r, 'slug') or '')):
        return False
    if english_brief_slug(r):
        return False
    txt = _clean_brief(r)
    return bool(txt and len(re.findall(r'[\u4e00-\u9fff]', txt)) >= 2)

def download_name(r):
    jid = str(_row_val(r, 'id') or 'media')
    short_id = re.sub(r'[^A-Za-z0-9_-]', '', jid)[:4] or 'file'
    ext = '.png' if image_job(r) else '.mp4'
    slug = topic_slug(r)
    return f'{slug}{ext}' if slug else f'frame-{short_id}{ext}'

def bundle_name(rows):
    slugs = {s for r in rows if (s := topic_slug(r))}
    if len(slugs) == 1:
        one = next(iter(slugs))[:24].strip('-')
        if one:
            return f'{one}.zip'
    return 'frame-bundle.zip'

def _locks_dir(data):
    d = data / '.locks'
    d.mkdir(mode=0o700, exist_ok=True)
    return d

def initialize(data):
    directory = data / 'media'
    directory.mkdir(mode=0o700, exist_ok=True)
    (data / 'previews').mkdir(mode=0o700, exist_ok=True)
    (data / 'gcs-synced').mkdir(mode=0o700, exist_ok=True)
    (data / '.locks').mkdir(mode=0o700, exist_ok=True)
    for tmp in [*directory.glob('put-*.part'), *(data / 'previews').glob('*.part')]:
        if tmp.stat().st_mtime < time.time() - 3600:
            tmp.unlink(missing_ok=True)

def driveid(r):
    m = re.fullmatch(r'https://drive\.google\.com/file/d/([A-Za-z0-9_-]{10,160})/view(?:\?usp=(?:sharing|drive_link))?', r['result'] or '')
    return m.group(1) if m and r['state'] == 'done' else None

def gcs_uri(r):
    return gcs_store.parse_uri(_row_val(r, 'result')) if r and _row_val(r, 'state') == 'done' else None

def local(r):
    return ('renderer' in r.keys() and r['renderer'] in ('flow', 'refine_gpu') and r['state'] == 'done') or bool(gcs_uri(r))

def image_job(r):
    return 'precision' in r.keys() and r['precision'] == 'image-bf16'

def path(data, id, image=False):
    return data / 'media' / (hashlib.sha256(id.encode()).hexdigest() + ('.png' if image else '.mp4'))

def media_object(jid, image=False):
    return 'media/' + hashlib.sha256(jid.encode()).hexdigest() + ('.png' if image else '.mp4')

def _sync_marker(data, obj):
    return data / 'gcs-synced' / (hashlib.sha256(obj.encode()).hexdigest() + '.ok')

def gcs_ready(data, obj, keys=None):
    return gcs_store.enabled(keys) and _sync_marker(data, obj).is_file()

def _mark_synced(data, obj):
    d = data / 'gcs-synced'
    d.mkdir(mode=0o700, exist_ok=True)
    _sync_marker(data, obj).write_text(obj + '\n')
_FS_CACHE = {}
_FS_CACHE_LOCK = threading.Lock()

def _dir_files(directory):
    try:
        st = os.stat(directory)
    except OSError:
        return None
    now_ns = time.time_ns()
    if now_ns - st.st_mtime_ns < 50_000_000:
        return None
    key = (str(directory), st.st_mtime_ns, st.st_ctime_ns, st.st_size)
    with _FS_CACHE_LOCK:
        hit = _FS_CACHE.get(key)
        if hit is not None:
            return hit
    try:
        names = frozenset(os.listdir(directory))
    except OSError:
        return None
    with _FS_CACHE_LOCK:
        if len(_FS_CACHE) >= 8:
            _FS_CACHE.clear()
        _FS_CACHE[key] = names
    return names

def _file_exists_fast(p):
    names = _dir_files(p.parent)
    return (p.name in names) if names is not None else p.is_file()

def ready(data, r, keys=None):
    if not r['media_sha']:
        return bool(gcs_store.enabled(keys) and gcs_uri(r))
    return _file_exists_fast(path(data, r['id'], image_job(r))) or gcs_ready(data, media_object(r['id'], image_job(r)), keys) or bool(gcs_store.enabled(keys) and gcs_uri(r))

def preview_path(data, r):
    return data / 'previews' / (hashlib.sha256(r['id'].encode()).hexdigest() + '-' + r['media_sha'] + '-v2.mp4')

def thumb_path(data, r, size='sm', fmt='jpg'):
    sz = 'lg' if size == 'lg' else 'sm'
    ext = 'avif' if fmt == 'avif' else ('webp' if fmt == 'webp' else 'jpg')
    return data / 'previews' / (hashlib.sha256(r['id'].encode()).hexdigest() + '-' + r['media_sha'] + '-thumb-' + sz + '.' + ext)

def strip_path(data, r):
    return data / 'previews' / (hashlib.sha256(r['id'].encode()).hexdigest() + '-' + r['media_sha'] + '-strip-v1.jpg')

def _cache_hdr(ver, sha, fallback):
    return 'private, max-age=31536000, immutable' if (ver and sha and (ver == sha or ver == sha[:12])) else fallback

def preview_status(data, r, keys=None):
    if ('precision' in r.keys() and r['precision'] == 'image-bf16') or not ready(data, r, keys):
        return None
    if not r['media_sha']:
        return 'pending'
    p = preview_path(data, r)
    obj = 'previews/' + p.name
    return 'ready' if (_file_exists_fast(p) or gcs_ready(data, obj, keys)) else 'failed' if _file_exists_fast(p.with_suffix('.failed')) else 'pending'

def make_strip(data, r):
    return media_thumbs.make_strip(sys.modules[__name__], data, r)

def thumb_avif_enabled():
    return media_thumbs.thumb_avif_enabled()

def make_thumb(data, r, size='sm', fmt='jpg'):
    return media_thumbs.make_thumb(sys.modules[__name__], data, r, size=size, fmt=fmt)

def make_thumbs_batch(data, r, sizes=('sm', 'lg'), include_avif=None):
    return media_thumbs.make_thumbs_batch(sys.modules[__name__], data, r, sizes=sizes, include_avif=include_avif)

def make_preview(data, r, db=None):
    return media_thumbs.make_preview(sys.modules[__name__], data, r, db=db)

def run_thumbs_once(data, db):
    return media_thumbs.run_thumbs_once(sys.modules[__name__], data, db)

def run_previews_only_once(data, db):
    return media_thumbs.run_previews_only_once(sys.modules[__name__], data, db)

def run_preview_once(data, db):
    return media_thumbs.run_preview_once(sys.modules[__name__], data, db)

def _chmod_group(p):
    try:
        os.chmod(p, 0o640)
    except OSError:
        pass

def signal_preview_wake(data):
    PREVIEW_WAKE.set()
    try:
        lf = _locks_dir(data) / 'preview.wake'
        lf.write_text(str(time.time_ns()) + '\n')
    except OSError:
        pass
    try:
        wf = data / 'previews' / '.wake'
        if wf.is_file():
            # Update in-place without unlinking/recreating so previews/ dir mtime stays untouched.
            with wf.open('r+b') as f:
                f.seek(0)
                f.write((str(time.time_ns()) + '\n').encode('ascii'))
                f.truncate()
        else:
            wf.parent.mkdir(mode=0o710, exist_ok=True)
            wf.write_text(str(time.time_ns()) + '\n')
    except OSError:
        pass

def _wait_preview_wake(data, last_wake_ns):
    lf = data / '.locks' / 'preview.wake'
    wf = data / 'previews' / '.wake'
    last_sweep = time.monotonic()
    while True:
        if PREVIEW_WAKE.wait(0.5):
            PREVIEW_WAKE.clear()
            return last_wake_ns
        w_ns = 0
        for cand in (lf, wf):
            try:
                st_ns = cand.stat().st_mtime_ns
                if st_ns > w_ns:
                    w_ns = st_ns
            except OSError:
                pass
        if w_ns and w_ns != last_wake_ns:
            return w_ns
        if time.monotonic() - last_sweep >= 10.0:
            return last_wake_ns

def run_previews(data, db):
    last_wake_ns = 0
    while True:
        try:
            if run_preview_once(data, db):
                continue
        except Exception as e:
            print('preview queue failed:', type(e).__name__, flush=True)
        last_wake_ns = _wait_preview_wake(data, last_wake_ns)

def run_thumbs(data, db):
    """Dedicated fast-lane thumbnail worker preventing video transcodes from starving thumbnails."""
    last_wake_ns = 0
    while True:
        try:
            if run_thumbs_once(data, db):
                continue
        except Exception as e:
            print('thumbs queue failed:', type(e).__name__, flush=True)
        last_wake_ns = _wait_preview_wake(data, last_wake_ns)

def pending(c, data):
    return [{'id': r['id'], 'seconds': r['seconds'], 'drive_id': driveid(r)} for r in c.execute("SELECT id,seconds,result,state,media_sha,precision FROM jobs WHERE state='done' AND COALESCE(precision,'quantized')!='image-bf16' ORDER BY created DESC") if driveid(r) and not ready(data, r)][:80]

def boxes(f, start, end):
    pos = start
    count = 0
    while pos + 8 <= end:
        count += 1
        if count > 50000:
            raise ValueError()
        f.seek(pos)
        h = f.read(8)
        size = int.from_bytes(h[:4], 'big')
        kind = h[4:8]
        off = 8
        if size == 1:
            size = int.from_bytes(f.read(8), 'big')
            off = 16
        if not size:
            size = end - pos
        if size < off or pos + size > end:
            raise ValueError()
        yield kind, pos + off, pos + size
        pos += size
    if pos != end:
        raise ValueError()

def video_file(f, n):
    try:
        top = list(boxes(f, 0, n))
        if not top or top[0][0] != b'ftyp' or not any(k == b'mdat' and z - a > 0 for k, a, z in top):
            return False
        for k, a, z in top:
            if k != b'moov':
                continue
            for k2, b, y in boxes(f, a, z):
                if k2 != b'trak':
                    continue
                for k3, c, x in boxes(f, b, y):
                    if k3 != b'mdia':
                        continue
                    for k4, d, w in boxes(f, c, x):
                        if k4 == b'hdlr' and w - d >= 12:
                            f.seek(d + 8)
                            if f.read(4) == b'vide':
                                return True
    except (ValueError, OSError):
        pass
    return False

def png_file(f, n):
    try:
        f.seek(0)
        if f.read(8) != b'\x89PNG\r\n\x1a\n':
            return False
        pos = 8
        seen = False
        count = 0
        while pos + 12 <= n:
            size = int.from_bytes(f.read(4), 'big')
            kind = f.read(4)
            count += 1
            if count > 10000 or size > 32 * 1024 * 1024 or pos + size + 12 > n:
                return False
            body = f.read(size)
            crc = int.from_bytes(f.read(4), 'big')
            pos += size + 12
            if zlib.crc32(kind + body) != crc:
                return False
            if count == 1:
                if kind != b'IHDR' or size != 13:
                    return False
                w, h = int.from_bytes(body[:4], 'big'), int.from_bytes(body[4:8], 'big')
                if not 0 < w <= 8192 or not 0 < h <= 8192 or w * h > 33_554_432:
                    return False
            if kind == b'IDAT' and size:
                seen = True
            if kind == b'IEND':
                return size == 0 and pos == n and seen
    except (OSError, ValueError):
        pass
    return False

def put(h, jid, data, db, worker, fail):
    worker({'worker_id': h.headers.get('X-H3-Worker-ID'), 'gpu': h.headers.get('X-H3-GPU')})
    ids = parse_qs(urlsplit(h.path).query).get('drive_id', [])
    if len(ids) != 1:
        fail(400, '缺少对应的 Drive 文件标识')
    if h.headers.get('Transfer-Encoding') or not h.headers.get('Content-Length', '').isdigit():
        fail(411, '需要文件大小')
    n = int(h.headers['Content-Length'])
    if n <= 0 or n > MAX:
        fail(413, 'MP4 大小须在 512 MiB 内')
    want = h.headers.get('X-Content-SHA256', '').lower()
    if want and not re.fullmatch(r'[0-9a-f]{64}', want):
        fail(400, '文件摘要格式有误')
    with db() as c:
        row = c.execute('SELECT * FROM jobs WHERE id=?', (jid,)).fetchone()
        if row is None or driveid(row) != ids[0]:
            fail(409, '成片与任务记录不匹配')
        is_image = image_job(row)
    if h.headers.get('Content-Type', '').split(';')[0] != ('image/png' if is_image else 'video/mp4'):
        fail(415, '文件类型与任务不匹配')
    if is_image and n > 32 * 1024 * 1024:
        fail(413, '图片大小须在 32 MiB 内')
    if not SLOTS.acquire(blocking=False):
        fail(429, '正在同步其他视频，请稍后重试')
    tmp = None
    try:
        if shutil.disk_usage(data).free < 3 * 1024**3 + n:
            fail(507, '预览存储不足，请使用 Drive 原片')
        left = n
        calc = hashlib.sha256()
        with tempfile.NamedTemporaryFile('w+b', prefix='put-', suffix='.part', dir=data / 'media', delete=False) as f:
            tmp = Path(f.name)
            h.connection.settimeout(90)
            while left:
                chunk = h.rfile.read(min(262144, left))
                if not chunk:
                    fail(400, '上传不完整')
                calc.update(chunk)
                f.write(chunk)
                left -= len(chunk)
            got = calc.hexdigest()
            if want and got != want:
                fail(422, '文件摘要校验失败')
            f.flush()
            if not (png_file(f, n) if is_image else video_file(f, n)):
                fail(422, '文件校验失败')
            os.fsync(f.fileno())
        with db() as c:
            row = c.execute('SELECT * FROM jobs WHERE id=?', (jid,)).fetchone()
            if not row or driveid(row) != ids[0]:
                fail(409, '任务记录已改变')
            if ready(data, row):
                if row['media_sha'] != got:
                    fail(409, '这个任务已经同步了不同内容，请保留 Drive 原件')
            else:
                dst_put = path(data, jid, is_image)
                os.replace(tmp, dst_put)
                _chmod_group(dst_put)
                c.execute('UPDATE jobs SET media_sha=?,gcs_synced_at=NULL,preview_done=0,thumbs_done=0 WHERE id=?', (got, jid))
                PREVIEW_WAKE.set()
                GCS_SYNC_WAKE.set()
        return h.send(200, {'ok': True, 'bytes': n, 'sha256': got})
    finally:
        if tmp:
            tmp.unlink(missing_ok=True)
        SLOTS.release()

def _etag_match(header, etag):
    if not header:
        return False
    norm = etag[2:] if etag.startswith('W/') else etag
    for item in header.split(','):
        tok = item.strip()
        if tok == '*':
            return True
        if tok.startswith('W/'):
            tok = tok[2:]
        if tok == norm:
            return True
    return False

def _redirect_gcs(h, obj, bucket=None, keys=None, download_name=None, cc='private, max-age=300'):
    method = 'HEAD' if h.command == 'HEAD' else 'GET'
    disp = f'attachment; filename="{download_name}"' if download_name else None
    url = gcs_store.sign_url(obj, method=method, expires=3600, disposition=disp, bucket=bucket, keys=keys)
    h.send_response(302)
    h.send_header('Location', url)
    h.send_header('Content-Length', '0')
    h.send_header('Cache-Control', cc)
    h.send_header('X-Content-Type-Options', 'nosniff')
    h.end_headers()

def _serve_gcs(h, obj, bucket=None, keys=None, download_name=None, cc='private, max-age=300'):
    """Serve a GCS-only object without exposing storage.googleapis.com to domestic browsers."""
    if h.headers.get('X-H3-Accel-GCS') == '1':
        method = 'HEAD' if h.command == 'HEAD' else 'GET'
        disp = f'attachment; filename="{download_name}"' if download_name else None
        url = gcs_store.sign_url(obj, method=method, expires=3600, disposition=disp, bucket=bucket, keys=keys)
        u = urlsplit(url)
        h.send_response(200)
        h.send_header('X-Accel-Redirect', f'/_gcs_internal{u.path}?{u.query}')
        h.send_header('Content-Length', '0')
        h.send_header('Cache-Control', cc)
        h.send_header('X-Content-Type-Options', 'nosniff')
        h.send_header('Cross-Origin-Resource-Policy', 'same-origin')
        h.end_headers()
        return True
    if os.environ.get('H3_GCS_REDIRECT') == '1':
        _redirect_gcs(h, obj, bucket=bucket, keys=keys, download_name=download_name, cc=cc)
        return True
    return False

def _serve_local_accel(h, data, target, ctype, etag, cc, download_name=None, vary=None):
    if h.headers.get('X-H3-Accel-Local') != '1':
        return False
    try:
        rp = target.resolve()
        rel = rp.relative_to(data.resolve()).as_posix()
    except Exception:
        return False
    if not rel.startswith(('media/', 'previews/')) or '..' in rel or not re.fullmatch(r'(?:media|previews)/[A-Za-z0-9._-]+', rel):
        return False
    try:
        st = rp.stat()
        if not (st.st_mode & 0o040):
            os.chmod(rp, 0o640)
            st = rp.stat()
        if not (st.st_mode & 0o040) or st.st_gid != rp.parent.stat().st_gid:
            return False
    except OSError:
        return False
    h.send_response(200)
    h.send_header('X-Accel-Redirect', '/_h3_local/' + rel)
    h.send_header('Content-Type', ctype)
    h.send_header('ETag', etag)
    h.send_header('Cache-Control', cc)
    if vary:
        h.send_header('Vary', vary)
    h.send_header('Accept-Ranges', 'bytes')
    h.send_header('X-Content-Type-Options', 'nosniff')
    h.send_header('Cross-Origin-Resource-Policy', 'same-origin')
    if download_name:
        h.send_header('Content-Disposition', f'attachment; filename="{download_name}"')
    h.send_header('Content-Length', '0')
    h.end_headers()
    return True

def serve(h, jid, data, db, fail, watch_ok=False, preview=False, download=False, ver='', keys=None):
    with db_runtime.ro_ctx(data, db) as c:
        visitor = None if watch_ok else h.visitor(c)
        r = c.execute('SELECT * FROM jobs WHERE id=?', (jid,)).fetchone()
        if not r or (visitor and r['visitor'] != visitor) or not (driveid(r) or local(r)) or not ready(data, r, keys):
            fail(404, '此成片尚未同步站内预览')
        etag = '"' + (r['media_sha'] or r['id']) + '"'
    is_img = image_job(r)
    target = path(data, jid, is_img)
    cc = 'private, no-store'
    if preview:
        if preview_status(data, r, keys) != 'ready':
            fail(409, '预览版准备中，高清原片可下载')
        target = preview_path(data, r)
        etag = '"' + r['media_sha'] + '-preview-v2"'
        cc = _cache_hdr(ver, r['media_sha'], 'private, no-cache')
        if not h.headers.get('Range') and _etag_match(h.headers.get('If-None-Match'), etag):
            h.send_response(304)
            h.send_header('ETag', etag)
            h.send_header('Accept-Ranges', 'bytes')
            h.send_header('Cache-Control', cc)
            h.end_headers()
            return
        if not target.is_file() and gcs_store.enabled(keys):
            pv_obj = 'previews/' + target.name
            if gcs_ready(data, pv_obj, keys):
                if _serve_gcs(h, pv_obj, keys=keys, cc=cc):
                    return
                gcs_store.download_to(pv_obj, target, keys=keys)
    elif not target.is_file() and gcs_store.enabled(keys):
        uri = gcs_uri(r)
        b, obj = uri if uri else (None, media_object(jid, is_img))
        if uri or gcs_ready(data, obj, keys):
            dl_name = download_name(r) if download else None
            if _serve_gcs(h, obj, bucket=b, keys=keys, download_name=dl_name, cc=cc):
                return
            gcs_store.download_to(obj, target, bucket=b, keys=keys)
    ctype = 'image/png' if is_img else 'video/mp4'
    dl_name = download_name(r) if download else None
    if _serve_local_accel(h, data, target, ctype, etag, cc, download_name=dl_name):
        return
    with open(target, 'rb') as f:
        size = os.fstat(f.fileno()).st_size
        first, last = 0, size - 1
        partial = False
        ifr = h.headers.get('If-Range')
        raw = h.headers.get('Range') if (not ifr or _etag_match(ifr, etag)) else None
        if raw:
            m = re.fullmatch(r'bytes=(\d{0,18})-(\d{0,18})', raw)
            if m and any(m.groups()):
                a, b = m.groups()
                if a:
                    first = int(a)
                    last = min(last, int(b)) if b else last
                elif b:
                    first = max(0, size - int(b))
            if not m or not any(m.groups()) or first > last or first >= size:
                return h.send(416, {'error': '无效的字节区间'}, hdr={'Content-Range': f'bytes */{size}', 'Accept-Ranges': 'bytes'})
            partial = True
        h.send_response(206 if partial else 200)
        h.send_header('Content-Type', ctype)
        h.send_header('Accept-Ranges', 'bytes')
        h.send_header('Content-Length', str(last - first + 1))
        h.send_header('ETag', etag)
        h.send_header('Cache-Control', cc)
        h.send_header('X-Content-Type-Options', 'nosniff')
        h.send_header('Cross-Origin-Resource-Policy', 'same-origin')
        if download:
            h.send_header('Content-Disposition', f'attachment; filename="{download_name(r)}"')
        if partial:
            h.send_header('Content-Range', f'bytes {first}-{last}/{size}')
        h.end_headers()
        if h.command == 'HEAD':
            return
        f.seek(first)
        left = last - first + 1
        try:
            while left:
                chunk = f.read(min(left, 262144))
                if not chunk:
                    break
                h.wfile.write(chunk)
                left -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass

def serve_thumb(h, jid, data, db, fail, watch_ok=False, size='sm', ver='', keys=None):
    sz = 'lg' if size == 'lg' else 'sm'
    acc = (h.headers.get('Accept') or '').lower()
    want_avif = 'image/avif' in acc
    want_webp = 'image/webp' in acc
    inm = h.headers.get('If-None-Match')
    with db_runtime.ro_ctx(data, db) as c:
        visitor = None if watch_ok else h.visitor(c)
        r = c.execute('SELECT * FROM jobs WHERE id=?', (jid,)).fetchone()
        if not r or (visitor and r['visitor'] != visitor) or not (driveid(r) or local(r)) or not ready(data, r, keys) or not r['media_sha']:
            fail(404, '缩略图尚未就绪')
        cc = _cache_hdr(ver, r['media_sha'], 'private, max-age=86400')
    target = None
    ctype = 'image/jpeg'
    etag = '"' + r['media_sha'] + '-thumb-' + sz + '"'
    created = False
    if want_avif:
        av = thumb_path(data, r, sz, 'avif')
        if _file_exists_fast(av):
            target = av
            ctype = 'image/avif'
            etag = '"' + r['media_sha'] + '-thumb-' + sz + '-avif"'
        elif thumb_avif_enabled():
            PREVIEW_WAKE.set()
            cc = 'private, max-age=60'
    # Fast-path 304 before touching WebP/JPEG generation or disk reads.
    if target is not None and _etag_match(inm, etag):
        h.send_response(304)
        h.send_header('ETag', etag)
        h.send_header('Cache-Control', cc)
        h.send_header('Vary', 'Accept')
        h.end_headers()
        return
    if target is None and want_webp:
        wp_etag = '"' + r['media_sha'] + '-thumb-' + sz + '-webp"'
        wp_p = thumb_path(data, r, sz, 'webp')
        if _etag_match(inm, wp_etag) and (_file_exists_fast(wp_p) or gcs_ready(data, 'previews/' + wp_p.name, keys)):
            h.send_response(304)
            h.send_header('ETag', wp_etag)
            h.send_header('Cache-Control', cc)
            h.send_header('Vary', 'Accept')
            h.end_headers()
            return
        if _file_exists_fast(wp_p):
            wp = wp_p
        else:
            wp = make_thumb(data, r, sz, 'webp')
            if wp is not None:
                created = True
        if wp is None and gcs_store.enabled(keys):
            wp_obj = 'previews/' + wp_p.name
            if gcs_ready(data, wp_obj, keys):
                if _serve_gcs(h, wp_obj, keys=keys, cc=cc):
                    return
                gcs_store.download_to(wp_obj, wp_p, keys=keys)
                wp = wp_p if wp_p.is_file() else None
        if wp is not None and wp.is_file():
            target = wp
            ctype = 'image/webp'
            etag = wp_etag
    if _etag_match(inm, etag):
        h.send_response(304)
        h.send_header('ETag', etag)
        h.send_header('Cache-Control', cc)
        h.send_header('Vary', 'Accept')
        h.end_headers()
        return
    if target is None:
        target = thumb_path(data, r, sz, 'jpg')
        if not _file_exists_fast(target) and gcs_store.enabled(keys):
            tb_obj = 'previews/' + target.name
            if gcs_ready(data, tb_obj, keys):
                if _serve_gcs(h, tb_obj, keys=keys, cc=cc):
                    return
                gcs_store.download_to(tb_obj, target, keys=keys)
        if not target.is_file():
            target = make_thumb(data, r, sz, 'jpg')
            if target is not None:
                created = True
                if gcs_store.enabled(keys):
                    db_runtime.clear_gcs_synced(data, jid)
        if target is None:
            if image_job(r):
                target = path(data, jid, True)
                ctype = 'image/png'
            else:
                fail(404, '封面尚未就绪')
    if created and gcs_store.enabled(keys):
        GCS_SYNC_WAKE.set()
    if _serve_local_accel(h, data, target, ctype, etag, cc, vary='Accept'):
        return
    blob = target.read_bytes()
    h.send_response(200)
    h.send_header('Content-Type', ctype)
    h.send_header('Content-Length', str(len(blob)))
    h.send_header('ETag', etag)
    h.send_header('Cache-Control', cc)
    h.send_header('Vary', 'Accept')
    h.send_header('X-Content-Type-Options', 'nosniff')
    h.send_header('Cross-Origin-Resource-Policy', 'same-origin')
    h.end_headers()
    if h.command != 'HEAD':
        try:
            h.wfile.write(blob)
        except (BrokenPipeError, ConnectionResetError):
            pass

def serve_strip(h, jid, data, db, fail, watch_ok=False, ver='', keys=None):
    with db_runtime.ro_ctx(data, db) as c:
        visitor = None if watch_ok else h.visitor(c)
        r = c.execute('SELECT * FROM jobs WHERE id=?', (jid,)).fetchone()
        if not r or (visitor and r['visitor'] != visitor) or not (driveid(r) or local(r)) or not ready(data, r, keys) or not r['media_sha'] or image_job(r):
            fail(404, '关键帧速览尚未就绪')
        etag = '"' + r['media_sha'] + '-strip-v1"'
        cc = _cache_hdr(ver, r['media_sha'], 'private, max-age=86400')
    if _etag_match(h.headers.get('If-None-Match'), etag):
        h.send_response(304)
        h.send_header('ETag', etag)
        h.send_header('Cache-Control', cc)
        h.end_headers()
        return
    target = strip_path(data, r)
    created = False
    if not target.is_file() and gcs_store.enabled(keys):
        st_obj = 'previews/' + target.name
        if gcs_ready(data, st_obj, keys):
            if _serve_gcs(h, st_obj, keys=keys, cc=cc):
                return
            gcs_store.download_to(st_obj, target, keys=keys)
    if not target.is_file():
        target = make_strip(data, r)
        if target is not None:
            created = True
            if gcs_store.enabled(keys):
                db_runtime.clear_gcs_synced(data, jid)
    if target is None:
        fail(404, '关键帧速览尚未就绪')
    if created and gcs_store.enabled(keys):
        GCS_SYNC_WAKE.set()
    if _serve_local_accel(h, data, target, 'image/jpeg', etag, cc):
        return
    blob = target.read_bytes()
    h.send_response(200)
    h.send_header('Content-Type', 'image/jpeg')
    h.send_header('Content-Length', str(len(blob)))
    h.send_header('ETag', etag)
    h.send_header('Cache-Control', cc)
    h.send_header('X-Content-Type-Options', 'nosniff')
    h.send_header('Cross-Origin-Resource-Policy', 'same-origin')
    h.end_headers()
    if h.command != 'HEAD':
        try:
            h.wfile.write(blob)
        except (BrokenPipeError, ConnectionResetError):
            pass

# ---- Re-exports from media_gcs and media_stitch (Contract C) ----
def ensure_local(data, r, keys=None):
    return media_gcs.ensure_local(sys.modules[__name__], data, r, keys=keys)

def run_gcs_sync_once(data, db, keys=None):
    return media_gcs.run_gcs_sync_once(sys.modules[__name__], data, db, keys=keys)

def evict_local_cache(data, db, keys=None, max_bytes=None):
    return media_gcs.evict_local_cache(sys.modules[__name__], data, db, keys=keys, max_bytes=max_bytes)

def run_gcs_sync(data, db, keys=None):
    return media_gcs.run_gcs_sync(sys.modules[__name__], data, db, keys=keys)

def serve_bundle(h, jids, tokens, data, db, fail, valid_watch, keys=None):
    return media_gcs.serve_bundle(sys.modules[__name__], h, jids, tokens, data, db, fail, valid_watch, keys=keys)

def _probe(path, entries, stream):
    return media_stitch._probe(sys.modules[__name__], path, entries, stream)

def _parse_rate(raw):
    return media_stitch._parse_rate(raw)

def _stream_sig(p):
    return media_stitch._stream_sig(sys.modules[__name__], p)

def probe_sigs_parallel(clips):
    return media_stitch.probe_sigs_parallel(sys.modules[__name__], clips)

def _try_stitch_copy(clips, dest):
    return media_stitch._try_stitch_copy(sys.modules[__name__], clips, dest)

def stitch(clips, dest, continued):
    return media_stitch.stitch(sys.modules[__name__], clips, dest, continued)

def _frames(path, start, n, size=(64, 36)):
    return media_stitch._frames(sys.modules[__name__], path, start, n, size=size)

def _diff(a, b):
    return media_stitch._diff(a, b)

def extract_last_frame(mp4_path):
    return media_stitch.extract_last_frame(sys.modules[__name__], mp4_path)

def extract_frame_at(mp4_path, at_sec=None):
    return media_stitch.extract_frame_at(sys.modules[__name__], mp4_path, at_sec=at_sec)

def stitch_lossless(clips, dest, crossfade=False):
    return media_stitch.stitch_lossless(sys.modules[__name__], clips, dest, crossfade=crossfade)

def join_report(path, times):
    return media_stitch.join_report(sys.modules[__name__], path, times)
