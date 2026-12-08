"""Single-decode thumbnail generation, fast/slow preview separation, and GCS-eviction guards."""
import os
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path

import db_runtime

_PREV_STAT_LOCK = threading.Lock()
_PREV_DIR_STAT = {}


def thumb_avif_enabled():
    return os.environ.get('H3_THUMB_AVIF') == '1'


def _pillow_webp_ok():
    try:
        from PIL import Image, ImageOps, features
        return bool(Image and ImageOps and features.check('webp'))
    except Exception:
        return False


def _thumb_dims(iw, ih, edge):
    if iw <= 0 or ih <= 0:
        return 2, 2
    scale = min(1.0, edge / float(max(iw, ih)))
    w = max(2, (int(iw * scale) // 2) * 2)
    h = max(2, (int(ih * scale) // 2) * 2)
    return w, h


def _is_image_source(source, is_img):
    return bool(is_img) or source.suffix.lower() in ('.png', '.jpg', '.jpeg', '.webp')


def _previews_dir_stat(data):
    try:
        st = os.stat(data / 'previews')
        return (st.st_mtime_ns, st.st_ctime_ns, st.st_size)
    except OSError:
        return None


def record_previews_dir_stat(data):
    sig = _previews_dir_stat(data)
    with _PREV_STAT_LOCK:
        _PREV_DIR_STAT[str(data)] = sig


def is_evicted_to_gcs(media_mod, data, r, is_img, keys=None):
    if media_mod.path(data, r['id'], is_img).is_file():
        return False
    if media_mod._sync_marker(data, media_mod.media_object(r['id'], is_img)).is_file():
        return True
    if media_mod.gcs_uri(r):
        return True
    if not is_img and media_mod._row_val(r, 'media_sha'):
        pv = media_mod.preview_path(data, r)
        if media_mod._sync_marker(data, 'previews/' + pv.name).is_file():
            return True
    return False


def _save_pil_single(source, tmp, sz, fmt_norm):
    from PIL import Image, ImageOps

    edge = 1080 if sz == 'lg' else 560
    with Image.open(source) as raw:
        im = ImageOps.exif_transpose(raw).convert('RGB')
        tw, th = _thumb_dims(im.width, im.height, edge)
        if (tw, th) != (im.width, im.height):
            im = im.resize((tw, th), Image.Resampling.LANCZOS)
        if fmt_norm == 'webp':
            im.save(tmp, format='WEBP', quality=75 if sz == 'lg' else 64, method=4)
        else:
            im.save(tmp, format='JPEG', quality=85 if sz == 'lg' else 80, optimize=True)
    return tmp.is_file() and tmp.stat().st_size > 0


def _save_pil_batch(media_mod, source, targets):
    from PIL import Image, ImageOps

    written = 0
    pid, tid = os.getpid(), threading.get_ident()
    with Image.open(source) as raw:
        base = ImageOps.exif_transpose(raw).convert('RGB')
        resized = {}
        for sz, fmt, dest in targets:
            if dest.is_file():
                continue
            edge = 1080 if sz == 'lg' else 560
            im = resized.get(sz)
            if im is None:
                tw, th = _thumb_dims(base.width, base.height, edge)
                im = base.resize((tw, th), Image.Resampling.LANCZOS) if (tw, th) != (base.width, base.height) else base
                resized[sz] = im
            tmp = dest.parent / f'.{dest.name}.tmp.{pid}.{tid}'
            try:
                if fmt == 'webp':
                    im.save(tmp, format='WEBP', quality=75 if sz == 'lg' else 64, method=4)
                else:
                    im.save(tmp, format='JPEG', quality=85 if sz == 'lg' else 80, optimize=True)
                if tmp.is_file() and tmp.stat().st_size > 0:
                    media_mod._chmod_group(tmp)
                    os.replace(tmp, dest)
                    written += 1
            finally:
                tmp.unlink(missing_ok=True)
    return written


def _codec_args(sz, fmt):
    if fmt == 'avif':
        return ['-c:v', 'libsvtav1', '-crf', '34' if sz == 'lg' else '36', '-preset', '8', '-still-picture', '1', '-f', 'avif']
    if fmt == 'webp':
        return ['-c:v', 'libwebp', '-quality', '75' if sz == 'lg' else '64', '-compression_level', '4', '-f', 'webp']
    return ['-q:v', '5' if sz == 'lg' else '6', '-f', 'image2', '-vcodec', 'mjpeg']


def _save_ffmpeg_batch(media_mod, source, targets):
    pending = [(sz, fmt, dst) for sz, fmt, dst in targets if not dst.is_file()]
    if not pending:
        return 0
    by_size = {}
    for sz, fmt, dst in pending:
        by_size.setdefault(sz, []).append((fmt, dst))

    maps = []
    if len(by_size) == 1:
        sz, items = next(iter(by_size.items()))
        edge = 1080 if sz == 'lg' else 560
        vf = f"scale='max(2,min(iw,{edge}))':'max(2,min(ih,{edge}))':force_original_aspect_ratio=decrease:force_divisible_by=2"
        if len(items) == 1:
            fg = f'[0:v]{vf}[o0]'
            maps.append(('[o0]', sz, items[0][0], items[0][1]))
        else:
            outs = ''.join(f'[o{i}]' for i in range(len(items)))
            fg = f'[0:v]{vf},split={len(items)}{outs}'
            for i, (fmt, dst) in enumerate(items):
                maps.append((f'[o{i}]', sz, fmt, dst))
    else:
        sz_order = list(by_size.keys())
        parts = [f'[0:v]split={len(sz_order)}' + ''.join(f'[in_{s}]' for s in sz_order)]
        for sz in sz_order:
            items = by_size[sz]
            edge = 1080 if sz == 'lg' else 560
            vf = f"scale='max(2,min(iw,{edge}))':'max(2,min(ih,{edge}))':force_original_aspect_ratio=decrease:force_divisible_by=2"
            if len(items) == 1:
                lbl = f'[o_{sz}_0]'
                parts.append(f'[in_{sz}]{vf}{lbl}')
                maps.append((lbl, sz, items[0][0], items[0][1]))
            else:
                outs = ''.join(f'[o_{sz}_{i}]' for i in range(len(items)))
                parts.append(f'[in_{sz}]{vf},split={len(items)}{outs}')
                for i, (fmt, dst) in enumerate(items):
                    maps.append((f'[o_{sz}_{i}]', sz, fmt, dst))
        fg = ';'.join(parts)

    pid, tid = os.getpid(), threading.get_ident()
    cmd = ['nice', '-n', '10', 'ffmpeg', '-nostdin', '-v', 'error', '-y', '-i', str(source), '-filter_complex', fg]
    tmps = []
    try:
        for lbl, sz, fmt, dst in maps:
            tmp = dst.parent / f'.{dst.name}.tmp.{pid}.{tid}'
            tmps.append((tmp, dst))
            cmd += ['-map', lbl, '-frames:v', '1', *_codec_args(sz, fmt), str(tmp)]
        with media_mod.FFMPEG_SLOTS:
            media_mod.subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=60)
        written = 0
        for tmp, dst in tmps:
            if tmp.is_file() and tmp.stat().st_size > 0:
                media_mod._chmod_group(tmp)
                os.replace(tmp, dst)
                written += 1
        return written
    finally:
        for tmp, _ in tmps:
            tmp.unlink(missing_ok=True)


def _select_video_thumb_source(media_mod, data, r, sizes):
    """Prefer already-transcoded 360p preview for sm video thumbs to avoid re-decoding 1080p/4K originals."""
    if tuple(sizes) == ('sm',):
        pv = media_mod.preview_path(data, r)
        if pv.is_file():
            return pv
    src = media_mod.path(data, r['id'], False)
    if src.is_file():
        return src
    pv = media_mod.preview_path(data, r)
    return pv if pv.is_file() else src


def make_thumb(media_mod, data, r, size='sm', fmt='jpg'):
    sz = 'lg' if size == 'lg' else 'sm'
    edge = 1080 if sz == 'lg' else 560
    fmt_norm = 'avif' if fmt == 'avif' else ('webp' if fmt == 'webp' else 'jpg')
    if fmt_norm == 'avif' and not thumb_avif_enabled():
        return None
    is_img = media_mod.image_job(r)
    if is_img:
        source = media_mod.path(data, r['id'], True)
    else:
        source = _select_video_thumb_source(media_mod, data, r, (sz,))
    if fmt_norm != 'jpg' and not source.is_file():
        jpg_fb = media_mod.thumb_path(data, r, sz, 'jpg')
        if jpg_fb.is_file():
            source = jpg_fb
    dest = media_mod.thumb_path(data, r, sz, fmt_norm)
    if dest.is_file():
        return dest
    if not source.is_file():
        return None
    vf = f"scale='max(2,min(iw,{edge}))':'max(2,min(ih,{edge}))':force_original_aspect_ratio=decrease:force_divisible_by=2"

    def _produce(tmp):
        if fmt_norm in ('jpg', 'webp') and _is_image_source(source, is_img) and _pillow_webp_ok():
            try:
                if _save_pil_single(source, tmp, sz, fmt_norm):
                    return True
            except Exception:
                tmp.unlink(missing_ok=True)
        cmd = ['nice', '-n', '10', 'ffmpeg', '-nostdin', '-v', 'error', '-y', '-i', str(source), '-frames:v', '1', '-vf', vf, *_codec_args(sz, fmt_norm), str(tmp)]
        with media_mod.FFMPEG_SLOTS:
            media_mod.subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=30)
        return tmp.is_file() and tmp.stat().st_size > 0

    try:
        return media_mod._MEDIA_SF.do(f'thumb:{dest.name}', dest, _produce, lock_dir=media_mod._locks_dir(data), mode=0o640)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def make_thumbs_batch(media_mod, data, r, sizes=('sm', 'lg'), include_avif=None):
    """Single-decode batch generator for JPEG + WebP (and optional AVIF when H3_THUMB_AVIF=1)."""
    want_avif = thumb_avif_enabled() if include_avif is None else bool(include_avif)
    is_img = media_mod.image_job(r)
    source = media_mod.path(data, r['id'], True) if is_img else _select_video_thumb_source(media_mod, data, r, sizes)
    if not source.is_file():
        return False

    base_targets = [
        (sz, fmt, media_mod.thumb_path(data, r, sz, fmt))
        for sz in sizes
        for fmt in ('jpg', 'webp')
        if not media_mod.thumb_path(data, r, sz, fmt).is_file()
    ]
    written = 0
    if base_targets:
        used_pil = False
        if _is_image_source(source, is_img) and _pillow_webp_ok():
            try:
                written += _save_pil_batch(media_mod, source, base_targets)
                used_pil = True
            except Exception:
                used_pil = False
        if not used_pil:
            try:
                written += _save_ffmpeg_batch(media_mod, source, base_targets)
            except (OSError, ValueError, subprocess.SubprocessError):
                pass
    if want_avif:
        av_targets = [
            (sz, 'avif', media_mod.thumb_path(data, r, sz, 'avif'))
            for sz in sizes
            if not media_mod.thumb_path(data, r, sz, 'avif').is_file()
        ]
        if av_targets:
            try:
                written += _save_ffmpeg_batch(media_mod, source, av_targets)
            except (OSError, ValueError, subprocess.SubprocessError):
                pass
    return written > 0


def make_strip(media_mod, data, r):
    if media_mod.image_job(r):
        return None
    dest = media_mod.strip_path(data, r)
    if dest.is_file():
        return dest
    pv = media_mod.preview_path(data, r)
    source = pv if pv.is_file() else media_mod.path(data, r['id'], False)
    if not source.is_file():
        return None

    def _produce(tmp):
        try:
            dur = float((media_mod._probe(source, 'format=duration', 'v:0') or ['0'])[0])
        except Exception:
            dur = 0.0
        if dur <= 0:
            dur = float((r['seconds'] if 'seconds' in r.keys() and r['seconds'] else 5))
        if dur >= 12.0:
            vf_kf = "scale=224:126:force_original_aspect_ratio=decrease,pad=224:126:(ow-iw)/2:(oh-ih)/2:color=0x0d110d,tile=3x2"
            try:
                with media_mod.FFMPEG_SLOTS:
                    media_mod.subprocess.run(
                        ['nice', '-n', '10', 'ffmpeg', '-nostdin', '-v', 'error', '-y',
                         '-skip_frame', 'nokey', '-i', str(source),
                         '-frames:v', '1', '-vf', vf_kf, '-q:v', '8', '-f', 'image2', '-vcodec', 'mjpeg', str(tmp)],
                        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=20,
                    )
                if tmp.is_file() and tmp.stat().st_size > 1000:
                    return True
            except (OSError, subprocess.SubprocessError):
                pass
            tmp.unlink(missing_ok=True)
        vf = f"fps={6.0 / max(dur * 0.96, 0.5):.4f},scale=224:126:force_original_aspect_ratio=decrease,pad=224:126:(ow-iw)/2:(oh-ih)/2:color=0x0d110d,tile=3x2"
        with media_mod.FFMPEG_SLOTS:
            media_mod.subprocess.run(
                ['nice', '-n', '10', 'ffmpeg', '-nostdin', '-v', 'error', '-y', '-i', str(source),
                 '-frames:v', '1', '-vf', vf, '-q:v', '8', '-f', 'image2', '-vcodec', 'mjpeg', str(tmp)],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=30,
            )
        return tmp.is_file() and tmp.stat().st_size > 0

    try:
        return media_mod._MEDIA_SF.do(f'strip:{dest.name}', dest, _produce, lock_dir=media_mod._locks_dir(data), mode=0o640)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def make_preview(media_mod, data, r, db=None):
    source = media_mod.path(data, r['id'])
    dest = media_mod.preview_path(data, r)
    if not source.is_file():
        if dest.is_file() or media_mod._sync_marker(data, 'previews/' + dest.name).is_file():
            db_runtime.mark_jobs_media_done(db, preview_ids=[r['id']])
            return False
        if is_evicted_to_gcs(media_mod, data, r, False):
            db_runtime.mark_jobs_media_done(db, preview_ids=[r['id']], thumbs_ids=[r['id']])
            return False
    tmp = None
    thumb_tmps = []
    try:
        if shutil.disk_usage(data).free < 3 * 1024**3 + source.stat().st_size:
            raise OSError('Preview storage low')
        with tempfile.NamedTemporaryFile(dir=dest.parent, suffix='.part', delete=False) as f:
            tmp = Path(f.name)
        scale_pv = (
            "scale=w='if(gte(iw,ih),min(iw,640),min(iw,360))':h='if(gte(iw,ih),min(ih,360),min(ih,640))'"
            ":force_original_aspect_ratio=decrease:force_divisible_by=2,setsar=1"
        )
        sm_targets = [
            (fmt, media_mod.thumb_path(data, r, 'sm', fmt))
            for fmt in ('jpg', 'webp')
            if not media_mod.thumb_path(data, r, 'sm', fmt).is_file()
        ]
        pid, tid = os.getpid(), threading.get_ident()
        pv_enc = [
            '-c:v', 'libx264', '-preset', 'ultrafast', '-crf', '31', '-maxrate', '380k', '-bufsize', '760k',
            '-threads', '2', '-pix_fmt', 'yuv420p', '-force_key_frames', 'expr:gte(t,n_forced*2)',
            '-c:a', 'aac', '-b:a', '48k', '-movflags', '+faststart', '-f', 'mp4', str(tmp),
        ]
        if sm_targets:
            sm_scale = "scale='max(2,min(iw,560))':'max(2,min(ih,560))':force_original_aspect_ratio=decrease:force_divisible_by=2"
            if len(sm_targets) == 1:
                fg = f'[0:v]{scale_pv},split=2[vp][vt];[vt]{sm_scale}[t0]'
                t_maps = [('[t0]', sm_targets[0][0], sm_targets[0][1])]
            else:
                outs = ''.join(f'[t{i}]' for i in range(len(sm_targets)))
                fg = f'[0:v]{scale_pv},split=2[vp][vt];[vt]{sm_scale},split={len(sm_targets)}{outs}'
                t_maps = [(f'[t{i}]', fmt, dst) for i, (fmt, dst) in enumerate(sm_targets)]
            cmd = [
                'nice', '-n', '10', 'ffmpeg', '-nostdin', '-v', 'error', '-y', '-threads', '2', '-i', str(source),
                '-filter_threads', '2', '-filter_complex', fg,
                '-map', '[vp]', '-map', '0:a:0?', '-map_metadata', '-1', *pv_enc,
            ]
            for lbl, fmt, dst in t_maps:
                ttmp = dst.parent / f'.{dst.name}.tmp.{pid}.{tid}'
                thumb_tmps.append((ttmp, dst))
                cmd += ['-map', lbl, '-frames:v', '1', *_codec_args('sm', fmt), str(ttmp)]
        else:
            cmd = [
                'nice', '-n', '10', 'ffmpeg', '-nostdin', '-v', 'error', '-y', '-threads', '2', '-i', str(source),
                '-map', '0:v:0', '-map', '0:a:0?', '-map_metadata', '-1', '-filter_threads', '2', '-vf', scale_pv, *pv_enc,
            ]
        with media_mod.FFMPEG_SLOTS:
            media_mod.subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=900)
        with tmp.open('rb') as f:
            if not media_mod.video_file(f, tmp.stat().st_size):
                raise ValueError('Invalid preview')
        if tmp.stat().st_size >= source.stat().st_size:
            shutil.copyfile(source, tmp)
        with tmp.open('rb') as f:
            os.fsync(f.fileno())
        os.replace(tmp, dest)
        media_mod._chmod_group(dest)
        for ttmp, dst in thumb_tmps:
            if ttmp.is_file() and ttmp.stat().st_size > 0:
                media_mod._chmod_group(ttmp)
                os.replace(ttmp, dst)
        dest.with_suffix('.failed').unlink(missing_ok=True)
        make_thumbs_batch(media_mod, data, r, sizes=('sm',))
        media_mod.make_strip(data, r)
        thumbs_ok = (
            media_mod.thumb_path(data, r, 'sm', 'jpg').is_file()
            and media_mod.thumb_path(data, r, 'sm', 'webp').is_file()
            and media_mod.strip_path(data, r).is_file()
            and (not thumb_avif_enabled() or media_mod.thumb_path(data, r, 'sm', 'avif').is_file())
        )
        db_runtime.mark_jobs_media_done(db, preview_ids=[r['id']], thumbs_ids=[r['id']] if thumbs_ok else None)
        db_runtime.clear_gcs_synced(data, r['id'], db=db)
        media_mod.GCS_SYNC_WAKE.set()
        record_previews_dir_stat(data)
        return True
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        dest.with_suffix('.failed').touch()
        print('preview failed job=%s type=%s' % (r['id'], type(e).__name__), flush=True)
        return False
    finally:
        if tmp:
            tmp.unlink(missing_ok=True)
        for ttmp, _ in thumb_tmps:
            ttmp.unlink(missing_ok=True)


def _video_thumbs_complete(media_mod, data, r):
    fmts = ('jpg', 'webp', 'avif') if thumb_avif_enabled() else ('jpg', 'webp')
    for fmt in fmts:
        tb = media_mod.thumb_path(data, r, 'sm', fmt)
        if not tb.is_file() and not media_mod._sync_marker(data, 'previews/' + tb.name).is_file():
            return False
    st = media_mod.strip_path(data, r)
    return st.is_file() or media_mod._sync_marker(data, 'previews/' + st.name).is_file()


def _image_thumbs_complete(media_mod, data, r):
    fmts = ('jpg', 'webp', 'avif') if thumb_avif_enabled() else ('jpg', 'webp')
    for sz in ('sm', 'lg'):
        for fmt in fmts:
            tb = media_mod.thumb_path(data, r, sz, fmt)
            if not tb.is_file() and not media_mod._sync_marker(data, 'previews/' + tb.name).is_file():
                return False
    return True


def run_thumbs_once(media_mod, data, db):
    """O(1) indexed thumbnail/strip backfill using idx_jobs_thumbs_pending."""
    cursor = None
    for _ in range(16):
        rows = db_runtime.fetch_pending_thumbs(data, db, limit=32, cursor=cursor)
        if not rows:
            return False
        cursor = (rows[-1]['updated'], rows[-1]['rowid'])
        done_ids = []
        for r in rows:
            is_img = media_mod.image_job(r)
            if not is_img:
                pv = media_mod.preview_path(data, r)
                if is_evicted_to_gcs(media_mod, data, r, False) and not pv.is_file():
                    done_ids.append(r['id'])
                    continue
                if not pv.is_file():
                    if media_mod._sync_marker(data, 'previews/' + pv.name).is_file():
                        done_ids.append(r['id'])
                    continue
                if _video_thumbs_complete(media_mod, data, r):
                    done_ids.append(r['id'])
                    continue
                with media_mod._PREVIEW_LOCK:
                    if r['id'] in media_mod._PREVIEW_ACTIVE:
                        continue
                    media_mod._PREVIEW_ACTIVE.add(r['id'])
                try:
                    did = make_thumbs_batch(media_mod, data, r, sizes=('sm',))
                    if not media_mod.strip_path(data, r).is_file() and media_mod.make_strip(data, r) is not None:
                        did = True
                    if _video_thumbs_complete(media_mod, data, r):
                        done_ids.append(r['id'])
                    if did:
                        db_runtime.clear_gcs_synced(data, r['id'], db=db)
                        media_mod.GCS_SYNC_WAKE.set()
                        record_previews_dir_stat(data)
                finally:
                    with media_mod._PREVIEW_LOCK:
                        media_mod._PREVIEW_ACTIVE.discard(r['id'])
                db_runtime.mark_jobs_media_done(db, thumbs_ids=done_ids)
                if did:
                    return True
                done_ids = []
            else:
                if is_evicted_to_gcs(media_mod, data, r, True):
                    done_ids.append(r['id'])
                    continue
                if not media_mod.path(data, r['id'], True).is_file():
                    continue
                if _image_thumbs_complete(media_mod, data, r):
                    done_ids.append(r['id'])
                    continue
                with media_mod._PREVIEW_LOCK:
                    if r['id'] in media_mod._PREVIEW_ACTIVE:
                        continue
                    media_mod._PREVIEW_ACTIVE.add(r['id'])
                try:
                    did = make_thumbs_batch(media_mod, data, r, sizes=('sm', 'lg'))
                    if _image_thumbs_complete(media_mod, data, r):
                        done_ids.append(r['id'])
                    if did:
                        db_runtime.clear_gcs_synced(data, r['id'], db=db)
                        media_mod.GCS_SYNC_WAKE.set()
                        record_previews_dir_stat(data)
                finally:
                    with media_mod._PREVIEW_LOCK:
                        media_mod._PREVIEW_ACTIVE.discard(r['id'])
                db_runtime.mark_jobs_media_done(db, thumbs_ids=done_ids)
                if did:
                    return True
                done_ids = []
        db_runtime.mark_jobs_media_done(db, thumbs_ids=done_ids)
        if len(rows) < 32:
            break
    return False


def _backfill_deleted_local_strip(media_mod, data, db):
    """Only runs if previews/ dir changed externally; repairs missing local strip/poster on recent videos."""
    cur_stat = _previews_dir_stat(data)
    key = str(data)
    with _PREV_STAT_LOCK:
        prev_stat = _PREV_DIR_STAT.get(key)
    if prev_stat is None or cur_stat == prev_stat:
        with _PREV_STAT_LOCK:
            _PREV_DIR_STAT[key] = cur_stat
        return False
    with db_runtime.ro_ctx(data, db) as c:
        rows = c.execute(
            "SELECT id,media_sha,precision,seconds,result,state FROM jobs "
            "WHERE state='done' AND media_sha IS NOT NULL AND COALESCE(precision,'quantized')!='image-bf16' "
            "ORDER BY created DESC LIMIT 16"
        ).fetchall()
    for r in rows:
        if not media_mod.preview_path(data, r).is_file():
            continue
        st = media_mod.strip_path(data, r)
        tb = media_mod.thumb_path(data, r, 'sm', 'jpg')
        need_st = not st.is_file() and not media_mod._sync_marker(data, 'previews/' + st.name).is_file()
        need_tb = not tb.is_file() and not media_mod._sync_marker(data, 'previews/' + tb.name).is_file()
        if not need_st and not need_tb:
            continue
        with media_mod._PREVIEW_LOCK:
            if r['id'] in media_mod._PREVIEW_ACTIVE:
                continue
            media_mod._PREVIEW_ACTIVE.add(r['id'])
        try:
            did = False
            if need_tb and make_thumbs_batch(media_mod, data, r, sizes=('sm',)):
                did = True
            if need_st and media_mod.make_strip(data, r) is not None:
                did = True
            if did:
                db_runtime.clear_gcs_synced(data, r['id'], db=db)
                media_mod.GCS_SYNC_WAKE.set()
                record_previews_dir_stat(data)
                return True
        finally:
            with media_mod._PREVIEW_LOCK:
                media_mod._PREVIEW_ACTIVE.discard(r['id'])
    record_previews_dir_stat(data)
    return False


def run_previews_only_once(media_mod, data, db):
    """Process only pending video 360p previews (plus single-pass sm thumbs) without scanning thumb backfill."""
    cursor = None
    for _ in range(16):
        rows = db_runtime.fetch_pending_previews(data, db, limit=32, cursor=cursor)
        if not rows:
            break
        cursor = (rows[-1]['updated'], rows[-1]['rowid'])
        p_done, t_done = [], []
        for r in rows:
            if media_mod.image_job(r):
                p_done.append(r['id'])
                continue
            dest = media_mod.preview_path(data, r)
            failed = dest.with_suffix('.failed')
            if dest.is_file() or media_mod._sync_marker(data, 'previews/' + dest.name).is_file():
                p_done.append(r['id'])
                continue
            if is_evicted_to_gcs(media_mod, data, r, False):
                p_done.append(r['id'])
                t_done.append(r['id'])
                continue
            if not media_mod.path(data, r['id'], False).is_file():
                continue
            if failed.exists() and media_mod.time.time() - failed.stat().st_mtime < 300:
                continue
            db_runtime.mark_jobs_media_done(db, preview_ids=p_done, thumbs_ids=t_done)
            p_done, t_done = [], []
            with media_mod._PREVIEW_LOCK:
                if r['id'] in media_mod._PREVIEW_ACTIVE:
                    continue
                media_mod._PREVIEW_ACTIVE.add(r['id'])
            try:
                make_preview(media_mod, data, r, db=db)
            finally:
                with media_mod._PREVIEW_LOCK:
                    media_mod._PREVIEW_ACTIVE.discard(r['id'])
            return True
        db_runtime.mark_jobs_media_done(db, preview_ids=p_done, thumbs_ids=t_done)
        if len(rows) < 32:
            break
    return False


def run_preview_once(media_mod, data, db):
    """O(1) indexed preview + thumbnail worker step."""
    if run_previews_only_once(media_mod, data, db):
        return True
    if run_thumbs_once(media_mod, data, db):
        return True
    return _backfill_deleted_local_strip(media_mod, data, db)
