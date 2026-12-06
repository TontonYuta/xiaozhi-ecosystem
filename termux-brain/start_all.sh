#!/data/data/com.termux/files/usr/bin/bash
# Self-healing 24/7 launcher + watchdog for Xiaozhi Termux Brain (Mi 10S)
set -u

APP_DIR="$HOME/xiaozhi-termux-bundle"
cd "$APP_DIR" || exit 1

termux-wake-lock 2>/dev/null || true
sshd 2>/dev/null || true

# Persistent status notification on Android shade with 1-tap Dashboard button
(
  command -v termux-notification >/dev/null 2>&1 && termux-notification \
    --id xiaozhi-brain \
    --ongoing \
    --priority low \
    --title "Xiaozhi Brain đang chạy" \
    --content "Nhạc 96k + 15 tools MCP • http://127.0.0.1:8888" \
    --button1 "Mở App" \
    --button1-action "termux-open-url http://127.0.0.1:8888" \
    2>/dev/null || true
) &

start_loop() {
  local script="$1"
  local logfile="$2"
  while true; do
    echo "[$(date +%H:%M:%S)] [watchdog] Starting $script..." >> "$logfile"
    python3 "$APP_DIR/$script" >> "$logfile" 2>&1
    echo "[$(date +%H:%M:%S)] [watchdog] $script exited ($?). Restarting in 3s..." >> "$logfile"
    sleep 3
  done
}

# Avoid duplicate watchdogs
if [ -f "$APP_DIR/watchdog.pid" ]; then
  OLD_PID=$(cat "$APP_DIR/watchdog.pid" 2>/dev/null || true)
  if [ -n "$OLD_PID" ] && kill -0 "$OLD_PID" 2>/dev/null; then
    echo "Watchdog already running (PID $OLD_PID)"
    exit 0
  fi
fi
echo $$ > "$APP_DIR/watchdog.pid"

start_loop "music_server.py" "$APP_DIR/music.log" &
P1=$!
start_loop "termux_bridge.py" "$APP_DIR/bridge.log" &
P2=$!

trap 'kill "$P1" "$P2" 2>/dev/null || true; rm -f "$APP_DIR/watchdog.pid"; exit 0' EXIT INT TERM
wait
