'use strict';

// Lazy-loaded 4A Director's Treatment, AV Storyboard & Offline Animatic Pitch Deck Exporter (clean79)
function _pdEsc(str) {
  return String(str || '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function _pdHex(r, g, b) {
  return '#' + [r, g, b].map(v => Math.max(0, Math.min(255, Math.round(v))).toString(16).padStart(2, '0')).join('').toUpperCase();
}

function _pdExtractSwatches(canvas, maxColors = 5) {
  try {
    const w = Math.min(64, canvas.width);
    const h = Math.min(64, canvas.height);
    const small = document.createElement('canvas');
    small.width = w;
    small.height = h;
    const ctx = small.getContext('2d');
    ctx.drawImage(canvas, 0, 0, w, h);
    const data = ctx.getImageData(0, 0, w, h).data;
    const bins = new Map();
    for (let i = 0; i < data.length; i += 16) {
      if (data[i + 3] < 200) continue;
      const r = data[i] >> 4;
      const g = data[i + 1] >> 4;
      const b = data[i + 2] >> 4;
      const k = (r << 8) | (g << 4) | b;
      const prev = bins.get(k) || { n: 0, r: 0, g: 0, b: 0 };
      prev.n++;
      prev.r += data[i];
      prev.g += data[i + 1];
      prev.b += data[i + 2];
      bins.set(k, prev);
    }
    const ranked = [...bins.values()].sort((a, b) => b.n - a.n);
    const picked = [];
    for (const c of ranked) {
      const rgb = [c.r / c.n, c.g / c.n, c.b / c.n];
      const tooClose = picked.some(p => Math.hypot(p[0] - rgb[0], p[1] - rgb[1], p[2] - rgb[2]) < 46);
      if (!tooClose) picked.push(rgb);
      if (picked.length >= maxColors) break;
    }
    return picked.map(rgb => _pdHex(rgb[0], rgb[1], rgb[2]));
  } catch {
    return [];
  }
}

async function _pdFetchImagePack(url, jobId = '', extractSwatches = false) {
  try {
    const r = await fetch(url, { credentials: 'same-origin' });
    if (!r.ok) return { dataUrl: '', swatches: [], w: 0, h: 0 };
    const blob = await r.blob();
    const bmp = await createImageBitmap(blob);
    const maxW = 1280;
    const scale = bmp.width > maxW ? (maxW / bmp.width) : 1;
    const w = Math.max(1, Math.round(bmp.width * scale));
    const h = Math.max(1, Math.round(bmp.height * scale));
    const cv = document.createElement('canvas');
    cv.width = w;
    cv.height = h;
    cv.getContext('2d').drawImage(bmp, 0, 0, w, h);
    bmp.close();
    const swatches = extractSwatches ? _pdExtractSwatches(cv, 5) : [];
    return { dataUrl: cv.toDataURL('image/jpeg', 0.86), swatches, w, h };
  } catch {
    if (jobId && typeof mediaUrl === 'function') {
      const j = findJobById(jobId);
      if (j && !String(url).includes('/api/media/')) return _pdFetchImagePack(mediaUrl(j), '', extractSwatches);
    }
    return { dataUrl: '', swatches: [], w: 0, h: 0 };
  }
}

function _pdDownload(filename, text) {
  const blob = new Blob([text], { type: 'text/html;charset=utf-8' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = filename;
  document.body.append(a);
  a.click();
  setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1500);
}

async function _pdPool(items, limit, worker) {
  if (!items.length) return;
  let i = 0;
  const n = Math.max(1, Math.min(limit, items.length));
  await Promise.all(Array.from({ length: n }, async () => {
    while (i < items.length) {
      const cur = items[i++];
      await worker(cur);
    }
  }));
}

async function _exportDirectorPitchDeckImpl() {
  const topic = currentTopic();
  if (!topic.directions.length) {
    showFormMsg(L('先发散出至少一个创意方向，再导出提案。', 'Generate at least one creative angle before exporting.'), 3500);
    return;
  }
  const initStarred = topic.directions.filter(d => d.starred).length;
  paintExportPitchBtns(initStarred, true);
  showFormMsg(L('正在装配导演阐述与 AV 分镜提案册…', 'Assembling Director Treatment & AV Storyboard deck…'));
  try {
    let sbMap = {};
    try {
      const sbRes = await api(`storyboard/topic/${encodeURIComponent(topic.id)}`);
      if (sbRes?.storyboards && typeof sbRes.storyboards === 'object') sbMap = sbRes.storyboards;
      if (Array.isArray(sbRes?.jobs) && sbRes.jobs.length) {
        rememberJobs(sbRes.jobs);
        if (typeof cacheJobs === 'function') cacheJobs(sbRes.jobs);
      }
    } catch {}

    const starred = topic.directions.filter(d => d.starred);
    const chosen = starred.length ? starred : topic.directions;
    const dirMap = new Map(topic.directions.map(d => [d.id, d]));

    // Pre-collect unique image pack jobs and fetch/encode in a bounded 5-worker pool
    const packJobs = new Map();
    const enqueuePack = (key, url, jobId, wantSwatch) => {
      if (!key || !url) return;
      const prev = packJobs.get(key);
      if (prev) {
        if (wantSwatch) prev.wantSwatch = true;
        return;
      }
      packJobs.set(key, { key, url, jobId, wantSwatch: Boolean(wantSwatch) });
    };
    let swatchClaimed = false;
    for (const d of chosen) {
      for (const ref of d.imageJobs || []) {
        const j = findJobById(ref.id);
        if (!j || j.state !== 'done' || !j.media_ready) continue;
        enqueuePack('img:' + j.id, thumbUrl(j, 'lg'), j.id, !swatchClaimed);
        swatchClaimed = true;
      }
      for (const ref of d.videoJobs || []) {
        const j = findJobById(ref.id);
        if (!j || j.state !== 'done' || !j.media_ready) continue;
        enqueuePack('vid:' + j.id, thumbUrl(j, 'lg'), '', !swatchClaimed);
        swatchClaimed = true;
      }
      const sb = sbMap[d.id] || null;
      if (sb && Array.isArray(sb.shots)) {
        for (const sh of sb.shots) {
          const af = (sh.frames || []).find(f => f.role === 'first' && f.active);
          if (!af?.job_id) continue;
          const kj = findJobById(af.job_id);
          if (!kj || kj.state !== 'done' || !kj.media_ready) continue;
          enqueuePack('img:' + kj.id, thumbUrl(kj, 'lg'), kj.id, !swatchClaimed);
          swatchClaimed = true;
        }
      }
    }
    const packResults = new Map();
    await _pdPool([...packJobs.values()], 5, async task => {
      const res = await _pdFetchImagePack(task.url, task.jobId, task.wantSwatch);
      packResults.set(task.key, res);
    });

    let heroCoverUrl = '';
    let autoSwatches = [];
    const animSlides = [];
    const sectionsHtml = [];

    for (let i = 0; i < chosen.length; i++) {
      const d = chosen[i];
      const parent = d.parentId ? dirMap.get(d.parentId) : null;
      const sb = sbMap[d.id] || null;
      const imgsHtml = [];
      for (const ref of d.imageJobs || []) {
        const j = findJobById(ref.id);
        if (!j || j.state !== 'done' || !j.media_ready) continue;
        const abs = new URL(mediaUrl(j), location.href).href;
        const pack = packResults.get('img:' + j.id) || { dataUrl: '', swatches: [], w: 0, h: 0 };
        const src = pack.dataUrl || abs;
        if (!heroCoverUrl) heroCoverUrl = src;
        if (!autoSwatches.length && pack.swatches.length) autoSwatches = pack.swatches;
        const isTall = pack.h > pack.w;
        imgsHtml.push(`<figure class="frame${isTall ? ' isPortrait' : ''}"><img src="${_pdEsc(src)}" alt="${_pdEsc(d.title)}"><figcaption>${L('概念关键帧', 'Concept Keyframe')}</figcaption></figure>`);
      }

      const vidsHtml = [];
      for (const ref of d.videoJobs || []) {
        const j = findJobById(ref.id);
        if (!j || j.state !== 'done' || !j.media_ready) continue;
        const abs = new URL(mediaUrl(j), location.href).href;
        const dlHref = abs + (abs.includes('?') ? '&' : '?') + 'download=1';
        const posterPack = packResults.get('vid:' + j.id) || { dataUrl: '', swatches: [] };
        const posterSrc = posterPack.dataUrl || '';
        if (!heroCoverUrl && posterSrc) heroCoverUrl = posterSrc;
        if (!autoSwatches.length && posterPack.swatches.length) autoSwatches = posterPack.swatches;
        vidsHtml.push(
          `<div class="videoCard">` +
          `<video controls playsinline preload="metadata"${posterSrc ? ` poster="${_pdEsc(posterSrc)}"` : ''} src="${_pdEsc(abs)}"></video>` +
          `${posterSrc ? `<img class="printPoster" src="${_pdEsc(posterSrc)}" alt="${_pdEsc(d.title)}">` : ''}` +
          `<div class="videoFoot"><span>${L(`${j.seconds || d.recommended_seconds} 秒动态概念样片`, `${j.seconds || d.recommended_seconds}s Concept Reel`)}</span>` +
          `<a href="${_pdEsc(dlHref)}" download="${_pdEsc(mediaDownloadName(j))}" target="_blank" rel="noopener">${L('打开 / 下载原片', 'Open / Download HD')}</a></div></div>`
        );
      }

      let sbHtml = '';
      if (sb && Array.isArray(sb.shots) && sb.shots.length) {
        let tcCursor = 0;
        const rowsHtml = [];
        for (const sh of sb.shots) {
          const sec = Number(sh.seconds) || 5;
          const tcLabel = `${String(tcCursor).padStart(2, '0')}s-${String(tcCursor + sec).padStart(2, '0')}s`;
          tcCursor += sec;
          const af = (sh.frames || []).find(f => f.role === 'first' && f.active);
          let kfSrc = '';
          if (af?.job_id) {
            const kj = findJobById(af.job_id);
            if (kj && kj.state === 'done' && kj.media_ready) {
              const p = packResults.get('img:' + kj.id) || { dataUrl: '', swatches: [] };
              kfSrc = p.dataUrl || new URL(mediaUrl(kj), location.href).href;
              if (!heroCoverUrl) heroCoverUrl = kfSrc;
              if (!autoSwatches.length && p.swatches.length) autoSwatches = p.swatches;
            }
          }
          if (kfSrc) {
            animSlides.push({
              title: `${d.title} · ${sh.id}`,
              hud: `${sh.id} · ${sh.shot_size} · ${sh.lens} · ${sh.camera_move} · ${sec}s`,
              vo: sh.audio?.vo || sh.title || '',
              sfx: sh.audio?.sfx || '',
              sec,
              img: kfSrc
            });
          }
          const voTag = sh.audio?.mode === 'same_pass' ? 'VO:' : L('后期配音稿:', 'Post TTS:');
          const audLines = [
            sh.audio?.vo ? `<b>${voTag}</b> ${_pdEsc(sh.audio.vo)}` : '',
            sh.audio?.sfx ? `<b>SFX:</b> ${_pdEsc(sh.audio.sfx)}` : '',
            sh.audio?.bgm ? `<b>BGM:</b> ${_pdEsc(sh.audio.bgm)}` : ''
          ].filter(Boolean).join('<br>');
          rowsHtml.push(
            `<tr>` +
            `<td class="colCode"><b>${_pdEsc(sh.id)}</b><span>${_pdEsc(sh.beat_role || '')}</span><em>${tcLabel} (${sec}s)</em></td>` +
            `<td class="colFrame">${kfSrc ? `<img src="${_pdEsc(kfSrc)}" alt="${_pdEsc(sh.id)}">` : `<div class="kfEmpty">${_pdEsc(sh.shot_size)}</div>`}</td>` +
            `<td class="colVis"><div class="hudBadge">${_pdEsc(`${sh.shot_size} · ${sh.angle} · ${sh.lens} · ${sh.camera_move} · ${sh.lighting}`)}</div><p>${_pdEsc(sh.motion_prompt || sh.keyframe_prompt)}</p>${sh.blocking ? `<div class="subNote">${L('调度：', 'Blocking: ')}${_pdEsc(sh.blocking)}</div>` : ''}</td>` +
            `<td class="colAud">${audLines || '<span class="muted">—</span>'}${sh.transition_out ? `<div class="subNote">${L('转场：', 'Cut: ')}${_pdEsc(sh.transition_out)}</div>` : ''}</td>` +
            `</tr>`
          );
        }
        sbHtml =
          `<div class="sbBlock">` +
          `<div class="sbBlockHead"><h3>${L('AV 双栏分镜与镜头表', 'AV Storyboard & Shot List')}</h3><span>${sb.shots.length} ${L('镜', 'shots')} · ${sb.total_seconds}s · ${_pdEsc(sb.aspect || '')}</span></div>` +
          `${sb.director_statement ? `<p class="dirStmt">${_pdEsc(sb.director_statement)}</p>` : ''}` +
          `<table class="avTable"><thead><tr>` +
          `<th>${L('镜号 / 时码', 'Shot / TC')}</th><th>${L('关键帧', 'Keyframe')}</th><th>${L('画面 / 摄影与调度', 'Visual / Camera & Blocking')}</th><th>${L('声音 / 旁白与转场', 'Audio / VO & Cut')}</th>` +
          `</tr></thead><tbody>${rowsHtml.join('')}</tbody></table></div>`;
      }

      sectionsHtml.push(
        `<article class="card">` +
        `<div class="cardTop"><span class="num">${String(i + 1).padStart(2, '0')}</span>` +
        `<span class="pill">${_pdEsc(d.tag || L('破局方向', 'Angle'))}</span>` +
        `<span class="sec">${L(`${d.recommended_seconds || 15}s 建议样片`, `${d.recommended_seconds || 15}s reel`)}</span>` +
        `${parent ? `<span class="crumb">${L('延展自：', 'Branched from: ')}${_pdEsc(parent.title)}</span>` : ''}</div>` +
        `<h2>${_pdEsc(d.title)}</h2>` +
        `${d.why_unexpected ? `<p class="why">${_pdEsc(d.why_unexpected)}</p>` : ''}` +
        `<div class="grid2"><div class="box"><h3>${L('标志性视觉画面', 'Key Visual Frame')}</h3><p>${_pdEsc(d.visual_metaphor)}</p></div>` +
        `${d.hook_line ? `<div class="box"><h3>${L('开场 5 秒旁白 / 金句', 'Opening 5s Hook / Line')}</h3><p class="quote">${L(`“${_pdEsc(d.hook_line)}”`, `"${_pdEsc(d.hook_line)}"`)}</p></div>` : ''}</div>` +
        `${imgsHtml.length ? `<div class="mediaGrid">${imgsHtml.join('')}</div>` : ''}` +
        `${vidsHtml.length ? `<div class="videoList">${vidsHtml.join('')}</div>` : ''}` +
        `${sbHtml}</article>`
      );
    }

    const bible = topic.bible || null;
    const hexOk = v => /^#[0-9a-fA-F]{6}$/.test(String(v || ''));
    const biblePal = Array.isArray(bible?.palette_60_30_10) ? bible.palette_60_30_10.filter(hexOk) : [];
    const mergedSwatches = [...new Set([...biblePal, ...autoSwatches.filter(hexOk)])].slice(0, 5);
    const swatchHtml = mergedSwatches.length
      ? `<div class="swatches">${mergedSwatches.map((hx, idx) => `<span class="sw"><i style="background:${hx}"></i>${idx < 3 && biblePal.length ? (idx === 0 ? '60% ' : idx === 1 ? '30% ' : '10% ') : ''}${_pdEsc(hx)}</span>`).join('')}</div>`
      : '';

    const bibleItems = bible ? [
      [L('英雄产品锁', 'Product Lock'), bible.product_block],
      [L('人物/主体特征', 'Subject Lock'), [bible.subject_static, bible.subject_dynamic].filter(Boolean).join(' · ')],
      [L('场景与时段', 'Location & Time'), bible.location_time],
      [L('布光与光比', 'Lighting'), bible.lighting_spec],
      [L('光学与镜头', 'Optics'), bible.optics_feel],
      [L('声景与节奏', 'Audio Bed'), bible.audio_bed],
      [L('商业底线', 'Rules'), bible.rules]
    ].filter(x => x[1]) : [];

    const bibleSection = (bibleItems.length || swatchHtml)
      ? `<section class="bibleCard"><div class="bibleHead"><h3>${L('视觉与连贯性圣经（Visual Bible）', 'Visual & Continuity Bible')}</h3>${swatchHtml}</div>` +
        `${bibleItems.length ? `<div class="bibleGrid">${bibleItems.map(([k, v]) => `<div class="bItem"><b>${_pdEsc(k)}</b><span>${_pdEsc(v)}</span></div>`).join('')}</div>` : ''}</section>`
      : '';

    const animJson = JSON.stringify(animSlides)
      .replace(/</g, '\\u003c')
      .replace(/>/g, '\\u003e')
      .replace(/\u2028/g, '\\u2028')
      .replace(/\u2029/g, '\\u2029');
    const animSection = animSlides.length >= 2
      ? `<section class="animBox"><div class="animHead"><h3>${L('动态故事板预演（Timed Animatic）', 'Timed Animatic Preview')}</h3><button id="animPlayBtn" type="button">${L('播放预演', 'Play Animatic')}</button></div>` +
        `<div class="animStage"><img id="animImg" src="${_pdEsc(animSlides[0].img)}" alt="animatic"><div class="animHud"><div id="animHudTop" class="animHudTop">${_pdEsc(animSlides[0].hud)}</div><div id="animHudVo" class="animHudVo">${_pdEsc(animSlides[0].vo)}</div></div></div>` +
        `<div id="animBar" class="animBar"></div></section>`
      : '';

    const title = topicDisplayTitle(topic);
    const today = new Intl.DateTimeFormat(lang === 'en' ? 'en-US' : 'zh-CN', { year: 'numeric', month: '2-digit', day: '2-digit' }).format(new Date());
    const lightExport = theme === 'light';
    const exportVars = lightExport
      ? `:root{--bg:#f4f5ef;--panel:#fcfcf9;--box:#edf0e5;--line:#d6ddd0;--ink:#182018;--why:#4c5a4b;--dim:#687667;--accent:#2a4a1a;--accent-ink:#f7fcee;--pill-bg:rgba(42,74,26,0.09);--pill-line:rgba(42,74,26,0.22);--media-bg:#edf0e5;}`
      : `:root{--bg:#111311;--panel:#181c18;--box:#141814;--line:#2a3229;--ink:#f0f2ea;--why:#a0ab9d;--dim:#788475;--accent:#d4f08c;--accent-ink:#16210c;--pill-bg:rgba(212,240,140,0.12);--pill-line:rgba(212,240,140,0.28);--media-bg:#0c0e0c;}`;

    const html = `<!doctype html>
<html lang="${lang === 'en' ? 'en' : 'zh-CN'}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>${_pdEsc(title)} · ${L('导演阐述与视觉提案', 'Director Treatment & Storyboard')}</title>
<style>
  ${exportVars}
  *{box-sizing:border-box}
  body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.66 -apple-system,BlinkMacSystemFont,"PingFang SC","Noto Sans CJK SC",sans-serif;padding:28px 18px 64px}
  main{max-width:1040px;margin:0 auto;display:grid;gap:22px}
  header.cover{border:1px solid var(--line);border-radius:18px;overflow:hidden;background:var(--panel)}
  .coverHero{width:100%;max-height:460px;object-fit:cover;display:block;background:var(--media-bg)}
  .coverBody{padding:28px 30px}
  .kicker{font-size:11.5px;letter-spacing:.14em;color:var(--accent);text-transform:uppercase;margin-bottom:8px;font-weight:600}
  h1{margin:0 0 10px;font-size:32px;line-height:1.22;font-family:"Songti SC","Noto Serif CJK SC",Georgia,serif}
  .meta{color:var(--dim);font-size:13px}
  .diag{margin-top:16px;padding:14px 16px;border-radius:10px;background:var(--box);border-left:3px solid var(--accent)}
  .diag b{display:block;font-size:12px;color:var(--accent);margin-bottom:4px}
  .bibleCard,.card,.animBox{border:1px solid var(--line);border-radius:16px;background:var(--panel);padding:22px 24px;break-inside:avoid}
  .bibleHead,.sbBlockHead,.animHead{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;margin-bottom:14px}
  .bibleHead h3,.sbBlockHead h3,.animHead h3{margin:0;font-size:15px}
  .swatches{display:flex;gap:8px;flex-wrap:wrap}
  .sw{display:inline-flex;align-items:center;gap:6px;padding:3px 9px;border-radius:999px;border:1px solid var(--line);background:var(--box);font:11.5px ui-monospace,monospace}
  .sw i{width:11px;height:11px;border-radius:50%;display:inline-block;border:1px solid rgba(0,0,0,0.15)}
  .bibleGrid{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:10px}
  .bItem{background:var(--box);border:1px solid var(--line);border-radius:10px;padding:10px 12px;display:grid;gap:3px}
  .bItem b{font-size:11.5px;color:var(--dim)}
  .bItem span{font-size:13.5px}
  .animBox{padding:18px 20px}
  .animHead button{height:32px;padding:0 14px;border-radius:8px;border:none;background:var(--accent);color:var(--accent-ink);font-weight:600;cursor:pointer}
  .animStage{position:relative;border-radius:12px;overflow:hidden;background:#0c0e0c;display:flex;align-items:center;justify-content:center;max-height:420px}
  .animStage img{max-width:100%;max-height:420px;object-fit:contain;display:block}
  .animHud{position:absolute;left:12px;right:12px;bottom:12px;padding:10px 14px;border-radius:10px;background:rgba(12,16,12,0.8);color:#f4f5ef}
  .animHudTop{font:600 11.5px ui-monospace,monospace;color:#d4f08c;margin-bottom:3px}
  .animHudVo{font-size:13.5px}
  .animBar{display:flex;gap:5px;margin-top:10px}
  .animSeg{flex:1;height:6px;border-radius:99px;border:none;background:var(--line);cursor:pointer;padding:0}
  .animSeg.isCur{background:var(--accent)}
  .cardTop{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:10px}
  .num{font:12px ui-monospace,monospace;color:var(--accent-ink);background:var(--accent);padding:2px 8px;border-radius:6px;font-weight:700}
  .pill{font-size:12px;color:var(--accent);background:var(--pill-bg);border:1px solid var(--pill-line);padding:2px 9px;border-radius:999px}
  .sec,.crumb{font-size:12px;color:var(--dim)}
  .card h2{margin:0 0 8px;font-size:22px;line-height:1.35}
  .why{margin:0 0 14px;color:var(--why)}
  .grid2{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:12px}
  .box{background:var(--box);border:1px solid var(--line);border-radius:10px;padding:12px 14px}
  .box h3{margin:0 0 4px;font-size:12px;color:var(--dim);font-weight:600}
  .box p{margin:0;font-size:14px}
  .quote{font-style:italic}
  .mediaGrid{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:14px;margin-top:16px;align-items:start}
  .frame{margin:0;border:1px solid var(--line);border-radius:10px;overflow:hidden;background:var(--media-bg)}
  .frame img{width:100%;height:auto;max-height:480px;display:block;object-fit:contain}
  .frame.isPortrait img{max-height:520px;margin:0 auto}
  .frame figcaption{padding:7px 10px;font-size:12px;color:var(--dim)}
  .videoList{display:grid;gap:12px;margin-top:14px}
  .videoCard{border:1px solid var(--line);border-radius:10px;overflow:hidden;background:var(--media-bg)}
  .videoCard video{width:100%;max-height:440px;display:block;background:#000}
  .printPoster{display:none;width:100%;max-height:360px;object-fit:contain}
  .videoFoot{display:flex;justify-content:space-between;align-items:center;padding:8px 12px;font-size:12.5px;color:var(--dim)}
  .videoFoot a{color:var(--accent);text-decoration:none}
  .sbBlock{margin-top:18px;padding-top:16px;border-top:1px solid var(--line)}
  .dirStmt{margin:0 0 12px;font-size:13.5px;color:var(--why);border-left:3px solid var(--accent);padding-left:10px}
  .avTable{width:100%;border-collapse:collapse;font-size:13px}
  .avTable th,.avTable td{border:1px solid var(--line);padding:9px 10px;vertical-align:top;text-align:left}
  .avTable th{background:var(--box);font-size:12px;color:var(--dim)}
  .colCode{width:110px;white-space:nowrap}
  .colCode b{display:block;font:700 12px ui-monospace,monospace;color:var(--accent)}
  .colCode span,.colCode em{display:block;font-size:11.5px;color:var(--dim);font-style:normal}
  .colFrame{width:170px}
  .colFrame img{width:100%;height:auto;max-height:130px;object-fit:contain;border-radius:6px;display:block;background:var(--media-bg)}
  .kfEmpty{height:76px;border-radius:6px;background:var(--box);display:flex;align-items:center;justify-content:center;font:11.5px ui-monospace,monospace;color:var(--dim)}
  .hudBadge{font:600 11px ui-monospace,monospace;color:var(--accent);margin-bottom:5px}
  .colVis p{margin:0 0 4px}
  .subNote{margin-top:5px;font-size:12px;color:var(--dim)}
  .colAud{width:230px}
  .muted{color:var(--dim)}
  footer{text-align:center;color:var(--dim);font-size:12px;margin-top:8px}
  @media (max-width:700px){.avTable,.avTable thead,.avTable tbody,.avTable tr,.avTable td{display:block;width:100%}.avTable thead{display:none}.avTable tr{margin-bottom:12px;border:1px solid var(--line);border-radius:10px;overflow:hidden}.avTable td{border:none;border-bottom:1px solid var(--line)}}
  @media print{
    body{background:#fff;color:#111;padding:0}
    .cover,.bibleCard,.card,.box,.diag,.frame,.bItem{background:#fff!important;color:#111!important;border-color:#d5dbd3!important}
    .animBox,.videoCard video{display:none!important}
    .printPoster{display:block!important}
    .avTable tr{break-inside:avoid;page-break-inside:avoid}
    .pill,.num{background:#1f2d11!important;color:#fff!important}
  }
</style>
</head>
<body>
<main>
  <header class="cover">
    ${heroCoverUrl ? `<img class="coverHero" src="${_pdEsc(heroCoverUrl)}" alt="${_pdEsc(title)}">` : ''}
    <div class="coverBody">
      <div class="kicker">${L('飞幕 FRAME · 商业导演阐述与 AV 分镜提案', 'FRAME · DIRECTOR TREATMENT & AV STORYBOARD')}</div>
      <h1>${_pdEsc(title)}</h1>
      <div class="meta">${L(`提案日期：${_pdEsc(today)} · 共 ${chosen.length} 套精选创意方向${topic.styleAnchor ? ' · 基调：' + _pdEsc(topic.styleAnchor) : ''}`, `Date: ${_pdEsc(today)} · ${chosen.length} curated directions${topic.styleAnchor ? ' · Tone: ' + _pdEsc(topic.styleAnchor) : ''}`)}</div>
      ${topic.diagnosis ? `<div class="diag"><b>${L('策略破局诊断', 'Strategic Diagnosis')}</b>${_pdEsc(topic.diagnosis)}</div>` : ''}
    </div>
  </header>
  ${bibleSection}
  ${animSection}
  ${sectionsHtml.join('\n')}
  <footer>${L('由飞幕（Frame）商业创意工作台生成 · 支持离线播放动态预演与浏览器直接打印 PDF', 'Generated by Frame Studio · Offline Timed Animatic & Print-to-PDF ready')}</footer>
</main>
${animSlides.length >= 2 ? `<script>(function(){var s=${animJson},i=0,on=false,tm=null,img=document.getElementById('animImg'),t=document.getElementById('animHudTop'),v=document.getElementById('animHudVo'),bar=document.getElementById('animBar'),btn=document.getElementById('animPlayBtn');function draw(){var c=s[i];img.src=c.img;t.textContent=c.hud;v.textContent=c.vo+(c.sfx?' | SFX: '+c.sfx:'');bar.innerHTML='';s.forEach(function(x,k){var b=document.createElement('button');b.className='animSeg'+(k===i?' isCur':'');b.onclick=function(){stop();i=k;draw();};bar.appendChild(b);});}function stop(){on=false;clearTimeout(tm);btn.textContent='${L('播放预演', 'Play Animatic')}';}function step(){if(!on)return;tm=setTimeout(function(){i=(i+1)%s.length;draw();step();},Math.max(1500,(s[i].sec||4)*1000));}btn.onclick=function(){if(on){stop();}else{on=true;btn.textContent='${L('暂停预演', 'Pause')}';step();}};draw();})();</script>` : ''}
</body>
</html>`;

    const safeName = (title.replace(/[\\/:*?"<>|]/g, '_') || L('飞幕导演提案', 'frame-treatment')) + L('_导演阐述与分镜.html', '_treatment.html');
    _pdDownload(safeName, html);
    showFormMsg(L(`已导出导演阐述与 AV 分镜提案册（含 ${chosen.length} 套方向、自动色板与离线预演）。`, `Exported Director Treatment & AV Storyboard (${chosen.length} angles).`), 5500);
  } catch (e) {
    showFormMsg(L('导出提案失败：', 'Export failed: ') + formatUserError(e, '请重试', 'please retry'), 5000);
  } finally {
    paintExportPitchBtns(topic.directions.filter(d => d.starred).length, false);
  }
}
