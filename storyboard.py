"""Autonomous AI director storyboard engine, Visual Bible extractor, lens-aware branching, and HTTP API.

Keeps heavy director/storyboard logic cleanly isolated from server.py / director.py / inspire_fast.py
while reusing the existing Gemini multi-key pool, usage_ledger, and SQLite database.
"""
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import re
import threading
import time
import urllib.error
import urllib.request
import uuid

import director
import imgapi
import inspire_fast
import prompt_compiler as pc
import stream_opt

MAX_SHOTS = 12
ALLOWED_ROLES = ('first', 'last', 'key', 'preview')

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


def _extract_partial_plan(raw):
    """Incrementally extract completed director_statement and shot dicts from streaming JSON text."""
    s = str(raw or '')
    dec = json.JSONDecoder()
    stmt = ''
    ms = re.search(r'"director_statement"\s*:\s*', s)
    if ms:
        try:
            val, _ = dec.raw_decode(s, ms.end())
            if isinstance(val, str):
                stmt = val.strip()[:600]
        except Exception:
            pass
    shots = []
    ma = re.search(r'"shots"\s*:\s*\[', s)
    if ma:
        pos = ma.end()
        n = len(s)
        while pos < n:
            while pos < n and s[pos] in ' \t\r\n,':
                pos += 1
            if pos >= n or s[pos] == ']':
                break
            try:
                obj, nxt = dec.raw_decode(s, pos)
            except Exception:
                break
            if isinstance(obj, dict):
                shots.append(obj)
            pos = nxt
    return stmt, shots


def _gemini_stream_plan(keys, body, model='gemini-4-neon', thinking='MEDIUM', on_partial=None, on_chunk=None, timeout=55, hedge_delay=7.0):
    """Stream storyboard JSON over Gemini SSE with staggered 2-key tail hedging (zero thinking downgrade)."""
    gkeys = imgapi.sticky_gemini_keys()
    if not gkeys:
        return _gemini_json_call(keys, body, model=model, thinking=thinking, timeout=timeout, hedge=True)
    if len(gkeys) >= 2:
        off = inspire_fast._next_rot(len(gkeys))
        gkeys = gkeys[off:] + gkeys[:off]
    gcfg = {k: v for k, v in (body.get('generationConfig') or {}).items() if k != 'thinkingConfig'}
    if thinking:
        gcfg['thinkingConfig'] = {'thinkingLevel': thinking}
    payload = stream_opt.json_dumps_bytes({**body, 'generationConfig': gcfg})
    t0 = time.monotonic()
    cancel_ev = threading.Event()
    first_json_ev = threading.Event()
    slot0_done_ev = threading.Event()
    hedge_wake_ev = threading.Event()
    aborted_ev = threading.Event()
    state_lock = threading.Lock()
    active_slot = [None]
    open_resps = []

    def _run_slot(slot_idx, label, gkey, wait_hedge=False):
        try:
            if wait_hedge:
                hedge_wake_ev.wait(timeout=hedge_delay)
                if first_json_ev.is_set() or cancel_ev.is_set():
                    return None, None
            if cancel_ev.is_set():
                return None, None
            url = f'{imgapi.GEMINI_BASE}/models/{model}:streamGenerateContent?alt=sse'
            req = urllib.request.Request(url, data=payload, headers={'Content-Type': 'application/json', 'x-goog-api-key': gkey})
            meta = {}
            raw_parts = []

            def _on_chunk(chunk):
                if cancel_ev.is_set() or not chunk:
                    return
                if chunk.strip():
                    first_json_ev.set()
                    hedge_wake_ev.set()
                if not on_chunk and not on_partial:
                    return
                with state_lock:
                    if active_slot[0] is None:
                        active_slot[0] = slot_idx
                    if active_slot[0] != slot_idx:
                        return
                if on_chunk:
                    on_chunk(chunk)
                elif on_partial:
                    raw_parts.append(chunk)
                    on_partial(''.join(raw_parts))

            with urllib.request.urlopen(req, timeout=timeout) as r:
                with state_lock:
                    if cancel_ev.is_set():
                        return None, None
                    open_resps.append(r)
                raw = director._stream_sse(r, on_chunk=_on_chunk, usage_out=meta, cancel_ev=cancel_ev)
            if cancel_ev.is_set() or not raw:
                return None, None
            parsed = stream_opt.json_loads(raw)
            if not isinstance(parsed, dict):
                return None, None
            in_tok = int(meta.get('promptTokenCount') or 0)
            cached_tok = min(in_tok, max(0, int(meta.get('cachedContentTokenCount') or 0)))
            out_tok = int(meta.get('candidatesTokenCount') or 0) + int(meta.get('thoughtsTokenCount') or 0)
            usage = {
                'provider': 'gemini', 'model': model, 'key_label': label,
                'input_tokens': in_tok, 'cached_input_tokens': cached_tok, 'output_tokens': out_tok,
                'elapsed_ms': max(1, int((time.monotonic() - t0) * 1000)),
            }
            return parsed, usage
        except (BrokenPipeError, ConnectionResetError):
            aborted_ev.set()
            cancel_ev.set()
            hedge_wake_ev.set()
            return None, None
        except director.BlockedError:
            return None, None
        except urllib.error.HTTPError as e:
            if not cancel_ev.is_set() and e.code in (401, 403, 429, 500, 502, 503, 504):
                imgapi.cool_gemini_key(label, 300 if e.code in (401, 403) else (60 if e.code == 429 else 20))
            return None, None
        except Exception:
            if not cancel_ev.is_set():
                imgapi.cool_gemini_key(label, 20)
            return None, None
        finally:
            if slot_idx == 0:
                slot0_done_ev.set()
                hedge_wake_ev.set()

    cand_keys = gkeys[:2]
    pool = ThreadPoolExecutor(max_workers=len(cand_keys))
    try:
        futs = [pool.submit(_run_slot, i, lbl, gk, i == 1) for i, (lbl, gk) in enumerate(cand_keys)]
        for fut in as_completed(futs):
            parsed, usage = fut.result()
            if aborted_ev.is_set():
                break
            if parsed is not None:
                cancel_ev.set()
                first_json_ev.set()
                hedge_wake_ev.set()
                return parsed, usage
    finally:
        cancel_ev.set()
        first_json_ev.set()
        slot0_done_ev.set()
        hedge_wake_ev.set()
        with state_lock:
            to_close = list(open_resps)
            open_resps.clear()
        if to_close:
            inspire_fast._close_responses_async(to_close)
        pool.shutdown(wait=False)
    if aborted_ev.is_set():
        return None, None
    return _gemini_json_call(keys, body, model=model, thinking=thinking, timeout=timeout, hedge=True)


def _gemini_json_call(keys, body, model='gemini-4-neon', thinking='MEDIUM', timeout=45, hedge=False):
    """Run structured JSON generation through the existing Gemini key pool (never OpenAI)."""
    raw, usage = inspire_fast._call_fast_json(
        keys, body, preferred_model=model, thinking_level=thinking, req_timeout=timeout, hedge=hedge,
    )
    if isinstance(raw, dict):
        return raw, usage
    if isinstance(raw, str) and raw.strip():
        try:
            return json.loads(raw), usage
        except Exception:
            m = re.search(r'\{[\s\S]*\}', raw)
            if m:
                return json.loads(m.group(0)), usage
    return None, usage


def extract_bible(d, keys, data_dir, fail):
    """Autonomously extract a structured Visual & Continuity Bible from brief + style + refs."""
    brief = str(d.get('brief') or '').strip()[:6000]
    style = str(d.get('style') or '').strip()[:1200]
    lang = 'en' if str(d.get('lang') or '').strip().lower().startswith('en') else 'zh'
    refs_list = [str(x).strip()[:32] for x in (d.get('refs') if isinstance(d.get('refs'), list) else [])[:4] if str(x).strip()]
    img_parts = director._load_ref_parts({'refs': refs_list}, data_dir) if data_dir and refs_list else []
    if not brief and not style and not img_parts:
        fail(400, '请先提供项目需求或参考图')

    sys_prompt = (
        '你是顶级商业广告制作房的美术指导与摄影指导（DP）。\n'
        '基于客户 Brief、已有基调与上传的参考图，提炼一份精炼、可直接驱动多镜头连戏的【视觉与连贯性圣经（Visual Bible）】。\n'
        '严禁使用空洞 AI 塑料词（如 hyperrealistic/8K/电影感大片/极致高清）；必须给出物理可执行的光位、光比、材质、60-30-10 三枚精准十六进制色值与商业底线规则。\n'
        '严禁在 product_block 中用描述性词写字体/排版样式（如“瓶身丝印极细字样”“印有哑光小字”“微缩说明文字”），否则生图模型会把描述词直接印在包装上；除 Brief 明确给出的品牌名外，包装一律写为洁净素面材质与几何结构。\n'
        '如有参考图，逐一按序识别每张图的角色（product/identity/location/plate/prop/frame/look）与不可变物理事实。\n'
        '只输出严格 JSON 对象。'
        + (' Write all descriptive strings in concise commercial English.' if lang == 'en' else ' 除十六进制色值与角色枚举外全部使用简洁简体中文。')
    )
    ctx = {'项目需求': brief or '(基于参考图提炼)', '已有基调': style, '参考图数量': len(img_parts)}
    body = {
        'systemInstruction': {'parts': [{'text': sys_prompt}]},
        'contents': [{'role': 'user', 'parts': [*img_parts, {'text': json.dumps(ctx, ensure_ascii=False)}]}],
        'generationConfig': {
            'maxOutputTokens': 2048,
            'temperature': 0.45,
            'responseMimeType': 'application/json',
            'responseSchema': {
                'type': 'OBJECT',
                'properties': {
                    'one_liner': {'type': 'STRING'},
                    'product_block': {'type': 'STRING'},
                    'subject_static': {'type': 'STRING'},
                    'subject_dynamic': {'type': 'STRING'},
                    'location_time': {'type': 'STRING'},
                    'lighting_spec': {'type': 'STRING'},
                    'palette_60_30_10': {'type': 'ARRAY', 'items': {'type': 'STRING'}},
                    'optics_feel': {'type': 'STRING'},
                    'audio_bed': {'type': 'STRING'},
                    'imperfections': {'type': 'STRING'},
                    'rules': {'type': 'STRING'},
                    'ref_roles': {
                        'type': 'ARRAY',
                        'items': {
                            'type': 'OBJECT',
                            'properties': {
                                'role': {'type': 'STRING'},
                                'view': {'type': 'STRING'},
                                'note': {'type': 'STRING'},
                            },
                            'required': ['role', 'note'],
                        },
                    },
                },
                'required': ['one_liner', 'location_time', 'lighting_spec', 'palette_60_30_10', 'optics_feel', 'audio_bed', 'imperfections', 'rules'],
            },
        },
    }
    parsed, usage = _gemini_json_call(keys, body, model=inspire_fast.FAST_MODEL, thinking='LOW', timeout=22, hedge=True)
    if not isinstance(parsed, dict):
        fail(502, '视觉圣经提炼失败，请稍后重试')
    # Attach real ref_ids back onto extracted ref_roles by position.
    rr = parsed.get('ref_roles') if isinstance(parsed.get('ref_roles'), list) else []
    for idx, item in enumerate(rr):
        if isinstance(item, dict) and idx < len(refs_list):
            item['ref_id'] = str(refs_list[idx])[:32]
    bible = pc.normalize_bible(parsed)
    return {'bible': bible, 'style_anchor': pc.derive_style_anchor(bible, _normalized=True), 'usage': usage}


def _normalize_shot(raw, idx, bible, has_refs=False, lang='zh', existing_id=None, include_vo=None, _normalized_bible=False, snap_segment=False):
    sh = raw if isinstance(raw, dict) else {}
    sid = str(existing_id or sh.get('id') or f'SHOT-{idx + 1:03d}').strip()[:24]
    if not re.fullmatch(r'[A-Za-z0-9_-]{3,24}', sid):
        sid = f'SHOT-{idx + 1:03d}'
    gen_mode = str(sh.get('gen_mode') or 'first_frame').strip().lower()
    if gen_mode not in ('t2v', 'first_frame', 'first_last', 'ref_multi'):
        gen_mode = 'first_frame'
    try:
        sec = int(round(float(sh.get('seconds') or 10)))
    except Exception:
        sec = 10
    if snap_segment:
        # Enforce 10s / 15s cinematic scene segments (10s max for first_last bridging, never choppy 3-4s shards).
        sec = 10 if (gen_mode == 'first_last' or sec <= 12) else 15
    else:
        sec = max(3, min(10 if gen_mode == 'first_last' else 15, sec))

    def _pick(tbl, val, fallback):
        v = str(val or '').strip()
        if v in tbl:
            return v
        vl = v.lower()
        for k, tup in tbl.items():
            if k.lower() == vl or tup[0] == v:
                return k
        return fallback

    aud_raw = sh.get('audio') if isinstance(sh.get('audio'), dict) else {}
    raw_mode = str(aud_raw.get('mode') or '').strip().lower()
    if include_vo is not None:
        eff_mode = 'same_pass' if include_vo else 'separate'
    elif raw_mode in ('same_pass', 'separate'):
        eff_mode = raw_mode
    else:
        eff_mode = 'separate'
    aud = {
        'mode': eff_mode,
        'vo': str(aud_raw.get('vo') or '').strip()[:260],
        'sfx': str(aud_raw.get('sfx') or '').strip()[:240],
        'bgm': str(aud_raw.get('bgm') or '').strip()[:200],
        'speaker': str(aud_raw.get('speaker') or 'S1').strip()[:8],
        'off_screen': bool(aud_raw.get('off_screen', True)),
    }
    norm = {
        'id': sid,
        'beat_role': str(sh.get('beat_role') or 'hero').strip()[:24],
        'title': str(sh.get('title') or f'镜头 {idx + 1}').strip()[:60],
        'seconds': sec,
        'shot_size': _pick(pc.SHOT_SIZES, sh.get('shot_size'), 'MS'),
        'angle': _pick(pc.CAMERA_ANGLES, sh.get('angle'), 'Eye-Level'),
        'lens': _pick(pc.LENS_OPTICS, sh.get('lens'), '50mm'),
        'camera_move': _pick(pc.CAMERA_MOVES, sh.get('camera_move'), 'Dolly-In'),
        'lighting': _pick(pc.LIGHTING_STYLES, sh.get('lighting'), 'Reverse-Key'),
        'transition_out': _pick(pc.TRANSITIONS, sh.get('transition_out'), 'Cut'),
        'screen_direction': str(sh.get('screen_direction') or 'Neutral').strip()[:32],
        'blocking': pc.strip_plastic(str(sh.get('blocking') or '')[:320]),
        'product_present': bool(sh.get('product_present', True)),
        'gen_mode': gen_mode,
        'keyframe_prompt': pc.strip_plastic(str(sh.get('keyframe_prompt') or sh.get('motion_prompt') or '')[:1200]),
        'end_keyframe_prompt': pc.strip_plastic(str(sh.get('end_keyframe_prompt') or '')[:1200]) if gen_mode == 'first_last' else '',
        'motion_prompt': pc.strip_plastic(str(sh.get('motion_prompt') or sh.get('keyframe_prompt') or '')[:1400]),
        'audio': aud,
        'imperfections': pc.strip_plastic(str(sh.get('imperfections') or '')[:200]),
        'rules': str(sh.get('rules') or '').strip()[:260],
        'video_job_id': str(sh.get('video_job_id') or '').strip()[:40],
        'video_input_hash': str(sh.get('video_input_hash') or '').strip()[:24],
    }
    nb = (bible if (_normalized_bible and isinstance(bible, dict)) else pc.normalize_bible(bible)) if bible else {}
    bhash = (nb.get('content_hash') or pc.compute_bible_hash(nb)) if _normalized_bible and nb else (pc.compute_bible_hash(bible) if bible else '')
    norm['input_hash'] = pc.compute_shot_hash(norm, bible_hash=bhash)
    norm['compiled_image_prompt'] = pc.compile_image_prompt(norm, nb, has_refs=has_refs, end_frame=False, lang=lang, _normalized=bool(nb))
    norm['compiled_end_image_prompt'] = (
        pc.compile_image_prompt(norm, nb, has_refs=has_refs, end_frame=True, lang=lang, _normalized=bool(nb))
        if norm['gen_mode'] == 'first_last' and norm['end_keyframe_prompt'] else ''
    )
    norm['compiled_video_prompt'] = pc.compile_video_prompt(norm, nb, mode=norm['gen_mode'], engine='flow', lang=lang, _normalized=bool(nb))
    norm['compiled_h3_prompt'] = pc.compile_video_prompt(norm, nb, mode=norm['gen_mode'], engine='h3', lang=lang, _normalized=bool(nb))
    return norm


def plan_storyboard(d, keys, data_dir, fail, on_event=None):
    """Autonomously break a creative direction into a production-ready multi-shot storyboard."""
    direction = d.get('direction') if isinstance(d.get('direction'), dict) else {}
    brief = str(d.get('brief') or direction.get('visual_metaphor') or direction.get('title') or '').strip()[:6000]
    if not brief:
        fail(400, '缺少创意方向或需求内容')
    lang = 'en' if str(d.get('lang') or '').strip().lower().startswith('en') else 'zh'
    include_vo = bool(d.get('include_vo'))
    req_sec = int(d.get('total_seconds') or 0)
    req_tpl = str(d.get('template') or 'auto').strip().lower()
    style = str(d.get('style') or '').strip()[:1200]
    tpl_key = req_tpl if req_tpl in pc.COMMERCIAL_TEMPLATES else pc.detect_template(
        brief + ' ' + str(direction.get('title') or ''), req_sec, style
    )
    tpl = pc.COMMERCIAL_TEMPLATES[tpl_key]
    target_sec = req_sec if 10 <= req_sec <= 180 else tpl['total_seconds']
    refs_list = [str(x).strip()[:32] for x in (d.get('refs') if isinstance(d.get('refs'), list) else [])[:4] if str(x).strip()]
    img_parts = director._load_ref_parts({'refs': refs_list}, data_dir) if data_dir and refs_list else []
    bible = pc.normalize_bible(d.get('bible')) if isinstance(d.get('bible'), dict) else pc.normalize_bible({'location_time': style})
    min_n, max_n = tpl['target_shots']

    sys_prompt = (
        '你是顶级商业广告制作房的导演兼摄影指导（DP）。将给定的创意方向拆解成可直接生图、生视频并交付客户的专业多段成片分镜表。\n'
        f'当前商业片型模板：{tpl["label_zh"]}（目标总长约 {target_sec} 秒，段落数 {min_n}-{max_n} 段）。节拍要求：{tpl["guidance"]}\n'
        '硬性工业纪律：\n'
        '1. 【严格使用 10 秒或 15 秒完整段落组合，严禁拆成 3-5 秒碎镜！】每段 seconds 只能填 10 或 15（总和贴近目标总长：优先用 10s 段落以兼顾首尾帧桥接与更低积分成本；需要一气呵成情绪/长镜头段落用 15s，且 15s 段落的 gen_mode 必须为 first_frame，禁止 first_last）。每段内部写出清晰的起承转合微节拍（如 0-3s 起幅 -> 3-7s 推进 -> 7-10s 落幅），保证长片流畅不生硬。\n'
        '2. 相邻段落遵守 30 度法则与轴线连贯（景别或角度明显拉开），明确 transition_out 衔接动机，结尾画面为下一段留出自然过渡空间。\n'
        '3. 末段结尾必须平稳落到清晰 Packshot 产品落版（至少留 3-5 秒静态稳幅与品牌文字负空间）。\n'
        '4. 每镜 VO 旁白字数严格 <= 镜长×3.8 字，留出 15% 呼吸气口；同时给出具体物理 Foley 音效(sfx)与配乐提示(bgm)。'
        + (' 当前为【带台词版】，audio.mode 设为 same_pass。\n' if include_vo else ' 当前为【无台词版（默认）】：视频生成画面严禁念旁白/对白（audio.mode 固定为 separate），audio.vo 仅留简短后期配音参考稿，sfx 与 bgm 必须给出连贯、克制的真实物理拟音与氛围底噪。\n')
        + '5. gen_mode 自动择优：常规镜头用 first_frame（先锁首帧静帧并行出片）；仅在需要精确起止形态变化/转场咬合的 1-2 个关键镜用 first_last 并同时写 end_keyframe_prompt；纯多图元素直出用 ref_multi。\n'
        '6. keyframe_prompt 描述决定性静帧画面（主体/材质/前景中景后景/光位），motion_prompt 只写物理动作变化与运镜，禁用 AI 塑料词、敏感暴力隐喻，严禁写“瓶身丝印XX字样/哑光极简文字/细小说明文字”等元排版描述，除明确品牌名外包装保持洁净无字。\n'
        f'可选枚举严格限定：\n'
        f'- shot_size: {", ".join(pc.SHOT_SIZES.keys())}\n'
        f'- angle: {", ".join(pc.CAMERA_ANGLES.keys())}\n'
        f'- lens: {", ".join(pc.LENS_OPTICS.keys())}\n'
        f'- camera_move: {", ".join(pc.CAMERA_MOVES.keys())}\n'
        f'- lighting: {", ".join(pc.LIGHTING_STYLES.keys())}\n'
        f'- transition_out: {", ".join(pc.TRANSITIONS.keys())}\n'
        '只输出严格 JSON 对象。'
        + (' Write descriptive text in concise commercial English.' if lang == 'en' else ' 除枚举外全部使用简洁简体中文。')
    )
    ctx = {
        '原始需求': brief,
        '当前创意方向': {k: str(direction.get(k) or '')[:500] for k in ('tag', 'title', 'why_unexpected', 'visual_metaphor', 'hook_line')},
        '视觉圣经': {k: bible[k] for k in ('one_liner', 'product_block', 'subject_static', 'subject_dynamic', 'location_time', 'lighting_spec', 'palette_60_30_10', 'optics_feel', 'audio_bed', 'rules') if bible.get(k)},
        '额外导演指令': str(d.get('steer') or '')[:500],
    }
    shot_schema = {
        'type': 'OBJECT',
        'properties': {
            'beat_role': {'type': 'STRING'},
            'title': {'type': 'STRING'},
            'seconds': {'type': 'INTEGER'},
            'shot_size': {'type': 'STRING'},
            'angle': {'type': 'STRING'},
            'lens': {'type': 'STRING'},
            'camera_move': {'type': 'STRING'},
            'lighting': {'type': 'STRING'},
            'transition_out': {'type': 'STRING'},
            'screen_direction': {'type': 'STRING'},
            'blocking': {'type': 'STRING'},
            'product_present': {'type': 'BOOLEAN'},
            'gen_mode': {'type': 'STRING'},
            'keyframe_prompt': {'type': 'STRING'},
            'end_keyframe_prompt': {'type': 'STRING'},
            'motion_prompt': {'type': 'STRING'},
            'imperfections': {'type': 'STRING'},
            'rules': {'type': 'STRING'},
            'audio': {
                'type': 'OBJECT',
                'properties': {
                    'mode': {'type': 'STRING'},
                    'vo': {'type': 'STRING'},
                    'sfx': {'type': 'STRING'},
                    'bgm': {'type': 'STRING'},
                    'speaker': {'type': 'STRING'},
                    'off_screen': {'type': 'BOOLEAN'},
                },
                'required': ['vo', 'sfx', 'bgm'],
            },
        },
        'required': ['beat_role', 'title', 'seconds', 'shot_size', 'angle', 'lens', 'camera_move', 'lighting', 'transition_out', 'blocking', 'gen_mode', 'keyframe_prompt', 'motion_prompt', 'audio'],
    }
    body = {
        'systemInstruction': {'parts': [{'text': sys_prompt}]},
        'contents': [{'role': 'user', 'parts': [*img_parts, {'text': json.dumps(ctx, ensure_ascii=False)}]}],
        'generationConfig': {
            'maxOutputTokens': 12288 if max_n > 6 else 8192,
            'temperature': 0.65,
            'responseMimeType': 'application/json',
            'responseSchema': {
                'type': 'OBJECT',
                'properties': {
                    'director_statement': {'type': 'STRING'},
                    'shots': {'type': 'ARRAY', 'items': shot_schema},
                },
                'required': ['director_statement', 'shots'],
            },
        },
    }
    if on_event is not None:
        parser = stream_opt.IncrementalCardJsonParser()
        emitted_stmt = ['']
        emitted_n = [0]

        def _on_plan_chunk(chunk):
            parser.feed(chunk)
            stmt_val = parser._obj.get('director_statement')
            if isinstance(stmt_val, str):
                stmt = stmt_val.strip()[:600]
                if stmt and stmt != emitted_stmt[0]:
                    emitted_stmt[0] = stmt
                    on_event({'type': 'statement', 'director_statement': stmt, 'template': tpl_key})
            raw_shots = parser._obj.get('shots') if isinstance(parser._obj.get('shots'), list) else (
                parser._arr_items if parser._arr_key == 'shots' else ()
            )
            while emitted_n[0] < len(raw_shots) and emitted_n[0] < MAX_SHOTS:
                idx = emitted_n[0]
                item = raw_shots[idx]
                emitted_n[0] += 1
                if isinstance(item, dict):
                    norm = _normalize_shot(item, idx, bible, has_refs=bool(refs_list), lang=lang, include_vo=include_vo, _normalized_bible=True, snap_segment=True)
                    on_event({'type': 'shot', 'index': idx, 'shot': norm, 'template': tpl_key})

        parsed, usage = _gemini_stream_plan(keys, body, model='gemini-4-neon', thinking='MEDIUM', on_chunk=_on_plan_chunk, timeout=(65 if max_n > 6 else 55))
    else:
        parsed, usage = _gemini_json_call(keys, body, model='gemini-4-neon', thinking='MEDIUM', timeout=(60 if max_n > 6 else 50), hedge=True)
    if not isinstance(parsed, dict) or not isinstance(parsed.get('shots'), list) or not parsed['shots']:
        fail(502, 'AI 分镜拆解失败，请重试')

    shots = [
        _normalize_shot(raw, i, bible, has_refs=bool(refs_list), lang=lang, include_vo=include_vo, _normalized_bible=True, snap_segment=True)
        for i, raw in enumerate(parsed['shots'][:MAX_SHOTS])
    ]
    lint = pc.lint_storyboard(shots, bible, template=tpl_key)
    return {
        'template': tpl_key,
        'include_vo': include_vo,
        'director_statement': str(parsed.get('director_statement') or '').strip()[:600],
        'shots': shots,
        'total_seconds': sum(s['seconds'] for s in shots),
        'bible_hash': bible['content_hash'],
        'lint': lint,
        'usage': usage,
    }


def revise_shot_with_ai(sb_data, target_shot_id, feedback, bible, has_refs, keys, lang, fail):
    """Rewrite a single shot in-place based on natural-language or timecode screening feedback."""
    shots = sb_data.get('shots') or []
    idx = next((i for i, s in enumerate(shots) if s.get('id') == target_shot_id), -1)
    if idx < 0:
        fail(404, '找不到目标镜头')
    cur = shots[idx]
    prev_sh = shots[idx - 1] if idx > 0 else None
    next_sh = shots[idx + 1] if idx + 1 < len(shots) else None
    sys_prompt = (
        '你是商业广告片场的执行导演。根据审片返修意见，仅精准改写这 1 个镜头，保持与前后镜头的空间轴线、光影色板和视觉圣经高度连贯。'
        '只输出修改后的单镜头 JSON 对象，字段名与原镜头一致，严禁编造塑料词。'
    )
    ctx = {
        '待返修镜头': cur,
        '返修意见': str(feedback or '').strip()[:1000],
        '上一镜摘要': ({k: prev_sh.get(k) for k in ('id', 'shot_size', 'angle', 'transition_out', 'blocking')} if prev_sh else None),
        '下一镜摘要': ({k: next_sh.get(k) for k in ('id', 'shot_size', 'angle', 'blocking')} if next_sh else None),
        '视觉圣经': {k: bible.get(k) for k in ('product_block', 'lighting_spec', 'palette_60_30_10', 'rules') if bible.get(k)},
    }
    body = {
        'systemInstruction': {'parts': [{'text': sys_prompt}]},
        'contents': [{'role': 'user', 'parts': [{'text': json.dumps(ctx, ensure_ascii=False)}]}],
        'generationConfig': {'maxOutputTokens': 3072, 'temperature': 0.5, 'responseMimeType': 'application/json'},
    }
    parsed, usage = _gemini_json_call(keys, body, model=inspire_fast.FAST_MODEL, thinking='LOW', timeout=25, hedge=True)
    if not isinstance(parsed, dict):
        fail(502, 'AI 返修镜头失败，请重试')
    merged = {**cur, **parsed}
    nb = pc.normalize_bible(bible) if bible else {}
    updated = _normalize_shot(merged, idx, nb, has_refs=has_refs, lang=lang, existing_id=cur['id'], _normalized_bible=bool(nb))
    # Clear old video hash binding since shot changed, keeping history cleanly in SQLite.
    shots[idx] = updated
    return updated, usage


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
        # Prioritize first_last (end_frame) shots first so Flow's 2 slots grab bridged shots while single-frame shots overflow to Vertex API.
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
