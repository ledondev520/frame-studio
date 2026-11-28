"""Unit & HTTP tests for true Refinement (Route B: Flow native 1080p/4K upscale; Route A: Neon + Pro remaster)."""
import http.client
import json
import sqlite3
import tempfile
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import flow_worker
import imgapi
import media
import refine
import server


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
    conn.close()
    return r.status, data


def run():
    # 1. find_flow_assets maps historical Flow scratch paths to exact media_id/project_id/profile across multiple accounts.
    with tempfile.TemporaryDirectory(prefix='feimu-ref-cat-') as td:
        h1 = Path(td) / 'acct1'
        h1.mkdir()
        c = sqlite3.connect(h1 / 'gflow.db')
        c.executescript("""
            CREATE TABLE assets(id INTEGER PRIMARY KEY, profile_name TEXT, flow_project_id TEXT, flow_media_id TEXT, kind TEXT, model TEXT);
            CREATE TABLE local_files(id INTEGER PRIMARY KEY, asset_id INTEGER, path TEXT);
            INSERT INTO assets VALUES(1,'studio-server','proj-a','11111111-1111-1111-1111-111111111111','video','omni_1_2_flash');
            INSERT INTO assets VALUES(2,'studio-server','proj-b','22222222-2222-2222-2222-222222222222','video','omni_1_2_flash');
            INSERT INTO local_files VALUES(1,1,'/var/lib/h3-studio/flow-scratch/abc123/0.mp4');
            INSERT INTO local_files VALUES(2,2,'/var/lib/h3-studio/flow-scratch/abc123/1.mp4');
        """)
        c.close()
        found = refine.find_flow_assets('abc123', [('studio-server', str(h1))])
        assert len(found) == 2 and found[0]['shot_ix'] == 0 and found[1]['media_id'].startswith('22222222'), found

    # 2. imgapi.render_pro calls gemini-3-pro-image with imageSize=2K and falls back to OpenAI quality=high.
    with tempfile.TemporaryDirectory(prefix='feimu-ref-pro-') as td:
        out_png = Path(td) / 'out.png'
        seen = []
        png_bytes = b'\x89PNG\r\n\x1a\n' + b'\x00' * 32
        import base64
        def fake_post(url, headers, body, **kw):
            seen.append((url, json.loads(body)))
            if 'gemini-3-pro-image' in url:
                return {'candidates': [{'content': {'parts': [{'inlineData': {'mimeType': 'image/png', 'data': base64.b64encode(png_bytes).decode()}}]}}]}
            raise imgapi.Failed('err', code=500)
        with patch.object(imgapi, 'rotated_gemini_keys', return_value=[('primary', 'k1')]), patch.object(imgapi, 'post', side_effect=fake_post):
            disp, _ = imgapi.render_pro('精修画面', '3:4', [], out_png)
        assert 'Nano Banana Pro' in disp and seen[0][1]['generationConfig']['imageConfig']['imageSize'] == '2K', (disp, seen)

        seen_oai = []
        def fake_oai(url, headers, body, **kw):
            seen_oai.append((url, json.loads(body)))
            return {'data': [{'b64_json': base64.b64encode(png_bytes).decode()}]}
        with patch.object(imgapi, 'rotated_gemini_keys', return_value=[]), patch.object(imgapi, 'has_vertex_image', return_value=False), \
             patch.object(imgapi, 'vertex_project', return_value=''), patch.object(imgapi, 'openai_keys', return_value=[('primary', 'ok1')]), \
             patch.object(imgapi, 'post', side_effect=fake_oai):
            disp2, _ = imgapi.render_pro('精修画面', '3:4', [], out_png)
        assert 'High' in disp2 and seen_oai[0][1].get('quality') == 'high', (disp2, seen_oai)

    # 3. HTTP POST /api/refine: Route B (upscale) + Route A (remaster) + non-Flow rejection + visitor isolation.
    with tempfile.TemporaryDirectory(prefix='feimu-ref-http-') as td:
        root = Path(td)
        server.DATA = server.KEYS = root
        server.ORIGIN = 'http://127.0.0.1'
        server.PUBLIC_ORIGIN = 'http://127.0.0.1'
        server.setup()
        sample_mp4 = b'\x00\x00\x00\x18ftypmp42' + b'\x00' * 128
        sample_png = b'\x89PNG\r\n\x1a\n' + b'\x00' * 128
        import hashlib
        mp4_sha = hashlib.sha256(sample_mp4).hexdigest()
        png_sha = hashlib.sha256(sample_png).hexdigest()
        t = server.now()
        vis_a = server.digest('a' * 64)
        vis_b = server.digest('b' * 64)
        with server.db() as c:
            c.execute("INSERT INTO flow_status(id,seen,auth,model,image_model,cap,video_api,image_gemini,image_openai) VALUES(1,?,1,'Flow Omni 1.2 Flash','Flow Nano Banana 2.1',100,1,1,1)", (t,))
            c.execute("INSERT INTO jobs(id,visitor,brief,prompt,seconds,total_seconds,state,progress,shots,aspect,renderer,engine,gpu,quality,precision,media_sha,created,updated) VALUES('vflow1',?,'台岛之恋','台岛之恋',15,15,'done',100,?,'portrait','flow','auto','Flow Omni 1.2 Flash','hd_fast','quantized',?,?,?)",
                      (vis_a, json.dumps([{'prompt': '台北夜市重逢', 'seconds': 15}]), mp4_sha, t, t))
            c.execute("INSERT INTO jobs(id,visitor,brief,prompt,seconds,total_seconds,state,progress,shots,aspect,renderer,engine,gpu,quality,precision,media_sha,created,updated) VALUES('vapi1',?,'海风','海风',15,15,'done',100,?,'portrait','flow','api','Vertex AI · Omni 1.2 Flash','hd_fast','quantized',?,?,?)",
                      (vis_a, json.dumps([{'prompt': '海边夕阳', 'seconds': 15}]), mp4_sha, t, t))
            c.execute("INSERT INTO jobs(id,visitor,brief,prompt,seconds,total_seconds,state,progress,shots,aspect,renderer,engine,gpu,quality,precision,media_sha,created,updated) VALUES('img1',?,'冷萃咖啡瓶','冷萃咖啡瓶',0,0,'done',100,?,'portrait','flow','auto','OpenAI GPT Image 2.6 Sunburst','standard','image-bf16',?,?,?)",
                      (vis_a, json.dumps([{'prompt': '粗陶冷萃咖啡瓶', 'seconds': 0}]), png_sha, t, t))
        media.path(root, 'vflow1', False).write_bytes(sample_mp4)
        media.path(root, 'vapi1', False).write_bytes(sample_mp4)
        media.path(root, 'img1', True).write_bytes(sample_png)

        srv = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            hdr_a = {'Origin': 'http://127.0.0.1', 'Cookie': 'h3_vid=' + 'a' * 64}
            hdr_b = {'Origin': 'http://127.0.0.1', 'Cookie': 'h3_vid=' + 'b' * 64}
            # Visitor B cannot refine Visitor A's work
            code, _ = req(port, 'POST', '/api/refine', {'source_job_id': 'vflow1', 'mode': 'upscale'}, hdr_b)
            assert code == 404, code
            # Non-Flow video rejects lossless upscale cleanly (never fake FFmpeg)
            code, raw = req(port, 'POST', '/api/refine', {'source_job_id': 'vapi1', 'mode': 'upscale'}, hdr_a)
            assert code == 400 and '高阶模型重拍' in raw.decode('utf-8'), (code, raw)
            # Flow video upscale queues refine_upscale on flow engine
            code, raw = req(port, 'POST', '/api/refine', {'source_job_id': 'vflow1', 'mode': 'upscale'}, hdr_a)
            assert code == 200, (code, raw)
            j_up = json.loads(raw)['job']
            assert j_up['refine_mode'] == 'upscale' and j_up['engine'] == 'flow' and j_up['shots'][0]['refine_source'] == 'vflow1', j_up
            # Image upscale queues refine_upscale with source PNG copied to refs
            code, raw = req(port, 'POST', '/api/refine', {'source_job_id': 'img1', 'mode': 'upscale'}, hdr_a)
            assert code == 200, (code, raw)
            j_iup = json.loads(raw)['job']
            assert j_iup['refine_mode'] == 'upscale' and j_iup['refs'] >= 1, j_iup
            # Route A remaster invokes Gemini 4 Neon multimodal critique
            import inspire_fast
            with patch.object(inspire_fast, '_call_fast_json', return_value=({'prompts': ['高阶胶片质感台北夜市重逢'], 'summary': '强化暗部光学与人物细节'}, {'provider': 'gemini', 'model': 'gemini-4-neon'})):
                code, raw = req(port, 'POST', '/api/refine', {'source_job_id': 'vflow1', 'mode': 'remaster', 'note': '暗部更有胶片感'}, hdr_a)
            assert code == 200, (code, raw)
            j_re = json.loads(raw)['job']
            assert j_re['refine_mode'] == 'remaster' and '胶片质感' in j_re['shots'][0]['prompt'], j_re
        finally:
            srv.shutdown()
            srv.server_close()

    print('PASS validate_refine: Flow catalog lookup, Pro 2K/High image chain, Route A Neon remaster, Route B lossless upscale, isolation')


if __name__ == '__main__':
    run()
