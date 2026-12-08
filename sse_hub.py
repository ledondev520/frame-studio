"""Non-blocking selectors-based SSE hub for GET /api/events (Contract A).

Zero threadpool threads held for idle SSE connections: a single daemon selector
loop handles heartbeats (: ping every 25s), write drains, EOF cleanup, in-process
rw_db commit broadcasts (<2ms), and cross-process WAL data_version detection (<150ms).
"""
import json
import os
import selectors
import socket
import sqlite3
import threading
import time

import db_runtime

PING_INTERVAL = 25.0
EXT_POLL_INTERVAL = 0.15
MAX_CLIENTS = 512
MAX_QUEUE_BYTES = 65536


class _SSEClient:
    __slots__ = ('sock', 'visitor', 'db_path', 'outbuf', 'last_tx', 'created', 'done_ev')

    def __init__(self, sock, visitor, db_path, now_m, done_ev=None):
        self.sock = sock
        self.visitor = visitor  # None = owner/admin, str = guest visitor digest
        self.db_path = db_path
        self.outbuf = bytearray()
        self.last_tx = now_m
        self.created = now_m
        self.done_ev = done_ev


class SSEHub:
    """Single-thread non-blocking SSE broadcaster with strict visitor/owner isolation."""

    def __init__(self, ping_interval=PING_INTERVAL, ext_poll_interval=EXT_POLL_INTERVAL):
        self._ping_interval = float(ping_interval)
        self._ext_poll_interval = float(ext_poll_interval)
        self._lock = threading.Lock()
        self._clients = {}       # fd -> _SSEClient
        self._sel = None
        self._wake_r = None
        self._wake_w = None
        self._thread = None
        self._stopping = False
        self._ext_probes = {}    # abs_db_path -> (last_dv, last_epoch, last_ts)
        self._seen_jobs = {}     # abs_db_path -> {job_id: (updated, state, progress, message)}
        self._pending_reg = []
        self._pending_events = []  # (reason, job_id, target_visitor, ts)
        self._pending_sync = []    # (abs_db_path, [job_id, ...])

    def _ensure_started_locked(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._stopping = False
        self._sel = selectors.DefaultSelector()
        r_sock, w_sock = socket.socketpair()
        r_sock.setblocking(False)
        w_sock.setblocking(False)
        self._wake_r = r_sock
        self._wake_w = w_sock
        self._sel.register(r_sock, selectors.EVENT_READ, data='wake')
        self._thread = threading.Thread(target=self._loop, name='sse-hub', daemon=True)
        self._thread.start()

    def _wake(self):
        w = self._wake_w
        if w is not None:
            try:
                w.send(b'1')
            except OSError:
                pass

    def client_count(self):
        with self._lock:
            return len(self._clients)

    def register(self, sock, visitor=None, db_path=None, done_ev=None):
        """Take ownership of an already-responded HTTP socket (ready frame already sent)."""
        abs_db = os.path.abspath(str(db_path)) if db_path else ''
        try:
            sock.setblocking(False)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            if done_ev is not None:
                done_ev.set()
            try:
                sock.close()
            except OSError:
                pass
            return False
        client = _SSEClient(sock, visitor, abs_db, time.monotonic(), done_ev=done_ev)
        with self._lock:
            self._ensure_started_locked()
            self._pending_reg.append(client)
        self._wake()
        return True

    def publish(self, reason='state', job_id='', visitor='__all__', ts=None):
        """Queue a scoped SSE state event (non-blocking, safe from any thread)."""
        now_t = int(time.time() if ts is None else ts)
        with self._lock:
            if not self._clients and not self._pending_reg:
                return 0
            self._pending_events.append((str(reason or 'state'), str(job_id or ''), visitor, now_t))
        self._wake()
        return 1

    def on_db_write(self, abs_path, hints):
        """db_runtime rw_db() commit callback -> instant in-process SSE fanout."""
        with self._lock:
            if not self._clients and not self._pending_reg:
                return
            now_t = int(time.time())
            jids = []
            for reason, job_id, target_vis in hints:
                self._pending_events.append((reason, job_id, target_vis, now_t))
                if job_id:
                    jids.append(job_id)
            if jids:
                self._pending_sync.append((abs_path, jids))
        self._wake()

    def close_all(self):
        """Close all SSE connections and stop the selector thread cleanly (for SIGTERM/tests)."""
        with self._lock:
            self._stopping = True
            pending = list(self._pending_reg)
            self._pending_reg.clear()
            self._pending_events.clear()
            self._pending_sync.clear()
            t = self._thread
        for cl in pending:
            try:
                cl.sock.close()
            except OSError:
                pass
        self._wake()
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=2.0)

    def _drop_client(self, cl):
        fd = cl.sock.fileno()
        try:
            self._sel.unregister(cl.sock)
        except Exception:
            pass
        with self._lock:
            self._clients.pop(fd, None)
        try:
            cl.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            cl.sock.close()
        except OSError:
            pass
        if cl.done_ev is not None:
            cl.done_ev.set()

    def _enqueue(self, cl, frame_bytes):
        if len(cl.outbuf) + len(frame_bytes) > MAX_QUEUE_BYTES:
            self._drop_client(cl)
            return
        was_empty = not cl.outbuf
        cl.outbuf.extend(frame_bytes)
        if was_empty:
            try:
                self._sel.modify(cl.sock, selectors.EVENT_READ | selectors.EVENT_WRITE, data=cl)
            except Exception:
                self._drop_client(cl)

    def _matches(self, client_vis, target_vis):
        if client_vis is None:
            return True  # Owner/admin sees all events
        if target_vis == '__all__':
            return True
        if target_vis in (None, '__owner__'):
            return False
        return client_vis == target_vis

    def _init_probe_for_db(self, dbp, now_t):
        if not dbp or dbp in self._ext_probes or not os.path.exists(dbp):
            return
        ver = db_runtime.STATE_CACHE.version(dbp)
        self._ext_probes[dbp] = (ver[1], ver[2], now_t)
        seen = self._seen_jobs.setdefault(dbp, {})
        try:
            with db_runtime.ro_db(dbp, timeout=0.5) as c:
                rows = c.execute(
                    'SELECT id, updated, state, progress, message FROM jobs ORDER BY updated DESC LIMIT 64'
                ).fetchall()
            for r in rows:
                seen[r['id']] = (r['updated'], r['state'], r['progress'], r['message'])
        except sqlite3.Error:
            pass

    def _sync_inproc_jobs(self, syncs):
        by_db = {}
        for dbp, jids in syncs:
            by_db.setdefault(dbp, set()).update(jids)
        for dbp, jid_set in by_db.items():
            if not jid_set or not os.path.exists(dbp):
                continue
            seen = self._seen_jobs.setdefault(dbp, {})
            jlist = list(jid_set)[:64]
            ph = ','.join('?' for _ in jlist)
            try:
                with db_runtime.ro_db(dbp, timeout=0.5) as c:
                    rows = c.execute(
                        f'SELECT id, updated, state, progress, message FROM jobs WHERE id IN ({ph})',
                        jlist,
                    ).fetchall()
                for r in rows:
                    seen[r['id']] = (r['updated'], r['state'], r['progress'], r['message'])
            except sqlite3.Error:
                pass

    def _drain_pending(self, now_m):
        with self._lock:
            regs = self._pending_reg
            self._pending_reg = []
            evs = self._pending_events
            self._pending_events = []
            syncs = self._pending_sync
            self._pending_sync = []
        now_t = int(time.time())
        for cl in regs:
            try:
                fd = cl.sock.fileno()
                if fd < 0:
                    continue
                with self._lock:
                    if len(self._clients) >= MAX_CLIENTS:
                        oldest = min(self._clients.values(), key=lambda x: x.created)
                        self._clients.pop(oldest.sock.fileno(), None)
                    else:
                        oldest = None
                    self._clients[fd] = cl
                if oldest is not None:
                    self._drop_client(oldest)
                self._sel.register(cl.sock, selectors.EVENT_READ, data=cl)
                self._init_probe_for_db(cl.db_path, now_t)
            except Exception:
                self._drop_client(cl)

        if syncs:
            self._sync_inproc_jobs(syncs)

        if evs:
            with self._lock:
                cur_clients = list(self._clients.values())
            for reason, job_id, target_vis, ts in evs:
                payload = json.dumps({'reason': reason, 'job_id': job_id, 'ts': ts}, ensure_ascii=False, separators=(',', ':'))
                frame = f'event: state\ndata: {payload}\n\n'.encode('utf-8')
                for cl in cur_clients:
                    if self._matches(cl.visitor, target_vis):
                        self._enqueue(cl, frame)

    def _poll_external_writes(self, now_t):
        with self._lock:
            db_paths = {cl.db_path for cl in self._clients.values() if cl.db_path}
        for dbp in db_paths:
            if not os.path.exists(dbp):
                continue
            ver = db_runtime.STATE_CACHE.version(dbp)
            dv, epoch = ver[1], ver[2]
            prev = self._ext_probes.get(dbp)
            if prev is None:
                self._init_probe_for_db(dbp, now_t)
                continue
            prev_dv, prev_epoch, prev_ts = prev
            if dv <= 0 or dv == prev_dv:
                if epoch != prev_epoch:
                    self._ext_probes[dbp] = (dv, epoch, prev_ts)
                continue
            since_ts = max(0, prev_ts - 2)
            self._ext_probes[dbp] = (dv, epoch, now_t)
            # Identify genuinely changed job rows so guest isolation and dedup are strictly preserved.
            targets = []
            seen = self._seen_jobs.setdefault(dbp, {})
            try:
                with db_runtime.ro_db(dbp, timeout=1.0) as c:
                    rows = c.execute(
                        'SELECT id, visitor, updated, state, progress, message FROM jobs WHERE updated>=? ORDER BY updated DESC LIMIT 32',
                        (since_ts,),
                    ).fetchall()
                for r in rows:
                    sig = (r['updated'], r['state'], r['progress'], r['message'])
                    if seen.get(r['id']) != sig:
                        seen[r['id']] = sig
                        targets.append(('job_update', r['id'], r['visitor'] if r['visitor'] else '__owner__'))
                if len(seen) > 256:
                    keep = sorted(seen.items(), key=lambda kv: kv[1][0], reverse=True)[:128]
                    self._seen_jobs[dbp] = dict(keep)
            except sqlite3.Error:
                pass
            if not targets and epoch == prev_epoch:
                targets.append(('external_update', '', '__owner__'))
            if not targets:
                continue
            with self._lock:
                cur_clients = [cl for cl in self._clients.values() if cl.db_path == dbp]
            for reason, job_id, target_vis in targets:
                payload = json.dumps({'reason': reason, 'job_id': job_id, 'ts': now_t}, ensure_ascii=False, separators=(',', ':'))
                frame = f'event: state\ndata: {payload}\n\n'.encode('utf-8')
                for cl in cur_clients:
                    if self._matches(cl.visitor, target_vis):
                        self._enqueue(cl, frame)

    def _loop(self):
        last_ext = time.monotonic()
        try:
            while True:
                now_m = time.monotonic()
                self._drain_pending(now_m)
                with self._lock:
                    stopping = self._stopping
                    cur_clients = list(self._clients.values())
                if stopping:
                    break
                if cur_clients and (now_m - last_ext) >= self._ext_poll_interval:
                    last_ext = now_m
                    self._poll_external_writes(int(time.time()))
                # Send periodic : ping keepalive frames
                for cl in cur_clients:
                    if (now_m - cl.last_tx) >= self._ping_interval:
                        cl.last_tx = now_m
                        self._enqueue(cl, b': ping\n\n')
                timeout = self._ext_poll_interval if cur_clients else 1.0
                try:
                    events = self._sel.select(timeout=timeout)
                except OSError:
                    break
                for key, mask in events:
                    if key.data == 'wake':
                        while True:
                            try:
                                if not self._wake_r.recv(256):
                                    break
                            except OSError:
                                break
                        continue
                    cl = key.data
                    if mask & selectors.EVENT_READ:
                        try:
                            data = cl.sock.recv(64)
                            if not data:
                                self._drop_client(cl)
                                continue
                        except BlockingIOError:
                            pass
                        except OSError:
                            self._drop_client(cl)
                            continue
                    if mask & selectors.EVENT_WRITE and cl.outbuf:
                        try:
                            sent = cl.sock.send(cl.outbuf)
                            if sent <= 0:
                                self._drop_client(cl)
                                continue
                            del cl.outbuf[:sent]
                            cl.last_tx = time.monotonic()
                            if not cl.outbuf:
                                self._sel.modify(cl.sock, selectors.EVENT_READ, data=cl)
                        except BlockingIOError:
                            pass
                        except OSError:
                            self._drop_client(cl)
        finally:
            with self._lock:
                all_c = list(self._clients.values())
                self._clients.clear()
                self._ext_probes.clear()
                self._seen_jobs.clear()
            for cl in all_c:
                self._drop_client(cl)
            for s in (self._wake_r, self._wake_w):
                if s is not None:
                    try:
                        s.close()
                    except OSError:
                        pass
            if self._sel is not None:
                try:
                    self._sel.close()
                except Exception:
                    pass
            with self._lock:
                self._wake_r = None
                self._wake_w = None
                self._sel = None
                self._thread = None


HUB = SSEHub()
db_runtime.register_write_listener(HUB.on_db_write)


def handle_events(h, cookie_attr, srv):
    """Handle GET /api/events: auth via existing Cookie/Auth, emit ready event, hand socket to SSEHub."""
    extra_hdr = None
    with srv.ro_db() as c:
        try:
            visitor = h.visitor(c)
        except srv.Problem:
            new_tok = srv.secrets.token_hex(32)
            visitor = srv.digest(new_tok)
            extra_hdr = {'Set-Cookie': f'h3_vid={new_tok}; Max-Age=15552000' + cookie_attr}
    now_t = srv.now()
    ready_frame = f'event: ready\ndata: {{"ts":{now_t}}}\n\n'.encode('ascii')
    try:
        h.send_response(200)
        h.send_header('Content-Type', 'text/event-stream; charset=utf-8')
        h.send_header('Cache-Control', 'no-cache')
        h.send_header('X-Accel-Buffering', 'no')
        h.send_header('X-Content-Type-Options', 'nosniff')
        h.send_header('Connection', 'close')
        if extra_hdr:
            for k, v in extra_hdr.items():
                h.send_header(k, v)
        h.end_headers()
        if h.command == 'HEAD':
            h.close_connection = True
            return
        h.wfile.write(ready_frame)
        h.wfile.flush()
    except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError):
        h.close_connection = True
        return

    dbp = srv._db_path() if hasattr(srv, '_db_path') else (srv.DATA / 'studio.sqlite')
    if getattr(h.server, '_supports_socket_handoff', False):
        # Detach raw socket to non-blocking selectors hub; return HTTP worker thread immediately.
        h._detached = True
        h.close_connection = True
        HUB.register(h.connection, visitor=visitor, db_path=dbp)
    else:
        # Fallback for unit tests using raw stdlib ThreadingHTTPServer (which closes socket on return).
        h.close_connection = True
        done_ev = threading.Event()
        if HUB.register(h.connection, visitor=visitor, db_path=dbp, done_ev=done_ev):
            done_ev.wait()
