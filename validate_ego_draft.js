// Isolated original tab. Execute the real DOM readers and forbid all actions
// except clearing this one composer. No browser, account, uploads or generation.
const files=await import('node:fs');
const assert=(await import('node:assert/strict')).default;
const [local,scenario]=process.argv.slice(2);
const json=s=>JSON.parse(files.readFileSync(local+'/'+s));
const desk=files.existsSync(local+'/draft-1.json')?1:2;
const testLane=desk;
const name='feimu-flow-'+'AB'[desk-1];
const tag='draft-'+desk+'.json', record=json(tag);
const dir=local+'/work/'+record.ticket;
const original=json('profile.json'), entry=original.projects[desk];
const uri='https://flow.google.com/project/'+(scenario==='other-project'?'different':entry.project);
globalThis.location=new URL(uri);
globalThis.performance={timeOrigin:scenario==='origin'?777:145};
let lines=scenario==='edited'?['a boat','at dawn']:['a boat','at dusk'];
let cleared=false;
const item={getClientRects:()=>[{}],closest:()=>null,getAttribute:()=>null};
const clearButton={...item,disabled:false};
const textbox={...item,closest:()=>({contains:node=>node===clearButton}),
    get childNodes(){return lines.map(textContent=>({tagName:'P',children:[],textContent}))},
    get innerText(){
        if(cleared) return '';
        return lines.join(scenario==='single'?'\n':scenario==='blank-line'?'\n\n\n':'\n\n');
    }};
const clearSelector='flow-prompt-box button[aria-label="清除提示"]';
globalThis.document={querySelectorAll:s=>{
    if(s.includes('SignOutOptions')) return [{getAttribute:()=>scenario==='wrong-account'?'': '('+original.account+'@gmail.com)'}];
    if(s.includes('recaptcha') && scenario==='auth') return [item];
    if(s.includes('[role=alert]') && scenario==='banner') return [{...item,innerText:'限制使用'}];
    if(s.includes('flow-pending-tile') && scenario==='busy') return [item];
    if(s==='div.ProseMirror[role="textbox"]') return [textbox];
    if(s===clearSelector && !cleared) return [clearButton];
    if(s.startsWith('flow-agent-mode-switch')) return [{...item,getAttribute:()=>'false'}];
    if(s==='button.filter-segment[aria-pressed="true"]') return [{...item,getAttribute:()=>'所有媒体'}];
    if(s.includes('flow-prompt-box img[alt="素材图片"]') && scenario==='attachment') return [item];
    if(s==='.frame-trigger img' && scenario==='frame') return [item];
    return [];
}};
let ownership=scenario==='takeover'?'user':'agent';
const listTaskSpaces=async()=>[{name,profileId:original.profileId,ownership}];
const pageDouble={
    spaceId:12,
    url:async()=>uri,
    evaluate:async(fn,arg)=>fn(arg),
    snapshot:async()=>{
        if (scenario==='changed-at-click') lines=['someone typed here'];
        if (scenario==='new-owner') ownership='user';
        if (scenario==='old-marker') files.writeFileSync(local+'/'+tag,JSON.stringify({...record,ticket:'b'.repeat(32)}));
        if (scenario==='other-task') files.writeFileSync(local+'/worker-'+desk+'.json',JSON.stringify({lane:desk,state:'working'}));
    },
    click:async selector=>{
        assert.equal(selector,clearSelector);
        files.appendFileSync(dir+'/ui-actions','clear');
        assert(files.existsSync(dir+'/clear-text.once'));
        assert(!cleared);
        if(scenario==='lost') throw Error('reply lost');
        cleared=true;
        lines=[];
    },
    waitForSelector:async(s,options)=>{assert.equal(s,clearSelector);assert.equal(options.state,'hidden');assert(cleared)}
};
const log=console.log;
console.log=line=>{
    if (line.startsWith('PROBE ')) {
        assert.equal(JSON.parse(line.slice(6)).ready,true);
        files.writeFileSync(dir+'/ready-after-clear','ok');
    } else log(line);
};
const useTaskSpace=async requested=>{
    assert.equal(requested,name);
    return {tabs:async()=>[{active:true,label:entry.label,openedBy:'agent',url:uri}],
        page:label=>{assert.equal(label,entry.label); return pageDouble}};
};
