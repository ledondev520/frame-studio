// Appended only to a maintenance round. No prompt entry, grant, generation,
// retry, deletion, tab creation or account changes are available in this path.
async function changeProject(folder, marker, lane) {
    const fs=await import('node:fs/promises');
    const base=folder+'/../../';
    const read=async path=>JSON.parse(await fs.readFile(path,'utf8'));
    const {galleryState,renderSignal}=(await import(base+'feimu_gallery.js')).default;
    const original=await fs.readFile(folder+'/project.before','utf8');
    const profile=JSON.parse(original), entry=binding(profile,lane);
    const task=await read(folder+'/task.json'), ready=await read(folder+'/ready.json');
    const name='feimu-flow-'+'AB'[lane-1];
    const pending=base+'project-'+lane+'.pending';
    const evidence=await read(pending);
    const send=data=>console.log(marker+JSON.stringify(data));
    let step='original';
    try {
        ensure(task.ticket===evidence.ticket && task.lane===lane && task.account===profile.account &&
            task.mode==='submit' && task.reason==='parallel' && task.kind==='video' && task.prompt?.trim() &&
            ready.project===entry.project && ready.space===name && entry.project===evidence.project,'binding');
        const page=await laneTab(name,profile,lane);
        const ownership=async path=>{
            const worker=await read(base+'worker-'+lane+'.json');
            ensure(worker.lane===lane && worker.state==='page-offline' &&
                (await read(pending)).ticket===task.ticket &&
                await fs.readFile(base+'profile.json','utf8')===original,'busy');
            const spaces=(await listTaskSpaces()).filter(s=>s.name===name);
            ensure(spaces.length===1 && spaces[0].profileId===profile.profileId &&
                spaces[0].ownership==='agent','ownership');
            const tabs=await (await useTaskSpace(name)).tabs();
            ensure(tabs.length===1 && tabs[0].active && tabs[0].label===entry.label &&
                tabs[0].openedBy==='agent' && tabs[0].url===await page.url() &&
                page.spaceId===evidence.spaceId,'tab');
            const u=new URL(tabs[0].url);
            ensure(u.origin===FLOW && u.pathname===path,'route');
            const sig=await page.evaluate(renderSignal,{accountSelector:ACCOUNT,activityPrompt:task.prompt});
            ensure(!sig.issue && sig.accounts.length===1 &&
                sig.accounts[0].match(/\(([^()\s]+@gmail\.com)\)/i)?.[1]===profile.account+'@gmail.com','notice');
            return sig;
        };
        const control=async (path,selector,word='')=>{
            await page.snapshot();
            await ownership(path);
            const ok=await page.evaluate(({selector,word})=>{
                const visible=s=>[...document.querySelectorAll(s)].filter(e=>e.getClientRects().length);
                const nodes=visible(selector).filter(e=>!word || e.innerText.trim().includes(word));
                const dialogs=visible('[role=dialog],[role=alertdialog],dialog[open]');
                return nodes.length===1 && !nodes[0].disabled && nodes[0].getAttribute('aria-disabled')!=='true' &&
                    (!nodes[0].target || nodes[0].target==='_self') &&
                    (word==='Skip' ? dialogs.length===1 && dialogs[0].contains(nodes[0]) &&
                        nodes[0].innerText.trim()==='Skip' : !dialogs.length) &&
                    !visible('flow-pending-tile,input[type=password],flow-question-card').length;
            },{selector,word});
            ensure(ok,'control');
        };
        const previous='/project/'+entry.project;
        const home='button[aria-label="首页"]';
        await control(previous,home);
        const sig=await ownership(previous);
        const before=await page.evaluate(galleryState);
        ensure(sig.activity && before.origin===evidence.origin && before.top && before.all &&
            (await page.evaluate(plainEditor)) && checkIdle(before).every(id=>ready.known.includes(id)),'original');
        step='home';
        await page.click(home);
        await page.waitForFunction(()=>location.pathname==='/' && document.querySelector(
            'button.home-tab-pill,button.projects-grid-new-project-button,button.walkthrough-action-button'),
            undefined,{timeout:15000});
        await page.waitForSelector(ACCOUNT,{timeout:10000});
        await page.snapshot();
        const skip='[role="dialog"] button.walkthrough-action-button';
        if (await page.evaluate(s=>[...document.querySelectorAll(s)].some(e=>e.getClientRects().length),skip)) {
            await control('/',skip,'Skip');
            await page.click('loc=css:'+skip+':has-text("Skip")');
            await page.waitForSelector('[role=dialog]',{state:'hidden',timeout:5000});
        }
        if (!await page.evaluate(s=>[...document.querySelectorAll(s)].some(e=>e.getClientRects().length),CREATE_PROJECT)) {
            await page.waitForSelector('button.home-tab-pill',{timeout:10000});
            await control('/','button.home-tab-pill','项目');
            await page.click('loc=css:button.home-tab-pill:has-text("项目")');
        }
        await page.waitForSelector(CREATE_PROJECT,{timeout:15000});
        await control('/',CREATE_PROJECT);
        step='create';
        await fs.writeFile(folder+'/create.once',String(Date.now()),{flag:'wx',mode:0o600});
        await page.click(CREATE_PROJECT);
        const {project,chat}=await projectScreen(page);
        ensure(!Object.values(profile.projects).some(item=>item.project===project),'same-project');
        const path='/project/'+project;
        const leaveChat=async()=>{
            const link='a.library-nav-item[href="'+path+'"]';
            await page.waitForSelector(link,{timeout:12000});
            await control(path+'/chat/new',link);
            ensure(await page.evaluate(s=>document.querySelector(s).href===location.origin+
                document.querySelector(s).getAttribute('href'),link),'route');
            await page.click(link);
            await page.waitForFunction(p=>location.pathname===p,path,{timeout:12000});
        };
        step='verify';
        if (chat) await leaveChat();
        await page.waitForSelector(EDITOR,{timeout:15000});
        await page.waitForSelector(ACCOUNT,{timeout:12000});
        await ownership(path);
        // SPA routing reuses the old document and its reCAPTCHA Enterprise session.
        // Force one clean document load on the new empty project before reopening intake.
        step='reload';
        await page.goto(FLOW+path,{timeout:30000});
        const reloaded=await projectScreen(page);
        ensure(reloaded.project===project,'same-project');
        if (reloaded.chat) await leaveChat();
        await page.waitForSelector(ACCOUNT,{timeout:12000});
        await page.waitForSelector('.empty-project-message .empty-project-text',{timeout:12000});
        const closeAgent='flow-agent-panel button[aria-label="关闭"]';
        if (await page.evaluate(s=>[...document.querySelectorAll(s)].some(e=>e.getClientRects().length),closeAgent)) {
            await control(path,closeAgent);
            await page.click(closeAgent);
            await page.waitForFunction(s=>![...document.querySelectorAll(s)].some(e=>e.getClientRects().length),
                closeAgent,{timeout:5000});
        }
        const agentSwitch='flow-agent-mode-switch button.switch[aria-label="Flow 智能体"]';
        if (await page.evaluate(s=>{
            const nodes=[...document.querySelectorAll(s)].filter(e=>e.getClientRects().length);
            return nodes.length===1 && nodes[0].getAttribute('aria-pressed')==='true';
        },agentSwitch)) {
            await control(path,agentSwitch);
            await page.click(agentSwitch);
            await page.waitForFunction(s=>{
                const nodes=[...document.querySelectorAll(s)].filter(e=>e.getClientRects().length);
                return nodes.length===1 && nodes[0].getAttribute('aria-pressed')==='false';
            },agentSwitch,{timeout:5000});
        }
        await page.waitForSelector(EDITOR,{timeout:15000});
        await page.snapshot();
        const view=await page.evaluate(galleryState);
        ensure(view.origin>before.origin && !checkIdle(view).length && view.top && view.all && !view.text &&
            !view.assets.length && !view.frames.length && !view.pendingTiles && await page.evaluate(plainEditor) &&
            !(await ownership(path)).failures.length,'not-empty');
        send({verified:true,project,label:entry.label});
    } catch {
        send({error:step});
    }
}
