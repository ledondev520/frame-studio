'use strict';

// ---------- Creative Exploration Branching Tree & Cards ----------
function makeTileKey(kind, refId, j, extra = '') {
  return `${lang}:${kind}:${refId}:${j ? `${j.state}:${j.media_ready ? 1 : 0}:${j.progress || 0}:${j.gpu || ''}:${j.message || ''}` : 'sync'}:${extra}`;
}

function buildDirectionMedia(dir, prevMedia = null) {
  const wrap = tx('div', '', 'cardMedia');
  wrap.dataset.dirMedia = dir.id;
  const imgList = dir.imageJobs || [];
  const vidList = dir.videoJobs || [];
  if (!imgList.length && !vidList.length) return null;

  const reusable = new Map();
  if (prevMedia) {
    for (const el of prevMedia.querySelectorAll('.mediaTile[data-tile-key]')) {
      reusable.set(el.dataset.tileKey, el);
    }
  }
  const sigParts = [];

  for (let idx = 0; idx < imgList.length; idx++) {
    const ref = imgList[idx];
    const j = findJobById(ref.id);
    const tKey = makeTileKey('img', ref.id, j, `${videoEngine === 'h3' ? 'h3' : 'v'}:${busyDirActions.has('vid:' + dir.id) ? 1 : 0}:${idx}`);
    sigParts.push(tKey);
    if (reusable.has(tKey)) {
      wrap.append(reusable.get(tKey));
      continue;
    }
    const tile = tx('div', '', 'mediaTile');
    tile.dataset.tileKey = tKey;
    if (j && j.state === 'done' && j.media_ready) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'mediaThumbBtn';
      btn.title = L('点击放大查看概念图', 'Click to inspect concept image');
      const im = document.createElement('img');
      im.src = thumbUrl(j, 'sm');
      im.loading = 'lazy';
      im.decoding = 'async';
      im.alt = dir.title + L(' 概念图', ' concept image');
      im.dataset.jobId = j.id;
      im.onerror = () => {
        if (im.dataset.fb) return;
        im.dataset.fb = '1';
        im.src = mediaUrl(j);
      };
      btn.append(im);
      btn.onclick = () => openPreview(j);

      const foot = tx('div', '', 'mediaTileFoot');
      foot.append(modelBadgeEl(j.gpu, 'micro', L('概念帧', 'Concept')));
      const acts = tx('span', '');
      acts.style.display = 'inline-flex';
      acts.style.gap = '4px';
      acts.style.alignItems = 'center';
      if (videoEngine !== 'h3') {
        const animBtn = busyDirActions.has('vid:' + dir.id)
          ? tx('button', L('提交中…', 'Sending…'), 'mediaTileBtn')
          : iconBtn('play', L('拉动样片', 'Animate'), 'mediaTileBtn', 11);
        animBtn.type = 'button';
        animBtn.disabled = busyDirActions.has('vid:' + dir.id);
        animBtn.title = L('以这张概念帧为首帧生成动态样片', 'Animate this concept frame into a video reel');
        animBtn.onclick = () => generateDirectionVideo(dir, j);
        acts.append(animBtn);
      }
      const rm = removeBtn(L('从卡片移除', 'Remove from card'));
      rm.onclick = () => {
        dir.imageJobs.splice(idx, 1);
        changed();
        renderExploreStage(false);
        renderTopicTray();
      };
      acts.append(rm);
      foot.append(acts);
      tile.append(btn, foot);
    } else {
      const pend = tx('div', '', 'mediaPending');
      const st = j ? stateLabel(j.state) : L('同步中', 'Syncing');
      const detail = j?.state === 'failed'
        ? (cleanUserStatus(j.message) || L('生成未完成', 'Generation failed'))
        : j?.state === 'running'
          ? L(`生成概念图中${j.progress ? ' ' + j.progress + '%' : '…'}`, `Rendering image${j.progress ? ' ' + j.progress + '%' : '…'}`)
          : (cleanUserStatus(j?.message) || L(`概念图 · ${st}`, `Image · ${st}`));
      pend.append(tx('span', detail));
      const foot = tx('div', '', 'mediaTileFoot');
      foot.append(modelBadgeEl(j?.gpu, 'micro', L('概念帧', 'Concept')));
      const acts = tx('span', '');
      acts.style.display = 'inline-flex';
      acts.style.gap = '4px';
      acts.style.alignItems = 'center';
      if (j?.state === 'failed') {
        const retryBtn = tx('button', L('重试', 'Retry'), 'mediaTileBtn');
        retryBtn.type = 'button';
        retryBtn.onclick = () => {
          dir.imageJobs.splice(idx, 1);
          generateDirectionImage(dir);
        };
        acts.append(retryBtn);
      }
      const rm = removeBtn(L('移除记录', 'Remove'));
      rm.onclick = () => {
        dir.imageJobs.splice(idx, 1);
        changed();
        renderExploreStage(false);
      };
      acts.append(rm);
      foot.append(acts);
      tile.append(pend, foot);
    }
    wrap.append(tile);
  }

  for (let idx = 0; idx < vidList.length; idx++) {
    const ref = vidList[idx];
    const j = findJobById(ref.id);
    const tKey = makeTileKey('vid', ref.id, j, String(idx));
    sigParts.push(tKey);
    if (reusable.has(tKey)) {
      wrap.append(reusable.get(tKey));
      continue;
    }
    const tile = tx('div', '', 'mediaTile');
    tile.dataset.tileKey = tKey;
    if (j && j.state === 'done' && j.media_ready) {
      const posterWrap = tx('div', '', 'mediaVideoPoster');
      const poster = document.createElement('img');
      poster.src = thumbUrl(j, 'sm');
      poster.loading = 'lazy';
      poster.decoding = 'async';
      poster.alt = '';
      poster.onerror = () => poster.remove();
      const play = iconBtn('play', `${j.seconds || dir.recommended_seconds}s`, 'mediaVideoBadge', 12);
      play.onclick = () => openPreview(j);
      bindHoverWarm(posterWrap, j);
      posterWrap.append(poster, play);
      const foot = tx('div', '', 'mediaTileFoot');
      foot.append(modelBadgeEl(j.gpu, 'micro', L('动态样片', 'Concept Reel')));
      const acts = tx('span', '');
      acts.style.display = 'inline-flex';
      acts.style.gap = '6px';
      acts.style.alignItems = 'center';
      const rm = removeBtn(L('从卡片移除', 'Remove from card'));
      rm.onclick = () => {
        dir.videoJobs.splice(idx, 1);
        changed();
        renderExploreStage(false);
        renderTopicTray();
      };
      acts.append(rm);
      foot.append(acts);
      tile.append(posterWrap, foot);
    } else {
      const pend = tx('div', '', 'mediaPending');
      const st = j ? stateLabel(j.state) : L('同步中', 'Syncing');
      const detail = j?.state === 'failed'
        ? (cleanUserStatus(j.message) || L('样片未完成', 'Video failed'))
        : j?.state === 'running'
          ? L(`生成样片中${j.progress ? ' ' + j.progress + '%' : '…'}`, `Rendering video${j.progress ? ' ' + j.progress + '%' : '…'}`)
          : (cleanUserStatus(j?.message) || L(`动态样片 · ${st}`, `Reel · ${st}`));
      pend.append(tx('span', detail));
      const foot = tx('div', '', 'mediaTileFoot');
      foot.append(tx('span', L(`${dir.recommended_seconds}秒样片`, `${dir.recommended_seconds}s Reel`), 'micro'));
      const acts = tx('span', '');
      acts.style.display = 'inline-flex';
      acts.style.gap = '4px';
      acts.style.alignItems = 'center';
      if (j?.state === 'failed') {
        const retryBtn = tx('button', L('重试', 'Retry'), 'mediaTileBtn');
        retryBtn.type = 'button';
        retryBtn.onclick = () => {
          dir.videoJobs.splice(idx, 1);
          generateDirectionVideo(dir);
        };
        acts.append(retryBtn);
      }
      const rm = removeBtn(L('移除记录', 'Remove'));
      rm.onclick = () => {
        dir.videoJobs.splice(idx, 1);
        changed();
        renderExploreStage(false);
      };
      acts.append(rm);
      foot.append(acts);
      tile.append(pend, foot);
    }
    wrap.append(tile);
  }

  wrap.dataset.mediaSig = sigParts.join('|');
  return wrap;
}

function dirMediaSig(dir) {
  const parts = [];
  (dir.imageJobs || []).forEach((ref, idx) => {
    parts.push(makeTileKey('img', ref.id, findJobById(ref.id), `${videoEngine === 'h3' ? 'h3' : 'v'}:${busyDirActions.has('vid:' + dir.id) ? 1 : 0}:${idx}`));
  });
  (dir.videoJobs || []).forEach((ref, idx) => {
    parts.push(makeTileKey('vid', ref.id, findJobById(ref.id), String(idx)));
  });
  return parts.join('|');
}

function patchExploreMediaOnly() {
  const topic = currentTopic();
  const dirMap = new Map((topic.directions || []).map(d => [d.id, d]));
  for (const card of document.querySelectorAll('.angleCard[data-dir-id]')) {
    const dir = dirMap.get(card.dataset.dirId);
    if (!dir) continue;
    const oldMedia = card.querySelector('.cardMedia');
    const nextSig = dirMediaSig(dir);
    if (!(oldMedia && oldMedia.dataset.mediaSig === nextSig)) {
      const nextMedia = buildDirectionMedia(dir, oldMedia);
      if (oldMedia && nextMedia) oldMedia.replaceWith(nextMedia);
      else if (oldMedia && !nextMedia) oldMedia.remove();
      else if (!oldMedia && nextMedia) {
        const fold = card.querySelector('.anglePromptFold');
        if (fold) card.insertBefore(nextMedia, fold);
        else card.append(nextMedia);
      }
    }
    // Keep card's video CTA label synced when a concept image finishes
    const vidBtn = card.querySelector('.angleActions button:nth-child(2)');
    if (vidBtn && !busyDirActions.has('vid:' + dir.id)) {
      const hasReadyImg = [...(dir.imageJobs || [])].some(x => {
        const j = findJobById(x.id);
        return j && j.state === 'done' && j.media_ready;
      });
      vidBtn.textContent = (hasReadyImg && videoEngine !== 'h3') ? L('图生样片', 'Animate Frame') : L('动态样片', 'Video Reel');
    }
  }
}

function removeDirectionWithDescendants(topic, id) {
  const toDelete = new Set([id]);
  let growing = true;
  while (growing) {
    growing = false;
    for (const d of topic.directions) {
      if (!toDelete.has(d.id) && toDelete.has(d.parentId)) {
        toDelete.add(d.id);
        growing = true;
      }
    }
  }
  topic.directions = topic.directions.filter(d => !toDelete.has(d.id));
  for (const x of toDelete) {
    openSteerDirs.delete(x);
    openPromptDirs.delete(x);
    steerDrafts.delete(x);
  }
}

const hookTtsCache = new Map();
let activeHookAudio = null;
let activeHookBtn = null;

async function toggleHookAudition(text, btn) {
  const clean = String(text || '').trim();
  if (!clean) return;
  if (activeHookBtn === btn && activeHookAudio && !activeHookAudio.paused) {
    activeHookAudio.pause();
    btn.textContent = L('试听旁白', 'Play VO');
    btn.dataset.playing = '0';
    return;
  }
  if (activeHookAudio) {
    activeHookAudio.pause();
    if (activeHookBtn) {
      activeHookBtn.textContent = L('试听旁白', 'Play VO');
      activeHookBtn.dataset.playing = '0';
    }
  }
  const cacheKey = `${lang}:${clean}`;
  let url = hookTtsCache.get(cacheKey);
  if (!url) {
    btn.disabled = true;
    btn.textContent = L('合成中…', 'Voicing…');
    try {
      const res = await fetch(BASE + 'api/tts', {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text: clean, style: lang === 'en' ? 'english' : 'commercial', voice: 'nova' })
      });
      if (!res.ok) throw new Error('tts');
      url = URL.createObjectURL(await res.blob());
      hookTtsCache.set(cacheKey, url);
    } catch {
      btn.disabled = false;
      btn.textContent = L('试听失败', 'VO Failed');
      setTimeout(() => { btn.textContent = L('试听旁白', 'Play VO'); }, 2200);
      return;
    } finally {
      btn.disabled = false;
    }
  }
  const audio = new Audio(url);
  activeHookAudio = audio;
  activeHookBtn = btn;
  btn.textContent = L('暂停旁白', 'Pause VO');
  btn.dataset.playing = '1';
  audio.onended = () => {
    if (activeHookBtn === btn) {
      btn.textContent = L('试听旁白', 'Play VO');
      btn.dataset.playing = '0';
    }
  };
  audio.play().catch(() => {
    btn.textContent = L('试听旁白', 'Play VO');
    btn.dataset.playing = '0';
  });
}

function buildAngleCard(dir, childCount) {
  const topic = currentTopic();
  const card = tx('article', '', 'angleCard' + (dir.starred ? ' isStarred' : ''));
  card.dataset.dirId = dir.id;

  const head = tx('div', '', 'angleHead');
  const tags = tx('div', '', 'angleTags');
  tags.append(tx('span', dir.tag || L('方向', 'Angle'), 'angleTag'));
  tags.append(tx('span', `${dir.recommended_seconds || 15}s`, 'angleSec'));
  if (childCount > 0) tags.append(tx('span', L(`${childCount} 支`, `${childCount} sub`), 'angleSec'));

  const tools = tx('div', '', 'angleHeadTools');
  const starBtn = iconBtn(dir.starred ? 'starFilled' : 'star', dir.starred ? L('已选', 'Picked') : L('提案', 'Pick'), 'starBtn', 12);
  starBtn.setAttribute('aria-pressed', String(Boolean(dir.starred)));
  starBtn.onclick = () => {
    dir.starred = !dir.starred;
    changed();
    renderExploreStage();
  };
  const delBtn = removeBtn(L('移除', 'Remove'));
  delBtn.onclick = () => {
    removeDirectionWithDescendants(topic, dir.id);
    changed();
    renderExploreStage();
    renderTopicTray();
  };
  tools.append(starBtn, delBtn);
  head.append(tags, tools);
  card.append(head);

  card.append(tx('h4', dir.title, 'angleTitle'));
  if (dir.why_unexpected) card.append(tx('p', dir.why_unexpected, 'angleWhy'));

  const vBox = tx('div', '', 'angleVisualBox');
  if (dir.visual_metaphor) vBox.append(tx('p', dir.visual_metaphor, 'angleVisual'));
  const hookWrap = tx('div', '', 'angleHookWrap');
  const hookQuote = tx('blockquote', dir.hook_line ? L(`“${dir.hook_line}”`, `"${dir.hook_line}"`) : '', 'angleHook');
  const hookTtsBtn = tx('button', L('试听旁白', 'Play VO'), 'hookTtsBtn');
  hookTtsBtn.type = 'button';
  hookTtsBtn.title = L('用 OpenAI 语音试听开场旁白', 'Audition opening voiceover with OpenAI TTS');
  hookTtsBtn.onclick = () => toggleHookAudition(dir.hook_line, hookTtsBtn);
  hookWrap.hidden = !dir.hook_line;
  hookWrap.append(hookQuote, hookTtsBtn);
  vBox.append(hookWrap);
  if (dir.visual_metaphor || dir.hook_line) card.append(vBox);

  const mediaEl = buildDirectionMedia(dir);
  if (mediaEl) card.append(mediaEl);

  const fold = document.createElement('details');
  fold.className = 'anglePromptFold';
  fold.open = openPromptDirs.has(dir.id);
  fold.ontoggle = () => {
    if (fold.open) {
      openPromptDirs.add(dir.id);
      if (!dir.image_prompt || !dir.video_prompt) ensureDirectionPrompts(dir, topic);
    } else {
      openPromptDirs.delete(dir.id);
    }
  };
  fold.append(tx('summary', L('提示词与台词', 'Prompts & Line')));
  const foldBody = tx('div', '', 'anglePromptBody');
  const hookLbl = tx('label', L('开场旁白 / 台词', 'Opening Voiceover / Line'));
  const hookInp = document.createElement('input');
  hookInp.type = 'text';
  hookInp.maxLength = 400;
  hookInp.placeholder = L('将作为开场原声旁白带入样片', 'Spoken naturally in the opening of the reel');
  hookInp.value = dir.hook_line || '';
  hookInp.oninput = () => {
    dir.hook_line = hookInp.value.trim();
    hookQuote.textContent = dir.hook_line ? L(`“${dir.hook_line}”`, `"${dir.hook_line}"`) : '';
    hookWrap.hidden = !dir.hook_line;
    changed();
  };
  const imgLbl = tx('label', L('生图提示词', 'Image Prompt'));
  const imgTa = document.createElement('textarea');
  imgTa.rows = 2;
  imgTa.dataset.promptField = 'image';
  imgTa.placeholder = L('正在后台自动补全专业生图提示词…', 'Auto-generating production image prompt…');
  imgTa.value = dir.image_prompt || '';
  imgTa.oninput = () => { dir.image_prompt = imgTa.value; changed(); };
  const vidLbl = tx('label', L('样片提示词', 'Video Prompt'));
  const vidTa = document.createElement('textarea');
  vidTa.rows = 2;
  vidTa.dataset.promptField = 'video';
  vidTa.placeholder = L('正在后台自动补全专业样片提示词…', 'Auto-generating production video prompt…');
  vidTa.value = dir.video_prompt || '';
  vidTa.oninput = () => { dir.video_prompt = vidTa.value; changed(); };
  foldBody.append(hookLbl, hookInp, imgLbl, imgTa, vidLbl, vidTa);
  fold.append(foldBody);
  card.append(fold);

  if (openSteerDirs.has(dir.id)) {
    const steerBox = tx('div', '', 'steerBox');
    const inp = document.createElement('input');
    inp.type = 'text';
    inp.placeholder = L('输入细分方向（留空自动深挖）', 'Steer sub-angles (leave blank to auto-branch)');
    inp.value = steerDrafts.get(dir.id) || '';
    inp.oninput = () => steerDrafts.set(dir.id, inp.value);
    const dirStreaming = streamTasks.has(dir.id);
    const go = tx('button', dirStreaming ? L('延展中…', 'Branching…') : L('延展', 'Branch'), 'primary compactBtn');
    go.type = 'button';
    go.disabled = dirStreaming;
    go.onclick = () => exploreDirections(dir, inp.value);
    inp.onkeydown = e => {
      if (e.key === 'Enter' && !streamTasks.has(dir.id)) {
        e.preventDefault();
        go.click();
      }
    };
    steerBox.append(inp, go);
    card.append(steerBox);
  }

  const acts = tx('div', '', 'angleActions');
  const imgBusy = busyDirActions.has('img:' + dir.id);
  const imgBtn = tx('button', imgBusy ? L('提交中…', 'Sending…') : (dir.imageJobs.length ? L('再出图', 'New Frame') : L('概念图', 'Concept Frame')), 'actBtn actPrimary');
  imgBtn.type = 'button';
  imgBtn.disabled = imgBusy;
  imgBtn.onclick = () => generateDirectionImage(dir);

  const readyImg = [...(dir.imageJobs || [])].reverse().map(x => findJobById(x.id)).find(j => j && j.state === 'done' && j.media_ready);
  const vidBusy = busyDirActions.has('vid:' + dir.id);
  const vidLabel = vidBusy
    ? L('提交中…', 'Sending…')
    : (readyImg && videoEngine !== 'h3' ? L('图生样片', 'Animate Frame') : L('动态样片', 'Video Reel'));
  const vidBtn = tx('button', vidLabel, 'actBtn');
  vidBtn.type = 'button';
  vidBtn.disabled = vidBusy;
  vidBtn.onclick = () => generateDirectionVideo(dir, readyImg || null);

  const branchBusy = busyDirActions.has('branch:' + dir.id);
  const branchBtn = tx('button', branchBusy ? L('延展中…', 'Branching…') : (openSteerDirs.has(dir.id) ? L('收起', 'Close') : L('往下拓', 'Branch')), 'actBtn');
  branchBtn.type = 'button';
  branchBtn.disabled = branchBusy;
  branchBtn.onclick = () => {
    if (openSteerDirs.has(dir.id)) openSteerDirs.delete(dir.id);
    else openSteerDirs.add(dir.id);
    renderExploreStage();
    if (openSteerDirs.has(dir.id)) {
      const inp = document.querySelector(`.angleCard[data-dir-id="${dir.id}"] .steerBox input`);
      if (inp) inp.focus({ preventScroll: true });
    }
  };

  acts.append(imgBtn, vidBtn, branchBtn);
  card.append(acts);
  return card;
}

function renderBranchGroup(items, byParent, depth = 0) {
  const group = tx('div', '', 'branchGroup');
  const grid = tx('div', '', 'branchGrid');
  for (const d of items) {
    const kids = byParent.get(d.id) || [];
    grid.append(buildAngleCard(d, kids.length));
  }
  group.append(grid);

  for (const d of items) {
    const kids = byParent.get(d.id) || [];
    if (!kids.length) continue;
    const sub = tx('div', '', 'branchChildren');
    sub.dataset.branchOf = d.id;
    const crumb = tx('div', '', 'branchCrumb');
    crumb.append(svgIcon('cornerDownRight', 13), document.createTextNode(L(`延展自「${d.title}」（${kids.length} 个子方向）`, `Branched from "${d.title}" (${kids.length} sub-angles)`)));
    sub.append(crumb);
    sub.append(renderBranchGroup(kids, byParent, depth + 1));
    group.append(sub);
  }
  return group;
}

let lastExploreStructKey = '';

function exploreStructKey(topic) {
  return [
    lang,
    topic.id,
    videoEngine,
    [...streamTasks.keys()].sort().join(','),
    ...(topic.directions || []).map(d => `${d.id}:${d.parentId}:${d.starred ? 1 : 0}:${openSteerDirs.has(d.id) ? 1 : 0}:${busyDirActions.has('img:' + d.id) ? 1 : 0}:${busyDirActions.has('vid:' + d.id) ? 1 : 0}:${busyDirActions.has('branch:' + d.id) ? 1 : 0}`)
  ].join('|');
}

function renderExploreStage(fromPoll = false) {
  const topic = currentTopic();
  const stage = $('exploreStage');
  const tree = $('branchTree');
  if (studioMode !== 'pitch') {
    stage.hidden = true;
    return;
  }
  if (streamTasks.size && fromPoll) {
    patchExploreMediaOnly();
    return;
  }
  const hasDirs = (topic.directions || []).length > 0;
  const showStage = hasDirs || Boolean(topic.diagnosis) || streamTasks.size > 0;

  stage.hidden = !showStage;
  updateStreamBar();
  if ($('exportPitchBtn')) $('exportPitchBtn').hidden = true;
  if ($('exportPitchBtn2')) $('exportPitchBtn2').hidden = !hasDirs;
  if ($('batchImagesBtn')) $('batchImagesBtn').hidden = !hasDirs;

  if (!showStage) {
    lastExploreStructKey = '';
    tree.replaceChildren();
    return;
  }

  const rootTask = streamTasks.get('root');
  if ($('diagnosisBar')) $('diagnosisBar').hidden = !hasDirs && !topic.diagnosis && !rootTask?.partial;
  $('topicHeading').textContent = topicDisplayTitle(topic);
  $('diagnosisText').textContent = topic.diagnosis || '';
  $('diagnosisText').hidden = !topic.diagnosis;
  $('diagnosisText').classList.remove('streamCaret');
  if ($('styleAnchorInput') && document.activeElement !== $('styleAnchorInput')) {
    $('styleAnchorInput').value = topic.styleAnchor || '';
  }

  const starredN = topic.directions.filter(d => d.starred).length;
  const pitchLabel = starredN ? L(`导出提案 (${starredN})`, `Export Deck (${starredN})`) : L('导出提案', 'Export Deck');
  if ($('exportPitchBtn') && !$('exportPitchBtn').dataset.busy) $('exportPitchBtn').textContent = pitchLabel;
  if ($('exportPitchBtn2') && !$('exportPitchBtn2').dataset.busy) $('exportPitchBtn2').textContent = pitchLabel;

  const sKey = exploreStructKey(topic);
  if (fromPoll && (sKey === lastExploreStructKey || tree.contains(document.activeElement))) {
    patchExploreMediaOnly();
    return;
  }
  lastExploreStructKey = sKey;

  const idSet = new Set(topic.directions.map(d => d.id));
  const byParent = new Map();
  const roots = [];
  for (const d of topic.directions) {
    if (!d.parentId || !idSet.has(d.parentId)) {
      roots.push(d);
    } else {
      if (!byParent.has(d.parentId)) byParent.set(d.parentId, []);
      byParent.get(d.parentId).push(d);
    }
  }
  tree.replaceChildren(roots.length ? renderBranchGroup(roots, byParent, 0) : tx('div', L('点击上方「发散方向」生成创意卡片', 'Click "Explore" above to generate creative cards.'), 'empty'));
  if (streamTasks.size) renderStreamingPreview();
}
