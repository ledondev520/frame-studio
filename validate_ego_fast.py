"""Offline fast-path tests. No browser, SSH, live credits or user files."""
import json
from pathlib import Path
import plistlib
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from deploy import feimu_ego as ego

JS = Path(__file__).parent/'deploy/feimu_flow.js'
INPUTS = JS.with_name('feimu_inputs.js')
GALLERY = JS.with_name('feimu_gallery.js')


def browser_code():
    library = json.dumps(str(GALLERY.resolve()))
    return 'const {galleryState,renderSignal,pageCheck}=require('+library+');\n'+JS.read_text()


class FastHandoff(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for mock in (patch.object(ego,'BASE',Path(tmp.name)),patch.object(ego,'SCRIPT',JS)):
            mock.start()
            self.addCleanup(mock.stop)
        self.claim = dict(ticket='0'*32, mode='submit', reason='driver', expires=time.time()+1200)
        self.task = dict(self.claim, account='example',kind='image',method='i2i',model='nano3',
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

    def test_nano3_binds_once_at_zero_credits(self):
        self.task.update(reason='parallel',lane=1,model='nano3')
        self.assertTrue(ego.supported(self.task))
        self.assertFalse(ego.supported(dict(self.task,cap=1)))
        self.assertEqual(self.run_fast(),'RETURNED')
        self.assertEqual(self.steps,['prepare','arm','submit','finish','close'])

    def test_stale_model_stops_before_any_operation(self):
        for model in ('nano-pro','nano2.1','nano2','nano2-lite',None):
            self.task.update(model=model)
            self.assertFalse(ego.supported(self.task))
            self.assertEqual(self.run_fast()['status'],'STOP_ONLY')
            notice=ego.operator_notice('ASSIST:'+self.task['ticket']+':MANUAL')
            self.assertEqual(notice['status'],'STOP_ONLY')
            with self.assertRaises(ValueError):
                ego.verify_bound_action(self.folder,self.task,{'action':'arm'})
        self.assertEqual(self.steps,[])
        (self.folder/'fast.jsonl').write_text('{"stage":"arm"}\n')
        self.assertEqual(self.run_fast()['status'],'REVIEW_ONLY')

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

    def test_stale_project_never_offers_a_retry(self):
        self.task.update(reason='parallel',lane=1)
        self.ready={'error':'project'}
        (self.folder/'page.json').write_text('{"space":"feimu-flow-A"}')
        self.assertEqual(self.run_fast()['status'],'STOP_ONLY')
        notice=ego.operator_notice('ASSIST:'+self.task['ticket']+':MANUAL')
        self.assertEqual(notice['status'],'STOP_ONLY')
        self.assertNotIn('resume_existing_project',notice)
        self.assertEqual(self.steps,['prepare'])

    def test_manual_action_requires_bound_project_and_new_source(self):
        work=self.folder/'work'
        self.task.update(reason='parallel',lane=1)
        folder=work/self.task['ticket']
        folder.mkdir(parents=True)
        projects={'1':dict(project='project-A'),'2':dict(project='project-B')}
        (self.folder/'profile.json').write_text(json.dumps(dict(account='example',projects=projects)))
        page=dict(space='feimu-flow-A',project='project-A')
        (folder/'page.json').write_text(json.dumps(page))
        (folder/'ready.json').write_text(json.dumps(dict(page,known=['existing'])))
        req=dict(action='finish',account='example',project='project-A',source='new-image')
        with patch.object(ego,'BASE',work):
            ego.verify_bound_action(folder,self.task,req)
            for diff in (dict(source='existing'),dict(source='project-A'),dict(project='project-B'),
                         dict(account='someone-else'),dict(project=None)):
                with self.assertRaises(ValueError):
                    ego.verify_bound_action(folder,self.task,dict(req,**diff))
            (folder/'click.once').touch()
            with self.assertRaises(ValueError):
                ego.verify_bound_action(folder,self.task,dict(req,action='arm'))

    def test_keepalive_isolated_bounded_and_private(self):
        work=self.folder/'work'
        work.mkdir()
        for n in (1,2):
            (self.folder/f'worker-{n}.json').write_text(json.dumps(dict(lane=n,state='ready')))
        def read_page(folder,phase,expiry,*,warm_lane):
            self.assertEqual((folder,phase),(work,'keepalive'))
            if warm_lane==1:
                raise subprocess.TimeoutExpired('browser',15)
            return dict(ready=True,spaceId=22,timeOrigin=88.5,account='private',title='private')
        with patch.object(ego,'BASE',work), patch.object(ego,'request') as ssh, \
                patch.object(ego,'browser',side_effect=read_page) as browser, \
                patch.object(ego.subprocess,'run',return_value=subprocess.CompletedProcess([],0)) as run:
            status=self.folder/'keepalive.json'
            for _ in range(8):
                ego.keepalive()
            history=json.loads(status.read_text())
            self.assertEqual(len(history),8)
            self.assertEqual(history[-1]['A'],dict(state='unavailable'))
            self.assertEqual(history[-1]['B'],dict(state='ok',spaceId=22,timeOrigin=88.5))
            self.assertNotIn('private',status.read_text())
            self.assertEqual(status.stat().st_mode & 0o777,0o600)
            self.assertEqual(browser.call_count,16)
            browser.reset_mock()
            (self.folder/'worker-1.json').write_text('{"lane":1,"state":"working"}')
            (self.folder/'worker-2.json').unlink()
            ego.keepalive()
            self.assertEqual(json.loads(status.read_text())[-1]['A']['state'],'busy')
            run.return_value=subprocess.CompletedProcess([],1)
            ego.keepalive()
            self.assertEqual(json.loads(status.read_text())[-1]['B']['state'],'browser-closed')
            self.assertEqual(run.call_args.args[0][0],'/usr/bin/pgrep')
            browser.assert_not_called()
            ssh.assert_not_called()
            self.assertFalse(list(work.iterdir()))

    def test_both_pages_stay_active_across_transport_outage(self):
        work=self.folder/'work'
        work.mkdir()
        last={1:0,2:0}
        def touch(folder,phase,expiry,*,warm_lane):
            self.assertEqual(phase,'keepalive')
            self.assertLess(now-last[warm_lane],1800)
            last[warm_lane]=now
            return dict(ready=True,spaceId=warm_lane,timeOrigin=100)
        with patch.object(ego,'BASE',work),patch.object(ego,'browser_available',return_value=None), \
                patch.object(ego,'browser',side_effect=touch),patch.object(ego,'request') as network:
            for now in range(0,2401,600):
                for n in (1,2):
                    ego.worker_state(n,'reconnecting' if 0<now<2400 else 'ready')
                with patch.object(ego.time,'time',return_value=now):
                    ego.keepalive()
            self.assertEqual(last,{1:2400,2:2400})
            network.assert_not_called()
            for n in (1,2):
                for value in ('offered','working','MANUAL','REVIEW_ONLY','STOP_ONLY','RECEIPT_ONLY'):
                    ego.worker_state(n,value)
                    self.assertEqual(ego.keepalive_lane(n),{'state':'busy'})

    def test_keepalive_launcher_is_periodic_and_separate(self):
        exe=self.folder/'.local/bin/feimu-ego'
        exe.parent.mkdir(parents=True)
        exe.touch()
        (self.folder/'profile.json').write_text('{}')
        with patch.object(ego,'BASE',self.folder/'work'),patch.object(Path,'home',return_value=self.folder), \
                patch.object(ego,'__file__',str(exe)),patch.object(ego.subprocess,'run') as launch, \
                patch('builtins.print'):
            launch.return_value=subprocess.CompletedProcess([],1)
            ego.install_worker()
            self.assertEqual(launch.call_args.args[0][:2],['launchctl','bootstrap'])
            launch.return_value=subprocess.CompletedProcess([],0)
            ego.install_worker()
            self.assertEqual(launch.call_args.args[0][:2],['launchctl','print'])
            dest=self.folder/'Library/LaunchAgents/local.feimu.ego.keepalive.plist'
            spec=plistlib.loads(dest.read_bytes())
            self.assertEqual(spec['StartInterval'],600)
            self.assertTrue(spec['RunAtLoad'])
            self.assertNotIn('KeepAlive',spec)
            self.assertEqual(spec['ProgramArguments'],[str(exe),'keepalive'])
            ego.install_worker(1)
            worker=plistlib.loads(dest.with_name('local.feimu.ego.1.plist').read_bytes())
            self.assertTrue(worker['KeepAlive'])
            self.assertNotIn('StartInterval',worker)
            self.assertEqual(worker['ProgramArguments'],[str(exe),'serve','1'])
            dest.write_bytes(b'existing')
            with self.assertRaises(ValueError):
                ego.install_worker()
            self.assertEqual(dest.read_bytes(),b'existing')

    def test_virtual_gallery_and_temporary_loading(self):
        code = browser_code()+r"""
const assert=require('node:assert/strict');
const tile=(id,extra={})=>({id,src:FLOW+'/asb/'+id+'=s256-rw',loaded:true,video:false,generated:false,...extra});
const old=Array.from({length:29},(_,i)=>tile('oldimage'+i));
const io=require(process.argv[2]), name='input-123450.png';
const ref=tile('newimage01',{upload:name}), other=tile('newimage02'), generated=tile('newimage03',{generated:true,upload:name});
const check=(state,history)=>io.checkedView(state,history,[name],[],false);
const view=(n)=>({cards:[ref,...old.slice(0,n)], assets:[ref.src.replace('256','64')],frames:[],busy:false});
const visible={getClientRects:()=>[{}],innerText:'',getAttribute:()=> '所有媒体'};
global.location=new URL(FLOW+'/project/fixture01');
global.document={querySelectorAll:s=>s===EDITOR || s==='button.filter-segment[aria-pressed="true"]' ||
    s.includes('flow-pending-tile') ? [visible] : []};
assert.equal(galleryState().busy,true);
assert.throws(()=>checkIdle(galleryState()));
(async()=>{
    const history=ids(old);
    assert.deepEqual(check(view(25),history).added,[ref]);
    assert.deepEqual(check(view(29),history.slice(0,25)).known,[ref.id,...history]);
    const reordered={...view(25),cards:[ref,old[0],old[2],old[1]]};
    assert.deepEqual(check(reordered,history).added,[ref]);
    assert.deepEqual(new Set(check(reordered,history).known),new Set([ref.id,...history]));
    for(const cards of [[other,ref,...old],[ref,ref,...old],[ref],[generated,...old],
        [{...ref,upload:'input-123451.png'},...old],[ref,{...other,src:ref.src},...old],
        [ref,{...other,upload:name},...old],[{...ref,id:history[0]},...old]]) {
        assert.throws(()=>check({...view(25),cards},history));
    }
    assert.throws(()=>check({...view(25),assets:[old[0].src]},history));
    assert.throws(()=>io.checkedView(view(25),history,[name],['wrong-id'],false));
    const pair={cards:[{...other,upload:'input-123451.png'},ref,...old],
        frames:[ref.src,other.src],assets:[ref.src,other.src]};
    const frames=s=>io.checkedView(s,history,[name,'input-123451.png'],[ref.id],true);
    assert.deepEqual(frames(pair).added.map(c=>c.id),[ref.id,other.id]);
    assert.throws(()=>frames({...pair,frames:[other.src,ref.src]}));
    assert.throws(()=>frames({...pair,frames:[]}));
    assert.throws(()=>check({...view(25),frames:[ref.src]},history));
    assert.throws(()=>check({...view(25),busy:true},history));
    let reads=0;
    const stages=[{...view(25),cards:[tile(null),...old]},{...view(25),cards:[{...ref,loaded:false},...old]},view(25)];
    const got=await settleGallery(async()=>stages[Math.min(reads++,2)],
        s=>check(s,history),4,1);
    assert.deepEqual(got.added,[ref]);
    assert.equal(reads,4);
    reads=0;
    await assert.rejects(settleGallery(async()=>{reads++;return view(25)},
        ()=>ensure(false,'auth'),4,1),e=>e.flowReason==='auth');
    assert.equal(reads,1);
    await assert.rejects(settleGallery(async()=>view(25),()=>ensure(false,'no-match'),3,1),
        e=>e.flowReason==='no-match');
})().catch(e=>{console.error(e);process.exitCode=1});
"""
        subprocess.run(['node','--input-type=commonjs','-',str(INPUTS.resolve())],input=code,text=True,check=True)

    def test_resident_gallery_with_old_video_player(self):
        # B kept a playable video after replacing the thumbnail. Reproduce the
        # exact mix of 15 images, one regular video and one persistent player.
        code = browser_code()+r"""
const assert=require('node:assert/strict');
const io=require(process.argv[2]);
global.location=new URL(FLOW+'/project/fixture01');
const shown={getClientRects:()=>[{}],getAttribute:()=>null,closest:()=>null};
const token='media_'+'a'.repeat(168);
const url=FLOW+'/asb/'+token+'=mm,22,18,26';
const player={...shown,currentSrc:url,src:url,readyState:4,videoWidth:1280,videoHeight:720,
    paused:true,matches:s=>s.includes('video.fluid-media'),getAttribute:k=>k==='src'?url:null};
const photo=(id,video=false)=>({...shown,src:FLOW+'/asb/'+id+'=s512-rw',
    getAttribute:k=>!video && k==='data-media-id'?id:null,complete:true,naturalWidth:512});
let players=[player],controls=true,blocked=false;
const node=(img,video=false)=>({...shown,matches:s=>video && s==='flow-video-tile',
    querySelectorAll:s=>s==='video'&&!img?players:[],
    querySelector:s=>s==='img.thumbnail'||s==='img[data-media-id]'?img:
        controls && ['button[aria-label="下载"]','button[aria-label="重复使用提示"]'].includes(s)?shown:null});
const old=Array.from({length:15},(_,i)=>node(photo('image000'+i)));
old.splice(3,0,node(null,true));
old.splice(8,0,node(photo('thumbnailB',true),true));
global.document={querySelectorAll:s=>{
    if(s===EDITOR)return [{...shown,innerText:''}];
    if(s==='button.filter-segment[aria-pressed="true"]')return [{...shown,innerText:'所有媒体'}];
    if(s==='flow-image-tile,flow-video-tile')return old;
    if(blocked && s.includes('flow-pending-tile'))return [shown];
    return [];
}};
const view=galleryState();
assert.equal(view.busy,false);
const history=checkIdle(view);
assert.equal(history.length,17);
assert.equal(history[3],'thumb:'+token);
assert.equal(view.cards[3].loaded,true);
assert.equal(view.cards[3].playerOnly,true);
const report=pageCheck(view,[],[]);
assert.equal(report.pendingTiles,0);
assert.equal(report.players,1);
assert.equal(report.missingIds,0);
assert.equal(report.unloaded,0);
assert(!JSON.stringify(report).includes(token));
const name='input-123456.png';
const upload={upload:name,src:FLOW+'/asb/upload01=s64',id:'upload01',loaded:true,video:false};
const input={...view,empty:false,assets:[upload.src],cards:[upload,...view.cards]};
for(const frame of [false,true]){
    const checked=io.checkedView({...input,frames:frame?[upload.src]:[]},history,[name],[],frame);
    for(const video of [false,true]){
        const fresh={id:'result001',loaded:true,generated:true,video};
        assert.deepEqual(additions([fresh,...input.cards],checked.known,1,video),[fresh]);
    }
}
// An unknown player alone is never proof of a new result.
assert.throws(()=>additions(view.cards,history.filter(id=>id!==history[3]),1,true));
assert.throws(()=>ids([view.cards[3],view.cards[3]]));
blocked=true;
assert.equal(pageCheck(galleryState(),[],[]).pendingTiles,1);
assert.throws(()=>checkIdle(galleryState()),e=>e.flowReason==='page-held');
blocked=false;
function reject(){
    const state=galleryState();
    assert.equal(pageCheck(state,[],[]).pendingTiles,0);
    assert.equal(pageCheck(state,[],[]).missingIds,1);
    assert.throws(()=>checkIdle(state),e=>e.detail==='gallery-ids');
}
for(const bad of [[],[player,player],[{...player,readyState:1}],[{...player,videoWidth:0}],
    [{...player,error:{}}],[{...player,currentSrc:url+'0'}],[{...player,matches:()=>false}]]) {
    players=bad; reject();
}
for (const src of [url.replace(FLOW,'https://other.invalid'),url+'?extra',url+'#x',url+'/',url.split('=')[0],
        url.replace('=mm,','=s'),url.replace(token,'bad/token'),url.replace(token,'tiny')]) {
    players=[{...player,currentSrc:src,src,getAttribute:()=>src}];reject();
}
players=[player];controls=false;reject();controls=true;
old[3]=node(photo(token,true),true);
assert.deepEqual(checkIdle(galleryState()),history);
"""
        subprocess.run(['node','--input-type=commonjs','-',str(INPUTS.resolve())],input=code,text=True,check=True)

    def test_clear_only_owned_unsubmitted_editor(self):
        code = r"""
const assert=require('node:assert/strict');
const fs=require('node:fs'), io=require(process.argv[2]);
const root=process.argv[3], ticket='3'.repeat(32), folder=root+'/work/'+ticket;
const task={ticket,account:'example',lane:2,reason:'parallel',mode:'submit',method:'i2i',inputs:[{}],prompt:'our prompt'};
const bound={label:'p1',project:'project-b'},space='feimu-flow-B';
const name='input-123456.png', src='https://flow.google.com/asb/unique=s512-rw';
const card={upload:name,id:'validupload',loaded:true,src,video:false,generated:false};
const view={origin:123,empty:false,busy:false,clearable:true,assets:[src],frames:[],cards:[card],text:''};
const ready={...view,empty:true,assets:[],clearable:false};
let state=view,clicks=0,verify=0;
const page={snapshot:async()=>{},click:async s=>{
    assert.equal(s,'flow-prompt-box button[aria-label="清除提示"]');
    clicks++;state=ready;
},waitForSelector:async()=>{}};
const ctx={folder,lane:2,space,bound,account:task.account,page,
    guard:async()=>{verify++},readView:async()=>state};
const save=(file,obj)=>fs.writeFileSync(folder+'/'+file,JSON.stringify(obj)+'\n');
const clear=async extra=>io.clearDraft({...ctx,...extra}).catch(()=>false);
(async()=>{
    fs.mkdirSync(folder,{recursive:true});
    save('task.json',task);
    save('page.json',{space,...bound});
    save('fast.jsonl',{stage:'prepare'});
    assert.equal(await clear(),false);
    await io.remember(folder,task,[name],123);
    assert.equal(await clear(),false);
    save('fast.jsonl',{stage:'no-match',status:'STOP_ONLY'});
    for (const change of [{origin:888},{busy:true},{text:'personal draft'},{clearable:false},
        {assets:[src,src]},{assets:['unrelated']},{frames:[src]},{chip:'图片'},
        {cards:[{...card,upload:'input-987.png'}]},{cards:[{...card,generated:true}]}]) {
        state={...view,...change};assert.equal(await clear(),false);
    }
    state=view;
    for(const extra of [{account:'different'}, {bound:{...bound,project:'other'}},
        {bound:{...bound,label:'p2'}},{space:'feimu-flow-A'},{lane:1},
        {guard:async()=>{throw Error('takeover')}}])assert.equal(await clear(extra),false);
    for(const file of ['click.once','ready.json','result-source.json']) {
        save(file,{});assert.equal(await clear(),false);fs.unlinkSync(folder+'/'+file);
    }
    save('fast.jsonl',{stage:'arm',status:'STOP_ONLY'});
    assert.equal(await clear(),false);
    save('fast.jsonl',{stage:'no-match',status:'STOP_ONLY'});
    assert.equal(await clear({page:{...page,snapshot:async()=>{state={...view,text:'changed'}}}}),false);
    assert.equal(clicks,0);
    state=view;verify=0;
    assert.equal(await clear({folder:root+'/work/next'}),true);
    assert.equal(clicks,1);assert.equal(verify,2);
    assert.equal(await clear(),false);
    save('fast.jsonl',{stage:'prepare'});
    save('task.json',{...task,method:'i2v'});
    await io.remember(folder,task,[name],123);
    state={...view,text:task.prompt,frames:[src]};
    assert.equal(await clear({current:ticket}),true);
    assert.equal(clicks,2);
})().catch(e=>{console.error(e);process.exitCode=1});
"""
        with tempfile.TemporaryDirectory() as td:
            subprocess.run(['node','--input-type=commonjs','-',str(INPUTS.resolve()),td],
                           input=code,text=True,check=True)

    def test_ordinary_flow_editor(self):
        code = browser_code()+r"""
const assert=require('node:assert/strict');
const image={method:'i2i',model:'nano3',kind:'image',aspect:'3:4',prompt:'demo',inputs:[{}]};
const video={...image,method:'i2v',model:'omni-1.2-flash',kind:'video',seconds:5,aspect:'16:9',resolution:'720p'};
const state={plain:true,active:true,prompt:'demo',tiles:['ref'],assets:['ref'],summary:'Nano Banana 3 crop_portrait x1'};
verifyEditor(state,image);
assert.throws(()=>verifyEditor({...state,chip:'图片'},image));
assert.throws(()=>verifyEditor({...state,plain:false},image));
assert.throws(()=>verifyEditor({...state,summary:'Nano Banana Pro crop_portrait x1'},image));
const summary=' 视频 · 720p · 5 秒 crop_16_9 x1 ';
verifyEditor({...state,summary},video);
for (const wrong of ['360p','x2','6 秒','crop_9_16']) {
    const key={'360p':'720p','x2':'x1','6 秒':'5 秒','crop_9_16':'crop_16_9'}[wrong];
    assert.throws(()=>verifyEditor({...state,summary:summary.replace(key,wrong)},video));
}
let pressed='false',buttons=1,chip=false,mode='图片',kind='素材',clicks=[];
const button={getClientRects:()=>[{}],getAttribute:k=>k==='aria-pressed'?pressed:null};
const find=s=>s.includes('视频类型')?kind:mode;
global.document={
    querySelectorAll:s=>s.includes('flow-agent-mode-switch')?Array(buttons).fill(button):
        s==='.direct-command-chip-label'?(chip?[button]:[]):[{textContent:find(s)}],
    querySelector:s=>({textContent:find(s)})
};
const page={snapshot:async()=>{},waitForSelector:async()=>{},evaluate:async(fn,data)=>fn(data),
            waitForFunction:async(fn,data)=>assert(fn(data))};
const click=async s=>{
    const value=s.match(/:has-text\("(.+)"\)$/)[1];
    clicks.push(value);
    if (s.includes('视频类型')) kind=value; else mode=value;
};
(async()=>{
    for (const change of [()=>pressed='true',()=>pressed=null,()=>buttons=0,()=>buttons=2,()=>chip=true]) {
        change();
        await assert.rejects(selectPlainModes(page,click,image,true),e=>e.flowReason==='page-held');
        pressed='false';buttons=1;chip=false;
    }
    await selectPlainModes(page,click,image,true);
    await assert.rejects(selectPlainModes(page,click,video,false));
    assert.deepEqual(clicks,[]);
    await selectPlainModes(page,click,video,true);
    await selectPlainModes(page,click,video,false);
    await assert.rejects(selectPlainModes(page,click,{...video,method:'r2v'},false));
    await selectPlainModes(page,click,{...video,method:'r2v'},true);
    await selectPlainModes(page,click,{...video,method:'t2v'},true);
    await selectPlainModes(page,click,image,true);
    assert.deepEqual(clicks,['视频','帧','素材','图片']);
})().catch(e=>{console.error(e);process.exitCode=1});
"""
        subprocess.run(['node','--input-type=commonjs','-'],input=code,text=True,check=True)

    def run_resident(self, code):
        with tempfile.TemporaryDirectory() as td:
            for path in (INPUTS, GALLERY):
                (Path(td)/path.name).write_bytes(path.read_bytes())
            subprocess.run(['node','--input-type=commonjs','-',td],input=code,text=True,check=True)

    def test_video_thumbnail_rotation(self):
        self.run_resident(browser_code() + Path(__file__).with_name('validate_ego_video.js').read_text())

    def test_resident_page_lifecycle(self):
        code = browser_code()+r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const work=process.argv[2]+'/work', folder=work+'/ticket';
const events=[];
const projects={1:{label:'p2',project:'project-A'},2:{label:'p1',project:'project-B'}};
const profile={profileId:'sample',account:'example',projects};
let owner='agent',opener='agent',user='example',active=true,missing=false,empty=true,busy=false;
let duplicate=false,previous=FLOW+'/project/project-A',profileId='sample';
let adjust='',loading=0,plain=false;
const image=id=>({id,video:false,loaded:true});
const video=id=>({id,video:true,loaded:true});
const cards=[image('image111'),video('video111')];
const spaces=['feimu-flow-A','feimu-flow-B'];
const listTaskSpaces=async()=>missing?[]:spaces.map(name=>({name,ownership:owner,profileId}));
const page={
    href:previous,url:async()=>page.href,spaceId:33,
    snapshot:async()=>{},waitForSelector:async()=>{},
    waitForFunction:async(fn,url)=>{global.location=new URL(page.href);assert(fn(url))},
    evaluate:async(fn,arg)=>{
        if(arg?.accountSelector===ACCOUNT)return {accounts:['('+user+'@gmail.com)'],failures:['old']};
        if(fn===plainEditor) return plain;
        if(fn.name==='galleryState') {
            const pending=loading>0;
            if (pending) loading--;
            return {cards,empty,busy:busy || !!adjust || pending,loading:pending,adjust,chip:'',origin:101};
        }
        if(adjust==='scroll' && String(fn).includes('scrollTop')) {
            const el={scrollTop:53,getClientRects:()=>[{}]};
            global.document={querySelectorAll:()=>[el]};
            fn();
            assert.equal(el.scrollTop,0);
            events.push('top');adjust='';return;
        }
        return arg==='图片'?true:101;
    },
    click:async selector=>{
        events.push(selector);
        if (selector==='button.filter-segment[aria-label="所有媒体"]') {adjust='scroll';return}
        throw Error('end preflight');
    },
    cdp:async(method,params)=>{
        if(method==='Page.getNavigationHistory')return {currentIndex:2,entries:[
            {id:1,url:FLOW+'/'},{id:2,url:previous},{id:3,url:page.href}]};
        assert.equal(method,'Page.navigateToHistoryEntry');assert.equal(params.entryId,2);
        events.push('back');page.href=previous;
    }
};
const useTaskSpace=async name=>{
    const label=name===spaces[0]?'p2':'p1';
    return {
        tabs:async()=>[{label,openedBy:opener,active,url:page.href},
            {label:'p9',active:!active,url:duplicate?page.href:FLOW+'/project/other-p9'}],
        page:l=>{assert.equal(l,label);return page}
    };
};
const createTaskSpace=async()=>{events.push('create');throw Error('unexpected create')};
async function round(phase,lane=1,confirmed) {
    const log=console.log;let output;
    console.log=line=>{output=JSON.parse(line)};
    try {await runFlow(['warm','keepalive'].includes(phase)?work:folder,phase,'',lane,confirmed)} finally {console.log=log}
    return output;
}
(async()=>{
    fs.mkdirSync(folder,{recursive:true});
    const save=(file,data)=>fs.writeFileSync(folder+'/'+file,JSON.stringify(data)+'\n');
    save('../../profile.json',profile);
    save('../../worker-1.json',{lane:1,state:'working'});
    assert.equal((await round('keepalive')).error,'busy');
    save('../../worker-1.json',{lane:1,state:'reconnecting'});
    let snapshots=0;
    page.snapshot=async()=>{snapshots++};
    plain=true;
    assert.deepEqual(await round('keepalive'),{ready:true,spaceId:33,timeOrigin:101});
    save('../../worker-1.json',{lane:1,state:'ready'});
    assert.deepEqual(await round('keepalive'),{ready:true,spaceId:33,timeOrigin:101});
    plain=false;
    assert.equal((await round('keepalive')).error,'page-held');
    plain=true;
    owner='agentDelegatedToUser';
    assert.equal((await round('keepalive')).error,'page-held');
    owner='agent';user='wrong';
    assert.equal((await round('keepalive')).error,'auth');
    user='example';missing=true;
    assert.equal((await round('keepalive')).error,'page-missing');
    missing=false;empty=false;
    assert.equal((await round('keepalive')).error,'page-held');
    empty=true;busy=true;
    assert.equal((await round('keepalive')).error,'page-held');
    busy=false;page.href=FLOW+'/project/project-B';
    assert.equal((await round('keepalive')).error,'page-held');
    page.href=previous;
    assert.equal(snapshots,2);
    plain=false;
    assert.deepEqual(events,[]);
    assert.deepEqual(fs.readdirSync(folder),[]);
    const t={reason:'parallel',mode:'submit',account:'example',lane:1,ticket:'a'.repeat(32),
        kind:'image',method:'i2i',model:'nano3',aspect:'1:1',inputs:[{}],prompt:'demo',expires:Date.now()/1000+600};
    save('task.json',{mode:'check',reason:'recheck',account:t.account,lane:1,expires:t.expires});
    assert.equal((await round('review')).error,'page-held');
    plain=true;
    const evidence=await round('review');
    assert(evidence.ready && evidence.historyCount===1 && /^[a-f0-9]{64}$/.test(evidence.stamp));
    empty=false;assert.equal((await round('review')).error,'page-held');empty=true;
    user='wrong';assert.equal((await round('review')).error,'auth');user='example';
    busy=true;assert.equal((await round('review')).error,'page-held');busy=false;
    cards[0].id=null;assert.equal((await round('keepalive')).error,'no-match');cards[0].id='image111';
    plain=false;
    for(const model of ['nano-pro','nano2.1','nano2','nano2-lite','omni-1.2-flash']) {
        save('task.json',{...t,model});
        assert.equal((await round('prepare')).error,'model');
    }
    assert.deepEqual(events,[]);
    save('task.json',t);
    for (const i of [1,2]) {
        page.href=FLOW+'/project/'+projects[i].project;
        assert.deepEqual(await round('warm',i),{ready:true,created:false,media:2,players:0,timeOrigin:101});
    }
    assert.equal((await round('warm')).error,'page-held');
    page.href=previous;
    loading=2;
    assert.equal((await round('warm')).ready,true);
    assert.equal((await round('prepare')).error,'page-held');
    fs.unlinkSync(folder+'/page.json');
    plain=true;
    for (const fault of [()=>owner='agentDelegatedToUser',()=>opener='unknown',()=>active=false,
            ()=>duplicate=true,()=>empty=false,()=>busy=true,()=>profileId='wrong']) {
        fault();assert.equal((await round('warm')).error,'page-held');
        owner=opener='agent';active=empty=true;busy=duplicate=false;profileId='sample';
    }
    user='wrong';assert.equal((await round('warm')).error,'auth');user='example';
    missing=true;assert.equal((await round('warm')).error,'page-missing');missing=false;
    save('../../profile.json',{...profile,projects:{}});
    assert.equal((await round('warm')).error,'page-missing');
    save('../../profile.json',{...profile,projects:{1:projects[1],2:projects[1]}});
    assert.equal((await round('warm')).error,'page-held');
    save('../../profile.json',profile);
    page.href=FLOW+'/';
    assert.equal((await round('warm')).error,'page-held');
    page.href=previous+'/chat/chat0001';
    assert.equal((await round('warm')).ready,true);
    page.href=previous;
    assert.deepEqual(events,[]);
    adjust='filter';
    assert.equal((await round('warm')).error,'page-held');
    assert.equal((await round('keepalive')).ready,true);
    assert.deepEqual(events,[]);
    assert.equal((await round('prepare')).stage,'settings');
    assert.deepEqual(events.splice(0,2),['button.filter-segment[aria-label="所有媒体"]','top']);
    assert.deepEqual(events,[TRIGGER]);
    save('ready.json',{project:'project-A',account:'example',space:spaces[0]});
    assert.equal((await round('submit')).error,'page-held');
    save('fast.jsonl',{stage:'finish'});
    assert.equal((await round('close')).error,'receipt');
    save('fast.jsonl',{stage:'returned'});
    save('result-source.json',{project:'project-A',source:'fresh001'});
    page.href=previous+'/edit/existing';
    assert.equal((await round('close')).error,'page-held');
    page.href=previous+'/edit/fresh001';
    previous=FLOW+'/';
    assert.equal((await round('close')).error,'page-held');
    previous=FLOW+'/project/project-A';
    assert.equal((await round('close')).parked,true);
    save('../../worker-1.json',{lane:1,state:'ready'});
    assert.equal((await round('park-empty',1,'project-A')).parked,true);
    assert.equal((await round('park-empty',1,'project-B')).error,'page-held');
    assert.deepEqual(events,[TRIGGER,'back']);
    const old=ids(cards);
    const fresh=image('fresh001');
    assert.deepEqual(additions([fresh,...cards],old,1,false),[fresh]);
    assert.deepEqual(additions([fresh,cards[0]],old,1,false),[fresh]);
    assert.deepEqual(additions([video('fresh001'),...cards],old,1,true),[video('fresh001')]);
    for(const actual of [cards,[fresh],[fresh,cards[1]],[fresh,fresh,...cards],[fresh,image('another1'),...cards],
        [video('fresh001'),...cards],[{...fresh,id:null},...cards],[{...fresh,loaded:false},...cards]]) {
        assert.throws(()=>additions(actual,old,1,false));
    }
    let shown=old;
    global.document={querySelectorAll:s=>s==='flow-image-tile img[data-media-id]'||s===VIDEO_THUMB?
        shown.map(id=>({getAttribute:()=>id,complete:true,naturalWidth:900})):[]};
    for(const video of [false,true]) {
        shown=old;
        assert.equal(renderSignal({known:old,video,thumb:VIDEO_THUMB}),false);
        shown=['fresh001',...old];
        assert.equal(renderSignal({known:old,video,thumb:VIDEO_THUMB}),'ready');
    }
    const thumbnail={getAttribute:()=>null,closest:()=>null,src:FLOW+'/asb/videokey=s640-rw',complete:true,naturalWidth:640};
    global.location=new URL(FLOW);
    global.document={querySelectorAll:s=>s===VIDEO_THUMB?[thumbnail]:[]};
    assert.deepEqual(ids([video('thumb:videokey')]),['thumb:videokey']);
    assert.throws(()=>ids([video('thumb:bad/selector')]));
    assert.throws(()=>ids([image('thumb:videokey')]));
    assert.equal(renderSignal({known:['thumb:videokey'],video:true,thumb:VIDEO_THUMB}),false);
    assert.equal(renderSignal({known:[],video:true,thumb:VIDEO_THUMB}),'ready');
    let panelOpen=1,menu=0,toggles=0;
    const toggle=async s=>{assert.equal(s,TRIGGER);panelOpen=0;toggles++};
    const settingsPage={snapshot:async()=>{},evaluate:async()=>({count:panelOpen,menus:menu}),
        waitForSelector:async(s,opts)=>{assert.equal(s,PANEL);assert.equal(opts.state,'hidden');assert.equal(panelOpen,0)}};
    await closeSettings(settingsPage,toggle);
    await closeSettings(settingsPage,toggle);
    assert.equal(toggles,1);
    menu=1;panelOpen=1;
    await assert.rejects(closeSettings(settingsPage,toggle));
    assert.equal(toggles,1);
})().catch(e=>{console.error(e);process.exitCode=1});
"""
        self.run_resident(code)

    def test_auth_error_marks_current_ticket(self):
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

    def test_bound_review_requires_fresh_page_evidence(self):
        self.task.update(mode='check',reason='recheck',lane=1)
        (self.folder/'task.json').write_text(json.dumps(self.task))
        req=dict(action='checked',ticket=self.task['ticket'],account='example',ready=True)
        with patch.object(ego,'browser',return_value={'ready':True,'historyCount':1,'stamp':'a'*64}) as read, \
                patch.object(ego,'request') as submit:
            result=ego.fast(self.claim)
            self.assertEqual((result['status'],result['historyCount'],result['space']),('MANUAL',1,'feimu-flow-A'))
            ego.verify_bound_action(self.folder,self.task,req)
            read.return_value={'ready':True,'historyCount':1,'stamp':'b'*64}
            with self.assertRaises(ValueError):
                ego.verify_bound_action(self.folder,self.task,req)
            for state in ('restricted','auth','page-held','no-match'):
                read.return_value={'error':state}
                with self.assertRaises(ValueError):
                    ego.verify_bound_action(self.folder,self.task,req)
            self.assertEqual([c.args[1] for c in read.call_args_list],['review']*7)
            submit.assert_not_called()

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
        code = browser_code()+r"""
const assert = require('node:assert/strict');
const scan=()=>renderSignal({accountSelector:ACCOUNT});
const visible={getClientRects:()=>[{}],closest:()=>null,querySelector:()=>null};
const refund='warning\n失败\n我们发现了一些异常活动。\n我们将退还本次生成的费用。退款可能需要几分钟才会到账。';
const old={...visible,innerText:refund,getAttribute:()=> 'old video'};
const grid='flow-grid-tile-container[role="group"]';
let tiles=[old],alerts=[],challenge=[];
global.document={body:{innerText:refund},querySelectorAll:s=>s===grid?tiles:
    s.includes('[role=alert]')?alerts:s.includes('recaptcha')?challenge:[]};
const before=scan();
assert.equal(before.issue,null);
assert.equal(before.failures.length,1);
const render={known:[],video:false,previousFailures:before.failures};
assert.equal(renderSignal(render),false);
const read=global.document.querySelectorAll;
const tailImage={...visible,complete:true,naturalWidth:512,getAttribute:()=> 'old-tail-row'};
global.document.querySelectorAll=s=>s==='flow-pending-tile'?[visible]:
    s==='flow-image-tile img[data-media-id]'?[tailImage]:read(s);
assert.equal(renderSignal(render),false);
alerts=[{...visible,innerText:'操作频繁'}];assert.equal(renderSignal(render),'notice');
alerts=[];global.document.querySelectorAll=read;
const nested={...visible,innerText:refund,closest:s=>s===grid?old:null};
alerts=[nested];assert.equal(scan().issue,null);
alerts=[{...nested,innerText:refund+' 验证身份'}];assert.equal(scan().issue,'auth');
alerts=[{...nested,innerText:refund+' 操作频繁'}];assert.equal(scan().issue,'restricted');
alerts=[{...visible,innerText:'异常活动',closest:s=>s.includes('contenteditable')?visible:null}];
assert.equal(scan().issue,null);
alerts=[{...visible,innerText:'操作频繁'}];
assert.equal(scan().issue,'restricted');
assert.equal(renderSignal(render),'notice');
alerts=[{...visible,innerText:'验证身份'}];
assert.equal(scan().issue,'auth');
alerts=[];challenge=[visible];assert.equal(scan().issue,'auth');
challenge=[{getClientRects:()=>[]}];assert.equal(scan().issue,null);
tiles=[old,{...old,getAttribute:()=> 'new request'}];
assert.equal(renderSignal(render),'notice');
assert.equal(renderSignal({...render,accountSelector:ACCOUNT}).issue,'restricted');
tiles=[old,old];assert.equal(scan().issue,null);assert.equal(renderSignal(render),'notice');
tiles=[{...old,getAttribute:()=>null}];assert.equal(scan().issue,null);
const prior=scan().failures;
tiles.push({...old,getAttribute:()=>null});assert.equal(renderSignal({...render,previousFailures:prior}),'notice');
tiles=[{...old,innerText:'warning\n失败\n异常活动'}];assert.equal(scan().issue,null);
alerts=[{...visible,innerText:'异常活动',closest:s=>s===grid?tiles[0]:null}];
assert.equal(scan().issue,null);
alerts=[];tiles=[{...old,innerText:'warning\n失败\n无法生成'}];assert.equal(scan().issue,null);
assert.equal(renderSignal({...render,accountSelector:ACCOUNT}).issue,'render-error');
tiles=[{...old,querySelector:s=>s==='flow-pending-tile'?visible:null}];assert(scan().issue);
const t = {method:'i2i',model:'nano3',cap:0,aspect:'16:9',kind:'image',prompt:'story',inputs:[{}]};
assert.equal(imageRatioOption('16:9'),'loc=css:button[role="menuitemradio"]:has-text("16:9")');
assert.throws(()=>imageRatioOption('4:3"'));
const selectedFilter = {innerText:'dashboard',getAttribute:()=> '所有媒体',getClientRects:()=>[{}]};
const textbox = {innerText:'\n',getClientRects:()=>[{}]};
global.location={pathname:'/project/fixture0'};
global.document={querySelectorAll:s=>s===EDITOR?[textbox]:
    s==='button.filter-segment[aria-pressed="true"]'?[selectedFilter]:[]};
assert.deepEqual(checkIdle(galleryState()),[]);
selectedFilter.getAttribute=()=> '图片';
assert.throws(()=>checkIdle(galleryState()));
const allButton='button.filter-segment[aria-label="所有媒体"]';
global.document={querySelectorAll:s=>s===EDITOR?[textbox]:
    s==='button.filter-segment[aria-pressed="true"]'||s===allButton?[selectedFilter]:[]};
assert.equal(galleryState().adjust,'filter');
textbox.innerText='do not touch';
assert.equal(galleryState().adjust,'');
textbox.innerText='';
const selectors=global.document.querySelectorAll;
global.document.querySelectorAll=s=>s.includes('flow-pending-tile')?[textbox]:selectors(s);
assert.equal(galleryState().adjust,'');
assert.equal(galleryState().reason,'active');
global.document.querySelectorAll=selectors;
selectedFilter.getAttribute=()=> '所有媒体';
textbox.innerText='unsent draft';
assert.throws(()=>checkIdle(galleryState()));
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
const state = {chip:'图片',active:true,summary:'Nano Banana 3 crop_16_9 x1',prompt:'story',
               tiles:['a'],assets:['a']};
verifyEditor(state,t);
const filename='input-123451.png';
const option=(name,selected)=>({innerText:name,getClientRects:()=>[{}],
    getAttribute:()=> 'false',classList:{contains:c=>c==='asset-item-active' && selected}});
let options=[option('input-0.png',true)];
global.document={querySelectorAll:()=>options};
assert.equal(uploadOption(filename),null);
options.push(option(filename,false));
assert.deepEqual(uploadOption(filename),{selected:false});
options[1]=option(filename,true);
assert.deepEqual(uploadOption(filename),{selected:true});
options.push(option(filename,true));
assert.equal(uploadOption(filename),null);
const candidate={id:'gallery123',src:FLOW+'/asb/same=s128-rw'};
const selected={id:'gallery123',src:FLOW+'/asb/same=s1024-rw'};
verifySelection([selected],candidate);
for(const observed of [[],[selected,selected],[{...selected,id:'edit-or-other'}],
    [{...selected,src:FLOW+'/asb/other=s1024-rw'}]]) {
    assert.throws(()=>verifySelection(observed,candidate));
}
verifyEditor({...state,tiles:[FLOW+'/asb/ref=s300-rw'],assets:[FLOW+'/asb/ref=s64']},t);
assert.throws(()=>verifyEditor({...state,tiles:[FLOW+'/asb/ref=s300'],assets:[FLOW+'/asb/other=s64']},t));
verifyEditor({...state,summary:'Nano Banana 3 crop_landscape x1'},{...t,model:'nano3',aspect:'4:3'});
for (const change of [{prompt:'Story'},{assets:['b']},{chip:'视频'},{active:false},
       {summary:'Nano Banana Pro crop_16_9 x1'},{summary:'Nano Banana 2.1 crop_16_9 x1'},
       {summary:'Nano Banana 3 crop_16_9 x2'}]) {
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
