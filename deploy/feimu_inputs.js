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
    requireMatch(!history.length || current.slice(names.length).some(id=>history.includes(id)), 'gallery-overlap');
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

async function ownedDraft(folder, lane, space, bound, account, current) {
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
    if (events.some(e=>!['prepare','page-check','no-match','input','thumbnail','page-held'].includes(e.stage))) return;
    if (current!==info.ticket && events.at(-1).status!=='STOP_ONLY') return;
    return {...info,task};
}

async function clearDraft(ctx) {
    const {folder,lane,space,bound,account,current,page,guard,readView}=ctx;
    const draft=await ownedDraft(folder,lane,space,bound,account,current);
    if (!draft) return false;
    const {task,names,origin}=draft;
    const selector='flow-prompt-box button[aria-label="清除提示"]';
    const verify=async()=>{
        await guard();
        const state=await readView();
        if (state.busy || state.empty || !state.clearable || !origin || state.origin!==origin || state.chip ||
            (state.text!=='' && state.text!==task.prompt) ||
            (!names.length && !state.text)) return false;
        matchInputs(state,[],names,[],task.method==='i2v');
        return true;
    };
    if (!await verify()) return false;
    if (ctx.checkOnly) return true;
    await page.snapshot();
    if (!await verify()) return false;
    // This clears the composer only. Never use a library or project delete action.
    await page.click(selector);
    await page.waitForSelector(selector,{state:'hidden',timeout:4000});
    const result=await readView();
    if (!result.empty || result.busy) return false;
    await fs.unlink(file(folder,lane));
    return true;
}

module.exports={checkedView,remember,clearDraft};
