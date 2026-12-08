'use strict';

// ---------- 60fps Streaming Bar, In-Place Streaming Cards & Single-Card Patchers (clean86) ----------
let _thoughtRaf = 0;
let _thoughtAutoScroll = true;
let _thoughtScrollBound = false;
let _thoughtTextNode = null;
let _thoughtRenderedTask = null;
let _thoughtRenderedLen = 0;
let _streamPreviewRaf = 0;

function formatThoughtText(raw) {
  return String(raw || '').replace(/\*\*(.+?)\*\*/g, '$1').replace(/^\s*\n+/, '');
}

function _bindThoughtScrollOnce(box) {
  if (!box || _thoughtScrollBound) return;
  _thoughtScrollBound = true;
  box.addEventListener('scroll', () => {
    _thoughtAutoScroll = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
  }, { passive: true });
}

function stopThoughtPumpIfIdle() {
  const needsPump = [...streamTasks.values()].some(s => s.thought && s.thoughtShownLen < s.thought.length);
  if (!needsPump && _thoughtRaf) {
    cancelAnimationFrame(_thoughtRaf);
    _thoughtRaf = 0;
  }
  if (!needsPump && thoughtPumpTimer) {
    clearInterval(thoughtPumpTimer);
    thoughtPumpTimer = null;
  }
}

function startThoughtPump() {
  if (_thoughtRaf) return;
  const tick = () => {
    _thoughtRaf = 0;
    let progressed = false;
    let more = false;
    for (const s of streamTasks.values()) {
      if (!s.thought || s.thoughtShownLen >= s.thought.length) continue;
      const rem = s.thought.length - s.thoughtShownLen;
      const step = Math.max(3, Math.ceil(rem / 12));
      s.thoughtShownLen = Math.min(s.thought.length, s.thoughtShownLen + step);
      progressed = true;
      if (s.thoughtShownLen < s.thought.length) more = true;
    }
    if (progressed) updateStreamBar();
    if (more) _thoughtRaf = requestAnimationFrame(tick);
  };
  _thoughtRaf = requestAnimationFrame(tick);
}

function updateStreamBar() {
  const bar = $('streamBar');
  if (!bar) return;
  const active = [...streamTasks.values()];
  const toggleBtn = $('streamThoughtToggle');
  const stopBtn = $('streamStopBtn');
  const thoughtBox = $('streamThoughtBox');
  const thoughtText = $('streamThoughtText');
  if (!active.length) {
    bar.hidden = true;
    if (toggleBtn) toggleBtn.hidden = true;
    if (stopBtn) stopBtn.hidden = true;
    if (thoughtBox) thoughtBox.hidden = true;
    if (thoughtText) {
      thoughtText.textContent = '';
      thoughtText.classList.remove('isThinking');
    }
    _thoughtTextNode = null;
    _thoughtRenderedTask = null;
    _thoughtRenderedLen = 0;
    _thoughtAutoScroll = true;
    stopThoughtPumpIfIdle();
    return;
  }
  bar.hidden = false;
  if (stopBtn) {
    stopBtn.hidden = false;
    const stopLbl = L('停止', 'Stop');
    if (stopBtn.textContent !== stopLbl) stopBtn.textContent = stopLbl;
  }
  const earliest = Math.min(...active.map(s => s.startedAt));
  const elapsed = Math.max(0, Math.floor((Date.now() - earliest) / 1000));
  const msg = active.length > 1
    ? L(`正在并行流式生成 ${active.length} 路创意方向…`, `Streaming ${active.length} creative tracks in parallel…`)
    : (active[0].status || L('正在流式生成创意方向…', 'Streaming creative angles…'));
  const stEl = $('streamText');
  if (stEl && stEl.textContent !== msg) stEl.textContent = msg;
  const elEl = $('streamElapsed');
  const elTxt = `${elapsed}s`;
  if (elEl && elEl.textContent !== elTxt) elEl.textContent = elTxt;

  const focusTask = [...active].reverse().find(s => s.thought) || null;
  if (!focusTask) {
    if (toggleBtn) toggleBtn.hidden = true;
    if (thoughtBox) thoughtBox.hidden = true;
    return;
  }
  const open = Boolean(focusTask.thoughtOpen);
  if (toggleBtn) {
    toggleBtn.hidden = false;
    toggleBtn.setAttribute('aria-expanded', String(open));
    const tip = open ? L('收起思考', 'Hide thinking') : L('查看思考', 'View thinking');
    if (toggleBtn.title !== tip) {
      toggleBtn.title = tip;
      toggleBtn.setAttribute('aria-label', tip);
    }
    if (toggleBtn.dataset.open !== String(open)) {
      toggleBtn.dataset.open = String(open);
      toggleBtn.replaceChildren(svgIcon(open ? 'chevronUp' : 'chevronDown', 14));
    }
  }
  if (thoughtBox && thoughtText) {
    _bindThoughtScrollOnce(thoughtBox);
    const wasHidden = thoughtBox.hidden;
    if (wasHidden !== !open) thoughtBox.hidden = !open;
    if (wasHidden && open) _thoughtAutoScroll = true;
    const targetLen = focusTask.partial
      ? focusTask.thought.length
      : Math.min(focusTask.thought.length, Math.max(1, focusTask.thoughtShownLen || 0));
    const fullStr = focusTask.thought;
    if (_thoughtRenderedTask !== focusTask || !_thoughtTextNode || _thoughtTextNode.parentNode !== thoughtText || targetLen < _thoughtRenderedLen || !fullStr.startsWith(_thoughtTextNode.data)) {
      _thoughtTextNode = document.createTextNode(fullStr.slice(0, targetLen));
      thoughtText.replaceChildren(_thoughtTextNode);
      _thoughtRenderedTask = focusTask;
      _thoughtRenderedLen = targetLen;
    } else if (targetLen > _thoughtRenderedLen) {
      _thoughtTextNode.appendData(fullStr.slice(_thoughtRenderedLen, targetLen));
      _thoughtRenderedLen = targetLen;
    }
    thoughtText.classList.toggle('isThinking', !focusTask.partial || (focusTask.thoughtShownLen < focusTask.thought.length));
    if (open && _thoughtAutoScroll) thoughtBox.scrollTop = thoughtBox.scrollHeight;
  }
}

function buildStreamingCard(item, idx, isLast) {
  const card = tx('article', '', 'angleCard isStreaming');
  card.dataset.streamIdx = String(idx);
  const head = tx('div', '', 'angleHead');
  const tags = tx('div', '', 'angleTags');
  const tagEl = tx('span', '', 'angleTag');
  const secEl = tx('span', '', 'angleSec');
  secEl.hidden = true;
  tags.append(tagEl, secEl);
  const badgeEl = tx('span', '', 'streamBadge');
  head.append(tags, badgeEl);

  const titleEl = tx('h4', '', 'angleTitle');
  const skTitle = tx('div', '', 'streamSkelLine');
  skTitle.style.width = '68%';
  skTitle.style.height = '18px';

  const whyEl = tx('p', '', 'angleWhy');
  const skWhy = tx('div', '', 'streamSkelLine');
  skWhy.style.width = '92%';

  const vBox = tx('div', '', 'angleVisualBox');
  const visEl = tx('p', '', 'angleVisual');
  const hookEl = tx('blockquote', '', 'angleHook');
  vBox.append(visEl, hookEl);
  const skVis = tx('div', '', 'streamSkelLine');
  skVis.style.width = '84%';

  card.append(head, titleEl, skTitle, whyEl, skWhy, vBox, skVis);
  card._refs = { tagEl, secEl, badgeEl, titleEl, skTitle, whyEl, skWhy, vBox, visEl, hookEl, skVis };
  patchStreamingCard(card, item, idx, isLast);
  return card;
}

function patchStreamingCard(card, item, idx, isLast) {
  const r = card._refs;
  if (!r) return;
  const ready = ('_ready' in item) ? Boolean(item._ready) : !isLast;
  const live = !ready;
  const tagTxt = item.tag || L(`方向 ${idx + 1}`, `Angle ${idx + 1}`);
  if (r.tagEl.textContent !== tagTxt) r.tagEl.textContent = tagTxt;
  if (item.recommended_seconds) {
    const secTxt = `${item.recommended_seconds}s`;
    if (r.secEl.textContent !== secTxt) r.secEl.textContent = secTxt;
    r.secEl.hidden = false;
  } else {
    r.secEl.hidden = true;
  }
  const badgeTxt = live ? L('生成中…', 'Streaming…') : L('已成型', 'Ready');
  if (r.badgeEl.textContent !== badgeTxt) r.badgeEl.textContent = badgeTxt;

  const hasTitle = Boolean(item.title);
  r.titleEl.hidden = !hasTitle;
  r.skTitle.hidden = hasTitle;
  if (hasTitle) {
    if (r.titleEl.textContent !== item.title) r.titleEl.textContent = item.title;
    r.titleEl.classList.toggle('streamCaret', live && !item.why_unexpected);
  }

  const hasWhy = Boolean(item.why_unexpected);
  r.whyEl.hidden = !hasWhy;
  r.skWhy.hidden = hasWhy || !hasTitle;
  if (hasWhy) {
    if (r.whyEl.textContent !== item.why_unexpected) r.whyEl.textContent = item.why_unexpected;
    r.whyEl.classList.toggle('streamCaret', live && !item.visual_metaphor);
  }

  const hasVis = Boolean(item.visual_metaphor);
  const hasHook = Boolean(item.hook_line);
  const hasVBox = hasVis || hasHook;
  r.vBox.hidden = !hasVBox;
  r.skVis.hidden = hasVBox || !hasWhy;
  r.visEl.hidden = !hasVis;
  if (hasVis) {
    if (r.visEl.textContent !== item.visual_metaphor) r.visEl.textContent = item.visual_metaphor;
    r.visEl.classList.toggle('streamCaret', live && !hasHook);
  }
  r.hookEl.hidden = !hasHook;
  if (hasHook) {
    const hookTxt = L(`“${item.hook_line}”`, `"${item.hook_line}"`);
    if (r.hookEl.textContent !== hookTxt) r.hookEl.textContent = hookTxt;
    r.hookEl.classList.toggle('streamCaret', live);
  }
}

function scheduleStreamingPreview() {
  if (_streamPreviewRaf) return;
  _streamPreviewRaf = requestAnimationFrame(() => {
    _streamPreviewRaf = 0;
    renderStreamingPreview();
  });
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
    const fp = rootTask.fastPreview || {};
    const p = rootTask.partial || {};
    const titleVal = p.topic_title || fp.topic_title || '';
    const diagVal = p.diagnosis || fp.diagnosis || '';
    const styleVal = p.style_anchor || fp.style_anchor || '';
    const showDiag = Boolean(titleVal || diagVal || styleVal || topic.diagnosis || topic.directions.length);
    if (diagBar) diagBar.hidden = !showDiag;
    if (showDiag) {
      const hTxt = titleVal || topicDisplayTitle(topic);
      if ($('topicHeading').textContent !== hTxt) $('topicHeading').textContent = hTxt;
      const diagText = diagVal || topic.diagnosis || '';
      if ($('diagnosisText').textContent !== diagText) $('diagnosisText').textContent = diagText;
      $('diagnosisText').hidden = !diagText;
      $('diagnosisText').classList.toggle('streamCaret', Boolean(diagVal && !(p.directions && p.directions.length)));
      if ($('styleAnchorInput') && styleVal && document.activeElement !== $('styleAnchorInput')) {
        if ($('styleAnchorInput').value !== styleVal) $('styleAnchorInput').value = styleVal;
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

    let container;
    if (task.parentId) {
      const parentCard = tree.querySelector(`.angleCard[data-dir-id="${task.parentId}"]`);
      container = tree.querySelector(`[data-stream-branch="${task.parentId}"]`);
      if (!container) {
        container = tx('div', '', 'branchChildren');
        container.dataset.streamBranch = task.parentId;
        const parentDir = topic.directions.find(d => d.id === task.parentId);
        const crumb = tx('div', '', 'branchCrumb');
        crumb.append(svgIcon('cornerDownRight', 13), document.createTextNode(L(`正在延展「${parentDir?.title || '该方向'}」…`, `Branching from "${parentDir?.title || 'this angle'}"…`)));
        const grid = tx('div', '', 'branchGrid');
        grid.dataset.streamGrid = '1';
        container.append(crumb, grid);
        const existingSub = tree.querySelector(`[data-branch-of="${task.parentId}"]`);
        if (existingSub) existingSub.append(container);
        else if (parentCard && parentCard.parentElement) parentCard.parentElement.after(container);
        else tree.append(container);
      }
    } else {
      container = tree.querySelector('[data-stream-root="1"]');
      if (!container) {
        container = tx('div', '', 'branchGroup');
        container.dataset.streamRoot = '1';
        const grid = tx('div', '', 'branchGrid');
        grid.dataset.streamGrid = '1';
        container.append(grid);
        if (topic.directions.length) tree.append(container);
        else tree.replaceChildren(container);
      }
    }

    const streamBox = container.querySelector('[data-stream-grid="1"]');
    if (streamBox) {
      for (let idx = 0; idx < dirs.length; idx++) {
        const isLast = idx === dirs.length - 1;
        const existing = streamBox.children[idx];
        if (existing && existing._refs) {
          patchStreamingCard(existing, dirs[idx], idx, isLast);
        } else {
          streamBox.append(buildStreamingCard(dirs[idx], idx, isLast));
        }
      }
      while (streamBox.children.length > dirs.length) {
        streamBox.lastElementChild.remove();
      }
    }

    if (!task.scrolled) {
      task.scrolled = true;
      (task.parentId ? container : stage).scrollIntoView({ behavior: 'smooth', block: task.parentId ? 'nearest' : 'start' });
    }
  }
}

// ---------- Shared Steer Box Builder & Single-Card In-Place Patchers ----------
function buildSteerBox(dir) {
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
      lruSet(steerLensDrafts, dir.id, key, 200);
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
  inp.oninput = () => lruSet(steerDrafts, dir.id, inp.value, 200);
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
  return steerBox;
}

function patchAngleCardStar(dirId) {
  const topic = currentTopic();
  const dir = (topic.directions || []).find(d => d.id === dirId);
  if (!dir) return;
  const card = document.querySelector(`.angleCard[data-dir-id="${dirId}"]`);
  if (card) {
    card.classList.toggle('isStarred', Boolean(dir.starred));
    const btn = card.querySelector('.starBtn');
    if (btn) {
      const tip = dir.starred ? L('已入选提案（点击取消）', 'Picked for pitch (click to remove)') : L('加入提案', 'Pick for pitch');
      btn.title = tip;
      btn.setAttribute('aria-label', tip);
      btn.setAttribute('aria-pressed', String(Boolean(dir.starred)));
      btn.replaceChildren(svgIcon(dir.starred ? 'starFilled' : 'star', 13));
    }
  }
  const starredN = (topic.directions || []).filter(d => d.starred).length;
  if (typeof paintExportPitchBtns === 'function') paintExportPitchBtns(starredN);
  if (typeof renderLeftOutline === 'function') renderLeftOutline(topic);
  if (typeof patchContactSheetStar === 'function' && typeof exploreView !== 'undefined' && exploreView === 'sheet') {
    patchContactSheetStar(dirId);
  }
}

function patchAngleCardSteer(dirId, focusInput = false) {
  const topic = currentTopic();
  const dir = (topic.directions || []).find(d => d.id === dirId);
  if (!dir) return;
  const card = document.querySelector(`.angleCard[data-dir-id="${dirId}"]`);
  if (!card) return;
  const isOpen = openSteerDirs.has(dirId);
  const existing = card.querySelector(':scope > .steerBox');
  if (isOpen && !existing) {
    const acts = card.querySelector(':scope > .angleActions');
    const sb = buildSteerBox(dir);
    if (acts) card.insertBefore(sb, acts);
    else card.append(sb);
  } else if (!isOpen && existing) {
    existing.remove();
  }
  const branchBtn = card.querySelector('.angleBranchBtn');
  if (branchBtn) {
    const branchBusy = busyDirActions.has('branch:' + dirId);
    branchBtn.disabled = branchBusy;
    branchBtn.textContent = branchBusy ? L('延展中…', 'Branching…') : (isOpen ? L('收起', 'Close') : L('往下拓', 'Branch'));
  }
  if (isOpen && focusInput) {
    const inp = card.querySelector('.steerBox input');
    if (inp) inp.focus({ preventScroll: true });
  }
}

function patchAngleCardBusy(dirId) {
  const topic = currentTopic();
  const dir = (topic.directions || []).find(d => d.id === dirId);
  if (!dir) return;
  const card = document.querySelector(`.angleCard[data-dir-id="${dirId}"]`);
  if (card) {
    const imgBtn = card.querySelector('.angleActions > button:nth-child(1)');
    if (imgBtn) {
      const imgBusy = busyDirActions.has('img:' + dirId);
      imgBtn.disabled = imgBusy;
      imgBtn.textContent = imgBusy ? L('提交中…', 'Sending…') : (dir.imageJobs.length ? L('再出图', 'New Frame') : L('概念图', 'Concept Frame'));
    }
    const vidBtn = card.querySelector('.angleActions > button:nth-child(2)');
    if (vidBtn) {
      const vidBusy = busyDirActions.has('vid:' + dirId);
      const hasReadyImg = (dir.imageJobs || []).some(x => {
        const j = findJobById(x.id);
        return j && j.state === 'done' && j.media_ready;
      });
      vidBtn.disabled = vidBusy;
      vidBtn.textContent = vidBusy
        ? L('提交中…', 'Sending…')
        : (hasReadyImg && videoEngine !== 'h3' ? L('图生样片', 'Animate Frame') : L('动态样片', 'Video Reel'));
    }
    const branchBtn = card.querySelector('.angleBranchBtn');
    if (branchBtn) {
      const branchBusy = busyDirActions.has('branch:' + dirId);
      branchBtn.disabled = branchBusy;
      branchBtn.textContent = branchBusy ? L('延展中…', 'Branching…') : (openSteerDirs.has(dirId) ? L('收起', 'Close') : L('往下拓', 'Branch'));
    }
    const goBtn = card.querySelector('.steerBox .primary');
    if (goBtn) {
      const ds = streamTasks.has(dirId);
      goBtn.disabled = ds;
      goBtn.textContent = ds ? L('延展中…', 'Branching…') : L('延展', 'Branch');
    }
  }
  if (typeof patchExploreMediaOnly === 'function') patchExploreMediaOnly(dirId);
}
