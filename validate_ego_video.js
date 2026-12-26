// Appended to the installed-style Node round by validate_ego_fast.py.
// No live browser, credentials, provider, or network access.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const root = process.argv[2];
const {videoChange} = require(root+'/feimu_gallery.js');
const old = Array.from({length:24}, (_,i)=>i<=10 && i%2===0 ? 'thumb:oldvideo'+i : 'oldimage'+i);
const tile = id=>({
    id, video:id.startsWith('thumb:'), generated:true, loaded:true,
    src:FLOW+'/asb/'+id.replace('thumb:','')+'=s512-rw'
});
const view = cards=>({cards, top:true,all:true,busy:false,empty:true,assets:[],frames:[],pendingTiles:0});
// 24 old entries, 23 rendered after submit. Three old thumbnails have
// new keys. The two cards in the first row both need prompt checks.
const current = ['thumb:boat0001',...old.slice(0,22)].map(tile);
for (const i of [1,5,7]) current[i]=tile('thumb:renewed0'+i);
const baseline=old.map(tile);
const known=[...old,'thumb:olderkey'];
assert.throws(()=>additions(current,known,1,true));
const match=videoChange(view(current),old,known);
assert.deepEqual(match,{item:current[0],rivals:[current[1]],anchors:19,renewed:3});
const changed = (index,card)=>current.map((c,i)=>i===index?card:c);
function rejects(cards,props={}) {
    assert.throws(()=>videoChange({...view(cards),...props},old,known), e=>e.flowReason==='no-match');
}
for (const change of [{top:false},{all:false},{busy:true},{empty:false},{pendingTiles:1}]) rejects(current,change);
for (const change of [{video:false},{generated:false},{loaded:false},{playerOnly:true}]) {
    for (const i of [0,1,5]) rejects(changed(i,{...current[i],...change}));
}
for (const cards of [
    current.slice(1), current.slice(0,3), current.slice(0,8), [...current,tile('unexpected')],
    changed(0,tile(old[0])),changed(0,tile('thumb:olderkey')),changed(1,current[3]),
    changed(3,tile(old[10])), changed(2,tile('thumb:unknown8')),changed(2,tile('wrongimg')),
    changed(5,tile('changed00')),changed(5,tile('thumb:olderkey')),changed(7,current[5]),
    [current[1],current[0],current[2],current[5],...current.slice(4,5),current[3],...current.slice(6)]
]) rejects(cards);
// An unchanged upload anchors a first-frame video but cannot be the output.
const upload={...tile('frame0001'),generated:false,upload:'input-123456.png'};
const frameWindow=[upload.id,...old];
const withFrame=videoChange(view([current[0],upload,...current.slice(1)]),frameWindow,frameWindow);
assert.equal(withFrame.item,current[0]);
assert.deepEqual(withFrame.rivals,[]);

// Ignore preview renewal while all stable neighbours are still in place.
global.location=new URL(FLOW);
function signal(cards,pending=false) {
    const nodes=cards.map(c=>{
        const img={src:c.src,complete:true,naturalWidth:480,getAttribute:()=>c.video?null:c.id,
            closest:s=>s==='flow-video-tile'?node:null};
        const node={img,getAttribute:()=>null,querySelector:()=>c.video?null:img};
        return node;
    });
    global.document={querySelectorAll:s=>{
        if (s==='flow-pending-tile' && pending) return [{getClientRects:()=>[{}]}];
        if (s==='flow-image-tile,flow-video-tile') return nodes;
        if (s===VIDEO_THUMB) return nodes.filter((_,i)=>cards[i].video).map(n=>n.img);
        return [];
    }};
    return renderSignal({known,baseline:old,video:true,thumb:VIDEO_THUMB});
}
assert.equal(signal(current.slice(1)),false);
assert.equal(signal(current,true),false);
assert.equal(signal(current),'ready');

// Drive the real submit/collect/download control flow against a local page double.
const project='project-B', url=FLOW+'/project/'+project;
const profile={account:'example',profileId:'sample',projects:{
    1:{label:'p1',project:'project-A'},2:{label:'p2',project}
}};
const task={kind:'video',method:'t2v',seconds:10,model:'omni-1.2-flash',cap:60,resolution:'720p',
    aspect:'16:9',inputs:[],prompt:'orange paper boat',mode:'submit',reason:'parallel',lane:2,
    account:profile.account,expires:Date.now()/1000+1200};
const info={prompt:task.prompt,labels:['Omni 1.2 Flash','16:9','10 秒','分辨率：720p']};
const write=(f,v)=>fs.writeFileSync(f,JSON.stringify(v));
write(root+'/profile.json',profile);
const listTaskSpaces=async()=>[{name:'feimu-flow-B',profileId:'sample',ownership:'agent'}];
let page;
const useTaskSpace=async()=>({
    tabs:async()=>[{label:'p2',active:true,openedBy:'agent',url:page.href}],page:()=>page
});
async function round(name, {rival='an old clip',target=info,cards=current}={}) {
    const folder=root+'/work/'+name;
    fs.mkdirSync(folder,{recursive:true});
    write(folder+'/task.json',task);
    write(folder+'/ready.json',{account:task.account,space:'feimu-flow-B',project,known,history:old,
        uploaded:[],assets:[],tiles:[],names:[],quote:30,at:Date.now()});
    let clicks=0, downloads=0, selected='',result,viewCount=0;
    const panels=[];
    const head=videoSelector(current[0].id), neighbour=videoSelector(current[1].id);
    page={
        href:url,url:async()=>page.href,snapshot:async()=>{},waitForSelector:async()=>{},
        waitForFunction:async()=>{},keyboard:{press:async k=>assert.equal(k,'Escape')},
        hover:async s=>{assert([head,neighbour].includes(s));selected=s},
        evaluate:async(fn,arg)=>{
            if(arg?.accountSelector===ACCOUNT)return {accounts:['(example@gmail.com)'],failures:[]};
            if(fn===plainEditor)return true;
            if(fn.name==='galleryState'){
                if (clicks) viewCount++;
                return view(clicks?cards:baseline);
            }
            if(fn.name==='renderSignal')return 'ready';
            if(arg===PANEL) {
                if (String(fn).includes('menus:')) return {count:0,menus:0};
                return {'模式':'视频','视频类型':'素材',model:'Omni 1.2 Flash',count:'x1',aspect:task.aspect,
                    seconds:10,resolution:'720p',cost:'生成将消耗 30 个点数'};
            }
            if(arg?.editor===EDITOR)return {active:true,prompt:task.prompt,chip:'',assets:[],tiles:[],
                summary:'视频 · 720p · 10秒 crop_16_9 x1'};
            if(arg==='flow-info-panel')return selected===head?target:{...info,prompt:rival};
            if(arg===head || arg===neighbour)return true;
            if(typeof arg==='string' && arg.includes('aria-checked'))return arg.includes('视频类型')?'素材':'视频';
            throw Error('unexpected page read');
        },
        click:async s=>{
            if(s===GENERATE){clicks++;return}
            if(s===TRIGGER || s.includes('下载媒体内容')) return;
            if(s.endsWith(' button.footer-left[aria-haspopup="true"]')){panels.push(selected);return}
            if(s===head){assert.equal(selected,head);page.href=url+'/edit/boatwork01';return}
            if(s.includes('720p 原始尺寸')){downloads++;return}
            throw Error('unexpected click');
        },
        waitForEvent:async name=>{
            assert.equal(name,'download');
            return {suggestedFilename:()=> 'out.mp4',saveAs:async p=>assert.equal(p,folder+'/result.mp4')};
        }
    };
    const log=console.log;
    try {
        console.log=line=>{result=JSON.parse(line)};
        await runFlow(folder,'submit','');
    } finally {console.log=log}
    assert.equal(clicks,1);
    assert(viewCount>=2);
    assert.deepEqual(panels,cards===current ? (rival && rival!==task.prompt?[neighbour,head]:[neighbour]):[head]);
    if (target!==info || !rival || rival===task.prompt) {
        assert.equal(result.error,'no-match');
        assert.equal(downloads,0);
        assert(!fs.existsSync(folder+'/result-source.json'));
    } else {
        assert.equal(downloads,1);
        assert.equal(result.matched,true);
        assert.equal(result.source,'boatwork01');
        assert.equal(result.project,project);
    }
}
(async()=>{
    await round('rotated');
    await round('normal',{cards:[current[0],...baseline]});
    await round('duplicate',{rival:task.prompt});
    await round('unknown',{rival:''});
    await round('different',{target:{...info,prompt:'different'}});
    await round('wrong-spec',{target:{...info,labels:info.labels.slice(0,3)}});
})().catch(e=>{console.error(e);process.exitCode=1});
