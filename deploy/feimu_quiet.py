"""Local handoff for settled/archived recipients. Only exceptions wake the operator."""
import json
from pathlib import Path
import subprocess

APP = '/Applications/T3 Code (Beta).app/Contents/MacOS/T3 Code (Beta)'
TOOLS = Path(__file__).with_name('feimu_return_tools.js')
ACTIVE = {'preparing','queued','starting','running','waiting'}


def call(op,tid,**fields):
    # No prompts, ids or bearer credentials in command-line arguments.
    result=subprocess.run([APP,str(TOOLS)],input=json.dumps(dict(op=op,threadId=tid,**fields)),
        text=True,capture_output=True,check=True,timeout=30,
        env=dict(HOME=str(Path.home()),PATH='/usr/bin:/bin',ELECTRON_RUN_AS_NODE='1'))
    return json.loads(result.stdout)


def snapshot(tid,**kwargs):
    data=call('read',tid,**kwargs)
    if data['thread']['threadId']!=tid:
        raise ValueError('wrong destination')
    return data


def idle(data):
    t=data['thread']
    return (t['status'] in ('idle','completed') and not t['activeRunId'] and t['pendingRequestCount']==0
            and not any(t.get(k) for k in ('pendingBackgroundTasks','pendingQuestionRequestIds',
                'snoozed','blockedOnThreadWait','readOnly','waitingForInput'))
            and not any(r['status'] in ACTIVE for r in data['recentRuns']))


def check_history(ret,tid,group,data):
    marks={ret.marker(r['job']):r for r in group}
    found=set()
    for _ in range(30):
        for item in data['items']:
            if item.get('textTruncated'):
                raise ValueError('partial history')
            for mark in list(marks):
                if mark not in (item.get('text') or ''):
                    continue
                found.add(mark)
                if item['sourceThreadId']!=tid or item['type']!='user_message' or item['status']!='completed':
                    continue
                row=marks[mark]
                receipt=ret.seen([dict(role='user',text=item['text'],runId=item['runId'])],row)
                if not receipt:
                    raise ValueError('conflicting marker')
                ret.update(row['job'],'delivered',receipt=receipt)
                del marks[mark]
        if not data['hasMore'] or not marks:
            if found.intersection(marks):
                raise ValueError('marker without receipt')
            return list(marks.values())
        if data.get('earlierPosition') is None:
            break
        data=snapshot(tid,beforePosition=data['earlierPosition'])
    raise ValueError('incomplete history')


def begin(ret,group):
    tid=group[0]['thread']
    if not ret.THREAD.fullmatch(tid):
        raise ValueError('invalid destination')
    data=snapshot(tid)
    t=data['thread']
    if not idle(data):
        if t.get('readOnly') or t.get('status') not in ACTIVE|{'idle','completed'}:
            raise ValueError('unavailable recipient')
        for r in group:
            ret.update(r['job'],'restore',wait=60,error='busy' if t['activeRunId'] else 'waiting-for-user')
        return
    ready=check_history(ret,tid,group,data)
    if not ready:
        return
    msg=ret.note(ready)
    key='feimu-return-'+ret.marker(ready[0]['job']).lower()
    # Reserve before unarchiving as well. Never overwrite the previous state
    # with the temporarily opened one after a restart or a lost response.
    ret.claim(ready,restore=t)
    if t['archived']:
        call('unarchive',tid)
        opened=snapshot(tid)
        if not idle(opened) or opened['thread']['archived'] or opened['thread']['latestRunId']!=t['latestRunId']:
            raise ValueError('changed during unarchive')
    result=call('send',tid,clientRequestId=key,message=msg)
    if (result.get('threadId')!=tid or not result.get('runId') or not result.get('messageId')
            or result.get('delivery') not in ('started','queued')):
        raise ValueError('unconfirmed send')
    with ret.database() as db:
        db.execute('UPDATE closed_returns SET run=?,msg=? WHERE thread=?',
                   (result['runId'],result['messageId'],tid))
        db.executemany('UPDATE files SET receipt=? WHERE job=?',[(result['runId'],r['job']) for r in ready])


def finish(ret,entry,*,confirm=False):
    tid,run=entry['thread'],entry['run']
    if not ret.THREAD.fullmatch(tid):
        raise ValueError('invalid destination')
    if run and not entry['deferred']:
        result=call('wait',tid,runId=run)
        if result.get('threadId')!=tid or result.get('runId')!=run:
            raise ValueError('wrong run')
        if result.get('next'):
            with ret.database() as db:
                db.execute('UPDATE closed_returns SET deferred=1 WHERE thread=?',(tid,))
            return
        if result['status']=='waiting':
            raise ValueError('needs attention')
        if result.get('timedOut') and result['status'] in ACTIVE:
            return
        if result['status']!='completed':
            raise ValueError('return run did not finish')
    if entry['deferred'] and not confirm:
        # No further wait or status requests for a run delegated to a completion wake.
        raise ValueError('manual receipt required')
    data=snapshot(tid)
    with ret.database() as db:
        rows=[db.execute('''SELECT f.* FROM files f JOIN routes r USING(token)
                            WHERE f.job=? AND r.thread=?''',(job,tid)).fetchone()
              for job in json.loads(entry['jobs'])]
    if not rows or not all(rows):
        raise ValueError('missing group')
    # Recover after a crash or lost send response by reading, never by resending.
    expected=ret.note(rows)
    matches=[i for i in data['items'] if i['type']=='user_message' and i['sourceThreadId']==tid
             and i['status']=='completed' and i['runId'] and (not run or
             (i['runId']==run and i['messageId']==entry['msg'])) and i['text']==expected
             and all(not r['receipt'] or r['receipt']==i['runId'] for r in rows)]
    if len(matches)!=1:
        raise ValueError('uncertain receipt')
    run=matches[0]['runId']
    for row in rows:
        if row['state']!='delivered':
            ret.update(row['job'],'delivered',receipt=run)
    for field,action in (('settled','settle'),('archived','archive')):
        t=data['thread']
        if t['latestRunId']!=run:
            break  # Newer work owns the thread now.
        if not idle(data):
            if t['activeRunId']==run and t['status']=='running':
                return
            raise ValueError('recipient not idle')
        if entry[field] and not t[field]:
            call(action,tid)
            data=snapshot(tid)
            if not data['thread'][field]:
                raise ValueError('restore unconfirmed')
    with ret.database() as db:
        db.execute('DELETE FROM closed_returns WHERE thread=?',(tid,))


def drain(ret):
    # One batch per recipient at a time. Return to launchd while a run is busy.
    with ret.database() as db:
        pending=db.execute('SELECT * FROM closed_returns ORDER BY started').fetchall()
    handling={r['thread'] for r in pending}
    errors=[]
    for entry in pending:
        try:
            finish(ret,entry)
        except Exception:
            errors.append('receipt')
    for group in ret.batches(ret.due_files("""f.state='restore' AND NOT EXISTS
            (SELECT 1 FROM closed_returns c WHERE c.thread=r.thread)""")):
        tid=group[0]['thread']
        if tid in handling:
            continue
        if len(handling)-len(pending)>=6:
            break
        handling.add(tid)
        try:
            begin(ret,group)
        except Exception:
            errors.append('transfer')
    return errors
