#!/data/data/com.termux/files/usr/bin/bash
# Self-healing 24/7 launcher + watchdog for Xiaozhi Termux Brain (Mi 10S)
set -u

APP_DIR="$HOME/xiaozhi-termux-bundle"
cd "$APP_DIR" || exit 1

# Respect Eco Mode flag (skip permanent wake-lock if enabled)
if [ ! -f "$APP_DIR/.eco_mode" ]; then
  termux-wake-lock 2>/dev/null || true
else
  termux-wake-unlock 2>/dev/null || true
fi
sshd 2>/dev/null || true

# Clean stale temporary files from interrupted streams
find "$APP_DIR/music_cache" "${TMPDIR:-/tmp}/xiaozhi_oled_cache" -maxdepth 1 -name '*.tmp' -mmin +30 -delete 2>/dev/null || true

# Cap log files at ~1 MB (keep last 2000 lines) so storage never bloats over months
trim_log() {
  local f="$1"
  [ -f "$f" ] || return 0
  local sz
  sz=$(wc -c < "$f" 2>/dev/null || echo 0)
  if [ "$sz" -gt 1048576 ]; then
    tail -n 2000 "$f" > "${f}.tmp" && mv -f "${f}.tmp" "$f"
  fi
}

# Non-blocking weekly yt-dlp update check (keeps YouTube extraction working long-term)
(
  STAMP="$APP_DIR/.ytdlp_last_update"
  NOW=$(date +%s)
  LAST=$(cat "$STAMP" 2>/dev/null || echo 0)
  if [ $((NOW - LAST)) -gt 604800 ]; then
    if pip install -q -U yt-dlp >/dev/null 2>&1; then
      echo "$NOW" > "$STAMP"
    fi
  fi
) &

# Persistent status notification on Android shade with 1-tap Dashboard button
(
  command -v termux-notification >/dev/null 2>&1 && termux-notification \
    --id xiaozhi-brain \
    --ongoing \
    --priority low \
    --title "Xiaozhi Brain đang chạy" \
    --content "Companion App + 19 tools MCP • http://127.0.0.1:8888" \
    --button1 "Mở App" \
    --button1-action "termux-open-url http://127.0.0.1:8888" \
    2>/dev/null || true
) &

start_loop() {
  local script="$1"
  local logfile="$2"
  while true; do
    trim_log "$logfile"
    echo "[$(date +%H:%M:%S)] [watchdog] Starting $script..." >> "$logfile"
    python3 "$APP_DIR/$script" >> "$logfile" 2>&1
    echo "[$(date +%H:%M:%S)] [watchdog] $script exited ($?). Restarting in 3s..." >> "$logfile"
    sleep 3
  done
}

# Periodic 6-hour maintenance (log trimming + stale tmp cleanup)
maintenance_loop() {
  while true; do
    sleep 21600
    trim_log "$APP_DIR/music.log"
    trim_log "$APP_DIR/bridge.log"
    find "$APP_DIR/music_cache" "${TMPDIR:-/tmp}/xiaozhi_oled_cache" -maxdepth 1 -name '*.tmp' -mmin +60 -delete 2>/dev/null || true
  done
}

# Strict single-instance guard: kill any orphan duplicates before starting
if [ -f "$APP_DIR/watchdog.pid" ]; then
  OLD_PID=$(cat "$APP_DIR/watchdog.pid" 2>/dev/null || true)
  if [ -n "$OLD_PID" ] && kill -0 "$OLD_PID" 2>/dev/null; then
    echo "Watchdog already running (PID $OLD_PID)"
    exit 0
  fi
fi
pkill -f "python3.*music_server\.py" 2>/dev/null || true
pkill -f "python3.*termux_bridge\.py" 2>/dev/null || true
sleep 1
echo $$ > "$APP_DIR/watchdog.pid"

start_loop "music_server.py" "$APP_DIR/music.log" &
P1=$!
start_loop "termux_bridge.py" "$APP_DIR/bridge.log" &
P2=$!
maintenance_loop &
P3=$!

trap 'kill "$P1" "$P2" "$P3" 2>/dev/null || true; rm -f "$APP_DIR/watchdog.pid"; exit 0' EXIT INT TERM
wait
