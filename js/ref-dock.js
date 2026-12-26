'use strict';

// ---------- Safe Reference Dock (Drag-Reorder + Corner Delete + Live Aspect Crop Preview) & Editable Live Shot Rows (clean90) ----------
let activeRefPop = null;
let dragRefIdx = -1;

function closeRefPreviewPopover() {
  if (!activeRefPop) return;
  const { el, cleanup } = activeRefPop;
  activeRefPop = null;
  if (typeof cleanup === 'function') cleanup();
  if (el && el.parentNode) el.remove();
}

function reorderRefs(fromIdx, toIdx) {
  const list = currentTopic()?.refs || [];
  if (fromIdx < 0 || toIdx < 0 || fromIdx >= list.length || toIdx >= list.length || fromIdx === toIdx) return;
  const [moved] = list.splice(fromIdx, 1);
  list.splice(toIdx, 0, moved);
  paintRefs();
  paintMode();
  renderTopicTray();
  changed();
}

function removeRefAt(idx) {
  const list = currentTopic()?.refs || [];
  if (idx < 0 || idx >= list.length) return;
  closeRefPreviewPopover();
  list.splice(idx, 1);
  paintRefs();
  paintMode();
  renderTopicTray();
  changed();
}

function aspectRatioSpec() {
  const a = typeof imageAspect !== 'undefined' ? imageAspect : 'auto';
  if (a === 'portrait') return { css: '9 / 16', label: '9:16' };
  if (a === 'square') return { css: '1 / 1', label: '1:1' };
  if (a === 'landscape') return { css: '16 / 9', label: '16:9' };
  return { css: '16 / 9', label: L('自动 · 16:9', 'Auto · 16:9') };
}

function openRefPreviewPopover(anchor, idx) {
  const list = currentTopic()?.refs || [];
  const item = list[idx];
  if (!item || !anchor) return;
  if (activeRefPop && activeRefPop.idx === idx) {
    closeRefPreviewPopover();
    return;
  }
  closeRefPreviewPopover();
  const pop = tx('div', '', 'fmPopoverMenu refCropPop');
  pop.setAttribute('role', 'dialog');
  pop.setAttribute('aria-label', L(`参考图 ${idx + 1} 构图预览`, `Reference #${idx + 1} Framing Preview`));

  const head = tx('div', '', 'refCropHead');
  const roleTag = idx === 0
    ? L('槽位 1 · 首帧主参考', 'Slot 1 · Primary Anchor')
    : L(`槽位 ${idx + 1} · 辅助参考`, `Slot ${idx + 1} · Secondary Ref`);
  head.append(tx('strong', roleTag));
  const spec = aspectRatioSpec();
  head.append(tx('span', spec.label, 'micro'));
  pop.append(head);

  const stage = tx('div', '', 'refCropStage');
  if (item.thumb) {
    const im = document.createElement('img');
    im.src = item.thumb;
    im.alt = roleTag;
    stage.append(im);
  }
  const frame = tx('div', '', 'refCropFrame');
  frame.style.aspectRatio = spec.css;
  frame.append(tx('span', spec.label, 'refCropTag'));
  stage.append(frame);
  pop.append(stage);

  const acts = tx('div', '', 'refCropActs');
  if (idx > 0) {
    const pinBtn = tx('button', L('设为首帧 #1', 'Pin as #1'), 'actBtn actPrimary');
    pinBtn.type = 'button';
    pinBtn.onclick = () => {
      closeRefPreviewPopover();
      reorderRefs(idx, 0);
      if (typeof showFloatToast === 'function') showFloatToast(L('已置顶为槽位 1 首帧主参考', 'Pinned to Slot 1 as primary anchor'), 2400);
    };
    acts.append(pinBtn);
  }
  if (list.length > 1) {
    if (idx > 0) {
      const leftBtn = tx('button', L('前移', 'Left'), 'actBtn');
      leftBtn.type = 'button';
      leftBtn.onclick = () => { closeRefPreviewPopover(); reorderRefs(idx, idx - 1); };
      acts.append(leftBtn);
    }
    if (idx < list.length - 1) {
      const rightBtn = tx('button', L('后移', 'Right'), 'actBtn');
      rightBtn.type = 'button';
      rightBtn.onclick = () => { closeRefPreviewPopover(); reorderRefs(idx, idx + 1); };
      acts.append(rightBtn);
    }
  }
  const delBtn = tx('button', L('移除', 'Remove'), 'actBtn refCropDel');
  delBtn.type = 'button';
  delBtn.onclick = () => removeRefAt(idx);
  acts.append(delBtn);
  pop.append(acts);

  document.body.append(pop);
  const r = anchor.getBoundingClientRect();
  const pw = Math.max(236, pop.offsetWidth || 244);
  const ph = pop.offsetHeight || 220;
  const left = Math.max(12, Math.min(window.innerWidth - pw - 12, r.left));
  const top = r.bottom + ph + 10 > window.innerHeight ? Math.max(12, r.top - ph - 8) : r.bottom + 8;
  pop.style.left = left + 'px';
  pop.style.top = top + 'px';

  const onClick = e => {
    if (pop.contains(e.target) || anchor.contains(e.target)) return;
    closeRefPreviewPopover();
  };
  const onKey = e => { if (e.key === 'Escape') closeRefPreviewPopover(); };
  setTimeout(() => {
    document.addEventListener('click', onClick, true);
    document.addEventListener('keydown', onKey, true);
  }, 0);
  activeRefPop = {
    el: pop,
    idx,
    cleanup: () => {
      document.removeEventListener('click', onClick, true);
      document.removeEventListener('keydown', onKey, true);
    }
  };
}

function paintRefs() {
  const box = $('refThumbs');
  if (!box) return;
  const list = currentTopic().refs || [];
  box.replaceChildren(...list.map((r, i) => {
    const wrap = tx('div', '', 'refCard' + (i === 0 ? ' isPrimary' : ''));
    wrap.draggable = list.length > 1;
    wrap.dataset.refIdx = String(i);
    wrap.title = list.length > 1
      ? L('点击预览画幅裁切，拖拽可调换顺序（槽位 1 为首帧主参考）', 'Click to inspect framing; drag to reorder (Slot 1 is primary anchor)')
      : L('点击预览画幅裁切（槽位 1 为首帧主参考）', 'Click to inspect framing (Slot 1 is primary anchor)');

    const bodyBtn = tx('button', '', 'refCardBtn');
    bodyBtn.type = 'button';
    bodyBtn.setAttribute('aria-label', L(`查看参考图 ${i + 1}`, `Inspect reference ${i + 1}`));
    if (r.thumb) {
      const im = document.createElement('img');
      im.src = r.thumb;
      im.alt = L('参考图 ', 'Reference ') + (i + 1);
      im.draggable = false;
      bodyBtn.append(im);
    } else {
      bodyBtn.append(tx('span', `#${i + 1}`, 'micro'));
    }
    bodyBtn.onclick = e => {
      e.stopPropagation();
      openRefPreviewPopover(wrap, i);
    };

    const badge = tx('span', i === 0 ? L('首帧', 'MAIN') : String(i + 1), 'refSlotBadge' + (i === 0 ? ' isPrimary' : ''));
    const del = tx('button', '×', 'refCardDel');
    del.type = 'button';
    del.title = L('移除这张参考图', 'Remove reference image');
    del.setAttribute('aria-label', L(`移除参考图 ${i + 1}`, `Remove reference ${i + 1}`));
    del.onclick = e => {
      e.stopPropagation();
      removeRefAt(i);
    };

    wrap.addEventListener('dragstart', e => {
      dragRefIdx = i;
      wrap.classList.add('isDragging');
      if (e.dataTransfer) {
        e.dataTransfer.effectAllowed = 'move';
        try { e.dataTransfer.setData('text/plain', String(i)); } catch {}
      }
    });
    wrap.addEventListener('dragend', () => {
      dragRefIdx = -1;
      wrap.classList.remove('isDragging');
      for (const el of box.querySelectorAll('.refCard.isDropTarget')) el.classList.remove('isDropTarget');
    });
    wrap.addEventListener('dragover', e => {
      if (dragRefIdx < 0 || dragRefIdx === i) return;
      e.preventDefault();
      wrap.classList.add('isDropTarget');
    });
    wrap.addEventListener('dragleave', () => wrap.classList.remove('isDropTarget'));
    wrap.addEventListener('drop', e => {
      if (dragRefIdx < 0 || dragRefIdx === i) return;
      e.preventDefault();
      e.stopPropagation();
      wrap.classList.remove('isDropTarget');
      const from = dragRefIdx;
      dragRefIdx = -1;
      reorderRefs(from, i);
    });

    wrap.append(bodyBtn, badge, del);
    return wrap;
  }));
}

// ---------- Inline Editable Direct-Job Shot Board (#boardCard) ----------
function renderEditableShotRows(container, list, curJob, isImage = false, writing = false) {
  if (writing || isImage || !curJob || !Array.isArray(list) || !list.length) {
    renderShotRows(container, list, isImage, writing);
    return;
  }
  const drafts = list.map(sh => ({
    prompt: String(sh.prompt || ''),
    seconds: Number(sh.seconds) || 10,
    ...(sh.cut ? { cut: true } : {})
  }));
  let dirty = false;
  container.replaceChildren();

  const bar = tx('div', '', 'boardEditBar');
  const sumSpan = tx('span', '', 'micro');
  const resubmitBtn = tx('button', L('按修改分镜重生成', 'Regenerate Edited Shots'), 'actBtn actPrimary');
  resubmitBtn.type = 'button';
  resubmitBtn.hidden = true;
  const syncBar = () => {
    const total = drafts.reduce((a, b) => a + (Number(b.seconds) || 0), 0);
    sumSpan.textContent = L(`点击任一镜文案或时长可直接微调 · 合计 ${total} 秒`, `Click any prompt or duration to edit inline · Total ${total}s`);
    resubmitBtn.hidden = !dirty;
  };
  resubmitBtn.onclick = async () => {
    const total = drafts.reduce((a, b) => a + (Number(b.seconds) || 0), 0);
    if (total < 5 || total > 120) {
      showFormMsg(L('各镜时长之和需在 5–120 秒之间。', 'Total duration must be between 5 and 120 seconds.'), 4000);
      return;
    }
    resubmitBtn.disabled = true;
    resubmitBtn.textContent = L('正在提交…', 'Submitting…');
    try {
      const r = await api('create', {
        prompt: curJob.brief || curJob.prompt || drafts[0].prompt,
        kind: 'video',
        engine: activeEngine(),
        aspect: curJob.aspect || 'landscape',
        precision: modelMode,
        quality: videoQuality,
        seconds: total,
        shots: drafts,
        request_id: crypto.randomUUID()
      });
      if (r?.job) {
        rememberJobs([r.job]);
        if (Array.isArray(jobs) && !jobs.some(x => x.id === r.job.id)) jobs.unshift(r.job);
        renderJobs();
        watchJob(r.job, true);
        showFormMsg(L('已按修改后的分镜重新提交生成。', 'Submitted regenerated job with edited shots.'), 3800);
      }
    } catch (e) {
      showFormMsg(formatUserError(e, '重提交失败，请检查分镜配置后重试。', 'Could not resubmit edited shots.'), 4500);
    } finally {
      resubmitBtn.disabled = false;
      resubmitBtn.textContent = L('按修改分镜重生成', 'Regenerate Edited Shots');
    }
  };
  bar.append(sumSpan, resubmitBtn);
  container.append(bar);

  drafts.forEach((sh, i) => {
    const n = tx('div', '', 'shot isEditable');
    const box = tx('div', '');
    const head = tx('div', '', 'shotHead');
    head.append(tx('label', L(`分镜 ${i + 1}`, `Shot ${i + 1}`)));
    const secBtn = tx('button', `${sh.seconds}s`, 'shotDurPill');
    secBtn.type = 'button';
    secBtn.title = L('点击切换该镜时长（5s / 10s / 15s）', 'Click to cycle shot duration (5s / 10s / 15s)');
    secBtn.onclick = () => {
      const cycle = [5, 10, 15];
      const next = cycle[(cycle.indexOf(sh.seconds) + 1) % cycle.length];
      sh.seconds = next;
      secBtn.textContent = `${next}s`;
      dirty = true;
      syncBar();
    };
    head.append(secBtn);
    if (sh.prompt) head.append(makeCopyIconBtn(() => sh.prompt, L(`分镜 ${i + 1}`, `Shot ${i + 1}`), 13));
    const ta = document.createElement('textarea');
    ta.className = 'shotInlineInput';
    ta.rows = 2;
    ta.value = sh.prompt;
    ta.setAttribute('aria-label', L(`编辑分镜 ${i + 1} 提示词`, `Edit shot ${i + 1} prompt`));
    ta.oninput = () => {
      sh.prompt = ta.value;
      dirty = true;
      syncBar();
    };
    box.append(head, ta);
    n.append(tx('span', String(i + 1).padStart(2, '0')), box);
    container.append(n);
  });
  syncBar();
}
