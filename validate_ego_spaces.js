// Offline Ego double: no network, no user page and no generation controls.
const files=await import('node:fs');
const assert=(await import('node:assert/strict')).default;
const [local,scenario]=process.argv.slice(2);
const owner=JSON.parse(files.readFileSync(local+'/profile.json'));
const projects=owner.projects;
const record=action=>files.appendFileSync(local+'/actions',action+'\n');
const spaces=[];
if (scenario==='existing') spaces.push({name:'feimu-flow-B',ownership:'user'});
const listTaskSpaces=async()=>spaces;
const useTaskSpace=async name=>spaces.find(s=>s.name===name);
const createTaskSpace=async(name,options)=>{
    assert.equal(options.profileId,owner.profileId);
    assert(!spaces.some(s=>s.name===name));
    const lane=spaces.length+1;
    assert.equal(name,'feimu-flow-'+'AB'[lane-1]);
    assert(files.readdirSync(local).some(n=>/^spaces-\d+\.once$/.test(n)));
    record('space'+lane);
    if (scenario==='lost') throw Error('interrupted creation');
    let url=scenario==='unexpected'?'https://example.invalid/':'about:blank';
    const page={
        spaceId:lane+10, url:async()=>url,
        goto:async to=>{
            assert.equal(to,'https://flow.google.com/project/'+projects[lane].project);
            record('original'+lane);
            url=to;
            if (scenario==='moved') url='https://flow.google.com/project/otherproject';
            if (scenario==='changed') files.writeFileSync(local+'/profile.json',JSON.stringify({...owner,changed:true}));
        },
        waitForSelector:async()=>{},
        evaluate:async (fn,arg)=>{
            if (fn.name==='plainEditor') return scenario!=='agent';
            if (fn.name==='renderSignal') {
                assert(arg.accountSelector);
                const id=scenario==='account'?'another':owner.account;
                return {accounts:['('+id+'@gmail.com)'],issue:scenario==='verify'?'auth':null};
            }
            assert.equal(fn.name,'galleryState');
            return {empty:scenario!=='draft',busy:scenario==='busy',cards:[]};
        }
    };
    const task={name,id:page.spaceId,spaceId:page.spaceId,ownership:scenario==='takeover'?'user':'agent',
        profileId:scenario==='profile'?'another':owner.profileId,
        tabs:async()=>[{active:true,label:'p1',openedBy:scenario==='user'?'unknown':'agent',url}],
        page:label=>{assert.equal(label,'p1');return page}};
    spaces.push(task);
    return task;
};
