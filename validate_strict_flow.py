"""Offline regressions run by validate_flow against its isolated HTTP and SQLite fixture."""
import json
from unittest.mock import Mock, patch

import flow_api_runner
import refine
import usage_ledger


def check_contract(api, health, root, fw, server):
    hb = root / '.flow-heartbeat.json'
    saved = hb.read_bytes()
    body = dict(engine='flow', strict_flow=True, prompt='pin', seconds=10,
                shots=[dict(prompt='sample', seconds=10)], request_id='strict-check-000001')
    assert health()['strict_flow'] is True
    for bad in (b'{', b'[]', b'{"seen":1}', json.dumps(dict(seen=server.now(), pid=1, strict_flow=1)).encode(),
                json.dumps(dict(seen=server.now() - 35, pid=1, strict_flow=True)).encode(),
                json.dumps(dict(seen=server.now() + 50, pid=1, strict_flow=True)).encode()):
        hb.write_bytes(bad)
        assert health()['strict_flow'] is False
        for path in ('create', 'jobs', 'create/flow', 'jobs/flow'):
            api(path, body, status=503)
    hb.write_bytes(saved)
    assert health()['strict_flow'] is True
    for path in ('create/flow', 'jobs/flow'):
        for wrong in (dict(strict_flow=1), dict(strict_flow=False), dict(engine='api'), dict(engine='auto')):
            api(path, {**body, **wrong}, status=400)
        api(path, body, extra={'Origin': 'https://invalid.invalid'}, status=403)
    api('refine', {'engine': 'flow', 'mode': 'remaster'}, status=400)
    with server.ro_db() as c:
        assert not c.execute("SELECT id FROM jobs WHERE request=?", (body['request_id'],)).fetchone()
    api('jobs/flow', dict(body, precision='bf16', quality='hd'), status=400)
    ids = []
    for ix, path in enumerate(('jobs/flow', 'create/flow', 'jobs', 'create')):
        request = dict(body, request_id=body['request_id'] + str(ix))
        if path.startswith('create'):
            request.pop('shots')
            if path == 'create':
                request.update(kind='image', seconds=0)
        job = json.loads(api(path, request))['job']
        jid = job['id']
        ids.append(jid)
        assert job['strict_flow'] is True and job['actual_provider'] == 'unknown'
        assert job['engine'] == job['requested_engine'] == job['renderer'] == 'flow'
        assert job['state'] == 'queued' and job['shots'][0]['seconds'] == request['seconds']
        assert json.loads(api(path.split('/')[0], request))['job']['id'] == jid
        api('creation/' + jid, owner=False, status=404)
    with server.db() as c:
        for jid in ids:
            c.execute("UPDATE jobs SET state='done',archived=1 WHERE id=?", (jid,))
        c.execute("UPDATE jobs SET strict_flow=NULL WHERE id=?", (ids[0],))
        usage_ledger.record(c, action='qa_decision', job_id=ids[0], provider='gemini', model='qa')
    def read(index, etag=''):
        return json.loads(api('creation/' + ids[index] + ('?etag=' + etag if etag else '')))
    before = read(0)
    assert before['job']['actual_provider'] == 'unknown' and not before['job']['strict_flow']
    assert read(0, before['etag'])['unchanged']
    assert read(1)['job']['strict_flow'] is False
    with server.db() as c:
        for ix, provider in enumerate(('vertex', 'flow', 'flow', 'openai')):
            usage_ledger.record(c, action='render_image' if ix == 3 else 'render_video', job_id=ids[ix],
                                provider=provider, model='model', key_label='private-fixture', client_ip='hidden-ip',
                                duration_sec=10 if ix < 3 else 0, image_count=int(ix == 3), cost_usd=0.7 if not ix else 0)
        usage_ledger.record(c, action='render_video', job_id=ids[2], provider='gemini', model='model')
        usage_ledger.record(c, action='qa_decision', job_id=ids[1], provider='gemini', model='qa')
    legacy = read(0, before['etag'])['job']
    assert legacy['actual_provider'] == 'vertex' and legacy['strict_flow'] is False
    assert len(legacy['generation_usage']) == 1 and legacy['generation_usage'][0]['cost_usd_estimated'] == 0.7
    assert not any(x in json.dumps(legacy) for x in ('private-fixture', 'hidden-ip', 'key_label', 'client_ip'))
    assert read(1)['job']['actual_provider'] == 'flow' and read(1)['job']['strict_flow'] is True
    assert read(2)['job']['actual_provider'] == 'mixed' and not read(2)['job']['strict_flow']
    assert read(3)['job']['actual_provider'] == 'openai' and not read(3)['job']['strict_flow']
    # Even a buggy caller that bypasses claim/work cannot switch a pinned request.
    with patch.object(flow_api_runner.videoapi, 'render') as video, patch.object(refine.imgapi, 'render') as image, \
            patch.object(refine.imgapi, 'render_pro') as pro:
        for run in (lambda: flow_api_runner.render_clip(body, 0, 'test', body['shots'][0], root, '16:9', force_api=True),
                    lambda: flow_api_runner.process_image(dict(engine='flow', refs='[]', shots=json.dumps(body['shots'])), root, force_api=True),
                    lambda: refine.run_image_refine(body, 'refine_upscale', {}, 'test', '16:9', [], root, root,
                                                   'flow', True, False, *[Mock() for _ in range(7)])):
            try:
                run()
            except (fw.ClipError, RuntimeError) as exc:
                assert '指定 Flow' in str(exc)
            else:
                raise AssertionError('forced API did not fail closed')
        for call in (video, image, pro):
            call.assert_not_called()
    print('PASS strict Flow admission, pinned legacy endpoints, original job receipts and no paid fallback')


def validate_strict_upload(base, png, server):
    import urllib.request
    with patch.object(server.bg_workers, 'prewarm_ref_async') as warm:
        for endpoint in ('upload/flow', 'upload'):
            req = urllib.request.Request(base + endpoint, data=png, headers={
                'Authorization': 'Bearer admin-shared-flow-token-0123456789', 'Content-Type': 'image/png'})
            with urllib.request.urlopen(req, timeout=5) as response:
                rid = json.loads(response.read())['id']
                assert rid
            if endpoint == 'upload/flow':
                warm.assert_not_called()
            else:
                warm.assert_called_once_with(server.DATA, rid)
