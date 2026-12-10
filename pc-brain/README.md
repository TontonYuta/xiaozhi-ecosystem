# Xiaozhi PC Brain Host (Windows / macOS / Linux)

Biến **bất kỳ máy tính nào** (Windows, macOS, Linux) thành **bộ não AI Offline lượng tử hóa (`Q4_K_M`)** cho hệ sinh thái 3 Robot Xiaozhi + Mi 10S.

## Kiến trúc tách lớp rõ ràng
- `config.py`: cấu hình `.env`, cổng `:8890`, UDP discovery `:8891`.
- `llm_engine.py`: nhận diện phần cứng đa nền tảng (Windows/macOS/Linux), tự chọn model `Q4_K_M` theo RAM (`>=16GB → qwen2.5:7b`, `8-15GB → qwen2.5:3b`, `<8GB → qwen2.5:1.5b`), gọi **Ollama (`:11434`)** hoặc **`llama.cpp` (`:8080`)**.
- `tts_engine.py`: tổng hợp giọng nói offline (`piper` / `espeak-ng` / macOS `say`).
- `server.py`: HTTP API chuẩn **OpenAI-compatible** (`/v1/chat/completions`, `/v1/models`, `/api/pc_brain/status`, `/api/pc_brain/ask`, `/health`) + UDP Auto-Discovery.

## Chạy nhanh trên bất kỳ máy tính nào (1 lệnh)

### Windows 10 / 11 (PowerShell)
```powershell
powershell -ExecutionPolicy Bypass -File .\install_pc_brain.ps1
```

### Linux / macOS (Terminal)
```bash
bash ./install_pc_brain.sh
```

## Kết nối với Mi 10S & 3 Robot
- Khi máy tính chạy cùng Wi-Fi với Mi 10S, `offline_brain.py` tự động dò **PC Brain (`:8890`)** (hoặc dán `http://<IP_PC>:8890` vào **Tab Cài đặt → Chế độ Hybrid & AI Offline** trên Companion App).
- Khi tắt PC hoặc mang robot ra ngoài, Mi 10S tự động chuyển về **`qwen2.5:1.5b` (`Q4_K_M`)** chạy sẵn trên Mi 10S.
