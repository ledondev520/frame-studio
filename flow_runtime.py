"""Pin the Flow UI driver separately from the login/credits venv (both say 0.119.0)."""
import hashlib
import os
from pathlib import Path

REVISION = '8f71a86de766eff9d751e8e13eb9706540e9bce2'
ARCHIVE_SHA256 = '03d2b583bbe0731f298027db5f9886fcf262e9d0b7560305cec52cd386f8fd46'
BASE = Path('/opt/h3-studio')
# Check the command selector, quote checks and single-submit guard, not a version string.
TRANSPORTS = {
    '_mc_direct_command': '5511f584b005eb0b94daecfa97bb6057a0cacd45fea902e5b28c9c385ea5553f',
    '_mc_editor_gate': '2369870251b94d68262c83132469f1f0da68b19ba772683faeb4f25167ee07fe',
    '_mc_settings_pane': '8701c0fad007c5f1f492b9b288c4139335cf9f76e3d1b857a95779900714df18',
    '_mc_common': '4308911f97198fc2d6d5486a34efb73565b00ede346a442fb63a09c204b1da04',
    '_mc_submit_observe': '7337a087788bb11ef83b9d9df05b4b67cea362fa6fce97826480d805d36766bb',
    'migrated_composer': '3155805b189614c0bb030a57db92fbd47ab343f713bb7aa621627f7673ca15d1',
}


def ui_root(base=BASE):
    return base / ('flow-ui-' + REVISION[:12])


def verified_cli(root):
    cli = root / 'bin/gflow'
    paths = list(root.glob('lib/python*/site-packages/gflow_cli/api/transports'))
    if not cli.is_file() or not os.access(cli, os.X_OK) or len(paths) != 1:
        raise RuntimeError('Flow 页面驱动未安装')
    for name, expected in TRANSPORTS.items():
        if hashlib.sha256((paths[0] / (name + '.py')).read_bytes()).hexdigest() != expected:
            raise RuntimeError('Flow 页面驱动版本不一致')
    return str(cli)


def generation_cli(binary, base=BASE):
    # Preserve explicit test/development executables. Managed hosts never fall back
    # to the PyPI-only driver if the UI adapter is absent or incomplete.
    if Path(binary) == base / 'flow-venv/bin/gflow':
        return verified_cli(ui_root(base))
    return binary


def install(base, uv):
    """Stage an isolated relocatable environment. Never update a running executable."""
    import subprocess
    import tempfile
    import urllib.request

    target = ui_root(base)
    if target.exists():
        return verified_cli(target)
    source = f'https://codeload.github.com/ffroliva/gflow-cli/tar.gz/{REVISION}'
    original = str(base / 'flow-venv/bin/python')
    frozen = subprocess.check_output([uv, 'pip', 'freeze', '--python', original, '--exclude', 'gflow-cli'])
    with tempfile.TemporaryDirectory(dir=base, prefix='.flow-ui-build-') as tmp:
        work = Path(tmp)
        archive = work / 'gflow-cli.tar.gz'
        with urllib.request.urlopen(source, timeout=90) as response:
            data = response.read(32 * 1024 * 1024)
        if hashlib.sha256(data).hexdigest() != ARCHIVE_SHA256:
            raise RuntimeError('Flow 源码校验失败')
        archive.write_bytes(data)
        constraints = work / 'constraints.txt'
        constraints.write_bytes(frozen)
        venv = work / 'venv'
        subprocess.run([uv, 'venv', '--relocatable', '--python', original, venv], check=True)
        python = venv / 'bin/python'
        subprocess.run([uv, 'pip', 'install', '--python', python, '-c', constraints, archive], check=True)
        subprocess.run([uv, 'pip', 'check', '--python', python], check=True)
        verified_cli(venv)
        subprocess.run([python, '-IB', '-c',
                        'from gflow_cli.api.transports.migrated_composer import MigratedComposer'], check=True)
        venv.rename(target)
    return verified_cli(target)


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('--base', type=Path, default=BASE)
    parser.add_argument('--install', metavar='UV')
    args = parser.parse_args()
    print(install(args.base, args.install) if args.install else verified_cli(ui_root(args.base)))
