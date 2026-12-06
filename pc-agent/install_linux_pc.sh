#!/usr/bin/env bash
# Portable 1-command installer for Xiaozhi PC Control Agent on any Linux machine.
# Usage: bash install_linux_pc.sh <PC_AGENT_TOKEN> [OPTIONAL_PC_NAME]
set -euo pipefail

TOKEN="${1:-}"
PC_NAME="${2:-$(hostname)}"
DIR="$(cd "$(dirname "$0")" && pwd)"

if [ -z "$TOKEN" ]; then
  echo "Usage: bash $0 <PC_AGENT_TOKEN> [PC_NAME]"
  exit 1
fi

cat > "$DIR/.env" <<EOF
PC_AGENT_TOKEN=$TOKEN
PC_AGENT_NAME=$PC_NAME
EOF
chmod 600 "$DIR/.env"

mkdir -p "$HOME/.config/systemd/user"
cat > "$HOME/.config/systemd/user/xiaozhi-pc-agent.service" <<EOF
[Unit]
Description=Xiaozhi PC Control Agent ($PC_NAME)
After=network-online.target graphical-session.target

[Service]
Type=simple
WorkingDirectory=$DIR
ExecStart=/usr/bin/python3 $DIR/pc_agent.py
Restart=always
RestartSec=3

[Install]
WantedBy=default.target
EOF

systemctl --user daemon-reload
systemctl --user enable --now xiaozhi-pc-agent.service
echo "Xiaozhi PC Agent ($PC_NAME) started on port 8765 (UDP discovery 8766)."
echo ""
echo "Optional desktop utilities check:"
for tool in xdg-open yt-dlp playerctl brightnessctl notify-send; do
  if command -v "$tool" >/dev/null 2>&1; then
    echo "  [OK] $tool"
  else
    echo "  [MISSING - optional] $tool"
  fi
done
if command -v wpctl >/dev/null 2>&1 || command -v pactl >/dev/null 2>&1 || command -v amixer >/dev/null 2>&1; then
  echo "  [OK] audio control (wpctl/pactl/amixer)"
else
  echo "  [MISSING - optional] wpctl/pactl/amixer"
fi
if command -v wl-copy >/dev/null 2>&1 || command -v xclip >/dev/null 2>&1 || command -v xsel >/dev/null 2>&1; then
  echo "  [OK] clipboard (wl-copy/xclip/xsel)"
else
  echo "  [MISSING - optional] wl-copy/xclip/xsel"
fi
