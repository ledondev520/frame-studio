"""No network or credentials. Covers the managed editor, quote isolation and no replays."""
import asyncio
import contextlib
import hashlib
import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import flow_cli
import flow_quote
import flow_runtime
import flow_worker as worker


class FlowUI(unittest.TestCase):
    def test_managed_runtime_survives_base_reinstall_and_fails_closed(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            login = base / 'flow-venv/bin/gflow'
            login.parent.mkdir(parents=True)
            login.write_text('unmodified upstream')
            root = flow_runtime.ui_root(base)
            cli = root / 'bin/gflow'
            cli.parent.mkdir(parents=True)
            cli.touch(mode=0o700)
            pkg = root / 'lib/python3.12/site-packages/gflow_cli/api/transports'
            pkg.mkdir(parents=True)
            modules = dict.fromkeys(flow_runtime.TRANSPORTS, hashlib.sha256(b'pinned').hexdigest())
            for name in modules:
                (pkg / (name + '.py')).write_bytes(b'pinned')
            with patch.object(flow_runtime, 'TRANSPORTS', modules):
                self.assertEqual(flow_runtime.generation_cli(login, base), str(cli))
                login.write_text('fresh install, same version')
                self.assertEqual(flow_runtime.generation_cli(login, base), str(cli))
                (pkg / '_mc_editor_gate.py').write_bytes(b'stale')
                with self.assertRaises(RuntimeError):
                    flow_runtime.generation_cli(login, base)
                cli.unlink()
                with self.assertRaises(RuntimeError):
                    flow_runtime.generation_cli(login, base)
            self.assertEqual(flow_runtime.generation_cli('custom', base), 'custom')

    def test_contained_opt_in_and_modes(self):
        for kind, kw in [('t2v', {}), ('i2v', {'frame': 'a'}), ('r2v', {'refs': ['a', 'b']})]:
            args = worker.clip_args(3, '16:9', Path('out.mp4'), 9, **kw) + ['--', '--max-credits=0']
            env = {}
            with patch.object(flow_runtime, 'generation_cli', return_value='verified'):
                cmd = flow_cli._command('stock', args, env)
            self.assertEqual(cmd[:3], ['verified', 'video', kind])
            self.assertEqual(cmd[cmd.index('--max-credits') + 1], '9')
            self.assertEqual(env['GFLOW_CLI_AGENT_CENTRIC_COMPOSER'], '1')
        for refs in ([], ['ref.png']):
            args = worker.image_args('16:9', Path('out.png'), refs)
            self.assertEqual(args[args.index('--provider') + 1], 'flow')
        for args in (['auth', 'status'], ['credits', 'user'], ['data', 'download']):
            env = {}
            self.assertEqual(flow_cli._command('stock', args, env), ['stock', *args])
            self.assertEqual(env, {})

    def test_video_without_one_positive_cap_never_launches(self):
        for flags in ([], ['--max-credits', '0'], ['--max-credits', '-1'], ['--max-credits', '9', '--max-credits=10']):
            with patch.object(worker, 'BIN', 'stub'), patch('flow_cli.subprocess.Popen') as start:
                with self.assertRaises(flow_cli.ClipError):
                    worker.run(['video', 'i2v', *flags, '--', 'hello'])
                start.assert_not_called()

    def test_estimate_never_opens_browser_or_creates_media(self):
        with patch.object(worker, 'run') as run, patch.object(worker, 'MODEL', 'omni-1.2-flash'), \
                patch.object(worker, 'RESOLUTION', '720p'), contextlib.redirect_stdout(io.StringIO()) as out:
            for kind in ('t2v', 'i2v', 'r2v'):
                worker.quote(3, kind)
            self.assertEqual(out.getvalue().count('本地估算 9 积分'), 3)
            run.assert_not_called()

    def test_price_reader_never_executes_gflow_generate(self):
        for value in (9, 0):
            with patch.object(worker, 'run', return_value=(0, json.dumps({'quote': value, 'submitted': False}), '')) as run, \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                worker.quote(3, 'i2v', 'scratch-id')
            self.assertIn(f'页面报价 {value} 积分', out.getvalue())
            args = run.call_args.args[0]
            with patch('shutil.which', return_value='/test/bin/gflow'):
                cmd = flow_cli._command('stub', args, {})
            self.assertEqual(cmd[:2], ['/test/bin/python', '-IB'])
            self.assertEqual(Path(cmd[2]).name, 'flow_quote.py')
            self.assertNotIn('video', cmd)
        for payload in ({'quote': 5}, {'quote': False, 'submitted': False}, {'quote': 0, 'submitted': True}):
            with patch.object(worker, 'run', return_value=(0, json.dumps(payload), 'private')) as run:
                with self.assertRaises(SystemExit) as stopped:
                    worker.quote(3, 't2v', 'scratch-id')
                self.assertNotIn('private', str(stopped.exception))
                run.assert_called_once()

    def test_read_only_existing_project(self):
        with tempfile.TemporaryDirectory() as home:
            with contextlib.closing(sqlite3.connect(Path(home) / 'gflow.db')) as db:
                db.execute('CREATE TABLE projects(profile_name TEXT,flow_project_id TEXT)')
                db.execute("INSERT INTO projects VALUES('owner', 'scratch-id')")
                db.commit()
            self.assertTrue(flow_quote.known_project(home, 'owner', 'scratch-id'))
            self.assertFalse(flow_quote.known_project(home, 'other', 'scratch-id'))
            self.assertFalse(flow_quote.known_project(home, 'owner', '../scratch-id'))
        for method in ('POST', 'PUT', 'DELETE', 'PATCH', 'GET'):
            route = SimpleNamespace(request=SimpleNamespace(method=method), abort=AsyncMock(), continue_=AsyncMock())
            asyncio.run(flow_quote.reads_only(route))
            self.assertEqual(route.abort.await_count, int(method != 'GET'))
            self.assertEqual(route.continue_.await_count, int(method == 'GET'))

    def test_unknown_price_ui_drift_and_uncertain_charge_never_replay(self):
        for code, charged, advice in [(23, 'no', 'retry'), (45, 'no', 'retry'), (45, 'maybe', 'retry'), (9, 'maybe', 'retry')]:
            error = dict(charged=charged, next_action=advice, detail='sensitive' if code == 23 else '')
            with patch.object(worker, 'run', return_value=(code, json.dumps({'error': error}), '')) as run:
                expected = flow_cli.ClipDeliveryError if charged != 'no' else flow_cli.ClipError
                with self.assertRaises(expected) as stopped:
                    worker.render({}, ['video', 'i2v'], Path('test.mp4'), 'video')
                self.assertNotIn('sensitive', str(stopped.exception))
                run.assert_called_once()


if __name__ == '__main__':
    unittest.main()
