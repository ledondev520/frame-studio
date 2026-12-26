'use strict';

// ---------- Image compression helper (shared by thumbnails & pitch export) ----------
function drawImageToJpeg(img, maxEdge, quality = 0.78) {
  try {
    const w = img.naturalWidth || 1;
    const h = img.naturalHeight || 1;
    const scale = Math.min(1, maxEdge / Math.max(w, h));
    const cv = document.createElement('canvas');
    cv.width = Math.max(1, Math.round(w * scale));
    cv.height = Math.max(1, Math.round(h * scale));
    cv.getContext('2d').drawImage(img, 0, 0, cv.width, cv.height);
    return cv.toDataURL('image/jpeg', quality);
  } catch {
    return '';
  }
}

function imgToJpegDataUrl(img, maxEdge = 1280) {
  return drawImageToJpeg(img, maxEdge, 0.86);
}

function makeThumbDataUrl(blobOrUrl, maxEdge = 240) {
  return new Promise(resolve => {
    const img = new Image();
    let objectUrl = '';
    const done = dataUrl => {
      if (objectUrl) URL.revokeObjectURL(objectUrl);
      resolve(dataUrl);
    };
    img.onload = () => done(drawImageToJpeg(img, maxEdge, 0.78));
    img.onerror = () => done('');
    if (typeof blobOrUrl === 'string') {
      img.src = blobOrUrl;
    } else {
      objectUrl = URL.createObjectURL(blobOrUrl);
      img.src = objectUrl;
    }
  });
}

// ---------- Topic tray & persistence ----------
function topicDisplayTitle(t) {
  return (t.title || '').trim() || (t.brief || '').trim().split('\n')[0].slice(0, 20) || L('未命名主题', 'Untitled Project');
}

function topicCoverSrc(t) {
  if (t._stub && t._cover_job?.id) return thumbUrl(t._cover_job, 'sm');
  for (const d of t.directions || []) {
    for (const ref of d.imageJobs || []) {
      const j = findJobById(ref.id);
      if (j && j.state === 'done' && j.media_ready) return thumbUrl(j, 'sm');
    }
  }
  const firstRef = (t.refs || []).find(r => r.thumb);
  return firstRef ? firstRef.thumb : '';
}

let lastTraySig = '';

function renderTopicTray() {
  const countEl = $('topicCount');
  if (countEl) countEl.textContent = String(topics.length);
  const toggleBtn = $('historyToggle');
  if (toggleBtn) toggleBtn.setAttribute('aria-expanded', String(trayOpen));
  const tray = $('topicTray');
  if (!tray) return;
  tray.hidden = false;
  tray.classList.toggle('isDrawerOpen', Boolean(trayOpen));
  tray.setAttribute('aria-hidden', String(!trayOpen));
  const backdrop = $('railBackdrop');
  if (backdrop) backdrop.classList.toggle('isOpen', Boolean(trayOpen));

  if (!trayOpen) return;
  const cur = currentTopic();
  if (typeof renderLeftOutline === 'function') renderLeftOutline(cur);

  const box = $('topicCards');
  if (!box) return;
  const sig = [
    lang,
    cur.id,
    ...topics.map(t => {
      const dirN = t._stub ? (t._dir_count || 0) : (t.directions?.length || 0);
      const mediaN = t._stub ? (t._media_count || 0) : (t.directions || []).reduce((acc, d) => acc + (d.imageJobs?.length || 0) + (d.videoJobs?.length || 0), 0);
      return `${t.id}:${topicDisplayTitle(t)}:${dirN}:${mediaN}:${t.refs?.length || 0}:${topicCoverSrc(t)}`;
    })
  ].join('|');
  if (sig === lastTraySig && box.childElementCount === topics.length) return;
  lastTraySig = sig;
  box.replaceChildren(...topics.map(t => {
    const card = tx('div', '', 'topicCard' + (t.id === cur.id ? ' isCurrent' : ''));
    card.tabIndex = 0;
    card.setAttribute('role', 'button');
    card.onclick = e => {
      if (e.target.closest('.topicDel')) return;
      loadTopicIntoDom(t);
      trayOpen = false;
      renderTopicTray();
      save('local');
    };
    card.onkeydown = e => {
      if (e.key === 'Enter' || e.key === ' ') {
        e.preventDefault();
        card.click();
      }
    };

    const cover = tx('div', '', 'topicCover');
    const src = topicCoverSrc(t);
    if (src) {
      const im = document.createElement('img');
      im.src = src;
      im.loading = 'lazy';
      im.decoding = 'async';
      im.alt = '';
      cover.append(im);
    } else {
      cover.append(svgIcon('sparkles', 16));
    }

    const meta = tx('div', '', 'topicMeta');
    const top = tx('div', '', 'topicMetaTop');
    top.append(tx('strong', topicDisplayTitle(t)));
    const del = removeBtn(L('删除此项目记录', 'Delete this project'));
    del.setAttribute('aria-label', L('删除项目 ', 'Delete project ') + topicDisplayTitle(t));
    del.onclick = e => {
      e.stopPropagation();
      if (topics.length === 1 && !t.brief && !t.directions.length && !t.refs.length) return;
      if (!confirm(L(`确定删除项目「${topicDisplayTitle(t)}」吗？`, `Delete project "${topicDisplayTitle(t)}"?`))) return;
      api('topics/delete', { id: t.id }).catch(() => {});
      if (typeof TopicStore?.remove === 'function') TopicStore.remove(t.id).catch(() => {});
      topics = topics.filter(x => x.id !== t.id);
      if (!topics.length) topics.push(newTopic());
      if (activeTopicId === t.id) loadTopicIntoDom(topics[0]);
      lastTraySig = '';
      renderTopicTray();
      save('');
    };
    top.append(del);

    const dirN = t._stub ? (t._dir_count || 0) : (t.directions?.length || 0);
    const mediaN = t._stub ? (t._media_count || 0) : (t.directions || []).reduce((acc, d) => acc + (d.imageJobs?.length || 0) + (d.videoJobs?.length || 0), 0);
    const refN = t.refs?.length || 0;
    const subParts = [];
    if (dirN) subParts.push(L(`${dirN} 个方向`, `${dirN} ${dirN === 1 ? 'angle' : 'angles'}`));
    if (mediaN) subParts.push(L(`${mediaN} 个视觉`, `${mediaN} media`));
    if (refN) subParts.push(L(`${refN} 参考图`, `${refN} ${refN === 1 ? 'ref' : 'refs'}`));
    if (!subParts.length) subParts.push(L('空白草稿', 'Empty draft'));
    meta.append(top, tx('span', subParts.join(' · ')));

    card.append(cover, meta);
    return card;
  }));
}

function syncActiveTopicFromDom() {
  const t = currentTopic();
  if (t._stub) return;
  const val = $('prompt').value;
  if (studioMode === 'direct') {
    t.directPrompt = val;
  } else {
    t.pitchDraft = val;
    if (val.trim()) t.brief = val;
  }
  if ($('styleAnchorInput')) t.styleAnchor = $('styleAnchorInput').value;
  t.kind = creationKind;
  t.videoEngine = videoEngine;
  t.imageEngine = imageEngine;
  t.aspect = imageAspect;
  t.includeVo = includeVo;
  t.quality = videoQuality;
  t.seconds = snapDuration(duration);
  t.updatedAt = Date.now();
}

function loadTopicIntoDom(t) {
  activeTopicId = t.id;
  if (t._stub && typeof hydrateTopic === 'function') hydrateTopic(t);
  creationKind = t.kind === 'image' ? 'image' : 'video';
  imageAspect = VALID_ASPECTS.includes(t.aspect) ? t.aspect : 'auto';
  if (typeof t.includeVo === 'boolean') includeVo = t.includeVo;
  videoQuality = ['hd_fast', 'hd', 'fast'].includes(t.quality) ? t.quality : 'hd_fast';
  duration = snapDuration(t.seconds);
  parentId = '';
  const pitchBoxText = t.pitchDraft !== undefined ? t.pitchDraft : (t.brief || '');
  $('prompt').value = studioMode === 'direct' ? (t.directPrompt || '') : pitchBoxText;
  if ($('styleAnchorInput')) $('styleAnchorInput').value = t.styleAnchor || '';
  openSteerDirs.clear();
  steerDrafts.clear();
  paintRefs();
  paintMode();
  paintReply();
  durations();
  syncComposerMeta();
  renderExploreStage();
  renderTopicTray();
}

function setStudioMode(nextMode, persist = true) {
  const normalized = nextMode === 'direct' ? 'direct' : 'pitch';
  const prev = studioMode;
  if (prev !== normalized) {
    const t = currentTopic();
    const curVal = $('prompt').value;
    if (prev === 'direct') {
      t.directPrompt = curVal;
    } else {
      t.pitchDraft = curVal;
      if (curVal.trim()) t.brief = curVal;
    }
    studioMode = normalized;
    const pitchBoxText = t.pitchDraft !== undefined ? t.pitchDraft : (t.brief || '');
    $('prompt').value = studioMode === 'direct' ? (t.directPrompt || '') : pitchBoxText;
  } else {
    studioMode = normalized;
  }
  if (persist) localWrite('studio-mode', studioMode);
  if ($('desk')) $('desk').dataset.mode = studioMode;
  if ($('studioModeSwitch')) $('studioModeSwitch').dataset.mode = studioMode;
  if ($('modePitchTab')) $('modePitchTab').setAttribute('aria-selected', String(studioMode === 'pitch'));
  if ($('modeDirectTab')) $('modeDirectTab').setAttribute('aria-selected', String(studioMode === 'direct'));
  paintMode();
  paintReply();
  syncComposerMeta();
  renderExploreStage();
  renderShots();
  if (studioMode === 'direct' && typeof scheduleTopPreviewPrewarm === 'function') {
    const visibleJobs = (typeof jobs !== 'undefined' && Array.isArray(jobs)) ? jobs.filter(j => !j.archived && jobKind(j) === workKind).slice(0, 8) : [];
    if (visibleJobs.length) scheduleTopPreviewPrewarm(visibleJobs, true);
  }
}

// ---------- Composer controls (engine always auto: Flow + parallel API pool) ----------
const refUse = () => document.querySelector('[name=refUse]:checked')?.value || 'refs';

function paintVoToggle() {
  const btn = $('voToggle');
  if (!btn) return;
  const on = Boolean(includeVo);
  btn.classList.toggle('isOn', on);
  btn.setAttribute('aria-pressed', String(on));
  btn.title = on
    ? L('已勾选带台词：模型直接生成原声旁白/台词（点击切回无台词版）', 'Voiceover ON: model speaks lines directly (click for clean no-VO)')
    : L('默认无台词版：纯画面与物理拟音，方便后期配 TTS（点击勾选带台词）', 'Default No-VO: clean Foley & visuals for post TTS (click to enable VO)');
  const ic = $('voToggleIcon');
  if (ic) ic.replaceChildren(svgIcon(on ? 'mic' : 'micOff', 13));
  const lbl = $('voToggleLabel');
  if (lbl) lbl.textContent = on ? L('带台词', 'With VO') : L('无台词', 'No VO');
}

// ---------- Quick-Start Scenario Chips (Pitch First-Screen Guidance) ----------
const STARTER_PRESETS = [
  {
    tag: '30s TVC',
    zh: '产品发布短片',
    en: 'Product Launch TVC',
    aspect: 'landscape',
    seconds: 30,
    briefZh: '极简磨砂陶瓷桌面加湿灯 30 秒新品发布短片，面向注重书房质感的设计人群：跳出参数说教，用午后侧逆光穿过细密微雾的光影呼吸感，呈现静谧工业美学。',
    briefEn: '30s launch film for a matte ceramic desk humidifier lamp targeting design-conscious creatives: skip spec talk, turn backlit micro-mist into tactile volumetric light across a warm oak desk.'
  },
  {
    tag: '15s 微距',
    zh: '材质与工艺演示',
    en: 'Macro Craft Study',
    aspect: 'landscape',
    seconds: 15,
    briefZh: '高端冷萃咖啡瓶 15 秒微距质感演示：冰块入杯、琥珀色浓缩液缓流与水珠凝结慢动作，纯物理拟音无台词，突出清冽高级感。',
    briefEn: '15s macro craft study for cold-brew glass bottle: slow-motion amber pour over crystal ice with condensation beads, crisp Foley soundscape, zero dialogue.'
  },
  {
    tag: '9:16 竖屏',
    zh: '社媒开箱钩子',
    en: 'Vertical Social Hook',
    aspect: 'portrait',
    seconds: 15,
    briefZh: '极简无线降噪耳机 15 秒竖屏社媒短片：前 3 秒街头喧嚣一秒静音切入真空微距旋转特写，强调通勤瞬间隔绝噪音的松弛反差。',
    briefEn: '15s vertical social reel for minimalist ANC headphones: 3-second city-noise freeze cut into serene macro orbital reveal, highlighting instant acoustic calm.'
  }
];

function paintStarterChips() {
  const box = $('starterChips');
  if (!box) return;
  const hasText = Boolean(($('prompt')?.value || '').trim());
  const show = studioMode === 'pitch' && !hasText;
  box.hidden = !show;
  if (!show) return;
  const sig = `${lang}|1`;
  if (box.dataset.chipSig === sig && box.childElementCount) return;
  box.dataset.chipSig = sig;
  box.setAttribute('aria-label', L('快速起步示例', 'Quick-start scenarios'));
  box.replaceChildren(tx('span', L('快速试写', 'Try:'), 'starterLabel'));
  for (const preset of STARTER_PRESETS) {
    const btn = tx('button', '', 'starterChip');
    btn.type = 'button';
    btn.append(tx('b', preset.tag), document.createTextNode(L(preset.zh, preset.en)));
    btn.onclick = () => {
      $('prompt').value = L(preset.briefZh, preset.briefEn);
      imageAspect = preset.aspect;
      duration = snapDuration(preset.seconds);
      savePrefs({ aspect: imageAspect, seconds: duration });
      paintMode();
      durations();
      changed();
      $('prompt').focus();
    };
    box.append(btn);
  }
}

function paintMode() {
  const isPitch = studioMode === 'pitch';
  const image = !isPitch && creationKind === 'image';
  const topicRefs = currentTopic().refs || [];

  const isDirectVideo = !isPitch && !image;
  if ($('kindSeg')) $('kindSeg').hidden = isPitch;
  if ($('voToggle')) $('voToggle').hidden = image;
  paintVoToggle();
  $('videoDuration').hidden = isPitch || image;
  if ($('imageCanvasWrap')) $('imageCanvasWrap').hidden = isDirectVideo && Boolean(parentId);
  if ($('aspectSquareOpt')) $('aspectSquareOpt').hidden = isDirectVideo;
  updateAspectHint();
  $('refBox').hidden = !isPitch && Boolean(parentId);
  $('refUse').hidden = isPitch || image || !topicRefs.length || Boolean(parentId);
  if ($('exploreBtn')) $('exploreBtn').hidden = !isPitch;
  if ($('submit')) $('submit').hidden = isPitch;
  if ($('workLibrary')) $('workLibrary').hidden = isPitch;

  const promptEl = $('prompt');
  if (promptEl) {
    promptEl.placeholder = isPitch
      ? L('输入客户需求、产品卖点或创意想法，流式发散破局方向…', 'Enter a client brief, product hook, or creative idea to stream fresh angles…')
      : (image
          ? L('直接描述静态画面主体、构图、光影与材质…', 'Describe the subject, framing, lighting, and textures…')
          : L('直接描述画面内容、运镜轨迹与环境声…', 'Describe the scene, camera movement, and soundscape…'));
  }

  const shownAspect = isDirectVideo && imageAspect === 'square' ? 'auto' : imageAspect;
  for (const el of document.querySelectorAll('[name=creationKind]')) el.checked = el.value === creationKind;
  for (const el of document.querySelectorAll('[name=imageAspect]')) el.checked = el.value === shownAspect;

  const submitBtn = $('submit');
  if (submitBtn && !submitBtn.dataset.busy) {
    submitBtn.textContent = image ? L('生成图片', 'Generate Image') : L('生成视频', 'Generate Video');
  }
  paintStarterChips();
}

function paintRefs() {
  const box = $('refThumbs');
  const list = currentTopic().refs || [];
  box.replaceChildren(...list.map((r, i) => {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'refThumb';
    b.title = L('点击移除这张素材图', 'Click to remove this reference image');
    if (r.thumb) {
      const im = document.createElement('img');
      im.src = r.thumb;
      im.alt = L('素材图 ', 'Reference ') + (i + 1);
      b.append(im);
    } else {
      const span = tx('span', L(`图${i + 1}`, `#${i + 1}`), 'micro');
      span.style.padding = '12px 10px';
      span.style.display = 'inline-block';
      b.append(span);
    }
    b.onclick = () => {
      currentTopic().refs.splice(i, 1);
      paintRefs();
      paintMode();
      renderTopicTray();
      changed();
    };
    return b;
  }));
}

function canvasHasTransparency(img) {
  try {
    const pv = document.createElement('canvas');
    pv.width = 64;
    pv.height = 64;
    const pctx = pv.getContext('2d', { willReadFrequently: true });
    if (!pctx) return false;
    pctx.drawImage(img, 0, 0, 64, 64);
    const d = pctx.getImageData(0, 0, 64, 64).data;
    for (let i = 3; i < d.length; i += 4) {
      if (d[i] < 250) return true;
    }
  } catch {}
  return false;
}

function prepareUploadFile(file) {
  // Keep <=550KB originals untouched; compress larger opaque PNG/JPEG refs to <=2048px JPEG q=0.92 for ~5x faster upload.
  if (!file || file.size <= 550 * 1024) return Promise.resolve(file);
  const isPng = file.type === 'image/png' || /\.png$/i.test(file.name || '');
  return new Promise(resolve => {
    const img = new Image();
    const url = URL.createObjectURL(file);
    const done = out => {
      URL.revokeObjectURL(url);
      resolve(out && out.size > 0 && out.size < file.size * 0.9 ? out : file);
    };
    img.onload = () => {
      try {
        const w = img.naturalWidth || 1;
        const h = img.naturalHeight || 1;
        const scale = Math.min(1, 2048 / Math.max(w, h));
        const hasAlpha = isPng && canvasHasTransparency(img);
        if (hasAlpha && scale >= 1) return done(file);
        const cv = document.createElement('canvas');
        cv.width = Math.max(1, Math.round(w * scale));
        cv.height = Math.max(1, Math.round(h * scale));
        const ctx = cv.getContext('2d');
        if (!ctx) return done(file);
        ctx.drawImage(img, 0, 0, cv.width, cv.height);
        if (hasAlpha) cv.toBlob(blob => done(blob || file), 'image/png');
        else cv.toBlob(blob => done(blob || file), 'image/jpeg', 0.92);
      } catch {
        done(file);
      }
    };
    img.onerror = () => done(file);
    img.src = url;
  });
}

async function uploadRefBytes(bytes) {
  const delays = [350, 900];
  for (let attempt = 0; attempt <= delays.length; attempt++) {
    try {
      const res = await fetch('api/upload', { method: 'POST', credentials: 'same-origin', body: bytes });
      if ((res.status === 502 || res.status === 503 || res.status === 504) && attempt < delays.length) {
        await new Promise(r => setTimeout(r, delays[attempt]));
        continue;
      }
      return await readJson(res, L('上传失败', 'Upload failed'));
    } catch (e) {
      const isNet = e?.name === 'TypeError' || /load failed|failed to fetch|network/i.test(e?.message || '');
      if (isNet && attempt < delays.length) {
        await new Promise(r => setTimeout(r, delays[attempt]));
        continue;
      }
      if (isNet) throw new Error(L('网络波动，上传未完成，请重试', 'Network hiccup, upload interrupted. Please retry.'));
      throw e;
    }
  }
}

async function addRefs(files) {
  const topic = currentTopic();
  const validFiles = [...files].filter(f => f && (/^image\/(png|jpeg)$/.test(f.type || '') || /\.(png|jpe?g)$/i.test(f.name || '')));
  if (!validFiles.length) {
    showFormMsg(L('请上传 PNG 或 JPG 图片', 'Please upload PNG or JPG images'), 3500);
    return;
  }
  try {
    const maxN = 7;
    const maxBytes = 32 * 1024 * 1024;
    const slots = maxN - topic.refs.length;
    if (slots <= 0) throw new Error(L('单个主题最多 7 张参考图', 'Up to 7 reference images per project'));
    const batch = validFiles.slice(0, slots);
    for (const f of batch) {
      if (f.size > maxBytes) throw new Error(L('单张图片需小于 32 MB', 'Each image must be under 32 MB'));
    }
    const results = new Array(batch.length);
    let doneCount = 0;
    let nextIdx = 0;
    const reportProg = () => {
      showFormMsg(
        batch.length > 1
          ? L(`上传中（${Math.min(doneCount + 1, batch.length)}/${batch.length}）…`, `Uploading (${Math.min(doneCount + 1, batch.length)}/${batch.length})…`)
          : L('上传中…', 'Uploading…'),
        15000
      );
    };
    reportProg();
    const workers = Array.from({ length: Math.min(3, batch.length) }, async () => {
      while (nextIdx < batch.length) {
        const idx = nextIdx++;
        const f = batch[idx];
        const [payload, thumb] = await Promise.all([
          prepareUploadFile(f),
          makeThumbDataUrl(f, 240)
        ]);
        // Materialize bytes into memory so iOS Photos Picker temp file handles cannot vanish mid-upload or on retry.
        const bytes = await payload.arrayBuffer();
        const data = await uploadRefBytes(bytes);
        results[idx] = { id: data.id, thumb };
        doneCount++;
        if (doneCount < batch.length) reportProg();
      }
    });
    await Promise.all(workers);
    for (const item of results) {
      if (item) topic.refs.push(item);
    }
    if (validFiles.length > slots) {
      showFormMsg(L('单个主题最多 7 张参考图，已添加前 ' + slots + ' 张', `Up to 7 refs per project; added first ${slots}`), 4000);
    } else {
      showFormMsg('', 0);
    }
    changed();
  } catch (e) {
    showFormMsg(formatUserError(e, '上传失败，请重试。', 'Upload failed. Please retry.'), 5000);
  }
  paintRefs();
  paintMode();
  renderTopicTray();
}

async function addRefFromJob(j) {
  if (!j || jobKind(j) !== 'image' || !j.media_ready) return;
  const topic = currentTopic();
  try {
    if (topic.refs.length >= 7) throw new Error(L('当前主题参考图已达 7 张上限，请先点击上方缩略图移除不需要的图', 'This project already has 7 reference images. Remove one above first.'));
    const tok = j.watch_token || jobToken(j.id);
    const [data, thumb] = await Promise.all([
      api('refs/from-job', { job_id: j.id, ...(tok ? { watch_token: tok } : {}) }),
      makeThumbDataUrl(thumbUrl(j, 'sm'), 240)
    ]);
    topic.refs.push({ id: data.id, thumb: thumb || thumbUrl(j, 'sm') });
    paintRefs();
    paintMode();
    renderTopicTray();
    changed();
    showFormMsg(L('已将该图片加入当前主题参考图，可用于发散创意、图生图或图生视频。', 'Added to project references for ideation, image-to-image, or image-to-video.'), 4500);
    $('refBox').scrollIntoView({ behavior: 'smooth', block: 'center' });
  } catch (e) {
    showJobsMsg(formatUserError(e, '添加参考图失败，请重试。', 'Could not add reference image. Please retry.'));
  }
}

function attachImageJobToDirection(j) {
  const topic = currentTopic();
  if (!topic.directions.length) {
    showJobsMsg(L('当前主题还没有发散方向，请先切换到「创意提案」发散方向。', 'No creative angles yet. Switch to Creative Pitch to explore angles first.'), 4000);
    return;
  }
  const target = topic.directions.find(d => d.starred) || topic.directions[0];
  const tok = j.watch_token || jobToken(j.id) || '';
  if (!target.imageJobs.some(x => x.id === j.id)) {
    target.imageJobs.push({ id: j.id, token: tok });
  }
  setStudioMode('pitch');
  changed();
  renderExploreStage();
  renderTopicTray();
  showFormMsg(L(`已将该概念图挂入方向「${target.title}」。`, `Attached concept frame to "${target.title}".`), 4000);
  $('exploreStage').scrollIntoView({ behavior: 'smooth', block: 'start' });
}

function startTopicFromJob(j) {
  const brief = (j.brief || j.prompt || '').trim();
  const fresh = newTopic({
    title: brief.slice(0, 18),
    brief,
    kind: jobKind(j),
    videoEngine: 'auto',
    imageEngine: 'auto',
    aspect: inferAspectFromJob(j),
    quality: videoQuality,
    seconds: jobKind(j) === 'image' ? 15 : snapDuration(j.seconds)
  });
  topics.unshift(fresh);
  setStudioMode('pitch');
  loadTopicIntoDom(fresh, true);
  save('created');
  showFormMsg(L('已新建主题，点「发散方向」即可延伸更多方案', 'Created a new project. Click "Explore" to branch further.'), 4000);
  $('desk').scrollIntoView({ behavior: 'smooth', block: 'start' });
}

function durations() {
  duration = snapDuration(duration);
  $('duration').value = duration;
  $('durationText').textContent = duration + 's';
  $('duration').setAttribute('aria-valuetext', L(duration + ' 秒', duration + ' seconds'));
  for (const btn of $('durationStops').children) {
    btn.setAttribute('aria-pressed', String(Number(btn.dataset.sec) === duration));
  }
}

const _supportsFieldSizing = typeof CSS !== 'undefined' && typeof CSS.supports === 'function' && CSS.supports('field-sizing', 'content');
let _autoSizeRaf = 0;

function autoSizePrompt() {
  if (_supportsFieldSizing) return;
  if (_autoSizeRaf) return;
  _autoSizeRaf = requestAnimationFrame(() => {
    _autoSizeRaf = 0;
    const ta = $('prompt');
    if (!ta) return;
    ta.style.height = 'auto';
    const border = Math.max(0, ta.offsetHeight - ta.clientHeight);
    const maxH = Math.min(440, Math.max(240, Math.round(window.innerHeight * 0.52)));
    const next = Math.min(maxH, Math.max(116, ta.scrollHeight + border + 4));
    ta.style.height = next + 'px';
  });
}

function syncComposerMeta() {
  const len = $('prompt').value.length;
  $('count').textContent = len + ' / 8000';
  $('count').hidden = len < 500;
  $('clearPrompt').hidden = !len && !parentId;
  paintStarterChips();
  autoSizePrompt();
}

function paintReply() {
  const j = jobs.find(x => x.id === parentId);
  const showReply = studioMode === 'direct' && Boolean(parentId);
  $('reply').hidden = !showReply;
  $('replyText').textContent = showReply
    ? L('续拍 · ', 'Sequel · ') + ((j?.brief || j?.prompt || L('原片', 'Original')).slice(0, 36))
    : '';
  if (showReply) $('prompt').placeholder = L('写接下来发生什么…', 'Describe what happens next…');
  syncComposerMeta();
}

// ---------- Live direct-job storyboard (#boardCard) ----------
function renderShotRows(container, list, isImage = false, writing = false) {
  container.replaceChildren();
  for (const [i, shot] of list.entries()) {
    const n = tx('div', '', 'shot');
    const box = tx('div', '');
    const shotLabel = isImage
      ? L('画面描述', 'Prompt')
      : L('分镜 ' + (i + 1) + (shot.seconds ? ' · ' + shot.seconds + ' 秒' : ''), 'Shot ' + (i + 1) + (shot.seconds ? ' · ' + shot.seconds + 's' : ''));
    const head = tx('div', '', 'shotHead');
    const promptP = tx('p', shot.prompt);
    head.append(tx('label', shotLabel));
    if (shot.prompt) head.append(makeCopyIconBtn(() => shot.prompt, shotLabel, 13, promptP));
    box.append(head, promptP);
    if (isImage && shot.h3_prompt) {
      const details = document.createElement('details');
      details.open = writing;
      const sum = tx('summary', '');
      const sumLbl = tx('span', '', 'shotSumLabel');
      const fullP = tx('p', shot.h3_prompt);
      const fullLabel = writing ? L('正在完善', 'Refining') : L('完整描述', 'Full Prompt');
      sumLbl.append(svgIcon('chevronDown', 12, 'foldChevron'), document.createTextNode(fullLabel));
      sum.append(sumLbl, makeCopyIconBtn(() => shot.h3_prompt, L('完整描述', 'Full Prompt'), 13, fullP));
      details.append(sum, fullP);
      box.append(details);
    }
    n.append(tx('span', String(i + 1).padStart(2, '0')), box);
    container.append(n);
  }
}

function renderShots(j = boardJob) {
  if (j !== undefined) {
    if ((j?.id || '') !== boardJobId) {
      boardJobId = j?.id || '';
      boardManual = null;
    }
    boardJob = j;
  }
  const cur = boardJob;
  const card = $('boardCard');
  const c = $('shots');
  const toggle = $('toggleShots');

  const view = cur?.shots || [];
  const writing = cur?.state === 'planning';
  const failed = cur?.state === 'failed';
  const isImage = cur ? cur.kind === 'image' : creationKind === 'image';
  const matchesKind = Boolean(cur && jobKind(cur) === creationKind);
  const isSessionJob = Boolean(cur && sessionBoardJobId && cur.id === sessionBoardJobId);
  const shouldShow = studioMode === 'direct' && matchesKind && (writing || isSessionJob) && Boolean(writing || failed || view.length);

  card.hidden = !shouldShow;
  card.dataset.empty = shouldShow ? '0' : '1';
  if (!shouldShow) {
    c.replaceChildren();
    return;
  }

  $('boardHeading').textContent = isImage ? L('实时画面设计', 'Live Visual Plan') : L('实时分镜', 'Live Storyboard');
  $('shotLabel').textContent = writing
    ? L('创作中', 'Planning')
    : view.length
      ? (isImage ? L('描述已就绪', 'Prompt Ready') : L(`${view.length} 镜 · ${cur.seconds} 秒`, `${view.length} ${view.length === 1 ? 'shot' : 'shots'} · ${cur.seconds}s`))
      : failed
        ? L('创作中断', 'Interrupted')
        : L('等待创意', 'Waiting');

  const hint = $('shotHint');
  if (failed) {
    hint.hidden = false;
    hint.textContent = cleanUserStatus(cur.message) || L('编排失败，请重试。', 'Planning failed. Please retry.');
  } else if (writing) {
    hint.hidden = false;
    hint.textContent = isImage
      ? L('正在扩写构图、光线、材质与细节…', 'Expanding composition, lighting, and textures…')
      : (view.length ? L(`已写出 ${view.length} 段分镜，正在继续丰富细节…`, `Drafted ${view.length} shots, refining details…`) : L('导演正在拆解并丰富分镜…', 'Directing and breaking down shots…'));
  } else {
    hint.hidden = true;
    hint.textContent = '';
  }

  const mobile = isMobileViewport();
  const canCollapse = !writing && (mobile ? view.length > 0 : view.length > 3);
  const defaultCollapsed = canCollapse && mobile;
  const collapsed = canCollapse
    ? (boardManual ? boardManual === 'closed' : defaultCollapsed)
    : false;

  card.dataset.collapsed = collapsed ? '1' : '0';
  toggle.hidden = !canCollapse;
  if (canCollapse) {
    toggle.textContent = collapsed ? (isImage ? L('展开描述', 'Expand') : L(`展开 ${view.length} 镜`, `Show ${view.length} ${view.length === 1 ? 'shot' : 'shots'}`)) : L('收起', 'Collapse');
  }

  renderShotRows(c, view, isImage, writing);
}

let activeWatchLoop = false;

async function watchJob(j, fromDirectSubmit = false, opts = null) {
  if (!j?.id) return;
  if (opts?.skipIfBusy && activeWatchLoop) {
    rememberJobs([j]);
    return;
  }
  const ticket = ++watchToken;
  activeJob = j.id;
  activeWatchLoop = true;
  if (typeof schedulePoll === 'function') schedulePoll();
  if (fromDirectSubmit) sessionBoardJobId = j.id;
  rememberJobs([j]);
  renderShots(j);
  let lastCrEtag = '';
  try {
    while (['planning', 'queued', 'running'].includes(j.state) && ticket === watchToken) {
      const sseOn = typeof isSseHealthy === 'function' && isSseHealthy();
      const waitMs = j.state === 'planning'
        ? 650
        : sseOn
          ? (jobKind(j) === 'image' ? 5000 : 8000)
          : (jobKind(j) === 'image' ? 1500 : 2500);
      await new Promise(r => setTimeout(r, waitMs));
      if (ticket !== watchToken) return;
      const latest = jobs.find(x => x.id === j.id);
      if (latest && latest !== j && !['planning', 'queued', 'running'].includes(latest.state)) {
        j = latest;
        break;
      }
      const tok = j.watch_token || jobToken(j.id);
      const qp = [];
      if (tok) qp.push('token=' + encodeURIComponent(tok));
      if (lastCrEtag) qp.push('etag=' + encodeURIComponent(lastCrEtag));
      try {
        const resp = await api('creation/' + encodeURIComponent(j.id) + (qp.length ? '?' + qp.join('&') : ''));
        if (resp.etag) lastCrEtag = resp.etag;
        if (resp.unchanged) continue;
        if (resp.job) {
          j = resp.job;
          rememberJobs([j]);
        }
      } catch {
        continue;
      }
      if (ticket !== watchToken) return;
      const idx = jobs.findIndex(x => x.id === j.id);
      if (idx >= 0) jobs[idx] = j;
      else jobs.unshift(j);
      if (typeof cacheJobs === 'function') cacheJobs([j]);
      renderJobs();
      renderShots(j);
      renderExploreStage(true);
    }
    if (ticket === watchToken) await refresh();
  } finally {
    if (ticket === watchToken) {
      activeWatchLoop = false;
      if (typeof schedulePoll === 'function') schedulePoll();
    }
  }
}

function topicHasContent(t) {
  return Boolean(t && ((t.brief || '').trim() || (t.title || '').trim() || (t.diagnosis || '').trim() || (t.directions || []).length || (t.refs || []).length));
}

const syncedTopicSigs = new Map();
let lastSyncedDraftSig = '';

function stripTopicForServer(t) {
  return { ...t, refs: (t.refs || []).map(r => ({ id: r.id, thumb: '' })) };
}

function topicSyncSig(t) {
  return JSON.stringify({ ...stripTopicForServer(t), updatedAt: 0, _role: role });
}

function mergeServerTopics(serverList) {
  if (!Array.isArray(serverList) || !serverList.length) return false;
  const localById = new Map(topics.map(t => [t.id, t]));
  const merged = new Map();
  let changedList = false;

  for (const raw of serverList) {
    const st = newTopic(raw);
    if (!st._stub) lruSet(syncedTopicSigs, st.id, topicSyncSig(st), 200);
    const lt = localById.get(st.id);
    if (!lt) {
      merged.set(st.id, st);
      changedList = true;
    } else if (st._stub && !lt._stub && (lt.updatedAt || 0) >= (st.updatedAt || 0)) {
      merged.set(lt.id, lt);
    } else if ((!st._stub && lt._stub) || (st.updatedAt || 0) > (lt.updatedAt || 0)) {
      const thumbById = new Map((lt.refs || []).map(r => [r.id, r.thumb]));
      st.refs = (st.refs || []).map(r => ({ id: r.id, thumb: r.thumb || thumbById.get(r.id) || '' }));
      merged.set(st.id, st);
      changedList = true;
    } else {
      merged.set(lt.id, lt);
    }
  }
  for (const lt of topics) {
    if (!merged.has(lt.id) && topicHasContent(lt)) merged.set(lt.id, lt);
  }
  const next = [...merged.values()].sort((a, b) => (b.updatedAt || 0) - (a.updatedAt || 0)).slice(0, 60);
  if (!next.length) return false;
  const curWasBlank = topics.length === 1 && !topicHasContent(topics[0]);
  topics = next;
  if (curWasBlank || !topics.some(t => t.id === activeTopicId)) {
    activeTopicId = topics[0].id;
    changedList = true;
  }
  return changedList;
}

function save(doneLabel = 'saved') {
  const v = version;
  syncActiveTopicFromDom();
  const cur = currentTopic();
  const draftData = {
    kind: creationKind,
    engine: activeEngine(),
    aspect: imageAspect,
    precision: modelMode,
    quality: videoQuality,
    parent: parentId,
    prompt: $('prompt').value,
    seconds: snapDuration(duration),
    shots: []
  };
  saveChain = saveChain.catch(() => {}).then(async () => {
    if (v < version) return;
    try {
      await TopicStore.persist({ activeId: cur.id, topics }, { dirtyId: cur.id });
      localWrite('draft', draftData);
      let synced = false;
      if (!cur._stub && topicHasContent(cur)) {
        const sig = topicSyncSig(cur);
        if (syncedTopicSigs.get(cur.id) === sig) {
          synced = true;
        } else {
          try {
            await api('topics/save', { id: cur.id, topic: stripTopicForServer(cur) });
            lruSet(syncedTopicSigs, cur.id, sig, 200);
            synced = true;
          } catch (e) {
            // Locally-cached guest topic opened after owner activation: fork under a fresh owner-owned ID once.
            if (e && e.status === 403) {
              const freshId = 'topic-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 6);
              if (activeTopicId === cur.id) activeTopicId = freshId;
              cur.id = freshId;
              await TopicStore.persist({ activeId: activeTopicId, topics }, { dirtyId: cur.id });
              try {
                await api('topics/save', { id: cur.id, topic: stripTopicForServer(cur) });
                lruSet(syncedTopicSigs, cur.id, topicSyncSig(cur), 200);
                synced = true;
              } catch {}
            }
          }
        }
      }
      if (logged && role === 'owner') {
        const draftSig = JSON.stringify({ ...draftData, _role: role });
        if (draftSig !== lastSyncedDraftSig) {
          api('draft', draftData).then(() => { lastSyncedDraftSig = draftSig; }).catch(() => {});
        }
      }
      if (v === version) {
        const showLabel = (doneLabel === 'saved' || doneLabel === 'local') && !topicHasContent(cur) ? '' : doneLabel;
        setDraftStatus(showLabel ? (synced && showLabel === 'saved' ? 'synced' : showLabel) : '');
      }
    } catch {
      if (v === version) setDraftStatus('limited');
    }
  });
  return saveChain;
}

function changed() {
  requestId = null;
  version++;
  syncComposerMeta();
  syncActiveTopicFromDom();
  setDraftStatus(topicHasContent(currentTopic()) ? 'saving' : '');
  clearTimeout(timer);
  timer = setTimeout(() => save('saved'), 400);
}

function clearComposer(statusLabel = 'cleared', focusInput = true) {
  requestId = null;
  version++;
  clearTimeout(timer);
  $('prompt').value = '';
  parentId = '';
  paintReply();
  syncComposerMeta();
  showFormMsg('');
  setDraftStatus(statusLabel);
  save(statusLabel);
  if (focusInput) $('prompt').focus();
}
