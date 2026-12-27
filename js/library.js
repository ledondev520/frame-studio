'use strict';

// ---------- Bottom Works Library (formatters & pager split to pager.js in clean86) ----------

function conciseQueueMsg(j) {
  if (typeof formatActiveStage === 'function') {
    const structured = formatActiveStage(j);
    if (structured && j.renderer !== 'h3') return structured;
  }
  if (j.renderer === 'flow') {
    return L('排队生成中…', 'Queued…');
  }
  const msg = String(j.message || '');
  const prefix = j.recovering ? L('GPU 断线自动恢复 · ', 'GPU recovering · ') : '';
  const pos = j.queue_position ? L(`第 ${j.queue_position} 位 · `, `#${j.queue_position} in queue · `) : '';
  if (msg.includes('即将接单')) return prefix + pos + L('GPU 就绪，即将开始', 'GPU ready, starting soon');
  if (msg.includes('运行时已达上限')) {
    return prefix + pos + L(
      '账号 3 卡名额已满（自动腾退闲置卡中；若浏览器开有手动 Colab 页可关闭释放）',
      'GPU runtime quota full (reclaiming idle slots automatically)'
    );
  }
  if (msg.includes('准备模型') || msg.includes('加载模型')) return prefix + pos + L('正在加载模型，稍后自动开始', 'Loading model weights, starting shortly');
  if (msg.includes('前序任务') || msg.includes('在线渲染')) return prefix + pos + L('前序任务生成中，空闲后自动接单', 'Previous job rendering, will start automatically');
  if (msg.includes('额度受限')) return prefix + pos + L('云端算力繁忙，已保存并自动重试', 'Cloud capacity busy, queued for auto-retry');
  if (msg.includes('申请')) return prefix + pos + L('正在唤醒匹配的云端 GPU', 'Waking matching cloud GPU');
  if (msg.includes('断线')) return L('GPU 断线，已保留完成片段并自动重排', 'GPU disconnected, completed clips kept & rescheduling');
  return prefix + (pos ? L(`${pos}等待空闲 GPU`, `${pos}waiting for idle GPU`) : L('已就绪，等待空闲 GPU', 'Ready, waiting for idle GPU'));
}

function conciseRunStage(j) {
  if (typeof formatActiveStage === 'function') {
    const structured = formatActiveStage(j);
    if (structured) return structured;
  }
  const s = String(j.message || '').trim();
  if (j.browser_handoff && s.includes('只查原作品')) return L('正在核对原作品，不会重复生成', 'Checking the original without resubmitting');
  if (j.recovering) return L('任务回报中断，正在检查并自动恢复…', 'Heartbeat paused, checking and recovering…');
  if (j.kind === 'image') {
    if (j.progress >= 92) return L('正在保存图片…', 'Saving image…');
    if (s.includes('领取任务')) return L('已接单，即将开始生图…', 'Accepted, starting image render…');
    return L('正在生成图片…', 'Rendering image…');
  }
  const m = /^生成第 (\d+)\/(\d+) 镜$/.exec(s);
  if (m) return L(`第 ${m[1]}/${m[2]} 镜渲染中…`, `Rendering shot ${m[1]}/${m[2]}…`);
  if (s.includes('准备 GPU')) return L('正在准备渲染环境…', 'Preparing render environment…');
  if (s.includes('领取任务')) return L('GPU 已接单，即将开始…', 'GPU accepted, starting…');
  if (s.includes('拼接视频')) return L('正在合成音画与配乐…', 'Compositing audio and video…');
  if (s.includes('独立分镜')) return L('等待并行分镜汇总…', 'Collecting parallel shots…');
  return cleanUserStatus(s, { active: true }) || L('正在生成…', 'Rendering…');
}

function preparationDetail(list, container) {
  const labels = {
    environment: L('启动环境', 'Starting environment'),
    download: L('下载权重', 'Downloading weights'),
    copying: L('传入本机缓存', 'Copying local cache'),
    cache: L('复用本机权重', 'Reusing cached weights'),
    loading: L('加载模型', 'Loading model'),
    failed: L('准备失败，等待自动重试', 'Prep failed, retrying automatically')
  };
  const gb = n => (n / 1e9).toFixed(1) + ' GB';
  const now = Math.floor(Date.now() / 1000) + serverClockOffset;
  for (const p of list || []) {
    const kind = p.mode === 'bf16' ? L('视频 · 原始 BF16', 'Video · BF16') : L('视频 · 量化版', 'Video · Quantized');
    const box = tx('div', '', 'jobLive preparation');
    const title = kind + ' GPU · ' + (labels[p.stage] || L('等待执行端回报', 'Waiting for worker'));
    const top = tx('div', '', 'samplerTop');
    top.append(tx('b', title));
    box.append(top);
    if (p.bytes_total > 0) {
      const bar = document.createElement('progress');
      bar.max = p.bytes_total;
      bar.value = p.bytes_done;
      bar.setAttribute('aria-label', title + L('，按完整文件统计', ', counted by completed files'));
      box.append(bar, tx('p', L(`权重已就绪 ${gb(p.bytes_done)} / ${gb(p.bytes_total)} · ${p.files_done} / ${p.files_total} 个文件`, `Weights ready ${gb(p.bytes_done)} / ${gb(p.bytes_total)} · ${p.files_done} / ${p.files_total} files`), 'statusLine'));
      if (p.reused_bytes > 0) box.append(tx('p', L(`其中 ${gb(p.reused_bytes)} 已复用本机缓存`, `${gb(p.reused_bytes)} reused from local cache`), 'statusLine'));
      box.append(tx('p', L('按完整文件更新，不含尚未完成的文件', 'Updates per completed file'), 'statusLine'));
    } else {
      const detail = p.stage === 'failed'
        ? L('任务已保留，后台会重新尝试。', 'Job preserved, retrying in background.')
        : p.stage === 'loading'
          ? L('正在将模型载入内存和显存，完成后自动生成。', 'Loading model into RAM/VRAM, generation starts automatically.')
          : L('正在安装依赖或启动执行环境，完成后自动进入下一阶段。', 'Setting up worker environment, proceeding automatically.');
      box.append(tx('p', detail, 'statusLine'));
    }
    const age = Math.max(0, Math.floor(now - p.seen));
    const elapsed = age < 60 ? L(`${age} 秒`, `${age}s`) : L(`${Math.floor(age / 60)} 分 ${age % 60} 秒`, `${Math.floor(age / 60)}m ${age % 60}s`);
    box.append(tx('p', (p.stale ? L('准备进度回报已中断，以上为最后一次实测 · ', 'Progress heartbeat stalled, last update ') : L('最近回报：', 'Last update: ')) + elapsed + L('前', ' ago'), 'statusLine' + (p.stale ? ' statusWarn' : '')));
    container.append(box);
  }
}

function buildLiveBox(j) {
  const isImage = j.kind === 'image';
  if (j.state === 'planning') {
    const box = tx('div', '', 'jobLive');
    if (typeof buildJobStepper === 'function') box.append(buildJobStepper(j));
    const n = j.shots?.length || 0;
    box.append(tx(
      'p',
      isImage
        ? L('正在扩写构图、光线与画面细节…', 'Expanding composition, lighting, and details…')
        : (n ? L(`正在编排分镜（已写出 ${n} 段）…`, `Planning storyboard (${n} shots drafted)…`) : L('已收到创意，导演正在编排分镜…', 'Brief received, directing storyboard…')),
      'statusLine'
    ));
    return box;
  }

  if (j.state === 'queued') {
    const box = tx('div', '', 'jobLive');
    if (typeof buildJobStepper === 'function') box.append(buildJobStepper(j));
    box.append(tx('p', conciseQueueMsg(j), 'statusLine' + (j.recovering ? ' statusWarn' : '')));
    return box;
  }

  if (j.state === 'running') {
    const box = tx('div', '', 'jobLive');
    if (typeof buildJobStepper === 'function') box.append(buildJobStepper(j));
    const now = Math.floor(Date.now() / 1000) + serverClockOffset;
    const age = Math.max(0, now - j.updated);
    const samples = j.sampling || [];
    const totalShots = Math.max(1, j.shots?.length || 1);

    if (samples.length) {
      const shown = samples.slice(0, 2);
      for (const s of shown) {
        const stale = now - s.seen > 80;
        const leftText = isImage
          ? L(`画面采样 · ${s.done}/${s.total} 步`, `Sampling · ${s.done}/${s.total} steps`)
          : L(`第 ${s.shot}/${totalShots} 镜 · ${s.done}/${s.total} 步`, `Shot ${s.shot}/${totalShots} · ${s.done}/${s.total}`);
        const rightText = stale
          ? L('等待同步', 'Syncing')
          : s.done === s.total
            ? L('画面解码中…', 'Decoding…')
            : s.sec_per_step
              ? L('剩余' + fmtEta((s.total - s.done) * s.sec_per_step), fmtEta((s.total - s.done) * s.sec_per_step) + ' left')
              : L('测速中…', 'Estimating…');

        const wrap = tx('div', '', 'sampler');
        const top = tx('div', '', 'samplerTop');
        top.append(tx('b', leftText), tx('span', rightText));
        const bar = document.createElement('progress');
        bar.max = s.total;
        bar.value = s.done;
        bar.setAttribute('aria-label', leftText);
        wrap.append(top, bar);
        box.append(wrap);
      }
      if (samples.length > 2) {
        box.append(tx('p', L(`另有 ${samples.length - 2} 个镜头正在并行加速`, `${samples.length - 2} more shots rendering in parallel`), 'statusLine'));
      }
    } else {
      const pct = Math.max(0, Math.min(99, Number(j.progress) || 0));
      const stage = conciseRunStage(j);
      const wrap = tx('div', '', 'sampler');
      const top = tx('div', '', 'samplerTop');
      top.append(tx('b', stage), tx('span', pct > 0 ? pct + '%' : ''));
      const bar = document.createElement('progress');
      bar.max = 100;
      bar.value = Math.max(5, pct);
      bar.setAttribute('aria-label', stage);
      wrap.append(top, bar);
      box.append(wrap);
    }

    if (j.recovering || age > 100) {
      box.append(tx('p', L('任务回报中断，正在检查 GPU；确认失联后自动重新调度', 'Worker heartbeat delayed, verifying GPU and rescheduling if lost'), 'statusLine statusWarn'));
    }
    return box;
  }

  if (j.state === 'done' && !j.media_ready) {
    const box = tx('div', '', 'jobLive');
    if (typeof buildJobStepper === 'function') box.append(buildJobStepper(j));
    box.append(tx('p', L('作品已生成，正在回传同步…', 'Rendered, uploading media…'), 'statusLine'));
    return box;
  }

  if (j.state === 'failed' && j.message) {
    if (typeof buildFailureRecoveryBox === 'function') return buildFailureRecoveryBox(j);
    const box = tx('div', '', 'jobLive');
    box.append(tx('p', cleanUserStatus(j.message) || L('生成未完成，请重试。', 'Generation failed, please retry.'), 'statusLine statusErr'));
    return box;
  }

  return null;
}

function jobKind(j) {
  return j?.kind === 'image' || j?.precision === 'image-bf16' ? 'image' : 'video';
}

function isActiveState(state) {
  return ['planning', 'queued', 'running'].includes(state);
}

function isFailedState(state) {
  return state === 'failed' || state === 'cancelled';
}

function setWorkKind(next, persist = true) {
  workKind = next === 'image' ? 'image' : 'video';
  workKindInitialized = true;
  if (persist) localWrite('work-kind', workKind);
}

function updateWorkSwitch(videoJobs, imageJobs) {
  const hasCnt = typeof serverPaged !== 'undefined' && serverPaged && jobCounts;
  const vFailed = videoJobs.filter(j => isFailedState(j.state)).length;
  const iFailed = imageJobs.filter(j => isFailedState(j.state)).length;
  const vTotal = hasCnt ? (Number(jobCounts.video?.all) || 0) : Math.max(videoJobs.length - vFailed, (Number(jobTotals?.video) || 0) - vFailed);
  const iTotal = hasCnt ? (Number(jobCounts.image?.all) || 0) : Math.max(imageJobs.length - iFailed, (Number(jobTotals?.image) || 0) - iFailed);
  const vActive = hasCnt ? (Number(jobCounts.video?.active) || 0) : videoJobs.filter(j => isActiveState(j.state)).length;
  const iActive = hasCnt ? (Number(jobCounts.image?.active) || 0) : imageJobs.filter(j => isActiveState(j.state)).length;

  $('videoKindCount').textContent = String(vTotal);
  $('imageKindCount').textContent = String(iTotal);

  const vBadge = $('videoActiveBadge');
  vBadge.hidden = !vActive;
  vBadge.textContent = vActive ? String(vActive) : '';

  const iBadge = $('imageActiveBadge');
  iBadge.hidden = !iActive;
  iBadge.textContent = iActive ? String(iActive) : '';

  const dBadge = $('directActiveBadge');
  if (dBadge) {
    const totalActive = vActive + iActive;
    dBadge.hidden = !totalActive;
    dBadge.textContent = totalActive ? String(totalActive) : '';
  }

  $('kindVideoTab').setAttribute('aria-selected', String(workKind === 'video'));
  $('kindImageTab').setAttribute('aria-selected', String(workKind === 'image'));

  const lib = $('workLibrary');
  lib.dataset.kind = workKind;
  lib.setAttribute('aria-labelledby', workKind === 'image' ? 'kindImageTab' : 'kindVideoTab');
}

function updateFilterTabs(kindJobs, countsOverride = null, localFailedCount = 0) {
  const curFilter = filters[workKind] || 'all';
  const totalCount = countsOverride ? (Number(countsOverride.all) || 0) : kindJobs.length;
  const activeCount = countsOverride ? (Number(countsOverride.active) || 0) : kindJobs.filter(j => isActiveState(j.state)).length;
  const doneCount = countsOverride ? (Number(countsOverride.done) || 0) : kindJobs.filter(j => j.state === 'done').length;
  const failedCount = countsOverride ? (Number(countsOverride.failed) || 0) : Number(localFailedCount) || 0;
  for (const btn of $('tabs').children) {
    const f = btn.dataset.filter;
    btn.setAttribute('aria-pressed', String(f === curFilter));
    if (f === 'active') btn.textContent = activeCount ? L(`进行中 ${activeCount}`, `Active ${activeCount}`) : L('进行中', 'Active');
    else if (f === 'done') btn.textContent = doneCount ? L(`已完成 ${doneCount}`, `Done ${doneCount}`) : L('已完成', 'Done');
    else if (f === 'failed') {
      btn.hidden = !failedCount && curFilter !== 'failed';
      btn.textContent = failedCount ? L(`待处理 ${failedCount}`, `Attention ${failedCount}`) : L('待处理', 'Attention');
    } else btn.textContent = totalCount ? L(`全部 ${totalCount}`, `All ${totalCount}`) : L('全部', 'All');
  }
}

function inferAspectFromJob(j) {
  if (VALID_ASPECTS.includes(j?.aspect)) return j.aspect;
  const sh = j?.shots?.[0];
  if (sh?.width && sh?.height) {
    if (sh.width > sh.height) return 'landscape';
    if (sh.height > sh.width) return 'portrait';
    return 'square';
  }
  return 'landscape';
}

const SAFETY_STORE_KEY = 'feimu-safety-memo-v1';
const safetyRetryMemo = new Map();
const safetyJobNote = new Map();
(() => {
  try {
    const raw = typeof localStorage !== 'undefined' ? localStorage.getItem(SAFETY_STORE_KEY) : '';
    if (!raw) return;
    const parsed = JSON.parse(raw);
    for (const [k, v] of (parsed?.memo || []).slice(-60)) safetyRetryMemo.set(k, v);
    for (const [k, v] of (parsed?.note || []).slice(-60)) safetyJobNote.set(k, v);
  } catch {}
})();
function persistSafetyStore() {
  try {
    if (typeof localStorage === 'undefined') return;
    const payload = {
      memo: [...safetyRetryMemo.entries()].slice(-60),
      note: [...safetyJobNote.entries()].slice(-60)
    };
    localStorage.setItem(SAFETY_STORE_KEY, JSON.stringify(payload));
  } catch {}
}

async function rerunJob(j, opts = {}) {
  if (rerunningJobs.has(j.id)) return;
  const k = jobKind(j), isImage = k === 'image', brief = String(opts.promptOverride || j.brief || j.prompt || '').trim();
  if (!brief) return;
  const blockKind = (!opts.promptOverride && isFailedState(j.state) && typeof classifySafetyBlock === 'function') ? classifySafetyBlock(j.message) : '';
  rerunningJobs.add(j.id);
  renderJobs();
  try {
    let submitPrompt = brief, rw = null, dropMedia = false;
    const prevAttempts = blockKind ? (safetyRetryMemo.get(j.id) || []) : [];
    const attempt = prevAttempts.length + 1;
    const shotRefs = (j.shots || []).flatMap(sh => Array.isArray(sh?.refs) ? sh.refs : []).filter(Boolean).slice(0, 6);
    if (blockKind) {
      const hasFrame = Boolean(j.frame || j.shots?.some(sh => sh?.frame));
      const hasRefs = Boolean(j.refs || shotRefs.length);
      if (typeof showFloatToast === 'function') showFloatToast(L(`第 ${attempt} 次安全反思：正在分析触发原因并改写提示词…`, `Safety reflection #${attempt}: analyzing and rewriting prompt…`), 4200);
      rw = await api('inspire/safe-rewrite', {
        kind: isImage ? 'image' : 'video', prompt: brief, reason: j.message || '', block_kind: blockKind,
        attempt, previous_attempts: prevAttempts, has_frame: hasFrame, has_refs: hasRefs, lang,
        recommended_seconds: isImage ? 15 : (snapDuration(j.seconds) === 10 ? 10 : 15)
      });
      if (rw?.prompt) submitPrompt = String(rw.prompt).trim().slice(0, 3000);
      dropMedia = Boolean(rw?.drop_media || (blockKind === 'output' && (hasFrame || attempt >= 2)));
    }
    const jobAsp = inferAspectFromJob(j), keepRefs = Boolean(blockKind === 'prompt' && !dropMedia && shotRefs.length);
    const useEngine = opts.engineOverride || 'auto';
    const makeBody = withRefs => ({
      prompt: submitPrompt, kind: isImage ? 'image' : 'video', engine: useEngine, precision: modelMode,
      aspect: isImage ? jobAsp : (jobAsp === 'square' ? 'auto' : jobAsp),
      ...(isImage ? {} : { quality: ['hd_fast', 'hd', 'fast'].includes(j.quality) ? j.quality : videoQuality }),
      ...(withRefs ? { refs: shotRefs } : {}),
      seconds: isImage ? 0 : snapDuration(j.seconds), parent: isImage ? '' : (j.parent || ''), request_id: crypto.randomUUID()
    });
    let r;
    const exact = !blockKind && !opts.engineOverride && !opts.promptOverride;
    r = exact ? await api('create', { retry_original: j.id, request_id: crypto.randomUUID() })
      : await api('create', makeBody(keepRefs));
    if (typeof syncProduction === 'function') syncProduction(true);
    if (blockKind) {
      const diagnosis = String(rw?.diagnosis || '').trim(), summary = String(rw?.summary || '').trim();
      const memoVal = [...prevAttempts, { prompt: brief, reason: j.message || '', diagnosis, summary }].slice(-4);
      if (typeof lruSet === 'function') lruSet(safetyRetryMemo, r.job.id, memoVal, 200);
      else safetyRetryMemo.set(r.job.id, memoVal);
      if (diagnosis || summary) {
        const noteVal = { attempt, diagnosis, summary, dropMedia };
        if (typeof lruSet === 'function') lruSet(safetyJobNote, r.job.id, noteVal, 200);
        else safetyJobNote.set(r.job.id, noteVal);
      }
      persistSafetyStore();
      const msg = [diagnosis ? L(`反思：${diagnosis}`, `Cause: ${diagnosis}`) : '', summary ? L(`改写：${summary}`, `Fix: ${summary}`) : ''].filter(Boolean).join(' → ') || L('已按安全策略改写提示词并重新提交。', 'Prompt safely rewritten and resubmitted.');
      if (typeof showFloatToast === 'function') showFloatToast(msg, 6200);
      showJobsMsg(msg, 6500);
    } else if (exact) {
      showJobsMsg(r.linked ? L('已关联原任务，没有重复生成。','Linked to the existing job.')
        : L('已按原分镜、时长和素材提交。','Submitted with original settings and media.'), 5000);
    } else {
      showJobsMsg(L('已用相同创意重新发起任务，正在生成全新提示词…', 'Rerunning with the same brief and a fresh prompt…'), 5000);
    }
    rememberJobs([r.job]);
    if (typeof cacheJobs === 'function') cacheJobs([r.job]);
    if (!jobs.some(x => x.id === r.job.id)) jobs.unshift(r.job);
    setWorkKind(k, true);
    if (filters[k] === 'done') filters[k] = 'all';
    pages[k] = 1; boardManual = null;
    renderJobs();
    watchJob(r.job, true);
    refresh(false);
    document.querySelector(`[data-job-id="${r.job.id}"]`)?.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  } catch (e) {
    showJobsMsg(formatUserError(e, '重新生成失败，请重试。', 'Retry failed. Please try again.'), 5500);
  } finally {
    rerunningJobs.delete(j.id); renderJobs();
  }
}

function fillComposerFromJob(j) {
  const isImage = jobKind(j) === 'image';
  const brief = j.brief || j.prompt || '';
  setStudioMode('direct');
  if ($('prompt').value.trim() && $('prompt').value !== brief && !confirm(L('要用这条任务的提示词替换当前输入框内容吗？', 'Replace current input with this job prompt?'))) return;
  creationKind = isImage ? 'image' : 'video';
  const jobAsp = inferAspectFromJob(j);
  imageAspect = isImage ? jobAsp : (jobAsp === 'square' ? 'auto' : jobAsp);
  if (!isImage) videoQuality = ['hd_fast', 'hd', 'fast'].includes(j.quality) ? j.quality : 'hd_fast';
  setWorkKind(creationKind, true);
  paintMode();
  parentId = isImage ? '' : (j.parent || '');
  paintReply();
  if (!isImage) {
    duration = snapDuration(j.seconds);
    durations();
  }
  $('prompt').value = brief;
  changed();
  showFormMsg(L('已填入创意，可修改后直接重新生成。', 'Brief loaded into composer. Edit and regenerate anytime.'), 4000);
  $('prompt').scrollIntoView({ behavior: 'smooth', block: 'center' });
  $('prompt').focus();
}

// buildJobCard moved to js/job-card.js (clean89)

function renderJobs() {
  const c = $('jobs');
  const videoJobs = jobs.filter(j => jobKind(j) === 'video');
  const imageJobs = jobs.filter(j => jobKind(j) === 'image');
  updateWorkSwitch(videoJobs, imageJobs);
  if (typeof syncStitchEntryBtn === 'function') syncStitchEntryBtn(videoJobs);

  const isImageView = workKind === 'image';
  const curFilter = filters[workKind] || 'all';
  const pagedOn = typeof serverPaged !== 'undefined' && serverPaged;
  if (pagedOn && typeof needsRemoteLibraryView === 'function' && needsRemoteLibraryView()) {
    renderRemoteJobsView(c, isImageView, curFilter);
    return;
  }

  const kindJobs = isImageView ? imageJobs : videoJobs;
  const filteredKind = typeof matchesJobQuery === 'function' && jobSearchQuery.trim() ? kindJobs.filter(matchesJobQuery) : kindJobs;
  const activeDone = filteredKind.filter(j => !isFailedState(j.state));
  const failedList = filteredKind.filter(j => isFailedState(j.state));
  const baseCounts = pagedOn && jobCounts ? jobCounts[workKind] : null;
  updateFilterTabs(activeDone, baseCounts, failedList.length);

  const seen = curFilter === 'failed'
    ? failedList
    : activeDone.filter(j => curFilter === 'all' || (curFilter === 'active' ? isActiveState(j.state) : j.state === 'done'));
  if (pagedOn) {
    const failTotal = Number(baseCounts?.failed) || 0;
    const fReady = failedDrawerState.key === failedDrawerKey() ? failedDrawerState.jobs : [];
    renderFailedDrawer(fReady, failTotal, failedDrawerState.loading);
  } else {
    renderFailedDrawer(failedList);
  }

  const totalItems = baseCounts ? Math.max(seen.length, Number(baseCounts.all) || 0) : seen.length;
  if (!seen.length) {
    c.replaceChildren(tx('div', emptyLibraryText(isImageView, curFilter), 'empty'));
    renderPager(0, 1, 1, 0, 0);
    return;
  }
  const totalPages = Math.max(1, Math.ceil(totalItems / PAGE_SIZE));
  const page = Math.min(Math.max(1, pages[workKind] || 1), totalPages);
  pages[workKind] = page;
  const startIdx = (page - 1) * PAGE_SIZE;
  const pageItems = seen.slice(startIdx, startIdx + PAGE_SIZE);
  if (typeof patchJobsInPlace !== 'function' || !patchJobsInPlace(c, pageItems)) {
    c.replaceChildren();
    pageItems.forEach((j, idx) => c.append(buildJobCard(j, idx)));
  }
  renderPager(totalItems, page, totalPages, startIdx, pageItems.length);
  if (pagedOn && totalPages > 1 && typeof scheduleNextPagePrefetch === 'function') scheduleNextPagePrefetch(2);
  if (page === 1 && typeof scheduleTopPreviewPrewarm === 'function') scheduleTopPreviewPrewarm(pageItems);
}

async function recoverGuestJobs(current) {
  const known = new Set(current.map(j => j.id));
  const wanted = new Map();
  for (const x of localRead('tokens', []).slice(-12)) {
    if (x?.id && x?.token && !known.has(x.id)) wanted.set(x.id, x.token);
  }
  const cur = currentTopic();
  for (const d of cur.directions || []) {
    for (const ref of [...(d.imageJobs || []), ...(d.videoJobs || [])]) {
      const tok = ref.token || jobToken(ref.id);
      if (ref.id && tok && !known.has(ref.id)) wanted.set(ref.id, tok);
    }
  }
  const missing = [...wanted.entries()].slice(0, 16);
  if (!missing.length) return current;
  const found = await Promise.all(missing.map(async ([id, tok]) => {
    try {
      return (await api('creation/' + encodeURIComponent(id) + '?token=' + encodeURIComponent(tok))).job;
    } catch (e) {
      if (String(e?.message || '').includes('没有此任务')) forgetJobToken(id);
      return null;
    }
  }));
  const merged = [...current, ...found.filter(Boolean)];
  merged.sort((a, b) => (b.created || 0) - (a.created || 0));
  return merged;
}

const seenJobStates = new Map();
let lastLibDataSig = '';
let lastModeAvailSig = '';

function notifyNewlyFailedJobs(nextJobs, silent = false) {
  let latestFail = null;
  for (const j of nextJobs || []) {
    if (!j?.id) continue;
    const prev = seenJobStates.get(j.id);
    if (!silent && prev && isActiveState(prev) && j.state === 'failed') {
      latestFail = j;
    }
    if (typeof lruSet === 'function') lruSet(seenJobStates, j.id, j.state, 200);
    else seenJobStates.set(j.id, j.state);
  }
  if (latestFail) {
    openFailedSections.add(jobKind(latestFail));
    if (typeof showFloatToast === 'function') {
      const label = jobKind(latestFail) === 'image' ? L('概念图', 'Image') : L('动态样片', 'Video');
      showFloatToast(`${label}：${cleanUserStatus(latestFail.message) || L('生成未完成，请重试。', 'Generation failed.')}`, 6500);
    }
  }
}

function libraryDataSig(d, list) {
  const jc = d?.job_counts;
  const cntPart = jc
    ? `${jc.video?.all || 0}:${jc.video?.active || 0}:${jc.video?.done || 0}:${jc.video?.failed || 0}|${jc.image?.all || 0}:${jc.image?.active || 0}:${jc.image?.done || 0}:${jc.image?.failed || 0}`
    : '';
  const jobPart = (list || []).map(j => `${j.id}:${j.state}:${j.updated || 0}:${j.media_ready ? 1 : 0}:${j.media_ver || ''}:${j.queue_position || 0}:${j.queue_wait_sec ?? ''}:${j.queue_lanes ?? ''}`).join(',');
  return `${cntPart}|${Number(d?.archived_count) || 0}|${jobPart}`;
}

async function refresh(first = false) {
  try {
    const useEtag = Boolean(!first && !focusJobId && logged && lastStateEtag);
    let d = null;
    if (first && !useEtag && window.__h3EarlyState) {
      const early = window.__h3EarlyState;
      window.__h3EarlyState = null;
      if (!activeTopicId || early.activeTopic === activeTopicId) {
        try { d = await early.p; } catch {}
      }
    }
    if (!d) {
      const sp = new URLSearchParams({ page_size: String(PAGE_SIZE) });
      if (activeTopicId) sp.set('active_topic', activeTopicId);
      if (useEtag) sp.set('etag', lastStateEtag);
      d = await api('state?' + sp.toString());
    }
    if (Number.isFinite(d.now)) serverClockOffset = d.now - Math.floor(Date.now() / 1000);
    if (d.etag) lastStateEtag = d.etag;
    if (d.unchanged) return;
    if (typeof saveStateSnapshot === 'function') saveStateSnapshot(d);
    const prev = role;
    showRole(d.role || 'guest');
    if (typeof syncProduction === 'function') syncProduction(first || prev !== role);
    const owner = role === 'owner';
    jobTotals = d.job_totals || null;
    if (typeof serverPaged !== 'undefined') {
      serverPaged = Boolean(d.paged);
      jobCounts = d.job_counts || null;
    }
    if (typeof archivedCount !== 'undefined') { archivedCount = Number(d.archived_count) || 0; if (typeof syncArchiveEntryBtn === 'function') syncArchiveEntryBtn(); }
    jobs = owner ? (d.jobs || []) : await recoverGuestJobs(d.jobs || []);
    if (typeof applyHydratedShots === 'function') applyHydratedShots(jobs);
    if (typeof cacheJobs === 'function') { cacheJobs(jobs); cacheJobs(d.pinned_jobs); cacheJobs(d.recent_failed); }
    rememberJobs([...jobs, ...(d.pinned_jobs || [])]);
    notifyNewlyFailedJobs([...jobs, ...(d.recent_failed || [])], first);

    const nextLibSig = libraryDataSig(d, jobs);
    const libDataChanged = nextLibSig !== lastLibDataSig;
    lastLibDataSig = nextLibSig;

    const w = d.worker || {};
    onlineModes = d.online_modes || null;
    flowInfo = d.flow || null;
    const modeSig = JSON.stringify([onlineModes, flowInfo?.online, flowInfo?.video, flowInfo?.image]);
    if (first || modeSig !== lastModeAvailSig) {
      lastModeAvailSig = modeSig;
      paintMode();
    }
    paintWorkerStatus(w);
    $('preparation').replaceChildren();
    preparationDetail(w.preparation, $('preparation'));
    $('preparation').hidden = !w.preparation?.length;

    if (focusJobId) {
      const targetId = focusJobId;
      const target = findJobById(targetId);
      focusJobId = '';
      if (target) {
        warmPreview(target);
        const k = jobKind(target);
        setWorkKind(k, true);
        filters[k] = 'all';
        if (isFailedState(target.state)) openFailedSections.add(k);
        else {
          const idx = jobs.filter(j => jobKind(j) === k && !isFailedState(j.state)).findIndex(j => j.id === target.id);
          pages[k] = idx >= 0 ? Math.floor(idx / PAGE_SIZE) + 1 : 1;
        }
      } else if (typeof focusRemoteJob === 'function') {
        focusRemoteJob(targetId);
      }
    }

    if (first || prev !== role) {
      if (Array.isArray(d.topics) && d.topics.length) {
        mergeServerTopics(d.topics);
      }
      if (!topics.length) {
        const local = localRead('draft', null);
        const draft = owner ? (d.draft || (local ? { ...local, parent: '' } : null)) : local;
        topics = [newTopic(draft || {})];
        loadTopicIntoDom(topics[0], first);
      } else {
        loadTopicIntoDom(currentTopic(), first);
      }
      const cur = currentTopic();
      setDraftStatus(topicHasContent(cur) ? 'synced' : '');
      if (Array.isArray(d.topics) && d.topics.length) {
        TopicStore.persist({ activeId: cur.id, topics }).catch(() => {});
      }
      const current = jobs.find(j => j.state === 'planning') ||
        jobs.find(j => j.state === 'running') ||
        jobs.find(j => j.state === 'queued');
      if (!workKindInitialized) {
        const hasVideos = jobs.some(j => jobKind(j) === 'video');
        const hasImages = jobs.some(j => jobKind(j) === 'image');
        const initialKind = current
          ? jobKind(current)
          : (cur.kind === 'image' || (!hasVideos && hasImages))
            ? 'image'
            : 'video';
        setWorkKind(initialKind, false);
      }
      if (current) watchJob(current);
      else renderShots(null);
    } else if (activeJob) {
      const live = jobs.find(j => j.id === activeJob);
      if (live) renderShots(live);
    }

    renderExploreStage(true);
    renderTopicTray();
    if (!first && libDataChanged && typeof invalidateRemoteLibrary === 'function') {
      invalidateRemoteLibrary();
      if ((typeof needsRemoteLibraryView === 'function' && needsRemoteLibraryView()) || openFailedSections.has(workKind)) onLibraryViewChanged(true);
    }
    renderJobs();
    if (previewJob) {
      const current = findJobById(previewJob);
      if (current) renderPreview(current);
    }
    if (first) $('submit').disabled = false;
    if (typeof schedulePoll === 'function') schedulePoll();
  } catch {
    if (first) {
      if (!topics.length) topics = [newTopic(localRead('draft', null) || {})];
      loadTopicIntoDom(currentTopic());
      $('submit').disabled = false;
    }
    if ($('gpuDot')) $('gpuDot').dataset.online = '0';
    if ($('gpu')) $('gpu').textContent = L('重连中…', 'Reconnecting…');
    if ($('workerSeen')) {
      $('workerSeen').dataset.online = '0';
      $('workerSeen').textContent = L('重连中…', 'Reconnecting…');
    }
  }
}
