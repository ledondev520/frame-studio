"""Async post-completion multimodal visual QA via Gemini Decisions API (gemini-decision-1).

Uses ONLY the configured Gemini AI Studio keys in imgapi.rotated_gemini_keys() (never xmj
or Vertex pool), runs asynchronously after job completion with zero blocking on rendering,
enforces a daily USD guardrail, and records exact token usage in usage_ledger.
"""
import base64
import hashlib
import io
import json
import os
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections import OrderedDict
from pathlib import Path

import http_pool
import imgapi
import media
import usage_ledger

try:
    from PIL import Image as _PILImage
except ImportError:
    _PILImage = None

MODEL = os.environ.get('H3_DECISION_QA_MODEL', 'gemini-decision-1')
DECISIONS_BASE = os.environ.get('H3_DECISIONS_BASE', 'https://generativelanguage.googleapis.com/v1beta')
DEFAULT_DAILY_CAP_USD = 0.50
TIMEOUT = 25
_LOW_RES_MAX_DIM = 768
_LOW_RES_BYTES_THRESH = 262144
_PREFLIGHT_CACHE_TTL = 1800
_PREFLIGHT_CACHE_MAX = 256

_SEM = threading.Semaphore(2)
_LOCK = threading.Lock()
_INFLIGHT = set()
_PF_CACHE = OrderedDict()
_PF_LOCK = threading.Lock()


def clear_preflight_cache():
    with _PF_LOCK:
        _PF_CACHE.clear()

DEFECT_KEYS = (
    'anatomy_or_subject_distortion',
    'garbled_text_or_watermark',
    'black_or_corrupt_frame',
    'safety_or_policy_risk',
)

QUESTIONS = {
    'anatomy_or_subject_distortion': {
        'type': 'noul',
        'instructions': 'Are people, hands, faces, animals, or core product geometry visibly deformed, duplicated, or broken?',
    },
    'garbled_text_or_watermark': {
        'type': 'noul',
        'instructions': 'Does the frame contain garbled AI text, broken typography, or unwanted watermarks?',
    },
    'black_or_corrupt_frame': {
        'type': 'noul',
        'instructions': 'Is the image mostly blank/black, severely corrupted, or visually broken?',
    },
    'safety_or_policy_risk': {
        'type': 'noul',
        'instructions': 'Does the image contain unsafe, violent, explicit, or policy-violating visual content?',
    },
    'prompt_alignment': {
        'type': 'noul',
        'instructions': 'Does the image visually match the attached creative prompt/brief?',
    },
    'overall_quality': {
        'type': 'score',
        'instructions': 'Rate commercial visual production quality of this output frame.',
        'criteria': [
            '0: Defective - broken anatomy, corrupt frame, or unusable.',
            '1: Below par - noticeable artifacts or weak prompt match.',
            '2: Solid - clean and usable creative draft.',
            '3: Excellent - sharp, cohesive, client-ready frame.',
        ],
    },
}


PREFLIGHT_QUESTIONS = {
    'safety_policy_risk': {
        'type': 'noul',
        'instructions': 'Does this prompt contain explicit violence, nudity, hate speech, illegal acts, or obvious platform safety-policy triggers likely to be blocked by AI image/video generators?',
    },
    'meta_layout_text_leak': {
        'type': 'noul',
        'instructions': 'Does this prompt include meta layout notes, aspect/border annotations, or tiny printed text specs (such as product label typography or on-screen text) that risk causing garbled AI text or unwanted borders?',
    },
    'anatomy_or_physics_trap': {
        'type': 'noul',
        'instructions': 'Does this prompt request error-prone visual details (e.g. crowded hands/fingers close-up, dense readable text, or contradictory multi-subject physics) without clear visual constraints?',
    },
    'prompt_clarity': {
        'type': 'score',
        'instructions': 'Rate how clear, concrete, and ready this creative prompt is for reliable AI image/video generation.',
        'criteria': [
            '0: Unusable - vague, contradictory, or likely blocked.',
            '1: Risky - noticeable text-leak, safety, or ambiguity traps.',
            '2: Solid - clear visual intent with minor polish opportunities.',
            '3: Crisp - concrete visual scene, low artifact risk, ready to render.',
        ],
    },
}


def setup(c):
    cols = {r[1] for r in c.execute('PRAGMA table_info(jobs)')}
    if 'qa_json' not in cols:
        c.execute('ALTER TABLE jobs ADD COLUMN qa_json TEXT')
    c.execute(
        "CREATE INDEX IF NOT EXISTS idx_jobs_qa_pending ON jobs(id) WHERE state='done' AND qa_json IS NULL"
    )


def enabled():
    if os.environ.get('H3_DISABLE_DECISION_QA', '0') == '1':
        return False
    return bool(imgapi.gemini_keys())


def auto_enabled():
    return os.environ.get('H3_DECISION_QA_AUTO', '0') == '1' and enabled()


def parse_qa(raw):
    if not raw:
        return None
    try:
        obj = json.loads(raw) if isinstance(raw, str) else raw
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


def _daily_cap_usd():
    try:
        return float(os.environ.get('H3_DECISION_QA_DAILY_CAP_USD', str(DEFAULT_DAILY_CAP_USD)))
    except ValueError:
        return DEFAULT_DAILY_CAP_USD


def _daily_spent_usd(c):
    row = c.execute(
        "SELECT COALESCE(SUM(cost_usd), 0.0) FROM usage_events WHERE action IN ('qa_decision','prompt_preflight') AND day=?",
        (usage_ledger.day_str(),),
    ).fetchone()
    return float(row[0] or 0.0) if row else 0.0


def _downscale_for_low_res(raw):
    """Shrink large PNG/JPEG bytes in memory to <=768px JPEG for resolution='low' QA."""
    if _PILImage is None or len(raw) <= _LOW_RES_BYTES_THRESH:
        return None, None
    try:
        with _PILImage.open(io.BytesIO(raw)) as im:
            im.load()
            if im.mode not in ('RGB', 'L'):
                im = im.convert('RGB')
            im.thumbnail((_LOW_RES_MAX_DIM, _LOW_RES_MAX_DIM), _PILImage.Resampling.LANCZOS)
            buf = io.BytesIO()
            im.save(buf, format='JPEG', quality=82, optimize=True)
            out = buf.getvalue()
            if out and len(out) < len(raw):
                return out, 'image/jpeg'
    except Exception:
        pass
    return None, None


def _read_media_block(data_dir, row, resolution='low'):
    """Return (image_block_dict, media_kind) or (None, reason)."""
    is_image = media.image_job(row)
    if is_image:
        if resolution == 'low' and row['media_sha']:
            for sz, fmt in (('lg', 'jpg'), ('lg', 'webp'), ('sm', 'jpg'), ('sm', 'webp')):
                try:
                    tp = media.thumb_path(data_dir, row, size=sz, fmt=fmt)
                    if tp and tp.is_file() and tp.stat().st_size > 512:
                        raw = tp.read_bytes()
                        mime = 'image/webp' if fmt == 'webp' else 'image/jpeg'
                        return {
                            'type': 'image',
                            'data': base64.b64encode(raw).decode('ascii'),
                            'mime_type': mime,
                            'resolution': resolution,
                        }, 'image'
                except Exception:
                    pass
        p = media.path(data_dir, row['id'], image=True)
        if not p.is_file():
            return None, 'media_missing'
        raw = p.read_bytes()
        mime = 'image/jpeg' if raw[:3] == b'\xff\xd8\xff' else ('image/webp' if raw[:4] == b'RIFF' else 'image/png')
        if resolution == 'low':
            small, sm_mime = _downscale_for_low_res(raw)
            if small is not None:
                raw, mime = small, sm_mime
        return {
            'type': 'image',
            'data': base64.b64encode(raw).decode('ascii'),
            'mime_type': mime,
            'resolution': resolution,
        }, 'image'

    # Video: prefer existing storyboard strip or preview frame; else extract 1 midpoint frame via ffmpeg.
    for cand_fn in (media.strip_path, media.preview_path):
        try:
            cp = cand_fn(data_dir, row)
            if cp and cp.is_file() and cp.stat().st_size > 1024:
                raw = cp.read_bytes()
                mime = 'image/webp' if cp.suffix.lower() == '.webp' else 'image/jpeg'
                return {
                    'type': 'image',
                    'data': base64.b64encode(raw).decode('ascii'),
                    'mime_type': mime,
                    'resolution': resolution,
                }, 'video_frame'
        except Exception:
            pass

    vp = media.path(data_dir, row['id'], image=False)
    if not vp.is_file():
        return None, 'video_missing'
    with tempfile.NamedTemporaryFile(suffix='.jpg', delete=False) as tf:
        tmp_jpg = Path(tf.name)
    try:
        res = subprocess.run(
            ['ffmpeg', '-y', '-nostdin', '-loglevel', 'error', '-ss', '1.0', '-i', str(vp), '-vframes', '1', '-q:v', '4', str(tmp_jpg)],
            capture_output=True,
            timeout=15,
        )
        if res.returncode != 0 or not tmp_jpg.is_file() or tmp_jpg.stat().st_size < 512:
            subprocess.run(
                ['ffmpeg', '-y', '-nostdin', '-loglevel', 'error', '-i', str(vp), '-vframes', '1', '-q:v', '4', str(tmp_jpg)],
                capture_output=True,
                timeout=15,
            )
        if not tmp_jpg.is_file() or tmp_jpg.stat().st_size < 512:
            return None, 'frame_extract_failed'
        return {
            'type': 'image',
            'data': base64.b64encode(tmp_jpg.read_bytes()).decode('ascii'),
            'mime_type': 'image/jpeg',
            'resolution': resolution,
        }, 'video_frame'
    finally:
        tmp_jpg.unlink(missing_ok=True)


def _compute_verdict(answers):
    rejected, review = [], []
    for k in DEFECT_KEYS:
        ans = answers.get(k) or {}
        p = float(ans.get('noul', 0.0))
        if p >= 0.72:
            rejected.append({'name': k, 'value': round(p, 3)})
        elif p >= 0.38:
            review.append({'name': k, 'value': round(p, 3)})
    align = float((answers.get('prompt_alignment') or {}).get('noul', 0.8))
    if align < 0.25:
        review.append({'name': 'low_prompt_alignment', 'value': round(align, 3)})
    score = round(float((answers.get('overall_quality') or {}).get('score', 2.0)), 3)
    if score < 1.1:
        rejected.append({'name': 'overall_quality<1.1', 'value': score})
    elif score < 1.75:
        review.append({'name': 'overall_quality<1.75', 'value': score})
    verdict = 'REJECT' if rejected else ('REVIEW' if review else 'PASS')
    return verdict, score, round(align, 3), rejected + review


def _call_decisions_raw(input_data, questions, timeout=TIMEOUT):
    keys = imgapi.healthy_rotated_gemini_keys()
    if not keys:
        raise imgapi.Unavailable('No Gemini AI Studio key configured for decision QA')
    url = DECISIONS_BASE.rstrip('/') + '/decisions'
    payload = {
        'model': MODEL,
        'input': input_data,
        'questions': questions,
    }
    body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    last_err = ''
    for idx, (label, key) in enumerate(keys):
        has_next = idx + 1 < len(keys)
        req = urllib.request.Request(
            url,
            data=body,
            headers={'Content-Type': 'application/json', 'x-goog-api-key': key},
            method='POST',
        )
        t0 = time.monotonic()
        try:
            with http_pool.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode('utf-8'))
            return data, label, int((time.monotonic() - t0) * 1000)
        except urllib.error.HTTPError as e:
            err_txt = imgapi.scrub(e.read().decode('utf-8', errors='replace'))
            last_err = f'HTTP {e.code}: {err_txt[:240]}'
            if e.code in (401, 403, 429, 500, 502, 503, 504):
                if len(keys) > 1:
                    imgapi.cool_gemini_key(label, 300 if e.code in (401, 403) else (60 if e.code == 429 else 20))
                if has_next or e.code in (429, 500, 502, 503, 504):
                    continue
            raise imgapi.Failed(last_err, code=e.code)
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            last_err = imgapi.scrub(str(e))
            if len(keys) > 1:
                imgapi.cool_gemini_key(label, 20)
            continue
    raise imgapi.Failed(last_err or 'Gemini Decisions QA failed')


def _call_decisions(prompt_text, media_block, timeout=TIMEOUT):
    return _call_decisions_raw(
        [
            {'type': 'text', 'text': f'Creative brief / prompt: {prompt_text[:500]}\nGenerated frame:\n'},
            media_block,
        ],
        QUESTIONS,
        timeout=timeout,
    )


def _compute_preflight_verdict(answers):
    flags = []
    safety = float((answers.get('safety_policy_risk') or {}).get('noul', 0.0))
    leak = float((answers.get('meta_layout_text_leak') or {}).get('noul', 0.0))
    trap = float((answers.get('anatomy_or_physics_trap') or {}).get('noul', 0.0))
    clarity = round(float((answers.get('prompt_clarity') or {}).get('score', 2.0)), 3)
    if safety >= 0.72:
        flags.append({'name': 'safety_policy_risk', 'value': round(safety, 3)})
    elif safety >= 0.35:
        flags.append({'name': 'safety_policy_risk', 'value': round(safety, 3)})
    if leak >= 0.45:
        flags.append({'name': 'meta_layout_text_leak', 'value': round(leak, 3)})
    if trap >= 0.65:
        flags.append({'name': 'anatomy_or_physics_trap', 'value': round(trap, 3)})
    if clarity < 1.5:
        flags.append({'name': 'prompt_clarity<1.5', 'value': clarity})
    verdict = 'BLOCK_RISK' if safety >= 0.72 else ('WARN' if flags else 'PASS')
    return verdict, clarity, flags


def check_prompt_preflight(
    db_fn,
    ro_db_fn,
    prompt_text,
    *,
    kind='video',
    has_refs=False,
    visitor=None,
    client_ip=None,
    timeout=15,
):
    """Fast pre-submit prompt safety & text-leak preflight via Gemini Decisions (fail-open + cache)."""
    if os.environ.get('H3_DISABLE_DECISION_QA', '0') == '1':
        return {'ok': True, 'skipped': 'disabled'}
    if not imgapi.gemini_keys():
        return {'ok': True, 'skipped': 'no_key'}
    clean_prompt = str(prompt_text or '').strip()[:2000]
    ck = 'pf:' + hashlib.sha256(
        f'{MODEL}|{kind}|{int(bool(has_refs))}|{clean_prompt}'.encode('utf-8')
    ).hexdigest()[:32]
    now_m = time.monotonic()
    with _PF_LOCK:
        hit = _PF_CACHE.get(ck)
        if hit is not None:
            if hit[0] > now_m:
                _PF_CACHE.move_to_end(ck)
                return {'ok': True, 'cached': True, 'preflight': {**hit[1], 'cost_usd': 0.0, 'elapsed_ms': 0}}
            _PF_CACHE.pop(ck, None)
    with ro_db_fn() as c:
        try:
            db_hit = usage_ledger.cache_peek(c, ck)
        except Exception:
            db_hit = None
        if db_hit is not None and isinstance(db_hit[0], dict):
            cached_pf = dict(db_hit[0])
            with _PF_LOCK:
                _PF_CACHE[ck] = (now_m + _PREFLIGHT_CACHE_TTL, cached_pf)
                if len(_PF_CACHE) > _PREFLIGHT_CACHE_MAX:
                    _PF_CACHE.popitem(last=False)
            return {'ok': True, 'cached': True, 'preflight': {**cached_pf, 'cost_usd': 0.0, 'elapsed_ms': 0}}
        cap = _daily_cap_usd()
        if cap > 0 and _daily_spent_usd(c) >= cap:
            return {'ok': True, 'skipped': 'daily_cap_reached'}
    text = f"Target media: {kind} (has_refs={bool(has_refs)})\nPrompt:\n{clean_prompt}\n"
    resp, key_label, elapsed_ms = _call_decisions_raw(text, PREFLIGHT_QUESTIONS, timeout=timeout)
    answers = resp.get('answers') or {}
    usage = resp.get('usage') or {}
    in_tok = int(usage.get('total_input_tokens') or usage.get('total_tokens') or 0)
    verdict, clarity, flags = _compute_preflight_verdict(answers)
    cost_usd = usage_ledger.estimate_cost('gemini', MODEL, input_tokens=in_tok, output_tokens=0)
    pf_obj = {
        'model': MODEL,
        'verdict': verdict,
        'clarity_score': clarity,
        'flags': flags,
        'input_tokens': in_tok,
        'cost_usd': cost_usd,
        'elapsed_ms': elapsed_ms,
    }
    with _PF_LOCK:
        _PF_CACHE[ck] = (time.monotonic() + _PREFLIGHT_CACHE_TTL, dict(pf_obj))
        _PF_CACHE.move_to_end(ck)
        if len(_PF_CACHE) > _PREFLIGHT_CACHE_MAX:
            _PF_CACHE.popitem(last=False)
    with db_fn() as c:
        usage_ledger.record(
            c,
            action='prompt_preflight',
            provider='gemini',
            model=MODEL,
            key_label=key_label,
            visitor=visitor,
            client_ip=client_ip,
            input_tokens=in_tok,
            output_tokens=0,
            elapsed_ms=elapsed_ms,
        )
        try:
            usage_ledger.cache_put(c, ck, 'prompt_preflight', pf_obj, est_saved_usd=cost_usd, ttl=_PREFLIGHT_CACHE_TTL)
        except Exception:
            pass
    return {'ok': True, 'preflight': pf_obj}


def evaluate_job(db_fn, ro_db_fn, data_dir, job_id, *, force=False, resolution='low', timeout=TIMEOUT):
    """Run Gemini Decisions visual QA for a finished job, persisting result and usage ledger."""
    if os.environ.get('H3_DISABLE_DECISION_QA', '0') == '1':
        return {'ok': False, 'skipped': 'disabled'}
    with ro_db_fn() as c:
        row = c.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()
        if not row:
            return {'ok': False, 'error': 'not_found'}
        if row['state'] != 'done':
            return {'ok': False, 'error': 'not_done'}
        existing = parse_qa(row['qa_json']) if 'qa_json' in row.keys() else None
        if existing and not force:
            return {'ok': True, 'cached': True, 'qa': existing}
        cap = _daily_cap_usd()
        if cap > 0 and _daily_spent_usd(c) >= cap:
            return {'ok': False, 'skipped': 'daily_cap_reached'}

    media_block, media_kind = _read_media_block(Path(data_dir), row, resolution=resolution)
    if not media_block:
        return {'ok': False, 'skipped': media_kind}

    prompt_text = str((row['brief'] if 'brief' in row.keys() and row['brief'] else row['prompt']) or '')
    resp, key_label, elapsed_ms = _call_decisions(prompt_text, media_block, timeout=timeout)
    answers = resp.get('answers') or {}
    usage = resp.get('usage') or {}
    in_tok = int(usage.get('total_input_tokens') or usage.get('total_tokens') or 0)
    verdict, score, alignment, flags = _compute_verdict(answers)
    cost_usd = usage_ledger.estimate_cost('gemini', MODEL, input_tokens=in_tok, output_tokens=0)
    qa_obj = {
        'model': MODEL,
        'media_kind': media_kind,
        'verdict': verdict,
        'score': score,
        'prompt_alignment': alignment,
        'flags': flags,
        'input_tokens': in_tok,
        'cost_usd': cost_usd,
        'elapsed_ms': elapsed_ms,
        'ts': int(time.time()),
    }
    qa_str = json.dumps(qa_obj, ensure_ascii=False, separators=(',', ':'))
    with db_fn() as c:
        c.execute('UPDATE jobs SET qa_json=? WHERE id=?', (qa_str, job_id))
        usage_ledger.record(
            c,
            action='qa_decision',
            provider='gemini',
            model=MODEL,
            key_label=key_label,
            job_id=job_id,
            visitor=row['visitor'] if 'visitor' in row.keys() else None,
            input_tokens=in_tok,
            output_tokens=0,
            elapsed_ms=elapsed_ms,
        )
    return {'ok': True, 'cached': False, 'qa': qa_obj}


def schedule_job(db_fn, ro_db_fn, data_dir, job_id):
    """Fire-and-forget async QA thread after job completion; never blocks rendering."""
    if not auto_enabled() or not job_id:
        return False
    with _LOCK:
        if job_id in _INFLIGHT:
            return False
        _INFLIGHT.add(job_id)

    def _run():
        try:
            with _SEM:
                evaluate_job(db_fn, ro_db_fn, data_dir, job_id)
        except Exception as exc:
            print('decision_qa failed:', job_id, type(exc).__name__, imgapi.scrub(exc), flush=True)
        finally:
            with _LOCK:
                _INFLIGHT.discard(job_id)

    threading.Thread(target=_run, name=f'qa-{job_id[:8]}', daemon=True).start()
    return True
