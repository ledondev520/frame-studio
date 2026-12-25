// Ego Lite Node round. Only the dedicated operator runs this script.
// Never evaluate the prompt, interpolate it into selectors or press Enter.
const FLOW = 'https://flow.google.com';
const TILE = 'img[alt="显示用户图片的图块"]';
const ASSET = 'img[alt="素材图片"],button[aria-label="素材"] img';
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
const MODEL = { nano3:'Nano Banana 3', 'omni-1.2-flash':'Omni 1.2 Flash' };

function ensure(ok, code, detail) {
    if (!ok) throw Object.assign(new Error(code), {flowReason:code,detail});
}

function projectPath(raw, detail = false) {
    const url = new URL(raw);
    ensure(url.origin === FLOW, 'auth');
    const match = url.pathname.match(/^\/project\/([a-zA-Z0-9_-]{8,160})(?:\/edit\/([a-zA-Z0-9_-]{8,160})|\/chat\/(?:new|[a-zA-Z0-9_-]{8,160}))?$/);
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

// The two resident projects use Flow's ordinary editor. Never infer that the
// agent is off just because a command chip disappeared, or toggle it on a job.
function plainEditor() {
    const visible=s=>[...document.querySelectorAll(s)].filter(b=>b.getClientRects().length);
    const buttons=visible('flow-agent-mode-switch button.switch[aria-label="Flow 智能体"]');
    return buttons.length===1 && buttons[0].getAttribute('aria-pressed')==='false' &&
        !visible('.direct-command-chip-label').length;
}

function plainModes(t) {
    return t.kind==='image' ? {'模式':'图片'} : {'模式':'视频','视频类型':t.method==='i2v'?'帧':'素材'};
}

async function selectPlainModes(page, click, t, first) {
    ensure(await page.evaluate(plainEditor),'page-held');
    for (const [group,value] of Object.entries(plainModes(t))) {
        const selector=PANEL+' flow-toggles[aria-label="'+group+'"] button[role=radio]';
        const selected=selector+'[aria-checked=true] .toggle-text';
        await page.waitForSelector(selected,{timeout:5000});
        const current=await page.evaluate(selected=>{
            const nodes=document.querySelectorAll(selected);
            return nodes.length===1 && nodes[0].textContent.trim();
        },selected);
        if (current===value) continue;
        ensure((group==='模式'?['图片','视频']:['帧','素材']).includes(current),'model');
        ensure(first,'model');
        await page.snapshot();
        await click('loc=css:'+selector+':has-text("'+value+'")');
        await page.waitForFunction(({selected,value})=>
            document.querySelector(selected)?.textContent.trim()===value,{selected,value},{timeout:5000});
        await page.snapshot();
    }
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

function imageRatioOption(aspect) {
    ensure(/^\d+:\d+$/.test(aspect),'aspect');
    // Match the ratio independently of the localised description below it.
    return 'loc=css:button[role="menuitemradio"]:has-text("'+aspect+'")';
}

async function closeSettings(page,click) {
    // Escape can be consumed by the previous aspect menu. The trigger is a
    // toggle: never click it when the panel has already closed.
    await page.snapshot();
    const open=await page.evaluate(panel=>{
        const visible=s=>[...document.querySelectorAll(s)].filter(el=>el.getClientRects().length);
        return {count:visible(panel).length, menus:visible('button[role=menuitemradio],.flow-model-picker-panel').length};
    },PANEL);
    ensure(!open.menus && open.count<=1,'settings-close');
    if (open.count) await click(TRIGGER);
    await page.waitForSelector(PANEL,{state:'hidden',timeout:5000});
    await page.snapshot();
}

// The same uploaded image is rendered at different sizes in the editor and
// library. Normalise only Flow's size suffix, not arbitrary URL components.
function assetKey(src) {
    if (!src || !src.startsWith(FLOW+'/asb/')) return src;
    return src.replace(/=s\d+(?:-rw)?$/, '');
}

// The editor route identifies an edit, not the gallery media. Compare only
// the selected history step. Other thumbnails can show previous jobs.
function verifySelection(selected, candidate) {
    ensure(selected.length===1 && selected[0].id===candidate.id &&
        !!candidate.src && assetKey(selected[0].src)===assetKey(candidate.src),'no-match');
}

// Upload completion does not change the picker selection reliably. Existing
// projects can also contain many older files with names like input-0.png.
function uploadOption(name) {
    const matches=[...document.querySelectorAll('[role=option]')].filter(o=>
        o.getClientRects().length && o.innerText.includes(name));
    if (matches.length!==1) return null;
    // In this picker aria-selected stays false while another file is in
    // the preview. The active class follows the actual preview selection.
    return {selected:matches[0].classList.contains('asset-item-active')};
}

// Retry observations only. Never repeat a click, an upload or a grant.
async function settleGallery(read, inspect, limit=14, interval=180) {
    let previous;
    for (let i=0;i<limit;i++) {
        const state=await read();
        try {
            const result=inspect(state);
            const current=ids(state.cards);
            const key=JSON.stringify(result?.added?.length ? result.added.map(c=>[c.id,assetKey(c.src)]) : current);
            if (previous===key) return result;
            previous=key;
        } catch (error) {
            if (error.flowReason!=='no-match' || i+1===limit) throw error;
            previous=undefined;
        }
        if (i+1<limit) await new Promise(resolve=>setTimeout(resolve,interval));
    }
    ensure(false,'no-match');
}

function verifyEditor(state, t) {
    ensure(state.active && (state.plain ? !state.chip : state.chip === CHIP[COMMAND[t.method]]), 'editor');
    ensure(state.prompt === t.prompt, 'prompt');
    const tiles=state.tiles.map(assetKey), assets=state.assets.map(assetKey);
    ensure(assets.length === t.inputs.length && tiles.length === t.inputs.length &&
        assets.every(src => src && tiles.includes(src)) &&
        new Set(assets).size === t.inputs.length, 'input');
    const aspect = t.aspect === '1:1' ? 'square' : t.aspect.replace(':','_');
    const duration = t.kind === 'image' ? '' : t.seconds+'秒';
    const icons=[aspect];
    if (t.aspect==='4:3') icons.push('landscape');
    if (t.aspect==='3:4') icons.push('portrait');
    // The classic video trigger omits the model. The pricing panel still
    // has to identify the exact model on each check, including before click.
    if (state.plain && t.kind==='video') {
        ensure(state.summary.replace(/\s/g,'')==='视频·'+t.resolution+'·'+duration+'crop_'+aspect+'x1','model');
        return;
    }
    ensure(icons.some(icon=>cleanModel(state.summary).replace(/\s/g,'') ===
        (MODEL[t.model]+'crop_'+icon+duration+'x1').replace(/\s/g,'')), 'model');
}

// A resident lane is pinned to a pair of independently verified projects.
// Labels are only a hint. Never create a missing space, visit home or pick
// another tab just because it has become active.
function binding(profile, lane) {
    const pair = profile.projects;
    for (const n of [1,2]) {
        const item = pair?.[n];
        ensure(item && /^p[1-9]\d*$/.test(item.label) &&
            /^[a-zA-Z0-9_-]{8,160}$/.test(item.project), 'page-missing');
    }
    ensure(pair[1].project !== pair[2].project, 'page-held');
    return pair[lane];
}

async function laneTab(name, profile, lane, detail=false) {
    const entry = binding(profile,lane);
    const spaces = (await listTaskSpaces()).filter(s => s.name === name);
    ensure(spaces.length, 'page-missing');
    ensure(spaces.length === 1 && spaces[0].profileId === profile.profileId,'page-held','space');
    ensure(spaces[0].ownership === 'agent','page-held','ownership');
    const task = await useTaskSpace(name);
    const tabs = await task.tabs();
    const active = tabs.filter(t => t.active);
    ensure(active.length===1 && active[0].label===entry.label && active[0].openedBy==='agent','page-held','tab');
    const tab = active[0];
    const same = tabs.filter(t => {
        try {
            const u = new URL(t.url);
            return u.origin===FLOW && u.pathname.split('/')[1]==='project' &&
                u.pathname.split('/')[2]===entry.project;
        } catch { return false; }
    });
    ensure(same.length===1 && same[0]===tab,'page-held','project');
    const page=task.page(entry.label);
    const here=await page.url();
    ensure(here===tab.url && projectPath(here,detail).project===entry.project,'page-held','route');
    return page;
}

// Run in the page. Use stable IDs, never the gallery order or a rotating URL.
// Keep uploads separate from previous generations, even for a repeated prompt.
function galleryState() {
    const visible = s => [...document.querySelectorAll(s)].filter(el=>el.getClientRects().length);
    const editors=visible('div.ProseMirror[role="textbox"]');
    const busy = 'flow-pending-tile,'+
        '[role=dialog],[role=alertdialog],input[type=password],button[aria-label*="停止生成"],'+
        'button[aria-label*="停止回答"],flow-stop-icon-button,'+
        'button[aria-label="停止"],flow-question-card,flow-tile-error';
    const cards = [...document.querySelectorAll('flow-image-tile,flow-video-tile')].map(el=>{
        const video = el.matches('flow-video-tile');
        const img = el.querySelector(video?'img.thumbnail':'img[data-media-id]');
        let id = img?.getAttribute('data-media-id') || el.getAttribute('data-media-id') ||
            el.closest('[data-tile-id]')?.getAttribute('data-tile-id');
        if (!id && video && img?.src.startsWith(location.origin+'/asb/')) {
            id='thumb:'+new URL(img.src).pathname.slice(5).replace(/=s\d+(?:-rw)?$/, '');
        }
        const generated=video || !!el.querySelector('button[aria-label="重复使用提示"]');
        const upload = generated ? '' : el.querySelector('button.footer-left[aria-label^="input-"]')?.getAttribute('aria-label') ||
            el.querySelector('.footer-title')?.textContent.trim() || '';
        return {id,video,generated,upload,src:img?.src || '',loaded:!!(img?.complete && img.naturalWidth)};
    });
    const empty = editors.length===1 && !editors[0].innerText.trim() &&
        !visible('.frame-trigger img,img[alt="素材图片"],button[aria-label="素材"] img,.ProseMirror [contenteditable=false]').length;
    const filters=visible('button.filter-segment[aria-pressed="true"]');
    const top=visible('cdk-virtual-scroll-viewport,.cdk-virtual-scrollable.page-container')
        .every(el=>el.scrollTop<=1);
    const all=filters.length===1 && (filters[0].getAttribute('aria-label') || filters[0].innerText).trim()==='所有媒体';
    const chat=location.pathname.includes('/chat/');
    const blocked=!!visible(busy).length;
    const loading=!blocked && ((!chat && !filters.length) ||
        !!visible('[role=progressbar],mat-spinner,mat-progress-bar,[aria-busy=true],[aria-label="正在加载预览"]').length);
    const adjust=chat || !empty || blocked || loading ? '' :
        !all ? (filters.length===1 && visible('button.filter-segment[aria-label="所有媒体"]').length===1?'filter':'') :
        !top ? 'scroll' : '';
    const srcs=s=>visible(s).map(i=>i.complete && i.naturalWidth?i.src:null);
    const text=editors.length===1 ? editors[0].innerText.replace(/\r\n/g,'\n') : null;
    const clear=visible('flow-prompt-box button[aria-label="清除提示"]');
    const clearable=editors.length===1 && clear.length===1 && !clear[0].disabled &&
        !!editors[0].closest('flow-prompt-box')?.contains(clear[0]) &&
        !visible('.ProseMirror [contenteditable=false]').length;
    return {cards, empty, text:text?.trim() ? text : '', origin:performance.timeOrigin, clearable,
        blocked,all,top,assets:srcs('img[alt="素材图片"],button[aria-label="素材"] img'),
        frames:srcs('.frame-trigger img'), busy:blocked || loading || (!chat && (!all || !top)), adjust, loading,
        reason:blocked?'active':loading?'loading':(!chat && !all)?'filter':(!chat && !top)?'scroll':!empty?'editor':'',
        chip:visible('.direct-command-chip-label')[0]?.textContent.trim() || ''};
}

function ids(cards) {
    const values=cards.map(c => c.id);
    ensure(values.every((id,i)=>typeof id==='string' && (/^[a-zA-Z0-9_-]{8,160}$/.test(id) ||
        (cards[i].video && /^thumb:[a-zA-Z0-9_-]{8,2048}$/.test(id)))) &&
        values.length===new Set(values).size,'no-match','gallery-ids');
    return values;
}

function additions(cards, previous, count, video) {
    const current=ids(cards);
    const fresh=cards.filter(c=>!previous.includes(c.id));
    ensure(fresh.length===count && fresh.every(c=>c.video===video && c.loaded), 'no-match');
    // A virtual list can drop rows from its tail. Require a contiguous
    // overlap with the old head, with exactly the new cards in front.
    const retained=current.filter(id=>previous.includes(id));
    ensure(!previous.length || (retained.length && retained.every((id,i)=>previous[i]===id)), 'no-match');
    if (retained.length<previous.length) {
        ensure(current.slice(0,count).every(id=>!previous.includes(id)),'no-match');
    }
    return fresh;
}

function checkIdle(state) {
    ensure(state.empty && !state.busy,'page-held');
    return ids(state.cards);
}

async function returnToProject(page, project, source) {
    const here=await page.url();
    const current=projectPath(here,true);
    ensure(current.project===project && current.source===source, 'page-held');
    const {entries,currentIndex}=await page.cdp('Page.getNavigationHistory');
    const previous=entries[currentIndex-1];
    const gallery=FLOW+'/project/'+project;
    ensure(previous?.url===gallery && await page.url()===here, 'page-held');
    await page.cdp('Page.navigateToHistoryEntry',{entryId:previous.id});
    await page.waitForFunction(url=>location.href===url, gallery, {timeout:10000});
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
function renderSignal({tile,num,video,thumb,player,known}) {
    const alerts = [...document.querySelectorAll('[role=alert], [role=alertdialog], [role=dialog], [role=status], mat-snack-bar-container')];
    if (alerts.some(el => el.getClientRects().length &&
        /异常活动|无法生成|验证身份|操作频繁|点数不足|生成失败|出了点问题[，,]\s*请重试|unusual activity|try again later/i.test(el.innerText))) return 'notice';
    if (known) {
        const nodes = document.querySelectorAll(video ? thumb : 'flow-image-tile img[data-media-id]');
        for (const img of nodes) {
            let id = img.getAttribute('data-media-id') || img.closest('flow-video-tile')?.getAttribute('data-media-id') ||
                img.closest('[data-tile-id]')?.getAttribute('data-tile-id');
            if (!id && video && img.src?.startsWith(location.origin+'/asb/')) {
                id='thumb:'+new URL(img.src).pathname.slice(5).replace(/=s\d+(?:-rw)?$/, '');
            }
            if (id && !known.includes(id) && img.complete && img.naturalWidth) return 'ready';
        }
    } else if (video) {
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
    const warm = phase === 'warm' || phase === 'keepalive';
    const profile = await read(warm ? '../profile.json' : '../../profile.json');
    const t = warm ? {account:profile.account,expires:Date.now()/1000+40} : await read('task.json');
    // A stale ticket with no resident baseline cannot use the new submission path.
    const ready = phase === 'submit' || phase === 'close' ? await read('ready.json') : null;
    const resident = warm || t.reason === 'parallel';
    const lane = resident ? (warm ? warmLane : t.lane) : null;
    ensure(!resident || lane === 1 || lane === 2, 'lane');
    const space = lane ? 'feimu-flow-'+(lane===1?'A':'B') : 'feimu-'+t.ticket.slice(0,12);
    let stage = 'profile', page, bound;
    let history = ready?.history || [], imageResolution=ready?.imageResolution;
    let uploaded = ready?.uploaded || [];
    const names=ready?.names || [];
    const inputs=lane && (phase==='prepare' || phase==='submit') ?
        (await import(folder+'/../../feimu_inputs.js')).default : null;
    let pageStatus;
    const gallery = async () => {
        const view=await page.evaluate(galleryState);
        pageStatus={reason:view.reason || '',cards:view.cards.length,
            pending:view.cards.filter(c=>!c.id || !c.loaded).length,attachments:view.assets?.length,
            frames:view.frames?.length,top:view.top,all:view.all,history:history.length,
            uploads:view.cards.filter(c=>names.includes(c.upload)).length};
        return view;
    };
    const assertPage = async () => {
        const u = new URL(await page.url());
        ensure(u.origin === FLOW,'auth');
        if (bound) ensure(u.pathname.split('/')[1]==='project' &&
            u.pathname.split('/')[2]===bound.project,'page-held');
    };
    const before = Date.now();
    const valid = (reserve = 0) => ensure(Date.now()/1000 + reserve < t.expires, 'expired');
    const wait = async (selector, timeout = 12000) => {
        await page.waitForSelector(selector, {timeout});
        await page.snapshot();
    };
    const click = async selector => {
        valid();
        await assertPage();
        await page.click(selector);
    };
    const hidden = selector => page.waitForSelector(selector, {state:'hidden', timeout:5000});
    const guard = async (project, leavingDetail=false) => {
        valid();
        await assertPage();
        const url = new URL(await page.url());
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

    const scrollTop=()=>page.evaluate(()=>{
        for (const el of document.querySelectorAll('cdk-virtual-scroll-viewport,.cdk-virtual-scrollable.page-container')) {
            if (el.getClientRects().length && el.scrollTop>1) el.scrollTop=0;
        }
    });
    async function idleView(adjust=false) {
        const moved=new Set();
        // Only preparation may normalise the bound gallery. Keepalives,
        // handoffs, drafts, progress indicators and user-owned tabs are read-only.
        for (let i=0;adjust && i<3;i++) {
            const view=await gallery();
            if (view.loading) break;
            ensure(view.empty && (!view.busy || view.adjust),'page-held');
            if (!view.adjust || moved.has(view.adjust)) break;
            await laneTab(space,profile,lane);
            await guard(bound.project);
            const current=await gallery();
            ensure(current.empty && (!current.busy || current.adjust),'page-held');
            if (current.adjust!==view.adjust) break;
            moved.add(view.adjust);
            if (view.adjust==='filter') {
                await click('button.filter-segment[aria-label="所有媒体"]');
                await wait('button.filter-segment[aria-label="所有媒体"][aria-pressed="true"]');
            } else {
                await scrollTop();
            }
        }
        const state=await settleGallery(gallery,s=>{
            ensure(!s.loading,'no-match');
            checkIdle(s);
            return s;
        });
        await laneTab(space,profile,lane);
        await guard();
        return state;
    }

    async function clearOwned(current) {
        const verify=async()=>{
            await laneTab(space,profile,lane);
            await guard(bound.project);
            ensure(await page.evaluate(plainEditor),'page-held');
        };
        return inputs.clearDraft({folder,lane,space,bound,account:t.account,current,page,
            guard:verify,readView:gallery}).catch(()=>false);
    }

    async function residentPage() {
        page=await laneTab(space,profile,lane);
        await wait(ACCOUNT);
        await guard();
        await wait(EDITOR);
        if (phase==='prepare' && !(await gallery()).empty) await clearOwned();
        return idleView(phase==='prepare');
    }

    async function openProject(profile) {
        let project, chat;
        if (lane) {
            stage='page-held';
            ensure(phase==='prepare','page-held');
            project=bound.project;
            await fs.writeFile(folder+'/page.json',JSON.stringify({space,project,label:bound.label}),
                {flag:'wx',mode:0o600});
            await residentPage();
            chat=new URL(await page.url()).pathname.includes('/chat/');
        } else {
            // Only installations without resident bindings use a temporary space.
            ensure(!profile.projects && phase==='prepare','page-held');
            stage='home';
            const task = await createTaskSpace(space, {profileId:profile.profileId});
            page = task.page('p1');
            await page.goto(FLOW+'/');
            await checkHome();
            stage='project';
            await click(CREATE_PROJECT);
            ({project,chat}=await projectScreen(page));
        }
        if (chat) {
            stage='project-link';
            const link='a.library-nav-item[href="/project/'+project+'"]';
            await wait(link);
            ensure(await page.evaluate(s=>{
                const links=document.querySelectorAll(s);
                return links.length===1 && links[0].href===location.origin+links[0].getAttribute('href');
            },link),'page-held');
            await click(link);
            await page.waitForFunction(id=>location.pathname==='/project/'+id,project,{timeout:12000});
        }
        stage='gallery';
        await wait(EDITOR);
        await guard(project);
        if (lane) {
            const state=chat ? await idleView(true) : await gallery();
            history=checkIdle(state);
            ensure(await page.evaluate(plainEditor),'page-held');
            return project;
        } else {
            await wait('.empty-project-message .empty-project-text',20000);
        }
        stage='command';
        await click(EDITOR);
        await page.keyboard.type('/');
        const command='loc=role:option[name*="/'+COMMAND[t.method]+'"]';
        await wait(command);
        await click(command);
        await wait('.direct-command-chip-label');
        ensure(await page.evaluate(label=>document.querySelector('.direct-command-chip-label')?.textContent.trim()===label,
            CHIP[COMMAND[t.method]]),'editor');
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
                '模式':selected('模式'),'视频类型':selected('视频类型'),
                model:root.querySelector('button[aria-label="选择模型系列"]')?.textContent.trim() || '',
                aspect:root.querySelector('button[aria-label^="宽高比："]')?.getAttribute('aria-label').slice(4).trim()
                    || selected('宽高比').match(/\d+:\d+/)?.[0],
                count:selected('输出数量'), resolution:selected('视频分辨率') || selected('图片分辨率'),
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
                stage='aspect';
                await click('button[aria-label^="宽高比："]');
                await wait('button[role=menuitemradio]');
                await click(imageRatioOption(t.aspect));
                await hidden('button[role=menuitemradio]');
                await wait('button[aria-label="宽高比：'+t.aspect+'"]');
                ensure((await readSettings()).aspect===t.aspect,'aspect');
                stage='settings';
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
        if (lane) ensure(await page.evaluate(plainEditor),'page-held');
        await click(TRIGGER);
        await wait(PANEL);
        if (lane) await selectPlainModes(page,click,t,first);
        if (first) await configure();
        await wait(PANEL+' flow-credit-cost-label.settings-credit-cost a.credit-cost-link');
        const settings=await readSettings();
        if (lane) ensure(Object.entries(plainModes(t)).every(([k,v])=>settings[k]===v),'model');
        const cost=checkSettings(settings,t);
        if (lane && t.kind==='image') {
            ensure(['1K','2K'].includes(settings.resolution),'model');
            if (first) imageResolution=settings.resolution;
            ensure(settings.resolution===imageResolution,'model');
        }
        stage='settings-close';
        await closeSettings(page,click);
        return cost;
    }

    async function attach(item,index,project) {
        stage = 'upload';
        await guard(project);
        ensure(item.name.match(/^input-\d+\.(png|jpe?g|webp)$/) &&
            (await fs.stat(folder+'/'+item.name)).size === item.size, 'input');
        const frame = item.role !== 'ref';
        if (lane) ensure(await page.evaluate(plainEditor),'page-held');
        // A private, unique hard link prevents a prior upload with the same
        // basename from being selected. It contains no order or account ID.
        const name=lane ? 'input-'+Date.now()+String(index)+'.'+item.name.split('.').pop() : item.name;
        const upload=folder+'/'+name;
        if (lane) await fs.link(folder+'/'+item.name,upload);
        const open = frame ? 'loc=role:button[name="'+(index ? '结束':'开始')+'"]' :
            'button[aria-label="在提示框中添加素材"]';
        await wait(open);
        await click(open);
        await wait('button.sidebar-upload-btn');
        const pending = page.waitForFileChooser({timeout:10000});
        await click('button.sidebar-upload-btn');
        await (await pending).setFiles(upload);
        stage = 'bind';
        await page.waitForFunction(name => {
            const options = [...document.querySelectorAll('[role=option]')];
            return options.some(o => o.innerText.includes(name)) &&
                !document.querySelector('[aria-label="正在加载预览"]') &&
                !options.some(o => o.innerText.includes('正在上传'));
        },name,{timeout:45000});
        if (lane) {
            await page.snapshot();
            const option=await page.evaluate(uploadOption,name);
            ensure(option,'input');
            if (!option.selected) {
                await click('loc=css:[role="option"]:has-text("'+name+'")');
                await page.waitForFunction(name=>{
                    const active=[...document.querySelectorAll('[role=option].asset-item-active')];
                    return active.length===1 && active[0].innerText.includes(name);
                },name,{timeout:6000});
                await hidden('[aria-label="正在加载预览"]');
                await page.snapshot();
            }
            ensure((await page.evaluate(uploadOption,name))?.selected,'input');
        }
        const add = 'loc=role:button[name="添加到提示"]';
        await wait(add);
        if (lane) {
            names.push(name);
            await inputs.remember(folder,t,names,await page.evaluate(()=>performance.timeOrigin));
        }
        await click(add);
        await hidden(add);
        stage = 'thumbnail';
        await page.waitForFunction(({num,tile,frame,history,asset,resident}) => {
            const ready = s => [...document.querySelectorAll(s)].filter(i => i.complete && i.naturalWidth);
            return (resident || ready(tile).filter(i=>!history.includes(i.getAttribute('data-media-id'))).length===num) &&
                ready(frame?'.frame-trigger img':asset).length===num;
        },{num:index+1,tile:TILE,frame,history,asset:ASSET,resident:!!lane},{timeout:25000});
        if (lane) {
            const state=await gallery();
            if (state.reason==='scroll' && !state.text && !state.chip && state.assets.length===names.length) {
                await laneTab(space,profile,lane);
                await guard(project);
                await scrollTop();
            }
            const view=await settleGallery(gallery,s=>inputs.checkedView(s,history,names,uploaded,frame),60);
            uploaded=view.added.map(c=>c.id);
            await laneTab(space,profile,lane);
            await guard(project);
            await fs.unlink(upload);
        }
        await page.snapshot();
    }

    async function editor(project) {
        stage = 'verify';
        const account = await guard(project);
        const view=lane ? await settleGallery(gallery,s=>{
            ensure(!s.loading,'no-match');
            ensure(!s.busy,'page-held');
            ensure(names.length===t.inputs.length && uploaded.length===names.length,'input');
            return inputs.checkedView(s,history,names,uploaded,t.method==='i2v');
        }) : null;
        const state = await page.evaluate(({tile,editor,trigger,generate,frames,asset}) => {
            const srcs = s => [...document.querySelectorAll(s)].map(i => i.complete && i.naturalWidth ? i.src : null);
            const btn = document.querySelector(generate);
            const tb = document.querySelector(editor);
            return {
                summary:document.querySelector(trigger)?.textContent.trim(),
                chip:document.querySelector('.direct-command-chip-label')?.textContent.trim(),
                active:document.querySelectorAll(generate).length===1 && !btn.disabled &&
                    btn.getAttribute('aria-disabled')!=='true' && !document.querySelector('.cdk-overlay-pane [role=dialog]'),
                prompt:tb.innerText.replace(/\r\n/g,'\n'),
                tiles:srcs(tile),assets:srcs(frames?'.frame-trigger img':asset)
            };
        },{tile:TILE,editor:EDITOR,trigger:TRIGGER,generate:GENERATE,frames:t.method==='i2v',asset:ASSET});
        let known;
        if (view) {
            state.plain=await page.evaluate(plainEditor);
            ensure(state.plain,'page-held');
            ensure(view.added.length===uploaded.length,'input');
            state.tiles=uploaded.map(id=>view.added.find(c=>c.id===id)?.src);
            ensure(state.tiles.every((src,i)=>src && assetKey(src)===assetKey(state.assets[i])),'input');
            known=view.known;
        }
        verifyEditor(state,t);
        return {account,tiles:state.tiles,assets:state.assets,history,known,uploaded,names};
    }

    async function prepare(profile) {
        const project = await openProject(profile);
        const quote = await price(project,true);
        for (const [i,item] of t.inputs.entries()) await attach(item,i,project);
        stage = 'prompt';
        await guard(project);
        if (lane) ensure(await page.evaluate(plainEditor),'page-held');
        if (lane && !names.length) await inputs.remember(folder,t,names,await page.evaluate(()=>performance.timeOrigin));
        await click(EDITOR);
        await page.keyboard.insertText(t.prompt);
        await page.waitForFunction(s => document.querySelector(s)?.disabled===false,GENERATE,{timeout:8000});
        await page.snapshot();
        const confirm = await price(project,false);
        ensure(quote === confirm,'quote');
        const state = await editor(project);
        if (lane) await laneTab(space,profile,lane);
        valid(90);
        await fs.writeFile(folder+'/ready.json',JSON.stringify({...state,space,project,quote,imageResolution,at:Date.now()}),{flag:'wx',mode:0o600});
        return {account:state.account,project,quote,confirm};
    }

    async function openVideo(project, card='flow-video-tile') {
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
        const expected = {tile:TILE,num:t.inputs.length,video,thumb:VIDEO_THUMB,player:VIDEO_PLAYER,known:ready.known};
        await page.waitForFunction(renderSignal, expected, {timeout:limit});
        await page.snapshot();
        await guard(ready.project);
        ensure(await page.evaluate(renderSignal, expected) === 'ready', 'render-error');
        stage = 'select';
        let candidate;
        if (lane) {
            candidate=await settleGallery(gallery,s=>{
                ensure(!s.busy,'no-match');
                const [item]=additions(s.cards,ready.known,1,video);
                ensure(item.generated,'no-match');
                return item;
            },24);
            await laneTab(space,profile,lane);
            await guard(ready.project);
            if (video) {
                const attr='[data-media-id="'+candidate.id+'"]';
                const selector=candidate.id.startsWith('thumb:') ?
                    'flow-video-tile:has(img.thumbnail[src*="/asb/'+candidate.id.slice(6)+'"])' :
                    'flow-video-tile:is('+attr+', :has('+attr+'), [data-tile-id="'+candidate.id+'"] flow-video-tile)';
                await openVideo(ready.project,selector);
            } else {
                await click('flow-image-tile img[data-media-id="'+candidate.id+'"]');
            }
        } else if (video) {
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
        if (!video) await verifyImage(ready.project,candidate);
        const {project,source} = projectPath(await page.url(),true);
        ensure(project===ready.project && source!==project,'no-match');
        const media=candidate && !candidate.id.startsWith('thumb:') ? candidate.id : source;
        if (lane) await fs.writeFile(folder+'/result-source.json',JSON.stringify({source,project,media}),{flag:'wx',mode:0o600});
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
        return {account:ready.account,matched:true,project,source:media,file,elapsed:Date.now()-before};
    }

    async function verifyImage(project,candidate) {
        stage = 'detail';
        const info = 'button[aria-label="显示资源信息"]';
        await wait(info);
        ensure(projectPath(await page.url(),true).project===project,'no-match');
        if (candidate) {
            const selected='flow-tile-container.selected.high-emphasis flow-image-tile img[data-media-id]';
            await wait(selected);
            verifySelection(await page.evaluate(s=>[...document.querySelectorAll(s)]
                .map(img=>({id:img.getAttribute('data-media-id'),src:img.src})),selected),candidate);
        }
        await click(info);
        await page.waitForFunction(() => !!document.querySelector('[aria-label="素材资源信息"]'),
            undefined,{timeout:6000});
        await page.snapshot();
        stage = 'match';
        const matched = await page.evaluate(({prompt,model,aspect,resolution}) => {
            const info = document.querySelector('[aria-label="素材资源信息"]');
            const exact = [...info.querySelectorAll('*')].some(el =>
                el.textContent.trim()===prompt.trim() || el.innerText?.trim()===prompt.trim());
            const labels = info.innerText.split('\n').map(s => s.trim());
            return exact && labels.some(s=>s.endsWith(model)) && labels.includes(aspect) &&
                (!resolution || labels.some(s=>s.endsWith(resolution)));
        },{prompt:t.prompt,model:MODEL[t.model],aspect:t.aspect,resolution:imageResolution});
        ensure(matched,'no-match');
        await page.keyboard.press('Escape');
    }

    async function submit() {
        stage = 'resume';
        ensure(ready.space===undefined || ready.space===space,'page-held');
        if (lane) ensure(ready.project===bound.project && ready.space===space &&
            Array.isArray(ready.known) && Array.isArray(ready.history),'page-held');
        page = lane ? await laneTab(space,profile,lane) : (await useTaskSpace(space)).page('p1');
        await page.snapshot();
        ensure(await price(ready.project,false)===ready.quote,'quote');
        const current = await editor(ready.project);
        if (lane) ready.known=[...new Set([...current.known,...ready.known])];
        const sameAssets=(a,b)=>a.length===b.length && a.every((s,i)=>s && assetKey(s)===assetKey(b[i]));
        ensure(sameAssets(current.assets,ready.assets) && sameAssets(current.tiles,ready.tiles),'input');
        if (lane) {
            await laneTab(space,profile,lane);
            await guard(ready.project);
            ensure(await page.evaluate(plainEditor),'page-held');
        }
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
        if (lane) bound=binding(profile,lane);
        else ensure(!profile.projects || phase==='close','page-held');
        if (phase==='keepalive') {
            // Only visit a verified existing page. Never open a space, move
            // focus, refresh the document, call Flow or enter the job path.
            stage='keepalive';
            const idle=async()=>{
                const worker=await read('../worker-'+lane+'.json');
                ensure(worker.lane===lane && worker.state==='ready','busy');
            };
            ensure(profile.profileId && profile.account,'profile');
            await idle();
            page=await laneTab(space,profile,lane);
            await guard();
            const state=await gallery();
            ensure(state.empty && !state.busy,'page-held');
            await idle();
            // A snapshot creates activity in Ego Lite's task space. Discard
            // it locally; only document lifetime and space identity are kept.
            await page.snapshot();
            return send({ready:true,spaceId:Number(page.spaceId),
                timeOrigin:await page.evaluate(()=>performance.timeOrigin)});
        }
        if (warm) {
            ensure(profile.profileId && profile.account, 'profile');
            const state=await residentPage();
            return send({ready:true,created:false,media:state.cards.length,timeOrigin:await page.evaluate(()=>performance.timeOrigin)});
        }
        if (phase==='park-empty') {
            stage = 'park-empty';
            ensure(lane && t.mode==='submit' && t.account===profile.account &&
                confirmedProject===bound.project && (await read('page.json')).space===space,'page-held');
            const worker=await read('../../worker-'+lane+'.json');
            ensure(worker.lane===lane && worker.state==='ready','page-held');
            await residentPage();
            return send({parked:true});
        }
        if (phase==='close') {
            if (lane) {
                stage = 'park';
                ensure(ready.space===space && ready.account===t.account && t.account===profile.account,'profile');
                const log = await fs.readFile(folder+'/fast.jsonl','utf8');
                ensure(JSON.parse(log.trim().split('\n').at(-1)).stage==='returned','receipt');
                const result=await read('result-source.json');
                ensure(result.project===bound.project && ready.project===bound.project,'page-held');
                page=await laneTab(space,profile,lane,true);
                await guard(null,true);
                await returnToProject(page,ready.project,result.source);
                await residentPage();
                return send({parked:true});
            }
            await (await useTaskSpace(space)).finish({keep:[]});
            return send({closed:true});
        }
        ensure(t.method==='i2i' ? t.kind==='image' && t.model==='nano3' :
            t.kind==='video' && t.model==='omni-1.2-flash', 'model');
        ensure(t.mode==='submit' && ['driver','editor','pacing','parallel'].includes(t.reason) &&
            typeof t.prompt==='string' && t.prompt.trim() && t.method in COMMAND && MODEL[t.model] &&
            /^\d+:\d+$/.test(t.aspect) && t.account===profile.account && profile.profileId,'profile');
        valid();
        if (phase==='prepare') return send(await prepare(profile));
        ensure(phase==='submit','phase');
        return send(await submit());
    } catch (error) {
        let reason = error.flowReason || stage;
        if (page && !error.flowReason && phase!=='keepalive') {
            try {
                if (new URL(await page.url()).origin!==FLOW) reason = 'auth';
                else if (await page.evaluate(() => /异常活动|unusual activity|操作频繁|try again later/i.test(document.body.innerText))) reason = 'restricted';
            } catch { /* lost tab or operator control */ }
        }
        if (lane && ['prepare','submit'].includes(phase) && ['no-match','page-held','input','thumbnail'].includes(reason)) {
            const check={at:Date.now()/1000,stage:'page-check',step:stage,reason,view:pageStatus,
                detail:error.flowReason ? error.detail : undefined};
            if (phase==='prepare' && reason==='no-match' && names.length) check.cleared=await clearOwned(t.ticket);
            await fs.appendFile(folder+'/fast.jsonl',JSON.stringify(check)+'\n',{mode:0o600}).catch(()=>{});
        }
        send({error:reason,stage});
    }
}
