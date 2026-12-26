'use strict';

// ---------- True Refinement UI (Route B: Lossless 1080p/4K Upscale; Route A: Neon + Pro Remaster) ----------
let refineSourceId = '';
let refineDirCtx = null;
let refineSubmitting = false;
let lastRefinePrewarmAt = 0;

let _refineCssPromise = null;
function ensureRefineCss() {
  if (document.getElementById('refineLazyCss')) return Promise.resolve();
  if (_refineCssPromise) return _refineCssPromise;
  _refineCssPromise = new Promise(resolve => {
    const lk = document.createElement('link');
    lk.id = 'refineLazyCss';
    lk.rel = 'stylesheet';
    lk.href = 'css/refine.css?v=clean90';
    lk.onload = () => resolve();
    lk.onerror = () => { _refineCssPromise = null; resolve(); };
    document.head.append(lk);
  });
  return _refineCssPromise;
}

let _modalsLazyPromise = null;
function loadModalsLazy() {
  const cssP = ensureRefineCss();
  if (typeof _openRefineModalImpl === 'function' && typeof renderPackagerPanel === 'function') return cssP;
  if (_modalsLazyPromise) return Promise.all([cssP, _modalsLazyPromise]).then(() => {});
  _modalsLazyPromise = Promise.all([
    typeof _openRefineModalImpl === 'function' ? Promise.resolve() : new Promise((resolve, reject) => {
      const s = document.createElement('script');
      s.src = 'js/modals-lazy.js?v=clean90';
      s.async = true;
      s.onload = () => resolve();
      s.onerror = () => reject(new Error('Failed to load modals chunk'));
      document.head.append(s);
    }),
    typeof renderPackagerPanel === 'function' ? Promise.resolve() : new Promise((resolve, reject) => {
      const sp = document.createElement('script');
      sp.src = 'js/packager-lazy.js?v=clean90';
      sp.async = true;
      sp.onload = () => resolve();
      sp.onerror = () => reject(new Error('Failed to load packager chunk'));
      document.head.append(sp);
    })
  ]).catch(err => {
    _modalsLazyPromise = null;
    throw err;
  });
  return Promise.all([cssP, _modalsLazyPromise]).then(() => {});
}

function triggerRefinePrewarm() {
  const now = Date.now();
  if (now - lastRefinePrewarmAt < 60_000) return;
  lastRefinePrewarmAt = now;
  fetch('api/refine/prewarm', {
    credentials: 'same-origin',
    cache: 'no-store',
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: '{}'
  }).catch(() => {});
}

function findDirForRefineJob(jobId) {
  if (!jobId || !Array.isArray(topics)) return null;
  for (const t of topics) {
    for (const d of t?.directions || []) {
      if ((d.videoJobs || []).some(x => x.id === jobId) || (d.imageJobs || []).some(x => x.id === jobId)) return d;
    }
  }
  return null;
}

function refineBtnForJob(j) {
  if (!j || j.state !== 'done' || !j.media_ready) return null;
  const isVid = jobKind(j) === 'video';
  const lbl = isVid ? L('精修 / 包装', 'Refine / Pack') : L('精修', 'Refine');
  const btn = iconBtn('sparkles', lbl, 'actBtn refineActBtn', 13);
  btn.type = 'button';
  btn.title = isVid
    ? L('无损画质精修、高阶重拍或云端精包装成片', 'Lossless upscale, Pro remaster, or cloud packaging')
    : L('无损画质精修 / 高阶模型重拍', 'Lossless upscale or Pro-model remaster');
  btn.onclick = () => openRefineModal(j);
  return btn;
}

function refineTileBtnForJob(j, dir) {
  if (!j || j.state !== 'done' || !j.media_ready) return null;
  const btn = iconBtn('sparkles', L('精修', 'Refine'), 'mediaTileBtn mediaRefineBtn', 11);
  btn.type = 'button';
  btn.title = L('无损画质精修 / 高阶模型重拍', 'Lossless upscale or Pro-model remaster');
  btn.onclick = e => {
    e.stopPropagation();
    openRefineModal(j, dir);
  };
  return btn;
}

function syncPreviewRefineBtn(j) {
  const btn = $('refineFromPreview');
  if (btn) {
    const show = Boolean(j && j.state === 'done' && j.media_ready);
    btn.hidden = !show;
    if (show) {
      const isVid = jobKind(j) === 'video';
      btn.replaceChildren(svgIcon('sparkles', 14), document.createTextNode(isVid ? L('精修 / 包装', 'Refine / Pack') : L('精修', 'Refine')));
      btn.title = isVid
        ? L('无损画质精修、高阶重拍或云端精包装成片', 'Lossless upscale, Pro remaster, or cloud packaging')
        : L('无损画质精修 / 高阶模型重拍', 'Lossless upscale or Pro-model remaster');
      btn.onclick = () => {
        closePreview();
        openRefineModal(j);
      };
    }
  }
  const lf = $('grabLastFramePreview');
  if (lf) {
    const showLf = Boolean(j && j.state === 'done' && j.media_ready && jobKind(j) === 'video');
    lf.hidden = !showLf;
    if (showLf) {
      lf.disabled = false;
      lf.replaceChildren(svgIcon('image', 15));
      const tip = L('抓尾帧设为参考图', 'Grab last frame as ref');
      lf.title = tip;
      lf.setAttribute('aria-label', tip);
      lf.onclick = () => grabLastFrameAsRef(j, lf, true);
    }
  }
}

function isRefineOpen() {
  const m = $('refineModal');
  return Boolean(m && !m.hidden);
}

function closeRefineModal() {
  if (typeof stopPackagerPoll === 'function') stopPackagerPoll();
  const m = $('refineModal');
  if (!m) return;
  m.hidden = true;
  refineSourceId = '';
  refineDirCtx = null;
}

async function openRefineModal(sourceJob, dirCtx = null, initialTab = '', initialNote = '') {
  if (!sourceJob || sourceJob.state !== 'done' || !sourceJob.media_ready) return;
  try {
    await loadModalsLazy();
    if (typeof _openRefineModalImpl === 'function') _openRefineModalImpl(sourceJob, dirCtx, initialTab, initialNote);
  } catch {
    showJobsMsg(L('精修模块加载失败，请重试', 'Could not load refine module. Please retry.'));
  }
}

function refreshRefineI18n() {
  if (typeof isPreviewOpen === 'function' && isPreviewOpen() && previewJob) {
    const pj = findJobById(previewJob);
    if (pj) syncPreviewRefineBtn(pj);
  }
  if (isRefineOpen() && refineSourceId && typeof renderRefineModal === 'function') {
    renderRefineModal(findJobById(refineSourceId));
  }
  if (isStitchOpen() && typeof renderStitchModal === 'function') renderStitchModal();
}

// ---------- Grab Video Last Frame as Reference Image ----------
const grabbingLastFrameIds = new Set();

function lastFrameBtnForJob(j) {
  if (!j || j.state !== 'done' || !j.media_ready || jobKind(j) !== 'video') return null;
  const busy = grabbingLastFrameIds.has(j.id);
  const btn = iconBtn('image', busy ? L('提取中…', 'Grabbing…') : L('抓尾帧', 'Last Frame'), 'actBtn jobSecAct', 13);
  btn.type = 'button';
  btn.disabled = busy;
  btn.title = L('提取该视频最后一帧加入参考图，便于顺拍下一镜', 'Extract last frame as a reference image for the next shot');
  btn.onclick = () => grabLastFrameAsRef(j, btn);
  return btn;
}

async function grabLastFrameAsRef(j, btn = null, fromPreview = false) {
  if (!j || jobKind(j) !== 'video' || !j.media_ready || grabbingLastFrameIds.has(j.id)) return;
  const topic = currentTopic();
  if ((topic.refs || []).length >= 7) {
    const msg = L('当前主题参考图已达 7 张上限，请先移除不需要的图', 'Project already has 7 reference images. Remove one first.');
    if (typeof showFloatToast === 'function') showFloatToast(msg, 4200);
    else showJobsMsg(msg, 4200);
    return;
  }
  grabbingLastFrameIds.add(j.id);
  if (btn) btn.disabled = true;
  try {
    const tok = j.watch_token || jobToken(j.id);
    const data = await api('refs/from-job', { job_id: j.id, ...(tok ? { watch_token: tok } : {}) });
    topic.refs.push({ id: data.id, thumb: data.thumb_data || thumbUrl(j, 'sm') });
    if (fromPreview && typeof closePreview === 'function') closePreview();
    paintRefs();
    paintMode();
    renderTopicTray();
    changed();
    const okMsg = L('已提取尾帧加入参考图，可直接接拍下一镜', 'Last frame added to references for your next shot');
    if (typeof showFloatToast === 'function') showFloatToast(okMsg, 4200);
    else showFormMsg(okMsg, 4200);
    if ($('refBox') && !$('refBox').hidden) {
      $('refBox').scrollIntoView({ behavior: 'smooth', block: 'center' });
    }
  } catch (e) {
    const err = formatUserError(e, '提取尾帧失败，请重试。', 'Could not grab last frame. Please retry.');
    if (typeof showFloatToast === 'function') showFloatToast(err, 4500);
    else showJobsMsg(err, 4500);
  } finally {
    grabbingLastFrameIds.delete(j.id);
    if (btn) btn.disabled = false;
  }
}

// ---------- Multi-Clip Lossless Stitch Modal ----------
let stitchSelected = [];
let stitchCrossfade = false;
let stitchSubmitting = false;

function syncStitchEntryBtn(videoJobs) {
  const btn = $('openStitchBtn');
  if (!btn) return;
  const localReady = (videoJobs || []).filter(j => j.state === 'done' && j.media_ready).length;
  const readyCount = Math.max(localReady, Number(typeof jobCounts !== 'undefined' ? jobCounts?.video?.ready : 0) || 0);
  const show = workKind === 'video' && readyCount >= 2;
  const sig = `${show ? 1 : 0}|${lang}`;
  if (btn.dataset.btnSig === sig) return;
  btn.dataset.btnSig = sig;
  btn.hidden = !show;
  if (!show) return;
  btn.replaceChildren(svgIcon('film', 14), document.createTextNode(L('拼片', 'Stitch')));
  btn.title = L('选择多段视频无损拼接为一条长片', 'Losslessly stitch multiple clips into one video');
  btn.onclick = () => openStitchModal();
}

function isStitchOpen() {
  const m = $('stitchModal');
  return Boolean(m && !m.hidden);
}

function closeStitchModal() {
  const m = $('stitchModal');
  if (!m) return;
  m.hidden = true;
}

let stitchPresetTitle = '';

async function openStitchModal(preselectIds = null, presetTitle = '') {
  try {
    await loadModalsLazy();
    if (typeof _openStitchModalImpl === 'function') _openStitchModalImpl(preselectIds, presetTitle);
  } catch {
    showJobsMsg(L('拼片模块加载失败，请重试', 'Could not load stitch module. Please retry.'));
  }
}

// ---------- Lazy Shot Hydration & In-Place Progress Patching (clean71) ----------
const hydratedShotsMap = new Map();
const hydratingShotIds = new Set();

function applyHydratedShots(list) {
  for (const j of list || []) {
    if (!j?.id || !j.shots_slim) continue;
    const cached = hydratedShotsMap.get(j.id);
    if (cached) {
      j.shots = cached;
      j.shots_slim = false;
    }
  }
}

async function hydrateJobShots(j) {
  if (!j?.id || !j.shots_slim) return;
  if (hydratedShotsMap.has(j.id)) {
    j.shots = hydratedShotsMap.get(j.id);
    j.shots_slim = false;
    return;
  }
  if (hydratingShotIds.has(j.id)) return;
  hydratingShotIds.add(j.id);
  try {
    const tok = j.watch_token || jobToken(j.id);
    const qs = tok ? ('?token=' + encodeURIComponent(tok)) : '';
    const r = await api('creation/' + encodeURIComponent(j.id) + qs);
    if (r?.job?.shots) {
      if (typeof lruSet === 'function') lruSet(hydratedShotsMap, j.id, r.job.shots, 200);
      else hydratedShotsMap.set(j.id, r.job.shots);
      for (const hit of [jobs.find(x => x.id === j.id), typeof findCachedJobById === 'function' ? findCachedJobById(j.id) : null]) {
        if (hit) {
          hit.shots = r.job.shots;
          hit.shots_slim = false;
        }
      }
      j.shots = r.job.shots;
      j.shots_slim = false;
    }
  } catch {
    // Keep silent fallback; user can collapse/reopen to retry
  } finally {
    hydratingShotIds.delete(j.id);
    if (typeof renderJobs === 'function') renderJobs();
  }
}

function jobCardStructSig(j) {
  const isImage = jobKind(j) === 'image';
  const hasPrep = Boolean(j.preparation?.length && !j.sampling?.length && j.state !== 'planning');
  const sNote = typeof safetyJobNote !== 'undefined' ? safetyJobNote.get(j.id) : null;
  const hasDirs = isImage && (currentTopic()?.directions || []).length > 0 ? 1 : 0;
  return [
    j.id,
    j.state,
    j.state === 'failed' ? j.message : '',
    j.retry_blocked_until || 0,
    j.retry_in_progress ? 1 : 0,
    j.recovering ? 1 : 0,
    j.media_ready ? 1 : 0,
    j.media_ver || '',
    j.gpu || '',
    j.brief || j.prompt || '',
    j.note || '',
    j.shots?.length || 0,
    j.shots_slim ? 1 : 0,
    hydratingShotIds.has(j.id) ? 1 : 0,
    j.credits || 0,
    j.frame ? 1 : 0,
    j.refs || 0,
    j.parent || '',
    j.can_upscale ? 1 : 0,
    openShotJobs.has(j.id) ? 1 : 0,
    rerunningJobs.has(j.id) ? 1 : 0,
    lang,
    hasPrep ? 1 : 0,
    hasDirs,
    sNote ? `${sNote.attempt || ''}:${sNote.diagnosis || ''}:${sNote.summary || ''}` : ''
  ].join('\x1f');
}

function shouldSkipFailedDrawer(wrap, failedList, failTotal = failedList.length, loadingFailed = false) {
  const fSig = [workKind, lang, jobSearchQuery, failTotal, loadingFailed ? 1 : 0, openFailedSections.has(workKind) ? 1 : 0, ...failedList.map(jobCardStructSig)].join('\x1e');
  if (wrap.dataset.failSig === fSig && wrap.firstElementChild) return true;
  wrap.dataset.failSig = fSig;
  return false;
}

// ---------- Work Library Search & Soft Archive / Restore (clean72) ----------
let jobSearchQuery = '';
let archivedCount = 0;

function matchesJobQuery(j) {
  const q = jobSearchQuery.trim().toLowerCase();
  if (!q) return true;
  const hay = [j.brief, j.prompt, j.gpu, j.note, j.quality, j.refine_res, j.aspect, j.id].filter(Boolean).join(' ').toLowerCase();
  return q.split(/\s+/).every(tok => hay.includes(tok));
}

function initJobSearch() {
  const wrap = $('jobSearchWrap');
  const btn = $('jobSearchBtn');
  const inp = $('jobSearchInput');
  const clr = $('jobSearchClear');
  if (!wrap || !btn || !inp || !clr) return;
  btn.replaceChildren(svgIcon('search', 14));
  clr.replaceChildren(svgIcon('x', 13));
  const setOpen = open => {
    wrap.dataset.open = open ? '1' : '0';
    inp.hidden = !open;
    clr.hidden = !open || !inp.value;
    if (open) inp.focus();
  };
  btn.onclick = () => {
    const isOpen = wrap.dataset.open === '1';
    if (isOpen && !inp.value.trim()) setOpen(false);
    else setOpen(true);
  };
  const triggerSearch = () => {
    pages[workKind] = 1;
    if (typeof onLibraryViewChanged === 'function') onLibraryViewChanged();
    else if (typeof renderJobs === 'function') renderJobs();
  };
  let timer = 0;
  inp.oninput = () => {
    jobSearchQuery = inp.value;
    clr.hidden = !inp.value;
    clearTimeout(timer);
    timer = setTimeout(triggerSearch, typeof serverPaged !== 'undefined' && serverPaged ? 160 : 90);
  };
  inp.onkeydown = e => {
    if (e.key === 'Escape') {
      e.stopPropagation();
      jobSearchQuery = '';
      inp.value = '';
      setOpen(false);
      triggerSearch();
    }
  };
  clr.onclick = () => {
    jobSearchQuery = '';
    inp.value = '';
    clr.hidden = true;
    triggerSearch();
    inp.focus();
  };
}

function showUndoToast(text, onUndo, ms = 6000) {
  let el = $('floatToast');
  if (!el) {
    el = tx('div', '', 'floatToast');
    el.id = 'floatToast';
    el.setAttribute('role', 'status');
    el.setAttribute('aria-live', 'polite');
    document.body.append(el);
  }
  el.replaceChildren(tx('span', text));
  if (typeof onUndo === 'function') {
    const u = tx('button', L('撤销', 'Undo'), 'floatToastUndo');
    u.type = 'button';
    u.onclick = () => {
      el.hidden = true;
      onUndo();
    };
    el.append(u);
  }
  el.hidden = false;
  clearTimeout(floatToastTimer);
  floatToastTimer = setTimeout(() => { if (el) el.hidden = true; }, ms);
}

function syncArchiveEntryBtn() {
  const btn = $('openArchiveBtn');
  if (!btn) return;
  const show = archivedCount > 0;
  const sig = `${show ? archivedCount : 0}|${lang}`;
  if (btn.dataset.btnSig === sig) return;
  btn.dataset.btnSig = sig;
  btn.hidden = !show;
  if (show) {
    btn.replaceChildren(svgIcon('archive', 13), tx('span', String(archivedCount), 'segCount'));
    const tip = L(`已归档 ${archivedCount} 项（可恢复）`, `${archivedCount} archived (restorable)`);
    btn.title = tip;
    btn.setAttribute('aria-label', tip);
    btn.onclick = () => openArchiveModal();
  }
}

function archiveBtnForJob(j) {
  if (!j || isActiveState(j.state)) return null;
  const b = tx('button', '', 'actBtn iconOnlyBtn jobSecAct archiveActBtn');
  b.type = 'button';
  const tip = L('归档隐藏（可恢复）', 'Archive (restorable)');
  b.title = tip;
  b.setAttribute('aria-label', tip);
  b.append(svgIcon('archive', 14));
  b.onclick = () => archiveJob(j, true);
  return b;
}

async function archiveJob(j, archived = true) {
  if (!j?.id) return;
  const tok = j.watch_token || jobToken(j.id);
  try {
    await api('jobs/archive', { id: j.id, archived, ...(tok ? { watch_token: tok } : {}) });
    lastStateEtag = '';
    if (archived) {
      jobs = jobs.filter(x => x.id !== j.id);
      if (typeof evictCachedJob === 'function') evictCachedJob(j.id);
      if (typeof invalidateRemoteLibrary === 'function') invalidateRemoteLibrary();
      const k = jobKind(j);
      if (typeof jobCounts !== 'undefined' && jobCounts?.[k]) {
        if (isFailedState(j.state)) jobCounts[k].failed = Math.max(0, (jobCounts[k].failed || 0) - 1);
        else {
          jobCounts[k].all = Math.max(0, (jobCounts[k].all || 0) - 1);
          if (j.state === 'done') jobCounts[k].done = Math.max(0, (jobCounts[k].done || 0) - 1);
        }
      }
      archivedCount = Math.max(0, archivedCount + 1);
      syncArchiveEntryBtn();
      if (typeof onLibraryViewChanged === 'function') onLibraryViewChanged(true);
      else renderJobs();
      showUndoToast(L('已归档隐藏', 'Archived'), () => archiveJob(j, false));
      refresh(false);
    } else {
      archivedCount = Math.max(0, archivedCount - 1);
      if (typeof invalidateRemoteLibrary === 'function') invalidateRemoteLibrary();
      syncArchiveEntryBtn();
      if (typeof showFloatToast === 'function') showFloatToast(L('已恢复到作品库', 'Restored to library'), 2600);
      await refresh(false);
    }
  } catch (e) {
    showJobsMsg(formatUserError(e, '归档操作失败，请重试。', 'Archive action failed. Please retry.'));
  }
}

function isArchiveModalOpen() {
  const m = $('archiveModal');
  return Boolean(m && !m.hidden);
}

function closeArchiveModal() {
  const m = $('archiveModal');
  if (m) m.hidden = true;
}

async function openArchiveModal() {
  try {
    await loadModalsLazy();
    if (typeof _openArchiveModalImpl === 'function') return await _openArchiveModalImpl();
  } catch {
    showJobsMsg(L('归档模块加载失败，请重试', 'Could not load archive module. Please retry.'));
  }
}

function patchJobsInPlace(container, pageItems) {
  if (!container || container.children.length !== pageItems.length) return false;
  const sigs = pageItems.map(jobCardStructSig);
  for (let i = 0; i < pageItems.length; i++) {
    const el = container.children[i];
    if (!el || el.dataset.jobId !== pageItems[i].id || el.dataset.structSig !== sigs[i]) return false;
  }
  for (let i = 0; i < pageItems.length; i++) {
    const j = pageItems[i];
    if (!isActiveState(j.state) && !(j.state === 'done' && !j.media_ready)) continue;
    const card = container.children[i];
    const oldLives = [...card.querySelectorAll(':scope > .jobLive')];
    const anchor = oldLives[0] || card.querySelector(':scope > .jobShots, :scope > .jobActions') || null;
    const frag = document.createDocumentFragment();
    if (j.preparation?.length && !j.sampling?.length && j.state !== 'planning') {
      preparationDetail(j.preparation, frag);
    } else {
      const live = buildLiveBox(j);
      if (live) frag.append(live);
    }
    if (anchor && anchor.parentNode === card) card.insertBefore(frag, anchor);
    else card.append(frag);
    for (const old of oldLives) old.remove();
  }
  return true;
}
