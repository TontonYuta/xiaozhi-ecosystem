#!/usr/bin/env bash
# Xiaozhi PC Brain Host — 1-Command Installer & Launcher (Linux / macOS)
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"

if ! command -v ollama >/dev/null 2>&1; then
  echo "[1/3] Installing Ollama..."
  curl -fsSL https://ollama.com/install.sh | sh
fi

if ! curl -sSf http://127.0.0.1:11434/api/tags >/dev/null 2>&1; then
  echo "[2/3] Starting Ollama daemon..."
  nohup ollama serve > /tmp/xiaozhi-pc-ollama.log 2>&1 &
  sleep 3
fi

# Auto-pick optimal Q4_K_M model based on PC RAM
RAM_GB=8
if [ -r /proc/meminfo ]; then
  RAM_GB="$(awk '/MemTotal:/ {printf "%d", $2/1024/1024}' /proc/meminfo)"
fi
MODEL="${PC_BRAIN_MODEL:-}"
if [ -z "${MODEL}" ]; then
  if [ "${RAM_GB}" -ge 16 ]; then
    MODEL="qwen2.5:7b"
  elif [ "${RAM_GB}" -ge 8 ]; then
    MODEL="qwen2.5:3b"
  else
    MODEL="qwen2.5:1.5b"
  fi
fi

echo "[3/3] Ensuring quantized model '${MODEL}' (Q4_K_M) is pulled..."
ollama pull "${MODEL}"

echo "Launching Xiaozhi PC Brain Host on http://0.0.0.0:8890 (model=${MODEL})..."
exec env PC_BRAIN_MODEL="${MODEL}" python3 "${DIR}/server.py"
