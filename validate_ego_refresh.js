// Local page double for periodic idle document refresh (feimu_refresh.js).
const files=await import('node:fs');
const assert=(await import('node:assert/strict')).default;
const [sample,scenario]=process.argv.slice(2);
const readJson=s=>JSON.parse(files.readFileSync(sample+'/'+s));
const testLane=files.existsSync(sample+'/project-1.refresh')?1:2;
const req=readJson('project-'+testLane+'.refresh');
const owner=readJson('profile.json'), label=owner.projects[testLane].label;
const host='https://flow.google.com', projectURL=host+'/project/'+req.project;
let reloaded=false, currentOrigin=req.origin, agentPanel=false, agentPressed=false;
globalThis.location=new URL(projectURL);
globalThis.performance={get timeOrigin(){return currentOrigin;}};
const visible={getAttribute:()=>null,getClientRects:()=>[{}],closest:()=>null,querySelector:()=>null};
globalThis.document={querySelectorAll:s=>{
    if (s.includes('SignOutOptions')) return [{getAttribute:()=>'('+owner.account+'@gmail.com)'}];
    if (reloaded && s==='flow-agent-panel button[aria-label="关闭"]' && agentPanel) return [visible];
    if (reloaded && s==='flow-agent-mode-switch button.switch[aria-label="Flow 智能体"]' && !agentPanel && scenario==='agent-panel')
        return [{...visible,getAttribute:k=>k==='aria-pressed'?(agentPressed?'true':'false'):null}];
    return [];
},querySelector:s=>document.querySelectorAll(s)[0] || null};
const listTaskSpaces=async()=>[{name:'feimu-flow-'+'AB'[testLane-1],profileId:owner.profileId,
    ownership:scenario==='owner'?'user':'agent'}];
const fakePage={
    url:async()=>location.href,spaceId:12,snapshot:async()=>{},
    waitForSelector:async()=>{},waitForFunction:async()=>{},
    evaluate:async(fn,arg)=>{
        if(fn.name==='galleryState') return {empty:scenario!=='draft',busy:scenario==='busy',top:true,all:true,
            origin:currentOrigin,frames:[],assets:[],pendingTiles:0,cards:[]};
        if(fn.name==='plainEditor') return !(agentPanel || agentPressed);
        return fn(arg);
    },
    goto:async targetUrl=>{
        assert(!reloaded && targetUrl===projectURL);
        reloaded=true;
        if(scenario==='reload-fail') throw Error('reload failed');
        location=new URL(targetUrl);
        if(scenario!=='stale-origin') currentOrigin=req.origin+5000;
        if(scenario==='agent-panel') { agentPanel=true; agentPressed=true; }
    },
    click:async selector=>{
        if(selector==='flow-agent-panel button[aria-label="关闭"]') {
            assert(reloaded && agentPanel);
            agentPanel=false;
        } else if(selector==='flow-agent-mode-switch button.switch[aria-label="Flow 智能体"]') {
            assert(reloaded && !agentPanel && agentPressed);
            agentPressed=false;
        } else throw Error('unexpected action');
    }
};
const useTaskSpace=async()=>({
    tabs:async()=>[{active:true,label,openedBy:'agent',url:location.href}],
    page:ref=>{assert.equal(ref,label); return fakePage}
});
