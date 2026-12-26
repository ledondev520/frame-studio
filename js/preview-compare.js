'use strict';

// ---------- Preview Any-Frame Scrubber, Clickable QA Pills & Before/After Split-Wipe Comparator (clean90) ----------
let _previewCompareOn = false;

function findComparePair(j) {
  if (!j || !j.id) return null;
  const srcId = j.parent || (j.shots?.[0]?.source_job) || '';
  if (srcId) {
    const parent = findJobById(srcId);
    if (parent && parent.state === 'done' && parent.media_ready && jobKind(parent) === jobKind(j)) {
      return { before: parent, after: j };
    }
  }
  if (typeof jobs !== 'undefined' && Array.isArray(jobs)) {
    const child = jobs.find(x =>
      x && x.id !== j.id && x.state === 'done' && x.media_ready &&
      jobKind(x) === jobKind(j) &&
      (x.parent === j.id || x.shots?.[0]?.source_job === j.id) &&
      (x.refine_mode || x.renderer === 'refine_gpu')
    );
    if (child) return { before: j, after: child };
  }
  return null;
}

function fmtTimecode(sec) {
  const s = Math.max(0, Number(sec) || 0);
  const m = Math.floor(s / 60);
  const rem = s - m * 60;
  return `${String(m).padStart(2, '0')}:${rem < 10 ? '0' : ''}${rem.toFixed(1)}`;
}

function buildSplitCompareEl(beforeSrc, afterSrc, beforeLabel, afterLabel, beforeFb = '', afterFb = '') {
  const wrap = tx('div', '', 'pvSplitWrap');
  wrap.style.setProperty('--wipe', '50%');

  const imgAfter = document.createElement('img');
  imgAfter.className = 'pvSplitImg pvSplitAfter';
  imgAfter.src = afterSrc;
  imgAfter.alt = afterLabel;
  imgAfter.draggable = false;
  if (afterFb) imgAfter.onerror = () => { if (!imgAfter.dataset.fb) { imgAfter.dataset.fb = '1'; imgAfter.src = afterFb; } };

  const beforeClip = tx('div', '', 'pvSplitBeforeClip');
  const imgBefore = document.createElement('img');
  imgBefore.className = 'pvSplitImg pvSplitBefore';
  imgBefore.src = beforeSrc;
  imgBefore.alt = beforeLabel;
  imgBefore.draggable = false;
  if (beforeFb) imgBefore.onerror = () => { if (!imgBefore.dataset.fb) { imgBefore.dataset.fb = '1'; imgBefore.src = beforeFb; } };
  beforeClip.append(imgBefore);

  const divider = tx('div', '', 'pvSplitDivider');
  divider.append(tx('span', '↔', 'pvSplitKnob'));

  const lblL = tx('span', beforeLabel, 'pvSplitBadge isLeft');
  const lblR = tx('span', afterLabel, 'pvSplitBadge isRight');

  const range = document.createElement('input');
  range.type = 'range';
  range.min = '4';
  range.max = '96';
  range.value = '50';
  range.className = 'pvSplitRange';
  range.setAttribute('aria-label', L('拖动对比精修前后画面', 'Drag to compare before and after'));
  const applyPct = pct => {
    const clamped = Math.max(4, Math.min(96, Number(pct) || 50));
    wrap.style.setProperty('--wipe', clamped + '%');
    range.value = String(Math.round(clamped));
  };
  range.oninput = () => applyPct(range.value);

  const setFromClientX = clientX => {
    const rect = wrap.getBoundingClientRect();
    if (!rect.width) return;
    applyPct(((clientX - rect.left) / rect.width) * 100);
  };
  wrap.addEventListener('pointerdown', e => {
    if (e.target === range) return;
    setFromClientX(e.clientX);
  });

  wrap.append(imgAfter, beforeClip, divider, lblL, lblR, range);
  return wrap;
}

async function grabFrameAtAsRef(j, atSec = null, btn = null, fromPreview = false) {
  if (!j || jobKind(j) !== 'video' || !j.media_ready) return;
  if (typeof grabbingLastFrameIds !== 'undefined' && grabbingLastFrameIds.has(j.id)) return;
  const topic = currentTopic();
  if ((topic.refs || []).length >= 7) {
    const msg = L('当前主题参考图已达 7 张上限，请先移除不需要的图', 'Project already has 7 reference images. Remove one first.');
    if (typeof showFloatToast === 'function') showFloatToast(msg, 4200);
    return;
  }
  if (typeof grabbingLastFrameIds !== 'undefined') grabbingLastFrameIds.add(j.id);
  const origTxt = btn ? btn.textContent : '';
  if (btn) btn.disabled = true;
  try {
    const tok = j.watch_token || jobToken(j.id);
    const body = { job_id: j.id, ...(tok ? { watch_token: tok } : {}) };
    if (atSec !== null && Number.isFinite(Number(atSec)) && Number(atSec) >= 0) {
      body.at_sec = Math.round(Number(atSec) * 100) / 100;
    }
    const data = await api('refs/from-job', body);
    topic.refs.push({ id: data.id, thumb: data.thumb_data || thumbUrl(j, 'sm') });
    if (fromPreview && typeof closePreview === 'function') closePreview();
    if (typeof paintRefs === 'function') paintRefs();
    if (typeof paintMode === 'function') paintMode();
    if (typeof renderTopicTray === 'function') renderTopicTray();
    if (typeof changed === 'function') changed();
    const okMsg = body.at_sec !== undefined
      ? L(`已抓取 ${fmtTimecode(body.at_sec)} 帧加入参考图`, `Grabbed frame @ ${fmtTimecode(body.at_sec)} as reference`)
      : L('已提取尾帧加入参考图，可直接接拍下一镜', 'Last frame added to references');
    if (typeof showFloatToast === 'function') showFloatToast(okMsg, 4000);
    if ($('refBox') && !$('refBox').hidden) $('refBox').scrollIntoView({ behavior: 'smooth', block: 'center' });
  } catch (e) {
    const err = formatUserError(e, '提取视频帧失败，请重试。', 'Could not grab video frame. Please retry.');
    if (typeof showFloatToast === 'function') showFloatToast(err, 4500);
  } finally {
    if (typeof grabbingLastFrameIds !== 'undefined') grabbingLastFrameIds.delete(j.id);
    if (btn) {
      btn.disabled = false;
      if (origTxt) btn.textContent = origTxt;
    }
  }
}

function clearPreviewTools() {
  _previewCompareOn = false;
  const old = $('previewToolsDock');
  if (old) old.remove();
  const cmpBtn = $('comparePreviewBtn');
  if (cmpBtn) cmpBtn.remove();
}

function mountPreviewInteractiveTools(j, mediaEl) {
  clearPreviewTools();
  const card = $('preview')?.querySelector('.previewCard');
  const frame = $('frame');
  if (!card || !frame || !j) return;

  const dock = tx('div', '', 'pvToolsDock');
  dock.id = 'previewToolsDock';
  let hasContent = false;

  // 1) Before/After Split-Wipe Compare toggle when a refined pair exists
  const pair = findComparePair(j);
  const headBtns = card.querySelector('.playerHeadBtns');
  if (pair && headBtns) {
    const cmpBtn = tx('button', L('前后对比', 'Compare'), 'pvCompareToggle');
    cmpBtn.id = 'comparePreviewBtn';
    cmpBtn.type = 'button';
    cmpBtn.setAttribute('aria-pressed', 'false');
    cmpBtn.onclick = () => {
      _previewCompareOn = !_previewCompareOn;
      cmpBtn.classList.toggle('isActive', _previewCompareOn);
      cmpBtn.setAttribute('aria-pressed', String(_previewCompareOn));
      if (_previewCompareOn) {
        const isImgB = jobKind(pair.before) === 'image';
        const isImgA = jobKind(pair.after) === 'image';
        const bUrl = thumbUrl(pair.before, 'lg');
        const aUrl = thumbUrl(pair.after, 'lg');
        const bFb = isImgB ? mediaUrl(pair.before) : thumbUrl(pair.before, 'sm');
        const aFb = isImgA ? mediaUrl(pair.after) : thumbUrl(pair.after, 'sm');
        const afterTag = pair.after.refine_res ? pair.after.refine_res.toUpperCase() : L('精修版', 'Refined');
        const cmpEl = buildSplitCompareEl(bUrl, aUrl, L('原版', 'Original'), afterTag, bFb, aFb);
        if (mediaEl) mediaEl.hidden = true;
        frame.append(cmpEl);
      } else {
        frame.querySelector('.pvSplitWrap')?.remove();
        if (mediaEl) mediaEl.hidden = false;
      }
    };
    headBtns.prepend(cmpBtn);
  }

  // 2) Persistent Video Filmstrip Scrubber + Exact-Frame Grabber
  if (jobKind(j) === 'video' && mediaEl && mediaEl.tagName === 'VIDEO') {
    hasContent = true;
    const scrub = tx('div', '', 'pvScrubBar');
    const trackWrap = tx('div', '', 'pvScrubTrackWrap');
    const stripBg = document.createElement('img');
    stripBg.className = 'pvScrubStrip';
    stripBg.src = stripUrl(j);
    stripBg.alt = '';
    stripBg.decoding = 'async';
    stripBg.onerror = () => stripBg.remove();

    const range = document.createElement('input');
    range.type = 'range';
    range.className = 'pvScrubRange';
    range.min = '0';
    range.max = String(Math.max(1, Number(j.total_seconds || j.seconds) || 10));
    range.step = '0.05';
    range.value = '0';
    range.setAttribute('aria-label', L('拖动视频帧时间轴', 'Scrub video timeline'));
    trackWrap.append(stripBg, range);

    const timeEl = tx('span', `00:00.0 / ${fmtTimecode(j.total_seconds || j.seconds || 0)}`, 'pvScrubTime');
    const grabBtn = tx('button', '', 'actBtn pvGrabCurBtn');
    grabBtn.type = 'button';
    grabBtn.append(svgIcon('image', 13), tx('span', L('抓当前帧', 'Grab Frame')));
    grabBtn.title = L('抓取当前暂停/播放时间点的画面加入参考图', 'Grab current video frame as a reference image');

    let dragging = false;
    const syncTime = () => {
      const dur = (Number.isFinite(mediaEl.duration) && mediaEl.duration > 0) ? mediaEl.duration : (Number(j.total_seconds || j.seconds) || 10);
      range.max = String(dur);
      if (!dragging) range.value = String(mediaEl.currentTime || 0);
      timeEl.textContent = `${fmtTimecode(mediaEl.currentTime || 0)} / ${fmtTimecode(dur)}`;
    };
    mediaEl.addEventListener('loadedmetadata', syncTime);
    mediaEl.addEventListener('timeupdate', syncTime);
    range.addEventListener('input', () => {
      dragging = true;
      const t = Number(range.value) || 0;
      try { mediaEl.currentTime = t; } catch {}
      syncTime();
    });
    range.addEventListener('change', () => { dragging = false; });
    grabBtn.onclick = () => {
      const curT = Number(mediaEl.currentTime || 0);
      grabFrameAtAsRef(j, curT > 0.05 ? curT : null, grabBtn, true);
    };

    const metaRow = tx('div', '', 'pvScrubMeta');
    metaRow.append(timeEl, grabBtn);
    scrub.append(trackWrap, metaRow);
    dock.append(scrub);
  }

  // 3) Clickable QA Verdict & Issue Flag Pills -> pre-fills Refine remaster note
  if (j.qa && (j.qa.verdict || (j.qa.flags && j.qa.flags.length))) {
    hasContent = true;
    const qaRow = tx('div', '', 'pvQaStrip');
    const v = String(j.qa.verdict || '');
    const vTone = v === 'PASS' ? 'pass' : v === 'REJECT' ? 'fail' : 'warn';
    const scoreTxt = Number.isFinite(j.qa.score) ? ` ${j.qa.score}` : '';
    qaRow.append(tx('span', `QA ${v}${scoreTxt}`, 'pvQaVerdict is-' + vTone));
    const flags = Array.isArray(j.qa.flags) ? j.qa.flags.slice(0, 4) : [];
    for (const fl of flags) {
      const flTxt = String(fl || '').trim();
      if (!flTxt) continue;
      const pill = tx('button', flTxt, 'pvQaFlagBtn');
      pill.type = 'button';
      pill.title = L('点击带入此项问题前往高阶精修重拍', 'Click to send this QA finding to Pro Remaster');
      pill.onclick = () => {
        if (typeof closePreview === 'function') closePreview();
        if (typeof openRefineModal === 'function') openRefineModal(j, null, 'remaster', L(`修复质检问题：${flTxt}`, `Fix QA issue: ${flTxt}`));
      };
      qaRow.append(pill);
    }
    dock.append(qaRow);
  }

  if (hasContent) {
    const foot = card.querySelector('.playerFoot');
    if (foot) card.insertBefore(dock, foot);
    else card.append(dock);
  }
}

function buildRefineVisualStage(j) {
  const wrap = tx('div', '', 'refineVisualStage');
  const pair = findComparePair(j);
  if (pair && pair.before.id !== pair.after.id) {
    const afterTag = pair.after.refine_res ? pair.after.refine_res.toUpperCase() : L('精修版', 'Refined');
    const bFb = jobKind(pair.before) === 'image' ? mediaUrl(pair.before) : thumbUrl(pair.before, 'sm');
    const aFb = jobKind(pair.after) === 'image' ? mediaUrl(pair.after) : thumbUrl(pair.after, 'sm');
    wrap.append(buildSplitCompareEl(thumbUrl(pair.before, 'lg'), thumbUrl(pair.after, 'lg'), L('原版', 'Original'), afterTag, bFb, aFb));
  } else if (j.media_ready) {
    const img = document.createElement('img');
    img.className = 'refineStageImg';
    img.src = thumbUrl(j, 'lg');
    img.alt = '';
    img.onerror = () => { img.src = thumbUrl(j, 'sm'); };
    wrap.append(img);
  }
  return wrap;
}
