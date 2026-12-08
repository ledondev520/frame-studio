"""LLM planning, streaming, Visual Bible extraction (with prompt_cache), and shot revision for storyboard."""
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor, as_completed
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import threading
import time
import urllib.error
import urllib.request

import director
import http_pool
import imgapi
import inspire_fast
import prompt_compiler as pc
import refs
import stream_opt
import usage_ledger

MAX_SHOTS = 12
STORYBOARD_THINKING = os.environ.get('H3_STORYBOARD_THINKING', 'LOW').strip().upper() or 'LOW'

_SB_HEDGER = stream_opt.TTFTAdaptiveHedger(cold_start_sec=3.5, min_delay_sec=1.5, max_delay_sec=9.0, percentile=0.90)
_ORIG_FAST_JSON = inspire_fast._call_fast_json

_BIBLE_CACHE = OrderedDict()
_BIBLE_CACHE_LOCK = threading.Lock()
_BIBLE_CACHE_TTL = 1200
_BIBLE_CACHE_MAX = 128


def clear_bible_cache():
    with _BIBLE_CACHE_LOCK:
        _BIBLE_CACHE.clear()


def _ref_bundle_and_sig(refs_list, data_dir):
    """Build a SharedMediaBundle + deterministic file signature list for cache keys without base64-loading into RAM."""
    if not data_dir or not refs_list:
        return None, []
    specs, sigs = [], []
    base = Path(data_dir)
    for rid in refs_list[:4]:
        p = refs.path(base, rid)
        if not p or not p.is_file():
            continue
        try:
            st = p.stat()
        except OSError:
            continue
        specs.append((p, imgapi.mime(p)))
        sigs.append(f'{rid}:{st.st_size}:{st.st_mtime_ns}')
    if not specs:
        return None, []
    return stream_opt.SharedMediaBundle(specs, style='camel'), sigs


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


def _gemini_stream_plan(
    keys, body, model='gemini-4-neon', thinking='MEDIUM',
    on_partial=None, on_chunk=None, on_thought=None, on_reset=None,
    media_bundle=None, system_text=None, shared_text_bytes=None,
    timeout=55, hedge_delay=None, hedger=None,
):
    """Stream storyboard JSON over Gemini SSE with TTFT-adaptive hedging, includeThoughts, SharedMediaBundle & Keep-Alive."""
    gkeys = imgapi.sticky_gemini_keys()
    if not gkeys:
        return _gemini_json_call(
            keys, body, model=model, thinking=thinking, timeout=timeout, hedge=True,
            media_bundle=media_bundle, system_text=system_text, shared_text_bytes=shared_text_bytes,
        )
    has_media = bool(media_bundle)
    # Pin large-ref traffic to the sticky healthy key (index 0) to maximize GeminiFileCache + prefix cache hits.
    if len(gkeys) >= 2 and not (has_media and media_bundle.has_large_media()):
        off = inspire_fast._next_rot(len(gkeys))
        gkeys = gkeys[off:] + gkeys[:off]

    h = hedger or _SB_HEDGER
    h.record_primary()
    eff_delay = h.hedge_delay() if hedge_delay is None else max(0.05, float(hedge_delay))

    gcfg = {k: v for k, v in (body.get('generationConfig') or {}).items() if k != 'thinkingConfig'}
    if thinking:
        gcfg['thinkingConfig'] = {'thinkingLevel': thinking, 'includeThoughts': True}
    gcfg_bytes = stream_opt.json_dumps_bytes(gcfg)
    static_payload = None if (has_media and system_text is not None and shared_text_bytes is not None) else stream_opt.json_dumps_bytes({**body, 'generationConfig': gcfg})

    t0 = time.monotonic()
    cancel_ev = threading.Event()
    first_activity_ev = threading.Event()
    slot0_done_ev = threading.Event()
    slot0_failed_ev = threading.Event()
    hedge_wake_ev = threading.Event()
    aborted_ev = threading.Event()
    state_lock = threading.Lock()
    active_slot = [None]
    open_resps = []

    def _build_req(gkey):
        url = f'{imgapi.GEMINI_BASE}/models/{model}:streamGenerateContent?alt=sse'
        hdr = {'Content-Type': 'application/json', 'x-goog-api-key': gkey}
        if static_payload is not None:
            return urllib.request.Request(url, data=static_payload, headers=hdr)
        body_stream = stream_opt.build_aligned_payload(
            system_text, media_bundle, shared_text_bytes, b'', gcfg_bytes,
            api_key=gkey, base_url=imgapi.GEMINI_BASE,
        )
        return stream_opt.request_with_body(url, body_stream, hdr)

    def _run_slot(slot_idx, label, gkey, wait_hedge=False):
        slot_t0 = time.monotonic()
        emitted_any = False
        try:
            if wait_hedge:
                hedge_wake_ev.wait(timeout=eff_delay)
                if cancel_ev.is_set():
                    return None, None
                if first_activity_ev.is_set() and not slot0_done_ev.is_set():
                    slot0_done_ev.wait(timeout=max(1.0, timeout))
                if cancel_ev.is_set():
                    return None, None
                if first_activity_ev.is_set() and not slot0_failed_ev.is_set():
                    return None, None
                if not slot0_failed_ev.is_set() and not h.try_acquire_hedge():
                    slot0_done_ev.wait(timeout=max(1.0, timeout))
                    if cancel_ev.is_set() or not slot0_failed_ev.is_set():
                        return None, None
                if slot0_failed_ev.is_set():
                    with state_lock:
                        if active_slot[0] == 0:
                            active_slot[0] = None
                    if on_reset:
                        on_reset()
            if cancel_ev.is_set():
                return None, None
            req = _build_req(gkey)
            meta = {}
            raw_parts = []
            ttft_seen = [False]

            def _claim_slot():
                with state_lock:
                    if active_slot[0] is None:
                        active_slot[0] = slot_idx
                    return active_slot[0] == slot_idx

            def _on_thought(txt):
                if cancel_ev.is_set() or not txt:
                    return
                if not ttft_seen[0]:
                    ttft_seen[0] = True
                    h.record_ttft(time.monotonic() - slot_t0)
                first_activity_ev.set()
                hedge_wake_ev.set()
                if on_thought and _claim_slot():
                    on_thought(txt)

            def _on_chunk(chunk):
                nonlocal emitted_any
                if cancel_ev.is_set() or not chunk:
                    return
                if chunk.strip():
                    if not ttft_seen[0]:
                        ttft_seen[0] = True
                        h.record_ttft(time.monotonic() - slot_t0)
                    first_activity_ev.set()
                    hedge_wake_ev.set()
                if not on_chunk and not on_partial:
                    return
                if not _claim_slot():
                    return
                emitted_any = True
                if on_chunk:
                    on_chunk(chunk)
                elif on_partial:
                    raw_parts.append(chunk)
                    on_partial(''.join(raw_parts))

            with http_pool.urlopen(req, timeout=timeout) as r:
                with state_lock:
                    if cancel_ev.is_set():
                        return None, None
                    open_resps.append(r)
                raw = director._stream_sse(
                    r, on_chunk=_on_chunk, on_thought=_on_thought, usage_out=meta, cancel_ev=cancel_ev,
                )
            if cancel_ev.is_set() or not raw:
                if slot_idx == 0 and not cancel_ev.is_set():
                    slot0_failed_ev.set()
                return None, None
            parsed = stream_opt.json_loads(raw)
            if not isinstance(parsed, dict):
                if slot_idx == 0:
                    slot0_failed_ev.set()
                return None, None
            if not ttft_seen[0]:
                h.record_ttft(time.monotonic() - slot_t0)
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
            if emitted_any or not wait_hedge:
                aborted_ev.set()
                cancel_ev.set()
                hedge_wake_ev.set()
            return None, None
        except director.BlockedError:
            if slot_idx == 0:
                slot0_failed_ev.set()
            return None, None
        except urllib.error.HTTPError as e:
            if not cancel_ev.is_set():
                if e.code == 429:
                    h.record_rate_limit(429)
                if e.code in (401, 403, 429, 500, 502, 503, 504):
                    imgapi.cool_gemini_key(label, 300 if e.code in (401, 403) else (60 if e.code == 429 else 20))
            if slot_idx == 0:
                slot0_failed_ev.set()
            return None, None
        except (TimeoutError, urllib.error.URLError):
            if not cancel_ev.is_set():
                h.record_timeout()
                imgapi.cool_gemini_key(label, 20)
            if slot_idx == 0:
                slot0_failed_ev.set()
            return None, None
        except Exception:
            if not cancel_ev.is_set():
                imgapi.cool_gemini_key(label, 20)
            if slot_idx == 0:
                slot0_failed_ev.set()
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
                first_activity_ev.set()
                hedge_wake_ev.set()
                return parsed, usage
    finally:
        cancel_ev.set()
        first_activity_ev.set()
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
    return _gemini_json_call(
        keys, body, model=model, thinking=thinking, timeout=timeout, hedge=True,
        media_bundle=media_bundle, system_text=system_text, shared_text_bytes=shared_text_bytes,
    )


def _gemini_json_call(
    keys, body, model='gemini-4-neon', thinking='MEDIUM', timeout=45, hedge=False,
    *, media_bundle=None, system_text=None, shared_text_bytes=None,
):
    """Run structured JSON generation through the existing Gemini key pool (never OpenAI)."""
    extra = {}
    if (
        bool(media_bundle)
        and system_text is not None
        and shared_text_bytes is not None
        and inspire_fast._call_fast_json is _ORIG_FAST_JSON
    ):
        extra = {
            'media_bundle': media_bundle,
            'system_text': system_text,
            'shared_text_bytes': shared_text_bytes,
            'gen_cfg': body.get('generationConfig') if isinstance(body, dict) else None,
        }
    raw, usage = inspire_fast._call_fast_json(
        keys, body, preferred_model=model, thinking_level=thinking, req_timeout=timeout, hedge=hedge, **extra,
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


def _bible_cache_key(brief, style, lang, ref_sigs):
    raw = f'{brief}|{style}|{lang}|{"|".join(ref_sigs)}'
    return 'bible:' + hashlib.sha256(raw.encode('utf-8')).hexdigest()[:32]


def _bible_cache_get(ck):
    now_m = time.monotonic()
    with _BIBLE_CACHE_LOCK:
        hit = _BIBLE_CACHE.get(ck)
        if hit is not None:
            if hit[0] > now_m:
                _BIBLE_CACHE.move_to_end(ck)
                return copy.deepcopy(hit[1])
            _BIBLE_CACHE.pop(ck, None)
    try:
        import server
        with server.ro_db() as c:
            db_hit = usage_ledger.cache_peek(c, ck)
        if db_hit is not None and isinstance(db_hit[0], dict):
            obj = copy.deepcopy(db_hit[0])
            with _BIBLE_CACHE_LOCK:
                _BIBLE_CACHE[ck] = (now_m + _BIBLE_CACHE_TTL, copy.deepcopy(obj))
                if len(_BIBLE_CACHE) > _BIBLE_CACHE_MAX:
                    _BIBLE_CACHE.popitem(last=False)
            return obj
    except Exception:
        pass
    return None


def _bible_cache_put(ck, out, usage=None):
    clean = {k: v for k, v in out.items() if k not in ('usage', 'cached')}
    with _BIBLE_CACHE_LOCK:
        _BIBLE_CACHE[ck] = (time.monotonic() + _BIBLE_CACHE_TTL, copy.deepcopy(clean))
        _BIBLE_CACHE.move_to_end(ck)
        if len(_BIBLE_CACHE) > _BIBLE_CACHE_MAX:
            _BIBLE_CACHE.popitem(last=False)
    try:
        import server
        saved = 0.0
        if isinstance(usage, dict):
            saved = usage_ledger.estimate_cost(
                usage.get('provider') or 'gemini',
                usage.get('model') or inspire_fast.FAST_MODEL,
                input_tokens=usage.get('input_tokens') or 0,
                cached_input_tokens=usage.get('cached_input_tokens') or 0,
                output_tokens=usage.get('output_tokens') or 0,
            )
        with server.db() as c:
            usage_ledger.cache_put(c, ck, 'storyboard_bible', clean, est_saved_usd=saved, ttl=_BIBLE_CACHE_TTL)
    except Exception:
        pass


def extract_bible(d, keys, data_dir, fail):
    """Autonomously extract a structured Visual & Continuity Bible from brief + style + refs (with prompt_cache)."""
    brief = str(d.get('brief') or '').strip()[:6000]
    style = str(d.get('style') or '').strip()[:1200]
    lang = 'en' if str(d.get('lang') or '').strip().lower().startswith('en') else 'zh'
    refs_list = [str(x).strip()[:32] for x in (d.get('refs') if isinstance(d.get('refs'), list) else [])[:4] if str(x).strip()]
    media_bundle, ref_sigs = _ref_bundle_and_sig(refs_list, data_dir)
    if not brief and not style and not media_bundle:
        fail(400, '请先提供项目需求或参考图')

    ck = _bible_cache_key(brief, style, lang, ref_sigs)
    if not d.get('force'):
        cached = _bible_cache_get(ck)
        if cached is not None:
            return {**cached, 'usage': None, 'cached': True}

    sys_prompt = (
        '你是顶级商业广告制作房的美术指导与摄影指导（DP）。\n'
        '基于客户 Brief、已有基调与上传的参考图，提炼一份精炼、可直接驱动多镜头连戏的【视觉与连贯性圣经（Visual Bible）】。\n'
        '严禁使用空洞 AI 塑料词（如 hyperrealistic/8K/电影感大片/极致高清）；必须给出物理可执行的光位、光比、材质、60-30-10 三枚精准十六进制色值与商业底线规则。\n'
        '严禁在 product_block 中用描述性词写字体/排版样式（如“瓶身丝印极细字样”“印有哑光小字”“微缩说明文字”），否则生图模型会把描述词直接印在包装上；除 Brief 明确给出的品牌名外，包装一律写为洁净素面材质与几何结构。\n'
        '如有参考图，逐一按序识别每张图的角色（product/identity/location/plate/prop/frame/look）与不可变物理事实。\n'
        '只输出严格 JSON 对象。'
        + (' Write all descriptive strings in concise commercial English.' if lang == 'en' else ' 除十六进制色值与角色枚举外全部使用简洁简体中文。')
    )
    ctx = {'项目需求': brief or '(基于参考图提炼)', '已有基调': style, '参考图数量': len(ref_sigs)}
    ctx_str = json.dumps(ctx, ensure_ascii=False)
    shared_text_b = stream_opt.json_dumps_bytes({'text': ctx_str})
    gcfg = {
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
    }
    body = {
        'systemInstruction': {'parts': [{'text': sys_prompt}]},
        'contents': [{'role': 'user', 'parts': [{'text': ctx_str}]}],
        'generationConfig': gcfg,
    }
    parsed, usage = _gemini_json_call(
        keys, body, model=inspire_fast.FAST_MODEL, thinking='LOW', timeout=22, hedge=True,
        media_bundle=media_bundle, system_text=sys_prompt, shared_text_bytes=shared_text_b,
    )
    if not isinstance(parsed, dict):
        fail(502, '视觉圣经提炼失败，请稍后重试')
    rr = parsed.get('ref_roles') if isinstance(parsed.get('ref_roles'), list) else []
    for idx, item in enumerate(rr):
        if isinstance(item, dict) and idx < len(refs_list):
            item['ref_id'] = str(refs_list[idx])[:32]
    bible = pc.normalize_bible(parsed)
    out = {'bible': bible, 'style_anchor': pc.derive_style_anchor(bible, _normalized=True), 'usage': usage}
    _bible_cache_put(ck, out, usage=usage)
    return out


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
    media_bundle, _ = _ref_bundle_and_sig(refs_list, data_dir)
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
    ctx_str = json.dumps(ctx, ensure_ascii=False)
    shared_text_b = stream_opt.json_dumps_bytes({'text': ctx_str})
    body = {
        'systemInstruction': {'parts': [{'text': sys_prompt}]},
        'contents': [{'role': 'user', 'parts': [{'text': ctx_str}]}],
        'generationConfig': {
            'maxOutputTokens': 16384,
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
        last_thought_ts = [0.0]

        def _on_plan_reset():
            parser.reset()
            emitted_stmt[0] = ''
            emitted_n[0] = 0

        def _on_plan_thought(txt):
            now_m = time.monotonic()
            snippet = str(txt or '').strip()
            if not snippet or (now_m - last_thought_ts[0]) < 0.6:
                return
            last_thought_ts[0] = now_m
            on_event({'type': 'thought', 'text': snippet[:240], 'template': tpl_key})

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

        parsed, usage = _gemini_stream_plan(
            keys, body, model='gemini-4-neon', thinking=STORYBOARD_THINKING,
            on_chunk=_on_plan_chunk, on_thought=_on_plan_thought, on_reset=_on_plan_reset,
            media_bundle=media_bundle, system_text=sys_prompt, shared_text_bytes=shared_text_b,
            timeout=(65 if max_n > 6 else 55),
        )
    else:
        parsed, usage = _gemini_json_call(
            keys, body, model='gemini-4-neon', thinking=STORYBOARD_THINKING, timeout=(60 if max_n > 6 else 50), hedge=True,
            media_bundle=media_bundle, system_text=sys_prompt, shared_text_bytes=shared_text_b,
        )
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
    shots[idx] = updated
    return updated, usage
