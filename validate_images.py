"""Image creation (served by Flow), Hydrogen validation and private PNG delivery without paid calls or a Google account."""
import hashlib, io, json, tempfile, threading, urllib.request, urllib.error, uuid, zlib, struct
from pathlib import Path
from http.server import ThreadingHTTPServer
import server

def run():
 with tempfile.TemporaryDirectory() as tmp:
  server.DATA=server.KEYS=Path(tmp);server.setup()
  (server.KEYS/'worker-key').write_text('image-test-only')
  http=ThreadingHTTPServer(('127.0.0.1',0),server.Handler)
  server.ORIGIN=f'http://127.0.0.1:{http.server_port}'
  threading.Thread(target=http.serve_forever,daemon=True).start()
  def req(p,d=None,cookie='',status=200,method=None,headers=None):
   hdr={'Origin':server.ORIGIN,'Content-Type':'application/json','Cookie':cookie,**(headers or {})}
   data=d if isinstance(d,bytes) else json.dumps(d).encode() if d is not None else None
   try:r=urllib.request.urlopen(urllib.request.Request(server.ORIGIN+'/api/'+p,data=data,headers=hdr,method=method),timeout=5)
   except urllib.error.HTTPError as e:r=e
   raw=r.read();assert r.code==status,(p,r.code,raw)
   return (json.loads(raw) if 'json' in r.headers.get('Content-Type','') else raw),r.headers
  try:
   cookie=req('state')[1]['Set-Cookie'].split(';')[0];other=req('state')[1]['Set-Cookie'].split(';')[0]
   req('create',{'kind':'image','prompt':'x','request_id':uuid.uuid4().hex},cookie,status=503)   # no GPU fallback: Flow offline means unavailable
   with server.db() as c:c.execute("INSERT INTO flow_status(id,seen,auth,model,image_model,cap,message) VALUES(1,?,1,'Flow Omni 1.2 Flash','Flow Nano Banana 2.1',100,'')",(server.now(),))
   data={'kind':'image','prompt':'清晨山间的茶馆，招牌写“山间茶事”','request_id':uuid.uuid4().hex}
   j=req('create',data,cookie)[0]['job'];assert j['kind']=='image' and j['seconds']==0 and j['aspect']=='landscape' and j['renderer']=='flow'
   assert req('create',data,cookie)[0]['job']['id']==j['id']
   req('create',{**data,'aspect':'portrait'},cookie,status=409)
   req('create',{**data,'aspect':'bad'},cookie,status=400)
   j_auto=req('create',{'kind':'image','prompt':'手机竖屏绿茶海报','aspect':'auto','direct':True,'request_id':uuid.uuid4().hex},cookie)[0]['job']
   assert j_auto['aspect']=='portrait',j_auto
   j_vauto=req('create',{'kind':'video','prompt':'晨雾茶园','seconds':10,'aspect':'auto','request_id':uuid.uuid4().hex},cookie)[0]['job']
   assert j_vauto['aspect']=='auto',j_vauto
   j_vport=req('create',{'kind':'video','prompt':'晨雾茶园','seconds':10,'aspect':'portrait','request_id':uuid.uuid4().hex},cookie)[0]['job']
   assert j_vport['aspect']=='portrait',j_vport
   with server.db() as c:c.execute('DELETE FROM jobs WHERE id IN (?,?,?)',(j_auto['id'],j_vauto['id'],j_vport['id']))
   req('creation/'+j['id'],cookie=other,status=404)
   with server.db() as c:
    c.execute("UPDATE jobs SET state='queued',shots=?,quality='standard',audio_mode='original' WHERE id=?",(json.dumps([{'prompt':'茶馆','h3_prompt':'A quiet teahouse','width':2048,'height':1536,'seconds':0}]),j['id']))
    assert server.fleet.need(c,server.now())==[],'images never ask for a GPU'
   def chunk(k,b):return struct.pack('>I',len(b))+k+b+struct.pack('>I',zlib.crc32(k+b))
   png=b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('>IIBBBBB',1,1,8,2,0,0,0))+chunk(b'IDAT',zlib.compress(b'\0\xff\0\0'))+chunk(b'IEND',b'')
   job={'id':j['id']}   # what flow_worker.finish() leaves behind (covered end to end in validate_flow.py)
   server.media.path(server.DATA,j['id'],True).write_bytes(png)
   with server.db() as c:c.execute("UPDATE jobs SET state='done',media_sha=? WHERE id=?",(hashlib.sha256(png).hexdigest(),j['id']))
   req('media/'+job['id'],cookie=other,status=404)
   saved,h=req('media/'+job['id'],cookie=cookie);assert saved==png and h['Content-Type']=='image/png'
   assert req('media/'+job['id']+'?token='+j['watch_token'])[0]==png
   assert req('creation/'+j['id'],cookie=cookie)[0]['job']['media_ready']
   with server.db() as c:
    irow=c.execute('SELECT id,media_sha,precision,seconds FROM jobs WHERE id=?',(j['id'],)).fetchone()
   server.media.run_preview_once(server.DATA,server.db)
   assert not server.media.preview_path(server.DATA,irow).exists(), 'PNG must not enter video transcoding'
   assert not server.media.preview_path(server.DATA,irow).with_suffix('.failed').exists(), 'PNG must not enter video transcoding'
   assert not server.media.strip_path(server.DATA,irow).exists(), 'PNG must not create video strip'
   assert server.media.preview_status(server.DATA,irow) is None, 'PNG must not report video preview status'
   req('preview/'+job['id'],cookie=cookie,status=409)
   downloaded,head=req('media/'+job['id']+'?download=1',cookie=cookie)
   assert downloaded==png and '.png' in head['Content-Disposition']
   with server.db() as c:
    vis=c.execute('SELECT visitor FROM jobs WHERE id=?',(j['id'],)).fetchone()[0]
    for i in range(95):
     c.execute("INSERT INTO jobs(id,visitor,brief,prompt,seconds,state,shots,precision,created,updated) VALUES(?,?,?,?,15,'done','[]','quantized',?,?)",(f'vid-{i:03d}',vis,f'视频 {i}',f'视频 {i}',server.now()+i+10,server.now()+i+10))
   st=req('state',cookie=cookie)[0]
   assert st['job_totals']=={'video':95,'image':1},st['job_totals']
   assert any(x['id']==j['id'] and x['kind']=='image' for x in st['jobs']),'Video jobs must never crowd out image jobs'
   from image_director import validate, _extract_result
   for aspect,size in {'landscape':(2048,1536),'portrait':(1536,2048),'square':(2048,2048)}.items():
    shot=validate({'description':'茶馆','prompt':'A detailed visual scene. '*15},aspect)['shots'][0]
    assert (shot['width'],shot['height'])==size
   auto_res=_extract_result(['竖屏茶饮','A detailed vertical scene. '*15,'tea-bottle','portrait'],'auto','茶饮')
   assert auto_res['aspect']=='portrait' and (auto_res['shots'][0]['width'],auto_res['shots'][0]['height'])==(1536,2048)
   for bad in ({},{'description':'茶馆','prompt':'short'},{'description':'茶馆','prompt':42}):
    try:validate(bad,'square')
    except ValueError:pass
    else:raise AssertionError('Invalid Hydrogen output accepted')
   print('PASS image create/idempotency, Flow routing without GPU demand, private PNG delivery, visitor isolation, watch access, independent media quotas, Hydrogen schema')
  finally:http.shutdown();http.server_close()

if __name__=='__main__':run()
