// Appended only to an idle periodic refresh round. Reloads the already-bound
// project document to keep its reCAPTCHA Enterprise session fresh without
// creating projects, changing bindings, entering prompts or submitting work.
async function refreshProject(root, marker, lane) {
    const fs=await import('node:fs/promises');
    const read=async file=>JSON.parse(await fs.readFile(root+'/'+file,'utf8'));
    const {galleryState,renderSignal}=(await import(root+'/feimu_gallery.js')).default;
    const send=data=>console.log(marker+JSON.stringify(data));
    let step='check';
    try {
        const profile=await read('profile.json');
        const entry=binding(profile,lane);
        const name='feimu-flow-'+'AB'[lane-1];
        const expected=await read('project-'+lane+'.refresh');
        const path='/project/'+entry.project;
        ensure(expected.project===entry.project && expected.origin>0 && expected.until>Date.now()/1000,'binding');
        const verifyIdle=async()=>{
            const worker=await read('worker-'+lane+'.json');
            ensure(worker.lane===lane && worker.state==='page-offline' && worker.page==='cooldown','busy');
            const cur=await read('project-'+lane+'.refresh');
            ensure(cur.project===expected.project && cur.origin===expected.origin,'binding');
            const spaces=(await listTaskSpaces()).filter(s=>s.name===name);
            ensure(spaces.length===1 && spaces[0].profileId===profile.profileId &&
                spaces[0].ownership==='agent','ownership');
            const tabs=await (await useTaskSpace(name)).tabs();
            ensure(tabs.length===1 && tabs[0].active && tabs[0].label===entry.label &&
                tabs[0].openedBy==='agent','tab');
            const u=new URL(tabs[0].url);
            ensure(u.origin===FLOW && u.pathname===path,'route');
            return tabs[0];
        };
        await verifyIdle();
        const page=await laneTab(name,profile,lane);
        const checkSig=async()=>{
            const sig=await page.evaluate(renderSignal,{accountSelector:ACCOUNT});
            ensure(!sig.issue && sig.accounts.length===1 &&
                sig.accounts[0].match(/\(([^()\s]+@gmail\.com)\)/i)?.[1]===profile.account+'@gmail.com','notice');
            return sig;
        };
        await checkSig();
        const before=await page.evaluate(galleryState);
        ensure(before.origin===expected.origin && before.empty && !before.busy &&
            !before.pendingTiles && !before.assets.length && !before.frames.length &&
            await page.evaluate(plainEditor),'not-idle');
        step='reload';
        await page.goto(FLOW+path,{timeout:30000});
        const reloaded=await projectScreen(page);
        ensure(reloaded.project===entry.project,'route');
        if (reloaded.chat) {
            const link='a.library-nav-item[href="'+path+'"]';
            await page.waitForSelector(link,{timeout:12000});
            await page.snapshot();
            await page.click(link);
            await page.waitForFunction(p=>location.pathname===p,path,{timeout:12000});
        }
        await page.waitForSelector(ACCOUNT,{timeout:12000});
        const closeAgent='flow-agent-panel button[aria-label="关闭"]';
        if (await page.evaluate(s=>[...document.querySelectorAll(s)].some(e=>e.getClientRects().length),closeAgent)) {
            await page.snapshot();
            await page.click(closeAgent);
            await page.waitForFunction(s=>![...document.querySelectorAll(s)].some(e=>e.getClientRects().length),
                closeAgent,{timeout:5000});
        }
        const agentSwitch='flow-agent-mode-switch button.switch[aria-label="Flow 智能体"]';
        if (await page.evaluate(s=>{
            const nodes=[...document.querySelectorAll(s)].filter(e=>e.getClientRects().length);
            return nodes.length===1 && nodes[0].getAttribute('aria-pressed')==='true';
        },agentSwitch)) {
            await page.snapshot();
            await page.click(agentSwitch);
            await page.waitForFunction(s=>{
                const nodes=[...document.querySelectorAll(s)].filter(e=>e.getClientRects().length);
                return nodes.length===1 && nodes[0].getAttribute('aria-pressed')==='false';
            },agentSwitch,{timeout:5000});
        }
        await page.waitForSelector(EDITOR,{timeout:15000});
        await page.snapshot();
        await verifyIdle();
        await checkSig();
        const after=await page.evaluate(galleryState);
        ensure(after.origin>before.origin && after.empty && !after.busy &&
            !after.pendingTiles && await page.evaluate(plainEditor),'verify');
        send({refreshed:true,project:entry.project,origin:after.origin});
    } catch (err) {
        send({refreshed:false,error:err.flowReason || step});
    }
}
