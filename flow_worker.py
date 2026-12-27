#!/usr/bin/env python3
"""Google Flow renderer for videos and images, run as its own process (never inside the web service).

The browser and the owner's Google session live here, not in server.py. It claims renderer='flow' jobs from the shared SQLite and
renders them with gflow-cli: one billed Flow clip per video shot (each kept as a checkpoint, so a crash never re-bills a
finished shot) stitched by ffmpeg, or one Nano Banana image. The result goes to media.py; everything after is the normal pipeline.

Sign-in state is internal: this process keeps a persistent gflow profile, renews it (`gflow auth renew`, free, no browser
prompt) and reports it in flow_status / GET /api/health. Flow jobs are only claimed, and the site only offers Flow, while a
verified session exists. The one human step is the Google sign-in:  python3 flow_worker.py login

Service:      xvfb-run -a python3 flow_worker.py      (deploy/h3-flow.service)
Estimate:     python3 flow_worker.py quote [seconds] [t2v|i2v|r2v] [--project SCRATCH_ID]
"""
import json, os, random, re, secrets, shutil, signal, sys, threading, time
from pathlib import Path
if __name__ == '__main__':
    sys.modules.setdefault('flow_worker', sys.modules[__name__])
import checkpoints, db_runtime, director, flow_api_runner, flow_cli, flow_pacing, flow_parallel, imgapi, media, refine, refs, server, usage_ledger, videoapi
import studio_stations
import flow_dispatch, flow_handoff, guest_video, image_routing, strict_flow

_venv = Path('/opt/h3-studio/flow-venv/bin/gflow')
BIN = os.environ.get('H3_FLOW_BIN') or (str(_venv) if _venv.is_file() else 'gflow')   # deploy/install-flow.sh puts it in the venv
MODEL = os.environ.get('H3_FLOW_MODEL', 'omni-1.2-flash')           # video, fixed by config, never a user choice
RESOLUTION = os.environ.get('H3_FLOW_RESOLUTION', '720p')             # the credit estimate (director.flow_credits) is for 720p
BROWSERS = os.environ.get('PLAYWRIGHT_BROWSERS_PATH', '/opt/h3-studio/flow-browsers')   # bundled Chromium, installed by deploy/install-flow.sh
HOME = os.environ.get('H3_FLOW_HOME', '/var/lib/h3-flow')          # GFLOW_CLI_HOME: the persistent Google session lives here
PROFILE = os.environ.get('H3_FLOW_PROFILE', 'studio')
IMAGE_MODEL = strict_flow.IMAGE_MODEL
PROFILES_ENV = os.environ.get('H3_FLOW_PROFILES', '').strip()
API_WORKERS = max(1, int(os.environ.get('H3_FLOW_API_WORKERS', '12')))
VIDEO_API_MAX = max(1, int(os.environ.get('H3_FLOW_VIDEO_API_MAX', '8')))
VIDEO_API_RPM = max(0, int(os.environ.get('H3_VIDEO_API_RPM', '8')))
OVERFLOW_IMAGE = os.environ.get('H3_FLOW_OVERFLOW_IMAGE', '1') != '0'
OVERFLOW_VIDEO = os.environ.get('H3_FLOW_OVERFLOW_VIDEO', '1') != '0'
FLOW_VIDEO_ONLY = os.environ.get('H3_FLOW_VIDEO_ONLY', '1') != '0'
FLOW_IMAGE_VIA_API = os.environ.get('H3_FLOW_IMAGE_VIA_API', '0') != '0'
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
NAMES = {'omni-1.2-flash': 'Omni 1.2 Flash', 'omni-1.2': 'Omni 1.2', 'omni-flash': 'Omni Flash'}
VIDEO_NAME, IMAGE_NAME = f'Flow {NAMES.get(MODEL, MODEL)}', strict_flow.IMAGE_NAME
RATIOS = {'square': '1:1', 'landscape': '4:3', 'portrait': '3:4', '1:1': '1:1', '4:3': '4:3', '3:4': '3:4', '16:9': '16:9', '9:16': '9:16'}
AUTH_EVERY, SIGNED_OUT_EVERY = 600, 30        # seconds between session probes (a probe is a cookie check: no browser, no credits)
CREDITS_EVERY, CREDITS_RETRY = 600, 300       # seconds between free Flow credit balance refreshes
RENEW_EVERY, RENEW_RETRY = 6 * 3600, 1800     # healthy sessions are refreshed this often; a failing one is retried this often
RETRY_DELAY = 30                               # seconds x attempt, only for failures gflow itself marks charged: no
BEAT_DB_EVERY = 300                            # Contract B: SQLite flow_status write ceiling interval (heartbeat file updates every 5s)
HEARTBEAT_FILE = '.flow-heartbeat.json'
RELEASE = Path(sys.argv[0]).resolve().parent

_api_state_lock = threading.Lock()
_api_cooldown = {'video': 0.0, 'image': 0.0}
_api_streak = {'video': 0, 'image': 0}
_video_next_launch = 0.0
_video_api_inflight = 0
_api_active = 0
_rate_retries = {}
_stopping = threading.Event()
_beat_lock = threading.Lock()
_beat_state = {'sig': None, 'db_ts': 0, 'db_seen': None}
renewed = float('-inf')

# Re-export split CLI & API runner symbols so all existing callers and tests stay 100% compatible.
LeaseLost = flow_cli.LeaseLost
ClipError = flow_cli.ClipError
FlowUnavailable = flow_cli.FlowUnavailable
FlowWafRefusal = flow_cli.FlowWafRefusal
ClipDeliveryError = flow_cli.ClipDeliveryError
clip_len = flow_cli.clip_len
env = flow_cli.env
run = flow_cli.run
envelope = flow_cli.envelope
clip_args = flow_cli.clip_args
image_args = flow_cli.image_args
recover_clip = flow_cli.recover_clip
render = flow_cli.render
check_credits = flow_cli.check_credits
probe = flow_cli.probe
check_auth = flow_cli.check_auth
last_frame = flow_cli.last_frame
lock_home = flow_cli.lock_home
quote = flow_cli.quote
login = flow_cli.login

_parse_credits = flow_pacing.parse_credits
_note_api_backoff = flow_api_runner._note_api_backoff
_note_api_ok = flow_api_runner._note_api_ok
_api_cooling = flow_api_runner._api_cooling
next_api_cooldown_wait = flow_api_runner.next_api_cooldown_wait
_pace_video_api = flow_api_runner._pace_video_api
ref_files = flow_api_runner.ref_files
api_shots = flow_api_runner.api_shots
_record_usage = flow_api_runner._record_usage
render_clip = flow_api_runner.render_clip
keep = flow_api_runner.keep
have = flow_api_runner.have
finish = flow_api_runner.finish
sha_of = flow_api_runner.sha_of
seam_note = flow_api_runner.seam_note
stitch = flow_api_runner.stitch
process_image = flow_api_runner.process_image


def job_engine(job):
    return (job['engine'] if 'engine' in job.keys() else None) or 'auto'


def _write_heartbeat_file(data_dir, t):
    """Atomically write Contract B heartbeat file DATA/.flow-heartbeat.json without touching SQLite."""
    try:
        hb = Path(data_dir) / HEARTBEAT_FILE
        tmp = Path(data_dir) / f'{HEARTBEAT_FILE}.{os.getpid()}.{threading.get_ident()}.tmp'
        payload = json.dumps({'seen': int(t), 'pid': os.getpid(), 'strict_flow': True,
                              'guest_video': flow_dispatch.paired(PROFILE) and flow_dispatch.live_checks(),
                              'image_api': bool(imgapi.openai_keys() or imgapi.gemini_keys()),
                              'banana3': bool(imgapi.gemini_keys()), 'vertex_images': imgapi.has_vertex_image()}, separators=(',', ':')).encode('utf-8')
        try:
            tmp.write_bytes(payload)
        except FileNotFoundError:
            Path(data_dir).mkdir(parents=True, exist_ok=True)
            tmp.write_bytes(payload)
        os.replace(tmp, hb)
    except OSError:
        pass


def beat(job=None, pct=None, msg=None, *, force_db=False):
    """Heartbeat for the site (Contract B: atomic file every 5s, SQLite flow_status only on field change or >=300s) and job lease."""
    t = server.now()
    _write_heartbeat_file(server.DATA, t)
    v_api = int(videoapi.available())
    i_gem = int(bool(imgapi.has_vertex_image() or imgapi.gemini_key()))
    i_oai = int(bool(imgapi.openai_keys()))
    sig = (str(server.DATA), VIDEO_NAME, IMAGE_NAME, CAP, v_api, i_gem, i_oai)
    with _beat_lock:
        need_status = bool(force_db or _beat_state['sig'] != sig or (t - _beat_state['db_ts']) >= BEAT_DB_EVERY)
        expected_seen = _beat_state['db_seen']
    if not need_status and expected_seen is not None:
        # Read-only check (zero SQLite write lock / zero WAL writes): detect external rollback or missing row in tests.
        try:
            with server.ro_db() as rc:
                r = rc.execute('SELECT seen FROM flow_status WHERE id=1').fetchone()
            if not r or r[0] != expected_seen or (t - int(r[0] or 0)) >= BEAT_DB_EVERY:
                need_status = True
        except Exception:
            need_status = True
    if not need_status and not job:
        return
    with server.db() as c:
        if need_status:
            c.execute(
                "INSERT INTO flow_status(id,seen,auth,model,image_model,cap,video_api,image_gemini,image_openai) "
                "VALUES(1,?,0,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
                "seen=excluded.seen,model=excluded.model,image_model=excluded.image_model,cap=excluded.cap,"
                "video_api=excluded.video_api,image_gemini=excluded.image_gemini,image_openai=excluded.image_openai",
                (t, VIDEO_NAME, IMAGE_NAME, CAP, v_api, i_gem, i_oai),
            )
            with _beat_lock:
                _beat_state['sig'] = sig
                _beat_state['db_ts'] = t
                _beat_state['db_seen'] = t
        if job and not c.execute(
            "UPDATE jobs SET deadline=?,updated=?,progress=CASE WHEN ? IS NULL THEN progress ELSE MAX(COALESCE(progress,0), ?) END,"
            "message=COALESCE(?,message) WHERE id=? AND lease=? AND state='running'",
            (t + 900, t, pct, pct, msg, job['id'], job['lease']),
        ).rowcount:
            raise LeaseLost()


def set_auth(ok, msg=''):
    with server.db() as c:
        c.execute('UPDATE flow_status SET auth=?,message=? WHERE id=1', (int(ok), msg[:200]))


def set_credits(amount):
    with server.db() as c:
        c.execute('UPDATE flow_status SET credits=?,credits_seen=? WHERE id=1', (int(amount), server.now()))


def continues(job, shots, ix):
    """Same continuity rule as the GPU worker: a shot that is not a cut (and has no pinned frame) continues from the previous shot's last frame."""
    return ix > 0 and not shots[ix].get('frame') and not (shots[ix].get('cut') is True and job['route'] != 'continuous')


def _prefix_shot_err(exc, ix, total):
    if total <= 1 or str(exc).startswith(f'第 {ix + 1}/{total} 镜'):
        return exc
    p = f'第 {ix + 1}/{total} 镜：'
    if isinstance(exc, FlowUnavailable):
        return FlowUnavailable(p + str(exc), requeue=exc.requeue, profile=exc.profile, home=exc.home)
    if isinstance(exc, ClipDeliveryError):
        return ClipDeliveryError(p + str(exc), profile=exc.profile, home=exc.home)
    return ClipError(p + str(exc), requeue=exc.requeue, pre_charge=exc.pre_charge, auth_lost=exc.auth_lost, retry_after=exc.retry_after, profile=exc.profile, home=exc.home)


def process_video(job, scratch, profile=None, home=None, force_api=False, overflow_reason='', async_join_report=False):
    global _video_api_inflight
    jid, shots, fp = job['id'], json.loads(job['shots']), checkpoints.spec(job)
    qual = (job['quality'] if 'quality' in job.keys() else '') or ''
    if qual == 'refine_upscale':
        src_id = (shots[0].get('refine_source') if shots and isinstance(shots[0], dict) else '') or ''
        tmp = None
        try:
            tmp, rnote = refine.run_video_upscale(job, src_id, scratch, run, beat, discover_slots(), server.DATA)
            with tmp.open('rb') as f:
                if not media.video_file(f, tmp.stat().st_size):
                    raise ClipError('精修结果不是有效 MP4')
                sha = sha_of(f)
            finish(job, tmp, sha, note=rnote, name='Flow 1080p 无损精修', by='Flow 1080p 无损精修')
            return
        except LeaseLost:
            raise
        except Exception as exc:
            raise ClipDeliveryError(str(exc)[:320]) from exc
        finally:
            if tmp:
                Path(tmp).unlink(missing_ok=True)
    eng = job_engine(job)
    is_api = (eng == 'api' or force_api)
    raw_aspect = ((job['aspect'] if 'aspect' in job.keys() else None) or '').strip().lower()
    aspect = '9:16' if raw_aspect in ('portrait', '9:16') else ('16:9' if raw_aspect in ('landscape', '16:9') else ('9:16' if re.search(r'竖屏|竖版|9:16|抖音|小红书|portrait', job['brief'] or job['prompt'], re.I) else '16:9'))
    chains = flow_parallel.partition_shot_chains(job, shots, continues)
    extra_slots, extra_api, slot_bindings, workers = [], 0, None, 1
    cap = flow_parallel.shot_concurrency_limit()
    if len(chains) >= 2 and cap > 1 and not guest_video.pinned(job):
        if is_api:
            with _api_state_lock:
                avail = max(1, VIDEO_API_MAX - max(0, _video_api_inflight - 1))
                workers = flow_parallel.resolve_shot_concurrency(chains, is_api=True, video_api_max=avail)
                extra_api = max(0, workers - 1)
                _video_api_inflight += extra_api
        else:
            extra_slots = flow_parallel.acquire_extra_slots(_live_slots, _slots_lock, profile or PROFILE, home or HOME, min(cap, len(chains)) - 1, can_claim_fn=lambda s: PACER.can_claim(s.name))
            workers = flow_parallel.resolve_shot_concurrency(chains, is_api=False, extra_slots=len(extra_slots))
            if workers > 1:
                slot_bindings = [(profile, home), *((s.name, s.home) for s in extra_slots[:workers - 1])]
    tracker = flow_parallel.ProgressTracker(len(shots), beat, job)

    def _run_shot(ix, s_prof, s_home):
        if _stopping.is_set():
            raise SystemExit(0)
        shot, clip = shots[ix], checkpoints.path(server.DATA, jid, ix, fp)
        if have(job, ix, clip):
            tracker.report(f'已有第 {ix + 1}/{len(shots)} 镜，无需重新生成', advance=True)
            return False
        label = ('Vertex AI' if imgapi.has_vertex_video() else 'Gemini API') if is_api else 'Flow'
        tracker.report(f'{label} 正在生成第 {ix + 1}/{len(shots)} 镜')
        frame = ref_files([shot['frame']])[0] if shot.get('frame') else None
        if ix == 0 and guest_video.pinned(job) and job['parent'] and job['total_seconds'] > job['seconds']:
            frame = scratch / 'previous.png'
            last_frame(flow_api_runner.guest_parent(job), frame)
        if frame is None and continues(job, shots, ix):
            frame = scratch / f'{ix}.png'
            last_frame(checkpoints.path(server.DATA, jid, ix - 1, fp), frame)
        out = scratch / f'{ix}.mp4'
        ep, eh = (s_prof if s_prof is not None else profile), (s_home if s_home is not None else home)
        try:
            render_clip(job, ix, fp, shot, out, aspect, frame, profile=ep, home=eh, force_api=force_api, overflow_reason=overflow_reason)
        except ClipError as exc:
            if exc.profile is None and exc.home is None and (ep is not None or eh is not None):
                exc.profile, exc.home = ep, eh
            raise _prefix_shot_err(exc, ix, len(shots)) from exc
        up = bool(qual == 'refine_pro' and not guest_video.pinned(job) and not is_api
                  and refine.maybe_upscale_pro_clip(job, jid, ix, len(shots), out, scratch, run, beat, ep or PROFILE, eh or HOME))
        keep(job, ix, out)
        tracker.report(f'已完成第 {ix + 1}/{len(shots)} 镜', advance=True)
        return up

    try:
        res_flags = flow_parallel.execute_shot_chains(
            chains, _run_shot, max_workers=workers, slot_bindings=slot_bindings, stopping=_stopping,
            on_thread_exit=db_runtime.close_thread_connections,
            error_rank=lambda e: 0 if isinstance(e, (SystemExit, KeyboardInterrupt)) else 1 if isinstance(e, LeaseLost) else 2 if isinstance(e, ClipDeliveryError) else 3,
        )
    finally:
        if extra_api:
            with _api_state_lock:
                _video_api_inflight = max(0, _video_api_inflight - extra_api)
        flow_parallel.release_extra_slots(extra_slots, _slots_lock)
    beat(job, 95, '正在拼接成片')
    stitch(job, fp, shots, async_join_report=async_join_report)
    if qual == 'refine_pro' and any(res_flags):
        with server.db() as c:
            c.execute("UPDATE jobs SET gpu='Flow 1080p 高阶精修' WHERE id=? AND state='done'", (jid,))


def signed_in():
    with server.ro_db() as c:
        r = c.execute('SELECT auth FROM flow_status WHERE id=1').fetchone()
    return bool(r and r['auth'])


def process(job, profile=None, home=None, force_api=False, overflow_reason='', async_join_report=False):
    scratch = server.DATA / 'flow-scratch' / job['id']
    scratch.mkdir(parents=True, mode=0o700, exist_ok=True)
    try:
        if job['precision'] == 'image-bf16':
            process_image(job, scratch, profile=profile, home=home, force_api=force_api, overflow_reason=overflow_reason)
        else:
            process_video(job, scratch, profile=profile, home=home, force_api=force_api, overflow_reason=overflow_reason, async_join_report=async_join_report)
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
        c.execute(
            "UPDATE jobs SET state=?,message=?,lease=NULL,wid=NULL,deadline=NULL,updated=?,"
            "tries=CASE WHEN ?='queued' THEN MAX(COALESCE(tries,0)-1,0) ELSE tries END WHERE id=? AND lease=? AND state='running'",
            (state, msg[:360], server.now(), state, job['id'], job['lease']),
        )
    if state == 'queued':
        db_runtime.notify_wake(server.DATA, 'flow')


def requeue_tail(job, msg, *, delay=0):
    """Send a confirmed pre-charge rate-limited/transient job to the tail of the flow queue so Flow or a cooled-down API retries it."""
    t = server.now()
    with server.db() as c:
        c.execute(
            "UPDATE jobs SET state='queued',message=?,gpu=NULL,lease=NULL,wid=NULL,deadline=NULL,updated=?,queue_at=?,"
            "tries=MAX(COALESCE(tries,0)-?,0) WHERE id=? AND lease=? AND state='running'",
            (msg[:360], t, t+delay, 0 if delay else 1, job['id'], job['lease']),
        )
    db_runtime.notify_wake(server.DATA, 'flow')


def has_online_h3():
    with server.ro_db() as c:
        return bool(c.execute('SELECT 1 FROM workers WHERE seen>? LIMIT 1', (server.now() - 100,)).fetchone())


def _video_refs_ok_for_api(job):
    rl = json.loads(job['refs'] or '[]')
    if len(rl) > 6:
        return False
    for sh in json.loads(job['shots'] or '[]'):
        if isinstance(sh, dict) and (len(sh.get('refs') or []) > 6 or sh.get('end_frame')):
            return False
    return True


def claim(owner_images_only=False, wid=None, flow_only=False, api_only=False, allow_overflow=False, allow_cooldown_overflow=False, allow_video=True, allow_image=True, lane=0):
    t = server.now()
    worker_id = wid or ('flow:api' if api_only else WID)
    only = ''
    has_v_img, has_v_vid = imgapi.has_vertex_image(), imgapi.has_vertex_video()
    has_gem, has_oai = bool(imgapi.gemini_key()), bool(imgapi.openai_keys())
    has_img_api, has_vid_api = bool(has_v_img or has_gem or has_oai), bool(has_v_vid or has_gem)
    if api_only:
        parts = []
        if allow_image:
            img_engs = [e for e, ok in (('vertex', has_v_img), ('gemini', has_v_img or has_gem), ('openai', has_oai)) if ok]
            if has_oai or has_gem:
                parts.append("(precision='image-bf16' AND engine='image-api')")
            if has_gem:
                parts.append("(precision='image-bf16' AND engine='banana3')")
            if (FLOW_VIDEO_ONLY or (allow_overflow and OVERFLOW_IMAGE)) and has_img_api:
                img_engs.append('auto')
            if img_engs:
                parts.append(f"(precision='image-bf16' AND COALESCE(engine,'auto') IN ({','.join(repr(e) for e in img_engs)}) AND COALESCE(quality,'') NOT IN ('refine_pro','refine_upscale'))")
                parts.append(f"(precision='image-bf16' AND COALESCE(quality,'') IN ('refine_pro','refine_upscale') AND COALESCE(engine,'auto') IN ('gemini','openai'))")
        if allow_video:
            vid_engs = ['api'] if has_vid_api else []
            if allow_overflow and OVERFLOW_VIDEO and has_vid_api:
                vid_engs.append('auto')
            if vid_engs:
                parts.append(f"(COALESCE(precision,'quantized')!='image-bf16' AND parent IS NULL AND COALESCE(quality,'') NOT IN ('refine_upscale','refine_pro') AND COALESCE(engine,'auto') IN ({','.join(repr(e) for e in vid_engs)}))")
        if not parts:
            return None
        only = ' AND (' + ' OR '.join(parts) + ')'
    elif owner_images_only:
        parts = []
        img_engs = [e for e, ok in (('gemini', has_v_img or has_gem), ('openai', has_oai), ('auto', has_img_api)) if ok]
        if img_engs:
            parts.append(f"(precision='image-bf16' AND COALESCE(engine,'auto') IN ({','.join(repr(e) for e in img_engs)}))")
        if has_vid_api:
            parts.append("(COALESCE(precision,'quantized')!='image-bf16' AND parent IS NULL AND COALESCE(quality,'')!='refine_upscale' AND COALESCE(engine,'auto') IN ('auto','api'))")
        if not parts:
            return None
        only = ' AND (' + ' OR '.join(parts) + ')'
    elif flow_only:
        if FLOW_VIDEO_ONLY and has_img_api:
            # Browser slots retain explicit Flow images even when auto images go to the API pool.
            only = (" AND (engine='flow' OR (COALESCE(engine,'auto')='auto' AND "
                    "(COALESCE(precision,'quantized')!='image-bf16' OR COALESCE(quality,'') IN ('refine_pro','refine_upscale'))))")
        else:
            only = " AND COALESCE(engine,'auto') IN ('auto','flow')"
        if not lane and flow_handoff.local_delay(PACER, worker_id.removeprefix('flow:')):
            only += (" AND visitor IS NULL AND engine='flow' AND COALESCE(quality,'') NOT IN ('refine_upscale','refine_pro')"
                     " AND (precision!='image-bf16' OR COALESCE(refs,'[]')!='[]')")
            worker_id = 'flow:ego'
    if not (flow_only and lane in (1, 2) and flow_dispatch.paired(worker_id.removeprefix('flow:'))):
        only += " AND guest_flow=0"
    ready = " WHERE state='queued' AND renderer='flow' AND (queue_at IS NULL OR queue_at<=?)" + only
    with server.ro_db() as rc:
        if not rc.execute("SELECT 1 FROM jobs" + ready + " LIMIT 1", (t,)).fetchone():
            return None
    with server.db() as c:
        order = (studio_stations.ORDER if flow_only and FLOW_VIDEO_ONLY else
                 "COALESCE(archived,0) ASC,precision='image-bf16' DESC,COALESCE(queue_at,created),rowid")
        if lane and flow_only:
            order = studio_stations.priority(c) + order
        rows = c.execute("SELECT * FROM jobs" + ready + " ORDER BY " + order + " LIMIT 16", (t,)).fetchall()
        # A private editor check must not be consumed by another lane, or
        # prevent it from picking up the next ordinary request.
        r = next((cand for cand in rows if flow_dispatch.probe_lane(cand) in (None,lane)
                  and not (api_only and cand['precision'] != 'image-bf16' and not _video_refs_ok_for_api(cand))), None)
        if not r:
            return None
        if lane:
            if not flow_only or api_only or not wid:
                raise ValueError('Expected a browser worker')
            worker_id = flow_dispatch.admit(c, r, wid, lane, PACER, t)
            if not worker_id:
                return None
        eng = job_engine(r)
        if (r['tries'] or 0) >= MAX_TRIES:
            n = 'Flow 任务多次中断，已停止以免重复扣除积分'
            if not (gpu_ok(r) and eng == 'auto'):
                c.execute("UPDATE jobs SET state='failed',message=?,updated=? WHERE id=?", (n + '；请重新提交。', t, r['id']))
            else:
                c.execute(TO_GPU + 'WHERE id=?', (n + '，已自动回退 H3 GPU', n + '，已自动回退 H3 GPU', t, r['id']))
            return None
        vid_api_name = videoapi.VERTEX_NAME if has_v_vid else videoapi.NAME
        if eng in image_routing.ENGINES:
            gpu_label = image_routing.LABELS[eng]
        elif api_only and eng == 'auto':
            img_asp = RATIOS.get(((r['aspect'] if 'aspect' in r.keys() else '') or '').strip().lower(), '')
            prefer_vertex_img = bool(img_asp) and img_asp not in imgapi.OPENAI_SIZE
            img_lbl = (imgapi.NAMES['vertex'] if has_v_img else imgapi.NAMES['gemini'] if has_gem else imgapi.NAMES['openai']) if prefer_vertex_img else (imgapi.NAMES['openai'] if has_oai else imgapi.NAMES['vertex'] if has_v_img else imgapi.NAMES['gemini'])
            gpu_label = img_lbl if r['precision'] == 'image-bf16' else vid_api_name
        else:
            gpu_label = imgapi.NAMES.get(eng, IMAGE_NAME) if r['precision'] == 'image-bf16' else (vid_api_name if eng == 'api' else VIDEO_NAME)
        claimed = c.execute(
            "UPDATE jobs SET state='running',message=?,progress=0,wid=?,gpu=?,lease=?,deadline=?,updated=?,tries=tries+1 "
            "WHERE id=? AND state='queued' AND renderer='flow' RETURNING *",
            (f'{gpu_label} 已领取任务', worker_id, gpu_label, secrets.token_urlsafe(24), t + 900, t, r['id']),
        ).fetchone()
        if lane and worker_id == 'flow:ego' and claimed:
            c.execute('INSERT OR REPLACE INTO station_jobs VALUES(?,?,?)', (claimed['id'],lane,t))
            return dict(claimed, ego_lane=lane)
        return claimed


def gpu_ok(job):
    """Only a plain video without reference images can be rendered by the GPU path."""
    if job['precision'] == 'image-bf16' or job['frame'] or job['refs']:
        return False
    return not any(isinstance(sh, dict) and (sh.get('frame') or sh.get('refs')) for sh in json.loads(job['shots'] or '[]'))


def work(job, profile=None, home=None, force_api=False, overflow_reason='', slot=None, async_join_report=False):
    eng = job_engine(job)
    video = gpu_ok(job) and eng == 'auto'
    t_job = time.monotonic()
    kind = 'image' if job['precision'] == 'image-bf16' else 'video'
    try:
        if guest_video.pinned(job) and (not guest_video.valid(job) or not flow_handoff.eligible(job, profile or PROFILE)):
            raise ClipDeliveryError('访客视频工位未确认，未切换通道')
        if force_api and eng == 'flow':
            raise ClipError('指定 Flow 的任务不可转入其他通道', pre_charge=True)
        process(job, profile=profile, home=home, force_api=force_api, overflow_reason=overflow_reason, async_join_report=async_join_report)
        with _api_state_lock:
            _rate_retries.pop(job['id'], None)
        print(f'flow job done id={job["id"][:8]} kind={kind} slot={profile or ("api" if force_api else PROFILE)} dur={time.monotonic() - t_job:.1f}s', flush=True)
        if slot is not None and not force_api:
            db_runtime.notify_wake(server.DATA, 'flow')
    except flow_cli.ReviewPending:
        release(job, 'queued', 'Flow 账号待复查，已保留原单，尚未提交。冷却结束后先核对页面。')
    except flow_cli.Unclaimed:
        # Scratch files have been removed. A late webhook cannot claim the
        # withdrawn ticket. Requeue under the original lease only.
        release(job, 'queued', '网页无人领取，已交回原队列')
    except LeaseLost:
        print('lease lost', job['id'], flush=True)
    except ClipDeliveryError as e:
        with _api_state_lock:
            _rate_retries.pop(job['id'], None)
        release(job, 'failed', str(e))
    except ClipError as e:
        if e.auth_lost:
            _mark_auth_lost(e, fallback_slot=slot, fallback_global=(slot is None))
        if eng == 'vertex' and kind == 'image' and e.requeue and e.pre_charge and not e.auth_lost:
            # Count claims in SQLite so a worker restart cannot renew the retry budget.
            if job['tries'] < 3:
                delay = max(e.retry_after, 10 * job['tries'] + random.randint(0, 4))
                requeue_tail(job, f'{e}，将在 {delay} 秒后重试（第 {job["tries"]} 次，共 2 次）', delay=delay)
            else:
                release(job, 'failed', f'{e}，已重试 2 次，请稍后再试。')
            return
        if e.requeue and not e.auth_lost and eng == 'auto':
            with _api_state_lock:
                n = _rate_retries.get(job['id'], 0) + 1
                _rate_retries[job['id']] = n
            if n <= MAX_RATE_RETRIES:
                requeue_tail(job, f'{e}（第 {n} 次自动重试）')
                return
            with _api_state_lock:
                _rate_retries.pop(job['id'], None)
            if video and has_online_h3():
                fall_back(job, str(e))
            else:
                release(job, 'failed', str(e))
            return
        with _api_state_lock:
            _rate_retries.pop(job['id'], None)
        if video:
            fall_back(job, str(e))
        else:
            release(job, 'queued' if e.requeue and eng == 'auto' else 'failed', str(e))
    except SystemExit:
        with server.ro_db() as c:
            submitted = api_shots(c, job['id'], checkpoints.spec(job))
            handed_off = c.execute("SELECT 1 FROM jobs WHERE id=? AND lease=? AND wid='flow:ego'",
                                   (job['id'], job['lease'])).fetchone()
        if handed_off:
            release(job, 'failed', '网页接管中断，请核对原任务，勿重复生成')
            raise
        if submitted:
            release(job, 'failed', 'Gemini API 提交后服务重启，请核对结果')
        elif video:
            fall_back(job, 'Flow 服务重启')
        elif eng in image_routing.PINNED:
            release(job, 'failed', '图片接口中断，请核原单，勿重复创建')
        elif job['precision'] == 'image-bf16':
            release(job, 'queued', 'Flow 服务重启，稍后自动重试')
        else:
            release(job, 'failed', 'Flow 服务重启，任务不会自动重跑以免重复扣积分，请重新提交。')
        raise
    except Exception as e:
        print('flow job failed:', type(e).__name__, imgapi.scrub(e), flush=True)
        with server.ro_db() as c:
            submitted = api_shots(c, job['id'], checkpoints.spec(job))
        if video and submitted:
            release(job, 'failed', 'Gemini API 提交后处理失败，请核对原片')
        elif video:
            fall_back(job, f'渲染出错 {type(e).__name__}')
        else:
            release(job, 'failed', 'Flow 渲染失败，请稍后重新提交。')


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
        snap = [(s.name, bool(s.signed_in), s.credits, s.msg, getattr(s,'ego_workers',1)) for s in slots]
    any_ok = any(ok for _, ok, _, _, _ in snap)
    msgs = [m for _, ok, _, m, _ in snap if not ok and m]
    known = [cr for _, ok, cr, _, _ in snap if ok and cr is not None]
    total_cr = sum(known) if known else None
    accts = []
    for n, ok, cr, _, workers in snap:
        ps = PACER.slot_status(n)
        item = {'name': n, 'online': ok, 'credits': cr, 'hourly_used': ps['hourly_used'], 'hourly_limit': ps['hourly_limit']}
        if workers == 2:
            item['ego_workers'] = 2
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


def _join_threads(threads, total_timeout=15.0):
    db_runtime.join_threads(threads, total_timeout)


def _compute_slot_wake(slot):
    if slot.signed_in:
        rem = PACER.next_ready_delay(slot.name)
        if rem > 0.0:
            return min(5.0, max(0.05, rem))
    return 5.0


def _compute_api_wake(slots):
    cands = [5.0]
    api_rem = next_api_cooldown_wait()
    if api_rem is not None and api_rem > 0.0:
        cands.append(max(0.05, api_rem))
    pool_rem = PACER.min_pool_cooldown(slots, _slots_lock)
    if pool_rem is not None and pool_rem > 0.0:
        cands.append(max(0.05, pool_rem))
    return min(cands)


def restore_pacing():
    # The two live editors have explicit account timers and fresh page
    # checks. An old error string (possibly from another job) is not a timer.
    monitored = flow_dispatch.paired(PROFILE) and flow_dispatch.live_checks()
    PACER.seed_from_db(server.ro_db, PROFILE, infer_refusal=not monitored)
    flow_handoff.restore(PACER)


def main():
    if 'DISPLAY' not in os.environ and not os.environ.get('H3_FLOW_BIN'):
        sys.exit('需要显示环境：xvfb-run -a python3 flow_worker.py')
    _stopping.clear()
    stopping = _stopping
    imgapi.hold_keys()
    lock_home()
    server.setup()
    restore_pacing()
    wake_path = db_runtime.wake_socket_path(server.DATA, 'flow')
    wake = db_runtime.WakeHub(wake_path, stop_event=stopping).start()
    _sig_once = [False]

    def _on_term(*_):
        if not _sig_once[0]:
            _sig_once[0] = True
            stopping.set()
            db_runtime.notify_wake(wake_path)

    signal.signal(signal.SIGTERM, _on_term)
    signal.signal(signal.SIGINT, _on_term)
    beat(force_db=True)

    global _live_slots
    slots, slot_keys, threads = [], set(), []
    _live_slots = slots

    def _work_async(job, **kw):
        return work(job, async_join_report=True, **kw)

    def flow_slot_loop(slot, paired=False):
        next_auth, next_credits = 0.0, 0.0
        while not stopping.is_set():
            did_work = False
            try:
                did_work, next_auth, next_credits = flow_parallel.run_slot_tick(
                    slot, slots, _slots_lock, stopping=stopping, next_auth=next_auth, next_credits=next_credits,
                    auth_every=AUTH_EVERY, signed_out_every=SIGNED_OUT_EVERY, credits_every=CREDITS_EVERY,
                    credits_retry=CREDITS_RETRY, check_auth_fn=check_auth, check_credits_fn=check_credits,
                    claim_fn=lambda **kw: claim(lane=1 if paired else 0, **kw),
                    work_fn=_work_async, sync_slots_fn=sync_slots,
                    can_claim_fn=lambda s: PACER.can_claim(s.name) or (not paired and flow_handoff.local_delay(PACER, s.name)),
                )
            except Exception as exc:
                print(f'flow slot {slot.name} error:', type(exc).__name__, imgapi.scrub(exc), flush=True)
            if not did_work:
                wake.wait(_compute_slot_wake(slot))

    def companion_loop(slot):
        # A second consumer, never a second account. Only the primary probes
        # session/credit state or runs the original local browser driver.
        while not stopping.is_set():
            job = None
            try:
                with _slots_lock:
                    ready = slot.signed_in and not stopping.is_set() and PACER.can_claim(slot.name)
                    slot.companion_busy = ready
                if ready:
                    job = claim(wid='flow:'+slot.name, flow_only=True, lane=2)
                    if job:
                        _work_async(job, profile=slot.name, home=slot.home, slot=slot)
                        sync_slots(slots)
            except Exception as exc:
                print('Flow companion error:', type(exc).__name__, imgapi.scrub(exc), flush=True)
            finally:
                with _slots_lock:
                    slot.companion_busy = False
            if not job:
                wake.wait(_compute_slot_wake(slot))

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
                    eng = job_engine(job)
                    is_img = job['precision'] == 'image-bf16'
                    force = eng == 'auto'
                    reason = flow_pacing.overflow_note(eng, is_img, force, cool_reason, FLOW_VIDEO_ONLY, imgapi.has_vertex_video(), flow_image_via_api=FLOW_IMAGE_VIA_API)
                    with _api_state_lock:
                        _api_active += 1
                        if not is_img:
                            _video_api_inflight += 1
                    try:
                        work(job, force_api=force, overflow_reason=reason, async_join_report=True)
                    finally:
                        with _api_state_lock:
                            _api_active = max(0, _api_active - 1)
                            if not is_img:
                                _video_api_inflight = max(0, _video_api_inflight - 1)
                    continue
            except Exception as exc:
                print(f'api worker {idx} error:', type(exc).__name__, imgapi.scrub(exc), flush=True)
            wake.wait(_compute_api_wake(slots))

    def ensure_slots():
        for name, home in discover_slots():
            if (name, home) in slot_keys:
                continue
            lock_home(home)
            slot = FlowSlot(name, home)
            paired = flow_dispatch.paired(name)
            slot.ego_workers = 2 if paired else 1
            with _slots_lock:
                slots.append(slot)
                slot_keys.add((name, home))
            t = threading.Thread(target=flow_slot_loop, args=(slot,paired), name=f'flow-{name}', daemon=True)
            t.start()
            threads.append(t)
            if paired:
                companion = threading.Thread(target=companion_loop, args=(slot,), name='flow-ego-2', daemon=True)
                companion.start()
                threads.append(companion)
                print('Flow Ego Lite workers=2, shared account pacing', flush=True)
            print(f'flow slot started: profile={name} home={home}', flush=True)

    ensure_slots()
    for i in range(API_WORKERS):
        t = threading.Thread(target=api_loop, args=(i + 1,), name=f'api-{i + 1}', daemon=True)
        t.start()
        threads.append(t)
    print(
        f'flow worker: video={MODEL} cap={CAP}/clip image={IMAGE_MODEL} slots={[s.name for s in slots]} '
        f'api_workers={API_WORKERS} video_api_max={VIDEO_API_MAX} video_api_rpm={VIDEO_API_RPM} '
        f'vertex_img={imgapi.has_vertex_image()} vertex_vid={imgapi.has_vertex_video()} '
        f'gemini_keys={len(imgapi.gemini_keys())} openai_keys={len(imgapi.openai_keys())} '
        f'overflow_img={OVERFLOW_IMAGE} overflow_vid={OVERFLOW_VIDEO} flow_video_only={FLOW_VIDEO_ONLY} flow_img_api={FLOW_IMAGE_VIA_API} '
        f'flow_max_hr={PACER.max_per_hour} flow_gap={PACER.min_gap_sec}s flow_jitter={PACER.jitter_sec}s waf_cool={PACER.waf_cooldown_sec}s cool_ov={FLOW_COOLDOWN_OVERFLOW}',
        flush=True,
    )

    next_scan = time.monotonic() + 30
    while not stopping.is_set():
        beat()
        if time.monotonic() >= next_scan:
            ensure_slots()
            next_scan = time.monotonic() + 30
        if Path(sys.argv[0]).resolve().parent != RELEASE:
            with _api_state_lock:
                api_idle = (_api_active == 0)
            with _slots_lock:
                flow_idle = not any(s.busy or getattr(s,'companion_busy',False) for s in slots)
            if flow_idle and api_idle:
                stopping.set()
                break
        until = time.monotonic() + 5.0
        while not stopping.is_set() and time.monotonic() < until:
            time.sleep(min(0.2, max(0.0, until - time.monotonic())))
    wake.stop()
    _join_threads(threads, 15.0)
    db_runtime.close_thread_connections()
    sys.exit(0)


if __name__ == '__main__':
    cmd = sys.argv[1:2]
    if cmd == ['quote']:
        import argparse
        parser = argparse.ArgumentParser(description='默认只做本地估算。指定空白测试项目时读取页面报价')
        parser.add_argument('seconds', type=int, nargs='?', default=8)
        parser.add_argument('kind', choices=['t2v', 'i2v', 'r2v'], nargs='?', default='t2v')
        parser.add_argument('--project', help='原工位账号下专用的空白测试项目 ID')
        options = parser.parse_args(sys.argv[2:])
        quote(options.seconds, options.kind, options.project)
    elif cmd == ['login']:
        login()
    else:
        main()
