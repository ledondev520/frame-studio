"""Pin new image orders to the API pool before enqueueing. No browser fallback."""
import os
from pathlib import Path

import imgapi
import strict_flow

AUTO = 'image-api'
BANANA = 'banana3'
MODEL = 'gemini-nano-banana-3'
ENGINES = (AUTO, BANANA)
PINNED = (*ENGINES, 'openai')
LABELS = {AUTO: 'OpenAI / Nano Banana 3', BANANA: 'Gemini API · Nano Banana 3'}
# Multiples of 16, preserving the requested aspect for both edits and generations.
SIZES = {'1:1': '1024x1024', '4:3': '1344x1008', '3:4': '1008x1344',
         '16:9': '1536x864', '9:16': '864x1536'}


def enabled(data):
    # Shared with the web service. Enable only after the new worker is live.
    return (Path(data) / 'image-api-only').is_file()


def ready(data, now, engine):
    return strict_flow.available(data, now, 'banana3' if engine == BANANA else 'image_api')


def health(data, now):
    active = enabled(data)
    return dict(image_api_only=active, image_api=ready(data, now, AUTO),
                banana3=ready(data, now, BANANA),
                text_image_vertex_only=not active and os.getenv('H3_TEXT_IMAGE_VERTEX_ONLY') == '1')


def resolve(data, engine, refs, existing, fail):
    # The first accepted route wins even if the policy changed since the POST.
    if existing:
        old = existing['engine'] or 'auto'
        if engine == 'auto' or (engine == 'gemini' and old == BANANA):
            return old
        return engine
    if enabled(data):
        if engine == 'flow':
            fail(409, 'Flow 工位仅用于视频。请用自动图片通道新建任务，本次未转付费。')
        if engine in ('auto', AUTO):
            return AUTO
        if engine in ('gemini', BANANA):
            return BANANA
    elif engine in ENGINES:
        fail(503, '图片专用接口尚未启用，未提交生成。')
    elif os.getenv('H3_TEXT_IMAGE_VERTEX_ONLY') == '1':
        if engine == 'auto':
            engine = 'flow' if refs else 'vertex'
        if not refs and engine != 'vertex':
            fail(409, '纯文字生图只使用 Vertex AI，请选自动或 Vertex。未创建任务。')
    if engine == 'vertex' and refs:
        fail(400, '此 Vertex AI 入口仅接受纯文字生图，带参考图请选自动。')
    return engine


def _rejected(exc):
    # Credential or capacity refusal only. Do not replay an ambiguous submission
    # or switch providers in response to a content/safety refusal.
    return (exc.code in (401, 429) or
            (exc.code == 403 and exc.reason in ('invalid_api_key', 'insufficient_permissions')) or
            (exc.code == 404 and exc.reason == 'model_not_found') or
            (exc.code == 400 and exc.reason == 'billing_hard_limit_reached'))


def render(engine, prompt, aspect, refs, out, remaster):
    """One original, one receipt. Only explicit pre-generation refusals allow failover."""
    imgapi.pop_usage()
    attempts = []
    if engine != BANANA:
        attempts.extend(('openai', label, key) for label, key in imgapi.openai_keys())
    if engine != 'openai':
        attempts.extend(('gemini', label, key) for label, key in imgapi.healthy_rotated_gemini_keys())
    for provider, label, key in attempts:
        try:
            if provider == 'openai':
                raw = imgapi.openai_once(key, prompt, aspect, refs, key_label=label,
                                         quality='high' if remaster else None,
                                         size=SIZES[aspect], _attempts=1)
            else:
                raw = imgapi.gemini_once(key, prompt, aspect, refs, key_label=label, model=MODEL,
                                         image_size='2K' if remaster else None, _attempts=1)
        except imgapi.Failed as exc:
            if not _rejected(exc):
                raise
            continue
        usage = imgapi.pop_usage()
        if (not usage or usage.get('provider') != provider or usage.get('image_count') != 1 or
                usage.get('model') != (imgapi.OPENAI_MODEL if provider == 'openai' else MODEL)):
            raise imgapi.Failed('图片回执不一致，请核原单，勿重复创建')
        return usage, imgapi.save_png_bytes(raw, out)
    raise imgapi.Failed('图片接口当前无可用额度或访问权限，未占用视频工位')
