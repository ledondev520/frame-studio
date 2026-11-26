'use strict';

const $ = id => document.getElementById(id);
const BASE = location.pathname.replace(/\/voice(?:\/|\.html)?$/, '') + '/';

let pc = null;
let dc = null;
let localStream = null;
let muted = false;
let currentAssistantEl = null;
let currentAssistantBuf = '';
let ttsBlobUrl = '';

function cleanVoiceError(err, fallback = '操作未完成，请稍后重试') {
  const name = typeof err === 'object' && err ? String(err.name || '') : '';
  const raw = typeof err === 'string' ? err : String(err?.message || '');
  const s = `${name} ${raw}`.trim();
  if (!s) return fallback;
  if (/NotAllowedError|PermissionDeniedError|permission\s*denied/i.test(s)) return '未获得麦克风权限，请在浏览器设置中允许访问麦克风。';
  if (/NotFoundError|DevicesNotFoundError|no\s+audio\s+device/i.test(s)) return '未检测到可用的麦克风设备。';
  if (/NotReadableError|TrackStartError/i.test(s)) return '麦克风正被其他应用占用，请关闭后重试。';
  if (/failed to fetch|load failed|network|abort/i.test(s)) return '网络连接波动，请稍后重试。';
  if (/413|too large|体积/i.test(s)) return '音频文件超过 15 MB 上限，请压缩或分段后重试。';
  if (/401|403|unauthoriz|forbidden|过期/i.test(s)) return '登录状态已过期，请重新登录。';
  if (/429|quota|billing|rate|繁忙/i.test(s)) return '当前语音服务繁忙或额度受限，请稍后再试。';
  if (/timeout|timed?\s*out|504/i.test(s)) return '语音服务响应超时，请稍后重试。';
  if (/HTTP\s*\d{3}|[{}\[\]<>]|SDP|Unexpected|SyntaxError|TypeError/i.test(raw)) return fallback;
  const cjk = (raw.match(/[\u4e00-\u9fff]/g) || []).length;
  const eng = (raw.match(/\b[A-Za-z]{3,}\b/g) || []).length;
  if (cjk >= 2 && eng <= 2 && raw.length <= 80) return raw;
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
    const fb = res.status === 401 || res.status === 403
      ? '登录状态已过期，请重新登录。'
      : res.status === 429
        ? '操作过于频繁，请稍后再试。'
        : '服务暂时异常，请稍后重试。';
    const err = new Error(cleanVoiceError(data?.error, fb));
    err.status = res.status;
    throw err;
  }
  return data;
}

function showLogin(msg = '') {
  $('studioView').hidden = true;
  $('loginView').hidden = false;
  $('loginErr').textContent = msg;
  $('loginUser').focus();
}

function showStudio() {
  $('loginView').hidden = true;
  $('studioView').hidden = false;
}

function formatPool(pool) {
  if (!pool || !pool.keys || !pool.keys.length) return 'OpenAI Key 未配置';
  const parts = pool.keys.map(k => {
    const rd = k.reset_day ? `${k.reset_day}号刷新/剩${k.days_left}天` : '';
    return `${k.mask}${rd ? ' (' + rd + ')' : ''}`;
  });
  return `OpenAI ${pool.count} Key 优先：${parts.join(' -> ')}`;
}

async function boot() {
  try {
    const st = await reqJson('voice/status');
    $('poolBadge').textContent = formatPool(st.pool);
    showStudio();
  } catch (e) {
    if (e.status === 401 || e.status === 403) showLogin('');
    else showLogin(cleanVoiceError(e, '无法加载状态，请稍后重试。'));
  }
}

$('loginForm').onsubmit = async e => {
  e.preventDefault();
  $('loginErr').textContent = '';
  $('loginBtn').disabled = true;
  try {
    await reqJson('login', {
      username: $('loginUser').value.trim(),
      password: $('loginPass').value
    });
    $('loginPass').value = '';
    await boot();
  } catch (err) {
    $('loginErr').textContent = cleanVoiceError(err, '登录失败，请检查账号密码后重试。');
  } finally {
    $('loginBtn').disabled = false;
  }
};

$('logoutBtn').onclick = async () => {
  stopRealtime();
  try { await reqJson('logout', {}); } catch {}
  showLogin('已退出登录');
};

document.querySelectorAll('.tabBar [data-tab]').forEach(btn => {
  btn.onclick = () => {
    const target = btn.dataset.tab;
    document.querySelectorAll('.tabBar [data-tab]').forEach(b => b.setAttribute('aria-selected', b === btn ? 'true' : 'false'));
    ['realtime', 'tts', 'diarize'].forEach(k => {
      $('pane-' + k).hidden = k !== target;
    });
  };
});

$('rtMode').onchange = () => {
  $('rtDirWrap').hidden = $('rtMode').value !== 'translate';
};

function clearEmptyHint() {
  const hint = $('rtTranscript').querySelector('.emptyHint');
  if (hint) hint.remove();
}

function appendTurn(role, text) {
  clearEmptyHint();
  const box = document.createElement('div');
  box.className = 'turn';
  const r = document.createElement('div');
  r.className = 'turnRole';
  r.textContent = role;
  const p = document.createElement('p');
  p.className = 'turnText';
  p.textContent = text;
  box.append(r, p);
  $('rtTranscript').append(box);
  $('rtTranscript').scrollTop = $('rtTranscript').scrollHeight;
  return p;
}

function setRtState(text, live = false) {
  const b = $('rtStateBadge');
  b.textContent = text;
  b.dataset.live = live ? '1' : '0';
}

function handleRealtimeEvent(ev) {
  const t = ev?.type || '';
  if (t === 'conversation.item.input_audio_transcription.completed') {
    const txt = String(ev.transcript || '').trim();
    if (txt) appendTurn('我（语音）', txt);
  } else if (t === 'response.output_audio_transcript.delta' || t === 'response.audio_transcript.delta' || t === 'response.text.delta') {
    const delta = String(ev.delta || '');
    if (!delta) return;
    if (!currentAssistantEl) {
      currentAssistantBuf = '';
      currentAssistantEl = appendTurn($('rtMode').value === 'translate' ? '同传译文' : 'AI 语音', '');
    }
    currentAssistantBuf += delta;
    currentAssistantEl.textContent = currentAssistantBuf;
    $('rtTranscript').scrollTop = $('rtTranscript').scrollHeight;
  } else if (t === 'response.output_audio_transcript.done' || t === 'response.audio_transcript.done' || t === 'response.done') {
    const finalTxt = String(ev.transcript || '').trim();
    if (finalTxt && !currentAssistantEl) {
      appendTurn($('rtMode').value === 'translate' ? '同传译文' : 'AI 语音', finalTxt);
    }
    currentAssistantEl = null;
    currentAssistantBuf = '';
  } else if (t === 'error') {
    $('rtMsg').textContent = cleanVoiceError(ev.error?.message || '', '实时语音连接异常，请重新发起通话。');
  }
}

async function negotiateSdp(offerSdp, secret, model) {
  const urls = [
    'https://api.openai.com/v1/realtime/calls',
    `https://api.openai.com/v1/realtime?model=${encodeURIComponent(model)}`
  ];
  let lastErr = '语音通道连接失败，请稍后重试。';
  for (const url of urls) {
    const res = await fetch(url, {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${secret}`,
        'Content-Type': 'application/sdp'
      },
      body: offerSdp
    });
    if (res.ok) return await res.text();
    lastErr = res.status === 429
      ? '当前语音服务繁忙或额度受限，请稍后再试。'
      : res.status === 401 || res.status === 403
        ? '语音通话临时凭证已失效，请重新发起通话。'
        : '语音通道连接失败，请稍后重试。';
    if (res.status !== 404) break;
  }
  throw new Error(lastErr);
}

function stopRealtime() {
  if (dc) { try { dc.close(); } catch {} dc = null; }
  if (pc) { try { pc.close(); } catch {} pc = null; }
  if (localStream) {
    localStream.getTracks().forEach(t => t.stop());
    localStream = null;
  }
  $('rtAudio').srcObject = null;
  currentAssistantEl = null;
  currentAssistantBuf = '';
  muted = false;
  $('rtStartBtn').hidden = false;
  $('rtStartBtn').disabled = false;
  $('rtStopBtn').hidden = true;
  $('rtMuteBtn').hidden = true;
  $('rtMuteBtn').textContent = '静音麦克风';
  setRtState('未连接', false);
}

$('rtStartBtn').onclick = async () => {
  $('rtMsg').textContent = '正在申请临时令牌并打开麦克风…';
  $('rtStartBtn').disabled = true;
  try {
    localStream = await navigator.mediaDevices.getUserMedia({ audio: true });
    const tok = await reqJson('realtime/token', {
      mode: $('rtMode').value,
      voice: $('rtVoice').value,
      direction: $('rtDirection').value,
      context: $('rtContext').value.trim()
    });
    setRtState('连接中…', false);
    pc = new RTCPeerConnection();
    pc.ontrack = e => { $('rtAudio').srcObject = e.streams[0]; };
    pc.onconnectionstatechange = () => {
      if (!pc) return;
      if (pc.connectionState === 'connected') {
        setRtState(`已连接 · ${tok.model}`, true);
        $('rtMsg').textContent = '通话已建立，可直接开口说话（支持随时打断）。';
      } else if (pc.connectionState === 'failed' || pc.connectionState === 'disconnected') {
        $('rtMsg').textContent = '通话连接已断开。';
        stopRealtime();
      }
    };
    localStream.getTracks().forEach(t => pc.addTrack(t, localStream));
    dc = pc.createDataChannel('oai-events');
    dc.onmessage = e => {
      try { handleRealtimeEvent(JSON.parse(e.data)); } catch {}
    };
    const offer = await pc.createOffer();
    await pc.setLocalDescription(offer);
    const answerSdp = await negotiateSdp(offer.sdp, tok.client_secret, tok.model);
    await pc.setRemoteDescription({ type: 'answer', sdp: answerSdp });
    $('rtStartBtn').hidden = true;
    $('rtStopBtn').hidden = false;
    $('rtMuteBtn').hidden = false;
  } catch (err) {
    $('rtMsg').textContent = cleanVoiceError(err, '通话启动失败，请稍后重试。');
    stopRealtime();
  }
};

$('rtStopBtn').onclick = () => {
  stopRealtime();
  $('rtMsg').textContent = '已挂断通话。';
};

$('rtMuteBtn').onclick = () => {
  if (!localStream) return;
  muted = !muted;
  localStream.getAudioTracks().forEach(t => { t.enabled = !muted; });
  $('rtMuteBtn').textContent = muted ? '恢复麦克风' : '静音麦克风';
};

$('rtClearBtn').onclick = () => {
  $('rtTranscript').innerHTML = '<p class="emptyHint">字幕已清空。</p>';
};

$('rtCopyBtn').onclick = async () => {
  const lines = [...$('rtTranscript').querySelectorAll('.turn')].map(el => {
    const r = el.querySelector('.turnRole')?.textContent || '';
    const t = el.querySelector('.turnText')?.textContent || '';
    return `[${r}] ${t}`;
  });
  if (!lines.length) { $('rtMsg').textContent = '暂无可复制的字幕。'; return; }
  try {
    await navigator.clipboard.writeText(lines.join('\n'));
    $('rtMsg').textContent = '已复制字幕到剪贴板。';
  } catch {
    $('rtMsg').textContent = '复制失败，请手动选中复制。';
  }
};

$('ttsRunBtn').onclick = async () => {
  const text = $('ttsInput').value.trim();
  if (!text) { $('ttsMsg').textContent = '请先输入旁白文案。'; return; }
  $('ttsRunBtn').disabled = true;
  $('ttsMsg').textContent = '正在合成旁白…';
  try {
    const res = await fetch(BASE + 'api/tts', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text, style: $('ttsStyle').value, voice: $('ttsVoice').value })
    });
    if (!res.ok) {
      let msg = '';
      try { msg = (await res.json()).error || ''; } catch {}
      throw new Error(cleanVoiceError(msg, res.status === 429 ? '当前语音服务繁忙，请稍后再试。' : '旁白合成失败，请稍后重试。'));
    }
    const blob = await res.blob();
    if (ttsBlobUrl) URL.revokeObjectURL(ttsBlobUrl);
    ttsBlobUrl = URL.createObjectURL(blob);
    const p = $('ttsPlayer');
    p.src = ttsBlobUrl;
    p.hidden = false;
    $('ttsDownload').href = ttsBlobUrl;
    $('ttsDownload').hidden = false;
    p.play().catch(() => {});
    $('ttsMsg').textContent = '合成完成，可直接播放或下载 MP3。';
  } catch (err) {
    $('ttsMsg').textContent = cleanVoiceError(err, '旁白合成失败，请稍后重试。');
  } finally {
    $('ttsRunBtn').disabled = false;
  }
};

$('diarizeFile').onchange = async e => {
  const file = e.target.files?.[0];
  e.target.value = '';
  if (!file) return;
  if (file.size > 15 * 1024 * 1024) {
    $('diarizeMsg').textContent = '文件超过 15MB，请先压缩或分段后再上传。';
    return;
  }
  $('diarizeMsg').textContent = `正在上传并转写 ${file.name}…`;
  $('diarizeOut').value = '';
  $('diarizeCopyBtn').hidden = true;
  try {
    const fd = new FormData();
    fd.append('file', file, file.name);
    fd.append('diarize', $('diarizeToggle').checked ? '1' : '0');
    const res = await fetch(BASE + 'api/transcribe', { method: 'POST', credentials: 'same-origin', body: fd });
    const rawText = await res.text();
    let data = null;
    try { data = rawText ? JSON.parse(rawText) : {}; } catch {}
    if (!res.ok) {
      const fb = res.status === 413
        ? '音频文件超过 15 MB 上限，请压缩或分段后重试。'
        : res.status === 401 || res.status === 403
          ? '登录状态已过期，请重新登录。'
          : '音频转写失败，请稍后重试。';
      throw new Error(cleanVoiceError(data?.error, fb));
    }
    if (!data) throw new Error('转写服务返回异常，请稍后重试。');
    $('diarizeOut').value = data.diarized_text || data.text || '';
    $('diarizeCopyBtn').hidden = !$('diarizeOut').value;
    const spk = data.speakers ? `，识别到 ${data.speakers} 位发言人` : '';
    $('diarizeMsg').textContent = `转写完成${spk}。`;
  } catch (err) {
    $('diarizeMsg').textContent = cleanVoiceError(err, '音频转写失败，请稍后重试。');
  }
};

$('diarizeCopyBtn').onclick = async () => {
  const txt = $('diarizeOut').value;
  if (!txt) return;
  try {
    await navigator.clipboard.writeText(txt);
    $('diarizeMsg').textContent = '已复制逐字稿到剪贴板。';
  } catch {
    $('diarizeMsg').textContent = '复制失败，请手动复制。';
  }
};

boot();
