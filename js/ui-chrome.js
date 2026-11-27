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
