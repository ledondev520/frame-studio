"""Per-attempt Flow reconciliation. Only the private operator can attest to an empty project."""
import json
import os
from pathlib import Path
import re
import sqlite3

WINDOW = 24 * 60 * 60
PENDING = '上次生成结果还未确认，为避免重复生成，暂不能重试。'
CONFIRMED = '已核实本次未生成，可以手动重试。'
ACTIVE = '相同的图片正在生成或排队，请勿重复提交。'


def blocked_until(c, key, profile, now, *, requested_at=None):
    # A receipt clears only its own stopped handoff, never another attempt with the same input.
    row = c.execute("""SELECT MAX(h.created) FROM flow_handoffs h
        WHERE h.input_hash=? AND h.profile=? AND h.created>?
          AND h.state!='returned' AND (h.armed_at IS NOT NULL OR h.mode='recover')
          AND NOT (h.state='stopped' AND EXISTS
              (SELECT 1 FROM flow_no_output n WHERE n.ticket=h.id AND n.checked<=?))""",
        (key, profile, now - WINDOW, now if requested_at is None else requested_at)).fetchone()
    return row[0] + WINDOW if row[0] is not None else 0


def image_hold(c, jid, now):
    keys = c.execute("""SELECT input_hash,profile FROM flow_handoffs
            WHERE job=? AND input_hash IS NOT NULL AND created>?""", (jid, now - WINDOW))
    return max((blocked_until(c, key, profile, now) for key, profile in keys), default=0)


def inputs_only(job, row, project):
    """Corroborate the operator's two complete project checks with the local driver journal."""
    path = Path(os.environ.get('H3_FLOW_HOME', '/var/lib/h3-flow')) / 'gflow.db'
    count = len(json.loads(job['refs'] or '[]'))
    if (not count or job['precision'] != 'image-bf16' or row['mode'] != 'recover'
            or row['reason'] != 'timeout' or row['armed_at'] is not None):
        return False
    prompt = json.loads(job['shots'])[0]
    prompt = prompt.get('h3_prompt') or prompt['prompt']
    try:
        db = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=2)
        try:
            db.execute('BEGIN')
            ops = db.execute("""SELECT command,status,error_type,profile_name,prompt,
                    CAST(strftime('%s',completed_at) AS INT),flow_operation_id,flow_batch_id
                FROM operations WHERE flow_project_id=?""", (project,)).fetchall()
            assets = db.execute("""SELECT profile_name,kind,status,model,flow_media_generation_id
                FROM assets WHERE flow_project_id=?""", (project,)).fetchall()
        finally:
            db.close()
    except (OSError, sqlite3.Error):
        return False
    uploads = [op for op in ops if op[0] == 'image upload']
    attempts = [op for op in ops if op[0] != 'image upload']
    if len(attempts) != 1 or len(uploads) != count or len(assets) != count:
        return False
    op = attempts[0]
    return (op[:5] == ('image i2i', 'failed', 'transport-timeout', row['profile'], prompt)
            and op[5] is not None and 0 <= row['created'] - op[5] <= 15
            and op[6:] == (None, None)
            and all(u[1:4] == ('succeeded', None, row['profile']) for u in uploads)
            and all(a == (row['profile'], 'image', 'ready', None, None) for a in assets))


def confirm(c, row, req, now, *, retrospective=False):
    """Caller holds the write transaction and checked the live lease or a stopped original."""
    evidence = req.get('evidence')
    project = req.get('project') or ''
    packet = json.loads(row['payload'])
    if (not row['input_hash'] or req.get('input_hash') != row['input_hash']
            or req.get('account') != row['profile'] or req.get('ticket') != row['id']
            or not re.fullmatch('[a-zA-Z0-9_-]{8,160}', project)
            or req.get('no_output') is not True or req.get('no_pending') is not True
            or row['source'] or row['digest'] or row['created'] <= now - WINDOW):
        raise ValueError('Unverified original')
    job = c.execute("""SELECT * FROM jobs WHERE id=? AND renderer='flow'
        AND (visitor IS NULL OR (guest_flow=1 AND visitor=? AND engine='flow' AND strict_flow=1
            AND precision='quantized' AND lease=? AND wid='flow:ego'))
        AND media_sha IS NULL AND result IS NULL""", (row['job'],packet.get('_visitor'),row['lease'])).fetchone()
    if not job or (job['precision'] == 'image-bf16' and c.execute(
            "SELECT 1 FROM usage_events WHERE job_id=? AND action='render_image'", (row['job'],)).fetchone()):
        raise ValueError('Inconsistent job or delivery')
    if retrospective:
        # Separate reconciliation of an already closed case. Never revive its old lease or click.
        if (row['state'] != 'stopped' or row['result'] != 'no-match' or job['state'] != 'failed'
                or evidence != 'inputs-only' or job['lease'] is not None):
            raise ValueError('Not a stopped, unmatched original')
    elif (project != packet.get('project') or job['state'] != 'running' or not (
            (row['mode'] == 'recover' and row['state'] == 'claimed' and row['reason'] == 'timeout')
            or (row['mode'] == 'submit' and row['state'] == 'armed' and row['armed_at'] is not None))):
        raise ValueError('Missing original project or ineligible attempt')
    if evidence != 'failed' and not (evidence == 'inputs-only' and packet.get('cap', 0) == 0
                                     and inputs_only(job, row, project)):
        raise ValueError('No conclusive evidence')
    c.execute("INSERT INTO flow_no_output(ticket,checked,evidence) VALUES(?,?,?)",
              (row['id'], now, evidence))
    if retrospective:
        c.execute("UPDATE jobs SET message=?,updated=? WHERE id=?", (CONFIRMED, now, row['job']))
    else:
        c.execute("UPDATE flow_handoffs SET state='stopped',result='not-generated' WHERE id=?", (row['id'],))
    return 'CONFIRMED_EMPTY'


def can_retry_image(job):
    return (job['state'] == 'failed' and job['visitor'] is None and job['renderer'] == 'flow'
            and job['precision'] == 'image-bf16' and job['engine'] == 'flow'
            and job['quality'] not in ('refine_pro', 'refine_upscale') and bool(job['refs']))


def active_image(c, job, request=None):
    # Old jobs may carry a different model. A new retry uses the same actual
    # prompt, aspect and ordered references regardless of that stored label.
    shots = json.loads(job['shots'] or '[]')
    if not shots:
        return False
    prompt = shots[0].get('h3_prompt') or shots[0]['prompt']
    return c.execute("""SELECT 1 FROM jobs WHERE visitor IS NULL AND engine='flow'
        AND state IN ('queued','running','planning') AND precision='image-bf16'
        AND aspect=? AND (? IS NULL OR request IS NOT ?) AND json(refs)=json(?)
        AND COALESCE(NULLIF(json_extract(shots,'$[0].h3_prompt'),''),json_extract(shots,'$[0].prompt'))=?
        LIMIT 1""", (job['aspect'], request, request, job['refs'], prompt)).fetchone() is not None


def image_request(c, data, visitor, now, fail):
    """Load the original private references server-side. Keep every normal creation check."""
    jid = data.get('retry_image')
    if visitor is not None or not isinstance(jid, str) or not re.fullmatch('[a-f0-9]{32}', jid):
        fail(404, '没有此图片任务')
    if not isinstance(data.get('request_id'), str):
        fail(400, '请求编号无效')
    job = c.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone()
    if not job or not can_retry_image(job):
        fail(404, '没有此图片任务')
    if active_image(c, job, data['request_id']):
        fail(409, ACTIVE)
    if image_hold(c, jid, now):
        fail(409, PENDING)
    shot = json.loads(job['shots'])[0]
    refs = json.loads(job['refs'])
    if not refs:
        fail(400, '参考图无效或已过期，请重新上传')
    return dict(request_id=data.get('request_id'), kind='image', engine='flow',
                prompt=shot.get('h3_prompt') or shot['prompt'], refs=refs,
                aspect=job['aspect'], seconds=0)
