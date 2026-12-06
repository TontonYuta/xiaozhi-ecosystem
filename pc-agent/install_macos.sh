#!/usr/bin/env bash
# 1-Command Installer for Xiaozhi PC Agent on macOS (launchd auto-start)
# Usage: ./install_macos.sh "YOUR_PC_AGENT_TOKEN" [optional_pc_name]

set -euo pipefail

TOKEN="${1:-}"
PC_NAME="${2:-$(scutil --get ComputerName 2>/dev/null || hostname -s)}"
PORT="${PC_AGENT_PORT:-8765}"

if [ -z "$TOKEN" ]; then
  echo "Usage: $0 <PC_AGENT_TOKEN> [PC_NAME]"
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PYTHON_BIN="$(command -v python3)"
if [ -z "$PYTHON_BIN" ]; then
  echo "ERROR: python3 chưa được cài đặt (chạy: xcode-select --install hoặc brew install python)."
  exit 1
fi

cat > "$SCRIPT_DIR/.env" <<EOF
PC_AGENT_TOKEN=$TOKEN
PC_AGENT_NAME=$PC_NAME
PC_AGENT_PORT=$PORT
EOF
chmod 600 "$SCRIPT_DIR/.env"

PLIST_DIR="$HOME/Library/LaunchAgents"
PLIST_PATH="$PLIST_DIR/com.xiaozhi.pc-agent.plist"
mkdir -p "$PLIST_DIR"

cat > "$PLIST_PATH" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.xiaozhi.pc-agent</string>
  <key>ProgramArguments</key>
  <array>
    <string>$PYTHON_BIN</string>
    <string>$SCRIPT_DIR/pc_agent.py</string>
  </array>
  <key>WorkingDirectory</key><string>$SCRIPT_DIR</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>$SCRIPT_DIR/pc_agent.log</string>
  <key>StandardErrorPath</key><string>$SCRIPT_DIR/pc_agent.log</string>
</dict>
</plist>
EOF

launchctl unload "$PLIST_PATH" 2>/dev/null || true
launchctl load "$PLIST_PATH"
echo "OK! Xiaozhi PC Agent ($PC_NAME) đã cài đặt và đang chạy nền trên cổng $PORT (UDP 8766)."
