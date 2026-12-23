#!/usr/bin/env python3
"""Mac-side private bridge. Run from the dedicated Ego Lite operator account only."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

BASE = Path.home()/'.local/share/feimu-ego/work'
COMMAND = ['ssh','-T','-o','BatchMode=yes','-o','ConnectTimeout=8','-o','ServerAliveInterval=15',
           '-o','ServerAliveCountMax=3',os.environ.get('FEIMU_EGO_HOST','lax-vps'),
           'runuser -u h3-studio -- /usr/bin/python3 -B /opt/h3-studio/current/flow_bridge.py']


def home(ticket):
    if not re.fullmatch('[0-9a-f]{32}',ticket):
        raise ValueError('Invalid ticket')
    return BASE/ticket


def unpack(stream):
    line = stream.readline(128*1024)
    if not line:
        raise ValueError('No confirmation. Do not click or submit again.')
    packet = json.loads(line)
    if not packet or not isinstance(packet,dict):
        return packet
    folder = home(packet['ticket'])
    folder.mkdir(mode=0o700)
    for item in packet.get('inputs',[]):
        if not re.fullmatch(r'input-\d+\.(jpg|jpeg|png|webp)',item['name']):
            raise ValueError('Invalid reference')
        remaining = int(item['size'])
        if not 0<remaining<=32*1024**2:
            raise ValueError('Invalid reference size')
        with (folder/item['name']).open('xb') as f:
            while remaining:
                block = stream.read(min(remaining,1024**2))
                if not block:
                    raise ValueError('Truncated input')
                f.write(block)
                remaining -= len(block)
    (folder/'task.json').write_text(json.dumps(packet,ensure_ascii=False,indent=2))
    if 'prompt' in packet:
        (folder/'prompt.txt').write_text(packet['prompt'])
    return {'ticket':packet['ticket'],'mode':packet['mode'],'reason':packet['reason'],
            'folder':str(folder),'expires':packet['expires']}


def request(req, source=None):
    with subprocess.Popen(COMMAND,stdin=subprocess.PIPE,stdout=subprocess.PIPE) as p:
        try:
            p.stdin.write(json.dumps(req).encode()+b'\n')
            if source:
                with source.open('rb') as f:
                    shutil.copyfileobj(f,p.stdin)
            p.stdin.close()
            answer = unpack(p.stdout)
            if p.wait(timeout=30):
                raise ValueError('Unconfirmed operation. Do not click again.')
            return answer
        finally:
            if p.poll() is None:
                p.kill()


def cleanup():
    # Only private transfer copies produced by this client. Never delete user downloads.
    for folder in BASE.iterdir():
        if not re.fullmatch('[0-9a-f]{32}',folder.name) or folder.is_symlink() or not folder.is_dir():
            continue
        if time.time()-folder.stat().st_mtime<86400:
            continue
        for path in folder.iterdir():
            if re.fullmatch(r'(task\.json|prompt\.txt|input-\d+\.(jpg|jpeg|png|webp))',path.name):
                path.unlink(missing_ok=True)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    actions = parser.add_subparsers(dest='action',required=True)
    actions.add_parser('pending')
    actions.add_parser('claim')
    for name in ['arm','checked','finish','stop']:
        sub = actions.add_parser(name)
        sub.add_argument('ticket')
        if name!='stop':
            sub.add_argument('--account',required=True)
        if name=='arm':
            sub.add_argument('--quote',type=int,required=True)
            sub.add_argument('--confirm',type=int,required=True)
        if name=='finish':
            sub.add_argument('--matched',action='store_true',required=True)
            sub.add_argument('--source',required=True)
            sub.add_argument('--project')
            sub.add_argument('--file',type=Path,required=True)
        if name=='checked':
            sub.add_argument('--ready',action='store_true',required=True)
        if name=='stop':
            sub.add_argument('reason')
    req = vars(parser.parse_args())
    BASE.mkdir(mode=0o700,parents=True,exist_ok=True)
    if req['action']=='claim':
        cleanup()
    source = req.pop('file',None)
    if 'ticket' in req:
        folder = home(req['ticket'])
        if not (folder/'task.json').is_file():
            raise ValueError('No local claim')
        if source:
            if source.is_symlink() or not source.is_file() or source.resolve().parent!=folder.resolve():
                raise ValueError('Copy the exact downloaded artwork into the claim folder first')
            if source.name not in ('result.mp4','result.png','result.jpg','result.webp'):
                raise ValueError('Invalid result filename')
            with source.open('rb') as f:
                req['digest']=hashlib.file_digest(f,'sha256').hexdigest()
            req['size']=source.stat().st_size
    response = request(req,source)
    if isinstance(response,dict):
        print(json.dumps(response,ensure_ascii=False) if response else 'EMPTY')
    else:
        print(response if isinstance(response,str) else ('PENDING' if response else 'EMPTY'))


if __name__=='__main__':
    try:
        main()
    except (OSError,ValueError,subprocess.SubprocessError) as e:
        sys.exit(str(e)[:140])
