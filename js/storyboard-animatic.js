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

function _shotReadinessState(sh) {
  if (!sh) return 'idle';
  const vj = sh.video_job_id ? findJobById(sh.video_job_id) : null;
  if (vj) {
    if (vj.state === 'done' && vj.media_ready) return 'video';
    if (vj.state === 'failed' || vj.state === 'cancelled') return 'fail';
    if (isActiveState(vj.state)) return 'busy';
  }
  const af = _activeFrame(sh, 'first');
  const fj = af?.job_id ? findJobById(af.job_id) : null;
  if (fj) {
    if (fj.state === 'done' && fj.media_ready) return 'frame';
    if (fj.state === 'failed' || fj.state === 'cancelled') return 'fail';
    if (isActiveState(fj.state)) return 'busy';
  }
  return 'idle';
}

let _sbDragShotIdx = -1;

async function _reorderStoryboardShots(fromIdx, toIdx) {
  const shots = sbState.sb?.shots || [];
  if (fromIdx < 0 || toIdx < 0 || fromIdx >= shots.length || toIdx >= shots.length || fromIdx === toIdx) return;
  const [moved] = shots.splice(fromIdx, 1);
  shots.splice(toIdx, 0, moved);
  if (sbState.animOpen) sbState.animIdx = toIdx;
  if (typeof _renderStoryboardDrawer === 'function') _renderStoryboardDrawer(true);
  try {
    await _persistStoryboard(shots);
    if (typeof showFloatToast === 'function') showFloatToast(L('分镜顺序已更新并保存', 'Shot order updated and saved'), 2200);
  } catch (e) {
    showFormMsg(formatUserError(e, '保存分镜顺序失败', 'Could not save shot order'), 3800);
  }
}

function _renderSbTimelineRail(shots, opts = {}) {
  const isAnim = Boolean(opts.anim);
  const rail = tx('div', '', isAnim ? 'sbAnimSegments isProportional' : 'sbTimelineRail');
  rail.setAttribute('aria-label', L('按时长比例排列的分镜时间轴（可拖拽调序）', 'Duration-proportional storyboard timeline (drag to reorder)'));
  const totalSec = shots.reduce((acc, s) => acc + Math.max(1, Number(s.seconds) || 4), 0) || 1;
  shots.forEach((s, idx) => {
    const sec = Math.max(1, Number(s.seconds) || 4);
    const readiness = _shotReadinessState(s);
    const blk = tx(
      'button',
      '',
      (isAnim ? 'sbAnimSeg isPropSeg' : 'sbRailBlock') +
      (isAnim ? (idx < sbState.animIdx ? ' isPast' : idx === sbState.animIdx ? ' isCur' : '') : '') +
      ' isReady-' + readiness
    );
    blk.type = 'button';
    blk.style.flexGrow = String(sec);
    blk.style.flexBasis = `${Math.max(8, Math.round((sec / totalSec) * 100))}%`;
    blk.draggable = shots.length > 1;
    blk.title = L(`${s.id} · ${sec}s（点击定位，拖拽调整镜序）`, `${s.id} · ${sec}s (click to jump, drag to reorder)`);
    if (isAnim) {
      blk.append(tx('span', `${s.id} ${sec}s`, 'sbAnimSegLbl'));
    } else {
      blk.append(
        tx('i', '', 'sbRailDot is-' + readiness),
        tx('strong', s.id, 'sbRailCode'),
        tx('span', `${sec}s`, 'sbRailDur')
      );
    }
    blk.onclick = () => {
      if (isAnim) {
        _stopAnimatic();
        sbState.animIdx = idx;
        _patchAnimaticInPlace();
      } else {
        const card = $('sbOverlay')?.querySelector(`.sbShotCard[data-shot-id="${s.id}"]`);
        if (card) card.scrollIntoView({ behavior: 'smooth', block: 'center' });
      }
    };
    blk.addEventListener('dragstart', e => {
      _sbDragShotIdx = idx;
      blk.classList.add('isDragging');
      if (e.dataTransfer) {
        e.dataTransfer.effectAllowed = 'move';
        try { e.dataTransfer.setData('text/plain', String(idx)); } catch {}
      }
    });
    blk.addEventListener('dragend', () => {
      _sbDragShotIdx = -1;
      blk.classList.remove('isDragging');
      for (const el of rail.querySelectorAll('.isDropTarget')) el.classList.remove('isDropTarget');
    });
    blk.addEventListener('dragover', e => {
      if (_sbDragShotIdx < 0 || _sbDragShotIdx === idx) return;
      e.preventDefault();
      blk.classList.add('isDropTarget');
    });
    blk.addEventListener('dragleave', () => blk.classList.remove('isDropTarget'));
    blk.addEventListener('drop', e => {
      if (_sbDragShotIdx < 0 || _sbDragShotIdx === idx) return;
      e.preventDefault();
      e.stopPropagation();
      blk.classList.remove('isDropTarget');
      const from = _sbDragShotIdx;
      _sbDragShotIdx = -1;
      _reorderStoryboardShots(from, idx);
    });
    rail.append(blk);
  });
  return rail;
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

  const segs = _renderSbTimelineRail(shots, { anim: true });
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

async function _openSbSafetyPreview(shot, targetRole, failedJob) {
  if (!shot) return;
  const orig = targetRole === 'last'
    ? (shot.end_keyframe_prompt || shot.compiled_end_image_prompt || '')
    : targetRole === 'first'
      ? (shot.keyframe_prompt || shot.compiled_image_prompt || shot.motion_prompt || '')
      : (shot.motion_prompt || shot.compiled_video_prompt || '');
  sbState.safetyDraft = { shotId: shot.id, role: targetRole, orig, rewritten: orig, diagnosis: '', summary: '', loading: true };
  if (typeof _renderStoryboardDrawer === 'function') _renderStoryboardDrawer(true);
  try {
    const blockKind = typeof classifySafetyBlock === 'function' ? (classifySafetyBlock(failedJob?.message) || 'output') : 'output';
    const rw = await api('inspire/safe-rewrite', {
      kind: targetRole === 'video' ? 'video' : 'image',
      prompt: orig,
      reason: failedJob?.message || '',
      block_kind: blockKind,
      attempt: 1,
      lang
    });
    if (sbState.safetyDraft?.shotId === shot.id) {
      sbState.safetyDraft.rewritten = String(rw?.prompt || orig).trim();
      sbState.safetyDraft.diagnosis = String(rw?.diagnosis || '').trim();
      sbState.safetyDraft.summary = String(rw?.summary || '').trim();
      sbState.safetyDraft.loading = false;
      if (typeof _renderStoryboardDrawer === 'function') _renderStoryboardDrawer(true);
    }
  } catch (e) {
    if (sbState.safetyDraft?.shotId === shot.id) {
      sbState.safetyDraft.loading = false;
      sbState.safetyDraft.diagnosis = formatUserError(e, '自动改写暂不可用，请直接手动微调下方提示词后提交。', 'Auto-rewrite unavailable; edit the prompt below directly.');
      if (typeof _renderStoryboardDrawer === 'function') _renderStoryboardDrawer(true);
    }
  }
}

function _renderSbSafetyBox(shot) {
  const sd = sbState.safetyDraft;
  if (!sd || sd.shotId !== shot.id) return null;
  const sbox = tx('div', '', 'sbSafeRewriteBox');
  sbox.append(tx('strong', L('内容安全改写预览（提交前可微调）', 'Safety Rewrite Preview (Editable Before Submit)'), 'sbSafeTitle'));
  if (sd.diagnosis) sbox.append(tx('p', L(`反思：${sd.diagnosis}`, `Diagnosis: ${sd.diagnosis}`), 'sbSafeMeta'));
  if (sd.summary) sbox.append(tx('p', L(`改写要点：${sd.summary}`, `Rewrite: ${sd.summary}`), 'sbSafeMeta'));
  const sta = document.createElement('textarea');
  sta.className = 'sbInlineTextarea';
  sta.rows = 3;
  sta.disabled = Boolean(sd.loading);
  sta.value = sd.loading ? L('正在反思拦截原因并生成安全改写建议…', 'Generating safe rewrite preview…') : sd.rewritten;
  sta.oninput = () => { sd.rewritten = sta.value; };
  const sacts = tx('div', '', 'sbSafeActs');
  const cBtn = tx('button', L('取消', 'Cancel'), 'sbChip');
  cBtn.type = 'button';
  cBtn.onclick = () => { sbState.safetyDraft = null; _renderStoryboardDrawer(true); };
  const okBtn = tx('button', L('应用并重新提交', 'Apply & Resubmit'), 'sbChip isPrimary');
  okBtn.type = 'button';
  okBtn.disabled = Boolean(sd.loading);
  okBtn.onclick = async () => {
    const val = sta.value.trim();
    if (!val) return;
    if (sd.role === 'last') shot.end_keyframe_prompt = val;
    else if (sd.role === 'first') shot.keyframe_prompt = val;
    else shot.motion_prompt = val;
    sbState.safetyDraft = null;
    await _persistStoryboard();
    if (sd.role === 'video') await _generateShotVideo(shot);
    else await _generateShotFrame(shot, sd.role);
    _renderStoryboardDrawer(true);
  };
  sacts.append(cBtn, okBtn);
  sbox.append(sta, sacts);
  return sbox;
}
