"""Offline original-lease browser recovery, including signal redelivery and crash fences."""
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import fleet
import flow_bridge as bridge
import flow_cli
import flow_handoff as relay
import flow_pacing
import flow_retry
import flow_worker as fw
import server

PROFILE = 'fixture-owner'


def failure(code, charged, detail):
    return code, json.dumps({'error':dict(charged=charged,detail=detail)}), ''


class TestRelay(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        for p in (patch.object(server,'DATA',self.root), patch.object(server,'KEYS',self.root),
                  patch.dict(os.environ,H3_FLOW_HOME=str(self.root),H3_FLOW_EGO_PROFILE=PROFILE,H3_FLOW_EGO_MIN_WAIT='30'),
                  patch.object(fw,'PROFILE',PROFILE),patch.object(fw,'HOME',str(self.root)),
                  patch.object(fw,'PACER',flow_pacing.FlowPacer(min_gap_sec=0,waf_cooldown_sec=0)),
                  patch.object(fw,'_stopping',__import__('threading').Event())):
            p.start()
            self.addCleanup(p.stop)
        server.setup()
        fw.beat(force_db=True)
        fw.set_auth(True)
        self.rid = '1'*32
        self.ref = self.root/'refs'/(self.rid+'.png')
        self.ref.parent.mkdir(exist_ok=True)
        self.ref.write_bytes(b'example-private-material')
        self.out = self.root/'test.png'
        self.jid = 'a'*32
        self.add()
        self.args = fw.image_args('1:1',self.out,[self.ref])+['--','test prompt']

    def add(self):
        with server.db() as c:
            c.execute("""INSERT INTO jobs(id,renderer,engine,strict_flow,state,shots,prompt,seconds,created,updated,
                      precision,refs,aspect,quality) VALUES(?,'flow','flow',1,'queued',?,?,0,?,?,'image-bf16',?,
                      '1:1','standard')""",(self.jid,json.dumps([dict(prompt='test prompt',seconds=0)]),
                        'test prompt',server.now(),server.now(),json.dumps([self.rid])))

    def take(self):
        return fw.claim(flow_only=True,wid='flow:'+PROFILE)

    def ticket(self, job, mode='submit', reason='driver'):
        payload = relay.manifest(self.args,mode,PROFILE,self.root,server.now())
        return relay.create(job, PROFILE, mode, reason, payload, 700)

    def test_only_banana3_reaches_an_image_ticket(self):
        handler = SimpleNamespace(headers={}, client_address=('127.0.0.1', 0))
        with server.db() as c:
            for i, model in enumerate(('nano-pro', 'nano2', 'nano2.1', 'nano2-lite', 'nano3', None)):
                body = dict(kind='image', engine='flow', direct=True, archived=True, refs=[self.rid],
                            request_id=f'cli-flow-img-pin-{i}', prompt='sample', model=model, aspect='1:1')
                job = server.Handler._handle_create(handler, c, body, None)[0]['job']
                self.assertEqual(job['shots'][0]['model'], 'nano3')
                self.assertTrue(job['strict_flow'])
        self.assertEqual(self.args[self.args.index('--model')+1], 'nano3')

    def test_stale_image_ticket_cannot_arm(self):
        job = self.take()
        self.args[self.args.index('--model')+1] = 'nano-pro'
        ticket = self.ticket(job)
        bridge.claim()
        with self.assertRaisesRegex(ValueError, 'model'):
            bridge.update(dict(ticket=ticket,action='arm',account=PROFILE,quote=0,confirm=0))
        self.assertEqual(bridge.update(dict(ticket=ticket,action='stop',reason='model')),'STOPPED')

    def test_expiry_and_claim_exclusion(self):
        job = self.take()
        self.assertFalse(relay.eligible(dict(job,visitor='guest'),PROFILE))
        self.assertFalse(relay.eligible(dict(job,engine='vertex'),PROFILE))
        self.assertFalse(relay.eligible(dict(job,refs=None),PROFILE))
        self.assertFalse(relay.eligible(job,'other'))
        ticket = self.ticket(job)
        packet,files = bridge.claim()
        self.assertEqual(packet['ticket'],ticket)
        self.assertEqual(files,[self.ref])
        self.assertNotIn(str(self.root),json.dumps(packet))
        self.assertEqual(bridge.claim(),({},[]))
        with server.db() as c:
            fleet.requeue_expired(c,server.now()+901)
            self.assertEqual(c.execute("SELECT state FROM jobs").fetchone()[0], 'failed')
        with self.assertRaises(ValueError):
            bridge.update(dict(ticket=ticket,action='arm',account=PROFILE,quote=0,confirm=0))
        self.assertIsNone(self.take())

    def test_no_second_click(self):
        job = self.take()
        ticket = self.ticket(job)
        bridge.claim()
        req = dict(ticket=ticket,action='arm',account=PROFILE,quote=0,confirm=0)
        for invalid in [dict(quote=1),dict(account='wrong'),dict(quote=1,confirm=1),dict(quote=False)]:
            with self.assertRaises(ValueError):
                bridge.update({**req,**invalid})
        self.assertEqual(bridge.update(req),'CLICK_ONCE')
        with self.assertRaises(ValueError):
            bridge.update(req)
        with self.assertRaises(flow_cli.ClipDeliveryError):
            relay.guard(fw,job,self.args,self.out,PROFILE,self.root,server.now())
        with self.assertRaises(ValueError):
            bridge.receive(dict(req,action='finish',source='demo-asset',matched=True,size=10,digest='no'),io.BytesIO(b'not media!'))

    def test_worker_stays_on_original_job(self):
        # A real PNG passes ffprobe and the normal publish and accounting path.
        with server.db() as c:
            c.execute('UPDATE jobs SET shots=?', (json.dumps([dict(prompt='test prompt',seconds=0,model='nano-pro')]),))
        buf = subprocess.check_output(['ffmpeg','-v','error','-f','lavfi','-i','color=navy:s=512x512',
                  '-frames:v','1','-threads','1','-c:v','png','-f','image2pipe','-'])
        def wake(ticket):
            packet, files = bridge.claim()
            self.assertEqual(packet['mode'],'submit')
            self.assertEqual(packet['model'],'nano3')
            self.assertEqual(files,[self.ref])
            self.assertEqual(bridge.claim(),({},[]))
            req = dict(ticket=ticket,account=PROFILE,action='arm',quote=0,confirm=0)
            self.assertEqual(bridge.update(req),'CLICK_ONCE')
            result = bridge.receive(dict(req,action='finish',source='fixture-artwork',matched=True,
                              digest=hashlib.sha256(buf).hexdigest(),size=len(buf)),io.BytesIO(buf))
            self.assertEqual(result,'RETURNED')
            return True
        with patch.object(fw,'run',return_value=failure(23,'no','ui-selector-drift')) as run, \
                patch.object(relay,'signal',side_effect=wake),patch.object(fw._stopping,'wait',return_value=False):
            fw.work(self.take())
            run.assert_called_once()
        with server.ro_db() as c:
            r = c.execute("SELECT id,state,message FROM jobs").fetchone()
            self.assertEqual(tuple(r[:2]),(self.jid,'done'),r['message'])
            self.assertEqual([tuple(x) for x in c.execute("SELECT provider,job_id,model FROM usage_events")],[('flow',self.jid,'nano3')])
            self.assertEqual(tuple(c.execute("SELECT state,payload FROM flow_handoffs").fetchone()),('returned','{}'))

    def test_ambiguous_is_recovery_only(self):
        def wake(ticket):
            packet,_ = bridge.claim()
            self.assertEqual(packet['mode'],'recover')
            with self.assertRaises(ValueError):
                bridge.update(dict(ticket=ticket,action='arm',account=PROFILE,quote=0,confirm=0))
            bridge.update(dict(ticket=ticket,action='stop',reason='no-match'))
            return True
        job = self.take()
        with patch.object(relay,'signal',side_effect=wake),patch.object(fw._stopping,'wait',return_value=False), \
                patch.object(fw,'run',return_value=failure(9,'maybe','transport-timeout')) as run:
            with self.assertRaisesRegex(flow_cli.ClipDeliveryError,'还未确认'):
                fw.render(job,self.args,self.out,'test')
            run.assert_called_once()
        with server.db() as c:
            c.execute("UPDATE jobs SET state='failed'")
        self.jid = 'b'*32
        self.add()
        with patch.object(fw,'run') as run,self.assertRaisesRegex(flow_cli.ClipDeliveryError,'还未确认'):
            fw.render(self.take(),self.args,self.out,'test')
        run.assert_not_called()

    def journal(self):
        project = '1' * 36
        with sqlite3.connect(self.root/'gflow.db') as db:
            db.executescript("""
                CREATE TABLE operations (command,status,error_type,profile_name,prompt,completed_at,
                    flow_operation_id,flow_batch_id,flow_project_id);
                CREATE TABLE assets (profile_name,kind,status,model,flow_media_generation_id,flow_project_id);
            """)
            db.execute("INSERT INTO operations VALUES ('image upload','succeeded',NULL,?,NULL,datetime('now'),NULL,NULL,?)",
                       (PROFILE,project))
            db.execute("""INSERT INTO operations VALUES ('image i2i','failed','transport-timeout',?,
                'test prompt',datetime('now'),NULL,NULL,?)""",(PROFILE,project))
            db.execute("INSERT INTO assets VALUES (?,'image','ready',NULL,NULL,?)",(PROFILE,project))
        return project

    def confirmation(self, ticket, project, evidence='inputs-only'):
        return dict(action='confirm-empty', ticket=ticket, account=PROFILE, project=project,
                    input_hash=relay.fingerprint(self.args), evidence=evidence, no_pending=True, no_output=True)

    def test_verified_empty_allows_manual_retry_immediately(self):
        project = self.journal()
        def wake(ticket):
            packet,_ = bridge.claim()
            self.assertEqual(packet['project'], project)
            req = self.confirmation(ticket, project)
            for bad in (dict(no_pending=False),dict(no_output=1),dict(account='wrong'),
                        dict(project='other-project'),dict(input_hash='wrong'),dict(evidence='no-match')):
                with self.assertRaises(ValueError):
                    bridge.update({**req,**bad})
            with self.assertRaises(ValueError):
                bridge.update(dict(action='stop',ticket=ticket,reason='not-generated'))
            self.assertEqual(bridge.update(req),'CONFIRMED_EMPTY')
            with self.assertRaises(ValueError):
                bridge.update(req)
            return True
        with patch.object(relay,'latest_project',return_value=project), patch.object(relay,'signal',side_effect=wake), \
                patch.object(fw._stopping,'wait',return_value=False), \
                patch.object(fw,'run',return_value=failure(9,'maybe','transport-timeout')) as run:
            fw.work(self.take())
            run.assert_called_once()
        with server.ro_db() as c:
            job = c.execute("SELECT * FROM jobs").fetchone()
            self.assertEqual((job['state'], job['message']), ('failed', flow_retry.CONFIRMED))
            self.assertEqual(c.execute('SELECT COUNT(*) FROM jobs').fetchone()[0],1)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM usage_events').fetchone()[0],0)
            self.assertFalse(flow_retry.image_hold(c, job['id'], server.now()))
        self.jid = 'b'*32
        self.add()
        def render(*args,**kw):
            self.out.write_bytes(b'original output')
            return 0,'',''
        with patch.object(fw,'run',side_effect=render) as run:
            self.assertEqual(fw.render(self.take(), self.args, self.out, 'test'), self.out)
            run.assert_called_once()

    def test_closed_case_reconciliation_is_scoped_and_preserves_history(self):
        project = self.journal()
        job = self.take()
        ticket = self.ticket(job,'recover','timeout')
        bridge.claim()
        bridge.update(dict(ticket=ticket,action='stop',reason='no-match'))
        fw.release(job,'failed','no-match')
        req = self.confirmation(ticket,project)
        with self.assertRaises(ValueError):
            bridge.update(req)
        with server.db() as c:
            c.execute("UPDATE flow_handoffs SET payload='{}',expires=0")
            row = c.execute('SELECT * FROM flow_handoffs').fetchone()
            self.assertTrue(flow_retry.image_hold(c,self.jid,server.now()))
            self.assertFalse(flow_retry.image_hold(c,self.jid,row['created']+86400))
            with self.assertRaises(ValueError):
                flow_retry.confirm(c,row,dict(req,project='wrong-project'),server.now(),retrospective=True)
            self.assertEqual(flow_retry.confirm(c,row,req,server.now(),retrospective=True),'CONFIRMED_EMPTY')
            self.assertFalse(flow_retry.image_hold(c,self.jid,server.now()))
            self.assertTrue(flow_retry.blocked_until(c,row['input_hash'],PROFILE,server.now(),
                                                     requested_at=row['created']-1))
            self.assertEqual(c.execute('SELECT result FROM flow_handoffs').fetchone()[0],'no-match')
        self.jid = 'b'*32
        self.add()
        self.ticket(self.take(),'recover','timeout')
        with server.ro_db() as c:
            self.assertTrue(flow_retry.image_hold(c,job['id'],server.now()))
            self.assertFalse(flow_retry.blocked_until(c,row['input_hash'],'other',server.now()))

    def test_no_unlock_with_conflicting_evidence(self):
        project = self.journal()
        with patch.object(relay,'latest_project',return_value=project):
            ticket = self.ticket(self.take(),'recover','timeout')
        bridge.claim()
        with sqlite3.connect(self.root/'gflow.db') as db:
            db.execute("UPDATE operations SET flow_operation_id='pending' WHERE command='image i2i'")
        with self.assertRaises(ValueError):
            bridge.update(self.confirmation(ticket,project))
        with sqlite3.connect(self.root/'gflow.db') as db:
            db.execute("UPDATE operations SET flow_operation_id=NULL")
            db.execute("UPDATE assets SET flow_media_generation_id='media'")
        with self.assertRaises(ValueError):
            bridge.update(self.confirmation(ticket,project))
        with server.db() as c:
            c.execute("UPDATE jobs SET media_sha='delivered'")
        with self.assertRaises(ValueError):
            bridge.update(self.confirmation(ticket,project,'failed'))
        with server.ro_db() as c:
            self.assertTrue(flow_retry.image_hold(c,self.jid,server.now()))

    def test_armed_requires_explicit_failure_and_cannot_click_again(self):
        job = self.take()
        ticket = self.ticket(job)
        bridge.claim()
        req = self.confirmation(ticket,'project-123')
        arm = dict(ticket=ticket,action='arm',account=PROFILE,quote=0,confirm=0,project=req['project'])
        self.assertEqual(bridge.update(arm),'CLICK_ONCE')
        with self.assertRaises(ValueError):
            bridge.update(req)
        with self.assertRaises(ValueError):
            bridge.update(dict(req,project='mismatch',evidence='failed'))
        self.assertEqual(bridge.update(dict(req,evidence='failed')),'CONFIRMED_EMPTY')
        with self.assertRaises(ValueError):
            bridge.update(arm)
        with server.ro_db() as c:
            self.assertFalse(flow_retry.image_hold(c,self.jid,server.now()))

    def test_confirmed_provider_failure_does_not_create_handoff_or_resubmit(self):
        response = json.dumps(dict(error=dict(generation_status='MEDIA_GENERATION_STATUS_FAILED',
                                              charged='no', next_action='retry')))
        with patch.object(fw,'run',return_value=(9,response,'')) as run, patch.object(relay,'signal') as wake:
            fw.work(self.take())
            run.assert_called_once()
            wake.assert_not_called()
        with server.ro_db() as c:
            self.assertEqual(c.execute('SELECT message FROM jobs').fetchone()[0],flow_retry.CONFIRMED)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM flow_handoffs').fetchone()[0],0)

    def test_retry_click_preserves_original_and_rejects_duplicates_and_visitors(self):
        handler = SimpleNamespace(headers={}, client_address=('127.0.0.1', 0))
        data = dict(retry_image=self.jid,request_id='retry-image-0000001',
                    prompt='ignore this override',aspect='9:16',refs=[],engine='auto')
        with server.db() as c:
            def create(d, visitor=None):
                return server.Handler._handle_create(handler,c,d,visitor)[0]['job']
            c.execute("UPDATE jobs SET state='failed',shots=?,message=?",
                      (server.pack([dict(prompt='original',h3_prompt='original',seconds=0,model='nano-pro')]),
                       flow_retry.CONFIRMED))
            with self.assertRaises(server.Problem):
                create(data, 'guest')
            new = create(data)
            self.assertEqual((new['prompt'],new['aspect'],new['refs'],new['engine'],new['shots'][0]['model']),
                             ('original','1:1',1,'flow','nano3'))
            self.assertEqual(create(data)['id'],new['id'])
            old = c.execute("SELECT * FROM jobs WHERE id=?", (self.jid,)).fetchone()
            self.assertEqual(json.loads(old['shots'])[0]['model'],'nano-pro')
            self.assertTrue(server.jobrow(old,c=c)['retry_in_progress'])
            with self.assertRaisesRegex(server.Problem,'排队'):
                create(dict(data,request_id='retry-image-0000002'))
            c.execute("UPDATE jobs SET state='failed'")
            self.ref.unlink()
            with self.assertRaisesRegex(server.Problem,'已过期'):
                create(dict(data,request_id='retry-image-0000003'))
            self.assertEqual(c.execute("SELECT COUNT(*) FROM jobs").fetchone()[0],2)

    def test_pacing_does_not_override_provider_hold(self):
        job = self.take()
        fw.PACER = flow_pacing.FlowPacer(min_gap_sec=180,waf_cooldown_sec=60)
        fw.PACER.note_call(PROFILE)
        self.assertTrue(relay.local_delay(fw.PACER,PROFILE))
        with patch.object(relay,'exchange',return_value=self.out) as exchange,patch.object(fw,'run') as run:
            fw.render(job,self.args,self.out,'test')
            run.assert_not_called()
            self.assertEqual(exchange.call_args.args[-2:], ('submit','pacing'))
        fw.PACER.note_waf(PROFILE)
        relay.hold(PROFILE,60)
        self.assertFalse(relay.local_delay(fw.PACER,PROFILE))
        pacer = flow_pacing.FlowPacer()
        relay.restore(pacer)
        self.assertGreater(pacer.waf_remaining(PROFILE),0)
        with self.assertRaises(flow_cli.ClipDeliveryError),patch.object(fw,'run') as run:
            fw.render(job,self.args,self.out,'test')
        run.assert_not_called()

    def test_refusal_must_be_rechecked(self):
        def wake(ticket):
            packet,_ = bridge.claim()
            self.assertEqual(packet['mode'],'check')
            self.assertNotIn('prompt',packet)
            with self.assertRaises(ValueError):
                bridge.update(dict(ticket=ticket,action='arm',account=PROFILE,quote=0,confirm=0))
            bridge.update(dict(ticket=ticket,action='stop',reason='restricted'))
            return True
        job=self.take()
        with patch.object(relay,'signal',side_effect=wake),patch.object(fw._stopping,'wait',return_value=False), \
                patch.object(fw,'run',return_value=failure(10,'no','PUBLIC_ERROR_UNUSUAL_ACTIVITY')) as run:
            with self.assertRaisesRegex(flow_cli.ClipDeliveryError,'restricted'):
                fw.render(job,self.args,self.out,'test')
            run.assert_called_once()
        self.assertTrue(relay.needs_check(PROFILE))

    def test_recovery_returns_original_video_without_click(self):
        with server.db() as c:
            c.execute("UPDATE jobs SET precision='quantized',refs=NULL")
        job = self.take()
        out = self.root/'clip.mp4'
        args = fw.clip_args(3,'16:9',out,100)+['--','a sailing boat']
        data = subprocess.check_output(['ffmpeg','-v','error','-f','lavfi','-i','color=blue:s=1280x720:r=3:d=3',
             '-c:v','libx264','-threads','1','-preset','ultrafast','-movflags','frag_keyframe+empty_moov',
             '-f','mp4','-'])
        def wake(ticket):
            packet,_=bridge.claim()
            self.assertEqual(packet['mode'],'recover')
            self.assertEqual(packet['seconds'],3)
            bridge.receive(dict(ticket=ticket,account=PROFILE,source='fixture-clip',size=len(data),matched=True,
                                digest=hashlib.sha256(data).hexdigest()),io.BytesIO(data))
            return True
        with patch.object(fw,'run',side_effect=flow_cli.ClipDeliveryError('timeout')) as run, \
                patch.object(relay,'signal',side_effect=wake),patch.object(fw._stopping,'wait',return_value=False):
            fw.render(job,args,out,'test')
            run.assert_called_once()
        self.assertEqual(out.read_bytes(),data)

    def test_provider_cooldown_review_and_one_original_attempt(self):
        # Stand in for the two independent read-only account checks.
        job=self.take()
        checks=[]
        def wake(ticket):
            packet,_=bridge.claim()
            checks.append(packet['reason'])
            with server.db() as c:
                c.execute("UPDATE flow_holds SET until_ts=0")
            bridge.update(dict(ticket=ticket,action='checked',account=PROFILE,ready=True))
            return True
        def succeed(*a,**kw):
            self.out.write_bytes(b'original')
            return 0,'',''
        responses=iter([failure(10,'no','PUBLIC_ERROR_UNUSUAL_ACTIVITY'),None])
        with patch.object(relay,'signal',side_effect=wake),patch.object(fw._stopping,'wait',return_value=False), \
                patch.object(fw,'run',side_effect=lambda *a,**kw: next(responses) or succeed()) as run:
            self.assertEqual(fw.render(job,self.args,self.out,'test'),self.out)
            self.assertEqual(run.call_count,2)
        self.assertEqual(checks,['refusal','recheck'])
        self.assertFalse(relay.needs_check(PROFILE))

    def test_disabled_short_gap_and_ineligible(self):
        with patch.dict(os.environ,H3_FLOW_EGO_PROFILE=''):
            self.assertFalse(relay.eligible(self.take(),PROFILE))
        fw.PACER = flow_pacing.FlowPacer(min_gap_sec=10,jitter_sec=0)
        fw.PACER.note_call(PROFILE)
        self.assertFalse(relay.local_delay(fw.PACER, PROFILE))

    def test_not_all_no_charge_errors_are_local(self):
        for code,detail in [(23,'insufficient-credits'),(27,'content-policy'),(37,'rate limit'),
                            (45,'selector quote'),(23,'verification needed'),(31,'timeout')]:
            self.assertFalse(relay.pre_submit(code,dict(charged='no',detail=detail)))
        self.assertFalse(relay.pre_submit(23,dict(charged='maybe',detail='ui-selector-drift')))
        self.assertFalse(relay.pre_submit(23,dict(charged='no',detail='selector',operation_id='old')))

    def test_wake_discloses_only_delivery_nonce(self):
        (self.root/'flow-ego-hook').write_text('https://relay.t3.codes/fixture')
        with patch('urllib.request.build_opener') as opener:
            post = opener.return_value.open
            post.return_value.__enter__.return_value.status = 202
            self.assertTrue(relay.signal('nonce'))
            request = post.call_args.args[0]
            self.assertTrue(request.get_header('User-agent').startswith('Feimu-Studio/'))
            self.assertEqual(json.loads(request.data),{'event':'feimu.flow.handoff.v1','delivery':'nonce'})


if __name__ == '__main__':
    unittest.main()
