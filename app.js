'use strict';

const $ = id => document.getElementById(id);
const tx = (tag, text, cls) => {
  const n = document.createElement(tag);
  if (text !== undefined && text !== null) n.textContent = text;
  if (cls) n.className = cls;
  return n;
};

let role = 'guest';
let parentId = '';
let duration = 15;
let jobs = [];
let jobTotals = null;
const PAGE_SIZE = 8;
let workKind = 'video';
let workKindInitialized = false;
const filters = { video: 'all', image: 'all' };
const pages = { video: 1, image: 1 };
let focusJobId = '';
let version = 0;
let timer = null;
let msgTimer = null;
let saveChain = Promise.resolve();
let logged = false;
let requestId = null;
let activeJob = '';
let watchToken = 0;
const modelMode = 'quantized';
const ALLOWED_SECONDS = Array.from({ length: 23 }, (_, i) => 10 + 5 * i);
let creationKind = 'video';
let videoEngine = 'auto';
let imageEngine = 'auto';
let imageAspect = 'landscape';
let videoQuality = 'hd_fast';
let onlineModes = null;
let flowInfo = null;
let serverClockOffset = 0;
let previewJob = '';
let stopPlaybackCheck = () => {};
let copiedJobId = '';

const VIDEO_ENGINE_OPTS = [
  { value: 'auto', label: '自动', sub: 'Flow → Gemini API → H3 GPU' },
  { value: 'flow', label: 'Flow', sub: 'Google Flow · Omni 1.2 Flash' },
  { value: 'api', label: 'API', sub: 'Gemini 视频 API · Omni 1.2 Flash' },
  { value: 'h3', label: 'H3', sub: 'Colab H3 GPU' }
];
const IMAGE_ENGINE_OPTS = [
  { value: 'auto', label: '自动', sub: 'Flow → Gemini API → OpenAI' },
  { value: 'flow', label: 'Flow', sub: 'Google Flow · Nano Banana 2.1' },
  { value: 'gemini', label: 'Gemini', sub: 'Gemini 图像 API' },
  { value: 'openai', label: 'OpenAI', sub: 'OpenAI GPT Image' }
];
const ENGINE_BADGES = {
  flow: '指定 Flow',
  api: '指定 Gemini API',
  h3: '指定 H3 GPU',
  gemini: '指定 Gemini API',
  openai: '指定 OpenAI'
};

const states = {
  planning: '创作中',
  local: '本机方案',
  queued: '排队中',
  running: '生成中',
  done: '已完成',
  failed: '未完成',
  cancelled: '已取消'
};

const aspectLabels = {
  landscape: '横图',
  portrait: '竖图',
  square: '方幅'
};

let topics = [];
let activeTopicId = '';
let studioMode = 'pitch';
let trayOpen = false;
const streamTasks = new Map();
let streamTickTimer = null;
const openSteerDirs = new Set();
const steerDrafts = new Map();
const openPromptDirs = new Set();
const busyDirActions = new Set();

const openShotJobs = new Set();
const openPromptJobs = new Set();
const openFailedSections = new Set();
const rerunningJobs = new Set();
let jobsMsgTimer = null;
let boardJob = null;
let boardJobId = '';
let boardManual = null;

function localRead(k, fallback) {
  try {
    return JSON.parse(localStorage.getItem('frame-room:' + k)) ?? fallback;
  } catch {
    return fallback;
  }
}

function localWrite(k, v) {
  try {
    localStorage.setItem('frame-room:' + k, JSON.stringify(v));
  } catch {}
}

const TopicStore = (() => {
  const DB_NAME = 'yingshi-topics';
  const STORE = 'kv';
  let dbPromise = null;
  function openDb() {
    if (dbPromise) return dbPromise;
    if (typeof indexedDB === 'undefined') return Promise.resolve(null);
    dbPromise = new Promise(resolve => {
      try {
        const req = indexedDB.open(DB_NAME, 1);
        req.onupgradeneeded = () => {
          if (!req.result.objectStoreNames.contains(STORE)) req.result.createObjectStore(STORE);
        };
        req.onsuccess = () => resolve(req.result);
        req.onerror = () => resolve(null);
      } catch {
        resolve(null);
      }
    });
    return dbPromise;
  }
  async function load() {
    const db = await openDb();
    if (db) {
      const val = await new Promise(resolve => {
        try {
          const req = db.transaction(STORE, 'readonly').objectStore(STORE).get('topics');
          req.onsuccess = () => resolve(req.result || null);
          req.onerror = () => resolve(null);
        } catch {
          resolve(null);
        }
      });
      if (val && Array.isArray(val.topics)) return val;
    }
    return localRead('topics', null);
  }
  async function persist(payload) {
    // Strip heavy thumbs only for localStorage fallback if quota is tight; IndexedDB keeps full payload.
    try {
      localStorage.setItem('frame-room:topics', JSON.stringify(payload));
    } catch {
      const slim = {
        activeId: payload.activeId,
        topics: payload.topics.map(t => ({
          ...t,
          refs: (t.refs || []).map(r => ({ id: r.id, thumb: '' }))
        }))
      };
      localWrite('topics', slim);
    }
    const db = await openDb();
    if (!db) return;
    await new Promise(resolve => {
      try {
        const t = db.transaction(STORE, 'readwrite');
        t.objectStore(STORE).put(payload, 'topics');
        t.oncomplete = () => resolve();
        t.onerror = () => resolve();
      } catch {
        resolve();
      }
    });
  }
  return { load, persist };
})();

function snapDuration(v) {
  const n = Number(v);
  if (!Number.isFinite(n)) return 15;
  return ALLOWED_SECONDS.reduce(
    (best, cur) => (Math.abs(cur - n) < Math.abs(best - n) ? cur : best),
    ALLOWED_SECONDS[0]
  );
}

function newDirection(d = {}) {
  const sec = Number(d.recommended_seconds);
  return {
    id: d.id || ('dir-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 7)),
    parentId: String(d.parentId || ''),
    tag: String(d.tag || '破局角度').trim().slice(0, 20),
    title: String(d.title || '未命名方向').trim().slice(0, 80),
    why_unexpected: String(d.why_unexpected || '').trim().slice(0, 600),
    visual_metaphor: String(d.visual_metaphor || '').trim().slice(0, 1500),
    hook_line: String(d.hook_line || '').trim().slice(0, 400),
    recommended_seconds: sec === 10 ? 10 : 15,
    image_prompt: String(d.image_prompt || d.visual_metaphor || '').trim().slice(0, 3000),
    video_prompt: String(d.video_prompt || d.visual_metaphor || '').trim().slice(0, 3000),
    starred: Boolean(d.starred),
    imageJobs: Array.isArray(d.imageJobs)
      ? d.imageJobs.filter(x => x?.id).slice(-8).map(x => ({ id: String(x.id), token: String(x.token || '') }))
      : [],
    videoJobs: Array.isArray(d.videoJobs)
      ? d.videoJobs.filter(x => x?.id).slice(-8).map(x => ({ id: String(x.id), token: String(x.token || '') }))
      : []
  };
}

function newTopic(d = {}) {
  return {
    id: d.id || ('topic-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 6)),
    title: String(d.title || '').trim().slice(0, 60),
    brief: String(d.brief ?? d.prompt ?? '').slice(0, 8000),
    directPrompt: String(d.directPrompt || '').slice(0, 8000),
    diagnosis: String(d.diagnosis || '').trim().slice(0, 500),
    styleAnchor: String(d.styleAnchor ?? d.style ?? '').trim().slice(0, 1200),
    kind: d.kind === 'image' ? 'image' : 'video',
    videoEngine: ['auto', 'flow', 'api', 'h3'].includes(d.videoEngine) ? d.videoEngine : 'auto',
    imageEngine: ['auto', 'flow', 'gemini', 'openai'].includes(d.imageEngine) ? d.imageEngine : 'auto',
    aspect: ['square', 'landscape', 'portrait'].includes(d.aspect) ? d.aspect : 'landscape',
    quality: ['hd_fast', 'hd', 'fast'].includes(d.quality) ? d.quality : 'hd_fast',
    seconds: snapDuration(d.seconds),
    refs: Array.isArray(d.refs)
      ? d.refs.filter(r => r?.id).slice(0, 7).map(r => ({ id: String(r.id), thumb: String(r.thumb || '') }))
      : [],
    directions: Array.isArray(d.directions) ? d.directions.slice(0, 48).map(newDirection) : [],
    updatedAt: Number(d.updatedAt) || Date.now()
  };
}

function currentTopic() {
  let t = topics.find(x => x.id === activeTopicId);
  if (!t) {
    if (!topics.length) topics.push(newTopic());
    t = topics[0];
    activeTopicId = t.id;
  }
  return t;
}

function activeEngine() {
  return creationKind === 'image' ? imageEngine : videoEngine;
}

function engineAvailable(kind, val) {
  if (val === 'auto') return true;
  if (kind === 'video') {
    if (val === 'h3') return true;
    if (val === 'flow') return Boolean(flowInfo?.online);
    if (val === 'api') return Boolean(flowInfo?.video_api);
    return false;
  }
  if (val === 'flow') return Boolean(flowInfo?.online);
  if (val === 'gemini') return Boolean(flowInfo?.image_gemini);
  if (val === 'openai') return Boolean(flowInfo?.image_openai);
  return false;
}

function combineWithStyle(style, text) {
  const st = String(style || '').trim();
  const body = String(text || '').trim();
  if (!st) return body;
  if (!body) return st;
  return body.includes(st.slice(0, 16)) ? body : `${st}。${body}`;
}

function inferAspectFromStyle(text) {
  const s = String(text || '');
  if (/9:16|竖屏|竖图|portrait/i.test(s)) return 'portrait';
  if (/1:1|方幅|方形|square/i.test(s)) return 'square';
  if (/16:9|4:3|横屏|横图|landscape/i.test(s)) return 'landscape';
  return '';
}

async function readJson(res, fallback) {
  const text = await res.text();
  let data = null;
  try { data = text ? JSON.parse(text) : {}; } catch {}
  if (!res.ok) {
    if (res.status === 413) throw new Error(data?.error || '文件或内容体积过大，参考图需小于 32 MB');
    throw new Error(data?.error || `${fallback}（HTTP ${res.status}）`);
  }
  if (data === null) throw new Error(`${fallback}（服务返回异常，请稍后重试）`);
  return data;
}

async function api(p, body) {
  const res = await fetch('api/' + p, {
    credentials: 'same-origin',
    cache: 'no-store',
    method: body === undefined ? 'GET' : 'POST',
    headers: body === undefined ? {} : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body)
  });
  return await readJson(res, '请求失败');
}

function rememberJobs(list) {
  if (!Array.isArray(list) || !list.length) return;
  const map = new Map(localRead('tokens', []).filter(x => x?.id && x?.token).map(x => [x.id, x.token]));
  for (const j of list) {
    const id = j?.id;
    const tok = j?.watch_token || j?.token;
    if (id && tok) map.set(id, tok);
  }
  localWrite('tokens', [...map.entries()].slice(-64).map(([id, token]) => ({ id, token })));
}

function jobToken(id) {
  return localRead('tokens', []).find(x => x?.id === id)?.token || '';
}

function forgetJobToken(id) {
  localWrite('tokens', localRead('tokens', []).filter(x => x?.id && x.id !== id));
}

function findJobById(id) {
  return id ? (jobs.find(x => x.id === id) || null) : null;
}

function isMobileViewport() {
  return window.matchMedia('(max-width: 760px)').matches;
}

function shortGpuName(raw) {
  const s = String(raw || '').trim();
  if (!s) return 'GPU';
  if (/blackwell|6000/i.test(s)) return 'RTX 6000';
  const m = /\b(H100|A100|G4)\b/i.exec(s);
  if (m) return m[1].toUpperCase();
  return 'GPU';
}

let lastWorkerState = null;

function paintWorkerStatus(w) {
  lastWorkerState = w;
  const n = Number(w?.online_count) || 0;
  const run = Number(w?.running_jobs) || 0;
  const q = Number(w?.queued_jobs) || 0;
  const loading = Number(w?.loading_count) || 0;
  const requesting = Number(w?.requesting_count) || 0;
  const limit = Boolean(w?.runtime_limit);
  const on = Boolean(w?.online || n > 0);
  const flowOn = Boolean(flowInfo?.online || flowInfo?.video_api || flowInfo?.image_gemini || flowInfo?.image_openai);

  const credits = Number.isFinite(flowInfo?.credits) ? flowInfo.credits : null;
  const fmtCredits = credits !== null ? credits.toLocaleString('en-US') : '';
  const onlineAccts = Array.isArray(flowInfo?.accounts) ? flowInfo.accounts.filter(a => a && a.online) : [];
  const flowLabel = onlineAccts.length > 1 ? `Flow ×${onlineAccts.length}` : 'Flow';
  const gpuPill = $('gpu')?.parentElement;
  if (gpuPill) {
    const acctDetail = onlineAccts.length > 1
      ? ' [' + onlineAccts.map(a => `${a.name}: ${Number.isFinite(a.credits) ? a.credits.toLocaleString('en-US') : '?'}`).join(' / ') + ']'
      : '';
    gpuPill.title = credits !== null
      ? `Google ${flowLabel} 剩余 ${fmtCredits} Credits${acctDetail}（10 秒约 30 积分 / 15 秒约 60 积分）`
      : '';
  }

  $('gpuDot').dataset.online = (on || flowOn) ? '1' : '0';
  if (on) {
    const gpuBase = n > 1 ? `${n} 卡在线` : `${shortGpuName(w?.gpu)}`;
    $('gpu').textContent = (flowInfo?.online && credits !== null)
      ? (isMobileViewport() ? `${gpuBase} · ${fmtCredits}` : `${gpuBase} · ${fmtCredits} 积分`)
      : gpuBase;
  } else if (flowInfo?.online) {
    $('gpu').textContent = credits !== null
      ? (isMobileViewport() ? `${flowLabel} · ${fmtCredits}` : `${flowLabel} · ${fmtCredits} 积分`)
      : `${flowLabel} 在线`;
  } else if (flowInfo?.video_api || flowInfo?.image_gemini) {
    $('gpu').textContent = 'API 就绪';
  } else if (loading > 0) {
    $('gpu').textContent = 'GPU 准备中';
  } else if (requesting > 0) {
    $('gpu').textContent = '申请 GPU';
  } else if (limit) {
    $('gpu').textContent = '等待空闲卡';
  } else {
    $('gpu').textContent = '按需唤醒';
  }

  const tag = $('workerSeen');
  tag.dataset.online = (on || flowOn) ? '1' : '0';
  if (on) {
    if (run > 0) tag.textContent = n > 1 ? `${n} 卡 · ${run} 生成中` : `${run} 个生成中`;
    else if (loading > 0) tag.textContent = `${n} 卡在线 · 新卡准备中`;
    else if (q > 0) tag.textContent = 'GPU 即将接单';
    else tag.textContent = n > 1 ? `${n} 卡就绪` : 'GPU 就绪';
  } else if (flowInfo?.online) {
    tag.textContent = 'Flow 就绪';
  } else if (flowInfo?.video_api || flowInfo?.image_gemini) {
    tag.textContent = 'API 就绪';
  } else if (loading > 0) {
    tag.textContent = loading > 1 ? `${loading} 卡准备中` : 'GPU 准备中';
  } else if (requesting > 0) {
    tag.textContent = '申请 GPU 中';
  } else if (limit) {
    tag.textContent = '等待空闲卡';
  } else {
    tag.textContent = q > 0 ? '唤醒 GPU 中' : '按需唤醒';
  }
}

function showRole(value) {
  role = value;
  logged = true;
}

// ---------- Image thumbnail compression for local persistence ----------
function makeThumbDataUrl(blobOrUrl, maxEdge = 240) {
  return new Promise(resolve => {
    const img = new Image();
    let objectUrl = '';
    img.onload = () => {
      try {
        const w = img.naturalWidth || 1;
        const h = img.naturalHeight || 1;
        const scale = Math.min(1, maxEdge / Math.max(w, h));
        const cw = Math.max(1, Math.round(w * scale));
        const ch = Math.max(1, Math.round(h * scale));
        const cv = document.createElement('canvas');
        cv.width = cw;
        cv.height = ch;
        const ctx = cv.getContext('2d');
        ctx.drawImage(img, 0, 0, cw, ch);
        resolve(cv.toDataURL('image/jpeg', 0.78));
      } catch {
        resolve('');
      } finally {
        if (objectUrl) URL.revokeObjectURL(objectUrl);
      }
    };
    img.onerror = () => {
      if (objectUrl) URL.revokeObjectURL(objectUrl);
      resolve('');
    };
    if (typeof blobOrUrl === 'string') {
      img.src = blobOrUrl;
    } else {
      objectUrl = URL.createObjectURL(blobOrUrl);
      img.src = objectUrl;
    }
  });
}

// ---------- Topic tray & persistence ----------
function topicDisplayTitle(t) {
  return (t.title || '').trim() || (t.brief || '').trim().split('\n')[0].slice(0, 20) || '未命名主题';
}

function topicCoverSrc(t) {
  for (const d of t.directions || []) {
    for (const ref of d.imageJobs || []) {
      const j = findJobById(ref.id);
      if (j && j.state === 'done' && j.media_ready) return thumbUrl(j, 'sm');
    }
  }
  const firstRef = (t.refs || []).find(r => r.thumb);
  return firstRef ? firstRef.thumb : '';
}

function renderTopicTray() {
  const countEl = $('topicCount');
  if (countEl) countEl.textContent = String(topics.length);
  const toggleBtn = $('historyToggle');
  if (toggleBtn) toggleBtn.setAttribute('aria-expanded', String(trayOpen));
  const tray = $('topicTray');
  if (!tray) return;
  tray.hidden = !trayOpen;
  if (!trayOpen) return;

  const box = $('topicCards');
  const cur = currentTopic();
  box.replaceChildren(...topics.map(t => {
    const card = tx('div', '', 'topicCard' + (t.id === cur.id ? ' isCurrent' : ''));
    card.tabIndex = 0;
    card.setAttribute('role', 'button');
    card.onclick = e => {
      if (e.target.closest('.topicDel')) return;
      loadTopicIntoDom(t);
      trayOpen = false;
      renderTopicTray();
      save('本地已保存');
    };
    card.onkeydown = e => {
      if (e.key === 'Enter' || e.key === ' ') {
        e.preventDefault();
        card.click();
      }
    };

    const cover = tx('div', '', 'topicCover');
    const src = topicCoverSrc(t);
    if (src) {
      const im = document.createElement('img');
      im.src = src;
      im.alt = '';
      cover.append(im);
    } else {
      cover.textContent = '✦';
    }

    const meta = tx('div', '', 'topicMeta');
    const top = tx('div', '', 'topicMetaTop');
    top.append(tx('strong', topicDisplayTitle(t)));
    const del = tx('button', '×', 'topicDel');
    del.type = 'button';
    del.title = '删除此项目记录';
    del.setAttribute('aria-label', '删除项目 ' + topicDisplayTitle(t));
    del.onclick = e => {
      e.stopPropagation();
      if (topics.length === 1 && !t.brief && !t.directions.length && !t.refs.length) return;
      if (!confirm(`确定删除项目「${topicDisplayTitle(t)}」吗？`)) return;
      api('topics/delete', { id: t.id }).catch(() => {});
      topics = topics.filter(x => x.id !== t.id);
      if (!topics.length) topics.push(newTopic());
      if (activeTopicId === t.id) loadTopicIntoDom(topics[0]);
      renderTopicTray();
      save('');
    };
    top.append(del);

    const dirN = t.directions?.length || 0;
    const mediaN = (t.directions || []).reduce((acc, d) => acc + (d.imageJobs?.length || 0) + (d.videoJobs?.length || 0), 0);
    const refN = t.refs?.length || 0;
    const subParts = [];
    if (dirN) subParts.push(`${dirN} 个方向`);
    if (mediaN) subParts.push(`${mediaN} 个视觉`);
    if (refN) subParts.push(`${refN} 参考图`);
    if (!subParts.length) subParts.push('空白草稿');
    meta.append(top, tx('span', subParts.join(' · ')));

    card.append(cover, meta);
    return card;
  }));
}

function syncActiveTopicFromDom() {
  const t = currentTopic();
  if (studioMode === 'direct') t.directPrompt = $('prompt').value;
  else t.brief = $('prompt').value;
  if ($('styleAnchorInput')) t.styleAnchor = $('styleAnchorInput').value;
  t.kind = creationKind;
  t.videoEngine = videoEngine;
  t.imageEngine = imageEngine;
  t.aspect = imageAspect;
  t.quality = videoQuality;
  t.seconds = snapDuration(duration);
  t.updatedAt = Date.now();
}

function loadTopicIntoDom(t, resetEngine = false) {
  activeTopicId = t.id;
  creationKind = t.kind === 'image' ? 'image' : 'video';
  videoEngine = resetEngine ? 'auto' : (['auto', 'flow', 'api', 'h3'].includes(t.videoEngine) ? t.videoEngine : 'auto');
  imageEngine = resetEngine ? 'auto' : (['auto', 'flow', 'gemini', 'openai'].includes(t.imageEngine) ? t.imageEngine : 'auto');
  imageAspect = ['square', 'landscape', 'portrait'].includes(t.aspect) ? t.aspect : 'landscape';
  videoQuality = ['hd_fast', 'hd', 'fast'].includes(t.quality) ? t.quality : 'hd_fast';
  duration = snapDuration(t.seconds);
  parentId = '';
  $('prompt').value = studioMode === 'direct' ? (t.directPrompt || '') : (t.brief || '');
  if ($('styleAnchorInput')) $('styleAnchorInput').value = t.styleAnchor || '';
  openSteerDirs.clear();
  steerDrafts.clear();
  paintRefs();
  paintMode();
  paintReply();
  durations();
  syncComposerMeta();
  renderExploreStage();
  renderTopicTray();
}

function setStudioMode(nextMode, persist = true) {
  const normalized = nextMode === 'direct' ? 'direct' : 'pitch';
  const prev = studioMode;
  if (prev !== normalized) {
    const t = currentTopic();
    if (prev === 'direct') t.directPrompt = $('prompt').value;
    else t.brief = $('prompt').value;
    studioMode = normalized;
    $('prompt').value = studioMode === 'direct' ? (t.directPrompt || '') : (t.brief || '');
  } else {
    studioMode = normalized;
  }
  if (persist) localWrite('studio-mode', studioMode);
  if ($('desk')) $('desk').dataset.mode = studioMode;
  if ($('modePitchTab')) $('modePitchTab').setAttribute('aria-selected', String(studioMode === 'pitch'));
  if ($('modeDirectTab')) $('modeDirectTab').setAttribute('aria-selected', String(studioMode === 'direct'));
  paintMode();
  paintReply();
  syncComposerMeta();
  renderExploreStage();
  renderShots();
}

// ---------- Engine picker & composer controls ----------
function paintEnginePicker() {
  const box = $('engineOptions');
  if (!box) return;
  const isImage = studioMode === 'direct' && creationKind === 'image';
  const opts = isImage ? IMAGE_ENGINE_OPTS : VIDEO_ENGINE_OPTS;
  const cur = isImage ? imageEngine : videoEngine;
  box.replaceChildren(...opts.map(opt => {
    const on = engineAvailable(isImage ? 'image' : 'video', opt.value);
    const lbl = document.createElement('label');
    if (!on) lbl.className = 'isOffline';
    const creditSuffix = (opt.value === 'flow' && Number.isFinite(flowInfo?.credits)) ? ` · 剩余 ${flowInfo.credits.toLocaleString('en-US')} 积分` : '';
    lbl.title = opt.sub + creditSuffix + (on ? '' : '（当前未就绪）');
    const inp = document.createElement('input');
    inp.type = 'radio';
    inp.name = 'engineChoice';
    inp.value = opt.value;
    inp.checked = opt.value === cur;
    inp.onchange = () => {
      if (isImage) imageEngine = opt.value;
      else videoEngine = opt.value;
      paintMode();
      renderExploreStage(true);
      changed();
    };
    const wrap = tx('span', '', 'engineOptText');
    const dot = tx('i', '', 'engDot');
    dot.dataset.on = on ? '1' : '0';
    wrap.append(dot, tx('span', opt.label));
    lbl.append(inp, wrap);
    return lbl;
  }));

  const hint = $('engineHint');
  if (!hint) return;
  let warn = '';
  if (studioMode === 'direct' && !isImage && parentId) {
    warn = '续拍固定使用 H3 GPU。';
  } else if (cur !== 'auto' && !engineAvailable(isImage ? 'image' : 'video', cur)) {
    const label = opts.find(o => o.value === cur)?.label || cur;
    warn = `${label} 当前未就绪，可切换「自动」或其他引擎。`;
  }
  hint.textContent = warn;
  hint.hidden = !warn;
}

const refUse = () => document.querySelector('[name=refUse]:checked')?.value || 'frame';

function paintMode() {
  const isPitch = studioMode === 'pitch';
  const image = !isPitch && creationKind === 'image';
  const topicRefs = currentTopic().refs || [];
  paintEnginePicker();
  const usesH3 = !isPitch && !image && (Boolean(parentId) || videoEngine === 'h3' || (videoEngine === 'auto' && !flowInfo?.online && !flowInfo?.video_api));

  if ($('kindSeg')) $('kindSeg').hidden = isPitch;
  $('videoDuration').hidden = isPitch || image;
  if ($('videoQuality')) $('videoQuality').hidden = isPitch || image || !usesH3;
  $('imageCanvas').hidden = isPitch || !image;
  $('refBox').hidden = !isPitch && Boolean(parentId);
  $('refUse').hidden = isPitch || image || !topicRefs.length || Boolean(parentId) || videoEngine === 'h3';
  if ($('exploreBtn')) $('exploreBtn').hidden = !isPitch;
  if ($('submit')) $('submit').hidden = isPitch;
  if ($('workLibrary')) $('workLibrary').hidden = isPitch;

  const promptEl = $('prompt');
  if (promptEl) {
    promptEl.placeholder = isPitch
      ? '输入客户需求、产品卖点或创意想法，流式发散破局方向…'
      : (image ? '直接描述静态画面主体、构图、光影与材质…' : '直接描述画面内容、运镜轨迹与环境声…');
  }

  for (const el of document.querySelectorAll('[name=creationKind]')) el.checked = el.value === creationKind;
  for (const el of document.querySelectorAll('[name=imageAspect]')) el.checked = el.value === imageAspect;
  for (const el of document.querySelectorAll('[name=videoQuality]')) el.checked = el.value === videoQuality;

  const submitBtn = $('submit');
  if (submitBtn && !submitBtn.dataset.busy) {
    submitBtn.textContent = image ? '生成图片' : '生成视频';
  }
}

function paintRefs() {
  const box = $('refThumbs');
  const list = currentTopic().refs || [];
  box.replaceChildren(...list.map((r, i) => {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'refThumb';
    b.title = '点击移除这张素材图';
    if (r.thumb) {
      const im = document.createElement('img');
      im.src = r.thumb;
      im.alt = '素材图 ' + (i + 1);
      b.append(im);
    } else {
      const span = tx('span', `图${i + 1}`, 'micro');
      span.style.padding = '12px 10px';
      span.style.display = 'inline-block';
      b.append(span);
    }
    b.onclick = () => {
      currentTopic().refs.splice(i, 1);
      paintRefs();
      paintMode();
      renderTopicTray();
      changed();
    };
    return b;
  }));
}

function prepareUploadFile(file) {
  // Keep <=4MB originals untouched; shrink larger phone photos to 2560px JPEG for fast mobile upload, falling back to raw file up to 32MB.
  if (!file || file.size <= 4 * 1024 * 1024) return Promise.resolve(file);
  return new Promise(resolve => {
    const img = new Image();
    const url = URL.createObjectURL(file);
    const done = out => {
      URL.revokeObjectURL(url);
      resolve(out && out.size > 0 && out.size < file.size ? out : file);
    };
    img.onload = () => {
      try {
        const w = img.naturalWidth || 1;
        const h = img.naturalHeight || 1;
        const scale = Math.min(1, 2560 / Math.max(w, h));
        const cv = document.createElement('canvas');
        cv.width = Math.max(1, Math.round(w * scale));
        cv.height = Math.max(1, Math.round(h * scale));
        const ctx = cv.getContext('2d');
        if (!ctx) return done(file);
        ctx.drawImage(img, 0, 0, cv.width, cv.height);
        cv.toBlob(blob => done(blob || file), 'image/jpeg', 0.9);
      } catch {
        done(file);
      }
    };
    img.onerror = () => done(file);
    img.src = url;
  });
}

async function addRefs(files) {
  const topic = currentTopic();
  const validFiles = [...files].filter(f => f && (/^image\/(png|jpeg)$/.test(f.type || '') || /\.(png|jpe?g)$/i.test(f.name || '')));
  if (!validFiles.length) {
    showFormMsg('请上传 PNG 或 JPG 格式的图片。', 3500);
    return;
  }
  try {
    const maxN = 7;
    const maxBytes = 32 * 1024 * 1024;
    for (let i = 0; i < validFiles.length; i++) {
      const f = validFiles[i];
      if (topic.refs.length >= maxN) throw new Error('单个主题最多投喂 7 张素材图');
      if (f.size > maxBytes) throw new Error('单张参考图需小于 32 MB');
      showFormMsg(validFiles.length > 1 ? `正在上传参考图（${i + 1}/${validFiles.length}）…` : '正在上传参考图…', 15000);
      const [payload, thumb] = await Promise.all([
        prepareUploadFile(f),
        makeThumbDataUrl(f, 240)
      ]);
      const res = await fetch('api/upload', { method: 'POST', credentials: 'same-origin', body: payload });
      const data = await readJson(res, '上传失败');
      topic.refs.push({ id: data.id, thumb });
    }
    showFormMsg('', 0);
    changed();
  } catch (e) {
    showFormMsg(e.message, 5000);
  }
  paintRefs();
  paintMode();
  renderTopicTray();
}

async function addRefFromJob(j) {
  if (!j || jobKind(j) !== 'image' || !j.media_ready) return;
  const topic = currentTopic();
  try {
    if (topic.refs.length >= 7) throw new Error('当前主题参考图已达 7 张上限，请先点击上方缩略图移除不需要的图');
    const tok = j.watch_token || jobToken(j.id);
    const [data, thumb] = await Promise.all([
      api('refs/from-job', { job_id: j.id, ...(tok ? { watch_token: tok } : {}) }),
      makeThumbDataUrl(mediaUrl(j), 240)
    ]);
    topic.refs.push({ id: data.id, thumb: thumb || mediaUrl(j) });
    paintRefs();
    paintMode();
    renderTopicTray();
    changed();
    showFormMsg('已将该图片加入当前主题参考图，可用于发散创意、图生图或图生视频。', 4500);
    $('refBox').scrollIntoView({ behavior: 'smooth', block: 'center' });
  } catch (e) {
    showJobsMsg(e.message);
  }
}

function attachImageJobToDirection(j) {
  const topic = currentTopic();
  if (!topic.directions.length) {
    showJobsMsg('当前主题还没有发散方向，请先切换到「创意提案」发散方向。', 4000);
    return;
  }
  const target = topic.directions.find(d => d.starred) || topic.directions[0];
  const tok = j.watch_token || jobToken(j.id) || '';
  if (!target.imageJobs.some(x => x.id === j.id)) {
    target.imageJobs.push({ id: j.id, token: tok });
  }
  setStudioMode('pitch');
  changed();
  renderExploreStage();
  renderTopicTray();
  showFormMsg(`已将该概念图挂入方向「${target.title}」。`, 4000);
  $('exploreStage').scrollIntoView({ behavior: 'smooth', block: 'start' });
}

function startTopicFromJob(j) {
  const brief = (j.brief || j.prompt || '').trim();
  const fresh = newTopic({
    title: brief.slice(0, 18),
    brief,
    kind: jobKind(j),
    videoEngine: 'auto',
    imageEngine: 'auto',
    aspect: inferAspectFromJob(j),
    quality: videoQuality,
    seconds: jobKind(j) === 'image' ? 15 : snapDuration(j.seconds)
  });
  topics.unshift(fresh);
  setStudioMode('pitch');
  loadTopicIntoDom(fresh, true);
  save('已新建主题');
  showFormMsg('已用该作品的创意新建主题，点击「发散破局方向」即可延伸更多方案。', 4500);
  $('desk').scrollIntoView({ behavior: 'smooth', block: 'start' });
}

function durations() {
  duration = snapDuration(duration);
  $('duration').value = duration;
  $('durationText').textContent = duration + 's';
  $('duration').setAttribute('aria-valuetext', duration + ' 秒');
  for (const btn of $('durationStops').children) {
    btn.setAttribute('aria-pressed', String(Number(btn.dataset.sec) === duration));
  }
}

function syncComposerMeta() {
  const len = $('prompt').value.length;
  $('count').textContent = len + ' / 8000';
  $('clearPrompt').hidden = !len && !parentId;
}

function showFormMsg(text, autoHideMs = 0) {
  clearTimeout(msgTimer);
  $('workMsg').textContent = text || '';
  if (text && autoHideMs > 0) {
    msgTimer = setTimeout(() => {
      if ($('workMsg').textContent === text) $('workMsg').textContent = '';
    }, autoHideMs);
  }
}

function showJobsMsg(text, autoHideMs = 4500) {
  const el = $('jobsMsg');
  if (!el) return;
  clearTimeout(jobsMsgTimer);
  el.textContent = text || '';
  if (text && autoHideMs > 0) {
    jobsMsgTimer = setTimeout(() => {
      if (el.textContent === text) el.textContent = '';
    }, autoHideMs);
  }
}

// ---------- Creative Exploration & Branching Tree (Parallel Streaming) ----------
function updateStreamBar() {
  const bar = $('streamBar');
  if (!bar) return;
  const active = [...streamTasks.values()];
  if (!active.length) {
    bar.hidden = true;
    return;
  }
  bar.hidden = false;
  const earliest = Math.min(...active.map(s => s.startedAt));
  const elapsed = Math.max(0, Math.floor((Date.now() - earliest) / 1000));
  const msg = active.length > 1
    ? `正在并行流式生成 ${active.length} 路创意方向…`
    : (active[0].status || '正在流式生成创意方向…');
  if ($('streamText')) $('streamText').textContent = msg;
  if ($('streamElapsed')) $('streamElapsed').textContent = `${elapsed}s`;
}

function buildStreamingCard(item, idx, isLast) {
  const card = tx('article', '', 'angleCard isStreaming');
  const head = tx('div', '', 'angleHead');
  const tags = tx('div', '', 'angleTags');
  tags.append(tx('span', item.tag || `方向 ${idx + 1}`, 'angleTag'));
  if (item.recommended_seconds) tags.append(tx('span', `${item.recommended_seconds}s`, 'angleSec'));
  head.append(tags, tx('span', isLast ? '生成中…' : '已成型', 'streamBadge'));
  card.append(head);

  if (item.title) {
    const h = tx('h4', item.title, 'angleTitle' + (isLast && !item.why_unexpected ? ' streamCaret' : ''));
    card.append(h);
  } else {
    const sk = tx('div', '', 'streamSkelLine');
    sk.style.width = '68%';
    sk.style.height = '18px';
    card.append(sk);
  }

  if (item.why_unexpected) {
    card.append(tx('p', item.why_unexpected, 'angleWhy' + (isLast && !item.visual_metaphor ? ' streamCaret' : '')));
  } else if (item.title) {
    const sk = tx('div', '', 'streamSkelLine');
    sk.style.width = '92%';
    card.append(sk);
  }

  if (item.visual_metaphor || item.hook_line) {
    const vBox = tx('div', '', 'angleVisualBox');
    if (item.visual_metaphor) {
      vBox.append(tx('p', item.visual_metaphor, 'angleVisual' + (isLast && !item.hook_line ? ' streamCaret' : '')));
    }
    if (item.hook_line) {
      vBox.append(tx('blockquote', `“${item.hook_line}”`, 'angleHook' + (isLast ? ' streamCaret' : '')));
    }
    card.append(vBox);
  } else if (item.why_unexpected) {
    const sk = tx('div', '', 'streamSkelLine');
    sk.style.width = '84%';
    card.append(sk);
  }
  return card;
}

function renderStreamingPreview() {
  if (!streamTasks.size || studioMode !== 'pitch') return;
  const topic = currentTopic();
  const stage = $('exploreStage');
  const tree = $('branchTree');
  stage.hidden = false;
  updateStreamBar();

  const diagBar = $('diagnosisBar');
  const rootTask = streamTasks.get('root');
  if (rootTask) {
    const p = rootTask.partial || {};
    const showDiag = Boolean(p.topic_title || p.diagnosis || p.style_anchor || topic.diagnosis || topic.directions.length);
    if (diagBar) diagBar.hidden = !showDiag;
    if (showDiag) {
      $('topicHeading').textContent = p.topic_title || topicDisplayTitle(topic);
      const diagText = p.diagnosis || topic.diagnosis || '';
      $('diagnosisText').textContent = diagText;
      $('diagnosisText').hidden = !diagText;
      $('diagnosisText').classList.toggle('streamCaret', Boolean(p.diagnosis && !(p.directions && p.directions.length)));
      if ($('styleAnchorInput') && p.style_anchor && document.activeElement !== $('styleAnchorInput')) {
        $('styleAnchorInput').value = p.style_anchor;
      }
    }
  } else if (diagBar) {
    diagBar.hidden = false;
  }

  for (const task of streamTasks.values()) {
    const p = task.partial || {};
    const dirs = Array.isArray(p.directions) && p.directions.length
      ? p.directions
      : [{ tag: '构思中', title: '', why_unexpected: '' }];

    const streamBox = tx('div', '', 'branchGrid');
    streamBox.dataset.streamGrid = '1';
    dirs.forEach((item, idx) => {
      streamBox.append(buildStreamingCard(item, idx, idx === dirs.length - 1));
    });

    if (task.parentId) {
      const parentCard = tree.querySelector(`.angleCard[data-dir-id="${task.parentId}"]`);
      let container = tree.querySelector(`[data-stream-branch="${task.parentId}"]`);
      if (!container) {
        container = tx('div', '', 'branchChildren');
        container.dataset.streamBranch = task.parentId;
        const existingSub = tree.querySelector(`[data-branch-of="${task.parentId}"]`);
        if (existingSub) {
          existingSub.append(container);
        } else if (parentCard && parentCard.parentElement) {
          parentCard.parentElement.after(container);
        } else {
          tree.append(container);
        }
      }
      const parentDir = topic.directions.find(d => d.id === task.parentId);
      container.replaceChildren(
        tx('div', `↳ 正在延展「${parentDir?.title || '该方向'}」…`, 'branchCrumb'),
        streamBox
      );
      if (!task.scrolled) {
        task.scrolled = true;
        container.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
      }
    } else {
      let holder = tree.querySelector('[data-stream-root="1"]');
      if (!holder) {
        holder = tx('div', '', 'branchGroup');
        holder.dataset.streamRoot = '1';
        if (topic.directions.length) tree.append(holder);
        else tree.replaceChildren(holder);
      }
      holder.replaceChildren(streamBox);
      if (!task.scrolled) {
        task.scrolled = true;
        stage.scrollIntoView({ behavior: 'smooth', block: 'start' });
      }
    }
  }
}

async function consumeInspireStream(payload, onEvent) {
  const res = await fetch('api/inspire', {
    method: 'POST',
    credentials: 'same-origin',
    cache: 'no-store',
    headers: {
      'Content-Type': 'application/json',
      'Accept': 'application/x-ndjson'
    },
    body: JSON.stringify(payload)
  });
  const ctype = (res.headers.get('Content-Type') || '').toLowerCase();
  if (!res.ok) {
    let errMsg = '创意发散请求未成功，请稍后重试。';
    try {
      const data = await res.json();
      if (data?.error) errMsg = data.error;
    } catch {}
    throw new Error(errMsg);
  }
  if (!ctype.includes('ndjson') || !res.body) {
    return await res.json();
  }
  const reader = res.body.getReader();
  const dec = new TextDecoder();
  let buf = '';
  let finalData = null;
  while (true) {
    const { value, done } = await reader.read();
    if (value) buf += dec.decode(value, { stream: !done });
    let nl;
    while ((nl = buf.indexOf('\n')) >= 0) {
      const line = buf.slice(0, nl).trim();
      buf = buf.slice(nl + 1);
      if (!line) continue;
      let ev;
      try { ev = JSON.parse(line); } catch { continue; }
      if (ev.type === 'error') throw new Error(ev.error || '创意发散中断，请重试。');
      if (ev.type === 'done') finalData = ev.data || ev;
      else if (onEvent) onEvent(ev);
    }
    if (done) break;
  }
  if (buf.trim()) {
    try {
      const ev = JSON.parse(buf.trim());
      if (ev.type === 'error') throw new Error(ev.error || '创意发散中断，请重试。');
      if (ev.type === 'done') finalData = ev.data || ev;
    } catch {}
  }
  if (!finalData) throw new Error('创意流式输出未完整结束，请重试。');
  return finalData;
}

async function exploreDirections(parentDir = null, steerText = '') {
  const taskKey = parentDir ? parentDir.id : 'root';
  if (streamTasks.has(taskKey)) return;
  if (studioMode !== 'pitch') setStudioMode('pitch');
  const topic = currentTopic();
  const brief = $('prompt').value.trim();
  const refIds = (topic.refs || []).map(r => r.id).slice(0, 4);
  if (!brief && !parentDir && !refIds.length) {
    showFormMsg('先输入客户需求、主题或上传参考图。', 3500);
    $('prompt').focus();
    return;
  }

  const busyKey = parentDir ? 'branch:' + parentDir.id : 'root';
  busyDirActions.add(busyKey);
  const task = {
    key: taskKey,
    parentId: parentDir ? parentDir.id : '',
    status: parentDir ? `正在沿「${parentDir.title.slice(0, 14)}」深挖细分方向…` : '正在分析需求并构思破局切口…',
    startedAt: Date.now(),
    partial: null,
    scrolled: false
  };
  streamTasks.set(taskKey, task);
  if (!streamTickTimer) streamTickTimer = setInterval(updateStreamBar, 1000);

  const mainBtn = $('exploreBtn');
  const moreBtn = $('exploreMoreBtn');
  if (!parentDir) {
    if (mainBtn) {
      mainBtn.disabled = true;
      mainBtn.dataset.busy = '1';
      mainBtn.textContent = '流式发散中…';
    }
    if (moreBtn) moreBtn.disabled = true;
  } else {
    renderExploreStage();
  }
  renderStreamingPreview();

  try {
    const existingTitles = (topic.directions || []).map(d => d.title).filter(Boolean).slice(-24);
    const payload = {
      brief,
      style: ($('styleAnchorInput')?.value || topic.styleAnchor || '').trim(),
      refs: refIds,
      existing_titles: existingTitles,
      ...(steerText ? { steer: steerText.trim() } : {}),
      ...(parentDir ? {
        parent_angle: {
          title: parentDir.title,
          why_unexpected: parentDir.why_unexpected,
          visual_metaphor: parentDir.visual_metaphor,
          hook_line: parentDir.hook_line
        }
      } : {})
    };
    const res = await consumeInspireStream(payload, ev => {
      if (!streamTasks.has(taskKey)) return;
      if (ev.type === 'status' && ev.message) {
        task.status = ev.message;
        updateStreamBar();
      } else if (ev.type === 'partial' && ev.data) {
        task.partial = ev.data;
        const n = Array.isArray(ev.data.directions) ? ev.data.directions.length : 0;
        if (n > 0) {
          task.status = parentDir
            ? `正在流式生成「${parentDir.title.slice(0, 10)}」第 ${n} 个子方向…`
            : `已锁定破局切口，正在流式输出第 ${n} 个创意方向…`;
        } else if (ev.data.diagnosis) {
          task.status = '已产出避坑诊断与视觉基调，即将生成方向卡片…';
        }
        renderStreamingPreview();
      }
    });
    if (!parentDir) {
      if (res.topic_title && !topic.title) topic.title = res.topic_title;
      else if (res.topic_title && !topic.directions.length) topic.title = res.topic_title;
      if (res.diagnosis) topic.diagnosis = res.diagnosis;
      if (res.style_anchor && !topic.styleAnchor) {
        topic.styleAnchor = res.style_anchor;
        if ($('styleAnchorInput')) $('styleAnchorInput').value = res.style_anchor;
      }
    }
    const created = (res.directions || []).map(item => newDirection({
      ...item,
      parentId: parentDir ? parentDir.id : ''
    }));
    if (!created.length) throw new Error('未能产出新的创意方向，请再试一次。');
    topic.directions.push(...created);
    if (parentDir) {
      openSteerDirs.delete(parentDir.id);
      steerDrafts.delete(parentDir.id);
    }
    streamTasks.delete(taskKey);
    changed();
    renderExploreStage();
    renderTopicTray();
    showFormMsg(
      parentDir
        ? `已延展 ${created.length} 个子方向。`
        : `已生成 ${created.length} 个创意方向。`,
      3500
    );
    if (parentDir) {
      const branchEl = document.querySelector(`[data-branch-of="${parentDir.id}"]`);
      if (branchEl) branchEl.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    } else {
      $('exploreStage').scrollIntoView({ behavior: 'smooth', block: 'start' });
    }
  } catch (e) {
    streamTasks.delete(taskKey);
    showFormMsg(e.message || '创意发散失败，请重试。', 6000);
  } finally {
    streamTasks.delete(taskKey);
    busyDirActions.delete(busyKey);
    if (!streamTasks.size) {
      clearInterval(streamTickTimer);
      streamTickTimer = null;
    }
    updateStreamBar();
    if (!streamTasks.has('root')) {
      if (mainBtn) {
        mainBtn.disabled = false;
        delete mainBtn.dataset.busy;
        mainBtn.textContent = '✦ 发散破局方向';
      }
      if (moreBtn) moreBtn.disabled = false;
    }
    renderExploreStage();
  }
}

async function batchGenerateImages() {
  const topic = currentTopic();
  const dirs = topic.directions || [];
  if (!dirs.length) return;
  const starred = dirs.filter(d => d.starred);
  const pool = starred.length ? starred : dirs.filter(d => !d.parentId);
  const targets = (pool.length ? pool : dirs).filter(d => {
    if (busyDirActions.has('img:' + d.id)) return false;
    return !(d.imageJobs || []).some(ref => {
      const j = findJobById(ref.id);
      return j && (j.state === 'done' || isActiveState(j.state));
    });
  }).slice(0, 6);
  if (!targets.length) {
    showFormMsg('当前方向都已有概念图或在生成中。', 3000);
    return;
  }
  const btn = $('batchImagesBtn');
  if (btn) { btn.disabled = true; btn.textContent = `并行提交 (${targets.length})…`; }
  try {
    await Promise.all(targets.map(d => generateDirectionImage(d)));
    showFormMsg(`已并行提交 ${targets.length} 张概念图，Flow 与 API 通道将同时渲染。`, 4500);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '批量出图'; }
  }
}

async function generateDirectionImage(dir) {
  const key = 'img:' + dir.id;
  if (busyDirActions.has(key)) return;
  const topic = currentTopic();
  const basePrompt = (dir.image_prompt || dir.visual_metaphor || dir.title || '').trim();
  if (!basePrompt) {
    showFormMsg('这个方向缺少画面描述。', 3500);
    return;
  }
  const fullPrompt = combineWithStyle(topic.styleAnchor, basePrompt).slice(0, 8000);
  const aspect = inferAspectFromStyle(topic.styleAnchor + ' ' + basePrompt) || imageAspect;
  const refIds = (topic.refs || []).map(r => r.id).slice(0, 4);

  busyDirActions.add(key);
  patchExploreMediaOnly();
  renderExploreStage(true);
  try {
    let r;
    let droppedExpiredRefs = false;
    try {
      r = await api('create', {
        prompt: fullPrompt,
        kind: 'image',
        direct: true,
        engine: imageEngine,
        aspect,
        seconds: 0,
        ...(refIds.length ? { refs: refIds } : {}),
        request_id: crypto.randomUUID()
      });
    } catch (err) {
      if (refIds.length && String(err?.message || '').includes('参考图无效或已过期')) {
        droppedExpiredRefs = true;
        r = await api('create', {
          prompt: fullPrompt,
          kind: 'image',
          direct: true,
          engine: imageEngine,
          aspect,
          seconds: 0,
          request_id: crypto.randomUUID()
        });
      } else {
        throw err;
      }
    }
    rememberJobs([r.job]);
    dir.imageJobs.push({ id: r.job.id, token: r.job.watch_token || '' });
    changed();
    setWorkKind('image', true);
    showFormMsg(
      droppedExpiredRefs
        ? `原参考图已超过有效期，已按文字描述为「${dir.title}」提交概念图生成。`
        : `已为「${dir.title}」提交概念图，生成后将直接展示在方向卡片中。`,
      5000
    );
    watchJob(r.job);
    await refresh();
  } catch (e) {
    showFormMsg(e.message, 5500);
  } finally {
    busyDirActions.delete(key);
    renderExploreStage(true);
  }
}

async function generateDirectionVideo(dir, specificImgJob = null) {
  const key = 'vid:' + dir.id;
  if (busyDirActions.has(key)) return;
  const topic = currentTopic();
  const basePrompt = (dir.video_prompt || dir.visual_metaphor || dir.title || '').trim();
  if (!basePrompt) {
    showFormMsg('这个方向缺少动态画面描述。', 3500);
    return;
  }
  const fullPrompt = combineWithStyle(topic.styleAnchor, basePrompt).slice(0, 8000);
  const sec = dir.recommended_seconds === 10 ? 10 : 15;

  busyDirActions.add(key);
  renderExploreStage(true);
  try {
    let frameId = '';
    const candidateImg = specificImgJob || (() => {
      for (const ref of [...(dir.imageJobs || [])].reverse()) {
        const j = findJobById(ref.id);
        if (j && j.state === 'done' && j.media_ready) return j;
      }
      return null;
    })();

    if (candidateImg && videoEngine !== 'h3') {
      const tok = candidateImg.watch_token || jobToken(candidateImg.id);
      try {
        const refRes = await api('refs/from-job', { job_id: candidateImg.id, ...(tok ? { watch_token: tok } : {}) });
        frameId = refRes.id;
      } catch {
        frameId = '';
      }
    }

    const r = await api('create', {
      prompt: fullPrompt,
      kind: 'video',
      engine: videoEngine,
      quality: videoQuality,
      precision: modelMode,
      seconds: sec,
      shots: [{ seconds: sec, prompt: fullPrompt, ...(frameId ? { frame: frameId } : {}) }],
      request_id: crypto.randomUUID()
    });
    rememberJobs([r.job]);
    dir.videoJobs.push({ id: r.job.id, token: r.job.watch_token || '' });
    changed();
    setWorkKind('video', true);
    showFormMsg(
      frameId
        ? `已基于概念帧为「${dir.title}」提交 ${sec} 秒动态样片！`
        : `已为「${dir.title}」提交 ${sec} 秒动态样片！`,
      5000
    );
    watchJob(r.job);
    await refresh();
  } catch (e) {
    showFormMsg(e.message, 5500);
  } finally {
    busyDirActions.delete(key);
    renderExploreStage(true);
  }
}

function makeTileKey(kind, refId, j, extra = '') {
  return `${kind}:${refId}:${j ? `${j.state}:${j.media_ready ? 1 : 0}:${j.progress || 0}:${j.message || ''}` : 'sync'}:${extra}`;
}

function buildDirectionMedia(dir, prevMedia = null) {
  const wrap = tx('div', '', 'cardMedia');
  wrap.dataset.dirMedia = dir.id;
  const imgList = dir.imageJobs || [];
  const vidList = dir.videoJobs || [];
  if (!imgList.length && !vidList.length) return null;

  const reusable = new Map();
  if (prevMedia) {
    for (const el of prevMedia.querySelectorAll('.mediaTile[data-tile-key]')) {
      reusable.set(el.dataset.tileKey, el);
    }
  }
  const sigParts = [];

  for (let idx = 0; idx < imgList.length; idx++) {
    const ref = imgList[idx];
    const j = findJobById(ref.id);
    const tKey = makeTileKey('img', ref.id, j, `${videoEngine === 'h3' ? 'h3' : 'v'}:${busyDirActions.has('vid:' + dir.id) ? 1 : 0}:${idx}`);
    sigParts.push(tKey);
    if (reusable.has(tKey)) {
      wrap.append(reusable.get(tKey));
      continue;
    }
    const tile = tx('div', '', 'mediaTile');
    tile.dataset.tileKey = tKey;
    if (j && j.state === 'done' && j.media_ready) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'mediaThumbBtn';
      btn.title = '点击放大查看概念图';
      const im = document.createElement('img');
      im.src = thumbUrl(j, 'sm');
      im.loading = 'lazy';
      im.decoding = 'async';
      im.alt = dir.title + ' 概念图';
      im.dataset.jobId = j.id;
      im.onerror = () => {
        if (im.dataset.fb) return;
        im.dataset.fb = '1';
        im.src = mediaUrl(j);
      };
      btn.append(im);
      btn.onclick = () => openPreview(j);

      const foot = tx('div', '', 'mediaTileFoot');
      foot.append(tx('span', '概念帧', 'micro'));
      const acts = tx('span', '');
      acts.style.display = 'inline-flex';
      acts.style.gap = '4px';
      acts.style.alignItems = 'center';
      if (videoEngine !== 'h3') {
        const animBtn = tx('button', busyDirActions.has('vid:' + dir.id) ? '提交中…' : '▶ 拉动样片', 'mediaTileBtn');
        animBtn.type = 'button';
        animBtn.disabled = busyDirActions.has('vid:' + dir.id);
        animBtn.title = '以这张概念帧为首帧生成动态样片';
        animBtn.onclick = () => generateDirectionVideo(dir, j);
        acts.append(animBtn);
      }
      const rm = tx('button', '×', 'topicDel');
      rm.type = 'button';
      rm.title = '从卡片移除';
      rm.onclick = () => {
        dir.imageJobs.splice(idx, 1);
        changed();
        renderExploreStage(false);
        renderTopicTray();
      };
      acts.append(rm);
      foot.append(acts);
      tile.append(btn, foot);
    } else {
      const pend = tx('div', '', 'mediaPending');
      const st = j ? (states[j.state] || j.state) : '同步中';
      const detail = j?.state === 'failed'
        ? (j.message || '生成未完成')
        : j?.state === 'running'
          ? `生成概念图中${j.progress ? ' ' + j.progress + '%' : '…'}`
          : (j?.message || `概念图 · ${st}`);
      pend.append(tx('span', detail));
      const foot = tx('div', '', 'mediaTileFoot');
      foot.append(tx('span', '概念帧', 'micro'));
      const acts = tx('span', '');
      acts.style.display = 'inline-flex';
      acts.style.gap = '4px';
      acts.style.alignItems = 'center';
      if (j?.state === 'failed') {
        const retryBtn = tx('button', '重试', 'mediaTileBtn');
        retryBtn.type = 'button';
        retryBtn.onclick = () => {
          dir.imageJobs.splice(idx, 1);
          generateDirectionImage(dir);
        };
        acts.append(retryBtn);
      }
      const rm = tx('button', '×', 'topicDel');
      rm.type = 'button';
      rm.title = '移除记录';
      rm.onclick = () => {
        dir.imageJobs.splice(idx, 1);
        changed();
        renderExploreStage(false);
      };
      acts.append(rm);
      foot.append(acts);
      tile.append(pend, foot);
    }
    wrap.append(tile);
  }

  for (let idx = 0; idx < vidList.length; idx++) {
    const ref = vidList[idx];
    const j = findJobById(ref.id);
    const tKey = makeTileKey('vid', ref.id, j, String(idx));
    sigParts.push(tKey);
    if (reusable.has(tKey)) {
      wrap.append(reusable.get(tKey));
      continue;
    }
    const tile = tx('div', '', 'mediaTile');
    tile.dataset.tileKey = tKey;
    if (j && j.state === 'done' && j.media_ready) {
      const posterWrap = tx('div', '', 'mediaVideoPoster');
      const poster = document.createElement('img');
      poster.src = thumbUrl(j, 'sm');
      poster.loading = 'lazy';
      poster.decoding = 'async';
      poster.alt = '';
      poster.onerror = () => poster.remove();
      const play = tx('button', `▶ 播放样片 · ${j.seconds || dir.recommended_seconds}秒`, 'mediaVideoBadge');
      play.type = 'button';
      play.onclick = () => openPreview(j);
      bindHoverWarm(posterWrap, j);
      posterWrap.append(poster, play);
      const foot = tx('div', '', 'mediaTileFoot');
      foot.append(tx('span', j.gpu || '动态样片', 'micro'));
      const acts = tx('span', '');
      acts.style.display = 'inline-flex';
      acts.style.gap = '6px';
      acts.style.alignItems = 'center';
      const rawUrl = mediaUrl(j);
      if (canShareMediaFile(false)) {
        const sv = tx('button', '存相册', 'mediaTileBtn');
        sv.type = 'button';
        sv.onclick = () => saveMediaToPhotos(j, sv, m => showFormMsg(m, 6500));
        acts.append(sv);
      } else {
        const dl = tx('a', '下载', 'mediaTileBtn');
        dl.href = rawUrl + (rawUrl.includes('?') ? '&' : '?') + 'download=1';
        dl.download = `映室-${dir.title.slice(0, 12)}-${j.id.slice(0, 6)}.mp4`;
        acts.append(dl);
      }
      const rm = tx('button', '×', 'topicDel');
      rm.type = 'button';
      rm.title = '从卡片移除';
      rm.onclick = () => {
        dir.videoJobs.splice(idx, 1);
        changed();
        renderExploreStage(false);
        renderTopicTray();
      };
      acts.append(rm);
      foot.append(acts);
      tile.append(posterWrap, foot);
    } else {
      const pend = tx('div', '', 'mediaPending');
      const st = j ? (states[j.state] || j.state) : '同步中';
      const detail = j?.state === 'failed'
        ? (j.message || '样片未完成')
        : j?.state === 'running'
          ? `生成样片中${j.progress ? ' ' + j.progress + '%' : '…'}`
          : (j?.message || `动态样片 · ${st}`);
      pend.append(tx('span', detail));
      const foot = tx('div', '', 'mediaTileFoot');
      foot.append(tx('span', `${dir.recommended_seconds}秒样片`, 'micro'));
      const acts = tx('span', '');
      acts.style.display = 'inline-flex';
      acts.style.gap = '4px';
      acts.style.alignItems = 'center';
      if (j?.state === 'failed') {
        const retryBtn = tx('button', '重试', 'mediaTileBtn');
        retryBtn.type = 'button';
        retryBtn.onclick = () => {
          dir.videoJobs.splice(idx, 1);
          generateDirectionVideo(dir);
        };
        acts.append(retryBtn);
      }
      const rm = tx('button', '×', 'topicDel');
      rm.type = 'button';
      rm.title = '移除记录';
      rm.onclick = () => {
        dir.videoJobs.splice(idx, 1);
        changed();
        renderExploreStage(false);
      };
      acts.append(rm);
      foot.append(acts);
      tile.append(pend, foot);
    }
    wrap.append(tile);
  }

  wrap.dataset.mediaSig = sigParts.join('|');
  return wrap;
}

function dirMediaSig(dir) {
  const parts = [];
  (dir.imageJobs || []).forEach((ref, idx) => {
    parts.push(makeTileKey('img', ref.id, findJobById(ref.id), `${videoEngine === 'h3' ? 'h3' : 'v'}:${busyDirActions.has('vid:' + dir.id) ? 1 : 0}:${idx}`));
  });
  (dir.videoJobs || []).forEach((ref, idx) => {
    parts.push(makeTileKey('vid', ref.id, findJobById(ref.id), String(idx)));
  });
  return parts.join('|');
}

function patchExploreMediaOnly() {
  const topic = currentTopic();
  const dirMap = new Map((topic.directions || []).map(d => [d.id, d]));
  for (const card of document.querySelectorAll('.angleCard[data-dir-id]')) {
    const dir = dirMap.get(card.dataset.dirId);
    if (!dir) continue;
    const oldMedia = card.querySelector('.cardMedia');
    const nextSig = dirMediaSig(dir);
    if (!(oldMedia && oldMedia.dataset.mediaSig === nextSig)) {
      const nextMedia = buildDirectionMedia(dir, oldMedia);
      if (oldMedia && nextMedia) oldMedia.replaceWith(nextMedia);
      else if (oldMedia && !nextMedia) oldMedia.remove();
      else if (!oldMedia && nextMedia) {
        const fold = card.querySelector('.anglePromptFold');
        if (fold) card.insertBefore(nextMedia, fold);
        else card.append(nextMedia);
      }
    }
    // Keep card's video CTA label synced when a concept image finishes
    const vidBtn = card.querySelector('.angleActions button:nth-child(2)');
    if (vidBtn && !busyDirActions.has('vid:' + dir.id)) {
      const hasReadyImg = [...(dir.imageJobs || [])].some(x => {
        const j = findJobById(x.id);
        return j && j.state === 'done' && j.media_ready;
      });
      vidBtn.textContent = (hasReadyImg && videoEngine !== 'h3') ? '图生样片' : '动态样片';
    }
  }
}

function removeDirectionWithDescendants(topic, id) {
  const toDelete = new Set([id]);
  let growing = true;
  while (growing) {
    growing = false;
    for (const d of topic.directions) {
      if (!toDelete.has(d.id) && toDelete.has(d.parentId)) {
        toDelete.add(d.id);
        growing = true;
      }
    }
  }
  topic.directions = topic.directions.filter(d => !toDelete.has(d.id));
  for (const x of toDelete) {
    openSteerDirs.delete(x);
    openPromptDirs.delete(x);
    steerDrafts.delete(x);
  }
}

function buildAngleCard(dir, childCount) {
  const topic = currentTopic();
  const card = tx('article', '', 'angleCard' + (dir.starred ? ' isStarred' : ''));
  card.dataset.dirId = dir.id;

  const head = tx('div', '', 'angleHead');
  const tags = tx('div', '', 'angleTags');
  tags.append(tx('span', dir.tag || '方向', 'angleTag'));
  tags.append(tx('span', `${dir.recommended_seconds || 15}s`, 'angleSec'));
  if (childCount > 0) tags.append(tx('span', `${childCount} 支`, 'angleSec'));

  const tools = tx('div', '', 'angleHeadTools');
  const starBtn = tx('button', dir.starred ? '★ 已选' : '☆ 提案', 'starBtn');
  starBtn.type = 'button';
  starBtn.setAttribute('aria-pressed', String(Boolean(dir.starred)));
  starBtn.onclick = () => {
    dir.starred = !dir.starred;
    changed();
    renderExploreStage();
  };
  const delBtn = tx('button', '×', 'topicDel');
  delBtn.type = 'button';
  delBtn.title = '移除';
  delBtn.onclick = () => {
    removeDirectionWithDescendants(topic, dir.id);
    changed();
    renderExploreStage();
    renderTopicTray();
  };
  tools.append(starBtn, delBtn);
  head.append(tags, tools);
  card.append(head);

  card.append(tx('h4', dir.title, 'angleTitle'));
  if (dir.why_unexpected) card.append(tx('p', dir.why_unexpected, 'angleWhy'));

  const vBox = tx('div', '', 'angleVisualBox');
  if (dir.visual_metaphor) vBox.append(tx('p', dir.visual_metaphor, 'angleVisual'));
  if (dir.hook_line) vBox.append(tx('blockquote', `“${dir.hook_line}”`, 'angleHook'));
  if (vBox.childElementCount) card.append(vBox);

  const mediaEl = buildDirectionMedia(dir);
  if (mediaEl) card.append(mediaEl);

  const fold = document.createElement('details');
  fold.className = 'anglePromptFold';
  fold.open = openPromptDirs.has(dir.id);
  fold.ontoggle = () => {
    if (fold.open) openPromptDirs.add(dir.id);
    else openPromptDirs.delete(dir.id);
  };
  fold.append(tx('summary', '提示词'));
  const foldBody = tx('div', '', 'anglePromptBody');
  const imgLbl = tx('label', '生图提示词');
  const imgTa = document.createElement('textarea');
  imgTa.rows = 2;
  imgTa.value = dir.image_prompt || '';
  imgTa.oninput = () => { dir.image_prompt = imgTa.value; changed(); };
  const vidLbl = tx('label', '样片提示词');
  const vidTa = document.createElement('textarea');
  vidTa.rows = 2;
  vidTa.value = dir.video_prompt || '';
  vidTa.oninput = () => { dir.video_prompt = vidTa.value; changed(); };
  foldBody.append(imgLbl, imgTa, vidLbl, vidTa);
  fold.append(foldBody);
  card.append(fold);

  if (openSteerDirs.has(dir.id)) {
    const steerBox = tx('div', '', 'steerBox');
    const inp = document.createElement('input');
    inp.type = 'text';
    inp.placeholder = '输入细分方向（留空自动深挖）';
    inp.value = steerDrafts.get(dir.id) || '';
    inp.oninput = () => steerDrafts.set(dir.id, inp.value);
    const dirStreaming = streamTasks.has(dir.id);
    const go = tx('button', dirStreaming ? '延展中…' : '延展', 'primary compactBtn');
    go.type = 'button';
    go.disabled = dirStreaming;
    go.onclick = () => exploreDirections(dir, inp.value);
    inp.onkeydown = e => {
      if (e.key === 'Enter' && !streamTasks.has(dir.id)) {
        e.preventDefault();
        go.click();
      }
    };
    steerBox.append(inp, go);
    card.append(steerBox);
  }

  const acts = tx('div', '', 'angleActions');
  const imgBusy = busyDirActions.has('img:' + dir.id);
  const imgBtn = tx('button', imgBusy ? '提交中…' : (dir.imageJobs.length ? '再出图' : '概念图'), 'actBtn actPrimary');
  imgBtn.type = 'button';
  imgBtn.disabled = imgBusy;
  imgBtn.onclick = () => generateDirectionImage(dir);

  const readyImg = [...(dir.imageJobs || [])].reverse().map(x => findJobById(x.id)).find(j => j && j.state === 'done' && j.media_ready);
  const vidBusy = busyDirActions.has('vid:' + dir.id);
  const vidLabel = vidBusy
    ? '提交中…'
    : (readyImg && videoEngine !== 'h3' ? '图生样片' : '动态样片');
  const vidBtn = tx('button', vidLabel, 'actBtn');
  vidBtn.type = 'button';
  vidBtn.disabled = vidBusy;
  vidBtn.onclick = () => generateDirectionVideo(dir, readyImg || null);

  const branchBusy = busyDirActions.has('branch:' + dir.id);
  const branchBtn = tx('button', branchBusy ? '延展中…' : (openSteerDirs.has(dir.id) ? '收起' : '往下拓'), 'actBtn');
  branchBtn.type = 'button';
  branchBtn.disabled = branchBusy;
  branchBtn.onclick = () => {
    if (openSteerDirs.has(dir.id)) openSteerDirs.delete(dir.id);
    else openSteerDirs.add(dir.id);
    renderExploreStage();
    if (openSteerDirs.has(dir.id)) {
      const inp = document.querySelector(`.angleCard[data-dir-id="${dir.id}"] .steerBox input`);
      if (inp) inp.focus();
    }
  };

  acts.append(imgBtn, vidBtn, branchBtn);
  card.append(acts);
  return card;
}

function renderBranchGroup(items, byParent, depth = 0) {
  const group = tx('div', '', 'branchGroup');
  const grid = tx('div', '', 'branchGrid');
  for (const d of items) {
    const kids = byParent.get(d.id) || [];
    grid.append(buildAngleCard(d, kids.length));
  }
  group.append(grid);

  for (const d of items) {
    const kids = byParent.get(d.id) || [];
    if (!kids.length) continue;
    const sub = tx('div', '', 'branchChildren');
    sub.dataset.branchOf = d.id;
    sub.append(tx('div', `↳ 延展自「${d.title}」（${kids.length} 个子方向）`, 'branchCrumb'));
    sub.append(renderBranchGroup(kids, byParent, depth + 1));
    group.append(sub);
  }
  return group;
}

let lastExploreStructKey = '';

function exploreStructKey(topic) {
  return [
    topic.id,
    videoEngine,
    [...streamTasks.keys()].sort().join(','),
    ...(topic.directions || []).map(d => `${d.id}:${d.parentId}:${d.starred ? 1 : 0}:${openSteerDirs.has(d.id) ? 1 : 0}:${busyDirActions.has('img:' + d.id) ? 1 : 0}:${busyDirActions.has('vid:' + d.id) ? 1 : 0}:${busyDirActions.has('branch:' + d.id) ? 1 : 0}`)
  ].join('|');
}

function renderExploreStage(fromPoll = false) {
  const topic = currentTopic();
  const stage = $('exploreStage');
  const tree = $('branchTree');
  if (studioMode !== 'pitch') {
    stage.hidden = true;
    return;
  }
  if (streamTasks.size && fromPoll) {
    patchExploreMediaOnly();
    return;
  }
  const hasDirs = (topic.directions || []).length > 0;
  const showStage = hasDirs || Boolean(topic.diagnosis) || streamTasks.size > 0;

  stage.hidden = !showStage;
  updateStreamBar();
  if ($('exportPitchBtn')) $('exportPitchBtn').hidden = true;
  if ($('exportPitchBtn2')) $('exportPitchBtn2').hidden = !hasDirs;
  if ($('batchImagesBtn')) $('batchImagesBtn').hidden = !hasDirs;

  if (!showStage) {
    lastExploreStructKey = '';
    tree.replaceChildren();
    return;
  }

  const rootTask = streamTasks.get('root');
  if ($('diagnosisBar')) $('diagnosisBar').hidden = !hasDirs && !topic.diagnosis && !rootTask?.partial;
  $('topicHeading').textContent = topicDisplayTitle(topic);
  $('diagnosisText').textContent = topic.diagnosis || '';
  $('diagnosisText').hidden = !topic.diagnosis;
  $('diagnosisText').classList.remove('streamCaret');
  if ($('styleAnchorInput') && document.activeElement !== $('styleAnchorInput')) {
    $('styleAnchorInput').value = topic.styleAnchor || '';
  }

  const starredN = topic.directions.filter(d => d.starred).length;
  const pitchLabel = starredN ? `导出提案 (${starredN})` : '导出提案';
  if ($('exportPitchBtn') && !$('exportPitchBtn').dataset.busy) $('exportPitchBtn').textContent = pitchLabel;
  if ($('exportPitchBtn2') && !$('exportPitchBtn2').dataset.busy) $('exportPitchBtn2').textContent = pitchLabel;

  const sKey = exploreStructKey(topic);
  if (fromPoll && (sKey === lastExploreStructKey || tree.contains(document.activeElement))) {
    patchExploreMediaOnly();
    return;
  }
  lastExploreStructKey = sKey;

  const idSet = new Set(topic.directions.map(d => d.id));
  const byParent = new Map();
  const roots = [];
  for (const d of topic.directions) {
    if (!d.parentId || !idSet.has(d.parentId)) {
      roots.push(d);
    } else {
      if (!byParent.has(d.parentId)) byParent.set(d.parentId, []);
      byParent.get(d.parentId).push(d);
    }
  }
  tree.replaceChildren(roots.length ? renderBranchGroup(roots, byParent, 0) : tx('div', '点击上方「✦ 发散破局方向」生成创意卡片。', 'empty'));
  if (streamTasks.size) renderStreamingPreview();
}

// ---------- Client Pitch Standalone HTML Export ----------
function escapeHtml(str) {
  return String(str || '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function imgToJpegDataUrl(img, maxEdge = 1280) {
  try {
    const w = img.naturalWidth || 1;
    const h = img.naturalHeight || 1;
    const scale = Math.min(1, maxEdge / Math.max(w, h));
    const cv = document.createElement('canvas');
    cv.width = Math.max(1, Math.round(w * scale));
    cv.height = Math.max(1, Math.round(h * scale));
    cv.getContext('2d').drawImage(img, 0, 0, cv.width, cv.height);
    return cv.toDataURL('image/jpeg', 0.86);
  } catch {
    return '';
  }
}

async function fetchImageAsDataUrl(url, jobId = '') {
  if (jobId) {
    const domImg = document.querySelector(`.mediaThumbBtn img[data-job-id="${jobId}"]`);
    if (domImg && domImg.complete && domImg.naturalWidth > 0) {
      const fast = imgToJpegDataUrl(domImg, 1280);
      if (fast) return fast;
    }
  }
  const ctrl = new AbortController();
  const t = setTimeout(() => ctrl.abort(), 10000);
  try {
    const res = await fetch(url, { credentials: 'same-origin', signal: ctrl.signal });
    if (!res.ok) return '';
    const blob = await res.blob();
    const compact = await makeThumbDataUrl(blob, 1280);
    if (compact) return compact;
    return await new Promise(resolve => {
      const fr = new FileReader();
      fr.onload = () => resolve(typeof fr.result === 'string' ? fr.result : '');
      fr.onerror = () => resolve('');
      fr.readAsDataURL(blob);
    });
  } catch {
    return '';
  } finally {
    clearTimeout(t);
  }
}

const shareFileCache = new Map();

function canShareMediaFile(isImage) {
  if (typeof navigator === 'undefined' || typeof navigator.share !== 'function' || typeof navigator.canShare !== 'function' || typeof File === 'undefined') return false;
  const isTouchMobile = /iPhone|iPad|iPod|Android/i.test(navigator.userAgent || '') || (navigator.maxTouchPoints > 1 && /Macintosh/i.test(navigator.userAgent || ''));
  if (!isTouchMobile) return false;
  try {
    return navigator.canShare({ files: [new File(['x'], isImage ? 'a.png' : 'a.mp4', { type: isImage ? 'image/png' : 'video/mp4' })] });
  } catch {
    return false;
  }
}

async function fetchBlobWithProgress(url, onPct) {
  const res = await fetch(url, { credentials: 'same-origin' });
  if (!res.ok) throw new Error(`原片拉取失败（HTTP ${res.status}）`);
  const total = Number(res.headers.get('Content-Length') || 0);
  if (!total || !res.body || typeof res.body.getReader !== 'function') return await res.blob();
  const reader = res.body.getReader();
  const chunks = [];
  let loaded = 0;
  let lastPct = -1;
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    chunks.push(value);
    loaded += value.byteLength;
    const pct = Math.min(99, Math.round((loaded / total) * 100));
    if (pct !== lastPct) {
      lastPct = pct;
      onPct(pct);
    }
  }
  return new Blob(chunks, { type: res.headers.get('Content-Type') || 'application/octet-stream' });
}

async function saveMediaToPhotos(j, btn, notify) {
  const isImage = jobKind(j) === 'image';
  const ext = isImage ? '.png' : '.mp4';
  const mime = isImage ? 'image/png' : 'video/mp4';
  const actionHint = isImage ? '「存储图像」' : '「存储视频」';
  const cacheKey = j.id + ':' + (j.media_ver || '');
  const defaultLabel = '存相册';
  const say = msg => {
    if (typeof notify === 'function') notify(msg);
    else showJobsMsg(msg, 6500);
  };
  let file = shareFileCache.get(cacheKey);
  try {
    if (!file) {
      btn.disabled = true;
      btn.textContent = '准备中…';
      const blob = await fetchBlobWithProgress(mediaUrl(j), pct => {
        btn.textContent = `准备中 ${pct}%`;
      });
      file = new File([blob], 'yingshi-' + j.id.slice(0, 8) + ext, { type: mime });
      if (shareFileCache.size >= 3) shareFileCache.delete(shareFileCache.keys().next().value);
      shareFileCache.set(cacheKey, file);
    }
    btn.disabled = false;
    btn.textContent = defaultLabel;
    // Pass only { files } so iOS Safari Share Sheet always surfaces "Save Video / Save Image".
    await navigator.share({ files: [file] });
    say(isImage ? '已弹出菜单：点「存储图像」即进相册。' : '已存进相册的话，去微信点「照片」发送就是视频消息。');
  } catch (e) {
    btn.disabled = false;
    if (e?.name === 'AbortError') {
      btn.textContent = defaultLabel;
      return;
    }
    if (e?.name === 'NotAllowedError' && file) {
      btn.textContent = '再点一下存相册';
      say(`原片已备好，再点一下「再点一下存相册」→ 选${actionHint}。`);
      return;
    }
    btn.textContent = defaultLabel;
    say((e?.message || '拉取原片失败') + '，请稍后重试。');
  }
}

function downloadTextFile(filename, text, mime = 'text/plain;charset=utf-8') {
  const blob = new Blob([text], { type: mime });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = filename;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 2500);
}

async function exportPitchHtml() {
  const topic = currentTopic();
  if (!topic.directions.length) {
    showFormMsg('先发散出至少一个创意方向，再导出提案。', 3500);
    return;
  }
  const btns = [$('exportPitchBtn'), $('exportPitchBtn2')].filter(Boolean);
  for (const b of btns) {
    b.disabled = true;
    b.dataset.busy = '1';
    b.textContent = '打包中…';
  }
  showFormMsg('正在打包视觉提案页…');
  try {
    const starred = topic.directions.filter(d => d.starred);
    const chosen = starred.length ? starred : topic.directions;
    const dirMap = new Map(topic.directions.map(d => [d.id, d]));

    const sectionsHtml = [];
    for (let i = 0; i < chosen.length; i++) {
      const d = chosen[i];
      const parent = d.parentId ? dirMap.get(d.parentId) : null;
      const imgsHtml = [];
      for (const ref of d.imageJobs || []) {
        const j = findJobById(ref.id);
        if (!j || j.state !== 'done' || !j.media_ready) continue;
        const abs = new URL(mediaUrl(j), location.href).href;
        const dataUrl = await fetchImageAsDataUrl(thumbUrl(j, 'lg'), j.id);
        imgsHtml.push(`<figure class="frame"><img src="${escapeHtml(dataUrl || abs)}" alt="${escapeHtml(d.title)} 概念帧"><figcaption>视觉概念帧</figcaption></figure>`);
      }
      const vidsHtml = [];
      for (const ref of d.videoJobs || []) {
        const j = findJobById(ref.id);
        if (!j || j.state !== 'done' || !j.media_ready) continue;
        const abs = new URL(mediaUrl(j), location.href).href;
        vidsHtml.push(`<div class="videoCard"><video controls playsinline preload="metadata" src="${escapeHtml(abs)}"></video><div class="videoFoot"><span>${j.seconds || d.recommended_seconds} 秒动态概念样片</span><a href="${escapeHtml(abs)}" target="_blank" rel="noopener">打开 / 下载原片 ↗</a></div></div>`);
      }

      sectionsHtml.push(`
        <article class="card">
          <div class="cardTop">
            <span class="num">${String(i + 1).padStart(2, '0')}</span>
            <span class="pill">${escapeHtml(d.tag || '破局方向')}</span>
            <span class="sec">${d.recommended_seconds || 15}s 建议样片</span>
            ${parent ? `<span class="crumb">延展自：${escapeHtml(parent.title)}</span>` : ''}
          </div>
          <h2>${escapeHtml(d.title)}</h2>
          ${d.why_unexpected ? `<p class="why">${escapeHtml(d.why_unexpected)}</p>` : ''}
          <div class="grid2">
            <div class="box"><h3>标志性视觉画面</h3><p>${escapeHtml(d.visual_metaphor)}</p></div>
            ${d.hook_line ? `<div class="box"><h3>开场 5 秒旁白 / 金句</h3><p class="quote">“${escapeHtml(d.hook_line)}”</p></div>` : ''}
          </div>
          ${imgsHtml.length ? `<div class="mediaGrid">${imgsHtml.join('')}</div>` : ''}
          ${vidsHtml.length ? `<div class="videoList">${vidsHtml.join('')}</div>` : ''}
        </article>
      `);
    }

    const title = topicDisplayTitle(topic);
    const today = new Intl.DateTimeFormat('zh-CN', { year: 'numeric', month: '2-digit', day: '2-digit' }).format(new Date());
    const html = `<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>${escapeHtml(title)} · 创意视觉提案</title>
<style>
  :root{--bg:#101310;--panel:#171c18;--line:#2e382d;--ink:#eff1e8;--dim:#9ca899;--accent:#dff49c;--accent-ink:#1f2d11;}
  *{box-sizing:border-box}
  body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.68 -apple-system,BlinkMacSystemFont,"PingFang SC","Noto Sans CJK SC",sans-serif;padding:32px 20px 64px}
  main{max-width:960px;margin:0 auto;display:grid;gap:22px}
  header{border:1px solid #3c4a38;border-radius:16px;padding:28px 30px;background:linear-gradient(135deg,#1a2319,#121712)}
  .kicker{font-size:12px;letter-spacing:.12em;color:var(--accent);text-transform:uppercase;margin-bottom:8px}
  h1{margin:0 0 10px;font-size:32px;line-height:1.25;font-family:"Songti SC","Noto Serif CJK SC",serif}
  .meta{color:var(--dim);font-size:13px}
  .diag{margin-top:16px;padding:14px 16px;border-radius:10px;background:#111611;border-left:3px solid var(--accent)}
  .diag b{display:block;font-size:12px;color:var(--accent);margin-bottom:4px}
  .card{border:1px solid var(--line);border-radius:14px;background:var(--panel);padding:24px 26px;break-inside:avoid}
  .cardTop{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:10px}
  .num{font:12px ui-monospace,monospace;color:var(--accent-ink);background:var(--accent);padding:2px 8px;border-radius:6px;font-weight:700}
  .pill{font-size:12px;color:var(--accent);background:#222e1d;border:1px solid #3e5533;padding:2px 9px;border-radius:999px}
  .sec,.crumb{font-size:12px;color:var(--dim)}
  .card h2{margin:0 0 8px;font-size:22px;line-height:1.35}
  .why{margin:0 0 14px;color:#d1dcc9}
  .grid2{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:12px}
  .box{background:#121712;border:1px solid #263025;border-radius:10px;padding:12px 14px}
  .box h3{margin:0 0 4px;font-size:12px;color:#93a68c;font-weight:600}
  .box p{margin:0;font-size:14px}
  .quote{color:#ebf7cc;font-style:italic}
  .mediaGrid{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:12px;margin-top:16px}
  .frame{margin:0;border:1px solid #2d382c;border-radius:10px;overflow:hidden;background:#0b0e0b}
  .frame img{width:100%;display:block;aspect-ratio:16/10;object-fit:cover}
  .frame figcaption{padding:7px 10px;font-size:12px;color:var(--dim)}
  .videoList{display:grid;gap:12px;margin-top:14px}
  .videoCard{border:1px solid #2d382c;border-radius:10px;overflow:hidden;background:#0d100d}
  .videoCard video{width:100%;max-height:420px;display:block;background:#000}
  .videoFoot{display:flex;justify-content:space-between;align-items:center;padding:8px 12px;font-size:12.5px;color:var(--dim)}
  .videoFoot a{color:var(--accent);text-decoration:none}
  footer{text-align:center;color:#72806f;font-size:12px;margin-top:10px}
  @media print{
    body{background:#fff;color:#111;padding:0}
    header,.card,.box,.diag,.frame{background:#fff!important;color:#111!important;border-color:#d5dbd3!important}
    .why,.meta,.sec,.crumb,.frame figcaption{color:#444!important}
    .pill,.num{background:#1f2d11!important;color:#fff!important}
    .quote{color:#1f2d11!important}
  }
</style>
</head>
<body>
<main>
  <header>
    <div class="kicker">FRAME ROOM · 商业创意与视觉提案</div>
    <h1>${escapeHtml(title)}</h1>
    <div class="meta">提案日期：${escapeHtml(today)} · 共 ${chosen.length} 套精选创意方向${topic.styleAnchor ? ' · 视觉基调：' + escapeHtml(topic.styleAnchor) : ''}</div>
    ${topic.diagnosis ? `<div class="diag"><b>策略破局诊断</b>${escapeHtml(topic.diagnosis)}</div>` : ''}
  </header>
  ${sectionsHtml.join('\n')}
  <footer>由映室（Frame Room）商业创意工作台生成 · 可直接浏览器打印为 PDF 交付客户</footer>
</main>
</body>
</html>`;

    const safeName = (title.replace(/[\\/:*?"<>|]/g, '_') || '映室创意提案') + '_商业提案.html';
    downloadTextFile(safeName, html, 'text/html;charset=utf-8');
    showFormMsg(`已导出甲方提案页（含 ${chosen.length} 个创意方向与离线概念图），可直接发给客户或打印为 PDF。`, 5500);
  } catch (e) {
    showFormMsg('导出提案页失败：' + (e?.message || '请重试'), 5000);
  } finally {
    const starredN = topic.directions.filter(d => d.starred).length;
    const pitchLabel = starredN ? `导出提案 (${starredN})` : '导出提案';
    for (const b of btns) {
      b.disabled = false;
      delete b.dataset.busy;
      b.textContent = pitchLabel;
    }
  }
}

// ---------- Live direct-job storyboard (#boardCard) ----------
function renderShotRows(container, list, isImage = false, writing = false) {
  container.replaceChildren();
  for (const [i, shot] of list.entries()) {
    const n = tx('div', '', 'shot');
    const box = tx('div', '');
    if (!isImage) {
      box.append(tx('label', '分镜 ' + (i + 1) + (shot.seconds ? ' · ' + shot.seconds + ' 秒' : '')));
    }
    box.append(tx('p', shot.prompt));
    if (isImage && shot.h3_prompt) {
      const details = document.createElement('details');
      details.open = writing;
      details.append(tx('summary', writing ? '正在完善' : '完整描述'), tx('p', shot.h3_prompt));
      box.append(details);
    }
    n.append(tx('span', String(i + 1).padStart(2, '0')), box);
    container.append(n);
  }
}

function renderShots(j = boardJob) {
  if (j !== undefined) {
    if ((j?.id || '') !== boardJobId) {
      boardJobId = j?.id || '';
      boardManual = null;
    }
    boardJob = j;
  }
  const cur = boardJob;
  const card = $('boardCard');
  const c = $('shots');
  const toggle = $('toggleShots');

  const view = cur?.shots || [];
  const writing = cur?.state === 'planning';
  const failed = cur?.state === 'failed';
  const isImage = cur ? cur.kind === 'image' : creationKind === 'image';
  const shouldShow = studioMode === 'direct' && Boolean(cur && (writing || failed || view.length));

  card.hidden = !shouldShow;
  card.dataset.empty = shouldShow ? '0' : '1';
  if (!shouldShow) {
    c.replaceChildren();
    return;
  }

  $('boardHeading').textContent = isImage ? '实时画面设计' : '实时分镜';
  $('shotLabel').textContent = writing
    ? '创作中'
    : view.length
      ? (isImage ? '描述已就绪' : `${view.length} 镜 · ${cur.seconds} 秒`)
      : failed
        ? '创作中断'
        : '等待创意';

  const hint = $('shotHint');
  if (failed) {
    hint.hidden = false;
    hint.textContent = cur.message || '编排失败，请重试。';
  } else if (writing) {
    hint.hidden = false;
    hint.textContent = isImage
      ? '正在扩写构图、光线、材质与细节…'
      : (view.length ? `已写出 ${view.length} 段分镜，正在继续丰富细节…` : '导演正在拆解并丰富分镜…');
  } else {
    hint.hidden = true;
    hint.textContent = '';
  }

  const mobile = isMobileViewport();
  const canCollapse = !writing && (mobile ? view.length > 0 : view.length > 3);
  const defaultCollapsed = canCollapse && mobile;
  const collapsed = canCollapse
    ? (boardManual ? boardManual === 'closed' : defaultCollapsed)
    : false;

  card.dataset.collapsed = collapsed ? '1' : '0';
  toggle.hidden = !canCollapse;
  if (canCollapse) {
    toggle.textContent = collapsed ? (isImage ? '展开描述' : `展开 ${view.length} 镜`) : '收起';
  }

  renderShotRows(c, view, isImage, writing);
}

$('toggleShots').onclick = () => {
  const isClosed = $('boardCard').dataset.collapsed === '1';
  boardManual = isClosed ? 'open' : 'closed';
  renderShots();
};

async function watchJob(j) {
  const ticket = ++watchToken;
  activeJob = j.id;
  rememberJobs([j]);
  renderShots(j);
  while (['planning', 'queued', 'running'].includes(j.state) && ticket === watchToken) {
    await new Promise(r => setTimeout(r, j.state === 'planning' ? 650 : 4000));
    if (ticket !== watchToken) return;
    const tok = j.watch_token || jobToken(j.id);
    try {
      j = (await api('creation/' + encodeURIComponent(j.id) + (tok ? '?token=' + encodeURIComponent(tok) : ''))).job;
      rememberJobs([j]);
    } catch {
      continue;
    }
    if (ticket !== watchToken) return;
    const idx = jobs.findIndex(x => x.id === j.id);
    if (idx >= 0) jobs[idx] = j;
    else jobs.unshift(j);
    renderJobs();
    renderShots(j);
    renderExploreStage(true);
  }
  if (ticket === watchToken) await refresh();
}

function topicHasContent(t) {
  return Boolean(t && ((t.brief || '').trim() || (t.title || '').trim() || (t.diagnosis || '').trim() || (t.directions || []).length || (t.refs || []).length));
}

function mergeServerTopics(serverList) {
  if (!Array.isArray(serverList) || !serverList.length) return false;
  const localById = new Map(topics.map(t => [t.id, t]));
  const merged = new Map();
  let changedList = false;

  for (const raw of serverList) {
    const st = newTopic(raw);
    const lt = localById.get(st.id);
    if (!lt) {
      merged.set(st.id, st);
      changedList = true;
    } else if ((st.updatedAt || 0) > (lt.updatedAt || 0)) {
      const thumbById = new Map((lt.refs || []).map(r => [r.id, r.thumb]));
      st.refs = (st.refs || []).map(r => ({ id: r.id, thumb: r.thumb || thumbById.get(r.id) || '' }));
      merged.set(st.id, st);
      changedList = true;
    } else {
      merged.set(lt.id, lt);
    }
  }
  for (const lt of topics) {
    if (!merged.has(lt.id) && topicHasContent(lt)) merged.set(lt.id, lt);
  }
  const next = [...merged.values()].sort((a, b) => (b.updatedAt || 0) - (a.updatedAt || 0)).slice(0, 60);
  if (!next.length) return false;
  const curWasBlank = topics.length === 1 && !topicHasContent(topics[0]);
  topics = next;
  if (curWasBlank || !topics.some(t => t.id === activeTopicId)) {
    activeTopicId = topics[0].id;
    changedList = true;
  }
  return changedList;
}

function save(doneLabel = '已保存') {
  const v = version;
  syncActiveTopicFromDom();
  const cur = currentTopic();
  const draftData = {
    kind: creationKind,
    engine: activeEngine(),
    aspect: imageAspect,
    precision: modelMode,
    quality: videoQuality,
    parent: parentId,
    prompt: $('prompt').value,
    seconds: snapDuration(duration),
    shots: []
  };
  saveChain = saveChain.catch(() => {}).then(async () => {
    if (v < version) return;
    try {
      await TopicStore.persist({ activeId: cur.id, topics });
      localWrite('draft', draftData);
      let synced = false;
      if (topicHasContent(cur)) {
        try {
          await api('topics/save', { id: cur.id, topic: { ...cur, refs: (cur.refs || []).map(r => ({ id: r.id, thumb: '' })) } });
          synced = true;
        } catch {}
      }
      if (logged && role === 'owner') {
        api('draft', draftData).catch(() => {});
      }
      if (v === version) $('draftStatus').textContent = doneLabel ? (synced && doneLabel === '已保存' ? '已同步' : doneLabel) : '';
    } catch {
      if (v === version) $('draftStatus').textContent = '保存受限';
    }
  });
  return saveChain;
}

function changed() {
  requestId = null;
  version++;
  syncComposerMeta();
  syncActiveTopicFromDom();
  $('draftStatus').textContent = '保存中';
  clearTimeout(timer);
  timer = setTimeout(() => save('已保存'), 400);
}

function clearComposer(statusLabel = '已清空', focusInput = true) {
  requestId = null;
  version++;
  clearTimeout(timer);
  $('prompt').value = '';
  parentId = '';
  paintReply();
  syncComposerMeta();
  showFormMsg('');
  $('draftStatus').textContent = statusLabel;
  save(statusLabel);
  if (focusInput) $('prompt').focus();
}

// ---------- Bottom Works Library ----------
function detailDate(ts) {
  const n = Number(ts);
  if (!Number.isFinite(n) || n <= 0) return '';
  return new Intl.DateTimeFormat('zh-CN', {
    month: 'numeric',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
    timeZone: 'Asia/Shanghai'
  }).format(new Date(n * 1000));
}

function fmtEta(sec) {
  if (sec >= 60) return '约 ' + Math.round(sec / 60) + ' 分钟';
  return '约 ' + Math.max(1, Math.round(sec)) + ' 秒';
}

function conciseQueueMsg(j) {
  if (j.renderer === 'flow') {
    const label = { api: 'Gemini API', gemini: 'Gemini API', openai: 'OpenAI' }[j.engine] || 'Flow';
    return `等待 ${label} 生成…`;
  }
  const msg = String(j.message || '');
  const prefix = j.recovering ? 'GPU 断线自动恢复 · ' : '';
  const pos = j.queue_position ? `第 ${j.queue_position} 位 · ` : '';
  if (msg.includes('即将接单')) return prefix + pos + 'GPU 就绪，即将开始';
  if (msg.includes('运行时已达上限')) {
    return prefix + pos + '账号 3 卡名额已满（自动腾退闲置卡中；若浏览器开有手动 Colab 页可关闭释放）';
  }
  if (msg.includes('准备模型') || msg.includes('加载模型')) return prefix + pos + '正在加载模型，稍后自动开始';
  if (msg.includes('前序任务') || msg.includes('在线渲染')) return prefix + pos + '前序任务生成中，空闲后自动接单';
  if (msg.includes('额度受限')) return prefix + pos + '云端算力繁忙，已保存并自动重试';
  if (msg.includes('申请')) return prefix + pos + '正在唤醒匹配的云端 GPU';
  if (msg.includes('断线')) return 'GPU 断线，已保留完成片段并自动重排';
  return prefix + (pos ? `${pos}等待空闲 GPU` : '已就绪，等待空闲 GPU');
}

function conciseRunStage(j) {
  const s = String(j.message || '').trim();
  if (j.recovering) return '任务回报中断，正在检查并自动恢复…';
  if (j.kind === 'image') {
    if (j.progress >= 92) return '正在保存图片…';
    if (s.includes('领取任务')) return '已接单，即将开始生图…';
    return '正在生成图片…';
  }
  const m = /^生成第 (\d+)\/(\d+) 镜$/.exec(s);
  if (m) return `第 ${m[1]}/${m[2]} 镜渲染中…`;
  if (s.includes('准备 GPU')) return '正在准备渲染环境…';
  if (s.includes('领取任务')) return 'GPU 已接单，即将开始…';
  if (s.includes('拼接视频')) return '正在合成音画与配乐…';
  if (s.includes('独立分镜')) return '等待并行分镜汇总…';
  return s || '正在生成…';
}

function preparationDetail(list, container) {
  const labels = { environment: '启动环境', download: '下载权重', copying: '传入本机缓存', cache: '复用本机权重', loading: '加载模型', failed: '准备失败，等待自动重试' };
  const gb = n => (n / 1e9).toFixed(1) + ' GB';
  const now = Math.floor(Date.now() / 1000) + serverClockOffset;
  for (const p of list || []) {
    const kind = p.mode === 'bf16' ? '视频 · 原始 BF16' : '视频 · 量化版';
    const box = tx('div', '', 'jobLive preparation');
    const title = kind + ' GPU · ' + (labels[p.stage] || '等待执行端回报');
    const top = tx('div', '', 'samplerTop');
    top.append(tx('b', title));
    box.append(top);
    if (p.bytes_total > 0) {
      const bar = document.createElement('progress');
      bar.max = p.bytes_total;
      bar.value = p.bytes_done;
      bar.setAttribute('aria-label', title + '，按完整文件统计');
      box.append(bar, tx('p', `权重已就绪 ${gb(p.bytes_done)} / ${gb(p.bytes_total)} · ${p.files_done} / ${p.files_total} 个文件`, 'statusLine'));
      if (p.reused_bytes > 0) box.append(tx('p', `其中 ${gb(p.reused_bytes)} 已复用本机缓存`, 'statusLine'));
      box.append(tx('p', '按完整文件更新，不含尚未完成的文件', 'statusLine'));
    } else {
      const detail = p.stage === 'failed' ? '任务已保留，后台会重新尝试。' : p.stage === 'loading'
        ? '正在将模型载入内存和显存，完成后自动生成。'
        : '正在安装依赖或启动执行环境，完成后自动进入下一阶段。';
      box.append(tx('p', detail, 'statusLine'));
    }
    const age = Math.max(0, Math.floor(now - p.seen));
    const elapsed = age < 60 ? `${age} 秒` : `${Math.floor(age / 60)} 分 ${age % 60} 秒`;
    box.append(tx('p', (p.stale ? '准备进度回报已中断，以上为最后一次实测 · ' : '最近回报：') + elapsed + '前', 'statusLine' + (p.stale ? ' statusWarn' : '')));
    container.append(box);
  }
}

function buildLiveBox(j) {
  const isImage = j.kind === 'image';
  if (j.state === 'planning') {
    const box = tx('div', '', 'jobLive');
    const n = j.shots?.length || 0;
    box.append(tx(
      'p',
      isImage
        ? '正在扩写构图、光线与画面细节…'
        : (n ? `正在编排分镜（已写出 ${n} 段）…` : '已收到创意，导演正在编排分镜…'),
      'statusLine'
    ));
    return box;
  }

  if (j.state === 'queued') {
    const box = tx('div', '', 'jobLive');
    box.append(tx('p', conciseQueueMsg(j), 'statusLine' + (j.recovering ? ' statusWarn' : '')));
    return box;
  }

  if (j.state === 'running') {
    const box = tx('div', '', 'jobLive');
    const now = Math.floor(Date.now() / 1000) + serverClockOffset;
    const age = Math.max(0, now - j.updated);
    const samples = j.sampling || [];
    const totalShots = Math.max(1, j.shots?.length || 1);

    if (samples.length) {
      const shown = samples.slice(0, 2);
      for (const s of shown) {
        const stale = now - s.seen > 80;
        const leftText = isImage
          ? `画面采样 · ${s.done}/${s.total} 步`
          : `第 ${s.shot}/${totalShots} 镜 · ${s.done}/${s.total} 步`;
        const rightText = stale
          ? '等待同步'
          : s.done === s.total
            ? '画面解码中…'
            : s.sec_per_step
              ? '剩余' + fmtEta((s.total - s.done) * s.sec_per_step)
              : '测速中…';

        const wrap = tx('div', '', 'sampler');
        const top = tx('div', '', 'samplerTop');
        top.append(tx('b', leftText), tx('span', rightText));
        const bar = document.createElement('progress');
        bar.max = s.total;
        bar.value = s.done;
        bar.setAttribute('aria-label', leftText);
        wrap.append(top, bar);
        box.append(wrap);
      }
      if (samples.length > 2) {
        box.append(tx('p', `另有 ${samples.length - 2} 个镜头正在并行加速`, 'statusLine'));
      }
    } else {
      const pct = Math.max(0, Math.min(99, Number(j.progress) || 0));
      const stage = conciseRunStage(j);
      const wrap = tx('div', '', 'sampler');
      const top = tx('div', '', 'samplerTop');
      top.append(tx('b', stage), tx('span', pct > 0 ? pct + '%' : ''));
      const bar = document.createElement('progress');
      bar.max = 100;
      bar.value = Math.max(5, pct);
      bar.setAttribute('aria-label', stage);
      wrap.append(top, bar);
      box.append(wrap);
    }

    if (j.recovering || age > 100) {
      box.append(tx('p', '任务回报中断，正在检查 GPU；确认失联后自动重新调度', 'statusLine statusWarn'));
    }
    return box;
  }

  if (j.state === 'done' && !j.media_ready) {
    const box = tx('div', '', 'jobLive');
    box.append(tx('p', '作品已生成，正在回传同步…', 'statusLine'));
    return box;
  }

  if (j.state === 'failed' && j.message) {
    const box = tx('div', '', 'jobLive');
    box.append(tx('p', j.message, 'statusLine statusErr'));
    return box;
  }

  return null;
}

function jobKind(j) {
  return j?.kind === 'image' || j?.precision === 'image-bf16' ? 'image' : 'video';
}

function isActiveState(state) {
  return ['planning', 'queued', 'running'].includes(state);
}

function isFailedState(state) {
  return state === 'failed' || state === 'cancelled';
}

function setWorkKind(next, persist = true) {
  workKind = next === 'image' ? 'image' : 'video';
  workKindInitialized = true;
  if (persist) localWrite('work-kind', workKind);
}

function updateWorkSwitch(videoJobs, imageJobs) {
  const vFailed = videoJobs.filter(j => isFailedState(j.state)).length;
  const iFailed = imageJobs.filter(j => isFailedState(j.state)).length;
  const vValid = videoJobs.length - vFailed;
  const iValid = imageJobs.length - iFailed;
  const vTotal = Math.max(vValid, (Number(jobTotals?.video) || 0) - vFailed);
  const iTotal = Math.max(iValid, (Number(jobTotals?.image) || 0) - iFailed);
  const vActive = videoJobs.filter(j => isActiveState(j.state)).length;
  const iActive = imageJobs.filter(j => isActiveState(j.state)).length;

  $('videoKindCount').textContent = String(vTotal);
  $('imageKindCount').textContent = String(iTotal);

  const vBadge = $('videoActiveBadge');
  vBadge.hidden = !vActive;
  vBadge.textContent = vActive ? String(vActive) : '';

  const iBadge = $('imageActiveBadge');
  iBadge.hidden = !iActive;
  iBadge.textContent = iActive ? String(iActive) : '';

  const dBadge = $('directActiveBadge');
  if (dBadge) {
    const totalActive = vActive + iActive;
    dBadge.hidden = !totalActive;
    dBadge.textContent = totalActive ? String(totalActive) : '';
  }

  $('kindVideoTab').setAttribute('aria-selected', String(workKind === 'video'));
  $('kindImageTab').setAttribute('aria-selected', String(workKind === 'image'));

  const lib = $('workLibrary');
  lib.dataset.kind = workKind;
  lib.setAttribute('aria-labelledby', workKind === 'image' ? 'kindImageTab' : 'kindVideoTab');
}

function updateFilterTabs(kindJobs) {
  const curFilter = filters[workKind] || 'all';
  const totalCount = kindJobs.length;
  const activeCount = kindJobs.filter(j => isActiveState(j.state)).length;
  const doneCount = kindJobs.filter(j => j.state === 'done').length;
  for (const btn of $('tabs').children) {
    const f = btn.dataset.filter;
    btn.setAttribute('aria-pressed', String(f === curFilter));
    if (f === 'active') btn.textContent = activeCount ? `进行中 ${activeCount}` : '进行中';
    else if (f === 'done') btn.textContent = doneCount ? `已完成 ${doneCount}` : '已完成';
    else btn.textContent = totalCount ? `全部 ${totalCount}` : '全部';
  }
}

function inferAspectFromJob(j) {
  if (['square', 'landscape', 'portrait'].includes(j?.aspect)) return j.aspect;
  const sh = j?.shots?.[0];
  if (sh?.width && sh?.height) {
    if (sh.width > sh.height) return 'landscape';
    if (sh.height > sh.width) return 'portrait';
    return 'square';
  }
  return 'landscape';
}

function buildPageItems(page, totalPages) {
  if (totalPages <= 7) return Array.from({ length: totalPages }, (_, i) => i + 1);
  if (page <= 4) return [1, 2, 3, 4, 5, '…', totalPages];
  if (page >= totalPages - 3) return [1, '…', totalPages - 4, totalPages - 3, totalPages - 2, totalPages - 1, totalPages];
  return [1, '…', page - 1, page, page + 1, '…', totalPages];
}

function goToPage(nextPage) {
  pages[workKind] = Math.max(1, Number(nextPage) || 1);
  renderJobs();
  const anchor = $('workLibrary');
  if (anchor && anchor.getBoundingClientRect().top < 0) {
    anchor.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }
}

function renderPager(totalItems, page, totalPages, startIdx, shownCount) {
  const lib = $('workLibrary');
  const pager = $('jobPager');
  const topPager = $('topPager');
  const info = $('pagerInfo');
  const controls = $('pagerControls');

  if (!totalItems) {
    lib.dataset.paged = '0';
    pager.hidden = true;
    topPager.hidden = true;
    topPager.replaceChildren();
    controls.replaceChildren();
    return;
  }

  lib.dataset.paged = '1';
  pager.hidden = false;
  topPager.hidden = totalPages <= 1;
  topPager.replaceChildren();
  if (totalPages > 1) {
    const tPrev = tx('button', '‹', 'topPageBtn');
    tPrev.type = 'button';
    tPrev.disabled = page <= 1;
    tPrev.setAttribute('aria-label', '上一页');
    tPrev.onclick = () => goToPage(page - 1);
    const tText = tx('span', `${page} / ${totalPages} 页`);
    const tNext = tx('button', '›', 'topPageBtn');
    tNext.type = 'button';
    tNext.disabled = page >= totalPages;
    tNext.setAttribute('aria-label', '下一页');
    tNext.onclick = () => goToPage(page + 1);
    topPager.append(tPrev, tText, tNext);
  }

  const isImg = workKind === 'image';
  const unit = isImg ? '张图片' : '个视频';
  const shortUnit = isImg ? '张' : '个';
  if (isMobileViewport()) {
    info.textContent = `第 ${page}/${totalPages} 页 · 共 ${totalItems} ${shortUnit}`;
  } else if (totalPages > 1) {
    info.textContent = `第 ${page} / ${totalPages} 页 · 显示 ${startIdx + 1}–${startIdx + shownCount}（共 ${totalItems} ${unit}）`;
  } else {
    info.textContent = `共 ${totalItems} ${unit} · 第 1 / 1 页`;
  }

  controls.replaceChildren();
  const prev = tx('button', '上一页', 'pageBtn');
  prev.type = 'button';
  prev.disabled = page <= 1;
  prev.onclick = () => goToPage(page - 1);
  controls.append(prev);

  for (const item of buildPageItems(page, totalPages)) {
    if (item === '…') {
      const dots = tx('span', '…', 'pageDots');
      dots.setAttribute('aria-hidden', 'true');
      controls.append(dots);
    } else {
      const b = tx('button', String(item), 'pageBtn pageNum' + (item === page ? ' isCurrent' : ''));
      b.type = 'button';
      b.setAttribute('aria-label', `第 ${item} 页`);
      if (item === page) b.setAttribute('aria-current', 'page');
      else b.onclick = () => goToPage(item);
      controls.append(b);
    }
  }

  const next = tx('button', '下一页', 'pageBtn');
  next.type = 'button';
  next.disabled = page >= totalPages;
  next.onclick = () => goToPage(page + 1);
  controls.append(next);
}

function emptyLibraryText(isImage, curFilter) {
  if (curFilter === 'active') return '暂无进行中任务';
  if (curFilter === 'done') return isImage ? '暂无已完成图片' : '暂无已完成视频';
  return isImage ? '暂无图片' : '暂无视频';
}

async function rerunJob(j) {
  if (rerunningJobs.has(j.id)) return;
  const k = jobKind(j);
  const isImage = k === 'image';
  const brief = (j.brief || j.prompt || '').trim();
  if (!brief) return;
  rerunningJobs.add(j.id);
  renderJobs();
  try {
    const r = await api('create', {
      prompt: brief,
      kind: isImage ? 'image' : 'video',
      engine: j.engine || 'auto',
      aspect: isImage ? inferAspectFromJob(j) : 'landscape',
      precision: modelMode,
      ...(isImage ? {} : { quality: ['hd_fast', 'hd', 'fast'].includes(j.quality) ? j.quality : videoQuality }),
      seconds: isImage ? 0 : snapDuration(j.seconds),
      parent: isImage ? '' : (j.parent || ''),
      request_id: crypto.randomUUID()
    });
    rememberJobs([r.job]);
    setWorkKind(k, true);
    if (filters[k] === 'done') filters[k] = 'all';
    pages[k] = 1;
    boardManual = null;
    showJobsMsg('已用相同创意重新发起任务，正在生成全新提示词…', 5000);
    watchJob(r.job);
    await refresh();
    const newEl = document.querySelector(`[data-job-id="${r.job.id}"]`);
    if (newEl) newEl.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  } catch (e) {
    showJobsMsg(e.message, 5500);
  } finally {
    rerunningJobs.delete(j.id);
    renderJobs();
  }
}

function fillComposerFromJob(j) {
  const isImage = jobKind(j) === 'image';
  const brief = j.brief || j.prompt || '';
  setStudioMode('direct');
  if ($('prompt').value.trim() && $('prompt').value !== brief && !confirm('要用这条任务的提示词替换当前输入框内容吗？')) return;
  creationKind = isImage ? 'image' : 'video';
  if (isImage) imageAspect = inferAspectFromJob(j);
  else videoQuality = ['hd_fast', 'hd', 'fast'].includes(j.quality) ? j.quality : 'hd_fast';
  setWorkKind(creationKind, true);
  paintMode();
  parentId = isImage ? '' : (j.parent || '');
  paintReply();
  if (!isImage) {
    duration = snapDuration(j.seconds);
    durations();
  }
  $('prompt').value = brief;
  changed();
  showFormMsg('已填入创意，可修改后直接重新生成。', 4000);
  $('prompt').scrollIntoView({ behavior: 'smooth', block: 'center' });
  $('prompt').focus();
}

function buildJobCard(j) {
  const isImage = jobKind(j) === 'image';
  const failed = isFailedState(j.state);
  const expanded = openShotJobs.has(j.id);
  const card = tx('div', '', 'job' + (expanded ? ' isExpanded' : '') + (failed ? ' isFailed' : ''));
  card.dataset.jobId = j.id;

  const head = tx('div', '', 'jobHead');
  const pill = tx('span', j.recovering ? '自动恢复' : (states[j.state] || j.state), 'pill');
  pill.dataset.state = j.recovering ? 'queued' : j.state;
  head.append(pill, tx('span', detailDate(j.created), 'jobTime'));
  card.append(head);

  const metaRow = tx('div', '', 'jobMetaRow');
  if (!isImage && j.parent) metaRow.append(tx('span', '续拍', 'seqBadge'));
  const specs = tx('span', '', 'specGroup');
  const specItems = isImage
    ? [
        aspectLabels[inferAspectFromJob(j)] || '横图',
        j.engine && j.engine !== 'auto' ? ENGINE_BADGES[j.engine] : '',
        j.renderer === 'flow' && j.gpu ? j.gpu : ''
      ].filter(Boolean)
    : [
        (j.total_seconds || j.seconds) + ' 秒',
        j.shots?.length ? j.shots.length + ' 镜' : '',
        j.precision === 'bf16' ? 'BF16' : '',
        j.engine && j.engine !== 'auto' ? ENGINE_BADGES[j.engine] : '',
        j.renderer === 'flow'
          ? (j.gpu || (j.engine === 'api' ? 'Gemini API' : 'Flow'))
          : (j.quality === 'hd_fast' ? 'H3 · 极速 768p' : j.quality === 'fast' ? 'H3 · 草样 448p' : j.quality === 'hd' ? 'H3 · 精修 768p' : 'H3 GPU')
      ].filter(Boolean);
  for (const item of specItems) specs.append(tx('span', item, 'spec'));
  metaRow.append(specs);
  card.append(metaRow);

  const fullTitle = j.brief || j.prompt || '未命名创意';
  const promptEl = tx('p', fullTitle, 'jobPrompt' + (openPromptJobs.has(j.id) ? ' isOpen' : ''));
  promptEl.title = '点击展开或收起完整提示词';
  promptEl.onclick = () => {
    if (openPromptJobs.has(j.id)) openPromptJobs.delete(j.id);
    else openPromptJobs.add(j.id);
    promptEl.classList.toggle('isOpen');
  };
  card.append(promptEl);

  const segs = (j.shots || []).map(x => x.seconds).filter(n => n > 0);
  if (j.renderer === 'flow' && flowInfo?.online && !j.gpu?.startsWith('Gemini API') && !isImage && j.credits > 0 && (j.state === 'queued' || j.state === 'running')) {
    const n10 = segs.filter(n => n <= 10).length;
    card.append(tx('p', `预计消耗约 ${j.credits} 积分 · ${segs.length} 段（${[n10 ? n10 + '×10 秒' : '', segs.length - n10 ? segs.length - n10 + '×15 秒' : ''].filter(Boolean).join(' + ')}）`, 'statusLine'));
  }
  if (j.frame || j.refs) card.append(tx('p', (isImage ? `图生图 · ${j.refs} 张参考图` : j.frame ? '图生视频 · 首帧图' : `参考图生视频 · ${j.refs} 张参考图`), 'statusLine'));
  for (const line of String(j.note || '').split('\n').filter(Boolean)) {
    card.append(tx('p', line, 'statusLine' + (/回退|改用|跳变|未能/.test(line) ? ' statusWarn' : '')));
  }

  if (j.preparation?.length && !j.sampling?.length && j.state !== 'planning') {
    preparationDetail(j.preparation, card);
  } else {
    const live = buildLiveBox(j);
    if (live) card.append(live);
  }

  if (expanded && j.shots?.length) {
    const shotBox = tx('div', '', 'jobShots');
    renderShotRows(shotBox, j.shots, isImage, j.state === 'planning');
    card.append(shotBox);
  }

  const actions = tx('div', '', 'jobActions');

  if (j.state === 'done') {
    if (j.media_ready) {
      const pb = tx('button', isImage ? '▶ 查看' : '▶ 播放', 'actBtn actPrimary');
      pb.type = 'button';
      pb.onclick = () => openPreview(j);
      if (!isImage) bindHoverWarm(pb, j);
      actions.append(pb);
    }

    const busy = rerunningJobs.has(j.id);
    const rb = tx('button', busy ? '提交中…' : '重试', 'actBtn');
    rb.type = 'button';
    rb.disabled = busy;
    rb.title = '使用相同创意，重新生成全新提示词再跑一遍';
    rb.onclick = () => rerunJob(j);
    actions.append(rb);

    if (j.media_ready) {
      const rawUrl = mediaUrl(j);
      if (canShareMediaFile(isImage)) {
        const sv = tx('button', '存相册', 'actBtn');
        sv.type = 'button';
        sv.title = isImage ? '存入手机相册' : '存入手机相册，微信点「照片」发即为视频消息';
        sv.onclick = () => saveMediaToPhotos(j, sv);
        actions.append(sv);
      } else {
        const dl = tx('a', '下载', 'actBtn');
        dl.href = rawUrl + (rawUrl.includes('?') ? '&' : '?') + 'download=1';
        dl.download = '映室-' + j.id.slice(0, 8) + (isImage ? '.png' : '.mp4');
        actions.append(dl);
      }
    }

    if (isImage && j.media_ready) {
      const useRef = tx('button', '设为参考', 'actBtn');
      useRef.type = 'button';
      useRef.title = '加入当前主题素材图，用于发散创意、图生图或图生视频';
      useRef.onclick = () => addRefFromJob(j);
      actions.append(useRef);

      if ((currentTopic().directions || []).length) {
        const pinBtn = tx('button', '挂入当前方向', 'actBtn');
        pinBtn.type = 'button';
        pinBtn.title = '把这张图挂进当前创意方向卡里';
        pinBtn.onclick = () => attachImageJobToDirection(j);
        actions.append(pinBtn);
      }
    }

    if (!isImage && j.media_ready) {
      const seq = tx('button', '续拍', 'actBtn');
      seq.type = 'button';
      seq.onclick = () => {
        setStudioMode('direct');
        if ($('prompt').value.trim() && $('prompt').value !== j.brief && !confirm('当前输入框已有内容，要清空并从这条成片结尾续拍吗？')) return;
        creationKind = 'video';
        setWorkKind('video', true);
        paintMode();
        parentId = j.id;
        $('prompt').value = '';
        paintReply();
        changed();
        showFormMsg('写下接下来发生什么，所选时长为新增片段长度。');
        $('prompt').scrollIntoView({ behavior: 'smooth', block: 'center' });
        $('prompt').focus();
      };
      actions.append(seq);
    }
  }

  if (failed) {
    const busy = rerunningJobs.has(j.id);
    const rb = tx('button', busy ? '提交中…' : '重试', 'actBtn');
    rb.type = 'button';
    rb.disabled = busy;
    rb.onclick = () => rerunJob(j);
    actions.append(rb);

    const retry = tx('button', '修改创意', 'actBtn');
    retry.type = 'button';
    retry.onclick = () => fillComposerFromJob(j);
    actions.append(retry);
  }

  if (j.shots?.length) {
    const btnText = isImage ? (expanded ? '收起' : '描述') : (expanded ? '收起' : `分镜(${j.shots.length})`);
    const sb = tx('button', btnText, 'actBtn');
    sb.type = 'button';
    sb.onclick = () => {
      if (openShotJobs.has(j.id)) openShotJobs.delete(j.id);
      else openShotJobs.add(j.id);
      renderJobs();
    };
    actions.append(sb);

    const toTopic = tx('button', '作为新主题发散', 'actBtn');
    toTopic.type = 'button';
    toTopic.onclick = () => startTopicFromJob(j);
    actions.append(toTopic);
  }

  if (j.state === 'queued') {
    const cancelBtn = tx('button', '取消排队', 'actBtn');
    cancelBtn.type = 'button';
    cancelBtn.onclick = async () => {
      try {
        const tok = j.watch_token || jobToken(j.id);
        await api('cancel', { id: j.id, ...(tok ? { watch_token: tok } : {}) });
        await refresh();
      } catch (e) {
        showJobsMsg(e.message);
      }
    };
    actions.append(cancelBtn);
  }

  const tok = j.watch_token || jobToken(j.id);
  if (tok) {
    const lk = tx('button', copiedJobId === j.id ? '已复制 ✓' : '分享', 'actBtn actSubtle');
    lk.type = 'button';
    lk.onclick = async () => {
      const url = location.origin + location.pathname + '#job=' + j.id + '.' + tok;
      try {
        await navigator.clipboard.writeText(url);
        copiedJobId = j.id;
        lk.textContent = '已复制 ✓';
        setTimeout(() => {
          if (copiedJobId === j.id) copiedJobId = '';
          lk.textContent = '分享';
        }, 1600);
      } catch {
        showJobsMsg('分享链接：' + url, 8000);
      }
    };
    actions.append(lk);
  }

  if (actions.childElementCount) card.append(actions);
  return card;
}

function renderFailedDrawer(failedList) {
  const wrap = $('failedWrap');
  if (!wrap) return;
  wrap.replaceChildren();
  const curFilter = filters[workKind] || 'all';
  if (curFilter !== 'all' || !failedList.length) return;

  const details = document.createElement('details');
  details.className = 'failedFold';
  details.open = openFailedSections.has(workKind);

  const summary = document.createElement('summary');
  summary.className = 'failedSummary';
  const sumLeft = tx('span', `未完成 / 失败记录 (${failedList.length})`);
  const sumRight = tx('span', details.open ? '收起 ▴' : '展开 ▾', 'foldToggleText');
  summary.append(sumLeft, sumRight);
  details.append(summary);

  const kindSnapshot = workKind;
  details.ontoggle = () => {
    if (details.open) openFailedSections.add(kindSnapshot);
    else openFailedSections.delete(kindSnapshot);
    sumRight.textContent = details.open ? '收起 ▴' : '展开 ▾';
  };

  const fGrid = tx('div', '', 'jobGrid failedGrid');
  for (const j of failedList) fGrid.append(buildJobCard(j));
  details.append(fGrid);
  wrap.append(details);
}

function renderJobs() {
  const c = $('jobs');
  c.replaceChildren();

  const videoJobs = jobs.filter(j => jobKind(j) === 'video');
  const imageJobs = jobs.filter(j => jobKind(j) === 'image');
  updateWorkSwitch(videoJobs, imageJobs);

  const isImageView = workKind === 'image';
  const kindJobs = isImageView ? imageJobs : videoJobs;
  const activeDone = kindJobs.filter(j => !isFailedState(j.state));
  const failedList = kindJobs.filter(j => isFailedState(j.state));
  updateFilterTabs(activeDone);

  const curFilter = filters[workKind] || 'all';
  const seen = activeDone.filter(j =>
    curFilter === 'all' ||
    (curFilter === 'active' ? isActiveState(j.state) : j.state === 'done')
  );

  renderFailedDrawer(failedList);

  const bundleBtn = $('bundleDownloadBtn');
  if (bundleBtn) {
    const readyList = seen.filter(j => j.state === 'done' && j.media_ready).slice(0, 30);
    bundleBtn.hidden = readyList.length < 2;
    if (readyList.length >= 2) {
      bundleBtn.textContent = `打包下载 (${readyList.length})`;
      bundleBtn.onclick = () => {
        const ids = readyList.map(j => j.id).join(',');
        const toks = readyList.map(j => j.watch_token || jobToken(j.id) || '').join(',');
        location.href = 'api/bundle?ids=' + encodeURIComponent(ids) + '&tokens=' + encodeURIComponent(toks);
      };
    }
  }

  if (!seen.length) {
    renderPager(0, 1, 1, 0, 0);
    c.append(tx('div', emptyLibraryText(isImageView, curFilter), 'empty'));
    return;
  }

  const totalPages = Math.max(1, Math.ceil(seen.length / PAGE_SIZE));
  const page = Math.min(Math.max(1, pages[workKind] || 1), totalPages);
  pages[workKind] = page;
  const startIdx = (page - 1) * PAGE_SIZE;
  const pageItems = seen.slice(startIdx, startIdx + PAGE_SIZE);

  for (const j of pageItems) c.append(buildJobCard(j));
  renderPager(seen.length, page, totalPages, startIdx, pageItems.length);
}

async function recoverGuestJobs(current) {
  const known = new Set(current.map(j => j.id));
  const wanted = new Map();
  for (const x of localRead('tokens', []).slice(-12)) {
    if (x?.id && x?.token && !known.has(x.id)) wanted.set(x.id, x.token);
  }
  const cur = currentTopic();
  for (const d of cur.directions || []) {
    for (const ref of [...(d.imageJobs || []), ...(d.videoJobs || [])]) {
      const tok = ref.token || jobToken(ref.id);
      if (ref.id && tok && !known.has(ref.id)) wanted.set(ref.id, tok);
    }
  }
  const missing = [...wanted.entries()].slice(0, 16);
  if (!missing.length) return current;
  const found = await Promise.all(missing.map(async ([id, tok]) => {
    try {
      return (await api('creation/' + encodeURIComponent(id) + '?token=' + encodeURIComponent(tok))).job;
    } catch (e) {
      if (String(e?.message || '').includes('没有此任务')) forgetJobToken(id);
      return null;
    }
  }));
  const merged = [...current, ...found.filter(Boolean)];
  merged.sort((a, b) => (b.created || 0) - (a.created || 0));
  return merged;
}

async function refresh(first = false) {
  try {
    const d = await api('state');
    const prev = role;
    if (Number.isFinite(d.now)) serverClockOffset = d.now - Math.floor(Date.now() / 1000);
    showRole(d.role || 'guest');
    const owner = role === 'owner';
    jobTotals = d.job_totals || null;
    rememberJobs(d.jobs || []);
    jobs = owner ? (d.jobs || []) : await recoverGuestJobs(d.jobs || []);
    rememberJobs(jobs);

    const w = d.worker || {};
    onlineModes = d.online_modes || null;
    flowInfo = d.flow || null;
    paintMode();
    paintWorkerStatus(w);
    $('preparation').replaceChildren();
    preparationDetail(w.preparation, $('preparation'));
    $('preparation').hidden = !w.preparation?.length;

    if (focusJobId) {
      const target = jobs.find(j => j.id === focusJobId);
      focusJobId = '';
      if (target) {
        warmPreview(target);
        const k = jobKind(target);
        setWorkKind(k, true);
        filters[k] = 'all';
        if (isFailedState(target.state)) {
          openFailedSections.add(k);
        } else {
          const idx = jobs.filter(j => jobKind(j) === k && !isFailedState(j.state)).findIndex(j => j.id === target.id);
          pages[k] = idx >= 0 ? Math.floor(idx / PAGE_SIZE) + 1 : 1;
        }
      }
    }

    if (first || prev !== role) {
      if (Array.isArray(d.topics) && d.topics.length) {
        mergeServerTopics(d.topics);
      }
      if (!topics.length) {
        const local = localRead('draft', null);
        const draft = owner ? (d.draft || (local ? { ...local, parent: '' } : null)) : local;
        topics = [newTopic(draft || {})];
        loadTopicIntoDom(topics[0], first);
      } else {
        loadTopicIntoDom(currentTopic(), first);
      }
      const cur = currentTopic();
      $('draftStatus').textContent = topicHasContent(cur) ? '已同步' : '';
      if (Array.isArray(d.topics) && d.topics.length) {
        TopicStore.persist({ activeId: cur.id, topics }).catch(() => {});
      }
      const current = jobs.find(j => j.state === 'planning') ||
        jobs.find(j => j.state === 'running') ||
        jobs.find(j => j.state === 'queued');
      if (!workKindInitialized) {
        const hasVideos = jobs.some(j => jobKind(j) === 'video');
        const hasImages = jobs.some(j => jobKind(j) === 'image');
        const initialKind = current
          ? jobKind(current)
          : (cur.kind === 'image' || (!hasVideos && hasImages))
            ? 'image'
            : 'video';
        setWorkKind(initialKind, false);
      }
      if (current) watchJob(current);
      else renderShots(jobs.find(j => jobKind(j) === creationKind) || jobs[0] || null);
    } else if (activeJob) {
      const live = jobs.find(j => j.id === activeJob);
      if (live) renderShots(live);
    }

    renderExploreStage(true);
    renderTopicTray();
    renderJobs();
    if (previewJob) {
      const current = jobs.find(j => j.id === previewJob);
      if (current) renderPreview(current);
    }
    if (first) $('submit').disabled = false;
  } catch {
    if (first) {
      if (!topics.length) topics = [newTopic(localRead('draft', null) || {})];
      loadTopicIntoDom(currentTopic());
      $('submit').disabled = false;
    }
    $('workerSeen').dataset.online = '0';
    $('workerSeen').textContent = '重连中…';
  }
}

// ---------- Event Listeners ----------
if ($('historyToggle')) {
  $('historyToggle').onclick = () => {
    trayOpen = !trayOpen;
    renderTopicTray();
  };
}

if ($('studioModeSwitch')) {
  $('studioModeSwitch').onclick = e => {
    const b = e.target.closest('[data-studio-mode]');
    if (!b) return;
    setStudioMode(b.dataset.studioMode, true);
  };
}

if ($('newTopicBtn')) {
  $('newTopicBtn').onclick = () => {
    const fresh = newTopic({ kind: creationKind, videoEngine: 'auto', imageEngine: 'auto', aspect: imageAspect, quality: videoQuality, seconds: duration });
    topics.unshift(fresh);
    trayOpen = false;
    loadTopicIntoDom(fresh, true);
    save('已新建主题');
    $('prompt').focus();
  };
}

const dropZone = $('feedDropZone');
if (dropZone) {
  dropZone.addEventListener('dragover', e => {
    e.preventDefault();
    dropZone.classList.add('isDragOver');
  });
  dropZone.addEventListener('dragleave', e => {
    if (!dropZone.contains(e.relatedTarget)) dropZone.classList.remove('isDragOver');
  });
  dropZone.addEventListener('drop', e => {
    e.preventDefault();
    dropZone.classList.remove('isDragOver');
    if (e.dataTransfer?.files?.length) addRefs([...e.dataTransfer.files]);
  });
}

$('refInput').onchange = e => {
  addRefs([...e.target.files]);
  e.target.value = '';
};

document.querySelectorAll('[name=refUse]').forEach(el => {
  el.onchange = () => {
    paintMode();
  };
});

document.querySelectorAll('[name=creationKind]').forEach(el => {
  el.onchange = () => {
    creationKind = el.value;
    if (creationKind === 'image') parentId = '';
    setWorkKind(creationKind, true);
    paintMode();
    paintReply();
    if (!boardJob || !isActiveState(boardJob.state)) {
      renderShots(jobs.find(j => jobKind(j) === creationKind) || null);
    }
    renderJobs();
    changed();
  };
});

document.querySelectorAll('[name=imageAspect]').forEach(el => {
  el.onchange = () => {
    imageAspect = el.value;
    changed();
  };
});

document.querySelectorAll('[name=videoQuality]').forEach(el => {
  el.onchange = () => {
    videoQuality = el.value;
    paintMode();
    changed();
  };
});

$('prompt').oninput = () => {
  showFormMsg('');
  changed();
};

if ($('styleAnchorInput')) {
  $('styleAnchorInput').oninput = () => changed();
}

$('clearPrompt').onclick = () => clearComposer('已清空', true);

$('duration').oninput = () => {
  duration = snapDuration($('duration').value);
  durations();
  changed();
};

$('durationStops').onclick = e => {
  const b = e.target.closest('[data-sec]');
  if (!b) return;
  const next = snapDuration(b.dataset.sec);
  if (next === duration) return;
  duration = next;
  durations();
  changed();
};

$('workSwitch').onclick = e => {
  const b = e.target.closest('[data-work-kind]');
  if (!b) return;
  const next = b.dataset.workKind;
  if (next === workKind) return;
  setWorkKind(next, true);
  renderJobs();
};

$('workSwitch').onkeydown = e => {
  if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
  e.preventDefault();
  const next = workKind === 'video' ? 'image' : 'video';
  setWorkKind(next, true);
  renderJobs();
  $(next === 'image' ? 'kindImageTab' : 'kindVideoTab').focus();
};

$('tabs').onclick = e => {
  const b = e.target.closest('[data-filter]');
  if (!b) return;
  const next = b.dataset.filter;
  if (filters[workKind] === next) return;
  filters[workKind] = next;
  pages[workKind] = 1;
  renderJobs();
};

if ($('exploreBtn')) {
  $('exploreBtn').onclick = () => exploreDirections(null, '');
}
if ($('batchImagesBtn')) {
  $('batchImagesBtn').onclick = () => batchGenerateImages();
}
if ($('exploreMoreBtn')) {
  $('exploreMoreBtn').onclick = () => exploreDirections(null, '请跳出已有方向，换一批截然不同的创意视角与视觉手法。');
}
if ($('exportPitchBtn')) $('exportPitchBtn').onclick = () => exportPitchHtml();
if ($('exportPitchBtn2')) $('exportPitchBtn2').onclick = () => exportPitchHtml();

$('submit').onclick = async () => {
  const b = $('submit');
  const topic = currentTopic();
  const rawPrompt = $('prompt').value.trim();
  if (!rawPrompt) {
    showFormMsg('先写下一段画面创意或需求。');
    $('prompt').focus();
    return;
  }
  const prompt = (studioMode === 'direct' ? rawPrompt : combineWithStyle(topic.styleAnchor, rawPrompt)).slice(0, 8000);
  const topicRefs = topic.refs || [];
  const allowRefs = !parentId && (creationKind === 'image' || videoEngine !== 'h3');
  const maxRefN = creationKind === 'image' ? 4 : ((videoEngine === 'api' || !flowInfo?.online) ? 6 : 7);
  const refPayload = (!allowRefs || !topicRefs.length)
    ? {}
    : (creationKind === 'video' && refUse() === 'frame')
      ? { frame: topicRefs[0].id }
      : { refs: topicRefs.slice(0, maxRefN).map(r => r.id) };

  b.disabled = true;
  b.dataset.busy = '1';
  b.textContent = '正在提交…';
  requestId = requestId || crypto.randomUUID();
  try {
    const r = await api('create', {
      prompt,
      kind: creationKind,
      engine: activeEngine(),
      aspect: imageAspect,
      precision: modelMode,
      ...(creationKind === 'image' ? {} : { quality: videoQuality }),
      ...refPayload,
      seconds: creationKind === 'image' ? 0 : snapDuration(duration),
      parent: parentId,
      request_id: requestId
    });
    requestId = null;
    rememberJobs([r.job]);
    parentId = '';
    paintReply();
    save('本地已保存');

    setWorkKind(jobKind(r.job), true);
    if (filters[workKind] === 'done') filters[workKind] = 'all';
    pages[workKind] = 1;
    boardManual = null;
    showFormMsg('已提交生成。', 3500);
    watchJob(r.job);
    await refresh();
  } catch (e) {
    showFormMsg(e.message, 5500);
  } finally {
    b.disabled = false;
    delete b.dataset.busy;
    b.textContent = creationKind === 'image' ? '生成图片' : '生成视频';
  }
};

// ---------- Boot & polling ----------
async function boot() {
  const savedMode = localRead('studio-mode', 'pitch');
  studioMode = savedMode === 'direct' ? 'direct' : 'pitch';
  const savedKind = localRead('work-kind', '');
  if (savedKind === 'video' || savedKind === 'image') {
    workKind = savedKind;
    workKindInitialized = true;
  }
  const stored = await TopicStore.load();
  if (stored?.topics?.length) {
    topics = stored.topics.map(newTopic);
    activeTopicId = stored.activeId && topics.some(t => t.id === stored.activeId) ? stored.activeId : topics[0].id;
    loadTopicIntoDom(currentTopic(), true);
  }
  setStudioMode(studioMode, false);
  renderJobs();
  const hash = new URLSearchParams(location.hash.slice(1));
  const token = hash.get('activate');
  const shared = hash.get('job');
  if (token || shared) history.replaceState(null, '', location.pathname + location.search);
  if (token) {
    try {
      await api('activate', { token });
      $('activationMsg').textContent = '此浏览器已连接到你的工作台。';
      setTimeout(() => {
        if ($('activationMsg').textContent.includes('已连接到你的工作台')) $('activationMsg').textContent = '';
      }, 4500);
    } catch (e) {
      $('activationMsg').textContent = e.message;
    }
  }
  if (shared) {
    const [jid, jtok] = shared.split('.');
    if (/^[a-f0-9]{32}$/.test(jid || '') && /^[a-f0-9]{32}$/.test(jtok || '')) {
      rememberJobs([{ id: jid, watch_token: jtok }]);
      focusJobId = jid;
      $('activationMsg').textContent = '已打开分享作品，正在同步进度…';
      setTimeout(() => {
        if ($('activationMsg').textContent.includes('正在同步进度')) $('activationMsg').textContent = '';
      }, 4000);
    }
  }
  await refresh(true);
}

window.addEventListener('hashchange', () => {
  if (location.hash.startsWith('#activate=') || location.hash.startsWith('#job=')) boot();
});

let lastMobile = isMobileViewport();
window.addEventListener('resize', () => {
  renderShots();
  const nowMobile = isMobileViewport();
  if (nowMobile !== lastMobile) {
    lastMobile = nowMobile;
    if (lastWorkerState !== null) paintWorkerStatus(lastWorkerState);
    renderJobs();
  }
});

boot();
setInterval(() => {
  if (!document.hidden) refresh(!logged);
}, 5000);

// ---------- Preview modal & ultra-light fast loading ----------
let previewWatch = 0;
let previewAbort = null;
let previewBlobUrl = '';
let previewLoadGen = 0;

function clearPreview() {
  previewLoadGen++;
  if (previewAbort) {
    try { previewAbort.abort(); } catch {}
    previewAbort = null;
  }
  if (previewBlobUrl) {
    try { URL.revokeObjectURL(previewBlobUrl); } catch {}
    previewBlobUrl = '';
  }
  stopPlaybackCheck();
  stopPlaybackCheck = () => {};
  clearInterval(previewWatch);
  previewWatch = 0;
  const frame = $('frame');
  for (const v of frame.querySelectorAll('video')) {
    v.onwaiting = null;
    v.onplaying = null;
    v.onerror = null;
    v.onloadedmetadata = null;
    v.pause();
    v.removeAttribute('src');
    v.load();
  }
  frame.replaceChildren();
}

function mediaUrl(j, preview = false, bust = 0) {
  const tok = j.watch_token || jobToken(j.id);
  const q = [];
  if (preview && j.media_ver) q.push('v=' + encodeURIComponent(j.media_ver));
  if (tok) q.push('token=' + encodeURIComponent(tok));
  if (bust) q.push('r=' + bust);
  return 'api/' + (preview ? 'preview/' : 'media/') + encodeURIComponent(j.id) + (q.length ? '?' + q.join('&') : '');
}

function thumbUrl(j, size = 'sm') {
  const tok = j.watch_token || jobToken(j.id);
  const q = ['size=' + (size === 'lg' ? 'lg' : 'sm')];
  if (j.media_ver) q.push('v=' + encodeURIComponent(j.media_ver));
  if (tok) q.push('token=' + encodeURIComponent(tok));
  return 'api/thumb/' + encodeURIComponent(j.id) + '?' + q.join('&');
}

function stripUrl(j) {
  const tok = j.watch_token || jobToken(j.id);
  const q = [];
  if (j.media_ver) q.push('v=' + encodeURIComponent(j.media_ver));
  if (tok) q.push('token=' + encodeURIComponent(tok));
  return 'api/strip/' + encodeURIComponent(j.id) + (q.length ? '?' + q.join('&') : '');
}

const PREVIEW_CACHE_MAX_BYTES = 1.5 * 1024 * 1024;
const PreviewCache = (() => {
  const NAME = 'yingshi-preview-v2';
  const MAX_DISK = 24;
  const MAX_MEM = 12;
  const mem = new Map();
  function keyFor(j) {
    return new URL('api/preview/' + encodeURIComponent(j.id) + '?v=' + encodeURIComponent(j.media_ver || 'v2'), location.href).href;
  }
  function touchMem(k, blob) {
    mem.delete(k);
    mem.set(k, blob);
    while (mem.size > MAX_MEM) mem.delete(mem.keys().next().value);
  }
  async function get(j) {
    const k = keyFor(j);
    if (mem.has(k)) return mem.get(k);
    if (typeof caches === 'undefined') return null;
    try {
      const box = await caches.open(NAME);
      const hit = await box.match(k);
      if (!hit) return null;
      const blob = await hit.blob();
      if (blob.size > 0) {
        touchMem(k, blob);
        return blob;
      }
    } catch {}
    return null;
  }
  async function put(j, blob) {
    if (!blob || blob.size <= 0 || blob.size > PREVIEW_CACHE_MAX_BYTES) return;
    const k = keyFor(j);
    touchMem(k, blob);
    if (typeof caches === 'undefined') return;
    try {
      const box = await caches.open(NAME);
      await box.put(k, new Response(blob, { headers: { 'Content-Type': 'video/mp4' } }));
      const keys = await box.keys();
      if (keys.length > MAX_DISK) {
        await Promise.all(keys.slice(0, keys.length - MAX_DISK).map(old => box.delete(old)));
      }
    } catch {}
  }
  return { get, put };
})();

const warmingPreviews = new Map();

function warmPreview(j) {
  if (!j || jobKind(j) !== 'video' || j.state !== 'done' || !j.media_ready || j.preview_status !== 'ready') return;
  if ((j.total_seconds || j.seconds || 0) > 45) return;
  if (warmingPreviews.has(j.id)) return;
  const p = (async () => {
    try {
      if (await PreviewCache.get(j)) return;
      const ctrl = new AbortController();
      const timer = setTimeout(() => ctrl.abort(), 12000);
      try {
        const res = await fetch(mediaUrl(j, true), { credentials: 'same-origin', signal: ctrl.signal });
        if (!res.ok) return;
        const total = Number(res.headers.get('Content-Length') || 0);
        if (total > PREVIEW_CACHE_MAX_BYTES) {
          ctrl.abort();
          return;
        }
        const blob = await res.blob();
        if (blob.size > 0 && blob.size <= PREVIEW_CACHE_MAX_BYTES) {
          await PreviewCache.put(j, blob);
        }
      } finally {
        clearTimeout(timer);
      }
    } catch {} finally {
      warmingPreviews.delete(j.id);
    }
  })();
  warmingPreviews.set(j.id, p);
}

function bindHoverWarm(el, j) {
  if (!el || !j || jobKind(j) !== 'video') return;
  let t = 0;
  el.addEventListener('pointerenter', e => {
    if (e.pointerType !== 'mouse') return;
    clearTimeout(t);
    t = setTimeout(() => warmPreview(j), 150);
  });
  el.addEventListener('pointerleave', () => clearTimeout(t));
}

function fmtKb(bytes) {
  const n = Number(bytes) || 0;
  if (n >= 1024 * 1024) return (n / (1024 * 1024)).toFixed(1) + ' MB';
  return Math.max(1, Math.round(n / 1024)) + ' KB';
}

function bufferedEnd(v, at) {
  let end = 0;
  for (let i = 0; i < v.buffered.length; i++) {
    const a = v.buffered.start(i);
    const b = v.buffered.end(i);
    if (a <= at + 0.5 && b > end) end = b;
  }
  return end;
}

function playPreview(v, readyMsg = '') {
  v.play().catch(e => {
    if (!$('frame').contains(v)) return;
    v.dataset.playError = e.name;
    $('previewStatus').textContent = e.name === 'NotAllowedError'
      ? (readyMsg || '极速预览已就绪，点击画面或「播放」即可观看。')
      : '视频未能自动起播，请点击「播放／重试」或下载原片。';
    $('retryPreview').hidden = false;
  });
}

function checkPlayback(v, j) {
  const run = new URLSearchParams(location.search).get('playback_check');
  if (!/^[a-f0-9]{16}$/.test(run || '')) return () => {};
  const start = performance.now();
  const events = [];
  const controller = new AbortController();
  let active = true;
  let probeTimer;
  for (const event of ['loadedmetadata', 'loadeddata', 'playing', 'waiting', 'stalled', 'error']) {
    v.addEventListener(event, () => {
      events.push([event, Math.round(v.currentTime * 10) / 10, v.readyState]);
      if (events.length > 12) events.shift();
    });
  }
  const timer = setTimeout(async () => {
    let bytes = 0;
    let status = 0;
    let probeError = '';
    let total = 0;
    const began = performance.now();
    probeTimer = setTimeout(() => controller.abort(), 12000);
    try {
      const res = await fetch(mediaUrl(j, true), {
        headers: { Range: 'bytes=0-65535' },
        cache: 'no-store',
        signal: controller.signal
      });
      status = res.status;
      total = Number((res.headers.get('Content-Range') || '').split('/')[1]) || 0;
      if (res.ok) {
        const reader = res.body.getReader();
        while (true) {
          const chunk = await reader.read();
          if (chunk.done) break;
          bytes += chunk.value.length;
        }
      }
    } catch (e) {
      probeError = e.name;
    } finally {
      clearTimeout(probeTimer);
    }
    if (!active) return;
    const report = {
      run,
      elapsed: Math.round(performance.now() - start),
      seconds: Math.round(v.currentTime * 10) / 10,
      ready: v.readyState,
      network: v.networkState,
      paused: v.paused,
      error: v.error?.code || 0,
      playError: v.dataset.playError || '',
      buffered: v.buffered.length ? v.buffered.end(v.buffered.length - 1) : 0,
      status,
      bytes,
      total,
      bps: Math.round(bytes / ((performance.now() - began) / 1000)),
      probeError,
      events
    };
    try {
      const res = await fetch('api/health?playback_check=' + encodeURIComponent(btoa(JSON.stringify(report))), { cache: 'no-store' });
      if (active && res.ok) $('previewStatus').textContent += ' 检测结果已送达。';
    } catch {
      if (active) $('previewStatus').textContent += ' 检测结果发送失败。';
    }
  }, 10000);
  return () => {
    active = false;
    clearTimeout(timer);
    clearTimeout(probeTimer);
    controller.abort();
  };
}

function renderPreview(j, forceReload = false) {
  const image = j.kind === 'image';
  const frame = $('frame');
  const state = image ? 'ready' : (j.preview_status || 'pending');
  const key = j.id + ':' + state;
  if (!forceReload && frame.dataset.preview === key) return;
  frame.dataset.preview = key;

  clearPreview();
  const gen = previewLoadGen;
  $('retryPreview').hidden = true;
  $('retryPreview').textContent = '播放／重试';

  const rawUrl = mediaUrl(j);
  const canSave = canShareMediaFile(image);
  const saveBtn = $('saveToPhotos');
  if (saveBtn) {
    saveBtn.hidden = !canSave;
    saveBtn.disabled = false;
    saveBtn.textContent = '存相册';
    saveBtn.onclick = canSave ? () => saveMediaToPhotos(j, saveBtn, m => { $('previewStatus').textContent = m; }) : null;
  }
  $('downloadFilm').hidden = canSave;
  $('downloadFilm').href = rawUrl + (rawUrl.includes('?') ? '&' : '?') + 'download=1';
  $('downloadFilm').download = '映室-' + j.id.slice(0, 8) + (image ? '.png' : '.mp4');
  $('previewHeading').textContent = image ? '图片预览' : '成片预览';
  $('downloadFilm').textContent = image ? '下载原图' : '下载高清原片';

  if (image) {
    const img = document.createElement('img');
    const lightUrl = thumbUrl(j, 'lg');
    $('previewStatus').textContent = '正在加载轻量预览…';
    img.onload = () => {
      if (gen !== previewLoadGen) return;
      $('previewStatus').textContent = canSave ? '点「存相册」→ 选「存储图像」即可保存 2K 原图。' : '轻量预览 · 点右下角可下载 2K 无损原图。';
      $('retryPreview').hidden = true;
    };
    img.onerror = () => {
      if (gen !== previewLoadGen) return;
      if (!img.dataset.fb) {
        img.dataset.fb = '1';
        img.src = rawUrl;
        return;
      }
      $('previewStatus').textContent = '图片加载较慢或中断，可重试或直接下载原图。';
      $('retryPreview').hidden = false;
      $('retryPreview').textContent = '重新加载';
    };
    img.src = lightUrl + (forceReload ? '&r=' + Date.now() : '');
    img.alt = j.brief || '生成图片';
    frame.replaceChildren(img);
    return;
  }

  const readyText = canSave
    ? '点「存相册」→ 选「存储视频」，再到微信「照片」发即为视频。'
    : '360p 极速预览 · 下载可获取高清原片。';
  $('previewStatus').textContent = state === 'ready'
    ? '正在拉取 360p 极速预览…'
    : state === 'failed'
      ? '预览转码暂未成功，后台会自动重试；高清原片可直接下载。'
      : '360p 极速预览生成中（通常几秒内完成）；高清原片已就绪，可直接下载。';

  if (state !== 'ready') return;

  // Instant local cache hit -> 0ms offline-safe playback; otherwise show poster + 6-frame storyboard strip while buffering 360p MP4.
  const loadBox = tx('div', '', 'previewLoadBox');
  const posterImg = document.createElement('img');
  posterImg.className = 'previewPosterBg';
  posterImg.src = thumbUrl(j, 'sm');
  posterImg.alt = '';
  posterImg.onerror = () => posterImg.remove();
  const overlay = tx('div', '', 'previewLoadOverlay');
  const titleEl = tx('strong', '正在缓冲 360p 极速预览…');
  const track = tx('div', '', 'previewProgTrack');
  const fill = tx('div', '', 'previewProgFill');
  track.append(fill);
  const subEl = tx('span', '检查本地缓存…');
  overlay.append(titleEl, track, subEl);
  const stripWrap = tx('div', '', 'previewStripWrap');
  stripWrap.hidden = true;
  const stripImg = document.createElement('img');
  stripImg.className = 'previewStripImg';
  stripImg.alt = '关键帧速览';
  stripImg.onload = () => {
    if (gen === previewLoadGen) stripWrap.hidden = false;
  };
  stripImg.onerror = () => stripWrap.remove();
  stripWrap.append(stripImg, tx('span', '6 帧速览已就绪 · 完整预览缓冲中', 'previewStripCap'));
  loadBox.append(posterImg, overlay, stripWrap);
  frame.replaceChildren(loadBox);

  const attachVideo = (srcUrl, sizeText = '', fromCache = false, streaming = false) => {
    if (gen !== previewLoadGen || previewJob !== j.id) return;
    const v = document.createElement('video');
    v.src = srcUrl;
    v.poster = thumbUrl(j, 'sm');
    v.controls = true;
    v.playsInline = true;
    v.preload = 'auto';
    v.setAttribute('aria-label', j.brief || '成片预览');
    const doneMsg = fromCache
      ? `本地缓存秒开（${sizeText}）· 不依赖网络 · 可下载高清原片。`
      : streaming
        ? '长片流式极速播放（360p 边下边播）· 下载可获取高清原片。'
        : (sizeText ? `360p 极速预览已就绪（${sizeText}）· 已存本地缓存，下次秒开。` : readyText);
    if (streaming) {
      v.onwaiting = () => {
        if (gen === previewLoadGen) $('previewStatus').textContent = '长片缓冲中…';
      };
    }
    v.onplaying = () => {
      if (gen !== previewLoadGen) return;
      delete v.dataset.playError;
      $('previewStatus').textContent = doneMsg;
      $('retryPreview').hidden = true;
    };
    v.onerror = () => {
      if (gen !== previewLoadGen) return;
      $('previewStatus').textContent = '视频播放异常，请点击「重新加载」或下载高清原片。';
      $('retryPreview').textContent = '重新加载';
      $('retryPreview').hidden = false;
    };
    frame.replaceChildren(v);
    stopPlaybackCheck = checkPlayback(v, j);
    $('previewStatus').textContent = doneMsg;
    playPreview(v, sizeText ? `${fromCache ? '本地缓存' : '360p 极速预览'}已就绪（${sizeText}），点画面即可播放。` : '');
  };

  (async () => {
    if (!forceReload) {
      let cached = await PreviewCache.get(j);
      if (gen !== previewLoadGen || previewJob !== j.id) return;
      if (!cached && warmingPreviews.has(j.id)) {
        stripImg.src = stripUrl(j);
        subEl.textContent = '正在完成预热缓冲…';
        await warmingPreviews.get(j.id);
        if (gen !== previewLoadGen || previewJob !== j.id) return;
        cached = await PreviewCache.get(j);
      }
      if (cached) {
        const blobUrl = URL.createObjectURL(cached);
        previewBlobUrl = blobUrl;
        attachVideo(blobUrl, fmtKb(cached.size), true);
        return;
      }
    }
    if (gen !== previewLoadGen || previewJob !== j.id) return;
    if (!stripImg.src) stripImg.src = stripUrl(j);
    subEl.textContent = '连接中…';

    const ctrl = new AbortController();
    previewAbort = ctrl;
    const pUrl = mediaUrl(j, true, forceReload ? Date.now() : 0);
    let lastByteAt = Date.now();
    const stallGuard = setInterval(() => {
      if (gen !== previewLoadGen) {
        clearInterval(stallGuard);
        return;
      }
      if (Date.now() - lastByteAt > 15000) {
        clearInterval(stallGuard);
        try { ctrl.abort(); } catch {}
      }
    }, 2000);

    try {
      const res = await fetch(pUrl, { credentials: 'same-origin', signal: ctrl.signal });
      if (!res.ok) throw new Error('HTTP ' + res.status);
      const total = Number(res.headers.get('Content-Length') || 0);
      if (total > PREVIEW_CACHE_MAX_BYTES || !res.body) {
        clearInterval(stallGuard);
        try { ctrl.abort(); } catch {}
        attachVideo(pUrl, '', false, true);
        return;
      }
      const reader = res.body.getReader();
      const chunks = [];
      let received = 0;
      const began = performance.now();
      while (true) {
        const { value, done } = await reader.read();
        if (gen !== previewLoadGen) return;
        if (done) break;
        chunks.push(value);
        received += value.byteLength;
        lastByteAt = Date.now();
        const pct = total > 0 ? Math.min(99, Math.round((received / total) * 100)) : 50;
        fill.style.width = Math.max(8, pct) + '%';
        const sec = Math.max(0.2, (performance.now() - began) / 1000);
        const speed = fmtKb(received / sec) + '/s';
        subEl.textContent = total > 0
          ? `${pct}% · ${fmtKb(received)} / ${fmtKb(total)} · ${speed}`
          : `已下载 ${fmtKb(received)} · ${speed}`;
        $('previewStatus').textContent = total > 0
          ? `正在缓冲 360p 极速预览（${pct}%）…`
          : `正在缓冲 360p 极速预览（${fmtKb(received)}）…`;
      }
      clearInterval(stallGuard);
      if (gen !== previewLoadGen) return;
      fill.style.width = '100%';
      const blob = new Blob(chunks, { type: 'video/mp4' });
      PreviewCache.put(j, blob);
      const blobUrl = URL.createObjectURL(blob);
      previewBlobUrl = blobUrl;
      attachVideo(blobUrl, fmtKb(blob.size), false);
    } catch {
      clearInterval(stallGuard);
      if (gen !== previewLoadGen || previewJob !== j.id) return;
      titleEl.textContent = stripWrap.hidden ? '网络较慢或连接中断' : '视频缓冲中断（上方可先看关键帧速览）';
      subEl.textContent = '可点击下方「重新加载」，或直接「下载高清原片」保存到相册观看';
      fill.style.width = '0%';
      $('previewStatus').textContent = '预览加载超时或中断，可重试或直接下载高清原片。';
      $('retryPreview').textContent = '重新加载';
      $('retryPreview').hidden = false;
    }
  })();
}

function openPreview(j) {
  if (!j.media_ready || !j.id) return;
  previewJob = j.id;
  delete $('frame').dataset.preview;
  $('preview').showModal();
  renderPreview(j);
}

$('retryPreview').onclick = () => {
  const j = findJobById(previewJob);
  const v = $('frame').querySelector('video');
  if (v && !v.error && v.readyState >= 2) {
    playPreview(v);
    return;
  }
  if (j) renderPreview(j, true);
};

$('closePreview').onclick = () => $('preview').close();
$('preview').onclose = () => {
  previewJob = '';
  clearPreview();
  delete $('frame').dataset.preview;
};

function paintReply() {
  const j = jobs.find(x => x.id === parentId);
  const showReply = studioMode === 'direct' && Boolean(parentId);
  $('reply').hidden = !showReply;
  $('replyText').textContent = showReply
    ? '续拍 · ' + ((j?.brief || j?.prompt || '原片').slice(0, 36))
    : '';
  if (showReply) $('prompt').placeholder = '写接下来发生什么…';
  syncComposerMeta();
}

$('newIdea').onclick = () => {
  parentId = '';
  paintReply();
  changed();
};
