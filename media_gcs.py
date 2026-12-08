"""GCS sync worker, hot-cache eviction, and zero-temp-disk streaming ZIP bundling."""
import concurrent.futures
import hashlib
import re
import struct
import time
import zlib
from pathlib import Path

import db_runtime
import gcs_store
import media_thumbs

_ZIP_FLAGS = 0x0808  # UTF-8 filename (bit 11) + Data Descriptor (bit 3)
_CHUNK_BYTES = 262144


def ensure_local(media_mod, data, r, keys=None):
    is_img = media_mod.image_job(r)
    dst = media_mod.path(data, r['id'], is_img)
    if dst.is_file():
        return dst
    if not gcs_store.enabled(keys):
        return None
    uri = media_mod.gcs_uri(r)
    b, obj = uri if uri else (None, media_mod.media_object(r['id'], is_img))
    if not uri and not media_mod.gcs_ready(data, obj, keys):
        return None
    gcs_store.download_to(obj, dst, bucket=b, keys=keys)
    return dst if dst.is_file() else None


def run_gcs_sync_once(media_mod, data, db, keys=None):
    if not gcs_store.enabled(keys):
        return False
    with db_runtime.ro_ctx(data, db) as c:
        raw_gcs = c.execute(
            "SELECT id,result,state,precision,seconds,media_sha FROM jobs "
            "WHERE state='done' AND media_sha IS NULL AND result LIKE 'gcs://%' ORDER BY created DESC LIMIT 4"
        ).fetchall()
    for r in raw_gcs:
        uri = media_mod.gcs_uri(r)
        if not uri:
            continue
        b, obj = uri
        is_img = media_mod.image_job(r)
        dst = media_mod.path(data, r['id'], is_img)
        try:
            sha = ''
            if not dst.is_file():
                if gcs_store.download_to is getattr(gcs_store, '_ORIG_DOWNLOAD_TO', None):
                    _, sha = gcs_store.download_to_hashed(obj, dst, bucket=b, keys=keys)
                else:
                    gcs_store.download_to(obj, dst, bucket=b, keys=keys)
            n = dst.stat().st_size
            with dst.open('rb') as f:
                if not (media_mod.png_file(f, n) if is_img else media_mod.video_file(f, n)):
                    raise ValueError('Invalid GCS media')
                if not sha:
                    f.seek(0)
                    sha = hashlib.file_digest(f, 'sha256').hexdigest()
            with db() as c:
                c.execute("UPDATE jobs SET media_sha=?,preview_done=0,thumbs_done=0 WHERE id=? AND media_sha IS NULL", (sha, r['id']))
            media_mod._mark_synced(data, obj)
            media_mod.PREVIEW_WAKE.set()
            return True
        except Exception as e:
            dst.unlink(missing_ok=True)
            print('gcs ingest failed job=%s type=%s' % (r['id'], type(e).__name__), flush=True)

    cur_key, next_cur, rows = db_runtime.gcs_unsynced_fetch(data, db, limit=20)
    if not rows:
        db_runtime.gcs_cursor_set(cur_key, '')
        return False
    synced_ids = []
    for r in rows:
        next_cur = r['id']
        if not r['media_sha']:
            continue
        is_img = media_mod.image_job(r)
        items = [(media_mod.path(data, r['id'], is_img), media_mod.media_object(r['id'], is_img), 'image/png' if is_img else 'video/mp4')]
        if not is_img:
            pv = media_mod.preview_path(data, r)
            items.append((pv, 'previews/' + pv.name, 'video/mp4'))
            st = media_mod.strip_path(data, r)
            items.append((st, 'previews/' + st.name, 'image/jpeg'))
        for sz in ('sm', 'lg'):
            for fmt, ctype in (('jpg', 'image/jpeg'), ('webp', 'image/webp'), ('avif', 'image/avif')):
                tb = media_mod.thumb_path(data, r, sz, fmt)
                items.append((tb, 'previews/' + tb.name, ctype))
        pending = [(fp, obj, ctype) for fp, obj, ctype in items if fp.is_file() and not media_mod.gcs_ready(data, obj, keys)]
        if not pending:
            if any(media_mod.gcs_ready(data, obj, keys) for _, obj, _ in items):
                synced_ids.append(r['id'])
            continue

        def _upload_one(item):
            fp, obj, ctype = item
            gcs_store.upload_file(fp, obj, content_type=ctype, keys=keys)
            media_mod._mark_synced(data, obj)
            return obj

        failed_obj = None
        failed_exc = None
        if len(pending) == 1:
            try:
                _upload_one(pending[0])
            except Exception as exc:
                failed_obj, failed_exc = pending[0][1], exc
        else:
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(pending))) as ex:
                futs = {ex.submit(_upload_one, item): item[1] for item in pending}
                for fut in concurrent.futures.as_completed(futs):
                    try:
                        fut.result()
                    except Exception as exc:
                        if failed_exc is None:
                            failed_obj, failed_exc = futs[fut], exc
        if failed_exc is not None:
            db_runtime.gcs_mark_synced(db, synced_ids)
            db_runtime.gcs_cursor_set(cur_key, next_cur)
            print('gcs upload failed obj=%s type=%s' % (failed_obj, type(failed_exc).__name__), flush=True)
            return False
        synced_ids.append(r['id'])
        db_runtime.gcs_mark_synced(db, synced_ids)
        db_runtime.gcs_cursor_set(cur_key, next_cur)
        return True
    db_runtime.gcs_mark_synced(db, synced_ids)
    db_runtime.gcs_cursor_set(cur_key, next_cur if len(rows) == 20 else '')
    return bool(synced_ids) and len(rows) == 20


def evict_local_cache(media_mod, data, db, keys=None, max_bytes=None):
    """Keep local media+previews hot cache bounded when GCS backup is active; evict synced files and regenerable thumb variants."""
    if not gcs_store.enabled(keys):
        return 0
    cap = media_mod.HOT_CACHE_MAX if max_bytes is None else int(max_bytes)
    if cap <= 0:
        return 0
    files = []
    total = 0
    for sub in ('media', 'previews'):
        folder = data / sub
        if not folder.is_dir():
            continue
        for fp in folder.iterdir():
            if not fp.is_file() or fp.name.startswith('.') or fp.name.endswith(('.part', '.failed')):
                continue
            try:
                st = fp.stat()
            except OSError:
                continue
            total += st.st_size
            files.append((max(st.st_atime, st.st_mtime), st.st_size, sub, f'{sub}/{fp.name}', fp))
    if total <= cap:
        return 0
    with db_runtime.ro_ctx(data, db) as c:
        active = {
            hashlib.sha256(r['id'].encode()).hexdigest()
            for r in c.execute(
                "SELECT id FROM jobs WHERE state IN ('planning','queued','running') "
                "OR (state='done' AND (COALESCE(preview_done,0)=0 OR COALESCE(thumbs_done,0)=0))"
            )
        }
    with media_mod._PREVIEW_LOCK:
        active.update(hashlib.sha256(j.encode()).hexdigest() for j in media_mod._PREVIEW_ACTIVE)
    target = int(cap * 0.9)
    evicted = 0
    for _, sz, sub, obj, fp in sorted(files, key=lambda x: x[0]):
        if total <= target:
            break
        is_regen_thumb = (sub == 'previews' and fp.suffix in ('.webp', '.avif'))
        if fp.name[:64] in active or (not is_regen_thumb and not media_mod.gcs_ready(data, obj, keys)):
            continue
        try:
            fp.unlink(missing_ok=True)
            total -= sz
            evicted += 1
        except OSError:
            pass
    if evicted:
        media_thumbs.record_previews_dir_stat(data)
    return evicted


def run_gcs_sync(media_mod, data, db, keys=None):
    last_evict = 0.0
    while True:
        try:
            if gcs_store.enabled(keys) and media_mod.run_gcs_sync_once(data, db, keys=keys):
                continue
            if gcs_store.enabled(keys) and time.monotonic() - last_evict >= 60:
                last_evict = time.monotonic()
                evicted = media_mod.evict_local_cache(data, db, keys=keys)
                if evicted:
                    print('gcs hot-cache evicted=%d' % (evicted,), flush=True)
        except Exception as e:
            print('gcs sync failed:', type(e).__name__, flush=True)
        media_mod.GCS_SYNC_WAKE.wait(12)
        media_mod.GCS_SYNC_WAKE.clear()


def _dos_datetime(ts):
    lt = time.localtime(ts)
    yr = max(1980, min(2107, lt.tm_year))
    dos_time = (lt.tm_hour << 11) | (lt.tm_min << 5) | (lt.tm_sec // 2)
    dos_date = ((yr - 1980) << 9) | (lt.tm_mon << 5) | lt.tm_mday
    return dos_time, dos_date


def zip_stream_size(entries):
    """Exact byte length of a ZIP_STORED archive using 16-byte Data Descriptors."""
    data_sz = sum(30 + len(name_b) + sz + 16 for name_b, _, sz, _, _ in entries)
    cd_sz = sum(46 + len(name_b) for name_b, _, _, _, _ in entries)
    return data_sz + cd_sz + 22


def stream_zip_stored(entries, out_file):
    """Stream a valid ZIP_STORED archive directly to out_file with zero temporary disk copy."""
    cd_parts = []
    offset = 0
    for name_b, fp, sz, dtime, ddate in entries:
        local_hdr = struct.pack(
            '<4sHHHHHIIIHH', b'PK\x03\x04', 20, _ZIP_FLAGS, 0, dtime, ddate, 0, 0, 0, len(name_b), 0
        ) + name_b
        out_file.write(local_hdr)
        crc = 0
        left = sz
        with fp.open('rb') as src:
            while left > 0:
                chunk = src.read(min(_CHUNK_BYTES, left))
                if not chunk:
                    raise OSError(f'Source file truncated while streaming ZIP: {fp.name}')
                crc = zlib.crc32(chunk, crc) & 0xFFFFFFFF
                out_file.write(chunk)
                left -= len(chunk)
        desc = struct.pack('<4sIII', b'PK\x07\x08', crc, sz, sz)
        out_file.write(desc)
        cd_parts.append(
            struct.pack(
                '<4sHHHHHHIIIHHHHHII',
                b'PK\x01\x02', 20, 20, _ZIP_FLAGS, 0, dtime, ddate,
                crc, sz, sz, len(name_b), 0, 0, 0, 0, 0, offset,
            ) + name_b
        )
        offset += len(local_hdr) + sz + len(desc)
    cd_blob = b''.join(cd_parts)
    eocd = struct.pack(
        '<4sHHHHIIH', b'PK\x05\x06', 0, 0, len(entries), len(entries), len(cd_blob), offset, 0
    )
    out_file.write(cd_blob)
    out_file.write(eocd)


def serve_bundle(media_mod, h, jids, tokens, data, db, fail, valid_watch, keys=None):
    clean = []
    for jid in jids:
        jid = (jid or '').strip()
        if re.fullmatch(r'[A-Za-z0-9_-]{1,120}', jid) and jid not in clean:
            clean.append(jid)
    if not clean or len(clean) > 30:
        fail(400, '请选择 1 至 30 个作品打包下载')
    tok_map = dict(zip(jids, tokens)) if tokens else {}
    selected = []
    with db_runtime.ro_ctx(data, db) as c:
        try:
            visitor = h.visitor(c)
            has_session = True
        except Exception:
            visitor = '__none__'
            has_session = False
        placeholders = ','.join('?' for _ in clean)
        by_id = {
            r['id']: r
            for r in c.execute(f'SELECT * FROM jobs WHERE id IN ({placeholders})', tuple(clean)).fetchall()
        }
        for jid in clean:
            r = by_id.get(jid)
            if not r or r['state'] != 'done' or not (media_mod.driveid(r) or media_mod.local(r)) or not media_mod.ready(data, r, keys):
                continue
            allowed = (has_session and (visitor is None or r['visitor'] == visitor)) or valid_watch(jid, tok_map.get(jid, ''))
            if not allowed:
                continue
            selected.append(dict(r))
    if not selected:
        fail(404, '没有可打包下载的已完成作品')
    if not media_mod.BUNDLE_SLOTS.acquire(blocking=False):
        fail(429, '正在打包其他作品，请稍后重试')
    try:
        missing = [r for r in selected if not media_mod.path(data, r['id'], media_mod.image_job(r)).is_file()]
        if len(missing) > 1 and gcs_store.enabled(keys):
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(missing))) as ex:
                list(ex.map(lambda r: media_mod.ensure_local(data, r, keys), missing))
        entries = []
        total = 0
        for ix, r in enumerate(selected, 1):
            fp = media_mod.ensure_local(data, r, keys)
            if not fp or not fp.is_file():
                continue
            st = fp.stat()
            sz = st.st_size
            if total + sz > media_mod.MAX:
                fail(413, '所选文件总大小超过 512 MiB，请分批打包下载')
            total += sz
            name_b = f'{ix:02d}-{media_mod.download_name(r)}'.encode('utf-8')
            dtime, ddate = _dos_datetime(st.st_mtime)
            entries.append((name_b, fp, sz, dtime, ddate))
        if not entries or total == 0:
            fail(404, '成片尚未就绪')
        zip_size = zip_stream_size(entries)
        h.send_response(200)
        h.send_header('Content-Type', 'application/zip')
        h.send_header('Content-Length', str(zip_size))
        h.send_header('Content-Disposition', f'attachment; filename="{media_mod.bundle_name(selected)}"')
        h.send_header('Cache-Control', 'private, no-store')
        h.send_header('X-Content-Type-Options', 'nosniff')
        h.send_header('X-Accel-Buffering', 'no')
        h.end_headers()
        if h.command != 'HEAD':
            try:
                stream_zip_stored(entries, h.wfile)
            except (BrokenPipeError, ConnectionResetError):
                pass
    finally:
        media_mod.BUNDLE_SLOTS.release()
