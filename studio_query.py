"""Paginated state/jobs query handlers, slim topic loader, and fast DB fingerprint ETag (clean73)."""
import hashlib
import json
import os
import re

import db_runtime
import fleet
import media

_DEFAULT_STATE_PAGE_SIZE = 24
_DEFAULT_PAGE_SIZE = 8
_MAX_PAGE_SIZE = 60
_MAX_IDS_BATCH = 32


def _dir_mtime_ns(path):
    try:
        return os.stat(path).st_mtime_ns
    except OSError:
        return 0


def _clamp_int(raw, default, lo, hi):
    try:
        val = int(raw)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, val))


def _escape_like(tok):
    return tok.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')


def topic_job_ids(obj, limit=96):
    if not isinstance(obj, dict):
        return []
    seen = []
    seen_set = set()
    for d in obj.get('directions') or []:
        if not isinstance(d, dict):
            continue
        for ref in (*(d.get('imageJobs') or []), *(d.get('videoJobs') or [])):
            jid = ref.get('id') if isinstance(ref, dict) else ''
            if isinstance(jid, str) and jid and jid not in seen_set:
                seen_set.add(jid)
                seen.append(jid)
                if len(seen) >= limit:
                    return seen
    return seen


def job_counts(c, visitor):
    where = 'COALESCE(archived,0)=0'
    params = ()
    if visitor is not None:
        where = 'visitor=? AND ' + where
        params = (visitor,)
    rows = c.execute(
        f"""SELECT
            CASE WHEN precision='image-bf16' THEN 'image' ELSE 'video' END AS kind,
            COUNT(*) AS total,
            COALESCE(SUM(CASE WHEN state NOT IN ('failed','cancelled') THEN 1 ELSE 0 END), 0) AS nonfail,
            COALESCE(SUM(CASE WHEN state IN ('planning','queued','running') THEN 1 ELSE 0 END), 0) AS active,
            COALESCE(SUM(CASE WHEN state='done' THEN 1 ELSE 0 END), 0) AS done,
            COALESCE(SUM(CASE WHEN state='done' AND media_sha IS NOT NULL AND media_sha!='' THEN 1 ELSE 0 END), 0) AS ready,
            COALESCE(SUM(CASE WHEN state IN ('failed','cancelled') THEN 1 ELSE 0 END), 0) AS failed
        FROM jobs WHERE {where} GROUP BY kind""",
        params,
    ).fetchall()
    counts = {
        'video': {'all': 0, 'active': 0, 'done': 0, 'ready': 0, 'failed': 0},
        'image': {'all': 0, 'active': 0, 'done': 0, 'ready': 0, 'failed': 0},
    }
    totals = {'video': 0, 'image': 0}
    for r in rows:
        k = r['kind']
        counts[k] = {
            'all': int(r['nonfail']),
            'active': int(r['active']),
            'done': int(r['done']),
            'ready': int(r['ready']),
            'failed': int(r['failed']),
        }
        totals[k] = int(r['total'])
    if visitor is None:
        arch_cnt = int(c.execute('SELECT COUNT(*) FROM jobs WHERE COALESCE(archived,0)=1').fetchone()[0])
    else:
        arch_cnt = int(c.execute('SELECT COUNT(*) FROM jobs WHERE visitor=? AND COALESCE(archived,0)=1', (visitor,)).fetchone()[0])
    return counts, totals, arch_cnt


def load_topics_slim(c, visitor, active_topic_id, srv):
    rows = c.execute(
        'SELECT id, data, updated FROM topics WHERE (? IS NULL AND visitor IS NULL) OR visitor=? ORDER BY updated DESC LIMIT 40',
        (visitor, visitor),
    ).fetchall()
    parsed = []
    for r in rows:
        try:
            obj = json.loads(r['data'])
            if isinstance(obj, dict) and obj.get('id'):
                parsed.append((str(obj['id']), obj, r['updated']))
        except Exception:
            pass
    if not parsed:
        return [], []
    chosen_id = active_topic_id if any(tid == active_topic_id for tid, _, _ in parsed) else parsed[0][0]
    pinned_ids = []
    cover_candidates = {}
    out = []
    for tid, obj, upd in parsed:
        if tid == chosen_id:
            pinned_ids = topic_job_ids(obj)
            out.append(obj)
            continue
        dirs = obj.get('directions') if isinstance(obj.get('directions'), list) else []
        media_cnt = 0
        cover_jid = ''
        for d in dirs:
            if not isinstance(d, dict):
                continue
            imgs = d.get('imageJobs') or []
            vids = d.get('videoJobs') or []
            media_cnt += len(imgs) + len(vids)
            if not cover_jid:
                for ref in imgs:
                    if isinstance(ref, dict) and ref.get('id'):
                        cover_jid = str(ref['id'])
                        break
        stub = {
            'id': tid,
            'title': str(obj.get('title') or ''),
            'brief': str(obj.get('brief') or '')[:120],
            'kind': obj.get('kind') or 'video',
            'aspect': obj.get('aspect') or 'auto',
            'quality': obj.get('quality') or 'hd_fast',
            'seconds': obj.get('seconds') or 15,
            'updatedAt': obj.get('updatedAt') or upd,
            'refs': obj.get('refs') or [],
            'directions': [],
            '_stub': True,
            '_dir_count': len(dirs),
            '_media_count': media_cnt,
        }
        if cover_jid:
            cover_candidates[tid] = cover_jid
        out.append(stub)
    if cover_candidates:
        cids = list(dict.fromkeys(cover_candidates.values()))
        ph = ','.join('?' for _ in cids)
        vis_sql = '' if visitor is None else ' AND visitor=?'
        vis_args = () if visitor is None else (visitor,)
        jrows = c.execute(
            f"SELECT id, state, media_sha, precision, result FROM jobs WHERE id IN ({ph}){vis_sql}",
            (*cids, *vis_args),
        ).fetchall()
        ready_cov = {}
        for jr in jrows:
            if jr['state'] == 'done' and media.ready(srv.DATA, jr, srv.KEYS):
                ready_cov[jr['id']] = {
                    'id': jr['id'],
                    'media_ver': (jr['media_sha'] or '')[:12],
                    'watch_token': srv.watch_token(jr['id']),
                }
        for item in out:
            if item.get('_stub'):
                cjid = cover_candidates.get(item['id'])
                if cjid and cjid in ready_cov:
                    item['_cover_job'] = ready_cov[cjid]
    return out, pinned_ids


def _fetch_pinned_rows(c, visitor, ids, exclude_ids, srv, fleet_ctx=None, now_ts=None):
    want = [jid for jid in ids if jid and jid not in exclude_ids][:96]
    if not want:
        return []
    ph = ','.join('?' for _ in want)
    vis_sql = '' if visitor is None else ' AND visitor=?'
    vis_args = () if visitor is None else (visitor,)
    rows = c.execute(
        f'SELECT rowid, * FROM jobs WHERE id IN ({ph}){vis_sql}',
        (*want, *vis_args),
    ).fetchall()
    return [srv.jobrow(r, c=c, slim=True, fleet_ctx=fleet_ctx, now_ts=now_ts) for r in rows]


def state_fingerprint(c, visitor, page_size, active_topic_id, srv, fleet_ctx=None, now_ts=None):
    if visitor is None:
        jstat = tuple(c.execute(
            """SELECT COUNT(*), COALESCE(MAX(updated),0), COALESCE(SUM(COALESCE(updated,0)),0),
                      COALESCE(SUM(CASE WHEN COALESCE(archived,0)=1 THEN 1 ELSE 0 END),0),
                      COALESCE(SUM(CASE WHEN state IN ('planning','queued','running') THEN 1 ELSE 0 END),0),
                      COALESCE(SUM(CASE WHEN state='done' THEN 1 ELSE 0 END),0),
                      COALESCE(SUM(CASE WHEN state IN ('failed','cancelled') THEN 1 ELSE 0 END),0),
                      COALESCE(SUM(length(COALESCE(media_sha,''))),0),
                      COALESCE(MAX(id),'')
               FROM jobs"""
        ).fetchone())
        dr_meta = tuple(c.execute('SELECT updated, length(data) FROM drafts WHERE id=1').fetchone() or (0, 0))
    else:
        jstat = tuple(c.execute(
            """SELECT COUNT(*), COALESCE(MAX(updated),0), COALESCE(SUM(COALESCE(updated,0)),0),
                      COALESCE(SUM(CASE WHEN COALESCE(archived,0)=1 THEN 1 ELSE 0 END),0),
                      COALESCE(SUM(CASE WHEN state IN ('planning','queued','running') THEN 1 ELSE 0 END),0),
                      COALESCE(SUM(CASE WHEN state='done' THEN 1 ELSE 0 END),0),
                      COALESCE(SUM(CASE WHEN state IN ('failed','cancelled') THEN 1 ELSE 0 END),0),
                      COALESCE(SUM(length(COALESCE(media_sha,''))),0),
                      COALESCE(MAX(id),'')
               FROM jobs WHERE visitor=?""",
            (visitor,),
        ).fetchone())
        dr_meta = (0, 0)
    tstat = tuple(c.execute(
        'SELECT COUNT(*), COALESCE(MAX(updated),0), COALESCE(SUM(COALESCE(updated,0)),0), COALESCE(SUM(length(data)),0) FROM topics WHERE (? IS NULL AND visitor IS NULL) OR visitor=?',
        (visitor, visitor),
    ).fetchone())
    wr = c.execute('SELECT gpu, seen FROM workers ORDER BY seen DESC LIMIT 1').fetchone()
    w_stat = srv.worker_status(wr, c, fleet_ctx=fleet_ctx, now_ts=now_ts)
    o_modes = srv.online_modes(c)
    f_stat = srv.flow_state(c, public=bool(visitor))
    fs_mtimes = (_dir_mtime_ns(srv.DATA / 'media'), _dir_mtime_ns(srv.DATA / 'previews'))
    fp_obj = {
        'v': 73,
        'role': 'guest' if visitor else 'owner',
        'ps': page_size,
        'at': active_topic_id,
        'j': jstat,
        't': tstat,
        'd': dr_meta,
        'w': w_stat,
        'om': o_modes,
        'f': f_stat,
        'fs': fs_mtimes,
    }
    fp_etag = 'f1-' + hashlib.sha256(srv.pack(fp_obj).encode()).hexdigest()[:18]
    active_cnt = int(jstat[4])
    return active_cnt, fp_etag, w_stat, o_modes, f_stat


def handle_state(h, qs, cookie_attr, srv):
    srv._maybe_cleanup_ro()
    req_etag = srv.s((qs.get('etag') or [''])[0], 40)
    page_size = _clamp_int((qs.get('page_size') or [_DEFAULT_STATE_PAGE_SIZE])[0], _DEFAULT_STATE_PAGE_SIZE, 4, _MAX_PAGE_SIZE)
    active_topic = srv.s((qs.get('active_topic') or [''])[0], 80)
    dbp = srv._db_path() if hasattr(srv, '_db_path') else (srv.DATA / 'studio.sqlite')
    fs_mtimes = (_dir_mtime_ns(srv.DATA / 'media'), _dir_mtime_ns(srv.DATA / 'previews'))
    ver = db_runtime.STATE_CACHE.version(dbp)
    early = None
    with srv.ro_db() as c:
        t = srv.now()
        try:
            visitor = h.visitor(c)
        except srv.Problem:
            fleet_ctx = fleet.state_context(c, t)
            tok = os.urandom(32).hex()
            wr = c.execute('SELECT gpu, seen FROM workers ORDER BY seen DESC LIMIT 1').fetchone()
            early = (
                200,
                {
                    'role': 'guest',
                    'jobs': [],
                    'pinned_jobs': [],
                    'job_totals': {'video': 0, 'image': 0},
                    'job_counts': {
                        'video': {'all': 0, 'active': 0, 'done': 0, 'ready': 0, 'failed': 0},
                        'image': {'all': 0, 'active': 0, 'done': 0, 'ready': 0, 'failed': 0},
                    },
                    'archived_count': 0,
                    'paged': True,
                    'page_size': page_size,
                    'topics': [],
                    'draft': None,
                    'worker': srv.worker_status(wr, c, fleet_ctx=fleet_ctx, now_ts=t),
                    'online_modes': srv.online_modes(c),
                    'flow': srv.flow_state(c, public=True),
                    'now': t,
                },
                {'Set-Cookie': f'h3_vid={tok}; Max-Age=15552000' + cookie_attr},
            )

        if early is None:
            scope = 'owner' if visitor is None else 'guest'
            cache_key = ('state', scope, visitor, page_size, active_topic, fs_mtimes, str(srv.KEYS))
            cached = db_runtime.STATE_CACHE.get(dbp, cache_key, ttl=2.0)
            if cached is not None:
                cached_t, cached_etag, cached_bytes, cached_active = cached
                if abs(t - cached_t) <= (1 if cached_active else 2):
                    if req_etag and req_etag == cached_etag:
                        early = (200, {'unchanged': True, 'etag': cached_etag, 'now': t}, None)
                    elif cached_bytes is not None:
                        if t == cached_t:
                            early = (200, cached_bytes, None)
                        else:
                            obj = json.loads(cached_bytes)
                            obj['now'] = t
                            early = (200, obj, None)

        if early is None:
            fleet_ctx = fleet.state_context(c, t)
            active_cnt, fp_etag, w_stat, o_modes, f_stat = state_fingerprint(c, visitor, page_size, active_topic, srv, fleet_ctx=fleet_ctx, now_ts=t)
            if active_cnt == 0 and req_etag and req_etag == fp_etag:
                db_runtime.STATE_CACHE.set(dbp, cache_key, ver, (t, fp_etag, None, 0), ttl=2.0)
                early = (200, {'unchanged': True, 'etag': fp_etag, 'now': t}, None)

        if early is None:
            counts, totals, arch_cnt = job_counts(c, visitor)
            vis_where = '' if visitor is None else 'visitor=? AND '
            vis_args = () if visitor is None else (visitor,)
            vrows = c.execute(
                f"SELECT rowid, * FROM jobs WHERE {vis_where}archived=0 AND (precision IS NULL OR precision!='image-bf16') AND state NOT IN ('failed','cancelled') ORDER BY created DESC, rowid DESC LIMIT ?",
                (*vis_args, page_size),
            ).fetchall()
            irows = c.execute(
                f"SELECT rowid, * FROM jobs WHERE {vis_where}archived=0 AND precision='image-bf16' AND state NOT IN ('failed','cancelled') ORDER BY created DESC, rowid DESC LIMIT ?",
                (*vis_args, page_size),
            ).fetchall()
            seen_ids = {r['id'] for r in (*vrows, *irows)}
            extra_rows = []
            if active_cnt > 0:
                for r in c.execute(
                    f"SELECT rowid, * FROM jobs WHERE {vis_where}COALESCE(archived,0)=0 AND state IN ('planning','queued','running') ORDER BY created DESC, rowid DESC LIMIT 40",
                    vis_args,
                ).fetchall():
                    if r['id'] not in seen_ids:
                        seen_ids.add(r['id'])
                        extra_rows.append(r)
            # Include freshly failed jobs (last 3 min) so live failure toast triggers without fetching full failed history
            recent_cut = t - 180
            recent_fails = c.execute(
                f"SELECT rowid, * FROM jobs WHERE {vis_where}COALESCE(archived,0)=0 AND state IN ('failed','cancelled') AND updated>=? ORDER BY updated DESC LIMIT 4",
                (*vis_args, recent_cut),
            ).fetchall()
            recent_fail_list = [srv.jobrow(r, c=c, slim=True, fleet_ctx=fleet_ctx, now_ts=t) for r in recent_fails if r['id'] not in seen_ids]

            full_ids = {r['id'] for r in (*vrows[:1], *irows[:1])}
            rows = sorted([*vrows, *irows, *extra_rows], key=lambda r: (r['created'] or 0, r['rowid']), reverse=True)
            jlist = [
                srv.jobrow(r, c=c, slim=not (r['id'] in full_ids or r['state'] in ('planning', 'queued', 'running')), fleet_ctx=fleet_ctx, now_ts=t)
                for r in rows
            ]
            topics_list, pinned_ids = load_topics_slim(c, visitor, active_topic, srv)
            pinned_jobs = _fetch_pinned_rows(c, visitor, pinned_ids, seen_ids, srv, fleet_ctx=fleet_ctx, now_ts=t)
            dr = c.execute('SELECT data FROM drafts WHERE id=1').fetchone() if visitor is None else None
            out = {
                'role': 'guest' if visitor else 'owner',
                'jobs': jlist,
                'pinned_jobs': pinned_jobs,
                'recent_failed': recent_fail_list,
                'job_totals': totals,
                'job_counts': counts,
                'archived_count': arch_cnt,
                'paged': True,
                'page_size': page_size,
                'topics': topics_list,
                'draft': json.loads(dr['data']) if dr and visitor is None else None,
                'worker': w_stat,
                'online_modes': o_modes,
                'flow': f_stat,
                'now': t,
            }
    if early is not None:
        st, body, hdr = early
        return h.send(st, body, hdr=hdr) if hdr else h.send(st, body)
    if active_cnt == 0:
        etag = fp_etag
    else:
        etag = 'c1-' + hashlib.sha256(srv.pack({k: v for k, v in out.items() if k != 'now'}).encode()).hexdigest()[:18]
    payload_bytes = srv.pack({**out, 'etag': etag}).encode()
    db_runtime.STATE_CACHE.set(dbp, cache_key, ver, (t, etag, payload_bytes, active_cnt), ttl=1.0 if active_cnt else 2.0)
    if req_etag and req_etag == etag:
        return h.send(200, {'unchanged': True, 'etag': etag, 'now': out['now']})
    return h.send(200, payload_bytes)


def handle_jobs_query(h, qs, srv):
    """Read-only paginated jobs query for page 2+, filters, search, failed drawer, stitch/packager pickers."""
    payload = None
    with srv.ro_db() as c:
        visitor = h.visitor(c)
        raw_ids = srv.s((qs.get('ids') or [''])[0], 1400)
        if raw_ids:
            jids = [x.strip() for x in raw_ids.split(',') if re.fullmatch(r'[A-Za-z0-9_-]{1,100}', x.strip())][:_MAX_IDS_BATCH]
            if not jids:
                payload = {'jobs': []}
            else:
                ph = ','.join('?' for _ in jids)
                vis_sql = '' if visitor is None else ' AND visitor=?'
                vis_args = () if visitor is None else (visitor,)
                rows = c.execute(f'SELECT rowid, * FROM jobs WHERE id IN ({ph}){vis_sql}', (*jids, *vis_args)).fetchall()
                t = srv.now()
                fctx = fleet.state_context(c, t) if any(r['state'] in ('planning', 'queued', 'running') for r in rows) else None
                payload = {'jobs': [srv.jobrow(r, c=c, slim=True, fleet_ctx=fctx, now_ts=t) for r in rows]}
        else:
            kind = (qs.get('kind') or ['video'])[0]
            if kind not in ('video', 'image', 'all'):
                kind = 'video'
            flt = (qs.get('filter') or ['all'])[0]
            if flt not in ('all', 'active', 'done', 'ready', 'failed'):
                flt = 'all'
            q_raw = srv.s((qs.get('q') or [''])[0], 160)
            page = _clamp_int((qs.get('page') or [1])[0], 1, 1, 500)
            page_size = _clamp_int((qs.get('page_size') or [_DEFAULT_PAGE_SIZE])[0], _DEFAULT_PAGE_SIZE, 1, _MAX_PAGE_SIZE)

            base_clauses = ['COALESCE(archived,0)=0']
            base_params = []
            if visitor is not None:
                base_clauses.append('visitor=?')
                base_params.append(visitor)
            if kind == 'image':
                base_clauses.append("precision='image-bf16'")
            elif kind == 'video':
                base_clauses.append("(precision IS NULL OR precision!='image-bf16')")
            tokens = [t.lower() for t in q_raw.split() if t][:6]
            for tok in tokens:
                base_clauses.append(
                    "LOWER(COALESCE(brief,'')||' '||COALESCE(prompt,'')||' '||COALESCE(gpu,'')||' '||COALESCE(note,'')||' '||COALESCE(quality,'')||' '||COALESCE(aspect,'')||' '||id) LIKE ? ESCAPE '\\'"
                )
                base_params.append('%' + _escape_like(tok) + '%')
            base_where = ' AND '.join(base_clauses)

            cnt_row = c.execute(
                f"""SELECT
                    COALESCE(SUM(CASE WHEN state NOT IN ('failed','cancelled') THEN 1 ELSE 0 END), 0),
                    COALESCE(SUM(CASE WHEN state IN ('planning','queued','running') THEN 1 ELSE 0 END), 0),
                    COALESCE(SUM(CASE WHEN state='done' THEN 1 ELSE 0 END), 0),
                    COALESCE(SUM(CASE WHEN state='done' AND media_sha IS NOT NULL AND media_sha!='' THEN 1 ELSE 0 END), 0),
                    COALESCE(SUM(CASE WHEN state IN ('failed','cancelled') THEN 1 ELSE 0 END), 0)
                FROM jobs WHERE {base_where}""",
                tuple(base_params),
            ).fetchone()
            q_counts = {
                'all': int(cnt_row[0]),
                'active': int(cnt_row[1]),
                'done': int(cnt_row[2]),
                'ready': int(cnt_row[3]),
                'failed': int(cnt_row[4]),
            }

            flt_clause = {
                'all': "state NOT IN ('failed','cancelled')",
                'active': "state IN ('planning','queued','running')",
                'done': "state='done'",
                'ready': "state='done' AND media_sha IS NOT NULL AND media_sha!=''",
                'failed': "state IN ('failed','cancelled')",
            }[flt]
            total = q_counts[flt]
            total_pages = max(1, (total + page_size - 1) // page_size)
            eff_page = min(page, total_pages)
            offset = (eff_page - 1) * page_size
            rows = c.execute(
                f'SELECT rowid, * FROM jobs WHERE {base_where} AND {flt_clause} ORDER BY created DESC, rowid DESC LIMIT ? OFFSET ?',
                (*base_params, page_size, offset),
            ).fetchall()
            t = srv.now()
            fctx = fleet.state_context(c, t) if any(r['state'] in ('planning', 'queued', 'running') for r in rows) else None
            items = [
                srv.jobrow(r, c=c, slim=not (r['state'] in ('planning', 'queued', 'running')), fleet_ctx=fctx, now_ts=t)
                for r in rows
            ]
            if flt == 'ready':
                items = [j for j in items if j.get('media_ready')]
            payload = {
                'jobs': items,
                'total': total,
                'page': eff_page,
                'page_size': page_size,
                'total_pages': total_pages,
                'counts': q_counts,
            }
    return h.send(200, payload)


def handle_topic_get(h, tid, srv):
    """Hydrate a single topic's full JSON + its referenced jobs on demand."""
    with srv.ro_db() as c:
        visitor = h.visitor(c)
        r = c.execute(
            'SELECT data FROM topics WHERE id=? AND ((? IS NULL AND visitor IS NULL) OR visitor=?)',
            (tid, visitor, visitor),
        ).fetchone()
        if not r:
            srv.fail(404, '没有此主题')
        obj = json.loads(r['data'])
        pinned_ids = topic_job_ids(obj)
        t = srv.now()
        fctx = fleet.state_context(c, t) if pinned_ids else None
        pinned_jobs = _fetch_pinned_rows(c, visitor, pinned_ids, set(), srv, fleet_ctx=fctx, now_ts=t)
    return h.send(200, {'topic': obj, 'pinned_jobs': pinned_jobs})
