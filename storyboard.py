"""Autonomous AI director storyboard engine, Visual Bible extractor, lens-aware branching, and HTTP API.

Keeps heavy director/storyboard logic cleanly isolated from server.py / director.py / inspire_fast.py
while reusing the existing Gemini multi-key pool, usage_ledger, and SQLite database.
"""
import json

import director
import imgapi
import inspire_fast
import prompt_compiler as pc
import storyboard_llm
import stream_opt

MAX_SHOTS = storyboard_llm.MAX_SHOTS
ALLOWED_ROLES = ('first', 'last', 'key', 'preview')

# Re-export split LLM helpers so all callers, routes, and tests remain 100% compatible.
_SB_HEDGER = storyboard_llm._SB_HEDGER
clear_bible_cache = storyboard_llm.clear_bible_cache
_extract_partial_plan = storyboard_llm._extract_partial_plan
_gemini_stream_plan = storyboard_llm._gemini_stream_plan
_gemini_json_call = storyboard_llm._gemini_json_call
extract_bible = storyboard_llm.extract_bible
_normalize_shot = storyboard_llm._normalize_shot
plan_storyboard = storyboard_llm.plan_storyboard
revise_shot_with_ai = storyboard_llm.revise_shot_with_ai

_LENS_ARCHETYPES = {
    'visual': (
        ('高调影棚白光', 'High-Key Studio', '保留核心叙事与主体，改用高调通透影棚柔光(2:1)、低饱和留白与洁净商业质感重塑画面'),
        ('暗调雕塑轮廓', 'Chiaroscuro Noir', '保留核心叙事与主体，改用暗调 8:1 强对比、大面积负补光黑旗与锐利轮廓背光雕刻材质'),
        ('黄金逆光胶片', 'Golden Anamorphic', '保留核心叙事与主体，改用低角度黄金时刻暖逆光、35mm 电影颗粒与冷暖色温撞色'),
        ('硬光焦散奇观', 'Hard Caustics', '保留核心叙事与主体，用点状硬光穿透玻璃/水体/金属投射灵动折射焦散光纹'),
        ('冷调未来实景', 'Practical Cool', '保留核心叙事与主体，用冷蓝建筑阴影撞击局部暖实景台灯/屏幕光打造高级科技感'),
        ('极简色块装置', 'Color Script', '保留核心叙事与主体，严格执行 60-30-10 色板层次把品牌主色浓缩到 10% 点睛焦点'),
    ),
    'camera': (
        ('探针微距穿行', 'Probe Macro', '保留核心卖点，用 24mm 探针微距贴物穿行与深景深制造令人屏息的微观奇观'),
        ('一镜到底跟拍', 'Tracking Oner', '保留核心卖点，用流畅斯坦尼康跟拍与前景遮挡自然转场一气呵成完成空间推进'),
        ('逆向本体视角', 'Inverse POV', '保留核心卖点，将机位固定在产品/器物/容器内部以逆向第一视角反观人物互动'),
        ('长焦压缩凝视', 'Telephoto Focus', '保留核心卖点，用 85-135mm 长焦压缩背景与移焦切换(Rack Focus)制造克制电影张力'),
        ('垂直几何顶拍', 'Overhead Flat-Lay', '保留核心卖点，以 90 度垂直顶拍与对称几何秩序构建截屏即海报的桌面美学'),
        ('升格流体定格', 'High-Speed SlowMo', '保留核心卖点，用 120-1000fps 高速升格配微幅 30 度环绕凝固飞溅/雾化/机械咬合瞬间'),
    ),
    'beat': (
        ('反常识3秒钩子', 'Pattern Interrupt', '保持视觉世界观，重写前 3 秒强反差开场画面与一句直击痛点的 15 字内自然口语金句'),
        ('先抑后扬反转', 'Tension & Turn', '保持视觉世界观，前 5 秒极度放大真实生活窘境，第 6 秒用清脆拟音与英雄产品一秒破局'),
        ('极简无词拟音', 'Foley Minimal', '保持视觉世界观，砍掉冗长旁白，用 0-12 字极简金句配合超写实物理拟音与 0.3s 静音气口拉满高级感'),
        ('证据阶梯递进', 'Proof Ladder', '保持视觉世界观，将中段改造成“宏观困境 -> 微距机理 -> 即时结果”三拍实证递进'),
        ('情绪余韵落版', 'Emotional Payoff', '保持视觉世界观，强化人物眼神光微表情回落，自然过渡到 >=4 秒雕塑感品牌 Packshot'),
        ('节奏加速卡点', 'Kinetic Cut', '保持视觉世界观，采用动作匹配剪辑(Match-on-Action)与声先画入(J-Cut)打造高完播社媒节奏'),
    ),
}


def setup(c):
    """Initialize standalone storyboard tables in studio.sqlite (zero impact on topics/jobs)."""
    c.executescript("""
    CREATE TABLE IF NOT EXISTS storyboards(
      id TEXT PRIMARY KEY,
      topic_id TEXT NOT NULL,
      direction_id TEXT NOT NULL,
      visitor TEXT,
      template TEXT,
      total_seconds INTEGER,
      aspect TEXT,
      data TEXT NOT NULL,
      bible_hash TEXT,
      updated INTEGER NOT NULL
    );
    CREATE INDEX IF NOT EXISTS sb_dir_idx ON storyboards(direction_id, updated DESC);
    CREATE INDEX IF NOT EXISTS sb_topic_idx ON storyboards(topic_id, updated DESC);
    CREATE TABLE IF NOT EXISTS shot_frames(
      id TEXT PRIMARY KEY,
      storyboard_id TEXT NOT NULL,
      shot_id TEXT NOT NULL,
      role TEXT NOT NULL,
      job_id TEXT,
      ref_id TEXT,
      compiled_prompt TEXT,
      input_hash TEXT,
      active INTEGER NOT NULL DEFAULT 1,
      created INTEGER NOT NULL
    );
    CREATE INDEX IF NOT EXISTS sf_sb_shot_idx ON shot_frames(storyboard_id, shot_id, role, active);
    CREATE INDEX IF NOT EXISTS sf_sb_created_idx ON shot_frames(storyboard_id, created DESC);
    CREATE INDEX IF NOT EXISTS sf_active_ref_idx ON shot_frames(ref_id) WHERE active=1 AND ref_id IS NOT NULL AND ref_id!='';
    CREATE TABLE IF NOT EXISTS shot_notes(
      id TEXT PRIMARY KEY,
      storyboard_id TEXT NOT NULL,
      shot_id TEXT NOT NULL,
      timecode_ms INTEGER NOT NULL DEFAULT 0,
      text TEXT NOT NULL,
      frame_ref TEXT,
      resolved INTEGER NOT NULL DEFAULT 0,
      created INTEGER NOT NULL
    );
    CREATE INDEX IF NOT EXISTS sn_sb_idx ON shot_notes(storyboard_id, shot_id, created DESC);
    CREATE INDEX IF NOT EXISTS sn_sb_created_idx ON shot_notes(storyboard_id, created DESC);
    CREATE INDEX IF NOT EXISTS sn_unresolved_ref_idx ON shot_notes(frame_ref) WHERE resolved=0 AND frame_ref IS NOT NULL AND frame_ref!='';
    """)


def active_refs(c):
    """Return ref_ids referenced by active storyboard frames or screening notes so purge keeps them."""
    keep = set()
    try:
        for r in c.execute("SELECT ref_id FROM shot_frames WHERE active=1 AND ref_id IS NOT NULL AND ref_id!=''"):
            keep.add(r[0])
        for r in c.execute("SELECT frame_ref FROM shot_notes WHERE resolved=0 AND frame_ref IS NOT NULL AND frame_ref!=''"):
            keep.add(r[0])
    except Exception:
        pass
    return keep


def lens_archetypes(lens):
    """Return 6 director archetypes for a given downward-expansion lens (or None for default)."""
    key = str(lens or '').strip().lower()
    return _LENS_ARCHETYPES.get(key)


def enrich_inspire_payload(d):
    """Autonomously route downward expansion lens and enrich context with Visual Bible + ancestor lineage."""
    if not isinstance(d, dict):
        return d
    req_lens = str(d.get('branch_lens') or 'auto').strip().lower()
    steer = str(d.get('steer') or '').strip()
    parent = d.get('parent_angle') if isinstance(d.get('parent_angle'), dict) else None
    if req_lens == 'auto' and parent:
        inferred = pc.infer_branch_lens(steer, parent)
        if inferred in ('visual', 'camera', 'beat'):
            d['branch_lens'] = inferred
        else:
            d['branch_lens'] = 'concept'
    elif req_lens not in ('auto', 'concept', 'visual', 'camera', 'beat'):
        d['branch_lens'] = 'auto'

    bible = d.get('bible') if isinstance(d.get('bible'), dict) else None
    if bible:
        nb = pc.normalize_bible(bible)
        if not str(d.get('style') or '').strip():
            derived = pc.derive_style_anchor(nb, _normalized=True)
            if derived:
                d['style'] = derived
        bits = []
        if nb.get('product_block'):
            bits.append(f"产品硬锁：{nb['product_block']}")
        if nb.get('subject_static'):
            bits.append(f"人物锁定：{nb['subject_static']}")
        if nb.get('lighting_spec'):
            bits.append(f"布光方案：{nb['lighting_spec']}")
        if nb.get('palette_60_30_10'):
            bits.append(f"60-30-10 色板：{' / '.join(nb['palette_60_30_10'])}")
        if nb.get('rules'):
            bits.append(f"商业底线：{nb['rules']}")
        if bits:
            d['_bible_summary'] = '；'.join(bits)[:900]

    lineage = d.get('lineage') if isinstance(d.get('lineage'), list) else []
    clean_lin = [str(x).strip()[:100] for x in lineage[:6] if str(x).strip()]
    if clean_lin:
        d['_lineage_text'] = ' -> '.join(clean_lin)
    return d


def polish_expanded_prompts(out, d):
    """Apply anti-plastic & Visual Bible continuity polish to Pitch single-card expanded prompts."""
    if not isinstance(out, dict):
        return out
    bible = d.get('bible') if isinstance(d.get('bible'), dict) else None
    lang = 'en' if str(d.get('lang') or '').strip().lower().startswith('en') else 'zh'
    if out.get('image_prompt'):
        ip = pc.strip_plastic(out['image_prompt'])
        if bible and bible.get('rules') and bible['rules'][:18] not in ip:
            ip = (ip + ' ' + bible['rules']).strip()
        out['image_prompt'] = ip[:3000]
    if out.get('video_prompt'):
        vp = pc.strip_plastic(out['video_prompt'])
        if not bool(d.get('include_vo')):
            no_vo = 'No spoken voiceover or dialogue; keep only natural physical Foley and ambient sound.' if lang == 'en' else '无语音旁白与人物对白，仅保留真实物理环境拟音与自然氛围声。'
            if 'no spoken' not in vp.lower() and '无语音' not in vp:
                vp = (vp + ' ' + no_vo).strip()
        if 'no on-screen' not in vp.lower() and '不叠加' not in vp and '无字幕' not in vp:
            guard = 'Clean frame without text overlays or subtitles.' if lang == 'en' else '画面保持纯净无字幕文字水印。'
            vp = (vp + ' ' + guard).strip()
        out['video_prompt'] = vp[:3000]
    return out


def build_turnaround_prompt(bible, target='product', has_refs=False, lang='zh'):
    """Build a studio 2-row turnaround / multi-angle anchor sheet prompt for Veo/Nano Banana lock."""
    b = pc.normalize_bible(bible)
    if target == 'identity':
        subj = b.get('subject_static') or b.get('one_liner') or 'the commercial hero talent'
        dyn = b.get('subject_dynamic') or ''
        core = (
            f'Clean studio character turnaround reference sheet on neutral matte mid-gray seamless backdrop, '
            f'two neat rows: top row shows front, left profile, right profile, and back full-body standing views; '
            f'bottom row shows front, three-quarter left, and three-quarter right neutral-expression headshots. '
            f'Subject: {subj} {dyn}. Even soft studio lighting, consistent proportions, authentic skin texture, zero decorative text.'
        )
    else:
        prod = b.get('product_block') or b.get('one_liner') or 'the commercial hero product'
        core = (
            f'Clean commercial product turnaround anchor sheet on neutral matte light-gray studio sweep, '
            f'four crisp orthographic-style angles arranged in a 2x2 grid: front hero label view, 45-degree three-quarter view, '
            f'side profile showing thickness and silhouette, and tight macro material detail view. '
            f'Product: {prod}. Soft controlled strip-box highlights, accurate label typography, grounded contact shadows, zero watermarks.'
        )
    if has_refs:
        lock = 'Preserve exact geometry, facial identity, typography, and surface finish from attached reference image(s). '
        core = lock + core
    if b.get('rules'):
        core = core + ' ' + b['rules']
    return core[:3000]


def _build_sb_bundle(row, frames_by_shot, notes_by_shot, bible=None, cur_bhash=None):
    data = json.loads(row['data'])
    shots = data.get('shots') or []
    sb_id = row['id']
    if cur_bhash is None:
        cur_bhash = pc.compute_bible_hash(bible) if bible else (row['bible_hash'] or '')

    enriched = []
    for sh in shots:
        s = dict(sh)
        expected_hash = pc.compute_shot_hash(s, bible_hash=cur_bhash) if bible else (s.get('input_hash') or '')
        s['input_hash'] = expected_hash
        s_frames = frames_by_shot.get(s['id'], [])
        active_first = next((x for x in s_frames if x['role'] == 'first' and x['active']), None)
        active_last = next((x for x in s_frames if x['role'] == 'last' and x['active']), None)
        s['frames'] = s_frames[:12]
        s['notes'] = notes_by_shot.get(s['id'], [])[:20]
        s['first_stale'] = bool(active_first and expected_hash and active_first.get('input_hash') and active_first['input_hash'] != expected_hash)
        s['last_stale'] = bool(active_last and expected_hash and active_last.get('input_hash') and active_last['input_hash'] != expected_hash)
        s['video_stale'] = bool(s.get('video_job_id') and expected_hash and s.get('video_input_hash') and s['video_input_hash'] != expected_hash)
        s['stale'] = s['first_stale'] or s['last_stale'] or s['video_stale']
        enriched.append(s)

    tpl = row['template'] or data.get('template') or '60s_brand'
    lint = pc.lint_storyboard(enriched, bible, template=tpl)
    return {
        'id': sb_id,
        'topic_id': row['topic_id'],
        'direction_id': row['direction_id'],
        'template': tpl,
        'include_vo': bool(data.get('include_vo', any((s.get('audio') or {}).get('mode') == 'same_pass' for s in enriched))),
        'total_seconds': sum(int(x.get('seconds') or 0) for x in enriched),
        'aspect': row['aspect'] or data.get('aspect') or '16:9',
        'title': data.get('title') or '',
        'director_statement': data.get('director_statement') or '',
        'bible_hash': cur_bhash,
        'bible_changed': bool(cur_bhash and row['bible_hash'] and cur_bhash != row['bible_hash']),
        'shots': enriched,
        'lint': lint,
        'updated': row['updated'],
    }


def _load_sb_bundle(c, row, bible=None):
    sb_id = row['id']
    f_rows = c.execute(
        'SELECT * FROM shot_frames WHERE storyboard_id=? ORDER BY created DESC', (sb_id,)
    ).fetchall()
    n_rows = c.execute(
        'SELECT * FROM shot_notes WHERE storyboard_id=? ORDER BY created DESC', (sb_id,)
    ).fetchall()
    frames_by_shot = {}
    for fr in f_rows:
        fd = dict(fr)
        frames_by_shot.setdefault(fd['shot_id'], []).append(fd)
    notes_by_shot = {}
    for nr in n_rows:
        nd = dict(nr)
        notes_by_shot.setdefault(nd['shot_id'], []).append(nd)
    return _build_sb_bundle(row, frames_by_shot, notes_by_shot, bible=bible)


def load_sb_bundles(c, sb_rows, bible=None):
    """Batch-load storyboard bundles for multiple rows in 2 SQL queries (eliminates N+1 on topic view)."""
    rows = list(sb_rows or ())
    if not rows:
        return []
    sb_ids = [r['id'] for r in rows]
    ph = ','.join('?' for _ in sb_ids)
    f_rows = c.execute(
        f'SELECT * FROM shot_frames WHERE storyboard_id IN ({ph}) ORDER BY created DESC', tuple(sb_ids)
    ).fetchall()
    n_rows = c.execute(
        f'SELECT * FROM shot_notes WHERE storyboard_id IN ({ph}) ORDER BY created DESC', tuple(sb_ids)
    ).fetchall()
    frames_by_sb = {}
    for fr in f_rows:
        fd = dict(fr)
        frames_by_sb.setdefault(fd['storyboard_id'], {}).setdefault(fd['shot_id'], []).append(fd)
    notes_by_sb = {}
    for nr in n_rows:
        nd = dict(nr)
        notes_by_sb.setdefault(nd['storyboard_id'], {}).setdefault(nd['shot_id'], []).append(nd)
    cur_bhash = pc.compute_bible_hash(bible) if bible else None
    return [
        _build_sb_bundle(
            r,
            frames_by_sb.get(r['id'], {}),
            notes_by_sb.get(r['id'], {}),
            bible=bible,
            cur_bhash=(cur_bhash if bible else (r['bible_hash'] or '')),
        )
        for r in rows
    ]


def _plan_auto_produce(sb, stage, topic_refs, aspect, engine, lang, job_states=None):
    """Build autonomous batch dispatch tasks for missing/stale/failed keyframes or videos."""
    tasks = []
    ready_n = 0
    stale_n = 0
    failed_n = 0
    jstates = job_states if isinstance(job_states, dict) else {}

    def _is_failed(jid):
        return bool(jid) and jstates.get(jid) in ('failed', 'cancelled')

    for sh in sb.get('shots') or []:
        sid = sh['id']
        s_frames = sh.get('frames') or []
        af = next((x for x in s_frames if x['role'] == 'first' and x['active']), None)
        al = next((x for x in s_frames if x['role'] == 'last' and x['active']), None)
        if stage == 'keyframes':
            f_fail = bool(af) and not af.get('ref_id') and _is_failed(af.get('job_id'))
            l_fail = bool(al) and not al.get('ref_id') and _is_failed(al.get('job_id'))
            need_first = (not af) or bool(sh.get('first_stale')) or f_fail
            need_last = sh.get('gen_mode') == 'first_last' and bool(sh.get('end_keyframe_prompt')) and (
                (not al) or bool(sh.get('last_stale')) or l_fail
            )
            if not need_first and not need_last:
                ready_n += 1
            if sh.get('first_stale') or sh.get('last_stale'):
                stale_n += 1
            if f_fail:
                failed_n += 1
            if l_fail and sh.get('gen_mode') == 'first_last':
                failed_n += 1
            if need_first:
                tasks.append({
                    'shot_id': sid,
                    'frame_role': 'first',
                    'kind': 'image',
                    'prompt': sh.get('compiled_image_prompt') or sh.get('keyframe_prompt') or '',
                    'aspect': aspect,
                    'refs': list(topic_refs[:4]),
                    'input_hash': sh.get('input_hash') or '',
                    'slug': sid.lower(),
                })
            if need_last:
                tasks.append({
                    'shot_id': sid,
                    'frame_role': 'last',
                    'kind': 'image',
                    'prompt': sh.get('compiled_end_image_prompt') or sh.get('end_keyframe_prompt') or '',
                    'aspect': aspect,
                    'refs': list(topic_refs[:4]),
                    'input_hash': sh.get('input_hash') or '',
                    'slug': f'{sid.lower()}-end',
                })
        else:
            vjid = sh.get('video_job_id')
            v_fail = _is_failed(vjid)
            has_vid = bool(vjid) and not bool(sh.get('video_stale')) and not v_fail
            if has_vid:
                ready_n += 1
                continue
            if sh.get('video_stale'):
                stale_n += 1
            if v_fail:
                failed_n += 1
            f_ref = (af or {}).get('ref_id') or ''
            l_ref = (al or {}).get('ref_id') or ''
            sec = int(sh.get('seconds') or 5)
            shot_obj = {
                'seconds': min(sec, 10) if (f_ref and l_ref) else sec,
                'prompt': sh.get('compiled_video_prompt') or sh.get('motion_prompt') or '',
                'h3_prompt': sh.get('compiled_h3_prompt') or '',
            }
            if engine != 'h3':
                if f_ref and l_ref:
                    shot_obj['frame'] = f_ref
                    shot_obj['end_frame'] = l_ref
                elif f_ref:
                    shot_obj['frame'] = f_ref
                elif topic_refs:
                    shot_obj['refs'] = list(topic_refs[:6])
            tasks.append({
                'shot_id': sid,
                'kind': 'video',
                'seconds': shot_obj['seconds'],
                'aspect': aspect,
                'engine': engine,
                'shot': shot_obj,
                'input_hash': sh.get('input_hash') or '',
                'slug': sid.lower(),
            })
    if stage == 'videos' and engine != 'h3':
        tasks.sort(key=lambda t: 0 if (t.get('shot') or {}).get('end_frame') else 1)
    est_credits = sum(director.flow_credits(t.get('seconds') or 5) for t in tasks if t['kind'] == 'video')
    return {
        'stage': stage,
        'ready_count': ready_n,
        'pending_count': len(tasks),
        'stale_count': stale_n,
        'failed_count': failed_n,
        'estimated_credits': est_credits,
        'tasks': tasks,
    }


def handle_http(h, p, qs, d, cookie_attr, srv):
    """Delegate /api/storyboard/* HTTP routing to storyboard_routes."""
    import storyboard_routes
    return storyboard_routes.handle_http(h, p, qs, d, cookie_attr, srv)
