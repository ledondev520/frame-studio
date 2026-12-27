"""Background worker loops: lock-free off-lock purge, 15s sweeper, planner, slugger, and fast/slow preview-thumb split."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import inspect
import json
import os
import re
import shutil
import sqlite3
import threading
import time
from pathlib import Path

import checkpoints
import db_runtime
import director
import fleet
import flow_pages
import image_director
import media
import media_thumbs
import packager
import refs
import stream_opt
import usage_ledger

plan_wake = threading.Event()
slug_wake = threading.Event()
_plan_lock = threading.Lock()
_plan_active = set()
_slug_lock = threading.Lock()
_slug_tried = set()
_purged = [0]
_purge_running_lock = threading.Lock()
_purge_running = [False]
_HB_LOCK = threading.Lock()
_HB_CACHE = {}  # abs_path -> (mtime_ns, size, seen)
_REF_PREWARM_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix='ref-prewarm')


def prewarm_ref_async(data, ref_id):
    """Zero-block background prewarm of >=256KB uploaded refs into MEDIA_CACHE + GeminiFileCache (46h free TTL)."""
    if not data or not ref_id:
        return

    def _run():
        try:
            p = refs.path(data, ref_id)
            if not p or not p.is_file():
                return
            st = p.stat()
            if st.st_size < stream_opt.GEMINI_FILE_CACHE.min_upload_bytes or st.st_size > 20 * 1024 * 1024:
                return
            import imgapi
            mt = imgapi.mime(p)
            stream_opt.encode_file_cached(p, mt)
            if not stream_opt.GEMINI_FILE_CACHE.is_supported_base(imgapi.GEMINI_BASE):
                return
            gkeys = imgapi.sticky_gemini_keys()
            for _, gkey in gkeys[:2]:
                stream_opt.GEMINI_FILE_CACHE.get_or_upload(gkey, p, mt, imgapi.GEMINI_BASE, timeout=30)
        except Exception:
            pass

    try:
        _REF_PREWARM_POOL.submit(_run)
    except Exception:
        pass


def flow_heartbeat_seen(data_dir):
    """Contract B: read DATA/.flow-heartbeat.json seen timestamp (cached by mtime_ns/size)."""
    p = Path(data_dir) / '.flow-heartbeat.json'
    abs_p = str(p)
    try:
        st = os.stat(abs_p)
    except OSError:
        return 0
    with _HB_LOCK:
        hit = _HB_CACHE.get(abs_p)
        if hit is not None and hit[0] == st.st_mtime_ns and hit[1] == st.st_size:
            return hit[2]
    try:
        obj = json.loads(p.read_bytes())
        val = int(obj.get('seen') or 0) if isinstance(obj, dict) else 0
    except Exception:
        val = 0
    with _HB_LOCK:
        if len(_HB_CACHE) >= 16:
            _HB_CACHE.clear()
        _HB_CACHE[abs_p] = (st.st_mtime_ns, st.st_size, val)
    return val


def effective_flow_seen(db_seen, data_dir):
    return max(int(db_seen or 0), flow_heartbeat_seen(data_dir))


def flow_state(c, srv, public=False):
    r = c.execute('SELECT * FROM flow_status WHERE id=1').fetchone()
    now_t = srv.now()
    eff_seen = effective_flow_seen(r['seen'], srv.DATA) if r else 0
    alive = bool(r and now_t - eff_seen < 120)
    cols = set(r.keys()) if r else set()
    raw_accts = []
    if r and 'accounts' in cols and r['accounts']:
        try:
            parsed = json.loads(r['accounts'])
            if isinstance(parsed, list):
                raw_accts = parsed
        except Exception:
            pass
    accts = [] if public else raw_accts
    pages = flow_pages.status(srv.DATA, now_t)
    cooling_until, cooldown_reason = 0, ''
    if alive and pages != {} and raw_accts:
        import pipeline_telemetry
        cooling_until, cooldown_reason = pipeline_telemetry.flow_cooldown_summary(raw_accts, now_t)
    out = {
        'online': bool(alive and r['auth'] and pages != {}),
        'video_api': bool(alive and r['video_api']),
        'image_gemini': bool(alive and ('image_gemini' in cols and r['image_gemini'])),
        'image_openai': bool(alive and ('image_openai' in cols and r['image_openai'])),
        'credits': None if public else (r['credits'] if (r and 'credits' in cols and r['credits'] is not None) else None),
        'credits_seen': None if public else (r['credits_seen'] if (r and 'credits_seen' in cols and r['credits_seen'] is not None) else None),
        'accounts': accts if alive and pages != {} else [],
        'video': r['model'] if r else None,
        'image': r['image_model'] if r else None,
    }
    if cooling_until > now_t:
        out['cooling_until'] = cooling_until
        out['cooldown_reason'] = cooldown_reason
    return out


def flow_health(srv):
    try:
        if not srv._db_path().is_file():
            return 'unknown'
        with srv.ro_db() as c:
            r = c.execute('SELECT seen,auth FROM flow_status WHERE id=1').fetchone()
        if not r:
            return 'off'
        eff_seen = effective_flow_seen(r[0], srv.DATA)
        if srv.now() - eff_seen >= 120 or flow_pages.status(srv.DATA, srv.now()) == {}:
            return 'offline'
        return 'ok' if r[1] else 'signed-out'
    except Exception:
        return 'unknown'


def flow_reason(c, srv):
    r = c.execute('SELECT seen,auth FROM flow_status WHERE id=1').fetchone()
    if not r:
        return 'Flow 未启用'
    eff_seen = effective_flow_seen(r['seen'], srv.DATA)
    return '' if (r['auth'] and srv.now() - eff_seen < 120) else ('Flow 未响应' if srv.now() - eff_seen >= 120 else 'Flow 未登录')


def video_api_online(c, srv):
    r = c.execute('SELECT seen,video_api FROM flow_status WHERE id=1').fetchone()
    return bool(r and r['video_api'] and srv.now() - effective_flow_seen(r['seen'], srv.DATA) < 120)


def flow_fallback(c, srv):
    why = flow_reason(c, srv)
    t = srv.now()
    if why and not video_api_online(c, srv):
        n = '%s，已自动改用 H3 GPU 生成' % why
        c.execute(
            "UPDATE jobs SET renderer='h3',tries=0,gpu=NULL,message=?,note=COALESCE(note||char(10),'')||?,updated=? "
            "WHERE state='queued' AND renderer='flow' AND COALESCE(engine,'auto')='auto' AND COALESCE(precision,'quantized')!='image-bf16' "
            "AND frame IS NULL AND refs IS NULL AND COALESCE(shots,'') NOT LIKE '%\"frame\":%' AND COALESCE(shots,'') NOT LIKE '%\"end_frame\":%' "
            "AND COALESCE(shots,'') NOT LIKE '%\"refs\":%' AND NOT EXISTS (SELECT 1 FROM video_api_attempts a WHERE a.job=jobs.id) AND updated<?",
            (n, n, t, t - srv.FLOW_WAIT),
        )


def _call_media_worker_fn(fn, data, db_fn):
    """Call media_thumbs.*(media, data, db) or media.*(data, db) safely regardless of 2-arg/3-arg signature."""
    try:
        n_params = len(inspect.signature(fn).parameters)
    except (TypeError, ValueError):
        n_params = 3
    if n_params >= 3:
        return fn(media, data, db_fn)
    return fn(data, db_fn)


def purge_expired_offlock(srv):
    """Run expired ref/checkpoint/prompt_cache cleanup WITHOUT holding SQLite write lock during disk I/O."""
    data = srv.DATA
    t = srv.now()
    ckpt_cutoff = t - 3 * 86400
    with srv.ro_db() as c:
        keep_refs = srv._active_refs(c)
        ckpt_rows = c.execute(
            """SELECT DISTINCT sc.job FROM shot_checkpoints sc
               LEFT JOIN jobs j ON j.id=sc.job
               WHERE (j.id IS NULL OR j.state IN ('done','failed','cancelled'))
                 AND COALESCE(j.updated, sc.created, 0) < ?""",
            (ckpt_cutoff,),
        ).fetchall()
        ckpt_jobs = [r[0] for r in ckpt_rows]
        active_hashes = {
            hashlib.sha256(r[0].encode()).hexdigest()
            for r in c.execute("SELECT id FROM jobs WHERE state IN ('planning','queued','running')")
        }

    # Disk stat/unlink/rmtree happens completely OUTSIDE SQLite write lock!
    removed_refs = refs.purge(data, days=refs.RETENTION_DAYS, keep=keep_refs)
    for jid in ckpt_jobs:
        d = data / 'shot-checkpoints' / hashlib.sha256(jid.encode()).hexdigest()
        if d.exists():
            shutil.rmtree(d, ignore_errors=True)
    ckpt_folder = data / 'shot-checkpoints'
    if ckpt_folder.is_dir():
        for sub in ckpt_folder.iterdir():
            if sub.is_dir() and sub.name not in active_hashes:
                try:
                    if sub.stat().st_mtime < ckpt_cutoff:
                        shutil.rmtree(sub, ignore_errors=True)
                except OSError:
                    pass

    # Short SQL-only metadata cleanup transaction.
    with srv.db() as c:
        if removed_refs:
            c.executemany('DELETE FROM ref_owners WHERE id=?', [(rid,) for rid in removed_refs])
        c.execute('DELETE FROM ref_owners WHERE created<?', (t - refs.RETENTION_DAYS * 86400,))
        if ckpt_jobs:
            c.executemany('DELETE FROM shot_checkpoints WHERE job=?', [(jid,) for jid in ckpt_jobs])
        c.execute('DELETE FROM prompt_cache WHERE expires_at<=?', (t,))


def schedule_async_purge(srv):
    """Trigger off-lock purge at most once per 600s on a background thread (never blocks HTTP writers)."""
    t = srv.now()
    if t - _purged[0] <= 600:
        return
    with _purge_running_lock:
        if _purge_running[0] or t - _purged[0] <= 600:
            return
        _purge_running[0] = True
        _purged[0] = t

    def _run():
        try:
            purge_expired_offlock(srv)
        except Exception as e:
            print('async purge failed:', type(e).__name__, flush=True)
        finally:
            with _purge_running_lock:
                _purge_running[0] = False

    threading.Thread(target=_run, name='bg-purge', daemon=True).start()


def requeue_and_fallback(c, srv):
    """Fast SQL-only lease requeue + Flow->H3 fallback (zero disk I/O inside SQLite write lock)."""
    fleet.requeue_expired(c, srv.now())
    srv.flow_fallback(c)


def cleanup(c, srv):
    """Backwards-compatible cleanup: fast SQL requeue/fallback inside tx; off-lock disk purge async."""
    requeue_and_fallback(c, srv)
    if srv.now() - _purged[0] > 600:
        schedule_async_purge(srv)


def needs_lease_or_fallback(c, srv):
    """O(active) indexed read-only check for expired running leases or stale auto Flow videos."""
    t = srv.now()
    if c.execute("SELECT 1 FROM jobs WHERE state='running' AND deadline<? LIMIT 1", (t,)).fetchone():
        return True
    if c.execute(
        "SELECT 1 FROM jobs WHERE state='queued' AND renderer='flow' AND COALESCE(engine,'auto')='auto' "
        "AND COALESCE(precision,'quantized')!='image-bf16' AND frame IS NULL AND refs IS NULL "
        "AND COALESCE(shots,'') NOT LIKE '%\"frame\":%' AND COALESCE(shots,'') NOT LIKE '%\"end_frame\":%' "
        "AND COALESCE(shots,'') NOT LIKE '%\"refs\":%' AND updated<? LIMIT 1",
        (t - srv.FLOW_WAIT,),
    ).fetchone():
        if srv.flow_reason(c) and not srv.video_api_online(c):
            return True
    return False


def run_sweeper(srv):
    """15s background sweeper for expired leases and Flow fallback (removes work from hot GET/POST)."""
    while True:
        time.sleep(15)
        try:
            with srv.ro_db() as c:
                need = needs_lease_or_fallback(c, srv)
            if need:
                with srv.db() as wc:
                    db_runtime.mark_write_hint('lease_requeue', '', '__all__')
                    requeue_and_fallback(wc, srv)
        except Exception as e:
            print('sweeper failed:', type(e).__name__, flush=True)


def run_maintenance(srv):
    while True:
        time.sleep(1800)
        try:
            _purged[0] = srv.now()
            purge_expired_offlock(srv)
            with sqlite3.connect(srv.DATA / 'studio.sqlite', timeout=10, isolation_level=None) as wc:
                wc.execute('PRAGMA wal_checkpoint(TRUNCATE)')
                wc.execute('PRAGMA optimize')
        except Exception as e:
            print('maintenance failed:', type(e).__name__, flush=True)


def run_slugger_once(srv):
    if not director.has_text_key(srv.KEYS):
        return False
    with srv.ro_db() as c:
        rows = c.execute(
            "SELECT id,brief,prompt,shots,precision,slug,state FROM jobs "
            "WHERE (slug IS NULL OR slug='') AND state IN ('queued','running','done') AND COALESCE(engine,'auto')!='flow' "
            "ORDER BY created DESC LIMIT 35"
        ).fetchall()
    # Prioritize active jobs over done jobs in Python so SQLite uses idx_jobs_slug_empty cleanly.
    rows = sorted(rows, key=lambda r: 0 if r['state'] in ('queued', 'running') else 1)
    target = None
    with _slug_lock:
        if len(_slug_tried) > 2000:
            _slug_tried.clear()
        for r in rows:
            if r['id'] in _slug_tried or not media.needs_llm_slug(r):
                continue
            _slug_tried.add(r['id'])
            target = dict(r)
            break
    if not target:
        return False
    t_slug = time.monotonic()
    director.pop_usage()
    slug = director.make_english_slug(media._clean_brief(target), srv.KEYS)
    u_slug = director.pop_usage()
    el_slug = int((time.monotonic() - t_slug) * 1000)
    with srv.db() as c:
        if slug:
            c.execute("UPDATE jobs SET slug=? WHERE id=? AND (slug IS NULL OR slug='')", (slug, target['id']))
        if u_slug:
            usage_ledger.record(c, action='slug', job_id=target['id'], elapsed_ms=el_slug, **u_slug)
    return True


def run_slugger(srv):
    while True:
        try:
            if run_slugger_once(srv):
                time.sleep(0.8)
                continue
        except Exception as e:
            print('slugger failed:', type(e).__name__, flush=True)
        slug_wake.wait(20)
        slug_wake.clear()


def run_planner(srv, images=False):
    while True:
        with srv._read_db() as c:
            with _plan_lock:
                busy = tuple(_plan_active)
            r = None
            for cand in c.execute(
                "SELECT id,visitor,client_ip,user_id,brief,prompt,seconds,precision,quality,audio_mode,aspect,renderer,engine,frame,refs "
                "FROM jobs WHERE state='planning' AND (COALESCE(precision,'quantized')='image-bf16')=? ORDER BY created,rowid LIMIT 16",
                (images,),
            ):
                if cand['id'] not in busy:
                    with _plan_lock:
                        if cand['id'] not in _plan_active:
                            _plan_active.add(cand['id'])
                            r = cand
                            break
            avoid = []
            if r:
                vis_sql = 'visitor IS NULL' if r['visitor'] is None else 'visitor=?'
                vis_args = () if r['visitor'] is None else (r['visitor'],)
                for pr in c.execute(
                    f"SELECT shots FROM jobs WHERE state='done' AND id!=? AND COALESCE(brief,prompt)=? "
                    f"AND (COALESCE(precision,'quantized')='image-bf16')=? AND {vis_sql} ORDER BY created DESC LIMIT 2",
                    (r['id'], r['brief'] or r['prompt'], images, *vis_args),
                ):
                    try:
                        arr = [sh.get('prompt', '')[:260] for sh in json.loads(pr['shots'] or '[]') if isinstance(sh, dict) and sh.get('prompt')]
                        if arr:
                            avoid.append(' / '.join(arr)[:500])
                    except Exception:
                        pass
        if not r:
            plan_wake.wait(2)
            plan_wake.clear()
            continue
        try:
            start = time.monotonic()
            first = None
            last = -1.0
            target_vis = r['visitor'] if r['visitor'] else '__owner__'

            def progress(parts):
                nonlocal first, last
                t = time.monotonic()
                if first is None:
                    first = round(t - start, 3)
                if t - last < 0.30:
                    return
                last = t
                shots = [{'prompt': parts[0], 'h3_prompt': parts[1] if len(parts) > 1 else '', 'seconds': 0}] if images else [{'prompt': x, 'seconds': 0} for x in parts]
                message = '正在创作' if images else '正在写第 ' + str(len(parts)) + ' 段分镜'
                with srv.db() as c:
                    db_runtime.mark_write_hint('plan_progress', r['id'], target_vis)
                    c.execute("UPDATE jobs SET shots=?,updated=?,message=? WHERE id=? AND state='planning'", (srv.pack(shots), srv.now(), message, r['id']))

            last_thought = [-1.0]
            thought_buf = ['']

            def on_thought(t_chunk):
                if first is not None or not t_chunk:
                    return
                thought_buf[0] = (thought_buf[0] + t_chunk)[-240:]
                t = time.monotonic()
                if t - last_thought[0] < 1.2:
                    return
                last_thought[0] = t
                # Pick the latest clean sentence/heading snippet to stream live progress without noisy markdown.
                clean = re.sub(r'[*#`_\r\n]+', ' ', thought_buf[0]).strip()
                clean = re.sub(r'\s+', ' ', clean)[-38:].strip()
                if not clean:
                    return
                msg = ('画面构思：' if images else '导演构思：') + clean
                try:
                    with srv.db() as c:
                        db_runtime.mark_write_hint('plan_progress', r['id'], target_vis)
                        c.execute("UPDATE jobs SET updated=?,message=? WHERE id=? AND state='planning'", (srv.now(), msg, r['id']))
                except Exception:
                    pass

            try:
                plan_in = {**dict(r), 'avoid': avoid, '_data': srv.DATA}
                director.pop_usage()
                plan_ck = None
                cached_hit = None
                if not images and not avoid and hasattr(srv, '_prompt_cache_key'):
                    try:
                        plan_ck = srv._prompt_cache_key('plan_video_job', {
                            'brief': r['brief'] or r['prompt'], 'seconds': r['seconds'],
                            'aspect': r['aspect'], 'audio_mode': r['audio_mode'],
                            'renderer': r['renderer'], 'engine': r['engine'],
                            'frame': r['frame'], 'refs': r['refs'], 'model': director.MODEL,
                        }, srv.DATA)
                        if plan_ck:
                            with srv._read_db() as rc:
                                hit = usage_ledger.cache_peek(rc, plan_ck)
                            if hit is not None and isinstance(hit[0], dict) and isinstance(hit[0].get('shots'), list):
                                cached_hit = hit
                    except Exception:
                        plan_ck = None
                if cached_hit is not None:
                    result = cached_hit[0]
                    est_saved = cached_hit[1]
                    u_meta = {'provider': 'cache', 'model': 'prompt_cache', 'key_label': 'sqlite', 'cost_usd': 0.0, 'saved_usd': est_saved}
                else:
                    plan_fn = image_director.plan if images else director.plan
                    kw = {}
                    try:
                        if 'on_thought' in inspect.signature(plan_fn).parameters:
                            kw['on_thought'] = on_thought
                    except (TypeError, ValueError):
                        pass
                    result = plan_fn(plan_in, srv.KEYS, srv.fail, progress, **kw)
                    u_meta = director.pop_usage() or {'provider': 'vertex', 'model': result.get('model') or 'vertex', 'key_label': 'vertex'}
                qual = 'hd' if r['precision'] == 'bf16' else (r['quality'] or result['quality'])
                eng = (r['engine'] if 'engine' in r.keys() else None) or 'auto'
                wait_target = {'api': 'Gemini API', 'gemini': 'Gemini API', 'openai': 'OpenAI', 'h3': 'GPU'}.get(eng, 'Flow' if r['renderer'] == 'flow' else 'GPU')
                plan_slug = media.sanitize_slug(str(result.get('slug') or '')) or None
                plan_aspect = result.get('aspect') if result.get('aspect') in image_director.SIZES else None
                with srv.db() as c:
                    db_runtime.mark_write_hint('plan_done', r['id'], target_vis)
                    c.execute(
                        "UPDATE jobs SET shots=?,quality=?,audio_mode=COALESCE(audio_mode,'auto'),route=?,director_model=?,"
                        "slug=COALESCE(NULLIF(slug,''),?),aspect=CASE WHEN aspect='auto' AND ? IS NOT NULL THEN ? ELSE aspect END,"
                        "state='queued',updated=?,message=? WHERE id=? AND state='planning'",
                        (srv.pack(result['shots']), qual, result['route'], result['model'], plan_slug, plan_aspect, plan_aspect, srv.now(), '创作描述已完成，等待 ' + wait_target, r['id']),
                    )
                    cost_val = usage_ledger.record(
                        c, action='plan_image' if images else 'plan_video', job_id=r['id'],
                        visitor=r['visitor'], client_ip=r['client_ip'], user_id=r['user_id'],
                        elapsed_ms=int((time.monotonic() - start) * 1000),
                        ttft_ms=int(first * 1000) if first is not None else 0, **u_meta,
                    )
                    if plan_ck:
                        if cached_hit is not None:
                            usage_ledger.cache_hit(c, plan_ck)
                        else:
                            usage_ledger.cache_put(c, plan_ck, 'plan_video_job', result, est_saved_usd=cost_val, ttl=getattr(srv, 'PROMPT_CACHE_TTL', 1200))
                if r['renderer'] == 'flow' or images:
                    db_runtime.notify_wake(srv.DATA, 'flow')
                else:
                    db_runtime.notify_wake(srv.DATA, 'autowake')
                if not plan_slug:
                    slug_wake.set()
                print('director model=%s first_s=%s total_s=%.3f shots=%d' % (result['model'], first, time.monotonic() - start, len(result['shots'])), flush=True)
            except Exception as e:
                code = e.code if isinstance(e, srv.Problem) else 500
                msg = str(e) if isinstance(e, srv.Problem) else '分镜生成失败，请重新提交。'
                if isinstance(e, srv.Problem) and code in (503, 504):
                    eng = (r['engine'] if 'engine' in r.keys() else None) or 'auto'
                    wait_target = {'api': 'Gemini API', 'gemini': 'Gemini API', 'openai': 'OpenAI', 'h3': 'GPU'}.get(eng, 'Flow' if r['renderer'] == 'flow' else 'GPU')
                    if images:
                        w, h = image_director.SIZES.get(r['aspect'] or 'landscape', (2048, 1536))
                        fb_shots = [{'prompt': r['brief'] or r['prompt'], 'h3_prompt': r['prompt'], 'width': w, 'height': h, 'seconds': 0}]
                        fb_note = '提示词扩写遇限流，已直接使用原画面描述生成'
                        with srv.db() as c:
                            db_runtime.mark_write_hint('plan_fallback', r['id'], target_vis)
                            c.execute(
                                "UPDATE jobs SET shots=?,quality='standard',audio_mode='original',route='image',director_model='direct-fallback',state='queued',"
                                "note=CASE WHEN COALESCE(note,'')='' THEN ? ELSE note||char(10)||? END,updated=?,message=? WHERE id=? AND state='planning'",
                                (srv.pack(fb_shots), fb_note, fb_note, srv.now(), '已直连 ' + wait_target + ' 生成', r['id']),
                            )
                        db_runtime.notify_wake(srv.DATA, 'flow')
                        slug_wake.set()
                    else:
                        segs = director.flow_split(r['seconds']) if r['renderer'] == 'flow' else ([r['seconds']] if r['seconds'] <= 15 else director.flow_split(r['seconds']))
                        fb_shots = [{'prompt': r['prompt'], 'h3_prompt': r['prompt'], 'seconds': sec} for sec in segs]
                        if r['renderer'] == 'flow':
                            if r['frame']:
                                fb_shots[0]['frame'] = r['frame']
                            if r['refs']:
                                try:
                                    rlist = json.loads(r['refs'])
                                except Exception:
                                    rlist = []
                                if rlist:
                                    for sh in fb_shots:
                                        sh['refs'] = list(rlist)
                        qual = 'hd' if r['precision'] == 'bf16' else (r['quality'] or 'hd_fast')
                        fb_note = '分镜扩写遇限流，已直接使用原创意分段生成'
                        with srv.db() as c:
                            db_runtime.mark_write_hint('plan_fallback', r['id'], target_vis)
                            c.execute(
                                "UPDATE jobs SET shots=?,quality=?,audio_mode=COALESCE(audio_mode,'auto'),route='story',director_model='direct-fallback',state='queued',"
                                "note=CASE WHEN COALESCE(note,'')='' THEN ? ELSE note||char(10)||? END,updated=?,message=? WHERE id=? AND state='planning'",
                                (srv.pack(fb_shots), qual, fb_note, fb_note, srv.now(), '已直连 ' + wait_target + ' 生成', r['id']),
                            )
                        if r['renderer'] == 'flow':
                            db_runtime.notify_wake(srv.DATA, 'flow')
                        slug_wake.set()
                    print('director fallback-queued job=%s kind=%s code=%d total_s=%.3f msg=%s' % (r['id'], 'image' if images else 'video', code, time.monotonic() - start, msg), flush=True)
                else:
                    with srv.db() as c:
                        db_runtime.mark_write_hint('plan_failed', r['id'], target_vis)
                        c.execute("UPDATE jobs SET state='failed',shots='[]',message=?,updated=? WHERE id=? AND state='planning'", (msg, srv.now(), r['id']))
                    print('director failed job=%s kind=%s code=%d total_s=%.3f msg=%s' % (r['id'], 'image' if images else 'video', code, time.monotonic() - start, msg), flush=True)
        finally:
            with _plan_lock:
                _plan_active.discard(r['id'])


def _wait_preview_wake(wf, last_wake_ns):
    last_sweep = time.monotonic()
    while True:
        if media.PREVIEW_WAKE.wait(0.5):
            media.PREVIEW_WAKE.clear()
            return last_wake_ns
        try:
            w_ns = wf.stat().st_mtime_ns
        except OSError:
            w_ns = 0
        if w_ns and w_ns != last_wake_ns:
            return w_ns
        if time.monotonic() - last_sweep >= 10.0:
            return last_wake_ns


def run_thumbs_worker(data, db_fn):
    """Contract C: Dedicated fast lane for thumbnails/strips so heavy 360p video encodes never starve cards."""
    wf = data / 'previews' / '.wake'
    last_wake_ns = 0
    while True:
        try:
            if _call_media_worker_fn(media_thumbs.run_thumbs_once, data, db_fn):
                continue
        except Exception as e:
            print('thumb queue failed:', type(e).__name__, flush=True)
        last_wake_ns = _wait_preview_wake(wf, last_wake_ns)


def run_previews_worker(data, db_fn):
    """Contract C: Dedicated video preview lane using run_previews_only_once (with fallback to run_preview_once)."""
    wf = data / 'previews' / '.wake'
    last_wake_ns = 0
    while True:
        try:
            fn = getattr(media_thumbs, 'run_previews_only_once', media_thumbs.run_preview_once)
            if _call_media_worker_fn(fn, data, db_fn):
                continue
        except Exception as e:
            print('preview queue failed:', type(e).__name__, flush=True)
        last_wake_ns = _wait_preview_wake(wf, last_wake_ns)


def start_all(srv):
    """Start all studio background workers (planner, fast thumb lane + 2 preview lanes, GCS sync, packager, slugger, sweeper, maintenance)."""
    for images in (False, False, False, False, True, True, True, True):
        threading.Thread(target=run_planner, args=(srv, images), daemon=True).start()
    # Contract C: 1 fast thumbnail thread + 2 video preview threads (compatible with older media_thumbs).
    threading.Thread(target=run_thumbs_worker, args=(srv.DATA, srv.db), name='thumbs-fast', daemon=True).start()
    for i in range(2):
        threading.Thread(target=run_previews_worker, args=(srv.DATA, srv.db), name=f'preview-{i + 1}', daemon=True).start()
    threading.Thread(target=media.run_gcs_sync, args=(srv.DATA, srv.db, srv.KEYS), daemon=True).start()
    if packager.enabled(srv.KEYS):
        threading.Thread(target=packager.run_sync_loop, args=(srv.db, srv.KEYS), daemon=True).start()
    import studio_films
    threading.Thread(target=studio_films.run, args=(srv,), name='film-production', daemon=True).start()
    threading.Thread(target=run_slugger, args=(srv,), daemon=True).start()
    threading.Thread(target=run_sweeper, args=(srv,), daemon=True).start()
    threading.Thread(target=run_maintenance, args=(srv,), daemon=True).start()
