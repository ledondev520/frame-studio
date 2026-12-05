#!/usr/bin/env python3
"""Google Flow renderer for videos and images, run as its own process (never inside the web service).

The browser and the owner's Google session live here, not in server.py. It claims renderer='flow' jobs from the shared SQLite and
renders them with gflow-cli: one billed Flow clip per video shot (each kept as a checkpoint, so a crash never re-bills a
finished shot) stitched by ffmpeg, or one Nano Banana image. The result goes to media.py; everything after is the normal pipeline.

Sign-in state is internal: this process keeps a persistent gflow profile, renews it (`gflow auth renew`, free, no browser
prompt) and reports it in flow_status / GET /api/health. Flow jobs are only claimed, and the site only offers Flow, while a
verified session exists. The one human step is the Google sign-in:  python3 flow_worker.py login

Service:      xvfb-run -a python3 flow_worker.py      (deploy/h3-flow.service)
Quote only:   python3 flow_worker.py quote [seconds] [t2v|i2v|r2v]   (free: cap 0 refuses before anything is submitted)
"""
import hashlib, json, os, re, secrets, shutil, signal, subprocess, sys, threading, time
from concurrent.futures import ThreadPoolExecutor, wait
from pathlib import Path
import checkpoints, db_runtime, director, flow_pacing, flow_parallel, imgapi, media, refine, refs, server, usage_ledger, videoapi

_venv = Path('/opt/h3-studio/flow-venv/bin/gflow')
BIN = os.environ.get('H3_FLOW_BIN') or (str(_venv) if _venv.is_file() else 'gflow')   # deploy/install-flow.sh puts it in the venv
MODEL = os.environ.get('H3_FLOW_MODEL', 'omni-1.2-flash')           # video, fixed by config, never a user choice
RESOLUTION = os.environ.get('H3_FLOW_RESOLUTION', '720p')             # the credit estimate (director.flow_credits) is for 720p
IMAGE_MODEL = os.environ.get('H3_FLOW_IMAGE_MODEL', 'nano2.1')     # Nano Banana 2.1
BROWSERS = os.environ.get('PLAYWRIGHT_BROWSERS_PATH', '/opt/h3-studio/flow-browsers')   # bundled Chromium, installed by deploy/install-flow.sh
HOME = os.environ.get('H3_FLOW_HOME', '/var/lib/h3-flow')          # GFLOW_CLI_HOME: the persistent Google session lives here
PROFILE = os.environ.get('H3_FLOW_PROFILE', 'studio')
PROFILES_ENV = os.environ.get('H3_FLOW_PROFILES', '').strip()
API_WORKERS = max(1, int(os.environ.get('H3_FLOW_API_WORKERS', '12')))
VIDEO_API_MAX = max(1, int(os.environ.get('H3_FLOW_VIDEO_API_MAX', '8')))
VIDEO_API_RPM = max(0, int(os.environ.get('H3_VIDEO_API_RPM', '8')))
OVERFLOW_IMAGE = os.environ.get('H3_FLOW_OVERFLOW_IMAGE', '1') != '0'
OVERFLOW_VIDEO = os.environ.get('H3_FLOW_OVERFLOW_VIDEO', '1') != '0'
FLOW_VIDEO_ONLY = os.environ.get('H3_FLOW_VIDEO_ONLY', '1') != '0'
FLOW_COOLDOWN_OVERFLOW = os.environ.get('H3_FLOW_COOLDOWN_OVERFLOW', '1') != '0'
PACER = flow_pacing.FlowPacer()
_cap = os.environ.get('H3_FLOW_MAX_CREDITS_PER_CLIP', '100')
CAP = int(_cap) if _cap.isdigit() else 0      # per-video-clip ceiling, enforced by gflow against Flow's own quote; 0 = refuse to render video
CLIP_TIMEOUT = int(os.environ.get('H3_FLOW_CLIP_TIMEOUT', '900'))
USER = 'h3-studio'
WID = 'flow:google'
MAX_TRIES = 4                                  # claims per job; a crash loop must not keep re-billing
MAX_RATE_RETRIES = 10                          # confirmed pre-charge 429/5xx tail-requeues before giving up
LENGTHS = {'omni-1.2-flash': range(3, 16), 'omni-1.2': range(3, 16), 'omni-flash': (4, 6, 8, 10)}  # others (Veo): 4/6/8
NAMES = {'omni-1.2-flash': 'Omni 1.2 Flash', 'omni-1.2': 'Omni 1.2', 'omni-flash': 'Omni Flash', 'nano2.1': 'Nano Banana 2.1', 'nano2': 'Nano Banana 2.1', 'nano-pro': 'Nano Banana Pro'}
VIDEO_NAME, IMAGE_NAME = (f'Flow {NAMES.get(m, m)}' for m in (MODEL, IMAGE_MODEL))   # what the site displays; never a choice
RATIOS = {'square': '1:1', 'landscape': '4:3', 'portrait': '3:4', '1:1': '1:1', '4:3': '4:3', '3:4': '3:4', '16:9': '16:9', '9:16': '9:16'}
AUTH_EVERY, SIGNED_OUT_EVERY = 600, 30        # seconds between session probes (a probe is a cookie check: no browser, no credits)
CREDITS_EVERY, CREDITS_RETRY = 600, 300       # seconds between free Flow credit balance refreshes
RENEW_EVERY, RENEW_RETRY = 6 * 3600, 1800     # healthy sessions are refreshed this often; a failing one is retried this often
RETRY_DELAY = 30                               # seconds x attempt, only for failures gflow itself marks charged: no
RELEASE = Path(sys.argv[0]).resolve().parent

_api_state_lock = threading.Lock()
_api_cooldown = {'video': 0.0, 'image': 0.0}
_api_streak = {'video': 0, 'image': 0}
_video_next_launch = 0.0
_video_api_inflight = 0
_api_active = 0
_rate_retries = {}
_stopping = threading.Event()

def _note_api_backoff(kind, code=429, retry_after=0):
    with _api_state_lock:
        _api_streak[kind] = _api_streak.get(kind, 0) + 1
        streak = _api_streak[kind]
        if retry_after > 0:
            delay = min(120, int(retry_after))
        elif code == 429:
            delay = min(90, 20 * streak) if kind == 'video' else min(60, 10 * streak)
        else:
            delay = min(30, 8 * streak)
        _api_cooldown[kind] = max(_api_cooldown.get(kind, 0.0), time.monotonic() + delay)
        return delay

def _note_api_ok(kind):
    with _api_state_lock:
        _api_streak[kind] = 0
        _api_cooldown[kind] = 0.0

def _api_cooling(kind):
    with _api_state_lock:
        return time.monotonic() < _api_cooldown.get(kind, 0.0)

def _pace_video_api(job):
    """Smooth video API submission spacing to stay within Tier-1 RPM (scales with configured Vertex/Gemini slots)."""
    global _video_next_launch
    if VIDEO_API_RPM <= 0: return
    key_n = max(1, len(imgapi.gemini_keys()) + len(imgapi.vertex_video_slots()))
    interval = 60.0 / max(1, VIDEO_API_RPM * key_n)
    with _api_state_lock:
        now_m = time.monotonic()
        target = max(now_m, _video_next_launch)
        _video_next_launch = target + interval
        wait_s = target - now_m
    next_beat = time.monotonic() + 10.0
    while wait_s > 0:
        step = min(wait_s, 1.0)
        if _stopping.is_set() or _stopping.wait(step): raise SystemExit(0)
        wait_s -= step
        if wait_s > 0 and time.monotonic() >= next_beat:
            beat(job); next_beat = time.monotonic() + 10.0

class LeaseLost(Exception): pass
class ClipError(Exception):
    def __init__(self, msg, requeue=False, pre_charge=False, auth_lost=False, retry_after=0, profile=None, home=None, failover=False):
        super().__init__(msg)
        self.requeue, self.pre_charge, self.auth_lost, self.retry_after = requeue, pre_charge, auth_lost, retry_after
        self.profile, self.home, self.failover = profile, home, failover

class FlowUnavailable(ClipError):
    """Flow confirmed a service failure before charging this shot."""
    def __init__(self, msg, requeue=False, profile=None, home=None):
        super().__init__(msg, requeue=requeue, pre_charge=True, auth_lost=requeue, profile=profile, home=home)

class FlowWafRefusal(ClipError):
    """Flow refused submit with UNUSUAL_ACTIVITY; triggers slot cooldown without invalidating login."""
    def __init__(self, msg, pre_charge=True, profile=None, home=None):
        super().__init__(msg, requeue=False, pre_charge=pre_charge, auth_lost=False, profile=profile, home=home, failover=pre_charge)

class ClipDeliveryError(ClipError):
    """A generated clip exists in Flow; do not submit another render."""

def clip_len(sec):
    return min(LENGTHS.get(MODEL, (4, 6, 8)), key=lambda x: (abs(x - sec), -x))

def job_engine(job):
    return (job['engine'] if 'engine' in job.keys() else None) or 'auto'

def beat(job=None, pct=None, msg=None):
    """Heartbeat for the site and, while a job runs, its lease. Raises LeaseLost if the web service re-queued the job."""
    t = server.now()
    with server.db() as c:
        c.execute("INSERT INTO flow_status(id,seen,auth,model,image_model,cap,video_api,image_gemini,image_openai) VALUES(1,?,0,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET seen=excluded.seen,model=excluded.model,image_model=excluded.image_model,cap=excluded.cap,video_api=excluded.video_api,image_gemini=excluded.image_gemini,image_openai=excluded.image_openai",
                  (t, VIDEO_NAME, IMAGE_NAME, CAP, int(videoapi.available()), int(bool(imgapi.has_vertex_image() or imgapi.gemini_key())), int(bool(imgapi.openai_keys()))))
        if job and not c.execute("UPDATE jobs SET deadline=?,updated=?,progress=CASE WHEN ? IS NULL THEN progress ELSE MAX(COALESCE(progress,0), ?) END,message=COALESCE(?,message) WHERE id=? AND lease=? AND state='running'",
                                 (t + 900, t, pct, pct, msg, job['id'], job['lease'])).rowcount:
            raise LeaseLost()

def set_auth(ok, msg=''):
    with server.db() as c:
        c.execute('UPDATE flow_status SET auth=?,message=? WHERE id=1', (int(ok), msg[:200]))

def set_credits(amount):
    with server.db() as c:
        c.execute('UPDATE flow_status SET credits=?,credits_seen=? WHERE id=1', (int(amount), server.now()))

_parse_credits = flow_pacing.parse_credits

def check_credits(profile=None, home=None, update_db=True):
    """Read Flow's current credit balance via gflow (spends nothing) and persist it for the studio UI."""
    prof = profile or PROFILE
    for extra in (['--json'], []):
        try:
            code, out, err = run(['credits', 'user', '--profile', prof, *extra], limit=120, home=home)
        except ClipError:
            return None
        if code == 11: return None
        if code == 0:
            val = _parse_credits(out)
            if val is None: val = _parse_credits(err)
            if val is not None:
                if update_db: set_credits(val)
                return val
    return None

def env(home=None):
    return {**({'PLAYWRIGHT_BROWSERS_PATH': BROWSERS} if os.path.isdir(BROWSERS) else {}), **{k: v for k, v in os.environ.items() if k not in imgapi.SECRETS}, 'GFLOW_CLI_HOME': home or HOME, 'GFLOW_CLI_TELEMETRY': '0', 'DO_NOT_TRACK': '1'}

def run(args, job=None, limit=CLIP_TIMEOUT, home=None):
    """gflow in its own process group (it spawns the browser): heartbeat while waiting, kill the whole group on timeout/stop."""
    if _stopping.is_set(): raise SystemExit(0)
    p = subprocess.Popen([BIN, *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env(home), start_new_session=True)
    end, next_beat = time.monotonic() + limit, time.monotonic() + 20.0
    try:
        while True:
            if _stopping.is_set(): raise SystemExit(0)
            try:
                out, err = p.communicate(timeout=min(0.5, max(0.05, end - time.monotonic())))
                return p.returncode, out, err
            except subprocess.TimeoutExpired:
                now_m = time.monotonic()
                if _stopping.is_set(): raise SystemExit(0)
                if now_m >= next_beat: beat(job); next_beat = now_m + 20.0
                if now_m > end:
                    raise ClipDeliveryError('Flow 调用超时；可能已扣除积分，请先到 Flow 项目中核对再重新提交')
    finally:
        db_runtime.terminate_process_group(p)

def envelope(out):
    """The error members of gflow's --json output; anything unreadable counts as 'may have been billed'."""
    try:
        d = json.loads(out)
    except ValueError:
        d = {}
    e = d.get('error') if isinstance(d, dict) and isinstance(d.get('error'), dict) else d
    return e if isinstance(e, dict) else {}

def clip_args(sec, aspect, out, cap, frame=None, refs=(), profile=None, end_frame=None):
    """t2v by default; i2v from a first frame (+ optional end_frame <=10s); r2v from reference images (up to 7)."""
    a = ['video', 'i2v' if frame else 'r2v' if refs else 't2v']
    if frame:
        a += ['--initial-frame', str(frame)]
        if end_frame: a += ['--end-frame', str(end_frame)]
    else:
        for r in refs: a += ['--ref', str(r)]
    dur = min(clip_len(sec), 10) if (frame and end_frame) else clip_len(sec)
    return a + ['--model', MODEL, '--duration', str(dur), '--resolution', RESOLUTION, '--aspect', aspect, '--max-credits', str(cap), '--out-dir', str(out.parent), '--out-file', str(out), '--json', '--profile', profile or PROFILE]

def image_args(aspect, out, refs=(), profile=None, model=None):
    """t2i from text; i2i when reference images are given (each --ref is a local path, uploaded by gflow)."""
    a = ['image', 'i2i' if refs else 't2i']
    for r in refs: a += ['--ref', str(r)]
    return a + ['--model', model or IMAGE_MODEL, '--aspect', aspect, '-n', '1', '--out-file', str(out), '--json', '--profile', profile or PROFILE]

def recover_clip(job, media_id, out, profile=None, home=None):
    if not isinstance(media_id, str) or not re.fullmatch(r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}', media_id):
        raise ClipDeliveryError('Flow 已生成视频，但没有返回可用于取回原片的媒体编号')
    try:
        rc, _, _ = run(['data', 'download', media_id, '--out', str(out.parent), '--profile', profile or PROFILE, '--json'], job, home=home)
        recovered = out.parent / (media_id + '.mp4')
        if rc == 0:
            with recovered.open('rb') as stream:
                if media.video_file(stream, recovered.stat().st_size):
                    recovered.replace(out)
                    return out
    except (OSError, ClipError) as exc:
        raise ClipDeliveryError(f'Flow 已生成视频，原片取回失败；媒体编号 {media_id}') from exc
    raise ClipDeliveryError(f'Flow 已生成视频，原片取回失败；媒体编号 {media_id}')

def render(job, args, out, what, profile=None, home=None):
    # gflow changes the requested image extension to the format returned by Flow.
    outputs = [out, out.with_suffix('.jpg'), out.with_suffix('.jpeg')] if args[0] == 'image' else [out]
    for attempt in range(3):
        if args[0] == 'image':
            for candidate in outputs:
                candidate.unlink(missing_ok=True)
        code, o, err = run(args, job, home=home)
        if code == 0:
            for candidate in outputs:
                if candidate.is_file():
                    PACER.note_call(profile or PROFILE)
                    return candidate
            if args[0] == 'video': raise ClipDeliveryError('Flow 已结束但没有交付视频文件，请核对原片')
            raise ClipError(f'Flow {what}已结束，但没有找到输出文件')
        e = envelope(o)
        charged, nxt = e.get('charged', 'maybe'), e.get('next_action', 'none')
        why = imgapi.scrub(str(e.get('detail') or e.get('title') or err.strip()[-160:] or '未知错误'))[:200]
        if flow_pacing.is_waf_refusal(code, e, why):
            delay = PACER.note_waf(profile or PROFILE)
            print(f'flow waf cooldown slot={profile or PROFILE} delay={int(delay)}s detail={why[:120]}', flush=True)
            db_runtime.notify_wake(server.DATA, 'flow')
            if args[0] == 'video' and charged != 'no':
                raise ClipDeliveryError(f'Flow 结果待核对（扣费状态 {charged}）：{why}')
            raise FlowWafRefusal(f'Flow 触发风控进入冷却（{max(1, int(delay // 60))} 分钟，扣费状态 {charged}）：{why}', pre_charge=(charged == 'no'), profile=profile, home=home)
        if args[0] == 'video' and e.get('type') == 'https://gflow-cli.dev/errors/media-download' and charged == 'yes':
            return recover_clip(job, e.get('operation_id'), out, profile=profile, home=home)
        if args[0] == 'video' and e.get('type') == 'https://gflow-cli.dev/errors/content-policy':
            raise ClipDeliveryError(f'Flow 拒绝了这段内容：{why}')
        if args[0] == 'video' and e.get('generation_status') == 'MEDIA_GENERATION_STATUS_FAILED':
            # Technical terminal failures and migrated-host numeric statuses (flow.google.com omits failure_reasons)
            # are confirmed failed clips, eligible for single-shot API fallback on engine='auto'.
            reasons = [str(r).strip() for r in (e.get('failure_reasons') or [e.get('error_message') or '']) if str(r).strip()]
            detail = imgapi.scrub(', '.join(reasons))[:180] or why
            if reasons and all(re.fullmatch(
                r'(?:PUBLIC_ERROR_)?(?:INTERNAL(?:_ERROR)?|BACKEND_ERROR|SERVICE_UNAVAILABLE|RESOURCE_EXHAUSTED|DEADLINE_EXCEEDED)'
                r'|migrated host reported status \d+',
                r, re.I,
            ) for r in reasons):
                raise FlowUnavailable(f'Flow 已确认生成失败（{detail}）', profile=profile, home=home)
            raise ClipDeliveryError(f'Flow 未能生成这个镜头（{detail}），请核对生成记录')
        if code == 45: raise ClipError(f"单镜报价 {e.get('quoted')} 积分，超过上限 {CAP}，未扣积分：{why}", pre_charge=True)
        if code in (3, 8, 12, 14) or nxt == 'reauth':
            if charged == 'no': raise FlowUnavailable('Google Flow 登录已失效，服务端正在恢复，稍后自动重试', requeue=True, profile=profile, home=home)
        elif charged == 'no' and nxt in ('retry', 'retry_after') and attempt < 2:
            time.sleep(RETRY_DELAY * (attempt + 1)); continue
        if args[0] == 'video':
            if charged != 'no':
                raise ClipDeliveryError(f'Flow 结果待核对（扣费状态 {charged}）：{why}')
            if nxt in ('retry', 'retry_after') or code == 31 or e.get('class') in (
                'BrowserEngineUnavailableError', 'VideoModelSelectionError', 'ProfileAccessError', 'ConfigurationError',
            ):
                raise FlowUnavailable(f'Flow 未能生成视频：{why}', profile=profile, home=home)
            raise ClipError(f'Flow {what}失败（退出码 {code}，扣费状态 {charged}）：{why}', pre_charge=True, failover=flow_pacing.is_precharge_ui_fail(code, charged, why))
        # Never re-run a paid generation that might already be billed.
        raise ClipError(f'Flow {what}失败（退出码 {code}，扣费状态 {charged}）：{why}', pre_charge=(charged == 'no'), failover=flow_pacing.is_precharge_ui_fail(code, charged, why))

def ref_files(ids):
    """Uploaded reference ids -> files. A purged or missing file is an error, never a silent fall back to text-only."""
    out = [refs.path(server.DATA, i) for i in ids or []]
    if not all(out): raise ClipError('参考图文件已过期，请重新上传后再提交')
    return out

def api_shots(c, jid, spec):
    return {r[0] for r in c.execute('SELECT shot FROM video_api_attempts WHERE job=? AND spec=?', (jid, spec))}

def _record_usage(job, **kw):
    try:
        cols = job.keys() if hasattr(job, 'keys') else ()
        with server.db() as c:
            usage_ledger.record(
                c,
                job_id=job['id'],
                visitor=job['visitor'] if 'visitor' in cols else None,
                client_ip=job['client_ip'] if 'client_ip' in cols else None,
                user_id=job['user_id'] if 'user_id' in cols else None,
                **kw,
            )
    except Exception:
        pass

def render_clip(job, ix, spec, shot, out, aspect, frame=None, profile=None, home=None, force_api=False, overflow_reason=''):
    eng = job_engine(job)
    if frame is None and shot.get('frame'): frame = ref_files([shot['frame']])[0]
    end_frame = ref_files([shot['end_frame']])[0] if (frame and shot.get('end_frame')) else None
    references = [] if frame else ref_files(shot.get('refs'))
    def call_api(flow_why='', parallel_note=''):
        with server.ro_db() as c:
            if ix in api_shots(c, job['id'], spec):
                raise ClipDeliveryError('此镜已有 Gemini API 提交记录，请核对结果后再生成')
        if not videoapi.available():
            raise ClipError('未配置 Vertex / Gemini 视频 API', pre_charge=True)
        # Commit the reservation under the current lease before the single billed POST.
        api_name = videoapi.VERTEX_NAME if imgapi.has_vertex_video() else videoapi.NAME
        api_short = 'Vertex AI' if imgapi.has_vertex_video() else 'Gemini API'
        msg = parallel_note or (f'Flow 不可用，正在通过 {api_short} 生成' if flow_why else f'正在通过 {api_short} 生成')
        note_line = parallel_note or (f'Flow 不可用（{flow_why[:120]}），已自动切换 {api_short} 视频' if flow_why else '')
        with server.db() as c:
            if not c.execute("UPDATE jobs SET gpu=?,message=?,note=CASE WHEN ?='' THEN note ELSE COALESCE(note||char(10),'')||? END WHERE id=? AND lease=? AND state='running'",
                             (api_name, msg, note_line, note_line, job['id'], job['lease'])).rowcount:
                raise LeaseLost()
            if not c.execute('INSERT OR IGNORE INTO video_api_attempts(job,spec,shot) VALUES(?,?,?)',
                             (job['id'], spec, ix)).rowcount:
                raise ClipDeliveryError('此镜已有视频 API 提交记录，请核对结果后再生成')
        try:
            _pace_video_api(job)
            t_vid = time.monotonic()
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(videoapi.render, shot['prompt'], clip_len(shot['seconds']), aspect, RESOLUTION, frame, references, out)
                while not wait([future], timeout=15).done: beat(job)
                uinfo = future.result() or {}
            _note_api_ok('video')
            used_prov = uinfo.get('provider') or 'gemini'
            used_name = uinfo.get('renderer_name') or (videoapi.VERTEX_NAME if used_prov == 'vertex' else videoapi.NAME)
            fb_note = f'Vertex AI 回退 {videoapi.NAME}' if uinfo.get('vertex_fallback') else ''
            with server.db() as c:
                c.execute(
                    "UPDATE jobs SET gpu=?,note=CASE WHEN ?='' THEN note ELSE COALESCE(REPLACE(note,'Vertex AI 视频极速生成','Gemini API 视频极速生成')||char(10),'')||? END WHERE id=? AND lease=? AND state='running'",
                    (used_name, fb_note, fb_note, job['id'], job['lease']),
                )
            el_ms = int((time.monotonic() - t_vid) * 1000)
            print(f'video-api done job={job["id"][:8]} shot={ix} prov={used_prov} key={uinfo.get("key_label") or "primary"} dur={el_ms / 1000:.1f}s', flush=True)
            _record_usage(job, action='render_video', provider=used_prov, model=uinfo.get('model') or videoapi.MODEL,
                          key_label=uinfo.get('key_label') or 'primary', duration_sec=clip_len(shot['seconds']),
                          elapsed_ms=el_ms)
        except imgapi.Failed as exc:
            if exc.code in (400, 401, 403, 404, 429, 500, 502, 503):
                # Confirmed rejected before generation/billing: free the reservation so Flow or a later retry can run this shot.
                with server.db() as c:
                    c.execute('DELETE FROM video_api_attempts WHERE job=? AND spec=? AND shot=?', (job['id'], spec, ix))
                if exc.code in (429, 500, 502, 503):
                    delay = _note_api_backoff('video', exc.code, getattr(exc, 'retry_after', 0))
                    raise ClipError(f'Gemini 视频 API 繁忙（HTTP {exc.code}），已自动排回队尾等待重试', requeue=True, pre_charge=True, auth_lost=False, retry_after=delay) from exc
                if exc.code == 400:
                    raise ClipDeliveryError(f'{api_short} 拒绝了该镜头：{exc}') from exc
                raise ClipError(f'Gemini 视频 API 未受理请求：{exc}', pre_charge=True) from exc
            raise ClipDeliveryError(f'{api_short} 未交付成片，请核对结果：{exc}') from exc
        except imgapi.Unavailable as exc:
            raise ClipError(str(exc), pre_charge=True) from exc
        except LeaseLost:
            raise
        except Exception as exc:
            raise ClipDeliveryError('Gemini 视频 API 提交后中断，请核对结果') from exc

    if eng == 'api' or force_api:
        call_api(parallel_note=overflow_reason if force_api else '')
        return

    with server.ro_db() as c:
        if ix in api_shots(c, job['id'], spec):
            raise ClipDeliveryError('此镜已有 Gemini API 提交记录，请核对结果后再生成')

    try:
        if CAP < 1: raise ClipError('未配置 H3_FLOW_MAX_CREDITS_PER_CLIP，拒绝生成', pre_charge=True)
        if not signed_in():
            if eng == 'auto' and videoapi.available(): raise FlowUnavailable('Flow 未登录')
            if eng == 'flow': raise FlowUnavailable('Flow 未登录')
        t_flow = time.monotonic()
        render(job, clip_args(shot['seconds'], aspect, out, CAP, frame, references, profile=profile, end_frame=end_frame) + ['--', shot['prompt']], out, '视频生成', profile=profile, home=home)
        sec_billed = min(clip_len(shot['seconds']), 10) if (frame and end_frame) else clip_len(shot['seconds'])
        _record_usage(job, action='render_video', provider='flow', model=MODEL, key_label=profile or PROFILE,
                      duration_sec=sec_billed, flow_credits=director.flow_credits(sec_billed),
                      elapsed_ms=int((time.monotonic() - t_flow) * 1000))
        return
    except ClipError as exc:
        if exc.auth_lost:
            if exc.profile is None and exc.home is None and (profile is not None or home is not None): exc.profile, exc.home = profile, home
            _mark_auth_lost(exc)
        allow_fb = (eng == 'auto') or (eng == 'flow' and exc.failover and FLOW_COOLDOWN_OVERFLOW)
        if (not allow_fb) or isinstance(exc, ClipDeliveryError) or not exc.pre_charge:
            raise
        if job['parent'] or end_frame or not videoapi.available():
            raise
        call_api(str(exc))

def keep(job, ix, src):
    n = src.stat().st_size
    with src.open('rb') as f:
        if not media.video_file(f, n): raise ClipError('Flow 返回的文件不是有效 MP4，积分可能已扣除')
        f.seek(0); sha = hashlib.file_digest(f, 'sha256').hexdigest()
    with server.db() as c:
        checkpoints.retain(c, server.DATA, job, ix, src, sha, n)

def have(job, ix, clip):
    if not clip.is_file(): return False
    try: keep(job, ix, clip); return True
    except ClipError: clip.unlink(); return False

def last_frame(clip, png):
    for seek in (['-sseof', '-0.5'], ['-sseof', '-2.0'], []):
        png.unlink(missing_ok=True)
        res = subprocess.run(
            ['ffmpeg', '-y', '-nostdin', '-loglevel', 'error', *seek, '-i', str(clip), '-update', '1', '-q:v', '1', str(png)],
            capture_output=True,
        )
        if res.returncode == 0 and png.is_file() and png.stat().st_size > 0:
            return
    raise ClipError('无法从上一段提取末帧，已停止以免画面断层')

def finish(job, tmp, sha, image=False, note='', by='Google Flow', name=None):
    """Publish a finished file to media.py and mark the job done in one transaction."""
    t = server.now()
    with server.db() as c:
        if not c.execute("UPDATE jobs SET state='done',progress=100,message=?,gpu=COALESCE(?,gpu),media_sha=?,deadline=NULL,updated=?,note=CASE WHEN ?='' THEN note ELSE COALESCE(note||char(10),'')||? END WHERE id=? AND lease=? AND state='running'",
                         (f'已完成（{by}）', name, sha, t, note, note, job['id'], job['lease'])).rowcount: raise LeaseLost()
        dst = media.path(server.DATA, job['id'], image)
        os.replace(tmp, dst)
        try: os.chmod(dst, 0o640)
        except OSError: pass
        media.signal_preview_wake(server.DATA)
    try:
        server.decision_qa.schedule_job(server.db, server.ro_db, server.DATA, job['id'])
    except Exception:
        pass

def sha_of(f):
    f.seek(0); return hashlib.file_digest(f, 'sha256').hexdigest()

def seam_note(report):
    j = report['joins']; worst = max(x['diff'] for x in j)
    if report['ok']: return f"衔接检查：{len(j)} 处接缝平滑（最大差异 {worst}，常态 {report['baseline']}）"
    return f"衔接检查：第 {'、'.join(map(str, report['jumps']))} 处接缝检测到明显跳变（最大差异 {worst}，常态 {report['baseline']}）"

def stitch(job, fp, shots):
    jid = job['id']
    clips = [checkpoints.path(server.DATA, jid, i, fp) for i in range(len(shots))]
    tmp = server.DATA / 'media' / ('put-flow-' + jid + '.part')   # media.initialize() sweeps stale put-*.part
    try:
        times = media.stitch(clips, tmp, [continues(job, shots, i) for i in range(len(shots))])
        with tmp.open('rb') as f:
            if not media.video_file(f, tmp.stat().st_size): raise ClipError('拼接结果不是有效 MP4')
            sha = sha_of(f)
        note = ''
        if times:   # every join of the final video is checked for a visible jump; a failed check never costs the delivered video
            try: note = seam_note(media.join_report(tmp, times))
            except Exception as e: note = '衔接检查未能完成'; print('join check failed:', type(e).__name__, imgapi.scrub(e), flush=True)
        with server.ro_db() as c:
            api_count = len(api_shots(c, jid, fp))
            cur_row = c.execute('SELECT gpu FROM jobs WHERE id=?', (jid,)).fetchone()
        name = VIDEO_NAME
        if api_count:
            gname = str((cur_row['gpu'] if cur_row else '') or '')
            api_name = gname if (gname.startswith(videoapi.VERTEX_NAME) or gname == videoapi.NAME) else videoapi.NAME
            name = api_name if api_count == len(shots) else f'{VIDEO_NAME} + {api_name}'
        finish(job, tmp, sha, note=note, name=name, by=name if api_count else 'Google Flow')
    finally:
        tmp.unlink(missing_ok=True)

def continues(job, shots, ix):
    """Same continuity rule as the GPU worker: a shot that is not a cut (and has no pinned frame) continues from the previous shot's last frame."""
    return ix > 0 and not shots[ix].get('frame') and not (shots[ix].get('cut') is True and job['route'] != 'continuous')

def _prefix_shot_err(exc, ix, total):
    if total <= 1 or str(exc).startswith(f'第 {ix + 1}/{total} 镜'): return exc
    p = f'第 {ix + 1}/{total} 镜：'
    if isinstance(exc, FlowUnavailable): return FlowUnavailable(p + str(exc), requeue=exc.requeue, profile=exc.profile, home=exc.home)
    if isinstance(exc, ClipDeliveryError): return ClipDeliveryError(p + str(exc), profile=exc.profile, home=exc.home)
    return ClipError(p + str(exc), requeue=exc.requeue, pre_charge=exc.pre_charge, auth_lost=exc.auth_lost, retry_after=exc.retry_after, profile=exc.profile, home=exc.home)

def process_video(job, scratch, profile=None, home=None, force_api=False, overflow_reason=''):
    global _video_api_inflight
    jid, shots, fp = job['id'], json.loads(job['shots']), checkpoints.spec(job)
    qual = (job['quality'] if 'quality' in job.keys() else '') or ''
    if qual == 'refine_upscale':
        src_id = (shots[0].get('refine_source') if shots and isinstance(shots[0], dict) else '') or ''
        tmp = None
        try:
            tmp, rnote = refine.run_video_upscale(job, src_id, scratch, run, beat, discover_slots(), server.DATA)
            with tmp.open('rb') as f:
                if not media.video_file(f, tmp.stat().st_size): raise ClipError('精修结果不是有效 MP4')
                sha = sha_of(f)
            finish(job, tmp, sha, note=rnote, name='Flow 1080p 无损精修', by='Flow 1080p 无损精修')
            return
        except LeaseLost: raise
        except Exception as exc: raise ClipDeliveryError(str(exc)[:320]) from exc
        finally:
            if tmp: Path(tmp).unlink(missing_ok=True)
    eng = job_engine(job); is_api = (eng == 'api' or force_api)
    raw_aspect = ((job['aspect'] if 'aspect' in job.keys() else None) or '').strip().lower()
    aspect = '9:16' if raw_aspect in ('portrait', '9:16') else ('16:9' if raw_aspect in ('landscape', '16:9') else ('9:16' if re.search(r'竖屏|竖版|9:16|抖音|小红书|portrait', job['brief'] or job['prompt'], re.I) else '16:9'))
    chains = flow_parallel.partition_shot_chains(job, shots, continues)
    extra_slots, extra_api, slot_bindings, workers = [], 0, None, 1
    cap = flow_parallel.shot_concurrency_limit()
    if len(chains) >= 2 and cap > 1:
        if is_api:
            with _api_state_lock:
                avail = max(1, VIDEO_API_MAX - max(0, _video_api_inflight - 1))
                workers = flow_parallel.resolve_shot_concurrency(chains, is_api=True, video_api_max=avail)
                extra_api = max(0, workers - 1); _video_api_inflight += extra_api
        else:
            extra_slots = flow_parallel.acquire_extra_slots(_live_slots, _slots_lock, profile or PROFILE, home or HOME, min(cap, len(chains)) - 1, can_claim_fn=lambda s: PACER.can_claim(s.name))
            workers = flow_parallel.resolve_shot_concurrency(chains, is_api=False, extra_slots=len(extra_slots))
            if workers > 1: slot_bindings = [(profile, home), *((s.name, s.home) for s in extra_slots[:workers - 1])]
    tracker = flow_parallel.ProgressTracker(len(shots), beat, job)
    def _run_shot(ix, s_prof, s_home):
        if _stopping.is_set(): raise SystemExit(0)
        shot, clip = shots[ix], checkpoints.path(server.DATA, jid, ix, fp)
        if have(job, ix, clip):
            tracker.report(f'已有第 {ix + 1}/{len(shots)} 镜，无需重新生成', advance=True); return False
        label = ('Vertex AI' if imgapi.has_vertex_video() else 'Gemini API') if is_api else 'Flow'
        tracker.report(f'{label} 正在生成第 {ix + 1}/{len(shots)} 镜')
        frame = ref_files([shot['frame']])[0] if shot.get('frame') else None
        if frame is None and continues(job, shots, ix):
            frame = scratch / f'{ix}.png'; last_frame(checkpoints.path(server.DATA, jid, ix - 1, fp), frame)
        out = scratch / f'{ix}.mp4'
        ep, eh = (s_prof if s_prof is not None else profile), (s_home if s_home is not None else home)
        try: render_clip(job, ix, fp, shot, out, aspect, frame, profile=ep, home=eh, force_api=force_api, overflow_reason=overflow_reason)
        except ClipError as exc:
            if exc.profile is None and exc.home is None and (ep is not None or eh is not None): exc.profile, exc.home = ep, eh
            raise _prefix_shot_err(exc, ix, len(shots)) from exc
        up = bool(qual == 'refine_pro' and not is_api and refine.maybe_upscale_pro_clip(job, jid, ix, len(shots), out, scratch, run, beat, ep or PROFILE, eh or HOME))
        keep(job, ix, out); tracker.report(f'已完成第 {ix + 1}/{len(shots)} 镜', advance=True)
        return up
    try:
        res_flags = flow_parallel.execute_shot_chains(
            chains, _run_shot, max_workers=workers, slot_bindings=slot_bindings, stopping=_stopping,
            on_thread_exit=db_runtime.close_thread_connections,
            error_rank=lambda e: 0 if isinstance(e, (SystemExit, KeyboardInterrupt)) else 1 if isinstance(e, LeaseLost) else 2 if isinstance(e, ClipDeliveryError) else 3,
        )
    finally:
        if extra_api:
            with _api_state_lock: _video_api_inflight = max(0, _video_api_inflight - extra_api)
        flow_parallel.release_extra_slots(extra_slots, _slots_lock)
    beat(job, 95, '正在拼接成片')
    stitch(job, fp, shots)
    if qual == 'refine_pro' and any(res_flags):
        with server.db() as c: c.execute("UPDATE jobs SET gpu='Flow 1080p 高阶精修' WHERE id=? AND state='done'", (jid,))

def signed_in():
    with server.ro_db() as c:
        r = c.execute('SELECT auth FROM flow_status WHERE id=1').fetchone()
    return bool(r and r['auth'])

def process_image(job, scratch, profile=None, home=None, force_api=False, overflow_reason=''):
    shot = json.loads(job['shots'])[0]
    out = scratch / 'image.png'
    prompt = shot.get('h3_prompt') or shot['prompt']   # the director's English visual prompt, or the edit instruction; every renderer gets this same text
    files = ref_files(json.loads(job['refs'] or '[]'))
    raw_aspect = ((job['aspect'] if 'aspect' in job.keys() else None) or '').strip().lower()
    if raw_aspect not in RATIOS:
        raw_aspect = 'portrait' if re.search(r'竖屏|竖图|竖版|9:16|3:4|抖音|小红书|portrait', prompt, re.I) else ('square' if re.search(r'1:1|方图|方形|square', prompt, re.I) else 'landscape')
    aspect = RATIOS.get(raw_aspect, '4:3')
    eng = job_engine(job)
    qual = (job['quality'] if 'quality' in job.keys() else '') or ''
    by, name, note = 'Google Flow', None, ''
    if qual in ('refine_upscale', 'refine_pro'):
        by, name, note, u_meta = refine.run_image_refine(
            job, qual, shot, prompt, aspect, files, out, scratch, eng, force_api, signed_in(),
            render, image_args, run, beat, discover_slots, profile or PROFILE, home or HOME,
        )
        if u_meta:
            _note_api_ok('image'); _record_usage(job, action='render_image', **u_meta)
    elif eng in ('gemini', 'openai') or force_api:
        providers = (eng,) if eng in ('gemini', 'openai') else (('vertex', 'gemini', 'openai') if eng == 'flow' else ('openai', 'vertex', 'gemini'))
        msg = overflow_reason or f'正在通过 {imgapi.NAMES.get(eng, imgapi.NAMES[providers[0]])} 生成图片'
        beat(job, 25, msg)
        try:
            t_img = time.monotonic()
            name, trail = imgapi.render(prompt, aspect, files, out, providers=providers)
            _note_api_ok('image')
            u = imgapi.pop_usage() or {'provider': providers[0], 'model': imgapi.OPENAI_MODEL if providers[0] == 'openai' else imgapi.GEMINI_MODEL, 'image_count': 1}
            _record_usage(job, action='render_image', elapsed_ms=int((time.monotonic() - t_img) * 1000), **u)
        except imgapi.Failed as f:
            if (eng == 'auto' or (eng == 'flow' and force_api)) and getattr(f, 'retryable', False):
                delay = _note_api_backoff('image', f.code, f.retry_after)
                raise ClipError(f'图像 API 繁忙，已自动排回队尾重试：{f}'[:340], requeue=True, pre_charge=True, auth_lost=False, retry_after=delay)
            raise ClipError(str(f)[:340])
        by = name
        note = '；'.join([*([overflow_reason] if overflow_reason else []), *trail])
    else:
        try:
            if not signed_in(): raise ClipError('Flow 未登录')
            beat(job, 10, 'Flow 正在生成图片')
            requested = scratch / 'flow.png'
            t_fimg = time.monotonic()
            img_mod = shot.get('model') if shot.get('model') in ('nano2', 'nano2.1', 'nano-pro', 'nano2-lite') else None
            source = render(job, image_args(aspect, requested, files, profile=profile, model=img_mod) + ['--', prompt], requested, '图片生成', profile=profile, home=home)
            imgapi.save_png(source, out)
            _record_usage(job, action='render_image', provider='flow', model=img_mod or IMAGE_MODEL, key_label=profile or PROFILE, image_count=1,
                          elapsed_ms=int((time.monotonic() - t_fimg) * 1000))
        except LeaseLost: raise
        except Exception as e:
            waf_fb = isinstance(e, ClipError) and e.failover and FLOW_COOLDOWN_OVERFLOW and e.pre_charge and bool(imgapi.has_vertex_image() or imgapi.gemini_key() or imgapi.openai_keys())
            if eng == 'flow' and not waf_fb: raise
            why = str(e) if isinstance(e, ClipError) else f'渲染出错 {type(e).__name__}'
            if isinstance(e, ClipError) and e.auth_lost:
                if e.profile is None and e.home is None and (profile is not None or home is not None): e.profile, e.home = profile, home
                _mark_auth_lost(e)
            out.unlink(missing_ok=True)
            beat(job, 30, 'Flow 风控冷却，自动切换图像 API 生成' if waf_fb else 'Flow 不可用，改用图像 API 生成')
            try:
                t_fb = time.monotonic()
                fb_provs = ('vertex', 'gemini', 'openai') if eng == 'flow' else ('openai', 'vertex', 'gemini')
                name, trail = imgapi.render(prompt, aspect, files, out, providers=fb_provs)
                _note_api_ok('image')
                u = imgapi.pop_usage() or {'provider': fb_provs[0], 'model': imgapi.GEMINI_MODEL, 'image_count': 1}
                _record_usage(job, action='render_image', elapsed_ms=int((time.monotonic() - t_fb) * 1000), **u)
            except imgapi.Failed as f:
                if (eng == 'auto' or waf_fb) and getattr(f, 'retryable', False):
                    delay = _note_api_backoff('image', f.code, f.retry_after)
                    raise ClipError(f'Flow 失败（{why[:100]}）；{f}'[:340], requeue=True, pre_charge=True, auth_lost=False, retry_after=delay)
                raise ClipError(f'Flow 失败（{why[:100]}）；{f}'[:340])
            by, note = name, '；'.join([f'Flow 不可用（{why[:140]}），已自动改用 {name}（同一提示词与参考图）', *trail])
    beat(job, 92, '图片已生成，正在保存')
    tmp = server.DATA / 'media' / ('put-flow-' + job['id'] + '.part')
    try:
        shutil.copyfile(out, tmp)
        with tmp.open('rb') as f:
            if not media.png_file(f, tmp.stat().st_size): raise ClipError('生成的文件不是有效 PNG')
            sha = sha_of(f)
        finish(job, tmp, sha, image=True, note=note, by=by, name=name)
    finally:
        tmp.unlink(missing_ok=True)

def process(job, profile=None, home=None, force_api=False, overflow_reason=''):
    scratch = server.DATA / 'flow-scratch' / job['id']
    scratch.mkdir(parents=True, mode=0o700, exist_ok=True)
    try:
        (process_image if job['precision'] == 'image-bf16' else process_video)(job, scratch, profile=profile, home=home, force_api=force_api, overflow_reason=overflow_reason)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)

TO_GPU = "UPDATE jobs SET renderer='h3',state='queued',tries=0,progress=0,gpu=NULL,wid=NULL,lease=NULL,deadline=NULL,message=?,note=COALESCE(note||char(10),'')||?,updated=? "

def fall_back(job, why):
    """This one auto job is rendered by the H3 GPU instead. That can never bill Flow or Gemini API again."""
    n = f'{why[:180]}，已自动回退 H3 GPU' if why.startswith(('Flow', 'Gemini')) else f'Flow 不可用（{why[:140]}），已自动回退 H3 GPU'
    with server.db() as c:
        c.execute(TO_GPU + "WHERE id=? AND lease=? AND state='running'", (n, n, server.now(), job['id'], job['lease']))

def release(job, state, msg):
    with server.db() as c:
        c.execute("UPDATE jobs SET state=?,message=?,lease=NULL,wid=NULL,deadline=NULL,updated=?,tries=CASE WHEN ?='queued' THEN MAX(COALESCE(tries,0)-1,0) ELSE tries END WHERE id=? AND lease=? AND state='running'",
                  (state, msg[:360], server.now(), state, job['id'], job['lease']))
    if state == 'queued': db_runtime.notify_wake(server.DATA, 'flow')

def requeue_tail(job, msg):
    """Send a confirmed pre-charge rate-limited/transient job to the tail of the flow queue so Flow or a cooled-down API retries it."""
    t = server.now()
    with server.db() as c:
        c.execute("UPDATE jobs SET state='queued',message=?,gpu=NULL,lease=NULL,wid=NULL,deadline=NULL,updated=?,queue_at=?,tries=MAX(COALESCE(tries,0)-1,0) WHERE id=? AND lease=? AND state='running'",
                  (msg[:360], t, t, job['id'], job['lease']))
    db_runtime.notify_wake(server.DATA, 'flow')

def has_online_h3():
    with server.ro_db() as c:
        return bool(c.execute('SELECT 1 FROM workers WHERE seen>? LIMIT 1', (server.now() - 100,)).fetchone())

def _video_refs_ok_for_api(job):
    rl = json.loads(job['refs'] or '[]')
    if len(rl) > 6: return False
    for sh in json.loads(job['shots'] or '[]'):
        if isinstance(sh, dict) and (len(sh.get('refs') or []) > 6 or sh.get('end_frame')):
            return False
    return True

def claim(owner_images_only=False, wid=None, flow_only=False, api_only=False, allow_overflow=False, allow_cooldown_overflow=False, allow_video=True, allow_image=True):
    t = server.now()
    worker_id = wid or ('flow:api' if api_only else WID)
    # Images are quick and cost nothing, so they go first; Flow profiles run 1 job per profile while API pool runs in parallel.
    only = ''
    has_v_img, has_v_vid = imgapi.has_vertex_image(), imgapi.has_vertex_video()
    has_gem, has_oai = bool(imgapi.gemini_key()), bool(imgapi.openai_keys())
    has_img_api, has_vid_api = bool(has_v_img or has_gem or has_oai), bool(has_v_vid or has_gem)
    if api_only:
        parts = []
        if allow_image:
            img_engs = [e for e, ok in (('gemini', has_v_img or has_gem), ('openai', has_oai)) if ok]
            if (FLOW_VIDEO_ONLY or (allow_overflow and OVERFLOW_IMAGE)) and has_img_api:
                img_engs.append('auto')
            if allow_cooldown_overflow and FLOW_COOLDOWN_OVERFLOW and has_img_api:
                img_engs.append('flow')
            if img_engs:
                parts.append(f"(precision='image-bf16' AND COALESCE(engine,'auto') IN ({','.join(repr(e) for e in img_engs)}) AND COALESCE(quality,'') NOT IN ('refine_pro','refine_upscale'))")
                parts.append(f"(precision='image-bf16' AND COALESCE(quality,'') IN ('refine_pro','refine_upscale') AND COALESCE(engine,'auto') IN ('gemini','openai'))")
        if allow_video:
            vid_engs = ['api'] if has_vid_api else []
            if allow_overflow and OVERFLOW_VIDEO and has_vid_api:
                vid_engs.append('auto')
            if allow_cooldown_overflow and FLOW_COOLDOWN_OVERFLOW and has_vid_api:
                vid_engs.append('flow')
            if vid_engs:
                parts.append(f"(COALESCE(precision,'quantized')!='image-bf16' AND parent IS NULL AND COALESCE(quality,'') NOT IN ('refine_upscale','refine_pro') AND COALESCE(engine,'auto') IN ({','.join(repr(e) for e in vid_engs)}))")
        if not parts: return None
        only = ' AND (' + ' OR '.join(parts) + ')'
    elif owner_images_only:   # Flow signed out: only claim jobs that configured APIs can execute
        parts = []
        img_engs = [e for e, ok in (('gemini', has_v_img or has_gem), ('openai', has_oai), ('auto', has_img_api)) if ok]
        if img_engs:
            parts.append(f"(precision='image-bf16' AND COALESCE(engine,'auto') IN ({','.join(repr(e) for e in img_engs)}))")
        if has_vid_api:
            parts.append("(COALESCE(precision,'quantized')!='image-bf16' AND parent IS NULL AND COALESCE(quality,'')!='refine_upscale' AND COALESCE(engine,'auto') IN ('auto','api'))")
        if not parts: return None
        only = ' AND (' + ' OR '.join(parts) + ')'
    elif flow_only:
        if FLOW_VIDEO_ONLY and has_img_api:
            only = " AND ((COALESCE(precision,'quantized')!='image-bf16' AND COALESCE(engine,'auto') IN ('auto','flow')) OR (precision='image-bf16' AND (engine='flow' OR (COALESCE(engine,'auto')='auto' AND COALESCE(quality,'') IN ('refine_pro','refine_upscale')))))"
        else:
            only = " AND COALESCE(engine,'auto') IN ('auto','flow')"
    with server.ro_db() as rc:
        if not rc.execute("SELECT 1 FROM jobs WHERE state='queued' AND renderer='flow'" + only + " LIMIT 1").fetchone():
            return None
    with server.db() as c:
        order = "COALESCE(archived,0) ASC," + ("CASE WHEN shots LIKE '%\"end_frame\"%' THEN 0 ELSE 1 END,COALESCE(precision,'quantized')='image-bf16' ASC,COALESCE(queue_at,created),id" if (flow_only and FLOW_VIDEO_ONLY) else "precision='image-bf16' DESC,COALESCE(queue_at,created),id")
        rows = c.execute("SELECT * FROM jobs WHERE state='queued' AND renderer='flow'" + only + " ORDER BY " + order + " LIMIT 16").fetchall()
        r = next((cand for cand in rows if not (api_only and cand['precision'] != 'image-bf16' and not _video_refs_ok_for_api(cand))), None)
        if not r: return None
        eng = job_engine(r)
        if (r['tries'] or 0) >= MAX_TRIES:
            n = 'Flow 任务多次中断，已停止以免重复扣除积分'
            if not (gpu_ok(r) and eng == 'auto'): c.execute("UPDATE jobs SET state='failed',message=?,updated=? WHERE id=?", (n + '；请重新提交。', t, r['id']))
            else: c.execute(TO_GPU + 'WHERE id=?', (n + '，已自动回退 H3 GPU', n + '，已自动回退 H3 GPU', t, r['id']))
            return None
        vid_api_name = videoapi.VERTEX_NAME if has_v_vid else videoapi.NAME
        if api_only and eng in ('auto', 'flow'):
            img_lbl = (imgapi.NAMES['vertex'] if has_v_img else imgapi.NAMES['gemini'] if has_gem else imgapi.NAMES['openai']) if eng == 'flow' else (imgapi.NAMES['openai'] if has_oai else imgapi.NAMES['vertex'] if has_v_img else imgapi.NAMES['gemini'])
            gpu_label = img_lbl if r['precision'] == 'image-bf16' else vid_api_name
        else:
            gpu_label = (imgapi.NAMES[eng] if eng in ('gemini', 'openai') else IMAGE_NAME) if r['precision'] == 'image-bf16' else (vid_api_name if eng == 'api' else VIDEO_NAME)
        return c.execute(
            "UPDATE jobs SET state='running',message=?,progress=0,wid=?,gpu=?,lease=?,deadline=?,updated=?,tries=tries+1 "
            "WHERE id=? AND state='queued' AND renderer='flow' RETURNING *",
            (f'{gpu_label} 已领取任务', worker_id, gpu_label, secrets.token_urlsafe(24), t + 900, t, r['id']),
        ).fetchone()

def probe(profile=None, home=None):
    """(True|False|None, why). None: another gflow process holds the profile (e.g. the owner is signing in): no verdict."""
    try:
        code, out, err = run(['auth', 'status', '--profile', profile or PROFILE], limit=120, home=home)
    except ClipError:
        return False, '登录状态检查超时'
    if code == 11: return None, ''
    return code == 0, '' if code == 0 else ((out or err).strip().splitlines() or ['未登录'])[-1]

renewed = float('-inf')
def check_auth(profile=None, home=None, update_db=True, slot=None):
    """Keep the saved Google session alive without anyone: probe, renew when due or failing, record the verdict."""
    global renewed
    prof = profile or PROFILE
    ok, why = probe(prof, home)
    if ok is None: return None
    last_ren = slot.renewed if slot is not None else renewed
    if time.monotonic() - last_ren > (RENEW_EVERY if ok else RENEW_RETRY):
        if slot is not None: slot.renewed = time.monotonic()
        else: renewed = time.monotonic()
        try: run(['auth', 'renew', '--profile', prof], limit=300, home=home)   # free; a revoked session still needs the one-time sign-in
        except ClipError: pass
        ok, why = probe(prof, home)
        if ok is None: return None
    if slot is not None:
        with _slots_lock: slot.signed_in, slot.msg = ok, why
    if update_db:
        set_auth(ok, why)
    return ok

def gpu_ok(job):
    """Only a plain video without reference images can be rendered by the GPU path."""
    if job['precision'] == 'image-bf16' or job['frame'] or job['refs']:
        return False
    return not any(isinstance(sh, dict) and (sh.get('frame') or sh.get('refs')) for sh in json.loads(job['shots'] or '[]'))

def work(job, profile=None, home=None, force_api=False, overflow_reason='', slot=None):
    eng = job_engine(job)
    video = gpu_ok(job) and eng == 'auto'
    t_job = time.monotonic()
    kind = 'image' if job['precision'] == 'image-bf16' else 'video'
    try:
        process(job, profile=profile, home=home, force_api=force_api, overflow_reason=overflow_reason)
        with _api_state_lock: _rate_retries.pop(job['id'], None)
        print(f'flow job done id={job["id"][:8]} kind={kind} slot={profile or ("api" if force_api else PROFILE)} dur={time.monotonic() - t_job:.1f}s', flush=True)
        if slot is not None and not force_api: db_runtime.notify_wake(server.DATA, 'flow')
    except LeaseLost:
        print('lease lost', job['id'], flush=True)
    except ClipDeliveryError as e:
        with _api_state_lock: _rate_retries.pop(job['id'], None)
        release(job, 'failed', str(e))
    except ClipError as e:
        if e.auth_lost: _mark_auth_lost(e, fallback_slot=slot, fallback_global=(slot is None))
        if e.requeue and not e.auth_lost and (eng == 'auto' or (eng == 'flow' and force_api)):
            with _api_state_lock:
                n = _rate_retries.get(job['id'], 0) + 1
                _rate_retries[job['id']] = n
            if n <= MAX_RATE_RETRIES:
                requeue_tail(job, f'{e}（第 {n} 次自动重试）')
                return
            with _api_state_lock: _rate_retries.pop(job['id'], None)
            if video and has_online_h3(): fall_back(job, str(e))
            else: release(job, 'failed', str(e))
            return
        with _api_state_lock: _rate_retries.pop(job['id'], None)
        if video: fall_back(job, str(e))
        else: release(job, 'queued' if e.requeue and eng == 'auto' else 'failed', str(e))
    except SystemExit:   # SIGTERM mid-job: a clip may be billed but undelivered, so Flow never re-runs it; an auto video goes to the GPU
        with server.ro_db() as c: submitted = api_shots(c, job['id'], checkpoints.spec(job))
        if submitted: release(job, 'failed', 'Gemini API 提交后服务重启，请核对结果')
        elif video: fall_back(job, 'Flow 服务重启')
        elif job['precision'] == 'image-bf16': release(job, 'queued', 'Flow 服务重启，稍后自动重试')
        else: release(job, 'failed', 'Flow 服务重启，任务不会自动重跑以免重复扣积分，请重新提交。')
        raise
    except Exception as e:
        print('flow job failed:', type(e).__name__, imgapi.scrub(e), flush=True)
        with server.ro_db() as c: submitted = api_shots(c, job['id'], checkpoints.spec(job))
        if video and submitted: release(job, 'failed', 'Gemini API 提交后处理失败，请核对原片')
        elif video: fall_back(job, f'渲染出错 {type(e).__name__}')
        else: release(job, 'failed', 'Flow 渲染失败，请稍后重新提交。')

FlowSlot = flow_parallel.FlowSlot

def discover_slots():
    return flow_parallel.discover_slots(PROFILE, HOME, PROFILES_ENV)

_slots_lock = threading.Lock()
_live_slots = []

def _mark_auth_lost(exc, fallback_slot=None, fallback_global=False):
    if not flow_parallel.mark_slot_auth_lost(_live_slots, _slots_lock, exc.profile, exc.home, str(exc), fallback_slot):
        if (fallback_global and not _live_slots) or (fallback_slot is None and exc.profile is None and exc.home is None):
            set_auth(False, str(exc))

def sync_slots(slots):
    with _slots_lock:
        snap = [(s.name, bool(s.signed_in), s.credits, s.msg) for s in slots]
    any_ok = any(ok for _, ok, _, _ in snap)
    msgs = [m for _, ok, _, m in snap if not ok and m]
    known = [cr for _, ok, cr, _ in snap if ok and cr is not None]
    total_cr = sum(known) if known else None
    accts = []
    for n, ok, cr, _ in snap:
        ps = PACER.slot_status(n)
        item = {'name': n, 'online': ok, 'credits': cr, 'hourly_used': ps['hourly_used'], 'hourly_limit': ps['hourly_limit']}
        if ps['cooling_until']:
            item['cooling_until'] = ps['cooling_until']
            item['cooldown_reason'] = ps['reason']
        accts.append(item)
    t = server.now()
    with server.db() as c:
        c.execute(
            'UPDATE flow_status SET auth=?,message=?,accounts=? WHERE id=1',
            (int(any_ok), ('' if any_ok else (msgs[0] if msgs else '未登录'))[:200], json.dumps(accts, ensure_ascii=False)),
        )
        if total_cr is not None:
            c.execute('UPDATE flow_status SET credits=?,credits_seen=? WHERE id=1', (int(total_cr), t))

def lock_home(target=None):
    """The saved Google session is owner-only, even if a profile was copied in with the Mac's modes."""
    subprocess.run(['chmod', '-R', 'go-rwx', target or HOME], check=False)

def _join_threads(threads, total_timeout=15.0):
    db_runtime.join_threads(threads, total_timeout)

def main():
    if 'DISPLAY' not in os.environ and not os.environ.get('H3_FLOW_BIN'): sys.exit('需要显示环境：xvfb-run -a python3 flow_worker.py')
    _stopping.clear(); stopping = _stopping
    imgapi.hold_keys()   # the API keys stay in this process only: gflow, Chromium and ffmpeg children never inherit them
    lock_home()
    server.setup()
    PACER.seed_from_db(server.ro_db, PROFILE)
    wake_path = db_runtime.wake_socket_path(server.DATA, 'flow')
    wake = db_runtime.WakeHub(wake_path, stop_event=stopping).start()
    _sig_once = [False]
    def _on_term(*_):
        if not _sig_once[0]: _sig_once[0] = True; stopping.set(); db_runtime.notify_wake(wake_path)
    signal.signal(signal.SIGTERM, _on_term); signal.signal(signal.SIGINT, _on_term)
    beat()

    global _live_slots
    slots, slot_keys, threads = [], set(), []
    _live_slots = slots

    def flow_slot_loop(slot):
        next_auth, next_credits = 0.0, 0.0
        while not stopping.is_set():
            did_work = False
            try:
                did_work, next_auth, next_credits = flow_parallel.run_slot_tick(
                    slot, slots, _slots_lock, stopping=stopping, next_auth=next_auth, next_credits=next_credits,
                    auth_every=AUTH_EVERY, signed_out_every=SIGNED_OUT_EVERY, credits_every=CREDITS_EVERY,
                    credits_retry=CREDITS_RETRY, check_auth_fn=check_auth, check_credits_fn=check_credits,
                    claim_fn=claim, work_fn=work, sync_slots_fn=sync_slots,
                    can_claim_fn=lambda s: PACER.can_claim(s.name),
                )
            except Exception as exc:
                print(f'flow slot {slot.name} error:', type(exc).__name__, imgapi.scrub(exc), flush=True)
            if not did_work: wake.wait(5.0)

    def api_loop(idx):
        global _video_api_inflight, _api_active
        wid = f'flow:api-{idx}'
        while not stopping.is_set():
            try:
                overflow, cooling, cool_reason = PACER.pool_state(slots, _slots_lock)
                with _api_state_lock:
                    vid_ok = (not (time.monotonic() < _api_cooldown['video'])) and (_video_api_inflight < VIDEO_API_MAX)
                    img_ok = not (time.monotonic() < _api_cooldown['image'])
                job = claim(wid=wid, api_only=True, allow_overflow=overflow, allow_cooldown_overflow=cooling, allow_video=vid_ok, allow_image=img_ok)
                if job:
                    eng = job_engine(job); is_img = job['precision'] == 'image-bf16'; force = eng in ('auto', 'flow')
                    reason = flow_pacing.overflow_note(eng, is_img, force, cool_reason, FLOW_VIDEO_ONLY, imgapi.has_vertex_video())
                    with _api_state_lock:
                        _api_active += 1
                        if not is_img: _video_api_inflight += 1
                    try: work(job, force_api=force, overflow_reason=reason)
                    finally:
                        with _api_state_lock:
                            _api_active = max(0, _api_active - 1)
                            if not is_img: _video_api_inflight = max(0, _video_api_inflight - 1)
                    continue
            except Exception as exc:
                print(f'api worker {idx} error:', type(exc).__name__, imgapi.scrub(exc), flush=True)
            wake.wait(5.0)

    def ensure_slots():
        for name, home in discover_slots():
            if (name, home) in slot_keys: continue
            lock_home(home); slot = FlowSlot(name, home)
            with _slots_lock: slots.append(slot); slot_keys.add((name, home))
            t = threading.Thread(target=flow_slot_loop, args=(slot,), name=f'flow-{name}', daemon=True)
            t.start(); threads.append(t)
            print(f'flow slot started: profile={name} home={home}', flush=True)

    ensure_slots()
    for i in range(API_WORKERS):
        t = threading.Thread(target=api_loop, args=(i + 1,), name=f'api-{i + 1}', daemon=True)
        t.start(); threads.append(t)
    print(f'flow worker: video={MODEL} cap={CAP}/clip image={IMAGE_MODEL} slots={[s.name for s in slots]} api_workers={API_WORKERS} video_api_max={VIDEO_API_MAX} video_api_rpm={VIDEO_API_RPM} vertex_img={imgapi.has_vertex_image()} vertex_vid={imgapi.has_vertex_video()} gemini_keys={len(imgapi.gemini_keys())} openai_keys={len(imgapi.openai_keys())} overflow_img={OVERFLOW_IMAGE} overflow_vid={OVERFLOW_VIDEO} flow_video_only={FLOW_VIDEO_ONLY} flow_max_hr={PACER.max_per_hour} flow_gap={PACER.min_gap_sec}s waf_cool={PACER.waf_cooldown_sec}s cool_ov={FLOW_COOLDOWN_OVERFLOW}', flush=True)

    next_scan = time.monotonic() + 30
    while not stopping.is_set():
        beat()
        if time.monotonic() >= next_scan: ensure_slots(); next_scan = time.monotonic() + 30
        if Path(sys.argv[0]).resolve().parent != RELEASE:
            with _api_state_lock: api_idle = (_api_active == 0)
            with _slots_lock: flow_idle = not any(s.busy for s in slots)
            if flow_idle and api_idle: stopping.set(); break
        until = time.monotonic() + 5.0
        while not stopping.is_set() and time.monotonic() < until:
            time.sleep(min(0.2, max(0.0, until - time.monotonic())))
    wake.stop(); _join_threads(threads, 15.0); db_runtime.close_thread_connections()
    sys.exit(0)

def quote(seconds=8, kind='t2v'):
    """Free: cap 0 makes gflow refuse right after reading Flow's own quote, before anything is submitted.
    i2v / r2v quote with a small generated image, so the reference paths can be checked too."""
    scratch = server.DATA / 'flow-scratch'; scratch.mkdir(parents=True, mode=0o700, exist_ok=True)
    png = scratch / 'quote.png'
    if kind != 't2v': subprocess.run(['ffmpeg', '-y', '-nostdin', '-loglevel', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=320x240', '-frames:v', '1', str(png)], check=True)
    code, o, err = run(clip_args(seconds, '16:9', scratch / 'quote.mp4', 0, png if kind == 'i2v' else None, [png] if kind == 'r2v' else ()) + ['--', 'quote only'], limit=300)
    e = envelope(o)
    if code == 45: print(f"quote: {e.get('quoted')} credits for {MODEL} {clip_len(seconds)}s; refused before submit, charged: {e.get('charged')}")
    else: print(f'UNEXPECTED exit {code}; charged={e.get("charged", "?")}: {(o or err)[-300:]}'); sys.exit(1)

def login():
    """The one human step: Google sign-in in a browser window (needs a display, e.g. ssh -X). No credentials pass through here.
    'internal' = Playwright's bundled Chromium: its cookies are readable on any OS, so the same profile can also be made on a Mac and copied here (README)."""
    Path(HOME).mkdir(parents=True, exist_ok=True)
    rc = subprocess.call([BIN, 'auth', 'login', '--browser', 'internal', '--profile', PROFILE], env=env())
    if rc == 0 and os.geteuid() == 0:
        subprocess.run(['chown', '-R', f'{USER}:{USER}', HOME], check=True)   # the service runs as h3-studio
        subprocess.run(['chmod', '-R', 'go-rwx', HOME], check=True)
    if rc == 0:
        rc = subprocess.call([BIN, 'auth', 'status', '--profile', PROFILE], env=env())
    print('登录完成，Flow 将在 30 秒内自动启用。' if rc == 0 else '登录未完成，请重新运行。')
    sys.exit(rc)

if __name__ == '__main__':
    cmd = sys.argv[1:2]
    if cmd == ['quote']: quote(int(sys.argv[2]) if sys.argv[2:3] else 8, sys.argv[3] if sys.argv[3:4] in (['t2v'], ['i2v'], ['r2v']) else 't2v')
    elif cmd == ['login']: login()
    else: main()
