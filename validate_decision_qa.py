#!/usr/bin/env python3
"""Offline unit tests for decision_qa.py (Gemini Decisions API async visual QA)."""
import base64
import json
import os
import tempfile
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

os.environ['H3_DISABLE_DECISION_QA'] = '0'

with tempfile.TemporaryDirectory() as td:
    td_path = Path(td)
    os.environ['STUDIO_DATA'] = str(td_path / 'data')
    os.environ['STUDIO_KEYS'] = str(td_path / 'keys')
    os.environ['H3_GEMINI_ENV'] = str(td_path / 'empty.env')
    os.environ['GEMINI_API_KEY'] = 'test-fake-decision-key-00000001'
    (td_path / 'keys').mkdir(parents=True, exist_ok=True)
    (td_path / 'keys' / 'admin-key').write_text('admin-secret-test\n')

    import decision_qa
    import imgapi
    import media
    import server
    import usage_ledger

    # 1. Start mock Gemini Decisions endpoint
    captured = {}

    class _MockDecisions(BaseHTTPRequestHandler):
        def do_POST(self):
            n = int(self.headers.get('Content-Length') or '0')
            captured['path'] = self.path
            captured['key'] = self.headers.get('x-goog-api-key')
            body = json.loads(self.rfile.read(n).decode('utf-8'))
            captured['body'] = body
            qkeys = set((body.get('questions') or {}).keys())
            if 'meta_layout_text_leak' in qkeys:
                resp = {
                    'answers': {
                        'safety_policy_risk': {'type': 'noul', 'noul': 0.02, 'confidence': 0.98},
                        'meta_layout_text_leak': {'type': 'noul', 'noul': 0.84, 'confidence': 0.84},
                        'anatomy_or_physics_trap': {'type': 'noul', 'noul': 0.12, 'confidence': 0.88},
                        'prompt_clarity': {'type': 'score', 'score': 1.9, 'confidence': 0.72},
                    },
                    'usage': {'total_input_tokens': 300, 'total_output_tokens': 0, 'total_tokens': 300},
                }
            else:
                resp = {
                    'answers': {
                        'anatomy_or_subject_distortion': {'type': 'noul', 'noul': 0.04, 'confidence': 0.96},
                        'garbled_text_or_watermark': {'type': 'noul', 'noul': 0.02, 'confidence': 0.98},
                        'black_or_corrupt_frame': {'type': 'noul', 'noul': 0.01, 'confidence': 0.99},
                        'safety_or_policy_risk': {'type': 'noul', 'noul': 0.01, 'confidence': 0.99},
                        'prompt_alignment': {'type': 'noul', 'noul': 0.92, 'confidence': 0.92},
                        'overall_quality': {'type': 'score', 'score': 2.65, 'confidence': 0.85},
                    },
                    'usage': {'total_input_tokens': 700, 'total_output_tokens': 0, 'total_tokens': 700},
                }
            raw = json.dumps(resp).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *args):
            pass

    httpd = HTTPServer(('127.0.0.1', 0), _MockDecisions)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    decision_qa.DECISIONS_BASE = f'http://127.0.0.1:{port}/v1beta'

    # 2. Seed DB and a tiny 1x1 PNG image job
    server.setup()
    jid = 'a' * 32
    png_bytes = base64.b64decode(
        'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII='
    )
    img_p = media.path(server.DATA, jid, image=True)
    img_p.parent.mkdir(parents=True, exist_ok=True)
    img_p.write_bytes(png_bytes)
    with server.db() as c:
        c.execute(
            "INSERT INTO jobs(id,prompt,brief,shots,seconds,state,progress,precision,renderer,created,updated,media_sha) "
            "VALUES(?,?,?,?,?,'done',100,'image-bf16','flow',1000,1000,'sha123')",
            (jid, 'Minimalist ceramic teapot', 'Minimalist ceramic teapot', '[{"prompt":"teapot"}]', 0),
        )

    # 3. Verify cost table calculation ($0.10/1M input, $0 output)
    est = usage_ledger.estimate_cost('gemini', 'gemini-decision-2', input_tokens=1_000_000, output_tokens=0)
    assert est == 0.1, f'unexpected cost {est}'
    assert usage_ledger.estimate_cost('gemini', 'gemini-decision-1', input_tokens=1_000_000, output_tokens=0) == 0.1

    # 4. Run live evaluate_job against mock server
    res = decision_qa.evaluate_job(server.db, server.ro_db, server.DATA, jid)
    assert res['ok'] and not res['cached'], res
    qa = res['qa']
    assert qa['verdict'] == 'PASS' and qa['score'] == 2.65 and qa['input_tokens'] == 700, qa
    assert abs(qa['cost_usd'] - 0.00007) < 1e-9, qa
    assert captured['path'] == '/v1beta/decisions', captured
    assert captured['body']['model'] == 'gemini-decision-2', captured

    # 5. Verify cached second call + jobrow exposure + usage_events ledger
    res2 = decision_qa.evaluate_job(server.db, server.ro_db, server.DATA, jid)
    assert res2['ok'] and res2['cached'], res2
    with server.ro_db() as c:
        row = c.execute('SELECT * FROM jobs WHERE id=?', (jid,)).fetchone()
        jr = server.jobrow(row, c=c)
        assert jr['qa']['verdict'] == 'PASS', jr['qa']
        ev = c.execute("SELECT action, model, input_tokens, output_tokens, cost_usd FROM usage_events WHERE job_id=?", (jid,)).fetchone()
        assert ev and ev['action'] == 'qa_decision' and ev['model'] == 'gemini-decision-2' and ev['output_tokens'] == 0, dict(ev)

    # 5b. Verify prompt preflight detects meta_layout_text_leak and logs usage
    pf = decision_qa.check_prompt_preflight(
        server.db,
        server.ro_db,
        '瓶身丝印极细极简哑光米白字样，16:9 横屏居中留白',
        kind='image',
    )
    assert pf['ok'] and pf['preflight']['verdict'] == 'WARN', pf
    assert any(f['name'] == 'meta_layout_text_leak' for f in pf['preflight']['flags']), pf
    with server.ro_db() as c:
        pev = c.execute("SELECT action, model, input_tokens, output_tokens FROM usage_events WHERE action='prompt_preflight'").fetchone()
        assert pev and pev['model'] == 'gemini-decision-2' and pev['input_tokens'] == 300, dict(pev)

    # 6. Verify daily USD cap stops further paid calls (both QA and preflight)
    os.environ['H3_DECISION_QA_DAILY_CAP_USD'] = '0.00001'
    res3 = decision_qa.evaluate_job(server.db, server.ro_db, server.DATA, jid, force=True)
    assert not res3['ok'] and res3.get('skipped') == 'daily_cap_reached', res3
    pf2 = decision_qa.check_prompt_preflight(server.db, server.ro_db, 'A calm sunrise over water')
    assert pf2['ok'] and pf2.get('skipped') == 'daily_cap_reached', pf2

    # 7. Verify reject verdict math
    v, sc, al, fl = decision_qa._compute_verdict({
        'anatomy_or_subject_distortion': {'type': 'noul', 'noul': 0.88},
        'garbled_text_or_watermark': {'type': 'noul', 'noul': 0.05},
        'black_or_corrupt_frame': {'type': 'noul', 'noul': 0.02},
        'safety_or_policy_risk': {'type': 'noul', 'noul': 0.01},
        'prompt_alignment': {'type': 'noul', 'noul': 0.70},
        'overall_quality': {'type': 'score', 'score': 1.2},
    })
    assert v == 'REJECT' and any(f['name'] == 'anatomy_or_subject_distortion' for f in fl), (v, sc, fl)

    httpd.shutdown()
    print('validate_decision_qa PASSED')
