"""End-to-end API tests with isolated accounts, real sqlite, fake provider and tiny local fixtures."""
import concurrent.futures
import hashlib
import json
import secrets
import unittest
import uuid
from unittest.mock import patch

import flow_pages
import flow_worker as fw
import media
import server
import studio_films
import validate_guest_video as guest


class StudioOps(unittest.TestCase):
    api = guest.GuestVideo.api
    body = guest.GuestVideo.body
    take = guest.GuestVideo.take
    make_clip = guest.GuestVideo.make_clip

    def setUp(self):
        guest.GuestVideo.setUp(self)
        token = secrets.token_hex(32)
        self.cookies.append('h3_sid='+token)
        with server.db() as c:
            c.execute('INSERT INTO sessions(digest,expiry) VALUES(?,?)',(server.digest(token),server.now()+600))
        (self.root/'image-api-only').touch()
        self.enterContext(patch.object(fw.imgapi,'openai_keys',return_value=[('fixture','mock')]))
        fw.beat(force_db=True)
        self.enterContext(patch.object(fw.imgapi,'openai_once',side_effect=AssertionError('no real media')))

    def job(self, jid):
        with server.ro_db() as c:
            return dict(c.execute("SELECT * FROM jobs WHERE id=?",(jid,)).fetchone())

    def test_admission(self):
        policy = dict(personal=30,shared=30,reserve=True,invite_only=True)
        self.api('admin/guest-policy',policy,0,401)
        self.api('admin/guest-policy',policy,2)
        self.api('create',self.body(),0,403)
        for i in (0,1):
            code = self.api('admin/guest-policy',dict(issue=True),2)['code']
            self.assertTrue(self.api('visitor-access',dict(code=code),i)['allowed'])
            if i==0:
                self.api('visitor-access',dict(code=code),1,400)
        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            results = list(pool.map(lambda i:self.api('create',self.body()),range(4)))
        self.assertEqual(len({r['job']['id'] for r in results}),1)
        self.assertEqual(sum(bool(r.get('linked')) for r in results),3)
        self.api('create',self.body(prompt='new'),1,429)
        self.assertEqual(self.api('visitor-access')['remaining'],0)
        self.api('cancel',dict(id=results[0]['job']['id']))
        self.assertEqual(self.api('visitor-access')['remaining'],30)

    def test_same_frame_new_upload(self):
        def post(content,who=0):
            rid=self.api('upload',b'\x89PNG\r\n\x1a\n'+content*280,who)['id']
            return self.api('create',self.body(shots=[dict(prompt='kite',seconds=10,frame=rid)]),who)
        one = post(b'x')
        two = post(b'x')
        self.assertTrue(two['linked'])
        self.assertEqual(one['job']['id'],two['job']['id'])
        self.assertNotEqual(one['job']['id'],post(b'y')['job']['id'])
        self.assertNotEqual(one['job']['id'],post(b'x',1)['job']['id'])
        self.assertEqual(self.api('visitor-access')['used'],60)

    def test_queue(self):
        ids = [self.api('create',self.body(prompt='guest '+str(n)))['job']['id'] for n in range(3)]
        self.assertGreater(self.api('creation/'+ids[-1])['job']['queue_wait_sec'],0)
        for n in (1,2):
            flow_pages.publish(self.root,n,'offline')
        self.assertIsNone(self.api('creation/'+ids[0])['job']['queue_wait_sec'])
        flow_pages.note_gap(self.root,2,'auth')
        flow_pages.publish(self.root,1,'ready')
        owner = self.api('create',self.body(engine='flow'),2)['job']
        self.assertEqual(self.take(1)['id'],owner['id'])
        data = self.api('admin/live',who=2)
        self.assertEqual(data['stations'][0]['job'],owner['id'])
        self.assertEqual(data['stations'][1]['state'],'offline')
        self.assertEqual(data['stations'][1]['reason'],'auth')
        flow_pages.publish(self.root,2,'ready')
        self.assertIn(self.take(2)['id'],ids)

    def test_uncertain_order_does_not_release_budget_or_repeat(self):
        j=self.api('create',self.body())['job']
        t=server.now()
        with server.db() as c:
            c.execute("UPDATE jobs SET state='failed' WHERE id=?",(j['id'],))
            c.execute("""INSERT INTO flow_handoffs(id,job,lease,profile,mode,state,reason,created,expires,payload,armed_at,input_hash)
                     VALUES('hold',?,'private','isolated','submit','stopped','parallel',?,?,'{}',?,'unchanged')""",
                      (j['id'],t,t+120,t))
        self.api('create',dict(retry_original=j['id'],request_id=uuid.uuid4().hex),status=409)
        self.assertEqual(self.api('visitor-access')['used'],30)
        self.assertNotIn('fallback_engine', {k:v for k,v in self.api('creation/'+j['id'])['job']['telemetry'].items() if v})

    def test_original(self):
        rid=self.api('upload',b'\x89PNG\r\n\x1a\n'+b'z'*280)['id']
        for sec in (4,6,9,10,13):
            sh = [dict(prompt='kite',seconds=sec,frame=rid)]
            if sec<=10:
                sh[0]['end_frame']=rid
            orig=self.api('create',self.body(shots=sh,seconds=sec))['job']
            jid=orig['id']
            self.api('cancel',dict(id=jid))
            data = dict(request_id=uuid.uuid4().hex,retry_original=jid)
            self.api('create',data,1,404)
            retry=self.api('create',data)['job']
            self.assertEqual(self.api('create',data)['job']['id'],retry['id'])
            self.assertEqual(self.job(jid)['shots'],self.job(retry['id'])['shots'])
            self.assertEqual((retry['seconds'],retry['engine'],retry['aspect']),(sec,'flow','16:9'))
        self.api('cancel',dict(id=retry['id']))
        server.refs.path(self.root,rid).unlink()
        self.api('create',dict(data,request_id=uuid.uuid4().hex,retry_original=orig['id']),status=409)

    def board(self, mode='t2v'):
        shots=[dict(id=f'shot-{i}',gen_mode=mode,motion_prompt=f'Fly {i}',seconds=3,
                    keyframe_prompt=f'Sky {i}') for i in (1,2)]
        sb=self.api('storyboard/save',dict(topic_id='topic-test',direction_id='dir-test',
                                    shots=shots,aspect='16:9',title='Flight'))['storyboard']
        return dict(action='start',board=sb['id'],updated=sb['updated'])

    def finish(self, jid, color, image=False):
        raw = (b'\x89PNG\r\n\x1a\n'+b'z'*280) if image else self.make_clip(color)
        dest=media.path(self.root,jid,image)
        dest.parent.mkdir(exist_ok=True)
        dest.write_bytes(raw)
        with server.db() as c:
            c.execute("UPDATE jobs SET state='done',progress=100,media_sha=?,result=? WHERE id=?",
                      (hashlib.sha256(raw).hexdigest(),str(dest),jid))

    def plan(self, fid):
        with server.ro_db() as c:
            return json.loads(c.execute("SELECT plan FROM film_runs WHERE id=?",(fid,)).fetchone()[0])

    def test_background(self):
        data=self.board('first_frame')
        self.api('films',data,1,404)
        fid=self.api('films',data)['film']['id']
        self.assertEqual(self.api('films',data)['film']['id'],fid)
        self.assertFalse(self.api('films',who=1)['films'])
        for _ in range(3):
            studio_films.tick(server)
        for part in self.plan(fid)['parts']:
            self.finish(part['frames'][0]['job'],'',True)
        server.setup()
        for _ in range(5):
            studio_films.tick(server)
        for i,part in enumerate(self.plan(fid)['parts']):
            row=self.job(part['video'])
            self.assertEqual(row['guest_flow'],1)
            self.assertTrue(json.loads(row['shots'])[0]['frame'])
            self.finish(row['id'],['cyan','red'][i])
        server.setup()
        studio_films.tick(server)
        studio_films.tick(server)
        film = self.api('films')['films'][0]
        self.assertEqual(film['state'],'done',film)
        master=self.api('creation/'+film['master'])['job']
        fresh = self.api('storyboard/dir-test')['storyboard']
        self.assertEqual(self.api('films',dict(data,updated=fresh['updated']))['film']['id'],fid)
        self.assertTrue(master['media_ready'])
        self.assertEqual(master['seconds'],6)
        self.api('creation/'+film['master'],who=1,status=404)
        with server.ro_db() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM jobs WHERE visitor IS NOT NULL").fetchone()[0],5)
        fw.videoapi.render.assert_not_called()

    def test_resume_only_missing_shots(self):
        body=self.board()
        fid=self.api('films',body)['film']['id']
        studio_films.tick(server)
        first=self.plan(fid)['parts'][0]['video']
        self.finish(first,'purple')
        studio_films.tick(server)
        second=self.plan(fid)['parts'][1]['video']
        with server.db() as c:
            c.execute("UPDATE jobs SET state='failed',message='未提交' WHERE id=?",(second,))
        studio_films.tick(server)
        self.assertEqual(self.api('films')['films'][0]['state'],'paused')
        fresh=self.api('storyboard/dir-test')['storyboard']
        resumed=self.api('films',dict(body,updated=fresh['updated']))['film']['id']
        studio_films.tick(server)
        plan=self.plan(resumed)
        self.assertEqual(plan['parts'][0]['video'],first)
        self.assertNotIn(plan['parts'][1]['video'],(None,second))
        self.assertEqual(self.api('visitor-access')['used'],18)
        with server.db() as c:
            c.execute("UPDATE storyboards SET updated=updated+1 WHERE id=?",(body['board'],))
        studio_films.tick(server)
        self.assertEqual(self.api('films')['films'][0]['state'],'paused')

    def test_visitor_image_replay(self):
        rid=self.api('upload',b'\x89PNG\r\n\x1a\n'+b'z'*280)['id']
        image=self.api('create',self.body(kind='image',seconds=0,refs=[rid]))['job']
        self.api('cancel',dict(id=image['id']))
        got=self.api('create',dict(request_id=uuid.uuid4().hex,retry_original=image['id']))['job']
        self.assertEqual(self.job(image['id'])['refs'],self.job(got['id'])['refs'])
        self.assertEqual(self.job(got['id'])['engine'],'image-api')

    def test_stop(self):
        fid=self.api('films',self.board())['film']['id']
        self.api('films',dict(action='stop',id=fid),1,409)
        studio_films.tick(server)
        self.api('films',dict(action='stop',id=fid))
        studio_films.tick(server)
        self.assertFalse(self.plan(fid)['parts'][1]['video'])


if __name__=='__main__':
    unittest.main()
