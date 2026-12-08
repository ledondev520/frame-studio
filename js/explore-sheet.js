'use strict';

// ---------- Phase 3: Contact Sheet View + Desktop Inspector / Mobile Bottom Sheet (lazy chunk, clean77) ----------
function isSheetNarrow() {
  return window.matchMedia('(max-width: 1080px)').matches;
}

function isContactInspectorOpen() {
  return exploreView === 'sheet' && sheetInspectorOpen && isSheetNarrow();
}

function syncContactInspectorShell() {
  const layout = $('csLayout');
  const insp = $('csInspector');
  const backdrop = $('csInspBackdrop');
  if (!layout || !insp) return;
  const narrow = isSheetNarrow();
  const hasSelection = Boolean(sheetSelectedDirId);
  const open = sheetInspectorOpen && hasSelection;
  layout.classList.toggle('isInspectorClosed', !narrow && !open);
  insp.hidden = !narrow && !open;
  insp.classList.toggle('isSheetOpen', narrow && open);
  if (backdrop) backdrop.classList.toggle('isOpen', narrow && open);
}

function closeContactInspector() {
  sheetInspectorOpen = false;
  syncContactInspectorShell();
}

function collectDirMedia(dir) {
  const ready = [];
  let activeJob = null;
  let failedJob = null;
  const scan = (refs, kind) => {
    const resolved = [];
    for (const ref of refs || []) {
      const j = findJobById(ref.id);
      if (!j) continue;
      resolved.push(j);
      if (j.state === 'done' && j.media_ready) ready.push({ kind, job: j });
      else if (isActiveState(j.state) && !activeJob) activeJob = j;
    }
    const latest = resolved[resolved.length - 1];
    if (latest && latest.state === 'failed' && !failedJob) failedJob = latest;
  };
  scan(dir.videoJobs, 'video');
  scan(dir.imageJobs, 'image');
  return {
    ready,
    hero: ready[0] || null,
    hasVideo: ready.some(x => x.kind === 'video'),
    readyImg: ready.find(x => x.kind === 'image')?.job || null,
    activeJob,
    failedJob,
    totalRefs: (dir.imageJobs?.length || 0) + (dir.videoJobs?.length || 0)
  };
}

function collectAllDirMedia(dirs) {
  const map = new Map();
  for (const d of dirs || []) map.set(d.id, collectDirMedia(d));
  return map;
}

function contactSheetSig(topic, mediaMap = null) {
  const dirs = topic.directions || [];
  const mMap = mediaMap || collectAllDirMedia(dirs);
  return [
    lang,
    topic.id,
    exploreView,
    sheetFilter,
    isSheetNarrow() ? 1 : 0,
    streamTasks.size,
    ...dirs.map(d => {
      const m = mMap.get(d.id) || collectDirMedia(d);
      const st = m.activeJob
        ? `${m.activeJob.state}:${m.activeJob.progress || 0}`
        : (m.failedJob ? `fail:${m.failedJob.id}:${(m.failedJob.message || '').slice(0, 40)}` : 'ok');
      const sn = d.lastSafetyNote ? `${d.lastSafetyNote.attempt || 0}:${d.lastSafetyNote.jobId || ''}` : '';
      return `${d.id}:${d.starred ? 1 : 0}:${m.ready.length}:${st}:${sn}:${d.image_prompt ? 1 : 0}${d.video_prompt ? 1 : 0}:${busyDirActions.has('img:' + d.id) ? 1 : 0}:${busyDirActions.has('vid:' + d.id) ? 1 : 0}:${busyDirActions.has('safe:' + d.id) ? 1 : 0}`;
    })
  ].join('|');
}

function selectContactPlate(dirId) {
  const topic = currentTopic();
  const dirs = topic.directions || [];
  const prevId = sheetSelectedDirId;
  sheetSelectedDirId = dirId;
  sheetInspMediaIdx = 0;
  sheetInspectorOpen = true;
  const grid = $('csGrid');
  if (grid) {
    if (prevId && prevId !== dirId) {
      const prevEl = grid.querySelector(`.csPlate[data-dir-id="${prevId}"]`);
      if (prevEl) prevEl.classList.remove('isSelected');
    }
    const nextEl = grid.querySelector(`.csPlate[data-dir-id="${dirId}"]`);
    if (nextEl) nextEl.classList.add('isSelected');
  }
  const selIdx = dirs.findIndex(d => d.id === dirId);
  const selDir = selIdx >= 0 ? dirs[selIdx] : null;
  renderContactInspector(topic, selDir, selIdx + 1);
}

function patchContactSheetStar(dirId) {
  if (sheetFilter === 'starred') {
    lastSheetSig = '';
    renderContactSheet(false);
    return;
  }
  const topic = currentTopic();
  const dirs = topic.directions || [];
  const dir = dirs.find(d => d.id === dirId);
  if (!dir) return;
  const plate = document.querySelector(`#csGrid .csPlate[data-dir-id="${dirId}"]`);
  if (plate) {
    plate.classList.toggle('isStarred', Boolean(dir.starred));
    const sb = plate.querySelector('.csPlateStar');
    if (sb) {
      sb.setAttribute('aria-label', dir.starred ? L('取消入选', 'Unpick') : L('入选提案', 'Pick'));
      sb.replaceChildren(svgIcon(dir.starred ? 'starFilled' : 'star', 15));
    }
  }
  const starredN = dirs.filter(d => d.starred).length;
  const filtersEl = $('csFilters');
  if (filtersEl && filtersEl.children[1]) {
    filtersEl.children[1].textContent = L(`已入选 ${starredN}`, `Picked ${starredN}`);
  }
  const countEl = $('csMetaCount');
  if (countEl) {
    countEl.textContent = L(`${dirs.length} 组方向 · ${starredN} 项入选`, `${dirs.length} angles · ${starredN} picked`);
  }
  if (sheetSelectedDirId === dirId) {
    const inspStar = document.querySelector('#csInspector .starBtn');
    if (inspStar) {
      inspStar.setAttribute('aria-pressed', String(Boolean(dir.starred)));
      const tip = dir.starred ? L('已入选提案（点击取消）', 'Picked (click to remove)') : L('加入提案', 'Pick for pitch');
      inspStar.title = tip;
      inspStar.setAttribute('aria-label', tip);
      inspStar.replaceChildren(svgIcon(dir.starred ? 'starFilled' : 'star', 14));
    }
  }
  lastSheetSig = contactSheetSig(topic);
}

function activeJobStatusLabel(job) {
  if (!job) return '';
  if (job.state === 'planning') return L('编排中…', 'Planning…');
  if (job.state === 'queued') return L('排队中…', 'Queued…');
  return job.progress ? L(`渲染中 ${job.progress}%`, `Rendering ${job.progress}%`) : L('渲染中…', 'Rendering…');
}

function renderContactInspector(topic, dir, idxNum) {
  const insp = $('csInspector');
  if (!insp) return;
  if (!dir) {
    insp.replaceChildren();
    syncContactInspectorShell();
    return;
  }
  const m = collectDirMedia(dir);
  const activeIdx = Math.min(sheetInspMediaIdx, Math.max(0, m.ready.length - 1));
  const shown = m.ready[activeIdx] || null;
  const numStr = String(idxNum).padStart(2, '0');

  insp.replaceChildren();
  insp.append(tx('div', '', 'csInspHandle'));

  const head = tx('div', '', 'csInspHead');
  head.append(tx('span', `${numStr} · ${dir.tag || L('方向', 'Angle')} · ${dir.recommended_seconds || 15}s`, 'csInspTag'));
  const headBtns = tx('div', '', 'csInspHeadBtns');

  const starBtn = tx('button', '', 'starBtn');
  starBtn.type = 'button';
  starBtn.setAttribute('aria-pressed', String(Boolean(dir.starred)));
  starBtn.title = dir.starred ? L('已入选提案（点击取消）', 'Picked (click to remove)') : L('加入提案', 'Pick for pitch');
  starBtn.setAttribute('aria-label', starBtn.title);
  starBtn.append(svgIcon(dir.starred ? 'starFilled' : 'star', 14));
  starBtn.onclick = () => {
    dir.starred = !dir.starred;
    changed();
    if (typeof patchAngleCardStar === 'function') patchAngleCardStar(dir.id);
    else patchContactSheetStar(dir.id);
  };

  const closeBtn = tx('button', '', 'iconCloseBtn');
  closeBtn.type = 'button';
  closeBtn.setAttribute('aria-label', L('收起精修栏', 'Close inspector'));
  closeBtn.append(svgIcon('x', 15));
  closeBtn.onclick = () => closeContactInspector();

  headBtns.append(starBtn, closeBtn);
  head.append(headBtns);
  insp.append(head);

  insp.append(tx('h3', dir.title, 'csInspTitle'));

  const mediaBox = tx('div', '', 'csInspMedia' + (shown ? (' hasMedia' + (shown.kind === 'video' ? ' isVideo' : '')) : ' isEmpty'));
  if (shown) {
    const im = document.createElement('img');
    const smSrc = thumbUrl(shown.job, 'sm');
    const lgSrc = thumbUrl(shown.job, 'lg');
    im.src = smSrc;
    im.decoding = 'async';
    im.alt = dir.title;
    im.onerror = () => {
      if (im.dataset.fb) {
        im.hidden = true;
        return;
      }
      im.dataset.fb = '1';
      im.src = shown.kind === 'video' ? smSrc : mediaUrl(shown.job);
    };
    const hi = new Image();
    hi.decoding = 'async';
    hi.src = lgSrc;
    (typeof hi.decode === 'function' ? hi.decode() : new Promise((res, rej) => { hi.onload = res; hi.onerror = rej; }))
      .then(() => { if (im.isConnected) im.src = lgSrc; })
      .catch(() => {});
    mediaBox.append(im);
    if (shown.kind === 'video') {
      const badge = tx('span', '', 'csInspPlayBadge');
      badge.append(svgIcon('play', 14), document.createTextNode(`${shown.job.seconds || dir.recommended_seconds}s`));
      mediaBox.append(badge);
    } else {
      const zoomChip = tx('span', '', 'csInspZoomBadge');
      zoomChip.setAttribute('aria-hidden', 'true');
      zoomChip.append(svgIcon('maximize', 14));
      mediaBox.append(zoomChip);
    }
    mediaBox.onclick = () => openPreview(shown.job);
  } else {
    const empty = tx('div', '', 'csPlateEmpty');
    const txt = m.activeJob
      ? activeJobStatusLabel(m.activeJob)
      : (dir.visual_metaphor || L('尚未生成视觉帧，点击下方「概念图」立即出图。', 'No visual frames yet. Click Concept Frame below.'));
    empty.append(tx('p', txt, 'csPlateEmptyText'));
    mediaBox.append(empty);
  }
  insp.append(mediaBox);

  if (m.ready.length > 1) {
    const strip = tx('div', '', 'csInspThumbs');
    m.ready.forEach((item, i) => {
      const tb = tx('button', '', 'csInspThumb' + (i === activeIdx ? ' isActive' : ''));
      tb.type = 'button';
      tb.setAttribute('aria-label', `${item.kind === 'video' ? L('样片', 'Video') : L('概念图', 'Image')} ${i + 1}`);
      const tim = document.createElement('img');
      tim.src = thumbUrl(item.job, 'sm');
      tim.loading = 'lazy';
      tim.decoding = 'async';
      tim.alt = '';
      tim.onerror = () => {
        if (tim.dataset.fb || item.kind === 'video') {
          tim.hidden = true;
          return;
        }
        tim.dataset.fb = '1';
        tim.src = mediaUrl(item.job);
      };
      tb.append(tim);
      tb.onclick = () => {
        sheetInspMediaIdx = i;
        renderContactInspector(topic, dir, idxNum);
      };
      strip.append(tb);
    });
    insp.append(strip);
  }

  const liveNote = m.activeJob && dir.lastSafetyNote && dir.lastSafetyNote.jobId === m.activeJob.id ? dir.lastSafetyNote : null;
  if (m.activeJob && (shown || liveNote)) {
    const liveAlert = tx('div', '', 'csInspAlert isLive' + (liveNote ? ' hasReflect' : ''));
    const topRow = tx('div', '', 'csInspAlertHead');
    const dot = tx('span', '', 'streamDot');
    dot.setAttribute('aria-hidden', 'true');
    const kindLbl = jobKind(m.activeJob) === 'image' ? L('概念图', 'Concept Frame') : L('动态样片', 'Video Reel');
    topRow.append(dot, tx('span', `${kindLbl} · ${activeJobStatusLabel(m.activeJob)}`));
    liveAlert.append(topRow);
    if (liveNote && (liveNote.diagnosis || liveNote.summary)) {
      const rTxt = [liveNote.diagnosis ? L(`反思：${liveNote.diagnosis}`, `Cause: ${liveNote.diagnosis}`) : '', liveNote.summary ? L(`已改：${liveNote.summary}`, `Fix: ${liveNote.summary}`) : ''].filter(Boolean).join(' · ');
      liveAlert.append(tx('p', rTxt, 'csInspReflect'));
    }
    insp.append(liveAlert);
  }

  if (m.failedJob) {
    const fj = m.failedJob;
    const isImgFail = jobKind(fj) === 'image';
    const failKind = isImgFail ? 'image' : 'video';
    const isSafety = typeof classifySafetyBlock === 'function' && Boolean(classifySafetyBlock(fj.message));
    const safeBusy = busyDirActions.has('safe:' + dir.id);
    const errBox = tx('div', '', 'csInspAlert isErr');
    errBox.setAttribute('role', 'alert');
    const headRow = tx('div', '', 'csInspAlertHead');
    const kindPrefix = isImgFail ? L('概念图未完成：', 'Image failed: ') : L('样片未完成：', 'Video failed: ');
    headRow.append(svgIcon('alert', 15), tx('span', kindPrefix + (cleanUserStatus(fj.message) || L('生成失败，请重试。', 'Generation failed, please retry.'))));
    errBox.append(headRow);
    if (isSafety && dir.lastSafetyNote?.kind === failKind && dir.lastSafetyNote.summary) {
      errBox.append(tx('p', L(`第 ${dir.lastSafetyNote.attempt} 次已改：${dir.lastSafetyNote.summary}；再次重试将升级规避方案`, `Attempt #${dir.lastSafetyNote.attempt} fix: ${dir.lastSafetyNote.summary}; next retry escalates`), 'csInspReflect'));
    }
    const actRow = tx('div', '', 'csInspAlertActs');
    if (isSafety && typeof safeRewriteAndRetry === 'function') {
      const rwBtn = tx('button', safeBusy ? L('反思改写中…', 'Rewriting…') : L('反思改写重试', 'Reflect & Retry'), 'actBtn actPrimary');
      rwBtn.type = 'button';
      rwBtn.disabled = safeBusy;
      rwBtn.onclick = () => safeRewriteAndRetry(dir, fj);
      actRow.append(rwBtn);
    } else {
      const rtBtn = tx('button', L('重试', 'Retry'), 'ghostBtn');
      rtBtn.type = 'button';
      rtBtn.onclick = () => {
        if (isImgFail) {
          dir.imageJobs = (dir.imageJobs || []).filter(x => x.id !== fj.id);
          generateDirectionImage(dir);
        } else {
          dir.videoJobs = (dir.videoJobs || []).filter(x => x.id !== fj.id);
          generateDirectionVideo(dir, m.readyImg || null);
        }
      };
      actRow.append(rtBtn);
    }
    const dismissBtn = removeBtn(L('忽略失败记录', 'Dismiss error'));
    dismissBtn.onclick = () => {
      if (isImgFail) dir.imageJobs = (dir.imageJobs || []).filter(x => x.id !== fj.id);
      else dir.videoJobs = (dir.videoJobs || []).filter(x => x.id !== fj.id);
      changed();
      renderExploreStage(false);
    };
    actRow.append(dismissBtn);
    errBox.append(actRow);
    insp.append(errBox);
  }

  if (dir.why_unexpected) insp.append(tx('p', dir.why_unexpected, 'csInspCopy'));
  if (dir.visual_metaphor) insp.append(tx('p', dir.visual_metaphor, 'csInspCopy'));
  if (dir.hook_line) insp.append(tx('blockquote', L(`“${dir.hook_line}”`, `"${dir.hook_line}"`), 'csInspHook'));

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
  const addRow = (lbl, txt) => {
    const item = tx('div', '', 'anglePromptItem');
    const row = tx('div', '', 'anglePromptHead');
    const p = tx('p', txt || L('展开后自动补全提示词…', 'Auto-generating prompt…'), 'anglePromptText' + (txt ? '' : ' isPending'));
    row.append(tx('span', lbl, 'anglePromptLabel'));
    if (txt) row.append(makeCopyIconBtn(() => txt, lbl, 14, p));
    item.append(row, p);
    foldBody.append(item);
  };
  addRow(L('生图提示词', 'Image Prompt'), dir.image_prompt || '');
  addRow(L('样片提示词', 'Video Prompt'), dir.video_prompt || '');
  fold.append(foldBody);
  insp.append(fold);

  const steer = tx('div', '', 'csInspSteer');
  const inp = document.createElement('input');
  inp.id = 'csInspSteerInput';
  inp.type = 'text';
  inp.placeholder = L('沿此方向输入细分角度…', 'Steer sub-angles…');
  inp.value = steerDrafts.get(dir.id) || '';
  inp.oninput = () => steerDrafts.set(dir.id, inp.value);
  const goBtn = tx('button', streamTasks.has(dir.id) ? L('延展中…', 'Branching…') : L('往下拓', 'Branch'), 'ghostBtn');
  goBtn.type = 'button';
  goBtn.disabled = streamTasks.has(dir.id);
  goBtn.onclick = () => {
    exploreDirections(dir, inp.value);
    if (isSheetNarrow()) closeContactInspector();
  };
  inp.onkeydown = e => {
    if (e.isComposing || e.keyCode === 229) return;
    if (e.key === 'Enter' && !goBtn.disabled) {
      e.preventDefault();
      goBtn.click();
    }
  };
  steer.append(inp, goBtn);
  insp.append(steer);

  const acts = tx('div', '', 'csInspActions');
  const imgBusy = busyDirActions.has('img:' + dir.id);
  const imgBtn = tx('button', imgBusy ? L('提交中…', 'Sending…') : (dir.imageJobs.length ? L('再出概念图', 'New Frame') : L('概念图', 'Concept Frame')), 'actBtn actPrimary');
  imgBtn.type = 'button';
  imgBtn.disabled = imgBusy;
  imgBtn.onclick = () => generateDirectionImage(dir);

  const vidBusy = busyDirActions.has('vid:' + dir.id);
  const vidBtn = tx('button', vidBusy ? L('提交中…', 'Sending…') : (m.readyImg ? L('图生样片', 'Animate Frame') : L('动态样片', 'Video Reel')), 'actBtn');
  vidBtn.type = 'button';
  vidBtn.disabled = vidBusy;
  vidBtn.onclick = () => generateDirectionVideo(dir, m.readyImg || null);
  const sbBtn = iconBtn('clapper', L('分镜', 'Board'), 'actBtn', 13);
  sbBtn.title = L('打开专业多镜分镜工作台', 'Open multi-shot storyboard');
  sbBtn.onclick = () => {
    if (isSheetNarrow()) closeContactInspector();
    if (typeof openStoryboardDrawer === 'function') openStoryboardDrawer(dir);
  };
  acts.append(imgBtn, vidBtn, sbBtn);
  insp.append(acts);

  const foot = tx('div', '', 'csInspFoot');
  const refineTarget = shown?.job || m.ready[0]?.job || null;
  if (typeof openRefineModal === 'function' && refineTarget) {
    const footLeft = tx('div', '', 'csInspFootLeft');
    const refBtn = iconBtn('sparkles', L('无损精修', 'Refine'), 'ghostBtn', 14);
    refBtn.onclick = () => {
      if (isSheetNarrow()) closeContactInspector();
      openRefineModal(refineTarget, dir);
    };
    footLeft.append(refBtn);
    if (typeof grabLastFrameAsRef === 'function' && jobKind(refineTarget) === 'video') {
      const lfBtn = tx('button', '', 'ghostBtn iconOnlyBtn');
      lfBtn.type = 'button';
      lfBtn.title = L('提取尾帧设为参考图', 'Grab last frame as reference');
      lfBtn.setAttribute('aria-label', lfBtn.title);
      lfBtn.append(svgIcon('image', 14));
      lfBtn.onclick = () => {
        if (isSheetNarrow()) closeContactInspector();
        grabLastFrameAsRef(refineTarget, lfBtn);
      };
      footLeft.append(lfBtn);
    }
    foot.append(footLeft);
  } else {
    foot.append(tx('span', ''));
  }
  const delBtn = tx('button', L('移除此方向', 'Remove Angle'), 'textBtn');
  delBtn.type = 'button';
  delBtn.onclick = () => {
    removeDirectionWithDescendants(topic, dir.id);
    if (sheetSelectedDirId === dir.id) sheetSelectedDirId = '';
    changed();
    renderExploreStage(false);
    renderTopicTray();
  };
  foot.append(delBtn);
  insp.append(foot);

  syncContactInspectorShell();
}

function renderContactSheet(fromPoll = false) {
  const stageEl = $('contactSheetStage');
  const treeEl = $('branchTree');
  if (!stageEl || !treeEl) return;

  const isSheet = studioMode === 'pitch' && exploreView === 'sheet';
  stageEl.hidden = !isSheet;
  treeEl.hidden = isSheet;
  if (!isSheet) return;

  const topic = currentTopic();
  const dirs = topic.directions || [];
  const mediaMap = collectAllDirMedia(dirs);
  const sig = contactSheetSig(topic, mediaMap);
  const typing = Boolean(document.activeElement && stageEl.contains(document.activeElement) && /^(INPUT|TEXTAREA)$/.test(document.activeElement.tagName));
  if (fromPoll && (sig === lastSheetSig || typing)) return;
  lastSheetSig = sig;

  if (dirs.length && !dirs.some(d => d.id === sheetSelectedDirId)) {
    sheetSelectedDirId = dirs[0].id;
    sheetInspMediaIdx = 0;
  } else if (!dirs.length) {
    sheetSelectedDirId = '';
  }

  const starredN = dirs.filter(d => d.starred).length;
  const mediaN = dirs.filter(d => (mediaMap.get(d.id)?.ready.length || 0) > 0).length;
  const filtersEl = $('csFilters');
  if (filtersEl) {
    const defs = [
      ['all', L(`全部 ${dirs.length}`, `All ${dirs.length}`)],
      ['starred', L(`已入选 ${starredN}`, `Picked ${starredN}`)],
      ['media', L(`含视觉 ${mediaN}`, `With Media ${mediaN}`)]
    ];
    filtersEl.replaceChildren(...defs.map(([key, label]) => {
      const b = tx('button', label, 'csFilterBtn');
      b.type = 'button';
      b.setAttribute('aria-pressed', String(sheetFilter === key));
      b.onclick = () => {
        sheetFilter = key;
        lastSheetSig = '';
        renderContactSheet(false);
      };
      return b;
    }));
  }

  const countEl = $('csMetaCount');
  if (countEl) {
    countEl.textContent = L(`${dirs.length} 组方向 · ${starredN} 项入选`, `${dirs.length} angles · ${starredN} picked`);
  }

  const visible = dirs.filter(d => {
    if (sheetFilter === 'starred') return d.starred;
    if (sheetFilter === 'media') return (mediaMap.get(d.id)?.ready.length || 0) > 0;
    return true;
  });

  const grid = $('csGrid');
  if (!grid) return;
  if (!visible.length) {
    grid.replaceChildren(tx('div', dirs.length ? L('当前筛选下暂无方向，点击「全部」查看。', 'No angles match this filter.') : L('点击上方「发散方向」生成创意选片板。', 'Click Explore above to generate visual angles.'), 'empty'));
  } else {
    grid.replaceChildren(...visible.map(d => {
      const globalIdx = dirs.findIndex(x => x.id === d.id) + 1;
      const numStr = String(globalIdx).padStart(2, '0');
      const m = mediaMap.get(d.id) || collectDirMedia(d);
      const plate = tx('article', '', 'csPlate' + (d.id === sheetSelectedDirId ? ' isSelected' : '') + (d.starred ? ' isStarred' : ''));
      plate.dataset.dirId = d.id;

      const frame = tx('div', '', 'csPlateFrame');
      if (m.hero) {
        const im = document.createElement('img');
        im.src = thumbUrl(m.hero.job, 'sm');
        im.loading = 'lazy';
        im.decoding = 'async';
        im.alt = d.title;
        im.onerror = () => {
          if (im.dataset.fb || m.hero.kind === 'video') {
            im.hidden = true;
            return;
          }
          im.dataset.fb = '1';
          im.src = mediaUrl(m.hero.job);
        };
        frame.append(im);
      } else {
        const empty = tx('div', '', 'csPlateEmpty');
        const desc = d.visual_metaphor || d.why_unexpected || d.title;
        empty.append(tx('p', desc, 'csPlateEmptyText'));
        const ef = tx('div', '', 'csPlateEmptyFoot');
        if (!m.activeJob) {
          ef.append(tx('span', d.tag || L('方向', 'Angle'), 'micro'));
          const genBtn = tx('button', busyDirActions.has('img:' + d.id) ? L('提交中…', 'Sending…') : L('出概念图', 'Render Frame'), 'ghostBtn');
          genBtn.type = 'button';
          genBtn.disabled = busyDirActions.has('img:' + d.id);
          genBtn.onclick = e => {
            e.stopPropagation();
            generateDirectionImage(d);
          };
          ef.append(genBtn);
          empty.append(ef);
        }
        frame.append(empty);
      }

      const topRight = tx('div', '', 'csPlateTopRight');
      const starBtn = tx('button', '', 'csPlateStar');
      starBtn.type = 'button';
      starBtn.setAttribute('aria-label', d.starred ? L('取消入选', 'Unpick') : L('入选提案', 'Pick'));
      starBtn.append(svgIcon(d.starred ? 'starFilled' : 'star', 15));
      starBtn.onclick = e => {
        e.stopPropagation();
        d.starred = !d.starred;
        changed();
        if (typeof patchAngleCardStar === 'function') patchAngleCardStar(d.id);
        else patchContactSheetStar(d.id);
      };
      topRight.append(starBtn);
      frame.append(topRight);

      if (m.hero || m.activeJob || m.failedJob) {
        const bottom = tx('div', '', 'csPlateBottom');
        if (m.activeJob) {
          bottom.append(tx('span', activeJobStatusLabel(m.activeJob), 'csPlateBadge isLive'));
        } else if (m.failedJob) {
          const isImgFail = jobKind(m.failedJob) === 'image';
          const isSafety = typeof classifySafetyBlock === 'function' && Boolean(classifySafetyBlock(m.failedJob.message));
          const errLabel = isSafety
            ? (isImgFail ? L('生图被安全拦截', 'Image Safety Block') : L('样片被安全拦截', 'Video Safety Block'))
            : (isImgFail ? L('生图未完成', 'Image Failed') : L('样片未完成', 'Video Failed'));
          bottom.append(tx('span', errLabel, 'csPlateBadge isErr'));
        } else if (m.hero) {
          const bLabel = m.hasVideo
            ? `${m.hero.job.seconds || d.recommended_seconds}s ${L('样片', 'Reel')}`
            : (displayModelName(m.hero.job.gpu) || L('概念帧', 'Frame'));
          bottom.append(tx('span', bLabel, 'csPlateBadge'));
        }
        if (m.hero && !m.activeJob) {
          const quick = tx('div', '', 'csPlateQuick');
          const zoomBtn = tx('button', L('放大', 'Inspect'), 'csPlateQuickBtn');
          zoomBtn.type = 'button';
          zoomBtn.onclick = e => {
            e.stopPropagation();
            openPreview(m.hero.job);
          };
          quick.append(zoomBtn);
          if (typeof openRefineModal === 'function') {
            const rfBtn = tx('button', L('精修', 'Refine'), 'csPlateQuickBtn');
            rfBtn.type = 'button';
            rfBtn.onclick = e => {
              e.stopPropagation();
              openRefineModal(m.hero.job, d);
            };
            quick.append(rfBtn);
          }
          bottom.append(quick);
        }
        frame.append(bottom);
      }

      const meta = tx('div', '', 'csPlateMeta');
      meta.append(
        tx('h4', d.title, 'csPlateTitle'),
        tx('span', `${numStr} · ${m.ready.length ? L(`${m.ready.length} 帧`, `${m.ready.length} media`) : `${d.recommended_seconds || 15}s`}`, 'csPlateCode')
      );
      const note = tx('p', d.hook_line || d.why_unexpected || '', 'csPlateNote');

      plate.append(frame, meta, note);
      plate.onclick = () => selectContactPlate(d.id);
      return plate;
    }));
  }

  const selIdx = dirs.findIndex(d => d.id === sheetSelectedDirId);
  const selDir = selIdx >= 0 ? dirs[selIdx] : null;
  renderContactInspector(topic, selDir, selIdx + 1);
}

window.addEventListener('resize', () => {
  if (exploreView === 'sheet') syncContactInspectorShell();
}, { passive: true });
