'use strict';

// ---------- Media Share Helpers & Lazy Pitch Export Entry (clean76) ----------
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
  if (!res.ok) throw new Error(L('原片拉取失败，请稍后重试', 'Failed to fetch media. Please retry.'));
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

function paintExportPitchBtns(starredN, busy = false) {
  const sig = `${starredN}|${busy ? 1 : 0}|${lang}`;
  const tip = busy
    ? L('打包中…', 'Packing…')
    : (starredN ? L(`导出提案 (${starredN})`, `Export Deck (${starredN})`) : L('导出提案', 'Export Deck'));
  for (const b of [$('exportPitchBtn'), $('exportPitchBtn2')].filter(Boolean)) {
    if (b.dataset.btnSig === sig) continue;
    b.dataset.btnSig = sig;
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

let _pitchDeckLazyPromise = null;
function loadPitchDeckLazy() {
  if (typeof _exportDirectorPitchDeckImpl === 'function') return Promise.resolve();
  if (_pitchDeckLazyPromise) return _pitchDeckLazyPromise;
  _pitchDeckLazyPromise = new Promise((resolve, reject) => {
    const s = document.createElement('script');
    s.src = 'js/pitch-deck-lazy.js?v=clean86';
    s.async = true;
    s.onload = () => resolve();
    s.onerror = () => { _pitchDeckLazyPromise = null; reject(new Error('Failed to load pitch deck chunk')); };
    document.head.append(s);
  });
  return _pitchDeckLazyPromise;
}

async function exportPitchHtml() {
  try {
    await loadPitchDeckLazy();
    if (typeof _exportDirectorPitchDeckImpl === 'function') return await _exportDirectorPitchDeckImpl();
    await loadModalsLazy();
    if (typeof _exportPitchHtmlImpl === 'function') return await _exportPitchHtmlImpl();
  } catch {
    showFormMsg(L('导出模块加载失败，请重试', 'Could not load export module. Please retry.'), 3500);
  }
}
