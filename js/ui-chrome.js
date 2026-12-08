'use strict';

// ---------- Phase 2: Reusable Bottom Action Sheet (Mobile Touch Diet) ----------
let actionSheetOpen = false;

function ensureActionSheetDom() {
  let root = $('fmActionSheetRoot');
  if (root) return root;
  root = tx('div', '', '');
  root.id = 'fmActionSheetRoot';
  root.hidden = true;

  const backdrop = tx('div', '', 'fmSheetBackdrop');
  backdrop.id = 'fmActionSheetBackdrop';
  backdrop.onclick = () => closeActionSheet();

  const sheet = tx('div', '', 'fmActionSheet');
  sheet.id = 'fmActionSheet';
  sheet.setAttribute('role', 'dialog');
  sheet.setAttribute('aria-modal', 'true');
  sheet.setAttribute('aria-labelledby', 'fmSheetTitle');

  const handle = tx('div', '', 'fmSheetHandle');
  const head = tx('div', '', 'fmSheetHead');
  const headText = tx('div', '', 'fmSheetHeadText');
  const titleEl = tx('strong', '', 'fmSheetTitle');
  titleEl.id = 'fmSheetTitle';
  const subEl = tx('span', '', 'fmSheetSub');
  subEl.id = 'fmSheetSub';
  headText.append(titleEl, subEl);

  const closeBtn = tx('button', '', 'iconCloseBtn');
  closeBtn.type = 'button';
  closeBtn.setAttribute('aria-label', L('关闭', 'Close'));
  closeBtn.append(svgIcon('x', 16));
  closeBtn.onclick = () => closeActionSheet();
  head.append(headText, closeBtn);

  const list = tx('div', '', 'fmSheetList');
  list.id = 'fmSheetList';

  sheet.append(handle, head, list);
  root.append(backdrop, sheet);
  document.body.append(root);
  return root;
}

function isActionSheetOpen() {
  return actionSheetOpen;
}

function closeActionSheet() {
  const root = $('fmActionSheetRoot');
  actionSheetOpen = false;
  if (!root) return;
  const backdrop = $('fmActionSheetBackdrop');
  const sheet = $('fmActionSheet');
  if (backdrop) backdrop.classList.remove('isOpen');
  if (sheet) sheet.classList.remove('isOpen');
  setTimeout(() => {
    if (!actionSheetOpen && root) root.hidden = true;
  }, 200);
}

function openActionSheet({ title = '', subtitle = '', items = [] }) {
  if (!items.length) return;
  const root = ensureActionSheetDom();
  const titleEl = $('fmSheetTitle');
  const subEl = $('fmSheetSub');
  const list = $('fmSheetList');
  if (titleEl) titleEl.textContent = title || L('更多操作', 'More Actions');
  if (subEl) {
    subEl.textContent = subtitle || '';
    subEl.hidden = !subtitle;
  }

  list.replaceChildren();
  for (const item of items) {
    if (!item || !item.label) continue;
    const btn = tx('button', '', 'fmSheetItem' + (item.tone === 'primary' ? ' isPrimary' : item.tone === 'danger' ? ' isDanger' : ''));
    btn.type = 'button';
    btn.disabled = Boolean(item.disabled);
    if (item.icon) btn.append(svgIcon(item.icon, 16));
    btn.append(document.createTextNode(item.label));
    btn.onclick = () => {
      closeActionSheet();
      if (typeof item.onSelect === 'function') item.onSelect();
    };
    list.append(btn);
  }

  root.hidden = false;
  actionSheetOpen = true;
  requestAnimationFrame(() => {
    if (!actionSheetOpen) return;
    const backdrop = $('fmActionSheetBackdrop');
    const sheet = $('fmActionSheet');
    if (backdrop) backdrop.classList.add('isOpen');
    if (sheet) sheet.classList.add('isOpen');
  });
}

// ---------- Clipboard Helpers & Copy Icon Button ----------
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
