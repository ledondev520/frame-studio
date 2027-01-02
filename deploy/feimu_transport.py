"""Private Mac transfer protocol. Never repeat an arm or a browser submission."""
from contextlib import contextmanager
import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time


@contextmanager
def deadline(proc, seconds):
    # SSH keepalives alone cannot detect a wedged but connected remote process.
    if proc is None:
        yield
        return
    timer=threading.Timer(seconds,proc.kill)
    timer.start()
    try:
        yield
    finally:
        timer.cancel()


def unpack(stream, home):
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


def request(command, home, req, source=None):
    with subprocess.Popen(command,stdin=subprocess.PIPE,stdout=subprocess.PIPE) as p:
        with deadline(p,180 if source else 90):
            try:
                p.stdin.write(json.dumps(req).encode()+b'\n')
                if source:
                    with source.open('rb') as f:
                        shutil.copyfileobj(f,p.stdin)
                p.stdin.close()
                answer = unpack(p.stdout,home)
                if p.wait(timeout=30):
                    raise ValueError('Unconfirmed operation. Do not click again.')
                return answer
            finally:
                if p.poll() is None:
                    p.kill()


def result_state(task, req, *, park=False):
    return dict(req, action='delivery-state', lane=task['lane'],
                input_hash=task['input_hash'], park=park)


def same_file(path, req):
    if (path.is_symlink() or not path.is_file() or path.stat().st_size!=req['size']
            or not 0<req['size']<=256*1024**2):
        return False
    with path.open('rb') as f:
        return hashlib.file_digest(f,'sha256').hexdigest()==req['digest']


def deliver(task, req, path, request, record):
    if task['reason']!='parallel' or task['kind']!='video':
        return request(req,path)
    # Durable proof only after the original MP4 passed the browser identity checks.
    # A failed transfer must not erase the original or request another generation.
    proof=path.parent/'download.json'
    with proof.open('x') as f:
        os.fchmod(f.fileno(),0o600)
        json.dump(dict(req,at=time.time()),f)
        f.flush()
        os.fsync(f.fileno())
    try:
        if request(req,path)=='RETURNED':
            return 'RETURNED'
    except (OSError,ValueError,subprocess.SubprocessError):
        pass
    attempts=0
    for delay in (2,5,12,25,45):
        time.sleep(delay)
        try:
            state=request(result_state(task,req))
            if state=='RETURNED':
                record('receipt-confirmed')
                return state
            if state=='WAIT':
                continue
            if state!='UPLOAD' or attempts>=2 or task['expires']<=time.time()+45 or not same_file(path,req):
                break
            attempts+=1
            record('resume-transfer',attempt=attempts)
            if request(req,path)=='RETURNED':
                return 'RETURNED'
        except (OSError,ValueError,subprocess.SubprocessError):
            continue
    return 'RECEIPT_ONLY'


def recover_page(client, lane):
    """Only the last downloaded resident result can release its own detail view."""
    root=client.BASE.parent
    read=client.private_json
    w=read(root/f'worker-{lane}.json')
    if (w.get('lane')!=lane or w.get('state')!='page-offline'
            or w.get('page') not in ('unavailable','page-held')):
        return False
    draft=root/f'draft-{lane}.json'
    if not draft.is_file():
        return False
    info=read(draft)
    folder=client.home(info['ticket'])
    proof=folder/'download.json'
    once=folder/'park-result.once'
    path=folder/'result.mp4'
    if not proof.is_file() or not path.is_file():
        return False
    if once.exists():
        return True
    req=read(proof)
    task=read(folder/'task.json')
    ready=read(folder/'ready.json')
    asset=read(folder/'result-source.json')
    profile=read(root/'profile.json')
    entry=profile['projects'][str(lane)]
    page=read(folder/'page.json')
    if (not 0<=time.time()-req['at']<3600 or not info.get('origin')
            or not (folder/'click.once').is_file() or req['matched'] is not True
            or task['mode']!='submit' or task['reason']!='parallel' or task['kind']!='video'
            or task['lane']!=lane or task['ticket']!=folder.name or req['ticket']!=task['ticket']
            or not profile['account']==task['account']==req['account']==ready['account']
            or not entry['project']==page['project']==asset['project']==req['project']==ready['project']
            or not client.page_space(task)==page['space']==ready['space'] or entry['label']!=page['label']
            or req['source']!=asset['media'] or req['source'] in ready['known']
            or not same_file(path,req)):
        return True
    # Only the maintenance process calls this after the original lease closed.
    # It cannot send a file, accept a ticket or grant a click.
    status=client.request(result_state(task,req,park=True))
    if status=='IDLE' and not client.browser_available() and read(draft)==info and read(root/f'worker-{lane}.json')==w:
        result=client.browser(folder,'park-result',time.time()+35,warm_lane=lane)
        if result.get('parked') is True:
            print('AB'[lane-1],'result-parked')
    return True


PAGE_REFRESH_MAX_AGE_SECONDS = 12 * 3600
PAGE_REFRESH_MIN_GAP_SECONDS = 6 * 3600
PAGE_REFRESH_WINDOW_SECONDS = 300


def refresh_active(client, lane):
    path=client.BASE.parent/f'project-{lane}.refresh'
    if not path.exists():
        return False
    try:
        until=client.private_json(path).get('until',0)
        if isinstance(until,(int,float)) and until>time.time():
            return True
    except (OSError,ValueError,TypeError,AttributeError):
        pass
    path.unlink(missing_ok=True)
    return False


def _write_private_json(path, data):
    tmp=path.with_suffix(f'.{os.getpid()}.tmp')
    with tmp.open('w') as f:
        os.fchmod(f.fileno(),0o600)
        json.dump(data,f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp,path)


def maybe_refresh_page(client, lane):
    """Two-phase idle full-document reload for long-lived resident Flow tabs."""
    root=client.BASE.parent
    read=client.private_json
    marker=root/f'project-{lane}.refresh'
    if any((root/name).exists() for name in (
            f'project-{lane}.pending',f'project-{lane}.review',f'project-{lane}.cooldown',
            f'project-{lane}.unproven',f'draft-{lane}.json')):
        marker.unlink(missing_ok=True)
        return None
    if not (root/'projects.enabled').is_file() or not client.SCRIPT.with_name('feimu_refresh.js').is_file():
        return None
    worker_path=root/f'worker-{lane}.json'
    if not worker_path.is_file():
        return None
    w=read(worker_path)
    now=time.time()
    stamp=root/f'project-{lane}.refreshed'
    if marker.exists():
        try:
            req=read(marker)
            if not isinstance(req.get('until'),(int,float)) or req['until']<=now:
                marker.unlink(missing_ok=True)
                return 'expired'
        except (OSError,ValueError,TypeError,AttributeError):
            marker.unlink(missing_ok=True)
            return 'expired'
        if w.get('lane')!=lane or w.get('state')!='page-offline' or w.get('page')!='cooldown':
            return 'waiting'
        if client.browser_available():
            return 'waiting'
        _write_private_json(stamp,dict(at=now,project=req.get('project')))
        try:
            res=client.browser(client.BASE,'refresh',now+75,warm_lane=lane)
            return 'refreshed' if res.get('refreshed') is True else 'skipped'
        finally:
            marker.unlink(missing_ok=True)
    if w.get('lane')!=lane or w.get('state')!='ready' or w.get('page')!='ok':
        return None
    if stamp.is_file():
        try:
            if now-read(stamp).get('at',0)<PAGE_REFRESH_MIN_GAP_SECONDS:
                return None
        except (OSError,ValueError,TypeError,AttributeError):
            pass
    ka_path=root/'keepalive.json'
    if not ka_path.is_file():
        return None
    history=read(ka_path)
    if not isinstance(history,list) or not history:
        return None
    latest=history[-1]
    lane_ka=latest.get('AB'[lane-1],{}) if isinstance(latest,dict) else {}
    origin=lane_ka.get('timeOrigin')
    if (not isinstance(latest.get('at'),(int,float)) or now-latest['at']>2*client.KEEPALIVE_SECONDS
            or lane_ka.get('state')!='ok' or not isinstance(origin,(int,float)) or origin<=0
            or now-origin/1000<PAGE_REFRESH_MAX_AGE_SECONDS):
        return None
    if client.browser_available():
        return None
    profile=read(root/'profile.json')
    entry=profile['projects'][str(lane)]
    _write_private_json(marker,dict(project=entry['project'],origin=origin,
                                    requested=now,until=now+PAGE_REFRESH_WINDOW_SECONDS))
    return 'scheduled'
