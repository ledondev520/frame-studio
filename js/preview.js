'use strict';

// ---------- Preview modal & ultra-light fast loading ----------
let previewWatch = 0;
let previewStripTimer = 0;
let previewAbort = null;
let previewBlobUrl = '';
let previewLoadGen = 0;

function clearPreview() {
  if (typeof clearPreviewTools === 'function') clearPreviewTools();
  previewLoadGen++;
  clearTimeout(previewStripTimer);
  previewStripTimer = 0;
  if (previewAbort) {
    try { previewAbort.abort(); } catch {}
    previewAbort = null;
  }
  if (previewBlobUrl) {
    try { URL.revokeObjectURL(previewBlobUrl); } catch {}
    previewBlobUrl = '';
  }
  stopPlaybackCheck();
  stopPlaybackCheck = () => {};
  clearInterval(previewWatch);
  previewWatch = 0;
  const frame = $('frame');
  for (const v of frame.querySelectorAll('video')) {
    v.onwaiting = null;
    v.onplaying = null;
    v.onloadeddata = null;
    v.oncanplay = null;
    v.onerror = null;
    v.onloadedmetadata = null;
    v.pause();
    v.removeAttribute('src');
    v.load();
  }
  frame.replaceChildren();
}

function mediaUrl(j, preview = false, bust = 0) {
  const tok = j.watch_token || jobToken(j.id);
  const q = [];
  if (preview && j.media_ver) q.push('v=' + encodeURIComponent(j.media_ver));
  if (tok) q.push('token=' + encodeURIComponent(tok));
  if (bust) q.push('r=' + bust);
  return 'api/' + (preview ? 'preview/' : 'media/') + encodeURIComponent(j.id) + (q.length ? '?' + q.join('&') : '');
}

function thumbUrl(j, size = 'sm') {
  const tok = j.watch_token || jobToken(j.id);
  const q = ['size=' + (size === 'lg' ? 'lg' : 'sm'), 'f=2'];
  if (j.media_ver) q.push('v=' + encodeURIComponent(j.media_ver));
  if (tok) q.push('token=' + encodeURIComponent(tok));
  return 'api/thumb/' + encodeURIComponent(j.id) + '?' + q.join('&');
}

function stripUrl(j) {
  const tok = j.watch_token || jobToken(j.id);
  const q = [];
  if (j.media_ver) q.push('v=' + encodeURIComponent(j.media_ver));
  if (tok) q.push('token=' + encodeURIComponent(tok));
  return 'api/strip/' + encodeURIComponent(j.id) + (q.length ? '?' + q.join('&') : '');
}

const PREVIEW_CACHE_MAX_BYTES = 1.5 * 1024 * 1024;
const STREAM_DIRECT_BYTES = 360 * 1024;
const IMAGE_CACHE_MAX_BYTES = 4 * 1024 * 1024;
let IMG_FETCH_ACCEPT = 'image/avif,image/webp,image/*,*/*;q=0.8';
(() => {
  try {
    const probe = new Image();
    probe.onerror = () => { IMG_FETCH_ACCEPT = 'image/webp,image/*,*/*;q=0.8'; };
    probe.src = 'data:image/avif;base64,AAAAIGZ0eXBhdmlmAAAAAGF2aWZtaWYxbWlhZk1BMUIAAADybWV0YQAAAAAAAAAoaGRscgAAAAAAAAAAcGljdAAAAAAAAAAAAAAAAGxpYmF2aWYAAAAADnBpdG0AAAAAAAEAAAAeaWxvYwAAAABEAAABAAEAAAABAAABGgAAAB0AAAAoaWluZgAAAAAAAQAAABppbmZlAgAAAAABAABhdjAxQ29sb3IAAAAAamlwcnAAAABLaXBjbwAAABRpc3BlAAAAAAAAAAEAAAABAAAAEHBpeGkAAAAAAwgICAAAAAxhdjFDgQ0MAAAAABNjb2xybmNseAABAA0ABoAAAAAXaXBtYQAAAAAAAAABAAEEAQKDBAAAACVtZGF0EgAKCBgANogQEAwgMg8f8D///8WfhwB8+ErK42A=';
  } catch {}
})();
const PreviewCache = (() => {
  const NAME = 'yingshi-preview-v3';
  const MAX_DISK = 48;
  const MAX_MEM = 24;
  const mem = new Map();
  const useSwThumbDisk = () => typeof navigator !== 'undefined' && 'serviceWorker' in navigator;
  function keyFor(j, kind = 'video') {
    const path = kind === 'image'
      ? 'api/thumb/' + encodeURIComponent(j.id) + '?size=lg&f=2&v=' + encodeURIComponent(j.media_ver || 'v2')
      : 'api/preview/' + encodeURIComponent(j.id) + '?v=' + encodeURIComponent(j.media_ver || 'v2');
    return new URL(path, location.href).href;
  }
  function touchMem(k, blob) {
    mem.delete(k);
    mem.set(k, blob);
    while (mem.size > MAX_MEM) mem.delete(mem.keys().next().value);
  }
  async function get(j, kind = 'video') {
    const k = keyFor(j, kind);
    if (mem.has(k)) {
      const hit = mem.get(k);
      touchMem(k, hit);
      return hit;
    }
    // Images unify disk caching in SW feimu-thumb-v3; PreviewCache only keeps memory LRU + video disk cache
    if (kind === 'image' && useSwThumbDisk()) return null;
    if (typeof caches === 'undefined') return null;
    try {
      const box = await caches.open(NAME);
      const hit = await box.match(k);
      if (!hit) return null;
      const blob = await hit.blob();
      if (blob.size > 0) {
        touchMem(k, blob);
        return blob;
      }
    } catch {}
    return null;
  }
  async function put(j, blob, kind = 'video') {
    const limit = kind === 'image' ? IMAGE_CACHE_MAX_BYTES : PREVIEW_CACHE_MAX_BYTES;
    if (!blob || blob.size <= 0 || blob.size > limit) return;
    const k = keyFor(j, kind);
    touchMem(k, blob);
    if (kind === 'image' && useSwThumbDisk()) return;
    if (typeof caches === 'undefined') return;
    try {
      const box = await caches.open(NAME);
      const ctype = blob.type || (kind === 'image' ? 'image/jpeg' : 'video/mp4');
      await box.put(k, new Response(blob, { headers: { 'Content-Type': ctype } }));
      const keys = await box.keys();
      if (keys.length > MAX_DISK) {
        await Promise.all(keys.slice(0, keys.length - MAX_DISK).map(old => box.delete(old)));
      }
    } catch {}
  }
  return { get, put };
})();

const warmingPreviews = new Map();

function warmPreview(j) {
  if (!j || jobKind(j) !== 'video' || j.state !== 'done' || !j.media_ready || j.preview_status !== 'ready') return;
  if ((j.total_seconds || j.seconds || 0) > 45) return;
  if (warmingPreviews.has(j.id)) return;
  const p = (async () => {
    try {
      if (await PreviewCache.get(j)) return;
      const ctrl = new AbortController();
      const timer = setTimeout(() => ctrl.abort(), 12000);
      try {
        const res = await fetch(mediaUrl(j, true), { credentials: 'same-origin', signal: ctrl.signal });
        if (!res.ok) return;
        const total = Number(res.headers.get('Content-Length') || 0);
        if (total > PREVIEW_CACHE_MAX_BYTES) {
          ctrl.abort();
          return;
        }
        const blob = await res.blob();
        if (blob.size > 0 && blob.size <= PREVIEW_CACHE_MAX_BYTES) {
          await PreviewCache.put(j, blob);
        }
      } finally {
        clearTimeout(timer);
      }
    } catch {} finally {
      warmingPreviews.delete(j.id);
    }
  })();
  warmingPreviews.set(j.id, p);
}

function warmImagePreview(j) {
  if (!j || jobKind(j) !== 'image' || j.state !== 'done' || !j.media_ready) return;
  const conn = navigator.connection;
  if (conn && (conn.saveData || /^(?:slow-2g|2g)$/.test(conn.effectiveType || ''))) return;
  const key = 'img:' + j.id;
  if (warmingPreviews.has(key)) return;
  const p = (async () => {
    try {
      if (await PreviewCache.get(j, 'image')) return;
      const ctrl = new AbortController();
      const timer = setTimeout(() => ctrl.abort(), 10000);
      try {
        const res = await fetch(thumbUrl(j, 'lg'), { credentials: 'same-origin', headers: { Accept: IMG_FETCH_ACCEPT }, signal: ctrl.signal });
        if (!res.ok) return;
        const blob = await res.blob();
        if (blob.size > 0 && blob.size <= IMAGE_CACHE_MAX_BYTES) {
          await PreviewCache.put(j, blob, 'image');
        }
      } finally {
        clearTimeout(timer);
      }
    } catch {} finally {
      warmingPreviews.delete(key);
    }
  })();
  warmingPreviews.set(key, p);
}

function bindHoverWarm(el, j) {
  if (!el || !j || j.state !== 'done' || !j.media_ready) return;
  const isImg = jobKind(j) === 'image';
  const warmFn = () => (isImg ? warmImagePreview(j) : warmPreview(j));
  let t = 0;
  el.addEventListener('pointerenter', e => {
    if (e.pointerType !== 'mouse') return;
    clearTimeout(t);
    t = setTimeout(warmFn, isImg ? 50 : 60);
  });
  el.addEventListener('pointerleave', () => clearTimeout(t));
  el.addEventListener('touchstart', warmFn, { passive: true });
}

let _idlePrewarmTimer = 0;
let _idlePrewarmKey = '';
function scheduleTopPreviewPrewarm(pageItems, force = false) {
  const conn = navigator.connection;
  if (conn && (conn.saveData || /^(?:slow-2g|2g)$/.test(conn.effectiveType || ''))) return;
  const lib = $('workLibrary');
  if (lib && (lib.hidden || (typeof studioMode !== 'undefined' && studioMode === 'pitch'))) return;
  const vids = (pageItems || [])
    .filter(j => j && jobKind(j) === 'video' && j.state === 'done' && j.media_ready && j.preview_status === 'ready' && (j.total_seconds || j.seconds || 0) <= 45)
    .slice(0, 4);
  const imgs = (pageItems || [])
    .filter(j => j && jobKind(j) === 'image' && j.state === 'done' && j.media_ready)
    .slice(0, 2);
  if (!vids.length && !imgs.length) return;
  const sig = [...vids, ...imgs].map(j => j.id).join(',');
  if (!force && sig === _idlePrewarmKey) return;
  _idlePrewarmKey = sig;
  clearTimeout(_idlePrewarmTimer);
  const queue = [...vids.map(j => () => warmPreview(j)), ...imgs.map(j => () => warmImagePreview(j))];
  const launch = () => {
    let cursor = 0;
    const pump = () => {
      if (cursor >= queue.length) return;
      const fn = queue[cursor++];
      try { fn(); } catch {}
      if (cursor < queue.length) setTimeout(pump, 120);
    };
    pump();
    if (queue.length > 1) setTimeout(pump, 40);
  };
  _idlePrewarmTimer = setTimeout(() => {
    if (force) launch();
    else if (typeof requestIdleCallback === 'function') requestIdleCallback(launch, { timeout: 1200 });
    else launch();
  }, force ? 80 : 300);
}

function playPreview(v, readyMsg = '') {
  v.play().catch(e => {
    if (!$('frame').contains(v)) return;
    v.dataset.playError = e.name;
    $('previewStatus').textContent = e.name === 'NotAllowedError'
      ? (readyMsg || L('点画面即可播放', 'Tap video to play'))
      : L('播放失败，请重试', 'Playback failed, please retry');
    $('retryPreview').hidden = false;
  });
}

function checkPlayback(v, j) {
  const run = new URLSearchParams(location.search).get('playback_check');
  if (!/^[a-f0-9]{16}$/.test(run || '')) return () => {};
  const start = performance.now();
  const events = [];
  const controller = new AbortController();
  let active = true;
  let probeTimer;
  for (const event of ['loadedmetadata', 'loadeddata', 'playing', 'waiting', 'stalled', 'error']) {
    v.addEventListener(event, () => {
      events.push([event, Math.round(v.currentTime * 10) / 10, v.readyState]);
      if (events.length > 12) events.shift();
    });
  }
  const timer = setTimeout(async () => {
    let bytes = 0;
    let status = 0;
    let probeError = '';
    let total = 0;
    const began = performance.now();
    probeTimer = setTimeout(() => controller.abort(), 12000);
    try {
      const res = await fetch(mediaUrl(j, true), {
        headers: { Range: 'bytes=0-65535' },
        cache: 'no-store',
        signal: controller.signal
      });
      status = res.status;
      total = Number((res.headers.get('Content-Range') || '').split('/')[1]) || 0;
      if (res.ok) {
        const reader = res.body.getReader();
        while (true) {
          const chunk = await reader.read();
          if (chunk.done) break;
          bytes += chunk.value.length;
        }
      }
    } catch (e) {
      probeError = e.name;
    } finally {
      clearTimeout(probeTimer);
    }
    if (!active) return;
    const report = {
      run,
      elapsed: Math.round(performance.now() - start),
      seconds: Math.round(v.currentTime * 10) / 10,
      ready: v.readyState,
      network: v.networkState,
      paused: v.paused,
      error: v.error?.code || 0,
      playError: v.dataset.playError || '',
      buffered: v.buffered.length ? v.buffered.end(v.buffered.length - 1) : 0,
      status,
      bytes,
      total,
      bps: Math.round(bytes / ((performance.now() - began) / 1000)),
      probeError,
      events
    };
    try {
      const res = await fetch('api/health?playback_check=' + encodeURIComponent(btoa(JSON.stringify(report))), { cache: 'no-store' });
      if (active && res.ok) $('previewStatus').textContent += L(' 检测结果已送达。', ' Diagnostics delivered.');
    } catch {
      if (active) $('previewStatus').textContent += L(' 检测结果发送失败。', ' Diagnostics failed.');
    }
  }, 10000);
  return () => {
    active = false;
    clearTimeout(timer);
    clearTimeout(probeTimer);
    controller.abort();
  };
}

function syncPreviewChrome(j) {
  const image = j.kind === 'image';
  $('previewHeading').textContent = image ? L('图片', 'Image') : L('视频', 'Video');
  const dl = $('downloadFilm');
  const dlTip = image ? L('下载原图', 'Download') : L('下载高清', 'Download HD');
  dl.download = mediaDownloadName(j);
  dl.title = dlTip;
  dl.setAttribute('aria-label', dlTip);
  dl.replaceChildren(svgIcon('download', 15));
  const saveBtn = $('saveToPhotos');
  if (saveBtn && !saveBtn.disabled) saveBtn.textContent = L('存相册', 'Save to Photos');
  const rt = $('retryPreview');
  if (rt) {
    const rTip = L('重试', 'Retry');
    rt.title = rTip;
    rt.setAttribute('aria-label', rTip);
    rt.replaceChildren(svgIcon('refresh', 15));
  }
  const qaBtn = $('qaFromPreview');
  if (qaBtn) {
    const canQa = j.state === 'done' && j.media_ready;
    qaBtn.hidden = !canQa;
    qaBtn.classList.remove('qaPass', 'qaWarn', 'qaFail');
    if (canQa) {
      const v = j.qa?.verdict || '';
      const iconName = v === 'PASS' ? 'check' : ((v === 'REVIEW' || v === 'REJECT') ? 'alert' : 'pulse');
      if (v === 'PASS') qaBtn.classList.add('qaPass');
      else if (v === 'REVIEW') qaBtn.classList.add('qaWarn');
      else if (v === 'REJECT') qaBtn.classList.add('qaFail');
      const tip = qaSummaryText(j.qa);
      qaBtn.title = tip;
      qaBtn.setAttribute('aria-label', tip);
      qaBtn.replaceChildren(svgIcon(iconName, 15));
      qaBtn.disabled = false;
      qaBtn.onclick = async () => {
        if (qaBtn.disabled) return;
        qaBtn.disabled = true;
        $('previewStatus').textContent = L('AI 质检中…', 'Running QA…');
        try {
          const qa = await runJobQa(j, { force: Boolean(j.qa) });
          $('previewStatus').textContent = qaSummaryText(qa);
          syncPreviewChrome(j);
          if (typeof renderJobs === 'function') renderJobs();
        } catch (err) {
          $('previewStatus').textContent = err?.message || L('质检失败', 'QA failed');
          qaBtn.disabled = false;
        }
      };
    }
  }
  if (typeof syncPreviewRefineBtn === 'function') syncPreviewRefineBtn(j);
  syncPreviewNav();
}

function renderPreview(j, forceReload = false) {
  const image = j.kind === 'image';
  const frame = $('frame');
  const fsEl = document.fullscreenElement || document.webkitFullscreenElement;
  if (!forceReload && fsEl && frame.contains(fsEl)) return;
  const state = image ? 'ready' : (j.preview_status || 'pending');
  const key = j.id + ':' + state;
  if (!forceReload && frame.dataset.preview === key) return;
  frame.dataset.preview = key;

  clearPreview();
  const gen = previewLoadGen;
  $('retryPreview').hidden = true;

  const rawUrl = mediaUrl(j);
  const canSave = canShareMediaFile(image);
  const saveBtn = $('saveToPhotos');
  if (saveBtn) {
    saveBtn.hidden = !canSave;
    saveBtn.disabled = false;
    saveBtn.textContent = L('存相册', 'Save to Photos');
    saveBtn.onclick = canSave ? () => saveMediaToPhotos(j, saveBtn, m => { $('previewStatus').textContent = m; }) : null;
  }
  $('downloadFilm').hidden = canSave;
  $('downloadFilm').href = rawUrl + (rawUrl.includes('?') ? '&' : '?') + 'download=1';
  syncPreviewChrome(j);

  if (image) {
    const img = document.createElement('img');
    const smUrl = thumbUrl(j, 'sm');
    const lightUrl = thumbUrl(j, 'lg') + (forceReload ? '&r=' + Date.now() : '');
    img.alt = j.brief || L('生成图片', 'Generated image');
    img.decoding = 'async';
    // 0ms instant open: paint cached small thumbnail first, then upgrade seamlessly to lg after decode()
    img.src = smUrl;
    $('previewStatus').textContent = '';
    img.onload = () => {
      if (gen !== previewLoadGen) return;
      $('previewStatus').textContent = '';
      $('retryPreview').hidden = true;
    };
    img.onerror = () => {
      if (gen !== previewLoadGen) return;
      if (!img.dataset.fb) {
        img.dataset.fb = '1';
        img.src = rawUrl;
        return;
      }
      $('previewStatus').textContent = L('加载中断，请重试', 'Load interrupted, please retry');
      $('retryPreview').hidden = false;
    };
    frame.replaceChildren(img);
    if (typeof mountPreviewInteractiveTools === 'function') mountPreviewInteractiveTools(j, img);

    const swapDecoded = async nextUrl => {
      const hi = new Image();
      hi.decoding = 'async';
      hi.src = nextUrl;
      try {
        if (typeof hi.decode === 'function') await hi.decode();
      } catch {}
      if (gen !== previewLoadGen || previewJob !== j.id) return false;
      img.src = nextUrl;
      return true;
    };

    (async () => {
      if (!forceReload) {
        let cached = await PreviewCache.get(j, 'image');
        if (gen !== previewLoadGen || previewJob !== j.id) return;
        const imgWarmKey = 'img:' + j.id;
        if (!cached && warmingPreviews.has(imgWarmKey)) {
          await warmingPreviews.get(imgWarmKey);
          if (gen !== previewLoadGen || previewJob !== j.id) return;
          cached = await PreviewCache.get(j, 'image');
        }
        if (cached) {
          const blobUrl = URL.createObjectURL(cached);
          if (await swapDecoded(blobUrl)) {
            if (previewBlobUrl && previewBlobUrl !== blobUrl) {
              try { URL.revokeObjectURL(previewBlobUrl); } catch {}
            }
            previewBlobUrl = blobUrl;
          } else {
            try { URL.revokeObjectURL(blobUrl); } catch {}
          }
          return;
        }
      }
      const ctrl = new AbortController();
      previewAbort = ctrl;
      try {
        const res = await fetch(lightUrl, { credentials: 'same-origin', headers: { Accept: IMG_FETCH_ACCEPT }, signal: ctrl.signal });
        if (!res.ok) throw new Error('HTTP ' + res.status);
        const blob = await res.blob();
        if (gen !== previewLoadGen || previewJob !== j.id) return;
        if (blob.size > 0) {
          PreviewCache.put(j, blob, 'image');
          const blobUrl = URL.createObjectURL(blob);
          if (await swapDecoded(blobUrl)) {
            if (previewBlobUrl && previewBlobUrl !== blobUrl) {
              try { URL.revokeObjectURL(previewBlobUrl); } catch {}
            }
            previewBlobUrl = blobUrl;
          } else {
            try { URL.revokeObjectURL(blobUrl); } catch {}
          }
          return;
        }
      } catch {
        if (gen !== previewLoadGen || previewJob !== j.id) return;
      }
      await swapDecoded(lightUrl);
    })();
    return;
  }

  const readyText = canSave ? L('点「存相册」后选「保存视频」', 'Tap "Save to Photos", then "Save Video"') : '';
  $('previewStatus').textContent = state === 'ready'
    ? L('加载中…', 'Loading…')
    : state === 'failed'
      ? L('暂无法播放，可直接保存原片', 'Preview unavailable, download HD directly')
      : L('处理中，稍等几秒', 'Preparing preview, just a few seconds');

  if (state !== 'ready') return;

  const attachVideo = (srcUrl, streaming = false) => {
    if (gen !== previewLoadGen || previewJob !== j.id) return;
    const v = document.createElement('video');
    v.src = srcUrl;
    v.poster = thumbUrl(j, 'sm');
    v.controls = true;
    v.playsInline = true;
    v.preload = 'auto';
    v.setAttribute('aria-label', j.brief || L('成片预览', 'Video preview'));

    let stripWrap = null;
    const clearStripFallback = () => {
      clearTimeout(previewStripTimer);
      previewStripTimer = 0;
      if (stripWrap) {
        stripWrap.remove();
        stripWrap = null;
      }
    };

    if (streaming) {
      stripWrap = tx('div', '', 'previewStripWrap');
      stripWrap.hidden = true;
      const stripImg = document.createElement('img');
      stripImg.className = 'previewStripImg';
      stripImg.decoding = 'async';
      stripImg.alt = L('画面预览', 'Frame preview');
      stripImg.onload = () => {
        if (gen === previewLoadGen && stripWrap && v.readyState < 3) stripWrap.hidden = false;
      };
      stripImg.onerror = () => clearStripFallback();
      stripWrap.append(stripImg, tx('span', L('缓冲中…', 'Buffering…'), 'previewStripCap'));

      previewStripTimer = setTimeout(() => {
        if (gen !== previewLoadGen || !stripWrap || v.readyState >= 3) return;
        if (!stripImg.src) stripImg.src = stripUrl(j);
      }, 800);

      v.onwaiting = () => {
        if (gen === previewLoadGen) $('previewStatus').textContent = L('缓冲中…', 'Buffering…');
      };
      v.onloadeddata = clearStripFallback;
      v.oncanplay = clearStripFallback;
    }

    v.onplaying = () => {
      if (gen !== previewLoadGen) return;
      clearStripFallback();
      delete v.dataset.playError;
      $('previewStatus').textContent = readyText;
      $('retryPreview').hidden = true;
    };
    v.onerror = () => {
      if (gen !== previewLoadGen) return;
      clearStripFallback();
      $('previewStatus').textContent = L('播放中断，请重试', 'Playback interrupted, please retry');
      $('retryPreview').hidden = false;
    };

    if (stripWrap) frame.replaceChildren(v, stripWrap);
    else frame.replaceChildren(v);
    if (typeof mountPreviewInteractiveTools === 'function') mountPreviewInteractiveTools(j, v);
    stopPlaybackCheck = checkPlayback(v, j);
    $('previewStatus').textContent = streaming ? L('流式起播中…', 'Streaming…') : readyText;
    playPreview(v, L('点画面即可播放', 'Tap video to play'));
  };

  (async () => {
    if (!forceReload) {
      let cached = await PreviewCache.get(j);
      if (gen !== previewLoadGen || previewJob !== j.id) return;
      if (!cached && warmingPreviews.has(j.id)) {
        await Promise.race([warmingPreviews.get(j.id), new Promise(r => setTimeout(r, 700))]);
        if (gen !== previewLoadGen || previewJob !== j.id) return;
        cached = await PreviewCache.get(j);
      }
      if (cached) {
        const blobUrl = URL.createObjectURL(cached);
        previewBlobUrl = blobUrl;
        attachVideo(blobUrl, false);
        return;
      }
    }
    if (gen !== previewLoadGen || previewJob !== j.id) return;
    // Direct native Range streaming on cache miss (zero double-RTT fetch+abort overhead)
    const pUrl = mediaUrl(j, true, forceReload ? Date.now() : 0);
    attachVideo(pUrl, true);
  })();
}

function isPreviewOpen() {
  const dlg = $('preview');
  return Boolean(dlg && !dlg.hidden);
}

function isFullscreenActive() {
  return Boolean(document.fullscreenElement || document.webkitFullscreenElement);
}

function syncPreviewFullscreen() {
  const dlg = $('preview');
  if (dlg) dlg.classList.toggle('isFullscreen', isFullscreenActive());
}

let previewList = [];
let previewIdx = -1;

function collectPreviewList(targetJob) {
  const seen = new Set();
  const list = [];
  const pushJob = item => {
    if (!item || !item.id || !item.media_ready || item.state !== 'done' || seen.has(item.id)) return;
    seen.add(item.id);
    list.push(item);
  };
  if (studioMode === 'pitch' && typeof currentTopic === 'function') {
    const dirs = currentTopic().directions || [];
    const useFilter = typeof exploreView !== 'undefined' && exploreView === 'sheet' && typeof sheetFilter !== 'undefined';
    const visibleDirs = useFilter
      ? dirs.filter(d => (sheetFilter === 'starred' ? d.starred : true))
      : dirs;
    for (const d of visibleDirs) {
      for (const ref of [...(d.videoJobs || []), ...(d.imageJobs || [])]) {
        pushJob(findJobById(ref.id));
      }
    }
  } else if (typeof jobs !== 'undefined' && Array.isArray(jobs)) {
    const curKind = typeof workKind !== 'undefined' ? workKind : jobKind(targetJob);
    const srcList = (typeof needsRemoteLibraryView === 'function' && needsRemoteLibraryView() && Array.isArray(remoteView?.jobs) && remoteView.jobs.length)
      ? remoteView.jobs
      : jobs;
    for (const item of srcList) {
      if (jobKind(item) === curKind) pushJob(item);
    }
  }
  if (targetJob && targetJob.id && !seen.has(targetJob.id)) list.unshift(targetJob);
  return list;
}

function syncPreviewNav() {
  const idxEl = $('previewIndex');
  const prevBtn = $('prevPreview');
  const nextBtn = $('nextPreview');
  const multi = previewList.length > 1 && previewIdx >= 0;
  if (idxEl) {
    idxEl.hidden = !multi;
    if (multi) idxEl.textContent = `${previewIdx + 1} / ${previewList.length}`;
  }
  if (prevBtn) {
    prevBtn.hidden = !multi;
    prevBtn.disabled = !multi || previewIdx <= 0;
    const tip = L('上一个 (←)', 'Previous (←)');
    prevBtn.title = tip;
    prevBtn.setAttribute('aria-label', tip);
  }
  if (nextBtn) {
    nextBtn.hidden = !multi;
    nextBtn.disabled = !multi || previewIdx >= previewList.length - 1;
    const tip = L('下一个 (→)', 'Next (→)');
    nextBtn.title = tip;
    nextBtn.setAttribute('aria-label', tip);
  }
}

let _adjPrefetchTimer = 0;
function prefetchAdjacentPreview(dir = 1) {
  clearTimeout(_adjPrefetchTimer);
  if (previewList.length <= 1 || previewIdx < 0) return;
  const conn = navigator.connection;
  if (conn && (conn.saveData || /^(?:slow-2g|2g)$/.test(conn.effectiveType || ''))) return;
  const order = dir < 0 ? [previewIdx - 1, previewIdx + 1] : [previewIdx + 1, previewIdx - 1];
  const targets = order.map(i => previewList[i]).filter(Boolean);
  if (!targets.length) return;
  _adjPrefetchTimer = setTimeout(() => {
    if (!isPreviewOpen()) return;
    targets.forEach((item, idx) => {
      setTimeout(() => {
        if (!isPreviewOpen()) return;
        if (jobKind(item) === 'image') warmImagePreview(item);
        else warmPreview(item);
      }, idx * 220);
    });
  }, 120);
}

function stepPreview(delta) {
  if (!isPreviewOpen() || previewList.length <= 1) return;
  const nextIdx = previewIdx + delta;
  if (nextIdx < 0 || nextIdx >= previewList.length) return;
  const nextJob = previewList[nextIdx];
  if (!nextJob) return;
  previewIdx = nextIdx;
  previewJob = nextJob.id;
  delete $('frame').dataset.preview;
  syncPreviewNav();
  renderPreview(nextJob);
  prefetchAdjacentPreview(delta < 0 ? -1 : 1);
}

function closePreview() {
  clearTimeout(_adjPrefetchTimer);
  const dlg = $('preview');
  if (!dlg || dlg.hidden) return;
  if (isFullscreenActive()) {
    try {
      (document.exitFullscreen || document.webkitExitFullscreen)?.call(document);
    } catch {}
  }
  dlg.hidden = true;
  dlg.classList.remove('isFullscreen');
  previewJob = '';
  previewList = [];
  previewIdx = -1;
  syncPreviewNav();
  clearPreview();
  delete $('frame').dataset.preview;
}

function openPreview(j, explicitList = null) {
  if (!j.media_ready || !j.id) return;
  previewList = Array.isArray(explicitList) && explicitList.length
    ? explicitList.filter(x => x && x.id && x.media_ready)
    : collectPreviewList(j);
  previewIdx = previewList.findIndex(x => x.id === j.id);
  if (previewIdx < 0) {
    previewList = [j];
    previewIdx = 0;
  }
  previewJob = j.id;
  delete $('frame').dataset.preview;
  const dlg = $('preview');
  dlg.hidden = false;
  syncPreviewFullscreen();
  syncPreviewNav();
  if (document.activeElement === $('closePreview')) $('closePreview').blur();
  dlg.focus({ preventScroll: true });
  renderPreview(j);
  prefetchAdjacentPreview(1);
}
