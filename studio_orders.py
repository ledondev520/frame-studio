"""Admission, repeat requests and visitor allowances. All changes use the order's write transaction."""
import hashlib
import json
import re
import secrets
import uuid

import db_runtime
import director
import flow_retry
import guest_video
import image_routing
import media_returns
import refs
import strict_flow

ACTIVE = ('planning', 'queued', 'running')
DEFAULTS = dict(invite_only=False, personal=300, shared=900, reserve=True)
REQUEST = re.compile('[a-zA-Z0-9-]{16,100}')


def setup(c):
    c.executescript("""
    CREATE TABLE IF NOT EXISTS studio_preferences(id INTEGER PRIMARY KEY, settings TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS guest_passes(hash TEXT PRIMARY KEY, expires INTEGER, visitor TEXT UNIQUE, redeemed INTEGER);
    CREATE TABLE IF NOT EXISTS guest_budget(job TEXT PRIMARY KEY, visitor TEXT, day INTEGER, points INTEGER);
    CREATE INDEX IF NOT EXISTS budget_day ON guest_budget(day,visitor);
    CREATE TABLE IF NOT EXISTS order_keys(request TEXT PRIMARY KEY, scope TEXT, spec TEXT, original TEXT, job TEXT);
    CREATE INDEX IF NOT EXISTS order_spec ON order_keys(scope,spec);
    CREATE TABLE IF NOT EXISTS station_jobs(job TEXT PRIMARY KEY, lane INTEGER, claimed INTEGER);
    CREATE INDEX IF NOT EXISTS station_recent ON station_jobs(lane,claimed DESC);
    CREATE TABLE IF NOT EXISTS film_runs(id TEXT PRIMARY KEY, board TEXT, visitor TEXT, state TEXT,
        plan TEXT NOT NULL, created INTEGER, updated INTEGER, message TEXT, master TEXT, ip TEXT, version TEXT);
    CREATE UNIQUE INDEX IF NOT EXISTS film_active ON film_runs(board) WHERE state IN ('working','joining');
    CREATE INDEX IF NOT EXISTS film_owner ON film_runs(visitor,created DESC);
    """)


def config(c):
    row = c.execute("SELECT settings FROM studio_preferences WHERE id=1").fetchone()
    return {**DEFAULTS, **(json.loads(row[0]) if row else {})}


def today(t):
    return (int(t) + 28800) // 86400


def budget(c, visitor, t):
    # A failed job with an uncertain click still occupies its reservation.
    total, mine = c.execute("""
        SELECT coalesce(sum(points),0),coalesce(sum(CASE WHEN b.visitor=? THEN points END),0)
        FROM guest_budget b JOIN jobs j ON j.id=b.job
        WHERE b.day=? AND (j.state NOT IN ('failed','cancelled')
          OR EXISTS(SELECT 1 FROM flow_handoffs h WHERE h.job=j.id AND h.armed_at IS NOT NULL
            AND NOT EXISTS(SELECT 1 FROM flow_no_output n WHERE n.ticket=h.id))
          OR EXISTS(SELECT 1 FROM usage_events u WHERE u.job_id=j.id AND u.action='render_video'))
        """, (visitor, today(t))).fetchone()
    # Count completed resident work from earlier on the rollout day as well.
    t0 = today(t)*86400-28800
    past = c.execute("""SELECT coalesce(sum(u.flow_credits),0),
             coalesce(sum(CASE WHEN j.visitor=? THEN u.flow_credits END),0)
        FROM usage_events u JOIN jobs j ON j.id=u.job_id
        WHERE u.ts>=? AND u.action='render_video' AND j.guest_flow=1
          AND NOT EXISTS(SELECT 1 FROM guest_budget b WHERE b.job=j.id)""",(visitor,t0)).fetchone()
    return total+past[0], mine+past[1]


def access(c, visitor, srv):
    cfg = config(c)
    allowed = not cfg['invite_only'] or bool(c.execute(
        "SELECT 1 FROM guest_passes WHERE visitor=?", (visitor,)).fetchone())
    total, used = budget(c, visitor, srv.now())
    return dict(allowed=allowed, used=used, limit=cfg['personal'],
                remaining=max(0, min(cfg['shared']-total, cfg['personal']-used)))


def admit_guest(c, visitor, srv):
    if visitor and config(c)['invite_only'] and not c.execute(
            "SELECT 1 FROM guest_passes WHERE visitor=?", (visitor,)).fetchone():
        srv.fail(403, '请先在工作台输入邀请码。尚未提交生成。')


def reserve(c, job, srv):
    visitor = job['visitor']
    if not visitor:
        return
    admit_guest(c, visitor, srv)
    if not guest_video.pinned(job):
        return
    cost = sum(director.flow_credits(sh['seconds']) for sh in json.loads(job['shots']))
    if cost <= 0 or cost > access(c, visitor, srv)['remaining']:
        srv.fail(429, '今日访客视频积分不足，未创建任务。北京时间零点恢复。')
    c.execute("INSERT INTO guest_budget VALUES(?,?,?,?)",
              (job['id'], visitor, today(srv.now()), cost))


def settings_http(h, path, data, srv):
    with (srv.ro_db() if h.command=='GET' else srv.db()) as c:
        if path == '/api/admin/guest-policy':
            h.session(c)
            if data.get('issue') is True:
                code = secrets.token_hex(8).upper()
                expires = srv.now()+7*86400
                c.execute("DELETE FROM guest_passes WHERE visitor IS NULL AND expires<=?", (srv.now(),))
                c.execute("INSERT INTO guest_passes(hash,expires) VALUES(?,?)", (srv.digest(code), expires))
                result = dict(code=code, expires=expires)
            else:
                if any(type(data.get(k)) is not type(v) for k, v in DEFAULTS.items()) or not (
                        0 <= data['personal'] <= data['shared'] <= 1000000):
                    srv.fail(400, '请输入有效的个人与总预算，个人额度不能超过总预算。')
                result = {k: data[k] for k in DEFAULTS}
                c.execute("INSERT OR REPLACE INTO studio_preferences VALUES(1,?)", (srv.pack(result),))
        else:
            visitor = h.visitor(c)
            if not visitor:
                return h.send(200, dict(owner=True))
            if h.command == 'POST':
                code = srv.s(data.get('code'), 64).upper()
                if not c.execute("SELECT 1 FROM guest_passes WHERE visitor=?", (visitor,)).fetchone():
                    if not c.execute("""UPDATE guest_passes SET visitor=?,redeemed=?
                            WHERE hash=? AND visitor IS NULL AND expires>?""",
                            (visitor, srv.now(), srv.digest(code), srv.now())).rowcount:
                        srv.fail(400, '邀请码无效、已使用或已过期。')
            result = access(c, visitor, srv)
    return h.send(200, result)


def validate_refs(c, visitor, values, srv):
    for rid in values:
        if not rid:
            continue
        if not refs.path(srv.DATA, rid) or (visitor and not c.execute(
                "SELECT 1 FROM ref_owners WHERE id=? AND visitor=?", (rid, visitor)).fetchone()):
            srv.fail(409, '原素材已过期或不可用，请重新上传。未改用纯文字生成。')


def original(c, data, visitor, handler, srv):
    """Copy the persisted recipe only. Do not hydrate a slim UI job or snap it to composer presets."""
    src = c.execute('SELECT * FROM jobs WHERE id=? AND visitor IS ?',
                    (srv.s(data.get('retry_original'), 32), visitor)).fetchone()
    if not src:
        srv.fail(404, '找不到原单')
    if src['state'] in ACTIVE:
        return src, False
    if src['state'] not in ('failed', 'cancelled', 'done') or src['quality'] in (
            'stitch', 'refine_pro', 'refine_upscale', 'refine_2k', 'refine_4k'):
        srv.fail(409, '请从原制作工具继续操作。')
    if flow_retry.image_hold(c, src['id'], srv.now()):
        srv.fail(409, flow_retry.PENDING)
    shots = json.loads(src['shots'] or '[]')
    image = src['precision'] == 'image-bf16'
    if not shots or (not image and sum(s['seconds'] for s in shots) != src['seconds']):
        srv.fail(409, '原分镜不完整，请编辑后再提交。')
    if not image and (src['engine'] not in ('auto','flow') or src['renderer'] != 'flow'):
        srv.fail(409, '该视频的原通道不适用，请从原制作工具继续。')
    if image and src['engine'] == 'flow' and image_routing.enabled(srv.DATA):
        srv.fail(409, '此历史图片使用会员通道，未转付费。请编辑后选择图片通道。')
    if src['parent'] and not c.execute("SELECT 1 FROM jobs WHERE id=? AND state='done' AND visitor IS ?",
                                       (src['parent'], visitor)).fetchone():
        srv.fail(409, '续拍原片不可用。')
    ids = [src['frame'], *json.loads(src['refs'] or '[]')]
    for sh in shots:
        ids.extend([sh.get('frame'), sh.get('end_frame'), *(sh.get('refs') or [])])
    validate_refs(c, visitor, ids, srv)
    if visitor:
        srv._throttle(c, 'public', handler.headers.get('X-Real-IP') or handler.client_address[0],
                      srv.MAX_IP_SUBMISSIONS, '本小时提交较多，请稍后再试。')
        if c.execute("SELECT count(*) FROM jobs WHERE visitor=? AND state IN ('planning','queued','running')",
                     (visitor,)).fetchone()[0] >= srv.MAX_VISITOR_PENDING:
            srv.fail(429, '请等当前任务完成后再试。')
    if c.execute("SELECT count(*) FROM jobs WHERE state IN ('planning','queued','running')").fetchone()[0] >= srv.MAX_PENDING:
        srv.fail(429, '队列已满，请稍后再试')
    if not image and visitor and not guest_video.enabled(srv.DATA):
        srv.fail(409, '访客视频通道暂未开放。')
    engine = src['engine'] if image else 'flow'
    if image:
        engine = image_routing.resolve(srv.DATA, engine, ids, None, srv.fail)
        srv.pick_renderer(c, 'image', visitor, None, engine)
    jid, t = uuid.uuid4().hex, srv.now()
    fields = 'visitor,precision,brief,prompt,seconds,total_seconds,shots,parent,quality,aspect,route,audio_mode,frame,refs,slug'
    c.execute(f"""INSERT INTO jobs({fields},id,request,state,message,created,updated,progress,renderer,engine,
                    strict_flow,guest_flow,client_ip)
            SELECT {fields},?,?,'queued','按原规格排队',?,?,0,'flow',?,?,?,? FROM jobs WHERE id=?""",
              (jid, data['request_id'], t, t, engine, int(engine=='flow'), int(bool(visitor) and not image),
               handler.headers.get('X-Real-IP') or handler.client_address[0], src['id']))
    if src['state']=='failed':
        media_returns.bind(handler, c, {}, jid, visitor, src['id'])
    db_runtime.mark_write_hint('job_created', jid, visitor or '__owner__')
    return c.execute('SELECT * FROM jobs WHERE id=?', (jid,)).fetchone(), True


def spec_hash(c, srv, visitor, payload, jobs):
    # Uploading the same frame a second time allocates a new file ID.
    # Match content only for assets already accessible to this caller.
    def identity(rid):
        if not isinstance(rid,str) or not re.fullmatch('[0-9a-f]{32}',rid):
            return rid
        if visitor and not c.execute('SELECT 1 FROM ref_owners WHERE id=? AND visitor IS ?',
                                     (rid,visitor)).fetchone():
            return rid
        path = refs.path(srv.DATA,rid)
        if path:
            try:
                return {'file':srv._cached_ref_hash(path)}
            except OSError:
                pass
        return rid

    def normalized(data):
        if not isinstance(data,dict):
            return data
        obj = dict(data)
        for k in ('frame','end_frame'):
            if k in obj:
                obj[k] = identity(obj[k])
        if isinstance(obj.get('refs'),list) and len(obj['refs'])<=7:
            obj['refs'] = [identity(r) for r in obj['refs']]
        return obj

    body = normalized(payload)
    if isinstance(body.get('shots'),list) and len(body['shots'])<=12:
        body['shots'] = [normalized(s) for s in body['shots']]
    return hashlib.sha256(json.dumps([jobs,body],sort_keys=True).encode()).hexdigest()


def submit(handler, c, data, visitor, srv, *, jobs=False):
    """Replay identical client requests and coalesce only matching active requests in the same library."""
    req = srv.s(data.get('request_id'), 100)
    retry = 'retry_original' in data
    create = srv.Handler._handle_jobs_post if jobs else srv.Handler._handle_create
    if not REQUEST.fullmatch(req):
        srv.fail(400, '请求编号无效')
    scope = visitor or 'owner'
    payload = {k:v for k,v in data.items() if k!='request_id'}
    original_hash = hashlib.sha256(json.dumps([jobs,payload],sort_keys=True).encode()).hexdigest()
    key = c.execute("SELECT * FROM order_keys WHERE request=?", (req,)).fetchone()
    if not key and not retry and not (guest_video.enabled(srv.DATA) or image_routing.enabled(srv.DATA)):
        admit_guest(c,visitor,srv)
        return create(handler,c,data,visitor)
    if key and (key['scope']!=scope or key['original']!=original_hash):
        srv.fail(409, '请求已关联其他内容。')
    if key:
        j = c.execute('SELECT * FROM jobs WHERE id=? AND visitor IS ?', (key['job'],visitor)).fetchone()
        if not j:
            srv.fail(409, '原单不可用，请核对历史记录。')
        return dict(job={**srv.jobrow(j,c=c),**strict_flow.receipt(c,j)},linked=True), False
    if c.execute("SELECT 1 FROM jobs WHERE request=?", (req,)).fetchone():
        if retry:
            srv.fail(409,'请求已关联其他内容。')
        return create(handler,c,data,visitor)
    admit_guest(c, visitor, srv)
    coalesce = not any(k in data for k in ('return_key','resume_of','retry_image')) and not (
        req.startswith(('feimu-probe-', 'feimu-resume-')))
    spec = spec_hash(c,srv,visitor,payload,jobs) if coalesce else None
    if spec:
        matched = c.execute("""SELECT j.* FROM order_keys k JOIN jobs j ON j.id=k.job
            WHERE k.scope=? AND j.visitor IS ? AND k.spec=?
              AND j.state IN ('planning','queued','running') LIMIT 1""", (scope,visitor,spec)).fetchone()
        if matched:
            c.execute('INSERT INTO order_keys VALUES(?,?,?,?,?)',(req,scope,spec,original_hash,matched['id']))
            return dict(job={**srv.jobrow(matched, c=c), **strict_flow.receipt(c,matched)}, linked=True), False
    if retry:
        if jobs or set(data) != {'request_id','retry_original'}:
            srv.fail(409, '请仅指定原单。')
        row, wake = original(c, data, visitor, handler, srv)
        response = dict(job={**srv.jobrow(row, c=c), **strict_flow.receipt(c,row)}, linked=not wake)
    else:
        response, wake = create(handler, c, data, visitor)
        row = c.execute('SELECT * FROM jobs WHERE id=?', (response['job']['id'],)).fetchone()
    if not response.get('linked'):
        reserve(c, row, srv)
    c.execute('INSERT INTO order_keys VALUES(?,?,?,?,?)', (req,scope,spec,original_hash,row['id']))
    return response, wake
