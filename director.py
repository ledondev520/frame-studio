"""Gemini 4 Hydrogen plans timing/direction and Gemini 4 Neon handles creative inspiration."""
import json
import h3_guidance
import media
import stream_opt
import time
import threading
import urllib.error
import urllib.request

import os
import re
from pathlib import Path

MODEL = 'gemini-4-hydrogen'
INSPIRE_MODEL = 'gemini-4-neon'
INSPIRE_THINKING = 'HIGH'
VERTEX_FALLBACKS = (
    ('global', 'gemini-3.8-flash', True),
    ('global', 'gemini-3.5-flash', False),
    ('global', 'gemini-3-flash-preview', False),
)
DEFAULT_PROJECT = 'YOUR_GOOGLE_CLOUD_PROJECT'
PROJECT = DEFAULT_PROJECT
def _resolve_project(keys=None):
    for v in (os.environ.get('H3_GCP_PROJECT'), os.environ.get('GOOGLE_CLOUD_PROJECT')):
        if v and v.strip() and v.strip() != DEFAULT_PROJECT: return v.strip()
    for d in ([Path(keys)] if keys else []) + [Path('/etc/h3-studio')]:
        try:
            p = d / 'gcp-project'
            if p.is_file() and (t := p.read_text().strip()) and t != DEFAULT_PROJECT: return t
        except OSError: pass
    return PROJECT
PROJECT = _resolve_project()
URL = f'https://aiplatform.googleapis.com/v1/projects/{PROJECT}/locations/global/publishers/google/models/{MODEL}:generateContent'
_gate = threading.BoundedSemaphore(16)
_usage_tls = threading.local()
_vertex_cool_lock = threading.Lock()
_vertex_cool = {}

def _cool_vertex(model_name, sec=60):
    if not model_name: return
    with _vertex_cool_lock:
        _vertex_cool[model_name] = time.monotonic() + max(5, int(sec or 60))

def _vertex_cooled(model_name):
    with _vertex_cool_lock:
        return time.monotonic() < _vertex_cool.get(model_name, 0.0)

def _set_usage(provider, model, key_label, meta=None):
    m = meta if isinstance(meta, dict) else {}
    in_tok = int(m.get('promptTokenCount') or 0)
    cached_tok = min(in_tok, max(0, int(m.get('cachedContentTokenCount') or 0)))
    out_tok = int(m.get('candidatesTokenCount') or 0) + int(m.get('thoughtsTokenCount') or 0)
    _usage_tls.last = {
        'provider': provider,
        'model': model,
        'key_label': key_label,
        'input_tokens': in_tok,
        'cached_input_tokens': cached_tok,
        'output_tokens': out_tok,
    }

def pop_usage():
    u = getattr(_usage_tls, 'last', None)
    _usage_tls.last = None
    return u
ROUTES = {'continuous':'连续长镜头，不切镜；多段时保持末帧动作连贯', 'story':'叙事', 'mood':'氛围', 'dialogue':'对白'}
BLOCKED_REASONS = frozenset({'SAFETY', 'PROHIBITED_CONTENT', 'BLOCKLIST', 'SPII', 'IMAGE_SAFETY', 'RECITATION'})
REFUSAL_RE = re.compile(
    r'无法(?:为您)?(?:生成|完成|提供|创作|满足|编写)|不能(?:为您)?(?:生成|提供|创作|编写)|违反.*(?:安全|内容|政策|准则)'
    r'|(?:cannot|can\'t|unable to)\s+(?:generate|create|fulfill|assist|produce|write)|violat(?:es?|ing)\s+(?:safety|content|policy)',
    re.I,
)
SAFETY_MSG = '创意触发了模型安全策略限制（如露骨或敏感动作描写），未生成分镜，没有提交到 GPU；请调整措辞后重试。'

class BlockedError(Exception):
    def __init__(self, reason='SAFETY'):
        super().__init__(reason); self.reason = str(reason or 'SAFETY')

class TruncatedError(Exception):
    pass

class StreamTransientError(Exception):
    def __init__(self, code=503, detail='upstream stream failed'):
        super().__init__(detail); self.code = int(code or 503)

preview = stream_opt.preview_string_array


def _array_strings(val):
    if not isinstance(val, list):
        return []
    out = []
    for item in val:
        if not isinstance(item, str):
            break
        out.append(item)
    return out


def _reset_chunk_cb(on_chunk):
    reset_fn = getattr(on_chunk, 'reset', None)
    if callable(reset_fn):
        reset_fn()


def _make_array_chunk_cb(emit_parts):
    """Return an O(L) incremental chunk callback feeding emit_parts(list[str])."""
    parser = stream_opt.IncrementalCardJsonParser(min_delta_bytes=16, small_limit=1024)
    last = []

    def _on_chunk(chunk):
        nonlocal last
        parser.feed(chunk)
        vals = _array_strings(parser.snapshot())
        if vals != last and any(vals):
            emit_parts(vals)
            last = vals

    def _reset():
        nonlocal last
        parser.reset()
        last = []

    _on_chunk.reset = _reset
    return _on_chunk

def _inspect_event(event):
    if not isinstance(event, dict):
        raise StreamTransientError(502, 'invalid upstream event')
    if 'error' in event:
        err = event['error'] if isinstance(event['error'], dict) else {}
        code = int(err.get('code') or 503)
        msg = str(err.get('message') or err.get('status') or 'upstream stream failed')
        if code == 400 and re.search(r'safety|prohibited|blocked|policy|recitation', msg, re.I):
            raise BlockedError('UPSTREAM_400_SAFETY')
        raise StreamTransientError(code, msg)
    pf = event.get('promptFeedback') or {}
    if pf.get('blockReason'):
        raise BlockedError(pf['blockReason'])
    cands = event.get('candidates') or []
    if not cands:
        return '', None
    cand = cands[0] or {}
    finish = cand.get('finishReason')
    if finish in BLOCKED_REASONS:
        raise BlockedError(finish)
    parts = (cand.get('content') or {}).get('parts') or []
    text = ''.join(p.get('text', '') for p in parts if isinstance(p, dict) and not p.get('thought'))
    return text, finish

def _stream_sse(resp, emit_raw=None, on_thought=None, usage_out=None, cancel_ev=None, on_chunk=None):
    _reset_chunk_cb(on_chunk)
    chunks=[]; last_finish=None; saw_candidates=False
    for line in resp:
        if cancel_ev is not None and cancel_ev.is_set():
            return ''.join(chunks)
        if not line.startswith(b'data:'):continue
        line=line[5:].strip()
        if not line or line==b'[DONE]':continue
        event=stream_opt.json_loads(line)
        if usage_out is not None and isinstance(event.get('usageMetadata'), dict):
            usage_out.clear(); usage_out.update(event['usageMetadata'])
        if event.get('candidates'):
            saw_candidates=True
            if on_thought:
                parts=((event['candidates'][0] or {}).get('content') or {}).get('parts') or []
                t_chunk=''.join(p.get('text','') for p in parts if isinstance(p,dict) and p.get('thought'))
                if t_chunk:
                    on_thought(t_chunk)
        chunk,finish=_inspect_event(event)
        if finish:last_finish=finish
        if chunk:
            chunks.append(chunk)
            if on_chunk:on_chunk(chunk)
            if emit_raw:emit_raw(''.join(chunks))
    raw=''.join(chunks)
    if cancel_ev is not None and cancel_ev.is_set():
        return raw
    if last_finish=='MAX_TOKENS':raise TruncatedError('MAX_TOKENS')
    if not saw_candidates and not raw.strip():raise BlockedError('EMPTY_CANDIDATES')
    return raw

def _model_from_url(url, default=MODEL):
    m = re.search(r'/models/([^:/?]+)', str(url or ''))
    return m.group(1) if m else default

def generate(url, key_path, body, emit, key_label='vertex'):
    if emit:url=url.replace(':generateContent',':streamGenerateContent?alt=sse')
    req=urllib.request.Request(url, data=json.dumps(body).encode(),
        headers={'Content-Type':'application/json','X-goog-api-key':key_path.read_text().strip()})
    model_name = _model_from_url(url)
    with urllib.request.urlopen(req,timeout=120) as r:
        if not emit:
            event=json.load(r)
            text,finish=_inspect_event(event)
            if finish=='MAX_TOKENS':raise TruncatedError('MAX_TOKENS')
            if not (event.get('candidates') or []) and not text.strip():raise BlockedError('EMPTY_CANDIDATES')
            _set_usage('vertex', model_name, key_label, event.get('usageMetadata'))
            return text
        meta={}
        chunk_cb = _make_array_chunk_cb(emit)
        _reset_chunk_cb(chunk_cb)
        out = _stream_sse(r, on_chunk=chunk_cb, usage_out=meta)
        _set_usage('vertex', model_name, key_label, meta)
        return out

def _call_vertex_model(proj, key_path, model_name, body, on_raw=None, on_thought=None, with_thinking=False, location='global', thinking_level='LOW', stream_timeout=60, on_chunk=None, key_label='vertex'):
    host = 'aiplatform.googleapis.com' if location == 'global' else f'{location}-aiplatform.googleapis.com'
    url = f'https://{host}/v1/projects/{proj}/locations/{location}/publishers/google/models/{model_name}:generateContent'
    gcfg = {k: v for k, v in (body.get('generationConfig') or {}).items() if k != 'thinkingConfig'}
    if with_thinking:
        tcfg = {'thinkingLevel': thinking_level}
        if on_thought: tcfg['includeThoughts'] = True
        gcfg['thinkingConfig'] = tcfg
    req_body = {**body, 'generationConfig': gcfg}
    if not on_raw and not on_chunk:
        out = generate(url, key_path, req_body, None)
        if key_label != 'vertex' and isinstance(getattr(_usage_tls, 'last', None), dict): _usage_tls.last['key_label'] = key_label
        return out
    _reset_chunk_cb(on_chunk)
    surl = url.replace(':generateContent', ':streamGenerateContent?alt=sse')
    req = urllib.request.Request(surl, data=json.dumps(req_body).encode(), headers={'Content-Type': 'application/json', 'X-goog-api-key': key_path.read_text().strip()})
    meta = {}
    with urllib.request.urlopen(req, timeout=stream_timeout) as r:
        out = _stream_sse(r, on_raw, on_thought, usage_out=meta, on_chunk=on_chunk)
        _set_usage('vertex', model_name, key_label, meta)
        return out

def _vertex_key_slots(keys):
    import imgapi
    slots = [s for s in imgapi.vertex_slots(keys, need_key=True) if s.get('api_key_path')]
    if slots: return slots
    kp, proj = Path(keys) / 'vertex-api-key', _resolve_project(keys)
    return [{'label': 'vertex', 'project': proj, 'api_key_path': kp}] if (kp.is_file() and proj and proj != DEFAULT_PROJECT) else []

def _call_vertex_fallbacks(keys, body, on_raw=None, on_thought=None, preferred_model=None, thinking_level=None, on_chunk=None):
    # First try the exact same Gemini 4 model on Gemini Developer API (sticky key preserves implicit prefix cache)
    # and secondary Vertex slots before downgrading quality to Gemini 3.x fallback models on Vertex.
    if preferred_model:
        try:
            _reset_chunk_cb(on_chunk)
            same = _call_gemini_text(body, on_raw, on_thought, model_name=preferred_model, thinking_level=thinking_level, on_chunk=on_chunk)
            if same is not None:
                return same
        except (urllib.error.HTTPError, StreamTransientError, TimeoutError, urllib.error.URLError):
            pass
    vslots = _vertex_key_slots(keys)
    if preferred_model and len(vslots) > 1:
        for slot in vslots[1:]:
            try:
                _reset_chunk_cb(on_chunk)
                return _call_vertex_model(slot['project'], slot['api_key_path'], preferred_model, body, on_raw, on_thought, with_thinking=bool(thinking_level), location='global', thinking_level=thinking_level or 'LOW', on_chunk=on_chunk, key_label=slot['label'])
            except (urllib.error.HTTPError, StreamTransientError, TimeoutError, urllib.error.URLError):
                continue
    for slot in vslots:
        for loc, fb_model, use_thinking in VERTEX_FALLBACKS:
            try:
                _reset_chunk_cb(on_chunk)
                return _call_vertex_model(slot['project'], slot['api_key_path'], fb_model, body, on_raw, on_thought, with_thinking=use_thinking, location=loc, thinking_level=thinking_level or 'LOW', on_chunk=on_chunk, key_label=slot['label'])
            except (urllib.error.HTTPError, StreamTransientError, TimeoutError, urllib.error.URLError):
                continue
    _reset_chunk_cb(on_chunk)
    return _call_gemini_text(body, on_raw, on_thought, on_chunk=on_chunk)

def _call_gemini_text(body, on_raw=None, on_thought=None, model_name=None, thinking_level=None, on_chunk=None):
    import imgapi
    keys = imgapi.sticky_gemini_keys()
    if not keys: return None
    gmodel = model_name or os.environ.get('H3_INSPIRE_MODEL', 'gemini-3.8-flash')
    streaming = bool(on_raw or on_chunk)
    suffix = ':streamGenerateContent?alt=sse' if streaming else ':generateContent'
    url = f'{imgapi.GEMINI_BASE}/models/{gmodel}{suffix}'
    gcfg = {k: v for k, v in (body.get('generationConfig') or {}).items() if k != 'thinkingConfig'}
    if thinking_level:
        tcfg = {'thinkingLevel': thinking_level}
        if on_thought:
            tcfg['includeThoughts'] = True
        gcfg['thinkingConfig'] = tcfg
    gbody = {**body, 'generationConfig': gcfg}
    payload = stream_opt.json_dumps_bytes(gbody)
    last_err = None
    for idx, (label, gkey) in enumerate(keys):
        if streaming: _reset_chunk_cb(on_chunk)
        req = urllib.request.Request(url, data=payload, headers={'Content-Type': 'application/json', 'x-goog-api-key': gkey})
        try:
            meta = {}
            with urllib.request.urlopen(req, timeout=60 if streaming else 120) as r:
                if streaming:
                    out = _stream_sse(r, on_raw, on_thought, usage_out=meta, on_chunk=on_chunk)
                    _set_usage('gemini', gmodel, label, meta)
                    return out
                event = stream_opt.json_loads(r.read())
                text, finish = _inspect_event(event)
                if finish == 'MAX_TOKENS': raise TruncatedError('MAX_TOKENS')
                if not (event.get('candidates') or []) and not text.strip(): raise BlockedError('EMPTY_CANDIDATES')
                _set_usage('gemini', gmodel, label, event.get('usageMetadata'))
                return text
        except urllib.error.HTTPError as e:
            last_err = e
            if e.code in (401, 403, 429, 500, 502, 503, 504):
                imgapi.cool_gemini_key(label, 300 if e.code in (401, 403) else (60 if e.code == 429 else 20))
                if idx + 1 < len(keys):
                    continue
            raise
        except (StreamTransientError, TimeoutError, urllib.error.URLError) as e:
            last_err = e
            imgapi.cool_gemini_key(label, 20)
            if idx + 1 < len(keys):
                continue
            raise
    if last_err: raise last_err
    return None

def rjson(response):
    event=json.load(response)
    _inspect_event(event)
    return event['candidates'][0]['content']['parts']

def _reconcile_seconds(shots, total):
    got = sum(x['seconds'] for x in shots)
    diff = total - got
    if diff == 0:
        return True
    if not shots or abs(diff) > max(4, len(shots) * 2):
        return False
    step = 1 if diff > 0 else -1
    rem = abs(diff)
    for _ in range(rem):
        candidates = [x for x in reversed(shots) if 1 <= x['seconds'] + step <= 15]
        if not candidates:
            return False
        # Spread adjustments evenly across shots starting from the tail.
        target = min(candidates, key=lambda x: x['seconds']) if step > 0 else max(candidates, key=lambda x: x['seconds'])
        target['seconds'] += step
    return sum(x['seconds'] for x in shots) == total

ALLOWED_SECONDS = tuple(range(10, 121, 5))   # 10 s .. 2 min; every 5 s step is 10s/15s Flow segments (10a + 15b)

# Google Flow renders one segment per generation, 10 or 15 s. Omni 1.2 Flash @720p costs 3 credits/s for the first 10 s of a clip
# and 6 credits/s for seconds 11-15, so a 10 s segment is 30 credits and a 15 s one is 60: 10 s segments are the cheaper way to fill time.
def flow_credits(sec):
    return 3 * min(sec, 10) + 6 * max(sec - 10, 0)

def flow_split(total):
    """Cheapest split into 10/15 s segments: all 10 s, plus a single 15 s one when the total is an odd multiple of 5."""
    n15 = 1 if total % 10 else 0
    return [10] * ((total - 15 * n15) // 10) + [15] * n15

def _flow_fit(shots, total):
    """Last-resort repair of the model's lengths to 10/15 s each summing to total, keeping the 15 s for its longest shots."""
    extra = total - 10 * len(shots)
    if extra < 0 or extra % 5 or extra > 5 * len(shots):
        return False
    longest = sorted(range(len(shots)), key=lambda i: -shots[i]['seconds'])[:extra // 5]
    for i, x in enumerate(shots):
        x['seconds'] = 15 if i in longest else 10
    return True

FLOW_RULES = (
    '\n本片由 Google Flow 逐段生成，一段就是一次生成。每个镜头的秒数只能是整数 10 或 15，总和严格等于总秒数。'
    '默认每段 10 秒（积分最省，10 秒 30 积分、15 秒 60 积分）；只有某一镜确实需要更长的连续动作时才用 15 秒。参考时长就是成本最优的方案。'
    '\n若用户附带了参考图（首帧图或人物/主体参考图），必须严格还原参考图中人物的真实五官、年龄、发型、穿着配色与核心主体细节，绝不擅自换脸、改龄或换装，并把从参考图观察到的真实外貌与服装特征逐字写入每一段的提示词，保持全片极高一致性。'
    '\n无缝衔接是最高优先级：段与段之间绝不能出现硬切或跳变。不要使用 [CUT]，每一段都接续上一段。'
    '\n【导演级接缝工艺——必须逐条落实到中文分镜与英文时间线】：'
    '\n1. 外貌与环境锁死：每一段的提示词都必须完整重述同一批人物的外貌、年龄、发型、服装，以及同一场景、光线色温与镜头语言，用逐字一致的外观关键词，不能只写“他”“她”。'
    '\n2. 段末 1 秒低速稳态落点（防糊帧与形变）：除最后一段外，每段最后 0.8–1.0 秒必须进入清晰、低速的稳态锚点——运镜缓稳、主体面部与核心物体合焦且完整留在画内，严禁在段末 1 秒剧烈甩镜、快速穿画、大面积运动模糊、遮挡镜头、突然闪光、淡出或黑场，保证抽出的末帧锐利稳定。'
    '\n3. 末帧物理交接：上一段末尾明确写清末帧的景别、机位、人物朝向、手势落点与主光方向，动作自然保持在半途而不定格；下一段第一秒先精确承接上一段末帧的确切姿势、人物位置、机位与光线，再顺势继续同一动作，或通过缓推/缓拉/跟拍/前景自然掠过丝滑转入新景别。'
    '\n4. 台词段内闭环留白（防接缝截断）：严禁让一句完整台词或旁白横跨段尾接缝；每段台词必须在段末前约 1 秒（10 秒段约第 8.5–9 秒、15 秒段约第 13.5–14 秒）自然说完并留出约 1 秒呼吸与环境声空隙，下一段从第 0.3 秒起再自然开口。'
    '\n5. 声音跨段一致：保持同一环境声底噪与同一首配乐的配器、调性与节拍速度，不要在段首段尾重新起落或静音收尾。')


def _load_ref_parts(d, data=None, limit=4):
    root = data or d.get('_data')
    if not root: return []
    import imgapi, refs as refs_mod
    ids = [str(d['frame']).strip()[:32]] if d.get('frame') else []
    raw_refs = d.get('refs')
    if isinstance(raw_refs, str) and raw_refs.strip():
        try: raw_refs = json.loads(raw_refs)
        except Exception: raw_refs = []
    if isinstance(raw_refs, list):
        ids.extend(s for x in raw_refs if (s := str(x).strip()[:32]) and s not in ids)
    parts = []
    for rid in ids[:limit]:
        p = refs_mod.path(root, rid)
        if p and p.is_file():
            try:
                if p.stat().st_size <= 4 * 1024 * 1024:
                    _, mt, b64, _ = stream_opt.encode_file_cached(p, imgapi.mime(p))
                    parts.append({'inlineData': {'mimeType': mt, 'data': b64}})
            except OSError:
                pass
    return parts

def plan(d, keys, fail, emit=None, data=None):
    brief,total=d.get('prompt'),d.get('seconds')
    if not isinstance(brief,str) or not 1<=len(brief.strip())<=8000 or type(total) is not int or total not in ALLOWED_SECONDS:
        fail(400,'请输入创意，并选择 10 至 120 秒（5 秒一档）。')
    flow=d.get('renderer')=='flow'
    n=(total+14)//15
    suggested=flow_split(total) if flow else [total//n+(i<total%n) for i in range(n)]
    instructions=(
        '你是 H3 视频导演，用户只提供创意与总秒数。你必须选择镜头走向、渲染模式、每个镜头的秒数和可执行的中文分镜脚本。'
        '只输出一个 JSON 字符串数组。第一项为 continuous/story/dialogue/mood 四者之一。第二项为“hd|英文短主题名”或“fast|英文短主题名”'
        '（竖线后用 2–3 个简短小写英文词连字符概括核心主题作下载文件名，24字符内，如 hd|tea-pour），'
        '默认选 hd 高清成片，适合复杂动作或细节；fast 用于草样或明确追求速度。随后每项形如“15|镜头提示词”，'
        '竖线前为整数秒。1 到 12 段，每段 1–15 秒，总和严格等于总秒数。可采用参考时长，也可以按叙事节奏自行规划。'
        '只有当镜头切换到新场景、新时间点、新机位角度或空镜/反应镜头（不需要严格接续上一镜最后一帧像素）时，在镜头提示词开头标 [CUT]（多镜短片合理使用 [CUT] 可让多张 GPU 并行加速）；同一人物连续动作、同一机位一镜到底或 continuous 路线不要标。'
        '分镜脚本不要限制字数，请尽可能丰富、详尽地展开和不断增补细节：充分描写景别与运镜轨迹、人物神态与肢体微动作演进、前中后景空间调度、光影色温与材质细节、环境声效层次以及自然完整的对白语气，保持人物与时空连贯，并完整保留用户指定内容。'
    )
    context,skill_sources=h3_guidance.guidance(brief)
    static_ctx,sep,dyn_ctx=context.partition('\n可能相关的专项原文（不适用时忽略）：\n')
    instructions+='\n'+static_ctx+(
        '\n以上只作写作参考。最终交付仍为扁平 JSON 字符串数组，前两项不变，后续每项格式改为：'
        '秒数|中文分镜|||英文画面时间线|||英文场内声景|||英文画外配乐。每项必须有四个非空内容字段；无配乐填 N/A。'
        '英文画面时间线写完整可见动作和说话人，包含原语言的逐字台词、歌词或可见文字；'
        '不要把中文台词或招牌翻成英文。不要输出字段标签、引用编号、<Picture 1> 等图片占位标签或工具指令，对齐句与编号由实际运行模式自动添加。'
        '每个片段从本地 0 秒开始，后续连续片段从上一段末帧的确切姿势、人物位置和机位继续。'
        '同一首配乐跨段保持速度、乐器与节拍；无音乐/仅环境声要求优先。'
        '中文分镜与英文多模态描述均不限制字数和词数，请按叙事与画面张力充分展开、持续增补丰富细节，保留画幅、声音与人物约束。')
    if flow:instructions+=FLOW_RULES
    payload={'创意':brief,'总秒数':total,'参考时长':suggested}
    req_aspect=str(d.get('aspect') or 'landscape').strip().lower()
    if req_aspect=='portrait':
        payload['画幅要求']='用户指定 9:16 竖屏，请按手机竖屏构图、主体居中与纵向空间层次设计分镜。'
    elif req_aspect=='auto':
        payload['画幅要求']='用户未强制指定画幅，请由导演根据题材与观看场景判定横屏（landscape，16:9）或竖屏（portrait，9:16），并在第二项末尾附加 |landscape 或 |portrait（如 hd|tea-pour|portrait）：适合手机竖屏刷看/单人特写/小红书抖音短片选 portrait，适合横向宽银幕叙事/空间纵深/多主体调度选 landscape。'
    else:
        payload['画幅要求']='用户指定 16:9 横屏，请按宽画幅横向构图与运镜调度设计分镜。'
    if d.get('audio_mode')=='no_vo':
        payload['声音要求']='【无台词版（严格执行）】严禁在视频中生成旁白朗读、口播台词或人物开口对白（人物保持闭口）；仅保留真实物理环境拟音（Foley）与克制自然氛围声，便于后期统一配 TTS。'
    if d.get('avoid'):
        payload['同创意焕新要求']='用户点击重试希望用同一核心创意生成全新一版。请在忠实保留用户主体与核心设定前提下，更换全新的构图视角、运镜切入点、场景调度与提示词细节，避免复刻此前版本。'
        payload['此前已生成版本摘要']=d['avoid']
    ref_parts = _load_ref_parts(d, data)
    if ref_parts:
        mode_note = '首帧图（第一段第 0 秒须直接从参考图当前姿态与光线起动）' if d.get('frame') else '人物/主体参考图（全片严格保持图中同一人物真实五官、脸型、年龄、发型与核心服饰，可按剧情展开新动作与镜头）'
        payload['参考图人物与主体绝对锁定'] = f'已附带 {len(ref_parts)} 张参考图，用途：{mode_note}。【最高优先级】必须仔细观察附图真实画面：精确记录人物年龄段、五官轮廓、发型、服装款式颜色及核心道具，逐字写入每段中英文分镜提示词并在段首强调“严格保持参考图中同一人物面部五官、年龄、发型与穿着高度一致”；严禁篡改附图人物年龄、服装或发型。'
    base_parts=[*ref_parts]
    if sep and dyn_ctx.strip():
        base_parts.append({'text':(sep+dyn_ctx).strip()})
    base_parts.append({'text':json.dumps(payload,ensure_ascii=False)})
    gen_cfg={'responseMimeType':'application/json','responseSchema':{'type':'ARRAY','items':{'type':'STRING'},'minItems':3,'maxItems':14},'thinkingConfig':{'thinkingLevel':'MEDIUM'},'maxOutputTokens':16384}
    if d.get('avoid'):gen_cfg['temperature']=0.95
    body={'systemInstruction':{'parts':[{'text':instructions}]},'contents':[{'role':'user','parts':list(base_parts)}],
          'generationConfig':gen_cfg}
    def partial(parts):
        shots=[]
        for line in parts[2:14]:
            s_line=re.sub(r'^\[cut\]\s*','',line.strip(),count=1,flags=re.I)
            sec,sep,txt=s_line.partition('|')
            m_sec=re.fullmatch(r'([0-9]{1,2})(?:\.0+)?\s*(?:s|sec|seconds?|秒)?',sec.strip(),re.I) if sep else None
            if m_sec and 1<=int(m_sec.group(1))<=15 and txt.strip():
                shots.append(re.sub(r'^\[cut\]\s*','',txt.split('|||',1)[0],count=1,flags=re.I).strip().rstrip('|'))
        if shots and emit:emit(shots)
    proj=_resolve_project(keys)
    endpoint=f'https://aiplatform.googleapis.com/v1/projects/{proj}/locations/global/publishers/google/models/{MODEL}:generateContent' if proj!=PROJECT else URL
    import imgapi as _imgapi
    prefer_gemini = len(_imgapi.sticky_gemini_keys()) >= 2
    if not _gate.acquire(timeout=90 if d.get('id') else 2):fail(429,'正在编写另一份分镜，请稍后重试。')
    chunk_cb = _make_array_chunk_cb(partial) if emit else None
    try:
        for attempt in range(2):
            raw=''
            try:
                if prefer_gemini:
                    try:
                        _reset_chunk_cb(chunk_cb)
                        raw=_call_gemini_text(body,model_name=MODEL,thinking_level='MEDIUM',on_chunk=chunk_cb) or ''
                    except (urllib.error.HTTPError,StreamTransientError,TimeoutError,urllib.error.URLError):
                        raw=''
                for retry in range(3):
                    if raw:break
                    try:
                        _reset_chunk_cb(chunk_cb)
                        raw=generate(endpoint,keys/'vertex-api-key',body,partial if emit else None)
                        break
                    except urllib.error.HTTPError as e:
                        detail=''
                        try:detail=e.read(4096).decode('utf-8','ignore')
                        except OSError:pass
                        if e.code==400 and re.search(r'safety|prohibited|blocked|policy|recitation',detail,re.I):
                            raise BlockedError('HTTP_400_SAFETY')
                        if e.code in (401,403,429):
                            _cool_vertex(MODEL, 60)
                            try:
                                _reset_chunk_cb(chunk_cb)
                                fb=_call_vertex_fallbacks(keys,body,preferred_model=MODEL,thinking_level='MEDIUM',on_chunk=chunk_cb)
                                if fb is not None:raw=fb;break
                            except Exception:pass
                        if e.code in (429,500,502,503,504) and retry<2:
                            wait=e.headers.get('Retry-After','') if e.headers else ''
                            delay=min(30,int(wait)) if wait.isdigit() else (4,12)[retry]
                            time.sleep(max(1,delay));continue
                        if e.code in (401,403,429,500,502,503,504):
                            try:
                                _reset_chunk_cb(chunk_cb)
                                fb=_call_vertex_fallbacks(keys,body,preferred_model=MODEL,thinking_level='MEDIUM',on_chunk=chunk_cb)
                                if fb is not None:raw=fb;break
                            except Exception:pass
                        fail(503,f'Hydrogen 请求未成功（{e.code}），请稍后重试。')
                    except StreamTransientError as e:
                        if e.code in (429,500,502,503,504) and retry<2:
                            time.sleep((3,8)[retry]);continue
                        if e.code in (429,500,502,503,504):
                            try:
                                _reset_chunk_cb(chunk_cb)
                                fb=_call_vertex_fallbacks(keys,body,preferred_model=MODEL,thinking_level='MEDIUM',on_chunk=chunk_cb)
                                if fb is not None:raw=fb;break
                            except Exception:pass
                        fail(503,'Hydrogen 输出流中断，请稍后重试。')
                    except (TimeoutError,urllib.error.URLError):
                        if retry<1:time.sleep(2);continue
                        fail(504,'Hydrogen 暂时未响应，请重试。')
                arr=json.loads(raw)
                if not isinstance(arr,list):raise ValueError('返回结果不是数组')
                if not arr:
                    if attempt:fail(422,SAFETY_MSG)
                    raise ValueError('返回了空数组')
                if len(arr)<3 or len(arr)>14:
                    if not any('|||' in str(x) for x in arr) and REFUSAL_RE.search(raw):
                        raise BlockedError('MODEL_REFUSAL')
                    raise ValueError(f'数组长度异常（需 3–14 项，实际 {len(arr)} 项）')
                route=str(arr[0]).strip().lower()
                meta_parts=str(arr[1]).split('|')
                raw_qual=meta_parts[0]
                raw_slug=meta_parts[1] if len(meta_parts)>1 else ''
                raw_aspect=meta_parts[2].strip().lower() if len(meta_parts)>2 else ''
                qual=raw_qual.strip().lower()
                if qual=='standard':qual='hd'
                if route not in ROUTES or qual not in ('hd','fast'):
                    if not any('|||' in str(x) for x in arr[2:]) and REFUSAL_RE.search(raw):
                        raise BlockedError('MODEL_REFUSAL')
                    raise ValueError('前两项须为路线（continuous/story/dialogue/mood）与画质（hd/fast）')
                shots=[]
                for entry in arr[2:]:
                    if not isinstance(entry,str) or ('|||' not in entry and REFUSAL_RE.search(entry)):
                        if REFUSAL_RE.search(str(entry)):raise BlockedError('MODEL_REFUSAL')
                    shot=h3_guidance.unpack(entry,len(shots),route,allow_cut=not flow)
                    shot['prompt_guides']=skill_sources
                    shots.append(shot)
                got_total=sum(x['seconds'] for x in shots)
                if flow:
                    if (got_total!=total or any(x['seconds'] not in (10,15) for x in shots)) and not (attempt and _flow_fit(shots,total)):
                        raise ValueError(f'每镜只能 10 或 15 秒且总和严格等于 {total} 秒（实际 {[x["seconds"] for x in shots]}）')
                elif got_total!=total and not (attempt and _reconcile_seconds(shots,total)):
                    raise ValueError(f'各镜秒数之和为 {got_total} 秒，须严格等于 {total} 秒')
                if flow:   # reference images ride along with the shots they apply to (the worker decides i2v / r2v per shot)
                    if d.get('frame'):shots[0]['frame']=d['frame']
                    for x in shots:
                        if d.get('refs'):x['refs']=json.loads(d['refs']) if isinstance(d['refs'],str) else list(d['refs'])
                slug=media.sanitize_slug(raw_slug)
                chosen_aspect=raw_aspect if raw_aspect in ('landscape','portrait') else ''
                if not chosen_aspect and req_aspect=='auto':
                    hint_txt=f"{brief} {shots[0].get('prompt','') if shots else ''}"
                    chosen_aspect='portrait' if re.search(r'9:16|竖屏|竖版|抖音|小红书|手机竖屏|portrait',hint_txt,re.I) else 'landscape'
                return {'model':MODEL,'route':route,'quality':qual,'shots':shots,**({'slug':slug} if slug else {}),**({'aspect':chosen_aspect} if chosen_aspect else {})}
            except BlockedError as e:
                print(f'director blocked model={MODEL} reason={e.reason}',flush=True)
                fail(422,SAFETY_MSG)
            except TruncatedError:
                if attempt:fail(502,'Hydrogen 分镜内容过长被截断，没有提交到 GPU；请重试。')
                body['generationConfig']['maxOutputTokens']=min(65536,int(body['generationConfig']['maxOutputTokens']*1.6))
                body['contents'][0]['parts']=base_parts+[{'text':f'上次输出未闭合（MAX_TOKENS）。请保持丰富细节并完整闭合 JSON 数组，严格使用参考时长 {suggested}。'}]
            except (KeyError,TypeError,IndexError,AttributeError,ValueError) as e:
                reason= 'JSON 解析失败' if isinstance(e,json.JSONDecodeError) else (str(e) or '格式不符')
                if attempt:fail(502,f'Hydrogen 的镜头安排未通过校验（{reason}），没有提交到 GPU；请重试或微调描述。')
                body['contents'][0]['parts']=base_parts+[{'text':f'上次输出未通过校验：{reason}。每段严格用 秒数|中文分镜|||英文画面|||英文场内声|||英文配乐（无配乐填 N/A，不写引用编号或 <Picture 1> 标签）；请直接使用参考时长 {suggested}（总和 {total} 秒），并确保前两项为有效路线与 hd/fast。'}]
    finally:_gate.release()


_close_partial_json = stream_opt.close_partial_json


def _normalize_inspire_snapshot(obj):
    if not isinstance(obj, dict):
        return None
    dirs = []
    if isinstance(obj.get('directions'), list):
        for item in obj['directions'][:4]:
            if not isinstance(item, dict):
                continue
            row = {}
            for k in ('tag', 'title', 'slug', 'why_unexpected', 'visual_metaphor', 'hook_line', 'image_prompt', 'video_prompt'):
                v = item.get(k)
                if isinstance(v, str) and v.strip():
                    row[k] = v.strip()
            sec = item.get('recommended_seconds')
            if type(sec) is int and sec in (10, 15):
                row['recommended_seconds'] = sec
            if row:
                dirs.append(row)
    snap = {}
    for k in ('topic_title', 'diagnosis', 'style_anchor'):
        v = obj.get(k)
        if isinstance(v, str) and v.strip():
            snap[k] = v.strip()
    if dirs:
        snap['directions'] = dirs
    return snap or None


def _partial_inspire_snapshot(raw):
    return _normalize_inspire_snapshot(_close_partial_json(raw))


def _call_text_model(keys, body, on_raw=None, on_thought=None, on_chunk=None):
    """Prefer multi-key Gemini Developer API pool (>=2 keys) for Gemini 4 Neon, falling back to Vertex and single-key order."""
    import imgapi
    key_path = Path(keys) / 'vertex-api-key'
    proj = _resolve_project(keys)
    gkeys = imgapi.sticky_gemini_keys()
    has_gkeys = bool(gkeys)
    # When a multi-key Gemini API pool is configured, hit Gemini 4 Neon directly on the pool first
    # to avoid Vertex 429/timeout cold stalls, keeping Vertex as automatic fallback.
    if len(gkeys) >= 2:
        try:
            _reset_chunk_cb(on_chunk)
            direct = _call_gemini_text(body, on_raw, on_thought, model_name=INSPIRE_MODEL, thinking_level=INSPIRE_THINKING, on_chunk=on_chunk)
            if direct is not None:
                return direct
        except (urllib.error.HTTPError, StreamTransientError, TimeoutError, urllib.error.URLError):
            pass
    if key_path.is_file() and proj and proj != DEFAULT_PROJECT:
        if _vertex_cooled(INSPIRE_MODEL) and has_gkeys:
            _reset_chunk_cb(on_chunk)
            fb = _call_vertex_fallbacks(keys, body, on_raw, on_thought, preferred_model=INSPIRE_MODEL, thinking_level=INSPIRE_THINKING, on_chunk=on_chunk)
            if fb is not None:
                return fb
        try:
            _reset_chunk_cb(on_chunk)
            return _call_vertex_model(proj, key_path, INSPIRE_MODEL, body, on_raw, on_thought, with_thinking=True, thinking_level=INSPIRE_THINKING, stream_timeout=18 if has_gkeys else 60, on_chunk=on_chunk)
        except urllib.error.HTTPError as e:
            if e.code == 429:
                _cool_vertex(INSPIRE_MODEL, 180)
            if e.code in (401, 403, 429, 500, 502, 503, 504):
                _reset_chunk_cb(on_chunk)
                fb = _call_vertex_fallbacks(keys, body, on_raw, on_thought, preferred_model=INSPIRE_MODEL, thinking_level=INSPIRE_THINKING, on_chunk=on_chunk)
                if fb is not None:
                    return fb
            raise
        except StreamTransientError as e:
            if e.code in (429, 500, 502, 503, 504):
                _cool_vertex(INSPIRE_MODEL, 180 if e.code == 429 else 45)
                _reset_chunk_cb(on_chunk)
                fb = _call_vertex_fallbacks(keys, body, on_raw, on_thought, preferred_model=INSPIRE_MODEL, thinking_level=INSPIRE_THINKING, on_chunk=on_chunk)
                if fb is not None:
                    return fb
            raise
        except (TimeoutError, urllib.error.URLError):
            _cool_vertex(INSPIRE_MODEL, 180)
            _reset_chunk_cb(on_chunk)
            fb = _call_vertex_fallbacks(keys, body, on_raw, on_thought, preferred_model=INSPIRE_MODEL, thinking_level=INSPIRE_THINKING, on_chunk=on_chunk)
            if fb is not None:
                return fb
            raise
    fb = None
    try:
        _reset_chunk_cb(on_chunk)
        fb = _call_gemini_text(body, on_raw, on_thought, model_name=INSPIRE_MODEL, thinking_level=INSPIRE_THINKING, on_chunk=on_chunk)
    except (urllib.error.HTTPError, StreamTransientError, TimeoutError, urllib.error.URLError):
        _reset_chunk_cb(on_chunk)
        fb = _call_gemini_text(body, on_raw, on_thought, on_chunk=on_chunk)
    if fb is None:
        raise FileNotFoundError('未配置 Vertex 或 Gemini API 密钥，无法使用 AI 灵感扩写')
    return fb


def has_text_key(keys=None):
    if keys and _vertex_key_slots(keys):
        return True
    try:
        import imgapi
        return bool(imgapi.rotated_gemini_keys())
    except Exception:
        return False


def make_english_slug(brief, keys=None):
    """Turn a brief into a short 2-3 word lowercase English filename slug; returns '' on failure."""
    text = str(brief or '').strip()[:500]
    if not text or not has_text_key(keys):
        return ''
    body = {
        'systemInstruction': {'parts': [{'text':
            'Output only a short 2-3 word lowercase English hyphenated filename slug (max 24 chars, a-z and hyphens only, e.g. tea-pour) '
            'capturing the core visual subject of the user brief. No quotes, no file extension, no explanation.'}]},
        'contents': [{'role': 'user', 'parts': [{'text': text}]}],
        'generationConfig': {'maxOutputTokens': 32, 'temperature': 0.2},
    }
    try:
        raw = ''
        for slot in (_vertex_key_slots(keys) if keys else ()):
            for loc, fb_model, _ in VERTEX_FALLBACKS:
                try:
                    host = 'aiplatform.googleapis.com' if loc == 'global' else f'{loc}-aiplatform.googleapis.com'
                    url = f"https://{host}/v1/projects/{slot['project']}/locations/{loc}/publishers/google/models/{fb_model}:generateContent"
                    req = urllib.request.Request(
                        url,
                        data=json.dumps(body).encode(),
                        headers={'Content-Type': 'application/json', 'X-goog-api-key': slot['api_key_path'].read_text().strip()},
                    )
                    with urllib.request.urlopen(req, timeout=12) as r:
                        ev = json.load(r)
                        raw, _ = _inspect_event(ev)
                        if raw:
                            _set_usage('vertex', fb_model, slot['label'], ev.get('usageMetadata'))
                    if raw:
                        break
                except Exception:
                    continue
            if raw:
                break
        if not raw:
            import imgapi
            gkeys = imgapi.rotated_gemini_keys()
            gmodel = os.environ.get('H3_INSPIRE_MODEL', 'gemini-3.8-flash')
            url = f'{imgapi.GEMINI_BASE}/models/{gmodel}:generateContent'
            payload = json.dumps(body).encode()
            for label, gkey in gkeys[:3]:
                try:
                    req = urllib.request.Request(url, data=payload, headers={'Content-Type': 'application/json', 'x-goog-api-key': gkey})
                    with urllib.request.urlopen(req, timeout=12) as r:
                        ev = json.load(r)
                        raw, _ = _inspect_event(ev)
                        if raw:
                            _set_usage('gemini', gmodel, label, ev.get('usageMetadata'))
                    if raw:
                        break
                except Exception:
                    continue
        first_line = str(raw or '').strip().splitlines()[0] if str(raw or '').strip() else ''
        return media.sanitize_slug(first_line)
    except Exception:
        return ''


_INSPIRE_PLAYBOOK_PATH = Path(__file__).resolve().parent / 'inspire_playbook.txt'
_INSPIRE_PLAYBOOK_CACHE = None

def _inspire_playbook():
    global _INSPIRE_PLAYBOOK_CACHE
    if _INSPIRE_PLAYBOOK_CACHE is None:
        try:
            _INSPIRE_PLAYBOOK_CACHE = _INSPIRE_PLAYBOOK_PATH.read_text(encoding='utf-8').strip()
        except OSError:
            _INSPIRE_PLAYBOOK_CACHE = ''
    return _INSPIRE_PLAYBOOK_CACHE

_INSPIRE_BASE_INSTRUCTIONS = (
    '你是顶级商业广告与视觉导演工作室的创意总监。客户会给你一段模糊的商业需求/主题，以及可选的产品图或视觉参考图。'
    '你的目标不是写平铺直叙的流水账，而是帮工作室在比稿阶段快速找到「意想不到（unexpected）、有反差钩子、甲方一眼想点开看」的破局方向。'
    '请仔细观察文字需求和附图里的产品形态、色彩、材质、场景线索（如有附图，务必把画面里看得见的视觉特征融入创意和提示词，绝不胡编图中没有的品牌文字或数据）。'
    '请输出严格 JSON 对象，包含：'
    'topic_title（16字以内的项目短标题）、'
    'diagnosis（一句话犀利避坑诊断：常规拍法容易陷入什么俗套，本案真正的破局切口是什么）、'
    'style_anchor（一句全片统一的视觉质感与声音基调，如画幅、光影、色温、材质、节奏与禁忌项，供后续生图和生片统一画风）、'
    'directions（数组，按用户输入中的方向数量要求输出 3 个彼此拉开明显差异的破局方向）。'
    '每个方向包含字段：'
    'tag（4字以内的切口标签，如「反差切口」「视觉隐喻」「情绪钩子」「微距物证」「跨界叙事」）、'
    'title（让人停下来看的短片标题/核心钩子，18字以内）、'
    'slug（2-3个简短小写英文词用连字符拼接的下载文件名提示，24字符内，仅含 a-z 和连字符，如 tea-pour）、'
    'why_unexpected（1-2句犀利说明：为什么这个角度反常规、能打动甲方和观众）、'
    'visual_metaphor（最抓人的核心标志性画面设想，具体到主体、材质、光线与构图）、'
    'hook_line（开场前5秒可直接念给甲方听的抓人旁白或金句）、'
    'recommended_seconds（推荐样片秒数，整数 10 或 15）。'
    '严格遵循用户输入中指定的「输出语言」要求；只输出合法 JSON 对象，不要 Markdown 代码块。'
)


def inspire(d, keys, fail, data=None, emit=None):
    """Multimodal creative exploration & infinite branching for commercial video studios.

    Accepts topic brief text + optional uploaded product/reference images (refs) + optional parent_angle & steer
    to generate a strategic diagnosis and 3-4 unexpected, actionable creative directions ready for image/video pre-vis.
    """
    import imgapi
    import refs as refs_mod

    brief = str(d.get('brief') or d.get('idea') or '').strip()[:8000]
    style = str(d.get('style') or '').strip()[:1500]
    steer = str(d.get('steer') or '').strip()[:1000]
    lang = 'en' if str(d.get('lang') or '').strip().lower().startswith('en') else 'zh'
    parent = d.get('parent_angle') if isinstance(d.get('parent_angle'), dict) else None
    existing = [str(x).strip()[:80] for x in (d.get('existing_titles') or [])[:24] if str(x).strip()]
    ref_ids = [str(x).strip()[:32] for x in (d.get('refs') or [])[:4] if str(x).strip()]
    if not brief and not parent and not ref_ids:
        fail(400, 'Enter a brief, topic, or reference image first.' if lang == 'en' else '先输入客户需求、主题文字或上传参考图，再开始发散创意方向。')

    image_parts = []
    if data and ref_ids:
        for rid in ref_ids:
            p = refs_mod.path(data, rid)
            if p and p.is_file():
                try:
                    if p.stat().st_size <= 4 * 1024 * 1024:
                        _, mt, b64, _ = stream_opt.encode_file_cached(p, imgapi.mime(p))
                        image_parts.append({'inlineData': {'mimeType': mt, 'data': b64}})
                except OSError:
                    pass
    if not brief and not parent and not image_parts:
        fail(400, '参考图无效或已过期，请重新上传参考图或输入文字需求。')

    is_branch = bool(parent)
    count_hint = '3 个更深入、风格各异的子方向' if is_branch else '3 个彼此拉开明显差异的破局创意方向'
    playbook = _inspire_playbook()
    instructions = _INSPIRE_BASE_INSTRUCTIONS + ('\n\n' + playbook if playbook else '')
    # Keep unchanging topic context (brief, style, refs, parent) first in contents and variable steer/exclusions last to maximize implicit prefix caching across branches.
    topic_ctx = {'项目原始需求': brief or '(基于附图与父方向继续延展)'}
    req_aspect = str(d.get('aspect') or 'auto').strip().lower()
    if req_aspect == 'portrait':
        topic_ctx['画幅策略'] = '用户锁定竖屏（9:16 视频 / 3:4 概念图）：所有方向按手机大长屏竖构图设计，style_anchor 开头明确写明 9:16 竖屏。'
    elif req_aspect == 'landscape':
        topic_ctx['画幅策略'] = '用户锁定横屏（16:9 视频 / 4:3 概念图）：所有方向按宽画幅横向叙事构图设计，style_anchor 开头明确写明 16:9 横屏。'
    elif req_aspect == 'square':
        topic_ctx['画幅策略'] = '用户锁定 1:1 方幅构图（概念图）：style_anchor 开头明确写明 1:1 方幅。'
    else:
        topic_ctx['画幅策略'] = '未强制指定画幅，由导演按产品形态与投放场景自主判定：若偏手机竖屏刷看（小红书/抖音/美妆饮品单品特写/竖版短剧/单人出镜）请主动选 9:16 竖屏；若偏横向宽银幕叙事/空间纵深/风景建筑/多主体调度请选 16:9 横屏。不要无脑默认 16:9，务必在 style_anchor 开头明确写清 9:16 或 16:9。'
    if style:
        topic_ctx['已有视觉基调'] = style
    if image_parts:
        topic_ctx['附图说明'] = f'已附带 {len(image_parts)} 张产品图/视觉参考图，请结合画面细节思考破局角度。'
    req_tail = {
        '方向数量要求': count_hint,
        '输出语言': (
            'English — write all JSON text values (topic_title, diagnosis, style_anchor, tag, title, why_unexpected, visual_metaphor, hook_line) in concise, idiomatic commercial advertising English; keep tag within 2-3 words and title within 8 words.'
            if lang == 'en' else '简体中文'
        ),
    }
    if parent:
        topic_ctx['正在延展的父方向'] = {
            'title': str(parent.get('title') or '')[:120],
            'why_unexpected': str(parent.get('why_unexpected') or '')[:400],
            'visual_metaphor': str(parent.get('visual_metaphor') or '')[:500],
            'hook_line': str(parent.get('hook_line') or '')[:300],
        }
        req_tail['延展要求'] = steer or '顺着这个方向继续往深处挖出 3 个更意想不到、更有视觉张力、彼此差异明显的细分演绎方向。'
    elif steer:
        req_tail['额外要求'] = steer
    if existing:
        req_tail['避免重复的已有方向标题'] = existing
    user_parts = [*image_parts, {'text': json.dumps(topic_ctx, ensure_ascii=False)}, {'text': json.dumps(req_tail, ensure_ascii=False)}]

    schema = {
        'type': 'OBJECT',
        'properties': {
            'topic_title': {'type': 'STRING'},
            'diagnosis': {'type': 'STRING'},
            'style_anchor': {'type': 'STRING'},
            'directions': {
                'type': 'ARRAY',
                'minItems': 2,
                'maxItems': 3,
                'items': {
                    'type': 'OBJECT',
                    'properties': {
                        'tag': {'type': 'STRING'},
                        'title': {'type': 'STRING'},
                        'slug': {'type': 'STRING'},
                        'why_unexpected': {'type': 'STRING'},
                        'visual_metaphor': {'type': 'STRING'},
                        'hook_line': {'type': 'STRING'},
                        'recommended_seconds': {'type': 'INTEGER'},
                    },
                    'required': ['tag', 'title', 'slug', 'why_unexpected', 'visual_metaphor', 'hook_line', 'recommended_seconds'],
                },
            },
        },
        'required': ['topic_title', 'diagnosis', 'style_anchor', 'directions'],
    }
    body = {
        'systemInstruction': {'parts': [{'text': instructions}]},
        'contents': [{'role': 'user', 'parts': user_parts}],
        'generationConfig': {
            'responseMimeType': 'application/json',
            'responseSchema': schema,
            'maxOutputTokens': 16384,
            'temperature': 0.9,
        },
    }
    try:
        raw = ''
        last_snap = None
        last_emit = 0.0
        thought_sent = False
        thought_pending = []
        last_thought_emit = -1.0
        if emit:
            emit({'type': 'status', 'stage': 'thinking', 'message': 'Analyzing brief and crafting fresh angles…' if lang == 'en' else '正在分析需求并构思破局切口…'})
        def flush_thought():
            nonlocal last_thought_emit
            if emit and thought_pending:
                delta = ''.join(thought_pending)
                thought_pending.clear()
                last_thought_emit = time.monotonic()
                emit({'type': 'thought', 'delta': delta})
        def on_thought(chunk=''):
            nonlocal thought_sent
            if not emit:
                return
            if not thought_sent:
                thought_sent = True
                emit({'type': 'status', 'stage': 'thinking', 'message': 'Director is reasoning through unconventional angles…' if lang == 'en' else '导演正在深度推演破局切口…'})
            if chunk:
                thought_pending.append(chunk)
                now_m = time.monotonic()
                if last_thought_emit < 0 or now_m - last_thought_emit >= 0.12 or sum(len(x) for x in thought_pending) >= 120:
                    flush_thought()
        parser = stream_opt.IncrementalCardJsonParser(min_delta_bytes=256, growth_ratio=0.05, small_limit=1024, min_interval_sec=0.12)
        def _reset_inspire_parser():
            nonlocal last_snap, last_emit
            parser.reset(); last_snap = None; last_emit = 0.0; thought_pending.clear()
        def on_chunk(chunk):
            nonlocal last_snap, last_emit
            if thought_pending:
                flush_thought()
            parser.feed(chunk)
            now_m = time.monotonic()
            if last_snap is not None and now_m - last_emit < 0.12:
                return
            snap = _normalize_inspire_snapshot(parser.snapshot())
            if snap and snap != last_snap:
                last_snap = snap
                last_emit = now_m
                emit({'type': 'partial', 'data': snap})
        on_chunk.reset = _reset_inspire_parser
        for retry in range(3):
            if emit:
                _reset_inspire_parser()
                if retry > 0:
                    thought_sent = False; last_thought_emit = -1.0
                    emit({'type': 'thought', 'reset': True})
            try:
                raw = _call_text_model(keys, body, None, on_thought, on_chunk=on_chunk) if emit else _call_text_model(keys, body)
                flush_thought()
                break
            except urllib.error.HTTPError as e:
                detail = ''
                try: detail = e.read(2048).decode('utf-8', 'ignore')
                except OSError: pass
                if e.code == 400 and re.search(r'safety|prohibited|blocked|policy|recitation', detail, re.I):
                    raise BlockedError('HTTP_400_SAFETY')
                if e.code in (429, 500, 502, 503, 504) and retry < 2:
                    if emit:
                        emit({'type': 'status', 'stage': 'retry', 'message': '上游并发较高，正在自动重试…'})
                    time.sleep((1.5, 3.5)[retry]); continue
                print(f'inspire failed http={e.code}', flush=True)
                fail(503, f'AI 创意发散请求未成功（{e.code}），请稍后重试。')
            except StreamTransientError as e:
                if e.code in (429, 500, 502, 503, 504) and retry < 2:
                    if emit:
                        emit({'type': 'status', 'stage': 'retry', 'message': '输出流波动，正在自动重试…'})
                    time.sleep((1.5, 3.0)[retry]); continue
                fail(503, 'AI 创意发散输出中断，请稍后重试。')
        obj = json.loads(raw)
        if not isinstance(obj, dict) or not isinstance(obj.get('directions'), list) or not obj['directions']:
            raise ValueError('invalid explore schema')
        directions = []
        for item in obj['directions'][:4]:
            if not isinstance(item, dict):
                continue
            title = str(item.get('title') or '').strip()[:80]
            vis = str(item.get('visual_metaphor') or '').strip()[:1500]
            img_p = str(item.get('image_prompt') or '').strip()[:3000]
            vid_p = str(item.get('video_prompt') or '').strip()[:3000]
            if not title or not (vis or img_p):
                continue
            sec = item.get('recommended_seconds')
            sec = sec if type(sec) is int and sec in (10, 15) else 15
            directions.append({
                'tag': str(item.get('tag') or ('Angle' if lang == 'en' else '破局角度')).strip()[:20],
                'title': title,
                'slug': media.sanitize_slug(str(item.get('slug') or '')),
                'why_unexpected': str(item.get('why_unexpected') or '').strip()[:600],
                'visual_metaphor': vis or img_p[:300],
                'hook_line': str(item.get('hook_line') or '').strip()[:400],
                'recommended_seconds': sec,
                'image_prompt': img_p,
                'video_prompt': vid_p,
            })
        if not directions:
            raise ValueError('empty directions')
        return {
            'topic_title': str(obj.get('topic_title') or brief[:18] or ('New Topic' if lang == 'en' else '新创意主题')).strip()[:60],
            'diagnosis': str(obj.get('diagnosis') or '').strip()[:500],
            'style_anchor': str(obj.get('style_anchor') or style).strip()[:1200],
            'directions': directions,
        }
    except BlockedError:
        fail(422, SAFETY_MSG)
    except FileNotFoundError as e:
        fail(503, str(e))
    except urllib.error.HTTPError as e:
        fail(503, f'AI 创意发散请求未成功（{e.code}），请稍后重试。')
    except (TimeoutError, urllib.error.URLError):
        fail(504, 'AI 创意发散暂时未响应，请重试。')
    except (ValueError, KeyError, TypeError, TruncatedError):
        fail(502, 'AI 创意发散返回格式异常，请重试。')
