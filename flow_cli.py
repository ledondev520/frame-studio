"""gflow CLI subprocess wrapper, exceptions, auth/credits probes, and Flow media recovery."""
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import db_runtime
import director
import flow_handoff
import flow_pacing
import flow_retry
import flow_runtime
import guest_video
import imgapi
import media
import server


class LeaseLost(Exception):
    pass


class Unclaimed(LeaseLost):
    """The pending web ticket was atomically withdrawn before any operator got it."""


class ReviewPending(LeaseLost):
    """No generation attempted. The shared account still requires a read-only review."""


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


class DriverUnavailable(ClipError):
    """The local generation subprocess has not started."""


def _fw():
    import flow_worker
    return flow_worker


def clip_len(sec):
    fw = _fw()
    return min(fw.LENGTHS.get(fw.MODEL, (4, 6, 8)), key=lambda x: (abs(x - sec), -x))


def env(home=None):
    fw = _fw()
    return {
        **({'PLAYWRIGHT_BROWSERS_PATH': fw.BROWSERS} if os.path.isdir(fw.BROWSERS) else {}),
        **{k: v for k, v in os.environ.items() if k not in imgapi.SECRETS},
        'GFLOW_CLI_HOME': home or fw.HOME,
        'GFLOW_CLI_TELEMETRY': '0',
        'DO_NOT_TRACK': '1',
    }


def _command(binary, args, environment):
    if args[0] not in ('image', 'video', 'inspect-quote'):
        return [binary, *args]
    try:
        cli = flow_runtime.generation_cli(binary)
    except (OSError, RuntimeError) as exc:
        raise DriverUnavailable('Flow 页面驱动校验失败，请检查安装。未提交生成') from exc
    # Only this child uses the slash-command editor. A capped video reads
    # the settings label twice, including after binding the frame and prompt.
    environment['GFLOW_CLI_AGENT_CENTRIC_COMPOSER'] = '1'
    if args[0] == 'inspect-quote':
        executable = shutil.which(cli)
        if not executable:
            raise ClipError('未找到 Flow 工位驱动')
        return [str(Path(executable).with_name('python')), '-IB', str(Path(__file__).with_name('flow_quote.py')), *args[1:]]
    options = args[:args.index('--')] if '--' in args else args
    if args[0] == 'video':
        caps = [i for i, value in enumerate(options) if value.split('=', 1)[0] == '--max-credits']
        if (len(caps) != 1 or caps[0] + 1 >= len(options) or options[caps[0]] != '--max-credits'
                or not re.fullmatch('[1-9][0-9]*', options[caps[0] + 1])):
            raise ClipError('Flow 视频缺少有效积分上限。未提交生成')
    return [cli, *args]


def run(args, job=None, limit=None, home=None):
    """gflow in its own process group (it spawns the browser): heartbeat while waiting, kill the whole group on timeout/stop."""
    fw = _fw()
    if limit is None:
        limit = fw.CLIP_TIMEOUT
    if fw._stopping.is_set():
        raise SystemExit(0)
    environment = fw.env(home)
    p = subprocess.Popen(
        _command(fw.BIN, args, environment),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=environment,
        start_new_session=True,
    )
    end, next_beat = time.monotonic() + limit, time.monotonic() + 20.0
    try:
        while True:
            if fw._stopping.is_set():
                raise SystemExit(0)
            try:
                out, err = p.communicate(timeout=min(0.5, max(0.05, end - time.monotonic())))
                return p.returncode, out, err
            except subprocess.TimeoutExpired:
                now_m = time.monotonic()
                if fw._stopping.is_set():
                    raise SystemExit(0)
                if now_m >= next_beat:
                    fw.beat(job)
                    next_beat = now_m + 20.0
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
    fw = _fw()
    a = ['video', 'i2v' if frame else 'r2v' if refs else 't2v']
    if frame:
        a += ['--initial-frame', str(frame)]
        if end_frame:
            a += ['--end-frame', str(end_frame)]
    else:
        for r in refs:
            a += ['--ref', str(r)]
    dur = min(fw.clip_len(sec), 10) if (frame and end_frame) else fw.clip_len(sec)
    return a + [
        '--model', fw.MODEL, '--duration', str(dur), '--resolution', fw.RESOLUTION,
        '--aspect', aspect, '--max-credits', str(cap), '--out-dir', str(out.parent),
        '--out-file', str(out), '--json', '--profile', profile or fw.PROFILE,
    ]


def image_args(aspect, out, refs=(), profile=None):
    """t2i from text; i2i when reference images are given (each --ref is a local path, uploaded by gflow)."""
    fw = _fw()
    a = ['image', 'i2i' if refs else 't2i', '--provider', 'flow']
    for r in refs:
        a += ['--ref', str(r)]
    return a + [
        '--model', fw.IMAGE_MODEL, '--aspect', aspect, '-n', '1',
        '--out-file', str(out), '--json', '--profile', profile or fw.PROFILE,
    ]


def recover_clip(job, media_id, out, profile=None, home=None):
    fw = _fw()
    if not isinstance(media_id, str) or not re.fullmatch(r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}', media_id):
        raise ClipDeliveryError('Flow 已生成视频，但没有返回可用于取回原片的媒体编号')
    try:
        rc, _, _ = fw.run(['data', 'download', media_id, '--out', str(out.parent), '--profile', profile or fw.PROFILE, '--json'], job, home=home)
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
    fw = _fw()
    account = profile or fw.PROFILE
    relay = flow_handoff.eligible(job, account)
    started = server.now()

    def handoff(mode, reason):
        return flow_handoff.exchange(fw, job, args, out, account, home or fw.HOME, started, mode, reason)

    if job is not None and ('ego_lane' in job.keys() or guest_video.pinned(job)) and not relay:
        raise ClipDeliveryError('网页工位的账号或任务状态已变化，未提交')
    if relay:
        flow_handoff.guard(fw, job, args, out, account, home or fw.HOME, started)
        if 'ego_lane' in job.keys():
            return handoff('submit', 'parallel')
        if job['wid'] == 'flow:ego' or flow_handoff.local_delay(fw.PACER, account):
            return handoff('submit', 'pacing')
    reviewed = False
    # gflow changes the requested image extension to the format returned by Flow.
    outputs = [out, out.with_suffix('.jpg'), out.with_suffix('.jpeg')] if args[0] == 'image' else [out]
    for attempt in range(3):
        if args[0] == 'image':
            for candidate in outputs:
                candidate.unlink(missing_ok=True)
        started = server.now()
        try:
            code, o, err = fw.run(args, job, home=home)
        except (DriverUnavailable, FileNotFoundError):
            if relay:
                return handoff('submit', 'driver')
            raise
        except ClipDeliveryError:
            if relay:
                return handoff('recover', 'timeout')
            raise
        if code == 0:
            for candidate in outputs:
                if candidate.is_file():
                    fw.PACER.note_call(profile or fw.PROFILE)
                    return candidate
            if relay:
                return handoff('recover', 'missing')
            if args[0] == 'video':
                raise ClipDeliveryError('Flow 已结束但没有交付视频文件，请核对原片')
            raise ClipError(f'Flow {what}已结束，但没有找到输出文件')
        e = envelope(o)
        charged, nxt = e.get('charged', 'maybe'), e.get('next_action', 'none')
        why = imgapi.scrub(str(e.get('detail') or e.get('title') or err.strip()[-160:] or '未知错误'))[:200]
        if flow_pacing.is_waf_refusal(code, e, why):
            delay = fw.PACER.note_waf(profile or fw.PROFILE)
            print(f'flow waf cooldown slot={profile or fw.PROFILE} delay={int(delay)}s detail={why[:120]}', flush=True)
            db_runtime.notify_wake(server.DATA, 'flow')
            if flow_handoff.enabled(account):
                flow_handoff.hold(account, delay)
            if relay:
                if charged != 'no':
                    return handoff('recover', 'refusal')
                if not reviewed and attempt < 2:
                    reviewed = True
                    flow_handoff.review_refusal(fw, job, args, out, account, home or fw.HOME, started)
                    continue
                raise ClipDeliveryError('Flow 再次拒绝请求，已停止，请核对原任务')
            if args[0] == 'video' and charged != 'no':
                raise ClipDeliveryError(f'Flow 结果待核对（扣费状态 {charged}）：{why}')
            raise FlowWafRefusal(
                f'Flow 触发风控进入冷却（{max(1, int(delay // 60))} 分钟，扣费状态 {charged}）：{why}',
                pre_charge=(charged == 'no'), profile=profile, home=home,
            )
        if args[0] == 'video' and e.get('type') == 'https://gflow-cli.dev/errors/media-download' and charged == 'yes':
            try:
                return recover_clip(job, e.get('operation_id'), out, profile=profile, home=home)
            except ClipDeliveryError:
                if relay:
                    return handoff('recover', 'download')
                raise
        if args[0] == 'video' and e.get('type') == 'https://gflow-cli.dev/errors/content-policy':
            raise ClipDeliveryError(f'Flow 拒绝了这段内容：{why}')
        if (relay and args[0] == 'image' and e.get('generation_status') == 'MEDIA_GENERATION_STATUS_FAILED'
                and not e.get('media_id') and charged == 'no' and code != 4
                and e.get('type') != 'https://gflow-cli.dev/errors/content-policy'):
            # A terminal failure is already conclusive. Do not create a recovery hold or retry inline.
            raise ClipDeliveryError(flow_retry.CONFIRMED)
        if args[0] == 'video' and e.get('generation_status') == 'MEDIA_GENERATION_STATUS_FAILED':
            reasons = [str(r).strip() for r in (e.get('failure_reasons') or [e.get('error_message') or '']) if str(r).strip()]
            detail = imgapi.scrub(', '.join(reasons))[:180] or why
            if reasons and all(re.fullmatch(
                r'(?:PUBLIC_ERROR_)?(?:INTERNAL(?:_ERROR)?|BACKEND_ERROR|SERVICE_UNAVAILABLE|RESOURCE_EXHAUSTED|DEADLINE_EXCEEDED)'
                r'|migrated host reported status \d+',
                r, re.I,
            ) for r in reasons):
                raise FlowUnavailable(f'Flow 已确认生成失败（{detail}）', profile=profile, home=home)
            raise ClipDeliveryError(f'Flow 未能生成这个镜头（{detail}），请核对生成记录')
        if relay and charged != 'no' and (code in (9, 23) or not e or re.search(
                r'timeout|timed out|within [0-9]+s|after submit|download', str(e), re.I)):
            return handoff('recover', 'download' if charged == 'yes' or e.get('media_id') else 'timeout')
        if relay and flow_handoff.pre_submit(code, e):
            return handoff('submit', 'editor')
        if code == 45:
            if charged != 'no':
                raise ClipDeliveryError('Flow 积分状态待核对，请先查原任务')
            if type(e.get('quoted')) is not int:
                raise ClipError('Flow 页面报价不可读或已变化，未提交生成')
            raise ClipError(f"单镜报价 {e['quoted']} 积分，超过上限 {fw.CAP}，未扣积分", pre_charge=True)
        if code == 23 and charged == 'no':
            raise ClipError('Flow 编辑器的控件或素材状态与预期不符（退出码 23），已停止，未扣积分')
        if code in (3, 8, 12, 14) or nxt == 'reauth':
            if charged == 'no':
                raise FlowUnavailable('Google Flow 登录已失效，服务端正在恢复，稍后自动重试', requeue=True, profile=profile, home=home)
        elif charged == 'no' and nxt in ('retry', 'retry_after') and attempt < 2:
            delay = fw.RETRY_DELAY * (attempt + 1)
            if delay > 0 and fw._stopping.wait(delay):
                raise SystemExit(0)
            continue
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


def check_credits(profile=None, home=None, update_db=True):
    """Read Flow's current credit balance via gflow (spends nothing) and persist it for the studio UI."""
    fw = _fw()
    prof = profile or fw.PROFILE
    for extra in (['--json'], []):
        try:
            code, out, err = fw.run(['credits', 'user', '--profile', prof, *extra], limit=120, home=home)
        except ClipError:
            return None
        if code == 11:
            return None
        if code == 0:
            val = fw._parse_credits(out)
            if val is None:
                val = fw._parse_credits(err)
            if val is not None:
                if update_db:
                    fw.set_credits(val)
                return val
    return None


def probe(profile=None, home=None):
    """(True|False|None, why). None: another gflow process holds the profile (e.g. the owner is signing in): no verdict."""
    fw = _fw()
    try:
        code, out, err = fw.run(['auth', 'status', '--profile', profile or fw.PROFILE], limit=120, home=home)
    except ClipError:
        return False, '登录状态检查超时'
    if code == 11:
        return None, ''
    return code == 0, '' if code == 0 else ((out or err).strip().splitlines() or ['未登录'])[-1]


def check_auth(profile=None, home=None, update_db=True, slot=None):
    """Keep the saved Google session alive without anyone: probe, renew when due or failing, record the verdict."""
    fw = _fw()
    prof = profile or fw.PROFILE
    ok, why = fw.probe(prof, home)
    if ok is None:
        return None
    last_ren = slot.renewed if slot is not None else fw.renewed
    if time.monotonic() - last_ren > (fw.RENEW_EVERY if ok else fw.RENEW_RETRY):
        if slot is not None:
            slot.renewed = time.monotonic()
        else:
            fw.renewed = time.monotonic()
        try:
            fw.run(['auth', 'renew', '--profile', prof], limit=300, home=home)
        except ClipError:
            pass
        ok, why = fw.probe(prof, home)
        if ok is None:
            return None
    if slot is not None:
        with fw._slots_lock:
            slot.signed_in, slot.msg = ok, why
    if update_db:
        fw.set_auth(ok, why)
    return ok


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


def lock_home(target=None):
    """The saved Google session is owner-only, even if a profile was copied in with the Mac's modes."""
    fw = _fw()
    subprocess.run(['chmod', '-R', 'go-rwx', target or fw.HOME], check=False)


def quote(seconds=8, kind='t2v', project=None):
    """Local estimate by default. Only an explicit scratch project can open the settings reader."""
    fw = _fw()
    if kind not in ('t2v', 'i2v', 'r2v'):
        raise ValueError('未知的 Flow 生成模式')
    duration = fw.clip_len(seconds)
    spec = f'{fw.MODEL} {kind} {duration}s {fw.RESOLUTION}'
    if project is None:
        if fw.MODEL != 'omni-1.2-flash' or fw.RESOLUTION != '720p':
            sys.exit('该配置没有本地估价，未提交生成')
        print(f'本地估算 {director.flow_credits(duration)} 积分，{spec}。未访问 Flow，实际以提交前页面报价为准')
        return
    code, output, _ = fw.run(['inspect-quote', project, fw.PROFILE, kind, fw.MODEL,
                              str(duration), fw.RESOLUTION, str(fw.CAP)], limit=120)
    data = envelope(output)
    if code or type(data.get('quote')) is not int or data['quote'] < 0 or data.get('submitted') is not False:
        stage = data.get('stage')
        if stage not in ('browser', 'project', 'settings', 'price', 'draft'):
            stage = 'unknown'
        sys.exit(f'未能核实 Flow 页面报价（{stage}），请检查工位环境和项目状态')
    print(f"Flow 页面报价 {data['quote']} 积分，{spec}。未提交生成")


def login():
    """The one human step: Google sign-in in a browser window (needs a display, e.g. ssh -X)."""
    fw = _fw()
    Path(fw.HOME).mkdir(parents=True, exist_ok=True)
    rc = subprocess.call([fw.BIN, 'auth', 'login', '--browser', 'internal', '--profile', fw.PROFILE], env=fw.env())
    if rc == 0 and os.geteuid() == 0:
        subprocess.run(['chown', '-R', f'{fw.USER}:{fw.USER}', fw.HOME], check=True)
        subprocess.run(['chmod', '-R', 'go-rwx', fw.HOME], check=True)
    if rc == 0:
        rc = subprocess.call([fw.BIN, 'auth', 'status', '--profile', fw.PROFILE], env=fw.env())
    print('登录完成，Flow 将在 30 秒内自动启用。' if rc == 0 else '登录未完成，请重新运行。')
    sys.exit(rc)
