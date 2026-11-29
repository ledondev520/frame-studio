"""HTTP API router for /api/storyboard/* endpoints with strict visitor ownership isolation."""
import json
import re
import time
import uuid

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
    return [srv.jobrow(r, c=c, slim=True) for r in rows]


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
        with srv.ro_db() as c:
            try:
                visitor = h.visitor(c)
            except srv.Problem:
                return h.send(200, {'storyboards': {}, 'jobs': []})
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
            out = {}
            for row in rows:
                if row['direction_id'] not in out:
                    out[row['direction_id']] = sb._load_sb_bundle(c, row, bible=bible)
            jobs = _hydrate_sb_jobs(c, list(out.values()), visitor, srv)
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
            media_map = {}
            for sh in bundle['shots']:
                jid = sh.get('video_job_id')
                if not jid:
                    continue
                if visitor is None:
                    jr = c.execute('SELECT * FROM jobs WHERE id=?', (jid,)).fetchone()
                else:
                    jr = c.execute('SELECT * FROM jobs WHERE id=? AND visitor=?', (jid, visitor)).fetchone()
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
        with srv.ro_db() as c:
            try:
                visitor = h.visitor(c)
            except srv.Problem:
                return h.send(200, {'storyboard': None, 'jobs': []})
            row = _find_sb_row(c, dir_id, visitor)
            if not row:
                return h.send(200, {'storyboard': None, 'jobs': []})
            bundle = sb._load_sb_bundle(c, row, bible=_topic_bible(c, row['topic_id'], visitor))
            jobs = _hydrate_sb_jobs(c, [bundle], visitor, srv)
        return h.send(200, {'storyboard': bundle, 'jobs': jobs})

    if h.command != 'POST':
        srv.fail(404, '未找到分镜接口')

    if p == '/api/storyboard/compile':
        shot = d.get('shot') if isinstance(d.get('shot'), dict) else d
        bible = d.get('bible') if isinstance(d.get('bible'), dict) else None
        kind = 'image' if d.get('kind') == 'image' else 'video'
        lang = 'en' if str(d.get('lang') or '').lower().startswith('en') else 'zh'
        engine = str(d.get('engine') or 'auto').strip().lower()
        if kind == 'image':
            compiled = pc.compile_image_prompt(shot, bible, has_refs=bool(d.get('has_refs')), end_frame=bool(d.get('end_frame')), engine=engine, lang=lang)
            return h.send(200, {'prompt': compiled, 'input_hash': pc.compute_shot_hash(shot, bible)})
        mode = str(d.get('mode') or shot.get('gen_mode') or 't2v')
        compiled = pc.compile_video_prompt(shot, bible, mode=mode, engine=('h3' if engine == 'h3' else 'flow'), lang=lang)
        compiled_h3 = pc.compile_video_prompt(shot, bible, mode=mode, engine='h3', lang=lang)
        return h.send(200, {'prompt': compiled, 'h3_prompt': compiled_h3, 'input_hash': pc.compute_shot_hash(shot, bible)})

    if p == '/api/storyboard/turnaround':
        bible = d.get('bible') if isinstance(d.get('bible'), dict) else {}
        target = 'identity' if str(d.get('target') or '').lower() == 'identity' else 'product'
        lang = 'en' if str(d.get('lang') or '').lower().startswith('en') else 'zh'
        prompt = sb.build_turnaround_prompt(bible, target=target, has_refs=bool(d.get('has_refs')), lang=lang)
        return h.send(200, {'prompt': prompt, 'target': target, 'aspect': '1:1'})

    if p == '/api/storyboard/bible':
        with srv.db() as c:
            visitor = _require_visitor(c, True)
            if visitor is not None:
                srv._throttle(c, 'storyboard', req_ip, srv.MAX_IP_DIRECTOR * 2, '本小时视觉圣经操作较多，请稍后再试。')
            raw_refs = d.get('refs') if isinstance(d.get('refs'), list) else []
            if any(not srv._ref_allowed(c, srv.s(x, 32), visitor) for x in raw_refs[:4] if srv.s(x, 32)):
                srv.fail(400, '参考图无效或已过期，请重新上传')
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
        with srv.db() as c:
            visitor = _require_visitor(c, True)
            if visitor is not None:
                srv._throttle(c, 'storyboard', req_ip, srv.MAX_IP_DIRECTOR * 2, '本小时分镜规划次数较多，请稍后再试。')
            raw_refs = d.get('refs') if isinstance(d.get('refs'), list) else []
            if any(not srv._ref_allowed(c, srv.s(x, 32), visitor) for x in raw_refs[:4] if srv.s(x, 32)):
                srv.fail(400, '参考图无效或已过期，请重新上传')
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
                row = c.execute('SELECT * FROM storyboards WHERE id=?', (sb_id,)).fetchone()
                bible_eff = d.get('bible') if isinstance(d.get('bible'), dict) else _topic_bible(c, topic_id, visitor)
                bundle = sb._load_sb_bundle(c, row, bible=bible_eff)
                jobs = _hydrate_sb_jobs(c, [bundle], visitor, srv)
            if wants_stream:
                _emit_ndjson({'type': 'done', 'storyboard': bundle, 'jobs': jobs})
                return
            return h.send(200, {'storyboard': bundle, 'jobs': jobs}, hdr=extra_hdr)
        except srv.Problem as exc:
            if stream_started:
                _emit_ndjson({'type': 'error', 'error': exc.message})
                return
            raise
        except Exception:
            if stream_started:
                _emit_ndjson({'type': 'error', 'error': 'AI 分镜拆解失败，请重试'})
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
        shots = [sb._normalize_shot(sh, i, bible or {}, has_refs=has_refs, lang=lang, existing_id=sh.get('id') if isinstance(sh, dict) else None, include_vo=inc_vo_arg) for i, sh in enumerate(raw_shots)]
        tpl = str(d.get('template') or '30s_tvc')
        if tpl not in pc.COMMERCIAL_TEMPLATES:
            tpl = '30s_tvc'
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
            row = c.execute('SELECT * FROM storyboards WHERE id=?', (sb_id,)).fetchone()
            bundle = sb._load_sb_bundle(c, row, bible=bible or _topic_bible(c, topic_id, visitor))
            jobs = _hydrate_sb_jobs(c, [bundle], visitor, srv)
        return h.send(200, {'storyboard': bundle, 'jobs': jobs}, hdr=extra_hdr)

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
        with srv.db() as c:
            visitor = _require_visitor(c, True)
            row = _find_sb_row(c, dir_id, visitor)
            if not row:
                srv.fail(404, '找不到对应分镜表')
            if ref_id and not srv._ref_allowed(c, ref_id, visitor):
                srv.fail(400, '参考图无效或已过期')
            fid = srv.s(d.get('frame_id'), 32)
            if fid:
                ex = c.execute('SELECT id FROM shot_frames WHERE id=? AND storyboard_id=? AND shot_id=? AND role=?', (fid, row['id'], shot_id, role)).fetchone()
                if not ex:
                    srv.fail(404, '找不到对应关键帧记录')
                c.execute('UPDATE shot_frames SET active=0 WHERE storyboard_id=? AND shot_id=? AND role=?', (row['id'], shot_id, role))
                c.execute("UPDATE shot_frames SET active=1, ref_id=COALESCE(NULLIF(?,''),ref_id) WHERE id=? AND storyboard_id=?", (ref_id, fid, row['id']))
            else:
                fid = 'sf-' + uuid.uuid4().hex[:14]
                c.execute('UPDATE shot_frames SET active=0 WHERE storyboard_id=? AND shot_id=? AND role=?', (row['id'], shot_id, role))
                c.execute(
                    'INSERT INTO shot_frames(id,storyboard_id,shot_id,role,job_id,ref_id,compiled_prompt,input_hash,active,created) VALUES(?,?,?,?,?,?,?,?,1,?)',
                    (fid, row['id'], shot_id, role, job_id, ref_id, cprompt, ihash, int(time.time() * 1000)),
                )
            bundle = sb._load_sb_bundle(c, row, bible=_topic_bible(c, row['topic_id'], visitor))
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
        with srv.db() as c:
            visitor = _require_visitor(c, True)
            row = _find_sb_row(c, dir_id, visitor)
            if not row:
                srv.fail(404, '找不到对应分镜表')
            if note_id and 'resolved' in d:
                c.execute('UPDATE shot_notes SET resolved=? WHERE id=? AND storyboard_id=?', (1 if d['resolved'] else 0, note_id, row['id']))
            else:
                txt = srv.s(d.get('text'), 600)
                if not txt or not shot_id:
                    srv.fail(400, '请输入审片批注内容')
                fref = srv.s(d.get('frame_ref'), 32)
                if fref and not srv._ref_allowed(c, fref, visitor):
                    srv.fail(400, '批注参考图无效或已过期')
                nid = 'sn-' + uuid.uuid4().hex[:14]
                tc = max(0, int(d.get('timecode_ms') or 0))
                c.execute(
                    'INSERT INTO shot_notes(id,storyboard_id,shot_id,timecode_ms,text,frame_ref,resolved,created) VALUES(?,?,?,?,?,?,0,?)',
                    (nid, row['id'], shot_id, tc, txt, fref, int(time.time() * 1000)),
                )
            bundle = sb._load_sb_bundle(c, row, bible=_topic_bible(c, row['topic_id'], visitor))
        return h.send(200, {'storyboard': bundle}, hdr=extra_hdr)

    if p == '/api/storyboard/revise':
        dir_id = srv.s(d.get('direction_id'), 80)
        shot_id = srv.s(d.get('shot_id'), 32)
        feedback = srv.s(d.get('feedback'), 1000)
        lang = 'en' if str(d.get('lang') or '').lower().startswith('en') else 'zh'
        with srv.db() as c:
            visitor = _require_visitor(c, True)
            if visitor is not None:
                srv._throttle(c, 'storyboard', req_ip, srv.MAX_IP_DIRECTOR * 2, '本小时 AI 返修次数较多，请稍后再试。')
            row = _find_sb_row(c, dir_id, visitor)
            if not row:
                srv.fail(404, '找不到对应分镜表')
            data = json.loads(row['data'])
            if not feedback:
                n_rows = c.execute('SELECT text FROM shot_notes WHERE storyboard_id=? AND shot_id=? AND resolved=0 ORDER BY created DESC LIMIT 5', (row['id'], shot_id)).fetchall()
                feedback = '；'.join(r[0] for r in n_rows)
            if not feedback:
                srv.fail(400, '请先输入返修意见或添加审片批注')
            bible_src = d.get('bible') if isinstance(d.get('bible'), dict) else (_topic_bible(c, row['topic_id'], visitor) or {})
        bible = pc.normalize_bible(bible_src)
        updated_shot, u = sb.revise_shot_with_ai(data, shot_id, feedback, bible, bool(d.get('has_refs')), srv.KEYS, lang, srv.fail)
        with srv.db() as c:
            c.execute(
                'UPDATE storyboards SET data=?,total_seconds=?,updated=? WHERE id=?',
                (srv.pack(data), sum(int(x.get('seconds') or 0) for x in data.get('shots') or []), int(time.time() * 1000), row['id']),
            )
            c.execute('UPDATE shot_notes SET resolved=1 WHERE storyboard_id=? AND shot_id=? AND resolved=0', (row['id'], shot_id))
            if u:
                try:
                    usage_ledger.record(c, action='storyboard_revise', visitor=visitor, client_ip=req_ip, **u)
                except Exception:
                    pass
            row2 = c.execute('SELECT * FROM storyboards WHERE id=?', (row['id'],)).fetchone()
            bundle = sb._load_sb_bundle(c, row2, bible=bible or None)
            jobs = _hydrate_sb_jobs(c, [bundle], visitor, srv)
        return h.send(200, {'shot': updated_shot, 'storyboard': bundle, 'jobs': jobs}, hdr=extra_hdr)

    if p == '/api/storyboard/qc':
        dir_id = srv.s(d.get('direction_id'), 80)
        job_id = srv.s(d.get('job_id'), 40)
        lint = None
        mp_to_check = None
        with srv.db() as c:
            visitor = h.visitor(c)
            if visitor is not None:
                srv._throttle(c, 'storyboard_qc', req_ip, 60, '本小时质检次数较多，请稍后再试。')
            if dir_id:
                row = _find_sb_row(c, dir_id, visitor)
                if row:
                    lint = sb._load_sb_bundle(c, row, bible=_topic_bible(c, row['topic_id'], visitor))['lint']
            if job_id:
                jr = c.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()
                if jr and (visitor is None or jr['visitor'] == visitor):
                    cand = media.path(srv.DATA, job_id, image=media.image_job(jr))
                    if cand.is_file():
                        mp_to_check = cand
        media_qc = sb_exp.run_media_qc(mp_to_check) if mp_to_check else None
        return h.send(200, {'lint': lint, 'media_qc': media_qc})

    srv.fail(404, '未找到分镜接口')
