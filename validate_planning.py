"""Partial image text and independent image/video planning, with no paid calls."""
import contextlib,io,json,tempfile,threading,time
from pathlib import Path
from unittest.mock import patch
import director,image_director,server

def streaming():
 description='山间茶馆\n门牌写着“山间茶事”，窗内灯光温暖。'
 prompt='A wooden teahouse with a sign reading "山间茶事". '+ 'Soft dawn light and wet stone textures. '*10
 raw=json.dumps([description,prompt],ensure_ascii=True)
 chunks=[raw[:13],raw[13:48],raw[48:100],raw[100:180],raw[180:]]
 events=[{'candidates':[{'content':{'parts':[{'text':'private thought fixture','thought':True}]}}]}]+[{'candidates':[{'content':{'parts':[{'text':x}]}}]} for x in chunks]
 wire=b''.join(b'data: '+json.dumps(e).encode()+b'\n\n' for e in events)
 seen=[];requests=[]
 with tempfile.TemporaryDirectory() as tmp:
  keys=Path(tmp);(keys/'vertex-api-key').write_text('test-only')
  def response(req,**kw):requests.append(req);return io.BytesIO(wire)
  # The production deployer can run this twice within the prompt cache TTL.
  # A streaming test needs a cold, private cache and must never write its fixture to the site.
  with patch.object(server,'DATA',keys/'data'),patch.object(server,'KEYS',keys):
   server.setup()
   image_director.clear_cache()
   with patch('urllib.request.urlopen',side_effect=response):result=image_director.plan({'prompt':'山间茶馆','aspect':'square'},keys,server.fail,seen.append)
 assert result['model']=='gemini-4-hydrogen'
 assert result['shots'][0]['prompt']==description and result['shots'][0]['h3_prompt']==prompt.strip()
 assert len(seen)>=3 and seen[0][0]!=description and seen[-1]==[description,prompt],seen
 assert any(len(x)>1 and x[1]!=prompt for x in seen)
 assert all('private thought fixture' not in str(x) for x in seen)
 assert ':streamGenerateContent?alt=sse' in requests[0].full_url and '/gemini-4-hydrogen:' in requests[0].full_url
 assert json.loads(requests[0].data)['generationConfig']['thinkingConfig']=={'thinkingLevel':'MEDIUM'}
 print('PASS Hydrogen MEDIUM SSE, partial Chinese/English, escaped text, thought filtering and final validation')

def independent(slow_image):
 with tempfile.TemporaryDirectory() as tmp:
  server.DATA=server.KEYS=Path(tmp);server.setup()
  with server.db() as c:
   for image in (False,True):
    c.execute("INSERT INTO jobs(id,prompt,precision,seconds,state,shots,aspect,created) VALUES(?,?,?,?,'planning','[]','square',?)",('image' if image else 'video','test','image-bf16' if image else 'quantized',0 if image else 15,1 if image==slow_image else 2))
  release=threading.Event();slow_started=threading.Event();stop=threading.Event();calls=[];errors=[]
  original_db=server.db
  @contextlib.contextmanager
  def checked_db():
   if stop.is_set():raise SystemExit()
   with original_db() as c:yield c
  def plan(image,d,keys,fail,emit=None):
   assert (d['precision']=='image-bf16')==image;calls.append(d['id'])
   assert emit is not None
   emit(['画面正在写','English prompt in progress'] if image else ['视频分镜正在写'])
   if image==slow_image:slow_started.set();assert release.wait(4),'test release timed out'
   return {'model':'image-model' if image else 'video-model','route':'image' if image else 'story','quality':'standard','shots':[{'prompt':'finished','seconds':0 if image else 15}]}
  def thread(image):
   try:server.run_planner(image)
   except SystemExit:pass
   except BaseException as e:errors.append(e)
  threads=[threading.Thread(target=thread,args=(image,),daemon=True) for image in (False,True)]
  try:
   with patch.object(server,'db',checked_db),patch.object(image_director,'plan',side_effect=lambda *a,**kw:plan(True,*a,**kw)),patch.object(director,'plan',side_effect=lambda *a,**kw:plan(False,*a,**kw)):
    for t in threads:t.start()
    assert slow_started.wait(2),errors
    fast='video' if slow_image else 'image';slow='image' if slow_image else 'video'
    deadline=time.monotonic()+2
    while time.monotonic()<deadline:
     with original_db() as c:rows={r['id']:dict(r) for r in c.execute('SELECT * FROM jobs')}
     if rows[fast]['state']=='queued':break
     time.sleep(.01)
    assert rows[fast]['state']=='queued' and rows[slow]['state']=='planning',rows
    partial=json.loads(rows[slow]['shots']);assert partial and partial[0]['prompt']!='finished'
    if slow_image:assert partial[0]['h3_prompt']=='English prompt in progress'
    release.set()
    deadline=time.monotonic()+2
    while time.monotonic()<deadline:
     with original_db() as c:states=[r[0] for r in c.execute('SELECT state FROM jobs')]
     if states==['queued','queued']:break
     time.sleep(.01)
    assert states==['queued','queued'] and sorted(calls)==['image','video'] and not errors,(states,calls,errors)
    stop.set();server.plan_wake.set()
    for t in threads:t.join(3)
  finally:
   release.set();stop.set();server.plan_wake.set()
   for t in threads:t.join(3)
  assert not any(t.is_alive() for t in threads)
 print('PASS '+('image' if slow_image else 'video')+' planning cannot block the other queue; partial text survives before completion')

def safety_and_recovery():
 import h3_guidance
 # 1. Safety block (promptFeedback.blockReason / finishReason SAFETY / model refusal) fails fast with 422 without wasting retries.
 for blocked_event in (
  {'promptFeedback':{'blockReason':'PROHIBITED_CONTENT'}},
  {'candidates':[{'finishReason':'SAFETY','content':{'parts':[]}}]},
  {'candidates':[{'finishReason':'STOP','content':{'parts':[{'text':json.dumps(['抱歉，我无法为您生成涉及露骨脱衣舞内容的分镜。'],ensure_ascii=False)}]}}]},
 ):
  calls=[]
  wire=b'data: '+json.dumps(blocked_event).encode()+b'\n\n'
  with tempfile.TemporaryDirectory() as tmp:
   keys=Path(tmp);(keys/'vertex-api-key').write_text('test-only')
   def resp(req,**kw):calls.append(req);return io.BytesIO(wire)
   try:
    with patch('urllib.request.urlopen',side_effect=resp):
     director.plan({'prompt':'测试敏感提示词','seconds':15},keys,server.fail,lambda *_:None)
   except server.Problem as exc:
    assert exc.code==422 and '安全策略限制' in str(exc), (exc.code, str(exc))
   else:
    raise AssertionError('Expected BlockedError -> 422')
  assert len(calls)==1, f'Safety block should not waste retries, got {len(calls)} calls'

 # Hydrogen safety block also fast-fails in 1 call with 422.
 img_calls=[]
 with tempfile.TemporaryDirectory() as tmp:
  keys=Path(tmp);(keys/'vertex-api-key').write_text('test-only')
  def img_resp(req,**kw):img_calls.append(req);return io.BytesIO(b'data: {"promptFeedback":{"blockReason":"SAFETY"}}\n\n')
  try:
   with patch('urllib.request.urlopen',side_effect=img_resp):
    image_director.plan({'prompt':'测试敏感生图','aspect':'square'},keys,server.fail,lambda *_:None)
  except server.Problem as exc:
   assert exc.code==422 and '安全策略限制' in str(exc)
  else:
   raise AssertionError('Expected image BlockedError -> 422')
 assert len(img_calls)==1

 # 2. Tolerant h3_guidance.unpack handles [CUT] before seconds, 's'/'秒' suffix, omitted 4th BGM field, and copied section headers.
 s1=h3_guidance.unpack('8s|女孩推门进入病房|||integrated_multimodal_description: [Shot 1] A young woman opens the door.|||overall_soundscape: Quiet room tone and footsteps.',0,'story',True)
 assert s1['seconds']==8 and s1['prompt']=='女孩推门进入病房' and s1['h3_prompt'].endswith('non_diegetic_music: N/A')
 s2=h3_guidance.unpack('[CUT] 7秒|老人微笑醒来|||[Shot 2] An elderly patient wakes up and smiles.|||Soft breathing.|||non_diegetic_music: Gentle piano.',1,'story',True)
 assert s2['seconds']==7 and s2.get('cut') is True and s2['prompt']=='老人微笑醒来'

 # 3. Transient SSE stream error + MAX_TOKENS truncation + minor duration drift self-repair cleanly, and optional hd|slug parses cleanly.
 valid_arr=['STORY','HD|tea-pour',
  '8s|第一镜中文|||A calm wide shot of a sunlit courtyard.|||Birds chirping softly.',
  '[CUT] 6秒|第二镜中文|||Close-up of tea pouring into a ceramic cup.|||Warm water pouring|||N/A']
 attempt_Payloads=[
  b'data: {"error":{"code":503,"status":"UNAVAILABLE"}}\n\n',
  b'data: '+json.dumps({'candidates':[{'finishReason':'MAX_TOKENS','content':{'parts':[{'text':'["story","hd","15|半截'}]}}]}).encode()+b'\n\n',
  b'data: '+json.dumps({'candidates':[{'finishReason':'STOP','content':{'parts':[{'text':json.dumps(valid_arr,ensure_ascii=False)}]}}]}).encode()+b'\n\n',
 ]
 seen_bodies=[]
 with tempfile.TemporaryDirectory() as tmp:
  keys=Path(tmp);(keys/'vertex-api-key').write_text('test-only')
  def seq_resp(req,**kw):
   seen_bodies.append(json.loads(req.data))
   return io.BytesIO(attempt_Payloads[len(seen_bodies)-1])
  with patch('urllib.request.urlopen',side_effect=seq_resp),patch('director.time.sleep'):
   out=director.plan({'id':'job123','prompt':'清晨茶馆泡茶','seconds':15},keys,server.fail,lambda *_:None)
 assert len(seen_bodies)==3
 assert seen_bodies[0]['generationConfig']['thinkingConfig']=={'thinkingLevel':'MEDIUM'}
 assert seen_bodies[2]['generationConfig']['maxOutputTokens']>seen_bodies[1]['generationConfig']['maxOutputTokens']
 assert out['model']=='gemini-4-hydrogen' and out['route']=='story' and out['quality']=='hd' and out.get('slug')=='tea-pour' and sum(x['seconds'] for x in out['shots'])==15
 img_with_slug=image_director.validate({'description':'茶馆','prompt':'A detailed wooden mountain teahouse in dawn mist. '*6,'slug':'Tea House!'},'landscape')
 assert img_with_slug.get('slug')=='tea-house',img_with_slug
 # 4. run_planner degrades 503/429 (e.g. Hydrogen 429) to queued direct-fallback instead of killing the job, while 422 safety still fails.
 with tempfile.TemporaryDirectory() as tmp:
  server.DATA=server.KEYS=Path(tmp);server.setup()
  with server.db() as c:
   c.execute("INSERT INTO jobs(id,brief,prompt,precision,seconds,state,shots,aspect,renderer,engine,created) VALUES('img429','暗黑厨房蓝猫','暗黑厨房蓝猫','image-bf16',0,'planning','[]','landscape','flow','auto',1)")
   c.execute("INSERT INTO jobs(id,brief,prompt,precision,seconds,state,shots,aspect,renderer,engine,created) VALUES('img422','违规词','违规词','image-bf16',0,'planning','[]','landscape','flow','auto',2)")
  stop=threading.Event()
  orig_db=server.db
  @contextlib.contextmanager
  def cdb():
   if stop.is_set():raise SystemExit()
   with orig_db() as c:yield c
  def fake_plan(d,keys,fail,emit=None):
   if d['id']=='img429':fail(503,'Hydrogen 请求未成功（429），请稍后重试。')
   fail(422,'创意触发了模型安全策略限制')
  def run_one():
   try:server.run_planner(True)
   except SystemExit:pass
  t=threading.Thread(target=run_one,daemon=True)
  with patch.object(server,'db',cdb),patch.object(image_director,'plan',side_effect=fake_plan):
   t.start()
   dl=time.monotonic()+3
   while time.monotonic()<dl:
    with orig_db() as c:rows={r['id']:dict(r) for r in c.execute('SELECT id,state,director_model,note FROM jobs')}
    if rows['img429']['state']!='planning' and rows['img422']['state']!='planning':break
    time.sleep(.02)
   stop.set();server.plan_wake.set();t.join(2)
  assert rows['img429']['state']=='queued' and rows['img429']['director_model']=='direct-fallback' and '限流' in (rows['img429']['note'] or ''),rows
  assert rows['img422']['state']=='failed',rows
 # 5. Multimodal reference photo injection in director.plan + inspire_fast.safe_rewrite.
 import inspire_fast, refs as refs_mod
 with tempfile.TemporaryDirectory() as tmp:
  root=Path(tmp);(root/'vertex-api-key').write_text('test-only')
  png_bytes=b'\x89PNG\r\n\x1a\n'+b'\x00'*32
  rid=refs_mod.save_bytes(png_bytes,root,server.fail)['id']
  seen_ref_bodies=[]
  valid_flow=['story','hd|family-moment','10s|客厅父女相视而笑|||Father and daughter smiling in sunlit living room.|||Gentle laughter.|||N/A']
  def ref_resp(req,**kw):
   seen_ref_bodies.append(json.loads(req.data))
   return io.BytesIO(b'data: '+json.dumps({'candidates':[{'finishReason':'STOP','content':{'parts':[{'text':json.dumps(valid_flow,ensure_ascii=False)}]}}]}).encode()+b'\n\n')
  with patch('urllib.request.urlopen',side_effect=ref_resp):
   res_ref=director.plan({'prompt':'父女温馨瞬间','seconds':10,'renderer':'flow','refs':json.dumps([rid])},root,server.fail,lambda *_:None,data=root)
  parts_sent=seen_ref_bodies[0]['contents'][0]['parts']
  assert any(isinstance(p,dict) and p.get('inlineData',{}).get('mimeType')=='image/png' for p in parts_sent),parts_sent
  assert '参考图人物与主体绝对锁定' in json.dumps(parts_sent,ensure_ascii=False)
  assert res_ref['shots'][0]['refs']==[rid]
  seen_rw=[]
  def fake_rw(keys,body,**kw):
   seen_rw.append(body)
   return ({'diagnosis':'上次仍保留床垫与幼童近景触发输出风控','prompt':'阳光客厅餐桌上父女双手共扶水平尺气泡归中','hook_line':'这把尺子说，爸爸的心全偏向你。','summary':'改用明亮客厅器物与手部特写','drop_media':True},{'provider':'gemini','model':'gemini-3.8-flash'})
  with patch('inspire_fast._call_fast_json',side_effect=fake_rw):
   rw,rw_u=inspire_fast.safe_rewrite({'kind':'video','title':'测偏心','prompt':'床垫光脚炸弹','hook_line':'甜度炸弹','reason':'HTTP 400 safety','block_kind':'output','attempt':2,'has_frame':True,'previous_attempts':[{'prompt':'旧床垫光脚','reason':'safety'}]},root,server.fail)
   rw_nomedia,_=inspire_fast.safe_rewrite({'kind':'video','title':'测偏心','prompt':'炸弹','reason':'content_blocked','block_kind':'prompt'},root,server.fail)
  assert '水平尺' in rw['prompt'] and rw['diagnosis'] and rw['summary'] and rw['drop_media'] is True and rw_nomedia['drop_media'] is False and rw_u['provider']=='gemini',rw
  assert '历史已失败尝试' in seen_rw[0]['contents'][0]['parts'][0]['text'] and seen_rw[0]['generationConfig']['temperature']>0.45,seen_rw[0]
 print('PASS Argon/Hydrogen safety fast-fail (422, 0 retries), stream retry, MAX_TOKENS expansion, tolerant unpack, duration reconciliation, multimodal ref locking & safe rewrite')

if __name__=='__main__':streaming();independent(False);independent(True);safety_and_recovery()
