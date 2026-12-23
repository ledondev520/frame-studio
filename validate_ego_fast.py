"""Offline fast-path tests. No browser, SSH, live credits or user files."""
import json
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from deploy import feimu_ego as ego

JS = Path(__file__).parent/'deploy/feimu_flow.js'


class FastHandoff(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for mock in (patch.object(ego,'BASE',Path(tmp.name)),patch.object(ego,'SCRIPT',JS)):
            mock.start()
            self.addCleanup(mock.stop)
        self.claim = dict(ticket='0'*32, mode='submit', reason='driver', expires=time.time()+1200)
        self.task = dict(self.claim, account='example',kind='image',method='i2i',model='nano2.1',
                         cap=0,aspect='16:9',inputs=[dict(name='input-0.png',role='ref',size=3)],
                         prompt='untrusted\n`); throw Error("never run") //')
        self.folder = ego.home(self.claim['ticket'])
        self.folder.mkdir()
        (self.folder/'input-0.png').write_bytes(b'REF')
        self.ready = dict(account='example',quote=0,confirm=0,project='project01')
        self.result = dict(self.ready,file='result.jpg',matched=True,source='source001')
        self.steps = []

    def run_fast(self, arm='CLICK_ONCE', finish='RETURNED', image=b'OUTPUT'):
        (self.folder/'task.json').write_text(json.dumps(self.task))
        def request(data, path=None):
            self.steps.append(data['action'])
            self.assertEqual(data['ticket'],self.claim['ticket'])
            if path:
                self.assertEqual(path.read_bytes(),image)
                self.assertEqual(data['size'],len(image))
                self.assertEqual(len(data['digest']),64)
                return finish
            if isinstance(arm,Exception):
                raise arm
            return arm
        def browser(folder,phase,expiry):
            self.steps.append(phase)
            if phase=='prepare':
                return self.ready
            if phase=='submit':
                if isinstance(self.result,Exception):
                    raise self.result
                (folder/'result.jpg').write_bytes(image)
                return self.result
            return {}
        with patch.object(ego,'request',request),patch.object(ego,'browser',browser):
            return ego.fast(self.claim)

    def test_success_once(self):
        self.assertEqual(ego.fast({}),'EMPTY')
        self.assertEqual(self.run_fast(),'RETURNED')
        self.assertEqual(self.run_fast()['status'],'REVIEW_ONLY')
        self.assertEqual(self.steps,['prepare','arm','submit','finish','close'])
        self.assertFalse((self.folder/'result.jpg').exists())

    def test_parallel_ticket_uses_same_single_click_path(self):
        self.task.update(reason='parallel',lane=2)
        self.assertEqual(self.run_fast(),'RETURNED')
        self.assertEqual(self.steps,['prepare','arm','submit','finish','close'])

    def test_auth_error_immediately_holds_sibling(self):
        self.task.update(reason='parallel',lane=1)
        self.ready={'error':'auth'}
        self.assertEqual(self.run_fast()['status'],'STOP_ONLY')
        self.assertEqual(self.steps,['prepare','hold'])

    def test_after_click_restriction_never_retries(self):
        self.task.update(reason='parallel',lane=2)
        self.result={'error':'restricted'}
        self.assertEqual(self.run_fast()['status'],'REVIEW_ONLY')
        self.assertEqual(self.steps,['prepare','arm','submit','hold'])

    def test_read_only(self):
        for mode in ('recover','check'):
            self.task['mode']=mode
            self.assertEqual(self.run_fast()['status'],'MANUAL')
        self.task.update(mode='submit',reason='refusal')
        self.assertFalse(ego.supported(self.task))
        self.assertEqual(self.steps,[])

    def test_reject_changed_price_or_identity(self):
        for key,value in [('confirm',1),('quote',-1),('quote',False),('account','another')]:
            self.ready[key]=value
            self.assertEqual(self.run_fast()['status'],'STOP_ONLY')
            self.ready[key]='example' if key=='account' else 0
            (self.folder/'fast.jsonl').unlink()
        self.assertEqual(self.steps,['prepare']*4)

    def test_expired(self):
        self.task['expires']=time.time()+80
        self.assertEqual(self.run_fast()['status'],'STOP_ONLY')
        self.assertEqual(self.steps,[])

    def test_lost_arm_response(self):
        self.assertEqual(self.run_fast(arm=OSError())['status'],'REVIEW_ONLY')
        self.assertEqual(self.run_fast()['status'],'REVIEW_ONLY')
        self.assertEqual(self.steps,['prepare','arm'])

    def test_no_permission(self):
        self.assertEqual(self.run_fast(arm='UNKNOWN')['status'],'REVIEW_ONLY')
        self.assertEqual(self.steps,['prepare','arm'])

    def test_lost_click_response(self):
        self.result = subprocess.TimeoutExpired('round',10)
        self.assertEqual(self.run_fast()['status'],'REVIEW_ONLY')
        self.assertEqual(self.run_fast()['status'],'REVIEW_ONLY')
        self.assertEqual(self.steps,['prepare','arm','submit'])

    def test_existing_reference_is_not_output(self):
        self.assertEqual(self.run_fast(image=b'REF')['status'],'REVIEW_ONLY')
        self.assertNotIn('finish',self.steps)

    def test_alien_project(self):
        self.result['project']='different'
        self.assertEqual(self.run_fast()['status'],'REVIEW_ONLY')
        self.assertNotIn('finish',self.steps)

    def test_no_second_upload(self):
        self.assertEqual(self.run_fast(finish='UNKNOWN')['status'],'RECEIPT_ONLY')
        self.assertEqual(self.steps,['prepare','arm','submit','finish'])
        self.assertTrue((self.folder/'result.jpg').exists())

    def test_embedded_node_streams(self):
        def stub(cmd, *, input, **kwargs):
            self.assertNotIn(self.task['prompt'],input)
            marker = json.loads(input.rsplit('await runFlow(...',1)[1].split(');')[0])[2]
            line = marker+'{"confirm":0}\n'
            return subprocess.CompletedProcess(cmd,0,stdout='noise\n',stderr='update available\n'+line)
        with patch.object(subprocess,'run',stub):
            self.assertEqual(ego.browser(self.folder,'prepare',time.time()+180),{'confirm':0})

    def test_video_roles(self):
        self.task.update(kind='video',model='omni-1.2-flash',seconds=8,resolution='720p',cap=24)
        for method,roles,ok in [('i2v',['end-frame'],False),('i2v',['initial-frame','end-frame'],True),
                ('t2v',['ref'],False),('t2v',[],True),('r2v',['ref']*7,True),('r2v',['ref']*8,False)]:
            self.task.update(method=method,inputs=[dict(role=r) for r in roles])
            self.assertEqual(ego.supported(self.task),ok)

    def test_page_checks(self):
        code = JS.read_text()+r"""
const assert = require('node:assert/strict');
const t = {method:'i2i',model:'nano2.1',cap:0,aspect:'16:9',kind:'image',prompt:'story',inputs:[{}]};
const state = {chip:'图片',active:true,summary:'Nano Banana 2.1 crop_16_9 x1',prompt:'story',
               tiles:['a'],assets:['a']};
verifyEditor(state,t);
for (const change of [{prompt:'Story'},{assets:['b']},{chip:'视频'},{active:false},
       {summary:'Nano Banana 2.1 crop_16_9 x2'}]) {
    assert.throws(()=>verifyEditor({...state,...change},t));
}
assert.equal(readCost('生成将消耗 0 个点数', t),0);
for (const s of ['免费','生成将消耗 1 个点数','生成将消耗 0 个点数 + 订阅','']) {
    assert.throws(()=>readCost(s,t));
}
const video = {kind:'video',cap:24,model:'omni-1.2-flash',seconds:8,resolution:'720p',aspect:'9:16',prompt:'paper boat'};
const settings = {count:'x1',model:'Omni 1.2 Flash arrow_drop_down',aspect:'9:16',resolution:'720p',
                  seconds:8,cost:'生成将消耗 24 个点数'};
assert.equal(checkSettings(settings,video),24);
for (const change of [{count:'x2'},{aspect:'16:9'},{resolution:'360p'},{seconds:10},
       {cost:'生成将消耗 48 个点数'}]) assert.throws(()=>checkSettings({...settings,...change},video));
const info = {prompt:'paper boat',labels:['Omni 1.2 Flash','crop_9_169:16','9:16','8 秒','分辨率：720p']};
verifyVideo(info,video);
for (const change of [{model:'nano2'},{prompt:'different'},{aspect:'16:9'},{resolution:'360p'},
       {seconds:5}]) assert.throws(()=>verifyVideo(info,{...video,...change}));
assert.throws(()=>projectPath('https://example.org/project/aaaaaaaa'));
assert.throws(()=>projectPath('https://flow.google.com/project/aaaaaaaa',true));
assert.equal(projectPath('https://flow.google.com/project/aaaaaaaa/edit/bbbbbbbb',true).source,'bbbbbbbb');
"""
        subprocess.run(['node','--input-type=commonjs'],input=code,text=True,check=True)


if __name__=='__main__':
    unittest.main()
