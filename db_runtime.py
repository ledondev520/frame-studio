"""Persistent SQLite read/write pool, data_version snapshot cache, UDS wakeup, SingleFlight, and cached watch key."""
import contextlib
import fcntl
import hashlib
import hmac
import os
import re
import secrets
import selectors
import signal
import socket
import sqlite3
import subprocess
import tempfile
import threading
import time
import weakref
from pathlib import Path

_MAX_THREAD_CONNS = 8
_local = threading.local()
_FORK_ORPHANS = []
_gen_lock = threading.Lock()
_path_gen = {}
_GCS_CURSOR_LOCK = threading.Lock()
_GCS_CURSOR = {}


def _canon(path):
    return os.path.abspath(str(path))


def _get_gen(abs_path):
    return _path_gen.get(abs_path, 0)


def _file_sig(abs_path):
    try:
        st = os.stat(abs_path)
        return (st.st_dev, st.st_ino)
    except OSError:
        return (0, 0)


def _close_quiet(conn):
    try:
        conn.close()
    except Exception:
        pass


class _ThreadState:
    __slots__ = ('pid', 'ro', 'rw', 'write_depth', 'wake_tx')

    def __init__(self):
        self.pid = os.getpid()
        self.ro = {}
        self.rw = {}
        self.write_depth = {}
        self.wake_tx = None

    def close(self, target=None, _getpid=os.getpid):
        try:
            if self.pid != _getpid():
                return
        except Exception:
            return
        for pool in (self.ro, self.rw):
            for k in list(pool.keys()):
                if target is None or k[1] == target:
                    conn, _ = pool.pop(k)
                    _close_quiet(conn)
        if target is None and self.wake_tx is not None:
            sock, self.wake_tx = self.wake_tx, None
            _close_quiet(sock)

    def __del__(self):
        self.close()


def _state():
    st = getattr(_local, 'state', None)
    if st is None:
        st = _ThreadState()
        _local.state = st
    return st


def _reset_after_fork():
    # Child processes must never close inherited SQLite connections or acquire inherited locks.
    global _local, _gen_lock, _WATCH_LOCK, _WATCH_KEYS, _FLIGHT_LOCK, _GCS_CURSOR_LOCK, _GCS_CURSOR
    _FORK_ORPHANS.append(_local)
    _local = threading.local()
    _gen_lock = threading.Lock()
    _WATCH_LOCK = threading.Lock()
    _WATCH_KEYS = {}
    _FLIGHT_LOCK = threading.Lock()
    _GCS_CURSOR_LOCK = threading.Lock()
    _GCS_CURSOR = {}
    for sf in list(_FLIGHT_INSTANCES):
        sf._inflight = {}
    STATE_CACHE.reset_after_fork()


if hasattr(os, 'register_at_fork'):
    os.register_at_fork(after_in_child=_reset_after_fork)


def _pool_map(kind):
    return getattr(_state(), kind)


def _depth_map():
    return _state().write_depth


def _trim_pool(pool, keep_key=None):
    while len(pool) > _MAX_THREAD_CONNS:
        for k in list(pool.keys()):
            if k != keep_key:
                conn, _ = pool.pop(k)
                _close_quiet(conn)
                break
        else:
            break


def _open_ro(abs_path, timeout, check_same_thread=True):
    if os.path.exists(abs_path):
        uri = Path(abs_path).as_uri() + '?mode=ro'
        c = sqlite3.connect(uri, uri=True, timeout=timeout, isolation_level=None, check_same_thread=check_same_thread)
    else:
        c = sqlite3.connect(abs_path, timeout=timeout, isolation_level=None, check_same_thread=check_same_thread)
    c.row_factory = sqlite3.Row
    c.execute(f'PRAGMA busy_timeout = {int(timeout * 1000)}')
    c.execute('PRAGMA query_only = ON')
    c.execute('PRAGMA cache_size = -16000')
    c.execute('PRAGMA mmap_size = 268435456')
    c.execute('PRAGMA temp_store = MEMORY')
    return c


def _open_rw(abs_path, timeout):
    c = sqlite3.connect(abs_path, timeout=timeout, isolation_level=None)
    c.row_factory = sqlite3.Row
    c.execute(f'PRAGMA busy_timeout = {int(timeout * 1000)}')
    mode = c.execute('PRAGMA journal_mode').fetchone()
    if not mode or str(mode[0]).lower() != 'wal':
        c.execute('PRAGMA journal_mode = WAL')
    c.execute('PRAGMA synchronous = NORMAL')
    c.execute('PRAGMA temp_store = MEMORY')
    c.execute('PRAGMA cache_size = -16000')
    c.execute('PRAGMA mmap_size = 268435456')
    return c


def close_thread_connections(path=None):
    target = _canon(path) if path is not None else None
    st = getattr(_local, 'state', None)
    if st is not None:
        st.close(target)


def invalidate_path(path):
    abs_path = _canon(path)
    with _gen_lock:
        _path_gen[abs_path] = _path_gen.get(abs_path, 0) + 1
    close_thread_connections(abs_path)
    STATE_CACHE.invalidate(abs_path)


@contextlib.contextmanager
def ro_db(path, timeout=5.0, snapshot=False):
    """Persistent thread-local read-only SQLite connection with inode invalidation and optional BEGIN snapshot."""
    abs_path = _canon(path)
    key = (os.getpid(), abs_path)
    pool = _pool_map('ro')
    sig = (_get_gen(abs_path), *_file_sig(abs_path))
    entry = pool.get(key)
    conn = None
    if entry is not None:
        if sig[2] and entry[1] == sig:
            conn = entry[0]
        else:
            pool.pop(key, None)
            _close_quiet(entry[0])
    if conn is None:
        conn = _open_ro(abs_path, timeout)
        if sig[2]:
            pool[key] = (conn, sig)
            _trim_pool(pool, keep_key=key)
    started_tx = False
    try:
        if snapshot and not conn.in_transaction:
            try:
                conn.execute('BEGIN')
            except sqlite3.Error:
                pool.pop(key, None)
                _close_quiet(conn)
                conn = _open_ro(abs_path, timeout)
                sig = (_get_gen(abs_path), *_file_sig(abs_path))
                if sig[2]:
                    pool[key] = (conn, sig)
                    _trim_pool(pool, keep_key=key)
                conn.execute('BEGIN')
            started_tx = True
        yield conn
    except sqlite3.OperationalError:
        if not started_tx:
            pool.pop(key, None)
            _close_quiet(conn)
        raise
    finally:
        if started_tx:
            try:
                if conn.in_transaction:
                    conn.rollback()
            except sqlite3.Error:
                pool.pop(key, None)
                _close_quiet(conn)
        if not sig[2]:
            _close_quiet(conn)


@contextlib.contextmanager
def rw_db(path, timeout=10.0, strict_nesting=False):
    """Persistent thread-local write connection with explicit BEGIN IMMEDIATE and SAVEPOINT nesting guard."""
    abs_path = _canon(path)
    key = (os.getpid(), abs_path)
    depths = _depth_map()
    depth = depths.get(key, 0)
    if depth > 0 and strict_nesting:
        raise RuntimeError(f'Nested write transaction detected on {abs_path}')
    pool = _pool_map('rw')
    sig = (_get_gen(abs_path), *_file_sig(abs_path))
    entry = pool.get(key)
    conn = None
    if entry is not None:
        if depth > 0 or (sig[2] and entry[1] == sig):
            conn = entry[0]
        else:
            pool.pop(key, None)
            _close_quiet(entry[0])
    if conn is None:
        conn = _open_rw(abs_path, timeout)
        sig = (_get_gen(abs_path), *_file_sig(abs_path))
        pool[key] = (conn, sig)
        _trim_pool(pool, keep_key=key)

    depths[key] = depth + 1
    sp = None
    started = False
    try:
        if depth == 0:
            try:
                conn.execute('BEGIN IMMEDIATE')
            except sqlite3.OperationalError:
                if not conn.in_transaction:
                    pool.pop(key, None)
                    _close_quiet(conn)
                raise
            started = True
        else:
            sp = f'_h3_sp_{depth}'
            conn.execute(f'SAVEPOINT {sp}')
            started = True
        yield conn
        if depth == 0:
            if conn.in_transaction:
                conn.execute('COMMIT')
            STATE_CACHE.bump(abs_path)
        else:
            conn.execute(f'RELEASE SAVEPOINT {sp}')
    except BaseException:
        if started:
            try:
                if depth == 0:
                    if conn.in_transaction:
                        conn.execute('ROLLBACK')
                else:
                    conn.execute(f'ROLLBACK TO SAVEPOINT {sp}')
                    conn.execute(f'RELEASE SAVEPOINT {sp}')
            except sqlite3.Error:
                if depth == 0:
                    pool.pop(key, None)
                    _close_quiet(conn)
        raise
    finally:
        left = depths.get(key, 1) - 1
        if left <= 0:
            depths.pop(key, None)
        else:
            depths[key] = left


def ro_ctx(data_dir, db_fallback):
    dbp = Path(data_dir) / 'studio.sqlite'
    return ro_db(dbp, timeout=25.0, snapshot=True) if dbp.is_file() else db_fallback()


class DataVersionCache:
    """Snapshot cache keyed by (visitor/scope, PRAGMA data_version) via one shared probe connection per DB."""

    def __init__(self, max_entries=256):
        self._lock = threading.Lock()
        self._probes = {}    # (pid, abs_path) -> (conn, gen, last_dv)
        self._epochs = {}    # abs_path -> int
        self._entries = {}   # (abs_path, key) -> (ver_tuple, expires_mono, value)
        self._max = max_entries

    def _probe_dv(self, abs_path):
        pid = os.getpid()
        pkey = (pid, abs_path)
        gen = _get_gen(abs_path)
        fsig = _file_sig(abs_path)
        item = self._probes.get(pkey)
        if item is not None and (item[1] != gen or item[2] != fsig):
            self._probes.pop(pkey, None)
            _close_quiet(item[0])
            for ek in [k for k in self._entries if k[0] == abs_path]:
                self._entries.pop(ek, None)
            item = None
        if item is None:
            if not os.path.exists(abs_path):
                return (gen, 0, self._epochs.get(abs_path, 0))
            try:
                c = _open_ro(abs_path, 2.0, check_same_thread=False)
                dv = c.execute('PRAGMA data_version').fetchone()[0]
                if len(self._probes) >= _MAX_THREAD_CONNS:
                    old_k = next(iter(self._probes))
                    _close_quiet(self._probes.pop(old_k)[0])
                self._probes[pkey] = (c, gen, fsig, dv)
                return (gen, dv, self._epochs.get(abs_path, 0))
            except sqlite3.Error:
                return (gen, -1, self._epochs.get(abs_path, 0))
        c, _, _, last_dv = item
        try:
            dv = c.execute('PRAGMA data_version').fetchone()[0]
        except sqlite3.Error:
            self._probes.pop(pkey, None)
            _close_quiet(c)
            return (gen, -1, self._epochs.get(abs_path, 0))
        if dv != last_dv:
            self._probes[pkey] = (c, gen, fsig, dv)
            for ek in [k for k in self._entries if k[0] == abs_path]:
                self._entries.pop(ek, None)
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

    def bump(self, db_path=None):
        with self._lock:
            if db_path is None:
                for p in list(self._epochs.keys()):
                    self._epochs[p] += 1
                self._entries.clear()
            else:
                abs_path = _canon(db_path)
                self._epochs[abs_path] = self._epochs.get(abs_path, 0) + 1
                for ek in [k for k in self._entries if k[0] == abs_path]:
                    self._entries.pop(ek, None)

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
                for ek in [k for k in self._entries if k[0] == abs_path]:
                    self._entries.pop(ek, None)

    def reset_after_fork(self):
        # Child process only: never acquire inherited lock or close inherited SQLite probes.
        if self._probes:
            _FORK_ORPHANS.append(self._probes)
        self._lock = threading.Lock()
        self._probes = {}
        self._epochs = {}
        self._entries = {}


STATE_CACHE = DataVersionCache()


def bump_state_epoch(db_path=None):
    STATE_CACHE.bump(db_path)


def wake_socket_path(data_dir, name='flow'):
    """Unix datagram socket path guaranteed <= 96 bytes (macOS limit 104, Linux 108)."""
    safe = re.sub(r'[^a-zA-Z0-9_-]', '', str(name))[:16] or 'wake'
    base = _canon(data_dir)
    cand = os.path.join(base, f'.wake-{safe}.sock')
    if len(cand.encode('utf-8')) <= 96:
        return cand
    digest = hashlib.sha256(base.encode('utf-8')).hexdigest()[:16]
    fname = f'h3w-{digest}-{safe}.sock'
    tmp_cand = os.path.join(tempfile.gettempdir(), fname)
    if len(tmp_cand.encode('utf-8')) <= 96:
        return tmp_cand
    return os.path.join('/tmp', fname)


def notify_wake(target, name='flow'):
    """Non-blocking 1-byte UDS datagram wakeup; ignores missing/full/disconnected receiver."""
    s_path = str(target)
    if not s_path.endswith('.sock'):
        s_path = wake_socket_path(target, name)
    st = _state()
    sock = st.wake_tx
    if sock is None:
        try:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
            sock.setblocking(False)
            st.wake_tx = sock
        except OSError:
            return False
    flags = getattr(socket, 'MSG_DONTWAIT', 0)
    try:
        sock.sendto(b'1', flags, s_path)
        return True
    except OSError:
        return False


class WakeChannel:
    """Non-blocking AF_UNIX SOCK_DGRAM listener using selectors."""

    def __init__(self, path):
        self.path = str(path)
        self._sock = None
        self._sel = None

    def open(self):
        if self._sock is not None:
            return self
        parent = os.path.dirname(self.path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        try:
            os.unlink(self.path)
        except FileNotFoundError:
            pass
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        sock.bind(self.path)
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass
        sock.setblocking(False)
        sel = selectors.DefaultSelector()
        sel.register(sock, selectors.EVENT_READ)
        self._sock = sock
        self._sel = sel
        return self

    def wait(self, timeout=5.0):
        if self._sock is None:
            self.open()
        events = self._sel.select(timeout=max(0.0, float(timeout)))
        if not events:
            return False
        flags = getattr(socket, 'MSG_DONTWAIT', 0)
        while True:
            try:
                self._sock.recv(256, flags)
            except (BlockingIOError, OSError):
                break
        return True

    def close(self):
        if self._sel is not None:
            try:
                self._sel.close()
            except Exception:
                pass
            self._sel = None
        if self._sock is not None:
            try:
                self._sock.close()
            except Exception:
                pass
            self._sock = None
        try:
            os.unlink(self.path)
        except OSError:
            pass

    def __enter__(self):
        return self.open()

    def __exit__(self, *args):
        self.close()


class WakeHub:
    """Single UDS selector thread broadcasting instant wakeups to multi-threaded workers."""

    def __init__(self, path, stop_event=None):
        self.channel = WakeChannel(path)
        self._stop = stop_event or threading.Event()
        self._cond = threading.Condition()
        self._seq = 0
        self._thread = None

    def start(self):
        try:
            self.channel.open()
        except OSError:
            return self
        self._thread = threading.Thread(target=self._run, name='uds-wake-hub', daemon=True)
        self._thread.start()
        return self

    def _run(self):
        try:
            while not self._stop.is_set():
                try:
                    if self.channel.wait(0.5):
                        self.signal_local()
                except OSError:
                    if self._stop.is_set():
                        break
                    time.sleep(0.2)
        finally:
            self.signal_local()

    def signal_local(self):
        with self._cond:
            self._seq += 1
            self._cond.notify_all()

    def wait(self, timeout=5.0):
        with self._cond:
            if self._stop.is_set():
                return False
            seen = self._seq
            self._cond.wait(timeout=max(0.0, float(timeout)))
            return self._seq != seen

    def stop(self):
        self._stop.set()
        self.signal_local()
        notify_wake(self.channel.path)
        t = self._thread
        if t and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=1.5)
        self.channel.close()


class _Flight:
    __slots__ = ('event', 'result', 'error')

    def __init__(self):
        self.event = threading.Event()
        self.result = None
        self.error = None


_FLIGHT_LOCK = threading.Lock()
_FLIGHT_INSTANCES = weakref.WeakSet()


class SingleFlight:
    """Two-level deduplication: in-process Event + cross-process fcntl.flock + atomic os.replace."""

    def __init__(self):
        self._inflight = {}
        _FLIGHT_INSTANCES.add(self)

    def do(self, key, target_path, producer_fn, lock_dir=None, mode=None):
        target = Path(target_path)
        if target.is_file():
            return target
        with _FLIGHT_LOCK:
            existing = self._inflight.get(key)
            if existing is None:
                slot = _Flight()
                self._inflight[key] = slot
                leader = True
            else:
                slot = existing
                leader = False
        if not leader:
            slot.event.wait()
            if slot.error is not None:
                raise slot.error
            return target if target.is_file() else slot.result

        lock_root = Path(lock_dir) if lock_dir else target.parent
        lock_root.mkdir(parents=True, exist_ok=True)
        lock_file = lock_root / ('.sf-' + hashlib.sha256(key.encode('utf-8')).hexdigest()[:24] + '.lock')
        tmp = target.parent / f'.{target.name}.tmp.{os.getpid()}.{threading.get_ident()}'
        try:
            with open(lock_file, 'a+b') as lf:
                fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
                try:
                    if target.is_file():
                        slot.result = target
                    else:
                        ok = producer_fn(tmp)
                        if ok and tmp.is_file() and tmp.stat().st_size > 0:
                            if mode is not None:
                                try:
                                    os.chmod(tmp, mode)
                                except OSError:
                                    pass
                            os.replace(tmp, target)
                            slot.result = target
                        else:
                            slot.result = None
                finally:
                    tmp.unlink(missing_ok=True)
                    fcntl.flock(lf.fileno(), fcntl.LOCK_UN)
        except BaseException as exc:
            slot.error = exc
            raise
        finally:
            with _FLIGHT_LOCK:
                if self._inflight.get(key) is slot:
                    self._inflight.pop(key, None)
            slot.event.set()
        return slot.result


_WATCH_LOCK = threading.Lock()
_WATCH_KEYS = {}  # abs_path -> (secret_bytes, mtime_ns, checked_mono)


def _read_watch_key(p, abs_p):
    for _ in range(40):
        data = p.read_bytes()
        if data:
            return data, os.stat(abs_p).st_mtime_ns
        time.sleep(0.005)
    return p.read_bytes(), os.stat(abs_p).st_mtime_ns


def watch_secret(data_dir, check_interval=2.0):
    """Read watch.key once and re-stat at most every check_interval seconds; atomic O_EXCL creation."""
    p = Path(data_dir) / 'watch.key'
    abs_p = _canon(p)
    now_m = time.monotonic()
    with _WATCH_LOCK:
        cached = _WATCH_KEYS.get(abs_p)
        if cached is not None and now_m - cached[2] < check_interval:
            return cached[0]
        try:
            st = os.stat(abs_p)
            if cached is not None and cached[1] == st.st_mtime_ns:
                _WATCH_KEYS[abs_p] = (cached[0], st.st_mtime_ns, now_m)
                return cached[0]
            data, mtime_ns = _read_watch_key(p, abs_p)
            if data:
                _WATCH_KEYS[abs_p] = (data, mtime_ns, now_m)
                return data
            raise FileNotFoundError(abs_p)
        except FileNotFoundError:
            Path(data_dir).mkdir(parents=True, exist_ok=True)
            raw = secrets.token_bytes(32)
            try:
                fd = os.open(abs_p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                data, mtime_ns = _read_watch_key(p, abs_p)
                _WATCH_KEYS[abs_p] = (data, mtime_ns, now_m)
                return data
            try:
                view = memoryview(raw)
                while view:
                    view = view[os.write(fd, view):]
            except BaseException:
                os.close(fd)
                try:
                    os.unlink(abs_p)
                except OSError:
                    pass
                raise
            os.close(fd)
            st = os.stat(abs_p)
            _WATCH_KEYS[abs_p] = (raw, st.st_mtime_ns, now_m)
            return raw


def watch_token(data_dir, jid):
    return hmac.new(watch_secret(data_dir), ('watch:' + jid).encode(), hashlib.sha256).hexdigest()[:32]


def valid_watch(data_dir, jid, tok):
    return (
        isinstance(jid, str)
        and isinstance(tok, str)
        and bool(re.fullmatch(r'[a-f0-9]{32}', tok))
        and hmac.compare_digest(watch_token(data_dir, jid), tok)
    )


def join_threads(threads, total_timeout=15.0):
    """Join threads under a single shared monotonic deadline instead of N x per-thread timeouts."""
    deadline = time.monotonic() + float(total_timeout)
    for t in threads:
        rem = deadline - time.monotonic()
        if rem <= 0:
            break
        t.join(timeout=rem)


def terminate_process_group(proc, term_timeout=1.0, kill_timeout=2.0):
    """Terminate an entire process group cleanly: SIGTERM -> wait -> SIGKILL -> reap."""
    if proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except OSError:
        pass
    try:
        proc.communicate(timeout=term_timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        try:
            proc.communicate(timeout=kill_timeout)
        except Exception:
            pass
    except Exception:
        pass
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        pass


def clear_gcs_synced(data_dir, jid, db=None):
    """Reset gcs_synced_at=NULL when a late preview/thumb/strip artifact is created so incremental sync uploads it."""
    dbp = Path(data_dir) / 'studio.sqlite'
    if not dbp.is_file():
        return
    try:
        with ro_db(dbp) as rc:
            row = rc.execute('SELECT gcs_synced_at FROM jobs WHERE id=?', (jid,)).fetchone()
            if not row or row[0] is None:
                return
        with (db() if db is not None else rw_db(dbp)) as wc:
            wc.execute('UPDATE jobs SET gcs_synced_at=NULL WHERE id=?', (jid,))
    except Exception:
        pass


def gcs_unsynced_fetch(data_dir, db, limit=20):
    """Fetch next batch of unsynced done jobs using idx_jobs_gcs_unsynced partial index + per-data cursor."""
    cur_key = _canon(data_dir)
    with _GCS_CURSOR_LOCK:
        cursor = _GCS_CURSOR.get(cur_key, '')

    def _query(after_id):
        with ro_ctx(data_dir, db) as c:
            try:
                return c.execute(
                    "SELECT id,media_sha,precision,result,state,seconds FROM jobs INDEXED BY idx_jobs_gcs_unsynced "
                    "WHERE state='done' AND gcs_synced_at IS NULL AND id>? ORDER BY id LIMIT ?",
                    (after_id, limit),
                ).fetchall()
            except Exception:
                return c.execute(
                    "SELECT id,media_sha,precision,result,state,seconds FROM jobs "
                    "WHERE state='done' AND gcs_synced_at IS NULL AND id>? ORDER BY id LIMIT ?",
                    (after_id, limit),
                ).fetchall()

    rows = _query(cursor)
    if not rows and cursor:
        cursor = ''
        rows = _query('')
    return cur_key, cursor, rows


def gcs_cursor_set(cur_key, value):
    with _GCS_CURSOR_LOCK:
        _GCS_CURSOR[cur_key] = value


def gcs_mark_synced(db, ids):
    if not ids:
        return
    ts = time.time()
    with db() as c:
        c.executemany('UPDATE jobs SET gcs_synced_at=? WHERE id=?', [(ts, j) for j in ids])


def migrate_jobs_media_flags(c):
    """Idempotently add preview_done/thumbs_done columns, partial indexes, and media_sha reset trigger."""
    cols = {r[1] for r in c.execute('PRAGMA table_info(jobs)')}
    if 'preview_done' not in cols:
        c.execute('ALTER TABLE jobs ADD COLUMN preview_done INTEGER DEFAULT 0')
    if 'thumbs_done' not in cols:
        c.execute('ALTER TABLE jobs ADD COLUMN thumbs_done INTEGER DEFAULT 0')
    c.execute("CREATE INDEX IF NOT EXISTS idx_jobs_preview_pending ON jobs(updated) WHERE state='done' AND preview_done=0")
    c.execute("CREATE INDEX IF NOT EXISTS idx_jobs_thumbs_pending ON jobs(updated) WHERE state='done' AND thumbs_done=0")
    c.execute(
        "CREATE TRIGGER IF NOT EXISTS trg_jobs_media_reset "
        "AFTER UPDATE OF media_sha ON jobs "
        "WHEN NEW.media_sha IS NOT OLD.media_sha AND NEW.media_sha IS NOT NULL "
        "BEGIN UPDATE jobs SET preview_done=0, thumbs_done=0 WHERE id=NEW.id; END"
    )


def _fetch_pending_paged(data_dir, db, cols, idx_name, flag_cond, fallback_cond, limit=32, cursor=None, fallback_cols=None):
    fb_cols = fallback_cols or cols
    with ro_ctx(data_dir, db) as c:
        def _run(use_idx):
            hint = f'INDEXED BY {idx_name} ' if use_idx else ''
            sel = cols if use_idx else fb_cols
            where = flag_cond if use_idx else fallback_cond
            if cursor is not None and cursor[0] is None:
                return c.execute(
                    f'SELECT {sel} FROM jobs {hint}WHERE {where} AND updated IS NULL AND rowid>? ORDER BY rowid ASC LIMIT ?',
                    (cursor[1], limit),
                ).fetchall()
            if cursor is None:
                rows = c.execute(
                    f'SELECT {sel} FROM jobs {hint}WHERE {where} AND updated IS NOT NULL ORDER BY updated DESC, rowid DESC LIMIT ?',
                    (limit,),
                ).fetchall()
            else:
                cu, cr = cursor
                rows = c.execute(
                    f'SELECT {sel} FROM jobs {hint}WHERE {where} AND (updated,rowid)<(?,?) ORDER BY updated DESC, rowid DESC LIMIT ?',
                    (cu, cr, limit),
                ).fetchall()
            if len(rows) < limit:
                rows += c.execute(
                    f'SELECT {sel} FROM jobs {hint}WHERE {where} AND updated IS NULL ORDER BY rowid ASC LIMIT ?',
                    (limit - len(rows),),
                ).fetchall()
            return rows

        try:
            return _run(True)
        except Exception:
            return _run(False)


def fetch_pending_previews(data_dir, db, limit=32, cursor=None):
    """Fetch done jobs needing video preview via idx_jobs_preview_pending (O(1) when caught up)."""
    return _fetch_pending_paged(
        data_dir, db,
        'rowid,id,media_sha,precision,seconds,result,state,updated',
        'idx_jobs_preview_pending',
        "state='done' AND preview_done=0 AND media_sha IS NOT NULL",
        "state='done' AND media_sha IS NOT NULL AND COALESCE(precision,'quantized')!='image-bf16'",
        limit=limit, cursor=cursor,
    )


def fetch_pending_thumbs(data_dir, db, limit=32, cursor=None):
    """Fetch done jobs needing thumbnails/strip via idx_jobs_thumbs_pending (O(1) when caught up)."""
    return _fetch_pending_paged(
        data_dir, db,
        'rowid,id,media_sha,precision,seconds,result,state,updated,preview_done',
        'idx_jobs_thumbs_pending',
        "state='done' AND thumbs_done=0 AND media_sha IS NOT NULL",
        "state='done' AND media_sha IS NOT NULL",
        limit=limit, cursor=cursor,
        fallback_cols='rowid,id,media_sha,precision,seconds,result,state,updated,0 AS preview_done',
    )


def mark_jobs_media_done(db, preview_ids=None, thumbs_ids=None):
    if db is None:
        return
    p_ids = list(dict.fromkeys(preview_ids or ()))
    t_ids = list(dict.fromkeys(thumbs_ids or ()))
    if not p_ids and not t_ids:
        return
    try:
        with db() as c:
            if p_ids:
                c.executemany('UPDATE jobs SET preview_done=1 WHERE id=?', [(j,) for j in p_ids])
            if t_ids:
                c.executemany('UPDATE jobs SET thumbs_done=1 WHERE id=?', [(j,) for j in t_ids])
    except Exception:
        pass
