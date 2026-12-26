"""Async cloud Pipeline 1 video packaging proxy for Feimu (instant submit + background syncer + public isolation)."""
import concurrent.futures
import http.client
import json
import os
import re
import secrets
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import db_runtime
import gcs_store
import media

MAX_IP_PACKAGER = int(os.environ.get('H3_MAX_IP_PACKAGER', '60'))
MAX_VISITOR_ACTIVE = int(os.environ.get('H3_MAX_VISITOR_PACKAGER_ACTIVE', '6'))
RETENTION_DAYS = int(os.environ.get('H3_PACKAGER_RETENTION_DAYS', '30'))
DEFAULT_RENDER_BUCKET = ''
PACK_ID_RE = re.compile(r'^pk-[a-f0-9]{16}$')
JOB_ID_RE = re.compile(r'^[A-Za-z0-9_-]{4,120}$')

VOICES = [
    {'id': 'auto', 'zh': 'AI 自动匹配声线', 'en': 'AI Auto Voice'},
    {'id': 'cmn-CN-Chirp3-HD-Aoede', 'zh': 'Aoede · 女声温润自然', 'en': 'Aoede · Warm Female'},
    {'id': 'cmn-CN-Chirp3-HD-Leda', 'zh': 'Leda · 女声清亮知性', 'en': 'Leda · Clear Female'},
    {'id': 'cmn-CN-Chirp3-HD-Despina', 'zh': 'Despina · 女声柔缓叙事', 'en': 'Despina · Soft Narrative'},
    {'id': 'cmn-CN-Chirp3-HD-Charon', 'zh': 'Charon · 男声沉稳质感', 'en': 'Charon · Deep Male'},
    {'id': 'cmn-CN-Chirp3-HD-Fenrir', 'zh': 'Fenrir · 男声叙事磁性', 'en': 'Fenrir · Resonant Male'},
    {'id': 'cmn-CN-Chirp3-HD-Achird', 'zh': 'Achird · 男声轻快现代', 'en': 'Achird · Modern Male'},
]
STYLES = [
    {'id': 'auto', 'zh': 'AI 自动', 'en': 'AI Auto'},
    {'id': 'noir-gold', 'zh': '黑金暗房', 'en': 'Noir Gold'},
    {'id': 'editorial-light', 'zh': '极简杂志', 'en': 'Editorial'},
    {'id': 'pop-vivid', 'zh': '活力轻快', 'en': 'Pop Vivid'},
]
VALID_VOICE_IDS = {v['id'] for v in VOICES}
VALID_STYLE_IDS = {s['id'] for s in STYLES}
VALID_ASPECTS = {'auto', 'landscape', 'portrait', 'square'}

SYNC_WAKE = threading.Event()
_DISPATCH_POOL = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix='pkg-dispatch')
_SYNC_POOL = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix='pkg-sync')
_SVC_LOCAL = threading.local()
_SVC_CONN_IDLE = 45.0


def _ro_ctx(data, db):
    if data is not None:
        return db_runtime.ro_ctx(data, db)
    mod = sys.modules.get(getattr(db, '__module__', ''))
    mod_data = getattr(mod, 'DATA', None) if mod is not None else None
    if mod_data is not None and (getattr(mod, '_orig_db', None) is db or getattr(mod, 'db', None) is db):
        return db_runtime.ro_ctx(mod_data, db)
    return db()


def setup(c):
    c.executescript("""
    CREATE TABLE IF NOT EXISTS pack_jobs(
        id TEXT PRIMARY KEY,
        visitor TEXT,
        source_job_id TEXT NOT NULL,
        outro_job_id TEXT,
        title TEXT,
        voice TEXT,
        four_k INTEGER NOT NULL DEFAULT 0,
        save_to_drive INTEGER NOT NULL DEFAULT 0,
        state TEXT NOT NULL,
        stage TEXT,
        stage_label TEXT,
        progress INTEGER NOT NULL DEFAULT 0,
        duration REAL,
        size_bytes INTEGER,
        drive_link TEXT,
        error TEXT,
        created INTEGER NOT NULL,
        updated INTEGER NOT NULL
    );
    CREATE INDEX IF NOT EXISTS pack_jobs_owner ON pack_jobs(visitor, created DESC);
    CREATE INDEX IF NOT EXISTS pack_jobs_source ON pack_jobs(source_job_id, created DESC);
    CREATE INDEX IF NOT EXISTS pack_jobs_created ON pack_jobs(created DESC);
    CREATE INDEX IF NOT EXISTS pack_jobs_active ON pack_jobs(created DESC) WHERE state IN ('queued','running');
    """)
    cols = {r[1] for r in c.execute('PRAGMA table_info(pack_jobs)')}
    for col, typ in (
        ('remote_id', 'TEXT'),
        ('style', 'TEXT'),
        ('aspect', 'TEXT'),
        ('bilingual', 'INTEGER NOT NULL DEFAULT 0'),
        ('bgm', 'TEXT'),
        ('extra_job_ids', 'TEXT'),
        ('script', 'TEXT'),
    ):
        if col not in cols:
            c.execute(f'ALTER TABLE pack_jobs ADD COLUMN {col} {typ}')


def _read_cfg(keys, env_name, file_name):
    val = os.environ.get(env_name, '').strip()
    if val:
        return val
    p = Path(keys) / file_name
    if p.is_file():
        return p.read_text(encoding='utf-8').strip()
    return ''


def service_url(keys):
    return _read_cfg(keys, 'H3_PACKAGER_URL', 'packager-url').rstrip('/')


def service_token(keys):
    return _read_cfg(keys, 'H3_PACKAGER_TOKEN', 'packager-token')


def render_bucket(keys):
    return _read_cfg(keys, 'H3_PACKAGER_BUCKET', 'packager-bucket') or DEFAULT_RENDER_BUCKET


def _accel_gcs_video(h, remote_pack_id, local_id, keys, download):
    """Serve packaged MP4 directly from GCS via nginx X-Accel-Redirect (bypasses Cloud Run 32 MiB limit)."""
    if h.headers.get('X-H3-Accel-GCS') != '1' or not gcs_store.enabled(keys):
        return False
    rb = render_bucket(keys)
    if not rb:
        return False
    obj = f'renders/{remote_pack_id}/final.mp4'
    method = 'HEAD' if h.command == 'HEAD' else 'GET'
    disp = f'attachment; filename="feimu-{local_id}.mp4"' if download else None
    url = gcs_store.sign_url(obj, method=method, expires=3600, disposition=disp, bucket=rb, keys=keys)
    u = urllib.parse.urlsplit(url)
    h.send_response(200)
    h.send_header('X-Accel-Redirect', f'/_gcs_internal{u.path}?{u.query}')
    h.send_header('Content-Length', '0')
    h.send_header('Cache-Control', 'private, max-age=3600')
    h.send_header('X-Content-Type-Options', 'nosniff')
    h.send_header('Cross-Origin-Resource-Policy', 'same-origin')
    h.end_headers()
    return True


def enabled(keys):
    url = service_url(keys)
    tok = service_token(keys)
    return bool(url.startswith(('https://', 'http://')) and tok)


def _get_svc_conn(scheme, host, port, timeout):
    conns = getattr(_SVC_LOCAL, 'conns', None)
    if conns is None:
        conns = {}
        _SVC_LOCAL.conns = conns
    key = (scheme, host, port)
    item = conns.pop(key, None)
    now_m = time.monotonic()
    if item is not None:
        conn, used_m = item
        if now_m - used_m <= _SVC_CONN_IDLE and conn.sock is not None:
            conn.timeout = timeout
            try:
                conn.sock.settimeout(timeout)
                return conn, True
            except OSError:
                pass
        try:
            conn.close()
        except Exception:
            pass
    cls = http.client.HTTPSConnection if scheme == 'https' else http.client.HTTPConnection
    return cls(host, port, timeout=timeout), False


def _put_svc_conn(scheme, host, port, conn, reusable):
    if not reusable:
        try:
            conn.close()
        except Exception:
            pass
        return
    conns = getattr(_SVC_LOCAL, 'conns', None)
    if conns is None:
        conns = {}
        _SVC_LOCAL.conns = conns
    if len(conns) >= 8:
        old_k = next(iter(conns))
        old_c, _ = conns.pop(old_k)
        try:
            old_c.close()
        except Exception:
            pass
    conns[(scheme, host, port)] = (conn, time.monotonic())


def _svc_json(keys, method, path, payload=None, timeout=35):
    base = service_url(keys)
    tok = service_token(keys)
    if not base or not tok:
        raise RuntimeError('云端精包装服务暂未启用')
    parsed = urllib.parse.urlsplit(base)
    scheme = parsed.scheme or 'https'
    host = parsed.hostname
    port = parsed.port or (443 if scheme == 'https' else 80)
    full_path = parsed.path.rstrip('/') + path
    data = json.dumps(payload, ensure_ascii=False).encode('utf-8') if payload is not None else None
    hdrs = {'Authorization': f'Bearer {tok}', 'Connection': 'keep-alive'}
    if data is not None:
        hdrs['Content-Type'] = 'application/json'
        hdrs['Content-Length'] = str(len(data))
    for attempt in range(2):
        conn, reused = _get_svc_conn(scheme, host, port, timeout)
        keep = False
        try:
            conn.request(method, full_path, body=data, headers=hdrs)
            resp = conn.getresponse()
            raw_bytes = resp.read()
            keep = not resp.will_close
            status = resp.status
            raw = raw_bytes.decode('utf-8', errors='replace')
            if 200 <= status < 300:
                return status, json.loads(raw)
            try:
                obj = json.loads(raw)
            except Exception:
                obj = {'error': _human_error(raw or f'HTTP {status}')}
            return status, obj
        except (http.client.HTTPException, OSError):
            keep = False
            if reused and attempt == 0:
                continue
            raise
        finally:
            _put_svc_conn(scheme, host, port, conn, keep)


def _resolve_media_url(r, data, keys, watch_token_fn, origin, prefix):
    is_img = media.image_job(r)
    if gcs_store.enabled(keys):
        uri = media.gcs_uri(r)
        if uri:
            b, obj = uri
            return gcs_store.sign_url(obj, method='GET', expires=3600, bucket=b, keys=keys)
        obj = media.media_object(r['id'], is_img)
        if not media.gcs_ready(data, obj, keys):
            fp = media.path(data, r['id'], is_img)
            if not fp.is_file():
                return ''
            ctype = 'image/png' if is_img else 'video/mp4'
            gcs_store.upload_file(fp, obj, content_type=ctype, keys=keys)
            media._mark_synced(data, obj)
        return gcs_store.sign_url(obj, method='GET', expires=3600, keys=keys)
    if origin.startswith('https://'):
        tok = watch_token_fn(r['id'])
        return f'{origin}{prefix}/api/media/{r["id"]}?token={tok}'
    return ''


def _clean_text(v, limit):
    return v.strip()[:limit] if isinstance(v, str) else ''


def _human_error(raw):
    s = str(raw or '').strip()
    if not s:
        return ''
    if re.search(r'Render queue wait timeout', s, re.I):
        return '云端渲染排队超时，请稍后重试'
    if re.search(r'timeout|timed?\s*out|deadline|超时', s, re.I):
        return '云端渲染超时，请重试'
    if re.search(r'\b429\b|rate exceeded|too many|quota|resource_exhausted|繁忙', s, re.I):
        return '云端渲染通道繁忙，请稍后重试'
    if re.search(r'exceeds\s+\d+\s*MB|413|too large|体积过大|上限', s, re.I):
        return '素材体积超过上限，请压缩后重试'
    if re.search(r'\b404\b|not found|nosuchkey|不存在|已过期', s, re.I):
        return '源素材不存在或已过期，请重新选择'
    if re.search(r'\b401\b|\b403\b|unauthoriz|forbidden|permission_denied|鉴权', s, re.I):
        return '云端通道鉴权异常，请稍后重试'
    if re.search(r'worker launch failed|启动失败', s, re.I):
        return '云端渲染任务启动失败，请稍后重试'
    if re.search(r'HyperFrames|workflow|HTTP\s*\d{3}|[{}\[\]<>]|Traceback|Error:|Exception', s, re.I):
        return '云端精包装未完成，请重试'
    cjk = len(re.findall(r'[\u4e00-\u9fff]', s))
    eng = len(re.findall(r'\b[A-Za-z]{3,}\b', s))
    if cjk >= 4 and eng <= 1 and len(s) <= 80:
        return s
    return '云端精包装未完成，请重试'


def _col(r, name, default=None):
    return r[name] if name in r.keys() else default


def _remote_key(r):
    rid = _col(r, 'remote_id')
    if rid:
        return rid
    return '' if r['stage'] == 'dispatching' else r['id']


def _row_out(r, is_admin=False):
    extras = []
    raw_ex = _col(r, 'extra_job_ids')
    if raw_ex:
        try:
            parsed = json.loads(raw_ex)
            if isinstance(parsed, list):
                extras = [str(x) for x in parsed]
        except Exception:
            pass
    return {
        'id': r['id'],
        'source_job_id': r['source_job_id'],
        'extra_job_ids': extras,
        'outro_job_id': r['outro_job_id'] or '',
        'title': r['title'] or '',
        'script': _col(r, 'script') or '',
        'voice': r['voice'] or 'auto',
        'style': _col(r, 'style') or 'auto',
        'aspect': _col(r, 'aspect') or 'auto',
        'bilingual': bool(_col(r, 'bilingual', 0)),
        'bgm': _col(r, 'bgm') or 'auto',
        'four_k': bool(r['four_k']),
        'save_to_drive': bool(r['save_to_drive']) if is_admin else False,
        'status': r['state'],
        'stage': r['stage'] or r['state'],
        'stage_label': r['stage_label'] or '',
        'progress': int(r['progress'] or 0),
        'duration': r['duration'],
        'size_bytes': r['size_bytes'],
        'drive_link': (r['drive_link'] or '') if is_admin else '',
        'error': _human_error(r['error']) if r['error'] else '',
        'created': r['created'],
        'updated': r['updated'],
        'media_url': f'api/packager/media/{r["id"]}' if r['state'] == 'done' else '',
        'download_url': f'api/packager/media/{r["id"]}?download=1' if r['state'] == 'done' else '',
    }


def _apply_remote_update(c, local_id, save_to_drive, remote):
    st = str(remote.get('status') or '')
    if st not in ('queued', 'running', 'done', 'failed'):
        return
    stage = str(remote.get('stage') or st)[:40]
    label = str(remote.get('stage_label') or '')[:120]
    prog = max(0, min(100, int(remote.get('progress') or 0)))
    title = _clean_text(remote.get('title'), 60)
    voice = _clean_text(remote.get('voice'), 80)
    style = _clean_text(remote.get('style'), 32)
    aspect = _clean_text(remote.get('aspect'), 24)
    script = _clean_text(remote.get('script'), 600)
    dur = remote.get('duration')
    sz = remote.get('size_bytes')
    dlink = str(remote.get('drive_link') or '')[:400] if save_to_drive else ''
    err = _human_error(remote.get('error'))[:200] if remote.get('error') else ''
    t = int(time.time())
    c.execute(
        """UPDATE pack_jobs SET
           state=?, stage=?, stage_label=?, progress=?,
           title=CASE WHEN ?!='' THEN ? ELSE title END,
           voice=CASE WHEN ?!='' THEN ? ELSE voice END,
           style=CASE WHEN ?!='' THEN ? ELSE style END,
           aspect=CASE WHEN ?!='' THEN ? ELSE aspect END,
           script=CASE WHEN ?!='' THEN ? ELSE script END,
           duration=COALESCE(?, duration),
           size_bytes=COALESCE(?, size_bytes),
           drive_link=CASE WHEN ?!='' THEN ? ELSE drive_link END,
           error=CASE WHEN ?!='' THEN ? ELSE error END,
           updated=?
           WHERE id=?""",
        (
            st, stage, label, prog,
            title, title, voice, voice, style, style, aspect, aspect, script, script,
            dur, sz, dlink, dlink, err, err, t, local_id,
        ),
    )


def sync_active_once(db, keys, data=None):
    """Poll active pack jobs in parallel WITHOUT holding the SQLite lock during HTTP I/O."""
    if not enabled(keys):
        return False
    now_ts = int(time.time())
    with _ro_ctx(data, db) as c:
        rows = c.execute(
            "SELECT id, remote_id, save_to_drive, state, stage, updated FROM pack_jobs WHERE state IN ('queued','running') ORDER BY created DESC LIMIT 64"
        ).fetchall()
    if not rows:
        return False

    to_poll = []
    stale_dispatch = []
    for r in rows:
        rkey = _remote_key(r)
        if not rkey:
            if now_ts - (r['updated'] or now_ts) > 240:
                stale_dispatch.append(r['id'])
        else:
            to_poll.append((r['id'], rkey, bool(r['save_to_drive'])))

    results = []
    if to_poll:
        def _fetch(item):
            lid, rkey, sdrive = item
            try:
                code, resp = _svc_json(keys, 'GET', f'/api/pack/{rkey}', timeout=12)
                if code == 200 and isinstance(resp, dict):
                    return (lid, sdrive, resp)
            except Exception:
                pass
            return None

        for res in _SYNC_POOL.map(_fetch, to_poll):
            if res:
                results.append(res)

    if results or stale_dispatch:
        with db() as c:
            for lid, sdrive, resp in results:
                _apply_remote_update(c, lid, sdrive, resp)
                vrow = c.execute('SELECT visitor FROM pack_jobs WHERE id=?', (lid,)).fetchone()
                db_runtime.mark_write_hint('pack_update', lid, (vrow['visitor'] if vrow and vrow['visitor'] else '__owner__'))
            for lid in stale_dispatch:
                c.execute(
                    "UPDATE pack_jobs SET state='failed',stage='failed',stage_label='后台调度超时',error='云端调度超时，请重试',updated=? WHERE id=? AND remote_id IS NULL",
                    (now_ts, lid),
                )
                vrow = c.execute('SELECT visitor FROM pack_jobs WHERE id=?', (lid,)).fetchone()
                db_runtime.mark_write_hint('pack_update', lid, (vrow['visitor'] if vrow and vrow['visitor'] else '__owner__'))
    return True


def run_sync_loop(db, keys, data=None):
    """Lightweight daemon syncing active pack jobs every 4s; sleeps silently when idle."""
    while True:
        had_active = False
        try:
            had_active = sync_active_once(db, keys, data=data)
        except Exception as e:
            print('packager sync failed:', type(e).__name__, flush=True)
        SYNC_WAKE.wait(4.0 if had_active else 60.0)
        SYNC_WAKE.clear()


def _build_brief(src_dict, extra_dicts, angle_ctx):
    parts = []
    if isinstance(angle_ctx, dict):
        if angle_ctx.get('title'):
            parts.append('创意标题：' + _clean_text(angle_ctx.get('title'), 120))
        if angle_ctx.get('hook_line'):
            parts.append('开场金句：' + _clean_text(angle_ctx.get('hook_line'), 260))
        if angle_ctx.get('why_unexpected'):
            parts.append('创意卖点：' + _clean_text(angle_ctx.get('why_unexpected'), 300))
    for item in [src_dict, *(extra_dicts or [])]:
        b = _clean_text(item.get('brief') or item.get('prompt'), 900)
        if b and b not in parts:
            parts.append(b)
    return '\n'.join(parts)[:2400]


def _dispatch_job_async(local_id, db, data, keys, watch_token_fn, origin, prefix, src_dict, extra_dicts, outro_dict, payload_base):
    """Resolve media URLs (including concurrent on-demand GCS uploads) and submit to ultra-packager off the HTTP thread."""
    try:
        video_urls, outro_image_url = [], ''
        if media.image_job(src_dict):
            outro_image_url = _resolve_media_url(src_dict, data, keys, watch_token_fn, origin, prefix)
        else:
            to_resolve = [('v', src_dict)] + [('v', ex) for ex in extra_dicts]
            if outro_dict:
                to_resolve.append(('o', outro_dict))
            if len(to_resolve) == 1:
                resolved = [_resolve_media_url(to_resolve[0][1], data, keys, watch_token_fn, origin, prefix)]
            else:
                with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(to_resolve))) as ex_up:
                    resolved = list(ex_up.map(
                        lambda item: _resolve_media_url(item[1], data, keys, watch_token_fn, origin, prefix),
                        to_resolve,
                    ))
            for (kind, _), url in zip(to_resolve, resolved):
                if kind == 'v' and url:
                    video_urls.append(url)
                elif kind == 'o' and url:
                    outro_image_url = url

        if not video_urls and not outro_image_url:
            raise RuntimeError('源作品暂不支持云端拉取，请确认云存储已启用')

        payload = {**payload_base, 'video_urls': video_urls, 'outro_image_url': outro_image_url}
        if video_urls:
            payload['video_url'] = video_urls[0]

        last_err = ''
        res = None
        for attempt in range(3):
            try:
                code, resp = _svc_json(keys, 'POST', '/api/pack', payload=payload, timeout=45)
                if code in (200, 202) and isinstance(resp, dict) and PACK_ID_RE.fullmatch(str(resp.get('id') or '')):
                    res = resp
                    break
                last_err = str(resp.get('error') or f'HTTP {code}')[:200]
            except Exception as exc:
                last_err = str(exc)[:200]
            if attempt < 2:
                time.sleep(2.0 * (attempt + 1))

        if res is None:
            raise RuntimeError(last_err or '云端精包装服务暂时无响应')

        t = int(time.time())
        with db() as c:
            c.execute(
                "UPDATE pack_jobs SET remote_id=?, state='queued', stage='queued', stage_label='已提交云端，等待渲染启动', progress=8, updated=? WHERE id=?",
                (res['id'], t, local_id),
            )
            vrow = c.execute('SELECT visitor FROM pack_jobs WHERE id=?', (local_id,)).fetchone()
            db_runtime.mark_write_hint('pack_update', local_id, (vrow['visitor'] if vrow and vrow['visitor'] else '__owner__'))
        SYNC_WAKE.set()
    except Exception as exc:
        print(f'packager dispatch failed id={local_id}: {type(exc).__name__}: {str(exc)[:240]}', flush=True)
        t = int(time.time())
        with db() as c:
            c.execute(
                "UPDATE pack_jobs SET state='failed', stage='failed', stage_label='提交云端失败', error=?, updated=? WHERE id=?",
                (_human_error(exc) or '云端精包装启动失败，请稍后重试', t, local_id),
            )
            vrow = c.execute('SELECT visitor FROM pack_jobs WHERE id=?', (local_id,)).fetchone()
            db_runtime.mark_write_hint('pack_update', local_id, (vrow['visitor'] if vrow and vrow['visitor'] else '__owner__'))


def _proxy_video(h, remote_pack_id, local_id, keys, download, fail):
    if _accel_gcs_video(h, remote_pack_id, local_id, keys, download):
        return
    base = service_url(keys)
    tok = service_token(keys)
    if not base or not tok:
        fail(503, '云端精包装服务暂未启用')
    parsed = urllib.parse.urlsplit(base)
    host = parsed.hostname
    port = parsed.port or (443 if parsed.scheme == 'https' else 80)
    path = parsed.path.rstrip('/') + f'/api/pack/{remote_pack_id}/video' + ('?download=1' if download else '')
    conn_cls = http.client.HTTPSConnection if parsed.scheme == 'https' else http.client.HTTPConnection
    hdrs = {'Authorization': f'Bearer {tok}'}
    if h.headers.get('Range'):
        hdrs['Range'] = h.headers['Range']
    conn = conn_cls(host, port, timeout=180)
    try:
        conn.request('HEAD' if h.command == 'HEAD' else 'GET', path, headers=hdrs)
        resp = conn.getresponse()
        if resp.status == 404:
            fail(404, f'成片尚未生成或已超过 {RETENTION_DAYS} 天保留期')
        if resp.status == 416:
            h.send_response(416)
            if resp.getheader('Content-Range'):
                h.send_header('Content-Range', resp.getheader('Content-Range'))
            h.send_header('Content-Length', '0')
            h.end_headers()
            return
        if resp.status not in (200, 206):
            fail(502, '获取精包装成片失败，请稍后重试')
        h.send_response(resp.status)
        h.send_header('Content-Type', resp.getheader('Content-Type') or 'video/mp4')
        h.send_header('Accept-Ranges', 'bytes')
        if resp.getheader('Content-Length'):
            h.send_header('Content-Length', resp.getheader('Content-Length'))
        if resp.getheader('Content-Range'):
            h.send_header('Content-Range', resp.getheader('Content-Range'))
        if download:
            h.send_header('Content-Disposition', f'attachment; filename="feimu-{local_id}.mp4"')
        h.send_header('Cache-Control', 'private, max-age=3600')
        h.send_header('X-Content-Type-Options', 'nosniff')
        h.end_headers()
        if h.command != 'HEAD':
            while True:
                chunk = resp.read(262144)
                if not chunk:
                    break
                h.wfile.write(chunk)
    finally:
        conn.close()


def handle_http(h, p, qs, db, data, keys, fail, throttle, valid_origin, valid_watch, watch_token_fn,
                origin, prefix, public_origin, digest_fn):
    is_on = enabled(keys)

    if p == '/api/packager/status' and h.command in ('GET', 'HEAD'):
        is_admin = False
        with db_runtime.ro_ctx(data, db) as c:
            try:
                h.session(c)
                is_admin = True
            except Exception:
                is_admin = False
        return h.send(200, {
            'enabled': is_on,
            'is_admin': is_admin,
            'voices': VOICES,
            'styles': STYLES,
            'retention_days': RETENTION_DAYS,
            'ai_director': True,
        })

    if p == '/api/packager/list' and h.command == 'GET':
        src_filter = _clean_text((qs.get('source_job_id') or [''])[0], 120)
        unauthed = False
        is_admin = False
        rows = []
        with db_runtime.ro_ctx(data, db) as c:
            try:
                visitor = h.visitor(c)
            except Exception:
                unauthed = True
            else:
                is_admin = visitor is None
                if src_filter:
                    if is_admin:
                        rows = c.execute(
                            'SELECT * FROM pack_jobs WHERE source_job_id=? ORDER BY created DESC LIMIT 20',
                            (src_filter,),
                        ).fetchall()
                    else:
                        rows = c.execute(
                            'SELECT * FROM pack_jobs WHERE visitor=? AND source_job_id=? ORDER BY created DESC LIMIT 20',
                            (visitor, src_filter),
                        ).fetchall()
                elif is_admin:
                    rows = c.execute(
                        'SELECT * FROM pack_jobs ORDER BY created DESC LIMIT 50',
                    ).fetchall()
                else:
                    rows = c.execute(
                        'SELECT * FROM pack_jobs WHERE visitor=? ORDER BY created DESC LIMIT 50',
                        (visitor,),
                    ).fetchall()
        if unauthed:
            return h.send(200, {'enabled': is_on, 'is_admin': False, 'items': []})
        if is_on and any(r['state'] in ('queued', 'running') for r in rows):
            SYNC_WAKE.set()
        return h.send(200, {'enabled': is_on, 'is_admin': is_admin, 'items': [_row_out(r, is_admin) for r in rows]})

    m_job = re.fullmatch(r'/api/packager/job/(pk-[a-f0-9]{16})', p)
    if m_job and h.command == 'GET':
        pack_id = m_job.group(1)
        with db_runtime.ro_ctx(data, db) as c:
            visitor = h.visitor(c)
            is_admin = visitor is None
            row = c.execute('SELECT * FROM pack_jobs WHERE id=?', (pack_id,)).fetchone()
            if not row or (visitor is not None and row['visitor'] != visitor):
                fail(404, '未找到该精包装任务')
            rkey = _remote_key(row)
            is_active = is_on and row['state'] in ('queued', 'running')
            need_poll = is_active and bool(rkey) and (int(time.time()) - (row['updated'] or 0) >= 15)
            sdrive = bool(row['save_to_drive'])
        if is_active:
            SYNC_WAKE.set()
        if need_poll:
            try:
                code, remote = _svc_json(keys, 'GET', f'/api/pack/{rkey}', timeout=12)
                if code == 200 and isinstance(remote, dict):
                    with db() as c:
                        _apply_remote_update(c, pack_id, sdrive, remote)
                        row = c.execute('SELECT * FROM pack_jobs WHERE id=?', (pack_id,)).fetchone()
            except Exception:
                pass
        return h.send(200, {'job': _row_out(row, is_admin)})

    m_media = re.fullmatch(r'/api/packager/media/(pk-[a-f0-9]{16})', p)
    if m_media and h.command in ('GET', 'HEAD'):
        pack_id = m_media.group(1)
        with db_runtime.ro_ctx(data, db) as c:
            visitor = h.visitor(c)
            row = c.execute('SELECT * FROM pack_jobs WHERE id=?', (pack_id,)).fetchone()
            if not row or (visitor is not None and row['visitor'] != visitor):
                fail(404, '未找到该精包装成片')
            rkey = _remote_key(row)
        if row['state'] != 'done' or not rkey:
            fail(404, '成片尚未就绪')
        return _proxy_video(h, rkey, pack_id, keys, qs.get('download') == ['1'], fail)

    if p == '/api/packager/submit' and h.command == 'POST':
        if not valid_origin(h.headers.get('Origin')):
            fail(403, '来源不匹配')
        if not is_on:
            fail(503, '云端精包装服务尚未启用')
        length = int(h.headers.get('Content-Length') or '0')
        if not 0 < length <= 65536:
            fail(413, '提交内容过大')
        if h.headers.get('Content-Type', '').split(';')[0] != 'application/json':
            fail(415, '需要 JSON')
        d = json.loads(h.rfile.read(length) or b'{}')
        if not isinstance(d, dict):
            fail(400, '无效的请求内容')

        source_job_id = _clean_text(d.get('source_job_id'), 120)
        source_tok = _clean_text(d.get('source_watch_token'), 64)
        outro_job_id = _clean_text(d.get('outro_job_id'), 120)
        outro_tok = _clean_text(d.get('outro_watch_token'), 64)
        raw_extras = d.get('extra_job_ids') if isinstance(d.get('extra_job_ids'), list) else []
        extra_ids = []
        for x in raw_extras[:4]:
            eid = _clean_text(x, 120)
            if eid and eid != source_job_id and JOB_ID_RE.fullmatch(eid) and eid not in extra_ids:
                extra_ids.append(eid)
        extra_toks = d.get('extra_watch_tokens') if isinstance(d.get('extra_watch_tokens'), dict) else {}

        if not JOB_ID_RE.fullmatch(source_job_id):
            fail(400, '请选择有效的已完成作品')
        if outro_job_id and not JOB_ID_RE.fullmatch(outro_job_id):
            fail(400, '尾版定帧图编号无效')

        script = _clean_text(d.get('script'), 600)
        auto_plan = bool(d.get('auto_plan')) or (not script)
        voice = _clean_text(d.get('voice'), 80) or ('auto' if auto_plan else 'cmn-CN-Chirp3-HD-Aoede')
        if voice not in VALID_VOICE_IDS:
            voice = 'auto'
        style = _clean_text(d.get('style'), 32) or 'auto'
        if style not in VALID_STYLE_IDS:
            style = 'auto'
        aspect = _clean_text(d.get('aspect'), 24) or 'auto'
        if aspect not in VALID_ASPECTS:
            aspect = 'auto'
        bgm = _clean_text(d.get('bgm'), 16).lower() or 'auto'
        if bgm not in ('auto', 'off'):
            bgm = 'auto'
        bilingual = bool(d.get('bilingual'))
        four_k = bool(d.get('four_k'))
        title = _clean_text(d.get('title'), 60)
        tag = _clean_text(d.get('tag'), 36)
        outro_title = _clean_text(d.get('outro_title'), 60)
        outro_sub = _clean_text(d.get('outro_sub'), 50)
        try:
            outro_sec = max(2.0, min(8.0, float(d.get('outro_sec') or 4.0)))
        except Exception:
            outro_sec = 4.0

        media_origin = public_origin or origin
        clean_prefix = (prefix or '').rstrip('/')
        cookie_path = f'{clean_prefix}/' if clean_prefix else '/'
        cookie_attr = f'; Path={cookie_path}; HttpOnly; SameSite=Strict' + ('; Secure' if media_origin.startswith('https:') else '')
        extra_hdr = None
        req_ip = h.headers.get('X-Real-IP') or h.client_address[0]
        local_id = 'pk-' + secrets.token_hex(8)

        with db() as c:
            try:
                visitor = h.visitor(c)
            except Exception:
                new_tok = secrets.token_hex(32)
                visitor = digest_fn(new_tok)
                extra_hdr = {'Set-Cookie': f'h3_vid={new_tok}; Max-Age=15552000' + cookie_attr}
            is_admin = visitor is None
            if not is_admin:
                throttle(c, 'packager', req_ip, MAX_IP_PACKAGER, '本小时精包装次数较多，请稍后再试。')
                active_n = c.execute(
                    "SELECT COUNT(*) FROM pack_jobs WHERE visitor=? AND state IN ('queued','running') AND updated>?",
                    (visitor, int(time.time()) - 3600),
                ).fetchone()[0]
                if active_n >= MAX_VISITOR_ACTIVE:
                    fail(429, f'已有 {MAX_VISITOR_ACTIVE} 个精包装任务在云端排队或渲染中，请等部分完成后再提交。')

            src = c.execute('SELECT * FROM jobs WHERE id=?', (source_job_id,)).fetchone()
            src_watch_ok = valid_watch(source_job_id, source_tok)
            if not src or (not is_admin and not src_watch_ok and src['visitor'] != visitor):
                fail(404, '未找到该源作品')
            if src['state'] != 'done' or not media.ready(data, src, keys):
                fail(409, '源作品尚未同步就绪，请稍后再试')

            extra_dicts = []
            if extra_ids and not media.image_job(src):
                for eid in extra_ids:
                    er = c.execute('SELECT * FROM jobs WHERE id=?', (eid,)).fetchone()
                    etok = _clean_text(extra_toks.get(eid), 64)
                    if not er or (not is_admin and not valid_watch(eid, etok) and er['visitor'] != visitor):
                        fail(404, '未找到附加串剪视频')
                    if media.image_job(er) or er['state'] != 'done' or not media.ready(data, er, keys):
                        fail(409, '附加串剪视频尚未就绪')
                    extra_dicts.append(dict(er))

            outro_row = None
            if outro_job_id:
                outro_row = c.execute('SELECT * FROM jobs WHERE id=?', (outro_job_id,)).fetchone()
                outro_watch_ok = valid_watch(outro_job_id, outro_tok)
                if not outro_row or (not is_admin and not outro_watch_ok and outro_row['visitor'] != visitor):
                    fail(404, '未找到所选尾版定帧图')
                if not media.image_job(outro_row) or outro_row['state'] != 'done' or not media.ready(data, outro_row, keys):
                    fail(409, '所选尾版图片尚未就绪')

            src_dict = dict(src)
            outro_dict = dict(outro_row) if outro_row else None
            save_to_drive = bool(is_admin and d.get('save_to_drive'))
            display_title = title or ('AI 策划中…' if auto_plan else '飞幕精装成片')
            t = int(time.time())
            c.execute(
                """INSERT INTO pack_jobs(
                    id, visitor, source_job_id, outro_job_id, title, voice, four_k, save_to_drive,
                    state, stage, stage_label, progress, created, updated,
                    remote_id, style, aspect, bilingual, bgm, extra_job_ids, script
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    local_id, visitor, source_job_id, outro_job_id or None, display_title, voice,
                    1 if four_k else 0, 1 if save_to_drive else 0,
                    'queued', 'dispatching', '已接收，正在后台调度云端', 4, t, t,
                    None, style, aspect, 1 if bilingual else 0, bgm,
                    json.dumps(extra_ids) if extra_ids else None, script or None,
                ),
            )
            row = c.execute('SELECT * FROM pack_jobs WHERE id=?', (local_id,)).fetchone()
            db_runtime.mark_write_hint('pack_update', local_id, visitor or '__owner__')

        # Instant async handoff: zero wait on GCS upload or Cloud Run cold start
        brief = _build_brief(src_dict, extra_dicts, d.get('angle_context'))
        slug = media.topic_slug(src_dict) or source_job_id[:8]
        payload_base = {
            'auto_plan': auto_plan,
            'brief': brief,
            'script': script,
            'title': title,
            'tag': tag,
            'outro_title': outro_title,
            'outro_sub': outro_sub,
            'voice': voice,
            'style': style,
            'aspect': aspect,
            'bilingual': bilingual,
            'bgm': bgm,
            'four_k': four_k,
            'outro_sec': outro_sec,
            'save_to_drive': save_to_drive,
            'ledger': save_to_drive,
            'drive_name': f'feimu-{slug}-{t}.mp4',
        }
        _DISPATCH_POOL.submit(
            _dispatch_job_async,
            local_id, db, data, keys, watch_token_fn, media_origin, clean_prefix, src_dict, extra_dicts, outro_dict, payload_base,
        )
        return h.send(200, {'job': _row_out(row, is_admin)}, hdr=extra_hdr)

    fail(404, '无此接口')
