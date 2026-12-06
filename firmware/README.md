# Firmware ESP32-S3 (`XH-S3E-AI_V1.0` / `ricky-war-tank`)

Dựa trên fork `Ngthhoang/xiaozhi-vn-ricky0611` (`xiaozhi_vn 2.0.5.06`, ESP-IDF `v5.5.1`).

## Các thay đổi chính trong bản vá (`patches/xiaozhi-fw.patch`)
1. **Tự dò server nhạc LAN (`main/features/music/esp32_music.cc`):**
   - Gửi UDP broadcast cổng `8889` (`~3 ms`) -> tự tìm `Mi 10S` trên cả Wi-Fi nhà lẫn Hotspot.
   - Dự phòng Gateway HTTP `/health` (`600 ms`), cuối cùng mới fallback về `https://music.myricky.com`.
   - Tăng HTTP timeout `/stream_pcm` lên `45s`.
2. **Tối ưu hiệu năng mạng & bộ nhớ (`sdkconfig.overrides`, `audio_stream_player.h`, `ota_server.cc`):**
   - `CONFIG_LWIP_MAX_SOCKETS=20`, `config.max_open_sockets = 4` (chống nghẽn socket `Connection reset by peer`).
   - Wi-Fi RX buffers `8 / 16 / 6`, `LWIP_TCP_RECVMBOX_SIZE=12`, `TCPIP_RECVMBOX_SIZE=32` (chống rớt gói cả nhạc lẫn voice).
   - `AUDIO_BUF_MAX_SIZE = 1536 * 1024` (`1.5 MB` PSRAM > 3 phút nhạc `64 kbps`), `AUDIO_BUF_MIN_SIZE = 64 * 1024`.
   - `stop_media` chạy bất đồng bộ bằng `xTaskCreate` (phản hồi `27–43 ms`, không treo `httpd`).
3. **Điều khiển giọng nói nhạc online (`main/features/mcp_server_features.cc`):**
   - Bổ sung tool **`self.music.control`** (`pause` / `resume` / `stop`).
4. **Ổn định hệ thống (`ricky_war_tank.cc`, `application.cc`, `esp32_radio.cc`, `wifi_station.cc`):**
   - Tắt tank controller & `:8081` không dùng (`+26.4 KB` SRAM).
   - Bảo vệ chống crash `lvgl_port_lock` khi rút OLED (`if (!disp)`).
   - Ưu tiên SSID mặc định trong `SsidManager` bằng `std::stable_partition`.
   - Thay toàn bộ 14 kênh Radio bằng các stream đang sống ổn định.

## Cách áp dụng patch & Build bằng Docker
```bash
git clone https://github.com/Ngthhoang/xiaozhi-vn-ricky0611.git xiaozhi-fw
cd xiaozhi-fw
git apply /path/to/xiaozhi-ecosystem/firmware/patches/xiaozhi-fw.patch
# Áp dụng các dòng cấu hình trong firmware/sdkconfig.overrides vào sdkconfig

sudo docker run --rm \
  -v "$(pwd)":/project -w /project \
  espressif/idf:v5.5.1 \
  bash -c 'idf.py build && chown -R 1000:1000 /project/build 2>/dev/null || true'
```

## Nạp firmware qua Wi-Fi OTA (không cần tháo vỏ)
```bash
ROBOT_IP=192.168.1.43   # thay bằng IP hiện tại của robot
curl -fsS --http1.1 -H "Expect:" --max-time 120 \
  -F "file=@build/xiaozhi_vn.bin" \
  "http://${ROBOT_IP}/ota_upload"
```
Trả về `{"success": true}` là robot tự khởi động lại sang firmware mới sau ~12 giây.
