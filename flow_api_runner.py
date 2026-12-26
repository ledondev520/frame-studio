"""API backoff/pacing, clip rendering, image rendering, checkpointing, and fast stitch/publish for flow_worker."""
import hashlib
import json
import os
import re
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait

import checkpoints
import director
import flow_cli
import guest_video
import imgapi
import image_routing
import media
import refine
import refs
import server
import usage_ledger
import videoapi


def _fw():
    import flow_worker
    return flow_worker


def _note_api_backoff(kind, code=429, retry_after=0):
    fw = _fw()
    with fw._api_state_lock:
        fw._api_streak[kind] = fw._api_streak.get(kind, 0) + 1
        streak = fw._api_streak[kind]
        if retry_after > 0:
            delay = min(120, int(retry_after))
        elif code == 429:
            delay = min(90, 20 * streak) if kind == 'video' else min(60, 10 * streak)
        else:
            delay = min(30, 8 * streak)
        fw._api_cooldown[kind] = max(fw._api_cooldown.get(kind, 0.0), time.monotonic() + delay)
        return delay


def _note_api_ok(kind):
    fw = _fw()
    with fw._api_state_lock:
        fw._api_streak[kind] = 0
        fw._api_cooldown[kind] = 0.0


def _api_cooling(kind):
    fw = _fw()
    with fw._api_state_lock:
        return time.monotonic() < fw._api_cooldown.get(kind, 0.0)


def next_api_cooldown_wait():
    """Smallest positive remaining API cooldown seconds across video/image, or None if neither is cooling."""
    fw = _fw()
    now_m = time.monotonic()
    with fw._api_state_lock:
        rems = [until - now_m for until in fw._api_cooldown.values() if until > now_m]
    return min(rems) if rems else None


def _pace_video_api(job):
    """Smooth video API submission spacing to stay within Tier-1 RPM (scales with configured Vertex/Gemini slots)."""
    fw = _fw()
    if fw.VIDEO_API_RPM <= 0:
        return
    key_n = max(1, len(imgapi.gemini_keys()) + len(imgapi.vertex_video_slots()))
    interval = 60.0 / max(1, fw.VIDEO_API_RPM * key_n)
    with fw._api_state_lock:
        now_m = time.monotonic()
        target = max(now_m, fw._video_next_launch)
        fw._video_next_launch = target + interval
        wait_s = target - now_m
    next_beat = time.monotonic() + 10.0
    while wait_s > 0:
        step = min(wait_s, 1.0)
        if fw._stopping.is_set() or fw._stopping.wait(step):
            raise SystemExit(0)
        wait_s -= step
        if wait_s > 0 and time.monotonic() >= next_beat:
            fw.beat(job)
            next_beat = time.monotonic() + 10.0


def ref_files(ids):
    """Uploaded reference ids -> files. A purged or missing file is an error, never a silent fall back to text-only."""
    out = [refs.path(server.DATA, i) for i in ids or []]
    if not all(out):
        raise flow_cli.ClipError('参考图文件已过期，请重新上传后再提交')
    return out


def api_shots(c, jid, spec):
    return {r[0] for r in c.execute('SELECT shot FROM video_api_attempts WHERE job=? AND spec=?', (jid, spec))}


def _record_usage(job, **kw):
    cols = job.keys() if hasattr(job, 'keys') else ()
    try:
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
        if guest_video.pinned(job):
            raise flow_cli.ClipDeliveryError('视频回执未能保存，请核原单，勿重复创建') from None
        if 'engine' in cols and job['engine'] in image_routing.PINNED:
            raise flow_cli.ClipDeliveryError('生图回执未能保存，请核原单，勿重复创建') from None


def render_clip(job, ix, spec, shot, out, aspect, frame=None, profile=None, home=None, force_api=False, overflow_reason=''):
    fw = _fw()
    eng = fw.job_engine(job)
    if frame is None and shot.get('frame'):
        frame = ref_files([shot['frame']])[0]
    end_frame = ref_files([shot['end_frame']])[0] if (frame and shot.get('end_frame')) else None
    references = [] if frame else ref_files(shot.get('refs'))

    def call_api(flow_why='', parallel_note=''):
        if eng == 'flow':
            raise flow_cli.ClipError('指定 Flow 的视频不可转入其他通道', pre_charge=True)
        with server.ro_db() as c:
            if ix in api_shots(c, job['id'], spec):
                raise flow_cli.ClipDeliveryError('此镜已有 Gemini API 提交记录，请核对结果后再生成')
        if not videoapi.available():
            raise flow_cli.ClipError('未配置 Vertex / Gemini 视频 API', pre_charge=True)
        api_name = videoapi.VERTEX_NAME if imgapi.has_vertex_video() else videoapi.NAME
        api_short = 'Vertex AI' if imgapi.has_vertex_video() else 'Gemini API'
        msg = parallel_note or (f'Flow 不可用，正在通过 {api_short} 生成' if flow_why else f'正在通过 {api_short} 生成')
        note_line = parallel_note or (f'Flow 不可用（{flow_why[:120]}），已自动切换 {api_short} 视频' if flow_why else '')
        with server.db() as c:
            if not c.execute(
                "UPDATE jobs SET gpu=?,message=?,note=CASE WHEN ?='' THEN note ELSE COALESCE(note||char(10),'')||? END "
                "WHERE id=? AND lease=? AND state='running'",
                (api_name, msg, note_line, note_line, job['id'], job['lease']),
            ).rowcount:
                raise flow_cli.LeaseLost()
            if not c.execute('INSERT OR IGNORE INTO video_api_attempts(job,spec,shot) VALUES(?,?,?)', (job['id'], spec, ix)).rowcount:
                raise flow_cli.ClipDeliveryError('此镜已有视频 API 提交记录，请核对结果后再生成')
        try:
            _pace_video_api(job)
            t_vid = time.monotonic()
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(videoapi.render, shot['prompt'], fw.clip_len(shot['seconds']), aspect, fw.RESOLUTION, frame, references, out)
                while not wait([future], timeout=15).done:
                    fw.beat(job)
                uinfo = future.result() or {}
            _note_api_ok('video')
            used_prov = uinfo.get('provider') or 'gemini'
            used_name = uinfo.get('renderer_name') or (videoapi.VERTEX_NAME if used_prov == 'vertex' else videoapi.NAME)
            fb_note = f'Vertex AI 回退 {videoapi.NAME}' if uinfo.get('vertex_fallback') else ''
            with server.db() as c:
                c.execute(
                    "UPDATE jobs SET gpu=?,note=CASE WHEN ?='' THEN note ELSE COALESCE(REPLACE(note,'Vertex AI 视频极速生成','Gemini API 视频极速生成')||char(10),'')||? END "
                    "WHERE id=? AND lease=? AND state='running'",
                    (used_name, fb_note, fb_note, job['id'], job['lease']),
                )
            el_ms = int((time.monotonic() - t_vid) * 1000)
            print(f'video-api done job={job["id"][:8]} shot={ix} prov={used_prov} key={uinfo.get("key_label") or "primary"} dur={el_ms / 1000:.1f}s', flush=True)
            _record_usage(
                job, action='render_video', provider=used_prov, model=uinfo.get('model') or videoapi.MODEL,
                key_label=uinfo.get('key_label') or 'primary', duration_sec=fw.clip_len(shot['seconds']), elapsed_ms=el_ms,
            )
        except imgapi.Failed as exc:
            if exc.code in (400, 401, 403, 404, 429, 500, 502, 503):
                with server.db() as c:
                    c.execute('DELETE FROM video_api_attempts WHERE job=? AND spec=? AND shot=?', (job['id'], spec, ix))
                if exc.code in (429, 500, 502, 503):
                    delay = _note_api_backoff('video', exc.code, getattr(exc, 'retry_after', 0))
                    raise flow_cli.ClipError(
                        f'Gemini 视频 API 繁忙（HTTP {exc.code}），已自动排回队尾等待重试',
                        requeue=True, pre_charge=True, auth_lost=False, retry_after=delay,
                    ) from exc
                if exc.code == 400:
                    raise flow_cli.ClipDeliveryError(f'{api_short} 拒绝了该镜头：{exc}') from exc
                raise flow_cli.ClipError(f'Gemini 视频 API 未受理请求：{exc}', pre_charge=True) from exc
            raise flow_cli.ClipDeliveryError(f'{api_short} 未交付成片，请核对结果：{exc}') from exc
        except imgapi.Unavailable as exc:
            raise flow_cli.ClipError(str(exc), pre_charge=True) from exc
        except flow_cli.LeaseLost:
            raise
        except Exception as exc:
            raise flow_cli.ClipDeliveryError('Gemini 视频 API 提交后中断，请核对结果') from exc

    if guest_video.pinned(job) and (not guest_video.valid(job) or force_api):
        raise flow_cli.ClipDeliveryError('访客视频只能由指定的 Flow 工位生成')
    if eng == 'api' or force_api:
        call_api(parallel_note=overflow_reason if force_api else '')
        return

    with server.ro_db() as c:
        if ix in api_shots(c, job['id'], spec):
            raise flow_cli.ClipDeliveryError('此镜已有 Gemini API 提交记录，请核对结果后再生成')

    try:
        if fw.CAP < 1:
            raise flow_cli.ClipError('未配置 H3_FLOW_MAX_CREDITS_PER_CLIP，拒绝生成', pre_charge=True)
        if not fw.signed_in():
            if guest_video.pinned(job):
                raise flow_cli.Unclaimed()
            if eng == 'auto' and videoapi.available():
                raise flow_cli.FlowUnavailable('Flow 未登录')
            if eng == 'flow':
                raise flow_cli.FlowUnavailable('Flow 未登录')
        t_flow = time.monotonic()
        fw.render(
            job,
            fw.clip_args(shot['seconds'], aspect, out, fw.CAP, frame, references, profile=profile, end_frame=end_frame) + ['--', shot['prompt']],
            out, '视频生成', profile=profile, home=home,
        )
        sec_billed = min(fw.clip_len(shot['seconds']), 10) if (frame and end_frame) else fw.clip_len(shot['seconds'])
        _record_usage(
            job, action='render_video', provider='flow', model=fw.MODEL, key_label=profile or fw.PROFILE,
            duration_sec=sec_billed, flow_credits=director.flow_credits(sec_billed),
            elapsed_ms=int((time.monotonic() - t_flow) * 1000),
        )
        return
    except flow_cli.ClipError as exc:
        if exc.auth_lost:
            if exc.profile is None and exc.home is None and (profile is not None or home is not None):
                exc.profile, exc.home = profile, home
            fw._mark_auth_lost(exc)
        if eng != 'auto' or isinstance(exc, flow_cli.ClipDeliveryError) or not exc.pre_charge:
            raise
        if job['parent'] or end_frame or not videoapi.available():
            raise
        call_api(str(exc))


def keep(job, ix, src):
    n = src.stat().st_size
    with src.open('rb') as f:
        if not media.video_file(f, n):
            raise flow_cli.ClipError('Flow 返回的文件不是有效 MP4，积分可能已扣除')
        f.seek(0)
        sha = hashlib.file_digest(f, 'sha256').hexdigest()
    with server.db() as c:
        checkpoints.retain(c, server.DATA, job, ix, src, sha, n)


def have(job, ix, clip):
    if not clip.is_file():
        return False
    try:
        keep(job, ix, clip)
        return True
    except flow_cli.ClipError:
        clip.unlink()
        return False


def finish(job, tmp, sha, image=False, note='', by='Google Flow', name=None):
    """Publish a finished file to media.py and mark the job done in one transaction."""
    t = server.now()
    with server.db() as c:
        if not c.execute(
            "UPDATE jobs SET state='done',progress=100,message=?,gpu=COALESCE(?,gpu),media_sha=?,deadline=NULL,updated=?,"
            "note=CASE WHEN ?='' THEN note ELSE COALESCE(note||char(10),'')||? END "
            "WHERE id=? AND lease=? AND state='running'",
            (f'已完成（{by}）', name, sha, t, note, note, job['id'], job['lease']),
        ).rowcount:
            raise flow_cli.LeaseLost()
        dst = media.path(server.DATA, job['id'], image)
        os.replace(tmp, dst)
        try:
            os.chmod(dst, 0o640)
        except OSError:
            pass
        media.signal_preview_wake(server.DATA)
    # Automatic QA would make a separate metered call. User-initiated QA stays independent.
    if _fw().job_engine(job) in ('flow', 'vertex', *image_routing.PINNED):
        return
    try:
        server.decision_qa.schedule_job(server.db, server.ro_db, server.DATA, job['id'])
    except Exception:
        pass


def sha_of(f):
    f.seek(0)
    return hashlib.file_digest(f, 'sha256').hexdigest()


def seam_note(report):
    j = report['joins']
    worst = max(x['diff'] for x in j)
    if report['ok']:
        return f"衔接检查：{len(j)} 处接缝平滑（最大差异 {worst}，常态 {report['baseline']}）"
    return f"衔接检查：第 {'、'.join(map(str, report['jumps']))} 处接缝检测到明显跳变（最大差异 {worst}，常态 {report['baseline']}）"


def _apply_join_report(jid, media_path, times):
    """Compute join_report after the video is already published and append the seam summary to jobs.note."""
    try:
        note = seam_note(media.join_report(media_path, times))
    except Exception as e:
        note = '衔接检查未能完成'
        print('join check failed:', type(e).__name__, imgapi.scrub(e), flush=True)
    if not note:
        return
    try:
        with server.db() as c:
            c.execute(
                "UPDATE jobs SET note=COALESCE(note||char(10),'')||? WHERE id=? AND state='done'",
                (note, jid),
            )
    except Exception:
        pass


def guest_parent(job):
    """Recheck guest ownership before accessing the last frame or appending the source."""
    with server.ro_db() as c:
        row = c.execute("""SELECT * FROM jobs WHERE id=? AND visitor=? AND state='done'
            AND precision!='image-bf16'""", (job['parent'], job['visitor'])).fetchone()
    src = media.ensure_local(server.DATA, row, server.KEYS) if row else None
    if not src or not src.is_file():
        raise flow_cli.ClipDeliveryError('续拍原片未就绪，请核对原单')
    return src


def stitch(job, fp, shots, *, async_join_report=False):
    fw = _fw()
    jid = job['id']
    clips = [checkpoints.path(server.DATA, jid, i, fp) for i in range(len(shots))]
    tmp = server.DATA / 'media' / ('put-flow-' + jid + '.part')
    try:
        continued = [fw.continues(job, shots, i) for i in range(len(shots))]
        if guest_video.pinned(job) and job['parent'] and job['total_seconds'] > job['seconds']:
            clips.insert(0, guest_parent(job))
            continued = [False, True, *continued[1:]]
        times = media.stitch(clips, tmp, continued)
        with tmp.open('rb') as f:
            if not media.video_file(f, tmp.stat().st_size):
                raise flow_cli.ClipError('拼接结果不是有效 MP4')
            sha = sha_of(f)
        with server.ro_db() as c:
            api_count = len(api_shots(c, jid, fp))
            cur_row = c.execute('SELECT gpu FROM jobs WHERE id=?', (jid,)).fetchone()
        name = fw.VIDEO_NAME
        if api_count:
            gname = str((cur_row['gpu'] if cur_row else '') or '')
            api_name = gname if (gname.startswith(videoapi.VERTEX_NAME) or gname == videoapi.NAME) else videoapi.NAME
            name = api_name if api_count == len(shots) else f'{fw.VIDEO_NAME} + {api_name}'
        # Publish finished MP4 and notify user immediately BEFORE running seam analysis (0ms tail delay).
        fw.finish(job, tmp, sha, note='', name=name, by=name if api_count else 'Google Flow')
        if times:
            dst = media.path(server.DATA, jid, False)
            if async_join_report:
                threading.Thread(
                    target=_apply_join_report,
                    args=(jid, dst, list(times)),
                    name=f'seam-{jid[:8]}',
                    daemon=True,
                ).start()
            else:
                _apply_join_report(jid, dst, times)
    finally:
        tmp.unlink(missing_ok=True)


def _auto_image_providers(eng, aspect):
    """Preserve exact 16:9/9:16 (and Flow Nano Banana) via Vertex->Gemini before OpenAI."""
    if aspect not in imgapi.OPENAI_SIZE:
        return ('vertex', 'gemini', 'openai')
    return ('openai', 'vertex', 'gemini')


def process_image(job, scratch, profile=None, home=None, force_api=False, overflow_reason=''):
    fw = _fw()
    shot = json.loads(job['shots'])[0]
    out = scratch / 'image.png'
    prompt = shot.get('h3_prompt') or shot['prompt']
    files = ref_files(json.loads(job['refs'] or '[]'))
    raw_aspect = ((job['aspect'] if 'aspect' in job.keys() else None) or '').strip().lower()
    if raw_aspect not in fw.RATIOS:
        raw_aspect = 'portrait' if re.search(r'竖屏|竖图|竖版|9:16|3:4|抖音|小红书|portrait', prompt, re.I) else ('square' if re.search(r'1:1|方图|方形|square', prompt, re.I) else 'landscape')
    aspect = fw.RATIOS.get(raw_aspect, '4:3')
    eng = fw.job_engine(job)
    if force_api and eng == 'flow':
        raise flow_cli.ClipError('指定 Flow 的图片不可转入其他通道', pre_charge=True)
    qual = (job['quality'] if 'quality' in job.keys() else '') or ''
    by, name, note = 'Google Flow', None, ''
    imgapi.pop_last_sha()  # clear any stale TLS digest before rendering
    pre_sha = None
    if eng in image_routing.PINNED and qual != 'refine_upscale':
        fw.beat(job, 25, '正在通过图片接口生成')
        start = time.monotonic()
        try:
            usage, pre_sha = image_routing.render(eng, prompt, aspect, files, out, qual == 'refine_pro')
        except imgapi.Failed as exc:
            raise flow_cli.ClipDeliveryError(str(exc)[:260]) from exc
        except Exception as exc:
            raise flow_cli.ClipDeliveryError('图片结果未确认，请核原单，勿重复创建') from exc
        _note_api_ok('image')
        _record_usage(job, action='render_image', elapsed_ms=int((time.monotonic() - start) * 1000), **usage)
        by = name = imgapi.NAMES['openai'] if usage['provider'] == 'openai' else image_routing.LABELS[image_routing.BANANA]
        if eng == 'openai' and usage.get('key_label'):
            name += ' · ' + usage['key_label']
    elif qual in ('refine_upscale', 'refine_pro'):
        by, name, note, u_meta = refine.run_image_refine(
            job, qual, shot, prompt, aspect, files, out, scratch, eng, force_api, fw.signed_in(),
            fw.render, fw.image_args, fw.run, fw.beat, fw.discover_slots, profile or fw.PROFILE, home or fw.HOME,
        )
        if u_meta:
            _note_api_ok('image')
            _record_usage(job, action='render_image', **u_meta)
    elif eng in ('vertex', 'gemini') or force_api:
        providers = (eng,) if eng in ('vertex', 'gemini') else _auto_image_providers(eng, aspect)
        msg = overflow_reason or f'正在通过 {imgapi.NAMES.get(eng, imgapi.NAMES[providers[0]])} 生成图片'
        fw.beat(job, 25, msg)
        try:
            t_img = time.monotonic()
            imgapi.pop_usage()
            name, trail = imgapi.render(prompt, aspect, files, out, providers=providers)
            _note_api_ok('image')
            u = imgapi.pop_usage()
            if eng == 'vertex' and (not u or u.get('provider') != 'vertex'):
                raise flow_cli.ClipDeliveryError('Vertex AI 图片计量未确认，请核对原任务，勿重复生成')
            u = u or {'provider': providers[0], 'model': imgapi.OPENAI_MODEL if providers[0] == 'openai' else imgapi.GEMINI_MODEL, 'image_count': 1}
            _record_usage(job, action='render_image', elapsed_ms=int((time.monotonic() - t_img) * 1000), **u)
        except imgapi.Failed as f:
            if (eng == 'vertex' and not files and os.environ.get('H3_TEXT_IMAGE_VERTEX_ONLY') == '1'
                    and f.code == 429 and f.retryable):
                # Pinned text images never switch provider. A timeout or 5xx
                # leaves acceptance unknown and must not reach this branch.
                raise flow_cli.ClipError('Vertex AI 暂时限流', requeue=True, pre_charge=True,
                                         retry_after=f.retry_after) from f
            if eng == 'auto' and getattr(f, 'retryable', False):
                delay = _note_api_backoff('image', f.code, f.retry_after)
                raise flow_cli.ClipError(f'图像 API 繁忙，已自动排回队尾重试：{f}'[:340], requeue=True, pre_charge=True, auth_lost=False, retry_after=delay)
            raise flow_cli.ClipError(str(f)[:340])
        by = name
        note = '；'.join([*([overflow_reason] if overflow_reason else []), *trail])
    else:
        try:
            if not fw.signed_in():
                raise flow_cli.ClipError('Flow 未登录')
            fw.beat(job, 10, 'Flow 正在生成图片')
            requested = scratch / 'flow.png'
            t_fimg = time.monotonic()
            name = fw.IMAGE_NAME
            source = fw.render(job, fw.image_args(aspect, requested, files, profile=profile) + ['--', prompt], requested, '图片生成', profile=profile, home=home)
            imgapi.save_png(source, out)
            _record_usage(
                job, action='render_image', provider='flow', model=fw.IMAGE_MODEL,
                key_label=profile or fw.PROFILE, image_count=1, elapsed_ms=int((time.monotonic() - t_fimg) * 1000),
            )
        except flow_cli.LeaseLost:
            raise
        except Exception as e:
            waf_fb = isinstance(e, flow_cli.ClipError) and e.failover and fw.FLOW_COOLDOWN_OVERFLOW and e.pre_charge and bool(imgapi.has_vertex_image() or imgapi.gemini_key() or imgapi.openai_keys())
            if eng == 'flow' or isinstance(e, flow_cli.ClipDeliveryError):
                raise
            why = str(e) if isinstance(e, flow_cli.ClipError) else f'渲染出错 {type(e).__name__}'
            if isinstance(e, flow_cli.ClipError) and e.auth_lost:
                if e.profile is None and e.home is None and (profile is not None or home is not None):
                    e.profile, e.home = profile, home
                fw._mark_auth_lost(e)
            out.unlink(missing_ok=True)
            imgapi.pop_last_sha()
            fw.beat(job, 30, 'Flow 风控冷却，自动切换图像 API 生成' if waf_fb else 'Flow 不可用，改用图像 API 生成')
            try:
                t_fb = time.monotonic()
                fb_provs = _auto_image_providers(eng, aspect)
                name, trail = imgapi.render(prompt, aspect, files, out, providers=fb_provs)
                _note_api_ok('image')
                u = imgapi.pop_usage() or {'provider': fb_provs[0], 'model': imgapi.GEMINI_MODEL, 'image_count': 1}
                _record_usage(job, action='render_image', elapsed_ms=int((time.monotonic() - t_fb) * 1000), **u)
            except imgapi.Failed as f:
                if (eng == 'auto' or waf_fb) and getattr(f, 'retryable', False):
                    delay = _note_api_backoff('image', f.code, f.retry_after)
                    raise flow_cli.ClipError(f'Flow 失败（{why[:100]}）；{f}'[:340], requeue=True, pre_charge=True, auth_lost=False, retry_after=delay)
                raise flow_cli.ClipError(f'Flow 失败（{why[:100]}）；{f}'[:340])
            by, note = name, '；'.join([f'Flow 不可用（{why[:140]}），已自动改用 {name}（同一提示词与参考图）', *trail])
    pre_sha = pre_sha or imgapi.pop_last_sha()
    fw.beat(job, 92, '图片已生成，正在保存')
    tmp = server.DATA / 'media' / ('put-flow-' + job['id'] + '.part')
    try:
        try:
            os.replace(out, tmp)
        except OSError:
            shutil.copyfile(out, tmp)
        with tmp.open('rb') as f:
            if not media.png_file(f, tmp.stat().st_size):
                raise flow_cli.ClipError('生成的文件不是有效 PNG')
            sha = pre_sha or sha_of(f)
        fw.finish(job, tmp, sha, image=True, note=note, by=by, name=name)
    finally:
        tmp.unlink(missing_ok=True)
