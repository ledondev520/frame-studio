#!/usr/bin/env bash
# One-time, idempotent host setup for the Google Flow renderer. Run as root from the deployed release:
#   /opt/h3-studio/current/deploy/install-flow.sh
# It does not touch the web service. Flow stays off (the site never offers it) until the Google sign-in is done:
#   ssh -X root@<server> 'cd /opt/h3-studio/current && python3 flow_worker.py login'
set -euo pipefail
BASE="${H3_BASE_DIR:-/opt/h3-studio}"
VENV="$BASE/flow-venv"
GFLOW_VERSION="${H3_GFLOW_VERSION:-0.119.0}"   # unofficial CLI that drives the Flow web UI: pinned, upgrade deliberately
UV="$(command -v uv || true)"; [ -n "$UV" ] || UV=/root/.local/bin/uv
[ -x "$UV" ] || { echo "uv not found (https://docs.astral.sh/uv/); it installs gflow-cli without python3-venv" >&2; exit 1; }
for tool in xvfb-run xauth ffmpeg; do command -v "$tool" >/dev/null || { echo "missing: $tool" >&2; exit 1; }; done
[ -x "$VENV/bin/python" ] || python3 -m venv --without-pip "$VENV"
"$UV" pip install --quiet --python "$VENV/bin/python" "gflow-cli==$GFLOW_VERSION"
"$VENV/bin/gflow" --version
# Generation has a separately pinned UI driver. Reinstalling the login CLI
# must not replace the adapter used by an in-flight video or a later shot.
python3 "$(dirname "$(readlink -f "$0")")/../flow_runtime.py" --base "$BASE" --install "$UV"
# The sign-in profile is made with Playwright's bundled Chromium ('internal'), which is what generation then opens.
# Chromium 160 (Playwright 1.66) for gflow 0.119.0; a profile written by a newer Chromium is refused (exit 11), so the Mac must run the same gflow version.
# Playwright >=1.66 bundles a Node runtime that requires libatomic.so.1 on Linux hosts.
if command -v apt-get >/dev/null && ! ldconfig -p 2>/dev/null | grep -q 'libatomic\.so\.1'; then
  apt-get update -qq && apt-get install -y -qq libatomic1
fi
BROWSERS="${PLAYWRIGHT_BROWSERS_PATH:-$BASE/flow-browsers}"
PLAYWRIGHT_BROWSERS_PATH="$BROWSERS" "$VENV/bin/playwright" install chromium
chmod -R a+rX "$BROWSERS"
# API key files are root-only; tighten them if someone left them wider.
for f in /root/.gemini.env /root/.openai.env; do
  if [ -f "$f" ]; then chmod 600 "$f"; chown root:root "$f"; fi
done
install -m 0644 "$(dirname "$(readlink -f "$0")")/h3-flow.service" /etc/systemd/system/h3-flow.service
systemctl daemon-reload
systemctl enable --now h3-flow.service
echo "installed; flow status: $(curl -fsS http://127.0.0.1:${STUDIO_PORT:-18763}/api/health || echo unreachable)"
