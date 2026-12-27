'use strict';

// ---------- Status / Error Cleaning & User-Facing Messages ----------
const DIRECT_STATUS_RULES = [
  [/已核实本次未生成/, '已核实本次未生成，可以手动重试。', 'No output was produced. You can retry now.'],
  [/上次生成结果还未确认|网页接管未完成.*(?:no-match|uncertain)/, '上次生成结果还未确认，为避免重复生成，暂不能重试。', 'The previous result is unconfirmed. Retry is paused to avoid duplicates.'],
  [/同一素材已有未确认的网页任务/, '本次请求因原任务结果未确认而被拦截，未重复提交。', 'This duplicate was blocked because the previous result was unconfirmed.'],
  [/相同的图片正在生成或排队/, '相同的图片正在生成或排队，请勿重复提交。', 'The same image is already queued or rendering.'],
  [/^(?:已直连|等待)\s*(?:Flow|Gemini\s*API|OpenAI|图像\s*API)\s*生成/i, '排队生成中…', 'Queued…'],
  [/^已保存[，,]\s*等待/, '排队生成中…', 'Queued…'],
  [/^(?:创作描述已完成|分镜已就绪)[，,]\s*等待/i, '分镜已就绪，排队生成中…', 'Storyboard ready, queued…'],
  [/^(?:Flow\s*)?正在(?:通过\s*[^生]+)?生成图片/i, '正在生成图片…', 'Rendering image…'],
  [/^Flow\s*不可用[，,]?\s*改用图像\s*API\s*生成/i, '正在生成图片…', 'Rendering image…'],
  [/正在(?:通过\s*[^生]+)?生成\s*$/i, '正在生成中…', 'Rendering…'],
  [/^Flow\s*不可用[，,]?\s*正在通过/i, '正在生成中…', 'Rendering…'],
  [/已领取任务/, '已接单，即将开始…', 'Accepted, starting…'],
  [/正在生成第\s*(\d+)\s*\/\s*(\d+)\s*镜/, m => L(`正在生成第 ${m[1]}/${m[2]} 镜…`, `Rendering shot ${m[1]}/${m[2]}…`)],
  [/已有第\s*(\d+)\s*\/\s*(\d+)\s*镜/, m => L(`已复用第 ${m[1]}/${m[2]} 镜`, `Reused shot ${m[1]}/${m[2]}`)],
  [/正在拼接成片/, '正在拼接成片…', 'Stitching final video…'],
  [/图片已生成[，,]?\s*正在保存/, '图片已生成，正在保存…', 'Image rendered, saving…'],
  [/^已完成/, '已完成', 'Completed'],
  [/^已取消$/, '已取消', 'Cancelled'],
  [/衔接检查[：:]\s*(\d+)\s*处接缝平滑/, m => L(`衔接检查：${m[1]} 处镜头接缝平滑`, `Seam check: ${m[1]} smooth transition(s)`)],
  [/衔接检查[：:]\s*第\s*([^处]+)处接缝检测到明显跳变/, m => L(`衔接检查：第 ${m[1].trim()} 处镜头衔接有轻微跳变`, `Seam check: noticeable jump at cut ${m[1].trim()}`)],
  [/衔接检查未能完成/, '画面衔接检查未完成（不影响成片播放）', 'Seam check skipped (video playback unaffected)'],
  [/没有可靠节拍/, '配乐未检测到固定节拍，已按音色自动平滑衔接', 'No fixed beat detected; music looped smoothly by timbre'],
];

const VALIDATION_ERROR_RULES = [
  [/已有\s*(\d+)\s*个任务等待或生成/, m => L(`已有 ${m[1]} 个任务正在排队或生成，请等完成后再提交。`, `You already have ${m[1]} active or queued tasks. Please wait for one to finish.`)],
  [/本小时提交较多/, '当前提交较频繁，请稍后再试。', 'Too many submissions this hour. Please try again later.'],
  [/队列已满/, '当前队列已满，请稍后再试。', 'Queue is currently full. Please try again shortly.'],
  [/保存主题过于频繁/, '保存过于频繁，请稍后再试。', 'Saving too frequently. Please wait a moment.'],
  [/尝试过多|申请过于频繁/, '操作过于频繁，请稍后再试。', 'Too many attempts. Please try again later.'],
];

const ACTION_ERROR_RULES = [
  [/参考图无效或已过期|参考图文件已过期|分镜参考图无效或已过期/, '参考图无效或已过期，请重新上传。', 'Reference image is invalid or expired. Please upload it again.'],
  [/参考图需要\s*PNG|HTTP\s*415/i, '仅支持 PNG 或 JPG 格式的图片。', 'Only PNG or JPEG images are supported.'],
  [/参考图需小于|体积过大|内容过长|主题内容过大|MP4\s*大小须在|HTTP\s*413/i, '文件或内容体积过大，请压缩后重试。', 'File or payload is too large. Please reduce its size and retry.'],
  [/最多支持\s*(\d+)\s*张参考图/, m => L(`最多支持 ${m[1]} 张参考图。`, `Up to ${m[1]} reference images are supported.`)],
  [/续拍暂不支持参考图/, '续拍暂不支持参考图。', 'Reference images are not supported for video sequels yet.'],
  [/首帧图只用于视频/, '首帧图仅用于视频，且不能与参考图同时使用。', 'First-frame image is for videos only and cannot be combined with reference images.'],
  [/单镜首帧图与参考图不能同时使用/, '单个镜头不能同时使用首帧图和参考图。', 'A shot cannot use both a first-frame image and reference images.'],
  [/参考图不支持\s*H3\s*GPU/i, '参考图暂不支持 H3 GPU，请改选自动模式。', 'Reference images require cloud generation; please switch to Auto mode.'],
  [/图片不能作为续拍原片|图片不支持视频续拍/, '图片不支持作为视频续拍原片。', 'Images cannot be used as the source for a video sequel.'],
  [/视频续拍仅支持\s*H3\s*GPU/i, '视频续拍当前仅支持 H3 GPU。', 'Video sequels currently require H3 GPU.'],
  [/续拍暂不支持自定义分镜/, '续拍暂不支持自定义分镜表。', 'Custom shot lists are not supported for sequels yet.'],
  [/原片尚未就绪/, '原片尚未同步完成，请稍后再续拍。', 'Source video is still syncing. Please wait a moment before extending.'],
  [/图片尚未就绪/, '图片尚未同步完成，请稍后重试。', 'Image is still syncing. Please try again shortly.'],
  [/上一版记录不存在|没有此任务|没有此图片任务|原图文件不存在|原片未同步/, '对应的作品记录不存在或已清理。', 'The requested item could not be found.'],
  [/仅可取消仍在队列的任务/, '仅可取消仍在排队中的任务。', 'Only queued tasks can be cancelled.'],
  [/激活链接已用过或已过期/, '激活链接已使用或已过期，请在已连接设备上重新创建链接。', 'Activation link has expired or was already used. Please create a new link.'],
  [/配对码无效或已过期/, '配对码无效或已过期。', 'Pairing code is invalid or expired.'],
  [/请先解锁工作台/, '请先解锁工作台。', 'Please unlock the studio first.'],
  [/请刷新页面重新连接/, '连接状态已过期，请刷新页面后重试。', 'Session expired. Please refresh the page.'],
  [/账号或密码不正确/, '账号或密码不正确。', 'Incorrect username or password.'],
  [/口令不正确/, '口令不正确。', 'Incorrect passphrase.'],
  [/无权执行此操作|无权修改此主题/, '无权执行此操作。', 'You do not have permission for this action.'],
  [/来源不匹配/, '请求来源校验未通过，请刷新页面后重试。', 'Request origin mismatch. Please refresh and try again.'],
  [/请输入创意|请填写创意|先输入客户需求/, '请先输入创意描述或上传参考图。', 'Please enter a creative brief or upload a reference image first.'],
  [/正在编写另一份分镜/, '正在编写另一份分镜，请稍后重试。', 'Another storyboard is being drafted. Please try again shortly.'],
  [/同一请求编号的内容不同|请求编号不可用|请求编号无效/, '提交状态冲突，请重新提交。', 'Submission conflict detected. Please try again.'],
  [/自定义分镜支持|每镜需填写提示词|各镜时长之和|分镜总时长|片长支持/, '分镜时长或内容配置无效，请检查后重试。', 'Invalid shot duration or configuration. Please check and retry.'],
];

const FALLBACK_ERROR_RULES = [
  [/多次中断[，,]?\s*已停止/, '任务多次中断，已自动停止以避免重复扣费。', 'Task interrupted repeatedly and stopped to avoid duplicate charges.', '任务多次中断已停止', 'Task interrupted repeatedly'],
  [/登录已失效|未登录|HTTP\s*(?:401|403)|\b(?:401|403)\b|unauthoriz|forbidden|permission[_ -]?denied|invalid[_ -]?(?:api|ephemeral)[_ -]?key|session\s*expired|authentication/i, '云端生成通道鉴权异常，服务端正在恢复，请稍后重试。', 'Cloud engine authorization is refreshing. Please try again shortly.', '原通道鉴权暂不可用', 'Primary engine authorization unavailable'],
  [/未配置/, '该生成通道暂未启用，请稍后重试。', 'This generation channel is currently unavailable. Please try again later.', '原通道暂未启用', 'Primary engine unavailable'],
  [/HTTP\s*504|\b504\b|timeout|timed?\s*out|deadline[_ -]?exceeded|暂时未响应|检查超时|超时/i, '服务响应超时，请稍后重试。', 'Request timed out. Please try again.', '原通道响应超时', 'Primary engine timed out'],
  [/输出流中断|输出中断/, '生成过程中断，请重试。', 'Generation stream interrupted. Please retry.', '生成过程中断', 'Generation interrupted'],
  [/内容过长被截断/, '生成内容过长被截断，请重试。', 'Generated output was truncated. Please retry.', '生成内容过长被截断', 'Output truncated'],
  [/未通过校验|返回格式异常/, '生成结果格式异常，请重试或微调描述。', 'Unexpected output format. Please retry or adjust your brief.', '生成结果格式异常', 'Output format error'],
  [/原片取回失败|未交付|没有交付|没有找到输出文件|不是有效\s*MP4|不是有效\s*PNG|没有返回图片|无法转换的图片/, '生成结果回传异常，请核对作品或重试。', 'Generated media could not be delivered cleanly. Please check or retry.', '生成结果回传异常', 'Media delivery issue'],
  [/已有.*提交记录|结果待核对|提交后中断/, '该镜头已有提交记录，请核对生成结果后再试。', 'This shot was already submitted. Please check your output before retrying.', '提交状态待核对', 'Submission status pending verification'],
  [/failed to fetch|load failed|network\s*error|networkerror|err_network|err_connection|econnreset|connection\s*(?:reset|refused|closed|aborted)|socket|ssl|urlerror|oserror|abort(?:ed)?|the operation was aborted/i, '网络连接波动，请求未完成，请重试。', 'Network connection interrupted. Please try again.', '网络连接波动', 'Network interrupted'],
  [/quotaexceeded|storage\s*quota/i, '浏览器本地存储空间不足，请清理部分旧项目后重试。', 'Browser local storage is full. Please remove older projects and retry.', null, null],
  [/notsupportederror|securityerror/i, '当前浏览器暂不支持此操作。', 'This action is not supported in your current browser.', null, null],
  [/video\s*not\s*ready|未找到该精包装|成片尚未生成|成片尚未就绪|源素材不存在|HTTP\s*404|\b404\b|not found|nosuchkey/i, '请求的资源不存在或已过期。', 'Requested item was not found or has expired.', null, null],
  [/cannot read|is not a function|is not defined|unexpected token|json\s+at\s+position/i, '页面处理响应时遇到异常，请刷新重试。', 'Unexpected response error. Please refresh and retry.', null, null],
  [/云端渲染排队超时|Render queue wait timeout/i, '云端渲染排队超时，请稍后重试。', 'Cloud render queue timed out. Please try again shortly.', null, null],
  [/worker launch failed|云端渲染任务启动失败|云端精包装启动失败|提交云端失败/i, '云端任务启动失败，请稍后重试。', 'Cloud task failed to start. Please try again shortly.', null, null],
  [/HyperFrames/i, '云端视频渲染未完成，请重试。', 'Cloud video render did not complete. Please retry.', null, null],
  [/HTTP\s*(?:405|408)\b/i, '请求方式异常或超时，请刷新后重试。', 'Request timed out or was rejected. Please refresh and retry.', null, null],
  [/HTTP\s*(?:500|502|503)|\b(?:500|502|503)\b|service[_ -]?unavailable|internal(?:_error)?|backend[_ -]?error|overloaded|bad gateway|不可用|未在线|暂时不可用|Hydrogen\s*请求未成功|AI\s*创意发散请求未成功/i, '云端生成服务暂时异常，请稍后重试。', 'Generation service is temporarily unavailable. Please try again shortly.', '原通道暂不可用', 'Primary engine temporarily unavailable'],
  [/未受理请求|HTTP\s*400|\b400\b|invalid[_ -]?argument|invalid[_ -]?request|bad request/i, '请求未被受理，请调整画面描述后重试。', 'Request was not accepted. Please adjust your prompt and retry.', '原通道未受理该请求', 'Request not accepted by primary engine'],
  [/^(?:Flow\s*)?(?:视频|图片)?(?:渲染|生成)?失败|未能生成这个镜头|未能生成视频|渲染出错|云端精包装未完成|配音合成失败|字幕对齐失败|源素材拉取失败/i, '本次生成未完成，请重试。', 'Generation could not be completed. Please retry.', '原通道生成未完成', 'Primary engine could not finish'],
];

function matchSimpleRules(s, rules) {
  for (const r of rules) {
    const m = r[0].exec(s);
    if (!m) continue;
    return typeof r[1] === 'function' ? r[1](m) : L(r[1], r[2]);
  }
  return '';
}

function classifySafetyBlock(raw) {
  const s = String(raw || '');
  if (!s) return '';
  if (/content[_ -]?blocked|sensitive\s+words|input\s+blocked|prompt.*violat|创意触发了模型安全策略|模型安全策略限制|敏感词|违禁词/i.test(s)) return 'prompt';
  if (/safety|prohibited|content[_ -]?policy|moderation|policy\s*violation|violated.*policy|filtered\s+out|blocked\s+by|unsafe|harmful|nsfw|recitation|responsible\s+ai|拒绝了这段内容|安全策略|安全审核|安全拦截|内容安全/i.test(s)) return 'output';
  return '';
}

function cleanUserStatus(raw, opts = {}) {
  let s = String(raw || '').trim();
  if (!s) return '';

  const parts = s.split(/[；;]+/).map(p => p.trim()).filter(Boolean);
  if (parts.length > 1) {
    const filtered = parts.filter(p => !/回退未配置/.test(p));
    if (filtered.length) s = filtered.join('；');
  }
  if (opts.forNote && /^[^；;]*回退未配置（[^）]*）$/.test(s)) return '';

  let suffixZh = '';
  let suffixEn = '';
  const gpuFb = /[，,]\s*已自动回退\s*H3\s*GPU\s*$/i;
  const apiFb = /[，,]\s*已自动切换\s*Gemini\s*视频\s*API\s*$/i;
  const modelFb = /[，,]\s*已自动改用\s*([^（(]+)(?:（[^）]*）)?\s*$/i;
  const resubmitSuffix = /[；;，,]\s*请重新提交[。.]?\s*$/;

  if (gpuFb.test(s)) {
    suffixZh = '，已自动切换至 H3 GPU 生成';
    suffixEn = ', automatically switched to H3 GPU';
    s = s.replace(gpuFb, '').trim();
  } else if (apiFb.test(s)) {
    suffixZh = '，已自动切换至备用视频通道';
    suffixEn = ', automatically switched to backup video engine';
    s = s.replace(apiFb, '').trim();
  } else if (modelFb.test(s)) {
    const mName = displayModelName(modelFb.exec(s)?.[1] || '');
    suffixZh = mName ? `，已自动切换至 ${mName} 生成` : '，已自动切换至备用引擎生成';
    suffixEn = mName ? `, automatically switched to ${mName}` : ', automatically switched to backup engine';
    s = s.replace(modelFb, '').trim();
  }
  const hadResubmit = resubmitSuffix.test(s);
  if (hadResubmit) s = s.replace(resubmitSuffix, '').trim();

  const withSuffix = (zh, en, zhFallback, enFallback) => {
    if (suffixZh || suffixEn) {
      return L((zhFallback || zh).replace(/[。！？.!?]+$/, '') + suffixZh, (enFallback || en).replace(/[.!?]+$/, '') + suffixEn);
    }
    if (hadResubmit) {
      return L(zh.replace(/[。！？]+$/, '') + '，请重新提交。', en.replace(/[.!?]+$/, '') + '. Please submit again.');
    }
    return L(zh, en);
  };

  const directHit = matchSimpleRules(s, DIRECT_STATUS_RULES);
  if (directHit) return directHit;

  const safetyKind = classifySafetyBlock(s);
  if (safetyKind === 'prompt') {
    return withSuffix(
      '提示词含敏感隐喻或禁用词，被内容安全拦截；点重试将自动反思原因并改写提示词。',
      'Prompt blocked by content safety. Retry will analyze and rewrite it.',
      '提示词未通过安全审核',
      'Prompt blocked by safety policy'
    );
  }
  if (safetyKind === 'output') {
    return withSuffix(
      '画面触发内容安全策略（常见于儿童近景、床铺或敏感场景）；点重试将自动反思并改写提示词。',
      'Output filtered by content safety policy. Retry will analyze and adjust the scene.',
      '画面未通过安全审核',
      'Output blocked by safety policy'
    );
  }
  if (/排回队尾/.test(s)) {
    return withSuffix('当前生成通道繁忙，已自动排回队尾等待重试。', 'Generation engine is busy; automatically requeued for retry.', '当前通道繁忙', 'Generation engine busy');
  }

  const valHit = matchSimpleRules(s, VALIDATION_ERROR_RULES);
  if (valHit) return valHit;

  if (/HTTP\s*429|\b429\b|rate[_ -]?limit|too many requests|resource[_ -]?exhausted|insufficient[_ -]?quota|quota|billing|limit reached|繁忙/i.test(s)) {
    return withSuffix('当前生成服务繁忙或额度受限，请稍后重试。', 'Generation service is busy or rate-limited. Please try again shortly.', '当前通道繁忙或额度受限', 'Generation engine busy or rate-limited');
  }

  const actHit = matchSimpleRules(s, ACTION_ERROR_RULES);
  if (actHit) return actHit;

  const capM = /单镜报价\s*(\d+)\s*积分[，,]\s*超过上限\s*(\d+)/.exec(s);
  if (capM) {
    return withSuffix(
      `单镜预计消耗 ${capM[1]} 积分，超过单次上限（${capM[2]} 积分），未扣费。`,
      `Estimated cost (${capM[1]} credits) exceeds clip limit (${capM[2]} credits); not charged.`,
      `单镜预计消耗 ${capM[1]} 积分超限`,
      `Clip cost (${capM[1]} credits) over limit`
    );
  }

  for (const [re, zh, en, zhFb, enFb] of FALLBACK_ERROR_RULES) {
    if (!re.test(s)) continue;
    return zhFb === null ? L(zh, en) : withSuffix(zh, en, zhFb, enFb);
  }

  const httpCode = /\bHTTP\s*(\d{3})\b/i.exec(s)?.[1] || '';
  const hasTechNoise = /[{}\[\]<>]|status=\w+|Traceback|Exception\b|Error:/i.test(s);
  s = s
    .replace(/\{[\s\S]*\}/g, '')
    .replace(/\[([^\]]+)\]\(https?:\/\/[^)\s]*\)?/gi, '$1')
    .replace(/https?:\/\/\S+/gi, '')
    .replace(/(?:Google\s+)?(?:Vertex\s*AI|Gemini\s*(?:视频\s*)?API|OpenAI(?:\s+API)?|Hydrogen|HyperFrames|Cloud\s*Run|Lyria(?:-\d+)?|Chirp(?:\s*3\s*HD)?|FFmpeg|SQLite|gflow(?:-cli)?)\s*[·•:：]?\s*/gi, '')
    .replace(/\bGPT Image 2\.6 Sunburst\b/gi, 'GPT Image 2.6')
    .replace(/\b(?:Google\s+)?Flow\s*/gi, '')
    .replace(/\b图像\s*API\s*/gi, '')
    .replace(/\bHTTP\s*\d{3}\b/gi, '')
    .replace(/\b(?:TypeError|ReferenceError|SyntaxError|RangeError|RuntimeError|ValueError|KeyError|OSError|URLError|HTTPError|TimeoutError|AbortError)\b:?\s*/gi, '')
    .replace(/[（(]\s*[）)]/g, '')
    .replace(/^[：:，,；;\s]+|[：:，,；;\s]+$/g, '')
    .trim();

  const cjkCount = (s.match(/[\u4e00-\u9fff]/g) || []).length;
  const engWords = (s.match(/\b[A-Za-z]{3,}\b/g) || []).length;
  const hasEngPhrase = /\b[A-Za-z]{3,}\s+[A-Za-z]{3,}\b/.test(s);
  if (lang !== 'en') {
    if (!s || hasTechNoise || hasEngPhrase || (engWords >= 3 && cjkCount < 4) || (engWords >= 2 && cjkCount === 0)) {
      if (opts.active) return '';
      return withSuffix(
        '服务暂时异常，请稍后重试。',
        httpCode ? `Service error (${httpCode}). Please retry.` : 'Request failed. Please retry.',
        '原通道暂未受理',
        httpCode ? `Primary engine error (${httpCode})` : 'Primary engine unavailable'
      );
    }
    return suffixZh ? s.replace(/[。！？]+$/, '') + suffixZh : s;
  }
  if (!s || hasTechNoise || cjkCount > 0) {
    if (opts.active) return '';
    return withSuffix(
      '服务暂时异常，请稍后重试。',
      'Service is temporarily unavailable. Please try again.',
      '原通道暂未受理',
      'Primary engine unavailable'
    );
  }
  return suffixEn ? s.replace(/[.!?]+$/, '') + suffixEn : s;
}

function fmtCountdown(untilSec) {
  const nowSec = Math.floor(Date.now() / 1000) + (typeof serverClockOffset === 'number' ? serverClockOffset : 0);
  const rem = Math.max(0, Math.round(Number(untilSec || 0) - nowSec));
  if (!rem) return '';
  if (rem < 60) return L(`${rem} 秒`, `${rem}s`);
  const m = Math.floor(rem / 60);
  const s = rem % 60;
  if (m < 60) return s ? L(`${m} 分 ${s} 秒`, `${m}m ${s}s`) : L(`${m} 分钟`, `${m}m`);
  const h = Math.floor(m / 60);
  const rm = m % 60;
  return rm ? L(`${h} 小时 ${rm} 分`, `${h}h ${rm}m`) : L(`${h} 小时`, `${h}h`);
}

function formatActiveStage(j) {
  if (!j) return '';
  const tel = j.telemetry;
  if (!tel || !tel.stage_code) return '';
  const isImg = j.kind === 'image' || j.precision === 'image-bf16';
  const code = tel.stage_code;
  const pipe = tel.pipeline || '';
  if (code === 'planning') {
    if (pipe === 'refine') return L('AI 正在策划精修方案…', 'Planning refinement…');
    const n = j.shots?.length || 0;
    if (isImg) return L('正在扩写构图、光线与画面细节…', 'Expanding composition, lighting, and details…');
    return n
      ? L(`正在编排分镜（已写出 ${n} 段）…`, `Planning storyboard (${n} shots drafted)…`)
      : L('已收到创意，导演正在编排分镜…', 'Brief received, directing storyboard…');
  }
  if (code === 'cooling') {
    const cd = fmtCountdown(tel.cooling_until);
    return cd
      ? L(`通道冷却排队中（预计剩余 ${cd}）`, `Channel cooling down (~${cd} left)`)
      : L('通道冷却排队中…', 'Channel cooling down…');
  }
  if (code === 'gpu_wake') {
    const pos = j.queue_position ? L(`第 ${j.queue_position} 位 · `, `#${j.queue_position} · `) : '';
    return pos + (pipe === 'refine'
      ? L('正在唤醒云端精修 GPU…', 'Waking cloud refinement GPU…')
      : L('正在唤醒云端 GPU 并加载模型…', 'Waking cloud GPU & loading weights…'));
  }
  if (code === 'queued' && j.queue_position && j.queue_lanes != null) {
    const n = Math.max(0, j.queue_position - 1);
    const m = Math.ceil(Number(j.queue_wait_sec) / 60);
    if (!j.queue_lanes) return L('工位正在恢复，已保留排队位置', 'Reconnecting. Your place is saved.');
    return L(`前面 ${n} 单 · ${m ? '约 ' + m + ' 分钟后开始' : '工位即将接单'}`,
      `${n} ahead · ${m ? 'about ' + m + ' min to start' : 'starting soon'}`);
  }
  if (code === 'queued') {
    const pos = j.queue_position ? L(`第 ${j.queue_position} 位 · `, `#${j.queue_position} in queue · `) : '';
    return pos + (pipe === 'refine' ? L('精修排队中…', 'Queued for refinement…') : L('排队生成中…', 'Queued for rendering…'));
  }
  if (code === 'rendering') {
    if (j.browser_handoff && String(j.message || '').includes('只查原作品')) {
      return L('正在核对原作品，不会重复生成', 'Verifying original result without resubmitting');
    }
    if (j.recovering) return L('任务回报中断，正在检查并自动恢复…', 'Heartbeat paused, checking and recovering…');
    if (pipe === 'refine') return L('正在进行无损画质精修…', 'Refining & upscaling media…');
    if (tel.shot_cur && tel.shot_total && !isImg) {
      return L(`第 ${tel.shot_cur}/${tel.shot_total} 镜渲染中…`, `Rendering shot ${tel.shot_cur}/${tel.shot_total}…`);
    }
    return isImg ? L('正在生成图片…', 'Rendering image…') : L('正在渲染视频…', 'Rendering video…');
  }
  if (code === 'stitching') return L('正在合成成片与音画…', 'Compositing final video & audio…');
  if (code === 'saving') return isImg ? L('图片已生成，正在保存…', 'Image rendered, saving…') : L('作品已生成，正在回传同步…', 'Rendered, uploading media…');
  return '';
}

function formatUserError(err, fbZh = '操作未完成，请重试。', fbEn = 'Action failed. Please try again.') {
  const raw = typeof err === 'string' ? err : (err?.message || err?.name || '');
  return cleanUserStatus(raw) || L(fbZh, fbEn);
}

let lastWorkerState = null;
let activeTelPop = null;

function closeTelemetryPopover() {
  if (!activeTelPop) return;
  const { el, cleanup } = activeTelPop;
  activeTelPop = null;
  if (typeof cleanup === 'function') cleanup();
  if (el && el.parentNode) el.remove();
}

function toggleTelemetryPopover(anchor) {
  if (!anchor) return;
  if (activeTelPop) {
    closeTelemetryPopover();
    return;
  }
  const w = lastWorkerState || {};
  const pop = tx('div', '', 'fmPopoverMenu fmTelPop');
  pop.setAttribute('role', 'dialog');
  pop.setAttribute('aria-label', L('实时通道状态', 'Live Pipeline Telemetry'));
  const head = tx('div', '', 'fmTelHead');
  head.append(tx('strong', L('实时通道状态', 'Pipeline Status')));
  const coolCd = flowInfo?.cooling_until ? fmtCountdown(flowInfo.cooling_until) : '';
  const onlineAccts = Array.isArray(flowInfo?.accounts) ? flowInfo.accounts.filter(a => a && a.online) : [];
  const rows = [];
  if (coolCd) {
    rows.push([L('Flow 通道', 'Flow Engine'), L(`冷却中 · 约 ${coolCd}`, `Cooling · ~${coolCd}`), 'warn']);
  } else if (flowInfo?.online) {
    const cr = Number.isFinite(flowInfo?.credits) ? ` · ${flowInfo.credits.toLocaleString('en-US')} cr` : '';
    rows.push([L('Flow 通道', 'Flow Engine'), L(`在线${onlineAccts.length > 1 ? ' ×' + onlineAccts.length : ''}${cr}`, `Online${onlineAccts.length > 1 ? ' ×' + onlineAccts.length : ''}${cr}`), 'ok']);
  } else {
    rows.push([L('Flow 通道', 'Flow Engine'), flowInfo?.video_api ? L('备用 API 在线', 'Backup API Ready') : L('离线', 'Offline'), flowInfo?.video_api ? 'ok' : 'muted']);
  }
  const gpuN = Number(w.online_count) || 0;
  const gpuLoad = Number(w.loading_count) || 0;
  const gpuReq = Number(w.requesting_count) || 0;
  const gpuTxt = gpuN > 0
    ? L(`在线 ${gpuN} 卡 · 渲染 ${Number(w.running_jobs) || 0} / 排队 ${Number(w.queued_jobs) || 0}`, `${gpuN} online · ${Number(w.running_jobs) || 0} run / ${Number(w.queued_jobs) || 0} queue`)
    : (gpuLoad > 0 ? L('模型加载中', 'Loading weights') : gpuReq > 0 ? L('正在启动实例', 'Starting GPU') : L('按需唤醒', 'On-demand'));
  rows.push(['H3 GPU', gpuTxt, gpuN > 0 ? 'ok' : (gpuLoad || gpuReq ? 'warn' : 'muted')]);
  const activeLocal = (typeof jobs !== 'undefined' && Array.isArray(jobs))
    ? jobs.filter(x => x && ['planning', 'queued', 'running'].includes(x.state)).length : 0;
  rows.push([L('活跃任务', 'Active Jobs'), activeLocal ? L(`${activeLocal} 个进行中`, `${activeLocal} running`) : L('空闲', 'Idle'), activeLocal ? 'ok' : 'muted']);
  const pkgOn = Boolean(window.FeimuStore?.get('packagerEnabled'));
  if (pkgOn) rows.push([L('云端精包装', 'Cloud Packager'), L('已启用', 'Enabled'), 'ok']);

  pop.append(head);
  for (const [k, v, tone] of rows) {
    const row = tx('div', '', 'fmTelRow');
    row.append(tx('span', k, 'fmTelKey'), tx('b', v, 'fmTelVal is-' + tone));
    pop.append(row);
  }
  document.body.append(pop);
  const r = anchor.getBoundingClientRect();
  const pw = Math.max(230, pop.offsetWidth || 240);
  pop.style.left = Math.max(12, Math.min(window.innerWidth - pw - 12, r.right - pw)) + 'px';
  pop.style.top = (r.bottom + 8) + 'px';

  const onClick = e => {
    if (pop.contains(e.target) || anchor.contains(e.target)) return;
    closeTelemetryPopover();
  };
  const onKey = e => { if (e.key === 'Escape') closeTelemetryPopover(); };
  setTimeout(() => {
    document.addEventListener('click', onClick, true);
    document.addEventListener('keydown', onKey, true);
  }, 0);
  activeTelPop = {
    el: pop,
    cleanup: () => {
      document.removeEventListener('click', onClick, true);
      document.removeEventListener('keydown', onKey, true);
    }
  };
}

function paintWorkerStatus(w) {
  lastWorkerState = w;
  const n = Number(w?.online_count) || 0;
  const loading = Number(w?.loading_count) || 0;
  const requesting = Number(w?.requesting_count) || 0;
  const limit = Boolean(w?.runtime_limit);
  const on = Boolean(w?.online || n > 0);
  const coolCd = flowInfo?.cooling_until ? fmtCountdown(flowInfo.cooling_until) : '';
  const flowOn = Boolean((flowInfo?.online && !coolCd) || flowInfo?.video_api || flowInfo?.image_gemini || flowInfo?.image_openai);

  const credits = Number.isFinite(flowInfo?.credits) ? flowInfo.credits : null;
  const fmtCredits = credits !== null ? credits.toLocaleString('en-US') : '';
  const onlineAccts = Array.isArray(flowInfo?.accounts) ? flowInfo.accounts.filter(a => a && a.online) : [];
  const flowLabel = onlineAccts.length > 1 ? `Flow ×${onlineAccts.length}` : 'Flow';
  const gpuPill = $('gpu')?.parentElement;
  if (gpuPill) {
    const acctDetail = onlineAccts.length > 1
      ? ' [' + onlineAccts.map(a => `${a.name}: ${Number.isFinite(a.credits) ? a.credits.toLocaleString('en-US') : '?'}`).join(' / ') + ']'
      : '';
    gpuPill.title = coolCd
      ? L(`Flow 通道冷却中（剩余 ${coolCd}），点击查看通道详情`, `Flow cooling down (${coolCd} left), click for telemetry`)
      : credits !== null
        ? L(
            `Google ${flowLabel} 剩余 ${fmtCredits} Credits${acctDetail}（点击查看实时通道状态）`,
            `Google ${flowLabel}: ${fmtCredits} Credits left${acctDetail} (click for live telemetry)`
          )
        : L('点击查看实时通道状态', 'Click for live pipeline status');
    if (!gpuPill.dataset.telBound) {
      gpuPill.dataset.telBound = '1';
      gpuPill.style.cursor = 'pointer';
      gpuPill.tabIndex = 0;
      gpuPill.setAttribute('role', 'button');
      gpuPill.addEventListener('click', e => { e.stopPropagation(); toggleTelemetryPopover(gpuPill); });
      gpuPill.addEventListener('keydown', e => {
        if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); toggleTelemetryPopover(gpuPill); }
      });
    }
  }

  $('gpuDot').dataset.online = coolCd ? 'cool' : ((on || flowOn) ? '1' : '0');
  if (coolCd) {
    const shortCd = fmtCountdown(flowInfo.cooling_until).replace(/\s*\d+\s*秒$/, '').replace(/\s*\d+s$/, '') || coolCd;
    $('gpu').textContent = L(`冷却 ${shortCd}`, `Cool ${shortCd}`);
  } else if (on || flowOn) {
    $('gpu').textContent = '';
  } else if (loading > 0) {
    $('gpu').textContent = L('准备中', 'Warming');
  } else if (requesting > 0) {
    $('gpu').textContent = L('启动中', 'Starting');
  } else if (limit) {
    $('gpu').textContent = L('排队中', 'Queued');
  } else {
    $('gpu').textContent = L('待唤醒', 'Standby');
  }

  const tag = $('workerSeen');
  if (tag) {
    tag.dataset.online = (on || flowOn) ? '1' : '0';
    tag.textContent = (on || flowOn) && !coolCd ? '' : $('gpu').textContent;
  }
}

let floatToastTimer = null;

function setTimedElText(el, text, autoHideMs, getTimer, setTimer) {
  if (!el) return;
  clearTimeout(getTimer());
  el.textContent = text || '';
  if (text && autoHideMs > 0) {
    setTimer(setTimeout(() => {
      if (el.textContent === text) el.textContent = '';
    }, autoHideMs));
  }
}

function showFloatToast(text, ms = 3600) {
  let el = $('floatToast');
  if (!text) {
    if (el) el.hidden = true;
    return;
  }
  if (!el) {
    el = tx('div', '', 'floatToast');
    el.id = 'floatToast';
    el.setAttribute('role', 'status');
    el.setAttribute('aria-live', 'polite');
    document.body.append(el);
  }
  el.textContent = text;
  el.hidden = false;
  clearTimeout(floatToastTimer);
  floatToastTimer = setTimeout(() => { if (el) el.hidden = true; }, ms);
}

function showFormMsg(text, autoHideMs = 0) {
  const el = $('workMsg');
  setTimedElText(el, text, autoHideMs, () => msgTimer, t => { msgTimer = t; });
  if (text) {
    const rect = el.getBoundingClientRect();
    if (rect.bottom < 0 || rect.top > window.innerHeight) {
      showFloatToast(text, autoHideMs > 0 ? autoHideMs : 3800);
    }
  } else {
    showFloatToast('');
  }
}

function showJobsMsg(text, autoHideMs = 4500) {
  setTimedElText($('jobsMsg'), text, autoHideMs, () => jobsMsgTimer, t => { jobsMsgTimer = t; });
}
