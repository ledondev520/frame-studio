// Ego Lite Node round. Only the dedicated operator runs this script.
// Never evaluate the prompt, interpolate it into selectors or press Enter.
const FLOW = 'https://flow.google.com';
const TILE = 'img[alt="显示用户图片的图块"]';
const VIDEO_THUMB = 'flow-video-tile img.thumbnail[alt="生成的视频缩略图"]';
const VIDEO_PLAYER = 'flow-video-tile video[aria-label="生成的视频"]:not([hidden])';
const ACCOUNT = 'a[href*="SignOutOptions"]';
const CREATE_PROJECT = 'button.projects-grid-new-project-button';
const EDITOR = 'div.ProseMirror[role="textbox"]';
const TRIGGER = 'button[aria-label="设置触发器"]';
const PANEL = 'flow-prompt-box-settings.settings-content-overlay';
const GENERATE = 'button[aria-label="开始生成"]';
const COMMAND = { i2i:'image', t2v:'video', r2v:'video', i2v:'animate' };
const CHIP = { image:'图片', video:'视频', animate:'生成动画' };
const MODEL = { 'nano2.1':'Nano Banana 2.1', nano2:'Nano Banana 2.1',
    'nano-pro':'Nano Banana Pro', 'omni-1.2-flash':'Omni 1.2 Flash' };

function ensure(ok, code) {
    if (!ok) throw Object.assign(new Error(code), {flowReason:code});
}

function projectPath(raw, detail = false) {
    const url = new URL(raw);
    ensure(url.origin === FLOW, 'auth');
    const match = url.pathname.match(/^\/project\/([a-zA-Z0-9_-]{8,160})(?:\/edit\/([a-zA-Z0-9_-]{8,160})|\/chat\/new)?$/);
    ensure(match && Boolean(match[2]) === detail, 'project');
    return { project:match[1], source:match[2] };
}

function readCost(raw, t) {
    const m = raw.trim().match(/^生成将消耗\s*(\d+)\s*个点数$/);
    ensure(m && Number.isSafeInteger(+m[1]) && +m[1] <= t.cap &&
        (t.kind === 'video' ? t.cap > 0 : +m[1] === 0), 'quote');
    return +m[1];
}

function cleanModel(s) {
    return s.replace(/^[^a-zA-Z0-9]+/u, '').replace(/\s*arrow_drop_down$/, '').trim();
}

function verifyVideo(info,t) {
    const labels = info.labels.map(s => s.trim());
    ensure(info.prompt.trim()===t.prompt.trim() && labels.includes(MODEL[t.model]) &&
        labels.includes(t.aspect) && labels.includes(t.seconds+' 秒') &&
        labels.includes('分辨率：'+t.resolution), 'no-match');
}

function checkSettings(settings, t) {
    ensure(cleanModel(settings.model) === MODEL[t.model] && settings.count === 'x1', 'model');
    ensure(settings.aspect === t.aspect, 'aspect');
    if (t.kind === 'video') {
        ensure(settings.resolution === t.resolution && settings.seconds === t.seconds, 'video-settings');
    }
    return readCost(settings.cost, t);
}

// The settings overlay can appear before its selected values. Empty fields
// are not evidence that the operator needs to change any of them.
function imageSettingsReady(panel) {
    const root = document.querySelector(panel);
    if (!root) return false;
    const model = root.querySelector('button[aria-label="选择模型系列"]')?.textContent;
    const aspect = root.querySelector('button[aria-label^="宽高比："]')?.getAttribute('aria-label');
    const count = root.querySelector('flow-toggles[aria-label="输出数量"] [role=radio][aria-checked=true]');
    return /[a-zA-Z0-9]/.test((model || '').replace(/arrow_drop_down/g,'')) &&
        /^宽高比：\s*\d+:\d+\s*$/.test(aspect || '') && !!count?.textContent.trim();
}

function verifyEditor(state, t) {
    ensure(state.chip === CHIP[COMMAND[t.method]] && state.active, 'editor');
    ensure(state.prompt === t.prompt, 'prompt');
    ensure(state.assets.length === t.inputs.length && state.tiles.length === t.inputs.length &&
        state.assets.every(src => src && state.tiles.includes(src)) &&
        new Set(state.assets).size === t.inputs.length, 'input');
    const aspect = t.aspect === '1:1' ? 'square' : t.aspect.replace(':','_');
    const duration = t.kind === 'image' ? '' : t.seconds+'秒';
    ensure(cleanModel(state.summary).replace(/\s/g,'') ===
        (MODEL[t.model]+'crop_'+aspect+duration+'x1').replace(/\s/g,''), 'model');
}

// A lane owns one long-lived home tab. A project, its inputs and its click
// authorization belong to just one ticket, even when the tab is reused.
async function laneTab(name, profile, allowCreate) {
    const matches = (await listTaskSpaces()).filter(s => s.name === name);
    ensure(matches.length <= 1 && (!matches.length || matches[0].ownership === 'agent'), 'page-held');
    const created = !matches.length;
    ensure(!created || allowCreate, 'page-missing');
    const task = created ? await createTaskSpace(name, {profileId:profile.profileId}) :
        await useTaskSpace(name);
    const tabs = await task.tabs();
    ensure(tabs.length === 1 && tabs[0].label === 'p1' && tabs[0].openedBy === 'agent', 'page-held');
    const page = task.page('p1');
    if (created) await page.goto(FLOW+'/');
    return {page,created};
}

async function returnToHome(page, project) {
    // Prefer the Flow app's existing home history entry. If the app replaced
    // it, navigate the same tab. Never follow arbitrary history destinations.
    const here = await page.url();
    ensure(projectPath(here,true).project === project, 'project');
    const {entries,currentIndex} = await page.cdp('Page.getNavigationHistory');
    const home = entries.slice(0,currentIndex).reverse().find(e => e.url === FLOW+'/');
    ensure(await page.url() === here, 'page-held');
    if (home) {
        await page.cdp('Page.navigateToHistoryEntry', {entryId:home.id});
        await page.waitForFunction(origin => location.origin === origin && location.pathname === '/',
            FLOW, {timeout:10000});
    } else {
        await page.goto(FLOW+'/');
    }
}

// Flow can switch to /chat/new without a document navigation. Wait for the
// routed screen itself, not a load event. Never click New a second time.
async function projectScreen(page) {
    await page.waitForFunction(origin => {
        if (location.origin !== origin) return true;
        const path = location.pathname;
        if (!/^\/project\/[a-zA-Z0-9_-]{8,160}(?:\/chat\/new)?$/.test(path)) return false;
        return path.endsWith('/chat/new') ? !!document.querySelector('.agent-chat-page, .chat-prompt-dock')
            : !!document.querySelector('.empty-project-message .empty-project-text');
    }, FLOW, {timeout:30000});
    const href = await page.evaluate(() => location.href);
    const {project} = projectPath(href);
    return {project,chat:new URL(href).pathname.endsWith('/chat/new')};
}

// Runs in the page. A visible Flow error can request a review, never confirm
// a failed generation, authorize a retry or act on text from the prompt.
function renderSignal({tile,num,video,thumb,player}) {
    const alerts = [...document.querySelectorAll('[role=alert], [role=alertdialog], [role=dialog], [role=status], mat-snack-bar-container')];
    if (alerts.some(el => el.getClientRects().length &&
        /异常活动|无法生成|验证身份|操作频繁|点数不足|生成失败|出了点问题[，,]\s*请重试|unusual activity|try again later/i.test(el.innerText))) return 'notice';
    if (video) {
        if ([...document.querySelectorAll(thumb)].some(i => i.complete && i.naturalWidth) ||
            [...document.querySelectorAll(player)].some(v => v.readyState>=2 && v.videoWidth>0)) return 'ready';
    } else {
        const tiles = [...document.querySelectorAll(tile)];
        if (tiles.length>num && tiles.every(i => i.complete && i.naturalWidth)) return 'ready';
    }
    // The media tab shows a summary, not the error card in the chat view.
    // Inspect the icon and its reply in the same row without opening chat.
    const failed = el => !!el && /^出了点问题[，,]\s*请重试[。.]?$/.test(el.innerText.trim());
    for (const row of document.querySelectorAll('flow-agent-response-header .header-row')) {
        const icon = row.querySelector('mat-icon.error-icon');
        if (icon?.getClientRects().length && icon.textContent.trim() === 'report' &&
            failed(row.querySelector('.reply[aria-live="polite"] flow-markdown-content'))) return 'render-error';
    }
    const errors = document.querySelectorAll('.error-header flow-markdown-content.error-text');
    return [...errors].some(el => el.getClientRects().length && failed(el)) ? 'render-error' : false;
}

async function runFlow(folder, phase, marker, warmLane, confirmedProject) {
    const fs = await import('node:fs/promises');
    const read = async name => JSON.parse(await fs.readFile(folder+'/'+name, 'utf8'));
    const send = result => console.log(marker+JSON.stringify(result));
    const warm = phase === 'warm';
    const profile = await read(warm ? '../profile.json' : '../../profile.json');
    const t = warm ? {account:profile.account,expires:Date.now()/1000+40} : await read('task.json');
    // Rounds read this file independently. A ticket prepared before a hot
    // upgrade must finish in its original temporary space, never in A or B.
    const ready = phase === 'submit' || phase === 'close' ? await read('ready.json') : null;
    const resident = warm || (t.reason === 'parallel' && (!ready || ready.space !== undefined));
    const lane = resident ? (warm ? warmLane : t.lane) : null;
    ensure(!resident || lane === 1 || lane === 2, 'lane');
    const space = lane ? 'feimu-flow-'+(lane===1?'A':'B') : 'feimu-'+t.ticket.slice(0,12);
    let stage = 'profile', page;
    const before = Date.now();
    const valid = (reserve = 0) => ensure(Date.now()/1000 + reserve < t.expires, 'expired');
    const wait = async (selector, timeout = 12000) => {
        await page.waitForSelector(selector, {timeout});
        await page.snapshot();
    };
    const click = async selector => {
        valid();
        ensure(new URL(await page.url()).origin === FLOW, 'auth');
        await page.click(selector);
    };
    const hidden = selector => page.waitForSelector(selector, {state:'hidden', timeout:5000});
    const guard = async (project, leavingDetail=false) => {
        valid();
        const url = new URL(await page.url());
        ensure(url.origin === FLOW, 'auth');
        if (project) ensure(url.pathname === '/project/'+project, 'project');
        const state = await page.evaluate(selector => ({
            accounts:[...document.querySelectorAll(selector)].map(a => a.getAttribute('aria-label') || ''),
            notices:[...document.querySelectorAll('[role=alert], [role=alertdialog], [role=dialog], [role=status], mat-snack-bar-container')]
                .filter(el => el.getClientRects().length).map(el => el.innerText).join(' '),
            blocked:!!document.querySelector('iframe[src*="recaptcha"][title*="challenge"]')
        }), ACCOUNT);
        ensure(!state.blocked && !/验证身份|重新登录|人机验证|verify you are human|sign in again/i.test(state.notices),'auth');
        ensure(!/异常活动|暂时无法|操作频繁|限制使用|点数不足|unusual activity|rate limit|try again later/i.test(state.notices),'restricted');
        // The full-screen result viewer can hide the account menu. Only the
        // return trip after a confirmed delivery may leave this view.
        if (leavingDetail && !state.accounts.length) return;
        const email = state.accounts[0]?.match(/\(([^()\s]+@gmail\.com)\)/i)?.[1];
        ensure(state.accounts.length === 1 && email === t.account+'@gmail.com', 'auth');
        return email.split('@')[0];
    };

    async function checkHome() {
        const url = new URL(await page.url());
        ensure(url.origin === FLOW, 'auth');
        ensure(url.pathname === '/', 'page-held');
        await wait(CREATE_PROJECT,20000);
        await wait(ACCOUNT);
        await guard();
        ensure(new URL(await page.url()).pathname === '/', 'page-held');
    }

    async function openHome(profile) {
        stage = 'home';
        let created = true;
        if (lane) {
            ({page,created} = await laneTab(space,profile,true));
        } else {
            const task = await createTaskSpace(space, {profileId:profile.profileId});
            page = task.page('p1');
            await page.goto(FLOW+'/');
        }
        await checkHome();
        return created;
    }

    async function openProject(profile) {
        const continuing = phase==='resume-project';
        let original;
        if (continuing) {
            stage = 'resume-project';
            original = await read('resume-project.json');
            ensure(lane && original.space===space && original.ticket===t.ticket,'page-held');
            page = (await laneTab(space,profile,false)).page;
            await guard();
            ensure(projectPath(await page.url()).project===original.project,'project');
        } else {
            if (lane) {
                await fs.writeFile(folder+'/page.json',JSON.stringify({space}),{flag:'wx',mode:0o600});
            }
            await openHome(profile);
            stage = 'project';
            await click(CREATE_PROJECT);
        }
        const {project,chat} = await projectScreen(page);
        if (continuing) ensure(project===original.project,'project');
        if (chat) {
            stage = 'project-link';
            const link = 'loc=href:/project/'+project;
            await wait(link);
            await click(link);
            await page.waitForFunction(id => location.pathname === '/project/'+id, project, {timeout:12000});
        }
        stage = 'empty-project';
        await wait('.empty-project-message .empty-project-text',20000);
        await wait(ACCOUNT);
        await guard(project);
        stage = 'command';
        await wait(EDITOR);
        await click(EDITOR);
        await page.keyboard.type('/');
        const command = 'loc=role:option[name*="/'+COMMAND[t.method]+'"]';
        await wait(command);
        await click(command);
        await wait('.direct-command-chip-label');
        return project;
    }

    async function readSettings() {
        return page.evaluate(panel => {
            const root = document.querySelector(panel);
            const selected = name => {
                const btn = root.querySelector('flow-toggles[aria-label="'+name+'"] [role=radio][aria-checked=true]');
                // Adjacent icon text can join the digits, e.g. crop_16_916:9.
                return (btn?.querySelector('.toggle-text') || btn)?.textContent.trim() || '';
            };
            const cost = root.querySelectorAll('flow-credit-cost-label.settings-credit-cost');
            return {
                model:root.querySelector('button[aria-label="选择模型系列"]')?.textContent.trim() || '',
                aspect:root.querySelector('button[aria-label^="宽高比："]')?.getAttribute('aria-label').slice(4).trim()
                    || selected('宽高比').match(/\d+:\d+/)?.[0],
                count:selected('输出数量'), resolution:selected('视频分辨率'),
                seconds:parseInt(root.querySelector('.duration-slider-value')?.textContent,10),
                cost:cost.length === 1 && cost[0].getClientRects().length ? cost[0].innerText : ''
            };
        }, PANEL);
    }

    async function configure() {
        if (t.kind === 'image') {
            await page.waitForFunction(imageSettingsReady,PANEL,{timeout:8000});
            await page.snapshot();
        }
        const current = await readSettings();
        if (cleanModel(current.model) !== MODEL[t.model]) {
            await click('button[aria-label="选择模型系列"]');
            await wait('.flow-model-picker-panel');
            await click('loc=role:menuitem[name*="'+MODEL[t.model]+'"]');
            await hidden('.flow-model-picker-panel');
            if (t.kind === 'image') await page.waitForFunction(imageSettingsReady,PANEL,{timeout:8000});
            await page.snapshot();
        }
        const model = await readSettings();
        if (model.count !== 'x1') await click('loc=role:radio[name="x1"]');
        if (t.kind === 'image') {
            if (model.aspect !== t.aspect) {
                await click('button[aria-label^="宽高比："]');
                await wait('button[role=menuitemradio]');
                await click('loc=role:menuitemradio[name*="'+t.aspect+' "]');
                await wait('button[aria-label="宽高比：'+t.aspect+'"]');
            }
        } else {
            if (model.aspect !== t.aspect) await click('loc=role:radio[name*="'+t.aspect+'"]');
            if (model.resolution !== t.resolution) await click('loc=role:radio[name="720p"]');
            const slider = 'input[type=range][aria-label="时长"]';
            if (model.seconds !== t.seconds) {
                await page.evaluate(s => document.querySelector(s).focus(),slider);
                for (let i=0; i<12; i++) {
                    const old = (await readSettings()).seconds;
                    if (old === t.seconds) break;
                    ensure(Number.isInteger(old), 'video-settings');
                    await page.keyboard.press(old < t.seconds ? 'ArrowRight' : 'ArrowLeft');
                    await page.waitForFunction(n => parseInt(document.querySelector('.duration-slider-value').textContent,10)!==n,
                        old,{timeout:1500});
                }
            }
        }
    }

    async function price(project, first) {
        stage = first ? 'settings' : 'confirm';
        await guard(project);
        await click(TRIGGER);
        await wait(PANEL);
        if (first) await configure();
        await wait(PANEL+' flow-credit-cost-label.settings-credit-cost a.credit-cost-link');
        const cost = checkSettings(await readSettings(), t);
        await page.keyboard.press('Escape');
        await hidden(PANEL);
        await page.snapshot();
        return cost;
    }

    async function attach(item,index,project) {
        stage = 'upload';
        await guard(project);
        ensure(item.name.match(/^input-\d+\.(png|jpe?g|webp)$/) &&
            (await fs.stat(folder+'/'+item.name)).size === item.size, 'input');
        const frame = item.role !== 'ref';
        const open = frame ? 'loc=role:button[name="'+(index ? '结束':'开始')+'"]' :
            'button[aria-label="在提示框中添加素材"]';
        await wait(open);
        await click(open);
        await wait('button.sidebar-upload-btn');
        const pending = page.waitForFileChooser({timeout:10000});
        await click('button.sidebar-upload-btn');
        await (await pending).setFiles(folder+'/'+item.name);
        stage = 'bind';
        await page.waitForFunction(name => {
            const options = [...document.querySelectorAll('[role=option]')];
            return options.some(o => o.innerText.includes(name)) &&
                !document.querySelector('[aria-label="正在加载预览"]') &&
                !options.some(o => o.innerText.includes('正在上传'));
        },item.name,{timeout:45000});
        const add = 'loc=role:button[name="添加到提示"]';
        await wait(add);
        await click(add);
        await hidden(add);
        stage = 'thumbnail';
        await page.waitForFunction(({num,tile,frame}) => {
            const ready = s => [...document.querySelectorAll(s)].filter(i => i.complete && i.naturalWidth).length;
            return ready(tile)===num && ready(frame?'.frame-trigger img':'img[alt="素材图片"]')===num;
        },{num:index+1,tile:TILE,frame},{timeout:25000});
        await page.snapshot();
    }

    async function editor(project) {
        stage = 'verify';
        const account = await guard(project);
        const state = await page.evaluate(({tile,editor,trigger,generate,frames}) => {
            const srcs = s => [...document.querySelectorAll(s)].map(i => i.complete && i.naturalWidth ? i.src : null);
            const btn = document.querySelector(generate);
            const tb = document.querySelector(editor);
            return {
                summary:document.querySelector(trigger)?.textContent.trim(),
                chip:document.querySelector('.direct-command-chip-label')?.textContent.trim(),
                active:document.querySelectorAll(generate).length===1 && !btn.disabled &&
                    btn.getAttribute('aria-disabled')!=='true' && !document.querySelector('.cdk-overlay-pane [role=dialog]'),
                prompt:tb.innerText.replace(/\r\n/g,'\n'),
                tiles:srcs(tile),assets:srcs(frames?'.frame-trigger img':'img[alt="素材图片"]')
            };
        },{tile:TILE,editor:EDITOR,trigger:TRIGGER,generate:GENERATE,frames:t.method==='i2v'});
        verifyEditor(state,t);
        return {account,tiles:state.tiles,assets:state.assets};
    }

    async function prepare(profile) {
        const project = await openProject(profile);
        const quote = await price(project,true);
        for (const [i,item] of t.inputs.entries()) await attach(item,i,project);
        stage = 'prompt';
        await guard(project);
        await click(EDITOR);
        await page.keyboard.insertText(t.prompt);
        await page.waitForFunction(s => document.querySelector(s)?.disabled===false,GENERATE,{timeout:8000});
        await page.snapshot();
        const confirm = await price(project,false);
        ensure(quote === confirm,'quote');
        const state = await editor(project);
        valid(90);
        await fs.writeFile(folder+'/ready.json',JSON.stringify({...state,space,project,quote,at:Date.now()}),{flag:'wx',mode:0o600});
        return {account:state.account,project,quote,confirm};
    }

    async function openVideo(project) {
        const card = 'flow-video-tile';
        const panel = 'flow-info-panel';
        ensure(await page.evaluate(s => document.querySelectorAll(s).length===1,card),'no-match');
        await page.hover(card);
        const details = card+' button.footer-left[aria-haspopup="true"]';
        await wait(details);
        await click(details);
        await wait(panel+' .metadata .metadata-row');
        stage = 'match';
        const info = await page.evaluate(s => {
            const panels = document.querySelectorAll(s);
            if (panels.length!==1) return {prompt:'',labels:[]};
            const p = panels[0];
            return {
                prompt:[...p.querySelectorAll('flow-expandable-prompt .prompt-text .text-part')]
                    .map(el => el.textContent).join(''),
                labels:[...p.querySelectorAll('.metadata-row, .metadata-row span')].map(el=>el.textContent)
            };
        },panel);
        verifyVideo(info,t);
        await page.keyboard.press('Escape');
        await hidden(panel);
        await page.snapshot();
        await guard(project);
        await click(card);
        await wait('button[aria-label="下载媒体内容"]');
    }

    async function collect(ready) {
        stage = 'render';
        const video = t.kind==='video';
        const limit = Math.min(video ? 420000 : 180000,t.expires*1000-Date.now()-45000);
        ensure(limit>0,'expired');
        const expected = {tile:TILE,num:t.inputs.length,video,thumb:VIDEO_THUMB,player:VIDEO_PLAYER};
        await page.waitForFunction(renderSignal, expected, {timeout:limit});
        await page.snapshot();
        await guard(ready.project);
        ensure(await page.evaluate(renderSignal, expected) === 'ready', 'render-error');
        stage = 'select';
        if (video) {
            // Flow creates a hidden video player on hover. The generated
            // thumbnail is the stable result marker, even in a background tab.
            await openVideo(ready.project);
        } else {
            const tiles = await page.evaluate(s => [...document.querySelectorAll(s)].map(i=>i.src),TILE);
            const fresh = tiles.filter(src => !ready.tiles.includes(src));
            ensure(fresh.length===1 && tiles.length===ready.tiles.length+1 &&
                ready.tiles.every(src=>tiles.includes(src)), 'no-match');
            await click('loc=css:'+TILE+' >> nth='+tiles.indexOf(fresh[0]));
        }
        if (!video) await verifyImage(ready.project);
        const {project,source} = projectPath(await page.url(),true);
        ensure(project===ready.project,'no-match');
        stage = 'download';
        const download = 'button[aria-label="下载媒体内容"]';
        await wait(download);
        const current = projectPath(await page.url(),true);
        ensure(current.source===source && current.project===project,'no-match');
        await click(download);
        const original = video ? 'loc=role:menuitem[name="720p 原始尺寸"]' :
            'loc=role:menuitem[name*="原始大小"]';
        await wait(original);
        const pending = page.waitForEvent('download',{timeout:45000});
        await click(original);
        const dl = await pending;
        const ext = dl.suggestedFilename().split('.').pop().toLowerCase().replace(/^jpeg$/,'jpg');
        ensure(video ? ext==='mp4' : ['jpg','png','webp'].includes(ext),'download');
        const file = 'result.'+ext;
        await dl.saveAs(folder+'/'+file);
        valid();
        return {account:ready.account,matched:true,project,source,file,elapsed:Date.now()-before};
    }

    async function verifyImage(project) {
        stage = 'detail';
        const info = 'button[aria-label="显示资源信息"]';
        await wait(info);
        ensure(projectPath(await page.url(),true).project===project,'no-match');
        await click(info);
        await page.waitForFunction(() => !!document.querySelector('[aria-label="素材资源信息"]'),
            undefined,{timeout:6000});
        await page.snapshot();
        stage = 'match';
        const matched = await page.evaluate(({prompt,model,aspect}) => {
            const info = document.querySelector('[aria-label="素材资源信息"]');
            const exact = [...info.querySelectorAll('*')].some(el =>
                el.textContent.trim()===prompt.trim() || el.innerText?.trim()===prompt.trim());
            const labels = info.innerText.split('\n').map(s => s.trim());
            return exact && labels.some(s=>s.endsWith(model)) && labels.includes(aspect);
        },{prompt:t.prompt,model:MODEL[t.model],aspect:t.aspect});
        ensure(matched,'no-match');
        await page.keyboard.press('Escape');
    }

    async function submit() {
        stage = 'resume';
        ensure(ready.space===undefined || ready.space===space,'page-held');
        page = lane ? (await laneTab(space,profile,false)).page : (await useTaskSpace(space)).page('p1');
        await page.snapshot();
        ensure(await price(ready.project,false)===ready.quote,'quote');
        const current = await editor(ready.project);
        ensure(JSON.stringify(current.assets)===JSON.stringify(ready.assets) &&
            JSON.stringify(current.tiles)===JSON.stringify(ready.tiles),'input');
        valid(45);
        ensure(Date.now()-ready.at < 45000,'expired');
        // An exclusive local mark supplements the server's consumed arm.
        // No catch block re-enters this branch, including a timeout in click.
        stage = 'click';
        await fs.writeFile(folder+'/click.once',String(Date.now()),{flag:'wx',mode:0o600});
        await click(GENERATE);
        return collect(ready);
    }

    try {
        if (warm) {
            ensure(profile.profileId && profile.account, 'profile');
            const created = await openHome(profile);
            return send({ready:true,created,timeOrigin:await page.evaluate(()=>performance.timeOrigin)});
        }
        if (phase==='park-empty') {
            stage = 'park-empty';
            ensure(lane && t.mode==='submit' && t.account===profile.account &&
                /^[a-zA-Z0-9_-]{8,160}$/.test(confirmedProject || '') &&
                (await read('page.json')).space===space,'page-held');
            page = (await laneTab(space,profile,false)).page;
            await page.snapshot();
            const here = await page.url();
            const path = new URL(here).pathname;
            ensure(path === '/project/'+confirmedProject ||
                path.match(/^\/project\/([a-zA-Z0-9_-]+)\/chat\/[a-zA-Z0-9_-]{8,160}$/)?.[1] === confirmedProject,'project');
            await guard();
            const home = 'a[aria-label="前往首页"]';
            const clear = await page.evaluate(({home,tile,inputs}) => {
                const links = document.querySelectorAll(home);
                const busy = '[role=progressbar],mat-spinner,mat-progress-bar,[aria-busy=true],'+
                    '[role=dialog],[role=alertdialog],input[type=password],flow-video-tile,button[aria-label="下载媒体内容"]';
                return links.length===1 && links[0].href===location.origin+'/' &&
                    !document.querySelector(busy) && document.querySelectorAll(tile).length<=inputs;
            },{home,tile:TILE,inputs:t.inputs.length});
            const worker = await read('../../worker-'+lane+'.json');
            ensure(clear && worker.lane===lane && worker.state==='ready' &&
                (await laneTab(space,profile,false)).created===false && await page.url()===here,'page-held');
            valid(12);
            await page.click(home);
            await page.waitForFunction(origin => location.origin===origin && location.pathname==='/',
                FLOW,{timeout:10000});
            await checkHome();
            return send({parked:true});
        }
        if (phase==='close') {
            if (lane) {
                stage = 'park';
                ensure(ready.space===space && ready.account===t.account && t.account===profile.account,'profile');
                const log = await fs.readFile(folder+'/fast.jsonl','utf8');
                ensure(JSON.parse(log.trim().split('\n').at(-1)).stage==='returned','receipt');
                page = (await laneTab(space,profile,false)).page;
                await guard(null,true);
                await returnToHome(page,ready.project);
                await checkHome();
                return send({parked:true});
            }
            await (await useTaskSpace(space)).finish({keep:[]});
            return send({closed:true});
        }
        ensure(t.mode==='submit' && ['driver','editor','pacing','parallel'].includes(t.reason) &&
            typeof t.prompt==='string' && t.prompt.trim() && t.method in COMMAND && MODEL[t.model] &&
            /^\d+:\d+$/.test(t.aspect) && t.account===profile.account && profile.profileId,'profile');
        valid();
        if (phase==='prepare' || phase==='resume-project') return send(await prepare(profile));
        ensure(phase==='submit','phase');
        return send(await submit());
    } catch (error) {
        let reason = error.flowReason || stage;
        if (page && !error.flowReason) {
            try {
                if (new URL(await page.url()).origin!==FLOW) reason = 'auth';
                else if (await page.evaluate(() => /异常活动|unusual activity|操作频繁|try again later/i.test(document.body.innerText))) reason = 'restricted';
            } catch { /* lost tab or operator control */ }
        }
        send({error:reason,stage});
    }
}
