'use strict';

// ---------- True Refinement UI (Route B: Lossless 1080p/4K Upscale; Route A: Neon + Pro Remaster) ----------
let refineSourceId = '';
let refineDirCtx = null;
let refineSubmitting = false;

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
  if (!btn) return;
  const show = Boolean(j && j.state === 'done' && j.media_ready);
  btn.hidden = !show;
  if (!show) return;
  btn.replaceChildren(svgIcon('sparkles', 14), document.createTextNode(L('精修', 'Refine')));
  btn.title = L('无损画质精修 / 高阶模型重拍', 'Lossless upscale or Pro-model remaster');
  btn.onclick = () => {
    closePreview();
    openRefineModal(j);
  };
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
}

function renderRefineModal(j) {
  if (!j || !isRefineOpen()) return;
  const isImg = jobKind(j) === 'image';
  const canUp = isImg || Boolean(j.can_upscale);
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
  let chosenMode = canUp ? 'upscale' : 'remaster';

  const optGrid = tx('div', '', 'refineOptGrid');
  const makeOpt = (val, title, sub, disabled = false) => {
    const btn = tx('button', '', 'refineOpt' + (chosenMode === val ? ' isSelected' : ''));
    btn.type = 'button';
    btn.dataset.mode = val;
    btn.disabled = disabled;
    btn.append(tx('span', title, 'refineOptTitle'), tx('span', sub, 'refineOptSub'));
    btn.onclick = () => {
      if (disabled) return;
      chosenMode = val;
      for (const el of optGrid.querySelectorAll('.refineOpt')) {
        el.classList.toggle('isSelected', el.dataset.mode === chosenMode);
      }
      noteWrap.hidden = chosenMode !== 'remaster';
    };
    return btn;
  };

  const upSub = isImg
    ? (String(j.gpu || '').startsWith('Flow') ? L('Flow 原生 4K · 保原构图', 'Flow Native 4K · Exact frame') : L('Pro 2K 超分 · 保原构图', 'Pro 2K Upscale · Exact frame'))
    : (canUp ? L('Flow 原生 1080p · 保原声动作', 'Flow Native 1080p · Keep audio') : L('仅支持 Flow 原片', 'Flow originals only'));
  const reSub = isImg
    ? L('Neon 调优 + Nano Banana Pro 4K/2K', 'Neon critique + Pro 4K/2K')
    : L('Neon 导演精调 + Flow 1080p 重拍', 'Neon critique + Flow 1080p');

  optGrid.append(
    makeOpt('upscale', L('无损画质精修', 'Lossless Upscale'), upSub, !canUp),
    makeOpt('remaster', L('高阶模型重拍', 'Pro Remaster'), reSub, false)
  );
  form.append(optGrid);

  const noteWrap = tx('div', '', 'refineNoteWrap');
  noteWrap.hidden = chosenMode !== 'remaster';
  const noteInput = document.createElement('textarea');
  noteInput.rows = 2;
  noteInput.maxLength = 600;
  noteInput.placeholder = L('可选：写一句精修要求（如五官更贴近参考图、胶片暗部质感、动作更舒缓）', 'Optional: refinement note (e.g., tighter likeness, richer film contrast)');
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
}
