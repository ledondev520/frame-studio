'use strict';

// ---------- True Refinement UI (Route B: Lossless 1080p/4K Upscale; Route A: Neon + Pro Remaster) ----------
let refineSourceId = '';
let refineDirCtx = null;
let refineSubmitting = false;
let lastRefinePrewarmAt = 0;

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
  const btn = iconBtn('sparkles', L('精修', 'Refine'), 'actBtn refineActBtn', 13);
  btn.type = 'button';
  btn.title = L('无损画质精修 / 高阶模型重拍', 'Lossless upscale or Pro-model remaster');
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
      btn.replaceChildren(svgIcon('sparkles', 14), document.createTextNode(L('精修', 'Refine')));
      btn.title = L('无损画质精修 / 高阶模型重拍', 'Lossless upscale or Pro-model remaster');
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

function isRefineOpen() {
  const m = $('refineModal');
  return Boolean(m && !m.hidden);
}

function closeRefineModal() {
  const m = $('refineModal');
  if (!m) return;
  m.hidden = true;
  refineSourceId = '';
  refineDirCtx = null;
}

function openRefineModal(sourceJob, dirCtx = null) {
  if (!sourceJob || sourceJob.state !== 'done' || !sourceJob.media_ready) return;
  const modal = ensureRefineModal();
  refineSourceId = sourceJob.id;
  refineDirCtx = dirCtx || findDirForRefineJob(sourceJob.id);
  modal.hidden = false;
  renderRefineModal(sourceJob);
  modal.focus();
  triggerRefinePrewarm();
}

function renderRefineModal(j) {
  if (!j || !isRefineOpen()) return;
  const isImg = jobKind(j) === 'image';
  $('refineModalHeading').textContent = isImg ? L('图片精修', 'Refine Image') : L('视频精修', 'Refine Video');
  $('closeRefine').setAttribute('aria-label', L('关闭', 'Close'));

  const body = $('refineBody');
  body.replaceChildren();

  const srcBar = tx('div', '', 'refineSrcBar');
  if (j.media_ready) {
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
  let chosenMode = 'upscale';
  let chosenRes = '2k';

  const optGrid = tx('div', '', 'refineOptGrid');
  const makeOpt = (val, title, sub) => {
    const btn = tx('button', '', 'refineOpt' + (chosenMode === val ? ' isSelected' : ''));
    btn.type = 'button';
    btn.dataset.mode = val;
    btn.append(tx('span', title, 'refineOptTitle'), tx('span', sub, 'refineOptSub'));
    btn.onclick = () => {
      chosenMode = val;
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
  form.append(optGrid);

  const resRow = tx('div', '', 'refineResRow');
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
  noteWrap.hidden = true;
  const noteInput = document.createElement('textarea');
  noteInput.rows = 2;
  noteInput.maxLength = 600;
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
        const targetDir = refineDirCtx || findDirForRefineJob(j.id);
        if (targetDir) {
          const refObj = { id: res.job.id, token: res.job.watch_token || '' };
          if (isImg) targetDir.imageJobs = [...(targetDir.imageJobs || []), refObj];
          else targetDir.videoJobs = [...(targetDir.videoJobs || []), refObj];
          changed();
        }
        closeRefineModal();
        setWorkKind(isImg ? 'image' : 'video', true);
        if (filters[workKind] === 'done') filters[workKind] = 'all';
        pages[workKind] = 1;
        const toastMsg = res.summary
          ? L(`已启动精修：${res.summary}`, `Refinement started: ${res.summary}`)
          : L('已启动无损精修', 'Refinement started');
        if (typeof showFloatToast === 'function') showFloatToast(toastMsg, 4800);
        watchJob(res.job);
        await refresh();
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

function refreshRefineI18n() {
  if (typeof isPreviewOpen === 'function' && isPreviewOpen() && previewJob) {
    const pj = findJobById(previewJob);
    if (pj) syncPreviewRefineBtn(pj);
  }
  if (isRefineOpen() && refineSourceId) {
    renderRefineModal(findJobById(refineSourceId));
  }
  if (isStitchOpen()) renderStitchModal();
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
  btn.hidden = !show;
  if (!show) return;
  btn.replaceChildren(svgIcon('film', 14), document.createTextNode(L('拼片', 'Stitch')));
  btn.title = L('选择多段视频无损拼接为一条长片', 'Losslessly stitch multiple clips into one video');
  btn.onclick = () => openStitchModal();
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

function openStitchModal(preselectIds = null, presetTitle = '') {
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

  // Ordered sequence strip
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

  // Selectable video clip grid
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
      hydratedShotsMap.set(j.id, r.job.shots);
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

function isArchiveModalOpen() {
  const m = $('archiveModal');
  return Boolean(m && !m.hidden);
}

function closeArchiveModal() {
  const m = $('archiveModal');
  if (m) m.hidden = true;
}

async function openArchiveModal() {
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
