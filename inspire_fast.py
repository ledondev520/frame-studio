"""TTFT-adaptive 3-primary Gemini 4 Neon race + staggered hedging, single-copy media prefix alignment, and winner-triggered prompt expansion."""
from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError as FuturesTimeoutError, as_completed
import hashlib, json, os, threading, time, urllib.error, urllib.request
from pathlib import Path

import director, http_pool, imgapi, media, refs as refs_mod, stream_opt, usage_ledger

FAST_MODEL = 'gemini-3.8-flash'
EXPAND_MODEL = 'gemini-3.8-flash'
TARGET_WINNERS = 3
SINGLE_THINKING = os.environ.get('H3_INSPIRE_SINGLE_THINKING', 'MEDIUM').strip().upper() or 'MEDIUM'

_FLASH_HEDGER = stream_opt.TTFTAdaptiveHedger(
    window_size=128, cold_start_sec=2.5, min_delay_sec=0.6, max_delay_sec=8.0,
    percentile=0.95, budget_ratio=0.15, bucket_cap=3.0, initial_tokens=1.0, cb_cooldown_sec=30.0,
)
_NEON_HEDGER = stream_opt.TTFTAdaptiveHedger(
    window_size=128, cold_start_sec=3.5, min_delay_sec=1.2, max_delay_sec=12.0,
    percentile=0.90, budget_ratio=0.15, bucket_cap=3.0, initial_tokens=1.0, cb_cooldown_sec=30.0,
)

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

_close_responses_async = stream_opt.close_responses_async


def _next_rot(n):
    global _rr_seq
    if n <= 1: return 0
    with _rr_lock:
        off = _rr_seq % n; _rr_seq += 1
    return off


def _affinity_key_index(d, media_bundle, n_keys):
    """Pin same-topic branches & ref-heavy runs to one sticky healthy key (maximizes FileCache & implicit prefix cache)."""
    if n_keys <= 1:
        return 0
    has_branch = isinstance(d.get('parent_angle'), dict)
    has_refs = bool(media_bundle)
    if has_refs or has_branch:
        brief = str(d.get('brief') or d.get('idea') or '').strip()[:500]
        rids = ','.join(str(x).strip()[:32] for x in (d.get('refs') or [])[:4] if str(x).strip())
        sig = f'{brief}|{rids}'.encode('utf-8')
        return int.from_bytes(hashlib.sha256(sig).digest()[:4], 'big') % n_keys
    return _next_rot(n_keys)


def _call_fast_json(
    keys, body, preferred_model=FAST_MODEL, thinking_level='LOW', req_timeout=12, hedge=False,
    *, media_bundle=None, system_text=None, shared_text_bytes=None, gen_cfg=None, hedger=None, key_offset=None,
):
    """Run a quick non-streaming JSON call: 1 primary + TTFT-adaptive staggered backup hedge if slow."""
    t0 = time.monotonic()
    h = hedger or _FLASH_HEDGER
    gkeys = imgapi.sticky_gemini_keys()
    vslots = imgapi.vertex_slots(keys, need_key=True) if keys else []
    if len(gkeys) >= 2:
        off = (int(key_offset) % len(gkeys)) if key_offset is not None else _next_rot(len(gkeys))
        gkeys = gkeys[off:] + gkeys[:off]

    def _add_vertex(model_name):
        for s in vslots:
            if not director._vertex_cooled(model_name) and not director._vertex_cooled((s['label'], model_name)):
                attempts.append(('vertex', model_name, s['label'], (s['project'], s['api_key'])))

    attempts = []
    if len(gkeys) >= 2:
        attempts.extend(('gemini', preferred_model, label, gkey) for label, gkey in gkeys)
        _add_vertex(preferred_model)
    else:
        _add_vertex(preferred_model)
        attempts.extend(('gemini', preferred_model, label, gkey) for label, gkey in gkeys)
    if preferred_model != FAST_MODEL:
        attempts.extend(('gemini', FAST_MODEL, label, gkey) for label, gkey in gkeys[:2])
        _add_vertex(FAST_MODEL)
    if not attempts:
        return None, None

    base_cfg = gen_cfg if gen_cfg is not None else (body.get('generationConfig') if isinstance(body, dict) else {})
    gcfg = {k: v for k, v in (base_cfg or {}).items() if k != 'thinkingConfig'}
    if thinking_level:
        gcfg['thinkingConfig'] = {'thinkingLevel': thinking_level}
    gcfg_bytes = stream_opt.json_dumps_bytes(gcfg)
    static_payload = None if media_bundle is not None else stream_opt.json_dumps_bytes({**body, 'generationConfig': gcfg})

    def _payload_for(prov, gkey):
        if static_payload is not None:
            return static_payload
        body_stream = stream_opt.build_aligned_payload(
            system_text, media_bundle, shared_text_bytes, b'', gcfg_bytes,
            api_key=(gkey if prov == 'gemini' else ''), base_url=(imgapi.GEMINI_BASE if prov == 'gemini' else ''),
        )
        return body_stream if media_bundle else body_stream.to_bytes()

    def _run_attempt(att, cancel_ev=None, resps_out=None, resp_lock=None):
        prov, model_name, label, gkey = att
        if cancel_ev is not None and cancel_ev.is_set():
            return None, None
        att_t0 = time.monotonic()
        try:
            if prov == 'vertex':
                vproj, vkey = gkey
                url = f'https://aiplatform.googleapis.com/v1/projects/{vproj}/locations/global/publishers/google/models/{model_name}:generateContent'
                hdr = {'Content-Type': 'application/json', 'X-goog-api-key': vkey}
            else:
                url = f'{imgapi.GEMINI_BASE}/models/{model_name}:generateContent'
                hdr = {'Content-Type': 'application/json', 'x-goog-api-key': gkey}
            req = stream_opt.request_with_body(url, _payload_for(prov, gkey), hdr)
            with http_pool.urlopen(req, timeout=req_timeout) as r:
                if resps_out is not None and resp_lock is not None:
                    with resp_lock:
                        if cancel_ev is not None and cancel_ev.is_set(): return None, None
                        resps_out.append(r)
                ev = stream_opt.json_loads(r.read())
            if cancel_ev is not None and cancel_ev.is_set(): return None, None
            h.record_ttft(time.monotonic() - att_t0)
            raw, _ = director._inspect_event(ev)
            obj = stream_opt.json_loads(raw)
            if not isinstance(obj, dict): return None, None
            el_ms = max(1, int((time.monotonic() - t0) * 1000))
            return obj, stream_opt.usage_from_meta(prov, model_name, label, ev.get('usageMetadata'), elapsed_ms=el_ms)
        except urllib.error.HTTPError as e:
            if cancel_ev is not None and cancel_ev.is_set(): return None, None
            if e.code == 429: h.record_rate_limit(429)
            if prov == 'vertex' and e.code in (401, 403, 429, 500, 502, 503, 504):
                director._cool_vertex((label, model_name) if len(vslots) > 1 else model_name, 120 if e.code in (401, 403, 429) else 30)
            elif prov == 'gemini' and e.code in (401, 403, 429, 500, 502, 503, 504):
                imgapi.cool_gemini_key(label, 300 if e.code in (401, 403) else (60 if e.code == 429 else 20))
            return None, None
        except (TimeoutError, urllib.error.URLError):
            if cancel_ev is not None and cancel_ev.is_set(): return None, None
            h.record_timeout()
            if prov == 'vertex': director._cool_vertex((label, model_name) if len(vslots) > 1 else model_name, 120)
            else: imgapi.cool_gemini_key(label, 20)
            return None, None
        except Exception:
            return None, None

    h.record_primary()
    start_idx = 0
    if hedge and len(attempts) >= 2 and attempts[0][0] == 'gemini' and attempts[1][0] == 'gemini':
        cancel_ev, resp_lock, open_resps = threading.Event(), threading.Lock(), []
        pool = ThreadPoolExecutor(max_workers=2)
        try:
            f0 = pool.submit(_run_attempt, attempts[0], cancel_ev, open_resps, resp_lock)
            futs = [f0]
            try:
                obj, usage = f0.result(timeout=h.hedge_delay(0.95))
                if obj is not None: return obj, usage
                start_idx = 1
            except (TimeoutError, FuturesTimeoutError):
                if h.try_acquire_hedge():
                    futs.append(pool.submit(_run_attempt, attempts[1], cancel_ev, open_resps, resp_lock))
                    start_idx = 2
                else:
                    start_idx = 1
                for fut in as_completed(futs):
                    obj, usage = fut.result()
                    if obj is not None:
                        cancel_ev.set()
                        with resp_lock: to_close = list(open_resps)
                        _close_responses_async(to_close)
                        return obj, usage
        finally:
            cancel_ev.set()
            pool.shutdown(wait=False)

    for att in attempts[start_idx:]:
        obj, usage = _run_attempt(att)
        if obj is not None: return obj, usage
    return None, None


def _aspect_instruction(req_aspect):
    if req_aspect == 'portrait': return '用户锁定竖屏（9:16 视频 / 3:4 概念图）：style_anchor 开头明确写明 9:16 竖屏。'
    if req_aspect == 'landscape': return '用户锁定横屏（16:9 视频 / 4:3 概念图）：style_anchor 开头明确写明 16:9 横屏。'
    if req_aspect == 'square': return '用户锁定 1:1 方幅构图：style_anchor 开头明确写明 1:1 方幅。'
    return '未强制画幅，按产品与投放场景自主判定（手机单品/竖剧优先 9:16 竖屏，宽银幕叙事/空间纵深选 16:9 横屏），务必在 style_anchor 开头明确写清 9:16 或 16:9。'


def fast_preview(d, keys, image_parts=None, *, media_bundle=None, key_offset=None):
    """~2-3s TTFT-hedged Flash preview returning topic_title, diagnosis, and style_anchor without blocking Neon."""
    brief = str(d.get('brief') or d.get('idea') or d.get('prompt') or '').strip()[:3000]
    parent = d.get('parent_angle') if isinstance(d.get('parent_angle'), dict) else None
    if not brief and not parent and not image_parts and not media_bundle:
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
    if parent: ctx['正在延展的父方向'] = {k: str(parent.get(k) or '')[:300] for k in ('title', 'why_unexpected', 'visual_metaphor', 'hook_line')}
    if steer: ctx['额外微调指令'] = steer
    gcfg = {
        'maxOutputTokens': 512, 'temperature': 0.6, 'responseMimeType': 'application/json',
        'responseSchema': {
            'type': 'OBJECT',
            'properties': {'topic_title': {'type': 'STRING'}, 'diagnosis': {'type': 'STRING'}, 'style_anchor': {'type': 'STRING'}},
            'required': ['topic_title', 'diagnosis', 'style_anchor'],
        },
    }
    if media_bundle is not None:
        shared_text_b = stream_opt.json_dumps_bytes({'text': json.dumps(ctx, ensure_ascii=False)})
        obj, usage = _call_fast_json(
            keys, None, preferred_model=FAST_MODEL, thinking_level='LOW', req_timeout=10, hedge=True,
            media_bundle=media_bundle, system_text=sys_prompt, shared_text_bytes=shared_text_b, gen_cfg=gcfg,
            key_offset=key_offset,
        )
    else:
        parts = stream_opt.align_prefix_parts(image_parts or (), [json.dumps(ctx, ensure_ascii=False)])
        body = {'systemInstruction': {'parts': [{'text': sys_prompt}]}, 'contents': [{'role': 'user', 'parts': parts}], 'generationConfig': gcfg}
        obj, usage = _call_fast_json(keys, body, preferred_model=FAST_MODEL, thinking_level='LOW', req_timeout=10, hedge=True, key_offset=key_offset)
    if not obj: return None, None
    out = {
        'topic_title': str(obj.get('topic_title') or brief[:16] or ('New Topic' if lang == 'en' else '新创意主题')).strip()[:60],
        'diagnosis': str(obj.get('diagnosis') or '').strip()[:500],
        'style_anchor': str(obj.get('style_anchor') or style).strip()[:1200],
    }
    return (out if (out['diagnosis'] or out['style_anchor']) else None), usage


def _prompt_key(title, visual, lang, aspect, include_vo=False):
    return hashlib.sha256(f'{title.strip()}|{visual.strip()[:600]}|{lang}|{aspect}|{int(bool(include_vo))}'.encode('utf-8')).hexdigest()


def _prune_inflight(now_m):
    for k in [k for k, (ts, _) in _inflight_prompts.items() if now_m - ts > 120]:
        _inflight_prompts.pop(k, None)
    if len(_inflight_prompts) > 64:
        for k, _ in sorted(_inflight_prompts.items(), key=lambda kv: kv[1][0])[:len(_inflight_prompts) - 48]:
            _inflight_prompts.pop(k, None)


def _call_expand_prompts(direction, brief, style, lang, aspect, keys, image_parts=None, *, media_bundle=None, include_vo=False):
    title = str(direction.get('title') or '').strip()[:120]
    visual = str(direction.get('visual_metaphor') or '').strip()[:1500]
    sec = 10 if direction.get('recommended_seconds') == 10 else 15
    hook = str(direction.get('hook_line') or '').strip()[:400]
    has_media = bool(media_bundle) or bool(image_parts)
    ref_lock = (
        '参考图强一致锁定：已附带用户参考图，两条提示词必须严格还原参考图中人物的真实五官、年龄段、发型、穿着配色与核心主体细节，绝不擅自换装、改龄或替换人物特征，并在 video_prompt 开头显式写明严格保持参考图中同一人物外貌与服饰高度一致。\n'
        if has_media else ''
    )
    vo_rule = (
        '如有 hook_line，必须把原文用引号自然融入开场原声旁白或角色台词，注明音色与节奏，画面不加文字字幕。\n'
        if include_vo else
        '当前为默认无台词版：video_prompt 严禁写任何旁白朗读、口播台词或人物开口说话，明确要求无语音台词、仅保留真实物理环境拟音（Foley）与克制氛围声，画面不加文字字幕，方便后期统一配 TTS。\n'
    )
    sys_prompt = (
        '你是顶级商业广告分镜与摄影指导。基于给定创意方向，补齐两条可直接交付生图/生片模型的专业提示词，输出严格 JSON 对象：\n'
        '1. image_prompt（单一静止决定性瞬间，120-200字）：不写时间流水账；写清主体形态姿态、材质纹理与物理状态、前中后景构图留白、光源方向/色温/阴影、景别机位与色彩控制；无乱码文字和水印。\n'
        f'2. video_prompt（{sec}秒连续概念样片，160-260字）：起幅与 image_prompt 保持同一主体、场景与光线；安排 1 个清晰稳定的物理/动作弧线，写明运镜轨迹与速度、画内真实声景与克制配乐；'
        + vo_rule
        + ref_lock +
        '安全合规：禁止使用易触发视频平台内容安全拦截的暴力/爆炸隐喻词（如炸弹、引爆、巴掌、袭击、武器、偷拍等）；涉及亲子或儿童时优先采用明亮客厅、公园或器物特写，避开床铺/床垫、光脚或密闭漆黑容器描写。\n'
        + ('Write both values in vivid, concise commercial English.' if lang == 'en' else '两条提示词均使用精炼、具象的简体中文光学与镜头语言。')
    )
    ctx = {
        '项目背景': brief[:1500], '视觉基调': style[:800], '画幅要求': aspect, '方向标题': title,
        '切口理由': str(direction.get('why_unexpected') or '').strip()[:400],
        '核心画面设想': visual, '开场旁白hook_line': hook, '目标时长秒': sec,
    }
    gcfg = {
        'maxOutputTokens': 1536, 'temperature': 0.55, 'responseMimeType': 'application/json',
        'responseSchema': {'type': 'OBJECT', 'properties': {'image_prompt': {'type': 'STRING'}, 'video_prompt': {'type': 'STRING'}}, 'required': ['image_prompt', 'video_prompt']},
    }
    if media_bundle is not None:
        shared_text_b = stream_opt.json_dumps_bytes({'text': json.dumps(ctx, ensure_ascii=False)})
        obj, usage = _call_fast_json(
            keys, None, preferred_model=EXPAND_MODEL, thinking_level='LOW', req_timeout=9, hedge=True,
            media_bundle=media_bundle, system_text=sys_prompt, shared_text_bytes=shared_text_b, gen_cfg=gcfg,
        )
    else:
        parts = stream_opt.align_prefix_parts(image_parts or (), [json.dumps(ctx, ensure_ascii=False)])
        body = {'systemInstruction': {'parts': [{'text': sys_prompt}]}, 'contents': [{'role': 'user', 'parts': parts}], 'generationConfig': gcfg}
        obj, usage = _call_fast_json(keys, body, preferred_model=EXPAND_MODEL, thinking_level='LOW', req_timeout=9, hedge=True)
    if not obj: return None, None
    img_p, vid_p = str(obj.get('image_prompt') or '').strip()[:3000], str(obj.get('video_prompt') or '').strip()[:3000]
    if not img_p and not vid_p: return None, None
    return {'image_prompt': img_p or visual, 'video_prompt': vid_p or visual}, usage


def _prefetch_card_prompts(item, brief, style, lang, aspect, keys, db, vis_log, req_ip, image_parts=None, *, media_bundle=None, include_vo=False):
    """Winner-triggered lazy Flash prompt expansion; deduped with /api/inspire/prompts."""
    pkey, fut, now_m = _prompt_key(item.get('title') or '', item.get('visual_metaphor') or '', lang, aspect, include_vo=include_vo), Future(), time.monotonic()
    with _inflight_lock:
        _prune_inflight(now_m)
        existing = _inflight_prompts.get(pkey)
        if existing and now_m - existing[0] < 90: return existing[1]
        _inflight_prompts[pkey] = (now_m, fut)

    def _run():
        try:
            out, usage = _call_expand_prompts(item, brief, style, lang, aspect, keys, image_parts=image_parts, media_bundle=media_bundle, include_vo=include_vo)
            if usage and db is not None:
                try:
                    with db() as c: usage_ledger.record(c, action='inspire_prompts', visitor=vis_log, client_ip=req_ip, **usage)
                except Exception: pass
            fut.set_result(out)
        except Exception:
            if not fut.done(): fut.set_result(None)

    threading.Thread(target=_run, daemon=True).start()
    return fut


def expand_prompts(d, keys, fail, data=None):
    """Return production-ready image_prompt & video_prompt, joining any server-side prefetched future first."""
    direction = d.get('direction') if isinstance(d.get('direction'), dict) else {}
    title, visual = str(direction.get('title') or '').strip()[:120], str(direction.get('visual_metaphor') or '').strip()[:1500]
    if not title and not visual:
        fail(400, '缺少创意方向描述，无法生成提示词。')
    lang = 'en' if str(d.get('lang') or '').strip().lower().startswith('en') else 'zh'
    brief, style, aspect = str(d.get('brief') or '').strip()[:2000], str(d.get('style_anchor') or d.get('style') or '').strip()[:1200], str(d.get('aspect') or 'auto').strip().lower()
    include_vo = bool(d.get('include_vo'))

    pkey = _prompt_key(title, visual, lang, aspect, include_vo=include_vo)
    with _inflight_lock: entry = _inflight_prompts.get(pkey)
    if entry and (time.monotonic() - entry[0]) < 120:
        try:
            prefetched = entry[1].result(timeout=14)
            if isinstance(prefetched, dict) and (prefetched.get('image_prompt') or prefetched.get('video_prompt')):
                return prefetched, None  # Usage already recorded once by prefetch thread.
        except Exception: pass

    media_bundle = _load_media_bundle(d, data)
    out, usage = _call_expand_prompts(direction, brief, style, lang, aspect, keys, media_bundle=media_bundle, include_vo=include_vo)
    if not out: fail(503, '提示词补全服务暂时繁忙，请重试。')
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
            'maxOutputTokens': 1024, 'temperature': 0.55 if attempt > 1 else 0.45, 'responseMimeType': 'application/json',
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


def _load_media_bundle(d, data):
    """Resolve ref files once into a SharedMediaBundle (GeminiFileCache URI or single-copy base64)."""
    if not data: return stream_opt.SharedMediaBundle((), style='camel')
    specs = []
    for rid in [str(x).strip()[:32] for x in (d.get('refs') or [])[:4] if str(x).strip()]:
        p = refs_mod.path(data, rid)
        if p and p.is_file():
            try:
                if p.stat().st_size <= 4 * 1024 * 1024: specs.append((p, imgapi.mime(p)))
            except OSError: pass
    return stream_opt.SharedMediaBundle(specs, style='camel')


def _load_image_parts(d, data):
    return list(_load_media_bundle(d, data).inline_parts())


def _normalize_single_direction(parsed):
    if not isinstance(parsed, dict): return None
    obj = {k: v.strip() for k in ('tag', 'title', 'why_unexpected', 'visual_metaphor', 'hook_line') if isinstance((v := parsed.get(k)), str) and v.strip()}
    sec = parsed.get('recommended_seconds')
    if type(sec) is int and sec in (10, 15): obj['recommended_seconds'] = sec
    return obj if (obj.get('title') or obj.get('why_unexpected')) else None


def _partial_single_direction(raw):
    return _normalize_single_direction(stream_opt.close_partial_json(raw))


def _build_shared_neon_prefix(d, lang):
    """Build byte-identical shared system prompt, user context, and generationConfig once for all tracks."""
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
    shared_ctx = {'项目原始需求': brief or '(基于附图与父方向继续延展)', '画幅要求': _aspect_instruction(req_aspect)}
    if style: shared_ctx['已有视觉基调'] = style
    if d.get('_bible_summary'): shared_ctx['视觉圣经硬锁'] = str(d['_bible_summary'])[:900]
    if d.get('_lineage_text'): shared_ctx['创意演进谱系'] = str(d['_lineage_text'])[:400]
    if parent: shared_ctx['正在延展的父方向（严禁复读原标题，按你的专属切口深挖新维度）'] = {k: str(parent.get(k) or '')[:300] for k in ('title', 'why_unexpected', 'visual_metaphor', 'hook_line')}
    if steer: shared_ctx['额外微调指令（务必严格服从）'] = steer
    if existing: shared_ctx['避免重复的已有方向标题'] = existing
    shared_text_b = stream_opt.json_dumps_bytes({'text': json.dumps(shared_ctx, ensure_ascii=False)})
    gcfg_b = stream_opt.json_dumps_bytes({
        'maxOutputTokens': 8192, 'temperature': 0.85, 'responseMimeType': 'application/json',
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
    })
    return sys_prompt, shared_text_b, gcfg_b


def _stream_single_direction(
    slot_idx, arch_zh, arch_en, arch_desc, lang, shared_prefix, media_bundle, key_order,
    cancel_ev, register_resp, on_thought, on_partial, on_first_content=None,
):
    """Run one focused Gemini 4 Neon stream with prefix alignment, O(L) parsing, TTFT telemetry, and hedge metering."""
    t0 = time.monotonic()
    first_thought_ms = first_partial_ms = None
    recorded_ttft = False
    arch_label = arch_en if lang == 'en' else arch_zh
    sys_prompt, shared_text_b, gcfg_b = shared_prefix
    dynamic_text_b = stream_opt.json_dumps_bytes({'text': json.dumps({'你的专属破局切口': f'{arch_zh}：{arch_desc}'}, ensure_ascii=False)})
    est_in_tok = max(1, (len(sys_prompt) + len(shared_text_b) + len(dynamic_text_b)) // 2 + len(media_bundle) * 258)

    def _note_first_content(att_t0):
        nonlocal recorded_ttft
        if not recorded_ttft:
            recorded_ttft = True
            _NEON_HEDGER.record_ttft(time.monotonic() - att_t0)
            if on_first_content is not None: on_first_content(slot_idx)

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

    raw, usage_rec, sent_label, last_meta = '', None, None, {}
    parser = stream_opt.IncrementalCardJsonParser(min_delta_bytes=64, growth_ratio=0.05, small_limit=1024, min_interval_sec=0.14)
    for label, gkey in key_order:
        if cancel_ev.is_set(): return None, None
        att_t0 = time.monotonic()
        parser.reset()
        last_snap, last_emit = None, 0.0

        def _on_thought(chunk=''):
            nonlocal first_thought_ms
            if cancel_ev.is_set() or not chunk: return
            _note_first_content(att_t0)
            if first_thought_ms is None: first_thought_ms = int((time.monotonic() - t0) * 1000)
            on_thought(slot_idx, arch_label, chunk)

        def _on_chunk(chunk):
            nonlocal last_snap, last_emit, first_partial_ms
            if cancel_ev.is_set() or not chunk: return
            _note_first_content(att_t0)
            parser.feed(chunk)
            now_m = time.monotonic()
            if last_snap is not None and now_m - last_emit < 0.14: return
            snap = _normalize_single_direction(parser.snapshot())
            if snap and snap != last_snap:
                if first_partial_ms is None: first_partial_ms = int((time.monotonic() - t0) * 1000)
                last_snap, last_emit = snap, now_m
                on_partial(slot_idx, snap, False, None)

        url = f'{imgapi.GEMINI_BASE}/models/{director.INSPIRE_MODEL}:streamGenerateContent?alt=sse'
        payload = stream_opt.build_aligned_payload(
            sys_prompt, media_bundle, shared_text_b, dynamic_text_b, gcfg_b,
            api_key=gkey, base_url=imgapi.GEMINI_BASE,
        )
        req = stream_opt.request_with_body(url, payload if media_bundle else payload.to_bytes(), {'Content-Type': 'application/json', 'x-goog-api-key': gkey})
        meta = {}
        sent_label, last_meta = label, meta
        try:
            with http_pool.urlopen(req, timeout=60) as r:
                if not register_resp(r): return None, _make_usage(label, meta, fallback_in=True)
                raw = director._stream_sse(r, None, _on_thought, usage_out=meta, cancel_ev=cancel_ev, on_chunk=_on_chunk)
            if cancel_ev.is_set(): return None, _make_usage(label, meta, fallback_in=True)
            usage_rec = ('gemini', director.INSPIRE_MODEL, label, meta)
            break
        except urllib.error.HTTPError as e:
            if cancel_ev.is_set(): return None, _make_usage(label, meta, fallback_in=True)
            sent_label = None
            if e.code == 429: _NEON_HEDGER.record_rate_limit(429)
            if e.code in (401, 403, 429, 500, 502, 503, 504):
                imgapi.cool_gemini_key(label, 300 if e.code in (401, 403) else (60 if e.code == 429 else 20))
                continue
            break
        except (director.StreamTransientError, TimeoutError, urllib.error.URLError, OSError, ValueError) as exc:
            if cancel_ev.is_set(): return None, _make_usage(label, meta, fallback_in=True)
            sent_label = None
            if isinstance(exc, (TimeoutError, urllib.error.URLError)): _NEON_HEDGER.record_timeout()
            elif isinstance(exc, director.StreamTransientError) and exc.code == 429: _NEON_HEDGER.record_rate_limit(429)
            imgapi.cool_gemini_key(label, 20)
            continue
        except Exception:
            if cancel_ev.is_set(): return None, _make_usage(label, meta, fallback_in=True)
            sent_label = None
            continue

    if not raw or cancel_ev.is_set():
        return (None, _make_usage(sent_label, last_meta, fallback_in=True)) if (cancel_ev.is_set() and sent_label) else (None, None)
    try: obj = stream_opt.json_loads(raw)
    except ValueError: return None, None
    title, vis = str(obj.get('title') or '').strip()[:80], str(obj.get('visual_metaphor') or '').strip()[:1500]
    if not title or not vis: return None, None
    sec = obj.get('recommended_seconds')
    item = {
        'tag': str(obj.get('tag') or arch_label).strip()[:20], 'title': title,
        'slug': media.sanitize_slug(str(obj.get('slug') or '')),
        'why_unexpected': str(obj.get('why_unexpected') or '').strip()[:600],
        'visual_metaphor': vis, 'hook_line': str(obj.get('hook_line') or '').strip()[:400],
        'recommended_seconds': sec if type(sec) is int and sec in (10, 15) else 15,
        'image_prompt': '', 'video_prompt': '',
    }
    u_dict = _make_usage(usage_rec[2], usage_rec[3]) if usage_rec else None
    accepted = on_partial(slot_idx, item, True, u_dict)
    return (item, None) if accepted else (None, u_dict)


def _merge_prefetched(win_ids, winners, pfuts_snap, wait_timeout=0):
    merged_list, prefilled = [], 0
    for wid, item in zip(win_ids, winners):
        m = dict(item)
        pfut = pfuts_snap.get(wid)
        if pfut and (wait_timeout > 0 or pfut.done()) and (not m.get('image_prompt') or not m.get('video_prompt')):
            try:
                pr = pfut.result(timeout=wait_timeout)
                if isinstance(pr, dict):
                    m['image_prompt'] = m.get('image_prompt') or pr.get('image_prompt', '')
                    m['video_prompt'] = m.get('video_prompt') or pr.get('video_prompt', '')
            except Exception: pass
        if m.get('image_prompt') and m.get('video_prompt'): prefilled += 1
        merged_list.append(m)
    return merged_list, prefilled


def stream_inspire(handler, d, keys, data, db, fail, pack, problem_cls, log_fn, vis_log, req_ip, t_insp, cache_key=None, cache_ttl=1200):
    """Stream /api/inspire NDJSON via 3-primary Neon + TTFT-adaptive staggered hedging + lazy winner prefetch."""
    started = fast_started = ended = False
    first_thought = first_partial = None
    ev_lock, stop_fast = threading.Lock(), threading.Event()
    lang = 'en' if str(d.get('lang') or '').strip().lower().startswith('en') else 'zh'
    brief = str(d.get('brief') or d.get('idea') or '').strip()[:6000]
    req_aspect, req_style = str(d.get('aspect') or 'auto').strip().lower(), str(d.get('style') or '').strip()[:1200]

    def event(obj):
        nonlocal started, ended, first_thought, first_partial
        tp = obj.get('type')
        with ev_lock:
            if ended: return
            if tp == 'fast_preview' and stop_fast.is_set(): return
            if tp in ('partial', 'done', 'error'): stop_fast.set()
            if tp in ('done', 'error'): ended = True
            if tp == 'thought' and obj.get('delta') and first_thought is None:
                first_thought = int((time.monotonic() - t_insp) * 1000)
            elif tp == 'partial' and first_partial is None:
                first_partial = int((time.monotonic() - t_insp) * 1000)
            try:
                if not started:
                    handler.send_response(200)
                    handler.send_header('Content-Type', 'application/x-ndjson; charset=utf-8')
                    handler.send_header('Cache-Control', 'no-store')
                    handler.send_header('X-Accel-Buffering', 'no')
                    handler.send_header('X-Content-Type-Options', 'nosniff')
                    handler.send_header('Connection', 'close')
                    handler.end_headers()
                    started = True; handler.close_connection = True
                handler.wfile.write((pack(obj) + '\n').encode())
                handler.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                ended = True; stop_fast.set()
                raise

    gkeys = imgapi.sticky_gemini_keys()
    if len(gkeys) >= 2:
        try:
            n_keys = len(gkeys)
            import storyboard as _sb
            lens_arch = _sb.lens_archetypes(d.get('branch_lens')) if isinstance(d.get('parent_angle'), dict) else None
            archetypes = list(lens_arch or (_BRANCH_ARCHETYPES if isinstance(d.get('parent_angle'), dict) else _ROOT_ARCHETYPES))
            rot = _next_rot(len(archetypes))
            archetypes = archetypes[rot:] + archetypes[:rot]
            primary_n = TARGET_WINNERS
            max_backups = min(2, max(1, n_keys - 1), len(archetypes) - primary_n)

            event({
                'type': 'status', 'stage': 'thinking',
                'message': (
                    f'Launching {primary_n} focused directors across {n_keys} keys with adaptive TTFT hedging…'
                    if lang == 'en'
                    else f'已启动 {primary_n} 路并发推演（{n_keys} Key 自适应长尾护航），快速生成 {TARGET_WINNERS} 个破局方向…'
                ),
            })
            media_bundle = _load_media_bundle(d, data)
            shared_prefix = _build_shared_neon_prefix(d, lang)
            aff_idx = _affinity_key_index(d, media_bundle, n_keys)

            state_lock, cancel_ev, done_3_ev = threading.Lock(), threading.Event(), threading.Event()
            open_resps, fast_ms_box, total_cost = [], [0], [0.0]
            meta = {'topic_title': brief[:16] or ('New Topic' if lang == 'en' else '新创意主题'), 'diagnosis': '', 'style_anchor': req_style}

            def register_resp(r):
                with state_lock:
                    if cancel_ev.is_set(): _close_responses_async([r]); return False
                    open_resps.append(r); return True

            def cancel_losers():
                with state_lock:
                    cancel_ev.set(); to_close = list(open_resps); open_resps.clear()
                _close_responses_async(to_close)

            # 1. Parallel non-blocking fast_preview (1 primary + staggered TTFT hedge if slow).
            fast_fut = Future()
            def _run_fast_parallel():
                try:
                    fp, fu = fast_preview(d, keys, media_bundle=media_bundle, key_offset=aff_idx)
                    if fu:
                        fast_ms_box[0] = fu.get('elapsed_ms', 0)
                        if db is not None:
                            try:
                                with db() as c: total_cost[0] += usage_ledger.record(c, action='inspire_fast', visitor=vis_log, client_ip=req_ip, ttft_ms=fu.get('elapsed_ms', 0), **fu)
                            except Exception: pass
                    if fp:
                        with state_lock:
                            if fp.get('topic_title'): meta['topic_title'] = fp['topic_title']
                            if fp.get('diagnosis'): meta['diagnosis'] = fp['diagnosis']
                            if fp.get('style_anchor') and not meta['style_anchor']: meta['style_anchor'] = fp['style_anchor']
                        if not cancel_ev.is_set(): event({'type': 'fast_preview', 'data': fp})
                    fast_fut.set_result(fp)
                except Exception:
                    if not fast_fut.done(): fast_fut.set_result(None)
            threading.Thread(target=_run_fast_parallel, daemon=True).start()

            # 2. 3 primary Gemini 4 Neon tracks + TTFT-adaptive staggered backups (up to 1-2).
            active_thinker, thought_headed = [None], set()
            slot_partials, stream_order, done_order, final_map, prompt_futs = {}, [], [], {}, {}
            first_chunk_slots, active_slots, failed_slots = set(), set(), set()
            next_slot_idx, hedges_launched, replacements_launched, hedge_checked = [primary_n], [0], [0], [False]

            def on_worker_first_content(idx):
                with state_lock: first_chunk_slots.add(idx)

            def on_worker_thought(idx, arch_label, chunk):
                with state_lock:
                    if cancel_ev.is_set() or idx in done_order: return
                    if active_thinker[0] is None: active_thinker[0] = idx
                    if active_thinker[0] != idx: return
                    prefix = ''
                    if idx not in thought_headed:
                        thought_headed.add(idx)
                        prefix = ('' if len(thought_headed) == 1 else '\n\n') + (f'[{arch_label}]\n' if lang == 'en' else f'【切口 · {arch_label}】\n')
                if not cancel_ev.is_set():
                    event({'type': 'thought', 'delta': prefix + chunk})

            def on_worker_partial(idx, snap, is_done, u_dict):
                should_emit = should_prefetch = is_winner_3 = False
                snap_payload, done_cnt = None, 0
                with state_lock:
                    if cancel_ev.is_set() or len(done_order) >= TARGET_WINNERS or idx in done_order: return False
                    if is_done:
                        done_order.append(idx); final_map[idx] = snap; slot_partials[idx] = {**snap, '_ready': True}
                        if active_thinker[0] == idx: active_thinker[0] = None
                        done_cnt, should_prefetch = len(done_order), True
                        if done_cnt >= TARGET_WINNERS:
                            is_winner_3 = True; cancel_ev.set(); stop_fast.set()
                        else:
                            should_emit = True
                    else:
                        slot_partials[idx] = {**snap, '_ready': False}
                        if idx not in stream_order: stream_order.append(idx)
                        visible_ids = (list(done_order) + [i for i in stream_order if i not in done_order])[:TARGET_WINNERS]
                        should_emit = idx in visible_ids
                    if should_emit:
                        visible_ids = (list(done_order) + [i for i in stream_order if i not in done_order])[:TARGET_WINNERS]
                        snap_payload = {
                            'topic_title': meta['topic_title'], 'diagnosis': meta['diagnosis'], 'style_anchor': meta['style_anchor'],
                            'directions': [slot_partials[i] for i in visible_ids if i in slot_partials],
                        }
                    cur_style = meta['style_anchor']

                if should_prefetch:
                    if u_dict and db is not None:
                        try:
                            with db() as c: total_cost[0] += usage_ledger.record(c, action='inspire', visitor=vis_log, client_ip=req_ip, **u_dict)
                        except Exception: pass
                    pfut = _prefetch_card_prompts(snap, brief, cur_style, lang, req_aspect, keys, db, vis_log, req_ip, media_bundle=media_bundle, include_vo=bool(d.get('include_vo')))
                    with state_lock: prompt_futs[idx] = pfut

                if is_winner_3:
                    cancel_losers(); done_3_ev.set(); return True
                if should_emit and snap_payload and not cancel_ev.is_set():
                    event({'type': 'partial', 'data': snap_payload})
                    if is_done and done_cnt < TARGET_WINNERS and not cancel_ev.is_set():
                        event({
                            'type': 'status', 'stage': 'streaming',
                            'message': (f'{done_cnt}/{TARGET_WINNERS} angles ready, finishing remaining tracks…' if lang == 'en' else f'已完成 {done_cnt}/{TARGET_WINNERS} 个破局方向，其余高速收尾中…'),
                        })
                return should_prefetch

            pin_affinity = bool(media_bundle) or isinstance(d.get('parent_angle'), dict)

            def keys_for(i):
                # Pin 3 primary tracks to one healthy affinity key when sharing media/branch prefix cache;
                # pure fresh text prompts (<1K tokens) spread across distinct keys to avoid same-key queueing.
                if pin_affinity:
                    off = aff_idx if i < primary_n else (aff_idx + 1 + (i - primary_n)) % n_keys
                else:
                    off = (aff_idx + i) % n_keys
                return gkeys[off:] + gkeys[:off]
            pool = ThreadPoolExecutor(max_workers=len(archetypes))

            def _submit_slot(idx):
                az, ae, ad = archetypes[idx]
                active_slots.add(idx)
                pool.submit(_worker, idx, az, ae, ad)

            def _worker(i, arch_zh, arch_en, arch_desc):
                try:
                    _, hedge_u = _stream_single_direction(
                        i, arch_zh, arch_en, arch_desc, lang, shared_prefix, media_bundle, keys_for(i),
                        cancel_ev, register_resp, on_worker_thought, on_worker_partial, on_worker_first_content,
                    )
                    if hedge_u and db is not None:
                        with db() as c:
                            usage_ledger.record(c, action='inspire_hedge', visitor=vis_log, client_ip=req_ip, **hedge_u)
                except Exception:
                    pass
                finally:
                    with state_lock:
                        if active_thinker[0] == i: active_thinker[0] = None
                        active_slots.discard(i)
                        if i not in done_order:
                            failed_slots.add(i)
                            if (not cancel_ev.is_set() and len(done_order) + len(active_slots) < TARGET_WINNERS
                                    and next_slot_idx[0] < len(archetypes) and replacements_launched[0] < 2):
                                rep_idx = next_slot_idx[0]; next_slot_idx[0] += 1; replacements_launched[0] += 1
                                _submit_slot(rep_idx)
                        if len(done_order) >= TARGET_WINNERS or not active_slots: done_3_ev.set()

            def _maybe_launch_hedges():
                with state_lock:
                    hedge_checked[0] = True
                    if cancel_ev.is_set() or len(done_order) >= TARGET_WINNERS: return
                    lagging = [i for i in range(primary_n) if i not in first_chunk_slots and i not in done_order and i not in failed_slots]
                    needed = min(len(lagging), max_backups, len(archetypes) - next_slot_idx[0])
                    for _ in range(needed):
                        if not _NEON_HEDGER.try_acquire_hedge(): break
                        h_idx = next_slot_idx[0]; next_slot_idx[0] += 1; hedges_launched[0] += 1
                        _submit_slot(h_idx)

            try:
                with state_lock:
                    for i in range(primary_n):
                        _NEON_HEDGER.record_primary()
                        _submit_slot(i)
                deadline, hedge_at = time.monotonic() + 75.0, time.monotonic() + _NEON_HEDGER.hedge_delay()
                while not done_3_ev.is_set():
                    now_m = time.monotonic()
                    if now_m >= deadline: break
                    if not hedge_checked[0] and now_m >= hedge_at: _maybe_launch_hedges()
                    rem_s = (hedge_at - now_m) if not hedge_checked[0] else (deadline - now_m)
                    done_3_ev.wait(timeout=max(0.01, min(0.25 if not hedge_checked[0] else 1.0, rem_s)))
            finally:
                cancel_losers(); pool.shutdown(wait=False)

            with state_lock:
                winners = [final_map[i] for i in done_order if i in final_map][:TARGET_WINNERS]
                win_ids, pfuts_snap = list(done_order)[:TARGET_WINNERS], dict(prompt_futs)
                launched_n, hedged_n = primary_n + hedges_launched[0] + replacements_launched[0], hedges_launched[0]

            if len(winners) >= 2:
                # Never block 'done' waiting for slow fast_preview once winners are ready.
                enriched_dirs, prefilled = _merge_prefetched(win_ids, winners, pfuts_snap, wait_timeout=0)
                with state_lock:
                    result = {'topic_title': meta['topic_title'], 'diagnosis': meta['diagnosis'], 'style_anchor': meta['style_anchor'], 'directions': enriched_dirs}
                el_ms = int((time.monotonic() - t_insp) * 1000)
                print('inspire-race launched=%d hedged=%d dirs=%d fast_ms=%d ttft_ms=%d first_card_ms=%d total_ms=%d prefilled=%d' % (
                    launched_n, hedged_n, len(enriched_dirs), fast_ms_box[0], first_thought or 0, first_partial or el_ms, el_ms, prefilled,
                ), flush=True)
                event({'type': 'done', 'data': result})

                if cache_key and db is not None:
                    try:
                        with db() as c: usage_ledger.cache_put(c, cache_key, 'inspire', result, est_saved_usd=total_cost[0], ttl=cache_ttl)
                    except Exception: pass
                    def _cache_when_ready():
                        cached_dirs, _ = _merge_prefetched(win_ids, enriched_dirs, pfuts_snap, wait_timeout=16)
                        try:
                            with db() as c: usage_ledger.cache_put(c, cache_key, 'inspire', {**result, 'directions': cached_dirs}, est_saved_usd=total_cost[0], ttl=cache_ttl)
                        except Exception: pass
                    threading.Thread(target=_cache_when_ready, daemon=True).start()
                return
        except (ConnectionResetError, BrokenPipeError):
            with ev_lock: ended = True
            stop_fast.set(); return
        except Exception:
            pass

    # Fallback / single-key classic streaming path (preserves full single-key & test compatibility).
    def _run_fast():
        try:
            fp, fu = fast_preview(d, keys)
            if fu and db is not None:
                with db() as c: usage_ledger.record(c, action='inspire_fast', visitor=vis_log, client_ip=req_ip, ttft_ms=fu.get('elapsed_ms', 0), **fu)
            if fp and not stop_fast.is_set(): event({'type': 'fast_preview', 'data': fp})
        except Exception: pass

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
        with ev_lock: ended = True
        stop_fast.set()
    except Exception as e:
        stop_fast.set()
        if not started: raise
        event({'type': 'error', 'error': str(e) if isinstance(e, problem_cls) else '创意发散中断，请重试。'})
