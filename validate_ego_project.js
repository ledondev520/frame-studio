// Local page double. The real renderSignal, gate checks and JS navigation run
// against synthetic UI states, with the real client's private temporary files.
const files=await import('node:fs');
const assert=(await import('node:assert/strict')).default;
const [sample,scenario]=process.argv.slice(2);
const readJson=s=>JSON.parse(files.readFileSync(sample+'/'+s));
const testLane=files.existsSync(sample+'/project-1.pending')?1:2;
const flags=readJson('project-'+testLane+'.pending');
const localWork=sample+'/work/'+flags.ticket;
const owner=readJson('profile.json'), label=owner.projects[testLane].label;
const host='https://flow.google.com', originalURL=host+'/project/'+flags.project;
let walkthrough=scenario==='walkthrough', projects=!walkthrough, created=false, reloaded=false, currentOrigin=145;
let agentPanel=false, agentPressed=false;
globalThis.location=new URL(originalURL);
globalThis.performance={get timeOrigin(){return currentOrigin;}};
const visible={getAttribute:()=>null,getClientRects:()=>[{}],closest:()=>null,querySelector:()=>null};
const promptLabel=scenario==='other'?'unrelated':'a boat';
const card={...visible,innerText:'warning\n失败\n我们发现了一些异常活动。请注意，修改页面的浏览器扩展程序可能会导致问题。\n我们将退还本次生成的费用。'};
const group={...card,querySelector:s=>s.includes('flow-error-tile')?card:null,
    getAttribute:key=>key==='aria-label'?promptLabel:null};
globalThis.document={querySelectorAll:s=>{
    if (s==='flow-grid-tile-container[role="group"]' && location.href===originalURL) return [group];
    if (s.includes('SignOutOptions')) return [{getAttribute:()=>scenario==='account'?'': '('+owner.account+'@gmail.com)'}];
    if (s.includes('[role=alert]') && scenario==='banner') return [{...visible,innerText:'操作频繁'}];
    if (s.includes('recaptcha') && scenario==='auth') return [visible];
    if (location.href===originalURL && s==='button[aria-label="首页"]') return [visible];
    if (reloaded && s==='flow-agent-panel button[aria-label="关闭"]' && agentPanel) return [visible];
    if (reloaded && s==='flow-agent-mode-switch button.switch[aria-label="Flow 智能体"]' && !agentPanel && scenario==='agent-panel')
        return [{...visible,getAttribute:k=>k==='aria-pressed'?(agentPressed?'true':'false'):null}];
    if (location.pathname!=='/') return [];
    if (s.includes('walkthrough-action-button') && walkthrough) return [{...visible,innerText:'Skip'}];
    if (s.includes('[role=dialog]') && walkthrough) return [{...visible,contains:()=>true}];
    if (s==='button.home-tab-pill') return [{...visible,innerText:'grid_view 项目'}];
    if (s.includes('projects-grid-new-project-button') && projects) return [visible];
    return [];
},querySelector:s=>document.querySelectorAll(s)[0] || (s.includes('empty-project-message')?visible:null)};
const listTaskSpaces=async()=>[{name:'feimu-flow-'+'AB'[testLane-1],profileId:owner.profileId,
    ownership:scenario==='owner'?'user':'agent'}];
const fakePage={
    url:async()=>location.href,spaceId:12,snapshot:async()=>{},
    waitForSelector:async()=>{},waitForFunction:async()=>{},
    evaluate:async(fn,arg)=>{
        if(fn.name==='galleryState') return {empty:scenario!=='draft',busy:scenario==='busy',top:true,all:true,
            origin:scenario==='mismatch'?123:currentOrigin,frames:[],assets:[],pendingTiles:0,
            cards:!created?[{id:'oldmedia1'}]:scenario==='not-empty'?[{id:'othermedia'}]:[]};
        if(fn.name==='plainEditor') return !(created && (scenario==='agent' || agentPanel || agentPressed));
        return fn(arg);
    },
    goto:async targetUrl=>{
        assert(created && !reloaded && targetUrl===host+'/project/newproject');
        reloaded=true;
        if(scenario==='reload-fail') throw Error('reload failed');
        location=new URL(targetUrl);
        if(scenario!=='stale-origin') currentOrigin=245;
        if(scenario==='agent-panel') { agentPanel=true; agentPressed=true; }
    },
    click:async selector=>{
        if(selector==='button[aria-label="首页"]') {
            files.writeFileSync(localWork+'/left-original','1',{flag:'wx'});
            location=new URL(host+'/');
        } else if(selector.includes('walkthrough-action')) {
            assert(walkthrough);
            walkthrough=false;
        } else if(selector.includes('home-tab-pill')) {
            assert(!walkthrough);
            projects=true;
        } else if(selector==='button.projects-grid-new-project-button') {
            assert(projects && !created && files.existsSync(localWork+'/create.once'));
            created=true;
            if(scenario==='lost') throw Error('missing click reply');
            location=new URL(scenario==='same'?originalURL:host+'/project/newproject');
            if (scenario==='edited') files.writeFileSync(sample+'/profile.json',JSON.stringify({...owner,updated:true}));
        } else if(selector==='flow-agent-panel button[aria-label="关闭"]') {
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
if (scenario==='old') card.innerText='warning\n失败\n操作频繁';
