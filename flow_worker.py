#!/usr/bin/env python3
"""Google Flow renderer for videos and images, run as its own process (never inside the web service).

The browser and the owner's Google session live here, not in server.py. It claims renderer='flow' jobs from the shared SQLite and
renders them with gflow-cli: one billed Flow clip per video shot (each kept as a checkpoint, so a crash never re-bills a
finished shot) stitched by ffmpeg, or one Nano Banana image. The result goes to media.py; everything after is the normal pipeline.

Sign-in state is internal: this process keeps a persistent gflow profile, renews it (`gflow auth renew`, free, no browser
prompt) and reports it in flow_status / GET /api/health. Flow jobs are only claimed, and the site only offers Flow, while a
verified session exists. The one human step is the Google sign-in:  python3 flow_worker.py login

Service:      xvfb-run -a python3 flow_worker.py      (deploy/h3-flow.service)
Quote only:   python3 flow_worker.py quote [seconds]   (free: cap 0 refuses before anything is submitted)
"""
import hashlib, json, os, re, secrets, shutil, signal, subprocess, sys, time
from pathlib import Path
import checkpoints, media, server

_venv = Path('/opt/h3-studio/flow-venv/bin/gflow')
BIN = os.environ.get('H3_FLOW_BIN') or (str(_venv) if _venv.is_file() else 'gflow')   # deploy/install-flow.sh puts it in the venv
MODEL = os.environ.get('H3_FLOW_MODEL', 'omni-1.2-flash')           # video, fixed by config, never a user choice
IMAGE_MODEL = os.environ.get('H3_FLOW_IMAGE_MODEL', 'nano2.1')     # Nano Banana 2.1
BROWSERS = os.environ.get('PLAYWRIGHT_BROWSERS_PATH', '/opt/h3-studio/flow-browsers')   # bundled Chromium, installed by deploy/install-flow.sh
HOME = os.environ.get('H3_FLOW_HOME', '/var/lib/h3-flow')          # GFLOW_CLI_HOME: the persistent Google session lives here
PROFILE = os.environ.get('H3_FLOW_PROFILE', 'studio')
_cap = os.environ.get('H3_FLOW_MAX_CREDITS_PER_CLIP', '100')
CAP = int(_cap) if _cap.isdigit() else 0      # per-video-clip ceiling, enforced by gflow against Flow's own quote; 0 = refuse to render video
CLIP_TIMEOUT = int(os.environ.get('H3_FLOW_CLIP_TIMEOUT', '900'))
USER = 'h3-studio'
WID = 'flow:google'
MAX_TRIES = 4                                  # claims per job; a crash loop must not keep re-billing
LENGTHS = {'omni-1.2-flash': range(3, 16), 'omni-1.2': range(3, 16), 'omni-flash': (4, 6, 8, 10)}  # others (Veo): 4/6/8
NAMES = {'omni-1.2-flash': 'Omni 1.2 Flash', 'omni-1.2': 'Omni 1.2', 'omni-flash': 'Omni Flash', 'nano2.1': 'Nano Banana 2.1', 'nano2': 'Nano Banana 2.1', 'nano-pro': 'Nano Banana Pro'}
VIDEO_NAME, IMAGE_NAME = (f'Flow {NAMES.get(m, m)}' for m in (MODEL, IMAGE_MODEL))   # what the site displays; never a choice
RATIOS = {'square': '1:1', 'landscape': '4:3', 'portrait': '3:4'}
AUTH_EVERY, SIGNED_OUT_EVERY = 600, 30        # seconds between session probes (a probe is a cookie check: no browser, no credits)
RENEW_EVERY, RENEW_RETRY = 6 * 3600, 1800     # healthy sessions are refreshed this often; a failing one is retried this often
RETRY_DELAY = 30                               # seconds x attempt, only for failures gflow itself marks charged: no
RELEASE = Path(sys.argv[0]).resolve().parent

class LeaseLost(Exception): pass
class ClipError(Exception):
    def __init__(self, msg, requeue=False):
        super().__init__(msg); self.requeue = requeue

def clip_len(sec):
    return min(LENGTHS.get(MODEL, (4, 6, 8)), key=lambda x: (abs(x - sec), -x))

def beat(job=None, pct=None, msg=None):
    """Heartbeat for the site and, while a job runs, its lease. Raises LeaseLost if the web service re-queued the job."""
    t = server.now()
    with server.db() as c:
        c.execute("INSERT INTO flow_status(id,seen,auth,model,image_model,cap) VALUES(1,?,0,?,?,?) ON CONFLICT(id) DO UPDATE SET seen=excluded.seen,model=excluded.model,image_model=excluded.image_model,cap=excluded.cap",
                  (t, VIDEO_NAME, IMAGE_NAME, CAP))
        if job and not c.execute("UPDATE jobs SET deadline=?,updated=?,progress=COALESCE(?,progress),message=COALESCE(?,message) WHERE id=? AND lease=? AND state='running'",
                                 (t + 900, t, pct, msg, job['id'], job['lease'])).rowcount:
            raise LeaseLost()

def set_auth(ok, msg=''):
    with server.db() as c:
        c.execute('UPDATE flow_status SET auth=?,message=? WHERE id=1', (int(ok), msg[:200]))

def env():
    return {**({'PLAYWRIGHT_BROWSERS_PATH': BROWSERS} if os.path.isdir(BROWSERS) else {}), **os.environ, 'GFLOW_CLI_HOME': HOME, 'GFLOW_CLI_TELEMETRY': '0', 'DO_NOT_TRACK': '1'}

def run(args, job=None, limit=CLIP_TIMEOUT):
    """gflow in its own process group (it spawns the browser): heartbeat while waiting, kill the whole group on timeout/stop."""
    p = subprocess.Popen([BIN, *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env(), start_new_session=True)
    end = time.monotonic() + limit
    try:
        while True:
            try:
                out, err = p.communicate(timeout=20)
                return p.returncode, out, err
            except subprocess.TimeoutExpired:
                beat(job)
                if time.monotonic() > end:
                    raise ClipError('Flow 调用超时；可能已扣除积分，请先到 Flow 项目中核对再重新提交')
    finally:
        if p.poll() is None:
            os.killpg(p.pid, signal.SIGKILL); p.communicate()

def envelope(out):
    """The error members of gflow's --json output; anything unreadable counts as 'may have been billed'."""
    try:
        d = json.loads(out)
    except ValueError:
        d = {}
    e = d.get('error') if isinstance(d, dict) and isinstance(d.get('error'), dict) else d
    return e if isinstance(e, dict) else {}

def clip_args(sec, aspect, out, cap, frame=None):
    a = ['video', 'i2v' if frame else 't2v']
    if frame: a += ['--initial-frame', str(frame)]
    return a + ['--model', MODEL, '--duration', str(clip_len(sec)), '--aspect', aspect, '--max-credits', str(cap), '--out-file', str(out), '--json', '--profile', PROFILE]

def image_args(aspect, out):
    return ['image', 't2i', '--model', IMAGE_MODEL, '--aspect', aspect, '-n', '1', '--out-file', str(out), '--json', '--profile', PROFILE]

def render(job, args, out, what):
    for attempt in range(3):
        code, o, err = run(args, job)
        if code == 0 and out.is_file(): return
        e = envelope(o)
        charged, nxt = e.get('charged', 'maybe'), e.get('next_action', 'none')
        why = str(e.get('detail') or e.get('title') or err.strip()[-160:] or '未知错误')[:200]
        if code == 45: raise ClipError(f"单镜报价 {e.get('quoted')} 积分，超过上限 {CAP}，未扣积分：{why}")
        if code in (3, 8, 12, 14) or nxt == 'reauth':
            if charged == 'no': raise ClipError('Google Flow 登录已失效，服务端正在恢复，稍后自动重试', requeue=True)
        elif charged == 'no' and nxt in ('retry', 'retry_after') and attempt < 2:
            time.sleep(RETRY_DELAY * (attempt + 1)); continue
        # Never re-run a paid generation that might already be billed.
        raise ClipError(f'Flow {what}失败（退出码 {code}，扣费状态 {charged}）：{why}')

def render_clip(job, shot, out, aspect, frame=None):
    if CAP < 1: raise ClipError('未配置 H3_FLOW_MAX_CREDITS_PER_CLIP，拒绝生成')
    render(job, clip_args(shot['seconds'], aspect, out, CAP, frame) + ['--', shot['prompt']], out, '视频生成')   # '--': a prompt can never be read as an option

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
    subprocess.run(['ffmpeg', '-y', '-nostdin', '-loglevel', 'error', '-sseof', '-0.5', '-i', str(clip), '-update', '1', '-q:v', '1', str(png)], check=True, capture_output=True)

def finish(job, tmp, sha, image=False):
    """Publish a finished file to media.py and mark the job done in one transaction."""
    t = server.now()
    with server.db() as c:
        if not c.execute("UPDATE jobs SET state='done',progress=100,message=?,media_sha=?,deadline=NULL,updated=? WHERE id=? AND lease=? AND state='running'",
                         ('已完成（Google Flow）', sha, t, job['id'], job['lease'])).rowcount: raise LeaseLost()
        os.replace(tmp, media.path(server.DATA, job['id'], image))
        if not image: media.PREVIEW_WAKE.set()

def sha_of(f):
    f.seek(0); return hashlib.file_digest(f, 'sha256').hexdigest()

def stitch(job, fp, n, scratch):
    jid = job['id']
    listing = scratch / 'list.txt'
    listing.write_text(''.join(f"file '{checkpoints.path(server.DATA, jid, i, fp)}'\n" for i in range(n)))
    tmp = server.DATA / 'media' / ('put-flow-' + jid + '.part')   # media.initialize() sweeps stale put-*.part
    try:
        subprocess.run(['ffmpeg', '-y', '-nostdin', '-loglevel', 'error', '-f', 'concat', '-safe', '0', '-i', str(listing),
                        '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '18', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-b:a', '192k',
                        '-movflags', '+faststart', '-f', 'mp4', str(tmp)], check=True, capture_output=True)
        with tmp.open('rb') as f:
            if not media.video_file(f, tmp.stat().st_size): raise ClipError('拼接结果不是有效 MP4')
            sha = sha_of(f)
        finish(job, tmp, sha)
    finally:
        tmp.unlink(missing_ok=True)

def process_video(job, scratch):
    jid, shots, fp = job['id'], json.loads(job['shots']), checkpoints.spec(job)
    aspect = '9:16' if re.search(r'竖屏|9:16|portrait', job['brief'] or job['prompt'], re.I) else '16:9'
    for ix, shot in enumerate(shots):
        clip = checkpoints.path(server.DATA, jid, ix, fp)
        if have(job, ix, clip):
            beat(job, int(4 + 85 * (ix + 1) / len(shots)), f'已有第 {ix + 1}/{len(shots)} 镜，无需重新生成')
            continue
        beat(job, int(4 + 85 * ix / len(shots)), f'Flow 正在生成第 {ix + 1}/{len(shots)} 镜')
        frame = None
        # Same continuity rule as the GPU worker: a shot that is not a cut continues from the previous shot's last frame.
        if ix and not (shot.get('cut') is True and job['route'] != 'continuous'):
            frame = scratch / f'{ix}.png'; last_frame(checkpoints.path(server.DATA, jid, ix - 1, fp), frame)
        out = scratch / f'{ix}.mp4'
        render_clip(job, shot, out, aspect, frame)
        keep(job, ix, out)
    beat(job, 95, '正在拼接成片')
    stitch(job, fp, len(shots), scratch)

def process_image(job, scratch):
    shot = json.loads(job['shots'])[0]
    out = scratch / 'image.png'
    beat(job, 10, 'Flow 正在生成图片')
    # The director's English visual prompt is the one written for a text-to-image model; fall back to the Chinese description.
    render(job, image_args(RATIOS.get(job['aspect'] or 'landscape', '4:3'), out) + ['--', shot.get('h3_prompt') or shot['prompt']], out, '图片生成')
    beat(job, 92, '图片已生成，正在保存')
    tmp = server.DATA / 'media' / ('put-flow-' + job['id'] + '.part')
    try:
        shutil.copyfile(out, tmp)
        with tmp.open('rb') as f:
            if not media.png_file(f, tmp.stat().st_size): raise ClipError('Flow 返回的文件不是有效 PNG')
            sha = sha_of(f)
        finish(job, tmp, sha, image=True)
    finally:
        tmp.unlink(missing_ok=True)

def process(job):
    scratch = server.DATA / 'flow-scratch' / job['id']
    scratch.mkdir(parents=True, mode=0o700, exist_ok=True)
    try:
        (process_image if job['precision'] == 'image-bf16' else process_video)(job, scratch)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)

def release(job, state, msg):
    with server.db() as c:
        c.execute("UPDATE jobs SET state=?,message=?,lease=NULL,wid=NULL,deadline=NULL,updated=? WHERE id=? AND lease=? AND state='running'", (state, msg[:360], server.now(), job['id'], job['lease']))

def claim():
    t = server.now()
    with server.db() as c:
        # Images are quick and cost nothing, so they go first; gflow's profile lock allows one generation at a time.
        r = c.execute("SELECT * FROM jobs WHERE state='queued' AND renderer='flow' ORDER BY precision='image-bf16' DESC,created,id LIMIT 1").fetchone()
        if not r: return None
        if (r['tries'] or 0) >= MAX_TRIES:
            c.execute("UPDATE jobs SET state='failed',message=?,updated=? WHERE id=?", ('Flow 任务多次中断，已停止以免重复扣除积分；请到 Flow 项目核对后重新提交。', t, r['id']))
            return None
        c.execute("UPDATE jobs SET state='running',message='Flow 已领取任务',progress=0,wid=?,gpu=?,lease=?,deadline=?,updated=?,tries=tries+1 WHERE id=?",
                  (WID, IMAGE_NAME if r['precision'] == 'image-bf16' else VIDEO_NAME, secrets.token_urlsafe(24), t + 900, t, r['id']))
        return c.execute('SELECT * FROM jobs WHERE id=?', (r['id'],)).fetchone()

def probe():
    """(True|False|None, why). None: another gflow process holds the profile (e.g. the owner is signing in): no verdict."""
    try:
        code, out, err = run(['auth', 'status', '--profile', PROFILE], limit=120)
    except ClipError:
        return False, '登录状态检查超时'
    if code == 11: return None, ''
    return code == 0, '' if code == 0 else ((out or err).strip().splitlines() or ['未登录'])[-1]

renewed = float('-inf')
def check_auth():
    """Keep the saved Google session alive without anyone: probe, renew when due or failing, record the verdict."""
    global renewed
    ok, why = probe()
    if ok is None: return None
    if time.monotonic() - renewed > (RENEW_EVERY if ok else RENEW_RETRY):
        renewed = time.monotonic()
        try: run(['auth', 'renew', '--profile', PROFILE], limit=300)   # free; a revoked session still needs the one-time sign-in
        except ClipError: pass
        ok, why = probe()
        if ok is None: return None
    set_auth(ok, why)
    return ok

def work(job):
    try:
        process(job)
    except LeaseLost:
        print('lease lost', job['id'], flush=True)
    except ClipError as e:
        if e.requeue: set_auth(False, str(e))
        release(job, 'queued' if e.requeue else 'failed', str(e))
    except Exception as e:
        print('flow job failed:', type(e).__name__, e, flush=True)
        release(job, 'failed', 'Flow 渲染失败，已停止。已生成的镜头会保留；请核对 Flow 项目后重新提交。')

def main():
    if 'DISPLAY' not in os.environ and not os.environ.get('H3_FLOW_BIN'): sys.exit('需要显示环境：xvfb-run -a python3 flow_worker.py')
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    server.setup()
    print(f'flow worker: video={MODEL} cap={CAP}/clip image={IMAGE_MODEL} profile={PROFILE} home={HOME}', flush=True)
    next_auth, signed_in = 0, False
    while True:
        beat()
        if time.monotonic() >= next_auth:
            signed_in = check_auth() or False
            next_auth = time.monotonic() + (AUTH_EVERY if signed_in else SIGNED_OUT_EVERY)
        with server.db() as c:
            row = c.execute('SELECT auth FROM flow_status WHERE id=1').fetchone()
        job = claim() if row and row['auth'] else None   # never claim (and never spend) without a verified session
        if job: work(job)
        else:
            if Path(sys.argv[0]).resolve().parent != RELEASE: sys.exit(0)   # a new release was deployed: systemd restarts us into it
            time.sleep(5)

def quote(seconds=8):
    """Free: cap 0 makes gflow refuse right after reading Flow's own quote, before anything is submitted."""
    scratch = server.DATA / 'flow-scratch'; scratch.mkdir(parents=True, mode=0o700, exist_ok=True)
    code, o, err = run(clip_args(seconds, '16:9', scratch / 'quote.mp4', 0) + ['--', 'quote only'], limit=300)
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
    if rc == 0:
        rc = subprocess.call([BIN, 'auth', 'status', '--profile', PROFILE], env=env())
    print('登录完成，Flow 将在 30 秒内自动启用。' if rc == 0 else '登录未完成，请重新运行。')
    sys.exit(rc)

if __name__ == '__main__':
    cmd = sys.argv[1:2]
    if cmd == ['quote']: quote(int(sys.argv[2]) if sys.argv[2:3] else 8)
    elif cmd == ['login']: login()
    else: main()
