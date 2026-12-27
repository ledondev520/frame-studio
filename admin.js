'use strict';

const $ = id => document.getElementById(id);
const tx = (tag, text, cls) => {
  const n = document.createElement(tag);
  if (text !== undefined && text !== null) n.textContent = text;
  if (cls) n.className = cls;
  return n;
};

const BASE = location.pathname.replace(/\/admin(?:\/|\.html)?$/, '') + '/';

const ACTION_LABELS = {
  render_video: '生成视频',
  render_image: '生成图片',
  inspire: '创意发散',
  inspire_hedge: '赛马取消(估)',
  inspire_fast: '快速诊断',
  inspire_prompts: '补全提示词',
  plan_video: '视频分镜',
  plan_image: '生图扩写',
  slug: '英文命名',
  tts: '旁白配音',
  transcribe: '音频转写',
  realtime: '实时语音',
  interview: '模拟面试',
  packager: '精包装',
  qa_decision: 'AI 质检',
  prompt_preflight: '提示词预检'
};

let currentDays = 7;
let selectedDay = '';
let selectedActor = '';
let keysExpanded = false;
const defaultEventsLimit = () => (window.innerWidth <= 640 ? 10 : 25);
let eventsLimit = defaultEventsLimit();
let lastKeys = [];
let lastEvents = [];

function shortModel(prov, model) {
  const m = String(model || '').replace(/^gemini-/, '').replace(/^gpt-image-/, 'gpt-img-').replace(/-sunburst$/, '');
  return prov === 'cache' ? 'cache' : `${prov}/${m}`;
}

function usd(v) {
  const n = Number(v || 0);
  if (n === 0) return '$0.00';
  if (n < 0.01) return '$' + n.toFixed(4);
  return '$' + n.toFixed(2);
}

function fmtNum(v) {
  return Number(v || 0).toLocaleString('en-US');
}

function fmtTime(ts) {
  if (!ts) return '-';
  const d = new Date(ts * 1000);
  const p = n => String(n).padStart(2, '0');
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

function fmtDur(ms) {
  const n = Number(ms || 0);
  if (!n || n <= 0) return '-';
  if (n < 1000) return `${Math.round(n)}ms`;
  const s = n / 1000;
  if (s < 60) return `${s.toFixed(1)}s`;
  const m = Math.floor(s / 60);
  const rem = Math.round(s - m * 60);
  return rem ? `${m}m ${rem}s` : `${m}m`;
}

function fmtLatency(e) {
  const el = Number(e?.elapsed_ms || 0);
  const tf = Number(e?.ttft_ms || 0);
  if (!el && !tf) return '-';
  if (e?.provider === 'cache') return fmtDur(el || tf);
  if (tf > 0 && el > 0 && tf < el) return `首字 ${fmtDur(tf)} / ${fmtDur(el)}`;
  return fmtDur(el || tf);
}

function cleanAdminError(err, fallback = '操作失败，请稍后重试') {
  const raw = typeof err === 'string' ? err : (err?.message || '');
  const s = String(raw || '').trim();
  if (!s) return fallback;
  if (/failed to fetch|load failed|network|abort/i.test(s)) return '网络连接波动，请稍后重试';
  if (/timeout|timed?\s*out|504/i.test(s)) return '服务响应超时，请稍后重试';
  if (/429|频繁|rate/i.test(s)) return '操作过于频繁，请稍后再试';
  if (/HTTP\s*\d{3}|[{}\[\]<>]|Unexpected|SyntaxError|TypeError/i.test(s)) return fallback;
  const cjk = (s.match(/[\u4e00-\u9fff]/g) || []).length;
  const eng = (s.match(/\b[A-Za-z]{3,}\b/g) || []).length;
  if (cjk >= 2 && eng <= 2 && s.length <= 80) return s;
  return fallback;
}

async function reqJson(path, body) {
  const res = await fetch(BASE + 'api/' + path, {
    credentials: 'same-origin',
    cache: 'no-store',
    method: body === undefined ? 'GET' : 'POST',
    headers: body === undefined ? {} : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body)
  });
  const text = await res.text();
  let data = null;
  try { data = text ? JSON.parse(text) : {}; } catch {}
  if (!res.ok) {
    const fallback = res.status === 401 || res.status === 403
      ? '登录状态已过期，请重新登录'
      : res.status === 429
        ? '操作过于频繁，请稍后再试'
        : res.status >= 500
          ? '服务暂时异常，请稍后重试'
          : '请求未能完成，请重试';
    const err = new Error(cleanAdminError(data?.error, fallback));
    err.status = res.status;
    throw err;
  }
  return data;
}

function showLogin(msg = '') {
  stopAdminSse();
  $('dashView').hidden = true;
  $('loginView').hidden = false;
  if ($('policyMessage')) $('policyMessage').textContent='';
  if ($('guestPolicy')) delete $('guestPolicy').dataset.dirty;
  $('loginErr').textContent = msg;
  $('loginUser').focus();
}

function showDash() {
  $('loginView').hidden = true;
  $('dashView').hidden = false;
}

// ---------- Live Pipeline Ops Panel (/api/admin/live + SSE /api/events) ----------
let adminSse = null;
let adminLiveTimer = 0;
let adminSseDebounce = 0;

function fmtRemSec(untilSec, nowSec) {
  const rem = Math.max(0, Math.round(Number(untilSec || 0) - Number(nowSec || Date.now() / 1000)));
  if (!rem) return '';
  if (rem < 60) return `${rem}s`;
  const m = Math.floor(rem / 60);
  if (m < 60) return `${m}m`;
  return `${Math.floor(m / 60)}h ${m % 60}m`;
}

function setLiveBadge(text, tone = 'muted') {
  const el = $('liveSseBadge');
  if (!el) return;
  el.textContent = text;
  el.className = 'liveBadge is-' + tone;
}

function renderAdminLive(data) {
  const grid = $('liveOpsGrid');
  const qWrap = $('liveQueueWrap');
  if (!grid || !data) return;
  const nowSec = Number(data.now || Math.floor(Date.now() / 1000));
  renderStations(data);
  const cnt = data.counts || {};
  const activeTotal = (cnt.planning || 0) + (cnt.queued || 0) + (cnt.running || 0);
  const flow = data.flow || {};
  const accts = Array.isArray(flow.accounts) ? flow.accounts : [];
  const coolRem = flow.cooling_until ? fmtRemSec(flow.cooling_until, nowSec) : '';
  const w = data.worker || {};
  const holds = Array.isArray(data.handoff_holds) ? data.handoff_holds : [];
  const packs = Array.isArray(data.pack_jobs) ? data.pack_jobs : [];
  const activePacks = packs.filter(p => p.status === 'queued' || p.status === 'running');

  const cards = [
    {
      label: '任务',
      val: activeTotal ? `${activeTotal} 个进行中` : '当前空闲',
      tone: activeTotal ? 'ok' : 'muted',
      sub: `编排 ${cnt.planning || 0} · 排队 ${cnt.queued || 0} · 渲染 ${cnt.running || 0} · 24h 失败 ${cnt.failed_24h || 0}`
    },
    {
      label: 'Flow 账号',
      val: coolRem ? `冷却中（约 ${coolRem}）` : (flow.online ? `在线（${accts.filter(a => a.online).length || 1} 账号）` : '离线，会员任务等待恢复'),
      tone: coolRem ? 'warn' : (flow.online ? 'ok' : 'muted'),
      sub: coolRem
        ? (flow.cooldown_reason || '通道冷却等待自动恢复')
        : [Number.isFinite(flow.credits) ? `余 ${fmtNum(flow.credits)} 积分` : '',data.last_in ? '上次接单 '+fmtTime(data.last_in) : '等待首单'].filter(Boolean).join(' · ')
    },
    {
      label: 'GPU 集群',
      val: (w.online_count || 0) > 0 ? `${w.online_count} 卡在线` : ((w.loading_count || 0) > 0 ? '模型加载中' : ((w.requesting_count || 0) > 0 ? '实例启动中' : '按需待唤醒')),
      tone: (w.online_count || 0) > 0 ? 'ok' : ((w.loading_count || w.requesting_count) ? 'warn' : 'muted'),
      sub: `运行 ${w.running_jobs || 0} · 排队 ${w.queued_jobs || 0}${w.runtime_limit ? ' · 触达卡限' : ''}${Array.isArray(w.preparation) && w.preparation.length ? ` · 准备中 ${w.preparation.length}` : ''}`
    },
    {
      label: '待核与包装',
      val: holds.length ? `${holds.length} 单防重锁` : (activePacks.length ? `${activePacks.length} 单精包装中` : '全部正常'),
      tone: holds.length ? 'warn' : (activePacks.length ? 'ok' : 'muted'),
      sub: `精包装服务：${data.packager_enabled ? '已启用' : '未启用'} · 24h 记录 ${packs.length}`
    }
  ];

  grid.replaceChildren(...cards.map(c => {
    const el = tx('div', '', 'liveOpsCard');
    el.append(
      tx('span', c.label, 'kpiLabel'),
      tx('strong', c.val, 'liveOpsVal is-' + c.tone),
      tx('span', c.sub, 'kpiSub')
    );
    return el;
  }));

  if ($('liveUpdatedAt')) {
    $('liveUpdatedAt').textContent = `更新于 ${fmtTime(nowSec).slice(6)}`;
  }

  if (!qWrap) return;
  const rows = [];
  const occupied = new Set((data.stations || []).map(s=>s.job).filter(Boolean));
  for (const j of (data.active_jobs || []).filter(j=>!occupied.has(j.id)).slice(0, 8)) {
    const tel = j.telemetry || {};
    const stageTxt = ({planning:'编排中',queued:'排队',cooling:'冷却中',rendering:'生成中',saving:'入库中',
      stitching:'拼片中',gpu_wake:'准备中'})[tel.stage_code] || '处理中';
    const row = tx('div', '', 'liveJobRow');
    row.append(
      tx('span', j.kind === 'image' ? '图' : '视', 'badge' + (j.kind === 'video' ? ' isUser' : '')),
      tx('span', j.brief || '制作中', 'liveJobTitle'),
      tx('span', `${stageTxt}${j.progress > 0 ? ' ' + j.progress + '%' : ''}${j.recovering ? ' · 恢复中' : ''}`, 'liveJobMeta')
    );
    rows.push(row);
  }
  for (const h of holds.slice(0, 4)) {
    const row = tx('div', '', 'liveJobRow isWarn');
    row.append(
      tx('span', '锁', 'badge'),
      tx('span', `防重核对 · ${h.job_id.slice(0, 10)} (${h.profile || 'flow'})`, 'liveJobTitle'),
      tx('span', `约 ${fmtRemSec(h.unlock_at, nowSec) || '即将'} 解锁`, 'liveJobMeta')
    );
    rows.push(row);
  }
  for (const p of activePacks.slice(0, 4)) {
    const row = tx('div', '', 'liveJobRow');
    row.append(
      tx('span', '精装', 'badge isUser'),
      tx('span', p.title || p.id, 'liveJobTitle'),
      tx('span', `${p.stage_label || p.stage} · ${p.progress || 0}%`, 'liveJobMeta')
    );
    rows.push(row);
  }
  qWrap.hidden = !rows.length;
  qWrap.replaceChildren(...rows);
}

async function loadAdminLive() {
  try {
    const data = await reqJson('admin/live');
    renderAdminLive(data);
  } catch (e) {
    if (e.status === 401 || e.status === 403) {
      showLogin('登录状态已过期，请重新登录。');
    }
  }
}

function stopAdminSse() {
  clearTimeout(adminLiveTimer);
  adminLiveTimer = 0;
  clearTimeout(adminSseDebounce);
  adminSseDebounce = 0;
  if (adminSse) {
    try { adminSse.close(); } catch {}
    adminSse = null;
  }
}

function startAdminSse() {
  stopAdminSse();
  if (document.hidden || $('dashView')?.hidden) return;
  const scheduleFallback = () => {
    clearTimeout(adminLiveTimer);
    adminLiveTimer = setTimeout(() => {
      if (!document.hidden && !$('dashView')?.hidden) loadAdminLive().finally(scheduleFallback);
    }, 10000);
  };
  if (typeof EventSource === 'function') {
    try {
      const es = new EventSource(BASE + 'api/events', { withCredentials: true });
      adminSse = es;
      const onReady = () => {
        if (adminSse !== es) return;
        setLiveBadge('实时', 'ok');
        scheduleFallback();
      };
      es.onopen = onReady;
      es.addEventListener('ready', onReady);
      es.addEventListener('state', () => {
        if (adminSse !== es || document.hidden) return;
        setLiveBadge('实时', 'ok');
        clearTimeout(adminSseDebounce);
        adminSseDebounce = setTimeout(() => { loadAdminLive(); }, 260);
      });
      es.onerror = () => {
        if (adminSse !== es) return;
        setLiveBadge('自动轮询', 'warn');
        try { es.close(); } catch {}
        adminSse = null;
        scheduleFallback();
      };
    } catch {
      setLiveBadge('自动轮询', 'warn');
    }
  } else {
    setLiveBadge('自动轮询', 'warn');
  }
  scheduleFallback();
}

function queryStr() {
  const sp = new URLSearchParams();
  if (selectedDay) sp.set('day', selectedDay);
  else sp.set('days', String(currentDays));
  if (selectedActor) sp.set('actor', selectedActor);
  return sp.toString();
}

function syncFilterUI() {
  for (const b of $('rangePills').querySelectorAll('button[data-days]')) {
    b.setAttribute('aria-pressed', String(!selectedDay && Number(b.dataset.days) === currentDays));
  }
  $('dayInput').value = selectedDay;
  const clearBtn = $('clearActorBtn');
  if (selectedActor) {
    clearBtn.hidden = false;
    clearBtn.textContent = `筛选主体：${selectedActor} ×`;
  } else {
    clearBtn.hidden = true;
  }
}

function renderKpis(data) {
  const r = data.totals.range;
  const t = data.totals.today;
  const all = data.totals.all_time;
  const flowCr = data.flow?.credits;
  const savePart = r.saved_usd > 0 ? ` · 省 ${usd(r.saved_usd)}` : '';
  const cards = [
    {
      label: selectedDay ? `${selectedDay} 费用` : (currentDays === 1 ? '今日费用' : currentDays === 0 ? '累计费用' : `${currentDays}天费用`),
      val: usd(r.cost_usd),
      accent: true,
      sub: `今 ${usd(t.cost_usd)} · 累 ${usd(all.cost_usd)}${savePart}`
    },
    {
      label: '视频',
      val: `${fmtNum(r.videos)} 条`,
      sub: `Flow ${fmtNum(r.videos_flow)} · API ${fmtNum(r.videos_api)} · 今 ${fmtNum(t.videos)}`
    },
    {
      label: '图片',
      val: `${fmtNum(r.images)} 张`,
      sub: `Flow ${fmtNum(r.images_flow)} · API ${fmtNum(r.images_api)} · 今 ${fmtNum(t.images)}`
    },
    {
      label: '发散 / 分镜',
      val: `${fmtNum(r.inspires + r.plans)} 次`,
      sub: `${fmtNum(r.inspires)}/${fmtNum(r.plans)}${r.avg_inspire_ttft_ms > 0 ? ` · 首 ${fmtDur(r.avg_inspire_ttft_ms)}` : ''}${r.avg_inspire_ms > 0 ? ` / 均 ${fmtDur(r.avg_inspire_ms)}` : ''}`
    },
    {
      label: 'Flow 积分',
      val: fmtNum(r.flow_credits),
      sub: Number.isFinite(flowCr) ? `余 ${fmtNum(flowCr)} 积分` : 'API 记 $0.00'
    }
  ];
  $('kpiGrid').replaceChildren(...cards.map(c => {
    const el = tx('div', '', 'kpiCard');
    el.append(
      tx('span', c.label, 'kpiLabel'),
      tx('strong', c.val, 'kpiVal' + (c.accent ? ' isAccent' : '')),
      tx('span', c.sub, 'kpiSub')
    );
    return el;
  }));
}

function renderDailyChart(daily) {
  const box = $('dailyChart');
  const maxCost = Math.max(0.01, ...daily.map(d => Number(d.cost_usd || 0)));
  box.replaceChildren(...daily.map(d => {
    const col = tx('button', '', 'barCol' + (selectedDay === d.day ? ' isSelected' : ''));
    col.type = 'button';
    col.title = `${d.day}：${usd(d.cost_usd)} · 视频 ${d.videos} · 图片 ${d.images} · 请求 ${d.requests}`;
    col.onclick = () => {
      selectedDay = selectedDay === d.day ? '' : d.day;
      syncFilterUI();
      loadUsage();
    };
    const track = tx('div', '', 'barTrack');
    const fill = tx('div', '', 'barFill');
    const pct = d.cost_usd > 0 ? Math.max(4, Math.round((d.cost_usd / maxCost) * 100)) : 0;
    fill.style.height = pct + '%';
    track.append(fill);
    col.append(
      tx('span', d.cost_usd > 0 ? usd(d.cost_usd) : '', 'barAmt'),
      track,
      tx('span', d.day.slice(5), 'barDay')
    );
    return col;
  }));
}

function renderKeys(rows) {
  lastKeys = (rows || []).filter(r => r.provider !== 'cache');
  const box = $('keyList');
  if (!lastKeys.length) {
    box.replaceChildren(tx('p', '当前时间范围内暂无通道调用记录。', 'muted'));
    return;
  }
  const visible = keysExpanded ? lastKeys : lastKeys.slice(0, 4);
  const nodes = visible.map(r => {
    const row = tx('div', '', 'keyRow');
    const top = tx('div', '', 'keyRowTop');
    const isGem = r.provider === 'gemini';
    const costTxt = r.today_cost_usd > 0 ? `${usd(r.cost_usd)}（今 ${usd(r.today_cost_usd)}）` : usd(r.cost_usd);
    const keyTitle = r.key_label && r.key_label !== r.provider ? `${r.provider} · ${r.key_label}` : r.provider;
    top.append(
      tx('span', keyTitle, 'keyName'),
      tx('span', costTxt, 'costCell')
    );
    const meta = tx('div', '', 'keyMeta');
    const parts = [];
    if (r.provider === 'flow') {
      parts.push(`${fmtNum(r.flow_credits)} 积分`);
      if (r.videos) parts.push(`视 ${r.videos}`);
      if (r.images) parts.push(`图 ${r.images}`);
    } else {
      if (isGem && r.today_videos > 0) parts.push(`今视 ${r.today_videos}/40`);
      if (r.videos && !isGem) parts.push(`视 ${r.videos}`);
      if (r.images) parts.push(`图 ${r.images}`);
      if (!parts.length) parts.push(`文本/发散`);
    }
    meta.append(
      tx('span', parts.join(' · ')),
      tx('span', `${fmtNum(r.requests)} 次${r.avg_elapsed_ms > 0 ? ` · 均 ${fmtDur(r.avg_elapsed_ms)}` : ''}`)
    );
    row.append(top, meta);
    if (isGem && r.today_videos > 0) {
      const meter = tx('div', '', 'meter');
      const fill = document.createElement('i');
      const pct = Math.min(100, Math.round((r.today_videos / 40) * 100));
      fill.style.width = pct + '%';
      if (pct >= 85) fill.className = 'isDanger';
      else if (pct >= 60) fill.className = 'isWarn';
      meter.append(fill);
      row.append(meter);
    }
    return row;
  });
  if (lastKeys.length > 4) {
    const btn = tx('button', keysExpanded ? '收起通道列表' : `展开其余 ${lastKeys.length - 4} 个通道`, 'moreBtn');
    btn.type = 'button';
    btn.onclick = () => { keysExpanded = !keysExpanded; renderKeys(lastKeys); };
    nodes.push(btn);
  }
  box.replaceChildren(...nodes);
}

function renderActors(rows) {
  $('actorCount').textContent = `${rows.length} 个主体`;
  const tbody = $('actorBody');
  if (!rows.length) {
    const tr = document.createElement('tr');
    const td = tx('td', '当前时间范围内暂无请求记录。', 'emptyRow');
    td.colSpan = 9;
    tr.append(td);
    tbody.replaceChildren(tr);
    return;
  }
  tbody.replaceChildren(...rows.map(r => {
    const tr = tx('tr', '', 'clickable' + (selectedActor === r.actor ? ' isActiveRow' : ''));
    tr.onclick = () => {
      selectedActor = selectedActor === r.actor ? '' : r.actor;
      eventsLimit = defaultEventsLimit();
      syncFilterUI();
      loadUsage();
    };
    const badge = tx('span', r.actor_type === 'user' ? '已注册用户' : '访客 IP', 'badge' + (r.actor_type === 'user' ? ' isUser' : ''));
    const tdType = document.createElement('td');
    tdType.append(badge);
    const mTd = tx('td', '', 'mOnly');
    const mTop = tx('div', '', 'mTop');
    const mMain = tx('div', '', 'mMain');
    mMain.append(tx('span', r.actor, 'mAct'));
    if (r.actor_type === 'user') mMain.append(tx('span', '用户', 'badge isUser'));
    mTop.append(mMain, tx('span', usd(r.cost_usd), 'mCost'));
    const mParts = [`${fmtNum(r.requests)} 次`];
    if (r.videos) mParts.push(`视 ${r.videos}(${r.videos_flow}/${r.videos_api})`);
    if (r.images) mParts.push(`图 ${r.images}`);
    if (r.inspires || r.plans) mParts.push(`散 ${r.inspires}/${r.plans}`);
    if (r.flow_credits) mParts.push(`${fmtNum(r.flow_credits)} 积分`);
    mParts.push(fmtTime(r.last_seen).slice(0, 11));
    mTd.append(mTop, tx('div', mParts.join(' · '), 'mSub'));
    tr.append(
      tx('td', r.actor),
      tdType,
      tx('td', fmtNum(r.requests), 'num'),
      tx('td', `${r.videos}（${r.videos_flow} / ${r.videos_api}）`, 'num'),
      tx('td', `${r.images}（${r.images_flow} / ${r.images_api}）`, 'num'),
      tx('td', `${r.inspires} / ${r.plans}`, 'num'),
      tx('td', fmtNum(r.flow_credits), 'num'),
      tx('td', usd(r.cost_usd), 'num costCell'),
      tx('td', fmtTime(r.last_seen)),
      mTd
    );
    return tr;
  }));
}

function renderEvents(rows) {
  lastEvents = rows || [];
  $('eventsTitle').textContent = selectedActor ? `流水 · ${selectedActor}` : '近期调用流水';
  $('eventsCount').textContent = `共 ${lastEvents.length} 条`;
  const tbody = $('eventsBody');
  const moreBtn = $('eventsMoreBtn');
  if (!lastEvents.length) {
    const tr = document.createElement('tr');
    const td = tx('td', '暂无流水记录。', 'emptyRow');
    td.colSpan = 8;
    tr.append(td);
    tbody.replaceChildren(tr);
    if (moreBtn) moreBtn.hidden = true;
    return;
  }
  const shown = lastEvents.slice(0, eventsLimit);
  tbody.replaceChildren(...shown.map(e => {
    const tr = document.createElement('tr');
    const usageParts = [];
    if (e.duration_sec > 0) usageParts.push(`${e.duration_sec}s`);
    if (e.image_count > 0) usageParts.push(`${e.image_count} 张`);
    if (e.flow_credits > 0) usageParts.push(`${e.flow_credits} 积分`);
    if (e.provider === 'cache') {
      usageParts.push(e.saved_usd > 0 ? `缓存省 ${usd(e.saved_usd)}` : '缓存命中');
    } else if (e.input_tokens || e.output_tokens) {
      const cacheNote = e.cached_input_tokens > 0 ? `（含缓存 ${fmtNum(e.cached_input_tokens)}）` : '';
      usageParts.push(`${fmtNum(e.input_tokens)}/${fmtNum(e.output_tokens)} tok${cacheNote}`);
    }
    const lat = fmtLatency(e);
    const mTd = tx('td', '', 'mOnly');
    const mTop = tx('div', '', 'mTop');
    const mMain = tx('div', '', 'mMain');
    mMain.append(
      tx('span', ACTION_LABELS[e.action] || e.action, 'mAct'),
      tx('span', `${shortModel(e.provider, e.model)}${e.key_label && e.key_label !== e.provider ? ' · ' + e.key_label : ''}`, 'mMod')
    );
    mTop.append(mMain, tx('span', usd(e.cost_usd), 'mCost'));
    const mSubParts = [fmtTime(e.ts).slice(6)];
    if (lat !== '-') mSubParts.push(lat.replace('首字 ', '首 '));
    if (usageParts.length) mSubParts.push(usageParts.join(' · '));
    if (!selectedActor && e.actor) mSubParts.push(e.actor);
    mTd.append(mTop, tx('div', mSubParts.join(' · '), 'mSub'));
    tr.append(
      tx('td', fmtTime(e.ts)),
      tx('td', e.actor),
      tx('td', ACTION_LABELS[e.action] || e.action),
      tx('td', `${e.provider} / ${e.model}`),
      tx('td', e.key_label || '-'),
      tx('td', lat, 'num'),
      tx('td', usageParts.join(' · ') || '-', 'num'),
      tx('td', usd(e.cost_usd), 'num costCell'),
      mTd
    );
    return tr;
  }));
  if (moreBtn) {
    const rem = lastEvents.length - shown.length;
    moreBtn.hidden = rem <= 0;
    if (rem > 0) {
      moreBtn.textContent = `展开更多流水（剩余 ${rem} 条）`;
      moreBtn.onclick = () => { eventsLimit += 30; renderEvents(lastEvents); };
    }
  }
}

function renderPricing(items) {
  $('pricingList').replaceChildren(...(items || []).map(p => {
    const li = document.createElement('li');
    li.append(tx('strong', p.label + '：'), document.createTextNode(p.rate));
    return li;
  }));
}

async function loadUsage() {
  $('dashMsg').textContent = '';
  try {
    const data = await reqJson('admin/usage?' + queryStr());
    const flow = data.flow || {};
    const accts = Array.isArray(flow.accounts) ? flow.accounts.filter(a => a.online) : [];
    const flowPart = flow.online
      ? `Flow ${accts.length || 1} 账号${Number.isFinite(flow.credits) ? ' · 余 ' + fmtNum(flow.credits) : ''}`
      : 'Flow 离线';
    $('flowSummary').textContent = `${flowPart} · ${fmtTime(Math.floor(Date.now() / 1000)).slice(6, 11)}`;
    renderKpis(data);
    renderDailyChart(data.daily || []);
    renderKeys(data.by_key || []);
    renderActors(data.by_actor || []);
    renderEvents(data.events || []);
    renderPricing(data.pricing || []);
  } catch (e) {
    if (e.status === 401 || e.status === 403) {
      showLogin('登录状态已过期，请重新登录。');
      return;
    }
    $('dashMsg').textContent = cleanAdminError(e, '加载失败，请稍后重试');
  }
}

$('backToStudio').href = BASE;
$('backToStudioLogin').href = BASE;

$('loginForm').onsubmit = async e => {
  e.preventDefault();
  const btn = $('loginBtn');
  $('loginErr').textContent = '';
  btn.disabled = true;
  try {
    await reqJson('login', {
      username: $('loginUser').value.trim(),
      password: $('loginPass').value
    });
    $('loginPass').value = '';
    showDash();
    syncFilterUI();
    await Promise.all([loadUsage(), loadAdminLive()]);
    startAdminSse();
  } catch (err) {
    $('loginErr').textContent = cleanAdminError(err, '登录失败，请检查账号密码后重试');
  } finally {
    btn.disabled = false;
  }
};

$('rangePills').onclick = e => {
  const b = e.target.closest('button[data-days]');
  if (!b) return;
  currentDays = Number(b.dataset.days);
  selectedDay = '';
  eventsLimit = defaultEventsLimit();
  syncFilterUI();
  loadUsage();
};

$('dayInput').onchange = e => {
  selectedDay = e.target.value || '';
  eventsLimit = defaultEventsLimit();
  syncFilterUI();
  loadUsage();
};

$('clearActorBtn').onclick = () => {
  selectedActor = '';
  eventsLimit = defaultEventsLimit();
  syncFilterUI();
  loadUsage();
};

$('refreshBtn').onclick = () => { loadUsage(); loadAdminLive(); };

$('exportCsvBtn').onclick = () => {
  location.href = BASE + 'api/admin/usage.csv?' + queryStr();
};

$('logoutBtn').onclick = async () => {
  try { await reqJson('logout', {}); } catch {}
  showLogin('');
};

function syncAdminThemeBtns() {
  const isLight = document.documentElement.dataset.theme === 'light';
  const tip = isLight ? '切换至暗夜模式' : '切换至白天模式';
  for (const id of ['adminThemeBtn', 'loginThemeBtn']) {
    const b = $(id);
    if (!b) continue;
    b.title = tip;
    b.setAttribute('aria-label', tip);
  }
}

function toggleAdminTheme() {
  const root = document.documentElement;
  const next = root.dataset.theme === 'light' ? 'dark' : 'light';
  const isLight = next === 'light';
  const bg = isLight ? '#f4f5ef' : '#111311';
  root.classList.add('isThemeSwitching');
  if (isLight) root.dataset.theme = 'light';
  else delete root.dataset.theme;
  root.style.backgroundColor = bg;
  root.style.colorScheme = next;
  try { localStorage.setItem('frame-room:theme', JSON.stringify(next)); } catch {}
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.content = bg;
  syncAdminThemeBtns();
  requestAnimationFrame(() => requestAnimationFrame(() => root.classList.remove('isThemeSwitching')));
}

for (const id of ['adminThemeBtn', 'loginThemeBtn']) {
  if ($(id)) $(id).onclick = toggleAdminTheme;
}
syncAdminThemeBtns();

(async () => {
  try {
    await reqJson('admin/me');
    showDash();
    syncFilterUI();
    await Promise.all([loadUsage(), loadAdminLive()]);
    startAdminSse();
  } catch {
    showLogin('');
  }
})();

document.addEventListener('visibilitychange', () => {
  if (document.hidden) stopAdminSse();
  else if (!$('dashView')?.hidden) {
    loadAdminLive();
    startAdminSse();
  }
});

function renderStations(data) {
  const deck=$('stationDeck');
  if (!deck || !data.stations) return;
  const reasons={'page-held':'页面有草稿或在途操作', 'page-missing':'常驻页丢失',
    'browser-closed':'浏览器已关闭',auth:'等待登录验证',restricted:'平台提示限制',
    'no-match':'画本未核实',unavailable:'页面检查未通过',busy:'页面使用中'};
  deck.replaceChildren(...data.stations.map(s=>{
    const row=tx('div','','stationBox');
    const busy=s.state==='busy', offline=s.state==='offline';
    const active=(data.active_jobs||[]).find(j=>j.id===s.job);
    const title=tx('div','','stationTitle');
    const text=offline?'暂停接单':busy?'制作中':'可接单';
    title.append(tx('strong',s.label+' 工位'),tx('span',text,'liveBadge '+(offline?'is-warn':'is-ok')));
    const detail=offline?(reasons[s.reason] || (s.age==null || s.age>=50?'连接中断，等待重连':'正在复查原页面')):
      busy?(active?.brief || '正在核对交接'):'等待下一单';
    const line=tx('div',detail,'stationText');
    line.title=detail;
    const last=s.success ? '上次完成 '+fmtTime(s.success) : '暂无成片记录';
    const since=busy && s.since ? '已用 '+fmtDur(1000*Math.max(1,data.now-s.since)) :
      s.age==null?'无连接记录':s.age+' 秒前更新';
    row.append(title,line,tx('span',last+' · '+since,'kpiSub'));
    return row;
  }));
  const cfg=data.policy;
  if (!cfg) return;
  $('guestSpend').textContent='今日已预留或使用 '+data.spent+' / '+cfg.shared+' 积分';
  const form=$('guestPolicy');
  if (!form.dataset.dirty) {
    $('guestPersonal').value=cfg.personal;
    $('guestShared').value=cfg.shared;
    $('inviteOnly').checked=cfg.invite_only;
    $('reserveInternal').checked=cfg.reserve;
  }
  form.oninput=()=>{ form.dataset.dirty='1'; };
  const update=async (payload,btn)=>{
    btn.disabled=true;
    try {
      const res=await reqJson('admin/guest-policy',payload);
      if (!payload.issue) delete form.dataset.dirty;
      $('policyMessage').textContent=payload.issue ? '一次性邀请码  '+res.code : '规则已保存，对新订单生效';
      if (payload.issue) {
        $('policyMessage').tabIndex=0;
        $('policyMessage').focus();
      }
      await loadAdminLive();
    } catch(err) { $('policyMessage').textContent=err.message; }
    finally { btn.disabled=false; }
  };
  form.onsubmit=e=>{
    e.preventDefault();
    update({personal:$('guestPersonal').valueAsNumber, shared:$('guestShared').valueAsNumber,
      invite_only:$('inviteOnly').checked,reserve:$('reserveInternal').checked},form.querySelector('[type=submit]'));
  };
  $('issueGuest').onclick=e=>update({issue:true},e.currentTarget);
}
