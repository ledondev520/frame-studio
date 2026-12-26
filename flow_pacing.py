"""Gentle per-slot pacing, WAF cooldown, and cooldown-overflow helpers for Google Flow."""
import json
import os
import random
import re
import threading
import time

DEFAULT_MAX_PER_HOUR = 8
DEFAULT_MIN_GAP_SEC = 180
DEFAULT_JITTER_SEC = 45
DEFAULT_WAF_COOLDOWN_SEC = 2400
DEFAULT_WAF_COOLDOWN_MAX_SEC = 3600
WAF_STREAK_RESET_SEC = 7200
HOUR_WINDOW_SEC = 3600


def _env_int(name, default):
    raw = os.environ.get(name, '').strip()
    if not raw:
        return default
    try:
        return max(0, int(raw))
    except ValueError:
        return default


def is_waf_refusal(code, envelope, detail):
    """True when gflow reports a Google Flow anti-bot / UNUSUAL_ACTIVITY submit refusal."""
    env = envelope if isinstance(envelope, dict) else {}
    txt = f'{detail or ""} {env.get("detail") or ""} {env.get("title") or ""} {env.get("class") or ""}'
    up = txt.upper()
    if 'UNUSUAL_ACTIVITY' in up or env.get('class') == 'WafRejectionError':
        return True
    return code == 10 and 'FLOW REFUSED' in up


def is_precharge_ui_fail(code, charged, detail):
    """True when gflow confirms charged='no' before submit due to Flow UI/migrated-host/credit blocker (safe API failover)."""
    if charged != 'no' or code in (3, 4, 8, 12, 14, 45):
        return False
    if code in (23, 27, 37):
        return True
    lo = str(detail or '').lower()
    return 'migrated host' in lo or 'cdk-overlay-backdrop' in lo or 'insufficient-credits' in lo


class FlowPacer:
    """Thread-safe rolling hourly budget, minimum inter-call gap, and WAF cooldown per Flow account slot."""

    def __init__(self, *, max_per_hour=None, min_gap_sec=None, jitter_sec=None,
                 waf_cooldown_sec=None, waf_cooldown_max_sec=None, now_fn=time.time, jitter_fn=None):
        self.max_per_hour = _env_int('H3_FLOW_MAX_PER_HOUR', DEFAULT_MAX_PER_HOUR) if max_per_hour is None else max(0, int(max_per_hour))
        self.min_gap_sec = _env_int('H3_FLOW_MIN_GAP_SEC', DEFAULT_MIN_GAP_SEC) if min_gap_sec is None else max(0, int(min_gap_sec))
        if jitter_sec is not None:
            self.jitter_sec = max(0, int(jitter_sec))
        elif min_gap_sec is None and now_fn is time.time:
            self.jitter_sec = _env_int('H3_FLOW_JITTER_SEC', DEFAULT_JITTER_SEC)
        else:
            self.jitter_sec = 0
        self.waf_cooldown_sec = _env_int('H3_FLOW_WAF_COOLDOWN_SEC', DEFAULT_WAF_COOLDOWN_SEC) if waf_cooldown_sec is None else max(0, int(waf_cooldown_sec))
        self.waf_cooldown_max_sec = _env_int('H3_FLOW_WAF_COOLDOWN_MAX_SEC', DEFAULT_WAF_COOLDOWN_MAX_SEC) if waf_cooldown_max_sec is None else max(0, int(waf_cooldown_max_sec))
        self._now = now_fn
        self._jitter_fn = jitter_fn or (lambda cap: random.uniform(0.0, float(cap)) if cap > 0 else 0.0)
        self._lock = threading.Lock()
        self._slots = {}

    def _draw_jitter(self):
        if self.jitter_sec <= 0:
            return 0.0
        return round(min(float(self.jitter_sec), max(0.0, float(self._jitter_fn(self.jitter_sec)))), 2)

    def _entry(self, name):
        key = str(name or 'default')
        ent = self._slots.get(key)
        if ent is None:
            ent = {'calls': [], 'last_done': 0.0, 'gap_jitter': 0.0, 'waf_until': 0.0, 'waf_streak': 0, 'last_waf': 0.0}
            self._slots[key] = ent
        return ent

    def _prune(self, ent, now):
        cutoff = now - HOUR_WINDOW_SEC
        if ent['calls'] and ent['calls'][0] <= cutoff:
            ent['calls'] = [t for t in ent['calls'] if t > cutoff]

    def reset(self):
        with self._lock:
            self._slots.clear()

    def seed_from_db(self, ro_db_fn, default_profile, *, infer_refusal=True):
        """Restore usage. Only legacy workers infer cooldown from free-text job history."""
        now = float(self._now())
        try:
            with ro_db_fn() as c:
                rows = c.execute(
                    "SELECT ts, COALESCE(NULLIF(key_label,''), ?) AS lbl FROM usage_events "
                    "WHERE provider='flow' AND ts >= ? ORDER BY ts ASC",
                    (default_profile, int(now - HOUR_WINDOW_SEC)),
                ).fetchall()
                waf_row = c.execute(
                    "SELECT MAX(updated) AS ts FROM jobs "
                    "WHERE state='failed' AND message LIKE '%UNUSUAL_ACTIVITY%' AND updated >= ?",
                    (int(now - max(self.waf_cooldown_sec, 1)),),
                ).fetchone() if infer_refusal else None
        except Exception:
            return
        with self._lock:
            latest_ok_by_slot = {}
            for r in rows:
                ts = float(r[0])
                lbl = str(r[1] or default_profile)
                ent = self._entry(lbl)
                ent['calls'].append(ts)
                if ts > ent['last_done']:
                    ent['last_done'] = ts
                latest_ok_by_slot[lbl] = max(latest_ok_by_slot.get(lbl, 0.0), ts)
            for ent in self._slots.values():
                self._prune(ent, now)
                if ent['last_done'] > 0 and ent['gap_jitter'] == 0.0:
                    ent['gap_jitter'] = self._draw_jitter()
            waf_ts = float(waf_row[0]) if (waf_row and waf_row[0]) else 0.0
            if waf_ts > 0 and self.waf_cooldown_sec > 0:
                latest_ok = latest_ok_by_slot.get(str(default_profile), 0.0)
                if waf_ts > latest_ok and (waf_ts + self.waf_cooldown_sec) > now:
                    ent = self._entry(default_profile)
                    ent['last_waf'] = waf_ts
                    ent['waf_streak'] = max(1, ent['waf_streak'])
                    ent['waf_until'] = max(ent['waf_until'], waf_ts + self.waf_cooldown_sec)

    def note_call(self, slot_name):
        """Record one completed Flow submission for rolling hourly pacing and inter-call gap."""
        now = float(self._now())
        with self._lock:
            ent = self._entry(slot_name)
            self._prune(ent, now)
            ent['calls'].append(now)
            ent['last_done'] = now
            ent['gap_jitter'] = self._draw_jitter()
            ent['waf_streak'] = 0

    def note_waf(self, slot_name):
        """Enter WAF cooldown after PUBLIC_ERROR_UNUSUAL_ACTIVITY; escalates on repeat hits within 2 hours."""
        now = float(self._now())
        with self._lock:
            ent = self._entry(slot_name)
            if ent['last_waf'] > 0 and (now - ent['last_waf']) <= WAF_STREAK_RESET_SEC:
                ent['waf_streak'] += 1
            else:
                ent['waf_streak'] = 1
            ent['last_waf'] = now
            base = self.waf_cooldown_sec
            cap = max(base, self.waf_cooldown_max_sec)
            delay = min(cap, base + (ent['waf_streak'] - 1) * 1200) if base > 0 else 0
            ent['waf_until'] = max(ent['waf_until'], now + delay)
            return delay

    def hold_until(self, slot_name, until):
        with self._lock:
            ent = self._entry(slot_name)
            ent['waf_until'] = max(ent['waf_until'], until)

    def waf_remaining(self, slot_name):
        with self._lock:
            return max(0, self._entry(slot_name)['waf_until'] - self._now())

    def slot_status(self, slot_name):
        """Return pacing/cooldown status dict for one Flow slot."""
        now = float(self._now())
        with self._lock:
            ent = self._entry(slot_name)
            self._prune(ent, now)
            used = len(ent['calls'])
            waf_rem = max(0.0, ent['waf_until'] - now)
            hour_rem = 0.0
            if self.max_per_hour > 0 and used >= self.max_per_hour:
                hour_rem = max(0.0, (ent['calls'][0] + HOUR_WINDOW_SEC) - now)
            gap_rem = 0.0
            if self.min_gap_sec > 0 and ent['last_done'] > 0:
                eff_gap = self.min_gap_sec + float(ent.get('gap_jitter') or 0.0)
                gap_rem = max(0.0, (ent['last_done'] + eff_gap) - now)
        wait_sec, reason = 0.0, ''
        if waf_rem >= hour_rem and waf_rem >= gap_rem and waf_rem > 0:
            wait_sec, reason = waf_rem, '风控冷却中'
        elif hour_rem >= gap_rem and hour_rem > 0:
            wait_sec, reason = hour_rem, f'小时限频冷却中({used}/{self.max_per_hour})'
        elif gap_rem > 0:
            wait_sec, reason = gap_rem, '轻缓间隔冷却中'
        return {
            'ready': wait_sec <= 0.0,
            'wait_sec': round(wait_sec, 1),
            'reason': reason,
            'cooling_until': int(now + wait_sec) if wait_sec > 0.0 else 0,
            'hourly_used': used,
            'hourly_limit': self.max_per_hour,
        }

    def can_claim(self, slot_name):
        return self.slot_status(slot_name)['ready']

    def next_ready_delay(self, slot_name):
        """Exact remaining seconds until `slot_name` exits cooldown (0.0 if ready)."""
        now = float(self._now())
        with self._lock:
            ent = self._entry(slot_name)
            self._prune(ent, now)
            used = len(ent['calls'])
            waf_rem = max(0.0, ent['waf_until'] - now)
            hour_rem = 0.0
            if self.max_per_hour > 0 and used >= self.max_per_hour:
                hour_rem = max(0.0, (ent['calls'][0] + HOUR_WINDOW_SEC) - now)
            gap_rem = 0.0
            if self.min_gap_sec > 0 and ent['last_done'] > 0:
                eff_gap = self.min_gap_sec + float(ent.get('gap_jitter') or 0.0)
                gap_rem = max(0.0, (ent['last_done'] + eff_gap) - now)
        return max(waf_rem, hour_rem, gap_rem)

    def min_pool_cooldown(self, slots, slots_lock):
        """Smallest positive cooldown seconds across signed-in slots, or None if none are cooling."""
        with slots_lock:
            names = [s.name for s in slots if s.signed_in]
        rem = []
        for name in names:
            d = self.next_ready_delay(name)
            if d > 0.0:
                rem.append(d)
        return min(rem) if rem else None

    def pool_state(self, slots, slots_lock):
        """Return (all_busy, all_cooling, cool_reason) across signed-in Flow slots."""
        with slots_lock:
            signed = [(s.name, bool(s.busy and not getattr(s, 'claiming', False)
                        and (getattr(s, 'ego_workers', 1) == 1 or getattr(s, 'companion_busy', False))))
                      for s in slots if s.signed_in]
        if not signed:
            return True, False, ''
        busy_flags, cool_reasons = [], []
        for name, running in signed:
            st = self.slot_status(name)
            cooling = not st['ready']
            busy_flags.append(running or cooling)
            if cooling:
                cool_reasons.append(st['reason'] or '冷却中')
        all_busy = all(busy_flags)
        all_cooling = all_busy and bool(cool_reasons)
        return all_busy, all_cooling, (cool_reasons[0] if all_cooling else '')


def parse_credits(text):
    """Parse integer credit balance from gflow JSON or plain-text output."""
    raw = str(text or '').strip()
    if not raw:
        return None
    try:
        d = json.loads(raw)
        if isinstance(d, dict):
            cands = [d, d.get('data'), d.get('result'), d.get('profile')]
            if isinstance(d.get('profiles'), list) and d['profiles']:
                cands.append(d['profiles'][0])
            for obj in cands:
                if not isinstance(obj, dict):
                    continue
                for k in ('credits', 'balance', 'remaining_credits', 'credit_balance'):
                    v = obj.get(k)
                    if type(v) is int and v >= 0:
                        return v
                    if isinstance(v, str) and re.fullmatch(r'[0-9][0-9,]*', v.strip()):
                        return int(v.replace(',', ''))
    except ValueError:
        pass
    m = re.search(r'(?i)\bcredits?\s*[:=]\s*([0-9][0-9,]*)', raw)
    return int(m.group(1).replace(',', '')) if m else None


def overflow_note(eng, is_img, force, cool_reason, flow_video_only, has_vertex_video, flow_image_via_api=False):
    """Build user-facing Chinese progress/note text for API overflow jobs."""
    if eng == 'flow' or not force or (is_img and flow_video_only):
        return ''
    if is_img:
        return 'Flow 正忙，已并行走图像 API 极速生成'
    return 'Flow 正忙，已并行走 Vertex AI 视频极速生成' if has_vertex_video else 'Flow 正忙，已并行走 Gemini 视频 API 极速生成'
