"""Real isolated HTTP + SQLite. No T3 messages or live generations."""
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import Mock, patch
import urllib.error
import urllib.request

import server
import flow_worker
from deploy import feimu_return as ret
from deploy import install_feimu_returns as installer


class Returns(unittest.TestCase):
    def setUp(self):
        scratch=tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        root=Path(scratch.name)
        for mock in (patch.object(server,'DATA',root),patch.object(server,'KEYS',root),
                     patch.object(ret,'ROOT',root/'book'),patch.object(ret,'OUTPUT',root/'out'),
                     patch.dict(os.environ,T3CODE_THREAD_ID='original:thread')):
            mock.start()
            self.addCleanup(mock.stop)
        self.key=os.urandom(16).hex()
        server.setup()
        (root/'admin-key').write_text(self.key)
        self.ref='3'*32
        (root/'refs').mkdir(exist_ok=True)
        (root/'refs'/(self.ref+'.png')).write_bytes(b'my file')
        flow_worker.beat(force_db=True)
        flow_worker.set_auth(True)
        self.http=ThreadingHTTPServer(('127.0.0.1',0),server.Handler)
        self.addCleanup(self.http.server_close)
        self.addCleanup(self.http.shutdown)
        threading.Thread(target=self.http.serve_forever,daemon=True).start()
        self.data=dict(kind='image',prompt='test prompt',request_id='first-request-00001',
                       strict_flow=True,engine='flow',direct=True,refs=[self.ref],aspect='1:1')
        self.token='a'*32

    def api(self,path,data,expected=200,auth=True):
        headers={'Content-Type':'application/json','Origin':server.ORIGIN}
        if auth:
            headers['Authorization']='Bearer '+self.key
        req=urllib.request.Request('http://127.0.0.1:%d/api/'%self.http.server_port+path,
                                   data=json.dumps(data).encode(),headers=headers)
        try:
            result=urllib.request.urlopen(req,timeout=5)
        except urllib.error.HTTPError as e:
            result=e
        with result:
            raw=result.read()
            self.assertEqual(result.code,expected,raw[:180])
            return json.loads(raw)

    def test_create_retry_and_resume_no_address_leak(self):
        data=ret.bind('POST','/api/create/flow',self.data,ret.HOST)
        key=data['return_key']
        job=self.api('create/flow',data)['job']
        self.assertNotIn(key,json.dumps(job))
        self.assertNotIn('original:thread',json.dumps(data))
        jid=job['id']
        self.assertEqual(self.api('create/flow',dict(data,return_key=self.token))['job']['id'],jid)
        self.assertEqual(self.api('return-status',{'keys':[self.token]})['items'],[])
        self.api('return-status',{'keys':[key]},403,auth=False)
        self.api('return-status',{'keys':['invalid']},400)
        with server.db() as c:
            c.execute("UPDATE jobs SET state='failed' WHERE id=?",(jid,))
        with patch.dict(os.environ,T3CODE_THREAD_ID='different:operator'):
            retry=ret.bind('POST','/api/create/flow',dict(retry_image=jid,strict_flow=True,
                request_id='fresh-request-0002',engine='flow'),ret.HOST)
            self.assertNotIn('return_key',retry)
            child=self.api('create/flow',retry)['job']['id']
        with server.db() as c:
            c.execute("UPDATE jobs SET state='failed' WHERE id=?",(child,))
        resume=dict(data,request_id='feimu-resume-'+child,return_key=self.token)
        self.api('create/flow',dict(resume,prompt='wrong'),400)
        new=self.api('create/flow',resume)['job']['id']
        with server.db() as c:
            c.execute("UPDATE jobs SET state='done',media_sha=? WHERE id=?",('c'*64,new))
        items=self.api('return-status',{'keys':[key]})['items']
        self.assertEqual({r['id'] for r in items},{jid,child,new})
        self.assertEqual({r['root'] for r in items},{jid})
        self.assertFalse(any('prompt' in r or 'thread' in r or 'watch_token' in r for r in items))
        with ret.database() as db:
            for _ in range(2):
                ret.ingest(db,[key],items,int(time.time()))
        r,=ret.due_files()
        self.assertEqual((r['thread'],r['job']),('original:thread',new))

    def test_video_retry_excludes_other_content(self):
        data=ret.bind('POST','/api/create/flow',dict(self.data,kind='video',aspect='16:9',refs=[],
                        shots=[dict(seconds=5,prompt='same',frame=self.ref)]),ret.HOST)
        jid=self.api('create/flow',data)['job']['id']
        with server.db() as c:
            c.execute("UPDATE jobs SET state='failed' WHERE id=?",(jid,))
        retry=dict(data,resume_of=jid,request_id='new-video-request-0001',return_key=self.token)
        self.api('create/flow',dict(retry,aspect='9:16'),400)
        new=self.api('create/flow',retry)['job']['id']
        items=self.api('return-status',{'keys':[data['return_key']]})['items']
        self.assertEqual({r['id'] for r in items},{jid,new})
        self.assertEqual({r['root'] for r in items},{jid})

    def sample(self):
        token=ret.bind('POST','/api/create',self.data,ret.HOST)['return_key']
        path=server.DATA/'test.png'
        path.write_bytes(b'\x89PNG\r\n\x1a\n'+b'z'*300)
        row=dict(token=token,id='c'*32,root='b'*32,engine='flow',state='done',
                 updated=0,kind='image',aspect='1:1',media_sha=ret.sha(path))
        with ret.database() as db:
            ret.ingest(db,[token],[row],0)
        ret.update(row['id'],'ready',path=str(path))
        return ret.due_files()[0]

    def test_api_image_receipt_and_original_thread(self):
        row=dict(self.sample(),engine='image-api')
        self.assertEqual(row['thread'],'original:thread')
        info=dict(id=row['job'],state='done',kind='image',engine='image-api',
                  media_ready=True,media_ver=row['sha'][:12])
        cli=SimpleNamespace(_transport_json=lambda *a,**k:{'job':info},
            _download_media=lambda j,t,p,kind:p.write_bytes(Path(row['path']).read_bytes()))
        for provider,model in (('openai','gpt-image-2.6-sunburst'),('gemini','gemini-nano-banana-3')):
            event=dict(provider=provider,model=model,image_count=1)
            info.update(actual_provider=provider,generation_usage=[event])
            ret.materialize(cli,row)
            for invalid in ([],[event,event],[dict(event,provider='flow')],[dict(event,image_count=2)]):
                info['generation_usage']=invalid
                with self.assertRaises(ValueError):
                    ret.materialize(cli,row)
        info['generation_usage']=[dict(event,model='gemini-nano-banana-2.1')]
        with self.assertRaises(ValueError):
            ret.materialize(cli,row)

    def test_unknown_delivery_reconciles_without_resend(self):
        row=self.sample()
        state={'thread':{'threadId':row['thread']},'messages':[]}
        def deliver(*args,**kw):
            if args[0]=='show':
                return state
            state['messages'].append(dict(role='user',runId='r1',text=kw['message']))
            raise subprocess.TimeoutExpired('example',20)
        with patch.object(ret,'t3',side_effect=deliver) as call:
            with self.assertRaises(subprocess.TimeoutExpired):
                ret.send_group([row])
            self.assertFalse(ret.due_files())
            with ret.database() as db: db.execute('UPDATE files SET due=0')
            ret.send_group(ret.due_files())
            self.assertEqual(sum(c.args[0]=='send' for c in call.call_args_list),1)
            with ret.database() as db:
                self.assertEqual(tuple(db.execute('SELECT state,receipt FROM files').fetchone()),('delivered','r1'))

    def test_waiting_archive_tamper_and_single_reservation(self):
        row=self.sample()
        state={'thread':{'threadId':row['thread'],'pendingRequestCount':1},'messages':[]}
        with patch.object(ret,'t3',return_value=state) as call:
            ret.send_group([row])
            self.assertFalse(ret.due_files())
            state['thread'].update(archived=True,pendingRequestCount=0)
            ret.send_group([row])
            self.assertTrue(all(c.args[0]=='show' for c in call.call_args_list))
            with ret.database() as db: db.execute('UPDATE files SET due=0')
            data=ret.relay_one()
            self.assertTrue(data['archived'])
            self.assertIn(ret.marker(row['job']),data['message'])
            self.assertFalse(ret.relay_one())
            with self.assertRaises(ValueError):ret.claim([row])
            Path(row['path']).write_bytes(b'replaced')
            with self.assertRaises(ValueError):ret.note([row])

    def test_invalid_origin_and_foreign_receipt(self):
        data=dict(self.data,return_key='override')
        with patch.dict(os.environ,T3CODE_THREAD_ID=''):
            self.assertNotIn('return_key',ret.bind('POST','/api/create',data,ret.HOST))
        self.assertIs(ret.bind('GET','/api/create',data,ret.HOST),data)
        self.assertIs(ret.bind('POST','/api/create',data,'https://example.org'),data)
        row=self.sample()
        with ret.database() as db, self.assertRaises(ValueError):
            ret.ingest(db,[row['token']],[dict(token='bad')],0)
        with patch.object(ret,'t3',return_value={'thread':{'threadId':'wrong'}}):
            with self.assertRaises(ValueError):ret.send_group([row])

    def test_replay_and_thread_isolation(self):
        first=ret.bind('POST','/api/create',self.data,ret.HOST)
        again=ret.bind('POST','/api//create/?q',json.dumps(self.data).encode(),ret.HOST)
        self.assertEqual(first['return_key'],again['return_key'])
        job=self.api('create/flow',first)['job']
        with patch.dict(os.environ,T3CODE_THREAD_ID='another:thread'):
            other=ret.bind('POST','/api/create/flow',self.data,ret.HOST)
        self.assertNotEqual(other['return_key'],first['return_key'])
        self.assertEqual(self.api('create/flow',other)['job']['id'],job['id'])
        self.assertFalse(self.api('return-status',{'keys':[other['return_key']]})['items'])
        self.api('create/flow',dict(first,request_id='new-request-000002',prompt='another'),400)
        with server.db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM jobs').fetchone()[0],1)
        self.assertEqual((ret.ROOT/'returns.sqlite').stat().st_mode & 0o077,0)

    def test_completion_after_submitter_exit(self):
        data=ret.bind('POST','/api/create/flow',self.data,ret.HOST)
        jid=self.api('create/flow',data)['job']['id']
        raw=b'\x89PNG\r\n\x1a\n'+b'z'*300
        digest=hashlib.sha256(raw).hexdigest()
        with server.db() as db:
            db.execute("UPDATE jobs SET state='done',media_sha=? WHERE id=?",(digest,jid))
        events=[]
        def http(method,path,body=None,**kw):
            if method=='POST':
                self.assertEqual(path,'/api/return-status')
                return self.api('return-status',body)
            self.assertEqual(path,'/api/creation/'+jid)
            return {'job':dict(id=jid,kind='image',engine='flow',state='done',
                       media_ready=True,media_ver=digest[:12])}
        mock=SimpleNamespace(base_url=lambda:ret.HOST,_transport_json=http,
                  _flow_receipt=lambda job,key,completed:events.append(('flow',key)),
                  _download_media=lambda j,t,p,kind:p.write_bytes(raw))
        origin={'threadId':'original:thread','activeRunId':'work'}
        saved=[]
        def t3(op,target,*args,**kw):
            self.assertEqual(target,'original:thread')
            if op=='show':
                return dict(thread=origin,messages=saved)
            self.assertEqual((op,args),('send',('-',)))
            saved.append(dict(role='user',runId='new',text=kw['message']))
            return dict(threadId=target,runId='new')
        with patch.dict(os.environ,T3CODE_THREAD_ID='different:thread'),patch.object(ret,'t3',side_effect=t3):
            self.assertFalse(ret.sweep(mock))
            self.assertFalse(saved)
            origin['activeRunId']=None
            with ret.database() as db:
                db.execute('UPDATE files SET due=0')
            self.assertFalse(ret.sweep(mock))
            self.assertFalse(ret.sweep(mock))
        self.assertEqual(events,[('flow',jid)])
        self.assertEqual(len(saved),1)
        with ret.database() as db:
            row=db.execute('SELECT * FROM files').fetchone()
            self.assertEqual((row['state'],row['receipt']),('delivered','new'))
            self.assertEqual(Path(row['path']).read_bytes(),raw)
            self.assertEqual(json.loads(Path(row['path']).with_name('原单.json').read_text())['original'],jid)
            self.assertIn(row['path'],saved[0]['text'])
            self.assertNotIn(self.data['prompt'],saved[0]['text'])

    def test_wrong_receipt_and_corrupt_download(self):
        row=self.sample()
        text=ret.note([row])
        original=dict(text=text,runId='r1',role='user')
        for bad in [dict(text=ret.marker(row['job'])),dict(role='assistant'),
                    dict(runId='wrong'),dict(text=text.replace(row['path'],'other'))]:
            self.assertIsNone(ret.seen([dict(original,**bad)],dict(row,receipt='r1')))
        ret.claim([row])
        snapshot=dict(thread={'threadId':row['thread']},messages=[original])
        with patch.object(ret,'t3',return_value=snapshot) as mock,patch.object(ret.sys,'argv',['check','verify']):
            ret.main()
            self.assertEqual(mock.call_count,1)
        with ret.database() as db:
            self.assertEqual(db.execute('SELECT state FROM files').fetchone()[0],'delivered')
        cli=SimpleNamespace(_transport_json=lambda *a,**k:{'job':dict(id=row['job'],state='done',kind='image',
            engine='flow',media_ready=True,media_ver=row['sha'][:12])},
            _flow_receipt=lambda *a,**k:None,
            _download_media=lambda j,t,p,kind:p.write_bytes(b'\x89PNG\r\n\x1a\nchanged'))
        with self.assertRaisesRegex(ValueError,'file mismatch'):
            ret.materialize(cli,row)

    def test_installer_patches_once(self):
        stub='def call():\n    url = f"{base_url()}{path}"\n    if ok:\n        tmp.replace(dst)\n        return size'
        source=installer.patched(stub)
        self.assertEqual(installer.patched(source),source)
        self.assertEqual(source.count('feimu_return.bind('),1)
        with self.assertRaises(RuntimeError):
            installer.patched(stub.replace('return size','return False'))

    def relay_fixture(self,*,unavailable=True):
        if unavailable:
            self.enterContext(patch.object(ret.feimu_quiet,'call',side_effect=OSError('unavailable')))
        row=self.sample()
        ret.update(row['job'],'restore')
        hook=ret.ROOT/'relay'
        hook.write_text('https://relay.t3.codes/test/private-endpoint')
        hook.chmod(0o600)
        return row,SimpleNamespace(base_url=lambda:ret.HOST)

    def closed_fixture(self,*,archived=False,settled=True):
        row,cli=self.relay_fixture(unavailable=False)
        target=row['thread']
        state=dict(threadId=target,activeRunId=None,latestRunId='prior',status='completed',
                   pendingRequestCount=0,archived=archived,settled=settled)
        items=[]
        ops=[]
        def fake(op,tid,**kw):
            self.assertEqual(tid,target)
            ops.append(op)
            if op=='read':
                return dict(thread=dict(state),items=list(items),recentRuns=[],hasMore=False)
            if op=='send':
                self.assertFalse(state['archived'])
                self.assertEqual(kw['clientRequestId'],'feimu-return-'+ret.marker(row['job']).lower())
                self.assertEqual(kw['message'],ret.note([row]))
                items.append(dict(type='user_message',sourceThreadId=tid,runId='recv',messageId='msg',
                                  text=kw['message'],status='completed'))
                state.update(latestRunId='recv',settled=False)
                return dict(threadId=tid,runId='recv',messageId='msg',delivery='started')
            if op=='wait':
                self.assertEqual(kw['runId'],'recv')
                return dict(threadId=tid,runId='recv',timedOut=False,status='completed')
            self.assertIn(op,('unarchive','settle','archive'))
            if op=='settle':
                state['settled']=True
            else:
                state['archived']=op=='archive'
            return {}
        self.enterContext(patch.object(ret.feimu_quiet,'call',side_effect=fake))
        self.enterContext(patch.object(ret,'t3',side_effect=AssertionError('no alternate sender')))
        alarm=self.enterContext(patch.object(ret,'post_wake',return_value='accepted'))
        return row,cli,state,items,ops,alarm

    def test_archived_quiet_restore_and_duplicate(self):
        row,cli,state,items,ops,alarm=self.closed_fixture(archived=True)
        self.assertFalse(ret.sweep(cli))
        self.assertEqual(ops,['read','unarchive','read','send'])
        self.assertFalse(ret.relay_one())
        self.assertFalse(ret.sweep(cli))
        self.assertEqual(ops[4:],['wait','read','settle','read','archive','read'])
        self.assertTrue(state['settled'] and state['archived'])
        ret.update(row['job'],'restore')
        self.assertFalse(ret.sweep(cli))
        self.assertEqual(ops.count('send'),1)
        self.assertEqual(ops.count('unarchive'),1)
        with ret.database() as db:
            self.assertEqual(tuple(db.execute('SELECT state,receipt FROM files').fetchone()),('delivered','recv'))
            self.assertIsNone(db.execute('SELECT * FROM closed_returns').fetchone())
        alarm.assert_not_called()

    def test_settled_quiet_timeout_then_finish(self):
        row,cli,state,items,ops,alarm=self.closed_fixture()
        self.assertFalse(ret.sweep(cli))
        with patch.object(ret.feimu_quiet,'call',return_value=dict(
                threadId=row['thread'],runId='recv',status='running',timedOut=True)):
            self.assertFalse(ret.sweep(cli))
        self.assertFalse(state['settled'])
        self.assertFalse(ret.sweep(cli))
        self.assertTrue(state['settled'])
        self.assertFalse(state['archived'])
        self.assertEqual(ops.count('send'),1)
        self.assertNotIn('archive',ops)
        alarm.assert_not_called()

    def test_quiet_preserves_new_work_and_pending_input(self):
        row,cli,state,items,ops,alarm=self.closed_fixture(archived=True)
        state.update(pendingRequestCount=1)
        self.assertFalse(ret.sweep(cli))
        self.assertEqual(ops,['read'])
        state.update(pendingRequestCount=0)
        ret.update(row['job'],'restore')
        self.assertFalse(ret.sweep(cli))
        state.update(latestRunId='newer',activeRunId='newer',status='running')
        self.assertFalse(ret.sweep(cli))
        self.assertEqual(ops.count('send'),1)
        self.assertFalse(state['settled'] or state['archived'])
        alarm.assert_not_called()

    def test_quiet_lost_send_receipt_only_reconciles(self):
        row,cli,state,items,ops,alarm=self.closed_fixture(archived=True,settled=False)
        fake=ret.feimu_quiet.call.side_effect
        def lost(op,*args,**kw):
            data=fake(op,*args,**kw)
            if op=='send':
                raise TimeoutError('do not send twice')
            return data
        with patch.object(ret.feimu_quiet,'call',side_effect=lost):
            self.assertTrue(ret.sweep(cli))
            self.assertFalse(ret.relay_one())
            self.assertFalse(ret.sweep(cli))
        self.assertTrue(state['archived'])
        self.assertNotIn('settle',ops)
        self.assertEqual(ops.count('send'),1)
        self.assertFalse(ret.due_files(include_pending=True))

    def test_quiet_wait_instruction_defers_until_explicit_verification(self):
        row,cli,state,items,ops,alarm=self.closed_fixture()
        self.assertFalse(ret.sweep(cli))
        with patch.object(ret.feimu_quiet,'call',return_value=dict(
                threadId=row['thread'],runId='recv',status='running',timedOut=True,
                next='await completion')) as wait:
            self.assertFalse(ret.sweep(cli))
            self.assertEqual(ret.sweep(cli),['receipt'])
            wait.assert_called_once()
        with patch.object(ret.sys,'argv',['check','verify']),patch.object(ret,'t3',return_value=dict(
                thread=state,messages=[dict(text=items[0]['text'],role='user',runId='recv')])):
            ret.main()
        self.assertTrue(state['settled'])
        self.assertEqual(ops.count('send'),1)
        alarm.assert_called_once()

    def test_prior_marker_on_older_page_never_sent_again(self):
        row,cli,state,items,ops,alarm=self.closed_fixture(archived=True)
        item=dict(type='user_message',sourceThreadId=row['thread'],runId='old',messageId='msg',
                  text=ret.note([row]),status='completed')
        pages=[dict(thread=state,items=[],recentRuns=[],hasMore=True,earlierPosition=50),
               dict(thread=state,items=[item],recentRuns=[],hasMore=False)]
        with patch.object(ret.feimu_quiet,'call',side_effect=pages) as calls:
            self.assertFalse(ret.sweep(cli))
            self.assertEqual([c.args[0] for c in calls.call_args_list],['read','read'])
        self.assertFalse(ret.due_files(include_pending=True))
        alarm.assert_not_called()

    def test_bad_target_and_unconfirmed_delivery_only_alert_once(self):
        row,cli,state,items,ops,alarm=self.closed_fixture()
        state['threadId']='unrelated'
        for delta in (0,600):
            with patch.object(ret.time,'time',return_value=int(time.time())+delta):
                self.assertTrue(ret.sweep(cli))
        alarm.assert_called_once()
        self.assertNotIn('send',ops)
        state['threadId']=row['thread']
        self.assertFalse(ret.sweep(cli))
        items.clear()
        self.assertTrue(ret.sweep(cli))
        self.assertTrue(ret.sweep(cli))
        self.assertEqual(ops.count('send'),1)
        self.assertFalse(ret.relay_one())
        self.assertEqual(alarm.call_count,2)
        self.assertNotIn('settle',ops)

    def test_archive_exception_wake_is_identified_and_keeps_files_private(self):
        row,cli=self.relay_fixture()
        def accept(request,timeout):
            self.assertEqual(request.get_method(),'POST')
            self.assertEqual(request.get_header('User-agent'),'Feimu-Studio/1.0 (Media Return)')
            self.assertEqual(request.get_header('Content-type'),'application/json')
            data=json.loads(request.data)
            self.assertEqual(set(data),{'event','wake'})
            self.assertEqual(data['event'],'feimu.media.return.v1')
            self.assertRegex(data['wake'],'^[a-f0-9]{32}$')
            reply=io.BytesIO(b'{"deliveryId":"delivery:relay:example"}')
            reply.status=202
            return reply
        opener=Mock()
        opener.open.side_effect=accept
        with patch.object(ret.urllib.request,'build_opener',return_value=opener) as build:
            self.assertEqual(ret.sweep(cli),['transfer'])
            self.assertEqual(ret.sweep(cli),['transfer'])
            opener.open.assert_called_once()
            self.assertIsInstance(build.call_args.args[0],ret.NoRedirect)
        self.assertEqual(ret.due_files()[0]['state'],'restore')
        self.assertIsNone(ret.due_files()[0]['sent'])
        self.assertEqual(ret.due_files()[0]['job'],row['job'])

    def test_relay_denied_then_recovers_without_replaying_delivery(self):
        row,cli=self.relay_fixture()
        opener=Mock()
        denied=urllib.error.HTTPError('https://relay.t3.codes/test/private-endpoint',403,
            'private-error',{},io.BytesIO(b'error code: 1010\n'))
        ok=io.BytesIO(b'{"deliveryId":"delivery:relay:private-id"}')
        ok.status=202
        opener.open.side_effect=[denied,ok]
        now=int(time.time())
        with patch.object(ret.urllib.request,'build_opener',return_value=opener),patch.object(ret.time,'time',return_value=now) as clock:
            self.assertEqual(ret.sweep(cli),['transfer','relay-http-403-1010'])
            self.assertEqual(ret.sweep(cli),['transfer','relay-http-403-1010'])
            self.assertEqual(opener.open.call_count,1)
            self.assertEqual(ret.due_files()[0]['state'],'restore')
            clock.return_value=now+61
            self.assertEqual(ret.sweep(cli),['transfer'])
            self.assertEqual(opener.open.call_count,2)
            ret.update(row['job'],'delivered',receipt='original-run')
            clock.return_value=now+601
            self.assertEqual(ret.sweep(cli),[])
            self.assertEqual(opener.open.call_count,2)
        saved=(ret.ROOT/'relay-status.json').read_text()
        self.assertNotIn('private',saved)
        self.assertEqual(json.loads(saved)['result'],'accepted')

    def test_relay_requires_a_receipt_and_never_follows_redirects(self):
        row,cli=self.relay_fixture()
        opener=Mock()
        reply=io.BytesIO(b'{"error":"private endpoint details"}')
        reply.status=202
        opener.open.return_value=reply
        with patch.object(ret.urllib.request,'build_opener',return_value=opener):
            self.assertEqual(ret.sweep(cli),['transfer','relay-unconfirmed'])
        self.assertEqual(ret.due_files()[0]['state'],'restore')
        self.assertIsNone(ret.NoRedirect().redirect_request(None,None,302,None,None,'https://other.invalid'))
        self.assertNotIn('private',(ret.ROOT/'relay-status.json').read_text())
        ret.update(row['job'],'restore',wait=600)
        with patch.object(ret.urllib.request,'build_opener') as build:
            self.assertEqual(ret.sweep(cli),[])
            build.assert_not_called()

    def test_archive_network_outage_backs_off_without_losing_original(self):
        row,cli=self.relay_fixture()
        stamp=ret.ROOT/'relay-status.json'
        stamp.write_text('{"next":"broken"}')
        now=int(time.time())
        with patch.object(ret,'post_wake',side_effect=TimeoutError('private')) as post, \
                patch.object(ret.time,'time',return_value=now) as clock:
            for count,delay in enumerate([60,120,240,300,300],1):
                self.assertEqual(ret.sweep(cli),['transfer','relay-TimeoutError'])
                self.assertEqual(post.call_count,count)
                self.assertEqual(json.loads(stamp.read_text()),dict(
                    at=now,incident='transfer',result='relay-TimeoutError',failures=count,next=now+delay))
                now+=delay
                clock.return_value=now
        pending,=ret.due_files()
        self.assertEqual((pending['state'],pending['job'],pending['sent']),('restore',row['job'],None))


if __name__=='__main__':
    unittest.main()
