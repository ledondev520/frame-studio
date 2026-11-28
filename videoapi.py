"""Vertex AI -> Gemini Developer API Interactions video generation for overflow / fallback Flow shots."""
import base64
import binascii
import io
import json
from pathlib import Path

import imgapi
import media

MODEL = 'gemini-omni-1.2-flash'
VERTEX_NAME = 'Vertex AI · Omni 1.2 Flash'
NAME = 'Gemini API · Omni 1.2 Flash'


def available():
    return bool(imgapi.has_vertex_video() or imgapi.gemini_key())


def _extract_mp4(response, out):
    if not (response and response.get('status') == 'completed'):
        return False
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
                out.write_bytes(data)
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


def render(prompt, seconds, aspect, resolution, frame, references, out):
    has_vertex = imgapi.has_vertex_video()
    keys = imgapi.rotated_gemini_keys()
    if not has_vertex and not keys:
        raise imgapi.Unavailable('未配置 Vertex / Gemini 视频 API')
    if len(references) > 6:
        raise imgapi.Unavailable('Vertex / Gemini 视频 API 最多支持 6 张参考图')
    images = [frame] if frame else references
    parts = [{'type': 'image', 'mime_type': imgapi.mime(path),
              'data': base64.b64encode(Path(path).read_bytes()).decode()} for path in images]
    parts.append({'type': 'text', 'text': prompt})
    body = {'model': MODEL, 'input': parts,
            'response_format': {'type': 'video', 'duration': f'{seconds}s',
                                'aspect_ratio': aspect, 'resolution': resolution}}
    if images:
        task = 'image_to_video' if frame else 'reference_to_video'
        body['generation_config'] = {'video_config': {'task': task}}
    payload = json.dumps(body).encode()

    vresp = None
    vertex_fb = ''
    if has_vertex:
        proj = imgapi.vertex_project()
        submitted = False
        try:
            tok = imgapi.vertex_access_token()
            submitted = True
            vresp = imgapi.post(
                f'{imgapi.VERTEX_BASE}/v1beta1/projects/{proj}/locations/global/interactions',
                {'Authorization': 'Bearer ' + tok, 'x-goog-user-project': proj},
                payload, attempts=1, timeout=300,
            )
            if _extract_mp4(vresp, out):
                return {'provider': 'vertex', 'model': MODEL, 'key_label': 'vertex',
                        'duration_sec': int(seconds), 'renderer_name': VERTEX_NAME}
            if not (keys and isinstance(vresp, dict) and vresp.get('status') in ('failed', 'cancelled')):
                raise imgapi.Failed(_fail_msg('Vertex AI 未交付有效 MP4', vresp))
            vertex_fb = _fail_msg('Vertex AI 失败', vresp)
            print('videoapi vertex->gemini fallback:', vertex_fb, flush=True)
        except imgapi.Failed as exc:
            # Fall back to Gemini Developer API only when rejected pre-charge (or token mint failed before POST).
            if not (keys and (not submitted or exc.code in (400, 401, 403, 404, 429, 500, 502, 503))):
                raise
            vertex_fb = imgapi.scrub(f'HTTP {exc.code}: {exc}')[:140]
            print('videoapi vertex->gemini fallback:', vertex_fb, flush=True)

    if not keys:
        raise imgapi.Failed(_fail_msg('Vertex AI 未交付有效 MP4', vresp))
    response = None
    used_label = 'primary'
    for idx, (label, key) in enumerate(keys):
        try:
            response = imgapi.post(imgapi.GEMINI_BASE + '/interactions', {'x-goog-api-key': key},
                                   payload, attempts=1, timeout=300)
            used_label = label
            break
        except imgapi.Failed as exc:
            # Rotate to the next project key only on confirmed pre-charge auth/quota rejection.
            if idx + 1 < len(keys) and exc.code in (401, 403, 429):
                continue
            raise
    if _extract_mp4(response, out):
        out_meta = {'provider': 'gemini', 'model': MODEL, 'key_label': used_label,
                    'duration_sec': int(seconds), 'renderer_name': NAME}
        if vertex_fb:
            out_meta['vertex_fallback'] = vertex_fb
        return out_meta
    raise imgapi.Failed(_fail_msg('Gemini API 未交付有效 MP4', response))
