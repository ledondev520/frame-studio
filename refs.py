"""Reference images for Flow image-to-video, reference-to-video and image-to-image. Owner-only uploads, private files, no public URLs."""
import os, re, secrets, time
MAX=32*1024*1024
SIGNATURES={b'\x89PNG\r\n\x1a\n':'png',b'\xff\xd8\xff':'jpg'}
def save_bytes(body,data,fail):
 if not 0<len(body)<=MAX:fail(413,'参考图需小于 32 MB')
 ext=next((e for sig,e in SIGNATURES.items() if body.startswith(sig)),None)
 if not ext:fail(415,'参考图需要 PNG 或 JPEG')
 folder=data/'refs';folder.mkdir(mode=0o700,exist_ok=True)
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
def purge(data,days=30):
 for f in (data/'refs').glob('*'):
  if f.stat().st_mtime<time.time()-days*86400:f.unlink(missing_ok=True)
