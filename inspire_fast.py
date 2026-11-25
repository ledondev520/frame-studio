"""Fast dual-speed slot orchestration, 3-way parallel Gemini 4 Neon fan-out, and 3s prompt expansion."""
import base64
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import director
import imgapi
import media
import refs as refs_mod
import usage_ledger

FAST_MODEL = 'gemini-3.8-flash'
EXPAND_MODEL = 'gemini-3.8-flash'


def _call_fast_json(keys, body, preferred_model=FAST_MODEL, thinking_level='LOW', req_timeout=12):
    """Run a quick non-streaming JSON call across Vertex / Gemini API sticky keys."""
    t0 = time.monotonic()
    gkeys = imgapi.sticky_gemini_keys()
    key_path = Path(keys) / 'vertex-api-key' if keys else None
    proj = director._resolve_project(keys)
    has_vertex = bool(key_path and key_path.is_file() and proj and proj != director.DEFAULT_PROJECT)

    attempts = []
    if has_vertex and not director._vertex_cooled(preferred_model):
        attempts.append(('vertex', preferred_model, 'vertex', None))
    for label, gkey in gkeys:
        attempts.append(('gemini', preferred_model, label, gkey))
    if has_vertex and preferred_model != FAST_MODEL and not director._vertex_cooled(FAST_MODEL):
        attempts.append(('vertex', FAST_MODEL, 'vertex', None))
    if preferred_model != FAST_MODEL:
        for label, gkey in gkeys[:2]:
            attempts.append(('gemini', FAST_MODEL, label, gkey))

    for prov, model_name, label, gkey in attempts:
        gcfg = {k: v for k, v in (body.get('generationConfig') or {}).items() if k != 'thinkingConfig'}
        if thinking_level:
            gcfg['thinkingConfig'] = {'thinkingLevel': thinking_level}
        req_body = {**body, 'generationConfig': gcfg}
        payload = json.dumps(req_body).encode()
        try:
            if prov == 'vertex':
                url = f'https://aiplatform.googleapis.com/v1/projects/{proj}/locations/global/publishers/google/models/{model_name}:generateContent'
                hdr = {'Content-Type': 'application/json', 'X-goog-api-key': key_path.read_text().strip()}
            else:
                url = f'{imgapi.GEMINI_BASE}/models/{model_name}:generateContent'
                hdr = {'Content-Type': 'application/json', 'x-goog-api-key': gkey}
            req = urllib.request.Request(url, data=payload, headers=hdr)
            with urllib.request.urlopen(req, timeout=req_timeout) as r:
                ev = json.load(r)
            raw, _ = director._inspect_event(ev)
            obj = json.loads(raw)
            if not isinstance(obj, dict):
                continue
            m = ev.get('usageMetadata') if isinstance(ev.get('usageMetadata'), dict) else {}
            in_tok = int(m.get('promptTokenCount') or 0)
            cached_tok = min(in_tok, max(0, int(m.get('cachedContentTokenCount') or 0)))
            out_tok = int(m.get('candidatesTokenCount') or 0) + int(m.get('thoughtsTokenCount') or 0)
            usage = {
                'provider': prov,
                'model': model_name,
                'key_label': label,
                'input_tokens': in_tok,
                'cached_input_tokens': cached_tok,
                'output_tokens': out_tok,
                'elapsed_ms': max(1, int((time.monotonic() - t0) * 1000)),
            }
            return obj, usage
        except urllib.error.HTTPError as e:
            if prov == 'vertex' and e.code in (429, 500, 502, 503, 504):
                director._cool_vertex(model_name, 120 if e.code == 429 else 30)
            elif prov == 'gemini' and e.code in (401, 403, 429, 500, 502, 503, 504):
                imgapi.cool_gemini_key(label, 300 if e.code in (401, 403) else (60 if e.code == 429 else 20))
            continue
        except (TimeoutError, urllib.error.URLError):
            if prov == 'vertex':
                director._cool_vertex(model_name, 120)
            else:
                imgapi.cool_gemini_key(label, 20)
            continue
        except Exception:
            continue
    return None, None


def _aspect_instruction(req_aspect):
    if req_aspect == 'portrait':
        return '用户锁定竖屏（9:16 视频 / 3:4 概念图）：style_anchor 开头明确写明 9:16 竖屏。'
    if req_aspect == 'landscape':
        return '用户锁定横屏（16:9 视频 / 4:3 概念图）：style_anchor 开头明确写明 16:9 横屏。'
    if req_aspect == 'square':
        return '用户锁定 1:1 方幅构图：style_anchor 开头明确写明 1:1 方幅。'
    return '未强制画幅，按产品与投放场景自主判定（手机单品/竖剧优先 9:16 竖屏，宽银幕叙事/空间纵深选 16:9 横屏），务必在 style_anchor 开头明确写清 9:16 或 16:9。'


def fast_plan_slots(d, keys, image_parts=None):
    """~2-4s call returning diagnosis, style_anchor, and 3 non-overlapping breakthrough slots."""
    brief = str(d.get('brief') or d.get('idea') or '').strip()[:3000]
    parent = d.get('parent_angle') if isinstance(d.get('parent_angle'), dict) else None
    if not brief and not parent and not image_parts:
        return None, None
    lang = 'en' if str(d.get('lang') or '').strip().lower().startswith('en') else 'zh'
    req_aspect = str(d.get('aspect') or 'auto').strip().lower()
    style = str(d.get('style') or '').strip()[:1200]
    steer = str(d.get('steer') or '').strip()[:1000]
    existing = [str(x).strip()[:80] for x in (d.get('existing_titles') or [])[:24] if str(x).strip()]

    sys_prompt = (
        '你是商业广告创意总监。基于客户简报，极速完成「破局诊断 + 视觉基调 + 3个互不撞车的破局切口槽位规划」，输出严格 JSON 对象：\n'
        '- topic_title（14字以内项目短标题）\n'
        '- diagnosis（1句话犀利避坑诊断：常规拍法易踩的俗套与真正破局点）\n'
        '- style_anchor（1句话全片统一画幅、光影、材质、节奏与禁忌项，开头写明 9:16 或 16:9）\n'
        '- slots（固定 3 项数组，必须从「反差物证 / 跨界类型片 / 微距感官 / 逆向视角 / 情绪共鸣切片 / 极简视觉隐喻」里选 3 种截然不同的切口，避免与已有方向重复）：'
        '每项含 archetype（切口类型，4-6字）与 angle_seed（1句话明确该路独有的反常规核心抓手，确保3路绝不雷同）。'
        + (' Write all values in concise commercial English.' if lang == 'en' else ' 全部使用简体中文。')
    )
    ctx = {'项目原始需求': brief or '(基于附图与父方向继续延展)', '画幅策略': _aspect_instruction(req_aspect)}
    if style:
        ctx['已有视觉基调'] = style
    if parent:
        ctx['正在延展的父方向'] = {k: str(parent.get(k) or '')[:300] for k in ('title', 'why_unexpected', 'visual_metaphor', 'hook_line')}
    if steer:
        ctx['额外微调指令'] = steer
    if existing:
        ctx['避免重复的已有方向标题'] = existing
    parts = [*(image_parts or []), {'text': json.dumps(ctx, ensure_ascii=False)}]
    body = {
        'systemInstruction': {'parts': [{'text': sys_prompt}]},
        'contents': [{'role': 'user', 'parts': parts}],
        'generationConfig': {
            'maxOutputTokens': 1024,
            'temperature': 0.65,
            'responseMimeType': 'application/json',
            'responseSchema': {
                'type': 'OBJECT',
                'properties': {
                    'topic_title': {'type': 'STRING'},
                    'diagnosis': {'type': 'STRING'},
                    'style_anchor': {'type': 'STRING'},
                    'slots': {
                        'type': 'ARRAY',
                        'minItems': 3,
                        'maxItems': 3,
                        'items': {
                            'type': 'OBJECT',
                            'properties': {
                                'archetype': {'type': 'STRING'},
                                'angle_seed': {'type': 'STRING'},
                            },
                            'required': ['archetype', 'angle_seed'],
                        },
                    },
                },
                'required': ['topic_title', 'diagnosis', 'style_anchor', 'slots'],
            },
        },
    }
    obj, usage = _call_fast_json(keys, body, preferred_model=FAST_MODEL, thinking_level='LOW', req_timeout=10)
    if not obj or not isinstance(obj.get('slots'), list) or len(obj['slots']) < 2:
        return None, None
    slots = []
    for it in obj['slots'][:3]:
        if isinstance(it, dict) and str(it.get('angle_seed') or '').strip():
            slots.append({
                'archetype': str(it.get('archetype') or ('Angle' if lang == 'en' else '破局切口')).strip()[:20],
                'angle_seed': str(it.get('angle_seed') or '').strip()[:300],
            })
    if len(slots) < 2:
        return None, None
    out = {
        'topic_title': str(obj.get('topic_title') or brief[:16] or ('New Topic' if lang == 'en' else '新创意主题')).strip()[:60],
        'diagnosis': str(obj.get('diagnosis') or '').strip()[:500],
        'style_anchor': str(obj.get('style_anchor') or style).strip()[:1200],
        'slots': slots,
    }
    return out, usage


def fast_preview(d, keys):
    """Backward-compatible wrapper returning diagnosis/tone preview dict + usage."""
    plan, usage = fast_plan_slots(d, keys)
    if not plan:
        return None, None
    return {k: plan[k] for k in ('topic_title', 'diagnosis', 'style_anchor') if plan.get(k)}, usage


def expand_prompts(d, keys, fail):
    """Generate production-ready image_prompt & video_prompt in ~2-4s via Flash LOW."""
    direction = d.get('direction') if isinstance(d.get('direction'), dict) else {}
    title = str(direction.get('title') or '').strip()[:120]
    visual = str(direction.get('visual_metaphor') or '').strip()[:1500]
    if not title and not visual:
        fail(400, '缺少创意方向描述，无法生成提示词。')
    lang = 'en' if str(d.get('lang') or '').strip().lower().startswith('en') else 'zh'
    brief = str(d.get('brief') or '').strip()[:2000]
    style = str(d.get('style_anchor') or d.get('style') or '').strip()[:1200]
    aspect = str(d.get('aspect') or 'auto').strip().lower()
    sec = 10 if direction.get('recommended_seconds') == 10 else 15
    hook = str(direction.get('hook_line') or '').strip()[:400]

    sys_prompt = (
        '你是顶级商业广告分镜与摄影指导。基于给定创意方向，补齐两条可直接交付生图/生片模型的专业提示词，输出严格 JSON 对象：\n'
        '1. image_prompt（单一静止决定性瞬间）：不写时间流水账；写清主体形态姿态、材质纹理与物理状态、前中后景构图留白、光源方向/色温/阴影、景别机位与色彩控制；无乱码文字和水印。\n'
        f'2. video_prompt（{sec}秒连续概念样片）：起幅与 image_prompt 保持同一主体、场景与光线；安排 1 个清晰稳定的物理/动作弧线，写明运镜轨迹与速度、画内真实声景与克制配乐；'
        '如有 hook_line，必须把原文用引号自然融入开场原声旁白或角色台词，注明音色与节奏，画面不加文字字幕。\n'
        + ('Write both values in vivid, concise commercial English.' if lang == 'en' else '两条提示词均使用精炼、具象的简体中文光学与镜头语言。')
    )
    ctx = {
        '项目背景': brief, '视觉基调': style, '画幅要求': aspect, '方向标题': title,
        '切口理由': str(direction.get('why_unexpected') or '').strip()[:500],
        '核心画面设想': visual, '开场旁白hook_line': hook, '目标时长秒': sec,
    }
    body = {
        'systemInstruction': {'parts': [{'text': sys_prompt}]},
        'contents': [{'role': 'user', 'parts': [{'text': json.dumps(ctx, ensure_ascii=False)}]}],
        'generationConfig': {
            'maxOutputTokens': 2048,
            'temperature': 0.55,
            'responseMimeType': 'application/json',
            'responseSchema': {
                'type': 'OBJECT',
                'properties': {'image_prompt': {'type': 'STRING'}, 'video_prompt': {'type': 'STRING'}},
                'required': ['image_prompt', 'video_prompt'],
            },
        },
    }
    obj, usage = _call_fast_json(keys, body, preferred_model=EXPAND_MODEL, thinking_level='LOW', req_timeout=12)
    if not obj:
        fail(503, '提示词补全服务暂时繁忙，请重试。')
    img_p = str(obj.get('image_prompt') or '').strip()[:3000]
    vid_p = str(obj.get('video_prompt') or '').strip()[:3000]
    if not img_p and not vid_p:
        fail(502, '提示词返回为空，请重试。')
    return {'image_prompt': img_p or visual, 'video_prompt': vid_p or visual}, usage


def _load_image_parts(d, data):
    if not data:
        return []
    out = []
    for rid in [str(x).strip()[:32] for x in (d.get('refs') or [])[:4] if str(x).strip()]:
        p = refs_mod.path(data, rid)
        if p and p.is_file():
            raw_bytes = p.read_bytes()
            if len(raw_bytes) <= 4 * 1024 * 1024:
                out.append({'inlineData': {'mimeType': imgapi.mime(p), 'data': base64.b64encode(raw_bytes).decode()}})
    return out


def _partial_single_direction(raw):
    parsed = director._close_partial_json(raw)
    if not isinstance(parsed, dict):
        return None
    obj = {}
    for k in ('tag', 'title', 'why_unexpected', 'visual_metaphor', 'hook_line'):
        v = parsed.get(k)
        if isinstance(v, str) and v.strip():
            obj[k] = v.strip()
    sec = parsed.get('recommended_seconds')
    if type(sec) is int and sec in (10, 15):
        obj['recommended_seconds'] = sec
    return obj if (obj.get('title') or obj.get('why_unexpected')) else None


def _stream_single_direction(slot_idx, slot, plan, d, keys, image_parts, key_order, on_thought, on_partial):
    """Run one focused Gemini 4 Neon HIGH call for a single breakthrough direction."""
    t0 = time.monotonic()
    first_thought_ms = None
    first_partial_ms = None
    lang = 'en' if str(d.get('lang') or '').strip().lower().startswith('en') else 'zh'
    brief = str(d.get('brief') or d.get('idea') or '').strip()[:6000]
    parent = d.get('parent_angle') if isinstance(d.get('parent_angle'), dict) else None
    steer = str(d.get('steer') or '').strip()[:1000]
    existing = [str(x).strip()[:80] for x in (d.get('existing_titles') or [])[:24] if str(x).strip()]
    other_seeds = [f"{s['archetype']}：{s['angle_seed']}" for i, s in enumerate(plan['slots']) if i != slot_idx]
    playbook = director._inspire_playbook()

    sys_prompt = (
        '你是顶级商业广告与视觉导演工作室的创意总监。现在有 3 路导演并行比稿，你只专注把分配给你的【这 1 个切口】打磨到极致惊艳、甲方一眼想拍的程度。\n'
        '如有附图，必须忠实还原产品外形、材质与配色细节，严禁胡编品牌文字或数据。\n'
        '只输出严格 JSON 对象，包含 7 个字段：\n'
        'tag（4字内切口标签）、title（18字内强钩子标题）、slug（2-3个小写英文连字符词，24字符内，如 tea-pour）、'
        'why_unexpected（1-2句犀利说明为何反常规）、visual_metaphor（最抓人的核心标志性画面设想，具体到主体/材质/光线/构图）、'
        'hook_line（12-28字开场前5秒可直接念出的口语金句/旁白）、recommended_seconds（整数 10 或 15）。'
        + (' Write all JSON text values (except slug) in concise, idiomatic commercial English.' if lang == 'en' else ' 全部使用简体中文（slug 除外）。')
        + ('\n\n' + playbook if playbook else '')
    )
    ctx = {
        '项目原始需求': brief or '(基于附图与父方向继续延展)',
        '已锁定避坑诊断': plan['diagnosis'],
        '全片视觉与声音基调': plan['style_anchor'],
        '你负责的专属切口': slot['archetype'],
        '你负责的创意抓手': slot['angle_seed'],
        '另外两路已占切口（请保持鲜明差异）': other_seeds,
    }
    if parent:
        ctx['正在延展的父方向'] = {k: str(parent.get(k) or '')[:300] for k in ('title', 'why_unexpected', 'visual_metaphor', 'hook_line')}
    if steer:
        ctx['额外微调指令'] = steer
    if existing:
        ctx['避免重复的已有方向标题'] = existing

    body = {
        'systemInstruction': {'parts': [{'text': sys_prompt}]},
        'contents': [{'role': 'user', 'parts': [*image_parts, {'text': json.dumps(ctx, ensure_ascii=False)}]}],
        'generationConfig': {
            'maxOutputTokens': 8192,
            'temperature': 0.85,
            'responseMimeType': 'application/json',
            'thinkingConfig': {'thinkingLevel': director.INSPIRE_THINKING, 'includeThoughts': True},
            'responseSchema': {
                'type': 'OBJECT',
                'properties': {
                    'tag': {'type': 'STRING'}, 'title': {'type': 'STRING'}, 'slug': {'type': 'STRING'},
                    'why_unexpected': {'type': 'STRING'}, 'visual_metaphor': {'type': 'STRING'},
                    'hook_line': {'type': 'STRING'}, 'recommended_seconds': {'type': 'INTEGER'},
                },
                'required': ['tag', 'title', 'slug', 'why_unexpected', 'visual_metaphor', 'hook_line', 'recommended_seconds'],
            },
        },
    }

    last_snap = None
    last_emit = 0.0

    def _on_thought(chunk=''):
        nonlocal first_thought_ms
        if chunk and first_thought_ms is None:
            first_thought_ms = int((time.monotonic() - t0) * 1000)
        if chunk:
            on_thought(slot_idx, slot['archetype'], chunk)

    def _on_raw(cur_raw):
        nonlocal last_snap, last_emit, first_partial_ms
        now_m = time.monotonic()
        if last_snap is not None and now_m - last_emit < 0.14:
            return
        snap = _partial_single_direction(cur_raw)
        if snap and snap != last_snap:
            if first_partial_ms is None:
                first_partial_ms = int((time.monotonic() - t0) * 1000)
            last_snap = snap
            last_emit = now_m
            on_partial(slot_idx, snap, False)

    payload = json.dumps(body).encode()
    raw = ''
    usage_rec = None

    # 1. Try Gemini API multi-key pool first (distinct starting key per parallel slot).
    for label, gkey in key_order:
        url = f'{imgapi.GEMINI_BASE}/models/{director.INSPIRE_MODEL}:streamGenerateContent?alt=sse'
        req = urllib.request.Request(url, data=payload, headers={'Content-Type': 'application/json', 'x-goog-api-key': gkey})
        meta = {}
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                raw = director._stream_sse(r, _on_raw, _on_thought, usage_out=meta)
            usage_rec = ('gemini', director.INSPIRE_MODEL, label, meta)
            break
        except urllib.error.HTTPError as e:
            if e.code in (401, 403, 429, 500, 502, 503, 504):
                imgapi.cool_gemini_key(label, 300 if e.code in (401, 403) else (60 if e.code == 429 else 20))
                continue
            break
        except (director.StreamTransientError, TimeoutError, urllib.error.URLError):
            imgapi.cool_gemini_key(label, 20)
            continue

    # 2. Fallback to Vertex Neon / Flash HIGH if all 4 Gemini API keys failed.
    if not raw:
        key_path = Path(keys) / 'vertex-api-key' if keys else None
        proj = director._resolve_project(keys)
        if key_path and key_path.is_file() and proj and proj != director.DEFAULT_PROJECT:
            for fb_model in (director.INSPIRE_MODEL, FAST_MODEL):
                if director._vertex_cooled(fb_model):
                    continue
                try:
                    raw = director._call_vertex_model(proj, key_path, fb_model, body, _on_raw, _on_thought, with_thinking=True, thinking_level=director.INSPIRE_THINKING, stream_timeout=45)
                    u_pop = director.pop_usage() or {}
                    usage_rec = ('vertex', u_pop.get('model') or fb_model, 'vertex', None, u_pop)
                    break
                except Exception:
                    director._cool_vertex(fb_model, 120)
                    continue

    if not raw:
        return None, None
    obj = json.loads(raw)
    title = str(obj.get('title') or '').strip()[:80]
    vis = str(obj.get('visual_metaphor') or '').strip()[:1500]
    if not title or not vis:
        return None, None
    sec = obj.get('recommended_seconds')
    item = {
        'tag': str(obj.get('tag') or slot['archetype']).strip()[:20],
        'title': title,
        'slug': media.sanitize_slug(str(obj.get('slug') or '')),
        'why_unexpected': str(obj.get('why_unexpected') or '').strip()[:600],
        'visual_metaphor': vis,
        'hook_line': str(obj.get('hook_line') or '').strip()[:400],
        'recommended_seconds': sec if type(sec) is int and sec in (10, 15) else 15,
        'image_prompt': '',
        'video_prompt': '',
    }
    el_ms = max(1, int((time.monotonic() - t0) * 1000))
    tf_ms = first_thought_ms if first_thought_ms is not None else (first_partial_ms or el_ms)
    u_dict = None
    if usage_rec:
        if len(usage_rec) == 5:
            u_pop = usage_rec[4]
            u_dict = {**u_pop, 'elapsed_ms': el_ms, 'ttft_ms': tf_ms}
        else:
            prov, mod, lbl, m = usage_rec
            m = m if isinstance(m, dict) else {}
            in_tok = int(m.get('promptTokenCount') or 0)
            cached_tok = min(in_tok, max(0, int(m.get('cachedContentTokenCount') or 0)))
            out_tok = int(m.get('candidatesTokenCount') or 0) + int(m.get('thoughtsTokenCount') or 0)
            u_dict = {
                'provider': prov, 'model': mod, 'key_label': lbl,
                'input_tokens': in_tok, 'cached_input_tokens': cached_tok, 'output_tokens': out_tok,
                'elapsed_ms': el_ms, 'ttft_ms': tf_ms,
            }
    on_partial(slot_idx, {**item, '_ready': True}, True)
    return item, u_dict


def stream_inspire(handler, d, keys, data, db, fail, pack, problem_cls, log_fn, vis_log, req_ip, t_insp, cache_key=None, cache_ttl=1200):
    """Stream /api/inspire NDJSON using 3-way parallel Gemini 4 Neon HIGH when 2+ Gemini keys exist."""
    started = False
    first_thought = None
    first_partial = None
    ev_lock = threading.Lock()
    stop_fast = threading.Event()
    fast_started = False
    lang = 'en' if str(d.get('lang') or '').strip().lower().startswith('en') else 'zh'

    def event(obj):
        nonlocal started, first_thought, first_partial, fast_started
        tp = obj.get('type')
        with ev_lock:
            if tp == 'fast_preview' and stop_fast.is_set():
                return
            if tp in ('partial', 'done', 'error'):
                stop_fast.set()
            if tp == 'thought' and obj.get('delta') and first_thought is None:
                first_thought = int((time.monotonic() - t_insp) * 1000)
            elif tp == 'partial' and first_partial is None:
                first_partial = int((time.monotonic() - t_insp) * 1000)
            if not started:
                handler.send_response(200)
                handler.send_header('Content-Type', 'application/x-ndjson; charset=utf-8')
                handler.send_header('Cache-Control', 'no-store')
                handler.send_header('X-Accel-Buffering', 'no')
                handler.send_header('X-Content-Type-Options', 'nosniff')
                handler.send_header('Connection', 'close')
                handler.end_headers()
                started = True
                handler.close_connection = True
            handler.wfile.write((pack(obj) + '\n').encode())
            handler.wfile.flush()

    gkeys = imgapi.sticky_gemini_keys()
    # Multi-key pool (>=2 keys): fast 2-4s slot planning + 3-way parallel Gemini 4 Neon HIGH fan-out.
    if len(gkeys) >= 2:
        try:
            event({'type': 'status', 'stage': 'thinking', 'message': 'Analyzing brief and locking 3 breakthrough angles…' if lang == 'en' else '正在极速拆解需求并规划 3 路破局切口…'})
            image_parts = _load_image_parts(d, data)
            plan, plan_u = fast_plan_slots(d, keys, image_parts=image_parts)
            plan_cost = 0.0
            if plan_u:
                try:
                    with db() as c:
                        plan_cost = usage_ledger.record(c, action='inspire_fast', visitor=vis_log, client_ip=req_ip, ttft_ms=plan_u.get('elapsed_ms', 0), **plan_u)
                except Exception:
                    pass
            if plan and len(plan['slots']) >= 2:
                event({'type': 'fast_preview', 'data': {'topic_title': plan['topic_title'], 'diagnosis': plan['diagnosis'], 'style_anchor': plan['style_anchor']}})
                slot_n = len(plan['slots'])
                event({'type': 'status', 'stage': 'thinking', 'message': f'Locked {slot_n} distinct angles — 3 directors reasoning in parallel…' if lang == 'en' else f'已锁定 {slot_n} 路破局切口，{slot_n} 路导演并行深度推演中…'})

                state_lock = threading.Lock()
                active_thinker = [None]
                thought_headed = set()
                slot_partials = [None] * slot_n
                done_flags = [False] * slot_n
                arrival_order = []

                def on_worker_thought(idx, arch, chunk):
                    with state_lock:
                        if done_flags[idx]:
                            return
                        if active_thinker[0] is None:
                            active_thinker[0] = idx
                        if active_thinker[0] != idx:
                            return
                        prefix = ''
                        if idx not in thought_headed:
                            thought_headed.add(idx)
                            prefix = ('' if len(thought_headed) == 1 else '\n\n') + (f'[Track {idx + 1} · {arch}]\n' if lang == 'en' else f'【切口 {idx + 1} · {arch}】\n')
                    event({'type': 'thought', 'delta': prefix + chunk})

                def on_worker_partial(idx, snap, is_done):
                    with state_lock:
                        if idx not in arrival_order:
                            arrival_order.append(idx)
                        slot_partials[idx] = snap
                        if is_done:
                            done_flags[idx] = True
                            if active_thinker[0] == idx:
                                active_thinker[0] = None
                        dirs_now = [slot_partials[i] for i in arrival_order if slot_partials[i]]
                        done_cnt = sum(1 for x in done_flags if x)
                    event({'type': 'partial', 'data': {
                        'topic_title': plan['topic_title'],
                        'diagnosis': plan['diagnosis'],
                        'style_anchor': plan['style_anchor'],
                        'directions': dirs_now,
                    }})
                    if is_done and done_cnt < slot_n:
                        event({'type': 'status', 'stage': 'streaming', 'message': f'{done_cnt}/{slot_n} angles ready, finishing remaining tracks…' if lang == 'en' else f'已完成 {done_cnt}/{slot_n} 个破局方向，其余并行收尾中…'})

                # Assign a distinct primary key to each parallel worker; put spare key(s) next.
                n_keys = len(gkeys)
                spare = gkeys[slot_n:] if n_keys > slot_n else []
                def keys_for(i):
                    first = [gkeys[i % n_keys]]
                    rest = [gkeys[j] for j in range(n_keys) if j != (i % n_keys) and gkeys[j] not in spare]
                    return first + spare + rest

                final_map = {}
                total_cost = plan_cost
                with ThreadPoolExecutor(max_workers=slot_n) as pool:
                    futs = {
                        pool.submit(_stream_single_direction, i, plan['slots'][i], plan, d, keys, image_parts, keys_for(i), on_worker_thought, on_worker_partial): i
                        for i in range(slot_n)
                    }
                    for fut in as_completed(futs):
                        idx = futs[fut]
                        try:
                            item, u_dict = fut.result()
                            if item:
                                final_map[idx] = item
                            if u_dict:
                                with db() as c:
                                    total_cost += usage_ledger.record(c, action='inspire', visitor=vis_log, client_ip=req_ip, **u_dict)
                        except Exception:
                            with state_lock:
                                done_flags[idx] = True
                                if active_thinker[0] == idx:
                                    active_thinker[0] = None

                ordered_dirs = [final_map[i] for i in arrival_order if i in final_map]
                for i in range(slot_n):
                    if i in final_map and i not in arrival_order:
                        ordered_dirs.append(final_map[i])
                if len(ordered_dirs) >= 2:
                    result = {
                        'topic_title': plan['topic_title'],
                        'diagnosis': plan['diagnosis'],
                        'style_anchor': plan['style_anchor'],
                        'directions': ordered_dirs,
                    }
                    el_ms = int((time.monotonic() - t_insp) * 1000)
                    if cache_key:
                        try:
                            with db() as c:
                                usage_ledger.cache_put(c, cache_key, 'inspire', result, est_saved_usd=total_cost, ttl=cache_ttl)
                        except Exception:
                            pass
                    print('inspire-parallel dirs=%d fast_ms=%d ttft_ms=%d first_card_ms=%d total_ms=%d' % (
                        len(ordered_dirs), (plan_u or {}).get('elapsed_ms', 0), first_thought or 0, first_partial or el_ms, el_ms,
                    ), flush=True)
                    event({'type': 'done', 'data': result})
                    return
        except (ConnectionResetError, BrokenPipeError):
            stop_fast.set()
            return
        except Exception:
            pass

    # Fallback / single-key classic streaming path (preserves full single-key & test compatibility).
    def _run_fast():
        try:
            fp, fu = fast_preview(d, keys)
            if fu:
                with db() as c:
                    usage_ledger.record(c, action='inspire_fast', visitor=vis_log, client_ip=req_ip, ttft_ms=fu.get('elapsed_ms', 0), **fu)
            if fp and not stop_fast.is_set():
                event({'type': 'fast_preview', 'data': fp})
        except Exception:
            pass

    def classic_event(obj):
        nonlocal fast_started
        event(obj)
        if obj.get('type') == 'status' and not fast_started and not d.get('parent_angle'):
            fast_started = True
            threading.Thread(target=_run_fast, daemon=True).start()

    try:
        director.pop_usage()
        result = director.inspire(d, keys, fail, data=data, emit=classic_event)
        el_ms = int((time.monotonic() - t_insp) * 1000)
        ttft_ms = first_thought if first_thought is not None else (first_partial if first_partial is not None else el_ms)
        log_fn(result, el_ms, ttft_ms, first_partial or el_ms)
        event({'type': 'done', 'data': result})
    except (ConnectionResetError, BrokenPipeError):
        stop_fast.set()
    except Exception as e:
        stop_fast.set()
        if not started:
            raise
        event({'type': 'error', 'error': str(e) if isinstance(e, problem_cls) else '创意发散中断，请重试。'})
