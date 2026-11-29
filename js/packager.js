'use strict';

// ---------- Pipeline 1 v2.2: Concise, Zero-Overflow Async AI Packaging ----------
let packagerStatus = { enabled: false, is_admin: false, voices: [], styles: [], retention_days: 30 };
let packagerStatusLoaded = false;
let packagerItems = [];
let packagerModalSourceId = '';
let packagerModalDir = null;
let packagerActiveId = '';
let packagerListTimer = null;
let packagerToastTimer = null;
const packagerSubmittingSources = new Set();

function showPackToast(msg) {
  let el = $('packFloatToast');
  if (!el) {
    el = tx('div', '', 'floatToast packFloatToast');
    el.id = 'packFloatToast';
    el.setAttribute('role', 'status');
    document.body.append(el);
  }
  el.textContent = msg;
  el.hidden = false;
  clearTimeout(packagerToastTimer);
  packagerToastTimer = setTimeout(() => { el.hidden = true; }, 3600);
}

function packJobsForSource(sourceId) {
  return packagerItems.filter(x => x.source_job_id === sourceId);
}

function latestPackJob(sourceId) {
  return packJobsForSource(sourceId)[0] || null;
}

function hasActivePackJobs() {
  return packagerItems.some(x => x.status === 'queued' || x.status === 'running');
}

function packSigForSource(sourceId) {
  const latest = latestPackJob(sourceId);
  if (!latest) return packagerStatus.enabled ? 'e1' : 'e0';
  return `${latest.id}:${latest.status}:${latest.stage}:${latest.progress || 0}`;
}

function findDirectionForJob(jobId) {
  if (!jobId || !Array.isArray(topics)) return null;
  for (const t of topics) {
    for (const d of t?.directions || []) {
      if ((d.videoJobs || []).some(x => x.id === jobId) || (d.imageJobs || []).some(x => x.id === jobId)) {
        return d;
      }
    }
  }
  return null;
}

function pickDefaultOutroImage(sourceJob, dir) {
  if (!sourceJob || jobKind(sourceJob) === 'image') return null;
  const d = dir || findDirectionForJob(sourceJob.id);
  if (d && Array.isArray(d.imageJobs)) {
    for (const ref of [...d.imageJobs].reverse()) {
      const img = findJobById(ref.id);
      if (img && img.state === 'done' && img.media_ready) return img;
    }
  }
  return null;
}

function angleContextPayload(dir) {
  if (!dir) return null;
  return {
    title: String(dir.title || '').slice(0, 120),
    hook_line: String(dir.hook_line || '').slice(0, 260),
    why_unexpected: String(dir.why_unexpected || '').slice(0, 300)
  };
}

function refreshPackagerSurfaces() {
  if (typeof renderJobs === 'function') renderJobs();
  if (typeof patchExploreMediaOnly === 'function' && studioMode === 'pitch') patchExploreMediaOnly();
  if (typeof isPreviewOpen === 'function' && isPreviewOpen() && previewJob) {
    const pj = findJobById(previewJob);
    if (pj) syncPreviewPackBtn(pj);
  }
  if (isPackagerOpen()) {
    renderPackagerModal(findJobById(packagerModalSourceId));
  }
}

function ensurePackListTicker() {
  if (packagerListTimer) {
    clearTimeout(packagerListTimer);
    packagerListTimer = null;
  }
  if (!packagerStatus.enabled || !hasActivePackJobs()) return;
  packagerListTimer = setTimeout(async () => {
    packagerListTimer = null;
    if (document.hidden) {
      ensurePackListTicker();
      return;
    }
    await syncPackagerState(false);
  }, 3200);
}

async function syncPackagerState(forceStatus = false) {
  try {
    if (!packagerStatusLoaded || forceStatus) {
      const st = await api('packager/status');
      packagerStatus = {
        enabled: Boolean(st?.enabled),
        is_admin: Boolean(st?.is_admin),
        voices: Array.isArray(st?.voices) ? st.voices : [],
        styles: Array.isArray(st?.styles) ? st.styles : [],
        retention_days: Number(st?.retention_days) || 30
      };
      packagerStatusLoaded = true;
    }
    if (!packagerStatus.enabled) return;
    const ls = await api('packager/list');
    packagerStatus.is_admin = Boolean(ls?.is_admin);
    packagerItems = Array.isArray(ls?.items) ? ls.items : [];
    refreshPackagerSurfaces();
    ensurePackListTicker();
  } catch {
    if (hasActivePackJobs()) ensurePackListTicker();
  }
}

async function submitPackJob(sourceJob, opts = {}, dirCtx = null) {
  if (!sourceJob || packagerSubmittingSources.has(sourceJob.id)) return null;
  packagerSubmittingSources.add(sourceJob.id);
  refreshPackagerSurfaces();
  try {
    const dir = dirCtx || findDirectionForJob(sourceJob.id);
    const extraIds = Array.isArray(opts.extra_job_ids) ? opts.extra_job_ids.filter(Boolean).slice(0, 4) : [];
    const extraToks = {};
    for (const eid of extraIds) {
      const ej = findJobById(eid);
      const et = ej?.watch_token || jobToken(eid);
      if (et) extraToks[eid] = et;
    }
    const outroId = opts.outro_job_id !== undefined ? opts.outro_job_id : (pickDefaultOutroImage(sourceJob, dir)?.id || '');
    const outroJob = outroId ? findJobById(outroId) : null;
    const script = String(opts.script || '').trim();
    const res = await api('packager/submit', {
      source_job_id: sourceJob.id,
      source_watch_token: sourceJob.watch_token || jobToken(sourceJob.id) || '',
      extra_job_ids: extraIds,
      extra_watch_tokens: extraToks,
      outro_job_id: outroId,
      outro_watch_token: outroJob ? (outroJob.watch_token || jobToken(outroJob.id) || '') : '',
      auto_plan: opts.auto_plan !== undefined ? Boolean(opts.auto_plan) : (!script),
      angle_context: angleContextPayload(dir),
      script,
      title: String(opts.title || '').trim(),
      tag: String(opts.tag || '').trim(),
      outro_title: String(opts.outro_title || '').trim(),
      voice: opts.voice || 'auto',
      style: opts.style || 'auto',
      aspect: opts.aspect || 'auto',
      bgm: opts.bgm === 'off' ? 'off' : 'auto',
      bilingual: Boolean(opts.bilingual),
      four_k: Boolean(opts.four_k),
      save_to_drive: Boolean(packagerStatus.is_admin && (opts.save_to_drive !== undefined ? opts.save_to_drive : true))
    });
    if (res?.job) {
      packagerItems = [res.job, ...packagerItems.filter(x => x.id !== res.job.id)];
      ensurePackListTicker();
      return res.job;
    }
    return null;
  } finally {
    packagerSubmittingSources.delete(sourceJob.id);
    refreshPackagerSurfaces();
  }
}

function packagerBtnForJob(j) {
  if (!packagerStatus.enabled || j.state !== 'done' || !j.media_ready) return null;
  const latest = latestPackJob(j.id);
  const submitting = packagerSubmittingSources.has(j.id);
  const active = submitting || (latest && (latest.status === 'queued' || latest.status === 'running'));
  const label = submitting
    ? L('启动中', 'Starting')
    : active
      ? L(`精包装 ${latest.progress || 4}%`, `Packing ${latest.progress || 4}%`)
      : (latest && latest.status === 'done')
        ? L('精包装 · 已完成', 'Packaged')
        : L('精包装', 'Package');
  const btn = iconBtn('sparkles', label, 'actBtn packActBtn' + (active ? ' isPacking' : (latest?.status === 'done' ? ' isPacked' : '')), 13);
  btn.title = active ? _packStageText(latest) : L('AI 一键精包装', 'One-click AI packaging');
  btn.onclick = () => openPackagerModal(j);
  return btn;
}

function packagerTileBtnForJob(j, dir) {
  if (!packagerStatus.enabled || !j || j.state !== 'done' || !j.media_ready) return null;
  const latest = latestPackJob(j.id);
  const submitting = packagerSubmittingSources.has(j.id);
  const active = submitting || (latest && (latest.status === 'queued' || latest.status === 'running'));
  const label = submitting
    ? L('启动中', 'Starting')
    : active
      ? `${latest.progress || 4}%`
      : (latest && latest.status === 'done')
        ? L('已精装', 'Packaged')
        : L('精包装', 'Package');
  const btn = iconBtn('sparkles', label, 'mediaTileBtn mediaPackBtn' + (active ? ' isPacking' : (latest?.status === 'done' ? ' isPacked' : '')), 11);
  btn.title = active ? _packStageText(latest) : L('精包装', 'Package');
  btn.onclick = e => {
    e.stopPropagation();
    openPackagerModal(j, '', dir);
  };
  return btn;
}

function syncPreviewPackBtn(j) {
  const btn = $('packFromPreview');
  const cfgBtn = $('packCustomPreview');
  if (!btn || !cfgBtn) return;
  const show = Boolean(packagerStatus.enabled && j && j.state === 'done' && j.media_ready);
  btn.hidden = !show;
  cfgBtn.hidden = !show;
  if (!show) return;

  const latest = latestPackJob(j.id);
  const submitting = packagerSubmittingSources.has(j.id);
  const active = submitting || (latest && (latest.status === 'queued' || latest.status === 'running'));
  const done = Boolean(latest && latest.status === 'done');

  const label = submitting
    ? L('启动中', 'Starting')
    : active
      ? L(`精包装 ${latest.progress || 4}%`, `Packing ${latest.progress || 4}%`)
      : done
        ? L('查看精装', 'Packaged')
        : L('一键精包装', 'Package');
  btn.replaceChildren(svgIcon('sparkles', 14), document.createTextNode(label));
  btn.disabled = submitting;
  btn.classList.toggle('isPacking', active);
  btn.onclick = async () => {
    if (active || done) {
      closePreview();
      openPackagerModal(j, latest.id);
      return;
    }
    try {
      const created = await submitPackJob(j, { auto_plan: true, bgm: 'auto', style: 'auto', voice: 'auto', aspect: 'auto' });
      if (created) {
        if ($('previewStatus')) $('previewStatus').textContent = L('已后台启动精包装', 'Packaging started in background');
        showPackToast(L('已后台启动精包装', 'Packaging started in background'));
      }
    } catch (err) {
      showPackToast(formatUserError(err, '精包装启动失败', 'Failed to start packaging'));
    }
  };

  cfgBtn.replaceChildren(svgIcon('sliders', 15));
  const cfgTip = L('自定义精包装', 'Customize packaging');
  cfgBtn.title = cfgTip;
  cfgBtn.setAttribute('aria-label', cfgTip);
  cfgBtn.onclick = () => {
    closePreview();
    openPackagerModal(j, '__new__');
  };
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
        <strong id="packModalHeading"></strong>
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

function closePackagerModal() {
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
  packagerModalDir = null;
  packagerActiveId = '';
}

function _shortJobTitle(j) {
  const raw = String(j?.brief || j?.prompt || '').replace(/\s+/g, ' ').trim();
  if (!raw) return L('未命名素材', 'Untitled');
  return raw.split(/[。！？!?\n]/)[0].trim().slice(0, 24) || raw.slice(0, 24);
}

function _cleanPackError(raw) {
  const s = String(raw || '').trim();
  if (!s) return L('生成未完成，请重试。', 'Generation failed. Please retry.');
  if (/Render queue wait timeout|排队超时/i.test(s)) return L('云端渲染排队超时，请稍后重试。', 'Cloud render queue timed out. Please try again.');
  if (/timeout|timed?\s*out|超时/i.test(s)) return L('云端渲染超时，请重试。', 'Cloud render timed out. Please retry.');
  if (/429|rate exceeded|quota|busy|繁忙/i.test(s)) return L('云端渲染繁忙，请重试。', 'Cloud renderer is busy. Please retry.');
  if (/exceeds\s+\d+\s*MB|413|too large|体积超过|上限/i.test(s)) return L('素材体积超过上限，请压缩后重试。', 'Source media exceeds size limit. Please compress and retry.');
  if (/404|not found|nosuchkey|不存在|过期/i.test(s)) return L('素材不存在或已过期。', 'Source media not found or expired.');
  if (/启动失败|worker launch/i.test(s)) return L('云端任务启动失败，请稍后重试。', 'Cloud task failed to start. Please retry.');
  if (typeof cleanUserStatus === 'function') {
    const cleaned = cleanUserStatus(s);
    if (cleaned) return cleaned;
  }
  return L('生成未完成，请重试。', 'Generation failed. Please retry.');
}

function _packStageText(job) {
  if (!job) return '';
  const map = {
    dispatching: L('正在提交云端', 'Submitting'),
    queued: L('排队准备中', 'Queued'),
    download: L('加载素材中', 'Loading media'),
    plan: L('AI 策划脚本与配乐', 'AI directing'),
    tts: L('合成配音与配乐', 'Voice & BGM'),
    stt: L('字幕对齐中', 'Syncing captions'),
    compose: L('组装工程中', 'Composing'),
    render: L('云端渲染中', 'Rendering'),
    deliver: L('封装成片中', 'Finalizing'),
    done: L('已完成', 'Done'),
    failed: L('生成失败', 'Failed')
  };
  return map[job.stage] || map[job.status] || L('处理中', 'Processing');
}

function _styleLabel(st) {
  const map = {
    auto: L('自动', 'Auto'),
    'noir-gold': L('黑金', 'Noir'),
    'editorial-light': L('杂志', 'Editorial'),
    'pop-vivid': L('活力', 'Vivid')
  };
  return map[st] || st;
}

function _aspectLabel(a) {
  const map = { portrait: '9:16', landscape: '16:9', square: '1:1', auto: L('自动', 'Auto') };
  return map[a] || a;
}

function _fmtBytes(n) {
  const num = Number(n) || 0;
  if (!num) return '';
  return num >= 1024 * 1024 ? (num / (1024 * 1024)).toFixed(1) + ' MB' : Math.round(num / 1024) + ' KB';
}

function openPackagerModal(sourceJob, focusPackId = '', dirCtx = null) {
  if (!sourceJob) return;
  const modal = ensurePackagerModal();
  packagerModalSourceId = sourceJob.id;
  packagerModalDir = dirCtx || findDirectionForJob(sourceJob.id);
  const related = packJobsForSource(sourceJob.id);
  if (focusPackId === '__new__') {
    packagerActiveId = '';
  } else if (focusPackId) {
    packagerActiveId = related.some(x => x.id === focusPackId) ? focusPackId : '';
  } else {
    const picked = related.find(x => x.status === 'queued' || x.status === 'running') || related.find(x => x.status === 'done');
    packagerActiveId = picked ? picked.id : '';
  }
  modal.hidden = false;
  renderPackagerModal(sourceJob);
  if (typeof ensureReadyJobs === 'function' && jobKind(sourceJob) !== 'image') {
    const refreshPackForm = () => {
      const b = $('packBody');
      if (b && !packagerActiveId) b.dataset.renderedFor = '';
      renderPackagerModal(findJobById(packagerModalSourceId));
    };
    ensureReadyJobs('image', 24, refreshPackForm);
    ensureReadyJobs('video', 24, refreshPackForm);
  }
  if (hasActivePackJobs()) ensurePackListTicker();
  modal.focus();
}

function renderPackagerModal(sourceJob) {
  const j = sourceJob || findJobById(packagerModalSourceId);
  if (!j || !isPackagerOpen()) return;
  $('packModalHeading').textContent = L('精包装', 'Package');
  $('closePackager').setAttribute('aria-label', L('关闭', 'Close'));
  const body = $('packBody');
  const related = packJobsForSource(j.id);
  const activeJobObj = packagerActiveId ? related.find(x => x.id === packagerActiveId) : null;
  const histSig = related.slice(0, 6).map(x => `${x.id}:${x.status}:${x.progress || 0}`).join(',');
  const renderKey = activeJobObj
    ? `job:${activeJobObj.id}:${activeJobObj.status}:${activeJobObj.stage}:${activeJobObj.progress || 0}:${activeJobObj.error || ''}:${activeJobObj.drive_link ? 1 : 0}:${histSig}:${lang}`
    : `form:${j.id}:${histSig}:${lang}:${packagerStatus.is_admin ? 1 : 0}`;
  if (body.dataset.renderedFor === renderKey) {
    return;
  }
  body.dataset.renderedFor = renderKey;
  body.replaceChildren();

  const isImgSource = jobKind(j) === 'image';

  const srcBar = tx('div', '', 'packSourceBar');
  srcBar.append(
    tx('span', isImgSource ? L('图片', 'Image') : L('视频', 'Video'), 'packBadge'),
    tx('span', packagerModalDir?.title || _shortJobTitle(j), 'packSourceTitle')
  );
  if (activeJobObj) {
    const backBtn = tx('button', L('新建', 'New'), 'ghostBtn packSmallBtn');
    backBtn.type = 'button';
    backBtn.onclick = () => {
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
    hist.append(tx('div', L(`历史记录 (${related.length})`, `History (${related.length})`), 'packHistTitle'));
    const list = tx('div', '', 'packHistList');
    for (const item of related.slice(0, 6)) {
      const row = tx('button', '', 'packHistItem' + (item.id === packagerActiveId ? ' isCurrent' : ''));
      row.type = 'button';
      const stTxt = item.status === 'done'
        ? L('已完成', 'Done')
        : item.status === 'failed'
          ? L('失败', 'Failed')
          : `${item.progress || 4}%`;
      const meta = [
        stTxt,
        _aspectLabel(item.aspect),
        item.four_k ? '4K' : '1080p',
        item.duration ? `${item.duration}s` : '',
        _fmtBytes(item.size_bytes)
      ].filter(Boolean).join(' · ');
      row.append(
        tx('span', item.title || item.id, 'packHistName'),
        tx('span', meta, 'packHistMeta')
      );
      row.onclick = () => {
        packagerActiveId = item.id;
        renderPackagerModal(j);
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
  head.append(tx('strong', _packStageText(item)));
  if (item.status === 'queued' || item.status === 'running') {
    head.append(tx('span', `${Math.max(0, Math.min(100, Number(item.progress) || 0))}%`, 'packPct'));
  }
  box.append(head);

  const tags = [
    item.aspect && item.aspect !== 'auto' ? _aspectLabel(item.aspect) : '',
    item.style && item.style !== 'auto' ? _styleLabel(item.style) : '',
    item.four_k ? '4K' : '1080p',
    item.bgm !== 'off' ? L('配乐', 'BGM') : '',
    item.bilingual ? L('双语', 'Bi') : '',
    (item.extra_job_ids?.length ? L(`${item.extra_job_ids.length + 1} 段`, `${item.extra_job_ids.length + 1} clips`) : '')
  ].filter(Boolean);
  if (tags.length) {
    const tagRow = tx('div', '', 'packMetaTags');
    for (const t of tags) tagRow.append(tx('span', t, 'packMiniTag'));
    box.append(tagRow);
  }

  if (item.status === 'queued' || item.status === 'running') {
    const bar = document.createElement('progress');
    bar.className = 'packProg';
    bar.max = 100;
    bar.value = Math.max(4, Number(item.progress) || 4);
    box.append(bar);
    const steps = [
      ['plan', L('策划', 'Plan')],
      ['tts', L('配音', 'Voice')],
      ['stt', L('字幕', 'Sub')],
      ['render', L('渲染', 'Render')],
      ['deliver', L('交付', 'Mux')]
    ];
    const idxMap = { dispatching: -1, queued: -1, download: -1, plan: 0, tts: 1, stt: 2, compose: 2, render: 3, deliver: 4, done: 5 };
    const curIdx = idxMap[item.stage] ?? 0;
    const stepper = tx('div', '', 'packStepper');
    steps.forEach(([, label], i) => {
      const cls = i < curIdx ? 'packStep isDone' : (i === curIdx ? 'packStep isNow' : 'packStep');
      stepper.append(tx('span', label, cls));
    });
    box.append(stepper);
    if (item.script) box.append(tx('p', item.script, 'packScriptPreview'));
    box.append(tx('p', L('后台生成中，可先关闭窗口。', 'Running in background. Safe to close.'), 'packHint'));
  } else if (item.status === 'done') {
    const vid = document.createElement('video');
    vid.className = 'packVideo';
    vid.controls = true;
    vid.playsInline = true;
    vid.preload = 'metadata';
    if (sourceJob && typeof thumbUrl === 'function') vid.poster = thumbUrl(sourceJob, 'sm');
    vid.src = item.media_url;
    const vidErr = tx('p', '', 'packErr');
    vidErr.hidden = true;
    vid.onerror = () => {
      vidErr.textContent = L('视频加载中断，可重新加载或直接下载 MP4。', 'Video load interrupted. Reload or download MP4 below.');
      vidErr.hidden = false;
    };
    vid.onloadeddata = () => { vidErr.hidden = true; };
    box.append(vid, vidErr);

    const metaBits = [
      item.title || '',
      item.duration ? `${item.duration}s` : '',
      _fmtBytes(item.size_bytes)
    ].filter(Boolean);
    if (metaBits.length) box.append(tx('p', metaBits.join(' · '), 'packMetaLine'));

    const acts = tx('div', '', 'packDoneActions');
    const dl = tx('a', L('下载 MP4', 'Download'), 'primary downloadBtn');
    dl.href = item.download_url;
    dl.setAttribute('download', `feimu-${item.id}.mp4`);
    acts.append(dl);

    if (item.drive_link) {
      const dr = tx('a', L('打开 Drive', 'Drive'), 'ghostBtn downloadBtn');
      dr.href = item.drive_link;
      dr.target = '_blank';
      dr.rel = 'noopener noreferrer';
      acts.append(dr);
    }
    box.append(acts);
    if (!item.drive_link) {
      box.append(tx('p', L(`成片云端保留 ${packagerStatus.retention_days} 天`, `Kept in cloud for ${packagerStatus.retention_days} days`), 'packHint'));
    }
  } else {
    box.append(tx('p', _cleanPackError(item.error), 'packErr'));
    const retry = tx('button', L('重新发起', 'Retry'), 'ghostBtn');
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

  const styleField = tx('div', '', 'packField');
  styleField.append(tx('label', L('风格', 'Style')));
  const styleSeg = tx('div', '', 'segGroup miniSeg packWrapSeg');
  const styleList = [
    { id: 'auto', zh: '自动', en: 'Auto' },
    { id: 'noir-gold', zh: '黑金', en: 'Noir' },
    { id: 'editorial-light', zh: '杂志', en: 'Editorial' },
    { id: 'pop-vivid', zh: '活力', en: 'Vivid' }
  ];
  styleList.forEach((st, idx) => {
    const lbl = document.createElement('label');
    const inp = document.createElement('input');
    inp.type = 'radio';
    inp.name = 'packStyle';
    inp.value = st.id;
    if (idx === 0) inp.checked = true;
    lbl.append(inp, tx('span', lang === 'en' ? st.en : st.zh));
    styleSeg.append(lbl);
  });
  styleField.append(styleSeg);
  form.append(styleField);

  const toggles = tx('div', '', 'packQuickToggles');
  const makeChip = (id, zh, en, checked = false) => {
    const lbl = tx('label', '', 'packChipToggle');
    const inp = document.createElement('input');
    inp.type = 'checkbox';
    inp.id = id;
    inp.checked = checked;
    lbl.append(inp, tx('span', L(zh, en)));
    return { lbl, inp };
  };
  const bgmTog = makeChip('packBgm', 'AI 配乐', 'AI BGM', true);
  const biTog = makeChip('packBi', '双语字幕', 'Bilingual', false);
  const fkTog = makeChip('pack4k', '4K', '4K', false);
  toggles.append(bgmTog.lbl, biTog.lbl, fkTog.lbl);

  let driveChk = null;
  if (packagerStatus.is_admin) {
    const drTog = makeChip('packDrive', '存 Drive', 'Save Drive', true);
    driveChk = drTog.inp;
    toggles.append(drTog.lbl);
  }
  form.append(toggles);

  if (!packagerStatus.is_admin) {
    form.append(tx('p', L(`AI 自动配音配乐与字幕，成片云端保留 ${packagerStatus.retention_days} 天`, `AI auto-directs voice, BGM & captions. Kept ${packagerStatus.retention_days}d.`), 'packHint'));
  }

  const adv = document.createElement('details');
  adv.className = 'packAdvFold';
  adv.append(tx('summary', L('更多设置', 'More Options')));
  const advBody = tx('div', '', 'packAdvBody');

  const scField = tx('div', '', 'packField');
  scField.append(tx('label', L('旁白文案', 'Narration')));
  const scriptInput = document.createElement('textarea');
  scriptInput.rows = 2;
  scriptInput.maxLength = 600;
  scriptInput.placeholder = L('留空由 AI 自动撰写', 'Auto-written if blank');
  scField.append(scriptInput);
  advBody.append(scField);

  const rVA = tx('div', '', 'packGrid2');
  const vField = tx('div', '', 'packField');
  vField.append(tx('label', L('声线', 'Voice')));
  const voiceSel = document.createElement('select');
  for (const v of (packagerStatus.voices.length ? packagerStatus.voices : [{ id: 'auto', zh: '自动匹配', en: 'Auto' }])) {
    const opt = document.createElement('option');
    opt.value = v.id;
    opt.textContent = lang === 'en' ? (v.en || v.id) : (v.zh || v.id);
    voiceSel.append(opt);
  }
  vField.append(voiceSel);

  const aField = tx('div', '', 'packField');
  aField.append(tx('label', L('画幅', 'Aspect')));
  const aspectSel = document.createElement('select');
  for (const [val, zh, en] of [
    ['auto', '自动识别', 'Auto'],
    ['portrait', '9:16 竖屏', '9:16'],
    ['landscape', '16:9 横屏', '16:9'],
    ['square', '1:1 方形', '1:1']
  ]) {
    const opt = document.createElement('option');
    opt.value = val;
    opt.textContent = L(zh, en);
    aspectSel.append(opt);
  }
  aField.append(aspectSel);
  rVA.append(vField, aField);
  advBody.append(rVA);

  const rTT = tx('div', '', 'packGrid2');
  const tField = tx('div', '', 'packField');
  tField.append(tx('label', L('主标题', 'Title')));
  const titleInput = document.createElement('input');
  titleInput.type = 'text';
  titleInput.maxLength = 60;
  titleInput.placeholder = L('留空自动生成', 'Auto');
  tField.append(titleInput);

  const tgField = tx('div', '', 'packField');
  tgField.append(tx('label', L('角标', 'Tag')));
  const tagInput = document.createElement('input');
  tagInput.type = 'text';
  tagInput.maxLength = 36;
  tagInput.placeholder = L('留空自动生成', 'Auto');
  tgField.append(tagInput);
  rTT.append(tField, tgField);
  advBody.append(rTT);

  let outroSel = null;
  let outroTitleInput = null;
  const extraChecks = [];
  if (!isImgSource) {
    const defaultOutro = pickDefaultOutroImage(sourceJob, packagerModalDir);
    const doneImages = typeof getReadyJobsList === 'function'
      ? getReadyJobsList('image')
      : jobs.filter(x => jobKind(x) === 'image' && x.state === 'done' && x.media_ready);
    const rOut = tx('div', '', 'packGrid2');
    const oField = tx('div', '', 'packField');
    oField.append(tx('label', L('尾版图', 'Outro Image')));
    outroSel = document.createElement('select');
    const noneOpt = document.createElement('option');
    noneOpt.value = '';
    noneOpt.textContent = L('无', 'None');
    outroSel.append(noneOpt);
    for (const img of doneImages.slice(0, 24)) {
      const opt = document.createElement('option');
      opt.value = img.id;
      opt.textContent = _shortJobTitle(img);
      if (defaultOutro && img.id === defaultOutro.id) opt.selected = true;
      outroSel.append(opt);
    }
    oField.append(outroSel);

    const otField = tx('div', '', 'packField');
    otField.append(tx('label', L('尾版标题', 'Outro Title')));
    outroTitleInput = document.createElement('input');
    outroTitleInput.type = 'text';
    outroTitleInput.maxLength = 60;
    outroTitleInput.placeholder = L('留空自动生成', 'Auto');
    otField.append(outroTitleInput);
    rOut.append(oField, otField);
    advBody.append(rOut);

    const otherVideos = (typeof getReadyJobsList === 'function'
      ? getReadyJobsList('video')
      : jobs.filter(x => jobKind(x) === 'video' && x.state === 'done' && x.media_ready)
    ).filter(x => x.id !== sourceJob.id).slice(0, 12);
    if (otherVideos.length) {
      const mField = tx('div', '', 'packField');
      mField.append(tx('label', L('串剪更多视频（最多 4 段）', 'Stitch Clips (up to 4)')));
      const mList = tx('div', '', 'packMultiList');
      for (const ov of otherVideos) {
        const row = tx('label', '', 'packMultiItem');
        const cb = document.createElement('input');
        cb.type = 'checkbox';
        cb.value = ov.id;
        cb.onchange = () => {
          if (extraChecks.filter(x => x.checked).length > 4) cb.checked = false;
        };
        extraChecks.push(cb);
        row.append(cb, tx('span', `${_shortJobTitle(ov)} · ${ov.total_seconds || ov.seconds}s`));
        mList.append(row);
      }
      mField.append(mList);
      advBody.append(mField);
    }
  }

  adv.append(advBody);
  form.append(adv);

  const msgEl = tx('p', '', 'packErr');
  msgEl.hidden = true;
  form.append(msgEl);

  const foot = tx('div', '', 'packFormFoot');
  const cancelBtn = tx('button', L('取消', 'Cancel'), 'ghostBtn');
  cancelBtn.type = 'button';
  cancelBtn.onclick = () => closePackagerModal();
  const submitBtn = iconBtn('sparkles', L('一键精包装', 'Start'), 'primary', 14);
  submitBtn.type = 'submit';
  foot.append(cancelBtn, submitBtn);
  form.append(foot);

  form.onsubmit = async e => {
    e.preventDefault();
    if (packagerSubmittingSources.has(sourceJob.id)) return;
    msgEl.hidden = true;
    submitBtn.disabled = true;
    try {
      const created = await submitPackJob(sourceJob, {
        auto_plan: !scriptInput.value.trim(),
        script: scriptInput.value.trim(),
        title: titleInput.value.trim(),
        tag: tagInput.value.trim(),
        outro_title: outroTitleInput ? outroTitleInput.value.trim() : '',
        outro_job_id: outroSel ? outroSel.value : '',
        extra_job_ids: extraChecks.filter(x => x.checked).map(x => x.value),
        voice: voiceSel.value,
        style: form.querySelector('[name=packStyle]:checked')?.value || 'auto',
        aspect: aspectSel.value,
        bgm: bgmTog.inp.checked ? 'auto' : 'off',
        bilingual: biTog.inp.checked,
        four_k: fkTog.inp.checked,
        save_to_drive: Boolean(packagerStatus.is_admin && driveChk && driveChk.checked)
      }, packagerModalDir);
      if (created) {
        packagerActiveId = created.id;
        renderPackagerModal(sourceJob);
      }
    } catch (err) {
      msgEl.textContent = formatUserError(err, '提交失败，请重试。', 'Submit failed. Please retry.');
      msgEl.hidden = false;
      submitBtn.disabled = false;
    }
  };

  body.append(form);
}

function refreshPackagerI18n() {
  if (typeof isPreviewOpen === 'function' && isPreviewOpen() && previewJob) {
    const pj = findJobById(previewJob);
    if (pj) syncPreviewPackBtn(pj);
  }
  if (isPackagerOpen()) {
    const body = $('packBody');
    if (body) delete body.dataset.renderedFor;
    renderPackagerModal(findJobById(packagerModalSourceId));
  }
}
