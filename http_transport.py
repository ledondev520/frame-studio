"""Selectors-multiplexed Keep-Alive StudioHTTPServer (zero-thread idle sockets, SSE handoff) & Gzip response helpers."""
import array
import gzip
import os
import selectors
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer

import db_runtime
import sse_hub

GZIP_MIN_BYTES = 1024
LISTENER_NAME = 'h3-studio-http'
_COMPRESSIBLE_TYPES = (
    'application/json',
    'application/javascript',
    'application/manifest+json',
    'text/',
    'image/svg+xml',
)


def is_compressible_type(ctype):
    ct = (ctype or '').split(';', 1)[0].strip().lower()
    return any(ct.startswith(p) for p in _COMPRESSIBLE_TYPES)


def accepts_gzip(headers):
    return 'gzip' in (headers.get('Accept-Encoding') or '').lower()


def maybe_gzip_response(blob, ctype, headers, extra_hdr=None, gz_blob=None):
    """Return (out_bytes, extra_headers_dict) transparently gzipping compressible >=1KB responses."""
    hdrs = dict(extra_hdr or {})
    if any(k.lower() == 'content-encoding' for k in hdrs):
        return blob, hdrs
    if not is_compressible_type(ctype) or len(blob) < GZIP_MIN_BYTES:
        return blob, hdrs
    if not accepts_gzip(headers):
        return blob, hdrs
    comp = gz_blob if gz_blob is not None else gzip.compress(blob, compresslevel=5, mtime=0)
    if len(comp) >= len(blob):
        return blob, hdrs
    hdrs['Content-Encoding'] = 'gzip'
    existing_vary = hdrs.get('Vary', '')
    if 'accept-encoding' not in existing_vary.lower():
        hdrs['Vary'] = (existing_vary + ', Accept-Encoding').lstrip(', ')
    return comp, hdrs


def handle_one_or_pipelined(handler):
    """Execute one HTTP request (plus any already-buffered pipelined requests) without blocking on idle Keep-Alive."""
    handler.close_connection = True
    handler._detached = False
    handler.handle_one_request()
    while not handler.close_connection and not handler._detached:
        # Check whether rfile already buffered pipelined bytes or peer sent EOF, without blocking.
        try:
            handler.connection.setblocking(False)
            peeked = handler.rfile.peek(1)
        except BlockingIOError:
            peeked = b''
        except OSError:
            handler.close_connection = True
            break
        if peeked:
            try:
                handler.connection.settimeout(65)
            except OSError:
                handler.close_connection = True
                break
            handler.handle_one_request()
            continue
        # rfile internal buffer is empty; distinguish idle EAGAIN from closed EOF via MSG_PEEK.
        try:
            probe = handler.connection.recv(1, socket.MSG_PEEK)
            if not probe:
                handler.close_connection = True
                break
            # Data arrived right between peek() and recv(): handle immediately.
            handler.connection.settimeout(65)
            handler.handle_one_request()
            continue
        except BlockingIOError:
            # Truly idle HTTP/1.1 Keep-Alive socket with 0 unread bytes in rfile!
            break
        except OSError:
            handler.close_connection = True
            break


def _inherited_listener(address):
    """Adopt only the loopback listener that this service stored on its last run."""
    if (os.environ.get('LISTEN_PID') != str(os.getpid())
            or os.environ.get('LISTEN_FDS') != '1'
            or os.environ.get('LISTEN_FDNAMES') != LISTENER_NAME):
        return None
    listener = socket.socket(fileno=3)
    if (listener.family != socket.AF_INET or listener.type != socket.SOCK_STREAM
            or listener.getsockname() != address or address[0] != '127.0.0.1'):
        listener.close()
        raise RuntimeError('Unexpected studio listener')
    listener.set_inheritable(False)
    for name in ('LISTEN_FDS', 'LISTEN_PID', 'LISTEN_FDNAMES'):
        os.environ.pop(name, None)
    return listener


def _store_listener(listener):
    # systemd retains the listening queue across a restart. No connected
    # client sockets, request bodies or application state are transferred.
    path = os.environ.get('NOTIFY_SOCKET', '')
    if not path.startswith(('/', '@')) or listener.getsockname()[0] != '127.0.0.1':
        return
    if path.startswith('@'):
        path = '\0' + path[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as notify:
            notify.connect(path)
            notify.sendmsg([f'FDSTORE=1\nFDNAME={LISTENER_NAME}'.encode()],
                           [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array('i', [listener.fileno()]))])
    except OSError as exc:
        print('Studio listener handoff unavailable:', type(exc).__name__, flush=True)


class StudioHTTPServer(ThreadingHTTPServer):
    """Bounded worker pool with selectors-managed idle Keep-Alive sockets (eliminates 65s threadpool starvation)."""

    daemon_threads = True
    request_queue_size = 256
    _selector_keepalive = True
    _supports_socket_handoff = True

    def server_bind(self):
        listener = _inherited_listener(self.server_address)
        if listener is None:
            return super().server_bind()
        self.socket.close()
        self.socket = listener
        self.server_name, self.server_port = listener.getsockname()

    def server_activate(self):
        super().server_activate()
        _store_listener(self.socket)

    def __init__(self, *args, **kw):
        super().__init__(*args, **kw)
        self._workers = max(1, int(os.environ.get('H3_HTTP_WORKERS', '64')))
        self._keepalive_timeout = float(os.environ.get('H3_KEEPALIVE_TIMEOUT', '65'))
        self._max_idle_conns = max(64, int(os.environ.get('H3_MAX_IDLE_CONNS', '2048')))
        self._pool = ThreadPoolExecutor(max_workers=self._workers, thread_name_prefix='http-w')
        self._stopping = threading.Event()
        self._idle_lock = threading.Lock()
        self._idle_conns = {}    # sock -> (client_address, deadline_mono)
        self._pending_park = []  # (sock, client_address, deadline_mono)
        self._sel = selectors.DefaultSelector()
        r_sock, w_sock = socket.socketpair()
        r_sock.setblocking(False)
        w_sock.setblocking(False)
        self._wake_r = r_sock
        self._wake_w = w_sock
        self._sel.register(r_sock, selectors.EVENT_READ, data='wake')
        self._idle_thread = threading.Thread(target=self._idle_loop, name='http-idle-sel', daemon=True)
        self._idle_thread.start()

    def _wake_idle(self):
        w = self._wake_w
        if w is not None:
            try:
                w.send(b'1')
            except OSError:
                pass

    def _mark_idle(self, sock, idle):
        # Backwards-compat hook for Handler.handle_one_request / parse_request (no-op under selector multiplexing).
        pass

    def _park_idle(self, sock, client_address):
        if self._stopping.is_set():
            self.shutdown_request(sock)
            return
        try:
            sock.setblocking(False)
        except OSError:
            self.shutdown_request(sock)
            return
        deadline = time.monotonic() + self._keepalive_timeout
        with self._idle_lock:
            if self._stopping.is_set():
                close_now = True
            else:
                self._pending_park.append((sock, client_address, deadline))
                close_now = False
        if close_now:
            self.shutdown_request(sock)
        else:
            self._wake_idle()

    def _close_sock_quiet(self, sock):
        try:
            self._sel.unregister(sock)
        except Exception:
            pass
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            sock.close()
        except OSError:
            pass

    def _idle_loop(self):
        try:
            while not self._stopping.is_set():
                with self._idle_lock:
                    to_park = self._pending_park
                    self._pending_park = []
                for sock, addr, deadline in to_park:
                    if self._stopping.is_set():
                        self._close_sock_quiet(sock)
                        continue
                    try:
                        if len(self._idle_conns) >= self._max_idle_conns:
                            oldest = min(self._idle_conns.items(), key=lambda kv: kv[1][1])[0]
                            self._idle_conns.pop(oldest, None)
                            self._close_sock_quiet(oldest)
                        self._sel.register(sock, selectors.EVENT_READ, data=(sock, addr))
                        self._idle_conns[sock] = (addr, deadline)
                    except Exception:
                        self._close_sock_quiet(sock)

                try:
                    events = self._sel.select(timeout=0.5)
                except OSError:
                    break
                if self._stopping.is_set():
                    break
                for key, _ in events:
                    if key.data == 'wake':
                        while True:
                            try:
                                if not self._wake_r.recv(256):
                                    break
                            except OSError:
                                break
                        continue
                    sock, addr = key.data
                    try:
                        self._sel.unregister(sock)
                    except Exception:
                        pass
                    self._idle_conns.pop(sock, None)
                    # Check for clean peer EOF before spending a worker thread.
                    try:
                        peek = sock.recv(1, socket.MSG_PEEK)
                        if not peek:
                            self._close_sock_quiet(sock)
                            continue
                    except BlockingIOError:
                        # Spurious wakeup; re-park.
                        self._park_idle(sock, addr)
                        continue
                    except OSError:
                        self._close_sock_quiet(sock)
                        continue
                    try:
                        sock.setblocking(True)
                    except OSError:
                        self._close_sock_quiet(sock)
                        continue
                    self._submit_one(sock, addr)

                # Expire timed-out idle Keep-Alive sockets.
                now_m = time.monotonic()
                expired = [s for s, (_, dl) in self._idle_conns.items() if now_m >= dl]
                for s in expired:
                    self._idle_conns.pop(s, None)
                    self._close_sock_quiet(s)
        finally:
            self._close_idle()

    def _close_idle(self):
        with self._idle_lock:
            pending = list(self._pending_park)
            self._pending_park.clear()
        for sock, _, _ in pending:
            self._close_sock_quiet(sock)
        for sock in list(self._idle_conns.keys()):
            self._idle_conns.pop(sock, None)
            self._close_sock_quiet(sock)

    def _run_one_request(self, request, client_address):
        handler = None
        try:
            handler = self.RequestHandlerClass(request, client_address, self)
        except Exception:
            try:
                self.handle_error(request, client_address)
            except Exception:
                pass
            self.shutdown_request(request)
            return
        if getattr(handler, '_detached', False):
            return  # Socket handed off to SSEHub
        if handler.close_connection or self._stopping.is_set():
            self.shutdown_request(request)
        else:
            self._park_idle(request, client_address)

    def _submit_one(self, request, client_address):
        pool = self._pool
        if pool is None or self._stopping.is_set():
            self.shutdown_request(request)
            return
        try:
            pool.submit(self._run_one_request, request, client_address)
        except RuntimeError:
            self.shutdown_request(request)

    def process_request(self, request, client_address):
        try:
            request.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass
        self._submit_one(request, client_address)

    def idle_count(self):
        with self._idle_lock:
            return len(self._idle_conns) + len(self._pending_park)

    def shutdown(self):
        self._stopping.set()
        sse_hub.HUB.close_all()
        self._wake_idle()
        super().shutdown()

    def server_close(self):
        # TCPServer can call this while __init__ is still binding the port.
        if not hasattr(self, '_stopping'):
            return super().server_close()
        self._stopping.set()
        sse_hub.HUB.close_all()
        self._wake_idle()
        t = getattr(self, '_idle_thread', None)
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=2.0)
        self._close_idle()
        for s in (self._wake_r, self._wake_w):
            if s is not None:
                try:
                    s.close()
                except OSError:
                    pass
        self._wake_r = self._wake_w = None
        if self._sel is not None:
            try:
                self._sel.close()
            except Exception:
                pass
            self._sel = None
        super().server_close()
        pool = getattr(self, '_pool', None)
        if pool is not None:
            self._pool = None
            pool.shutdown(wait=True, cancel_futures=True)
        db_runtime.close_thread_connections()
