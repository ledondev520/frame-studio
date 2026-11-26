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
  chevronDown: '<path fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.6" d="M19 9L12 15L5 9"/>',
  chevronUp: '<path fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.6" d="M5 15L12 9L19 15"/>',
  cornerDownRight: '<path fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5" d="M6 6L18 18M9 18L18 18L18 9"/>',
  folder: '<path fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.6" d="M3 7a2 2 0 0 1 2-2h4.2l2 2.2H19a2 2 0 0 1 2 2V18a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7Z"/>',
  refresh: '<path fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.65" d="M20 11a8 8 0 0 0-14.5-4.5L3 9m0-5v5h5M4 13a8 8 0 0 0 14.5 4.5L21 15m0 5v-5h-5"/>',
  download: '<path fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.65" d="M12 3v12m0 0-4-4m4 4 4-4M4 17v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2"/>',
  sliders: '<path fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.6" d="M4 6h9m4 0h3M13 6a2 2 0 1 0 4 0 2 2 0 0 0-4 0ZM4 12h3m4 0h9M7 12a2 2 0 1 0 4 0 2 2 0 0 0-4 0ZM4 18h10m4 0h2M14 18a2 2 0 1 0 4 0 2 2 0 0 0-4 0Z"/>',
  copy: '<g fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.6"><rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></g>'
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

function syncExecCopy(val) {
  const prevFocus = document.activeElement;
  const sx = window.scrollX;
  const sy = window.scrollY;
  const ta = document.createElement('textarea');
  ta.value = val;
  ta.inputMode = 'none';
  ta.setAttribute('readonly', '');
  ta.setAttribute('aria-hidden', 'true');
  ta.style.cssText = 'position:fixed;top:0;left:0;width:2px;height:2px;padding:0;border:0;outline:none;background:transparent;font-size:16px;opacity:0.01;pointer-events:none;';
  document.body.append(ta);
  let ok = false;
  try {
    ta.focus({ preventScroll: true });
    ta.select();
    ta.setSelectionRange(0, val.length);
    ok = document.execCommand('copy');
    if (!ok) {
      ta.contentEditable = 'true';
      ta.readOnly = false;
      const range = document.createRange();
      range.selectNodeContents(ta);
      const sel = window.getSelection();
      if (sel) {
        sel.removeAllRanges();
        sel.addRange(range);
      }
      ta.setSelectionRange(0, val.length);
      ok = document.execCommand('copy');
    }
  } catch {
    ok = false;
  } finally {
    ta.remove();
    if (prevFocus && typeof prevFocus.focus === 'function') {
      try { prevFocus.focus({ preventScroll: true }); } catch {}
    }
    if (window.scrollX !== sx || window.scrollY !== sy) {
      window.scrollTo(sx, sy);
    }
  }
  return ok;
}

async function copyPlainText(text) {
  const val = String(text || '').trim();
  if (!val) return false;
  // Run synchronous execCommand first so WebViews (WeChat/Lark/DingTalk/iOS WKWebView)
  // that reject async clipboard.writeText do not lose the click gesture token.
  if (syncExecCopy(val)) return true;
  if (navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(val);
      return true;
    } catch {}
  }
  return false;
}

function selectElementText(el) {
  if (!el) return false;
  try {
    const details = el.closest('details');
    if (details && !details.open) details.open = true;
    const range = document.createRange();
    range.selectNodeContents(el);
    const sel = window.getSelection();
    if (!sel) return false;
    sel.removeAllRanges();
    sel.addRange(range);
    return true;
  } catch {
    return false;
  }
}

function makeCopyIconBtn(getText, labelText, size = 13, targetEl = null) {
  const b = tx('button', '', 'copyIconBtn');
  b.type = 'button';
  const tip = L(`复制${labelText}`, `Copy ${labelText}`);
  b.title = tip;
  b.setAttribute('aria-label', tip);
  b.append(svgIcon('copy', size));
  let resetTimer = null;
  b.onclick = async e => {
    e.preventDefault();
    e.stopPropagation();
    const text = typeof getText === 'function' ? getText() : getText;
    const ok = await copyPlainText(text);
    if (!ok) {
      const selected = selectElementText(targetEl);
      if (typeof showFloatToast === 'function') {
        showFloatToast(
          selected
            ? L(`已全选${labelText}，点「拷贝」即可`, `Selected ${labelText} — tap Copy`)
            : L('当前内置浏览器禁止写入剪贴板，请长按复制', 'Clipboard blocked in this WebView; please select to copy'),
          2800
        );
      }
      return;
    }
    b.classList.add('isCopied');
    b.replaceChildren(svgIcon('check', size));
    if (typeof showFloatToast === 'function') showFloatToast(L(`已复制${labelText}`, `Copied ${labelText}`), 2000);
    clearTimeout(resetTimer);
    resetTimer = setTimeout(() => {
      b.classList.remove('isCopied');
      b.replaceChildren(svgIcon('copy', size));
    }, 1500);
  };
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
let videoQuality = 'hd_fast';
let onlineModes = null;
let flowInfo = null;
let serverClockOffset = 0;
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
  setAttr('historyToggle', 'aria-label', '项目列表', 'Projects');
  setAttr('historyToggle', 'title', '项目列表', 'Projects');
  setAttr('topicTray', 'aria-label', '项目列表', 'Projects');
  setText('trayTitle', '项目', 'Projects');
  setIconLabel($('newTopicBtn'), 'plus', L('新建', 'New'), 13);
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
  setSelText('#refUse input[value="frame"] + span', '首帧', 'First frame');
  setSelText('#refUse input[value="refs"] + span', '参考', 'Style ref');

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
  if (typeof refreshPackagerI18n === 'function') refreshPackagerI18n();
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
    image_prompt: String(d.image_prompt || '').trim().slice(0, 3000),
    video_prompt: String(d.video_prompt || '').trim().slice(0, 3000),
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
    aspect: VALID_ASPECTS.includes(d.aspect) ? d.aspect : prefs.aspect,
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
    if (data?.error) throw new Error(data.error);
    if (res.status === 413) throw new Error(L('文件或内容体积过大，参考图需小于 32 MB', 'Payload too large. Reference images must be under 32 MB.'));
    if (res.status === 429) throw new Error(L('操作过于频繁，请稍后再试', 'Too many requests. Please try again shortly.'));
    if (res.status === 401 || res.status === 403) throw new Error(L('连接状态已过期，请刷新页面后重试', 'Session expired. Please refresh and try again.'));
    if (res.status === 404) throw new Error(L('请求的资源不存在或已过期', 'Requested item was not found.'));
    if (res.status === 504) throw new Error(L('服务响应超时，请稍后重试', 'Request timed out. Please try again.'));
    if (res.status >= 500) throw new Error(L('服务暂时繁忙，请稍后重试', 'Service is temporarily busy. Please try again.'));
    throw new Error(L(`${fallback}，请稍后重试`, `${fallback}. Please try again.`));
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

function showRole(value) {
  role = value;
  logged = true;
}
