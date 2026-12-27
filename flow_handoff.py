"""One job, one server lease. T3 gets a wake signal only, never the job or its files."""
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import time
import urllib.request

import db_runtime
import flow_dispatch
import flow_retry
import guest_video
import server


def enabled(profile):
    return bool(profile and profile == os.environ.get('H3_FLOW_EGO_PROFILE'))


def eligible(job, profile):
    return (enabled(profile) and job is not None and 'visitor' in job.keys()
            and job['renderer'] == 'flow' and flow_dispatch.compatible(job)
            and (not guest_video.pinned(job) or (flow_dispatch.paired(profile)
                 and job['wid'] == 'flow:ego' and 'ego_lane' in job.keys() and job['ego_lane'] in (1,2)))
            and job['state'] == 'running' and bool(job['lease']))


def local_delay(pacer, profile):
    """Only worker-local throttling. Don't dispatch for normal short inter-request spacing."""
    if not enabled(profile) or pacer.waf_remaining(profile) > 0:
        return False
    st = pacer.slot_status(profile)
    return not st['ready'] and st['wait_sec'] >= max(1, int(os.environ.get('H3_FLOW_EGO_MIN_WAIT', '30')))


def pre_submit(code, error):
    # No-charge is necessary but insufficient. Never infer submission safety from a timeout.
    if error.get('charged') != 'no' or error.get('next_action') == 'reauth':
        return False
    if any(error.get(k) for k in ('operation_id', 'generation_status', 'submitted', 'media_id')):
        return False
    label = str(error.get('class') or '')
    detail = ' '.join(str(error.get(k) or '') for k in ('type', 'title', 'detail', 'class'))
    if re.search(r'captcha|verification|quota|unusual|policy|blocked|insufficient|credit|rate.limit|auth|refus', detail, re.I):
        return False
    return (label in ('BrowserEngineUnavailableError', 'VideoModelSelectionError', 'UiSelectorDriftError')
            or (code in (23, 27, 37) and re.search(
                r'ui-selector-drift|selector|before submit|before clicking|composer|overlay-backdrop|editor control', detail, re.I)))


def hold(profile, seconds):
    with server.db() as c:
        c.execute('''INSERT INTO flow_holds(profile,until_ts,review) VALUES(?,?,1)
                     ON CONFLICT(profile) DO UPDATE SET until_ts=MAX(until_ts,excluded.until_ts),review=1''',
                  (profile, server.now() + int(seconds) + 1))


def restore(pacer):
    with server.ro_db() as c:
        for name, until in c.execute('SELECT profile,until_ts FROM flow_holds WHERE until_ts>?', (server.now(),)):
            pacer.hold_until(name, until)


def needs_check(profile):
    with server.ro_db() as c:
        return bool(c.execute('SELECT 1 FROM flow_holds WHERE profile=? AND review=1', (profile,)).fetchone())


def fingerprint(args):
    opts = args[:-2]
    parts = [*opts[:2], args[-1]]
    for i, flag in enumerate(opts):
        if flag in ('--model','--duration','--resolution','--aspect'):
            parts.extend((flag,opts[i+1]))
        if flag in ('--ref','--initial-frame','--end-frame'):
            with open(opts[i+1],'rb') as f:
                parts.extend((flag,hashlib.file_digest(f,'sha256').hexdigest()))
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


def guard(fw, job, args, out, profile, home, started):
    from flow_cli import ClipDeliveryError, ReviewPending
    key = fingerprint(args)
    with server.ro_db() as c:
        # Already queued duplicates must not run just because the original was reconciled.
        prior = flow_retry.blocked_until(c, key, profile, started, requested_at=job['created'])
    if prior:
        raise ClipDeliveryError(flow_retry.PENDING)
    # Live editors never borrow a fresh order to review a past one.
    if 'ego_lane' in job.keys() and flow_dispatch.live_checks():
        return
    if needs_check(profile):
        if fw.PACER.waf_remaining(profile) > 0:
            raise ClipDeliveryError('Flow 风控冷却尚未结束，未提交')
        try:
            exchange(fw,job,args,out,profile,home,started,'check','recheck')
        except ClipDeliveryError:
            # exchange closes the check ticket first. No late reply may authorize this lease.
            if 'ego_lane' in job.keys() and flow_dispatch.defer_review(job,profile,fw.PACER.waf_cooldown_sec):
                raise ReviewPending() from None
            raise


def latest_project(home, profile, prompt, started):
    """Use an exact, unique operation match only. No guessing from the most recent card."""
    try:
        path = (Path(home) / 'gflow.db').resolve()
        with sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=2) as c:
            rows = c.execute("""SELECT DISTINCT flow_project_id FROM operations
                WHERE profile_name=? AND prompt=? AND CAST(strftime('%s',completed_at) AS INT)>=?
                AND flow_project_id IS NOT NULL AND command!='image upload' LIMIT 2""",
                             (profile, prompt, started)).fetchall()
        if len(rows) == 1 and re.fullmatch('[0-9a-fA-F-]{36}', rows[0][0] or ''):
            return rows[0][0]
    except (OSError, sqlite3.Error, ValueError, TypeError):
        pass
    return None


def manifest(args, mode, profile, home, started):
    opts, prompt = args[:-2], args[-1]
    if args[-2] != '--' or opts[:2] not in (['image','i2i'], ['video','i2v'], ['video','r2v'], ['video','t2v']):
        raise ValueError('Unsupported handoff')
    def get(flag, default=None):
        return opts[opts.index(flag) + 1] if flag in opts else default
    if get('--profile') != profile:
        raise ValueError('Profile mismatch')
    fields = dict(kind=args[0], method=args[1], started=started, account=profile)
    if mode == 'check':
        return fields
    fields.update(prompt=prompt, aspect=get('--aspect'), model=get('--model'), seconds=int(get('--duration', 0)),
                  resolution=get('--resolution'), cap=int(get('--max-credits', 0)), inputs=[])
    fields['input_hash'] = fingerprint(args)
    if mode == 'recover':
        fields['project'] = latest_project(home, profile, prompt, started)
    for i, flag in enumerate(opts):
        if flag not in ('--ref', '--initial-frame', '--end-frame'):
            continue
        path = Path(opts[i + 1]).resolve(strict=True)
        if not path.is_relative_to(server.DATA.resolve()) or path.suffix.lower() not in ('.jpg','.jpeg','.png','.webp'):
            raise ValueError('Invalid input path')
        fields['inputs'].append({'role': flag[2:], 'path': str(path)})
    if fields['kind'] == 'image' and not fields['inputs']:
        raise ValueError('No reference')
    return fields


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def signal(ticket):
    url = (server.KEYS / 'flow-ego-hook').read_text().strip()
    if not url.startswith('https://relay.t3.codes/'):
        raise ValueError('Invalid signal endpoint')
    body = json.dumps({'event': 'feimu.flow.handoff.v1', 'delivery': ticket}).encode()
    req = urllib.request.Request(url, body, {'Content-Type': 'application/json',
                                            'User-Agent': 'Feimu-Studio/1.0 (Flow Handoff)'})
    with urllib.request.build_opener(NoRedirect).open(req, timeout=8) as response:
        return 200 <= response.status < 300


def create(job, profile, mode, reason, payload, ttl):
    from flow_cli import LeaseLost
    ticket, now = secrets.token_hex(16), server.now()
    if mode not in ('submit','recover','check') or not eligible(job, profile):
        raise ValueError('Ineligible handoff')
    with server.db() as c:
        if guest_video.pinned(job):
            if (mode != 'submit' or reason != 'parallel' or payload.get('kind') != 'video'
                    or payload.get('account') != profile or payload.get('lane') != job['ego_lane']
                    or not payload.get('dispatch') or not flow_dispatch.live_checks()):
                raise ValueError('Invalid guest video handoff')
            # Keep the binding on the private server. Never forward a guest identifier.
            payload = dict(payload, _visitor=job['visitor'])
        if mode == 'submit':
            flow_dispatch.check_new(c, job, profile, payload, now)
        changed = c.execute("""UPDATE jobs SET wid='flow:ego',updated=?,deadline=? WHERE id=?
            AND state='running' AND renderer='flow' AND lease=? AND deadline>? AND visitor IS ?
            AND (visitor IS NULL AND guest_flow=0 OR (guest_flow=1 AND wid='flow:ego'
                 AND strict_flow=1 AND engine='flow' AND precision='quantized'))""",
            (now, now + 900, job['id'], job['lease'], now, job['visitor'])).rowcount
        if not changed:
            raise LeaseLost()
        c.execute("""INSERT INTO flow_handoffs(id,job,lease,profile,mode,state,reason,created,expires,payload,input_hash)
                     VALUES(?,?,?,?,?,'pending',?,?,?,?,?)""",
                  (ticket,job['id'],job['lease'],profile,mode,reason,now,now+ttl,json.dumps(payload),payload.get('input_hash')))
    return ticket


def exchange(fw, job, args, out, profile, home, started, mode, reason):
    """Wait under the original worker lease so publishing, stitching and accounting stay unchanged."""
    from flow_cli import ClipDeliveryError, LeaseLost, Unclaimed
    ticket = None
    try:
        packet = manifest(args, mode, profile, home, started)
        if mode == 'check' and 'ego_lane' in job.keys():
            packet['lane'] = job['ego_lane']
            packet['dispatch'] = dict(cooldown=fw.PACER.waf_cooldown_sec)
        if reason == 'parallel':
            packet['dispatch'] = flow_dispatch.dispatch_policy(fw.PACER)
            packet['lane'] = job['ego_lane']
        ttl = 480 if mode == 'check' else 1200
        ticket = create(job, profile, mode, reason, packet, ttl)
        msg = {'check':'Ego Lite 正在核对 Flow 账号状态', 'recover':'Ego Lite 只查原作品，不会重新生成',
               'submit':'Ego Lite 正在接管尚未提交的任务'}[mode]
        start = time.monotonic()
        next_beat = next_signal = 0
        signals = 0
        helping = False
        monitored = reason=='parallel' and flow_dispatch.live_checks()
        if reason=='parallel' and db_runtime.notify_wake(server.DATA,'flow-ego-'+str(packet['lane'])):
            # An idle SSH listener can claim immediately. Keep the ordinary
            # webhook if the connection was stale or the operator is absent.
            next_signal = start + 6
        while not fw._stopping.is_set():
            now = time.monotonic()
            if now >= next_beat:
                fw.beat(job, msg=msg)
                next_beat = now + 15
            with server.ro_db() as c:
                r = c.execute('SELECT state,expires,result,digest,armed_at FROM flow_handoffs WHERE id=?', (ticket,)).fetchone()
            if r['state'] == 'returned':
                artifact = server.DATA / 'flow-inbox' / ticket
                with artifact.open('rb') as f:
                    if hashlib.file_digest(f, 'sha256').hexdigest() != r['digest']:
                        raise ValueError('Changed artifact')
                os.replace(artifact, out)
                fw.PACER.note_call(profile)
                return out
            if r['state'] == 'checked' and mode == 'check':
                return True
            if r['state'] == 'stopped':
                if r['result'] == 'not-generated':
                    raise ClipDeliveryError(flow_retry.CONFIRMED)
                if r['result'] in ('no-match', 'uncertain') and (mode == 'recover' or r['armed_at'] is not None):
                    raise ClipDeliveryError(flow_retry.PENDING)
                if r['result'] in ('restricted', 'auth') and mode != 'check' and not monitored:
                    delay = fw.PACER.note_waf(profile)
                    hold(profile, delay)
                raise ClipDeliveryError('网页接管未完成，请核对原任务，勿重复创建（' + r['result'] + '）')
            if monitored and r['state']=='expired' and r['result']=='page-offline' and r['armed_at'] is None:
                raise Unclaimed()
            if monitored and r['state']=='expired' and r['result']=='input-lost' and r['armed_at'] is None:
                # Only an unfinished transfer before the browser start handshake.
                # Never replay a prior shot or loop on a broken reference.
                with server.ro_db() as c:
                    blocked=c.execute("""SELECT 1 FROM flow_handoffs WHERE job=? AND id!=?
                        AND (armed_at IS NOT NULL OR result='input-lost' OR mode='recover') LIMIT 1""",
                        (job['id'],ticket)).fetchone()
                if not blocked:
                    raise Unclaimed()
                raise ClipDeliveryError('参考素材传输中断，已保留原单，请核对进度。')
            if reason=='parallel' and r['state']=='pending' and now-start >= (65 if monitored else 240):
                with server.db() as c:
                    # An operator can win this race. Only an untouched ticket
                    # can be withdrawn and sent back to the original queue.
                    withdrawn = c.execute("""UPDATE flow_handoffs SET state='expired',result=?
                                 WHERE id=? AND state='pending' AND armed_at IS NULL""",
                                 ('page-offline' if monitored else 'unclaimed',ticket)).rowcount
                if withdrawn:
                    raise Unclaimed()
                continue
            if server.now() >= r['expires'] or (r['state']=='pending' and now-start >= 240):
                break
            wants_help = r['state'] in ('claimed','armed') and (r['result'] or '').startswith('assist:')
            if wants_help and not helping:
                helping, signals, next_signal = True, 0, 0
            if ((r['state']=='pending' and not monitored) or wants_help) and signals < 3 and now >= next_signal:
                signals += 1
                try:
                    if signal(ticket+'-help' if wants_help else ticket):
                        signals = 3
                except (OSError, ValueError) as error:
                    # No URL or response body in logs: the relay URL is itself a credential.
                    print('flow handoff wake failed', type(error).__name__, getattr(error, 'code', ''), flush=True)
                next_signal = now + 25
            fw._stopping.wait(2)
        raise ClipDeliveryError('网页接管等待超时或已停止，请核原单，勿重复生成')
    except (ClipDeliveryError, LeaseLost):
        raise
    except Exception as e:
        raise ClipDeliveryError('网页接管暂不可用，请核原单，勿重复生成（' + type(e).__name__ + '）') from None
    finally:
        if ticket:
            with server.db() as c:
                c.execute("""UPDATE flow_handoffs SET payload='{}',
                    state=CASE WHEN state IN ('pending','claimed','armed') THEN 'expired' ELSE state END
                    WHERE id=?""", (ticket,))


def review_refusal(fw, job, args, out, profile, home, started):
    """One read-only check now and another after cooldown. Only the original driver may resume."""
    from flow_cli import ClipDeliveryError
    exchange(fw, job, args, out, profile, home, started, 'check', 'refusal')
    while True:
        rem = fw.PACER.waf_remaining(profile)
        if rem <= 0:
            break
        fw.beat(job, msg='Flow 账号冷却中，结束后将再次核对')
        if fw._stopping.wait(min(rem, 20)):
            raise ClipDeliveryError('账号复查已停止，请核对原任务')
    exchange(fw, job, args, out, profile, home, started, 'check', 'recheck')
