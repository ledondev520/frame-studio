"""Vertex AI -> Gemini Developer API Interactions video generation for overflow / fallback Flow shots."""
import base64
import binascii
import io
import os
from pathlib import Path
import threading
import uuid

import imgapi
import media
import stream_opt

MODEL = 'gemini-omni-1.2-flash'
VERTEX_NAME = 'Vertex AI · Omni 1.2 Flash'
NAME = 'Gemini API · Omni 1.2 Flash'
_UPLOAD_SEM = threading.BoundedSemaphore(max(1, int(os.environ.get('H3_VIDEO_UPLOAD_SLOTS', '4'))))
_VIDEO_CONCURRENCY = max(1, int(os.environ.get('H3_FLOW_VIDEO_API_MAX', '8')))
_GEN_SEM = threading.BoundedSemaphore(_VIDEO_CONCURRENCY)


def available():
    return bool(imgapi.has_vertex_video() or imgapi.gemini_key())


def _has_completed_video_part(meta):
    if not (isinstance(meta, dict) and meta.get('status') == 'completed'):
        return False
    for step in meta.get('steps') or ():
        if not isinstance(step, dict) or step.get('type') != 'model_output':
            continue
        for part in step.get('content') or ():
            if isinstance(part, dict) and part.get('type') == 'video' and part.get('mime_type') == 'video/mp4':
                return True
    return False


def _validate_mp4_on_disk(tmp_path):
    try:
        sz = tmp_path.stat().st_size
        if sz <= 0:
            return False
        with tmp_path.open('rb') as vf:
            return bool(media.video_file(vf, sz))
    except OSError:
        return False


def _extract_mp4(response, out):
    """Compatibility helper for dict-parsed responses; writes and validates MP4 on disk."""
    if not (response and response.get('status') == 'completed'):
        return False
    out_p = Path(out)
    for step in response.get('steps', []):
        if step.get('type') != 'model_output':
            continue
        for part in step.get('content', []):
            if part.get('type') != 'video' or part.get('mime_type') != 'video/mp4':
                continue
            try:
                data = base64.b64decode(part.get('data', ''), validate=True)
            except (ValueError, TypeError, binascii.Error):
                continue
            if media.video_file(io.BytesIO(data), len(data)):
                out_p.write_bytes(data)
                return True
    return False


def _fail_msg(prefix, resp):
    err = resp.get('error') if isinstance(resp, dict) else None
    detail = ''
    if isinstance(err, dict):
        detail = str(err.get('message') or err.get('code') or '').strip()
    elif err:
        detail = str(err).strip()
    elif isinstance(resp, dict) and resp.get('status'):
        detail = f"status={resp['status']}"
    detail = imgapi.scrub(detail)[:160]
    return f'{prefix}（{detail}）' if detail else f'{prefix}，请核对本次生成记录'


def _build_payload(bundle, prompt, seconds, aspect, resolution, has_frame, *, api_key='', base_url=''):
    """Build zero-copy Interactions JSON body reusing single-encoded image parts (or Gemini File URIs)."""
    media_b = b''
    if bundle:
        if api_key and base_url:
            media_b, _ = bundle.parts_json_for_key(api_key, base_url, opener=imgapi._open)
        else:
            media_b = bundle.inline_json_bytes()
    text_b = stream_opt.json_dumps_bytes({'type': 'text', 'text': prompt})
    resp_fmt = stream_opt.json_dumps_bytes({
        'type': 'video', 'duration': f'{seconds}s', 'aspect_ratio': aspect, 'resolution': resolution,
    })
    chunks = [b'{"model":', stream_opt.json_dumps_bytes(MODEL), b',"input":[']
    if media_b:
        chunks.extend((media_b, b','))
    chunks.extend((text_b, b'],"response_format":', resp_fmt))
    if bundle:
        task = 'image_to_video' if has_frame else 'reference_to_video'
        chunks.extend((b',"generation_config":', stream_opt.json_dumps_bytes({'video_config': {'task': task}})))
    chunks.append(b'}')
    return stream_opt.ChunkedBytesBody(chunks)


def _post_and_stream_mp4(url, headers, payload, out_p):
    """Single-attempt streaming POST -> upload-only semaphore -> full concurrency wait + O(64 KiB) MP4 decode."""
    tmp_p = out_p.with_name(f'.{out_p.name}.{uuid.uuid4().hex[:8]}.part')
    upload_lock = threading.Lock()
    upload_held = [False]

    def _release_upload():
        with upload_lock:
            if upload_held[0]:
                upload_held[0] = False
                _UPLOAD_SEM.release()

    try:
        with _GEN_SEM:
            _UPLOAD_SEM.acquire()
            with upload_lock:
                upload_held[0] = True
            try:
                with imgapi.open_post(
                    url, headers, payload, attempts=1, timeout=300, on_request_sent=_release_upload,
                ) as resp:
                    _release_upload()
                    res = stream_opt.stream_extract_base64_to_file(
                        resp, tmp_p, field_names=('data', 'bytesBase64Encoded'), prefer_mp4=True,
                    )
            finally:
                _release_upload()
        if res.extracted and _has_completed_video_part(res.meta) and _validate_mp4_on_disk(tmp_p):
            os.replace(tmp_p, out_p)
            return True, res.meta
        return False, res.meta
    except (OSError, ValueError) as exc:
        raise imgapi.Failed(imgapi.scrub(type(exc).__name__), retryable=True)
    finally:
        tmp_p.unlink(missing_ok=True)


def render(prompt, seconds, aspect, resolution, frame, references, out):
    raw_vslots = imgapi.vertex_video_slots() if imgapi.has_vertex_video() else []
    vslots = imgapi.ordered_vertex_slots(raw_vslots, scope='video')
    keys = imgapi.healthy_rotated_gemini_keys()
    if not vslots and not keys:
        raise imgapi.Unavailable('未配置 Vertex / Gemini 视频 API')
    if len(references) > 6:
        raise imgapi.Unavailable('Vertex / Gemini 视频 API 最多支持 6 张参考图')
    images = [frame] if frame else list(references)
    bundle = stream_opt.SharedMediaBundle([(p, imgapi.mime(p)) for p in images], style='interactions')
    out_p = Path(out)

    vresp = None
    vertex_fb = ''
    for v_idx, vslot in enumerate(vslots):
        proj = vslot['project']
        vlabel = vslot['label']
        has_more = (v_idx + 1 < len(vslots)) or bool(keys)
        submitted = False
        try:
            tok = imgapi.vertex_access_token(vslot['sa'])
            payload = _build_payload(bundle, prompt, seconds, aspect, resolution, bool(frame))
            submitted = True
            ok, vresp = _post_and_stream_mp4(
                f'{imgapi.VERTEX_BASE}/v1beta1/projects/{proj}/locations/global/interactions',
                {'Authorization': 'Bearer ' + tok, 'x-goog-user-project': proj},
                payload,
                out_p,
            )
            if ok:
                rname = VERTEX_NAME if vlabel == 'vertex' else f'{VERTEX_NAME} · {vlabel}'
                return {'provider': 'vertex', 'model': MODEL, 'key_label': vlabel,
                        'duration_sec': int(seconds), 'renderer_name': rname}
            if not (has_more and isinstance(vresp, dict) and vresp.get('status') in ('failed', 'cancelled')):
                raise imgapi.Failed(_fail_msg('Vertex AI 未交付有效 MP4', vresp))
            vertex_fb = _fail_msg(f'Vertex AI ({vlabel}) 失败', vresp)
            print('videoapi vertex fallback:', vertex_fb, flush=True)
        except imgapi.Failed as exc:
            if exc.code in (401, 403, 429):
                imgapi.cool_vertex_slot('video', vlabel, proj, 120 if exc.code in (401, 403) else 60)
            # Fall back to next Vertex slot / Gemini Developer API only when rejected pre-charge (or token mint failed before POST).
            if not (has_more and (not submitted or exc.code in (400, 401, 403, 404, 429, 500, 502, 503))):
                raise
            vertex_fb = imgapi.scrub(f'{vlabel} HTTP {exc.code}: {exc}')[:140]
            print('videoapi vertex fallback:', vertex_fb, flush=True)

    if not keys:
        raise imgapi.Failed(_fail_msg('Vertex AI 未交付有效 MP4', vresp))
    response = None
    used_label = 'primary'
    ok = False
    for idx, (label, key) in enumerate(keys):
        try:
            payload = _build_payload(
                bundle, prompt, seconds, aspect, resolution, bool(frame),
                api_key=key, base_url=imgapi.GEMINI_BASE,
            )
            ok, response = _post_and_stream_mp4(
                imgapi.GEMINI_BASE + '/interactions', {'x-goog-api-key': key}, payload, out_p,
            )
            used_label = label
            break
        except imgapi.Failed as exc:
            if len(keys) > 1 and exc.code in (401, 403, 429):
                imgapi.cool_gemini_key(label, 300 if exc.code in (401, 403) else 60)
            # Rotate to the next project key only on confirmed pre-charge auth/quota rejection.
            if idx + 1 < len(keys) and exc.code in (401, 403, 429):
                continue
            raise
    if ok:
        out_meta = {'provider': 'gemini', 'model': MODEL, 'key_label': used_label,
                    'duration_sec': int(seconds), 'renderer_name': NAME}
        if vertex_fb:
            out_meta['vertex_fallback'] = vertex_fb
        return out_meta
    raise imgapi.Failed(_fail_msg('Gemini API 未交付有效 MP4', response))
