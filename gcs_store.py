"""Minimal Google Cloud Storage V4 Signed URL client (stdlib + cryptography only)."""
import collections
import datetime
import hashlib
import http.client
import json
import os
import queue
import re
import threading
import time
import urllib.parse
from pathlib import Path

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

DEFAULT_KEYS = Path(os.environ.get('STUDIO_KEYS', '/etc/h3-studio'))
_KEY_LOCK = threading.Lock()
_KEY_CACHE = {'path': None, 'mtime': None, 'email': None, 'key': None}
_CFG_LOCK = threading.Lock()
_CFG_CACHE = {}
_CFG_TTL = 5.0
_SIGN_LOCK = threading.Lock()
_SIGN_CACHE = collections.OrderedDict()
_SIGN_MAX = 2048
_POOL_LOCK = threading.Lock()
_CONN_POOLS = {}
_CONN_MAX_IDLE = 45.0
_CONN_POOL_SIZE = 16
_BUCKET_RE = re.compile(r'^[a-z0-9][a-z0-9._-]{1,61}[a-z0-9]$')
_OBJ_RE = re.compile(r'^[A-Za-z0-9._/-]{1,512}$')


def _dir_sig(base_dir):
    try:
        st = os.stat(base_dir)
        return (st.st_mtime_ns, st.st_ctime_ns, st.st_size)
    except OSError:
        return None


def _resolve_cfg(keys=None):
    base = Path(keys or DEFAULT_KEYS)
    env_b = os.environ.get('H3_GCS_BUCKET', '').strip()
    env_sa = os.environ.get('H3_GCS_SA_FILE', '').strip()
    dsig = _dir_sig(base)
    ckey = (str(base), env_b, env_sa)
    now_m = time.monotonic()
    with _CFG_LOCK:
        hit = _CFG_CACHE.get(ckey)
        if hit is not None and hit[0] == dsig and now_m < hit[1]:
            return hit[2], hit[3]
    val = env_b
    if not val:
        p = base / 'gcs-bucket'
        if p.is_file():
            try:
                val = p.read_text().strip()
            except OSError:
                val = ''
    bname = val if _BUCKET_RE.fullmatch(val) else ''
    sa = Path(env_sa) if env_sa else (base / 'gcs-sa.json')
    sa_ok = sa if sa.is_file() else None
    with _CFG_LOCK:
        if len(_CFG_CACHE) >= 32:
            _CFG_CACHE.clear()
        _CFG_CACHE[ckey] = (dsig, now_m + _CFG_TTL, bname, sa_ok)
    return bname, sa_ok


def bucket_name(keys=None):
    return _resolve_cfg(keys)[0]


def sa_path(keys=None):
    return _resolve_cfg(keys)[1]


def enabled(keys=None):
    bname, sa = _resolve_cfg(keys)
    return bool(bname and sa)


def clear_caches():
    with _CFG_LOCK:
        _CFG_CACHE.clear()
    with _SIGN_LOCK:
        _SIGN_CACHE.clear()


def _credentials(keys=None):
    p = sa_path(keys)
    if p is None:
        raise RuntimeError('GCS service account key not configured')
    mtime = p.stat().st_mtime
    p_str = str(p)
    with _KEY_LOCK:
        if _KEY_CACHE['path'] == p_str and _KEY_CACHE['mtime'] == mtime and _KEY_CACHE['key'] is not None:
            return _KEY_CACHE['email'], _KEY_CACHE['key']
        data = json.loads(p.read_text())
        email = data['client_email'].strip()
        key = serialization.load_pem_private_key(data['private_key'].encode(), password=None)
        _KEY_CACHE.update(path=p_str, mtime=mtime, email=email, key=key)
    with _SIGN_LOCK:
        _SIGN_CACHE.clear()
    return email, key


def _encode_path(obj):
    if not _OBJ_RE.fullmatch(obj) or '..' in obj.split('/') or obj.startswith('/'):
        raise ValueError('Invalid GCS object name')
    return '/'.join(urllib.parse.quote(seg, safe='') for seg in obj.split('/'))


def parse_uri(uri):
    if not isinstance(uri, str) or not uri.startswith('gcs://'):
        return None
    rest = uri[6:]
    b, sep, obj = rest.partition('/')
    if not sep or not _BUCKET_RE.fullmatch(b) or not _OBJ_RE.fullmatch(obj) or '..' in obj.split('/'):
        return None
    return b, obj


def _sign_bucket_step(expires):
    if expires >= 1800:
        return 900
    if expires >= 240:
        return min(300, max(60, expires // 4))
    return 0


def sign_url(object_name, method='GET', expires=3600, content_type=None, disposition=None,
             bucket=None, keys=None, now=None):
    b = bucket or bucket_name(keys)
    if not b or not _BUCKET_RE.fullmatch(b):
        raise RuntimeError('GCS bucket not configured')
    email, key = _credentials(keys)
    expires = max(60, min(604800, int(expires)))
    meth = method.upper()
    cache_key = None
    if now is not None:
        ts = now
    else:
        step = _sign_bucket_step(expires)
        if step > 0:
            bucket_epoch = (int(time.time()) // step) * step
            cache_key = (b, object_name, meth, expires, content_type or '', disposition or '', bucket_epoch, email, id(key))
            with _SIGN_LOCK:
                hit = _SIGN_CACHE.get(cache_key)
                if hit is not None:
                    _SIGN_CACHE.move_to_end(cache_key)
                    return hit
            ts = datetime.datetime.fromtimestamp(bucket_epoch, datetime.timezone.utc)
        else:
            ts = datetime.datetime.now(datetime.timezone.utc)

    datestamp = ts.strftime('%Y%m%d')
    amz_date = ts.strftime('%Y%m%dT%H%M%SZ')
    scope = f'{datestamp}/auto/storage/goog4_request'

    headers = {'host': 'storage.googleapis.com'}
    if content_type:
        headers['content-type'] = content_type
    signed_headers = ';'.join(sorted(headers))
    canonical_headers = ''.join(f'{k}:{headers[k]}\n' for k in sorted(headers))

    query = {
        'X-Goog-Algorithm': 'GOOG4-RSA-SHA256',
        'X-Goog-Credential': f'{email}/{scope}',
        'X-Goog-Date': amz_date,
        'X-Goog-Expires': str(expires),
        'X-Goog-SignedHeaders': signed_headers,
    }
    if disposition and meth == 'GET':
        query['response-content-disposition'] = disposition
    canonical_query = '&'.join(
        f'{urllib.parse.quote(k, safe="")}={urllib.parse.quote(v, safe="")}'
        for k, v in sorted(query.items())
    )
    canonical_uri = f'/{b}/{_encode_path(object_name)}'
    canonical_request = '\n'.join([
        meth,
        canonical_uri,
        canonical_query,
        canonical_headers,
        signed_headers,
        'UNSIGNED-PAYLOAD',
    ])
    req_hash = hashlib.sha256(canonical_request.encode()).hexdigest()
    string_to_sign = '\n'.join(['GOOG4-RSA-SHA256', amz_date, scope, req_hash])
    sig = key.sign(string_to_sign.encode(), padding.PKCS1v15(), hashes.SHA256()).hex()
    out = f'https://storage.googleapis.com{canonical_uri}?{canonical_query}&X-Goog-Signature={sig}'
    if cache_key is not None:
        with _SIGN_LOCK:
            _SIGN_CACHE[cache_key] = out
            _SIGN_CACHE.move_to_end(cache_key)
            while len(_SIGN_CACHE) > _SIGN_MAX:
                _SIGN_CACHE.popitem(last=False)
    return out


def _get_pool(netloc):
    with _POOL_LOCK:
        pool = _CONN_POOLS.get(netloc)
        if pool is None:
            pool = queue.LifoQueue(maxsize=_CONN_POOL_SIZE)
            _CONN_POOLS[netloc] = pool
        return pool


def _acquire_conn(netloc, timeout):
    pool = _get_pool(netloc)
    now_m = time.monotonic()
    while True:
        try:
            conn, used_m = pool.get_nowait()
        except queue.Empty:
            return http.client.HTTPSConnection(netloc, timeout=timeout), False
        if now_m - used_m > _CONN_MAX_IDLE or conn.sock is None:
            try:
                conn.close()
            except Exception:
                pass
            continue
        conn.timeout = timeout
        if conn.sock is not None:
            try:
                conn.sock.settimeout(timeout)
            except OSError:
                try:
                    conn.close()
                except Exception:
                    pass
                continue
        return conn, True


def _release_conn(netloc, conn, reusable):
    if not reusable:
        try:
            conn.close()
        except Exception:
            pass
        return
    pool = _get_pool(netloc)
    try:
        pool.put_nowait((conn, time.monotonic()))
    except queue.Full:
        try:
            conn.close()
        except Exception:
            pass


def close_pools():
    with _POOL_LOCK:
        pools = list(_CONN_POOLS.values())
        _CONN_POOLS.clear()
    for pool in pools:
        while True:
            try:
                conn, _ = pool.get_nowait()
            except queue.Empty:
                break
            try:
                conn.close()
            except Exception:
                pass


def _request(url, method='GET', body_path=None, headers=None, timeout=180):
    parsed = urllib.parse.urlsplit(url)
    path = parsed.path + ('?' + parsed.query if parsed.query else '')
    base_hdrs = {'Connection': 'keep-alive', **(headers or {})}
    for attempt in range(2):
        conn, reused = _acquire_conn(parsed.netloc, timeout)
        keep = False
        try:
            hdrs = dict(base_hdrs)
            if body_path is not None:
                size = Path(body_path).stat().st_size
                hdrs['Content-Length'] = str(size)
                conn.putrequest(method, path)
                for k, v in hdrs.items():
                    conn.putheader(k, v)
                conn.endheaders()
                with Path(body_path).open('rb') as f:
                    while True:
                        chunk = f.read(1024 * 1024)
                        if not chunk:
                            break
                        conn.send(chunk)
            else:
                conn.request(method, path, headers=hdrs)
            resp = conn.getresponse()
            if method == 'HEAD':
                resp.read()
                body = b''
            else:
                raw = resp.read()
                body = raw[:4096]
            keep = not resp.will_close
            return resp.status, dict(resp.getheaders()), body
        except (http.client.HTTPException, OSError):
            keep = False
            if reused and attempt == 0:
                continue
            raise
        finally:
            _release_conn(parsed.netloc, conn, keep)


def upload_file(local_path, object_name, content_type='application/octet-stream', bucket=None, keys=None):
    url = sign_url(object_name, method='PUT', expires=1800, content_type=content_type, bucket=bucket, keys=keys)
    status, _, body = _request(url, method='PUT', body_path=local_path, headers={'Content-Type': content_type}, timeout=600)
    if status not in (200, 201):
        raise RuntimeError(f'GCS upload failed HTTP {status}: {body[:200]!r}')
    return f'gcs://{bucket or bucket_name(keys)}/{object_name}'


def head(object_name, bucket=None, keys=None):
    url = sign_url(object_name, method='HEAD', expires=300, bucket=bucket, keys=keys)
    status, hdrs, _ = _request(url, method='HEAD', timeout=20)
    if status == 404:
        return None
    if status != 200:
        raise RuntimeError(f'GCS head failed HTTP {status}')
    low = {k.lower(): v for k, v in hdrs.items()}
    return {'size': int(low.get('content-length', '0')), 'etag': low.get('etag', '')}


def _download_impl(object_name, dest_path, bucket=None, keys=None, timeout=300, calc_sha=False):
    url = sign_url(object_name, method='GET', expires=1800, bucket=bucket, keys=keys)
    parsed = urllib.parse.urlsplit(url)
    req_path = parsed.path + '?' + parsed.query
    tmp = Path(dest_path).with_suffix(Path(dest_path).suffix + '.gcs.part')
    for attempt in range(2):
        conn, reused = _acquire_conn(parsed.netloc, timeout)
        keep = False
        try:
            conn.request('GET', req_path, headers={'Connection': 'keep-alive'})
            resp = conn.getresponse()
            if resp.status != 200:
                resp.read()
                keep = not resp.will_close
                raise RuntimeError(f'GCS download failed HTTP {resp.status}')
            Path(dest_path).parent.mkdir(parents=True, exist_ok=True)
            hasher = hashlib.sha256() if calc_sha else None
            total = 0
            with tmp.open('wb') as f:
                while True:
                    chunk = resp.read(1024 * 1024)
                    if not chunk:
                        break
                    f.write(chunk)
                    total += len(chunk)
                    if hasher is not None:
                        hasher.update(chunk)
            keep = not resp.will_close
            os.replace(tmp, dest_path)
            return (total, hasher.hexdigest()) if calc_sha else None
        except (http.client.HTTPException, OSError):
            keep = False
            tmp.unlink(missing_ok=True)
            if reused and attempt == 0:
                continue
            raise
        finally:
            tmp.unlink(missing_ok=True)
            _release_conn(parsed.netloc, conn, keep)


def download_to(object_name, dest_path, bucket=None, keys=None, timeout=300):
    _download_impl(object_name, dest_path, bucket=bucket, keys=keys, timeout=timeout, calc_sha=False)


def download_to_hashed(object_name, dest_path, bucket=None, keys=None, timeout=300):
    """Stream object to dest_path while computing SHA-256 in a single pass; returns (size, sha256)."""
    return _download_impl(object_name, dest_path, bucket=bucket, keys=keys, timeout=timeout, calc_sha=True)


_ORIG_DOWNLOAD_TO = download_to
