#!/usr/bin/env python3
import shutil
import threading
import gcs_store
import media
import refs
import model_cache
import checkpoints
import director
import image_director
import sampling
import preparation
import shot_tasks, fleet, shot_relay, usage_ledger, openai_tools, packager
import base64, contextlib, hashlib, hmac, json, os, re, secrets, sqlite3, time, uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
ROOT=Path(__file__).resolve().parent
DATA=Path(os.environ.get("STUDIO_DATA","/var/lib/h3-studio"))
KEYS=Path(os.environ.get("STUDIO_KEYS","/etc/h3-studio"))
ORIGIN=os.environ.get("STUDIO_ORIGIN","https://withkeya.com")
PREFIX=os.environ.get("STUDIO_PREFIX","/h3-studio")
PUBLIC_ORIGIN=os.environ.get("STUDIO_PUBLIC_ORIGIN","https://studio.withkeya.com")
ALLOWED_ORIGINS={o.strip() for o in os.environ.get("STUDIO_ALLOWED_ORIGINS",f"{ORIGIN},{PUBLIC_ORIGIN}").split(",") if o.strip()}
PORT=int(os.environ.get("STUDIO_PORT","18763"))
def valid_origin(o):return bool(o) and (o==ORIGIN or o in ALLOWED_ORIGINS)
MAX_PENDING=600
MAX_VISITOR_PENDING=20
MAX_IP_SUBMISSIONS=300
MAX_IP_DIRECTOR=300
MAX_IP_INSPIRE=300
MAX_IP_UPLOADS=300
MAX_IP_TOPICS=360
def key(n):return (KEYS/n).read_text().strip()
def now():return int(time.time())
def pack(x):return json.dumps(x,ensure_ascii=False,separators=(",",":"))
def _watch_secret():
 p=DATA/"watch.key"
 if not p.is_file():
  DATA.mkdir(parents=True,exist_ok=True)
  tmp=p.with_suffix(".tmp");fd=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_TRUNC,0o600)
  try:os.write(fd,secrets.token_bytes(32))
  finally:os.close(fd)
  tmp.replace(p)
 return p.read_bytes()
def watch_token(jid):return hmac.new(_watch_secret(),("watch:"+jid).encode(),hashlib.sha256).hexdigest()[:32]
def valid_watch(jid,tok):return isinstance(jid,str) and isinstance(tok,str) and bool(re.fullmatch(r"[a-f0-9]{32}",tok)) and hmac.compare_digest(watch_token(jid),tok)
@contextlib.contextmanager
def db():
 c=sqlite3.connect(DATA/"studio.sqlite",timeout=25,isolation_level=None);c.row_factory=sqlite3.Row
 c.execute("PRAGMA busy_timeout=25000")
 try:
  c.execute("BEGIN IMMEDIATE");yield c;c.commit()
 except: c.rollback();raise
 finally:c.close()
def setup():
 DATA.mkdir(parents=True,exist_ok=True);media.initialize(DATA);_watch_secret()
 with sqlite3.connect(DATA/"studio.sqlite") as c:
  c.execute("PRAGMA journal_mode=WAL");checkpoints.setup(c)
  c.executescript("""CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, request TEXT UNIQUE, prompt TEXT, shots TEXT, seconds INTEGER, state TEXT, progress INTEGER, message TEXT, created INTEGER, updated INTEGER, wid TEXT, gpu TEXT, lease TEXT, deadline INTEGER, tries INTEGER DEFAULT 0, result TEXT);
  CREATE TABLE IF NOT EXISTS worker_modes(id TEXT PRIMARY KEY,precision TEXT NOT NULL);
  CREATE TABLE IF NOT EXISTS flow_status(id INTEGER PRIMARY KEY CHECK(id=1),seen INTEGER,auth INTEGER,model TEXT,image_model TEXT,cap INTEGER,message TEXT);
  CREATE TABLE IF NOT EXISTS video_api_attempts(job TEXT NOT NULL,spec TEXT NOT NULL,shot INTEGER NOT NULL,PRIMARY KEY(job,spec,shot));
  CREATE TABLE IF NOT EXISTS pairs(verifier TEXT PRIMARY KEY, device TEXT, gpu TEXT, code TEXT UNIQUE, expiry INTEGER, approved INTEGER DEFAULT 0);
  CREATE TABLE IF NOT EXISTS workers(id TEXT PRIMARY KEY,gpu TEXT,seen INTEGER);
  CREATE TABLE IF NOT EXISTS drafts(id INTEGER PRIMARY KEY CHECK(id=1),data TEXT,updated INTEGER);
  CREATE TABLE IF NOT EXISTS activations(digest TEXT PRIMARY KEY,expiry INTEGER NOT NULL);
  CREATE TABLE IF NOT EXISTS sessions(digest TEXT PRIMARY KEY,expiry INTEGER);
  CREATE TABLE IF NOT EXISTS throttles(ip TEXT PRIMARY KEY,minute INTEGER,n INTEGER);
  CREATE TABLE IF NOT EXISTS ref_owners(id TEXT PRIMARY KEY,visitor TEXT,created INTEGER NOT NULL);
  CREATE TABLE IF NOT EXISTS topics(id TEXT PRIMARY KEY,visitor TEXT,title TEXT,data TEXT NOT NULL,updated INTEGER NOT NULL);
  CREATE INDEX IF NOT EXISTS job_queue ON jobs(state,created);
  CREATE INDEX IF NOT EXISTS topics_owner ON topics(visitor,updated DESC);
  """)
  c.execute('BEGIN IMMEDIATE')
  fcols={r[1] for r in c.execute('PRAGMA table_info(flow_status)')}
  for k in ('video_api','image_gemini','image_openai'):
   if k not in fcols:c.execute(f'ALTER TABLE flow_status ADD COLUMN {k} INTEGER NOT NULL DEFAULT 0')
  for k in ('credits','credits_seen'):
   if k not in fcols:c.execute(f'ALTER TABLE flow_status ADD COLUMN {k} INTEGER')
  if 'accounts' not in fcols:c.execute('ALTER TABLE flow_status ADD COLUMN accounts TEXT')
  c.execute(sampling.TABLE)
  c.execute(preparation.TABLE)
  c.execute(shot_tasks.TABLE)
  fleet.setup(c);shot_relay.setup(c);usage_ledger.setup(c);packager.setup(c)
  cols={r[1] for r in c.execute('PRAGMA table_info(jobs)')}
  if 'total_seconds' not in cols:c.execute('ALTER TABLE jobs ADD COLUMN total_seconds INTEGER')
  if 'queue_at' not in cols:c.execute('ALTER TABLE jobs ADD COLUMN queue_at INTEGER')
  for k in ('visitor','parent','brief','media_sha','quality','route','director_model','audio_mode','precision','aspect','renderer','engine','note','frame','refs','slug'):
   if k not in cols:c.execute('ALTER TABLE jobs ADD COLUMN '+k+' TEXT')
  # The GPU image path is gone: unfinished image jobs from it are rendered by Flow now.
  c.execute("UPDATE jobs SET renderer='flow' WHERE precision='image-bf16' AND renderer IS NULL AND state IN ('planning','queued','running')")
  c.row_factory=sqlite3.Row
  refs.purge(DATA,days=refs.RETENTION_DAYS,keep=_active_refs(c))
  checkpoints.purge(c,DATA,days=3)
VIDEO_ENGINES=('auto','flow','api','h3')
IMAGE_ENGINES=('auto','flow','gemini','openai')
class Problem(Exception):
 def __init__(self,code,msg):super().__init__(msg);self.code=code
def fail(code,msg):raise Problem(code,msg)
def s(a,n):return a.strip()[:n] if isinstance(a,str) else ''
def vidlink(u):
 if not isinstance(u,str):return False
 if re.fullmatch(r'https://drive\.google\.com/file/d/[\w-]{10,160}/view(?:\?usp=(?:sharing|drive_link))?',u):return True
 parsed=gcs_store.parse_uri(u)
 return bool(parsed and re.fullmatch(r'media/[a-f0-9]{64}\.mp4',parsed[1]))
def precision(d):
 v=d.get('precision','quantized')
 if v not in ('quantized','bf16'):fail(400,'无效的生成模型')
 return v
def online_modes(c):
 return [r[0] for r in c.execute("SELECT DISTINCT COALESCE(m.precision,'quantized') FROM workers w LEFT JOIN worker_modes m ON m.id=w.id WHERE w.seen>?",(now()-100,))]
def flow_state(c,public=False):
 # Written by flow_worker.py. Reports Flow sign-in and configured API engines (never keys).
 r=c.execute('SELECT * FROM flow_status WHERE id=1').fetchone()
 alive=bool(r and now()-r['seen']<120)
 cols=set(r.keys()) if r else set()
 accts=[]
 if not public and r and 'accounts' in cols and r['accounts']:
  try:
   parsed=json.loads(r['accounts'])
   if isinstance(parsed,list):accts=parsed
  except Exception:pass
 return {
  'online':bool(alive and r['auth']),
  'video_api':bool(alive and r['video_api']),
  'image_gemini':bool(alive and ('image_gemini' in cols and r['image_gemini'])),
  'image_openai':bool(alive and ('image_openai' in cols and r['image_openai'])),
  'credits':None if public else (r['credits'] if (r and 'credits' in cols and r['credits'] is not None) else None),
  'credits_seen':None if public else (r['credits_seen'] if (r and 'credits_seen' in cols and r['credits_seen'] is not None) else None),
  'accounts':accts if alive else [],
  'video':r['model'] if r else None,
  'image':r['image_model'] if r else None,
 }
def flow_health():
 # Internal only (/api/health): never raises, so it cannot fail a deploy health check.
 try:
  with sqlite3.connect(f'file:{DATA/"studio.sqlite"}?mode=ro',uri=True,timeout=2) as c:
   r=c.execute('SELECT seen,auth FROM flow_status WHERE id=1').fetchone()
  return 'off' if not r else 'offline' if now()-r[0]>=120 else 'ok' if r[1] else 'signed-out'
 except Exception:return 'unknown'
FLOW_WAIT=180   # an auto Flow video queued this long while Flow & API are down moves to H3 GPU
def flow_reason(c):
 # Why Flow cannot take a job right now; '' while it is online.
 r=c.execute('SELECT seen,auth FROM flow_status WHERE id=1').fetchone()
 return '' if r and r['auth'] and now()-r['seen']<120 else 'Flow 未启用' if not r else 'Flow 未响应' if now()-r['seen']>=120 else 'Flow 未登录'
def video_api_online(c):
 r=c.execute('SELECT seen,video_api FROM flow_status WHERE id=1').fetchone()
 return bool(r and r['video_api'] and now()-r['seen']<120)
def flow_fallback(c):
 # Per job, never the whole system: stale auto Flow videos go to H3 GPU once Flow & API are unavailable for FLOW_WAIT seconds.
 why=flow_reason(c);t=now()
 if why and not video_api_online(c):
  n='%s，已自动改用 H3 GPU 生成'%why
  c.execute("UPDATE jobs SET renderer='h3',tries=0,gpu=NULL,message=?,note=COALESCE(note||char(10),'')||?,updated=? WHERE state='queued' AND renderer='flow' AND COALESCE(engine,'auto')='auto' AND COALESCE(precision,'quantized')!='image-bf16' AND frame IS NULL AND refs IS NULL AND NOT EXISTS (SELECT 1 FROM video_api_attempts a WHERE a.job=jobs.id) AND updated<?",(n,n,t,t-FLOW_WAIT))
def pick_renderer(c,kind,visitor,parent,engine='auto'):
 # Default is 'auto' (video: Flow -> Gemini API -> H3 GPU; image: Flow -> Gemini API -> OpenAI).
 # Users can also explicitly choose an engine without logging in.
 fs=flow_state(c)
 if kind=='image':
  if engine not in IMAGE_ENGINES:fail(400,'无效的图片生成引擎')
  if engine=='flow':
   if not fs['online']:fail(503,'Google Flow 当前未在线或未登录，可改选「自动」、Gemini API 或 OpenAI。')
  elif engine=='gemini':
   if not fs['image_gemini']:fail(503,'Gemini 图像 API 当前不可用，可改选「自动」或其他引擎。')
  elif engine=='openai':
   if not fs['image_openai']:fail(503,'OpenAI 图像 API 当前不可用，可改选「自动」或其他引擎。')
  elif not (fs['online'] or fs['image_gemini'] or fs['image_openai']):
   fail(503,'图片服务暂时不可用，请稍后重试。')
  return 'flow'
 if engine not in VIDEO_ENGINES:fail(400,'无效的视频生成引擎')
 if parent:
  if engine in ('flow','api'):fail(400,'视频续拍仅支持 H3 GPU，请改选「自动」或 H3 GPU。')
  return 'h3'
 if engine=='h3':return 'h3'
 if engine=='flow':
  if not fs['online']:fail(503,'Google Flow 当前未在线或未登录，可改选「自动」、Gemini API 或 H3 GPU。')
  return 'flow'
 if engine=='api':
  if not fs['video_api']:fail(503,'Gemini 视频 API 当前不可用，可改选「自动」、Flow 或 H3 GPU。')
  return 'flow'
 return 'flow' if (fs['online'] or fs['video_api']) else 'h3'
def jobrow(r,internal=False,c=None):
 x={k:r[k] for k in ('id','prompt','seconds','state','progress','message','created','updated','gpu')}
 x['precision']=r['precision'] or 'quantized'
 x['kind']='image' if x['precision']=='image-bf16' else 'video';x['aspect']=r['aspect'] or 'landscape'
 x['audio_mode']=r['audio_mode'] or 'original';x['quality']=r['quality'] or 'standard';x['shots']=json.loads(r['shots']);x['result_url']=r['result'] or '';x['parent']=r['parent'] or '';x['brief']=r['brief'] or r['prompt']
 x['media_ready']=media.ready(DATA,r,KEYS) if r['state']=='done' else False
 x['media_ver']=(r['media_sha'] or '')[:12] if x['media_ready'] else ''
 x['preview_status']=media.preview_status(DATA,r,KEYS) if x['media_ready'] else None
 x['total_seconds']=(r['total_seconds'] if 'total_seconds' in r.keys() else None) or r['seconds']
 x['append_source']=bool(x['parent'] and x['total_seconds']>x['seconds'])
 x['route']=r['route'];x['model']=r['director_model'];x['renderer']='flow' if r['renderer']=='flow' or x['kind']=='image' else 'h3'
 x['engine']=(r['engine'] if 'engine' in r.keys() else None) or 'auto'
 x['note']=r['note'] or '';x['frame']=bool(r['frame']);x['refs']=len(json.loads(r['refs'] or '[]'))
 if not internal and x['kind']=='image' and x['state']=='done' and x['gpu']:
  # The card already credits the final renderer. Keep fallback diagnostics in the job record.
  x['note']=re.split(r'(?m)^Flow 不可用（',x['note'],maxsplit=1)[0].rstrip()
 # Estimated Flow credits for the whole video, known as soon as the director has split it (before it runs).
 x['credits']=sum(director.flow_credits(sh.get('seconds') or 0) for sh in x['shots'] if isinstance(sh,dict)) if x['renderer']=='flow' and x['kind']=='video' and x['engine']!='api' else 0
 if not internal:
  x['watch_token']=watch_token(r['id'])
  x['download_name']=media.download_name(r)
 if not internal and c is not None and x['renderer']=='h3':
  if r['state'] in ('planning','queued','running'):
   x['preparation']=preparation.visible(c,now(),x['precision'],r['wid'].partition('/')[0] if r['state']=='running' and r['wid'] else None)
  x['recovering']=(r['state']=='queued' and (r['tries'] or 0)>0) or (r['state']=='running' and now()-(r['updated'] or now())>fleet.FRESH)
  if r['state']=='running':
   x['sampling']=sampling.visible(c,r,now())
   if x['recovering']:x['message']='任务回报中断，正在检查 GPU；确认失联后自动重新调度'
 if internal:
  x['checkpoint_spec']=checkpoints.spec(r)
  # Existing Colab workers read shot.prompt; keep the owner's storyboard in Chinese.
  x['shots']=[{**shot,'prompt':shot.get('h3_prompt') or shot['prompt']} for shot in x['shots']]
  x['lease_token']=r['lease']
  if r['route'] in director.ROUTES:x['prompt']+='。镜头指导：'+director.ROUTES[r['route']]

 if c is not None and r['state']=='queued' and x['renderer']=='h3':
  t=now();x['queue_position']=fleet.queue_position(c,r,t)
  x['message']=fleet.wait_message(c,r['precision'] or 'quantized',t,r) or x['message']
  if x.get('recovering'):x['message']='GPU 断线，自动恢复中 · '+x['message']
 return x
def worker_status(wr,c=None):
 out={'online':bool(wr and now()-wr['seen']<100),'gpu':wr['gpu'] if wr else None,'seen':wr['seen'] if wr else None}
 if c is not None:out.update(fleet.cluster_summary(c,now()))
 return out
def load_topics(c,visitor):
 rows=c.execute("SELECT data FROM topics WHERE (? IS NULL AND visitor IS NULL) OR visitor=? ORDER BY updated DESC LIMIT 40",(visitor,visitor)).fetchall()
 out=[]
 for r in rows:
  try:
   obj=json.loads(r['data'])
   if isinstance(obj,dict) and obj.get('id'):out.append(obj)
  except Exception:pass
 return out
_purged=[0]
def _throttle(c,scope,ip_raw,limit,msg,window=3600):
 ip=f'{scope}:{digest(ip_raw)}';bucket=now()//window
 row=c.execute('SELECT minute,n FROM throttles WHERE ip=?',(ip,)).fetchone()
 if row and row['minute']==bucket and row['n']>=limit:fail(429,msg)
 c.execute('INSERT INTO throttles VALUES(?,?,1) ON CONFLICT(ip) DO UPDATE SET minute=excluded.minute,n=CASE WHEN minute=excluded.minute THEN n+1 ELSE 1 END',(ip,bucket))
def _active_refs(c):
 keep=set()
 for r in c.execute("SELECT frame,refs,shots FROM jobs WHERE state IN ('planning','queued','running')"):
  if r['frame']:keep.add(r['frame'])
  for raw in (r['refs'],r['shots']):
   if not raw:continue
   try:arr=json.loads(raw)
   except Exception:continue
   if not isinstance(arr,list):continue
   for item in arr:
    if isinstance(item,str):keep.add(item)
    elif isinstance(item,dict):
     if item.get('frame'):keep.add(item['frame'])
     for x in (item.get('refs') or []):
      if isinstance(x,str):keep.add(x)
 return keep
def _bind_ref(c,rid,visitor):
 if rid:c.execute('INSERT INTO ref_owners(id,visitor,created) VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET visitor=excluded.visitor,created=excluded.created',(rid,visitor,now()))
def _ref_allowed(c,rid,visitor):
 if not refs.path(DATA,rid):return False
 if visitor is None:return True
 row=c.execute('SELECT visitor FROM ref_owners WHERE id=?',(rid,)).fetchone()
 return row is None or row['visitor'] is None or row['visitor']==visitor
def cleanup(c):
 fleet.requeue_expired(c,now());flow_fallback(c)
 if now()-_purged[0]>600:
  _purged[0]=now()
  removed=refs.purge(DATA,days=refs.RETENTION_DAYS,keep=_active_refs(c))
  if removed:c.executemany('DELETE FROM ref_owners WHERE id=?',[(rid,) for rid in removed])
  c.execute('DELETE FROM ref_owners WHERE created<?',(now()-refs.RETENTION_DAYS*86400,))
  checkpoints.purge(c,DATA,days=3)
plan_wake=threading.Event()
slug_wake=threading.Event()
_plan_lock=threading.Lock()
_plan_active=set()
_slug_lock=threading.Lock()
_slug_tried=set()
def run_slugger_once():
 if not director.has_text_key(KEYS):return False
 with db() as c:
  rows=c.execute("SELECT id,brief,prompt,shots,precision,slug,state FROM jobs WHERE (slug IS NULL OR slug='') AND state IN ('queued','running','done') ORDER BY CASE WHEN state IN ('queued','running') THEN 0 ELSE 1 END, created DESC, rowid DESC LIMIT 35").fetchall()
 target=None
 with _slug_lock:
  if len(_slug_tried)>2000:_slug_tried.clear()
  for r in rows:
   if r['id'] in _slug_tried or not media.needs_llm_slug(r):continue
   _slug_tried.add(r['id']);target=dict(r);break
 if not target:return False
 t_slug=time.monotonic()
 director.pop_usage()
 slug=director.make_english_slug(media._clean_brief(target),KEYS)
 u_slug=director.pop_usage()
 el_slug=int((time.monotonic()-t_slug)*1000)
 with db() as c:
  if slug:c.execute("UPDATE jobs SET slug=? WHERE id=? AND (slug IS NULL OR slug='')",(slug,target['id']))
  if u_slug:usage_ledger.record(c,action='slug',job_id=target['id'],elapsed_ms=el_slug,**u_slug)
 return True
def run_slugger():
 while True:
  try:
   if run_slugger_once():
    time.sleep(0.8)
    continue
  except Exception as e:print('slugger failed:',type(e).__name__,flush=True)
  slug_wake.wait(20);slug_wake.clear()
def run_planner(images=False):
 while True:
  with db() as c:
   with _plan_lock:busy=tuple(_plan_active)
   r=None
   for cand in c.execute("SELECT id,visitor,client_ip,user_id,brief,prompt,seconds,precision,quality,audio_mode,aspect,renderer,engine,frame,refs FROM jobs WHERE state='planning' AND (COALESCE(precision,'quantized')='image-bf16')=? ORDER BY created,rowid LIMIT 16",(images,)):
    if cand['id'] not in busy:
     with _plan_lock:
      if cand['id'] not in _plan_active:_plan_active.add(cand['id']);r=cand;break
   avoid=[]
   if r:
    for pr in c.execute("SELECT shots FROM jobs WHERE state='done' AND id!=? AND COALESCE(brief,prompt)=? AND (COALESCE(precision,'quantized')='image-bf16')=? AND ((? IS NULL AND visitor IS NULL) OR visitor=?) ORDER BY created DESC LIMIT 2",(r['id'],r['brief'] or r['prompt'],images,r['visitor'],r['visitor'])):
     try:
      arr=[sh.get('prompt','')[:260] for sh in json.loads(pr['shots'] or '[]') if isinstance(sh,dict) and sh.get('prompt')]
      if arr:avoid.append(' / '.join(arr)[:500])
     except Exception:pass
  if not r:
   plan_wake.wait(2);plan_wake.clear();continue
  try:
   start=time.monotonic(); first=None; last=-1.0
   def progress(parts):
    nonlocal first,last
    t=time.monotonic()
    if first is None:first=round(t-start,3)
    if t-last<.30:return
    last=t
    shots=[{'prompt':parts[0],'h3_prompt':parts[1] if len(parts)>1 else '','seconds':0}] if images else [{'prompt':x,'seconds':0} for x in parts]
    message='正在创作' if images else '正在写第 '+str(len(parts))+' 段分镜'
    with db() as c:c.execute("UPDATE jobs SET shots=?,updated=?,message=? WHERE id=? AND state='planning'",(pack(shots),now(),message,r['id']))
   try:
    plan_in={**dict(r),'avoid':avoid}
    director.pop_usage()
    result=image_director.plan(plan_in,KEYS,fail,progress) if images else director.plan(plan_in,KEYS,fail,progress)
    u_meta=director.pop_usage() or {'provider':'vertex','model':result.get('model') or 'vertex','key_label':'vertex'}
    qual='hd' if r['precision']=='bf16' else (r['quality'] or result['quality'])
    eng=(r['engine'] if 'engine' in r.keys() else None) or 'auto'
    wait_target={'api':'Gemini API','gemini':'Gemini API','openai':'OpenAI','h3':'GPU'}.get(eng,'Flow' if r['renderer']=='flow' else 'GPU')
    plan_slug=media.sanitize_slug(str(result.get('slug') or '')) or None
    plan_aspect=result.get('aspect') if result.get('aspect') in image_director.SIZES else None
    with db() as c:
     c.execute("UPDATE jobs SET shots=?,quality=?,audio_mode=COALESCE(audio_mode,'auto'),route=?,director_model=?,slug=COALESCE(NULLIF(slug,''),?),aspect=CASE WHEN aspect='auto' AND ? IS NOT NULL THEN ? ELSE aspect END,state='queued',updated=?,message=? WHERE id=? AND state='planning'",(pack(result['shots']),qual,result['route'],result['model'],plan_slug,plan_aspect,plan_aspect,now(),'创作描述已完成，等待 '+wait_target,r['id']))
     usage_ledger.record(c,action='plan_image' if images else 'plan_video',job_id=r['id'],visitor=r['visitor'],client_ip=r['client_ip'],user_id=r['user_id'],elapsed_ms=int((time.monotonic()-start)*1000),ttft_ms=int(first*1000) if first is not None else 0,**u_meta)
    if not plan_slug:slug_wake.set()
    print('director model=%s first_s=%s total_s=%.3f shots=%d'%(result['model'],first,time.monotonic()-start,len(result['shots'])),flush=True)
   except Exception as e:
    code=e.code if isinstance(e,Problem) else 500
    msg=str(e) if isinstance(e,Problem) else '分镜生成失败，请重新提交。'
    if isinstance(e,Problem) and code in (503,504):
     eng=(r['engine'] if 'engine' in r.keys() else None) or 'auto'
     wait_target={'api':'Gemini API','gemini':'Gemini API','openai':'OpenAI','h3':'GPU'}.get(eng,'Flow' if r['renderer']=='flow' else 'GPU')
     if images:
      w,h=image_director.SIZES.get(r['aspect'] or 'landscape',(2048,1536))
      fb_shots=[{'prompt':r['brief'] or r['prompt'],'h3_prompt':r['prompt'],'width':w,'height':h,'seconds':0}]
      fb_note='提示词扩写遇限流，已直接使用原画面描述生成'
      with db() as c:c.execute("UPDATE jobs SET shots=?,quality='standard',audio_mode='original',route='image',director_model='direct-fallback',state='queued',note=CASE WHEN COALESCE(note,'')='' THEN ? ELSE note||char(10)||? END,updated=?,message=? WHERE id=? AND state='planning'",(pack(fb_shots),fb_note,fb_note,now(),'已直连 '+wait_target+' 生成',r['id']))
      slug_wake.set()
     else:
      segs=director.flow_split(r['seconds']) if r['renderer']=='flow' else ([r['seconds']] if r['seconds']<=15 else director.flow_split(r['seconds']))
      fb_shots=[{'prompt':r['prompt'],'h3_prompt':r['prompt'],'seconds':sec} for sec in segs]
      if r['renderer']=='flow':
       if r['frame']:fb_shots[0]['frame']=r['frame']
       if r['refs']:
        try:rlist=json.loads(r['refs'])
        except Exception:rlist=[]
        if rlist:
         for sh in fb_shots:sh['refs']=list(rlist)
      qual='hd' if r['precision']=='bf16' else (r['quality'] or 'hd_fast')
      fb_note='分镜扩写遇限流，已直接使用原创意分段生成'
      with db() as c:c.execute("UPDATE jobs SET shots=?,quality=?,audio_mode=COALESCE(audio_mode,'auto'),route='story',director_model='direct-fallback',state='queued',note=CASE WHEN COALESCE(note,'')='' THEN ? ELSE note||char(10)||? END,updated=?,message=? WHERE id=? AND state='planning'",(pack(fb_shots),qual,fb_note,fb_note,now(),'已直连 '+wait_target+' 生成',r['id']))
      slug_wake.set()
     print('director fallback-queued job=%s kind=%s code=%d total_s=%.3f msg=%s'%(r['id'],'image' if images else 'video',code,time.monotonic()-start,msg),flush=True)
    else:
     with db() as c:c.execute("UPDATE jobs SET state='failed',shots='[]',message=?,updated=? WHERE id=? AND state='planning'",(msg,now(),r['id']))
     print('director failed job=%s kind=%s code=%d total_s=%.3f msg=%s'%(r['id'],'image' if images else 'video',code,time.monotonic()-start,msg),flush=True)
  finally:
   with _plan_lock:_plan_active.discard(r['id'])

def worker_fields(d):
 wid=s(d.get('worker_id'),120);gpu=s(d.get('gpu'),120)
 if not re.fullmatch(r'[\w.:@-]{1,100}',wid):fail(400,'无效的工作端编号')
 if not re.search(r'\b(?:[AH]100|G4|RTX\s+PRO\s+6000\s+Blackwell)\b',gpu,re.I):fail(422,'此工作台仅接受 A100、H100 或 G4')
 return wid,gpu
def project_data(d):
 prompt=s(d.get('prompt'),4000);raw=d.get('shots');sec=d.get('seconds')
 if not prompt: fail(400,'请填写创意。')
 if type(sec) is not int or not (sec in (5,10) or 15<=sec<=120):fail(400,'片长支持 15 至 120 秒，以及已有的 5、10 秒试片。')
 if not isinstance(raw,list) or not 1<=len(raw)<=12:fail(400,'请使用一至十二个镜头。')
 shots=[]
 for item in raw:
  if not isinstance(item,dict) or not s(item.get('prompt'),40000) or type(item.get('seconds')) is not int or not 1<=item['seconds']<=15:fail(400,'每镜需要提示词，时长为 1 至 15 秒。')
  shots.append({'prompt':s(item['prompt'],40000),'seconds':item['seconds'],**({'cut':True} if shots and item.get('cut') is True else {})})
 if sum(i['seconds'] for i in shots)!=sec:fail(400,'各镜时长之和与成片不一致。')
 return prompt,shots,sec
def digest(tok):return hashlib.sha256(tok.encode()).hexdigest()
PROMPT_CACHE_TTL=int(os.environ.get('H3_PROMPT_CACHE_TTL','1200'))
def _prompt_cache_key(action,d,data=None):
 if not isinstance(d,dict) or d.get('force') or d.get('avoid'):return None
 if action=='inspire':
  if d.get('existing_titles'):return None
  raw_refs=[s(x,32) for x in (d.get('refs') or [])[:4] if s(x,32)]
  ref_digests=[]
  for rid in raw_refs:
   p=refs.path(data,rid) if data else None
   if p and p.is_file():ref_digests.append(hashlib.sha256(p.read_bytes()).hexdigest()[:24])
   else:ref_digests.append(rid)
  parent=d.get('parent_angle') if isinstance(d.get('parent_angle'),dict) else None
  key_obj={
   'v':3,'action':'inspire','model':director.INSPIRE_MODEL,
   'brief':str(d.get('brief') or d.get('idea') or '').strip(),
   'aspect':str(d.get('aspect') or 'auto').strip().lower(),
   'style':str(d.get('style') or '').strip(),
   'steer':str(d.get('steer') or '').strip(),
   'lang':'en' if str(d.get('lang') or '').strip().lower().startswith('en') else 'zh',
   'parent':{k:str(parent.get(k) or '').strip() for k in ('title','why_unexpected','visual_metaphor','hook_line')} if parent else None,
   'refs':ref_digests,
  }
 elif action=='plan_video':
  key_obj={
   'v':2,'action':'plan_video','model':director.MODEL,
   'prompt':str(d.get('prompt') or '').strip(),
   'seconds':d.get('seconds'),
   'renderer':str(d.get('renderer') or ''),
   'frame':str(d.get('frame') or ''),
   'refs':d.get('refs') or [],
  }
 else:
  return None
 return hashlib.sha256(json.dumps(key_obj,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode('utf-8')).hexdigest()
class Handler(BaseHTTPRequestHandler):
 server_version="H3Studio"
 def log_message(self,*args):pass
 def send(self,code,obj,ctype='application/json; charset=utf-8',hdr=None):
  blob=obj if isinstance(obj,bytes) else pack(obj).encode()
  self.send_response(code);self.send_header('Content-Type',ctype);self.send_header('Content-Length',str(len(blob)))
  for k,v in {'Cache-Control':'no-store','X-Content-Type-Options':'nosniff','Referrer-Policy':'no-referrer','X-Frame-Options':'DENY','Content-Security-Policy':"default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data: blob: https://storage.googleapis.com; connect-src 'self' https://storage.googleapis.com; media-src 'self' blob: https://storage.googleapis.com; frame-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",**(hdr or {})}.items():self.send_header(k,v)
  self.end_headers()
  if self.command!='HEAD': self.wfile.write(blob)
 def session(self,c):
  tok=next((a.strip()[7:] for a in self.headers.get('Cookie','').split(';') if a.strip().startswith('h3_sid=')),'')
  if not tok or not c.execute('SELECT 1 FROM sessions WHERE digest=? AND expiry>?',(digest(tok),now())).fetchone():fail(401,'请先解锁工作台')
  return digest(tok)
 def visitor(self,c):
  try:self.session(c);return None
  except Problem:pass
  tok=next((a.strip()[7:] for a in self.headers.get('Cookie','').split(';') if a.strip().startswith('h3_vid=')),'')
  if not re.fullmatch(r'[a-f0-9]{64}',tok):fail(401,'请刷新页面重新连接。')
  return digest(tok)
 def worker_auth(self,d):
  auth=self.headers.get('Authorization','')
  legacy=hmac.compare_digest(auth.encode(),('Bearer '+key('worker-key')).encode())
  if not legacy:
   if not auth.startswith('Bearer ') or not 16<=len(auth)<=300:fail(403,'工作端凭据错误')
   with db() as authdb:
    proof=authdb.execute('SELECT device FROM pairs WHERE approved=1 AND verifier=?',(digest(auth[7:]),)).fetchone()
   if not proof or proof['device']!=d.get('worker_id'):fail(403,'请配对此工作端')
  return worker_fields(d)
 def dispatch(self):
  parts=urlsplit(self.path);p=parts.path;qs=parse_qs(parts.query)
  qtoken=(qs.get('token') or [self.headers.get('X-H3-Watch-Token','')])[0]
  qver=(qs.get('v') or [''])[0]
  cache=re.fullmatch(r'/api/worker/model-cache/([0-9a-f]{64})',p)
  if cache and self.command=='GET':return model_cache.serve(self,cache[1],fail,keys=KEYS)
  if p=='/api/bundle' and self.command in ('GET','HEAD'):
   raw_ids=(qs.get('ids') or [''])[0]
   raw_toks=(qs.get('tokens') or [''])[0]
   return media.serve_bundle(self,raw_ids.split(',') if raw_ids else [],raw_toks.split(',') if raw_toks else [],DATA,db,fail,valid_watch,keys=KEYS)
  m=re.fullmatch(r'/api/media/([A-Za-z0-9_-]{1,120})',p)
  if m and self.command in ('GET','HEAD'):return media.serve(self,m[1],DATA,db,fail,watch_ok=valid_watch(m[1],qtoken),download=qs.get('download')==['1'],keys=KEYS)
  m=re.fullmatch(r'/api/preview/([A-Za-z0-9_-]{1,120})',p)
  if m and self.command in ('GET','HEAD'):return media.serve(self,m[1],DATA,db,fail,watch_ok=valid_watch(m[1],qtoken),preview=True,ver=qver,keys=KEYS)
  m=re.fullmatch(r'/api/thumb/([A-Za-z0-9_-]{1,120})',p)
  if m and self.command in ('GET','HEAD'):return media.serve_thumb(self,m[1],DATA,db,fail,watch_ok=valid_watch(m[1],qtoken),size=(qs.get('size') or ['sm'])[0],ver=qver,keys=KEYS)
  m=re.fullmatch(r'/api/strip/([A-Za-z0-9_-]{1,120})',p)
  if m and self.command in ('GET','HEAD'):return media.serve_strip(self,m[1],DATA,db,fail,watch_ok=valid_watch(m[1],qtoken),ver=qver,keys=KEYS)
  checkpoint=re.fullmatch(r'/api/worker/media/checkpoint/([A-Za-z0-9_-]{1,120})/([0-9]{1,2})',p)
  if checkpoint and self.command in ('PUT','GET','HEAD'):return checkpoints.serve(self,checkpoint[1],int(checkpoint[2]),DATA,db,fail)
  relay=re.fullmatch(r'/api/worker/media/shot/([0-9a-f]{32})',p)
  if relay and self.command in ('PUT','GET'):return shot_relay.serve(self,relay[1],DATA,db,fail)
  m=re.fullmatch(r'/api/worker/media/([A-Za-z0-9_-]{1,120})',p)
  if m and self.command=='PUT':return media.put(self,m[1],DATA,db,self.worker_auth,fail)
  if self.command in ('GET','HEAD') and p in ('/colab-worker.py','/colab-worker.ipynb','/colab-worker-bf16.ipynb'):
   return self.send(200,(ROOT/p[1:]).read_bytes(),'application/octet-stream',{'Content-Disposition':'attachment; filename="'+p[1:]+'"'})
  if self.command in ('GET','HEAD') and p in ('/admin/','/voice/'):
   return self.send(302,b'','text/plain; charset=utf-8',{'Location':'../'+p.strip('/')})
  asset_m=re.fullmatch(r'/(js|css)/([a-z0-9_-]+)\.(js|css)',p)
  if self.command in ('GET','HEAD') and asset_m and asset_m[1]==asset_m[3]:
   asset_path=ROOT/asset_m[1]/f'{asset_m[2]}.{asset_m[3]}'
   if asset_path.is_file():
    cc='public, max-age=31536000, immutable' if qver else 'public, max-age=3600'
    ctype='application/javascript; charset=utf-8' if asset_m[3]=='js' else 'text/css; charset=utf-8'
    return self.send(200,asset_path.read_bytes(),ctype,{'Cache-Control':cc})
  if self.command in ('GET','HEAD') and p in ('/favicon.ico','/apple-touch-icon.png','/apple-touch-icon-precomposed.png'):
   return self.send(200,(ROOT/'logo.png').read_bytes(),'image/png',{'Cache-Control':'public, max-age=86400'})
  if self.command in ('GET','HEAD') and p in ('/','/index.html','/theme.js','/app.js','/studio-art.svg','/logo.png','/admin','/admin.html','/admin.js','/admin.css','/voice','/voice.html','/voice.js','/voice.css'):
   name='index.html' if p in ('/','/index.html') else ('admin.html' if p in ('/admin','/admin.html') else ('voice.html' if p in ('/voice','/voice.html') else p[1:]))
   cc='no-cache' if name in ('index.html','admin.html','voice.html') else ('public, max-age=31536000, immutable' if qver else 'public, max-age=3600')
   return self.send(200,(ROOT/name).read_bytes(),{'html':'text/html; charset=utf-8','js':'application/javascript; charset=utf-8','css':'text/css; charset=utf-8','svg':'image/svg+xml','png':'image/png'}[name.split('.')[-1]],{'Cache-Control':cc})
  if p=='/api/health' and self.command in ('GET','HEAD'):return self.send(200,{'ok':True,'service':'minimax-h3-studio','flow':flow_health(),'gcs':gcs_store.enabled(KEYS),'packager':packager.enabled(KEYS)})
  if p.startswith('/api/packager/'):
   return packager.handle_http(self,p,qs,db,DATA,KEYS,fail,_throttle,valid_origin,valid_watch,watch_token,ORIGIN,PREFIX,PUBLIC_ORIGIN,digest)
  if p=='/api/transcribe' and self.command=='POST':
   return openai_tools.handle_transcribe_http(self,db,fail,_throttle,valid_origin,MAX_IP_UPLOADS,usage_ledger)
  if p=='/api/upload' and self.command=='POST':
   if not valid_origin(self.headers.get('Origin')):fail(403,'来源不匹配')
   at_root=self.headers.get('X-Studio-Root')=='1' or self.headers.get('Origin')==PUBLIC_ORIGIN
   cookie_path='/' if at_root else f'{PREFIX}/'
   cookie_attr=f'; Path={cookie_path}; HttpOnly; SameSite=Strict'+('; Secure' if ORIGIN.startswith('https:') else '')
   extra_hdr=None
   with db() as c:
    try:visitor=self.visitor(c)
    except Problem:
     new_tok=secrets.token_hex(32);visitor=digest(new_tok);extra_hdr={'Set-Cookie':f'h3_vid={new_tok}; Max-Age=15552000'+cookie_attr}
    if visitor is not None:
     _throttle(c,'upload',self.headers.get('X-Real-IP') or self.client_address[0],MAX_IP_UPLOADS,'本小时上传参考图较多，请稍后再试。')
    keep_refs=_active_refs(c)
   out=refs.save(self,DATA,fail,keep=keep_refs)
   with db() as c:_bind_ref(c,out.get('id'),visitor)
   return self.send(200,out,hdr=extra_hdr)
  if self.command=='POST':
   length=int(self.headers.get('Content-Length') or '0')
   if not 0<=length<=512000:fail(413,'内容过长')
   if self.headers.get('Content-Type','').split(';')[0]!='application/json':fail(415,'需要 JSON')
   d=json.loads(self.rfile.read(length) or b'{}')
   if not isinstance(d,dict):fail(400,'无效对象')
  else:d={}
  if p=='/api/pair/request' and self.command=='POST':
   wid,gpu=worker_fields({'worker_id':d.get('device_id'),'gpu':d.get('gpu')})
   ver=s(d.get('verifier'),128)
   if not re.fullmatch(r'[0-9a-f]{64}',ver):fail(400,'验证摘要有误')
   t=now();ip='pair:'+(self.headers.get('X-Real-IP','') or self.client_address[0]);bucket=t//600
   with db() as c:
    c.execute("DELETE FROM pairs WHERE approved=0 AND expiry<=?",(t,))
    old=c.execute("SELECT * FROM pairs WHERE verifier=?",(ver,)).fetchone()
    if old:
     if old['device']!=wid:fail(409,'设备不匹配')
     out={'approved':bool(old['approved']),'code':old['code'] if not old['approved'] else None,'expires_at':old['expiry']}
    else:
     r=c.execute('SELECT * FROM throttles WHERE ip=?',(ip,)).fetchone()
     if r and r['minute']==bucket and r['n']>=12:fail(429,'申请过于频繁')
     c.execute('INSERT INTO throttles VALUES(?,?,1) ON CONFLICT(ip) DO UPDATE SET minute=excluded.minute,n=CASE WHEN minute=excluded.minute THEN n+1 ELSE 1 END',(ip,bucket))
     code=secrets.token_hex(5).upper()
     c.execute('INSERT INTO pairs VALUES(?,?,?,?,?,0)',(ver,wid,gpu,code,t+600))
     out={'approved':False,'code':code,'expires_at':t+600}
   return self.send(200,out)
  if p.startswith('/api/worker/'):
   if self.command!='POST':fail(405,'不支持此操作')
   wid,gpu=self.worker_auth(d);mode=precision(d)
   slot=d.get('runtime_id','')
   if slot and not re.fullmatch('[a-f0-9]{24}',str(slot)):fail(400,'无效显卡实例')
   if slot:wid=wid+'/'+slot
   if p=='/api/worker/preparation':
    with db() as c:preparation.accept(c,wid.partition('/')[0],mode,d,now(),fail)
    return self.send(200,{'ok':True})
   if p=='/api/worker/sampler':
    with db() as c:sampling.accept(c,wid,d,now(),fail)
    return self.send(200,{'ok':True})
   if p=='/api/worker/source':
    with db() as c:
     child=c.execute("SELECT * FROM jobs WHERE id=? AND state='running' AND wid=?",(s(d.get('id'),100),wid)).fetchone()
     if not child or not hmac.compare_digest(child['lease'] or '!',s(d.get('lease_token'),128)) or not child['parent'] or not (child['total_seconds'] or 0)>child['seconds']:fail(403,'缺少当前续拍任务')
     prior=c.execute('SELECT * FROM jobs WHERE id=?',(child['parent'],)).fetchone()
    source=media.ensure_local(DATA,prior,KEYS) if prior else None
    if not source or not source.is_file():fail(404,'原片未同步')
    with source.open('rb') as f:
     self.send_response(200);self.send_header('Content-Type','video/mp4');self.send_header('Cache-Control','no-store');self.send_header('Content-Length',str(os.fstat(f.fileno()).st_size));self.end_headers();shutil.copyfileobj(f,self.wfile,262144)
    return
   with db() as c:
    cleanup(c);t=now();c.execute("INSERT INTO workers VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET gpu=excluded.gpu,seen=excluded.seen",(wid,gpu,t))
    c.execute('INSERT INTO worker_modes VALUES(?,?) ON CONFLICT(id) DO UPDATE SET precision=excluded.precision',(wid,mode))
    fleet.register(c,wid,d)
    if p=='/api/worker/claim' and (c.execute('select 1 from worker_drain where device=?',(wid.split('/')[0],)).fetchone()):out={'job':None,'assist':None}
    elif p=='/api/worker/heartbeat':out={'ok':True}
    elif p=='/api/worker/media-pending':out={'jobs':media.pending(c,DATA)}
    elif p.startswith('/api/worker/shot/'):
     out=shot_tasks.handle(c,p.rsplit('/',1)[1],wid,d,t,fail)
    elif p=='/api/worker/claim':
     active=c.execute("SELECT * FROM jobs WHERE state='running' AND (wid=? OR wid=? OR (?='' AND substr(wid,1,length(?)+1)=? || '/')) ORDER BY created LIMIT 1",(wid,wid.split('/')[0],slot,wid,wid)).fetchone()
     r=None
     if active and (active['precision'] or 'quantized')==mode and active['wid']==wid and s(d.get('resume_lease'),128) and hmac.compare_digest(active['lease'],s(d.get('resume_lease'),128)):
      r=active
     occupied=bool(active or shot_tasks.busy(c,wid,t))
     assist=None
     if not occupied:
      r=c.execute("SELECT * FROM jobs WHERE state='queued' AND (total_seconds IS NULL OR total_seconds=seconds OR ?) AND COALESCE(renderer,'h3')='h3' AND COALESCE(precision,'quantized')=? AND (COALESCE(quality,'standard')='standard' OR (quality='fast' AND ?) OR (quality='hd' AND ?) OR (quality='hd_fast' AND ?)) AND (COALESCE(audio_mode,'original')='original' OR ?) ORDER BY created,id LIMIT 1",(int(d.get('append_v1') is True),mode,int(d.get('turbo8') is True),int(d.get('finish_v2') is True),int(d.get('hd_fast') is True),int(d.get('finish_v2') is True))).fetchone()
      if r:
       c.execute("UPDATE jobs SET state='running',message='GPU 已领取任务',progress=0,wid=?,gpu=?,lease=?,deadline=?,updated=?,tries=tries+1 WHERE id=?",(wid,gpu,secrets.token_urlsafe(24),t+600,t,r['id']))
       r=c.execute("SELECT * FROM jobs WHERE id=?",(r['id'],)).fetchone()
       if slot and d.get('shot_v1') is True:shot_tasks.offer(c,r)
      else:assist=shot_tasks.claim(c,wid,d,t,jobrow)
     out={'job':jobrow(r,True) if r else None,'assist':assist}
     if r and c.execute('SELECT 1 FROM shot_tasks WHERE job_id=? AND epoch=? LIMIT 1',(r['id'],r['lease'])).fetchone():out['job']['parallel_cuts']=True
    elif p=='/api/worker/update':
     r=c.execute("SELECT * FROM jobs WHERE id=?",(s(d.get('id'),100),)).fetchone()
     if not r or (r['precision'] or 'quantized')!=mode or r['wid']!=wid or not r['lease'] or not hmac.compare_digest(r['lease'],s(d.get('lease_token'),128)):fail(409,'任务租约已失效')
     st=d.get('state');link=d.get('result_url') or None
     if st not in ('running','done','failed') or (st=='done' and not vidlink(link)):fail(400,'结果状态或云盘文件链接有误')
     if r['state']!='running':
      if r['state']==st and (st!='done' or r['result']==link):out={'ok':True}
      else:fail(409,'该任务已结束')
     else:
      pct=d.get('progress',0)
      if type(pct) not in (int,float) or not 0<=pct<=100:fail(400,'进度无效')
      c.execute("UPDATE jobs SET state=?,progress=?,message=?,result=?,deadline=?,updated=? WHERE id=?",(st,100 if st=='done' else int(pct),s(d.get('message'),360),link if st=='done' else None,t+600,t,r['id']));out={'ok':True}
      if st=='done' and link and link.startswith('gcs://'):media.GCS_SYNC_WAKE.set()
    else:fail(404,'无此接口')
   return self.send(200,out)
  if self.command=='POST' and not valid_origin(self.headers.get('Origin')):fail(403,'来源不匹配')
  if p=='/api/director' and self.command=='POST':
   req_ip=self.headers.get('X-Real-IP') or self.client_address[0]
   with db() as c:
    try:self.session(c);dir_vis=None
    except Problem:
     try:dir_vis=self.visitor(c)
     except Problem:dir_vis=None
     _throttle(c,'director',req_ip,MAX_IP_DIRECTOR,'本小时分镜编排次数较多，请稍后再试。')
   t_dir=time.monotonic()
   ck=_prompt_cache_key('plan_video',d,DATA)
   hit=None
   if ck:
    with db() as c:hit=usage_ledger.cache_get(c,ck)
   if hit is not None:
    res_cached,est_saved=hit
    el_ms=max(1,int((time.monotonic()-t_dir)*1000))
    try:
     with db() as c:usage_ledger.record(c,action='plan_video',provider='cache',model='prompt_cache',key_label='sqlite',visitor=dir_vis,client_ip=req_ip,cost_usd=0.0,saved_usd=est_saved,elapsed_ms=el_ms,ttft_ms=el_ms)
    except Exception:pass
    if self.headers.get('Accept')!='application/x-ndjson':return self.send(200,res_cached)
    self.send_response(200);self.send_header('Content-Type','application/x-ndjson; charset=utf-8');self.send_header('Cache-Control','no-store');self.send_header('X-Accel-Buffering','no');self.send_header('X-Content-Type-Options','nosniff');self.send_header('Connection','close');self.end_headers();self.close_connection=True
    self.wfile.write((pack({'type':'done',**res_cached})+'\n').encode());self.wfile.flush()
    return
   def _log_dir(res,el_ms=0,tf_ms=0):
    u=director.pop_usage() or {'provider':'vertex','model':res.get('model') or 'vertex','key_label':'vertex'}
    try:
     with db() as c:
      cost=usage_ledger.record(c,action='plan_video',visitor=dir_vis,client_ip=req_ip,elapsed_ms=el_ms,ttft_ms=tf_ms,**u)
      if ck:usage_ledger.cache_put(c,ck,'plan_video',res,est_saved_usd=cost,ttl=PROMPT_CACHE_TTL)
    except Exception:pass
   if self.headers.get('Accept')!='application/x-ndjson':
    director.pop_usage();res=director.plan(d,KEYS,fail);_log_dir(res,int((time.monotonic()-t_dir)*1000));return self.send(200,res)
   start=t_dir;first=None;started=False
   def event(obj):
    nonlocal started
    if not started:
     self.send_response(200);self.send_header('Content-Type','application/x-ndjson; charset=utf-8');self.send_header('Cache-Control','no-store');self.send_header('X-Accel-Buffering','no');self.send_header('X-Content-Type-Options','nosniff');self.send_header('Connection','close');self.end_headers();started=True;self.close_connection=True
    self.wfile.write((pack(obj)+'\n').encode());self.wfile.flush()
   def preview(parts):
    nonlocal first
    if first is None:first=round(time.monotonic()-start,3)
    event({'type':'preview','parts':parts})
   try:
    director.pop_usage()
    result=director.plan(d,KEYS,fail,preview)
    elapsed=round(time.monotonic()-start,3)
    _log_dir(result,int(elapsed*1000),int(first*1000) if first is not None else 0)
    event({'type':'done',**result})
    print('director model=%s first_s=%s total_s=%s shots=%d'%(result['model'],first,elapsed,len(result['shots'])),flush=True)
   except (ConnectionResetError,BrokenPipeError):pass
   except Exception as e:
    if not started:raise
    event({'type':'error','error':str(e) if isinstance(e,Problem) else '分镜输出中断，请重试。'})
   return
  if p=='/api/inspire' and self.command=='POST':
   t_insp=time.monotonic()
   req_ip=self.headers.get('X-Real-IP') or self.client_address[0]
   with db() as c:
    try:visitor=self.visitor(c)
    except Problem:visitor='__anon__'
    if visitor is not None:
     _throttle(c,'inspire',req_ip,MAX_IP_INSPIRE,'本小时创意发散次数较多，请稍后再试。')
    raw_refs=d.get('refs') if isinstance(d.get('refs'),list) else []
    if any(not _ref_allowed(c,s(x,32),None if visitor is None else visitor) for x in raw_refs[:4] if s(x,32)):
     fail(400,'参考图无效或已过期，请重新上传')
   vis_log=None if visitor in (None,'__anon__') else visitor
   ck=_prompt_cache_key('inspire',d,DATA)
   hit=None
   if ck:
    with db() as c:hit=usage_ledger.cache_get(c,ck)
   if hit is not None:
    res_cached,est_saved=hit
    el_ms=max(1,int((time.monotonic()-t_insp)*1000))
    try:
     with db() as c:usage_ledger.record(c,action='inspire',provider='cache',model='prompt_cache',key_label='sqlite',visitor=vis_log,client_ip=req_ip,cost_usd=0.0,saved_usd=est_saved,elapsed_ms=el_ms,ttft_ms=el_ms)
    except Exception:pass
    if self.headers.get('Accept')!='application/x-ndjson':return self.send(200,res_cached)
    self.send_response(200);self.send_header('Content-Type','application/x-ndjson; charset=utf-8');self.send_header('Cache-Control','no-store');self.send_header('X-Accel-Buffering','no');self.send_header('X-Content-Type-Options','nosniff');self.send_header('Connection','close');self.end_headers();self.close_connection=True
    self.wfile.write((pack({'type':'done','data':res_cached})+'\n').encode());self.wfile.flush()
    return
   def _log_inspire(res,el_ms=0,tf_ms=0,part_ms=0):
    u=director.pop_usage() or {'provider':'vertex','model':'gemini-3.8-flash','key_label':'vertex'}
    try:
     with db() as c:
      cost=usage_ledger.record(c,action='inspire',visitor=vis_log,client_ip=req_ip,elapsed_ms=el_ms,ttft_ms=tf_ms,**u)
      if ck:usage_ledger.cache_put(c,ck,'inspire',res,est_saved_usd=cost,ttl=PROMPT_CACHE_TTL)
    except Exception:pass
    print('inspire model=%s ttft_ms=%d partial_ms=%d total_ms=%d'%(u.get('model'),tf_ms,part_ms,el_ms),flush=True)
   if self.headers.get('Accept')!='application/x-ndjson':
    director.pop_usage();res=director.inspire(d,KEYS,fail,data=DATA);_log_inspire(res,int((time.monotonic()-t_insp)*1000));return self.send(200,res)
   import inspire_fast
   inspire_fast.stream_inspire(self,d,KEYS,DATA,db,fail,pack,Problem,_log_inspire,vis_log,req_ip,t_insp,cache_key=ck,cache_ttl=PROMPT_CACHE_TTL)
   return
  if p=='/api/inspire/prompts' and self.command=='POST':
   req_ip=self.headers.get('X-Real-IP') or self.client_address[0]
   with db() as c:
    try:visitor=self.visitor(c)
    except Problem:visitor=None
    vis_log=visitor if visitor else None
    if visitor is not None:_throttle(c,'inspire',req_ip,MAX_IP_DIRECTOR*3,'本小时操作较多，请稍后再试。')
   import inspire_fast
   out,u=inspire_fast.expand_prompts(d,KEYS,fail)
   if u:
    try:
     with db() as c:usage_ledger.record(c,action='inspire_prompts',visitor=vis_log,client_ip=req_ip,**u)
    except Exception:pass
   return self.send(200,out)
  at_root=self.headers.get('X-Studio-Root')=='1' or self.headers.get('Origin')==PUBLIC_ORIGIN
  cookie_path='/' if at_root else f'{PREFIX}/'
  cookie_attr=f'; Path={cookie_path}; HttpOnly; SameSite=Strict'+('; Secure' if ORIGIN.startswith('https:') else '')
  if p=='/api/state' and self.command=='GET':
   with db() as c:
    try: self.visitor(c)
    except Problem:
     tok=secrets.token_hex(32);wr=c.execute('SELECT gpu,seen FROM workers ORDER BY seen DESC LIMIT 1').fetchone()
     return self.send(200,{'role':'guest','jobs':[],'topics':[],'draft':None,'worker':worker_status(wr,c),'online_modes':online_modes(c),'flow':flow_state(c,public=True),'now':now()},hdr={'Set-Cookie':f'h3_vid={tok}; Max-Age=15552000'+cookie_attr})
  if p=='/api/activate' and self.command=='POST':
   raw=s(d.get('token'),180)
   with db() as c:
    c.execute('DELETE FROM activations WHERE expiry<=?',(now(),))
    if not c.execute('DELETE FROM activations WHERE digest=? AND expiry>?',(digest(raw),now())).rowcount:fail(410,'激活链接已用过或已过期，请在已连接设备上创建新链接')
    tok=secrets.token_urlsafe(36);c.execute('DELETE FROM sessions WHERE expiry<?',(now(),));c.execute('INSERT INTO sessions VALUES(?,?)',(digest(tok),now()+180*86400))
   return self.send(200,{'ok':True},hdr={'Set-Cookie':f'h3_sid={tok}; Max-Age=15552000'+cookie_attr})
  if p=='/api/login' and self.command=='POST':
   ip=self.headers.get('X-Real-IP','') or self.client_address[0];bucket=now()//600
   uname=s(d.get('username'),80);pwd=s(d.get('password'),256)
   with db() as c:
    row=c.execute('SELECT * FROM throttles WHERE ip=?',(ip,)).fetchone()
    if row and row['minute']==bucket and row['n']>=10:fail(429,'尝试过多，请稍后再试')
    ok=usage_ledger.verify_admin(KEYS,uname,pwd)
    if not ok:c.execute('INSERT INTO throttles VALUES(?,?,1) ON CONFLICT(ip) DO UPDATE SET minute=excluded.minute,n=CASE WHEN minute=excluded.minute THEN n+1 ELSE 1 END',(ip,bucket))
    else:
     tok=secrets.token_urlsafe(36);c.execute('DELETE FROM sessions WHERE expiry<?',(now(),));c.execute('INSERT INTO sessions VALUES(?,?)',(digest(tok),now()+30*86400))
   if not ok:fail(401,'账号或密码不正确' if uname else '口令不正确')
   return self.send(200,{'ok':True},hdr={'Set-Cookie':f'h3_sid={tok}; Max-Age=2592000'+cookie_attr})
  if p in ('/api/admin/me','/api/admin/usage','/api/admin/usage.csv') and self.command=='GET':
   with db() as c:
    self.session(c)
    if p=='/api/admin/me':return self.send(200,{'ok':True,'role':'owner'})
    raw_days=(qs.get('days') or ['7'])[0]
    days=int(raw_days) if raw_days.isdigit() else 7
    day_q=s((qs.get('day') or [''])[0],20) or None
    actor_q=s((qs.get('actor') or [''])[0],120) or None
    if p=='/api/admin/usage.csv':
     blob=usage_ledger.export_csv(c,days=days,day=day_q,actor=actor_q)
     fname=f'yingshi-usage-{day_q or (str(days)+"d" if days else "all")}.csv'
     return self.send(200,blob,'text/csv; charset=utf-8',{'Content-Disposition':f'attachment; filename="{fname}"'})
    out={**usage_ledger.summary(c,days=days,day=day_q,actor=actor_q),'flow':flow_state(c,public=False)}
   return self.send(200,out)
  if p in ('/api/tts','/api/realtime/token','/api/voice/status','/api/interview/turn','/api/cockpit/notes'):
   handled=openai_tools.handle_json_http(self,p,d,db,fail,_throttle,valid_origin,MAX_IP_DIRECTOR,usage_ledger)
   if handled is not None:return handled
  extra_hdr=None
  with db() as c:
   mc=re.fullmatch(r'/api/creation/([a-f0-9]{32})',p)
   watch_creation=bool(mc and self.command=='GET' and valid_watch(mc[1],qtoken))
   watch_cancel=bool(p=='/api/cancel' and self.command=='POST' and valid_watch(s(d.get('id'),100),s(d.get('watch_token'),64) or qtoken))
   watch_ref=bool(p=='/api/refs/from-job' and self.command=='POST' and valid_watch(s(d.get('job_id'),100),s(d.get('watch_token'),64) or qtoken))
   if watch_creation or watch_cancel or watch_ref:
    visitor=None
   else:
    try:visitor=self.visitor(c)
    except Problem:
     if p in ('/api/create','/api/jobs','/api/refs/from-job','/api/topics/save','/api/topics/delete') and self.command=='POST':
      new_tok=secrets.token_hex(32);visitor=digest(new_tok);extra_hdr={'Set-Cookie':f'h3_vid={new_tok}; Max-Age=15552000'+cookie_attr}
     else:raise
   public=p in ('/api/state','/api/create','/api/cancel','/api/jobs','/api/refs/from-job','/api/topics/save','/api/topics/delete') or bool(mc)
   if visitor and not public:fail(403,'无权执行此操作')
   cleanup(c)
   if p=='/api/state' and self.command=='GET':
    dr=c.execute('SELECT data FROM drafts WHERE id=1').fetchone();wr=c.execute('SELECT gpu,seen FROM workers ORDER BY seen DESC LIMIT 1').fetchone()
    totals={'video':0,'image':0}
    for is_img,cnt in c.execute("SELECT COALESCE(precision,'quantized')='image-bf16',COUNT(*) FROM jobs WHERE ? IS NULL OR visitor=? GROUP BY 1",(visitor,visitor)):
     totals['image' if is_img else 'video']=cnt
    vrows=c.execute("SELECT rowid,* FROM jobs WHERE (? IS NULL OR visitor=?) AND COALESCE(precision,'quantized')!='image-bf16' ORDER BY created DESC,rowid DESC LIMIT 200",(visitor,visitor)).fetchall()
    irows=c.execute("SELECT rowid,* FROM jobs WHERE (? IS NULL OR visitor=?) AND precision='image-bf16' ORDER BY created DESC,rowid DESC LIMIT 200",(visitor,visitor)).fetchall()
    rows=sorted([*vrows,*irows],key=lambda r:(r['created'] or 0,r['rowid']),reverse=True)
    out={'role':'guest' if visitor else 'owner','jobs':[jobrow(r,c=c) for r in rows],'job_totals':totals,'topics':load_topics(c,visitor),'draft':json.loads(dr['data']) if dr and not visitor else None,'worker':worker_status(wr,c),'online_modes':online_modes(c),'flow':flow_state(c,public=bool(visitor)),'now':now()}
    etag=hashlib.sha256(pack({k:v for k,v in out.items() if k!='now'}).encode()).hexdigest()[:20]
    req_etag=s(qs.get('etag',[''])[0],40)
    out={'unchanged':True,'etag':etag,'now':out['now']} if (req_etag and req_etag==etag) else {**out,'etag':etag}
   elif p=='/api/topics/save' and self.command=='POST':
    if visitor is not None:
     _throttle(c,'topics',self.headers.get('X-Real-IP') or self.client_address[0],MAX_IP_TOPICS,'保存主题过于频繁，请稍后再试。')
    topic=d.get('topic')
    if not isinstance(topic,dict):fail(400,'主题格式有误')
    tid=s(topic.get('id') or d.get('id'),80)
    if not re.fullmatch(r'[A-Za-z0-9_-]{4,80}',tid):fail(400,'无效的主题编号')
    clean={**topic,'id':tid}
    if isinstance(clean.get('refs'),list):
     clean['refs']=[{'id':s(r.get('id'),32),'thumb':''} for r in clean['refs'][:7] if isinstance(r,dict) and s(r.get('id'),32)]
    blob=pack(clean)
    if len(blob.encode())>262144:fail(413,'主题内容过大')
    old=c.execute('SELECT visitor FROM topics WHERE id=?',(tid,)).fetchone()
    if old and old['visitor']!=visitor:fail(403,'无权修改此主题')
    title=s(clean.get('title'),80) or s(clean.get('brief'),40)
    upd=int(clean.get('updatedAt') or int(time.time()*1000))
    c.execute('INSERT INTO topics(id,visitor,title,data,updated) VALUES(?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET title=excluded.title,data=excluded.data,updated=excluded.updated',(tid,visitor,title,blob,upd))
    c.execute("DELETE FROM topics WHERE ((? IS NULL AND visitor IS NULL) OR visitor=?) AND id NOT IN (SELECT id FROM topics WHERE (? IS NULL AND visitor IS NULL) OR visitor=? ORDER BY updated DESC LIMIT 60)",(visitor,visitor,visitor,visitor))
    out={'ok':True,'id':tid}
   elif p=='/api/topics/delete' and self.command=='POST':
    tid=s(d.get('id'),80)
    if tid:c.execute("DELETE FROM topics WHERE id=? AND ((? IS NULL AND visitor IS NULL) OR visitor=?)",(tid,visitor,visitor))
    out={'ok':True}
   elif p=='/api/refs/from-job' and self.command=='POST':
    jid=s(d.get('job_id'),100)
    r=c.execute('SELECT * FROM jobs WHERE id=?',(jid,)).fetchone()
    if not r or (not watch_ref and visitor and r['visitor']!=visitor):fail(404,'没有此图片任务')
    if r['precision']!='image-bf16' or r['state']!='done' or not media.ready(DATA,r,KEYS):fail(409,'图片尚未就绪')
    src=media.ensure_local(DATA,r,KEYS)
    if not src:fail(409,'图片尚未就绪')
    out=refs.copy_file(src,DATA,fail,keep=_active_refs(c))
    _bind_ref(c,out.get('id'),visitor)
   elif p=='/api/devices/link' and self.command=='POST':
    token=secrets.token_urlsafe(36);exp=now()+600
    c.execute('DELETE FROM activations WHERE expiry<=?',(now(),));c.execute('INSERT INTO activations VALUES(?,?)',(digest(token),exp))
    base_url=PUBLIC_ORIGIN if at_root else (ORIGIN+PREFIX)
    out={'url':base_url+'/#activate='+token,'expires_at':exp}
   elif p=='/api/pair/approve' and self.command=='POST':
    code=s(d.get('code'),20).replace('-','').upper()
    r=c.execute('SELECT device,gpu,verifier FROM pairs WHERE code=? AND expiry>? AND approved=0',(code,now())).fetchone()
    if not r:fail(400,'配对码无效或已过期')
    c.execute('UPDATE pairs SET approved=1,code=NULL WHERE verifier=?',(r['verifier'],))
    out={'ok':True,'device_id':r['device'],'gpu':r['gpu']}
   elif p=='/api/draft' and self.command=='POST':
    if not isinstance(d.get('shots',[]),list):fail(400,'分镜有误')
    eng_v=d.get('engine') if d.get('engine') in (*VIDEO_ENGINES,*IMAGE_ENGINES) else 'auto'
    draft={'kind':'image' if d.get('kind')=='image' else 'video','engine':eng_v,'aspect':d.get('aspect') if d.get('aspect') in ('auto',*image_director.SIZES) else 'auto','precision':'quantized','audio_mode':d.get('audio_mode') if d.get('audio_mode') in ('auto','original','continuous') else 'auto','quality':d.get('quality') if d.get('quality') in ('fast','hd','hd_fast','standard') else 'hd_fast','parent':s(d.get('parent'),100),'route':d.get('route') if d.get('route') in ('continuous','story','dialogue','mood') else 'story','prompt':s(d.get('prompt'),8000),'seconds':d.get('seconds') if type(d.get('seconds')) is int and d['seconds'] in director.ALLOWED_SECONDS else 15,'shots':[{'prompt':s(i.get('prompt'),40000),'seconds':i.get('seconds') if i.get('seconds') in (5,10,15) else 15} for i in d.get('shots',[])[:12] if isinstance(i,dict)]}
    c.execute('INSERT INTO drafts VALUES(1,?,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data,updated=excluded.updated',(pack(draft),now()));out={'ok':True}
   elif mc and self.command=='GET':
    r=c.execute('SELECT * FROM jobs WHERE id=?',(mc[1],)).fetchone()
    if not r or (not watch_creation and visitor and r['visitor']!=visitor):fail(404,'没有此任务')
    out={'job':jobrow(r,c=c)}
   elif p=='/api/create' and self.command=='POST':
    kind=d.get('kind','video');aspect=d.get('aspect','landscape')
    if kind not in ('video','image') or aspect not in ('auto',*image_director.SIZES):fail(400,'无效的创作类型或画幅')
    if kind=='video' and d.get('precision') not in (None,'quantized'):fail(400,'视频生成仅使用量化版模型')
    engine=d.get('engine') or 'auto'
    if engine not in (IMAGE_ENGINES if kind=='image' else VIDEO_ENGINES):fail(400,'无效的生成引擎')
    mode='image-bf16' if kind=='image' else 'quantized'
    brief=s(d.get('prompt'),8000);req=s(d.get('request_id'),100);parent=s(d.get('parent'),100) or None
    if kind=='image' and parent:fail(400,'图片不支持视频续拍')
    raw_shots=d.get('shots') if kind=='video' and isinstance(d.get('shots'),list) and len(d.get('shots'))>0 else None
    custom_shots=None
    if raw_shots is not None:
     if parent:fail(400,'续拍暂不支持自定义分镜表')
     if not 1<=len(raw_shots)<=12:fail(400,'自定义分镜支持 1 至 12 个镜头。')
     custom_shots=[]
     for item in raw_shots:
      if not isinstance(item,dict):fail(400,'分镜格式有误')
      sp=s(item.get('prompt'),40000);ss=item.get('seconds')
      if not sp or type(ss) is not int or not 3<=ss<=15:fail(400,'每镜需填写提示词，时长为 3 至 15 秒。')
      sh={'prompt':sp,'seconds':ss}
      if s(item.get('h3_prompt'),40000):sh['h3_prompt']=s(item.get('h3_prompt'),40000)
      if custom_shots and item.get('cut') is True:sh['cut']=True
      sf=s(item.get('frame'),32) or None
      sr=[s(x,32) for x in item['refs'][:9]] if isinstance(item.get('refs'),list) else []
      if sf and sr:fail(400,'单镜首帧图与参考图不能同时使用')
      if len(sr)>7 or not all(_ref_allowed(c,x,visitor) for x in [sf,*sr] if x):fail(400,'分镜参考图无效或已过期，请重新上传')
      if sf:sh['frame']=sf
      if sr:sh['refs']=sr
      custom_shots.append(sh)
     sec=sum(x['seconds'] for x in custom_shots)
     if not 3<=sec<=120:fail(400,'分镜总时长需在 3 至 120 秒之间。')
     if not brief:brief=custom_shots[0]['prompt'][:200]
    else:
     sec=0 if kind=='image' else d.get('seconds')
    raw_am='original' if kind=='image' else d.get('audio_mode');raw_q='standard' if kind=='image' else d.get('quality')
    if raw_am is not None and raw_am not in ('auto','original','continuous'):fail(400,'无效的声音设置')
    if raw_q is not None and raw_q not in ('auto','standard','fast','hd','hd_fast'):fail(400,'无效生成模式')
    explicit_q=None if raw_q in (None,'auto') else raw_q
    if not brief or type(sec) is not int or not (sec==0 if kind=='image' else (3<=sec<=120 if custom_shots else sec in director.ALLOWED_SECONDS)) or not re.fullmatch(r'[a-zA-Z0-9-]{16,100}',req):fail(400,'请输入创意，并选择 10 至 120 秒（5 秒一档）。')
    r=c.execute('SELECT * FROM jobs WHERE request=?',(req,)).fetchone()
    if r and visitor and r['visitor']!=visitor:fail(409,'请求编号不可用。')
    if r and ((r['precision'] or 'quantized')!=mode or (r['engine'] or 'auto')!=engine or r['brief']!=brief or r['seconds']!=sec or r['parent']!=parent or (aspect!='auto' and r['aspect']!=aspect) or (raw_am is not None and (r['audio_mode'] or 'auto')!=raw_am) or (explicit_q is not None and r['state']=='planning' and r['quality']!=explicit_q)):fail(409,'同一请求编号的内容不同')
    if not r:
     if c.execute("SELECT COUNT(*) FROM jobs WHERE state IN ('planning','queued','running')").fetchone()[0]>=MAX_PENDING:fail(429,'队列已满，请稍后再试')
     if visitor:
      _throttle(c,'public',self.headers.get('X-Real-IP') or self.client_address[0],MAX_IP_SUBMISSIONS,'本小时提交较多，请稍后再试。')
      if c.execute("SELECT COUNT(*) FROM jobs WHERE visitor=? AND state IN ('planning','queued','running')",(visitor,)).fetchone()[0]>=MAX_VISITOR_PENDING:fail(429,f'已有 {MAX_VISITOR_PENDING} 个任务等待或生成，请等任务完成后再提交。')
     frame=s(d.get('frame'),32) or None;rl=[s(x,32) for x in d['refs'][:9]] if isinstance(d.get('refs'),list) else []
     if frame or rl:
      if parent:fail(400,'续拍暂不支持参考图')
      if frame and (kind=='image' or rl):fail(400,'首帧图只用于视频，且不能与参考图同时使用')
      if len(rl)>(7 if kind=='video' else 4) or not all(_ref_allowed(c,x,visitor) for x in [frame,*rl] if x):fail(400,'参考图无效或已过期，请重新上传')
     has_shot_refs=bool(custom_shots and any(sh.get('frame') or sh.get('refs') for sh in custom_shots))
     if kind=='video' and engine=='h3' and (frame or rl or has_shot_refs):fail(400,'参考图不支持 H3 GPU，请改选「自动」、Flow 或 Gemini API。')
     rd=pick_renderer(c,kind,visitor,parent,engine)
     fs=flow_state(c)
     max_shot_refs=max((len(sh.get('refs') or []) for sh in (custom_shots or [])),default=0)
     if kind=='video' and max(len(rl),max_shot_refs)>6 and rd=='flow' and (engine=='api' or not fs['online']):fail(400,'Gemini 视频 API 最多支持 6 张参考图')
     if (frame or rl or has_shot_refs) and rd!='flow':fail(503,'参考图需要 Flow 或 Gemini API 服务，当前不可用，请稍后重试。')
     note=(flow_reason(c)+'，已自动改用 H3 GPU 生成') if kind=='video' and engine=='auto' and rd=='h3' and not parent and flow_reason(c) else None
     prompt=brief;total=sec
     if parent:
      prior=c.execute('SELECT * FROM jobs WHERE id=? AND (? IS NULL OR visitor=?)',(parent,visitor,visitor)).fetchone()
      if not prior:fail(404,'上一版记录不存在')
      if prior['precision']=='image-bf16':fail(400,'图片不能作为续拍原片')
      if prior['state']!='done' or not media.ready(DATA,prior):fail(409,'原片尚未就绪，请在成片同步后续拍。')
      total=(prior['total_seconds'] or prior['seconds'])+sec
      prompt='仅编排原片之后新增的 '+str(sec)+' 秒。第一镜从原片最后一帧继续，保持角色、机位和画幅。原片背景：'+prior['prompt'][-3000:]+'。接下来发生：'+brief
     jid=uuid.uuid4().hex
     req_ip=self.headers.get('X-Real-IP') or self.client_address[0]
     job_slug=media.sanitize_slug(s(d.get('slug'),80)) or None
     c.execute("INSERT INTO jobs(precision,visitor,client_ip,id,request,parent,brief,prompt,seconds,state,progress,shots,message,created,updated) VALUES(?,?,?,?,?,?,?,?,?,'planning',0,'[]','已收到创意，等待编排',?,?)",(mode,visitor,req_ip,jid,req,parent,brief,prompt,sec,now(),now()))
     c.execute('UPDATE jobs SET total_seconds=?,audio_mode=?,quality=?,aspect=?,renderer=?,engine=?,note=?,frame=?,refs=?,slug=? WHERE id=?',(total,raw_am,explicit_q,aspect,rd,engine,note,frame,pack(rl) if rl else None,job_slug,jid))
     if kind=='image' and (rl or d.get('direct') is True):
      eff_asp=aspect if aspect in image_director.SIZES else ('portrait' if re.search(r'9:16|3:4|竖屏|竖图|竖版|抖音|小红书|portrait',brief,re.I) else ('square' if re.search(r'1:1|方图|方形|square',brief,re.I) else 'landscape'))
      wmsg='等待 ' + ({'gemini':'Gemini API','openai':'OpenAI','flow':'Flow'}.get(engine,'OpenAI' if fs['image_openai'] else 'Gemini API' if fs['image_gemini'] else 'Flow')) + ' 生成'
      c.execute("UPDATE jobs SET state='queued',route='image',aspect=?,shots=?,message=? WHERE id=?",(eff_asp,pack([{'prompt':brief,'h3_prompt':brief,'seconds':0}]),wmsg,jid))
     elif custom_shots:
      if frame and not custom_shots[0].get('frame'):custom_shots[0]['frame']=frame
      if rl:
       for sh in custom_shots:
        if not sh.get('frame') and not sh.get('refs'):sh['refs']=list(rl)
      wmsg='分镜已就绪，等待 ' + ('Gemini API' if engine=='api' else 'Flow' if rd=='flow' else 'H3 GPU')
      c.execute("UPDATE jobs SET state='queued',route='story',quality=COALESCE(quality,'hd_fast'),audio_mode=COALESCE(audio_mode,'auto'),shots=?,message=? WHERE id=?",(pack(custom_shots),wmsg,jid))
     r=c.execute('SELECT * FROM jobs WHERE id=?',(jid,)).fetchone()
    out={'job':jobrow(r,c=c)};plan_wake.set();slug_wake.set()
   elif p=='/api/jobs' and self.command=='POST':
    mode=precision(d)
    engine=d.get('engine') or 'auto'
    if engine not in VIDEO_ENGINES:fail(400,'无效的视频生成引擎')
    quality=d.get('quality','hd' if mode=='bf16' else 'standard')
    if mode=='bf16' and quality!='hd':fail(400,'BF16 使用原始 768p 配置')
    audio_mode=d.get('audio_mode','original')
    if audio_mode not in ('original','auto','continuous'):fail(400,'无效的声音设置')
    if quality not in ('standard','fast','hd','hd_fast'):fail(400,'无效生成模式')
    prompt,shots,sec=project_data(d);req=s(d.get('request_id'),100)
    if not re.fullmatch(r'[a-zA-Z0-9-]{16,100}',req):fail(400,'请求编号无效')
    parent=s(d.get('parent'),100) or None; brief=prompt
    if parent:
     source=c.execute('SELECT prompt FROM jobs WHERE id=? AND (? IS NULL OR visitor=?)',(parent,visitor,visitor)).fetchone()
     if source is None:fail(404,'上一版记录不存在')
     prompt='上一版创意：'+source['prompt'][-3600:]+'。本次修改，以本轮要求为准：'+brief
    r=c.execute('SELECT * FROM jobs WHERE request=?',(req,)).fetchone()
    if r and visitor and r['visitor']!=visitor:fail(409,'请求编号不可用。')
    if r and ((r['precision'] or 'quantized')!=mode or (r['engine'] or 'auto')!=engine or (r['audio_mode'] or 'original')!=audio_mode or (r['quality'] or 'standard')!=quality or r['parent']!=parent or r['prompt']!=prompt or json.loads(r['shots'])!=shots or r['seconds']!=sec):fail(409,'同一请求编号的内容不同')
    if not r:
     if c.execute("SELECT count(*) FROM jobs WHERE state IN ('planning','queued','running')").fetchone()[0]>=MAX_PENDING:fail(429,'队列已满，请稍后再试')
     if visitor:
      _throttle(c,'public',self.headers.get('X-Real-IP') or self.client_address[0],MAX_IP_SUBMISSIONS,'本小时提交较多，请稍后再试。')
      if c.execute("SELECT COUNT(*) FROM jobs WHERE visitor=? AND state IN ('planning','queued','running')",(visitor,)).fetchone()[0]>=MAX_VISITOR_PENDING:fail(429,f'已有 {MAX_VISITOR_PENDING} 个任务等待或生成，请等任务完成后再提交。')
     jid=uuid.uuid4().hex;rd=pick_renderer(c,'video',visitor,parent,engine) if mode=='quantized' else 'h3'
     req_ip=self.headers.get('X-Real-IP') or self.client_address[0]
     job_slug=media.sanitize_slug(s(d.get('slug'),80)) or None
     c.execute("INSERT INTO jobs(id,visitor,client_ip,request,prompt,shots,seconds,state,progress,message,created,updated) VALUES(?,?,?,?,?,?,?,'queued',0,?,?,?)",(jid,visitor,req_ip,req,prompt,pack(shots),sec,'已保存，等待 '+('Gemini API' if engine=='api' else 'Flow' if rd=='flow' else 'GPU'),now(),now()));c.execute('UPDATE jobs SET parent=?,brief=?,quality=?,audio_mode=?,precision=?,renderer=?,engine=?,slug=? WHERE id=?',(parent,brief,quality,audio_mode,mode,rd,engine,job_slug,jid));r=c.execute('SELECT * FROM jobs WHERE id=?',(jid,)).fetchone()
    out={'job':jobrow(r,c=c)};slug_wake.set()
   elif p=='/api/cancel' and self.command=='POST':
    if not c.execute("UPDATE jobs SET state='cancelled',message='已取消',updated=? WHERE id=? AND state='queued' AND (? IS NULL OR visitor=?)",(now(),s(d.get('id'),100),visitor,visitor)).rowcount:fail(409,'仅可取消仍在队列的任务')
    out={'ok':True}
   elif p=='/api/logout' and self.command=='POST':
    c.execute('DELETE FROM sessions WHERE digest=?',(self.session(c),));out={'ok':True}
   else:fail(404,'无此接口')
  self.send(200,out,hdr=extra_hdr)
 def handle_req(self):
  try:self.dispatch()
  except Problem as e:
   if self.path.startswith('/api/') and not (e.code==404 and str(e)=='无此接口'):
    print(f'api {e.code} {self.command} {self.path.split("?",1)[0]} {str(e)[:100]}',flush=True)
   self.send(e.code,{'error':str(e)})
  except (ValueError,TypeError,UnicodeError):self.send(400,{'error':'请求内容有误'})
  except (ConnectionResetError,BrokenPipeError):pass
  except Exception as e:
   print('request failed:',type(e).__name__,flush=True);self.send(500,{'error':'暂时无法处理'})
 do_GET=do_POST=do_HEAD=do_PUT=handle_req
class StudioHTTPServer(ThreadingHTTPServer):
 daemon_threads=True
 request_queue_size=128
if __name__=='__main__':
 import signal, imgapi
 imgapi.hold_keys()
 setup()
 for images in (False,False,False,False,True,True,True,True):threading.Thread(target=run_planner,args=(images,),daemon=True).start()
 for _ in range(3):threading.Thread(target=media.run_previews,args=(DATA,db),daemon=True).start()
 threading.Thread(target=media.run_gcs_sync,args=(DATA,db,KEYS),daemon=True).start()
 threading.Thread(target=packager.run_sync_loop,args=(db,KEYS),daemon=True).start()
 threading.Thread(target=run_slugger,daemon=True).start()
 srv=StudioHTTPServer(('127.0.0.1',PORT),Handler)
 for sig in (signal.SIGTERM,signal.SIGINT):
  signal.signal(sig,lambda *_:threading.Thread(target=srv.shutdown,daemon=True).start())
 srv.serve_forever();srv.server_close()
