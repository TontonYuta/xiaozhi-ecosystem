# Hướng dẫn Phần cứng — Xiaozhi ESP32-S3 (`XH-S3E-AI_V1.0`)

## 1. Thông số bo mạch thực tế
- **Module:** `sparkle IoT XH-S3E N16R8` (ESP32-S3, **16 MB Flash**, **8 MB Octal PSRAM @ 80 MHz**, Wi-Fi 2.4 GHz + BLE 5.0; *không có Bluetooth Classic A2DP*).
- **Vỏ robot:** Vỏ in 3D mini (khoang trong `~4.5–5 cm`), cổng USB-C ngoài vỏ **chỉ sạc**, cổng USB-C dữ liệu nằm trực tiếp trên bo tím bên trong vỏ.
- **Pin zin:** Li-Po `3.7V 900 mAh` (không có mạch chia áp đo pin trên `GPIO 14` -> phần mềm tắt `PowerManager` để tránh báo pin ảo `0%`).

## 2. Sơ đồ chân (`main/boards/ricky-war-tank/config.h`)

| Chức năng | GPIO | Ghi chú |
| --- | --- | --- |
| **I2S Micro MEMS (Simplex)** | `WS=4`, `SCK=5`, `DIN=6` | `16 kHz`, chip MEMS vàng đồng hàn sẵn góc dưới-phải bo tím |
| **I2S Loa (`MAX98357A`)** | `DOUT=7`, `BCLK=15`, `LRCK=16` | `24 kHz Mono`, jack trắng `JST PH 2.0 2P` cạnh cổng USB-C |
| **OLED `0.96"` SSD1306 (I2C)** | `SDA=41`, `SCL=42` | `128×64` đơn sắc |
| **Nút BOOT** | `GPIO 0` | Có thể gắn song song module chạm `TTP223` |
| **Chân Motor (đã tắt trong FW)** | `39`, `40`, `43`, `44` | Đã tắt tank controller & `:8081` (`+26.4 KB` SRAM) |
| **Cổng ăng-ten ngoài** | `IPEX-1 (U.FL)` | Mặc định `R6` nối sang ăng-ten PCB đen (`-35 dBm` đã rất khỏe, để trống bình thường) |

## 3. Các nâng cấp phần cứng đáng làm nhất
1. **Loa hộp kín mini `20×30 mm` (`4Ω 3W`, sẵn jack `JST PH 2.0 2P`):**
   - Vừa khít lòng vỏ `~5 cm`, cắm trực tiếp không cần hàn.
   - Đặt mặt lưới phát tiếng áp sát lỗ thoát âm vỏ; tránh đặt củ nam châm loa đè lên **thanh đen ăng-ten Wi-Fi (mép dưới bo)** và tránh hướng vào **ô micro vàng đồng (góc dưới-phải)**.
2. **Tụ lọc nguồn `470µF / 10V` + `100nF`:** Hàn song song nguồn `5V/VCC` của mạch loa `MAX98357A` để chống sụt áp/lẹt xẹt khi mở to.
3. **Cách âm Micro & Tản nhiệt:** Dùng mút xốp mỏng chêm chống rung cho loa, dán miếng tản nhiệt mỏng lên nắp sắt `XH-S3E`.
4. **Pin Li-Po `3.7V 1200–1500 mAh` (có BMS):** Đo kích thước khoang vỏ trước khi chọn mã dày hơn; **bắt buộc kiểm tra đúng cực Đỏ `+` / Đen `-` trên jack JST** trước khi cắm.

## 4. Lưu ý an toàn bắt buộc
- **KHÔNG nối thẳng 2 dây loa (`SPK+`, `SPK-`) ra cổng `3.5mm`:** `MAX98357A` là mạch Class-D cầu H (BTL), không có Mass chung — nối thẳng sang loa ngoài sẽ chập/cháy chip amp. Muốn ra `3.5mm` chuẩn, phải dùng module DAC I2S **`PCM5102A`**.
- **Sạc 33W chính hãng (như củ Xiaomi 33W + dây USB-A to C):** Dùng hoàn toàn an toàn (mạch tự rút `~0.5A @ 5V`), nhưng **không nên cắm sạc 24/7 vừa sạc vừa mở nhạc to liên tục** để tránh chai/phồng pin Li-Po `900 mAh`.
- **Nếu nối 2 củ loa `4Ω`:** Bắt buộc mắc **nối tiếp (`8Ω`)**, tuyệt đối không mắc song song (`2Ω` quá tải amp).
