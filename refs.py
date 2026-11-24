"""Reference images for Flow image-to-video, reference-to-video and image-to-image. Private files, 1-day retention, no public URLs."""
import os, re, secrets, shutil, time
MAX=32*1024*1024
RETENTION_DAYS=1
MIN_FREE_BYTES=5*1024**3
MAX_DIR_BYTES=2*1024**3
EVICT_TRIGGER_BYTES=int(MAX_DIR_BYTES*0.9)
EVICT_TARGET_BYTES=int(MAX_DIR_BYTES*0.5)
SIGNATURES={b'\x89PNG\r\n\x1a\n':'png',b'\xff\xd8\xff':'jpg'}
def _scan(folder):
 items=[];total=0
 for f in folder.iterdir():
  if not f.is_file():continue
  try:st=f.stat()
  except OSError:continue
  total+=st.st_size;items.append((st.st_mtime,st.st_size,f))
 return total,items
def _reclaim(data,incoming,keep=None):
 """Auto-evict oldest non-active refs once dir hits 90% cap (1.8 GB) or disk free < 5 GB; never reject uploads."""
 folder=data/'refs'
 total,items=_scan(folder)
 free=shutil.disk_usage(folder).free
 need_dir=total+incoming>=EVICT_TRIGGER_BYTES
 need_disk=free<MIN_FREE_BYTES+incoming
 if not (need_dir or need_disk):return []
 removed=purge(data,days=RETENTION_DAYS,keep=keep)
 total,items=_scan(folder)
 free=shutil.disk_usage(folder).free
 if total+incoming<EVICT_TRIGGER_BYTES and free>=MIN_FREE_BYTES+incoming:
  return removed
 protected=set(keep or ())
 target_dir=min(EVICT_TARGET_BYTES,max(0,MAX_DIR_BYTES-incoming))
 for _,sz,f in sorted(items,key=lambda x:x[0]):
  if total+incoming<=target_dir and free>=MIN_FREE_BYTES+incoming:break
  if f.stem in protected:continue
  try:
   f.unlink(missing_ok=True);total-=sz;free+=sz;removed.append(f.stem)
  except OSError:pass
 return removed
def save_bytes(body,data,fail,keep=None):
 if not 0<len(body)<=MAX:fail(413,'参考图需小于 32 MB')
 ext=next((e for sig,e in SIGNATURES.items() if body.startswith(sig)),None)
 if not ext:fail(415,'参考图需要 PNG 或 JPEG')
 folder=data/'refs';folder.mkdir(mode=0o700,exist_ok=True)
 _reclaim(data,len(body),keep=keep)
 rid=secrets.token_hex(16)
 with os.fdopen(os.open(folder/f'{rid}.{ext}',os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),'wb') as f:f.write(body)
 return {'id':rid,'bytes':len(body)}
def save(handler,data,fail,keep=None):
 n=int(handler.headers.get('Content-Length') or '0')
 if not 0<n<=MAX:fail(413,'参考图需小于 32 MB')
 return save_bytes(handler.rfile.read(n),data,fail,keep=keep)
def copy_file(source,data,fail,keep=None):
 if not source or not source.is_file():fail(404,'原图文件不存在')
 return save_bytes(source.read_bytes(),data,fail,keep=keep)
def path(data,rid):
 return next(iter((data/'refs').glob(rid+'.*')),None) if isinstance(rid,str) and re.fullmatch(r'[a-f0-9]{32}',rid) else None
def purge(data,days=RETENTION_DAYS,keep=None):
 folder=data/'refs'
 if not folder.is_dir():return []
 cutoff=time.time()-days*86400;protected=set(keep or ());removed=[]
 for f in folder.glob('*'):
  if f.stem in protected:continue
  try:
   if f.stat().st_mtime<cutoff:
    f.unlink(missing_ok=True);removed.append(f.stem)
  except OSError:pass
 return removed
