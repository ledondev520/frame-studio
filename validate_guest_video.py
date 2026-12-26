"""Real public endpoints, isolated job store and simulated A/B video delivery. No provider calls."""
import concurrent.futures
import hashlib
import io
import json
import os
import subprocess
import threading
import unittest
import urllib.error
import urllib.request
import uuid
from unittest.mock import patch

import db_runtime
import flow_bridge as bridge
import flow_handoff as relay
import flow_pages
import flow_worker as fw
import server
import validate_flow_handoff as fixtures

PROFILE = fixtures.PROFILE


class GuestVideo(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.TestRelay()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.root = self.fixture.root
        self.addCleanup(db_runtime.close_thread_connections)
        self.enterContext(patch.dict(os.environ,H3_FLOW_EGO_WORKERS='2'))
        self.enterContext(patch.object(fw.videoapi, 'available', return_value=True))
        self.enterContext(patch.object(fw.videoapi, 'render', side_effect=AssertionError('paid video')))
        self.enterContext(patch.object(fw,'run',side_effect=AssertionError('other browser')))
        self.enterContext(patch.object(relay,'signal',side_effect=AssertionError('external wake')))
        self.enterContext(patch.object(server.decision_qa, 'schedule_job', side_effect=AssertionError('paid QA')))
        self.enterContext(patch.object(server.bg_workers,'prewarm_ref_async', side_effect=AssertionError('prewarm')))
        self.flag = self.root/'guest-flow-only'
        self.flag.touch()
        fw.PACER.max_per_hour=0
        fw.PACER.jitter_sec=0
        with server.db() as c:
            c.execute("UPDATE jobs SET state='cancelled'")
            c.execute("UPDATE flow_status SET accounts=?,video_api=1", (json.dumps([
                dict(name=PROFILE, online=True, credits=150, ego_workers=2)]),))
        for lane in (1,2):
            flow_pages.publish(self.root,lane,'ready')
        self.http=server.StudioHTTPServer(('127.0.0.1',0),server.Handler)
        self.addCleanup(self.http.server_close)
        self.addCleanup(self.http.shutdown)
        threading.Thread(target=self.http.serve_forever,daemon=True).start()
        self.origin = 'http://127.0.0.1:%d'%self.http.server_port
        self.cookies = []
        for _ in range(2):
            with urllib.request.urlopen(self.origin+'/api/state', timeout=5) as res:
                self.assertEqual(json.load(res)['role'],'guest')
                self.cookies.append(res.headers['Set-Cookie'].split(';')[0])

    def api(self, path, data=None, who=0, status=200):
        headers={'Origin':server.ORIGIN,'Cookie':self.cookies[who],'Content-Type':'application/json'}
        if isinstance(data,bytes):
            headers['Content-Type']='image/png'
        elif data is not None:
            data=json.dumps(data).encode()
        req=urllib.request.Request(self.origin+'/api/'+path,data=data,headers=headers)
        try:
            res=urllib.request.urlopen(req,timeout=10)
        except urllib.error.HTTPError as e:
            res=e
        with res:
            raw=res.read()
            self.assertEqual(res.code,status,(path,raw[:180]))
            return json.loads(raw)

    def body(self,**kw):
        return dict(dict(kind='video',engine='auto',aspect='16:9',seconds=10,
                         request_id=uuid.uuid4().hex,prompt='A small red kite'), **kw)

    def take(self, lane):
        return fw.claim(wid='flow:'+PROFILE,flow_only=True,lane=lane)

    def test_route(self):
        body=self.body()
        video=self.api('create',body)['job']
        self.assertEqual((video['engine'],video['state'],video['strict_flow']),('flow','queued',True))
        self.assertEqual(self.api('create',body)['job']['id'],video['id'])
        self.api('create',body,1,409)
        self.api('creation/'+video['id'],who=1,status=404)
        self.assertFalse(fw.claim(api_only=True,allow_overflow=True,allow_cooldown_overflow=True))
        self.assertFalse(fw.claim(owner_images_only=True))
        self.assertFalse(fw.claim(flow_only=True,wid='flow:other'))
        self.assertFalse(fw.claim())
        claimed=self.take(2)
        self.assertEqual((claimed['id'],claimed['wid'],claimed['ego_lane']),(video['id'],'flow:ego',2))
        self.assertTrue(relay.eligible(claimed,PROFILE))
        self.assertFalse(relay.eligible(dict(claimed,precision='image-bf16'),PROFILE))


    def test_fail_closed_without_changing_other_routes(self):
        # Fresh visitors cannot force a billable route, even if both browser pages go away.
        for path in ('create','jobs'):
            for eng in ('api','h3'):
                self.api(path,self.body(engine=eng,shots=[dict(prompt='test',seconds=10)]),status=409)
        self.api('jobs', self.body(seconds=5,shots=[dict(prompt='a',seconds=2),
                                                    dict(prompt='b',seconds=3)]),status=400)
        with patch('inspire_fast.safe_rewrite',side_effect=AssertionError('paid rewrite')) as rewrite:
            self.api('inspire/safe-rewrite',dict(kind='video',prompt='test'),status=409)
            rewrite.assert_not_called()
        for n in (1,2):
            flow_pages.publish(self.root,n,'offline')
        fw.set_auth(False)
        body=self.body(shots=[dict(prompt='second',seconds=10)])
        post=self.api('jobs',body,1)['job']
        self.assertTrue(post['strict_flow'])
        self.assertEqual(post['id'],self.api('jobs',body,1)['job']['id'])
        self.assertFalse(self.take(1))
        self.assertFalse(self.take(2))
        self.assertFalse(fw.claim(api_only=True,allow_overflow=True))
        with server.db() as c:
            c.execute('UPDATE flow_status SET video_api=0')
            c.execute('UPDATE jobs SET updated=1 WHERE id=?',(post['id'],))
            server.flow_fallback(c)
            row=c.execute('SELECT * FROM jobs WHERE id=?',(post['id'],)).fetchone()
            self.assertEqual((row['engine'],row['renderer'],row['state'],row['tries']),('flow','flow','queued',0))
        self.flag.unlink()
        self.assertEqual(post['id'],self.api('jobs',body,1)['job']['id'])
        flow_pages.publish(self.root,1,'ready')
        fw.set_auth(True)
        with patch.dict(os.environ,H3_FLOW_EGO_WORKERS='1'):
            self.assertFalse(self.take(1))
        self.assertEqual(self.take(1)['id'],post['id'])

    def test_guest_refs_and_owner_isolation(self):
        (self.root/'admin-key').write_text('guest-test-private-admin-token-123')
        self.assertTrue(self.api('health')['guest_flow_only'])
        rid=self.api('upload',b'\x89PNG\r\n\x1a\n'+b'z'*280)['id']
        for ref in (rid,self.fixture.rid):
            self.api('create',self.body(refs=[ref]),1,400)
            self.api('create',self.body(shots=[dict(prompt='foreign',seconds=10,frame=ref)]),1,400)
        self.api('create',self.body(refs=[rid]))
        self.assertTrue(self.take(1)['guest_flow'])
        # Another request from the private client retains its old routing choice.
        req=urllib.request.Request(self.origin+'/api/create',data=json.dumps(self.body()).encode(),
                headers={'Authorization':'Bearer guest-test-private-admin-token-123','Content-Type':'application/json'})
        with urllib.request.urlopen(req,timeout=5) as response:
            self.assertEqual(json.load(response)['job']['engine'],'auto')
        (self.root/'image-api-only').touch()
        with patch.object(fw.imgapi,'openai_keys',return_value=[('fixture','mock')]):
            fw.beat(force_db=True)
            image=self.api('create', self.body(kind='image',seconds=0,refs=[rid]))['job']
            self.assertEqual(image['engine'],'image-api')
            self.assertEqual(fw.claim(api_only=True)['id'],image['id'])

    def make_clip(self, color, seconds=3):
        dest=self.root/(color+'.mp4')
        subprocess.run(['ffmpeg','-v','error','-nostdin','-f','lavfi','-i',
            f'color=c={color}:s=1280x720:d={seconds}:r=12','-c:v','libx264','-preset','ultrafast',
            '-threads','1','-pix_fmt','yuv420p',str(dest)],check=True,timeout=25)
        return dest.read_bytes()

    def consume(self, lane, content, expected, barrier=None, *, seconds=3, method='t2v'):
        self.assertEqual(bridge.claim(operator=True),({},[]))
        packet,files=bridge.claim(lane=lane)
        self.assertNotIn('_visitor',packet)
        self.assertNotIn('visitor',packet)
        self.assertEqual((packet['lane'],packet['account'],packet['kind'],packet['mode'],packet['seconds']),
                         (lane,PROFILE,'video','submit',seconds))
        self.assertEqual(packet['prompt'],expected)
        self.assertEqual(packet['method'],method)
        self.assertEqual(len(files),int(method in ('i2v','r2v')))
        if files:
            self.assertEqual(files[0].read_bytes()[:4],b'\x89PNG')
        cost=server.director.flow_credits(seconds)
        req=dict(ticket=packet['ticket'],account=PROFILE,project='project-'+str(lane),
                 action='arm',quote=cost,confirm=cost)
        with self.assertRaises(ValueError):
            bridge.update(dict(req,confirm=cost+1))
        self.assertEqual(bridge.update(req),'CLICK_ONCE')
        with self.assertRaises(ValueError):
            bridge.update(req)
        if barrier:
            barrier.wait(timeout=10)
        received=bridge.receive(dict(req,action='finish',size=len(content),matched=True,
                source='source-'+uuid.uuid4().hex,digest=hashlib.sha256(content).hexdigest()),io.BytesIO(content))
        self.assertEqual(received,'RETURNED')
        return True

    def submit(self,prompt,who=0,**kw):
        body=self.body(prompt=prompt,seconds=3,shots=[dict(prompt=prompt,seconds=3,**kw)])
        return self.api('create',body,who)['job']['id']

    def test_both_lanes_and_receipts(self):
        colors=('red','blue')
        data={color:self.make_clip(color) for color in colors}
        ids=[self.submit(color,n) for n,color in enumerate(colors)]
        jobs=[self.take(n) for n in (1,2)]
        self.assertEqual({r['id'] for r in jobs},set(ids))
        third=self.submit('other')
        self.assertIsNone(self.take(1))
        barrier=threading.Barrier(2)
        def signal(root,name):
            if not name.startswith('flow-ego-'):
                return False
            lane=int(name[-1])
            prompt=jobs[lane-1]['brief']
            return self.consume(lane,data[prompt],prompt,barrier)
        def work(job):
            try:
                fw.work(job,profile=PROFILE)
            finally:
                db_runtime.close_thread_connections()
        with patch.object(db_runtime,'notify_wake',side_effect=signal),concurrent.futures.ThreadPoolExecutor(2) as pool:
            list(pool.map(work,jobs))
        with server.ro_db() as c:
            for n,jid in enumerate(ids):
                info=self.api('creation/'+jid,who=n)['job']
                self.assertEqual(info['state'],'done',info.get('message'))
                self.assertTrue(info['strict_flow'] and info['media_ready'])
                self.assertEqual(info['actual_provider'],'flow')
                self.assertEqual(len(info['generation_usage']),1)
                self.api('creation/'+jid,who=1-n,status=404)
                self.assertEqual(c.execute("SELECT COUNT(*) FROM flow_handoffs WHERE job=? AND state='returned' AND armed_at IS NOT NULL AND reason='parallel'",(jid,)).fetchone()[0],1)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM video_api_attempts').fetchone()[0],0)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM media_returns').fetchone()[0],0)
        self.assertEqual(self.take(1)['id'],third)
        fw.videoapi.render.assert_not_called()
        server.decision_qa.schedule_job.assert_not_called()
        fw.run.assert_not_called()
        relay.signal.assert_not_called()

    def run_one(self, jid, color, prompt, seconds=3, method='t2v', who=0):
        job=self.take(2)
        self.assertEqual(job['id'],jid)
        clip=self.make_clip(color,seconds)
        def signal(root,name):
            if name=='flow-ego-2':
                return self.consume(2,clip,prompt,seconds=seconds,method=method)
            return False
        with patch.object(db_runtime,'notify_wake',side_effect=signal):
            fw.work(job,profile=PROFILE)
        res=self.api('creation/'+jid,who=who)['job']
        self.assertEqual(res['state'],'done',res.get('message'))
        self.assertEqual(res['actual_provider'],'flow')
        self.assertEqual(len(res['generation_usage']),1)

    def test_guest_continuation_and_remaster(self):
        first=self.submit('begin')
        self.run_one(first,'green','begin')
        body=self.body(prompt='continue',parent=first)
        self.api('create',body,1,404)
        follow=self.api('create',body)['job']
        self.assertTrue(follow['strict_flow'])
        self.run_one(follow['id'],'orange','continue',10,'i2v')
        dest=server.media.path(self.root,follow['id'],False)
        duration=subprocess.check_output(['ffprobe','-v','error','-show_entries','format=duration',
                '-of','csv=p=0',str(dest)],text=True)
        self.assertAlmostEqual(float(duration),13,delta=0.5)
        data=dict(source_job_id=first,mode='remaster',note='daytime')
        self.api('refine',data,1,404)
        self.assertEqual(self.api('refine/prewarm',{})['until'],0)
        with patch.object(server.refine,'build_remaster_plan',side_effect=AssertionError('paid planner')), \
                patch.object(server.refine,'maybe_upscale_pro_clip',side_effect=AssertionError('upscale')):
            redo=self.api('refine',data)['job']
            self.assertEqual(redo['engine'],'flow')
            self.run_one(redo['id'],'pink','begin\n保持原有构图与角色一致。daytime')
        fw.videoapi.render.assert_not_called()
        fw.run.assert_not_called()

    def test_drop_after_claim_and_reconnect(self):
        jid=self.submit('recover')
        original=self.take(1)
        stale=dict(original)
        stale.pop('ego_lane')
        with self.assertRaises(fw.ClipDeliveryError):
            fw.render(stale,[],self.root/'unexpected.mp4','test',profile=PROFILE)
        fw.set_auth(False)
        fw.work(original,profile=PROFILE)
        with server.ro_db() as c:
            row=c.execute('SELECT * FROM jobs WHERE id=?',(jid,)).fetchone()
            self.assertEqual((row['state'],row['tries'],row['engine']),('queued',0,'flow'))
            self.assertEqual(c.execute('SELECT COUNT(*) FROM flow_handoffs').fetchone()[0],0)
        self.assertFalse(fw.claim(api_only=True,allow_overflow=True))
        fw.set_auth(True)
        self.run_one(jid,'aqua','recover')
        fw.videoapi.render.assert_not_called()
        fw.run.assert_not_called()

    def test_shared_link_reference_uses_receiving_visitor(self):
        first=self.submit('example')
        self.run_one(first,'lime','example')
        self.api('refs/from-job',dict(job_id=first),1,404)
        data=dict(job_id=first,watch_token=server.watch_token(first))
        ref=self.api('refs/from-job',data,1)['id']
        self.api('create',self.body(frame=ref),status=400)
        second=self.submit('frame',1,frame=ref)
        self.run_one(second,'silver','frame',method='i2v',who=1)
        self.api('creation/'+second,status=404)

    def test_multishot_stays_in_one_lane(self):
        rid=self.api('upload',b'\x89PNG\r\n\x1a\n'+b'z'*280)['id']
        shots=[dict(prompt='start',seconds=3,refs=[rid]),dict(prompt='finish',seconds=3,cut=True)]
        jid=self.api('create',self.body(shots=shots))['job']['id']
        job=self.take(1)
        self.assertEqual(job['id'],jid)
        clips=[(self.make_clip('teal'),'start','r2v'),(self.make_clip('gold'),'finish','t2v')]
        def signal(root,name):
            if name!='flow-ego-1':
                return False
            content,prompt,method=clips.pop(0)
            return self.consume(1,content,prompt,method=method)
        with patch.object(db_runtime,'notify_wake',side_effect=signal), \
                patch.object(fw.flow_parallel,'shot_concurrency_limit',return_value=3), \
                patch.object(fw.flow_parallel,'acquire_extra_slots',side_effect=AssertionError('extra worker')):
            fw.work(job,profile=PROFILE)
        self.assertFalse(clips)
        info=self.api('creation/'+jid)['job']
        self.assertEqual(info['state'],'done',info.get('message'))
        self.assertTrue(info['strict_flow'])
        self.assertEqual([u['provider'] for u in info['generation_usage']],['flow','flow'])
        fw.videoapi.render.assert_not_called()

    def test_no_legacy_handoff_or_stale_claim(self):
        jid=self.submit('one')
        job=self.take(1)
        packet=relay.manifest(fw.clip_args(3,'16:9',self.root/'a.mp4',20,profile=PROFILE)+['--','one'],
                             'submit',PROFILE,self.root,server.now())
        packet.update(lane=1,dispatch=dict(gap=0,hourly=0,cooldown=45))
        for mode,reason,body in [('submit','driver',packet),('recover','timeout',packet),
                    ('submit','parallel',dict(packet,kind='image')),('submit','parallel',dict(packet,lane=2))]:
            with self.assertRaises(ValueError):
                relay.create(job,PROFILE,mode,reason,body,1200)
        ticket=relay.create(job,PROFILE,'submit','parallel',packet,1200)
        self.assertEqual(bridge.claim(lane=2),({},[]))
        self.assertEqual(bridge.claim(lane=1)[0]['ticket'],ticket)
        with server.db() as c:
            c.execute("UPDATE jobs SET visitor='changed' WHERE id=?",(jid,))
        with self.assertRaises(ValueError):
            bridge.update(dict(ticket=ticket,account=PROFILE,action='arm',quote=9,confirm=9,project='project-ab'))
        with server.db() as c:
            c.execute('UPDATE jobs SET visitor=?,deadline=1 WHERE id=?',(job['visitor'],jid))
            server.fleet.requeue_expired(c,server.now())
        self.assertEqual(self.api('creation/'+jid)['job']['state'],'failed')
        self.assertIsNone(self.take(1))


if __name__=='__main__':
    unittest.main()
