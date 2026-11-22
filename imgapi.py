"""Image fallbacks behind Flow Nano Banana: Gemini API, then OpenAI. The same prompt and the same reference images go to every
step. Keys come from the environment (or, for Gemini, its env file) only and are scrubbed from every message that leaves here."""
import base64, json, os, re, subprocess, time, urllib.error, urllib.request, uuid
from pathlib import Path

GEMINI_MODEL = 'gemini-nano-banana-2.1'
GEMINI_BASE = os.environ.get('H3_GEMINI_BASE', 'https://generativelanguage.googleapis.com/v1beta')
GEMINI_ENV = os.environ.get('H3_GEMINI_ENV', '/root/.gemini.env')   # systemd also loads it into the unit (EnvironmentFile), the service user cannot open /root
OPENAI_ENV = os.environ.get('H3_OPENAI_ENV', '/root/.openai.env')   # same for H3_OPENAI_API_KEY (root 600)
OPENAI_MODEL = os.environ.get('H3_OPENAI_IMAGE_MODEL', 'gpt-image-2.6-sunburst')   # id from OpenAI's model page; images.generations and images.edits
OPENAI_BASE = os.environ.get('H3_OPENAI_BASE', 'https://api.openai.com/v1')
OPENAI_SIZE = {'1:1': '1024x1024', '4:3': '1536x1024', '3:4': '1024x1536'}
NAMES = {'gemini': 'Gemini API · Nano Banana 2.1', 'openai': 'OpenAI GPT Image 2.6 Sunburst' if OPENAI_MODEL == 'gpt-image-2.6-sunburst' else 'OpenAI ' + OPENAI_MODEL}   # what the job status shows
TIMEOUT = 120

class Unavailable(Exception): pass   # not configured: the step is skipped
class Failed(Exception): pass

def secret(name, path):
    """A key from the environment, else from its env file (systemd loads the same file into the unit). Never logged."""
    if os.environ.get(name, '').strip(): return os.environ[name].strip()
    try:
        for line in Path(path).read_text().splitlines():
            m = re.fullmatch(r'\s*(?:export\s+)?' + name + r'\s*=\s*(.*?)\s*', line)
            if m: return m[1].strip('\'"')
    except OSError: pass
    return ''

def gemini_key(): return secret('GEMINI_API_KEY', GEMINI_ENV)
def openai_key(): return secret('H3_OPENAI_API_KEY', OPENAI_ENV)

def scrub(text):
    for k in (gemini_key(), openai_key()):
        if k: text = str(text).replace(k, '***')
    return str(text)

def mime(p): return 'image/png' if str(p).lower().endswith('.png') else 'image/jpeg'

def post(url, headers, body, ctype='application/json'):
    for attempt in (0, 1):
        try:
            req = urllib.request.Request(url, data=body, headers={'Content-Type': ctype, **headers})
            return json.load(urllib.request.urlopen(req, timeout=TIMEOUT))
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504) and not attempt: time.sleep(3); continue
            try: msg = (json.loads(e.read()).get('error') or {}).get('message') or ''
            except Exception: msg = ''
            raise Failed(scrub(f'HTTP {e.code} {msg}'[:160]))
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
            raise Failed(scrub(f'{type(e).__name__}'))

def gemini(prompt, aspect, refs):
    key = gemini_key()
    if not key: raise Unavailable('未配置 GEMINI_API_KEY')
    parts = [{'text': prompt}] + [{'inline_data': {'mime_type': mime(p), 'data': base64.b64encode(Path(p).read_bytes()).decode()}} for p in refs]
    body = {'contents': [{'parts': parts}], 'generationConfig': {'responseModalities': ['IMAGE'], 'imageConfig': {'aspectRatio': aspect}}}
    d = post(f'{GEMINI_BASE}/models/{GEMINI_MODEL}:generateContent', {'x-goog-api-key': key}, json.dumps(body).encode())
    for cand in d.get('candidates') or []:
        for part in (cand.get('content') or {}).get('parts') or []:
            inline = part.get('inlineData') or part.get('inline_data') or {}
            if inline.get('data'): return base64.b64decode(inline['data'])
    raise Failed('没有返回图片（可能被安全策略拦截）')

def openai(prompt, aspect, refs):
    key = openai_key()
    if not key: raise Unavailable('未配置 H3_OPENAI_API_KEY')
    fields = {'model': OPENAI_MODEL, 'prompt': prompt, 'size': OPENAI_SIZE.get(aspect, '1024x1024'), 'n': '1'}
    auth = {'Authorization': 'Bearer ' + key}
    if refs:   # image-to-image: the edits endpoint takes the reference images as files
        b = uuid.uuid4().hex
        body = b''.join(f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode() for k, v in fields.items())
        for p in refs: body += f'--{b}\r\nContent-Disposition: form-data; name="image[]"; filename="{Path(p).name}"\r\nContent-Type: {mime(p)}\r\n\r\n'.encode() + Path(p).read_bytes() + b'\r\n'
        d = post(OPENAI_BASE + '/images/edits', auth, body + f'--{b}--\r\n'.encode(), f'multipart/form-data; boundary={b}')
    else:
        d = post(OPENAI_BASE + '/images/generations', auth, json.dumps(fields).encode())
    item = (d.get('data') or [{}])[0]
    if not item.get('b64_json'): raise Failed('没有返回图片')
    return base64.b64decode(item['b64_json'])

def save_png(source, out):
    """Publish the native PNG or decode another image format into a PNG."""
    with source.open('rb') as f:
        is_png = f.read(8) == b'\x89PNG\r\n\x1a\n'
    if is_png:
        os.replace(source, out)
    else:
        subprocess.run(['ffmpeg', '-y', '-nostdin', '-loglevel', 'error', '-i', str(source),
                        '-frames:v', '1', str(out)], check=True, capture_output=True)

def render(prompt, aspect, refs, out):
    """Try Gemini then OpenAI. Writes a PNG to `out`; returns (display name of the renderer that made it, [what the earlier steps said]).
    Raises Failed when none could."""
    trail = []
    for name, step in (('gemini', gemini), ('openai', openai)):
        try:
            data = step(prompt, aspect, refs)
        except Unavailable as e: trail.append(f'{NAMES[name]} 回退未配置（{e}）'); continue
        except Failed as e: trail.append(f'{NAMES[name]} 失败（{e}）'); continue
        source = Path(str(out) + '.src')
        source.write_bytes(data)
        try:
            save_png(source, out)
        except subprocess.CalledProcessError:
            trail.append(f'{NAMES[name]} 返回了无法转换的图片')
            Path(out).unlink(missing_ok=True)
            continue
        finally:
            source.unlink(missing_ok=True)
        return NAMES[name], trail
    raise Failed('；'.join(trail))
