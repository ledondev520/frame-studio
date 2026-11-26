"""Validation tests for Feimu cloud packager proxy (public isolation, admin Drive sync, Range proxy, throttling)."""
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
                'duration': 12.5,
                'size_bytes': len(sample_bytes),
                'drive_link': 'https://drive.google.com/file/d/mock123/view' if body.get('save_to_drive') else '',
            }
            self._send(202, {
                'id': pid,
                'status': 'queued',
                'stage': 'queued',
                'stage_label': '已提交，云端准备中',
                'progress': 5,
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

        os.environ['STUDIO_DATA'] = str(data_dir)
        os.environ['STUDIO_KEYS'] = str(keys_dir)
        os.environ['STUDIO_ORIGIN'] = 'https://withkeya.com'
        os.environ['STUDIO_PREFIX'] = '/h3-studio'
        os.environ['H3_MAX_IP_PACKAGER'] = '2'

        import server
        server.DATA = data_dir
        server.KEYS = keys_dir
        server.setup()

        # Seed a finished video job owned by visitor A and an admin session
        vis_a_tok = secrets.token_hex(32)
        vis_b_tok = secrets.token_hex(32)
        vis_a_dig = server.digest(vis_a_tok)
        admin_tok = secrets.token_urlsafe(24)

        job_id = 'a' * 32
        mp4_path = server.media.path(data_dir, job_id, False)
        mp4_path.write_bytes(sample_mp4)
        sha = hashlib.sha256(sample_mp4).hexdigest()
        now = int(time.time())
        with server.db() as c:
            c.execute('INSERT INTO sessions(digest,expiry) VALUES(?,?)', (server.digest(admin_tok), now + 3600))
            c.execute(
                """INSERT INTO jobs(id,request,prompt,shots,seconds,state,progress,message,created,updated,
                   visitor,precision,renderer,media_sha,brief)
                   VALUES(?,?,?,?,?,'done',100,'ok',?,?,?,?,?,?,?)""",
                (job_id, 'req-' + job_id, 'test prompt', '[]', 10, now, now, vis_a_dig, 'quantized', 'flow', sha, '桂花茶雨夜短片'),
            )

        app_srv = server.StudioHTTPServer(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=app_srv.serve_forever, daemon=True).start()
        port = app_srv.server_port

        try:
            # 1) Public status shows enabled=True, is_admin=False
            code, _, raw = req(port, 'GET', '/api/packager/status')
            assert code == 200, code
            st = json.loads(raw)
            assert st['enabled'] is True and st['is_admin'] is False and len(st['voices']) == 6

            # 2) Visitor A submits with save_to_drive=True -> MUST be forcibly stripped to False!
            code, _, raw = req(
                port, 'POST', '/api/packager/submit',
                body={
                    'source_job_id': job_id,
                    'script': '窗外细雨落下，一杯温热桂花茶。',
                    'title': '桂花茶',
                    'save_to_drive': True,
                    'ledger': True,
                },
                headers={'Origin': 'https://withkeya.com', 'Cookie': f'h3_vid={vis_a_tok}', 'X-Real-IP': '203.0.113.10'},
            )
            assert code == 200, (code, raw)
            pj = json.loads(raw)['job']
            assert pj['save_to_drive'] is False
            assert received[-1]['save_to_drive'] is False and received[-1]['ledger'] is False

            # 3) Visitor A polls job -> syncs to done with empty drive_link
            code, _, raw = req(port, 'GET', f'/api/packager/job/{pj["id"]}', headers={'Cookie': f'h3_vid={vis_a_tok}'})
            assert code == 200
            done_j = json.loads(raw)['job']
            assert done_j['status'] == 'done' and done_j['drive_link'] == ''

            # 4) Visitor B cannot inspect or stream Visitor A's pack job (strict ownership isolation)
            code, _, _ = req(port, 'GET', f'/api/packager/job/{pj["id"]}', headers={'Cookie': f'h3_vid={vis_b_tok}'})
            assert code == 404, code
            code, _, _ = req(port, 'GET', f'/api/packager/media/{pj["id"]}', headers={'Cookie': f'h3_vid={vis_b_tok}'})
            assert code == 404, code

            # 5) Visitor A streams video with HTTP Range 206 Partial Content
            code, hdrs, body = req(
                port, 'GET', f'/api/packager/media/{pj["id"]}',
                headers={'Cookie': f'h3_vid={vis_a_tok}', 'Range': 'bytes=0-15'},
            )
            assert code == 206 and body == sample_mp4[:16], (code, len(body))
            assert hdrs.get('content-range') == f'bytes 0-15/{len(sample_mp4)}'

            # 6) Admin submits with save_to_drive=True -> allowed & gets Drive link
            code, _, raw = req(
                port, 'POST', '/api/packager/submit',
                body={'source_job_id': job_id, 'script': '管理员成片测试', 'save_to_drive': True},
                headers={'Origin': 'https://withkeya.com', 'Cookie': f'h3_sid={admin_tok}'},
            )
            assert code == 200, (code, raw)
            admin_pj = json.loads(raw)['job']
            assert received[-1]['save_to_drive'] is True and received[-1]['ledger'] is True
            code, _, raw = req(port, 'GET', f'/api/packager/job/{admin_pj["id"]}', headers={'Cookie': f'h3_sid={admin_tok}'})
            assert json.loads(raw)['job']['drive_link'].startswith('https://drive.google.com/')

            # 7) Visitor rate limit enforced (H3_MAX_IP_PACKAGER=2: 2nd passes, 3rd returns 429)
            code, _, _ = req(
                port, 'POST', '/api/packager/submit',
                body={'source_job_id': job_id, 'script': '第二条'},
                headers={'Origin': 'https://withkeya.com', 'Cookie': f'h3_vid={vis_a_tok}', 'X-Real-IP': '203.0.113.10'},
            )
            assert code == 200, code
            code, _, _ = req(
                port, 'POST', '/api/packager/submit',
                body={'source_job_id': job_id, 'script': '第三条应限流'},
                headers={'Origin': 'https://withkeya.com', 'Cookie': f'h3_vid={vis_a_tok}', 'X-Real-IP': '203.0.113.10'},
            )
            assert code == 429, code

            print('PASS validate_packager: public isolation, admin Drive sync, Range 206 proxy, and rate limit verified')
        finally:
            app_srv.shutdown()
            mock_srv.shutdown()


if __name__ == '__main__':
    run()
