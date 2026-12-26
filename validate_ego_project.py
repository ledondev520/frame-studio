"""Replay a single terminal card through the real bridge and Mac client, without network or Flow."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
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


class Project(unittest.TestCase):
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
            prelude=(HERE/'validate_ego_project.js').read_text()
            kw['input']=prelude+'\n'+kw['input']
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
        if mode not in ('not-empty','same','agent'):
            self.assertFalse((folder/'create.once').exists())
            self.assertFalse((folder/'left-original').exists())
    return test


for case in ('draft','busy','account','owner','mismatch','auth','banner','old','other','same','agent','not-empty'):
    setattr(Project,'test_'+case,blocked(case))


if __name__=='__main__':
    unittest.main()
