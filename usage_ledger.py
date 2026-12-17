"""Usage & USD cost ledger, admin credential verification, and future user-account claim hooks."""
import csv
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

CST = timezone(timedelta(hours=8))

# Centralized USD pricing table (update here whenever upstream list prices change).
# Video API: billed per rendered second @720p (includes native audio).
# Image API (Nano Banana 2.1): $1.50/1M input + $30.00/1M image-output tokens (~$0.0336 1K / $0.0504 2K).
# Image API (OpenAI gpt-image-2.6-sunburst): $5/1M text-in, $8/1M image-in, $30/1M image-out.
# Text / Director / Inspire (Vertex Global 2026 rates: input, cached_input, output incl. thinking per 1M):
# 4-neon $3.00/$0.15/$15.00; 4-hydrogen $1.50/$0.075/$7.50; 4-argon $2.00/$0.10/$10.00 (intro through 2026-11-30, $4/$0.20/$20 from 2026-12-01);
# 3.8-flash $0.75/$0.075/$3.75 (promo through 2026-12-31, $1.50/$0.15/$7.50 from 2027-01-01); 3.5-flash $1.50/$0.15/$9.00.
VIDEO_PER_SEC_USD = {
    'gemini-omni-1.2-flash': 0.07,
    'gemini-omni-1.1-flash': 0.07,
    'gemini-omni-flash-preview': 0.07,
}
TEXT_PER_1M_USD = {
    'gemini-4-neon': (3.00, 0.15, 15.00),
    'gemini-4-hydrogen': (1.50, 0.075, 7.50),
    'gemini-4-argon': (2.00, 0.10, 10.00),
    'gemini-3.8-flash': (0.75, 0.075, 3.75),
    'gemini-3-flash-preview': (0.75, 0.075, 3.75),
    'gemini-3.5-flash': (1.50, 0.15, 9.00),
    'gemini-decision-1': (0.10, 0.0, 0.0),
    'gemini-decision-2': (0.10, 0.0, 0.0),
    'gpt-5.4-nano': (0.10, 0.01, 0.40),
    'gpt-4o-mini-tts': (0.60, 0.0, 12.00),
    'gpt-4o-transcribe-diarize': (2.50, 0.0, 10.00),
    'gpt-4o-mini-transcribe': (1.25, 0.0, 5.00),
}
IMAGE_GEMINI_PER_1M_USD = (1.50, 0.15, 30.00)            # input, cached_input, image_out
IMAGE_GEMINI_FALLBACK_USD = 0.0504
IMAGE_OPENAI_PER_1M_USD = (5.00, 1.25, 8.00, 2.00, 30.00)  # text_in, cached_text_in, image_in, cached_image_in, image_out
IMAGE_OPENAI_FALLBACK_USD = 0.04


def day_str(ts=None):
    t = int(time.time() if ts is None else ts)
    return datetime.fromtimestamp(t, tz=CST).strftime('%Y-%m-%d')


def setup(c):
    """Create usage ledger and future user-registration tables, plus link columns on jobs/topics."""
    c.executescript("""
    CREATE TABLE IF NOT EXISTS users(
      id TEXT PRIMARY KEY,
      username TEXT UNIQUE NOT NULL,
      password_hash TEXT NOT NULL,
      role TEXT NOT NULL DEFAULT 'user',
      created INTEGER NOT NULL
    );
    CREATE TABLE IF NOT EXISTS usage_events(
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      ts INTEGER NOT NULL,
      day TEXT NOT NULL,
      visitor TEXT,
      client_ip TEXT,
      user_id TEXT,
      action TEXT NOT NULL,
      job_id TEXT,
      provider TEXT NOT NULL,
      model TEXT NOT NULL,
      key_label TEXT,
      input_tokens INTEGER NOT NULL DEFAULT 0,
      cached_input_tokens INTEGER NOT NULL DEFAULT 0,
      output_tokens INTEGER NOT NULL DEFAULT 0,
      image_input_tokens INTEGER NOT NULL DEFAULT 0,
      image_output_tokens INTEGER NOT NULL DEFAULT 0,
      duration_sec INTEGER NOT NULL DEFAULT 0,
      image_count INTEGER NOT NULL DEFAULT 0,
      flow_credits INTEGER NOT NULL DEFAULT 0,
      cost_usd REAL NOT NULL DEFAULT 0.0,
      saved_usd REAL NOT NULL DEFAULT 0.0,
      elapsed_ms INTEGER NOT NULL DEFAULT 0,
      ttft_ms INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX IF NOT EXISTS usage_job_action_idx ON usage_events(job_id, action) WHERE job_id IS NOT NULL;
    CREATE INDEX IF NOT EXISTS usage_day_idx ON usage_events(day, ts DESC);
    CREATE INDEX IF NOT EXISTS usage_ts_id_idx ON usage_events(ts DESC, id DESC);
    CREATE INDEX IF NOT EXISTS usage_actor_idx ON usage_events(user_id, client_ip, day);
    CREATE INDEX IF NOT EXISTS usage_visitor_idx ON usage_events(visitor);
    CREATE TABLE IF NOT EXISTS usage_daily_rollup(
      day TEXT PRIMARY KEY,
      cost_usd REAL NOT NULL DEFAULT 0.0,
      saved_usd REAL NOT NULL DEFAULT 0.0,
      requests INTEGER NOT NULL DEFAULT 0,
      videos INTEGER NOT NULL DEFAULT 0,
      videos_flow INTEGER NOT NULL DEFAULT 0,
      videos_api INTEGER NOT NULL DEFAULT 0,
      images INTEGER NOT NULL DEFAULT 0,
      images_flow INTEGER NOT NULL DEFAULT 0,
      images_api INTEGER NOT NULL DEFAULT 0,
      inspires INTEGER NOT NULL DEFAULT 0,
      plans INTEGER NOT NULL DEFAULT 0,
      flow_credits INTEGER NOT NULL DEFAULT 0,
      input_tokens INTEGER NOT NULL DEFAULT 0,
      cached_input_tokens INTEGER NOT NULL DEFAULT 0,
      output_tokens INTEGER NOT NULL DEFAULT 0,
      cache_hits INTEGER NOT NULL DEFAULT 0,
      app_cache_hits INTEGER NOT NULL DEFAULT 0,
      elapsed_sum INTEGER NOT NULL DEFAULT 0,
      elapsed_cnt INTEGER NOT NULL DEFAULT 0,
      ttft_sum INTEGER NOT NULL DEFAULT 0,
      ttft_cnt INTEGER NOT NULL DEFAULT 0,
      inspire_elapsed_sum INTEGER NOT NULL DEFAULT 0,
      inspire_elapsed_cnt INTEGER NOT NULL DEFAULT 0,
      inspire_ttft_sum INTEGER NOT NULL DEFAULT 0,
      inspire_ttft_cnt INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS prompt_cache(
      cache_key TEXT PRIMARY KEY,
      action TEXT NOT NULL,
      response_json TEXT NOT NULL,
      est_saved_usd REAL NOT NULL DEFAULT 0.0,
      hits INTEGER NOT NULL DEFAULT 0,
      created INTEGER NOT NULL,
      expires_at INTEGER NOT NULL
    );
    CREATE INDEX IF NOT EXISTS prompt_cache_exp_idx ON prompt_cache(expires_at);
    CREATE INDEX IF NOT EXISTS prompt_cache_created_idx ON prompt_cache(created DESC);
    """)
    ecols = {r[1] for r in c.execute('PRAGMA table_info(usage_events)')}
    if 'cached_input_tokens' not in ecols:
        c.execute('ALTER TABLE usage_events ADD COLUMN cached_input_tokens INTEGER NOT NULL DEFAULT 0')
    if 'saved_usd' not in ecols:
        c.execute('ALTER TABLE usage_events ADD COLUMN saved_usd REAL NOT NULL DEFAULT 0.0')
    if 'elapsed_ms' not in ecols:
        c.execute('ALTER TABLE usage_events ADD COLUMN elapsed_ms INTEGER NOT NULL DEFAULT 0')
    if 'ttft_ms' not in ecols:
        c.execute('ALTER TABLE usage_events ADD COLUMN ttft_ms INTEGER NOT NULL DEFAULT 0')
    jcols = {r[1] for r in c.execute('PRAGMA table_info(jobs)')}
    for k in ('client_ip', 'user_id'):
        if k not in jcols:
            c.execute(f'ALTER TABLE jobs ADD COLUMN {k} TEXT')
    tcols = {r[1] for r in c.execute('PRAGMA table_info(topics)')}
    if 'user_id' not in tcols:
        c.execute('ALTER TABLE topics ADD COLUMN user_id TEXT')
    rebuild_daily_rollup(c)


def rebuild_daily_rollup(c):
    """Idempotently backfill usage_daily_rollup from usage_events if out of sync."""
    ev_cnt = int(c.execute('SELECT COUNT(*) FROM usage_events').fetchone()[0])
    ru_cnt = int(c.execute('SELECT COALESCE(SUM(requests), 0) FROM usage_daily_rollup').fetchone()[0])
    if ev_cnt == ru_cnt:
        return
    c.execute('DELETE FROM usage_daily_rollup')
    if ev_cnt == 0:
        return
    c.execute("""
        INSERT INTO usage_daily_rollup(
          day, cost_usd, saved_usd, requests, videos, videos_flow, videos_api,
          images, images_flow, images_api, inspires, plans, flow_credits,
          input_tokens, cached_input_tokens, output_tokens, cache_hits, app_cache_hits,
          elapsed_sum, elapsed_cnt, ttft_sum, ttft_cnt,
          inspire_elapsed_sum, inspire_elapsed_cnt, inspire_ttft_sum, inspire_ttft_cnt
        )
        SELECT
          day,
          COALESCE(SUM(cost_usd), 0.0),
          COALESCE(SUM(saved_usd), 0.0),
          COUNT(*),
          SUM(CASE WHEN action='render_video' THEN 1 ELSE 0 END),
          SUM(CASE WHEN action='render_video' AND provider='flow' THEN 1 ELSE 0 END),
          SUM(CASE WHEN action='render_video' AND provider!='flow' THEN 1 ELSE 0 END),
          SUM(CASE WHEN action='render_image' THEN 1 ELSE 0 END),
          SUM(CASE WHEN action='render_image' AND provider='flow' THEN 1 ELSE 0 END),
          SUM(CASE WHEN action='render_image' AND provider!='flow' THEN 1 ELSE 0 END),
          SUM(CASE WHEN action='inspire' THEN 1 ELSE 0 END),
          SUM(CASE WHEN action IN ('plan_video','plan_image') THEN 1 ELSE 0 END),
          COALESCE(SUM(flow_credits), 0),
          COALESCE(SUM(input_tokens + image_input_tokens), 0),
          COALESCE(SUM(cached_input_tokens), 0),
          COALESCE(SUM(output_tokens + image_output_tokens), 0),
          SUM(CASE WHEN cached_input_tokens > 0 OR provider='cache' THEN 1 ELSE 0 END),
          SUM(CASE WHEN provider='cache' THEN 1 ELSE 0 END),
          COALESCE(SUM(CASE WHEN elapsed_ms > 0 THEN elapsed_ms ELSE 0 END), 0),
          SUM(CASE WHEN elapsed_ms > 0 THEN 1 ELSE 0 END),
          COALESCE(SUM(CASE WHEN ttft_ms > 0 THEN ttft_ms ELSE 0 END), 0),
          SUM(CASE WHEN ttft_ms > 0 THEN 1 ELSE 0 END),
          COALESCE(SUM(CASE WHEN action='inspire' AND provider!='cache' AND elapsed_ms > 0 THEN elapsed_ms ELSE 0 END), 0),
          SUM(CASE WHEN action='inspire' AND provider!='cache' AND elapsed_ms > 0 THEN 1 ELSE 0 END),
          COALESCE(SUM(CASE WHEN action='inspire' AND provider!='cache' AND ttft_ms > 0 THEN ttft_ms ELSE 0 END), 0),
          SUM(CASE WHEN action='inspire' AND provider!='cache' AND ttft_ms > 0 THEN 1 ELSE 0 END)
        FROM usage_events
        GROUP BY day
    """)


def make_password_hash(password, iterations=200000):
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac('sha256', str(password).encode('utf-8'), salt, iterations)
    return f'pbkdf2_sha256${iterations}${salt.hex()}${dk.hex()}'


def verify_password_hash(password, encoded):
    try:
        scheme, iters_s, salt_hex, hash_hex = str(encoded or '').split('$', 3)
        if scheme != 'pbkdf2_sha256':
            return False
        dk = hashlib.pbkdf2_hmac('sha256', str(password).encode('utf-8'), bytes.fromhex(salt_hex), int(iters_s))
        return hmac.compare_digest(dk.hex(), hash_hex)
    except Exception:
        return False


def verify_admin(keys_dir, username, password):
    """Verify username+password against admin-users.json, or legacy password-only against admin-key."""
    pwd = str(password or '')
    user = str(username or '').strip()
    if not pwd:
        return False
    users_file = Path(keys_dir) / 'admin-users.json'
    if user and users_file.is_file():
        try:
            data = json.loads(users_file.read_text())
            if isinstance(data, dict) and user in data:
                return verify_password_hash(pwd, data[user])
        except Exception:
            pass
    if not user:
        key_file = Path(keys_dir) / 'admin-key'
        if key_file.is_file():
            try:
                return hmac.compare_digest(pwd.encode('utf-8'), key_file.read_text().strip().encode('utf-8'))
            except OSError:
                pass
    return False


def estimate_cost(provider, model, *, input_tokens=0, cached_input_tokens=0, output_tokens=0, image_input_tokens=0, cached_image_input_tokens=0, image_output_tokens=0, duration_sec=0, image_count=0):
    prov = str(provider or '').lower()
    mod = str(model or '').lower()
    if prov == 'flow':
        return 0.0
    if duration_sec > 0 and prov in ('gemini', 'vertex'):
        rate = VIDEO_PER_SEC_USD.get(mod, 0.07)
        return round(duration_sec * rate, 6)
    in_tok = max(0, int(input_tokens or 0))
    cached_in = min(in_tok, max(0, int(cached_input_tokens or 0)))
    uncached_in = in_tok - cached_in
    img_in = max(0, int(image_input_tokens or 0))
    cached_img_in = min(img_in, max(0, int(cached_image_input_tokens or 0)))
    uncached_img_in = img_in - cached_img_in
    out_tok = max(0, int(output_tokens or 0))
    img_out = max(0, int(image_output_tokens or 0))
    if image_count > 0:
        if prov == 'openai':
            if in_tok or img_in or img_out or out_tok:
                ti, cti, ii, cii, io_rate = IMAGE_OPENAI_PER_1M_USD
                bill_out = img_out or out_tok
                return round((uncached_in * ti + cached_in * cti + uncached_img_in * ii + cached_img_in * cii + bill_out * io_rate) / 1_000_000.0, 6)
            return round(IMAGE_OPENAI_FALLBACK_USD * image_count, 6)
        if prov in ('gemini', 'vertex'):
            if out_tok or img_out:
                in_r, c_in_r, out_r = IMAGE_GEMINI_PER_1M_USD
                bill_out = img_out or out_tok
                return round((uncached_in * in_r + cached_in * c_in_r + bill_out * out_r) / 1_000_000.0, 6)
            return round(IMAGE_GEMINI_FALLBACK_USD * image_count, 6)
    in_r, c_in_r, out_r = TEXT_PER_1M_USD.get(mod, (0.75, 0.075, 3.75))
    return round((uncached_in * in_r + cached_in * c_in_r + out_tok * out_r) / 1_000_000.0, 6)


def estimate_saved(provider, model, *, input_tokens=0, cached_input_tokens=0, image_input_tokens=0, cached_image_input_tokens=0, image_count=0):
    prov = str(provider or '').lower()
    mod = str(model or '').lower()
    if prov in ('flow', 'cache'):
        return 0.0
    c_in = min(max(0, int(input_tokens or 0)), max(0, int(cached_input_tokens or 0)))
    c_img = min(max(0, int(image_input_tokens or 0)), max(0, int(cached_image_input_tokens or 0)))
    if not c_in and not c_img:
        return 0.0
    if image_count > 0:
        if prov == 'openai':
            ti, cti, ii, cii, _ = IMAGE_OPENAI_PER_1M_USD
            return round((c_in * (ti - cti) + c_img * (ii - cii)) / 1_000_000.0, 6)
        if prov in ('gemini', 'vertex'):
            in_r, c_in_r, _ = IMAGE_GEMINI_PER_1M_USD
            return round((c_in * (in_r - c_in_r)) / 1_000_000.0, 6)
    in_r, c_in_r, _ = TEXT_PER_1M_USD.get(mod, (0.75, 0.075, 3.75))
    return round((c_in * (in_r - c_in_r)) / 1_000_000.0, 6)


def cache_peek(c, cache_key, now_ts=None):
    """Read-only lookup: return (parsed_response, est_saved_usd) if an unexpired prompt_cache entry exists."""
    if not cache_key:
        return None
    t = int(time.time() if now_ts is None else now_ts)
    row = c.execute(
        'SELECT response_json, est_saved_usd FROM prompt_cache WHERE cache_key=? AND expires_at>?',
        (cache_key, t),
    ).fetchone()
    if not row:
        return None
    try:
        obj = json.loads(row['response_json'])
    except ValueError:
        return None
    return obj, float(row['est_saved_usd'] or 0.0)


def cache_hit(c, cache_key):
    if cache_key:
        c.execute('UPDATE prompt_cache SET hits=hits+1 WHERE cache_key=?', (cache_key,))


def cache_get(c, cache_key, now_ts=None):
    """Return (parsed_response, est_saved_usd) if an unexpired prompt_cache entry exists."""
    hit = cache_peek(c, cache_key, now_ts=now_ts)
    if hit is None:
        return None
    cache_hit(c, cache_key)
    return hit


def cache_put(c, cache_key, action, obj, est_saved_usd=0.0, ttl=1200, now_ts=None):
    """Store a short-TTL prompt response in SQLite and prune expired / excess rows."""
    if not cache_key or obj is None:
        return
    t = int(time.time() if now_ts is None else now_ts)
    payload = json.dumps(obj, ensure_ascii=False, separators=(',', ':'))
    c.execute(
        """INSERT INTO prompt_cache(cache_key, action, response_json, est_saved_usd, hits, created, expires_at)
           VALUES(?,?,?,?,0,?,?)
           ON CONFLICT(cache_key) DO UPDATE SET
             response_json=excluded.response_json,
             est_saved_usd=excluded.est_saved_usd,
             created=excluded.created,
             expires_at=excluded.expires_at""",
        (cache_key, str(action or 'other')[:40], payload, round(float(est_saved_usd or 0.0), 6), t, t + max(60, int(ttl))),
    )
    c.execute('DELETE FROM prompt_cache WHERE expires_at<=?', (t,))
    c.execute('DELETE FROM prompt_cache WHERE cache_key NOT IN (SELECT cache_key FROM prompt_cache ORDER BY created DESC LIMIT 400)')


def record(c, *, action, provider, model, key_label='', visitor=None, client_ip=None, user_id=None, job_id=None,
           input_tokens=0, cached_input_tokens=0, output_tokens=0, image_input_tokens=0, cached_image_input_tokens=0, image_output_tokens=0,
           duration_sec=0, image_count=0, flow_credits=0, cost_usd=None, saved_usd=None, elapsed_ms=0, ttft_ms=0, ts=None):
    t = int(time.time() if ts is None else ts)
    if cost_usd is None:
        cost_usd = 0.0 if str(provider or '').lower() == 'cache' else estimate_cost(
            provider, model,
            input_tokens=int(input_tokens or 0),
            cached_input_tokens=int(cached_input_tokens or 0),
            output_tokens=int(output_tokens or 0),
            image_input_tokens=int(image_input_tokens or 0),
            cached_image_input_tokens=int(cached_image_input_tokens or 0),
            image_output_tokens=int(image_output_tokens or 0),
            duration_sec=int(duration_sec or 0),
            image_count=int(image_count or 0),
        )
    if saved_usd is None:
        saved_usd = estimate_saved(
            provider, model,
            input_tokens=int(input_tokens or 0),
            cached_input_tokens=int(cached_input_tokens or 0),
            image_input_tokens=int(image_input_tokens or 0),
            cached_image_input_tokens=int(cached_image_input_tokens or 0),
            image_count=int(image_count or 0),
        )
    ip = str(client_ip or '').strip()[:80] or None
    vis = str(visitor or '').strip()[:80] or None
    uid = str(user_id or '').strip()[:80] or None
    cached_total = max(0, int(cached_input_tokens or 0)) + max(0, int(cached_image_input_tokens or 0))
    el_ms = max(0, int(elapsed_ms or 0))
    tf_ms = max(0, int(ttft_ms or 0))
    d_day = day_str(t)
    act_s = str(action or 'other')[:40]
    prov_s = str(provider or 'unknown')[:32]
    in_tok_i = int(input_tokens or 0)
    img_in_i = int(image_input_tokens or 0)
    out_tok_i = int(output_tokens or 0)
    img_out_i = int(image_output_tokens or 0)
    fc_i = int(flow_credits or 0)
    cost_f = round(float(cost_usd or 0.0), 6)
    saved_f = round(float(saved_usd or 0.0), 6)
    c.execute(
        """INSERT INTO usage_events(
             ts, day, visitor, client_ip, user_id, action, job_id, provider, model, key_label,
             input_tokens, cached_input_tokens, output_tokens, image_input_tokens, image_output_tokens,
             duration_sec, image_count, flow_credits, cost_usd, saved_usd, elapsed_ms, ttft_ms
           ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            t, d_day, vis, ip, uid, act_s,
            str(job_id or '')[:80] or None,
            prov_s, str(model or 'unknown')[:80], str(key_label or '')[:48] or None,
            in_tok_i, cached_total, out_tok_i,
            img_in_i, img_out_i,
            int(duration_sec or 0), int(image_count or 0), fc_i,
            cost_f, saved_f, el_ms, tf_ms,
        ),
    )
    is_vid = 1 if act_s == 'render_video' else 0
    is_img = 1 if act_s == 'render_image' else 0
    is_flow = 1 if prov_s == 'flow' else 0
    is_insp = 1 if act_s == 'inspire' else 0
    is_plan = 1 if act_s in ('plan_video', 'plan_image') else 0
    is_chit = 1 if (cached_total > 0 or prov_s == 'cache') else 0
    is_achit = 1 if prov_s == 'cache' else 0
    insp_nc = 1 if (is_insp and prov_s != 'cache') else 0
    c.execute(
        """INSERT INTO usage_daily_rollup(
             day, cost_usd, saved_usd, requests, videos, videos_flow, videos_api,
             images, images_flow, images_api, inspires, plans, flow_credits,
             input_tokens, cached_input_tokens, output_tokens, cache_hits, app_cache_hits,
             elapsed_sum, elapsed_cnt, ttft_sum, ttft_cnt,
             inspire_elapsed_sum, inspire_elapsed_cnt, inspire_ttft_sum, inspire_ttft_cnt
           ) VALUES(?,?,?,1,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(day) DO UPDATE SET
             cost_usd=cost_usd+excluded.cost_usd,
             saved_usd=saved_usd+excluded.saved_usd,
             requests=requests+1,
             videos=videos+excluded.videos,
             videos_flow=videos_flow+excluded.videos_flow,
             videos_api=videos_api+excluded.videos_api,
             images=images+excluded.images,
             images_flow=images_flow+excluded.images_flow,
             images_api=images_api+excluded.images_api,
             inspires=inspires+excluded.inspires,
             plans=plans+excluded.plans,
             flow_credits=flow_credits+excluded.flow_credits,
             input_tokens=input_tokens+excluded.input_tokens,
             cached_input_tokens=cached_input_tokens+excluded.cached_input_tokens,
             output_tokens=output_tokens+excluded.output_tokens,
             cache_hits=cache_hits+excluded.cache_hits,
             app_cache_hits=app_cache_hits+excluded.app_cache_hits,
             elapsed_sum=elapsed_sum+excluded.elapsed_sum,
             elapsed_cnt=elapsed_cnt+excluded.elapsed_cnt,
             ttft_sum=ttft_sum+excluded.ttft_sum,
             ttft_cnt=ttft_cnt+excluded.ttft_cnt,
             inspire_elapsed_sum=inspire_elapsed_sum+excluded.inspire_elapsed_sum,
             inspire_elapsed_cnt=inspire_elapsed_cnt+excluded.inspire_elapsed_cnt,
             inspire_ttft_sum=inspire_ttft_sum+excluded.inspire_ttft_sum,
             inspire_ttft_cnt=inspire_ttft_cnt+excluded.inspire_ttft_cnt""",
        (
            d_day, cost_f, saved_f,
            is_vid, is_vid * is_flow, is_vid * (1 - is_flow),
            is_img, is_img * is_flow, is_img * (1 - is_flow),
            is_insp, is_plan, fc_i,
            in_tok_i + img_in_i, cached_total, out_tok_i + img_out_i,
            is_chit, is_achit,
            el_ms if el_ms > 0 else 0, 1 if el_ms > 0 else 0,
            tf_ms if tf_ms > 0 else 0, 1 if tf_ms > 0 else 0,
            el_ms if (insp_nc and el_ms > 0) else 0, 1 if (insp_nc and el_ms > 0) else 0,
            tf_ms if (insp_nc and tf_ms > 0) else 0, 1 if (insp_nc and tf_ms > 0) else 0,
        ),
    )
    return cost_f


def claim_visitor(c, visitor, user_id):
    """Phase-2 hook: bind a guest browser's historical jobs, topics, and billing events to a registered user."""
    if not visitor or not user_id:
        return 0
    n = 0
    for tbl in ('jobs', 'topics', 'usage_events'):
        n += c.execute(f'UPDATE {tbl} SET user_id=? WHERE visitor=? AND user_id IS NULL', (user_id, visitor)).rowcount
    return n


def _range_where(days=7, day=None):
    today = day_str()
    if day and re.fullmatch(r'\d{4}-\d{2}-\d{2}', day):
        return 'e.day = ?', [day], {'mode': 'day', 'day': day, 'today': today}
    if days and int(days) > 0:
        d = min(365, max(1, int(days)))
        start_day = day_str(int(time.time()) - (d - 1) * 86400)
        return 'e.day >= ?', [start_day], {'mode': 'days', 'days': d, 'start_day': start_day, 'today': today}
    return '1=1', [], {'mode': 'all', 'today': today}


def _agg_row(r):
    if not r:
        return {'cost_usd': 0.0, 'saved_usd': 0.0, 'requests': 0, 'videos': 0, 'videos_flow': 0, 'videos_api': 0,
                'images': 0, 'images_flow': 0, 'images_api': 0, 'inspires': 0, 'plans': 0,
                'flow_credits': 0, 'input_tokens': 0, 'cached_input_tokens': 0, 'output_tokens': 0,
                'cache_hits': 0, 'app_cache_hits': 0, 'unique_actors': 0,
                'avg_elapsed_ms': 0, 'avg_ttft_ms': 0, 'avg_inspire_ms': 0, 'avg_inspire_ttft_ms': 0}
    return {
        'cost_usd': round(float(r['cost_usd'] or 0.0), 4),
        'saved_usd': round(float(r['saved_usd'] or 0.0), 4),
        'requests': int(r['requests'] or 0),
        'videos': int(r['videos'] or 0),
        'videos_flow': int(r['videos_flow'] or 0),
        'videos_api': int(r['videos_api'] or 0),
        'images': int(r['images'] or 0),
        'images_flow': int(r['images_flow'] or 0),
        'images_api': int(r['images_api'] or 0),
        'inspires': int(r['inspires'] or 0),
        'plans': int(r['plans'] or 0),
        'flow_credits': int(r['flow_credits'] or 0),
        'input_tokens': int(r['input_tokens'] or 0),
        'cached_input_tokens': int(r['cached_input_tokens'] or 0),
        'output_tokens': int(r['output_tokens'] or 0),
        'cache_hits': int(r['cache_hits'] or 0),
        'app_cache_hits': int(r['app_cache_hits'] or 0),
        'unique_actors': int(r['unique_actors'] or 0),
        'avg_elapsed_ms': int(round(float(r['avg_elapsed_ms'] or 0))),
        'avg_ttft_ms': int(round(float(r['avg_ttft_ms'] or 0))),
        'avg_inspire_ms': int(round(float(r['avg_inspire_ms'] or 0))),
        'avg_inspire_ttft_ms': int(round(float(r['avg_inspire_ttft_ms'] or 0))),
    }


_AGG_SQL = """
    COALESCE(SUM(e.cost_usd), 0.0) AS cost_usd,
    COALESCE(SUM(e.saved_usd), 0.0) AS saved_usd,
    COUNT(*) AS requests,
    SUM(CASE WHEN e.action='render_video' THEN 1 ELSE 0 END) AS videos,
    SUM(CASE WHEN e.action='render_video' AND e.provider='flow' THEN 1 ELSE 0 END) AS videos_flow,
    SUM(CASE WHEN e.action='render_video' AND e.provider!='flow' THEN 1 ELSE 0 END) AS videos_api,
    SUM(CASE WHEN e.action='render_image' THEN 1 ELSE 0 END) AS images,
    SUM(CASE WHEN e.action='render_image' AND e.provider='flow' THEN 1 ELSE 0 END) AS images_flow,
    SUM(CASE WHEN e.action='render_image' AND e.provider!='flow' THEN 1 ELSE 0 END) AS images_api,
    SUM(CASE WHEN e.action='inspire' THEN 1 ELSE 0 END) AS inspires,
    SUM(CASE WHEN e.action IN ('plan_video','plan_image') THEN 1 ELSE 0 END) AS plans,
    COALESCE(SUM(e.flow_credits), 0) AS flow_credits,
    COALESCE(SUM(e.input_tokens + e.image_input_tokens), 0) AS input_tokens,
    COALESCE(SUM(e.cached_input_tokens), 0) AS cached_input_tokens,
    COALESCE(SUM(e.output_tokens + e.image_output_tokens), 0) AS output_tokens,
    SUM(CASE WHEN e.cached_input_tokens > 0 OR e.provider='cache' THEN 1 ELSE 0 END) AS cache_hits,
    SUM(CASE WHEN e.provider='cache' THEN 1 ELSE 0 END) AS app_cache_hits,
    COUNT(DISTINCT COALESCE(u.username, NULLIF(e.client_ip, ''), NULLIF(e.visitor, ''), 'unknown')) AS unique_actors,
    AVG(CASE WHEN e.elapsed_ms > 0 THEN e.elapsed_ms END) AS avg_elapsed_ms,
    AVG(CASE WHEN e.ttft_ms > 0 THEN e.ttft_ms END) AS avg_ttft_ms,
    AVG(CASE WHEN e.action='inspire' AND e.provider!='cache' AND e.elapsed_ms > 0 THEN e.elapsed_ms END) AS avg_inspire_ms,
    AVG(CASE WHEN e.action='inspire' AND e.provider!='cache' AND e.ttft_ms > 0 THEN e.ttft_ms END) AS avg_inspire_ttft_ms
"""


_ROLLUP_AGG_SQL = """
    COALESCE(SUM(cost_usd), 0.0) AS cost_usd,
    COALESCE(SUM(saved_usd), 0.0) AS saved_usd,
    COALESCE(SUM(requests), 0) AS requests,
    COALESCE(SUM(videos), 0) AS videos,
    COALESCE(SUM(videos_flow), 0) AS videos_flow,
    COALESCE(SUM(videos_api), 0) AS videos_api,
    COALESCE(SUM(images), 0) AS images,
    COALESCE(SUM(images_flow), 0) AS images_flow,
    COALESCE(SUM(images_api), 0) AS images_api,
    COALESCE(SUM(inspires), 0) AS inspires,
    COALESCE(SUM(plans), 0) AS plans,
    COALESCE(SUM(flow_credits), 0) AS flow_credits,
    COALESCE(SUM(input_tokens), 0) AS input_tokens,
    COALESCE(SUM(cached_input_tokens), 0) AS cached_input_tokens,
    COALESCE(SUM(output_tokens), 0) AS output_tokens,
    COALESCE(SUM(cache_hits), 0) AS cache_hits,
    COALESCE(SUM(app_cache_hits), 0) AS app_cache_hits,
    0 AS unique_actors,
    CASE WHEN COALESCE(SUM(elapsed_cnt), 0) > 0 THEN CAST(SUM(elapsed_sum) AS REAL) / SUM(elapsed_cnt) ELSE 0 END AS avg_elapsed_ms,
    CASE WHEN COALESCE(SUM(ttft_cnt), 0) > 0 THEN CAST(SUM(ttft_sum) AS REAL) / SUM(ttft_cnt) ELSE 0 END AS avg_ttft_ms,
    CASE WHEN COALESCE(SUM(inspire_elapsed_cnt), 0) > 0 THEN CAST(SUM(inspire_elapsed_sum) AS REAL) / SUM(inspire_elapsed_cnt) ELSE 0 END AS avg_inspire_ms,
    CASE WHEN COALESCE(SUM(inspire_ttft_cnt), 0) > 0 THEN CAST(SUM(inspire_ttft_sum) AS REAL) / SUM(inspire_ttft_cnt) ELSE 0 END AS avg_inspire_ttft_ms
"""


def _rollup_in_sync(c):
    try:
        ev_n = int(c.execute('SELECT COUNT(*) FROM usage_events').fetchone()[0])
        ru_n = int(c.execute('SELECT COALESCE(SUM(requests), 0) FROM usage_daily_rollup').fetchone()[0])
        return ev_n == ru_n
    except Exception:
        return False


def summary(c, days=7, day=None, actor=None):
    where, params, meta = _range_where(days=days, day=day)
    today = meta['today']
    chart_days = max(7, min(30, int(days or 14)))
    chart_start = day_str(int(time.time()) - (chart_days - 1) * 86400)
    use_rollup = _rollup_in_sync(c)

    if use_rollup:
        r_where = where.replace('e.day', 'day')
        tot_range = _agg_row(c.execute(f'SELECT {_ROLLUP_AGG_SQL} FROM usage_daily_rollup WHERE {r_where}', params).fetchone())
        tot_today = _agg_row(c.execute(f'SELECT {_ROLLUP_AGG_SQL} FROM usage_daily_rollup WHERE day=?', (today,)).fetchone())
        tot_all = _agg_row(c.execute(f'SELECT {_ROLLUP_AGG_SQL} FROM usage_daily_rollup').fetchone())
        daily_rows = c.execute(
            f'SELECT day, {_ROLLUP_AGG_SQL} FROM usage_daily_rollup WHERE day >= ? GROUP BY day ORDER BY day ASC',
            (chart_start,),
        ).fetchall()
    else:
        tot_range = _agg_row(c.execute(
            f'SELECT {_AGG_SQL} FROM usage_events e LEFT JOIN users u ON u.id=e.user_id WHERE {where}', params
        ).fetchone())
        tot_today = _agg_row(c.execute(
            f'SELECT {_AGG_SQL} FROM usage_events e LEFT JOIN users u ON u.id=e.user_id WHERE e.day=?', (today,)
        ).fetchone())
        tot_all = _agg_row(c.execute(
            f'SELECT {_AGG_SQL} FROM usage_events e LEFT JOIN users u ON u.id=e.user_id'
        ).fetchone())
        daily_rows = c.execute(
            f"""SELECT e.day, {_AGG_SQL}
                FROM usage_events e LEFT JOIN users u ON u.id=e.user_id
                WHERE e.day >= ?
                GROUP BY e.day ORDER BY e.day ASC""",
            (chart_start,),
        ).fetchall()

    daily_map = {r['day']: {'day': r['day'], **_agg_row(r)} for r in daily_rows}
    daily = []
    now_t = int(time.time())
    for off in range(chart_days - 1, -1, -1):
        d_s = day_str(now_t - off * 86400)
        daily.append(daily_map.get(d_s, {'day': d_s, **_agg_row(None)}))

    by_actor = []
    for r in c.execute(
        f"""SELECT
              COALESCE(u.username, NULLIF(e.client_ip, ''), '未知来源') AS actor,
              CASE WHEN u.username IS NOT NULL THEN 'user' ELSE 'ip' END AS actor_type,
              MAX(e.ts) AS last_seen,
              {_AGG_SQL}
            FROM usage_events e LEFT JOIN users u ON u.id=e.user_id
            WHERE {where}
            GROUP BY actor, actor_type
            ORDER BY cost_usd DESC, requests DESC
            LIMIT 200""",
        params,
    ).fetchall():
        by_actor.append({
            'actor': r['actor'],
            'actor_type': r['actor_type'],
            'last_seen': int(r['last_seen'] or 0),
            **_agg_row(r),
        })
    if use_rollup:
        tot_range['unique_actors'] = len(by_actor)
        tot_today['unique_actors'] = int(c.execute(
            "SELECT COUNT(DISTINCT COALESCE(u.username, NULLIF(e.client_ip, ''), NULLIF(e.visitor, ''), 'unknown')) "
            "FROM usage_events e LEFT JOIN users u ON u.id=e.user_id WHERE e.day=?",
            (today,),
        ).fetchone()[0] or 0)
        tot_all['unique_actors'] = max(tot_range['unique_actors'], tot_today['unique_actors'])

    # Per-key / provider breakdown for selected range + today's RPD counter (critical for Tier-1 40 RPD monitoring).
    by_key = []
    for r in c.execute(
        f"""SELECT
              e.provider,
              COALESCE(NULLIF(e.key_label, ''), 'default') AS key_label,
              SUM(CASE WHEN e.day=? AND e.action='render_video' THEN 1 ELSE 0 END) AS today_videos,
              SUM(CASE WHEN e.day=? AND e.action='render_image' THEN 1 ELSE 0 END) AS today_images,
              COALESCE(SUM(CASE WHEN e.day=? THEN e.cost_usd ELSE 0 END), 0.0) AS today_cost_usd,
              {_AGG_SQL}
            FROM usage_events e LEFT JOIN users u ON u.id=e.user_id
            WHERE {where}
            GROUP BY e.provider, key_label
            ORDER BY cost_usd DESC, requests DESC""",
        [today, today, today, *params],
    ).fetchall():
        by_key.append({
            'provider': r['provider'],
            'key_label': r['key_label'],
            'today_videos': int(r['today_videos'] or 0),
            'today_images': int(r['today_images'] or 0),
            'today_cost_usd': round(float(r['today_cost_usd'] or 0.0), 4),
            **_agg_row(r),
        })

    ev_where = where
    ev_params = list(params)
    if actor:
        ev_where += " AND COALESCE(u.username, NULLIF(e.client_ip, ''), '未知来源') = ?"
        ev_params.append(actor)
    events = []
    for r in c.execute(
        f"""SELECT
              e.id, e.ts, e.day, e.action, e.job_id, e.provider, e.model, e.key_label,
              e.input_tokens, e.cached_input_tokens, e.output_tokens, e.image_input_tokens, e.image_output_tokens,
              e.duration_sec, e.image_count, e.flow_credits, e.cost_usd, e.saved_usd, e.elapsed_ms, e.ttft_ms,
              COALESCE(u.username, NULLIF(e.client_ip, ''), '未知来源') AS actor,
              CASE WHEN u.username IS NOT NULL THEN 'user' ELSE 'ip' END AS actor_type
            FROM usage_events e LEFT JOIN users u ON u.id=e.user_id
            WHERE {ev_where}
            ORDER BY e.ts DESC, e.id DESC
            LIMIT 150""",
        ev_params,
    ).fetchall():
        events.append({
            'id': r['id'],
            'ts': r['ts'],
            'day': r['day'],
            'actor': r['actor'],
            'actor_type': r['actor_type'],
            'action': r['action'],
            'job_id': r['job_id'] or '',
            'provider': r['provider'],
            'model': r['model'],
            'key_label': r['key_label'] or '',
            'input_tokens': int(r['input_tokens'] or 0) + int(r['image_input_tokens'] or 0),
            'cached_input_tokens': int(r['cached_input_tokens'] or 0),
            'output_tokens': int(r['output_tokens'] or 0) + int(r['image_output_tokens'] or 0),
            'duration_sec': int(r['duration_sec'] or 0),
            'image_count': int(r['image_count'] or 0),
            'flow_credits': int(r['flow_credits'] or 0),
            'cost_usd': round(float(r['cost_usd'] or 0.0), 6),
            'saved_usd': round(float(r['saved_usd'] or 0.0), 6),
            'elapsed_ms': int(r['elapsed_ms'] or 0),
            'ttft_ms': int(r['ttft_ms'] or 0),
        })

    return {
        'meta': meta,
        'totals': {'today': tot_today, 'range': tot_range, 'all_time': tot_all},
        'daily': daily,
        'by_actor': by_actor,
        'by_key': by_key,
        'events': events,
        'pricing': pricing_guide(),
    }


def export_csv(c, days=7, day=None, actor=None):
    where, params, _ = _range_where(days=days, day=day)
    if actor:
        where += " AND COALESCE(u.username, NULLIF(e.client_ip, ''), '未知来源') = ?"
        params = [*params, actor]
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(['时间(UTC+8)', '日期', '主体(IP/用户名)', '身份类型', '操作类型', '渠道', '模型', 'Key槽位', '输入Token', '缓存命中Token', '输出Token', '视频秒数', '图片数', 'Flow积分', '首字耗时(ms)', '总耗时(ms)', '核算费用(USD)', '缓存节省(USD)', '任务ID'])
    for r in c.execute(
        f"""SELECT
              e.ts, e.day, e.action, e.job_id, e.provider, e.model, e.key_label,
              e.input_tokens, e.cached_input_tokens, e.output_tokens, e.image_input_tokens, e.image_output_tokens,
              e.duration_sec, e.image_count, e.flow_credits, e.cost_usd, e.saved_usd, e.elapsed_ms, e.ttft_ms,
              COALESCE(u.username, NULLIF(e.client_ip, ''), '未知来源') AS actor,
              CASE WHEN u.username IS NOT NULL THEN '用户' ELSE '访客IP' END AS actor_type
            FROM usage_events e LEFT JOIN users u ON u.id=e.user_id
            WHERE {where}
            ORDER BY e.ts DESC, e.id DESC
            LIMIT 10000""",
        params,
    ).fetchall():
        ts_fmt = datetime.fromtimestamp(int(r['ts']), tz=CST).strftime('%Y-%m-%d %H:%M:%S')
        w.writerow([
            ts_fmt, r['day'], r['actor'], r['actor_type'], r['action'], r['provider'], r['model'],
            r['key_label'] or '',
            int(r['input_tokens'] or 0) + int(r['image_input_tokens'] or 0),
            int(r['cached_input_tokens'] or 0),
            int(r['output_tokens'] or 0) + int(r['image_output_tokens'] or 0),
            int(r['duration_sec'] or 0), int(r['image_count'] or 0), int(r['flow_credits'] or 0),
            int(r['ttft_ms'] or 0), int(r['elapsed_ms'] or 0),
            f"{float(r['cost_usd'] or 0.0):.6f}", f"{float(r['saved_usd'] or 0.0):.6f}", r['job_id'] or '',
        ])
    return ('\ufeff' + buf.getvalue()).encode('utf-8')


def summary_readonly(db_path, days=7, day=None, actor=None):
    """Run usage analytics on a read-only WAL connection so admin queries never block writers."""
    import db_runtime
    with db_runtime.ro_db(db_path, snapshot=True) as c:
        return summary(c, days=days, day=day, actor=actor)


def export_csv_readonly(db_path, days=7, day=None, actor=None):
    """Export usage CSV on a read-only WAL connection so large exports never block writers."""
    import db_runtime
    with db_runtime.ro_db(db_path, snapshot=True) as c:
        return export_csv(c, days=days, day=day, actor=actor)


def pricing_guide():
    return [
        {'label': 'Vertex 创意发散（Gemini 4 Neon · HIGH）', 'rate': '$3.00/1M 入（缓存 $0.15）+ $15.00/1M 出（含思考）'},
        {'label': 'Vertex 分镜与图片提示词（Gemini 4 Hydrogen · MEDIUM）', 'rate': '$1.50/1M 入（缓存 $0.075）+ $7.50/1M 出（含思考）'},
        {'label': 'Vertex 兜底文本（Gemini 3.8 Flash）', 'rate': '$0.75/1M 入（缓存 $0.075）+ $3.75/1M 出'},
        {'label': 'Vertex / Gemini 视频 API（Omni 1.2 Flash 720p）', 'rate': '$0.07 / 秒（10s≈$0.70，15s≈$1.05；溢出优先 Vertex）'},
        {'label': 'OpenAI 生图 API（GPT Image 2.6 Sunburst）', 'rate': '$5/1M 文入（缓存 $1.25）+ $8/1M 图入（缓存 $2.00）+ $30/1M 图出（生图优先）'},
        {'label': 'Vertex / Gemini 生图回退（Nano Banana 2.1）', 'rate': '$1.50/1M 入（缓存 $0.15）+ $30/1M 图出（约 $0.0336～$0.0504 / 张；依次 Vertex -> Gemini）'},
        {'label': 'Google Flow 账号池', 'rate': '$0.00 API 账单（消耗账号积分：10s 30 分 / 15s 60 分）'},
    ]
