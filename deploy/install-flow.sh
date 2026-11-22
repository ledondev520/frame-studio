#!/usr/bin/env bash
# One-time, idempotent host setup for the Google Flow renderer. Run as root from the deployed release:
#   /opt/h3-studio/current/deploy/install-flow.sh
# It does not touch the web service. Flow stays off (the site never offers it) until the Google sign-in is done:
#   ssh -X root@<server> 'cd /opt/h3-studio/current && python3 flow_worker.py login'
set -euo pipefail
BASE="${H3_BASE_DIR:-/opt/h3-studio}"
VENV="$BASE/flow-venv"
GFLOW_VERSION="${H3_GFLOW_VERSION:-0.105.0}"   # unofficial CLI that drives the Flow web UI: pinned, upgrade deliberately
UV="$(command -v uv || true)"; [ -n "$UV" ] || UV=/root/.local/bin/uv
[ -x "$UV" ] || { echo "uv not found (https://docs.astral.sh/uv/); it installs gflow-cli without python3-venv" >&2; exit 1; }
for tool in xvfb-run xauth google-chrome-stable ffmpeg; do command -v "$tool" >/dev/null || { echo "missing: $tool" >&2; exit 1; }; done
[ -x "$VENV/bin/python" ] || python3 -m venv --without-pip "$VENV"
"$UV" pip install --quiet --python "$VENV/bin/python" "gflow-cli==$GFLOW_VERSION"
"$VENV/bin/gflow" --version
install -m 0644 "$(dirname "$(readlink -f "$0")")/h3-flow.service" /etc/systemd/system/h3-flow.service
systemctl daemon-reload
systemctl enable --now h3-flow.service
echo "installed; flow status: $(curl -fsS http://127.0.0.1:${STUDIO_PORT:-18763}/api/health || echo unreachable)"
