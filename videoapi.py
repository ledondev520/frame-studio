"""Gemini Interactions video generation for the owner's failed Flow shots."""
import base64
import binascii
import io
import json
from pathlib import Path

import imgapi
import media

MODEL = 'gemini-omni-1.2-flash'
NAME = 'Gemini API · Omni 1.2 Flash'


def render(prompt, seconds, aspect, resolution, frame, references, out):
    keys = imgapi.rotated_gemini_keys()
    if not keys:
        raise imgapi.Unavailable('未配置 Gemini 视频 API')
    if len(references) > 6:
        raise imgapi.Unavailable('Gemini 视频 API 最多支持 6 张参考图')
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
    if response and response.get('status') == 'completed':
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
                    return {'provider': 'gemini', 'model': MODEL, 'key_label': used_label, 'duration_sec': int(seconds)}
    raise imgapi.Failed('Gemini API 未交付有效 MP4，请核对本次生成记录')
