// This double permits one navigation to the previous entry and no editor action.
const files=await import('node:fs');
const assert=(await import('node:assert/strict')).default;
const [local,scenario]=process.argv.slice(2);
const profile=JSON.parse(files.readFileSync(local+'/profile.json'));
const parent='https://flow.google.com/project/project-B';
let url=parent+'/edit/'+(scenario==='other'?'unrelated':'original-view');
const page={
    spaceId:28, url:async()=>url, snapshot:async()=>{},
    evaluate:async fn=>{
        if (fn.name==='renderSignal') return {
            issue:scenario==='verify'?'auth':null, origin:scenario==='origin'?100:42,
            accounts:['('+(scenario==='account'?'other':profile.account)+'@gmail.com)']};
        assert.equal(fn.name,'detailState');
        return {idle:!['draft','pending'].includes(scenario),assets:[scenario==='asset'?'wrong':'ref1']};
    },
    cdp:async (method,opts)=>{
        if (method==='Page.getNavigationHistory')
            return {entries:[{url:scenario==='history'?parent+'-other':parent,id:123}],currentIndex:1};
        assert.equal(method,'Page.navigateToHistoryEntry');
        assert.equal(opts.entryId,123);
        files.appendFileSync(local+'/actions','back');
        url=parent;
    },
    waitForFunction:async (fn,value)=>assert.equal(value,url)
};
const space={name:'feimu-flow-B',profileId:profile.profileId,ownership:scenario==='owner'?'user':'agent',
    tabs:async()=>[{label:scenario==='tab'?'p3':'p2',active:true,url,openedBy:'agent'}],
    page:label=>{assert.equal(label,'p2');return page}};
const listTaskSpaces=async()=>[space];
const useTaskSpace=async name=>{assert.equal(name,space.name);return space};
