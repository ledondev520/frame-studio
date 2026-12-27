'use strict';

$('toggleShots').onclick = () => {
  const isClosed = $('boardCard').dataset.collapsed === '1';
  boardManual = isClosed ? 'open' : 'closed';
  renderShots();
};

$('retryPreview').onclick = () => {
  const j = findJobById(previewJob);
  const v = $('frame').querySelector('video');
  if (v && !v.error && v.readyState >= 2) {
    playPreview(v);
    return;
  }
  if (j) renderPreview(j, true);
};

$('closePreview').onclick = () => closePreview();
$('preview').addEventListener('click', e => {
  if (isFullscreenActive()) return;
  if (e.target === $('preview') || e.target.classList.contains('previewBackdrop')) closePreview();
});
document.addEventListener('fullscreenchange', syncPreviewFullscreen);
document.addEventListener('webkitfullscreenchange', syncPreviewFullscreen);

$('newIdea').onclick = () => {
  parentId = '';
  paintReply();
  changed();
};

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
if ($('railBackdrop')) {
  $('railBackdrop').onclick = () => {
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
  if (isPreviewOpen() && !isFullscreenActive() && (e.key === 'ArrowLeft' || e.key === 'ArrowRight')) {
    const tag = e.target?.tagName || '';
    if (!/^(INPUT|TEXTAREA|SELECT|VIDEO)$/.test(tag)) {
      e.preventDefault();
      stepPreview(e.key === 'ArrowLeft' ? -1 : 1);
      return;
    }
  }
  if (e.key !== 'Escape') return;
  if (isFullscreenActive()) return;
  if (typeof isActionSheetOpen === 'function' && isActionSheetOpen()) {
    e.preventDefault();
    closeActionSheet();
    return;
  }
  if (isPreviewOpen()) {
    e.preventDefault();
    closePreview();
    return;
  }
  if (typeof isContactInspectorOpen === 'function' && isContactInspectorOpen()) {
    e.preventDefault();
    closeContactInspector();
    return;
  }
  if (typeof isArchiveModalOpen === 'function' && isArchiveModalOpen()) {
    e.preventDefault();
    closeArchiveModal();
    return;
  }
  if (typeof isStitchOpen === 'function' && isStitchOpen()) {
    e.preventDefault();
    closeStitchModal();
    return;
  }
  if (typeof isRefineOpen === 'function' && isRefineOpen()) {
    e.preventDefault();
    closeRefineModal();
    return;
  }
  if (typeof batchSelectMode !== 'undefined' && batchSelectMode && typeof toggleBatchMode === 'function') {
    e.preventDefault();
    toggleBatchMode(false);
    return;
  }
  if (trayOpen) {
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
    if (typeof onLibraryViewChanged === 'function') onLibraryViewChanged();
    else renderJobs();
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

$('prompt').addEventListener('keydown', e => {
  if (e.key !== 'Enter' || !(e.metaKey || e.ctrlKey) || e.isComposing || e.keyCode === 229) return;
  e.preventDefault();
  if (studioMode === 'pitch') {
    if ($('exploreBtn') && !$('exploreBtn').disabled) $('exploreBtn').click();
  } else if ($('submit') && !$('submit').disabled) {
    $('submit').click();
  }
});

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
  if (typeof onLibraryViewChanged === 'function') onLibraryViewChanged();
  else renderJobs();
};

$('workSwitch').onkeydown = e => {
  if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
  e.preventDefault();
  const next = workKind === 'video' ? 'image' : 'video';
  setWorkKind(next, true);
  if (typeof onLibraryViewChanged === 'function') onLibraryViewChanged();
  else renderJobs();
  $(next === 'image' ? 'kindImageTab' : 'kindVideoTab').focus();
};

$('tabs').onclick = e => {
  const b = e.target.closest('[data-filter]');
  if (!b) return;
  const next = b.dataset.filter;
  if (filters[workKind] === next) return;
  filters[workKind] = next;
  pages[workKind] = 1;
  if (typeof onLibraryViewChanged === 'function') onLibraryViewChanged();
  else renderJobs();
};

if ($('exploreBtn')) {
  $('exploreBtn').onclick = () => exploreDirections(null, '');
}
if ($('streamThoughtToggle')) {
  $('streamThoughtToggle').onclick = () => {
    const active = [...streamTasks.values()].filter(s => s.thought);
    if (!active.length) return;
    const nextOpen = !active[active.length - 1].thoughtOpen;
    for (const s of active) {
      s.thoughtOpen = nextOpen;
      s.thoughtManual = true;
    }
    updateStreamBar();
  };
}
if ($('streamStopBtn')) {
  $('streamStopBtn').onclick = () => stopAllStreams();
}
if ($('prevPreview')) {
  $('prevPreview').onclick = () => stepPreview(-1);
}
if ($('nextPreview')) {
  $('nextPreview').onclick = () => stepPreview(1);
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
if ($('exportPitchBtn2')) $('exportPitchBtn2').onclick = () => exportPitchHtml();
if ($('exploreViewSwitch')) {
  $('exploreViewSwitch').onclick = e => {
    const b = e.target.closest('[data-explore-view]');
    if (!b || typeof setExploreView !== 'function') return;
    setExploreView(b.dataset.exploreView, true);
  };
}
if ($('csInspBackdrop')) {
  $('csInspBackdrop').onclick = () => {
    if (typeof closeContactInspector === 'function') closeContactInspector();
  };
}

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
      aspect: creationKind === 'image' ? imageAspect : (imageAspect === 'square' ? 'auto' : imageAspect),
      precision: modelMode,
      ...(creationKind === 'image' ? {} : { quality: videoQuality, include_vo: Boolean(includeVo) }),
      ...refPayload,
      seconds: creationKind === 'image' ? 0 : snapDuration(duration),
      parent: parentId,
      request_id: requestId
    });
    requestId = null;
    rememberJobs([r.job]);
    if (typeof cacheJobs === 'function') cacheJobs([r.job]);
    if (r.job?.id && !jobs.some(x => x.id === r.job.id)) jobs.unshift(r.job);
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
    renderJobs();
    showFormMsg(r.linked ? L('已关联相同的在途任务，无需重复提交。','Linked to the existing job.')
      : L('已提交生成。', 'Submitted for generation.'), 3500);
    syncProduction(true);
    watchJob(r.job, true);
    refresh(false);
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
  if ($('voToggle')) {
    $('voToggle').onclick = () => {
      includeVo = !includeVo;
      localWrite('include-vo', includeVo ? '1' : '0');
      const t = currentTopic();
      if (t) t.includeVo = includeVo;
      paintVoToggle();
      changed();
    };
  }
  if (typeof initJobSearch === 'function') initJobSearch();
  if (typeof initBatchSelect === 'function') initBatchSelect();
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
  const hash = new URLSearchParams(location.hash.slice(1));
  const token = hash.get('activate');
  const shared = hash.get('job');
  if (!token && typeof hydrateFromSnapshot === 'function') hydrateFromSnapshot();
  setStudioMode(studioMode, false);
  if (typeof setExploreView === 'function') setExploreView(exploreView, false);
  renderTopicTray();
  renderJobs();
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
  startEventStream();
}

window.addEventListener('hashchange', () => {
  if (location.hash.startsWith('#activate=') || location.hash.startsWith('#job=')) boot();
});

let lastMobile = isMobileViewport();
let lastResizeWidth = window.innerWidth;
let resizeRaf = 0;
window.addEventListener('resize', () => {
  if (resizeRaf) return;
  resizeRaf = requestAnimationFrame(() => {
    resizeRaf = 0;
    const w = window.innerWidth;
    if (w === lastResizeWidth) return;
    lastResizeWidth = w;
    renderShots();
    if (typeof autoSizePrompt === 'function') autoSizePrompt();
    const nowMobile = isMobileViewport();
    if (nowMobile !== lastMobile) {
      lastMobile = nowMobile;
      if (lastWorkerState !== null) paintWorkerStatus(lastWorkerState);
      renderJobs();
    }
  });
}, { passive: true });

// ---------- SSE Realtime Push (Contract A) + Adaptive Fallback Polling ----------
let pollTimer = null;
let sseSource = null;
let sseConnected = false;
let sseBackoffMs = 1500;
let sseRetryTimer = 0;
let sseDebounceTimer = 0;
let ssePendingRefresh = false;

function isSseHealthy() {
  return Boolean(sseConnected && sseSource && sseSource.readyState === 1);
}

function triggerSseRefresh() {
  if (document.hidden) {
    ssePendingRefresh = true;
    return;
  }
  clearTimeout(sseDebounceTimer);
  sseDebounceTimer = setTimeout(() => {
    sseDebounceTimer = 0;
    if (!document.hidden) refresh(false);
    else ssePendingRefresh = true;
  }, 150);
}

function stopEventStream() {
  clearTimeout(sseRetryTimer);
  sseRetryTimer = 0;
  clearTimeout(sseDebounceTimer);
  sseDebounceTimer = 0;
  if (sseSource) {
    try { sseSource.close(); } catch {}
    sseSource = null;
  }
  sseConnected = false;
}

function startEventStream() {
  if (typeof EventSource !== 'function' || document.hidden) return;
  if (sseSource && sseSource.readyState !== 2) return;
  clearTimeout(sseRetryTimer);
  sseRetryTimer = 0;
  try {
    const es = new EventSource('api/events', { withCredentials: true });
    sseSource = es;
    const markHealthy = () => {
      if (sseSource !== es) return;
      sseConnected = true;
      sseBackoffMs = 1500;
      schedulePoll();
    };
    es.onopen = markHealthy;
    es.addEventListener('ready', markHealthy);
    es.addEventListener('state', ev => {
      if (sseSource !== es) return;
      sseConnected = true;
      sseBackoffMs = 1500;
      let payload = null;
      try { payload = ev?.data ? JSON.parse(ev.data) : null; } catch {}
      if (payload?.reason === 'pack_update') {
        if (window.FeimuStore) window.FeimuStore.emit('packager:update', payload);
        return;
      }
      triggerSseRefresh();
    });
    es.onerror = () => {
      if (sseSource !== es) return;
      sseConnected = false;
      try { es.close(); } catch {}
      sseSource = null;
      schedulePoll();
      if (!document.hidden) {
        clearTimeout(sseRetryTimer);
        const delay = sseBackoffMs;
        sseBackoffMs = Math.min(30000, sseBackoffMs * 2);
        sseRetryTimer = setTimeout(() => {
          sseRetryTimer = 0;
          startEventStream();
        }, delay);
      }
    };
  } catch {
    sseConnected = false;
  }
}

function hasActiveStudioWork() {
  return (
    jobs.some(j => j.state === 'planning' || j.state === 'queued' || j.state === 'running') ||
    streamTasks.size > 0
  );
}

function schedulePoll() {
  clearTimeout(pollTimer);
  const active = hasActiveStudioWork();
  const fastLoopOn = Boolean(
    (typeof activeWatchLoop !== 'undefined' && activeWatchLoop) ||
    (typeof sbState !== 'undefined' && sbState?.pipe?.active)
  );
  const ms = isSseHealthy()
    ? (active ? 30000 : 60000)
    : fastLoopOn
      ? 18000
      : (active ? 5000 : 20000);
  pollTimer = setTimeout(async () => {
    if (!document.hidden) await refresh(!logged);
    schedulePoll();
  }, ms);
}

boot();
schedulePoll();
document.addEventListener('visibilitychange', () => {
  if (!document.hidden) {
    ssePendingRefresh = false;
    startEventStream();
    refresh(!logged).finally(schedulePoll);
  }
});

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

/* Tactile spring sliding pill thumbs for segmented controls (batched read -> write, zero forced reflow) */
(() => {
  const TRACKS = ['#studioModeSwitch', '#kindSeg', '#refUse', '#imageCanvas', '#durationStops', '#workSwitch', '#tabs', '#exploreViewSwitch'];
  const WRAPPERS = ['#desk', '#imageCanvasWrap', '#videoDuration', '#workLibrary', '#exploreStage'];
  const getActive = el =>
    el.querySelector('[aria-selected="true"], [aria-pressed="true"]') ||
    el.querySelector('label:has(:checked)');

  function measureTrack(el, instant) {
    if (!el) return null;
    if (el.hidden || !el.offsetWidth) return { el, kind: 'hide' };
    const active = getActive(el);
    if (!active || !active.offsetWidth) return { el, kind: 'zero' };
    const justRevealed = !el._thumbVisible || !el.classList.contains('hasSlideThumb');
    return {
      el,
      kind: 'show',
      snap: Boolean(instant || justRevealed),
      w: el.clientWidth,
      ax: active.offsetLeft,
      aw: active.offsetWidth
    };
  }

  let clearSnapRaf = 0;
  const snappedEls = new Set();
  function scheduleSnapClear() {
    if (clearSnapRaf || !snappedEls.size) return;
    clearSnapRaf = requestAnimationFrame(() => {
      clearSnapRaf = 0;
      for (const el of snappedEls) el.classList.remove('isThumbInstant');
      snappedEls.clear();
    });
  }

  function applyTrack(m) {
    if (!m) return;
    const { el } = m;
    if (m.kind === 'hide') {
      el._thumbVisible = false;
      return;
    }
    if (m.kind === 'zero') {
      el.style.setProperty('--thumb-o', '0');
      el._thumbVisible = false;
      return;
    }
    el._thumbVisible = true;
    el._thumbW = m.w;
    if (m.snap) {
      el.classList.add('isThumbInstant');
      snappedEls.add(el);
    }
    el.style.setProperty('--thumb-x', `${m.ax}px`);
    el.style.setProperty('--thumb-w', `${m.aw}px`);
    el.style.setProperty('--thumb-o', '1');
    el.classList.add('hasSlideThumb');
  }

  function syncTrack(el, instant) {
    const m = measureTrack(el, instant);
    applyTrack(m);
    scheduleSnapClear();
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
      const plans = [];
      for (const sel of TRACKS) {
        const m = measureTrack(document.querySelector(sel), snap);
        if (m) plans.push(m);
      }
      for (const m of plans) applyTrack(m);
      scheduleSnapClear();
    });
  }

  const ro = typeof ResizeObserver === 'function' ? new ResizeObserver(entries => {
    const plans = [];
    for (const entry of entries) {
      const el = entry.target;
      const w = el.clientWidth;
      if (!w) { el._thumbVisible = false; continue; }
      if (!el._thumbVisible || el._thumbW !== w) {
        const m = measureTrack(el, true);
        if (m) plans.push(m);
      }
    }
    for (const m of plans) applyTrack(m);
    scheduleSnapClear();
  }) : null;

  const mo = new MutationObserver(() => syncAll(false));
  for (const sel of TRACKS) {
    const el = document.querySelector(sel);
    if (!el) continue;
    if (ro) ro.observe(el);
    mo.observe(el, { attributes: true, subtree: true, attributeFilter: ['aria-selected', 'aria-pressed', 'hidden'] });
    el.addEventListener('change', () => syncAll(false));
    el.addEventListener('click', () => syncAll(false));
  }
  for (const sel of WRAPPERS) {
    const wrap = document.querySelector(sel);
    if (wrap) mo.observe(wrap, { attributes: true, attributeFilter: ['hidden', 'data-mode', 'data-kind'] });
  }
  if (document.fonts && document.fonts.ready) {
    document.fonts.ready.then(() => {
      syncAll(true);
      if (typeof autoSizePrompt === 'function') autoSizePrompt();
    });
  }
  window.addEventListener('resize', () => syncAll(true), { passive: true });
  syncAll(true);
})();

if ('serviceWorker' in navigator && (location.protocol === 'https:' || location.hostname === '127.0.0.1' || location.hostname === 'localhost')) {
  window.addEventListener('load', () => {
    navigator.serviceWorker.register('sw.js', { scope: './', updateViaCache: 'none' }).catch(() => {});
  }, { once: true });
}
window.addEventListener('load', () => {
  const prefetchLazyNetwork = () => {
    const conn = navigator.connection;
    if (conn && (conn.saveData || /^(?:slow-2g|2g)$/.test(conn.effectiveType || ''))) return;
    const urls = [
      'css/refine.css?v=clean91',
      'js/modals-lazy.js?v=clean91',
      'js/packager-lazy.js?v=clean91',
      'css/sheet.css?v=clean91',
      'js/explore-sheet.js?v=clean91'
    ];
    urls.forEach((u, idx) => {
      setTimeout(() => {
        fetch(u, { credentials: 'same-origin' }).catch(() => {});
      }, idx * 180);
    });
  };
  setTimeout(() => {
    if (typeof requestIdleCallback === 'function') requestIdleCallback(prefetchLazyNetwork, { timeout: 5000 });
    else prefetchLazyNetwork();
  }, 2500);
}, { once: true });
