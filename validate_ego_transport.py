"""Disconnect drills. Local bridge, temporary leases and synthetic files only."""
import hashlib
import io
import json
import os
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

import db_runtime
import flow_bridge as bridge
import flow_cli
import flow_handoff as relay
import flow_pages
import flow_worker as fw
import server
import validate_ego_project as desk
import validate_flow_dispatch as dispatch
from deploy import feimu_ego as client
from deploy import feimu_transport as transport


class Transfer(unittest.TestCase):
    def setUp(self):
        self.f=dispatch.TwoWorkers()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.root=self.f.fixture.root
        work=self.root/'work'
        work.mkdir(mode=0o700)
        self.enterContext(patch.object(client,'BASE',work))
        self.enterContext(patch.object(client,'SCRIPT',desk.HERE/'deploy/feimu_flow.js'))
        (self.root/'profile.json').write_text('{}')
        self.enterContext(patch.object(client,'page_check',return_value='ok'))
        flow_pages.publish(self.root,1,'ready')

    def offer(self):
        p=self.f.start_listener(1,monitored=True,confirm_inputs=True)
        p.stdin.write(b'OK\n')
        self.assertTrue(db_runtime.notify_wake(self.root,'flow-ego-1'))
        self.f.expect(p,b'PAGE?')
        p.stdin.write(b'OK\n')
        ticket=self.f.post(1)
        self.assertTrue(db_runtime.notify_wake(self.root,'flow-ego-1'))
        self.f.expect(p,b'OFFER')
        return p,ticket

    def test_incomplete_input_never_reaches_browser(self):
        p,ticket=self.offer()
        p.stdin.write(b'TAKE\n')
        self.assertTrue(json.loads(p.stdout.readline())['confirm_inputs'])
        self.assertEqual(p.stdout.read(2),b'ex')
        p.stdin.close()
        p.stdin=None
        self.assertEqual(p.wait(timeout=6),0)
        with server.ro_db() as c:
            row=c.execute('SELECT state,result,armed_at,quote FROM flow_handoffs WHERE id=?',(ticket,)).fetchone()
            self.assertEqual(tuple(row),('expired','input-lost',None,None))
        self.assertFalse(bridge.claim(operator=True)[0])
        with self.assertRaises(ValueError):
            bridge.update(dict(ticket=ticket,action='arm',account=dispatch.PROFILE,quote=0,confirm=0))

    def test_complete_input_starts_once(self):
        p,ticket=self.offer()
        with patch.object(client,'fast',return_value='RETURNED') as process:
            client.offer(1,p.stdout,p.stdin,monitored=True)
            process.assert_called_once()
            self.assertEqual(process.call_args.args[0]['ticket'],ticket)
        self.f.expect(p,b'PAGE?')

    def test_incomplete_or_missing_confirmation_does_not_start(self):
        for ix,data in enumerate((b'partial',b'12345678')):
            packet=dict(ticket=str(ix)*32,inputs=[dict(name='input-0.png',size=8)],lane=1,
                        mode='submit',reason='parallel',expires=time.time()+900,confirm_inputs=True)
            stream=io.BytesIO(json.dumps(packet).encode()+b'\n'+data)
            with patch.object(client,'fast') as process,self.assertRaisesRegex(
                    ConnectionError if ix else ValueError,
                    'Input transfer not acknowledged' if ix else 'Truncated input'):
                client.offer(1,stream,io.BytesIO(),monitored=True)
            process.assert_not_called()

    def test_untouched_transfer_requeues_once_on_same_order(self):
        def lost(*args):
            with server.db() as c:
                c.execute("UPDATE flow_handoffs SET state='expired',result='input-lost' WHERE state='pending'")
            return True
        with patch.object(db_runtime,'notify_wake',side_effect=lost),patch.object(relay,'signal') as wake:
            for i in range(2):
                job=self.f.take(1)
                self.assertEqual(job['id'],self.f.initial)
                with self.assertRaises(flow_cli.ClipDeliveryError if i else flow_cli.Unclaimed):
                    relay.exchange(fw,job,self.f.fixture.args,self.f.fixture.out,dispatch.PROFILE,self.root,
                                   server.now(),'submit','parallel')
                if not i:
                    fw.release(job,'queued','retry transfer')
            wake.assert_not_called()

    def test_live_ssh_with_no_application_reply_is_bounded(self):
        with subprocess.Popen([sys.executable,'-c','import time; time.sleep(30)']) as p:
            with transport.deadline(p,0.12):
                self.assertNotEqual(p.wait(timeout=3),0)


class Download(desk.Desk):
    simulator='validate_ego_park.js'

    def setUp(self):
        super().setUp()
        self.request.side_effect=bridge.delivery_state
        profile=desk.PROFILE
        job=fw.claim(wid='flow:'+profile,flow_only=True,lane=2)
        spec=relay.manifest(['video','t2v','--profile',profile,'--max-credits','20','--','test'],
                            'submit',profile,self.local,server.now())
        spec.update(lane=2,dispatch=dict(gap=0,hourly=0,cooldown=0))
        ticket=relay.create(job,profile,'submit','parallel',spec,1200)
        self.task,_=bridge.claim(2)
        folder=self.folder=client.home(ticket)
        folder.mkdir()
        self.path=folder/'result.mp4'
        self.path.write_bytes(b'test-mp4')
        project='project-B'
        page=dict(space='feimu-flow-B',project=project,label='p2')
        self.write(folder/'task.json',self.task)
        self.write(folder/'page.json',page)
        self.write(folder/'ready.json',dict(page,account=profile,known=['older-work'],assets=['ref1']))
        client.exclusive(folder/'click.once',b'1')
        self.write(folder/'result-source.json',dict(project=project,source='original-view',media='original-media'))
        self.write('draft-2.json',dict(ticket=ticket,origin=42,names=[]))
        self.arm=dict(action='arm',ticket=ticket,project=project,account=profile,quote=12,confirm=12)
        self.assertEqual(bridge.update(self.arm),'CLICK_ONCE')
        self.req=dict(action='finish',ticket=ticket,project=project,account=profile,
                      source='original-media',matched=True,digest=hashlib.sha256(self.path.read_bytes()).hexdigest(),
                      size=self.path.stat().st_size)
        self.probe=transport.result_state(self.task,self.req)
        self.assertEqual(bridge.delivery_state(self.probe),'UPLOAD')

    def deliver(self,mode):
        uploads=[]
        def send(req,path=None):
            if path is None:
                self.assertEqual(req,self.probe)
                return bridge.delivery_state(req)
            self.assertEqual(req,self.req)
            uploads.append(path.read_bytes())
            if len(uploads)==1 and mode=='lost-input':
                with self.assertRaises(ValueError):
                    bridge.receive(req,io.BytesIO(uploads[0][:-1]))
                raise ConnectionError()
            if mode=='changed':
                path.write_bytes(b'new-data')
                raise ConnectionError()
            with path.open('rb') as stream:
                status=bridge.receive(req,stream)
            if mode=='lost-reply':
                raise ConnectionError()
            return status
        with patch.object(bridge,'validate'),patch.object(transport.time,'sleep'):
            ret=transport.deliver(self.task,self.req,self.path,send,lambda *a,**k:None)
        self.assertEqual(ret,'RECEIPT_ONLY' if mode=='changed' else 'RETURNED')
        self.assertEqual(uploads,[b'test-mp4']*(2 if mode=='lost-input' else 1))
        with self.assertRaises(ValueError):
            bridge.update(self.arm)

    def test_lost_upload_resumes_same_file(self):
        self.deliver('lost-input')
        self.assertEqual(bridge.delivery_state(self.probe),'RETURNED')

    def test_lost_reply_only_checks_receipt(self):
        self.deliver('lost-reply')
        self.assertEqual(bridge.delivery_state(dict(self.probe,source='other-media')),'REVIEW')

    def test_replaced_file_no_retry(self):
        self.deliver('changed')

    def test_busy_expired_mismatched_or_changed_ticket(self):
        with bridge.delivery_lock(self.req['ticket']):
            self.assertEqual(bridge.delivery_state(self.probe),'WAIT')
        for key,value in [('lane',1),('account','other'),('input_hash','other'),('project','other')]:
            self.assertEqual(bridge.delivery_state(dict(self.probe,**{key:value})),'REVIEW')
        with server.db() as c:
            c.execute('UPDATE flow_handoffs SET expires=1')
        self.assertEqual(bridge.delivery_state(self.probe),'REVIEW')

    def expire(self):
        self.write(self.folder/'download.json',dict(self.req,at=time.time()))
        flow_pages.publish(self.f.root,2,'offline')
        client.worker_state(2,'page-offline',page='unavailable')
        client.maintain_projects()
        self.assertEqual(self.script_calls,0)
        with server.db() as c:
            c.execute("UPDATE jobs SET state='failed'")
            c.execute("""UPDATE flow_handoffs SET state='expired',payload='{}',result='assist:RECEIPT_ONLY'""")

    def test_expired_intact_original_returns_to_own_gallery_once(self):
        self.expire()
        client.maintain_projects()
        client.maintain_projects()
        self.assertEqual((self.local/'actions').read_text(),'back')
        self.assertEqual(self.script_calls,1)
        self.assertEqual(self.path.read_bytes(),b'test-mp4')
        self.assertTrue(all(c.args[0]['action']=='delivery-state' for c in self.request.call_args_list))

    def test_unsafe_park_is_never_attempted(self):
        self.expire()
        for mode in ('draft','origin','account','verify','tab','pending','asset','history','owner','other'):
            self.mode=mode
            client.maintain_projects()
            self.assertFalse((self.local/'actions').exists(),mode)
        self.assertEqual(self.script_calls,10)

    def test_maintenance_rejects_swapped_file_or_busy_worker(self):
        self.expire()
        client.worker_state(2,'working')
        client.maintain_projects()
        client.worker_state(2,'page-offline',page='unavailable')
        self.path.write_bytes(b'new-data')
        client.maintain_projects()
        self.assertFalse(self.script_calls)


class IdleRefresh(desk.Desk):
    simulator='validate_ego_refresh.js'

    def setUp(self):
        super().setUp()
        self.now=time.time()
        client.worker_state(1,'ready',page='ok')
        client.worker_state(2,'ready',page='ok')

    def write_keepalive(self, age_a=60, age_b=13*3600):
        row=dict(at=self.now-30,
                 A=dict(state='ok',spaceId=11,timeOrigin=(self.now-age_a)*1000),
                 B=dict(state='ok',spaceId=12,timeOrigin=(self.now-age_b)*1000))
        (self.local/'keepalive.json').write_text(json.dumps([row]))
        os.chmod(self.local/'keepalive.json',0o600)

    def test_two_phase_refresh_reloads_aged_idle_lane_and_throttles(self):
        self.write_keepalive(age_a=3600, age_b=13*3600)
        self.mode='agent-panel'
        self.assertIsNone(transport.maybe_refresh_page(client,1))
        self.assertEqual(transport.maybe_refresh_page(client,2),'scheduled')
        self.assertEqual(self.script_calls,0)
        with patch.object(client,'keepalive_lane',return_value={'state':'ok'}) as probe:
            self.assertEqual(client.page_check(2),'cooldown')
            probe.assert_not_called()
            self.assertEqual(client.page_check(1),'ok')
            probe.assert_called_once_with(1)
        # Still waiting while worker-2 has not yet transitioned to page-offline/cooldown.
        self.assertEqual(transport.maybe_refresh_page(client,2),'waiting')
        self.assertEqual(self.script_calls,0)
        client.worker_state(2,'page-offline',page='cooldown')
        self.assertEqual(transport.maybe_refresh_page(client,2),'refreshed')
        self.assertEqual(self.script_calls,1)
        self.assertFalse((self.local/'project-2.refresh').exists())
        self.assertTrue((self.local/'project-2.refreshed').is_file())
        # Throttled within 6 hours even if keepalive still shows old origin.
        client.worker_state(2,'ready',page='ok')
        self.assertIsNone(transport.maybe_refresh_page(client,2))
        self.assertEqual(self.script_calls,1)

    def test_expired_or_blocked_refresh_cleans_up_without_lockout(self):
        self.write_keepalive(age_a=15*3600, age_b=60)
        self.assertEqual(transport.maybe_refresh_page(client,1),'scheduled')
        marker=self.local/'project-1.refresh'
        data=json.loads(marker.read_text())
        data['until']=time.time()-1
        marker.write_text(json.dumps(data))
        self.assertFalse(transport.refresh_active(client,1))
        self.assertFalse(marker.exists())
        self.assertEqual(transport.maybe_refresh_page(client,1),'scheduled')
        client.worker_state(1,'page-offline',page='cooldown')
        self.mode='draft'
        self.assertEqual(transport.maybe_refresh_page(client,1),'skipped')
        self.assertFalse(marker.exists())
        self.assertEqual(self.script_calls,1)


class InputOverlap(unittest.TestCase):
    def test_renewed_thumb_only_video_history_allows_overlap_safely(self):
        inputs_path=str((desk.HERE/'deploy/feimu_inputs.js').resolve())
        code=r"""
const assert=require('node:assert/strict');
const io=require(process.argv[2]);
const FLOW='https://flow.google.com';
const name='input-17988590438260.png';
const up={id:'upload001',src:FLOW+'/asb/upkey1=s256-rw',loaded:true,video:false,generated:false,upload:name};
const vidNew={id:'thumb:rotated_sig_new',src:FLOW+'/asb/rotated_sig_new=s256-rw',loaded:true,video:true,generated:true,upload:''};
const ok=io.checkedView({cards:[up,vidNew],assets:[up.src],frames:[up.src],busy:false},
    ['thumb:rotated_sig_old'],[name],[],true);
assert.equal(ok.added.length,1);
assert.ok(ok.known.includes('thumb:rotated_sig_new') && ok.known.includes('thumb:rotated_sig_old'));
// Reject when history had a durable ID with no overlap.
assert.throws(()=>io.checkedView({cards:[up,vidNew],assets:[up.src],frames:[up.src],busy:false},
    ['durable_id_1'],[name],[],true),/no-match/);
// Reject when thumb-only history card count changed or non-video card appeared.
assert.throws(()=>io.checkedView({cards:[up],assets:[up.src],frames:[up.src],busy:false},
    ['thumb:rotated_sig_old'],[name],[],true),/no-match/);
const imgOld={id:'thumb:fake_img',src:FLOW+'/asb/fake_img=s256-rw',loaded:true,video:false,generated:true,upload:''};
assert.throws(()=>io.checkedView({cards:[up,imgOld],assets:[up.src],frames:[up.src],busy:false},
    ['thumb:rotated_sig_old'],[name],[],true),/no-match/);
"""
        subprocess.run(['node','--input-type=commonjs','-',inputs_path],input=code,text=True,check=True)


if __name__=='__main__':
    unittest.main()
