"""Unit & HTTP tests for universal GPU 2K/4K lossless refinement (Route B) and Neon+Pro remaster (Route A)."""
import base64
import hashlib
import http.client
import json
import os
import sqlite3
import struct
import subprocess
import tempfile
import threading
import zlib
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import imgapi
import media
import refine
import refine_gpu_remote
import refine_gpu_service
import server


def make_valid_png(w=64, h=64):
    raw = b"".join(b"\x00" + b"\x80\x90\xa0" * w for _ in range(h))
    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


def req(port, method, path, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    hdrs = dict(headers or {})
    raw = None
    if body is not None:
        raw = json.dumps(body).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    conn.request(method, path, body=raw, headers=hdrs)
    r = conn.getresponse()
    data = r.read()
    conn.close()
    return r.status, data


def run():
    # 1. Exact aspect-preserving 2K / 4K target dimensions for video & image (always even, <= 32MP)
    assert refine_gpu_remote.target_dims(720, 1280, "2k", False) == (1440, 2560)
    assert refine_gpu_remote.target_dims(720, 1280, "4k", False) == (2160, 3840)
    assert refine_gpu_remote.target_dims(1280, 720, "2k", False) == (2560, 1440)
    assert refine_gpu_remote.target_dims(1280, 720, "4k", False) == (3840, 2160)
    assert refine_gpu_remote.target_dims(1024, 1536, "2k", True) == (1706, 2560)
    assert refine_gpu_remote.target_dims(1024, 1536, "4k", True) == (2730, 4096)

    # 2. find_flow_assets maps historical Flow scratch paths accurately across multiple accounts.
    with tempfile.TemporaryDirectory(prefix="feimu-ref-cat-") as td:
        h1 = Path(td) / "acct1"
        h1.mkdir()
        c = sqlite3.connect(h1 / "gflow.db")
        c.executescript("""
            CREATE TABLE assets(id INTEGER PRIMARY KEY, profile_name TEXT, flow_project_id TEXT, flow_media_id TEXT, kind TEXT, model TEXT);
            CREATE TABLE local_files(id INTEGER PRIMARY KEY, asset_id INTEGER, path TEXT);
            INSERT INTO assets VALUES(1,'studio-server','proj-a','11111111-1111-1111-1111-111111111111','video','omni_1_2_flash');
            INSERT INTO assets VALUES(2,'studio-server','proj-b','22222222-2222-2222-2222-222222222222','video','omni_1_2_flash');
            INSERT INTO local_files VALUES(1,1,'/var/lib/h3-studio/flow-scratch/abc123/0.mp4');
            INSERT INTO local_files VALUES(2,2,'/var/lib/h3-studio/flow-scratch/abc123/1.mp4');
        """)
        c.close()
        found = refine.find_flow_assets("abc123", [("studio-server", str(h1))])
        assert len(found) == 2 and found[0]["shot_ix"] == 0 and found[1]["media_id"].startswith("22222222"), found

    # 3. imgapi.render_pro calls gemini-3-pro-image with imageSize=2K and falls back to OpenAI quality=high.
    with tempfile.TemporaryDirectory(prefix="feimu-ref-pro-") as td:
        out_png = Path(td) / "out.png"
        seen = []
        png_bytes = make_valid_png(16, 16)

        def fake_post(url, headers, body, **kw):
            seen.append((url, json.loads(body)))
            if "gemini-3-pro-image" in url:
                return {"candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "image/png", "data": base64.b64encode(png_bytes).decode()}}]}}]}
            raise imgapi.Failed("err", code=500)

        with patch.object(imgapi, "rotated_gemini_keys", return_value=[("primary", "k1")]), patch.object(imgapi, "post", side_effect=fake_post):
            disp, _ = imgapi.render_pro("精修画面", "3:4", [], out_png)
        assert "Nano Banana Pro" in disp and seen[0][1]["generationConfig"]["imageConfig"]["imageSize"] == "2K", (disp, seen)

        seen_oai = []

        def fake_oai(url, headers, body, **kw):
            seen_oai.append((url, json.loads(body)))
            return {"data": [{"b64_json": base64.b64encode(png_bytes).decode()}]}

        with patch.object(imgapi, "rotated_gemini_keys", return_value=[]), patch.object(imgapi, "has_vertex_image", return_value=False), \
             patch.object(imgapi, "vertex_project", return_value=""), patch.object(imgapi, "openai_keys", return_value=[("primary", "ok1")]), \
             patch.object(imgapi, "post", side_effect=fake_oai):
            disp2, _ = imgapi.render_pro("精修画面", "3:4", [], out_png)
        assert "High" in disp2 and seen_oai[0][1].get("quality") == "high", (disp2, seen_oai)

    # 4. HTTP POST /api/refine: universal 2K/4K GPU upscale for Flow + Vertex/API video + OpenAI image + Route A + GPU daemon lifecycle.
    with tempfile.TemporaryDirectory(prefix="feimu-ref-http-") as td:
        root = Path(td)
        server.DATA = server.KEYS = root
        server.ORIGIN = "http://127.0.0.1"
        server.PUBLIC_ORIGIN = "http://127.0.0.1"
        server.setup()
        refine_gpu_service.DATA = refine_gpu_service.KEYS = root
        refine_gpu_service.DB = root / "studio.sqlite"

        sample_mp4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 128
        sample_png = make_valid_png(96, 128)
        mp4_sha = hashlib.sha256(sample_mp4).hexdigest()
        png_sha = hashlib.sha256(sample_png).hexdigest()
        t = server.now()
        vis_a = server.digest("a" * 64)
        vis_b = server.digest("b" * 64)
        with server.db() as c:
            c.execute("INSERT INTO flow_status(id,seen,auth,model,image_model,cap,video_api,image_gemini,image_openai) VALUES(1,?,0,'Flow Omni 1.2 Flash','Flow Nano Banana 3',100,1,1,1)", (t,))
            c.execute("INSERT INTO jobs(id,visitor,brief,prompt,seconds,total_seconds,state,progress,shots,aspect,renderer,engine,gpu,quality,precision,media_sha,created,updated) VALUES('vflow1',?,'台岛之恋','台岛之恋',15,15,'done',100,?,'portrait','flow','auto','Flow Omni 1.2 Flash','hd_fast','quantized',?,?,?)",
                      (vis_a, json.dumps([{"prompt": "台北夜市重逢", "seconds": 15}]), mp4_sha, t, t))
            c.execute("INSERT INTO jobs(id,visitor,brief,prompt,seconds,total_seconds,state,progress,shots,aspect,renderer,engine,gpu,quality,precision,media_sha,created,updated) VALUES('vapi1',?,'海风','海风',15,15,'done',100,?,'portrait','flow','api','Vertex AI · Omni 1.2 Flash','hd_fast','quantized',?,?,?)",
                      (vis_a, json.dumps([{"prompt": "海边夕阳", "seconds": 15}]), mp4_sha, t, t))
            c.execute("INSERT INTO jobs(id,visitor,brief,prompt,seconds,total_seconds,state,progress,shots,aspect,renderer,engine,gpu,quality,precision,media_sha,created,updated) VALUES('img1',?,'冷萃咖啡瓶','冷萃咖啡瓶',0,0,'done',100,?,'portrait','flow','auto','OpenAI GPT Image 2.6 Sunburst','standard','image-bf16',?,?,?)",
                      (vis_a, json.dumps([{"prompt": "粗陶冷萃咖啡瓶", "seconds": 0}]), png_sha, t, t))
        media.path(root, "vflow1", False).write_bytes(sample_mp4)
        media.path(root, "vapi1", False).write_bytes(sample_mp4)
        media.path(root, "img1", True).write_bytes(sample_png)

        srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            hdr_a = {"Origin": "http://127.0.0.1", "Cookie": "h3_vid=" + "a" * 64}
            hdr_b = {"Origin": "http://127.0.0.1", "Cookie": "h3_vid=" + "b" * 64}

            # Modal-open prewarm endpoint writes atomic refine-prewarm.json and requires valid visitor/origin
            code_pw0, _ = req(port, "POST", "/api/refine/prewarm", {}, {"Origin": "http://127.0.0.1"})
            assert code_pw0 == 401, code_pw0
            code_pw, raw_pw = req(port, "POST", "/api/refine/prewarm", {}, hdr_a)
            assert code_pw == 200 and json.loads(raw_pw).get("ok") is True, (code_pw, raw_pw)
            assert refine_gpu_service.prewarm_until() > server.now()
            refine_gpu_service.clear_prewarm_signal()
            assert refine_gpu_service.prewarm_until() == 0

            # Visitor B cannot refine Visitor A's work
            code, _ = req(port, "POST", "/api/refine", {"source_job_id": "vflow1", "mode": "upscale", "target_res": "2k"}, hdr_b)
            assert code == 404, code

            # Non-Flow Vertex/Gemini API video MUST succeed on universal lossless 2K GPU upscale even with Flow offline!
            code, raw = req(port, "POST", "/api/refine", {"source_job_id": "vapi1", "mode": "upscale", "target_res": "2k"}, hdr_a)
            assert code == 200, (code, raw)
            j_api = json.loads(raw)["job"]
            assert j_api["renderer"] == "refine_gpu" and j_api["quality"] == "refine_2k" and j_api["refine_mode"] == "upscale" and j_api["refine_res"] == "2k", j_api
            assert j_api["precision"] == "refine-gpu" and j_api["shots"][0]["refine_source"] == "vapi1", j_api

            # Flow video 4K lossless GPU upscale queues refine_4k on refine_gpu
            code, raw = req(port, "POST", "/api/refine", {"source_job_id": "vflow1", "mode": "upscale", "target_res": "4k"}, hdr_a)
            assert code == 200, (code, raw)
            j_4k = json.loads(raw)["job"]
            assert j_4k["renderer"] == "refine_gpu" and j_4k["quality"] == "refine_4k" and j_4k["refine_res"] == "4k", j_4k

            # OpenAI API image 4K lossless GPU upscale queues refine_4k on refine_gpu with precision='image-bf16'
            code, raw = req(port, "POST", "/api/refine", {"source_job_id": "img1", "mode": "upscale", "target_res": "4k"}, hdr_a)
            assert code == 200, (code, raw)
            j_img = json.loads(raw)["job"]
            assert j_img["renderer"] == "refine_gpu" and j_img["kind"] == "image" and j_img["quality"] == "refine_4k", j_img

            # Verify refine_gpu_service claim -> progress -> requeue -> claim -> finish lifecycle on image 4K
            claimed1 = refine_gpu_service.claim_next_job()
            assert claimed1["id"] == j_api["id"], claimed1
            assert refine_gpu_service.update_job_progress(claimed1["id"], claimed1["lease"], 42, "GPU 2K 无损精修中 42%")
            refine_gpu_service.fail_or_requeue(claimed1["id"], claimed1["lease"], "transient gpu error", retryable=True)
            with server.db() as c:
                r_re = c.execute("SELECT state, tries FROM jobs WHERE id=?", (claimed1["id"],)).fetchone()
                assert r_re["state"] == "queued" and r_re["tries"] == 1, dict(r_re)
            # Claim remaining jobs until we finish j_img with a real valid PNG and verify media serving!
            with server.db() as c:
                c.execute("UPDATE jobs SET state='failed' WHERE id IN (?,?)", (j_api["id"], j_4k["id"]))
            claimed_img = refine_gpu_service.claim_next_job()
            assert claimed_img["id"] == j_img["id"], claimed_img
            tmp_png = root / "media" / "test_out.part"
            tmp_png.write_bytes(make_valid_png(64, 96))
            ok_fin = refine_gpu_service.finish_job(
                claimed_img["id"], claimed_img["lease"], True, tmp_png, "", "4k",
                {"width": 2730, "height": 4096, "gpu": "Tesla T4", "engine": "NomosUni SPAN"}, 2400,
            )
            assert ok_fin and media.path(root, claimed_img["id"], True).is_file()
            code_m, raw_m = req(port, "GET", f"/api/media/{claimed_img['id']}", headers=hdr_a)
            assert code_m == 200 and raw_m.startswith(b"\x89PNG"), (code_m, len(raw_m))

            # Route A remaster stays independent & invokes Gemini 4 Neon multimodal critique
            import inspire_fast
            with patch.object(inspire_fast, "_call_fast_json", return_value=({"prompts": ["高阶胶片质感台北夜市重逢"], "summary": "强化暗部光学与人物细节"}, {"provider": "gemini", "model": "gemini-4-neon"})):
                code, raw = req(port, "POST", "/api/refine", {"source_job_id": "vflow1", "mode": "remaster", "note": "暗部更有胶片感"}, hdr_a)
            assert code == 200, (code, raw)
            j_re = json.loads(raw)["job"]
            assert j_re["refine_mode"] == "remaster" and j_re["renderer"] == "flow" and "胶片质感" in j_re["shots"][0]["prompt"], j_re

            # Redraws stop before planning if Flow is unavailable, even with API credentials.
            redraw = {"source_job_id": "img1", "mode": "remaster"}
            with patch.object(refine, "build_remaster_plan") as plan:
                assert req(port, "POST", "/api/refine", redraw, hdr_a)[0] == 503
                plan.assert_not_called()
                with server.db() as c:
                    c.execute("UPDATE flow_status SET auth=1")
                plan.return_value = ([dict(prompt="redraw", seconds=0, model="nano-pro")], "test", None)
                with patch.object(server.strict_flow, "available", return_value=True):
                    code, raw = req(port, "POST", "/api/refine", redraw, hdr_a)
            assert code == 200, (code, raw)
            image = json.loads(raw)["job"]
            assert image["engine"] == "flow" and image["shots"][0]["model"] == "nano3"
            assert "Nano Banana 3" in image["message"]
            with server.ro_db() as c:
                assert c.execute("SELECT strict_flow FROM jobs WHERE id=?", (image["id"],)).fetchone()[0] == 1
            import flow_worker as fw
            rendered = root / "flow.png"
            rendered.write_bytes(make_valid_png(96, 128))
            with patch.object(fw, "render", return_value=rendered) as render, \
                    patch.object(fw, "beat"), patch.object(imgapi, "render_pro") as api_pro:
                def run_redraw():
                    return refine.run_image_refine(image, "refine_pro", image["shots"][0], "redraw",
                        "3:4", [media.path(root, "img1", True)], root / "redrawn.png", root,
                        image["engine"], False, True, fw.render, fw.image_args, fw.run,
                        fw.beat, fw.discover_slots, "fixture", str(root))
                label, _, _, usage = run_redraw()
                args = render.call_args.args[1]
                assert args[args.index("--model")+1] == usage["model"] == "nano3" and "Nano Banana 3" in label
                render.side_effect = fw.ClipError("unavailable")
                try:
                    run_redraw()
                except fw.ClipError:
                    pass
                else:
                    raise AssertionError("a failed Flow image must not switch providers")
                api_pro.assert_not_called()

            # The API-only policy pins new remasters before planning. Original images
            # are retained as edit inputs and the browser worker cannot claim them.
            (root / "image-api-only").touch()
            with patch.object(refine, "build_remaster_plan", return_value=(
                    [dict(prompt="redraw", seconds=0, model="nano-pro")], "test", None)), \
                    patch.object(server.strict_flow, "available", return_value=True):
                code, raw = req(port, "POST", "/api/refine", redraw, hdr_a)
            assert code == 200, (code,raw)
            new = json.loads(raw)["job"]
            assert new["engine"] == "image-api" and "model" not in new["shots"][0] and new["refs"]
            with server.db() as c:
                c.execute("UPDATE jobs SET state='cancelled' WHERE state='queued' AND id!=?", (new["id"],))
            with patch.object(imgapi, "openai_keys", return_value=[("test", "local")]):
                assert not fw.claim(flow_only=True)
                claimed = fw.claim(api_only=True)
                assert claimed and claimed["id"] == new["id"]
                def reply(*args, **kwargs):
                    assert kwargs["quality"] == "high" and args[3]
                    imgapi._set_usage(dict(provider='openai',model=imgapi.OPENAI_MODEL,image_count=1))
                    return sample_png
                with patch.object(imgapi, "openai_once", side_effect=reply) as generate, \
                        patch.object(fw, "render") as browser, patch.object(imgapi, "gemini_keys", return_value=[]):
                    fw.work(claimed)
                    generate.assert_called_once()
                    browser.assert_not_called()
                with server.ro_db() as c:
                    assert c.execute("SELECT state FROM jobs WHERE id=?", (new["id"],)).fetchone()[0] == "done"
            (root / "image-api-only").unlink()

            # 5. Real ffmpeg tests: Grab video last frame (/api/refs/from-job) + Lossless multi-clip stitch (/api/stitch)
            mp4_a = root / "clip_a.mp4"
            mp4_b = root / "clip_b.mp4"
            mp4_hi = root / "clip_hi.mp4"
            for fp, color, sz in [(mp4_a, "red", "160x284"), (mp4_b, "blue", "160x284"), (mp4_hi, "green", "320x568")]:
                subprocess.run([
                    "ffmpeg", "-y", "-nostdin", "-loglevel", "error",
                    "-f", "lavfi", "-i", f"color=c={color}:s={sz}:d=1.2:r=24",
                    "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo:d=1.2",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(fp),
                ], check=True)
            for jid_c, fp_c in [("clipA", mp4_a), ("clipB", mp4_b), ("clipHi", mp4_hi)]:
                raw_c = fp_c.read_bytes()
                sha_c = hashlib.sha256(raw_c).hexdigest()
                media.path(root, jid_c, False).write_bytes(raw_c)
                with server.db() as c:
                    c.execute(
                        "INSERT INTO jobs(id,visitor,brief,prompt,seconds,total_seconds,state,progress,shots,aspect,renderer,engine,gpu,quality,precision,media_sha,created,updated) VALUES(?,?,?,?,'1','1','done',100,?,'portrait','flow','auto','Flow Omni 1.2 Flash','hd_fast','quantized',?,?,?)",
                        (jid_c, vis_a, jid_c, jid_c, json.dumps([{"prompt": jid_c, "seconds": 1}]), sha_c, t, t),
                    )

            # Visitor B blocked from grabbing Visitor A's video last frame
            code_lfb, _ = req(port, "POST", "/api/refs/from-job", {"job_id": "clipA"}, hdr_b)
            assert code_lfb == 404, code_lfb
            # Visitor A grabs real PNG last frame + thumb_data from MP4 video
            code_lf, raw_lf = req(port, "POST", "/api/refs/from-job", {"job_id": "clipA"}, hdr_a)
            assert code_lf == 200, (code_lf, raw_lf)
            lf_obj = json.loads(raw_lf)
            assert lf_obj.get("id") and lf_obj.get("thumb_data", "").startswith("data:image/jpeg;base64,"), lf_obj

            # Same-spec lossless stitch uses zero-reencode stream_copy!
            code_st1, raw_st1 = req(port, "POST", "/api/stitch", {"job_ids": ["clipA", "clipB"], "title": "双镜直拼"}, hdr_a)
            assert code_st1 == 200, (code_st1, raw_st1)
            st1 = json.loads(raw_st1)
            assert st1["stitch"]["mode"] == "stream_copy" and st1["job"]["state"] == "done" and st1["job"]["media_ready"], st1
            code_st_m, raw_st_m = req(port, "GET", f"/api/media/{st1['job']['id']}", headers=hdr_a)
            assert code_st_m == 200 and len(raw_st_m) > 2000, (code_st_m, len(raw_st_m))

            # Mixed-resolution + crossfade stitch preserves highest resolution (320x568) in crf15_master mode
            code_st2, raw_st2 = req(port, "POST", "/api/stitch", {"job_ids": ["clipA", "clipHi"], "crossfade": True}, hdr_a)
            assert code_st2 == 200, (code_st2, raw_st2)
            st2 = json.loads(raw_st2)
            assert st2["stitch"]["mode"] == "crf15_master" and st2["stitch"]["w"] == 320 and st2["stitch"]["h"] == 568, st2

            # Visitor B cannot stitch Visitor A's videos
            code_stb, _ = req(port, "POST", "/api/stitch", {"job_ids": ["clipA", "clipB"]}, hdr_b)
            assert code_stb == 404, code_stb

            # 6. Performance guarantees (clean71): ro_db enforces read-only, composite indexes exist,
            #    /api/state slims older jobs & strips video h3_prompt while preserving image h3_prompt and /api/creation full shots,
            #    and zero-lock precheck still triggers cleanup() when a running lease expires.
            with server.ro_db() as roc:
                idx_names = {r[0] for r in roc.execute("SELECT name FROM sqlite_master WHERE type='index'")}
                for want_idx in ("jobs_visitor_prec_created", "jobs_visitor_created", "jobs_prec_created", "jobs_renderer_state_created", "jobs_created_desc"):
                    assert want_idx in idx_names, (want_idx, idx_names)
                write_blocked = False
                try:
                    roc.execute("DELETE FROM jobs WHERE id='nonexistent'")
                except sqlite3.OperationalError:
                    write_blocked = True
                assert write_blocked, "ro_db() must enforce PRAGMA query_only=ON"

            old_t = t - 100
            with server.db() as c:
                c.execute(
                    "INSERT INTO jobs(id,visitor,brief,prompt,seconds,total_seconds,state,progress,shots,aspect,renderer,engine,gpu,quality,precision,media_sha,created,updated) VALUES('oldvid1',?,'老视频创意','老视频创意',15,15,'done',100,?,'portrait','flow','auto','Flow','hd_fast','quantized',?,?,?)",
                    (vis_a, json.dumps([{"prompt": "中文分镜描述", "h3_prompt": "HUGE_ENGLISH_VIDEO_PROMPT", "prompt_guides": {"x": 1}, "seconds": 15}]), mp4_sha, old_t, old_t),
                )
                c.execute(
                    "INSERT INTO jobs(id,visitor,brief,prompt,seconds,total_seconds,state,progress,shots,aspect,renderer,engine,gpu,quality,precision,media_sha,created,updated) VALUES('newvid1',?,'新视频创意','新视频创意',15,15,'done',100,?,'portrait','flow','auto','Flow','hd_fast','quantized',?,?,?)",
                    (vis_a, json.dumps([{"prompt": "新视频分镜", "h3_prompt": "SECRET_VIDEO_H3", "seconds": 15}]), mp4_sha, t + 50, t + 50),
                )
                c.execute(
                    "INSERT INTO jobs(id,visitor,brief,prompt,seconds,total_seconds,state,progress,shots,aspect,renderer,engine,gpu,quality,precision,media_sha,created,updated) VALUES('newimg1',?,'新图片创意','新图片创意',0,0,'done',100,?,'portrait','flow','auto','OpenAI','standard','image-bf16',?,?,?)",
                    (vis_a, json.dumps([{"prompt": "中文图描述", "h3_prompt": "KEEP_IMAGE_FULL_PROMPT", "seconds": 0}]), png_sha, t + 50, t + 50),
                )
                c.execute(
                    "INSERT INTO jobs(id,visitor,brief,prompt,seconds,total_seconds,state,progress,shots,aspect,renderer,engine,gpu,quality,precision,deadline,created,updated) VALUES('expjob1',?,'过期任务','过期任务',15,15,'running',10,?,'portrait','h3','h3','A100','hd_fast','quantized',?,?,?)",
                    (vis_a, json.dumps([{"prompt": "过期分镜", "h3_prompt": "EXP_H3", "seconds": 15}]), t - 5, t + 10, t),
                )
            code_st, raw_st = req(port, "GET", "/api/state", headers=hdr_a)
            assert code_st == 200, (code_st, raw_st)
            st_jobs = {j["id"]: j for j in json.loads(raw_st)["jobs"]}
            # Expired running lease was requeued via zero-lock precheck -> cleanup()
            assert st_jobs["expjob1"]["state"] == "queued", st_jobs["expjob1"]
            # Older done video is slimmed: no duplicate prompt, shots_slim=True, no h3_prompt or shot text
            assert st_jobs["oldvid1"].get("shots_slim") is True and "prompt" not in st_jobs["oldvid1"], st_jobs["oldvid1"]
            assert "prompt" not in st_jobs["oldvid1"]["shots"][0] and "h3_prompt" not in st_jobs["oldvid1"]["shots"][0] and st_jobs["oldvid1"]["shots"][0]["seconds"] == 15, st_jobs["oldvid1"]["shots"]
            # Newest image preserves image h3_prompt; newest video strips video h3_prompt
            assert st_jobs["newimg1"]["shots"][0].get("h3_prompt") == "KEEP_IMAGE_FULL_PROMPT", st_jobs["newimg1"]["shots"]
            assert st_jobs["newvid1"]["shots"][0].get("prompt") == "新视频分镜" and "h3_prompt" not in st_jobs["newvid1"]["shots"][0], st_jobs["newvid1"]["shots"]
            # GET /api/creation/<id> hydrates full shots for oldvid1 (without video h3_prompt/prompt_guides)
            old_id_hex = "a1b2c3d4" * 4
            with server.db() as c:
                c.execute("UPDATE jobs SET id=? WHERE id='oldvid1'", (old_id_hex,))
            code_cr, raw_cr = req(port, "GET", f"/api/creation/{old_id_hex}", headers=hdr_a)
            assert code_cr == 200, (code_cr, raw_cr)
            cr_job = json.loads(raw_cr)["job"]
            assert not cr_job.get("shots_slim") and cr_job["shots"][0]["prompt"] == "中文分镜描述" and "h3_prompt" not in cr_job["shots"][0] and "prompt_guides" not in cr_job["shots"][0], cr_job
            # Internal worker jobrow() still maps video h3_prompt into shot.prompt
            with server.ro_db() as roc:
                r_int = roc.execute("SELECT * FROM jobs WHERE id=?", (old_id_hex,)).fetchone()
                j_int = server.jobrow(r_int, internal=True)
                assert j_int["shots"][0]["prompt"] == "HUGE_ENGLISH_VIDEO_PROMPT", j_int

            # 7. Soft archive & restore + X-Accel-Redirect zero-copy local media/thumbs + static bundler (clean72)
            # Visitor B cannot archive Visitor A's job
            code_ab, _ = req(port, "POST", "/api/jobs/archive", {"id": "newvid1", "archived": True}, hdr_b)
            assert code_ab == 404, code_ab
            # Running/queued active job cannot be archived
            code_aq, _ = req(port, "POST", "/api/jobs/archive", {"id": "expjob1", "archived": True}, hdr_a)
            assert code_aq == 409, code_aq
            # Visitor A archives newvid1 -> disappears from /api/state, shows in archived_count & /api/jobs/archived
            code_a1, raw_a1 = req(port, "POST", "/api/jobs/archive", {"id": "newvid1", "archived": True}, hdr_a)
            assert code_a1 == 200 and json.loads(raw_a1).get("archived") is True, (code_a1, raw_a1)
            code_st2, raw_st2 = req(port, "GET", "/api/state", headers=hdr_a)
            st2_obj = json.loads(raw_st2)
            assert st2_obj["archived_count"] == 1 and all(x["id"] != "newvid1" for x in st2_obj["jobs"]), st2_obj["archived_count"]
            code_al, raw_al = req(port, "GET", "/api/jobs/archived", headers=hdr_a)
            assert code_al == 200 and [x["id"] for x in json.loads(raw_al)["jobs"]] == ["newvid1"], raw_al
            # Restore newvid1 -> returns to /api/state, archived_count drops to 0
            code_a0, _ = req(port, "POST", "/api/jobs/archive", {"id": "newvid1", "archived": False}, hdr_a)
            assert code_a0 == 200, code_a0
            code_st3, raw_st3 = req(port, "GET", "/api/state", headers=hdr_a)
            st3_obj = json.loads(raw_st3)
            assert st3_obj["archived_count"] == 0 and any(x["id"] == "newvid1" for x in st3_obj["jobs"])

            # Local X-Accel-Redirect zero-copy path returns internal /_h3_local/... header with 0 body
            conn_acc = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            conn_acc.request("GET", "/api/media/clipA", headers={**hdr_a, "X-H3-Accel-Local": "1"})
            resp_acc = conn_acc.getresponse()
            body_acc = resp_acc.read()
            conn_acc.close()
            want_accel = "/_h3_local/media/" + media.path(root, "clipA", False).name
            assert resp_acc.status == 200 and resp_acc.getheader("X-Accel-Redirect") == want_accel and body_acc == b"", (resp_acc.status, resp_acc.getheader("X-Accel-Redirect"), want_accel, len(body_acc))

            # 8. Backend pagination, GET /api/jobs, slim topics + GET /api/topics/<id>, and <1ms fast ETag (clean73)
            with server.db() as c:
                # Settle all active jobs so active_cnt=0 and fast f1- ETag path activates cleanly
                c.execute("UPDATE jobs SET state='failed', message='测试失败记录', updated=? WHERE state IN ('planning','queued','running')", (t - 400,))
                for idx_p in range(4):
                    c.execute(
                        "INSERT INTO jobs(id,visitor,brief,prompt,seconds,total_seconds,state,progress,shots,aspect,renderer,engine,gpu,quality,precision,media_sha,created,updated) VALUES(?,?,?,?,10,10,'done',100,'[]','landscape','flow','auto','Flow','hd_fast','quantized',?,?,?)",
                        (f"pgvid{idx_p}", vis_a, f"分页视频样本 {idx_p} 霓虹雨夜", f"分页视频样本 {idx_p} 霓虹雨夜", mp4_sha, t + 100 + idx_p, t + 100 + idx_p),
                    )
                    (root / "media" / (media.path(root, f"pgvid{idx_p}", False).name)).write_bytes((root / "media" / media.path(root, "clipA", False).name).read_bytes())
                # Two topics: newer active topic links older job `old_id_hex`; older topic should return as _stub
                t_old = {"id": "topic-old-stub", "title": "旧方案", "brief": "很长的旧方案背景" * 30, "directions": [{"id": "d_old", "title": "老方向", "imageJobs": [{"id": "img1", "token": ""}]}], "updatedAt": 1700000001000}
                t_new = {"id": "topic-cur-full", "title": "当前方案", "brief": "当前激活主题", "directions": [{"id": "d_cur", "title": "当前方向", "videoJobs": [{"id": old_id_hex, "token": ""}]}], "updatedAt": 1700000002000}
                c.execute("INSERT INTO topics(id,visitor,title,data,updated) VALUES(?,?,?,?,?)", (t_old["id"], vis_a, t_old["title"], json.dumps(t_old, ensure_ascii=False), t_old["updatedAt"]))
                c.execute("INSERT INTO topics(id,visitor,title,data,updated) VALUES(?,?,?,?,?)", (t_new["id"], vis_a, t_new["title"], json.dumps(t_new, ensure_ascii=False), t_new["updatedAt"]))

            code_p1, raw_p1 = req(port, "GET", "/api/state?page_size=4", headers=hdr_a)
            assert code_p1 == 200, (code_p1, raw_p1)
            p1 = json.loads(raw_p1)
            assert p1["paged"] is True and p1["page_size"] == 4, p1
            p1_vids = [x for x in p1["jobs"] if x["kind"] == "video"]
            assert len(p1_vids) == 4, len(p1_vids)
            assert p1["job_counts"]["video"]["all"] >= 7 and p1["job_counts"]["video"]["failed"] >= 1, p1["job_counts"]
            assert p1["etag"].startswith("f1-"), p1["etag"]
            # Active topic is full; non-active topic is a slim stub with _dir_count and _cover_job; pinned_jobs includes old_id_hex
            t_by_id = {x["id"]: x for x in p1["topics"]}
            assert not t_by_id["topic-cur-full"].get("_stub") and len(t_by_id["topic-cur-full"]["directions"]) == 1
            assert t_by_id["topic-old-stub"].get("_stub") is True and t_by_id["topic-old-stub"]["_dir_count"] == 1 and t_by_id["topic-old-stub"]["directions"] == [] and t_by_id["topic-old-stub"].get("_cover_job", {}).get("id") == "img1", t_by_id["topic-old-stub"]
            assert any(x["id"] == old_id_hex for x in p1["pinned_jobs"]), p1["pinned_jobs"]

            # Fast f1- ETag hit returns unchanged=True; DB mutation immediately busts ETag
            code_hit, raw_hit = req(port, "GET", f"/api/state?page_size=4&etag={p1['etag']}", headers=hdr_a)
            assert code_hit == 200 and json.loads(raw_hit).get("unchanged") is True, raw_hit
            req(port, "POST", "/api/jobs/archive", {"id": "pgvid0", "archived": True}, hdr_a)
            code_bust, raw_bust = req(port, "GET", f"/api/state?page_size=4&etag={p1['etag']}", headers=hdr_a)
            bust_obj = json.loads(raw_bust)
            assert code_bust == 200 and not bust_obj.get("unchanged") and bust_obj["etag"] != p1["etag"], bust_obj
            req(port, "POST", "/api/jobs/archive", {"id": "pgvid0", "archived": False}, hdr_a)

            # GET /api/jobs pagination, search, failed filter, ready filter, and visitor isolation
            code_j1, raw_j1 = req(port, "GET", "/api/jobs?kind=video&filter=all&page=1&page_size=3", headers=hdr_a)
            code_j2, raw_j2 = req(port, "GET", "/api/jobs?kind=video&filter=all&page=2&page_size=3", headers=hdr_a)
            j1_obj, j2_obj = json.loads(raw_j1), json.loads(raw_j2)
            assert code_j1 == 200 and code_j2 == 200 and len(j1_obj["jobs"]) == 3 and len(j2_obj["jobs"]) == 3
            assert not ({x["id"] for x in j1_obj["jobs"]} & {x["id"] for x in j2_obj["jobs"]}), "pages must be disjoint"
            code_jq, raw_jq = req(port, "GET", "/api/jobs?kind=video&filter=all&q=%E9%9C%93%E8%99%B9%E9%9B%A8%E5%A4%9C&page=1&page_size=8", headers=hdr_a)
            jq_obj = json.loads(raw_jq)
            assert code_jq == 200 and jq_obj["total"] == 4 and len(jq_obj["jobs"]) == 4, jq_obj
            code_jf, raw_jf = req(port, "GET", "/api/jobs?kind=video&filter=failed&page=1&page_size=8", headers=hdr_a)
            assert code_jf == 200 and any(x["id"] == "expjob1" for x in json.loads(raw_jf)["jobs"]), raw_jf
            code_jb, raw_jb = req(port, "GET", "/api/jobs?kind=video&filter=all&page=1&page_size=8", headers=hdr_b)
            assert code_jb == 200 and json.loads(raw_jb)["total"] == 0, raw_jb

            # GET /api/topics/<id> hydrates stub + pinned_jobs and enforces isolation
            code_th, raw_th = req(port, "GET", "/api/topics/topic-old-stub", headers=hdr_a)
            th_obj = json.loads(raw_th)
            assert code_th == 200 and len(th_obj["topic"]["directions"]) == 1 and any(x["id"] == "img1" for x in th_obj["pinned_jobs"]), th_obj
            code_tb, _ = req(port, "GET", "/api/topics/topic-old-stub", headers=hdr_b)
            assert code_tb == 404, code_tb

            # 9. clean74: HTTP/1.1 keep-alive reuse, SQLite WAL tuning/ANALYZE, WebP thumbs + X-Accel-Redirect, batch archive/restore
            assert server.Handler.protocol_version == "HTTP/1.1"
            conn_ka = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            conn_ka.request("GET", "/api/health")
            r_ka1 = conn_ka.getresponse(); r_ka1.read()
            conn_ka.request("GET", "/api/health")
            r_ka2 = conn_ka.getresponse(); r_ka2.read()
            conn_ka.close()
            assert r_ka1.status == 200 and r_ka2.status == 200 and r_ka1.version == 11 and r_ka2.version == 11

            with server.db() as c_t:
                assert c_t.execute("PRAGMA synchronous").fetchone()[0] == 1
                assert c_t.execute("PRAGMA temp_store").fetchone()[0] == 2
                idx_set = {r[0] for r in c_t.execute("SELECT name FROM sqlite_master WHERE type='index'")}
                assert "jobs_arch_prec_created" in idx_set, idx_set

            # WebP thumbnail negotiation + Vary: Accept + X-Accel-Redirect zero-copy
            conn_tb = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
            conn_tb.request("GET", "/api/thumb/clipA?size=sm", headers={**hdr_a, "Accept": "image/jpeg"})
            r_jpg = conn_tb.getresponse(); b_jpg = r_jpg.read()
            conn_tb.request("GET", "/api/thumb/clipA?size=sm", headers={**hdr_a, "Accept": "image/webp,image/*"})
            r_webp = conn_tb.getresponse(); b_webp = r_webp.read()
            conn_tb.request("GET", "/api/thumb/clipA?size=sm", headers={**hdr_a, "Accept": "image/webp", "X-H3-Accel-Local": "1"})
            r_wacc = conn_tb.getresponse(); b_wacc = r_wacc.read()
            conn_tb.close()
            assert r_jpg.status == 200 and r_jpg.getheader("Content-Type") == "image/jpeg" and b_jpg[:2] == b"\xff\xd8"
            assert r_webp.status == 200 and r_webp.getheader("Content-Type") == "image/webp" and r_webp.getheader("Vary") == "Accept" and b_webp[:4] == b"RIFF" and b_webp[8:12] == b"WEBP", (r_webp.status, r_webp.getheader("Content-Type"), b_webp[:12])
            assert r_wacc.status == 200 and r_wacc.getheader("Content-Type") == "image/webp" and (r_wacc.getheader("X-Accel-Redirect") or "").endswith("-thumb-sm.webp") and r_wacc.getheader("Vary") == "Accept" and b_wacc == b""

            # Batch soft archive & restore (visitor isolation + atomic restore)
            code_ba_b, _ = req(port, "POST", "/api/jobs/archive-batch", {"ids": ["pgvid0", "pgvid1"], "archived": True}, hdr_b)
            assert code_ba_b == 409, code_ba_b
            code_ba1, raw_ba1 = req(port, "POST", "/api/jobs/archive-batch", {"ids": ["pgvid0", "pgvid1"], "archived": True}, hdr_a)
            ba1 = json.loads(raw_ba1)
            assert code_ba1 == 200 and set(ba1["ids"]) == {"pgvid0", "pgvid1"} and ba1["archived"] is True, ba1
            code_ba0, raw_ba0 = req(port, "POST", "/api/jobs/archive-batch", {"ids": ["pgvid0", "pgvid1"], "archived": False}, hdr_a)
            ba0 = json.loads(raw_ba0)
            assert code_ba0 == 200 and set(ba0["ids"]) == {"pgvid0", "pgvid1"} and ba0["archived"] is False, ba0

            # 10. clean75: AVIF thumb negotiation + non-blocking fallback + FS dir-mtime cache + SW/Manifest routes
            with server.ro_db() as c_av:
                row_a = c_av.execute("SELECT * FROM jobs WHERE id='clipA'").fetchone()
            sha_a = row_a["media_sha"]
            conn_75 = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
            # With H3_THUMB_AVIF off by default, Accept: image/avif gets immutable WebP without 60s cache downgrade.
            prev_avif_env = os.environ.get("H3_THUMB_AVIF")
            try:
                if prev_avif_env != "1":
                    conn_75.request("GET", f"/api/thumb/clipA?size=sm&v={sha_a[:12]}", headers={**hdr_a, "Accept": "image/avif,image/webp,image/*"})
                    r_av_off = conn_75.getresponse(); b_av_off = r_av_off.read()
                    assert r_av_off.status == 200 and r_av_off.getheader("Content-Type") == "image/webp" and "immutable" in (r_av_off.getheader("Cache-Control") or "") and b_av_off[:4] == b"RIFF"
                # With H3_THUMB_AVIF=1 and before .avif exists, Accept: image/avif falls back cleanly to WebP with short max-age
                os.environ["H3_THUMB_AVIF"] = "1"
                conn_75.request("GET", f"/api/thumb/clipA?size=sm&v={sha_a[:12]}", headers={**hdr_a, "Accept": "image/avif,image/webp,image/*"})
                r_av_fb = conn_75.getresponse(); b_av_fb = r_av_fb.read()
                assert r_av_fb.status == 200 and r_av_fb.getheader("Content-Type") == "image/webp" and "max-age=60" in (r_av_fb.getheader("Cache-Control") or "") and b_av_fb[:4] == b"RIFF"
                # Pre-bake AVIF in background helper (when ffmpeg has libsvtav1) and verify direct + X-Accel-Redirect serving
                av_file = media.make_thumb(root, row_a, "sm", "avif")
                if av_file is not None:
                    assert av_file.is_file() and av_file.stat().st_size > 100
                    conn_75.request("GET", f"/api/thumb/clipA?size=sm&v={sha_a[:12]}", headers={**hdr_a, "Accept": "image/avif,image/webp"})
                    r_av = conn_75.getresponse(); b_av = r_av.read()
                    assert r_av.status == 200 and r_av.getheader("Content-Type") == "image/avif" and r_av.getheader("Vary") == "Accept" and "immutable" in (r_av.getheader("Cache-Control") or "") and b"ftyp" in b_av[:32]
                    conn_75.request("GET", f"/api/thumb/clipA?size=sm&v={sha_a[:12]}", headers={**hdr_a, "Accept": "image/avif", "X-H3-Accel-Local": "1"})
                    r_av_acc = conn_75.getresponse(); b_av_acc = r_av_acc.read()
                    assert r_av_acc.status == 200 and r_av_acc.getheader("Content-Type") == "image/avif" and (r_av_acc.getheader("X-Accel-Redirect") or "").endswith("-thumb-sm.avif") and r_av_acc.getheader("Vary") == "Accept" and b_av_acc == b""
            finally:
                if prev_avif_env is None:
                    os.environ.pop("H3_THUMB_AVIF", None)
                else:
                    os.environ["H3_THUMB_AVIF"] = prev_avif_env
            # SW & Manifest & lazy chunks routes (clean75-77)
            conn_75.request("GET", "/sw.js")
            r_sw = conn_75.getresponse(); b_sw = r_sw.read()
            assert r_sw.status == 200 and "javascript" in (r_sw.getheader("Content-Type") or "") and r_sw.getheader("Cache-Control") == "no-cache" and b"feimu-shell-" in b_sw
            conn_75.request("GET", "/manifest.json?v=clean78")
            r_mf = conn_75.getresponse(); b_mf = r_mf.read()
            mf_obj = json.loads(b_mf)
            assert r_mf.status == 200 and "manifest+json" in (r_mf.getheader("Content-Type") or "") and "immutable" in (r_mf.getheader("Cache-Control") or "") and mf_obj.get("short_name") == "飞幕"
            conn_75.request("GET", "/js/modals-lazy.js?v=clean78")
            r_ml = conn_75.getresponse(); b_ml = r_ml.read()
            assert r_ml.status == 200 and "javascript" in (r_ml.getheader("Content-Type") or "") and "immutable" in (r_ml.getheader("Cache-Control") or "") and b"_openRefineModalImpl" in b_ml and b"_exportPitchHtmlImpl" in b_ml
            conn_75.request("GET", "/js/explore-sheet.js?v=clean78")
            r_es = conn_75.getresponse(); b_es = r_es.read()
            assert r_es.status == 200 and "javascript" in (r_es.getheader("Content-Type") or "") and "immutable" in (r_es.getheader("Cache-Control") or "") and b"renderContactSheet" in b_es
            conn_75.request("GET", "/css/sheet.css?v=clean78")
            r_cs = conn_75.getresponse(); b_cs = r_cs.read()
            assert r_cs.status == 200 and "text/css" in (r_cs.getheader("Content-Type") or "") and "immutable" in (r_cs.getheader("Cache-Control") or "") and b"csPlate" in b_cs
            # clean77: GET /api/creation/<id> fast ETag + unchanged short-circuit
            code_ce1, raw_ce1 = req(port, "GET", f"/api/creation/{old_id_hex}", headers=hdr_a)
            ce1 = json.loads(raw_ce1)
            assert code_ce1 == 200 and ce1.get("etag", "").startswith("j1-") and ce1.get("job", {}).get("id") == old_id_hex, ce1
            code_ce2, raw_ce2 = req(port, "GET", f"/api/creation/{old_id_hex}?etag={ce1['etag']}", headers=hdr_a)
            ce2 = json.loads(raw_ce2)
            assert code_ce2 == 200 and ce2.get("unchanged") is True and ce2.get("etag") == ce1["etag"], ce2
            # clean77: cross-process wake signal + image sm/lg WebP background backfill (AVIF opt-in via H3_THUMB_AVIF=1)
            media.signal_preview_wake(root)
            assert (root / "previews" / ".wake").is_file()
            with server.ro_db() as c_im:
                row_img = c_im.execute("SELECT id,media_sha,precision,seconds FROM jobs WHERE id='img1'").fetchone()
            for _ in range(16):
                if media.thumb_path(root, row_img, "lg", "webp").is_file():
                    break
                if not media.run_preview_once(root, server.db):
                    break
            assert media.thumb_path(root, row_img, "sm", "webp").is_file() and media.thumb_path(root, row_img, "lg", "webp").is_file(), "image sm+lg webp must be backfilled"
            if prev_avif_env != "1":
                assert not media.thumb_path(root, row_img, "lg", "avif").is_file(), "image lg avif must stay skipped when H3_THUMB_AVIF!=1"
            if av_file is not None:
                os.environ["H3_THUMB_AVIF"] = "1"
                try:
                    media.make_thumbs_batch(root, row_img, sizes=("sm", "lg"), include_avif=True)
                    assert media.thumb_path(root, row_img, "lg", "avif").is_file(), "image lg avif must be backfilled when H3_THUMB_AVIF=1"
                finally:
                    if prev_avif_env is None:
                        os.environ.pop("H3_THUMB_AVIF", None)
                    else:
                        os.environ["H3_THUMB_AVIF"] = prev_avif_env
            conn_75.close()
            # ro_db() thread-local pool reuses same connection on same DB inode and stays read-only
            with server.ro_db() as c_p1:
                id1 = id(c_p1)
                assert c_p1.execute("PRAGMA query_only").fetchone()[0] == 1
            with server.ro_db() as c_p2:
                assert id(c_p2) == id1, "ro_db should reuse thread-local connection"
        finally:
            srv.shutdown()
            srv.server_close()

    # 11. Release static bundler, minifier, inline theme.js + CSP hash, lazy chunks, and gzip-9 + brotli-11 check
    import base64 as _b64
    import shutil
    import deploy.bundle_static as bundle_static
    with tempfile.TemporaryDirectory(prefix="feimu-bundle-") as btd:
        broot = Path(btd)
        src_root = Path(__file__).resolve().parent
        (broot / "css").mkdir()
        (broot / "js").mkdir()
        for f in ("index.html", "app.js", "theme.js", "sw.js", "manifest.json"):
            (broot / f).write_bytes((src_root / f).read_bytes())
        for sub in ("css", "js"):
            for fp in (src_root / sub).glob(f"*.{sub}"):
                (broot / sub / fp.name).write_bytes(fp.read_bytes())
        bundle_static.bundle(broot)
        b_idx = (broot / "index.html").read_text(encoding="utf-8")
        js_bhash = hashlib.sha256((broot / "js" / "studio-bundle.js").read_bytes()).hexdigest()[:8]
        css_bhash = hashlib.sha256((broot / "css" / "studio-bundle.css").read_bytes()).hexdigest()[:8]
        assert f"-{css_bhash}\"" in b_idx and f"-{js_bhash}\"" in b_idx, "bundled assets must carry content hash"
        assert "css/studio-bundle.css?v=" in b_idx and "js/studio-bundle.js?v=" in b_idx, "bundled index.html"
        assert "css/sheet.css" not in b_idx and "js/explore-sheet.js" not in b_idx, "sheet assets must stay lazy-loaded"
        assert 'src="theme.js' not in b_idx and "<script>" in b_idx, "theme.js must be inlined into bundled index.html"
        csp_hash = (broot / ".csp-theme-sha256").read_text(encoding="utf-8").strip()
        inlined_js = b_idx.split("<script>", 1)[1].split("</script>", 1)[0]
        expected_hash = "'sha256-" + _b64.b64encode(hashlib.sha256(inlined_js.encode("utf-8")).digest()).decode("ascii") + "'"
        assert csp_hash == expected_hash, (csp_hash, expected_hash)
        assert (broot / "css" / "studio-bundle.css.gz").is_file() and (broot / "js" / "studio-bundle.js.gz").is_file() and (broot / "js" / "modals-lazy.js.gz").is_file() and (broot / "js" / "explore-sheet.js.gz").is_file() and (broot / "css" / "sheet.css.gz").is_file() and (broot / "index.html.gz").is_file() and (broot / "sw.js.gz").is_file() and (broot / "manifest.json.gz").is_file()
        if shutil.which("brotli"):
            assert (broot / "js" / "studio-bundle.js.br").is_file() and (broot / "js" / "modals-lazy.js.br").is_file() and (broot / "js" / "explore-sheet.js.br").is_file() and (broot / "css" / "studio-bundle.css.br").is_file() and (broot / "css" / "sheet.css.br").is_file() and (broot / "index.html.br").is_file() and (broot / "sw.js.br").is_file()
            assert (broot / "js" / "studio-bundle.js.br").stat().st_size < (broot / "js" / "studio-bundle.js.gz").stat().st_size

    print("PASS validate_refine: universal 2K/4K GPU upscale, prewarm, last-frame grab, lossless stitch, Route A remaster, isolation, clean71-77")


if __name__ == "__main__":
    run()
