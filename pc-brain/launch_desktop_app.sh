#!/usr/bin/env bash
# Xiaozhi Desktop Control Center Launcher (Linux / macOS)
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
URL="http://127.0.0.1:8890/"

# Ensure PC Brain server (:8890) is running
if ! curl -sf --max-time 1 "http://127.0.0.1:8890/health" >/dev/null 2>&1; then
  if command -v systemctl >/dev/null 2>&1 && systemctl --user list-unit-files xiaozhi-pc-brain.service >/dev/null 2>&1; then
    systemctl --user start xiaozhi-pc-brain.service || true
  else
    PY="$SCRIPT_DIR/.venv/bin/python"
    [ -x "$PY" ] || PY="python3"
    nohup "$PY" "$SCRIPT_DIR/server.py" >/tmp/xiaozhi_pc_brain.log 2>&1 &
  fi
  for _ in $(seq 1 15); do
    curl -sf --max-time 1 "http://127.0.0.1:8890/health" >/dev/null 2>&1 && break
    sleep 0.3
  done
fi

# Launch as a standalone native desktop app window (Chrome/Chromium/Brave/Edge --app)
for browser in google-chrome google-chrome-stable chromium chromium-browser brave-browser microsoft-edge; do
  if command -v "$browser" >/dev/null 2>&1; then
    exec "$browser" --app="$URL" --window-size=1180,760 --class=XiaozhiDesktop >/dev/null 2>&1 &
    exit 0
  fi
done

if command -v xdg-open >/dev/null 2>&1; then
  xdg-open "$URL" >/dev/null 2>&1 &
elif command -v open >/dev/null 2>&1; then
  open "$URL"
else
  echo "Mở trình duyệt tại: $URL"
fi
