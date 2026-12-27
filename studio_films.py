"""Durable one-click storyboard production. A web process restart never resubmits a saved take."""
import fcntl
import hashlib
import json
import threading
import time
import uuid

import db_runtime
import director
import flow_retry
import media
import prompt_compiler
import refs
import storyboard
import storyboard_routes
import studio_orders
import studio_routes

WAKE = threading.Event()
LIVE = ('working', 'joining')


class Runner:
    """Internal adapter with the original visitor, no admin credentials or watch grants."""
    def __init__(self, visitor, ip):
        self.headers = {}
        self.client_address = (ip, 0)
        self.owner = visitor

    def visitor(self, c):
        return self.owner

    def admin_bearer(self):
        return False

    def send(self, status, result, **kwargs):
        return result


def active_refs(c):
    keep = set()
    for row in c.execute("SELECT plan FROM film_runs WHERE state IN ('working','joining')"):
        p = json.loads(row[0])
        keep.update(p['refs'])
        for shot in p['parts']:
            keep.update(f['ref'] for f in shot['frames'] if f.get('ref'))
    return keep


def describe(row):
    p = json.loads(row['plan'])
    return dict(id=row['id'], board=row['board'], direction_id=p['direction'], title=p['title'],
                state=row['state'], message=row['message'], total=len(p['parts']),
                finished=sum(bool(s.get('ready')) for s in p['parts']), master=row['master'],
                updated=row['updated'])


def owned(c, jid, visitor, srv):
    job = c.execute("SELECT * FROM jobs WHERE id=? AND visitor IS ?", (jid,visitor)).fetchone()
    if not job:
        srv.fail(404, '原素材或镜头已不可用，请重新选择。')
    return job


def reusable(c, jid, visitor, srv, image):
    if not jid:
        return None
    j = owned(c, jid, visitor, srv)
    if (j['precision']=='image-bf16') != image:
        srv.fail(409, '分镜素材类型不匹配。')
    if j['state'] in ('failed','cancelled'):
        if flow_retry.image_hold(c, jid, srv.now()):
            srv.fail(409, flow_retry.PENDING)
        return None
    return jid


def start(c, h, d, visitor, srv):
    board = c.execute('SELECT * FROM storyboards WHERE id=? AND visitor IS ?',
                      (srv.s(d.get('board'),80),visitor)).fetchone()
    if not board:
        srv.fail(404, '未找到分镜表。')
    current = c.execute("SELECT * FROM film_runs WHERE board=? AND state IN ('working','joining')",
                        (board['id'],)).fetchone()
    if current:
        return current
    if d.get('updated') != board['updated']:
        srv.fail(409, '分镜已变动，请重新打开后继续。')
    last = c.execute("SELECT * FROM film_runs WHERE board=? ORDER BY rowid DESC LIMIT 1",(board['id'],)).fetchone()
    if last and last['state']=='done' and json.loads(last['plan'])['revision']==board['updated']:
        return last
    studio_orders.admit_guest(c,visitor,srv)
    if visitor and not srv.guest_video.enabled(srv.DATA):
        srv.fail(409, '暂未开启访客视频工位。')
    bible = d.get('bible') if isinstance(d.get('bible'),dict) else storyboard_routes._topic_bible(
        c, board['topic_id'], visitor)
    sb = storyboard._load_sb_bundle(c,board,bible=bible)
    if not 1 <= len(sb['shots']) <= 12 or len({s['id'] for s in sb['shots']}) != len(sb['shots']):
        srv.fail(400, '支持 1 至 12 个不同编号的镜头。')
    inputs = d.get('refs',[])
    if not isinstance(inputs,list) or len(inputs)>7 or not all(isinstance(i,str) and i for i in inputs):
        srv.fail(400,'无效的分镜参考图。')
    studio_orders.validate_refs(c,visitor,inputs,srv)
    plan = dict(title=sb['title'] or '分镜成片', direction=board['direction_id'], refs=inputs,
                aspect=sb['aspect'], quality=d.get('quality') or 'hd_fast', parts=[])
    if plan['aspect'] not in ('landscape','portrait','16:9','9:16') or plan['quality'] not in (
            'standard','fast','hd','hd_fast','auto'):
        srv.fail(400,'请选择横屏或竖屏及有效的视频质量。')
    cost = 0
    for sh in sb['shots']:
        sec = int(sh['seconds'])
        if not 3 <= sec <= 15:
            srv.fail(400, '请将每个镜头设置在 3 到 15 秒内。')
        vid = None if sh['video_stale'] else reusable(c,sh.get('video_job_id'),visitor,srv,False)
        part = dict(id=sh['id'], hash=sh['input_hash'], video=vid, frames=[], seconds=sec)
        plan['parts'].append(part)
        if vid:
            continue
        mode = sh.get('gen_mode') or 'first_frame'
        for role in ('first','last'):
            old = next((f for f in sh['frames'] if f['role']==role and f['active']), None)
            if role=='last' and (mode!='first_last' or not (sh.get('end_keyframe_prompt') or old)):
                continue
            if role=='first' and not old and mode in ('t2v','ref_multi'):
                continue
            if sh[role+'_stale']:
                old = None
            old = old or {}
            ref = old.get('ref_id')
            job = None if ref else reusable(c,old.get('job_id'),visitor,srv,True)
            studio_orders.validate_refs(c,visitor,[ref],srv)
            prompt = ((sh.get('compiled_image_prompt') or sh.get('keyframe_prompt') or sh.get('motion_prompt'))
                      if role=='first' else (sh.get('compiled_end_image_prompt') or sh.get('end_keyframe_prompt')))
            if not (ref or job or prompt):
                srv.fail(409,'分镜缺少关键帧描述。')
            part['frames'].append(dict(role=role,ref=ref,job=job,prompt=prompt or ''))
        mode = ('first_last' if len(part['frames'])==2 else 'first_frame' if part['frames']
                else 'ref_multi' if inputs else 't2v')
        if mode=='first_last' and sec>10:
            srv.fail(400,'首尾帧镜头最长 10 秒，请先调整镜长。')
        part['prompt'] = prompt_compiler.compile_video_prompt(
            sh,bible,mode=mode,engine='flow',lang='en' if d.get('lang')=='en' else 'zh')
        cost += director.flow_credits(sec)
    if visitor and cost>studio_orders.access(c,visitor,srv)['remaining']:
        srv.fail(429,'访客视频积分不足以完成全部镜头，未开始制作。')
    version = hashlib.sha256(srv.pack_bytes([board['updated'],plan])).hexdigest()
    existing = c.execute("SELECT * FROM film_runs WHERE board=? AND state='done' AND version=?",
                         (board['id'],version)).fetchone()
    if existing:
        return existing
    if visitor and c.execute("SELECT 1 FROM film_runs WHERE visitor=? AND state IN ('working','joining')",
                             (visitor,)).fetchone():
        srv.fail(429,'请等待当前成片完成。')
    t = srv.now()
    fid = uuid.uuid4().hex
    plan['revision'] = board['updated']
    ip = h.headers.get('X-Real-IP') or h.client_address[0]
    c.execute("""INSERT INTO film_runs(id,board,visitor,state,plan,created,updated,message,ip,version)
            VALUES(?,?,?,'working',?,?,?,'已保存，等待后台制作',?,?)""",
              (fid,board['id'],visitor,srv.pack(plan),t,t,ip,version))
    return c.execute('SELECT * FROM film_runs WHERE id=?',(fid,)).fetchone()


def http(h, qs, d, srv):
    if h.command=='GET':
        with srv.ro_db() as c:
            visitor = h.visitor(c)
            board = (qs.get('board') or [''])[0]
            rows = c.execute("""SELECT * FROM film_runs WHERE visitor IS ? AND (?='' OR board=?)
                ORDER BY state IN ('working','joining') DESC,created DESC,rowid DESC LIMIT 12""",
                (visitor,board,board)).fetchall()
            result = [describe(r) for r in rows]
        return h.send(200,dict(films=result))
    with srv.db() as c:
        visitor = h.visitor(c)
        if d.get('action')=='start':
            row = start(c,h,d,visitor,srv)
        elif d.get('action')=='stop':
            fid = srv.s(d.get('id'),40)
            if not c.execute("""UPDATE film_runs SET state='paused',message='已暂停，已提交的镜头继续生成',
                    updated=? WHERE id=? AND visitor IS ? AND state='working'""",
                    (srv.now(),fid,visitor)).rowcount:
                srv.fail(409,'成片状态已变化，请刷新。')
            row = c.execute('SELECT * FROM film_runs WHERE id=?',(fid,)).fetchone()
        else:
            srv.fail(400,'无效的成片操作。')
    WAKE.set()
    return h.send(200,dict(film=describe(row)))


def submit(c, srv, row, plan, part, frame=None):
    body = dict(request_id=uuid.uuid4().hex, aspect=plan['aspect'], slug=part['id'].lower())
    if frame:
        body.update(kind='image',seconds=0,direct=True,prompt=frame['prompt'],
                    engine='auto',refs=plan['refs'][:4])
    else:
        sh = dict(seconds=part['seconds'],prompt=part['prompt'])
        if part['frames']:
            for f in part['frames']:
                sh['frame' if f['role']=='first' else 'end_frame'] = f['ref']
        elif plan['refs']:
            sh['refs'] = plan['refs']
        body.update(kind='video',seconds=part['seconds'],shots=[sh],prompt=sh['prompt'],
                    engine='flow',quality=plan['quality'])
    result, wake = studio_orders.submit(Runner(row['visitor'],row['ip']),c,body,row['visitor'],srv)
    jid = result['job']['id']
    if frame:
        frame['job'] = jid
        key = (row['board'],part['id'],frame['role'])
        c.execute('UPDATE shot_frames SET active=0 WHERE storyboard_id=? AND shot_id=? AND role=?',key)
        c.execute("""INSERT INTO shot_frames(id,storyboard_id,shot_id,role,job_id,compiled_prompt,input_hash,active,created)
            VALUES(?,?,?,?,?,?,?,1,?)""",(uuid.uuid4().hex,*key,jid,frame['prompt'],part['hash'],srv.now()*1000))
    else:
        part['video'] = jid
        board = json.loads(c.execute('SELECT data FROM storyboards WHERE id=?',(row['board'],)).fetchone()[0])
        target = next(s for s in board['shots'] if s['id']==part['id'])
        target.update(video_job_id=jid,video_input_hash=part['hash'])
        c.execute('UPDATE storyboards SET data=? WHERE id=?',(srv.pack(board),row['board']))
    plan['revision'] = max(plan['revision']+1, int(time.time()*1000))
    c.execute('UPDATE storyboards SET updated=? WHERE id=?',(plan['revision'],row['board']))
    return wake


def save(c,srv,row,p,state,message,master=None):
    c.execute('UPDATE film_runs SET plan=?,updated=?,state=?,message=?,master=? WHERE id=?',
              (srv.pack(p),srv.now(),state,message,master,row['id']))
    db_runtime.mark_write_hint('film',row['id'],row['visitor'] or '__owner__')


def advance(srv, fid):
    """Commit one transition at a time. Keep media I/O outside the writer lock."""
    copy = join = None
    wake = False
    with srv.db() as c:
        row = c.execute("SELECT * FROM film_runs WHERE id=? AND state IN ('working','joining')",(fid,)).fetchone()
        if not row:
            return
        p = json.loads(row['plan'])
        visitor = row['visitor']
        if not c.execute("SELECT 1 FROM storyboards WHERE id=? AND visitor IS ? AND updated=?",
                         (row['board'],visitor,p['revision'])).fetchone():
            return save(c,srv,row,p,'paused','分镜已更改，请核对后继续')
        changed = False
        task = None
        for part in p['parts']:
            if part.get('ready'):
                continue
            jid = part['video']
            if jid:
                j = owned(c,jid,visitor,srv)
                if j['state']=='done':
                    if not media.ready(srv.DATA,j,srv.KEYS):
                        return save(c,srv,row,p,'paused','镜头原件尚未就绪，请核对作品库')
                    part['ready'] = changed = True
                elif j['state'] not in studio_orders.ACTIVE:
                    return save(c,srv,row,p,'paused','镜头未完成，请在分镜中核对原单')
                continue
            pending = False
            for frame in part['frames']:
                if frame.get('ref'):
                    continue
                pending = True
                if not frame['job']:
                    task = task or (part,frame)
                    continue
                j = owned(c,frame['job'],visitor,srv)
                if j['state']=='done' and not copy:
                    copy = (frame,dict(j))
                elif j['state'] not in (*studio_orders.ACTIVE,'done'):
                    return save(c,srv,row,p,'paused','关键帧未完成，请核对后继续')
            if not pending:
                task = (part,None)
                break
        if all(s.get('ready') for s in p['parts']):
            ids = [s['video'] for s in p['parts']]
            if len(ids)==1:
                return save(c,srv,row,p,'done','成片已入库',ids[0])
            join = dict(job_ids=ids,title=p['title'],transition='smooth_audio')
            if row['state']!='joining':
                save(c,srv,row,p,'joining','正在按分镜顺序拼片')
        elif copy:
            keep = srv._active_refs(c)
        elif task:
            studio_orders.validate_refs(c,visitor,[*p['refs'],*[f['ref'] for f in task[0]['frames']]],srv)
            wake = submit(c,srv,row,p,*task)
            save(c,srv,row,p,'working','关键帧制作中' if task[1] else '镜头生成中')
        elif changed:
            save(c,srv,row,p,'working','等待其余镜头')
    if wake:
        db_runtime.notify_wake(srv.DATA,'flow')
    if join:
        studio_routes.handle_stitch(Runner(visitor,row['ip']),join,'',srv,film_id=fid)
    if copy:
        frame,job = copy
        source = media.ensure_local(srv.DATA,job,srv.KEYS)
        ref = refs.copy_file(source,srv.DATA,srv.fail,keep=keep)['id']
        with srv.db() as c:
            if c.execute("SELECT 1 FROM film_runs WHERE id=? AND state='working' AND plan=?",
                         (fid,row['plan'])).fetchone():
                srv._bind_ref(c,ref,visitor)
                frame['ref'] = ref
                save(c,srv,row,p,'working','关键帧已准备')


def tick(srv):
    with srv.ro_db() as c:
        ids = [r[0] for r in c.execute("SELECT id FROM film_runs WHERE state IN ('working','joining') ORDER BY updated")]
    for fid in ids:
        try:
            advance(srv,fid)
        except Exception as exc:
            if isinstance(exc,srv.Problem) and exc.code in (429,503) and '积分' not in str(exc):
                # The enqueue transaction rolled back before creating a job. No operator action required.
                with srv.db() as c:
                    c.execute("UPDATE film_runs SET message=?,updated=? WHERE id=? AND state IN ('working','joining') AND message!=?",
                              ('等待通道恢复或空位',srv.now(),fid,'等待通道恢复或空位'))
                continue
            print('film paused',type(exc).__name__,flush=True)
            msg = str(exc)[:96] if isinstance(exc,srv.Problem) else '制作中断，请核对已保存镜头'
            with srv.db() as c:
                c.execute("""UPDATE film_runs SET state='paused',message=?,updated=?
                        WHERE id=? AND state IN ('working','joining')""",(msg,srv.now(),fid))


def run(srv):
    with (srv.DATA/'.film-worker.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        while True:
            try:
                tick(srv)
            except Exception as exc:
                print('film worker error',type(exc).__name__,flush=True)
            WAKE.wait(2)
            WAKE.clear()
