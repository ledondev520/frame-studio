"""Validation tests for Feimu cloud packager v2 (instant async submit, bg syncer, AI auto-plan, multi-clip, public isolation, Range 206)."""
import hashlib
import http.client
import json
import os
import secrets
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def make_mock_packager(expected_token, received_payloads, sample_bytes):
    state_by_id = {}

    class MockHandler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, code, obj, ctype='application/json', hdrs=None):
            raw = obj if isinstance(obj, bytes) else json.dumps(obj).encode('utf-8')
            self.send_response(code)
            self.send_header('Content-Type', ctype)
            self.send_header('Content-Length', str(len(raw)))
            for k, v in (hdrs or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != 'HEAD':
                self.wfile.write(raw)

        def _authed(self):
            if self.headers.get('Authorization') != f'Bearer {expected_token}':
                self._send(401, {'error': 'unauthorized'})
                return False
            return True

        def do_POST(self):
            if self.path != '/api/pack' or not self._authed():
                return
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])).decode('utf-8'))
            received_payloads.append(body)
            pid = 'pk-' + secrets.token_hex(8)
            state_by_id[pid] = {
                'id': pid,
                'status': 'done',
                'stage': 'done',
                'stage_label': '精包装成片已完成',
                'progress': 100,
                'title': body.get('title') or 'AI 策划成品标题',
                'voice': 'cmn-CN-Chirp3-HD-Leda',
                'style': 'pop-vivid',
                'aspect': 'portrait',
                'script': body.get('script') or 'AI 自动生成的自然口播稿',
                'duration': 12.5,
                'size_bytes': len(sample_bytes),
                'drive_link': 'https://drive.google.com/file/d/mock123/view' if body.get('save_to_drive') else '',
            }
            self._send(202, {
                'id': pid,
                'status': 'queued',
                'stage': 'queued',
                'stage_label': '已提交，云端准备中',
                'progress': 6,
            })

        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            if not self._authed():
                return
            if self.path.startswith('/api/pack/') and '/video' in self.path:
                rng = self.headers.get('Range', '')
                if rng == 'bytes=0-15':
                    self._send(206, sample_bytes[:16], 'video/mp4', {
                        'Accept-Ranges': 'bytes',
                        'Content-Range': f'bytes 0-15/{len(sample_bytes)}',
                    })
                else:
                    self._send(200, sample_bytes, 'video/mp4', {'Accept-Ranges': 'bytes'})
                return
            pid = self.path.rsplit('/', 1)[-1]
            if pid in state_by_id:
                self._send(200, state_by_id[pid])
            else:
                self._send(404, {'error': 'not found'})

    srv = ThreadingHTTPServer(('127.0.0.1', 0), MockHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def req(port, method, path, body=None, headers=None):
    conn = http.client.HTTPConnection('127.0.0.1', port, timeout=10)
    hdrs = dict(headers or {})
    raw = None
    if body is not None:
        raw = json.dumps(body).encode('utf-8')
        hdrs['Content-Type'] = 'application/json'
    conn.request(method, path, body=raw, headers=hdrs)
    r = conn.getresponse()
    data = r.read()
    out_hdrs = {k.lower(): v for k, v in r.getheaders()}
    conn.close()
    return r.status, out_hdrs, data


def wait_dispatched(received, expected_len, timeout=3.0):
    t0 = time.monotonic()
    while len(received) < expected_len and time.monotonic() - t0 < timeout:
        time.sleep(0.03)
    assert len(received) >= expected_len, f'async dispatch timeout ({len(received)} < {expected_len})'


def wait_remote_id(db, jid, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with db() as c:
            row = c.execute('SELECT remote_id FROM pack_jobs WHERE id=?', (jid,)).fetchone()
        if row and row['remote_id']:
            return row['remote_id']
        time.sleep(0.01)
    raise AssertionError(f'remote_id not saved for {jid}')


def run():
    with tempfile.TemporaryDirectory(prefix='feimu-pkg-test-') as td:
        td_path = Path(td)
        keys_dir = td_path / 'keys'
        data_dir = td_path / 'data'
        keys_dir.mkdir()
        data_dir.mkdir()

        mock_tok = 'tok-' + secrets.token_hex(16)
        received = []
        sample_mp4 = b'\x00\x00\x00\x18ftypmp42' + b'0123456789abcdef' * 4
        mock_srv = make_mock_packager(mock_tok, received, sample_mp4)
        mock_url = f'http://127.0.0.1:{mock_srv.server_port}'

        (keys_dir / 'packager-url').write_text(mock_url + '\n')
        (keys_dir / 'packager-token').write_text(mock_tok + '\n')
        (keys_dir / 'packager-bucket').write_text('test-render-bucket\n')

        os.environ['STUDIO_DATA'] = str(data_dir)
        os.environ['STUDIO_KEYS'] = str(keys_dir)
        os.environ['STUDIO_ORIGIN'] = 'https://studio.withkeya.com'
        os.environ['STUDIO_PREFIX'] = ''
        os.environ['H3_MAX_IP_PACKAGER'] = '2'

        import server
        import packager
        server.DATA = data_dir
        server.KEYS = keys_dir
        server.setup()

        vis_a_tok = secrets.token_hex(32)
        vis_b_tok = secrets.token_hex(32)
        vis_a_dig = server.digest(vis_a_tok)
        admin_tok = secrets.token_urlsafe(24)

        job_id = 'a' * 32
        job2_id = 'b' * 32
        for jid in (job_id, job2_id):
            mp4_path = server.media.path(data_dir, jid, False)
            mp4_path.write_bytes(sample_mp4)
        sha = hashlib.sha256(sample_mp4).hexdigest()
        now = int(time.time())
        with server.db() as c:
            c.execute('INSERT INTO sessions(digest,expiry) VALUES(?,?)', (server.digest(admin_tok), now + 3600))
            for jid, br in ((job_id, '9:16竖屏可爱小猫喝桂花茶'), (job2_id, '窗边阳光特写')):
                c.execute(
                    """INSERT INTO jobs(id,request,prompt,shots,seconds,state,progress,message,created,updated,
                       visitor,precision,renderer,media_sha,brief)
                       VALUES(?,?,?,?,?,'done',100,'ok',?,?,?,?,?,?,?)""",
                    (jid, 'req-' + jid, br, '[]', 10, now, now, vis_a_dig, 'quantized', 'flow', sha, br),
                )

        app_srv = server.StudioHTTPServer(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=app_srv.serve_forever, daemon=True).start()
        port = app_srv.server_port

        try:
            # 1) Public status exposes AI director + voices + styles + relaxed 30d retention
            assert packager.RETENTION_DAYS == 30 and packager.MAX_VISITOR_ACTIVE == 6
            code, _, raw = req(port, 'GET', '/api/packager/status')
            assert code == 200
            st = json.loads(raw)
            assert st['enabled'] is True and st['is_admin'] is False and st['ai_director'] is True and len(st['styles']) == 4
            assert st['retention_days'] == 30, st

            # 2) Visitor A submits one-click AI pack (empty script, multi-clip, save_to_drive=True stripped!)
            t_sub = time.monotonic()
            code, _, raw = req(
                port, 'POST', '/api/packager/submit',
                body={
                    'source_job_id': job_id,
                    'extra_job_ids': [job2_id],
                    'auto_plan': True,
                    'bilingual': True,
                    'bgm': 'auto',
                    'save_to_drive': True,
                    'ledger': True,
                },
                headers={'Origin': 'https://studio.withkeya.com', 'Cookie': f'h3_vid={vis_a_tok}', 'X-Real-IP': '203.0.113.10'},
            )
            elapsed_ms = (time.monotonic() - t_sub) * 1000
            assert code == 200 and elapsed_ms < 500, (code, elapsed_ms, raw)
            pj = json.loads(raw)['job']
            assert pj['stage'] == 'dispatching' and pj['save_to_drive'] is False

            # Wait for background async dispatch thread to hit mock ultra-packager
            wait_dispatched(received, 1)
            assert received[-1]['save_to_drive'] is False and received[-1]['ledger'] is False
            assert received[-1]['auto_plan'] is True and received[-1]['bilingual'] is True
            assert len(received[-1]['video_urls']) == 2
            assert all(u.startswith('https://studio.withkeya.com/api/media/') for u in received[-1]['video_urls']), received[-1]['video_urls']

            # 3) Background syncer updates SQLite without blocking /api/packager/list
            wait_remote_id(server.db, pj['id'])
            packager.sync_active_once(server.db, keys_dir)
            code, _, raw = req(port, 'GET', '/api/packager/list', headers={'Cookie': f'h3_vid={vis_a_tok}'})
            assert code == 200
            items = json.loads(raw)['items']
            assert items[0]['status'] == 'done' and items[0]['drive_link'] == ''
            assert items[0]['title'] == 'AI 策划成品标题' and items[0]['aspect'] == 'portrait' and items[0]['style'] == 'pop-vivid'

            # 4) Visitor B cannot access Visitor A's pack job or stream
            code, _, _ = req(port, 'GET', f'/api/packager/job/{pj["id"]}', headers={'Cookie': f'h3_vid={vis_b_tok}'})
            assert code == 404
            code, _, _ = req(port, 'GET', f'/api/packager/media/{pj["id"]}', headers={'Cookie': f'h3_vid={vis_b_tok}'})
            assert code == 404

            # 5) Visitor A streams via Range 206 (resolving remote_id cleanly)
            code, hdrs, body = req(
                port, 'GET', f'/api/packager/media/{pj["id"]}',
                headers={'Cookie': f'h3_vid={vis_a_tok}', 'Range': 'bytes=0-15'},
            )
            assert code == 206 and body == sample_mp4[:16]
            assert hdrs.get('content-range') == f'bytes 0-15/{len(sample_mp4)}'

            # 5b) X-Accel-Redirect path for GCS direct streaming (bypasses Cloud Run 32 MiB limit)
            import gcs_store
            orig_enabled = gcs_store.enabled
            orig_sign = gcs_store.sign_url
            try:
                gcs_store.enabled = lambda keys=None: True
                gcs_store.sign_url = lambda obj, **kw: f'https://storage.googleapis.com/{kw.get("bucket","b")}/{obj}?X-Goog-Signature=mock'
                code, hdrs, body = req(
                    port, 'GET', f'/api/packager/media/{pj["id"]}',
                    headers={'Cookie': f'h3_vid={vis_a_tok}', 'X-H3-Accel-GCS': '1'},
                )
                assert code == 200 and body == b'', (code, len(body))
                assert hdrs.get('x-accel-redirect', '').startswith('/_gcs_internal/test-render-bucket/renders/'), hdrs
            finally:
                gcs_store.enabled = orig_enabled
                gcs_store.sign_url = orig_sign

            # 6) Admin submits with save_to_drive=True -> allowed & gets Drive link
            code, _, raw = req(
                port, 'POST', '/api/packager/submit',
                body={'source_job_id': job_id, 'auto_plan': True, 'save_to_drive': True},
                headers={'Origin': 'https://studio.withkeya.com', 'Cookie': f'h3_sid={admin_tok}'},
            )
            assert code == 200
            admin_pj = json.loads(raw)['job']
            wait_dispatched(received, 2)
            assert received[-1]['save_to_drive'] is True and received[-1]['ledger'] is True
            wait_remote_id(server.db, admin_pj['id'])
            packager.sync_active_once(server.db, keys_dir)
            code, _, raw = req(port, 'GET', f'/api/packager/job/{admin_pj["id"]}', headers={'Cookie': f'h3_sid={admin_tok}'})
            assert json.loads(raw)['job']['drive_link'].startswith('https://drive.google.com/')

            # 7) Visitor rate limit enforced
            code, _, _ = req(
                port, 'POST', '/api/packager/submit',
                body={'source_job_id': job_id, 'auto_plan': True},
                headers={'Origin': 'https://studio.withkeya.com', 'Cookie': f'h3_vid={vis_a_tok}', 'X-Real-IP': '203.0.113.10'},
            )
            assert code == 200
            code, _, _ = req(
                port, 'POST', '/api/packager/submit',
                body={'source_job_id': job_id, 'auto_plan': True},
                headers={'Origin': 'https://studio.withkeya.com', 'Cookie': f'h3_vid={vis_a_tok}', 'X-Real-IP': '203.0.113.10'},
            )
            assert code == 429

            # 8) Backend error sanitization (including historical raw SQLite rows) + non-done media guard
            assert packager._human_error('HyperFrames workflow poll timeout') == '云端渲染超时，请重试'
            assert packager._human_error("HyperFrames workflow FAILED: {'payload': '429 Rate exceeded'}") == '云端渲染通道繁忙，请稍后重试'
            assert packager._human_error('source media exceeds 512 MB limit') == '素材体积超过上限，请压缩后重试'
            with server.db() as c:
                c.execute(
                    """INSERT INTO pack_jobs(id,visitor,source_job_id,title,voice,four_k,save_to_drive,state,stage,stage_label,progress,error,created,updated,remote_id)
                       VALUES('pk-1111111111111111',?,?, 'test','auto',0,0,'failed','failed','失败',58,'HyperFrames workflow poll timeout',?,?, 'pk-1111111111111111')""",
                    (vis_a_dig, job_id, now, now),
                )
                c.execute(
                    """INSERT INTO pack_jobs(id,visitor,source_job_id,title,voice,four_k,save_to_drive,state,stage,stage_label,progress,error,created,updated,remote_id)
                       VALUES('pk-2222222222222222',?,?, 'run','auto',0,0,'running','render','渲染中',60,'',?,?, 'pk-2222222222222222')""",
                    (vis_a_dig, job_id, now, now),
                )
            code, _, raw = req(port, 'GET', '/api/packager/job/pk-1111111111111111', headers={'Cookie': f'h3_vid={vis_a_tok}'})
            assert code == 200 and json.loads(raw)['job']['error'] == '云端渲染超时，请重试', raw
            code, _, raw = req(port, 'GET', '/api/packager/media/pk-2222222222222222', headers={'Cookie': f'h3_vid={vis_a_tok}', 'X-H3-Accel-GCS': '1'})
            assert code == 404 and '成片尚未就绪' in raw.decode('utf-8'), (code, raw)

            print('PASS validate_packager v2: instant async submit, bg syncer, AI auto-plan, multi-clip, public isolation, Range 206, rate limit, error hygiene')
        finally:
            app_srv.shutdown()
            mock_srv.shutdown()


if __name__ == '__main__':
    run()
