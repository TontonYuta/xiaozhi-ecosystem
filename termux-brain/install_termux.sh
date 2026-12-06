#!/data/data/com.termux/files/usr/bin/bash
set -euo pipefail

echo "=== 1. Cài đặt Python, FFmpeg, Node.js, Termux-API, websockets & yt-dlp ==="
pkg update -y
pkg install -y python ffmpeg nodejs termux-api
pip install --upgrade websockets yt-dlp

if [ ! -f .env ]; then
  cp .env.example .env
  chmod 600 .env
  echo ">>> Đã tạo file .env — hãy mở bằng 'nano .env' để điền MCP_ENDPOINT & mật khẩu DoAn2!"
  exit 0
fi

echo "=== 2. Giữ CPU không ngủ khi khóa màn hình ==="
termux-wake-lock || true

echo "=== 3. Khởi chạy Server nhạc (cổng 8888) + Termux Brain Bridge ==="
python3 music_server.py &
MUSIC_PID=$!
trap 'kill "$MUSIC_PID" 2>/dev/null || true' EXIT INT TERM

python3 termux_bridge.py
