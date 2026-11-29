"""Ultra-fast zero-blocking 4-way Gemini 4 Neon race (first-3-win, 1 key/branch), 2-way hedged Flash preview, and pipelined prompt expansion."""
import base64
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
import hashlib
import json
import os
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
TARGET_WINNERS = 3
SINGLE_THINKING = os.environ.get('H3_INSPIRE_SINGLE_THINKING', 'MEDIUM').strip().upper() or 'MEDIUM'

_rr_lock = threading.Lock()
_rr_seq = 0

_inflight_lock = threading.Lock()
_inflight_prompts = {}  # key -> (created_monotonic, Future)

_ROOT_ARCHETYPES = (
    ('反差物证', 'Contrast Proof', '用极端物理对比、实测仪器或反常识日常器物把产品价值实体化（0-3s立物证→3-10s揭因果→10-15s留白）'),
    ('微距感官', 'Macro ASMR', '微距光学、材质/流体/热力学形变一气呵成，高保真 Foley 拟音为主角'),
    ('跨界类型片', 'Genre Twist', '借谍战/侦探/科幻/自然纪录片外壳拍日常品，高潮处反转治愈或反差'),
    ('逆向视角', 'Inverse POV', '机位交给产品、宠物或容器内部反观人类日常'),
    ('情绪共鸣切片', 'Emotional Slice', '抓特定时刻说不出口但秒懂的疲惫或松弛痛点，克制底噪配单乐器尾奏'),
    ('极简视觉隐喻', 'Visual Metaphor', '强几何构图、色彩碰撞或轻超现实视觉装置，截屏即海报'),
)

_BRANCH_ARCHETYPES = (
    ('反差物证升级', 'Proof Escalation', '保留父方向核心洞察，改用更极端直观的物理实测或日常反差器物落地'),
    ('微距材质放大', 'Macro Texture', '保留父方向洞察，镜头贴近 30cm 内放大材质形变、流体细节与高保真拟音'),
    ('类型片外壳重构', 'Genre Reframe', '保留父方向洞察，套用谍战/悬疑/科幻/自然纪录片视听语法制造戏剧反差'),
    ('逆向机位视角', 'Inverse Camera', '保留父方向洞察，把机位切换到产品本体、容器内部或旁观物件视角重讲'),
    ('情绪张力加压', 'Tension Slice', '保留父方向洞察，聚焦使用前最扎心的 3 秒痛点再一秒切入解压瞬间'),
    ('极简海报隐喻', 'Iconic Metaphor', '保留父方向洞察，抽离杂景浓缩成一帧截屏即海报的高记忆度几何/装置隐喻'),
)


def _next_rot(n):
    global _rr_seq
    if n <= 1:
        return 0
    with _rr_lock:
        off = _rr_seq % n
        _rr_seq += 1
    return off


def _close_responses_async(resps):
    if not resps:
        return
    def _do():
        for r in resps:
            try:
                r.close()
            except Exception:
                pass
    threading.Thread(target=_do, daemon=True).start()


def _call_fast_json(keys, body, preferred_model=FAST_MODEL, thinking_level='LOW', req_timeout=12, hedge=False):
    """Run a quick non-streaming JSON call; prefers multi-key Gemini API pool with optional 2-way key hedging."""
    t0 = time.monotonic()
    gkeys = imgapi.sticky_gemini_keys()
    key_path = Path(keys) / 'vertex-api-key' if keys else None
    proj = director._resolve_project(keys)
    has_vertex = bool(key_path and key_path.is_file() and proj and proj != director.DEFAULT_PROJECT)

    # Rotate across multi-key pool so concurrent fast/expand requests spread load cleanly.
    if len(gkeys) >= 2:
        off = _next_rot(len(gkeys))
        gkeys = gkeys[off:] + gkeys[:off]

    attempts = []
    if len(gkeys) >= 2:
        for label, gkey in gkeys:
            attempts.append(('gemini', preferred_model, label, gkey))
        if has_vertex and not director._vertex_cooled(preferred_model):
            attempts.append(('vertex', preferred_model, 'vertex', None))
    else:
        if has_vertex and not director._vertex_cooled(preferred_model):
            attempts.append(('vertex', preferred_model, 'vertex', None))
        for label, gkey in gkeys:
            attempts.append(('gemini', preferred_model, label, gkey))
    if preferred_model != FAST_MODEL:
        for label, gkey in gkeys[:2]:
            attempts.append(('gemini', FAST_MODEL, label, gkey))
        if has_vertex and not director._vertex_cooled(FAST_MODEL):
            attempts.append(('vertex', FAST_MODEL, 'vertex', None))

    gcfg = {k: v for k, v in (body.get('generationConfig') or {}).items() if k != 'thinkingConfig'}
    if thinking_level:
        gcfg['thinkingConfig'] = {'thinkingLevel': thinking_level}
    payload = json.dumps({**body, 'generationConfig': gcfg}).encode()

    def _run_attempt(att, cancel_ev=None, resps_out=None, resp_lock=None):
        prov, model_name, label, gkey = att
        if cancel_ev is not None and cancel_ev.is_set():
            return None, None
        try:
            if prov == 'vertex':
                url = f'https://aiplatform.googleapis.com/v1/projects/{proj}/locations/global/publishers/google/models/{model_name}:generateContent'
                hdr = {'Content-Type': 'application/json', 'X-goog-api-key': key_path.read_text().strip()}
            else:
                url = f'{imgapi.GEMINI_BASE}/models/{model_name}:generateContent'
                hdr = {'Content-Type': 'application/json', 'x-goog-api-key': gkey}
            req = urllib.request.Request(url, data=payload, headers=hdr)
            with urllib.request.urlopen(req, timeout=req_timeout) as r:
                if resps_out is not None and resp_lock is not None:
                    with resp_lock:
                        if cancel_ev is not None and cancel_ev.is_set():
                            return None, None
                        resps_out.append(r)
                ev = json.load(r)
            if cancel_ev is not None and cancel_ev.is_set():
                return None, None
            raw, _ = director._inspect_event(ev)
            obj = json.loads(raw)
            if not isinstance(obj, dict):
                return None, None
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
            if cancel_ev is not None and cancel_ev.is_set():
                return None, None
            if prov == 'vertex' and e.code in (429, 500, 502, 503, 504):
                director._cool_vertex(model_name, 120 if e.code == 429 else 30)
            elif prov == 'gemini' and e.code in (401, 403, 429, 500, 502, 503, 504):
                imgapi.cool_gemini_key(label, 300 if e.code in (401, 403) else (60 if e.code == 429 else 20))
            return None, None
        except (TimeoutError, urllib.error.URLError):
            if cancel_ev is not None and cancel_ev.is_set():
                return None, None
            if prov == 'vertex':
                director._cool_vertex(model_name, 120)
            else:
                imgapi.cool_gemini_key(label, 20)
            return None, None
        except Exception:
            return None, None

    start_idx = 0
    if hedge and len(attempts) >= 2 and attempts[0][0] == 'gemini' and attempts[1][0] == 'gemini':
        cancel_ev = threading.Event()
        resp_lock = threading.Lock()
        open_resps = []
        pool = ThreadPoolExecutor(max_workers=2)
        try:
            futs = [pool.submit(_run_attempt, attempts[i], cancel_ev, open_resps, resp_lock) for i in range(2)]
            for fut in as_completed(futs):
                obj, usage = fut.result()
                if obj is not None:
                    cancel_ev.set()
                    with resp_lock:
                        to_close = list(open_resps)
                    _close_responses_async(to_close)
                    return obj, usage
        finally:
            cancel_ev.set()
            pool.shutdown(wait=False)
        start_idx = 2

    for att in attempts[start_idx:]:
        obj, usage = _run_attempt(att)
        if obj is not None:
            return obj, usage
    return None, None


def _aspect_instruction(req_aspect):
    if req_aspect == 'portrait':
        return '用户锁定竖屏（9:16 视频 / 3:4 概念图）：style_anchor 开头明确写明 9:16 竖屏。'
    if req_aspect == 'landscape':
        return '用户锁定横屏（16:9 视频 / 4:3 概念图）：style_anchor 开头明确写明 16:9 横屏。'
    if req_aspect == 'square':
        return '用户锁定 1:1 方幅构图：style_anchor 开头明确写明 1:1 方幅。'
    return '未强制画幅，按产品与投放场景自主判定（手机单品/竖剧优先 9:16 竖屏，宽银幕叙事/空间纵深选 16:9 横屏），务必在 style_anchor 开头明确写清 9:16 或 16:9。'


def fast_preview(d, keys, image_parts=None):
    """~2-3s 2-way hedged call returning topic_title, diagnosis, and style_anchor without blocking Neon."""
    brief = str(d.get('brief') or d.get('idea') or '').strip()[:3000]
    parent = d.get('parent_angle') if isinstance(d.get('parent_angle'), dict) else None
    if not brief and not parent and not image_parts:
        return None, None
    lang = 'en' if str(d.get('lang') or '').strip().lower().startswith('en') else 'zh'
    req_aspect = str(d.get('aspect') or 'auto').strip().lower()
    style = str(d.get('style') or '').strip()[:1200]
    steer = str(d.get('steer') or '').strip()[:1000]

    sys_prompt = (
        '你是商业广告创意总监。基于客户简报，极速输出严格 JSON 对象：\n'
        '- topic_title（14字以内项目短标题）\n'
        '- diagnosis（1句话犀利避坑诊断：常规拍法易踩的俗套与真正破局点）\n'
        '- style_anchor（1句话全片统一画幅、光影、材质、节奏与禁忌项，开头写明 9:16 或 16:9）'
        + ('\nWrite all values in concise commercial English.' if lang == 'en' else '\n全部使用简体中文。')
    )
    ctx = {'项目原始需求': brief or '(基于附图与父方向继续延展)', '画幅策略': _aspect_instruction(req_aspect)}
    if style: ctx['已有视觉基调'] = style
    if d.get('_bible_summary'): ctx['视觉圣经硬锁'] = str(d['_bible_summary'])[:900]
    if d.get('_lineage_text'): ctx['创意演进谱系'] = str(d['_lineage_text'])[:400]
    if parent:
        ctx['正在延展的父方向'] = {k: str(parent.get(k) or '')[:300] for k in ('title', 'why_unexpected', 'visual_metaphor', 'hook_line')}
    if steer:
        ctx['额外微调指令'] = steer
    parts = [*(image_parts or []), {'text': json.dumps(ctx, ensure_ascii=False)}]
    body = {
        'systemInstruction': {'parts': [{'text': sys_prompt}]},
        'contents': [{'role': 'user', 'parts': parts}],
        'generationConfig': {
            'maxOutputTokens': 512,
            'temperature': 0.6,
            'responseMimeType': 'application/json',
            'responseSchema': {
                'type': 'OBJECT',
                'properties': {
                    'topic_title': {'type': 'STRING'},
                    'diagnosis': {'type': 'STRING'},
                    'style_anchor': {'type': 'STRING'},
                },
                'required': ['topic_title', 'diagnosis', 'style_anchor'],
            },
        },
    }
    obj, usage = _call_fast_json(keys, body, preferred_model=FAST_MODEL, thinking_level='LOW', req_timeout=10, hedge=True)
    if not obj:
        return None, None
    out = {
        'topic_title': str(obj.get('topic_title') or brief[:16] or ('New Topic' if lang == 'en' else '新创意主题')).strip()[:60],
        'diagnosis': str(obj.get('diagnosis') or '').strip()[:500],
        'style_anchor': str(obj.get('style_anchor') or style).strip()[:1200],
    }
    return (out if (out['diagnosis'] or out['style_anchor']) else None), usage


def _prompt_key(title, visual, lang, aspect):
    raw = f'{title.strip()}|{visual.strip()[:600]}|{lang}|{aspect}'.encode('utf-8')
    return hashlib.sha256(raw).hexdigest()


def _prune_inflight(now_m):
    stale = [k for k, (ts, _) in _inflight_prompts.items() if now_m - ts > 120]
    for k in stale:
        _inflight_prompts.pop(k, None)
    if len(_inflight_prompts) > 64:
        oldest = sorted(_inflight_prompts.items(), key=lambda kv: kv[1][0])[:len(_inflight_prompts) - 48]
        for k, _ in oldest:
            _inflight_prompts.pop(k, None)


def _call_expand_prompts(direction, brief, style, lang, aspect, keys, image_parts=None):
    title = str(direction.get('title') or '').strip()[:120]
    visual = str(direction.get('visual_metaphor') or '').strip()[:1500]
    sec = 10 if direction.get('recommended_seconds') == 10 else 15
    hook = str(direction.get('hook_line') or '').strip()[:400]

    ref_lock = (
        '参考图强一致锁定：已附带用户参考图，两条提示词必须严格还原参考图中人物的真实五官、年龄段、发型、穿着配色与核心主体细节，绝不擅自换装、改龄或替换人物特征，并在 video_prompt 开头显式写明严格保持参考图中同一人物外貌与服饰高度一致。\n'
        if image_parts else ''
    )
    sys_prompt = (
        '你是顶级商业广告分镜与摄影指导。基于给定创意方向，补齐两条可直接交付生图/生片模型的专业提示词，输出严格 JSON 对象：\n'
        '1. image_prompt（单一静止决定性瞬间，120-200字）：不写时间流水账；写清主体形态姿态、材质纹理与物理状态、前中后景构图留白、光源方向/色温/阴影、景别机位与色彩控制；无乱码文字和水印。\n'
        f'2. video_prompt（{sec}秒连续概念样片，160-260字）：起幅与 image_prompt 保持同一主体、场景与光线；安排 1 个清晰稳定的物理/动作弧线，写明运镜轨迹与速度、画内真实声景与克制配乐；'
        '如有 hook_line，必须把原文用引号自然融入开场原声旁白或角色台词，注明音色与节奏，画面不加文字字幕。\n'
        + ref_lock +
        '安全合规：禁止使用易触发视频平台内容安全拦截的暴力/爆炸隐喻词（如炸弹、引爆、巴掌、袭击、武器、偷拍等）；涉及亲子或儿童时优先采用明亮客厅、公园或器物特写，避开床铺/床垫、光脚或密闭漆黑容器描写。\n'
        + ('Write both values in vivid, concise commercial English.' if lang == 'en' else '两条提示词均使用精炼、具象的简体中文光学与镜头语言。')
    )
    ctx = {
        '项目背景': brief[:1500], '视觉基调': style[:800], '画幅要求': aspect, '方向标题': title,
        '切口理由': str(direction.get('why_unexpected') or '').strip()[:400],
        '核心画面设想': visual, '开场旁白hook_line': hook, '目标时长秒': sec,
    }
    body = {
        'systemInstruction': {'parts': [{'text': sys_prompt}]},
        'contents': [{'role': 'user', 'parts': [*(image_parts or []), {'text': json.dumps(ctx, ensure_ascii=False)}]}],
        'generationConfig': {
            'maxOutputTokens': 1536,
            'temperature': 0.55,
            'responseMimeType': 'application/json',
            'responseSchema': {
                'type': 'OBJECT',
                'properties': {'image_prompt': {'type': 'STRING'}, 'video_prompt': {'type': 'STRING'}},
                'required': ['image_prompt', 'video_prompt'],
            },
        },
    }
    obj, usage = _call_fast_json(keys, body, preferred_model=EXPAND_MODEL, thinking_level='LOW', req_timeout=9, hedge=True)
    if not obj:
        return None, None
    img_p = str(obj.get('image_prompt') or '').strip()[:3000]
    vid_p = str(obj.get('video_prompt') or '').strip()[:3000]
    if not img_p and not vid_p:
        return None, None
    return {'image_prompt': img_p or visual, 'video_prompt': vid_p or visual}, usage


def _prefetch_card_prompts(item, brief, style, lang, aspect, keys, db, vis_log, req_ip, image_parts=None):
    """Immediately expand prompts in background when a card finishes; deduped with /api/inspire/prompts."""
    pkey = _prompt_key(item.get('title') or '', item.get('visual_metaphor') or '', lang, aspect)
    fut = Future()
    now_m = time.monotonic()
    with _inflight_lock:
        _prune_inflight(now_m)
        existing = _inflight_prompts.get(pkey)
        if existing and now_m - existing[0] < 90:
            return existing[1]
        _inflight_prompts[pkey] = (now_m, fut)

    def _run():
        try:
            out, usage = _call_expand_prompts(item, brief, style, lang, aspect, keys, image_parts=image_parts)
            if usage and db is not None:
                try:
                    with db() as c:
                        usage_ledger.record(c, action='inspire_prompts', visitor=vis_log, client_ip=req_ip, **usage)
                except Exception:
                    pass
            fut.set_result(out)
        except Exception:
            if not fut.done():
                fut.set_result(None)

    threading.Thread(target=_run, daemon=True).start()
    return fut


def expand_prompts(d, keys, fail, data=None):
    """Return production-ready image_prompt & video_prompt, joining any server-side prefetched future first."""
    direction = d.get('direction') if isinstance(d.get('direction'), dict) else {}
    title = str(direction.get('title') or '').strip()[:120]
    visual = str(direction.get('visual_metaphor') or '').strip()[:1500]
    if not title and not visual:
        fail(400, '缺少创意方向描述，无法生成提示词。')
    lang = 'en' if str(d.get('lang') or '').strip().lower().startswith('en') else 'zh'
    brief = str(d.get('brief') or '').strip()[:2000]
    style = str(d.get('style_anchor') or d.get('style') or '').strip()[:1200]
    aspect = str(d.get('aspect') or 'auto').strip().lower()

    pkey = _prompt_key(title, visual, lang, aspect)
    with _inflight_lock:
        entry = _inflight_prompts.get(pkey)
    if entry and (time.monotonic() - entry[0]) < 120:
        try:
            prefetched = entry[1].result(timeout=14)
            if isinstance(prefetched, dict) and (prefetched.get('image_prompt') or prefetched.get('video_prompt')):
                return prefetched, None  # Usage already recorded once by prefetch thread.
        except Exception:
            pass

    image_parts = _load_image_parts(d, data)
    out, usage = _call_expand_prompts(direction, brief, style, lang, aspect, keys, image_parts=image_parts)
    if not out:
        fail(503, '提示词补全服务暂时繁忙，请重试。')
    return out, usage


def safe_rewrite(d, keys, fail):
    """Reflect on why a prompt triggered content safety (including prior failed attempts) and rewrite it cleanly."""
    kind = 'image' if str(d.get('kind') or '').strip().lower() == 'image' else 'video'
    prompt = str(d.get('prompt') or '').strip()[:3000]
    hook = str(d.get('hook_line') or '').strip()[:400]
    title = str(d.get('title') or '').strip()[:120]
    reason = str(d.get('reason') or '').strip()[:300]
    if not prompt and not title:
        fail(400, '缺少待改写的画面描述。')
    lang = 'en' if str(d.get('lang') or '').strip().lower().startswith('en') else 'zh'
    sec = 10 if d.get('recommended_seconds') == 10 else 15
    block_kind = 'prompt' if str(d.get('block_kind') or '').strip().lower() == 'prompt' else ('output' if str(d.get('block_kind') or '').strip().lower() == 'output' else '')
    has_frame, has_refs = bool(d.get('has_frame')), bool(d.get('has_refs'))
    raw_prev = d.get('previous_attempts') if isinstance(d.get('previous_attempts'), list) else []
    prev = [{'prompt': str(x.get('prompt') or '')[:450], 'reason': str(x.get('reason') or '')[:160], 'diagnosis': str(x.get('diagnosis') or '')[:120]} for x in raw_prev[-4:] if isinstance(x, dict)]
    attempt = max(1, min(6, int(d.get('attempt') or (len(prev) + 1))))
    sys_prompt = (
        '你是商业广告合规制片与分镜导演。请先深度「反思」原提示词为何触发内容安全拦截，再输出必然改写后的 100% 合规镜头方案，严禁照抄原句或重复历史已失败措辞，输出严格 JSON 对象：\n'
        '1. diagnosis（14-38字反思结论）：精准点出本次触发风控的具体词句、意象或画面风险（如敏感隐喻词、幼童/未成年人+床铺光脚近景、密闭容器、暴力/医疗暗示，或所附首帧/参考图本身触碰画面审核）；若历史尝试已失败，必须反思上次为何仍被拦截并升级规避策略。\n'
        '2. prompt（140-240字全新合规镜头描述）：保留核心情绪洞察，彻底换掉所有风险词与敏感场景；若涉及儿童或已连续触发画面风控（attempt>=2），必须升级为明亮日光客厅/餐桌/户外，改以象征器物、成年人手部互动或远景温馨家庭剪影表达，严禁床铺/床垫、光脚、衣着单薄或幼童脸部特写。\n'
        '3. hook_line（12-26字温和口语开场旁白，去掉任何敏感词；原无旁白返回空串）。\n'
        '4. summary（18字内改动摘要，说明删改了什么、换成了什么）。\n'
        '5. drop_media（布尔值）：仅当附带了首帧/参考图且判定画面风控可能来自原图本身（如输出侧拦截涉及幼童/床铺，或第2次及以上输出拦截）时为 true；若仅为纯文本词表拦截（block_kind=prompt）须为 false 以保留人物一致性。\n'
        + (f'Target: {sec}s {kind}. Write diagnosis/prompt/hook_line/summary in concise English.' if lang == 'en' else f'目标：{sec}秒{("概念图" if kind == "image" else "概念样片")}，全部使用简体中文。')
    )
    ctx = {'重试轮次': attempt, '拦截阶段': block_kind or 'unknown', '附带首帧图': has_frame, '附带参考图': has_refs, '标题': title, '原提示词': prompt, '原旁白': hook, '平台拦截原因': reason or '内容安全策略拦截', **({'历史已失败尝试（严禁重复）': prev} if prev else {})}
    body = {
        'systemInstruction': {'parts': [{'text': sys_prompt}]},
        'contents': [{'role': 'user', 'parts': [{'text': json.dumps(ctx, ensure_ascii=False)}]}],
        'generationConfig': {
            'maxOutputTokens': 1024,
            'temperature': 0.55 if attempt > 1 else 0.45,
            'responseMimeType': 'application/json',
            'responseSchema': {
                'type': 'OBJECT',
                'properties': {'diagnosis': {'type': 'STRING'}, 'prompt': {'type': 'STRING'}, 'hook_line': {'type': 'STRING'}, 'summary': {'type': 'STRING'}, 'drop_media': {'type': 'BOOLEAN'}},
                'required': ['diagnosis', 'prompt', 'hook_line', 'summary', 'drop_media'],
            },
        },
    }
    obj, usage = _call_fast_json(keys, body, preferred_model=EXPAND_MODEL, thinking_level='LOW', req_timeout=12, hedge=True)
    if not obj or not str(obj.get('prompt') or '').strip():
        fail(503, '安全改写服务暂时繁忙，请稍后重试。')
    return {
        'diagnosis': str(obj.get('diagnosis') or '').strip()[:160],
        'prompt': str(obj.get('prompt') or '').strip()[:3000],
        'hook_line': str(obj.get('hook_line') or '').strip()[:400],
        'summary': str(obj.get('summary') or '').strip()[:120],
        'drop_media': bool(obj.get('drop_media')) and (has_frame or has_refs),
    }, usage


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


def _stream_single_direction(slot_idx, arch_zh, arch_en, arch_desc, d, keys, image_parts, key_order, cancel_ev, register_resp, on_thought, on_partial):
    """Run one focused Gemini 4 Neon HIGH call with lean high-signal instructions and instant cancellation support."""
    t0 = time.monotonic()
    first_thought_ms = None
    first_partial_ms = None
    lang = 'en' if str(d.get('lang') or '').strip().lower().startswith('en') else 'zh'
    arch_label = arch_en if lang == 'en' else arch_zh
    brief = str(d.get('brief') or d.get('idea') or '').strip()[:6000]
    req_aspect = str(d.get('aspect') or 'auto').strip().lower()
    style = str(d.get('style') or '').strip()[:1200]
    parent = d.get('parent_angle') if isinstance(d.get('parent_angle'), dict) else None
    steer = str(d.get('steer') or '').strip()[:1000]
    existing = [str(x).strip()[:80] for x in (d.get('existing_titles') or [])[:24] if str(x).strip()]

    sys_prompt = (
        '你是顶级商业广告与视觉导演工作室的创意总监。只专注把分配给你的【这 1 个破局切口】打磨到甲方一眼想拍的极致水准。\n'
        '推演时直击核心反差与标志性画面，一击即中、避免冗长发散；严禁陈词滥调（禁泛泛夜景特写/模板化慢镜微笑/空洞口号/AI塑料词）；'
        '10-15秒内钉死「1 核心主体 + 1 视觉奇观/转折 + 1 完整物理动作弧线」；首帧即奇观，有附图须忠实还原产品外形、材质与配色，绝不虚构品牌文字；'
        '严禁使用易触发视频安全审核的隐喻词（如炸弹、引爆、巴掌、武器、偷拍等），涉及亲子/儿童时采用明亮日常客厅/户外或器物聚焦，避免床铺/床垫、光脚或密闭漆黑空间。\n'
        '只输出严格 JSON 对象（7字段）：\n'
        'tag（4字内切口标签）、title（18字内强钩子标题）、slug（2-3个小写英文连字符词，24字符内，如 tea-pour）、'
        'why_unexpected（1-2句犀利反常规理由）、visual_metaphor（最抓人的标志性画面，具象到主体/材质/光线/构图与动作）、'
        'hook_line（12-28字开场前5秒自然口语金句/旁白）、recommended_seconds（整数 10 或 15）。'
        + ('\nWrite all JSON text values (except slug) in concise, idiomatic commercial English.' if lang == 'en' else '\n全部使用简体中文（slug 除外）。')
    )
    ctx = {
        '项目原始需求': brief or '(基于附图与父方向继续延展)',
        '画幅要求': _aspect_instruction(req_aspect),
        '你的专属破局切口': f'{arch_zh}：{arch_desc}',
    }
    if style: ctx['已有视觉基调'] = style
    if d.get('_bible_summary'): ctx['视觉圣经硬锁'] = str(d['_bible_summary'])[:900]
    if d.get('_lineage_text'): ctx['创意演进谱系'] = str(d['_lineage_text'])[:400]
    if parent:
        ctx['正在延展的父方向（严禁复读原标题，按你的专属切口深挖新维度）'] = {
            k: str(parent.get(k) or '')[:300] for k in ('title', 'why_unexpected', 'visual_metaphor', 'hook_line')
        }
    if steer:
        ctx['额外微调指令（务必严格服从）'] = steer
    if existing:
        ctx['避免重复的已有方向标题'] = existing

    ctx_json = json.dumps(ctx, ensure_ascii=False)
    est_in_tok = max(1, (len(sys_prompt) + len(ctx_json)) // 2 + len(image_parts) * 258)
    body = {
        'systemInstruction': {'parts': [{'text': sys_prompt}]},
        'contents': [{'role': 'user', 'parts': [*image_parts, {'text': ctx_json}]}],
        'generationConfig': {
            'maxOutputTokens': 8192,
            'temperature': 0.85,
            'responseMimeType': 'application/json',
            'thinkingConfig': {'thinkingLevel': SINGLE_THINKING, 'includeThoughts': True},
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
        if cancel_ev.is_set():
            return
        if chunk and first_thought_ms is None:
            first_thought_ms = int((time.monotonic() - t0) * 1000)
        if chunk:
            on_thought(slot_idx, arch_label, chunk)

    def _on_raw(cur_raw):
        nonlocal last_snap, last_emit, first_partial_ms
        if cancel_ev.is_set():
            return
        now_m = time.monotonic()
        if last_snap is not None and now_m - last_emit < 0.14:
            return
        snap = _partial_single_direction(cur_raw)
        if snap and snap != last_snap:
            if first_partial_ms is None:
                first_partial_ms = int((time.monotonic() - t0) * 1000)
            last_snap = snap
            last_emit = now_m
            on_partial(slot_idx, snap, False, None)

    payload = json.dumps(body).encode()
    raw = ''
    usage_rec = None
    sent_label = None
    last_meta = {}

    def _make_usage(lbl, m, fallback_in=False):
        m = m if isinstance(m, dict) else {}
        in_tok = int(m.get('promptTokenCount') or 0) or (est_in_tok if fallback_in else 0)
        cached_tok = min(in_tok, max(0, int(m.get('cachedContentTokenCount') or 0)))
        out_tok = int(m.get('candidatesTokenCount') or 0) + int(m.get('thoughtsTokenCount') or 0)
        el_ms = max(1, int((time.monotonic() - t0) * 1000))
        tf_ms = first_thought_ms if first_thought_ms is not None else (first_partial_ms or (0 if fallback_in else el_ms))
        return {
            'provider': 'gemini', 'model': director.INSPIRE_MODEL, 'key_label': lbl,
            'input_tokens': in_tok, 'cached_input_tokens': cached_tok, 'output_tokens': out_tok,
            'elapsed_ms': el_ms, 'ttft_ms': tf_ms,
        }

    for label, gkey in key_order:
        if cancel_ev.is_set():
            return None, None
        url = f'{imgapi.GEMINI_BASE}/models/{director.INSPIRE_MODEL}:streamGenerateContent?alt=sse'
        req = urllib.request.Request(url, data=payload, headers={'Content-Type': 'application/json', 'x-goog-api-key': gkey})
        meta = {}
        sent_label = label
        last_meta = meta
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                if not register_resp(r):
                    return None, _make_usage(label, meta, fallback_in=True)
                raw = director._stream_sse(r, _on_raw, _on_thought, usage_out=meta, cancel_ev=cancel_ev)
            if cancel_ev.is_set():
                return None, _make_usage(label, meta, fallback_in=True)
            usage_rec = ('gemini', director.INSPIRE_MODEL, label, meta)
            break
        except urllib.error.HTTPError as e:
            if cancel_ev.is_set():
                return None, _make_usage(label, meta, fallback_in=True)
            sent_label = None
            if e.code in (401, 403, 429, 500, 502, 503, 504):
                imgapi.cool_gemini_key(label, 300 if e.code in (401, 403) else (60 if e.code == 429 else 20))
                continue
            break
        except (director.StreamTransientError, TimeoutError, urllib.error.URLError, OSError, ValueError):
            if cancel_ev.is_set():
                return None, _make_usage(label, meta, fallback_in=True)
            sent_label = None
            imgapi.cool_gemini_key(label, 20)
            continue
        except Exception:
            if cancel_ev.is_set():
                return None, _make_usage(label, meta, fallback_in=True)
            sent_label = None
            continue

    if not raw or cancel_ev.is_set():
        return (None, _make_usage(sent_label, last_meta, fallback_in=True)) if (cancel_ev.is_set() and sent_label) else (None, None)
    try:
        obj = json.loads(raw)
    except ValueError:
        return None, None
    title = str(obj.get('title') or '').strip()[:80]
    vis = str(obj.get('visual_metaphor') or '').strip()[:1500]
    if not title or not vis:
        return None, None
    sec = obj.get('recommended_seconds')
    item = {
        'tag': str(obj.get('tag') or arch_label).strip()[:20],
        'title': title,
        'slug': media.sanitize_slug(str(obj.get('slug') or '')),
        'why_unexpected': str(obj.get('why_unexpected') or '').strip()[:600],
        'visual_metaphor': vis,
        'hook_line': str(obj.get('hook_line') or '').strip()[:400],
        'recommended_seconds': sec if type(sec) is int and sec in (10, 15) else 15,
        'image_prompt': '',
        'video_prompt': '',
    }
    u_dict = _make_usage(usage_rec[2], usage_rec[3]) if usage_rec else None
    accepted = on_partial(slot_idx, item, True, u_dict)
    return (item, None) if accepted else (None, u_dict)


def stream_inspire(handler, d, keys, data, db, fail, pack, problem_cls, log_fn, vis_log, req_ip, t_insp, cache_key=None, cache_ttl=1200):
    """Stream /api/inspire NDJSON via zero-blocking 6-way Gemini 4 Neon HIGH race (first-3-win) + pipelined prompts."""
    started = False
    first_thought = None
    first_partial = None
    ev_lock = threading.Lock()
    stop_fast = threading.Event()
    fast_started = False
    lang = 'en' if str(d.get('lang') or '').strip().lower().startswith('en') else 'zh'
    brief = str(d.get('brief') or d.get('idea') or '').strip()[:6000]
    req_aspect = str(d.get('aspect') or 'auto').strip().lower()
    req_style = str(d.get('style') or '').strip()[:1200]

    def event(obj):
        nonlocal started, first_thought, first_partial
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
    # Multi-key pool (>=2 keys): fire fast_preview + 6-way Gemini 4 Neon HIGH race simultaneously at t=0, first 3 win.
    if len(gkeys) >= 2:
        try:
            n_keys = len(gkeys)
            default_race = min(4, max(TARGET_WINNERS, n_keys))
            try:
                env_race = int(os.environ.get('H3_INSPIRE_RACE') or default_race)
            except ValueError:
                env_race = default_race
            race_n = max(TARGET_WINNERS, min(len(_ROOT_ARCHETYPES), env_race))
            import storyboard as _sb
            lens_arch = _sb.lens_archetypes(d.get('branch_lens')) if isinstance(d.get('parent_angle'), dict) else None
            archetypes = list(lens_arch or (_BRANCH_ARCHETYPES if isinstance(d.get('parent_angle'), dict) else _ROOT_ARCHETYPES))
            rot = _next_rot(len(archetypes))
            archetypes = (archetypes[rot:] + archetypes[:rot])[:race_n]

            event({
                'type': 'status',
                'stage': 'thinking',
                'message': (
                    f'Racing {race_n} directors in parallel across {n_keys} keys — fastest {TARGET_WINNERS} angles win…'
                    if lang == 'en'
                    else f'已启动 {race_n} 路并发推演（{n_keys} Key 满速赛马），先到先得 {TARGET_WINNERS} 个破局方向…'
                ),
            })
            image_parts = _load_image_parts(d, data)

            state_lock = threading.Lock()
            cancel_ev = threading.Event()
            done_3_ev = threading.Event()
            open_resps = []
            meta = {
                'topic_title': brief[:16] or ('New Topic' if lang == 'en' else '新创意主题'),
                'diagnosis': '',
                'style_anchor': req_style,
            }
            fast_ms_box = [0]
            total_cost = [0.0]

            def register_resp(r):
                with state_lock:
                    if cancel_ev.is_set():
                        _close_responses_async([r])
                        return False
                    open_resps.append(r)
                    return True

            def cancel_losers():
                with state_lock:
                    cancel_ev.set()
                    to_close = list(open_resps)
                    open_resps.clear()
                _close_responses_async(to_close)

            # 1. Parallel non-blocking fast_preview (~2-3s, 2-way hedged) — NEVER delays Neon start.
            fast_fut = Future()
            def _run_fast_parallel():
                try:
                    fp, fu = fast_preview(d, keys, image_parts=image_parts)
                    if fu:
                        fast_ms_box[0] = fu.get('elapsed_ms', 0)
                        try:
                            with db() as c:
                                total_cost[0] += usage_ledger.record(c, action='inspire_fast', visitor=vis_log, client_ip=req_ip, ttft_ms=fu.get('elapsed_ms', 0), **fu)
                        except Exception:
                            pass
                    if fp:
                        with state_lock:
                            if fp.get('topic_title'):
                                meta['topic_title'] = fp['topic_title']
                            if fp.get('diagnosis'):
                                meta['diagnosis'] = fp['diagnosis']
                            if fp.get('style_anchor') and not meta['style_anchor']:
                                meta['style_anchor'] = fp['style_anchor']
                        if not cancel_ev.is_set():
                            event({'type': 'fast_preview', 'data': fp})
                    fast_fut.set_result(fp)
                except Exception:
                    if not fast_fut.done():
                        fast_fut.set_result(None)
            threading.Thread(target=_run_fast_parallel, daemon=True).start()

            # 2. Simultaneous 6-way Gemini 4 Neon HIGH race across all keys; first 3 completed directions win.
            active_thinker = [None]
            thought_headed = set()
            slot_partials = {}
            stream_order = []
            done_order = []
            final_map = {}
            prompt_futs = {}
            finished_workers = [0]

            def on_worker_thought(idx, arch_label, chunk):
                with state_lock:
                    if cancel_ev.is_set() or idx in done_order:
                        return
                    if active_thinker[0] is None:
                        active_thinker[0] = idx
                    if active_thinker[0] != idx:
                        return
                    prefix = ''
                    if idx not in thought_headed:
                        thought_headed.add(idx)
                        prefix = ('' if len(thought_headed) == 1 else '\n\n') + (
                            f'[{arch_label}]\n' if lang == 'en' else f'【切口 · {arch_label}】\n'
                        )
                event({'type': 'thought', 'delta': prefix + chunk})

            def on_worker_partial(idx, snap, is_done, u_dict):
                should_emit_partial = False
                should_prefetch = False
                is_winner_3 = False
                snap_payload = None
                done_cnt = 0
                with state_lock:
                    if cancel_ev.is_set():
                        return
                    if is_done:
                        if len(done_order) >= TARGET_WINNERS or idx in done_order:
                            return
                        done_order.append(idx)
                        final_map[idx] = snap
                        slot_partials[idx] = {**snap, '_ready': True}
                        if active_thinker[0] == idx:
                            active_thinker[0] = None
                        done_cnt = len(done_order)
                        should_prefetch = True
                        if done_cnt >= TARGET_WINNERS:
                            is_winner_3 = True
                            cancel_ev.set()
                            stop_fast.set()
                        else:
                            should_emit_partial = True
                    else:
                        if len(done_order) >= TARGET_WINNERS or idx in done_order:
                            return
                        slot_partials[idx] = {**snap, '_ready': False}
                        if idx not in stream_order:
                            stream_order.append(idx)
                        visible_ids = list(done_order) + [i for i in stream_order if i not in done_order]
                        visible_ids = visible_ids[:TARGET_WINNERS]
                        if idx in visible_ids:
                            should_emit_partial = True

                    if should_emit_partial:
                        visible_ids = (list(done_order) + [i for i in stream_order if i not in done_order])[:TARGET_WINNERS]
                        snap_payload = {
                            'topic_title': meta['topic_title'],
                            'diagnosis': meta['diagnosis'],
                            'style_anchor': meta['style_anchor'],
                            'directions': [slot_partials[i] for i in visible_ids if i in slot_partials],
                        }
                    cur_style = meta['style_anchor']

                if should_prefetch:
                    # Record winning Neon usage immediately and start background Flash prompt expansion right away!
                    if u_dict:
                        try:
                            with db() as c:
                                total_cost[0] += usage_ledger.record(c, action='inspire', visitor=vis_log, client_ip=req_ip, **u_dict)
                        except Exception:
                            pass
                    pfut = _prefetch_card_prompts(snap, brief, cur_style, lang, req_aspect, keys, db, vis_log, req_ip, image_parts=image_parts)
                    with state_lock:
                        prompt_futs[idx] = pfut

                if is_winner_3:
                    cancel_losers()
                    done_3_ev.set()
                    return True

                if should_emit_partial and snap_payload:
                    event({'type': 'partial', 'data': snap_payload})
                    if is_done and done_cnt < TARGET_WINNERS:
                        event({
                            'type': 'status',
                            'stage': 'streaming',
                            'message': (
                                f'{done_cnt}/{TARGET_WINNERS} angles ready, racing remaining tracks…'
                                if lang == 'en'
                                else f'已完成 {done_cnt}/{TARGET_WINNERS} 个破局方向，其余高速收尾中…'
                            ),
                        })
                return should_prefetch

            key_rot = _next_rot(n_keys)
            def keys_for(i):
                start_k = (key_rot + i) % n_keys
                return gkeys[start_k:] + gkeys[:start_k]

            # shortcut: Flash 2-way hedge losers (~$0.006/round) not metered here; add if Flash cost grows.
            def _worker(i, arch_zh, arch_en, arch_desc):
                try:
                    _, hedge_u = _stream_single_direction(
                        i, arch_zh, arch_en, arch_desc, d, keys, image_parts, keys_for(i),
                        cancel_ev, register_resp, on_worker_thought, on_worker_partial,
                    )
                    if hedge_u:
                        with db() as c:
                            usage_ledger.record(c, action='inspire_hedge', visitor=vis_log, client_ip=req_ip, **hedge_u)
                except Exception:
                    pass
                finally:
                    with state_lock:
                        if active_thinker[0] == i:
                            active_thinker[0] = None
                        finished_workers[0] += 1
                        if finished_workers[0] >= race_n:
                            done_3_ev.set()

            pool = ThreadPoolExecutor(max_workers=race_n)
            try:
                for i, (az, ae, ad) in enumerate(archetypes):
                    pool.submit(_worker, i, az, ae, ad)
                done_3_ev.wait(timeout=75)
            finally:
                cancel_losers()
                pool.shutdown(wait=False)

            with state_lock:
                winners = [final_map[i] for i in done_order if i in final_map][:TARGET_WINNERS]
                win_ids = list(done_order)[:TARGET_WINNERS]
                pfuts_snap = dict(prompt_futs)

            if len(winners) >= 2:
                # Ensure fast_preview metadata is attached if still ~1s from landing (normally finished ~20s ago).
                if not fast_fut.done():
                    try:
                        fast_fut.result(timeout=1.5)
                    except Exception:
                        pass
                # Embed any already-finished background image/video prompts directly into done (0ms extra wait!).
                prefilled = 0
                enriched_dirs = []
                for wid, item in zip(win_ids, winners):
                    merged = dict(item)
                    pfut = pfuts_snap.get(wid)
                    if pfut and pfut.done():
                        try:
                            pr = pfut.result(timeout=0)
                            if isinstance(pr, dict):
                                if pr.get('image_prompt'):
                                    merged['image_prompt'] = pr['image_prompt']
                                if pr.get('video_prompt'):
                                    merged['video_prompt'] = pr['video_prompt']
                                if merged.get('image_prompt') and merged.get('video_prompt'):
                                    prefilled += 1
                        except Exception:
                            pass
                    enriched_dirs.append(merged)

                with state_lock:
                    result = {
                        'topic_title': meta['topic_title'],
                        'diagnosis': meta['diagnosis'],
                        'style_anchor': meta['style_anchor'],
                        'directions': enriched_dirs,
                    }
                el_ms = int((time.monotonic() - t_insp) * 1000)
                print('inspire-race race=%d dirs=%d fast_ms=%d ttft_ms=%d first_card_ms=%d total_ms=%d prefilled=%d' % (
                    race_n, len(enriched_dirs), fast_ms_box[0], first_thought or 0, first_partial or el_ms, el_ms, prefilled,
                ), flush=True)
                event({'type': 'done', 'data': result})

                # Persist fully-enriched result (with all 3 prompts) to prompt_cache asynchronously.
                if cache_key:
                    def _cache_when_ready():
                        cached_dirs = []
                        for wid, item in zip(win_ids, enriched_dirs):
                            m = dict(item)
                            pfut = pfuts_snap.get(wid)
                            if pfut and (not m.get('image_prompt') or not m.get('video_prompt')):
                                try:
                                    pr = pfut.result(timeout=16)
                                    if isinstance(pr, dict):
                                        m['image_prompt'] = m.get('image_prompt') or pr.get('image_prompt', '')
                                        m['video_prompt'] = m.get('video_prompt') or pr.get('video_prompt', '')
                                except Exception:
                                    pass
                            cached_dirs.append(m)
                        try:
                            with db() as c:
                                usage_ledger.cache_put(c, cache_key, 'inspire', {**result, 'directions': cached_dirs}, est_saved_usd=total_cost[0], ttl=cache_ttl)
                        except Exception:
                            pass
                    threading.Thread(target=_cache_when_ready, daemon=True).start()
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
