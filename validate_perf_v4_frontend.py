#!/usr/bin/env python3
"""Comprehensive regression tests and micro-benchmarks for Phase 2 frontend perf v4 (clean86)."""
import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

EMOJI_RE = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]")
TARGET_VER = "clean91"


def _run_node(script: str) -> dict:
    proc = subprocess.run(["node", "-e", script], cwd=str(ROOT), capture_output=True, text=True)
    if proc.returncode != 0:
        raise AssertionError(f"Node script failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
    lines = [l for l in proc.stdout.strip().splitlines() if l.strip()]
    return json.loads(lines[-1]) if lines else {}


def test_syntax_filesize_and_version_hygiene():
    js_files = ["app.js", "admin.js", "voice.js", "theme.js", "sw.js"] + sorted(
        str(p.relative_to(ROOT)) for p in (ROOT / "js").glob("*.js")
    )
    proc = subprocess.run(["node", "--check", *js_files], cwd=str(ROOT), capture_output=True, text=True)
    assert proc.returncode == 0, f"node --check failed:\n{proc.stderr}"

    owned = [
        "index.html", "admin.html", "voice.html", "sw.js", "theme.js", "app.js",
        "deploy/bundle_static.py", "validate_perf_v4_frontend.py",
        *[str(p.relative_to(ROOT)) for p in sorted((ROOT / "js").glob("*.js"))],
        *[str(p.relative_to(ROOT)) for p in sorted((ROOT / "css").glob("*.css"))],
    ]
    for rel in owned:
        p = ROOT / rel
        assert p.is_file(), f"missing owned file: {rel}"
        txt = p.read_text(encoding="utf-8")
        line_count = len(txt.splitlines())
        assert line_count <= 1000, f"{rel} exceeds 1000-line target ({line_count})"
        assert not EMOJI_RE.search(txt), f"emoji detected in {rel}"

    idx = (ROOT / "index.html").read_text(encoding="utf-8")
    assert "css/refine.css" not in idx, "css/refine.css must be lazy-loaded, not in index.html <head>"
    assert f"js/explore-render.js?v={TARGET_VER}" in idx, "index.html must include js/explore-render.js"
    assert ' src="logo.png' not in idx and f'data-src="logo.png?v={TARGET_VER}"' in idx, (
        "night logo must use data-src so daytime light mode avoids downloading logo.png"
    )

    ver_files = [
        "index.html", "admin.html", "voice.html", "sw.js",
        "js/refine.js", "js/explore-tree.js", "js/export.js", "app.js",
    ]
    stale = []
    for rel in ver_files:
        txt = (ROOT / rel).read_text(encoding="utf-8")
        for m in re.finditer(r"\?v=(clean\d+)", txt):
            if m.group(1) != TARGET_VER:
                stale.append((rel, m.group(1)))
    assert not stale, f"stale ?v= versions found: {stale}"

    # Verify CSS micro-optimizations
    assert "field-sizing: content" in (ROOT / "css/composer.css").read_text(encoding="utf-8")
    exp_css = (ROOT / "css/explore.css").read_text(encoding="utf-8")
    assert "content-visibility: auto" in exp_css
    mv_block = exp_css.split(".mediaVideoBadge", 1)[1].split("}", 1)[0]
    assert "backdrop-filter" not in mv_block, ".mediaVideoBadge should not use backdrop-filter"
    sheet_css = (ROOT / "css/sheet.css").read_text(encoding="utf-8")
    assert "content-visibility: auto" in sheet_css
    star_block = sheet_css.split(".csPlateStar", 1)[1].split("}", 1)[0]
    assert "backdrop-filter" not in star_block, ".csPlateStar should not use backdrop-filter"
    sb_css = (ROOT / "css/storyboard.css").read_text(encoding="utf-8")
    assert "content-visibility: auto" in sb_css and ".sbPlayBadge" in sb_css
    lib_css = (ROOT / "css/library.css").read_text(encoding="utf-8")
    assert ".batchCheckBtn" in lib_css and ".floatToastUndo" in lib_css
    print(f"PASS hygiene: {len(js_files)} JS syntax ok, {len(owned)} files <=1000 lines, zero emoji, all ?v={TARGET_VER}")


def test_bundler_minifier_and_sw_manifest():
    import deploy.bundle_static as bs

    with tempfile.TemporaryDirectory(prefix="feimu-v4-bundle-") as td:
        broot = Path(td)
        (broot / "css").mkdir()
        (broot / "js").mkdir()
        for f in (
            "index.html", "admin.html", "voice.html", "app.js", "theme.js",
            "sw.js", "manifest.json", "admin.js", "admin.css", "voice.js", "voice.css",
        ):
            if (ROOT / f).is_file():
                (broot / f).write_bytes((ROOT / f).read_bytes())
        for sub in ("css", "js"):
            for fp in (ROOT / sub).glob(f"*.{sub}"):
                (broot / sub / fp.name).write_bytes(fp.read_bytes())

        raw_css_src = sum(
            (ROOT / m.group(1)).stat().st_size
            for m in re.finditer(r'href="(css/[a-z0-9_-]+\.css)\?v=', (ROOT / "index.html").read_text(encoding="utf-8"))
        )
        raw_js_src = sum(
            (ROOT / m.group(1)).stat().st_size
            for m in re.finditer(r'src="((?:js/[a-z0-9_-]+|app)\.js)\?v=', (ROOT / "index.html").read_text(encoding="utf-8"))
        )

        bs.bundle(broot)

        css_bundle = broot / "css" / "studio-bundle.css"
        js_bundle = broot / "js" / "studio-bundle.js"
        assert css_bundle.is_file() and js_bundle.is_file()
        assert css_bundle.stat().st_size < raw_css_src, "CSS bundle should be minified smaller than raw sources"
        assert js_bundle.stat().st_size < raw_js_src, "JS bundle should be minified smaller than raw sources"

        js_txt = js_bundle.read_text(encoding="utf-8")
        assert "startThoughtPump" in js_txt and "patchAngleCardStar" in js_txt, "explore-render.js must be in studio-bundle.js"
        css_txt = css_bundle.read_text(encoding="utf-8")
        assert ".refineOptGrid" not in css_txt, "css/refine.css must stay out of initial studio-bundle.css"

        # Theme inlined into index.html, admin.html, and voice.html with identical CSP SHA-256
        csp_hash = (broot / ".csp-theme-sha256").read_text(encoding="utf-8").strip()
        for html_name in ("index.html", "admin.html", "voice.html"):
            ht = (broot / html_name).read_text(encoding="utf-8")
            assert 'src="theme.js' not in ht, f"theme.js must be inlined in {html_name}"
            inlined = ht.split("<script>", 1)[1].split("</script>", 1)[0]
            got_hash = "'sha256-" + base64.b64encode(hashlib.sha256(inlined.encode("utf-8")).digest()).decode("ascii") + "'"
            assert got_hash == csp_hash, f"CSP hash mismatch in {html_name}: {got_hash} != {csp_hash}"

        # SW manifest injection matches exact bundle tags and runtime lazy URLs
        b_idx = (broot / "index.html").read_text(encoding="utf-8")
        css_m = re.search(r'href="(css/studio-bundle\.css\?v=[^"]+)"', b_idx)
        js_m = re.search(r'src="(js/studio-bundle\.js\?v=[^"]+)"', b_idx)
        assert css_m and js_m
        sw_txt = (broot / "sw.js").read_text(encoding="utf-8")
        assert css_m.group(1) in sw_txt and js_m.group(1) in sw_txt, "sw.js PREWARM_CORE must match exact bundle URLs"
        for lazy_u in (
            f"css/refine.css?v={TARGET_VER}",
            f"js/modals-lazy.js?v={TARGET_VER}",
            f"js/packager-lazy.js?v={TARGET_VER}",
            f"css/sheet.css?v={TARGET_VER}",
            f"js/explore-sheet.js?v={TARGET_VER}",
            f"css/storyboard.css?v={TARGET_VER}",
            f"js/storyboard-animatic.js?v={TARGET_VER}",
            f"js/storyboard-lazy.js?v={TARGET_VER}",
            f"js/storyboard-pipeline.js?v={TARGET_VER}",
            f"js/pitch-deck-lazy.js?v={TARGET_VER}",
        ):
            assert lazy_u in sw_txt, f"missing lazy url in sw.js: {lazy_u}"
        # Confirm sw.js install prewarms ONLY core (PREWARM_CORE / HTML assets), never PREWARM_LAZY
        assert "syncCoreAssets" in sw_txt and "PREWARM_LAZY" in sw_txt
        assert "for(const rel of PREWARM_LAZY)" not in sw_txt and "for (const rel of PREWARM_LAZY)" not in sw_txt

        # Sidecar .gz / .br checks
        for rel in (
            "index.html", "admin.html", "voice.html", "sw.js",
            "css/studio-bundle.css", "js/studio-bundle.js",
            "css/refine.css", "js/storyboard-animatic.js",
        ):
            assert (broot / (rel + ".gz")).is_file(), f"missing {rel}.gz"
            if shutil.which("brotli"):
                assert (broot / (rel + ".br")).is_file(), f"missing {rel}.br"

        crit_raw = sum((broot / r).stat().st_size for r in ("index.html", "css/studio-bundle.css", "js/studio-bundle.js"))
        crit_gz = sum((broot / (r + ".gz")).stat().st_size for r in ("index.html", "css/studio-bundle.css", "js/studio-bundle.js"))
        crit_br = sum((broot / (r + ".br")).stat().st_size for r in ("index.html", "css/studio-bundle.css", "js/studio-bundle.js")) if shutil.which("brotli") else 0
        print(
            f"PASS bundler+SW: css {raw_css_src}->{css_bundle.stat().st_size}B (-{(1-css_bundle.stat().st_size/raw_css_src)*100:.1f}%), "
            f"js {raw_js_src}->{js_bundle.stat().st_size}B (-{(1-js_bundle.stat().st_size/raw_js_src)*100:.1f}%), "
            f"3-file critical raw={crit_raw}B gz={crit_gz}B br={crit_br}B, theme inline 3 HTML pages, SW manifest synced"
        )


def test_theme_head_zero_block_and_route_guard():
    res = _run_node(r"""
const fs = require('fs');
const vm = require('vm');
const code = fs.readFileSync('theme.js', 'utf8');

function runTheme(pathname, storeInit) {
  let jsonParseCalls = 0;
  const fetches = [];
  const store = new Map(Object.entries(storeInit));
  const docEl = { dataset: {}, style: {}, lang: 'zh-CN' };
  const ctx = {
    location: { pathname, search: '', hash: '' },
    navigator: { language: 'zh-CN' },
    matchMedia: () => ({ matches: true }),
    document: {
      documentElement: docEl,
      querySelectorAll: () => [],
      createElement: () => ({}),
      head: { appendChild: () => {} }
    },
    localStorage: { getItem: k => (store.has(k) ? store.get(k) : null) },
    fetch: url => { fetches.push(url); return Promise.resolve({ ok: true, json: () => Promise.resolve({}) }); },
    JSON: { parse: s => { jsonParseCalls++; return JSON.parse(s); } },
    window: {},
    URLSearchParams,
    encodeURIComponent
  };
  ctx.window = ctx;
  vm.runInNewContext(code, ctx);
  return { jsonParseCalls, fetches, theme: docEl.dataset.theme || 'dark', early: ctx.__h3EarlyState || null };
}

const bigBlob = JSON.stringify({ activeId: 'topic-legacy', topics: Array.from({length: 40}, (_, i) => ({ id: 't' + i, text: 'x'.repeat(25000) })) });
const rFast = runTheme('/', { 'frame-room:active-topic': '"topic-fast-123"', 'frame-room:topics': bigBlob });
const rLegacy = runTheme('/', { 'frame-room:topics': bigBlob });
const rAdmin = runTheme('/admin', { 'frame-room:active-topic': '"topic-fast-123"' });
const rVoice = runTheme('/voice', { 'frame-room:active-topic': '"topic-fast-123"' });

console.log(JSON.stringify({
  fastParseCalls: rFast.jsonParseCalls,
  fastFetch: rFast.fetches[0] || '',
  legacyParseCalls: rLegacy.jsonParseCalls,
  legacyFetch: rLegacy.fetches[0] || '',
  adminFetches: rAdmin.fetches.length,
  voiceFetches: rVoice.fetches.length,
  defaultTheme: rFast.theme
}));
""")
    assert res["fastParseCalls"] == 0 and "active_topic=topic-fast-123" in res["fastFetch"]
    assert res["legacyParseCalls"] == 0 and "active_topic=topic-legacy" in res["legacyFetch"]
    assert res["adminFetches"] == 0 and res["voiceFetches"] == 0
    assert res["defaultTheme"] == "light"
    print("PASS theme.js: O(1) 20B active-topic read (0 JSON.parse on 1MB blob) + /admin & /voice skip /api/state")


def test_topic_store_incremental_and_token_cache():
    res = _run_node(r"""
const fs = require('fs');
const vm = require('vm');
const coreCode = fs.readFileSync('js/core.js', 'utf8');
const ls = new Map();
let lsGetCount = 0;
let lsSetCount = 0;
const idbMap = new Map();
let idbPutCount = 0;
let idbDelCount = 0;

function makeIdb() {
  const db = {
    objectStoreNames: { contains: () => true },
    createObjectStore: () => {},
    transaction: () => {
      const tx = {
        oncomplete: null,
        onerror: null,
        onabort: null,
        objectStore: () => ({
          get: k => {
            const req = { result: idbMap.get(k), onsuccess: null, onerror: null };
            queueMicrotask(() => req.onsuccess && req.onsuccess());
            return req;
          },
          put: (v, k) => { idbPutCount++; idbMap.set(k, structuredClone(v)); },
          delete: k => { idbDelCount++; idbMap.delete(k); }
        })
      };
      queueMicrotask(() => tx.oncomplete && tx.oncomplete());
      return tx;
    }
  };
  return {
    open: () => {
      const req = { result: db, onupgradeneeded: null, onsuccess: null, onerror: null };
      queueMicrotask(() => {
        if (req.onupgradeneeded) req.onupgradeneeded();
        if (req.onsuccess) req.onsuccess();
      });
      return req;
    }
  };
}

const ctx = {
  console, setTimeout, clearTimeout, queueMicrotask, structuredClone, Map, Set, Promise, JSON, Date, Math, Object, Array, String, Number, Boolean, RegExp, Error,
  localStorage: {
    getItem: k => { lsGetCount++; return ls.has(k) ? ls.get(k) : null; },
    setItem: (k, v) => { lsSetCount++; ls.set(k, String(v)); },
    removeItem: k => ls.delete(k)
  },
  indexedDB: makeIdb(),
  document: { documentElement: { setAttribute: () => {}, lang: 'zh-CN' }, getElementById: () => null, querySelectorAll: () => [], createElementNS: () => ({ setAttribute: () => {}, appendChild: () => {}, cloneNode: () => ({ setAttribute: () => {} }) }) },
  window: {},
  navigator: { language: 'zh-CN' },
  location: { pathname: '/', search: '', hash: '', href: 'http://127.0.0.1/' }
};
ctx.window = ctx;
vm.runInNewContext(coreCode + '\n;this.__ex = { TopicStore, rememberJobs, jobToken, forgetJobToken };', ctx);
const { TopicStore, rememberJobs, jobToken } = ctx.__ex;

(async () => {
  const topics = Array.from({ length: 40 }, (_, i) => ({
    id: 'topic-' + i,
    title: 'Project ' + i,
    brief: 'Commercial brief '.repeat(20),
    styleAnchor: 'Warm daylight 35mm',
    updatedAt: 1700000000000 + i * 1000,
    refs: [{ id: 'r-' + i, thumb: 'data:image/jpeg;base64,' + 'A'.repeat(2500) }],
    directions: Array.from({ length: 10 }, (_, j) => ({
      id: `d-${i}-${j}`,
      title: `Direction ${j}`,
      visual_metaphor: 'Detailed visual metaphor '.repeat(45),
      why_unexpected: 'Insight '.repeat(35),
      hook_line: 'Opening hook line '.repeat(12),
      imageJobs: [{ id: `img-${i}-${j}`, token: 'tok' }],
      videoJobs: []
    }))
  }));
  const fullPayload = { activeId: 'topic-0', topics };
  const fullBytes = Buffer.byteLength(JSON.stringify(fullPayload));

  // Initial persist writes index + topics
  await TopicStore.persist(fullPayload);
  const initialPuts = idbPutCount;
  const slimBytes = Buffer.byteLength(ls.get('frame-room:topics') || '');
  const activeKeyVal = (ls.get('frame-room:active-topic') || '').replace(/^"|"$/g, '');

  // Incremental edit of 1 topic -> only 1 topic record + 1 index record written to IDB!
  idbPutCount = 0;
  topics[0].title = 'Updated Project 0';
  await TopicStore.persist({ activeId: 'topic-0', topics }, { dirtyId: 'topic-0' });
  const incPuts = idbPutCount;

  // Reload from IDB and verify all 40 topics + updated title survive intact
  const loaded = await TopicStore.load();
  const loadedTitle0 = loaded.topics.find(t => t.id === 'topic-0')?.title || '';
  const loadedDirCount = loaded.topics.reduce((a, t) => a + (t.directions?.length || 0), 0);

  // Remove 1 topic
  await TopicStore.remove('topic-39');

  // Token memory cache + coalesced flush test
  lsGetCount = 0; lsSetCount = 0;
  for (let i = 0; i < 30; i++) rememberJobs([{ id: 'job-' + i, watch_token: 'tok-' + i }]);
  const tokHit = jobToken('job-25');
  const readsDuring30 = lsGetCount;
  const writesBeforeTimer = lsSetCount;
  await new Promise(r => setTimeout(r, 90));
  const writesAfterTimer = lsSetCount;

  console.log(JSON.stringify({
    fullBytes, slimBytes, activeKeyVal, initialPuts, incPuts,
    loadedCount: loaded.topics.length, loadedTitle0, loadedDirCount, idbDelCount,
    tokHit, readsDuring30, writesBeforeTimer, writesAfterTimer
  }));
})();
""")
    assert res["fullBytes"] > 500_000 and res["slimBytes"] < 35_000, res
    assert res["activeKeyVal"] == "topic-0"
    assert res["incPuts"] <= 2, f"incremental persist wrote too many IDB records: {res['incPuts']}"
    assert res["loadedCount"] == 40 and res["loadedTitle0"] == "Updated Project 0" and res["loadedDirCount"] == 400
    assert res["idbDelCount"] == 1
    assert res["tokHit"] == "tok-25" and res["readsDuring30"] <= 1 and res["writesBeforeTimer"] == 0 and res["writesAfterTimer"] == 1
    ratio = res["fullBytes"] / max(1, res["slimBytes"])
    print(
        f"PASS TopicStore+Tokens: 40-topic localStorage {res['fullBytes']//1024}KB->{res['slimBytes']//1024}KB "
        f"({ratio:.1f}x smaller), dirtyId IDB writes={res['incPuts']} (vs {res['initialPuts']}), 30x rememberJobs->1 flush"
    )


def test_storyboard_zero_video_storm_and_contract_d():
    res = _run_node(r"""
const fs = require('fs');
const vm = require('vm');

function mkEl(tag) {
  const el = {
    tagName: tag.toUpperCase(),
    className: '',
    id: '',
    hidden: false,
    dataset: {},
    children: [],
    parentNode: null,
    style: {},
    textContent: '',
    attrs: {},
    paused: false,
    loaded: false,
    setAttribute(k, v) { this.attrs[k] = String(v); },
    removeAttribute(k) { delete this.attrs[k]; if (k === 'src') this.src = ''; },
    addEventListener() {},
    pause() { this.paused = true; },
    load() { this.loaded = true; },
    append(...nodes) {
      for (const n of nodes) {
        if (!n) continue;
        if (typeof n === 'object') { n.parentNode = this; this.children.push(n); }
      }
    },
    replaceChildren(...nodes) { this.children = []; this.append(...nodes); },
    replaceWith(next) {
      if (!this.parentNode) return;
      const idx = this.parentNode.children.indexOf(this);
      if (idx >= 0) { next.parentNode = this.parentNode; this.parentNode.children[idx] = next; }
    },
    querySelectorAll(sel) {
      const out = [];
      const walk = node => {
        for (const c of node.children || []) {
          const matchTag = sel === 'video' && c.tagName === 'VIDEO';
          const matchCls = sel.startsWith('.') && (c.className || '').split(/\s+/).includes(sel.slice(1).split('[')[0]);
          const matchAttr = !sel.includes('[data-shot-id]') || Boolean(c.dataset?.shotId);
          if (matchTag || (matchCls && matchAttr)) out.push(c);
          walk(c);
        }
      };
      walk(this);
      return out;
    },
    querySelector(sel) {
      if (sel.includes('data-slot-role=')) {
        const m = sel.match(/data-slot-role="([^"]+)"/);
        const role = m ? m[1] : '';
        return this.querySelectorAll('.sbFrameSlot').find(x => x.dataset.slotRole === role) || null;
      }
      return this.querySelectorAll(sel)[0] || null;
    }
  };
  return el;
}

const byId = new Map();
const jobsMap = new Map();
for (let i = 0; i < 12; i++) {
  jobsMap.set('vj-' + i, { id: 'vj-' + i, kind: 'video', state: 'done', media_ready: true, preview_status: 'ready', media_ver: 'v1', seconds: 5 });
  jobsMap.set('fj-' + i, { id: 'fj-' + i, kind: 'image', state: 'done', media_ready: true, media_ver: 'v1' });
}

const apiCalls = [];
let force404 = false;
const ctx = {
  console, setTimeout, clearTimeout, Promise, Map, Set, Array, Object, Number, String, Boolean, Math, Date,
  crypto: { randomUUID: () => 'uuid-' + Math.random().toString(36).slice(2, 8) },
  lang: 'zh', imageEngine: 'auto', videoEngine: 'flow', videoQuality: 'hd_fast', modelMode: 'quant', imageAspect: '16:9',
  L: (zh, en) => zh,
  $: id => byId.get(id) || null,
  tx: (tag, text, cls) => { const e = mkEl(tag); e.textContent = text || ''; e.className = cls || ''; return e; },
  svgIcon: name => mkEl('svg'),
  thumbUrl: (j, sz) => `api/thumb/${j.id}?size=${sz}`,
  mediaUrl: (j, prev) => `api/${prev ? 'preview' : 'media'}/${j.id}`,
  findJobById: id => jobsMap.get(id) || null,
  isActiveState: s => ['planning', 'queued', 'running'].includes(s),
  cleanUserStatus: s => s,
  rememberJobs: () => {},
  cacheJobs: () => {},
  jobToken: () => 'tok',
  watchJob: () => {},
  bindHoverWarm: () => {},
  currentTopic: () => ({ id: 't1', refs: [], aspect: '16:9', bible: null }),
  changed: () => {},
  renderExploreStage: () => {},
  showFormMsg: () => {},
  formatUserError: e => String(e),
  document: {
    body: { append: e => { if (e.id) byId.set(e.id, e); } },
    createElement: tag => mkEl(tag),
    addEventListener: () => {}
  },
  URL: { revokeObjectURL: () => {} },
  api: async (path, body) => {
    apiCalls.push({ path, body });
    if (path === 'create') return { job: { id: 'new-' + apiCalls.length, kind: body.kind, state: 'queued', watch_token: 'wt' } };
    if (path === 'storyboard/frames') {
      if (force404) { const e = new Error('Not found'); e.status = 404; throw e; }
      return { ok: true, storyboard: ctx.sbState.sb, jobs: [] };
    }
    if (path === 'storyboard/shot-video') {
      if (force404) { const e = new Error('Not found'); e.status = 404; throw e; }
      return { ok: true, storyboard: ctx.sbState.sb };
    }
    if (path === 'storyboard/frame') return { ok: true };
    if (path === 'storyboard/save') return { storyboard: ctx.sbState.sb, jobs: [] };
    if (path.startsWith('storyboard/d1')) return { storyboard: ctx.sbState.sb, jobs: [] };
    return {};
  }
};
vm.runInNewContext(
  fs.readFileSync('js/storyboard-animatic.js', 'utf8') + '\n' +
  fs.readFileSync('js/storyboard-lazy.js', 'utf8') + '\n' +
  fs.readFileSync('js/storyboard-pipeline.js', 'utf8') +
  '\n;this.sbState = sbState;',
  ctx
);

(async () => {
  const shots = Array.from({ length: 12 }, (_, i) => ({
    id: 'S' + String(i + 1).padStart(2, '0'),
    title: 'Shot ' + (i + 1),
    beat_role: 'hero',
    shot_size: 'MS', angle: 'Eye-Level', lens: '35mm', camera_move: 'Static', lighting: 'Practical',
    seconds: 5, gen_mode: 'first_frame', keyframe_prompt: 'frame prompt ' + i, motion_prompt: 'motion ' + i,
    frames: [{ id: 'sf-' + i, shot_id: 'S' + String(i + 1).padStart(2, '0'), role: 'first', active: true, job_id: 'fj-' + i }],
    video_job_id: 'vj-' + i
  }));
  ctx.sbState.open = true;
  ctx.sbState.dir = { id: 'd1', title: 'Dir 1' };
  ctx.sbState.sb = { id: 'sb-001', direction_id: 'd1', template: '60s_brand', total_seconds: 60, aspect: '16:9', shots };
  ctx.sbState.busyMsg = 'Banner 1';
  ctx._renderStoryboardDrawer(true);

  const ov = byId.get('sbOverlay');
  const firstDrawerNode = ov.children[0];
  const videosInCards = ov.querySelectorAll('video').length;
  const playBadges = ov.querySelectorAll('.sbPlayBadge').length;

  // Status update + single shot video change must patch in place without replacing drawer node!
  ctx.sbState.busyMsg = 'Banner 2';
  jobsMap.set('vj-0', { id: 'vj-0', kind: 'video', state: 'running', media_ready: false, message: '50%' });
  ctx._renderStoryboardDrawer(false);
  const sameDrawerRef = ov.children[0] === firstDrawerNode;
  const bannerAfter = ov.querySelector('.sbLoadingText')?.textContent || '';

  // Release video test
  const fakeVid = mkEl('video'); fakeVid.src = 'api/preview/vj-0';
  ov.append(fakeVid);
  ctx._closeStoryboardAll();
  const videoCleaned = fakeVid.paused && fakeVid.loaded && !fakeVid.src;

  // Contract D batch bind + shot-video + 404 fallback tests
  ctx.sbState.sb = { id: 'sb-001', direction_id: 'd1', template: '60s_brand', total_seconds: 60, aspect: '16:9', shots };
  apiCalls.length = 0;
  await ctx._submitKeyframesParallel(ctx.sbState.dir, [{ shot_id: 'S01', frame_role: 'first' }, { shot_id: 'S02', frame_role: 'first' }], { inPipeline: true });
  const usedBatchEndpoint = apiCalls.filter(c => c.path === 'storyboard/frames').length;
  const legacyFrameCallsOnBatch = apiCalls.filter(c => c.path === 'storyboard/frame').length;

  apiCalls.length = 0;
  await ctx._launchShotVideoPipeline(ctx.sbState.dir, shots[0]);
  const usedShotVideoEndpoint = apiCalls.filter(c => c.path === 'storyboard/shot-video').length;
  const fullSaveCallsOnShotVideo = apiCalls.filter(c => c.path === 'storyboard/save').length;

  // 404 graceful fallback test
  force404 = true;
  apiCalls.length = 0;
  await ctx._submitKeyframesParallel(ctx.sbState.dir, [{ shot_id: 'S01', frame_role: 'first' }, { shot_id: 'S02', frame_role: 'first' }], { inPipeline: true });
  const fallbackFrameCalls = apiCalls.filter(c => c.path === 'storyboard/frame').length;

  apiCalls.length = 0;
  await ctx._launchShotVideoPipeline(ctx.sbState.dir, shots[1]);
  const fallbackSaveCalls = apiCalls.filter(c => c.path === 'storyboard/save').length;

  console.log(JSON.stringify({
    videosInCards, playBadges, sameDrawerRef, bannerAfter, videoCleaned,
    usedBatchEndpoint, legacyFrameCallsOnBatch, usedShotVideoEndpoint, fullSaveCallsOnShotVideo,
    fallbackFrameCalls, fallbackSaveCalls
  }));
})();
""")
    assert res["videosInCards"] == 0 and res["playBadges"] == 12, res
    assert res["sameDrawerRef"] and res["bannerAfter"] == "Banner 2" and res["videoCleaned"], res
    assert res["usedBatchEndpoint"] == 1 and res["legacyFrameCallsOnBatch"] == 0, res
    assert res["usedShotVideoEndpoint"] == 1 and res["fullSaveCallsOnShotVideo"] == 0, res
    assert res["fallbackFrameCalls"] == 2 and res["fallbackSaveCalls"] == 1, res

    pipe_txt = (ROOT / "js/storyboard-pipeline.js").read_text(encoding="utf-8")
    assert "nonBridgeGraceStart" not in pipe_txt and "8000" not in pipe_txt and "1200" not in pipe_txt
    print("PASS storyboard: 0 <video> in 12 shot cards (12 lazy thumbs+play icons), O(1) slot/banner patch, Contract D batch/patch + 404 fallback")


def test_closed_drawer_and_explore_patch():
    res = _run_node(r"""
const fs = require('fs');
const vm = require('vm');
function mkEl(tag) {
  return {
    tagName: tag.toUpperCase(),
    className: '',
    hidden: false,
    dataset: {},
    children: [],
    textContent: '',
    classList: { set: new Set(), toggle(c, on) { if (on) this.set.add(c); else this.set.delete(c); } },
    setAttribute() {},
    append(...ns) { for (const n of ns) if (n) this.children.push(n); },
    replaceChildren(...ns) { this.children = []; this.append(...ns); },
    get childElementCount() { return this.children.length; }
  };
}
const els = {
  topicCount: mkEl('span'),
  historyToggle: mkEl('button'),
  topicTray: mkEl('aside'),
  railBackdrop: mkEl('div'),
  topicCards: mkEl('div'),
  outlineCount: mkEl('b'),
  drawerOutline: mkEl('div')
};
let outlineRenderRuns = 0;
const topics = Array.from({ length: 40 }, (_, i) => ({
  id: 't-' + i, title: 'Topic ' + i, brief: 'Brief ' + i, refs: [], directions: [],
  _stub: true, _cover_job: { id: 'j-' + i, media_ver: 'v1' }
}));
const ctx = {
  console, setTimeout, clearTimeout, Map, Set, Array, Object, Number, String, Boolean, Math, Date,
  lang: 'zh', trayOpen: false, topics, activeTopicId: 't-0',
  L: zh => zh,
  $: id => els[id] || null,
  tx: (tag, text, cls) => { const e = mkEl(tag); e.textContent = text || ''; e.className = cls || ''; return e; },
  svgIcon: () => mkEl('svg'),
  removeBtn: () => mkEl('button'),
  thumbUrl: j => 'api/thumb/' + j.id,
  findJobById: () => null,
  currentTopic: () => topics[0],
  renderLeftOutline: () => { outlineRenderRuns++; },
  document: { createElement: tag => mkEl(tag) }
};
vm.runInNewContext(fs.readFileSync('js/composer.js', 'utf8'), ctx);
ctx.renderTopicTray();
const closedCards = els.topicCards.childElementCount;
const closedCountText = els.topicCount.textContent;
const closedOutlineRuns = outlineRenderRuns;

ctx.trayOpen = true;
ctx.renderTopicTray();
const openCards = els.topicCards.childElementCount;
const lazyImgs = els.topicCards.children.filter(c => c.children[0]?.children[0]?.loading === 'lazy').length;

// Verify exploreStructKey ignores transient star / openSteerDirs / busyDirActions
const treeCode = fs.readFileSync('js/explore-tree.js', 'utf8');
const treeCtx = {
  console, Map, Set, Array, Object, Number, String, Boolean,
  lang: 'zh', activeDirId: 'd1', videoEngine: 'auto', streamTasks: new Map(),
  localRead: (_, fb) => fb,
  window: { matchMedia: () => ({ matches: false }) },
  openSteerDirs: new Set(), busyDirActions: new Set(),
  currentTopic: () => ({ id: 't1', diagnosis: 'diag', directions: [] }),
  findJobById: () => null,
  document: { getElementById: () => null }
};
vm.runInNewContext(treeCode, treeCtx);
const sampleTopic = { id: 't1', diagnosis: 'dx', directions: [{ id: 'd1', title: 'A', starred: false, imageJobs: [], videoJobs: [] }] };
const k1 = treeCtx.exploreStructKey(sampleTopic);
sampleTopic.directions[0].starred = true;
treeCtx.openSteerDirs.add('d1');
treeCtx.busyDirActions.add('d1');
const k2 = treeCtx.exploreStructKey(sampleTopic);

console.log(JSON.stringify({
  closedCards, closedCountText, closedOutlineRuns, openCards, lazyImgs,
  structKeyStable: k1 === k2
}));
""")
    assert res["closedCards"] == 0 and res["closedCountText"] == "40" and res["closedOutlineRuns"] == 0, res
    assert res["openCards"] == 40 and res["lazyImgs"] == 40, res
    assert res["structKeyStable"], "exploreStructKey must ignore starred/openSteerDirs/busyDirActions"

    er_txt = (ROOT / "js/explore-render.js").read_text(encoding="utf-8")
    assert "appendData(" in er_txt and "requestAnimationFrame" in er_txt and "patchAngleCardStar" in er_txt
    es_txt = (ROOT / "js/explore-sheet.js").read_text(encoding="utf-8")
    assert "collectAllDirMedia" in es_txt and "selectContactPlate" in es_txt
    print("PASS closed-drawer+explore: 0 offscreen topic cards/imgs while closed, 40 lazy imgs on open, stable exploreStructKey & rAF appendData")


def test_sse_realtime_and_polling_coordination():
    res = _run_node(r"""
const fs = require('fs');
const vm = require('vm');
const appSrc = fs.readFileSync('app.js', 'utf8');
const startIdx = appSrc.indexOf('// ---------- SSE Realtime Push');
const endIdx = appSrc.indexOf('\nboot();');
const sseSlice = appSrc.slice(startIdx, endIdx);

const timeouts = [];
let nextTid = 1;
const createdEs = [];
let refreshCalls = 0;

class MockEventSource {
  constructor(url, opts) {
    this.url = url;
    this.opts = opts;
    this.readyState = 0;
    this.listeners = new Map();
    this.closed = false;
    createdEs.push(this);
  }
  addEventListener(ev, fn) { this.listeners.set(ev, fn); }
  emit(ev, payload) {
    if (ev === 'ready' || ev === 'open') this.readyState = 1;
    const fn = this.listeners.get(ev);
    if (fn) fn({ data: JSON.stringify(payload || {}) });
    if (ev === 'open' && this.onopen) this.onopen();
  }
  fail() {
    this.readyState = 2;
    if (this.onerror) this.onerror(new Error('net'));
  }
  close() { this.closed = true; this.readyState = 2; }
}

const ctx = {
  console, Math, Boolean, Map, Set, Array,
  EventSource: MockEventSource,
  document: { hidden: false },
  jobs: [{ id: 'j1', state: 'running' }],
  streamTasks: new Set(),
  activeWatchLoop: false,
  sbState: { pipe: null },
  logged: true,
  refresh: async () => { refreshCalls++; },
  setTimeout: (fn, ms) => { const id = nextTid++; timeouts.push({ id, fn, ms, cleared: false }); return id; },
  clearTimeout: id => { const t = timeouts.find(x => x.id === id); if (t) t.cleared = true; }
};
vm.runInNewContext(sseSlice, ctx);

ctx.schedulePoll();
const pollNoSseActive = timeouts.at(-1).ms;

ctx.startEventStream();
const es1 = createdEs[0];
es1.emit('ready', { ts: 1 });
const healthyAfterReady = ctx.isSseHealthy();
const pollSseActive = timeouts.at(-1).ms;

ctx.jobs[0].state = 'done';
ctx.schedulePoll();
const pollSseIdle = timeouts.at(-1).ms;

// Burst of 5 state events debounces into 1 single refresh(false)
for (let i = 0; i < 5; i++) es1.emit('state', { reason: 'job', job_id: 'j1' });
const activeDebounce = timeouts.filter(t => !t.cleared && t.ms === 150);
activeDebounce.forEach(t => t.fn());

// Disconnect -> restores polling + exponential backoff
ctx.jobs[0].state = 'running';
es1.fail();
const healthyAfterFail = ctx.isSseHealthy();
const pollAfterFail = timeouts.filter(t => !t.cleared).find(t => t.ms === 5000)?.ms || 0;
const retry1Ms = timeouts.filter(t => !t.cleared && t.ms === 1500).length;

// Active watchJob backs off regular poll to 18000ms
ctx.activeWatchLoop = true;
ctx.schedulePoll();
const pollDuringWatch = timeouts.at(-1).ms;

console.log(JSON.stringify({
  esUrl: es1.url,
  pollNoSseActive, healthyAfterReady, pollSseActive, pollSseIdle,
  debounceCount: activeDebounce.length, refreshCalls,
  healthyAfterFail, pollAfterFail, retry1Ms, pollDuringWatch
}));
""")
    assert res["esUrl"] == "api/events"
    assert res["pollNoSseActive"] == 5000 and res["healthyAfterReady"]
    assert res["pollSseActive"] == 30000 and res["pollSseIdle"] == 60000
    assert res["debounceCount"] == 1 and res["refreshCalls"] == 1
    assert not res["healthyAfterFail"] and res["pollAfterFail"] == 5000 and res["retry1Ms"] == 1
    assert res["pollDuringWatch"] == 18000
    print("PASS SSE+Polling: EventSource(api/events) 150ms debounce, 30s/60s relaxed poll, 5s/20s fallback, 18s watchJob backoff")


def test_preview_instant_stream_and_unified_cache():
    res = _run_node(r"""
const fs = require('fs');
const vm = require('vm');
function mkEl(tag) {
  return {
    tagName: tag.toUpperCase(),
    className: '',
    hidden: false,
    dataset: {},
    children: [],
    textContent: '',
    readyState: 0,
    classList: { add() {}, remove() {}, toggle() {} },
    setAttribute() {},
    removeAttribute() {},
    pause() {},
    load() {},
    play() { return Promise.resolve(); },
    remove() {},
    contains: () => true,
    append(...ns) { this.children.push(...ns); },
    replaceChildren(...ns) { this.children = [...ns]; },
    querySelectorAll: () => []
  };
}
const frame = mkEl('div');
const els = {
  frame, previewHeading: mkEl('strong'), downloadFilm: mkEl('a'), saveToPhotos: mkEl('button'),
  retryPreview: mkEl('button'), qaFromPreview: mkEl('button'), previewStatus: mkEl('p'),
  previewIndex: mkEl('span'), prevPreview: mkEl('button'), nextPreview: mkEl('button')
};
const fetches = [];
let cacheStorageWrites = 0;
let scheduledTimers = [];

const ctx = {
  console, Map, Set, Array, Object, Number, String, Boolean, Promise, Date, URL, URLSearchParams, encodeURIComponent, AbortController,
  setTimeout: (fn, ms) => { scheduledTimers.push(ms); return scheduledTimers.length; },
  clearTimeout: () => {},
  clearInterval: () => {},
  lang: 'zh', previewJob: 'v1', stopPlaybackCheck: () => {},
  L: zh => zh,
  $: id => els[id] || null,
  tx: (tag, text, cls) => { const e = mkEl(tag); e.textContent = text || ''; e.className = cls || ''; return e; },
  svgIcon: () => mkEl('svg'),
  jobKind: j => j.kind || 'video',
  jobToken: () => 'tok',
  canShareMediaFile: () => false,
  mediaDownloadName: j => j.id + '.mp4',
  qaSummaryText: () => '',
  navigator: { serviceWorker: {}, connection: {} },
  location: { href: 'http://127.0.0.1/', search: '' },
  document: { createElement: tag => mkEl(tag) },
  Image: function() { this.decode = () => Promise.resolve(); },
  caches: {
    open: async () => ({
      match: async () => null,
      put: async () => { cacheStorageWrites++; },
      keys: async () => []
    })
  },
  fetch: url => { fetches.push(url); return Promise.resolve({ ok: false }); }
};
vm.runInNewContext(fs.readFileSync('js/preview.js', 'utf8') + '\n;this.PreviewCache = PreviewCache;', ctx);

(async () => {
  // 1) Video preview cache miss -> direct <video src="api/preview/..."> without fetch()+abort()
  const vj = { id: 'v1', kind: 'video', state: 'done', media_ready: true, preview_status: 'ready', media_ver: 'v2' };
  ctx.renderPreview(vj);
  await new Promise(r => setImmediate(r));
  await new Promise(r => setImmediate(r));
  const vidEl = frame.children.find(c => c.tagName === 'VIDEO');
  const videoDirectSrc = vidEl?.src || '';
  const videoPoster = vidEl?.poster || '';
  const videoFetchCount = fetches.length;
  const has800msStripTimer = scheduledTimers.includes(800);

  // 2) Image preview -> 0ms immediate sm thumbnail + unified SW cache (no duplicate Cache Storage write)
  ctx.previewJob = 'i1';
  const ij = { id: 'i1', kind: 'image', state: 'done', media_ready: true, media_ver: 'v2' };
  ctx.renderPreview(ij);
  const imgImmediateSrc = frame.children[0]?.src || '';
  await ctx.PreviewCache.put(ij, { size: 1024, type: 'image/jpeg' }, 'image');
  const memHit = Boolean(await ctx.PreviewCache.get(ij, 'image'));

  console.log(JSON.stringify({
    videoDirectSrc, videoPoster, videoFetchCount, has800msStripTimer,
    imgImmediateSrc, cacheStorageWrites, memHit
  }));
})();
""")
    assert "api/preview/v1" in res["videoDirectSrc"] and "api/thumb/v1" in res["videoPoster"], res
    assert res["videoFetchCount"] == 0 and res["has800msStripTimer"], res
    assert "api/thumb/i1?size=sm" in res["imgImmediateSrc"], res
    assert res["cacheStorageWrites"] == 0 and res["memHit"], res
    print("PASS preview: direct native Range video stream (0 fetch+abort), 800ms strip fallback, 0ms sm->lg image, unified SW thumb cache")


def test_micro_benchmarks():
    res = _run_node(r"""
const fs = require('fs');
const vm = require('vm');
const { performance } = require('perf_hooks');

const pagerCtx = {
  console, Map, Set, Array, Object, Number, String, Boolean, Date, Intl, Math,
  lang: 'zh', L: zh => zh,
  document: { createElement: () => ({}) }
};
vm.runInNewContext(fs.readFileSync('js/pager.js', 'utf8'), pagerCtx);

const N = 200;
const ts = 1765000000;
// Warmup
pagerCtx.detailDate(ts);

const t0 = performance.now();
for (let i = 0; i < N; i++) {
  new Intl.DateTimeFormat('zh-CN', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false, timeZone: 'Asia/Shanghai' }).format(new Date((ts + i * 60) * 1000));
}
const uncachedMs = performance.now() - t0;

const t1 = performance.now();
for (let i = 0; i < N; i++) pagerCtx.detailDate(ts + i * 60);
const cachedMs = performance.now() - t1;

// Test svgIcon clone cache & lruSet cap
let createNsCount = 0;
let cloneCount = 0;
function mkSvg() {
  return {
    setAttribute() {},
    appendChild() {},
    cloneNode() { cloneCount++; return mkSvg(); }
  };
}
const coreCtx = {
  console, setTimeout, clearTimeout, Map, Set, Array, Object, Number, String, Boolean, Date, Math, JSON,
  localStorage: { getItem: () => null, setItem: () => {}, removeItem: () => {} },
  document: { documentElement: { setAttribute: () => {}, lang: 'zh-CN' }, getElementById: () => null, querySelectorAll: () => [], createElementNS: () => { createNsCount++; return mkSvg(); } },
  window: {}, navigator: { language: 'zh-CN' }, location: { pathname: '/', search: '', hash: '', href: 'http://127.0.0.1/' }
};
coreCtx.window = coreCtx;
vm.runInNewContext(fs.readFileSync('js/core.js', 'utf8'), coreCtx);
for (let i = 0; i < 200; i++) coreCtx.svgIcon('play', 14);
const m = new Map();
for (let i = 0; i < 350; i++) coreCtx.lruSet(m, 'k' + i, i, 200);

console.log(JSON.stringify({
  uncachedMs: Number(uncachedMs.toFixed(3)),
  cachedMs: Number(cachedMs.toFixed(3)),
  speedup: Number((uncachedMs / Math.max(0.01, cachedMs)).toFixed(1)),
  createNsCount,
  cloneCount,
  lruSize: m.size,
  lruHasOldest: m.has('k0'),
  lruHasNewest: m.has('k349')
}));
""")
    assert res["cachedMs"] < res["uncachedMs"] and res["speedup"] >= 5.0, res
    assert res["createNsCount"] <= 4 and res["cloneCount"] == 200, res
    assert res["lruSize"] == 200 and not res["lruHasOldest"] and res["lruHasNewest"], res
    print(
        f"PASS micro-benchmarks: detailDate x200 {res['uncachedMs']}ms->{res['cachedMs']}ms ({res['speedup']}x faster), "
        f"svgIcon x200 createElementNS={res['createNsCount']} clones={res['cloneCount']}, lruSet capped at {res['lruSize']}"
    )


def main():
    test_syntax_filesize_and_version_hygiene()
    test_bundler_minifier_and_sw_manifest()
    test_theme_head_zero_block_and_route_guard()
    test_topic_store_incremental_and_token_cache()
    test_storyboard_zero_video_storm_and_contract_d()
    test_closed_drawer_and_explore_patch()
    test_sse_realtime_and_polling_coordination()
    test_preview_instant_stream_and_unified_cache()
    test_micro_benchmarks()
    print("PASS validate_perf_v4_frontend: all 9 zero-build frontend performance suites verified")


if __name__ == "__main__":
    main()
