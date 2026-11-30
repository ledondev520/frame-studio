'use strict';

// ---------- Contact Sheet View State & Lazy Chunk Loader (clean77) ----------
let exploreView = localRead('explore-view', 'cards') === 'sheet' ? 'sheet' : 'cards';
let sheetFilter = 'all';
let sheetSelectedDirId = '';
let sheetInspMediaIdx = 0;
let sheetInspectorOpen = !window.matchMedia('(max-width: 1080px)').matches;
let lastSheetSig = '';
let _sheetLazyPromise = null;
let _storyboardLazyPromise = null;
const steerLensDrafts = new Map();

function loadStoryboardLazy() {
  if (typeof _openStoryboardDrawerImpl === 'function' && typeof _runAutoProduceSmart === 'function') return Promise.resolve();
  if (_storyboardLazyPromise) return _storyboardLazyPromise;
  _storyboardLazyPromise = new Promise((resolve, reject) => {
    let cssDone = Boolean(document.querySelector('link[href^="css/storyboard.css"]'));
    let jsDone = typeof _openStoryboardDrawerImpl === 'function';
    let pipeDone = typeof _runAutoProduceSmart === 'function';
    const check = () => { if (cssDone && jsDone && pipeDone) resolve(); };
    if (!cssDone) {
      const l = document.createElement('link');
      l.rel = 'stylesheet';
      l.href = 'css/storyboard.css?v=clean81';
      l.onload = l.onerror = () => { cssDone = true; check(); };
      document.head.append(l);
    }
    if (!jsDone) {
      const s = document.createElement('script');
      s.src = 'js/storyboard-lazy.js?v=clean82';
      s.async = true;
      s.onload = () => { jsDone = true; check(); };
      s.onerror = () => { _storyboardLazyPromise = null; reject(new Error('Failed to load storyboard chunk')); };
      document.head.append(s);
    }
    if (!pipeDone) {
      const sp = document.createElement('script');
      sp.src = 'js/storyboard-pipeline.js?v=clean83';
      sp.async = true;
      sp.onload = () => { pipeDone = true; check(); };
      sp.onerror = () => { _storyboardLazyPromise = null; reject(new Error('Failed to load storyboard pipeline')); };
      document.head.append(sp);
    }
    check();
  });
  return _storyboardLazyPromise;
}

async function openStoryboardDrawer(dir, opts = {}) {
  try {
    await loadStoryboardLazy();
    if (typeof _openStoryboardDrawerImpl === 'function') _openStoryboardDrawerImpl(dir, opts);
  } catch {
    showFormMsg(L('分镜模块加载失败，请刷新重试。', 'Could not load storyboard module.'), 3500);
  }
}

async function openBibleModal() {
  try {
    await loadStoryboardLazy();
    if (typeof _openBibleModalImpl === 'function') _openBibleModalImpl();
  } catch {
    showFormMsg(L('视觉圣经加载失败，请刷新重试。', 'Could not load Visual Bible.'), 3500);
  }
}

function makeColorDotsSvg(colors = []) {
  const valid = (colors || []).filter(c => /^#[0-9a-fA-F]{6}$/.test(String(c || ''))).slice(0, 3);
  if (!valid.length) return null;
  const ns = 'http://www.w3.org/2000/svg';
  const s = document.createElementNS(ns, 'svg');
  s.setAttribute('viewBox', `0 0 ${valid.length * 10 + 2} 10`);
  s.setAttribute('width', String(valid.length * 10 + 2));
  s.setAttribute('height', '10');
  s.setAttribute('aria-hidden', 'true');
  s.setAttribute('class', 'bibleDotsSvg');
  valid.forEach((hx, i) => {
    const c = document.createElementNS(ns, 'circle');
    c.setAttribute('cx', String(5 + i * 10));
    c.setAttribute('cy', '5');
    c.setAttribute('r', '3.8');
    c.setAttribute('fill', hx);
    s.append(c);
  });
  return s;
}

function paintBibleChip(topic) {
  const btn = $('bibleChipBtn');
  if (!btn) return;
  const b = topic?.bible;
  const pal = Array.isArray(b?.palette_60_30_10) ? b.palette_60_30_10 : [];
  btn.replaceChildren(svgIcon('palette', 14));
  const dots = makeColorDotsSvg(pal);
  if (dots) btn.append(dots);
  const hasData = Boolean(b && (b.content_hash || b.one_liner || b.product_block || b.lighting_spec || b.location_time || b.rules || pal.length));
  btn.classList.toggle('isLocked', hasData);
  const tip = b?.one_liner
    ? `${L('视觉圣经', 'Visual Bible')} · ${b.one_liner}`
    : L('视觉圣经（AI 自动锁定产品、光影与色板）', 'Visual Bible (AI auto-locks product, lighting & palette)');
  btn.title = tip;
  btn.setAttribute('aria-label', tip);
  btn.onclick = () => openBibleModal();
}

function loadExploreSheetLazy() {
  if (typeof renderContactSheet === 'function') return Promise.resolve();
  if (_sheetLazyPromise) return _sheetLazyPromise;
  _sheetLazyPromise = new Promise((resolve, reject) => {
    let cssDone = Boolean(document.querySelector('link[href^="css/sheet.css"]'));
    let jsDone = typeof renderContactSheet === 'function';
    const check = () => { if (cssDone && jsDone) resolve(); };
    if (!cssDone) {
      const l = document.createElement('link');
      l.rel = 'stylesheet';
      l.href = 'css/sheet.css?v=clean79';
      l.onload = l.onerror = () => { cssDone = true; check(); };
      document.head.append(l);
    }
    if (!jsDone) {
      const s = document.createElement('script');
      s.src = 'js/explore-sheet.js?v=clean79';
      s.async = true;
      s.onload = () => { jsDone = true; check(); };
      s.onerror = () => {
        _sheetLazyPromise = null;
        reject(new Error('Failed to load sheet chunk'));
      };
      document.head.append(s);
    }
    check();
  });
  return _sheetLazyPromise;
}

function setExploreView(next, persist = true) {
  const normalized = next === 'sheet' ? 'sheet' : 'cards';
  exploreView = normalized;
  if (persist) localWrite('explore-view', exploreView);
  const sw = $('exploreViewSwitch');
  if (sw) {
    for (const b of sw.querySelectorAll('[data-explore-view]')) {
      b.setAttribute('aria-selected', String(b.dataset.exploreView === exploreView));
    }
  }
  if (exploreView === 'sheet') {
    sheetInspectorOpen = !window.matchMedia('(max-width: 1080px)').matches;
    if (typeof renderContactSheet !== 'function') {
      loadExploreSheetLazy().then(() => {
        if (exploreView === 'sheet') renderExploreStage(false);
      }).catch(() => {});
    }
  }
  lastSheetSig = '';
  renderExploreStage(false);
}

// ---------- Creative Exploration Branching Tree & Cards ----------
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

  const noteKey = dir.lastSafetyNote ? `${dir.lastSafetyNote.jobId || ''}:${dir.lastSafetyNote.attempt || 0}` : '';

  for (let idx = 0; idx < imgList.length; idx++) {
    const ref = imgList[idx];
    const j = findJobById(ref.id);
    const tKey = makeTileKey('img', ref.id, j, `${videoEngine === 'h3' ? 'h3' : 'v'}:${busyDirActions.has('vid:' + dir.id) ? 1 : 0}:${busyDirActions.has('safe:' + dir.id) ? 1 : 0}:${noteKey}:${idx}`);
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
        if (im.dataset.fb) {
          im.hidden = true;
          return;
        }
        im.dataset.fb = '1';
        im.src = mediaUrl(j);
      };
      btn.append(im);
      btn.onclick = () => openPreview(j);
      if (typeof bindHoverWarm === 'function') bindHoverWarm(btn, j);

      const foot = tx('div', '', 'mediaTileFoot');
      foot.append(modelBadgeEl(j.gpu, 'micro', L('概念帧', 'Concept')));
      const acts = tx('span', '');
      acts.style.display = 'inline-flex';
      acts.style.gap = '4px';
      acts.style.alignItems = 'center';
      if (typeof refineTileBtnForJob === 'function') {
        const rTileBtn = refineTileBtnForJob(j, dir);
        if (rTileBtn) acts.append(rTileBtn);
      }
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
      if (j && isActiveState(j.state) && dir.lastSafetyNote?.jobId === j.id && dir.lastSafetyNote.summary) {
        pend.append(tx('span', L(`已反思改写：${dir.lastSafetyNote.summary}`, `Rewritten: ${dir.lastSafetyNote.summary}`), 'micro'));
      }
      const foot = tx('div', '', 'mediaTileFoot');
      foot.append(modelBadgeEl(j?.gpu, 'micro', L('概念帧', 'Concept')));
      const acts = tx('span', '');
      acts.style.display = 'inline-flex';
      acts.style.gap = '4px';
      acts.style.alignItems = 'center';
      if (j?.state === 'failed') {
        const isSafety = typeof classifySafetyBlock === 'function' && Boolean(classifySafetyBlock(j.message));
        if (isSafety && typeof safeRewriteAndRetry === 'function') {
          const safeBusy = busyDirActions.has('safe:' + dir.id);
          const rwBtn = tx('button', safeBusy ? L('反思中…', 'Rewriting…') : L('反思改写重试', 'Reflect & Retry'), 'mediaTileBtn');
          rwBtn.type = 'button';
          rwBtn.disabled = safeBusy;
          rwBtn.onclick = () => safeRewriteAndRetry(dir, j);
          acts.append(rwBtn);
        } else {
          const retryBtn = tx('button', '', 'mediaTileBtn iconOnlyBtn');
          retryBtn.type = 'button';
          retryBtn.title = L('重试', 'Retry');
          retryBtn.setAttribute('aria-label', retryBtn.title);
          retryBtn.append(svgIcon('refresh', 12));
          retryBtn.onclick = () => {
            dir.imageJobs.splice(idx, 1);
            generateDirectionImage(dir);
          };
          acts.append(retryBtn);
        }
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
    const tKey = makeTileKey('vid', ref.id, j, `${busyDirActions.has('safe:' + dir.id) ? 1 : 0}:${noteKey}:${idx}`);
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
      if (typeof refineTileBtnForJob === 'function') {
        const rTileBtn = refineTileBtnForJob(j, dir);
        if (rTileBtn) acts.append(rTileBtn);
      }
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
      if (j && isActiveState(j.state) && dir.lastSafetyNote?.jobId === j.id && dir.lastSafetyNote.summary) {
        pend.append(tx('span', L(`已反思改写：${dir.lastSafetyNote.summary}`, `Rewritten: ${dir.lastSafetyNote.summary}`), 'micro'));
      }
      const foot = tx('div', '', 'mediaTileFoot');
      foot.append(tx('span', L(`${dir.recommended_seconds}秒样片`, `${dir.recommended_seconds}s Reel`), 'micro'));
      const acts = tx('span', '');
      acts.style.display = 'inline-flex';
      acts.style.gap = '4px';
      acts.style.alignItems = 'center';
      if (j?.state === 'failed') {
        const isSafety = typeof classifySafetyBlock === 'function' && Boolean(classifySafetyBlock(j.message));
        if (isSafety && typeof safeRewriteAndRetry === 'function') {
          const safeBusy = busyDirActions.has('safe:' + dir.id);
          const rwBtn = tx('button', safeBusy ? L('反思中…', 'Rewriting…') : L('反思改写重试', 'Reflect & Retry'), 'mediaTileBtn');
          rwBtn.type = 'button';
          rwBtn.disabled = safeBusy;
          rwBtn.onclick = () => safeRewriteAndRetry(dir, j);
          acts.append(rwBtn);
        } else {
          const retryBtn = tx('button', '', 'mediaTileBtn iconOnlyBtn');
          retryBtn.type = 'button';
          retryBtn.title = L('重试', 'Retry');
          retryBtn.setAttribute('aria-label', retryBtn.title);
          retryBtn.append(svgIcon('refresh', 12));
          retryBtn.onclick = () => {
            dir.videoJobs.splice(idx, 1);
            generateDirectionVideo(dir);
          };
          acts.append(retryBtn);
        }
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
  const safeBusy = busyDirActions.has('safe:' + dir.id) ? 1 : 0;
  const noteKey = dir.lastSafetyNote ? `${dir.lastSafetyNote.jobId || ''}:${dir.lastSafetyNote.attempt || 0}` : '';
  (dir.imageJobs || []).forEach((ref, idx) => {
    parts.push(makeTileKey('img', ref.id, findJobById(ref.id), `${videoEngine === 'h3' ? 'h3' : 'v'}:${busyDirActions.has('vid:' + dir.id) ? 1 : 0}:${safeBusy}:${noteKey}:${idx}`));
  });
  (dir.videoJobs || []).forEach((ref, idx) => {
    parts.push(makeTileKey('vid', ref.id, findJobById(ref.id), `${safeBusy}:${noteKey}:${idx}`));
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
    // Keep direction stitch CTA synced when >=2 ready video clips exist
    const actsEl = card.querySelector('.angleActions');
    const readyVids = (dir.videoJobs || []).map(x => findJobById(x.id)).filter(j => j && j.state === 'done' && j.media_ready);
    let stBtn = actsEl?.querySelector('.dirStitchBtn');
    if (actsEl && readyVids.length >= 2 && typeof openStitchModal === 'function') {
      if (!stBtn) {
        stBtn = iconBtn('film', L(`拼片(${readyVids.length})`, `Stitch (${readyVids.length})`), 'actBtn dirStitchBtn', 13);
        stBtn.title = L('按顺序拼接此方向的视频片段', 'Stitch ready clips from this direction');
        const moreEl = actsEl.querySelector('.angleMoreBtn');
        if (moreEl) actsEl.insertBefore(stBtn, moreEl);
        else actsEl.append(stBtn);
      } else {
        setIconLabel(stBtn, 'film', L(`拼片(${readyVids.length})`, `Stitch (${readyVids.length})`), 13);
      }
      stBtn.onclick = () => openStitchModal(readyVids.map(x => x.id), dir.title);
    } else if (stBtn) {
      stBtn.remove();
    }
  }
  if (typeof renderContactSheet === 'function' && exploreView === 'sheet') {
    renderContactSheet(true);
  }
  if (typeof refreshStoryboardDrawerIfOpen === 'function') {
    refreshStoryboardDrawerIfOpen();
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
    steerLensDrafts.delete(x);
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
  const starTip = dir.starred ? L('已入选提案（点击取消）', 'Picked for pitch (click to remove)') : L('加入提案', 'Pick for pitch');
  const starBtn = tx('button', '', 'starBtn');
  starBtn.type = 'button';
  starBtn.title = starTip;
  starBtn.setAttribute('aria-label', starTip);
  starBtn.setAttribute('aria-pressed', String(Boolean(dir.starred)));
  starBtn.append(svgIcon(dir.starred ? 'starFilled' : 'star', 13));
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
    if (fold.open) {
      openPromptDirs.add(dir.id);
      if (!dir.image_prompt || !dir.video_prompt) ensureDirectionPrompts(dir, topic);
    } else {
      openPromptDirs.delete(dir.id);
    }
  };
  fold.append(tx('summary', L('提示词与台词', 'Prompts & Line')));
  const foldBody = tx('div', '', 'anglePromptBody');
  const addPromptRow = (labelText, getText, text, field, pendingText) => {
    const item = tx('div', '', 'anglePromptItem');
    const headRow = tx('div', '', 'anglePromptHead');
    const body = tx('p', text || pendingText || '', 'anglePromptText' + (text ? '' : ' isPending'));
    if (field) body.dataset.promptField = field;
    headRow.append(tx('span', labelText, 'anglePromptLabel'));
    const cp = makeCopyIconBtn(getText, labelText, 13, body);
    if (field) cp.dataset.copyField = field;
    cp.hidden = !text;
    headRow.append(cp);
    item.append(headRow, body);
    foldBody.append(item);
  };
  if (dir.hook_line) {
    addPromptRow(L('开场旁白 / 台词', 'Opening Voiceover / Line'), () => dir.hook_line || '', dir.hook_line);
  }
  addPromptRow(
    L('生图提示词', 'Image Prompt'),
    () => dir.image_prompt || '',
    dir.image_prompt || '',
    'image',
    L('正在后台自动补全专业生图提示词…', 'Auto-generating production image prompt…')
  );
  addPromptRow(
    L('样片提示词', 'Video Prompt'),
    () => dir.video_prompt || '',
    dir.video_prompt || '',
    'video',
    L('正在后台自动补全专业样片提示词…', 'Auto-generating production video prompt…')
  );
  fold.append(foldBody);
  card.append(fold);

  if (openSteerDirs.has(dir.id)) {
    const steerBox = tx('div', '', 'steerBox steerBoxCol');
    const lensRow = tx('div', '', 'steerLensRow');
    const curLens = steerLensDrafts.get(dir.id) || 'auto';
    const lenses = [
      ['auto', 'sparkles', L('AI 自动', 'Auto')],
      ['concept', 'cornerDownRight', L('概念', 'Concept')],
      ['visual', 'sun', L('光影', 'Light')],
      ['camera', 'camera', L('机位', 'Camera')],
      ['beat', 'pulse', L('节拍', 'Beat')]
    ];
    for (const [key, ico, lbl] of lenses) {
      const p = tx('button', '', 'lensPill' + (curLens === key ? ' isActive' : ''));
      p.type = 'button';
      p.title = lbl;
      p.setAttribute('aria-pressed', String(curLens === key));
      p.append(svgIcon(ico, 12), tx('span', lbl));
      p.onclick = () => {
        steerLensDrafts.set(dir.id, key);
        for (const el of lensRow.querySelectorAll('.lensPill')) {
          const on = el === p;
          el.classList.toggle('isActive', on);
          el.setAttribute('aria-pressed', String(on));
        }
      };
      lensRow.append(p);
    }
    const row = tx('div', '', 'steerInputRow');
    const inp = document.createElement('input');
    inp.type = 'text';
    inp.placeholder = L('说一句想法（留空 AI 自动深挖，输入“拆镜”直接分镜）', 'Describe direction (blank = AI auto, or type "storyboard")');
    inp.value = steerDrafts.get(dir.id) || '';
    inp.oninput = () => steerDrafts.set(dir.id, inp.value);
    const dirStreaming = streamTasks.has(dir.id);
    const go = tx('button', dirStreaming ? L('延展中…', 'Branching…') : L('延展', 'Branch'), 'primary compactBtn');
    go.type = 'button';
    go.disabled = dirStreaming;
    go.onclick = () => exploreDirections(dir, inp.value, steerLensDrafts.get(dir.id) || 'auto');
    inp.onkeydown = e => {
      if (e.isComposing || e.keyCode === 229) return;
      if (e.key === 'Enter' && !streamTasks.has(dir.id)) {
        e.preventDefault();
        go.click();
      }
    };
    row.append(inp, go);
    steerBox.append(lensRow, row);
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

  const sbBtn = iconBtn('clapper', L('分镜', 'Board'), 'actBtn angleBoardBtn' + (dir.hasStoryboard ? ' isActiveBoard' : ''), 13);
  sbBtn.title = L('AI 自动拆解专业多镜分镜、先锁静帧并动态预演', 'AI multi-shot storyboard & animatic');
  sbBtn.onclick = () => openStoryboardDrawer(dir);

  const branchBusy = busyDirActions.has('branch:' + dir.id);
  const branchBtn = tx('button', branchBusy ? L('延展中…', 'Branching…') : (openSteerDirs.has(dir.id) ? L('收起', 'Close') : L('往下拓', 'Branch')), 'actBtn angleBranchBtn');
  branchBtn.type = 'button';
  branchBtn.disabled = branchBusy;
  const toggleSteer = () => {
    if (openSteerDirs.has(dir.id)) openSteerDirs.delete(dir.id);
    else openSteerDirs.add(dir.id);
    renderExploreStage();
    if (openSteerDirs.has(dir.id)) {
      const inp = document.querySelector(`.angleCard[data-dir-id="${dir.id}"] .steerBox input`);
      if (inp) inp.focus({ preventScroll: true });
    }
  };
  branchBtn.onclick = toggleSteer;

  acts.append(imgBtn, vidBtn, sbBtn, branchBtn);
  const readyDirVids = (dir.videoJobs || []).map(x => findJobById(x.id)).filter(j => j && j.state === 'done' && j.media_ready);
  if (readyDirVids.length >= 2 && typeof openStitchModal === 'function') {
    const dirStitchBtn = iconBtn('film', L(`拼片(${readyDirVids.length})`, `Stitch (${readyDirVids.length})`), 'actBtn dirStitchBtn', 13);
    dirStitchBtn.title = L('按顺序拼接此方向的视频片段', 'Stitch ready clips from this direction');
    dirStitchBtn.onclick = () => openStitchModal(readyDirVids.map(x => x.id), dir.title);
    acts.append(dirStitchBtn);
  }
  if (typeof openActionSheet === 'function') {
    const moreBtn = tx('button', '', 'actBtn iconOnlyBtn angleMoreBtn');
    moreBtn.type = 'button';
    moreBtn.title = L('更多操作', 'More actions');
    moreBtn.setAttribute('aria-label', moreBtn.title);
    moreBtn.append(svgIcon('more', 16));
    moreBtn.onclick = () => {
      const items = [
        {
          label: dir.starred ? L('取消入选提案', 'Remove from Pitch') : L('加入提案入选', 'Pick for Pitch'),
          icon: dir.starred ? 'starFilled' : 'star',
          tone: dir.starred ? '' : 'primary',
          onSelect: () => {
            dir.starred = !dir.starred;
            changed();
            renderExploreStage();
          }
        },
        {
          label: L('AI 专业多镜分镜表', 'AI Multi-Shot Storyboard'),
          icon: 'clapper',
          tone: 'primary',
          onSelect: () => openStoryboardDrawer(dir)
        },
        {
          label: openSteerDirs.has(dir.id) ? L('收起细分方向输入', 'Close Sub-Angle Input') : L('沿此方向往下拓', 'Branch Sub-Angles'),
          icon: 'cornerDownRight',
          disabled: branchBusy,
          onSelect: toggleSteer
        },
        {
          label: L('在选片墙精修此方向', 'Inspect in Contact Sheet'),
          icon: 'grid',
          onSelect: async () => {
            if (typeof setExploreView === 'function') {
              sheetSelectedDirId = dir.id;
              sheetInspMediaIdx = 0;
              setExploreView('sheet', true);
              sheetInspectorOpen = true;
              lastSheetSig = '';
              try { await loadExploreSheetLazy(); } catch {}
              if (typeof renderContactSheet === 'function') renderContactSheet(false);
            }
          }
        },
        {
          label: L('复制样片提示词', 'Copy Video Prompt'),
          icon: 'copy',
          onSelect: async () => {
            if (!dir.video_prompt) await ensureDirectionPrompts(dir, topic);
            const ok = await copyPlainText(dir.video_prompt || dir.visual_metaphor || dir.title);
            if (typeof showFloatToast === 'function') {
              showFloatToast(ok ? L('已复制样片提示词', 'Copied video prompt') : L('请展开提示词手动拷贝', 'Expand prompt to copy'), 2200);
            }
          }
        },
        {
          label: L('移除此方向', 'Remove Angle'),
          icon: 'trash',
          tone: 'danger',
          onSelect: () => {
            removeDirectionWithDescendants(topic, dir.id);
            changed();
            renderExploreStage();
            renderTopicTray();
          }
        }
      ];
      openActionSheet({ title: dir.title, subtitle: `${dir.tag || L('方向', 'Angle')} · ${dir.recommended_seconds || 15}s`, items });
    };
    acts.append(moreBtn);
  }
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
let lastOutlineSig = '';

function renderLeftOutline(topic) {
  const listEl = $('outlineList');
  const countEl = $('outlineCount');
  const dirs = topic.directions || [];
  if (countEl) countEl.textContent = String(dirs.length);
  if (!listEl) return;

  const sig = [
    lang,
    topic.id,
    typeof sheetSelectedDirId !== 'undefined' ? sheetSelectedDirId : '',
    ...dirs.map(d => {
      const hasLive = [...(d.imageJobs || []), ...(d.videoJobs || [])].some(ref => {
        const j = findJobById(ref.id);
        return j && isActiveState(j.state);
      });
      return `${d.id}:${d.parentId}:${d.starred ? 1 : 0}:${hasLive ? 1 : 0}:${d.title}`;
    })
  ].join('|');
  if (sig === lastOutlineSig) return;
  lastOutlineSig = sig;

  if (!dirs.length) {
    listEl.replaceChildren(tx('p', L('发散后这里会按父子层级列出方向，点击可直达对应卡片。', 'Angles appear here after exploring. Tap any item to jump to it.'), 'drOutlineEmpty'));
    return;
  }

  const idSet = new Set(dirs.map(d => d.id));
  const byParent = new Map();
  const roots = [];
  for (const d of dirs) {
    if (!d.parentId || !idSet.has(d.parentId)) roots.push(d);
    else {
      if (!byParent.has(d.parentId)) byParent.set(d.parentId, []);
      byParent.get(d.parentId).push(d);
    }
  }

  const rows = [];
  const pushRow = (d, code, isChild, depth = 0) => {
    const isActive = typeof exploreView !== 'undefined' && exploreView === 'sheet' && typeof sheetSelectedDirId !== 'undefined' && sheetSelectedDirId === d.id;
    const hasLive = [...(d.imageJobs || []), ...(d.videoJobs || [])].some(ref => {
      const j = findJobById(ref.id);
      return j && isActiveState(j.state);
    });
    const btn = tx('button', '', 'drOutlineItem' + (isChild ? ' isChild' : '') + (depth >= 2 ? ' isDeep' : '') + (isActive ? ' isActive' : ''));
    btn.type = 'button';
    btn.onclick = () => {
      trayOpen = false;
      renderTopicTray();
      if (studioMode !== 'pitch') setStudioMode('pitch', true);
      if (typeof exploreView !== 'undefined' && exploreView === 'sheet' && typeof renderContactSheet === 'function') {
        sheetSelectedDirId = d.id;
        sheetInspMediaIdx = 0;
        sheetInspectorOpen = true;
        lastSheetSig = '';
        lastOutlineSig = '';
        renderContactSheet(false);
        renderLeftOutline(topic);
      } else {
        const card = document.querySelector(`.angleCard[data-dir-id="${d.id}"]`);
        if (card) {
          card.scrollIntoView({ behavior: 'smooth', block: 'center' });
          card.classList.remove('isJumpHighlight');
          void card.offsetWidth;
          card.classList.add('isJumpHighlight');
          setTimeout(() => card.classList.remove('isJumpHighlight'), 1500);
        }
      }
    };
    const main = tx('span', '', 'drOutlineMain');
    main.append(tx('span', code, 'drOutlineNum'), tx('span', d.title, 'drOutlineTitle'));
    const right = tx('span', '', 'drOutlineRight');
    if (d.starred) {
      const st = tx('span', '', 'drOutlineStar');
      st.append(svgIcon('starFilled', 12));
      right.append(st);
    }
    if (hasLive) right.append(tx('span', '', 'drOutlineDot'));
    btn.append(main, right);
    rows.push(btn);
  };

  const pushWalk = (node, code, depth) => {
    pushRow(node, code, depth > 0, depth);
    const kids = byParent.get(node.id) || [];
    kids.forEach((k, kIdx) => {
      const seg = depth === 0 ? String.fromCharCode(65 + (kIdx % 26)) : String(kIdx + 1);
      pushWalk(k, `${code}-${seg}`, depth + 1);
    });
  };
  roots.forEach((root, idx) => pushWalk(root, String(idx + 1).padStart(2, '0'), 0));
  listEl.replaceChildren(...rows);
}

function exploreStructKey(topic) {
  return [
    lang,
    topic.id,
    videoEngine,
    [...streamTasks.keys()].sort().join(','),
    ...(topic.directions || []).map(d => `${d.id}:${d.parentId}:${d.starred ? 1 : 0}:${d.hasStoryboard ? 1 : 0}:${openSteerDirs.has(d.id) ? 1 : 0}:${busyDirActions.has('img:' + d.id) ? 1 : 0}:${busyDirActions.has('vid:' + d.id) ? 1 : 0}:${busyDirActions.has('branch:' + d.id) ? 1 : 0}`)
  ].join('|');
}

function renderExploreStage(fromPoll = false) {
  const topic = currentTopic();
  const stage = $('exploreStage');
  const tree = $('branchTree');
  const hasDirs = (topic.directions || []).length > 0;
  renderLeftOutline(topic);

  const showPitchCtrls = studioMode === 'pitch' && hasDirs;
  if ($('exportPitchBtn2')) $('exportPitchBtn2').hidden = !showPitchCtrls;
  if ($('batchImagesBtn')) $('batchImagesBtn').hidden = !showPitchCtrls;
  if ($('exploreMoreBtn')) $('exploreMoreBtn').hidden = !showPitchCtrls;
  if ($('exploreViewSwitch')) $('exploreViewSwitch').hidden = !showPitchCtrls;

  if (studioMode !== 'pitch') {
    stage.hidden = true;
    return;
  }
  if (streamTasks.size && fromPoll) {
    patchExploreMediaOnly();
    return;
  }
  const showStage = hasDirs || Boolean(topic.diagnosis) || streamTasks.size > 0;

  stage.hidden = !showStage;
  updateStreamBar();

  if (!showStage) {
    lastExploreStructKey = '';
    tree.replaceChildren();
    if ($('contactSheetStage')) $('contactSheetStage').hidden = true;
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
  paintBibleChip(topic);

  const starredN = topic.directions.filter(d => d.starred).length;
  paintExportPitchBtns(starredN);

  if (typeof exploreView !== 'undefined' && exploreView === 'sheet' && hasDirs && !streamTasks.size) {
    if (typeof renderContactSheet === 'function') {
      renderContactSheet(fromPoll);
      return;
    }
    loadExploreSheetLazy().then(() => {
      if (exploreView === 'sheet') renderExploreStage(false);
    }).catch(() => {});
  }
  if ($('contactSheetStage')) $('contactSheetStage').hidden = true;
  tree.hidden = false;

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
