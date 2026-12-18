"""Settings-only reader. Run in the worker browser context with an explicit test project.

The settings view has no prompt, attachments or submit step. Block network writes
while changing local controls, including when the visible price happens to be 0.
"""
import asyncio
import contextlib
import json
import os
import re
import sqlite3
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace


def known_project(home, profile, project):
    if not re.fullmatch(r'[A-Za-z0-9_-]{8,128}', project):
        return False
    uri = (Path(home) / 'gflow.db').absolute().as_uri() + '?mode=ro'
    with contextlib.closing(sqlite3.connect(uri, uri=True)) as db:
        return db.execute('SELECT 1 FROM projects WHERE profile_name=? AND flow_project_id=?',
                          (profile, project)).fetchone() is not None


async def reads_only(route):
    if route.request.method in ('GET', 'HEAD', 'OPTIONS'):
        await route.continue_()
    else:
        await route.abort()


async def inspect_settings(project, profile, kind, model, duration, resolution, cap, result):
    from gflow_cli._cli_helpers import _make_provider_dir
    from gflow_cli.api.client import FlowApiClient
    from gflow_cli.api.transports import _mc_direct_command as direct
    from gflow_cli.api.transports._mc_common import COMPOSER, SubmitWatch
    from gflow_cli.api.transports.migrated_composer import MigratedComposer, _refresh_credit_quote
    from gflow_cli.api.video import Aspect, Mode, VideoModel

    if not known_project(os.environ['GFLOW_CLI_HOME'], profile, project):
        return
    result['stage'] = 'browser'
    folder = _make_provider_dir(profile)
    # Only fields used by the settings pane, never a GenerateVideoRequest.
    spec = SimpleNamespace(mode=Mode(kind), model=VideoModel.from_cli(model), count=1,
                           aspect=Aspect.LANDSCAPE, duration=int(duration), resolution=resolution,
                           reference_entities=(), max_credits=int(cap))
    with tempfile.TemporaryDirectory() as tmp:
        async with FlowApiClient(profile_dir=folder, out_dir=Path(tmp)) as client:
            result['stage'] = 'project'
            page = client.page
            from gflow_cli.api.transports._mc_agent_mode import probe_composer
            surface = await probe_composer(page, project)
            if surface not in ('direct_command', 'classic'):
                return
            result['stage'] = 'draft'
            if await direct.active_direct_command(page) or (await page.locator(COMPOSER).first.inner_text(timeout=3000)).strip():
                return
            result['stage'] = 'settings'
            await page.context.route('**/*', reads_only)
            composer = MigratedComposer(profile_dir=folder)
            with SubmitWatch(page) as watch:
                try:
                    first = await composer.apply_video_settings(page, spec)
                    result['stage'] = 'price'
                    price = await _refresh_credit_quote(page, spec.max_credits, first)
                finally:
                    if surface == 'direct_command' and await direct.active_direct_command(page):
                        await direct._clear_direct_command_chip(page)
                if not watch.seen() and type(price) is int and price == first and price >= 0:
                    return price


def main(args):
    result = {'stage': 'project'}
    # Playwright and gflow diagnostics can contain account identifiers and URLs.
    with open(os.devnull, 'w') as sink, contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
        try:
            price = asyncio.run(inspect_settings(*args, result))
            if price is not None:
                result = {'quote': price, 'submitted': False}
        except (Exception, SystemExit) as exc:
            result['error_class'] = type(exc).__name__
    print(json.dumps(result))
    return 0 if 'quote' in result else 1


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
