"""Exercise opt-in routing on validate_flow's isolated HTTP, SQLite and fake provider fixtures."""
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import Mock, patch

import director_llm
import http_pool
import imgapi


def check_lost_receipt():
    """The upstream reads the POST but disconnects before sending its receipt."""
    arrivals = []

    class Peer(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def do_POST(self):
            arrivals.append((self.client_address, self.rfile.read(int(self.headers['Content-Length']))))
            if self.path == '/generate':
                self.close_connection = True
                return
            self.send_response(200)
            self.send_header('Content-Length', '2')
            self.end_headers()
            self.wfile.write(b'{}')

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(('127.0.0.1', 0), Peer) as peer:
        threading.Thread(target=peer.serve_forever, daemon=True).start()
        base = f'http://127.0.0.1:{peer.server_port}'
        pool = http_pool.KeepAlivePool()
        try:
            with patch.object(http_pool, 'POOL', pool):
                assert imgapi.post(base + '/warm', {}, b'{}', attempts=1, timeout=3) == {}
                sent = Mock()
                try:
                    imgapi.open_post(base + '/generate', {}, b'only-once', attempts=1,
                                     timeout=3, on_request_sent=sent)
                except imgapi.Failed as exc:
                    assert not exc.code
                else:
                    raise AssertionError('missing receipt must remain a failure')
                assert [body for _, body in arrivals] == [b'{}', b'only-once'], len(arrivals)
                assert arrivals[0][0] == arrivals[1][0] and pool.stats()['reused'] == 1
                sent.assert_called_once_with()
        finally:
            pool.clear()
            peer.shutdown()
    print('PASS generation accepted without a receipt is not replayed on a pooled connection')


def check_image_routing(api, health, fw, server, vdir, ref_id, modes, seen):
    check_lost_receipt()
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
        check_vertex_limits(api, fw, server, body, seen, project)
        with patch.dict(os.environ, H3_VERTEX_PROJECTS=''):
            fw.beat(force_db=True)
            assert not health()['vertex_images'] and not imgapi.vertex_slots()
            assert not director_llm._vertex_key_slots(vdir, 'demo-vertex-proj')
            assert not director_llm.primary_vertex_slot(vdir)
            api('create', dict(body, request_id='route-test-hold-003'), status=503)
            assert json.loads(api('create', body))['job']['id'] == jid
            ref = json.loads(api('create', dict(body, request_id='route-test-ref-004', refs=[ref_id], model='nano-pro')))['job']
            assert ref['engine'] == 'flow' and ref['strict_flow'] and ref['shots'][0]['model']=='nano3'
            assert not fw.claim(api_only=True, allow_overflow=True)
            assert fw.claim(flow_only=True)['id'] == ref['id']
            with server.db() as c:
                c.execute("UPDATE jobs SET state='cancelled' WHERE id=?", (ref['id'],))
        check_api_images(api, health, fw, server, ref_id, modes, seen, body, jid)
    print('PASS text-only Vertex, reference Flow, project allowlists, receipts and no paid fallback')


def check_vertex_limits(api, fw, server, body, seen, project):
    def create(suffix):
        return json.loads(api('create', dict(body, request_id='quota-sample-'+suffix)))['job']['id']

    def row(jid):
        with server.ro_db() as c:
            return c.execute('SELECT * FROM jobs WHERE id=?', (jid,)).fetchone()

    limited = imgapi.Failed('HTTP 429', code=429, retry_after=31, retryable=True)
    jid = create('first')
    with patch.object(imgapi, 'post', side_effect=limited) as post:
        fw.work(fw.claim(api_only=True))
        post.assert_called_once()
    waiting = row(jid)
    assert waiting['state']=='queued' and waiting['engine']=='vertex' and waiting['lease'] is None
    assert waiting['tries']==1 and waiting['queue_at'] >= waiting['updated']+31
    assert not fw.claim(api_only=True) and not fw.claim(flow_only=True)
    # A delayed job must not block a different request or create a duplicate.
    assert create('first') == jid
    other = create('second')
    seen.clear()
    immediate = fw.claim(api_only=True)
    assert immediate['id'] == other
    fw.work(immediate)
    with patch.object(server, 'now', return_value=waiting['queue_at']):
        resumed = fw.claim(api_only=True)
    assert resumed['id']==jid and resumed['tries']==2
    fw.work(resumed)
    assert len(seen)==2 and all(f'/projects/{project}/' in r[0] for r in seen)
    actual = json.loads(api('creation/'+jid))['job']
    assert actual['state']=='done' and actual['actual_provider']=='vertex'
    assert len(actual['generation_usage'])==1
    jid = create('persist')
    with patch.object(imgapi, 'post', side_effect=limited):
        for attempt in (1,2,3):
            with patch.object(server,'now',return_value=row(jid)['queue_at'] or server.now()):
                job = fw.claim(api_only=True)
            assert job['id']==jid and job['tries']==attempt
            fw.work(job)
            assert row(jid)['state']==('failed' if attempt==3 else 'queued')
    assert not fw.claim(api_only=True)
    for code in (0, 400, 503, 504):
        jid = create('ambiguous-'+str(code))
        with patch.object(imgapi,'post',side_effect=imgapi.Failed('no receipt',code=code,retryable=True)) as post:
            fw.work(fw.claim(api_only=True))
            post.assert_called_once()
        assert row(jid)['state']=='failed' and not fw.claim(api_only=True)
    print('PASS Vertex 429 same-job bounded retries, no early claims, duplicate receipts or ambiguous replay')


def check_api_images(api, health, fw, server, ref_id, modes, seen, old_body, old_id):
    import image_routing

    def create(label, **options):
        body = dict(old_body, request_id='api-picture-'+label, **options)
        job = json.loads(api('create', body))['job']
        assert job['engine'] == ('banana3' if options.get('engine')=='gemini' else 'image-api')
        assert json.loads(api('create', body))['job']['id'] == job['id']
        assert not fw.claim(flow_only=True)
        assert not fw.claim(flow_only=True, wid='flow:browser', lane=2)
        return job['id']

    def work(jid, provider):
        seen.clear()
        claim = fw.claim(api_only=True, allow_overflow=False)
        assert claim and claim['id']==jid
        with patch.object(fw, 'render') as browser, patch.object(server.decision_qa, 'schedule_job') as qa:
            fw.work(claim)
            browser.assert_not_called()
            qa.assert_not_called()
        result = json.loads(api('creation/'+jid))['job']
        if not provider:
            assert result['state']=='failed' and not result['generation_usage'], result
            return
        assert result['state']=='done' and result['actual_provider']==provider, result
        assert len(result['generation_usage']) == 1 and result['media_ready']
        event = result['generation_usage'][0]
        assert event['model'] == (imgapi.OPENAI_MODEL if provider=='openai' else image_routing.MODEL)
        assert event['image_count']==1 and not event['flow_credits']

    flag = server.DATA/'image-api-only'
    flag.touch(exist_ok=False)
    try:
        fw.beat(force_db=True)
        assert health()['image_api_only'] and health()['image_api'] and health()['banana3']
        assert not health()['text_image_vertex_only']
        assert json.loads(api('create',old_body))['job']['id']==old_id
        api('create/flow',dict(old_body, request_id='api-member-locked', refs=[ref_id],
                               engine='flow',strict_flow=True),status=409)
        api('create',dict(old_body,request_id='api-member-locked', refs=[ref_id],engine='flow'),status=409)
        for n,aspect in enumerate(('1:1','4:3','3:4','16:9','9:16')):
            work(create('text-'+str(n),aspect=aspect), 'openai')
            assert len(seen)==1 and seen[0][0].endswith('/images/generations')
            body = json.loads(seen[0][2])
            w,h=map(int,body['size'].split('x'))
            a,b=map(int,aspect.split(':'))
            assert w*b==h*a and w%16==h%16==0 and body['n']==1
        work(create('refs',refs=[ref_id]*7,aspect='9:16'), 'openai')
        assert len(seen)==1 and seen[0][0].endswith('/images/edits')
        assert seen[0][2].count(b'name="image[]"')==7 and b'864x1536' in seen[0][2]
        with patch.dict(modes,openai='quota'):
            work(create('backup',refs=[ref_id],aspect='3:4'), 'gemini')
            assert all('/images/edits' in s[0] for s in seen[:-1]) and len(seen)>1
            assert seen[-1][0].endswith('/models/gemini-nano-banana-3:generateContent')
            content=json.loads(seen[-1][2])
            assert content['generationConfig']['imageConfig']['aspectRatio']=='3:4'
            assert len(content['contents'][0]['parts'])==2
        work(create('explicit',engine='gemini'), 'gemini')
        assert len(seen)==1
        for m in ('empty','error','400','redirect'):
            with patch.dict(modes,openai=m):
                work(create('reject-'+m),None)
                assert len(seen)==1 and '/images/generations' in seen[0][0]
        with patch.object(imgapi,'openai_keys',return_value=[]):
            work(create('nokey'), 'gemini')
            assert len(seen)==1
            with patch.object(imgapi,'gemini_keys',return_value=[]):
                fw.beat(force_db=True)
                assert not health()['image_api']
                api('create',dict(old_body, request_id='api-missing-keys'),status=503)
        fw.beat(force_db=True)
        jid=create('lease')
        job=fw.claim(api_only=True)
        assert job['id']==jid
        with server.db() as c:
            server.fleet.requeue_expired(c,job['deadline']+1)
        assert json.loads(api('creation/'+jid))['job']['state']=='failed' and not fw.claim(api_only=True)
        print('PASS image API only, five aspect ratios, edits, Banana 3 fallback, no Flow claim or duplicate')
    finally:
        flag.unlink()
