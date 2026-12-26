'use strict';

// ---------- Lightweight Zero-Build State Bus + Job Card Module (clean89) ----------
window.FeimuStore = window.FeimuStore || (() => {
  const state = { packagerEnabled: false, packagerStatus: null };
  const listeners = new Map();
  return {
    get(key) { return state[key]; },
    set(key, val) {
      const prev = state[key];
      state[key] = val;
      if (prev !== val) this.emit(key, val, prev);
    },
    on(event, fn) {
      if (!listeners.has(event)) listeners.set(event, new Set());
      listeners.get(event).add(fn);
      return () => listeners.get(event)?.delete(fn);
    },
    emit(event, val, prev) {
      const set = listeners.get(event);
      if (!set) return;
      for (const fn of [...set]) {
        try { fn(val, prev); } catch {}
      }
    }
  };
})();

// ---------- 4-Stage Multi-Modal Progress Stepper ----------
function jobStageIndex(j) {
  if (!j) return 0;
  if (Number.isInteger(j.telemetry?.stage_index)) return j.telemetry.stage_index;
  if (j.state === 'planning') return 0;
  if (j.state === 'queued') return 1;
  if (j.state === 'running') return 2;
  if (j.state === 'done' && !j.media_ready) return 3;
  return 4;
}

function buildJobStepper(j) {
  const idx = jobStageIndex(j);
  const isImg = jobKind(j) === 'image';
  const labels = isImg
    ? [L('策划', 'Plan'), L('排队', 'Queue'), L('绘图中', 'Render'), L('入库', 'Save')]
    : [L('分镜', 'Plan'), L('排队', 'Queue'), L('渲染', 'Render'), L('合成', 'Finish')];
  const nav = tx('div', '', 'jobStepper');
  nav.setAttribute('aria-label', L('生成阶段进度', 'Generation pipeline stages'));
  labels.forEach((lbl, i) => {
    const step = tx('span', '', 'jobStep' + (i < idx ? ' isDone' : i === idx ? ' isCurrent' : ''));
    const dot = tx('i', '', 'jobStepDot');
    dot.setAttribute('aria-hidden', 'true');
    step.append(dot, tx('em', lbl));
    nav.append(step);
  });
  return nav;
}

// ---------- Structured Failure Classification & Recovery Box ----------
function classifyFailureCard(j) {
  const raw = String(j?.message || '');
  const tel = j?.telemetry || {};
  const nowSec = Date.now() / 1000 + (typeof serverClockOffset === 'number' ? serverClockOffset : 0);
  const blockedUntil = Number(tel.retry_blocked_until || j?.retry_blocked_until || 0);
  const coolingUntil = Number(tel.cooling_until || flowInfo?.cooling_until || 0);
  const blocked = Boolean(
    tel.retry_class === 'unconfirmed' ||
    (blockedUntil && blockedUntil > nowSec) ||
    /上次生成结果还未确认|同一素材已有未确认|结果待核对|网页接管未完成.*(?:no-match|uncertain)/i.test(raw)
  );
  if (blocked) {
    const cd = (blockedUntil > nowSec && typeof fmtCountdown === 'function') ? fmtCountdown(blockedUntil) : '';
    return {
      code: 'unconfirmed',
      tone: 'warn',
      blocked: true,
      badge: cd ? L(`防重核对中 · ${cd}`, `Duplicate Guard · ${cd}`) : L('防重核对中', 'Duplicate Guard'),
      hint: cd
        ? L(`原单结果待核实，预计约 ${cd} 后自动解锁，避免重复扣费。`, `Original result pending verification; unlocks in ~${cd} to avoid double-charging.`)
        : L('原单结果待核实，暂暂停重试以避免重复扣费；确认无成品后将自动解锁。', 'Original result is pending verification; retry is paused to prevent double-charging.'),
      cta: L('原单核对中', 'Verifying'),
      fallbackEngine: ''
    };
  }
  const safetyKind = tel.retry_class === 'safety_prompt'
    ? 'prompt'
    : tel.retry_class === 'safety_output'
      ? 'output'
      : (typeof classifySafetyBlock === 'function' ? classifySafetyBlock(raw) : '');
  if (safetyKind) {
    const guestVideoNoRewrite = typeof role !== 'undefined' && role === 'guest' && jobKind(j) === 'video';
    return {
      code: 'safety',
      tone: 'danger',
      blocked: false,
      guestEditOnly: guestVideoNoRewrite,
      badge: L('内容安全拦截', 'Safety Filter'),
      hint: guestVideoNoRewrite
        ? L('请点「修改创意」调整敏感画面或人物近景描述后再提交。', 'Click "Edit Brief" to adjust sensitive scene terms and submit again.')
        : L('点击下方按钮将自动反思拦截原因、改写敏感描述并重新提交（不重复扣费）。', 'Click below to auto-reflect on the policy trigger, rewrite the prompt, and resubmit.'),
      cta: guestVideoNoRewrite ? L('修改创意重试', 'Edit & Retry') : L('AI 反思改写重试', 'Reflect & Retry'),
      fallbackEngine: ''
    };
  }
  if (tel.retry_class === 'cooldown' || tel.retry_class === 'quota' || /繁忙|额度|排队|队列|429|limit|busy|quota|rate|冷却/i.test(raw)) {
    const cd = (coolingUntil > nowSec && typeof fmtCountdown === 'function') ? fmtCountdown(coolingUntil) : '';
    const fb = tel.fallback_engine || ((!j.frame && !j.refs && jobKind(j) === 'video' && j.renderer === 'flow') ? 'h3' : '');
    return {
      code: cd ? 'cooldown' : 'quota',
      tone: 'warn',
      blocked: false,
      badge: cd ? L(`通道冷却中 · ${cd}`, `Cooling · ${cd}`) : L('通道繁忙', 'Capacity Wait'),
      hint: cd
        ? L(`当前主通道处于冷却期（剩余约 ${cd}），${fb === 'h3' ? '可一键改用 H3 GPU 生成，或等待冷却结束。' : fb === 'api' ? '可一键改用备用视频 API 生成。' : '建议稍后再试。'}`,
            `Primary channel cooling (~${cd} left). ${fb === 'h3' ? 'Switch to H3 GPU in one click or wait.' : fb === 'api' ? 'Switch to backup API in one click.' : 'Please retry shortly.'}`)
        : L('当前云端通道繁忙或限流，可直接重新提交或切换可用通道。', 'Cloud capacity is temporarily busy. Retry directly or switch engine.'),
      cta: L('重新提交', 'Retry Now'),
      fallbackEngine: fb
    };
  }
  return {
    code: 'transient',
    tone: 'danger',
    blocked: false,
    badge: L('渲染中断', 'Render Interrupted'),
    hint: L('可一键用新提示词重试，或点「修改创意」微调后再提交。', 'Retry with a fresh prompt or tweak your brief first.'),
    cta: L('重新生成', 'Retry'),
    fallbackEngine: ''
  };
}

function buildFailureRecoveryBox(j) {
  const info = classifyFailureCard(j);
  const box = tx('div', '', 'jobLive jobFailCard isTone-' + info.tone);
  const top = tx('div', '', 'failHead');
  top.append(tx('span', info.badge, 'failBadge is-' + info.tone));
  const detail = cleanUserStatus(j.message) || L('生成未完成，请重试。', 'Generation failed, please retry.');
  box.append(top, tx('p', detail, 'statusLine statusErr'));
  const sNote = typeof safetyJobNote !== 'undefined' ? safetyJobNote.get(j.id) : null;
  if (sNote && (sNote.diagnosis || sNote.summary)) {
    const diff = tx('div', '', 'failRewritePreview');
    if (sNote.diagnosis) diff.append(tx('span', L(`上次反思：${sNote.diagnosis}`, `Last reflection: ${sNote.diagnosis}`)));
    if (sNote.summary) diff.append(tx('b', L(`改写要点：${sNote.summary}`, `Rewrite: ${sNote.summary}`)));
    box.append(diff);
  }
  box.append(tx('p', info.hint, 'failHint'));
  return box;
}

// ---------- Anchored Desktop Popover Menu (falls back to Mobile Action Sheet) ----------
let activeCardMenu = null;

function closeCardMenu() {
  if (!activeCardMenu) return;
  const { el, btn, cleanup } = activeCardMenu;
  activeCardMenu = null;
  if (btn) btn.setAttribute('aria-expanded', 'false');
  if (typeof cleanup === 'function') cleanup();
  if (el && el.parentNode) el.remove();
}

function openCardMenu(anchorBtn, meta) {
  const items = (meta?.items || []).filter(Boolean);
  if (!items.length) return;
  if (typeof isMobileViewport === 'function' && isMobileViewport()) {
    if (typeof openActionSheet === 'function') openActionSheet(meta);
    return;
  }
  if (activeCardMenu && activeCardMenu.btn === anchorBtn) {
    closeCardMenu();
    return;
  }
  closeCardMenu();
  const menu = tx('div', '', 'fmPopoverMenu');
  menu.setAttribute('role', 'menu');
  menu.setAttribute('aria-label', meta.title || L('更多操作', 'More actions'));
  for (const item of items) {
    const b = tx('button', '', 'fmPopoverItem' + (item.tone === 'danger' ? ' isDanger' : ''));
    b.type = 'button';
    b.setAttribute('role', 'menuitem');
    b.disabled = Boolean(item.disabled);
    if (item.icon) b.append(svgIcon(item.icon, 14));
    b.append(tx('span', item.label));
    b.onclick = e => {
      e.stopPropagation();
      closeCardMenu();
      if (typeof item.onSelect === 'function') item.onSelect();
    };
    menu.append(b);
  }
  document.body.append(menu);
  const r = anchorBtn.getBoundingClientRect();
  const mw = Math.max(188, menu.offsetWidth || 196);
  const mh = menu.offsetHeight || 200;
  const left = Math.max(12, Math.min(window.innerWidth - mw - 12, r.right - mw));
  const showAbove = r.bottom + mh + 10 > window.innerHeight && r.top > mh + 16;
  const top = showAbove ? Math.max(12, r.top - mh - 6) : Math.min(window.innerHeight - mh - 12, r.bottom + 6);
  menu.style.left = left + 'px';
  menu.style.top = top + 'px';
  anchorBtn.setAttribute('aria-expanded', 'true');

  const onDocClick = e => {
    if (menu.contains(e.target) || anchorBtn.contains(e.target)) return;
    closeCardMenu();
  };
  const onKey = e => { if (e.key === 'Escape') closeCardMenu(); };
  const onScroll = () => closeCardMenu();
  setTimeout(() => {
    document.addEventListener('click', onDocClick, true);
    document.addEventListener('keydown', onKey, true);
    window.addEventListener('scroll', onScroll, { passive: true, capture: true });
    window.addEventListener('resize', onScroll, { passive: true });
  }, 0);
  activeCardMenu = {
    el: menu,
    btn: anchorBtn,
    cleanup: () => {
      document.removeEventListener('click', onDocClick, true);
      document.removeEventListener('keydown', onKey, true);
      window.removeEventListener('scroll', onScroll, true);
      window.removeEventListener('resize', onScroll);
    }
  };
}

// ---------- Disciplined Job Card Builder (Max 3 Visible Actions + Overflow Menu) ----------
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
    const lib = $('workLibrary');
    const libVisible = Boolean(lib && !lib.hidden && (typeof studioMode === 'undefined' || studioMode !== 'pitch'));
    const eager = libVisible && cardIdx < 4;
    im.loading = eager ? 'eager' : 'lazy';
    if (eager) im.fetchPriority = 'high';
    im.decoding = 'async';
    im.alt = '';
    im.src = thumbUrl(j, 'sm');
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
  const cardAspect = /^(?:1:1|3:4|4:3|9:16|16:9)$/.test(j.aspect)
    ? j.aspect : aspectLabel(inferAspectFromJob(j), isImage ? 'image' : 'video');
  const specItems = isImage
    ? [cardAspect]
    : [
        L((j.total_seconds || j.seconds) + ' 秒', (j.total_seconds || j.seconds) + 's'),
        j.shots?.length ? L(j.shots.length + ' 镜', j.shots.length + (j.shots.length === 1 ? ' shot' : ' shots')) : '',
        cardAspect,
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
  if (!failed) {
    const sNote = typeof safetyJobNote !== 'undefined' ? safetyJobNote.get(j.id) : null;
    if (sNote && (sNote.diagnosis || sNote.summary)) {
      const sLine = [sNote.diagnosis ? L(`第 ${sNote.attempt} 次反思：${sNote.diagnosis}`, `Reflection #${sNote.attempt}: ${sNote.diagnosis}`) : '', sNote.summary ? L(`已改：${sNote.summary}`, `Fix: ${sNote.summary}`) : ''].filter(Boolean).join(' · ');
      card.append(tx('p', sLine, 'statusLine'));
    }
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
    if (j.shots_slim) {
      shotBox.append(tx('p', L('正在加载分镜详情…', 'Loading shot details…'), 'statusLine'));
      if (typeof hydrateJobShots === 'function') hydrateJobShots(j);
    } else renderShotRows(shotBox, j.shots, isImage, j.state === 'planning');
    card.append(shotBox);
  }

  const actions = tx('div', '', 'jobActions');
  const overflowItems = [];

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
    overflowItems.push({ label: L('重新生成（新提示词）', 'Rerun with Fresh Prompt'), icon: 'refresh', disabled: busy, onSelect: () => rerunJob(j) });
    if (isImage && j.media_ready) {
      overflowItems.push({ label: L('设为当前主题参考图', 'Use as Project Reference'), icon: 'image', onSelect: () => addRefFromJob(j) });
      if ((currentTopic().directions || []).length) {
        overflowItems.push({ label: L('挂入当前创意方向', 'Attach to Active Angle'), icon: 'plus', onSelect: () => attachImageJobToDirection(j) });
      }
    }
    if (!isImage && j.media_ready) {
      overflowItems.push({
        label: L('从结尾续拍下一段', 'Extend Video Sequel'),
        icon: 'film',
        onSelect: () => {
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
        }
      });
      if (typeof grabLastFrameAsRef === 'function') {
        overflowItems.push({ label: L('提取尾帧设为参考图', 'Grab Last Frame as Ref'), icon: 'image', onSelect: () => grabLastFrameAsRef(j) });
      }
    }
  }

  if (failed) {
    const busy = rerunningJobs.has(j.id);
    const fInfo = classifyFailureCard(j);
    if (fInfo.guestEditOnly) {
      const editPrimary = tx('button', fInfo.cta, 'actBtn actPrimary');
      editPrimary.type = 'button';
      editPrimary.onclick = () => fillComposerFromJob(j);
      actions.append(editPrimary);
    } else {
      const rb = iconBtn('refresh', busy ? L('处理中…', 'Working…') : fInfo.cta, 'actBtn actPrimary' + (busy ? ' isSpin' : ''), 14);
      rb.type = 'button';
      rb.disabled = Boolean(busy || fInfo.blocked || j.retry_in_progress);
      rb.onclick = () => rerunJob(j);
      actions.append(rb);

      if (fInfo.fallbackEngine) {
        const fbLabel = fInfo.fallbackEngine === 'h3' ? L('改用 H3 GPU', 'Use H3 GPU') : L('改用备用 API', 'Use Backup API');
        const fbBtn = tx('button', fbLabel, 'actBtn');
        fbBtn.type = 'button';
        fbBtn.disabled = busy;
        fbBtn.onclick = () => rerunJob(j, { engineOverride: fInfo.fallbackEngine });
        actions.append(fbBtn);
        overflowItems.unshift({ label: L('修改创意后再提交', 'Edit Brief First'), icon: 'edit', onSelect: () => fillComposerFromJob(j) });
      } else {
        const editBtn = tx('button', L('修改创意', 'Edit Brief'), 'actBtn');
        editBtn.type = 'button';
        editBtn.onclick = () => fillComposerFromJob(j);
        actions.append(editBtn);
      }
    }
  }

  if (j.shots?.length) {
    const toggleShots = () => {
      if (openShotJobs.has(j.id)) openShotJobs.delete(j.id);
      else openShotJobs.add(j.id);
      renderJobs();
    };
    const shotBtnLabel = isImage
      ? (expanded ? L('收起', 'Hide') : L('描述', 'Prompt'))
      : (expanded ? L('收起', 'Hide') : L(`分镜(${j.shots.length})`, `Shots (${j.shots.length})`));
    if (isActiveState(j.state)) {
      const sb = tx('button', shotBtnLabel, 'actBtn');
      sb.type = 'button';
      sb.onclick = toggleShots;
      actions.append(sb);
    } else {
      overflowItems.push({
        label: expanded ? L('收起分镜 / 描述', 'Hide Shots / Prompt') : (isImage ? L('查看画面描述', 'View Prompt') : L(`查看分镜表 (${j.shots.length})`, `View Storyboard (${j.shots.length})`)),
        icon: 'list',
        onSelect: toggleShots
      });
    }
    overflowItems.push({ label: L('以此新建发散提案', 'Start New Pitch from This'), icon: 'sparkles', onSelect: () => startTopicFromJob(j) });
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
    overflowItems.push({
      label: L('复制分享链接', 'Copy Share Link'),
      icon: 'share',
      onSelect: async () => {
        const url = location.origin + location.pathname + '#job=' + j.id + '.' + tok;
        if (await copyPlainText(url)) {
          copiedJobId = j.id;
          if (typeof showFloatToast === 'function') showFloatToast(L('已复制分享链接', 'Share link copied'), 2000);
        } else {
          showJobsMsg(L('分享链接：', 'Share link: ') + url, 8000);
        }
      }
    });
  }

  if (!isActiveState(j.state) && typeof archiveJob === 'function') {
    overflowItems.push({ label: L('归档隐藏（可恢复）', 'Archive (restorable)'), icon: 'archive', onSelect: () => archiveJob(j, true) });
  }

  if (overflowItems.length) {
    const moreBtn = tx('button', '', 'actBtn iconOnlyBtn jobMoreBtn');
    moreBtn.type = 'button';
    moreBtn.title = L('更多操作', 'More actions');
    moreBtn.setAttribute('aria-label', moreBtn.title);
    moreBtn.setAttribute('aria-haspopup', 'menu');
    moreBtn.setAttribute('aria-expanded', 'false');
    moreBtn.append(svgIcon('more', 16));
    moreBtn.onclick = e => {
      e.stopPropagation();
      openCardMenu(moreBtn, {
        title: fullTitle.slice(0, 32),
        subtitle: `${stateLabel(j.state)} · ${detailDate(j.created)}`,
        items: overflowItems
      });
    };
    actions.append(moreBtn);
  }

  if (actions.childElementCount) card.append(actions);
  if (typeof decorateCardForBatch === 'function') decorateCardForBatch(card, j);
  return card;
}
