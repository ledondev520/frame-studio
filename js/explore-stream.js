'use strict';

// ---------- Creative Exploration & Branching Tree (Parallel Streaming) ----------
function formatThoughtText(raw) {
  return String(raw || '').replace(/\*\*(.+?)\*\*/g, '$1').replace(/^\s*\n+/, '');
}

function stopThoughtPumpIfIdle() {
  const needsPump = [...streamTasks.values()].some(s => s.thought && s.thoughtShownLen < s.thought.length);
  if (!needsPump && thoughtPumpTimer) {
    clearInterval(thoughtPumpTimer);
    thoughtPumpTimer = null;
  }
}

function startThoughtPump() {
  if (thoughtPumpTimer) return;
  thoughtPumpTimer = setInterval(() => {
    let progressed = false;
    for (const s of streamTasks.values()) {
      if (!s.thought || s.thoughtShownLen >= s.thought.length) continue;
      const rem = s.thought.length - s.thoughtShownLen;
      const step = Math.max(2, Math.ceil(rem / 16));
      s.thoughtShownLen = Math.min(s.thought.length, s.thoughtShownLen + step);
      progressed = true;
    }
    if (progressed) updateStreamBar();
    stopThoughtPumpIfIdle();
  }, 25);
}

function updateStreamBar() {
  const bar = $('streamBar');
  if (!bar) return;
  const active = [...streamTasks.values()];
  const toggleBtn = $('streamThoughtToggle');
  const stopBtn = $('streamStopBtn');
  const thoughtBox = $('streamThoughtBox');
  const thoughtText = $('streamThoughtText');
  if (!active.length) {
    bar.hidden = true;
    if (toggleBtn) toggleBtn.hidden = true;
    if (stopBtn) stopBtn.hidden = true;
    if (thoughtBox) thoughtBox.hidden = true;
    if (thoughtText) {
      thoughtText.textContent = '';
      thoughtText.classList.remove('isThinking');
    }
    stopThoughtPumpIfIdle();
    return;
  }
  bar.hidden = false;
  if (stopBtn) {
    stopBtn.hidden = false;
    stopBtn.textContent = L('停止', 'Stop');
  }
  const earliest = Math.min(...active.map(s => s.startedAt));
  const elapsed = Math.max(0, Math.floor((Date.now() - earliest) / 1000));
  const msg = active.length > 1
    ? L(`正在并行流式生成 ${active.length} 路创意方向…`, `Streaming ${active.length} creative tracks in parallel…`)
    : (active[0].status || L('正在流式生成创意方向…', 'Streaming creative angles…'));
  if ($('streamText')) $('streamText').textContent = msg;
  if ($('streamElapsed')) $('streamElapsed').textContent = `${elapsed}s`;

  const focusTask = [...active].reverse().find(s => s.thought) || null;
  if (!focusTask) {
    if (toggleBtn) toggleBtn.hidden = true;
    if (thoughtBox) thoughtBox.hidden = true;
    return;
  }
  const open = Boolean(focusTask.thoughtOpen);
  if (toggleBtn) {
    toggleBtn.hidden = false;
    toggleBtn.setAttribute('aria-expanded', String(open));
    const tip = open ? L('收起思考', 'Hide thinking') : L('查看思考', 'View thinking');
    toggleBtn.title = tip;
    toggleBtn.setAttribute('aria-label', tip);
    if (toggleBtn.dataset.open !== String(open)) {
      toggleBtn.dataset.open = String(open);
      toggleBtn.replaceChildren(svgIcon(open ? 'chevronUp' : 'chevronDown', 14));
    }
  }
  if (thoughtBox && thoughtText) {
    const nearBottom = thoughtBox.hidden || (thoughtBox.scrollHeight - thoughtBox.scrollTop - thoughtBox.clientHeight < 40);
    thoughtBox.hidden = !open;
    const shown = focusTask.partial
      ? focusTask.thought
      : focusTask.thought.slice(0, Math.max(1, focusTask.thoughtShownLen || 0));
    if (thoughtText.textContent !== shown) thoughtText.textContent = shown;
    thoughtText.classList.toggle('isThinking', !focusTask.partial || (focusTask.thoughtShownLen < focusTask.thought.length));
    if (open && nearBottom) thoughtBox.scrollTop = thoughtBox.scrollHeight;
  }
}

function buildStreamingCard(item, idx, isLast) {
  const ready = ('_ready' in item) ? Boolean(item._ready) : !isLast;
  const live = !ready;
  const card = tx('article', '', 'angleCard isStreaming');
  const head = tx('div', '', 'angleHead');
  const tags = tx('div', '', 'angleTags');
  tags.append(tx('span', item.tag || L(`方向 ${idx + 1}`, `Angle ${idx + 1}`), 'angleTag'));
  if (item.recommended_seconds) tags.append(tx('span', `${item.recommended_seconds}s`, 'angleSec'));
  head.append(tags, tx('span', live ? L('生成中…', 'Streaming…') : L('已成型', 'Ready'), 'streamBadge'));
  card.append(head);

  if (item.title) {
    const h = tx('h4', item.title, 'angleTitle' + (live && !item.why_unexpected ? ' streamCaret' : ''));
    card.append(h);
  } else {
    const sk = tx('div', '', 'streamSkelLine');
    sk.style.width = '68%';
    sk.style.height = '18px';
    card.append(sk);
  }

  if (item.why_unexpected) {
    card.append(tx('p', item.why_unexpected, 'angleWhy' + (live && !item.visual_metaphor ? ' streamCaret' : '')));
  } else if (item.title) {
    const sk = tx('div', '', 'streamSkelLine');
    sk.style.width = '92%';
    card.append(sk);
  }

  if (item.visual_metaphor || item.hook_line) {
    const vBox = tx('div', '', 'angleVisualBox');
    if (item.visual_metaphor) {
      vBox.append(tx('p', item.visual_metaphor, 'angleVisual' + (live && !item.hook_line ? ' streamCaret' : '')));
    }
    if (item.hook_line) {
      vBox.append(tx('blockquote', L(`“${item.hook_line}”`, `"${item.hook_line}"`), 'angleHook' + (live ? ' streamCaret' : '')));
    }
    card.append(vBox);
  } else if (item.why_unexpected) {
    const sk = tx('div', '', 'streamSkelLine');
    sk.style.width = '84%';
    card.append(sk);
  }
  return card;
}

function renderStreamingPreview() {
  if (!streamTasks.size || studioMode !== 'pitch') return;
  const topic = currentTopic();
  const stage = $('exploreStage');
  const tree = $('branchTree');
  stage.hidden = false;
  updateStreamBar();

  const diagBar = $('diagnosisBar');
  const rootTask = streamTasks.get('root');
  if (rootTask) {
    const fp = rootTask.fastPreview || {};
    const p = rootTask.partial || {};
    const titleVal = p.topic_title || fp.topic_title || '';
    const diagVal = p.diagnosis || fp.diagnosis || '';
    const styleVal = p.style_anchor || fp.style_anchor || '';
    const showDiag = Boolean(titleVal || diagVal || styleVal || topic.diagnosis || topic.directions.length);
    if (diagBar) diagBar.hidden = !showDiag;
    if (showDiag) {
      $('topicHeading').textContent = titleVal || topicDisplayTitle(topic);
      const diagText = diagVal || topic.diagnosis || '';
      $('diagnosisText').textContent = diagText;
      $('diagnosisText').hidden = !diagText;
      $('diagnosisText').classList.toggle('streamCaret', Boolean(diagVal && !(p.directions && p.directions.length)));
      if ($('styleAnchorInput') && styleVal && document.activeElement !== $('styleAnchorInput')) {
        $('styleAnchorInput').value = styleVal;
      }
    }
  } else if (diagBar) {
    diagBar.hidden = false;
  }

  for (const task of streamTasks.values()) {
    const p = task.partial || {};
    const dirs = Array.isArray(p.directions) && p.directions.length
      ? p.directions
      : [{ tag: L('构思中', 'Thinking'), title: '', why_unexpected: '' }];

    const streamBox = tx('div', '', 'branchGrid');
    streamBox.dataset.streamGrid = '1';
    dirs.forEach((item, idx) => {
      streamBox.append(buildStreamingCard(item, idx, idx === dirs.length - 1));
    });

    if (task.parentId) {
      const parentCard = tree.querySelector(`.angleCard[data-dir-id="${task.parentId}"]`);
      let container = tree.querySelector(`[data-stream-branch="${task.parentId}"]`);
      if (!container) {
        container = tx('div', '', 'branchChildren');
        container.dataset.streamBranch = task.parentId;
        const existingSub = tree.querySelector(`[data-branch-of="${task.parentId}"]`);
        if (existingSub) {
          existingSub.append(container);
        } else if (parentCard && parentCard.parentElement) {
          parentCard.parentElement.after(container);
        } else {
          tree.append(container);
        }
      }
      const parentDir = topic.directions.find(d => d.id === task.parentId);
      const crumb = tx('div', '', 'branchCrumb');
      crumb.append(svgIcon('cornerDownRight', 13), document.createTextNode(L(`正在延展「${parentDir?.title || '该方向'}」…`, `Branching from "${parentDir?.title || 'this angle'}"…`)));
      container.replaceChildren(crumb, streamBox);
      if (!task.scrolled) {
        task.scrolled = true;
        container.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
      }
    } else {
      let holder = tree.querySelector('[data-stream-root="1"]');
      if (!holder) {
        holder = tx('div', '', 'branchGroup');
        holder.dataset.streamRoot = '1';
        if (topic.directions.length) tree.append(holder);
        else tree.replaceChildren(holder);
      }
      holder.replaceChildren(streamBox);
      if (!task.scrolled) {
        task.scrolled = true;
        stage.scrollIntoView({ behavior: 'smooth', block: 'start' });
      }
    }
  }
}

const INSPIRE_STALL_MS = 45000;

async function consumeInspireStream(payload, onEvent, outerSignal = null) {
  const ctrl = new AbortController();
  let timedOut = false;
  let stallTimer = null;
  const resetStall = () => {
    clearTimeout(stallTimer);
    stallTimer = setTimeout(() => {
      timedOut = true;
      ctrl.abort();
    }, INSPIRE_STALL_MS);
  };
  const onOuterAbort = () => ctrl.abort();
  if (outerSignal) {
    if (outerSignal.aborted) ctrl.abort();
    else outerSignal.addEventListener('abort', onOuterAbort, { once: true });
  }
  resetStall();
  try {
    const res = await fetch('api/inspire', {
      method: 'POST',
      credentials: 'same-origin',
      cache: 'no-store',
      signal: ctrl.signal,
      headers: {
        'Content-Type': 'application/json',
        'Accept': 'application/x-ndjson'
      },
      body: JSON.stringify({ include_vo: Boolean(typeof includeVo !== 'undefined' && includeVo), ...payload })
    });
    resetStall();
    const ctype = (res.headers.get('Content-Type') || '').toLowerCase();
    if (!res.ok) {
      let errMsg = L('创意发散请求未成功，请稍后重试。', 'Creative exploration request failed. Please retry.');
      try {
        const data = await res.json();
        if (data?.error) errMsg = data.error;
      } catch {}
      throw new Error(errMsg);
    }
    if (!ctype.includes('ndjson') || !res.body) {
      return await res.json();
    }
    const reader = res.body.getReader();
    const dec = new TextDecoder();
    let buf = '';
    let finalData = null;
    while (true) {
      const { value, done } = await reader.read();
      resetStall();
      if (value) buf += dec.decode(value, { stream: !done });
      let nl;
      while ((nl = buf.indexOf('\n')) >= 0) {
        const line = buf.slice(0, nl).trim();
        buf = buf.slice(nl + 1);
        if (!line) continue;
        let ev;
        try { ev = JSON.parse(line); } catch { continue; }
        if (ev.type === 'error') throw new Error(ev.error || L('创意发散中断，请重试。', 'Creative stream interrupted. Please retry.'));
        if (ev.type === 'done') finalData = ev.data || ev;
        else if (onEvent) onEvent(ev);
      }
      if (done) break;
    }
    if (buf.trim()) {
      try {
        const ev = JSON.parse(buf.trim());
        if (ev.type === 'error') throw new Error(ev.error || L('创意发散中断，请重试。', 'Creative stream interrupted. Please retry.'));
        if (ev.type === 'done') finalData = ev.data || ev;
      } catch {}
    }
    if (!finalData) throw new Error(L('创意流式输出未完整结束，请重试。', 'Creative stream ended unexpectedly. Please retry.'));
    return finalData;
  } catch (e) {
    if (timedOut) {
      throw new Error(L('流式响应超时，已自动中断，请重试。', 'Stream timed out. Please retry.'));
    }
    throw e;
  } finally {
    clearTimeout(stallTimer);
    if (outerSignal) outerSignal.removeEventListener('abort', onOuterAbort);
  }
}

function stopAllStreams() {
  for (const task of streamTasks.values()) {
    task.stoppedByUser = true;
    try { task.ctrl?.abort(); } catch {}
  }
}

const _bibleAutoTasks = new Map();
function autoExtractTopicBible(topic, force = false) {
  if (!topic || (!force && topic.bible)) return Promise.resolve(topic?.bible || null);
  const brief = (topic.brief || '').trim();
  const style = (topic.styleAnchor || '').trim();
  const refIds = (topic.refs || []).map(r => r.id).filter(Boolean).slice(0, 4);
  if (!brief && !style && !refIds.length) return Promise.resolve(null);
  if (_bibleAutoTasks.has(topic.id)) return _bibleAutoTasks.get(topic.id);
  const task = api('storyboard/bible', { brief, style, refs: refIds, lang }).then(res => {
    if (res?.bible && typeof res.bible === 'object') {
      topic.bible = res.bible;
      if (!topic.styleAnchor && res.style_anchor) {
        topic.styleAnchor = res.style_anchor;
        if ($('styleAnchorInput') && document.activeElement !== $('styleAnchorInput')) {
          $('styleAnchorInput').value = topic.styleAnchor;
        }
      }
      changed();
      if (typeof paintBibleChip === 'function') paintBibleChip(topic);
      return topic.bible;
    }
    return null;
  }).catch(() => null).finally(() => { _bibleAutoTasks.delete(topic.id); });
  _bibleAutoTasks.set(topic.id, task);
  return task;
}

function directionLineage(topic, dir) {
  const map = new Map((topic?.directions || []).map(x => [x.id, x]));
  const chain = [];
  let cur = dir;
  let guard = 0;
  while (cur && guard++ < 6) {
    if (cur.title) chain.unshift(cur.title);
    cur = cur.parentId ? map.get(cur.parentId) : null;
  }
  return chain;
}

async function exploreDirections(parentDir = null, steerText = '', branchLens = 'auto') {
  const cleanSteer = String(steerText || '').trim();
  if (parentDir && branchLens === 'auto' && /拆镜|分镜|镜头表|shot\s*list|storyboard|完整片子/i.test(cleanSteer)) {
    if (typeof openStoryboardDrawer === 'function') {
      openStoryboardDrawer(parentDir, { steer: cleanSteer, forceReplan: true });
      return;
    }
  }
  const taskKey = parentDir ? parentDir.id : 'root';
  if (streamTasks.has(taskKey)) return;
  if (studioMode !== 'pitch') setStudioMode('pitch');
  const topic = currentTopic();
  const typedBrief = $('prompt').value.trim();
  const brief = typedBrief || (topic.brief || '').trim();
  const refIds = (topic.refs || []).map(r => r.id).slice(0, 4);
  if (!brief && !parentDir && !refIds.length) {
    showFormMsg(L('先输入客户需求、主题或上传参考图。', 'Enter a brief, topic, or upload a reference image first.'), 3500);
    $('prompt').focus();
    return;
  }
  const clearedTyped = Boolean(!parentDir && typedBrief);
  if (clearedTyped) {
    topic.brief = typedBrief;
    topic.pitchDraft = '';
    $('prompt').value = '';
    syncComposerMeta();
  }

  const busyKey = parentDir ? 'branch:' + parentDir.id : 'root';
  busyDirActions.add(busyKey);
  const task = {
    key: taskKey,
    parentId: parentDir ? parentDir.id : '',
    status: parentDir
      ? L(`正在沿「${parentDir.title.slice(0, 14)}」深挖细分方向…`, `Branching deeper from "${parentDir.title.slice(0, 20)}"…`)
      : L('正在分析需求并构思破局切口…', 'Analyzing brief and crafting fresh angles…'),
    startedAt: Date.now(),
    partial: null,
    fastPreview: null,
    thought: '',
    thoughtShownLen: 0,
    thoughtOpen: true,
    thoughtManual: false,
    scrolled: false,
    ctrl: new AbortController(),
    stoppedByUser: false
  };
  streamTasks.set(taskKey, task);
  if (!streamTickTimer) streamTickTimer = setInterval(updateStreamBar, 1000);

  const mainBtn = $('exploreBtn');
  const moreBtn = $('exploreMoreBtn');
  if (!parentDir) {
    if (mainBtn) {
      mainBtn.disabled = true;
      mainBtn.dataset.busy = '1';
      mainBtn.textContent = L('流式发散中…', 'Exploring…');
    }
    if (moreBtn) {
      moreBtn.disabled = true;
      moreBtn.classList.add('isSpin');
    }
  } else {
    renderExploreStage();
  }
  renderStreamingPreview();

  try {
    const branchRefs = [...refIds];
    if (parentDir && branchRefs.length < 4) {
      const parentImg = [...(parentDir.imageJobs || [])].reverse()
        .map(x => findJobById(x.id))
        .find(j => j && j.state === 'done' && j.media_ready);
      if (parentImg) {
        const tok = parentImg.watch_token || jobToken(parentImg.id);
        try {
          const refRes = await api('refs/from-job', { job_id: parentImg.id, ...(tok ? { watch_token: tok } : {}) });
          if (refRes?.id && !branchRefs.includes(refRes.id)) branchRefs.push(refRes.id);
        } catch {}
      }
    }
    const existingTitles = (topic.directions || []).map(d => d.title).filter(Boolean).slice(-24);
    const payload = {
      brief,
      lang,
      aspect: imageAspect,
      style: ($('styleAnchorInput')?.value || topic.styleAnchor || '').trim(),
      refs: branchRefs.slice(0, 4),
      existing_titles: existingTitles,
      ...(topic.bible ? { bible: topic.bible } : {}),
      ...(parentDir && branchLens && branchLens !== 'auto' ? { branch_lens: branchLens } : {}),
      ...(parentDir ? { lineage: directionLineage(topic, parentDir) } : {}),
      ...(cleanSteer ? { steer: cleanSteer } : {}),
      ...(parentDir ? {
        parent_angle: {
          title: parentDir.title,
          why_unexpected: parentDir.why_unexpected,
          visual_metaphor: parentDir.visual_metaphor,
          hook_line: parentDir.hook_line
        }
      } : {})
    };
    const res = await consumeInspireStream(payload, ev => {
      if (!streamTasks.has(taskKey)) return;
      if (ev.type === 'status' && ev.message) {
        task.status = cleanUserStatus(ev.message) || task.status;
        updateStreamBar();
      } else if (ev.type === 'fast_preview' && ev.data) {
        if (!task.partial) {
          task.fastPreview = ev.data;
          if (!task.thought) {
            task.status = L('初判诊断已出，导演正在深度推演破局方向…', 'Initial diagnosis ready, director crafting deep angles…');
          }
          renderStreamingPreview();
        }
      } else if (ev.type === 'thought') {
        if (ev.reset) {
          task.thought = '';
          task.thoughtShownLen = 0;
        }
        if (ev.delta) {
          task.thought = formatThoughtText(task.thought + String(ev.delta)).slice(-8000);
          if (task.thoughtShownLen > task.thought.length) task.thoughtShownLen = task.thought.length;
          if (!task.partial && !task.thoughtManual) task.thoughtOpen = true;
          startThoughtPump();
        }
        updateStreamBar();
      } else if (ev.type === 'partial' && ev.data) {
        if (!task.partial && task.thought) {
          task.thoughtShownLen = task.thought.length;
          if (!task.thoughtManual) task.thoughtOpen = false;
        }
        task.partial = ev.data;
        const n = Array.isArray(ev.data.directions) ? ev.data.directions.length : 0;
        if (n > 0) {
          task.status = parentDir
            ? L(`正在流式生成「${parentDir.title.slice(0, 10)}」第 ${n} 个子方向…`, `Streaming branch #${n} for "${parentDir.title.slice(0, 16)}"…`)
            : L(`已锁定破局切口，正在流式输出第 ${n} 个创意方向…`, `Streaming creative angle #${n}…`);
        } else if (ev.data.diagnosis) {
          task.status = L('已产出避坑诊断与视觉基调，即将生成方向卡片…', 'Diagnosis and visual tone ready, generating angle cards…');
        }
        renderStreamingPreview();
      }
    }, task.ctrl.signal);
    if (!parentDir) {
      if (res.topic_title && !topic.title) topic.title = res.topic_title;
      else if (res.topic_title && !topic.directions.length) topic.title = res.topic_title;
      if (res.diagnosis) topic.diagnosis = res.diagnosis;
      if (res.style_anchor && !topic.styleAnchor) {
        topic.styleAnchor = res.style_anchor;
        if ($('styleAnchorInput')) $('styleAnchorInput').value = res.style_anchor;
      }
    }
    const created = (res.directions || []).map(item => newDirection({
      ...item,
      parentId: parentDir ? parentDir.id : ''
    }));
    if (!created.length) throw new Error(L('未能产出新的创意方向，请再试一次。', 'No new angles returned. Please try again.'));
    topic.directions.push(...created);
    if (parentDir) {
      openSteerDirs.delete(parentDir.id);
      steerDrafts.delete(parentDir.id);
    }
    streamTasks.delete(taskKey);
    changed();
    renderExploreStage();
    renderTopicTray();
    for (const d of created) {
      if (!d.image_prompt || !d.video_prompt) ensureDirectionPrompts(d, topic);
    }
    if (!parentDir && !topic.bible) autoExtractTopicBible(topic);
    showFormMsg(
      parentDir
        ? L(`已延展 ${created.length} 个子方向。`, `Expanded ${created.length} sub-angles.`)
        : L(`已生成 ${created.length} 个创意方向。`, `Generated ${created.length} creative angles.`),
      3500
    );
    if (parentDir) {
      const branchEl = document.querySelector(`[data-branch-of="${parentDir.id}"]`);
      if (branchEl) branchEl.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    } else {
      $('exploreStage').scrollIntoView({ behavior: 'smooth', block: 'start' });
    }
  } catch (e) {
    streamTasks.delete(taskKey);
    if (clearedTyped && !$('prompt').value.trim() && currentTopic().id === topic.id && studioMode === 'pitch') {
      $('prompt').value = typedBrief;
      topic.pitchDraft = typedBrief;
      syncComposerMeta();
    }
    if (task.stoppedByUser || e?.name === 'AbortError') {
      showFormMsg(
        clearedTyped
          ? L('已停止发散，原需求已保留在输入框。', 'Exploration stopped. Your brief is preserved.')
          : L('已停止发散。', 'Exploration stopped.'),
        3500
      );
    } else {
      showFormMsg(formatUserError(e, '创意发散失败，请重试。', 'Exploration failed. Please retry.'), 6000);
    }
  } finally {
    streamTasks.delete(taskKey);
    busyDirActions.delete(busyKey);
    if (!streamTasks.size) {
      clearInterval(streamTickTimer);
      streamTickTimer = null;
    }
    updateStreamBar();
    if (!streamTasks.has('root')) {
      if (mainBtn) {
        mainBtn.disabled = false;
        delete mainBtn.dataset.busy;
        setIconLabel(mainBtn, 'sparkles', L('发散方向', 'Explore'), 14);
      }
      if (moreBtn) {
        moreBtn.disabled = false;
        moreBtn.classList.remove('isSpin');
      }
    }
    renderExploreStage();
  }
}

async function batchGenerateImages() {
  const topic = currentTopic();
  const dirs = topic.directions || [];
  if (!dirs.length) return;
  const starred = dirs.filter(d => d.starred);
  const pool = starred.length ? starred : dirs.filter(d => !d.parentId);
  const targets = (pool.length ? pool : dirs).filter(d => {
    if (busyDirActions.has('img:' + d.id)) return false;
    return !(d.imageJobs || []).some(ref => {
      const j = findJobById(ref.id);
      return j && (j.state === 'done' || isActiveState(j.state));
    });
  }).slice(0, 6);
  if (!targets.length) {
    showFormMsg(L('当前方向都已有概念图或在生成中。', 'All selected angles already have concept frames or are rendering.'), 3000);
    return;
  }
  const btn = $('batchImagesBtn');
  if (btn) { btn.disabled = true; btn.textContent = L(`并行提交 (${targets.length})…`, `Submitting (${targets.length})…`); }
  try {
    await Promise.all(targets.map(d => generateDirectionImage(d)));
    showFormMsg(L(`已并行提交 ${targets.length} 张概念图，正在同时生成。`, `Submitted ${targets.length} concept frames, rendering in parallel.`), 4500);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = L('批量出图', 'Batch Images'); }
  }
}

function syncDirectionPromptInputs(dir) {
  const card = document.querySelector(`.angleCard[data-dir-id="${dir.id}"]`);
  if (card) {
    const imgEl = card.querySelector('[data-prompt-field="image"]');
    const vidEl = card.querySelector('[data-prompt-field="video"]');
    const imgCp = card.querySelector('[data-copy-field="image"]');
    const vidCp = card.querySelector('[data-copy-field="video"]');
    const hookEl = card.querySelector('.angleHook');
    if (imgEl && dir.image_prompt) {
      imgEl.textContent = dir.image_prompt;
      imgEl.classList.remove('isPending');
      if (imgCp) imgCp.hidden = false;
    }
    if (vidEl && dir.video_prompt) {
      vidEl.textContent = dir.video_prompt;
      vidEl.classList.remove('isPending');
      if (vidCp) vidCp.hidden = false;
    }
    if (hookEl && dir.hook_line) {
      hookEl.textContent = L(`“${dir.hook_line}”`, `"${dir.hook_line}"`);
      hookEl.hidden = false;
    }
  }
  if (typeof renderContactSheet === 'function' && typeof exploreView !== 'undefined' && exploreView === 'sheet') {
    lastSheetSig = '';
    renderContactSheet(true);
  }
}

function ensureDirectionPrompts(dir, topic = currentTopic()) {
  if (!dir || (dir.image_prompt && dir.video_prompt)) return Promise.resolve(dir);
  if (promptEnrichTasks.has(dir.id)) return promptEnrichTasks.get(dir.id);
  const p = (async () => {
    try {
      const res = await api('inspire/prompts', {
        brief: topic?.brief || '',
        style_anchor: ($('styleAnchorInput')?.value || topic?.styleAnchor || '').trim(),
        ...(topic?.bible ? { bible: topic.bible } : {}),
        lang, include_vo: Boolean(topic?.includeVo ?? (typeof includeVo !== 'undefined' && includeVo)),
        aspect: imageAspect,
        refs: (topic?.refs || []).map(r => r.id).filter(Boolean).slice(0, 4),
        direction: {
          tag: dir.tag,
          title: dir.title,
          why_unexpected: dir.why_unexpected,
          visual_metaphor: dir.visual_metaphor,
          hook_line: dir.hook_line,
          recommended_seconds: dir.recommended_seconds
        }
      });
      let updated = false;
      if (!dir.image_prompt && res?.image_prompt) { dir.image_prompt = String(res.image_prompt).trim().slice(0, 3000); updated = true; }
      if (!dir.video_prompt && res?.video_prompt) { dir.video_prompt = String(res.video_prompt).trim().slice(0, 3000); updated = true; }
      if (updated) {
        syncDirectionPromptInputs(dir);
        changed();
      }
    } catch {} finally {
      promptEnrichTasks.delete(dir.id);
    }
    return dir;
  })();
  promptEnrichTasks.set(dir.id, p);
  return p;
}

function latestSafetyFailedJob(dir, kind) {
  if (!dir || typeof classifySafetyBlock !== 'function') return null;
  const list = kind === 'image' ? (dir.imageJobs || []) : (dir.videoJobs || []);
  for (let i = list.length - 1; i >= 0; i--) {
    const j = findJobById(list[i].id);
    if (!j) continue;
    return (j.state === 'failed' && classifySafetyBlock(j.message)) ? j : null;
  }
  return null;
}

async function generateDirectionImage(dir, opts = {}) {
  const key = 'img:' + dir.id;
  if (busyDirActions.has(key)) return null;
  if (!opts.fromSafeRewrite) {
    const sf = latestSafetyFailedJob(dir, 'image');
    if (sf) return safeRewriteAndRetry(dir, sf);
  }
  const topic = currentTopic();
  const skipRefs = Boolean(opts && opts.skipRefs);
  busyDirActions.add(key);
  patchExploreMediaOnly();
  renderExploreStage(true);
  try {
    if (!dir.image_prompt) await ensureDirectionPrompts(dir, topic);
    const basePrompt = (dir.image_prompt || dir.visual_metaphor || dir.title || '').trim();
    if (!basePrompt) {
      showFormMsg(L('这个方向缺少画面描述。', 'This angle is missing an image prompt.'), 3500);
      return null;
    }
    const refIds = skipRefs ? [] : (topic.refs || []).map(r => r.id).slice(0, 4);
    const idLock = refIds.length
      ? L(
          '参考图人物与主体高度一致锁定：严格保持参考图中人物的真实五官、脸型、年龄、发型与核心服饰细节，绝不换脸、改龄或替换主体。',
          'Strict subject & character consistency: faithfully preserve the exact face, age, hair, outfit, and core identity from the reference image(s). '
        )
      : '';
    let fullPrompt = combineWithStyle(topic.styleAnchor, idLock + basePrompt).slice(0, 8000);
    if (topic.bible && !opts.fromSafeRewrite) {
      try {
        const comp = await api('storyboard/compile', {
          kind: 'image', engine: imageEngine, lang, has_refs: refIds.length > 0, bible: topic.bible,
          shot: { keyframe_prompt: basePrompt, visual_metaphor: dir.visual_metaphor }
        });
        if (comp?.prompt) fullPrompt = String(comp.prompt).slice(0, 8000);
      } catch {}
    }
    const aspect = imageAspect !== 'auto'
      ? imageAspect
      : (inferAspectFromStyle(topic.styleAnchor + ' ' + basePrompt) || 'auto');
    let r;
    let droppedExpiredRefs = false;
    try {
      r = await api('create', {
        prompt: fullPrompt,
        kind: 'image',
        direct: true,
        engine: imageEngine,
        aspect,
        seconds: 0,
        ...(dir.slug ? { slug: dir.slug } : {}),
        ...(refIds.length ? { refs: refIds } : {}),
        request_id: crypto.randomUUID()
      });
    } catch (err) {
      if (refIds.length && String(err?.message || '').includes('参考图无效或已过期')) {
        droppedExpiredRefs = true;
        r = await api('create', {
          prompt: fullPrompt,
          kind: 'image',
          direct: true,
          engine: imageEngine,
          aspect,
          seconds: 0,
          ...(dir.slug ? { slug: dir.slug } : {}),
          request_id: crypto.randomUUID()
        });
      } else {
        throw err;
      }
    }
    rememberJobs([r.job]);
    dir.imageJobs.push({ id: r.job.id, token: r.job.watch_token || '' });
    if (opts.fromSafeRewrite && dir.lastSafetyNote?.kind === 'image') dir.lastSafetyNote.jobId = r.job.id;
    changed();
    setWorkKind('image', true);
    showFormMsg(
      droppedExpiredRefs
        ? L(`原参考图已超过有效期，已按文字描述为「${dir.title}」提交概念图生成。`, `Expired reference dropped. Submitted concept image for "${dir.title}" from text.`)
        : L(`已为「${dir.title}」提交概念图，生成后将直接展示在方向卡片中。`, `Submitted concept frame for "${dir.title}". It will appear on the card when ready.`),
      5000
    );
    watchJob(r.job);
    await refresh();
    return r.job;
  } catch (e) {
    showFormMsg(formatUserError(e, '概念图提交失败，请重试。', 'Could not start image generation. Please retry.'), 5500);
    return null;
  } finally {
    busyDirActions.delete(key);
    renderExploreStage(true);
  }
}

function attachHookLine(promptText, hookLine) {
  const base = String(promptText || '').trim();
  const hook = String(hookLine || '').trim().replace(/^[“"「『]+|[”"」』]+$/g, '').trim();
  if (!hook) return base;
  const norm = s => s.toLowerCase().replace(/[\s“”"‘’'「」『』，。！？,.!?:：;；—\-…]/g, '');
  if (norm(base).includes(norm(hook))) return base;
  const cue = L(
    `开场旁白/台词（原声自然念出，语气契合画面情绪，画面不叠加文字字幕）：“${hook}”`,
    `Opening spoken voiceover (delivered naturally in matching tone, no on-screen captions): "${hook}"`
  );
  return base ? `${base}\n${cue}` : cue;
}

async function generateDirectionVideo(dir, specificImgJob = null, opts = {}) {
  const key = 'vid:' + dir.id;
  if (busyDirActions.has(key)) return null;
  if (!opts.fromSafeRewrite) {
    const sf = latestSafetyFailedJob(dir, 'video');
    if (sf) return safeRewriteAndRetry(dir, sf);
  }
  const topic = currentTopic();
  const skipFrame = Boolean(opts && opts.skipFrame);
  busyDirActions.add(key);
  renderExploreStage(true);
  try {
    if (!dir.video_prompt) await ensureDirectionPrompts(dir, topic);
    const basePrompt = (dir.video_prompt || dir.visual_metaphor || dir.title || '').trim();
    if (!basePrompt) {
      showFormMsg(L('这个方向缺少动态画面描述。', 'This angle is missing a video prompt.'), 3500);
      return;
    }
    const sec = dir.recommended_seconds === 10 ? 10 : 15;
    const maxRefN = flowInfo?.online ? 6 : 6;
    const topicRefIds = skipFrame ? [] : (topic.refs || []).map(r => r.id).filter(Boolean).slice(0, maxRefN);
    let frameId = '';
    const candidateImg = skipFrame ? null : (specificImgJob || (() => {
      for (const ref of [...(dir.imageJobs || [])].reverse()) {
        const j = findJobById(ref.id);
        if (j && j.state === 'done' && j.media_ready) return j;
      }
      return null;
    })());

    if (candidateImg && videoEngine !== 'h3') {
      const tok = candidateImg.watch_token || jobToken(candidateImg.id);
      try {
        const refRes = await api('refs/from-job', { job_id: candidateImg.id, ...(tok ? { watch_token: tok } : {}) });
        frameId = refRes.id;
      } catch {
        frameId = '';
      }
    }

    const useCombinedRefs = Boolean(frameId && topicRefIds.length > 0 && videoEngine !== 'h3');
    const useTopicRefs = !frameId && videoEngine !== 'h3' && topicRefIds.length > 0;
    const idLock = useCombinedRefs
      ? L(
          '参考图1为真实人物/主体原图，请极高还原其中人物的五官、神态、年龄、发型与核心服饰，其余参考图作构图与光影参考；全片严禁换脸、改龄或变装。',
          'Reference image 1 is the real subject/character photo: strictly preserve the exact face, age, hair, and outfit; use the remaining reference for framing and lighting. '
        )
      : (frameId || useTopicRefs)
        ? L(
            '人物与主体高度一致：严格锁定并还原参考图/首帧图中的同一人物真实面容、五官轮廓、年龄、发型与穿着细节，全片禁止换脸、改龄或变装。',
            'Strict character consistency: faithfully preserve the exact face, age, hair, and outfit from the reference/first-frame image throughout. '
          )
        : '';
    const withVoice = attachHookLine(idLock + basePrompt, dir.hook_line);
    let fullPrompt = combineWithStyle(topic.styleAnchor, withVoice).slice(0, 8000);
    let compiledH3 = '';
    if (topic.bible && !opts.fromSafeRewrite) {
      try {
        const compMode = useCombinedRefs ? 'ref_multi' : (frameId ? 'first_frame' : (useTopicRefs ? 'ref_multi' : 't2v'));
        const comp = await api('storyboard/compile', {
          kind: 'video', engine: videoEngine, mode: compMode, lang, bible: topic.bible,
          shot: { motion_prompt: basePrompt, hook_line: dir.hook_line, seconds: sec, gen_mode: compMode }
        });
        if (comp?.prompt) fullPrompt = String(comp.prompt).slice(0, 8000);
        if (comp?.h3_prompt) compiledH3 = String(comp.h3_prompt).slice(0, 8000);
      } catch {}
    }
    const vidAspect = (imageAspect === 'landscape' || imageAspect === 'portrait')
      ? imageAspect
      : (() => {
          const inf = inferAspectFromStyle(topic.styleAnchor + ' ' + basePrompt);
          return (inf === 'portrait' || inf === 'landscape') ? inf : 'auto';
        })();
    const makePayload = (mode) => ({
      prompt: fullPrompt,
      kind: 'video',
      engine: videoEngine,
      aspect: vidAspect,
      quality: videoQuality,
      precision: modelMode,
      seconds: sec,
      ...(dir.slug ? { slug: dir.slug } : {}),
      shots: [{
        seconds: sec,
        prompt: fullPrompt,
        ...(compiledH3 ? { h3_prompt: compiledH3 } : {}),
        ...(mode === 'combined'
          ? { refs: [...topicRefIds.slice(0, 5), frameId] }
          : mode === 'frame' && frameId
            ? { frame: frameId }
            : mode === 'refs' && topicRefIds.length
              ? { refs: topicRefIds }
              : {})
      }],
      request_id: crypto.randomUUID()
    });

    let r;
    let droppedExpiredRefs = false;
    const initMode = useCombinedRefs ? 'combined' : (frameId ? 'frame' : (useTopicRefs ? 'refs' : 'none'));
    try {
      r = await api('create', makePayload(initMode));
    } catch (err) {
      if ((initMode === 'combined' || initMode === 'refs') && String(err?.message || '').includes('参考图无效或已过期')) {
        droppedExpiredRefs = true;
        r = await api('create', makePayload(frameId ? 'frame' : 'none'));
      } else {
        throw err;
      }
    }
    rememberJobs([r.job]);
    dir.videoJobs.push({ id: r.job.id, token: r.job.watch_token || '' });
    if (opts.fromSafeRewrite && dir.lastSafetyNote?.kind === 'video') dir.lastSafetyNote.jobId = r.job.id;
    changed();
    setWorkKind('video', true);
    showFormMsg(
      skipFrame
        ? L(`已使用安全改写脚本为「${dir.title}」提交 ${sec} 秒动态样片。`, `Submitted ${sec}s reel with safe-rewritten script for "${dir.title}".`)
        : useCombinedRefs && !droppedExpiredRefs
          ? L(`已锁定人物参考图与概念帧，为「${dir.title}」提交 ${sec} 秒高一致样片！`, `Submitted ${sec}s reel locking reference subject + concept frame for "${dir.title}".`)
          : frameId
            ? L(`已基于概念帧为「${dir.title}」提交 ${sec} 秒动态样片！`, `Submitted ${sec}s concept reel from frame for "${dir.title}".`)
            : useTopicRefs && !droppedExpiredRefs
              ? L(`已结合人物参考图为「${dir.title}」提交 ${sec} 秒动态样片！`, `Submitted ${sec}s concept reel using character reference for "${dir.title}".`)
              : droppedExpiredRefs
                ? L(`原参考图已超过有效期，已按文字描述为「${dir.title}」提交 ${sec} 秒动态样片。`, `Expired reference dropped. Submitted ${sec}s concept reel for "${dir.title}" from text.`)
                : L(`已为「${dir.title}」提交 ${sec} 秒动态样片！`, `Submitted ${sec}s concept reel for "${dir.title}".`),
      5000
    );
    watchJob(r.job);
    await refresh();
    return r.job;
  } catch (e) {
    showFormMsg(formatUserError(e, '动态样片提交失败，请重试。', 'Could not start video generation. Please retry.'), 5500);
    return null;
  } finally {
    busyDirActions.delete(key);
    renderExploreStage(true);
  }
}

async function safeRewriteAndRetry(dir, failedJob) {
  if (!dir || !failedJob) return;
  const key = 'safe:' + dir.id;
  if (busyDirActions.has(key)) return;
  const isImg = jobKind(failedJob) === 'image';
  const kind = isImg ? 'image' : 'video';
  const topic = currentTopic();
  const blockKind = typeof classifySafetyBlock === 'function' ? classifySafetyBlock(failedJob.message) : 'output';
  const hadFrame = Boolean(failedJob.frame || failedJob.shots?.some(sh => sh && sh.frame));
  const hadRefs = Boolean(failedJob.refs || failedJob.shots?.some(sh => sh && sh.refs && sh.refs.length) || (topic.refs || []).length);
  const curPrompt = isImg ? (dir.image_prompt || dir.visual_metaphor || dir.title) : (dir.video_prompt || dir.visual_metaphor || dir.title);
  const prevAttempts = (dir.safetyHistory || []).filter(h => h.kind === kind).slice(-4);
  const attempt = prevAttempts.length + 1;
  busyDirActions.add(key);
  renderExploreStage(true);
  showFloatToast(L(`第 ${attempt} 次安全反思：正在分析触发原因并改写提示词…`, `Safety reflection #${attempt}: analyzing cause and rewriting prompt…`), 4200);
  try {
    const res = await api('inspire/safe-rewrite', {
      kind,
      title: dir.title || '',
      prompt: curPrompt,
      hook_line: dir.hook_line || '',
      reason: failedJob.message || '',
      block_kind: blockKind,
      attempt,
      previous_attempts: prevAttempts,
      has_frame: hadFrame,
      has_refs: hadRefs,
      lang,
      recommended_seconds: dir.recommended_seconds === 10 ? 10 : 15
    });
    if (res?.prompt) {
      if (isImg) dir.image_prompt = String(res.prompt).trim().slice(0, 3000);
      else dir.video_prompt = String(res.prompt).trim().slice(0, 3000);
    }
    if (typeof res?.hook_line === 'string' && dir.hook_line) {
      dir.hook_line = res.hook_line.trim().slice(0, 400);
    }
    const diagnosis = String(res?.diagnosis || '').trim();
    const summary = String(res?.summary || '').trim();
    const dropMedia = Boolean(
      res?.drop_media ||
      (!isImg && blockKind === 'output' && (hadFrame || attempt >= 2)) ||
      (isImg && blockKind === 'output' && attempt >= 2 && hadRefs)
    );
    dir.safetyHistory = [...(dir.safetyHistory || []), { kind, prompt: curPrompt, reason: failedJob.message || '', diagnosis, summary, drop_media: dropMedia }].slice(-6);
    dir.lastSafetyNote = { kind, attempt, diagnosis, summary, dropMedia, jobId: '' };
    if (isImg) dir.imageJobs = (dir.imageJobs || []).filter(x => x.id !== failedJob.id);
    else dir.videoJobs = (dir.videoJobs || []).filter(x => x.id !== failedJob.id);
    syncDirectionPromptInputs(dir);
    changed();
    const reflectText = [diagnosis ? L(`反思：${diagnosis}`, `Cause: ${diagnosis}`) : '', summary ? L(`改写：${summary}`, `Fix: ${summary}`) : ''].filter(Boolean).join(' → ');
    const mediaTag = dropMedia ? L('（避开触发风控的参考帧）', ' (omitting flagged frame)') : '';
    showFloatToast(
      reflectText
        ? `${reflectText}${mediaTag}`
        : (dropMedia ? L('已改写提示词并避开触发风控的首帧图重拍', 'Prompt rewritten; retrying without flagged frame') : L('已改写提示词，正在重新提交', 'Prompt rewritten; resubmitting')),
      6200
    );
    busyDirActions.delete(key);
    if (isImg) await generateDirectionImage(dir, { fromSafeRewrite: true, skipRefs: dropMedia });
    else await generateDirectionVideo(dir, null, { fromSafeRewrite: true, skipFrame: dropMedia });
  } catch (e) {
    showFloatToast(formatUserError(e, '安全改写失败，请展开提示词手动修改后重试。', 'Safe rewrite failed. Edit prompts manually and retry.'), 5000);
  } finally {
    busyDirActions.delete(key);
    renderExploreStage(true);
  }
}
