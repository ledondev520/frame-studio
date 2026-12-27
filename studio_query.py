"""Paginated state/jobs query handlers, precomputed topic stubs, O(1) job_stats, FTS5 search, and SingleFlight STATE_CACHE."""
import gzip
import hashlib
import json
import os
import re
import sqlite3

import bg_workers
import db_runtime
import db_schema
import fleet
import http_transport
import media
import state_cache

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


def _empty_counts():
    return (
        {
            'video': {'all': 0, 'active': 0, 'done': 0, 'ready': 0, 'failed': 0},
            'image': {'all': 0, 'active': 0, 'done': 0, 'ready': 0, 'failed': 0},
        },
        {'video': 0, 'image': 0},
        0,
    )


def _read_job_stats_row(c, visitor):
    """O(1) primary-key lookup in trigger-maintained job_stats (returns None if table absent)."""
    scope = '__all__' if visitor is None else visitor
    try:
        return c.execute('SELECT * FROM job_stats WHERE scope=?', (scope,)).fetchone()
    except sqlite3.OperationalError:
        return None


def _counts_from_stats_row(sr):
    if sr is None:
        return _empty_counts()
    counts = {
        'video': {
            'all': int(sr['v_nonfail']),
            'active': int(sr['v_active']),
            'done': int(sr['v_done']),
            'ready': int(sr['v_ready']),
            'failed': int(sr['v_failed']),
        },
        'image': {
            'all': int(sr['i_nonfail']),
            'active': int(sr['i_active']),
            'done': int(sr['i_done']),
            'ready': int(sr['i_ready']),
            'failed': int(sr['i_failed']),
        },
    }
    totals = {'video': int(sr['v_total']), 'image': int(sr['i_total'])}
    return counts, totals, int(sr['archived_cnt'])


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
    """Return (counts, totals, archived_count) in O(1) via job_stats (with legacy fallback)."""
    try:
        has_stats = c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='job_stats'").fetchone()
    except sqlite3.OperationalError:
        has_stats = None
    if has_stats is not None:
        return _counts_from_stats_row(_read_job_stats_row(c, visitor))

    where = 'archived=0'
    params = ()
    if visitor is not None:
        where = 'visitor=? AND archived=0'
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
    counts, totals, _ = _empty_counts()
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
        arch_cnt = int(c.execute('SELECT COUNT(*) FROM jobs WHERE archived=1').fetchone()[0])
    else:
        arch_cnt = int(c.execute('SELECT COUNT(*) FROM jobs WHERE visitor=? AND archived=1', (visitor,)).fetchone()[0])
    return counts, totals, arch_cnt


def load_topics_slim(c, visitor, active_topic_id, srv):
    """Load up to 40 topic stubs without reading full data blobs for the 39 inactive topics."""
    try:
        if visitor is None:
            meta_rows = c.execute(
                'SELECT id, stub_json, updated FROM topics WHERE visitor IS NULL ORDER BY updated DESC LIMIT 40'
            ).fetchall()
        else:
            meta_rows = c.execute(
                'SELECT id, stub_json, updated FROM topics WHERE visitor=? ORDER BY updated DESC LIMIT 40',
                (visitor,),
            ).fetchall()
        has_stub_col = True
    except sqlite3.OperationalError:
        has_stub_col = False
        if visitor is None:
            meta_rows = c.execute(
                'SELECT id, data, updated FROM topics WHERE visitor IS NULL ORDER BY updated DESC LIMIT 40'
            ).fetchall()
        else:
            meta_rows = c.execute(
                'SELECT id, data, updated FROM topics WHERE visitor=? ORDER BY updated DESC LIMIT 40',
                (visitor,),
            ).fetchall()
    if not meta_rows:
        return [], []

    ids = [str(r['id']) for r in meta_rows]
    chosen_id = active_topic_id if active_topic_id in ids else ids[0]

    # Fetch full JSON blob ONLY for the active topic + any legacy row missing stub_json.
    need_full = [chosen_id]
    if has_stub_col:
        for r in meta_rows:
            if r['id'] != chosen_id and not r['stub_json']:
                need_full.append(r['id'])
    full_map = {}
    if has_stub_col and need_full:
        ph = ','.join('?' for _ in need_full)
        for fr in c.execute(f'SELECT id, data FROM topics WHERE id IN ({ph})', tuple(need_full)).fetchall():
            full_map[str(fr['id'])] = fr['data']
    elif not has_stub_col:
        for r in meta_rows:
            full_map[str(r['id'])] = r['data']

    pinned_ids = []
    cover_candidates = {}
    out = []
    for r in meta_rows:
        tid = str(r['id'])
        upd = r['updated']
        if tid == chosen_id:
            raw = full_map.get(tid)
            if not raw:
                continue
            try:
                obj = json.loads(raw)
            except Exception:
                continue
            if isinstance(obj, dict) and obj.get('id'):
                pinned_ids = topic_job_ids(obj)
                out.append(obj)
            continue

        stub = None
        if has_stub_col and r['stub_json']:
            try:
                stub = json.loads(r['stub_json'])
            except Exception:
                stub = None
        if not isinstance(stub, dict):
            raw = full_map.get(tid)
            if not raw:
                continue
            try:
                obj = json.loads(raw)
                if not isinstance(obj, dict) or not obj.get('id'):
                    continue
                stub = db_schema.build_topic_stub_dict(obj, upd)
            except Exception:
                continue

        cover_jid = stub.pop('_cover_jid', '')
        if cover_jid:
            cover_candidates[tid] = cover_jid
        out.append(stub)

    if cover_candidates:
        cids = list(dict.fromkeys(cover_candidates.values()))
        ph = ','.join('?' for _ in cids)
        vis_sql = '' if visitor is None else ' AND visitor=?'
        vis_args = () if visitor is None else (visitor,)
        jrows = c.execute(
            f'SELECT id, state, media_sha, precision, result FROM jobs WHERE id IN ({ph}){vis_sql}',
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
    """O(1) state fingerprint using job_stats + active-only partial index (covers both idle and active ETag)."""
    sr = _read_job_stats_row(c, visitor)
    if sr is not None:
        jstat = (
            int(sr['rev']), int(sr['max_updated']), int(sr['archived_cnt']),
            int(sr['v_total']), int(sr['v_active']), int(sr['v_done']), int(sr['v_ready']), int(sr['v_failed']),
            int(sr['i_total']), int(sr['i_active']), int(sr['i_done']), int(sr['i_ready']), int(sr['i_failed']),
        )
        active_cnt = int(sr['v_active']) + int(sr['i_active'])
    else:
        # Legacy DB fallback if job_stats does not exist yet
        if visitor is None:
            jstat = tuple(c.execute(
                """SELECT COUNT(*), COALESCE(MAX(updated),0), COALESCE(SUM(COALESCE(updated,0)),0),
                          COALESCE(SUM(CASE WHEN archived=1 THEN 1 ELSE 0 END),0),
                          COALESCE(SUM(CASE WHEN state IN ('planning','queued','running') THEN 1 ELSE 0 END),0),
                          COALESCE(SUM(CASE WHEN state='done' THEN 1 ELSE 0 END),0),
                          COALESCE(SUM(CASE WHEN state IN ('failed','cancelled') THEN 1 ELSE 0 END),0),
                          COALESCE(SUM(length(COALESCE(media_sha,''))),0),
                          COALESCE(MAX(id),'') FROM jobs"""
            ).fetchone())
        else:
            jstat = tuple(c.execute(
                """SELECT COUNT(*), COALESCE(MAX(updated),0), COALESCE(SUM(COALESCE(updated,0)),0),
                          COALESCE(SUM(CASE WHEN archived=1 THEN 1 ELSE 0 END),0),
                          COALESCE(SUM(CASE WHEN state IN ('planning','queued','running') THEN 1 ELSE 0 END),0),
                          COALESCE(SUM(CASE WHEN state='done' THEN 1 ELSE 0 END),0),
                          COALESCE(SUM(CASE WHEN state IN ('failed','cancelled') THEN 1 ELSE 0 END),0),
                          COALESCE(SUM(length(COALESCE(media_sha,''))),0),
                          COALESCE(MAX(id),'') FROM jobs WHERE visitor=?""",
                (visitor,),
            ).fetchone())
        active_cnt = int(jstat[4])

    # Include compact active-jobs + sampler digest so active_cnt > 0 ALSO supports fast ETag short-circuit!
    active_sig = ()
    if active_cnt > 0:
        if visitor is None:
            a_row = c.execute(
                """SELECT COUNT(*), COALESCE(MAX(updated),0), COALESCE(SUM(COALESCE(progress,0)),0),
                          COALESCE(SUM(length(COALESCE(shots,''))),0), COALESCE(SUM(length(COALESCE(message,''))),0)
                   FROM jobs WHERE state IN ('planning','queued','running')"""
            ).fetchone()
        else:
            a_row = c.execute(
                """SELECT COUNT(*), COALESCE(MAX(updated),0), COALESCE(SUM(COALESCE(progress,0)),0),
                          COALESCE(SUM(length(COALESCE(shots,''))),0), COALESCE(SUM(length(COALESCE(message,''))),0)
                   FROM jobs WHERE state IN ('planning','queued','running') AND visitor=?""",
                (visitor,),
            ).fetchone()
        s_row = c.execute('SELECT COUNT(*), COALESCE(MAX(seen),0), COALESCE(SUM(done),0) FROM sampler_ticks').fetchone()
        active_sig = (tuple(a_row), tuple(s_row), (now_ts or srv.now())//10 if active_cnt else 0)

    dr_meta = tuple(c.execute('SELECT updated, length(data) FROM drafts WHERE id=1').fetchone() or (0, 0)) if visitor is None else (0, 0)
    if visitor is None:
        tstat = tuple(c.execute(
            'SELECT COUNT(*), COALESCE(MAX(updated),0), COALESCE(SUM(COALESCE(updated,0)),0) FROM topics WHERE visitor IS NULL'
        ).fetchone())
    else:
        tstat = tuple(c.execute(
            'SELECT COUNT(*), COALESCE(MAX(updated),0), COALESCE(SUM(COALESCE(updated,0)),0) FROM topics WHERE visitor=?',
            (visitor,),
        ).fetchone())
    wr = c.execute('SELECT gpu, seen FROM workers ORDER BY seen DESC LIMIT 1').fetchone()
    w_stat = srv.worker_status(wr, c, fleet_ctx=fleet_ctx, now_ts=now_ts)
    o_modes = srv.online_modes(c)
    f_stat = srv.flow_state(c, public=bool(visitor))
    fs_mtimes = (_dir_mtime_ns(srv.DATA / 'media'), _dir_mtime_ns(srv.DATA / 'previews'))
    fp_obj = {
        'v': 84,
        'role': 'guest' if visitor else 'owner',
        'ps': page_size,
        'at': active_topic_id,
        'j': jstat,
        'a': active_sig,
        't': tstat,
        'd': dr_meta,
        'w': w_stat,
        'om': o_modes,
        'f': f_stat,
        'fs': fs_mtimes,
    }
    fp_etag = 'f1-' + hashlib.sha256(srv.pack_bytes(fp_obj)).hexdigest()[:18]
    return active_cnt, fp_etag, w_stat, o_modes, f_stat


def _unpack_cache_entry(cached):
    """Unpack 4-tuple (legacy) or 6-tuple (v4 with prefix_bytes + gz_pair) safely."""
    if len(cached) >= 6:
        return cached[0], cached[1], cached[2], cached[3], cached[4], cached[5]
    return cached[0], cached[1], cached[2], cached[3], None, None


def handle_state(h, qs, cookie_attr, srv):
    req_etag = srv.s((qs.get('etag') or [''])[0], 40)
    page_size = _clamp_int((qs.get('page_size') or [_DEFAULT_STATE_PAGE_SIZE])[0], _DEFAULT_STATE_PAGE_SIZE, 4, _MAX_PAGE_SIZE)
    active_topic = srv.s((qs.get('active_topic') or [''])[0], 80)
    dbp = srv._db_path() if hasattr(srv, '_db_path') else (srv.DATA / 'studio.sqlite')
    fs_mtimes = (_dir_mtime_ns(srv.DATA / 'media'), _dir_mtime_ns(srv.DATA / 'previews'))
    want_gz = http_transport.accepts_gzip(h.headers)

    # 1. Authenticate + check for fresh guest cookie inside a lightweight ro_db call (released before send).
    early = None
    visitor = None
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
                None,
            )

    if early is not None:
        st, body, hdr, gz_b = early
        return h.send(st, body, hdr=hdr, gz_blob=gz_b)

    # Contract B: include heartbeat online status bit so Flow online/offline transition busts cache without SQLite writes.
    hb_seen = srv.flow_heartbeat_seen(srv.DATA) if hasattr(srv, 'flow_heartbeat_seen') else 0
    hb_alive = 1 if (hb_seen and (t - hb_seen) < 120) else 0
    scope = 'owner' if visitor is None else 'guest'
    cache_key = ('state', scope, visitor, page_size, active_topic, fs_mtimes, str(srv.KEYS), hb_alive)

    # 2. Fast cache check (single probe acquisition, O(1) bytes tail splice + cached gz_bytes).
    ver, cached = db_runtime.STATE_CACHE.get_with_version(dbp, cache_key)
    if cached is not None:
        cached_t, cached_etag, cached_bytes, cached_active, prefix_bytes, gz_pair = _unpack_cache_entry(cached)
        max_age = 2 if cached_active else 30
        if abs(t - cached_t) <= max_age:
            if req_etag and req_etag == cached_etag:
                return h.send(200, {'unchanged': True, 'etag': cached_etag, 'now': t})
            if cached_bytes is not None:
                if t == cached_t:
                    gz_b = gz_pair[1] if (want_gz and gz_pair and gz_pair[0] == t) else None
                    if want_gz and gz_b is None and len(cached_bytes) >= http_transport.GZIP_MIN_BYTES:
                        gz_b = gzip.compress(cached_bytes, compresslevel=5, mtime=0)
                        db_runtime.STATE_CACHE.update_if_same_version(
                            dbp, cache_key, ver,
                            (cached_t, cached_etag, cached_bytes, cached_active, prefix_bytes, (t, gz_b)),
                            ttl=2.0 if cached_active else 30.0,
                        )
                    return h.send(200, cached_bytes, gz_blob=gz_b)
                if prefix_bytes is not None:
                    spliced = state_cache.splice_json_now(prefix_bytes, t)
                    gz_b = gz_pair[1] if (want_gz and gz_pair and gz_pair[0] == t) else None
                    if want_gz and gz_b is None and len(spliced) >= http_transport.GZIP_MIN_BYTES:
                        gz_b = gzip.compress(spliced, compresslevel=5, mtime=0)
                        db_runtime.STATE_CACHE.update_if_same_version(
                            dbp, cache_key, ver,
                            (t, cached_etag, spliced, cached_active, prefix_bytes, (t, gz_b)),
                            ttl=2.0 if cached_active else 30.0,
                        )
                    return h.send(200, spliced, gz_blob=gz_b)

    # 3. SingleFlight leader computation: coalesces concurrent cold misses into 1 DB pass!
    def _compute_state():
        # Double-check cache inside leader in case a prior leader just filled it.
        v_cur, hit = db_runtime.STATE_CACHE.get_with_version(dbp, cache_key)
        if hit is not None:
            return ('cached', v_cur, hit)

        need_requeue = False
        with srv.ro_db() as c:
            t_cur = srv.now()
            counts, totals, arch_cnt = job_counts(c, visitor)
            any_active = (counts['video']['active'] + counts['image']['active']) > 0
            if any_active and bg_workers.needs_lease_or_fallback(c, srv):
                need_requeue = True

        if need_requeue:
            with srv.db() as wc:
                bg_workers.requeue_and_fallback(wc, srv)
            v_cur = db_runtime.STATE_CACHE.version(dbp)

        with srv.ro_db() as c:
            t_cur = srv.now()
            fleet_ctx = fleet.state_context(c, t_cur)
            active_cnt, fp_etag, w_stat, o_modes, f_stat = state_fingerprint(
                c, visitor, page_size, active_topic, srv, fleet_ctx=fleet_ctx, now_ts=t_cur
            )
            if req_etag and req_etag == fp_etag:
                db_runtime.STATE_CACHE.set(
                    dbp, cache_key, v_cur, (t_cur, fp_etag, None, active_cnt, None, None),
                    ttl=2.0 if active_cnt else 30.0,
                )
                return ('unchanged', v_cur, (t_cur, fp_etag))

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
                    f"SELECT rowid, * FROM jobs WHERE {vis_where}archived=0 AND state IN ('planning','queued','running') ORDER BY created DESC, rowid DESC LIMIT 40",
                    vis_args,
                ).fetchall():
                    if r['id'] not in seen_ids:
                        seen_ids.add(r['id'])
                        extra_rows.append(r)
            recent_cut = t_cur - 180
            recent_fails = c.execute(
                f"SELECT rowid, * FROM jobs WHERE {vis_where}archived=0 AND state IN ('failed','cancelled') AND updated>=? ORDER BY updated DESC LIMIT 4",
                (*vis_args, recent_cut),
            ).fetchall()
            recent_fail_list = [srv.jobrow(r, c=c, slim=True, fleet_ctx=fleet_ctx, now_ts=t_cur) for r in recent_fails if r['id'] not in seen_ids]

            full_ids = {r['id'] for r in (*vrows[:1], *irows[:1])}
            rows = sorted([*vrows, *irows, *extra_rows], key=lambda r: (r['created'] or 0, r['rowid']), reverse=True)
            jlist = [
                srv.jobrow(r, c=c, slim=not (r['id'] in full_ids or r['state'] in ('planning', 'queued', 'running')), fleet_ctx=fleet_ctx, now_ts=t_cur)
                for r in rows
            ]
            topics_list, pinned_ids = load_topics_slim(c, visitor, active_topic, srv)
            pinned_jobs = _fetch_pinned_rows(c, visitor, pinned_ids, seen_ids, srv, fleet_ctx=fleet_ctx, now_ts=t_cur)
            dr = c.execute('SELECT data FROM drafts WHERE id=1').fetchone() if visitor is None else None
            out_base = {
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
                'etag': fp_etag,
            }
        # Single JSON serialization (zero double pack!): slice trailing '}' for O(1) 'now' splicing.
        prefix_bytes = srv.pack_bytes(out_base)[:-1]
        payload_bytes = state_cache.splice_json_now(prefix_bytes, t_cur)
        gz_pair = (t_cur, gzip.compress(payload_bytes, compresslevel=5, mtime=0)) if (want_gz and len(payload_bytes) >= http_transport.GZIP_MIN_BYTES) else None
        entry = (t_cur, fp_etag, payload_bytes, active_cnt, prefix_bytes, gz_pair)
        db_runtime.STATE_CACHE.set(dbp, cache_key, v_cur, entry, ttl=2.0 if active_cnt else 30.0)
        return ('full', v_cur, entry)

    kind_res, v_res, data_res = db_runtime.STATE_CACHE.do_singleflight(dbp, cache_key, _compute_state)
    if kind_res == 'unchanged':
        t_cur, fp_etag = data_res
        return h.send(200, {'unchanged': True, 'etag': fp_etag, 'now': t_cur})

    cached_t, cached_etag, cached_bytes, cached_active, prefix_bytes, gz_pair = _unpack_cache_entry(data_res)
    if req_etag and req_etag == cached_etag:
        return h.send(200, {'unchanged': True, 'etag': cached_etag, 'now': t})
    if cached_bytes is None:
        # Rare case: leader stored an etag-only entry while a follower requested full payload without etag.
        db_runtime.STATE_CACHE._entries.pop((os.path.abspath(str(dbp)), cache_key), None)
        _, _, data_res = _compute_state()
        cached_t, cached_etag, cached_bytes, cached_active, prefix_bytes, gz_pair = _unpack_cache_entry(data_res)
    if t != cached_t and prefix_bytes is not None:
        body = state_cache.splice_json_now(prefix_bytes, t)
        gz_b = gz_pair[1] if (want_gz and gz_pair and gz_pair[0] == t) else None
        return h.send(200, body, gz_blob=gz_b)
    gz_b = gz_pair[1] if (want_gz and gz_pair and gz_pair[0] == cached_t) else None
    return h.send(200, cached_bytes, gz_blob=gz_b)


def _fts_phrase_query(tokens):
    """Build safe trigram FTS5 MATCH expression for tokens of length >= 3."""
    return ' '.join('"' + tok.replace('"', '""') + '"' for tok in tokens)


def handle_jobs_query(h, qs, srv):
    """Read-only paginated jobs query with O(1) job_stats counts, indexed archived=0, and trigram FTS5 search."""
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

            tokens = [tok.lower() for tok in q_raw.split() if tok][:6]
            fts_tokens = [tok for tok in tokens if len(tok) >= 3]
            short_tokens = [tok for tok in tokens if len(tok) < 3]

            base_clauses = ['j.archived=0']
            base_params = []
            if visitor is not None:
                base_clauses.append('j.visitor=?')
                base_params.append(visitor)
            if kind == 'image':
                base_clauses.append("j.precision='image-bf16'")
            elif kind == 'video':
                base_clauses.append("(j.precision IS NULL OR j.precision!='image-bf16')")

            use_fts = False
            if fts_tokens:
                try:
                    use_fts = bool(c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='jobs_fts'").fetchone())
                except sqlite3.OperationalError:
                    use_fts = False

            like_tokens = short_tokens if use_fts else tokens
            for tok in like_tokens:
                base_clauses.append(
                    "LOWER(COALESCE(j.brief,'')||' '||COALESCE(j.prompt,'')||' '||COALESCE(j.gpu,'')||' '||COALESCE(j.note,'')||' '||COALESCE(j.quality,'')||' '||COALESCE(j.aspect,'')||' '||j.id) LIKE ? ESCAPE '\\'"
                )
                base_params.append('%' + _escape_like(tok) + '%')

            if use_fts:
                from_sql = 'jobs_fts JOIN jobs j ON j.rowid=jobs_fts.rowid'
                base_clauses.insert(0, 'jobs_fts MATCH ?')
                base_params.insert(0, _fts_phrase_query(fts_tokens))
            else:
                from_sql = 'jobs j'

            base_where = ' AND '.join(base_clauses)

            # Fast O(1) counts from job_stats whenever there is no search query `q`!
            q_counts = None
            if not tokens:
                sr = _read_job_stats_row(c, visitor)
                if sr is not None:
                    cnts, _, _ = _counts_from_stats_row(sr)
                    if kind == 'video':
                        q_counts = cnts['video']
                    elif kind == 'image':
                        q_counts = cnts['image']
                    else:
                        q_counts = {k: cnts['video'][k] + cnts['image'][k] for k in ('all', 'active', 'done', 'ready', 'failed')}

            if q_counts is None:
                try:
                    cnt_row = c.execute(
                        f"""SELECT
                            COALESCE(SUM(CASE WHEN j.state NOT IN ('failed','cancelled') THEN 1 ELSE 0 END), 0),
                            COALESCE(SUM(CASE WHEN j.state IN ('planning','queued','running') THEN 1 ELSE 0 END), 0),
                            COALESCE(SUM(CASE WHEN j.state='done' THEN 1 ELSE 0 END), 0),
                            COALESCE(SUM(CASE WHEN j.state='done' AND j.media_sha IS NOT NULL AND j.media_sha!='' THEN 1 ELSE 0 END), 0),
                            COALESCE(SUM(CASE WHEN j.state IN ('failed','cancelled') THEN 1 ELSE 0 END), 0)
                        FROM {from_sql} WHERE {base_where}""",
                        tuple(base_params),
                    ).fetchone()
                except sqlite3.OperationalError:
                    # Graceful fallback to LIKE if FTS5 rejects an exotic query syntax
                    use_fts = False
                    from_sql = 'jobs j'
                    base_clauses = ['j.archived=0']
                    base_params = []
                    if visitor is not None:
                        base_clauses.append('j.visitor=?')
                        base_params.append(visitor)
                    if kind == 'image':
                        base_clauses.append("j.precision='image-bf16'")
                    elif kind == 'video':
                        base_clauses.append("(j.precision IS NULL OR j.precision!='image-bf16')")
                    for tok in tokens:
                        base_clauses.append(
                            "LOWER(COALESCE(j.brief,'')||' '||COALESCE(j.prompt,'')||' '||COALESCE(j.gpu,'')||' '||COALESCE(j.note,'')||' '||COALESCE(j.quality,'')||' '||COALESCE(j.aspect,'')||' '||j.id) LIKE ? ESCAPE '\\'"
                        )
                        base_params.append('%' + _escape_like(tok) + '%')
                    base_where = ' AND '.join(base_clauses)
                    cnt_row = c.execute(
                        f"""SELECT
                            COALESCE(SUM(CASE WHEN j.state NOT IN ('failed','cancelled') THEN 1 ELSE 0 END), 0),
                            COALESCE(SUM(CASE WHEN j.state IN ('planning','queued','running') THEN 1 ELSE 0 END), 0),
                            COALESCE(SUM(CASE WHEN j.state='done' THEN 1 ELSE 0 END), 0),
                            COALESCE(SUM(CASE WHEN j.state='done' AND j.media_sha IS NOT NULL AND j.media_sha!='' THEN 1 ELSE 0 END), 0),
                            COALESCE(SUM(CASE WHEN j.state IN ('failed','cancelled') THEN 1 ELSE 0 END), 0)
                        FROM {from_sql} WHERE {base_where}""",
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
                'all': "j.state NOT IN ('failed','cancelled')",
                'active': "j.state IN ('planning','queued','running')",
                'done': "j.state='done'",
                'ready': "j.state='done' AND j.media_sha IS NOT NULL AND j.media_sha!=''",
                'failed': "j.state IN ('failed','cancelled')",
            }[flt]
            total = q_counts[flt]
            total_pages = max(1, (total + page_size - 1) // page_size)
            eff_page = min(page, total_pages)
            offset = (eff_page - 1) * page_size
            rows = c.execute(
                f'SELECT j.rowid, j.* FROM {from_sql} WHERE {base_where} AND {flt_clause} ORDER BY j.created DESC, j.rowid DESC LIMIT ? OFFSET ?',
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
        if visitor is None:
            r = c.execute('SELECT data FROM topics WHERE id=? AND visitor IS NULL', (tid,)).fetchone()
        else:
            r = c.execute('SELECT data FROM topics WHERE id=? AND visitor=?', (tid, visitor)).fetchone()
        if not r:
            srv.fail(404, '没有此主题')
        obj = json.loads(r['data'])
        pinned_ids = topic_job_ids(obj)
        t = srv.now()
        fctx = fleet.state_context(c, t) if pinned_ids else None
        pinned_jobs = _fetch_pinned_rows(c, visitor, pinned_ids, set(), srv, fleet_ctx=fctx, now_ts=t)
    return h.send(200, {'topic': obj, 'pinned_jobs': pinned_jobs})
