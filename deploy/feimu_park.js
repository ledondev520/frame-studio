// Maintenance of a single completed download. No submit, account changes or new pages.
async function parkResult(folder, marker, lane) {
    const fs=await import('node:fs/promises');
    const root=folder+'/../../';
    const {renderSignal}=(await import(root+'feimu_gallery.js')).default;
    const read=async file=>JSON.parse(await fs.readFile(file,'utf8'));
    const name='feimu-flow-'+'AB'[lane-1];
    const reply=parked=>console.log(marker+JSON.stringify({parked}));
    try {
        const original=await fs.readFile(root+'profile.json','utf8');
        const profile=JSON.parse(original);
        const entry=binding(profile,lane);
        const result=await read(folder+'/result-source.json');
        const ready=await read(folder+'/ready.json');
        const task=await read(folder+'/task.json');
        const proof=await read(folder+'/download.json');
        ensure(task.lane===lane && task.ticket===proof.ticket && task.kind==='video' &&
            task.mode==='submit' && task.reason==='parallel' && task.account===profile.account &&
            ready.account===task.account && ready.space===name && ready.project===entry.project &&
            result.project===entry.project && proof.project===entry.project && proof.source===result.media &&
            !ready.known.includes(result.media) && result.source!==entry.project,'binding');
        const page=await laneTab(name,profile,lane,true);
        async function verify() {
            const worker=await read(root+'worker-'+lane+'.json');
            const draft=await read(root+'draft-'+lane+'.json');
            const files=await fs.readdir(root);
            ensure(worker.state==='page-offline' && worker.lane===lane &&
                ['unavailable','page-held'].includes(worker.page) && draft.ticket===task.ticket &&
                !['pending','review'].some(k=>files.includes('project-'+lane+'.'+k)) &&
                await fs.readFile(root+'profile.json','utf8')===original,'busy');
            const active=await laneTab(name,profile,lane,true);
            const current=projectPath(await active.url(),true);
            ensure(page.spaceId===active.spaceId && current.source===result.source &&
                current.project===entry.project,'page-held');
            const sig=await active.evaluate(renderSignal,{accountSelector:ACCOUNT});
            // The full-screen viewer sometimes hides the account header.
            ensure(!sig.issue && sig.origin===draft.origin && sig.origin>0 &&
                (!sig.accounts.length || (sig.accounts.length===1 &&
                    sig.accounts[0].includes('('+profile.account+'@gmail.com)'))),'account');
            const view=await active.evaluate(function detailState() {
                const visible=s=>[...document.querySelectorAll(s)].filter(e=>e.getClientRects().length);
                const busy=visible('flow-pending-tile,[role=dialog],[role=alertdialog],[role=menu],'+
                    '[role=progressbar],button[aria-label*="停止生成"],input[type=password],'+
                    '.direct-command-chip-label,[aria-busy=true],.ProseMirror [contenteditable=false]');
                const edit=visible('[contenteditable=true],textarea').some(e=>(e.value||e.innerText||'').trim());
                const assets=visible('.frame-trigger img,img[alt="素材图片"],button[aria-label="素材"] img');
                return {idle:!busy.length && !edit && visible('button[aria-label="下载媒体内容"]').length===1,
                    assets:assets.map(e=>e.complete && e.naturalWidth ? e.src : null)};
            });
            ensure(view.idle && view.assets.length<=ready.assets.length &&
                view.assets.every((src,i)=>src && assetKey(src)===assetKey(ready.assets[i])),'page-held');
        }
        await verify();
        await page.snapshot();
        const {entries,currentIndex}=await page.cdp('Page.getNavigationHistory');
        ensure(entries[currentIndex-1]?.url===FLOW+'/project/'+entry.project,'history');
        await verify();
        await fs.writeFile(folder+'/park-result.once',String(Date.now()),{mode:0o600,flag:'wx'});
        await returnToProject(page,entry.project,result.source);
        await laneTab(name,profile,lane);
        // The independent listener checks account and editor before reopening intake.
        return reply(true);
    } catch { return reply(false); }
}
