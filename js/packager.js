'use strict';

// ---------- Pipeline 1 v2: Zero-Wait Async AI Packaging (Preview + Explore + Library) ----------
let packagerStatus = { enabled: false, is_admin: false, voices: [], styles: [], retention_days: 7 };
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
  packagerToastTimer = setTimeout(() => { el.hidden = true; }, 3800);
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
        retention_days: Number(st?.retention_days) || 7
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

async function quickPackJob(sourceJob, dirCtx = null) {
  if (!sourceJob) return;
  try {
    const created = await submitPackJob(sourceJob, { auto_plan: true, bgm: 'auto', style: 'auto', voice: 'auto', aspect: 'auto' }, dirCtx);
    if (created) {
      showPackToast(L('已后台启动 AI 精包装，进度会实时刷新在卡片上', 'AI cloud packaging started in background. Progress updates live.'));
    }
  } catch (err) {
    showPackToast(formatUserError(err, '精包装启动失败，请重试', 'Could not start packaging. Please retry.'));
  }
}

function packagerBtnForJob(j) {
  if (!packagerStatus.enabled || j.state !== 'done' || !j.media_ready) return null;
  const latest = latestPackJob(j.id);
  const submitting = packagerSubmittingSources.has(j.id);
  const active = submitting || (latest && (latest.status === 'queued' || latest.status === 'running'));
  const label = submitting
    ? L('启动中…', 'Starting…')
    : active
      ? L(`精包装 ${latest.progress || 4}%`, `Packing ${latest.progress || 4}%`)
      : (latest && latest.status === 'done')
        ? L('精包装 · 已成片', 'Packaged')
        : L('精包装', 'Package');
  const btn = iconBtn('sparkles', label, 'actBtn packActBtn' + (active ? ' isPacking' : (latest?.status === 'done' ? ' isPacked' : '')), 13);
  btn.title = active
    ? _packStageText(latest)
    : L('AI 自动策划口播、配音配乐与动态字幕精包装', 'One-click AI voiceover, BGM, captions & motion packaging');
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
  btn.title = active
    ? _packStageText(latest)
    : L('打开 AI 精包装（支持一键后台生成）', 'Open AI cloud packaging');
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
    ? L('启动中…', 'Starting…')
    : active
      ? L(`精包装 ${latest.progress || 4}%`, `Packing ${latest.progress || 4}%`)
      : done
        ? L('查看精装成片', 'View Packaged')
        : L('一键精包装', 'One-Click Package');
  btn.replaceChildren(svgIcon('sparkles', 14), document.createTextNode(label));
  btn.disabled = submitting;
  btn.classList.toggle('isPacking', active);
  btn.title = active
    ? _packStageText(latest)
    : done
      ? L('播放或下载已完成精包装成片', 'Play or download packaged reel')
      : L('AI 自动策划口播、配乐与动态字幕，后台立即开跑', 'Instant background AI packaging (script, voice, BGM, captions)');
  btn.onclick = async () => {
    if (active || done) {
      closePreview();
      openPackagerModal(j, latest.id);
      return;
    }
    const created = await submitPackJob(j, { auto_plan: true, bgm: 'auto', style: 'auto', voice: 'auto', aspect: 'auto' });
    if (created) {
      if ($('previewStatus')) {
        $('previewStatus').textContent = L('已后台启动 AI 精包装，进度会实时刷新', 'AI packaging started in background. Progress updates live.');
      }
      showPackToast(L('已后台启动 AI 精包装，点按钮可随时看进度', 'AI packaging started in background.'));
    }
  };

  cfgBtn.replaceChildren(svgIcon('sliders', 15));
  const cfgTip = L('自定义精包装参数（风格 / 双语 / 串剪）', 'Customize packaging (style, bilingual, multi-clip)');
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
        <div class="packTitleWrap">
          <strong id="packModalHeading"></strong>
          <span class="packEngineTag">AI Director · Lyria · Cloud Run 5x</span>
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
  if (!raw) return L('未命名素材', 'Untitled Clip');
  return raw.split(/[。！？!?\n]/)[0].trim().slice(0, 28) || raw.slice(0, 28);
}

function _packStageText(job) {
  if (!job) return '';
  const map = {
    dispatching: L('已接收，正在后台调度云端', 'Accepted, dispatching to cloud'),
    queued: L('已提交云端，等待渲染启动', 'Queued in cloud'),
    download: L('正在拉取素材并识别画幅', 'Loading media & detecting aspect'),
    plan: L('AI 导演正在策划口播、配乐与版式', 'AI Director crafting script, style & music'),
    tts: L('正在并行合成高清人声与 AI 原创配乐', 'Synthesizing Chirp 3 HD voice & Lyria BGM'),
    stt: L('正在声学词级字幕对齐', 'Aligning word-level captions'),
    compose: L('正在组装动态包装与侧链混音', 'Composing overlays & ducking mix'),
    render: L('Cloud Run 5 并发无损渲染中', 'Rendering on 5x Cloud Run instances'),
    deliver: L('云端音画封装与交付中', 'Muxing & delivering in cloud'),
    done: L('精包装成片已完成', 'Packaged reel ready'),
    failed: L('精包装未完成', 'Packaging failed')
  };
  if (lang === 'en') return map[job.stage] || map[job.status] || job.stage_label || 'Processing';
  return job.stage_label || map[job.stage] || map[job.status] || '处理中';
}

function _styleLabel(st) {
  const map = {
    auto: L('AI 自动', 'AI Auto'),
    'noir-gold': L('黑金暗房', 'Noir Gold'),
    'editorial-light': L('极简杂志', 'Editorial'),
    'pop-vivid': L('活力轻快', 'Pop Vivid')
  };
  return map[st] || st;
}

function _aspectLabel(a) {
  const map = { portrait: '9:16', landscape: '16:9', square: '1:1', auto: L('自动画幅', 'Auto') };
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
  if (hasActivePackJobs()) ensurePackListTicker();
  modal.focus();
}

function renderPackagerModal(sourceJob) {
  const j = sourceJob || findJobById(packagerModalSourceId);
  if (!j || !isPackagerOpen()) return;
  $('packModalHeading').textContent = L('精包装成片', 'Package Reel');
  $('closePackager').setAttribute('aria-label', L('关闭', 'Close'));
  const body = $('packBody');
  // Preserve form edits while user is typing if staying on form view
  const activeJobObj = packagerActiveId ? packJobsForSource(j.id).find(x => x.id === packagerActiveId) : null;
  if (!activeJobObj && body.querySelector('.packForm') && body.dataset.renderedFor === `form:${j.id}:${lang}:${packagerStatus.is_admin ? 1 : 0}`) {
    return;
  }
  body.dataset.renderedFor = activeJobObj ? `job:${activeJobObj.id}` : `form:${j.id}:${lang}:${packagerStatus.is_admin ? 1 : 0}`;
  body.replaceChildren();

  const isImgSource = jobKind(j) === 'image';
  const related = packJobsForSource(j.id);

  const srcBar = tx('div', '', 'packSourceBar');
  srcBar.append(
    tx('span', isImgSource ? L('图片源', 'Image') : L('视频源', 'Video'), 'packBadge'),
    tx('span', packagerModalDir?.title || _shortJobTitle(j), 'packSourceTitle')
  );
  if (activeJobObj) {
    const backBtn = tx('button', L('新建包装', 'New Version'), 'ghostBtn packSmallBtn');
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
    hist.append(tx('div', L(`本作品精包装记录（${related.length}）`, `Packaged Versions (${related.length})`), 'packHistTitle'));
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
        _aspectLabel(item.aspect),
        item.four_k ? '4K' : '1080p',
        item.bilingual ? L('双语', 'Bi') : '',
        item.duration ? `${item.duration}s` : '',
        _fmtBytes(item.size_bytes)
      ].filter(Boolean).join(' · ');
      row.append(
        tx('span', item.title || item.id, 'packHistName'),
        tx('span', meta ? `${stTxt} · ${meta}` : stTxt, 'packHistMeta')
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
  head.append(tx('strong', _packStageText(item)), tx('span', `${Math.max(0, Math.min(100, Number(item.progress) || 0))}%`, 'packPct'));
  box.append(head);

  const tags = [
    _aspectLabel(item.aspect),
    _styleLabel(item.style),
    item.four_k ? '4K' : '1080p',
    item.bgm !== 'off' ? L('AI 配乐', 'AI BGM') : '',
    item.bilingual ? L('中英双语', 'Bilingual') : '',
    (item.extra_job_ids?.length ? L(`${item.extra_job_ids.length + 1} 段串剪`, `${item.extra_job_ids.length + 1} Clips`) : '')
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
      ['plan', L('AI 策划', 'AI Plan')],
      ['tts', L('配音+配乐', 'Voice+BGM')],
      ['stt', L('词级字幕', 'Captions')],
      ['render', L('5 并发渲染', '5x Render')],
      ['deliver', L('封装交付', 'Deliver')]
    ];
    const idxMap = { dispatching: -1, queued: -1, download: -1, plan: 0, tts: 1, stt: 2, compose: 2, render: 3, deliver: 4, done: 5 };
    const curIdx = idxMap[item.stage] ?? 0;
    const stepper = tx('div', '', 'packStepper');
    steps.forEach(([, label], i) => {
      const cls = i < curIdx ? 'packStep isDone' : (i === curIdx ? 'packStep isNow' : 'packStep');
      stepper.append(tx('span', label, cls));
    });
    box.append(stepper);
    if (item.script) {
      box.append(tx('p', L('AI 口播稿：', 'AI Script: ') + item.script, 'packScriptPreview'));
    }
    box.append(tx('p', L('后台全自动执行中，关闭此窗不影响进度，作品卡片会实时同步。', 'Running automatically in background. Safe to close; cards update live.'), 'packHint'));
  } else if (item.status === 'done') {
    const vid = document.createElement('video');
    vid.className = 'packVideo';
    vid.controls = true;
    vid.playsInline = true;
    vid.preload = 'metadata';
    vid.src = item.media_url;
    box.append(vid);

    const metaBits = [
      item.title || '',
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
      box.append(tx('p', L(`云端成片保留 ${packagerStatus.retention_days} 天，请及时下载保存。`, `Cloud files stay for ${packagerStatus.retention_days} days; please download to keep.`), 'packHint'));
    }
  } else {
    box.append(tx('p', item.error || L('精包装未能完成，请重试。', 'Packaging failed. Please retry.'), 'packErr'));
    const retry = tx('button', L('重新发起', 'Try Again'), 'ghostBtn');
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

  // Hero zero-think callout
  const heroBox = tx('div', '', 'packAutoHero');
  heroBox.append(
    tx('strong', L('点一下直接出片，AI 全权操刀', 'One Click, AI Directs Everything')),
    tx('p', L('自动按画面与时长撰写口播旁白、匹配 Chirp 3 HD 人声与 Lyria-002 原创配乐、自动识别 9:16 竖屏/16:9 横屏并做词级高亮字幕。', 'AI automatically writes duration-fit narration, selects studio voice & Lyria-002 BGM, adapts 9:16/16:9 aspect, and adds highlighted captions.'))
  );
  form.append(heroBox);

  // Compact 1-tap style selector
  const styleField = tx('div', '', 'packField');
  styleField.append(tx('label', L('视觉风格', 'Visual Style')));
  const styleSeg = tx('div', '', 'segGroup miniSeg packWrapSeg');
  const styleList = packagerStatus.styles.length ? packagerStatus.styles : [
    { id: 'auto', zh: 'AI 自动', en: 'AI Auto' },
    { id: 'noir-gold', zh: '黑金暗房', en: 'Noir Gold' },
    { id: 'editorial-light', zh: '极简杂志', en: 'Editorial' },
    { id: 'pop-vivid', zh: '活力轻快', en: 'Pop Vivid' }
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

  // Quick toggles row: AI BGM (on), Bilingual (off), 4K (off)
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
  const bgmTog = makeChip('packBgm', 'AI 原创配乐（自动避让人声）', 'AI BGM (Auto-Duck)', true);
  const biTog = makeChip('packBi', '中英双语字幕', 'Bilingual Captions', false);
  const fkTog = makeChip('pack4k', '4K 超清', '4K UHD', false);
  toggles.append(bgmTog.lbl, biTog.lbl, fkTog.lbl);
  form.append(toggles);

  // Admin-only Drive toggle
  let driveChk = null;
  if (packagerStatus.is_admin) {
    const driveRow = tx('label', '', 'packDriveToggle');
    driveChk = document.createElement('input');
    driveChk.type = 'checkbox';
    driveChk.checked = true;
    driveRow.append(
      driveChk,
      tx('span', L('同步归档 30 TiB Google Drive（ai-workspace/renders）并登记台账', 'Archive to 30 TiB Google Drive & append ledger'))
    );
    form.append(driveRow);
  } else {
    form.append(tx('p', L(`公开访客模式：成片在云端保留 ${packagerStatus.retention_days} 天，完成后可在线播放并下载 MP4。`, `Guest mode: packaged reels stay in cloud for ${packagerStatus.retention_days} days.`), 'packHint'));
  }

  // Collapsible advanced customization drawer (hidden by default so user never has to think)
  const adv = document.createElement('details');
  adv.className = 'packAdvFold';
  adv.append(tx('summary', L('高级自定义（留空即由 AI 自动决定：旁白 / 声线 / 画幅 / 多片段串剪 / 尾版图）', 'Advanced Overrides (Optional: Script, Voice, Multi-Clip, Outro)')));
  const advBody = tx('div', '', 'packAdvBody');

  // Optional custom script
  const scField = tx('div', '', 'packField');
  scField.append(tx('label', L('自定义旁白文案（留空由 AI 导演自动撰写）', 'Custom Narration (Leave blank for AI Director)')));
  const scriptInput = document.createElement('textarea');
  scriptInput.rows = 2;
  scriptInput.maxLength = 600;
  scriptInput.placeholder = L('留空即可，AI 会按视频时长和画面内容写出自然口播稿…', 'Leave blank — AI writes duration-fit narration automatically…');
  scField.append(scriptInput);
  advBody.append(scField);

  // Voice + Aspect row
  const rVA = tx('div', '', 'packGrid2');
  const vField = tx('div', '', 'packField');
  vField.append(tx('label', L('人声声线', 'Voice')));
  const voiceSel = document.createElement('select');
  for (const v of (packagerStatus.voices.length ? packagerStatus.voices : [{ id: 'auto', zh: 'AI 自动匹配声线', en: 'AI Auto Voice' }])) {
    const opt = document.createElement('option');
    opt.value = v.id;
    opt.textContent = lang === 'en' ? (v.en || v.id) : (v.zh || v.id);
    voiceSel.append(opt);
  }
  vField.append(voiceSel);

  const aField = tx('div', '', 'packField');
  aField.append(tx('label', L('输出画幅', 'Canvas Aspect')));
  const aspectSel = document.createElement('select');
  for (const [val, zh, en] of [
    ['auto', '自动识别原片画幅（推荐）', 'Auto-detect from source'],
    ['portrait', '9:16 竖屏（抖音/小红书）', '9:16 Portrait'],
    ['landscape', '16:9 横屏', '16:9 Landscape'],
    ['square', '1:1 方形', '1:1 Square']
  ]) {
    const opt = document.createElement('option');
    opt.value = val;
    opt.textContent = L(zh, en);
    aspectSel.append(opt);
  }
  aField.append(aspectSel);
  rVA.append(vField, aField);
  advBody.append(rVA);

  // Title + Tag overrides
  const rTT = tx('div', '', 'packGrid2');
  const tField = tx('div', '', 'packField');
  tField.append(tx('label', L('主标题（留空 AI 生成）', 'Main Title (Optional)')));
  const titleInput = document.createElement('input');
  titleInput.type = 'text';
  titleInput.maxLength = 60;
  titleInput.placeholder = L('留空自动起商业标题', 'Auto-generated if blank');
  tField.append(titleInput);

  const tgField = tx('div', '', 'packField');
  tgField.append(tx('label', L('顶部角标（留空 AI 生成）', 'Top Kicker (Optional)')));
  const tagInput = document.createElement('input');
  tagInput.type = 'text';
  tagInput.maxLength = 36;
  tagInput.placeholder = L('留空自动生成角标', 'Auto-generated if blank');
  tgField.append(tagInput);
  rTT.append(tField, tgField);
  advBody.append(rTT);

  // Outro image + multi-clip stitching (for video sources)
  let outroSel = null;
  let outroTitleInput = null;
  const extraChecks = [];
  if (!isImgSource) {
    const defaultOutro = pickDefaultOutroImage(sourceJob, packagerModalDir);
    const doneImages = jobs.filter(x => jobKind(x) === 'image' && x.state === 'done' && x.media_ready);
    const rOut = tx('div', '', 'packGrid2');
    const oField = tx('div', '', 'packField');
    oField.append(tx('label', L('尾版定帧图', 'Outro Card Image')));
    outroSel = document.createElement('select');
    const noneOpt = document.createElement('option');
    noneOpt.value = '';
    noneOpt.textContent = L('不添加片尾图', 'No outro image');
    outroSel.append(noneOpt);
    for (const img of doneImages.slice(0, 24)) {
      const opt = document.createElement('option');
      opt.value = img.id;
      opt.textContent = _shortJobTitle(img) + ' (' + detailDate(img.created) + ')';
      if (defaultOutro && img.id === defaultOutro.id) opt.selected = true;
      outroSel.append(opt);
    }
    oField.append(outroSel);

    const otField = tx('div', '', 'packField');
    otField.append(tx('label', L('尾版标题（留空 AI 生成）', 'Outro Title (Optional)')));
    outroTitleInput = document.createElement('input');
    outroTitleInput.type = 'text';
    outroTitleInput.maxLength = 60;
    outroTitleInput.placeholder = L('留空自动写尾版金句', 'Auto-generated if blank');
    otField.append(outroTitleInput);
    rOut.append(oField, otField);
    advBody.append(rOut);

    const otherVideos = jobs.filter(x => jobKind(x) === 'video' && x.id !== sourceJob.id && x.state === 'done' && x.media_ready).slice(0, 12);
    if (otherVideos.length) {
      const mField = tx('div', '', 'packField');
      mField.append(tx('label', L('多片段串剪（可选，最多额外勾选 4 个视频按序无缝淡入衔接）', 'Multi-Clip Stitch (Optional, pick up to 4 more videos)')));
      const mList = tx('div', '', 'packMultiList');
      for (const ov of otherVideos) {
        const row = tx('label', '', 'packMultiItem');
        const cb = document.createElement('input');
        cb.type = 'checkbox';
        cb.value = ov.id;
        cb.onchange = () => {
          const picked = extraChecks.filter(x => x.checked);
          if (picked.length > 4) cb.checked = false;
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
  const submitBtn = iconBtn('sparkles', L('立即启动 AI 精包装', 'Start AI Packaging'), 'primary', 14);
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
      msgEl.textContent = formatUserError(err, '精包装提交失败，请稍后重试。', 'Could not start packaging. Please retry.');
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
