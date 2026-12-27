"""SQLite schema migrations, partial/composite indexes, FTS5 jobs search, incremental job_stats triggers, and topics.stub_json."""
import json
import sqlite3

import checkpoints
import db_runtime
import decision_qa
import fleet
import packager
import preparation
import sampling
import shot_relay
import shot_tasks
import storyboard
import usage_ledger


def build_topic_stub_dict(obj, updated_fallback=0):
    """Build lightweight topic stub dict (including internal _cover_jid) from full topic JSON object."""
    tid = str(obj.get('id') or '')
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
        'updatedAt': obj.get('updatedAt') or updated_fallback,
        'refs': obj.get('refs') or [],
        'directions': [],
        '_stub': True,
        '_dir_count': len(dirs),
        '_media_count': media_cnt,
    }
    if cover_jid:
        stub['_cover_jid'] = cover_jid
    return stub


def build_topic_stub_json(obj, updated_fallback=0):
    return json.dumps(build_topic_stub_dict(obj, updated_fallback), ensure_ascii=False, separators=(',', ':'))


def _stats_delta_sql(scope_expr, row_alias, sign):
    """Generate SQL adjusting job_stats counts by +1 (UPSERT) or -1 (UPDATE) for one row."""
    a = row_alias
    is_img = f"(COALESCE({a}.precision,'quantized')='image-bf16')"
    is_vid = f"(COALESCE({a}.precision,'quantized')!='image-bf16')"
    not_arch = f"(COALESCE({a}.archived,0)=0)"
    is_arch = f"(COALESCE({a}.archived,0)=1)"
    nonfail = f"({a}.state NOT IN ('failed','cancelled'))"
    active = f"({a}.state IN ('planning','queued','running'))"
    done = f"({a}.state='done')"
    ready = f"({a}.state='done' AND {a}.media_sha IS NOT NULL AND {a}.media_sha!='')"
    failed = f"({a}.state IN ('failed','cancelled'))"
    upd_expr = f"COALESCE({a}.updated,0)"
    conds = (
        ('v_total', f"{not_arch} AND {is_vid}"),
        ('v_nonfail', f"{not_arch} AND {is_vid} AND {nonfail}"),
        ('v_active', f"{not_arch} AND {is_vid} AND {active}"),
        ('v_done', f"{not_arch} AND {is_vid} AND {done}"),
        ('v_ready', f"{not_arch} AND {is_vid} AND {ready}"),
        ('v_failed', f"{not_arch} AND {is_vid} AND {failed}"),
        ('i_total', f"{not_arch} AND {is_img}"),
        ('i_nonfail', f"{not_arch} AND {is_img} AND {nonfail}"),
        ('i_active', f"{not_arch} AND {is_img} AND {active}"),
        ('i_done', f"{not_arch} AND {is_img} AND {done}"),
        ('i_ready', f"{not_arch} AND {is_img} AND {ready}"),
        ('i_failed', f"{not_arch} AND {is_img} AND {failed}"),
        ('archived_cnt', is_arch),
    )
    if sign < 0:
        sets = [f"{n}=MAX(0,{n}-CASE WHEN {cond} THEN 1 ELSE 0 END)" for n, cond in conds]
        sets.append('rev=rev+1')
        return f"UPDATE job_stats SET {','.join(sets)} WHERE scope={scope_expr};"
    names = [n for n, _ in conds] + ['rev', 'max_updated']
    vals = [f"CASE WHEN {cond} THEN 1 ELSE 0 END" for _, cond in conds] + ['1', upd_expr]
    upd_sets = [f"{n}={n}+excluded.{n}" for n, _ in conds] + ['rev=rev+1', 'max_updated=MAX(max_updated,excluded.max_updated)']
    return (
        f"INSERT INTO job_stats(scope,{','.join(names)}) VALUES({scope_expr},{','.join(vals)}) "
        f"ON CONFLICT(scope) DO UPDATE SET {','.join(upd_sets)};"
    )


def _setup_job_stats(c):
    c.execute("""CREATE TABLE IF NOT EXISTS job_stats(
        scope TEXT PRIMARY KEY,
        v_total INTEGER NOT NULL DEFAULT 0,
        v_nonfail INTEGER NOT NULL DEFAULT 0,
        v_active INTEGER NOT NULL DEFAULT 0,
        v_done INTEGER NOT NULL DEFAULT 0,
        v_ready INTEGER NOT NULL DEFAULT 0,
        v_failed INTEGER NOT NULL DEFAULT 0,
        i_total INTEGER NOT NULL DEFAULT 0,
        i_nonfail INTEGER NOT NULL DEFAULT 0,
        i_active INTEGER NOT NULL DEFAULT 0,
        i_done INTEGER NOT NULL DEFAULT 0,
        i_ready INTEGER NOT NULL DEFAULT 0,
        i_failed INTEGER NOT NULL DEFAULT 0,
        archived_cnt INTEGER NOT NULL DEFAULT 0,
        rev INTEGER NOT NULL DEFAULT 0,
        max_updated INTEGER NOT NULL DEFAULT 0
    )""")
    # Drop & recreate triggers idempotently so schema upgrades always install latest trigger logic.
    for trg in ('trg_job_stats_ai', 'trg_job_stats_ai_vis', 'trg_job_stats_ad', 'trg_job_stats_ad_vis', 'trg_job_stats_au', 'trg_job_stats_au_oldvis', 'trg_job_stats_au_newvis'):
        c.execute(f'DROP TRIGGER IF EXISTS {trg}')

    c.execute(f"CREATE TRIGGER trg_job_stats_ai AFTER INSERT ON jobs BEGIN {_stats_delta_sql(repr('__all__'), 'NEW', 1)} END")
    c.execute(f"CREATE TRIGGER trg_job_stats_ai_vis AFTER INSERT ON jobs WHEN NEW.visitor IS NOT NULL BEGIN {_stats_delta_sql('NEW.visitor', 'NEW', 1)} END")
    c.execute(f"CREATE TRIGGER trg_job_stats_ad AFTER DELETE ON jobs BEGIN {_stats_delta_sql(repr('__all__'), 'OLD', -1)} END")
    c.execute(f"CREATE TRIGGER trg_job_stats_ad_vis AFTER DELETE ON jobs WHEN OLD.visitor IS NOT NULL BEGIN {_stats_delta_sql('OLD.visitor', 'OLD', -1)} END")
    # Narrow UPDATE triggers to count/content-affecting columns (skip lease/progress/archived-only updates
    # to avoid write amplification; archive endpoints update job_stats directly via apply_archive_stats).
    upd_cols = 'state,precision,media_sha,visitor,qa_json,result,brief,prompt,note'
    c.execute(
        f"CREATE TRIGGER trg_job_stats_au AFTER UPDATE OF {upd_cols} ON jobs BEGIN "
        f"{_stats_delta_sql(repr('__all__'), 'OLD', -1)} {_stats_delta_sql(repr('__all__'), 'NEW', 1)} END"
    )
    c.execute(
        f"CREATE TRIGGER trg_job_stats_au_oldvis AFTER UPDATE OF {upd_cols} ON jobs WHEN OLD.visitor IS NOT NULL BEGIN "
        f"{_stats_delta_sql('OLD.visitor', 'OLD', -1)} END"
    )
    c.execute(
        f"CREATE TRIGGER trg_job_stats_au_newvis AFTER UPDATE OF {upd_cols} ON jobs WHEN NEW.visitor IS NOT NULL BEGIN "
        f"{_stats_delta_sql('NEW.visitor', 'NEW', 1)} END"
    )
    rebuild_job_stats(c)


def apply_archive_stats(c, job_ids, target_archived, now_ts):
    """Update job_stats deltas in-transaction before flipping jobs.archived for job_ids."""
    if not job_ids:
        return
    ph = ','.join('?' for _ in job_ids)
    rows = c.execute(
        f'SELECT visitor, precision, state, media_sha, archived FROM jobs WHERE id IN ({ph})',
        tuple(job_ids),
    ).fetchall()
    t_arch = 1 if target_archived else 0
    deltas = {}  # scope -> [vt, vn, va, vd, vr, vf, it, in_, ia, id_, ir, if_, arch]
    for r in rows:
        cur_arch = 1 if (r[4] or 0) else 0
        if cur_arch == t_arch:
            continue
        vis, prec, st, sha = r[0], r[1] or 'quantized', r[2] or '', r[3] or ''
        is_img = (prec == 'image-bf16')
        sign = -1 if t_arch == 1 else 1
        nonfail = 1 if st not in ('failed', 'cancelled') else 0
        active = 1 if st in ('planning', 'queued', 'running') else 0
        done = 1 if st == 'done' else 0
        ready = 1 if (done and bool(sha)) else 0
        failed = 1 if st in ('failed', 'cancelled') else 0
        scopes = ('__all__', vis) if vis else ('__all__',)
        for sc in scopes:
            d = deltas.setdefault(sc, [0] * 13)
            if not is_img:
                d[0] += sign
                d[1] += sign * nonfail
                d[2] += sign * active
                d[3] += sign * done
                d[4] += sign * ready
                d[5] += sign * failed
            else:
                d[6] += sign
                d[7] += sign * nonfail
                d[8] += sign * active
                d[9] += sign * done
                d[10] += sign * ready
                d[11] += sign * failed
            d[12] += -sign
    now_i = int(now_ts or 0)
    for sc, d in deltas.items():
        c.execute(
            """UPDATE job_stats SET
                v_total=MAX(0,v_total+?), v_nonfail=MAX(0,v_nonfail+?), v_active=MAX(0,v_active+?),
                v_done=MAX(0,v_done+?), v_ready=MAX(0,v_ready+?), v_failed=MAX(0,v_failed+?),
                i_total=MAX(0,i_total+?), i_nonfail=MAX(0,i_nonfail+?), i_active=MAX(0,i_active+?),
                i_done=MAX(0,i_done+?), i_ready=MAX(0,i_ready+?), i_failed=MAX(0,i_failed+?),
                archived_cnt=MAX(0,archived_cnt+?), rev=rev+1, max_updated=MAX(max_updated,?)
            WHERE scope=?""",
            (*d, now_i, sc),
        )


def rebuild_job_stats(c):
    """Idempotently rebuild job_stats from jobs table if empty or out-of-sync."""
    n_jobs = c.execute('SELECT COUNT(*) FROM jobs').fetchone()[0]
    row = c.execute("SELECT v_total + i_total + archived_cnt FROM job_stats WHERE scope='__all__'").fetchone()
    if row is not None and int(row[0] or 0) == int(n_jobs):
        return
    c.execute('DELETE FROM job_stats')
    agg = """
        COALESCE(SUM(CASE WHEN COALESCE(archived,0)=0 AND COALESCE(precision,'quantized')!='image-bf16' THEN 1 ELSE 0 END), 0),
        COALESCE(SUM(CASE WHEN COALESCE(archived,0)=0 AND COALESCE(precision,'quantized')!='image-bf16' AND state NOT IN ('failed','cancelled') THEN 1 ELSE 0 END), 0),
        COALESCE(SUM(CASE WHEN COALESCE(archived,0)=0 AND COALESCE(precision,'quantized')!='image-bf16' AND state IN ('planning','queued','running') THEN 1 ELSE 0 END), 0),
        COALESCE(SUM(CASE WHEN COALESCE(archived,0)=0 AND COALESCE(precision,'quantized')!='image-bf16' AND state='done' THEN 1 ELSE 0 END), 0),
        COALESCE(SUM(CASE WHEN COALESCE(archived,0)=0 AND COALESCE(precision,'quantized')!='image-bf16' AND state='done' AND media_sha IS NOT NULL AND media_sha!='' THEN 1 ELSE 0 END), 0),
        COALESCE(SUM(CASE WHEN COALESCE(archived,0)=0 AND COALESCE(precision,'quantized')!='image-bf16' AND state IN ('failed','cancelled') THEN 1 ELSE 0 END), 0),
        COALESCE(SUM(CASE WHEN COALESCE(archived,0)=0 AND COALESCE(precision,'quantized')='image-bf16' THEN 1 ELSE 0 END), 0),
        COALESCE(SUM(CASE WHEN COALESCE(archived,0)=0 AND COALESCE(precision,'quantized')='image-bf16' AND state NOT IN ('failed','cancelled') THEN 1 ELSE 0 END), 0),
        COALESCE(SUM(CASE WHEN COALESCE(archived,0)=0 AND COALESCE(precision,'quantized')='image-bf16' AND state IN ('planning','queued','running') THEN 1 ELSE 0 END), 0),
        COALESCE(SUM(CASE WHEN COALESCE(archived,0)=0 AND COALESCE(precision,'quantized')='image-bf16' AND state='done' THEN 1 ELSE 0 END), 0),
        COALESCE(SUM(CASE WHEN COALESCE(archived,0)=0 AND COALESCE(precision,'quantized')='image-bf16' AND state='done' AND media_sha IS NOT NULL AND media_sha!='' THEN 1 ELSE 0 END), 0),
        COALESCE(SUM(CASE WHEN COALESCE(archived,0)=0 AND COALESCE(precision,'quantized')='image-bf16' AND state IN ('failed','cancelled') THEN 1 ELSE 0 END), 0),
        COALESCE(SUM(CASE WHEN COALESCE(archived,0)=1 THEN 1 ELSE 0 END), 0),
        1,
        COALESCE(MAX(COALESCE(updated,0)), 0)
    """
    cols = 'scope,v_total,v_nonfail,v_active,v_done,v_ready,v_failed,i_total,i_nonfail,i_active,i_done,i_ready,i_failed,archived_cnt,rev,max_updated'
    c.execute(f"INSERT INTO job_stats({cols}) SELECT '__all__', {agg} FROM jobs")
    c.execute(f"INSERT INTO job_stats({cols}) SELECT visitor, {agg} FROM jobs WHERE visitor IS NOT NULL GROUP BY visitor")


def _setup_jobs_fts(c):
    """Create trigram external-content FTS5 virtual table + sync triggers (fails gracefully if FTS5 unavailable)."""
    try:
        has_fts = bool(c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='jobs_fts'").fetchone())
        if not has_fts:
            c.execute(
                "CREATE VIRTUAL TABLE jobs_fts USING fts5("
                "id, brief, prompt, gpu, note, quality, aspect, "
                "content='jobs', content_rowid='rowid', tokenize='trigram')"
            )
            c.execute("INSERT INTO jobs_fts(jobs_fts) VALUES('rebuild')")
        c.execute(
            "CREATE TRIGGER IF NOT EXISTS trg_jobs_fts_ai AFTER INSERT ON jobs BEGIN "
            "INSERT INTO jobs_fts(rowid,id,brief,prompt,gpu,note,quality,aspect) "
            "VALUES(NEW.rowid,COALESCE(NEW.id,''),COALESCE(NEW.brief,''),COALESCE(NEW.prompt,''),"
            "COALESCE(NEW.gpu,''),COALESCE(NEW.note,''),COALESCE(NEW.quality,''),COALESCE(NEW.aspect,'')); END"
        )
        c.execute(
            "CREATE TRIGGER IF NOT EXISTS trg_jobs_fts_ad AFTER DELETE ON jobs BEGIN "
            "INSERT INTO jobs_fts(jobs_fts,rowid,id,brief,prompt,gpu,note,quality,aspect) "
            "VALUES('delete',OLD.rowid,COALESCE(OLD.id,''),COALESCE(OLD.brief,''),COALESCE(OLD.prompt,''),"
            "COALESCE(OLD.gpu,''),COALESCE(OLD.note,''),COALESCE(OLD.quality,''),COALESCE(OLD.aspect,'')); END"
        )
        c.execute(
            "CREATE TRIGGER IF NOT EXISTS trg_jobs_fts_au AFTER UPDATE OF id,brief,prompt,gpu,note,quality,aspect ON jobs BEGIN "
            "INSERT INTO jobs_fts(jobs_fts,rowid,id,brief,prompt,gpu,note,quality,aspect) "
            "VALUES('delete',OLD.rowid,COALESCE(OLD.id,''),COALESCE(OLD.brief,''),COALESCE(OLD.prompt,''),"
            "COALESCE(OLD.gpu,''),COALESCE(OLD.note,''),COALESCE(OLD.quality,''),COALESCE(OLD.aspect,'')); "
            "INSERT INTO jobs_fts(rowid,id,brief,prompt,gpu,note,quality,aspect) "
            "VALUES(NEW.rowid,COALESCE(NEW.id,''),COALESCE(NEW.brief,''),COALESCE(NEW.prompt,''),"
            "COALESCE(NEW.gpu,''),COALESCE(NEW.note,''),COALESCE(NEW.quality,''),COALESCE(NEW.aspect,'')); END"
        )
    except sqlite3.OperationalError:
        pass


def _setup_topics_stub(c):
    tcols = {r[1] for r in c.execute('PRAGMA table_info(topics)')}
    if 'stub_json' not in tcols:
        c.execute('ALTER TABLE topics ADD COLUMN stub_json TEXT')
    c.execute('CREATE INDEX IF NOT EXISTS topics_null_vis ON topics(updated DESC) WHERE visitor IS NULL')
    missing = c.execute('SELECT id, data, updated FROM topics WHERE stub_json IS NULL').fetchall()
    if missing:
        updates = []
        for r in missing:
            try:
                obj = json.loads(r[1])
                if isinstance(obj, dict) and obj.get('id'):
                    updates.append((build_topic_stub_json(obj, r[2]), r[0]))
            except Exception:
                pass
        if updates:
            c.executemany('UPDATE topics SET stub_json=? WHERE id=?', updates)


def setup_schema(c):
    """Idempotently initialize all Studio tables, migrations, partial indexes, FTS5, and job_stats."""
    c.execute('PRAGMA journal_mode=WAL')
    c.execute('PRAGMA synchronous=NORMAL')
    checkpoints.setup(c)
    c.executescript("""CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, request TEXT UNIQUE, prompt TEXT, shots TEXT, seconds INTEGER, state TEXT, progress INTEGER, message TEXT, created INTEGER, updated INTEGER, wid TEXT, gpu TEXT, lease TEXT, deadline INTEGER, tries INTEGER DEFAULT 0, result TEXT);
    CREATE TABLE IF NOT EXISTS worker_modes(id TEXT PRIMARY KEY,precision TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS flow_status(id INTEGER PRIMARY KEY CHECK(id=1),seen INTEGER,auth INTEGER,model TEXT,image_model TEXT,cap INTEGER,message TEXT);
    CREATE TABLE IF NOT EXISTS video_api_attempts(job TEXT NOT NULL,spec TEXT NOT NULL,shot INTEGER NOT NULL,PRIMARY KEY(job,spec,shot));
    CREATE TABLE IF NOT EXISTS flow_handoffs(
        id TEXT PRIMARY KEY, job TEXT NOT NULL, lease TEXT NOT NULL, profile TEXT NOT NULL,
        mode TEXT NOT NULL, state TEXT NOT NULL, reason TEXT NOT NULL, created INTEGER NOT NULL,
        expires INTEGER NOT NULL, payload TEXT NOT NULL, quote INTEGER, source TEXT, digest TEXT,
        result TEXT, armed_at INTEGER, input_hash TEXT);
    CREATE INDEX IF NOT EXISTS handoff_pending ON flow_handoffs(state,expires);
    CREATE INDEX IF NOT EXISTS handoff_job ON flow_handoffs(job,lease);
    CREATE INDEX IF NOT EXISTS handoff_input ON flow_handoffs(input_hash,profile,created);
    CREATE TABLE IF NOT EXISTS flow_no_output(
        ticket TEXT PRIMARY KEY REFERENCES flow_handoffs(id), checked INTEGER NOT NULL,
        evidence TEXT NOT NULL CHECK(evidence IN ('failed','inputs-only')));
    CREATE TABLE IF NOT EXISTS flow_project_checks(
        ticket TEXT PRIMARY KEY REFERENCES flow_handoffs(id) ON DELETE CASCADE, binding TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS flow_holds(profile TEXT PRIMARY KEY, until_ts INTEGER NOT NULL, review INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS media_returns(
        job TEXT PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE, root TEXT NOT NULL, token TEXT NOT NULL);
    CREATE INDEX IF NOT EXISTS media_returns_token ON media_returns(token);
    CREATE TABLE IF NOT EXISTS pairs(verifier TEXT PRIMARY KEY, device TEXT, gpu TEXT, code TEXT UNIQUE, expiry INTEGER, approved INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS workers(id TEXT PRIMARY KEY,gpu TEXT,seen INTEGER);
    CREATE TABLE IF NOT EXISTS drafts(id INTEGER PRIMARY KEY CHECK(id=1),data TEXT,updated INTEGER);
    CREATE TABLE IF NOT EXISTS activations(digest TEXT PRIMARY KEY,expiry INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS sessions(digest TEXT PRIMARY KEY,expiry INTEGER);
    CREATE TABLE IF NOT EXISTS throttles(ip TEXT PRIMARY KEY,minute INTEGER,n INTEGER);
    CREATE TABLE IF NOT EXISTS ref_owners(id TEXT PRIMARY KEY,visitor TEXT,created INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS topics(id TEXT PRIMARY KEY,visitor TEXT,title TEXT,data TEXT NOT NULL,updated INTEGER NOT NULL);
    CREATE INDEX IF NOT EXISTS job_queue ON jobs(state,created);
    CREATE INDEX IF NOT EXISTS topics_owner ON topics(visitor,updated DESC);
    """)
    c.execute('BEGIN IMMEDIATE')
    fcols = {r[1] for r in c.execute('PRAGMA table_info(flow_status)')}
    for k in ('video_api', 'image_gemini', 'image_openai'):
        if k not in fcols:
            c.execute(f'ALTER TABLE flow_status ADD COLUMN {k} INTEGER NOT NULL DEFAULT 0')
    for k in ('credits', 'credits_seen'):
        if k not in fcols:
            c.execute(f'ALTER TABLE flow_status ADD COLUMN {k} INTEGER')
    if 'accounts' not in fcols:
        c.execute('ALTER TABLE flow_status ADD COLUMN accounts TEXT')
    c.execute(sampling.TABLE)
    c.execute(preparation.TABLE)
    c.execute(shot_tasks.TABLE)
    fleet.setup(c)
    shot_relay.setup(c)
    usage_ledger.setup(c)
    packager.setup(c)
    storyboard.setup(c)
    import studio_orders
    studio_orders.setup(c)
    decision_qa.setup(c)
    cols = {r[1] for r in c.execute('PRAGMA table_info(jobs)')}
    if 'total_seconds' not in cols:
        c.execute('ALTER TABLE jobs ADD COLUMN total_seconds INTEGER')
    if 'queue_at' not in cols:
        c.execute('ALTER TABLE jobs ADD COLUMN queue_at INTEGER')
    if 'gcs_synced_at' not in cols:
        c.execute('ALTER TABLE jobs ADD COLUMN gcs_synced_at REAL')
    if 'archived' not in cols:
        c.execute('ALTER TABLE jobs ADD COLUMN archived INTEGER NOT NULL DEFAULT 0')
    if 'guest_flow' not in cols:
        c.execute('ALTER TABLE jobs ADD COLUMN guest_flow INTEGER NOT NULL DEFAULT 0')
    if 'strict_flow' not in cols:
        c.execute('ALTER TABLE jobs ADD COLUMN strict_flow INTEGER')  # NULL for historical requests.
    for k in ('visitor', 'parent', 'brief', 'media_sha', 'quality', 'route', 'director_model', 'audio_mode', 'precision', 'aspect', 'renderer', 'engine', 'note', 'frame', 'refs', 'slug'):
        if k not in cols:
            c.execute('ALTER TABLE jobs ADD COLUMN ' + k + ' TEXT')
    c.execute('UPDATE jobs SET archived=0 WHERE archived IS NULL')

    # Core indexes (legacy + v4 partial/composite indexes eliminating COALESCE scans)
    c.execute('CREATE INDEX IF NOT EXISTS jobs_visitor_prec_created ON jobs(visitor,precision,created DESC)')
    c.execute('CREATE INDEX IF NOT EXISTS jobs_visitor_created ON jobs(visitor,created DESC)')
    c.execute('CREATE INDEX IF NOT EXISTS jobs_prec_created ON jobs(precision,created DESC)')
    c.execute('CREATE INDEX IF NOT EXISTS jobs_renderer_state_created ON jobs(renderer,state,created)')
    c.execute('CREATE INDEX IF NOT EXISTS jobs_created_desc ON jobs(created DESC)')
    c.execute('CREATE INDEX IF NOT EXISTS jobs_arch_created ON jobs(archived,created DESC)')
    c.execute('CREATE INDEX IF NOT EXISTS jobs_arch_prec_created ON jobs(archived,precision,created DESC)')
    c.execute("CREATE INDEX IF NOT EXISTS idx_jobs_claim_ready ON jobs(renderer,precision,queue_at,created,id) WHERE state='queued'")
    c.execute("CREATE INDEX IF NOT EXISTS idx_jobs_h3_queued ON jobs(created,id) WHERE state='queued' AND renderer='h3'")
    c.execute("CREATE INDEX IF NOT EXISTS idx_jobs_gcs_unsynced ON jobs(id) WHERE state='done' AND gcs_synced_at IS NULL")
    c.execute("CREATE INDEX IF NOT EXISTS idx_jobs_active_state ON jobs(state,visitor,updated DESC) WHERE state IN ('planning','queued','running')")
    c.execute("CREATE INDEX IF NOT EXISTS idx_jobs_failed_updated ON jobs(archived,updated DESC) WHERE state IN ('failed','cancelled')")
    c.execute("CREATE INDEX IF NOT EXISTS idx_jobs_archived_upd ON jobs(archived,updated DESC,created DESC) WHERE archived=1")
    c.execute("CREATE INDEX IF NOT EXISTS idx_jobs_slug_empty ON jobs(created DESC) WHERE (slug IS NULL OR slug='') AND state IN ('queued','running','done')")
    c.execute("CREATE INDEX IF NOT EXISTS idx_jobs_raw_gcs ON jobs(created DESC) WHERE state='done' AND media_sha IS NULL")
    c.execute('CREATE INDEX IF NOT EXISTS idx_jobs_vis_arch_prec_cr ON jobs(visitor,archived,precision,created DESC)')
    c.execute("CREATE INDEX IF NOT EXISTS idx_jobs_vid_list ON jobs(archived,created DESC) WHERE state NOT IN ('failed','cancelled') AND (precision IS NULL OR precision!='image-bf16')")
    c.execute("CREATE INDEX IF NOT EXISTS idx_jobs_img_list ON jobs(archived,created DESC) WHERE state NOT IN ('failed','cancelled') AND precision='image-bf16'")

    db_runtime.migrate_jobs_media_flags(c)
    _setup_topics_stub(c)
    _setup_jobs_fts(c)
    _setup_job_stats(c)
    c.execute('ANALYZE')
    c.execute("UPDATE jobs SET renderer='flow' WHERE precision='image-bf16' AND renderer IS NULL AND state IN ('planning','queued','running')")
