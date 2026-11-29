"""Tests for owner-gated openai_tools.py: dual-key failover, diarized transcription,
TTS, custom-instruction Realtime tokens, and 401 auth gating on all OpenAI voice endpoints."""
import io
import json
import os
import tempfile
import threading
import urllib.error
import urllib.request
from pathlib import Path

import imgapi
import openai_tools
import server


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
    seen = []

    class FakeOpener:
        def open(self, req, timeout=None):
            auth = req.get_header('Authorization') or ''
            seen.append((req.full_url, auth, req.data))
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
                        {'speaker': 'spk_0', 'text': '你好，我们先对齐目标。'},
                        {'speaker': 'spk_1', 'text': '好的，按 7 步展开。'},
                    ],
                    'usage': {'input_tokens': 20, 'output_tokens': 30},
                })
            if req.full_url.endswith('/chat/completions'):
                return _Resp({
                    'choices': [{'message': {'content': '你的 98.5% 正确率是用独立盲抽标定的，还是跟原人审算一致率？'}}],
                    'usage': {'prompt_tokens': 120, 'completion_tokens': 40},
                })
            if req.full_url.endswith('/realtime/client_secrets'):
                body = json.loads(req.data.decode('utf-8'))
                return _Resp({
                    'value': 'ek_test_ephemeral_secret',
                    'expires_at': 1999999999,
                    'session': {'model': body['session']['model'], 'instructions': body['session']['instructions']},
                })
            raise AssertionError(f'unexpected url {req.full_url}')

    try:
        openai_tools.OPENER = FakeOpener()
        imgapi._held.clear()
        from datetime import datetime, timedelta, timezone
        now_cn = datetime.now(timezone(timedelta(hours=8)))
        os.environ['H3_OPENAI_API_KEY'] = 'sk-fail-first'
        os.environ['H3_OPENAI_API_KEY_2'] = 'sk-backup-ok-1234567890'
        os.environ['H3_OPENAI_API_KEY_RESET_DAY'] = str((now_cn + timedelta(days=1)).day)
        os.environ['H3_OPENAI_API_KEY_2_RESET_DAY'] = str((now_cn + timedelta(days=15)).day)

        mp3, u = openai_tools.tts('测试旁白', style='commercial', voice='nova')
        assert mp3 == b'ID3FAKE_MP3_BYTES' and u['model'] == openai_tools.TTS_MODEL
        assert len(seen) == 2

        tr = openai_tools.transcribe(b'FAKEWAV', 'meeting.wav', diarize=True)
        assert tr['ok'] and tr['diarized'] and tr['speakers'] == 2
        assert '[发言人 A]' in tr['diarized_text'] and '[发言人 B]' in tr['diarized_text']

        rt1 = openai_tools.realtime_client_secret(mode='interview', voice='marin', instructions='CUSTOM_AIA_PROMPT', audio_mode='speaker', speed=1.15, lang='zh', transcribe_prompt='ARK, COT Mark, FYF', reasoning_effort='low')
        assert rt1['client_secret'] == 'ek_test_ephemeral_secret' and rt1['model'] == openai_tools.REALTIME_MODEL
        last_body = json.loads(seen[-1][2].decode('utf-8'))
        assert last_body['session']['instructions'] == 'CUSTOM_AIA_PROMPT'
        assert last_body['session']['reasoning'] == {'effort': 'low'}
        assert last_body['session']['audio']['input']['transcription']['model'] == 'gpt-transcribe'
        assert last_body['session']['audio']['input']['transcription']['prompt'] == 'ARK, COT Mark, FYF'
        assert last_body['session']['audio']['input']['noise_reduction']['type'] == 'far_field'
        assert last_body['session']['audio']['input']['turn_detection']['interrupt_response'] is False
        assert last_body['session']['audio']['output']['speed'] == 1.15

        rt2 = openai_tools.realtime_client_secret(mode='translate', direction='en2zh', audio_mode='headset')
        assert rt2['model'] == openai_tools.REALTIME_TRANSLATE_MODEL
        last_body2 = json.loads(seen[-1][2].decode('utf-8'))
        assert last_body2['session']['audio']['input']['turn_detection']['type'] == 'semantic_vad'

        iv = openai_tools.interview_turn(instructions='L4_PROMPT', messages=[{'role': 'user', 'content': '我做了 ARK 65%'}])
        assert iv['ok'] and iv['model'] == openai_tools.INTERVIEW_BRAIN_MODEL and '98.5%' in iv['reply']
        mp3_fast, _ = openai_tools.tts('测试朗读', style='interviewer_zh', voice='marin', speed=1.15)
        assert mp3_fast == b'ID3FAKE_MP3_BYTES'
        st = openai_tools.pool_status()
        assert st['count'] == 2 and 'sk-backup-ok-1234567890' not in json.dumps(st)
    finally:
        openai_tools.OPENER = orig_opener
        imgapi._held.clear()
        imgapi._held.update(orig_held)
        for k, v in orig_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def test_http_owner_gating():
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
            with urllib.request.urlopen(f'http://127.0.0.1:{port}/voice', timeout=5) as r:
                assert r.status == 200 and '实时语音' in r.read().decode('utf-8')
            for ep, payload, ctype in (
                ('/api/realtime/token', b'{"mode":"interview"}', 'application/json'),
                ('/api/interview/turn', b'{"messages":[]}', 'application/json'),
                ('/api/cockpit/notes', b'{"key":"aia1125_intro","data":{"beats":["a","b","c"]}}', 'application/json'),
                ('/api/tts', b'{"text":"hi"}', 'application/json'),
                ('/api/transcribe', b'FAKEWAV', 'audio/wav'),
            ):
                req = urllib.request.Request(
                    f'http://127.0.0.1:{port}{ep}',
                    data=payload,
                    method='POST',
                    headers={'Content-Type': ctype, 'Origin': server.ORIGIN},
                )
                got_401 = False
                try:
                    urllib.request.urlopen(req, timeout=5)
                except urllib.error.HTTPError as e:
                    got_401 = (e.code == 401)
                assert got_401, f'expected 401 for unauthenticated {ep}'
        finally:
            srv.shutdown()
            srv.server_close()
            server.DATA, server.KEYS = old_data, old_keys


if __name__ == '__main__':
    test_unit_tools()
    test_http_owner_gating()
    print('PASS openai_tools: owner-gated TTS/transcribe/realtime + custom instructions + dual-key failover')
