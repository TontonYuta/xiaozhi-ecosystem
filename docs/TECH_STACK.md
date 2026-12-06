# Tech Stack & Kiến trúc Hệ thống

## 1. Thành phần công nghệ & Lý do lựa chọn

| Lớp | Công nghệ | Lý do lựa chọn |
| --- | --- | --- |
| **Firmware Robot** | C++ / ESP-IDF `v5.5.1` (Docker `espressif/idf:v5.5.1`) | Tối ưu trực tiếp FreeRTOS, lwIP (`20` sockets), Wi-Fi RX buffers (`8/16/6`), Octal PSRAM `80 MHz`, nạp OTA không cần tháo vỏ. |
| **Server Nhạc & PWA** | Python 3 `ThreadingHTTPServer`, `yt-dlp` (in-process), `ffmpeg` (`libmp3lame`) | Không cần cài Node/React nặng trên Android Termux; `in-process yt_dlp` (`android`/`ios` client) bỏ overhead chạy `node`; `ffmpeg` xuất `24 kHz Mono 64 kbps + DSP` khớp DAC loa robot. |
| **Companion App UI** | Mobile-First PWA (`companion_ui.html`, `manifest.json`, `icon.svg`) | Cài ra màn hình chính Chrome toàn màn hình như app native, cập nhật tức thì qua SSH không cần build/sideload APK. |
| **MCP Bridge (Não phụ)** | Python 3 `asyncio` + `websockets` (JSON-RPC 2.0 MCP) | Giữ đúng 1 kết nối WebSocket bền vững tới `xiaozhi.me`, quảng bá `18` tools mà không gây đụng độ giữa nhiều thiết bị. |
| **Google Drive / Docs / Sheets** | Google Apps Script Web App (`Code.gs`) | Truy cập trực tiếp kho Drive `5 TB` của người dùng không cần OAuth refresh token phức tạp trên Termux, bảo vệ bằng `SECRET_KEY`. |
| **Linux PC Agent** | Python 3 stdlib + `systemd --user` + `wpctl` / `playerctl` / `wl-copy` / `xdg-open` / `loginctl` | 0 thư viện Python bên thứ 3, tự chạy nền khi khởi động máy, xác thực Bearer token + allowlist an toàn, hỗ trợ đa máy qua UDP `8766`. |

## 2. Bản đồ cổng mạng (Port Map)

| Thiết bị | Cổng | Giao thức | Mục đích |
| --- | --- | --- | --- |
| **Robot ESP32-S3** | `80` | HTTP | Dashboard `/`, API `/api/status`, `/api/control`, Wi-Fi `/wifi`, Wi-Fi OTA `/ota`, `/ota_upload` |
| **Mi 10S (Termux)** | `8888` | HTTP | Companion App PWA `/`, Music API `/stream_pcm`, `/stream/<id>.mp3`, Proxy `/api/*` |
| **Mi 10S (Termux)** | `8889` | UDP | Phản hồi `XIAOZHI_MUSIC_DISCOVER` -> `XIAOZHI_MUSIC_SERVER:8888` (~3 ms) |
| **Mi 10S (Termux)** | `8022` | SSH | Quản trị & triển khai từ xa không cần cáp USB |
| **Linux PC(s)** | `8765` | HTTP | `/health`, `/api/pc_control` (Bearer token) |
| **Linux PC(s)** | `8766` | UDP | Phản hồi `XIAOZHI_PC_DISCOVER` -> `XIAOZHI_PC_AGENT:8765:<hostname>` |

## 3. Luồng dữ liệu chính (Data Flow)

### A. Phát nhạc qua LAN (Zero-Stutter)
1. Người dùng gọi bài bằng giọng nói hoặc bấm trên Companion App.
2. Robot gửi UDP broadcast `8889` (`~3 ms`) -> nhận IP `Mi 10S` (dự phòng Gateway HTTP `/health`, cuối cùng mới fallback cloud).
3. Robot gọi `GET /stream_pcm?song=...` -> `Mi 10S` trả về `/stream/<video_id>.mp3`.
4. Nếu đã cache: `Mi 10S` burst `128 KB` đầu (vào nhạc `< 0.5s`), sau đó hãm nhịp `~100 KB/s` giữ Core 0 ESP32 rảnh 95% cho nút Dừng/Âm lượng (`27–43 ms`).
5. Nếu bài mới: `Mi 10S` lấy direct audio URL (`in-process yt_dlp`), chạy `ffmpeg` (`24 kHz Mono 64 kbps` + `highpass=120, dynaudnorm`), vừa đẩy thẳng xuống loa robot vừa lưu song song ra `music_cache/<video_id>.mp3`.

### B. Điều khiển nhiều máy tính Linux
1. Robot -> `xiaozhi.me` -> `Mi 10S` (`termux_bridge.py`: `pc_control`).
2. `Mi 10S` gửi UDP broadcast `8766` trên các dải `wlan0`/`wlan1` -> nhận danh sách máy Linux đang online (`hostname + IP:8765`).
3. `Mi 10S` gửi `POST /api/pc_control` kèm `Authorization: Bearer <PC_AGENT_TOKEN>` -> máy tính thực thi hành động trong allowlist và trả kết quả tiếng Việt cho robot đọc lại.
