#!/usr/bin/env python3
"""End-to-end validation for prompt_compiler, storyboard engine, end_frame bridge, OTIO export & HTTP API."""
import http.client
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import flow_worker
import h3_guidance
import imgapi
import inspire_fast
import prompt_compiler as pc
import server
import storyboard
import storyboard_export as sb_exp

# Never read live host keys or hit external Vertex/Gemini endpoints during on-host pre-deploy checks.
for name in imgapi.SECRETS:
    os.environ.pop(name, None)
imgapi.VERTEX_KEYS_DIR = imgapi.VERTEX_SA_FILE = imgapi.GEMINI_ENV = imgapi.OPENAI_ENV = '/nonexistent'


def test_prompt_compiler():
    # 1. Anti-plastic sanitizer
    dirty = 'A hyperrealistic 8K masterpiece portrait with flawless skin, 极致高清 磨皮质感, warm window light'
    clean = pc.strip_plastic(dirty)
    assert 'hyperrealistic' not in clean.lower(), clean
    assert '8k' not in clean.lower(), clean
    assert 'flawless skin' not in clean.lower(), clean
    assert '极致高清' not in clean and '磨皮质感' not in clean, clean
    assert 'warm window light' in clean, clean

    # 1b. Meta-typography prose sanitizer (prevents printing prompt prose onto bottles, preserves quoted brand)
    typo_dirty = '方形磨砂琥珀色玻璃瓶，瓶身丝印极细极简哑光米白字样，拉丝黄铜旋盖'
    typo_clean = pc.strip_plastic(typo_dirty)
    assert '字样' not in typo_clean and '丝印' not in typo_clean, typo_clean
    assert '拉丝黄铜旋盖' in typo_clean and '方形磨砂琥珀色玻璃瓶' in typo_clean, typo_clean
    quoted_ok = pc.strip_plastic('方形磨砂瓶正面印有“冷萃乌龙”品牌字，黄铜盖')
    assert '“冷萃乌龙”' in quoted_ok, quoted_ok

    # 2. Bible normalization + deterministic SHA-256 hash
    b1 = pc.normalize_bible({
        'one_liner': 'Matte brass perfume in chiaroscuro light',
        'product_block': '50ml smoked glass bottle with brushed brass cap',
        'lighting_spec': 'Low-key 8:1 chiaroscuro from camera left',
        'palette_60_30_10': ['#1a1c1e', '#c8c2b6', '#d97724', 'badhex'],
        'rules': 'Bottle stays upright; label crisp and readable.',
        'ref_roles': [{'ref_id': 'a' * 32, 'role': 'product', 'view': 'hero', 'note': 'Front view'}],
    })
    assert b1['palette_60_30_10'] == ['#1A1C1E', '#C8C2B6', '#D97724'], b1['palette_60_30_10']
    b2 = pc.normalize_bible({**b1, 'one_liner': 'UI title tweak only'})
    assert b1['content_hash'] == b2['content_hash'], 'UI-only one_liner change should not invalidate bible hash'
    b3 = pc.normalize_bible({**b1, 'lighting_spec': 'High-key commercial 2:1'})
    assert b1['content_hash'] != b3['content_hash'], 'Lighting change must change bible hash'

    # 3. Image prompt compilation (Nano Banana optics translation + Lock-First)
    shot = {
        'id': 'SHOT-001',
        'seconds': 5,
        'beat_role': 'hero',
        'shot_size': 'ECU',
        'angle': 'Low-Angle',
        'lens': '100mm Macro',
        'camera_move': 'Orbit',
        'lighting': 'Low-Key',
        'blocking': 'Bottle centered on matte slate plinth.',
        'keyframe_prompt': 'Light sweeps across brushed brass cap, ISO 400 f/2.8',
        'motion_prompt': 'Slow golden light sweep catching the metallic texture.',
        'gen_mode': 'first_last',
        'end_keyframe_prompt': 'Full front label revealed cleanly in soft rim glow.',
        'audio': {'mode': 'same_pass', 'vo': '一触即启，秩序归位。', 'sfx': 'crisp metallic click', 'bgm': 'deep cello swell'},
    }
    img_p = pc.compile_image_prompt(shot, b1, has_refs=True, engine='flow', lang='en')
    assert 'Preserve from the attached reference image' in img_p, img_p
    assert 'ISO 400' not in img_p and 'f/2.8' not in img_p, img_p
    assert 'shallow depth of field' in img_p.lower(), img_p

    # 4. Video prompt compilation: Flow/Veo I2V static-lock dedup vs T2V + H3 brackets
    veo_fl = pc.compile_video_prompt(shot, b1, mode='first_last', engine='flow', lang='zh')
    assert 'transitioning smoothly and physically into the final frame' in veo_fl, veo_fl
    assert b1['product_block'] not in veo_fl, 'I2V/first_last must deduplicate static product_block'
    assert 'without any text overlays, subtitles' in veo_fl, veo_fl
    assert 'SFX: crisp metallic click' in veo_fl, veo_fl

    veo_t2v = pc.compile_video_prompt(shot, b1, mode='t2v', engine='flow', lang='zh')
    assert b1['product_block'] in veo_t2v, 'T2V must expand product_block'

    h3_p = pc.compile_video_prompt(shot, b1, mode='first_frame', engine='h3', lang='zh')
    assert '[Truck right, Pan left]' in h3_p, h3_p
    assert '<Picture 1>' in h3_p, h3_p
    assert '<d>[Chinese] 一触即启，秩序归位。</d>' in h3_p, h3_p
    assert 'overall_soundscape:' in h3_p and 'non_diegetic_music:' in h3_p, h3_p

    # 4b. Default No-VO mode (audio.mode='separate' or omitted) MUST forbid spoken VO & keep Foley only
    shot_novo = {**shot, 'audio': {'vo': '仅供后期配音稿', 'sfx': 'crisp metallic click', 'bgm': 'deep cello swell'}}
    veo_novo = pc.compile_video_prompt(shot_novo, b1, mode='first_frame', engine='flow', lang='zh')
    assert 'No spoken voiceover' in veo_novo and 'Voiceover spoken naturally' not in veo_novo, veo_novo
    assert 'SFX: crisp metallic click' in veo_novo, veo_novo
    h3_novo = pc.compile_video_prompt(shot_novo, b1, mode='first_frame', engine='h3', lang='zh')
    assert '<d>' not in h3_novo and 'No spoken dialogue' in h3_novo, h3_novo

    # 5. Deterministic Continuity & Commercial QC Linter
    bad_shots = [
        {**shot, 'seconds': 12, 'gen_mode': 'first_last'},
        {**shot, 'id': 'SHOT-002', 'seconds': 3, 'gen_mode': 'first_frame', 'audio': {'vo': '这是一段明显超过三秒镜头语速预算的超长商业广告旁白测试文本内容用于触发超速警告'}},
    ]
    lint = pc.lint_storyboard(bad_shots, b1, template='15s_hook')
    codes = {i['code'] for i in lint['issues']}
    assert not lint['ok'], 'first_last > 10s must fail lint ok'
    assert 'end_frame_duration' in codes, codes
    assert 'vo_overflow' in codes, codes
    assert 'missing_packshot' in codes, codes

    # 6. Autonomous natural-language routing (default 60s_brand + 30/90/120s long-form 10s/15s segments)
    assert pc.detect_template('高端茶饮品牌商业广告') == '60s_brand'
    assert pc.detect_template('高端香水玻璃瓶微距静物大片', 30) == '30s_tabletop'
    assert pc.detect_template('抖音15秒强钩子信息流', 15) == '15s_hook'
    assert pc.detect_template('90秒品牌故事短片') == '90s_story'
    assert pc.detect_template('两分钟品牌微电影') == '120s_film'
    assert pc.detect_template('任意需求', 90) == '90s_story'
    assert pc.detect_template('任意需求', 120) == '120s_film'
    assert storyboard._normalize_shot({'seconds': 4, 'gen_mode': 'first_frame'}, 0, {}, snap_segment=True)['seconds'] == 10
    assert storyboard._normalize_shot({'seconds': 14, 'gen_mode': 'first_frame'}, 0, {}, snap_segment=True)['seconds'] == 15
    assert storyboard._normalize_shot({'seconds': 15, 'gen_mode': 'first_last'}, 0, {}, snap_segment=True)['seconds'] == 10
    assert pc.infer_branch_lens('把布光调成暗调胶片质感') == 'visual'
    assert pc.infer_branch_lens('换探针微距机位穿行') == 'camera'
    assert pc.infer_branch_lens('帮我拆镜做成完整分镜表') == 'storyboard'

    # 7. flow_worker end_frame CLI contract + h3 ref guidance
    args = flow_worker.clip_args(15, '16:9', Path('/tmp/o.mp4'), 50, frame=Path('/tmp/f1.png'), end_frame=Path('/tmp/f2.png'))
    assert '--initial-frame' in args and '--end-frame' in args, args
    dur_idx = args.index('--duration')
    assert args[dur_idx + 1] == '10', f'end_frame must cap duration at 10s, got {args[dur_idx + 1]}'
    assert isinstance(h3_guidance.ref_guidance(), str)


def test_http_and_sqlite_flow():
    with tempfile.TemporaryDirectory() as td:
        td_path = Path(td)
        old_data, old_keys = server.DATA, server.KEYS
        server.DATA = td_path / 'data'
        server.KEYS = td_path / 'keys'
        server.KEYS.mkdir(parents=True, exist_ok=True)
        server.setup()

        # Create 2 valid ref PNGs (tiny valid 1x1 PNG bytes)
        png_1x1 = (
            b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01'
            b'\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0'
            b'\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82'
        )
        ref_dir = server.DATA / 'refs'
        ref_dir.mkdir(parents=True, exist_ok=True)
        r1 = 'a' * 32
        r2 = 'b' * 32
        (ref_dir / f'{r1}.png').write_bytes(png_1x1)
        (ref_dir / f'{r2}.png').write_bytes(png_1x1)
        # Simulate the authenticated renderer and its independent Flow-only capability.
        heartbeat = server.DATA / '.flow-heartbeat.json'
        heartbeat.write_text(json.dumps({'seen': server.now(), 'pid': 1, 'strict_flow': True}))
        with server.db() as c:
            c.execute("INSERT OR REPLACE INTO flow_status(id,seen,auth,model,image_model,cap,message,video_api) VALUES(1,?,1,'omni','nano',50,'',1)", (server.now(),))
            c.execute("INSERT OR REPLACE INTO ref_owners(id,visitor,created) VALUES(?,NULL,?),(?,NULL,?)", (r1, server.now(), r2, server.now()))

        httpd = server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        port = httpd.server_address[1]
        th = threading.Thread(target=httpd.serve_forever, daemon=True)
        th.start()
        try:
            def req(method, path, body=None, cookie=None):
                conn = http.client.HTTPConnection('127.0.0.1', port, timeout=10)
                hdr = {'Origin': server.PUBLIC_ORIGIN}
                if cookie:
                    hdr['Cookie'] = cookie
                raw = None
                if body is not None:
                    raw = json.dumps(body).encode('utf-8')
                    hdr['Content-Type'] = 'application/json'
                conn.request(method, path, body=raw, headers=hdr)
                resp = conn.getresponse()
                data = resp.read()
                sc = resp.getheader('Set-Cookie')
                conn.close()
                return resp.status, data, sc

            # 1. Capabilities manifest
            st, raw, _ = req('GET', '/api/storyboard/capabilities')
            assert st == 200, st
            cap = json.loads(raw)
            assert cap['ai_native'] is True and cap['supports_end_frame'] is True and cap['end_frame_max_seconds'] == 10

            # 2. Save storyboard + load + topic batch load
            bible = pc.normalize_bible({
                'one_liner': 'Sculptural perfume reveal',
                'product_block': 'Smoked glass bottle with brass cap',
                'lighting_spec': 'Low-key rim backlight',
                'palette_60_30_10': ['#181A18', '#C6C0B4', '#D97724'],
            })
            shots_in = [
                {
                    'id': 'SHOT-001', 'beat_role': 'hook', 'title': 'Silhouette Hook', 'seconds': 4,
                    'shot_size': 'Silhouette-Reveal', 'angle': 'Low-Angle', 'lens': '100mm Macro',
                    'camera_move': 'Dolly-In', 'lighting': 'Rim-Backlight', 'transition_out': 'Match-Action',
                    'blocking': 'Bottle silhouette centered.', 'gen_mode': 'first_last',
                    'keyframe_prompt': 'Backlit dark rim outline of glass bottle.',
                    'end_keyframe_prompt': 'Soft key sweeps revealing brass cap.',
                    'motion_prompt': 'Slow dolly-in as rim light blooms across the cap.',
                    'audio': {'vo': '光线落下的瞬间。', 'sfx': 'glass resonance', 'bgm': 'low drone'},
                },
                {
                    'id': 'SHOT-002', 'beat_role': 'packshot', 'title': 'Hero Packshot', 'seconds': 5,
                    'shot_size': 'Packshot', 'angle': 'Eye-Level', 'lens': '85mm',
                    'camera_move': 'Static', 'lighting': 'Strip-Specular', 'transition_out': 'Cut',
                    'blocking': 'Hero bottle with brand negative space right.', 'gen_mode': 'first_frame',
                    'keyframe_prompt': 'Clean sculptural bottle on matte stone.',
                    'motion_prompt': 'Locked tripod with delicate dust motes drifting.',
                    'audio': {'vo': '静谧成诗。', 'sfx': 'soft chime', 'bgm': 'piano chord'},
                },
            ]
            st, raw, sc = req('POST', '/api/storyboard/save', {
                'topic_id': 'topic-test-01', 'direction_id': 'dir-test-01', 'title': 'Perfume Noir',
                'template': '30s_tabletop', 'aspect': '9:16', 'bible': bible, 'shots': shots_in,
            })
            assert st == 200, (st, raw)
            cookie = sc.split(';', 1)[0] if sc else None
            sb_out = json.loads(raw)['storyboard']
            assert len(sb_out['shots']) == 2 and sb_out['total_seconds'] == 9 and sb_out['lint']['ok'] is True and not sb_out['lint']['issues'], sb_out['lint']

            # Record first + last frame refs on SHOT-001
            h1 = sb_out['shots'][0]['input_hash']
            st, raw, _ = req('POST', '/api/storyboard/frame', {
                'direction_id': 'dir-test-01', 'shot_id': 'SHOT-001', 'role': 'first',
                'job_id': 'jobimg1', 'ref_id': r1, 'input_hash': h1,
            }, cookie=cookie)
            assert st == 200, (st, raw)
            st, raw, _ = req('POST', '/api/storyboard/frame', {
                'direction_id': 'dir-test-01', 'shot_id': 'SHOT-001', 'role': 'last',
                'job_id': 'jobimg2', 'ref_id': r2, 'input_hash': h1,
            }, cookie=cookie)
            assert st == 200, (st, raw)

            # Verify active_refs protects r1 and r2 from retention purge
            with server.ro_db() as c:
                kept = server._active_refs(c)
                assert r1 in kept and r2 in kept, kept

            # 3. Auto-produce videos: SHOT-001 must wire BOTH frame + end_frame!
            st, raw, _ = req('POST', '/api/storyboard/auto-produce', {
                'direction_id': 'dir-test-01', 'stage': 'videos', 'aspect': '9:16', 'engine': 'auto', 'bible': bible,
            }, cookie=cookie)
            assert st == 200, (st, raw)
            ap = json.loads(raw)
            assert ap['pending_count'] == 2, ap
            t0 = ap['tasks'][0]['shot']
            assert t0.get('frame') == r1 and t0.get('end_frame') == r2, t0

            # 4. SHA-256 Staleness check when Bible changes
            bible_mod = pc.normalize_bible({**bible, 'lighting_spec': 'Bright high-key sunlit studio'})
            st, raw, _ = req('POST', '/api/storyboard/auto-produce', {
                'direction_id': 'dir-test-01', 'stage': 'keyframes', 'aspect': '9:16', 'engine': 'auto', 'bible': bible_mod,
            }, cookie=cookie)
            assert st == 200, (st, raw)
            ap_stale = json.loads(raw)
            assert ap_stale['stale_count'] >= 1, ap_stale

            # 5. Screening note + topic batch GET + OTIO export
            st, raw, _ = req('POST', '/api/storyboard/note', {
                'direction_id': 'dir-test-01', 'shot_id': 'SHOT-001', 'timecode_ms': 1500, 'text': 'Brass highlight slightly brighter',
            }, cookie=cookie)
            assert st == 200 and len(json.loads(raw)['storyboard']['shots'][0]['notes']) == 1

            st, raw, _ = req('GET', '/api/storyboard/topic/topic-test-01', cookie=cookie)
            assert st == 200 and 'dir-test-01' in json.loads(raw)['storyboards']

            st, raw, _ = req('GET', '/api/storyboard/dir-test-01/otio', cookie=cookie)
            assert st == 200, (st, raw)
            otio = json.loads(raw)
            assert otio['OTIO_SCHEMA'] == 'Timeline.1'
            clips = otio['tracks']['children'][0]['children']
            assert len(clips) == 2 and clips[0]['source_range']['duration']['value'] == 96.0

            # 6. Turnaround prompt endpoint
            st, raw, _ = req('POST', '/api/storyboard/turnaround', {'bible': bible, 'target': 'product', 'has_refs': True}, cookie=cookie)
            assert st == 200 and '2x2 grid' in json.loads(raw)['prompt']

            # 7. /api/create end_frame validation (accept valid <=10s, reject >10s and missing frame)
            st, raw, _ = req('POST', '/api/create', {
                'kind': 'video', 'aspect': '9:16', 'engine': 'flow', 'request_id': 'req-endframe-valid-0001',
                'prompt': 'Bridge test',
                'shots': [{'seconds': 8, 'prompt': 'Smooth bridge', 'frame': r1, 'end_frame': r2}],
            }, cookie=cookie)
            assert st == 200, (st, raw)
            job = json.loads(raw)['job']
            assert job['shots'][0].get('end_frame') == r2, job['shots']

            st, _, _ = req('POST', '/api/create', {
                'kind': 'video', 'aspect': '9:16', 'engine': 'flow', 'request_id': 'req-endframe-bad-dur01',
                'prompt': 'Too long',
                'shots': [{'seconds': 15, 'prompt': 'Too long bridge', 'frame': r1, 'end_frame': r2}],
            }, cookie=cookie)
            assert st == 400, f'Expected 400 for end_frame > 10s, got {st}'

            st, _, _ = req('POST', '/api/create', {
                'kind': 'video', 'aspect': '9:16', 'engine': 'flow', 'request_id': 'req-endframe-no-f1-01',
                'prompt': 'Missing start',
                'shots': [{'seconds': 6, 'prompt': 'No start frame', 'end_frame': r2}],
            }, cookie=cookie)
            assert st == 400, f'Expected 400 for end_frame without frame, got {st}'

            # 8. Inspire payload enrichment (auto lens + bible + lineage)
            d_insp = {
                'brief': 'Perfume ad', 'steer': '把光影改得更暗调对比强烈',
                'parent_angle': {'title': 'Dark Glass'}, 'lineage': ['Root', 'Dark Glass'], 'bible': bible,
            }
            storyboard.enrich_inspire_payload(d_insp)
            assert d_insp['branch_lens'] == 'visual', d_insp
            assert 'Smoked glass bottle' in d_insp.get('_bible_summary', ''), d_insp
            assert d_insp.get('_lineage_text') == 'Root -> Dark Glass', d_insp

            # 9. Security isolation: anonymous & cross-visitor access MUST be blocked, no shadowing DoS
            st, raw, _ = req('GET', '/api/storyboard/dir-test-01')  # no cookie
            assert st == 200 and json.loads(raw)['storyboard'] is None, raw
            st, _, _ = req('GET', '/api/storyboard/dir-test-01/otio')  # no cookie
            assert st == 401, f'Anonymous /otio must return 401, got {st}'
            st, _, _ = req('POST', '/api/storyboard/auto-produce', {'direction_id': 'dir-test-01', 'stage': 'videos'})
            assert st == 401, f'Anonymous /auto-produce must return 401, got {st}'

            # Visitor B saves same direction_id -> must NOT shadow or read Visitor A's storyboard
            st, raw, sc_b = req('POST', '/api/storyboard/save', {
                'topic_id': 'topic-b', 'direction_id': 'dir-test-01', 'title': 'Visitor B Copy',
                'template': '15s_hook', 'aspect': '16:9', 'shots': [shots_in[1]],
            })
            assert st == 200, (st, raw)
            cookie_b = sc_b.split(';', 1)[0]
            st, raw, _ = req('GET', '/api/storyboard/dir-test-01', cookie=cookie)
            assert st == 200 and json.loads(raw)['storyboard']['title'] == 'Perfume Noir', 'Visitor A must not be shadowed by Visitor B'

            # 10. Reject engine='api' with end_frame & verify flow_fallback ignores shot-level frames
            st, _, _ = req('POST', '/api/create', {
                'kind': 'video', 'aspect': '9:16', 'engine': 'api', 'request_id': 'req-endframe-api-rej01',
                'prompt': 'API end_frame reject',
                'shots': [{'seconds': 6, 'prompt': 'Bridge', 'frame': r1, 'end_frame': r2}],
            }, cookie=cookie)
            assert st == 400, f'engine=api with end_frame must return 400, got {st}'

            with server.db() as c:
                heartbeat.unlink()
                c.execute("UPDATE flow_status SET auth=0, video_api=0, seen=? WHERE id=1", (server.now() - 400,))
                c.execute("UPDATE jobs SET updated=? WHERE id=?", (server.now() - 400, job['id']))
                server.flow_fallback(c)
                row_j = c.execute("SELECT renderer FROM jobs WHERE id=?", (job['id'],)).fetchone()
                assert row_j['renderer'] == 'flow', 'flow_fallback must NOT migrate end_frame custom_shots to h3'
                assert flow_worker._video_refs_ok_for_api(c.execute("SELECT * FROM jobs WHERE id=?", (job['id'],)).fetchone()) is False

            # 11. Mocked Gemini dict-return tests for /bible, /plan, /revise WITH refs (guards dict & _load_ref_parts contracts)
            orig_call = inspire_fast._call_fast_json
            def fake_fast_json(keys, body, **kw):
                sys_txt = body['systemInstruction']['parts'][0]['text']
                if 'Visual Bible' in sys_txt:
                    return ({
                        'one_liner': 'Obsidian perfume hero',
                        'product_block': 'Matte black flacon with brass collar',
                        'location_time': 'Dark stone studio',
                        'lighting_spec': '8:1 rim backlight',
                        'palette_60_30_10': ['#141614', '#B8B4AC', '#D97724'],
                        'optics_feel': '100mm macro shallow focus',
                        'audio_bed': 'Cello drone + glass chime',
                        'imperfections': 'Subtle 35mm grain',
                        'rules': 'Keep label crisp',
                        'ref_roles': [{'role': 'product', 'view': 'hero', 'note': 'Main bottle'}],
                    }, None)
                if '待返修镜头' in body['contents'][0]['parts'][-1]['text']:
                    return ({**shots_in[0], 'title': 'Revised Brighter Rim', 'lighting': 'Strip-Specular'}, None)
                return ({'director_statement': 'Minimal sculptural reveal.', 'shots': shots_in}, None)

            inspire_fast._call_fast_json = fake_fast_json
            try:
                st, raw, _ = req('POST', '/api/storyboard/bible', {'brief': 'Perfume', 'refs': [r1]}, cookie=cookie)
                assert st == 200 and json.loads(raw)['bible']['ref_roles'][0]['ref_id'] == r1, (st, raw)

                st, raw, _ = req('POST', '/api/storyboard/plan', {
                    'topic_id': 'topic-test-01', 'direction_id': 'dir-ai-plan-01',
                    'brief': 'Perfume luxury spot', 'refs': [r1], 'direction': {'title': 'Noir'},
                }, cookie=cookie)
                plan_sb = json.loads(raw)['storyboard']
                assert st == 200 and len(plan_sb['shots']) == 2, (st, raw)
                assert plan_sb['template'] == '60s_brand', plan_sb['template']
                assert all(s['seconds'] in (10, 15) for s in plan_sb['shots']), [s['seconds'] for s in plan_sb['shots']]

                st, raw, _ = req('POST', '/api/storyboard/save', {
                    'topic_id': 'topic-test-01', 'direction_id': 'dir-120s-test', 'title': 'Two Minute Film',
                    'template': '120s_film', 'aspect': '16:9', 'shots': [{**shots_in[1], 'seconds': 15}],
                }, cookie=cookie)
                assert st == 200 and json.loads(raw)['storyboard']['template'] == '120s_film', (st, raw)

                st, raw, _ = req('POST', '/api/storyboard/revise', {
                    'direction_id': 'dir-ai-plan-01', 'shot_id': 'SHOT-001', 'feedback': 'Brighter rim light',
                }, cookie=cookie)
                assert st == 200 and json.loads(raw)['shot']['title'] == 'Revised Brighter Rim', (st, raw)
            finally:
                inspire_fast._call_fast_json = orig_call

            # 12. Failed/cancelled video & keyframe jobs are automatically retried by auto-produce while done shots stay skipped
            with server.db() as c:
                # Save dir-retry-01 with SHOT-001 pointing to a failed job and SHOT-002 pointing to a done job
                v_hash = server.digest(cookie.split('=', 1)[1])
                c.execute(
                    "INSERT INTO jobs(id,visitor,state,prompt,shots,seconds,created,updated,renderer) VALUES(?,?,?,?,?,?,?,?,?)",
                    ('job-fail-01', v_hash, 'failed', 'p1', '[]', 4, server.now(), server.now(), 'flow'),
                )
                c.execute(
                    "INSERT INTO jobs(id,visitor,state,prompt,shots,seconds,created,updated,renderer) VALUES(?,?,?,?,?,?,?,?,?)",
                    ('job-done-02', v_hash, 'done', 'p2', '[]', 5, server.now(), server.now(), 'flow'),
                )
                c.execute(
                    "INSERT INTO jobs(id,visitor,state,prompt,shots,seconds,created,updated,renderer) VALUES(?,?,?,?,?,?,?,?,?)",
                    ('job-kf-fail', v_hash, 'failed', 'kf', '[]', 0, server.now(), server.now(), 'flow'),
                )
            st, raw, _ = req('POST', '/api/storyboard/save', {
                'topic_id': 'topic-test-01', 'direction_id': 'dir-retry-01', 'title': 'Retry Check',
                'template': '15s_hook', 'aspect': '9:16', 'bible': bible,
                'shots': [
                    {**shots_in[0], 'video_job_id': 'job-fail-01'},
                    {**shots_in[1], 'video_job_id': 'job-done-02'},
                ],
            }, cookie=cookie)
            assert st == 200, (st, raw)
            sb_retry = json.loads(raw)['storyboard']
            # Bind failed keyframe job (without ref_id) onto SHOT-001 first frame
            st, raw, _ = req('POST', '/api/storyboard/frame', {
                'direction_id': 'dir-retry-01', 'shot_id': 'SHOT-001', 'role': 'first',
                'job_id': 'job-kf-fail', 'input_hash': sb_retry['shots'][0]['input_hash'],
            }, cookie=cookie)
            assert st == 200, (st, raw)
            st, raw, _ = req('POST', '/api/storyboard/auto-produce', {
                'direction_id': 'dir-retry-01', 'stage': 'keyframes', 'aspect': '9:16', 'engine': 'flow',
            }, cookie=cookie)
            kf_plan = json.loads(raw)
            assert st == 200 and kf_plan['failed_count'] == 1, kf_plan
            assert any(t['shot_id'] == 'SHOT-001' and t['frame_role'] == 'first' for t in kf_plan['tasks']), kf_plan
            st, raw, _ = req('POST', '/api/storyboard/auto-produce', {
                'direction_id': 'dir-retry-01', 'stage': 'videos', 'aspect': '9:16', 'engine': 'flow',
            }, cookie=cookie)
            v_plan = json.loads(raw)
            assert st == 200 and v_plan['failed_count'] == 1 and v_plan['ready_count'] == 1, v_plan
            assert [t['shot_id'] for t in v_plan['tasks']] == ['SHOT-001'], v_plan

            # 13. Incremental streaming JSON extractor + NDJSON /api/storyboard/plan + Flow-first end_frame ordering
            partial_json = '{"director_statement":"Hard chiaroscuro craft.","shots":[{"title":"S1","seconds":4},{"title":"S2","seco'
            st_p, sh_p = storyboard._extract_partial_plan(partial_json)
            assert st_p == 'Hard chiaroscuro craft.' and len(sh_p) == 1 and sh_p[0]['title'] == 'S1', (st_p, sh_p)

            # Verify Flow-first end_frame ordering in _plan_auto_produce (puts first_last BEFORE first_frame!)
            fake_sb = {
                'shots': [
                    {'id': 'SHOT-001', 'seconds': 4, 'gen_mode': 'first_frame', 'motion_prompt': 'm1', 'frames': [{'role': 'first', 'active': 1, 'ref_id': r1}]},
                    {'id': 'SHOT-002', 'seconds': 4, 'gen_mode': 'first_last', 'motion_prompt': 'm2', 'end_keyframe_prompt': 'end', 'frames': [{'role': 'first', 'active': 1, 'ref_id': r1}, {'role': 'last', 'active': 1, 'ref_id': r2}]},
                ],
            }
            ordered = storyboard._plan_auto_produce(fake_sb, 'videos', [], '9:16', 'auto', 'zh')
            assert [t['shot_id'] for t in ordered['tasks']] == ['SHOT-002', 'SHOT-001'], ordered['tasks']

            # Verify NDJSON streaming response on POST /api/storyboard/plan
            assert not imgapi.sticky_gemini_keys(), 'The streaming test must use the offline fixture'
            orig_call2 = inspire_fast._call_fast_json
            inspire_fast._call_fast_json = fake_fast_json
            try:
                conn = http.client.HTTPConnection('127.0.0.1', port, timeout=10)
                conn.request(
                    'POST', '/api/storyboard/plan',
                    body=json.dumps({'topic_id': 'topic-test-01', 'direction_id': 'dir-ndjson-01', 'brief': 'Perfume', 'direction': {'title': 'Stream'}}).encode(),
                    headers={'Content-Type': 'application/json', 'Accept': 'application/x-ndjson', 'Origin': server.PUBLIC_ORIGIN, 'Cookie': cookie},
                )
                resp = conn.getresponse()
                nd_raw = resp.read().decode('utf-8')
                conn.close()
                evs = [json.loads(ln) for ln in nd_raw.splitlines() if ln.strip()]
                assert resp.status == 200 and 'ndjson' in (resp.getheader('Content-Type') or ''), resp.status
                assert any(e.get('type') == 'status' for e in evs) and any(e.get('type') == 'done' and len(e['storyboard']['shots']) == 2 for e in evs), [e.get('type') for e in evs]
                done_sb = next(e['storyboard'] for e in evs if e.get('type') == 'done')
                assert done_sb['include_vo'] is False and all(s['audio']['mode'] == 'separate' for s in done_sb['shots'])
            finally:
                inspire_fast._call_fast_json = orig_call2

            # 14. Verify smooth-audio lossless-video stitch (60ms audio micro-fade + -1dB limiter, -c:v copy)
            import shutil as _sh, subprocess as _sp
            if _sh.which('ffmpeg') and _sh.which('ffprobe'):
                c1, c2, cout = Path(td) / 'c1.mp4', Path(td) / 'c2.mp4', Path(td) / 'cout.mp4'
                for cp in (c1, c2):
                    _sp.run([
                        'ffmpeg', '-y', '-loglevel', 'error',
                        '-f', 'lavfi', '-i', 'color=c=black:s=320x240:d=1.2:r=24',
                        '-f', 'lavfi', '-i', 'sine=frequency=440:duration=1.2',
                        '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-c:a', 'aac', str(cp),
                    ], check=True)
                sinfo = sb_exp.stitch_smooth_audio([c1, c2], cout)
                assert sinfo['mode'] == 'smooth_audio_copy' and cout.is_file(), sinfo
                qc_s = sb_exp.run_media_qc(cout)
                assert qc_s['checked'] and qc_s['passed'], qc_s
        finally:
            httpd.shutdown()
            httpd.server_close()
            server.DATA, server.KEYS = old_data, old_keys


def main():
    test_prompt_compiler()
    test_http_and_sqlite_flow()
    print('PASS storyboard validation: compiler, linter, SQLite/HTTP API, end_frame bridge & OTIO all verified')


if __name__ == '__main__':
    main()
