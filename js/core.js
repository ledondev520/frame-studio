'use strict';

const $ = id => document.getElementById(id);
const tx = (tag, text, cls) => {
  const n = document.createElement(tag);
  if (text !== undefined && text !== null) n.textContent = text;
  if (cls) n.className = cls;
  return n;
};

// Uniform 1.5px stroke icon set (24x24 viewBox)
const ICON_PATHS = {
  x: '<g fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"><path d="M18 6L6 18"/><path d="M6 6L18 18"/></g>',
  plus: '<g fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"><path d="M5 12H19"/><path d="M12 5V19"/></g>',
  play: '<path fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5" d="M6 5.5V18.5C6 19.8 7.4 20.6 8.5 19.9L19.1 13.4C20.2 12.8 20.2 11.2 19.1 10.6L8.5 4.1C7.4 3.4 6 4.2 6 5.5Z"/>',
  sparkles: '<g fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"><path d="M9.5 3.5L11 8L15.5 9.5L11 11L9.5 15.5L8 11L3.5 9.5L8 8L9.5 3.5Z"/><path d="M17.5 13.5L18.4 16.1L21 17L18.4 17.9L17.5 20.5L16.6 17.9L14 17L16.6 16.1L17.5 13.5Z"/></g>',
  star: '<path fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5" d="M12 3.2L14.7 8.7L20.8 9.6L16.4 13.9L17.4 20L12 17.1L6.6 20L7.6 13.9L3.2 9.6L9.3 8.7L12 3.2Z"/>',
  starFilled: '<path fill="currentColor" d="M12 3.2L14.7 8.7L20.8 9.6L16.4 13.9L17.4 20L12 17.1L6.6 20L7.6 13.9L3.2 9.6L9.3 8.7L12 3.2Z"/>',
  check: '<path fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5" d="M5 13L9.5 17.5L19 7.5"/>',
  chevronDown: '<path fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5" d="M6 9L12 15L18 9"/>',
  chevronUp: '<path fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5" d="M6 15L12 9L18 15"/>',
  chevronLeft: '<path fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5" d="M15 6L9 12L15 18"/>',
  chevronRight: '<path fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5" d="M9 6L15 12L9 18"/>',
  cornerDownRight: '<path fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5" d="M5 6V12C5 13.7 6.3 15 8 15H19M15 11L19 15L15 19"/>',
  folder: '<path fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5" d="M3.5 7A2 2 0 0 1 5.5 5H9.5L11.5 7.2H18.5A2 2 0 0 1 20.5 9.2V17A2 2 0 0 1 18.5 19H5.5A2 2 0 0 1 3.5 17V7Z"/>',
  refresh: '<path fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5" d="M19.5 11A7.5 7.5 0 0 0 6 6.5L3.5 9M3.5 4.5V9H8M4.5 13A7.5 7.5 0 0 0 18 17.5L20.5 15M20.5 19.5V15H16"/>',
  download: '<path fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5" d="M12 4V15M12 15L8 11M12 15L16 11M4.5 17V18.5A1.5 1.5 0 0 0 6 20H18A1.5 1.5 0 0 0 19.5 18.5V17"/>',
  sliders: '<path fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5" d="M4 6H12M16 6H20M12 6A2 2 0 1 0 16 6A2 2 0 0 0 12 6ZM4 12H7M11 12H20M7 12A2 2 0 1 0 11 12A2 2 0 0 0 7 12ZM4 18H14M18 18H20M14 18A2 2 0 1 0 18 18A2 2 0 0 0 14 18Z"/>',
  copy: '<g fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"><rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15H4A2 2 0 0 1 2 13V4A2 2 0 0 1 4 2H13A2 2 0 0 1 15 4V5"/></g>',
  more: '<g fill="currentColor"><circle cx="6" cy="12" r="1.5"/><circle cx="12" cy="12" r="1.5"/><circle cx="18" cy="12" r="1.5"/></g>',
  grid: '<g fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"><rect x="4" y="4" width="6.5" height="6.5" rx="1.5"/><rect x="13.5" y="4" width="6.5" height="6.5" rx="1.5"/><rect x="4" y="13.5" width="6.5" height="6.5" rx="1.5"/><rect x="13.5" y="13.5" width="6.5" height="6.5" rx="1.5"/></g>',
  list: '<g fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"><path d="M4 7H20"/><path d="M4 12H20"/><path d="M4 17H14"/></g>',
  trash: '<g fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"><path d="M4 7H20"/><path d="M9 7V5A1 1 0 0 1 10 4H14A1 1 0 0 1 15 5V7"/><path d="M6 7L7 19A1.5 1.5 0 0 0 8.5 20H15.5A1.5 1.5 0 0 0 17 19L18 7"/></g>',
  share: '<g fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"><path d="M12 4V14"/><path d="M8.5 7.5L12 4L15.5 7.5"/><path d="M5 13V18A2 2 0 0 0 7 20H17A2 2 0 0 0 19 18V13"/></g>',
  edit: '<path fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5" d="M4 20H8L18.5 9.5A2 2 0 0 0 15.7 6.7L5.2 17.2L4 20Z"/>',
  image: '<g fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"><rect x="4" y="5" width="16" height="14" rx="2"/><circle cx="9" cy="10" r="1.5"/><path d="M20 16L15 11L7 19"/></g>',
  film: '<g fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"><rect x="3.5" y="5" width="17" height="14" rx="2"/><path d="M7.5 5V19M16.5 5V19M3.5 9.5H7.5M3.5 14.5H7.5M16.5 9.5H20.5M16.5 14.5H20.5"/></g>',
  maximize: '<g fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"><path d="M15 4H20V9M20 4L14 10M9 20H4V15M4 20L10 14"/></g>',
  search: '<g fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"><circle cx="11" cy="11" r="6.5"/><path d="M16 16L20.5 20.5"/></g>',
  archive: '<g fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"><rect x="3.5" y="4.5" width="17" height="4" rx="1"/><path d="M5.5 8.5V18A1.5 1.5 0 0 0 7 19.5H17A1.5 1.5 0 0 0 18.5 18V8.5M10 12.5H14"/></g>',
  checkSquare: '<g fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"><rect x="4" y="4" width="16" height="16" rx="3.5"/><path d="M8.5 12.2L11 14.7L15.8 9.5"/></g>',
  alert: '<g fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"><path d="M12 4L21 19.5H3L12 4Z"/><path d="M12 10V13.8"/><circle cx="12" cy="16.8" r=".7" fill="currentColor" stroke="none"/></g>',
  clapper: '<g fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"><rect x="3.5" y="9" width="17" height="11" rx="2"/><path d="M3.5 9L20.5 5.5L19.8 3.2L3 6.7L3.5 9Z"/><path d="M8 5.7L10 7.7M13.5 4.5L15.5 6.5"/></g>',
  palette: '<g fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"><path d="M12 3.5A8.5 8.5 0 1 0 12 20.5C13.4 20.5 14 19.6 14 18.6C14 17.8 13.7 17.2 14.2 16.7C14.7 16.2 15.5 16.2 16.5 16.2H18A2.5 2.5 0 0 0 20.5 13.7C20.5 8 16.7 3.5 12 3.5Z"/><circle cx="8.2" cy="10" r=".8" fill="currentColor"/><circle cx="12" cy="7.8" r=".8" fill="currentColor"/><circle cx="15.8" cy="10" r=".8" fill="currentColor"/></g>',
  camera: '<g fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"><path d="M4 8.5A2 2 0 0 1 6 6.5H8.5L10 4.5H14L15.5 6.5H18A2 2 0 0 1 20 8.5V17.5A2 2 0 0 1 18 19.5H6A2 2 0 0 1 4 17.5V8.5Z"/><circle cx="12" cy="13" r="3.2"/></g>',
  sun: '<g fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"><circle cx="12" cy="12" r="4"/><path d="M12 3V5M12 19V21M3 12H5M19 12H21M5.6 5.6L7 7M17 17L18.4 18.4M18.4 5.6L17 7M7 17L5.6 18.4"/></g>',
  pulse: '<path fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5" d="M3 12H7L9.5 6L13.5 18L16.5 12H21"/>',
  layers: '<g fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"><path d="M12 4L3.5 8.5L12 13L20.5 8.5L12 4Z"/><path d="M3.5 12.5L12 17L20.5 12.5"/><path d="M3.5 16.5L12 21L20.5 16.5"/></g>',
  note: '<g fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"><path d="M4 6A2 2 0 0 1 6 4H18A2 2 0 0 1 20 6V15A2 2 0 0 1 18 17H9L5 20V17H6A2 2 0 0 1 4 15V6Z"/><path d="M8 9H16M8 12.5H13"/></g>',
  timeline: '<g fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"><rect x="3.5" y="5" width="7" height="4" rx="1"/><rect x="12.5" y="5" width="8" height="4" rx="1"/><rect x="6.5" y="11" width="11" height="4" rx="1"/><rect x="3.5" y="17" width="17" height="2.5" rx="1"/></g>',
  pause: '<g fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.7"><path d="M8.5 5.5V18.5"/><path d="M15.5 5.5V18.5"/></g>',
  mic: '<g fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.7"><rect x="9" y="3.5" width="6" height="10.5" rx="3"/><path d="M5.5 11.5A6.5 6.5 0 0 0 18.5 11.5"/><path d="M12 18V21M9 21H15"/></g>',
  micOff: '<g fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"><path d="M9 9.5V11A3 3 0 0 0 14.1 13.1"/><path d="M15 9.8V6.5A3 3 0 0 0 9.4 5"/><path d="M5.5 11.5A6.5 6.5 0 0 0 16.5 16.2"/><path d="M12 18V21M9 21H15M4 4L20 20"/></g>'
};

const MODEL_ICON_SVGS = {
  banana: '<path d="M17.5 4.5c.8 1 1.5 2.5 1.5 4.8 0 5.9-4.7 10.7-10.8 10.7-2.2 0-3.7-.6-4.2-1.4-.4-.7.1-1.6 1.2-1.8 4.9-.9 8.7-4.7 9.6-9.6.2-1.1 1-1.9 2.7-2.7Z"/><path d="M17.5 4.5 19 3"/>',
  sunburst: '<circle cx="12" cy="12" r="4"/><path d="M12 2.5v2.5M12 19v2.5M2.5 12H5M19 12h2.5M5.3 5.3l1.8 1.8M16.9 16.9l1.8 1.8M18.7 5.3l-1.8 1.8M7.1 16.9l-1.8 1.8"/>',
  flash: '<path d="M13 2.5 4.5 13.5H12l-1 8 8.5-11H12l1-8Z"/>',
  omni: '<path d="M12 3c.8 4.8 4.2 8.2 9 9-4.8.8-8.2 4.2-9 9-.8-4.8-4.2-8.2-9-9 4.8-.8 8.2-4.2 9-9Z"/>',
  h3: '<rect x="3" y="5" width="18" height="14" rx="2.5"/><path d="M7.5 5v14M16.5 5v14M3 9.5h4.5M3 14.5h4.5M16.5 9.5H21M16.5 14.5H21"/>'
};

const _modelSvgTplCache = new Map();
const _svgTplCache = new Map();

function modelSvgIcon(name, size = 13) {
  let tpl = _modelSvgTplCache.get(name);
  if (!tpl) {
    tpl = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    tpl.setAttribute('viewBox', '0 0 24 24');
    tpl.setAttribute('fill', 'none');
    tpl.setAttribute('stroke', 'currentColor');
    tpl.setAttribute('stroke-width', '1.75');
    tpl.setAttribute('stroke-linecap', 'round');
    tpl.setAttribute('stroke-linejoin', 'round');
    tpl.setAttribute('aria-hidden', 'true');
    tpl.setAttribute('class', 'modelIcon');
    tpl.innerHTML = MODEL_ICON_SVGS[name] || '';
    _modelSvgTplCache.set(name, tpl);
  }
  const s = tpl.cloneNode(true);
  s.setAttribute('width', String(size));
  s.setAttribute('height', String(size));
  return s;
}

function svgIcon(name, size = 14, cls = '') {
  let tpl = _svgTplCache.get(name);
  if (!tpl) {
    tpl = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    tpl.setAttribute('viewBox', '0 0 24 24');
    tpl.setAttribute('aria-hidden', 'true');
    tpl.innerHTML = ICON_PATHS[name] || '';
    _svgTplCache.set(name, tpl);
  }
  const s = tpl.cloneNode(true);
  s.setAttribute('width', String(size));
  s.setAttribute('height', String(size));
  s.setAttribute('class', cls ? 'uiIcon ' + cls : 'uiIcon');
  return s;
}

function lruSet(map, key, val, max = 200) {
  if (!map) return;
  if (map.has(key)) map.delete(key);
  map.set(key, val);
  while (map.size > max) map.delete(map.keys().next().value);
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
const VALID_ASPECTS = ['auto', 'landscape', 'portrait', 'square'];
let imageAspect = 'auto';
let includeVo = localRead('include-vo', '0') === '1';
let videoQuality = 'hd_fast';
let onlineModes = null;
let flowInfo = null;
let serverClockOffset = 0;
let lastStateEtag = '';
let previewJob = '';
let stopPlaybackCheck = () => {};
let copiedJobId = '';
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
const promptEnrichTasks = new Map();
let thoughtPumpTimer = null;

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
    aspect: VALID_ASPECTS.includes(p.aspect) ? p.aspect : 'auto',
    seconds: ALLOWED_SECONDS.includes(Number(p.seconds)) ? Number(p.seconds) : 15,
    refUse: p.refUse === 'frame' ? 'frame' : 'refs'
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
  btn.textContent = lang === 'en' ? '中' : 'EN';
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
  const bg = isLight ? '#f4f5ef' : '#111311';
  const snapSwitch = prev !== theme && persist;
  if (snapSwitch) document.documentElement.classList.add('isThemeSwitching');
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
  if (snapSwitch) {
    void document.documentElement.offsetHeight;
    requestAnimationFrame(() => requestAnimationFrame(() => document.documentElement.classList.remove('isThemeSwitching')));
  }
  if (persist) localWrite('theme', theme);
  if (!isLight) {
    for (const im of document.querySelectorAll('img.brandLogoNight[data-src]')) {
      if (!im.getAttribute('src')) im.src = im.dataset.src;
    }
  }
  updateThemeButton();
  updateHeroCopy(snapSwitch);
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
  setText('drawerBrandTitle', '飞幕', 'Frame');
  setAttr('githubLink', 'aria-label', '在 GitHub 给飞幕点 Star', 'Star Frame on GitHub');
  setAttr('githubLink', 'title', '在 GitHub 给飞幕点 Star', 'Star Frame on GitHub');
  setText('outlineHeading', '发散大纲', 'Outline');
  setAttr('historyToggle', 'aria-label', '展开项目与大纲抽屉', 'Open projects & outline drawer');
  setAttr('historyToggle', 'title', '项目与大纲', 'Projects & Outline');
  setAttr('topicTray', 'aria-label', '项目与发散大纲', 'Projects & Outline');
  setText('trayTitle', '项目', 'Projects');
  if ($('newTopicBtn')) $('newTopicBtn').replaceChildren(svgIcon('plus', 16));
  setAttr('newTopicBtn', 'aria-label', '新建项目', 'New project');
  setAttr('newTopicBtn', 'title', '新建项目', 'New project');
  setAttr('closeTray', 'aria-label', '关闭', 'Close');

  updateHeroCopy(false);

  setAttr('studioModeSwitch', 'aria-label', '工作模式', 'Workspace mode');
  setIconLabel($('pitchTabTitle'), 'sparkles', L('创意提案', 'Creative Pitch'), 14);
  setIconLabel($('directTabText'), 'play', L('直接生成', 'Direct Studio'), 13);

  setAttr('kindSeg', 'aria-label', '创作类型', 'Creation type');
  setSelText('#kindSeg input[value="video"] + span', '视频', 'Video');
  setSelText('#kindSeg input[value="image"] + span', '图片', 'Image');
  if ($('clearPrompt')) $('clearPrompt').replaceChildren(svgIcon('x', 13));
  setAttr('clearPrompt', 'aria-label', '清空', 'Clear');
  setAttr('clearPrompt', 'title', '清空', 'Clear');
  if ($('newIdea')) $('newIdea').replaceChildren(svgIcon('x', 14));
  setAttr('newIdea', 'aria-label', '取消续拍', 'Cancel sequel');
  setAttr('newIdea', 'title', '取消续拍', 'Cancel sequel');
  setAttr('prompt', 'aria-label', '主题、需求或画面描述', 'Topic, brief, or visual description');

  setIconLabel(document.querySelector('#refBox label.chipBtn'), 'plus', L('参考图', 'Reference'), 13);
  setAttr('refUse', 'aria-label', '参考图用途', 'Reference usage');
  setSelText('#refUse input[value="refs"] + span', '人物参考', 'Character ref');
  setSelText('#refUse input[value="frame"] + span', '首帧', 'First frame');

  setAttr('imageCanvas', 'aria-label', '画幅比例', 'Aspect ratio');
  setText('aspectAutoLabel', '自动', 'Auto');
  const setLblTip = (val, zh, en) => {
    const lbl = document.querySelector(`#imageCanvas input[value="${val}"]`)?.closest('label');
    if (lbl) lbl.title = L(zh, en);
  };
  setLblTip('auto', '自动判定画幅', 'Auto framing');
  setLblTip('landscape', '横屏（16:9 / 4:3）', 'Wide (16:9 / 4:3)');
  setLblTip('portrait', '竖屏（9:16 / 3:4）', 'Tall (9:16 / 3:4)');
  setLblTip('square', '方形（1:1）', 'Square (1:1)');
  updateAspectHint();

  setAttr('durationStops', 'aria-label', '成片时长', 'Video duration');
  setAttr('duration', 'aria-label', '视频时长', 'Video duration');

  if ($('exploreBtn') && !$('exploreBtn').dataset.busy) setIconLabel($('exploreBtn'), 'sparkles', L('发散方向', 'Explore'), 14);

  setAttr('exploreStage', 'aria-label', '创意提案', 'Creative pitch');
  setAttr('exploreViewSwitch', 'aria-label', '视图切换', 'View mode');
  setIconLabel($('viewCardsTab'), 'list', L('卡片流', 'Cards'), 13);
  setIconLabel($('viewSheetTab'), 'grid', L('选片墙', 'Sheet'), 13);
  setSelText('.styleAnchorRow label', '基调', 'Tone');
  setAttr('styleAnchorInput', 'placeholder', '画面与声音基调', 'Visual & audio tone');
  if ($('batchImagesBtn') && !$('batchImagesBtn').disabled) setText('batchImagesBtn', '批量出图', 'Batch Images');
  if ($('exploreMoreBtn')) {
    $('exploreMoreBtn').replaceChildren(svgIcon('refresh', 14));
    setAttr('exploreMoreBtn', 'aria-label', '换一批', 'More angles');
    setAttr('exploreMoreBtn', 'title', '换一批', 'More angles');
  }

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
  if (typeof paintStarterChips === 'function') paintStarterChips();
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
  else if ($('gpu')) $('gpu').textContent = '';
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
  if (typeof refreshRefineI18n === 'function') refreshRefineI18n();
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

const aspectLabel = (a, kind = 'image') => ({
  auto: L('自动', 'Auto'),
  landscape: kind === 'video' ? '16:9' : '4:3',
  portrait: kind === 'video' ? '9:16' : '3:4',
  square: '1:1'
}[a] || (kind === 'video' ? '16:9' : '4:3'));

function updateAspectHint() {
  const el = $('aspectHint');
  if (!el) return;
  const isPitch = studioMode === 'pitch';
  const isImage = !isPitch && creationKind === 'image';
  const active = (!isPitch && !isImage && imageAspect === 'square') ? 'auto' : imageAspect;
  const hints = {
    auto: L('导演判定横/竖屏', 'Director picks framing'),
    landscape: isPitch
      ? L('横屏 · 16:9 / 4:3', 'Wide · 16:9 / 4:3')
      : (isImage ? L('横版 · 4:3', 'Landscape · 4:3') : L('横屏 · 16:9', 'Wide · 16:9')),
    portrait: isPitch
      ? L('竖屏 · 9:16 / 3:4', 'Tall · 9:16 / 3:4')
      : (isImage ? L('竖版 · 3:4', 'Portrait · 3:4') : L('竖屏 · 9:16', 'Tall · 9:16')),
    square: L('方形 · 1:1（图片）', 'Square · 1:1 (Image)')
  };
  el.textContent = hints[active] || hints.auto;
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
  function _getKey(store, key) {
    return new Promise(resolve => {
      try {
        const req = store.get(key);
        req.onsuccess = () => resolve(req.result ?? null);
        req.onerror = () => resolve(null);
      } catch {
        resolve(null);
      }
    });
  }
  async function load() {
    const db = await openDb();
    if (db) {
      try {
        const tx1 = db.transaction(STORE, 'readonly');
        const st1 = tx1.objectStore(STORE);
        const meta = await _getKey(st1, 'topics:meta');
        if (meta && Array.isArray(meta.order) && meta.order.length) {
          const tx2 = db.transaction(STORE, 'readonly');
          const st2 = tx2.objectStore(STORE);
          const rows = await Promise.all(meta.order.map(id => _getKey(st2, 'topic:' + id)));
          const loaded = rows.filter(x => x && typeof x === 'object' && x.id);
          if (loaded.length) {
            if (meta.activeId) localWrite('active-topic', meta.activeId);
            return { activeId: meta.activeId || loaded[0].id, topics: loaded };
          }
        }
        const legacyTx = db.transaction(STORE, 'readonly');
        const val = await _getKey(legacyTx.objectStore(STORE), 'topics');
        if (val && Array.isArray(val.topics)) {
          if (val.activeId) localWrite('active-topic', val.activeId);
          return val;
        }
      } catch {}
    }
    const fb = localRead('topics', null);
    if (fb?.activeId) localWrite('active-topic', fb.activeId);
    return fb;
  }
  function _stripBase64Thumb(val) {
    return typeof val === 'string' && !val.startsWith('data:') ? val : '';
  }
  async function persist(payload, opts = null) {
    const activeId = payload?.activeId || '';
    localWrite('active-topic', activeId);
    const list = Array.isArray(payload?.topics) ? payload.topics : [];
    const hasIdb = typeof indexedDB !== 'undefined';
    // Strip base64 thumbs and (when IDB is available) bulky directions before synchronous localStorage write.
    const slim = {
      activeId,
      topics: list.map(t => {
        if (!t || typeof t !== 'object') return t;
        const refs = Array.isArray(t.refs)
          ? t.refs.map(r => (r && typeof r === 'object' ? { ...r, thumb: _stripBase64Thumb(r.thumb) } : r))
          : t.refs;
        if (hasIdb && Array.isArray(t.directions) && t.directions.length) {
          const mediaN = t.directions.reduce((a, d) => a + (d?.imageJobs?.length || 0) + (d?.videoJobs?.length || 0), 0);
          return {
            id: t.id,
            title: t.title || '',
            brief: String(t.brief || '').slice(0, 120),
            kind: t.kind,
            aspect: t.aspect,
            quality: t.quality,
            seconds: t.seconds,
            updatedAt: t.updatedAt,
            refs,
            directions: [],
            _stub: true,
            _dir_count: t.directions.length,
            _media_count: mediaN
          };
        }
        const copy = { ...t, refs };
        if (typeof copy.thumb === 'string' && copy.thumb.startsWith('data:')) copy.thumb = '';
        return copy;
      })
    };
    localWrite('topics', slim);
    const db = await openDb();
    if (!db) return;
    const dirtyId = opts && typeof opts === 'object' ? (opts.dirtyId || '') : '';
    const meta = { v: 2, activeId, order: list.map(t => t?.id).filter(Boolean) };
    await new Promise(resolve => {
      try {
        const tx = db.transaction(STORE, 'readwrite');
        const store = tx.objectStore(STORE);
        if (dirtyId) {
          const hit = list.find(t => t && t.id === dirtyId);
          if (hit) store.put(hit, 'topic:' + hit.id);
          store.put(meta, 'topics:meta');
        } else {
          for (const t of list) {
            if (t && t.id && !t._stub) store.put(t, 'topic:' + t.id);
          }
          store.put(meta, 'topics:meta');
          if (list.length <= 2) store.put(payload, 'topics');
        }
        tx.oncomplete = () => resolve();
        tx.onerror = () => resolve();
      } catch {
        resolve();
      }
    });
  }
  async function remove(topicId) {
    if (!topicId) return;
    const db = await openDb();
    if (!db) return;
    await new Promise(resolve => {
      try {
        const tx = db.transaction(STORE, 'readwrite');
        tx.objectStore(STORE).delete('topic:' + topicId);
        tx.oncomplete = () => resolve();
        tx.onerror = () => resolve();
      } catch {
        resolve();
      }
    });
  }
  return { load, persist, remove };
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
    image_prompt: String(d.image_prompt || '').trim().slice(0, 3000),
    video_prompt: String(d.video_prompt || '').trim().slice(0, 3000),
    starred: Boolean(d.starred),
    branchLens: String(d.branchLens || '').slice(0, 16),
    hasStoryboard: Boolean(d.hasStoryboard),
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
  const base = {
    id: d.id || ('topic-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 6)),
    title: String(d.title || '').trim().slice(0, 60),
    brief: String(d.brief ?? d.prompt ?? '').slice(0, 8000),
    directPrompt: String(d.directPrompt || '').slice(0, 8000),
    diagnosis: String(d.diagnosis || '').trim().slice(0, 500),
    styleAnchor: String(d.styleAnchor ?? d.style ?? '').trim().slice(0, 1200),
    bible: (d.bible && typeof d.bible === 'object') ? d.bible : null,
    kind: d.kind === 'image' || d.kind === 'video' ? d.kind : prefs.kind,
    videoEngine: 'auto',
    imageEngine: 'auto',
    aspect: VALID_ASPECTS.includes(d.aspect) ? d.aspect : prefs.aspect,
    quality: ['hd_fast', 'hd', 'fast'].includes(d.quality) ? d.quality : 'hd_fast',
    seconds: snapDuration(d.seconds ?? prefs.seconds),
    refs: Array.isArray(d.refs)
      ? d.refs.filter(r => r?.id).slice(0, 7).map(r => ({ id: String(r.id), thumb: String(r.thumb || '') }))
      : [],
    directions: Array.isArray(d.directions) ? d.directions.slice(0, 48).map(newDirection) : [],
    updatedAt: Number(d.updatedAt) || Date.now()
  };
  if (d._stub) {
    base._stub = true;
    base._dir_count = Number(d._dir_count) || 0;
    base._media_count = Number(d._media_count) || 0;
    if (d._cover_job && d._cover_job.id) base._cover_job = d._cover_job;
  }
  return base;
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
  if (/9:16|3:4|竖屏|竖图|竖版|抖音|小红书|portrait/i.test(s)) return 'portrait';
  if (/1:1|方幅|方形|方图|square/i.test(s)) return 'square';
  if (/16:9|4:3|横屏|横图|横版|landscape/i.test(s)) return 'landscape';
  return '';
}

async function readJson(res, fallback) {
  const text = await res.text();
  let data = null;
  try { data = text ? JSON.parse(text) : {}; } catch {}
  if (!res.ok) {
    const failErr = msg => Object.assign(new Error(msg), { status: res.status });
    if (data?.error) throw failErr(data.error);
    if (res.status === 413) throw failErr(L('文件或内容体积过大，参考图需小于 32 MB', 'Payload too large. Reference images must be under 32 MB.'));
    if (res.status === 429) throw failErr(L('操作过于频繁，请稍后再试', 'Too many requests. Please try again shortly.'));
    if (res.status === 401 || res.status === 403) throw failErr(L('连接状态已过期，请刷新页面后重试', 'Session expired. Please refresh and try again.'));
    if (res.status === 404) throw failErr(L('请求的资源不存在或已过期', 'Requested item was not found.'));
    if (res.status === 504) throw failErr(L('服务响应超时，请稍后重试', 'Request timed out. Please try again.'));
    if (res.status >= 500) throw failErr(L('服务暂时繁忙，请稍后重试', 'Service is temporarily busy. Please try again.'));
    throw failErr(L(`${fallback}，请稍后重试`, `${fallback}. Please try again.`));
  }
  if (data === null) throw new Error(L(`${fallback}，请稍后重试`, `${fallback}. Please try again.`));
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

let _tokenCache = null;
let _tokenFlushTimer = 0;

function _ensureTokenCache() {
  if (_tokenCache) return _tokenCache;
  _tokenCache = new Map();
  for (const x of localRead('tokens', [])) {
    if (x?.id && x?.token) _tokenCache.set(x.id, x.token);
  }
  return _tokenCache;
}

function _scheduleTokenFlush() {
  if (_tokenFlushTimer) return;
  _tokenFlushTimer = setTimeout(() => {
    _tokenFlushTimer = 0;
    if (!_tokenCache) return;
    const trimmed = [..._tokenCache.entries()].slice(-64);
    if (trimmed.length < _tokenCache.size) _tokenCache = new Map(trimmed);
    localWrite('tokens', trimmed.map(([id, token]) => ({ id, token })));
  }, 50);
}

function rememberJobs(list) {
  if (!Array.isArray(list) || !list.length) return;
  const map = _ensureTokenCache();
  let dirty = false;
  for (const j of list) {
    const id = j?.id;
    const tok = j?.watch_token || j?.token;
    if (id && tok && map.get(id) !== tok) {
      map.delete(id);
      map.set(id, tok);
      dirty = true;
    }
  }
  if (dirty) _scheduleTokenFlush();
}

function jobToken(id) {
  return id ? (_ensureTokenCache().get(id) || '') : '';
}

function forgetJobToken(id) {
  if (!id) return;
  const map = _ensureTokenCache();
  if (map.delete(id)) _scheduleTokenFlush();
}

function findJobById(id) {
  if (!id) return null;
  return jobs.find(x => x.id === id) || (typeof findCachedJobById === 'function' ? findCachedJobById(id) : null) || null;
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
    const resTag = /\b(4K|2K)\b/i.exec(full)?.[1]?.toUpperCase() || '';
    const ver = /\bpro\b/i.test(full) ? 'Pro' : (/\b(\d+(?:\.\d+)?)\b/.exec(full)?.[1] || '');
    return { icon: 'banana', label: [ver || 'Banana', resTag].filter(Boolean).join(' '), full };
  }
  if (/gpt\s*image|sunburst/i.test(full)) {
    const ver = /\b(\d+(?:\.\d+)?)\b/.exec(full)?.[1] || '';
    const hi = /\bhigh\b/i.test(full) ? 'High' : '';
    return { icon: 'sunburst', label: [ver || 'GPT', hi].filter(Boolean).join(' '), full };
  }
  if (/omni/i.test(full)) {
    const ver = /\b(\d+(?:\.\d+)?)\b/.exec(full)?.[1] || '';
    const isFlash = /flash/i.test(full);
    return { icon: isFlash ? 'flash' : 'omni', label: ver || (isFlash ? 'Flash' : 'Omni'), full };
  }
  if (/无损精修|gpu\s*[24]k/i.test(full)) {
    const resTag = /\b(4K|2K)\b/i.exec(full)?.[1]?.toUpperCase() || '2K';
    return { icon: 'omni', label: `${resTag} 无损`, full };
  }
  if (/无损直拼|母版拼片|转场拼片/.test(full)) {
    return { icon: 'h3', label: full, full };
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

function showRole(value) {
  role = value;
  logged = true;
}

const QA_FLAG_ZH = {
  anatomy_or_subject_distortion: '主体畸变',
  garbled_text_or_watermark: '文字/水印',
  black_or_corrupt_frame: '画面破损',
  safety_or_policy_risk: '合规风险',
  low_prompt_alignment: '偏离提示词',
};

function qaSummaryText(qa) {
  if (!qa || !qa.verdict) return L('运行 AI 质检', 'Run AI QA');
  const v = String(qa.verdict).toUpperCase();
  const sc = typeof qa.score === 'number' ? qa.score.toFixed(2) + '/3' : '';
  const fl = (qa.flags || [])
    .map(f => QA_FLAG_ZH[f.name] || f.name)
    .filter(Boolean)
    .slice(0, 2)
    .join('、');
  const head = v === 'REJECT' ? L('疑似缺陷', 'Defect flagged') : (v === 'REVIEW' ? L('建议复核', 'Needs review') : L('质检通过', 'QA passed'));
  return [head, sc, fl].filter(Boolean).join(' · ');
}

function qaBadgeEl(j) {
  const qa = j && j.qa;
  if (!qa || (qa.verdict !== 'REVIEW' && qa.verdict !== 'REJECT')) return null;
  const el = tx('span', '', 'qaChip ' + (qa.verdict === 'REJECT' ? 'isReject' : 'isReview'));
  const tip = qaSummaryText(qa);
  el.title = tip;
  el.setAttribute('aria-label', tip);
  el.append(svgIcon('alert', 12));
  if (typeof qa.score === 'number') el.append(document.createTextNode(qa.score.toFixed(1)));
  return el;
}

async function runJobQa(j, opts = {}) {
  const res = await api('/api/jobs/qa', {
    id: j.id,
    watch_token: j.watch_token || '',
    force: Boolean(opts.force),
    resolution: opts.resolution || 'low',
  });
  if (res && res.qa) j.qa = res.qa;
  return res?.qa || null;
}
