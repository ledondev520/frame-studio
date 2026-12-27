// Independent restart maintenance. Open only the two known galleries on
// newly restored, empty, agent-owned spaces. No project creation or submission.
async function restoreSpaces(root, marker, session) {
    const fs=await import('node:fs/promises');
    const {createHash}=await import('node:crypto');
    const {galleryState,renderSignal}=(await import(root+'/feimu_gallery.js')).default;
    const read=async file=>fs.readFile(root+'/'+file,'utf8');
    const source=await read('profile.json');
    const profile=JSON.parse(source);
    const names=['feimu-flow-A','feimu-flow-B'];
    const created=[];
    const send=answer=>console.log(marker+JSON.stringify(answer));
    async function check(lane) {
        const original=await read('profile.json');
        ensure(createHash('sha256').update(original).digest('hex')===session.binding &&
            original===source && Date.now()/1000-session.started<=1000,'binding');
        const stamp=JSON.parse(await read('spaces-'+session.started+'.once'));
        ensure(['pid','started','binding'].every(k=>stamp[k]===session[k]),'receipt');
        await fs.access(root+'/spaces.enabled');
        for (const n of [1,2]) {
            const worker=JSON.parse(await read('worker-'+n+'.json'));
            const ready=n<lane && worker.state==='ready' && worker.page==='ok';
            ensure(worker.lane===n && (ready ||
                (worker.state==='page-offline' && worker.page==='page-missing')),'busy');
        }
        const spaces=await listTaskSpaces();
        for (const [i,name] of names.entries()) {
            const hits=spaces.filter(s=>s.name===name);
            if (!created[i]) ensure(hits.length===0,'exists');
            else ensure(hits.length===1 && hits[0].ownership==='agent' &&
                hits[0].profileId===profile.profileId && Number.isInteger(Number(hits[0].id)) &&
                Number(hits[0].id)===Number(created[i].spaceId),'binding');
        }
    }
    try {
        ensure(profile.profileId && profile.account && names.every((_,i)=>binding(profile,i+1).label==='p1'),'binding');
        for (const [i,name] of names.entries()) {
            const lane=i+1, entry=binding(profile,lane);
            await check(lane);
            const task=await createTaskSpace(name,{profileId:profile.profileId});
            created.push(task);
            await check(lane);
            const tabs=await task.tabs();
            ensure(tabs.length===1 && tabs[0].active && tabs[0].label===entry.label &&
                tabs[0].openedBy==='agent','tab');
            const page=task.page(entry.label);
            ensure(['about:blank','chrome://newtab/','chrome://new-tab-page/',''].includes(await page.url()),'tab');
            const target=FLOW+'/project/'+entry.project;
            await page.goto(target,{timeout:30000});
            await page.waitForSelector(ACCOUNT,{timeout:12000});
            await page.waitForSelector(EDITOR,{timeout:10000});
            await laneTab(name,profile,lane);
            const sig=await page.evaluate(renderSignal,{accountSelector:ACCOUNT});
            ensure(!sig.issue && sig.accounts.length===1 &&
                sig.accounts[0].match(/\(([^()\s]+@gmail\.com)\)/i)?.[1]===profile.account+'@gmail.com','auth');
            ensure(await page.url()===target && await page.evaluate(plainEditor),'page-held');
            await settleGallery(()=>page.evaluate(galleryState),view=>{
                ensure(!view.loading,'no-match');
                checkIdle(view);
            });
            await laneTab(name,profile,lane);
        }
        send({ready:true});
    } catch (error) {
        send({ready:false,error:error.flowReason || 'unconfirmed'});
    }
}
