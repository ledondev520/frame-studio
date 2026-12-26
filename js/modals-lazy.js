'use strict';

// ---------- Lazy-Loaded Heavy Modals & Pitch HTML Export (clean76) ----------
// Loaded on demand (first click on Refine / Stitch / Archive / Export) or silently during browser idle.

function ensureRefineModal() {
  let modal = $('refineModal');
  if (modal) return modal;
  modal = document.createElement('div');
  modal.id = 'refineModal';
  modal.className = 'previewModal refineModal';
  modal.setAttribute('role', 'dialog');
  modal.setAttribute('aria-modal', 'true');
  modal.setAttribute('aria-labelledby', 'refineModalHeading');
  modal.tabIndex = -1;
  modal.hidden = true;
  modal.innerHTML = `
    <div class="previewBackdrop" aria-hidden="true"></div>
    <div class="previewCard refineCard">
      <div class="playerHead refineHead">
        <strong id="refineModalHeading"></strong>
        <button id="closeRefine" type="button" class="iconCloseBtn"></button>
      </div>
      <div id="refineBody" class="refineBody"></div>
    </div>
  `;
  document.body.append(modal);
  $('closeRefine').append(svgIcon('x', 16));
  $('closeRefine').onclick = () => closeRefineModal();
  modal.addEventListener('click', e => {
    if (e.target === modal || e.target.classList.contains('previewBackdrop')) closeRefineModal();
  });
  return modal;
}

let refineActiveTab = 'upscale';
let refinePresetNote = '';

function _openRefineModalImpl(sourceJob, dirCtx = null, initialTab = '', initialNote = '') {
  if (!sourceJob || sourceJob.state !== 'done' || !sourceJob.media_ready) return;
  const modal = ensureRefineModal();
  refineSourceId = sourceJob.id;
  refineDirCtx = dirCtx || findDirForRefineJob(sourceJob.id);
  const isImg = jobKind(sourceJob) === 'image';
  refinePresetNote = String(initialNote || '').trim();
  refineActiveTab = (!isImg && initialTab === 'packager')
    ? 'packager'
    : initialTab === 'remaster'
      ? 'remaster'
      : 'upscale';
  modal.hidden = false;
  renderRefineModal(sourceJob);
  modal.focus();
  triggerRefinePrewarm();
  if (!isImg && typeof fetchPackagerStatus === 'function') {
    fetchPackagerStatus().then(() => {
      if (isRefineOpen() && refineSourceId === sourceJob.id) renderRefineModal(sourceJob);
    }).catch(() => {});
  }
}

function renderRefineModal(j) {
  if (!j || !isRefineOpen()) return;
  const isImg = jobKind(j) === 'image';
  const pkgStatus = window.FeimuStore?.get('packagerStatus') || null;
  const hasPackager = !isImg && Boolean(pkgStatus?.enabled) && typeof renderPackagerPanel === 'function';
  if (refineActiveTab === 'packager' && !hasPackager) refineActiveTab = 'upscale';

  const card = $('refineModal')?.querySelector('.refineCard');
  if (card) card.classList.toggle('isWide', refineActiveTab === 'packager');

  $('refineModalHeading').textContent = isImg
    ? L('图片精修', 'Refine Image')
    : (hasPackager ? L('成片精修与云端精包装', 'Refine & Cloud Packaging') : L('视频精修', 'Refine Video'));
  $('closeRefine').setAttribute('aria-label', L('关闭', 'Close'));

  const body = $('refineBody');
  body.replaceChildren();

  if (hasPackager) {
    const tabBar = tx('div', '', 'refineModeTabs');
    tabBar.setAttribute('role', 'tablist');
    const tabDefs = [
      ['upscale', L('无损画质精修 (2K/4K)', 'Lossless Upscale')],
      ['remaster', L('高阶模型重拍', 'Pro Remaster')],
      ['packager', L('云端精包装成片', 'Cloud Packager')]
    ];
    for (const [key, label] of tabDefs) {
      const tb = tx('button', label, 'refineModeTab' + (refineActiveTab === key ? ' isActive' : ''));
      tb.type = 'button';
      tb.setAttribute('role', 'tab');
      tb.setAttribute('aria-selected', String(refineActiveTab === key));
      tb.onclick = () => {
        if (refineActiveTab === key) return;
        if (typeof stopPackagerPoll === 'function') stopPackagerPoll();
        refineActiveTab = key;
        renderRefineModal(j);
      };
      tabBar.append(tb);
    }
    body.append(tabBar);
  }

  if (refineActiveTab === 'packager' && hasPackager) {
    const pkgHost = tx('div', '', 'pkgHost');
    body.append(pkgHost);
    renderPackagerPanel(pkgHost, j, pkgStatus);
    return;
  }

  if (typeof buildRefineVisualStage === 'function') {
    body.append(buildRefineVisualStage(j));
  }
  const srcBar = tx('div', '', 'refineSrcBar');
  if (j.media_ready && typeof buildRefineVisualStage !== 'function') {
    const im = document.createElement('img');
    im.src = thumbUrl(j, 'sm');
    im.alt = '';
    im.onerror = () => im.remove();
    srcBar.append(im);
  }
  const srcMeta = tx('div', '', 'refineSrcMeta');
  const titleTxt = (refineDirCtx?.title || j.brief || j.prompt || '').replace(/\s+/g, ' ').trim().slice(0, 36) || L('当前作品', 'Selected Media');
  srcMeta.append(
    tx('strong', titleTxt),
    tx('span', [isImg ? L('图片', 'Image') : L(`${j.total_seconds || j.seconds}秒`, `${j.total_seconds || j.seconds}s`), displayModelName(j.gpu)].filter(Boolean).join(' · '))
  );
  srcBar.append(srcMeta);
  body.append(srcBar);

  const form = document.createElement('form');
  form.className = 'refineForm';
  let chosenMode = refineActiveTab === 'remaster' ? 'remaster' : 'upscale';
  let chosenRes = '2k';

  const optGrid = tx('div', '', 'refineOptGrid');
  const makeOpt = (val, title, sub) => {
    const btn = tx('button', '', 'refineOpt' + (chosenMode === val ? ' isSelected' : ''));
    btn.type = 'button';
    btn.dataset.mode = val;
    btn.append(tx('span', title, 'refineOptTitle'), tx('span', sub, 'refineOptSub'));
    btn.onclick = () => {
      chosenMode = val;
      refineActiveTab = val;
      for (const el of optGrid.querySelectorAll('.refineOpt')) {
        el.classList.toggle('isSelected', el.dataset.mode === chosenMode);
      }
      resRow.hidden = chosenMode !== 'upscale';
      noteWrap.hidden = chosenMode !== 'remaster';
    };
    return btn;
  };

  const upSub = isImg
    ? L('保 100% 原构图与细节', '100% exact frame & detail')
    : L('保原构图、动作与原声', 'Exact frame, motion & audio');
  const reSub = isImg
    ? L('Neon 调优 + Pro 重绘', 'Neon critique + Pro render')
    : L('Neon 调优 + 高阶重拍', 'Neon critique + Pro reshoot');

  optGrid.append(
    makeOpt('upscale', L('无损画质精修', 'Lossless Upscale'), upSub),
    makeOpt('remaster', L('高阶模型重拍', 'Pro Remaster'), reSub)
  );
  if (!hasPackager) form.append(optGrid);

  const resRow = tx('div', '', 'refineResRow');
  resRow.hidden = chosenMode !== 'upscale';
  resRow.setAttribute('role', 'radiogroup');
  resRow.setAttribute('aria-label', L('清晰度档位', 'Output Resolution'));
  const makeResBtn = (val, label, tag) => {
    const b = tx('button', '', 'refineResBtn' + (chosenRes === val ? ' isSelected' : ''));
    b.type = 'button';
    b.dataset.res = val;
    b.setAttribute('aria-pressed', chosenRes === val ? 'true' : 'false');
    b.append(tx('strong', label), tx('span', tag));
    b.onclick = () => {
      chosenRes = val;
      for (const el of resRow.querySelectorAll('.refineResBtn')) {
        const on = el.dataset.res === chosenRes;
        el.classList.toggle('isSelected', on);
        el.setAttribute('aria-pressed', on ? 'true' : 'false');
      }
    };
    return b;
  };
  resRow.append(
    makeResBtn('2k', '2K', L('高清推荐', 'Fast HD')),
    makeResBtn('4k', '4K', L('母版超清', 'Master UHD'))
  );
  form.append(resRow);

  const noteWrap = tx('div', '', 'refineNoteWrap');
  noteWrap.hidden = chosenMode !== 'remaster';
  const noteInput = document.createElement('textarea');
  noteInput.rows = 2;
  noteInput.maxLength = 600;
  if (refinePresetNote) noteInput.value = refinePresetNote;
  noteInput.placeholder = L('可选：精修要求（如五官更贴近参考图、胶片暗部质感）', 'Optional: refinement note (likeness, film contrast)');
  noteWrap.append(noteInput);
  form.append(noteWrap);

  const errEl = tx('p', '', 'refineErr');
  errEl.hidden = true;
  form.append(errEl);

  const foot = tx('div', '', 'refineFoot');
  const cancelBtn = tx('button', L('取消', 'Cancel'), 'ghostBtn');
  cancelBtn.type = 'button';
  cancelBtn.onclick = () => closeRefineModal();
  const goBtn = iconBtn('sparkles', L('开始精修', 'Start Refine'), 'primary', 14);
  goBtn.type = 'submit';
  foot.append(cancelBtn, goBtn);
  form.append(foot);

  form.onsubmit = async e => {
    e.preventDefault();
    if (refineSubmitting) return;
    refineSubmitting = true;
    errEl.hidden = true;
    goBtn.disabled = true;
    goBtn.textContent = chosenMode === 'remaster' ? L('AI 精修策划中…', 'Planning…') : L('提交中…', 'Submitting…');
    try {
      const res = await api('refine', {
        source_job_id: j.id,
        source_watch_token: j.watch_token || jobToken(j.id) || '',
        mode: chosenMode,
        target_res: chosenRes,
        note: chosenMode === 'remaster' ? noteInput.value.trim() : ''
      });
      if (res?.job) {
        rememberJobs([res.job]);
        if (typeof cacheJobs === 'function') cacheJobs([res.job]);
        if (Array.isArray(jobs) && !jobs.some(x => x.id === res.job.id)) {
          jobs.unshift(res.job);
        }
        const targetDir = refineDirCtx || findDirForRefineJob(j.id);
        if (targetDir) {
          const refObj = { id: res.job.id, token: res.job.watch_token || '' };
          if (isImg) targetDir.imageJobs = [...(targetDir.imageJobs || []), refObj];
          else targetDir.videoJobs = [...(targetDir.videoJobs || []), refObj];
          changed();
          if (typeof patchExploreMediaOnly === 'function') patchExploreMediaOnly(targetDir.id);
        }
        closeRefineModal();
        setWorkKind(isImg ? 'image' : 'video', true);
        if (filters[workKind] === 'done') filters[workKind] = 'all';
        pages[workKind] = 1;
        if (typeof renderJobs === 'function') renderJobs();
        const toastMsg = res.summary
          ? L(`已启动精修：${res.summary}`, `Refinement started: ${res.summary}`)
          : L('已启动无损精修', 'Refinement started');
        if (typeof showFloatToast === 'function') showFloatToast(toastMsg, 4800);
        watchJob(res.job);
        refresh(false);
      }
    } catch (err) {
      errEl.textContent = formatUserError(err, '精修提交失败，请重试。', 'Refinement failed. Please retry.');
      errEl.hidden = false;
      goBtn.disabled = false;
      goBtn.replaceChildren(svgIcon('sparkles', 14), document.createTextNode(L('开始精修', 'Start Refine')));
    } finally {
      refineSubmitting = false;
    }
  };

  body.append(form);
}

function ensureStitchModal() {
  let modal = $('stitchModal');
  if (modal) return modal;
  modal = document.createElement('div');
  modal.id = 'stitchModal';
  modal.className = 'previewModal refineModal stitchModal';
  modal.setAttribute('role', 'dialog');
  modal.setAttribute('aria-modal', 'true');
  modal.setAttribute('aria-labelledby', 'stitchModalHeading');
  modal.tabIndex = -1;
  modal.hidden = true;
  modal.innerHTML = `
    <div class="previewBackdrop" aria-hidden="true"></div>
    <div class="previewCard stitchCard">
      <div class="playerHead refineHead">
        <strong id="stitchModalHeading"></strong>
        <button id="closeStitch" type="button" class="iconCloseBtn"></button>
      </div>
      <div id="stitchBody" class="stitchBody"></div>
    </div>
  `;
  document.body.append(modal);
  $('closeStitch').append(svgIcon('x', 16));
  $('closeStitch').onclick = () => closeStitchModal();
  modal.addEventListener('click', e => {
    if (e.target === modal || e.target.classList.contains('previewBackdrop')) closeStitchModal();
  });
  return modal;
}

function _openStitchModalImpl(preselectIds = null, presetTitle = '') {
  const readyVideos = typeof getReadyJobsList === 'function'
    ? getReadyJobsList('video')
    : jobs.filter(j => jobKind(j) === 'video' && j.state === 'done' && j.media_ready);
  const serverReady = Number(typeof jobCounts !== 'undefined' ? jobCounts?.video?.ready : 0) || 0;
  if (Math.max(readyVideos.length, serverReady) < 2) return;
  const readySet = new Set(readyVideos.map(j => j.id));
  if (Array.isArray(preselectIds) && preselectIds.length >= 2) {
    stitchSelected = preselectIds.filter((id, i, arr) => readySet.has(id) && arr.indexOf(id) === i).slice(0, 12);
    stitchPresetTitle = String(presetTitle || '').trim().slice(0, 100);
  } else {
    stitchSelected = stitchSelected.filter(id => readySet.has(id));
    stitchPresetTitle = '';
  }
  const modal = ensureStitchModal();
  modal.hidden = false;
  renderStitchModal();
  if (typeof ensureReadyJobs === 'function') ensureReadyJobs('video', 48, renderStitchModal);
  modal.focus();
}

function renderStitchModal() {
  if (!isStitchOpen()) return;
  $('stitchModalHeading').textContent = L('无损拼片', 'Lossless Stitch');
  $('closeStitch').setAttribute('aria-label', L('关闭', 'Close'));
  const body = $('stitchBody');
  body.replaceChildren();

  const readyVideos = typeof getReadyJobsList === 'function'
    ? getReadyJobsList('video')
    : jobs.filter(j => jobKind(j) === 'video' && j.state === 'done' && j.media_ready);
  const byId = new Map(readyVideos.map(j => [j.id, j]));
  stitchSelected = stitchSelected.filter(id => byId.has(id));

  const seqWrap = tx('div', '', 'stitchSeq');
  if (!stitchSelected.length) {
    seqWrap.append(tx('span', L('按播放顺序点选 2–12 段视频', 'Tap 2–12 clips in playback order'), 'stitchSeqHint'));
  } else {
    stitchSelected.forEach((id, idx) => {
      const j = byId.get(id);
      const pill = tx('div', '', 'stitchSeqItem');
      pill.append(tx('b', String(idx + 1).padStart(2, '0')));
      const im = document.createElement('img');
      im.src = thumbUrl(j, 'sm');
      im.alt = '';
      im.onerror = () => im.remove();
      pill.append(im);
      const title = (j.brief || j.prompt || '').replace(/\s+/g, ' ').trim().slice(0, 12) || L(`片段 ${idx + 1}`, `Clip ${idx + 1}`);
      pill.append(tx('span', title, 'stitchSeqTxt'));
      if (idx > 0) {
        const up = tx('button', '', 'stitchMiniBtn');
        up.type = 'button';
        up.title = L('前移', 'Move left');
        up.append(svgIcon('chevronLeft', 12));
        up.onclick = () => { [stitchSelected[idx - 1], stitchSelected[idx]] = [stitchSelected[idx], stitchSelected[idx - 1]]; renderStitchModal(); };
        pill.append(up);
      }
      if (idx < stitchSelected.length - 1) {
        const dn = tx('button', '', 'stitchMiniBtn');
        dn.type = 'button';
        dn.title = L('后移', 'Move right');
        dn.append(svgIcon('chevronRight', 12));
        dn.onclick = () => { [stitchSelected[idx + 1], stitchSelected[idx]] = [stitchSelected[idx], stitchSelected[idx + 1]]; renderStitchModal(); };
        pill.append(dn);
      }
      const rm = tx('button', '', 'stitchMiniBtn');
      rm.type = 'button';
      rm.title = L('移除', 'Remove');
      rm.append(svgIcon('x', 12));
      rm.onclick = () => { stitchSelected.splice(idx, 1); renderStitchModal(); };
      pill.append(rm);
      seqWrap.append(pill);
    });
  }
  body.append(seqWrap);

  const grid = tx('div', '', 'stitchGrid');
  for (const j of readyVideos.slice(0, 36)) {
    const orderIdx = stitchSelected.indexOf(j.id);
    const tile = tx('button', '', 'stitchTile' + (orderIdx >= 0 ? ' isSelected' : ''));
    tile.type = 'button';
    const thumbWrap = tx('div', '', 'stitchThumbWrap');
    const im = document.createElement('img');
    im.src = thumbUrl(j, 'sm');
    im.alt = '';
    im.loading = 'lazy';
    im.onerror = () => im.remove();
    thumbWrap.append(im);
    if (orderIdx >= 0) thumbWrap.append(tx('span', String(orderIdx + 1), 'stitchOrderBadge'));
    thumbWrap.append(tx('span', `${j.total_seconds || j.seconds || 0}s`, 'stitchDurBadge'));
    const cap = tx('span', (j.brief || j.prompt || '').replace(/\s+/g, ' ').trim().slice(0, 26) || j.id.slice(0, 6), 'stitchTileTitle');
    tile.append(thumbWrap, cap);
    tile.onclick = () => {
      const i = stitchSelected.indexOf(j.id);
      if (i >= 0) stitchSelected.splice(i, 1);
      else if (stitchSelected.length < 12) stitchSelected.push(j.id);
      renderStitchModal();
    };
    grid.append(tile);
  }
  body.append(grid);

  const optRow = tx('div', '', 'stitchOptRow');
  const titleInp = document.createElement('input');
  titleInp.type = 'text';
  titleInp.maxLength = 120;
  titleInp.className = 'stitchTitleInp';
  titleInp.value = stitchPresetTitle || '';
  titleInp.placeholder = L('可选：成片标题', 'Optional: stitched title');
  titleInp.oninput = () => { stitchPresetTitle = titleInp.value; };
  const xfLabel = document.createElement('label');
  xfLabel.className = 'stitchXfToggle';
  const xfChk = document.createElement('input');
  xfChk.type = 'checkbox';
  xfChk.checked = stitchCrossfade;
  xfChk.onchange = () => { stitchCrossfade = xfChk.checked; };
  xfLabel.append(xfChk, tx('span', L('平滑转场', 'Crossfade')));
  optRow.append(titleInp, xfLabel);
  body.append(optRow);

  const errEl = tx('p', '', 'refineErr');
  errEl.hidden = true;
  body.append(errEl);

  const totalSec = stitchSelected.reduce((acc, id) => acc + (Number(byId.get(id)?.total_seconds || byId.get(id)?.seconds) || 0), 0);
  const foot = tx('div', '', 'refineFoot');
  const cancelBtn = tx('button', L('取消', 'Cancel'), 'ghostBtn');
  cancelBtn.type = 'button';
  cancelBtn.onclick = () => closeStitchModal();
  const goBtn = iconBtn(
    'film',
    stitchSelected.length >= 2 ? L(`开始拼片（${stitchSelected.length} 段 · ${totalSec}s）`, `Stitch (${stitchSelected.length} · ${totalSec}s)`) : L('至少选 2 段', 'Select 2+'),
    'primary',
    14
  );
  goBtn.type = 'button';
  goBtn.disabled = stitchSelected.length < 2 || stitchSubmitting;
  goBtn.onclick = async () => {
    if (stitchSelected.length < 2 || stitchSubmitting) return;
    stitchSubmitting = true;
    errEl.hidden = true;
    goBtn.disabled = true;
    goBtn.textContent = L('无损拼片中…', 'Stitching…');
    try {
      const tokens = {};
      for (const id of stitchSelected) {
        const jj = byId.get(id);
        const tok = jj?.watch_token || jobToken(id);
        if (tok) tokens[id] = tok;
      }
      const res = await api('stitch', {
        job_ids: stitchSelected,
        tokens,
        title: titleInp.value.trim(),
        crossfade: stitchCrossfade
      });
      if (res?.job) {
        rememberJobs([res.job]);
        stitchSelected = [];
        closeStitchModal();
        setWorkKind('video', true);
        filters.video = 'all';
        pages.video = 1;
        const mTxt = res.stitch?.mode === 'stream_copy' ? L('无损直拼完成', 'Lossless stitch ready') : L('拼片完成', 'Stitched video ready');
        if (typeof showFloatToast === 'function') showFloatToast(`${mTxt}（${res.job.seconds}s）`, 4500);
        await refresh();
        if (typeof openPreview === 'function') openPreview(res.job);
      }
    } catch (err) {
      errEl.textContent = formatUserError(err, '拼片失败，请重试。', 'Stitch failed. Please retry.');
      errEl.hidden = false;
      goBtn.disabled = false;
      goBtn.replaceChildren(svgIcon('film', 14), document.createTextNode(L(`开始拼片（${stitchSelected.length} 段 · ${totalSec}s）`, `Stitch (${stitchSelected.length} · ${totalSec}s)`)));
    } finally {
      stitchSubmitting = false;
    }
  };
  foot.append(cancelBtn, goBtn);
  body.append(foot);
}

function ensureArchiveModal() {
  let modal = $('archiveModal');
  if (modal) return modal;
  modal = document.createElement('div');
  modal.id = 'archiveModal';
  modal.className = 'previewModal refineModal archiveModal';
  modal.setAttribute('role', 'dialog');
  modal.setAttribute('aria-modal', 'true');
  modal.setAttribute('aria-labelledby', 'archiveModalHeading');
  modal.tabIndex = -1;
  modal.hidden = true;
  modal.innerHTML = `
    <div class="previewBackdrop" aria-hidden="true"></div>
    <div class="previewCard refineCard archiveCard">
      <div class="playerHead refineHead">
        <strong id="archiveModalHeading"></strong>
        <button id="closeArchive" type="button" class="iconCloseBtn"></button>
      </div>
      <div id="archiveBody" class="refineBody archiveBody"></div>
    </div>
  `;
  document.body.append(modal);
  $('closeArchive').append(svgIcon('x', 16));
  $('closeArchive').onclick = () => closeArchiveModal();
  modal.addEventListener('click', e => {
    if (e.target === modal || e.target.classList.contains('previewBackdrop')) closeArchiveModal();
  });
  return modal;
}

async function _openArchiveModalImpl() {
  const modal = ensureArchiveModal();
  $('archiveModalHeading').textContent = L('已归档作品', 'Archived Works');
  $('closeArchive').setAttribute('aria-label', L('关闭', 'Close'));
  const body = $('archiveBody');
  body.replaceChildren(tx('p', L('加载中…', 'Loading…'), 'statusLine'));
  modal.hidden = false;
  modal.focus();
  try {
    const r = await api('jobs/archived');
    const list = Array.isArray(r?.jobs) ? r.jobs : [];
    archivedCount = list.length;
    syncArchiveEntryBtn();
    body.replaceChildren();
    if (!list.length) {
      body.append(tx('p', L('暂无归档记录', 'No archived items'), 'statusLine'));
      return;
    }
    const wrap = tx('div', '', 'archiveList');
    for (const j of list) {
      const row = tx('div', '', 'archiveRow');
      const meta = tx('div', '', 'archiveRowMeta');
      const title = (j.brief || j.prompt || j.id).replace(/\s+/g, ' ').trim();
      meta.append(tx('strong', title.slice(0, 60)), tx('span', `${jobKind(j) === 'image' ? L('图片', 'Image') : L('视频', 'Video')} · ${stateLabel(j.state)} · ${detailDate(j.created)}`));
      const btn = tx('button', L('恢复', 'Restore'), 'actBtn');
      btn.type = 'button';
      btn.onclick = async () => {
        btn.disabled = true;
        await archiveJob(j, false);
        row.remove();
        if (!wrap.childElementCount) body.replaceChildren(tx('p', L('已全部恢复', 'All restored'), 'statusLine'));
      };
      row.append(meta, btn);
      wrap.append(row);
    }
    body.append(wrap);
  } catch (e) {
    body.replaceChildren(tx('p', formatUserError(e, '加载归档失败', 'Could not load archived items'), 'statusLine statusWarn'));
  }
}

function escapeHtml(str) {
  return String(str || '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

async function fetchImageAsDataUrl(url, jobId = '') {
  if (jobId) {
    const domImg = document.querySelector(`.mediaThumbBtn img[data-job-id="${jobId}"]`);
    if (domImg && domImg.complete && domImg.naturalWidth > 0) {
      const fast = imgToJpegDataUrl(domImg, 1280);
      if (fast) return fast;
    }
  }
  const ctrl = new AbortController();
  const t = setTimeout(() => ctrl.abort(), 10000);
  try {
    const res = await fetch(url, { credentials: 'same-origin', signal: ctrl.signal });
    if (!res.ok) return '';
    const blob = await res.blob();
    const compact = await makeThumbDataUrl(blob, 1280);
    if (compact) return compact;
    return await new Promise(resolve => {
      const fr = new FileReader();
      fr.onload = () => resolve(typeof fr.result === 'string' ? fr.result : '');
      fr.onerror = () => resolve('');
      fr.readAsDataURL(blob);
    });
  } catch {
    return '';
  } finally {
    clearTimeout(t);
  }
}

function downloadTextFile(filename, text, mime = 'text/plain;charset=utf-8') {
  const blob = new Blob([text], { type: mime });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = filename;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 2500);
}

async function _exportPitchHtmlImpl() {
  const topic = currentTopic();
  if (!topic.directions.length) {
    showFormMsg(L('先发散出至少一个创意方向，再导出提案。', 'Generate at least one creative angle before exporting.'), 3500);
    return;
  }
  const initStarred = topic.directions.filter(d => d.starred).length;
  paintExportPitchBtns(initStarred, true);
  showFormMsg(L('正在打包视觉提案页…', 'Packaging visual pitch deck…'));
  try {
    const starred = topic.directions.filter(d => d.starred);
    const chosen = starred.length ? starred : topic.directions;
    const dirMap = new Map(topic.directions.map(d => [d.id, d]));

    const imgTargets = new Map();
    for (const d of chosen) {
      for (const ref of d.imageJobs || []) {
        const j = findJobById(ref.id);
        if (!j || j.state !== 'done' || !j.media_ready || imgTargets.has(j.id)) continue;
        imgTargets.set(j.id, j);
      }
    }
    const dataUrlMap = new Map();
    const pendingJobs = [...imgTargets.values()];
    if (pendingJobs.length) {
      let curIdx = 0;
      const workers = Math.min(5, pendingJobs.length);
      await Promise.all(Array.from({ length: workers }, async () => {
        while (curIdx < pendingJobs.length) {
          const j = pendingJobs[curIdx++];
          dataUrlMap.set(j.id, await fetchImageAsDataUrl(thumbUrl(j, 'lg'), j.id));
        }
      }));
    }

    const sectionsHtml = [];
    for (let i = 0; i < chosen.length; i++) {
      const d = chosen[i];
      const parent = d.parentId ? dirMap.get(d.parentId) : null;
      const imgsHtml = [];
      for (const ref of d.imageJobs || []) {
        const j = findJobById(ref.id);
        if (!j || j.state !== 'done' || !j.media_ready) continue;
        const abs = new URL(mediaUrl(j), location.href).href;
        const dataUrl = dataUrlMap.get(j.id) || '';
        imgsHtml.push(`<figure class="frame"><img src="${escapeHtml(dataUrl || abs)}" alt="${escapeHtml(d.title)} ${L('概念帧', 'concept frame')}"><figcaption>${L('视觉概念帧', 'Visual Concept Frame')}</figcaption></figure>`);
      }
      const vidsHtml = [];
      for (const ref of d.videoJobs || []) {
        const j = findJobById(ref.id);
        if (!j || j.state !== 'done' || !j.media_ready) continue;
        const abs = new URL(mediaUrl(j), location.href).href;
        const dlHref = abs + (abs.includes('?') ? '&' : '?') + 'download=1';
        vidsHtml.push(`<div class="videoCard"><video controls playsinline preload="metadata" src="${escapeHtml(abs)}"></video><div class="videoFoot"><span>${L(`${j.seconds || d.recommended_seconds} 秒动态概念样片`, `${j.seconds || d.recommended_seconds}s Concept Reel`)}</span><a href="${escapeHtml(dlHref)}" download="${escapeHtml(mediaDownloadName(j))}" target="_blank" rel="noopener">${L('打开 / 下载原片', 'Open / Download HD')}</a></div></div>`);
      }

      sectionsHtml.push(`
        <article class="card">
          <div class="cardTop">
            <span class="num">${String(i + 1).padStart(2, '0')}</span>
            <span class="pill">${escapeHtml(d.tag || L('破局方向', 'Angle'))}</span>
            <span class="sec">${L(`${d.recommended_seconds || 15}s 建议样片`, `${d.recommended_seconds || 15}s reel`)}</span>
            ${parent ? `<span class="crumb">${L('延展自：', 'Branched from: ')}${escapeHtml(parent.title)}</span>` : ''}
          </div>
          <h2>${escapeHtml(d.title)}</h2>
          ${d.why_unexpected ? `<p class="why">${escapeHtml(d.why_unexpected)}</p>` : ''}
          <div class="grid2">
            <div class="box"><h3>${L('标志性视觉画面', 'Key Visual Frame')}</h3><p>${escapeHtml(d.visual_metaphor)}</p></div>
            ${d.hook_line ? `<div class="box"><h3>${L('开场 5 秒旁白 / 金句', 'Opening 5s Hook / Line')}</h3><p class="quote">${L(`“${escapeHtml(d.hook_line)}”`, `"${escapeHtml(d.hook_line)}"`)}</p></div>` : ''}
          </div>
          ${imgsHtml.length ? `<div class="mediaGrid">${imgsHtml.join('')}</div>` : ''}
          ${vidsHtml.length ? `<div class="videoList">${vidsHtml.join('')}</div>` : ''}
        </article>
      `);
    }

    const title = topicDisplayTitle(topic);
    const today = new Intl.DateTimeFormat(lang === 'en' ? 'en-US' : 'zh-CN', { year: 'numeric', month: '2-digit', day: '2-digit' }).format(new Date());
    const lightExport = theme === 'light';
    const exportVars = lightExport
      ? `:root{--bg:#f4f5ef;--panel:#fcfcf9;--box:#edf0e5;--line:#d6ddd0;--hdr-bg:#fcfcf9;--hdr-line:#d6ddd0;--ink:#182018;--why:#4c5a4b;--dim:#687667;--accent:#2a4a1a;--accent-ink:#f7fcee;--pill-bg:rgba(42,74,26,0.09);--pill-line:rgba(42,74,26,0.22);--quote:#182018;--media-bg:#edf0e5;}`
      : `:root{--bg:#111311;--panel:#181c18;--box:#141814;--line:#2a3229;--hdr-bg:#181c18;--hdr-line:#2a3229;--ink:#f0f2ea;--why:#a0ab9d;--dim:#788475;--accent:#d4f08c;--accent-ink:#16210c;--pill-bg:rgba(212,240,140,0.12);--pill-line:rgba(212,240,140,0.28);--quote:#f0f2ea;--media-bg:#0c0e0c;}`;
    const html = `<!doctype html>
<html lang="${lang === 'en' ? 'en' : 'zh-CN'}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>${escapeHtml(title)} · ${L('创意视觉提案', 'Creative Pitch Deck')}</title>
<style>
  ${exportVars}
  *{box-sizing:border-box}
  body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.68 -apple-system,BlinkMacSystemFont,"PingFang SC","Noto Sans CJK SC",sans-serif;padding:32px 20px 64px}
  main{max-width:960px;margin:0 auto;display:grid;gap:22px}
  header{border:1px solid var(--hdr-line);border-radius:16px;padding:28px 30px;background:var(--hdr-bg)}
  .kicker{font-size:12px;letter-spacing:.12em;color:var(--accent);text-transform:uppercase;margin-bottom:8px}
  h1{margin:0 0 10px;font-size:32px;line-height:1.25;font-family:"Songti SC","Noto Serif CJK SC",Georgia,serif}
  .meta{color:var(--dim);font-size:13px}
  .diag{margin-top:16px;padding:14px 16px;border-radius:10px;background:var(--box);border-left:3px solid var(--accent)}
  .diag b{display:block;font-size:12px;color:var(--accent);margin-bottom:4px}
  .card{border:1px solid var(--line);border-radius:14px;background:var(--panel);padding:24px 26px;break-inside:avoid}
  .cardTop{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:10px}
  .num{font:12px ui-monospace,monospace;color:var(--accent-ink);background:var(--accent);padding:2px 8px;border-radius:6px;font-weight:700}
  .pill{font-size:12px;color:var(--accent);background:var(--pill-bg);border:1px solid var(--pill-line);padding:2px 9px;border-radius:999px}
  .sec,.crumb{font-size:12px;color:var(--dim)}
  .card h2{margin:0 0 8px;font-size:22px;line-height:1.35}
  .why{margin:0 0 14px;color:var(--why)}
  .grid2{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:12px}
  .box{background:var(--box);border:1px solid var(--line);border-radius:10px;padding:12px 14px}
  .box h3{margin:0 0 4px;font-size:12px;color:var(--dim);font-weight:600}
  .box p{margin:0;font-size:14px}
  .quote{color:var(--quote);font-style:italic}
  .mediaGrid{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:12px;margin-top:16px}
  .frame{margin:0;border:1px solid var(--line);border-radius:10px;overflow:hidden;background:var(--media-bg)}
  .frame img{width:100%;display:block;aspect-ratio:16/10;object-fit:cover}
  .frame figcaption{padding:7px 10px;font-size:12px;color:var(--dim)}
  .videoList{display:grid;gap:12px;margin-top:14px}
  .videoCard{border:1px solid var(--line);border-radius:10px;overflow:hidden;background:var(--media-bg)}
  .videoCard video{width:100%;max-height:420px;display:block;background:#000}
  .videoFoot{display:flex;justify-content:space-between;align-items:center;padding:8px 12px;font-size:12.5px;color:var(--dim)}
  .videoFoot a{color:var(--accent);text-decoration:none}
  footer{text-align:center;color:var(--dim);font-size:12px;margin-top:10px}
  @media print{
    body{background:#fff;color:#111;padding:0}
    header,.card,.box,.diag,.frame{background:#fff!important;color:#111!important;border-color:#d5dbd3!important}
    .why,.meta,.sec,.crumb,.frame figcaption{color:#444!important}
    .pill,.num{background:#1f2d11!important;color:#fff!important}
    .quote{color:#1f2d11!important}
  }
</style>
</head>
<body>
<main>
  <header>
    <div class="kicker">${L('飞幕 FRAME · 商业创意与视觉提案', 'FRAME · CREATIVE & VISUAL PITCH')}</div>
    <h1>${escapeHtml(title)}</h1>
    <div class="meta">${L(`提案日期：${escapeHtml(today)} · 共 ${chosen.length} 套精选创意方向${topic.styleAnchor ? ' · 视觉基调：' + escapeHtml(topic.styleAnchor) : ''}`, `Date: ${escapeHtml(today)} · ${chosen.length} curated creative angles${topic.styleAnchor ? ' · Tone: ' + escapeHtml(topic.styleAnchor) : ''}`)}</div>
    ${topic.diagnosis ? `<div class="diag"><b>${L('策略破局诊断', 'Strategic Diagnosis')}</b>${escapeHtml(topic.diagnosis)}</div>` : ''}
  </header>
  ${sectionsHtml.join('\n')}
  <footer>${L('由飞幕（Frame）商业创意工作台生成 · 可直接浏览器打印为 PDF 交付客户', 'Generated by Frame Studio · Print directly to PDF from your browser')}</footer>
</main>
</body>
</html>`;

    const safeName = (title.replace(/[\\/:*?"<>|]/g, '_') || L('飞幕创意提案', 'frame-pitch')) + L('_商业提案.html', '_pitch.html');
    downloadTextFile(safeName, html, 'text/html;charset=utf-8');
    showFormMsg(L(`已导出甲方提案页（含 ${chosen.length} 个创意方向与离线概念图），可直接发给客户或打印为 PDF。`, `Exported pitch deck (${chosen.length} angles with offline concept frames). Ready to share or print to PDF.`), 5500);
  } catch (e) {
    showFormMsg(L('导出提案页失败：', 'Export failed: ') + formatUserError(e, '请重试', 'please retry'), 5000);
  } finally {
    paintExportPitchBtns(topic.directions.filter(d => d.starred).length, false);
  }
}
