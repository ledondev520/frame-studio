/* Feimu (Frame) App-Shell Service Worker (clean90)
 * - Stale-While-Revalidate for app shell HTML (/, /index.html) with atomic new-bundle prewarm & old-bundle eviction
 * - Cache-First for immutable ?v= static assets
 * - Bounded Cache-First (120 entries) for versioned /api/thumb/*?v=...
 * - Never intercepts /api/state, /api/events, /api/jobs, /api/media, /api/preview, /admin, /voice, or non-GET
 */
'use strict';

const SHELL_CACHE = /*__SW_SHELL_CACHE__*/'feimu-shell-clean90';
const THUMB_CACHE = 'feimu-thumb-v3';
const THUMB_MAX = 120;
const PREWARM_CORE = /*__SW_CORE_URLS__*/[];
const PREWARM_LAZY = /*__SW_LAZY_URLS__*/[
  'css/refine.css?v=clean90',
  'js/modals-lazy.js?v=clean90',
  'js/packager-lazy.js?v=clean90',
  'css/sheet.css?v=clean90',
  'js/explore-sheet.js?v=clean90',
  'css/storyboard.css?v=clean90',
  'js/storyboard-animatic.js?v=clean90',
  'js/storyboard-lazy.js?v=clean90',
  'js/storyboard-pipeline.js?v=clean90',
  'js/pitch-deck-lazy.js?v=clean90'
];

const STATIC_RE = /^(?:css\/[a-z0-9_-]+\.css|js\/[a-z0-9_-]+\.js|(?:app|theme)\.js|logo\.png|studio-art\.svg|manifest\.json)$/;
const ASSET_REF_RE = /(?:href|src)="((?:css\/[a-z0-9_-]+\.css|js\/[a-z0-9_-]+\.js|(?:app|theme)\.js|manifest\.json)\?v=[^"]+)"/g;

function scopeParts() {
  const scopeUrl = new URL(self.registration.scope);
  return { origin: scopeUrl.origin, path: scopeUrl.pathname, href: scopeUrl.href };
}

async function trimCache(cacheName, maxEntries) {
  const cache = await caches.open(cacheName);
  const keys = await cache.keys();
  if (keys.length <= maxEntries) return;
  const excess = keys.length - maxEntries;
  for (let i = 0; i < excess; i++) {
    await cache.delete(keys[i]);
  }
}

function extractShellAssets(html, scopeHref) {
  const urls = new Set();
  if (!html) return urls;
  ASSET_REF_RE.lastIndex = 0;
  let m;
  while ((m = ASSET_REF_RE.exec(html)) !== null) {
    urls.add(new URL(m[1], scopeHref).href);
  }
  return urls;
}

async function syncCoreAssets(cache, scopeHref, html) {
  const desired = extractShellAssets(html, scopeHref);
  for (const rel of PREWARM_CORE) {
    if (rel) desired.add(new URL(rel, scopeHref).href);
  }
  if (!desired.size) return;

  // Prewarm only missing core shell assets (never blocks install with 160KB+ lazy chunks)
  await Promise.all([...desired].map(async u => {
    try {
      if (await cache.match(u)) return;
      const r = await fetch(new Request(u, { cache: 'default' }));
      if (r && r.status === 200 && r.type === 'basic') await cache.put(u, r);
    } catch {}
  }));

  // Evict superseded studio-bundle.* versions once new bundle URLs are cached
  const hasNewCss = [...desired].some(u => u.includes('/css/studio-bundle.css?v='));
  const hasNewJs = [...desired].some(u => u.includes('/js/studio-bundle.js?v='));
  if (!hasNewCss && !hasNewJs) return;
  try {
    const keys = await cache.keys();
    await Promise.all(keys.map(req => {
      const u = req.url;
      if (hasNewCss && u.includes('/css/studio-bundle.css?v=') && !desired.has(u)) return cache.delete(req);
      if (hasNewJs && u.includes('/js/studio-bundle.js?v=') && !desired.has(u)) return cache.delete(req);
      return Promise.resolve();
    }));
  } catch {}
}

async function prewarmShell() {
  const { href } = scopeParts();
  try {
    const cache = await caches.open(SHELL_CACHE);
    const res = await fetch(new Request(href, { cache: 'default' }));
    if (!res || res.status !== 200 || res.type !== 'basic') return;
    await cache.put(href, res.clone());
    const html = await res.text();
    await syncCoreAssets(cache, href, html);
  } catch {}
}

self.addEventListener('install', event => {
  event.waitUntil(prewarmShell().then(() => self.skipWaiting()));
});

self.addEventListener('activate', event => {
  event.waitUntil((async () => {
    const names = await caches.keys();
    await Promise.all(
      names
        .filter(n => (n.startsWith('feimu-shell-') && n !== SHELL_CACHE) || (n.startsWith('feimu-thumb-') && n !== THUMB_CACHE))
        .map(n => caches.delete(n))
    );
    await self.clients.claim();
  })());
});

async function handleShell(scopeHref, event) {
  const cache = await caches.open(SHELL_CACHE);
  const cached = await cache.match(scopeHref);
  const netPromise = fetch(new Request(scopeHref, { cache: 'no-cache' }))
    .then(async res => {
      if (res && res.status === 200 && res.type === 'basic') {
        const htmlClone = res.clone();
        await cache.put(scopeHref, res.clone());
        try {
          const html = await htmlClone.text();
          await syncCoreAssets(cache, scopeHref, html);
        } catch {}
      }
      return res;
    })
    .catch(() => null);

  if (cached) {
    event.waitUntil(netPromise);
    return cached;
  }
  const fresh = await netPromise;
  if (fresh) return fresh;
  return new Response('Offline', { status: 503, headers: { 'Content-Type': 'text/plain; charset=utf-8' } });
}

async function handleCacheFirst(request, cacheName, maxEntries, imageOnly) {
  const cache = await caches.open(cacheName);
  const cached = await cache.match(request);
  if (cached) return cached;
  const res = await fetch(request);
  if (res && res.status === 200 && res.type === 'basic') {
    const ct = (res.headers.get('content-type') || '').toLowerCase();
    const cc = (res.headers.get('cache-control') || '').toLowerCase();
    if (!imageOnly || (ct.startsWith('image/') && cc.includes('immutable'))) {
      const copy = res.clone();
      await cache.put(request, copy);
      if (maxEntries > 0) trimCache(cacheName, maxEntries).catch(() => {});
    }
  }
  return res;
}

self.addEventListener('fetch', event => {
  const req = event.request;
  if (req.method !== 'GET') return;
  const { origin, path, href } = scopeParts();
  let url;
  try { url = new URL(req.url); } catch { return; }
  if (url.origin !== origin || !url.pathname.startsWith(path)) return;
  const rel = url.pathname.slice(path.length);

  if (rel === '' || rel === 'index.html') {
    if (req.mode === 'navigate' || (req.headers.get('accept') || '').includes('text/html')) {
      event.respondWith(handleShell(href, event));
    }
    return;
  }

  if (rel.startsWith('admin') || rel.startsWith('voice') || rel.startsWith('vpn/')) return;

  if (STATIC_RE.test(rel) && url.searchParams.has('v')) {
    event.respondWith(handleCacheFirst(req, SHELL_CACHE, 0, false));
    return;
  }

  if (rel.startsWith('api/thumb/') && url.searchParams.has('v')) {
    event.respondWith(handleCacheFirst(req, THUMB_CACHE, THUMB_MAX, true));
  }
});
