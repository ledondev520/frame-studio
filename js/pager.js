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
}

async function fetchJobsPage(force = false) {
  if (!serverPaged || !needsRemoteLibraryView()) return;
  const key = currentLibraryQueryKey();
  if (!force && remoteView.key === key && !remoteView.loading) return;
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
    remoteView.jobs = list;
    remoteView.total = Number(r?.total) || 0;
    remoteView.page = Number(r?.page) || 1;
    remoteView.totalPages = Math.max(1, Number(r?.total_pages) || 1);
    remoteView.counts = r?.counts || null;
    remoteView.loading = false;
    pages[kindSnap] = remoteView.page;
    if (typeof renderJobs === 'function') renderJobs();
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
    for (const j of pageItems) c.append(buildJobCard(j));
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
