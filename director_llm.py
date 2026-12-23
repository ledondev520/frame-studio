"""LLM transport, Keep-Alive streaming SSE, cooldown tracking, TTFT hedging, and slug helpers for director."""
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
from pathlib import Path
import re
import threading
import time
import urllib.error
import urllib.request

import http_pool
import media
import stream_opt

DEFAULT_MODEL = 'gemini-4-hydrogen'
DEFAULT_INSPIRE_MODEL = 'gemini-4-neon'
DEFAULT_INSPIRE_THINKING = 'HIGH'
VERTEX_FALLBACKS = (
    ('global', 'gemini-3.8-flash', True),
    ('global', 'gemini-3.5-flash', False),
    ('global', 'gemini-3-flash-preview', False),
)
DEFAULT_PROJECT = 'YOUR_GOOGLE_CLOUD_PROJECT'

BLOCKED_REASONS = frozenset({'SAFETY', 'PROHIBITED_CONTENT', 'BLOCKLIST', 'SPII', 'IMAGE_SAFETY', 'RECITATION'})
REFUSAL_RE = re.compile(
    r'无法(?:为您)?(?:生成|完成|提供|创作|满足|编写)|不能(?:为您)?(?:生成|提供|创作|编写)|违反.*(?:安全|内容|政策|准则)'
    r'|(?:cannot|can\'t|unable to)\s+(?:generate|create|fulfill|assist|produce|write)|violat(?:es?|ing)\s+(?:safety|content|policy)',
    re.I,
)
SAFETY_MSG = '创意触发了模型安全策略限制（如露骨或敏感动作描写），未生成分镜，没有提交到 GPU；请调整措辞后重试。'

_usage_tls = threading.local()
_vertex_cool_lock = threading.Lock()
_vertex_cool = {}
_key_cache_lock = threading.Lock()
_key_cache = {}

_PLAN_HEDGER = stream_opt.TTFTAdaptiveHedger(
    window_size=128, cold_start_sec=4.0, min_delay_sec=1.5, max_delay_sec=12.0,
    percentile=0.92, budget_ratio=0.15, bucket_cap=3.0, initial_tokens=1.0, cb_cooldown_sec=30.0,
)


class BlockedError(Exception):
    def __init__(self, reason='SAFETY'):
        super().__init__(reason)
        self.reason = str(reason or 'SAFETY')


class TruncatedError(Exception):
    pass


class StreamTransientError(Exception):
    def __init__(self, code=503, detail='upstream stream failed'):
        super().__init__(detail)
        self.code = int(code or 503)


def read_key_cached(key_path):
    """Read an API key file with (path, mtime_ns, size) caching to avoid per-request disk I/O."""
    p = Path(key_path)
    st = p.stat()
    ck = str(p)
    sig = (st.st_mtime_ns, st.st_size)
    with _key_cache_lock:
        hit = _key_cache.get(ck)
        if hit and hit[0] == sig:
            return hit[1]
    val = p.read_text().strip()
    with _key_cache_lock:
        if len(_key_cache) >= 64:
            _key_cache.clear()
        _key_cache[ck] = (sig, val)
    return val


def resolve_project(keys=None, current_project=DEFAULT_PROJECT):
    for v in (os.environ.get('H3_GCP_PROJECT'), os.environ.get('GOOGLE_CLOUD_PROJECT')):
        if v and v.strip() and v.strip() != DEFAULT_PROJECT:
            return v.strip()
    for d in ([Path(keys)] if keys else []) + [Path('/etc/h3-studio')]:
        try:
            p = d / 'gcp-project'
            if p.is_file() and (t := read_key_cached(p)) and t != DEFAULT_PROJECT:
                return t
        except OSError:
            pass
    return current_project


def _cool_vertex(model_name, sec=60):
    if not model_name:
        return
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
    chunks = []
    last_finish = None
    saw_candidates = False
    for line in resp:
        if cancel_ev is not None and cancel_ev.is_set():
            return ''.join(chunks)
        if not line.startswith(b'data:'):
            continue
        line = line[5:].strip()
        if not line or line == b'[DONE]':
            continue
        event = stream_opt.json_loads(line)
        if usage_out is not None and isinstance(event.get('usageMetadata'), dict):
            usage_out.clear()
            usage_out.update(event['usageMetadata'])
        if event.get('candidates'):
            saw_candidates = True
            if on_thought:
                parts = ((event['candidates'][0] or {}).get('content') or {}).get('parts') or []
                t_chunk = ''.join(p.get('text', '') for p in parts if isinstance(p, dict) and p.get('thought'))
                if t_chunk:
                    on_thought(t_chunk)
        chunk, finish = _inspect_event(event)
        if finish:
            last_finish = finish
        if chunk:
            chunks.append(chunk)
            if on_chunk:
                on_chunk(chunk)
            if emit_raw:
                emit_raw(''.join(chunks))
    raw = ''.join(chunks)
    if cancel_ev is not None and cancel_ev.is_set():
        return raw
    if last_finish == 'MAX_TOKENS':
        raise TruncatedError('MAX_TOKENS')
    if not saw_candidates and not raw.strip():
        raise BlockedError('EMPTY_CANDIDATES')
    return raw


def _model_from_url(url, default=DEFAULT_MODEL):
    m = re.search(r'/models/([^:/?]+)', str(url or ''))
    return m.group(1) if m else default


def generate(url, key_path, body, emit, key_label='vertex'):
    if emit:
        url = url.replace(':generateContent', ':streamGenerateContent?alt=sse')
    req = urllib.request.Request(
        url,
        data=stream_opt.json_dumps_bytes(body),
        headers={'Content-Type': 'application/json', 'X-goog-api-key': read_key_cached(key_path)},
    )
    model_name = _model_from_url(url)
    with http_pool.urlopen(req, timeout=120) as r:
        if not emit:
            event = stream_opt.json_loads(r.read())
            text, finish = _inspect_event(event)
            if finish == 'MAX_TOKENS':
                raise TruncatedError('MAX_TOKENS')
            if not (event.get('candidates') or []) and not text.strip():
                raise BlockedError('EMPTY_CANDIDATES')
            _set_usage('vertex', model_name, key_label, event.get('usageMetadata'))
            return text
        meta = {}
        chunk_cb = _make_array_chunk_cb(emit)
        _reset_chunk_cb(chunk_cb)
        out = _stream_sse(r, on_chunk=chunk_cb, usage_out=meta)
        _set_usage('vertex', model_name, key_label, meta)
        return out


def _call_vertex_model(
    proj, key_path, model_name, body, on_raw=None, on_thought=None, with_thinking=False,
    location='global', thinking_level='LOW', stream_timeout=60, on_chunk=None, key_label='vertex',
    gen_fn=None,
):
    host = 'aiplatform.googleapis.com' if location == 'global' else f'{location}-aiplatform.googleapis.com'
    url = f'https://{host}/v1/projects/{proj}/locations/{location}/publishers/google/models/{model_name}:generateContent'
    gcfg = {k: v for k, v in (body.get('generationConfig') or {}).items() if k != 'thinkingConfig'}
    if with_thinking:
        tcfg = {'thinkingLevel': thinking_level}
        if on_thought:
            tcfg['includeThoughts'] = True
        gcfg['thinkingConfig'] = tcfg
    req_body = {**body, 'generationConfig': gcfg}
    if not on_raw and not on_chunk:
        out = (gen_fn or generate)(url, key_path, req_body, None)
        if key_label != 'vertex' and isinstance(getattr(_usage_tls, 'last', None), dict):
            _usage_tls.last['key_label'] = key_label
        return out
    _reset_chunk_cb(on_chunk)
    surl = url.replace(':generateContent', ':streamGenerateContent?alt=sse')
    req = urllib.request.Request(
        surl,
        data=stream_opt.json_dumps_bytes(req_body),
        headers={'Content-Type': 'application/json', 'X-goog-api-key': read_key_cached(key_path)},
    )
    meta = {}
    with http_pool.urlopen(req, timeout=stream_timeout) as r:
        out = _stream_sse(r, on_raw, on_thought, usage_out=meta, on_chunk=on_chunk)
        _set_usage('vertex', model_name, key_label, meta)
        return out


def _vertex_key_slots(keys, current_project=DEFAULT_PROJECT):
    import imgapi
    slots = [s for s in imgapi.vertex_slots(keys, need_key=True) if s.get('api_key_path')]
    if slots or 'H3_VERTEX_PROJECTS' in os.environ:
        return slots
    kp, proj = Path(keys) / 'vertex-api-key', resolve_project(keys, current_project)
    return [{'label': 'vertex', 'project': proj, 'api_key_path': kp}] if (kp.is_file() and proj and proj != DEFAULT_PROJECT) else []


def primary_vertex_slot(keys, current_project=DEFAULT_PROJECT):
    """Always pair the planning endpoint with the key from the same enabled project."""
    if 'H3_VERTEX_PROJECTS' in os.environ:
        return next(iter(_vertex_key_slots(keys, current_project)), None)
    return {'project': resolve_project(keys, current_project), 'label': 'vertex',
            'api_key_path': Path(keys) / 'vertex-api-key'}


def generate_plan(keys, current_project, model, body, emit, gen_fn):
    slot = primary_vertex_slot(keys, current_project)
    if not slot:
        raise RuntimeError('当前没有启用的 Vertex AI 项目')
    url = f"https://aiplatform.googleapis.com/v1/projects/{slot['project']}/locations/global/publishers/google/models/{model}:generateContent"
    result = gen_fn(url, slot['api_key_path'], body, emit)
    if isinstance(getattr(_usage_tls, 'last', None), dict):
        _usage_tls.last['key_label'] = slot['label']
    return result


def _call_gemini_text(body, on_raw=None, on_thought=None, model_name=None, thinking_level=None, on_chunk=None):
    import imgapi
    keys = imgapi.sticky_gemini_keys()
    if not keys:
        return None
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
        if streaming:
            _reset_chunk_cb(on_chunk)
        req = urllib.request.Request(url, data=payload, headers={'Content-Type': 'application/json', 'x-goog-api-key': gkey})
        try:
            meta = {}
            with http_pool.urlopen(req, timeout=60 if streaming else 120) as r:
                if streaming:
                    out = _stream_sse(r, on_raw, on_thought, usage_out=meta, on_chunk=on_chunk)
                    _set_usage('gemini', gmodel, label, meta)
                    return out
                event = stream_opt.json_loads(r.read())
                text, finish = _inspect_event(event)
                if finish == 'MAX_TOKENS':
                    raise TruncatedError('MAX_TOKENS')
                if not (event.get('candidates') or []) and not text.strip():
                    raise BlockedError('EMPTY_CANDIDATES')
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
    if last_err:
        raise last_err
    return None


def call_gemini_hedged(
    body, model_name, thinking_level='MEDIUM', on_chunk=None, hedger=None,
    *, keys=None, current_project=DEFAULT_PROJECT, on_thought=None,
):
    """Run same-model text call with TTFTAdaptiveHedger across independent backends (Gemini API + Vertex AI pool)."""
    import imgapi
    gkeys = imgapi.sticky_gemini_keys()
    if not gkeys:
        return None
    h = hedger or _PLAN_HEDGER
    streaming = bool(on_chunk or on_thought)
    suffix = ':streamGenerateContent?alt=sse' if streaming else ':generateContent'
    g_url = f'{imgapi.GEMINI_BASE}/models/{model_name}{suffix}'

    # Build 2 independent candidate routes: primary Gemini key + cross-backend healthy Vertex slot (fallback: 2nd Gemini key).
    cands = [('gemini', gkeys[0][0], g_url, {'Content-Type': 'application/json', 'x-goog-api-key': gkeys[0][1]})]
    if keys is not None:
        try:
            vslots = _vertex_key_slots(keys, current_project=current_project)
        except Exception:
            vslots = []
        for slot in vslots:
            if _vertex_cooled(model_name) or _vertex_cooled((slot['label'], model_name)):
                continue
            try:
                vkey = read_key_cached(slot['api_key_path'])
            except OSError:
                continue
            if not vkey:
                continue
            v_url = f"https://aiplatform.googleapis.com/v1/projects/{slot['project']}/locations/global/publishers/google/models/{model_name}{suffix}"
            cands.append(('vertex', slot['label'], v_url, {'Content-Type': 'application/json', 'X-goog-api-key': vkey}))
            break
    if len(cands) < 2 and len(gkeys) >= 2:
        cands.append(('gemini', gkeys[1][0], g_url, {'Content-Type': 'application/json', 'x-goog-api-key': gkeys[1][1]}))
    if len(cands) < 2:
        return _call_gemini_text(body, on_thought=on_thought, model_name=model_name, thinking_level=thinking_level, on_chunk=on_chunk)

    gcfg = {k: v for k, v in (body.get('generationConfig') or {}).items() if k != 'thinkingConfig'}
    if thinking_level:
        tcfg = {'thinkingLevel': thinking_level}
        if on_thought and streaming:
            tcfg['includeThoughts'] = True
        gcfg['thinkingConfig'] = tcfg
    payload = stream_opt.json_dumps_bytes({**body, 'generationConfig': gcfg})
    cancel_ev = threading.Event()
    first_ev = threading.Event()
    slot0_done = threading.Event()
    slot0_failed = threading.Event()
    wake_ev = threading.Event()
    lock = threading.Lock()
    active_slot = [None]
    thought_slot = [None]
    open_resps = []

    def _cool_cand(prov, label, code=0):
        if prov == 'vertex':
            _cool_vertex((label, model_name), 120 if code in (401, 403, 429) else 30)
        else:
            imgapi.cool_gemini_key(label, 300 if code in (401, 403) else (60 if code == 429 else 20))

    def _run_slot(slot_idx, prov, label, req_url, req_hdrs, wait_hedge=False):
        succeeded = False
        try:
            if wait_hedge:
                wake_ev.wait(timeout=h.hedge_delay())
                if cancel_ev.is_set():
                    return None, None
                if first_ev.is_set() and not slot0_done.is_set():
                    slot0_done.wait()
                if cancel_ev.is_set():
                    return None, None
                if not slot0_failed.is_set():
                    if first_ev.is_set() or not h.try_acquire_hedge():
                        return None, None
            if cancel_ev.is_set():
                return None, None
            t0 = time.monotonic()
            recorded = [False]

            def _t_cb(t_chunk):
                if cancel_ev.is_set() or not t_chunk or on_thought is None or first_ev.is_set():
                    return
                with lock:
                    if thought_slot[0] is None:
                        thought_slot[0] = slot_idx
                    if thought_slot[0] != slot_idx:
                        return
                try:
                    on_thought(t_chunk)
                except Exception:
                    pass

            def _cb(chunk):
                if cancel_ev.is_set() or not chunk:
                    return
                if not recorded[0]:
                    recorded[0] = True
                    h.record_ttft(time.monotonic() - t0)
                    first_ev.set()
                    if slot_idx == 0:
                        wake_ev.set()
                if on_chunk is None:
                    return
                with lock:
                    if active_slot[0] is None:
                        active_slot[0] = slot_idx
                        _reset_chunk_cb(on_chunk)
                    if active_slot[0] != slot_idx:
                        return
                on_chunk(chunk)

            req = urllib.request.Request(req_url, data=payload, headers=req_hdrs)
            meta = {}
            with http_pool.urlopen(req, timeout=60 if streaming else 120) as r:
                with lock:
                    if cancel_ev.is_set():
                        return None, None
                    open_resps.append(r)
                if streaming:
                    out = _stream_sse(r, on_thought=(_t_cb if on_thought else None), on_chunk=_cb, usage_out=meta, cancel_ev=cancel_ev)
                    if cancel_ev.is_set():
                        return None, None
                    succeeded = True
                    return out, (prov, model_name, label, meta)
                raw_bytes = r.read()
                if cancel_ev.is_set() or not raw_bytes:
                    return None, None
                event = stream_opt.json_loads(raw_bytes)
                h.record_ttft(time.monotonic() - t0)
                first_ev.set()
                wake_ev.set()
                text, finish = _inspect_event(event)
                if finish == 'MAX_TOKENS':
                    raise TruncatedError('MAX_TOKENS')
                if not (event.get('candidates') or []) and not text.strip():
                    raise BlockedError('EMPTY_CANDIDATES')
                succeeded = True
                return text, (prov, model_name, label, event.get('usageMetadata'))
        except (BlockedError, TruncatedError):
            cancel_ev.set()
            wake_ev.set()
            slot0_done.set()
            raise
        except urllib.error.HTTPError as e:
            if not cancel_ev.is_set():
                if e.code == 429:
                    h.record_rate_limit(429)
                if e.code in (401, 403, 429, 500, 502, 503, 504):
                    _cool_cand(prov, label, e.code)
            return None, None
        except (StreamTransientError, TimeoutError, urllib.error.URLError, OSError, ValueError) as e:
            if not cancel_ev.is_set():
                if isinstance(e, (TimeoutError, urllib.error.URLError)):
                    h.record_timeout()
                elif isinstance(e, StreamTransientError) and e.code == 429:
                    h.record_rate_limit(429)
                _cool_cand(prov, label, getattr(e, 'code', 0))
            return None, None
        finally:
            if not succeeded:
                with lock:
                    if active_slot[0] == slot_idx:
                        active_slot[0] = None
                    if thought_slot[0] == slot_idx:
                        thought_slot[0] = None
                if slot_idx == 0:
                    slot0_failed.set()
                    slot0_done.set()
                    wake_ev.set()
            elif slot_idx == 0:
                slot0_done.set()
                wake_ev.set()

    h.record_primary()
    pool = ThreadPoolExecutor(max_workers=2)
    try:
        futs = [pool.submit(_run_slot, i, pv, lbl, ru, rh, i == 1) for i, (pv, lbl, ru, rh) in enumerate(cands)]
        for fut in as_completed(futs):
            out, usage_tup = fut.result()
            if out is not None:
                cancel_ev.set()
                first_ev.set()
                wake_ev.set()
                if usage_tup:
                    _set_usage(*usage_tup)
                return out
    finally:
        cancel_ev.set()
        first_ev.set()
        wake_ev.set()
        with lock:
            to_close = list(open_resps)
            open_resps.clear()
        stream_opt.close_responses_async(to_close)
        pool.shutdown(wait=False)
    if len(gkeys) >= 2:
        return _call_gemini_text(body, on_thought=on_thought, model_name=model_name, thinking_level=thinking_level, on_chunk=on_chunk)
    return None


def _call_vertex_fallbacks(
    keys, body, on_raw=None, on_thought=None, preferred_model=None, thinking_level=None, on_chunk=None,
    current_project=DEFAULT_PROJECT, gen_fn=None,
):
    if preferred_model:
        try:
            _reset_chunk_cb(on_chunk)
            same = _call_gemini_text(body, on_raw, on_thought, model_name=preferred_model, thinking_level=thinking_level, on_chunk=on_chunk)
            if same is not None:
                return same
        except (urllib.error.HTTPError, StreamTransientError, TimeoutError, urllib.error.URLError):
            pass
    vslots = _vertex_key_slots(keys, current_project=current_project)
    if preferred_model and len(vslots) > 1:
        for slot in vslots[1:]:
            if _vertex_cooled((slot['label'], preferred_model)):
                continue
            try:
                _reset_chunk_cb(on_chunk)
                return _call_vertex_model(
                    slot['project'], slot['api_key_path'], preferred_model, body, on_raw, on_thought,
                    with_thinking=bool(thinking_level), location='global', thinking_level=thinking_level or 'LOW',
                    on_chunk=on_chunk, key_label=slot['label'], gen_fn=gen_fn,
                )
            except (urllib.error.HTTPError, StreamTransientError, TimeoutError, urllib.error.URLError) as e:
                if isinstance(e, urllib.error.HTTPError) and e.code in (401, 403, 429):
                    _cool_vertex((slot['label'], preferred_model), 120)
                continue
    for slot in vslots:
        for loc, fb_model, use_thinking in VERTEX_FALLBACKS:
            if _vertex_cooled((slot['label'], fb_model)) or _vertex_cooled(fb_model):
                continue
            try:
                _reset_chunk_cb(on_chunk)
                return _call_vertex_model(
                    slot['project'], slot['api_key_path'], fb_model, body, on_raw, on_thought,
                    with_thinking=use_thinking, location=loc, thinking_level=thinking_level or 'LOW',
                    on_chunk=on_chunk, key_label=slot['label'], gen_fn=gen_fn,
                )
            except (urllib.error.HTTPError, StreamTransientError, TimeoutError, urllib.error.URLError) as e:
                if isinstance(e, urllib.error.HTTPError) and e.code in (401, 403, 429):
                    _cool_vertex((slot['label'], fb_model), 90)
                continue
    _reset_chunk_cb(on_chunk)
    return _call_gemini_text(body, on_raw, on_thought, on_chunk=on_chunk)


def _call_text_model(
    keys, body, on_raw=None, on_thought=None, on_chunk=None,
    *, inspire_model=DEFAULT_INSPIRE_MODEL, inspire_thinking=DEFAULT_INSPIRE_THINKING,
    current_project=DEFAULT_PROJECT, gen_fn=None,
):
    """Prefer multi-key Gemini Developer API pool (>=2 keys) for Gemini 4 Neon, falling back to Vertex and single-key order."""
    import imgapi
    slot = primary_vertex_slot(keys, current_project)
    gkeys = imgapi.sticky_gemini_keys()
    has_gkeys = bool(gkeys)
    if len(gkeys) >= 2:
        try:
            _reset_chunk_cb(on_chunk)
            direct = _call_gemini_text(body, on_raw, on_thought, model_name=inspire_model, thinking_level=inspire_thinking, on_chunk=on_chunk)
            if direct is not None:
                return direct
        except (urllib.error.HTTPError, StreamTransientError, TimeoutError, urllib.error.URLError):
            pass
    if slot and slot['api_key_path'].is_file() and slot['project'] and slot['project'] != DEFAULT_PROJECT:
        if _vertex_cooled(inspire_model) and has_gkeys:
            _reset_chunk_cb(on_chunk)
            fb = _call_vertex_fallbacks(
                keys, body, on_raw, on_thought, preferred_model=inspire_model, thinking_level=inspire_thinking,
                on_chunk=on_chunk, current_project=current_project, gen_fn=gen_fn,
            )
            if fb is not None:
                return fb
        try:
            _reset_chunk_cb(on_chunk)
            return _call_vertex_model(
                slot['project'], slot['api_key_path'], inspire_model, body, on_raw, on_thought,
                key_label=slot['label'],
                with_thinking=True, thinking_level=inspire_thinking,
                stream_timeout=18 if has_gkeys else 60, on_chunk=on_chunk, gen_fn=gen_fn,
            )
        except urllib.error.HTTPError as e:
            if e.code == 429:
                _cool_vertex(inspire_model, 180)
            if e.code in (401, 403, 429, 500, 502, 503, 504):
                _reset_chunk_cb(on_chunk)
                fb = _call_vertex_fallbacks(
                    keys, body, on_raw, on_thought, preferred_model=inspire_model, thinking_level=inspire_thinking,
                    on_chunk=on_chunk, current_project=current_project, gen_fn=gen_fn,
                )
                if fb is not None:
                    return fb
            raise
        except StreamTransientError as e:
            if e.code in (429, 500, 502, 503, 504):
                _cool_vertex(inspire_model, 180 if e.code == 429 else 45)
                _reset_chunk_cb(on_chunk)
                fb = _call_vertex_fallbacks(
                    keys, body, on_raw, on_thought, preferred_model=inspire_model, thinking_level=inspire_thinking,
                    on_chunk=on_chunk, current_project=current_project, gen_fn=gen_fn,
                )
                if fb is not None:
                    return fb
            raise
        except (TimeoutError, urllib.error.URLError):
            _cool_vertex(inspire_model, 180)
            _reset_chunk_cb(on_chunk)
            fb = _call_vertex_fallbacks(
                keys, body, on_raw, on_thought, preferred_model=inspire_model, thinking_level=inspire_thinking,
                on_chunk=on_chunk, current_project=current_project, gen_fn=gen_fn,
            )
            if fb is not None:
                return fb
            raise
    fb = None
    try:
        _reset_chunk_cb(on_chunk)
        fb = _call_gemini_text(body, on_raw, on_thought, model_name=inspire_model, thinking_level=inspire_thinking, on_chunk=on_chunk)
    except (urllib.error.HTTPError, StreamTransientError, TimeoutError, urllib.error.URLError):
        _reset_chunk_cb(on_chunk)
        fb = _call_gemini_text(body, on_raw, on_thought, on_chunk=on_chunk)
    if fb is None:
        raise FileNotFoundError('未配置 Vertex 或 Gemini API 密钥，无法使用 AI 灵感扩写')
    return fb


def rjson(response):
    event = stream_opt.json_loads(response.read())
    _inspect_event(event)
    return event['candidates'][0]['content']['parts']


def has_text_key(keys=None, current_project=DEFAULT_PROJECT):
    if keys and _vertex_key_slots(keys, current_project=current_project):
        return True
    try:
        import imgapi
        return bool(imgapi.sticky_gemini_keys())
    except Exception:
        return False


def make_english_slug(brief, keys=None, current_project=DEFAULT_PROJECT):
    """Turn a brief into a short 2-3 word lowercase English filename slug; prefers healthy Gemini keys & skips cooled Vertex slots."""
    text = str(brief or '').strip()[:500]
    if not text or not has_text_key(keys, current_project=current_project):
        return ''
    body = {
        'systemInstruction': {'parts': [{'text':
            'Output only a short 2-3 word lowercase English hyphenated filename slug (max 24 chars, a-z and hyphens only, e.g. tea-pour) '
            'capturing the core visual subject of the user brief. No quotes, no file extension, no explanation.'}]},
        'contents': [{'role': 'user', 'parts': [{'text': text}]}],
        'generationConfig': {'maxOutputTokens': 32, 'temperature': 0.2},
    }
    payload = stream_opt.json_dumps_bytes(body)
    try:
        raw = ''
        import imgapi
        gkeys = imgapi.sticky_gemini_keys()
        if gkeys:
            gmodel = os.environ.get('H3_INSPIRE_MODEL', 'gemini-3.8-flash')
            url = f'{imgapi.GEMINI_BASE}/models/{gmodel}:generateContent'
            for label, gkey in gkeys[:3]:
                try:
                    req = urllib.request.Request(url, data=payload, headers={'Content-Type': 'application/json', 'x-goog-api-key': gkey})
                    with http_pool.urlopen(req, timeout=10) as r:
                        ev = stream_opt.json_loads(r.read())
                        raw, _ = _inspect_event(ev)
                        if raw:
                            _set_usage('gemini', gmodel, label, ev.get('usageMetadata'))
                            break
                except urllib.error.HTTPError as e:
                    if e.code in (401, 403, 429, 500, 502, 503, 504):
                        imgapi.cool_gemini_key(label, 300 if e.code in (401, 403) else (60 if e.code == 429 else 20))
                    continue
                except Exception:
                    continue
        if not raw and keys:
            for slot in _vertex_key_slots(keys, current_project=current_project):
                for loc, fb_model, _ in VERTEX_FALLBACKS:
                    if _vertex_cooled((slot['label'], fb_model)) or _vertex_cooled(fb_model):
                        continue
                    try:
                        host = 'aiplatform.googleapis.com' if loc == 'global' else f'{loc}-aiplatform.googleapis.com'
                        url = f"https://{host}/v1/projects/{slot['project']}/locations/{loc}/publishers/google/models/{fb_model}:generateContent"
                        req = urllib.request.Request(
                            url,
                            data=payload,
                            headers={'Content-Type': 'application/json', 'X-goog-api-key': read_key_cached(slot['api_key_path'])},
                        )
                        with http_pool.urlopen(req, timeout=10) as r:
                            ev = stream_opt.json_loads(r.read())
                            raw, _ = _inspect_event(ev)
                            if raw:
                                _set_usage('vertex', fb_model, slot['label'], ev.get('usageMetadata'))
                                break
                    except urllib.error.HTTPError as e:
                        if e.code in (401, 403, 429):
                            _cool_vertex((slot['label'], fb_model), 120)
                        continue
                    except Exception:
                        _cool_vertex((slot['label'], fb_model), 30)
                        continue
                if raw:
                    break
        first_line = str(raw or '').strip().splitlines()[0] if str(raw or '').strip() else ''
        return media.sanitize_slug(first_line)
    except Exception:
        return ''
