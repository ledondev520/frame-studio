"""Compute the shortage, not just the number of idle GPUs. Shared by API and provisioner."""
import json
import checkpoints
import preparation
MAX_CARDS=16
MAX_JOB_CARDS=6
FRESH=100
# Flow renders on the VPS (video: owner's Flow worker, images: always): none of it is GPU demand.
GPU="coalesce(renderer,'h3')='h3' AND coalesce(precision,'quantized')!='image-bf16'"
def requeue_expired(c,t):
    # A provider may already have accepted the image. A lease expiry is not a refusal.
    c.execute("""UPDATE jobs SET state='failed', message='图片接口中断，请核原单，勿重复创建',
                 lease=NULL,deadline=NULL,wid=NULL,updated=?
                 WHERE state='running' AND deadline<? AND engine IN ('image-api','banana3','openai')""",(t,t))
    # The browser may already have submitted. Losing the worker never authorizes replay.
    c.execute("""UPDATE jobs SET state='failed', message='网页接管中断，请核对原任务，勿重复生成',
                 lease=NULL,deadline=NULL,wid=NULL,updated=?
                 WHERE state='running' AND deadline<? AND wid='flow:ego'""",(t,t))
    c.execute("UPDATE jobs SET state='queued',progress=0,message='GPU 断线，保留已完成镜头并等待重新调度',lease=NULL,deadline=NULL,wid=NULL,updated=? WHERE state='running' AND deadline<?",(t,t))
def requeue_device(c,device,t):
    # A confirmed runtime 404 fences off its lease immediately; checkpoints survive.
    count=c.execute("UPDATE jobs SET state='queued',progress=0,message='GPU 运行时已断开，正在自动重新调度',lease=NULL,deadline=NULL,wid=NULL,updated=? WHERE state='running' AND instr(wid,?||'/')=1",(t,device)).rowcount
    c.execute("UPDATE shot_tasks SET state='open',helper=NULL,ticket=NULL,deadline=NULL,size=NULL WHERE state='taken' AND instr(helper,?||'/')=1",(device,))
    return count
def setup(c):
    c.execute('create table if not exists worker_caps(id text primary key,shots int,relay int,hd int,fast int,append_ok int,hd_fast int default 0)')
    cols={r[1] for r in c.execute('pragma table_info(worker_caps)')}
    if 'hd_fast' not in cols:c.execute('alter table worker_caps add column hd_fast int default 0')
    c.execute('create table if not exists pool_signal(device text primary key,mode text,stage text,until integer)')
    c.execute('create table if not exists worker_drain(device text primary key)')
def register(c,wid,d):
    c.execute('insert or replace into worker_caps(id,shots,relay,hd,fast,append_ok,hd_fast) values(?,?,?,?,?,?,?)',(wid,*(int(d.get(k) is True) for k in ('shot_v1','relay_v1','finish_v2','turbo8','append_v1','hd_fast'))))
def cuts(shots,route):
    return [i for i,s in enumerate(shots) if i and s.get('cut') is True] if len(shots)>=3 and route!='continuous' else []
def device(wid):return wid.partition('/')[0]
def _live_workers(c,t):
    return {r['id']:r for r in c.execute("""SELECT w.id,coalesce(m.precision,'quantized') mode,k.shots,k.relay,k.hd,k.fast,k.append_ok,coalesce(k.hd_fast,0) hd_fast
        FROM workers w LEFT JOIN worker_modes m ON m.id=w.id LEFT JOIN worker_caps k ON k.id=w.id
        WHERE w.seen>? AND NOT EXISTS(SELECT 1 FROM worker_drain d WHERE w.id=d.device OR instr(w.id,d.device||'/')=1)""",(t-FRESH,))}
def _compatible(wr,j):
    mode=j['precision'] or 'quantized'
    q=j['quality'] or 'standard'
    am=j['audio_mode'] or 'original'
    tot=j['total_seconds'] if 'total_seconds' in j.keys() else None
    return (wr['mode']==mode and
        ((q not in ('hd','hd_fast') and am=='original') or bool(wr['hd'])) and
        (q!='fast' or bool(wr['fast'])) and
        (q!='hd_fast' or bool(wr['hd_fast'])) and
        (not tot or tot==j['seconds'] or bool(wr['append_ok'])))
def need(c,t):
    workers=_live_workers(c,t)
    jobs=list(c.execute("select * from jobs where "+GPU+" and state in ('planning','queued','running') order by case state when 'running' then 0 else 1 end,created,rowid"))
    tasks={}
    for s in c.execute("""select s.* from shot_tasks s join jobs j on j.id=s.job_id and j.lease=s.epoch where j.state='running'"""):
        tasks.setdefault(s['job_id'],[]).append(s)
    busy={j['wid'] for j in jobs if j['state']=='running'}
    busy.update(s['helper'] for group in tasks.values() for s in group if s['state']=='taken' and s['deadline']>=t)
    idle={w for w in workers if w not in busy}
    missing=[]
    for j in jobs:
        mode=j['precision'] or 'quantized'
        avail=sorted((w for w in idle if _compatible(workers[w],j)),key=lambda w:(not workers[w]['relay'],w))
        if j['state'] in ('planning','queued'):
            owner=avail.pop(0) if avail else None
            if owner:idle.remove(owner)
            else:missing.append(mode)
            if j['state']=='planning':continue
            saved={r[0] for r in c.execute('SELECT ix FROM shot_checkpoints WHERE job=? AND spec=?',(j['id'],checkpoints.spec(j)))}
            count=min(MAX_JOB_CARDS-1,len(set(cuts(json.loads(j['shots']),j['route']))-saved))
        else:
            owner=j['wid']
            group=tasks.get(j['id'],[])
            count=min(sum(s['state']=='open' for s in group),max(0,MAX_JOB_CARDS-1-sum(s['state']=='taken' and s['deadline']>=t for s in group)))
        relay=owner is None or (owner in workers and workers[owner]['relay'])
        if owner and (owner not in workers or not workers[owner]['shots']):continue
        for _ in range(count):
            w=next((w for w in avail if workers[w]['shots'] and ((relay and workers[w]['relay']) or (owner and device(w)==device(owner)))),None)
            if w:idle.remove(w);avail.remove(w)
            elif relay:missing.append(mode)
    return missing

def device_compatible_with_pending(c,dev,t):
    workers=[wr for wid,wr in _live_workers(c,t).items() if device(wid)==dev]
    if not workers:return True
    jobs=list(c.execute("select * from jobs where state in ('planning','queued') and "+GPU))
    if any(_compatible(wr,j) for wr in workers for j in jobs):return True
    open_jobs=list(c.execute("select distinct j.* from jobs j join shot_tasks s on s.job_id=j.id and s.epoch=j.lease where j.state='running' and s.state='open'"))
    return any(_compatible(wr,j) for wr in workers for j in open_jobs)

def queue_positions(c):
    rows=c.execute("SELECT id,ROW_NUMBER() OVER (PARTITION BY COALESCE(precision,'quantized') ORDER BY created,id) FROM jobs WHERE state='queued' AND "+GPU).fetchall()
    return {r[0]:r[1] for r in rows}

def queue_position(c,job,t=None):
    if not job or job['state']!='queued':return None
    mode=job['precision'] or 'quantized'
    ids=[r[0] for r in c.execute("SELECT id FROM jobs WHERE state='queued' AND "+GPU+" AND COALESCE(precision,'quantized')=? ORDER BY created,id",(mode,))]
    return (ids.index(job['id'])+1) if job['id'] in ids else 1

def state_context(c,t):
    workers=_live_workers(c,t)
    positions=queue_positions(c)
    busy_ids={r[0] for r in c.execute("SELECT wid FROM jobs WHERE state='running' AND wid IS NOT NULL")}
    busy_ids.update(r[0] for r in c.execute("SELECT s.helper FROM shot_tasks s JOIN jobs j ON j.id=s.job_id AND j.lease=s.epoch WHERE j.state='running' AND s.state='taken' AND s.deadline>=?",(t,)))
    signals=list(c.execute('SELECT device,mode,stage FROM pool_signal WHERE until>?',(t,)))
    return {'workers':workers,'positions':positions,'busy_ids':busy_ids,'signals':signals,'prep':preparation.visible(c,t)}

def cluster_summary(c,t,ctx=None):
    workers=ctx['workers'] if ctx is not None else _live_workers(c,t)
    row=c.execute("SELECT SUM(CASE WHEN state='running' THEN 1 ELSE 0 END),SUM(CASE WHEN state='running' AND updated<? THEN 1 ELSE 0 END),SUM(CASE WHEN state IN ('planning','queued') THEN 1 ELSE 0 END) FROM jobs WHERE "+GPU+" AND state IN ('planning','queued','running')",(t-FRESH,)).fetchone()
    running,recovering,queued=(int(v or 0) for v in row)
    live_devices={device(w) for w in workers}
    raw_sig=ctx['signals'] if ctx is not None else c.execute('SELECT device,stage FROM pool_signal WHERE until>?',(t,))
    signals=[r for r in raw_sig if r['device'] not in live_devices]
    return {'online_count':len(workers),'running_jobs':running,'recovering_jobs':recovering,'queued_jobs':queued,
            'preparation':ctx['prep'] if ctx is not None else preparation.visible(c,t),
            'loading_count':sum(r['stage']=='loading' for r in signals),
            'requesting_count':sum(r['stage']=='request' for r in signals),
            'runtime_limit':any(r['stage']=='limit' for r in signals)}

def wait_message(c,mode,t,job=None,*,pos=None,workers=None,busy_ids=None,labels=None,ctx=None):
    if ctx is not None:
        if workers is None:workers=ctx['workers']
        if busy_ids is None:busy_ids=ctx['busy_ids']
        if labels is None:labels={r['stage'] for r in ctx['signals'] if r['mode']==mode}
        if pos is None and job is not None and job['state']=='queued':pos=ctx['positions'].get(job['id'],1)
    if labels is None:labels={r[0] for r in c.execute('select stage from pool_signal where mode=? and until>?',(mode,t))}
    if workers is None:workers=_live_workers(c,t)
    if pos is None and job is not None:pos=queue_position(c,job,t)
    prefix=f'队列第 {pos} 位 · ' if pos else ''
    if 'limit' in labels and 'loading' not in labels:
        return prefix+'Google 当前活动运行时已达上限，等待现有卡空闲或名额释放；任务已保存'
    compat=[w for w in workers.values() if (_compatible(w,job) if job is not None else w['mode']==mode)]
    if compat:
        if busy_ids is None:
            busy_ids={r[0] for r in c.execute("SELECT wid FROM jobs WHERE state='running' AND wid IS NOT NULL")}
            busy_ids.update(r[0] for r in c.execute("SELECT s.helper FROM shot_tasks s JOIN jobs j ON j.id=s.job_id AND j.lease=s.epoch WHERE j.state='running' AND s.state='taken' AND s.deadline>=?",(t,)))
        busy_n=sum(1 for w in compat if w['id'] in busy_ids)
        if busy_n:
            if 'loading' in labels:return f'{prefix}已有 {len(compat)} 张 GPU 在线渲染，新卡也在加载模型，空闲后自动接单'
            return f'{prefix}已有 {len(compat)} 张 GPU 正在渲染前序任务，空闲后自动接单'
        return f'{prefix}已有空闲 GPU 在线，即将接单'
    if workers:
        if 'loading' in labels:return f'{prefix}当前在线显卡规格不匹配，Colab 已分配新 GPU 正在准备模型'
        if 'denied' in labels:return f'{prefix}当前在线显卡规格或版本不匹配，Colab 库存或账号额度受限；任务已保存，将自动重试'
        if 'request' in labels:return f'{prefix}当前在线显卡规格不匹配，正在向 Colab 申请匹配的 GPU'
        return f'{prefix}当前在线显卡规格或版本不匹配，等待匹配的 GPU 接单'
    if 'loading' in labels:return prefix+'Colab 已分配 GPU，正在准备模型，完成后自动接单'
    if 'request' in labels:return prefix+'正在向 Colab 申请 GPU，已有空闲卡可直接接单'
    if 'denied' in labels:return prefix+'Colab 库存或账号额度受限，任务已保存，将自动重试'
    return (f'队列第 {pos} 位，等待 GPU 接单' if pos and pos>1 else None)
