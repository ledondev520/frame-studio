"""Unified multi-pipeline lifecycle telemetry, jobrow projection, and live /api/admin/live snapshot (clean90).

Extracts heavy jobrow projection and live operations introspection out of server.py so server.py stays well below
the 1000-line ceiling while Flow, H3 GPU, GPU refinement, and cloud packager expose consistent structured telemetry.
"""
import json
import re
import sqlite3

import checkpoints
import decision_qa
import director
import fleet
import flow_retry
import media
import packager
import preparation
import refine
import sampling
import studio_stations

_SHOT_PROGRESS_RE = re.compile(r'(?:正在)?生成第\s*(\d+)\s*\/\s*(\d+)\s*镜')
_SAFETY_PROMPT_RE = re.compile(
    r'content[_ -]?blocked|sensitive\s+words|input\s+blocked|prompt.*violat|创意触发了模型安全策略|模型安全策略限制|敏感词|违禁词',
    re.I,
)
_SAFETY_OUTPUT_RE = re.compile(
    r'safety|prohibited|content[_ -]?policy|moderation|policy\s*violation|violated.*policy|filtered\s+out|'
    r'blocked\s+by|unsafe|harmful|nsfw|recitation|responsible\s+ai|拒绝了这段内容|安全策略|安全审核|安全拦截|内容安全',
    re.I,
)
_QUOTA_RE = re.compile(
    r'HTTP\s*429|\b429\b|rate[_ -]?limit|too many requests|resource[_ -]?exhausted|insufficient[_ -]?quota|'
    r'quota|billing|limit reached|繁忙|限流|排回队尾|额度',
    re.I,
)
_UNCONFIRMED_RE = re.compile(
    r'上次生成结果还未确认|同一素材已有未确认|结果待核对|网页接管未完成.*(?:no-match|uncertain)',
    re.I,
)


def flow_cooldown_summary(accounts, now_ts):
    """Extract active Flow account cooldown deadline and reason without failing on partial payloads."""
    if not isinstance(accounts, list) or not accounts:
        return 0, ''
    online_ready = 0
    cooling = []
    for ac in accounts:
        if not isinstance(ac, dict):
            continue
        cu = int(ac.get('cooling_until') or 0)
        if cu > now_ts:
            cooling.append((cu, str(ac.get('cooldown_reason') or '通道冷却中')[:60]))
        elif ac.get('online'):
            online_ready += 1
    if not cooling:
        return 0, ''
    # If all accounts are cooling, return earliest unlock; if partial cooling, report earliest active cooldown.
    cooling.sort(key=lambda item: item[0])
    soonest_until, reason = cooling[0]
    if online_ready > 0:
        return 0, ''
    return soonest_until, reason


def handoff_hold_until(c, jid, now_ts):
    """Return unlock epoch if job has any unconfirmed 24h Flow handoff lock (covers both images and videos)."""
    if c is None or not jid:
        return 0
    try:
        return int(flow_retry.image_hold(c, jid, now_ts) or 0)
    except sqlite3.Error:
        return 0


def classify_retry_class(state, raw_msg, blocked_until, cooling_until, now_ts):
    if state not in ('failed', 'cancelled'):
        return ''
    msg = str(raw_msg or '')
    if (blocked_until and blocked_until > now_ts) or _UNCONFIRMED_RE.search(msg):
        return 'unconfirmed'
    if _SAFETY_PROMPT_RE.search(msg):
        return 'safety_prompt'
    if _SAFETY_OUTPUT_RE.search(msg):
        return 'safety_output'
    if cooling_until and cooling_until > now_ts and _QUOTA_RE.search(msg):
        return 'cooldown'
    if _QUOTA_RE.search(msg):
        return 'quota'
    return 'transient'


def build_job_telemetry(x, raw_msg, now_ts, flow_cooling_until=0, flow_video_api=False):
    """Attach structured stage_code, progress_pct, shot counters, cooldown/lock deadlines, and fallback hints."""
    st = str(x.get('state') or '')
    renderer = str(x.get('renderer') or 'h3')
    refine_mode = str(x.get('refine_mode') or '')
    is_refine = renderer == 'refine_gpu' or bool(refine_mode)
    pipeline = 'refine' if is_refine else ('flow' if renderer == 'flow' else 'h3')
    msg = str(raw_msg or '')
    shots = x.get('shots') or []
    shot_total = len(shots) if isinstance(shots, list) and len(shots) > 0 else (1 if x.get('kind') == 'image' else None)
    shot_cur = None

    samples = x.get('sampling') or []
    if isinstance(samples, list) and samples:
        try:
            shot_cur = max(int(s.get('shot') or 0) for s in samples) or None
        except (TypeError, ValueError):
            shot_cur = None
    if shot_cur is None:
        m = _SHOT_PROGRESS_RE.search(msg)
        if m:
            shot_cur = int(m.group(1))
            shot_total = int(m.group(2))

    prep = x.get('preparation') or []
    blocked_until = int(x.get('retry_blocked_until') or 0)
    cooling_until = int(flow_cooling_until or 0) if renderer == 'flow' else 0

    if st == 'planning':
        stage_code, stage_index = 'planning', 0
    elif st == 'queued':
        if prep or ('唤醒' in msg or '加载模型' in msg or '准备模型' in msg or '启动' in msg):
            stage_code, stage_index = 'gpu_wake', 1
        elif cooling_until > now_ts:
            stage_code, stage_index = 'cooling', 1
        else:
            stage_code, stage_index = 'queued', 1
    elif st == 'running':
        if '拼接' in msg or '合成' in msg:
            stage_code, stage_index = 'stitching', 3
        elif '保存' in msg or '上传' in msg or '回传' in msg or int(x.get('progress') or 0) >= 94:
            stage_code, stage_index = 'saving', 3
        elif is_refine and ('准备' in msg or '唤醒' in msg or '启动' in msg):
            stage_code, stage_index = 'gpu_wake', 1
        else:
            stage_code, stage_index = 'rendering', 2
    elif st == 'done':
        if x.get('media_ready'):
            stage_code, stage_index = 'done', 4
        else:
            stage_code, stage_index = 'saving', 3
    elif st == 'cancelled':
        stage_code, stage_index = 'cancelled', 0
    else:
        stage_code, stage_index = 'failed', 0

    retry_class = classify_retry_class(st, msg, blocked_until, cooling_until, now_ts)
    fallback_engine = ''
    if not x.get('member_video') and retry_class in ('quota', 'cooldown') and x.get('kind') == 'video' and renderer == 'flow':
        if flow_video_api and x.get('engine') != 'api':
            fallback_engine = 'api'
        elif not x.get('frame') and not x.get('refs'):
            fallback_engine = 'h3'

    return {
        'pipeline': pipeline,
        'stage_code': stage_code,
        'stage_index': stage_index,
        'progress_pct': max(0, min(100, int(x.get('progress') or 0))),
        'shot_cur': shot_cur,
        'shot_total': shot_total,
        'cooling_until': cooling_until if cooling_until > now_ts else 0,
        'retry_blocked_until': blocked_until if blocked_until > now_ts else 0,
        'retry_class': retry_class,
        'fallback_engine': fallback_engine,
    }


def _read_flow_hints(c, srv, now_ts, fleet_ctx=None):
    """Cheap per-request cached lookup of Flow cooldown & video_api availability."""
    if fleet_ctx is not None and '_flow_hints' in fleet_ctx:
        return fleet_ctx['_flow_hints']
    cooling_until, video_api = 0, False
    if c is not None:
        try:
            fs = srv.flow_state(c, public=False)
            cooling_until = int(fs.get('cooling_until') or 0)
            video_api = bool(fs.get('video_api'))
        except Exception:
            pass
    hints = (cooling_until, video_api)
    if fleet_ctx is not None:
        fleet_ctx['_flow_hints'] = hints
    return hints


def build_jobrow(srv, r, internal=False, c=None, slim=False, fleet_ctx=None, now_ts=None):
    t = srv.now() if now_ts is None else now_ts
    rkeys = r.keys()
    x = {k: r[k] for k in ('id', 'prompt', 'seconds', 'state', 'progress', 'message', 'created', 'updated', 'gpu')}
    x['precision'] = r['precision'] or 'quantized'
    x['kind'] = 'image' if x['precision'] == 'image-bf16' else 'video'
    x['aspect'] = r['aspect'] or 'landscape'
    raw_shots = json.loads(r['shots'])
    x['audio_mode'] = r['audio_mode'] or 'original'
    x['quality'] = r['quality'] or 'standard'
    x['result_url'] = r['result'] or ''
    x['parent'] = r['parent'] or ''
    x['brief'] = r['brief'] or r['prompt']
    if internal:
        x['shots'] = raw_shots
    else:
        x['shots'], was_slim = srv._public_shots(raw_shots, x['kind'] == 'image', slim=slim)
        if was_slim:
            x['shots_slim'] = True
        if slim and x['prompt'] == x['brief']:
            x.pop('prompt', None)
    x['media_ready'] = media.ready(srv.DATA, r, srv.KEYS) if r['state'] == 'done' else False
    x['media_ver'] = (r['media_sha'] or '')[:12] if x['media_ready'] else ''
    x['preview_status'] = (media.preview_status(srv.DATA, r, srv.KEYS) if x['kind'] != 'image' else None) if x['media_ready'] else None
    x['total_seconds'] = (r['total_seconds'] if 'total_seconds' in rkeys else None) or r['seconds']
    x['append_source'] = bool(x['parent'] and x['total_seconds'] > x['seconds'])
    x['route'] = r['route']
    x['model'] = r['director_model']
    x['renderer'] = r['renderer'] if r['renderer'] in ('flow', 'refine_gpu') else ('flow' if x['kind'] == 'image' else 'h3')
    x['engine'] = (r['engine'] if 'engine' in rkeys else None) or 'auto'
    if r['state'] == 'running' and 'wid' in rkeys and r['wid'] == 'flow:ego':
        x['browser_handoff'] = True
    x['note'] = r['note'] or ''
    x['frame'] = bool(r['frame'])
    x['refs'] = len(json.loads(r['refs'] or '[]')) if r['refs'] else 0
    if x['refs'] and flow_retry.can_retry_image(r):
        x['retry_flow_image'] = True
        if c is not None and (until := flow_retry.image_hold(c, r['id'], t)):
            x['retry_blocked_until'] = until
            x['message'] = flow_retry.PENDING
        elif c is not None and flow_retry.active_image(c, r):
            x['retry_in_progress'] = True
            x['message'] = flow_retry.ACTIVE
    elif not internal and c is not None and x['renderer'] == 'flow' and r['state'] in ('failed', 'cancelled'):
        until = handoff_hold_until(c, r['id'], t)
        if until > t:
            x['retry_blocked_until'] = until
    x['qa'] = decision_qa.parse_qa(r['qa_json']) if 'qa_json' in rkeys else None
    x['can_upscale'] = refine.source_can_upscale(r)
    x['refine_mode'] = 'upscale' if x['quality'] in ('refine_upscale', 'refine_2k', 'refine_4k') else ('remaster' if x['quality'] == 'refine_pro' else '')
    x['refine_res'] = '4k' if x['quality'] == 'refine_4k' else ('2k' if x['quality'] == 'refine_2k' else '')
    if not internal and x['kind'] == 'image' and x['state'] == 'done' and x['gpu']:
        x['note'] = re.split(r'(?m)^Flow 不可用（', x['note'], maxsplit=1)[0].rstrip()
    x['credits'] = sum(director.flow_credits(sh.get('seconds') or 0) for sh in raw_shots if isinstance(sh, dict)) if x['renderer'] == 'flow' and x['kind'] == 'video' and x['engine'] != 'api' else 0
    if not internal:
        x['watch_token'] = srv.watch_token(r['id'])
        x['download_name'] = media.download_name(r)
    if not internal and c is not None and x['renderer'] == 'h3':
        if r['state'] in ('planning', 'queued', 'running'):
            dev = r['wid'].partition('/')[0] if r['state'] == 'running' and r['wid'] else None
            if fleet_ctx is not None and dev is None:
                x['preparation'] = [p for p in fleet_ctx['prep'] if p['mode'] == x['precision']]
            else:
                x['preparation'] = preparation.visible(c, t, x['precision'], dev)
        x['recovering'] = (r['state'] == 'queued' and (r['tries'] or 0) > 0) or (r['state'] == 'running' and t - (r['updated'] or t) > fleet.FRESH)
        if r['state'] == 'running':
            x['sampling'] = sampling.visible(c, r, t)
            if x['recovering']:
                x['message'] = '任务回报中断，正在检查 GPU；确认失联后自动重新调度'
    if internal:
        x['checkpoint_spec'] = checkpoints.spec(r)
        x['shots'] = [{**shot, 'prompt': shot.get('h3_prompt') or shot['prompt']} for shot in x['shots']]
        x['lease_token'] = r['lease']
        if r['route'] in director.ROUTES:
            x['prompt'] += '。镜头指导：' + director.ROUTES[r['route']]
    if c is not None and r['state'] == 'queued' and x['renderer'] == 'h3':
        pos = fleet_ctx['positions'].get(r['id'], 1) if fleet_ctx is not None else fleet.queue_position(c, r, t)
        x['queue_position'] = pos
        x['message'] = fleet.wait_message(c, r['precision'] or 'quantized', t, r, pos=pos, ctx=fleet_ctx) or x['message']
        if x.get('recovering'):
            x['message'] = 'GPU 断线，自动恢复中 · ' + x['message']
    if not internal:
        if c is not None and x['state']=='queued' and x['renderer']=='flow' and x['kind']=='video':
            x.update(studio_stations.estimate(c, srv.DATA, t, fleet_ctx).get(x['id'], {}))
        x['member_video'] = bool(x['kind']=='video' and (x['engine']=='flow' or ('guest_flow' in rkeys and r['guest_flow'])))
        f_cool, f_vapi = _read_flow_hints(c, srv, t, fleet_ctx=fleet_ctx)
        x['telemetry'] = build_job_telemetry(x, x.get('message'), t, flow_cooling_until=f_cool, flow_video_api=f_vapi)
    return x


def build_worker_status(srv, wr, c=None, fleet_ctx=None, now_ts=None):
    t = srv.now() if now_ts is None else now_ts
    out = {'online': bool(wr and t - wr['seen'] < 100), 'gpu': wr['gpu'] if wr else None, 'seen': wr['seen'] if wr else None}
    if c is not None:
        out.update(fleet.cluster_summary(c, t, ctx=fleet_ctx))
    return out


def build_admin_live(c, srv, now_ts=None):
    """Read-only live operations snapshot for /api/admin/live (active queue, GPU fleet, Flow cooldowns, holds, pack_jobs)."""
    t = srv.now() if now_ts is None else now_ts
    fleet_ctx = fleet.state_context(c, t)
    wr = c.execute('SELECT gpu, seen FROM workers ORDER BY seen DESC LIMIT 1').fetchone()
    worker = build_worker_status(srv, wr, c, fleet_ctx=fleet_ctx, now_ts=t)
    worker['preparation'] = preparation.visible(c, t)
    flow = srv.flow_state(c, public=False)

    active_rows = c.execute(
        "SELECT rowid, * FROM jobs WHERE state IN ('planning','queued','running') AND archived=0 "
        "ORDER BY CASE state WHEN 'running' THEN 0 WHEN 'planning' THEN 1 ELSE 2 END, updated DESC LIMIT 40"
    ).fetchall()
    active_jobs = []
    counts = {'planning': 0, 'queued': 0, 'running': 0, 'failed_24h': 0}
    for r in active_rows:
        st = str(r['state'] or '')
        if st in counts:
            counts[st] += 1
        jr = build_jobrow(srv, r, c=c, slim=True, fleet_ctx=fleet_ctx, now_ts=t)
        active_jobs.append({
            'id': jr['id'],
            'kind': jr['kind'],
            'state': jr['state'],
            'renderer': jr['renderer'],
            'gpu': jr.get('gpu') or '',
            'brief': str(jr.get('brief') or '')[:64],
            'progress': int(jr.get('progress') or 0),
            'queue_position': jr.get('queue_position'),
            'recovering': bool(jr.get('recovering')),
            'browser_handoff': bool(jr.get('browser_handoff')),
            'visitor_type': 'owner' if r['visitor'] is None else 'guest',
            'created': jr['created'],
            'updated': jr['updated'],
            'telemetry': jr.get('telemetry') or {},
        })
    try:
        counts['failed_24h'] = int(c.execute(
            "SELECT COUNT(*) FROM jobs WHERE state='failed' AND updated>=?", (t - 86400,)
        ).fetchone()[0])
    except sqlite3.Error:
        pass

    handoff_holds = []
    try:
        hold_rows = c.execute(
            """SELECT h.id, h.job, h.profile, h.mode, h.reason, h.state, h.created
               FROM flow_handoffs h
               WHERE h.input_hash IS NOT NULL AND h.created>?
                 AND h.state!='returned' AND (h.armed_at IS NOT NULL OR h.mode='recover')
                 AND NOT (h.state='stopped' AND EXISTS
                     (SELECT 1 FROM flow_no_output n WHERE n.ticket=h.id AND n.checked<=?))
               ORDER BY h.created DESC LIMIT 20""",
            (t - flow_retry.WINDOW, t),
        ).fetchall()
        for hr in hold_rows:
            handoff_holds.append({
                'ticket': hr['id'],
                'job_id': hr['job'],
                'profile': hr['profile'] or '',
                'mode': hr['mode'] or '',
                'reason': hr['reason'] or '',
                'state': hr['state'] or '',
                'created': hr['created'],
                'unlock_at': int(hr['created'] or 0) + flow_retry.WINDOW,
            })
    except sqlite3.Error:
        pass

    pack_jobs = []
    try:
        prows = c.execute(
            """SELECT id, source_job_id, title, state, stage, stage_label, progress, error, created, updated
               FROM pack_jobs
               WHERE state IN ('queued','running') OR updated>=?
               ORDER BY CASE WHEN state IN ('queued','running') THEN 0 ELSE 1 END, updated DESC
               LIMIT 16""",
            (t - 86400,),
        ).fetchall()
        for pr in prows:
            pack_jobs.append({
                'id': pr['id'],
                'source_job_id': pr['source_job_id'],
                'title': pr['title'] or '',
                'status': pr['state'],
                'stage': pr['stage'] or pr['state'],
                'stage_label': pr['stage_label'] or '',
                'progress': int(pr['progress'] or 0),
                'error': pr['error'] or '',
                'created': pr['created'],
                'updated': pr['updated'],
            })
    except sqlite3.Error:
        pass

    return {
        'ok': True,
        'now': t,
        'counts': counts,
        **studio_stations.overview(c,srv,t),
        'active_jobs': active_jobs,
        'worker': worker,
        'flow': flow,
        'handoff_holds': handoff_holds,
        'pack_jobs': pack_jobs,
        'packager_enabled': bool(packager.enabled(srv.KEYS)),
    }
