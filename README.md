# Xiaozhi 3-Robot AI Ecosystem

Hệ sinh thái **3 Robot ESP32-S3 + Bộ não Mi 10S (Termux) + PC Agent + PC Brain Offline**, điều khiển hoàn toàn bằng **giọng nói tiếng Việt (26 MCP tools)** và **Companion App 5 tab tối ưu 60fps**.

## 1. Cấu trúc nhánh (Firmware tách biệt an toàn theo phần cứng)

| Nhánh | Thiết bị | Màn hình & Audio | Build dir |
|---|---|---|---|
| **`domee-nv3023`** | **Domee Wide** | NV3023 `284×240` Direct-DMA `esp_new_jpeg` (38.7 FPS), ES7210 dual-mic + ES8311 | `build_domee/` |
| **`round-lcd-moji`** | **Robot Màn Tròn** | Round LCD `240×240`, ES8311 Codec | `build_moji/` |
| **`main`** | **Robot OLED Tank** | OLED `128×64` đơn sắc, AFE `VAD_MODE_2` + `400ms` + `AGC` + `Server AEC` | `build/` |

> Toàn bộ `termux-brain/`, `pc-agent/`, `pc-brain/` được đồng bộ giống nhau trên cả 3 nhánh; chỉ thư mục `firmware/` tách riêng theo từng bo mạch.

## 2. Kiến trúc Module (`termux-brain/`, `pc-agent/`, `pc-brain/`)

### `termux-brain/` — Bộ não di động trên Xiaomi Mi 10S (`:8888`)
- **Nhạc, Video & Bản đồ**: `music_server.py`, `oled_local_worker.py`, `oled_proxy.py`, `map_navigator.py` (Google Maps GPS thật + OSRM chỉ đường tiếng Việt).
- **4 MCP Endpoints độc lập (26 tools)**: `termux_bridge.py`, `mcp_config.py` (tách biệt Y tế nội bộ DoAn2 & Web Y khoa, công tắc bật/tắt gọn gàng cho người dùng).
- **Điều khiển Điện thoại Mi 10S**: `phone_device.py` (tự quét package + launcher Activity động trên HyperOS, đèn pin, cuộc gọi, danh bạ, SMS, clipboard, âm lượng, độ sáng).
- **Multi-PC không cần cài đặt**: `pc_portable.ps1` (Windows PowerShell không cần Python) & `pc_portable.py` (macOS/Linux) tự đăng ký Heartbeat về Mi 10S.
- **Smart TV / Mod TV & Hồng ngoại IR Blaster (30 hãng)**:
  - `smart_tv.py` + `tv_drivers/` (`samsung_ws.py`, `lg_webos.py`, `flipper_ir.py`): DIAL YouTube Cast theo giọng nói, **SmartTube** (Android TV Mod), **TizenTube** + Wake-on-LAN (Samsung Tizen), **LG webOS** (đặt chính xác 0–100% âm lượng + Toast TV), nạp file **`.ir` Flipper-IRDB**.
  - `ir_remote.py`: 10 hãng TV + 12 hãng Điều hòa (có đảo gió/tốc độ quạt) + 8 hãng Quạt điện qua mắt IR phần cứng của Mi 10S.
- **Nhà thông minh IoT & Kịch bản cả phòng**:
  - `iot_hub.py`: Home Assistant REST + Tasmota / Shelly / ESPHome / Webhook LAN (Đèn, Ổ cắm, Rèm, Cảm biến).
  - `smart_scenes.py`: 4 kịch bản (*Xem phim / Đi ngủ / Làm việc / Về nhà*), hẹn giờ tắt TV/Điều hòa/Quạt, cài SmartTube & tăng tốc Android TV qua ADB.
- **Mắt AI Camera**: `vision_eye.py` (`termux-camera-photo` + Gemini/OpenAI Vision — chế độ Mô tả, Đọc thuốc, Dịch chữ, Hóa đơn).
- **Chế độ Hybrid Online / Offline**: `offline_brain.py` + `install_offline_llm.sh` (tự chuyển Offline khi mất mạng: lệnh cục bộ 0ms + **Ollama `qwen2.5:1.5b` `Q4_K_M`** ~15 tok/s trên Snapdragon 870 + Offline TTS).
- **Companion App 5 Tab (`companion_ui.html`)**: `Nhạc` | `Màn hình` | `Thiết bị` (`Điện thoại` • `Máy tính` • `TV • ĐH` • `Nhà IoT`) | `Trợ lý` | `Cài đặt`.

### `pc-agent/` — Điều khiển PC đa nền tảng (Windows / macOS / Linux)
- `pc_agent.py` + `backends/{linux,macos,windows}.py` + `yt_oled_stream.py`: âm lượng, media, độ sáng, mở/đóng app, clipboard, YouTube, Focus Mode, khóa/ngủ máy, tự đăng ký Heartbeat lên Mi 10S.

### `pc-brain/` — Bộ não AI Offline trên bất kỳ PC nào (Windows / macOS / Linux)
- `config.py`, `llm_engine.py`, `tts_engine.py`, `server.py` (OpenAI-compatible `:8890` + UDP Discovery `:8891`).
- 1 lệnh chạy trên mọi máy: `install_pc_brain.ps1` (Windows 10/11) hoặc `install_pc_brain.sh` (Linux/macOS) — tự chọn model lượng tử hóa `Q4_K_M` theo RAM (`7B / 3B / 1.5B`).

## 3. Kiểm thử tự động
```bash
pytest -q termux-brain/ pc-brain/ pc-agent/
```
Tổng cộng **133 unit tests** (`111` `termux-brain` + `4` `pc-brain` + `18` `pc-agent`).
