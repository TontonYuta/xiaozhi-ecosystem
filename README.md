# Xiaozhi Ecosystem — Hệ Sinh Thái Trợ Lý Giọng Nói AI Lai Biên – Cục Bộ & Điều Phối Đa Thiết Bị

Hệ sinh thái trợ lý giọng nói tiếng Việt kết nối vi điều khiển **ESP32-S3**, cổng điều phối **Android Termux**, máy chủ **PC Local AI/TTS**, và ứng dụng điều khiển đa nền tảng (Mobile Web, Desktop UI, Android APK).

---

## 1. Kiến trúc tổng thể

```mermaid
flowchart LR
    subgraph Edge ["Phần cứng biên (ESP32-S3)"]
        R1["Domee Wide (284x240 LCD)"]
        R2["Moji Round (240x240 LCD)"]
        R3["OLED Mimi (128x64 OLED)"]
    end

    subgraph Gateway ["Cổng điều phối (Android Termux :8888)"]
        MS["music_server.py\nLive-Pipe MP3, Up-Next Prefetch\nLAN Discovery & Device Control"]
        SS["sync_state.py\nSingle-Source-of-Truth Sync"]
    end

    subgraph PC ["PC Brain & Media (:8890)"]
        LLM["Ollama / llama.cpp\nLocal LLM"]
        TTS["Piper ONNX / VieNeu\nVietnamese TTS"]
        PCM["pc_media.py\nSpeaker, Brightness & OS Control"]
    end

    subgraph Clients ["Ứng dụng điều khiển"]
        MOB["companion_ui.html (Mobile)"]
        DSK["desktop_ui.html (Desktop)"]
        APK["Xiaozhi Remote (17 KB APK)"]
    end

    Edge <-->|"HTTP / MP3 Range 206"| Gateway
    Gateway <-->|"REST / Local AI"| PC
    Clients <-->|"JSON Sync & Control"| Gateway
```

---

## 2. Cấu trúc thư mục

| Thư mục | Nền tảng | Mô tả |
| :--- | :--- | :--- |
| `termux-brain/` | Python (Android Termux) | Cổng điều phối trung tâm (:8888), streaming âm thanh `yt-dlp` + `ffmpeg`, tự động phát tiếp theo (`Up Next`), đồng bộ trạng thái và giao diện `companion_ui.html`. |
| `pc-brain/` | Python (Linux / Windows / macOS) | Máy chủ AI cục bộ (:8890) tích hợp `Ollama`/`llama.cpp`, `Piper`/`VieNeu` TTS, giao diện `desktop_ui.html`, và module `pc_media.py` cho phép điện thoại điều khiển loa, độ sáng và phím media PC. |
| `android-remote/` | Android (Java / SDK 34) | Mã nguồn ứng dụng **Xiaozhi Remote** APK siêu nhẹ (`17 KB`), tự động dò Gateway trên Wi-Fi để điều khiển trên các máy Android phụ (LineageOS). |
| `docs/` | LaTeX / PDF | Báo cáo kỹ thuật tiếng Việt (`BAO_CAO_KY_THUAT_XIAOZHI.pdf`) và CV mẫu tiếng Anh (`cv_ai_engineer_intern.pdf`). |

*(Phần firmware ESP32-S3 `xiaozhi-fw` nằm ở repo firmware đi kèm, hỗ trợ WakeNet9 / MultiNet7 wake word, OTA qua Wi-Fi, FFT 12–20 band thời gian thực và mặt đồng hồ LVGL RGB565A8.)*

---

## 3. Các điểm nổi bật về kỹ thuật

- **AI Lai (Hybrid Edge–Local–Cloud):** Nhận diện từ khóa đánh thức lượng tử hóa ngay trên ESP32-S3 (`Hi Lily`, `Hi, Mimi`), xử lý hội thoại qua Local LLM (`Ollama` / `llama.cpp`) + `Offline Brain` hoặc fallback đám mây.
- **Tối ưu phần cứng nhúng (ESP32-S3):** Đẩy tác vụ render LVGL ra khỏi `httpd`, cập nhật sprite tại chỗ để giữ an toàn SRAM (~24–80 KB trống), đồng bộ mượt mà giữa Mini Equalizer trên mặt đồng hồ và sóng nhạc toàn màn hình.
- **Phát nhạc độ trễ thấp & YouTube Autoplay:** Chuyển mã live-pipe vừa phát vừa lưu cache cục bộ, tự tìm sẵn bài liên quan (`Up Next`) ở background và đồng bộ tiến trình `mm:ss` giữa robot và app.
- **Điều phối thiết bị không đồng nhất:** Tự động phát hiện và điều khiển chung cả 3 dòng robot ESP32-S3 lẫn bất kỳ máy tính Linux/Windows/macOS nào chạy `pc-brain` trong cùng mạng LAN.

---

## 4. Chạy thử & Kiểm thử

```bash
# Chạy toàn bộ bộ kiểm thử tự động (134 unit tests)
pytest -q termux-brain/ pc-brain/test_pc_brain.py

# Khởi chạy PC Brain & Media Server (:8890)
python3 pc-brain/server.py
```
