'use strict';

// ---------- Backend Pagination, Search, Topic & Ready-Pool Hydration (clean73) ----------
let serverPaged = false;
let jobCounts = null;
const pinnedJobsMap = new Map();
const readyPoolCache = { video: [], image: [] };
const readyPoolFetchedAt = { video: 0, image: 0 };
const hydratingTopicIds = new Set();

const remoteView = {
  key: '',
  jobs: [],
  total: 0,
  page: 1,
  totalPages: 1,
  counts: null,
  loading: false
};

const failedDrawerState = {
  key: '',
  jobs: [],
  loading: false
};

let jobsQuerySeq = 0;
let failedQuerySeq = 0;
const pageCache = new Map();
const prefetchInFlight = new Set();
let idlePrefetchTimer = 0;
const PAGE_CACHE_TTL_MS = 30000;
const SNAP_KEY = 'state-snap-v1';

let batchSelectMode = false;
const selectedBatchIds = new Set();

function pageQueryKey(kind, flt, pg, q) {
  return `${kind}|${flt}|${pg}|${q}`;
}

function saveStateSnapshot(d) {
  if (!d || d.unchanged || d.role !== 'owner' || !Array.isArray(d.jobs)) return;
  try {
    const slimJob = j => ({
      id: j.id,
      kind: j.kind,
      precision: j.precision,
      state: j.state,
      progress: j.progress,
      message: j.message,
      created: j.created,
      updated: j.updated,
      seconds: j.seconds,
      total_seconds: j.total_seconds,
      aspect: j.aspect,
      quality: j.quality,
      renderer: j.renderer,
      gpu: j.gpu,
      brief: (j.brief || j.prompt || '').slice(0, 420),
      note: (j.note || '').slice(0, 200),
      parent: j.parent || '',
      frame: Boolean(j.frame),
      refs: Number(j.refs) || 0,
      retry_flow_image: Boolean(j.retry_flow_image),
      retry_blocked_until: j.retry_blocked_until,
      retry_in_progress: Boolean(j.retry_in_progress),
      media_ready: Boolean(j.media_ready),
      media_ver: j.media_ver || '',
      preview_status: j.preview_status || null,
      watch_token: j.watch_token || '',
      can_upscale: Boolean(j.can_upscale),
      refine_mode: j.refine_mode || '',
      refine_res: j.refine_res || '',
      shots: Array.isArray(j.shots) ? j.shots.map(sh => ({ seconds: sh.seconds || 0, width: sh.width, height: sh.height })) : [],
      shots_slim: Boolean(j.shots?.length)
    });
    localWrite(SNAP_KEY, {
      ts: Date.now(),
      role: d.role,
      paged: Boolean(d.paged),
      job_counts: d.job_counts || null,
      job_totals: d.job_totals || null,
      archived_count: Number(d.archived_count) || 0,
      jobs: d.jobs.slice(0, 20).map(slimJob),
      pinned_jobs: (d.pinned_jobs || []).slice(0, 16).map(slimJob)
    });
  } catch {}
}

function hydrateFromSnapshot() {
  const snap = localRead(SNAP_KEY, null);
  if (!snap || snap.role !== 'owner' || !Array.isArray(snap.jobs) || !snap.jobs.length) return false;
  if (Date.now() - (Number(snap.ts) || 0) > 24 * 3600 * 1000) return false;
  showRole(snap.role);
  serverPaged = Boolean(snap.paged);
  jobCounts = snap.job_counts || null;
  jobTotals = snap.job_totals || null;
  if (typeof archivedCount !== 'undefined') {
    archivedCount = Number(snap.archived_count) || 0;
    if (typeof syncArchiveEntryBtn === 'function') syncArchiveEntryBtn();
  }
  jobs = snap.jobs;
  cacheJobs(jobs);
  cacheJobs(snap.pinned_jobs);
  return true;
}

function cacheJobs(list) {
  if (!Array.isArray(list)) return;
  if (typeof applyHydratedShots === 'function') applyHydratedShots(list);
  for (const j of list) {
    if (!j?.id) continue;
    const prev = pinnedJobsMap.get(j.id);
    if (prev && !prev.shots_slim && j.shots_slim && Array.isArray(prev.shots) && prev.shots.length) {
      j.shots = prev.shots;
      j.shots_slim = false;
    }
    pinnedJobsMap.set(j.id, j);
  }
  if (pinnedJobsMap.size > 400) {
    const excess = pinnedJobsMap.size - 320;
    let i = 0;
    for (const k of pinnedJobsMap.keys()) {
      pinnedJobsMap.delete(k);
      if (++i >= excess) break;
    }
  }
}

function evictCachedJob(id) {
  if (!id) return;
  pinnedJobsMap.delete(id);
  readyPoolCache.video = readyPoolCache.video.filter(x => x.id !== id);
  readyPoolCache.image = readyPoolCache.image.filter(x => x.id !== id);
  remoteView.jobs = remoteView.jobs.filter(x => x.id !== id);
  failedDrawerState.jobs = failedDrawerState.jobs.filter(x => x.id !== id);
}

function findCachedJobById(id) {
  return id ? (pinnedJobsMap.get(id) || null) : null;
}

function currentLibraryQueryKey() {
  const flt = filters[workKind] || 'all';
  const pg = Math.max(1, Number(pages[workKind]) || 1);
  const q = (typeof jobSearchQuery === 'string' ? jobSearchQuery : '').trim();
  return `${workKind}|${flt}|${pg}|${q}`;
}

function needsRemoteLibraryView() {
  if (!serverPaged) return false;
  const flt = filters[workKind] || 'all';
  const pg = Math.max(1, Number(pages[workKind]) || 1);
  const q = (typeof jobSearchQuery === 'string' ? jobSearchQuery : '').trim();
  return pg > 1 || flt !== 'all' || Boolean(q);
}

function failedDrawerKey() {
  const q = (typeof jobSearchQuery === 'string' ? jobSearchQuery : '').trim();
  return `${workKind}|${q}`;
}

function invalidateRemoteLibrary() {
  remoteView.key = '';
  failedDrawerState.key = '';
  readyPoolFetchedAt.video = 0;
  readyPoolFetchedAt.image = 0;
  pageCache.clear();
}

function prefetchJobsPage(targetPage) {
  if (!serverPaged) return;
  const pg = Math.max(2, Number(targetPage) || 2);
  const kindSnap = workKind;
  const flt = filters[kindSnap] || 'all';
  const q = (typeof jobSearchQuery === 'string' ? jobSearchQuery : '').trim();
  const key = pageQueryKey(kindSnap, flt, pg, q);
  const hit = pageCache.get(key);
  if ((hit && Date.now() - hit.ts < PAGE_CACHE_TTL_MS) || prefetchInFlight.has(key)) return;
  prefetchInFlight.add(key);
  const params = new URLSearchParams({ kind: kindSnap, filter: flt, page: String(pg), page_size: String(PAGE_SIZE) });
  if (q) params.set('q', q);
  api('jobs?' + params.toString()).then(r => {
    if (!r || !Array.isArray(r.jobs)) return;
    cacheJobs(r.jobs);
    rememberJobs(r.jobs);
    pageCache.set(key, { ts: Date.now(), data: r });
    if (pageCache.size > 8) pageCache.delete(pageCache.keys().next().value);
  }).catch(() => {}).finally(() => prefetchInFlight.delete(key));
}

function bindPagePrefetch(el, targetPage) {
  if (!el || !targetPage || targetPage < 2) return;
  const go = () => prefetchJobsPage(targetPage);
  el.addEventListener('pointerenter', go, { passive: true });
  el.addEventListener('focus', go, { passive: true });
  el.addEventListener('touchstart', go, { passive: true });
}

function scheduleNextPagePrefetch(targetPage) {
  if (!serverPaged || targetPage < 2) return;
  clearTimeout(idlePrefetchTimer);
  idlePrefetchTimer = setTimeout(() => {
    if (!document.hidden) prefetchJobsPage(targetPage);
  }, 550);
}

async function fetchJobsPage(force = false) {
  if (!serverPaged || !needsRemoteLibraryView()) return;
  const key = currentLibraryQueryKey();
  if (!force && remoteView.key === key && !remoteView.loading) return;
  const cached = !force ? pageCache.get(key) : null;
  if (cached && Date.now() - cached.ts < PAGE_CACHE_TTL_MS) {
    const r = cached.data;
    const list = Array.isArray(r?.jobs) ? r.jobs : [];
    cacheJobs(list);
    remoteView.key = key;
    remoteView.jobs = list;
    remoteView.total = Number(r?.total) || 0;
    remoteView.page = Number(r?.page) || 1;
    remoteView.totalPages = Math.max(1, Number(r?.total_pages) || 1);
    remoteView.counts = r?.counts || null;
    remoteView.loading = false;
    pages[workKind] = remoteView.page;
    if (typeof renderJobs === 'function') renderJobs();
    if (remoteView.page < remoteView.totalPages) scheduleNextPagePrefetch(remoteView.page + 1);
    return;
  }
  const seq = ++jobsQuerySeq;
  const kindSnap = workKind;
  const flt = filters[kindSnap] || 'all';
  const pg = Math.max(1, Number(pages[kindSnap]) || 1);
  const q = (typeof jobSearchQuery === 'string' ? jobSearchQuery : '').trim();
  remoteView.key = key;
  remoteView.loading = true;
  if (typeof renderJobs === 'function') renderJobs();
  try {
    const params = new URLSearchParams({
      kind: kindSnap,
      filter: flt,
      page: String(pg),
      page_size: String(PAGE_SIZE)
    });
    if (q) params.set('q', q);
    const r = await api('jobs?' + params.toString());
    if (seq !== jobsQuerySeq) return;
    const list = Array.isArray(r?.jobs) ? r.jobs : [];
    cacheJobs(list);
    rememberJobs(list);
    pageCache.set(key, { ts: Date.now(), data: r });
    if (pageCache.size > 8) pageCache.delete(pageCache.keys().next().value);
    remoteView.jobs = list;
    remoteView.total = Number(r?.total) || 0;
    remoteView.page = Number(r?.page) || 1;
    remoteView.totalPages = Math.max(1, Number(r?.total_pages) || 1);
    remoteView.counts = r?.counts || null;
    remoteView.loading = false;
    pages[kindSnap] = remoteView.page;
    if (typeof renderJobs === 'function') renderJobs();
    if (remoteView.page < remoteView.totalPages) scheduleNextPagePrefetch(remoteView.page + 1);
  } catch {
    if (seq !== jobsQuerySeq) return;
    remoteView.loading = false;
    remoteView.key = '';
    if (typeof renderJobs === 'function') renderJobs();
  }
}

async function loadFailedDrawerJobs(force = false) {
  if (!serverPaged) return;
  const key = failedDrawerKey();
  if (!force && failedDrawerState.key === key && !failedDrawerState.loading) return;
  const seq = ++failedQuerySeq;
  const kindSnap = workKind;
  const q = (typeof jobSearchQuery === 'string' ? jobSearchQuery : '').trim();
  failedDrawerState.key = key;
  failedDrawerState.loading = true;
  if (typeof renderJobs === 'function') renderJobs();
  try {
    const params = new URLSearchParams({
      kind: kindSnap,
      filter: 'failed',
      page: '1',
      page_size: '40'
    });
    if (q) params.set('q', q);
    const r = await api('jobs?' + params.toString());
    if (seq !== failedQuerySeq) return;
    const list = Array.isArray(r?.jobs) ? r.jobs : [];
    cacheJobs(list);
    rememberJobs(list);
    failedDrawerState.jobs = list;
    failedDrawerState.loading = false;
    if (typeof renderJobs === 'function') renderJobs();
  } catch {
    if (seq !== failedQuerySeq) return;
    failedDrawerState.loading = false;
    failedDrawerState.key = '';
  }
}

function getReadyJobsList(kind) {
  const byId = new Map();
  const push = j => {
    if (j?.id && jobKind(j) === kind && j.state === 'done' && j.media_ready && !byId.has(j.id)) {
      byId.set(j.id, j);
    }
  };
  for (const j of jobs || []) push(j);
  for (const j of readyPoolCache[kind] || []) push(j);
  for (const j of pinnedJobsMap.values()) push(j);
  return [...byId.values()].sort((a, b) => (b.created || 0) - (a.created || 0));
}

async function ensureReadyJobs(kind, limit = 48, onReady = null) {
  if (!serverPaged) return getReadyJobsList(kind);
  const current = getReadyJobsList(kind);
  const expected = Number(jobCounts?.[kind]?.ready) || 0;
  const fresh = Date.now() - (readyPoolFetchedAt[kind] || 0) < 15000;
  if (fresh || (expected > 0 && current.length >= Math.min(expected, limit))) {
    return current;
  }
  try {
    const r = await api(`jobs?kind=${encodeURIComponent(kind)}&filter=ready&page=1&page_size=${Math.min(60, limit)}`);
    const list = Array.isArray(r?.jobs) ? r.jobs : [];
    cacheJobs(list);
    rememberJobs(list);
    readyPoolCache[kind] = list;
    readyPoolFetchedAt[kind] = Date.now();
    if (typeof onReady === 'function') onReady();
  } catch {}
  return getReadyJobsList(kind);
}

async function hydrateTopic(stubTopic) {
  if (!stubTopic?.id || !stubTopic._stub || hydratingTopicIds.has(stubTopic.id)) return;
  hydratingTopicIds.add(stubTopic.id);
  try {
    const r = await api('topics/' + encodeURIComponent(stubTopic.id));
    if (Array.isArray(r?.pinned_jobs) && r.pinned_jobs.length) {
      cacheJobs(r.pinned_jobs);
      rememberJobs(r.pinned_jobs);
    }
    if (r?.topic?.id) {
      const full = newTopic(r.topic);
      const idx = topics.findIndex(x => x.id === full.id);
      if (idx >= 0) {
        const oldThumbs = new Map((topics[idx].refs || []).map(x => [x.id, x.thumb]));
        full.refs = (full.refs || []).map(x => ({ id: x.id, thumb: x.thumb || oldThumbs.get(x.id) || '' }));
        topics[idx] = full;
      }
      if (typeof syncedTopicSigs !== 'undefined' && typeof topicSyncSig === 'function') {
        syncedTopicSigs.set(full.id, topicSyncSig(full));
      }
      TopicStore.persist({ activeId: activeTopicId, topics }).catch(() => {});
      if (activeTopicId === full.id && typeof loadTopicIntoDom === 'function') {
        loadTopicIntoDom(full);
      } else if (typeof renderTopicTray === 'function') {
        renderTopicTray();
      }
    }
  } catch {
    // Keep stub silently; user can re-select to retry
  } finally {
    hydratingTopicIds.delete(stubTopic.id);
  }
}

async function focusRemoteJob(jid) {
  if (!jid) return;
  try {
    const tok = jobToken(jid);
    const qs = tok ? ('?token=' + encodeURIComponent(tok)) : '';
    const r = await api('creation/' + encodeURIComponent(jid) + qs);
    if (r?.job) {
      cacheJobs([r.job]);
      rememberJobs([r.job]);
      const k = jobKind(r.job);
      setWorkKind(k, true);
      if (r.job.state === 'done' && r.job.media_ready && typeof openPreview === 'function') {
        openPreview(r.job);
      }
    }
  } catch {}
}

function onLibraryViewChanged(force = false) {
  if (!serverPaged) {
    if (typeof renderJobs === 'function') renderJobs();
    return;
  }
  if (needsRemoteLibraryView()) {
    fetchJobsPage(force);
  } else if (typeof renderJobs === 'function') {
    renderJobs();
  }
  if (openFailedSections.has(workKind) && (filters[workKind] || 'all') === 'all') {
    loadFailedDrawerJobs(force);
  }
}

function renderRemoteJobsView(c, isImageView, curFilter) {
  if (remoteView.key !== currentLibraryQueryKey() && !remoteView.loading) fetchJobsPage();
  const qCounts = remoteView.counts || jobCounts?.[workKind] || null;
  updateFilterTabs([], qCounts);
  const failTotal = qCounts ? (Number(qCounts.failed) || 0) : 0;
  const fReady = failedDrawerState.key === failedDrawerKey() ? failedDrawerState.jobs : [];
  renderFailedDrawer(fReady, failTotal, failedDrawerState.loading);
  if (remoteView.loading && !remoteView.jobs.length) {
    c.replaceChildren(tx('div', L('加载中…', 'Loading…'), 'empty'));
    renderPager(0, 1, 1, 0, 0);
    return;
  }
  const pageItems = remoteView.jobs || [];
  if (!pageItems.length) {
    c.replaceChildren(tx('div', emptyLibraryText(isImageView, curFilter), 'empty'));
    renderPager(0, 1, 1, 0, 0);
    return;
  }
  const page = Math.min(Math.max(1, remoteView.page || 1), remoteView.totalPages || 1);
  const startIdx = (page - 1) * PAGE_SIZE;
  if (typeof patchJobsInPlace !== 'function' || !patchJobsInPlace(c, pageItems)) {
    c.replaceChildren();
    pageItems.forEach((j, idx) => c.append(buildJobCard(j, idx)));
  }
  renderPager(remoteView.total || pageItems.length, page, remoteView.totalPages || 1, startIdx, pageItems.length);
}

function renderFailedDrawer(failedList, failedTotalOverride = null, loadingFailed = false) {
  const wrap = $('failedWrap');
  if (!wrap) return;
  const curFilter = filters[workKind] || 'all';
  const failTotal = failedTotalOverride !== null ? failedTotalOverride : failedList.length;
  if (curFilter !== 'all' || !failTotal) { wrap.dataset.failSig = ''; wrap.replaceChildren(); return; }
  if (typeof shouldSkipFailedDrawer === 'function' && shouldSkipFailedDrawer(wrap, failedList, failTotal, loadingFailed)) return;
  wrap.replaceChildren();

  const details = document.createElement('details');
  details.className = 'failedFold';
  details.open = openFailedSections.has(workKind);

  const summary = document.createElement('summary');
  summary.className = 'failedSummary';
  const sumLeft = tx('span', L(`未完成 / 失败记录 (${failTotal})`, `Incomplete / Failed (${failTotal})`));
  const sumRight = tx('span', '', 'foldToggleText');
  const paintFoldLabel = () => {
    sumRight.replaceChildren(document.createTextNode(details.open ? L('收起', 'Hide') : L('展开', 'Show')), svgIcon('chevronDown', 13, 'foldChevron'));
  };
  paintFoldLabel();
  summary.append(sumLeft, sumRight);
  details.append(summary);

  const kindSnapshot = workKind;
  details.ontoggle = () => {
    if (details.open) {
      openFailedSections.add(kindSnapshot);
      if (typeof serverPaged !== 'undefined' && serverPaged && !failedList.length && failTotal > 0 && typeof loadFailedDrawerJobs === 'function') loadFailedDrawerJobs();
    } else openFailedSections.delete(kindSnapshot);
    paintFoldLabel();
  };

  const fGrid = tx('div', '', 'jobGrid failedGrid');
  if (loadingFailed && !failedList.length) fGrid.append(tx('p', L('加载中…', 'Loading…'), 'statusLine'));
  else for (const j of failedList) fGrid.append(buildJobCard(j));
  details.append(fGrid);
  wrap.append(details);
}

// ---------- Minimalist Multi-Select Batch Mode (clean74) ----------
function initBatchSelect() {
  const btn = $('batchModeBtn');
  if (!btn) return;
  btn.replaceChildren(svgIcon('checkSquare', 14));
  btn.onclick = () => toggleBatchMode();
}

function toggleBatchMode(force) {
  batchSelectMode = typeof force === 'boolean' ? force : !batchSelectMode;
  if (batchSelectMode && typeof ensureRefineCss === 'function') ensureRefineCss();
  if (!batchSelectMode) selectedBatchIds.clear();
  const lib = $('workLibrary');
  if (lib) lib.dataset.batch = batchSelectMode ? '1' : '0';
  const btn = $('batchModeBtn');
  if (btn) {
    btn.setAttribute('aria-pressed', String(batchSelectMode));
    btn.classList.toggle('isActive', batchSelectMode);
  }
  for (const el of document.querySelectorAll('#workLibrary .job')) {
    const picked = batchSelectMode && selectedBatchIds.has(el.dataset.jobId);
    el.classList.toggle('isBatchPicked', picked);
    const cb = el.querySelector(':scope > .batchCheckBtn');
    if (cb) cb.setAttribute('aria-pressed', String(picked));
  }
  renderBatchBar();
}

function toggleBatchItem(j, cardEl) {
  if (!j?.id || isActiveState(j.state)) return;
  if (selectedBatchIds.has(j.id)) selectedBatchIds.delete(j.id);
  else if (selectedBatchIds.size < 40) selectedBatchIds.add(j.id);
  const picked = selectedBatchIds.has(j.id);
  if (cardEl) {
    cardEl.classList.toggle('isBatchPicked', picked);
    const cb = cardEl.querySelector(':scope > .batchCheckBtn');
    if (cb) cb.setAttribute('aria-pressed', String(picked));
  }
  renderBatchBar();
}

function decorateCardForBatch(card, j) {
  if (!card || !j || isActiveState(j.state)) return;
  const picked = batchSelectMode && selectedBatchIds.has(j.id);
  if (picked) card.classList.add('isBatchPicked');
  const cb = tx('button', '', 'batchCheckBtn');
  cb.type = 'button';
  cb.setAttribute('aria-label', L('选择此作品', 'Select item'));
  cb.setAttribute('aria-pressed', String(picked));
  cb.append(svgIcon('check', 12));
  cb.onclick = e => {
    e.stopPropagation();
    if (!batchSelectMode) toggleBatchMode(true);
    toggleBatchItem(j, card);
  };
  card.prepend(cb);
  card.addEventListener('click', e => {
    if (!batchSelectMode) return;
    if (e.target.closest('button, a, summary, input')) return;
    e.preventDefault();
    toggleBatchItem(j, card);
  });
}

async function runBatchArchive(ids, archived = true) {
  if (!ids.length) return;
  const tokens = {};
  for (const id of ids) {
    const jj = findJobById(id);
    const tok = jj?.watch_token || jobToken(id);
    if (tok) tokens[id] = tok;
  }
  try {
    const res = await api('jobs/archive-batch', { ids, archived, tokens });
    const doneIds = Array.isArray(res?.ids) ? res.ids : ids;
    lastStateEtag = '';
    invalidateRemoteLibrary();
    if (archived) {
      const doneSet = new Set(doneIds);
      jobs = jobs.filter(x => !doneSet.has(x.id));
      for (const id of doneIds) evictCachedJob(id);
      toggleBatchMode(false);
      archivedCount = Math.max(0, (archivedCount || 0) + doneIds.length);
      if (typeof syncArchiveEntryBtn === 'function') syncArchiveEntryBtn();
      onLibraryViewChanged(true);
      if (typeof showUndoToast === 'function') {
        showUndoToast(L(`已归档 ${doneIds.length} 项`, `Archived ${doneIds.length} items`), () => runBatchArchive(doneIds, false));
      }
      refresh(false);
    } else {
      archivedCount = Math.max(0, (archivedCount || 0) - doneIds.length);
      if (typeof syncArchiveEntryBtn === 'function') syncArchiveEntryBtn();
      if (typeof showFloatToast === 'function') showFloatToast(L(`已恢复 ${doneIds.length} 项`, `Restored ${doneIds.length} items`), 2600);
      await refresh(false);
    }
  } catch (e) {
    showJobsMsg(formatUserError(e, '批量归档失败，请重试。', 'Batch archive failed. Please retry.'));
  }
}

function renderBatchBar() {
  let bar = $('batchActionBar');
  const ids = [...selectedBatchIds];
  if (!batchSelectMode || !ids.length) {
    if (bar) bar.hidden = true;
    return;
  }
  if (!bar) {
    bar = tx('div', '', 'batchActionBar');
    bar.id = 'batchActionBar';
    bar.setAttribute('role', 'region');
    bar.setAttribute('aria-label', L('批量操作', 'Batch actions'));
    document.body.append(bar);
  }
  const readyVidIds = ids.filter(id => {
    const jj = findJobById(id);
    return jj && jobKind(jj) === 'video' && jj.state === 'done' && jj.media_ready;
  });
  bar.replaceChildren();
  bar.append(tx('span', L(`已选 ${ids.length}`, `${ids.length} selected`), 'batchCount'));
  if (readyVidIds.length >= 2 && typeof openStitchModal === 'function') {
    const stBtn = iconBtn('film', L(`拼片(${readyVidIds.length})`, `Stitch (${readyVidIds.length})`), 'actBtn actPrimary', 14);
    stBtn.onclick = () => {
      const picked = readyVidIds.slice(0, 12);
      toggleBatchMode(false);
      openStitchModal(picked);
    };
    bar.append(stBtn);
  }
  const arBtn = iconBtn('archive', L('归档', 'Archive'), 'actBtn', 14);
  arBtn.onclick = () => runBatchArchive(ids, true);
  const clrBtn = tx('button', '', 'iconCloseBtn');
  clrBtn.type = 'button';
  clrBtn.title = L('退出多选', 'Exit batch select');
  clrBtn.setAttribute('aria-label', clrBtn.title);
  clrBtn.append(svgIcon('x', 15));
  clrBtn.onclick = () => toggleBatchMode(false);
  bar.append(arBtn, clrBtn);
  bar.hidden = false;
}

// ---------- Cached Date/ETA Formatters & Pager Controls (moved from library.js in clean86) ----------
const _detailDateFmt = { zh: null, en: null };

function detailDate(ts) {
  const n = Number(ts);
  if (!Number.isFinite(n) || n <= 0) return '';
  const k = lang === 'en' ? 'en' : 'zh';
  let fmt = _detailDateFmt[k];
  if (!fmt) {
    fmt = new Intl.DateTimeFormat(k === 'en' ? 'en-US' : 'zh-CN', {
      month: 'numeric',
      day: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
      hour12: false,
      timeZone: 'Asia/Shanghai'
    });
    _detailDateFmt[k] = fmt;
  }
  return fmt.format(new Date(n * 1000));
}

function fmtEta(sec) {
  if (sec >= 60) return L('约 ' + Math.round(sec / 60) + ' 分钟', '~' + Math.round(sec / 60) + 'm');
  return L('约 ' + Math.max(1, Math.round(sec)) + ' 秒', '~' + Math.max(1, Math.round(sec)) + 's');
}

function buildPageItems(page, totalPages) {
  if (totalPages <= 7) return Array.from({ length: totalPages }, (_, i) => i + 1);
  if (page <= 4) return [1, 2, 3, 4, 5, '…', totalPages];
  if (page >= totalPages - 3) return [1, '…', totalPages - 4, totalPages - 3, totalPages - 2, totalPages - 1, totalPages];
  return [1, '…', page - 1, page, page + 1, '…', totalPages];
}

function goToPage(nextPage) {
  pages[workKind] = Math.max(1, Number(nextPage) || 1);
  if (typeof onLibraryViewChanged === 'function') onLibraryViewChanged();
  else renderJobs();
  const anchor = $('workLibrary');
  if (anchor && anchor.getBoundingClientRect().top < 0) anchor.scrollIntoView({ behavior: 'smooth', block: 'start' });
}

let lastPagerSig = '';
function renderPager(totalItems, page, totalPages, startIdx, shownCount) {
  const lib = $('workLibrary');
  const pager = $('jobPager');
  const topPager = $('topPager');
  const info = $('pagerInfo');
  const controls = $('pagerControls');
  const mobile = isMobileViewport();
  const sig = `${lang}|${workKind}|${mobile ? 1 : 0}|${totalItems}|${page}|${totalPages}|${startIdx}|${shownCount}`;
  if (sig === lastPagerSig) return;
  lastPagerSig = sig;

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
    if (page < totalPages && typeof bindPagePrefetch === 'function') bindPagePrefetch(tNext, page + 1);
    topPager.append(tPrev, tText, tNext);
  }

  const isImg = workKind === 'image';
  const unit = isImg ? L('张图片', totalItems === 1 ? 'image' : 'images') : L('个视频', totalItems === 1 ? 'video' : 'videos');
  const shortUnit = isImg ? '张' : '个';
  if (mobile) {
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
  const prev = tx('button', '‹', 'pageBtn');
  prev.type = 'button';
  prev.disabled = page <= 1;
  prev.setAttribute('aria-label', L('上一页', 'Previous page'));
  prev.title = L('上一页', 'Previous page');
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
      else {
        b.onclick = () => goToPage(item);
        if (typeof bindPagePrefetch === 'function') bindPagePrefetch(b, item);
      }
      controls.append(b);
    }
  }

  const next = tx('button', '›', 'pageBtn');
  next.type = 'button';
  next.disabled = page >= totalPages;
  next.setAttribute('aria-label', L('下一页', 'Next page'));
  next.title = L('下一页', 'Next page');
  next.onclick = () => goToPage(page + 1);
  if (page < totalPages && typeof bindPagePrefetch === 'function') bindPagePrefetch(next, page + 1);
  controls.append(next);
}

function emptyLibraryText(isImage, curFilter) {
  if (curFilter === 'active') return L('暂无进行中任务', 'No active jobs');
  if (curFilter === 'done') return isImage ? L('暂无已完成图片', 'No completed images') : L('暂无已完成视频', 'No completed videos');
  if (curFilter === 'failed') return L('暂无待处理或失败记录', 'No failed or attention-needed jobs');
  return isImage ? L('暂无图片', 'No images yet') : L('暂无视频', 'No videos yet');
}
