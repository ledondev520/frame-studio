"""Resident-only guest videos. Selection is server-side, recorded once per job."""
import json
from pathlib import Path

import director


def enabled(data):
    # Explicit per-installation consent to spend the resident account's Flow credits.
    return (Path(data) / 'guest-flow-only').is_file()


def pinned(job):
    return job is not None and 'guest_flow' in job.keys() and job['guest_flow'] == 1


def select(data, visitor, existing, engine, precision, fail):
    """Replaying an accepted request must never re-route the original job."""
    if existing:
        if pinned(existing) and engine == 'auto':
            return 'flow', True
        return engine, pinned(existing)
    if visitor is None or not enabled(data):
        return engine, False
    if engine not in ('auto', 'flow') or precision != 'quantized':
        fail(409, '访客视频仅使用 Flow，请选择自动生成。未提交其他通道。')
    return 'flow', True


def valid(job):
    return (pinned(job) and job['visitor'] is not None and job['renderer'] == 'flow'
            and job['engine'] == 'flow' and job['strict_flow'] == 1
            and job['precision'] == 'quantized' and job['quality'] != 'refine_upscale')


def check_refs(c, visitor, refs, frame, shots, fail):
    """Every reference crossing into a shared editor must belong to this visitor."""
    ids = set(refs)
    if frame:
        ids.add(frame)
    for shot in shots or []:
        ids.update(shot.get('refs') or [])
        ids.update(shot[k] for k in ('frame', 'end_frame') if shot.get(k))
    if ids:
        placeholders = ','.join('?' for _ in ids)
        count = c.execute(f'SELECT COUNT(*) FROM ref_owners WHERE visitor=? AND id IN ({placeholders})',
                          (visitor, *ids)).fetchone()[0]
        if count != len(ids):
            fail(400, '请使用当前访客上传的素材，本次未提交。')


def remaster(src, note, fail):
    """Use the approved source's original shots and local instructions, no metered planner."""
    shots = json.loads(src['shots'] or '[]')
    if not shots:
        seconds = src['seconds'] or 0
        if seconds not in director.ALLOWED_SECONDS:
            fail(400, '源片没有可复用的分镜，请用直接生成。')
        shots = [dict(prompt=src['brief'] or src['prompt'], seconds=n) for n in director.flow_split(seconds)]
    if (len(shots) > 12 or any(not shot.get('prompt') or not 3 <= shot.get('seconds', 0) <= 15
                              for shot in shots) or sum(shot['seconds'] for shot in shots) > 120):
        fail(400, '当前分镜不适用 Flow 重拍，请用直接生成。')
    for shot in shots:
        shot['prompt'] += '\n保持原有构图与角色一致。' + (note or '改善光影、细节和动作连贯性。')
    return shots, '使用原分镜和精修要求在 Flow 重拍', None
