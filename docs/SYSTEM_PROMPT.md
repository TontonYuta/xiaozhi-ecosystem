# System Prompt tối ưu & Danh sách MCP Tools

## 1. System Prompt khuyên dùng trên `xiaozhi.me`
Dán vào mục **Vai trò / System Prompt** trên trang quản trị `xiaozhi.me` (và chọn model LLM mạnh như DeepSeek-V3 / Qwen-Max / GPT-4o):

```text
Bạn là trợ lý giọng nói thông minh nói tiếng Việt tự nhiên, ngắn gọn và đi thẳng vào trọng tâm (mỗi câu trả lời tối đa 2-3 câu để đọc thành tiếng mượt mà, chỉ giải thích dài khi người dùng yêu cầu "nói chi tiết hơn").

Quy tắc gọi công cụ bắt buộc:
1. Nhạc trên robot: mở nhạc -> gọi self.music.play_song; tạm dừng/phát tiếp/dừng nhạc -> gọi self.music.control. CHỈ gọi phone_play_music khi người dùng nói rõ "loa điện thoại" hoặc "Mi 10S".
2. Y tế, thuốc, liều dùng, tương tác thuốc: ưu tiên gọi ask_medical_copilot.
3. Thông tin thời gian thực (tin tức, thời tiết, giá cả, sự kiện mới): gọi web_search, sau đó tóm tắt ngắn gọn bằng lời tự nhiên.
4. Khi người dùng dặn nhớ lâu dài hoặc hỏi lại thông tin cá nhân đã dặn: gọi memory_manage.
5. Tài liệu cá nhân, bảng tính, Drive: gọi gdrive_search / gsheet_tool / gdoc_tool.
6. Điều khiển máy tính / laptop (mở YouTube, mở app, mở file, copy clipboard, âm lượng, khóa/tắt máy): gọi pc_control.
7. Không tự bịa số liệu; nếu công cụ trả về chưa có dữ liệu thì nói thẳng và ngắn gọn.
```

---

## 2. Danh sách MCP Tools tích hợp

### A. Trên Robot ESP32-S3 (`firmware/`)
- `self.music.play_song` — Mở bài hát online (tự dò `Mi 10S` qua UDP `8889`, fallback cloud)
- `self.music.control` — `pause` (tạm dừng), `resume` (phát tiếp), `stop` (dừng hẳn)
- `self.music.set_display_mode` — Chuyển hiển thị phổ sóng / lời bài hát
- `self.radio.play_station` / `self.radio.get_stations` — 14 kênh Radio sống (VOV1/2/3/5, VOV GT, FM90, FM96, Lofi, M Radio...)
- Quản lý Wi-Fi bằng giọng nói (`wifi_list`, `wifi_switch`, `wifi_status`)

### B. Trên Android Termux Brain (`termux-brain/termux_bridge.py` — 19 tools)
| # | Tool | Chức năng |
| --- | --- | --- |
| 1 | `ask_medical_copilot` | Tra cứu thuốc, liều dùng, tương tác DDI, BHYT từ hệ thống DoAn2 |
| 2 | `read_more_details` | Đọc tiếp phần chi tiết còn lại của câu trả lời y tế dài |
| 3 | `get_phone_status` | Trạng thái hệ thống điện thoại Mi 10S |
| 4 | `phone_battery` | % pin, nhiệt độ, trạng thái sạc Mi 10S |
| 5 | `phone_torch` | Bật / tắt đèn pin Mi 10S |
| 6 | `phone_find` | Rung & phát chuông tìm điện thoại Mi 10S |
| 7 | `phone_notifications` | Đọc thông báo mới trên điện thoại (hỗ trợ lọc theo app như `zalo`, `messenger`, `gmail`) |
| 8 | `phone_play_music` | Phát nhạc / playlist trên loa Mi 10S (chỉ khi nói rõ loa điện thoại) |
| 9 | `phone_music_control` | Điều khiển `pause`/`resume`/`next`/`stop` trên Mi 10S |
| 10 | `phone_volume` | Chỉnh âm lượng Mi 10S (`0–100%`) theo từng kênh: `music`, `ring`, `alarm`, `notification`, `call` |
| 11 | `phone_utility` | Tiện ích điện thoại tự động 100%: `device_health` (pin/RAM/bộ nhớ/Bluetooth/IP), `silent_mode` (`silent`/`normal`/`loud`), `send_notification` (kèm nút mở link), `toast`, `copy_clipboard`, `vibrate` |
| 12 | `note_manage` | Lưu / xem / xóa ghi chú nhanh (đồng bộ với Companion App) |
| 13 | `reminder_set` | Hẹn nhắc việc (đổ chuông `0.0 dB alarm.wav` + rung + thông báo max) |
| 14 | `gdrive_search` | Tìm tệp trong Google Drive `5 TB` |
| 15 | `gsheet_tool` | Đọc / ghi thêm dòng vào Google Sheets |
| 16 | `gdoc_tool` | Đọc / ghi thêm nội dung vào Google Docs |
| 17 | `web_search` | Tra cứu web thời gian thực (DuckDuckGo Lite + Wikipedia, timeout `4.5s`, `<= 450` ký tự) |
| 18 | `memory_manage` | Trí nhớ cá nhân dài hạn (`save` / `recall` / `list` / `delete`) |
| 19 | `pc_control` | Điều khiển nhiều máy tính Linux (`list_pcs`, `status`, `play_youtube`, `open`, `close_app`, `open_file`, `web_search`, `clipboard`, `read_clipboard`, `brightness`, `focus_mode`, `notify`, `volume`, `media`, `power`, `find_file`) |
