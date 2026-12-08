"""Owner-gated OpenAI voice & audio utilities (Realtime WebRTC client secrets, TTS, speaker-diarized transcription).
All calls reuse imgapi.openai_keys() (automatic monthly reset-day rotation + 401/403/429 failover)."""
from datetime import datetime, timedelta, timezone
import json
import mimetypes
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

import http_pool
import imgapi

TTS_MODEL = os.environ.get('H3_OPENAI_TTS_MODEL', 'gpt-4o-mini-tts')
DIARIZE_MODEL = os.environ.get('H3_OPENAI_DIARIZE_MODEL', 'gpt-4o-transcribe-diarize')
TRANSCRIBE_FALLBACK_MODEL = os.environ.get('H3_OPENAI_TRANSCRIBE_FALLBACK', 'gpt-transcribe')
REALTIME_MODEL = os.environ.get('H3_OPENAI_REALTIME_MODEL', 'gpt-realtime-2.1')
REALTIME_TRANSCRIBE_MODEL = os.environ.get('H3_OPENAI_REALTIME_TRANSCRIBE_MODEL', 'gpt-transcribe')
REALTIME_TRANSLATE_MODEL = os.environ.get('H3_OPENAI_REALTIME_TRANSLATE_MODEL', 'gpt-realtime-translate')
INTERVIEW_BRAIN_MODEL = os.environ.get('H3_OPENAI_INTERVIEW_MODEL', 'gpt-6.2-astra')
INTERVIEW_BRAIN_FALLBACK = os.environ.get('H3_OPENAI_INTERVIEW_FALLBACK', 'gpt-5.6-terra')

TTS_VOICES = ('nova', 'alloy', 'ash', 'ballad', 'coral', 'echo', 'fable', 'onyx', 'sage', 'shimmer', 'verse', 'marin', 'cedar')
REALTIME_VOICES = ('marin', 'cedar', 'alloy', 'ash', 'ballad', 'coral', 'echo', 'sage', 'shimmer', 'verse')
TTS_STYLES = {
    'commercial': '请用专业商业广告旁白风格朗读，中文普通话自然有质感，节奏利落，重音清晰有记忆点，不要生硬播音腔。',
    'cinematic': '请用克制、低沉、有电影感与画面呼吸感的叙事旁白朗读，停顿自然，情绪内敛高级。',
    'casual': '请用自然、松弛、像朋友面对面聊天的标准中文普通话口语朗读，不要有外国口音。',
    'english': 'Speak in natural, polished commercial voiceover English with warm studio presence and crisp pacing.',
    'interviewer_zh': '请用标准、自然、干练的中国大陆普通话朗读，北京/上海一线互联网高管日常面试口语，严禁台湾腔和播音腔，停顿自然。',
    'interviewer_en': 'Speak as a sharp, senior global tech hiring manager in crisp, natural conversational English.',
}
MAX_AUDIO_BYTES = 15 * 1024 * 1024


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


OPENER = http_pool.PooledOpener()


def _friendly_error(exc, prefix):
    print(f'[openai_tools] {prefix}: {type(exc).__name__}: {str(exc)[:240]}', flush=True)
    code = getattr(exc, 'code', None)
    s = str(exc or '')
    if code in (401, 403) or re.search(r'\b(?:401|403)\b|unauthoriz|forbidden|invalid_api_key', s, re.I):
        return f'{prefix}：云端通道鉴权异常，请稍后重试'
    if code == 429 or re.search(r'\b429\b|quota|billing|rate|insufficient', s, re.I):
        return f'{prefix}：当前服务繁忙或额度受限，请稍后再试'
    if code == 413 or re.search(r'\b413\b|too large|exceed', s, re.I):
        return f'{prefix}：上传文件体积超出限制，请压缩后重试'
    if code == 504 or re.search(r'\b504\b|timeout|timed?\s*out', s, re.I):
        return f'{prefix}：服务响应超时，请稍后重试'
    if code == 400 or re.search(r'\b400\b|invalid', s, re.I):
        return f'{prefix}：请求内容暂未被受理，请调整后重试'
    return f'{prefix}，请稍后重试'


def _request_raw(url, data, ctype='application/json', timeout=60):
    keys = imgapi.openai_keys()
    if not keys:
        raise imgapi.Unavailable('语音服务暂未启用，请稍后再试')
    notes = []
    for n, (label, key) in enumerate(keys):
        req = urllib.request.Request(
            url,
            data=data,
            method='POST',
            headers={'Authorization': f'Bearer {key}', 'Content-Type': ctype},
        )
        try:
            with OPENER.open(req, timeout=timeout) as r:
                return r.read(), dict(r.headers.items()), label
        except urllib.error.HTTPError as e:
            body = ''
            try:
                body = e.read(1024).decode('utf-8', 'ignore')
            except OSError:
                pass
            clean = imgapi.scrub(body)
            notes.append(f'{label} HTTP {e.code}')
            can_failover = (
                n + 1 < len(keys)
                and (e.code in (401, 403, 429) or bool(re.search(r'quota|billing|insufficient', clean, re.I)))
            )
            if can_failover:
                continue
            raise imgapi.Failed(
                f'HTTP {e.code}' + (f' {clean[:160]}' if clean else ''),
                code=e.code,
                retryable=e.code in (429, 500, 502, 503, 504),
            )
        except (TimeoutError, urllib.error.URLError) as e:
            notes.append(f'{label} {type(e).__name__}')
            if n + 1 < len(keys):
                continue
            raise imgapi.Failed(imgapi.scrub(str(e))[:160], code=504, retryable=True)
    raise imgapi.Failed('；'.join(notes) or 'OpenAI 请求失败')


def tts(text, style='commercial', voice='nova', speed=None):
    clean = str(text or '').strip()[:1500]
    if not clean:
        raise ValueError('请输入需要合成的旁白文字')
    v = voice if voice in TTS_VOICES else 'nova'
    st = style if style in TTS_STYLES else 'commercial'
    payload = {
        'model': TTS_MODEL,
        'voice': v,
        'input': clean,
        'response_format': 'mp3',
        'instructions': TTS_STYLES[st],
    }
    if speed is not None:
        try:
            payload['speed'] = round(max(0.85, min(1.35, float(speed))), 2)
        except (TypeError, ValueError):
            pass
    raw, _, label = _request_raw(
        imgapi.OPENAI_BASE + '/audio/speech',
        json.dumps(payload, ensure_ascii=False).encode('utf-8'),
        timeout=45,
    )
    return raw, {'provider': 'openai', 'model': TTS_MODEL, 'key_label': label, 'chars': len(clean)}


def _build_transcribe_multipart(audio_bytes, filename, model_name, diarize, language='', prompt=''):
    boundary = f'----H3Audio{uuid.uuid4().hex}'
    safe_name = re.sub(r'[^A-Za-z0-9._-]+', '_', os.path.basename(filename or 'audio.mp3'))[:80] or 'audio.mp3'
    ext = os.path.splitext(safe_name)[1].lower()
    mime = {'.m4a': 'audio/mp4', '.mp4': 'audio/mp4', '.webm': 'audio/webm', '.ogg': 'audio/ogg', '.wav': 'audio/wav'}.get(ext) or mimetypes.guess_type(safe_name)[0] or 'audio/mpeg'
    fields = [('model', model_name)]
    if diarize:
        fields.extend([('response_format', 'diarized_json'), ('chunking_strategy', 'auto')])
    else:
        fields.append(('response_format', 'json'))
    lang_clean = str(language or '').strip().lower()
    if lang_clean in ('zh', 'en'):
        fields.append(('language', lang_clean))
    pr_clean = str(prompt or '').strip()[:400]
    if pr_clean and not diarize:
        fields.append(('prompt', pr_clean))
    parts = [
        f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode('utf-8')
        for k, v in fields
    ]
    parts.append(
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{safe_name}"\r\nContent-Type: {mime}\r\n\r\n'.encode('utf-8')
        + audio_bytes
        + b'\r\n'
    )
    parts.append(f'--{boundary}--\r\n'.encode('utf-8'))
    return b''.join(parts), f'multipart/form-data; boundary={boundary}'


def _format_diarized_segments(segments):
    lines = []
    speaker_map = {}
    letters = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ'
    for seg in segments or []:
        if not isinstance(seg, dict):
            continue
        txt = str(seg.get('text') or '').strip()
        if not txt:
            continue
        raw_spk = str(seg.get('speaker') or 'A').strip()
        if raw_spk not in speaker_map:
            idx = len(speaker_map)
            speaker_map[raw_spk] = letters[idx] if idx < len(letters) else str(idx + 1)
        spk = speaker_map[raw_spk]
        if lines and lines[-1][0] == spk:
            lines[-1] = (spk, lines[-1][1] + ' ' + txt)
        else:
            lines.append((spk, txt))
    return '\n'.join(f'[发言人 {spk}] {txt}' for spk, txt in lines), len(speaker_map)


def transcribe(audio_bytes, filename='audio.mp3', diarize=True, language='', prompt=''):
    if not audio_bytes:
        raise ValueError('音频文件为空')
    if len(audio_bytes) > MAX_AUDIO_BYTES:
        raise ValueError('音频大小不能超过 15MB')
    attempts = [(DIARIZE_MODEL, True), (TRANSCRIBE_FALLBACK_MODEL, False)] if diarize else [(TRANSCRIBE_FALLBACK_MODEL, False)]
    last_err = None
    for model_name, use_diarize in attempts:
        body, ctype = _build_transcribe_multipart(audio_bytes, filename, model_name, use_diarize, language=language, prompt=prompt)
        try:
            raw, _, label = _request_raw(imgapi.OPENAI_BASE + '/audio/transcriptions', body, ctype=ctype, timeout=120)
            obj = json.loads(raw.decode('utf-8', 'ignore'))
            text = str(obj.get('text') or '').strip()
            segments = obj.get('segments') if isinstance(obj.get('segments'), list) else []
            diarized_text, speaker_count = _format_diarized_segments(segments) if use_diarize and segments else (text, 0)
            if not diarized_text:
                diarized_text = text
            return {
                'ok': True,
                'model': model_name,
                'diarized': bool(use_diarize and speaker_count > 0),
                'speakers': speaker_count,
                'duration': obj.get('duration'),
                'text': text,
                'diarized_text': diarized_text,
                'usage': {
                    'provider': 'openai',
                    'model': model_name,
                    'key_label': label,
                    'input_tokens': int((obj.get('usage') or {}).get('input_tokens') or 0),
                    'output_tokens': int((obj.get('usage') or {}).get('output_tokens') or 0),
                },
            }
        except Exception as e:
            last_err = e
            continue
    raise last_err or imgapi.Failed('音频转写失败')


def realtime_client_secret(mode='interview', voice='marin', context='', direction='en2zh', instructions='', audio_mode='speaker', speed=1.12, lang='', transcribe_prompt='', reasoning_effort='low'):
    """Mint a short-lived ephemeral Realtime client secret (browser never sees real OpenAI keys)."""
    m = mode if mode in ('interview', 'assistant', 'translate') else 'interview'
    v = voice if voice in REALTIME_VOICES else 'marin'
    ctx = str(context or '').strip()[:5000]
    custom_ins = str(instructions or '').strip()[:6000]
    am = audio_mode if audio_mode in ('speaker', 'headset') else 'speaker'
    try:
        spd = round(max(0.9, min(1.3, float(speed or 1.12))), 2)
    except (TypeError, ValueError):
        spd = 1.12
    tr_lang = str(lang or '').strip().lower()
    tr_prompt = str(transcribe_prompt or '').strip()[:400]
    eff = str(reasoning_effort or 'low').strip().lower()
    if eff not in ('minimal', 'low', 'medium'):
        eff = 'low'
    transcription = {'model': REALTIME_TRANSCRIBE_MODEL}
    if tr_lang in ('zh', 'en'):
        transcription['language'] = tr_lang
    if tr_prompt:
        transcription['prompt'] = tr_prompt

    if m == 'translate':
        model_name = REALTIME_TRANSLATE_MODEL
        dir_text = {
            'en2zh': 'You are a real-time simultaneous interpreter. Translate incoming English speech cleanly and naturally into Simplified Chinese immediately without extra commentary.',
            'zh2en': 'You are a real-time simultaneous interpreter. Translate incoming Chinese speech cleanly and naturally into natural business English immediately without extra commentary.',
            'auto': 'You are a real-time bilingual simultaneous interpreter between Chinese and English. Translate English into Simplified Chinese and Chinese into natural English immediately without extra commentary.',
        }.get(direction, 'Translate incoming speech naturally between English and Simplified Chinese.')
        final_ins = custom_ins or (dir_text + (f'\nDomain context / glossary:\n{ctx}' if ctx else ''))
    elif m == 'interview':
        model_name = REALTIME_MODEL
        final_ins = custom_ins or (
            '你是一位资深一线互联网/AI 团队的真实面试官，正在进行低延迟实时语音模拟面试。'
            '规则：1）一次只问一个聚焦且有追问深度的问题，口语简洁自然，每次回复控制在 20–40 秒内；'
            '2）根据候选人的回答动态追问真实业务细节、指标取舍和失败复盘；'
            '3）如果用户说「暂停复盘」或「给反馈」，立即切回教练模式给出简明评分与 2 条改进建议；'
            '4）默认跟用户使用的语言一致（中文或英文）。'
            + (f'\n本次面试岗位与背景：\n{ctx}' if ctx else '')
        )
    else:
        model_name = REALTIME_MODEL
        final_ins = custom_ins or (
            '你是一个干练、自然的实时中文语音助手，擅长头脑风暴、结构化整理和即问即答。'
            '用自然口语回复，精炼直接，每次回答控制在 25 秒内，随时欢迎用户打断。'
            + (f'\n补充背景：\n{ctx}' if ctx else '')
        )

    if am == 'headset':
        noise_red = {'type': 'near_field'}
        turn_det = {
            'type': 'semantic_vad',
            'eagerness': 'high',
            'create_response': True,
            'interrupt_response': True,
        }
    else:
        # Phone speaker / noisy room: far-field noise suppression + strict VAD threshold + no accidental mid-sentence interrupts.
        noise_red = {'type': 'far_field'}
        turn_det = {
            'type': 'server_vad',
            'threshold': 0.78,
            'prefix_padding_ms': 300,
            'silence_duration_ms': 800,
            'create_response': True,
            'interrupt_response': False,
        }

    session_cfg = {
        'type': 'realtime',
        'model': model_name,
        'instructions': final_ins,
        'audio': {
            'input': {
                'noise_reduction': noise_red,
                'transcription': transcription,
                'turn_detection': turn_det,
            },
            'output': {'voice': v, 'speed': spd},
        },
    }
    if m != 'translate':
        session_cfg['reasoning'] = {'effort': eff}
    raw, _, label = _request_raw(
        imgapi.OPENAI_BASE + '/realtime/client_secrets',
        json.dumps({'session': session_cfg}, ensure_ascii=False).encode('utf-8'),
        timeout=20,
    )
    obj = json.loads(raw.decode('utf-8', 'ignore'))
    val = obj.get('value') or ((obj.get('client_secret') or {}).get('value') if isinstance(obj.get('client_secret'), dict) else '')
    if not val:
        raise imgapi.Failed('未返回 Realtime 临时令牌')
    return {
        'ok': True,
        'client_secret': val,
        'expires_at': obj.get('expires_at'),
        'model': model_name,
        'mode': m,
        'voice': v,
        'key_label': label,
    }



def interview_turn(instructions='', messages=None, critique=False, brain=''):
    """High-reasoning text turn for walkie-talkie mock interview (gpt-6.2-astra -> gpt-5.6-terra fallback)."""
    sys_ins = str(instructions or '').strip()[:8000]
    if not sys_ins:
        sys_ins = '你是一位资深一线互联网 L4 面试官，只用标准中国大陆普通话、干练口语回复，一次只问一个尖锐问题。'
    chat_msgs = [{'role': 'system', 'content': sys_ins}]
    for item in (messages or [])[-24:]:
        if not isinstance(item, dict):
            continue
        role = item.get('role')
        txt = str(item.get('content') or '').strip()[:3000]
        if role in ('user', 'assistant') and txt:
            chat_msgs.append({'role': role, 'content': txt})
    if critique:
        chat_msgs.append({
            'role': 'user',
            'content': '请先暂停追问，切换为 L4 面试教练，用简洁口语给我刚才的回答打分（1-10），指出 1-2 个最致命的扣分点或数字/红线隐患，并直接示范一段 30 秒内更强的 L4 改写说法（不要用 Markdown 符号或星号，方便直接朗读）。',
        })
    elif len(chat_msgs) == 1:
        chat_msgs.append({
            'role': 'user',
            'content': '请用标准中国大陆普通话直接开始这场模拟面试，一句简短问好后抛出第一个核心问题（纯口语，不要用 Markdown 符号，控制在 80 字以内）。',
        })
    primary = str(brain or '').strip()
    if primary not in (INTERVIEW_BRAIN_MODEL, INTERVIEW_BRAIN_FALLBACK, 'gpt-6.2-sol', 'gpt-5.4'):
        primary = INTERVIEW_BRAIN_MODEL
    models = [primary] + ([INTERVIEW_BRAIN_FALLBACK] if primary != INTERVIEW_BRAIN_FALLBACK else [])
    last_err = None
    for model_name in models:
        payload = {
            'model': model_name,
            'messages': chat_msgs,
            'reasoning_effort': 'low',
            'max_completion_tokens': 1400,
        }
        try:
            raw, _, label = _request_raw(
                imgapi.OPENAI_BASE + '/chat/completions',
                json.dumps(payload, ensure_ascii=False).encode('utf-8'),
                timeout=45,
            )
            obj = json.loads(raw.decode('utf-8', 'ignore'))
            msg = ((obj.get('choices') or [{}])[0].get('message') or {})
            reply = str(msg.get('content') or '').strip()
            if not reply:
                last_err = imgapi.Failed('模型未返回有效回复，请重试')
                continue
            u = obj.get('usage') or {}
            return {
                'ok': True,
                'reply': reply,
                'model': model_name,
                'key_label': label,
                'usage': {
                    'input_tokens': int(u.get('prompt_tokens') or 0),
                    'output_tokens': int(u.get('completion_tokens') or 0),
                },
            }
        except Exception as e:
            last_err = e
            continue
    raise last_err or imgapi.Failed('面试大脑回复失败')

def pool_status(now_dt=None):
    """Masked OpenAI dual-key order & remaining days until reset (never exposes secrets)."""
    dt = now_dt or datetime.now(timezone(timedelta(hours=8)))
    entries = []
    for idx, (label, kn, rn) in enumerate((
        ('primary', 'H3_OPENAI_API_KEY', 'H3_OPENAI_API_KEY_RESET_DAY'),
        ('secondary', 'H3_OPENAI_API_KEY_2', 'H3_OPENAI_API_KEY_2_RESET_DAY'),
    )):
        k = imgapi.secret(kn, imgapi.OPENAI_ENV)
        if not k:
            continue
        raw_rd = imgapi.secret(rn, imgapi.OPENAI_ENV)
        rd = int(raw_rd) if raw_rd.isdigit() else 0
        days = imgapi._days_until_reset(rd, dt) if rd > 0 else 999
        entries.append({
            'idx': idx,
            'label': label,
            'mask': f'{k[:12]}...{k[-4:]}' if len(k) > 16 else '***',
            'reset_day': rd,
            'days_left': days if rd > 0 else None,
        })
    if any(e['reset_day'] > 0 for e in entries):
        entries.sort(key=lambda e: (e['days_left'] if e['days_left'] is not None else 999, e['idx']))
    return {
        'count': len(entries),
        'keys': [{k: v for k, v in e.items() if k != 'idx'} for e in entries],
        'models': {
            'realtime': REALTIME_MODEL,
            'translate': REALTIME_TRANSLATE_MODEL,
            'tts': TTS_MODEL,
            'diarize': DIARIZE_MODEL,
        },
    }


def _extract_uploaded_audio(handler, fail_fn):
    length = int(handler.headers.get('Content-Length') or '0')
    if not 1 <= length <= MAX_AUDIO_BYTES + 262144:
        fail_fn(413, '音频文件过大（最大 15MB）或为空')
    ctype = handler.headers.get('Content-Type') or ''
    raw = handler.rfile.read(length)
    fname = 'audio.mp3'
    diarize = True
    if ctype.lower().startswith('multipart/form-data'):
        m = re.search(r'boundary=([^;\s]+)', ctype, re.I)
        if not m:
            fail_fn(400, '上传格式有误，请重新选择音频文件')
        bnd = ('--' + m.group(1).strip('"')).encode('ascii', 'ignore')
        file_bytes = None
        lang = ''
        prompt = ''
        for part in raw.split(bnd)[1:]:
            if part.startswith(b'--') or b'\r\n\r\n' not in part:
                continue
            head_b, body_b = part.split(b'\r\n\r\n', 1)
            if body_b.endswith(b'\r\n'):
                body_b = body_b[:-2]
            head = head_b.decode('utf-8', 'ignore')
            nm = re.search(r'name="([^"]+)"', head)
            if not nm:
                continue
            field = nm.group(1)
            if field == 'file':
                fm = re.search(r'filename="([^"]+)"', head)
                if fm:
                    fname = fm.group(1)
                file_bytes = body_b
            elif field == 'diarize':
                diarize = body_b.decode('utf-8', 'ignore').strip().lower() not in ('0', 'false', 'no')
            elif field == 'language':
                lang = body_b.decode('utf-8', 'ignore').strip().lower()
            elif field == 'prompt':
                prompt = body_b.decode('utf-8', 'ignore').strip()[:400]
        if not file_bytes:
            fail_fn(400, '未上传音频文件')
        return file_bytes, fname, diarize, lang, prompt
    fname = handler.headers.get('X-Filename') or 'audio.mp3'
    diarize = (handler.headers.get('X-Diarize') or '1').strip().lower() not in ('0', 'false', 'no')
    lang = (handler.headers.get('X-Language') or '').strip().lower()
    return raw, fname, diarize, lang, ''


def handle_transcribe_http(handler, db_fn, fail_fn, throttle_fn, valid_origin_fn, max_uploads, usage_mod):
    if not valid_origin_fn(handler.headers.get('Origin')):
        fail_fn(403, '来源不匹配')
    req_ip = handler.headers.get('X-Real-IP') or handler.client_address[0]
    with db_fn() as c:
        handler.session(c)
    audio_bytes, fname, diarize, lang, prompt = _extract_uploaded_audio(handler, fail_fn)
    t0 = time.monotonic()
    try:
        res = transcribe(audio_bytes, fname, diarize=diarize, language=lang, prompt=prompt)
    except (ValueError, imgapi.Unavailable) as e:
        fail_fn(400 if isinstance(e, ValueError) else 503, str(e))
    except imgapi.Failed as e:
        fail_fn(502, _friendly_error(e, '音频转写失败'))
    u = res.pop('usage', None) or {}
    try:
        with db_fn() as c:
            usage_mod.record(
                c,
                action='transcribe',
                provider='openai',
                model=u.get('model') or DIARIZE_MODEL,
                key_label=u.get('key_label') or 'primary',
                client_ip=req_ip,
                input_tokens=u.get('input_tokens') or 0,
                output_tokens=u.get('output_tokens') or 0,
                elapsed_ms=int((time.monotonic() - t0) * 1000),
            )
    except Exception:
        pass
    return handler.send(200, res)


def handle_json_http(handler, path, d, db_fn, fail_fn, throttle_fn, valid_origin_fn, max_director, usage_mod):
    req_ip = handler.headers.get('X-Real-IP') or handler.client_address[0]
    if path == '/api/tts' and handler.command == 'POST':
        if not valid_origin_fn(handler.headers.get('Origin')):
            fail_fn(403, '来源不匹配')
        with db_fn() as c:
            handler.session(c)
        t0 = time.monotonic()
        try:
            mp3, u = tts(d.get('text', ''), style=d.get('style', 'commercial'), voice=d.get('voice', 'nova'), speed=d.get('speed'))
        except (ValueError, imgapi.Unavailable) as e:
            fail_fn(400 if isinstance(e, ValueError) else 503, str(e))
        except imgapi.Failed as e:
            fail_fn(502, _friendly_error(e, '旁白合成失败'))
        try:
            with db_fn() as c:
                usage_mod.record(
                    c,
                    action='tts',
                    provider='openai',
                    model=u.get('model') or TTS_MODEL,
                    key_label=u.get('key_label') or 'primary',
                    client_ip=req_ip,
                    output_tokens=max(1, int(u.get('chars') or 0)),
                    elapsed_ms=int((time.monotonic() - t0) * 1000),
                )
        except Exception:
            pass
        return handler.send(200, mp3, 'audio/mpeg', {'Cache-Control': 'private, max-age=300'})

    if path == '/api/voice/status' and handler.command == 'GET':
        with db_fn() as c:
            handler.session(c)
        return handler.send(200, {'ok': True, 'pool': pool_status()})

    if path == '/api/realtime/token' and handler.command == 'POST':
        if not valid_origin_fn(handler.headers.get('Origin')):
            fail_fn(403, '来源不匹配')
        with db_fn() as c:
            handler.session(c)
        t0 = time.monotonic()
        try:
            out = realtime_client_secret(
                mode=d.get('mode', 'interview'),
                voice=d.get('voice', 'marin'),
                context=d.get('context', ''),
                direction=d.get('direction', 'en2zh'),
                instructions=d.get('instructions', ''),
                audio_mode=d.get('audio_mode', 'speaker'),
                speed=d.get('speed', 1.12),
                lang=d.get('lang', ''),
                transcribe_prompt=d.get('transcribe_prompt', ''),
                reasoning_effort=d.get('reasoning_effort', 'low'),
            )
        except imgapi.Unavailable as e:
            fail_fn(503, str(e))
        except imgapi.Failed as e:
            fail_fn(502, _friendly_error(e, '实时语音连接初始化失败'))
        try:
            with db_fn() as c:
                usage_mod.record(
                    c,
                    action='realtime',
                    provider='openai',
                    model=out.get('model') or REALTIME_MODEL,
                    key_label=out.get('key_label') or 'primary',
                    client_ip=req_ip,
                    elapsed_ms=int((time.monotonic() - t0) * 1000),
                )
        except Exception:
            pass
        return handler.send(200, out)
    if path == '/api/interview/turn' and handler.command == 'POST':
        if not valid_origin_fn(handler.headers.get('Origin')):
            fail_fn(403, '来源不匹配')
        with db_fn() as c:
            handler.session(c)
        t0 = time.monotonic()
        try:
            out = interview_turn(
                instructions=d.get('instructions', ''),
                messages=d.get('messages') if isinstance(d.get('messages'), list) else [],
                critique=bool(d.get('critique')),
                brain=d.get('brain', ''),
            )
        except imgapi.Unavailable as e:
            fail_fn(503, str(e))
        except imgapi.Failed as e:
            fail_fn(502, _friendly_error(e, '智能回复生成失败'))
        u = out.pop('usage', None) or {}
        try:
            with db_fn() as c:
                usage_mod.record(
                    c,
                    action='interview',
                    provider='openai',
                    model=out.get('model') or INTERVIEW_BRAIN_MODEL,
                    key_label=out.get('key_label') or 'primary',
                    client_ip=req_ip,
                    input_tokens=u.get('input_tokens') or 0,
                    output_tokens=u.get('output_tokens') or 0,
                    elapsed_ms=int((time.monotonic() - t0) * 1000),
                )
        except Exception:
            pass
        return handler.send(200, out)
    if path == '/api/cockpit/notes' and handler.command in ('GET', 'POST'):
        if handler.command == 'POST' and not valid_origin_fn(handler.headers.get('Origin')):
            fail_fn(403, '来源不匹配')
        with db_fn() as c:
            handler.session(c)
            c.execute(
                'CREATE TABLE IF NOT EXISTS cockpit_notes ('
                'k TEXT PRIMARY KEY, data TEXT NOT NULL, updated INTEGER NOT NULL)'
            )
            if handler.command == 'GET':
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(handler.path).query)
                key = str((qs.get('k') or [''])[0]).strip()
                if not re.fullmatch(r'[a-zA-Z0-9_-]{1,64}', key):
                    fail_fn(400, '无效的笔记标识')
                row = c.execute('SELECT data, updated FROM cockpit_notes WHERE k=?', (key,)).fetchone()
                if not row:
                    return handler.send(200, {'ok': True, 'key': key, 'data': None, 'updated': 0})
                try:
                    parsed = json.loads(row['data'])
                except Exception:
                    parsed = None
                return handler.send(200, {'ok': True, 'key': key, 'data': parsed, 'updated': int(row['updated'] or 0)})
            key = str(d.get('key') or '').strip()
            if not re.fullmatch(r'[a-zA-Z0-9_-]{1,64}', key):
                fail_fn(400, '无效的笔记标识')
            raw_json = json.dumps(d.get('data'), ensure_ascii=False)
            if len(raw_json.encode('utf-8')) > 32768:
                fail_fn(400, '保存内容过长（上限 32KB）')
            ts = int(time.time())
            c.execute(
                'INSERT INTO cockpit_notes(k, data, updated) VALUES(?,?,?) '
                'ON CONFLICT(k) DO UPDATE SET data=excluded.data, updated=excluded.updated',
                (key, raw_json, ts),
            )
        return handler.send(200, {'ok': True, 'key': key, 'updated': ts})
    return None
