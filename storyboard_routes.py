"""HTTP API router for /api/storyboard/* endpoints with strict visitor ownership isolation."""
import json
import re
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import db_runtime
import fleet
import media
import prompt_compiler as pc
import storyboard as sb
import storyboard_export as sb_exp
import usage_ledger


def _topic_bible(c, topic_id, visitor):
    if not topic_id:
        return None
    if visitor is None:
        row = c.execute('SELECT data FROM topics WHERE id=? ORDER BY (visitor IS NULL) DESC LIMIT 1', (topic_id,)).fetchone()
    else:
        row = c.execute('SELECT data FROM topics WHERE id=? AND visitor=? LIMIT 1', (topic_id, visitor)).fetchone()
    if not row:
        return None
    try:
        obj = json.loads(row['data'])
        return obj.get('bible') if isinstance(obj.get('bible'), dict) else None
    except Exception:
        return None


def _find_sb_row(c, dir_id, visitor):
    """Fetch a direction's storyboard scoped strictly to the caller (prevents cross-visitor shadowing)."""
    if visitor is None:
        return c.execute(
            'SELECT * FROM storyboards WHERE direction_id=? ORDER BY (visitor IS NULL) DESC, updated DESC LIMIT 1',
            (dir_id,),
        ).fetchone()
    return c.execute(
        'SELECT * FROM storyboards WHERE direction_id=? AND visitor=? ORDER BY updated DESC LIMIT 1',
        (dir_id, visitor),
    ).fetchone()


def _hydrate_sb_jobs(c, bundles, visitor, srv):
    """Return slim job summaries for all frame/video job IDs referenced by bundle(s), strictly scoped."""
    want = []
    seen = set()
    for b in bundles:
        if not isinstance(b, dict):
            continue
        for sh in b.get('shots') or []:
            vj = sh.get('video_job_id')
            if vj and vj not in seen:
                seen.add(vj)
                want.append(vj)
            for fr in sh.get('frames') or []:
                fj = fr.get('job_id')
                if fj and fj not in seen:
                    seen.add(fj)
                    want.append(fj)
    if not want:
        return []
    want = want[:96]
    ph = ','.join('?' for _ in want)
    if visitor is None:
        rows = c.execute(f'SELECT rowid, * FROM jobs WHERE id IN ({ph})', tuple(want)).fetchall()
    else:
        rows = c.execute(f'SELECT rowid, * FROM jobs WHERE id IN ({ph}) AND visitor=?', (*want, visitor)).fetchall()
    t = srv.now()
    has_active = any(r['state'] in ('planning', 'queued', 'running') for r in rows)
    fctx = fleet.state_context(c, t) if has_active else None
    return [srv.jobrow(r, c=c, slim=True, fleet_ctx=fctx, now_ts=t) for r in rows]


def _job_state_map(c, bundle, visitor):
    """Map referenced job IDs in a storyboard bundle to their current state for failed-shot retry."""
    ids = []
    seen = set()
    for sh in (bundle or {}).get('shots') or []:
        vj = sh.get('video_job_id')
        if vj and vj not in seen:
            seen.add(vj)
            ids.append(vj)
        for fr in sh.get('frames') or []:
            fj = fr.get('job_id')
            if fj and fj not in seen:
                seen.add(fj)
                ids.append(fj)
    if not ids:
        return {}
    ids = ids[:96]
    ph = ','.join('?' for _ in ids)
    if visitor is None:
        rows = c.execute(f'SELECT id, state FROM jobs WHERE id IN ({ph})', tuple(ids)).fetchall()
    else:
        rows = c.execute(f'SELECT id, state FROM jobs WHERE id IN ({ph}) AND visitor=?', (*ids, visitor)).fetchall()
    return {r['id']: r['state'] for r in rows}


def handle_http(h, p, qs, d, cookie_attr, srv):
    """Unified HTTP router for /api/storyboard/* endpoints."""
    if p == '/api/storyboard/capabilities' and h.command == 'GET':
        return h.send(200, {
            'version': 1,
            'ai_native': True,
            'templates': {k: {'label_zh': v['label_zh'], 'label_en': v['label_en'], 'total_seconds': v['total_seconds']} for k, v in pc.COMMERCIAL_TEMPLATES.items()},
            'lenses': {k: {'zh': v[0], 'en': v[1], 'desc': v[2]} for k, v in pc.BRANCH_LENSES.items()},
            'shot_sizes': list(pc.SHOT_SIZES.keys()),
            'camera_angles': list(pc.CAMERA_ANGLES.keys()),
            'lenses_optics': list(pc.LENS_OPTICS.keys()),
            'camera_moves': list(pc.CAMERA_MOVES.keys()),
            'lighting_styles': list(pc.LIGHTING_STYLES.keys()),
            'transitions': list(pc.TRANSITIONS.keys()),
            'ref_roles': list(pc.REF_ROLES),
            'supports_end_frame': True,
            'end_frame_max_seconds': 10,
            'endpoints': [
                'POST /api/storyboard/bible',
                'POST /api/storyboard/plan',
                'GET /api/storyboard/<dir_id>',
                'GET /api/storyboard/topic/<topic_id>',
                'POST /api/storyboard/save',
                'POST /api/storyboard/compile',
                'POST /api/storyboard/frame',
                'POST /api/storyboard/frames',
                'POST /api/storyboard/shot-video',
                'POST /api/storyboard/auto-produce',
                'POST /api/storyboard/note',
                'POST /api/storyboard/revise',
                'POST /api/storyboard/turnaround',
                'POST /api/storyboard/qc',
                'GET /api/storyboard/<dir_id>/otio',
            ],
        })

    req_ip = h.headers.get('X-Real-IP') or h.client_address[0]
    extra_hdr = None

    def _require_visitor(c, create_if_missing=False):
        nonlocal extra_hdr
        try:
            return h.visitor(c)
        except srv.Problem:
            if not create_if_missing:
                raise
            tok = srv.secrets.token_hex(32)
            extra_hdr = {'Set-Cookie': f'h3_vid={tok}; Max-Age=15552000' + cookie_attr}
            return srv.digest(tok)

    # GET /api/storyboard/topic/<topic_id> — strictly scoped to authenticated visitor or owner
    m_topic = re.fullmatch(r'/api/storyboard/topic/([A-Za-z0-9_-]{3,80})', p)
    if m_topic and h.command == 'GET':
        tid = m_topic[1]
        out = {}
        jobs = []
        with srv.ro_db() as c:
            try:
                visitor = h.visitor(c)
            except srv.Problem:
                visitor = '__unauth__'
            if visitor != '__unauth__':
                bible = _topic_bible(c, tid, visitor)
                if visitor is None:
                    rows = c.execute(
                        'SELECT * FROM storyboards WHERE topic_id=? ORDER BY (visitor IS NULL) DESC, updated DESC LIMIT 48',
                        (tid,),
                    ).fetchall()
                else:
                    rows = c.execute(
                        'SELECT * FROM storyboards WHERE topic_id=? AND visitor=? ORDER BY updated DESC LIMIT 48',
                        (tid, visitor),
                    ).fetchall()
                dedup_rows = []
                seen_dirs = set()
                for row in rows:
                    did = row['direction_id']
                    if did not in seen_dirs:
                        seen_dirs.add(did)
                        dedup_rows.append(row)
                bundles = sb.load_sb_bundles(c, dedup_rows, bible=bible)
                out = {b['direction_id']: b for b in bundles}
                jobs = _hydrate_sb_jobs(c, bundles, visitor, srv)
        return h.send(200, {'storyboards': out, 'jobs': jobs})

    # GET /api/storyboard/<dir_id>/otio — strictly scoped; job watch_token requires ownership
    m_otio = re.fullmatch(r'/api/storyboard/([A-Za-z0-9_-]{3,80})/otio', p)
    if m_otio and h.command == 'GET':
        dir_id = m_otio[1]
        with srv.ro_db() as c:
            visitor = h.visitor(c)
            row = _find_sb_row(c, dir_id, visitor)
            if not row:
                srv.fail(404, '尚未生成此方向的分镜表')
            bundle = sb._load_sb_bundle(c, row, bible=_topic_bible(c, row['topic_id'], visitor))
            v_jids = list(dict.fromkeys(sh.get('video_job_id') for sh in bundle['shots'] if sh.get('video_job_id')))
            jobs_by_id = {}
            if v_jids:
                ph = ','.join('?' for _ in v_jids)
                if visitor is None:
                    jrows = c.execute(f'SELECT * FROM jobs WHERE id IN ({ph})', tuple(v_jids)).fetchall()
                else:
                    jrows = c.execute(f'SELECT * FROM jobs WHERE id IN ({ph}) AND visitor=?', (*v_jids, visitor)).fetchall()
                jobs_by_id = {jr['id']: dict(jr) for jr in jrows}
        media_map = {}
        for sh in bundle['shots']:
            jid = sh.get('video_job_id')
            jr = jobs_by_id.get(jid) if jid else None
            if jr and jr['state'] == 'done' and media.ready(srv.DATA, jr, srv.KEYS):
                tok = srv.watch_token(jid)
                media_map[sh['id']] = {
                    'url': f'{srv.PUBLIC_ORIGIN}/api/media/{jid}?token={tok}',
                    'name': media.download_name(jr),
                    'seconds': float(jr['seconds'] or sh.get('seconds') or 5),
                }
        otio = sb_exp.build_otio(bundle, bundle['shots'], media_map=media_map)
        fname = re.sub(r'[^A-Za-z0-9_-]+', '-', dir_id)[:40] + '.otio'
        return h.send(
            200,
            json.dumps(otio, ensure_ascii=False, indent=2).encode('utf-8'),
            'application/json; charset=utf-8',
            {'Content-Disposition': f'attachment; filename="{fname}"'},
        )

    # GET /api/storyboard/<dir_id> — strictly scoped; unauthenticated gets empty cleanly
    m_get = re.fullmatch(r'/api/storyboard/([A-Za-z0-9_-]{3,80})', p)
    if m_get and h.command == 'GET':
        dir_id = m_get[1]
        bundle = None
        jobs = []
        with srv.ro_db() as c:
            try:
                visitor = h.visitor(c)
            except srv.Problem:
                visitor = '__unauth__'
            if visitor != '__unauth__':
                row = _find_sb_row(c, dir_id, visitor)
                if row:
                    bundle = sb._load_sb_bundle(c, row, bible=_topic_bible(c, row['topic_id'], visitor))
                    jobs = _hydrate_sb_jobs(c, [bundle], visitor, srv)
        return h.send(200, {'storyboard': bundle, 'jobs': jobs})

    if h.command != 'POST':
        srv.fail(404, '未找到分镜接口')

    if p == '/api/storyboard/compile':
        shot = d.get('shot') if isinstance(d.get('shot'), dict) else d
        bible = d.get('bible') if isinstance(d.get('bible'), dict) else None
        nb = pc.normalize_bible(bible) if bible else None
        bhash = pc.compute_bible_hash(bible) if bible else ''
        kind = 'image' if d.get('kind') == 'image' else 'video'
        lang = 'en' if str(d.get('lang') or '').lower().startswith('en') else 'zh'
        engine = str(d.get('engine') or 'auto').strip().lower()
        if kind == 'image':
            compiled = pc.compile_image_prompt(shot, nb, has_refs=bool(d.get('has_refs')), end_frame=bool(d.get('end_frame')), engine=engine, lang=lang, _normalized=bool(nb))
            return h.send(200, {'prompt': compiled, 'input_hash': pc.compute_shot_hash(shot, bible_hash=bhash)})
        mode = str(d.get('mode') or shot.get('gen_mode') or 't2v')
        compiled = pc.compile_video_prompt(shot, nb, mode=mode, engine=('h3' if engine == 'h3' else 'flow'), lang=lang, _normalized=bool(nb))
        compiled_h3 = pc.compile_video_prompt(shot, nb, mode=mode, engine='h3', lang=lang, _normalized=bool(nb))
        return h.send(200, {'prompt': compiled, 'h3_prompt': compiled_h3, 'input_hash': pc.compute_shot_hash(shot, bible_hash=bhash)})

    if p == '/api/storyboard/turnaround':
        bible = d.get('bible') if isinstance(d.get('bible'), dict) else {}
        target = 'identity' if str(d.get('target') or '').lower() == 'identity' else 'product'
        lang = 'en' if str(d.get('lang') or '').lower().startswith('en') else 'zh'
        prompt = sb.build_turnaround_prompt(bible, target=target, has_refs=bool(d.get('has_refs')), lang=lang)
        return h.send(200, {'prompt': prompt, 'target': target, 'aspect': '1:1'})

    if p == '/api/storyboard/bible':
        raw_refs = d.get('refs') if isinstance(d.get('refs'), list) else []
        clean_refs = [srv.s(x, 32) for x in raw_refs[:4] if srv.s(x, 32)]
        with srv.ro_db() as c:
            visitor = _require_visitor(c, True)
            if clean_refs and any(not srv._ref_allowed(c, x, visitor) for x in clean_refs):
                srv.fail(400, '参考图无效或已过期，请重新上传')
        if visitor is not None:
            with srv.db() as c:
                srv._throttle(c, 'storyboard', req_ip, srv.MAX_IP_DIRECTOR * 2, '本小时视觉圣经操作较多，请稍后再试。')
        out = sb.extract_bible(d, srv.KEYS, srv.DATA, srv.fail)
        u = out.pop('usage', None)
        if u:
            try:
                with srv.db() as c:
                    usage_ledger.record(c, action='storyboard_bible', visitor=visitor, client_ip=req_ip, **u)
            except Exception:
                pass
        return h.send(200, out, hdr=extra_hdr)

    if p == '/api/storyboard/plan':
        topic_id = srv.s(d.get('topic_id'), 80) or 'default'
        dir_id = srv.s(d.get('direction_id'), 80)
        if not re.fullmatch(r'[A-Za-z0-9_-]{3,80}', dir_id):
            srv.fail(400, '无效的方向编号')
        raw_refs = d.get('refs') if isinstance(d.get('refs'), list) else []
        clean_refs = [srv.s(x, 32) for x in raw_refs[:4] if srv.s(x, 32)]
        with srv.ro_db() as c:
            visitor = _require_visitor(c, True)
            if clean_refs and any(not srv._ref_allowed(c, x, visitor) for x in clean_refs):
                srv.fail(400, '参考图无效或已过期，请重新上传')
        if visitor is not None:
            with srv.db() as c:
                srv._throttle(c, 'storyboard', req_ip, srv.MAX_IP_DIRECTOR * 2, '本小时分镜规划次数较多，请稍后再试。')
        wants_stream = 'application/x-ndjson' in (h.headers.get('Accept') or '').lower()
        stream_started = False

        def _emit_ndjson(obj):
            nonlocal stream_started
            if not stream_started:
                h.send_response(200)
                h.send_header('Content-Type', 'application/x-ndjson; charset=utf-8')
                h.send_header('Cache-Control', 'no-store')
                h.send_header('X-Accel-Buffering', 'no')
                h.send_header('X-Content-Type-Options', 'nosniff')
                h.send_header('Connection', 'close')
                if extra_hdr:
                    for hk, hv in extra_hdr.items():
                        h.send_header(hk, hv)
                h.end_headers()
                stream_started = True
                h.close_connection = True
            h.wfile.write((srv.pack(obj) + '\n').encode('utf-8'))
            h.wfile.flush()

        try:
            if wants_stream:
                _emit_ndjson({'type': 'status', 'message': 'AI 导演正在流式拆解商业节拍与镜头语法…'})
            planned = sb.plan_storyboard(d, srv.KEYS, srv.DATA, srv.fail, on_event=(_emit_ndjson if wants_stream else None))
            u = planned.pop('usage', None)
            aspect = srv.s(d.get('aspect'), 16) or '16:9'
            direction = d.get('direction') if isinstance(d.get('direction'), dict) else {}
            sb_id = 'sb-' + uuid.uuid4().hex[:16]
            payload = {
                'title': str(direction.get('title') or '').strip()[:80],
                'template': planned['template'],
                'aspect': aspect,
                'include_vo': bool(planned.get('include_vo', False)),
                'director_statement': planned['director_statement'],
                'shots': planned['shots'],
            }
            now_ms = int(time.time() * 1000)
            with srv.db() as c:
                old = _find_sb_row(c, dir_id, visitor)
                if old:
                    sb_id = old['id']
                    c.execute(
                        'UPDATE storyboards SET topic_id=?,template=?,total_seconds=?,aspect=?,data=?,bible_hash=?,updated=? WHERE id=?',
                        (topic_id, planned['template'], planned['total_seconds'], aspect, srv.pack(payload), planned['bible_hash'], now_ms, sb_id),
                    )
                else:
                    c.execute(
                        'INSERT INTO storyboards(id,topic_id,direction_id,visitor,template,total_seconds,aspect,data,bible_hash,updated) VALUES(?,?,?,?,?,?,?,?,?,?)',
                        (sb_id, topic_id, dir_id, visitor, planned['template'], planned['total_seconds'], aspect, srv.pack(payload), planned['bible_hash'], now_ms),
                    )
                if u:
                    try:
                        usage_ledger.record(c, action='storyboard_plan', visitor=visitor, client_ip=req_ip, **u)
                    except Exception:
                        pass
                db_runtime.mark_write_hint('storyboard_plan', sb_id, visitor or '__owner__')
            with srv.ro_db() as c:
                row = c.execute('SELECT * FROM storyboards WHERE id=?', (sb_id,)).fetchone()
                bible_eff = d.get('bible') if isinstance(d.get('bible'), dict) else _topic_bible(c, topic_id, visitor)
                bundle = sb._load_sb_bundle(c, row, bible=bible_eff)
                jobs = _hydrate_sb_jobs(c, [bundle], visitor, srv)
            if wants_stream:
                _emit_ndjson({'type': 'done', 'storyboard': bundle, 'jobs': jobs})
                return
            return h.send(200, {'storyboard': bundle, 'jobs': jobs}, hdr=extra_hdr)
        except (ConnectionResetError, BrokenPipeError):
            return
        except srv.Problem as exc:
            if stream_started:
                try:
                    _emit_ndjson({'type': 'error', 'error': str(exc)})
                except (ConnectionResetError, BrokenPipeError):
                    pass
                return
            raise
        except Exception:
            if stream_started:
                try:
                    _emit_ndjson({'type': 'error', 'error': 'AI 分镜拆解失败，请重试'})
                except (ConnectionResetError, BrokenPipeError):
                    pass
                return
            raise

    if p == '/api/storyboard/save':
        dir_id = srv.s(d.get('direction_id'), 80)
        topic_id = srv.s(d.get('topic_id'), 80) or 'default'
        if not re.fullmatch(r'[A-Za-z0-9_-]{3,80}', dir_id):
            srv.fail(400, '无效的方向编号')
        raw_shots = d.get('shots') if isinstance(d.get('shots'), list) else None
        if not raw_shots or len(raw_shots) > sb.MAX_SHOTS:
            srv.fail(400, f'分镜数量需为 1 至 {sb.MAX_SHOTS} 镜')
        lang = 'en' if str(d.get('lang') or '').lower().startswith('en') else 'zh'
        bible = pc.normalize_bible(d.get('bible')) if isinstance(d.get('bible'), dict) else None
        has_refs = bool(d.get('has_refs'))
        inc_vo_arg = bool(d.get('include_vo')) if 'include_vo' in d else None
        shots = [
            sb._normalize_shot(
                sh, i, bible or {}, has_refs=has_refs, lang=lang,
                existing_id=sh.get('id') if isinstance(sh, dict) else None,
                include_vo=inc_vo_arg, _normalized_bible=bool(bible),
            )
            for i, sh in enumerate(raw_shots)
        ]
        tpl = str(d.get('template') or '60s_brand')
        if tpl not in pc.COMMERCIAL_TEMPLATES:
            tpl = '60s_brand'
        aspect = srv.s(d.get('aspect'), 16) or '16:9'
        payload = {
            'title': srv.s(d.get('title'), 80),
            'template': tpl,
            'aspect': aspect,
            'include_vo': bool(inc_vo_arg) if inc_vo_arg is not None else any((s.get('audio') or {}).get('mode') == 'same_pass' for s in shots),
            'director_statement': srv.s(d.get('director_statement'), 600),
            'shots': shots,
        }
        now_ms = int(time.time() * 1000)
        bhash = bible['content_hash'] if bible else ''
        with srv.db() as c:
            visitor = _require_visitor(c, True)
            old = _find_sb_row(c, dir_id, visitor)
            if old:
                sb_id = old['id']
                c.execute(
                    'UPDATE storyboards SET topic_id=?,template=?,total_seconds=?,aspect=?,data=?,bible_hash=?,updated=? WHERE id=?',
                    (topic_id, tpl, sum(s['seconds'] for s in shots), aspect, srv.pack(payload), bhash, now_ms, sb_id),
                )
            else:
                sb_id = 'sb-' + uuid.uuid4().hex[:16]
                c.execute(
                    'INSERT INTO storyboards(id,topic_id,direction_id,visitor,template,total_seconds,aspect,data,bible_hash,updated) VALUES(?,?,?,?,?,?,?,?,?,?)',
                    (sb_id, topic_id, dir_id, visitor, tpl, sum(s['seconds'] for s in shots), aspect, srv.pack(payload), bhash, now_ms),
                )
            db_runtime.mark_write_hint('storyboard_save', sb_id, visitor or '__owner__')
        with srv.ro_db() as c:
            row = c.execute('SELECT * FROM storyboards WHERE id=?', (sb_id,)).fetchone()
            bundle = sb._load_sb_bundle(c, row, bible=bible or _topic_bible(c, topic_id, visitor))
            jobs = _hydrate_sb_jobs(c, [bundle], visitor, srv)
        return h.send(200, {'storyboard': bundle, 'jobs': jobs}, hdr=extra_hdr)

    if p == '/api/storyboard/frames':
        # Contract D: single-transaction batch frame binding without full prompt recompile or 96-job hydrate.
        sb_id_in = srv.s(d.get('sb_id'), 80)
        dir_id_in = srv.s(d.get('direction_id'), 80)
        raw_items = d.get('items') if isinstance(d.get('items'), list) else None
        if (not sb_id_in and not dir_id_in) or not raw_items or not 1 <= len(raw_items) <= 48:
            srv.fail(400, '无效的批量关键帧绑定参数')
        role_alias = {'start': 'first', 'end': 'last'}
        with srv.db() as c:
            visitor = _require_visitor(c, True)
            if sb_id_in:
                row = c.execute('SELECT * FROM storyboards WHERE id=?', (sb_id_in,)).fetchone()
                if row and visitor is not None and row['visitor'] != visitor:
                    row = None
            else:
                row = _find_sb_row(c, dir_id_in, visitor)
            if not row:
                srv.fail(404, '找不到对应分镜表')
            sb_id = row['id']
            shots = (json.loads(row['data']) or {}).get('shots') or []
            bound = []
            now_ms = int(time.time() * 1000)
            for item in raw_items:
                if not isinstance(item, dict):
                    srv.fail(400, '关键帧绑定项格式有误')
                raw_role = str(item.get('slot') or item.get('role') or 'first').strip().lower()
                role = role_alias.get(raw_role, raw_role)
                if role not in sb.ALLOWED_ROLES:
                    srv.fail(400, '无效的关键帧槽位')
                shot_id = srv.s(item.get('shot_id'), 32)
                if not shot_id:
                    sidx = item.get('shot_idx')
                    if type(sidx) is not int or not 0 <= sidx < len(shots):
                        srv.fail(400, '无效的镜头序号')
                    shot_id = srv.s(shots[sidx].get('id'), 32) if isinstance(shots[sidx], dict) else ''
                if not shot_id:
                    srv.fail(400, '缺少目标镜头编号')
                job_id = srv.s(item.get('job_id'), 40)
                ref_id = srv.s(item.get('ref_id'), 32)
                ihash = srv.s(item.get('input_hash'), 24)
                cprompt = srv.s(item.get('compiled_prompt'), 4000)
                fid = srv.s(item.get('frame_id'), 32)
                if ref_id and not srv._ref_allowed(c, ref_id, visitor):
                    srv.fail(400, '参考图无效或已过期')
                if fid:
                    ex = c.execute('SELECT id FROM shot_frames WHERE id=? AND storyboard_id=? AND shot_id=? AND role=?', (fid, sb_id, shot_id, role)).fetchone()
                    if not ex:
                        srv.fail(404, '找不到对应关键帧记录')
                    c.execute('UPDATE shot_frames SET active=0 WHERE storyboard_id=? AND shot_id=? AND role=?', (sb_id, shot_id, role))
                    c.execute("UPDATE shot_frames SET active=1, ref_id=COALESCE(NULLIF(?,''),ref_id) WHERE id=? AND storyboard_id=?", (ref_id, fid, sb_id))
                else:
                    fid = 'sf-' + uuid.uuid4().hex[:14]
                    c.execute('UPDATE shot_frames SET active=0 WHERE storyboard_id=? AND shot_id=? AND role=?', (sb_id, shot_id, role))
                    c.execute(
                        'INSERT INTO shot_frames(id,storyboard_id,shot_id,role,job_id,ref_id,compiled_prompt,input_hash,active,created) VALUES(?,?,?,?,?,?,?,?,1,?)',
                        (fid, sb_id, shot_id, role, job_id, ref_id, cprompt, ihash, now_ms),
                    )
                bound.append({'frame_id': fid, 'shot_id': shot_id, 'slot': role, 'job_id': job_id, 'ref_id': ref_id})
            c.execute('UPDATE storyboards SET updated=? WHERE id=?', (now_ms, sb_id))
            db_runtime.mark_write_hint('storyboard_frames', sb_id, visitor or '__owner__')
        return h.send(200, {'ok': True, 'sb_id': sb_id, 'count': len(bound), 'frames': bound, 'updated': now_ms}, hdr=extra_hdr)

    if p == '/api/storyboard/shot-video':
        # Contract D: single-transaction localized patch of one shot's video_job_id (skips full recompile & 96-job hydrate).
        sb_id_in = srv.s(d.get('sb_id'), 80)
        dir_id_in = srv.s(d.get('direction_id'), 80)
        shot_idx = d.get('shot_idx')
        shot_id_in = srv.s(d.get('shot_id'), 32)
        video_job_id = srv.s(d.get('video_job_id'), 40)
        if not sb_id_in and not dir_id_in:
            srv.fail(400, '缺少分镜表编号')
        if type(shot_idx) is not int and not shot_id_in:
            srv.fail(400, '缺少镜头索引或镜头编号')
        with srv.db() as c:
            visitor = _require_visitor(c, True)
            if sb_id_in:
                row = c.execute('SELECT * FROM storyboards WHERE id=?', (sb_id_in,)).fetchone()
                if row and visitor is not None and row['visitor'] != visitor:
                    row = None
            else:
                row = _find_sb_row(c, dir_id_in, visitor)
            if not row:
                srv.fail(404, '找不到对应分镜表')
            sb_id = row['id']
            sb_data = json.loads(row['data'])
            shots = sb_data.get('shots') or []
            if type(shot_idx) is int:
                if not 0 <= shot_idx < len(shots) or not isinstance(shots[shot_idx], dict):
                    srv.fail(400, '无效的镜头序号')
                idx = shot_idx
            else:
                idx = next((i for i, sh in enumerate(shots) if isinstance(sh, dict) and sh.get('id') == shot_id_in), -1)
                if idx < 0:
                    srv.fail(404, '找不到目标镜头')
            shots[idx]['video_job_id'] = video_job_id
            if 'video_input_hash' in d:
                shots[idx]['video_input_hash'] = srv.s(d.get('video_input_hash'), 24)
            sb_data['shots'] = shots
            now_ms = int(time.time() * 1000)
            c.execute('UPDATE storyboards SET data=?, updated=? WHERE id=?', (srv.pack(sb_data), now_ms, sb_id))
            db_runtime.mark_write_hint('storyboard_shot_video', video_job_id or sb_id, visitor or '__owner__')
            target_shot_id = str(shots[idx].get('id') or '')
        return h.send(200, {'ok': True, 'sb_id': sb_id, 'shot_idx': idx, 'shot_id': target_shot_id, 'video_job_id': video_job_id, 'updated': now_ms}, hdr=extra_hdr)

    if p == '/api/storyboard/frame':
        dir_id = srv.s(d.get('direction_id'), 80)
        shot_id = srv.s(d.get('shot_id'), 32)
        role = str(d.get('role') or 'first').strip().lower()
        if role not in sb.ALLOWED_ROLES or not dir_id or not shot_id:
            srv.fail(400, '无效的关键帧参数')
        job_id = srv.s(d.get('job_id'), 40)
        ref_id = srv.s(d.get('ref_id'), 32)
        ihash = srv.s(d.get('input_hash'), 24)
        cprompt = srv.s(d.get('compiled_prompt'), 4000)
        fid = srv.s(d.get('frame_id'), 32)
        with srv.db() as c:
            visitor = _require_visitor(c, True)
            row = _find_sb_row(c, dir_id, visitor)
            if not row:
                srv.fail(404, '找不到对应分镜表')
            if ref_id and not srv._ref_allowed(c, ref_id, visitor):
                srv.fail(400, '参考图无效或已过期')
            sb_id = row['id']
            if fid:
                ex = c.execute('SELECT id FROM shot_frames WHERE id=? AND storyboard_id=? AND shot_id=? AND role=?', (fid, sb_id, shot_id, role)).fetchone()
                if not ex:
                    srv.fail(404, '找不到对应关键帧记录')
                c.execute('UPDATE shot_frames SET active=0 WHERE storyboard_id=? AND shot_id=? AND role=?', (sb_id, shot_id, role))
                c.execute("UPDATE shot_frames SET active=1, ref_id=COALESCE(NULLIF(?,''),ref_id) WHERE id=? AND storyboard_id=?", (ref_id, fid, sb_id))
            else:
                fid = 'sf-' + uuid.uuid4().hex[:14]
                c.execute('UPDATE shot_frames SET active=0 WHERE storyboard_id=? AND shot_id=? AND role=?', (sb_id, shot_id, role))
                c.execute(
                    'INSERT INTO shot_frames(id,storyboard_id,shot_id,role,job_id,ref_id,compiled_prompt,input_hash,active,created) VALUES(?,?,?,?,?,?,?,?,1,?)',
                    (fid, sb_id, shot_id, role, job_id, ref_id, cprompt, ihash, int(time.time() * 1000)),
                )
            db_runtime.mark_write_hint('storyboard_frame', sb_id, visitor or '__owner__')
        with srv.ro_db() as c:
            row2 = c.execute('SELECT * FROM storyboards WHERE id=?', (sb_id,)).fetchone()
            bundle = sb._load_sb_bundle(c, row2, bible=_topic_bible(c, row2['topic_id'], visitor))
            jobs = _hydrate_sb_jobs(c, [bundle], visitor, srv)
        return h.send(200, {'frame_id': fid, 'storyboard': bundle, 'jobs': jobs}, hdr=extra_hdr)

    if p == '/api/storyboard/auto-produce':
        dir_id = srv.s(d.get('direction_id'), 80)
        stage = 'videos' if str(d.get('stage') or '').lower() == 'videos' else 'keyframes'
        aspect = srv.s(d.get('aspect'), 16) or '16:9'
        engine = srv.s(d.get('engine'), 16) or 'auto'
        lang = 'en' if str(d.get('lang') or '').lower().startswith('en') else 'zh'
        topic_refs = [srv.s(x, 32) for x in (d.get('refs') or [])[:6] if srv.s(x, 32)]
        with srv.ro_db() as c:
            visitor = h.visitor(c)
            row = _find_sb_row(c, dir_id, visitor)
            if not row:
                srv.fail(404, '尚未生成此方向的分镜表')
            bible = d.get('bible') if isinstance(d.get('bible'), dict) else _topic_bible(c, row['topic_id'], visitor)
            bundle = sb._load_sb_bundle(c, row, bible=bible)
            jstates = _job_state_map(c, bundle, visitor)
        return h.send(200, sb._plan_auto_produce(bundle, stage, topic_refs, aspect, engine, lang, job_states=jstates))

    if p == '/api/storyboard/note':
        dir_id = srv.s(d.get('direction_id'), 80)
        shot_id = srv.s(d.get('shot_id'), 32)
        note_id = srv.s(d.get('note_id'), 32)
        resolve_mode = bool(note_id and 'resolved' in d)
        txt = '' if resolve_mode else srv.s(d.get('text'), 600)
        fref = '' if resolve_mode else srv.s(d.get('frame_ref'), 32)
        with srv.db() as c:
            visitor = _require_visitor(c, True)
            row = _find_sb_row(c, dir_id, visitor)
            if not row:
                srv.fail(404, '找不到对应分镜表')
            if not resolve_mode:
                if not txt or not shot_id:
                    srv.fail(400, '请输入审片批注内容')
                if fref and not srv._ref_allowed(c, fref, visitor):
                    srv.fail(400, '批注参考图无效或已过期')
            sb_id = row['id']
            if resolve_mode:
                c.execute('UPDATE shot_notes SET resolved=? WHERE id=? AND storyboard_id=?', (1 if d['resolved'] else 0, note_id, sb_id))
            else:
                nid = 'sn-' + uuid.uuid4().hex[:14]
                tc = max(0, int(d.get('timecode_ms') or 0))
                c.execute(
                    'INSERT INTO shot_notes(id,storyboard_id,shot_id,timecode_ms,text,frame_ref,resolved,created) VALUES(?,?,?,?,?,?,0,?)',
                    (nid, sb_id, shot_id, tc, txt, fref, int(time.time() * 1000)),
                )
        with srv.ro_db() as c:
            row2 = c.execute('SELECT * FROM storyboards WHERE id=?', (sb_id,)).fetchone()
            bundle = sb._load_sb_bundle(c, row2, bible=_topic_bible(c, row2['topic_id'], visitor))
        return h.send(200, {'storyboard': bundle}, hdr=extra_hdr)

    if p == '/api/storyboard/revise':
        dir_id = srv.s(d.get('direction_id'), 80)
        shot_id = srv.s(d.get('shot_id'), 32)
        feedback = srv.s(d.get('feedback'), 1000)
        lang = 'en' if str(d.get('lang') or '').lower().startswith('en') else 'zh'
        with srv.ro_db() as c:
            visitor = _require_visitor(c, True)
            row = _find_sb_row(c, dir_id, visitor)
            if not row:
                srv.fail(404, '找不到对应分镜表')
            sb_id = row['id']
            data = json.loads(row['data'])
            if not feedback:
                n_rows = c.execute('SELECT text FROM shot_notes WHERE storyboard_id=? AND shot_id=? AND resolved=0 ORDER BY created DESC LIMIT 5', (sb_id, shot_id)).fetchall()
                feedback = '；'.join(r[0] for r in n_rows)
            if not feedback:
                srv.fail(400, '请先输入返修意见或添加审片批注')
            bible_src = d.get('bible') if isinstance(d.get('bible'), dict) else (_topic_bible(c, row['topic_id'], visitor) or {})
        if visitor is not None:
            with srv.db() as c:
                srv._throttle(c, 'storyboard', req_ip, srv.MAX_IP_DIRECTOR * 2, '本小时 AI 返修次数较多，请稍后再试。')
        bible = pc.normalize_bible(bible_src)
        updated_shot, u = sb.revise_shot_with_ai(data, shot_id, feedback, bible, bool(d.get('has_refs')), srv.KEYS, lang, srv.fail)
        with srv.db() as c:
            latest_row = c.execute('SELECT * FROM storyboards WHERE id=?', (sb_id,)).fetchone()
            if not latest_row:
                srv.fail(404, '找不到对应分镜表')
            latest_data = json.loads(latest_row['data'])
            latest_shots = latest_data.get('shots') or []
            target_idx = next((i for i, s in enumerate(latest_shots) if isinstance(s, dict) and s.get('id') == shot_id), -1)
            if target_idx < 0:
                srv.fail(404, '找不到目标镜头')
            latest_shots[target_idx] = updated_shot
            latest_data['shots'] = latest_shots
            c.execute(
                'UPDATE storyboards SET data=?,total_seconds=?,updated=? WHERE id=?',
                (srv.pack(latest_data), sum(int(x.get('seconds') or 0) for x in latest_shots), int(time.time() * 1000), sb_id),
            )
            c.execute('UPDATE shot_notes SET resolved=1 WHERE storyboard_id=? AND shot_id=? AND resolved=0', (sb_id, shot_id))
            if u:
                try:
                    usage_ledger.record(c, action='storyboard_revise', visitor=visitor, client_ip=req_ip, **u)
                except Exception:
                    pass
            db_runtime.mark_write_hint('storyboard_revise', sb_id, visitor or '__owner__')
        with srv.ro_db() as c:
            row2 = c.execute('SELECT * FROM storyboards WHERE id=?', (sb_id,)).fetchone()
            bundle = sb._load_sb_bundle(c, row2, bible=bible or None)
            jobs = _hydrate_sb_jobs(c, [bundle], visitor, srv)
        return h.send(200, {'shot': updated_shot, 'storyboard': bundle, 'jobs': jobs}, hdr=extra_hdr)

    if p == '/api/storyboard/qc':
        dir_id = srv.s(d.get('direction_id'), 80)
        job_id = srv.s(d.get('job_id'), 40)
        lint = None
        cand_path = None
        with srv.ro_db() as c:
            visitor = h.visitor(c)
            if dir_id:
                row = _find_sb_row(c, dir_id, visitor)
                if row:
                    lint = sb._load_sb_bundle(c, row, bible=_topic_bible(c, row['topic_id'], visitor))['lint']
            if job_id:
                jr = c.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()
                if jr and (visitor is None or jr['visitor'] == visitor):
                    cand_path = media.path(srv.DATA, job_id, image=media.image_job(jr))
        if visitor is not None:
            with srv.db() as c:
                srv._throttle(c, 'storyboard_qc', req_ip, 60, '本小时质检次数较多，请稍后再试。')
        mp_to_check = cand_path if (cand_path and cand_path.is_file()) else None
        run_vqa = bool(job_id and d.get('visual_qa', True) and srv.decision_qa.enabled())
        media_qc = None
        visual_qa = None

        def _do_vqa():
            try:
                v_res = srv.decision_qa.evaluate_job(srv.db, srv.ro_db, srv.DATA, job_id)
                return v_res.get('qa') if v_res.get('ok') else None
            except Exception:
                return None

        if mp_to_check and run_vqa:
            with ThreadPoolExecutor(max_workers=2, thread_name_prefix='sb-qc') as pool:
                f_mqc = pool.submit(sb_exp.run_media_qc, mp_to_check)
                f_vqa = pool.submit(_do_vqa)
                media_qc = f_mqc.result()
                visual_qa = f_vqa.result()
        else:
            if mp_to_check:
                media_qc = sb_exp.run_media_qc(mp_to_check)
            if run_vqa:
                visual_qa = _do_vqa()
        return h.send(200, {'lint': lint, 'media_qc': media_qc, 'visual_qa': visual_qa})

    srv.fail(404, '未找到分镜接口')
