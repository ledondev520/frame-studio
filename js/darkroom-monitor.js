'use strict';

// ---------- Plan 2: Quiet Darkroom Left Outline Tree & 16:9 Cinema Monitor ----------
let selectedMonitorDirId = '';
let monitorMediaIdx = 0;
let mobileTab = 'stage';
let lastMonitorSig = '';
let lastOutlineSig = '';

function setMobileTab(next) {
  mobileTab = next === 'watch' ? 'watch' : 'stage';
  const shell = $('drShell');
  if (shell) shell.dataset.mobTab = mobileTab;
  const watchBtn = $('modeWatchTab');
  if (watchBtn) watchBtn.setAttribute('aria-selected', String(mobileTab === 'watch'));
  if (mobileTab === 'watch') {
    if ($('modePitchTab')) $('modePitchTab').setAttribute('aria-selected', 'false');
    if ($('modeDirectTab')) $('modeDirectTab').setAttribute('aria-selected', 'false');
  } else {
    if ($('modePitchTab')) $('modePitchTab').setAttribute('aria-selected', String(studioMode === 'pitch'));
    if ($('modeDirectTab')) $('modeDirectTab').setAttribute('aria-selected', String(studioMode === 'direct'));
  }
}

function selectMonitorDirection(dirId, closeDrawer = false) {
  if (!dirId) return;
  selectedMonitorDirId = dirId;
  monitorMediaIdx = 0;
  if (studioMode !== 'pitch') setStudioMode('pitch', true);
  if (mobileTab === 'watch') setMobileTab('stage');
  if (closeDrawer && trayOpen) {
    trayOpen = false;
    renderTopicTray();
  }
  lastMonitorSig = '';
  lastOutlineSig = '';
  renderExploreStage(false);
}

function buildOrderedOutline(dirs) {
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
  const walk = (list, prefix, isChild) => {
    list.forEach((d, i) => {
      const code = isChild ? `${prefix}-${String.fromCharCode(65 + (i % 26))}` : String(i + 1).padStart(2, '0');
      rows.push({ dir: d, code, isChild });
      const kids = byParent.get(d.id) || [];
      if (kids.length) walk(kids, code, true);
    });
  };
  walk(roots, '', false);
  return rows;
}

function renderLeftOutline(topic) {
  const listEl = $('outlineList');
  const countEl = $('outlineCount');
  const mobCountEl = $('mobileOutlineCount');
  const dirs = topic?.directions || [];
  if (countEl) countEl.textContent = String(dirs.length);
  if (mobCountEl) mobCountEl.textContent = String(dirs.length);
  if (!listEl) return;

  if (dirs.length && !dirs.some(d => d.id === selectedMonitorDirId)) {
    selectedMonitorDirId = dirs[0].id;
    monitorMediaIdx = 0;
  } else if (!dirs.length) {
    selectedMonitorDirId = '';
  }

  const sig = [
    lang,
    topic?.id || '',
    selectedMonitorDirId,
    ...dirs.map(d => {
      const m = collectDirMedia(d);
      return `${d.id}:${d.parentId}:${d.title}:${d.starred ? 1 : 0}:${m.activeJob ? 1 : 0}`;
    })
  ].join('|');
  if (sig === lastOutlineSig) return;
  lastOutlineSig = sig;

  if (!dirs.length) {
    listEl.replaceChildren(tx('p', L('暂无发散方向，在中间输入创意开始', 'No angles yet — enter a brief to start'), 'drOutlineEmpty'));
    return;
  }

  const ordered = buildOrderedOutline(dirs);
  listEl.replaceChildren(...ordered.map(({ dir, code, isChild }) => {
    const m = collectDirMedia(dir);
    const active = dir.id === selectedMonitorDirId;
    const item = tx('button', '', 'drOutlineItem' + (isChild ? ' isChild' : '') + (active ? ' isActive' : ''));
    item.type = 'button';
    item.dataset.outlineId = dir.id;
    const main = tx('span', '', 'drOutlineMain');
    main.append(tx('span', code, 'drOutlineNum'), tx('span', dir.title, 'drOutlineTitle'));
    const right = tx('span', '', 'drOutlineRight');
    if (m.activeJob) right.append(tx('i', '', 'drOutlineDot'));
    if (dir.starred) {
      const st = tx('span', '', 'drOutlineStar');
      st.append(svgIcon('starFilled', 13));
      right.append(st);
    }
    item.append(main, right);
    item.onclick = () => selectMonitorDirection(dir.id, true);
    return item;
  }));
}

function collectMonitorItems(dir) {
  const items = [];
  for (let i = 0; i < (dir.videoJobs || []).length; i++) {
    const ref = dir.videoJobs[i];
    const j = findJobById(ref.id);
    items.push({ kind: 'video', idx: i, ref, job: j, ready: Boolean(j && j.state === 'done' && j.media_ready) });
  }
  for (let i = 0; i < (dir.imageJobs || []).length; i++) {
    const ref = dir.imageJobs[i];
    const j = findJobById(ref.id);
    items.push({ kind: 'image', idx: i, ref, job: j, ready: Boolean(j && j.state === 'done' && j.media_ready) });
  }
  return items;
}

function monitorStateSig(topic, dir, items) {
  return [
    lang,
    topic.id,
    dir.id,
    dir.starred ? 1 : 0,
    dir.image_prompt ? 1 : 0,
    dir.video_prompt ? 1 : 0,
    monitorMediaIdx,
    openSteerDirs.has(dir.id) ? 1 : 0,
    openPromptDirs.has(dir.id) ? 1 : 0,
    busyDirActions.has('img:' + dir.id) ? 1 : 0,
    busyDirActions.has('vid:' + dir.id) ? 1 : 0,
    busyDirActions.has('branch:' + dir.id) ? 1 : 0,
    streamTasks.has(dir.id) ? 1 : 0,
    ...items.map(it => `${it.kind}:${it.ref.id}:${it.job ? `${it.job.state}:${it.job.media_ready ? 1 : 0}:${it.job.progress || 0}` : 'x'}:${typeof packSigForSource === 'function' ? packSigForSource(it.ref.id) : ''}`)
  ].join('|');
}

function renderCinemaMonitor(fromPoll = false) {
  const stage = $('monitorStage');
  if (!stage) return;
  const topic = currentTopic();
  const dirs = topic.directions || [];
  renderLeftOutline(topic);

  const showMonitor = studioMode === 'pitch' && exploreView !== 'sheet' && dirs.length > 0 && !streamTasks.size;
  stage.hidden = !showMonitor;
  if (!showMonitor) return;

  const ordered = buildOrderedOutline(dirs);
  const entry = ordered.find(x => x.dir.id === selectedMonitorDirId) || ordered[0];
  if (!entry) return;
  const { dir, code } = entry;
  selectedMonitorDirId = dir.id;

  const items = collectMonitorItems(dir);
  const sig = monitorStateSig(topic, dir, items);
  const typing = Boolean(document.activeElement && stage.contains(document.activeElement) && /^(INPUT|TEXTAREA)$/.test(document.activeElement.tagName));
  if (fromPoll && (sig === lastMonitorSig || typing)) return;
  lastMonitorSig = sig;

  const readyItems = items.filter(x => x.ready);
  const activeMedia = readyItems[Math.min(monitorMediaIdx, Math.max(0, readyItems.length - 1))] || null;
  const activeJob = items.find(x => x.job && isActiveState(x.job.state))?.job || null;
  const readyImg = readyItems.find(x => x.kind === 'image')?.job || null;

  stage.replaceChildren();
  const wrap = tx('div', '', 'drMonitorWrap');

  // 1. 16:9 Cinema Monitor Frame
  const frame = tx('div', '', 'drMonitorFrame');
  if (activeMedia) {
    const j = activeMedia.job;
    const im = document.createElement('img');
    im.src = thumbUrl(j, 'lg');
    im.alt = dir.title;
    im.onerror = () => {
      if (im.dataset.fb) return;
      im.dataset.fb = '1';
      im.src = activeMedia.kind === 'video' ? thumbUrl(j, 'sm') : mediaUrl(j);
    };
    frame.append(im);
    if (activeMedia.kind === 'video') {
      const playCenter = tx('span', '', 'drMonitorPlayCenter');
      playCenter.append(svgIcon('play', 16), document.createTextNode(`${j.seconds || dir.recommended_seconds}s ${L('播放样片', 'Play Reel')}`));
      frame.append(playCenter);
      bindHoverWarm(frame, j);
    }
    const bar = tx('div', '', 'drMonitorBar');
    const modelStr = displayModelName(j.gpu) || (activeMedia.kind === 'video' ? L('动态样片', 'Reel') : L('概念帧', 'Frame'));
    const aspStr = aspectLabel(inferAspectFromJob(j), activeMedia.kind);
    const tagTxt = activeMedia.kind === 'video' ? `${modelStr} · ${aspStr} · ${j.seconds || dir.recommended_seconds}s` : `${modelStr} · ${aspStr}`;
    bar.append(tx('span', tagTxt, 'drMonitorTag'));

    const hoverActs = tx('div', '', 'drMonitorHoverActs');
    const zoomBtn = tx('button', L('全屏查看', 'Inspect'), 'drMonitorGlassBtn');
    zoomBtn.type = 'button';
    zoomBtn.onclick = e => { e.stopPropagation(); openPreview(j); };
    hoverActs.append(zoomBtn);
    if (typeof openPackagerModal === 'function' && packagerStatus?.enabled) {
      const pkBtn = iconBtn('sparkles', L('AI 精包装', 'Package'), 'drMonitorGlassBtn', 13);
      pkBtn.onclick = e => { e.stopPropagation(); openPackagerModal(j, dir); };
      hoverActs.append(pkBtn);
    }
    bar.append(hoverActs);
    frame.append(bar);
    frame.onclick = () => openPreview(j);
  } else {
    const empty = tx('div', '', 'drMonitorEmpty');
    empty.append(tx('span', `${code} · ${dir.tag || L('方向', 'Angle')} · ${dir.recommended_seconds || 15}s`, 'drMonitorEmptyTag'));
    empty.append(tx('p', dir.visual_metaphor || dir.why_unexpected || dir.title, 'drMonitorEmptyCopy'));
    if (activeJob) {
      const bar = tx('div', '', 'drMonitorBar');
      bar.append(tx('span', L(`渲染中 ${activeJob.progress || 10}%`, `Rendering ${activeJob.progress || 10}%`), 'drMonitorTag isLive'));
      frame.append(bar);
    } else {
      const imgBusy = busyDirActions.has('img:' + dir.id);
      const genBtn = iconBtn('sparkles', imgBusy ? L('提交中…', 'Sending…') : L('生成首张概念图', 'Render First Concept Frame'), 'primary compactBtn', 14);
      genBtn.disabled = imgBusy;
      genBtn.onclick = e => { e.stopPropagation(); generateDirectionImage(dir); };
      empty.append(genBtn);
    }
    frame.append(empty);
  }
  wrap.append(frame);

  // 2. Filmstrip (all ready + pending/failed media for this direction)
  if (items.length > 0) {
    const strip = tx('div', '', 'drFilmstrip');
    items.forEach(item => {
      const cell = tx('div', '', 'drStripItem' + (activeMedia && activeMedia.ref.id === item.ref.id ? ' isActive' : ''));
      if (item.ready) {
        const im = document.createElement('img');
        im.src = thumbUrl(item.job, 'sm');
        im.loading = 'lazy';
        im.alt = '';
        im.onerror = () => {
          if (im.dataset.fb) return;
          im.dataset.fb = '1';
          im.src = mediaUrl(item.job);
        };
        cell.append(im);
        cell.append(tx('span', item.kind === 'video' ? `${item.job.seconds || dir.recommended_seconds}s` : L('图', 'IMG'), 'drStripBadge'));
        cell.onclick = () => {
          const rIdx = readyItems.findIndex(x => x.ref.id === item.ref.id);
          if (rIdx >= 0) {
            monitorMediaIdx = rIdx;
            lastMonitorSig = '';
            renderCinemaMonitor(false);
          }
        };
      } else {
        const pend = tx('div', '', 'drStripPending');
        const st = item.job?.state === 'failed'
          ? L('未完成', 'Failed')
          : item.job?.state === 'running'
            ? `${item.job.progress || 10}%`
            : L('排队中', 'Queued');
        pend.append(tx('span', st));
        if (item.job?.state === 'failed') {
          const rb = tx('button', L('重试', 'Retry'), 'ghostBtn');
          rb.type = 'button';
          rb.onclick = e => {
            e.stopPropagation();
            if (item.kind === 'image') { dir.imageJobs.splice(item.idx, 1); generateDirectionImage(dir); }
            else { dir.videoJobs.splice(item.idx, 1); generateDirectionVideo(dir); }
          };
          pend.append(rb);
        }
        cell.append(pend);
      }
      const rm = tx('button', '', 'drStripRm');
      rm.type = 'button';
      rm.setAttribute('aria-label', L('移除', 'Remove'));
      rm.append(svgIcon('x', 12));
      rm.onclick = e => {
        e.stopPropagation();
        if (item.kind === 'image') dir.imageJobs.splice(item.idx, 1);
        else dir.videoJobs.splice(item.idx, 1);
        changed();
        lastMonitorSig = '';
        renderExploreStage(false);
        renderTopicTray();
      };
      cell.append(rm);
      strip.append(cell);
    });
    wrap.append(strip);
  }

  // 3. Director Detail Block
  const detail = tx('div', '', 'drDetailBlock');
  const dHead = tx('div', '', 'drDetailHead');
  const titleRow = tx('div', '', 'drDetailTitleRow');
  titleRow.append(
    tx('span', code, 'drDetailNum'),
    tx('h2', dir.title, 'drDetailTitle'),
    tx('span', dir.tag || L('方向', 'Angle'), 'angleTag'),
    tx('span', `${dir.recommended_seconds || 15}s`, 'angleSec')
  );
  const dTools = tx('div', '', 'drDetailTools');
  const starBtn = tx('button', '', 'starBtn');
  starBtn.type = 'button';
  starBtn.setAttribute('aria-pressed', String(Boolean(dir.starred)));
  starBtn.title = dir.starred ? L('取消入选提案', 'Remove from pitch') : L('入选提案', 'Pick for pitch');
  starBtn.setAttribute('aria-label', starBtn.title);
  starBtn.append(svgIcon(dir.starred ? 'starFilled' : 'star', 14));
  starBtn.onclick = () => {
    dir.starred = !dir.starred;
    changed();
    renderExploreStage(false);
  };
  const delBtn = removeBtn(L('移除此方向', 'Remove angle'));
  delBtn.classList.add('drDetailSecBtn');
  delBtn.onclick = () => {
    removeDirectionWithDescendants(topic, dir.id);
    selectedMonitorDirId = '';
    changed();
    renderExploreStage(false);
    renderTopicTray();
  };
  dTools.append(starBtn, delBtn);
  dHead.append(titleRow, dTools);
  detail.append(dHead);

  if (dir.why_unexpected) detail.append(tx('p', dir.why_unexpected, 'drDetailCopy'));
  if (dir.visual_metaphor) detail.append(tx('p', dir.visual_metaphor, 'drDetailCopy'));
  if (dir.hook_line) detail.append(tx('blockquote', L(`“${dir.hook_line}”`, `"${dir.hook_line}"`), 'drDetailHook'));

  const acts = tx('div', '', 'drDetailActions');
  const imgBusy = busyDirActions.has('img:' + dir.id);
  const vidBusy = busyDirActions.has('vid:' + dir.id);
  const branchBusy = busyDirActions.has('branch:' + dir.id);

  if (readyImg) {
    const vidBtn = iconBtn('play', vidBusy ? L('提交中…', 'Sending…') : L('图生样片', 'Animate Frame'), 'actBtn actPrimary', 14);
    vidBtn.disabled = vidBusy;
    vidBtn.onclick = () => generateDirectionVideo(dir, readyImg);
    const imgBtn = iconBtn('image', imgBusy ? L('提交中…', 'Sending…') : L('再出概念图', 'New Frame'), 'actBtn', 14);
    imgBtn.disabled = imgBusy;
    imgBtn.onclick = () => generateDirectionImage(dir);
    acts.append(vidBtn, imgBtn);
  } else {
    const imgBtn = iconBtn('image', imgBusy ? L('提交中…', 'Sending…') : L('生成概念图', 'Concept Frame'), 'actBtn actPrimary', 14);
    imgBtn.disabled = imgBusy;
    imgBtn.onclick = () => generateDirectionImage(dir);
    const vidBtn = iconBtn('play', vidBusy ? L('提交中…', 'Sending…') : L('动态样片', 'Video Reel'), 'actBtn', 14);
    vidBtn.disabled = vidBusy;
    vidBtn.onclick = () => generateDirectionVideo(dir, null);
    acts.append(imgBtn, vidBtn);
  }

  if (activeMedia && typeof openPackagerModal === 'function' && packagerStatus?.enabled) {
    const pkBtn = iconBtn('sparkles', L('AI 精包装', 'AI Package'), 'actBtn drDetailSecBtn', 14);
    pkBtn.onclick = () => openPackagerModal(activeMedia.job, dir);
    acts.append(pkBtn);
  }

  const toggleSteer = () => {
    if (openSteerDirs.has(dir.id)) openSteerDirs.delete(dir.id);
    else openSteerDirs.add(dir.id);
    lastMonitorSig = '';
    renderCinemaMonitor(false);
    if (openSteerDirs.has(dir.id)) {
      const inp = $('monitorSteerInput');
      if (inp) inp.focus({ preventScroll: true });
    }
  };
  const brBtn = tx('button', branchBusy ? L('延展中…', 'Branching…') : (openSteerDirs.has(dir.id) ? L('收起延展', 'Close') : L('往下拓', 'Branch')), 'actBtn drDetailSecBtn');
  brBtn.type = 'button';
  brBtn.disabled = branchBusy;
  brBtn.onclick = toggleSteer;
  acts.append(brBtn);

  if (typeof openActionSheet === 'function') {
    const moreBtn = tx('button', '', 'actBtn iconOnlyBtn drDetailMoreBtn');
    moreBtn.type = 'button';
    moreBtn.setAttribute('aria-label', L('更多操作', 'More actions'));
    moreBtn.append(svgIcon('more', 16));
    moreBtn.onclick = () => {
      const sheetItems = [
        ...(activeMedia && typeof openPackagerModal === 'function' && packagerStatus?.enabled ? [{ label: L('AI 精包装', 'AI Package'), icon: 'sparkles', tone: 'primary', onSelect: () => openPackagerModal(activeMedia.job, dir) }] : []),
        { label: openSteerDirs.has(dir.id) ? L('收起细分方向输入', 'Close Sub-Angle') : L('沿此方向往下拓', 'Branch Sub-Angles'), icon: 'cornerDownRight', disabled: branchBusy, onSelect: toggleSteer },
        {
          label: L('复制样片提示词', 'Copy Video Prompt'),
          icon: 'copy',
          onSelect: async () => {
            if (!dir.video_prompt) await ensureDirectionPrompts(dir, topic);
            const ok = await copyPlainText(dir.video_prompt || dir.visual_metaphor || dir.title);
            if (typeof showFloatToast === 'function') showFloatToast(ok ? L('已复制样片提示词', 'Copied video prompt') : L('请展开提示词手动拷贝', 'Expand prompt to copy'), 2200);
          }
        },
        {
          label: L('移除此方向', 'Remove Angle'),
          icon: 'trash',
          tone: 'danger',
          onSelect: () => {
            removeDirectionWithDescendants(topic, dir.id);
            selectedMonitorDirId = '';
            changed();
            renderExploreStage(false);
            renderTopicTray();
          }
        }
      ];
      openActionSheet({ title: `${code} ${dir.title}`, subtitle: `${dir.tag || L('方向', 'Angle')} · ${dir.recommended_seconds || 15}s`, items: sheetItems });
    };
    acts.append(moreBtn);
  }
  detail.append(acts);

  if (openSteerDirs.has(dir.id)) {
    const steer = tx('div', '', 'steerBox');
    const inp = document.createElement('input');
    inp.id = 'monitorSteerInput';
    inp.type = 'text';
    inp.placeholder = L('输入细分方向（留空自动深挖）', 'Steer sub-angles (leave blank to auto-branch)');
    inp.value = steerDrafts.get(dir.id) || '';
    inp.oninput = () => steerDrafts.set(dir.id, inp.value);
    const go = tx('button', streamTasks.has(dir.id) ? L('延展中…', 'Branching…') : L('延展', 'Branch'), 'primary compactBtn');
    go.type = 'button';
    go.disabled = streamTasks.has(dir.id);
    go.onclick = () => exploreDirections(dir, inp.value);
    inp.onkeydown = e => { if (e.key === 'Enter' && !go.disabled) { e.preventDefault(); go.click(); } };
    steer.append(inp, go);
    detail.append(steer);
  }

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
    const p = tx('p', txt || L('正在后台自动补全提示词…', 'Auto-generating prompt…'), 'anglePromptText' + (txt ? '' : ' isPending'));
    row.append(tx('span', lbl, 'anglePromptLabel'));
    if (txt) row.append(makeCopyIconBtn(() => txt, lbl, 14, p));
    item.append(row, p);
    foldBody.append(item);
  };
  addRow(L('生图提示词', 'Image Prompt'), dir.image_prompt || '');
  addRow(L('样片提示词', 'Video Prompt'), dir.video_prompt || '');
  fold.append(foldBody);
  detail.append(fold);

  wrap.append(detail);
  stage.append(wrap);
}
