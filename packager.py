"""Cloud Pipeline 1 video packaging proxy for Feimu (public visitors + admin Drive/Sheets sync)."""
import hashlib
import http.client
import json
import os
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import gcs_store
import media

MAX_IP_PACKAGER = int(os.environ.get('H3_MAX_IP_PACKAGER', '8'))
MAX_VISITOR_ACTIVE = int(os.environ.get('H3_MAX_VISITOR_PACKAGER_ACTIVE', '2'))
PACK_ID_RE = re.compile(r'^pk-[a-f0-9]{16}$')
JOB_ID_RE = re.compile(r'^[A-Za-z0-9_-]{4,120}$')

VOICES = [
    {'id': 'cmn-CN-Chirp3-HD-Aoede', 'zh': 'Aoede · 女声温润自然', 'en': 'Aoede · Warm Female'},
    {'id': 'cmn-CN-Chirp3-HD-Leda', 'zh': 'Leda · 女声清亮知性', 'en': 'Leda · Clear Female'},
    {'id': 'cmn-CN-Chirp3-HD-Despina', 'zh': 'Despina · 女声柔缓叙事', 'en': 'Despina · Soft Narrative'},
    {'id': 'cmn-CN-Chirp3-HD-Charon', 'zh': 'Charon · 男声沉稳质感', 'en': 'Charon · Deep Male'},
    {'id': 'cmn-CN-Chirp3-HD-Fenrir', 'zh': 'Fenrir · 男声叙事磁性', 'en': 'Fenrir · Resonant Male'},
    {'id': 'cmn-CN-Chirp3-HD-Achird', 'zh': 'Achird · 男声轻快现代', 'en': 'Achird · Modern Male'},
]
VALID_VOICE_IDS = {v['id'] for v in VOICES}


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
    """)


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


def enabled(keys):
    url = service_url(keys)
    tok = service_token(keys)
    return bool(url.startswith(('https://', 'http://')) and tok)


def _svc_json(keys, method, path, payload=None, timeout=30):
    base = service_url(keys)
    tok = service_token(keys)
    if not base or not tok:
        raise RuntimeError('packager not configured')
    data = json.dumps(payload, ensure_ascii=False).encode('utf-8') if payload is not None else None
    hdrs = {'Authorization': f'Bearer {tok}'}
    if data is not None:
        hdrs['Content-Type'] = 'application/json'
    req = urllib.request.Request(base + path, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        raw = ''
        try:
            raw = e.read().decode('utf-8', errors='replace')
            obj = json.loads(raw)
        except Exception:
            obj = {'error': raw[:240] or f'HTTP {e.code}'}
        return e.code, obj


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


def _row_out(r, is_admin=False):
    out = {
        'id': r['id'],
        'source_job_id': r['source_job_id'],
        'outro_job_id': r['outro_job_id'] or '',
        'title': r['title'] or '',
        'voice': r['voice'] or VOICES[0]['id'],
        'four_k': bool(r['four_k']),
        'save_to_drive': bool(r['save_to_drive']) if is_admin else False,
        'status': r['state'],
        'stage': r['stage'] or r['state'],
        'stage_label': r['stage_label'] or '',
        'progress': int(r['progress'] or 0),
        'duration': r['duration'],
        'size_bytes': r['size_bytes'],
        'drive_link': (r['drive_link'] or '') if is_admin else '',
        'error': r['error'] or '',
        'created': r['created'],
        'updated': r['updated'],
        'media_url': f'api/packager/media/{r["id"]}' if r['state'] == 'done' else '',
        'download_url': f'api/packager/media/{r["id"]}?download=1' if r['state'] == 'done' else '',
    }
    return out


def _sync_remote(c, row, keys):
    if row['state'] in ('done', 'failed'):
        return row
    try:
        code, remote = _svc_json(keys, 'GET', f'/api/pack/{row["id"]}', timeout=15)
    except Exception:
        return row
    if code != 200 or not isinstance(remote, dict):
        return row
    st = str(remote.get('status') or row['state'])
    if st not in ('queued', 'running', 'done', 'failed'):
        st = row['state']
    stage = str(remote.get('stage') or row['stage'] or st)[:40]
    label = str(remote.get('stage_label') or row['stage_label'] or '')[:120]
    prog = max(0, min(100, int(remote.get('progress') or row['progress'] or 0)))
    dur = remote.get('duration', row['duration'])
    sz = remote.get('size_bytes', row['size_bytes'])
    dlink = str(remote.get('drive_link') or row['drive_link'] or '')[:400] if row['save_to_drive'] else ''
    err = str(remote.get('error') or row['error'] or '')[:400]
    t = int(time.time())
    c.execute(
        'UPDATE pack_jobs SET state=?,stage=?,stage_label=?,progress=?,duration=?,size_bytes=?,drive_link=?,error=?,updated=? WHERE id=?',
        (st, stage, label, prog, dur, sz, dlink, err, t, row['id']),
    )
    return c.execute('SELECT * FROM pack_jobs WHERE id=?', (row['id'],)).fetchone()


def _proxy_video(h, pack_id, keys, download, fail):
    base = service_url(keys)
    tok = service_token(keys)
    if not base or not tok:
        fail(503, '云端精包装服务暂未启用')
    parsed = urllib.parse.urlsplit(base)
    host = parsed.hostname
    port = parsed.port or (443 if parsed.scheme == 'https' else 80)
    path = parsed.path.rstrip('/') + f'/api/pack/{pack_id}/video' + ('?download=1' if download else '')
    conn_cls = http.client.HTTPSConnection if parsed.scheme == 'https' else http.client.HTTPConnection
    hdrs = {'Authorization': f'Bearer {tok}'}
    if h.headers.get('Range'):
        hdrs['Range'] = h.headers['Range']
    conn = conn_cls(host, port, timeout=180)
    try:
        conn.request('HEAD' if h.command == 'HEAD' else 'GET', path, headers=hdrs)
        resp = conn.getresponse()
        if resp.status == 404:
            fail(404, '成片尚未生成或已超过 7 天保留期')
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
            h.send_header('Content-Disposition', f'attachment; filename="feimu-{pack_id}.mp4"')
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
        with db() as c:
            try:
                h.session(c)
                is_admin = True
            except Exception:
                is_admin = False
        return h.send(200, {
            'enabled': is_on,
            'is_admin': is_admin,
            'voices': VOICES,
            'retention_days': 7,
        })

    if p == '/api/packager/list' and h.command == 'GET':
        src_filter = _clean_text((qs.get('source_job_id') or [''])[0], 120)
        with db() as c:
            try:
                visitor = h.visitor(c)
            except Exception:
                return h.send(200, {'enabled': is_on, 'is_admin': False, 'items': []})
            is_admin = visitor is None
            if src_filter:
                rows = c.execute(
                    'SELECT * FROM pack_jobs WHERE (? IS NULL OR visitor=?) AND source_job_id=? ORDER BY created DESC LIMIT 20',
                    (visitor, visitor, src_filter),
                ).fetchall()
            else:
                rows = c.execute(
                    'SELECT * FROM pack_jobs WHERE (? IS NULL OR visitor=?) ORDER BY created DESC LIMIT 40',
                    (visitor, visitor),
                ).fetchall()
            synced = [_sync_remote(c, r, keys) if is_on and r['state'] in ('queued', 'running') else r for r in rows]
        return h.send(200, {'enabled': is_on, 'is_admin': is_admin, 'items': [_row_out(r, is_admin) for r in synced]})

    m_job = re.fullmatch(r'/api/packager/job/(pk-[a-f0-9]{16})', p)
    if m_job and h.command == 'GET':
        pack_id = m_job.group(1)
        with db() as c:
            visitor = h.visitor(c)
            is_admin = visitor is None
            row = c.execute('SELECT * FROM pack_jobs WHERE id=?', (pack_id,)).fetchone()
            if not row or (visitor is not None and row['visitor'] != visitor):
                fail(404, '未找到该精包装任务')
            if is_on:
                row = _sync_remote(c, row, keys)
        return h.send(200, {'job': _row_out(row, is_admin)})

    m_media = re.fullmatch(r'/api/packager/media/(pk-[a-f0-9]{16})', p)
    if m_media and h.command in ('GET', 'HEAD'):
        pack_id = m_media.group(1)
        with db() as c:
            visitor = h.visitor(c)
            row = c.execute('SELECT * FROM pack_jobs WHERE id=?', (pack_id,)).fetchone()
            if not row or (visitor is not None and row['visitor'] != visitor):
                fail(404, '未找到该精包装成片')
        return _proxy_video(h, pack_id, keys, qs.get('download') == ['1'], fail)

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
        script = _clean_text(d.get('script'), 600)
        if not JOB_ID_RE.fullmatch(source_job_id):
            fail(400, '请选择有效的已完成作品')
        if outro_job_id and not JOB_ID_RE.fullmatch(outro_job_id):
            fail(400, '尾版定帧图编号无效')
        if not script:
            fail(400, '请输入旁白文案（1 至 600 字）')

        voice = _clean_text(d.get('voice'), 80) or VOICES[0]['id']
        if voice not in VALID_VOICE_IDS:
            voice = VOICES[0]['id']
        four_k = bool(d.get('four_k'))
        title = _clean_text(d.get('title'), 60) or '飞幕精装成片'
        tag = _clean_text(d.get('tag'), 36) or '飞幕 · 精装短片'
        outro_title = _clean_text(d.get('outro_title'), 60) or title
        outro_sub = _clean_text(d.get('outro_sub'), 50) or 'FEIMU · CLOUD STUDIO'
        try:
            outro_sec = max(2.0, min(8.0, float(d.get('outro_sec') or 4.0)))
        except Exception:
            outro_sec = 4.0

        at_root = h.headers.get('X-Studio-Root') == '1' or h.headers.get('Origin') == public_origin
        cookie_path = '/' if at_root else f'{prefix}/'
        cookie_attr = f'; Path={cookie_path}; HttpOnly; SameSite=Strict' + ('; Secure' if origin.startswith('https:') else '')
        extra_hdr = None
        req_ip = h.headers.get('X-Real-IP') or h.client_address[0]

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
                    (visitor, int(time.time()) - 1200),
                ).fetchone()[0]
                if active_n >= MAX_VISITOR_ACTIVE:
                    fail(429, f'已有 {MAX_VISITOR_ACTIVE} 个精包装任务在云端渲染中，请等完成后再提交。')

            src = c.execute('SELECT * FROM jobs WHERE id=?', (source_job_id,)).fetchone()
            src_watch_ok = valid_watch(source_job_id, source_tok)
            if not src or (not is_admin and not src_watch_ok and src['visitor'] != visitor):
                fail(404, '未找到该源作品')
            if src['state'] != 'done' or not media.ready(data, src, keys):
                fail(409, '源作品尚未同步就绪，请稍后再试')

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

        # Strict public isolation: visitors can NEVER write to private 30 TiB Drive or Sheets ledger.
        save_to_drive = bool(is_admin and d.get('save_to_drive'))
        ledger = save_to_drive

        video_url, outro_image_url = '', ''
        if media.image_job(src_dict):
            outro_image_url = _resolve_media_url(src_dict, data, keys, watch_token_fn, origin, prefix)
        else:
            video_url = _resolve_media_url(src_dict, data, keys, watch_token_fn, origin, prefix)
            if outro_dict:
                outro_image_url = _resolve_media_url(outro_dict, data, keys, watch_token_fn, origin, prefix)

        if not video_url and not outro_image_url:
            fail(503, '源作品暂不支持云端拉取，请确认云存储已启用')

        slug = media.topic_slug(src_dict) or source_job_id[:8]
        drive_name = f'feimu-{slug}-{int(time.time())}.mp4'
        payload = {
            'video_url': video_url,
            'outro_image_url': outro_image_url,
            'script': script,
            'title': title,
            'tag': tag,
            'outro_title': outro_title,
            'outro_sub': outro_sub,
            'voice': voice,
            'four_k': four_k,
            'outro_sec': outro_sec,
            'save_to_drive': save_to_drive,
            'ledger': ledger,
            'drive_name': drive_name,
        }
        try:
            code, res = _svc_json(keys, 'POST', '/api/pack', payload=payload, timeout=30)
        except Exception:
            fail(502, '云端精包装服务暂时无响应，请稍后重试')
        if code not in (200, 202) or not isinstance(res, dict) or not PACK_ID_RE.fullmatch(str(res.get('id') or '')):
            fail(502, str(res.get('error') or '云端精包装提交失败，请稍后重试')[:200])

        pack_id = res['id']
        t = int(time.time())
        with db() as c:
            c.execute(
                """INSERT INTO pack_jobs(
                    id,visitor,source_job_id,outro_job_id,title,voice,four_k,save_to_drive,
                    state,stage,stage_label,progress,created,updated
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    pack_id, visitor, source_job_id, outro_job_id or None, title, voice,
                    1 if four_k else 0, 1 if save_to_drive else 0,
                    res.get('status') or 'queued', res.get('stage') or 'queued',
                    res.get('stage_label') or '已提交，云端准备中', int(res.get('progress') or 5),
                    t, t,
                ),
            )
            row = c.execute('SELECT * FROM pack_jobs WHERE id=?', (pack_id,)).fetchone()
        return h.send(200, {'job': _row_out(row, is_admin)}, hdr=extra_hdr)

    fail(404, '无此接口')
