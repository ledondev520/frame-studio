"""Extracted HTTP route handlers for server.py (worker, director, inspire, auth/admin).

Reads mutable runtime globals (DATA, KEYS, ORIGIN, etc.) via `srv` at call time so
tests that monkeypatch `server.DATA` / `server.KEYS` behave identically.
"""
import hmac
import json
import os
import re
import secrets
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import bg_workers
import db_runtime
import db_schema
import director
import fleet
import guest_video
import image_routing
import media
import preparation
import sampling
import shot_tasks
import strict_flow
import usage_ledger


def handle_pair_request(h, d, srv):
    wid, gpu = srv.worker_fields({'worker_id': d.get('device_id'), 'gpu': d.get('gpu')})
    ver = srv.s(d.get('verifier'), 128)
    if not re.fullmatch(r'[0-9a-f]{64}', ver):
        srv.fail(400, '验证摘要有误')
    t = srv.now()
    ip = 'pair:' + (h.headers.get('X-Real-IP', '') or h.client_address[0])
    bucket = t // 600
    with srv.db() as c:
        c.execute("DELETE FROM pairs WHERE approved=0 AND expiry<=?", (t,))
        old = c.execute("SELECT * FROM pairs WHERE verifier=?", (ver,)).fetchone()
        if old:
            if old['device'] != wid:
                srv.fail(409, '设备不匹配')
            out = {'approved': bool(old['approved']), 'code': old['code'] if not old['approved'] else None, 'expires_at': old['expiry']}
        else:
            r = c.execute('SELECT * FROM throttles WHERE ip=?', (ip,)).fetchone()
            if r and r['minute'] == bucket and r['n'] >= 12:
                srv.fail(429, '申请过于频繁')
            c.execute(
                'INSERT INTO throttles VALUES(?,?,1) ON CONFLICT(ip) DO UPDATE SET minute=excluded.minute,n=CASE WHEN minute=excluded.minute THEN n+1 ELSE 1 END',
                (ip, bucket),
            )
            code = secrets.token_hex(5).upper()
            c.execute('INSERT INTO pairs VALUES(?,?,?,?,?,0)', (ver, wid, gpu, code, t + 600))
            out = {'approved': False, 'code': code, 'expires_at': t + 600}
    return h.send(200, out)


def handle_worker(h, p, d, srv):
    if h.command != 'POST':
        srv.fail(405, '不支持此操作')
    wid, gpu = h.worker_auth(d)
    mode = srv.precision(d)
    slot = d.get('runtime_id', '')
    if slot and not re.fullmatch('[a-f0-9]{24}', str(slot)):
        srv.fail(400, '无效显卡实例')
    if slot:
        wid = wid + '/' + slot
    if p == '/api/worker/preparation':
        with srv.db() as c:
            preparation.accept(c, wid.partition('/')[0], mode, d, srv.now(), srv.fail)
        return h.send(200, {'ok': True})
    if p == '/api/worker/sampler':
        with srv.db() as c:
            sampling.accept(c, wid, d, srv.now(), srv.fail)
        return h.send(200, {'ok': True})
    if p == '/api/worker/source':
        with srv.ro_db() as c:
            child = c.execute("SELECT * FROM jobs WHERE id=? AND state='running' AND wid=?", (srv.s(d.get('id'), 100), wid)).fetchone()
            if (
                not child
                or not hmac.compare_digest(child['lease'] or '!', srv.s(d.get('lease_token'), 128))
                or not child['parent']
                or not (child['total_seconds'] or 0) > child['seconds']
            ):
                srv.fail(403, '缺少当前续拍任务')
            prior = c.execute('SELECT * FROM jobs WHERE id=?', (child['parent'],)).fetchone()
        source = media.ensure_local(srv.DATA, prior, srv.KEYS) if prior else None
        if not source or not source.is_file():
            srv.fail(404, '原片未同步')
        with source.open('rb') as f:
            h.send_response(200)
            h.send_header('Content-Type', 'video/mp4')
            h.send_header('Cache-Control', 'no-store')
            h.send_header('Content-Length', str(os.fstat(f.fileno()).st_size))
            h.end_headers()
            shutil.copyfileobj(f, h.wfile, 262144)
        return
    wake_gcs = False
    is_media_pending = (p == '/api/worker/media-pending')
    with srv.db() as c:
        bg_workers.requeue_and_fallback(c, srv)
        bg_workers.schedule_async_purge(srv)
        t = srv.now()
        c.execute("INSERT INTO workers VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET gpu=excluded.gpu,seen=excluded.seen", (wid, gpu, t))
        c.execute('INSERT INTO worker_modes VALUES(?,?) ON CONFLICT(id) DO UPDATE SET precision=excluded.precision', (wid, mode))
        fleet.register(c, wid, d)
        if p == '/api/worker/claim' and (c.execute('select 1 from worker_drain where device=?', (wid.split('/')[0],)).fetchone()):
            out = {'job': None, 'assist': None}
        elif p == '/api/worker/heartbeat' or is_media_pending:
            out = {'ok': True}
        elif p.startswith('/api/worker/shot/'):
            out = shot_tasks.handle(c, p.rsplit('/', 1)[1], wid, d, t, srv.fail)
        elif p == '/api/worker/claim':
            active = c.execute(
                "SELECT * FROM jobs WHERE state='running' AND (wid=? OR wid=? OR (?='' AND substr(wid,1,length(?)+1)=? || '/')) ORDER BY created LIMIT 1",
                (wid, wid.split('/')[0], slot, wid, wid),
            ).fetchone()
            r = None
            if (
                active
                and (active['precision'] or 'quantized') == mode
                and active['wid'] == wid
                and srv.s(d.get('resume_lease'), 128)
                and hmac.compare_digest(active['lease'], srv.s(d.get('resume_lease'), 128))
            ):
                r = active
            occupied = bool(active or shot_tasks.busy(c, wid, t))
            assist = None
            if not occupied:
                r = c.execute(
                    "SELECT * FROM jobs WHERE state='queued' AND (total_seconds IS NULL OR total_seconds=seconds OR ?) AND COALESCE(renderer,'h3')='h3' AND COALESCE(precision,'quantized')=? AND (COALESCE(quality,'standard')='standard' OR (quality='fast' AND ?) OR (quality='hd' AND ?) OR (quality='hd_fast' AND ?)) AND (COALESCE(audio_mode,'original')='original' OR ?) ORDER BY created,id LIMIT 1",
                    (
                        int(d.get('append_v1') is True),
                        mode,
                        int(d.get('turbo8') is True),
                        int(d.get('finish_v2') is True),
                        int(d.get('hd_fast') is True),
                        int(d.get('finish_v2') is True),
                    ),
                ).fetchone()
                if r:
                    c.execute(
                        "UPDATE jobs SET state='running',message='GPU 已领取任务',progress=0,wid=?,gpu=?,lease=?,deadline=?,updated=?,tries=tries+1 WHERE id=?",
                        (wid, gpu, secrets.token_urlsafe(24), t + 600, t, r['id']),
                    )
                    db_runtime.mark_write_hint('worker_claim', r['id'], r['visitor'] or '__owner__')
                    r = c.execute("SELECT * FROM jobs WHERE id=?", (r['id'],)).fetchone()
                    if slot and d.get('shot_v1') is True:
                        shot_tasks.offer(c, r)
                else:
                    assist = shot_tasks.claim(c, wid, d, t, srv.jobrow)
            out = {'job': srv.jobrow(r, True) if r else None, 'assist': assist}
            if r and c.execute('SELECT 1 FROM shot_tasks WHERE job_id=? AND epoch=? LIMIT 1', (r['id'], r['lease'])).fetchone():
                out['job']['parallel_cuts'] = True
        elif p == '/api/worker/update':
            r = c.execute("SELECT * FROM jobs WHERE id=?", (srv.s(d.get('id'), 100),)).fetchone()
            if (
                not r
                or (r['precision'] or 'quantized') != mode
                or r['wid'] != wid
                or not r['lease']
                or not hmac.compare_digest(r['lease'], srv.s(d.get('lease_token'), 128))
            ):
                srv.fail(409, '任务租约已失效')
            st = d.get('state')
            link = d.get('result_url') or None
            if st not in ('running', 'done', 'failed') or (st == 'done' and not srv.vidlink(link)):
                srv.fail(400, '结果状态或云盘文件链接有误')
            if r['state'] != 'running':
                if r['state'] == st and (st != 'done' or r['result'] == link):
                    out = {'ok': True}
                else:
                    srv.fail(409, '该任务已结束')
            else:
                pct = d.get('progress', 0)
                if type(pct) not in (int, float) or not 0 <= pct <= 100:
                    srv.fail(400, '进度无效')
                c.execute(
                    "UPDATE jobs SET state=?,progress=?,message=?,result=?,deadline=?,updated=? WHERE id=?",
                    (st, 100 if st == 'done' else int(pct), srv.s(d.get('message'), 360), link if st == 'done' else None, t + 600, t, r['id']),
                )
                db_runtime.mark_write_hint('worker_done' if st == 'done' else 'worker_update', r['id'], r['visitor'] or '__owner__')
                out = {'ok': True}
                if st == 'done' and link and link.startswith('gcs://'):
                    wake_gcs = True
        else:
            srv.fail(404, '无此接口')
    if wake_gcs:
        media.GCS_SYNC_WAKE.set()
    if is_media_pending:
        with srv.ro_db() as c:
            out = {'jobs': media.pending(c, srv.DATA)}
    return h.send(200, out)


def handle_director(h, d, srv):
    req_ip = h.headers.get('X-Real-IP') or h.client_address[0]
    is_admin = False
    with srv.ro_db() as c:
        try:
            dir_vis = h.visitor(c)
            is_admin = (dir_vis is None)
        except srv.Problem:
            dir_vis = None
    if not is_admin:
        with srv.db() as c:
            srv._throttle(c, 'director', req_ip, srv.MAX_IP_DIRECTOR, '本小时分镜编排次数较多，请稍后再试。')
    t_dir = time.monotonic()
    ck = srv._prompt_cache_key('plan_video', d, srv.DATA)
    hit = None
    if ck:
        with srv.ro_db() as c:
            hit = usage_ledger.cache_peek(c, ck)
    if hit is not None:
        res_cached, est_saved = hit
        el_ms = max(1, int((time.monotonic() - t_dir) * 1000))
        try:
            with srv.db() as c:
                usage_ledger.cache_hit(c, ck)
                usage_ledger.record(
                    c,
                    action='plan_video',
                    provider='cache',
                    model='prompt_cache',
                    key_label='sqlite',
                    visitor=dir_vis,
                    client_ip=req_ip,
                    cost_usd=0.0,
                    saved_usd=est_saved,
                    elapsed_ms=el_ms,
                    ttft_ms=el_ms,
                )
        except Exception:
            pass
        if h.headers.get('Accept') != 'application/x-ndjson':
            return h.send(200, res_cached)
        h.send_response(200)
        h.send_header('Content-Type', 'application/x-ndjson; charset=utf-8')
        h.send_header('Cache-Control', 'no-store')
        h.send_header('X-Accel-Buffering', 'no')
        h.send_header('X-Content-Type-Options', 'nosniff')
        h.send_header('Connection', 'close')
        h.end_headers()
        h.close_connection = True
        h.wfile.write((srv.pack({'type': 'done', **res_cached}) + '\n').encode())
        h.wfile.flush()
        return

    def _log_dir(res, el_ms=0, tf_ms=0):
        u = director.pop_usage() or {'provider': 'vertex', 'model': res.get('model') or 'vertex', 'key_label': 'vertex'}
        try:
            with srv.db() as c:
                cost = usage_ledger.record(c, action='plan_video', visitor=dir_vis, client_ip=req_ip, elapsed_ms=el_ms, ttft_ms=tf_ms, **u)
                if ck:
                    usage_ledger.cache_put(c, ck, 'plan_video', res, est_saved_usd=cost, ttl=srv.PROMPT_CACHE_TTL)
        except Exception:
            pass

    if h.headers.get('Accept') != 'application/x-ndjson':
        director.pop_usage()
        res = director.plan({**d, '_data': srv.DATA}, srv.KEYS, srv.fail)
        _log_dir(res, int((time.monotonic() - t_dir) * 1000))
        return h.send(200, res)

    start = t_dir
    first = None
    started = False

    def event(obj):
        nonlocal started
        if not started:
            h.send_response(200)
            h.send_header('Content-Type', 'application/x-ndjson; charset=utf-8')
            h.send_header('Cache-Control', 'no-store')
            h.send_header('X-Accel-Buffering', 'no')
            h.send_header('X-Content-Type-Options', 'nosniff')
            h.send_header('Connection', 'close')
            h.end_headers()
            started = True
            h.close_connection = True
        h.wfile.write((srv.pack(obj) + '\n').encode())
        h.wfile.flush()

    def preview(parts):
        nonlocal first
        if first is None:
            first = round(time.monotonic() - start, 3)
        event({'type': 'preview', 'parts': parts})

    try:
        director.pop_usage()
        result = director.plan({**d, '_data': srv.DATA}, srv.KEYS, srv.fail, preview)
        elapsed = round(time.monotonic() - start, 3)
        _log_dir(result, int(elapsed * 1000), int(first * 1000) if first is not None else 0)
        event({'type': 'done', **result})
        print('director model=%s first_s=%s total_s=%s shots=%d' % (result['model'], first, elapsed, len(result['shots'])), flush=True)
    except (ConnectionResetError, BrokenPipeError):
        pass
    except Exception as e:
        if not started:
            raise
        event({'type': 'error', 'error': str(e) if isinstance(e, srv.Problem) else '分镜输出中断，请重试。'})


def handle_inspire(h, p, d, srv):
    if p in ('/api/inspire/prompts', '/api/inspire/safe-rewrite'):
        req_ip = h.headers.get('X-Real-IP') or h.client_address[0]
        with srv.ro_db() as c:
            try:
                visitor = h.visitor(c)
            except srv.Problem:
                visitor = None
        vis_log = visitor if visitor else None
        if visitor is not None:
            with srv.db() as c:
                srv._throttle(c, 'inspire', req_ip, srv.MAX_IP_DIRECTOR * 3, '本小时操作较多，请稍后再试。')
        import inspire_fast, storyboard
        if p == '/api/inspire/safe-rewrite':
            # The video retry button would otherwise buy an automatic text rewrite.
            if visitor is not None and d.get('kind') == 'video' and guest_video.enabled(srv.DATA):
                srv.fail(409, '请修改视频描述或素材后再提交。访客视频不调用付费改写服务。')
            out, u = inspire_fast.safe_rewrite(d, srv.KEYS, srv.fail)
            act = 'inspire_safe_rewrite'
        else:
            out, u = inspire_fast.expand_prompts(d, srv.KEYS, srv.fail, data=srv.DATA)
            out = storyboard.polish_expanded_prompts(out, d)
            act = 'inspire_prompts'
        if u:
            try:
                with srv.db() as c:
                    usage_ledger.record(c, action=act, visitor=vis_log, client_ip=req_ip, **u)
            except Exception:
                pass
        return h.send(200, out)

    t_insp = time.monotonic()
    req_ip = h.headers.get('X-Real-IP') or h.client_address[0]
    raw_refs = d.get('refs') if isinstance(d.get('refs'), list) else []
    clean_refs = [srv.s(x, 32) for x in raw_refs[:4] if srv.s(x, 32)]
    with srv.ro_db() as c:
        try:
            visitor = h.visitor(c)
        except srv.Problem:
            visitor = '__anon__'
        if clean_refs and any(not srv._ref_allowed(c, x, None if visitor is None else visitor) for x in clean_refs):
            srv.fail(400, '参考图无效或已过期，请重新上传')
    if visitor is not None:
        with srv.db() as c:
            srv._throttle(c, 'inspire', req_ip, srv.MAX_IP_INSPIRE, '本小时创意发散次数较多，请稍后再试。')
    vis_log = None if visitor in (None, '__anon__') else visitor
    import storyboard
    storyboard.enrich_inspire_payload(d)
    ck = srv._prompt_cache_key('inspire', d, srv.DATA)
    hit = None
    if ck:
        with srv.ro_db() as c:
            hit = usage_ledger.cache_peek(c, ck)
    if hit is not None:
        res_cached, est_saved = hit
        el_ms = max(1, int((time.monotonic() - t_insp) * 1000))
        try:
            with srv.db() as c:
                usage_ledger.cache_hit(c, ck)
                usage_ledger.record(
                    c,
                    action='inspire',
                    provider='cache',
                    model='prompt_cache',
                    key_label='sqlite',
                    visitor=vis_log,
                    client_ip=req_ip,
                    cost_usd=0.0,
                    saved_usd=est_saved,
                    elapsed_ms=el_ms,
                    ttft_ms=el_ms,
                )
        except Exception:
            pass
        if h.headers.get('Accept') != 'application/x-ndjson':
            return h.send(200, res_cached)
        h.send_response(200)
        h.send_header('Content-Type', 'application/x-ndjson; charset=utf-8')
        h.send_header('Cache-Control', 'no-store')
        h.send_header('X-Accel-Buffering', 'no')
        h.send_header('X-Content-Type-Options', 'nosniff')
        h.send_header('Connection', 'close')
        h.end_headers()
        h.close_connection = True
        h.wfile.write((srv.pack({'type': 'done', 'data': res_cached}) + '\n').encode())
        h.wfile.flush()
        return

    def _log_inspire(res, el_ms=0, tf_ms=0, part_ms=0):
        u = director.pop_usage() or {'provider': 'vertex', 'model': 'gemini-3.8-flash', 'key_label': 'vertex'}
        try:
            with srv.db() as c:
                cost = usage_ledger.record(c, action='inspire', visitor=vis_log, client_ip=req_ip, elapsed_ms=el_ms, ttft_ms=tf_ms, **u)
                if ck:
                    usage_ledger.cache_put(c, ck, 'inspire', res, est_saved_usd=cost, ttl=srv.PROMPT_CACHE_TTL)
        except Exception:
            pass
        print('inspire model=%s ttft_ms=%d partial_ms=%d total_ms=%d' % (u.get('model'), tf_ms, part_ms, el_ms), flush=True)

    if h.headers.get('Accept') != 'application/x-ndjson':
        director.pop_usage()
        res = director.inspire(d, srv.KEYS, srv.fail, data=srv.DATA)
        _log_inspire(res, int((time.monotonic() - t_insp) * 1000))
        return h.send(200, res)
    import inspire_fast
    inspire_fast.stream_inspire(
        h, d, srv.KEYS, srv.DATA, srv.db, srv.fail, srv.pack, srv.Problem, _log_inspire, vis_log, req_ip, t_insp,
        cache_key=ck, cache_ttl=srv.PROMPT_CACHE_TTL,
    )


def handle_auth_admin(h, p, qs, d, cookie_attr, srv):
    if p == '/api/activate' and h.command == 'POST':
        raw = srv.s(d.get('token'), 180)
        with srv.db() as c:
            c.execute('DELETE FROM activations WHERE expiry<=?', (srv.now(),))
            if not c.execute('DELETE FROM activations WHERE digest=? AND expiry>?', (srv.digest(raw), srv.now())).rowcount:
                srv.fail(410, '激活链接已用过或已过期，请在已连接设备上创建新链接')
            tok = secrets.token_urlsafe(36)
            c.execute('DELETE FROM sessions WHERE expiry<?', (srv.now(),))
            c.execute('INSERT INTO sessions VALUES(?,?)', (srv.digest(tok), srv.now() + 180 * 86400))
        h.send(200, {'ok': True}, hdr={'Set-Cookie': f'h3_sid={tok}; Max-Age=15552000' + cookie_attr})
        return True
    if p == '/api/login' and h.command == 'POST':
        ip = h.headers.get('X-Real-IP', '') or h.client_address[0]
        bucket = srv.now() // 600
        uname = srv.s(d.get('username'), 80)
        pwd = srv.s(d.get('password'), 256)
        with srv.ro_db() as c:
            row = c.execute('SELECT * FROM throttles WHERE ip=?', (ip,)).fetchone()
        if row and row['minute'] == bucket and row['n'] >= 10:
            srv.fail(429, '尝试过多，请稍后再试')
        ok = usage_ledger.verify_admin(srv.KEYS, uname, pwd)
        with srv.db() as c:
            row = c.execute('SELECT * FROM throttles WHERE ip=?', (ip,)).fetchone()
            if row and row['minute'] == bucket and row['n'] >= 10:
                srv.fail(429, '尝试过多，请稍后再试')
            if not ok:
                c.execute(
                    'INSERT INTO throttles VALUES(?,?,1) ON CONFLICT(ip) DO UPDATE SET minute=excluded.minute,n=CASE WHEN minute=excluded.minute THEN n+1 ELSE 1 END',
                    (ip, bucket),
                )
            else:
                tok = secrets.token_urlsafe(36)
                c.execute('DELETE FROM sessions WHERE expiry<?', (srv.now(),))
                c.execute('INSERT INTO sessions VALUES(?,?)', (srv.digest(tok), srv.now() + 30 * 86400))
        if not ok:
            srv.fail(401, '账号或密码不正确' if uname else '口令不正确')
        h.send(200, {'ok': True}, hdr={'Set-Cookie': f'h3_sid={tok}; Max-Age=2592000' + cookie_attr})
        return True
    return False


def handle_refine(h, d, cookie_attr, srv):
    """Create a universal GPU lossless upscale or a director-guided remaster off the SQLite lock."""
    import uuid
    import media as media_mod
    import refine
    import refs as refs_mod
    import studio_orders

    src_id = srv.s(d.get('source_job_id'), 100)
    src_tok = srv.s(d.get('source_watch_token'), 64)
    mode = 'remaster' if srv.s(d.get('mode'), 20) == 'remaster' else 'upscale'
    target_res = '4k' if srv.s(d.get('target_res'), 10).lower() == '4k' else '2k'
    res_tag = target_res.upper()
    note = srv.s(d.get('note'), 600)
    if not src_id:
        srv.fail(400, '请选择要精修的已完成作品')

    extra_hdr = None
    req_ip = h.headers.get('X-Real-IP') or h.client_address[0]
    with srv.db() as c:
        try:
            visitor = h.visitor(c)
        except srv.Problem:
            new_tok = secrets.token_hex(32)
            visitor = srv.digest(new_tok)
            extra_hdr = {'Set-Cookie': f'h3_vid={new_tok}; Max-Age=15552000' + cookie_attr}
        if c.execute("SELECT COUNT(*) FROM jobs WHERE state IN ('planning','queued','running')").fetchone()[0] >= srv.MAX_PENDING:
            srv.fail(429, '队列已满，请稍后再试')
        if visitor is not None:
            srv._throttle(c, 'public', req_ip, srv.MAX_IP_SUBMISSIONS, '本小时提交较多，请稍后再试。')
            if c.execute("SELECT COUNT(*) FROM jobs WHERE visitor=? AND state IN ('planning','queued','running')", (visitor,)).fetchone()[0] >= srv.MAX_VISITOR_PENDING:
                srv.fail(429, f'已有 {srv.MAX_VISITOR_PENDING} 个任务等待或生成，请等任务完成后再提交。')
        if mode == 'remaster': studio_orders.admit_guest(c, visitor, srv)
        src_row = c.execute('SELECT * FROM jobs WHERE id=?', (src_id,)).fetchone()
        if not src_row or (visitor is not None and not srv.valid_watch(src_id, src_tok) and src_row['visitor'] != visitor):
            srv.fail(404, '未找到该源作品')
        if src_row['state'] != 'done':
            srv.fail(409, '源作品尚未就绪，请稍后再试')
        src = dict(src_row)
        fs = srv.flow_state(c)
        if mode == 'remaster' and src['precision'] == 'image-bf16':
            # Confirm the pinned route before doing any metered planning.
            image_engine = image_routing.AUTO if image_routing.enabled(srv.DATA) else 'flow'
            srv.pick_renderer(c, 'image', visitor, None, image_engine)
    if not media_mod.ready(srv.DATA, src, srv.KEYS):
        srv.fail(409, '源作品尚未就绪，请稍后再试')

    is_img = (src['precision'] or '') == 'image-bf16'
    jid = uuid.uuid4().hex
    req_id = 'rf-' + jid[:24]
    src_brief = (src['brief'] or src['prompt'] or '').strip()
    aspect = src['aspect'] or 'landscape'
    slug = (src['slug'] + '-' + (target_res if mode == 'upscale' else 'pro'))[:72] if src['slug'] else None
    keep_refs = [x for x in json.loads(src['refs'] or '[]') if isinstance(x, str) and refs_mod.path(srv.DATA, x)]
    keep_frame = src['frame'] if (src['frame'] and refs_mod.path(srv.DATA, src['frame'])) else None
    src_ref_id = ''

    usage = None
    resident = not is_img and mode == 'remaster' and visitor is not None and guest_video.enabled(srv.DATA)
    if mode == 'upscale':
        # Universal lossless 2K/4K GPU refinement for ALL platform sources (Flow / Vertex / Gemini / OpenAI / H3).
        # Never restricts to Flow and never silently falls back to remaster.
        renderer = 'refine_gpu'
        prec = 'image-bf16' if is_img else 'refine-gpu'
        qual = f'refine_{target_res}'
        eng = 'gpu'
        sec = 0 if is_img else int(src['seconds'] or 15)
        tot = 0 if is_img else int(src['total_seconds'] or sec)
        shots = [{'prompt': src_brief, 'seconds': sec, 'refine_source': src_id, 'target_res': target_res}]
        msg = f'等待云端 GPU {res_tag} 无损精修'
        summary = f'云端 GPU {res_tag} 无损精修（保 100% 原构图）' if is_img else f'云端 GPU {res_tag} 无损精修（保原构图、动作与原声）'
        j_note, ref_list = summary, []
        brief = f'【{res_tag}无损精修】{src_brief}'[:8000]
        prompt_col = src_brief
    else:
        renderer = 'flow'
        prec = 'image-bf16' if is_img else 'quantized'
        if is_img:
            src_png = media_mod.path(srv.DATA, src_id, True)
            if src_png.is_file():
                try:
                    src_ref_id = refs_mod.save_bytes(src_png.read_bytes(), srv.DATA, srv.fail)['id']
                except Exception:
                    src_ref_id = ''
            if image_engine == image_routing.AUTO and not src_ref_id:
                srv.fail(409, '精修原图未就绪，未提交生成。')
        if resident:
            if src['visitor'] != visitor:
                srv.fail(403, '请用自己作品库里的视频重拍。')
            shots, summary, usage = guest_video.remaster(src, note, srv.fail)
        else:
            shots, summary, usage = refine.build_remaster_plan(src, note, srv.DATA, srv.KEYS, srv.fail)
        qual = 'refine_pro'
        if is_img:
            eng = image_engine
            if eng == 'flow':
                shots[0]['model'] = strict_flow.IMAGE_MODEL
                msg = f'等待 {strict_flow.IMAGE_NAME} 精修'
            else:
                shots[0].pop('model', None)
                msg = '等待图片接口精修'
            ref_list = [*keep_refs[:3], src_ref_id] if src_ref_id else keep_refs[:4]
            sec, tot = 0, 0
        else:
            eng = 'flow' if resident else 'auto'
            ref_limit = 7 if resident else 6
            ref_list = keep_refs[:ref_limit]
            for sh in shots:
                if sh.get('frame') and not refs_mod.path(srv.DATA, sh['frame']):
                    sh.pop('frame', None)
                if isinstance(sh.get('refs'), list):
                    sh['refs'] = [x for x in sh['refs'] if refs_mod.path(srv.DATA, x)][:ref_limit]
                if not sh.get('frame') and not sh.get('refs') and ref_list:
                    sh['refs'] = list(ref_list)
            if keep_frame and shots and not shots[0].get('frame') and not shots[0].get('refs'):
                shots[0]['frame'] = keep_frame
            msg = '等待 Flow 视频工位重拍' if resident else ('等待 Flow 1080p 高阶精修重拍' if fs['online'] else '等待高阶模型精修重拍')
            sec = sum(int(sh.get('seconds') or 0) for sh in shots) or int(src['seconds'] or 15)
            tot = sec
        brief = f'【高阶精修】{src_brief}'[:8000]
        prompt_col = shots[0]['prompt'][:8000]
        j_note = f'高阶精修：{summary}' + (f'（要求：{note[:80]}）' if note else '')

    t = srv.now()
    with srv.db() as c:
        if resident:
            guest_video.check_refs(c, visitor, ref_list, keep_frame, shots, srv.fail)
        if src_ref_id:
            srv._bind_ref(c, src_ref_id, visitor)
        c.execute(
            """INSERT INTO jobs(precision,visitor,client_ip,id,request,parent,brief,prompt,seconds,total_seconds,state,progress,shots,message,created,updated,quality,route,aspect,renderer,engine,note,frame,refs,slug,strict_flow,guest_flow)
               VALUES(?,?,?,?,?,NULL,?,?,?,?,'queued',0,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (prec, visitor, req_ip, jid, req_id, brief, prompt_col, sec, tot,
             srv.pack(shots), msg, t, t, qual, 'image' if is_img else (src['route'] or 'story'), aspect, renderer, eng, j_note,
             (keep_frame if (mode == 'remaster' and not is_img) else None), srv.pack(ref_list) if ref_list else None, slug, int(eng == 'flow'), int(resident)),
        )
        if usage:
            try:
                usage_ledger.record(c, action='refine_plan', job_id=jid, visitor=visitor, client_ip=req_ip, **usage)
            except Exception:
                pass
        row = c.execute('SELECT * FROM jobs WHERE id=?', (jid,)).fetchone()
        if mode == 'remaster': studio_orders.reserve(c, row, srv)
        db_runtime.mark_write_hint('refine_created', jid, visitor or '__owner__')
        out = {'job': srv.jobrow(row, c=c), 'summary': summary}
    if renderer == 'flow':
        db_runtime.notify_wake(srv.DATA, 'flow')
    elif renderer == 'refine_gpu':
        db_runtime.notify_wake(srv.DATA, 'refine_gpu')
    return h.send(200, out, hdr=extra_hdr)


def handle_refine_prewarm(h, d, srv):
    """Silently signal h3-refine-gpu.service to pre-allocate and warm a GPU when the user opens #refineModal."""
    req_ip = h.headers.get('X-Real-IP') or h.client_address[0]
    with srv.ro_db() as c:
        visitor = h.visitor(c)
    if visitor is not None:
        if guest_video.enabled(srv.DATA):
            return h.send(200, {'ok': True, 'until': 0})
        with srv.db() as c:
            srv._throttle(c, 'refine_prewarm', req_ip, 30, '预热请求过于频繁，请稍后再试。')
    t = srv.now()
    sig_path = srv.DATA / 'refine-prewarm.json'
    tmp = sig_path.with_suffix('.tmp')
    try:
        tmp.write_text(srv.pack({'ts': t, 'until': t + 240}), encoding='utf-8')
        os.replace(tmp, sig_path)
    except OSError:
        tmp.unlink(missing_ok=True)
    db_runtime.notify_wake(srv.DATA, 'refine_gpu')
    return h.send(200, {'ok': True, 'until': t + 240})


def handle_stitch(h, d, cookie_attr, srv, *, film_id=None):
    """Losslessly stitch 2-12 completed videos into a single first-class master video job."""
    import hashlib
    import tempfile
    import uuid
    from pathlib import Path
    import media as media_mod

    raw_ids = d.get('job_ids')
    if not isinstance(raw_ids, list) or not 2 <= len(raw_ids) <= 12:
        srv.fail(400, '请选择 2 至 12 条已完成视频进行拼片')
    jids = [srv.s(x, 100) for x in raw_ids if srv.s(x, 100)]
    if len(jids) < 2:
        srv.fail(400, '至少需要 2 条有效视频')
    tok_map = d.get('tokens') if isinstance(d.get('tokens'), dict) else {}
    crossfade = bool(d.get('crossfade')) or str(d.get('transition') or '').strip().lower() == 'crossfade'
    smooth_audio = (not crossfade) and str(d.get('transition') or '').strip().lower() == 'smooth_audio'
    custom_title = srv.s(d.get('title'), 120)

    extra_hdr = None
    req_ip = h.headers.get('X-Real-IP') or h.client_address[0]
    rows = []
    uniq_ids = list(dict.fromkeys(jids))
    ph = ','.join('?' for _ in uniq_ids)
    with srv.ro_db() as c:
        try:
            visitor = h.visitor(c)
        except srv.Problem:
            new_tok = secrets.token_hex(32)
            visitor = srv.digest(new_tok)
            extra_hdr = {'Set-Cookie': f'h3_vid={new_tok}; Max-Age=15552000' + cookie_attr}
        by_id = {
            r['id']: dict(r)
            for r in c.execute(f'SELECT * FROM jobs WHERE id IN ({ph})', tuple(uniq_ids)).fetchall()
        }
    for sid in jids:
        r = by_id.get(sid)
        tok = srv.s(tok_map.get(sid), 64)
        if not r or (visitor is not None and r['visitor'] != visitor and not srv.valid_watch(sid, tok)):
            srv.fail(404, '包含不存在或无权访问的视频片段')
        if r['state'] != 'done' or (r['precision'] or '') == 'image-bf16' or not media_mod.ready(srv.DATA, r, srv.KEYS):
            srv.fail(409, '所选视频中存在尚未就绪或非视频任务')
        rows.append(r)
    if visitor is not None:
        with srv.db() as c:
            srv._throttle(c, 'public', req_ip, srv.MAX_IP_SUBMISSIONS, '本小时操作较多，请稍后再试。')

    if not media_mod.BUNDLE_SLOTS.acquire(blocking=False):
        srv.fail(429, '正在拼片或打包其他作品，请稍后重试')
    tmp_out = None
    try:
        clips = []
        for r in rows:
            fp = media_mod.ensure_local(srv.DATA, r, srv.KEYS)
            if not fp or not fp.is_file():
                srv.fail(409, '原片尚未同步至本机，请稍后重试')
            clips.append(fp)
        media_dir = srv.DATA / 'media'
        media_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(prefix='put-stitch-', suffix='.part', dir=media_dir, delete=False) as tf:
            tmp_out = Path(tf.name)
        try:
            if smooth_audio:
                import storyboard_export as sb_exp
                info = sb_exp.stitch_smooth_audio(clips, tmp_out)
            else:
                info = media_mod.stitch_lossless(clips, tmp_out, crossfade=crossfade)
        except Exception as exc:
            srv.fail(500, '拼片合成失败，请稍后重试')
        nbytes = tmp_out.stat().st_size
        with tmp_out.open('rb') as f:
            if not media_mod.video_file(f, nbytes):
                srv.fail(500, '拼片输出校验失败')
            f.seek(0)
            sha = hashlib.file_digest(f, 'sha256').hexdigest()
            os.fsync(f.fileno())
        jid = uuid.uuid4().hex
        os.replace(tmp_out, media_mod.path(srv.DATA, jid, False))
        tmp_out = None
    finally:
        if tmp_out:
            tmp_out.unlink(missing_ok=True)
        media_mod.BUNDLE_SLOTS.release()

    total_sec = max(1, int(round(info['duration'])))
    n_clips = len(rows)
    mode_lbl = '无损平滑拼片' if info['mode'] == 'smooth_audio_copy' else ('无损直拼' if info['mode'] == 'stream_copy' else ('转场拼片' if crossfade else '母版拼片'))
    first_brief = (rows[0].get('brief') or rows[0].get('prompt') or '拼接成片').strip()
    brief = (f'【{mode_lbl} · {n_clips}段】' + (custom_title or first_brief))[:8000]
    shots = [
        {'prompt': (r.get('brief') or r.get('prompt') or '')[:400], 'seconds': int(r.get('total_seconds') or r.get('seconds') or 5), 'source_job': r['id']}
        for r in rows
    ]
    aspect = rows[0].get('aspect') or ('portrait' if info['h'] > info['w'] else 'landscape')
    slug_base = rows[0].get('slug') or 'stitch'
    slug = f'{slug_base}-cut'[:72]
    gpu_lbl = f'{mode_lbl} · {n_clips}段'
    msg = f'已完成{mode_lbl}（{n_clips} 段，{info["w"]}×{info["h"]}，共 {total_sec} 秒）'
    t = srv.now()
    with srv.db() as c:
        c.execute(
            """INSERT INTO jobs(precision,visitor,client_ip,id,request,parent,brief,prompt,seconds,total_seconds,state,progress,shots,message,created,updated,quality,route,aspect,renderer,engine,gpu,media_sha,note,slug)
               VALUES('refine-gpu',?,?,?,?,NULL,?,?,?,?,'done',100,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (visitor, req_ip, jid, 'st-' + jid[:24], brief, brief, total_sec, total_sec,
             srv.pack(shots), msg, t, t, 'stitch', 'story', aspect, 'refine_gpu', 'stitch', gpu_lbl, sha, msg, slug),
        )
        row = c.execute('SELECT * FROM jobs WHERE id=?', (jid,)).fetchone()
        if film_id and not c.execute(
                "UPDATE film_runs SET state='done',master=?,updated=?,message='成片已入库' "
                "WHERE id=? AND visitor IS ? AND state='joining' AND master IS NULL",
                (jid,t,film_id,visitor)).rowcount:
            srv.fail(409, '成片状态已变化')
        db_runtime.mark_write_hint('stitch_done', jid, visitor or '__owner__')
        out = {'job': srv.jobrow(row, c=c), 'stitch': info}
    media_mod.PREVIEW_WAKE.set()
    media_mod.GCS_SYNC_WAKE.set()
    return h.send(200, out, hdr=extra_hdr)


def handle_ref_from_job(h, d, cookie_attr, srv):
    """Create a reference image from a completed image job OR the last frame of a completed video job (off SQLite lock)."""
    import media as media_mod
    import refs as refs_mod

    jid = srv.s(d.get('job_id'), 100)
    wtok = srv.s(d.get('watch_token'), 64) or h.headers.get('X-H3-Watch-Token', '')
    watch_ok = srv.valid_watch(jid, wtok)
    extra_hdr = None
    with srv.ro_db() as c:
        # A watch link grants access to this result, not ownership of the receiving browser.
        try:
            visitor = h.visitor(c)
        except srv.Problem:
            new_tok = secrets.token_hex(32)
            visitor = srv.digest(new_tok)
            extra_hdr = {'Set-Cookie': f'h3_vid={new_tok}; Max-Age=15552000' + cookie_attr}
        r = c.execute('SELECT * FROM jobs WHERE id=?', (jid,)).fetchone()
        if not r or (not watch_ok and visitor and r['visitor'] != visitor):
            srv.fail(404, '没有此作品任务')
        if r['state'] != 'done':
            srv.fail(409, '作品尚未就绪')
        row_d = dict(r)
        keep_refs = srv._active_refs(c)
    if not media_mod.ready(srv.DATA, row_d, srv.KEYS):
        srv.fail(409, '作品尚未就绪')

    src = media_mod.ensure_local(srv.DATA, row_d, srv.KEYS)
    if not src or not src.is_file():
        srv.fail(409, '作品尚未就绪')
    if (row_d.get('precision') or '') == 'image-bf16':
        out = refs_mod.copy_file(src, srv.DATA, srv.fail, keep=keep_refs)
    else:
        raw_sec = d.get('at_sec')
        at_sec = None
        if raw_sec is not None and raw_sec != '':
            try:
                v = float(raw_sec)
                if 0.0 <= v <= 600.0:
                    at_sec = v
            except (TypeError, ValueError):
                at_sec = None
        try:
            png_bytes, thumb_data = (
                media_mod.extract_frame_at(src, at_sec=at_sec)
                if at_sec is not None else media_mod.extract_last_frame(src)
            )
        except Exception:
            srv.fail(422, '提取视频画面帧失败，请重试')
        out = refs_mod.save_bytes(png_bytes, srv.DATA, srv.fail, keep=keep_refs)
        if thumb_data:
            out['thumb_data'] = thumb_data
    with srv.db() as c:
        srv._bind_ref(c, out.get('id'), visitor)
    if not (visitor and guest_video.enabled(srv.DATA)):
        srv.bg_workers.prewarm_ref_async(srv.DATA, out.get('id'))
    return h.send(200, out, hdr=extra_hdr)


def handle_job_archive(h, d, srv):
    """Soft-archive or restore a finished/failed/cancelled job without deleting media files."""
    jid = srv.s(d.get('id'), 100)
    if not jid:
        srv.fail(400, '请指定作品编号')
    archived = 1 if d.get('archived', True) else 0
    wtok = srv.s(d.get('watch_token'), 64) or h.headers.get('X-H3-Watch-Token', '')
    watch_ok = srv.valid_watch(jid, wtok)
    with srv.db() as c:
        visitor = None if watch_ok else h.visitor(c)
        r = c.execute('SELECT id, visitor, state FROM jobs WHERE id=?', (jid,)).fetchone()
        if not r or (not watch_ok and visitor and r['visitor'] != visitor):
            srv.fail(404, '没有此作品任务')
        if archived and r['state'] in ('planning', 'queued', 'running'):
            srv.fail(409, '进行中的任务无法归档')
        t = srv.now()
        db_schema.apply_archive_stats(c, [jid], archived, t)
        c.execute('UPDATE jobs SET archived=?, updated=? WHERE id=?', (archived, t, jid))
        db_runtime.mark_write_hint('job_archive', jid, r['visitor'] or '__owner__')
    return h.send(200, {'ok': True, 'id': jid, 'archived': bool(archived)})


def handle_job_archive_batch(h, d, srv):
    """Soft-archive or restore up to 40 finished/failed jobs in one transaction (never deletes files)."""
    raw_ids = d.get('ids')
    if not isinstance(raw_ids, list) or not 1 <= len(raw_ids) <= 40:
        srv.fail(400, '请选择 1 至 40 项作品')
    jids = list(dict.fromkeys(srv.s(x, 100) for x in raw_ids if srv.s(x, 100)))
    if not jids:
        srv.fail(400, '请选择有效作品')
    archived = 1 if d.get('archived', True) else 0
    tok_map = d.get('tokens') if isinstance(d.get('tokens'), dict) else {}
    t = srv.now()
    changed, skipped = [], []
    ph = ','.join('?' for _ in jids)
    with srv.db() as c:
        try:
            visitor = h.visitor(c)
        except srv.Problem:
            visitor = '__unauth__'
        by_id = {
            r['id']: r
            for r in c.execute(f'SELECT id, visitor, state FROM jobs WHERE id IN ({ph})', tuple(jids)).fetchall()
        }
        for jid in jids:
            wtok = srv.s(tok_map.get(jid), 64)
            watch_ok = srv.valid_watch(jid, wtok)
            if visitor == '__unauth__' and not watch_ok:
                skipped.append(jid)
                continue
            r = by_id.get(jid)
            if not r or (not watch_ok and visitor is not None and r['visitor'] != visitor):
                skipped.append(jid)
                continue
            if archived and r['state'] in ('planning', 'queued', 'running'):
                skipped.append(jid)
                continue
            changed.append(jid)
        if changed:
            cph = ','.join('?' for _ in changed)
            db_schema.apply_archive_stats(c, changed, archived, t)
            c.execute(f'UPDATE jobs SET archived=?, updated=? WHERE id IN ({cph})', (archived, t, *changed))
            db_runtime.mark_write_hint('job_archive_batch', changed[0], visitor if visitor not in (None, '__unauth__') else '__owner__')
    if not changed:
        srv.fail(409, '所选作品均不可归档或无权操作')
    return h.send(200, {'ok': True, 'ids': changed, 'skipped': skipped, 'archived': bool(archived)})


def handle_job_qa(h, d, srv):
    """Run or return Gemini Decisions multimodal QA for a completed job."""
    jid = srv.s(d.get('id'), 100)
    if not jid:
        srv.fail(400, '请指定作品编号')
    wtok = srv.s(d.get('watch_token'), 64) or h.headers.get('X-H3-Watch-Token', '')
    watch_ok = srv.valid_watch(jid, wtok)
    with srv.ro_db() as c:
        visitor = None if watch_ok else h.visitor(c)
        r = c.execute('SELECT id, visitor, state FROM jobs WHERE id=?', (jid,)).fetchone()
        if not r or (not watch_ok and visitor and r['visitor'] != visitor):
            srv.fail(404, '没有此作品任务')
        if r['state'] != 'done':
            srv.fail(409, '仅已完成作品支持自动质检')
    res = srv.decision_qa.evaluate_job(
        srv.db,
        srv.ro_db,
        srv.DATA,
        jid,
        force=bool(d.get('force')),
        resolution=srv.s(d.get('resolution'), 16) or 'low',
    )
    if not res.get('ok'):
        srv.fail(503, f"质检暂不可用：{res.get('skipped') or res.get('error') or 'unknown'}")
    return h.send(200, {'ok': True, 'id': jid, 'cached': bool(res.get('cached')), 'qa': res.get('qa')})


def handle_job_qa_backfill(h, d, srv):
    """Owner/admin concurrent batch backfill of Gemini Decisions visual QA on recent unscored completed jobs."""
    with srv.ro_db() as c:
        h.session(c)
        lim = max(1, min(20, int(d.get('limit') or 12)))
        rows = c.execute(
            "SELECT id FROM jobs WHERE state='done' AND archived=0 AND qa_json IS NULL "
            "ORDER BY created DESC LIMIT ?",
            (lim,),
        ).fetchall()
    jids = [r['id'] for r in rows]
    res_mode = srv.s(d.get('resolution'), 16) or 'low'
    items, counts, total_usd = [], {'PASS': 0, 'REVIEW': 0, 'REJECT': 0}, 0.0
    stopped = ''
    if jids:
        cap_ev = threading.Event()

        def _eval_one(jid):
            if cap_ev.is_set():
                return jid, {'ok': False, 'skipped': 'daily_cap_reached'}
            ev = srv.decision_qa.evaluate_job(srv.db, srv.ro_db, srv.DATA, jid, resolution=res_mode)
            if not ev.get('ok') and ev.get('skipped') == 'daily_cap_reached':
                cap_ev.set()
            return jid, ev

        workers = min(5, max(1, len(jids)))
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix='qa-bf') as pool:
            results = list(pool.map(_eval_one, jids))
        for jid, ev in results:
            if not ev.get('ok'):
                if ev.get('skipped') == 'daily_cap_reached':
                    stopped = 'daily_cap_reached'
                continue
            qa = ev.get('qa') or {}
            v = str(qa.get('verdict') or 'PASS')
            if v in counts:
                counts[v] += 1
            total_usd += float(qa.get('cost_usd') or 0.0)
            items.append({'id': jid, 'verdict': v, 'score': qa.get('score'), 'flags': qa.get('flags') or []})
    return h.send(200, {
        'ok': True,
        'evaluated': len(items),
        'counts': counts,
        'total_cost_usd': round(total_usd, 6),
        'stopped': stopped,
        'items': items,
    })


def handle_prompt_preflight(h, d, srv):
    """Fast pre-submit prompt safety & text-leak preflight via Gemini Decisions (fail-open)."""
    prompt = srv.s(d.get('prompt'), 8000)
    if not prompt:
        srv.fail(400, '请输入待预检的提示词')
    kind = d.get('kind') if d.get('kind') in ('video', 'image') else 'video'
    req_ip = h.headers.get('X-Real-IP') or h.client_address[0]
    is_admin = False
    with srv.ro_db() as c:
        try:
            visitor = h.visitor(c)
            is_admin = (visitor is None)
        except srv.Problem:
            visitor = None
    if not is_admin:
        with srv.db() as c:
            srv._throttle(c, 'preflight', req_ip, srv.MAX_IP_DIRECTOR * 4, '预检请求较频繁，请稍后再试。')
    try:
        res = srv.decision_qa.check_prompt_preflight(
            srv.db,
            srv.ro_db,
            prompt,
            kind=kind,
            has_refs=bool(d.get('has_refs')),
            visitor=visitor,
            client_ip=req_ip,
        )
    except Exception as exc:
        res = {'ok': True, 'skipped': f'error:{type(exc).__name__}'}
    return h.send(200, res)
