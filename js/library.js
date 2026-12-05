'use strict';

// ---------- Bottom Works Library ----------
function detailDate(ts) {
  const n = Number(ts);
  if (!Number.isFinite(n) || n <= 0) return '';
  return new Intl.DateTimeFormat(lang === 'en' ? 'en-US' : 'zh-CN', {
    month: 'numeric',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
    timeZone: 'Asia/Shanghai'
  }).format(new Date(n * 1000));
}

function fmtEta(sec) {
  if (sec >= 60) return L('约 ' + Math.round(sec / 60) + ' 分钟', '~' + Math.round(sec / 60) + 'm');
  return L('约 ' + Math.max(1, Math.round(sec)) + ' 秒', '~' + Math.max(1, Math.round(sec)) + 's');
}

function conciseQueueMsg(j) {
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
  const s = String(j.message || '').trim();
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
  return cleanUserStatus(s) || L('正在生成…', 'Rendering…');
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
    box.append(tx('p', conciseQueueMsg(j), 'statusLine' + (j.recovering ? ' statusWarn' : '')));
    return box;
  }

  if (j.state === 'running') {
    const box = tx('div', '', 'jobLive');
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
    box.append(tx('p', L('作品已生成，正在回传同步…', 'Rendered, uploading media…'), 'statusLine'));
    return box;
  }

  if (j.state === 'failed' && j.message) {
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

function updateFilterTabs(kindJobs, countsOverride = null) {
  const curFilter = filters[workKind] || 'all';
  const totalCount = countsOverride ? (Number(countsOverride.all) || 0) : kindJobs.length;
  const activeCount = countsOverride ? (Number(countsOverride.active) || 0) : kindJobs.filter(j => isActiveState(j.state)).length;
  const doneCount = countsOverride ? (Number(countsOverride.done) || 0) : kindJobs.filter(j => j.state === 'done').length;
  for (const btn of $('tabs').children) {
    const f = btn.dataset.filter;
    btn.setAttribute('aria-pressed', String(f === curFilter));
    if (f === 'active') btn.textContent = activeCount ? L(`进行中 ${activeCount}`, `Active ${activeCount}`) : L('进行中', 'Active');
    else if (f === 'done') btn.textContent = doneCount ? L(`已完成 ${doneCount}`, `Done ${doneCount}`) : L('已完成', 'Done');
    else btn.textContent = totalCount ? L(`全部 ${totalCount}`, `All ${totalCount}`) : L('全部', 'All');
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

function buildPageItems(page, totalPages) {
  if (totalPages <= 7) return Array.from({ length: totalPages }, (_, i) => i + 1);
  if (page <= 4) return [1, 2, 3, 4, 5, '…', totalPages];
  if (page >= totalPages - 3) return [1, '…', totalPages - 4, totalPages - 3, totalPages - 2, totalPages - 1, totalPages];
  return [1, '…', page - 1, page, page + 1, '…', totalPages];
}

function goToPage(nextPage) {
  pages[workKind] = Math.max(1, Number(nextPage) || 1);
  if (typeof onLibraryViewChanged === 'function') onLibraryViewChanged();
  else renderJobs();
  const anchor = $('workLibrary');
  if (anchor && anchor.getBoundingClientRect().top < 0) anchor.scrollIntoView({ behavior: 'smooth', block: 'start' });
}

function renderPager(totalItems, page, totalPages, startIdx, shownCount) {
  const lib = $('workLibrary');
  const pager = $('jobPager');
  const topPager = $('topPager');
  const info = $('pagerInfo');
  const controls = $('pagerControls');

  if (!totalItems) {
    lib.dataset.paged = '0';
    pager.hidden = true;
    topPager.hidden = true;
    topPager.replaceChildren();
    controls.replaceChildren();
    return;
  }

  lib.dataset.paged = '1';
  pager.hidden = false;
  topPager.hidden = totalPages <= 1;
  topPager.replaceChildren();
  if (totalPages > 1) {
    const tPrev = tx('button', '‹', 'topPageBtn');
    tPrev.type = 'button';
    tPrev.disabled = page <= 1;
    tPrev.setAttribute('aria-label', L('上一页', 'Previous page'));
    tPrev.onclick = () => goToPage(page - 1);
    const tText = tx('span', L(`${page} / ${totalPages} 页`, `${page} / ${totalPages}`));
    const tNext = tx('button', '›', 'topPageBtn');
    tNext.type = 'button';
    tNext.disabled = page >= totalPages;
    tNext.setAttribute('aria-label', L('下一页', 'Next page'));
    tNext.onclick = () => goToPage(page + 1);
    if (page < totalPages && typeof bindPagePrefetch === 'function') bindPagePrefetch(tNext, page + 1);
    topPager.append(tPrev, tText, tNext);
  }

  const isImg = workKind === 'image';
  const unit = isImg ? L('张图片', totalItems === 1 ? 'image' : 'images') : L('个视频', totalItems === 1 ? 'video' : 'videos');
  const shortUnit = isImg ? '张' : '个';
  if (isMobileViewport()) {
    info.textContent = L(`第 ${page}/${totalPages} 页 · 共 ${totalItems} ${shortUnit}`, `Page ${page}/${totalPages} · ${totalItems} total`);
  } else if (totalPages > 1) {
    info.textContent = L(
      `第 ${page} / ${totalPages} 页 · 显示 ${startIdx + 1}–${startIdx + shownCount}（共 ${totalItems} ${unit}）`,
      `Page ${page} / ${totalPages} · Showing ${startIdx + 1}–${startIdx + shownCount} of ${totalItems} ${unit}`
    );
  } else {
    info.textContent = L(`共 ${totalItems} ${unit} · 第 1 / 1 页`, `${totalItems} ${unit} · Page 1 / 1`);
  }

  controls.replaceChildren();
  const prev = tx('button', '‹', 'pageBtn');
  prev.type = 'button';
  prev.disabled = page <= 1;
  prev.setAttribute('aria-label', L('上一页', 'Previous page'));
  prev.title = L('上一页', 'Previous page');
  prev.onclick = () => goToPage(page - 1);
  controls.append(prev);

  for (const item of buildPageItems(page, totalPages)) {
    if (item === '…') {
      const dots = tx('span', '…', 'pageDots');
      dots.setAttribute('aria-hidden', 'true');
      controls.append(dots);
    } else {
      const b = tx('button', String(item), 'pageBtn pageNum' + (item === page ? ' isCurrent' : ''));
      b.type = 'button';
      b.setAttribute('aria-label', L(`第 ${item} 页`, `Page ${item}`));
      if (item === page) b.setAttribute('aria-current', 'page');
      else {
        b.onclick = () => goToPage(item);
        if (typeof bindPagePrefetch === 'function') bindPagePrefetch(b, item);
      }
      controls.append(b);
    }
  }

  const next = tx('button', '›', 'pageBtn');
  next.type = 'button';
  next.disabled = page >= totalPages;
  next.setAttribute('aria-label', L('下一页', 'Next page'));
  next.title = L('下一页', 'Next page');
  next.onclick = () => goToPage(page + 1);
  if (page < totalPages && typeof bindPagePrefetch === 'function') bindPagePrefetch(next, page + 1);
  controls.append(next);
}

function emptyLibraryText(isImage, curFilter) {
  if (curFilter === 'active') return L('暂无进行中任务', 'No active jobs');
  if (curFilter === 'done') return isImage ? L('暂无已完成图片', 'No completed images') : L('暂无已完成视频', 'No completed videos');
  return isImage ? L('暂无图片', 'No images yet') : L('暂无视频', 'No videos yet');
}

const safetyRetryMemo = new Map();
const safetyJobNote = new Map();

async function rerunJob(j) {
  if (rerunningJobs.has(j.id)) return;
  const k = jobKind(j), isImage = k === 'image', brief = (j.brief || j.prompt || '').trim();
  if (!brief) return;
  const blockKind = (isFailedState(j.state) && typeof classifySafetyBlock === 'function') ? classifySafetyBlock(j.message) : '';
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
    const makeBody = withRefs => ({
      prompt: submitPrompt, kind: isImage ? 'image' : 'video', engine: 'auto', precision: modelMode,
      aspect: isImage ? jobAsp : (jobAsp === 'square' ? 'auto' : jobAsp),
      ...(isImage ? {} : { quality: ['hd_fast', 'hd', 'fast'].includes(j.quality) ? j.quality : videoQuality }),
      ...(withRefs ? { refs: shotRefs } : {}),
      seconds: isImage ? 0 : snapDuration(j.seconds), parent: isImage ? '' : (j.parent || ''), request_id: crypto.randomUUID()
    });
    let r;
    try { r = await api('create', makeBody(keepRefs)); } catch (err) {
      if (keepRefs && String(err?.message || '').includes('参考图无效或已过期')) r = await api('create', makeBody(false));
      else throw err;
    }
    if (blockKind) {
      const diagnosis = String(rw?.diagnosis || '').trim(), summary = String(rw?.summary || '').trim();
      safetyRetryMemo.set(r.job.id, [...prevAttempts, { prompt: brief, reason: j.message || '', diagnosis, summary }].slice(-4));
      if (diagnosis || summary) safetyJobNote.set(r.job.id, { attempt, diagnosis, summary, dropMedia });
      const msg = [diagnosis ? L(`反思：${diagnosis}`, `Cause: ${diagnosis}`) : '', summary ? L(`改写：${summary}`, `Fix: ${summary}`) : ''].filter(Boolean).join(' → ') || L('已按安全策略改写提示词并重新提交。', 'Prompt safely rewritten and resubmitted.');
      if (typeof showFloatToast === 'function') showFloatToast(msg, 6200);
      showJobsMsg(msg, 6500);
    } else {
      showJobsMsg(L('已用相同创意重新发起任务，正在生成全新提示词…', 'Rerunning with the same brief and a fresh prompt…'), 5000);
    }
    rememberJobs([r.job]); setWorkKind(k, true);
    if (filters[k] === 'done') filters[k] = 'all';
    pages[k] = 1; boardManual = null;
    watchJob(r.job, true);
    await refresh();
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

function buildJobCard(j, cardIdx = 99) {
  const isImage = jobKind(j) === 'image';
  const failed = isFailedState(j.state);
  const expanded = openShotJobs.has(j.id);
  const card = tx('div', '', 'job' + (expanded ? ' isExpanded' : '') + (failed ? ' isFailed' : ''));
  card.dataset.jobId = j.id;
  if (typeof jobCardStructSig === 'function') card.dataset.structSig = jobCardStructSig(j);

  const fullTitle = j.brief || j.prompt || L('未命名创意', 'Untitled Brief');
  const watchTop = tx('div', '', 'drWatchTop');
  const thumbBtn = tx('button', '', 'drWatchThumb');
  thumbBtn.type = 'button';
  thumbBtn.setAttribute('aria-label', isImage ? L('查看图片', 'View image') : L('播放视频', 'Play video'));
  if (j.state === 'done' && j.media_ready) {
    const im = document.createElement('img');
    im.src = thumbUrl(j, 'sm');
    im.loading = cardIdx < 4 ? 'eager' : 'lazy';
    if (cardIdx < 4) im.fetchPriority = 'high';
    im.decoding = 'async';
    im.alt = '';
    im.onerror = () => {
      if (im.dataset.fb) return;
      im.dataset.fb = '1';
      if (isImage) im.src = mediaUrl(j);
      else im.remove();
    };
    thumbBtn.append(im);
    thumbBtn.onclick = () => openPreview(j);
    bindHoverWarm(thumbBtn, j);
  } else {
    thumbBtn.append(svgIcon(isImage ? 'image' : 'film', 18));
    thumbBtn.disabled = true;
  }

  const info = tx('div', '', 'drWatchInfo');
  const promptEl = tx('p', fullTitle, 'jobPrompt' + (openPromptJobs.has(j.id) ? ' isOpen' : ''));
  promptEl.title = L('点击展开或收起完整提示词', 'Click to expand or collapse full prompt');
  promptEl.onclick = () => {
    if (openPromptJobs.has(j.id)) openPromptJobs.delete(j.id);
    else openPromptJobs.add(j.id);
    promptEl.classList.toggle('isOpen');
  };

  const head = tx('div', '', 'jobHead');
  const pill = tx('span', j.recovering ? L('自动恢复', 'Recovering') : stateLabel(j.state), 'pill');
  pill.dataset.state = j.recovering ? 'queued' : j.state;
  head.append(pill, tx('span', detailDate(j.created), 'jobTime'));

  const metaRow = tx('div', '', 'jobMetaRow');
  if (!isImage && j.parent) metaRow.append(tx('span', L('续拍', 'Sequel'), 'seqBadge'));
  const specs = tx('span', '', 'specGroup');
  const modelRaw = isImage
    ? ((j.renderer === 'flow' || j.renderer === 'refine_gpu') ? j.gpu : '')
    : ((j.renderer === 'flow' || j.renderer === 'refine_gpu')
        ? (j.gpu || flowInfo?.video || '')
        : (j.quality === 'hd_fast' ? 'H3 · 768p' : j.quality === 'fast' ? 'H3 · 448p' : j.quality === 'hd' ? 'H3 · 768p' : 'H3'));
  const specItems = isImage
    ? [aspectLabel(inferAspectFromJob(j), 'image')]
    : [
        L((j.total_seconds || j.seconds) + ' 秒', (j.total_seconds || j.seconds) + 's'),
        j.shots?.length ? L(j.shots.length + ' 镜', j.shots.length + (j.shots.length === 1 ? ' shot' : ' shots')) : '',
        aspectLabel(inferAspectFromJob(j), 'video'),
        j.precision === 'bf16' ? 'BF16' : ''
      ].filter(Boolean);
  for (const item of specItems) specs.append(tx('span', item, 'spec'));
  const modelChip = modelBadgeEl(modelRaw, 'spec');
  if (modelChip) specs.append(modelChip);
  metaRow.append(specs);
  const qaChip = qaBadgeEl(j);
  if (qaChip) metaRow.append(qaChip);

  info.append(promptEl, head);
  watchTop.append(thumbBtn, info);
  card.append(watchTop, metaRow);

  const segs = (j.shots || []).map(x => x.seconds).filter(n => n > 0);
  if (j.renderer === 'flow' && flowInfo?.online && !/^(?:Gemini|Vertex)\s*AI?/.test(j.gpu || '') && !isImage && j.credits > 0 && (j.state === 'queued' || j.state === 'running')) {
    const n10 = segs.filter(n => n <= 10).length;
    card.append(tx('p', L(
      `预计消耗约 ${j.credits} 积分 · ${segs.length} 段（${[n10 ? n10 + '×10 秒' : '', segs.length - n10 ? segs.length - n10 + '×15 秒' : ''].filter(Boolean).join(' + ')}）`,
      `Est. ~${j.credits} credits · ${segs.length} ${segs.length === 1 ? 'clip' : 'clips'} (${[n10 ? n10 + '×10s' : '', segs.length - n10 ? segs.length - n10 + '×15s' : ''].filter(Boolean).join(' + ')})`
    ), 'statusLine'));
  }
  if (j.frame || j.refs) {
    card.append(tx('p', isImage
      ? L(`图生图 · ${j.refs} 张参考图`, `Image-to-Image · ${j.refs} refs`)
      : (j.frame ? L('图生视频 · 首帧图', 'Image-to-Video · First frame') : L(`参考图生视频 · ${j.refs} 张参考图`, `Ref-to-Video · ${j.refs} refs`)), 'statusLine'));
  }
  const sNote = safetyJobNote.get(j.id);
  if (sNote && (sNote.diagnosis || sNote.summary)) {
    const sLine = [sNote.diagnosis ? L(`第 ${sNote.attempt} 次反思：${sNote.diagnosis}`, `Reflection #${sNote.attempt}: ${sNote.diagnosis}`) : '', sNote.summary ? L(`已改：${sNote.summary}`, `Fix: ${sNote.summary}`) : ''].filter(Boolean).join(' · ');
    card.append(tx('p', sLine, 'statusLine'));
  }
  for (const rawLine of String(j.note || '').split('\n').filter(Boolean)) {
    if (j.state !== 'failed' && (/^Flow\s*(?:正忙|不可用|未登录|未启用|未响应)/i.test(rawLine) || /并行走.*API/i.test(rawLine))) continue;
    const line = cleanUserStatus(rawLine, { forNote: true });
    if (!line) continue;
    card.append(tx('p', line, 'statusLine' + (/回退|切换|改用|跳变|未能|审核|繁忙|失败|switch|fallback|jump|blocked|busy|failed|policy/i.test(line) ? ' statusWarn' : '')));
  }

  if (j.preparation?.length && !j.sampling?.length && j.state !== 'planning') {
    preparationDetail(j.preparation, card);
  } else {
    const live = buildLiveBox(j);
    if (live) card.append(live);
  }

  if (expanded && j.shots?.length) {
    const shotBox = tx('div', '', 'jobShots');
    if (j.shots_slim) { shotBox.append(tx('p', L('正在加载分镜详情…', 'Loading shot details…'), 'statusLine')); if (typeof hydrateJobShots === 'function') hydrateJobShots(j); }
    else renderShotRows(shotBox, j.shots, isImage, j.state === 'planning');
    card.append(shotBox);
  }

  const actions = tx('div', '', 'jobActions');
  const secSheetItems = [];

  if (j.state === 'done') {
    if (j.media_ready) {
      const pb = isImage
        ? tx('button', L('查看', 'View'), 'actBtn actPrimary')
        : iconBtn('play', L('播放', 'Play'), 'actBtn actPrimary', 14);
      pb.type = 'button';
      pb.onclick = () => openPreview(j);
      if (!isImage) bindHoverWarm(pb, j);
      actions.append(pb);
    }

    if (typeof refineBtnForJob === 'function') {
      const refBtn = refineBtnForJob(j);
      if (refBtn) actions.append(refBtn);
    }

    const busy = rerunningJobs.has(j.id);
    const rb = tx('button', '', 'actBtn iconOnlyBtn jobSecAct' + (busy ? ' isSpin' : ''));
    rb.type = 'button';
    rb.disabled = busy;
    rb.title = L('重新生成（新提示词）', 'Rerun with a fresh prompt');
    rb.setAttribute('aria-label', L('重试', 'Retry'));
    rb.append(svgIcon('refresh', 14));
    rb.onclick = () => rerunJob(j);
    actions.append(rb);
    secSheetItems.push({ label: L('重新生成（新提示词）', 'Rerun with Fresh Prompt'), icon: 'refresh', disabled: busy, onSelect: () => rerunJob(j) });

    if (isImage && j.media_ready) {
      const useRef = tx('button', L('设为参考', 'Use as Ref'), 'actBtn jobSecAct');
      useRef.type = 'button';
      useRef.title = L('加入当前主题素材图，用于发散创意、图生图或图生视频', 'Add to current project references');
      useRef.onclick = () => addRefFromJob(j);
      actions.append(useRef);
      secSheetItems.push({ label: L('设为当前主题参考图', 'Use as Project Reference'), icon: 'image', onSelect: () => addRefFromJob(j) });

      if ((currentTopic().directions || []).length) {
        const pinBtn = tx('button', L('挂入方向', 'Attach'), 'actBtn jobSecAct');
        pinBtn.type = 'button';
        pinBtn.title = L('把这张图挂进当前创意方向卡里', 'Attach this frame to the active creative angle');
        pinBtn.onclick = () => attachImageJobToDirection(j);
        actions.append(pinBtn);
        secSheetItems.push({ label: L('挂入当前创意方向', 'Attach to Active Angle'), icon: 'plus', onSelect: () => attachImageJobToDirection(j) });
      }
    }

    if (!isImage && j.media_ready) {
      const runSequel = () => {
        setStudioMode('direct');
        if ($('prompt').value.trim() && $('prompt').value !== j.brief && !confirm(L('当前输入框已有内容，要清空并从这条成片结尾续拍吗？', 'Clear current input and continue from the end of this video?'))) return;
        creationKind = 'video';
        setWorkKind('video', true);
        paintMode();
        parentId = j.id;
        $('prompt').value = '';
        paintReply();
        changed();
        showFormMsg(L('写下接下来发生什么，所选时长为新增片段长度。', 'Describe what happens next. Selected duration sets the new segment length.'));
        $('prompt').scrollIntoView({ behavior: 'smooth', block: 'center' });
        $('prompt').focus();
      };
      const seq = tx('button', L('续拍', 'Extend'), 'actBtn jobSecAct');
      seq.type = 'button';
      seq.onclick = runSequel;
      actions.append(seq);
      secSheetItems.push({ label: L('从结尾续拍下一段', 'Extend Video Sequel'), icon: 'film', onSelect: runSequel });
      if (typeof lastFrameBtnForJob === 'function') {
        const lfBtn = lastFrameBtnForJob(j);
        if (lfBtn) actions.append(lfBtn);
        secSheetItems.push({ label: L('提取尾帧设为参考图', 'Grab Last Frame as Ref'), icon: 'image', onSelect: () => grabLastFrameAsRef(j) });
      }
    }
  }

  if (failed) {
    const busy = rerunningJobs.has(j.id);
    const isSafetyFail = typeof classifySafetyBlock === 'function' && Boolean(classifySafetyBlock(j.message));
    const rb = isSafetyFail
      ? iconBtn('refresh', busy ? L('改写中…', 'Rewriting…') : L('反思改写重试', 'Reflect & Retry'), 'actBtn actPrimary' + (busy ? ' isSpin' : ''), 14)
      : tx('button', '', 'actBtn iconOnlyBtn' + (busy ? ' isSpin' : ''));
    rb.type = 'button';
    rb.disabled = busy;
    if (!isSafetyFail) {
      rb.title = L('重试', 'Retry');
      rb.setAttribute('aria-label', L('重试', 'Retry'));
      rb.append(svgIcon('refresh', 14));
    } else {
      rb.title = L('反思安全拦截原因、改写提示词并重试', 'Reflect on safety block, rewrite prompt, and retry');
    }
    rb.onclick = () => rerunJob(j);
    actions.append(rb);

    const retry = tx('button', L('修改创意', 'Edit Brief'), 'actBtn jobSecAct');
    retry.type = 'button';
    retry.onclick = () => fillComposerFromJob(j);
    actions.append(retry);
    secSheetItems.push({ label: L('修改创意后重新生成', 'Edit Brief & Retry'), icon: 'edit', onSelect: () => fillComposerFromJob(j) });
  }

  if (j.shots?.length) {
    const toggleShots = () => {
      if (openShotJobs.has(j.id)) openShotJobs.delete(j.id);
      else openShotJobs.add(j.id);
      renderJobs();
    };
    const btnText = isImage
      ? (expanded ? L('收起', 'Hide') : L('描述', 'Prompt'))
      : (expanded ? L('收起', 'Hide') : L(`分镜(${j.shots.length})`, `Shots (${j.shots.length})`));
    const sb = tx('button', btnText, 'actBtn jobSecAct');
    sb.type = 'button';
    sb.onclick = toggleShots;
    actions.append(sb);
    secSheetItems.push({
      label: expanded ? L('收起分镜 / 描述', 'Hide Shots / Prompt') : (isImage ? L('查看画面描述', 'View Prompt') : L(`查看分镜表 (${j.shots.length})`, `View Storyboard (${j.shots.length})`)),
      icon: 'list',
      onSelect: toggleShots
    });

    const toTopic = tx('button', L('发散', 'Pitch'), 'actBtn jobSecAct');
    toTopic.type = 'button';
    toTopic.onclick = () => startTopicFromJob(j);
    actions.append(toTopic);
    secSheetItems.push({ label: L('以此新建发散提案', 'Start New Pitch from This'), icon: 'sparkles', onSelect: () => startTopicFromJob(j) });
  }

  if (j.state === 'queued') {
    const cancelBtn = tx('button', L('取消排队', 'Cancel'), 'actBtn');
    cancelBtn.type = 'button';
    cancelBtn.onclick = async () => {
      try {
        const tok = j.watch_token || jobToken(j.id);
        await api('cancel', { id: j.id, ...(tok ? { watch_token: tok } : {}) });
        await refresh();
      } catch (e) {
        showJobsMsg(formatUserError(e, '取消任务失败，请重试。', 'Could not cancel task. Please retry.'));
      }
    };
    actions.append(cancelBtn);
  }

  const tok = j.watch_token || jobToken(j.id);
  if (tok) {
    const copyShare = async lkBtn => {
      const url = location.origin + location.pathname + '#job=' + j.id + '.' + tok;
      if (await copyPlainText(url)) {
        copiedJobId = j.id;
        if (lkBtn) {
          setIconLabel(lkBtn, 'check', L('已复制', 'Copied'), 14);
          setTimeout(() => {
            if (copiedJobId === j.id) copiedJobId = '';
            lkBtn.textContent = L('分享', 'Share');
          }, 1600);
        } else if (typeof showFloatToast === 'function') {
          showFloatToast(L('已复制分享链接', 'Share link copied'), 2000);
        }
      } else {
        showJobsMsg(L('分享链接：', 'Share link: ') + url, 8000);
      }
    };
    const lk = copiedJobId === j.id
      ? iconBtn('check', L('已复制', 'Copied'), 'actBtn actSubtle jobSecAct', 14)
      : tx('button', L('分享', 'Share'), 'actBtn actSubtle jobSecAct');
    lk.type = 'button';
    lk.onclick = () => copyShare(lk);
    actions.append(lk);
    secSheetItems.push({ label: L('复制分享链接', 'Copy Share Link'), icon: 'share', onSelect: () => copyShare(null) });
  }

  if (typeof archiveBtnForJob === 'function') { const ab = archiveBtnForJob(j); if (ab) { actions.append(ab); secSheetItems.push({ label: L('归档隐藏（可恢复）', 'Archive (restorable)'), icon: 'archive', onSelect: () => archiveJob(j, true) }); } }

  if (secSheetItems.length && typeof openActionSheet === 'function') {
    const moreBtn = tx('button', '', 'actBtn iconOnlyBtn jobMoreBtn');
    moreBtn.type = 'button';
    moreBtn.title = L('更多操作', 'More actions');
    moreBtn.setAttribute('aria-label', moreBtn.title);
    moreBtn.append(svgIcon('more', 16));
    moreBtn.onclick = () => openActionSheet({
      title: fullTitle.slice(0, 32),
      subtitle: `${stateLabel(j.state)} · ${detailDate(j.created)}`,
      items: secSheetItems
    });
    actions.append(moreBtn);
  }

  if (actions.childElementCount) card.append(actions);
  if (typeof decorateCardForBatch === 'function') decorateCardForBatch(card, j);
  return card;
}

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
  updateFilterTabs(activeDone, baseCounts);

  const seen = activeDone.filter(j => curFilter === 'all' || (curFilter === 'active' ? isActiveState(j.state) : j.state === 'done'));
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
  if (page === 1 && !isImageView && typeof scheduleTopPreviewPrewarm === 'function') scheduleTopPreviewPrewarm(pageItems);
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

function notifyNewlyFailedJobs(nextJobs, silent = false) {
  let latestFail = null;
  for (const j of nextJobs || []) {
    if (!j?.id) continue;
    const prev = seenJobStates.get(j.id);
    if (!silent && prev && isActiveState(prev) && j.state === 'failed') {
      latestFail = j;
    }
    seenJobStates.set(j.id, j.state);
  }
  if (latestFail) {
    openFailedSections.add(jobKind(latestFail));
    if (typeof showFloatToast === 'function') {
      const label = jobKind(latestFail) === 'image' ? L('概念图', 'Image') : L('动态样片', 'Video');
      showFloatToast(`${label}：${cleanUserStatus(latestFail.message) || L('生成未完成，请重试。', 'Generation failed.')}`, 6500);
    }
  }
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
    const owner = role === 'owner';
    jobTotals = d.job_totals || null;
    if (typeof serverPaged !== 'undefined') {
      serverPaged = Boolean(d.paged);
      jobCounts = d.job_counts || null;
    }
    if (typeof archivedCount !== 'undefined') { archivedCount = Number(d.archived_count) || 0; if (typeof syncArchiveEntryBtn === 'function') syncArchiveEntryBtn(); }
    rememberJobs(d.jobs || []);
    jobs = owner ? (d.jobs || []) : await recoverGuestJobs(d.jobs || []);
    if (typeof applyHydratedShots === 'function') applyHydratedShots(jobs);
    if (typeof cacheJobs === 'function') { cacheJobs(jobs); cacheJobs(d.pinned_jobs); cacheJobs(d.recent_failed); }
    rememberJobs([...jobs, ...(d.pinned_jobs || [])]);
    notifyNewlyFailedJobs([...jobs, ...(d.recent_failed || [])], first);

    const w = d.worker || {};
    onlineModes = d.online_modes || null;
    flowInfo = d.flow || null;
    paintMode();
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
    if (!first && typeof invalidateRemoteLibrary === 'function') {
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
