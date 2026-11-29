"""Private MP4 and PNG copies with optional GCS Signed URL offload and ZIP bundling."""
import contextlib, hashlib, json, os, re, shutil, subprocess, tempfile, threading, time, zipfile, zlib
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
import db_runtime, gcs_store

MAX=512*1024*1024
HOT_CACHE_MAX=int(os.environ.get('H3_LOCAL_CACHE_MAX_BYTES',str(10*1024**3)))
SLOTS=threading.BoundedSemaphore(2);BUNDLE_SLOTS=threading.BoundedSemaphore(2)
FFMPEG_SLOTS=threading.BoundedSemaphore(max(1,int(os.environ.get('H3_FFMPEG_SLOTS','4'))))
_MEDIA_SF=db_runtime.SingleFlight()
PREVIEW_WAKE=threading.Event();GCS_SYNC_WAKE=threading.Event()
_PREVIEW_LOCK=threading.Lock();_PREVIEW_ACTIVE=set()

_BRIEF_STOP=frozenset({
 'a','an','the','in','on','at','of','to','for','with','by','from','into','onto','through','across','over','under',
 'around','near','inside','outside','this','that','these','those','is','are','was','were','be','being','been',
 'has','have','had','it','its','their','his','her','there','here','as','while','when','where','then','and','or',
 'but','about','very','just','more','most','some','such','make','create','generate','video','image','picture',
 'photo','clip','film',
})
_PROMPT_STOP=_BRIEF_STOP|frozenset({
 'shot','shots','scene','scenes','frame','frames','camera','photograph','photography','view','angle','lens',
 'closeup','close','wide','medium','full','extreme','slow','slowly','motion','cinematic','commercial','detailed',
 'realistic','hyperrealistic','photorealistic','high','resolution','quality','style','lighting','light','lit',
 'softly','gently','smoothly','subtly','begins','begin','opens','open','opening','starts','start','starting',
 'shows','show','showing','featuring','feature','captures','capture','capturing','depicts','depict','depicting',
 'presents','present','presenting','reveals','reveal','revealing','visible','appears','appear','appearing',
 'moving','move','pans','pan','panning','tilts','tilt','tilting','tracks','track','tracking','zooms','zoom',
 'zooming','pushes','push','pushing','pulls','pull','pulling','follows','follow','following','focus','focusing',
 'focused','foreground','background','center','centered','left','right','top','bottom','second','seconds','sec',
 'secs','target','fully','referenced','portrait','landscape','vertical','horizontal','aspect','ratio','4k','8k',
 'uhd','hd','24fps','30fps','warm','soft','diffused','dimly','illuminates','fills','serene','atmospheric',
 'dramatic','subtle','vibrant','stunning','beautiful','ultra','rich','crisp','sharp','natural','setting',
 'atmosphere','mood','tone','palette','composition','viewpoint','establishing','handheld','steady','tracking',
})

def _row_val(r,key,default=''):
 if r is None:return default
 if isinstance(r,dict):return r.get(key,default)
 return r[key] if key in r.keys() else default

def sanitize_slug(raw,max_words=3,max_len=24):
 if not isinstance(raw,str):return ''
 tokens=re.findall(r'[a-z0-9]+',raw.lower())
 out=[];seen=set()
 for tok in tokens:
  if tok in seen or (len(tok)==1 and not tok.isdigit()):continue
  if len(tok)>14:tok=tok[:14]
  cand='-'.join([*out,tok])
  if len(cand)>max_len:
   if not out:out.append(tok[:max_len])
   break
  out.append(tok);seen.add(tok)
  if len(out)>=max_words:break
 slug='-'.join(out).strip('-')
 return slug if re.search(r'[a-z]',slug) else ''

def _extract_words(text,stop,max_words=3,max_len=24):
 tokens=re.findall(r'[a-z0-9]+',text.lower())
 picked=[];seen=set()
 for tok in tokens:
  if tok in stop or tok in seen:continue
  if len(tok)==1:continue
  if tok.isdigit() and not picked:continue
  if len(tok)>14:tok=tok[:14]
  cand='-'.join([*picked,tok])
  if len(cand)>max_len:
   if not picked:picked.append(tok[:max_len])
   break
  picked.append(tok);seen.add(tok)
  if len(picked)>=max_words:break
 slug='-'.join(picked).strip('-')
 return slug if re.search(r'[a-z]',slug) else ''

def _clean_brief(r):
 txt=str(_row_val(r,'brief') or _row_val(r,'prompt') or '').strip()
 if not txt:return ''
 txt=re.split(r'接下来发生[：:]',txt)[-1]
 txt=re.split(r'本次修改[^：:]{0,12}[：:]',txt)[-1]
 return txt.strip()

def _clean_h3_visual(text):
 s=str(text or '').strip()
 if not s:return ''
 s=re.sub(r'^For the target video,\s*at 0\.00 seconds into the target video,\s*<Picture 1>\s*\(from \[Shot 1\]\)\s*is fully referenced\.\s*','',s,flags=re.I)
 s=re.split(r'(?i)\b(?:overall_soundscape|non_diegetic_music)\s*:',s,maxsplit=1)[0]
 s=re.sub(r'(?i)integrated_multimodal_description\s*:\s*','',s)
 s=re.sub(r'\[(?:Shot|Cut)\s*\d*\]','',s,flags=re.I)
 s=re.sub(r'<(?:Image|Picture|Video|Audio)\s*\d+>','',s,flags=re.I)
 s=re.sub(r'(?i)\bat\s+\d+(?:\.\d+)?\s*(?:s|sec|seconds?)\b[,:\s]*','',s)
 s=re.sub(r'(?i)\b\d+(?:\.\d+)?\s*[-–]\s*\d+(?:\.\d+)?\s*(?:s|sec|seconds?)\s*:?','',s)
 s=re.sub(r'["“][^"”\n]{1,60}["”]',lambda m:m.group(0) if re.search(r'[A-Za-z]{2,}',m.group(0)) else ' ',s)
 return s.strip()

def english_brief_slug(r):
 txt=_clean_brief(r)
 if not txt:return ''
 latin=len(re.findall(r'[A-Za-z]',txt))
 cjk=len(re.findall(r'[\u4e00-\u9fff]',txt))
 if latin<6 or latin<cjk*2:return ''
 slug=_extract_words(txt,_BRIEF_STOP) or sanitize_slug(txt)
 if cjk>0 and len(slug.split('-'))<2:return ''
 return slug

def topic_slug(r):
 explicit=sanitize_slug(str(_row_val(r,'slug') or ''))
 if explicit:return explicit
 brief_slug=english_brief_slug(r)
 if brief_slug:return brief_slug
 raw_shots=_row_val(r,'shots')
 shots=[]
 if isinstance(raw_shots,list):shots=raw_shots
 elif isinstance(raw_shots,str) and raw_shots.strip():
  try:
   parsed=json.loads(raw_shots)
   if isinstance(parsed,list):shots=parsed
  except Exception:pass
 for sh in shots:
  if not isinstance(sh,dict):continue
  vis=_clean_h3_visual(sh.get('h3_prompt') or '')
  latin=len(re.findall(r'[A-Za-z]',vis))
  cjk=len(re.findall(r'[\u4e00-\u9fff]',vis))
  if latin>=12 and latin>cjk*2:
   slug=_extract_words(vis,_PROMPT_STOP) or _extract_words(vis,_BRIEF_STOP)
   if slug:return slug
 # Mixed Chinese + recognizable English product/brand keywords fallback (e.g. "Porsche 911 雨夜广告").
 txt=_clean_brief(r)
 kw=_extract_words(txt,_BRIEF_STOP,max_words=3,max_len=24)
 if kw and any(len(p)>=3 and re.search(r'[a-z]',p) for p in kw.split('-')) and len(kw.split('-'))>=2:
  return kw
 return ''

def needs_llm_slug(r):
 if sanitize_slug(str(_row_val(r,'slug') or '')):return False
 if english_brief_slug(r):return False
 txt=_clean_brief(r)
 return bool(txt and len(re.findall(r'[\u4e00-\u9fff]',txt))>=2)

def download_name(r):
 jid=str(_row_val(r,'id') or 'media')
 short_id=re.sub(r'[^A-Za-z0-9_-]','',jid)[:4] or 'file'
 ext='.png' if image_job(r) else '.mp4'
 slug=topic_slug(r)
 return f'{slug}{ext}' if slug else f'frame-{short_id}{ext}'

def bundle_name(rows):
 slugs={s for r in rows if (s:=topic_slug(r))}
 if len(slugs)==1:
  one=next(iter(slugs))[:24].strip('-')
  if one:return f'{one}.zip'
 return 'frame-bundle.zip'
def initialize(data):
 directory=data/'media';directory.mkdir(mode=0o700,exist_ok=True)
 (data/'previews').mkdir(mode=0o700,exist_ok=True)
 (data/'gcs-synced').mkdir(mode=0o700,exist_ok=True)
 for tmp in [*directory.glob('put-*.part'),*(data/'previews').glob('*.part')]:
  if tmp.stat().st_mtime<time.time()-3600:tmp.unlink(missing_ok=True)
def driveid(r):
 m=re.fullmatch(r'https://drive\.google\.com/file/d/([A-Za-z0-9_-]{10,160})/view(?:\?usp=(?:sharing|drive_link))?',r['result'] or '')
 return m.group(1) if m and r['state']=='done' else None
def gcs_uri(r):
 return gcs_store.parse_uri(_row_val(r,'result')) if r and _row_val(r,'state')=='done' else None
def local(r):return ('renderer' in r.keys() and r['renderer'] in ('flow','refine_gpu') and r['state']=='done') or bool(gcs_uri(r))
def image_job(r):return 'precision' in r.keys() and r['precision']=='image-bf16'
def path(data,id,image=False):return data/'media'/(hashlib.sha256(id.encode()).hexdigest()+('.png' if image else '.mp4'))
def media_object(jid,image=False):return 'media/'+hashlib.sha256(jid.encode()).hexdigest()+('.png' if image else '.mp4')
def _sync_marker(data,obj):return data/'gcs-synced'/(hashlib.sha256(obj.encode()).hexdigest()+'.ok')
def gcs_ready(data,obj,keys=None):return gcs_store.enabled(keys) and _sync_marker(data,obj).is_file()
def _mark_synced(data,obj):
 d=data/'gcs-synced';d.mkdir(mode=0o700,exist_ok=True)
 _sync_marker(data,obj).write_text(obj+'\n')
_FS_CACHE={}
_FS_CACHE_LOCK=threading.Lock()
def _dir_files(directory):
 try:
  st=os.stat(directory)
 except OSError:
  return None
 now_ns=time.time_ns()
 # Bypass memo for 50ms after a directory change so same-tick test writes never observe stale entries.
 if now_ns-st.st_mtime_ns<50_000_000:
  return None
 key=(str(directory),st.st_mtime_ns,st.st_ctime_ns,st.st_size)
 with _FS_CACHE_LOCK:
  hit=_FS_CACHE.get(key)
  if hit is not None:return hit
 try:
  names=frozenset(os.listdir(directory))
 except OSError:
  return None
 with _FS_CACHE_LOCK:
  if len(_FS_CACHE)>=8:_FS_CACHE.clear()
  _FS_CACHE[key]=names
 return names
def _file_exists_fast(p):
 names=_dir_files(p.parent)
 return (p.name in names) if names is not None else p.is_file()
def ready(data,r,keys=None):
 if not r['media_sha']:
  return bool(gcs_store.enabled(keys) and gcs_uri(r))
 return _file_exists_fast(path(data,r['id'],image_job(r))) or gcs_ready(data,media_object(r['id'],image_job(r)),keys) or bool(gcs_store.enabled(keys) and gcs_uri(r))
def preview_path(data,r):
 return data/'previews'/(hashlib.sha256(r['id'].encode()).hexdigest()+'-'+r['media_sha']+'-v2.mp4')
def thumb_path(data,r,size='sm',fmt='jpg'):
 sz='lg' if size=='lg' else 'sm'
 ext='avif' if fmt=='avif' else ('webp' if fmt=='webp' else 'jpg')
 return data/'previews'/(hashlib.sha256(r['id'].encode()).hexdigest()+'-'+r['media_sha']+'-thumb-'+sz+'.'+ext)
def strip_path(data,r):
 return data/'previews'/(hashlib.sha256(r['id'].encode()).hexdigest()+'-'+r['media_sha']+'-strip-v1.jpg')
def _cache_hdr(ver,sha,fallback):
 return 'private, max-age=31536000, immutable' if (ver and sha and (ver==sha or ver==sha[:12])) else fallback
def preview_status(data,r,keys=None):
 if ('precision' in r.keys() and r['precision']=='image-bf16') or not ready(data,r,keys):return None
 if not r['media_sha']:return 'pending'
 p=preview_path(data,r)
 obj='previews/'+p.name
 return 'ready' if (_file_exists_fast(p) or gcs_ready(data,obj,keys)) else 'failed' if _file_exists_fast(p.with_suffix('.failed')) else 'pending'

def make_strip(data,r):
 if image_job(r):return None
 dest=strip_path(data,r)
 if dest.is_file():return dest
 pv=preview_path(data,r);source=pv if pv.is_file() else path(data,r['id'],False)
 if not source.is_file():return None
 def _produce(tmp):
  try:dur=float((_probe(source,'format=duration','v:0') or ['0'])[0])
  except Exception:dur=0.0
  if dur<=0:dur=float((r['seconds'] if 'seconds' in r.keys() and r['seconds'] else 5))
  vf=f"fps={6.0/max(dur*0.96,0.5):.4f},scale=224:126:force_original_aspect_ratio=decrease,pad=224:126:(ow-iw)/2:(oh-ih)/2:color=0x0d110d,tile=3x2"
  with FFMPEG_SLOTS:
   subprocess.run(['nice','-n','10','ffmpeg','-nostdin','-v','error','-y','-i',str(source),
    '-frames:v','1','-vf',vf,'-q:v','8','-f','image2','-vcodec','mjpeg',str(tmp)],
    check=True,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,timeout=30)
  return tmp.is_file() and tmp.stat().st_size>0
 try:return _MEDIA_SF.do(f'strip:{dest.name}',dest,_produce,lock_dir=dest.parent,mode=0o640)
 except (OSError,ValueError,subprocess.SubprocessError):return None

def make_thumb(data,r,size='sm',fmt='jpg'):
 sz='lg' if size=='lg' else 'sm';edge=1080 if sz=='lg' else 560;qv='5' if sz=='lg' else '6'
 fmt_norm='avif' if fmt=='avif' else ('webp' if fmt=='webp' else 'jpg')
 source=path(data,r['id'],image_job(r))
 if fmt_norm!='jpg' and not source.is_file():
  jpg_fb=thumb_path(data,r,sz,'jpg')
  if jpg_fb.is_file():source=jpg_fb
 dest=thumb_path(data,r,sz,fmt_norm)
 if dest.is_file():return dest
 if not source.is_file():return None
 vf=f"scale='min(iw,{edge})':'min(ih,{edge})':force_original_aspect_ratio=decrease:force_divisible_by=2"
 def _produce(tmp):
  if fmt_norm=='avif':
   cmd=['nice','-n','10','ffmpeg','-nostdin','-v','error','-y','-i',str(source),'-frames:v','1','-vf',vf,'-c:v','libsvtav1','-crf','34' if sz=='lg' else '36','-preset','8','-still-picture','1','-f','avif',str(tmp)]
  elif fmt_norm=='webp':
   cmd=['nice','-n','10','ffmpeg','-nostdin','-v','error','-y','-i',str(source),'-frames:v','1','-vf',vf,'-c:v','libwebp','-quality','75' if sz=='lg' else '64','-compression_level','4','-f','webp',str(tmp)]
  else:
   cmd=['nice','-n','10','ffmpeg','-nostdin','-v','error','-y','-i',str(source),'-frames:v','1','-vf',vf,'-q:v',qv,'-f','image2','-vcodec','mjpeg',str(tmp)]
  with FFMPEG_SLOTS:
   subprocess.run(cmd,check=True,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,timeout=30)
  return tmp.is_file() and tmp.stat().st_size>0
 try:return _MEDIA_SF.do(f'thumb:{dest.name}',dest,_produce,lock_dir=dest.parent,mode=0o640)
 except (OSError,ValueError,subprocess.SubprocessError):return None

def make_preview(data,r,db=None):
 source=path(data,r['id']);dest=preview_path(data,r);tmp=None
 try:
  if shutil.disk_usage(data).free<3*1024**3+source.stat().st_size:raise OSError('Preview storage low')
  with tempfile.NamedTemporaryFile(dir=dest.parent,suffix='.part',delete=False) as f:tmp=Path(f.name)
  with FFMPEG_SLOTS:
   subprocess.run(['nice','-n','10','ffmpeg','-nostdin','-v','error','-y','-threads','4','-i',str(source),
    '-map','0:v:0','-map','0:a:0?','-map_metadata','-1','-filter_threads','2','-vf',
    "scale=w='if(gte(iw,ih),min(iw,640),min(iw,360))':h='if(gte(iw,ih),min(ih,360),min(ih,640))':force_original_aspect_ratio=decrease:force_divisible_by=2,setsar=1",
    '-c:v','libx264','-preset','veryfast','-crf','31','-maxrate','380k','-bufsize','760k',
    '-threads','4','-pix_fmt','yuv420p','-force_key_frames','expr:gte(t,n_forced*2)',
    '-c:a','aac','-b:a','48k','-movflags','+faststart','-f','mp4',str(tmp)],
    check=True,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,timeout=900)
  with tmp.open('rb') as f:
   if not video_file(f,tmp.stat().st_size):raise ValueError('Invalid preview')
  # Already-small originals should never become larger just for previewing.
  if tmp.stat().st_size>=source.stat().st_size:shutil.copyfile(source,tmp)
  with tmp.open('rb') as f:os.fsync(f.fileno())
  os.replace(tmp,dest);_chmod_group(dest)
  dest.with_suffix('.failed').unlink(missing_ok=True)
  # Pre-warm poster (JPEG + WebP + AVIF) and 6-frame storyboard strip in background so first visitor hits disk cache.
  make_thumb(data,r,'sm','jpg');make_thumb(data,r,'sm','webp');make_thumb(data,r,'sm','avif');make_strip(data,r)
  db_runtime.clear_gcs_synced(data,r['id'],db=db)
  GCS_SYNC_WAKE.set()
 except (OSError,ValueError,subprocess.SubprocessError) as e:
  dest.with_suffix('.failed').touch()
  print('preview failed job=%s type=%s'%(r['id'],type(e).__name__),flush=True)
 finally:
  if tmp:tmp.unlink(missing_ok=True)

def run_preview_once(data,db):
 with db_runtime.ro_ctx(data,db) as c:
  rows=c.execute("SELECT id,media_sha,precision,seconds FROM jobs WHERE state='done' AND media_sha IS NOT NULL AND COALESCE(precision,'quantized')!='image-bf16' ORDER BY created DESC,rowid").fetchall()
 for r in rows:
  if not ready(data,r):continue
  dest=preview_path(data,r);failed=dest.with_suffix('.failed')
  if dest.is_file() or (failed.exists() and time.time()-failed.stat().st_mtime<300):continue
  with _PREVIEW_LOCK:
   if r['id'] in _PREVIEW_ACTIVE:continue
   _PREVIEW_ACTIVE.add(r['id'])
  try:make_preview(data,r,db=db)
  finally:
   with _PREVIEW_LOCK:_PREVIEW_ACTIVE.discard(r['id'])
  return True
 # Backfill missing thumb/strip for historical videos that already have a preview file.
 for r in rows:
  if not ready(data,r) or not preview_path(data,r).is_file():continue
  with _PREVIEW_LOCK:
   if r['id'] in _PREVIEW_ACTIVE:continue
   _PREVIEW_ACTIVE.add(r['id'])
  try:
   did=False
   if not thumb_path(data,r,'sm','jpg').is_file() and make_thumb(data,r,'sm','jpg') is not None:did=True
   if not thumb_path(data,r,'sm','webp').is_file() and make_thumb(data,r,'sm','webp') is not None:did=True
   if not thumb_path(data,r,'sm','avif').is_file() and make_thumb(data,r,'sm','avif') is not None:did=True
   if not strip_path(data,r).is_file() and make_strip(data,r) is not None:did=True
   if did:db_runtime.clear_gcs_synced(data,r['id'],db=db);GCS_SYNC_WAKE.set()
  finally:
   with _PREVIEW_LOCK:_PREVIEW_ACTIVE.discard(r['id'])
  if did:return True
 # Backfill sm + lg (JPEG + WebP + AVIF) thumbnails for completed images so lightbox opens never block on ffmpeg.
 with db_runtime.ro_ctx(data,db) as c:
  irows=c.execute("SELECT id,media_sha,precision,seconds FROM jobs WHERE state='done' AND media_sha IS NOT NULL AND precision='image-bf16' ORDER BY created DESC,rowid").fetchall()
 for r in irows:
  if not ready(data,r):continue
  if all(thumb_path(data,r,sz,fmt).is_file() for sz in ('sm','lg') for fmt in ('webp','avif')):continue
  with _PREVIEW_LOCK:
   if r['id'] in _PREVIEW_ACTIVE:continue
   _PREVIEW_ACTIVE.add(r['id'])
  try:
   did=False
   for sz in ('sm','lg'):
    for fmt in ('jpg','webp','avif'):
     if not thumb_path(data,r,sz,fmt).is_file() and make_thumb(data,r,sz,fmt) is not None:did=True
   if did:db_runtime.clear_gcs_synced(data,r['id'],db=db);GCS_SYNC_WAKE.set()
  finally:
   with _PREVIEW_LOCK:_PREVIEW_ACTIVE.discard(r['id'])
  if did:return True
 return False

def _chmod_group(p):
 try:os.chmod(p,0o640)
 except OSError:pass

def signal_preview_wake(data):
 PREVIEW_WAKE.set()
 try:
  wf=data/'previews'/'.wake';wf.parent.mkdir(mode=0o710,exist_ok=True);wf.write_text(str(time.time_ns())+'\n')
 except OSError:pass

def run_previews(data,db):
 wf=data/'previews'/'.wake';last_wake_ns=0
 while True:
  try:
   if run_preview_once(data,db):continue
  except Exception as e:print('preview queue failed:',type(e).__name__,flush=True)
  last_sweep=time.monotonic()
  while True:
   if PREVIEW_WAKE.wait(0.5):PREVIEW_WAKE.clear();break
   try:w_ns=wf.stat().st_mtime_ns
   except OSError:w_ns=0
   if w_ns and w_ns!=last_wake_ns:last_wake_ns=w_ns;break
   if time.monotonic()-last_sweep>=10.0:break
def pending(c,data):
 return [{'id':r['id'],'seconds':r['seconds'],'drive_id':driveid(r)} for r in c.execute("SELECT id,seconds,result,state,media_sha,precision FROM jobs WHERE state='done' AND COALESCE(precision,'quantized')!='image-bf16' ORDER BY created DESC") if driveid(r) and not ready(data,r)][:80]
def boxes(f,start,end):
 pos=start;count=0
 while pos+8<=end:
  count+=1
  if count>50000:raise ValueError()
  f.seek(pos);h=f.read(8);size=int.from_bytes(h[:4],'big');kind=h[4:8];off=8
  if size==1:size=int.from_bytes(f.read(8),'big');off=16
  if not size:size=end-pos
  if size<off or pos+size>end:raise ValueError()
  yield kind,pos+off,pos+size
  pos+=size
 if pos!=end:raise ValueError()
def video_file(f,n):
 try:
  top=list(boxes(f,0,n))
  if not top or top[0][0]!=b'ftyp' or not any(k==b'mdat' and z-a>0 for k,a,z in top):return False
  for k,a,z in top:
   if k!=b'moov':continue
   for k2,b,y in boxes(f,a,z):
    if k2!=b'trak':continue
    for k3,c,x in boxes(f,b,y):
     if k3!=b'mdia':continue
     for k4,d,w in boxes(f,c,x):
      if k4==b'hdlr' and w-d>=12:
       f.seek(d+8)
       if f.read(4)==b'vide':return True
 except (ValueError,OSError):pass
 return False

def png_file(f,n):
 try:
  f.seek(0)
  if f.read(8)!=b'\x89PNG\r\n\x1a\n':return False
  pos=8;seen=False;count=0
  while pos+12<=n:
   size=int.from_bytes(f.read(4),'big');kind=f.read(4);count+=1
   if count>10000 or size>32*1024*1024 or pos+size+12>n:return False
   body=f.read(size);crc=int.from_bytes(f.read(4),'big');pos+=size+12
   if zlib.crc32(kind+body)!=crc:return False
   if count==1:
    if kind!=b'IHDR' or size!=13:return False
    w,h=int.from_bytes(body[:4],'big'),int.from_bytes(body[4:8],'big')
    if not 0<w<=8192 or not 0<h<=8192 or w*h>33_554_432:return False
   if kind==b'IDAT' and size:seen=True
   if kind==b'IEND':return size==0 and pos==n and seen
 except (OSError,ValueError):pass
 return False

def put(h,jid,data,db,worker,fail):
 worker({'worker_id':h.headers.get('X-H3-Worker-ID'),'gpu':h.headers.get('X-H3-GPU')})
 ids=parse_qs(urlsplit(h.path).query).get('drive_id',[])
 if len(ids)!=1:fail(400,'缺少对应的 Drive 文件标识')
 if h.headers.get('Transfer-Encoding') or not h.headers.get('Content-Length','').isdigit():fail(411,'需要文件大小')
 n=int(h.headers['Content-Length'])
 if n<=0 or n>MAX:fail(413,'MP4 大小须在 512 MiB 内')
 want=h.headers.get('X-Content-SHA256','').lower()
 if want and not re.fullmatch(r'[0-9a-f]{64}',want):fail(400,'文件摘要格式有误')
 with db() as c:
  row=c.execute('SELECT * FROM jobs WHERE id=?',(jid,)).fetchone()
  if row is None or driveid(row)!=ids[0]:fail(409,'成片与任务记录不匹配')
  is_image=image_job(row)
 if h.headers.get('Content-Type','').split(';')[0]!=('image/png' if is_image else 'video/mp4'):fail(415,'文件类型与任务不匹配')
 if is_image and n>32*1024*1024:fail(413,'图片大小须在 32 MiB 内')
 if not SLOTS.acquire(blocking=False):fail(429,'正在同步其他视频，请稍后重试')
 tmp=None
 try:
  if shutil.disk_usage(data).free<3*1024**3+n:fail(507,'预览存储不足，请使用 Drive 原片')
  left=n;calc=hashlib.sha256()
  with tempfile.NamedTemporaryFile('w+b',prefix='put-',suffix='.part',dir=data/'media',delete=False) as f:
   tmp=Path(f.name)
   h.connection.settimeout(90)
   while left:
    chunk=h.rfile.read(min(262144,left))
    if not chunk:fail(400,'上传不完整')
    calc.update(chunk);f.write(chunk);left-=len(chunk)
   got=calc.hexdigest()
   if want and got!=want:fail(422,'文件摘要校验失败')
   f.flush()
   if not (png_file(f,n) if is_image else video_file(f,n)):fail(422,'文件校验失败')
   os.fsync(f.fileno())
  with db() as c:
   row=c.execute('SELECT * FROM jobs WHERE id=?',(jid,)).fetchone()
   if not row or driveid(row)!=ids[0]:fail(409,'任务记录已改变')
   if ready(data,row):
    if row['media_sha']!=got:fail(409,'这个任务已经同步了不同内容，请保留 Drive 原件')
   else:
    dst_put=path(data,jid,is_image);os.replace(tmp,dst_put);_chmod_group(dst_put)
    c.execute('UPDATE jobs SET media_sha=?,gcs_synced_at=NULL WHERE id=?',(got,jid))
    PREVIEW_WAKE.set();GCS_SYNC_WAKE.set()
  return h.send(200,{'ok':True,'bytes':n,'sha256':got})
 finally:
  if tmp:tmp.unlink(missing_ok=True)
  SLOTS.release()

def _etag_match(header,etag):
 if not header:return False
 norm=etag[2:] if etag.startswith('W/') else etag
 for item in header.split(','):
  tok=item.strip()
  if tok=='*':return True
  if tok.startswith('W/'):tok=tok[2:]
  if tok==norm:return True
 return False

def _redirect_gcs(h,obj,bucket=None,keys=None,download_name=None,cc='private, max-age=300'):
 method='HEAD' if h.command=='HEAD' else 'GET'
 disp=f'attachment; filename="{download_name}"' if download_name else None
 url=gcs_store.sign_url(obj,method=method,expires=3600,disposition=disp,bucket=bucket,keys=keys)
 h.send_response(302)
 h.send_header('Location',url)
 h.send_header('Content-Length','0')
 h.send_header('Cache-Control',cc)
 h.send_header('X-Content-Type-Options','nosniff')
 h.end_headers()

def _serve_gcs(h,obj,bucket=None,keys=None,download_name=None,cc='private, max-age=300'):
 """Serve a GCS-only object without exposing storage.googleapis.com to domestic browsers."""
 if h.headers.get('X-H3-Accel-GCS')=='1':
  method='HEAD' if h.command=='HEAD' else 'GET'
  disp=f'attachment; filename="{download_name}"' if download_name else None
  url=gcs_store.sign_url(obj,method=method,expires=3600,disposition=disp,bucket=bucket,keys=keys)
  u=urlsplit(url)
  h.send_response(200)
  h.send_header('X-Accel-Redirect',f'/_gcs_internal{u.path}?{u.query}')
  h.send_header('Content-Length','0')
  h.send_header('Cache-Control',cc)
  h.send_header('X-Content-Type-Options','nosniff')
  h.send_header('Cross-Origin-Resource-Policy','same-origin')
  h.end_headers()
  return True
 if os.environ.get('H3_GCS_REDIRECT')=='1':
  _redirect_gcs(h,obj,bucket=bucket,keys=keys,download_name=download_name,cc=cc)
  return True
 return False

def ensure_local(data,r,keys=None):
 is_img=image_job(r);dst=path(data,r['id'],is_img)
 if dst.is_file():return dst
 if not gcs_store.enabled(keys):return None
 uri=gcs_uri(r)
 b,obj=uri if uri else (None,media_object(r['id'],is_img))
 if not uri and not gcs_ready(data,obj,keys):return None
 gcs_store.download_to(obj,dst,bucket=b,keys=keys)
 return dst if dst.is_file() else None

def run_gcs_sync_once(data,db,keys=None):
 if not gcs_store.enabled(keys):return False
 with db_runtime.ro_ctx(data,db) as c:
  # 1) Pull H3 GPU direct-to-GCS deliveries once so media_sha, preview, thumb, and strip are generated.
  raw_gcs=c.execute("SELECT id,result,state,precision,seconds,media_sha FROM jobs WHERE state='done' AND media_sha IS NULL AND result LIKE 'gcs://%' ORDER BY created DESC LIMIT 4").fetchall()
 for r in raw_gcs:
  uri=gcs_uri(r)
  if not uri:continue
  b,obj=uri;is_img=image_job(r);dst=path(data,r['id'],is_img)
  try:
   if not dst.is_file():gcs_store.download_to(obj,dst,bucket=b,keys=keys)
   n=dst.stat().st_size
   with dst.open('rb') as f:
    if not (png_file(f,n) if is_img else video_file(f,n)):raise ValueError('Invalid GCS media')
    f.seek(0);sha=hashlib.file_digest(f,'sha256').hexdigest()
   with db() as c:
    c.execute("UPDATE jobs SET media_sha=? WHERE id=? AND media_sha IS NULL",(sha,r['id']))
   _mark_synced(data,obj)
   PREVIEW_WAKE.set()
   return True
  except Exception as e:
   dst.unlink(missing_ok=True)
   print('gcs ingest failed job=%s type=%s'%(r['id'],type(e).__name__),flush=True)
 cur_key,next_cur,rows=db_runtime.gcs_unsynced_fetch(data,db,limit=20)
 if not rows:
  db_runtime.gcs_cursor_set(cur_key,'');return False
 synced_ids=[]
 for r in rows:
  next_cur=r['id']
  if not r['media_sha']:continue
  is_img=image_job(r)
  items=[(path(data,r['id'],is_img),media_object(r['id'],is_img),'image/png' if is_img else 'video/mp4')]
  if not is_img:
   pv=preview_path(data,r);items.append((pv,'previews/'+pv.name,'video/mp4'))
   st=strip_path(data,r);items.append((st,'previews/'+st.name,'image/jpeg'))
  for sz in ('sm','lg'):
   tb=thumb_path(data,r,sz);items.append((tb,'previews/'+tb.name,'image/jpeg'))
  pending=[(fp,obj,ctype) for fp,obj,ctype in items if fp.is_file() and not gcs_ready(data,obj,keys)]
  if not pending:
   if any(gcs_ready(data,obj,keys) for _,obj,_ in items):synced_ids.append(r['id'])
   continue
  for fp,obj,ctype in pending:
   try:
    gcs_store.upload_file(fp,obj,content_type=ctype,keys=keys)
    _mark_synced(data,obj)
   except Exception as e:
    db_runtime.gcs_mark_synced(db,synced_ids);db_runtime.gcs_cursor_set(cur_key,next_cur)
    print('gcs upload failed obj=%s type=%s'%(obj,type(e).__name__),flush=True)
    return False
  synced_ids.append(r['id'])
  db_runtime.gcs_mark_synced(db,synced_ids);db_runtime.gcs_cursor_set(cur_key,next_cur)
  return True
 db_runtime.gcs_mark_synced(db,synced_ids)
 db_runtime.gcs_cursor_set(cur_key,next_cur if len(rows)==20 else '')
 return bool(synced_ids) and len(rows)==20

def evict_local_cache(data,db,keys=None,max_bytes=None):
 """Keep local media+previews hot cache bounded when GCS backup is active; never evict unsynced or active-job files."""
 if not gcs_store.enabled(keys):return 0
 cap=HOT_CACHE_MAX if max_bytes is None else int(max_bytes)
 if cap<=0:return 0
 files=[];total=0
 for sub in ('media','previews'):
  folder=data/sub
  if not folder.is_dir():continue
  for fp in folder.iterdir():
   if not fp.is_file() or fp.name.endswith('.part'):continue
   try:st=fp.stat()
   except OSError:continue
   total+=st.st_size
   files.append((max(st.st_atime,st.st_mtime),st.st_size,f'{sub}/{fp.name}',fp))
 if total<=cap:return 0
 with db_runtime.ro_ctx(data,db) as c:
  active={hashlib.sha256(r['id'].encode()).hexdigest() for r in c.execute("SELECT id FROM jobs WHERE state IN ('planning','queued','running')")}
 target=int(cap*0.9);evicted=0
 for _,sz,obj,fp in sorted(files,key=lambda x:x[0]):
  if total<=target:break
  if fp.name[:64] in active or not gcs_ready(data,obj,keys):continue
  try:
   fp.unlink(missing_ok=True);total-=sz;evicted+=1
  except OSError:pass
 return evicted

def run_gcs_sync(data,db,keys=None):
 last_evict=0.0
 while True:
  try:
   if gcs_store.enabled(keys) and run_gcs_sync_once(data,db,keys=keys):continue
   if gcs_store.enabled(keys) and time.monotonic()-last_evict>=60:
    last_evict=time.monotonic()
    evicted=evict_local_cache(data,db,keys=keys)
    if evicted:print('gcs hot-cache evicted=%d'%(evicted,),flush=True)
  except Exception as e:print('gcs sync failed:',type(e).__name__,flush=True)
  GCS_SYNC_WAKE.wait(12);GCS_SYNC_WAKE.clear()

def serve_bundle(h,jids,tokens,data,db,fail,valid_watch,keys=None):
 clean=[]
 for jid in jids:
  jid=(jid or '').strip()
  if re.fullmatch(r'[A-Za-z0-9_-]{1,120}',jid) and jid not in clean:clean.append(jid)
 if not clean or len(clean)>30:fail(400,'请选择 1 至 30 个作品打包下载')
 tok_map=dict(zip(jids,tokens)) if tokens else {}
 selected=[]
 with db() as c:
  try:visitor=h.visitor(c);has_session=True
  except Exception:visitor='__none__';has_session=False
  for jid in clean:
   r=c.execute('SELECT * FROM jobs WHERE id=?',(jid,)).fetchone()
   if not r or r['state']!='done' or not (driveid(r) or local(r)) or not ready(data,r,keys):continue
   allowed=(has_session and (visitor is None or r['visitor']==visitor)) or valid_watch(jid,tok_map.get(jid,''))
   if not allowed:continue
   selected.append(dict(r))
 if not selected:fail(404,'没有可打包下载的已完成作品')
 if not BUNDLE_SLOTS.acquire(blocking=False):fail(429,'正在打包其他作品，请稍后重试')
 tmp=None;total=0
 try:
  with tempfile.NamedTemporaryFile(prefix='bundle-',suffix='.zip',delete=False) as tf:
   tmp=Path(tf.name)
  with zipfile.ZipFile(tmp,'w',compression=zipfile.ZIP_STORED) as zf:
   for ix,r in enumerate(selected,1):
    is_img=image_job(r)
    fp=ensure_local(data,r,keys)
    if not fp or not fp.is_file():continue
    sz=fp.stat().st_size
    if total+sz>MAX:fail(413,'所选文件总大小超过 512 MiB，请分批打包下载')
    total+=sz
    ext='.png' if is_img else '.mp4'
    zf.write(fp,arcname=f'{ix:02d}-{download_name(r)}')
  if total==0:fail(404,'成片尚未就绪')
  size=tmp.stat().st_size
  h.send_response(200)
  h.send_header('Content-Type','application/zip')
  h.send_header('Content-Length',str(size))
  h.send_header('Content-Disposition',f'attachment; filename="{bundle_name(selected)}"')
  h.send_header('Cache-Control','private, no-store')
  h.send_header('X-Content-Type-Options','nosniff')
  h.end_headers()
  if h.command!='HEAD':
   with tmp.open('rb') as f:
    shutil.copyfileobj(f,h.wfile,262144)
 finally:
  if tmp:tmp.unlink(missing_ok=True)
  BUNDLE_SLOTS.release()

def _serve_local_accel(h,data,target,ctype,etag,cc,download_name=None,vary=None):
 if h.headers.get('X-H3-Accel-Local')!='1':return False
 try:
  rp=target.resolve()
  rel=rp.relative_to(data.resolve()).as_posix()
 except Exception:return False
 if not rel.startswith(('media/','previews/')) or '..' in rel or not re.fullmatch(r'(?:media|previews)/[A-Za-z0-9._-]+',rel):return False
 try:
  st=rp.stat()
  if not (st.st_mode&0o040):
   os.chmod(rp,0o640)
   st=rp.stat()
  if not (st.st_mode&0o040) or st.st_gid!=rp.parent.stat().st_gid:return False
 except OSError:return False
 h.send_response(200)
 h.send_header('X-Accel-Redirect','/_h3_local/'+rel)
 h.send_header('Content-Type',ctype);h.send_header('ETag',etag);h.send_header('Cache-Control',cc)
 if vary:h.send_header('Vary',vary)
 h.send_header('Accept-Ranges','bytes');h.send_header('X-Content-Type-Options','nosniff');h.send_header('Cross-Origin-Resource-Policy','same-origin')
 if download_name:h.send_header('Content-Disposition',f'attachment; filename="{download_name}"')
 h.send_header('Content-Length','0')
 h.end_headers()
 return True

def serve(h,jid,data,db,fail,watch_ok=False,preview=False,download=False,ver='',keys=None):
 with db() as c:
  visitor=None if watch_ok else h.visitor(c)
  r=c.execute('SELECT * FROM jobs WHERE id=?',(jid,)).fetchone()
  if not r or (visitor and r['visitor']!=visitor) or not (driveid(r) or local(r)) or not ready(data,r,keys):fail(404,'此成片尚未同步站内预览')
  etag='"'+(r['media_sha'] or r['id'])+'"'
 is_img=image_job(r)
 target=path(data,jid,is_img)
 cc='private, no-store'
 if preview:
  if preview_status(data,r,keys)!='ready':fail(409,'预览版准备中，高清原片可下载')
  target=preview_path(data,r);etag='"'+r['media_sha']+'-preview-v2"'
  cc=_cache_hdr(ver,r['media_sha'],'private, no-cache')
  if not h.headers.get('Range') and _etag_match(h.headers.get('If-None-Match'),etag):
   h.send_response(304);h.send_header('ETag',etag);h.send_header('Accept-Ranges','bytes');h.send_header('Cache-Control',cc);h.end_headers()
   return
  if not target.is_file() and gcs_store.enabled(keys):
   pv_obj='previews/'+target.name
   if gcs_ready(data,pv_obj,keys):
    if _serve_gcs(h,pv_obj,keys=keys,cc=cc):return
    gcs_store.download_to(pv_obj,target,keys=keys)
 elif not target.is_file() and gcs_store.enabled(keys):
  uri=gcs_uri(r)
  b,obj=uri if uri else (None,media_object(jid,is_img))
  if uri or gcs_ready(data,obj,keys):
   dl_name=download_name(r) if download else None
   if _serve_gcs(h,obj,bucket=b,keys=keys,download_name=dl_name,cc=cc):return
   gcs_store.download_to(obj,target,bucket=b,keys=keys)
 ctype='image/png' if is_img else 'video/mp4'
 dl_name=download_name(r) if download else None
 if _serve_local_accel(h,data,target,ctype,etag,cc,download_name=dl_name):return
 with open(target,'rb') as f:
  size=os.fstat(f.fileno()).st_size;first,last=0,size-1;partial=False
  ifr=h.headers.get('If-Range')
  raw=h.headers.get('Range') if (not ifr or _etag_match(ifr,etag)) else None
  if raw:
   m=re.fullmatch(r'bytes=(\d{0,18})-(\d{0,18})',raw)
   if m and any(m.groups()):
    a,b=m.groups()
    if a:first=int(a);last=min(last,int(b)) if b else last
    elif b:first=max(0,size-int(b))
   if not m or not any(m.groups()) or first>last or first>=size:
    return h.send(416,{'error':'无效的字节区间'},hdr={'Content-Range':f'bytes */{size}','Accept-Ranges':'bytes'})
   partial=True
  h.send_response(206 if partial else 200)
  h.send_header('Content-Type','image/png' if is_img else 'video/mp4');h.send_header('Accept-Ranges','bytes');h.send_header('Content-Length',str(last-first+1));h.send_header('ETag',etag)
  h.send_header('Cache-Control',cc);h.send_header('X-Content-Type-Options','nosniff');h.send_header('Cross-Origin-Resource-Policy','same-origin')
  if download:h.send_header('Content-Disposition',f'attachment; filename="{download_name(r)}"')
  if partial:h.send_header('Content-Range',f'bytes {first}-{last}/{size}')
  h.end_headers()
  if h.command=='HEAD':return
  f.seek(first);left=last-first+1
  try:
   while left:
    chunk=f.read(min(left,262144))
    if not chunk:break
    h.wfile.write(chunk);left-=len(chunk)
  except (BrokenPipeError,ConnectionResetError):pass

def serve_thumb(h,jid,data,db,fail,watch_ok=False,size='sm',ver='',keys=None):
 sz='lg' if size=='lg' else 'sm'
 acc=(h.headers.get('Accept') or '').lower()
 want_avif='image/avif' in acc
 want_webp='image/webp' in acc
 with db() as c:
  visitor=None if watch_ok else h.visitor(c)
  r=c.execute('SELECT * FROM jobs WHERE id=?',(jid,)).fetchone()
  if not r or (visitor and r['visitor']!=visitor) or not (driveid(r) or local(r)) or not ready(data,r,keys) or not r['media_sha']:fail(404,'缩略图尚未就绪')
  cc=_cache_hdr(ver,r['media_sha'],'private, max-age=86400')
 target=None;ctype='image/jpeg';etag='"'+r['media_sha']+'-thumb-'+sz+'"'
 if want_avif:
  av=thumb_path(data,r,sz,'avif')
  if _file_exists_fast(av):
   target=av;ctype='image/avif';etag='"'+r['media_sha']+'-thumb-'+sz+'-avif"'
  else:
   PREVIEW_WAKE.set()
   cc='private, max-age=60'
 if target is None and want_webp:
  wp=thumb_path(data,r,sz,'webp')
  if not _file_exists_fast(wp):wp=make_thumb(data,r,sz,'webp')
  if wp is not None and wp.is_file():
   target=wp;ctype='image/webp';etag='"'+r['media_sha']+'-thumb-'+sz+'-webp"'
 if _etag_match(h.headers.get('If-None-Match'),etag):
  h.send_response(304);h.send_header('ETag',etag);h.send_header('Cache-Control',cc);h.send_header('Vary','Accept');h.end_headers()
  return
 if target is None:
  target=thumb_path(data,r,sz,'jpg')
  if not _file_exists_fast(target) and gcs_store.enabled(keys):
   tb_obj='previews/'+target.name
   if gcs_ready(data,tb_obj,keys):
    if _serve_gcs(h,tb_obj,keys=keys,cc=cc):return
    gcs_store.download_to(tb_obj,target,keys=keys)
  if not target.is_file():
   target=make_thumb(data,r,sz,'jpg')
   if target is not None and gcs_store.enabled(keys):db_runtime.clear_gcs_synced(data,jid)
  if target is None:
   if image_job(r):
    target=path(data,jid,True);ctype='image/png'
   else:
    fail(404,'封面尚未就绪')
 if gcs_store.enabled(keys):GCS_SYNC_WAKE.set()
 if _serve_local_accel(h,data,target,ctype,etag,cc,vary='Accept'):return
 blob=target.read_bytes()
 h.send_response(200)
 h.send_header('Content-Type',ctype);h.send_header('Content-Length',str(len(blob)));h.send_header('ETag',etag)
 h.send_header('Cache-Control',cc);h.send_header('Vary','Accept');h.send_header('X-Content-Type-Options','nosniff');h.send_header('Cross-Origin-Resource-Policy','same-origin')
 h.end_headers()
 if h.command!='HEAD':
  try:h.wfile.write(blob)
  except (BrokenPipeError,ConnectionResetError):pass

def serve_strip(h,jid,data,db,fail,watch_ok=False,ver='',keys=None):
 with db() as c:
  visitor=None if watch_ok else h.visitor(c)
  r=c.execute('SELECT * FROM jobs WHERE id=?',(jid,)).fetchone()
  if not r or (visitor and r['visitor']!=visitor) or not (driveid(r) or local(r)) or not ready(data,r,keys) or not r['media_sha'] or image_job(r):fail(404,'关键帧速览尚未就绪')
  etag='"'+r['media_sha']+'-strip-v1"'
  cc=_cache_hdr(ver,r['media_sha'],'private, max-age=86400')
 if _etag_match(h.headers.get('If-None-Match'),etag):
  h.send_response(304);h.send_header('ETag',etag);h.send_header('Cache-Control',cc);h.end_headers()
  return
 target=strip_path(data,r)
 if not target.is_file() and gcs_store.enabled(keys):
  st_obj='previews/'+target.name
  if gcs_ready(data,st_obj,keys):
   if _serve_gcs(h,st_obj,keys=keys,cc=cc):return
   gcs_store.download_to(st_obj,target,keys=keys)
 if not target.is_file():
  target=make_strip(data,r)
  if target is not None and gcs_store.enabled(keys):db_runtime.clear_gcs_synced(data,jid)
 if target is None:fail(404,'关键帧速览尚未就绪')
 if gcs_store.enabled(keys):GCS_SYNC_WAKE.set()
 if _serve_local_accel(h,data,target,'image/jpeg',etag,cc):return
 blob=target.read_bytes()
 h.send_response(200)
 h.send_header('Content-Type','image/jpeg');h.send_header('Content-Length',str(len(blob)));h.send_header('ETag',etag)
 h.send_header('Cache-Control',cc);h.send_header('X-Content-Type-Options','nosniff');h.send_header('Cross-Origin-Resource-Policy','same-origin')
 h.end_headers()
 if h.command!='HEAD':
  try:h.wfile.write(blob)
  except (BrokenPipeError,ConnectionResetError):pass

# ---- Segment stitching and the seam check (Flow renders one clip per segment; the GPU path stitches on its worker) ----
FPS=24
EDGE_FADE=0.015  # seconds of audio micro-fade on outer edges & hard cuts to prevent clicks
SEAM_BLEND=1/FPS # 1-frame (41.7ms) synchronized visual xfade + audio acrossfade on continuous i2v joins

def _probe(path,entries,stream):
 o=subprocess.run(['ffprobe','-v','error','-select_streams',stream,'-show_entries',entries,'-of','default=nw=1:nk=1',str(path)],capture_output=True,text=True,check=True).stdout.split()
 return o

def stitch(clips,dest,continued):
 """Join clips in order into one MP4 with no visible or audible seam.
 On a continuous join (continued[i]), clip i opens with a copy of clip i-1's last frame, so we overlap that
 single frame via synchronized xfade + triangular acrossfade (melting tiny VAE exposure shifts & removing any
 audio silence dip while preserving exact total duration and A/V sync). Non-continued joins use a crisp cut
 with 15ms audio edge fade. Returns the join times (s)."""
 w,h=[int(x) for x in _probe(clips[0],'stream=width,height','v:0')[:2]]
 cmd=['ffmpeg','-y','-nostdin','-loglevel','error'];parts=[];times=[];durs=[];extra=len(clips)
 for p in clips:cmd+=['-i',str(p)]
 for i,p in enumerate(clips):
  vdur=float((_probe(p,'stream=duration','v:0') or _probe(p,'format=duration','v:0') or ['0'])[0])
  has_audio=bool(_probe(p,'stream=codec_type','a:0'))
  if not has_audio:cmd+=['-f','lavfi','-t',f'{vdur:.3f}','-i','anullsrc=r=48000:cl=stereo'];asrc=extra;extra+=1
  else:asrc=i
  # Only add edge fades where there is no crossfade on that boundary
  fade_in=not continued[i]
  fade_out=(i==len(clips)-1) or (not continued[i+1])
  af=f'[{asrc}:a]asetpts=PTS-STARTPTS,aresample=48000,aformat=channel_layouts=stereo,atrim=end={vdur:.5f}'
  if fade_in:af+=f',afade=t=in:d={EDGE_FADE}'
  if fade_out:af+=f',afade=t=out:st={max(vdur-EDGE_FADE,0):.5f}:d={EDGE_FADE}'
  parts.append(f'[{i}:v]setpts=PTS-STARTPTS,fps={FPS},settb=1/{FPS},scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p[v{i}]')
  parts.append(af+f'[a{i}]')
  durs.append(vdur)
 if len(clips)==1:
  v_out,a_out='v0','a0'
 else:
  v_cur,a_cur,cur_dur='v0','a0',durs[0]
  for i in range(1,len(clips)):
   nv,na=f'vx{i}',f'ax{i}'
   if continued[i] and cur_dur>SEAM_BLEND*2 and durs[i]>SEAM_BLEND*2:
    off=cur_dur-SEAM_BLEND
    times.append(off+SEAM_BLEND/2)
    parts.append(f'[{v_cur}][v{i}]xfade=transition=fade:duration={SEAM_BLEND:.6f}:offset={off:.6f},settb=1/{FPS}[{nv}]')
    parts.append(f'[{a_cur}][a{i}]acrossfade=d={SEAM_BLEND:.6f}:c1=tri:c2=tri[{na}]')
    cur_dur=off+durs[i]
   else:
    times.append(cur_dur)
    parts.append(f'[{v_cur}][{a_cur}][v{i}][a{i}]concat=n=2:v=1:a=1[vc{i}][{na}];[vc{i}]fps={FPS},settb=1/{FPS}[{nv}]')
    cur_dur+=durs[i]
   v_cur,a_cur=nv,na
  v_out,a_out=v_cur,a_cur
 cmd+=['-filter_complex',';'.join(parts),'-map',f'[{v_out}]','-map',f'[{a_out}]','-c:v','libx264','-preset','veryfast','-crf','18','-c:a','aac','-b:a','192k','-movflags','+faststart','-f','mp4',str(dest)]
 subprocess.run(cmd,check=True,capture_output=True)
 return times

def _frames(path,start,n,size=(64,36)):
 o=subprocess.run(['ffmpeg','-nostdin','-loglevel','error','-ss',f'{max(start,0):.4f}','-i',str(path),'-frames:v',str(n),'-vf',f'scale={size[0]}:{size[1]},format=gray','-f','rawvideo','-'],capture_output=True,check=True).stdout
 k=size[0]*size[1];return [o[i:i+k] for i in range(0,len(o)-k+1,k)]

def _diff(a,b):return sum(abs(x-y) for x,y in zip(a,b))/len(a)

JUMP_MIN=14.0    # mean grey-level change (0-255) between neighbouring frames that is never just motion
JUMP_RATIO=4.0   # ... and it must also stand out from the video's own frame-to-frame change

def extract_last_frame(mp4_path):
 """Extract the final frame of an MP4 as full-resolution PNG bytes plus a compact 240px JPEG data URL."""
 import base64
 png_bytes=b''
 for off in ('-0.12','-0.5','-1.5'):
  r=subprocess.run(
   ['ffmpeg','-nostdin','-v','error','-sseof',off,'-i',str(mp4_path),
    '-update','1','-frames:v','1','-f','image2pipe','-vcodec','png','pipe:1'],
   capture_output=True,timeout=20)
  if r.returncode==0 and len(r.stdout)>100 and r.stdout.startswith(b'\x89PNG\r\n\x1a\n'):
   png_bytes=r.stdout;break
 if not png_bytes:
  r=subprocess.run(
   ['ffmpeg','-nostdin','-v','error','-i',str(mp4_path),
    '-frames:v','1','-f','image2pipe','-vcodec','png','pipe:1'],
   capture_output=True,timeout=20)
  if r.returncode==0 and r.stdout.startswith(b'\x89PNG\r\n\x1a\n'):png_bytes=r.stdout
 if not png_bytes:raise ValueError('无法读取视频尾帧')
 thumb_b64=''
 tr=subprocess.run(
  ['ffmpeg','-nostdin','-v','error','-f','png_pipe','-i','pipe:0',
   '-vf',"scale='min(iw,240)':'min(ih,240)':force_original_aspect_ratio=decrease",
   '-frames:v','1','-f','image2pipe','-vcodec','mjpeg','-q:v','5','pipe:1'],
  input=png_bytes,capture_output=True,timeout=15)
 if tr.returncode==0 and len(tr.stdout)>100:
  thumb_b64='data:image/jpeg;base64,'+base64.b64encode(tr.stdout).decode('ascii')
 return png_bytes,thumb_b64

def _stream_sig(p):
 r=subprocess.run(
  ['ffprobe','-v','error','-show_entries',
   'format=duration:stream=codec_type,codec_name,width,height,pix_fmt,r_frame_rate,sample_rate,channels',
   '-of','json',str(p)],
  capture_output=True,text=True,check=True,timeout=20)
 d=json.loads(r.stdout)
 vs=next((s for s in d.get('streams',[]) if s.get('codec_type')=='video'),{})
 au=next((s for s in d.get('streams',[]) if s.get('codec_type')=='audio'),None)
 dur=float((d.get('format') or {}).get('duration') or 0)
 return {
  'v':(vs.get('codec_name'),int(vs.get('width') or 0),int(vs.get('height') or 0),vs.get('pix_fmt'),vs.get('r_frame_rate')),
  'a':(au.get('codec_name'),str(au.get('sample_rate') or ''),int(au.get('channels') or 0)) if au else None,
  'w':int(vs.get('width') or 0),'h':int(vs.get('height') or 0),'dur':dur,
 }

def stitch_lossless(clips,dest,crossfade=False):
 """Stitch multiple videos cleanly: true zero-reencode -c copy when all specs match (and no crossfade),
 otherwise visually lossless CRF 15 master at the highest clip resolution with 15ms audio micro-fades."""
 sigs=[_stream_sig(p) for p in clips]
 total_dur=sum(s['dur'] for s in sigs)
 same_spec=len(clips)>=2 and all(s['v']==sigs[0]['v'] and s['a']==sigs[0]['a'] for s in sigs[1:]) and sigs[0]['w']>0
 if same_spec and not crossfade:
  lst=Path(dest).with_suffix('.concat.txt')
  try:
   lst.write_text(''.join("file '"+str(Path(p).resolve()).replace("'","'\\''")+"'\n" for p in clips),encoding='utf-8')
   r=subprocess.run(
    ['ffmpeg','-y','-nostdin','-loglevel','error','-f','concat','-safe','0','-i',str(lst),
     '-map','0:v:0','-map','0:a:0?','-c','copy','-movflags','+faststart','-f','mp4',str(dest)],
    capture_output=True,timeout=120)
   if r.returncode==0 and Path(dest).is_file() and Path(dest).stat().st_size>1024:
    with Path(dest).open('rb') as f:
     if video_file(f,Path(dest).stat().st_size):
      return {'mode':'stream_copy','duration':round(total_dur,2),'w':sigs[0]['w'],'h':sigs[0]['h']}
  finally:
   lst.unlink(missing_ok=True)
 # Mixed-resolution or crossfade fallback: preserve highest resolution & orientation at visually lossless CRF 15.
 port=sigs[0]['h']>sigs[0]['w']
 best=max(sigs,key=lambda s:s['w']*s['h'])
 tw,th=best['w'] or 1280,best['h'] or 720
 if port and tw>th:tw,th=th,tw
 elif not port and th>tw:tw,th=th,tw
 tw=max(2,(tw//2)*2);th=max(2,(th//2)*2)
 cmd=['ffmpeg','-y','-nostdin','-loglevel','error'];parts=[];extra=len(clips);durs=[]
 for p in clips:cmd+=['-i',str(p)]
 for i,s in enumerate(sigs):
  vdur=max(0.2,s['dur'])
  if s['a'] is None:
   cmd+=['-f','lavfi','-t',f'{vdur:.3f}','-i','anullsrc=r=48000:cl=stereo'];asrc=extra;extra+=1
  else:asrc=i
  af=f'[{asrc}:a]asetpts=PTS-STARTPTS,aresample=48000,aformat=channel_layouts=stereo,atrim=end={vdur:.5f}'
  if not crossfade or i==0:af+=f',afade=t=in:d={EDGE_FADE}'
  if not crossfade or i==len(clips)-1:af+=f',afade=t=out:st={max(vdur-EDGE_FADE,0):.5f}:d={EDGE_FADE}'
  parts.append(f'[{i}:v]setpts=PTS-STARTPTS,fps={FPS},settb=1/{FPS},scale={tw}:{th}:force_original_aspect_ratio=decrease,pad={tw}:{th}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p[v{i}]')
  parts.append(af+f'[a{i}]');durs.append(vdur)
 v_cur,a_cur,cur_dur='v0','a0',durs[0]
 xf=0.25
 for i in range(1,len(clips)):
  nv,na=f'vx{i}',f'ax{i}'
  if crossfade and cur_dur>xf*2 and durs[i]>xf*2:
   off=cur_dur-xf
   parts.append(f'[{v_cur}][v{i}]xfade=transition=fade:duration={xf:.4f}:offset={off:.4f},settb=1/{FPS}[{nv}]')
   parts.append(f'[{a_cur}][a{i}]acrossfade=d={xf:.4f}:c1=tri:c2=tri[{na}]')
   cur_dur=off+durs[i]
  else:
   parts.append(f'[{v_cur}][{a_cur}][v{i}][a{i}]concat=n=2:v=1:a=1[vc{i}][{na}];[vc{i}]fps={FPS},settb=1/{FPS}[{nv}]')
   cur_dur+=durs[i]
  v_cur,a_cur=nv,na
 cmd+=['-filter_complex',';'.join(parts),'-map',f'[{v_cur}]','-map',f'[{a_cur}]',
       '-c:v','libx264','-preset','fast','-crf','15','-c:a','aac','-b:a','256k','-movflags','+faststart','-f','mp4',str(dest)]
 subprocess.run(cmd,check=True,capture_output=True,timeout=300)
 return {'mode':'crf15_master','duration':round(cur_dur,2),'w':tw,'h':th}

def join_report(path,times):
 """Check every join of the final video for a visible jump. Compares each pair of neighbouring frames around the join with the
 video's own typical frame-to-frame change. Returns {'joins':[{'t','diff'}],'baseline','jumps':[join numbers],'ok'}."""
 end=float(_probe(path,'format=duration','v:0')[0])
 mids=[(a+b)/2 for a,b in zip([0.0]+times,times+[end])]   # middle of every segment: motion with no join nearby
 base=[]
 for m in mids:
  f=_frames(path,m,5);base+=[_diff(a,b) for a,b in zip(f,f[1:])]
 baseline=sorted(base)[len(base)//2] if base else 0.0
 joins=[]
 for t in times:
  f=_frames(path,t-3/FPS,7);joins.append({'t':round(t,2),'diff':round(max((_diff(a,b) for a,b in zip(f,f[1:])),default=0.0),2)})
 jumps=[i+1 for i,j in enumerate(joins) if j['diff']>max(JUMP_MIN,JUMP_RATIO*baseline)]
 return {'joins':joins,'baseline':round(baseline,2),'jumps':jumps,'ok':not jumps}
