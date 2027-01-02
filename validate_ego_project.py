"""Exercise idle editor maintenance through the real bridge and Mac client, without network or Flow."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

import flow_bridge as bridge
import flow_handoff
import flow_pages
import flow_worker
import server
import validate_flow_handoff as fixtures
from deploy import feimu_ego as client

HERE=Path(__file__).resolve().parent
PROFILE=fixtures.PROFILE


class Desk(unittest.TestCase):
    simulator='validate_ego_project.js'

    def setUp(self):
        self.f=fixtures.TestRelay()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.enterContext(patch.dict(os.environ,H3_FLOW_EGO_WORKERS='2'))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.local=self.f.root/'mac'
        self.local.mkdir(mode=0o700)
        (self.local/'projects.enabled').touch()
        work=self.local/'work'
        work.mkdir()
        self.enterContext(patch.object(client,'BASE',work))
        self.enterContext(patch.object(client,'SCRIPT',HERE/'deploy/feimu_flow.js'))
        self.enterContext(patch.object(client,'browser_available',return_value=None))
        self.notify=self.enterContext(patch.object(client,'notify_gap'))
        self.request=self.enterContext(patch.object(client,'request',side_effect=bridge.project_state))
        self.script_calls=0
        self.mode='ok'
        run=subprocess.run
        def simulator(cmd,**kw):
            self.assertEqual(cmd,['ego-browser','nodejs'])
            self.script_calls+=1
            prelude=(HERE/self.simulator).read_text()
            kw['input']=prelude+'\n'+kw['input']
            if self.simulator=='validate_ego_draft.js' and self.mode in ('ok','single'):
                kw['input']+="\nawait runFlow(local+'/work','keepalive','PROBE ',testLane);"
            return run(['node','--input-type=module','-',str(self.local),self.mode],**kw)
        self.enterContext(patch.object(subprocess,'run',side_effect=simulator))
        shutil.copy(HERE/'deploy/feimu_gallery.js',self.local)
        self.profile=dict(account=PROFILE,profileId='browser',
                          projects={'1':dict(project='project-A',label='p1'),'2':dict(project='project-B',label='p2')})
        self.write('profile.json',self.profile)
        self.status()
        for n in (1,2):
            flow_pages.publish(server.DATA,n,'ready')
            self.write(f'worker-{n}.json',dict(lane=n,state='page-offline',page='page-held'))

    def status(self,**details):
        account=dict(name=PROFILE,online=True,ego_workers=2,credits=500)
        account.update(details)
        with server.db() as c:
            c.execute('UPDATE flow_status SET auth=1,accounts=?',(json.dumps([account]),))

    def write(self,name,obj):
        client.exclusive(self.local/name,json.dumps(obj).encode())


class AlertWindow(unittest.TestCase):
    def test_quiet_recovery_one_alert_per_interruption(self):
        with patch.object(client,'notify_gap') as notify, patch.object(client.time,'monotonic') as clock:
            clock.return_value=0
            since=client.check_gap(1,'page-missing',None)
            clock.return_value=65
            since=client.check_gap(1,'page-missing',since)
            self.assertIsNone(client.check_gap(1,'ok',since))
            notify.assert_not_called()
            since=client.check_gap(2,'page-held',None)
            clock.return_value=186
            since=client.check_gap(2,'page-held',since)
            client.check_gap(2,'page-held',since)
            notify.assert_called_once_with(2,'page-held')
            client.check_gap(2,'auth',client.check_gap(2,'ok',since))
            notify.assert_called_with(2,'auth')

    def test_gap_report_only_known_reason(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(client,'BASE',Path(tmp)/'work'), \
             patch.object(client,'request') as send:
            client.worker_state(1,'page-offline',page='page-held')
            client.report_gap(1)
            send.assert_not_called()
            with patch.object(client.time,'time',return_value=client.time.time()+90):
                client.report_gap(1)
            send.assert_called_once_with(dict(action='station-gap',lane=1,reason='page-held'))


class Spaces(Desk):
    simulator='validate_ego_spaces.js'

    def setUp(self):
        super().setUp()
        self.profile['projects']['2']['label']='p1'
        (self.local/'profile.json').write_text(json.dumps(self.profile))
        self.request.side_effect=bridge.restart_state
        (self.local/'spaces.enabled').touch(mode=0o600)
        self.now=int(time.time())
        self.session=dict(pid=123,started=self.now-90,
                          binding=client.hashlib.sha256((self.local/'profile.json').read_bytes()).hexdigest())
        self.enterContext(patch.object(client,'browser_session',return_value=self.session))
        self.previous=dict(pid=100,started=self.now-1800,binding=self.session['binding'])
        self.history=[dict(at=self.now-165,session=self.previous,
                           A=dict(state='ok',spaceId=4,timeOrigin=1),B=dict(state='ok',spaceId=5,timeOrigin=2))]
        self.write('keepalive.json',self.history)
        for n in (1,2):
            flow_pages.publish(server.DATA,n,'offline')
            (self.local/f'worker-{n}.json').write_text(json.dumps(dict(
                lane=n,state='page-offline',page='page-missing',at=self.now-35)))

    def actions(self):
        path=self.local/'actions'
        return path.read_text().splitlines() if path.exists() else []

    def test_reopen_only_the_bound_projects_once(self):
        client.maintain_projects()
        client.maintain_projects()
        self.assertEqual(self.actions(),['space1','original1','space2','original2'])
        self.assertEqual(self.script_calls,1)
        self.assertEqual(client.private_json(self.local/'profile.json'),self.profile)
        with server.ro_db() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM flow_handoffs').fetchone()[0],0)
            self.assertEqual(c.execute("SELECT state FROM jobs").fetchone()[0],'queued')
        for n in (1,2):
            self.assertEqual(client.private_json(self.local/f'worker-{n}.json')['state'],'page-offline')

    def test_previous_session_requires_two_valid_probes(self):
        with patch.object(client,'keepalive_lane',side_effect=[dict(state='ok'),dict(state='busy')]):
            client.keepalive()
        self.assertNotIn('session',client.private_json(self.local/'keepalive.json')[-1])
        with patch.object(client,'keepalive_lane',side_effect=[self.history[0]['A'],self.history[0]['B']]):
            client.keepalive()
        self.assertEqual(client.private_json(self.local/'keepalive.json')[-1]['session'],self.session)
        client.maintain_projects()
        self.assertEqual(self.script_calls,0)

    def test_no_restart_no_prior_proof_and_changed_profile(self):
        for old in (self.session,dict(self.previous,binding='other'),None):
            self.history[0]['session']=old or {}
            (self.local/'keepalive.json').write_text(json.dumps(self.history))
            client.maintain_projects()
        self.request.assert_not_called()
        self.assertEqual(self.script_calls,0)

    def test_no_recovery_for_held_single_or_manual_shutdown(self):
        self.history.append(dict(at=self.now-60,A=dict(state='browser-closed'),B=dict(state='browser-closed')))
        (self.local/'keepalive.json').write_text(json.dumps(self.history))
        client.maintain_projects()
        (self.local/'keepalive.json').write_text(json.dumps(self.history[:1]))
        with patch.object(client,'browser_session',return_value=None):
            client.maintain_projects()
        for state in ['page-held','auth','restricted','ok']:
            (self.local/'worker-2.json').write_text(json.dumps(dict(
                lane=2,state='page-offline',page=state,at=self.now-10)))
            client.maintain_projects()
        self.request.assert_not_called()
        self.assertEqual(self.script_calls,0)

    def test_server_conflicts_never_open_spaces(self):
        flow_pages.publish(server.DATA,1,'ready')
        client.maintain_projects()
        flow_pages.publish(server.DATA,1,'offline')
        self.status(cooling_until=self.now+3600)
        client.maintain_projects()
        self.status()
        with server.db() as c:
            c.execute('INSERT INTO flow_holds VALUES(?,?,?)',(PROFILE,0,1))
        client.maintain_projects()
        with server.db() as c:
            c.execute('DELETE FROM flow_holds')
            c.execute("UPDATE jobs SET state='running'")
        client.maintain_projects()
        self.assertEqual(self.script_calls,0)
        self.assertEqual(self.request.call_count,4)

    def test_lost_reply_or_conflict_no_navigation(self):
        for mode in ('existing','lost','takeover','profile','user','unexpected','moved',
                     'verify','account','draft','busy','agent','changed'):
            with self.subTest(mode=mode):
                self.mode=mode
                self.session['started']+=1
                (self.local/'actions').unlink(missing_ok=True)
                with self.assertRaises(ValueError):
                    client.restore_spaces()
                client.restore_spaces()
                expected=[] if mode=='existing' else ['space1']
                if mode not in ('existing','lost','takeover','profile','user','unexpected'):
                    expected.append('original1')
                self.assertEqual(self.actions(),expected)


class TextDraft(Desk):
    simulator='validate_ego_draft.js'

    def test_worker_status_private_even_without_launcher_umask(self):
        previous=os.umask(0o022)
        try:
            client.worker_state(1,'page-offline',page='page-held')
        finally:
            os.umask(previous)
        state=client.private_json(self.local/'worker-1.json')
        self.assertEqual(state['page'],'page-held')

    def draft(self,lane=1,stage='prompt',status='MANUAL'):
        shutil.copy(HERE/'deploy/feimu_inputs.js',self.local)
        self.request.side_effect=lambda req:bridge.draft_state(req)
        job=flow_worker.claim(wid='flow:'+PROFILE,flow_only=True,lane=lane)
        project=self.profile['projects'][str(lane)]['project']
        spec=flow_handoff.manifest(['video','t2v','--profile',PROFILE,'--max-credits','20','--','a boat\nat dusk'],
                                   'submit',PROFILE,self.f.root,server.now())
        spec.update(lane=lane,dispatch=dict(gap=0,hourly=0,cooldown=0))
        ticket=flow_handoff.create(job,PROFILE,'submit','parallel',spec,1200)
        task,_=bridge.claim(lane)
        self.folder=client.home(ticket)
        self.folder.mkdir()
        self.write(self.folder/'task.json',task)
        self.write(self.folder/'page.json',dict(space='feimu-flow-'+'AB'[lane-1],project=project,label=f'p{lane}'))
        self.marker=self.local/f'draft-{lane}.json'
        self.write(self.marker,dict(ticket=ticket,origin=145,names=[]))
        client.exclusive(self.folder/'fast.jsonl',b'{"stage":"prepare"}\n'+json.dumps(dict(stage=stage,status=status)).encode())
        bridge.pass_to_operator(ticket,status)
        flow_pages.publish(server.DATA,lane,'offline')
        self.job=job
        self.ticket=ticket

    def expire(self):
        with server.db() as c:
            c.execute("UPDATE flow_handoffs SET state='expired',payload='{}',expires=?",(server.now()-5,))
        flow_worker.release(self.job,'failed','fixture')

    def test_expired_manual_text_not_dependent_on_next_claim(self):
        self.draft()
        client.maintain_projects()
        self.assertEqual(self.script_calls,0)
        self.expire()
        client.maintain_projects()
        client.maintain_projects()
        self.assertEqual(self.script_calls,1)
        self.assertEqual((self.folder/'ui-actions').read_text(),'clear')
        self.assertTrue((self.folder/'ready-after-clear').is_file())
        self.assertFalse(self.marker.exists())
        self.assertEqual(client.private_json(self.local/'profile.json'),self.profile)
        with server.ro_db() as c:
            self.assertEqual(tuple(c.execute('SELECT state,armed_at,COUNT(*) FROM flow_handoffs').fetchone()),
                             ('expired',None,1))

    def test_b_stopped_after_offline(self):
        self.draft(2,'no-match','STOP_ONLY')
        self.mode='single'
        bridge.update(dict(action='stop',ticket=self.ticket,reason='no-match'))
        flow_pages.publish(server.DATA,2,'ready')
        flow_worker.release(self.job,'failed','fixture')
        client.maintain_projects()
        self.assertEqual(self.script_calls,0)
        flow_pages.publish(server.DATA,2,'offline')
        client.maintain_projects()
        self.assertEqual((self.folder/'ui-actions').read_text(),'clear')
        self.assertFalse(self.marker.exists())

    def test_grant_on_server_blocks_local_cleanup(self):
        self.draft()
        self.expire()
        with server.db() as c:
            c.execute('UPDATE flow_handoffs SET armed_at=?',(server.now()-40,))
        client.maintain_projects()
        self.assertEqual(self.script_calls,0)
        self.assertTrue(self.marker.exists())

    def test_hold_or_uncertain_outcome_preserves_draft(self):
        self.draft()
        self.expire()
        flow_handoff.hold(PROFILE,600)
        client.maintain_projects()
        with server.db() as c:
            c.execute('DELETE FROM flow_holds')
            c.execute("UPDATE flow_handoffs SET state='stopped',result='uncertain'")
        client.maintain_projects()
        self.assertEqual(self.script_calls,0)
        self.assertTrue(self.marker.exists())

    def test_missing_receipt_and_local_grant(self):
        self.draft()
        self.expire()
        self.request.side_effect=OSError()
        client.maintain_projects()
        self.request.assert_called_once()
        self.request.reset_mock()
        for flag in ('click.once','ready.json','result-source.json'):
            path=self.folder/flag
            path.touch()
            client.maintain_projects()
            path.unlink()
        self.request.assert_not_called()
        self.assertEqual(self.script_calls,0)

    def test_guard_while_other_maintenance_or_operator_active(self):
        self.draft()
        self.expire()
        for suffix in ('pending','review'):
            path=self.local/('project-1.'+suffix)
            path.touch()
            client.maintain_projects()
            path.unlink()
        client.worker_state(1,'working')
        client.maintain_projects()
        self.assertEqual(self.script_calls,0)

    def test_lost_clear_reply_no_second_click(self):
        self.draft()
        self.expire()
        self.mode='lost'
        client.maintain_projects()
        client.maintain_projects()
        self.assertEqual((self.folder/'ui-actions').read_text(),'clear')
        self.assertEqual(self.script_calls,1)

    def test_nonmatching_or_busy_preserved(self):
        self.draft()
        self.expire()
        for mode in ('edited','other-project','wrong-account','blank-line','changed-at-click','takeover',
                     'origin','busy','attachment','frame','auth','banner','old-marker','new-owner','other-task'):
            with self.subTest(mode=mode):
                self.mode=mode
                before=self.script_calls
                client.maintain_projects()
                self.assertEqual(self.script_calls,before+1)
                self.assertTrue(self.marker.exists())
                self.assertFalse((self.folder/'ui-actions').exists())
                self.write_marker_reset()

    def write_marker_reset(self):
        client.worker_state(1,'page-offline',page='page-held')
        self.marker.write_text(json.dumps(dict(ticket=self.ticket,origin=145,names=[])))


class Project(Desk):
    def incident(self,lane=2,operator=True,reason='restricted'):
        job=flow_worker.claim(wid='flow:'+PROFILE,flow_only=True,lane=lane)
        project=self.profile['projects'][str(lane)]['project']
        spec=flow_handoff.manifest(['video','t2v','--profile',PROFILE,'--max-credits','20','--','a boat'],
                                   'submit',PROFILE,self.f.root,server.now())
        spec.update(lane=lane,dispatch=dict(gap=0,hourly=0,cooldown=0))
        ticket=flow_handoff.create(job,PROFILE,'submit','parallel',spec,1200)
        task,_=bridge.claim(lane)
        folder=client.home(ticket)
        folder.mkdir()
        self.write(folder/'task.json',task)
        now=int(time.time()*1000)
        space='feimu-flow-'+'AB'[lane-1]
        self.write(folder/'page.json',dict(space=space,project=project,label=f'p{lane}'))
        self.write(folder/'ready.json',dict(space=space,account=PROFILE,known=['oldmedia1'],at=now-5,project=project))
        self.pending=self.local/f'project-{lane}.pending'
        self.write(self.pending,dict(ticket=ticket,origin=145,spaceId=12,at=now,project=project))
        client.exclusive(folder/'click.once',str(now-1).encode())
        req=dict(action='arm',ticket=ticket,project=project,account=PROFILE,quote=12,confirm=12)
        self.assertEqual(bridge.update(req),'CLICK_ONCE')
        self.assertEqual(bridge.update(dict(req,action='hold',reason='restricted')),'HELD')
        bridge.pass_to_operator(ticket,'REVIEW_ONLY')
        if operator:
            self.assertEqual(bridge.claim(operator=True)[0],'ASSIST:'+ticket+':REVIEW_ONLY')
        self.probe=dict(action='project-state',ticket=ticket,project=project,account=PROFILE,
                        input_hash=task['input_hash'],lane=lane)
        self.assertEqual(bridge.project_state(self.probe),'WAIT')
        self.assertEqual(bridge.update(dict(req,action='stop',reason=reason)),'STOPPED')
        with server.db() as c:
            c.execute("UPDATE jobs SET state='failed' WHERE id=?",(job['id'],))
            c.execute("UPDATE flow_handoffs SET payload='{}' WHERE id=?",(ticket,))
        flow_pages.publish(server.DATA,lane,'offline')
        return folder

    def test_empty_no_ssh(self):
        client.maintain_projects()
        self.assertEqual(self.script_calls,0)
        self.request.assert_not_called()

    def test_one_change_on_b_keeps_a_and_original_receipts(self):
        folder=self.incident()
        for key in ('project','account','input_hash','lane'):
            bad=dict(self.probe)
            bad[key]=1 if key=='lane' else 'mismatch'
            self.assertEqual(bridge.project_state(bad),'REVIEW')
        self.assertEqual(bridge.project_state(self.probe),'IDLE')
        client.maintain_projects()
        client.maintain_projects()
        self.assertEqual(self.script_calls,1)
        self.assertEqual(client.private_json(folder/'project.before'),self.profile)
        self.profile['projects']['2']['project']='newproject'
        self.assertEqual(client.private_json(self.local/'profile.json'),self.profile)
        self.assertFalse(self.pending.exists())
        self.assertTrue((folder/'create.once').is_file())
        self.assertTrue((folder/'project.switched').is_file())
        cool=client.private_json(self.local/'project-2.cooldown')
        self.assertEqual(cool['project'],'newproject')
        self.assertGreater(cool['until'],time.time())
        self.notify.assert_not_called()
        with server.ro_db() as c:
            self.assertEqual(tuple(c.execute("SELECT state,result,COUNT(*) FROM flow_handoffs").fetchone()),
                             ('stopped','restricted',1))
            self.assertEqual(c.execute('SELECT COUNT(*) FROM flow_no_output').fetchone()[0],0)

    def test_a_waits_for_offline_and_account_clearance(self):
        self.incident(1)
        self.mode='walkthrough'
        flow_pages.publish(server.DATA,1,'busy')
        client.maintain_projects()
        flow_pages.publish(server.DATA,1,'offline')
        for change in (dict(online=False),dict(cooling_until=server.now()+600)):
            self.status(**change)
            client.maintain_projects()
        self.status()
        flow_handoff.hold(PROFILE,600)
        client.maintain_projects()
        with server.db() as c:
            c.execute('UPDATE flow_holds SET until_ts=0')
        client.maintain_projects()
        self.assertEqual(self.script_calls,0)
        with server.db() as c:
            c.execute('UPDATE flow_holds SET review=0')
        client.maintain_projects()
        self.assertEqual(self.script_calls,1)
        self.profile['projects']['1']['project']='newproject'
        self.assertEqual(client.private_json(self.local/'profile.json'),self.profile)

    def test_repeat_failure_retains_new_project(self):
        self.incident()
        self.write('project-2.unproven',dict(project='project-B'))
        self.review(0)

    def test_unreachable_receipt_can_only_retry_the_check(self):
        self.incident()
        self.request.side_effect=OSError()
        client.maintain_projects()
        self.assertEqual(self.script_calls,0)
        self.notify.assert_not_called()
        self.request.side_effect=bridge.project_state
        client.maintain_projects()
        self.assertEqual(self.script_calls,1)
        self.assertFalse(self.pending.exists())

    def test_new_work_while_lane_offline(self):
        self.incident()
        with server.db() as c:
            c.execute("UPDATE jobs SET media_sha='late-output'")
        self.review(0)

    def test_lost_second_receipt_never_creates_twice(self):
        self.incident()
        self.request.side_effect=['IDLE',OSError()]
        self.review(1)

    def test_unreviewed(self):
        self.incident(operator=False)
        self.review(0)

    def test_uncertain(self):
        self.incident(reason='uncertain')
        self.review(0)

    def test_crash_before_reply(self):
        folder=self.incident()
        self.mode='lost'
        self.review(1)
        self.assertTrue((folder/'create.once').is_file())

    def test_profile_changed(self):
        folder=self.incident()
        self.mode='edited'
        client.maintain_projects()
        self.assertTrue(client.private_json(self.local/'profile.json')['updated'])
        self.assertFalse((folder/'project.switched').exists())
        self.notify.assert_called_once()

    def test_post_switch_cooldown_pauses_only_switched_lane_without_alerting(self):
        self.incident()
        client.maintain_projects()
        with patch.object(client,'keepalive_lane',return_value={'state':'ok'}) as probe:
            self.assertEqual(client.page_check(2),'cooldown')
            probe.assert_not_called()
            self.assertEqual(client.page_check(1),'ok')
            probe.assert_called_once_with(1)
        self.assertIsNone(client.check_gap(2,'cooldown',10.0))
        self.notify.assert_not_called()
        cool=self.local/'project-2.cooldown'
        cool.write_text(json.dumps(dict(until=time.time()-1,project='newproject')))
        with patch.object(client,'keepalive_lane',return_value={'state':'ok'}) as probe:
            self.assertEqual(client.page_check(2),'ok')
            probe.assert_called_once_with(2)
        self.assertFalse(cool.exists())

    def test_reloaded_project_dismisses_agent_panel_and_switch(self):
        folder=self.incident(1)
        self.mode='agent-panel'
        client.maintain_projects()
        self.assertEqual(self.script_calls,1)
        self.profile['projects']['1']['project']='newproject'
        self.assertEqual(client.private_json(self.local/'profile.json'),self.profile)
        self.assertFalse(self.pending.exists())
        self.assertTrue((folder/'project.switched').is_file())
        self.notify.assert_not_called()

    def review(self,calls):
        client.maintain_projects()
        client.maintain_projects()
        self.assertEqual(self.script_calls,calls)
        self.assertTrue(self.pending.exists())
        self.assertEqual(client.private_json(self.local/'profile.json'),self.profile)
        self.notify.assert_called_once()


def blocked(mode):
    def test(self):
        folder=self.incident()
        self.mode=mode
        self.review(1)
        if mode not in ('not-empty','same','agent','stale-origin','reload-fail'):
            self.assertFalse((folder/'create.once').exists())
            self.assertFalse((folder/'left-original').exists())
    return test


for case in ('draft','busy','account','owner','mismatch','auth','banner','old','other','same','agent','not-empty','stale-origin','reload-fail'):
    setattr(Project,'test_'+case,blocked(case))


if __name__=='__main__':
    unittest.main()
