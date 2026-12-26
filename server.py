#!/usr/bin/env python3
import base64, contextlib, hashlib, hmac, json, os, re, secrets, shutil, socket, sqlite3, sys, threading, time, uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
if __name__ == '__main__':
    sys.modules.setdefault('server', sys.modules[__name__])
import bg_workers, checkpoints, db_runtime, db_schema, decision_qa, director, fleet, gcs_store
import http_transport, image_director, image_routing, media, model_cache, openai_tools, packager, preparation
import refine, refs, sampling, shot_relay, shot_tasks, sse_hub, static_assets, storyboard, stream_opt
import flow_pages, flow_retry, guest_video, media_returns, strict_flow, studio_query, studio_routes, usage_ledger

ROOT = Path(__file__).resolve().parent
DATA = Path(os.environ.get('STUDIO_DATA', '/var/lib/h3-studio'))
KEYS = Path(os.environ.get('STUDIO_KEYS', '/etc/h3-studio'))
ORIGIN = os.environ.get('STUDIO_ORIGIN', 'https://studio.withkeya.com')
PREFIX = os.environ.get('STUDIO_PREFIX', '').rstrip('/')
PUBLIC_ORIGIN = os.environ.get('STUDIO_PUBLIC_ORIGIN', ORIGIN)
ALLOWED_ORIGINS = {o.strip() for o in os.environ.get('STUDIO_ALLOWED_ORIGINS', f'{ORIGIN},{PUBLIC_ORIGIN}').split(',') if o.strip()}
PORT = int(os.environ.get('STUDIO_PORT', '18763'))

def valid_origin(o): return bool(o) and (o == ORIGIN or o in ALLOWED_ORIGINS)

MAX_PENDING = 600
MAX_VISITOR_PENDING = 20
MAX_IP_SUBMISSIONS = 300
MAX_IP_DIRECTOR = 300
MAX_IP_INSPIRE = 300
MAX_IP_UPLOADS = 300
MAX_IP_TOPICS = 360

_KEY_FILE_LOCK = threading.Lock()
_KEY_FILE_CACHE = {}  # abs_path -> (mtime_ns, text)

def key(n):
    p = KEYS / n
    abs_p = str(p)
    st = os.stat(abs_p)
    with _KEY_FILE_LOCK:
        hit = _KEY_FILE_CACHE.get(abs_p)
        if hit is not None and hit[0] == st.st_mtime_ns:
            return hit[1]
    val = p.read_text().strip()
    with _KEY_FILE_LOCK:
        if len(_KEY_FILE_CACHE) >= 32:
            _KEY_FILE_CACHE.clear()
        _KEY_FILE_CACHE[abs_p] = (st.st_mtime_ns, val)
    return val

def now(): return int(time.time())
def pack_bytes(x): return stream_opt.json_dumps_bytes(x)
def pack(x): return stream_opt.json_dumps_bytes(x).decode('utf-8')
def _watch_secret(): return db_runtime.watch_secret(DATA)
def watch_token(jid): return db_runtime.watch_token(DATA, jid)
def valid_watch(jid, tok): return db_runtime.valid_watch(DATA, jid, tok)
def _db_path(): return DATA / 'studio.sqlite'
def db(): return db_runtime.rw_db(_db_path(), timeout=25.0)
_orig_db = db
def ro_db(): return db_runtime.ro_db(_db_path(), timeout=25.0, snapshot=True)
def _read_db(): return ro_db() if db is _orig_db else db()

def setup():
    DATA.mkdir(parents=True, exist_ok=True)
    media.initialize(DATA)
    _watch_secret()
    db_runtime.invalidate_path(_db_path())
    with sqlite3.connect(_db_path()) as c:
        db_schema.setup_schema(c)
        c.row_factory = sqlite3.Row
        refs.purge(DATA, days=refs.RETENTION_DAYS, keep=_active_refs(c))
        checkpoints.purge(c, DATA, days=3)
        c.commit()
        try: c.execute('PRAGMA optimize')
        except sqlite3.OperationalError: pass
        try: c.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        except sqlite3.OperationalError: pass
    db_runtime.invalidate_path(_db_path())

VIDEO_ENGINES = ('auto', 'flow', 'api', 'h3')
IMAGE_ENGINES = ('auto', 'flow', 'vertex', 'gemini', 'openai', *image_routing.ENGINES)
FLOW_IMAGE_ASPECTS = ('1:1', '4:3', '3:4', '16:9', '9:16')
FLOW_VIDEO_ASPECTS = ('16:9', '9:16')

class Problem(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code = code

def fail(code, msg): raise Problem(code, msg)
def s(a, n): return a.strip()[:n] if isinstance(a, str) else ''

def vidlink(u):
    if not isinstance(u, str): return False
    if re.fullmatch(r'https://drive\.google\.com/file/d/[\w-]{10,160}/view(?:\?usp=(?:sharing|drive_link))?', u): return True
    parsed = gcs_store.parse_uri(u)
    return bool(parsed and re.fullmatch(r'media/[a-f0-9]{64}\.mp4', parsed[1]))

def precision(d):
    v = d.get('precision', 'quantized')
    if v not in ('quantized', 'bf16'): fail(400, '无效的生成模型')
    return v

def online_modes(c):
    return [r[0] for r in c.execute("SELECT DISTINCT COALESCE(m.precision,'quantized') FROM workers w LEFT JOIN worker_modes m ON m.id=w.id WHERE w.seen>?", (now() - 100,))]

FLOW_WAIT = 180
def flow_heartbeat_seen(data_dir=None): return bg_workers.flow_heartbeat_seen(data_dir or DATA)
def flow_state(c, public=False): return bg_workers.flow_state(c, sys.modules[__name__], public=public)
def flow_health(): return bg_workers.flow_health(sys.modules[__name__])
def flow_reason(c): return bg_workers.flow_reason(c, sys.modules[__name__])
def video_api_online(c): return bg_workers.video_api_online(c, sys.modules[__name__])
def flow_fallback(c): return bg_workers.flow_fallback(c, sys.modules[__name__])

def pick_renderer(c, kind, visitor, parent, engine='auto'):
    fs = flow_state(c)
    if engine == 'flow' and not strict_flow.available(DATA, now()):
        fail(503, '尚未确认专用 Flow 通道，未创建任务。')
    if kind == 'image':
        if engine not in IMAGE_ENGINES: fail(400, '无效的图片生成引擎')
        if engine == 'flow':
            if not fs['online']: fail(503, 'Google Flow 当前未在线或未登录，可改选「自动」、Gemini API 或 OpenAI。')
        elif engine in image_routing.ENGINES:
            if not image_routing.ready(DATA, now(), engine):
                fail(503, '图片接口尚未就绪，未占用视频工位。')
        elif engine == 'vertex':
            if not strict_flow.available(DATA, now(), 'vertex_images'):
                fail(503, 'Vertex AI 生图通道暂停或尚未就绪，未提交生成。')
        elif engine == 'gemini':
            if not fs['image_gemini']: fail(503, 'Gemini 图像 API 当前不可用，可改选「自动」或其他引擎。')
        elif engine == 'openai':
            if not fs['image_openai']: fail(503, 'OpenAI 图像 API 当前不可用，可改选「自动」或其他引擎。')
        elif not (fs['online'] or fs['image_gemini'] or fs['image_openai']):
            fail(503, '图片服务暂时不可用，请稍后重试。')
        return 'flow'
    if engine not in VIDEO_ENGINES: fail(400, '无效的视频生成引擎')
    if parent:
        if engine in ('flow', 'api'): fail(400, '视频续拍仅支持 H3 GPU，请改选「自动」或 H3 GPU。')
        return 'h3'
    if engine == 'h3': return 'h3'
    if engine == 'flow':
        if not fs['online']: fail(503, 'Google Flow 当前未在线或未登录，可改选「自动」、Gemini API 或 H3 GPU。')
        return 'flow'
    if engine == 'api':
        if not fs['video_api']: fail(503, 'Gemini 视频 API 当前不可用，可改选「自动」、Flow 或 H3 GPU。')
        return 'flow'
    return 'flow' if (fs['online'] or fs['video_api']) else 'h3'

_SLIM_SHOT_KEYS = ('seconds', 'width', 'height', 'cut', 'frame', 'end_frame', 'refs', 'refine_source', 'target_res', 'source_job')

def _public_shots(raw_shots, is_image, slim=False):
    out = []
    was_slim = False
    for sh in raw_shots:
        if not isinstance(sh, dict):
            out.append(sh)
            continue
        if slim:
            if sh.get('prompt') or sh.get('h3_prompt'): was_slim = True
            out.append({k: sh[k] for k in _SLIM_SHOT_KEYS if k in sh})
        else:
            out.append({k: v for k, v in sh.items() if k != 'prompt_guides' and (is_image or k != 'h3_prompt')})
    return out, was_slim

def jobrow(r, internal=False, c=None, slim=False, fleet_ctx=None, now_ts=None):
    t = now() if now_ts is None else now_ts
    rkeys = r.keys()
    x = {k: r[k] for k in ('id', 'prompt', 'seconds', 'state', 'progress', 'message', 'created', 'updated', 'gpu')}
    x['precision'] = r['precision'] or 'quantized'
    x['kind'] = 'image' if x['precision'] == 'image-bf16' else 'video'
    x['aspect'] = r['aspect'] or 'landscape'
    raw_shots = json.loads(r['shots'])
    x['audio_mode'] = r['audio_mode'] or 'original'
    x['quality'] = r['quality'] or 'standard'
    x['result_url'] = r['result'] or ''
    x['parent'] = r['parent'] or ''
    x['brief'] = r['brief'] or r['prompt']
    if internal:
        x['shots'] = raw_shots
    else:
        x['shots'], was_slim = _public_shots(raw_shots, x['kind'] == 'image', slim=slim)
        if was_slim: x['shots_slim'] = True
        if slim and x['prompt'] == x['brief']: x.pop('prompt', None)
    x['media_ready'] = media.ready(DATA, r, KEYS) if r['state'] == 'done' else False
    x['media_ver'] = (r['media_sha'] or '')[:12] if x['media_ready'] else ''
    x['preview_status'] = (media.preview_status(DATA, r, KEYS) if x['kind'] != 'image' else None) if x['media_ready'] else None
    x['total_seconds'] = (r['total_seconds'] if 'total_seconds' in rkeys else None) or r['seconds']
    x['append_source'] = bool(x['parent'] and x['total_seconds'] > x['seconds'])
    x['route'] = r['route']
    x['model'] = r['director_model']
    x['renderer'] = r['renderer'] if r['renderer'] in ('flow', 'refine_gpu') else ('flow' if x['kind'] == 'image' else 'h3')
    x['engine'] = (r['engine'] if 'engine' in rkeys else None) or 'auto'
    if r['state'] == 'running' and 'wid' in rkeys and r['wid'] == 'flow:ego':
        x['browser_handoff'] = True
    x['note'] = r['note'] or ''
    x['frame'] = bool(r['frame'])
    x['refs'] = len(json.loads(r['refs'] or '[]')) if r['refs'] else 0
    if x['refs'] and flow_retry.can_retry_image(r):
        x['retry_flow_image'] = True
        if c is not None and (until := flow_retry.image_hold(c, r['id'], t)):
            x['retry_blocked_until'] = until
            x['message'] = flow_retry.PENDING
        elif c is not None and flow_retry.active_image(c, r):
            x['retry_in_progress'] = True
            x['message'] = flow_retry.ACTIVE
    x['qa'] = decision_qa.parse_qa(r['qa_json']) if 'qa_json' in rkeys else None
    x['can_upscale'] = refine.source_can_upscale(r)
    x['refine_mode'] = 'upscale' if x['quality'] in ('refine_upscale', 'refine_2k', 'refine_4k') else ('remaster' if x['quality'] == 'refine_pro' else '')
    x['refine_res'] = '4k' if x['quality'] == 'refine_4k' else ('2k' if x['quality'] == 'refine_2k' else '')
    if not internal and x['kind'] == 'image' and x['state'] == 'done' and x['gpu']:
        x['note'] = re.split(r'(?m)^Flow 不可用（', x['note'], maxsplit=1)[0].rstrip()
    x['credits'] = sum(director.flow_credits(sh.get('seconds') or 0) for sh in raw_shots if isinstance(sh, dict)) if x['renderer'] == 'flow' and x['kind'] == 'video' and x['engine'] != 'api' else 0
    if not internal:
        x['watch_token'] = watch_token(r['id'])
        x['download_name'] = media.download_name(r)
    if not internal and c is not None and x['renderer'] == 'h3':
        if r['state'] in ('planning', 'queued', 'running'):
            dev = r['wid'].partition('/')[0] if r['state'] == 'running' and r['wid'] else None
            if fleet_ctx is not None and dev is None:
                x['preparation'] = [p for p in fleet_ctx['prep'] if p['mode'] == x['precision']]
            else:
                x['preparation'] = preparation.visible(c, t, x['precision'], dev)
        x['recovering'] = (r['state'] == 'queued' and (r['tries'] or 0) > 0) or (r['state'] == 'running' and t - (r['updated'] or t) > fleet.FRESH)
        if r['state'] == 'running':
            x['sampling'] = sampling.visible(c, r, t)
            if x['recovering']: x['message'] = '任务回报中断，正在检查 GPU；确认失联后自动重新调度'
    if internal:
        x['checkpoint_spec'] = checkpoints.spec(r)
        x['shots'] = [{**shot, 'prompt': shot.get('h3_prompt') or shot['prompt']} for shot in x['shots']]
        x['lease_token'] = r['lease']
        if r['route'] in director.ROUTES: x['prompt'] += '。镜头指导：' + director.ROUTES[r['route']]
    if c is not None and r['state'] == 'queued' and x['renderer'] == 'h3':
        pos = fleet_ctx['positions'].get(r['id'], 1) if fleet_ctx is not None else fleet.queue_position(c, r, t)
        x['queue_position'] = pos
        x['message'] = fleet.wait_message(c, r['precision'] or 'quantized', t, r, pos=pos, ctx=fleet_ctx) or x['message']
        if x.get('recovering'): x['message'] = 'GPU 断线，自动恢复中 · ' + x['message']
    return x

def worker_status(wr, c=None, fleet_ctx=None, now_ts=None):
    t = now() if now_ts is None else now_ts
    out = {'online': bool(wr and t - wr['seen'] < 100), 'gpu': wr['gpu'] if wr else None, 'seen': wr['seen'] if wr else None}
    if c is not None: out.update(fleet.cluster_summary(c, t, ctx=fleet_ctx))
    return out

def load_topics(c, visitor):
    if visitor is None:
        rows = c.execute('SELECT data FROM topics WHERE visitor IS NULL ORDER BY updated DESC LIMIT 40').fetchall()
    else:
        rows = c.execute('SELECT data FROM topics WHERE visitor=? ORDER BY updated DESC LIMIT 40', (visitor,)).fetchall()
    out = []
    for r in rows:
        try:
            obj = json.loads(r['data'])
            if isinstance(obj, dict) and obj.get('id'): out.append(obj)
        except Exception:
            pass
    return out

def _throttle(c, scope, ip_raw, limit, msg, window=3600):
    ip = f'{scope}:{digest(ip_raw)}'
    bucket = now() // window
    row = c.execute('SELECT minute,n FROM throttles WHERE ip=?', (ip,)).fetchone()
    if row and row['minute'] == bucket and row['n'] >= limit: fail(429, msg)
    c.execute('INSERT INTO throttles VALUES(?,?,1) ON CONFLICT(ip) DO UPDATE SET minute=excluded.minute,n=CASE WHEN minute=excluded.minute THEN n+1 ELSE 1 END', (ip, bucket))

def _active_refs(c):
    keep = set()
    for r in c.execute("SELECT frame,refs,shots FROM jobs WHERE state IN ('planning','queued','running')"):
        if r['frame']: keep.add(r['frame'])
        for raw in (r['refs'], r['shots']):
            if not raw: continue
            try: arr = json.loads(raw)
            except Exception: continue
            if not isinstance(arr, list): continue
            for item in arr:
                if isinstance(item, str): keep.add(item)
                elif isinstance(item, dict):
                    if item.get('frame'): keep.add(item['frame'])
                    if item.get('end_frame'): keep.add(item['end_frame'])
                    for x in (item.get('refs') or []):
                        if isinstance(x, str): keep.add(x)
    keep.update(storyboard.active_refs(c))
    return keep

def _bind_ref(c, rid, visitor):
    if rid: c.execute('INSERT INTO ref_owners(id,visitor,created) VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET visitor=excluded.visitor,created=excluded.created', (rid, visitor, now()))

def _ref_allowed(c, rid, visitor):
    if not refs.path(DATA, rid): return False
    if visitor is None: return True
    row = c.execute('SELECT visitor FROM ref_owners WHERE id=?', (rid,)).fetchone()
    return row is None or row['visitor'] is None or row['visitor'] == visitor

# Backwards-compatible re-exports from bg_workers
_purged = bg_workers._purged
plan_wake = bg_workers.plan_wake
slug_wake = bg_workers.slug_wake
_plan_lock = bg_workers._plan_lock
_plan_active = bg_workers._plan_active
_slug_lock = bg_workers._slug_lock
_slug_tried = bg_workers._slug_tried

def purge_expired(c):
    removed = refs.purge(DATA, days=refs.RETENTION_DAYS, keep=_active_refs(c))
    if removed: c.executemany('DELETE FROM ref_owners WHERE id=?', [(rid,) for rid in removed])
    c.execute('DELETE FROM ref_owners WHERE created<?', (now() - refs.RETENTION_DAYS * 86400,))
    checkpoints.purge(c, DATA, days=3)
    c.execute('DELETE FROM prompt_cache WHERE expires_at<=?', (now(),))

def _needs_cleanup(c): return bg_workers.needs_lease_or_fallback(c, sys.modules[__name__])
def _maybe_cleanup_ro():
    with ro_db() as c:
        need = _needs_cleanup(c)
    if need:
        with db() as wc:
            bg_workers.requeue_and_fallback(wc, sys.modules[__name__])
def cleanup(c): bg_workers.cleanup(c, sys.modules[__name__])
def run_maintenance(): bg_workers.run_maintenance(sys.modules[__name__])
def run_slugger_once(): return bg_workers.run_slugger_once(sys.modules[__name__])
def run_slugger(): bg_workers.run_slugger(sys.modules[__name__])
def run_planner(images=False): bg_workers.run_planner(sys.modules[__name__], images=images)

def worker_fields(d):
    wid = s(d.get('worker_id'), 120)
    gpu = s(d.get('gpu'), 120)
    if not re.fullmatch(r'[\w.:@-]{1,100}', wid): fail(400, '无效的工作端编号')
    if not re.search(r'\b(?:[AH]100|G4|RTX\s+PRO\s+6000\s+Blackwell)\b', gpu, re.I): fail(422, '此工作台仅接受 A100、H100 或 G4')
    return wid, gpu

def project_data(d):
    prompt = s(d.get('prompt'), 4000)
    raw = d.get('shots')
    sec = d.get('seconds')
    if not prompt: fail(400, '请填写创意。')
    if type(sec) is not int or not (sec in (5, 10) or 15 <= sec <= 120): fail(400, '片长支持 15 至 120 秒，以及已有的 5、10 秒试片。')
    if not isinstance(raw, list) or not 1 <= len(raw) <= 12: fail(400, '请使用一至十二个镜头。')
    shots = []
    for item in raw:
        if not isinstance(item, dict) or not s(item.get('prompt'), 40000) or type(item.get('seconds')) is not int or not 1 <= item['seconds'] <= 15: fail(400, '每镜需要提示词，时长为 1 至 15 秒。')
        shots.append({'prompt': s(item['prompt'], 40000), 'seconds': item['seconds'], **({'cut': True} if shots and item.get('cut') is True else {})})
    if sum(i['seconds'] for i in shots) != sec: fail(400, '各镜时长之和与成片不一致。')
    return prompt, shots, sec

def digest(tok): return hashlib.sha256(tok.encode()).hexdigest()

PROMPT_CACHE_TTL = int(os.environ.get('H3_PROMPT_CACHE_TTL', '1200'))
_REF_HASH_LOCK = threading.Lock()
_REF_HASH_CACHE = {}  # (abs_path, mtime_ns, size) -> sha256[:24]

def _cached_ref_hash(p):
    """O(1) cached SHA-256[:24] for write-once immutable ref files (avoids re-reading 32MB PNGs)."""
    abs_p = str(p)
    st = os.stat(abs_p)
    ckey = (abs_p, st.st_mtime_ns, st.st_size)
    with _REF_HASH_LOCK:
        hit = _REF_HASH_CACHE.get(ckey)
        if hit is not None:
            return hit
    h = stream_opt.file_sha256(p)[:24]
    with _REF_HASH_LOCK:
        if len(_REF_HASH_CACHE) >= 512:
            _REF_HASH_CACHE.pop(next(iter(_REF_HASH_CACHE)), None)
        _REF_HASH_CACHE[ckey] = h
    return h

def _prompt_cache_key(action, d, data=None):
    if not isinstance(d, dict) or d.get('force') or d.get('avoid'): return None
    if action == 'inspire':
        if d.get('existing_titles'): return None
        raw_refs = [s(x, 32) for x in (d.get('refs') or [])[:4] if s(x, 32)]
        ref_digests = []
        for rid in raw_refs:
            p = refs.path(data, rid) if data else None
            if p and p.is_file():
                try: ref_digests.append(_cached_ref_hash(p))
                except OSError: ref_digests.append(rid)
            else:
                ref_digests.append(rid)
        parent = d.get('parent_angle') if isinstance(d.get('parent_angle'), dict) else None
        key_obj = {
            'v': 3, 'action': 'inspire', 'model': director.INSPIRE_MODEL,
            'brief': str(d.get('brief') or d.get('idea') or '').strip(),
            'aspect': str(d.get('aspect') or 'auto').strip().lower(),
            'style': str(d.get('style') or '').strip(),
            'steer': str(d.get('steer') or '').strip(),
            'branch_lens': str(d.get('branch_lens') or 'auto').strip().lower(),
            'bible': str(d.get('_bible_summary') or '').strip(),
            'lang': 'en' if str(d.get('lang') or '').strip().lower().startswith('en') else 'zh',
            'parent': {k: str(parent.get(k) or '').strip() for k in ('title', 'why_unexpected', 'visual_metaphor', 'hook_line')} if parent else None,
            'refs': ref_digests,
        }
    elif action == 'plan_video':
        key_obj = {
            'v': 3, 'action': 'plan_video', 'model': director.MODEL,
            'prompt': str(d.get('prompt') or '').strip(),
            'seconds': d.get('seconds'),
            'renderer': str(d.get('renderer') or ''),
            'frame': str(d.get('frame') or ''),
            'refs': d.get('refs') or [],
        }
    else:
        return None
    return hashlib.sha256(json.dumps(key_obj, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()

_CSP_EXTRA = (' ' + ((ROOT / '.csp-theme-sha256').read_text().strip())) if (ROOT / '.csp-theme-sha256').is_file() else ''
_CSP_HEADER = f"default-src 'self'; script-src 'self'{_CSP_EXTRA}; style-src 'self'; img-src 'self' data: blob: https://storage.googleapis.com; connect-src 'self' https://storage.googleapis.com; media-src 'self' blob: https://storage.googleapis.com; frame-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"

class Handler(BaseHTTPRequestHandler):
    server_version = 'H3Studio'
    protocol_version = 'HTTP/1.1'
    disable_nagle_algorithm = True
    _detached = False

    def setup(self):
        super().setup()
        self._detached = False
        try: self.connection.settimeout(65)
        except OSError: pass

    def handle(self):
        if getattr(self.server, '_selector_keepalive', False):
            http_transport.handle_one_or_pipelined(self)
        else:
            super().handle()

    def handle_one_request(self):
        st = getattr(self.server, '_stopping', None)
        if st is not None and st.is_set():
            self.close_connection = True
            return
        mark = getattr(self.server, '_mark_idle', None)
        if mark: mark(self.connection, True)
        try: super().handle_one_request()
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
            # The peer can disappear between keep-alive requests, before dispatch.
            self.close_connection = True
        finally:
            if mark: mark(self.connection, False)

    def parse_request(self):
        mark = getattr(self.server, '_mark_idle', None)
        if mark: mark(self.connection, False)
        return super().parse_request()

    def log_message(self, *args): pass

    def send(self, code, obj, ctype='application/json; charset=utf-8', hdr=None, *, gz_blob=None):
        blob = obj if isinstance(obj, bytes) else pack_bytes(obj)
        blob, extra_hdr = http_transport.maybe_gzip_response(blob, ctype, self.headers, hdr, gz_blob=gz_blob)
        st = getattr(self.server, '_stopping', None)
        if st is not None and st.is_set(): self.close_connection = True
        try:
            self.send_response(code)
            self.send_header('Content-Type', ctype)
            self.send_header('Content-Length', str(len(blob)))
            if self.close_connection: self.send_header('Connection', 'close')
            for k, v in {'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff', 'Referrer-Policy': 'no-referrer', 'X-Frame-Options': 'DENY', 'Content-Security-Policy': _CSP_HEADER, **extra_hdr}.items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != 'HEAD': self.wfile.write(blob)
        except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError):
            self.close_connection = True

    def admin_bearer(self):
        auth = self.headers.get('Authorization', '')
        if not auth.startswith('Bearer ') or not 16 <= len(auth) <= 300: return False
        try: k = key('admin-key')
        except OSError: return False
        return bool(k) and hmac.compare_digest(auth[7:].encode(), k.encode())

    def session(self, c):
        if self.admin_bearer(): return 'admin-bearer'
        tok = next((a.strip()[7:] for a in self.headers.get('Cookie', '').split(';') if a.strip().startswith('h3_sid=')), '')
        if not tok: fail(401, '请先解锁工作台')
        tdig = digest(tok)
        if not c.execute('SELECT 1 FROM sessions WHERE digest=? AND expiry>?', (tdig, now())).fetchone(): fail(401, '请先解锁工作台')
        return tdig

    def visitor(self, c):
        try:
            self.session(c)
            return None
        except Problem:
            pass
        tok = next((a.strip()[7:] for a in self.headers.get('Cookie', '').split(';') if a.strip().startswith('h3_vid=')), '')
        if not re.fullmatch(r'[a-f0-9]{64}', tok): fail(401, '请刷新页面重新连接。')
        return digest(tok)

    def worker_auth(self, d):
        auth = self.headers.get('Authorization', '')
        legacy = hmac.compare_digest(auth.encode(), ('Bearer ' + key('worker-key')).encode())
        if not legacy:
            if not auth.startswith('Bearer ') or not 16 <= len(auth) <= 300: fail(403, '工作端凭据错误')
            with ro_db() as authdb:
                proof = authdb.execute('SELECT device FROM pairs WHERE approved=1 AND verifier=?', (digest(auth[7:]),)).fetchone()
            if not proof or proof['device'] != d.get('worker_id'): fail(403, '请配对此工作端')
        return worker_fields(d)

    def dispatch(self):
        parts = urlsplit(self.path)
        p = parts.path
        qs = parse_qs(parts.query)
        qtoken = (qs.get('token') or [self.headers.get('X-H3-Watch-Token', '')])[0]
        qver = (qs.get('v') or [''])[0]
        cookie_path = (PREFIX + '/') if PREFIX else '/'
        cookie_attr = f'; Path={cookie_path}; HttpOnly; SameSite=Strict' + ('; Secure' if ORIGIN.startswith('https:') else '')

        # Fast-path static & SSE routes before regex checks
        if p == '/api/events' and self.command in ('GET', 'HEAD'):
            return sse_hub.handle_events(self, cookie_attr, sys.modules[__name__])
        if p == '/api/health' and self.command in ('GET', 'HEAD'):
            health = flow_health()
            pages = flow_pages.status(DATA, now())
            return self.send(200, {'ok': True, 'service': 'feimu-studio', 'flow': health,
                                   'flow_pages': None if pages is None else len(pages),
                                   'guest_flow_only': guest_video.enabled(DATA),
                                   'strict_flow': health == 'ok' and strict_flow.available(DATA, now()),
                                   'vertex_images': strict_flow.available(DATA, now(), 'vertex_images'),
                                   **image_routing.health(DATA, now()),
                                   'gcs': gcs_store.enabled(KEYS), 'packager': packager.enabled(KEYS)})
        if p == '/api/state' and self.command == 'GET':
            return studio_query.handle_state(self, qs, cookie_attr, sys.modules[__name__])
        if p == '/api/jobs' and self.command == 'GET':
            return studio_query.handle_jobs_query(self, qs, sys.modules[__name__])

        if static_assets.serve_route(self, p, qver, ROOT, csp_header=_CSP_HEADER):
            return

        cache = re.fullmatch(r'/api/worker/model-cache/([0-9a-f]{64})', p)
        if cache and self.command == 'GET': return model_cache.serve(self, cache[1], fail, keys=KEYS)
        if p == '/api/bundle' and self.command in ('GET', 'HEAD'):
            raw_ids = (qs.get('ids') or [''])[0]
            raw_toks = (qs.get('tokens') or [''])[0]
            return media.serve_bundle(self, raw_ids.split(',') if raw_ids else [], raw_toks.split(',') if raw_toks else [], DATA, ro_db, fail, valid_watch, keys=KEYS)
        m = re.fullmatch(r'/api/media/([A-Za-z0-9_-]{1,120})', p)
        if m and self.command in ('GET', 'HEAD'): return media.serve(self, m[1], DATA, ro_db, fail, watch_ok=valid_watch(m[1], qtoken), download=qs.get('download') == ['1'], keys=KEYS)
        m = re.fullmatch(r'/api/preview/([A-Za-z0-9_-]{1,120})', p)
        if m and self.command in ('GET', 'HEAD'): return media.serve(self, m[1], DATA, ro_db, fail, watch_ok=valid_watch(m[1], qtoken), preview=True, ver=qver, keys=KEYS)
        m = re.fullmatch(r'/api/thumb/([A-Za-z0-9_-]{1,120})', p)
        if m and self.command in ('GET', 'HEAD'): return media.serve_thumb(self, m[1], DATA, ro_db, fail, watch_ok=valid_watch(m[1], qtoken), size=(qs.get('size') or ['sm'])[0], ver=qver, keys=KEYS)
        m = re.fullmatch(r'/api/strip/([A-Za-z0-9_-]{1,120})', p)
        if m and self.command in ('GET', 'HEAD'): return media.serve_strip(self, m[1], DATA, ro_db, fail, watch_ok=valid_watch(m[1], qtoken), ver=qver, keys=KEYS)
        checkpoint = re.fullmatch(r'/api/worker/media/checkpoint/([A-Za-z0-9_-]{1,120})/([0-9]{1,2})', p)
        if checkpoint and self.command in ('PUT', 'GET', 'HEAD'): return checkpoints.serve(self, checkpoint[1], int(checkpoint[2]), DATA, db, fail)
        relay = re.fullmatch(r'/api/worker/media/shot/([0-9a-f]{32})', p)
        if relay and self.command in ('PUT', 'GET'): return shot_relay.serve(self, relay[1], DATA, db, fail)
        m = re.fullmatch(r'/api/worker/media/([A-Za-z0-9_-]{1,120})', p)
        if m and self.command == 'PUT': return media.put(self, m[1], DATA, db, self.worker_auth, fail)

        if p.startswith('/api/packager/'):
            return packager.handle_http(self, p, qs, db, DATA, KEYS, fail, _throttle, valid_origin, valid_watch, watch_token, ORIGIN, PREFIX, PUBLIC_ORIGIN, digest)
        if p == '/api/transcribe' and self.command == 'POST':
            return openai_tools.handle_transcribe_http(self, db, fail, _throttle, valid_origin, MAX_IP_UPLOADS, usage_ledger)
        if p in ('/api/upload', '/api/upload/flow') and self.command == 'POST':
            if not valid_origin(self.headers.get('Origin')) and not self.admin_bearer(): fail(403, '来源不匹配')
            flow_upload = p == '/api/upload/flow'
            if flow_upload and (flow_health() != 'ok' or not strict_flow.available(DATA, now())):
                fail(503, '尚未确认专用 Flow 通道，未上传素材。')
            n_up = int(self.headers.get('Content-Length') or '0')
            extra_hdr = None
            keep_refs = None
            with ro_db() as c:
                try: visitor = self.visitor(c)
                except Problem:
                    new_tok = secrets.token_hex(32)
                    visitor = digest(new_tok)
                    extra_hdr = {'Set-Cookie': f'h3_vid={new_tok}; Max-Age=15552000' + cookie_attr}
                if refs.needs_reclaim(DATA, n_up):
                    keep_refs = _active_refs(c)
            if visitor is not None:
                with db() as c:
                    _throttle(c, 'upload', self.headers.get('X-Real-IP') or self.client_address[0], MAX_IP_UPLOADS, '本小时上传参考图较多，请稍后再试。')
            out = refs.save(self, DATA, fail, keep=keep_refs)
            with db() as c:
                _bind_ref(c, out.get('id'), visitor)
            if not flow_upload and not (visitor and guest_video.enabled(DATA)):
                bg_workers.prewarm_ref_async(DATA, out.get('id'))
            return self.send(200, out, hdr=extra_hdr)

        if self.command == 'POST':
            length = int(self.headers.get('Content-Length') or '0')
            if not 0 <= length <= 512000: fail(413, '内容过长')
            if self.headers.get('Content-Type', '').split(';')[0] != 'application/json': fail(415, '需要 JSON')
            d = stream_opt.json_loads(self.rfile.read(length) or b'{}')
            if not isinstance(d, dict): fail(400, '无效对象')
        else:
            d = {}

        if p == '/api/pair/request' and self.command == 'POST':
            return studio_routes.handle_pair_request(self, d, sys.modules[__name__])
        if p.startswith('/api/worker/'):
            return studio_routes.handle_worker(self, p, d, sys.modules[__name__])
        if self.command == 'POST' and not valid_origin(self.headers.get('Origin')) and not self.admin_bearer(): fail(403, '来源不匹配')
        if p == '/api/return-status' and self.command == 'POST':
            return media_returns.status(self, d, sys.modules[__name__])
        if p in ('/api/create/flow', '/api/jobs/flow') and self.command == 'POST':
            if d.get('engine') != 'flow' or d.get('strict_flow') is not True:
                fail(400, '此入口仅接受明确指定的专用 Flow 请求')
            p = p.removesuffix('/flow')  # Keep the same ACL, quota, request id and creation transaction.
        if p == '/api/director' and self.command == 'POST':
            return studio_routes.handle_director(self, d, sys.modules[__name__])
        if p in ('/api/inspire', '/api/inspire/prompts', '/api/inspire/safe-rewrite') and self.command == 'POST':
            return studio_routes.handle_inspire(self, p, d, sys.modules[__name__])
        if p.startswith('/api/storyboard'):
            return storyboard.handle_http(self, p, qs, d, cookie_attr, sys.modules[__name__])

        mt = re.fullmatch(r'/api/topics/([A-Za-z0-9_-]{4,80})', p)
        if mt and self.command == 'GET':
            return studio_query.handle_topic_get(self, mt[1], sys.modules[__name__])
        if p == '/api/jobs/archived' and self.command == 'GET':
            with ro_db() as c:
                visitor = self.visitor(c)
                if visitor is None:
                    rows = c.execute('SELECT rowid,* FROM jobs WHERE archived=1 ORDER BY updated DESC,created DESC LIMIT 100').fetchall()
                else:
                    rows = c.execute('SELECT rowid,* FROM jobs WHERE visitor=? AND archived=1 ORDER BY updated DESC,created DESC LIMIT 100', (visitor,)).fetchall()
                out = {'jobs': [jobrow(r, c=c, slim=True) for r in rows]}
            return self.send(200, out)
        if p == '/api/jobs/archive' and self.command == 'POST':
            return studio_routes.handle_job_archive(self, d, sys.modules[__name__])
        if p == '/api/jobs/archive-batch' and self.command == 'POST':
            return studio_routes.handle_job_archive_batch(self, d, sys.modules[__name__])
        if p == '/api/jobs/qa' and self.command == 'POST':
            return studio_routes.handle_job_qa(self, d, sys.modules[__name__])
        if p == '/api/jobs/qa-backfill' and self.command == 'POST':
            return studio_routes.handle_job_qa_backfill(self, d, sys.modules[__name__])
        if p == '/api/prompt/preflight' and self.command == 'POST':
            return studio_routes.handle_prompt_preflight(self, d, sys.modules[__name__])

        mc = re.fullmatch(r'/api/creation/([a-f0-9]{32})', p)
        if mc and self.command == 'GET':
            watch_creation = valid_watch(mc[1], qtoken)
            req_cetag = s((qs.get('etag') or [''])[0], 48)
            need_requeue = False
            with ro_db() as c:
                visitor = None if watch_creation else self.visitor(c)
                r = c.execute('SELECT * FROM jobs WHERE id=?', (mc[1],)).fetchone()
                if not r or (not watch_creation and visitor and r['visitor'] != visitor): fail(404, '没有此任务')
                if r['state'] == 'running' and r['deadline'] and r['deadline'] < now():
                    need_requeue = True
            if need_requeue:
                with db() as wc:
                    bg_workers.requeue_and_fallback(wc, sys.modules[__name__])
            with ro_db() as c:
                r = c.execute('SELECT * FROM jobs WHERE id=?', (mc[1],)).fetchone()
                if not r: fail(404, '没有此任务')
                cr_ready = media.ready(DATA, r, KEYS) if r['state'] == 'done' else False
                cr_prev = media.preview_status(DATA, r, KEYS) if (cr_ready and r['precision'] != 'image-bf16') else None
                evidence = strict_flow.receipt(c, r)
                cr_sig = (r['state'], r['progress'], r['updated'], r['media_sha'], r['message'], r['note'], r['gpu'], cr_ready, cr_prev, len(r['shots'] or ''), r['qa_json'] if 'qa_json' in r.keys() else '')
                if evidence: cr_sig += (evidence,)
                cr_etag = 'j1-' + hashlib.sha256(pack_bytes(cr_sig)).hexdigest()[:16]
                if req_cetag and req_cetag == cr_etag:
                    return self.send(200, {'unchanged': True, 'etag': cr_etag})
                out = {'job': {**jobrow(r, c=c), **evidence}, 'etag': cr_etag}
            return self.send(200, out)

        if p == '/api/refine' and self.command == 'POST':
            if d.get('engine') == 'flow':
                fail(400, '此精修入口不支持指定 Flow，未创建任务。')
            return studio_routes.handle_refine(self, d, cookie_attr, sys.modules[__name__])
        if p == '/api/refine/prewarm' and self.command == 'POST':
            return studio_routes.handle_refine_prewarm(self, d, sys.modules[__name__])
        if p == '/api/stitch' and self.command == 'POST':
            return studio_routes.handle_stitch(self, d, cookie_attr, sys.modules[__name__])
        if p == '/api/refs/from-job' and self.command == 'POST':
            return studio_routes.handle_ref_from_job(self, d, cookie_attr, sys.modules[__name__])
        if p in ('/api/admin/me', '/api/admin/usage', '/api/admin/usage.csv') and self.command == 'GET':
            with ro_db() as c:
                self.session(c)
                if p == '/api/admin/me': return self.send(200, {'ok': True, 'role': 'owner'})
                raw_days = (qs.get('days') or ['7'])[0]
                days = int(raw_days) if raw_days.isdigit() else 7
                day_q = s((qs.get('day') or [''])[0], 20) or None
                actor_q = s((qs.get('actor') or [''])[0], 120) or None
                if p == '/api/admin/usage.csv':
                    blob = usage_ledger.export_csv(c, days=days, day=day_q, actor=actor_q)
                    fname = f'yingshi-usage-{day_q or (str(days) + "d" if days else "all")}.csv'
                    return self.send(200, blob, 'text/csv; charset=utf-8', {'Content-Disposition': f'attachment; filename="{fname}"'})
                dbp = _db_path()
                ukey = ('admin_usage', days, day_q, actor_q, flow_heartbeat_seen(DATA) // 30)
                ver, cached_u = db_runtime.STATE_CACHE.get_with_version(dbp, ukey)
                if cached_u is not None:
                    raw_u, gz_u = cached_u
                    out_bytes, out_gz = raw_u, gz_u
                else:
                    out_obj = {**usage_ledger.summary(c, days=days, day=day_q, actor=actor_q), 'flow': flow_state(c, public=False)}
                    out_bytes = pack_bytes(out_obj)
                    out_gz = None
                    db_runtime.STATE_CACHE.set(dbp, ukey, ver, (out_bytes, None), ttl=15.0)
            return self.send(200, out_bytes, gz_blob=out_gz)

        if studio_routes.handle_auth_admin(self, p, qs, d, cookie_attr, sys.modules[__name__]):
            return
        if p in ('/api/tts', '/api/realtime/token', '/api/voice/status', '/api/interview/turn', '/api/cockpit/notes'):
            handled = openai_tools.handle_json_http(self, p, d, db, fail, _throttle, valid_origin, MAX_IP_DIRECTOR, usage_ledger)
            if handled is not None: return handled

        extra_hdr = None
        wake_flow = False
        with db() as c:
            watch_cancel = bool(p == '/api/cancel' and self.command == 'POST' and valid_watch(s(d.get('id'), 100), s(d.get('watch_token'), 64) or qtoken))
            if watch_cancel:
                visitor = None
            else:
                try: visitor = self.visitor(c)
                except Problem:
                    if p in ('/api/create', '/api/jobs', '/api/refs/from-job', '/api/topics/save', '/api/topics/delete') and self.command == 'POST':
                        new_tok = secrets.token_hex(32)
                        visitor = digest(new_tok)
                        extra_hdr = {'Set-Cookie': f'h3_vid={new_tok}; Max-Age=15552000' + cookie_attr}
                    else: raise
            public = p in ('/api/create', '/api/cancel', '/api/jobs', '/api/refs/from-job', '/api/topics/save', '/api/topics/delete')
            if visitor and not public: fail(403, '无权执行此操作')
            if p in ('/api/create', '/api/jobs', '/api/cancel'):
                bg_workers.requeue_and_fallback(c, sys.modules[__name__])
            if p == '/api/topics/save' and self.command == 'POST':
                if visitor is not None:
                    _throttle(c, 'topics', self.headers.get('X-Real-IP') or self.client_address[0], MAX_IP_TOPICS, '保存主题过于频繁，请稍后再试。')
                topic = d.get('topic')
                if not isinstance(topic, dict): fail(400, '主题格式有误')
                tid = s(topic.get('id') or d.get('id'), 80)
                if not re.fullmatch(r'[A-Za-z0-9_-]{4,80}', tid): fail(400, '无效的主题编号')
                clean = {**topic, 'id': tid}
                if isinstance(clean.get('refs'), list):
                    clean['refs'] = [{'id': s(r.get('id'), 32), 'thumb': ''} for r in clean['refs'][:7] if isinstance(r, dict) and s(r.get('id'), 32)]
                blob = pack(clean)
                if len(blob.encode()) > 262144: fail(413, '主题内容过大')
                old = c.execute('SELECT visitor FROM topics WHERE id=?', (tid,)).fetchone()
                if old and old['visitor'] != visitor: fail(403, '无权修改此主题')
                title = s(clean.get('title'), 80) or s(clean.get('brief'), 40)
                upd = int(clean.get('updatedAt') or int(time.time() * 1000))
                stub_blob = db_schema.build_topic_stub_json(clean, upd)
                c.execute(
                    'INSERT INTO topics(id,visitor,title,data,updated,stub_json) VALUES(?,?,?,?,?,?) '
                    'ON CONFLICT(id) DO UPDATE SET title=excluded.title,data=excluded.data,updated=excluded.updated,stub_json=excluded.stub_json',
                    (tid, visitor, title, blob, upd, stub_blob),
                )
                if visitor is None:
                    c.execute('DELETE FROM topics WHERE visitor IS NULL AND id NOT IN (SELECT id FROM topics WHERE visitor IS NULL ORDER BY updated DESC LIMIT 60)')
                else:
                    c.execute('DELETE FROM topics WHERE visitor=? AND id NOT IN (SELECT id FROM topics WHERE visitor=? ORDER BY updated DESC LIMIT 60)', (visitor, visitor))
                db_runtime.mark_write_hint('topic_save', '', visitor or '__owner__')
                out = {'ok': True, 'id': tid}
            elif p == '/api/topics/delete' and self.command == 'POST':
                tid = s(d.get('id'), 80)
                if tid:
                    if visitor is None: c.execute('DELETE FROM topics WHERE id=? AND visitor IS NULL', (tid,))
                    else: c.execute('DELETE FROM topics WHERE id=? AND visitor=?', (tid, visitor))
                db_runtime.mark_write_hint('topic_delete', '', visitor or '__owner__')
                out = {'ok': True}
            elif p == '/api/devices/link' and self.command == 'POST':
                token = secrets.token_urlsafe(36)
                exp = now() + 600
                c.execute('DELETE FROM activations WHERE expiry<=?', (now(),))
                c.execute('INSERT INTO activations VALUES(?,?)', (digest(token), exp))
                base_url = PUBLIC_ORIGIN if not PREFIX else (ORIGIN + PREFIX)
                out = {'url': base_url + '/#activate=' + token, 'expires_at': exp}
            elif p == '/api/pair/approve' and self.command == 'POST':
                code = s(d.get('code'), 20).replace('-', '').upper()
                r = c.execute('SELECT device,gpu,verifier FROM pairs WHERE code=? AND expiry>? AND approved=0', (code, now())).fetchone()
                if not r: fail(400, '配对码无效或已过期')
                c.execute('UPDATE pairs SET approved=1,code=NULL WHERE verifier=?', (r['verifier'],))
                out = {'ok': True, 'device_id': r['device'], 'gpu': r['gpu']}
            elif p == '/api/draft' and self.command == 'POST':
                if not isinstance(d.get('shots', []), list): fail(400, '分镜有误')
                eng_v = d.get('engine') if d.get('engine') in (*VIDEO_ENGINES, *IMAGE_ENGINES) else 'auto'
                draft = {'kind': 'image' if d.get('kind') == 'image' else 'video', 'engine': eng_v, 'aspect': d.get('aspect') if d.get('aspect') in ('auto', *image_director.SIZES) else 'auto', 'precision': 'quantized', 'audio_mode': d.get('audio_mode') if d.get('audio_mode') in ('auto', 'original', 'continuous') else 'auto', 'quality': d.get('quality') if d.get('quality') in ('fast', 'hd', 'hd_fast', 'standard') else 'hd_fast', 'parent': s(d.get('parent'), 100), 'route': d.get('route') if d.get('route') in ('continuous', 'story', 'dialogue', 'mood') else 'story', 'prompt': s(d.get('prompt'), 8000), 'seconds': d.get('seconds') if type(d.get('seconds')) is int and d['seconds'] in director.ALLOWED_SECONDS else 15, 'shots': [{'prompt': s(i.get('prompt'), 40000), 'seconds': i.get('seconds') if i.get('seconds') in (5, 10, 15) else 15} for i in d.get('shots', [])[:12] if isinstance(i, dict)]}
                c.execute('INSERT INTO drafts VALUES(1,?,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data,updated=excluded.updated', (pack(draft), now()))
                out = {'ok': True}
            elif p == '/api/create' and self.command == 'POST':
                out, wake_flow = self._handle_create(c, d, visitor)
            elif p == '/api/jobs' and self.command == 'POST':
                out, wake_flow = self._handle_jobs_post(c, d, visitor)
            elif p == '/api/cancel' and self.command == 'POST':
                cid = s(d.get('id'), 100)
                if not c.execute("UPDATE jobs SET state='cancelled',message='已取消',updated=? WHERE id=? AND state='queued' AND (? IS NULL OR visitor=?)", (now(), cid, visitor, visitor)).rowcount:
                    fail(409, '仅可取消仍在队列的任务')
                db_runtime.mark_write_hint('job_cancelled', cid, visitor or '__owner__')
                out = {'ok': True}
            elif p == '/api/logout' and self.command == 'POST':
                c.execute('DELETE FROM sessions WHERE digest=?', (self.session(c),))
                out = {'ok': True}
            else:
                fail(404, '无此接口')
        if wake_flow: db_runtime.notify_wake(DATA, 'flow')
        self.send(200, out, hdr=extra_hdr)

    def _handle_create(self, c, d, visitor):
        retry = d.get('retry_image')
        if 'retry_image' in d:
            d = flow_retry.image_request(c, d, visitor, now(), fail)
        kind = d.get('kind', 'video')
        aspect = d.get('aspect', 'landscape')
        valid_aspects = ('auto', *image_director.SIZES, *(FLOW_IMAGE_ASPECTS if kind == 'image' else FLOW_VIDEO_ASPECTS))
        if kind not in ('video', 'image') or aspect not in valid_aspects: fail(400, '无效的创作类型或画幅')
        if kind == 'video' and d.get('precision') not in (None, 'quantized'): fail(400, '视频生成仅使用量化版模型')
        engine = d.get('engine') or 'auto'
        if engine not in (IMAGE_ENGINES if kind == 'image' else VIDEO_ENGINES): fail(400, '无效的生成引擎')
        mode = 'image-bf16' if kind == 'image' else 'quantized'
        brief = s(d.get('prompt'), 8000)
        req = s(d.get('request_id'), 100)
        parent = s(d.get('parent'), 100) or None
        if kind == 'image' and parent: fail(400, '图片不支持视频续拍')
        raw_shots = d.get('shots') if kind == 'video' and isinstance(d.get('shots'), list) and len(d.get('shots')) > 0 else None
        custom_shots = None
        if raw_shots is not None:
            if parent: fail(400, '续拍暂不支持自定义分镜表')
            if not 1 <= len(raw_shots) <= 12: fail(400, '自定义分镜支持 1 至 12 个镜头。')
            custom_shots = []
            for item in raw_shots:
                if not isinstance(item, dict): fail(400, '分镜格式有误')
                sp = s(item.get('prompt'), 40000)
                ss = item.get('seconds')
                if not sp or type(ss) is not int or not 3 <= ss <= 15: fail(400, '每镜需填写提示词，时长为 3 至 15 秒。')
                sh = {'prompt': sp, 'seconds': ss}
                if s(item.get('h3_prompt'), 40000): sh['h3_prompt'] = s(item.get('h3_prompt'), 40000)
                if custom_shots and item.get('cut') is True: sh['cut'] = True
                sf = s(item.get('frame'), 32) or None
                ef = s(item.get('end_frame'), 32) or None
                sr = [v for x in item['refs'][:9] if (v := s(x, 32))] if isinstance(item.get('refs'), list) else []
                if ef and not sf: fail(400, '尾帧图必须配合首帧图一起使用')
                if ef and ss > 10: fail(400, '首尾帧桥接镜头单镜最长 10 秒')
                if sf and sr: fail(400, '单镜首帧图与参考图不能同时使用')
                if len(sr) > 7 or not all(_ref_allowed(c, x, visitor) for x in [sf, ef, *sr] if x): fail(400, '分镜参考图无效或已过期，请重新上传')
                if sf: sh['frame'] = sf
                if ef: sh['end_frame'] = ef
                if sr: sh['refs'] = sr
                custom_shots.append(sh)
            sec = sum(x['seconds'] for x in custom_shots)
            if not 3 <= sec <= 120: fail(400, '分镜总时长需在 3 至 120 秒之间。')
            if not brief: brief = custom_shots[0]['prompt'][:200]
        else:
            sec = 0 if kind == 'image' else d.get('seconds')
        raw_am = 'original' if kind == 'image' else (d.get('audio_mode') or ('no_vo' if d.get('include_vo') is False else None))
        raw_q = 'standard' if kind == 'image' else d.get('quality')
        if raw_am is not None and raw_am not in ('auto', 'original', 'continuous', 'no_vo'): fail(400, '无效的声音设置')
        if raw_q is not None and raw_q not in ('auto', 'standard', 'fast', 'hd', 'hd_fast'): fail(400, '无效生成模式')
        explicit_q = None if raw_q in (None, 'auto') else raw_q
        if not brief or type(sec) is not int or not (sec == 0 if kind == 'image' else (3 <= sec <= 120 if custom_shots else sec in director.ALLOWED_SECONDS)) or not re.fullmatch(r'[a-zA-Z0-9-]{16,100}', req):
            fail(400, '请输入创意，并选择 10 至 120 秒（5 秒一档）。')
        r = c.execute('SELECT * FROM jobs WHERE request=?', (req,)).fetchone()
        if r and visitor and r['visitor'] != visitor: fail(409, '请求编号不可用。')
        rl = [v for x in d['refs'][:9] if (v := s(x, 32))] if isinstance(d.get('refs'), list) else []
        resident = False
        if kind == 'image': engine = image_routing.resolve(DATA, engine, rl, r, fail)
        else: engine, resident = guest_video.select(DATA, visitor, r, engine, mode, fail)
        if r and ((r['precision'] or 'quantized') != mode or (r['engine'] or 'auto') != engine or r['brief'] != brief or r['seconds'] != sec or r['parent'] != parent or (aspect != 'auto' and r['aspect'] != aspect) or (raw_am is not None and (r['audio_mode'] or 'auto') != raw_am) or (explicit_q is not None and r['state'] == 'planning' and r['quality'] != explicit_q)):
            fail(409, '同一请求编号的内容不同')
        if not r:
            if c.execute("SELECT COUNT(*) FROM jobs WHERE state IN ('planning','queued','running')").fetchone()[0] >= MAX_PENDING: fail(429, '队列已满，请稍后再试')
            if visitor:
                _throttle(c, 'public', self.headers.get('X-Real-IP') or self.client_address[0], MAX_IP_SUBMISSIONS, '本小时提交较多，请稍后再试。')
                if c.execute("SELECT COUNT(*) FROM jobs WHERE visitor=? AND state IN ('planning','queued','running')", (visitor,)).fetchone()[0] >= MAX_VISITOR_PENDING:
                    fail(429, f'已有 {MAX_VISITOR_PENDING} 个任务等待或生成，请等任务完成后再提交。')
            frame = s(d.get('frame'), 32) or None
            if frame or rl:
                if parent: fail(400, '续拍暂不支持参考图')
                if frame and (kind == 'image' or rl): fail(400, '首帧图只用于视频，且不能与参考图同时使用')
                if len(rl) > (7 if (kind == 'video' or engine in ('flow', *image_routing.PINNED)) else 4) or not all(_ref_allowed(c, x, visitor) for x in [frame, *rl] if x): fail(400, '参考图无效或已过期，请重新上传')
            has_shot_refs = bool(custom_shots and any(sh.get('frame') or sh.get('end_frame') or sh.get('refs') for sh in custom_shots))
            has_end_frame = bool(custom_shots and any(sh.get('end_frame') for sh in custom_shots))
            if kind == 'video' and engine == 'api' and has_end_frame: fail(400, '首尾帧桥接需要 Google Flow 服务，请改选「自动」或 Flow。')
            if kind == 'video' and engine == 'h3' and (frame or rl or has_shot_refs): fail(400, '参考图不支持 H3 GPU，请改选「自动」、Flow 或 Gemini API。')
            if resident: guest_video.check_refs(c, visitor, rl, frame, custom_shots, fail)
            rd = 'flow' if resident else pick_renderer(c, kind, visitor, parent, engine)
            fs = flow_state(c)
            max_shot_refs = max((len(sh.get('refs') or []) for sh in (custom_shots or [])), default=0)
            if kind == 'video' and max(len(rl), max_shot_refs) > 6 and rd == 'flow' and not resident and (engine == 'api' or not fs['online']): fail(400, 'Gemini 视频 API 最多支持 6 张参考图')
            if (frame or rl or has_shot_refs) and rd != 'flow': fail(503, '参考图需要 Flow 或 Gemini API 服务，当前不可用，请稍后重试。')
            note = (flow_reason(c) + '，已自动改用 H3 GPU 生成') if kind == 'video' and engine == 'auto' and rd == 'h3' and not parent and flow_reason(c) else None
            prompt = brief
            total = sec
            if parent:
                prior = c.execute('SELECT * FROM jobs WHERE id=? AND (? IS NULL OR visitor=?)', (parent, visitor, visitor)).fetchone()
                if not prior: fail(404, '上一版记录不存在')
                if prior['precision'] == 'image-bf16': fail(400, '图片不能作为续拍原片')
                if prior['state'] != 'done' or not media.ready(DATA, prior, KEYS): fail(409, '原片尚未就绪，请在成片同步后续拍。')
                total = (prior['total_seconds'] or prior['seconds']) + sec
                prompt = '仅编排原片之后新增的 ' + str(sec) + ' 秒。第一镜从原片最后一帧继续，保持角色、机位和画幅。原片背景：' + prior['prompt'][-3000:] + '。接下来发生：' + brief
            jid = uuid.uuid4().hex
            req_ip = self.headers.get('X-Real-IP') or self.client_address[0]
            job_slug = media.sanitize_slug(s(d.get('slug'), 80)) or None
            silent_arch = 1 if (visitor is None and d.get('archived') is True) else 0
            state_v, route_v, shots_v, msg_v, eff_asp = 'planning', None, '[]', '已收到创意，等待编排', aspect
            eff_q, eff_am = explicit_q, raw_am
            # Explicit Flow bypasses metered planning. Preserve supplied shots, frame and references.
            if engine == 'flow' and kind == 'video' and not custom_shots:
                custom_shots = [{'prompt': brief, 'seconds': n} for n in director.flow_split(sec)]
            if kind == 'image' and (rl or d.get('direct') is True or engine in ('flow', 'vertex', *image_routing.PINNED)):
                eff_asp = aspect if aspect in (*image_director.SIZES, *FLOW_IMAGE_ASPECTS) else ('portrait' if re.search(r'9:16|3:4|竖屏|竖图|竖版|抖音|小红书|portrait', brief, re.I) else ('square' if re.search(r'1:1|方图|方形|square', brief, re.I) else 'landscape'))
                msg_v = '等待 ' + ({**image_routing.LABELS, 'vertex': 'Vertex AI', 'gemini': 'Gemini API', 'openai': 'OpenAI', 'flow': 'Flow'}.get(engine, 'OpenAI' if fs['image_openai'] else 'Gemini API' if fs['image_gemini'] else 'Flow')) + ' 生成'
                img_shot = {'prompt': brief, 'h3_prompt': brief, 'seconds': 0}
                if engine == 'flow':
                    img_shot['model'] = strict_flow.IMAGE_MODEL
                state_v, route_v, shots_v = 'queued', 'image', pack([img_shot])
            elif custom_shots:
                if frame and custom_shots[0].get('refs'): fail(400, '单镜首帧图与参考图不能同时使用')
                if frame and not custom_shots[0].get('frame'): custom_shots[0]['frame'] = frame
                if rl:
                    for sh in custom_shots:
                        if not sh.get('frame') and not sh.get('refs'): sh['refs'] = list(rl)
                msg_v = '分镜已就绪，等待 ' + ('Gemini API' if engine == 'api' else 'Flow' if rd == 'flow' else 'H3 GPU')
                state_v, route_v, shots_v = 'queued', 'story', pack(custom_shots)
                eff_q = eff_q or 'hd_fast'
                eff_am = eff_am or 'auto'
            t_now = now()
            c.execute(
                """INSERT INTO jobs(precision,visitor,client_ip,id,request,parent,brief,prompt,seconds,total_seconds,
                   state,progress,shots,message,created,updated,audio_mode,quality,route,aspect,renderer,engine,note,frame,refs,slug,archived,strict_flow,guest_flow)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,0,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (mode, visitor, req_ip, jid, req, parent, brief, prompt, sec, total, state_v, shots_v, msg_v, t_now, t_now, eff_am, eff_q, route_v, eff_asp, rd, engine, note, frame, pack(rl) if rl else None, job_slug, silent_arch, int(engine == 'flow'), int(resident)),
            )
            media_returns.bind(self, c, d, jid, visitor, retry)
            db_runtime.mark_write_hint('job_created', jid, visitor or '__owner__')
            r = c.execute('SELECT * FROM jobs WHERE id=?', (jid,)).fetchone()
        plan_wake.set()
        slug_wake.set()
        return {'job': {**jobrow(r, c=c), **strict_flow.receipt(c, r)}}, (r['state'] == 'queued' and r['renderer'] == 'flow')

    def _handle_jobs_post(self, c, d, visitor):
        mode = precision(d)
        engine = d.get('engine') or 'auto'
        if engine not in VIDEO_ENGINES: fail(400, '无效的视频生成引擎')
        if mode != 'quantized' and engine == 'flow': fail(400, '指定 Flow 不支持此精度')
        quality = d.get('quality', 'hd' if mode == 'bf16' else 'standard')
        if mode == 'bf16' and quality != 'hd': fail(400, 'BF16 使用原始 768p 配置')
        audio_mode = d.get('audio_mode', 'original')
        if audio_mode not in ('original', 'auto', 'continuous'): fail(400, '无效的声音设置')
        if quality not in ('standard', 'fast', 'hd', 'hd_fast'): fail(400, '无效生成模式')
        prompt, shots, sec = project_data(d)
        req = s(d.get('request_id'), 100)
        if not re.fullmatch(r'[a-zA-Z0-9-]{16,100}', req): fail(400, '请求编号无效')
        parent = s(d.get('parent'), 100) or None
        brief = prompt
        if parent:
            source = c.execute('SELECT prompt FROM jobs WHERE id=? AND (? IS NULL OR visitor=?)', (parent, visitor, visitor)).fetchone()
            if source is None: fail(404, '上一版记录不存在')
            prompt = '上一版创意：' + source['prompt'][-3600:] + '。本次修改，以本轮要求为准：' + brief
        r = c.execute('SELECT * FROM jobs WHERE request=?', (req,)).fetchone()
        if r and visitor and r['visitor'] != visitor: fail(409, '请求编号不可用。')
        engine, resident = guest_video.select(DATA, visitor, r, engine, mode, fail)
        if resident and not r and any(sh['seconds'] < 3 for sh in shots): fail(400, 'Flow 每镜至少需要 3 秒，请调整分镜时长。')
        if r and ((r['precision'] or 'quantized') != mode or (r['engine'] or 'auto') != engine or (r['audio_mode'] or 'original') != audio_mode or (r['quality'] or 'standard') != quality or r['parent'] != parent or r['prompt'] != prompt or json.loads(r['shots']) != shots or r['seconds'] != sec):
            fail(409, '同一请求编号的内容不同')
        if not r:
            if c.execute("SELECT count(*) FROM jobs WHERE state IN ('planning','queued','running')").fetchone()[0] >= MAX_PENDING: fail(429, '队列已满，请稍后再试')
            if visitor:
                _throttle(c, 'public', self.headers.get('X-Real-IP') or self.client_address[0], MAX_IP_SUBMISSIONS, '本小时提交较多，请稍后再试。')
                if c.execute("SELECT COUNT(*) FROM jobs WHERE visitor=? AND state IN ('planning','queued','running')", (visitor,)).fetchone()[0] >= MAX_VISITOR_PENDING:
                    fail(429, f'已有 {MAX_VISITOR_PENDING} 个任务等待或生成，请等任务完成后再提交。')
            jid = uuid.uuid4().hex
            rd = 'flow' if resident else pick_renderer(c, 'video', visitor, parent, engine) if mode == 'quantized' else 'h3'
            req_ip = self.headers.get('X-Real-IP') or self.client_address[0]
            job_slug = media.sanitize_slug(s(d.get('slug'), 80)) or None
            t_now = now()
            c.execute(
                """INSERT INTO jobs(id,visitor,client_ip,request,prompt,shots,seconds,state,progress,message,created,updated,
                   parent,brief,quality,audio_mode,precision,renderer,engine,slug,strict_flow,guest_flow)
                   VALUES(?,?,?,?,?,?,?,'queued',0,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (jid, visitor, req_ip, req, prompt, pack(shots), sec, '已保存，等待 ' + ('Gemini API' if engine == 'api' else 'Flow' if rd == 'flow' else 'GPU'), t_now, t_now, parent, brief, quality, audio_mode, mode, rd, engine, job_slug, int(engine == 'flow'), int(resident)),
            )
            media_returns.bind(self, c, d, jid, visitor)
            db_runtime.mark_write_hint('job_created', jid, visitor or '__owner__')
            r = c.execute('SELECT * FROM jobs WHERE id=?', (jid,)).fetchone()
        slug_wake.set()
        return {'job': {**jobrow(r, c=c), **strict_flow.receipt(c, r)}}, (r['state'] == 'queued' and r['renderer'] == 'flow')

    def handle_req(self):
        try: self.dispatch()
        except Problem as e:
            if self.path.startswith('/api/') and not (e.code == 404 and str(e) == '无此接口'):
                print(f'api {e.code} {self.command} {self.path.split("?", 1)[0]} {str(e)[:100]}', flush=True)
            self.send(e.code, {'error': str(e)})
        except (ValueError, TypeError, UnicodeError): self.send(400, {'error': '请求内容有误'})
        except (ConnectionResetError, BrokenPipeError, TimeoutError): self.close_connection = True
        except Exception as e:
            print('request failed:', type(e).__name__, flush=True)
            self.send(500, {'error': '暂时无法处理'})

    do_GET = do_POST = do_HEAD = do_PUT = handle_req

StudioHTTPServer = http_transport.StudioHTTPServer

if __name__ == '__main__':
    import signal, imgapi
    imgapi.hold_keys()
    setup()
    bg_workers.start_all(sys.modules[__name__])
    srv = StudioHTTPServer(('127.0.0.1', PORT), Handler)
    _shutting = [False]
    def _stop(*_):
        if not _shutting[0]:
            _shutting[0] = True
            threading.Thread(target=srv.shutdown, daemon=True).start()
    for sig in (signal.SIGTERM, signal.SIGINT): signal.signal(sig, _stop)
    srv.serve_forever()
    srv.server_close()
