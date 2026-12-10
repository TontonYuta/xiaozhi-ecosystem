#!/usr/bin/env bash
# Xiaozhi Hybrid Offline LLM Installer for Mi 10S (Termux ARM64) or Linux PC
# Installs llama.cpp + Qwen2.5-1.5B-Instruct (GGUF Q4_K_M ~1.0 GB) on http://127.0.0.1:8080
set -euo pipefail

MODEL_DIR="${HOME}/xiaozhi-models"
LLAMA_DIR="${HOME}/llama.cpp"
MODEL_FILE="${MODEL_DIR}/qwen2.5-1.5b-instruct-q4_k_m.gguf"
MODEL_URL="https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF/resolve/main/qwen2.5-1.5b-instruct-q4_k_m.gguf"

mkdir -p "${MODEL_DIR}"

if [ -n "${TERMUX_VERSION:-}" ]; then
  echo "[1/3] Installing build tools on Termux..."
  pkg install -y git cmake clang curl
fi

if [ ! -x "${LLAMA_DIR}/build/bin/llama-server" ]; then
  echo "[2/3] Building llama.cpp (ARMv8.2 / CPU optimized)..."
  [ -d "${LLAMA_DIR}" ] || git clone --depth 1 https://github.com/ggml-org/llama.cpp.git "${LLAMA_DIR}"
  cmake -S "${LLAMA_DIR}" -B "${LLAMA_DIR}/build" -DCMAKE_BUILD_TYPE=Release -DGGML_NATIVE=ON
  cmake --build "${LLAMA_DIR}/build" --target llama-server -j4
fi

if [ ! -f "${MODEL_FILE}" ]; then
  echo "[3/3] Downloading Qwen2.5-1.5B-Instruct Q4_K_M (~1.0 GB)..."
  curl -L --progress-bar -o "${MODEL_FILE}" "${MODEL_URL}"
fi

echo "Starting llama-server on http://127.0.0.1:8080 (4 threads, ctx 2048)..."
exec "${LLAMA_DIR}/build/bin/llama-server" \
  -m "${MODEL_FILE}" \
  --host 127.0.0.1 \
  --port 8080 \
  -t 4 \
  -c 2048
