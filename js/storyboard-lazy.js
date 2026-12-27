'use strict';

// Lazy-loaded AI-Native Storyboard Workspace (clean86; Animatic & Bible split to storyboard-animatic.js)
const SB_OPTS = {
  templates: [
    ['auto', 'AI 自动', 'Auto'],
    ['30s_tvc', '30s', '30s'],
    ['60s_brand', '60s', '60s'],
    ['90s_story', '90s', '90s'],
    ['120s_film', '120s', '120s'],
    ['15s_hook', '15s 单段', '15s']
  ],
  sizes: ['EWS', 'WS', 'FS', 'MFS', 'MS', 'MCU', 'CU', 'ECU', 'Insert', 'POV', 'OTS', 'Two-Shot', 'Tabletop-3/4', 'Silhouette-Reveal', 'Flat-Lay', 'Packshot'],
  angles: ['Eye-Level', 'Low-Angle', 'High-Angle', 'Overhead', 'Dutch', 'Worms-Eye'],
  lenses: ['24mm', '24mm Probe', '35mm', '50mm', '85mm', '100mm Macro', '135mm', 'Anamorphic'],
  moves: ['Static', 'Dolly-In', 'Dolly-Out', 'Truck-Left', 'Truck-Right', 'Pan-Left', 'Pan-Right', 'Tilt-Up', 'Tilt-Down', 'Pedestal-Up', 'Pedestal-Down', 'Orbit', 'Tracking', 'Handheld', 'Rack-Focus', 'Whip-Pan', 'Zoom-In'],
  lights: ['High-Key', 'Low-Key', 'Reverse-Key', 'Rembrandt', 'Rim-Backlight', 'Practical', 'Strip-Specular', 'Hard-Caustics', 'Golden-Hour', 'Blue-Hour'],
  modes: [
    ['first_frame', '首帧锁定', 'First Frame'],
    ['first_last', '首尾桥接', 'First->Last'],
    ['ref_multi', '多图直出', 'Multi-Ref'],
    ['t2v', '文生直出', 'Text']
  ]
};

const sbState = {
  open: false,
  dir: null,
  sb: null,
  loadSeq: 0,
  loadError: '',
  loading: false,
  busyMsg: '',
  busySlots: new Set(),
  expandedShots: new Set(),
  lintOpen: false,
  animOpen: false,
  animIdx: 0,
  animGen: 0,
  animBlobUrl: '',
  animPlaying: false,
  animTimer: null,
  bibleOpen: false,
  bibleBusy: false,
  pipe: null,
  lastDrawerSig: ''
};

function _ingestSbJobs(res) {
  if (Array.isArray(res?.jobs) && res.jobs.length) {
    rememberJobs(res.jobs);
    if (typeof cacheJobs === 'function') cacheJobs(res.jobs);
  }
}

function _cacheOneJob(job) {
  if (!job) return;
  rememberJobs([job]);
  if (typeof cacheJobs === 'function') cacheJobs([job]);
}

function _ensureSbOverlay() {
  let el = $('sbOverlay');
  if (el) return el;
  el = tx('div', '', 'sbOverlay');
  el.id = 'sbOverlay';
  el.hidden = true;
  el.onclick = e => {
    if (e.target === el) _closeStoryboardAll();
  };
  document.body.append(el);
  return el;
}

function _closeStoryboardAll() {
  if (typeof _stopAnimatic === 'function') _stopAnimatic();
  sbState.open = false;
  sbState.bibleOpen = false;
  sbState.animOpen = false;
  sbState.lastDrawerSig = '';
  const el = $('sbOverlay');
  if (el) {
    if (typeof _releaseVideosIn === 'function') _releaseVideosIn(el);
    el.hidden = true;
    el.replaceChildren();
  }
}

function _sbAspect() {
  const topic = currentTopic();
  const a = sbState.sb?.aspect || topic?.aspect || imageAspect || '16:9';
  return (a === 'portrait' || a === '9:16') ? '9:16' : '16:9';
}

function _activeFrame(shot, role) {
  return (shot?.frames || []).find(f => f.role === role && f.active) || null;
}

function _sbRefIds() {
  return (currentTopic()?.refs || []).map(r => r.id).filter(Boolean).slice(0, 6);
}

async function _persistStoryboard(shotsOverride = null) {
  const topic = currentTopic();
  const sb = sbState.sb;
  const dir = sbState.dir;
  if (!sb || !dir) return null;
  const res = await api('storyboard/save', {
    topic_id: topic.id,
    direction_id: dir.id,
    title: sb.title || dir.title,
    template: sb.template || '60s_brand',
    aspect: _sbAspect(),
    director_statement: sb.director_statement || '',
    include_vo: Boolean(sb.include_vo),
    bible: topic.bible || null,
    has_refs: _sbRefIds().length > 0,
    lang,
    shots: shotsOverride || sb.shots
  });
  if (res?.storyboard) {
    _ingestSbJobs(res);
    sbState.sb = res.storyboard;
    dir.hasStoryboard = true;
    changed();
  }
  return sbState.sb;
}

async function _planStoryboardNow(template = 'auto', steer = '', seq = sbState.loadSeq) {
  const topic = currentTopic();
  const dir = sbState.dir;
  if (!dir) return;
  sbState.loadError = '';
  sbState.loading = true;
  sbState.busyMsg = L('AI 导演正在流式拆解商业节拍、镜头语法与音画轨…', 'AI director streaming beats, camera craft & audio cues…');
  _renderStoryboardDrawer(true);
  try {
    if (!topic.bible && typeof autoExtractTopicBible === 'function') {
      await autoExtractTopicBible(topic);
    }
    if (seq !== sbState.loadSeq || !sbState.open || sbState.dir?.id !== dir.id) return;
    const reqBody = {
      topic_id: topic.id,
      direction_id: dir.id,
      brief: topic.brief || '',
      style: topic.styleAnchor || '',
      bible: topic.bible || null,
      direction: {
        tag: dir.tag, title: dir.title, why_unexpected: dir.why_unexpected,
        visual_metaphor: dir.visual_metaphor, hook_line: dir.hook_line, recommended_seconds: dir.recommended_seconds
      },
      template,
      include_vo: Boolean(topic?.includeVo ?? (typeof includeVo !== 'undefined' && includeVo)),
      aspect: _sbAspect(),
      refs: _sbRefIds().slice(0, 4),
      steer,
      lang
    };
    const isCurrent = () => seq === sbState.loadSeq && sbState.open && sbState.dir?.id === dir.id;
    const res = typeof _planStoryboardStream === 'function'
      ? await _planStoryboardStream(reqBody, ev => {
          if (!isCurrent()) return;
          if (ev.type === 'statement') {
            sbState.sb = {
              id: '', topic_id: topic.id, direction_id: dir.id, template: ev.template || template,
              total_seconds: 0, aspect: _sbAspect(), title: dir.title,
              director_statement: ev.director_statement || '', shots: [], lint: { ok: true, issues: [] }
            };
            _renderStoryboardDrawer(true);
          } else if (ev.type === 'shot' && ev.shot) {
            if (!sbState.sb) {
              sbState.sb = {
                id: '', topic_id: topic.id, direction_id: dir.id, template: ev.template || template,
                total_seconds: 0, aspect: _sbAspect(), title: dir.title,
                director_statement: '', shots: [], lint: { ok: true, issues: [] }
              };
            }
            sbState.sb.shots.push(ev.shot);
            sbState.sb.total_seconds = sbState.sb.shots.reduce((a, b) => a + (Number(b.seconds) || 0), 0);
            sbState.busyMsg = L(`已流式规划 ${sbState.sb.shots.length} 镜，继续拆解中…`, `Streamed ${sbState.sb.shots.length} shots…`);
            _renderStoryboardDrawer(true);
          }
        })
      : await api('storyboard/plan', reqBody);
    if (!isCurrent()) return;
    if (res?.storyboard) {
      _ingestSbJobs(res);
      sbState.sb = res.storyboard;
      dir.hasStoryboard = true;
      changed();
      renderExploreStage(false);
    }
  } catch (e) {
    if (seq === sbState.loadSeq) {
      sbState.loadError = formatUserError(e, 'AI 分镜拆解失败，请重试。', 'Storyboard planning failed.');
      showFormMsg(sbState.loadError, 5000);
    }
  } finally {
    if (seq === sbState.loadSeq) {
      sbState.loading = false;
      sbState.busyMsg = '';
      _renderStoryboardDrawer(true);
    }
  }
}

async function _generateShotFrame(shot, role = 'first') {
  const dir = sbState.dir;
  if (!dir || !shot) return null;
  const slotKey = `${dir.id}:${shot.id}:${role}`;
  if (sbState.busySlots.has(slotKey)) return null;
  const prompt = (role === 'last'
    ? (shot.compiled_end_image_prompt || shot.end_keyframe_prompt)
    : (shot.compiled_image_prompt || shot.keyframe_prompt || shot.motion_prompt)
  ).trim();
  if (!prompt) {
    sbState.expandedShots.add(shot.id);
    _renderStoryboardDrawer(true);
    showFormMsg(
      role === 'last'
        ? L('请先在展开区填写「尾帧静帧描述」，再生成尾帧桥接图。', 'Enter an End Keyframe description first.')
        : L('请先填写画面描述。', 'Enter a keyframe prompt first.'),
      3800
    );
    return null;
  }
  sbState.busySlots.add(slotKey);
  try {
    const refs = _sbRefIds().slice(0, 4);
    const r = await api('create', {
      prompt, kind: 'image', direct: true, engine: imageEngine, aspect: _sbAspect(), seconds: 0,
      slug: `${shot.id.toLowerCase()}-${role}`, ...(refs.length ? { refs } : {}), request_id: crypto.randomUUID()
    });
    _cacheOneJob(r.job);
    watchJob(r.job, false, { skipIfBusy: true });
    const fr = await api('storyboard/frame', {
      direction_id: dir.id, shot_id: shot.id, role, job_id: r.job.id,
      input_hash: shot.input_hash || '', compiled_prompt: prompt
    });
    if (fr?.storyboard) {
      _ingestSbJobs(fr);
      sbState.sb = fr.storyboard;
    }
    return r.job;
  } finally {
    sbState.busySlots.delete(slotKey);
  }
}

async function _resolveFrameRef(frameRec, dirIdOverride = '') {
  if (!frameRec) return '';
  if (frameRec.ref_id) return frameRec.ref_id;
  if (!frameRec.job_id) return '';
  const j = findJobById(frameRec.job_id);
  if (!j || j.state !== 'done' || !j.media_ready) return '';
  const tok = j.watch_token || jobToken(j.id);
  const targetDirId = dirIdOverride || sbState.dir?.id || '';
  if (!targetDirId) return '';
  try {
    const res = await api('refs/from-job', { job_id: j.id, ...(tok ? { watch_token: tok } : {}) });
    if (res?.id) {
      await api('storyboard/frame', {
        direction_id: targetDirId,
        shot_id: frameRec.shot_id,
        role: frameRec.role,
        frame_id: frameRec.id,
        ref_id: res.id
      });
      frameRec.ref_id = res.id;
      return res.id;
    }
  } catch {}
  return '';
}

async function _saveShotVideoBinding(dir, shot, job) {
  const sb = sbState.sb;
  const shots = sb?.shots || [];
  const shotIdx = shots.findIndex(s => s.id === shot.id);
  const liveShot = shotIdx >= 0 ? shots[shotIdx] : shot;
  liveShot.video_job_id = job.id;
  liveShot.video_input_hash = liveShot.input_hash || '';
  if (sb?.id && shotIdx >= 0) {
    try {
      const res = await api('storyboard/shot-video', {
        sb_id: sb.id,
        direction_id: dir.id,
        shot_idx: shotIdx,
        shot_id: liveShot.id,
        video_job_id: job.id,
        video_input_hash: liveShot.video_input_hash
      });
      if (res?.storyboard && sbState.dir?.id === dir.id) {
        _ingestSbJobs(res);
        sbState.sb = res.storyboard;
      }
      return true;
    } catch (e) {
      if (e?.status !== 404 && e?.status !== 405 && e?.status !== 501) {
        // Fall back to full save for compatibility with older servers or transient route mismatch
      }
    }
  }
  if (typeof _persistStoryboardQueued === 'function') {
    await _persistStoryboardQueued(sbObj => {
      const s = (sbObj?.shots || []).find(x => x.id === shot.id);
      if (s) {
        s.video_job_id = job.id;
        s.video_input_hash = s.input_hash || '';
      }
    });
  } else {
    await _persistStoryboard();
  }
  return false;
}

async function _generateShotVideo(shot) {
  const dir = sbState.dir;
  if (!dir || !shot) return null;
  const af = _activeFrame(shot, 'first');
  const al = _activeFrame(shot, 'last');
  const fRef = await _resolveFrameRef(af);
  const lRef = (shot.gen_mode === 'first_last' && al) ? await _resolveFrameRef(al) : '';
  const topicRefs = _sbRefIds();
  const mode = (fRef && lRef) ? 'first_last' : (fRef ? 'first_frame' : (topicRefs.length ? 'ref_multi' : 't2v'));
  let prompt = shot.compiled_video_prompt || shot.motion_prompt || '';
  let h3Prompt = shot.compiled_h3_prompt || '';
  try {
    const comp = await api('storyboard/compile', {
      kind: 'video', engine: videoEngine, mode, lang, bible: currentTopic()?.bible || null, shot
    });
    if (comp?.prompt) prompt = comp.prompt;
    if (comp?.h3_prompt) h3Prompt = comp.h3_prompt;
  } catch {}
  const sec = (fRef && lRef) ? Math.min(intSec(shot.seconds), 10) : intSec(shot.seconds);
  const shotObj = {
    seconds: sec,
    prompt,
    ...(h3Prompt ? { h3_prompt: h3Prompt } : {}),
    ...(videoEngine !== 'h3'
      ? (fRef && lRef ? { frame: fRef, end_frame: lRef } : (fRef ? { frame: fRef } : (topicRefs.length ? { refs: topicRefs } : {})))
      : {})
  };
  const r = await api('create', {
    prompt,
    kind: 'video',
    engine: videoEngine,
    aspect: _sbAspect(),
    quality: videoQuality,
    precision: modelMode,
    seconds: sec,
    slug: shot.id.toLowerCase(),
    shots: [shotObj],
    request_id: crypto.randomUUID()
  });
  _cacheOneJob(r.job);
  watchJob(r.job, false, { skipIfBusy: true });
  await _saveShotVideoBinding(dir, shot, r.job);
  return r.job;
}

function intSec(v) {
  const n = Math.round(Number(v) || 5);
  return Math.max(3, Math.min(15, n));
}

async function _runAutoProduce(stage) {
  if (typeof _runAutoProduceSmart === 'function') return await _runAutoProduceSmart(stage);
}

function _makeSelect(options, current, onChange) {
  const sel = document.createElement('select');
  sel.className = 'sbMiniSelect';
  for (const item of options) {
    const val = Array.isArray(item) ? item[0] : item;
    const lbl = Array.isArray(item) ? L(item[1], item[2]) : item;
    const opt = document.createElement('option');
    opt.value = val;
    opt.textContent = lbl;
    if (val === current) opt.selected = true;
    sel.append(opt);
  }
  sel.onchange = () => onChange(sel.value);
  return sel;
}

function _slotJobSig(job) {
  if (!job) return 'none';
  return `${job.id}:${job.state}:${job.media_ready ? 1 : 0}:${job.media_ver || ''}:${job.preview_status || ''}:${job.message || ''}`;
}

function _renderFrameSlot(shot, role, label) {
  const fr = _activeFrame(shot, role);
  const job = fr?.job_id ? findJobById(fr.job_id) : null;
  const slot = tx('div', '', 'sbFrameSlot');
  slot.dataset.aspect = _sbAspect();
  slot.dataset.slotRole = role;
  slot.dataset.slotSig = `${role}|${fr?.id || ''}|${_slotJobSig(job)}`;
  slot.append(tx('span', label, 'sbSlotLabel'));
  if (job && job.state === 'done' && job.media_ready) {
    const img = document.createElement('img');
    img.src = thumbUrl(job, 'sm');
    img.loading = 'lazy';
    img.decoding = 'async';
    img.alt = `${shot.id} ${role}`;
    slot.append(img);
    if (typeof bindHoverWarm === 'function') bindHoverWarm(slot, job);
    slot.onclick = () => { if (typeof openPreview === 'function') openPreview(job); };
  } else if (job && isActiveState(job.state)) {
    slot.append(tx('span', L('生成中…', 'Rendering…'), 'sbSlotEmpty'));
  } else {
    const failed = job && (job.state === 'failed' || job.state === 'cancelled');
    const isSafety = failed && typeof classifySafetyBlock === 'function' && Boolean(classifySafetyBlock(job.message));
    const empty = tx('span', '', 'sbSlotEmpty' + (failed ? ' isFail' : ''));
    empty.append(svgIcon(failed ? 'alert' : 'image', 14), tx('span', isSafety ? L('安全拦截 · 点改写预览', 'Safety · Rewrite') : (failed ? L('失败 · 点重绘', 'Failed · Retry') : L('点击生成', 'Generate'))));
    slot.append(empty);
    slot.onclick = async () => {
      if (isSafety && typeof _openSbSafetyPreview === 'function') {
        _openSbSafetyPreview(shot, role === 'last' ? 'last' : 'first', job);
        return;
      }
      try { await _generateShotFrame(shot, role); _renderStoryboardDrawer(); }
      catch (e) { showFormMsg(formatUserError(e, '关键帧提交失败', 'Keyframe failed'), 4000); }
    };
  }
  return slot;
}

function _renderVideoSlot(shot) {
  const vj = findJobById(shot.video_job_id);
  const vSlot = tx('div', '', 'sbFrameSlot isVideoSlot');
  vSlot.dataset.aspect = _sbAspect();
  vSlot.dataset.slotRole = 'video';
  vSlot.dataset.slotSig = `video|${shot.video_job_id || ''}|${_slotJobSig(vj)}`;
  vSlot.append(tx('span', L('视频', 'VIDEO'), 'sbSlotLabel'));
  if (vj && vj.state === 'done' && vj.media_ready) {
    const img = document.createElement('img');
    img.src = thumbUrl(vj, 'sm');
    img.loading = 'lazy';
    img.decoding = 'async';
    img.alt = `${shot.id} video`;
    const playBadge = tx('span', '', 'sbPlayBadge');
    playBadge.append(svgIcon('play', 14));
    const sec = Math.round(Number(vj.total_seconds || vj.seconds || shot.seconds) || 0);
    if (sec > 0) playBadge.append(tx('span', `${sec}s`, 'sbPlaySec'));
    vSlot.append(img, playBadge);
    if (typeof bindHoverWarm === 'function') bindHoverWarm(vSlot, vj);
    vSlot.onclick = () => { if (typeof openPreview === 'function') openPreview(vj); };
  } else if (vj && (vj.state === 'failed' || vj.state === 'cancelled')) {
    const isSafety = typeof classifySafetyBlock === 'function' && Boolean(classifySafetyBlock(vj.message));
    const failEl = tx('span', '', 'sbSlotEmpty isFail');
    failEl.append(svgIcon('alert', 14), tx('span', isSafety ? L('安全拦截 · 改写预览', 'Safety · Rewrite') : L('渲染失败 · 点补拍', 'Failed · Retry')));
    vSlot.append(failEl);
    vSlot.onclick = async () => {
      if (isSafety && typeof _openSbSafetyPreview === 'function') {
        _openSbSafetyPreview(shot, 'video', vj);
        return;
      }
      try { await _generateShotVideo(shot); _renderStoryboardDrawer(); }
      catch (e) { showFormMsg(formatUserError(e, '视频补拍失败', 'Retry failed'), 4000); }
    };
  } else {
    const liveMsg = vj ? (typeof formatActiveStage === 'function' && formatActiveStage(vj)) || cleanUserStatus(vj.message || vj.state, { active: true }) : '';
    vSlot.append(tx('span', liveMsg || L('排队中…', 'Queued…'), 'sbSlotEmpty'));
  }
  return vSlot;
}

function _renderShotCard(shot, idx) {
  const shots = sbState.sb?.shots || [];
  const card = tx('article', '', 'sbShotCard' + (shot.stale ? ' isStale' : ''));
  card.dataset.shotId = shot.id;
  const top = tx('div', '', 'sbShotTop');
  const left = tx('div', '', 'sbShotIdGroup');
  left.append(tx('span', shot.id, 'sbShotCode'), tx('span', shot.beat_role || 'hero', 'sbBeatTag'));
  if (shot.stale) {
    const dot = tx('span', '', 'sbStaleDot');
    dot.title = L('视觉圣经或参数已变，建议重绘此镜', 'Stale: Bible or shot spec changed');
    left.append(dot);
  }
  left.append(tx('span', shot.title || '', 'sbShotTitle'));

  const acts = tx('div', '', 'sbShotQuickActs');
  if (shots.length > 1) {
    if (idx > 0) {
      const upBtn = tx('button', '', 'sbIconMini');
      upBtn.type = 'button';
      upBtn.title = L('上移一镜', 'Move shot earlier');
      upBtn.append(svgIcon('chevronLeft', 12));
      upBtn.onclick = () => { if (typeof _reorderStoryboardShots === 'function') _reorderStoryboardShots(idx, idx - 1); };
      acts.append(upBtn);
    }
    if (idx < shots.length - 1) {
      const dnBtn = tx('button', '', 'sbIconMini');
      dnBtn.type = 'button';
      dnBtn.title = L('下移一镜', 'Move shot later');
      dnBtn.append(svgIcon('chevronRight', 12));
      dnBtn.onclick = () => { if (typeof _reorderStoryboardShots === 'function') _reorderStoryboardShots(idx, idx + 1); };
      acts.append(dnBtn);
    }
  }
  const durPill = tx('button', `${shot.seconds}s`, 'sbDurQuickPill');
  durPill.type = 'button';
  durPill.title = L('点击快速切换镜长（5s / 10s / 15s）', 'Click to cycle shot duration (5s / 10s / 15s)');
  durPill.onclick = async () => {
    const opts = shot.gen_mode === 'first_last' ? [5, 10] : [5, 10, 15];
    const next = opts[(opts.indexOf(Number(shot.seconds)) + 1) % opts.length];
    shot.seconds = next;
    await _persistStoryboard();
    _renderStoryboardDrawer(true);
  };
  acts.append(durPill);
  const imgBtn = tx('button', '', 'sbIconMini');
  imgBtn.type = 'button';
  imgBtn.title = L('生成首帧静帧', 'Generate start keyframe');
  imgBtn.append(svgIcon('image', 13));
  imgBtn.onclick = async () => {
    imgBtn.disabled = true;
    try { await _generateShotFrame(shot, 'first'); _renderStoryboardDrawer(); }
    catch (e) { showFormMsg(formatUserError(e, '静帧失败', 'Frame failed'), 4000); }
    finally { imgBtn.disabled = false; }
  };

  const vidBtn = tx('button', '', 'sbIconMini');
  vidBtn.type = 'button';
  vidBtn.title = shot.gen_mode === 'first_last' ? L('首尾帧桥接生成视频', 'Render First->Last video') : L('生成单镜视频', 'Render shot video');
  vidBtn.append(svgIcon('film', 13));
  vidBtn.onclick = async () => {
    vidBtn.disabled = true;
    try { await _generateShotVideo(shot); _renderStoryboardDrawer(); }
    catch (e) { showFormMsg(formatUserError(e, '视频失败', 'Video failed'), 4000); }
    finally { vidBtn.disabled = false; }
  };

  const expOpen = sbState.expandedShots.has(shot.id);
  const tuneBtn = tx('button', '', 'sbIconMini' + (expOpen ? ' isActive' : ''));
  tuneBtn.type = 'button';
  tuneBtn.title = L('展开镜头参数与 AI 审片返修', 'Tune optics, audio & AI revise');
  tuneBtn.append(svgIcon('sliders', 13));
  tuneBtn.onclick = () => {
    if (expOpen) sbState.expandedShots.delete(shot.id);
    else sbState.expandedShots.add(shot.id);
    _renderStoryboardDrawer(true);
  };

  acts.append(imgBtn, vidBtn, tuneBtn);
  top.append(left, acts);
  card.append(top);

  const frameRow = tx('div', '', 'sbFrameRow');
  frameRow.append(_renderFrameSlot(shot, 'first', L('首帧', 'START')));
  if (shot.gen_mode === 'first_last') {
    frameRow.append(_renderFrameSlot(shot, 'last', L('尾帧桥接', 'END')));
  }
  if (shot.video_job_id) {
    frameRow.append(_renderVideoSlot(shot));
  }
  card.append(frameRow);

  card.append(tx('div', `${shot.shot_size} · ${shot.angle} · ${shot.lens} · ${shot.camera_move} · ${shot.lighting} · ${shot.seconds}s`, 'sbHudLine'));
  const actionP = tx('p', shot.motion_prompt || L('点击此处直接填写本镜动作与运镜描述…', 'Click to edit shot action & motion inline…'), 'sbActionCopy isInlineEditable');
  actionP.title = L('点击直接行内编辑动作与运镜描述', 'Click to edit action prompt inline');
  actionP.onclick = () => {
    const ta = document.createElement('textarea');
    ta.className = 'sbInlineTextarea';
    ta.rows = 2;
    ta.value = shot.motion_prompt || '';
    const commitInline = async () => {
      const next = ta.value.trim();
      if (next !== (shot.motion_prompt || '')) {
        shot.motion_prompt = next;
        await _persistStoryboard();
      }
      _renderStoryboardDrawer(true);
    };
    ta.onblur = commitInline;
    ta.onkeydown = e => {
      if (e.key === 'Escape') { _renderStoryboardDrawer(true); }
      else if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) { e.preventDefault(); commitInline(); }
    };
    actionP.replaceWith(ta);
    ta.focus();
  };
  card.append(actionP);
  if (shot.audio?.vo) card.append(tx('p', `VO: ${shot.audio.vo}`, 'sbVoLine'));

  if (typeof _renderSbSafetyBox === 'function') {
    const sbox = _renderSbSafetyBox(shot);
    if (sbox) card.append(sbox);
  }

  if (expOpen) {
    const edit = tx('div', '', 'sbEditWrap');
    const bar = tx('div', '', 'sbSelectBar');
    const commit = async () => { await _persistStoryboard(); _renderStoryboardDrawer(true); };
    const secOpts = shot.gen_mode === 'first_last' ? ['10'] : ['10', '15'];
    if (shot.seconds && !secOpts.includes(String(shot.seconds))) secOpts.unshift(String(shot.seconds));
    bar.append(
      _makeSelect(SB_OPTS.sizes, shot.shot_size, v => { shot.shot_size = v; commit(); }),
      _makeSelect(SB_OPTS.angles, shot.angle, v => { shot.angle = v; commit(); }),
      _makeSelect(SB_OPTS.lenses, shot.lens, v => { shot.lens = v; commit(); }),
      _makeSelect(SB_OPTS.moves, shot.camera_move, v => { shot.camera_move = v; commit(); }),
      _makeSelect(SB_OPTS.lights, shot.lighting, v => { shot.lighting = v; commit(); }),
      _makeSelect(SB_OPTS.modes, shot.gen_mode, v => { shot.gen_mode = v; if (v === 'first_last' && shot.seconds > 10) shot.seconds = 10; commit(); }),
      _makeSelect(secOpts, String(shot.seconds), v => { shot.seconds = Number(v); commit(); })
    );
    edit.append(bar);

    const grid = tx('div', '', 'sbFieldGrid');
    const addTxt = (lbl, val, full, onSave) => {
      const f = tx('div', '', 'sbField' + (full ? ' isFull' : ''));
      f.append(tx('label', lbl));
      const ta = document.createElement(full ? 'textarea' : 'input');
      if (full) ta.rows = 2;
      ta.value = val || '';
      ta.onchange = () => { onSave(ta.value); commit(); };
      f.append(ta);
      grid.append(f);
    };
    addTxt(L('首帧静帧描述', 'Start Keyframe'), shot.keyframe_prompt, true, v => { shot.keyframe_prompt = v; });
    if (shot.gen_mode === 'first_last') {
      addTxt(L('尾帧静帧描述（桥接落幅）', 'End Keyframe'), shot.end_keyframe_prompt, true, v => { shot.end_keyframe_prompt = v; });
    }
    addTxt(L('动作与运镜', 'Action & Motion'), shot.motion_prompt, true, v => { shot.motion_prompt = v; });
    addTxt(L('旁白 VO', 'Voiceover'), shot.audio?.vo || '', false, v => { shot.audio = { ...(shot.audio || {}), vo: v }; });
    addTxt(L('音效 SFX', 'SFX / Foley'), shot.audio?.sfx || '', false, v => { shot.audio = { ...(shot.audio || {}), sfx: v }; });
    addTxt(L('空间调度', 'Blocking'), shot.blocking, false, v => { shot.blocking = v; });
    addTxt(L('商业规则', 'Rules'), shot.rules, false, v => { shot.rules = v; });
    edit.append(grid);

    const rev = tx('div', '', 'sbReviseRow');
    const revInp = document.createElement('input');
    revInp.type = 'text';
    revInp.placeholder = L('输入审片修改意见，AI 自动改写此镜并重编译…', 'Natural revision note — AI rewrites this shot…');
    const revBtn = tx('button', '', 'sbChip isActive');
    revBtn.type = 'button';
    revBtn.append(svgIcon('sparkles', 12), tx('span', L('AI 返修', 'AI Revise')));
    revBtn.onclick = async () => {
      const fb = revInp.value.trim();
      if (!fb) return;
      revBtn.disabled = true;
      try {
        await api('storyboard/note', { direction_id: sbState.dir.id, shot_id: shot.id, text: fb });
        const r = await api('storyboard/revise', {
          direction_id: sbState.dir.id, shot_id: shot.id, feedback: fb,
          bible: currentTopic()?.bible || null, has_refs: _sbRefIds().length > 0, lang
        });
        if (r?.storyboard) sbState.sb = r.storyboard;
        revInp.value = '';
        showFormMsg(L(`${shot.id} 已按审片意见自动改写并重编译。`, `${shot.id} revised & recompiled.`), 3000);
        _renderStoryboardDrawer(true);
      } catch (e) {
        showFormMsg(formatUserError(e, 'AI 返修失败', 'AI revise failed'), 4500);
      } finally {
        revBtn.disabled = false;
      }
    };
    rev.append(revInp, revBtn);
    edit.append(rev);

    const compFold = document.createElement('details');
    compFold.append(tx('summary', L('编译器终稿（自动适配 Veo / H3 / Nano Banana）', 'Compiled Engine Prompts')));
    compFold.append(tx('pre', shot.compiled_video_prompt || '', 'sbCompiledPre'));
    edit.append(compFold);
    card.append(edit);
  }
  return card;
}

function _sbReadyVideoIds(sb) {
  return (sb?.shots || []).map(s => s.video_job_id).filter(id => {
    const j = id && findJobById(id);
    return j && j.state === 'done' && j.media_ready;
  });
}

function _sbDrawerStructSig() {
  const sb = sbState.sb;
  const dir = sbState.dir;
  const pipeOn = Boolean(sbState.pipe?.active && sbState.pipe?.dirId === dir?.id);
  const canStitch = _sbReadyVideoIds(sb).length >= 2 && typeof openStitchModal === 'function' ? 1 : 0;
  const busyFlag = sbState.loading || Boolean(sbState.busyMsg) ? 1 : 0;
  const exp = [...sbState.expandedShots].sort().join(',');
  const shotsSig = (sb?.shots || []).map(s => [
    s.id, s.stale ? 1 : 0, s.title || '', s.beat_role || '', s.shot_size || '', s.angle || '',
    s.lens || '', s.camera_move || '', s.lighting || '', s.seconds || 0, s.gen_mode || '',
    s.motion_prompt || '', s.audio?.vo || '', s.video_job_id ? 1 : 0
  ].join(':')).join(';');
  return [
    lang, dir?.id || '', dir?.title || '', sb?.id || '', sb?.template || '', sb?.total_seconds || 0,
    _sbAspect(), sb?.include_vo ? 1 : 0, sb?.director_statement || '', sb?.lint?.issues?.length || 0,
    sbState.lintOpen ? 1 : 0, sbState.animOpen ? 1 : 0, sbState.loading ? 1 : 0, busyFlag,
    sbState.loadError || '', pipeOn ? (sbState.pipe.joining ? 2 : 1) : 0, canStitch, exp, shotsSig
  ].join('|');
}

function _patchStoryboardInPlace() {
  const overlay = $('sbOverlay');
  if (!overlay || overlay.hidden || !sbState.open) return false;
  const drawer = overlay.querySelector('.sbDrawer');
  if (!drawer) return false;
  const sig = _sbDrawerStructSig();
  if (sig !== sbState.lastDrawerSig) return false;

  // Update live pipeline status banner text & stitch counter in O(1) without destroying any cards
  const loadingText = drawer.querySelector('.sbLoadingText');
  if (loadingText) {
    const nextMsg = sbState.busyMsg || L('AI 导演处理中…', 'AI director working…');
    if (loadingText.textContent !== nextMsg) loadingText.textContent = nextMsg;
  }
  const stBtn = drawer.querySelector('.sbStitchBtn');
  if (stBtn) {
    const readyIds = _sbReadyVideoIds(sbState.sb);
    const lbl = stBtn.querySelector('.sbStitchLabel');
    const nextLbl = L(`拼片(${readyIds.length})`, `Stitch(${readyIds.length})`);
    if (lbl && lbl.textContent !== nextLbl) lbl.textContent = nextLbl;
    stBtn.onclick = () => openStitchModal(readyIds, sbState.dir?.title || '');
  }

  // Patch only frame/video slots whose job state actually changed
  const shots = sbState.sb?.shots || [];
  const byId = new Map(shots.map(s => [s.id, s]));
  for (const card of drawer.querySelectorAll('.sbShotCard[data-shot-id]')) {
    const shot = byId.get(card.dataset.shotId);
    if (!shot) continue;
    const frameRow = card.querySelector('.sbFrameRow');
    if (!frameRow) continue;
    const patchRole = (role, renderFn, expectedSig) => {
      const existing = frameRow.querySelector(`.sbFrameSlot[data-slot-role="${role}"]`);
      if (existing && existing.dataset.slotSig === expectedSig) return;
      const fresh = renderFn();
      if (existing) existing.replaceWith(fresh);
      else frameRow.append(fresh);
    };
    const af = _activeFrame(shot, 'first');
    const fJob = af?.job_id ? findJobById(af.job_id) : null;
    patchRole('first', () => _renderFrameSlot(shot, 'first', L('首帧', 'START')), `first|${af?.id || ''}|${_slotJobSig(fJob)}`);
    if (shot.gen_mode === 'first_last') {
      const al = _activeFrame(shot, 'last');
      const lJob = al?.job_id ? findJobById(al.job_id) : null;
      patchRole('last', () => _renderFrameSlot(shot, 'last', L('尾帧桥接', 'END')), `last|${al?.id || ''}|${_slotJobSig(lJob)}`);
    }
    if (shot.video_job_id) {
      const vj = findJobById(shot.video_job_id);
      patchRole('video', () => _renderVideoSlot(shot), `video|${shot.video_job_id || ''}|${_slotJobSig(vj)}`);
    }
  }
  return true;
}

function _renderStoryboardDrawer(force = false) {
  const overlay = _ensureSbOverlay();
  if (!sbState.open) return;
  if (!force && _patchStoryboardInPlace()) return;
  const prevScroll = overlay.querySelector('.sbBody')?.scrollTop || 0;
  overlay.hidden = false;
  const drawer = tx('section', '', 'sbDrawer');
  const sb = sbState.sb;
  const dir = sbState.dir;

  const head = tx('div', '', 'sbHead');
  const hl = tx('div', '', 'sbHeadLeft');
  hl.append(svgIcon('clapper', 16), tx('h2', dir?.title || L('专业分镜', 'Storyboard'), 'sbTitle'));
  if (sb) hl.append(tx('span', `${sb.shots.length} 镜 · ${sb.total_seconds}s · ${_sbAspect()}`, 'sbMetaTag'));
  const hr = tx('div', '', 'sbHeadRight');
  const closeBtn = tx('button', '', 'iconCloseBtn');
  closeBtn.type = 'button';
  closeBtn.setAttribute('aria-label', L('关闭', 'Close'));
  closeBtn.append(svgIcon('x', 16));
  closeBtn.onclick = _closeStoryboardAll;
  hr.append(closeBtn);
  head.append(hl, hr);
  drawer.append(head);

  const tb = tx('div', '', 'sbToolbar');
  const tpls = tx('div', '', 'sbPillRow');
  for (const [k, zh, en] of SB_OPTS.templates) {
    const isAct = (sb?.template || 'auto') === k || (k === '30s_tvc' && sb?.template === '30s_tabletop');
    const b = tx('button', L(zh, en), 'sbChip' + (isAct ? ' isActive' : ''));
    b.type = 'button';
    b.disabled = sbState.loading || Boolean(sbState.busyMsg);
    b.onclick = () => _planStoryboardNow(k);
    tpls.append(b);
  }

  const actions = tx('div', '', 'sbToolGroup');
  const kfBtn = tx('button', '', 'sbChip isPrimary');
  kfBtn.type = 'button';
  kfBtn.disabled = !sb || sbState.loading || Boolean(sbState.busyMsg);
  kfBtn.append(svgIcon('layers', 13), tx('span', L('锁静帧', 'Keyframes')));
  kfBtn.onclick = () => _runAutoProduce('keyframes');

  const animBtn = tx('button', '', 'sbChip' + (sbState.animOpen ? ' isActive' : ''));
  animBtn.type = 'button';
  animBtn.disabled = !sb || !sb.shots?.length;
  animBtn.append(svgIcon('play', 13), tx('span', L('预演', 'Animatic')));
  animBtn.onclick = () => {
    sbState.animOpen = !sbState.animOpen;
    if (!sbState.animOpen && typeof _stopAnimatic === 'function') _stopAnimatic();
    else sbState.animIdx = 0;
    _renderStoryboardDrawer(true);
  };

  const pipeOn = Boolean(sbState.pipe?.active && sbState.pipe?.dirId === dir?.id);
  const vidBtn = tx('button', '', 'sbChip' + (pipeOn ? ' isActive' : ''));
  vidBtn.type = 'button';
  vidBtn.disabled = !sb || sbState.loading || (pipeOn ? sbState.pipe.joining : Boolean(sbState.busyMsg));
  vidBtn.title = pipeOn
    ? L('停止自动流水线（已提交任务不受影响）', 'Stop auto-pipeline')
    : L('后台补齐关键帧、生成镜头并拼片，提交后可关页', 'Continue rendering and stitching after you close this page');
  vidBtn.append(svgIcon(pipeOn ? 'x' : 'film', 13), tx('span', pipeOn ? (sbState.pipe.joining ? L('拼片中', 'Joining') : L('暂停', 'Pause')) : L('出成片', 'Render')));
  vidBtn.onclick = () => _runAutoProduce('videos');

  const otioBtn = tx('button', '', 'sbChip');
  otioBtn.type = 'button';
  otioBtn.disabled = !sb;
  otioBtn.title = L('导出 OpenTimelineIO (.otio) 到达芬奇/Premiere', 'Export .otio timeline');
  otioBtn.append(svgIcon('timeline', 13), tx('span', '.otio'));
  otioBtn.onclick = () => { window.open(`api/storyboard/${encodeURIComponent(dir.id)}/otio`, '_blank', 'noopener'); };

  const readyVidIds = _sbReadyVideoIds(sb);
  const deckBtn = tx('button', '', 'sbChip');
  deckBtn.type = 'button';
  deckBtn.disabled = !sb;
  deckBtn.title = L('导出导演阐述 + AV 双栏分镜表 HTML/PDF', 'Export Director Treatment & AV Storyboard');
  deckBtn.append(svgIcon('download', 13), tx('span', L('提案册', 'Deck')));
  deckBtn.onclick = () => { if (typeof exportPitchHtml === 'function') exportPitchHtml(); };

  const voOn = Boolean(sb?.include_vo);
  const voBtn = tx('button', '', 'sbChip' + (voOn ? ' isActive' : ''));
  voBtn.type = 'button';
  voBtn.disabled = !sb || sbState.loading || Boolean(sbState.busyMsg);
  voBtn.title = voOn
    ? L('当前带台词：视频模型直接朗读旁白（点击切为无台词版）', 'VO ON: spoken in video (click for clean No-VO)')
    : L('当前无台词版：纯画面与物理拟音，方便后期配 TTS（点击开启带台词）', 'No-VO default: clean Foley for post TTS (click to enable VO)');
  voBtn.append(svgIcon(voOn ? 'mic' : 'micOff', 13), tx('span', voOn ? L('带台词', 'VO') : L('无台词', 'No VO')));
  voBtn.onclick = async () => {
    if (!sb) return;
    sb.include_vo = !voOn;
    (sb.shots || []).forEach(s => { s.audio = { ...(s.audio || {}), mode: sb.include_vo ? 'same_pass' : 'separate' }; });
    await _persistStoryboard();
    showFormMsg(sb.include_vo ? L('已切换为「带台词版」，并重编译全部镜头。', 'Switched to With-VO & recompiled.') : L('已切换为「无台词版」，仅保留真实物理拟音。', 'Switched to No-VO (clean Foley).'), 3000);
    _renderStoryboardDrawer(true);
  };

  actions.append(voBtn, kfBtn, animBtn, vidBtn, otioBtn, deckBtn);
  if (readyVidIds.length >= 2 && typeof openStitchModal === 'function') {
    const stBtn = tx('button', '', 'sbChip sbStitchBtn');
    stBtn.type = 'button';
    stBtn.append(svgIcon('share', 13), tx('span', L(`拼片(${readyVidIds.length})`, `Stitch(${readyVidIds.length})`), 'sbStitchLabel'));
    stBtn.onclick = () => openStitchModal(readyVidIds, dir.title);
    actions.append(stBtn);
  }
  tb.append(tpls, actions);
  drawer.append(tb);

  if (sb?.lint?.issues?.length) {
    const lb = tx('div', '', 'sbLintBar isWarn');
    lb.append(svgIcon('alert', 14), tx('span', L(`导演体检提示 ${sb.lint.issues.length} 项（点击查看）`, `${sb.lint.issues.length} continuity/VO tips`)));
    lb.onclick = () => { sbState.lintOpen = !sbState.lintOpen; _renderStoryboardDrawer(true); };
    drawer.append(lb);
    if (sbState.lintOpen) {
      const ul = tx('ul', '', 'sbLintList');
      sb.lint.issues.forEach(it => ul.append(tx('li', it.message)));
      drawer.append(ul);
    }
  }

  const body = tx('div', '', 'sbBody');
  if (sbState.loading || sbState.busyMsg) {
    const box = tx('div', '', 'sbLoadingBox');
    box.append(svgIcon('sparkles', 22), tx('span', sbState.busyMsg || L('AI 导演处理中…', 'AI director working…'), 'sbLoadingText'));
    body.append(box);
  } else if (sbState.loadError && !sb) {
    const box = tx('div', '', 'sbLoadingBox');
    const retryBtn = tx('button', L('重试加载 / 规划分镜', 'Retry'), 'sbChip isPrimary');
    retryBtn.type = 'button';
    retryBtn.onclick = () => _openStoryboardDrawerImpl(dir);
    box.append(svgIcon('alert', 20), tx('span', sbState.loadError), retryBtn);
    body.append(box);
  }
  if (sbState.animOpen && sb?.shots?.length && typeof _renderAnimaticPanel === 'function') {
    body.append(_renderAnimaticPanel());
  }
  if (sb?.shots?.length && typeof _renderSbTimelineRail === 'function') {
    const railWrap = tx('div', '', 'sbTimelineRailWrap');
    const railHead = tx('div', '', 'sbTimelineRailHead');
    railHead.append(
      tx('span', L('比例时间轴（拖拽调镜序 · 点击定位）', 'Proportional Timeline (Drag to reorder · Click to jump)'), 'micro'),
      tx('span', `${sb.total_seconds || 0}s`, 'sbRailTotal')
    );
    railWrap.append(railHead, _renderSbTimelineRail(sb.shots, { anim: false }));
    body.append(railWrap);
  }
  if (sb?.director_statement) body.append(tx('p', sb.director_statement, 'sbStatement'));
  if (sb?.shots?.length) {
    sb.shots.forEach((sh, i) => body.append(_renderShotCard(sh, i)));
  }
  drawer.append(body);
  if (typeof _releaseVideosIn === 'function') _releaseVideosIn(overlay);
  sbState.lastDrawerSig = _sbDrawerStructSig();
  overlay.replaceChildren(drawer);
  if (prevScroll > 0) body.scrollTop = prevScroll;
}

async function _openStoryboardDrawerImpl(dir, opts = {}) {
  if (!dir) return;
  if (typeof _stopAnimatic === 'function') _stopAnimatic();
  const seq = ++sbState.loadSeq;
  sbState.bibleOpen = false;
  sbState.open = true;
  sbState.dir = dir;
  sbState.sb = null;
  sbState.lastDrawerSig = '';
  sbState.loadError = '';
  sbState.loading = true;
  sbState.busyMsg = L('正在读取分镜表…', 'Loading storyboard…');
  _renderStoryboardDrawer(true);
  try {
    if (!opts.forceReplan) {
      const res = await api(`storyboard/${encodeURIComponent(dir.id)}`);
      if (seq !== sbState.loadSeq || !sbState.open || sbState.dir?.id !== dir.id) return;
      if (res?.storyboard) {
        _ingestSbJobs(res);
        sbState.sb = res.storyboard;
        sbState.loading = false;
        sbState.busyMsg = '';
        if (typeof syncProduction === 'function') syncProduction(true);
        _renderStoryboardDrawer(true);
        return;
      }
    }
    await _planStoryboardNow(opts.template || 'auto', opts.steer || '', seq);
  } catch (e) {
    if (seq !== sbState.loadSeq) return;
    sbState.loading = false;
    sbState.busyMsg = '';
    sbState.loadError = formatUserError(e, '读取分镜失败，请点击重试。', 'Failed to load storyboard.');
    _renderStoryboardDrawer(true);
  }
}

function refreshStoryboardDrawerIfOpen() {
  if (!sbState.open || !sbState.sb || sbState.animPlaying) return;
  const ov = $('sbOverlay');
  if (ov && ov.contains(document.activeElement) && ['INPUT', 'TEXTAREA', 'SELECT'].includes(document.activeElement?.tagName)) {
    return;
  }
  _renderStoryboardDrawer(false);
}

document.addEventListener('keydown', e => {
  if (!sbState.open && !sbState.bibleOpen) return;
  if (($('preview') && !$('preview').hidden) || ($('stitchModal') && !$('stitchModal').hidden) || ($('refineModal') && !$('refineModal').hidden)) return;
  if (e.key === 'Escape') {
    _closeStoryboardAll();
    return;
  }
  if (sbState.animOpen && !['INPUT', 'TEXTAREA', 'SELECT'].includes(document.activeElement?.tagName)) {
    const shots = sbState.sb?.shots || [];
    if (!shots.length) return;
    if (e.key === ' ') {
      e.preventDefault();
      if (sbState.animPlaying) _stopAnimatic();
      else { sbState.animPlaying = true; _scheduleAnimNext(); }
      _patchAnimaticInPlace();
    } else if (e.key === 'ArrowRight') {
      _stopAnimatic();
      sbState.animIdx = (sbState.animIdx + 1) % shots.length;
      _patchAnimaticInPlace();
    } else if (e.key === 'ArrowLeft') {
      _stopAnimatic();
      sbState.animIdx = (sbState.animIdx - 1 + shots.length) % shots.length;
      _patchAnimaticInPlace();
    }
  }
});
