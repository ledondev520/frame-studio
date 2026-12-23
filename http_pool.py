"""Thread-safe stdlib HTTP/HTTPS Keep-Alive connection pool (zero external deps, no redirects).

Replaces per-request urllib.request.urlopen() (which forces `Connection: close` and a fresh
DNS+TCP+TLS handshake on every call) while preserving 100% compatibility with:
- urllib.error.HTTPError / URLError / TimeoutError exception contracts
- No-redirect security invariant (3xx raises HTTPError, never replays auth headers)
- Streaming request bodies (ChunkedBytesBody / StreamingMultipartBody) and SSE responses
- unittest.mock.patch('urllib.request.urlopen', ...) test hooks
"""
from collections import deque
import http.client
import io
import os
import socket
import ssl
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

_ORIG_URLOPEN = urllib.request.urlopen
_CHUNK_SIZE = 65536
_MAX_ERR_READ = 1024 * 1024
_DEFAULT_IDLE_TTL = 45.0
_DEFAULT_MAX_PER_HOST = 16
_DEFAULT_MAX_HOSTS = 64

_SSL_LOCK = threading.Lock()
_SSL_CTX = None


def _ssl_context():
    global _SSL_CTX
    if _SSL_CTX is None:
        with _SSL_LOCK:
            if _SSL_CTX is None:
                _SSL_CTX = ssl.create_default_context()
    return _SSL_CTX


def _should_keep_alive(resp):
    conn_hdr = (resp.getheader('Connection') or '').lower()
    if 'close' in conn_hdr:
        return False
    if resp.version == 10 and 'keep-alive' not in conn_hdr:
        return False
    return True


def _close_quiet(obj):
    try:
        obj.close()
    except Exception:
        pass


class PooledResponse:
    """File-like HTTP response wrapper that returns healthy Keep-Alive connections to the pool."""

    def __init__(self, pool, key, conn, resp, url):
        self._pool = pool
        self._key = key
        self._conn = conn
        self._resp = resp
        self._url = url
        self._closed = False
        self._eof = False
        self._keep_alive = _should_keep_alive(resp)
        self.status = resp.status
        self.code = resp.status
        self.reason = resp.reason
        self.headers = resp.msg

    def geturl(self):
        return self._url

    def getheader(self, name, default=None):
        return self._resp.getheader(name, default)

    def read(self, amt=None):
        if self._closed:
            return b''
        data = self._resp.read() if amt is None or amt < 0 else self._resp.read(amt)
        if amt is None or amt < 0 or not data or self._resp.isclosed():
            self._eof = True
        return data

    def readline(self, limit=-1):
        if self._closed:
            return b''
        line = self._resp.readline() if limit is None or limit < 0 else self._resp.readline(limit)
        if not line or self._resp.isclosed():
            self._eof = True
        return line

    def __iter__(self):
        while not self._closed:
            line = self.readline()
            if not line:
                break
            yield line

    def close(self):
        if self._closed:
            return
        self._closed = True
        conn, resp, pool, key = self._conn, self._resp, self._pool, self._key
        self._conn = None
        self._resp = None
        if conn is None or resp is None:
            return
        reusable = (
            self._keep_alive
            and (self._eof or resp.isclosed())
            and not getattr(resp, 'will_close', True)
            and getattr(conn, 'sock', None) is not None
        )
        if reusable:
            _close_quiet(resp)
            pool._release(key, conn)
        else:
            _close_quiet(resp)
            _close_quiet(conn)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is not None:
            self._eof = False
        self.close()
        return False

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass


class KeepAlivePool:
    """Bounded per-host HTTP/HTTPS Keep-Alive connection pool."""

    def __init__(self, *, max_per_host=_DEFAULT_MAX_PER_HOST, idle_ttl=_DEFAULT_IDLE_TTL, max_hosts=_DEFAULT_MAX_HOSTS):
        self._max_per_host = max(1, int(max_per_host))
        self._idle_ttl = max(1.0, float(idle_ttl))
        self._max_hosts = max(4, int(max_hosts))
        self._lock = threading.Lock()
        self._buckets = {}
        self._created = 0
        self._reused = 0
        self._retries = 0

    def stats(self):
        with self._lock:
            idle = sum(len(q) for q in self._buckets.values())
            return {
                'created': self._created,
                'reused': self._reused,
                'retries': self._retries,
                'idle': idle,
                'hosts': len(self._buckets),
            }

    def reset_stats(self):
        with self._lock:
            self._created = self._reused = self._retries = 0

    def clear(self):
        with self._lock:
            conns = [c for q in self._buckets.values() for c, _ in q]
            self._buckets.clear()
        for c in conns:
            _close_quiet(c)

    def _acquire(self, key, timeout):
        now = time.monotonic()
        stale = []
        picked = None
        with self._lock:
            q = self._buckets.get(key)
            if q:
                while q:
                    conn, ts = q.pop()
                    if (now - ts) > self._idle_ttl or getattr(conn, 'sock', None) is None:
                        stale.append(conn)
                    else:
                        picked = conn
                        self._reused += 1
                        break
                if not q:
                    self._buckets.pop(key, None)
        for c in stale:
            _close_quiet(c)
        if picked is not None:
            picked.timeout = timeout
            try:
                if picked.sock is not None:
                    picked.sock.settimeout(timeout)
            except OSError:
                _close_quiet(picked)
                return self._new_conn(key, timeout), False
            return picked, True
        return self._new_conn(key, timeout), False

    def _new_conn(self, key, timeout):
        scheme, host, port = key
        with self._lock:
            self._created += 1
        if scheme == 'https':
            return http.client.HTTPSConnection(host, port, timeout=timeout, context=_ssl_context())
        return http.client.HTTPConnection(host, port, timeout=timeout)

    def _release(self, key, conn):
        if getattr(conn, 'sock', None) is None:
            _close_quiet(conn)
            return
        now = time.monotonic()
        dropped = []
        with self._lock:
            q = self._buckets.get(key)
            if q is None:
                while len(self._buckets) >= self._max_hosts:
                    old_k = next(iter(self._buckets))
                    dropped.extend(c for c, _ in self._buckets.pop(old_k))
                q = deque()
                self._buckets[key] = q
            while q and (now - q[0][1]) > self._idle_ttl:
                dropped.append(q.popleft()[0])
            if len(q) >= self._max_per_host:
                dropped.append(conn)
            else:
                q.append((conn, now))
        for c in dropped:
            _close_quiet(c)

    def _send_once(self, conn, method, target, headers, body, on_request_sent=None):
        conn.putrequest(method, target, skip_accept_encoding=True)
        has_cl = False
        has_conn = False
        has_ae = False
        for k, v in headers.items():
            kl = k.lower()
            if kl == 'content-length':
                has_cl = True
            elif kl == 'connection':
                has_conn = True
            elif kl == 'accept-encoding':
                has_ae = True
            conn.putheader(k, v)
        if not has_conn:
            conn.putheader('Connection', 'keep-alive')
        if not has_ae:
            conn.putheader('Accept-Encoding', 'identity')
        if body is not None and not has_cl:
            if isinstance(body, (bytes, bytearray, memoryview)):
                conn.putheader('Content-Length', str(len(body)))
            elif hasattr(body, '__len__'):
                conn.putheader('Content-Length', str(len(body)))
        conn.endheaders()
        if body is not None:
            if isinstance(body, (bytes, bytearray, memoryview)):
                if body:
                    conn.send(body)
            elif hasattr(body, 'read'):
                while True:
                    chunk = body.read(_CHUNK_SIZE)
                    if not chunk:
                        break
                    conn.send(chunk)
            else:
                conn.send(bytes(body))
        if on_request_sent is not None:
            on_request_sent()
        return conn.getresponse()

    def open(self, req_or_url, timeout=60, *, on_request_sent=None, allow_replay=True):
        """Execute an HTTP/HTTPS request using a pooled Keep-Alive connection."""
        if isinstance(req_or_url, urllib.request.Request):
            req = req_or_url
            url = req.full_url
            method = req.get_method()
            body = req.data
            headers = dict(req.header_items())
        else:
            url = str(req_or_url)
            method = 'GET'
            body = None
            headers = {}

        parts = urlsplit(url)
        scheme = (parts.scheme or 'http').lower()
        if scheme not in ('http', 'https'):
            if on_request_sent is not None:
                on_request_sent()
            return _ORIG_URLOPEN(req_or_url, timeout=timeout)
        host = parts.hostname
        if not host:
            raise urllib.error.URLError(f'invalid URL host: {url}')
        port = parts.port or (443 if scheme == 'https' else 80)
        target = parts.path or '/'
        if parts.query:
            target = f'{target}?{parts.query}'
        key = (scheme, host, port)

        can_replay = allow_replay and (
            body is None or isinstance(body, (bytes, bytearray, memoryview)) or hasattr(body, 'reset')
        )
        sent_fired = [False]

        def _fire_sent():
            if not sent_fired[0]:
                sent_fired[0] = True
                if on_request_sent is not None:
                    on_request_sent()

        for attempt in range(2):
            conn, was_reused = self._acquire(key, timeout)
            try:
                if attempt > 0 and body is not None and hasattr(body, 'reset'):
                    body.reset()
                resp = self._send_once(conn, method, target, headers, body, on_request_sent=_fire_sent)
            except (TimeoutError, socket.timeout):
                _close_quiet(conn)
                _fire_sent()
                raise TimeoutError('timed out')
            except (
                http.client.RemoteDisconnected,
                http.client.BadStatusLine,
                http.client.CannotSendRequest,
                http.client.ResponseNotReady,
                ConnectionResetError,
                BrokenPipeError,
                OSError,
            ) as exc:
                _close_quiet(conn)
                if was_reused and attempt == 0 and can_replay:
                    sent_fired[0] = False
                    with self._lock:
                        self._retries += 1
                    continue
                _fire_sent()
                raise urllib.error.URLError(exc) from exc
            except Exception as exc:
                _close_quiet(conn)
                _fire_sent()
                raise urllib.error.URLError(exc) from exc

            if resp.status >= 300:
                err_body = b''
                try:
                    err_body = resp.read(_MAX_ERR_READ + 1)
                except Exception:
                    err_body = b''
                keep = (
                    _should_keep_alive(resp)
                    and len(err_body) <= _MAX_ERR_READ
                    and resp.isclosed()
                    and not getattr(resp, 'will_close', True)
                )
                msg = resp.msg
                status, reason = resp.status, resp.reason
                _close_quiet(resp)
                if keep:
                    self._release(key, conn)
                else:
                    _close_quiet(conn)
                raise urllib.error.HTTPError(url, status, reason, msg, io.BytesIO(err_body[:_MAX_ERR_READ]))

            return PooledResponse(self, key, conn, resp, url)
        raise urllib.error.URLError('connection retry exhausted')


POOL = KeepAlivePool()


def _reset_after_fork():
    POOL._lock = threading.Lock()
    POOL._buckets = {}


if hasattr(os, 'register_at_fork'):
    os.register_at_fork(after_in_child=_reset_after_fork)


def urlopen(req_or_url, timeout=60, *, on_request_sent=None, allow_replay=True):
    """Pooled Keep-Alive urlopen with automatic passthrough when urllib.request.urlopen is monkeypatched."""
    if urllib.request.urlopen is not _ORIG_URLOPEN:
        try:
            return urllib.request.urlopen(req_or_url, timeout=timeout)
        finally:
            if on_request_sent is not None:
                on_request_sent()
    return POOL.open(req_or_url, timeout=timeout, on_request_sent=on_request_sent, allow_replay=allow_replay)


open_request = urlopen


class PooledOpener:
    """Drop-in opener object exposing .open(req, timeout=...) for openai_tools / imgapi."""

    def __init__(self, pool=None):
        self._pool = pool or POOL

    def open(self, req_or_url, timeout=60, *, on_request_sent=None):
        if urllib.request.urlopen is not _ORIG_URLOPEN:
            try:
                return urllib.request.urlopen(req_or_url, timeout=timeout)
            finally:
                if on_request_sent is not None:
                    on_request_sent()
        return self._pool.open(req_or_url, timeout=timeout, on_request_sent=on_request_sent)
