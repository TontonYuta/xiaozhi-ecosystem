# Xiaozhi Ecosystem — ESP32-S3 Robot + Android Termux Brain + Linux Multi-PC Agent

Hệ sinh thái hoàn chỉnh cho robot AI **Xiaozhi ESP32-S3 (`XH-S3E-AI_V1.0` / `ricky-war-tank`)**, kết hợp điện thoại **Android Termux (`Mi 10S`)** làm "Não Phụ 24/7" (Server nhạc LAN `24 kHz Mono 64 kbps + DSP`, Companion PWA 3 tab, 18 MCP tools) và **Linux PC Agent** giúp điều khiển nhiều máy tính Linux bằng giọng nói.

```mermaid
flowchart LR
    U[Người dùng] -- Giọng nói --> R["Robot ESP32-S3<br/>(XH-S3E N16R8)<br/>16MB Flash / 8MB PSRAM"]
    R <-->|WSS Voice + MCP| X["xiaozhi.me Cloud LLM"]
    X <-->|WSS 18 MCP Tools| B["Android Termux Brain<br/>(termux_bridge.py)"]
    R <-->|"UDP 8889 + HTTP :8888<br/>24kHz Mono 64k MP3"| M["Termux Music Server & PWA<br/>(music_server.py)"]
    U -- Chrome PWA :8888 --> M
    B <-->|"UDP 8766 + HTTP :8765<br/>Bearer Token"| P["Linux PC Agent(s)<br/>(pc_agent.py)"]
    B <-->|HTTPS + Secret| G["Google Drive / Sheets / Docs<br/>(Apps Script)"]
    B <-->|JWT REST| D["DoAn2 Medical Copilot"]
```

## Cấu trúc thư mục

```text
xiaozhi-ecosystem/
├── firmware/                  # Bản vá firmware ESP32-S3 (ESP-IDF v5.5.1)
│   ├── patches/               # Git diff đầy đủ (xiaozhi-fw.patch)
│   ├── modified_files/        # Toàn bộ các file C++ đã tùy biến
│   ├── sdkconfig.overrides    # Cấu hình Wi-Fi RX, lwIP 20 sockets, PSRAM
│   └── README.md              # Hướng dẫn build Docker + nạp Wi-Fi OTA
├── termux-brain/              # Não phụ chạy 24/7 trên Android Termux
│   ├── music_server.py        # Server nhạc LAN 24kHz Mono 64k + DSP + PWA backend + Auto-Opt
│   ├── companion_ui.html      # Mobile PWA 3 tab (Nhạc & Robot, Nhắc & Ghi chú, Hệ thống)
│   ├── termux_bridge.py       # 18 MCP tools kết nối xiaozhi.me
│   ├── start_all.sh           # Watchdog 24/7 + wake-lock + Ongoing Notification
│   ├── install_termux.sh      # Script cài đặt môi trường Termux
│   ├── google_apps_script/    # Code.gs tích hợp Google Drive 5TB / Sheets / Docs
│   ├── test_termux_bridge.py  # Unit tests (5/5 pass)
│   └── .env.example           # Mẫu cấu hình bí mật
├── pc-agent/                  # Điều khiển nhiều máy tính Linux bằng giọng nói
│   ├── pc_agent.py            # HTTP :8765 (Bearer auth) + UDP :8766 auto-discovery
│   ├── install_linux_pc.sh    # Script cài 1 lệnh systemd cho mọi máy Linux
│   ├── test_pc_agent.py       # Unit tests (5/5 pass)
│   └── .env.example
└── docs/
    ├── TECH_STACK.md          # Kiến trúc kỹ thuật, bảng cổng & benchmark đo thực tế
    ├── HARDWARE_GUIDE.md      # Sơ đồ chân XH-S3E-AI_V1.0 & hướng dẫn độ phần cứng
    └── SYSTEM_PROMPT.md       # System Prompt tối ưu cho xiaozhi.me & danh sách 18 tools
```

## Điểm nổi bật & Benchmark thực tế

| Hạng mục | Kết quả đo thực tế |
| --- | --- |
| **Dừng nhạc từ App (`POST /api/stop_all`)** | **`27 – 43 ms`** (async `xTaskCreate` + paced stream) |
| **Tự dò server nhạc trên LAN (`UDP 8889`)** | **`2.7 – 6.2 ms`** (chạy cả Wi-Fi nhà lẫn Hotspot) |
| **Tự quét lại IP Robot khi đổi mạng** | **`0.40 giây`** (song song 48 luồng) |
| **Mở bài hát đã cache / Offline MP3** | **`< 5 ms`** (bộ đệm `1.5 MB` PSRAM chứa > **3 phút**) |
| **Mở bài YouTube mới chưa cache** | **`~6.3 – 6.7 giây`** (`in-process yt_dlp` direct pipe) |
| **Chuẩn âm thanh loa robot** | **`24 kHz Mono 64 kbps`** + `highpass=120Hz, dynaudnorm` (-70% CPU ESP32) |
| **Tài nguyên ESP32-S3 sau tối ưu** | **`126 KB` SRAM trống** (`107 KB` khi đang phát), `20` lwIP sockets, Wi-Fi RX `8/16/6` |
| **Điều khiển giọng nói trên robot** | `self.music.play_song`, **`self.music.control` (`pause`/`resume`/`stop`)**, 14 kênh Radio |
| **Tự động tối ưu ngầm trên Mi 10S** | Tự convert cache cũ sang `24k Mono + DSP` lúc rảnh (`-33%` dung lượng) + xoay vòng log |

## Cài đặt nhanh (Quickstart)

### 1. Android Termux Brain (`termux-brain/`)
```bash
cd ~/xiaozhi-termux-bundle
bash install_termux.sh
cp .env.example .env && chmod 600 .env   # điền token xiaozhi.me & các key tùy chọn
nohup ./start_all.sh >/dev/null 2>&1 &
```
Mở Chrome trên điện thoại vào `http://127.0.0.1:8888` -> **Thêm vào màn hình chính** để dùng như app native.

### 2. Linux PC Agent (`pc-agent/`)
```bash
cd pc-agent
bash install_linux_pc.sh "<PC_AGENT_TOKEN>" "My-Linux-PC"
```
Dùng cùng `PC_AGENT_TOKEN` trong `termux-brain/.env`. Robot tự nhận diện nhiều máy Linux trên mạng qua UDP `8766`.

### 3. Firmware ESP32-S3 (`firmware/`)
Xem chi tiết lệnh build Docker (`espressif/idf:v5.5.1`) và nạp **Wi-Fi OTA** không cần tháo vỏ trong [firmware/README.md](firmware/README.md).

## Chạy toàn bộ Unit Tests
```bash
PYTHONPATH=termux-brain python3 -m unittest termux-brain/test_termux_bridge.py -v
PYTHONPATH=pc-agent python3 -m unittest pc-agent/test_pc_agent.py -v
```

## Tài liệu chi tiết
- [Kiến trúc & Tech Stack](docs/TECH_STACK.md)
- [Hướng dẫn Phần cứng & Độ loa/pin/mic](docs/HARDWARE_GUIDE.md)
- [System Prompt & Danh sách 18 MCP Tools](docs/SYSTEM_PROMPT.md)
- [Hướng dẫn Build & Nạp OTA Firmware](firmware/README.md)
