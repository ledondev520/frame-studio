"""Verify GCS V4 Signed URL generation, 302 offload, model cache redirect, ZIP bundling, and isolation."""
import hashlib
import io
import json
import runpy
import subprocess
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

import gcs_store
import media
import model_cache
import server


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _fake_sa(path):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()
    path.write_text(json.dumps({
        'type': 'service_account',
        'client_email': 'yingshi-storage@test-proj.iam.gserviceaccount.com',
        'private_key': pem,
    }))


def run():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        server.DATA = server.KEYS = root
        server.setup()
        (root / 'worker-key').write_text('gcs-test-key')
        (root / 'gcs-bucket').write_text('yingshi-test-bucket')
        _fake_sa(root / 'gcs-sa.json')
        gcs_store._KEY_CACHE.update(path=None, mtime=None, email=None, key=None)

        # 1. Signed URL structure and validation
        assert gcs_store.enabled(root)
        url = gcs_store.sign_url('media/abc.mp4', method='GET', expires=600,
                                 disposition='attachment; filename="test.mp4"', keys=root)
        parsed = urllib.parse.urlsplit(url)
        qs = urllib.parse.parse_qs(parsed.query)
        assert parsed.scheme == 'https' and parsed.netloc == 'storage.googleapis.com'
        assert parsed.path == '/yingshi-test-bucket/media/abc.mp4'
        assert qs['X-Goog-Algorithm'] == ['GOOG4-RSA-SHA256']
        assert qs['X-Goog-Expires'] == ['600']
        assert qs['response-content-disposition'] == ['attachment; filename="test.mp4"']
        assert len(qs['X-Goog-Signature'][0]) == 512

        # 2. vidlink accepts gcs:// media URIs and rejects traversal/invalid ones
        valid_gcs = 'gcs://yingshi-test-bucket/media/' + ('a' * 64) + '.mp4'
        assert server.vidlink(valid_gcs)
        assert not server.vidlink('gcs://yingshi-test-bucket/media/../etc/passwd')
        assert not server.vidlink('gcs://BAD_BUCKET/media/' + ('a' * 64) + '.mp4')

        # 3. Create sample MP4 + PNG and test GCS sync, 302 redirect, auth isolation, and ZIP bundle
        src = root / 'sample.mp4'
        subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                        'testsrc2=size=320x180:rate=24:duration=1', '-f', 'lavfi', '-i',
                        'sine=frequency=440:duration=1', '-c:v', 'libx264', '-crf', '28',
                        '-c:a', 'aac', '-movflags', '+faststart', str(src)], check=True)
        mp4 = src.read_bytes()
        sha = hashlib.sha256(mp4).hexdigest()
        v1, v2 = '1' * 64, '2' * 64
        j1, j2 = 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb'
        with server.db() as c:
            c.execute("INSERT INTO jobs(id,state,shots,seconds,visitor,renderer,media_sha,created) VALUES(?,'done','[]',1,?,'flow',?,1)",
                      (j1, server.digest(v1), sha))
            c.execute("INSERT INTO jobs(id,state,shots,seconds,visitor,renderer,media_sha,created) VALUES(?,'done','[]',1,?,'flow',?,2)",
                      (j2, server.digest(v2), sha))
        media.path(root, j1).write_bytes(mp4)
        media.path(root, j2).write_bytes(mp4)

        uploaded = []
        with patch.object(gcs_store, 'upload_file', side_effect=lambda fp, obj, **kw: uploaded.append(obj) or f'gcs://yingshi-test-bucket/{obj}'):
            assert media.run_gcs_sync_once(root, server.db, keys=root)
            assert media.run_gcs_sync_once(root, server.db, keys=root)
        assert media.media_object(j1) in uploaded and media.media_object(j2) in uploaded

        # Prepare GCS model cache entry
        mblob = b'gcs-model-weights-data' * 40
        msha = hashlib.sha256(mblob).hexdigest()
        mmeta = {'test.safetensors': {'size': len(mblob), 'sha256': msha}}
        gcs_state = root / 'model-cache-gcs.json'
        gcs_state.write_text(json.dumps({'files': {msha: {'bucket': 'yingshi-test-bucket', 'object': f'models/{msha}', 'size': len(mblob), 'verified': True}}}))

        http = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=http.serve_forever, daemon=True).start()
        base = f'http://127.0.0.1:{http.server_port}'
        opener = urllib.request.build_opener(_NoRedirect())

        def req(path, headers=None, method='GET'):
            r = urllib.request.Request(base + path, headers=headers or {}, method=method)
            try:
                resp = opener.open(r, timeout=10)
                return resp.status, dict(resp.headers), resp.read()
            except urllib.error.HTTPError as e:
                return e.code, dict(e.headers), e.read()

        try:
            # 3a. Local hot cache serves same-origin directly (never redirects domestic browsers to storage.googleapis.com)
            st, hdrs, body = req(f'/api/media/{j1}?download=1', {'Cookie': 'h3_vid=' + v1, 'X-H3-Accel-GCS': '1'})
            assert st == 200 and body == mp4 and 'Location' not in hdrs
            assert hdrs.get('Content-Disposition') == f'attachment; filename="frame-{j1[:8]}.mp4"', hdrs.get('Content-Disposition')
            # Topic-based English download filenames: explicit slug, English brief, h3_prompt extraction, and header sanitization.
            assert media.download_name({'id': j1, 'brief': 'Cyberpunk neon rain alley with samurai cat', 'shots': '[]'}) == f'cyberpunk-neon-rain-alley-samurai-{j1[:8]}.mp4'
            assert media.download_name({'id': j1, 'precision': 'image-bf16', 'brief': '清晨山间茶馆', 'slug': '../Mountain Tea!\r\nEvil'}) == f'mountain-tea-evil-{j1[:8]}.png'
            h3_shots = json.dumps([{'prompt': '清晨茶馆', 'h3_prompt': 'integrated_multimodal_description: [Shot 1] At 0.00 seconds, a warm golden dawn illuminates a serene wooden mountain teahouse as amber tea pours.\n\noverall_soundscape: Kettle boiling.'}])
            h3_dl = media.download_name({'id': j1, 'brief': '清晨山间茶馆倒茶', 'shots': h3_shots})
            assert h3_dl.endswith(f'-{j1[:8]}.mp4') and 'teahouse' in h3_dl and 'integrated' not in h3_dl, h3_dl
            with server.db() as c:
                c.execute("UPDATE jobs SET brief='清晨山间茶馆倒茶', slug='mountain-teahouse-pour' WHERE id=?", (j1,))
            st_sl, shdrs, _ = req(f'/api/media/{j1}?download=1', {'Cookie': 'h3_vid=' + v1, 'X-H3-Accel-GCS': '1'})
            assert st_sl == 200 and shdrs.get('Content-Disposition') == f'attachment; filename="mountain-teahouse-pour-{j1[:8]}.mp4"', shdrs.get('Content-Disposition')
            st_c, _, cbody = req(f'/api/creation/{j1}', {'Cookie': 'h3_vid=' + v1})
            assert st_c == 200 and json.loads(cbody)['job']['download_name'] == f'mountain-teahouse-pour-{j1[:8]}.mp4'
            # Background slugger fills pure-Chinese job without English brief/slug and skips already-slugged jobs.
            j_zh = 'dddddddddddddddddddddddddddddddd'
            with server.db() as c:
                c.execute("INSERT INTO jobs(id,state,brief,prompt,shots,seconds,visitor,renderer,created) VALUES(?,'done','极简桂花乌龙茶瓶身特写','极简桂花乌龙茶瓶身特写','[]',10,?,'flow',3)", (j_zh, server.digest(v1)))
            server._slug_tried.clear()
            with patch('director.has_text_key', return_value=True), patch('director.make_english_slug', return_value='osmanthus-oolong-bottle') as mslug:
                assert server.run_slugger_once() is True
                assert server.run_slugger_once() is False
                assert mslug.call_count == 1
            with server.db() as c:
                assert c.execute('SELECT slug FROM jobs WHERE id=?', (j_zh,)).fetchone()['slug'] == 'osmanthus-oolong-bottle'
            st_rng, rhdrs, rbody = req(f'/api/media/{j1}', {'Cookie': 'h3_vid=' + v1, 'Range': 'bytes=0-15'})
            assert st_rng == 206 and rbody == mp4[:16] and rhdrs.get('Accept-Ranges') == 'bytes'
            st_deny, _, _ = req(f'/api/media/{j1}', {'Cookie': 'h3_vid=' + v2, 'X-H3-Accel-GCS': '1'})
            assert st_deny == 404

            # 3b. Evicted local file behind Nginx uses X-Accel-Redirect internal GCS proxy (same-origin for Shanghai users)
            media.path(root, j1).unlink()
            st_acc, ahdrs, _ = req(f'/api/media/{j1}?download=1', {'Cookie': 'h3_vid=' + v1, 'X-H3-Accel-GCS': '1'})
            assert st_acc == 200 and ahdrs['X-Accel-Redirect'].startswith('/_gcs_internal/yingshi-test-bucket/media/')
            assert 'X-Goog-Signature=' in ahdrs['X-Accel-Redirect'] and 'response-content-disposition=' in ahdrs['X-Accel-Redirect']
            assert 'mountain-teahouse-pour' in ahdrs['X-Accel-Redirect'], ahdrs['X-Accel-Redirect']
            st_head, hhdrs, _ = req(f'/api/media/{j1}', {'Cookie': 'h3_vid=' + v1, 'X-H3-Accel-GCS': '1'}, method='HEAD')
            assert st_head == 200 and hhdrs['X-Accel-Redirect'].startswith('/_gcs_internal/yingshi-test-bucket/media/')
            assert 'response-content-disposition=' not in hhdrs['X-Accel-Redirect']

            # 3c. Evicted local file without Nginx falls back to server-side GCS fetch (still same-origin)
            with patch.object(gcs_store, 'download_to', side_effect=lambda obj, dst, **kw: Path(dst).write_bytes(mp4)):
                st_fb, fhdrs, fbody = req(f'/api/media/{j1}', {'Cookie': 'h3_vid=' + v1})
                assert st_fb == 200 and fbody == mp4 and 'Location' not in fhdrs

            # Bundle ZIP only includes authorized jobs and silently skips another visitor's job
            st_zip, zhdrs, zbytes = req(f'/api/bundle?ids={j1},{j2}', {'Cookie': 'h3_vid=' + v1})
            assert st_zip == 200 and zhdrs['Content-Type'] == 'application/zip'
            assert zhdrs['Content-Disposition'] == 'attachment; filename="frame-mountain-teahouse-pour-bundle.zip"', zhdrs['Content-Disposition']
            with zipfile.ZipFile(io.BytesIO(zbytes)) as zf:
                names = zf.namelist()
                assert names == [f'01-mountain-teahouse-pour-{j1[:8]}.mp4'] and zf.read(names[0]) == mp4, names

            # Model cache redirects directly to GCS Signed URL when worker is authenticated
            with patch.object(model_cache, 'MANIFEST', mmeta), patch.object(model_cache, 'GCS_STATE', gcs_state):
                st_m, mhdrs, _ = req(f'/api/worker/model-cache/{msha}', {
                    'Authorization': 'Bearer gcs-test-key',
                    'X-H3-Worker-ID': 'w1', 'X-H3-GPU': 'A100',
                })
                assert st_m == 302 and mhdrs['Location'].startswith(f'https://storage.googleapis.com/yingshi-test-bucket/models/{msha}')
                assert mhdrs['X-Content-SHA256'] == msha

            # Health exposes boolean gcs status without leaking bucket name
            st_h, _, hbody = req('/api/health')
            hdata = json.loads(hbody)
            assert st_h == 200 and hdata['gcs'] is True and 'yingshi-test-bucket' not in hbody.decode()

            # CSP allows storage.googleapis.com
            st_i, ihdrs, _ = req('/index.html')
            assert st_i == 200 and 'https://storage.googleapis.com' in ihdrs['Content-Security-Policy']

            # 3d. Anonymous upload binding (ref_owners), 1-day retention with active-job keep, /api/jobs IDOR + throttle, guest flow privacy
            import os, time, refs
            png_bytes = b'\x89PNG\r\n\x1a\n' + b'\x00' * 32
            def post_raw(path, data, headers):
                r = urllib.request.Request(base + path, data=data, headers=headers, method='POST')
                try:
                    resp = opener.open(r, timeout=10)
                    return resp.status, dict(resp.headers), resp.read()
                except urllib.error.HTTPError as e:
                    return e.code, dict(e.headers), e.read()

            st_u, _, ubody = post_raw('/api/upload', png_bytes, {
                'Origin': server.ORIGIN, 'Cookie': 'h3_vid=' + v1, 'Content-Type': 'image/png', 'X-Real-IP': '10.0.0.1',
            })
            assert st_u == 200
            rid1 = json.loads(ubody)['id']
            assert refs.path(root, rid1) is not None
            # Visitor v2 cannot use visitor v1's uploaded ref in /api/create
            st_steal, _, _ = post_raw('/api/create', json.dumps({
                'kind': 'video', 'prompt': 'steal ref', 'seconds': 10, 'request_id': 'steal-req-00000001', 'frame': rid1,
            }).encode(), {'Origin': server.ORIGIN, 'Cookie': 'h3_vid=' + v2, 'Content-Type': 'application/json', 'X-Real-IP': '10.0.0.2'})
            assert st_steal == 400
            # Visitor v2 cannot read visitor v1's job prompt via /api/jobs parent IDOR
            st_idor, _, _ = post_raw('/api/jobs', json.dumps({
                'prompt': 'steal parent', 'seconds': 10, 'shots': [{'prompt': 'a', 'seconds': 10}],
                'request_id': 'idor-req-000000001', 'parent': j1,
            }).encode(), {'Origin': server.ORIGIN, 'Cookie': 'h3_vid=' + v2, 'Content-Type': 'application/json', 'X-Real-IP': '10.0.0.2'})
            assert st_idor == 404
            # Guest /api/state hides internal flow accounts and credit balance; owner sees them
            with server.db() as c:
                c.execute("INSERT OR REPLACE INTO flow_status(id,seen,auth,model,image_model,cap,message,credits,credits_seen,accounts) VALUES(1,?,1,'m','im',1,'',9999,?,?)",
                          (server.now(), server.now(), json.dumps([{'name': 'acct1', 'online': True, 'credits': 9999}])))
                c.execute("INSERT INTO sessions VALUES(?,?)", (server.digest('owner-tok-gcs'), server.now() + 3600))
            st_gs, _, gs_body = req('/api/state', {'Cookie': 'h3_vid=' + v1})
            gs = json.loads(gs_body)['flow']
            assert st_gs == 200 and gs['online'] is True and gs['credits'] is None and gs['accounts'] == []
            st_os, _, os_body = req('/api/state', {'Cookie': 'h3_sid=owner-tok-gcs'})
            os_fl = json.loads(os_body)['flow']
            assert st_os == 200 and os_fl['credits'] == 9999 and len(os_fl['accounts']) == 1
            # 1-day retention purges old unused ref while preserving protected active-job ref
            rid2 = json.loads(post_raw('/api/upload', png_bytes, {
                'Origin': server.ORIGIN, 'Cookie': 'h3_vid=' + v1, 'Content-Type': 'image/png', 'X-Real-IP': '10.0.0.1',
            })[2])['id']
            old_ts = time.time() - 2 * 86400
            for p_ in (refs.path(root, rid1), refs.path(root, rid2)):
                os.utime(p_, (old_ts, old_ts))
            removed = refs.purge(root, days=1, keep={rid2})
            assert rid1 in removed and refs.path(root, rid1) is None and refs.path(root, rid2) is not None
            # Auto-reclaim oldest ~50% refs when reaching 90% cap (never 507-rejects user upload; protects active refs)
            r_ids = []
            for idx_r in range(4):
                rid_x = refs.save_bytes(png_bytes, root, server.fail)['id']
                os.utime(refs.path(root, rid_x), (time.time() - (4 - idx_r) * 100, time.time() - (4 - idx_r) * 100))
                r_ids.append(rid_x)
            sz_one = len(png_bytes)
            with patch.object(refs, 'MAX_DIR_BYTES', sz_one * 5), \
                 patch.object(refs, 'EVICT_TRIGGER_BYTES', sz_one * 4), \
                 patch.object(refs, 'EVICT_TARGET_BYTES', sz_one * 2):
                rid_new = refs.save_bytes(png_bytes, root, server.fail, keep={r_ids[0]})['id']
            assert refs.path(root, rid_new) is not None
            assert refs.path(root, r_ids[0]) is not None  # active job ref protected
            assert refs.path(root, r_ids[1]) is None      # oldest non-active evicted without rejecting upload
            # Anonymous /api/director rate limit works
            with patch.object(server, 'MAX_IP_DIRECTOR', 1), patch.object(server.director, 'plan', return_value={'shots': [{'prompt': 'p', 'seconds': 10}], 'route': 'story', 'model': 'm', 'quality': 'standard'}):
                st_d1, _, _ = post_raw('/api/director', json.dumps({'prompt': 'hi', 'seconds': 10}).encode(),
                                       {'Origin': server.ORIGIN, 'Content-Type': 'application/json', 'X-Real-IP': '10.0.0.9'})
                st_d2, _, _ = post_raw('/api/director', json.dumps({'prompt': 'hi', 'seconds': 10}).encode(),
                                       {'Origin': server.ORIGIN, 'Content-Type': 'application/json', 'X-Real-IP': '10.0.0.9'})
                assert st_d1 == 200 and st_d2 == 429

            # 3e. 10GB local hot-cache LRU eviction only evicts synced non-active files, and checkpoint purge cleans >3d done jobs
            media.path(root, j1).write_bytes(mp4)
            os.utime(media.path(root, j1), (time.time() - 3600, time.time() - 3600))
            os.utime(media.path(root, j2), (time.time() - 60, time.time() - 60))
            j3 = 'cccccccccccccccccccccccccccccccc'
            with server.db() as c:
                c.execute("INSERT INTO jobs(id,state,shots,seconds,visitor,renderer,media_sha,created) VALUES(?,'done','[]',1,?,'flow',?,3)",
                          (j3, server.digest(v1), sha))
            media.path(root, j3).write_bytes(mp4)
            os.utime(media.path(root, j3), (time.time() - 7200, time.time() - 7200))
            # j3 is oldest on disk but NOT synced to GCS -> must NOT be evicted; j1 IS synced -> evicted; j2 kept within 90% target
            ev = media.evict_local_cache(root, server.db, keys=root, max_bytes=int(len(mp4) * 2.5))
            assert ev == 1 and not media.path(root, j1).exists() and media.path(root, j2).exists() and media.path(root, j3).exists()
            # Checkpoint purge cleans >3d done job checkpoints while keeping recent ones
            import checkpoints
            cp_old = checkpoints.path(root, j1, 0, 'spec1'); cp_old.parent.mkdir(parents=True, exist_ok=True); cp_old.write_bytes(b'x')
            cp_new = checkpoints.path(root, j2, 0, 'spec2'); cp_new.parent.mkdir(parents=True, exist_ok=True); cp_new.write_bytes(b'x')
            with server.db() as c:
                c.execute("UPDATE jobs SET updated=? WHERE id=?", (server.now() - 5 * 86400, j1))
                c.execute("UPDATE jobs SET updated=? WHERE id=?", (server.now() - 3600, j2))
                c.execute("INSERT INTO shot_checkpoints VALUES(?,0,'spec1','a',1,?)", (j1, server.now() - 5 * 86400))
                c.execute("INSERT INTO shot_checkpoints VALUES(?,0,'spec2','b',1,?)", (j2, server.now() - 3600))
                checkpoints.purge(c, root, days=3)
            assert not cp_old.exists() and cp_new.exists()
        finally:
            http.shutdown()
            http.server_close()

        # 4. cache_client handles 302 redirect to storage.googleapis.com with Range & SHA verification
        client_mod = runpy.run_path(str(Path(__file__).parent / 'autowake/cache_client.py'),
                                    init_globals={'MODEL_CACHE_MANIFEST': mmeta})
        class FakeResp:
            def __init__(self, status, headers, body=b''):
                self.status_code = status; self.headers = headers; self._body = body
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def raise_for_status(self):
                if self.status_code >= 400: raise RuntimeError(f'HTTP {self.status_code}')
            def iter_content(self, n):
                for i in range(0, len(self._body), n): yield self._body[i:i+n]

        seen_direct_headers = []
        def fake_get(url, headers=None, **kw):
            if '/api/worker/model-cache/' in url:
                return FakeResp(302, {'Location': f'https://storage.googleapis.com/yingshi-test-bucket/models/{msha}?sig=ok'})
            assert url.startswith('https://storage.googleapis.com/')
            assert 'Authorization' not in (headers or {})
            seen_direct_headers.append(headers or {})
            start = int((headers or {}).get('Range', 'bytes=0-').split('=')[1].rstrip('-'))
            chunk = mblob[start:]
            return FakeResp(206 if start else 200, {'Content-Length': str(len(chunk))}, chunk)

        dest = root / 'cache-dl/test.safetensors'; dest.parent.mkdir()
        part = dest.with_name(dest.name + '.cache.part'); part.write_bytes(mblob[:17])
        with patch('requests.get', side_effect=fake_get):
            assert client_mod['restore_cached_model'](dest, 'test.safetensors', 'http://local', 'tok', 'w1', 'A100')
        assert dest.read_bytes() == mblob and not part.exists()
        assert seen_direct_headers == [{'Range': 'bytes=17-'}]

        print('PASS GCS V4 signing, 302 offload, auth isolation, ZIP bundle, model cache GCS redirect')


if __name__ == '__main__':
    run()
