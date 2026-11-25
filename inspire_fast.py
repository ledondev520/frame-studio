"""Fast dual-speed preview (diagnosis/tone in ~2s) and parallel prompt expansion for creative directions."""
import json
import os
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import director
import imgapi
import usage_ledger

FAST_MODEL = 'gemini-3.8-flash'
EXPAND_MODEL = 'gemini-4-hydrogen'


def _call_fast_json(keys, body, preferred_model=FAST_MODEL, thinking_level='LOW', req_timeout=15):
    """Run a quick non-streaming JSON call across Vertex / Gemini API sticky keys.

    Returns (parsed_dict, usage_meta_dict) or (None, None) on failure.
    """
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


def fast_preview(d, keys):
    """Return a ~2s initial diagnosis + visual tone preview for root /api/inspire requests."""
    brief = str(d.get('brief') or d.get('idea') or '').strip()[:2500]
    if not brief:
        return None, None
    lang = 'en' if str(d.get('lang') or '').strip().lower().startswith('en') else 'zh'
    req_aspect = str(d.get('aspect') or 'auto').strip().lower()
    aspect_note = {
        'portrait': '9:16 竖屏',
        'landscape': '16:9 横屏',
        'square': '1:1 方幅',
    }.get(req_aspect, '按产品与投放场景判定 9:16 或 16:9')
    sys_prompt = (
        '你是商业广告创意总监。根据客户简报，极速给出初步比稿破局诊断（不要写方向列表），输出严格 JSON 对象：'
        'topic_title（14字以内项目短标题）、'
        'diagnosis（1句话犀利避坑诊断：常规拍法易踩的俗套与破局切口）、'
        'style_anchor（1句话全片统一画幅、光影、材质与声音基调，开头写明画幅）。'
        + (' Write all values in concise commercial English.' if lang == 'en' else ' 全部使用简体中文。')
    )
    body = {
        'systemInstruction': {'parts': [{'text': sys_prompt}]},
        'contents': [{'role': 'user', 'parts': [{'text': json.dumps({'需求': brief, '画幅': aspect_note}, ensure_ascii=False)}]}],
        'generationConfig': {
            'maxOutputTokens': 1024,
            'temperature': 0.5,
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
    obj, usage = _call_fast_json(keys, body, preferred_model=FAST_MODEL, thinking_level='LOW', req_timeout=10)
    if not obj:
        return None, None
    out = {}
    for k, lim in (('topic_title', 60), ('diagnosis', 400), ('style_anchor', 600)):
        v = str(obj.get(k) or '').strip()[:lim]
        if v:
            out[k] = v
    if not out.get('diagnosis'):
        return None, None
    return out, usage


def expand_prompts(d, keys, fail):
    """Generate production-ready image_prompt & video_prompt for one creative direction."""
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
        '你是顶级商业广告分镜与摄影指导。基于给定创意方向，一次性补齐两条可直接交付生图/生片模型的专业提示词，输出严格 JSON 对象：\n'
        '1. image_prompt（单一静止决定性瞬间）：不写时间流水账；写清主体形态姿态、材质纹理与物理状态、前中后景构图留白、光源方向/色温/阴影、景别机位与色彩控制；无乱码文字和水印。\n'
        f'2. video_prompt（{sec}秒连续概念样片）：起幅与 image_prompt 保持同一主体、场景与光线；安排 1 个清晰稳定的物理/动作弧线，写明运镜轨迹与速度、画内真实声景与克制配乐；'
        '如有 hook_line，必须把原文用引号自然融入开场原声旁白或角色台词，注明音色与节奏，画面不加文字字幕。\n'
        + ('Write both values in vivid, concise commercial English.' if lang == 'en' else '两条提示词均使用精炼、具象的简体中文光学与镜头语言。')
    )
    ctx = {
        '项目背景': brief,
        '视觉基调': style,
        '画幅要求': aspect,
        '方向标题': title,
        '切口理由': str(direction.get('why_unexpected') or '').strip()[:500],
        '核心画面设想': visual,
        '开场旁白hook_line': hook,
        '目标时长秒': sec,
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
                'properties': {
                    'image_prompt': {'type': 'STRING'},
                    'video_prompt': {'type': 'STRING'},
                },
                'required': ['image_prompt', 'video_prompt'],
            },
        },
    }
    obj, usage = _call_fast_json(keys, body, preferred_model=EXPAND_MODEL, thinking_level='LOW', req_timeout=18)
    if not obj:
        fail(503, '提示词补全服务暂时繁忙，请重试。')
    img_p = str(obj.get('image_prompt') or '').strip()[:3000]
    vid_p = str(obj.get('video_prompt') or '').strip()[:3000]
    if not img_p and not vid_p:
        fail(502, '提示词返回为空，请重试。')
    return {'image_prompt': img_p or visual, 'video_prompt': vid_p or visual}, usage


def stream_inspire(handler, d, keys, data, db, fail, pack, problem_cls, log_fn, vis_log, req_ip, t_insp):
    """Stream /api/inspire NDJSON with parallel ~2s fast_preview and live Gemini 4 Neon thoughts."""
    started = False
    first_thought = None
    first_partial = None
    ev_lock = threading.Lock()
    stop_fast = threading.Event()
    fast_started = False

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
            if tp == 'status' and not fast_started and not d.get('parent_angle'):
                fast_started = True
                threading.Thread(target=_run_fast, daemon=True).start()

    try:
        director.pop_usage()
        result = director.inspire(d, keys, fail, data=data, emit=event)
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

