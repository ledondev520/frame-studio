'use strict';

const $ = id => document.getElementById(id);
const tx = (tag, text, cls) => {
  const n = document.createElement(tag);
  if (text !== undefined && text !== null) n.textContent = text;
  if (cls) n.className = cls;
  return n;
};

// Solar Icons (480 Design, CC BY 4.0): Linear 为常态，Bold 用于选中态
const ICON_PATHS = {
  x: '<g fill="none" stroke="currentColor" stroke-linecap="round" stroke-width="1.5"><path d="M19.0068 5L5.00684 19"/><path d="M19 19L5 5"/></g>',
  plus: '<g fill="none" stroke="currentColor" stroke-linecap="round" stroke-width="1.5"><path d="M4 12L20 12"/><path d="M12.0204 4L12.0205 20.0003"/></g>',
  play: '<path fill="none" stroke="currentColor" stroke-linecap="round" stroke-width="1.5" d="M3 5.0329L3 18.9671C3 21.2763 5.53435 22.736 7.59662 21.6145L20.4086 14.6474C22.5305 13.4935 22.5305 10.5065 20.4086 9.35258L7.59661 2.38548C5.53435 1.26402 3 2.72368 3 5.0329Z"/>',
  sparkles: '<g fill="none" stroke="currentColor" stroke-linecap="round" stroke-width="1.5"><path d="M6.37599 6.96137L3.65785 8.03339C2.78072 8.37932 2.78072 9.62067 3.65784 9.96661L6.37599 11.0386C6.64378 11.1442 6.85575 11.3562 6.96137 11.624L8.03339 14.3422C8.37932 15.2193 9.62067 15.2193 9.96661 14.3422L11.0386 11.624C11.1442 11.3562 11.3562 11.1442 11.624 11.0386L14.3422 9.96661C15.2193 9.62068 15.2193 8.37932 14.3422 8.03339L11.624 6.96137C11.3562 6.85576 11.1442 6.64378 11.0386 6.37599L9.96661 3.65785C9.62068 2.78072 8.37932 2.78072 8.03339 3.65784L6.96137 6.37599C6.85576 6.64378 6.64378 6.85575 6.37599 6.96137Z"/><path d="M15.3781 15.6879L13.3481 16.4885C12.884 16.6715 12.884 17.3285 13.3481 17.5115L15.3781 18.3121C15.5198 18.368 15.632 18.4802 15.6879 18.6219L16.4885 20.6519C16.6715 21.116 17.3285 21.116 17.5115 20.6519L18.3121 18.6219C18.368 18.4802 18.4802 18.368 18.6219 18.3121L20.6519 17.5115C21.116 17.3285 21.116 16.6715 20.6519 16.4885L18.6219 15.6879C18.4802 15.632 18.368 15.5198 18.3121 15.3781L17.5115 13.3481C17.3285 12.884 16.6715 12.884 16.4885 13.3481L15.6879 15.3781C15.632 15.5198 15.5198 15.632 15.3781 15.6879Z"/></g>',
  star: '<path fill="none" stroke="currentColor" stroke-linecap="round" stroke-width="1.5" d="M6.67589 7.62805L6.03954 7.77203C3.57986 8.32856 2.35002 8.60682 2.05742 9.54773C1.76482 10.4886 2.60325 11.4691 4.2801 13.4299L4.71392 13.9372C5.19043 14.4944 5.42868 14.773 5.53586 15.1177C5.64305 15.4624 5.60703 15.8341 5.53498 16.5776L5.4694 17.2544C5.21588 19.8706 5.08912 21.1787 5.85515 21.7602C6.62118 22.3417 7.77268 21.8115 10.0757 20.7512L10.6715 20.4768C11.3259 20.1755 11.6531 20.0248 12 20.0248C12.3469 20.0248 12.6741 20.1755 13.3285 20.4768L13.9243 20.7512C16.2273 21.8115 17.3788 22.3417 18.1449 21.7602C18.9109 21.1787 18.7841 19.8706 18.5306 17.2544L18.465 16.5776C18.393 15.8341 18.357 15.4624 18.4641 15.1177C18.5713 14.773 18.8096 14.4944 19.2861 13.9372L19.7199 13.4299C21.3968 11.4691 22.2352 10.4886 21.9426 9.54773C21.65 8.60682 20.4201 8.32856 17.9605 7.77203L17.3241 7.62805C16.6251 7.4699 16.2757 7.39083 15.9951 7.17781C15.7144 6.96479 15.5345 6.64193 15.1745 5.99623L14.8468 5.40837C13.5802 3.13612 12.9469 2 12 2C11.0531 2 10.4198 3.13613 9.15316 5.40838L8.82547 5.99623C8.46553 6.64194 8.28555 6.96479 8.00494 7.17781C7.72433 7.39083 7.37485 7.4699 6.67589 7.62805Z"/>',
  starFilled: '<path fill="currentColor" d="M9.15316 5.40838C10.4198 3.13613 11.0531 2 12 2C12.9469 2 13.5802 3.13612 14.8468 5.40837L15.1745 5.99623C15.5345 6.64193 15.7144 6.96479 15.9951 7.17781C16.2757 7.39083 16.6251 7.4699 17.3241 7.62805L17.9605 7.77203C20.4201 8.32856 21.65 8.60682 21.9426 9.54773C22.2352 10.4886 21.3968 11.4691 19.7199 13.4299L19.2861 13.9372C18.8096 14.4944 18.5713 14.773 18.4641 15.1177C18.357 15.4624 18.393 15.8341 18.465 16.5776L18.5306 17.2544C18.7841 19.8706 18.9109 21.1787 18.1449 21.7602C17.3788 22.3417 16.2273 21.8115 13.9243 20.7512L13.3285 20.4768C12.6741 20.1755 12.3469 20.0248 12 20.0248C11.6531 20.0248 11.3259 20.1755 10.6715 20.4768L10.0757 20.7512C7.77268 21.8115 6.62118 22.3417 5.85515 21.7602C5.08912 21.1787 5.21588 19.8706 5.4694 17.2544L5.53498 16.5776C5.60703 15.8341 5.64305 15.4624 5.53586 15.1177C5.42868 14.773 5.19043 14.4944 4.71392 13.9372L4.2801 13.4299C2.60325 11.4691 1.76482 10.4886 2.05742 9.54773C2.35002 8.60682 3.57986 8.32856 6.03954 7.77203L6.67589 7.62805C7.37485 7.4699 7.72433 7.39083 8.00494 7.17781C8.28555 6.96479 8.46553 6.64194 8.82547 5.99623L9.15316 5.40838Z"/>',
  check: '<path fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5" d="M5 13L9 17L19 7"/>',
  chevronDown: '<path fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5" d="M19 9L12 15L5 9"/>',
  cornerDownRight: '<path fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5" d="M6 6L18 18M9 18L18 18L18 9"/>'
};

const MODEL_ICON_SVGS = {
  banana: '<path d="M17.5 4.5c.8 1 1.5 2.5 1.5 4.8 0 5.9-4.7 10.7-10.8 10.7-2.2 0-3.7-.6-4.2-1.4-.4-.7.1-1.6 1.2-1.8 4.9-.9 8.7-4.7 9.6-9.6.2-1.1 1-1.9 2.7-2.7Z"/><path d="M17.5 4.5 19 3"/>',
  sunburst: '<circle cx="12" cy="12" r="4"/><path d="M12 2.5v2.5M12 19v2.5M2.5 12H5M19 12h2.5M5.3 5.3l1.8 1.8M16.9 16.9l1.8 1.8M18.7 5.3l-1.8 1.8M7.1 16.9l-1.8 1.8"/>',
  flash: '<path d="M13 2.5 4.5 13.5H12l-1 8 8.5-11H12l1-8Z"/>',
  omni: '<path d="M12 3c.8 4.8 4.2 8.2 9 9-4.8.8-8.2 4.2-9 9-.8-4.8-4.2-8.2-9-9 4.8-.8 8.2-4.2 9-9Z"/>',
  h3: '<rect x="3" y="5" width="18" height="14" rx="2.5"/><path d="M7.5 5v14M16.5 5v14M3 9.5h4.5M3 14.5h4.5M16.5 9.5H21M16.5 14.5H21"/>'
};

function modelSvgIcon(name, size = 13) {
  const s = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  s.setAttribute('viewBox', '0 0 24 24');
  s.setAttribute('width', String(size));
  s.setAttribute('height', String(size));
  s.setAttribute('fill', 'none');
  s.setAttribute('stroke', 'currentColor');
  s.setAttribute('stroke-width', '1.75');
  s.setAttribute('stroke-linecap', 'round');
  s.setAttribute('stroke-linejoin', 'round');
  s.setAttribute('aria-hidden', 'true');
  s.setAttribute('class', 'modelIcon');
  s.innerHTML = MODEL_ICON_SVGS[name] || '';
  return s;
}

function svgIcon(name, size = 14, cls = '') {
  const s = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  s.setAttribute('viewBox', '0 0 24 24');
  s.setAttribute('width', String(size));
  s.setAttribute('height', String(size));
  s.setAttribute('aria-hidden', 'true');
  s.setAttribute('class', cls ? 'uiIcon ' + cls : 'uiIcon');
  s.innerHTML = ICON_PATHS[name] || '';
  return s;
}

function setIconLabel(el, iconName, text, size = 14) {
  if (!el) return;
  el.replaceChildren(svgIcon(iconName, size), document.createTextNode(text));
}

function iconBtn(iconName, text, cls, size = 13) {
  const b = tx('button', '', cls);
  b.type = 'button';
  b.append(svgIcon(iconName, size), document.createTextNode(text));
  return b;
}

function removeBtn(title) {
  const b = tx('button', '', 'topicDel');
  b.type = 'button';
  b.title = title;
  b.setAttribute('aria-label', title);
  b.append(svgIcon('x', 13));
  return b;
}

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
const videoEngine = 'auto';
const imageEngine = 'auto';
let imageAspect = 'landscape';
let videoQuality = 'hd_fast';
let onlineModes = null;
let flowInfo = null;
let serverClockOffset = 0;
let previewJob = '';
let stopPlaybackCheck = () => {};
let copiedJobId = '';

// ---------- Theme (Night / Day), Language (ZH / EN) & Saved User Prefs ----------
const savedTheme = localRead('theme', '');
let theme = savedTheme === 'light' || savedTheme === 'dark'
  ? savedTheme
  : (window.matchMedia?.('(prefers-color-scheme: light)')?.matches ? 'light' : 'dark');
const savedLang = localRead('lang', '');
let lang = savedLang === 'en' || savedLang === 'zh'
  ? savedLang
  : (/^zh\b/i.test(navigator.language || '') ? 'zh' : (navigator.language ? 'en' : 'zh'));
const L = (zh, en) => (lang === 'en' ? en : zh);
let draftStatusKey = '';

function readPrefs() {
  const p = localRead('prefs', {}) || {};
  return {
    kind: p.kind === 'image' ? 'image' : 'video',
    aspect: ['square', 'landscape', 'portrait'].includes(p.aspect) ? p.aspect : 'landscape',
    seconds: ALLOWED_SECONDS.includes(Number(p.seconds)) ? Number(p.seconds) : 15,
    refUse: p.refUse === 'refs' ? 'refs' : 'frame'
  };
}

function savePrefs(patch) {
  localWrite('prefs', { ...readPrefs(), ...patch });
}

function setDraftStatus(key) {
  draftStatusKey = key || '';
  const el = $('draftStatus');
  if (!el) return;
  const map = {
    saving: L('保存中', 'Saving'),
    saved: L('已保存', 'Saved'),
    synced: L('已同步', 'Synced'),
    local: L('本地已保存', 'Saved locally'),
    limited: L('保存受限', 'Save limited'),
    cleared: L('已清空', 'Cleared'),
    created: L('已新建主题', 'Project created')
  };
  el.textContent = map[draftStatusKey] || draftStatusKey;
}

function updateThemeButton() {
  const btn = $('themeToggle');
  const isLight = theme === 'light';
  if (btn) {
    const tip = isLight
      ? L('切换至黑夜模式', 'Switch to Night mode')
      : L('切换至白天模式', 'Switch to Day mode');
    btn.title = tip;
    btn.setAttribute('aria-label', tip);
    btn.setAttribute('aria-pressed', String(isLight));
  }
}

function updateLangButton() {
  const btn = $('langToggle');
  if (!btn) return;
  for (const opt of btn.querySelectorAll('[data-lang-opt]')) {
    opt.dataset.active = opt.dataset.langOpt === lang ? '1' : '0';
  }
  const tip = lang === 'en' ? '切换为中文' : 'Switch to English';
  btn.title = tip;
  btn.setAttribute('aria-label', tip);
}

function updateHeroCopy(animate = false) {
  const isDay = theme === 'light';
  const h1 = $('heroTitle');
  if (h1) {
    const title = isDay
      ? L('开镜迎光，即刻成片', 'Open lens, roll in daylight')
      : L('入夜起念，静候成片', 'Night studio, frame by frame');
    h1.replaceChildren(title, tx('span', L('。', '.')));
  }
  const sub = $('heroSub');
  if (sub) {
    sub.textContent = isDay
      ? L('光圈全开，让灵感落地成片。', 'Wide open. Turn fresh ideas into ready reels.')
      : L('暗房收光，打磨创意与每一帧。', 'Iris closed. Shape angles and refine every cut.');
  }
  if (animate) {
    const box = document.querySelector('.heroText');
    if (box) {
      box.classList.remove('isSwap');
      void box.offsetWidth;
      box.classList.add('isSwap');
    }
  }
}

function applyTheme(next, persist = true) {
  const prev = theme;
  theme = next === 'light' ? 'light' : 'dark';
  const isLight = theme === 'light';
  const bg = isLight ? '#f4f5ef' : '#101310';
  if (isLight) document.documentElement.dataset.theme = 'light';
  else delete document.documentElement.dataset.theme;
  // Explicitly sync root surface, color-scheme, and replace meta[name="theme-color"] so iOS Safari repaints the top status bar immediately.
  document.documentElement.style.backgroundColor = bg;
  document.documentElement.style.colorScheme = isLight ? 'light' : 'dark';
  for (const old of document.querySelectorAll('meta[name="theme-color"]')) old.remove();
  const freshMeta = document.createElement('meta');
  freshMeta.name = 'theme-color';
  freshMeta.content = bg;
  document.head.appendChild(freshMeta);
  if (persist) localWrite('theme', theme);
  updateThemeButton();
  updateHeroCopy(prev !== theme && persist);
}

function applyStaticI18n() {
  const setText = (id, zh, en) => { const el = $(id); if (el) el.textContent = L(zh, en); };
  const setAttr = (id, attr, zh, en) => { const el = $(id); if (el) el.setAttribute(attr, L(zh, en)); };
  const setSelText = (sel, zh, en) => { const el = document.querySelector(sel); if (el) el.textContent = L(zh, en); };

  document.documentElement.lang = lang === 'en' ? 'en' : 'zh-CN';
  document.title = L('飞幕', 'Frame');
  const desc = document.querySelector('meta[name="description"]');
  if (desc) desc.content = L('飞幕 · 商业创意发散与影像生成工作台', 'Frame · Commercial Creative Pitch & Visual Generation Studio');

  setText('brandName', '飞幕', 'Frame');
  setText('historyLabel', '项目', 'Projects');
  setAttr('topicTray', 'aria-label', '项目列表', 'Projects');
  setText('trayTitle', '项目', 'Projects');
  setIconLabel($('newTopicBtn'), 'plus', L('新建', 'New'), 13);
  setAttr('closeTray', 'aria-label', '关闭', 'Close');

  updateHeroCopy(false);

  setAttr('studioModeSwitch', 'aria-label', '工作模式', 'Workspace mode');
  setIconLabel($('pitchTabTitle'), 'sparkles', L('创意提案', 'Creative Pitch'), 14);
  setText('pitchTabSub', '流式发散 · 概念帧 · 导出提案', 'Live angles · Concept frames · Export deck');
  setIconLabel($('directTabText'), 'play', L('直接生成', 'Direct Studio'), 13);
  setText('directTabSub', '直出视频 / 图片 · 作品库', 'Direct video & image · Library');

  setAttr('kindSeg', 'aria-label', '创作类型', 'Creation type');
  setSelText('#kindSeg input[value="video"] + span', '视频', 'Video');
  setSelText('#kindSeg input[value="image"] + span', '图片', 'Image');
  setText('clearPrompt', '清空', 'Clear');
  if ($('newIdea')) $('newIdea').replaceChildren(svgIcon('x', 14));
  setAttr('newIdea', 'aria-label', '取消续拍', 'Cancel sequel');
  setAttr('newIdea', 'title', '取消续拍', 'Cancel sequel');
  setAttr('prompt', 'aria-label', '主题、需求或画面描述', 'Topic, brief, or visual description');

  setIconLabel(document.querySelector('#refBox label.chipBtn'), 'plus', L('参考图', 'Reference'), 13);
  setAttr('refUse', 'aria-label', '参考图用途', 'Reference usage');
  setSelText('#refUse input[value="frame"] + span', '首帧', 'First frame');
  setSelText('#refUse input[value="refs"] + span', '参考', 'Style ref');

  setAttr('imageCanvas', 'aria-label', '图片比例', 'Image aspect ratio');
  updateAspectHint();

  setAttr('durationStops', 'aria-label', '成片时长', 'Video duration');
  setAttr('duration', 'aria-label', '视频时长', 'Video duration');

  if ($('exploreBtn') && !$('exploreBtn').dataset.busy) setIconLabel($('exploreBtn'), 'sparkles', L('发散方向', 'Explore'), 14);

  setAttr('exploreStage', 'aria-label', '创意提案', 'Creative pitch');
  setSelText('.styleAnchorRow label', '基调', 'Tone');
  setAttr('styleAnchorInput', 'placeholder', '画面与声音基调', 'Visual & audio tone');
  if ($('batchImagesBtn') && !$('batchImagesBtn').disabled) setText('batchImagesBtn', '批量出图', 'Batch Images');
  setText('exploreMoreBtn', '换一批', 'More Angles');

  setAttr('workLibrary', 'aria-label', '作品列表', 'Works library');
  setAttr('workSwitch', 'aria-label', '作品类型', 'Media type');
  setSelText('#kindVideoTab > span', '视频', 'Videos');
  setSelText('#kindImageTab > span', '图片', 'Images');
  setAttr('tabs', 'aria-label', '筛选状态', 'Filter status');
  setAttr('preparation', 'aria-label', 'GPU 准备进度', 'GPU preparation progress');
  setAttr('jobPager', 'aria-label', '分页', 'Pagination');

  if ($('closePreview')) $('closePreview').replaceChildren(svgIcon('x', 16));
  setAttr('closePreview', 'aria-label', '关闭', 'Close');
  setText('footerBrand', '飞幕', 'Frame');

  if (draftStatusKey) setDraftStatus(draftStatusKey);
  updateThemeButton();
  updateLangButton();
}

function applyLang(next, persist = true) {
  lang = next === 'en' ? 'en' : 'zh';
  if (persist) localWrite('lang', lang);
  applyStaticI18n();
  paintMode();
  paintReply();
  paintRefs();
  durations();
  if (lastWorkerState !== null) paintWorkerStatus(lastWorkerState);
  else {
    if ($('gpu')) $('gpu').textContent = L('就绪', 'Ready');
    if ($('workerSeen')) $('workerSeen').textContent = L('就绪', 'Ready');
  }
  renderTopicTray();
  lastExploreStructKey = '';
  renderExploreStage(false);
  if (streamTasks.size) {
    updateStreamBar();
    renderStreamingPreview();
  }
  renderShots();
  renderJobs();
  if (previewJob) {
    const cur = findJobById(previewJob);
    if (cur) syncPreviewChrome(cur);
  }
}

const stateLabel = st => ({
  planning: L('创作中', 'Planning'),
  local: L('本机方案', 'Local'),
  queued: L('排队中', 'Queued'),
  running: L('生成中', 'Rendering'),
  done: L('已完成', 'Done'),
  failed: L('未完成', 'Failed'),
  cancelled: L('已取消', 'Cancelled')
}[st] || st);

const aspectLabel = a => ({
  landscape: '4:3',
  portrait: '3:4',
  square: '1:1'
}[a] || '4:3');

function updateAspectHint() {
  const el = $('aspectHint');
  if (!el) return;
  const hints = {
    landscape: L('横版 · 封面 / 提案', 'Landscape · Cover / Slides'),
    portrait: L('竖版 · 小红书 / 海报', 'Portrait · Xiaohongshu / Poster'),
    square: L('方形 · 头像 / 社媒', 'Square · Avatar / Feed')
  };
  el.textContent = hints[imageAspect] || hints.landscape;
}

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
let sessionBoardJobId = '';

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
    tag: String(d.tag || L('破局角度', 'Angle')).trim().slice(0, 20),
    title: String(d.title || L('未命名方向', 'Untitled Angle')).trim().slice(0, 80),
    slug: String(d.slug || '').trim().toLowerCase().replace(/[^a-z0-9-]+/g, '-').replace(/^-|-$/g, '').slice(0, 24),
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
  const prefs = readPrefs();
  return {
    id: d.id || ('topic-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 6)),
    title: String(d.title || '').trim().slice(0, 60),
    brief: String(d.brief ?? d.prompt ?? '').slice(0, 8000),
    directPrompt: String(d.directPrompt || '').slice(0, 8000),
    diagnosis: String(d.diagnosis || '').trim().slice(0, 500),
    styleAnchor: String(d.styleAnchor ?? d.style ?? '').trim().slice(0, 1200),
    kind: d.kind === 'image' || d.kind === 'video' ? d.kind : prefs.kind,
    videoEngine: 'auto',
    imageEngine: 'auto',
    aspect: ['square', 'landscape', 'portrait'].includes(d.aspect) ? d.aspect : prefs.aspect,
    quality: ['hd_fast', 'hd', 'fast'].includes(d.quality) ? d.quality : 'hd_fast',
    seconds: snapDuration(d.seconds ?? prefs.seconds),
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
  return 'auto';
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
    if (res.status === 413) throw new Error(data?.error || L('文件或内容体积过大，参考图需小于 32 MB', 'Payload too large. Reference images must be under 32 MB.'));
    throw new Error(data?.error || L(`${fallback}（HTTP ${res.status}）`, `${fallback} (HTTP ${res.status})`));
  }
  if (data === null) throw new Error(L(`${fallback}（服务返回异常，请稍后重试）`, `${fallback} (unexpected server response, please retry)`));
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
  return await readJson(res, L('请求失败', 'Request failed'));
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

function displayModelName(raw) {
  let s = String(raw || '').trim();
  if (!s) return '';
  s = s
    .replace(/^(?:Google\s+)?(?:Gemini\s+API|OpenAI(?:\s+API)?|Flow)\s*(?:[·•:：/-]\s*|\s+)/i, '')
    .replace(/\s*[·•]\s*(?:primary|secondary|key\d+|acct\d+|backup|studio)$/i, '')
    .replace(/\bGPT Image 2\.6 Sunburst\b/i, 'GPT Image 2.6')
    .trim();
  return /^(?:Flow|Gemini\s+API|OpenAI|API)$/i.test(s) ? '' : s;
}

function modelBadgeSpec(raw) {
  const full = displayModelName(raw);
  if (!full) return null;
  if (/nano\s*banana/i.test(full)) {
    const ver = /\bpro\b/i.test(full) ? 'Pro' : (/\b(\d+(?:\.\d+)?)\b/.exec(full)?.[1] || '');
    return { icon: 'banana', label: ver || 'Banana', full };
  }
  if (/gpt\s*image|sunburst/i.test(full)) {
    const ver = /\b(\d+(?:\.\d+)?)\b/.exec(full)?.[1] || '';
    return { icon: 'sunburst', label: ver || 'GPT', full };
  }
  if (/omni/i.test(full)) {
    const ver = /\b(\d+(?:\.\d+)?)\b/.exec(full)?.[1] || '';
    const isFlash = /flash/i.test(full);
    return { icon: isFlash ? 'flash' : 'omni', label: ver || (isFlash ? 'Flash' : 'Omni'), full };
  }
  if (/^h3\b/i.test(full)) {
    return { icon: 'h3', label: full, full };
  }
  return { icon: '', label: full, full };
}

function modelBadgeEl(raw, cls = 'micro', fallbackText = '') {
  const spec = modelBadgeSpec(raw);
  if (!spec) return fallbackText ? tx('span', fallbackText, cls) : null;
  const el = tx('span', '', cls + (spec.icon ? ' modelBadge' : ''));
  el.title = spec.full;
  el.setAttribute('aria-label', spec.full);
  if (spec.icon) el.append(modelSvgIcon(spec.icon, 13));
  el.append(document.createTextNode(spec.label));
  return el;
}

function cleanUserStatus(raw, opts = {}) {
  let s = String(raw || '').trim();
  if (!s) return '';

  // Strip internal unconfigured-provider noise when combined with real notes
  const parts = s.split(/[；;]+/).map(p => p.trim()).filter(Boolean);
  if (parts.length > 1) {
    const filtered = parts.filter(p => !/回退未配置/.test(p));
    if (filtered.length) s = filtered.join('；');
  }
  if (opts.forNote && /^[^；;]*回退未配置（[^）]*）$/.test(s)) return '';

  // Detect compound fallback suffixes (e.g. "...，已自动回退 H3 GPU")
  let suffixZh = '';
  let suffixEn = '';
  const gpuFb = /[，,]\s*已自动回退\s*H3\s*GPU\s*$/i;
  const apiFb = /[，,]\s*已自动切换\s*Gemini\s*视频\s*API\s*$/i;
  const modelFb = /[，,]\s*已自动改用\s*([^（(]+)(?:（[^）]*）)?\s*$/i;
  const resubmitSuffix = /[；;，,]\s*请重新提交[。.]?\s*$/;

  if (gpuFb.test(s)) {
    suffixZh = '，已自动切换至 H3 GPU 生成';
    suffixEn = ', automatically switched to H3 GPU';
    s = s.replace(gpuFb, '').trim();
  } else if (apiFb.test(s)) {
    suffixZh = '，已自动切换至备用视频通道';
    suffixEn = ', automatically switched to backup video engine';
    s = s.replace(apiFb, '').trim();
  } else if (modelFb.test(s)) {
    const mName = displayModelName(modelFb.exec(s)?.[1] || '');
    suffixZh = mName ? `，已自动切换至 ${mName} 生成` : '，已自动切换至备用引擎生成';
    suffixEn = mName ? `, automatically switched to ${mName}` : ', automatically switched to backup engine';
    s = s.replace(modelFb, '').trim();
  }
  const hadResubmit = resubmitSuffix.test(s);
  if (hadResubmit) s = s.replace(resubmitSuffix, '').trim();

  const withSuffix = (zh, en, zhFallback, enFallback) => {
    if (suffixZh || suffixEn) {
      return L((zhFallback || zh).replace(/[。！？.!?]+$/, '') + suffixZh, (enFallback || en).replace(/[.!?]+$/, '') + suffixEn);
    }
    if (hadResubmit) {
      return L(zh.replace(/[。！？]+$/, '') + '，请重新提交。', en.replace(/[.!?]+$/, '') + '. Please submit again.');
    }
    return L(zh, en);
  };

  // Running / queued status phrases
  if (/^(?:已直连|等待)\s*(?:Flow|Gemini\s*API|OpenAI|图像\s*API)\s*生成/i.test(s) || /^已保存[，,]\s*等待/.test(s)) {
    return L('排队生成中…', 'Queued…');
  }
  if (/^(?:创作描述已完成|分镜已就绪)[，,]\s*等待/i.test(s)) {
    return L('分镜已就绪，排队生成中…', 'Storyboard ready, queued…');
  }
  if (/^(?:Flow\s*)?正在(?:通过\s*[^生]+)?生成图片/i.test(s) || /^Flow\s*不可用[，,]?\s*改用图像\s*API\s*生成/i.test(s)) {
    return L('正在生成图片…', 'Rendering image…');
  }
  if (/正在(?:通过\s*[^生]+)?生成\s*$/i.test(s) || /^Flow\s*不可用[，,]?\s*正在通过/i.test(s)) {
    return L('正在生成中…', 'Rendering…');
  }
  if (/已领取任务/.test(s)) return L('已接单，即将开始…', 'Accepted, starting…');
  const shotGenM = /正在生成第\s*(\d+)\s*\/\s*(\d+)\s*镜/.exec(s);
  if (shotGenM) return L(`正在生成第 ${shotGenM[1]}/${shotGenM[2]} 镜…`, `Rendering shot ${shotGenM[1]}/${shotGenM[2]}…`);
  const shotHaveM = /已有第\s*(\d+)\s*\/\s*(\d+)\s*镜/.exec(s);
  if (shotHaveM) return L(`已复用第 ${shotHaveM[1]}/${shotHaveM[2]} 镜`, `Reused shot ${shotHaveM[1]}/${shotHaveM[2]}`);
  if (/正在拼接成片/.test(s)) return L('正在拼接成片…', 'Stitching final video…');
  if (/图片已生成[，,]?\s*正在保存/.test(s)) return L('图片已生成，正在保存…', 'Image rendered, saving…');
  if (/^已完成/.test(s)) return L('已完成', 'Completed');
  if (/^已取消$/.test(s)) return L('已取消', 'Cancelled');

  // Seam & audio continuity notes
  const seamOkM = /衔接检查[：:]\s*(\d+)\s*处接缝平滑/.exec(s);
  if (seamOkM) return L(`衔接检查：${seamOkM[1]} 处镜头接缝平滑`, `Seam check: ${seamOkM[1]} smooth transition(s)`);
  const seamJumpM = /衔接检查[：:]\s*第\s*([^处]+)处接缝检测到明显跳变/.exec(s);
  if (seamJumpM) return L(`衔接检查：第 ${seamJumpM[1].trim()} 处镜头衔接有轻微跳变`, `Seam check: noticeable jump at cut ${seamJumpM[1].trim()}`);
  if (/衔接检查未能完成/.test(s)) return L('画面衔接检查未完成（不影响成片播放）', 'Seam check skipped (video playback unaffected)');
  if (/没有可靠节拍/.test(s)) return L('配乐未检测到固定节拍，已按音色自动平滑衔接', 'No fixed beat detected; music looped smoothly by timbre');

  // High-priority semantic error categories (catches English upstream dumps & Chinese backend messages alike)
  if (/safety|prohibited|content[_ -]?policy|moderation|policy\s*violation|violated.*policy|filtered\s+out|blocked\s+by|unsafe|harmful|nsfw|recitation|拒绝了这段内容|安全策略|安全审核/i.test(s)) {
    return withSuffix(
      '内容未通过安全审核，请调整画面或台词描述后重试。',
      'Blocked by content safety policy. Please adjust the prompt and retry.',
      '内容未通过安全审核',
      'Blocked by content safety policy'
    );
  }
  if (/排回队尾/.test(s)) {
    return withSuffix(
      '当前生成通道繁忙，已自动排回队尾等待重试。',
      'Generation engine is busy; automatically requeued for retry.',
      '当前通道繁忙',
      'Generation engine busy'
    );
  }
  const pendCapM = /已有\s*(\d+)\s*个任务等待或生成/.exec(s);
  if (pendCapM) {
    return L(`已有 ${pendCapM[1]} 个任务正在排队或生成，请等完成后再提交。`, `You already have ${pendCapM[1]} active or queued tasks. Please wait for one to finish.`);
  }
  if (/本小时提交较多/.test(s)) return L('当前提交较频繁，请稍后再试。', 'Too many submissions this hour. Please try again later.');
  if (/队列已满/.test(s)) return L('当前队列已满，请稍后再试。', 'Queue is currently full. Please try again shortly.');
  if (/保存主题过于频繁/.test(s)) return L('保存过于频繁，请稍后再试。', 'Saving too frequently. Please wait a moment.');
  if (/尝试过多|申请过于频繁/.test(s)) return L('操作过于频繁，请稍后再试。', 'Too many attempts. Please try again later.');
  if (/HTTP\s*429|\b429\b|rate[_ -]?limit|too many requests|resource[_ -]?exhausted|insufficient[_ -]?quota|quota|billing|limit reached|繁忙/i.test(s)) {
    return withSuffix(
      '当前生成服务繁忙或额度受限，请稍后重试。',
      'Generation service is busy or rate-limited. Please try again shortly.',
      '当前通道繁忙或额度受限',
      'Generation engine busy or rate-limited'
    );
  }

  // Validation & user-action errors from server.py / director.py / refs.py / flow_worker.py
  if (/参考图无效或已过期|参考图文件已过期|分镜参考图无效或已过期/.test(s)) {
    return L('参考图无效或已过期，请重新上传。', 'Reference image is invalid or expired. Please upload it again.');
  }
  if (/参考图需要\s*PNG|HTTP\s*415/i.test(s)) {
    return L('仅支持 PNG 或 JPG 格式的图片。', 'Only PNG or JPEG images are supported.');
  }
  if (/参考图需小于|体积过大|内容过长|主题内容过大|MP4\s*大小须在|HTTP\s*413/i.test(s)) {
    return L('文件或内容体积过大，请压缩后重试。', 'File or payload is too large. Please reduce its size and retry.');
  }
  const maxRefM = /最多支持\s*(\d+)\s*张参考图/.exec(s);
  if (maxRefM) return L(`最多支持 ${maxRefM[1]} 张参考图。`, `Up to ${maxRefM[1]} reference images are supported.`);
  if (/续拍暂不支持参考图/.test(s)) return L('续拍暂不支持参考图。', 'Reference images are not supported for video sequels yet.');
  if (/首帧图只用于视频/.test(s)) return L('首帧图仅用于视频，且不能与参考图同时使用。', 'First-frame image is for videos only and cannot be combined with reference images.');
  if (/单镜首帧图与参考图不能同时使用/.test(s)) return L('单个镜头不能同时使用首帧图和参考图。', 'A shot cannot use both a first-frame image and reference images.');
  if (/参考图不支持\s*H3\s*GPU/i.test(s)) return L('参考图暂不支持 H3 GPU，请改选自动模式。', 'Reference images require cloud generation; please switch to Auto mode.');
  if (/图片不能作为续拍原片|图片不支持视频续拍/.test(s)) return L('图片不支持作为视频续拍原片。', 'Images cannot be used as the source for a video sequel.');
  if (/视频续拍仅支持\s*H3\s*GPU/i.test(s)) return L('视频续拍当前仅支持 H3 GPU。', 'Video sequels currently require H3 GPU.');
  if (/续拍暂不支持自定义分镜/.test(s)) return L('续拍暂不支持自定义分镜表。', 'Custom shot lists are not supported for sequels yet.');
  if (/原片尚未就绪/.test(s)) return L('原片尚未同步完成，请稍后再续拍。', 'Source video is still syncing. Please wait a moment before extending.');
  if (/图片尚未就绪/.test(s)) return L('图片尚未同步完成，请稍后重试。', 'Image is still syncing. Please try again shortly.');
  if (/上一版记录不存在|没有此任务|没有此图片任务|原图文件不存在|原片未同步/.test(s)) {
    return L('对应的作品记录不存在或已清理。', 'The requested item could not be found.');
  }
  if (/仅可取消仍在队列的任务/.test(s)) return L('仅可取消仍在排队中的任务。', 'Only queued tasks can be cancelled.');
  if (/激活链接已用过或已过期/.test(s)) return L('激活链接已使用或已过期，请在已连接设备上重新创建链接。', 'Activation link has expired or was already used. Please create a new link.');
  if (/配对码无效或已过期/.test(s)) return L('配对码无效或已过期。', 'Pairing code is invalid or expired.');
  if (/请先解锁工作台/.test(s)) return L('请先解锁工作台。', 'Please unlock the studio first.');
  if (/请刷新页面重新连接/.test(s)) return L('连接状态已过期，请刷新页面后重试。', 'Session expired. Please refresh the page.');
  if (/账号或密码不正确/.test(s)) return L('账号或密码不正确。', 'Incorrect username or password.');
  if (/口令不正确/.test(s)) return L('口令不正确。', 'Incorrect passphrase.');
  if (/无权执行此操作|无权修改此主题/.test(s)) return L('无权执行此操作。', 'You do not have permission for this action.');
  if (/来源不匹配/.test(s)) return L('请求来源校验未通过，请刷新页面后重试。', 'Request origin mismatch. Please refresh and try again.');
  if (/请输入创意|请填写创意|先输入客户需求/.test(s)) return L('请先输入创意描述或上传参考图。', 'Please enter a creative brief or upload a reference image first.');
  if (/正在编写另一份分镜/.test(s)) return L('正在编写另一份分镜，请稍后重试。', 'Another storyboard is being drafted. Please try again shortly.');
  if (/同一请求编号的内容不同|请求编号不可用|请求编号无效/.test(s)) return L('提交状态冲突，请重新提交。', 'Submission conflict detected. Please try again.');
  if (/自定义分镜支持|每镜需填写提示词|各镜时长之和|分镜总时长|片长支持/.test(s)) {
    return L('分镜时长或内容配置无效，请检查后重试。', 'Invalid shot duration or configuration. Please check and retry.');
  }

  const capM = /单镜报价\s*(\d+)\s*积分[，,]\s*超过上限\s*(\d+)/.exec(s);
  if (capM) {
    return withSuffix(
      `单镜预计消耗 ${capM[1]} 积分，超过单次上限（${capM[2]} 积分），未扣费。`,
      `Estimated cost (${capM[1]} credits) exceeds clip limit (${capM[2]} credits); not charged.`,
      `单镜预计消耗 ${capM[1]} 积分超限`,
      `Clip cost (${capM[1]} credits) over limit`
    );
  }
  if (/多次中断[，,]?\s*已停止/.test(s)) {
    return withSuffix(
      '任务多次中断，已自动停止以避免重复扣费。',
      'Task interrupted repeatedly and stopped to avoid duplicate charges.',
      '任务多次中断已停止',
      'Task interrupted repeatedly'
    );
  }
  if (/登录已失效|未登录|HTTP\s*(?:401|403)|\b(?:401|403)\b|unauthoriz|forbidden|permission[_ -]?denied|invalid[_ -]?api[_ -]?key|authentication/i.test(s)) {
    return withSuffix(
      '云端生成通道鉴权异常，服务端正在恢复，请稍后重试。',
      'Cloud engine authorization is refreshing. Please try again shortly.',
      '原通道鉴权暂不可用',
      'Primary engine authorization unavailable'
    );
  }
  if (/未配置/.test(s)) {
    return withSuffix(
      '该生成通道暂未启用，请稍后重试。',
      'This generation channel is currently unavailable. Please try again later.',
      '原通道暂未启用',
      'Primary engine unavailable'
    );
  }
  if (/HTTP\s*504|\b504\b|timeout|timed?\s*out|deadline[_ -]?exceeded|暂时未响应|检查超时|超时/i.test(s)) {
    return withSuffix(
      '服务响应超时，请稍后重试。',
      'Request timed out. Please try again.',
      '原通道响应超时',
      'Primary engine timed out'
    );
  }
  if (/输出流中断|输出中断/.test(s)) {
    return withSuffix('生成过程中断，请重试。', 'Generation stream interrupted. Please retry.', '生成过程中断', 'Generation interrupted');
  }
  if (/内容过长被截断/.test(s)) {
    return withSuffix('生成内容过长被截断，请重试。', 'Generated output was truncated. Please retry.', '生成内容过长被截断', 'Output truncated');
  }
  if (/未通过校验|返回格式异常/.test(s)) {
    return withSuffix('生成结果格式异常，请重试或微调描述。', 'Unexpected output format. Please retry or adjust your brief.', '生成结果格式异常', 'Output format error');
  }
  if (/原片取回失败|未交付|没有交付|没有找到输出文件|不是有效\s*MP4|不是有效\s*PNG|没有返回图片|无法转换的图片/.test(s)) {
    return withSuffix(
      '生成结果回传异常，请核对作品或重试。',
      'Generated media could not be delivered cleanly. Please check or retry.',
      '生成结果回传异常',
      'Media delivery issue'
    );
  }
  if (/已有.*提交记录|结果待核对|提交后中断/.test(s)) {
    return withSuffix(
      '该镜头已有提交记录，请核对生成结果后再试。',
      'This shot was already submitted. Please check your output before retrying.',
      '提交状态待核对',
      'Submission status pending verification'
    );
  }
  if (/failed to fetch|load failed|network\s*error|networkerror|err_network|err_connection|econnreset|connection\s*(?:reset|refused|closed|aborted)|socket|ssl|urlerror|oserror|abort(?:ed)?|the operation was aborted/i.test(s)) {
    return withSuffix(
      '网络连接波动，请求未完成，请重试。',
      'Network connection interrupted. Please try again.',
      '网络连接波动',
      'Network interrupted'
    );
  }
  if (/quotaexceeded|storage\s*quota/i.test(s)) {
    return L('浏览器本地存储空间不足，请清理部分旧项目后重试。', 'Browser local storage is full. Please remove older projects and retry.');
  }
  if (/notsupportederror|securityerror/i.test(s)) {
    return L('当前浏览器暂不支持此操作。', 'This action is not supported in your current browser.');
  }
  if (/HTTP\s*(?:500|502|503)|\b(?:500|502|503)\b|service[_ -]?unavailable|internal(?:_error)?|backend[_ -]?error|overloaded|bad gateway|不可用|未在线|暂时不可用|Hydrogen\s*请求未成功|AI\s*创意发散请求未成功/i.test(s)) {
    return withSuffix(
      '云端生成服务暂时异常，请稍后重试。',
      'Generation service is temporarily unavailable. Please try again shortly.',
      '原通道暂不可用',
      'Primary engine temporarily unavailable'
    );
  }
  if (/未受理请求|HTTP\s*400|\b400\b|invalid[_ -]?argument|invalid[_ -]?request|bad request/i.test(s)) {
    return withSuffix(
      '请求未被受理，请调整画面描述后重试。',
      'Request was not accepted. Please adjust your prompt and retry.',
      '原通道未受理该请求',
      'Request not accepted by primary engine'
    );
  }
  if (/^(?:Flow\s*)?(?:视频|图片)?(?:渲染|生成)?失败|未能生成这个镜头|未能生成视频|渲染出错/i.test(s)) {
    return withSuffix(
      '本次生成未完成，请重试。',
      'Generation could not be completed. Please retry.',
      '原通道生成未完成',
      'Primary engine could not finish'
    );
  }

  // Strip vendor names, URLs, markdown links, HTTP codes & raw exception labels
  const httpCode = /\bHTTP\s*(\d{3})\b/i.exec(s)?.[1] || '';
  s = s
    .replace(/\[([^\]]+)\]\(https?:\/\/[^)\s]*\)?/gi, '$1')
    .replace(/https?:\/\/\S+/gi, '')
    .replace(/(?:Google\s+)?(?:Gemini\s*(?:视频\s*)?API|OpenAI(?:\s+API)?|Hydrogen|gflow(?:-cli)?)\s*[·•:：]?\s*/gi, '')
    .replace(/\bGPT Image 2\.6 Sunburst\b/gi, 'GPT Image 2.6')
    .replace(/\b(?:Google\s+)?Flow\s*/gi, '')
    .replace(/\b图像\s*API\s*/gi, '')
    .replace(/\bHTTP\s*\d{3}\b/gi, '')
    .replace(/\b(?:TypeError|ReferenceError|SyntaxError|RangeError|RuntimeError|ValueError|KeyError|OSError|URLError|HTTPError|TimeoutError)\b:?\s*/gi, '')
    .replace(/[（(]\s*[）)]/g, '')
    .replace(/^[：:，,；;\s]+|[：:，,；;\s]+$/g, '')
    .trim();

  // Final strict language guard: never leak raw English prose in ZH mode or raw Chinese in EN mode
  const cjkCount = (s.match(/[\u4e00-\u9fff]/g) || []).length;
  const engWords = (s.match(/\b[A-Za-z]{3,}\b/g) || []).length;
  if (lang !== 'en') {
    if (!s || (engWords >= 3 && cjkCount < 4) || (engWords >= 2 && cjkCount === 0)) {
      return withSuffix(
        httpCode ? `服务返回异常（状态码 ${httpCode}），请稍后重试。` : '请求暂时失败，请稍后重试。',
        httpCode ? `Service error (status ${httpCode}). Please retry.` : 'Request failed. Please retry.',
        httpCode ? `原通道返回异常（状态码 ${httpCode}）` : '原通道暂未受理',
        httpCode ? `Primary engine error (${httpCode})` : 'Primary engine unavailable'
      );
    }
    return suffixZh ? s.replace(/[。！？]+$/, '') + suffixZh : s;
  } else {
    if (!s || cjkCount > 0) {
      return withSuffix(
        httpCode ? `服务返回异常（状态码 ${httpCode}），请稍后重试。` : '请求暂时失败，请稍后重试。',
        httpCode ? `Service returned an error (status ${httpCode}). Please try again.` : 'Request could not be completed. Please try again.',
        '原通道暂未受理',
        httpCode ? `Primary engine error (${httpCode})` : 'Primary engine unavailable'
      );
    }
    return suffixEn ? s.replace(/[.!?]+$/, '') + suffixEn : s;
  }
}

function formatUserError(err, fbZh = '操作未完成，请重试。', fbEn = 'Action failed. Please try again.') {
  const raw = typeof err === 'string' ? err : (err?.message || err?.name || '');
  return cleanUserStatus(raw) || L(fbZh, fbEn);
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
      ? L(
          `Google ${flowLabel} 剩余 ${fmtCredits} Credits${acctDetail}（10 秒约 30 积分 / 15 秒约 60 积分）`,
          `Google ${flowLabel}: ${fmtCredits} Credits left${acctDetail} (~30 credits / 10s, ~60 credits / 15s)`
        )
      : '';
  }

  $('gpuDot').dataset.online = (on || flowOn) ? '1' : '0';
  if (on) {
    const gpuBase = n > 1 ? L(`${n} 卡在线`, `${n} GPUs`) : `${shortGpuName(w?.gpu)}`;
    $('gpu').textContent = (flowInfo?.online && credits !== null)
      ? (isMobileViewport() ? `${gpuBase} · ${fmtCredits}` : L(`${gpuBase} · ${fmtCredits} 积分`, `${gpuBase} · ${fmtCredits} cr`))
      : gpuBase;
  } else if (flowInfo?.online) {
    $('gpu').textContent = credits !== null
      ? (isMobileViewport() ? `${flowLabel} · ${fmtCredits}` : L(`${flowLabel} · ${fmtCredits} 积分`, `${flowLabel} · ${fmtCredits} cr`))
      : L(`${flowLabel} 在线`, `${flowLabel} Online`);
  } else if (flowInfo?.video_api || flowInfo?.image_gemini) {
    $('gpu').textContent = L('API 就绪', 'API Ready');
  } else if (loading > 0) {
    $('gpu').textContent = L('GPU 准备中', 'GPU Loading');
  } else if (requesting > 0) {
    $('gpu').textContent = L('申请 GPU', 'Starting GPU');
  } else if (limit) {
    $('gpu').textContent = L('等待空闲卡', 'Waiting GPU');
  } else {
    $('gpu').textContent = L('按需唤醒', 'On-Demand');
  }

  const tag = $('workerSeen');
  tag.dataset.online = (on || flowOn) ? '1' : '0';
  if (on) {
    if (run > 0) tag.textContent = n > 1 ? L(`${n} 卡 · ${run} 生成中`, `${n} GPUs · ${run} active`) : L(`${run} 个生成中`, `${run} active`);
    else if (loading > 0) tag.textContent = L(`${n} 卡在线 · 新卡准备中`, `${n} GPUs · warming`);
    else if (q > 0) tag.textContent = L('GPU 即将接单', 'GPU picking up');
    else tag.textContent = n > 1 ? L(`${n} 卡就绪`, `${n} GPUs Ready`) : L('GPU 就绪', 'GPU Ready');
  } else if (flowInfo?.online || flowInfo?.video_api || flowInfo?.image_gemini || flowInfo?.image_openai) {
    tag.textContent = L('就绪', 'Ready');
  } else if (loading > 0) {
    tag.textContent = loading > 1 ? L(`${loading} 卡准备中`, `${loading} GPUs loading`) : L('GPU 准备中', 'GPU Loading');
  } else if (requesting > 0) {
    tag.textContent = L('申请 GPU 中', 'Requesting GPU');
  } else if (limit) {
    tag.textContent = L('等待空闲卡', 'Waiting for GPU');
  } else {
    tag.textContent = q > 0 ? L('唤醒 GPU 中', 'Waking GPU') : L('按需唤醒', 'On-Demand');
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
  return (t.title || '').trim() || (t.brief || '').trim().split('\n')[0].slice(0, 20) || L('未命名主题', 'Untitled Project');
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
      save('local');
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
      cover.append(svgIcon('sparkles', 16));
    }

    const meta = tx('div', '', 'topicMeta');
    const top = tx('div', '', 'topicMetaTop');
    top.append(tx('strong', topicDisplayTitle(t)));
    const del = removeBtn(L('删除此项目记录', 'Delete this project'));
    del.setAttribute('aria-label', L('删除项目 ', 'Delete project ') + topicDisplayTitle(t));
    del.onclick = e => {
      e.stopPropagation();
      if (topics.length === 1 && !t.brief && !t.directions.length && !t.refs.length) return;
      if (!confirm(L(`确定删除项目「${topicDisplayTitle(t)}」吗？`, `Delete project "${topicDisplayTitle(t)}"?`))) return;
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
    if (dirN) subParts.push(L(`${dirN} 个方向`, `${dirN} ${dirN === 1 ? 'angle' : 'angles'}`));
    if (mediaN) subParts.push(L(`${mediaN} 个视觉`, `${mediaN} media`));
    if (refN) subParts.push(L(`${refN} 参考图`, `${refN} ${refN === 1 ? 'ref' : 'refs'}`));
    if (!subParts.length) subParts.push(L('空白草稿', 'Empty draft'));
    meta.append(top, tx('span', subParts.join(' · ')));

    card.append(cover, meta);
    return card;
  }));
}

function syncActiveTopicFromDom() {
  const t = currentTopic();
  const val = $('prompt').value;
  if (studioMode === 'direct') {
    t.directPrompt = val;
  } else {
    t.pitchDraft = val;
    if (val.trim()) t.brief = val;
  }
  if ($('styleAnchorInput')) t.styleAnchor = $('styleAnchorInput').value;
  t.kind = creationKind;
  t.videoEngine = videoEngine;
  t.imageEngine = imageEngine;
  t.aspect = imageAspect;
  t.quality = videoQuality;
  t.seconds = snapDuration(duration);
  t.updatedAt = Date.now();
}

function loadTopicIntoDom(t) {
  activeTopicId = t.id;
  creationKind = t.kind === 'image' ? 'image' : 'video';
  imageAspect = ['square', 'landscape', 'portrait'].includes(t.aspect) ? t.aspect : 'landscape';
  videoQuality = ['hd_fast', 'hd', 'fast'].includes(t.quality) ? t.quality : 'hd_fast';
  duration = snapDuration(t.seconds);
  parentId = '';
  const pitchBoxText = t.pitchDraft !== undefined ? t.pitchDraft : (t.brief || '');
  $('prompt').value = studioMode === 'direct' ? (t.directPrompt || '') : pitchBoxText;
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
    const curVal = $('prompt').value;
    if (prev === 'direct') {
      t.directPrompt = curVal;
    } else {
      t.pitchDraft = curVal;
      if (curVal.trim()) t.brief = curVal;
    }
    studioMode = normalized;
    const pitchBoxText = t.pitchDraft !== undefined ? t.pitchDraft : (t.brief || '');
    $('prompt').value = studioMode === 'direct' ? (t.directPrompt || '') : pitchBoxText;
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

// ---------- Composer controls (engine always auto: Flow + parallel API pool) ----------
const refUse = () => document.querySelector('[name=refUse]:checked')?.value || 'frame';

function paintMode() {
  const isPitch = studioMode === 'pitch';
  const image = !isPitch && creationKind === 'image';
  const topicRefs = currentTopic().refs || [];

  if ($('kindSeg')) $('kindSeg').hidden = isPitch;
  $('videoDuration').hidden = isPitch || image;
  if ($('imageCanvasWrap')) $('imageCanvasWrap').hidden = isPitch || !image;
  updateAspectHint();
  $('refBox').hidden = !isPitch && Boolean(parentId);
  $('refUse').hidden = isPitch || image || !topicRefs.length || Boolean(parentId);
  if ($('exploreBtn')) $('exploreBtn').hidden = !isPitch;
  if ($('submit')) $('submit').hidden = isPitch;
  if ($('workLibrary')) $('workLibrary').hidden = isPitch;

  const promptEl = $('prompt');
  if (promptEl) {
    promptEl.placeholder = isPitch
      ? L('输入客户需求、产品卖点或创意想法，流式发散破局方向…', 'Enter a client brief, product hook, or creative idea to stream fresh angles…')
      : (image
          ? L('直接描述静态画面主体、构图、光影与材质…', 'Describe the subject, framing, lighting, and textures…')
          : L('直接描述画面内容、运镜轨迹与环境声…', 'Describe the scene, camera movement, and soundscape…'));
  }

  for (const el of document.querySelectorAll('[name=creationKind]')) el.checked = el.value === creationKind;
  for (const el of document.querySelectorAll('[name=imageAspect]')) el.checked = el.value === imageAspect;

  const submitBtn = $('submit');
  if (submitBtn && !submitBtn.dataset.busy) {
    submitBtn.textContent = image ? L('生成图片', 'Generate Image') : L('生成视频', 'Generate Video');
  }
}

function paintRefs() {
  const box = $('refThumbs');
  const list = currentTopic().refs || [];
  box.replaceChildren(...list.map((r, i) => {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'refThumb';
    b.title = L('点击移除这张素材图', 'Click to remove this reference image');
    if (r.thumb) {
      const im = document.createElement('img');
      im.src = r.thumb;
      im.alt = L('素材图 ', 'Reference ') + (i + 1);
      b.append(im);
    } else {
      const span = tx('span', L(`图${i + 1}`, `#${i + 1}`), 'micro');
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

async function uploadRefBytes(bytes) {
  const delays = [350, 900];
  for (let attempt = 0; attempt <= delays.length; attempt++) {
    try {
      const res = await fetch('api/upload', { method: 'POST', credentials: 'same-origin', body: bytes });
      if ((res.status === 502 || res.status === 503 || res.status === 504) && attempt < delays.length) {
        await new Promise(r => setTimeout(r, delays[attempt]));
        continue;
      }
      return await readJson(res, L('上传失败', 'Upload failed'));
    } catch (e) {
      const isNet = e?.name === 'TypeError' || /load failed|failed to fetch|network/i.test(e?.message || '');
      if (isNet && attempt < delays.length) {
        await new Promise(r => setTimeout(r, delays[attempt]));
        continue;
      }
      if (isNet) throw new Error(L('网络波动，上传未完成，请重试', 'Network hiccup, upload interrupted. Please retry.'));
      throw e;
    }
  }
}

async function addRefs(files) {
  const topic = currentTopic();
  const validFiles = [...files].filter(f => f && (/^image\/(png|jpeg)$/.test(f.type || '') || /\.(png|jpe?g)$/i.test(f.name || '')));
  if (!validFiles.length) {
    showFormMsg(L('请上传 PNG 或 JPG 图片', 'Please upload PNG or JPG images'), 3500);
    return;
  }
  try {
    const maxN = 7;
    const maxBytes = 32 * 1024 * 1024;
    for (let i = 0; i < validFiles.length; i++) {
      const f = validFiles[i];
      if (topic.refs.length >= maxN) throw new Error(L('单个主题最多 7 张参考图', 'Up to 7 reference images per project'));
      if (f.size > maxBytes) throw new Error(L('单张图片需小于 32 MB', 'Each image must be under 32 MB'));
      showFormMsg(
        validFiles.length > 1
          ? L(`上传中（${i + 1}/${validFiles.length}）…`, `Uploading (${i + 1}/${validFiles.length})…`)
          : L('上传中…', 'Uploading…'),
        15000
      );
      const [payload, thumb] = await Promise.all([
        prepareUploadFile(f),
        makeThumbDataUrl(f, 240)
      ]);
      // Materialize bytes into memory so iOS Photos Picker temp file handles cannot vanish mid-upload or on retry.
      const bytes = await payload.arrayBuffer();
      const data = await uploadRefBytes(bytes);
      topic.refs.push({ id: data.id, thumb });
    }
    showFormMsg('', 0);
    changed();
  } catch (e) {
    showFormMsg(formatUserError(e, '上传失败，请重试。', 'Upload failed. Please retry.'), 5000);
  }
  paintRefs();
  paintMode();
  renderTopicTray();
}

async function addRefFromJob(j) {
  if (!j || jobKind(j) !== 'image' || !j.media_ready) return;
  const topic = currentTopic();
  try {
    if (topic.refs.length >= 7) throw new Error(L('当前主题参考图已达 7 张上限，请先点击上方缩略图移除不需要的图', 'This project already has 7 reference images. Remove one above first.'));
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
    showFormMsg(L('已将该图片加入当前主题参考图，可用于发散创意、图生图或图生视频。', 'Added to project references for ideation, image-to-image, or image-to-video.'), 4500);
    $('refBox').scrollIntoView({ behavior: 'smooth', block: 'center' });
  } catch (e) {
    showJobsMsg(formatUserError(e, '添加参考图失败，请重试。', 'Could not add reference image. Please retry.'));
  }
}

function attachImageJobToDirection(j) {
  const topic = currentTopic();
  if (!topic.directions.length) {
    showJobsMsg(L('当前主题还没有发散方向，请先切换到「创意提案」发散方向。', 'No creative angles yet. Switch to Creative Pitch to explore angles first.'), 4000);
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
  showFormMsg(L(`已将该概念图挂入方向「${target.title}」。`, `Attached concept frame to "${target.title}".`), 4000);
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
  save('created');
  showFormMsg(L('已新建主题，点「发散方向」即可延伸更多方案', 'Created a new project. Click "Explore" to branch further.'), 4000);
  $('desk').scrollIntoView({ behavior: 'smooth', block: 'start' });
}

function durations() {
  duration = snapDuration(duration);
  $('duration').value = duration;
  $('durationText').textContent = duration + 's';
  $('duration').setAttribute('aria-valuetext', L(duration + ' 秒', duration + ' seconds'));
  for (const btn of $('durationStops').children) {
    btn.setAttribute('aria-pressed', String(Number(btn.dataset.sec) === duration));
  }
}

function syncComposerMeta() {
  const len = $('prompt').value.length;
  $('count').textContent = len + ' / 8000';
  $('clearPrompt').hidden = !len && !parentId;
}

let floatToastTimer = null;

function showFloatToast(text, ms = 3600) {
  let el = $('floatToast');
  if (!text) {
    if (el) el.hidden = true;
    return;
  }
  if (!el) {
    el = tx('div', '', 'floatToast');
    el.id = 'floatToast';
    el.setAttribute('role', 'status');
    el.setAttribute('aria-live', 'polite');
    document.body.append(el);
  }
  el.textContent = text;
  el.hidden = false;
  clearTimeout(floatToastTimer);
  floatToastTimer = setTimeout(() => { if (el) el.hidden = true; }, ms);
}

function showFormMsg(text, autoHideMs = 0) {
  clearTimeout(msgTimer);
  const el = $('workMsg');
  el.textContent = text || '';
  if (text) {
    const rect = el.getBoundingClientRect();
    if (rect.bottom < 0 || rect.top > window.innerHeight) {
      showFloatToast(text, autoHideMs > 0 ? autoHideMs : 3800);
    }
  } else {
    showFloatToast('');
  }
  if (text && autoHideMs > 0) {
    msgTimer = setTimeout(() => {
      if (el.textContent === text) el.textContent = '';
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
    ? L(`正在并行流式生成 ${active.length} 路创意方向…`, `Streaming ${active.length} creative tracks in parallel…`)
    : (active[0].status || L('正在流式生成创意方向…', 'Streaming creative angles…'));
  if ($('streamText')) $('streamText').textContent = msg;
  if ($('streamElapsed')) $('streamElapsed').textContent = `${elapsed}s`;
}

function buildStreamingCard(item, idx, isLast) {
  const card = tx('article', '', 'angleCard isStreaming');
  const head = tx('div', '', 'angleHead');
  const tags = tx('div', '', 'angleTags');
  tags.append(tx('span', item.tag || L(`方向 ${idx + 1}`, `Angle ${idx + 1}`), 'angleTag'));
  if (item.recommended_seconds) tags.append(tx('span', `${item.recommended_seconds}s`, 'angleSec'));
  head.append(tags, tx('span', isLast ? L('生成中…', 'Streaming…') : L('已成型', 'Ready'), 'streamBadge'));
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
      vBox.append(tx('blockquote', L(`“${item.hook_line}”`, `"${item.hook_line}"`), 'angleHook' + (isLast ? ' streamCaret' : '')));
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
      : [{ tag: L('构思中', 'Thinking'), title: '', why_unexpected: '' }];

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
      const crumb = tx('div', '', 'branchCrumb');
      crumb.append(svgIcon('cornerDownRight', 13), document.createTextNode(L(`正在延展「${parentDir?.title || '该方向'}」…`, `Branching from "${parentDir?.title || 'this angle'}"…`)));
      container.replaceChildren(crumb, streamBox);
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
    let errMsg = L('创意发散请求未成功，请稍后重试。', 'Creative exploration request failed. Please retry.');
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
      if (ev.type === 'error') throw new Error(ev.error || L('创意发散中断，请重试。', 'Creative stream interrupted. Please retry.'));
      if (ev.type === 'done') finalData = ev.data || ev;
      else if (onEvent) onEvent(ev);
    }
    if (done) break;
  }
  if (buf.trim()) {
    try {
      const ev = JSON.parse(buf.trim());
      if (ev.type === 'error') throw new Error(ev.error || L('创意发散中断，请重试。', 'Creative stream interrupted. Please retry.'));
      if (ev.type === 'done') finalData = ev.data || ev;
    } catch {}
  }
  if (!finalData) throw new Error(L('创意流式输出未完整结束，请重试。', 'Creative stream ended unexpectedly. Please retry.'));
  return finalData;
}

async function exploreDirections(parentDir = null, steerText = '') {
  const taskKey = parentDir ? parentDir.id : 'root';
  if (streamTasks.has(taskKey)) return;
  if (studioMode !== 'pitch') setStudioMode('pitch');
  const topic = currentTopic();
  const typedBrief = $('prompt').value.trim();
  const brief = typedBrief || (topic.brief || '').trim();
  const refIds = (topic.refs || []).map(r => r.id).slice(0, 4);
  if (!brief && !parentDir && !refIds.length) {
    showFormMsg(L('先输入客户需求、主题或上传参考图。', 'Enter a brief, topic, or upload a reference image first.'), 3500);
    $('prompt').focus();
    return;
  }
  const clearedTyped = Boolean(!parentDir && typedBrief);
  if (clearedTyped) {
    topic.brief = typedBrief;
    topic.pitchDraft = '';
    $('prompt').value = '';
    syncComposerMeta();
  }

  const busyKey = parentDir ? 'branch:' + parentDir.id : 'root';
  busyDirActions.add(busyKey);
  const task = {
    key: taskKey,
    parentId: parentDir ? parentDir.id : '',
    status: parentDir
      ? L(`正在沿「${parentDir.title.slice(0, 14)}」深挖细分方向…`, `Branching deeper from "${parentDir.title.slice(0, 20)}"…`)
      : L('正在分析需求并构思破局切口…', 'Analyzing brief and crafting fresh angles…'),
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
      mainBtn.textContent = L('流式发散中…', 'Exploring…');
    }
    if (moreBtn) moreBtn.disabled = true;
  } else {
    renderExploreStage();
  }
  renderStreamingPreview();

  try {
    const branchRefs = [...refIds];
    if (parentDir && branchRefs.length < 4) {
      const parentImg = [...(parentDir.imageJobs || [])].reverse()
        .map(x => findJobById(x.id))
        .find(j => j && j.state === 'done' && j.media_ready);
      if (parentImg) {
        const tok = parentImg.watch_token || jobToken(parentImg.id);
        try {
          const refRes = await api('refs/from-job', { job_id: parentImg.id, ...(tok ? { watch_token: tok } : {}) });
          if (refRes?.id && !branchRefs.includes(refRes.id)) branchRefs.push(refRes.id);
        } catch {}
      }
    }
    const existingTitles = (topic.directions || []).map(d => d.title).filter(Boolean).slice(-24);
    const payload = {
      brief,
      lang,
      style: ($('styleAnchorInput')?.value || topic.styleAnchor || '').trim(),
      refs: branchRefs.slice(0, 4),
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
        task.status = cleanUserStatus(ev.message) || task.status;
        updateStreamBar();
      } else if (ev.type === 'partial' && ev.data) {
        task.partial = ev.data;
        const n = Array.isArray(ev.data.directions) ? ev.data.directions.length : 0;
        if (n > 0) {
          task.status = parentDir
            ? L(`正在流式生成「${parentDir.title.slice(0, 10)}」第 ${n} 个子方向…`, `Streaming branch #${n} for "${parentDir.title.slice(0, 16)}"…`)
            : L(`已锁定破局切口，正在流式输出第 ${n} 个创意方向…`, `Streaming creative angle #${n}…`);
        } else if (ev.data.diagnosis) {
          task.status = L('已产出避坑诊断与视觉基调，即将生成方向卡片…', 'Diagnosis and visual tone ready, generating angle cards…');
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
    if (!created.length) throw new Error(L('未能产出新的创意方向，请再试一次。', 'No new angles returned. Please try again.'));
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
        ? L(`已延展 ${created.length} 个子方向。`, `Expanded ${created.length} sub-angles.`)
        : L(`已生成 ${created.length} 个创意方向。`, `Generated ${created.length} creative angles.`),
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
    if (clearedTyped && !$('prompt').value.trim() && currentTopic().id === topic.id && studioMode === 'pitch') {
      $('prompt').value = typedBrief;
      topic.pitchDraft = typedBrief;
      syncComposerMeta();
    }
    showFormMsg(formatUserError(e, '创意发散失败，请重试。', 'Exploration failed. Please retry.'), 6000);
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
        setIconLabel(mainBtn, 'sparkles', L('发散方向', 'Explore'), 14);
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
    showFormMsg(L('当前方向都已有概念图或在生成中。', 'All selected angles already have concept frames or are rendering.'), 3000);
    return;
  }
  const btn = $('batchImagesBtn');
  if (btn) { btn.disabled = true; btn.textContent = L(`并行提交 (${targets.length})…`, `Submitting (${targets.length})…`); }
  try {
    await Promise.all(targets.map(d => generateDirectionImage(d)));
    showFormMsg(L(`已并行提交 ${targets.length} 张概念图，正在同时生成。`, `Submitted ${targets.length} concept frames, rendering in parallel.`), 4500);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = L('批量出图', 'Batch Images'); }
  }
}

async function generateDirectionImage(dir) {
  const key = 'img:' + dir.id;
  if (busyDirActions.has(key)) return;
  const topic = currentTopic();
  const basePrompt = (dir.image_prompt || dir.visual_metaphor || dir.title || '').trim();
  if (!basePrompt) {
    showFormMsg(L('这个方向缺少画面描述。', 'This angle is missing an image prompt.'), 3500);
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
        ...(dir.slug ? { slug: dir.slug } : {}),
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
          ...(dir.slug ? { slug: dir.slug } : {}),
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
        ? L(`原参考图已超过有效期，已按文字描述为「${dir.title}」提交概念图生成。`, `Expired reference dropped. Submitted concept image for "${dir.title}" from text.`)
        : L(`已为「${dir.title}」提交概念图，生成后将直接展示在方向卡片中。`, `Submitted concept frame for "${dir.title}". It will appear on the card when ready.`),
      5000
    );
    watchJob(r.job);
    await refresh();
  } catch (e) {
    showFormMsg(formatUserError(e, '概念图提交失败，请重试。', 'Could not start image generation. Please retry.'), 5500);
  } finally {
    busyDirActions.delete(key);
    renderExploreStage(true);
  }
}

function attachHookLine(promptText, hookLine) {
  const base = String(promptText || '').trim();
  const hook = String(hookLine || '').trim().replace(/^[“"「『]+|[”"」』]+$/g, '').trim();
  if (!hook) return base;
  const norm = s => s.toLowerCase().replace(/[\s“”"‘’'「」『』，。！？,.!?:：;；—\-…]/g, '');
  if (norm(base).includes(norm(hook))) return base;
  const cue = L(
    `开场旁白/台词（原声自然念出，语气契合画面情绪，画面不叠加文字字幕）：“${hook}”`,
    `Opening spoken voiceover (delivered naturally in matching tone, no on-screen captions): "${hook}"`
  );
  return base ? `${base}\n${cue}` : cue;
}

async function generateDirectionVideo(dir, specificImgJob = null) {
  const key = 'vid:' + dir.id;
  if (busyDirActions.has(key)) return;
  const topic = currentTopic();
  const basePrompt = (dir.video_prompt || dir.visual_metaphor || dir.title || '').trim();
  if (!basePrompt) {
    showFormMsg(L('这个方向缺少动态画面描述。', 'This angle is missing a video prompt.'), 3500);
    return;
  }
  const withVoice = attachHookLine(basePrompt, dir.hook_line);
  const fullPrompt = combineWithStyle(topic.styleAnchor, withVoice).slice(0, 8000);
  const sec = dir.recommended_seconds === 10 ? 10 : 15;
  const maxRefN = flowInfo?.online ? 7 : 6;
  const topicRefIds = (topic.refs || []).map(r => r.id).filter(Boolean).slice(0, maxRefN);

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

    const useTopicRefs = !frameId && videoEngine !== 'h3' && topicRefIds.length > 0;
    const makePayload = includeRefs => ({
      prompt: fullPrompt,
      kind: 'video',
      engine: videoEngine,
      quality: videoQuality,
      precision: modelMode,
      seconds: sec,
      ...(dir.slug ? { slug: dir.slug } : {}),
      shots: [{
        seconds: sec,
        prompt: fullPrompt,
        ...(frameId ? { frame: frameId } : includeRefs ? { refs: topicRefIds } : {})
      }],
      request_id: crypto.randomUUID()
    });

    let r;
    let droppedExpiredRefs = false;
    try {
      r = await api('create', makePayload(useTopicRefs));
    } catch (err) {
      if (useTopicRefs && String(err?.message || '').includes('参考图无效或已过期')) {
        droppedExpiredRefs = true;
        r = await api('create', makePayload(false));
      } else {
        throw err;
      }
    }
    rememberJobs([r.job]);
    dir.videoJobs.push({ id: r.job.id, token: r.job.watch_token || '' });
    changed();
    setWorkKind('video', true);
    showFormMsg(
      frameId
        ? L(`已基于概念帧为「${dir.title}」提交 ${sec} 秒动态样片！`, `Submitted ${sec}s concept reel from frame for "${dir.title}".`)
        : useTopicRefs && !droppedExpiredRefs
          ? L(`已结合参考图为「${dir.title}」提交 ${sec} 秒动态样片！`, `Submitted ${sec}s concept reel using reference images for "${dir.title}".`)
          : droppedExpiredRefs
            ? L(`原参考图已超过有效期，已按文字描述为「${dir.title}」提交 ${sec} 秒动态样片。`, `Expired reference dropped. Submitted ${sec}s concept reel for "${dir.title}" from text.`)
            : L(`已为「${dir.title}」提交 ${sec} 秒动态样片！`, `Submitted ${sec}s concept reel for "${dir.title}".`),
      5000
    );
    watchJob(r.job);
    await refresh();
  } catch (e) {
    showFormMsg(formatUserError(e, '动态样片提交失败，请重试。', 'Could not start video generation. Please retry.'), 5500);
  } finally {
    busyDirActions.delete(key);
    renderExploreStage(true);
  }
}

function makeTileKey(kind, refId, j, extra = '') {
  return `${lang}:${kind}:${refId}:${j ? `${j.state}:${j.media_ready ? 1 : 0}:${j.progress || 0}:${j.gpu || ''}:${j.message || ''}` : 'sync'}:${extra}`;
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
      btn.title = L('点击放大查看概念图', 'Click to inspect concept image');
      const im = document.createElement('img');
      im.src = thumbUrl(j, 'sm');
      im.loading = 'lazy';
      im.decoding = 'async';
      im.alt = dir.title + L(' 概念图', ' concept image');
      im.dataset.jobId = j.id;
      im.onerror = () => {
        if (im.dataset.fb) return;
        im.dataset.fb = '1';
        im.src = mediaUrl(j);
      };
      btn.append(im);
      btn.onclick = () => openPreview(j);

      const foot = tx('div', '', 'mediaTileFoot');
      foot.append(modelBadgeEl(j.gpu, 'micro', L('概念帧', 'Concept')));
      const acts = tx('span', '');
      acts.style.display = 'inline-flex';
      acts.style.gap = '4px';
      acts.style.alignItems = 'center';
      if (videoEngine !== 'h3') {
        const animBtn = busyDirActions.has('vid:' + dir.id)
          ? tx('button', L('提交中…', 'Sending…'), 'mediaTileBtn')
          : iconBtn('play', L('拉动样片', 'Animate'), 'mediaTileBtn', 11);
        animBtn.type = 'button';
        animBtn.disabled = busyDirActions.has('vid:' + dir.id);
        animBtn.title = L('以这张概念帧为首帧生成动态样片', 'Animate this concept frame into a video reel');
        animBtn.onclick = () => generateDirectionVideo(dir, j);
        acts.append(animBtn);
      }
      const rm = removeBtn(L('从卡片移除', 'Remove from card'));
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
      const st = j ? stateLabel(j.state) : L('同步中', 'Syncing');
      const detail = j?.state === 'failed'
        ? (cleanUserStatus(j.message) || L('生成未完成', 'Generation failed'))
        : j?.state === 'running'
          ? L(`生成概念图中${j.progress ? ' ' + j.progress + '%' : '…'}`, `Rendering image${j.progress ? ' ' + j.progress + '%' : '…'}`)
          : (cleanUserStatus(j?.message) || L(`概念图 · ${st}`, `Image · ${st}`));
      pend.append(tx('span', detail));
      const foot = tx('div', '', 'mediaTileFoot');
      foot.append(modelBadgeEl(j?.gpu, 'micro', L('概念帧', 'Concept')));
      const acts = tx('span', '');
      acts.style.display = 'inline-flex';
      acts.style.gap = '4px';
      acts.style.alignItems = 'center';
      if (j?.state === 'failed') {
        const retryBtn = tx('button', L('重试', 'Retry'), 'mediaTileBtn');
        retryBtn.type = 'button';
        retryBtn.onclick = () => {
          dir.imageJobs.splice(idx, 1);
          generateDirectionImage(dir);
        };
        acts.append(retryBtn);
      }
      const rm = removeBtn(L('移除记录', 'Remove'));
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
      const play = iconBtn('play', `${j.seconds || dir.recommended_seconds}s`, 'mediaVideoBadge', 12);
      play.onclick = () => openPreview(j);
      bindHoverWarm(posterWrap, j);
      posterWrap.append(poster, play);
      const foot = tx('div', '', 'mediaTileFoot');
      foot.append(modelBadgeEl(j.gpu, 'micro', L('动态样片', 'Concept Reel')));
      const acts = tx('span', '');
      acts.style.display = 'inline-flex';
      acts.style.gap = '6px';
      acts.style.alignItems = 'center';
      const rm = removeBtn(L('从卡片移除', 'Remove from card'));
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
      const st = j ? stateLabel(j.state) : L('同步中', 'Syncing');
      const detail = j?.state === 'failed'
        ? (cleanUserStatus(j.message) || L('样片未完成', 'Video failed'))
        : j?.state === 'running'
          ? L(`生成样片中${j.progress ? ' ' + j.progress + '%' : '…'}`, `Rendering video${j.progress ? ' ' + j.progress + '%' : '…'}`)
          : (cleanUserStatus(j?.message) || L(`动态样片 · ${st}`, `Reel · ${st}`));
      pend.append(tx('span', detail));
      const foot = tx('div', '', 'mediaTileFoot');
      foot.append(tx('span', L(`${dir.recommended_seconds}秒样片`, `${dir.recommended_seconds}s Reel`), 'micro'));
      const acts = tx('span', '');
      acts.style.display = 'inline-flex';
      acts.style.gap = '4px';
      acts.style.alignItems = 'center';
      if (j?.state === 'failed') {
        const retryBtn = tx('button', L('重试', 'Retry'), 'mediaTileBtn');
        retryBtn.type = 'button';
        retryBtn.onclick = () => {
          dir.videoJobs.splice(idx, 1);
          generateDirectionVideo(dir);
        };
        acts.append(retryBtn);
      }
      const rm = removeBtn(L('移除记录', 'Remove'));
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
      vidBtn.textContent = (hasReadyImg && videoEngine !== 'h3') ? L('图生样片', 'Animate Frame') : L('动态样片', 'Video Reel');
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
  tags.append(tx('span', dir.tag || L('方向', 'Angle'), 'angleTag'));
  tags.append(tx('span', `${dir.recommended_seconds || 15}s`, 'angleSec'));
  if (childCount > 0) tags.append(tx('span', L(`${childCount} 支`, `${childCount} sub`), 'angleSec'));

  const tools = tx('div', '', 'angleHeadTools');
  const starBtn = iconBtn(dir.starred ? 'starFilled' : 'star', dir.starred ? L('已选', 'Picked') : L('提案', 'Pick'), 'starBtn', 12);
  starBtn.setAttribute('aria-pressed', String(Boolean(dir.starred)));
  starBtn.onclick = () => {
    dir.starred = !dir.starred;
    changed();
    renderExploreStage();
  };
  const delBtn = removeBtn(L('移除', 'Remove'));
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
  const hookQuote = tx('blockquote', dir.hook_line ? L(`“${dir.hook_line}”`, `"${dir.hook_line}"`) : '', 'angleHook');
  hookQuote.hidden = !dir.hook_line;
  vBox.append(hookQuote);
  if (dir.visual_metaphor || dir.hook_line) card.append(vBox);

  const mediaEl = buildDirectionMedia(dir);
  if (mediaEl) card.append(mediaEl);

  const fold = document.createElement('details');
  fold.className = 'anglePromptFold';
  fold.open = openPromptDirs.has(dir.id);
  fold.ontoggle = () => {
    if (fold.open) openPromptDirs.add(dir.id);
    else openPromptDirs.delete(dir.id);
  };
  fold.append(tx('summary', L('提示词与台词', 'Prompts & Line')));
  const foldBody = tx('div', '', 'anglePromptBody');
  const hookLbl = tx('label', L('开场旁白 / 台词', 'Opening Voiceover / Line'));
  const hookInp = document.createElement('input');
  hookInp.type = 'text';
  hookInp.maxLength = 400;
  hookInp.placeholder = L('将作为开场原声旁白带入样片', 'Spoken naturally in the opening of the reel');
  hookInp.value = dir.hook_line || '';
  hookInp.oninput = () => {
    dir.hook_line = hookInp.value.trim();
    hookQuote.textContent = dir.hook_line ? L(`“${dir.hook_line}”`, `"${dir.hook_line}"`) : '';
    hookQuote.hidden = !dir.hook_line;
    changed();
  };
  const imgLbl = tx('label', L('生图提示词', 'Image Prompt'));
  const imgTa = document.createElement('textarea');
  imgTa.rows = 2;
  imgTa.value = dir.image_prompt || '';
  imgTa.oninput = () => { dir.image_prompt = imgTa.value; changed(); };
  const vidLbl = tx('label', L('样片提示词', 'Video Prompt'));
  const vidTa = document.createElement('textarea');
  vidTa.rows = 2;
  vidTa.value = dir.video_prompt || '';
  vidTa.oninput = () => { dir.video_prompt = vidTa.value; changed(); };
  foldBody.append(hookLbl, hookInp, imgLbl, imgTa, vidLbl, vidTa);
  fold.append(foldBody);
  card.append(fold);

  if (openSteerDirs.has(dir.id)) {
    const steerBox = tx('div', '', 'steerBox');
    const inp = document.createElement('input');
    inp.type = 'text';
    inp.placeholder = L('输入细分方向（留空自动深挖）', 'Steer sub-angles (leave blank to auto-branch)');
    inp.value = steerDrafts.get(dir.id) || '';
    inp.oninput = () => steerDrafts.set(dir.id, inp.value);
    const dirStreaming = streamTasks.has(dir.id);
    const go = tx('button', dirStreaming ? L('延展中…', 'Branching…') : L('延展', 'Branch'), 'primary compactBtn');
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
  const imgBtn = tx('button', imgBusy ? L('提交中…', 'Sending…') : (dir.imageJobs.length ? L('再出图', 'New Frame') : L('概念图', 'Concept Frame')), 'actBtn actPrimary');
  imgBtn.type = 'button';
  imgBtn.disabled = imgBusy;
  imgBtn.onclick = () => generateDirectionImage(dir);

  const readyImg = [...(dir.imageJobs || [])].reverse().map(x => findJobById(x.id)).find(j => j && j.state === 'done' && j.media_ready);
  const vidBusy = busyDirActions.has('vid:' + dir.id);
  const vidLabel = vidBusy
    ? L('提交中…', 'Sending…')
    : (readyImg && videoEngine !== 'h3' ? L('图生样片', 'Animate Frame') : L('动态样片', 'Video Reel'));
  const vidBtn = tx('button', vidLabel, 'actBtn');
  vidBtn.type = 'button';
  vidBtn.disabled = vidBusy;
  vidBtn.onclick = () => generateDirectionVideo(dir, readyImg || null);

  const branchBusy = busyDirActions.has('branch:' + dir.id);
  const branchBtn = tx('button', branchBusy ? L('延展中…', 'Branching…') : (openSteerDirs.has(dir.id) ? L('收起', 'Close') : L('往下拓', 'Branch')), 'actBtn');
  branchBtn.type = 'button';
  branchBtn.disabled = branchBusy;
  branchBtn.onclick = () => {
    if (openSteerDirs.has(dir.id)) openSteerDirs.delete(dir.id);
    else openSteerDirs.add(dir.id);
    renderExploreStage();
    if (openSteerDirs.has(dir.id)) {
      const inp = document.querySelector(`.angleCard[data-dir-id="${dir.id}"] .steerBox input`);
      if (inp) inp.focus({ preventScroll: true });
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
    const crumb = tx('div', '', 'branchCrumb');
    crumb.append(svgIcon('cornerDownRight', 13), document.createTextNode(L(`延展自「${d.title}」（${kids.length} 个子方向）`, `Branched from "${d.title}" (${kids.length} sub-angles)`)));
    sub.append(crumb);
    sub.append(renderBranchGroup(kids, byParent, depth + 1));
    group.append(sub);
  }
  return group;
}

let lastExploreStructKey = '';

function exploreStructKey(topic) {
  return [
    lang,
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
  const pitchLabel = starredN ? L(`导出提案 (${starredN})`, `Export Deck (${starredN})`) : L('导出提案', 'Export Deck');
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
  tree.replaceChildren(roots.length ? renderBranchGroup(roots, byParent, 0) : tx('div', L('点击上方「发散方向」生成创意卡片', 'Click "Explore" above to generate creative cards.'), 'empty'));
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
  if (!res.ok) throw new Error(L(`原片拉取失败（HTTP ${res.status}）`, `Failed to fetch media (HTTP ${res.status})`));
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

function mediaDownloadName(j) {
  if (j && typeof j.download_name === 'string' && /^[a-z0-9][a-z0-9._-]{1,48}$/i.test(j.download_name)) {
    return j.download_name;
  }
  return 'frame-' + String(j?.id || 'file').slice(0, 4) + (jobKind(j) === 'image' ? '.png' : '.mp4');
}

async function saveMediaToPhotos(j, btn, notify) {
  const isImage = jobKind(j) === 'image';
  const dlName = mediaDownloadName(j);
  const mime = isImage ? 'image/png' : 'video/mp4';
  const actionHint = isImage ? L('「保存图像」', '"Save Image"') : L('「保存视频」', '"Save Video"');
  const cacheKey = j.id + ':' + (j.media_ver || '') + ':' + dlName;
  const defaultLabel = L('存相册', 'Save to Photos');
  const say = msg => {
    if (typeof notify === 'function') notify(msg);
    else showJobsMsg(msg, 5000);
  };
  let file = shareFileCache.get(cacheKey);
  try {
    if (!file) {
      btn.disabled = true;
      btn.textContent = L('准备中…', 'Preparing…');
      let blob;
      try {
        blob = await fetchBlobWithProgress(mediaUrl(j), pct => {
          btn.textContent = L(`准备中 ${pct}%`, `Preparing ${pct}%`);
        });
      } catch (firstErr) {
        if (firstErr?.name === 'TypeError' || /load failed|failed to fetch|network/i.test(firstErr?.message || '')) {
          await new Promise(r => setTimeout(r, 350));
          blob = await fetchBlobWithProgress(mediaUrl(j), pct => {
            btn.textContent = L(`准备中 ${pct}%`, `Preparing ${pct}%`);
          });
        } else {
          throw firstErr;
        }
      }
      file = new File([blob], dlName, { type: mime });
      if (shareFileCache.size >= 3) shareFileCache.delete(shareFileCache.keys().next().value);
      shareFileCache.set(cacheKey, file);
    }
    btn.disabled = false;
    btn.textContent = defaultLabel;
    // Pass only { files } so iOS Safari Share Sheet always surfaces "Save Video / Save Image".
    await navigator.share({ files: [file] });
    say(isImage ? '' : L('选「保存视频」存相册，微信点「照片」发即为视频', 'Choose "Save Video" to keep in Photos'));
  } catch (e) {
    btn.disabled = false;
    if (e?.name === 'AbortError') {
      btn.textContent = defaultLabel;
      return;
    }
    if (e?.name === 'NotAllowedError' && file) {
      btn.textContent = L('再点一下存相册', 'Tap again to Save');
      say(L(`已备好，再点一下后选${actionHint}`, `Ready. Tap again then choose ${actionHint}`));
      return;
    }
    btn.textContent = defaultLabel;
    const isNet = e?.name === 'TypeError' || /load failed|failed to fetch|network/i.test(e?.message || '');
    say(isNet ? L('网络波动，请重试', 'Network hiccup, please retry') : formatUserError(e, '保存失败，请重试', 'Save failed, please retry'));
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
    showFormMsg(L('先发散出至少一个创意方向，再导出提案。', 'Generate at least one creative angle before exporting.'), 3500);
    return;
  }
  const btns = [$('exportPitchBtn'), $('exportPitchBtn2')].filter(Boolean);
  for (const b of btns) {
    b.disabled = true;
    b.dataset.busy = '1';
    b.textContent = L('打包中…', 'Packing…');
  }
  showFormMsg(L('正在打包视觉提案页…', 'Packaging visual pitch deck…'));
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
        imgsHtml.push(`<figure class="frame"><img src="${escapeHtml(dataUrl || abs)}" alt="${escapeHtml(d.title)} ${L('概念帧', 'concept frame')}"><figcaption>${L('视觉概念帧', 'Visual Concept Frame')}</figcaption></figure>`);
      }
      const vidsHtml = [];
      for (const ref of d.videoJobs || []) {
        const j = findJobById(ref.id);
        if (!j || j.state !== 'done' || !j.media_ready) continue;
        const abs = new URL(mediaUrl(j), location.href).href;
        const dlHref = abs + (abs.includes('?') ? '&' : '?') + 'download=1';
        vidsHtml.push(`<div class="videoCard"><video controls playsinline preload="metadata" src="${escapeHtml(abs)}"></video><div class="videoFoot"><span>${L(`${j.seconds || d.recommended_seconds} 秒动态概念样片`, `${j.seconds || d.recommended_seconds}s Concept Reel`)}</span><a href="${escapeHtml(dlHref)}" download="${escapeHtml(mediaDownloadName(j))}" target="_blank" rel="noopener">${L('打开 / 下载原片', 'Open / Download HD')}</a></div></div>`);
      }

      sectionsHtml.push(`
        <article class="card">
          <div class="cardTop">
            <span class="num">${String(i + 1).padStart(2, '0')}</span>
            <span class="pill">${escapeHtml(d.tag || L('破局方向', 'Angle'))}</span>
            <span class="sec">${L(`${d.recommended_seconds || 15}s 建议样片`, `${d.recommended_seconds || 15}s reel`)}</span>
            ${parent ? `<span class="crumb">${L('延展自：', 'Branched from: ')}${escapeHtml(parent.title)}</span>` : ''}
          </div>
          <h2>${escapeHtml(d.title)}</h2>
          ${d.why_unexpected ? `<p class="why">${escapeHtml(d.why_unexpected)}</p>` : ''}
          <div class="grid2">
            <div class="box"><h3>${L('标志性视觉画面', 'Key Visual Frame')}</h3><p>${escapeHtml(d.visual_metaphor)}</p></div>
            ${d.hook_line ? `<div class="box"><h3>${L('开场 5 秒旁白 / 金句', 'Opening 5s Hook / Line')}</h3><p class="quote">${L(`“${escapeHtml(d.hook_line)}”`, `"${escapeHtml(d.hook_line)}"`)}</p></div>` : ''}
          </div>
          ${imgsHtml.length ? `<div class="mediaGrid">${imgsHtml.join('')}</div>` : ''}
          ${vidsHtml.length ? `<div class="videoList">${vidsHtml.join('')}</div>` : ''}
        </article>
      `);
    }

    const title = topicDisplayTitle(topic);
    const today = new Intl.DateTimeFormat(lang === 'en' ? 'en-US' : 'zh-CN', { year: 'numeric', month: '2-digit', day: '2-digit' }).format(new Date());
    const lightExport = theme === 'light';
    const exportVars = lightExport
      ? `:root{--bg:#f4f5ef;--panel:#fcfcf9;--box:#f3f6ee;--line:#d6ddd0;--hdr-bg:linear-gradient(135deg,#f6f9f1,#edf2e6);--hdr-line:#cad6c0;--ink:#182018;--why:#3a4938;--dim:#4c5a4b;--accent:#2e4e1d;--accent-ink:#f7fcee;--pill-bg:#e5f1d3;--pill-line:#b6d196;--quote:#2b4a1b;--media-bg:#e8ede2;}`
      : `:root{--bg:#101310;--panel:#171c18;--box:#121712;--line:#2e382d;--hdr-bg:linear-gradient(135deg,#1a2319,#121712);--hdr-line:#3c4a38;--ink:#eff1e8;--why:#d1dcc9;--dim:#9ca899;--accent:#dff49c;--accent-ink:#1f2d11;--pill-bg:#222e1d;--pill-line:#3e5533;--quote:#ebf7cc;--media-bg:#0b0e0b;}`;
    const html = `<!doctype html>
<html lang="${lang === 'en' ? 'en' : 'zh-CN'}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>${escapeHtml(title)} · ${L('创意视觉提案', 'Creative Pitch Deck')}</title>
<style>
  ${exportVars}
  *{box-sizing:border-box}
  body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.68 -apple-system,BlinkMacSystemFont,"PingFang SC","Noto Sans CJK SC",sans-serif;padding:32px 20px 64px}
  main{max-width:960px;margin:0 auto;display:grid;gap:22px}
  header{border:1px solid var(--hdr-line);border-radius:16px;padding:28px 30px;background:var(--hdr-bg)}
  .kicker{font-size:12px;letter-spacing:.12em;color:var(--accent);text-transform:uppercase;margin-bottom:8px}
  h1{margin:0 0 10px;font-size:32px;line-height:1.25;font-family:"Songti SC","Noto Serif CJK SC",Georgia,serif}
  .meta{color:var(--dim);font-size:13px}
  .diag{margin-top:16px;padding:14px 16px;border-radius:10px;background:var(--box);border-left:3px solid var(--accent)}
  .diag b{display:block;font-size:12px;color:var(--accent);margin-bottom:4px}
  .card{border:1px solid var(--line);border-radius:14px;background:var(--panel);padding:24px 26px;break-inside:avoid}
  .cardTop{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:10px}
  .num{font:12px ui-monospace,monospace;color:var(--accent-ink);background:var(--accent);padding:2px 8px;border-radius:6px;font-weight:700}
  .pill{font-size:12px;color:var(--accent);background:var(--pill-bg);border:1px solid var(--pill-line);padding:2px 9px;border-radius:999px}
  .sec,.crumb{font-size:12px;color:var(--dim)}
  .card h2{margin:0 0 8px;font-size:22px;line-height:1.35}
  .why{margin:0 0 14px;color:var(--why)}
  .grid2{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:12px}
  .box{background:var(--box);border:1px solid var(--line);border-radius:10px;padding:12px 14px}
  .box h3{margin:0 0 4px;font-size:12px;color:var(--dim);font-weight:600}
  .box p{margin:0;font-size:14px}
  .quote{color:var(--quote);font-style:italic}
  .mediaGrid{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:12px;margin-top:16px}
  .frame{margin:0;border:1px solid var(--line);border-radius:10px;overflow:hidden;background:var(--media-bg)}
  .frame img{width:100%;display:block;aspect-ratio:16/10;object-fit:cover}
  .frame figcaption{padding:7px 10px;font-size:12px;color:var(--dim)}
  .videoList{display:grid;gap:12px;margin-top:14px}
  .videoCard{border:1px solid var(--line);border-radius:10px;overflow:hidden;background:var(--media-bg)}
  .videoCard video{width:100%;max-height:420px;display:block;background:#000}
  .videoFoot{display:flex;justify-content:space-between;align-items:center;padding:8px 12px;font-size:12.5px;color:var(--dim)}
  .videoFoot a{color:var(--accent);text-decoration:none}
  footer{text-align:center;color:var(--dim);font-size:12px;margin-top:10px}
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
    <div class="kicker">${L('飞幕 FRAME · 商业创意与视觉提案', 'FRAME · CREATIVE & VISUAL PITCH')}</div>
    <h1>${escapeHtml(title)}</h1>
    <div class="meta">${L(`提案日期：${escapeHtml(today)} · 共 ${chosen.length} 套精选创意方向${topic.styleAnchor ? ' · 视觉基调：' + escapeHtml(topic.styleAnchor) : ''}`, `Date: ${escapeHtml(today)} · ${chosen.length} curated creative angles${topic.styleAnchor ? ' · Tone: ' + escapeHtml(topic.styleAnchor) : ''}`)}</div>
    ${topic.diagnosis ? `<div class="diag"><b>${L('策略破局诊断', 'Strategic Diagnosis')}</b>${escapeHtml(topic.diagnosis)}</div>` : ''}
  </header>
  ${sectionsHtml.join('\n')}
  <footer>${L('由飞幕（Frame）商业创意工作台生成 · 可直接浏览器打印为 PDF 交付客户', 'Generated by Frame Studio · Print directly to PDF from your browser')}</footer>
</main>
</body>
</html>`;

    const safeName = (title.replace(/[\\/:*?"<>|]/g, '_') || L('飞幕创意提案', 'frame-pitch')) + L('_商业提案.html', '_pitch.html');
    downloadTextFile(safeName, html, 'text/html;charset=utf-8');
    showFormMsg(L(`已导出甲方提案页（含 ${chosen.length} 个创意方向与离线概念图），可直接发给客户或打印为 PDF。`, `Exported pitch deck (${chosen.length} angles with offline concept frames). Ready to share or print to PDF.`), 5500);
  } catch (e) {
    showFormMsg(L('导出提案页失败：', 'Export failed: ') + formatUserError(e, '请重试', 'please retry'), 5000);
  } finally {
    const starredN = topic.directions.filter(d => d.starred).length;
    const pitchLabel = starredN ? L(`导出提案 (${starredN})`, `Export Deck (${starredN})`) : L('导出提案', 'Export Deck');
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
      box.append(tx('label', L('分镜 ' + (i + 1) + (shot.seconds ? ' · ' + shot.seconds + ' 秒' : ''), 'Shot ' + (i + 1) + (shot.seconds ? ' · ' + shot.seconds + 's' : ''))));
    }
    box.append(tx('p', shot.prompt));
    if (isImage && shot.h3_prompt) {
      const details = document.createElement('details');
      details.open = writing;
      details.append(tx('summary', writing ? L('正在完善', 'Refining') : L('完整描述', 'Full Prompt')), tx('p', shot.h3_prompt));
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
  const matchesKind = Boolean(cur && jobKind(cur) === creationKind);
  const isSessionJob = Boolean(cur && sessionBoardJobId && cur.id === sessionBoardJobId);
  const shouldShow = studioMode === 'direct' && matchesKind && (writing || isSessionJob) && Boolean(writing || failed || view.length);

  card.hidden = !shouldShow;
  card.dataset.empty = shouldShow ? '0' : '1';
  if (!shouldShow) {
    c.replaceChildren();
    return;
  }

  $('boardHeading').textContent = isImage ? L('实时画面设计', 'Live Visual Plan') : L('实时分镜', 'Live Storyboard');
  $('shotLabel').textContent = writing
    ? L('创作中', 'Planning')
    : view.length
      ? (isImage ? L('描述已就绪', 'Prompt Ready') : L(`${view.length} 镜 · ${cur.seconds} 秒`, `${view.length} ${view.length === 1 ? 'shot' : 'shots'} · ${cur.seconds}s`))
      : failed
        ? L('创作中断', 'Interrupted')
        : L('等待创意', 'Waiting');

  const hint = $('shotHint');
  if (failed) {
    hint.hidden = false;
    hint.textContent = cleanUserStatus(cur.message) || L('编排失败，请重试。', 'Planning failed. Please retry.');
  } else if (writing) {
    hint.hidden = false;
    hint.textContent = isImage
      ? L('正在扩写构图、光线、材质与细节…', 'Expanding composition, lighting, and textures…')
      : (view.length ? L(`已写出 ${view.length} 段分镜，正在继续丰富细节…`, `Drafted ${view.length} shots, refining details…`) : L('导演正在拆解并丰富分镜…', 'Directing and breaking down shots…'));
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
    toggle.textContent = collapsed ? (isImage ? L('展开描述', 'Expand') : L(`展开 ${view.length} 镜`, `Show ${view.length} ${view.length === 1 ? 'shot' : 'shots'}`)) : L('收起', 'Collapse');
  }

  renderShotRows(c, view, isImage, writing);
}

$('toggleShots').onclick = () => {
  const isClosed = $('boardCard').dataset.collapsed === '1';
  boardManual = isClosed ? 'open' : 'closed';
  renderShots();
};

async function watchJob(j, fromDirectSubmit = false) {
  const ticket = ++watchToken;
  activeJob = j.id;
  if (fromDirectSubmit) sessionBoardJobId = j.id;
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

function save(doneLabel = 'saved') {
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
      if (v === version) setDraftStatus(doneLabel ? (synced && doneLabel === 'saved' ? 'synced' : doneLabel) : '');
    } catch {
      if (v === version) setDraftStatus('limited');
    }
  });
  return saveChain;
}

function changed() {
  requestId = null;
  version++;
  syncComposerMeta();
  syncActiveTopicFromDom();
  setDraftStatus('saving');
  clearTimeout(timer);
  timer = setTimeout(() => save('saved'), 400);
}

function clearComposer(statusLabel = 'cleared', focusInput = true) {
  requestId = null;
  version++;
  clearTimeout(timer);
  $('prompt').value = '';
  parentId = '';
  paintReply();
  syncComposerMeta();
  showFormMsg('');
  setDraftStatus(statusLabel);
  save(statusLabel);
  if (focusInput) $('prompt').focus();
}

// ---------- Bottom Works Library ----------
function detailDate(ts) {
  const n = Number(ts);
  if (!Number.isFinite(n) || n <= 0) return '';
  return new Intl.DateTimeFormat(lang === 'en' ? 'en-US' : 'zh-CN', {
    month: 'numeric',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
    timeZone: 'Asia/Shanghai'
  }).format(new Date(n * 1000));
}

function fmtEta(sec) {
  if (sec >= 60) return L('约 ' + Math.round(sec / 60) + ' 分钟', '~' + Math.round(sec / 60) + 'm');
  return L('约 ' + Math.max(1, Math.round(sec)) + ' 秒', '~' + Math.max(1, Math.round(sec)) + 's');
}

function conciseQueueMsg(j) {
  if (j.renderer === 'flow') {
    return L('排队生成中…', 'Queued…');
  }
  const msg = String(j.message || '');
  const prefix = j.recovering ? L('GPU 断线自动恢复 · ', 'GPU recovering · ') : '';
  const pos = j.queue_position ? L(`第 ${j.queue_position} 位 · `, `#${j.queue_position} in queue · `) : '';
  if (msg.includes('即将接单')) return prefix + pos + L('GPU 就绪，即将开始', 'GPU ready, starting soon');
  if (msg.includes('运行时已达上限')) {
    return prefix + pos + L(
      '账号 3 卡名额已满（自动腾退闲置卡中；若浏览器开有手动 Colab 页可关闭释放）',
      'GPU runtime quota full (reclaiming idle slots automatically)'
    );
  }
  if (msg.includes('准备模型') || msg.includes('加载模型')) return prefix + pos + L('正在加载模型，稍后自动开始', 'Loading model weights, starting shortly');
  if (msg.includes('前序任务') || msg.includes('在线渲染')) return prefix + pos + L('前序任务生成中，空闲后自动接单', 'Previous job rendering, will start automatically');
  if (msg.includes('额度受限')) return prefix + pos + L('云端算力繁忙，已保存并自动重试', 'Cloud capacity busy, queued for auto-retry');
  if (msg.includes('申请')) return prefix + pos + L('正在唤醒匹配的云端 GPU', 'Waking matching cloud GPU');
  if (msg.includes('断线')) return L('GPU 断线，已保留完成片段并自动重排', 'GPU disconnected, completed clips kept & rescheduling');
  return prefix + (pos ? L(`${pos}等待空闲 GPU`, `${pos}waiting for idle GPU`) : L('已就绪，等待空闲 GPU', 'Ready, waiting for idle GPU'));
}

function conciseRunStage(j) {
  const s = String(j.message || '').trim();
  if (j.recovering) return L('任务回报中断，正在检查并自动恢复…', 'Heartbeat paused, checking and recovering…');
  if (j.kind === 'image') {
    if (j.progress >= 92) return L('正在保存图片…', 'Saving image…');
    if (s.includes('领取任务')) return L('已接单，即将开始生图…', 'Accepted, starting image render…');
    return L('正在生成图片…', 'Rendering image…');
  }
  const m = /^生成第 (\d+)\/(\d+) 镜$/.exec(s);
  if (m) return L(`第 ${m[1]}/${m[2]} 镜渲染中…`, `Rendering shot ${m[1]}/${m[2]}…`);
  if (s.includes('准备 GPU')) return L('正在准备渲染环境…', 'Preparing render environment…');
  if (s.includes('领取任务')) return L('GPU 已接单，即将开始…', 'GPU accepted, starting…');
  if (s.includes('拼接视频')) return L('正在合成音画与配乐…', 'Compositing audio and video…');
  if (s.includes('独立分镜')) return L('等待并行分镜汇总…', 'Collecting parallel shots…');
  return cleanUserStatus(s) || L('正在生成…', 'Rendering…');
}

function preparationDetail(list, container) {
  const labels = {
    environment: L('启动环境', 'Starting environment'),
    download: L('下载权重', 'Downloading weights'),
    copying: L('传入本机缓存', 'Copying local cache'),
    cache: L('复用本机权重', 'Reusing cached weights'),
    loading: L('加载模型', 'Loading model'),
    failed: L('准备失败，等待自动重试', 'Prep failed, retrying automatically')
  };
  const gb = n => (n / 1e9).toFixed(1) + ' GB';
  const now = Math.floor(Date.now() / 1000) + serverClockOffset;
  for (const p of list || []) {
    const kind = p.mode === 'bf16' ? L('视频 · 原始 BF16', 'Video · BF16') : L('视频 · 量化版', 'Video · Quantized');
    const box = tx('div', '', 'jobLive preparation');
    const title = kind + ' GPU · ' + (labels[p.stage] || L('等待执行端回报', 'Waiting for worker'));
    const top = tx('div', '', 'samplerTop');
    top.append(tx('b', title));
    box.append(top);
    if (p.bytes_total > 0) {
      const bar = document.createElement('progress');
      bar.max = p.bytes_total;
      bar.value = p.bytes_done;
      bar.setAttribute('aria-label', title + L('，按完整文件统计', ', counted by completed files'));
      box.append(bar, tx('p', L(`权重已就绪 ${gb(p.bytes_done)} / ${gb(p.bytes_total)} · ${p.files_done} / ${p.files_total} 个文件`, `Weights ready ${gb(p.bytes_done)} / ${gb(p.bytes_total)} · ${p.files_done} / ${p.files_total} files`), 'statusLine'));
      if (p.reused_bytes > 0) box.append(tx('p', L(`其中 ${gb(p.reused_bytes)} 已复用本机缓存`, `${gb(p.reused_bytes)} reused from local cache`), 'statusLine'));
      box.append(tx('p', L('按完整文件更新，不含尚未完成的文件', 'Updates per completed file'), 'statusLine'));
    } else {
      const detail = p.stage === 'failed'
        ? L('任务已保留，后台会重新尝试。', 'Job preserved, retrying in background.')
        : p.stage === 'loading'
          ? L('正在将模型载入内存和显存，完成后自动生成。', 'Loading model into RAM/VRAM, generation starts automatically.')
          : L('正在安装依赖或启动执行环境，完成后自动进入下一阶段。', 'Setting up worker environment, proceeding automatically.');
      box.append(tx('p', detail, 'statusLine'));
    }
    const age = Math.max(0, Math.floor(now - p.seen));
    const elapsed = age < 60 ? L(`${age} 秒`, `${age}s`) : L(`${Math.floor(age / 60)} 分 ${age % 60} 秒`, `${Math.floor(age / 60)}m ${age % 60}s`);
    box.append(tx('p', (p.stale ? L('准备进度回报已中断，以上为最后一次实测 · ', 'Progress heartbeat stalled, last update ') : L('最近回报：', 'Last update: ')) + elapsed + L('前', ' ago'), 'statusLine' + (p.stale ? ' statusWarn' : '')));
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
        ? L('正在扩写构图、光线与画面细节…', 'Expanding composition, lighting, and details…')
        : (n ? L(`正在编排分镜（已写出 ${n} 段）…`, `Planning storyboard (${n} shots drafted)…`) : L('已收到创意，导演正在编排分镜…', 'Brief received, directing storyboard…')),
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
          ? L(`画面采样 · ${s.done}/${s.total} 步`, `Sampling · ${s.done}/${s.total} steps`)
          : L(`第 ${s.shot}/${totalShots} 镜 · ${s.done}/${s.total} 步`, `Shot ${s.shot}/${totalShots} · ${s.done}/${s.total}`);
        const rightText = stale
          ? L('等待同步', 'Syncing')
          : s.done === s.total
            ? L('画面解码中…', 'Decoding…')
            : s.sec_per_step
              ? L('剩余' + fmtEta((s.total - s.done) * s.sec_per_step), fmtEta((s.total - s.done) * s.sec_per_step) + ' left')
              : L('测速中…', 'Estimating…');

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
        box.append(tx('p', L(`另有 ${samples.length - 2} 个镜头正在并行加速`, `${samples.length - 2} more shots rendering in parallel`), 'statusLine'));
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
      box.append(tx('p', L('任务回报中断，正在检查 GPU；确认失联后自动重新调度', 'Worker heartbeat delayed, verifying GPU and rescheduling if lost'), 'statusLine statusWarn'));
    }
    return box;
  }

  if (j.state === 'done' && !j.media_ready) {
    const box = tx('div', '', 'jobLive');
    box.append(tx('p', L('作品已生成，正在回传同步…', 'Rendered, uploading media…'), 'statusLine'));
    return box;
  }

  if (j.state === 'failed' && j.message) {
    const box = tx('div', '', 'jobLive');
    box.append(tx('p', cleanUserStatus(j.message) || L('生成未完成，请重试。', 'Generation failed, please retry.'), 'statusLine statusErr'));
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
    if (f === 'active') btn.textContent = activeCount ? L(`进行中 ${activeCount}`, `Active ${activeCount}`) : L('进行中', 'Active');
    else if (f === 'done') btn.textContent = doneCount ? L(`已完成 ${doneCount}`, `Done ${doneCount}`) : L('已完成', 'Done');
    else btn.textContent = totalCount ? L(`全部 ${totalCount}`, `All ${totalCount}`) : L('全部', 'All');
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
    tPrev.setAttribute('aria-label', L('上一页', 'Previous page'));
    tPrev.onclick = () => goToPage(page - 1);
    const tText = tx('span', L(`${page} / ${totalPages} 页`, `${page} / ${totalPages}`));
    const tNext = tx('button', '›', 'topPageBtn');
    tNext.type = 'button';
    tNext.disabled = page >= totalPages;
    tNext.setAttribute('aria-label', L('下一页', 'Next page'));
    tNext.onclick = () => goToPage(page + 1);
    topPager.append(tPrev, tText, tNext);
  }

  const isImg = workKind === 'image';
  const unit = isImg ? L('张图片', totalItems === 1 ? 'image' : 'images') : L('个视频', totalItems === 1 ? 'video' : 'videos');
  const shortUnit = isImg ? '张' : '个';
  if (isMobileViewport()) {
    info.textContent = L(`第 ${page}/${totalPages} 页 · 共 ${totalItems} ${shortUnit}`, `Page ${page}/${totalPages} · ${totalItems} total`);
  } else if (totalPages > 1) {
    info.textContent = L(
      `第 ${page} / ${totalPages} 页 · 显示 ${startIdx + 1}–${startIdx + shownCount}（共 ${totalItems} ${unit}）`,
      `Page ${page} / ${totalPages} · Showing ${startIdx + 1}–${startIdx + shownCount} of ${totalItems} ${unit}`
    );
  } else {
    info.textContent = L(`共 ${totalItems} ${unit} · 第 1 / 1 页`, `${totalItems} ${unit} · Page 1 / 1`);
  }

  controls.replaceChildren();
  const prev = tx('button', L('上一页', 'Prev'), 'pageBtn');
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
      b.setAttribute('aria-label', L(`第 ${item} 页`, `Page ${item}`));
      if (item === page) b.setAttribute('aria-current', 'page');
      else b.onclick = () => goToPage(item);
      controls.append(b);
    }
  }

  const next = tx('button', L('下一页', 'Next'), 'pageBtn');
  next.type = 'button';
  next.disabled = page >= totalPages;
  next.onclick = () => goToPage(page + 1);
  controls.append(next);
}

function emptyLibraryText(isImage, curFilter) {
  if (curFilter === 'active') return L('暂无进行中任务', 'No active jobs');
  if (curFilter === 'done') return isImage ? L('暂无已完成图片', 'No completed images') : L('暂无已完成视频', 'No completed videos');
  return isImage ? L('暂无图片', 'No images yet') : L('暂无视频', 'No videos yet');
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
      engine: 'auto',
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
    showJobsMsg(L('已用相同创意重新发起任务，正在生成全新提示词…', 'Rerunning with the same brief and a fresh prompt…'), 5000);
    watchJob(r.job, true);
    await refresh();
    const newEl = document.querySelector(`[data-job-id="${r.job.id}"]`);
    if (newEl) newEl.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  } catch (e) {
    showJobsMsg(formatUserError(e, '重新生成失败，请重试。', 'Retry failed. Please try again.'), 5500);
  } finally {
    rerunningJobs.delete(j.id);
    renderJobs();
  }
}

function fillComposerFromJob(j) {
  const isImage = jobKind(j) === 'image';
  const brief = j.brief || j.prompt || '';
  setStudioMode('direct');
  if ($('prompt').value.trim() && $('prompt').value !== brief && !confirm(L('要用这条任务的提示词替换当前输入框内容吗？', 'Replace current input with this job prompt?'))) return;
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
  showFormMsg(L('已填入创意，可修改后直接重新生成。', 'Brief loaded into composer. Edit and regenerate anytime.'), 4000);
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
  const pill = tx('span', j.recovering ? L('自动恢复', 'Recovering') : stateLabel(j.state), 'pill');
  pill.dataset.state = j.recovering ? 'queued' : j.state;
  head.append(pill, tx('span', detailDate(j.created), 'jobTime'));
  card.append(head);

  const metaRow = tx('div', '', 'jobMetaRow');
  if (!isImage && j.parent) metaRow.append(tx('span', L('续拍', 'Sequel'), 'seqBadge'));
  const specs = tx('span', '', 'specGroup');
  const modelRaw = isImage
    ? (j.renderer === 'flow' ? j.gpu : '')
    : (j.renderer === 'flow'
        ? (j.gpu || flowInfo?.video || '')
        : (j.quality === 'hd_fast' ? 'H3 · 768p' : j.quality === 'fast' ? 'H3 · 448p' : j.quality === 'hd' ? 'H3 · 768p' : 'H3'));
  const specItems = isImage
    ? [aspectLabel(inferAspectFromJob(j))]
    : [
        L((j.total_seconds || j.seconds) + ' 秒', (j.total_seconds || j.seconds) + 's'),
        j.shots?.length ? L(j.shots.length + ' 镜', j.shots.length + (j.shots.length === 1 ? ' shot' : ' shots')) : '',
        j.precision === 'bf16' ? 'BF16' : ''
      ].filter(Boolean);
  for (const item of specItems) specs.append(tx('span', item, 'spec'));
  const modelChip = modelBadgeEl(modelRaw, 'spec');
  if (modelChip) specs.append(modelChip);
  metaRow.append(specs);
  card.append(metaRow);

  const fullTitle = j.brief || j.prompt || L('未命名创意', 'Untitled Brief');
  const promptEl = tx('p', fullTitle, 'jobPrompt' + (openPromptJobs.has(j.id) ? ' isOpen' : ''));
  promptEl.title = L('点击展开或收起完整提示词', 'Click to expand or collapse full prompt');
  promptEl.onclick = () => {
    if (openPromptJobs.has(j.id)) openPromptJobs.delete(j.id);
    else openPromptJobs.add(j.id);
    promptEl.classList.toggle('isOpen');
  };
  card.append(promptEl);

  const segs = (j.shots || []).map(x => x.seconds).filter(n => n > 0);
  if (j.renderer === 'flow' && flowInfo?.online && !j.gpu?.startsWith('Gemini API') && !isImage && j.credits > 0 && (j.state === 'queued' || j.state === 'running')) {
    const n10 = segs.filter(n => n <= 10).length;
    card.append(tx('p', L(
      `预计消耗约 ${j.credits} 积分 · ${segs.length} 段（${[n10 ? n10 + '×10 秒' : '', segs.length - n10 ? segs.length - n10 + '×15 秒' : ''].filter(Boolean).join(' + ')}）`,
      `Est. ~${j.credits} credits · ${segs.length} ${segs.length === 1 ? 'clip' : 'clips'} (${[n10 ? n10 + '×10s' : '', segs.length - n10 ? segs.length - n10 + '×15s' : ''].filter(Boolean).join(' + ')})`
    ), 'statusLine'));
  }
  if (j.frame || j.refs) {
    card.append(tx('p', isImage
      ? L(`图生图 · ${j.refs} 张参考图`, `Image-to-Image · ${j.refs} refs`)
      : (j.frame ? L('图生视频 · 首帧图', 'Image-to-Video · First frame') : L(`参考图生视频 · ${j.refs} 张参考图`, `Ref-to-Video · ${j.refs} refs`)), 'statusLine'));
  }
  for (const rawLine of String(j.note || '').split('\n').filter(Boolean)) {
    if (j.state !== 'failed' && (/^Flow\s*(?:正忙|不可用|未登录|未启用|未响应)/i.test(rawLine) || /并行走.*API/i.test(rawLine))) continue;
    const line = cleanUserStatus(rawLine, { forNote: true });
    if (!line) continue;
    card.append(tx('p', line, 'statusLine' + (/回退|切换|改用|跳变|未能|审核|繁忙|失败|switch|fallback|jump|blocked|busy|failed|policy/i.test(line) ? ' statusWarn' : '')));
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
      const pb = isImage
        ? tx('button', L('查看', 'View'), 'actBtn actPrimary')
        : iconBtn('play', L('播放', 'Play'), 'actBtn actPrimary', 12);
      pb.type = 'button';
      pb.onclick = () => openPreview(j);
      if (!isImage) bindHoverWarm(pb, j);
      actions.append(pb);
    }

    const busy = rerunningJobs.has(j.id);
    const rb = tx('button', busy ? L('提交中…', 'Sending…') : L('重试', 'Retry'), 'actBtn');
    rb.type = 'button';
    rb.disabled = busy;
    rb.title = L('使用相同创意，重新生成全新提示词再跑一遍', 'Rerun the same brief with a newly generated prompt');
    rb.onclick = () => rerunJob(j);
    actions.append(rb);

    if (isImage && j.media_ready) {
      const useRef = tx('button', L('设为参考', 'Use as Ref'), 'actBtn');
      useRef.type = 'button';
      useRef.title = L('加入当前主题素材图，用于发散创意、图生图或图生视频', 'Add to current project references');
      useRef.onclick = () => addRefFromJob(j);
      actions.append(useRef);

      if ((currentTopic().directions || []).length) {
        const pinBtn = tx('button', L('挂入方向', 'Attach'), 'actBtn');
        pinBtn.type = 'button';
        pinBtn.title = L('把这张图挂进当前创意方向卡里', 'Attach this frame to the active creative angle');
        pinBtn.onclick = () => attachImageJobToDirection(j);
        actions.append(pinBtn);
      }
    }

    if (!isImage && j.media_ready) {
      const seq = tx('button', L('续拍', 'Extend'), 'actBtn');
      seq.type = 'button';
      seq.onclick = () => {
        setStudioMode('direct');
        if ($('prompt').value.trim() && $('prompt').value !== j.brief && !confirm(L('当前输入框已有内容，要清空并从这条成片结尾续拍吗？', 'Clear current input and continue from the end of this video?'))) return;
        creationKind = 'video';
        setWorkKind('video', true);
        paintMode();
        parentId = j.id;
        $('prompt').value = '';
        paintReply();
        changed();
        showFormMsg(L('写下接下来发生什么，所选时长为新增片段长度。', 'Describe what happens next. Selected duration sets the new segment length.'));
        $('prompt').scrollIntoView({ behavior: 'smooth', block: 'center' });
        $('prompt').focus();
      };
      actions.append(seq);
    }
  }

  if (failed) {
    const busy = rerunningJobs.has(j.id);
    const rb = tx('button', busy ? L('提交中…', 'Sending…') : L('重试', 'Retry'), 'actBtn');
    rb.type = 'button';
    rb.disabled = busy;
    rb.onclick = () => rerunJob(j);
    actions.append(rb);

    const retry = tx('button', L('修改创意', 'Edit Brief'), 'actBtn');
    retry.type = 'button';
    retry.onclick = () => fillComposerFromJob(j);
    actions.append(retry);
  }

  if (j.shots?.length) {
    const btnText = isImage
      ? (expanded ? L('收起', 'Hide') : L('描述', 'Prompt'))
      : (expanded ? L('收起', 'Hide') : L(`分镜(${j.shots.length})`, `Shots (${j.shots.length})`));
    const sb = tx('button', btnText, 'actBtn');
    sb.type = 'button';
    sb.onclick = () => {
      if (openShotJobs.has(j.id)) openShotJobs.delete(j.id);
      else openShotJobs.add(j.id);
      renderJobs();
    };
    actions.append(sb);

    const toTopic = tx('button', L('发散', 'Pitch'), 'actBtn');
    toTopic.type = 'button';
    toTopic.onclick = () => startTopicFromJob(j);
    actions.append(toTopic);
  }

  if (j.state === 'queued') {
    const cancelBtn = tx('button', L('取消排队', 'Cancel'), 'actBtn');
    cancelBtn.type = 'button';
    cancelBtn.onclick = async () => {
      try {
        const tok = j.watch_token || jobToken(j.id);
        await api('cancel', { id: j.id, ...(tok ? { watch_token: tok } : {}) });
        await refresh();
      } catch (e) {
        showJobsMsg(formatUserError(e, '取消任务失败，请重试。', 'Could not cancel task. Please retry.'));
      }
    };
    actions.append(cancelBtn);
  }

  const tok = j.watch_token || jobToken(j.id);
  if (tok) {
    const lk = copiedJobId === j.id
      ? iconBtn('check', L('已复制', 'Copied'), 'actBtn actSubtle', 13)
      : tx('button', L('分享', 'Share'), 'actBtn actSubtle');
    lk.type = 'button';
    lk.onclick = async () => {
      const url = location.origin + location.pathname + '#job=' + j.id + '.' + tok;
      try {
        await navigator.clipboard.writeText(url);
        copiedJobId = j.id;
        setIconLabel(lk, 'check', L('已复制', 'Copied'), 13);
        setTimeout(() => {
          if (copiedJobId === j.id) copiedJobId = '';
          lk.textContent = L('分享', 'Share');
        }, 1600);
      } catch {
        showJobsMsg(L('分享链接：', 'Share link: ') + url, 8000);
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
  const sumLeft = tx('span', L(`未完成 / 失败记录 (${failedList.length})`, `Incomplete / Failed (${failedList.length})`));
  const sumRight = tx('span', '', 'foldToggleText');
  const paintFoldLabel = () => {
    sumRight.replaceChildren(
      document.createTextNode(details.open ? L('收起', 'Hide') : L('展开', 'Show')),
      svgIcon('chevronDown', 13, 'foldChevron')
    );
  };
  paintFoldLabel();
  summary.append(sumLeft, sumRight);
  details.append(summary);

  const kindSnapshot = workKind;
  details.ontoggle = () => {
    if (details.open) openFailedSections.add(kindSnapshot);
    else openFailedSections.delete(kindSnapshot);
    paintFoldLabel();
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
      setDraftStatus(topicHasContent(cur) ? 'synced' : '');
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
      else renderShots(null);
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
    $('workerSeen').textContent = L('重连中…', 'Reconnecting…');
  }
}

// ---------- Event Listeners ----------
if ($('themeToggle')) {
  $('themeToggle').onclick = () => applyTheme(theme === 'light' ? 'dark' : 'light', true);
}
if ($('langToggle')) {
  $('langToggle').onclick = () => applyLang(lang === 'en' ? 'zh' : 'en', true);
}
if ($('historyToggle')) {
  $('historyToggle').onclick = () => {
    trayOpen = !trayOpen;
    renderTopicTray();
  };
}
if ($('closeTray')) {
  $('closeTray').onclick = () => {
    trayOpen = false;
    renderTopicTray();
  };
}
document.addEventListener('click', e => {
  if (!trayOpen) return;
  if (e.target.closest('#topicTray') || e.target.closest('#historyToggle')) return;
  trayOpen = false;
  renderTopicTray();
});
document.addEventListener('keydown', e => {
  if (e.key === 'Escape' && trayOpen && !$('preview')?.open) {
    trayOpen = false;
    renderTopicTray();
  }
});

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
    save('created');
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
    savePrefs({ refUse: el.value });
    paintMode();
  };
});

document.querySelectorAll('[name=creationKind]').forEach(el => {
  el.onchange = () => {
    creationKind = el.value;
    savePrefs({ kind: creationKind });
    if (creationKind === 'image') parentId = '';
    setWorkKind(creationKind, true);
    paintMode();
    paintReply();
    const planningOfKind = jobs.find(j => jobKind(j) === creationKind && j.state === 'planning') || null;
    if (!boardJob || jobKind(boardJob) !== creationKind || !isActiveState(boardJob.state)) {
      sessionBoardJobId = '';
      renderShots(planningOfKind);
    }
    renderJobs();
    changed();
  };
});

document.querySelectorAll('[name=imageAspect]').forEach(el => {
  el.onchange = () => {
    imageAspect = el.value;
    savePrefs({ aspect: imageAspect });
    updateAspectHint();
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
  if (boardJob && !isActiveState(boardJob.state)) {
    sessionBoardJobId = '';
    renderShots(null);
  }
  changed();
};

if ($('styleAnchorInput')) {
  $('styleAnchorInput').oninput = () => changed();
}

$('clearPrompt').onclick = () => {
  if (boardJob && !isActiveState(boardJob.state)) {
    sessionBoardJobId = '';
    renderShots(null);
  }
  clearComposer('cleared', true);
};

$('duration').oninput = () => {
  duration = snapDuration($('duration').value);
  savePrefs({ seconds: duration });
  durations();
  changed();
};

$('durationStops').onclick = e => {
  const b = e.target.closest('[data-sec]');
  if (!b) return;
  const next = snapDuration(b.dataset.sec);
  if (next === duration) return;
  duration = next;
  savePrefs({ seconds: duration });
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
  $('exploreMoreBtn').onclick = () => exploreDirections(null, L(
    '请跳出已有方向，换一批截然不同的创意视角与视觉手法。',
    'Break away from the existing angles and propose a fresh set of contrasting creative perspectives and visual approaches.'
  ));
}
if ($('exportPitchBtn')) $('exportPitchBtn').onclick = () => exportPitchHtml();
if ($('exportPitchBtn2')) $('exportPitchBtn2').onclick = () => exportPitchHtml();

$('submit').onclick = async () => {
  const b = $('submit');
  const topic = currentTopic();
  const rawPrompt = $('prompt').value.trim();
  if (!rawPrompt) {
    showFormMsg(L('先写下一段画面创意或需求。', 'Enter a visual description or brief first.'));
    $('prompt').focus();
    return;
  }
  const prompt = (studioMode === 'direct' ? rawPrompt : combineWithStyle(topic.styleAnchor, rawPrompt)).slice(0, 8000);
  const topicRefs = topic.refs || [];
  const allowRefs = !parentId;
  const maxRefN = creationKind === 'image' ? 4 : (flowInfo?.online ? 7 : 6);
  const refPayload = (!allowRefs || !topicRefs.length)
    ? {}
    : (creationKind === 'video' && refUse() === 'frame')
      ? { frame: topicRefs[0].id }
      : { refs: topicRefs.slice(0, maxRefN).map(r => r.id) };

  b.disabled = true;
  b.dataset.busy = '1';
  b.textContent = L('正在提交…', 'Submitting…');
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
    $('prompt').value = '';
    topic.directPrompt = '';
    paintReply();
    syncComposerMeta();
    save('local');

    setWorkKind(jobKind(r.job), true);
    if (filters[workKind] === 'done') filters[workKind] = 'all';
    pages[workKind] = 1;
    boardManual = null;
    showFormMsg(L('已提交生成。', 'Submitted for generation.'), 3500);
    watchJob(r.job, true);
    await refresh();
  } catch (e) {
    showFormMsg(formatUserError(e, '提交失败，请重试。', 'Submission failed. Please retry.'), 5500);
  } finally {
    b.disabled = false;
    delete b.dataset.busy;
    b.textContent = creationKind === 'image' ? L('生成图片', 'Generate Image') : L('生成视频', 'Generate Video');
  }
};

// ---------- Boot & polling ----------
async function boot() {
  applyTheme(theme, false);
  applyStaticI18n();
  const prefs = readPrefs();
  creationKind = prefs.kind;
  imageAspect = prefs.aspect;
  duration = prefs.seconds;
  for (const el of document.querySelectorAll('[name=refUse]')) el.checked = el.value === prefs.refUse;
  durations();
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
      const msg = L('此浏览器已连接到你的工作台。', 'This browser is now connected to your studio.');
      $('activationMsg').textContent = msg;
      setTimeout(() => {
        if ($('activationMsg').textContent === msg) $('activationMsg').textContent = '';
      }, 4500);
    } catch (e) {
      $('activationMsg').textContent = formatUserError(e, '连接失败，请重试。', 'Connection failed. Please retry.');
    }
  }
  if (shared) {
    const [jid, jtok] = shared.split('.');
    if (/^[a-f0-9]{32}$/.test(jid || '') && /^[a-f0-9]{32}$/.test(jtok || '')) {
      rememberJobs([{ id: jid, watch_token: jtok }]);
      focusJobId = jid;
      const msg = L('已打开分享作品，正在同步进度…', 'Shared work opened, syncing status…');
      $('activationMsg').textContent = msg;
      setTimeout(() => {
        if ($('activationMsg').textContent === msg) $('activationMsg').textContent = '';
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
const IMAGE_CACHE_MAX_BYTES = 4 * 1024 * 1024;
const PreviewCache = (() => {
  const NAME = 'yingshi-preview-v2';
  const MAX_DISK = 48;
  const MAX_MEM = 24;
  const mem = new Map();
  function keyFor(j, kind = 'video') {
    const path = kind === 'image'
      ? 'api/thumb/' + encodeURIComponent(j.id) + '?size=lg&v=' + encodeURIComponent(j.media_ver || 'v2')
      : 'api/preview/' + encodeURIComponent(j.id) + '?v=' + encodeURIComponent(j.media_ver || 'v2');
    return new URL(path, location.href).href;
  }
  function touchMem(k, blob) {
    mem.delete(k);
    mem.set(k, blob);
    while (mem.size > MAX_MEM) mem.delete(mem.keys().next().value);
  }
  async function get(j, kind = 'video') {
    const k = keyFor(j, kind);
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
  async function put(j, blob, kind = 'video') {
    const limit = kind === 'image' ? IMAGE_CACHE_MAX_BYTES : PREVIEW_CACHE_MAX_BYTES;
    if (!blob || blob.size <= 0 || blob.size > limit) return;
    const k = keyFor(j, kind);
    touchMem(k, blob);
    if (typeof caches === 'undefined') return;
    try {
      const box = await caches.open(NAME);
      const ctype = blob.type || (kind === 'image' ? 'image/jpeg' : 'video/mp4');
      await box.put(k, new Response(blob, { headers: { 'Content-Type': ctype } }));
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
      ? (readyMsg || L('点画面即可播放', 'Tap video to play'))
      : L('播放失败，请重试', 'Playback failed, please retry');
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
      if (active && res.ok) $('previewStatus').textContent += L(' 检测结果已送达。', ' Diagnostics delivered.');
    } catch {
      if (active) $('previewStatus').textContent += L(' 检测结果发送失败。', ' Diagnostics failed.');
    }
  }, 10000);
  return () => {
    active = false;
    clearTimeout(timer);
    clearTimeout(probeTimer);
    controller.abort();
  };
}

function syncPreviewChrome(j) {
  const image = j.kind === 'image';
  $('previewHeading').textContent = image ? L('图片', 'Image') : L('视频', 'Video');
  $('downloadFilm').download = mediaDownloadName(j);
  $('downloadFilm').textContent = image ? L('下载原图', 'Download') : L('下载高清', 'Download HD');
  const saveBtn = $('saveToPhotos');
  if (saveBtn && !saveBtn.disabled) saveBtn.textContent = L('存相册', 'Save to Photos');
  if (!$('retryPreview').hidden) $('retryPreview').textContent = L('重试', 'Retry');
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
  $('retryPreview').textContent = L('重试', 'Retry');

  const rawUrl = mediaUrl(j);
  const canSave = canShareMediaFile(image);
  const saveBtn = $('saveToPhotos');
  if (saveBtn) {
    saveBtn.hidden = !canSave;
    saveBtn.disabled = false;
    saveBtn.textContent = L('存相册', 'Save to Photos');
    saveBtn.onclick = canSave ? () => saveMediaToPhotos(j, saveBtn, m => { $('previewStatus').textContent = m; }) : null;
  }
  $('downloadFilm').hidden = canSave;
  $('downloadFilm').href = rawUrl + (rawUrl.includes('?') ? '&' : '?') + 'download=1';
  $('downloadFilm').download = mediaDownloadName(j);
  $('previewHeading').textContent = image ? L('图片', 'Image') : L('视频', 'Video');
  $('downloadFilm').textContent = image ? L('下载原图', 'Download') : L('下载高清', 'Download HD');

  if (image) {
    const img = document.createElement('img');
    const lightUrl = thumbUrl(j, 'lg');
    img.alt = j.brief || L('生成图片', 'Generated image');
    $('previewStatus').textContent = L('加载中…', 'Loading…');
    img.onload = () => {
      if (gen !== previewLoadGen) return;
      $('previewStatus').textContent = '';
      $('retryPreview').hidden = true;
    };
    img.onerror = () => {
      if (gen !== previewLoadGen) return;
      if (!img.dataset.fb) {
        img.dataset.fb = '1';
        img.src = rawUrl;
        return;
      }
      $('previewStatus').textContent = L('加载中断，请重试', 'Load interrupted, please retry');
      $('retryPreview').hidden = false;
      $('retryPreview').textContent = L('重试', 'Retry');
    };
    frame.replaceChildren(img);
    (async () => {
      if (!forceReload) {
        const cached = await PreviewCache.get(j, 'image');
        if (gen !== previewLoadGen || previewJob !== j.id) return;
        if (cached) {
          const blobUrl = URL.createObjectURL(cached);
          previewBlobUrl = blobUrl;
          img.src = blobUrl;
          return;
        }
      }
      const ctrl = new AbortController();
      previewAbort = ctrl;
      try {
        const res = await fetch(lightUrl + (forceReload ? '&r=' + Date.now() : ''), { credentials: 'same-origin', signal: ctrl.signal });
        if (!res.ok) throw new Error('HTTP ' + res.status);
        const blob = await res.blob();
        if (gen !== previewLoadGen || previewJob !== j.id) return;
        if (blob.size > 0) {
          PreviewCache.put(j, blob, 'image');
          const blobUrl = URL.createObjectURL(blob);
          previewBlobUrl = blobUrl;
          img.src = blobUrl;
          return;
        }
      } catch {
        if (gen !== previewLoadGen || previewJob !== j.id) return;
      }
      img.src = lightUrl + (forceReload ? '&r=' + Date.now() : '');
    })();
    return;
  }

  const readyText = canSave ? L('点「存相册」后选「保存视频」', 'Tap "Save to Photos", then "Save Video"') : '';
  $('previewStatus').textContent = state === 'ready'
    ? L('加载中…', 'Loading…')
    : state === 'failed'
      ? L('暂无法播放，可直接保存原片', 'Preview unavailable, download HD directly')
      : L('处理中，稍等几秒', 'Preparing preview, just a few seconds');

  if (state !== 'ready') return;

  const loadBox = tx('div', '', 'previewLoadBox');
  const posterImg = document.createElement('img');
  posterImg.className = 'previewPosterBg';
  posterImg.src = thumbUrl(j, 'sm');
  posterImg.alt = '';
  posterImg.onerror = () => posterImg.remove();
  const overlay = tx('div', '', 'previewLoadOverlay');
  const titleEl = tx('strong', L('视频加载中…', 'Loading video…'));
  const track = tx('div', '', 'previewProgTrack');
  const fill = tx('div', '', 'previewProgFill');
  track.append(fill);
  const subEl = tx('span', '');
  overlay.append(titleEl, track, subEl);
  const stripWrap = tx('div', '', 'previewStripWrap');
  stripWrap.hidden = true;
  const stripImg = document.createElement('img');
  stripImg.className = 'previewStripImg';
  stripImg.alt = L('画面预览', 'Frame preview');
  stripImg.onload = () => {
    if (gen === previewLoadGen) stripWrap.hidden = false;
  };
  stripImg.onerror = () => stripWrap.remove();
  stripWrap.append(stripImg, tx('span', L('缓冲中…', 'Buffering…'), 'previewStripCap'));
  loadBox.append(posterImg, overlay, stripWrap);
  frame.replaceChildren(loadBox);

  const attachVideo = (srcUrl, _sizeText = '', _fromCache = false, streaming = false) => {
    if (gen !== previewLoadGen || previewJob !== j.id) return;
    const v = document.createElement('video');
    v.src = srcUrl;
    v.poster = thumbUrl(j, 'sm');
    v.controls = true;
    v.playsInline = true;
    v.preload = 'auto';
    v.setAttribute('aria-label', j.brief || L('成片预览', 'Video preview'));
    if (streaming) {
      v.onwaiting = () => {
        if (gen === previewLoadGen) $('previewStatus').textContent = L('缓冲中…', 'Buffering…');
      };
    }
    v.onplaying = () => {
      if (gen !== previewLoadGen) return;
      delete v.dataset.playError;
      $('previewStatus').textContent = readyText;
      $('retryPreview').hidden = true;
    };
    v.onerror = () => {
      if (gen !== previewLoadGen) return;
      $('previewStatus').textContent = L('播放中断，请重试', 'Playback interrupted, please retry');
      $('retryPreview').textContent = L('重试', 'Retry');
      $('retryPreview').hidden = false;
    };
    frame.replaceChildren(v);
    stopPlaybackCheck = checkPlayback(v, j);
    $('previewStatus').textContent = readyText;
    playPreview(v, L('点画面即可播放', 'Tap video to play'));
  };

  (async () => {
    if (!forceReload) {
      let cached = await PreviewCache.get(j);
      if (gen !== previewLoadGen || previewJob !== j.id) return;
      if (!cached && warmingPreviews.has(j.id)) {
        stripImg.src = stripUrl(j);
        await warmingPreviews.get(j.id);
        if (gen !== previewLoadGen || previewJob !== j.id) return;
        cached = await PreviewCache.get(j);
      }
      if (cached) {
        const blobUrl = URL.createObjectURL(cached);
        previewBlobUrl = blobUrl;
        attachVideo(blobUrl, '', true);
        return;
      }
    }
    if (gen !== previewLoadGen || previewJob !== j.id) return;
    if (!stripImg.src) stripImg.src = stripUrl(j);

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
      while (true) {
        const { value, done } = await reader.read();
        if (gen !== previewLoadGen) return;
        if (done) break;
        chunks.push(value);
        received += value.byteLength;
        lastByteAt = Date.now();
        const pct = total > 0 ? Math.min(99, Math.round((received / total) * 100)) : 50;
        fill.style.width = Math.max(8, pct) + '%';
        subEl.textContent = total > 0 ? `${pct}%` : '';
        $('previewStatus').textContent = total > 0 ? L(`加载中 ${pct}%`, `Loading ${pct}%`) : L('加载中…', 'Loading…');
      }
      clearInterval(stallGuard);
      if (gen !== previewLoadGen) return;
      fill.style.width = '100%';
      const blob = new Blob(chunks, { type: 'video/mp4' });
      PreviewCache.put(j, blob);
      const blobUrl = URL.createObjectURL(blob);
      previewBlobUrl = blobUrl;
      attachVideo(blobUrl, '', false);
    } catch {
      clearInterval(stallGuard);
      if (gen !== previewLoadGen || previewJob !== j.id) return;
      titleEl.textContent = L('加载中断', 'Load interrupted');
      subEl.textContent = L('请点击下方重试', 'Tap retry below');
      fill.style.width = '0%';
      $('previewStatus').textContent = L('加载中断，请重试', 'Load interrupted, please retry');
      $('retryPreview').textContent = L('重试', 'Retry');
      $('retryPreview').hidden = false;
    }
  })();
}

function openPreview(j) {
  if (!j.media_ready || !j.id) return;
  previewJob = j.id;
  delete $('frame').dataset.preview;
  const dlg = $('preview');
  dlg.showModal();
  if (document.activeElement === $('closePreview')) $('closePreview').blur();
  dlg.focus({ preventScroll: true });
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
$('preview').addEventListener('click', e => {
  const dlg = $('preview');
  if (e.target !== dlg) return;
  const r = dlg.getBoundingClientRect();
  const inside = e.clientX >= r.left && e.clientX <= r.right && e.clientY >= r.top && e.clientY <= r.bottom;
  if (!inside) dlg.close();
});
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
    ? L('续拍 · ', 'Sequel · ') + ((j?.brief || j?.prompt || L('原片', 'Original')).slice(0, 36))
    : '';
  if (showReply) $('prompt').placeholder = L('写接下来发生什么…', 'Describe what happens next…');
  syncComposerMeta();
}

$('newIdea').onclick = () => {
  parentId = '';
  paintReply();
  changed();
};

(() => {
  const logo = document.querySelector('.brandLogoWrap');
  if (!logo) return;
  let taps = [];
  logo.addEventListener('click', () => {
    const now = Date.now();
    taps = taps.filter(t => now - t < 1200);
    taps.push(now);
    if (taps.length >= 3) {
      taps = [];
      location.href = location.pathname.replace(/\/(?:index\.html)?$/, '') + '/admin';
    }
  });
})();

/* Tactile spring sliding pill thumbs for segmented controls (CSS-var driven, zero DOM mutation) */
(() => {
  const TRACKS = ['#studioModeSwitch', '#kindSeg', '#refUse', '#imageCanvas', '#durationStops', '#workSwitch', '#tabs'];
  const WRAPPERS = ['#desk', '#imageCanvasWrap', '#videoDuration', '#workLibrary'];
  const getActive = el =>
    el.querySelector('[aria-selected="true"], [aria-pressed="true"]') ||
    el.querySelector('label:has(:checked)');

  function syncTrack(el, instant) {
    if (!el || el.hidden || !el.offsetWidth) {
      if (el) el._thumbVisible = false;
      return;
    }
    const active = getActive(el);
    if (!active || !active.offsetWidth) {
      el.style.setProperty('--thumb-o', '0');
      el._thumbVisible = false;
      return;
    }
    const justRevealed = !el._thumbVisible || !el.classList.contains('hasSlideThumb');
    const shouldSnap = Boolean(instant || justRevealed);
    el._thumbVisible = true;
    el._thumbW = el.clientWidth;
    if (shouldSnap) el.classList.add('isThumbInstant');
    el.style.setProperty('--thumb-x', `${active.offsetLeft}px`);
    el.style.setProperty('--thumb-w', `${active.offsetWidth}px`);
    el.style.setProperty('--thumb-o', '1');
    el.classList.add('hasSlideThumb');
    if (shouldSnap) {
      el.getBoundingClientRect();
      el.classList.remove('isThumbInstant');
    }
  }

  let rafId = 0;
  let pendingInstant = false;
  function syncAll(instant = false) {
    if (instant) pendingInstant = true;
    if (rafId) return;
    rafId = requestAnimationFrame(() => {
      const snap = pendingInstant;
      rafId = 0;
      pendingInstant = false;
      for (const sel of TRACKS) syncTrack(document.querySelector(sel), snap);
    });
  }

  const ro = typeof ResizeObserver === 'function' ? new ResizeObserver(entries => {
    for (const entry of entries) {
      const el = entry.target;
      const w = el.clientWidth;
      if (!w) { el._thumbVisible = false; continue; }
      if (!el._thumbVisible || el._thumbW !== w) syncTrack(el, true);
    }
  }) : null;

  const mo = new MutationObserver(() => syncAll(false));
  for (const sel of TRACKS) {
    const el = document.querySelector(sel);
    if (!el) continue;
    if (ro) ro.observe(el);
    mo.observe(el, { attributes: true, subtree: true, attributeFilter: ['aria-selected', 'aria-pressed', 'hidden'] });
    el.addEventListener('change', () => syncTrack(el, false));
    el.addEventListener('click', () => requestAnimationFrame(() => syncTrack(el, false)));
  }
  for (const sel of WRAPPERS) {
    const wrap = document.querySelector(sel);
    if (wrap) mo.observe(wrap, { attributes: true, attributeFilter: ['hidden', 'data-mode', 'data-kind'] });
  }
  if (document.fonts && document.fonts.ready) document.fonts.ready.then(() => syncAll(true));
  window.addEventListener('resize', () => syncAll(true), { passive: true });
  syncAll(true);
})();
