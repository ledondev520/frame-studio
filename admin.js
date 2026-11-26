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
  realtime: '实时语音'
};

let currentDays = 7;
let selectedDay = '';
let selectedActor = '';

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
    const err = new Error(data?.error || `请求失败（HTTP ${res.status}）`);
    err.status = res.status;
    throw err;
  }
  return data;
}

function showLogin(msg = '') {
  $('dashView').hidden = true;
  $('loginView').hidden = false;
  $('loginErr').textContent = msg;
  $('loginUser').focus();
}

function showDash() {
  $('loginView').hidden = true;
  $('dashView').hidden = false;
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
  const cachePct = r.input_tokens > 0 ? Math.round((r.cached_input_tokens / r.input_tokens) * 100) : 0;
  const cards = [
    {
      label: selectedDay ? `${selectedDay} 估算费用` : (currentDays === 1 ? '今日估算费用' : currentDays === 0 ? '累计估算费用' : `近 ${currentDays} 天估算费用`),
      val: usd(r.cost_usd),
      accent: true,
      sub: `今日 ${usd(t.cost_usd)} · 历史累计 ${usd(all.cost_usd)}`
    },
    {
      label: '缓存命中与节省',
      val: `省 ${usd(r.saved_usd)}`,
      sub: `前缀缓存 ${cachePct}%（${fmtNum(r.cached_input_tokens)} tok）· 结果秒回 ${fmtNum(r.app_cache_hits)} 次`
    },
    {
      label: '视频生成',
      val: `${fmtNum(r.videos)} 条`,
      sub: `Flow ${fmtNum(r.videos_flow)} · API ${fmtNum(r.videos_api)}（今日 ${fmtNum(t.videos)}）`
    },
    {
      label: '图片生成',
      val: `${fmtNum(r.images)} 张`,
      sub: `Flow ${fmtNum(r.images_flow)} · API ${fmtNum(r.images_api)}（今日 ${fmtNum(t.images)}）`
    },
    {
      label: '发散与分镜',
      val: `${fmtNum(r.inspires + r.plans)} 次`,
      sub: `发散 ${fmtNum(r.inspires)} · 编排 ${fmtNum(r.plans)}${r.avg_inspire_ttft_ms > 0 ? ` · 首字均 ${fmtDur(r.avg_inspire_ttft_ms)}` : ''}${r.avg_inspire_ms > 0 ? ` / 总均 ${fmtDur(r.avg_inspire_ms)}` : ''}`
    },
    {
      label: 'Flow 积分消耗',
      val: fmtNum(r.flow_credits),
      sub: Number.isFinite(flowCr) ? `当前账号余额 ${fmtNum(flowCr)} 积分` : 'API 账单计为 $0.00'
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
  const box = $('keyList');
  if (!rows.length) {
    box.replaceChildren(tx('p', '当前时间范围内暂无通道调用记录。', 'muted'));
    return;
  }
  box.replaceChildren(...rows.map(r => {
    const row = tx('div', '', 'keyRow');
    const top = tx('div', '', 'keyRowTop');
    const isGem = r.provider === 'gemini';
    top.append(
      tx('span', `${r.provider} · ${r.key_label}`, 'keyName'),
      tx('span', `${usd(r.cost_usd)}（今日 ${usd(r.today_cost_usd)}）`, 'costCell')
    );
    const meta = tx('div', '', 'keyMeta');
    const leftText = isGem
      ? `今日视频 ${r.today_videos} / 40 RPD · 今日生图 ${r.today_images}`
      : r.provider === 'flow'
        ? `消耗 ${fmtNum(r.flow_credits)} 积分 · 视频 ${r.videos} · 图片 ${r.images}`
        : `请求 ${fmtNum(r.requests)} · 视频 ${r.videos} · 图片 ${r.images}`;
    meta.append(
      tx('span', leftText),
      tx('span', `区间请求 ${fmtNum(r.requests)} 次${r.avg_elapsed_ms > 0 ? ` · 均耗时 ${fmtDur(r.avg_elapsed_ms)}` : ''}`)
    );
    row.append(top, meta);
    if (isGem) {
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
  }));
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
      syncFilterUI();
      loadUsage();
    };
    const badge = tx('span', r.actor_type === 'user' ? '已注册用户' : '访客 IP', 'badge' + (r.actor_type === 'user' ? ' isUser' : ''));
    const tdType = document.createElement('td');
    tdType.append(badge);
    tr.append(
      tx('td', r.actor),
      tdType,
      tx('td', fmtNum(r.requests), 'num'),
      tx('td', `${r.videos}（${r.videos_flow} / ${r.videos_api}）`, 'num'),
      tx('td', `${r.images}（${r.images_flow} / ${r.images_api}）`, 'num'),
      tx('td', `${r.inspires} / ${r.plans}`, 'num'),
      tx('td', fmtNum(r.flow_credits), 'num'),
      tx('td', usd(r.cost_usd), 'num costCell'),
      tx('td', fmtTime(r.last_seen))
    );
    return tr;
  }));
}

function renderEvents(rows) {
  $('eventsTitle').textContent = selectedActor ? `调用流水 · ${selectedActor}` : '近期调用流水';
  $('eventsCount').textContent = `最近 ${rows.length} 条`;
  const tbody = $('eventsBody');
  if (!rows.length) {
    const tr = document.createElement('tr');
    const td = tx('td', '暂无流水记录。', 'emptyRow');
    td.colSpan = 8;
    tr.append(td);
    tbody.replaceChildren(tr);
    return;
  }
  tbody.replaceChildren(...rows.map(e => {
    const tr = document.createElement('tr');
    const usageParts = [];
    if (e.duration_sec > 0) usageParts.push(`${e.duration_sec}s`);
    if (e.image_count > 0) usageParts.push(`${e.image_count} 张`);
    if (e.flow_credits > 0) usageParts.push(`${e.flow_credits} 积分`);
    if (e.provider === 'cache') {
      usageParts.push(e.saved_usd > 0 ? `结果缓存命中（省 ${usd(e.saved_usd)}）` : '结果缓存命中');
    } else if (e.input_tokens || e.output_tokens) {
      const cacheNote = e.cached_input_tokens > 0 ? `（含缓存 ${fmtNum(e.cached_input_tokens)}）` : '';
      usageParts.push(`${fmtNum(e.input_tokens)}/${fmtNum(e.output_tokens)} tok${cacheNote}`);
    }
    tr.append(
      tx('td', fmtTime(e.ts)),
      tx('td', e.actor),
      tx('td', ACTION_LABELS[e.action] || e.action),
      tx('td', `${e.provider} / ${e.model}`),
      tx('td', e.key_label || '-'),
      tx('td', fmtLatency(e), 'num'),
      tx('td', usageParts.join(' · ') || '-', 'num'),
      tx('td', usd(e.cost_usd), 'num costCell')
    );
    return tr;
  }));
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
      ? `Flow 在线（${accts.length || 1} 账号${Number.isFinite(flow.credits) ? ' · 剩 ' + fmtNum(flow.credits) + ' 积分' : ''}）`
      : 'Flow 离线';
    $('flowSummary').textContent = `${flowPart} · 更新于 ${fmtTime(Math.floor(Date.now() / 1000))}`;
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
    $('dashMsg').textContent = e.message || '加载失败';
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
    await loadUsage();
  } catch (err) {
    $('loginErr').textContent = err.message || '登录失败';
  } finally {
    btn.disabled = false;
  }
};

$('rangePills').onclick = e => {
  const b = e.target.closest('button[data-days]');
  if (!b) return;
  currentDays = Number(b.dataset.days);
  selectedDay = '';
  syncFilterUI();
  loadUsage();
};

$('dayInput').onchange = e => {
  selectedDay = e.target.value || '';
  syncFilterUI();
  loadUsage();
};

$('clearActorBtn').onclick = () => {
  selectedActor = '';
  syncFilterUI();
  loadUsage();
};

$('refreshBtn').onclick = () => loadUsage();

$('exportCsvBtn').onclick = () => {
  location.href = BASE + 'api/admin/usage.csv?' + queryStr();
};

$('logoutBtn').onclick = async () => {
  try { await reqJson('logout', {}); } catch {}
  showLogin('');
};

(async () => {
  try {
    await reqJson('admin/me');
    showDash();
    syncFilterUI();
    await loadUsage();
  } catch {
    showLogin('');
  }
})();
