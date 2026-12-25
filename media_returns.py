"""Private return receipts. The server never knows or selects a T3 thread."""
import json
import re

TOKEN = re.compile(r'[0-9a-f]{32}')


def same_inputs(src, dst):
    if (src['visitor'] is not None or src['state'] != 'failed' or
            any(src[k] != dst[k] for k in ('engine','precision','aspect','seconds','frame','parent')) or
            json.loads(src['refs'] or '[]') != json.loads(dst['refs'] or '[]')):
        return False

    def shots(job):
        return [(s.get('h3_prompt') or s.get('prompt'), s.get('frame'), s.get('end_frame'),
                 s.get('refs'), s.get('seconds'), bool(s.get('cut'))) for s in json.loads(job['shots'] or '[]')]
    return bool(shots(src)) and shots(src) == shots(dst)


def bind(handler, c, data, jid, visitor, retry=None):
    """Insert once in the creation transaction. Replays never rebind a job."""
    if visitor is not None:
        return
    # retry_image has already been authenticated and reconstructed by flow_retry.
    # A private resume with a fresh request must also prove identical inputs.
    if not retry:
        token = data.get('return_key')
        origin = data.get('resume_of')
        legacy = re.fullmatch(r'feimu-resume-([a-f0-9]{32})', str(data.get('request_id')))
        if not (token or origin or legacy) or not handler.admin_bearer():
            return
        retry = origin or (legacy and legacy[1])
        if not retry:
            if isinstance(token,str) and TOKEN.fullmatch(token):
                if c.execute('SELECT 1 FROM media_returns WHERE token=?',(token,)).fetchone():
                    raise ValueError('Return key already bound')
                c.execute('INSERT INTO media_returns(job,root,token) VALUES(?,?,?)', (jid,jid,token))
            return
        if not isinstance(retry,str) or not TOKEN.fullmatch(retry):
            raise ValueError('Invalid resume source')
        src = c.execute('SELECT * FROM jobs WHERE id=?', (retry,)).fetchone()
        dst = c.execute('SELECT * FROM jobs WHERE id=?', (jid,)).fetchone()
        if not src or not same_inputs(src,dst):
            raise ValueError('Resume inputs do not match')
    c.execute('''INSERT INTO media_returns(job,root,token)
                 SELECT ?,root,token FROM media_returns WHERE job=?''', (jid,retry))


def status(handler, data, srv):
    if not handler.admin_bearer():
        srv.fail(403,'需要工作台凭据')
    keys = data.get('keys')
    if (not isinstance(keys,list) or not 1 <= len(keys) <= 100 or
            not all(isinstance(k,str) and TOKEN.fullmatch(k) for k in keys)):
        srv.fail(400,'无效的回传查询')
    with srv.ro_db() as c:
        results = [dict(r) for r in c.execute('''SELECT m.token,m.root,j.id,j.state,j.media_sha,
            j.created,j.updated,j.engine,j.aspect,
            CASE WHEN j.precision='image-bf16' THEN 'image' ELSE 'video' END kind
            FROM media_returns m JOIN jobs j ON j.id=m.job WHERE j.visitor IS NULL
            AND m.token IN (''' + ','.join('?'*len(keys)) + ') ORDER BY j.created,j.id', keys)]
    return handler.send(200, {'items':results})
