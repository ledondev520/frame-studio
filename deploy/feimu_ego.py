#!/usr/bin/env python3
"""Mac-side private bridge. Run from the dedicated Ego Lite operator account only."""
import argparse
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import plistlib
import re
import subprocess
import sys
import time

if __package__:
    from . import feimu_transport as transport
else:
    import feimu_transport as transport

BASE = Path.home()/'.local/share/feimu-ego/work'
SCRIPT = BASE.parent/'feimu_flow.js'
KEEPALIVE_SECONDS = 600
PROJECT_COOLDOWN_SECONDS = 300
IDLE_STATES = ('ready','reconnecting','page-offline')
IMAGE_MODEL = 'nano3'
COMMAND = ['ssh','-T','-o','BatchMode=yes','-o','ConnectTimeout=8','-o','ServerAliveInterval=15',
           '-o','ServerAliveCountMax=3',os.environ.get('FEIMU_EGO_HOST','lax-vps'),
           'runuser -u h3-studio -- /usr/bin/python3 -B /opt/h3-studio/current/flow_bridge.py']


def home(ticket):
    if not re.fullmatch('[0-9a-f]{32}',ticket):
        raise ValueError('Invalid ticket')
    return BASE/ticket


def unpack(stream):
    return transport.unpack(stream,home)


def request(req, source=None):
    return transport.request(COMMAND,home,req,source)


def cleanup():
    # Only private transfer copies produced by this client. Never delete user downloads.
    for folder in BASE.iterdir():
        if not re.fullmatch('[0-9a-f]{32}',folder.name) or folder.is_symlink() or not folder.is_dir():
            continue
        if time.time()-folder.stat().st_mtime<86400:
            continue
        for path in folder.iterdir():
            if re.fullmatch(r'(task\.json|prompt\.txt|input-\d+\.(jpg|jpeg|png|webp)|ready\.json|page\.json|result-source\.json|download\.json|resume-project\.json|review\.sha256)',path.name):
                path.unlink(missing_ok=True)


def browser(folder, phase, expires, *, warm_lane=None, confirmed_project=None, closed_ticket=None, restart=None):
    # Only a fixed program and private local paths cross the JS boundary. The
    # prompt, assets and operator profile are read as data inside the round.
    budget = min({'prepare':240, 'submit':600, 'close':35, 'warm':40, 'review':35,
                  'park-empty':25, 'keepalive':25, 'project':105, 'refresh':75, 'clear-text':20, 'spaces':105, 'park-result':30}[phase],
                 int(expires-time.time()))
    if budget < 1:
        raise ValueError('expired')
    marker = 'FEIMU_'+os.urandom(12).hex()+' '
    args = json.dumps([str(folder), phase, marker, warm_lane, confirmed_project, closed_ticket])
    if phase=='park-result':
        code=SCRIPT.read_text()+'\n'+SCRIPT.with_name('feimu_park.js').read_text()
        code+='\nawait parkResult(...'+json.dumps([str(folder),marker,warm_lane])+');\n'
    elif phase=='spaces':
        code=SCRIPT.read_text()+'\n'+SCRIPT.with_name('feimu_spaces.js').read_text()
        code+='\nawait restoreSpaces(...'+json.dumps([str(folder.parent),marker,restart])+');\n'
    elif phase=='project':
        code=SCRIPT.read_text()+'\n'+SCRIPT.with_name('feimu_project.js').read_text()
        code+='\nawait changeProject(...'+json.dumps([str(folder),marker,warm_lane])+');\n'
    elif phase=='refresh':
        code=SCRIPT.read_text()+'\n'+SCRIPT.with_name('feimu_refresh.js').read_text()
        code+='\nawait refreshProject(...'+json.dumps([str(folder.parent),marker,warm_lane])+');\n'
    else:
        code = SCRIPT.read_text()+'\nawait runFlow(...'+args+');\n'
    proc = subprocess.run(['ego-browser','nodejs'], input=code, capture_output=True,
                          text=True, timeout=budget, check=True)
    # Some Ego Lite builds route console.log to stderr along with notices.
    lines = [s[len(marker):] for out in (proc.stdout,proc.stderr)
             for s in out.splitlines() if s.startswith(marker)]
    if len(lines)!=1:
        raise ValueError('unconfirmed browser round')
    return json.loads(lines[0])


def page_space(task):
    # Existing in-flight tickets from before persistent pages have no marker.
    marker = home(task['ticket'])/'page.json'
    if marker.is_file():
        lane = task.get('lane')
        if task.get('reason') != 'parallel' or type(lane) is not int or lane not in (1, 2):
            raise ValueError('No matching browser lane')
        name = 'feimu-flow-' + ('A' if lane == 1 else 'B')
        if json.loads(marker.read_text()).get('space') != name:
            raise ValueError('Mismatched page. Leave the current tab untouched.')
        return name
    return 'feimu-'+task['ticket'][:12]


def verify_bound_action(folder, task, req):
    """Manual actions must stay on the assigned project, even during assistance."""
    if req['action']=='checked' and task.get('reason')=='recheck' and 'lane' in task:
        if (req.get('account')!=task.get('account') or req.get('ticket')!=task.get('ticket')
                or review_page(folder,task,confirm=True).get('ready') is not True):
            raise ValueError('Review not confirmed on the assigned page. Leave the order pending.')
        return
    if req['action']=='arm' and task.get('kind')=='image' and task.get('model')!=IMAGE_MODEL:
        raise ValueError('Unexpected Flow image model. Do not submit.')
    if task.get('reason') != 'parallel' or req['action'] not in ('arm','finish','confirm-empty'):
        return
    profile = json.loads((BASE.parent/'profile.json').read_text())
    projects = profile['projects']
    lane = task['lane']
    entry = projects[str(lane)]
    if (type(lane) is not int or lane not in (1, 2) or task['ticket']!=folder.name
            or profile['account']!=task['account'] or req.get('account')!=task['account']
            or projects['1']['project']==projects['2']['project']
            or req.get('project')!=entry['project'] or req.get('source')==entry['project']):
        raise ValueError('Unverified resident project')
    for name in ('page.json','ready.json'):
        path=folder/name
        if path.is_file():
            record=json.loads(path.read_text())
            if (record.get('space')!=page_space(task) or record.get('project')!=entry['project']
                    or req.get('source') in record.get('known',[])):
                raise ValueError('Unverified work in resident project')
    if req['action']=='arm' and ((folder/'click.once').exists() or
            any(json.loads(line)['stage']=='arm' for line in
                ((folder/'fast.jsonl').read_text().splitlines() if (folder/'fast.jsonl').exists() else []))):
        raise ValueError('Inspect the original receipt. Do not submit again.')


def warm_page(lane):
    """Read the bound project without taking a job, navigating or submitting."""
    state_file = BASE.parent/f'worker-{lane}.json'
    if state_file.exists() and json.loads(state_file.read_text())['state'] not in IDLE_STATES:
        raise ValueError('Lane busy. Leave the current page untouched.')
    result = browser(BASE,'warm',time.time()+45,warm_lane=lane)
    if result.get('ready') is not True:
        raise ValueError('Page not ready: '+result.get('error','unknown'))
    return result


def keepalive_lane(lane):
    """A short, read-only round. Never claim a ticket or repair a missing tab."""
    try:
        worker = json.loads((BASE.parent/f'worker-{lane}.json').read_text())
        if worker['lane'] != lane or worker['state'] not in IDLE_STATES:
            return {'state':'busy'}
        result = browser(BASE, 'keepalive', time.time()+28, warm_lane=lane)
        if result.get('error') in ('busy','page-held','page-missing','auth','restricted','no-match'):
            return {'state':result['error']}
        origin = result.get('timeOrigin')
        space = result.get('spaceId')
        if (result.get('ready') is True and type(origin) in (int,float) and math.isfinite(origin)
                and origin > 0 and type(space) is int and space >= 0):
            return {'state':'ok','spaceId':space,'timeOrigin':origin}
    except (OSError, ValueError, TypeError, AttributeError, KeyError, subprocess.SubprocessError):
        pass
    return {'state':'unavailable'}


def browser_available():
    # Do not cause Ego Lite to open if the user quit it.
    try:
        if subprocess.run(['/usr/bin/pgrep','-u',str(os.getuid()),'-x','ego lite'],
                          timeout=6,capture_output=True).returncode:
            return 'browser-closed'
        subprocess.run(['ego-browser','skill'],check=True,timeout=12,capture_output=True)
    except (OSError,subprocess.SubprocessError):
        return 'unavailable'


def cooldown_active(lane):
    path=BASE.parent/f'project-{lane}.cooldown'
    if not path.exists():
        return False
    try:
        until=private_json(path).get('until',0)
        if type(until) in (int,float) and math.isfinite(until) and until>time.time():
            return True
    except (OSError,ValueError,TypeError,AttributeError):
        return True
    path.unlink(missing_ok=True)
    return False


def page_check(lane):
    if cooldown_active(lane) or transport.refresh_active(sys.modules[__name__],lane):
        return 'cooldown'
    skip=browser_available()
    return skip or keepalive_lane(lane)['state']


def notify_gap(lane, page):
    # Local system notification only. No network, no order or account details.
    label='AB'[lane-1]
    notice='接单连接中断，正在重连' if page=='reconnecting' else '常驻页未就绪，暂缓接单'
    if page in ('auth','restricted'):
        notice='页面要求验证或提示限制，请核对原页。没有重试。'
    if page=='project':
        notice='画本切换待核对，已暂停该工位。请检查原单与当前页面，勿重试。'
    if page=='spaces':
        label='A、B'
        notice='浏览器重启后未能确认两个原画本，已停止自动恢复。请检查常驻页面。'
    try:
        subprocess.run(['/usr/bin/osascript','-e',
            f'display notification "{notice}" with title "飞幕 Flow 工位 {label}"'],
            timeout=3,capture_output=True)
    except (OSError,subprocess.SubprocessError):
        pass


def keepalive():
    """Independent of the SSH listeners. Keep a small, private local history."""
    with (BASE.parent/'keepalive.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        skip = browser_available()
        event = {'at':time.time()}
        session=browser_session() if not skip and (BASE.parent/'spaces.enabled').is_file() else None
        for lane, key in enumerate('AB', 1):
            event[key] = {'state':skip} if skip else keepalive_lane(lane)
        if session and all(event[k]['state']=='ok' for k in 'AB') and browser_session()==session:
            event['session']=session
        dest = BASE.parent/'keepalive.json'
        try:
            history = json.loads(dest.read_text())
        except (OSError, ValueError):
            history = []
        # Keep two days, including both sides of overnight reconnects.
        history = history[-287:] if isinstance(history,list) else []
        temp = dest.with_suffix(f'.{os.getpid()}.tmp')
        with temp.open('x') as stream:
            os.fchmod(stream.fileno(),0o600)
            json.dump([*history,event],stream,allow_nan=False)
        os.replace(temp,dest)


def park_confirmed(folder, task, req, response):
    """Only after the bridge acknowledges this exact failed project. Never retry a receipt."""
    if (response != 'CONFIRMED_EMPTY' or req.get('action') != 'confirm-empty'
            or req.get('evidence') != 'failed' or task.get('mode') != 'submit'
            or task.get('reason') != 'parallel' or task['expires'] <= time.time() + 25
            or task['ticket'] != folder.name or req['ticket'] != task['ticket']
            or req['account'] != task['account'] or not (folder/'page.json').is_file()):
        return False
    lane = task['lane']
    space = page_space(task)
    state = json.loads((BASE.parent/f'worker-{lane}.json').read_text())
    if state.get('state') != 'ready' or state.get('lane') != lane:
        return False
    if (folder/'ready.json').is_file():
        ready = json.loads((folder/'ready.json').read_text())
        if ready.get('space') != space or ready.get('project') != req['project']:
            return False
    return browser(folder, 'park-empty', task['expires'], confirmed_project=req['project']).get('parked') is True


def supported(t):
    if t['mode']!='submit' or t['reason'] not in ('driver','editor','pacing','parallel'):
        return False
    roles = [i['role'] for i in t['inputs']]
    if t['kind']=='image':
        return (t['method']=='i2i' and t['model']==IMAGE_MODEL
                and t['cap']==0 and roles==['ref']*len(roles) and 1<=len(roles)<=7)
    return (t['kind']=='video' and t['model']=='omni-1.2-flash' and t['resolution']=='720p'
            and t['cap']>0 and t['seconds']>0 and (
                (t['method']=='t2v' and not roles) or
                (t['method']=='r2v' and 1<=len(roles)<=7 and roles==['ref']*len(roles)) or
                (t['method']=='i2v' and roles in (['initial-frame'],['initial-frame','end-frame']))))


def review_page(folder, task, *, confirm=False):
    """Evidence for the operator, never a permission to submit or clear a hold."""
    lane=task.get('lane')
    if (task.get('mode')!='check' or task.get('reason')!='recheck' or task.get('ticket')!=folder.name
            or type(lane) is not int or lane not in (1,2) or task['expires']<=time.time()):
        return {'error':'unavailable'}
    try:
        result=browser(folder,'review',task['expires'])
        if result.get('error') in ('restricted','auth','page-held','page-missing','no-match'):
            return {'error':result['error']}
        count=result.get('historyCount')
        stamp=result.get('stamp','')
        if (result.get('ready') is True and type(count) is int and count>=0
                and isinstance(stamp,str) and re.fullmatch('[a-f0-9]{64}',stamp)):
            marker=folder/'review.sha256'
            if confirm:
                if marker.read_text()!=stamp:
                    return {'error':'page-held'}
            else:
                with marker.open('x') as f:
                    f.write(stamp)
            return {'ready':True,'historyCount':count}
    except (OSError,ValueError,AttributeError,subprocess.SubprocessError):
        pass
    return {'error':'unavailable'}


def fast(claim):
    if not claim:
        return 'EMPTY'
    if isinstance(claim,str):
        return operator_notice(claim)
    folder = home(claim['ticket'])
    t = json.loads((folder/'task.json').read_text())
    journal = folder/'fast.jsonl'
    if journal.exists():
        return dict(claim, status='REVIEW_ONLY', stage='already-started')
    if t['mode']=='check' and t['reason']=='recheck' and 'lane' in t:
        review=review_page(folder,t)
        if not review.get('ready'):
            reason=review['error']
            return dict(claim,status='STOP_ONLY',stage=reason,
                        stop=reason if reason in ('auth','restricted','unavailable') else 'uncertain')
        return dict(claim,status='MANUAL',stage='check',space='feimu-flow-'+'AB'[t['lane']-1],
                    historyCount=review['historyCount'])
    if t['mode']=='submit' and t.get('kind')=='image' and t.get('model')!=IMAGE_MODEL:
        return dict(claim, status='STOP_ONLY', stage='model')
    if not supported(t):
        return dict(claim, status='MANUAL', stage=t['mode'])
    journal.touch(exist_ok=False,mode=0o600)
    return execute_claim(claim,t,'prepare')


def execute_claim(claim,t,stage):
    folder = home(t['ticket'])
    journal = folder/'fast.jsonl'
    def record(stage, **extra):
        with journal.open('a') as f:
            print(json.dumps(dict(at=time.time(),stage=stage,**extra)),file=f)
    def handoff(status, stage):
        record(stage, status=status)
        return dict(claim, status=status, stage=stage, space=page_space(t))

    def page_error(status, reason):
        if reason in ('auth','restricted'):
            # Seal this ticket before handoff. Keep the original page available
            # for reconciling an already issued click.
            try:
                request(dict(base, action='hold', reason=reason))
            except (OSError,ValueError,subprocess.SubprocessError):
                record('hold-unconfirmed')
        if status=='MANUAL' and (reason in ('auth','restricted','quote','expired','page-held','page-missing')
                or (t['reason']=='parallel' and reason in ('no-match','project','gallery','project-link'))):
            status='STOP_ONLY'
        return handoff(status,reason)

    base = dict(ticket=t['ticket'],account=t['account'])
    status = 'MANUAL'
    try:
        if t['expires']<=time.time()+90:
            return handoff('STOP_ONLY','expired')
        record(stage)
        ready = browser(folder,stage,t['expires'])
        if ready.get('error'):
            return page_error(status,ready['error'])
        q, second = ready['quote'], ready['confirm']
        if (type(q) is not int or type(second) is not int or not 0<=q==second<=t['cap']
                or ready['account']!=t['account'] or t['expires']<=time.time()+90):
            return handoff('STOP_ONLY','quote')
        # From this point a lost reply can never trigger another click, even
        # if the browser, operator or transport dies between the two rounds.
        status, stage = 'REVIEW_ONLY','arm'
        record(stage,quote=q,confirm=second)
        if request(dict(base,action='arm',quote=q,confirm=second,project=ready['project']))!='CLICK_ONCE':
            return handoff(status,stage)
        stage = 'submit'
        record(stage)
        result = browser(folder,stage,t['expires'])
        if result.get('error'):
            return page_error(status,result['error'])
        stage = 'download'
        record(stage,elapsed=result.get('elapsed'))
        name = result['file']
        if name not in (('result.mp4',) if t['kind']=='video' else ('result.jpg','result.png','result.webp')):
            return handoff(status,stage)
        path = folder/name
        if path.is_symlink() or not path.is_file() or not 0<path.stat().st_size<=256*1024**2:
            return handoff(status,stage)
        with path.open('rb') as f:
            digest = hashlib.file_digest(f,'sha256').hexdigest()
        for item in t['inputs']:
            with (folder/item['name']).open('rb') as f:
                if hashlib.file_digest(f,'sha256').hexdigest()==digest:
                    return handoff(status,'input-copy')
        if (not re.fullmatch(r'[a-zA-Z0-9_-]{8,160}',result['source'])
                or result['project']!=ready['project'] or result['account']!=t['account']
                or result['source']==result['project'] or result['matched'] is not True):
            return handoff(status,'no-match')
        stage, status = 'finish','RECEIPT_ONLY'
        record(stage)
        req = dict(base,action='finish',matched=True,source=result['source'],project=result['project'],
                   size=path.stat().st_size,digest=digest)
        if transport.deliver(t,req,path,request,record)!='RETURNED':
            return handoff(status,stage)
    except (OSError,ValueError,KeyError,TypeError,AttributeError,subprocess.SubprocessError):
        return handoff(status,stage)
    record('returned')
    try:
        closed = browser(folder,'close',time.time()+40)
        if closed.get('error'):
            return handoff('RETURNED','cleanup')
        path.unlink()
        (folder/'ready.json').unlink(missing_ok=True)
    except (OSError,ValueError,subprocess.SubprocessError):
        return handoff('RETURNED','cleanup')
    return 'RETURNED'


def operator_notice(message):
    """Resume the existing ticket only. This path never calls the generation script."""
    match = re.fullmatch(r'ASSIST:([a-f0-9]{32}):(MANUAL|REVIEW_ONLY|STOP_ONLY|RECEIPT_ONLY)',message)
    if not match:
        raise ValueError('Unknown handoff notice')
    ticket,status = match.groups()
    folder = home(ticket)
    if not (folder/'task.json').is_file():
        return dict(status='RECEIPT_ONLY',ticket=ticket,stage='incomplete-transfer')
    task = json.loads((folder/'task.json').read_text())
    if task['ticket']!=ticket or task['expires']<=time.time():
        raise ValueError('Expired or mismatched handoff. Do not submit.')
    journal = folder/'fast.jsonl'
    events = [json.loads(s) for s in journal.read_text().splitlines()] if journal.exists() else []
    if status=='MANUAL' and ((folder/'click.once').exists() or any(e['stage']=='arm' for e in events)):
        status='REVIEW_ONLY'
    if status=='MANUAL' and task['mode']=='submit' and task.get('kind')=='image' and task.get('model')!=IMAGE_MODEL:
        status='STOP_ONLY'
    notice = dict(status=status,ticket=ticket,mode=task['mode'],reason=task['reason'],
                  folder=str(folder),expires=task['expires'],stage=events[-1]['stage'] if events else task['mode'])
    if events:
        notice['space']=page_space(task)
        if status=='MANUAL' and notice['stage'] in ('page-held','page-missing'):
            notice['status']='STOP_ONLY'
        if status=='MANUAL' and task['reason']=='parallel' and notice['stage'] in ('no-match','project','gallery','project-link'):
            notice['status']='STOP_ONLY'
    return notice


def worker_state(lane, state, **extra):
    # Only write on transitions. Idle keepalives do not touch the SSD.
    dest=BASE.parent/f'worker-{lane}.json'
    tmp=dest.with_suffix(f'.{os.getpid()}.tmp')
    with tmp.open('w') as f:
        os.fchmod(f.fileno(),0o600)
        json.dump(dict(lane=lane,pid=os.getpid(),at=time.time(),state=state,**extra),f)
    os.replace(tmp,dest)


def offer(lane, reader, writer, *, monitored=False, connection=None):
    """The resident operator accepts one server-assigned job, never an arbitrary webhook payload."""
    wake = time.time()
    if monitored:
        # A cached heartbeat is never permission to claim a real job.
        state=page_check(lane)
        if state!='ok':
            worker_state(lane,'page-offline',page=state)
            writer.write(b'SKIP\n')
            writer.flush()
            return state
    else:
        subprocess.run(['ego-browser','skill'],check=True,timeout=12,capture_output=True)
    if not SCRIPT.is_file() or not (BASE.parent/'profile.json').is_file():
        raise ValueError('Missing browser configuration')
    worker_state(lane,'offered')
    writer.write(b'TAKE\n')
    writer.flush()
    with transport.deadline(connection,120):
        claim = unpack(reader)
        if not claim:
            return
        if not isinstance(claim,dict):
            raise ValueError('Invalid offer')
        folder = home(claim['ticket'])
        task = json.loads((folder/'task.json').read_text())
        if (task.get('lane')!=lane or task.get('reason')!='parallel' or task.get('mode')!='submit'
                or task['ticket']!=folder.name):
            raise ValueError('Mismatched standby lane')
        if task.get('confirm_inputs') is True:
            writer.write(b'RECEIVED\n')
            writer.flush()
            if reader.readline(16)!=b'START\n':
                raise ConnectionError('Input transfer not acknowledged')
    started = time.time()
    (folder/'worker.json').write_text(json.dumps(dict(lane=lane,wake=wake,ready=started)))
    worker_state(lane,'working',wake=wake)
    response = fast(claim)
    status = response.get('status') if isinstance(response,dict) else response
    if status not in ('RETURNED','MANUAL','REVIEW_ONLY','STOP_ONLY','RECEIPT_ONLY'):
        status='RECEIPT_ONLY'
    writer.write(status.encode('ascii')+b'\n')
    writer.flush()
    worker_state(lane,status,wake=wake,ready=started)
    cleanup()


def check_gap(lane, page, since):
    # Allow automatic maintenance, planned post-rollover cooldown, and a fresh editor check before alerting.
    if page in ('ok','cooldown'):
        return None
    now=time.monotonic()
    if since is None:
        since=now
    if since!=float('inf') and (page in ('auth','restricted') or now-since>=120):
        notify_gap(lane,page)
        return float('inf')
    return since


def listen(lane):
    with subprocess.Popen(COMMAND,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL) as p:
        try:
            p.stdin.write(json.dumps(dict(action='listen',lane=lane,page_check=1,confirm_inputs=True)).encode()+b'\n')
            p.stdin.flush()
            ready=False
            monitored=False
            previous=None
            gap_since=None
            next_probe=0
            while True:
                with transport.deadline(p,75):
                    line=p.stdout.readline(80)
                if line==b'PAGE?\n':
                    monitored=True
                    if previous is None or time.monotonic()>=next_probe:
                        if not ready:
                            worker_state(lane,'page-offline',page='checking')
                        state=page_check(lane)
                        if state!=previous:
                            worker_state(lane,'ready' if state=='ok' else 'page-offline',page=state)
                        gap_since=check_gap(lane,state,gap_since)
                        previous=state
                        next_probe=time.monotonic()+(300 if state=='ok' else 60)
                    p.stdin.write(b'OK\n' if previous=='ok' else b'OFF\n')
                    p.stdin.flush()
                    ready=True
                elif line==b'READY\n' and not monitored:
                    if not ready:
                        worker_state(lane,'ready')
                    ready=True
                elif ready and line==b'OFFER\n':
                    ready=False
                    rejected=offer(lane,p.stdout,p.stdin,monitored=monitored,connection=p)
                    if rejected:
                        gap_since=check_gap(lane,rejected,gap_since)
                        previous=rejected
                        next_probe=time.monotonic()+60
                        ready=True
                    else:
                        next_probe=0
                        previous=None
                else:
                    raise ConnectionError('Standby disconnected')
        finally:
            if p.poll() is None:
                p.kill()


def serve(lane):
    backoff = 3
    lost = None
    while True:
        begin = time.monotonic()
        try:
            cleanup()
            listen(lane)
        except (OSError,ValueError,subprocess.SubprocessError,KeyError,TypeError) as error:
            worker_state(lane,'reconnecting',error=type(error).__name__)
        # A dropped SSH session is disposable. Never replay a prior task.
        if time.monotonic()-begin>=60:
            backoff=3
            lost=None
        if lost is None:
            lost=time.monotonic()
        elif time.monotonic()-lost>90:
            notify_gap(lane,'reconnecting')
            lost=float('inf')
        time.sleep(backoff)
        backoff=min(60,backoff*2)


def private_json(path):
    stat=path.lstat()
    if path.is_symlink() or not path.is_file() or stat.st_uid!=os.getuid() or stat.st_mode & 0o077:
        raise ValueError('unverified local file')
    return json.loads(path.read_text())


def exclusive(path, data):
    with path.open('xb') as stream:
        os.fchmod(stream.fileno(),0o600)
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def project_check(lane, pending):
    """Only a new witnessed failure can request maintenance. No scan of old tickets."""
    root=BASE.parent
    event=private_json(pending)
    folder=home(event['ticket'])
    task=private_json(folder/'task.json')
    ready=private_json(folder/'ready.json')
    src=root/'profile.json'
    original=src.read_bytes()
    profile=private_json(src)
    entry=profile['projects'][str(lane)]
    worker=root/f'worker-{lane}.json'
    proof=root/f'project-{lane}.unproven'
    before=folder/'project.before'
    signal=folder/'create.once'
    def offline():
        w=private_json(worker)
        return w['lane']==lane and w['state']=='page-offline' and w.get('page')=='page-held'
    def unchanged():
        return offline() and src.read_bytes()==original and private_json(pending)==event
    def terminal():
        return request(dict(action='project-state',ticket=task['ticket'],account=task['account'],
                            input_hash=task['input_hash'],lane=lane,project=event['project']))
    if (task['ticket']!=folder.name or task['lane']!=lane or task['kind']!='video'
            or task['reason']!='parallel' or task['mode']!='submit' or task['account']!=profile['account']
            or ready['space']!=page_space(task) or ready['project']!=event['project']
            or entry['project']!=event['project'] or ready['account']!=task['account']
            or not ready['at']<=int((folder/'click.once').read_text())<=event['at']
            or not 0<=time.time()-event['at']/1000<=1200 or task['expires']<=time.time()
            or before.exists() or signal.exists()):
        return 'review'
    if not offline():
        return 'wait'
    try:
        status=terminal()
    except (OSError,ValueError,subprocess.SubprocessError):
        return 'wait'
    if status=='DELIVERED':
        pending.unlink()
        return 'delivered'
    if status=='WAIT':
        return 'wait'
    if status!='IDLE' or (proof.exists() and private_json(proof)['project']==entry['project']):
        return 'review'
    if browser_available() or not unchanged() or not (root/'projects.enabled').is_file():
        return 'wait'
    # An exclusive backup fences a crash or missing response before any navigation.
    exclusive(before,original)
    result=browser(folder,'project',time.time()+110,warm_lane=lane)
    project=result.get('project','')
    if (result.get('verified') is not True or result.get('label')!=entry['label']
            or not re.fullmatch('[a-zA-Z0-9_-]{8,160}',project)
            or project in {v['project'] for v in profile['projects'].values()}
            or not signal.is_file() or not unchanged() or terminal()!='IDLE'):
        return 'review'
    entry['project']=project
    tmp=folder/'project.next'
    exclusive(tmp,(json.dumps(profile,ensure_ascii=False)+'\n').encode())
    candidate=folder/'project.verified'
    exclusive(candidate,json.dumps(dict(project=project)).encode())
    if not unchanged():
        return 'review'
    os.replace(candidate,proof)
    os.replace(tmp,src)
    if private_json(src)!=profile:
        return 'review'
    os.replace(pending,folder/'project.switched')
    if PROJECT_COOLDOWN_SECONDS>0:
        cool=folder/'project.cooldown'
        exclusive(cool,json.dumps(dict(until=time.time()+PROJECT_COOLDOWN_SECONDS,project=project)).encode())
        os.replace(cool,root/f'project-{lane}.cooldown')
    return 'switched'


def clear_stale_text(lane):
    """Use only this lane's last draft. Never scan jobs or claim work to unblock a page."""
    root=BASE.parent
    worker=private_json(root/f'worker-{lane}.json')
    if (worker.get('lane')!=lane or worker.get('state')!='page-offline' or worker.get('page')!='page-held'):
        return
    marker=root/f'draft-{lane}.json'
    if not marker.is_file():
        return
    draft=private_json(marker)
    if draft['names']!=[] or not draft.get('origin'):
        return
    folder=home(draft['ticket'])
    if any((folder/name).exists() for name in ('ready.json','click.once','result-source.json','clear-text.once')):
        return
    task=private_json(folder/'task.json')
    profile=private_json(root/'profile.json')
    bound=profile['projects'][str(lane)]
    page=private_json(folder/'page.json')
    if (task['ticket']!=folder.name or task['lane']!=lane or task['account']!=profile['account']
            or task['mode']!='submit' or task['reason']!='parallel' or task['kind']!='video'
            or task['method']!='t2v' or task['inputs']!=[] or not task['prompt'].strip()
            or page['space']!=page_space(task) or page['label']!=bound['label'] or page['project']!=bound['project']):
        return
    answer=request(dict(action='draft-state',ticket=folder.name,lane=lane,
                        account=task['account'],input_hash=task['input_hash']))
    if answer!='IDLE' or browser_available():
        return
    result=browser(BASE,'clear-text',time.time()+25,warm_lane=lane,closed_ticket=folder.name)
    if result.get('cleared') is True:
        print('AB'[lane-1],'text-cleared')


def browser_session():
    """A process change must be independently observable. Never start a closed browser."""
    try:
        pid=subprocess.check_output(['/usr/bin/pgrep','-x','-u',str(os.getuid()),'ego lite'],
                                    text=True,timeout=3,stderr=subprocess.DEVNULL).strip()
        if not pid.isdecimal():
            return None
        info=subprocess.check_output(['/bin/ps','-p',pid,'-o','lstart=,comm='],text=True,timeout=3,
                                     stderr=subprocess.DEVNULL,env=dict(os.environ,LC_ALL='C')).strip()
        if info[24:].strip()!='/Applications/ego lite.app/Contents/MacOS/ego lite':
            return None
        started=int(time.mktime(time.strptime(info[:24],'%a %b %d %H:%M:%S %Y')))
        src=BASE.parent/'profile.json'
        private_json(src)
        return dict(pid=int(pid),started=started,binding=hashlib.sha256(src.read_bytes()).hexdigest())
    except (OSError,ValueError,subprocess.SubprocessError):
        return None


def restore_spaces():
    """Only a recent restart can explain this specific two-lane loss. Never repair arbitrary missing tabs."""
    root=BASE.parent
    if not (root/'spaces.enabled').is_file():
        return

    def missing():
        workers=[]
        for n in (1,2):
            if any((root/f'project-{n}.{suffix}').exists() for suffix in ('pending','review')):
                return None
            w=private_json(root/f'worker-{n}.json')
            if w['lane']!=n or w['state']!='page-offline' or w.get('page')!='page-missing':
                return None
            workers.append(w)
        return workers

    workers=missing()
    if not workers:
        return
    current=browser_session()
    if not current:
        return
    started=current['started']
    if not 15<=time.time()-started<=900 or not all(0<=w['at']-started<=390 for w in workers):
        return
    once=root/f'spaces-{started}.once'
    if once.exists():
        return
    history=private_json(root/'keepalive.json')
    good=next((h for h in reversed(history) if h['at']<started),None)
    if not good or started-good['at']>KEEPALIVE_SECONDS+90:
        return
    prev=good.get('session',{})
    if (prev.get('binding')!=current['binding'] or prev['pid']==current['pid']
            or not prev['started']<=good['at'] or good['A']['spaceId']==good['B']['spaceId']
            or any(good[k]['state']!='ok' or not 0<good[k]['timeOrigin']<started*1000 for k in 'AB')
            or any(h[k]['state']!='page-missing' for h in history if h['at']>=started for k in 'AB')):
        return
    profile=private_json(root/'profile.json')
    if (not profile.get('profileId') or not profile.get('account')
            or any(profile['projects'][n]['label']!='p1' for n in ('1','2'))):
        return
    if request(dict(action='restart-state',account=profile['account'],since=int(good['at'])))!='IDLE':
        return
    if browser_available() or missing()!=workers or browser_session()!=current:
        return
    # A timeout or a lost reply must never create a second pair of spaces.
    exclusive(once,json.dumps(current).encode())
    try:
        result=browser(BASE,'spaces',time.time()+110,restart=current)
        if result.get('ready') is not True:
            raise ValueError('Space recovery not confirmed')
    except (OSError,ValueError,TypeError,AttributeError,subprocess.SubprocessError):
        notify_gap(1,'spaces')
        raise
    print('Resident spaces restored')


def report_gap(lane):
    # Independent periodic task. Send only a closed set of page states, never page contents.
    try:
        state=private_json(BASE.parent/f'worker-{lane}.json')
        if (state.get('lane')==lane and state.get('state')=='page-offline'
                and state.get('at') and time.time()-state['at'] >= 65):
            reason=state.get('page')
            if reason in ('page-held','page-missing','restricted','auth','browser-closed','no-match','unavailable','busy'):
                request(dict(action='station-gap',lane=lane,reason=reason))
    except (OSError,ValueError,TypeError,KeyError,AttributeError,subprocess.SubprocessError):
        pass


def maintain_projects():
    root=BASE.parent
    # The listeners see the pending flag even across an installation update.
    # Only this separate process can change a binding, one lane at a time.
    with (root/'project.lock').open('a') as lock:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        try:
            restore_spaces()
        except (OSError,ValueError,KeyError,TypeError,AttributeError,subprocess.SubprocessError):
            # Page readiness is always published by the independent listeners.
            print('Space recovery pending verification')
        for lane in (1,2):
            pending=root/f'project-{lane}.pending'
            review=root/f'project-{lane}.review'
            if review.exists():
                continue
            if not pending.exists():
                try:
                    if not transport.recover_page(sys.modules[__name__],lane):
                        clear_stale_text(lane)
                        if transport.maybe_refresh_page(sys.modules[__name__],lane) in ('scheduled','refreshed'):
                            print('AB'[lane-1],'refresh')
                except (OSError,ValueError,KeyError,TypeError,AttributeError,subprocess.SubprocessError):
                    # A lost reply cannot repeat the click. Normal page checks
                    # determine readiness, including after a transport error.
                    pass
                continue
            try:
                state=project_check(lane,pending)
            except (OSError,ValueError,KeyError,TypeError,AttributeError,subprocess.SubprocessError):
                # Once navigation may have begun, the backup fences any further attempt.
                state='review'
            if state=='review':
                exclusive(review,str(time.time()).encode())
                notify_gap(lane,'project')
            print('AB'[lane-1],state)


def install_worker(lane=None, *, projects=False):
    """The periodic page check runs separately so it cannot delay a work offer."""
    periodic = lane is None
    label='local.feimu.ego.keepalive' if periodic else f'local.feimu.ego.{lane}'
    if projects:
        label='local.feimu.ego.projects'
    domain=f'gui/{os.getuid()}'
    dest=Path.home()/'Library'/'LaunchAgents'/(label+'.plist')
    executable=Path.home()/'.local/bin/feimu-ego'
    if not executable.samefile(__file__) or not SCRIPT.is_file() or not (BASE.parent/'profile.json').is_file():
        raise ValueError('Private bridge installation incomplete')
    path=f'{executable.parent}:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin'
    schedule = dict(StartInterval=KEEPALIVE_SECONDS) if periodic else dict(KeepAlive=True,ThrottleInterval=15)
    args = ['keepalive'] if periodic else ['serve',str(lane)]
    if projects:
        if not SCRIPT.with_name('feimu_project.js').is_file():
            raise ValueError('Missing project maintenance script')
        schedule=dict(StartInterval=30)
        args=['maintain-projects']
    data=plistlib.dumps(dict(Label=label,RunAtLoad=True,**schedule,
        ProgramArguments=[str(executable),*args],
        EnvironmentVariables={'PATH':path,'HOME':str(Path.home())},
        ProcessType='Background',LimitLoadToSessionType='Aqua',Umask=0o077))
    dest.parent.mkdir(exist_ok=True,parents=True)
    if not dest.exists():
        with dest.open('xb') as f:
            f.write(data)
    if dest.is_symlink() or dest.read_bytes()!=data:
        raise ValueError('Existing launcher does not match')
    check=subprocess.run(['launchctl','print',domain+'/'+label],capture_output=True)
    if check.returncode:
        subprocess.run(['launchctl','bootstrap',domain,str(dest)],check=True,capture_output=True)
    if projects:
        (BASE.parent/'projects.enabled').touch(mode=0o600,exist_ok=True)
    print('INSTALLED','projects' if projects else 'keepalive' if periodic else lane)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    actions = parser.add_subparsers(dest='action',required=True)
    actions.add_parser('pending')
    actions.add_parser('claim')
    actions.add_parser('fast')
    actions.add_parser('install-keepalive')
    actions.add_parser('install-projects')
    actions.add_parser('maintain-projects')
    actions.add_parser('keepalive')
    for name in ('install-worker','serve','warm-page'):
        sub=actions.add_parser(name)
        sub.add_argument('lane',type=int,choices=(1,2))
    for name in ['arm','checked','finish','stop','confirm-empty']:
        sub = actions.add_parser(name)
        sub.add_argument('ticket')
        if name!='stop':
            sub.add_argument('--account',required=True)
        if name=='arm':
            sub.add_argument('--project')
            sub.add_argument('--quote',type=int,required=True)
            sub.add_argument('--confirm',type=int,required=True)
        if name=='confirm-empty':
            sub.add_argument('--project',required=True)
            sub.add_argument('--evidence',choices=('failed','inputs-only'),required=True)
            sub.add_argument('--no-output',action='store_true',required=True)
            sub.add_argument('--no-pending',action='store_true',required=True)
        if name=='finish':
            sub.add_argument('--matched',action='store_true',required=True)
            sub.add_argument('--source',required=True)
            sub.add_argument('--project')
            sub.add_argument('--file',type=Path,required=True)
        if name=='checked':
            sub.add_argument('--ready',action='store_true',required=True)
        if name=='stop':
            sub.add_argument('reason')
    req = vars(parser.parse_args())
    BASE.mkdir(mode=0o700,parents=True,exist_ok=True)
    if req['action']=='install-projects':
        return install_worker(projects=True)
    if req['action']=='maintain-projects':
        maintain_projects()
        for lane in (1,2):
            report_gap(lane)
        return
    if req['action']=='install-keepalive':
        return install_worker()
    if req['action']=='keepalive':
        return keepalive()
    if req['action']=='install-worker':
        return install_worker(req['lane'])
    if req['action']=='serve':
        return serve(req['lane'])
    if req['action']=='warm-page':
        print(json.dumps(warm_page(req['lane'])))
        return
    if req['action'] in ('claim','fast'):
        cleanup()
    if req['action']=='fast':
        answer = fast(request({'action':'claim','operator':True}))
        print(json.dumps(answer,ensure_ascii=False) if isinstance(answer,dict) else answer)
        return
    source = req.pop('file',None)
    if 'ticket' in req:
        folder = home(req['ticket'])
        if not (folder/'task.json').is_file():
            raise ValueError('No local claim')
        task = json.loads((folder/'task.json').read_text())
        verify_bound_action(folder,task,req)
        if req['action']=='confirm-empty':
            if (task['ticket']!=req['ticket'] or task['account']!=req['account']
                    or task['expires']<=time.time() or task['mode'] not in ('recover','submit')):
                raise ValueError('Stale or mismatched original')
            req['input_hash'] = task['input_hash']
        if source:
            if source.is_symlink() or not source.is_file() or source.resolve().parent!=folder.resolve():
                raise ValueError('Copy the exact downloaded artwork into the claim folder first')
            if source.name not in ('result.mp4','result.png','result.jpg','result.webp'):
                raise ValueError('Invalid result filename')
            with source.open('rb') as f:
                req['digest']=hashlib.file_digest(f,'sha256').hexdigest()
            req['size']=source.stat().st_size
    response = request(req,source)
    if req['action']=='finish' and response=='RETURNED' and task.get('reason')=='parallel':
        proof=BASE.parent/f"project-{task['lane']}.unproven"
        try:
            if proof.exists() and private_json(proof)['project']==req['project']:
                proof.unlink()
        except (OSError,ValueError,KeyError,TypeError):
            pass  # Never lose a confirmed receipt because of local housekeeping.
    if req['action']=='confirm-empty' and response=='CONFIRMED_EMPTY':
        print(response,flush=True)
        try:
            if task.get('reason')=='parallel' and not park_confirmed(folder,task,req,response):
                print('原单已确认未生成，原项目待核对。请保留现场，勿重发。',file=sys.stderr)
        except (KeyError,TypeError,OSError,ValueError,subprocess.SubprocessError):
            print('原单已确认未生成，原项目未确认。请保留现场，勿重发。',file=sys.stderr)
        return
    if isinstance(response,dict):
        print(json.dumps(response,ensure_ascii=False) if response else 'EMPTY')
    else:
        print(response if isinstance(response,str) else ('PENDING' if response else 'EMPTY'))


if __name__=='__main__':
    try:
        main()
    except (OSError,ValueError,subprocess.SubprocessError) as e:
        sys.exit(str(e)[:140])
