#!/data/data/com.termux/files/usr/bin/bash
# 1-Command Universal Android Termux Installer for Xiaozhi Brain
# Works on any Android phone (Xiaomi, Samsung, Oppo, Pixel, etc.) with Termux + Termux:API.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
MODEL="$(getprop ro.product.model 2>/dev/null || echo 'Android Phone')"
echo "=== Cài đặt Xiaozhi Termux Brain cho thiết bị: $MODEL ==="

pkg update -y
pkg install -y python ffmpeg mpv termux-api nodejs-lts
pip install --upgrade pip websockets yt-dlp

if [ ! -f "$SCRIPT_DIR/.env" ]; then
  if [ -f "$SCRIPT_DIR/.env.example" ]; then
    cp "$SCRIPT_DIR/.env.example" "$SCRIPT_DIR/.env"
  else
    cat > "$SCRIPT_DIR/.env" <<EOF
MCP_ENDPOINT=wss://api.xiaozhi.me/mcp/?token=YOUR_XIAOZHI_MCP_TOKEN
DEVICE_NAME=$MODEL
PC_AGENT_TOKEN=YOUR_SHARED_PC_AGENT_TOKEN
EOF
  fi
  chmod 600 "$SCRIPT_DIR/.env"
  echo "-> Đã tạo $SCRIPT_DIR/.env — hãy điền MCP_ENDPOINT trước khi chạy start_all.sh."
fi

chmod +x "$SCRIPT_DIR/start_all.sh" 2>/dev/null || true

# Termux:Widget 1-tap home screen launcher
mkdir -p "$HOME/.shortcuts"
cat > "$HOME/.shortcuts/Xiaozhi-Brain.sh" <<EOF
#!/data/data/com.termux/files/usr/bin/bash
bash "$SCRIPT_DIR/start_all.sh"
EOF
chmod +x "$HOME/.shortcuts/Xiaozhi-Brain.sh"

echo "=== Hoàn tất! Chạy: bash $SCRIPT_DIR/start_all.sh ==="
echo "Mẹo Android: Bật 'Không hạn chế pin' + 'Tự khởi chạy' cho Termux & Termux:API."
