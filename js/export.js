'use strict';

// ---------- Client Pitch Standalone HTML Export ----------
function escapeHtml(str) {
  return String(str || '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

async function fetchImageAsDataUrl(url, jobId = '') {
  if (jobId) {
    const domImg = document.querySelector(`.mediaThumbBtn img[data-job-id="${jobId}"]`);
    if (domImg && domImg.complete && domImg.naturalWidth > 0) {
      const fast = imgToJpegDataUrl(domImg, 1280);
      if (fast) return fast;
    }
  }
  const ctrl = new AbortController();
  const t = setTimeout(() => ctrl.abort(), 10000);
  try {
    const res = await fetch(url, { credentials: 'same-origin', signal: ctrl.signal });
    if (!res.ok) return '';
    const blob = await res.blob();
    const compact = await makeThumbDataUrl(blob, 1280);
    if (compact) return compact;
    return await new Promise(resolve => {
      const fr = new FileReader();
      fr.onload = () => resolve(typeof fr.result === 'string' ? fr.result : '');
      fr.onerror = () => resolve('');
      fr.readAsDataURL(blob);
    });
  } catch {
    return '';
  } finally {
    clearTimeout(t);
  }
}

const shareFileCache = new Map();

function canShareMediaFile(isImage) {
  if (typeof navigator === 'undefined' || typeof navigator.share !== 'function' || typeof navigator.canShare !== 'function' || typeof File === 'undefined') return false;
  const isTouchMobile = /iPhone|iPad|iPod|Android/i.test(navigator.userAgent || '') || (navigator.maxTouchPoints > 1 && /Macintosh/i.test(navigator.userAgent || ''));
  if (!isTouchMobile) return false;
  try {
    return navigator.canShare({ files: [new File(['x'], isImage ? 'a.png' : 'a.mp4', { type: isImage ? 'image/png' : 'video/mp4' })] });
  } catch {
    return false;
  }
}

async function fetchBlobWithProgress(url, onPct) {
  const res = await fetch(url, { credentials: 'same-origin' });
  if (!res.ok) throw new Error(L(`原片拉取失败（HTTP ${res.status}）`, `Failed to fetch media (HTTP ${res.status})`));
  const total = Number(res.headers.get('Content-Length') || 0);
  if (!total || !res.body || typeof res.body.getReader !== 'function') return await res.blob();
  const reader = res.body.getReader();
  const chunks = [];
  let loaded = 0;
  let lastPct = -1;
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    chunks.push(value);
    loaded += value.byteLength;
    const pct = Math.min(99, Math.round((loaded / total) * 100));
    if (pct !== lastPct) {
      lastPct = pct;
      onPct(pct);
    }
  }
  return new Blob(chunks, { type: res.headers.get('Content-Type') || 'application/octet-stream' });
}

function mediaDownloadName(j) {
  if (j && typeof j.download_name === 'string' && /^[a-z0-9][a-z0-9._-]{1,48}$/i.test(j.download_name)) {
    return j.download_name;
  }
  return 'frame-' + String(j?.id || 'file').slice(0, 4) + (jobKind(j) === 'image' ? '.png' : '.mp4');
}

async function saveMediaToPhotos(j, btn, notify) {
  const isImage = jobKind(j) === 'image';
  const dlName = mediaDownloadName(j);
  const mime = isImage ? 'image/png' : 'video/mp4';
  const actionHint = isImage ? L('「保存图像」', '"Save Image"') : L('「保存视频」', '"Save Video"');
  const cacheKey = j.id + ':' + (j.media_ver || '') + ':' + dlName;
  const defaultLabel = L('存相册', 'Save to Photos');
  const say = msg => {
    if (typeof notify === 'function') notify(msg);
    else showJobsMsg(msg, 5000);
  };
  let file = shareFileCache.get(cacheKey);
  try {
    if (!file) {
      btn.disabled = true;
      btn.textContent = L('准备中…', 'Preparing…');
      let blob;
      try {
        blob = await fetchBlobWithProgress(mediaUrl(j), pct => {
          btn.textContent = L(`准备中 ${pct}%`, `Preparing ${pct}%`);
        });
      } catch (firstErr) {
        if (firstErr?.name === 'TypeError' || /load failed|failed to fetch|network/i.test(firstErr?.message || '')) {
          await new Promise(r => setTimeout(r, 350));
          blob = await fetchBlobWithProgress(mediaUrl(j), pct => {
            btn.textContent = L(`准备中 ${pct}%`, `Preparing ${pct}%`);
          });
        } else {
          throw firstErr;
        }
      }
      file = new File([blob], dlName, { type: mime });
      if (shareFileCache.size >= 3) shareFileCache.delete(shareFileCache.keys().next().value);
      shareFileCache.set(cacheKey, file);
    }
    btn.disabled = false;
    btn.textContent = defaultLabel;
    // Pass only { files } so iOS Safari Share Sheet always surfaces "Save Video / Save Image".
    await navigator.share({ files: [file] });
    say(isImage ? '' : L('选「保存视频」存相册，微信点「照片」发即为视频', 'Choose "Save Video" to keep in Photos'));
  } catch (e) {
    btn.disabled = false;
    if (e?.name === 'AbortError') {
      btn.textContent = defaultLabel;
      return;
    }
    if (e?.name === 'NotAllowedError' && file) {
      btn.textContent = L('再点一下存相册', 'Tap again to Save');
      say(L(`已备好，再点一下后选${actionHint}`, `Ready. Tap again then choose ${actionHint}`));
      return;
    }
    btn.textContent = defaultLabel;
    const isNet = e?.name === 'TypeError' || /load failed|failed to fetch|network/i.test(e?.message || '');
    say(isNet ? L('网络波动，请重试', 'Network hiccup, please retry') : formatUserError(e, '保存失败，请重试', 'Save failed, please retry'));
  }
}

function downloadTextFile(filename, text, mime = 'text/plain;charset=utf-8') {
  const blob = new Blob([text], { type: mime });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = filename;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 2500);
}

function paintExportPitchBtns(starredN, busy = false) {
  const tip = busy
    ? L('打包中…', 'Packing…')
    : (starredN ? L(`导出提案 (${starredN})`, `Export Deck (${starredN})`) : L('导出提案', 'Export Deck'));
  for (const b of [$('exportPitchBtn'), $('exportPitchBtn2')].filter(Boolean)) {
    b.disabled = busy;
    if (busy) b.dataset.busy = '1';
    else delete b.dataset.busy;
    b.classList.toggle('isSpin', busy);
    b.title = tip;
    b.setAttribute('aria-label', tip);
    if (starredN > 0 && !busy) {
      b.replaceChildren(svgIcon('download', 14), tx('b', String(starredN), 'btnBadge'));
    } else {
      b.replaceChildren(svgIcon(busy ? 'refresh' : 'download', 14));
    }
  }
}

async function exportPitchHtml() {
  const topic = currentTopic();
  if (!topic.directions.length) {
    showFormMsg(L('先发散出至少一个创意方向，再导出提案。', 'Generate at least one creative angle before exporting.'), 3500);
    return;
  }
  const initStarred = topic.directions.filter(d => d.starred).length;
  paintExportPitchBtns(initStarred, true);
  showFormMsg(L('正在打包视觉提案页…', 'Packaging visual pitch deck…'));
  try {
    const starred = topic.directions.filter(d => d.starred);
    const chosen = starred.length ? starred : topic.directions;
    const dirMap = new Map(topic.directions.map(d => [d.id, d]));

    const sectionsHtml = [];
    for (let i = 0; i < chosen.length; i++) {
      const d = chosen[i];
      const parent = d.parentId ? dirMap.get(d.parentId) : null;
      const imgsHtml = [];
      for (const ref of d.imageJobs || []) {
        const j = findJobById(ref.id);
        if (!j || j.state !== 'done' || !j.media_ready) continue;
        const abs = new URL(mediaUrl(j), location.href).href;
        const dataUrl = await fetchImageAsDataUrl(thumbUrl(j, 'lg'), j.id);
        imgsHtml.push(`<figure class="frame"><img src="${escapeHtml(dataUrl || abs)}" alt="${escapeHtml(d.title)} ${L('概念帧', 'concept frame')}"><figcaption>${L('视觉概念帧', 'Visual Concept Frame')}</figcaption></figure>`);
      }
      const vidsHtml = [];
      for (const ref of d.videoJobs || []) {
        const j = findJobById(ref.id);
        if (!j || j.state !== 'done' || !j.media_ready) continue;
        const abs = new URL(mediaUrl(j), location.href).href;
        const dlHref = abs + (abs.includes('?') ? '&' : '?') + 'download=1';
        vidsHtml.push(`<div class="videoCard"><video controls playsinline preload="metadata" src="${escapeHtml(abs)}"></video><div class="videoFoot"><span>${L(`${j.seconds || d.recommended_seconds} 秒动态概念样片`, `${j.seconds || d.recommended_seconds}s Concept Reel`)}</span><a href="${escapeHtml(dlHref)}" download="${escapeHtml(mediaDownloadName(j))}" target="_blank" rel="noopener">${L('打开 / 下载原片', 'Open / Download HD')}</a></div></div>`);
      }

      sectionsHtml.push(`
        <article class="card">
          <div class="cardTop">
            <span class="num">${String(i + 1).padStart(2, '0')}</span>
            <span class="pill">${escapeHtml(d.tag || L('破局方向', 'Angle'))}</span>
            <span class="sec">${L(`${d.recommended_seconds || 15}s 建议样片`, `${d.recommended_seconds || 15}s reel`)}</span>
            ${parent ? `<span class="crumb">${L('延展自：', 'Branched from: ')}${escapeHtml(parent.title)}</span>` : ''}
          </div>
          <h2>${escapeHtml(d.title)}</h2>
          ${d.why_unexpected ? `<p class="why">${escapeHtml(d.why_unexpected)}</p>` : ''}
          <div class="grid2">
            <div class="box"><h3>${L('标志性视觉画面', 'Key Visual Frame')}</h3><p>${escapeHtml(d.visual_metaphor)}</p></div>
            ${d.hook_line ? `<div class="box"><h3>${L('开场 5 秒旁白 / 金句', 'Opening 5s Hook / Line')}</h3><p class="quote">${L(`“${escapeHtml(d.hook_line)}”`, `"${escapeHtml(d.hook_line)}"`)}</p></div>` : ''}
          </div>
          ${imgsHtml.length ? `<div class="mediaGrid">${imgsHtml.join('')}</div>` : ''}
          ${vidsHtml.length ? `<div class="videoList">${vidsHtml.join('')}</div>` : ''}
        </article>
      `);
    }

    const title = topicDisplayTitle(topic);
    const today = new Intl.DateTimeFormat(lang === 'en' ? 'en-US' : 'zh-CN', { year: 'numeric', month: '2-digit', day: '2-digit' }).format(new Date());
    const lightExport = theme === 'light';
    const exportVars = lightExport
      ? `:root{--bg:#f4f5ef;--panel:#fcfcf9;--box:#f3f6ee;--line:#d6ddd0;--hdr-bg:linear-gradient(135deg,#f6f9f1,#edf2e6);--hdr-line:#cad6c0;--ink:#182018;--why:#3a4938;--dim:#4c5a4b;--accent:#2e4e1d;--accent-ink:#f7fcee;--pill-bg:#e5f1d3;--pill-line:#b6d196;--quote:#2b4a1b;--media-bg:#e8ede2;}`
      : `:root{--bg:#101310;--panel:#171c18;--box:#121712;--line:#2e382d;--hdr-bg:linear-gradient(135deg,#1a2319,#121712);--hdr-line:#3c4a38;--ink:#eff1e8;--why:#d1dcc9;--dim:#9ca899;--accent:#dff49c;--accent-ink:#1f2d11;--pill-bg:#222e1d;--pill-line:#3e5533;--quote:#ebf7cc;--media-bg:#0b0e0b;}`;
    const html = `<!doctype html>
<html lang="${lang === 'en' ? 'en' : 'zh-CN'}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>${escapeHtml(title)} · ${L('创意视觉提案', 'Creative Pitch Deck')}</title>
<style>
  ${exportVars}
  *{box-sizing:border-box}
  body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.68 -apple-system,BlinkMacSystemFont,"PingFang SC","Noto Sans CJK SC",sans-serif;padding:32px 20px 64px}
  main{max-width:960px;margin:0 auto;display:grid;gap:22px}
  header{border:1px solid var(--hdr-line);border-radius:16px;padding:28px 30px;background:var(--hdr-bg)}
  .kicker{font-size:12px;letter-spacing:.12em;color:var(--accent);text-transform:uppercase;margin-bottom:8px}
  h1{margin:0 0 10px;font-size:32px;line-height:1.25;font-family:"Songti SC","Noto Serif CJK SC",Georgia,serif}
  .meta{color:var(--dim);font-size:13px}
  .diag{margin-top:16px;padding:14px 16px;border-radius:10px;background:var(--box);border-left:3px solid var(--accent)}
  .diag b{display:block;font-size:12px;color:var(--accent);margin-bottom:4px}
  .card{border:1px solid var(--line);border-radius:14px;background:var(--panel);padding:24px 26px;break-inside:avoid}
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
  .quote{color:var(--quote);font-style:italic}
  .mediaGrid{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:12px;margin-top:16px}
  .frame{margin:0;border:1px solid var(--line);border-radius:10px;overflow:hidden;background:var(--media-bg)}
  .frame img{width:100%;display:block;aspect-ratio:16/10;object-fit:cover}
  .frame figcaption{padding:7px 10px;font-size:12px;color:var(--dim)}
  .videoList{display:grid;gap:12px;margin-top:14px}
  .videoCard{border:1px solid var(--line);border-radius:10px;overflow:hidden;background:var(--media-bg)}
  .videoCard video{width:100%;max-height:420px;display:block;background:#000}
  .videoFoot{display:flex;justify-content:space-between;align-items:center;padding:8px 12px;font-size:12.5px;color:var(--dim)}
  .videoFoot a{color:var(--accent);text-decoration:none}
  footer{text-align:center;color:var(--dim);font-size:12px;margin-top:10px}
  @media print{
    body{background:#fff;color:#111;padding:0}
    header,.card,.box,.diag,.frame{background:#fff!important;color:#111!important;border-color:#d5dbd3!important}
    .why,.meta,.sec,.crumb,.frame figcaption{color:#444!important}
    .pill,.num{background:#1f2d11!important;color:#fff!important}
    .quote{color:#1f2d11!important}
  }
</style>
</head>
<body>
<main>
  <header>
    <div class="kicker">${L('飞幕 FRAME · 商业创意与视觉提案', 'FRAME · CREATIVE & VISUAL PITCH')}</div>
    <h1>${escapeHtml(title)}</h1>
    <div class="meta">${L(`提案日期：${escapeHtml(today)} · 共 ${chosen.length} 套精选创意方向${topic.styleAnchor ? ' · 视觉基调：' + escapeHtml(topic.styleAnchor) : ''}`, `Date: ${escapeHtml(today)} · ${chosen.length} curated creative angles${topic.styleAnchor ? ' · Tone: ' + escapeHtml(topic.styleAnchor) : ''}`)}</div>
    ${topic.diagnosis ? `<div class="diag"><b>${L('策略破局诊断', 'Strategic Diagnosis')}</b>${escapeHtml(topic.diagnosis)}</div>` : ''}
  </header>
  ${sectionsHtml.join('\n')}
  <footer>${L('由飞幕（Frame）商业创意工作台生成 · 可直接浏览器打印为 PDF 交付客户', 'Generated by Frame Studio · Print directly to PDF from your browser')}</footer>
</main>
</body>
</html>`;

    const safeName = (title.replace(/[\\/:*?"<>|]/g, '_') || L('飞幕创意提案', 'frame-pitch')) + L('_商业提案.html', '_pitch.html');
    downloadTextFile(safeName, html, 'text/html;charset=utf-8');
    showFormMsg(L(`已导出甲方提案页（含 ${chosen.length} 个创意方向与离线概念图），可直接发给客户或打印为 PDF。`, `Exported pitch deck (${chosen.length} angles with offline concept frames). Ready to share or print to PDF.`), 5500);
  } catch (e) {
    showFormMsg(L('导出提案页失败：', 'Export failed: ') + formatUserError(e, '请重试', 'please retry'), 5000);
  } finally {
    paintExportPitchBtns(topic.directions.filter(d => d.starred).length, false);
  }
}
