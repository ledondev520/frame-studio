"""Minimal Google Cloud Storage V4 Signed URL client (stdlib + cryptography only)."""
import datetime
import hashlib
import http.client
import json
import os
import re
import urllib.parse
from pathlib import Path

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

DEFAULT_KEYS = Path(os.environ.get('STUDIO_KEYS', '/etc/h3-studio'))
_KEY_CACHE = {'path': None, 'mtime': None, 'email': None, 'key': None}
_BUCKET_RE = re.compile(r'^[a-z0-9][a-z0-9._-]{1,61}[a-z0-9]$')
_OBJ_RE = re.compile(r'^[A-Za-z0-9._/-]{1,512}$')


def bucket_name(keys=None):
    val = os.environ.get('H3_GCS_BUCKET', '').strip()
    if not val:
        p = Path(keys or DEFAULT_KEYS) / 'gcs-bucket'
        if p.is_file():
            val = p.read_text().strip()
    return val if _BUCKET_RE.fullmatch(val) else ''


def sa_path(keys=None):
    env = os.environ.get('H3_GCS_SA_FILE', '').strip()
    p = Path(env) if env else Path(keys or DEFAULT_KEYS) / 'gcs-sa.json'
    return p if p.is_file() else None


def enabled(keys=None):
    return bool(bucket_name(keys) and sa_path(keys))


def _credentials(keys=None):
    p = sa_path(keys)
    if p is None:
        raise RuntimeError('GCS service account key not configured')
    mtime = p.stat().st_mtime
    if _KEY_CACHE['path'] == str(p) and _KEY_CACHE['mtime'] == mtime and _KEY_CACHE['key'] is not None:
        return _KEY_CACHE['email'], _KEY_CACHE['key']
    data = json.loads(p.read_text())
    email = data['client_email'].strip()
    key = serialization.load_pem_private_key(data['private_key'].encode(), password=None)
    _KEY_CACHE.update(path=str(p), mtime=mtime, email=email, key=key)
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


def sign_url(object_name, method='GET', expires=3600, content_type=None, disposition=None,
             bucket=None, keys=None, now=None):
    b = bucket or bucket_name(keys)
    if not b or not _BUCKET_RE.fullmatch(b):
        raise RuntimeError('GCS bucket not configured')
    email, key = _credentials(keys)
    expires = max(60, min(604800, int(expires)))
    ts = now if now is not None else datetime.datetime.now(datetime.timezone.utc)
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
    if disposition and method == 'GET':
        query['response-content-disposition'] = disposition
    canonical_query = '&'.join(
        f'{urllib.parse.quote(k, safe="")}={urllib.parse.quote(v, safe="")}'
        for k, v in sorted(query.items())
    )
    canonical_uri = f'/{b}/{_encode_path(object_name)}'
    canonical_request = '\n'.join([
        method.upper(),
        canonical_uri,
        canonical_query,
        canonical_headers,
        signed_headers,
        'UNSIGNED-PAYLOAD',
    ])
    req_hash = hashlib.sha256(canonical_request.encode()).hexdigest()
    string_to_sign = '\n'.join(['GOOG4-RSA-SHA256', amz_date, scope, req_hash])
    sig = key.sign(string_to_sign.encode(), padding.PKCS1v15(), hashes.SHA256()).hex()
    return f'https://storage.googleapis.com{canonical_uri}?{canonical_query}&X-Goog-Signature={sig}'


def _request(url, method='GET', body_path=None, headers=None, timeout=180):
    parsed = urllib.parse.urlsplit(url)
    conn = http.client.HTTPSConnection(parsed.netloc, timeout=timeout)
    try:
        path = parsed.path + ('?' + parsed.query if parsed.query else '')
        hdrs = dict(headers or {})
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
        body = resp.read(4096) if method != 'GET' else b''
        return resp.status, dict(resp.getheaders()), body
    finally:
        conn.close()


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


def download_to(object_name, dest_path, bucket=None, keys=None, timeout=300):
    url = sign_url(object_name, method='GET', expires=1800, bucket=bucket, keys=keys)
    parsed = urllib.parse.urlsplit(url)
    conn = http.client.HTTPSConnection(parsed.netloc, timeout=timeout)
    tmp = Path(dest_path).with_suffix(Path(dest_path).suffix + '.gcs.part')
    try:
        conn.request('GET', parsed.path + '?' + parsed.query)
        resp = conn.getresponse()
        if resp.status != 200:
            raise RuntimeError(f'GCS download failed HTTP {resp.status}')
        Path(dest_path).parent.mkdir(parents=True, exist_ok=True)
        with tmp.open('wb') as f:
            while True:
                chunk = resp.read(1024 * 1024)
                if not chunk:
                    break
                f.write(chunk)
        os.replace(tmp, dest_path)
    finally:
        tmp.unlink(missing_ok=True)
        conn.close()
