#!/usr/bin/env python3
"""Mac-side private bridge. Run from the dedicated Ego Lite operator account only."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys
import time

BASE = Path.home()/'.local/share/feimu-ego/work'
SCRIPT = BASE.parent/'feimu_flow.js'
COMMAND = ['ssh','-T','-o','BatchMode=yes','-o','ConnectTimeout=8','-o','ServerAliveInterval=15',
           '-o','ServerAliveCountMax=3',os.environ.get('FEIMU_EGO_HOST','lax-vps'),
           'runuser -u h3-studio -- /usr/bin/python3 -B /opt/h3-studio/current/flow_bridge.py']


def home(ticket):
    if not re.fullmatch('[0-9a-f]{32}',ticket):
        raise ValueError('Invalid ticket')
    return BASE/ticket


def unpack(stream):
    line = stream.readline(128*1024)
    if not line:
        raise ValueError('No confirmation. Do not click or submit again.')
    packet = json.loads(line)
    if not packet or not isinstance(packet,dict):
        return packet
    folder = home(packet['ticket'])
    folder.mkdir(mode=0o700)
    for item in packet.get('inputs',[]):
        if not re.fullmatch(r'input-\d+\.(jpg|jpeg|png|webp)',item['name']):
            raise ValueError('Invalid reference')
        remaining = int(item['size'])
        if not 0<remaining<=32*1024**2:
            raise ValueError('Invalid reference size')
        with (folder/item['name']).open('xb') as f:
            while remaining:
                block = stream.read(min(remaining,1024**2))
                if not block:
                    raise ValueError('Truncated input')
                f.write(block)
                remaining -= len(block)
    (folder/'task.json').write_text(json.dumps(packet,ensure_ascii=False,indent=2))
    if 'prompt' in packet:
        (folder/'prompt.txt').write_text(packet['prompt'])
    return {'ticket':packet['ticket'],'mode':packet['mode'],'reason':packet['reason'],
            'folder':str(folder),'expires':packet['expires']}


def request(req, source=None):
    with subprocess.Popen(COMMAND,stdin=subprocess.PIPE,stdout=subprocess.PIPE) as p:
        try:
            p.stdin.write(json.dumps(req).encode()+b'\n')
            if source:
                with source.open('rb') as f:
                    shutil.copyfileobj(f,p.stdin)
            p.stdin.close()
            answer = unpack(p.stdout)
            if p.wait(timeout=30):
                raise ValueError('Unconfirmed operation. Do not click again.')
            return answer
        finally:
            if p.poll() is None:
                p.kill()


def cleanup():
    # Only private transfer copies produced by this client. Never delete user downloads.
    for folder in BASE.iterdir():
        if not re.fullmatch('[0-9a-f]{32}',folder.name) or folder.is_symlink() or not folder.is_dir():
            continue
        if time.time()-folder.stat().st_mtime<86400:
            continue
        for path in folder.iterdir():
            if re.fullmatch(r'(task\.json|prompt\.txt|input-\d+\.(jpg|jpeg|png|webp)|ready\.json|page\.json|resume-project\.json)',path.name):
                path.unlink(missing_ok=True)


def browser(folder, phase, expires, *, warm_lane=None, confirmed_project=None):
    # Only a fixed program and private local paths cross the JS boundary. The
    # prompt, assets and operator profile are read as data inside the round.
    budget = min({'prepare':180, 'resume-project':180, 'submit':600, 'close':35, 'warm':40, 'park-empty':25}[phase],
                 int(expires-time.time()))
    if budget < 1:
        raise ValueError('expired')
    marker = 'FEIMU_'+os.urandom(12).hex()+' '
    args = json.dumps([str(folder), phase, marker, warm_lane, confirmed_project])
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


def warm_page(lane):
    """Open or check the idle home tab. No queue access, project or submit."""
    state_file = BASE.parent/f'worker-{lane}.json'
    if state_file.exists() and json.loads(state_file.read_text())['state'] != 'ready':
        raise ValueError('Lane busy. Leave the current page untouched.')
    result = browser(BASE,'warm',time.time()+45,warm_lane=lane)
    if result.get('ready') is not True:
        raise ValueError('Page not ready: '+result.get('error','unknown'))
    return result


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
        return (t['method']=='i2i' and t['model'] in ('nano2.1','nano2','nano-pro')
                and t['cap']==0 and roles==['ref']*len(roles) and 1<=len(roles)<=7)
    return (t['kind']=='video' and t['model']=='omni-1.2-flash' and t['resolution']=='720p'
            and t['cap']>0 and t['seconds']>0 and (
                (t['method']=='t2v' and not roles) or
                (t['method']=='r2v' and 1<=len(roles)<=7 and roles==['ref']*len(roles)) or
                (t['method']=='i2v' and roles in (['initial-frame'],['initial-frame','end-frame']))))


def fast(claim):
    if not claim:
        return 'EMPTY'
    if isinstance(claim,str):
        return operator_notice(claim)
    folder = home(claim['ticket'])
    t = json.loads((folder/'task.json').read_text())
    if not supported(t):
        return dict(claim, status='MANUAL', stage=t['mode'])
    journal = folder/'fast.jsonl'
    if journal.exists():
        return dict(claim, status='REVIEW_ONLY', stage='already-started')
    journal.touch(exist_ok=False,mode=0o600)
    return execute_claim(claim,t,'prepare')


def resume_project(ticket, project):
    """Continue one confirmed, unarmed operator handoff inside its existing empty project."""
    folder = home(ticket)
    task = json.loads((folder/'task.json').read_text())
    events = [json.loads(line) for line in (folder/'fast.jsonl').read_text().splitlines()]
    if (not re.fullmatch('[a-zA-Z0-9_-]{8,160}',project) or task['ticket']!=ticket
            or task['reason']!='parallel' or not supported(task) or task['expires']<=time.time()+90
            or not (folder/'page.json').is_file() or not (folder/'manual-project.once').is_file()
            or (folder/'ready.json').exists() or (folder/'click.once').exists()
            or [e['stage'] for e in events]!=['prepare','project'] or events[-1].get('status')!='MANUAL'):
        raise ValueError('Not an unarmed project handoff. Do not submit.')
    with (folder/'resume-project.json').open('x') as handle:
        json.dump(dict(ticket=ticket,space=page_space(task),project=project),handle)
    claim=dict(ticket=ticket,folder=str(folder),mode=task['mode'],reason=task['reason'],expires=task['expires'])
    return execute_claim(claim,task,'resume-project')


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
            # Tell the other worker immediately. Leave the ticket and page
            # available for the operator to reconcile an already issued click.
            try:
                request(dict(base, action='hold', reason=reason))
            except (OSError,ValueError,subprocess.SubprocessError):
                record('hold-unconfirmed')
        if status=='MANUAL' and reason in ('auth','restricted','quote','expired','page-held','page-missing'):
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
        if request(req,path)!='RETURNED':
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
    notice = dict(status=status,ticket=ticket,mode=task['mode'],reason=task['reason'],
                  folder=str(folder),expires=task['expires'],stage=events[-1]['stage'] if events else task['mode'])
    if events:
        notice['space']=page_space(task)
        if status=='MANUAL' and notice['stage'] in ('page-held','page-missing'):
            notice['status']='STOP_ONLY'
        if (status=='MANUAL' and task['reason']=='parallel' and (folder/'page.json').is_file()
                and [e['stage'] for e in events]==['prepare','project'] and events[-1].get('status')=='MANUAL'
                and not (folder/'ready.json').exists() and not (folder/'resume-project.json').exists()):
            (folder/'manual-project.once').touch(mode=0o600,exist_ok=False)
            notice['resume_existing_project']=True
    return notice


def worker_state(lane, state, **extra):
    # Only write on transitions. Idle keepalives do not touch the SSD.
    dest=BASE.parent/f'worker-{lane}.json'
    tmp=dest.with_suffix(f'.{os.getpid()}.tmp')
    tmp.write_text(json.dumps(dict(lane=lane,pid=os.getpid(),at=time.time(),state=state,**extra)))
    os.replace(tmp,dest)


def offer(lane, reader, writer):
    """The resident operator accepts one server-assigned job, never an arbitrary webhook payload."""
    wake = time.time()
    subprocess.run(['ego-browser','skill'],check=True,timeout=4,capture_output=True)
    if not SCRIPT.is_file() or not (BASE.parent/'profile.json').is_file():
        raise ValueError('Missing browser configuration')
    worker_state(lane,'offered')
    writer.write(b'TAKE\n')
    writer.flush()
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


def listen(lane):
    with subprocess.Popen(COMMAND,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL) as p:
        try:
            p.stdin.write(json.dumps(dict(action='listen',lane=lane)).encode()+b'\n')
            p.stdin.flush()
            ready=False
            while True:
                line=p.stdout.readline(80)
                if line==b'READY\n':
                    if not ready:
                        worker_state(lane,'ready')
                    ready=True
                elif ready and line==b'OFFER\n':
                    ready=False
                    offer(lane,p.stdout,p.stdin)
                else:
                    raise ConnectionError('Standby disconnected')
        finally:
            if p.poll() is None:
                p.kill()


def serve(lane):
    backoff = 3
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
        time.sleep(backoff)
        backoff=min(60,backoff*2)


def install_worker(lane):
    """User-session launchd job. Only the assigned Helium operator starts its lane."""
    label=f'local.feimu.ego.{lane}'
    domain=f'gui/{os.getuid()}'
    dest=Path.home()/'Library'/'LaunchAgents'/(label+'.plist')
    executable=Path.home()/'.local/bin/feimu-ego'
    if not executable.samefile(__file__) or not SCRIPT.is_file() or not (BASE.parent/'profile.json').is_file():
        raise ValueError('Private bridge installation incomplete')
    path=f'{executable.parent}:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin'
    data=plistlib.dumps(dict(Label=label,RunAtLoad=True,KeepAlive=True,ThrottleInterval=15,
        ProgramArguments=[str(executable),'serve',str(lane)],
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
    print('INSTALLED',lane)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    actions = parser.add_subparsers(dest='action',required=True)
    actions.add_parser('pending')
    actions.add_parser('claim')
    actions.add_parser('fast')
    resume=actions.add_parser('resume-project')
    resume.add_argument('ticket')
    resume.add_argument('--project',required=True)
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
    if req['action']=='install-worker':
        return install_worker(req['lane'])
    if req['action']=='serve':
        return serve(req['lane'])
    if req['action']=='warm-page':
        print(json.dumps(warm_page(req['lane'])))
        return
    if req['action']=='resume-project':
        answer=resume_project(req['ticket'],req['project'])
        print(json.dumps(answer,ensure_ascii=False) if isinstance(answer,dict) else answer)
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
        if req['action']=='confirm-empty':
            task = json.loads((folder/'task.json').read_text())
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
    if req['action']=='confirm-empty' and response=='CONFIRMED_EMPTY':
        print(response,flush=True)
        try:
            if task.get('reason')=='parallel' and not park_confirmed(folder,task,req,response):
                print('原单已确认未生成，首页待核对。请保留现场，勿重发。',file=sys.stderr)
        except (KeyError,TypeError,OSError,ValueError,subprocess.SubprocessError):
            print('原单已确认未生成，首页未确认。请保留现场，勿重发。',file=sys.stderr)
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
