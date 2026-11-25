"""Tests for openai_tools.py: dual-key failover, moderation fail-open, diarized transcription,
TTS voiceover, OpenAI-first English slugging, and owner-gated Realtime client secrets."""
import io
import json
import os
import tempfile
import threading
import urllib.error
import urllib.request
from pathlib import Path

import director
import imgapi
import openai_tools
import server
import usage_ledger


class _Resp:
    def __init__(self, body, ctype='application/json'):
        self._body = body if isinstance(body, bytes) else json.dumps(body).encode('utf-8')
        self.headers = {'Content-Type': ctype}

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_unit_tools():
    orig_opener = openai_tools.OPENER
    orig_held = dict(imgapi._held)
    orig_env = {k: os.environ.get(k) for k in ('H3_OPENAI_API_KEY', 'H3_OPENAI_API_KEY_2', 'H3_OPENAI_API_KEY_RESET_DAY', 'H3_OPENAI_API_KEY_2_RESET_DAY')}
    seen_auth = []

    class FakeOpener:
        def open(self, req, timeout=None):
            auth = req.get_header('Authorization') or ''
            seen_auth.append((req.full_url, auth))
            if auth.endswith('sk-fail-first'):
                raise urllib.error.HTTPError(
                    req.full_url, 429, 'Too Many Requests', {},
                    io.BytesIO(b'{"error":{"code":"insufficient_quota"}}')
                )
            if req.full_url.endswith('/audio/speech'):
                return _Resp(b'ID3FAKE_MP3_BYTES', 'audio/mpeg')
            if req.full_url.endswith('/audio/transcriptions'):
                return _Resp({
                    'text': 'Hello world',
                    'duration': 3.2,
                    'segments': [
                        {'speaker': 'spk_0', 'text': '你好，我们先对齐比稿目标。'},
                        {'speaker': 'spk_1', 'text': '好的，主打极简东方美学。'},
                    ],
                    'usage': {'input_tokens': 20, 'output_tokens': 30},
                })
            if req.full_url.endswith('/moderations'):
                body = json.loads(req.data.decode('utf-8'))
                flagged = 'FORBIDDEN_TRIGGER' in body.get('input', '')
                return _Resp({'results': [{'flagged': flagged, 'categories': {'violence/graphic': flagged}}]})
            if req.full_url.endswith('/responses'):
                return _Resp({
                    'output': [{'type': 'message', 'content': [{'type': 'output_text', 'text': 'tea-pour-steam'}]}],
                    'usage': {'input_tokens': 12, 'output_tokens': 6},
                })
            if req.full_url.endswith('/realtime/client_secrets'):
                body = json.loads(req.data.decode('utf-8'))
                return _Resp({
                    'value': 'ek_test_ephemeral_secret',
                    'expires_at': 1999999999,
                    'session': {'model': body['session']['model']},
                })
            raise AssertionError(f'unexpected url {req.full_url}')

    try:
        openai_tools.OPENER = FakeOpener()
        imgapi._held.clear()
        os.environ['H3_OPENAI_API_KEY'] = 'sk-fail-first'
        os.environ['H3_OPENAI_API_KEY_2'] = 'sk-backup-ok-1234567890'
        os.environ['H3_OPENAI_API_KEY_RESET_DAY'] = '27'
        os.environ['H3_OPENAI_API_KEY_2_RESET_DAY'] = '6'

        # 1. TTS failover from key1 -> key2
        mp3, u = openai_tools.tts('开场三秒抓人眼球。', style='commercial', voice='nova')
        assert mp3 == b'ID3FAKE_MP3_BYTES' and u['model'] == openai_tools.TTS_MODEL
        assert len(seen_auth) == 2

        # 2. Diarized transcription formatting
        tr = openai_tools.transcribe(b'FAKEWAV', 'meeting.wav', diarize=True)
        assert tr['ok'] and tr['diarized'] and tr['speakers'] == 2
        assert '[发言人 A] 你好' in tr['diarized_text'] and '[发言人 B] 好的' in tr['diarized_text']

        # 3. Moderation: normal allowed, severe flagged
        assert openai_tools.moderate('清晨阳光洒在青瓷茶杯上') == (False, [])
        assert openai_tools.moderate('FORBIDDEN_TRIGGER') == (True, ['violence/graphic'])

        # 4. OpenAI-first slugger in director.make_english_slug
        slug = director.make_english_slug('清晨倒茶热气升腾')
        assert slug == 'tea-pour-steam', f'unexpected slug: {slug}'

        # 5. Realtime client secret for interview & translate
        rt1 = openai_tools.realtime_client_secret(mode='interview', voice='marin', context='L4')
        assert rt1['client_secret'] == 'ek_test_ephemeral_secret' and rt1['model'] == openai_tools.REALTIME_MODEL
        rt2 = openai_tools.realtime_client_secret(mode='translate', direction='en2zh')
        assert rt2['model'] == openai_tools.REALTIME_TRANSLATE_MODEL

        # 6. Masked pool status never exposes full secret
        st = openai_tools.pool_status()
        assert st['count'] == 2
        assert 'sk-backup-ok-1234567890' not in json.dumps(st)

        # 7. Fail-open moderation when upstream errors
        class BrokenOpener:
            def open(self, req, timeout=None):
                raise TimeoutError('down')
        openai_tools.OPENER = BrokenOpener()
        assert openai_tools.moderate('anything') == (False, [])
    finally:
        openai_tools.OPENER = orig_opener
        imgapi._held.clear()
        imgapi._held.update(orig_held)
        for k, v in orig_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def test_http_auth_gating():
    with tempfile.TemporaryDirectory() as td:
        old_data, old_keys = server.DATA, server.KEYS
        server.DATA = Path(td) / 'data'
        server.KEYS = Path(td) / 'keys'
        server.KEYS.mkdir(parents=True)
        (server.KEYS / 'admin-key').write_text('secret-pass\n')
        server.setup()
        srv = server.StudioHTTPServer(('127.0.0.1', 0), server.Handler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            # /voice page loads cleanly
            with urllib.request.urlopen(f'http://127.0.0.1:{port}/voice', timeout=5) as r:
                assert r.status == 200 and '实时语音' in r.read().decode('utf-8')
            # /api/realtime/token rejects unauthenticated callers (401)
            req = urllib.request.Request(
                f'http://127.0.0.1:{port}/api/realtime/token',
                data=b'{"mode":"interview"}',
                method='POST',
                headers={'Content-Type': 'application/json', 'Origin': server.ORIGIN},
            )
            got_401 = False
            try:
                urllib.request.urlopen(req, timeout=5)
            except urllib.error.HTTPError as e:
                got_401 = (e.code == 401)
            assert got_401, 'expected 401 for unauthenticated /api/realtime/token'
        finally:
            srv.shutdown()
            srv.server_close()
            server.DATA, server.KEYS = old_data, old_keys


if __name__ == '__main__':
    test_unit_tools()
    test_http_auth_gating()
    print('PASS openai_tools: TTS, diarize, moderation fail-open, nano slug, realtime auth gating')
