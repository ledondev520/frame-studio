"""Private, single-command SSH transport. Never routed by the HTTP server."""
import hashlib
import fcntl
from contextlib import contextmanager
import json
import math
import os
from pathlib import Path
import re
import select
import subprocess
import sys
import tempfile
import time

import db_runtime
import flow_dispatch
import flow_pages
import flow_retry
import server
import strict_flow


REASONS = ('restricted','auth','no-match','uncertain','model','quote','input','download','validation','unavailable')
LIVE = """SELECT h.* FROM flow_handoffs h JOIN jobs j ON j.id=h.job AND j.lease=h.lease
          WHERE j.state='running' AND j.wid='flow:ego'
          AND ((j.visitor IS NULL AND j.guest_flow=0)
            OR (j.guest_flow=1 AND j.visitor=json_extract(h.payload,'$._visitor')
                AND j.precision='quantized' AND j.renderer='flow' AND j.engine='flow' AND j.strict_flow=1
                AND h.mode='submit' AND h.reason='parallel' AND json_extract(h.payload,'$.kind')='video'
                AND json_extract(h.payload,'$.lane') IN (1,2)
                AND json_extract(h.payload,'$.account')=h.profile))
          AND j.deadline>? AND h.expires>?"""
LIMIT = 256 * 1024**2


def require(condition, message='stale or invalid request'):
    if not condition:
        raise ValueError(message)


def live(c, ticket, states):
    now = server.now()
    row = c.execute(LIVE+' AND h.id=?', (now, now, ticket)).fetchone()
    require(row and row['state'] in states)
    return row


def pending(c, lane=None):
    now = server.now()
    match = ""
    values = [now, now]
    if lane is not None:
        require(type(lane) is int and lane in (1,2))
        match = """ AND h.mode='submit' AND h.reason='parallel'
                    AND json_extract(h.payload,'$.lane')=?"""
        values.append(lane)
    elif flow_pages.directory(server.DATA).exists():
        # Monitored tickets must pass the assigned editor's live check.
        # An already-claimed assist is handled separately by claim().
        match = " AND h.reason!='parallel'"
    if lane is None:
        match += " AND j.guest_flow=0"
    return c.execute(LIVE+" AND h.state='pending'"+match+" ORDER BY h.created LIMIT 1", values).fetchone()


def claim(lane=None, operator=False):
    with server.db() as c:
        if operator and lane is None:
            now = server.now()
            help_row = c.execute(LIVE+""" AND h.state IN ('claimed','armed') AND h.result LIKE 'assist:%'
                                  ORDER BY h.created LIMIT 1""",(now,now)).fetchone()
            if help_row:
                status = help_row['result'].split(':',1)[1]
                c.execute("UPDATE flow_handoffs SET result=? WHERE id=?",('operator:'+status,help_row['id']))
                return 'ASSIST:'+help_row['id']+':'+status, []
        row = pending(c,lane)
        if not row:
            return {}, []
        ticket = row['id']
        packet = json.loads(row['payload'])
        packet.pop('_visitor', None)
        packet.update(ticket=ticket, mode=row['mode'], reason=row['reason'], expires=row['expires'])
        inputs = []
        for i, item in enumerate(packet.get('inputs', [])):
            path = Path(item.pop('path'))
            require(path.resolve(strict=True).is_relative_to(server.DATA.resolve()) and not path.is_symlink())
            require(path.suffix.lower() in ('.png','.jpg','.jpeg','.webp') and 0 < path.stat().st_size <= 32*1024**2)
            item.update(name=f'input-{i}{path.suffix.lower()}', size=path.stat().st_size)
            inputs.append(path)
        c.execute("UPDATE flow_handoffs SET state='claimed',result=? WHERE id=?",
                  ('resident' if lane else None,ticket))
    return packet, inputs


def project_tag(ticket, lane, project):
    return hashlib.sha256(f'{ticket}/{lane}/{project}'.encode()).hexdigest()


def update(req):
    action, ticket = req['action'], req['ticket']
    with server.db() as c:
        row = live(c, ticket, ('claimed','armed') if action in ('stop','hold','confirm-empty') else ('claimed',))
        if action == 'hold':
            require(req.get('account') == row['profile'] and req.get('reason') in ('auth','restricted'))
            flow_dispatch.mark_restriction(c,row,server.now())
            return 'HELD'
        if action == 'confirm-empty':
            return flow_retry.confirm(c, row, req, server.now())
        if action == 'stop':
            require(req['reason'] in REASONS)
            if req['reason'] in ('restricted','auth'):
                flow_dispatch.mark_restriction(c,row,server.now())
            # The handoff payload is erased at lease end. Only retain a scoped
            # receipt for a reviewed, sealed video, never a prompt or project ID.
            if (req['reason']=='restricted' and row['reason']=='parallel' and row['mode']=='submit'
                    and row['state']=='armed' and row['result']=='operator:REVIEW_ONLY'):
                packet=json.loads(row['payload'])
                if (packet.get('kind')=='video' and packet.get('page_blocked') and
                        packet.get('lane') in (1,2) and packet.get('project')):
                    c.execute("INSERT INTO flow_project_checks(ticket,binding) VALUES(?,?)",
                              (ticket,project_tag(ticket,packet['lane'],packet['project'])))
            c.execute("UPDATE flow_handoffs SET state='stopped',result=? WHERE id=?", (req['reason'], ticket))
            return 'STOPPED'
        require(req.get('account') == row['profile'], 'wrong account')
        if action == 'checked':
            require(row['mode']=='check' and req.get('ready') is True)
            if row['reason']=='recheck':
                require(not c.execute('SELECT 1 FROM flow_holds WHERE profile=? AND until_ts>?',
                                      (row['profile'],server.now())).fetchone(), 'still cooling')
                c.execute('UPDATE flow_holds SET review=0 WHERE profile=?', (row['profile'],))
            c.execute("UPDATE flow_handoffs SET state='checked' WHERE id=?", (ticket,))
            return 'CHECKED'
        require(action=='arm' and row['mode']=='submit' and row['expires'] > server.now()+90)
        require(row['result'] in (None,'resident','operator:MANUAL'), 'check the existing submission')
        require(row['reason'] in ('driver','editor','pacing','parallel'))
        packet = json.loads(row['payload'])
        require(not packet.get('page_blocked'), 'current ticket held')
        monitored = row['reason']=='parallel' and flow_dispatch.live_checks()
        require(not c.execute("SELECT 1 FROM flow_holds WHERE profile=? AND (until_ts>? OR (review=1 AND NOT ?))",
                              (row['profile'],server.now(),monitored)).fetchone(), 'account cooling')
        if packet['kind'] == 'image':
            require(packet.get('model') == strict_flow.IMAGE_MODEL and packet['cap'] == 0, 'image model or cap mismatch')
        quote, second = req.get('quote'), req.get('confirm')
        require(type(quote) is int and type(second) is int and 0 <= quote == second <= packet['cap'], 'quote mismatch')
        require(packet['kind'] != 'video' or packet['cap'] > 0)
        delay = flow_dispatch.reserve(c,row,packet,req,server.now())
        if delay:
            return ('wait',delay)
        # Reserve before returning the permission. A lost SSH reply cannot be replayed.
        if req.get('project'):
            require(re.fullmatch('[a-zA-Z0-9_-]{8,160}', req['project']), 'invalid project')
            packet['project'] = req['project']
        c.execute("UPDATE flow_handoffs SET state='armed',armed_at=?,quote=?,payload=? WHERE id=?",
                  (server.now(),quote,json.dumps(packet),ticket))
        return 'CLICK_ONCE'


def transfer(src, dest, size):
    while size:
        block = src.read(min(size,1024**2))
        require(block, 'truncated media')
        dest.write(block)
        size -= len(block)


def validate(path, spec):
    with path.open('rb') as f:
        header = f.read(16)
    image = spec['kind']=='image'
    if image:
        require(header.startswith((b'\x89PNG\r\n\x1a\n', b'\xff\xd8\xff')) or header[8:12]==b'WEBP', 'expected image')
    else:
        require(header[4:8]==b'ftyp', 'expected MP4')
    result = subprocess.run(['ffprobe','-v','error','-protocol_whitelist','file','-select_streams','v:0',
        '-show_entries','stream=width,height,codec_name:format=duration','-of','json',str(path)],
        capture_output=True, timeout=20, check=True)
    info = json.loads(result.stdout)
    stream = info['streams'][0]
    width, height = stream['width'], stream['height']
    w, h = map(int, spec['aspect'].split(':'))
    require(256 <= min(width,height) and max(width,height) <= 8192 and
            math.isclose(width/height,w/h,rel_tol=.035), 'wrong size or aspect')
    if image:
        require(stream['codec_name'] in ('png','mjpeg','webp'))
    else:
        require(abs(float(info['format']['duration'])-spec['seconds']) <= .55, 'wrong duration')
        if re.fullmatch(r'\d+p', spec['resolution'] or ''):
            require(min(width,height)>=int(spec['resolution'][:-1]), 'wrong resolution')
    subprocess.run(['ffmpeg','-v','error','-xerror','-nostdin','-protocol_whitelist','file','-threads','1',
                    '-i',str(path),'-map','0:v:0','-f','null','-'], check=True,timeout=60,capture_output=True)


@contextmanager
def delivery_lock(ticket):
    """Serialize the receipt check and original upload, including validation and commit."""
    require(re.fullmatch('[0-9a-f]{32}',ticket))
    # Bounded lock set. Collisions only defer the transfer, never share state.
    with (server.DATA / ('.delivery-'+ticket[:2]+'.lock')).open('a') as f:
        fcntl.flock(f,fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def delivery_state(req):
    """No authorization or lease extension. Check exactly one resident result."""
    ticket, lane = req['ticket'], req['lane']
    require(type(lane) is int and lane in (1,2))
    require(re.fullmatch('[0-9a-f]{64}',req['digest']) and req.get('input_hash'))
    try:
        with delivery_lock(ticket), server.ro_db() as c:
            row=c.execute("""SELECT h.*,j.state AS job_state FROM flow_handoffs h
                JOIN jobs j ON j.id=h.job JOIN station_jobs s ON s.job=j.id AND s.lane=?
                WHERE h.id=? AND h.profile=? AND h.input_hash=? AND h.armed_at IS NOT NULL
                  AND h.mode='submit' AND h.reason='parallel'""",
                (lane,ticket,req['account'],req['input_hash'])).fetchone()
            if not row:
                return 'REVIEW'
            returned=(row['state']=='returned' and row['source']==req['source']
                      and row['digest']==req['digest'])
            if req.get('park') is True:
                # Terminal receipts only. An unconfirmed file stays on the Mac.
                expired=(row['state']=='expired' and row['job_state']=='failed'
                         and not row['source'] and not row['digest']
                         and row['result'] in ('resident','assist:RECEIPT_ONLY','operator:RECEIPT_ONLY'))
                if (expired or returned) and row['job_state'] in ('done','failed'):
                    return maintenance_state(c,row['profile'],lane,server.now())
                return 'WAIT'
            if returned:
                return 'RETURNED'
            if (row['state']!='armed' or row['result'] not in ('resident','assist:RECEIPT_ONLY')
                    or row['source'] or row['digest'] or (server.DATA/'flow-inbox'/ticket).exists()):
                return 'REVIEW'
            now=server.now()
            if not c.execute(LIVE+' AND h.id=?',(now+30,now+30,ticket)).fetchone():
                return 'REVIEW'
            packet=json.loads(row['payload'])
            if (packet.get('lane')!=lane or packet.get('project')!=req.get('project')
                    or not req.get('project') or req['source']==req['project']
                    or c.execute("""SELECT 1 FROM flow_handoffs WHERE digest=?
                        OR (profile=? AND source=?)""",(req['digest'],row['profile'],req['source'])).fetchone()):
                return 'REVIEW'
            return 'UPLOAD'
    except BlockingIOError:
        return 'WAIT'


def receive(req, src):
    with delivery_lock(req['ticket']):
        return receive_locked(req,src)


def receive_locked(req, src):
    ticket, size, source = req['ticket'], req['size'], req['source']
    require(re.fullmatch('[0-9a-f]{32}', ticket) and type(size) is int and 0<size<=LIMIT)
    require(re.fullmatch(r'[a-zA-Z0-9_-]{8,160}',source), 'expected Flow project or asset id')
    with server.ro_db() as c:
        row = live(c, ticket, ('claimed','armed'))
        require((row['mode'],row['state']) in (('submit','armed'),('recover','claimed')))
        require(req.get('account') == row['profile'] and req.get('matched') is True)
        spec = json.loads(row['payload'])
        if spec.get('project'):
            require(spec['project']==req.get('project'), 'project mismatch')
        if row['reason']=='parallel':
            require(spec.get('project') and source!=spec['project'], 'expected an individual work')
    folder = server.DATA/'flow-inbox'
    folder.mkdir(exist_ok=True,mode=0o700)
    with tempfile.NamedTemporaryFile(dir=folder,delete=False) as f:
        tmp = Path(f.name)
    try:
        with tmp.open('wb') as f:
            transfer(src, f, size)
        with tmp.open('rb') as f:
            sha = hashlib.file_digest(f, 'sha256').hexdigest()
        require(sha == req['digest'], 'file changed')
        validate(tmp, spec)
        with server.db() as c:
            live(c,ticket,(row['state'],))
            require(not c.execute("SELECT 1 FROM flow_handoffs WHERE digest=?", (sha,)).fetchone(), 'file already used')
            if row['reason']=='parallel':
                require(not c.execute("SELECT 1 FROM flow_handoffs WHERE profile=? AND source=?",
                                      (row['profile'],source)).fetchone(), 'work already used')
            os.replace(tmp, folder/ticket)
            c.execute("UPDATE flow_handoffs SET state='returned',result=NULL,digest=?,source=? WHERE id=?", (sha,source,ticket))
        return 'RETURNED'
    finally:
        tmp.unlink(missing_ok=True)


def send_packet(answer, inputs):
    print(json.dumps(answer, separators=(',',':')), flush=True)
    for file, item in zip(inputs, answer.get('inputs',[]) if inputs else []):
        with file.open('rb') as f:
            transfer(f, sys.stdout.buffer, item['size'])
    sys.stdout.buffer.flush()


def pass_to_operator(ticket, status):
    """Preserve the original lease. A lost connection can never authorize a second generation."""
    if status not in ('MANUAL','REVIEW_ONLY','STOP_ONLY','RECEIPT_ONLY'):
        status = 'RECEIPT_ONLY'
    with server.db() as c:
        c.execute("""UPDATE flow_handoffs SET result='assist:' ||
                     CASE WHEN armed_at IS NOT NULL AND ?='MANUAL' THEN 'REVIEW_ONLY' ELSE ? END
                     WHERE id=? AND state IN ('claimed','armed') AND result='resident'""",
                  (status,status,ticket))


def project_state(req):
    """Read-only maintenance check. Never grant a click, change a hold or clear a failed input."""
    now, lane = server.now(), req['lane']
    require(type(lane) is int and lane in (1,2))
    with server.ro_db() as c:
        row = c.execute("""SELECT h.*, j.state AS job_state,j.result AS output,j.media_sha
            FROM flow_handoffs h JOIN jobs j ON j.id=h.job
            WHERE h.id=? AND h.profile=? AND h.input_hash=? AND h.reason='parallel'
            AND h.mode='submit' AND h.armed_at IS NOT NULL""",
            (req['ticket'], req['account'], req['input_hash'])).fetchone()
        if not row:
            return 'REVIEW'
        if row['state']=='returned' and row['source'] and row['digest']:
            return 'DELIVERED'
        if row['state']=='armed' or row['job_state']=='running':
            return 'WAIT'
        if (row['state']!='stopped' or row['result']!='restricted' or row['job_state']!='failed'
                or row['source'] or row['digest'] or row['output'] or row['media_sha'] or row['expires']<=now):
            return 'REVIEW'
        tag=project_tag(req['ticket'],lane,req['project'])
        if not c.execute('SELECT 1 FROM flow_project_checks WHERE ticket=? AND binding=?',
                         (req['ticket'],tag)).fetchone():
            return 'REVIEW'
        return maintenance_state(c,row['profile'],lane,now)


def draft_state(req):
    """An expired client timer or a missing local click file is not proof of non-submission."""
    lane=req['lane']
    require(type(lane) is int and lane in (1,2))
    with server.ro_db() as c:
        row=c.execute("""SELECT h.profile FROM flow_handoffs h JOIN jobs j ON j.id=h.job
            WHERE h.id=? AND h.profile=? AND h.input_hash=? AND h.reason='parallel' AND h.mode='submit'
              AND h.state IN ('expired','stopped') AND h.armed_at IS NULL AND h.quote IS NULL
              AND h.source IS NULL AND h.digest IS NULL
              AND ((h.state='expired' AND h.result IN ('resident','assist:MANUAL','operator:MANUAL',
                                                       'assist:STOP_ONLY','operator:STOP_ONLY'))
                OR (h.state='stopped' AND h.result IN ('no-match','input','model','quote','unavailable')))
              AND j.state IN ('failed','cancelled') AND j.result IS NULL AND j.media_sha IS NULL""",
            (req['ticket'],req['account'],req['input_hash'])).fetchone()
        if not row:
            return 'WAIT'
        return maintenance_state(c,row['profile'],lane,server.now())


def maintenance_state(c,profile,lane,now):
    if c.execute("""SELECT 1 FROM flow_holds WHERE profile=? AND (until_ts>? OR review=1)
            UNION ALL SELECT 1 FROM flow_handoffs WHERE profile=? AND state IN ('pending','claimed','armed')
              AND (reason!='parallel' OR json_extract(payload,'$.lane') IS NOT ?) LIMIT 1""",
            (profile,now,profile,3-lane)).fetchone():
        return 'WAIT'
    status=c.execute('SELECT accounts FROM flow_status WHERE id=1 AND auth=1 AND seen>=?',(now-330,)).fetchone()
    account=next((a for a in json.loads(status[0] or '[]') if a.get('name')==profile),{}) if status else {}
    if not account.get('online') or account.get('ego_workers')!=2 or (account.get('cooling_until') or 0)>now:
        return 'WAIT'
    page=flow_pages.directory(server.DATA)/str(lane)
    if page.is_file() and page.read_text()=='offline' and 0<=now-int(page.stat().st_mtime)<50:
        return 'IDLE'
    return 'WAIT'


def restart_state(req):
    """Read-only guard for reopening both original galleries after an Ego restart."""
    now, since, profile = server.now(), req['since'], req['account']
    require(type(since) is int and isinstance(profile,str) and profile)
    if not 0 <= now-since <= 1800:
        return 'WAIT'
    with server.ro_db() as c:
        if c.execute("""SELECT 1 FROM jobs WHERE renderer='flow' AND state='running'
                    UNION ALL SELECT 1 FROM flow_handoffs WHERE profile=? AND state!='returned'
                      AND (created>=? OR armed_at>=?) LIMIT 1""",(profile,since,since)).fetchone():
            return 'WAIT'
        if all(maintenance_state(c,profile,n,now)=='IDLE' for n in (1,2)):
            return 'IDLE'
    return 'WAIT'


def page_report(lane):
    print('PAGE?',flush=True)
    if not select.select([sys.stdin.buffer],[],[],30)[0]:
        return False
    answer=sys.stdin.buffer.readline(16)
    if answer not in (b'OK\n',b'OFF\n'):
        return False
    flow_pages.publish(server.DATA,lane,'ready' if answer==b'OK\n' else 'offline')
    return True


def listen(lane, monitored=False, confirm_inputs=False):
    """One private SSH stream per lane. A local datagram is only a hint to re-check SQLite."""
    require(type(lane) is int and lane in (1,2))
    name = 'flow-ego-'+str(lane)
    path = db_runtime.wake_socket_path(server.DATA,name)
    release = Path(__file__).resolve()
    with (server.DATA/('.'+name+'.lock')).open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            listen_locked(lane,monitored,path,release,confirm_inputs)
        finally:
            if monitored:
                flow_pages.publish(server.DATA,lane,'offline')


def send_inputs(packet, files):
    """The Mac cannot begin browser work before the complete input transfer is acknowledged."""
    accepted=False
    try:
        send_packet(dict(packet,confirm_inputs=True),files)
        if select.select([sys.stdin.buffer],[],[],90)[0]:
            accepted=sys.stdin.buffer.readline(16)==b'RECEIVED\n'
        return accepted
    finally:
        if not accepted:
            with server.db() as c:
                c.execute("""UPDATE flow_handoffs SET state='expired',result='input-lost'
                          WHERE id=? AND state='claimed' AND result='resident'
                          AND armed_at IS NULL AND quote IS NULL AND digest IS NULL AND source IS NULL""",
                          (packet['ticket'],))


def listen_locked(lane, monitored, path, release, confirm_inputs=False):
    with db_runtime.WakeChannel(path) as channel:
        while Path(__file__).resolve()==release:
            if monitored:
                if not page_report(lane):
                    return
            else:
                print('READY',flush=True)
            if not channel.wait(15):
                if select.select([sys.stdin.buffer],[],[],0)[0]:
                    return
                if not monitored:
                    continue
            with server.ro_db() as c:
                row=pending(c,lane)
                if not row:
                    continue
            print('OFFER',flush=True)
            # Do not change the job state on a dead connection, or if
            # the browser operator is unable to run on this Mac.
            if not select.select([sys.stdin.buffer],[],[],30 if monitored else 5)[0]:
                return
            decision=sys.stdin.buffer.readline(32)
            if monitored and decision==b'SKIP\n':
                flow_pages.publish(server.DATA,lane,'offline')
                with server.db() as c:
                    c.execute("""UPDATE flow_handoffs SET state='expired',result='page-offline'
                        WHERE id=? AND state='pending' AND armed_at IS NULL""",(row['id'],))
                continue
            if decision!=b'TAKE\n':
                return
            packet, files = claim(lane=lane)
            if not packet:
                send_packet({},[])
                continue
            outcome = ''
            try:
                if monitored:
                    flow_pages.publish(server.DATA,lane,'busy')
                if monitored and confirm_inputs and files:
                    if not send_inputs(packet,files):
                        return
                    print('START',flush=True)
                else:
                    send_packet(packet,files)
                if select.select([sys.stdin.buffer],[],[],max(1,packet['expires']-server.now()))[0]:
                    outcome = sys.stdin.buffer.readline(40).decode('ascii').strip()
            finally:
                # No-op after a committed finish/stop, even when that
                # acknowledgment never arrived at the client.
                pass_to_operator(packet['ticket'],outcome)
            if not outcome:
                return


def main():
    req = json.loads(sys.stdin.buffer.readline(4096))
    action, inputs = req['action'], []
    if action=='listen':
        return listen(req.get('lane'),req.get('page_check')==1,req.get('confirm_inputs') is True)
    if action=='delivery-state':
        return send_packet(delivery_state(req),[])
    if action=='claim':
        answer, inputs = claim(operator=req.get('operator') is True)
    elif action=='station-gap':
        lane, reason = req.get('lane'), req.get('reason')
        require(type(lane) is int and lane in (1,2) and reason in flow_pages.REASONS)
        flow_pages.note_gap(server.DATA,lane,reason)
        answer='RECORDED'
    elif action=='project-state':
        answer = project_state(req)
    elif action=='draft-state':
        answer = draft_state(req)
    elif action=='restart-state':
        answer = restart_state(req)
    elif action=='pending':
        with server.ro_db() as c:
            answer = bool(pending(c))
    elif action=='finish':
        answer = receive(req,sys.stdin.buffer)
    else:
        answer = update(req)
        # Wait outside the write transaction. Recheck the live lease, holds
        # and budget on every wake. Never retry an issued or ambiguous grant.
        until = time.monotonic()+30
        while isinstance(answer,tuple) and answer[0]=='wait':
            require(time.monotonic()+answer[1] <= until, 'submission window unavailable')
            time.sleep(answer[1])
            answer = update(req)
    send_packet(answer,inputs)


if __name__=='__main__':
    try:
        main()
    except ValueError as e:
        sys.exit(str(e)[:90])
    except Exception as e:
        sys.exit(type(e).__name__)
