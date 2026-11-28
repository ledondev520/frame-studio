#!/usr/bin/env python3
"""Online WAL-safe SQLite backup for Yingshi H3 Studio.

Creates a verified compressed snapshot in `<STUDIO_DATA>/backups/` (keeping the newest
N local snapshots) and optionally uploads the gzipped database snapshot (never secrets)
to the configured private GCS bucket under `backups/studio-YYYYMMDD.sqlite.gz`.
"""
import datetime
import gzip
import os
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DATA = Path(os.environ.get('STUDIO_DATA', '/var/lib/h3-studio'))
KEYS = Path(os.environ.get('STUDIO_KEYS', '/etc/h3-studio'))
BACKUP_DIR = Path(os.environ.get('H3_BACKUP_DIR', str(DATA / 'backups')))
KEEP = max(1, int(os.environ.get('H3_BACKUP_KEEP', '14')))
UPLOAD_GCS = os.environ.get('H3_BACKUP_GCS', '1').strip().lower() not in ('0', 'false', 'no')


def run_backup(data_dir=DATA, keys_dir=KEYS, backup_dir=BACKUP_DIR, keep=KEEP, upload_gcs=UPLOAD_GCS):
    db_path = Path(data_dir) / 'studio.sqlite'
    if not db_path.is_file():
        raise FileNotFoundError(f'Database not found: {db_path}')

    dest = Path(backup_dir)
    dest.mkdir(parents=True, mode=0o700, exist_ok=True)
    os.chmod(dest, 0o700)

    now_utc = datetime.datetime.now(datetime.timezone.utc)
    stamp = now_utc.strftime('%Y%m%d-%H%M%S')
    day = now_utc.strftime('%Y%m%d')
    out_gz = dest / f'studio-{stamp}.sqlite.gz'

    with tempfile.TemporaryDirectory(dir=dest, prefix='.bak-') as tmpdir:
        raw_copy = Path(tmpdir) / 'studio.sqlite'
        src = sqlite3.connect(f'file:{db_path}?mode=ro', uri=True, timeout=30)
        dst = sqlite3.connect(raw_copy)
        try:
            src.backup(dst)
        finally:
            src.close()
        chk = dst.execute('PRAGMA quick_check').fetchone()
        dst.close()
        if not chk or chk[0] != 'ok':
            raise RuntimeError(f'SQLite backup quick_check failed: {chk}')

        tmp_gz = Path(tmpdir) / 'studio.sqlite.gz'
        with raw_copy.open('rb') as fin, gzip.open(tmp_gz, 'wb', compresslevel=6) as fout:
            shutil.copyfileobj(fin, fout, 262144)
        os.chmod(tmp_gz, 0o600)
        os.replace(tmp_gz, out_gz)

    watch_key = Path(data_dir) / 'watch.key'
    if watch_key.is_file():
        wk_dst = dest / 'watch.key.bak'
        shutil.copyfile(watch_key, wk_dst)
        os.chmod(wk_dst, 0o600)

    snaps = sorted(dest.glob('studio-*.sqlite.gz'), key=lambda p: p.name, reverse=True)
    for old in snaps[keep:]:
        old.unlink(missing_ok=True)

    gcs_uri = ''
    if upload_gcs:
        try:
            import gcs_store
            if gcs_store.enabled(keys_dir):
                gcs_uri = gcs_store.upload_file(
                    out_gz,
                    f'backups/studio-{day}.sqlite.gz',
                    content_type='application/gzip',
                    keys=keys_dir,
                )
        except Exception as e:
            print(f'[h3-backup] WARN: GCS upload skipped ({type(e).__name__}: {e})', file=sys.stderr, flush=True)

    size_kb = out_gz.stat().st_size / 1024
    print(f'[h3-backup] OK snapshot={out_gz.name} size_kb={size_kb:.1f} kept={min(len(snaps), keep)} gcs={gcs_uri or "off"}', flush=True)
    return out_gz, gcs_uri


if __name__ == '__main__':
    run_backup()
