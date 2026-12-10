#!/usr/bin/env bash
# Start Xiaozhi Independent Voice Server (VieNeu Hải Đăng + Gemini/Ollama) on Laptop
# with automatic Public HTTPS/WSS Tunnel so robots work from ANY Wi-Fi / 4G Hotspot!
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY="$DIR/.venv/bin/python"
[ -x "$PY" ] || PY="python3"

# Load optional .env (e.g. XIAOZHI_LLM_API_KEY=AIza... for Gemini 2.5 Flash)
if [ -f "$DIR/.env" ]; then
  set -a
  # shellcheck disable=SC1091
  source "$DIR/.env"
  set +a
fi

echo "[1/2] Starting unified Xiaozhi Voice Server on :8000..."
"$PY" "$DIR/xiaozhi_server.py" > /tmp/xiaozhi_local.log 2>&1 &
SRV_PID=$!
trap 'kill "$SRV_PID" 2>/dev/null || true' EXIT
sleep 2

if command -v cloudflared >/dev/null 2>&1; then
  echo "[2/2] Opening Cloudflare HTTPS/WSS Tunnel to http://127.0.0.1:8000 ..."
  echo "      (Copy the https://*.trycloudflare.com URL below + /xiaozhi/ota/ into your robot!)"
  exec cloudflared tunnel --url http://127.0.0.1:8000
elif command -v tailscale >/dev/null 2>&1; then
  echo "[2/2] Opening Tailscale Funnel on port 8000..."
  exec tailscale funnel 8000
else
  echo "[!] Neither cloudflared nor tailscale found. Server running on LAN :8000."
  wait "$SRV_PID"
fi
