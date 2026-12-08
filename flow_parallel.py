"""Independent shot-chain partitioning and bounded parallel execution for flow_worker."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import queue
import threading
import time

DEFAULT_SHOT_CONCURRENCY = 3


class FlowSlot:
    """Single browser account slot for Google Flow."""

    def __init__(self, name, home):
        self.name, self.home = name, home
        self.signed_in, self.busy, self.claiming = False, False, False
        self.credits, self.msg, self.renewed = None, '', float('-inf')
        self._credits_inflight = False
        self._credits_next_due = None
        self._credits_thread = None


def discover_slots(profile, home, profiles_env=''):
    """Primary Flow profile plus any extra profiles from H3_FLOW_PROFILES or <HOME>/accounts/<name>/."""
    specs, seen = [], set()
    def add(name, h):
        name, h = name.strip(), str(h).strip()
        if not name or (name, h) in seen:
            return
        seen.add((name, h))
        specs.append((name, h))
    if profiles_env:
        for tok in profiles_env.split(','):
            tok = tok.strip()
            if not tok:
                continue
            if '@' in tok:
                n, h = tok.split('@', 1)
                add(n, h)
            else:
                add(tok, home if tok == profile else str(Path(home) / 'accounts' / tok))
    else:
        add(profile, home)
    acct_root = Path(home) / 'accounts'
    if acct_root.is_dir():
        for d in sorted(acct_root.iterdir()):
            if not d.is_dir() or d.name.startswith('.'):
                continue
            if (d / f'profile_{d.name}').is_dir() or any(d.glob('profile_*')):
                add(d.name, str(d))
    return specs


class ProgressTracker:
    """Thread-safe monotonic progress reporter for multi-shot video execution."""

    def __init__(self, total, beat_fn, job):
        self._total = max(1, int(total))
        self._beat = beat_fn
        self._job = job
        self._lock = threading.Lock()
        self._done = 0
        self._max_pct = 4

    def report(self, msg, advance=False):
        with self._lock:
            if advance:
                self._done += 1
            pct = max(self._max_pct, int(4 + 85 * self._done / self._total))
            self._max_pct = pct
        self._beat(self._job, pct, msg)


def shot_concurrency_limit(env=None):
    """Return positive bounded shot-chain concurrency cap from H3_FLOW_SHOT_CONCURRENCY."""
    raw = (os.environ if env is None else env).get('H3_FLOW_SHOT_CONCURRENCY', '').strip()
    if not raw:
        return DEFAULT_SHOT_CONCURRENCY
    try:
        return max(1, int(raw))
    except ValueError:
        return DEFAULT_SHOT_CONCURRENCY


def partition_shot_chains(job, shots, continues_fn):
    """Split shot indices into independent chains; continuation shots stay strictly serial inside one chain."""
    chains = []
    for ix in range(len(shots)):
        if ix > 0 and continues_fn(job, shots, ix) and chains:
            chains[-1].append(ix)
        else:
            chains.append([ix])
    return chains


def resolve_shot_concurrency(chains, *, is_api, video_api_max=1, extra_slots=0, env=None):
    """Compute safe bounded concurrency: single browser slot always degrades to 1; multi-chain API/multi-slot scales up."""
    if len(chains) < 2:
        return 1
    cap = shot_concurrency_limit(env)
    if cap <= 1:
        return 1
    avail = max(1, int(video_api_max)) if is_api else (1 + max(0, int(extra_slots)))
    return max(1, min(cap, avail, len(chains)))


def acquire_extra_slots(slots, slots_lock, primary_profile, primary_home, max_extra, can_claim_fn=None):
    """Atomically borrow up to max_extra idle signed-in FlowSlot objects distinct from the primary slot."""
    if max_extra <= 0 or not slots:
        return []
    taken, used = [], {(primary_profile, primary_home)}
    with slots_lock:
        for slot in slots:
            key = (slot.name, slot.home)
            if slot.signed_in and not slot.busy and key not in used and (can_claim_fn is None or can_claim_fn(slot)):
                slot.busy = True
                used.add(key)
                taken.append(slot)
                if len(taken) >= max_extra:
                    break
    return taken


def release_extra_slots(acquired, slots_lock):
    """Release borrowed FlowSlot objects back to the pool."""
    if not acquired:
        return
    with slots_lock:
        for slot in acquired:
            slot.busy = False
            slot.claiming = False


def mark_slot_auth_lost(slots, slots_lock, profile, home, msg, fallback_slot=None):
    """Mark the failing FlowSlot signed_in=False by (profile, home); fallback to primary slot if unspecified."""
    with slots_lock:
        target = None
        if profile is not None or home is not None:
            for s in slots:
                if (profile is None or s.name == profile) and (home is None or s.home == home):
                    target = s
                    break
            if target is None and fallback_slot is not None:
                if (profile is None or fallback_slot.name == profile) and (home is None or fallback_slot.home == home):
                    target = fallback_slot
        else:
            target = fallback_slot
        if target is not None:
            target.signed_in, target.msg = False, msg
            return True
        return False


def run_slot_tick(slot, slots, slots_lock, *, stopping, next_auth, next_credits,
                  auth_every, signed_out_every, credits_every, credits_retry,
                  check_auth_fn, check_credits_fn, claim_fn, work_fn, sync_slots_fn,
                  can_claim_fn=None, monotonic=time.monotonic):
    """Execute one locked tick for a FlowSlot loop without blocking busy state on credit refresh."""
    with slots_lock:
        if slot.busy:
            return False, next_auth, next_credits
        slot.busy = True
        retry_due = getattr(slot, '_credits_next_due', None)
        if retry_due is not None:
            next_credits = min(next_credits, retry_due)
            slot._credits_next_due = None
    did_work = False
    need_credits = False
    try:
        if monotonic() >= next_auth:
            res = check_auth_fn(slot.name, slot.home, update_db=False, slot=slot)
            if res is not None:
                sync_slots_fn(slots)
            next_auth = monotonic() + (auth_every if slot.signed_in else signed_out_every)
        if not stopping.is_set() and slot.signed_in:
            ready = can_claim_fn is None or can_claim_fn(slot)
            prev_cool = getattr(slot, '_cooling', False)
            if not ready:
                slot._cooling = True
                if not prev_cool:
                    sync_slots_fn(slots)
            else:
                if prev_cool:
                    slot._cooling = False
                    sync_slots_fn(slots)
                with slots_lock:
                    slot.claiming = True
                try:
                    job = claim_fn(wid=f'flow:{slot.name}', flow_only=True)
                finally:
                    with slots_lock:
                        slot.claiming = False
                if job:
                    did_work = True
                    try:
                        work_fn(job, profile=slot.name, home=slot.home, slot=slot)
                    finally:
                        slot._cooling = not (can_claim_fn is None or can_claim_fn(slot))
                        sync_slots_fn(slots)
                    if slot.signed_in and job['precision'] != 'image-bf16':
                        next_credits = 0.0
        if not stopping.is_set() and slot.signed_in and monotonic() >= next_credits:
            need_credits = True
    finally:
        with slots_lock:
            slot.busy = False
            slot.claiming = False

    # Refresh credits strictly outside slot.busy=True so slow `gflow credits user` (3-30s)
    # never stalls Flow claiming or tricks PACER.pool_state into overflowing auto jobs to paid APIs.
    if need_credits and not stopping.is_set():
        launch = False
        with slots_lock:
            if not getattr(slot, '_credits_inflight', False):
                slot._credits_inflight = True
                launch = True
        if launch:
            next_credits = monotonic() + credits_every

            def _refresh_credits():
                try:
                    if stopping.is_set():
                        return
                    got = check_credits_fn(slot.name, slot.home, update_db=False)
                    if got is not None:
                        with slots_lock:
                            slot.credits = got
                            slot._credits_next_due = None
                        sync_slots_fn(slots)
                    else:
                        with slots_lock:
                            slot._credits_next_due = monotonic() + credits_retry
                except Exception:
                    with slots_lock:
                        slot._credits_next_due = monotonic() + credits_retry
                finally:
                    with slots_lock:
                        slot._credits_inflight = False

            t = threading.Thread(target=_refresh_credits, name=f'flow-credits-{slot.name}', daemon=True)
            slot._credits_thread = t
            t.start()
    return did_work, next_auth, next_credits


def execute_shot_chains(chains, run_shot, *, max_workers, slot_bindings=None, stopping=None, on_thread_exit=None, error_rank=None):
    """Execute independent shot chains serially or concurrently, preserving intra-chain and original shot ordering."""
    if not chains:
        return []
    workers = max(1, min(int(max_workers), len(chains)))
    if slot_bindings is not None:
        workers = max(1, min(workers, len(slot_bindings)))

    if workers <= 1 or len(chains) <= 1:
        prof, home = slot_bindings[0] if slot_bindings else (None, None)
        ordered = {}
        for chain in chains:
            for ix in chain:
                if stopping is not None and stopping.is_set():
                    raise SystemExit(0)
                ordered[ix] = run_shot(ix, prof, home)
        return [ordered[i] for i in sorted(ordered)]

    cancel = threading.Event()
    lock = threading.Lock()
    ordered = {}
    errors = []
    slot_q = None
    if slot_bindings:
        slot_q = queue.Queue()
        for binding in slot_bindings[:workers]:
            slot_q.put(binding)

    def _rank(exc):
        if error_rank is not None:
            return error_rank(exc)
        return 0 if isinstance(exc, (SystemExit, KeyboardInterrupt)) else 3

    def _run_chain(chain):
        binding = slot_q.get() if slot_q is not None else (None, None)
        try:
            for ix in chain:
                if stopping is not None and stopping.is_set():
                    raise SystemExit(0)
                if cancel.is_set():
                    return
                res = run_shot(ix, binding[0], binding[1])
                with lock:
                    ordered[ix] = res
        except BaseException as exc:
            cancel.set()
            with lock:
                errors.append((_rank(exc), chain[0], exc))
        finally:
            if slot_q is not None:
                slot_q.put(binding)
            if on_thread_exit:
                on_thread_exit()

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = [pool.submit(_run_chain, chain) for chain in chains]
        for fut in futs:
            fut.result()

    if errors:
        errors.sort(key=lambda item: (item[0], item[1]))
        raise errors[0][2]
    return [ordered[i] for i in sorted(ordered)]
