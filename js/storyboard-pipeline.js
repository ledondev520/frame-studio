'use strict';

// Lazy-loaded Storyboard Streaming Planner & Overlapped Zero-Wait Auto-Pipeline (clean80)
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

async function _submitKeyframesParallel(dir, tasks) {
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
    _cacheOneJob(r.job);
    watchJob(r.job);
    return { shot_id: sh.id, role, job: r.job, input_hash: sh.input_hash || t.input_hash || '', prompt };
  }));
  const valid = created.filter(Boolean);
  await Promise.all(valid.map(item => api('storyboard/frame', {
    direction_id: dir.id, shot_id: item.shot_id, role: item.role,
    job_id: item.job.id, input_hash: item.input_hash, compiled_prompt: item.prompt
  })));
  const fresh = await api(`storyboard/${encodeURIComponent(dir.id)}`);
  if (fresh?.storyboard && sbState.dir?.id === dir.id) {
    _ingestSbJobs(fresh);
    sbState.sb = fresh.storyboard;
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
  watchJob(r.job);
  await _persistStoryboardQueued(sbObj => {
    const live = (sbObj?.shots || []).find(s => s.id === shot.id);
    if (live) {
      live.video_job_id = r.job.id;
      live.video_input_hash = live.input_hash || '';
    }
  });
  return r.job;
}

function _stopSmartPipeline() {
  if (sbState.pipe && sbState.pipe.active) {
    sbState.pipe.stop = true;
    sbState.pipe.active = false;
    sbState.busyMsg = '';
    showFormMsg(L('已停止自动流水线（已提交的渲染任务将继续在后台完成）。', 'Auto-pipeline stopped (submitted jobs continue).'), 3800);
    _renderStoryboardDrawer();
  }
}

async function _runAutoProduceSmart(stage) {
  const dir = sbState.dir;
  const sb = sbState.sb;
  if (!dir || !sb) return;
  if (stage === 'keyframes') {
    sbState.busyMsg = L('正在并发提交全部缺失/过期/失败关键帧…', 'Submitting missing/stale/failed keyframes in parallel…');
    _renderStoryboardDrawer();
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
      await refresh();
    } catch (e) {
      showFormMsg(formatUserError(e, '批量静帧提交失败，请重试。', 'Keyframe batch failed.'), 5000);
    } finally {
      sbState.busyMsg = '';
      _renderStoryboardDrawer();
    }
    return;
  }

  // Overlapped Zero-Wait Pipeline for stage === 'videos':
  // 1) Parallel keyframes for any missing/stale/failed frames
  // 2) Instant per-shot video launch as each shot's frame(s) finish (first_last prioritized for Flow's 2 slots; rest overflow to API!)
  // 3) Auto lossless stitch once all shots finish
  if (sbState.pipe?.active) {
    _stopSmartPipeline();
    return;
  }
  const pipe = { id: crypto.randomUUID(), dirId: dir.id, active: true, stop: false };
  sbState.pipe = pipe;
  const setStatus = msg => {
    if (sbState.pipe === pipe && sbState.dir?.id === dir.id) {
      sbState.busyMsg = msg;
      _renderStoryboardDrawer();
    }
  };
  try {
    setStatus(L('流水线启动：检查静帧并并发补齐缺失画面…', 'Pipeline starting: checking & launching missing keyframes…'));
    const kfPlan = await api('storyboard/auto-produce', {
      direction_id: dir.id, stage: 'keyframes', aspect: _sbAspect(),
      engine: imageEngine, refs: _sbRefIds(), bible: currentTopic()?.bible || null, lang
    });
    if (kfPlan?.tasks?.length) {
      await _submitKeyframesParallel(dir, kfPlan.tasks);
    }
    if (pipe.stop) return;

    // Determine which shots still need video generation (auto-retrying failed/cancelled/stale shots)
    const vPlanInit = await api('storyboard/auto-produce', {
      direction_id: dir.id, stage: 'videos', aspect: _sbAspect(),
      engine: videoEngine, refs: _sbRefIds(), bible: currentTopic()?.bible || null, lang
    });
    const needVideo = new Set((vPlanInit?.tasks || []).map(t => t.shot_id));
    const shotsNow = () => (sbState.sb?.shots || []);
    const totalShots = shotsNow().length;
    const failedShots = new Set();
    let nonBridgeGraceStart = 0;
    let lastBanner = '';

    while (!pipe.stop && needVideo.size > 0) {
      const curShots = shotsNow();
      const kfIdsToPoll = [];
      for (const sh of curShots) {
        if (!needVideo.has(sh.id)) continue;
        const af = _activeFrame(sh, 'first');
        const al = sh.gen_mode === 'first_last' ? _activeFrame(sh, 'last') : null;
        if (af?.job_id && !af.ref_id) kfIdsToPoll.push(af.job_id);
        if (al?.job_id && !al.ref_id) kfIdsToPoll.push(al.job_id);
      }
      if (kfIdsToPoll.length) {
        await _pollJobsFreshBatch([...new Set(kfIdsToPoll)]);
      }
      if (pipe.stop) return;

      const readyBridged = [];
      const readySingle = [];
      let pendingBridgedKf = 0;
      let kfReadyShots = 0;

      for (const sh of curShots) {
        if (!needVideo.has(sh.id)) { kfReadyShots++; continue; }
        const af = _activeFrame(sh, 'first');
        const al = sh.gen_mode === 'first_last' ? _activeFrame(sh, 'last') : null;
        const jf = af?.job_id ? findJobById(af.job_id) : null;
        const jl = al?.job_id ? findJobById(al.job_id) : null;
        const fFailed = af && !af.ref_id && jf && (jf.state === 'failed' || jf.state === 'cancelled');
        const lFailed = al && !al.ref_id && jl && (jl.state === 'failed' || jl.state === 'cancelled');
        if (fFailed || lFailed) {
          failedShots.add(sh.id);
          needVideo.delete(sh.id);
          continue;
        }
        const fOk = sh.gen_mode === 't2v' || Boolean(af?.ref_id) || Boolean(jf && jf.state === 'done' && jf.media_ready);
        const lOk = sh.gen_mode !== 'first_last' || !sh.end_keyframe_prompt || Boolean(al?.ref_id) || Boolean(jl && jl.state === 'done' && jl.media_ready);
        if (fOk && lOk) {
          kfReadyShots++;
          if (sh.gen_mode === 'first_last' && sh.end_keyframe_prompt) readyBridged.push(sh);
          else readySingle.push(sh);
        } else if (sh.gen_mode === 'first_last' && sh.end_keyframe_prompt) {
          pendingBridgedKf++;
        }
      }

      const toLaunch = [...readyBridged];
      if (readySingle.length) {
        if (pendingBridgedKf === 0) {
          toLaunch.push(...readySingle);
        } else {
          if (!nonBridgeGraceStart) nonBridgeGraceStart = Date.now();
          if (Date.now() - nonBridgeGraceStart >= 8000) toLaunch.push(...readySingle);
        }
      }

      for (const sh of toLaunch) {
        if (pipe.stop) return;
        needVideo.delete(sh.id);
        try {
          await _launchShotVideoPipeline(dir, sh);
        } catch {
          failedShots.add(sh.id);
        }
        if (needVideo.size > 0) {
          await new Promise(r => setTimeout(r, videoEngine === 'flow' ? 1200 : 250));
        }
      }

      const launchedN = totalShots - needVideo.size - failedShots.size;
      const banner = L(
        `流水线推进中：静帧就绪 ${kfReadyShots}/${totalShots} · 已开渲 ${launchedN}/${totalShots} 镜（2 Flow + API 并发溢出）…`,
        `Pipeline: ${kfReadyShots}/${totalShots} keyframes ready · ${launchedN}/${totalShots} videos rendering…`
      );
      if (banner !== lastBanner) { lastBanner = banner; setStatus(banner); }
      if (needVideo.size > 0) await new Promise(r => setTimeout(r, 1500));
    }

    if (pipe.stop) return;
    // Phase 3: Watch video renders -> auto lossless stitch when all shots succeed
    while (!pipe.stop) {
      const curShots = shotsNow();
      const vids = curShots.map(s => s.video_job_id).filter(Boolean);
      if (!vids.length) break;
      const polled = await _pollJobsFreshBatch(vids);
      if (pipe.stop) return;
      const doneCount = polled.filter(j => j && j.state === 'done' && j.media_ready).length;
      const failCount = polled.filter(j => j && (j.state === 'failed' || j.state === 'cancelled')).length;
      const banner = L(
        `视频并发渲染中：已完成 ${doneCount}/${totalShots} 段${failCount ? `（${failCount} 段失败）` : (totalShots >= 2 ? '，全部完成自动无损拼片' : '…')}`,
        `Rendering videos: ${doneCount}/${totalShots} done${failCount ? ` (${failCount} failed)` : (totalShots >= 2 ? ' — auto-stitch on completion' : '…')}`
      );
      if (banner !== lastBanner) { lastBanner = banner; setStatus(banner); }
      if (doneCount + failCount >= vids.length) {
        if (doneCount === totalShots && totalShots === 1) {
          const sj = polled[0];
          if (sj && sj.state === 'done' && sj.media_ready) {
            _cacheOneJob(sj);
            dir.videoJobs = Array.isArray(dir.videoJobs) ? dir.videoJobs : [];
            if (!dir.videoJobs.some(x => (x?.id || x) === sj.id)) {
              dir.videoJobs.unshift({ id: sj.id, token: sj.watch_token || '' });
            }
            changed();
            showFormMsg(L('单段成片已渲染完成！', 'Single-take film rendered!'), 4500);
            await refresh();
          }
        } else if (doneCount === totalShots && totalShots >= 2) {
          setStatus(L(`全部 ${totalShots} 段已完成，正在无损直拼完整成片…`, `All ${totalShots} segments ready — lossless stitching…`));
          const stRes = await api('stitch', { job_ids: vids, title: sbState.sb?.title || dir.title, transition: 'smooth_audio' });
          let sj = stRes?.job;
          for (let k = 0; k < 30 && sj && isActiveState(sj.state) && !pipe.stop; k++) {
            await new Promise(r => setTimeout(r, 800));
            sj = await _pollOneJobFresh(sj.id);
          }
          if (sj && sj.state === 'done' && sj.media_ready) {
            _cacheOneJob(sj);
            dir.videoJobs = Array.isArray(dir.videoJobs) ? dir.videoJobs : [];
            if (!dir.videoJobs.some(x => (x?.id || x) === sj.id)) {
              dir.videoJobs.unshift({ id: sj.id, token: sj.watch_token || '' });
            }
            changed();
            showFormMsg(L(`全片 ${totalShots} 段渲染完成，已自动无损直拼为完整成片！`, `All ${totalShots} segments rendered & losslessly stitched!`), 5500);
            await refresh();
          }
        } else if (failCount > 0) {
          showFormMsg(L(`渲染结束：${doneCount}/${totalShots} 段成功，${failCount} 段失败，可点「出成片」一键补拍失败段。`, `Done: ${doneCount}/${totalShots} succeeded, ${failCount} failed — click Render to retry failed segments.`), 5500);
          await refresh();
        }
        break;
      }
      await new Promise(r => setTimeout(r, 2500));
    }
  } catch (e) {
    showFormMsg(formatUserError(e, '自动流水线出错，请重试。', 'Auto-pipeline failed.'), 5000);
  } finally {
    if (sbState.pipe === pipe) {
      pipe.active = false;
      sbState.pipe = null;
      sbState.busyMsg = '';
      _renderStoryboardDrawer();
    }
  }
}
