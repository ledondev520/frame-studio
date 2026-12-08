"""Restore a pinned model from the private cache; incomplete files never replace models."""
def restore_cached_model(path, name, base, worker_key, worker_id, gpu):
    import hashlib, time, requests
    meta = MODEL_CACHE_MANIFEST.get(name)
    if not meta:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + '.cache.part')
    size, expected_sha = meta['size'], meta['sha256']
    def _seed_hash(p, limit):
        h = hashlib.sha256()
        if limit <= 0: return h
        with p.open('rb') as src:
            rem = limit
            while rem > 0:
                buf = src.read(min(4 * 1024 * 1024, rem))
                if not buf: break
                h.update(buf); rem -= len(buf)
        return h
    def _stream(resp, start, hasher):
        if resp.status_code != (206 if start else 200):
            raise ValueError('Cache range not honored')
        if int(resp.headers.get('Content-Length', -1)) != size - start:
            raise ValueError('Cache metadata mismatch')
        count = start
        with partial.open('ab' if start else 'wb') as out:
            for chunk in resp.iter_content(1024 * 1024):
                if not chunk: continue
                count += len(chunk)
                if count > size:
                    raise ValueError('Cache response too long')
                out.write(chunk); hasher.update(chunk)
        return count
    sess = requests.Session() if getattr(requests.get, '__module__', '') == 'requests.api' else None
    getter = sess.get if sess is not None else requests.get
    try:
        for attempt in range(3):
            start = partial.stat().st_size if partial.exists() else 0
            if start > size:
                partial.unlink(); start = 0
            hasher = None
            streamed_total = start
            if start < size:
                headers = {'Authorization': 'Bearer ' + worker_key, 'X-H3-Worker-ID': worker_id, 'X-H3-GPU': gpu}
                if start: headers['Range'] = f'bytes={start}-'
                try:
                    with getter(base + '/api/worker/model-cache/' + expected_sha, headers=headers,
                                stream=True, timeout=(10, 60), allow_redirects=False) as response:
                        if response.status_code == 404: return False
                        if response.status_code in (429, 503):
                            time.sleep(2 * (attempt + 1)); continue
                        if response.status_code in (302, 307):
                            loc = response.headers.get('Location', '')
                            if not loc.startswith('https://storage.googleapis.com/'):
                                raise ValueError('Unexpected cache redirect target')
                            dl_headers = {'Range': f'bytes={start}-'} if start else {}
                            with getter(loc, headers=dl_headers, stream=True, timeout=(10, 60), allow_redirects=False) as direct:
                                if direct.status_code in (429, 503):
                                    time.sleep(2 * (attempt + 1)); continue
                                direct.raise_for_status()
                                hasher = _seed_hash(partial, start)
                                streamed_total = _stream(direct, start, hasher)
                        else:
                            response.raise_for_status()
                            if response.headers.get('X-Content-SHA256') != expected_sha:
                                raise ValueError('Cache metadata mismatch')
                            hasher = _seed_hash(partial, start)
                            streamed_total = _stream(response, start, hasher)
                except requests.RequestException:
                    continue
            if partial.exists() and partial.stat().st_size == size:
                if hasher is None or streamed_total != size:
                    hasher = _seed_hash(partial, size)
                if hasher.hexdigest() != expected_sha:
                    partial.unlink()
                    raise ValueError('Model cache checksum mismatch')
                partial.replace(path)
                print('持久缓存已恢复：', name, flush=True)
                return True
        print('持久缓存暂不可用，改用原始模型源：', name, flush=True)
        return False
    finally:
        if sess is not None:
            sess.close()
