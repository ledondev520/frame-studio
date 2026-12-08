"""DataVersionCache with 50ms WAL-SHM-aware probe throttling, in-memory SingleFlight, and O(1) JSON tail splicing."""
import os
import sqlite3
import threading
import time

_MAX_PROBES = 8
_DEFAULT_PROBE_INTERVAL = 0.05


def _canon(path):
    return os.path.abspath(str(path))


def _file_sig(abs_path):
    try:
        st = os.stat(abs_path)
        return (st.st_dev, st.st_ino)
    except OSError:
        return (0, 0)


def _wal_shm_sig(abs_path):
    """Read SQLite WAL-index header (first 32B of -shm: iChange/mxFrame) + -wal size/mtime to detect external commits in O(1)."""
    shm_path = abs_path + '-shm'
    wal_path = abs_path + '-wal'
    shm_head = b''
    try:
        with open(shm_path, 'rb') as f:
            shm_head = f.read(32)
    except OSError:
        pass
    try:
        wst = os.stat(wal_path)
        wal_info = (wst.st_size, wst.st_mtime_ns)
    except OSError:
        wal_info = (0, 0)
    try:
        dst = os.stat(abs_path)
        db_info = (dst.st_ino, dst.st_size, dst.st_mtime_ns)
    except OSError:
        db_info = (0, 0, 0)
    return (db_info, wal_info, shm_head)


def _close_quiet(conn):
    try:
        conn.close()
    except Exception:
        pass


class _MemFlight:
    __slots__ = ('event', 'result', 'error')

    def __init__(self):
        self.event = threading.Event()
        self.result = None
        self.error = None


def splice_json_now(prefix_bytes, now_ts):
    """Assemble final JSON bytes in O(1) without json.loads/json.dumps by appending ',"now":<int>}'."""
    return prefix_bytes + f',"now":{int(now_ts)}}}'.encode('ascii')


class DataVersionCache:
    """Snapshot cache keyed by (scope, PRAGMA data_version) with SingleFlight coalescing & 50ms probe throttle."""

    def __init__(self, max_entries=256, probe_interval=_DEFAULT_PROBE_INTERVAL, open_ro_fn=None, get_gen_fn=None, orphans_list=None):
        self._lock = threading.Lock()
        self._probes = {}    # (pid, abs_path) -> (conn, gen, fsig, last_dv, last_probe_m, last_wal_sig)
        self._epochs = {}    # abs_path -> int
        self._entries = {}   # (abs_path, key) -> (ver_tuple, expires_mono, value)
        self._inflight = {}  # (abs_path, key) -> _MemFlight
        self._max = max_entries
        self._probe_interval = float(probe_interval)
        self._open_ro = open_ro_fn
        self._get_gen = get_gen_fn or (lambda _p: 0)
        self._orphans = orphans_list if orphans_list is not None else []
        self.probe_count = 0

    def _clear_path_entries_locked(self, abs_path):
        for ek in [k for k in self._entries if k[0] == abs_path]:
            self._entries.pop(ek, None)

    def _probe_dv(self, abs_path):
        pid = os.getpid()
        pkey = (pid, abs_path)
        gen = self._get_gen(abs_path)
        fsig = _file_sig(abs_path)
        now_m = time.monotonic()
        item = self._probes.get(pkey)
        if item is not None and (item[1] != gen or item[2] != fsig):
            self._probes.pop(pkey, None)
            _close_quiet(item[0])
            self._clear_path_entries_locked(abs_path)
            item = None

        if item is None:
            if not os.path.exists(abs_path):
                return (gen, 0, self._epochs.get(abs_path, 0))
            try:
                c = self._open_ro(abs_path, 2.0, check_same_thread=False)
                dv = c.execute('PRAGMA data_version').fetchone()[0]
                self.probe_count += 1
                wsig = _wal_shm_sig(abs_path)
                if len(self._probes) >= _MAX_PROBES:
                    old_k = next(iter(self._probes))
                    _close_quiet(self._probes.pop(old_k)[0])
                self._probes[pkey] = (c, gen, fsig, dv, now_m, wsig)
                return (gen, dv, self._epochs.get(abs_path, 0))
            except sqlite3.Error:
                return (gen, -1, self._epochs.get(abs_path, 0))

        c, _, _, last_dv, last_m, last_wsig = item
        if self._probe_interval > 0.0 and (now_m - last_m) < self._probe_interval:
            wsig = _wal_shm_sig(abs_path)
            if wsig == last_wsig:
                return (gen, last_dv, self._epochs.get(abs_path, 0))
        else:
            wsig = _wal_shm_sig(abs_path)

        try:
            dv = c.execute('PRAGMA data_version').fetchone()[0]
            self.probe_count += 1
        except sqlite3.Error:
            self._probes.pop(pkey, None)
            _close_quiet(c)
            return (gen, -1, self._epochs.get(abs_path, 0))
        self._probes[pkey] = (c, gen, fsig, dv, now_m, wsig)
        if dv != last_dv:
            self._clear_path_entries_locked(abs_path)
        return (gen, dv, self._epochs.get(abs_path, 0))

    def version(self, db_path):
        abs_path = _canon(db_path)
        with self._lock:
            return self._probe_dv(abs_path)

    def get(self, db_path, key, ttl=2.0):
        abs_path = _canon(db_path)
        now_m = time.monotonic()
        with self._lock:
            ver = self._probe_dv(abs_path)
            if ver[1] < 0:
                return None
            rec = self._entries.get((abs_path, key))
            if rec is not None and rec[0] == ver and now_m < rec[1]:
                return rec[2]
            return None

    def get_with_version(self, db_path, key):
        """Return (ver, cached_value_or_None) under a single probe lock acquisition."""
        abs_path = _canon(db_path)
        now_m = time.monotonic()
        with self._lock:
            ver = self._probe_dv(abs_path)
            if ver[1] < 0:
                return ver, None
            rec = self._entries.get((abs_path, key))
            if rec is not None and rec[0] == ver and now_m < rec[1]:
                return ver, rec[2]
            return ver, None

    def set(self, db_path, key, ver, value, ttl=2.0):
        if ver[1] < 0:
            return
        abs_path = _canon(db_path)
        with self._lock:
            cur = self._probe_dv(abs_path)
            if cur != ver:
                return
            if len(self._entries) >= self._max:
                oldest = next(iter(self._entries), None)
                if oldest is not None:
                    self._entries.pop(oldest, None)
            self._entries[(abs_path, key)] = (ver, time.monotonic() + ttl, value)

    def update_if_same_version(self, db_path, key, ver, value, ttl=2.0):
        """Fast cache value update (e.g. caching newly gzipped bytes) without extra probe."""
        if ver[1] < 0:
            return
        abs_path = _canon(db_path)
        with self._lock:
            rec = self._entries.get((abs_path, key))
            if rec is not None and rec[0] == ver:
                self._entries[(abs_path, key)] = (ver, max(rec[1], time.monotonic() + ttl), value)

    def do_singleflight(self, db_path, key, producer_fn):
        """Coalesce concurrent cache misses for (db_path, key) into a single leader computation."""
        abs_path = _canon(db_path)
        fkey = (abs_path, key)
        with self._lock:
            existing = self._inflight.get(fkey)
            if existing is None:
                slot = _MemFlight()
                self._inflight[fkey] = slot
                leader = True
            else:
                slot = existing
                leader = False
        if not leader:
            slot.event.wait(timeout=15.0)
            if slot.error is not None:
                raise slot.error
            if slot.event.is_set():
                return slot.result
            return producer_fn()
        try:
            res = producer_fn()
            slot.result = res
            return res
        except BaseException as exc:
            slot.error = exc
            raise
        finally:
            with self._lock:
                if self._inflight.get(fkey) is slot:
                    self._inflight.pop(fkey, None)
            slot.event.set()

    def bump(self, db_path=None):
        with self._lock:
            if db_path is None:
                for p in list(self._epochs.keys()):
                    self._epochs[p] += 1
                self._entries.clear()
            else:
                abs_path = _canon(db_path)
                self._epochs[abs_path] = self._epochs.get(abs_path, 0) + 1
                self._clear_path_entries_locked(abs_path)

    def invalidate(self, db_path=None):
        with self._lock:
            if db_path is None:
                for item in self._probes.values():
                    _close_quiet(item[0])
                self._probes.clear()
                self._entries.clear()
            else:
                abs_path = _canon(db_path)
                for pk in [k for k in self._probes if k[1] == abs_path]:
                    item = self._probes.pop(pk)
                    _close_quiet(item[0])
                self._clear_path_entries_locked(abs_path)

    def reset_after_fork(self):
        if self._probes:
            self._orphans.append(self._probes)
        self._lock = threading.Lock()
        self._probes = {}
        self._epochs = {}
        self._entries = {}
        self._inflight = {}
