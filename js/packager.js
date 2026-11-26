'use strict';

// ---------- Pipeline 1: Pure-Cloud Video Packaging Modal (Public + Admin Drive Sync) ----------
let packagerStatus = { enabled: false, is_admin: false, voices: [], retention_days: 7 };
let packagerStatusLoaded = false;
let packagerItems = [];
let packagerModalSourceId = '';
let packagerActiveId = '';
let packagerPollTimer = null;
let packagerSubmitting = false;

async function syncPackagerState(forceStatus = false) {
  try {
    if (!packagerStatusLoaded || forceStatus) {
      const st = await api('packager/status');
      packagerStatus = {
        enabled: Boolean(st?.enabled),
        is_admin: Boolean(st?.is_admin),
        voices: Array.isArray(st?.voices) ? st.voices : [],
        retention_days: Number(st?.retention_days) || 7
      };
      packagerStatusLoaded = true;
    }
    if (!packagerStatus.enabled) return;
    const ls = await api('packager/list');
    packagerStatus.is_admin = Boolean(ls?.is_admin);
    packagerItems = Array.isArray(ls?.items) ? ls.items : [];
    renderJobs();
  } catch {}
}

function packJobsForSource(sourceId) {
  return packagerItems.filter(x => x.source_job_id === sourceId);
}

function hasActivePackJobs() {
  return packagerItems.some(x => x.status === 'queued' || x.status === 'running');
}

function packagerBtnForJob(j) {
  if (!packagerStatus.enabled || j.state !== 'done' || !j.media_ready) return null;
  const existing = packJobsForSource(j.id);
  const latest = existing[0] || null;
  const active = latest && (latest.status === 'queued' || latest.status === 'running');
  const label = active
    ? L(`精包装 ${latest.progress || 5}%`, `Packaging ${latest.progress || 5}%`)
    : (latest && latest.status === 'done')
      ? L('精包装 · 已成片', 'Packaged')
      : L('精包装', 'Package');
  const btn = iconBtn('sparkles', label, 'actBtn packActBtn' + (active ? ' isPacking' : (latest?.status === 'done' ? ' isPacked' : '')), 13);
  btn.title = L('云端配音、声学词级字幕与动态片尾精包装（Cloud Run 5 并发）', 'Cloud voiceover, acoustic word-level captions & branded outro packaging');
  btn.onclick = () => openPackagerModal(j);
  return btn;
}

function ensurePackagerModal() {
  let modal = $('packagerModal');
  if (modal) return modal;
  modal = document.createElement('div');
  modal.id = 'packagerModal';
  modal.className = 'previewModal packModal';
  modal.setAttribute('role', 'dialog');
  modal.setAttribute('aria-modal', 'true');
  modal.setAttribute('aria-labelledby', 'packModalHeading');
  modal.tabIndex = -1;
  modal.hidden = true;
  modal.innerHTML = `
    <div class="previewBackdrop" aria-hidden="true"></div>
    <div class="previewCard packCard">
      <div class="playerHead packHead">
        <div class="packTitleWrap">
          <strong id="packModalHeading"></strong>
          <span id="packEngineTag" class="packEngineTag">Chirp 3 HD · Cloud Run 5x</span>
        </div>
        <button id="closePackager" type="button" class="iconCloseBtn"></button>
      </div>
      <div id="packBody" class="packBody"></div>
    </div>
  `;
  document.body.append(modal);
  $('closePackager').append(svgIcon('x', 16));
  $('closePackager').onclick = () => closePackagerModal();
  modal.addEventListener('click', e => {
    if (e.target === modal || e.target.classList.contains('previewBackdrop')) closePackagerModal();
  });
  return modal;
}

function isPackagerOpen() {
  const m = $('packagerModal');
  return Boolean(m && !m.hidden);
}

function stopPackagerPoll() {
  if (packagerPollTimer) {
    clearTimeout(packagerPollTimer);
    packagerPollTimer = null;
  }
}

function closePackagerModal() {
  stopPackagerPoll();
  const m = $('packagerModal');
  if (!m) return;
  const v = m.querySelector('video');
  if (v) {
    v.pause();
    v.removeAttribute('src');
    v.load();
  }
  m.hidden = true;
  packagerModalSourceId = '';
  packagerActiveId = '';
}

function _defaultTitleFromJob(j) {
  const raw = String(j?.brief || j?.prompt || '').replace(/\s+/g, ' ').trim();
  if (!raw) return L('飞幕精装短片', 'Feimu Packaged Reel');
  const first = raw.split(/[。！？!?\n]/)[0].trim();
  return (first || raw).slice(0, 26);
}

function _defaultScriptFromJob(j) {
  const raw = String(j?.brief || j?.prompt || '').replace(/\s+/g, ' ').trim();
  if (!raw) return '';
  return raw.slice(0, 140);
}

function _packStageText(job) {
  const map = {
    queued: L('已提交，云端准备中', 'Queued, starting cloud worker'),
    tts: L('正在合成 Chirp 3 HD 高清人声', 'Synthesizing Chirp 3 HD voiceover'),
    stt: L('正在声学词级字幕对齐', 'Aligning word-level captions'),
    compose: L('正在组装动态字幕与片尾工程', 'Composing animated captions & outro'),
    render: L('Cloud Run 5 并发无损渲染中', 'Rendering on 5x Cloud Run instances'),
    deliver: L('云端音画封装与交付中', 'Muxing audio and video in cloud'),
    done: L('精包装成片已完成', 'Packaged reel ready'),
    failed: L('精包装未完成', 'Packaging failed')
  };
  if (lang === 'en') return map[job.stage] || map[job.status] || job.stage_label || 'Processing';
  return job.stage_label || map[job.stage] || map[job.status] || '处理中';
}

function _fmtBytes(n) {
  const num = Number(n) || 0;
  if (!num) return '';
  return num >= 1024 * 1024 ? (num / (1024 * 1024)).toFixed(1) + ' MB' : Math.round(num / 1024) + ' KB';
}

function openPackagerModal(sourceJob, focusPackId = '') {
  if (!sourceJob) return;
  const modal = ensurePackagerModal();
  packagerModalSourceId = sourceJob.id;
  const related = packJobsForSource(sourceJob.id);
  const picked = focusPackId
    ? related.find(x => x.id === focusPackId)
    : (related.find(x => x.status === 'queued' || x.status === 'running') || related.find(x => x.status === 'done'));
  packagerActiveId = picked ? picked.id : '';
  modal.hidden = false;
  renderPackagerModal(sourceJob);
  if (packagerActiveId) pollPackJob(packagerActiveId);
  modal.focus();
}

function renderPackagerModal(sourceJob) {
  const j = sourceJob || findJobById(packagerModalSourceId);
  if (!j || !isPackagerOpen()) return;
  $('packModalHeading').textContent = L('精包装成片', 'Package Reel');
  $('closePackager').setAttribute('aria-label', L('关闭', 'Close'));
  const body = $('packBody');
  body.replaceChildren();

  const isImgSource = jobKind(j) === 'image';
  const related = packJobsForSource(j.id);
  const activeJobObj = packagerActiveId ? related.find(x => x.id === packagerActiveId) : null;

  // Source summary strip
  const srcBar = tx('div', '', 'packSourceBar');
  const srcKind = tx('span', isImgSource ? L('图片定帧源', 'Image Source') : L('视频原片', 'Video Source'), 'packBadge');
  const srcPrompt = tx('span', _defaultTitleFromJob(j), 'packSourceTitle');
  srcBar.append(srcKind, srcPrompt);
  if (activeJobObj) {
    const backBtn = tx('button', L('新建包装', 'New Package'), 'ghostBtn packSmallBtn');
    backBtn.type = 'button';
    backBtn.onclick = () => {
      stopPackagerPoll();
      packagerActiveId = '';
      renderPackagerModal(j);
    };
    srcBar.append(backBtn);
  }
  body.append(srcBar);

  if (activeJobObj) {
    renderPackagerJobView(body, j, activeJobObj);
  } else {
    renderPackagerForm(body, j);
  }

  if (related.length) {
    const hist = tx('div', '', 'packHistory');
    hist.append(tx('div', L(`本作品精包装记录（${related.length}）`, `Packaged Versions (${related.length})`), 'packHistTitle'));
    const list = tx('div', '', 'packHistList');
    for (const item of related.slice(0, 6)) {
      const row = tx('button', '', 'packHistItem' + (item.id === packagerActiveId ? ' isCurrent' : ''));
      row.type = 'button';
      const stTxt = item.status === 'done'
        ? L('已完成', 'Done')
        : item.status === 'failed'
          ? L('失败', 'Failed')
          : `${item.progress || 5}%`;
      const meta = [item.four_k ? '4K' : '1080p', item.duration ? `${item.duration}s` : '', _fmtBytes(item.size_bytes)].filter(Boolean).join(' · ');
      row.append(
        tx('span', item.title || item.id, 'packHistName'),
        tx('span', meta ? `${stTxt} · ${meta}` : stTxt, 'packHistMeta')
      );
      row.onclick = () => {
        stopPackagerPoll();
        packagerActiveId = item.id;
        renderPackagerModal(j);
        if (item.status === 'queued' || item.status === 'running') pollPackJob(item.id);
      };
      list.append(row);
    }
    hist.append(list);
    body.append(hist);
  }
}

function renderPackagerJobView(body, sourceJob, item) {
  const box = tx('div', '', 'packStatusBox');
  const head = tx('div', '', 'packStageHead');
  head.append(tx('strong', _packStageText(item)), tx('span', `${Math.max(0, Math.min(100, Number(item.progress) || 0))}%`, 'packPct'));
  box.append(head);

  if (item.status === 'queued' || item.status === 'running') {
    const bar = document.createElement('progress');
    bar.className = 'packProg';
    bar.max = 100;
    bar.value = Math.max(5, Number(item.progress) || 5);
    box.append(bar);
    const steps = [
      ['tts', L('高清配音', 'Voice')],
      ['stt', L('词级字幕', 'Captions')],
      ['compose', L('工程组装', 'Compose')],
      ['render', L('5 并发渲染', '5x Render')],
      ['deliver', L('云端封装', 'Mux')]
    ];
    const idxMap = { queued: -1, tts: 0, stt: 1, compose: 2, render: 3, deliver: 4, done: 5 };
    const curIdx = idxMap[item.stage] ?? 0;
    const stepper = tx('div', '', 'packStepper');
    steps.forEach(([, label], i) => {
      const cls = i < curIdx ? 'packStep isDone' : (i === curIdx ? 'packStep isNow' : 'packStep');
      stepper.append(tx('span', label, cls));
    });
    box.append(stepper);
    box.append(tx('p', L('全程在云端无损渲染，关闭窗口不影响后台生成，通常约 1 至 2 分钟完成。', 'Rendering losslessly in cloud. You can close this window safely; usually completes in 1-2 minutes.'), 'packHint'));
  } else if (item.status === 'done') {
    const vid = document.createElement('video');
    vid.className = 'packVideo';
    vid.controls = true;
    vid.playsInline = true;
    vid.preload = 'metadata';
    vid.src = item.media_url;
    box.append(vid);

    const metaBits = [
      item.four_k ? '4K UHD' : '1080p HD',
      item.duration ? L(`${item.duration} 秒`, `${item.duration}s`) : '',
      _fmtBytes(item.size_bytes)
    ].filter(Boolean);
    if (metaBits.length) box.append(tx('p', metaBits.join(' · '), 'packMetaLine'));

    const acts = tx('div', '', 'packDoneActions');
    const dl = tx('a', L('下载成片 MP4', 'Download MP4'), 'primary downloadBtn');
    dl.href = item.download_url;
    dl.setAttribute('download', `feimu-${item.id}.mp4`);
    acts.append(dl);

    if (item.drive_link) {
      const dr = tx('a', L('打开 Google Drive', 'Open in Google Drive'), 'ghostBtn downloadBtn');
      dr.href = item.drive_link;
      dr.target = '_blank';
      dr.rel = 'noopener noreferrer';
      acts.append(dr);
    }
    box.append(acts);
    if (!item.drive_link) {
      box.append(tx('p', L(`云端成片保留 ${packagerStatus.retention_days} 天，请及时下载保存。`, `Cloud packaged files are kept for ${packagerStatus.retention_days} days; please download to keep.`), 'packHint'));
    }
  } else {
    box.append(tx('p', item.error || L('精包装未能完成，请调整参数后重试。', 'Packaging could not complete. Please retry.'), 'packErr'));
    const retry = tx('button', L('重新配置', 'Configure Again'), 'ghostBtn');
    retry.type = 'button';
    retry.onclick = () => {
      packagerActiveId = '';
      renderPackagerModal(sourceJob);
    };
    box.append(retry);
  }
  body.append(box);
}

function renderPackagerForm(body, sourceJob) {
  const isImgSource = jobKind(sourceJob) === 'image';
  const form = document.createElement('form');
  form.className = 'packForm';

  // Narration script
  const scriptField = tx('div', '', 'packField');
  const scriptHead = tx('div', '', 'packFieldHead');
  const scriptLbl = tx('label', L('旁白文案（生成高清人声与精准词级字幕）', 'Narration Script (Chirp 3 HD voiceover & word-level captions)'));
  scriptLbl.htmlFor = 'packScript';
  const scriptCount = tx('span', '0 / 600', 'packCounter');
  scriptHead.append(scriptLbl, scriptCount);
  const scriptInput = document.createElement('textarea');
  scriptInput.id = 'packScript';
  scriptInput.rows = 3;
  scriptInput.maxLength = 600;
  scriptInput.placeholder = L('输入希望播报并自动对齐字幕的中文旁白…', 'Enter narration text for voiceover and word-level captions…');
  scriptInput.value = _defaultScriptFromJob(sourceJob);
  const syncCount = () => { scriptCount.textContent = `${scriptInput.value.length} / 600`; };
  scriptInput.oninput = syncCount;
  syncCount();
  scriptField.append(scriptHead, scriptInput);
  form.append(scriptField);

  // Title + Tag 2-col row
  const row1 = tx('div', '', 'packGrid2');
  const titleWrap = tx('div', '', 'packField');
  const titleLbl = tx('label', L('主标题（画面左下角动效标题）', 'Main Title'));
  titleLbl.htmlFor = 'packTitle';
  const titleInput = document.createElement('input');
  titleInput.id = 'packTitle';
  titleInput.type = 'text';
  titleInput.maxLength = 60;
  titleInput.value = _defaultTitleFromJob(sourceJob);
  titleWrap.append(titleLbl, titleInput);

  const tagWrap = tx('div', '', 'packField');
  const tagLbl = tx('label', L('顶部角标', 'Top Kicker'));
  tagLbl.htmlFor = 'packTag';
  const tagInput = document.createElement('input');
  tagInput.id = 'packTag';
  tagInput.type = 'text';
  tagInput.maxLength = 36;
  tagInput.value = L('飞幕 · 精装短片', 'FEIMU · FEATURE');
  tagWrap.append(tagLbl, tagInput);
  row1.append(titleWrap, tagWrap);
  form.append(row1);

  // Voice + Resolution 2-col row
  const row2 = tx('div', '', 'packGrid2');
  const voiceWrap = tx('div', '', 'packField');
  const voiceLbl = tx('label', L('高清人声（Chirp 3 HD）', 'Studio Voice (Chirp 3 HD)'));
  voiceLbl.htmlFor = 'packVoice';
  const voiceSel = document.createElement('select');
  voiceSel.id = 'packVoice';
  for (const v of (packagerStatus.voices.length ? packagerStatus.voices : [{ id: 'cmn-CN-Chirp3-HD-Aoede', zh: 'Aoede · 女声温润自然', en: 'Aoede · Warm Female' }])) {
    const opt = document.createElement('option');
    opt.value = v.id;
    opt.textContent = lang === 'en' ? (v.en || v.id) : (v.zh || v.id);
    voiceSel.append(opt);
  }
  voiceWrap.append(voiceLbl, voiceSel);

  const resWrap = tx('div', '', 'packField');
  resWrap.append(tx('label', L('输出画质', 'Resolution')));
  const resSeg = tx('div', '', 'segGroup miniSeg packResSeg');
  resSeg.innerHTML = `
    <label><input type="radio" name="packRes" value="1080p" checked><span>1080p</span></label>
    <label><input type="radio" name="packRes" value="4k"><span>4K</span></label>
  `;
  resWrap.append(resSeg);
  row2.append(voiceWrap, resWrap);
  form.append(row2);

  // Optional outro image selector (only for video sources)
  let outroSel = null;
  let outroTitleInput = null;
  if (!isImgSource) {
    const doneImages = jobs.filter(x => jobKind(x) === 'image' && x.state === 'done' && x.media_ready);
    const row3 = tx('div', '', 'packGrid2');
    const outroWrap = tx('div', '', 'packField');
    const outroLbl = tx('label', L('尾版定帧图（可选，选作品库已完成图片）', 'Outro Card Image (Optional)'));
    outroLbl.htmlFor = 'packOutro';
    outroSel = document.createElement('select');
    outroSel.id = 'packOutro';
    const noneOpt = document.createElement('option');
    noneOpt.value = '';
    noneOpt.textContent = L('不添加片尾图（仅原片 + 配音字幕）', 'No outro image (video + voice & captions only)');
    outroSel.append(noneOpt);
    for (const img of doneImages.slice(0, 24)) {
      const opt = document.createElement('option');
      opt.value = img.id;
      opt.textContent = _defaultTitleFromJob(img) + ' (' + detailDate(img.created) + ')';
      outroSel.append(opt);
    }
    outroWrap.append(outroLbl, outroSel);

    const otWrap = tx('div', '', 'packField');
    const otLbl = tx('label', L('尾版标题（可选）', 'Outro Headline (Optional)'));
    otLbl.htmlFor = 'packOutroTitle';
    outroTitleInput = document.createElement('input');
    outroTitleInput.id = 'packOutroTitle';
    outroTitleInput.type = 'text';
    outroTitleInput.maxLength = 60;
    outroTitleInput.placeholder = L('默认沿用主标题', 'Defaults to Main Title');
    otWrap.append(otLbl, outroTitleInput);
    row3.append(outroWrap, otWrap);
    form.append(row3);
  }

  // Admin-only Google Drive & Sheets sync option (strictly hidden for public visitors)
  let driveChk = null;
  if (packagerStatus.is_admin) {
    const driveRow = tx('label', '', 'packDriveToggle');
    driveChk = document.createElement('input');
    driveChk.type = 'checkbox';
    driveChk.checked = true;
    driveRow.append(
      driveChk,
      tx('span', L('同步直写 30 TiB Google Drive（ai-workspace/renders）并登记成片台账', 'Also archive directly to 30 TiB Google Drive & append ledger'))
    );
    form.append(driveRow);
  } else {
    form.append(tx('p', L(`公开访客模式：成片在云端保留 ${packagerStatus.retention_days} 天，完成后可在线播放并下载 MP4。`, `Guest mode: packaged reels are kept in cloud for ${packagerStatus.retention_days} days for streaming & MP4 download.`), 'packHint'));
  }

  const msgEl = tx('p', '', 'packErr');
  msgEl.hidden = true;
  form.append(msgEl);

  const foot = tx('div', '', 'packFormFoot');
  const cancelBtn = tx('button', L('取消', 'Cancel'), 'ghostBtn');
  cancelBtn.type = 'button';
  cancelBtn.onclick = () => closePackagerModal();
  const submitBtn = tx('button', L('开始云端精包装', 'Start Cloud Packaging'), 'primary');
  submitBtn.type = 'submit';
  submitBtn.disabled = packagerSubmitting;
  foot.append(cancelBtn, submitBtn);
  form.append(foot);

  form.onsubmit = async e => {
    e.preventDefault();
    if (packagerSubmitting) return;
    const script = scriptInput.value.trim();
    if (!script) {
      msgEl.textContent = L('请填写旁白文案。', 'Please enter a narration script.');
      msgEl.hidden = false;
      scriptInput.focus();
      return;
    }
    msgEl.hidden = true;
    packagerSubmitting = true;
    submitBtn.disabled = true;
    submitBtn.textContent = L('正在提交云端…', 'Submitting…');
    try {
      const outroId = outroSel ? outroSel.value : '';
      const outroJob = outroId ? findJobById(outroId) : null;
      const fourK = form.querySelector('[name=packRes]:checked')?.value === '4k';
      const res = await api('packager/submit', {
        source_job_id: sourceJob.id,
        source_watch_token: sourceJob.watch_token || jobToken(sourceJob.id) || '',
        outro_job_id: outroId,
        outro_watch_token: outroJob ? (outroJob.watch_token || jobToken(outroJob.id) || '') : '',
        script,
        title: titleInput.value.trim(),
        tag: tagInput.value.trim(),
        outro_title: outroTitleInput ? outroTitleInput.value.trim() : '',
        voice: voiceSel.value,
        four_k: fourK,
        save_to_drive: Boolean(packagerStatus.is_admin && driveChk && driveChk.checked)
      });
      if (res?.job) {
        packagerItems = [res.job, ...packagerItems.filter(x => x.id !== res.job.id)];
        packagerActiveId = res.job.id;
        renderJobs();
        renderPackagerModal(sourceJob);
        pollPackJob(res.job.id);
      }
    } catch (err) {
      msgEl.textContent = formatUserError(err, '精包装提交失败，请稍后重试。', 'Could not start packaging. Please retry.');
      msgEl.hidden = false;
    } finally {
      packagerSubmitting = false;
      submitBtn.disabled = false;
      submitBtn.textContent = L('开始云端精包装', 'Start Cloud Packaging');
    }
  };

  body.append(form);
}

async function pollPackJob(packId) {
  stopPackagerPoll();
  if (!packId) return;
  try {
    const res = await api('packager/job/' + encodeURIComponent(packId));
    const job = res?.job;
    if (job) {
      packagerItems = [job, ...packagerItems.filter(x => x.id !== job.id)];
      renderJobs();
      if (isPackagerOpen() && packagerActiveId === packId) {
        renderPackagerModal(findJobById(packagerModalSourceId));
      }
      if (job.status === 'queued' || job.status === 'running') {
        packagerPollTimer = setTimeout(() => pollPackJob(packId), 3000);
      }
    }
  } catch {
    if (isPackagerOpen() && packagerActiveId === packId) {
      packagerPollTimer = setTimeout(() => pollPackJob(packId), 5000);
    }
  }
}

function refreshPackagerI18n() {
  if (isPackagerOpen()) renderPackagerModal(findJobById(packagerModalSourceId));
}
