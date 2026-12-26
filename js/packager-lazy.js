'use strict';

// ---------- Lazy-Loaded Cloud Packager Workspace (Prototype C -> Production, clean89) ----------
let _pkgStatusCache = null;
let _pkgStatusPromise = null;
let _pkgPollTimer = 0;
let _pkgUnsubSse = null;
let _pkgSubmitting = false;

const PKG_STYLE_SWATCHES = {
  auto: ['#2a4a1a', '#edf0e5', '#d4a359'],
  'noir-gold': ['#141614', '#d4a359', '#f0f2ea'],
  'editorial-light': ['#f4f5ef', '#2a4a1a', '#182018'],
  'pop-vivid': ['#f59e0b', '#10b981', '#2563eb']
};

function stopPackagerPoll() {
  if (_pkgPollTimer) {
    clearTimeout(_pkgPollTimer);
    _pkgPollTimer = 0;
  }
  if (typeof _pkgUnsubSse === 'function') {
    _pkgUnsubSse();
    _pkgUnsubSse = null;
  }
}

async function fetchPackagerStatus(force = false) {
  if (_pkgStatusCache && !force) return _pkgStatusCache;
  if (_pkgStatusPromise && !force) return _pkgStatusPromise;
  _pkgStatusPromise = api('packager/status').then(res => {
    _pkgStatusCache = res && typeof res === 'object' ? res : { enabled: false };
    if (window.FeimuStore) {
      window.FeimuStore.set('packagerStatus', _pkgStatusCache);
      window.FeimuStore.set('packagerEnabled', Boolean(_pkgStatusCache.enabled));
    }
    return _pkgStatusCache;
  }).catch(() => ({ enabled: false })).finally(() => {
    _pkgStatusPromise = null;
  });
  return _pkgStatusPromise;
}

function pkgStageIndex(job) {
  if (!job) return -1;
  const st = String(job.status || '');
  const sg = String(job.stage || '').toLowerCase();
  const p = Number(job.progress || 0);
  if (st === 'done') return 4;
  if (sg.includes('render') || sg.includes('sub') || sg.includes('encode') || sg.includes('mux') || p >= 55) return 2;
  if (sg.includes('tts') || sg.includes('voice') || sg.includes('audio') || sg.includes('plan') || st === 'running' || p >= 20) return 1;
  return 0;
}

function renderPackagerTracker(container, items, sourceJob) {
  container.replaceChildren();
  const list = Array.isArray(items) ? items : [];
  if (!list.length) {
    container.append(tx('p', L('尚未创建精包装成片，右侧选定风格与声线即可一键云端出片。', 'No packaged film yet. Choose style & voice on the right to render in the cloud.'), 'pkgEmptyHint'));
    return;
  }

  const latest = list[0];
  const st = latest.status || 'queued';
  const box = tx('div', '', 'pkgTracker is-' + st);
  const head = tx('div', '', 'pkgTrackerHead');
  head.append(
    tx('strong', latest.title || L('飞幕精装成片', 'Packaged Film')),
    tx('span', st === 'done' ? L('已完成', 'Ready') : st === 'failed' ? L('未完成', 'Failed') : `${Number(latest.progress || 0)}%`, 'pill')
  );
  head.lastChild.dataset.state = st === 'done' ? 'done' : st === 'failed' ? 'failed' : 'running';
  box.append(head);

  if (st === 'queued' || st === 'running') {
    const idx = pkgStageIndex(latest);
    const steps = tx('div', '', 'pkgSteps');
    const stepLabels = [L('已提交', 'Queued'), L('配音策划', 'Voice'), L('模板渲染', 'Render'), L('成片就绪', 'Done')];
    stepLabels.forEach((lbl, i) => {
      const s = tx('span', '', 'pkgStep' + (i < idx ? ' isDone' : i === idx ? ' isCurrent' : ''));
      s.append(tx('i', '', 'jobStepDot'), tx('em', lbl));
      steps.append(s);
    });
    const prog = document.createElement('progress');
    prog.max = 100;
    prog.value = Math.max(6, Math.min(99, Number(latest.progress || 8)));
    box.append(steps, prog, tx('p', latest.stage_label || L('云端渲染中，请稍候…', 'Rendering in cloud…'), 'statusLine'));
  } else if (st === 'failed') {
    box.append(tx('p', latest.error || L('云端精包装未完成，请重试。', 'Cloud packaging failed. Please retry.'), 'statusLine statusErr'));
  } else if (st === 'done' && latest.media_url) {
    const vid = document.createElement('video');
    vid.className = 'pkgVideoPlayer';
    vid.controls = true;
    vid.playsInline = true;
    vid.preload = 'metadata';
    vid.src = latest.media_url;
    if (sourceJob && sourceJob.media_ready) vid.poster = thumbUrl(sourceJob, 'lg');
    box.append(vid);

    const acts = tx('div', '', 'pkgDoneActs');
    const dl = document.createElement('a');
    dl.className = 'actBtn actPrimary';
    dl.href = latest.download_url || (latest.media_url + '?download=1');
    dl.download = `feimu-pack-${latest.id}.mp4`;
    dl.append(svgIcon('download', 13), document.createTextNode(L('下载精装成片', 'Download Master')));
    acts.append(dl);
    if (latest.drive_link) {
      const drv = document.createElement('a');
      drv.className = 'actBtn';
      drv.href = latest.drive_link;
      drv.target = '_blank';
      drv.rel = 'noopener noreferrer';
      drv.append(svgIcon('share', 13), document.createTextNode(L('云盘查看', 'Open Drive')));
      acts.append(drv);
    }
    box.append(acts);
  }
  container.append(box);

  if (list.length > 1) {
    const hist = tx('div', '', 'pkgHistory');
    hist.append(tx('span', L(`历史精包装 (${list.length - 1})`, `Earlier renders (${list.length - 1})`), 'pkgHistLabel'));
    for (const item of list.slice(1, 4)) {
      const row = tx('div', '', 'pkgHistRow');
      row.append(tx('span', item.title || item.id, 'pkgHistTitle'));
      if (item.status === 'done' && item.download_url) {
        const a = document.createElement('a');
        a.className = 'textBtn';
        a.href = item.download_url;
        a.download = `feimu-pack-${item.id}.mp4`;
        a.textContent = L('下载', 'Download');
        row.append(a);
      } else {
        row.append(tx('span', item.status === 'failed' ? L('失败', 'Failed') : `${item.progress || 0}%`, 'micro'));
      }
      hist.append(row);
    }
    container.append(hist);
  }
}

function renderPackagerPanel(container, j, statusObj) {
  stopPackagerPoll();
  container.replaceChildren();
  const isOn = Boolean(statusObj?.enabled);
  if (!isOn) {
    container.append(tx('p', L('当前环境未配置云端精包装服务，请使用「无损画质精修」或「高阶模型重拍」。', 'Cloud packager is not configured on this server. Use Lossless Upscale or Pro Remaster.'), 'statusLine'));
    return;
  }

  const split = tx('div', '', 'pkgSplit');
  const left = tx('div', '', 'pkgLeft');
  const right = tx('div', '', 'pkgRight');

  const previewCard = tx('div', '', 'pkgSourceCard');
  if (j.media_ready) {
    const im = document.createElement('img');
    im.src = thumbUrl(j, 'lg');
    im.alt = '';
    im.onerror = () => im.remove();
    previewCard.append(im);
  }
  const srcCaption = tx('div', '', 'pkgSourceCap');
  const titleTxt = (refineDirCtx?.title || j.brief || j.prompt || '').replace(/\s+/g, ' ').trim().slice(0, 40) || L('当前成片', 'Selected Film');
  srcCaption.append(
    tx('strong', titleTxt),
    tx('span', [L(`${j.total_seconds || j.seconds || 0} 秒`, `${j.total_seconds || j.seconds || 0}s`), j.shots?.length ? L(`${j.shots.length} 镜`, `${j.shots.length} shots`) : '', displayModelName(j.gpu)].filter(Boolean).join(' · '))
  );
  previewCard.append(srcCaption);
  left.append(previewCard);

  const trackerWrap = tx('div', '', 'pkgTrackerWrap');
  trackerWrap.append(tx('p', L('正在读取精包装状态…', 'Checking packaging history…'), 'statusLine'));
  left.append(trackerWrap);

  let currentItems = [];
  const syncActivePack = async () => {
    if (!isRefineOpen() || refineSourceId !== j.id) return;
    const active = currentItems.find(x => x.status === 'queued' || x.status === 'running');
    if (!active) return;
    try {
      const r = await api('packager/job/' + encodeURIComponent(active.id));
      if (r?.job) {
        const idx = currentItems.findIndex(x => x.id === r.job.id);
        if (idx >= 0) currentItems[idx] = r.job;
        renderPackagerTracker(trackerWrap, currentItems, j);
        if (r.job.status === 'done' && typeof showFloatToast === 'function') {
          showFloatToast(L('云端精包装成片已就绪', 'Packaged master video is ready'), 4200);
        }
      }
    } catch {}
  };
  const pollActive = () => {
    if (_pkgPollTimer) {
      clearTimeout(_pkgPollTimer);
      _pkgPollTimer = 0;
    }
    if (!isRefineOpen() || refineSourceId !== j.id) return;
    const active = currentItems.find(x => x.status === 'queued' || x.status === 'running');
    if (!active) return;
    const sseOk = typeof isSseHealthy === 'function' && isSseHealthy();
    _pkgPollTimer = setTimeout(async () => {
      await syncActivePack();
      pollActive();
    }, sseOk ? 18000 : 3500);
  };
  if (window.FeimuStore?.on) {
    _pkgUnsubSse = window.FeimuStore.on('packager:update', ev => {
      if (!isRefineOpen() || refineSourceId !== j.id) return;
      if (!ev?.job_id || currentItems.some(x => x.id === ev.job_id)) {
        syncActivePack().then(pollActive);
      }
    });
  }

  api('packager/list?source_job_id=' + encodeURIComponent(j.id)).then(r => {
    if (!isRefineOpen() || refineSourceId !== j.id) return;
    currentItems = Array.isArray(r?.items) ? r.items : [];
    renderPackagerTracker(trackerWrap, currentItems, j);
    pollActive();
  }).catch(() => {
    if (!isRefineOpen() || refineSourceId !== j.id) return;
    renderPackagerTracker(trackerWrap, [], j);
  });

  // Form state
  let chosenStyle = 'editorial-light';
  let chosenVoice = 'auto';
  let bilingual = true;
  let fourK = false;
  let bgmOn = true;
  let saveToDrive = false;

  const form = document.createElement('form');
  form.className = 'refineForm';

  // 1) Style visual cards
  const styleLbl = tx('label', L('包装视觉风格', 'Visual Packaging Style'), 'pkgFieldLabel');
  const styleGrid = tx('div', '', 'pkgStyleGrid');
  const styles = Array.isArray(statusObj?.styles) && statusObj.styles.length
    ? statusObj.styles
    : [
        { id: 'auto', zh: 'AI 自动', en: 'AI Auto' },
        { id: 'noir-gold', zh: '黑金暗房', en: 'Noir Gold' },
        { id: 'editorial-light', zh: '极简杂志', en: 'Editorial' },
        { id: 'pop-vivid', zh: '活力轻快', en: 'Pop Vivid' }
      ];
  for (const s of styles) {
    const b = tx('button', '', 'pkgStyleCard' + (chosenStyle === s.id ? ' isSelected' : ''));
    b.type = 'button';
    b.dataset.style = s.id;
    const swRow = tx('span', '', 'pkgSwatchRow');
    for (const hex of (PKG_STYLE_SWATCHES[s.id] || PKG_STYLE_SWATCHES.auto)) {
      const dot = tx('i', '', 'pkgSwatch');
      dot.style.background = hex;
      swRow.append(dot);
    }
    b.append(swRow, tx('span', L(s.zh, s.en), 'pkgStyleName'));
    b.onclick = () => {
      chosenStyle = s.id;
      for (const el of styleGrid.querySelectorAll('.pkgStyleCard')) {
        el.classList.toggle('isSelected', el.dataset.style === chosenStyle);
      }
    };
    styleGrid.append(b);
  }
  form.append(styleLbl, styleGrid);

  // 2) Voice selector
  const voiceLbl = tx('label', L('旁白声线（Chirp3 HD）', 'Voiceover (Chirp3 HD)'), 'pkgFieldLabel');
  const voiceSel = document.createElement('select');
  voiceSel.className = 'pkgSelect';
  const voices = Array.isArray(statusObj?.voices) && statusObj.voices.length
    ? statusObj.voices
    : [{ id: 'auto', zh: 'AI 自动匹配声线', en: 'AI Auto Voice' }];
  for (const v of voices) {
    const opt = document.createElement('option');
    opt.value = v.id;
    opt.textContent = L(v.zh, v.en);
    voiceSel.append(opt);
  }
  voiceSel.value = chosenVoice;
  voiceSel.onchange = () => { chosenVoice = voiceSel.value; };
  form.append(voiceLbl, voiceSel);

  // 3) Toggle chips
  const togRow = tx('div', '', 'pkgToggleRow');
  const makeToggle = (label, getVal, setVal) => {
    const b = tx('button', label, 'pkgToggleChip' + (getVal() ? ' isOn' : ''));
    b.type = 'button';
    b.setAttribute('aria-pressed', String(getVal()));
    b.onclick = () => {
      const next = !getVal();
      setVal(next);
      b.classList.toggle('isOn', next);
      b.setAttribute('aria-pressed', String(next));
    };
    return b;
  };
  togRow.append(
    makeToggle(L('双语字幕', 'Bilingual Subs'), () => bilingual, v => { bilingual = v; }),
    makeToggle(L('4K 母版', '4K Master'), () => fourK, v => { fourK = v; }),
    makeToggle(L('智能配乐', 'Auto BGM'), () => bgmOn, v => { bgmOn = v; })
  );
  if (statusObj?.is_admin) {
    togRow.append(makeToggle(L('同步云盘', 'Save to Drive'), () => saveToDrive, v => { saveToDrive = v; }));
  }
  form.append(togRow);

  // 4) Optional title & voiceover script
  const titleInp = document.createElement('input');
  titleInp.type = 'text';
  titleInp.maxLength = 60;
  titleInp.className = 'pkgInput';
  titleInp.placeholder = L('可选：成片片头标题（留空由 AI 策划）', 'Optional: opening title (AI plans if empty)');
  const scriptWrap = tx('div', '', 'refineNoteWrap');
  const scriptTa = document.createElement('textarea');
  scriptTa.rows = 2;
  scriptTa.maxLength = 600;
  scriptTa.placeholder = L('可选：旁白口播稿（留空则由 AI 导演按画面自动撰写并配音）', 'Optional: voiceover script (AI director writes & voices if empty)');
  scriptWrap.append(scriptTa);
  form.append(titleInp, scriptWrap);

  const errEl = tx('p', '', 'refineErr');
  errEl.hidden = true;
  form.append(errEl);

  const foot = tx('div', '', 'refineFoot');
  const cancelBtn = tx('button', L('取消', 'Cancel'), 'ghostBtn');
  cancelBtn.type = 'button';
  cancelBtn.onclick = () => closeRefineModal();
  const goBtn = iconBtn('sparkles', L('开始云端精包装', 'Start Packaging'), 'primary', 14);
  goBtn.type = 'submit';
  foot.append(cancelBtn, goBtn);
  form.append(foot);

  form.onsubmit = async e => {
    e.preventDefault();
    if (_pkgSubmitting) return;
    _pkgSubmitting = true;
    errEl.hidden = true;
    goBtn.disabled = true;
    goBtn.textContent = L('正在提交云端…', 'Submitting…');
    try {
      const script = scriptTa.value.trim();
      const res = await api('packager/submit', {
        source_job_id: j.id,
        source_watch_token: j.watch_token || jobToken(j.id) || '',
        style: chosenStyle,
        voice: chosenVoice,
        aspect: 'auto',
        bilingual,
        four_k: fourK,
        bgm: bgmOn ? 'auto' : 'off',
        save_to_drive: saveToDrive,
        title: titleInp.value.trim(),
        script,
        auto_plan: !script
      });
      if (res?.job) {
        currentItems = [res.job, ...currentItems.filter(x => x.id !== res.job.id)];
        renderPackagerTracker(trackerWrap, currentItems, j);
        pollActive();
        if (typeof showFloatToast === 'function') {
          showFloatToast(L('已提交云端精包装，左侧可实时查看 4 阶段进度', 'Cloud packaging started; track live progress on the left'), 4200);
        }
      }
    } catch (err) {
      errEl.textContent = formatUserError(err, '云端精包装提交失败，请重试。', 'Cloud packaging failed. Please retry.');
      errEl.hidden = false;
    } finally {
      _pkgSubmitting = false;
      goBtn.disabled = false;
      goBtn.replaceChildren(svgIcon('sparkles', 14), document.createTextNode(L('开始云端精包装', 'Start Packaging')));
    }
  };

  right.append(form);
  split.append(left, right);
  container.append(split);
}
