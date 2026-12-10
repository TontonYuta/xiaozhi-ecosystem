#!/usr/bin/env bash
# Xiaozhi Offline Vietnamese Neural Voice Installer (Piper vi_VN-vais1000-medium ONNX)
set -euo pipefail

VOICE_DIR="${HOME}/xiaozhi-models/voice"
BASE_URL="https://huggingface.co/rhasspy/piper-voices/resolve/main/vi/vi_VN/vais1000/medium"
MODEL="${VOICE_DIR}/vi_VN-vais1000-medium.onnx"
CFG="${MODEL}.json"

mkdir -p "${VOICE_DIR}"

if [ -n "${TERMUX_VERSION:-}" ]; then
  echo "[1/2] Installing native python-onnxruntime & espeak on Termux..."
  apt-get install -y -o Acquire::ForceIPv4=true python-onnxruntime python-numpy espeak
fi

if [ ! -f "${MODEL}" ] || [ "$(stat -c%s "${MODEL}" 2>/dev/null || echo 0)" -lt 50000000 ]; then
  echo "[2/2] Downloading Piper Vietnamese Neural Voice (vi_VN-vais1000-medium.onnx ~63 MB)..."
  curl -4 -L --progress-bar -o "${MODEL}" "${BASE_URL}/vi_VN-vais1000-medium.onnx"
  curl -4 -sSL -o "${CFG}" "${BASE_URL}/vi_VN-vais1000-medium.onnx.json"
fi

echo "Done! Model ready at ${MODEL}"
