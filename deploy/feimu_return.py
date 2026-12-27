"""Mac-side private delivery ledger. No generation calls and no T3 addresses on the server."""
from contextlib import closing, contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import urllib.parse
import uuid

if __package__:
    from . import feimu_quiet
else:
    import feimu_quiet

HOME = Path.home()
ROOT = HOME / '.local/share/feimu-returns'
OUTPUT = HOME / 'Movies/飞幕回传'
T3 = HOME / '.local/bin/t3'
HEX = re.compile(r'[0-9a-f]{32}')
THREAD = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.:%/-]{1,700}')
CREATES = ('/api/create','/api/jobs','/api/create/flow','/api/jobs/flow')
HOST = 'https://studio.withkeya.com'


@contextmanager
def database():
    ROOT.mkdir(mode=0o700,parents=True,exist_ok=True)
    if ROOT.is_symlink() or ROOT.stat().st_mode & 0o077:
        raise ValueError('private directory required')
    ledger=ROOT/'returns.sqlite'
    if ledger.is_symlink():
        raise ValueError('invalid ledger')
    with closing(sqlite3.connect(ledger,timeout=8)) as db:
        if ledger.stat().st_mode & 0o077:
            ledger.chmod(0o600)
        db.row_factory=sqlite3.Row
        db.executescript("""
          CREATE TABLE IF NOT EXISTS routes(
            token TEXT PRIMARY KEY, thread TEXT NOT NULL, created INTEGER NOT NULL,
            root TEXT, due INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT 'waiting');
          CREATE TABLE IF NOT EXISTS files(
            job TEXT PRIMARY KEY, token TEXT NOT NULL, sha TEXT NOT NULL, kind TEXT NOT NULL,
            aspect TEXT NOT NULL, engine TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'fetch',
            path TEXT, sent INTEGER, receipt TEXT, error TEXT, due INTEGER NOT NULL DEFAULT 0);
          CREATE TABLE IF NOT EXISTS closed_returns(
            thread TEXT PRIMARY KEY, jobs TEXT NOT NULL, archived INTEGER NOT NULL,
            settled INTEGER NOT NULL, started INTEGER NOT NULL, run TEXT, msg TEXT,
            deferred INTEGER NOT NULL DEFAULT 0);
          CREATE TABLE IF NOT EXISTS local_files(job TEXT PRIMARY KEY,path TEXT,created INTEGER);
          CREATE TABLE IF NOT EXISTS requests(digest TEXT PRIMARY KEY, token TEXT NOT NULL);
          CREATE INDEX IF NOT EXISTS due_routes ON routes(due);
          CREATE INDEX IF NOT EXISTS due_files ON files(state,due);
        """)
        with db:
            yield db


def bind(method,route,body,base):
    """Called before sending a create. A lost HTTP response must not lose the destination."""
    route=re.sub('/+','/',urllib.parse.unquote(route.split('?',1)[0])).rstrip('/')
    if method!='POST' or route not in CREATES or base!=HOST:
        return body
    if isinstance(body,(bytes,bytearray)):
        try:
            body=json.loads(body)
        except (UnicodeError,ValueError):
            return body
    if not isinstance(body,dict):
        return body
    data=dict(body)
    data.pop('return_key',None)
    request=str(data.get('request_id','')).strip()
    if data.get('retry_image') or data.get('resume_of') or re.fullmatch('feimu-resume-[a-f0-9]{32}',request):
        return data
    tid=os.getenv('T3CODE_THREAD_ID','')
    if not THREAD.fullmatch(tid):
        return data
    if not re.fullmatch('[a-zA-Z0-9-]{16,100}',request):
        return data
    digest=hashlib.sha256((tid+'\0'+request).encode()).hexdigest()
    with database() as db:
        db.execute('INSERT OR IGNORE INTO requests VALUES(?,?)',(digest,uuid.uuid4().hex))
        token=db.execute('SELECT token FROM requests WHERE digest=?',(digest,)).fetchone()[0]
        db.execute("""INSERT INTO routes(token,thread,created) VALUES(?,?,?)
                      ON CONFLICT(token) DO UPDATE SET due=0 WHERE routes.state IN ('waiting','unmatched')""",
                   (token,tid,int(time.time())))
    data['return_key']=token
    return data


def sha(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f,'sha256').hexdigest()


def remember_file(jid,path):
    # Only a hint. Use the original if it still matches the server's full digest.
    if not HEX.fullmatch(jid) or not (ROOT/'returns.sqlite').is_file():
        return
    with database() as db:
        db.execute('INSERT OR REPLACE INTO local_files VALUES(?,?,?)',(jid,str(Path(path).resolve()),int(time.time())))
        db.execute("DELETE FROM local_files WHERE created<?",(int(time.time())-86400,))


def ingest(db,keys,items,now):
    grouped={key:[] for key in keys}
    for row in items:
        if row['token'] not in grouped or not all(HEX.fullmatch(row[k]) for k in ('root','id')):
            raise ValueError('unrelated receipt')
        grouped[row['token']].append(row)
    for token,rows in grouped.items():
        local=db.execute('SELECT * FROM routes WHERE token=?',(token,)).fetchone()
        if not local:
            raise ValueError('unknown route')
        if not rows:
            stale=now-local['created']>86400
            db.execute('UPDATE routes SET state=?,due=? WHERE token=?',
                       ('unmatched' if stale else 'waiting',2**60 if stale else now+60,token))
            continue
        roots={r['root'] for r in rows}
        if len(roots)!=1 or local['root'] and local['root'] not in roots:
            raise ValueError('ambiguous original')
        root=roots.pop()
        for row in rows:
            if row['state']!='done' or not row['media_sha']:
                continue
            if not re.fullmatch('[0-9a-f]{64}',row['media_sha']) or row['kind'] not in ('video','image'):
                raise ValueError('invalid media')
            db.execute('INSERT OR IGNORE INTO files(job,token,sha,kind,aspect,engine) VALUES(?,?,?,?,?,?)',
                       (row['id'],token,row['media_sha'],row['kind'],row['aspect'],row['engine']))
            prev=db.execute('SELECT * FROM files WHERE job=?',(row['id'],)).fetchone()
            if prev['token']!=token or prev['sha']!=row['media_sha']:
                raise ValueError('conflicting receipt')
        if any(r['state'] not in ('failed','cancelled','done') or
               r['state']=='done' and not r['media_sha'] for r in rows):
            state,due='waiting',now+25
        elif any(r['state']=='failed' for r in rows):
            # A later explicit retry may arrive well after the originating process exited.
            age=now-max(r['updated'] for r in rows)
            state,due='follow',now+(60 if age<3600 else 300 if age<7*86400 else 3600)
        else:
            state,due='complete',2**60
        db.execute('UPDATE routes SET root=?,state=?,due=? WHERE token=?',(root,state,due,token))


def check_server(cli):
    now=int(time.time())
    with database() as db:
        keys=[r[0] for r in db.execute('SELECT token FROM routes WHERE due<=? ORDER BY due LIMIT 100',(now,))]
    if keys:
        reply=cli._transport_json('POST','/api/return-status',{'keys':keys},timeout=20,member=True)
        items=reply['items']
        if any(r['token'] not in keys for r in items):
            raise ValueError('unrelated receipt')
        # An inconsistent receipt must not block unrelated threads.
        bad=0
        with database() as db:
            for key in keys:
                db.execute('SAVEPOINT ingest_route')
                try:
                    ingest(db,[key],[r for r in items if r['token']==key],now)
                except (KeyError,TypeError,ValueError):
                    db.execute('ROLLBACK TO ingest_route')
                    db.execute("UPDATE routes SET state='conflict',due=? WHERE token=?",(now+3600,key))
                    bad+=1
                db.execute('RELEASE ingest_route')
        if bad:
            raise ValueError('conflicting receipt')


def marker(jid):
    return 'FM-'+hashlib.sha256(('feimu-return-v1:'+jid).encode()).hexdigest()[:16]


def materialize(cli, row):
    jid,kind=row['job'],row['kind']
    info=cli._transport_json('GET','/api/creation/'+jid,timeout=20,member=True)['job']
    if (info['id']!=jid or info['state']!='done' or info['kind']!=kind or
            info['engine']!=row['engine'] or not info['media_ready'] or info['media_ver']!=row['sha'][:12]):
        raise ValueError('receipt mismatch')
    if row['engine']=='flow':
        cli._flow_receipt(info,jid,completed=True)
    elif row['engine'] in ('image-api','banana3','openai'):
        events=info.get('generation_usage') or []
        allowed={'image-api':('openai','gemini'),'banana3':('gemini',),'openai':('openai',)}
        if (kind!='image' or len(events)!=1 or info.get('actual_provider') not in allowed[row['engine']]
                or not events[0].get('model')
                or events[0].get('provider')!=info['actual_provider'] or events[0].get('image_count')!=1
                or (info['actual_provider']=='gemini' and events[0].get('model')!='gemini-nano-banana-3')):
            raise ValueError('image API receipt mismatch')
    with database() as db:
        local=db.execute('SELECT path FROM local_files WHERE job=?',(jid,)).fetchone()
    directory=OUTPUT/marker(jid)
    directory.mkdir(parents=True,mode=0o700,exist_ok=True)
    if directory.is_symlink() or OUTPUT.is_symlink():
        raise ValueError('invalid directory')
    with tempfile.TemporaryDirectory(dir=directory) as temp:
        part=Path(temp)/('video.mp4' if kind=='video' else 'image.png')
        if local and Path(local['path']).is_file() and sha(Path(local['path']))==row['sha']:
            shutil.copyfile(local['path'],part)
        else:
            cli._download_media(jid,info.get('watch_token',''),part,kind=kind)
        if sha(part)!=row['sha']:
            raise ValueError('file mismatch')
        with part.open('rb') as f:
            head=f.read(16)
        if kind=='image' and head.startswith(b'\x89PNG\r\n\x1a\n'):
            name='图片.png'
        elif kind=='image' and head.startswith(b'\xff\xd8\xff'):
            name='图片.jpg'
        elif kind=='video' and head[4:8]==b'ftyp':
            name='视频.mp4'
            subprocess.run([str(HOME/'.local/bin/video-qa-audit'),str(part),'--no-sheets','--judge','off',
                            '--out-dir',str(directory/'检查')],check=True,timeout=180,capture_output=True)
        else:
            raise ValueError('format mismatch')
        target=directory/name
        if target.is_symlink() or (target.exists() and sha(target)!=row['sha']):
            raise ValueError('destination changed')
        if not target.exists():
            os.link(part,target)
        # Keep the original and replacement identifiers together even if the CLI exited.
        receipt=directory/'原单.json'
        expected={'original':row['root'],'job':jid,'sha256':row['sha'],'file':name}
        if receipt.is_symlink() or (receipt.exists() and json.loads(receipt.read_text())!=expected):
            raise ValueError('receipt changed')
        if not receipt.exists():
            record=Path(temp)/'receipt'
            record.write_text(json.dumps(expected,ensure_ascii=False,indent=2)+'\n')
            os.link(record,receipt)
        return str(target)


def t3(*args,message=None):
    result=subprocess.run([str(T3),'thread',args[0],'--json',*args[1:]],text=True,input=message,capture_output=True,
                          check=True,timeout=30)
    data=json.loads(result.stdout)
    if data.get('error'):
        raise ValueError('unconfirmed T3 operation')
    return data


def seen(messages,row):
    expected=f"]({row['path']}) · {marker(row['job'])}"
    for msg in messages:
        run=msg.get('runId')
        if msg.get('role')!='user' or not run or row['receipt'] and run!=row['receipt']:
            continue
        if any(line.rstrip().endswith(expected) for line in (msg.get('text') or '').splitlines()):
            return run
    return None


def inspect_thread(tid):
    if not THREAD.fullmatch(tid):
        raise ValueError('invalid address')
    data=t3('show',tid,'--messages','50')
    if data['thread']['threadId']!=tid:
        raise ValueError('wrong thread')
    return data


def update(jid,state,*,wait=0,receipt=None,error=None,path=None):
    with database() as db:
        db.execute("""UPDATE files SET state=?,due=?,receipt=coalesce(?,receipt),error=?,
            path=coalesce(?,path),sent=CASE WHEN ?='sending' THEN ? ELSE sent END WHERE job=?""",
            (state,int(time.time())+wait,receipt,error,path,state,int(time.time()),jid))


def note(rows):
    lines=['飞幕成品已回到原会话，原单记录保存在成品同目录。请按原任务需要取用，保留已交版本。无需重复生成或再次对外提交。原任务已结束时只需确认收到。']
    for row in rows:
        path=Path(row['path'])
        if path.is_symlink() or not path.is_file() or sha(path)!=row['sha']:
            raise ValueError('media changed')
        aspect=row['aspect'] if re.fullmatch(r'[0-9]+:[0-9]+',row['aspect'] or '') else ''
        label=('图片' if row['kind']=='image' else '视频')+' '+aspect
        lines.append(f'[{label.strip()}]({path}) · {marker(row["job"])}')
    return '\n'.join(lines)


def waiting(t):
    return (t.get('pendingRequestCount',0)>0 or t.get('snoozed') or t.get('readOnly') or
            t.get('status') in ('waiting','interrupted','cancelled','rolled_back') or t.get('waitingForInput'))


def reconcile(rows):
    """A message in the actual source transcript, not queue acceptance, closes delivery."""
    tid=rows[0]['thread']
    snapshot=inspect_thread(tid)
    t=snapshot['thread']
    unsent=[]
    for row in rows:
        jid=row['job']
        receipt=seen(snapshot['messages'],row)
        if receipt:
            update(jid,'delivered',receipt=receipt)
        elif row['state'] in ('sending','uncertain'):
            update(jid,'uncertain',wait=180,error='no-readback')
        elif waiting(t):
            update(jid,row['state'],wait=120,error='waiting-for-user')
        elif t.get('activeRunId') or t.get('status')=='running':
            # CLI send would answer a new question if the active run pauses for input.
            update(jid,row['state'],wait=30,error='busy')
        else:
            unsent.append(row)
    return t,unsent


def claim(group,*,restore=None):
    # Reserve the whole group before any side effect, including process termination.
    with database() as db:
        if restore is not None:
            db.execute("""INSERT INTO closed_returns(thread,jobs,archived,settled,started)
                        VALUES(?,?,?,?,?)""",(restore['threadId'],json.dumps([r['job'] for r in group]),
                        restore['archived'],restore['settled'],int(time.time())))
        for row in group:
            n=db.execute("""UPDATE files SET state='sending',sent=?,due=? WHERE job=? AND state=?""",
                         (int(time.time()),int(time.time())+60,row['job'],row['state'])).rowcount
            if n!=1:
                raise ValueError('already reserved')


def send_group(group):
    if restoring(group[0]['thread']):
        return
    t,ready=reconcile(group)
    if not ready:
        return
    if t.get('archived') or t.get('settled'):
        for r in ready:
            update(r['job'],'restore',wait=60)
        return
    msg=note(ready)
    claim(ready)
    tid=t['threadId']
    result=t3('send',tid,'-',message=msg)
    if result.get('threadId')!=tid or not result.get('runId'):
        raise ValueError('send unconfirmed')
    for r in ready:
        update(r['job'],'uncertain',wait=30,receipt=result['runId'])
    reconcile([dict(r,state='uncertain',receipt=result['runId']) for r in ready])


def due_files(where="f.state!='delivered'",limit=60,*,include_pending=False):
    with database() as db:
        return db.execute('''SELECT f.*,r.thread,r.root FROM files f JOIN routes r USING(token)
                             WHERE '''+where+' AND f.due<=? ORDER BY f.due,f.rowid LIMIT ?',
                          (2**60 if include_pending else int(time.time()),limit)).fetchall()


def batches(rows):
    groups={}
    for row in rows:
        groups.setdefault(row['thread'],[]).append(row)
    for group in groups.values():
        for i in range(0,len(group),8):
            yield group[i:i+8]


def restoring(tid):
    with database() as db:
        return db.execute('SELECT 1 FROM closed_returns WHERE thread=?',(tid,)).fetchone() is not None


def relay_one():
    # Only a local, fixed, authenticated record selects the thread and file.
    for group in batches(due_files("f.state='restore'")):
        if restoring(group[0]['thread']):
            continue
        t,items=reconcile(group)
        if not items:
            continue
        msg=note(items)
        claim(items)
        return dict(threadId=t['threadId'],message=msg,archived=t.get('archived',False),
                    settled=t.get('settled',False),clientRequestId='feimu-return-'+marker(items[0]['job']).lower())
    return {}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        return None


def post_wake():
    """Send a content-free signal. Never expose the endpoint or the relay's response body."""
    hook=ROOT/'relay'
    if not hook.is_file() or hook.is_symlink() or hook.stat().st_mode & 0o077:
        return 'relay-config'
    url=hook.read_text().strip()
    if not url.startswith('https://relay.t3.codes/'):
        return 'relay-config'
    # Identify this client explicitly, as the separate Flow handoff sender does.
    request=urllib.request.Request(url,json.dumps({'event':'feimu.media.return.v1',
        'wake':uuid.uuid4().hex}).encode(),{'Content-Type':'application/json',
        'User-Agent':'Feimu-Studio/1.0 (Media Return)'})
    try:
        with urllib.request.build_opener(NoRedirect()).open(request,timeout=10) as response:
            if response.status!=202:
                return 'relay-unconfirmed'
            receipt=json.loads(response.read(4096))
    except urllib.error.HTTPError as exc:
        with exc:
            code=re.fullmatch(rb'error code: (\d{4})',exc.read(96).strip())
        return 'relay-http-'+str(exc.code)+('-'+code[1].decode('ascii') if code else '')
    except ValueError:
        return 'relay-unconfirmed'
    if not isinstance(receipt,dict) or not isinstance(receipt.get('deliveryId'),str) or not receipt['deliveryId'].strip():
        return 'relay-unconfirmed'
    return 'accepted'


def wake_relay(incident):
    """Only a blocked delivery should open a conversation with the operator."""
    stamp=ROOT/'relay-status.json'
    now=int(time.time())
    try:
        previous=json.loads(stamp.read_text())
        if (not isinstance(previous,dict) or not isinstance(previous.get('result'),str) or
                not all(type(previous.get(k)) is int for k in ('at','next','failures')) or
                not 0 < previous['next']-previous['at'] <= 300 or previous['failures']<0):
            previous={}
    except (FileNotFoundError,ValueError):
        previous={}
    if not incident:
        if previous.pop('incident',None):
            stamp.with_suffix('.tmp').write_text(json.dumps(previous))
            stamp.with_suffix('.tmp').replace(stamp)
        return None
    if not previous.get('incident'):
        previous={}
    if previous.get('result')=='accepted':
        return None
    if previous.get('at',0)<=now<previous.get('next',0):
        return previous['result']
    try:
        result=post_wake()
    except Exception as exc:
        result='relay-'+type(exc).__name__
    failures=0 if result=='accepted' else previous.get('failures',0)+1
    delay=(300,60,120,240,300)[min(failures,4)]
    record=dict(at=now,result=result,failures=failures,next=now+delay,incident=incident)
    stamp.with_suffix('.tmp').write_text(json.dumps(record))
    stamp.with_suffix('.tmp').replace(stamp)
    return None if not failures else result


def sweep(cli):
    if cli.base_url()!=HOST:
        raise ValueError('wrong service')
    errors=[]
    try:
        check_server(cli)
    except Exception as e:
        errors.append(type(e).__name__)
    for row in due_files("f.state='fetch'"):
        try:
            update(row['job'],'ready',path=materialize(cli,row))
        except Exception as e:
            update(row['job'],'fetch',wait=90,error=type(e).__name__)
            errors.append(type(e).__name__)
    for group in batches(due_files("f.state IN ('ready','sending','uncertain')")):
        try:
            send_group(group)
        except Exception as e:
            # A send may already have reached T3. Never resend on an exception.
            with database() as db:
                for r in group:
                    db.execute("""UPDATE files SET due=?,error=? WHERE job=? AND state!='delivered'""",
                               (int(time.time())+90,type(e).__name__,r['job']))
            errors.append(type(e).__name__)
    issues=feimu_quiet.drain(sys.modules[__name__])
    if due_files("""f.state IN ('uncertain','sending') AND f.sent<=strftime('%s','now')-300
            AND NOT EXISTS(SELECT 1 FROM closed_returns c WHERE c.thread=r.thread)""",1,include_pending=True):
        issues.append('receipt')
    errors.extend(issues)
    error=wake_relay(issues[0] if issues else None)
    if error:
        errors.append(error)
    return errors


def main():
    os.umask(0o077)
    with database():
        pass
    with (ROOT/'lock').open('a') as lock:
        # A manual receiver must distinguish a busy lock from an empty queue.
        flags=fcntl.LOCK_NB if sys.argv[1:]==['run'] else 0
        fcntl.flock(lock,fcntl.LOCK_EX | flags)
        if sys.argv[1:]==['relay-one']:
            print(json.dumps(relay_one(),ensure_ascii=False))
            return
        if sys.argv[1:]==['status']:
            with database() as db:
                for table in ('routes','files'):
                    print(table,dict(db.execute(f'SELECT state,count(*) FROM {table} GROUP BY state')))
                print('pending receipts',db.execute('SELECT count(*) FROM closed_returns').fetchone()[0])
            stamp=ROOT/'relay-status.json'
            if stamp.exists():
                issue=json.loads(stamp.read_text()).get('incident')
                if issue in ('transfer','receipt'):
                    print('attention',issue)
            return
        if sys.argv[1:]==['verify']:
            for group in batches(due_files("f.state IN ('sending','uncertain')",include_pending=True)):
                reconcile(group)
            with database() as db:
                deferred=db.execute('SELECT * FROM closed_returns WHERE deferred=1').fetchall()
            for entry in deferred:
                feimu_quiet.finish(sys.modules[__name__],entry,confirm=True)
            return
        if sys.argv[1:]!=['run']:
            raise ValueError('expected run, relay-one, verify or status')
        import feimu_flow as cli
        errors=sweep(cli)
        with database() as db:
            states=dict(db.execute('SELECT state,count(*) FROM files GROUP BY state'))
        stamp=ROOT/'health.json'
        check=json.dumps({'at':int(time.time()),'files':states,'errors':errors[:10]})
        stamp.with_suffix('.tmp').write_text(check)
        stamp.with_suffix('.tmp').replace(stamp)


if __name__=='__main__':
    try:
        main()
    except BlockingIOError:
        pass
    except Exception as error:
        print('Feimu return check:', type(error).__name__,file=sys.stderr)
        sys.exit(1)
