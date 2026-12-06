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
