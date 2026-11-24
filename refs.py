"""Reference images for Flow image-to-video, reference-to-video and image-to-image. Private files, 1-day retention, no public URLs."""
import os, re, secrets, shutil, time
MAX=32*1024*1024
RETENTION_DAYS=1
MIN_FREE_BYTES=5*1024**3
MAX_DIR_BYTES=2*1024**3
SIGNATURES={b'\x89PNG\r\n\x1a\n':'png',b'\xff\xd8\xff':'jpg'}
def _dir_size(folder):
 total=0
 for f in folder.iterdir():
  try:total+=f.stat().st_size
  except OSError:pass
 return total
def save_bytes(body,data,fail):
 if not 0<len(body)<=MAX:fail(413,'参考图需小于 32 MB')
 ext=next((e for sig,e in SIGNATURES.items() if body.startswith(sig)),None)
 if not ext:fail(415,'参考图需要 PNG 或 JPEG')
 folder=data/'refs';folder.mkdir(mode=0o700,exist_ok=True)
 if shutil.disk_usage(folder).free<MIN_FREE_BYTES+len(body):fail(507,'服务器磁盘空间不足，请稍后再试')
 if _dir_size(folder)+len(body)>MAX_DIR_BYTES:
  purge(data,days=RETENTION_DAYS)
  if _dir_size(folder)+len(body)>MAX_DIR_BYTES:fail(507,'参考图临时缓存已满，请稍后再试')
 rid=secrets.token_hex(16)
 with os.fdopen(os.open(folder/f'{rid}.{ext}',os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),'wb') as f:f.write(body)
 return {'id':rid,'bytes':len(body)}
def save(handler,data,fail):
 n=int(handler.headers.get('Content-Length') or '0')
 if not 0<n<=MAX:fail(413,'参考图需小于 32 MB')
 return save_bytes(handler.rfile.read(n),data,fail)
def copy_file(source,data,fail):
 if not source or not source.is_file():fail(404,'原图文件不存在')
 return save_bytes(source.read_bytes(),data,fail)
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
