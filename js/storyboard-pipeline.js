'use strict';

// Lazy-loaded Storyboard Streaming Planner & Overlapped Zero-Wait Auto-Pipeline (clean86)
let _sbSaveChain = Promise.resolve();

function _persistStoryboardQueued(mutator) {
  _sbSaveChain = _sbSaveChain.catch(() => {}).then(async () => {
    if (typeof mutator === 'function' && sbState.sb) mutator(sbState.sb);
    return await _persistStoryboard();
  });
  return _sbSaveChain;
}

async function _planStoryboardStream(payload, onEvent, signal) {
  const res = await fetch('api/storyboard/plan', {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json', 'Accept': 'application/x-ndjson' },
    body: JSON.stringify(payload),
    signal
  });
  const ctype = (res.headers.get('Content-Type') || '').toLowerCase();
  if (!res.ok) {
    let errObj = {};
    try { errObj = await res.json(); } catch {}
    const err = new Error(errObj.error || `HTTP ${res.status}`);
    err.status = res.status;
    throw err;
  }
  if (!ctype.includes('ndjson') || !res.body) {
    const data = await res.json();
    if (onEvent) onEvent({ type: 'done', storyboard: data.storyboard, jobs: data.jobs || [] });
    return data;
  }
  const reader = res.body.getReader();
  const dec = new TextDecoder();
  let buf = '';
  let finalData = null;
  while (true) {
    const { value, done } = await reader.read();
    if (value) buf += dec.decode(value, { stream: !done });
    let nl;
    while ((nl = buf.indexOf('\n')) >= 0) {
      const line = buf.slice(0, nl).trim();
      buf = buf.slice(nl + 1);
      if (!line) continue;
      let ev;
      try { ev = JSON.parse(line); } catch { continue; }
      if (ev.type === 'error') throw new Error(ev.error || 'AI 分镜拆解失败，请重试');
      if (ev.type === 'done') finalData = ev;
      if (onEvent) onEvent(ev);
    }
    if (done) break;
  }
  const tail = buf.trim();
  if (tail) {
    try {
      const ev = JSON.parse(tail);
      if (ev.type === 'error') throw new Error(ev.error || 'AI 分镜拆解失败，请重试');
      if (ev.type === 'done') finalData = ev;
      if (onEvent) onEvent(ev);
    } catch (e) {
      if (e instanceof Error && e.message && !e.message.includes('JSON')) throw e;
    }
  }
  return finalData;
}

function _isSettledJob(j) {
  return Boolean(j && !isActiveState(j.state) && (j.state !== 'done' || j.media_ready));
}

async function _pollOneJobFresh(jid) {
  if (!jid) return null;
  const cached = findJobById(jid);
  if (_isSettledJob(cached)) return cached;
  const tok = cached?.watch_token || jobToken(jid);
  try {
    const r = await api(`creation/${encodeURIComponent(jid)}${tok ? `?token=${encodeURIComponent(tok)}` : ''}`);
    if (r?.job) {
      _cacheOneJob(r.job);
      return r.job;
    }
  } catch {}
  return cached;
}

async function _pollJobsFreshBatch(jids) {
  const ordered = Array.isArray(jids) ? jids.filter(Boolean) : [];
  if (!ordered.length) return [];
  const byId = new Map();
  const need = [];
  for (const id of ordered) {
    if (byId.has(id)) continue;
    const cached = findJobById(id);
    if (_isSettledJob(cached)) {
      byId.set(id, cached);
    } else {
      byId.set(id, cached || null);
      need.push(id);
    }
  }
  if (need.length) {
    const missing = [];
    for (let i = 0; i < need.length; i += 32) {
      const chunk = need.slice(i, i + 32);
      try {
        const r = await api(`jobs?ids=${chunk.map(encodeURIComponent).join(',')}`);
        if (!r || !Array.isArray(r.jobs)) {
          missing.push(...chunk);
          continue;
        }
        const got = new Set();
        for (const job of r.jobs) {
          if (job?.id) {
            _cacheOneJob(job);
            byId.set(job.id, job);
            got.add(job.id);
          }
        }
        for (const id of chunk) {
          if (!got.has(id)) missing.push(id);
        }
      } catch {
        missing.push(...chunk);
      }
    }
    if (missing.length) {
      const fallbacks = await Promise.all(missing.map(_pollOneJobFresh));
      missing.forEach((id, idx) => {
        if (fallbacks[idx]) byId.set(id, fallbacks[idx]);
      });
    }
  }
  return ordered.map(id => byId.get(id) || null);
}

async function _bindStoryboardFramesBatch(dir, valid) {
  if (!valid.length) return null;
  const sb = sbState.sb;
  const shots = sb?.shots || [];
  const idxMap = new Map(shots.map((s, idx) => [s.id, idx]));
  if (sb?.id) {
    const items = [];
    let allMapped = true;
    for (const item of valid) {
      const shotIdx = idxMap.get(item.shot_id);
      if (shotIdx === undefined) { allMapped = false; break; }
      items.push({
        shot_idx: shotIdx,
        shot_id: item.shot_id,
        slot: item.role,
        role: item.role,
        job_id: item.job.id,
        ref_id: item.ref_id || '',
        input_hash: item.input_hash || '',
        compiled_prompt: item.prompt || ''
      });
    }
    if (allMapped && items.length) {
      try {
        const batchRes = await api('storyboard/frames', {
          sb_id: sb.id,
          direction_id: dir.id,
          items
        });
        if (batchRes?.storyboard && sbState.dir?.id === dir.id) {
          _ingestSbJobs(batchRes);
          sbState.sb = batchRes.storyboard;
          return batchRes.storyboard;
        }
        const fresh = await api(`storyboard/${encodeURIComponent(dir.id)}`);
        if (fresh?.storyboard && sbState.dir?.id === dir.id) {
          _ingestSbJobs(fresh);
          sbState.sb = fresh.storyboard;
          return fresh.storyboard;
        }
        return sbState.sb;
      } catch (e) {
        // 404/405/501 or contract mismatch gracefully degrades to per-frame endpoint
        if (e?.status && e.status !== 404 && e.status !== 405 && e.status !== 501 && e.status !== 400) {
          throw e;
        }
      }
    }
  }
  await Promise.all(valid.map(item => api('storyboard/frame', {
    direction_id: dir.id, shot_id: item.shot_id, role: item.role,
    job_id: item.job.id, input_hash: item.input_hash, compiled_prompt: item.prompt
  })));
  const fresh = await api(`storyboard/${encodeURIComponent(dir.id)}`);
  if (fresh?.storyboard && sbState.dir?.id === dir.id) {
    _ingestSbJobs(fresh);
    sbState.sb = fresh.storyboard;
    return fresh.storyboard;
  }
  return sbState.sb;
}

async function _submitKeyframesParallel(dir, tasks, opts = {}) {
  if (!tasks.length) return 0;
  const refs = _sbRefIds().slice(0, 4);
  const aspect = _sbAspect();
  const created = await Promise.all(tasks.map(async t => {
    const sh = (sbState.sb?.shots || []).find(s => s.id === t.shot_id);
    if (!sh) return null;
    const role = t.frame_role || 'first';
    const prompt = (t.prompt || (role === 'last' ? (sh.compiled_end_image_prompt || sh.end_keyframe_prompt) : (sh.compiled_image_prompt || sh.keyframe_prompt || sh.motion_prompt)) || '').trim();
    if (!prompt) return null;
    const r = await api('create', {
      prompt, kind: 'image', direct: true, engine: imageEngine, aspect, seconds: 0,
      slug: `${sh.id.toLowerCase()}-${role}`, ...(refs.length ? { refs } : {}), request_id: crypto.randomUUID()
    });
    return { shot_id: sh.id, role, job: r.job, input_hash: sh.input_hash || t.input_hash || '', prompt };
  }));
  const valid = created.filter(Boolean);
  if (valid.length) {
    const createdJobs = valid.map(v => v.job).filter(Boolean);
    if (createdJobs.length) {
      rememberJobs(createdJobs);
      if (typeof cacheJobs === 'function') cacheJobs(createdJobs);
      if (!opts.inPipeline && typeof watchJob === 'function') {
        watchJob(createdJobs[0], false, { skipIfBusy: true });
      }
    }
    await _bindStoryboardFramesBatch(dir, valid);
  }
  return valid.length;
}

async function _resolveShotRefsParallel(shot, dirId) {
  const af = _activeFrame(shot, 'first');
  const al = shot.gen_mode === 'first_last' ? _activeFrame(shot, 'last') : null;
  const [fRef, lRef] = await Promise.all([
    _resolveFrameRef(af, dirId),
    al ? _resolveFrameRef(al, dirId) : Promise.resolve('')
  ]);
  return { fRef, lRef };
}

async function _launchShotVideoPipeline(dir, shot) {
  const { fRef, lRef } = await _resolveShotRefsParallel(shot, dir.id);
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
    prompt, kind: 'video', engine: videoEngine, aspect: _sbAspect(),
    quality: videoQuality, precision: modelMode, seconds: sec,
    slug: shot.id.toLowerCase(), shots: [shotObj], request_id: crypto.randomUUID()
  });
  _cacheOneJob(r.job);
  if (typeof _saveShotVideoBinding === 'function') {
    await _saveShotVideoBinding(dir, shot, r.job);
  } else {
    await _persistStoryboardQueued(sbObj => {
      const live = (sbObj?.shots || []).find(s => s.id === shot.id);
      if (live) {
        live.video_job_id = r.job.id;
        live.video_input_hash = live.input_hash || '';
      }
    });
  }
  return r.job;
}

async function _runAutoProduceSmart(stage) {
  const dir = sbState.dir;
  const sb = sbState.sb;
  if (!dir || !sb) return;
  if (stage === 'keyframes') {
    sbState.busyMsg = L('正在并发提交全部缺失/过期/失败关键帧…', 'Submitting missing/stale/failed keyframes in parallel…');
    _renderStoryboardDrawer(false);
    try {
      const plan = await api('storyboard/auto-produce', {
        direction_id: dir.id, stage: 'keyframes', aspect: _sbAspect(),
        engine: imageEngine, refs: _sbRefIds(), bible: currentTopic()?.bible || null, lang
      });
      const tasks = plan?.tasks || [];
      if (!tasks.length) {
        showFormMsg(L('全部关键帧已是最新锁定状态。', 'All keyframes are already fresh.'), 3000);
        return;
      }
      const n = await _submitKeyframesParallel(dir, tasks);
      const retried = Number(plan?.failed_count || 0);
      const tail = retried > 0 ? L(`（含 ${retried} 张失败补绘）`, ` (incl. ${retried} retried)`) : '';
      showFormMsg(L(`已并发提交 ${n} 张关键帧静帧${tail}。`, `Submitted ${n} keyframes in parallel${tail}.`), 4200);
      refresh(false);
    } catch (e) {
      showFormMsg(formatUserError(e, '批量静帧提交失败，请重试。', 'Keyframe batch failed.'), 5000);
    } finally {
      sbState.busyMsg = '';
      _renderStoryboardDrawer(true);
    }
    return;
  }

  if (typeof requestFilm === 'function') await requestFilm(dir, sb);
}
