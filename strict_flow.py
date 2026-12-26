"""Admission and same-job generation receipts for pinned generation routes."""
import json
import re
from pathlib import Path

PROVIDERS = frozenset(('flow', 'vertex', 'gemini', 'openai'))
# One image model for the entire Flow route, including legacy clients and remasters.
IMAGE_MODEL = 'nano3'
IMAGE_NAME = 'Flow Nano Banana 3'


def available(data, now, capability='strict_flow'):
    """An old renderer can still be draining after the HTTP service was upgraded."""
    try:
        hb = json.loads((Path(data) / '.flow-heartbeat.json').read_bytes())
        return (isinstance(hb, dict) and hb.get(capability) is True
                and type(hb.get('pid')) is int and hb['pid'] > 0
                and type(hb.get('seen')) is int and 0 <= now - hb['seen'] < 30)
    except (OSError, ValueError, TypeError):
        return False


def receipt(c, row):
    """Read only the generation ledger, never infer a provider from renderer, GPU or a credit quote."""
    requested = row['engine'] or 'auto'
    if requested not in ('flow', 'vertex', 'image-api', 'banana3', 'openai'):
        return {}
    image = row['precision'] == 'image-bf16'
    action = 'render_image' if image else 'render_video'
    providers, usage = set(), []
    for provider, model, seconds, count, credits, cost in c.execute(
        'SELECT provider,model,duration_sec,image_count,flow_credits,cost_usd FROM usage_events '
        'WHERE job_id=? AND action=? ORDER BY id', (row['id'], action)
    ):
        provider = provider if provider in PROVIDERS else 'unknown'
        providers.add(provider)
        usage.append({'provider': provider, 'model': model if re.fullmatch(r'[a-zA-Z0-9_.-]{1,96}', model or '') else '',
                      'duration_sec': seconds, 'image_count': count, 'flow_credits': credits,
                      'cost_usd_estimated': cost})
    actual = 'mixed' if len(providers) > 1 else next(iter(providers), 'unknown')
    if requested != 'flow':
        allowed = {'image-api': {'openai', 'gemini'}, 'banana3': {'gemini'}}.get(requested, {requested})
        if (not image or actual not in allowed or (row['state'] == 'done' and len(usage) != 1)
                or (requested in ('image-api', 'banana3') and actual == 'gemini'
                    and usage[0]['model'] != 'gemini-nano-banana-3')):
            actual = 'unknown'
        return {'requested_engine': requested, 'actual_provider': actual, 'generation_usage': usage}
    locked = (row['renderer'] == 'flow' and row['strict_flow'] == 1
              and not providers.difference({'flow'}))
    if row['state'] == 'done':
        # A missing event (e.g. an interrupted ledger write) is not proof of an all-Flow job.
        expected = 1 if image else len(json.loads(row['shots']))
        if not expected or len(usage) != expected:
            locked = False
            if actual == 'flow':
                actual = 'unknown'
    if locked and not image and c.execute('SELECT 1 FROM video_api_attempts WHERE job=? LIMIT 1', (row['id'],)).fetchone():
        locked = False
    return {'requested_engine': requested, 'actual_provider': actual, 'strict_flow': locked,
            'generation_usage': usage}
