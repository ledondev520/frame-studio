"""Install the Mac return agent alongside the existing private feimu-flow client."""
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import tempfile

HOME = Path.home()
KIT = HOME/'.ultra-kit'
ROOT = HOME/'.local/share/feimu-returns'
LABEL = 'local.feimu.returns'


def patched(source):
    # Keep the generating client and its billing/receipt gates in place.
    edits = [
        ('    url = f"{base_url()}{path}"', '''    if method.upper() == "POST":
        import feimu_return
        body = feimu_return.bind("POST", path, body, base_url())
    url = f"{base_url()}{path}"'''),
        ('        tmp.replace(dst)\n        return size', '''        tmp.replace(dst)
        if base_url() == DEFAULT_BASE_URL:
            try:
                import feimu_return
                feimu_return.remember_file(jid, dst)
            except Exception:
                pass  # A missing local hint never invalidates the downloaded original.
        return size'''),
    ]
    for old,new in edits:
        if new in source:
            continue
        if source.count(old)!=1:
            raise RuntimeError('unrecognized client version')
        source=source.replace(old,new,1)
    compile(source,'feimu_flow.py','exec')
    return source


def atomic(target,content,mode):
    if target.is_symlink():
        raise ValueError('unexpected symlink')
    with tempfile.NamedTemporaryFile(dir=target.parent,delete=False) as temp:
        temp.write(content)
        os.fchmod(temp.fileno(),mode)
    os.replace(temp.name,target)


def install():
    os.umask(0o077)
    root=ROOT
    root.mkdir(mode=0o700,parents=True,exist_ok=True)
    if root.is_symlink() or root.stat().st_mode & 0o077:
        raise ValueError('private ledger directory required')
    files={KIT/name:Path(__file__).with_name(name).read_bytes()
           for name in ('feimu_return_tools.js','feimu_quiet.py','feimu_return.py')}
    for target,content in files.items():
        if target.suffix=='.py':
            compile(content,target.name,'exec')
    client=KIT/'feimu_flow.py'
    adapter=KIT/'feimu_return.py'
    patched_client=patched(client.read_text()).encode()
    if client.is_symlink() or not (HOME/'.local/bin/feimu-flow').samefile(client):
        raise RuntimeError('unexpected feimu-flow installation')
    backup=Path(tempfile.mkdtemp(prefix='before-',dir=root))
    dest=HOME/'Library/LaunchAgents'/f'{LABEL}.plist'
    for f in (client,*files,dest):
        if f.exists():
            shutil.copy2(f,backup/f.name)
    spec=dict(Label=LABEL,ProgramArguments=[sys.executable,'-B',str(adapter),'run'],
              EnvironmentVariables=dict(PATH=str(HOME/'.local/bin')+':/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin'),
              RunAtLoad=True,StartInterval=30,ProcessType='Background',Umask=0o077)
    domain='gui/'+str(os.getuid())
    running=subprocess.run(['launchctl','print',domain+'/'+LABEL],capture_output=True).returncode==0
    if running and (not dest.exists() or plistlib.loads(dest.read_bytes())!=spec):
        raise RuntimeError('different return agent already loaded')
    if dest.exists() and plistlib.loads(dest.read_bytes())!=spec:
        raise RuntimeError('different existing return agent')
    for target,content in files.items():
        atomic(target,content,0o600)
    atomic(client,patched_client,client.stat().st_mode & 0o777)
    if not running:
        atomic(dest,plistlib.dumps(spec),0o600)
        subprocess.run(['plutil','-lint',str(dest)],check=True)
        subprocess.run(['launchctl','bootstrap',domain,str(dest)],check=True)
    print('Return agent installed. Local backup:',backup)


if __name__=='__main__':
    install()
