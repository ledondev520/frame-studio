// Helpers for the resident Flow editor, loaded from the private installation.
// Never use a thumbnail position as evidence of which file Flow attached.
const fs = require('node:fs/promises');
const path = require('node:path');

function requireMatch(ok, detail) {
    if (!ok) throw Object.assign(new Error('no-match'), {flowReason:'no-match',detail});
}

function key(src) {
    if (!src || !src.startsWith('https://flow.google.com/asb/')) return src;
    return src.replace(/=s\d+(?:-rw)?$/, '');
}

function matchInputs(state, history, names, previous, frame) {
    requireMatch(!state.busy, state.reason || 'busy');
    const refs = frame ? state.frames : state.assets;
    requireMatch(refs.length===names.length && (!frame || (state.assets.length===refs.length &&
        state.assets.every((src,i)=>key(src)===key(refs[i])))) &&
        (frame || !state.frames.length), 'slot-count');
    const keys = refs.map(key);
    requireMatch(new Set(keys).size===names.length && previous.length<=names.length, 'duplicate');
    const added = names.map((name,i)=>{
        const matches=state.cards.filter(c=>c.upload===name);
        requireMatch(/^input-\d+\.(png|jpe?g|webp)$/.test(name) && matches.length===1, 'upload-name');
        const card=matches[0];
        requireMatch(card.loaded && !card.video && !card.generated && /^[a-zA-Z0-9_-]{8,160}$/.test(card.id || '') &&
            !history.includes(card.id) && (i>=previous.length || previous[i]===card.id), 'upload-id');
        requireMatch(keys[i]?.startsWith('https://flow.google.com/asb/') && key(card.src)===keys[i] &&
            state.cards.filter(c=>key(c.src)===keys[i]).length===1,'slot-source');
        return card;
    });
    return added;
}

// Old rows can be re-ordered or re-mounted while the composer changes height.
// Keep every observed ID excluded from the results. The new upload group
// must still be at the head and an existing gallery must overlap the old one.
function checkedView(state, history, names, previous, frame) {
    const added=matchInputs(state,history,names,previous,frame);
    const current=state.cards.map(c=>c.id);
    const ids=added.map(c=>c.id);
    requireMatch(new Set(ids).size===names.length && current.slice(0,names.length).every(id=>ids.includes(id)),
        'upload-head');
    const rest=state.cards.slice(names.length);
    const renewedThumbs=history.length>0 && history.every(id=>id.startsWith('thumb:')) &&
        rest.length===history.length &&
        rest.every(c=>c.video && c.generated && c.loaded && c.id?.startsWith('thumb:'));
    requireMatch(!history.length || rest.some(c=>history.includes(c.id)) || renewedThumbs, 'gallery-overlap');
    return {added,known:[...new Set([...current,...history])]};
}

const file = (folder,lane)=>path.resolve(folder,'../..','draft-'+lane+'.json');
const read = async name=>JSON.parse(await fs.readFile(name,'utf8'));

// Only record the lane's own uploads. No prompts, URLs or account data in the marker.
async function remember(folder, task, names, origin) {
    const dest=file(folder,task.lane);
    const tmp=dest+'.'+task.ticket+'.tmp';
    await fs.writeFile(tmp,JSON.stringify({ticket:task.ticket,names,origin}),{mode:0o600});
    await fs.rename(tmp,dest);
}

async function ownedDraft({folder,lane,space,bound,account,current,closedTicket}) {
    const info=await read(file(folder,lane));
    if (!/^[a-f0-9]{32}$/.test(info.ticket)) return;
    const dir=path.resolve(folder,'..',info.ticket);
    const task=await read(path.join(dir,'task.json'));
    const page=await read(path.join(dir,'page.json'));
    if (task.ticket!==info.ticket || task.mode!=='submit' || task.reason!=='parallel' ||
        task.lane!==lane || task.account!==account || page.space!==space ||
        page.project!==bound.project || page.label!==bound.label || info.names.length>task.inputs.length) return;
    const files=await fs.readdir(dir);
    if (['click.once','ready.json','result-source.json'].some(name=>files.includes(name))) return;
    const events=(await fs.readFile(path.join(dir,'fast.jsonl'),'utf8')).trim().split('\n').map(s=>JSON.parse(s));
    if (closedTicket) {
        // The separate maintenance round has a terminal, never-armed receipt.
        // Check mutable local state again after taking the editor snapshot.
        const root=path.dirname(file(folder,lane));
        const worker=await read(path.join(root,'worker-'+lane+'.json'));
        const profile=await read(path.join(root,'profile.json'));
        const entry=profile.projects[lane];
        if (info.ticket!==closedTicket || path.basename(folder)!==closedTicket || files.includes('clear-text.once') ||
            worker.lane!==lane || worker.state!=='page-offline' || worker.page!=='page-held' ||
            profile.account!==account || entry.project!==bound.project || entry.label!==bound.label ||
            task.kind!=='video' || task.method!=='t2v' || info.names.length || task.inputs.length ||
            !task.prompt.trim() || events[0]?.stage!=='prepare' ||
            !['STOP_ONLY','MANUAL'].includes(events.at(-1)?.status) ||
            events.some(e=>!['prepare','page-check','prompt','verify','confirm','settings-close','editor',
                'no-match','input','page-held','model','aspect','video-settings','quote','expired'].includes(e.stage))) return;
        const filesHere=await fs.readdir(root);
        if (['pending','review'].some(ext=>filesHere.includes('project-'+lane+'.'+ext))) return;
        return {...info,task};
    }
    // A text-only handoff may still belong to an operator. Do not let a
    // keepalive or an incoming job decide that it has expired.
    if (!info.names.length) return;
    if (events.some(e=>!['prepare','page-check','no-match','input','thumbnail','page-held'].includes(e.stage))) return;
    if (current!==info.ticket && events.at(-1).status!=='STOP_ONLY') return;
    return {...info,task};
}

async function clearDraft(ctx) {
    const {folder,lane,page,guard,readView,closedTicket}=ctx;
    const draft=await ownedDraft(ctx);
    if (!draft) return false;
    const {task,names,origin}=draft;
    const selector='flow-prompt-box button[aria-label="清除提示"]';
    const verify=async()=>{
        await guard();
        if (closedTicket) {
            const same=await ownedDraft(ctx);
            if (!same || same.origin!==origin || same.task.prompt!==task.prompt) return false;
        }
        const state=await readView();
        const text=closedTicket ? (state.paragraphText ?? state.text) : state.text;
        if (state.busy || state.empty || !state.clearable || !origin || state.origin!==origin || state.chip ||
            (text!=='' && text!==task.prompt) || (!names.length && !text)) return false;
        matchInputs(state,[],names,[],task.method==='i2v');
        return true;
    };
    if (!await verify()) return false;
    if (ctx.checkOnly) return true;
    await page.snapshot();
    if (!await verify()) return false;
    // This clears the composer only. Never use a library or project delete action.
    if (closedTicket) await fs.writeFile(path.join(folder,'clear-text.once'),String(Date.now()),{flag:'wx',mode:0o600});
    await page.click(selector);
    await page.waitForSelector(selector,{state:'hidden',timeout:4000});
    if (closedTicket) await guard();
    const result=await readView();
    if (!result.empty || result.busy || (closedTicket && result.origin!==origin)) return false;
    if ((await read(file(folder,lane))).ticket===task.ticket) await fs.unlink(file(folder,lane));
    return true;
}

module.exports={checkedView,remember,clearDraft};
