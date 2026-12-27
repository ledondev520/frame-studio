"""Two real queue consumers and isolated bridge receipts. No online access."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import threading
import unittest
from unittest.mock import patch

import db_runtime
import flow_bridge as bridge
import flow_cli
import flow_dispatch as dispatch
import flow_pages
import flow_handoff as relay
import flow_worker as fw
import server
import validate_flow_handoff as fixtures
from deploy import feimu_ego as client

PROFILE = fixtures.PROFILE


class TwoWorkers(unittest.TestCase):
    def setUp(self):
        # Reuse the real temporary schema and owner reference from the original lease tests.
        self.fixture = fixtures.TestRelay()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.addCleanup(db_runtime.close_thread_connections)
        self.enterContext(patch.dict(os.environ,H3_FLOW_EGO_WORKERS='2'))
        self.initial = self.fixture.jid
        fw.PACER.max_per_hour=0

    def add(self, letter):
        self.fixture.jid=letter*32
        self.fixture.add()
        with server.db() as c:
            c.execute("UPDATE jobs SET shots=?,prompt=? WHERE id=?",
                      (json.dumps([dict(prompt=letter,seconds=0)]),letter,self.fixture.jid))

    def take(self, lane):
        return fw.claim(wid='flow:'+PROFILE, flow_only=True,lane=lane)

    def ticket(self, job, prompt, *, gap=10, hourly=0, video=False):
        args=self.fixture.args[:-1]+[prompt]
        packet=relay.manifest(args,'submit',PROFILE,self.fixture.root,server.now())
        packet.update(lane=job['ego_lane'],dispatch=dict(gap=gap,hourly=hourly,cooldown=60))
        if video:
            packet.update(kind='video',cap=30)
        ticket=relay.create(job,PROFILE,'submit','parallel',packet,1200)
        self.assertEqual(bridge.claim()[0]['ticket'],ticket)
        cost=24 if video else 0
        return dict(action='arm',account=PROFILE,ticket=ticket,project='project-'+prompt,quote=cost,confirm=cost)

    def pair(self, **kw):
        self.add('b')
        return self.ticket(self.take(1),'first',**kw), self.ticket(self.take(2),'second',**kw)

    def start_listener(self, lane, monitored=False, confirm_inputs=False):
        # Real private bridge and IPC stream, with a temporary database and no SSH.
        p=subprocess.Popen([sys.executable,'-B',bridge.__file__],stdin=subprocess.PIPE,
                           stdout=subprocess.PIPE,stderr=subprocess.PIPE,bufsize=0,
                           env=dict(os.environ,STUDIO_DATA=str(self.fixture.root),STUDIO_KEYS=str(self.fixture.root)))
        def close():
            if p.poll() is None:
                p.kill()
            p.communicate(timeout=5)
        self.addCleanup(close)
        p.stdin.write(json.dumps(dict(action='listen',lane=lane,page_check=int(monitored),confirm_inputs=confirm_inputs)).encode()+b'\n')
        self.expect(p,b'PAGE?' if monitored else b'READY')
        return p

    def expect(self, p, value):
        self.assertTrue(select.select([p.stdout],[],[],6)[0], 'bridge timed out')
        self.assertEqual(p.stdout.readline().strip(),value)

    def post(self, lane):
        job=self.take(lane)
        packet=relay.manifest(self.fixture.args,'submit',PROFILE,self.fixture.root,server.now())
        packet.update(lane=lane,dispatch=dict(gap=10,hourly=0,cooldown=60))
        return relay.create(job,PROFILE,'submit','parallel',packet,1200)

    def test_stream_delivers_once_and_routes_manual_to_existing_ticket(self):
        p=self.start_listener(2)
        ticket=self.post(2)
        self.assertFalse(bridge.claim(lane=1)[0])
        self.assertTrue(db_runtime.notify_wake(server.DATA,'flow-ego-2'))
        self.expect(p,b'OFFER')
        with server.ro_db() as c:
            self.assertEqual(bridge.pending(c,2)['id'],ticket)
        temp=self.fixture.root/'work'
        temp.mkdir()
        (self.fixture.root/'profile.json').write_text('{}')
        with patch.object(client,'BASE',temp),patch.object(client.subprocess,'run'), \
                patch.object(client,'SCRIPT',Path(__file__)):
            with patch.object(client,'fast',return_value=dict(status='MANUAL')) as fast:
                client.offer(2,p.stdout,p.stdin)
                fast.assert_called_once()
            self.expect(p,b'READY')
            self.assertEqual((client.home(ticket)/'input-0.png').read_bytes(),self.fixture.ref.read_bytes())
            alert,_=bridge.claim(operator=True)
            result=client.fast(alert)
            self.assertEqual((result['ticket'],result['status']),(ticket,'MANUAL'))
            self.assertFalse(bridge.claim(operator=True)[0])
            req=dict(action='arm',ticket=ticket,account=PROFILE,project='operator-project',quote=0,confirm=0)
            self.assertEqual(bridge.update(req),'CLICK_ONCE')
            with self.assertRaises(ValueError):
                bridge.update(req)

    def test_disconnect_before_ack_never_consumes_ticket(self):
        p=self.start_listener(1)
        ticket=self.post(1)
        self.assertTrue(db_runtime.notify_wake(server.DATA,'flow-ego-1'))
        self.expect(p,b'OFFER')
        p.stdin.write(b'DECLINE\n')
        self.assertEqual(p.wait(timeout=6),0)
        self.assertEqual(bridge.claim(operator=True)[0]['ticket'],ticket)
        self.assertFalse(bridge.claim()[0])

    def test_renderer_cannot_mask_missing_or_stale_editors(self):
        self.assertEqual(server.flow_health(),'ok')
        flow_pages.publish(server.DATA,1,'offline')
        self.assertEqual(server.flow_health(),'offline')
        with server.ro_db() as c:
            self.assertFalse(server.flow_state(c)['online'])
        self.assertIsNone(self.take(1))
        self.assertIsNone(self.take(2))
        flow_pages.publish(server.DATA,2,'ready')
        self.assertEqual(server.flow_health(),'ok')
        self.assertIsNone(self.take(1))
        stamp=server.now()-51
        os.utime(flow_pages.directory(server.DATA)/'2',(stamp,stamp))
        self.assertIsNone(self.take(2))
        self.assertEqual(server.flow_health(),'offline')
        flow_pages.publish(server.DATA,2,'busy')
        self.assertIsNone(self.take(2))
        flow_pages.publish(server.DATA,2,'ready')
        self.assertEqual(self.take(2)['ego_lane'],2)

    def test_live_page_rejection_has_no_claim_or_authorization(self):
        p=self.start_listener(1,monitored=True)
        p.stdin.write(b'OK\n')
        # A reply always follows a reported state, even on a wake without work.
        self.assertTrue(db_runtime.notify_wake(server.DATA,'flow-ego-1'))
        self.expect(p,b'PAGE?')
        p.stdin.write(b'OK\n')
        ticket=self.post(1)
        self.assertEqual(bridge.claim(operator=True),({},[]))
        self.assertTrue(db_runtime.notify_wake(server.DATA,'flow-ego-1'))
        self.expect(p,b'OFFER')
        work=self.fixture.root/'work'
        work.mkdir()
        with patch.object(client,'BASE',work),patch.object(client,'page_check',return_value='page-missing'), \
             patch.object(client,'fast') as fast:
            self.assertEqual(client.offer(1,p.stdout,p.stdin,monitored=True),'page-missing')
            fast.assert_not_called()
        self.expect(p,b'PAGE?')
        self.assertEqual(server.flow_health(),'offline')
        with server.ro_db() as c:
            row=c.execute('select state,result,armed_at from flow_handoffs where id=?',(ticket,)).fetchone()
            self.assertEqual(tuple(row),('expired','page-offline',None))
        self.assertFalse(list(work.iterdir()))
        p.stdin.write(b'OFF\n')

    def test_mac_checks_on_connect_and_again_before_take(self):
        # Associate elapsed time with each incoming message, not internal clock reads.
        clock=[0]
        class Timeline(io.BytesIO):
            ticks=iter((1,2,3,4,70,71))
            def readline(self,*args):
                clock[0]=next(self.ticks)
                return super().readline(*args)
        class Stream:
            def __enter__(self):
                self.stdin=io.BytesIO()
                self.stdout=Timeline(b'PAGE?\nPAGE?\nOFFER\nPAGE?\nPAGE?\n')
                return self
            def __exit__(self,*args):
                pass
            def poll(self):
                return 0
            def kill(self):
                raise AssertionError('fresh heartbeat timed out')
        stream=Stream()
        with patch.object(client.subprocess,'Popen',return_value=stream), \
             patch.object(client,'page_check',side_effect=['ok','auth','ok']) as check, \
             patch.object(client,'notify_gap') as warn,patch.object(client,'worker_state') as state, \
             patch.object(client.time,'monotonic',side_effect=lambda:clock[0]):
            with self.assertRaises(ConnectionError):
                client.listen(2)
            self.assertEqual(check.call_count,3)
            warn.assert_called_once_with(2,'auth')
            state.assert_called_with(2,'ready',page='ok')
            request,*responses=stream.stdin.getvalue().splitlines()
            self.assertEqual(json.loads(request),dict(action='listen',lane=2,page_check=1,confirm_inputs=True))
            self.assertEqual(responses,[b'OK',b'OK',b'SKIP',b'OFF',b'OK'])

    def test_live_editors_skip_historical_review_for_all_thirteen(self):
        for lane in (1,2):
            flow_pages.publish(server.DATA,lane,'ready')
        relay.hold(PROFILE,-2)
        for letter in 'bcdefghijklm':
            self.add(letter)
        with patch.object(relay,'signal') as wake,patch.object(fw,'run') as driver:
            for index in range(13):
                lane=2-index%2
                job=self.take(lane)
                self.assertIsNotNone(job)
                def consume(_):
                    packet,_=bridge.claim(lane=lane)
                    self.assertEqual((packet['mode'],packet['lane']),('submit',lane))
                    req=dict(action='arm',ticket=packet['ticket'],account=PROFILE,quote=0,confirm=0,
                             project='project-'+str(lane))
                    self.assertEqual(bridge.update(req),'CLICK_ONCE')
                    with self.assertRaises(ValueError):
                        bridge.update(req)
                    # Local, distinct stand-ins for the resident's receipts. No external service.
                    buf=subprocess.check_output(['ffmpeg','-v','error','-f','lavfi','-i',
                        f'color=0x{index*16:02x}80fa:s=512x512','-frames:v','1','-threads','1',
                        '-c:v','png','-f','image2pipe','-'])
                    self.assertEqual(bridge.receive(dict(req,action='finish',matched=True,source=f'fixture-{index}',
                        digest=hashlib.sha256(buf).hexdigest(),size=len(buf)),io.BytesIO(buf)),'RETURNED')
                with patch.object(fw._stopping,'wait',side_effect=consume):
                    fw.work(job,profile=PROFILE,home=str(self.fixture.root))
        wake.assert_not_called()
        driver.assert_not_called()
        with server.ro_db() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM flow_handoffs WHERE mode='check'").fetchone()[0],0)
            self.assertEqual(c.execute("SELECT COUNT(DISTINCT job) FROM flow_handoffs WHERE armed_at IS NOT NULL").fetchone()[0],13)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM jobs WHERE state='done' AND tries=1").fetchone()[0],13)

    def test_live_page_issue_only_stops_that_ticket(self):
        for lane in (1,2):
            flow_pages.publish(server.DATA,lane,'ready')
        fw.PACER.waf_cooldown_sec=1200
        self.add('b')
        self.add('c')
        job=self.take(1)
        self.fixture.args[-1]='independent second request'
        other=self.post(2)
        def consume(_):
            packet,_=bridge.claim(lane=1)
            req=dict(action='arm',ticket=packet['ticket'],account=PROFILE,quote=0,confirm=0,project='project-A')
            self.assertEqual(bridge.update(dict(req,action='hold',reason='auth')),'HELD')
            with self.assertRaises(ValueError):
                bridge.update(req)
            self.assertEqual(bridge.update(dict(req,action='stop',reason='auth')),'STOPPED')
        with patch.object(fw._stopping,'wait',side_effect=consume) as wait:
            fw.work(job,profile=PROFILE,home=str(self.fixture.root))
        wait.assert_called_once()
        with server.ro_db() as c:
            self.assertEqual(tuple(c.execute("SELECT result,armed_at FROM flow_handoffs WHERE job=?",(job['id'],)).fetchone()),('auth',None))
        self.assertEqual(fw.PACER.waf_remaining(PROFILE),0)
        self.assertEqual(bridge.claim(lane=2)[0]['ticket'],other)
        req=dict(action='arm',ticket=other,account=PROFILE,quote=0,confirm=0,project='project-B')
        self.assertEqual(bridge.update(req),'CLICK_ONCE')
        self.assertEqual(bridge.update(dict(req,action='hold',reason='restricted')),'HELD')
        self.assertEqual(bridge.update(dict(req,action='stop',reason='restricted')),'STOPPED')
        self.assertFalse(relay.needs_check(PROFILE))
        with self.assertRaises(ValueError):
            bridge.update(req)
        self.assertIsNotNone(self.take(1))

    def test_live_editor_respects_current_account_cooldown(self):
        for lane in (1,2):
            flow_pages.publish(server.DATA,lane,'ready')
        relay.hold(PROFILE,1200)
        for lane in (1,2):
            self.assertIsNone(self.take(lane))

    def test_restart_never_converts_historical_text_to_new_timer(self):
        fw.PACER.waf_cooldown_sec=1200
        flow_pages.publish(server.DATA,2,'ready')
        with server.db() as c:
            c.execute("UPDATE jobs SET state='failed',message='UNUSUAL_ACTIVITY' WHERE id=?",(self.initial,))
            c.execute("""INSERT INTO usage_events(ts,day,job_id,provider,action,model)
                         VALUES(?, 'today', ?, 'flow','render_image','nano3')""",(server.now()-30,self.initial))
        self.add('b')
        fw.restore_pacing()
        self.assertEqual(fw.PACER.waf_remaining(PROFILE),0)
        self.assertEqual(fw.PACER.slot_status(PROFILE)['hourly_used'],1)
        self.assertEqual(self.take(2)['id'],'b'*32)
        relay.hold(PROFILE,1200)
        fw.PACER.reset()
        fw.restore_pacing()
        self.assertGreater(fw.PACER.waf_remaining(PROFILE),1100)

    def check_once(self, result):
        relay.hold(PROFILE,-2)
        fw.PACER.waf_cooldown_sec=1200
        self.assertIsNone(self.take(2))
        job=self.take(1)
        clock=[100.0]
        def review(ticket):
            if result=='timeout':
                clock[0]+=241
                return True
            packet,files=bridge.claim(operator=True)
            self.assertEqual((packet['mode'],packet['reason'],packet['lane'],files),('check','recheck',1,[]))
            self.assertNotIn('prompt',packet)
            with self.assertRaises(ValueError):
                bridge.update(dict(ticket=ticket,action='arm',account=PROFILE,quote=0,confirm=0))
            self.assertEqual(bridge.update(dict(action='stop',ticket=ticket,reason=result)),'STOPPED')
            if result in ('restricted','auth'):
                with server.ro_db() as c:
                    until=c.execute('SELECT until_ts FROM flow_holds WHERE review=1').fetchone()[0]
                    self.assertGreaterEqual(until,server.now()+1200)
            return True
        with patch.object(relay,'signal',side_effect=review) as wake, patch.object(fw,'run') as driver, \
                patch.object(relay.time,'monotonic',side_effect=lambda:clock[0]), \
                patch.object(fw._stopping,'wait',return_value=False):
            fw.work(job,profile=PROFILE,home=str(self.fixture.root))
        driver.assert_not_called()
        self.assertEqual(wake.call_count,1)
        return job

    def test_failed_review_keeps_all_thirteen_pending_until_positive_check(self):
        for letter in 'bcdefghijklm':
            self.add(letter)
        before=server.now()
        job=self.check_once('restricted')
        with server.ro_db() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM jobs WHERE state='queued' AND tries=0 AND lease IS NULL").fetchone()[0],13)
            self.assertEqual(c.execute("SELECT count(*) FROM flow_handoffs WHERE armed_at IS NOT NULL").fetchone()[0],0)
            until,review=c.execute('SELECT until_ts,review FROM flow_holds').fetchone()
            self.assertEqual(review,1)
            self.assertGreaterEqual(until,before+1200)
        for lane in (1,2):
            self.assertIsNone(self.take(lane))
        with server.db() as c:
            c.execute('UPDATE flow_holds SET until_ts=0')
        self.assertIsNone(self.take(2))
        same=self.take(1)
        self.assertEqual((same['id'],same['tries']),(job['id'],1))
        def approve(ticket):
            packet,_=bridge.claim(operator=True)
            self.assertEqual(packet['mode'],'check')
            self.assertEqual(bridge.update(dict(ticket=ticket,action='checked',account=PROFILE,ready=True)),'CHECKED')
            return True
        with patch.object(relay,'signal',side_effect=approve),patch.object(fw._stopping,'wait',return_value=False):
            relay.guard(fw,same,self.fixture.args,self.fixture.out,PROFILE,self.fixture.root,server.now())
        self.assertFalse(relay.needs_check(PROFILE))
        self.assertEqual(bridge.update(self.ticket(same,'first')),'CLICK_ONCE')

    def test_unconfirmed_review_preserves_queue_and_expires_claim(self):
        for reason in ('uncertain','auth','unavailable','timeout'):
            with server.db() as c:
                c.execute('DELETE FROM flow_holds')
            job=self.check_once(reason)
            with server.ro_db() as c:
                self.assertEqual(tuple(c.execute('SELECT state,tries FROM jobs').fetchone()),('queued',0))
                self.assertGreater(c.execute('SELECT until_ts FROM flow_holds WHERE review=1').fetchone()[0],server.now()+1100)
                ticket=c.execute('SELECT id FROM flow_handoffs WHERE lease=?',(job['lease'],)).fetchone()[0]
            with self.assertRaises(ValueError):
                bridge.update(dict(ticket=ticket,action='checked',account=PROFILE,ready=True))

    def test_previous_click_never_requeued_after_check(self):
        with server.db() as c:
            c.execute("""INSERT INTO flow_handoffs(id,job,lease,profile,mode,state,reason,created,expires,payload,armed_at)
                      VALUES('old',?,'earlier',?,'submit','stopped','parallel',1,2,'{}',1)""",(self.initial,PROFILE))
        self.check_once('uncertain')
        with server.ro_db() as c:
            self.assertEqual(c.execute('SELECT state FROM jobs').fetchone()[0],'failed')

    def test_previous_shot_is_not_a_fresh_order(self):
        with server.db() as c:
            c.execute("INSERT INTO shot_checkpoints VALUES(?,0,'spec','sha',123,1)",(self.initial,))
        self.check_once('restricted')
        with server.ro_db() as c:
            self.assertEqual(c.execute('SELECT state FROM jobs').fetchone()[0],'failed')
            self.assertEqual(c.execute('SELECT count(*) FROM shot_checkpoints').fetchone()[0],1)

    def test_decline_releases_same_order_to_healthy_lane(self):
        flow_pages.publish(server.DATA,1,'ready')
        job=self.take(1)
        def decline(_):
            with server.db() as c:
                c.execute("UPDATE flow_handoffs SET state='expired',result='page-offline' WHERE state='pending'")
            flow_pages.publish(server.DATA,1,'offline')
            return False
        with patch.object(fw._stopping,'wait',side_effect=decline), patch.object(relay,'signal') as signal:
            fw.work(job,profile=PROFILE,home=str(self.fixture.root))
        signal.assert_not_called()
        self.assertIsNone(self.take(1))
        flow_pages.publish(server.DATA,2,'ready')
        replacement=self.take(2)
        self.assertEqual((replacement['id'],replacement['tries']),(job['id'],1))

    def test_disconnect_after_transfer_forbids_generation(self):
        p=self.start_listener(1)
        ticket=self.post(1)
        db_runtime.notify_wake(server.DATA,'flow-ego-1')
        self.expect(p,b'OFFER')
        p.stdin.write(b'TAKE\n')
        with patch.object(client,'BASE',self.fixture.root):
            self.assertEqual(client.unpack(p.stdout)['ticket'],ticket)
            p.stdin.write(b'UNKNOWN\n')
            self.expect(p,b'READY')
            alert,_=bridge.claim(operator=True)
            self.assertEqual(client.fast(alert)['status'],'RECEIPT_ONLY')
        with self.assertRaises(ValueError):
            bridge.update(dict(action='arm',ticket=ticket,account=PROFILE,project='operator-project',quote=0,confirm=0))

    def test_already_armed_cannot_be_downgraded(self):
        ticket=self.post(1)
        self.assertEqual(bridge.claim(lane=1)[0]['ticket'],ticket)
        req=dict(action='arm',ticket=ticket,account=PROFILE,project='unique-project',quote=0,confirm=0)
        self.assertEqual(bridge.update(req),'CLICK_ONCE')
        bridge.pass_to_operator(ticket,'MANUAL')
        self.assertEqual(bridge.claim(operator=True)[0],f'ASSIST:{ticket}:REVIEW_ONLY')
        with self.assertRaises(ValueError):
            bridge.update(req)

    def test_stale_listener_escalates_without_second_lease(self):
        job=self.take(2)
        clock=[100.0]
        woke=[]
        def advance(seconds):
            clock[0]+=seconds
            return False
        def signal(ticket):
            woke.append((clock[0],ticket))
            req,_=bridge.claim(operator=True)
            self.assertEqual(req['ticket'],ticket)
            bridge.update(dict(ticket=ticket,action='stop',reason='unavailable'))
            return True
        channel=db_runtime.WakeChannel(db_runtime.wake_socket_path(server.DATA,'flow-ego-2'))
        with channel,patch.object(relay,'signal',side_effect=signal), \
                patch.object(relay.time,'monotonic',side_effect=lambda:clock[0]), \
                patch.object(fw._stopping,'wait',side_effect=advance):
            with self.assertRaises(flow_cli.ClipDeliveryError):
                relay.exchange(fw,job,self.fixture.args,self.fixture.out,PROFILE,self.fixture.root,
                               server.now(),'submit','parallel')
            self.assertTrue(channel.wait(0))
        self.assertEqual([ts for ts,_ in woke],[106])
        self.assertFalse(bridge.claim()[0])

    def test_operator_notification_is_not_a_new_submission(self):
        job=self.take(1)
        sent=[]
        def consume(_):
            if not sent:
                packet,_=bridge.claim(lane=1)
                bridge.pass_to_operator(packet['ticket'],'REVIEW_ONLY')
            return False
        def assist(nonce):
            sent.append(nonce)
            alert,_=bridge.claim(operator=True)
            _,ticket,status=alert.split(':')
            self.assertEqual(nonce,ticket+'-help')
            self.assertEqual(status,'REVIEW_ONLY')
            bridge.update(dict(ticket=ticket,action='stop',reason='uncertain'))
            return True
        with db_runtime.WakeChannel(db_runtime.wake_socket_path(server.DATA,'flow-ego-1')), \
                patch.object(relay,'signal',side_effect=assist),patch.object(fw._stopping,'wait',side_effect=consume):
            with self.assertRaises(flow_cli.ClipDeliveryError):
                relay.exchange(fw,job,self.fixture.args,self.fixture.out,PROFILE,self.fixture.root,
                               server.now(),'submit','parallel')
        self.assertEqual(len(sent),1)
        self.assertFalse(bridge.claim(operator=True)[0])

    def test_competing_claims_cap_two(self):
        self.add('b')
        self.add('c')
        def claim(i):
            try:
                return self.take(i)
            finally:
                db_runtime.close_thread_connections()
        with ThreadPoolExecutor(max_workers=3) as pool:
            rows=[r for r in pool.map(claim,[1,2,1]) if r]
        self.assertEqual(len(rows),2)
        self.assertEqual(len({r['lease'] for r in rows}),2)
        self.assertEqual({r['id'] for r in rows},{self.initial,'b'*32})
        with server.ro_db() as c:
            self.assertEqual(tuple(c.execute("SELECT state,tries FROM jobs WHERE id=?",('c'*32,)).fetchone()),('queued',0))

    def test_real_queue_overlap_distinct_results(self):
        self.add('b')
        self.add('c')
        with server.db() as c:
            c.execute("UPDATE jobs SET shots=json_set(shots,'$[0].model','nano-pro') WHERE id=?", (self.initial,))
        barrier=threading.Barrier(2,timeout=12)
        def wake(ticket):
            barrier.wait()
            packet, files=bridge.claim()
            self.assertEqual(packet['reason'],'parallel')
            self.assertEqual(packet['model'],'nano3')
            self.assertEqual(files,[self.fixture.ref])
            lane=packet['lane']
            req=dict(action='arm',ticket=packet['ticket'],project='project-'+str(lane),
                     account=PROFILE,quote=0,confirm=0)
            self.assertEqual(bridge.update(req),'CLICK_ONCE')
            barrier.wait()
            self.assertIsNone(self.take(1))
            color='red' if packet['prompt']=='b' else 'blue'
            buf=subprocess.check_output(['ffmpeg','-v','error','-f','lavfi','-i','color='+color+':s=512x512',
                    '-frames:v','1','-threads','1','-c:v','png','-f','image2pipe','-'])
            result=bridge.receive(dict(req,action='finish',matched=True,source='fixture-'+color,
                digest=hashlib.sha256(buf).hexdigest(),size=len(buf)),io.BytesIO(buf))
            self.assertEqual(result,'RETURNED')
            return True
        def consume(lane):
            try:
                fw.work(self.take(lane),profile=PROFILE,home=str(self.fixture.root))
            finally:
                db_runtime.close_thread_connections()
        with patch.object(relay,'signal',side_effect=wake), patch.object(fw,'run') as driver, \
                patch.object(fw._stopping,'wait',return_value=False),ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(consume,[1,2]))
            driver.assert_not_called()
        with server.ro_db() as c:
            rows=c.execute("""SELECT j.id,j.state,j.tries,j.media_sha,h.source FROM jobs j
                JOIN flow_handoffs h ON j.id=h.job ORDER BY j.id""").fetchall()
            self.assertEqual([(r[0],r[1],r[2],r[4]) for r in rows],[
                (self.initial,'done',1,'fixture-blue'),('b'*32,'done',1,'fixture-red')])
            self.assertNotEqual(rows[0][3],rows[1][3])
            self.assertEqual(c.execute("SELECT COUNT(*) FROM usage_events WHERE provider='flow' AND model='nano3'").fetchone()[0],2)
        self.assertEqual(self.take(1)['id'],'c'*32)

    def test_same_input_cannot_start_twice(self):
        self.add('b')
        self.ticket(self.take(1),'same')
        with self.assertRaises(flow_cli.ClipDeliveryError):
            self.ticket(self.take(2),'same')

    def test_project_is_not_a_receipt_and_asset_cannot_be_used_twice(self):
        job=self.take(1)
        req=self.ticket(job,'first')
        self.assertEqual(bridge.update(req),'CLICK_ONCE')
        raw=b'fixture'
        fields=dict(req,action='finish',matched=True,source=req['project'],
                    digest=hashlib.sha256(raw).hexdigest(),size=len(raw))
        with self.assertRaisesRegex(ValueError,'individual work'):
            bridge.receive(fields,io.BytesIO(raw))
        with server.db() as c:
            c.execute("UPDATE flow_handoffs SET source='seen-asset' WHERE id=?", (req['ticket'],))
        with patch.object(bridge,'validate'), self.assertRaisesRegex(ValueError,'work already used'):
            bridge.receive(dict(fields,source='seen-asset'),io.BytesIO(raw))

    def test_same_project_cannot_arm_twice(self):
        a,b=self.pair(gap=0)
        self.assertEqual(bridge.update(a),'CLICK_ONCE')
        for project in (a['project'],None):
            with self.assertRaises(ValueError):
                bridge.update(dict(b,project=project))

    def test_simultaneous_permissions_are_staggered(self):
        a,b=self.pair()
        def arm(req):
            try:
                return bridge.update(req)
            finally:
                db_runtime.close_thread_connections()
        now=server.now()
        with patch.object(server,'now',return_value=now),ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(arm,[a,b]))
        self.assertCountEqual(results,['CLICK_ONCE',('wait',11)])
        second=[a,b][results.index(('wait',11))]
        with patch.object(server,'now',return_value=now+11):
            self.assertEqual(bridge.update(second),'CLICK_ONCE')
        with self.assertRaises(ValueError):
            bridge.update(second)

    def test_hold_during_wait_blocks_other_lane(self):
        a,b=self.pair()
        self.assertEqual(bridge.update(a),'CLICK_ONCE')
        self.assertEqual(bridge.update(b)[0],'wait')
        self.assertEqual(bridge.update(dict(a,action='hold',reason='restricted')),'HELD')
        with self.assertRaises(ValueError):
            bridge.update(b)
        with server.ro_db() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM flow_handoffs WHERE armed_at IS NOT NULL").fetchone()[0],1)

    def test_hourly_limit_is_shared(self):
        a,b=self.pair(gap=0,hourly=1)
        self.assertEqual(bridge.update(a),'CLICK_ONCE')
        with self.assertRaises(ValueError):
            bridge.update(b)

    def test_same_balance_not_promised_twice(self):
        a,b=self.pair(gap=0,video=True)
        with server.db() as c:
            c.execute("UPDATE flow_status SET accounts=?",(json.dumps([dict(name=PROFILE,credits=30,online=True)]),))
        self.assertEqual(bridge.update(a),'CLICK_ONCE')
        with self.assertRaises(ValueError):
            bridge.update(b)

    def test_owner_probe_waits_for_its_page_without_blocking_normal_work(self):
        for lane in (1,2):
            flow_pages.publish(server.DATA,lane,'ready')
        with server.db() as c:
            c.execute("UPDATE jobs SET precision='quantized',seconds=3,archived=1,request=? WHERE id=?",
                      ('feimu-probe-B-'+'a'*32,self.initial))
            c.execute("UPDATE flow_status SET accounts=?", (json.dumps([
                dict(name=PROFILE,online=True,credits=30)]),))
        self.assertIsNone(self.take(1))
        self.assertIsNone(fw.claim(flow_only=True,wid='flow:'+PROFILE))
        flow_pages.publish(server.DATA,2,'offline')
        self.assertIsNone(self.take(2))
        self.add('b')
        with server.db() as c:
            c.execute("UPDATE jobs SET precision='quantized',seconds=3,archived=1 WHERE id=?",('b'*32,))
        self.assertEqual(self.take(1)['id'],'b'*32)
        with server.db() as c:
            c.execute("UPDATE jobs SET state='done' WHERE id=?",('b'*32,))
        flow_pages.publish(server.DATA,2,'ready')
        job=self.take(2)
        self.assertEqual((job['id'],job['ego_lane'],job['tries']),(self.initial,2,1))

    def test_public_and_regular_jobs_cannot_pin_a_probe(self):
        job=dict(visitor=None,archived=1,strict_flow=1,engine='flow',precision='quantized',
                 request='feimu-probe-A-'+'1'*32)
        self.assertEqual(dispatch.probe_lane(job),1)
        for change in [dict(visitor='guest'),dict(archived=0),dict(strict_flow=0),dict(engine='auto'),
                       dict(precision='image-bf16'),dict(request='feimu-probe-B-typo'),dict(request=None)]:
            self.assertIsNone(dispatch.probe_lane({**job,**change}))

    def test_video_waits_for_first_balance_after_restart(self):
        with server.db() as c:
            c.execute("UPDATE jobs SET precision='quantized',seconds=5 WHERE id=?", (self.initial,))
            c.execute("UPDATE flow_status SET accounts=?", (json.dumps([
                dict(name=PROFILE,online=True,credits=None),
                dict(name='other',online=True,credits=100)]),))
        for lane in (1,2):
            self.assertIsNone(self.take(lane))
        with server.db() as c:
            self.assertEqual(tuple(c.execute("SELECT state,tries,lease FROM jobs WHERE id=?",
                                            (self.initial,)).fetchone()),('queued',0,None))
            c.execute("UPDATE flow_status SET accounts=?", (json.dumps([
                dict(name=PROFILE,online=True,credits=30)]),))
        job=self.take(2)
        self.assertEqual((job['id'],job['tries'],job['ego_lane']),(self.initial,1,2))
        self.assertIsNone(self.take(1))

    def test_driver_only_work_remains_exclusive(self):
        self.add('b')
        with server.db() as c:
            c.execute("UPDATE jobs SET quality='refine_pro' WHERE id=?",(self.initial,))
        self.assertIsNone(self.take(2))
        self.assertEqual(self.take(1)['wid'],'flow:'+PROFILE)
        self.assertIsNone(self.take(2))

    def test_disabled_and_unrelated_accounts(self):
        with patch.dict(os.environ,H3_FLOW_EGO_WORKERS='1'):
            self.assertFalse(dispatch.paired(PROFILE))
            self.assertIsNone(self.take(2))
        self.assertFalse(dispatch.paired('another'))
        with server.db() as c:
            c.execute("UPDATE jobs SET engine='vertex'")
        self.assertIsNone(self.take(1))
        self.assertIsNone(self.take(2))

    def test_unclaimed_pair_never_switches_to_a_new_project(self):
        job=self.take(1)
        clock=[100.0]
        def advance(_):
            clock[0]+=241
            return False
        with patch.object(relay,'signal',return_value=True), patch.object(relay.time,'monotonic',side_effect=lambda:clock[0]), \
                patch.object(fw._stopping,'wait',side_effect=advance):
            fw.work(job,profile=PROFILE,home=str(self.fixture.root))
        self.assertEqual(bridge.claim(),({},[]))
        self.assertIsNone(self.take(2))
        self.assertIsNone(self.take(1))
        with server.db() as c:
            self.assertEqual(c.execute("SELECT state FROM jobs WHERE id=?", (self.initial,)).fetchone()[0], 'queued')
            c.execute("UPDATE flow_handoffs SET created=created-601 WHERE result='unclaimed'")
        self.assertEqual(self.take(1)['ego_lane'], 1)


if __name__=='__main__':
    unittest.main()
