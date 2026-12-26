"""Resident editor liveness, independent of the server-side renderer."""
import os
from pathlib import Path


def directory(data):
    return Path(data) / '.flow-pages'


def publish(data, lane, state):
    """Only the holder of this lane's bridge lock publishes. No page content crosses the link."""
    if lane not in (1, 2) or state not in ('ready', 'offline', 'busy'):
        raise ValueError('invalid page state')
    folder = directory(data)
    folder.mkdir(mode=0o700, exist_ok=True)
    dest = folder / str(lane)
    if dest.exists() and dest.read_text() == state:
        os.utime(dest)
    else:
        tmp = folder / f'{lane}.{os.getpid()}.tmp'
        tmp.write_text(state)
        os.replace(tmp, dest)


def status(data, now):
    # Older and non-resident installations never negotiate page reports.
    folder = directory(data)
    if not folder.exists():
        return None
    result = {}
    for lane in (1, 2):
        try:
            with (folder / str(lane)).open() as stream:
                state = stream.read(16)
                age = now - int(os.fstat(stream.fileno()).st_mtime)
            # The stream waits for the final receipt while processing a ticket.
            ttl = 1200 if state == 'busy' else 50
            if state in ('ready', 'busy') and 0 <= age < ttl:
                result[lane] = state
        except OSError:
            continue
    return result
