# Xiaozhi Ecosystem — Hệ Sinh Thái Trợ Lý Giọng Nói AI Lai Biên – Cục Bộ & Điều Phối Đa Thiết Bị

<p align="center">
  <img src="https://img.shields.io/badge/Edge%20Hardware-ESP32--S3%20%7C%20ESP--IDF%20v5.5-0F766E?style=flat-square" alt="ESP32-S3">
  <img src="https://img.shields.io/badge/Gateway-Android%20Termux%20Python-1E3A5F?style=flat-square" alt="Termux Gateway">
  <img src="https://img.shields.io/badge/Local%20AI-Ollama%20%7C%20llama.cpp%20%7C%20ONNX%20TTS-334155?style=flat-square" alt="Local AI">
  <img src="https://img.shields.io/badge/Tests-134%20Passed%20(pytest)-15803D?style=flat-square" alt="Tests">
</p>

**Xiaozhi Ecosystem** là hệ sinh thái trợ lý giọng nói tiếng Việt và điều phối thiết bị thông minh theo kiến trúc **Hybrid Edge-to-Local AI**. Hệ thống kết nối các thiết bị vi điều khiển **ESP32-S3** (tài nguyên SRAM giới hạn) với điện thoại Android đóng vai trò cổng điều phối trung tâm (**Termux Gateway**), máy chủ AI cục bộ trên máy tính (**PC Brain**), và ứng dụng điều khiển đa nền tảng.

---

## Mục lục

1. [Bài toán và mục tiêu thiết kế](#1-bài-toán-và-mục-tiêu-thiết-kế)
2. [Kiến trúc tổng thể](#2-kiến-trúc-tổng-thể)
3. [Các phân hệ trong hệ sinh thái](#3-các-phân-hệ-trong-hệ-sinh-thái)
4. [Điểm nhấn kỹ thuật](#4-điểm-nhấn-kỹ-thuật)
5. [Cấu trúc thư mục](#5-cấu-trúc-thư-mục)
6. [Cài đặt và chạy thử](#6-cài-đặt-và-chạy-thử)
7. [Kiểm thử tự động & Tài liệu](#7-kiểm-thử-tự-động--tài-liệu)

---

## 1. Bài toán và mục tiêu thiết kế

Các thiết bị nhúng chạy vi điều khiển như ESP32-S3 có ưu điểm chi phí thấp, tiêu thụ điện ít và tương tác trực tiếp qua micro/loa/màn hình, nhưng bị giới hạn chặt về bộ nhớ (SRAM nội thường chỉ còn **24–80 KB** trống khi vừa phát âm thanh vừa render đồ họa). Do đó, thiết bị không thể tự chạy mô hình ngôn ngữ lớn (LLM) hay xử lý truyền thông đa phương tiện nặng.

Dự án giải quyết bài toán này với 3 nguyên tắc:
- **Nhẹ tối đa ở phần cứng biên:** ESP32-S3 chỉ đảm nhận đánh thức giọng nói lượng tử hóa (`WakeNet9`/`MultiNet7`), giải mã âm thanh, tính phổ FFT và hiển thị LVGL.
- **Tập trung điều phối ở Gateway:** Điện thoại Android (`Termux`) gánh toàn bộ việc tìm kiếm, chuyển mã âm thanh, lưu bộ nhớ đệm, tự động phát tiếp và đồng bộ trạng thái.
- **Chạy AI cục bộ trên PC:** Máy tính trong mạng LAN đảm nhận suy luận LLM cục bộ (`Ollama` / `llama.cpp`) và tổng hợp giọng nói tiếng Việt (`Piper ONNX` / `VieNeu`), đồng thời hoạt động như một thiết bị loa/hiển thị điều khiển được từ điện thoại.

---

## 2. Kiến trúc tổng thể

```mermaid
flowchart LR
    subgraph Edge ["Phần cứng biên (ESP32-S3)"]
        R1["Domee Wide (284x240 LCD)\nWake word: Hi Lily"]
        R2["Moji Round (240x240 LCD)\nWake word: Hi Lily"]
        R3["OLED Mimi (128x64 OLED)\nWake word: Hi, Mimi"]
    end

    subgraph Gateway ["Cổng điều phối (Android Termux :8888)"]
        MS["music_server.py\nLive-Pipe MP3, HTTP 206 Cache\nUp-Next Prefetch & LAN Discovery"]
        OB["offline_brain.py & reminder_tts.py\nOffline Intent & Voice Routing"]
        SS["sync_state.py\nSingle-Source-of-Truth State Sync"]
    end

    subgraph PC ["PC Brain & Media (:8890)"]
        LLM["Ollama / llama.cpp\nLocal LLM Inference"]
        TTS["Piper ONNX / VieNeu\nVietnamese Neural TTS"]
        PCM["pc_media.py\nSpeaker, Brightness & Media Control"]
    end

    subgraph Clients ["Ứng dụng điều khiển"]
        MOB["companion_ui.html (Mobile Web)"]
        DSK["desktop_ui.html (Desktop App)"]
        APK["Xiaozhi Remote (17 KB LineageOS APK)"]
    end

    Edge <-->|"HTTP / MP3 Range 206"| Gateway
    Gateway <-->|"REST / Local AI"| PC
    Clients <-->|"JSON Sync & Control"| Gateway
```

---

## 3. Các phân hệ trong hệ sinh thái

| Phân hệ | Nền tảng & Công nghệ | Chức năng chính |
| :--- | :--- | :--- |
| **`termux-brain/`** | Python, `yt-dlp`, `ffmpeg`, `edge-tts`, `onnxruntime` | Cổng điều phối (:8888): stream âm thanh live-pipe, bộ nhớ đệm MP3, YouTube Mix `Up Next` prefetch, quét thiết bị LAN (cổng `80` & `8890`), đồng bộ thời gian phát nhạc và điều khiển thiết bị. |
| **`pc-brain/`** | Python, `Ollama`/`llama.cpp`, `Piper`/`VieNeu`, `ffplay`/`mpv` | Máy chủ AI cục bộ (:8890) trả lời LLM + tổng hợp giọng nói tiếng Việt, giao diện Desktop (`desktop_ui.html`), và module `pc_media.py` biến bất kỳ máy tính Linux/Windows/macOS nào thành thiết bị điều khiển được từ điện thoại. |
| **`android-remote/`** | Java, Android SDK 34 (`minSdk 24`) | Ứng dụng **Xiaozhi Remote** dung lượng **17 KB** (không phụ thuộc AndroidX nặng), tự động dò địa chỉ Gateway qua Wi-Fi DHCP, hỗ trợ upload MP3 và điều khiển toàn bộ hệ sinh thái trên các máy Android phụ (LineageOS). |
| **`docs/`** | LaTeX (`pdflatex`), TikZ | Tài liệu kỹ thuật tiếng Việt ([BAO_CAO_KY_THUAT_XIAOZHI.pdf](docs/BAO_CAO_KY_THUAT_XIAOZHI.pdf)) và mẫu CV tiếng Anh ([cv_ai_engineer_intern.pdf](docs/cv_ai_engineer_intern.pdf)). |

*(Mã nguồn firmware C++/ESP-IDF cho 3 dòng ESP32-S3 nằm ở repo firmware đi kèm, hỗ trợ nạp OTA qua Wi-Fi `/ota_upload` & `/assets_upload`.)*

---

## 4. Điểm nhấn kỹ thuật

### Hybrid Voice AI & Wake Word tại biên
- **On-device Wake Word:** Chạy mô hình lượng tử hóa `ESP-SR WakeNet9` (`Hi Lily`) trên Domee/Moji và `MultiNet7 English` (`Hi, Mimi`) trên OLED.
- **Định tuyến giọng nói linh hoạt:** Hỗ trợ chuyển đổi mượt giữa `Offline Brain`, `Local PC LLM/TTS` (`Ollama`/`llama.cpp` + `Piper`/`VieNeu`) và kênh đám mây.

### Tối ưu phần cứng nhúng & Đồng bộ hiển thị
- **Chống tràn ngăn xếp & xung đột UI trên ESP32-S3:** Mở rộng stack `httpd` (`8192` byte), đẩy toàn bộ thao tác LVGL sang `Application::Schedule` để không chặn luồng mạng, và cập nhật tại chỗ bộ sprite `RGB565A8` khi đổi mặt đồng hồ ngay trong lúc đang phát nhạc.
- **Hiển thị phổ âm thanh FFT thời gian thực:** Tính toán 12–20 dải tần PCM để vẽ sóng nhạc toàn màn hình hoặc **Mini Equalizer** trên mặt đồng hồ kèm nhãn thời gian `mm:ss` cập nhật theo giây (1 Hz).

### Live-Pipe Streaming & YouTube Autoplay
- **Zero-wait Live Pipe:** Luồng `yt-dlp` → `ffmpeg` vừa phát trực tiếp vừa ghi xuống cache MP3 để phục vụ HTTP Range `206` cho các lần phát lại.
- **Tự động phát tiếp theo (`Up Next`):** Khi một bài hát bắt đầu phát, server tự động tìm trước bài liên quan từ YouTube Mix (`list=RD<vid>`) ở nền (kèm `socket_timeout`), giúp chuyển bài tức thì và đồng bộ tiến trình phát giữa robot và ứng dụng.

### Điều phối thiết bị không đồng nhất (ESP32-S3 + PC)
- Tự động phát hiện cả robot ESP32-S3 (cổng `80`) và bất kỳ máy tính nào chạy `pc-brain` (cổng `8890`) trong cùng mạng LAN.
- Khi chọn thiết bị PC trên app điện thoại: hỗ trợ phát nhạc ra loa PC, chỉnh âm lượng hệ thống (`wpctl`/`pactl`/`amixer`, Windows CoreAudio, macOS), chỉnh độ sáng màn hình (`brightnessctl`/sysfs/GNOME DBus/WMI), gửi phím media, mở link YouTube/Web và đọc thông báo TTS.

---

## 5. Cấu trúc thư mục

```text
xiaozhi-ecosystem/
├── termux-brain/           # Gateway trung tâm trên Android Termux (:8888)
│   ├── music_server.py     # API điều khiển, live-pipe streaming, autoplay, LAN scan
│   ├── sync_state.py       # Đồng bộ trạng thái Single-Source-of-Truth
│   ├── companion_ui.html   # Giao diện Web Mobile điều khiển robot & PC
│   └── test_*.py           # Bộ kiểm thử tự động phía Gateway
├── pc-brain/               # Máy chủ Local AI, TTS & PC Remote (:8890)
│   ├── server.py           # HTTP & UDP discovery server
│   ├── pc_media.py         # Điều khiển loa, độ sáng, media & nguồn đa nền tảng
│   ├── desktop_ui.html     # Giao diện Desktop Control Center
│   └── test_pc_brain.py    # Bộ kiểm thử tự động phía PC
├── android-remote/         # Mã nguồn Xiaozhi Remote APK (17 KB) cho Android / LineageOS
└── docs/                   # CV LaTeX (EN) & Báo cáo kỹ thuật PDF (VI)
```

---

## 6. Cài đặt và chạy thử

### Chạy PC Brain & Media Server (Linux / Windows / macOS)
```bash
cd pc-brain
python3 -m venv .venv
source .venv/bin/activate        # Trên Windows: .venv\Scripts\activate
pip install -r requirements.txt  # Nếu có môi trường phụ thuộc
python3 server.py
```
Truy cập giao diện Desktop tại `http://127.0.0.1:8890`, hoặc bấm **Quét Robot** trên app điện thoại để tự nhận máy tính này làm thiết bị phát nhạc & điều khiển.

### Chạy Termux Gateway (Android Termux)
```bash
cd termux-brain
bash start_all.sh
```
Mở giao diện điều khiển trên trình duyệt điện thoại tại `http://127.0.0.1:8888` (hoặc dùng app **Xiaozhi Remote** trên máy Android khác trong cùng mạng Wi-Fi).

---

## 7. Kiểm thử tự động & Tài liệu

- **Chạy toàn bộ unit tests:**
  ```bash
  pytest -q termux-brain/ pc-brain/test_pc_brain.py
  ```
  Kết quả xác nhận hiện tại: **134 passed** (bao phủ điều phối trạng thái, đồng bộ giọng nói, tự động phát tiếp theo, và API điều khiển thiết bị PC).
- **Báo cáo kỹ thuật PDF (tiếng Việt):** [docs/BAO_CAO_KY_THUAT_XIAOZHI.pdf](docs/BAO_CAO_KY_THUAT_XIAOZHI.pdf)
- **CV mẫu AI Engineer Intern (tiếng Anh):** [docs/cv_ai_engineer_intern.pdf](docs/cv_ai_engineer_intern.pdf)
