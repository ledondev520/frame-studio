#!/usr/bin/env bash
# Frame Studio (飞幕) turnkey local launcher.
# Usage: ./start.sh  (optional env: STUDIO_PORT=18763 STUDIO_DATA=./data STUDIO_KEYS=./data/secrets)
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DATA_DIR="${STUDIO_DATA:-$ROOT_DIR/data}"
KEYS_DIR="${STUDIO_KEYS:-$DATA_DIR/secrets}"
PORT="${STUDIO_PORT:-18763}"
HOST="${STUDIO_HOST:-127.0.0.1}"
ORIGIN="${STUDIO_ORIGIN:-http://${HOST}:${PORT}}"

mkdir -p "$DATA_DIR" "$KEYS_DIR"
chmod 700 "$KEYS_DIR"

python3 - "$KEYS_DIR" <<'PY'
from pathlib import Path
import os, secrets, sys

keys_dir = Path(sys.argv[1])
for name in ('admin-key', 'worker-key'):
    p = keys_dir / name
    if not p.exists():
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            f.write(secrets.token_urlsafe(32) + '\n')
PY

if ! command -v ffmpeg >/dev/null 2>&1; then
  echo "[frame-studio] Note: ffmpeg not found (web UI runs fine; install ffmpeg for previews/stitching)."
fi

echo "[frame-studio] Starting local workbench on ${ORIGIN}/"
echo "[frame-studio] Health check: ${ORIGIN}/api/health"
echo "[frame-studio] Local keys initialized under: ${KEYS_DIR} (0600)"

exec env \
  STUDIO_HOST="$HOST" \
  STUDIO_PORT="$PORT" \
  STUDIO_DATA="$DATA_DIR" \
  STUDIO_KEYS="$KEYS_DIR" \
  STUDIO_ORIGIN="$ORIGIN" \
  STUDIO_PUBLIC_ORIGIN="$ORIGIN" \
  python3 "$ROOT_DIR/server.py"
