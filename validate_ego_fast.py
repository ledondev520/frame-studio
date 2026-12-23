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

    def test_warm_page_never_claims_or_touches_a_busy_lane(self):
        with patch.object(ego, 'BASE', self.folder), patch.object(ego,'request') as request, \
                patch.object(ego, 'browser', return_value={'ready':True,'created':False}) as browser:
            state = self.folder.parent/'worker-2.json'
            state.write_text('{"state":"working"}')
            with self.assertRaises(ValueError):
                ego.warm_page(2)
            browser.assert_not_called()
            state.write_text('{"state":"ready"}')
            self.assertFalse(ego.warm_page(2)['created'])
            self.assertEqual(browser.call_args.args[1],'warm')
            self.assertEqual(browser.call_args.kwargs['warm_lane'],2)
            request.assert_not_called()

    def test_park_only_after_confirmed_empty(self):
        work = self.folder/'work'
        ticket = self.task['ticket']
        folder = work/ticket
        folder.mkdir(parents=True)
        state = self.folder/'worker-1.json'
        task = dict(self.task,reason='parallel',lane=1)
        req = dict(action='confirm-empty',ticket=ticket,account=task['account'],project='original',evidence='failed')
        (folder/'page.json').write_text(json.dumps(dict(space='feimu-flow-A')))
        with patch.object(ego,'BASE',work),patch.object(ego,'browser',return_value={'parked':True}) as op:
            for response in ('STOPPED','CLICK_ONCE','RETURNED',None):
                self.assertFalse(ego.park_confirmed(folder,task,req,response))
            state.write_text(json.dumps(dict(lane=1,state='working')))
            self.assertFalse(ego.park_confirmed(folder,task,req,'CONFIRMED_EMPTY'))
            state.write_text(json.dumps(dict(lane=1,state='ready')))
            self.assertFalse(ego.park_confirmed(folder,task,dict(req,account='other'),'CONFIRMED_EMPTY'))
            (folder/'ready.json').write_text(json.dumps(dict(space='feimu-flow-A',project='different')))
            self.assertFalse(ego.park_confirmed(folder,task,req,'CONFIRMED_EMPTY'))
            op.assert_not_called()
            (folder/'ready.json').unlink()
            self.assertTrue(ego.park_confirmed(folder,task,req,'CONFIRMED_EMPTY'))
            op.assert_called_once_with(folder,'park-empty',task['expires'],confirmed_project='original')

    def test_operator_resumes_exact_page_even_after_upgrade(self):
        self.task.update(reason='parallel',lane=2)
        self.result={'error':'no-match'}
        self.run_fast()
        notice = 'ASSIST:'+self.task['ticket']+':REVIEW_ONLY'
        self.assertEqual(ego.operator_notice(notice)['space'], 'feimu-'+'0'*12)
        marker = self.folder/'page.json'
        marker.write_text('{"space":"feimu-flow-B"}')
        self.assertEqual(ego.operator_notice(notice)['space'], 'feimu-flow-B')
        marker.write_text('{"space":"feimu-flow-A"}')
        with self.assertRaises(ValueError):
            ego.operator_notice(notice)

    def test_project_handoff_requires_original_notice_once(self):
        ticket=self.task['ticket']
        self.task.update(reason='parallel',lane=1)
        self.ready={'error':'project'}
        (self.folder/'page.json').write_text('{"space":"feimu-flow-A"}')
        self.assertEqual(self.run_fast()['status'],'MANUAL')
        with self.assertRaises(ValueError):
            ego.resume_project(ticket,'original')
        notice=ego.operator_notice('ASSIST:'+ticket+':MANUAL')
        self.assertTrue(notice['resume_existing_project'])
        with patch.object(ego,'browser',return_value={'error':'page-held'}) as browser, \
                patch.object(ego,'request') as request:
            self.assertEqual(ego.resume_project(ticket,'original')['status'],'STOP_ONLY')
            self.assertEqual(browser.call_args.args[1],'resume-project')
            with self.assertRaises(ValueError):
                ego.resume_project(ticket,'original')
            self.assertEqual(browser.call_count,1)
            request.assert_not_called()

    def test_armed_project_can_only_be_reviewed(self):
        self.task.update(reason='parallel',lane=1)
        (self.folder/'page.json').write_text('{"space":"feimu-flow-A"}')
        self.result={'error':'project'}
        self.run_fast()
        ticket=self.claim['ticket']
        notice=ego.operator_notice('ASSIST:'+ticket+':MANUAL')
        self.assertEqual(notice['status'],'REVIEW_ONLY')
        self.assertNotIn('resume_existing_project',notice)
        with self.assertRaises(ValueError):
            ego.resume_project(ticket,'original')

    def test_resident_page_lifecycle(self):
        code = JS.read_text()+r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const work = process.argv[2], folder = work+'/ticket';
const spaces = new Map(), events = [];
let owner = 'agent', opener = 'agent', user = 'example', replace = false, blocked = false;
const listTaskSpaces = async () => [...spaces.keys()].map(name => ({name,ownership:owner}));
const useTaskSpace = async name => spaces.get(name);
async function createTaskSpace(name) {
    assert(!spaces.has(name));
    events.push('create:'+name);
    const page = {
        url:async()=>page.href,
        goto:async url=>{events.push('goto');page.href=url},
        snapshot:async()=>{},waitForSelector:async()=>{},
        waitForFunction:async(fn,origin)=>{
            global.location=new URL(page.href);
            global.document={querySelector:s=>s.includes('.agent-chat-page') || s.includes('.empty-project-message')};
            assert(fn(origin));
        },
        evaluate:async(fn,arg)=>arg?.home ? !blocked : arg===ACCOUNT ?
            {accounts:[`name (${user}@gmail.com)`],notices:'',blocked:false}:
            fn.toString().includes('location.href')?page.href:101,
        click:async selector=>{
            if (selector==='a[aria-label="前往首页"]') { events.push('home');page.href=FLOW+'/';return; }
            if (selector===CREATE_PROJECT) events.push('project');
            else events.push(selector);
            throw Error('fixture');
        },
        cdp:async(method,params)=>{
            if(method==='Page.getNavigationHistory') return {currentIndex:2, entries:[
                {id:10,url:replace ? 'https://foreign.invalid/' : FLOW+'/'},
                {id:11,url:FLOW+'/project/original'}, {id:12,url:page.href}]};
            assert.equal(method,'Page.navigateToHistoryEntry');
            assert.equal(params.entryId,10);
            events.push('back');page.href=FLOW+'/';
        }
    };
    const task = {tabs:async()=>[{label:'p1',openedBy:opener}],page:()=>page,
                  finish:async()=>events.push('finish:'+name)};
    spaces.set(name,task);
    return task;
}
async function round(phase,lane,confirmed) {
    const log = console.log;
    let output;
    console.log = line=>{output=JSON.parse(line)};
    try {await runFlow(phase==='warm'?work:folder,phase,'',lane,confirmed)} finally {console.log=log}
    return output;
}
(async()=>{
    fs.mkdirSync(folder);
    const save = (file,data)=>fs.writeFileSync(folder+'/'+file,JSON.stringify(data)+'\n');
    save('../../profile.json',{profileId:'sample',account:'example'});
    const t = {reason:'parallel',mode:'submit',account:'example',lane:1,ticket:'a'.repeat(32),
               method:'i2i',model:'nano2',aspect:'1:1',inputs:[{}],prompt:'demo',expires:Date.now()/1000+600};
    save('task.json',t);
    for(const i of [1,2]) {
        assert.equal((await round('warm',i)).created,true);
        assert.equal((await round('warm',i)).created,false);
    }
    assert.deepEqual(events,['create:feimu-flow-A','goto','create:feimu-flow-B','goto']);
    events.length=0;
    const p=spaces.get('feimu-flow-A').page();
    owner='agentDelegatedToUser';
    assert.equal((await round('warm',1)).error,'page-held');
    owner='agent';opener='unknown';
    assert.equal((await round('warm',1)).error,'page-held');
    opener='agent';user='wrong';
    assert.equal((await round('warm',1)).error,'auth');
    user='example';
    p.href=FLOW+'/project/original/chat/new';
    assert.deepEqual(await projectScreen(p),{project:'original',chat:true});
    p.href=FLOW+'/project/original';
    assert.deepEqual(await projectScreen(p),{project:'original',chat:false});
    p.href=FLOW+'/project/original/edit/result01';
    assert.equal((await round('warm',1)).error,'page-held');
    const ready={space:'feimu-flow-A',account:'example',project:'original'};
    save('ready.json',ready);
    save('fast.jsonl',{stage:'finish'});
    assert.equal((await round('close')).error,'receipt');
    save('fast.jsonl',{stage:'returned'});
    save('ready.json',{...ready,project:'other000'});
    assert.equal((await round('close')).error,'project');
    assert.deepEqual(events,[]);
    save('ready.json',ready);
    assert.equal((await round('close')).parked,true);
    assert.equal((await round('warm',1)).created,false);
    assert.deepEqual(events,['back']);
    replace=true;p.href=FLOW+'/project/original/edit/result01';
    assert.equal((await round('close')).parked,true);
    assert.deepEqual(events,['back','goto']);
    assert.equal((await round('prepare')).stage,'project');
    assert.deepEqual(events,['back','goto','project']);
    p.href=FLOW+'/project/original/chat/new';
    const resume={ticket:t.ticket,space:ready.space,project:'original'};
    save('resume-project.json',{...resume,project:'different'});
    assert.equal((await round('resume-project')).error,'project');
    save('resume-project.json',resume);
    assert.equal((await round('resume-project')).stage,'project-link');
    assert.deepEqual(events,['back','goto','project','loc=href:/project/original']);
    save('page.json',{space:'feimu-flow-A'});
    save('../../worker-1.json',{lane:1,state:'working'});
    p.href=FLOW+'/project/original/chat/abcdefghijkl';
    assert.equal((await round('park-empty',1,'other000')).error,'project');
    assert.equal((await round('park-empty',1,'original')).error,'page-held');
    save('../../worker-1.json',{lane:1,state:'ready'});
    blocked=true;
    assert.equal((await round('park-empty',1,'original')).error,'page-held');
    blocked=false;
    assert.equal((await round('park-empty',1,'original')).parked,true);
    assert.deepEqual(events,['back','goto','project','loc=href:/project/original','home']);
    spaces.delete('feimu-flow-A');
    assert.equal((await round('submit')).error,'page-missing');
    assert.equal((await round('close')).error,'page-missing');
    assert.equal(spaces.size,1);
    assert.equal((await round('warm',1)).created,true);
    save('ready.json',{account:'example',project:'original'});
    await createTaskSpace('feimu-'+'a'.repeat(12));
    assert.equal((await round('close')).closed,true);
    assert.equal(events.at(-1),'finish:feimu-'+'a'.repeat(12));
})().catch(e=>{console.error(e);process.exitCode=1});
"""
        with tempfile.TemporaryDirectory() as td:
            work = Path(td)/'work'
            work.mkdir()
            subprocess.run(['node','--input-type=commonjs','-',str(work)],input=code,text=True,check=True)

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

    def test_generation_error_is_only_a_review_signal(self):
        self.task.update(reason='parallel',lane=2)
        self.result={'error':'render-error'}
        result=self.run_fast()
        self.assertEqual((result['status'],result['stage']),('REVIEW_ONLY','render-error'))
        self.assertEqual(self.steps,['prepare','arm','submit'])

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
const errorNode = {innerText:'出了点问题，请重试。',getClientRects:()=>[{}]};
const controls = new Map();
global.document = {querySelector:()=>({querySelector:sel=>controls.get(sel)})};
assert.equal(imageSettingsReady(PANEL),false);
controls.set('button[aria-label="选择模型系列"]',{textContent:'Nano Banana 2.1 arrow_drop_down'});
controls.set('button[aria-label^="宽高比："]',{getAttribute:()=> '宽高比： 16:9'});
assert.equal(imageSettingsReady(PANEL),false);
controls.set('flow-toggles[aria-label="输出数量"] [role=radio][aria-checked=true]',{textContent:'x1'});
assert.equal(imageSettingsReady(PANEL),true);
const pending = {video:true,num:1,thumb:VIDEO_THUMB,player:VIDEO_PLAYER,tile:TILE};
const matches = new Map();
global.document = {querySelectorAll:sel=>matches.get(sel)||[]};
matches.set(EDITOR,[errorNode]);
assert.equal(renderSignal(pending),false);
const summary = 'flow-agent-response-header .header-row';
const icon = {textContent:'report',getClientRects:()=>[{}]};
const reply = {innerText:'出了点问题，请重试。'};
const row = (marker,text)=>({getClientRects:()=>[{}],querySelector:s=>({
    'mat-icon.error-icon':marker,'.reply[aria-live="polite"] flow-markdown-content':text
})[s]});
for (const card of [row(null,reply),row(icon,null),row(icon,{innerText:'正在生成'}),
                    row({...icon,getClientRects:()=>[]},reply)]) {
    matches.set(summary,[card]);
    assert.equal(renderSignal(pending),false);
}
matches.set(summary,[row(icon,reply)]);
assert.equal(renderSignal(pending),'render-error');
matches.delete(summary);
matches.set('.error-header flow-markdown-content.error-text',[{...errorNode,getClientRects:()=>[]}]);
assert.equal(renderSignal(pending),false);
matches.set('.error-header flow-markdown-content.error-text',[errorNode]);
assert.equal(renderSignal(pending),'render-error');
matches.set(VIDEO_THUMB,[{complete:true,naturalWidth:640}]);
assert.equal(renderSignal(pending),'ready');
assert.equal(renderSignal({...pending,video:false}),'render-error');
matches.clear();
assert.equal(renderSignal({...pending,video:false}),false);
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
