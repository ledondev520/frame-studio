'use strict';

// Lazy-loaded Storyboard Timed Animatic & Visual Bible Modal (clean86)
function _releaseVideosIn(root) {
  if (!root || typeof root.querySelectorAll !== 'function') return;
  for (const v of root.querySelectorAll('video')) {
    try {
      v.onended = null;
      v.onerror = null;
      v.pause();
      v.removeAttribute('src');
      v.load();
    } catch {}
  }
  if (sbState.animBlobUrl) {
    try { URL.revokeObjectURL(sbState.animBlobUrl); } catch {}
    sbState.animBlobUrl = '';
  }
}

function _stopAnimatic() {
  sbState.animPlaying = false;
  if (sbState.animTimer) {
    clearTimeout(sbState.animTimer);
    sbState.animTimer = null;
  }
}

function _animMediaForShot(sh) {
  if (!sh) return null;
  if (sh.video_job_id) {
    const vj = findJobById(sh.video_job_id);
    if (vj && vj.state === 'done' && vj.media_ready) return { kind: 'video', job: vj };
  }
  const af = _activeFrame(sh, 'first');
  if (af?.job_id) {
    const ij = findJobById(af.job_id);
    if (ij && ij.state === 'done' && ij.media_ready) return { kind: 'image', job: ij };
  }
  return null;
}

function _patchAnimaticInPlace() {
  const ov = $('sbOverlay');
  if (!ov || !sbState.open || !sbState.animOpen) {
    if (typeof _renderStoryboardDrawer === 'function') _renderStoryboardDrawer(true);
    return;
  }
  const curPanel = ov.querySelector('.sbAnimatic');
  if (!curPanel) {
    if (typeof _renderStoryboardDrawer === 'function') _renderStoryboardDrawer(true);
    return;
  }
  _releaseVideosIn(curPanel);
  const nextPanel = _renderAnimaticPanel();
  curPanel.replaceWith(nextPanel);
}

function _scheduleAnimNext() {
  if (!sbState.animPlaying || !sbState.animOpen) return;
  const shots = sbState.sb?.shots || [];
  if (!shots.length) return;
  const cur = shots[sbState.animIdx] || shots[0];
  const ms = Math.max(1500, (Number(cur.seconds) || 4) * 1000);
  sbState.animTimer = setTimeout(() => {
    if (!sbState.animPlaying) return;
    sbState.animIdx = (sbState.animIdx + 1) % shots.length;
    _patchAnimaticInPlace();
    _scheduleAnimNext();
  }, ms);
}

function _renderAnimaticPanel() {
  const shots = sbState.sb?.shots || [];
  const cur = shots[sbState.animIdx] || shots[0];
  const animGen = ++sbState.animGen;
  const wrap = tx('div', '', 'sbAnimatic');
  const stage = tx('div', '', 'sbAnimStage');
  const m = cur ? _animMediaForShot(cur) : null;

  if (m?.kind === 'video') {
    const v = document.createElement('video');
    v.poster = thumbUrl(m.job, 'sm');
    v.autoplay = true;
    v.muted = false;
    v.playsInline = true;
    v.preload = 'auto';
    const startPlay = () => {
      const p = v.play();
      if (p && typeof p.catch === 'function') {
        p.catch(() => { v.muted = true; v.play().catch(() => {}); });
      }
    };
    const fallbackSrc = mediaUrl(m.job, m.job.preview_status === 'ready');
    if (typeof PreviewCache !== 'undefined' && PreviewCache?.get) {
      PreviewCache.get(m.job).then(blob => {
        if (animGen !== sbState.animGen || !stage.contains(v)) return;
        if (blob) {
          if (sbState.animBlobUrl) {
            try { URL.revokeObjectURL(sbState.animBlobUrl); } catch {}
          }
          sbState.animBlobUrl = URL.createObjectURL(blob);
          v.src = sbState.animBlobUrl;
        } else {
          v.src = fallbackSrc;
        }
        startPlay();
      }).catch(() => {
        if (animGen !== sbState.animGen || !stage.contains(v)) return;
        v.src = fallbackSrc;
        startPlay();
      });
    } else {
      v.src = fallbackSrc;
      startPlay();
    }
    stage.append(v);
  } else if (m?.kind === 'image') {
    const img = document.createElement('img');
    img.src = thumbUrl(m.job, 'lg');
    img.decoding = 'async';
    img.alt = cur.title || cur.id;
    stage.append(img);
  } else {
    stage.append(tx('span', L('尚未生成此镜画面，先点击「锁静帧」预览动态节奏', 'No frame yet — click Keyframes to populate animatic'), 'sbSlotEmpty'));
  }

  // Gently prewarm the next shot's preview while watching current shot
  if (shots.length > 1) {
    const nextShot = shots[(sbState.animIdx + 1) % shots.length];
    const nm = _animMediaForShot(nextShot);
    if (nm?.kind === 'video' && typeof warmPreview === 'function') warmPreview(nm.job);
    else if (nm?.kind === 'image' && typeof warmImagePreview === 'function') warmImagePreview(nm.job);
  }

  if (cur) {
    const hud = tx('div', '', 'sbAnimHud');
    hud.append(tx('div', `${cur.id} · ${cur.shot_size} · ${cur.lens} · ${cur.camera_move} · ${cur.seconds}s`, 'sbAnimHudTop'));
    const voTxt = cur.audio?.vo || cur.title || cur.motion_prompt;
    if (voTxt) hud.append(tx('div', voTxt, 'sbAnimHudVo'));
    stage.append(hud);
  }

  const ctrl = tx('div', '', 'sbAnimControls');
  const playBtn = tx('button', '', 'sbIconMini isActive');
  playBtn.type = 'button';
  playBtn.title = sbState.animPlaying ? L('暂停', 'Pause') : L('播放预演', 'Play Animatic');
  playBtn.append(svgIcon(sbState.animPlaying ? 'pause' : 'play', 14));
  playBtn.onclick = () => {
    if (sbState.animPlaying) _stopAnimatic();
    else { sbState.animPlaying = true; _scheduleAnimNext(); }
    _patchAnimaticInPlace();
  };

  const segs = tx('div', '', 'sbAnimSegments');
  shots.forEach((s, idx) => {
    const b = tx('button', '', 'sbAnimSeg' + (idx < sbState.animIdx ? ' isPast' : idx === sbState.animIdx ? ' isCur' : ''));
    b.type = 'button';
    b.title = `${s.id} (${s.seconds}s)`;
    b.onclick = () => {
      _stopAnimatic();
      sbState.animIdx = idx;
      _patchAnimaticInPlace();
    };
    segs.append(b);
  });

  const elapsed = shots.slice(0, sbState.animIdx).reduce((a, b) => a + (Number(b.seconds) || 0), 0);
  const total = shots.reduce((a, b) => a + (Number(b.seconds) || 0), 0);
  ctrl.append(playBtn, segs, tx('span', `${elapsed}s / ${total}s`, 'sbAnimTime'));
  wrap.append(stage, ctrl);
  return wrap;
}

function _renderBibleModal() {
  const overlay = _ensureSbOverlay();
  if (!sbState.bibleOpen) return;
  overlay.hidden = false;
  const topic = currentTopic();
  const b = topic.bible || {
    one_liner: '', product_block: '', subject_static: '', subject_dynamic: '',
    location_time: '', lighting_spec: '', palette_60_30_10: [], optics_feel: '',
    audio_bed: '', imperfections: '', rules: ''
  };
  const card = tx('section', '', 'sbModalCard');
  const head = tx('div', '', 'sbHead');
  const hl = tx('div', '', 'sbHeadLeft');
  hl.append(svgIcon('palette', 16), tx('h2', L('视觉与连贯性圣经', 'Visual & Continuity Bible'), 'sbTitle'));
  const hr = tx('div', '', 'sbHeadRight');
  const closeBtn = tx('button', '', 'iconCloseBtn');
  closeBtn.type = 'button';
  closeBtn.setAttribute('aria-label', L('关闭', 'Close'));
  closeBtn.append(svgIcon('x', 16));
  closeBtn.onclick = _closeStoryboardAll;
  hr.append(closeBtn);
  head.append(hl, hr);
  card.append(head);

  const tb = tx('div', '', 'sbToolbar');
  const leftActs = tx('div', '', 'sbToolGroup');
  const extBtn = tx('button', '', 'sbChip isActive');
  extBtn.type = 'button';
  extBtn.disabled = sbState.bibleBusy;
  extBtn.append(svgIcon('sparkles', 13), tx('span', sbState.bibleBusy ? L('提炼中…', 'Extracting…') : L('AI 自动提炼', 'AI Extract')));
  extBtn.onclick = async () => {
    sbState.bibleBusy = true;
    _renderBibleModal();
    try {
      await autoExtractTopicBible(topic, true);
      showFormMsg(L('视觉圣经已自动提炼并锁定全部分支。', 'Visual Bible updated across all branches.'), 3200);
    } finally {
      sbState.bibleBusy = false;
      _renderBibleModal();
    }
  };
  const turnBtn = tx('button', '', 'sbChip');
  turnBtn.type = 'button';
  turnBtn.title = L('一键生成四角度产品/角色三视图锚点参考表', 'Generate 4-view turnaround anchor sheet');
  turnBtn.append(svgIcon('grid', 13), tx('span', L('三视图锚点', 'Turnaround')));
  turnBtn.onclick = async () => {
    turnBtn.disabled = true;
    try {
      const target = b.subject_static && !b.product_block ? 'identity' : 'product';
      const r = await api('storyboard/turnaround', { bible: b, target, has_refs: _sbRefIds().length > 0, lang });
      if (r?.prompt) {
        const jobRes = await api('create', {
          prompt: r.prompt, kind: 'image', direct: true, engine: imageEngine, aspect: '1:1', seconds: 0,
          slug: 'turnaround-sheet', ...(_sbRefIds().length ? { refs: _sbRefIds().slice(0, 4) } : {}),
          request_id: crypto.randomUUID()
        });
        if (jobRes?.job) {
          _cacheOneJob(jobRes.job);
          if (typeof jobs !== 'undefined' && Array.isArray(jobs) && !jobs.some(x => x.id === jobRes.job.id)) {
            jobs.unshift(jobRes.job);
            if (typeof renderJobs === 'function') renderJobs();
          }
          watchJob(jobRes.job);
        }
        showFormMsg(L('已提交三视图锚点表，完成后可直接在作品中设为参考图。', 'Turnaround anchor sheet submitted.'), 4500);
        refresh(false);
      }
    } catch (e) {
      showFormMsg(formatUserError(e, '三视图提交失败', 'Turnaround failed'), 4000);
    } finally {
      turnBtn.disabled = false;
    }
  };
  leftActs.append(extBtn, turnBtn);

  const saveBtn = tx('button', '', 'sbChip isPrimary');
  saveBtn.type = 'button';
  saveBtn.append(svgIcon('check', 13), tx('span', L('锁定', 'Lock')));
  saveBtn.onclick = () => {
    topic.bible = { ...b, version: 1 };
    if (typeof paintBibleChip === 'function') paintBibleChip(topic);
    changed();
    showFormMsg(L('视觉圣经已锁定。', 'Visual Bible locked.'), 2400);
    _closeStoryboardAll();
  };
  tb.append(leftActs, saveBtn);
  card.append(tb);

  const body = tx('div', '', 'sbBody');
  if (Array.isArray(b.palette_60_30_10) && b.palette_60_30_10.length) {
    const swRow = tx('div', '', 'sbBibleSwatches');
    b.palette_60_30_10.forEach((hx, i) => {
      const item = tx('span', '', 'sbSwatchItem');
      const dot = makeColorDotsSvg([hx]);
      if (dot) item.append(dot);
      const role = i === 0 ? '60%' : i === 1 ? '30%' : '10%';
      item.append(tx('span', `${role} ${hx}`));
      swRow.append(item);
    });
    body.append(swRow);
  }
  const grid = tx('div', '', 'sbFieldGrid');
  const fields = [
    ['one_liner', L('一句话大创意', 'One-Liner'), true],
    ['product_block', L('产品硬锁（外形/材质/标签）', 'Hero Product Lock'), true],
    ['subject_static', L('人物不变特征', 'Subject Static'), false],
    ['subject_dynamic', L('人物服装造型', 'Subject Wardrobe'), false],
    ['location_time', L('主场景与时段', 'Location & Time'), false],
    ['lighting_spec', L('布光与光比', 'Lighting & Ratio'), false],
    ['optics_feel', L('镜头与光学质感', 'Lens & Optics'), false],
    ['audio_bed', L('声景与节奏', 'Audio Bed'), false],
    ['rules', L('商业底线规则', 'Commercial Rules'), true]
  ];
  for (const [key, lbl, full] of fields) {
    const f = tx('div', '', 'sbField' + (full ? ' isFull' : ''));
    f.append(tx('label', lbl));
    const inp = document.createElement(full ? 'textarea' : 'input');
    if (full) inp.rows = 2;
    inp.value = b[key] || '';
    inp.oninput = () => { b[key] = inp.value; };
    f.append(inp);
    grid.append(f);
  }
  body.append(grid);
  card.append(body);
  _releaseVideosIn(overlay);
  sbState.lastDrawerSig = '';
  overlay.replaceChildren(card);
}

async function _openBibleModalImpl() {
  _stopAnimatic();
  sbState.open = false;
  sbState.bibleOpen = true;
  _renderBibleModal();
  const topic = currentTopic();
  if (!topic.bible && (topic.brief || topic.styleAnchor || (topic.refs || []).length)) {
    sbState.bibleBusy = true;
    _renderBibleModal();
    try { await autoExtractTopicBible(topic, true); }
    finally { sbState.bibleBusy = false; _renderBibleModal(); }
  }
}
