"""Exercise opt-in routing on validate_flow's isolated HTTP, SQLite and fake provider fixtures."""
import json
import os
from unittest.mock import Mock, patch

import director_llm
import imgapi


def check_image_routing(api, health, fw, server, vdir, ref_id, modes, seen):
    project = 'demo-vertex-proj-2'
    policy = dict(H3_TEXT_IMAGE_VERTEX_ONLY='1', H3_VERTEX_PROJECTS=project,
                  H3_GEMINI_SLOTS='key2', GEMINI_API_KEY_2='mock-alternate')
    body = dict(request_id='route-check-image-001', prompt='blue teacup', kind='image', aspect='1:1')
    with patch.dict(os.environ, policy), patch.dict(modes, vertex='ok', openai='ok', gemini='ok'):
        assert [s['label'] for s in imgapi.vertex_video_slots()] == ['vertex2']
        assert [k for k, _ in imgapi.gemini_keys()] == ['key2']
        generate = Mock(return_value='ok')
        director_llm.generate_plan(vdir, 'demo-vertex-proj', 'test', {}, None, generate)
        url, key, *_ = generate.call_args.args
        assert f'/projects/{project}/' in url and key == vdir / 'vertex-api-key-2'
        fw.set_auth(True)
        fw.beat(force_db=True)
        assert health()['vertex_images'] and health()['text_image_vertex_only']
        api('create/flow', dict(body, engine='flow', strict_flow=True), status=409)
        api('create', dict(body, engine='flow'), status=409)
        api('create', dict(body, engine='vertex', refs=[ref_id]), status=400)
        created = json.loads(api('create', body))['job']
        jid = created['id']
        assert created['engine'] == 'vertex' and created['actual_provider'] == 'unknown'
        assert json.loads(api('create', body))['job']['id'] == jid
        assert not fw.claim(flow_only=True)
        seen.clear()
        job = fw.claim(api_only=True)
        assert job['id'] == jid
        with patch.object(fw, 'render', side_effect=AssertionError('unexpected Flow submission')), \
                patch.object(server.decision_qa, 'schedule_job') as qa:
            fw.work(job)
            qa.assert_not_called()
        actual = json.loads(api('creation/' + jid))['job']
        assert actual['state'] == 'done' and actual['actual_provider'] == 'vertex', actual
        assert len(seen) == 1 and f'/projects/{project}/' in seen[0][0], [r[0] for r in seen]
        with patch.object(imgapi, 'post', side_effect=imgapi.Failed('timeout', code=504)) as post:
            failed = json.loads(api('create', dict(body, request_id='route-test-quota-002')))['job']
            seen.clear()
            fw.work(fw.claim(api_only=True))
            assert not seen and json.loads(api('creation/' + failed['id']))['job']['state'] == 'failed'
            post.assert_called_once()
            assert post.call_args.kwargs['attempts'] == 1
        with patch.dict(os.environ, H3_VERTEX_PROJECTS=''):
            fw.beat(force_db=True)
            assert not health()['vertex_images'] and not imgapi.vertex_slots()
            assert not director_llm._vertex_key_slots(vdir, 'demo-vertex-proj')
            assert not director_llm.primary_vertex_slot(vdir)
            api('create', dict(body, request_id='route-test-hold-003'), status=503)
            assert json.loads(api('create', body))['job']['id'] == jid
            ref = json.loads(api('create', dict(body, request_id='route-test-ref-004', refs=[ref_id])))['job']
            assert ref['engine'] == 'flow' and ref['strict_flow']
            assert not fw.claim(api_only=True, allow_overflow=True)
            assert fw.claim(flow_only=True)['id'] == ref['id']
            with server.db() as c:
                c.execute("UPDATE jobs SET state='cancelled' WHERE id=?", (ref['id'],))
    print('PASS text-only Vertex, reference Flow, project allowlists, receipts and no paid fallback')
