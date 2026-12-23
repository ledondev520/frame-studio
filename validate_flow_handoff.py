"""Offline original-lease browser recovery, including signal redelivery and crash fences."""
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import fleet
import flow_bridge as bridge
import flow_cli
import flow_handoff as relay
import flow_pacing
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
                  patch.dict(os.environ,H3_FLOW_EGO_PROFILE=PROFILE,H3_FLOW_EGO_MIN_WAIT='30'),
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
        buf = subprocess.check_output(['ffmpeg','-v','error','-f','lavfi','-i','color=navy:s=512x512',
                  '-frames:v','1','-threads','1','-c:v','png','-f','image2pipe','-'])
        def wake(ticket):
            packet, files = bridge.claim()
            self.assertEqual(packet['mode'],'submit')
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
            self.assertEqual([tuple(x) for x in c.execute("SELECT provider,job_id FROM usage_events")],[('flow',self.jid)])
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
            with self.assertRaisesRegex(flow_cli.ClipDeliveryError,'no-match'):
                fw.render(job,self.args,self.out,'test')
            run.assert_called_once()
        with server.db() as c:
            c.execute("UPDATE jobs SET state='failed'")
        self.jid = 'b'*32
        self.add()
        with patch.object(fw,'run') as run,self.assertRaisesRegex(flow_cli.ClipDeliveryError,'同一素材'):
            fw.render(self.take(),self.args,self.out,'test')
        run.assert_not_called()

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
