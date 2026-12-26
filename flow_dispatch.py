"""Shared admission for two Ego Lite projects on one real Flow account.

The worker's two consumers share the same SQLite queue. The SSH bridge runs
in separate processes, so final submission permission is serialized by the
same BEGIN IMMEDIATE transaction as the ticket state change.
"""
import json
import os
import random
import re

import flow_retry
import flow_pages
import guest_video
import server


def paired(profile):
    """Explicit opt-in per installation. Never clone a login or count its balance twice."""
    if not profile or profile != os.environ.get('H3_FLOW_EGO_PROFILE'):
        return False
    setting = os.getenv('H3_FLOW_EGO_WORKERS')
    if setting is None:
        try:
            setting = (server.DATA / 'flow-ego-workers').read_text().strip()
        except (OSError, UnicodeError):
            return False
    return setting == '2'


def compatible(job):
    if guest_video.pinned(job):
        return guest_video.valid(job)
    return (job['engine'] in ('flow', 'auto', None) and job['visitor'] is None
            and job['quality'] not in ('refine_pro', 'refine_upscale')
            and (job['precision'] != 'image-bf16' or bool(json.loads(job['refs'] or '[]'))))


def live_checks():
    """Monitored lanes verify the bound editor before every claim and again before clicking."""
    return flow_pages.directory(server.DATA).exists()


def probe_lane(job):
    """Only a private owner video check can name a specific resident editor."""
    if (job['visitor'] is None and job['archived'] and job['strict_flow'] and
            job['engine']=='flow' and job['precision']=='quantized'):
        match = re.fullmatch(r'feimu-probe-([AB])-[0-9a-f]{32}', job['request'] or '')
        if match:
            return 1 if match[1]=='A' else 2
    return None


def _balance(c, profile):
    row = c.execute('SELECT accounts FROM flow_status WHERE id=1').fetchone()
    return next((a.get('credits') for a in json.loads(row[0] or '[]')
                 if a.get('name') == profile and a.get('online')), None) if row else None


def admit(c, job, wid, lane, pacer, now):
    """Return the assigned worker ID, or None to leave the queue head untouched."""
    profile = wid.removeprefix('flow:')
    if lane not in (1, 2):
        raise ValueError('Invalid browser worker')
    status = pacer.slot_status(profile)
    if not status['ready']:
        return None
    live = c.execute("""SELECT wid FROM jobs WHERE renderer='flow' AND state='running'
                        AND wid IN (?, 'flow:ego')""", (wid,)).fetchall()
    if len(live) >= 2 or any(r['wid'] != 'flow:ego' for r in live):
        return None
    resident = paired(profile) and compatible(job)
    pages = flow_pages.status(server.DATA, now) if resident else None
    if (guest_video.pinned(job) or probe_lane(job)) and (not resident or pages is None):
        return None
    hold = c.execute('SELECT until_ts,review FROM flow_holds WHERE profile=?', (profile,)).fetchone()
    if hold and (hold['until_ts'] > now or (pages is None and hold['review'] and (live or lane == 2))):
        return None
    if not resident:
        return wid if lane == 1 and not live else None
    if pages is not None and pages.get(lane) != 'ready':
        return None
    # An offline resident pair must not fall back to a driver that creates
    # unrelated projects. Leave the untouched job queued during the backoff.
    offline = c.execute("""SELECT 1 FROM flow_handoffs WHERE profile=? AND reason='parallel'
        AND state='expired' AND result='unclaimed' AND created>? LIMIT 1""",
        (profile, now-600)).fetchone()
    if offline:
        return None
    # At startup the primary also launches the first balance refresh. Starting
    # a video here can block that refresh until the grant has already failed.
    if job['precision'] != 'image-bf16' and type(_balance(c, profile)) is not int:
        return None
    limit = status['hourly_limit']
    if limit and status['hourly_used'] + len(live) >= limit:
        return None
    return 'flow:ego'


def dispatch_policy(pacer):
    # Read worker-side settings here. The SSH bridge has no service environment.
    return dict(gap=pacer.min_gap_sec + random.randint(0, pacer.jitter_sec),
                hourly=pacer.max_per_hour, cooldown=pacer.waf_cooldown_sec)


def check_new(c, job, profile, packet, now):
    """Close the race between the two preflight checks and ticket creation."""
    from flow_cli import ClipDeliveryError
    key = packet['input_hash']
    if flow_retry.blocked_until(c, key, profile, now, requested_at=job['created']):
        raise ClipDeliveryError(flow_retry.PENDING)
    if c.execute("""SELECT 1 FROM flow_handoffs WHERE profile=? AND input_hash=?
            AND state IN ('pending','claimed','armed') AND expires>? LIMIT 1""",
            (profile,key,now)).fetchone():
        raise ClipDeliveryError('相同内容正在由另一个工位处理，未重复生成')
    if c.execute("""SELECT COUNT(*) FROM flow_handoffs WHERE profile=?
            AND state IN ('pending','claimed','armed') AND expires>?""",(profile,now)).fetchone()[0] >= 2:
        raise ClipDeliveryError('网页工位已满，未提交生成')


def reserve(c, row, packet, req, now):
    """Called only after all lease, account, hold and price checks. No sleeps under a lock."""
    policy = packet.get('dispatch')
    if not policy:
        if row['reason']=='parallel':
            raise ValueError('missing submission policy')
        return 0
    profile = row['profile']
    if not req.get('project') or c.execute("""SELECT 1 FROM flow_handoffs WHERE profile=?
            AND id!=? AND state='armed' AND json_extract(payload,'$.project')=? LIMIT 1""",
            (profile,row['id'],req['project'])).fetchone():
        raise ValueError('missing or shared project')
    if c.execute("""SELECT 1 FROM flow_handoffs WHERE profile=? AND input_hash=? AND id!=?
            AND state='armed' AND expires>?""",(profile,row['input_hash'],row['id'],now)).fetchone():
        raise ValueError('already submitted')
    # Count every grant, including lost replies, across restarts. Older non-Ego
    # renders are accounted for by the worker's shared, seeded pacer.
    previous, used = c.execute("""SELECT MAX(armed_at),COUNT(*) FROM flow_handoffs
        WHERE profile=? AND armed_at>?""", (profile,now-3600)).fetchone()
    if policy['hourly'] and used >= policy['hourly']:
        raise ValueError('hourly limit')
    if req['quote'] > 0:
        credits = _balance(c, profile)
        reserved = c.execute("""SELECT COALESCE(SUM(quote),0) FROM flow_handoffs
            WHERE profile=? AND state='armed' AND expires>?""", (profile,now)).fetchone()[0]
        if type(credits) is not int or reserved + req['quote'] > credits:
            raise ValueError('insufficient unreserved credits')
    if previous and policy['gap']:
        # Timestamps are integral. Round up so a second boundary cannot shorten the interval.
        return max(0, previous + policy['gap'] + 1 - now)
    return 0


def mark_restriction(c, row, now):
    """Keep page signals on the exact ticket. Legacy drivers still need the account review."""
    if row['reason']=='parallel' and live_checks():
        # Persist even through operator handoff. A held ticket can report an
        # existing delivery, but it can never request a click.
        c.execute("UPDATE flow_handoffs SET payload=json_set(payload,'$.page_blocked',1) WHERE id=?",
                  (row['id'],))
        return
    policy = json.loads(row['payload']).get('dispatch', {})
    delay = policy.get('cooldown',0)
    if row['mode']=='check' and row['reason']=='recheck':
        delay = max(60, delay)
    c.execute("""INSERT INTO flow_holds(profile,until_ts,review) VALUES(?,?,1)
        ON CONFLICT(profile) DO UPDATE SET until_ts=MAX(until_ts,excluded.until_ts),review=1""",
        (row['profile'],now+delay+1))


def defer_review(job, profile, cooldown):
    """After withdrawal, only an untouched resident order can wait for another read-only check."""
    if job.get('ego_lane') not in (1,2):
        return False
    with server.db() as c:
        now = server.now()
        # Never turn a late receipt, a cancellation or a changed lease into a new attempt.
        if not c.execute("""SELECT 1 FROM jobs j JOIN flow_handoffs h ON h.job=j.id AND h.lease=j.lease
                WHERE j.id=? AND j.lease=? AND j.state='running' AND j.wid='flow:ego' AND j.deadline>?
                AND h.profile=? AND h.mode='check' AND h.reason='recheck' AND h.state IN ('stopped','expired')
                AND h.armed_at IS NULL""",(job['id'],job['lease'],now,profile)).fetchone():
            return False
        # An absent operator or an uncertain page must not drain the queue either.
        held = c.execute("""UPDATE flow_holds SET until_ts=MAX(until_ts,?)
                            WHERE profile=? AND review=1""",(now+max(60,cooldown)+1,profile))
        if not held.rowcount:
            return False
        return not c.execute("""SELECT 1 FROM flow_handoffs
                WHERE job=:job AND (armed_at IS NOT NULL OR mode!='check' OR state NOT IN ('stopped','expired','checked'))
            UNION ALL SELECT 1 FROM usage_events WHERE job_id=:job AND action IN ('render_video','render_image')
            UNION ALL SELECT 1 FROM shot_checkpoints WHERE job=:job
            UNION ALL SELECT 1 FROM video_api_attempts WHERE job=:job LIMIT 1""",{'job':job['id']}).fetchone()
