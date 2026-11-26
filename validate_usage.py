"""Usage ledger, USD pricing, admin username/password login, guest isolation, CSV export, and future user-claim migration."""
import json
import tempfile
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import director
import server
import usage_ledger as ul


def run():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        server.DATA = server.KEYS = root
        server.setup()
        (root / 'admin-key').write_text('legacy-secret')
        (root / 'admin-users.json').write_text(json.dumps({
            'alice': ul.make_password_hash('test-pass-123', iterations=10000),
        }))

        # 1. Credential verification (hashed username/password + legacy fallback, never accepts wrong password).
        assert ul.verify_admin(root, 'alice', 'test-pass-123') is True
        assert ul.verify_admin(root, 'alice', 'wrong-pass') is False
        assert ul.verify_admin(root, 'bob', 'test-pass-123') is False
        assert ul.verify_admin(root, '', 'legacy-secret') is True
        assert ul.verify_admin(root, '', 'wrong') is False

        # 2. Pricing math across all 5 billing channels.
        assert ul.estimate_cost('gemini', 'gemini-omni-1.2-flash', duration_sec=10) == 0.7
        assert ul.estimate_cost('vertex', 'gemini-omni-1.2-flash', duration_sec=10) == 0.7
        assert ul.estimate_cost('gemini', 'gemini-omni-1.2-flash', duration_sec=15) == 1.05
        assert ul.estimate_cost('gemini', 'gemini-nano-banana-2.1', input_tokens=0, output_tokens=1680, image_count=1) == 0.0504
        assert ul.estimate_cost('vertex', 'gemini-nano-banana-2.1', input_tokens=0, output_tokens=1120, image_count=1) == 0.0336
        assert ul.estimate_cost('openai', 'gpt-image-2.6-sunburst', input_tokens=1000, image_input_tokens=500, image_output_tokens=1000, image_count=1) == 0.039
        assert ul.estimate_cost('openai', 'gpt-image-2.6-sunburst', input_tokens=1000, cached_input_tokens=800, image_input_tokens=500, cached_image_input_tokens=400, image_output_tokens=1000, image_count=1) == 0.0336
        assert ul.estimate_cost('vertex', 'gemini-4-neon', input_tokens=10000, output_tokens=2000) == 0.06
        assert ul.estimate_cost('vertex', 'gemini-4-neon', input_tokens=10000, cached_input_tokens=8000, output_tokens=2000) == 0.0372
        assert ul.estimate_cost('vertex', 'gemini-4-hydrogen', input_tokens=10000, output_tokens=2000) == 0.03
        assert ul.estimate_cost('vertex', 'gemini-4-hydrogen', input_tokens=10000, cached_input_tokens=8000, output_tokens=2000) == 0.0186
        assert ul.estimate_cost('vertex', 'gemini-4-argon', input_tokens=10000, output_tokens=2000) == 0.04
        assert ul.estimate_cost('vertex', 'gemini-3.8-flash', input_tokens=10000, output_tokens=2000) == 0.015
        assert ul.estimate_cost('flow', 'omni-1.2-flash', duration_sec=15) == 0.0

        # 3. Record usage events across multiple IPs & keys, verify aggregation + future visitor->user claim!
        vis_a = server.digest('a' * 64)
        vis_b = server.digest('b' * 64)
        with server.db() as c:
            c.execute("INSERT INTO jobs(id,visitor,client_ip,prompt,shots,seconds,state,progress,message,created,updated) VALUES('j1',?,'203.0.113.10','p','[]',15,'done',100,'ok',1,1)", (vis_a,))
            c.execute("INSERT INTO topics(id,visitor,title,data,updated) VALUES('t1',?,'t','{}',1)", (vis_a,))
            ul.record(c, action='render_video', provider='gemini', model='gemini-omni-1.2-flash', key_label='primary',
                      visitor=vis_a, client_ip='203.0.113.10', job_id='j1', duration_sec=15)
            ul.record(c, action='render_video', provider='flow', model='omni-1.2-flash', key_label='studio-server',
                      visitor=vis_a, client_ip='203.0.113.10', job_id='j2', duration_sec=10, flow_credits=30)
            ul.record(c, action='render_image', provider='gemini', model='gemini-nano-banana-2.1', key_label='key2',
                      visitor=vis_b, client_ip='198.51.100.7', job_id='j3', output_tokens=1120, image_count=1)
            ul.record(c, action='inspire', provider='vertex', model='gemini-3.8-flash', key_label='vertex',
                      visitor=vis_b, client_ip='198.51.100.7', input_tokens=2000, output_tokens=1000, elapsed_ms=12400, ttft_ms=3200)
            s = ul.summary(c, days=7)
            assert s['totals']['range']['videos'] == 2 and s['totals']['range']['videos_api'] == 1 and s['totals']['range']['videos_flow'] == 1, s['totals']
            assert s['totals']['range']['images'] == 1 and s['totals']['range']['inspires'] == 1 and s['totals']['range']['flow_credits'] == 30
            assert s['totals']['range']['avg_inspire_ms'] == 12400 and s['totals']['range']['avg_inspire_ttft_ms'] == 3200, s['totals']
            assert abs(s['totals']['range']['cost_usd'] - (1.05 + 0.0336 + 0.00525)) < 0.001, s['totals']
            actors = {a['actor']: a for a in s['by_actor']}
            assert '203.0.113.10' in actors and actors['203.0.113.10']['actor_type'] == 'ip'
            assert '198.51.100.7' in actors and actors['198.51.100.7']['actor_type'] == 'ip'

            # Simulate Phase-2 registration: visitor A registers as username 'helena' and claims all prior history!
            c.execute("INSERT INTO users(id,username,password_hash,role,created) VALUES('u-1','helena','h','user',1)")
            migrated = ul.claim_visitor(c, vis_a, 'u-1')
            assert migrated == 4, migrated   # 1 job + 1 topic + 2 usage_events
            s2 = ul.summary(c, days=7)
            actors2 = {a['actor']: a for a in s2['by_actor']}
            assert 'helena' in actors2 and actors2['helena']['actor_type'] == 'user' and '203.0.113.10' not in actors2, actors2
            assert c.execute("SELECT user_id FROM jobs WHERE id='j1'").fetchone()[0] == 'u-1'
            assert c.execute("SELECT user_id FROM topics WHERE id='t1'").fetchone()[0] == 'u-1'

        # 4. HTTP endpoints: guest blocked (401), admin logs in with username+password, reads /api/admin/usage + CSV + /admin HTML.
        http = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        server.ORIGIN = f'http://127.0.0.1:{http.server_port}'
        threading.Thread(target=http.serve_forever, daemon=True).start()
        try:
            def call(path, data=None, cookie='', status=200, extra=None):
                hdr = {'Origin': server.ORIGIN, 'Content-Type': 'application/json', 'X-Real-IP': '192.0.2.55', **(extra or {})}
                if cookie:
                    hdr['Cookie'] = cookie
                req = urllib.request.Request(server.ORIGIN + path, data=None if data is None else json.dumps(data).encode(), headers=hdr)
                try:
                    r = urllib.request.urlopen(req, timeout=10)
                except urllib.error.HTTPError as e:
                    r = e
                raw = r.read()
                assert r.code == status, (path, r.code, status, raw[:200])
                return raw, r.headers

            # Admin HTML & assets served cleanly without login; admin APIs reject anonymous guests.
            html_body, _ = call('/admin')
            assert b'admin.js' in html_body and b'loginForm' in html_body
            call('/api/admin/me', status=401)
            call('/api/admin/usage', status=401)
            call('/api/admin/usage.csv', status=401)

            # Wrong password fails with 401; correct username+password succeeds and sets h3_sid.
            call('/api/login', {'username': 'alice', 'password': 'bad'}, status=401)
            _, hdr = call('/api/login', {'username': 'alice', 'password': 'test-pass-123'}, status=200)
            sid = hdr['Set-Cookie'].split(';')[0]
            assert sid.startswith('h3_sid=')

            me = json.loads(call('/api/admin/me', cookie=sid)[0])
            assert me['ok'] is True and me['role'] == 'owner'

            usage_json = json.loads(call('/api/admin/usage?days=7', cookie=sid)[0])
            assert usage_json['totals']['range']['videos'] == 2 and any(x['actor'] == 'helena' for x in usage_json['by_actor'])
            csv_raw, csv_hdr = call('/api/admin/usage.csv?days=7', cookie=sid)
            csv_txt = csv_raw.decode('utf-8-sig')
            assert 'text/csv' in csv_hdr['Content-Type'] and 'helena' in csv_txt and '198.51.100.7' in csv_txt and '首字耗时(ms)' in csv_txt and '总耗时(ms)' in csv_txt

            # /api/inspire automatically records a usage event tied to client_ip!
            inspire_mock = json.dumps({
                'topic_title': '测试', 'diagnosis': '诊断', 'style_anchor': '风格',
                'directions': [
                    {'tag': '角度', 'title': '方向一', 'why_unexpected': '意外', 'visual_metaphor': '画面',
                     'hook_line': '金句', 'recommended_seconds': 15, 'image_prompt': '图', 'video_prompt': '片'},
                    {'tag': '角度', 'title': '方向二', 'why_unexpected': '意外2', 'visual_metaphor': '画面2',
                     'hook_line': '金句2', 'recommended_seconds': 10, 'image_prompt': '图2', 'video_prompt': '片2'},
                ]
            }, ensure_ascii=False)
            calls_text = []
            def fake_text(*a, **kw):
                calls_text.append(1)
                director._set_usage('vertex', 'gemini-4-neon', 'vertex', {'promptTokenCount': 5000, 'cachedContentTokenCount': 4000, 'candidatesTokenCount': 800, 'thoughtsTokenCount': 200})
                return inspire_mock
            with patch('director._call_text_model', side_effect=fake_text):
                r1 = json.loads(call('/api/inspire', {'brief': '测试发散计费'}, cookie='h3_vid=' + 'c' * 64, extra={'X-Real-IP': '198.51.100.99'})[0])
                # Second identical call hits SQLite prompt_cache (<50ms, $0, does NOT call upstream LLM again)!
                r2 = json.loads(call('/api/inspire', {'brief': '测试发散计费'}, cookie='h3_vid=' + 'c' * 64, extra={'X-Real-IP': '198.51.100.99'})[0])
                # Call with existing_titles bypasses cache cleanly.
                call('/api/inspire', {'brief': '测试发散计费', 'existing_titles': ['方向一']}, cookie='h3_vid=' + 'c' * 64, extra={'X-Real-IP': '198.51.100.99'})
            assert r1 == r2 and len(calls_text) == 2, len(calls_text)
            usage_after = json.loads(call('/api/admin/usage?days=7', cookie=sid)[0])
            rec = next((x for x in usage_after['by_actor'] if x['actor'] == '198.51.100.99'), None)
            assert rec and rec['inspires'] == 3 and rec['cached_input_tokens'] == 8000 and rec['app_cache_hits'] == 1, rec
            assert rec['saved_usd'] > 0.03, rec
            ev_cache = next((x for x in usage_after['events'] if x['actor'] == '198.51.100.99' and x['provider'] == 'cache'), None)
            assert ev_cache and ev_cache['cost_usd'] == 0.0 and ev_cache['saved_usd'] == 0.0186, ev_cache
            # Sticky Gemini key order stays pinned to primary until cooled down on 429, preserving per-project implicit cache.
            import imgapi, inspire_fast
            with patch.object(imgapi, 'gemini_keys', return_value=[('primary', 'k1'), ('key2', 'k2')]):
                imgapi._gemini_cool.clear()
                assert [l for l, _ in imgapi.sticky_gemini_keys()] == ['primary', 'key2']
                assert [l for l, _ in imgapi.sticky_gemini_keys()] == ['primary', 'key2']
                imgapi.cool_gemini_key('primary', 60)
                assert [l for l, _ in imgapi.sticky_gemini_keys()] == ['key2', 'primary']
                imgapi._gemini_cool.clear()

            # Cancelled 6-way race branches record partial SSE usageMetadata (or input estimate) as inspire_hedge without inflating inspires count.
            import io, time as _t
            n_idx = [0]
            n_lock = threading.Lock()
            class _FakeResp:
                def __init__(self, lines, delay=0.0):
                    self._lines, self._delay, self._closed = list(lines), delay, False
                def __enter__(self): return self
                def __exit__(self, *a): self.close()
                def close(self): self._closed = True
                def read(self): return b''.join(self._lines)
                def __iter__(self):
                    for l in self._lines:
                        if self._closed: return
                        if self._delay: _t.sleep(self._delay)
                        if self._closed: return
                        yield l
            def _race_open(req, timeout=30):
                if 'gemini-3.8-flash' in req.full_url:
                    ev = {'candidates': [{'finishReason': 'STOP', 'content': {'parts': [{'text': json.dumps(
                        {'topic_title': '赛马测试', 'diagnosis': '诊断', 'style_anchor': '9:16', 'image_prompt': '图', 'video_prompt': '片'}, ensure_ascii=False)}]}}],
                        'usageMetadata': {'promptTokenCount': 100, 'candidatesTokenCount': 50}}
                    return _FakeResp([json.dumps(ev).encode()])
                with n_lock:
                    idx = n_idx[0]; n_idx[0] += 1
                if idx < 3:
                    raw = json.dumps({'tag': f'角{idx}', 'title': f'胜{idx}', 'slug': f'win-{idx}', 'why_unexpected': '反差',
                                      'visual_metaphor': f'画面{idx}', 'hook_line': '金句', 'recommended_seconds': 15}, ensure_ascii=False)
                    ev = {'candidates': [{'finishReason': 'STOP', 'content': {'parts': [{'text': raw}]}}],
                          'usageMetadata': {'promptTokenCount': 700, 'candidatesTokenCount': 250, 'thoughtsTokenCount': 1000}}
                    return _FakeResp([b'data: ' + json.dumps(ev, ensure_ascii=False).encode() + b'\n\n'], delay=0.06)
                # Losers: idx=3,4 emit partial thought chunk with real usageMetadata before being cancelled; idx=5 stalls pre-chunk.
                if idx < 5:
                    ev_t = {'candidates': [{'content': {'parts': [{'text': '思考中', 'thought': True}]}}],
                            'usageMetadata': {'promptTokenCount': 700, 'thoughtsTokenCount': 1200}}
                    line = b'data: ' + json.dumps(ev_t, ensure_ascii=False).encode() + b'\n\n'
                    return _FakeResp([line] + [line] * 20, delay=0.025)
                return _FakeResp([b'data: {"candidates":[{"content":{"parts":[{"text":"late","thought":true}]}}]}\n\n'] * 20, delay=0.25)
            class _H:
                def __init__(self): self.wfile = io.BytesIO(); self.close_connection = False
                def send_response(self, c): pass
                def send_header(self, k, v): pass
                def end_headers(self): pass
            with patch.object(imgapi, 'sticky_gemini_keys', return_value=[('primary', 'k1'), ('key2', 'k2'), ('key3', 'k3'), ('key4', 'k4')]), \
                 patch('urllib.request.urlopen', side_effect=_race_open):
                inspire_fast.stream_inspire(_H(), {'brief': '赛马计费核验', 'aspect': 'portrait', 'lang': 'zh'},
                                            server.KEYS, server.DATA, server.db, server.fail, server.pack, server.Problem,
                                            lambda *a: None, None, '198.51.100.77', _t.monotonic())
            _t.sleep(0.35)
            with server.db() as c:
                h_rows = c.execute("SELECT input_tokens, output_tokens, cost_usd FROM usage_events WHERE client_ip='198.51.100.77' AND action='inspire_hedge'").fetchall()
                w_rows = c.execute("SELECT cost_usd FROM usage_events WHERE client_ip='198.51.100.77' AND action='inspire'").fetchall()
                s_rec = next(x for x in ul.summary(c, days=7)['by_actor'] if x['actor'] == '198.51.100.77')
            assert len(w_rows) == 3 and len(h_rows) == 3, (len(w_rows), len(h_rows))
            assert sum(1 for r in h_rows if r['output_tokens'] == 1200 and r['input_tokens'] == 700) >= 2, [dict(r) for r in h_rows]
            assert all(r['input_tokens'] > 0 and r['cost_usd'] > 0 for r in h_rows), [dict(r) for r in h_rows]
            assert s_rec['inspires'] == 3 and s_rec['cost_usd'] > sum(r['cost_usd'] for r in w_rows) + 0.035, s_rec
        finally:
            http.shutdown()
            http.server_close()

    print('PASS usage ledger, USD pricing, PBKDF2 admin auth, guest isolation, CSV export, inspire & hedge metering, visitor->user claim')


if __name__ == '__main__':
    run()
