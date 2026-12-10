#!/usr/bin/env python3
"""Lightweight Xiaozhi MCP Bridge tailored for Android Termux (Mi 10S / K30).

- Zero extra load on ESP32 (runs 100% on the phone via outbound WSS to xiaozhi.me).
- Connects directly to DoAn2 Medical Copilot (local 127.0.0.1:8000 on K30 or ngrok URL).
- Automatically sends `ngrok-skip-browser-warning: true` and handles JWT login/refresh.
- Formats concise voice-first answers with a `read_more_details` continuation buffer.
"""

import asyncio
import html
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from typing import Any

import websockets
import phone_device
import mcp_config

MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
MD_MARKER_RE = re.compile(r"[`*_#>]+")
PRINT_LOCK = threading.Lock()
SHORT_VOICE_CHARS = 420
MAX_DETAIL_CHARS = 1800

_AUTH_CACHE: dict[str, Any] = {"token": "", "expires_at": 0.0}
_AUTH_LOCK = threading.Lock()
_LAST_REMAINDER: str = ""
_PLAYER_LOCK = threading.Lock()
_PLAYER_PROCS: list[subprocess.Popen] = []
_PLAYLIST_STOP = threading.Event()
_PLAYLIST_SKIP = threading.Event()
_MPV_SOCK = os.path.join(tempfile.gettempdir(), "xiaozhi_mpv.sock")
_ALARM_WAV = os.path.join(os.path.dirname(os.path.abspath(__file__)), "alarm.wav")
_NOTES_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "notes.json")
_NOTES_LOCK = threading.Lock()
_MEMORY_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "memory.json")
_MEMORY_LOCK = threading.Lock()
_REMINDERS: list[dict[str, Any]] = []

TOOLS = [
    {
        "name": "ask_medical_copilot",
        "description": (
            "[TRA CỨU Y TẾ NỘI BỘ - DoAn2] Dùng khi hỏi dữ liệu y tế NỘI BỘ: tồn kho thuốc, BHYT, "
            "đơn thuốc, liều dùng, tương tác thuốc DDI và phác đồ trong hệ thống nội bộ DoAn2. "
            "Khi trả lời hãy nói rõ là theo dữ liệu nội bộ DoAn2."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Câu hỏi y tế nội bộ."},
                "user_role": {"type": "string", "description": "nurse/doctor/pharmacist."},
                "session_id": {"type": "string", "description": "Mã phiên (tùy chọn)."},
            },
            "required": ["query"],
        },
    },
    {
        "name": "medical_web_search",
        "description": (
            "[TRA CỨU Y KHOA WEB CÔNG KHAI] Dùng khi người dùng yêu cầu tìm trên mạng/web về y khoa, "
            "phác đồ quốc tế (WHO, Bộ Y tế, PubMed, MSD Manuals, ESC, ADA), nghiên cứu mới, dịch bệnh mới, "
            "hoặc khi hệ thống nội bộ DoAn2 không có dữ liệu. KHÔNG dùng cho tồn kho thuốc hay dữ liệu nội bộ."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Từ khóa y khoa cần tra cứu trên web công khai."},
            },
            "required": ["query"],
        },
    },
    {
        "name": "read_more_details",
        "description": "Đọc tiếp phần chi tiết còn lại của câu trả lời y tế vừa rồi.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_phone_status",
        "description": "Kiểm tra nhanh trạng thái Termux và kết nối DoAn2.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "phone_battery",
        "description": "Xem % pin, trạng thái sạc và nhiệt độ điện thoại Android.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "phone_torch",
        "description": "Bật/tắt đèn pin điện thoại Android.",
        "inputSchema": {
            "type": "object",
            "properties": {"on": {"type": "boolean", "description": "true=bật, false=tắt."}},
            "required": ["on"],
        },
    },
    {
        "name": "phone_find",
        "description": "Rung và phát tiếng để tìm điện thoại Android.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "phone_notifications",
        "description": "Đọc các thông báo mới trên điện thoại Android (có thể lọc theo ứng dụng như zalo, messenger, gmail).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "description": "Số lượng (mặc định 5)."},
                "app": {"type": "string", "description": "Lọc theo tên ứng dụng (tùy chọn, vd: zalo, messenger, gmail)."},
            },
        },
    },
    {
        "name": "phone_play_music",
        "description": "CHỈ dùng khi người dùng nói rõ phát nhạc trên LOA ĐIỆN THOẠI. Nếu chỉ nói 'mở bài ...' hoặc 'phát nhạc' bình thường thì KHÔNG gọi tool này (hãy dùng self.music.play_song của robot).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "song": {"type": "string", "description": "Tên bài hát hoặc chủ đề playlist (vd: nhạc lofi)."},
                "artist": {"type": "string", "description": "Ca sĩ (tùy chọn)."},
                "count": {"type": "integer", "description": "Số bài phát nối tiếp (1=1 bài, 2-8=playlist)."},
            },
            "required": ["song"],
        },
    },
    {
        "name": "phone_music_control",
        "description": "CHỈ dùng để điều khiển nhạc đang phát trên loa điện thoại (pause, resume, next, stop).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "description": "pause, resume, next, hoặc stop."},
            },
            "required": ["action"],
        },
    },
    {
        "name": "phone_volume",
        "description": "Chỉnh âm lượng điện thoại Android theo phần trăm (0 đến 100) cho từng kênh: music (nhạc, mặc định), ring (chuông), alarm (báo thức), notification (thông báo), call (cuộc gọi).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "percent": {"type": "integer", "description": "Mức âm lượng 0-100."},
                "stream": {"type": "string", "description": "Kênh âm thanh: music (mặc định), ring, alarm, notification, call."},
            },
            "required": ["percent"],
        },
    },
    {
        "name": "phone_utility",
        "description": (
            "Điều khiển tiện ích điện thoại Android: xem sức khỏe máy/RAM/pin/Bluetooth (device_health), "
            "bật/tắt chế độ im lặng (silent_mode), chỉnh độ sáng màn hình 0-100 hoặc auto (brightness), "
            "mở ứng dụng YouTube/Zalo/Facebook/Maps/Chrome/TikTok/Camera/Cài đặt (open_app), mở link web (open_url), "
            "đọc/chép clipboard (read_clipboard, copy_clipboard), xem Wi-Fi (wifi_info), gửi thông báo (send_notification), "
            "hiện toast (toast), rung máy (vibrate)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "description": "device_health, silent_mode, brightness, open_app, open_url, read_clipboard, copy_clipboard, wifi_info, send_notification, toast, hoặc vibrate.",
                },
                "target": {"type": "string", "description": "Chế độ silent_mode (silent/normal/loud), mức sáng (0-100/auto), hoặc tên app cho open_app."},
                "title": {"type": "string", "description": "Tiêu đề thông báo."},
                "text": {"type": "string", "description": "Nội dung thông báo, toast hoặc clipboard."},
                "url": {"type": "string", "description": "Đường link http(s) để mở hoặc gắn vào thông báo."},
                "duration_ms": {"type": "integer", "description": "Thời gian rung tính bằng ms (100-2000, cho vibrate)."},
            },
            "required": ["action"],
        },
    },
    {
        "name": "phone_comms",
        "description": (
            "Liên lạc trên điện thoại Android: xem lịch sử cuộc gọi/cuộc gọi nhỡ (call_log), "
            "tìm số trong danh bạ theo tên (find_contact), gọi điện (call), "
            "đọc tin nhắn SMS/mã OTP gần nhất (sms_read), hoặc gửi tin nhắn SMS (sms_send)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "description": "call_log, find_contact, call, sms_read, hoặc sms_send."},
                "target": {"type": "string", "description": "Tên người trong danh bạ hoặc số điện thoại."},
                "message": {"type": "string", "description": "Nội dung tin nhắn SMS (khi action=sms_send)."},
                "limit": {"type": "integer", "description": "Số lượng tin nhắn/cuộc gọi cần đọc (mặc định 5)."},
            },
            "required": ["action"],
        },
    },
    {
        "name": "tv_control",
        "description": (
            "Điều khiển Smart TV & TV Mod bằng giọng nói (hỗ trợ đa giao thức: DIAL + Samsung Tizen WS + LG webOS SSAP + Android TV/SmartTube + Wake-on-LAN + Flipper .ir + Hồng ngoại IR): "
            "phát video YouTube hoặc SmartTube không quảng cáo theo tên giọng nói (play_youtube / play_smarttube), "
            "mở app TV (open_app: youtube, smarttube, tizentube, homebrew, netflix, fptplay, vtvgo, spotify, vieon), "
            "đặt chính xác % âm lượng 0-100 trên LG/Android TV (set_volume), bắn thông báo pop-up lên TV LG (notify), "
            "bật TV qua mạng (wol), phát nút từ file Flipper-IRDB tùy chỉnh (custom_ir / list_custom_ir), "
            "tự tìm Smart TV trên Wi-Fi (discover), bật/tắt nguồn (power), tăng/giảm/tắt tiếng, chuyển kênh, phát/tạm dừng, điều hướng."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "description": "play_youtube, play_smarttube, open_app, set_volume, notify, wol, custom_ir, list_custom_ir, discover, set_tv, power, vol_up, vol_down, mute, ch_up, ch_down, play_pause, next, previous, home, back, ok, up, down, left, right, menu, source.",
                },
                "query": {"type": "string", "description": "Tên video YouTube, tên app TV, hoặc nội dung thông báo TV."},
                "brand": {"type": "string", "description": "Hãng TV (samsung, lg, sony, tcl, xiaomi, panasonic, casper, sharp, toshiba, hisense)."},
                "volume": {"type": "integer", "description": "Mức âm lượng chính xác 0-100 (khi action=set_volume)."},
                "repeat": {"type": "integer", "description": "Số lần bấm lặp (1-10, VD tăng tiếng 3 nấc)."},
                "tv_ip": {"type": "string", "description": "IP Smart TV nếu nhập tay (khi action=set_tv)."},
                "tv_mac": {"type": "string", "description": "Địa chỉ MAC của TV để bật qua Wake-on-LAN."},
                "device_file": {"type": "string", "description": "Tên file .ir trong thư mục ir_custom/ (khi action=custom_ir)."},
                "button": {"type": "string", "description": "Tên nút trong file Flipper .ir (khi action=custom_ir)."},
            },
            "required": ["action"],
        },
    },
    {
        "name": "ir_remote",
        "description": (
            "Điều khiển TV, Điều hòa (máy lạnh), và Quạt điện qua mắt hồng ngoại IR Blaster của Mi 10S. "
            "TV (10 hãng: Samsung, LG, Sony, TCL, Xiaomi, Panasonic, Casper, Sharp, Toshiba, Hisense): power, vol_up, vol_down, mute, ch_up, ch_down, home, back, ok, menu, source. "
            "Điều hòa (12 hãng: Daikin, Panasonic, LG, Gree, Casper, Midea, Funiki, Toshiba, Mitsubishi, Sharp, Samsung, Aqua): on, off, set, temp_up, temp_down, swing (temp 16-30, mode cool/dry/fan/auto/heat, fan auto/low/med/high). "
            "Quạt (8 hãng: Mitsubishi, Panasonic, Senko, Asia/Vinawind, Kangaroo, Sunhouse, Xiaomi, Toshiba): power, speed, swing, timer, mode."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "device": {"type": "string", "description": "'tv' (TV), 'ac' (điều hòa), hoặc 'fan' (quạt điện)."},
                "action": {"type": "string", "description": "TV: power/vol_up/vol_down/mute/ch_up/ch_down/home/back/ok/menu/source. AC: on/off/set/temp_up/temp_down/swing. Quạt: power/speed/swing/timer/mode. Hoặc set_brand / list_brands."},
                "brand": {"type": "string", "description": "Hãng thiết bị (tùy chọn, bỏ trống sẽ dùng hãng mặc định đã lưu)."},
                "temp": {"type": "integer", "description": "Nhiệt độ điều hòa từ 16 đến 30°C."},
                "mode": {"type": "string", "description": "Chế độ điều hòa: cool, dry, fan, auto, heat."},
                "fan": {"type": "string", "description": "Tốc độ quạt điều hòa: auto, low, med, high."},
                "swing": {"type": "boolean", "description": "Bật/tắt đảo gió điều hòa (true/false)."},
                "repeat": {"type": "integer", "description": "Số lần bấm lặp (1-5, VD tăng tiếng 3 nấc)."},
            },
            "required": ["action"],
        },
    },
    {
        "name": "smart_home_scene",
        "description": (
            "Kịch bản tự động thông minh & Nâng cấp TV bằng giọng nói: "
            "chạy kịch bản cả phòng 1 lệnh (scene: movie=Xem phim, sleep=Đi ngủ, work=Làm việc, welcome=Về nhà), "
            "hẹn giờ tự động tắt TV/Điều hòa/Quạt (sleep_timer: device=tv/ac/fan/all, minutes=1-720; list_timers; cancel_timer), "
            "hoặc nâng cấp Android TV qua Wi-Fi ADB (install_smarttube=cài YouTube không quảng cáo SmartTube, boost_tv=dọn rác tăng tốc TV)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "description": "scene, sleep_timer, list_timers, cancel_timer, install_smarttube, hoặc boost_tv."},
                "scene": {"type": "string", "description": "Tên kịch bản: movie, sleep, work, welcome."},
                "device": {"type": "string", "description": "Thiết bị hẹn tắt: tv, ac, fan, all."},
                "minutes": {"type": "integer", "description": "Số phút hẹn tắt (1-720)."},
                "timer_id": {"type": "string", "description": "ID hẹn giờ cần hủy (hoặc 'all')."},
                "tv_ip": {"type": "string", "description": "IP Android TV khi nâng cấp/tăng tốc TV."},
            },
            "required": ["action"],
        },
    },
    {
        "name": "iot_control",
        "description": (
            "Điều khiển Nhà thông minh IoT (Đèn, Ổ cắm, Công tắc Wi-Fi, Rèm cửa, Cảm biến nhiệt độ/độ ẩm) qua Home Assistant, Tasmota, Shelly, ESPHome, hoặc Webhook LAN: "
            "bật/tắt/đảo trạng thái (on/off/toggle), chỉnh độ sáng đèn 1-100% (brightness), tắt/bật hết đèn (target='tất cả đèn'), "
            "xem danh sách thiết bị (list), đọc cảm biến (sensors), quét Home Assistant/ESPHome trên Wi-Fi (discover)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "description": "on, off, toggle, list, sensors, discover, sync_ha."},
                "target": {"type": "string", "description": "Tên thiết bị (VD: 'đèn phòng ngủ', 'ổ cắm quạt', 'rèm cửa', hoặc 'tất cả đèn')."},
                "brightness": {"type": "integer", "description": "Độ sáng đèn từ 1 đến 100% (tùy chọn)."},
            },
            "required": ["action"],
        },
    },
    {
        "name": "vision_see",
        "description": (
            "Mắt AI bằng Camera Mi 10S: chụp ảnh trực tiếp từ camera sau/trước của Mi 10S rồi dùng Vision AI phân tích. "
            "Dùng khi người dùng hỏi về thứ đang đặt trước camera: nhận diện đồ vật/khung cảnh (general), "
            "đọc vỉ thuốc/hộp thuốc/đơn thuốc & liều dùng (medicine), dịch tài liệu/biển báo sang tiếng Việt (translate), "
            "hoặc đọc hóa đơn/chữ viết (ocr)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "question": {"type": "string", "description": "Câu hỏi của người dùng về vật trước camera (VD: 'Đây là thuốc gì?', 'Dịch tờ này')."},
                "mode": {"type": "string", "description": "general, medicine, translate, hoặc ocr (tự nhận diện nếu bỏ trống)."},
                "camera": {"type": "string", "description": "'0' (camera sau, mặc định) hoặc '1' (camera trước)."},
            },
        },
    },
    {
        "name": "note_manage",
        "description": "Ghi chú nhanh trên điện thoại: add (thêm ghi chú), list (đọc ghi chú), clear (xóa hết).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "description": "add, list, hoặc clear."},
                "content": {"type": "string", "description": "Nội dung ghi chú (khi action=add)."},
            },
            "required": ["action"],
        },
    },
    {
        "name": "reminder_set",
        "description": "Hẹn giờ nhắc việc trên điện thoại Mi 10S (đến giờ sẽ rung, hiện thông báo và đọc nhắc).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "message": {"type": "string", "description": "Nội dung cần nhắc."},
                "delay_minutes": {"type": "number", "description": "Số phút nữa sẽ nhắc (vd: 5, 15, 30)."},
            },
            "required": ["message", "delay_minutes"],
        },
    },
    {
        "name": "gdrive_search",
        "description": "Tìm kiếm file hoặc tài liệu trên Google Drive 5TB của chủ nhân theo tên.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Từ khóa tên file cần tìm."},
                "limit": {"type": "integer", "description": "Số kết quả tối đa (mặc định 5)."},
            },
            "required": ["query"],
        },
    },
    {
        "name": "gsheet_tool",
        "description": "Ghi thêm dòng hoặc đọc dữ liệu mới nhất từ Google Sheets (vd: bảng chi tiêu, nhật ký).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "description": "append (ghi thêm dòng) hoặc read (đọc dòng mới nhất)."},
                "sheet_name": {"type": "string", "description": "Tên file Google Sheets."},
                "values": {"type": "string", "description": "Nội dung các cột ngăn cách bằng dấu phẩy (khi action=append)."},
                "rows": {"type": "integer", "description": "Số dòng muốn đọc (mặc định 5)."},
            },
            "required": ["action", "sheet_name"],
        },
    },
    {
        "name": "gdoc_tool",
        "description": "Đọc tóm tắt hoặc ghi thêm nội dung vào cuối tài liệu Google Docs.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "description": "append (ghi thêm) hoặc read (đọc nội dung)."},
                "doc_name": {"type": "string", "description": "Tên tài liệu Google Docs."},
                "text": {"type": "string", "description": "Nội dung cần ghi thêm (khi action=append)."},
            },
            "required": ["action", "doc_name"],
        },
    },
    {
        "name": "web_search",
        "description": (
            "CHỈ gọi khi cần tra cứu thông tin đời sống thời gian thực NGOÀI y tế (thời tiết, tin tức, "
            "giá vàng, tỷ giá, sự kiện mới). Với y tế: dùng ask_medical_copilot (tra cứu nội bộ DoAn2) "
            "hoặc medical_web_search (tra cứu y khoa trên web công khai)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Từ khóa tìm kiếm ngắn gọn bằng tiếng Việt hoặc tiếng Anh."},
            },
            "required": ["query"],
        },
    },
    {
        "name": "memory_manage",
        "description": "Lưu hoặc tra lại trí nhớ dài hạn cá nhân của người dùng (sở thích, thói quen, lịch cố định, thông tin người dùng dặn nhớ lâu dài).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "description": "save (lưu), recall (tìm nhớ lại), list (xem danh sách), hoặc delete (xóa)."},
                "key": {"type": "string", "description": "Chủ đề/từ khóa ngắn (vd: so_thich, lich_hoc)."},
                "value": {"type": "string", "description": "Nội dung cần ghi nhớ (khi action=save) hoặc từ khóa tìm (khi action=recall)."},
            },
            "required": ["action"],
        },
    },
    {
        "name": "pc_control",
        "description": "CHỈ dùng khi người dùng ra lệnh điều khiển MÁY TÍNH / LAPTOP hoặc chiếu video YouTube lên màn hình OLED robot: xem máy online (list_pcs), trạng thái (status), phát thẳng video/nhạc YouTube trên máy tính (play_youtube), chiếu video YouTube lên màn hình OLED robot (oled_video: target=tên/link video, value=sync/video/audio, không đổi âm lượng), dừng chiếu video OLED (oled_video_stop), mở app/web (open), đóng app (close_app), mở tệp (open_file), tìm Google (web_search), copy vào clipboard (clipboard), đọc đoạn vừa Ctrl+C trên máy tính để dịch/giải thích/tóm tắt (read_clipboard), chỉnh độ sáng màn hình (brightness: 5-100/up/down), chế độ tập trung (focus_mode: on/off), gửi thông báo (notify), âm lượng (volume), media (media), nguồn (power), tìm tệp (find_file).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "description": "list_pcs, status, play_youtube, oled_video, oled_video_stop, open, close_app, open_file, web_search, clipboard, read_clipboard, brightness, focus_mode, notify, volume, media, power, hoặc find_file."},
                "target": {"type": "string", "description": "Tên video/bài YouTube, tên app/web, tên tệp, hoặc lệnh nguồn (lock/suspend/shutdown)."},
                "value": {"type": "string", "description": "Nội dung copy/thông báo, số % âm lượng/độ sáng, on/off, số phút tắt máy, hoặc lệnh media."},
                "device": {"type": "string", "description": "Tên máy tính cụ thể (tùy chọn, bỏ trống để dùng máy mặc định)."},
            },
            "required": ["action"],
        },
    },
]


def _ts() -> str:
    return time.strftime("%H:%M:%S")


def _emit_line(msg: str) -> None:
    with PRINT_LOCK:
        print(msg, flush=True)


def _get_env(key: str, default: str = "") -> str:
    val = os.environ.get(key, "").strip()
    if val:
        return val
    env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    if os.path.isfile(env_path):
        with open(env_path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                if k.strip() == key:
                    return v.strip().strip("'\"")
    return default


def clean_for_voice(text: str) -> str:
    text = MD_LINK_RE.sub(r"\1", text)
    lines = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or set(line) <= set("|-: "):
            continue
        if "|" in line:
            line = ", ".join(p.strip() for p in line.strip("|").split("|") if p.strip())
        line = MD_MARKER_RE.sub("", line).strip()
        if line.startswith("- "):
            line = line[2:].strip()
        if line:
            lines.append(line)
    return "\n".join(lines).strip()


def split_voice_summary(full_text: str) -> tuple[str, str]:
    if len(full_text) <= SHORT_VOICE_CHARS:
        return full_text, ""
    cut = full_text.rfind(".", 0, SHORT_VOICE_CHARS)
    if cut < 120:
        cut = full_text.rfind("\n", 0, SHORT_VOICE_CHARS)
    if cut < 120:
        cut = SHORT_VOICE_CHARS
    else:
        cut += 1
    head = full_text[:cut].strip()
    tail = full_text[cut:].strip()
    if len(tail) > MAX_DETAIL_CHARS:
        tail = tail[:MAX_DETAIL_CHARS].rstrip() + "..."
    return head + " (Nói 'đọc chi tiết hơn' để nghe tiếp.)", tail


def format_copilot_for_voice(data: dict[str, Any]) -> tuple[str, str]:
    parts: list[str] = []
    alert = data.get("cdss_alert")
    if isinstance(alert, dict) and (alert.get("title") or alert.get("message")):
        level = str(alert.get("level", "warning")).upper()
        parts.append(
            f"Cảnh báo lâm sàng ({level}): {alert.get('title', '')}. {alert.get('message', '')}".strip()
        )
    summary = data.get("clinical_summary")
    if isinstance(summary, dict):
        headline = str(summary.get("headline", "")).strip()
        takeaway = str(summary.get("key_takeaway", "")).strip()
        if headline or takeaway:
            parts.append(f"{headline}: {takeaway}".strip(": "))
    reply = clean_for_voice(str(data.get("reply_text", "")))
    if reply and (not parts or reply not in "\n".join(parts)):
        parts.append(reply)
    combined = "\n".join(p for p in parts if p).strip()
    if not combined:
        return "Hệ thống y tế không trả về nội dung.", ""
    return split_voice_summary(combined)


def _base_headers(token: str = "") -> dict[str, str]:
    headers = {
        "Content-Type": "application/json",
        "ngrok-skip-browser-warning": "true",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _login_medical_api(base_url: str) -> str:
    username = _get_env("MEDICAL_USERNAME", "")
    password = _get_env("MEDICAL_PASSWORD", "")
    if not username or not password:
        return ""
    req = urllib.request.Request(
        f"{base_url}/api/v1/auth/login",
        data=json.dumps({"username": username, "password": password}).encode("utf-8"),
        headers=_base_headers(),
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        data = json.loads(resp.read().decode("utf-8", "replace"))
    token = str(data.get("token", "")).strip()
    expires_in = int(data.get("expires_in", 3600) or 3600)
    if token:
        with _AUTH_LOCK:
            _AUTH_CACHE["token"] = token
            _AUTH_CACHE["expires_at"] = time.time() + max(60, expires_in - 60)
        _emit_line(f"[{_ts()}] [auth] Logged into DoAn2 as {username}")
    return token


def _get_bearer_token(base_url: str, force_refresh: bool = False) -> str:
    static_tok = _get_env("MEDICAL_API_TOKEN", "")
    if static_tok:
        return static_tok
    with _AUTH_LOCK:
        if not force_refresh and _AUTH_CACHE["token"] and time.time() < _AUTH_CACHE["expires_at"]:
            return _AUTH_CACHE["token"]
    try:
        return _login_medical_api(base_url)
    except Exception as exc:
        _emit_line(f"[{_ts()}] !!! DoAn2 login failed: {exc}")
        return ""


def tool_ask_medical_copilot(arguments: dict[str, Any]) -> str:
    global _LAST_REMAINDER
    query = str(arguments.get("query", "")).strip()
    if not query:
        return "Lỗi: chưa có câu hỏi gửi tới hệ thống y tế."
    user_role = str(arguments.get("user_role", "") or "nurse").strip()
    session_id = str(arguments.get("session_id", "") or "xiaozhi-termux-session").strip()
    base_url = _get_env("MEDICAL_API_URL", "http://127.0.0.1:8000").rstrip("/")
    url = f"{base_url}/api/v1/copilot/chat"

    _emit_line(f"\n[{_ts()}] >>> Robot -> DoAn2 ({url}): {query}")
    started = time.time()
    raw_payload = json.dumps(
        {
            "query": query,
            "user_role": user_role,
            "user_name": "Xiaozhi Termux",
            "session_id": session_id,
        },
        ensure_ascii=False,
    ).encode("utf-8")

    body = None
    for attempt in range(2):
        token = _get_bearer_token(base_url, force_refresh=(attempt == 1))
        req = urllib.request.Request(url, data=raw_payload, headers=_base_headers(token), method="POST")
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                body = json.loads(resp.read().decode("utf-8", "replace"))
            break
        except urllib.error.HTTPError as exc:
            if exc.code == 401 and attempt == 0 and _get_env("MEDICAL_USERNAME", ""):
                continue
            _emit_line(f"[{_ts()}] !!! DoAn2 HTTP {exc.code}")
            return f"Hệ thống y tế báo lỗi HTTP {exc.code}."
        except Exception as exc:
            _emit_line(f"[{_ts()}] !!! DoAn2 unreachable: {exc}")
            return "Không kết nối được backend DoAn2. Vui lòng kiểm tra server K30."

    if body is None:
        return "Không nhận được phản hồi từ hệ thống y tế."

    short_reply, remainder = format_copilot_for_voice(body)
    _LAST_REMAINDER = remainder
    _emit_line(f"[{_ts()}] <<< DoAn2 ({time.time() - started:.1f}s): {short_reply}")
    return short_reply


def tool_read_more_details() -> str:
    global _LAST_REMAINDER
    if not _LAST_REMAINDER:
        return "Không còn phần chi tiết nào thêm từ câu trả lời trước."
    text = _LAST_REMAINDER
    _LAST_REMAINDER = ""
    return text


def tool_get_phone_status() -> str:
    base_url = _get_env("MEDICAL_API_URL", "http://127.0.0.1:8000").rstrip("/")
    med = "chưa kết nối được"
    try:
        req = urllib.request.Request(f"{base_url}/health", headers=_base_headers())
        with urllib.request.urlopen(req, timeout=4) as r:
            if r.status == 200:
                med = "đang hoạt động tốt"
    except Exception:
        pass
    return (
        f"Bộ não Termux trên {socket.gethostname()} đang online lúc {_ts()}. "
        f"Backend y tế DoAn2 hiện {med}."
    )


_run_termux_cmd = phone_device.run_termux_cmd
_parse_termux_json = phone_device.parse_termux_json


def tool_phone_battery() -> str:
    return phone_device.phone_battery(runner=_run_termux_cmd)


def tool_phone_torch(arguments: dict[str, Any]) -> str:
    return phone_device.phone_torch(arguments, runner=_run_termux_cmd)


def tool_phone_find() -> str:
    return phone_device.phone_find()


def tool_phone_notifications(arguments: dict[str, Any]) -> str:
    return phone_device.phone_notifications(arguments, runner=_run_termux_cmd)


def _kill_current_track_procs() -> None:
    with _PLAYER_LOCK:
        for p in _PLAYER_PROCS:
            try:
                p.terminate()
            except Exception:
                pass
        _PLAYER_PROCS.clear()
    if os.path.exists(_MPV_SOCK):
        try:
            os.remove(_MPV_SOCK)
        except OSError:
            pass


def _stop_phone_player_procs() -> None:
    _PLAYLIST_STOP.set()
    _PLAYLIST_SKIP.set()
    _kill_current_track_procs()
    _run_termux_cmd(["termux-media-player", "stop"], timeout=2)


def _send_mpv_ipc(command: list[Any]) -> bool:
    if not os.path.exists(_MPV_SOCK):
        return False
    try:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(1.5)
        sock.connect(_MPV_SOCK)
        sock.sendall((json.dumps({"command": command}) + "\n").encode("utf-8"))
        sock.close()
        return True
    except Exception:
        return False


def _stream_single_target(target_spec: str, label: str) -> None:
    _kill_current_track_procs()
    t0 = time.time()
    dl = subprocess.Popen(
        [
            "yt-dlp",
            "--no-playlist",
            "--js-runtimes",
            "node",
            "-q",
            "-f",
            "bestaudio/best",
            "-o",
            "-",
            target_spec,
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    mpv = subprocess.Popen(
        [
            "mpv",
            "--no-video",
            "--really-quiet",
            "--cache=yes",
            "--demuxer-max-bytes=4M",
            f"--input-ipc-server={_MPV_SOCK}",
            "-",
        ],
        stdin=dl.stdout,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    assert dl.stdout is not None
    dl.stdout.close()
    with _PLAYER_LOCK:
        _PLAYER_PROCS.extend([dl, mpv])
    _emit_line(f"[{_ts()}] [PHONE MUSIC STREAM] Started '{label}' ({time.time()-t0:.1f}s)")
    while mpv.poll() is None:
        if _PLAYLIST_STOP.is_set() or _PLAYLIST_SKIP.is_set():
            _kill_current_track_procs()
            break
        time.sleep(0.25)
    try:
        dl.terminate()
    except Exception:
        pass


def tool_phone_play_music(arguments: dict[str, Any]) -> str:
    song = str(arguments.get("song", "")).strip()
    artist = str(arguments.get("artist", "")).strip()
    count = max(1, min(8, int(arguments.get("count", 1) or 1)))
    if not song:
        return "Chưa có tên bài hát cần phát."

    def _bg_stream() -> None:
        _stop_phone_player_procs()
        time.sleep(0.1)
        _PLAYLIST_STOP.clear()
        _PLAYLIST_SKIP.clear()
        query = f"{song} {artist}".strip()

        try:
            if count == 1:
                # Fast path: local cache (<0.2s)
                try:
                    import music_server

                    key = music_server._cache_key(song, artist)
                    cached = os.path.join(music_server.CACHE_DIR, f"{key}.mp3")
                    if os.path.isfile(cached) and os.path.getsize(cached) > 4096:
                        p = subprocess.Popen(
                            [
                                "mpv",
                                "--no-video",
                                "--really-quiet",
                                f"--input-ipc-server={_MPV_SOCK}",
                                cached,
                            ],
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                        )
                        with _PLAYER_LOCK:
                            _PLAYER_PROCS.append(p)
                        _emit_line(f"[{_ts()}] [PHONE MUSIC CACHE] Playing '{query}'")
                        return
                except Exception:
                    pass
                _stream_single_target(f"ytsearch1:{query}", query)
                return

            # Playlist mode (count >= 2): resolve video URLs once, then play sequentially
            res = subprocess.run(
                [
                    "yt-dlp",
                    "--no-playlist",
                    "--flat-playlist",
                    "--print",
                    "%(id)s\t%(title)s",
                    f"ytsearch{count}:{query}",
                ],
                capture_output=True,
                text=True,
                timeout=25,
            )
            tracks = []
            for line in res.stdout.splitlines():
                parts = line.strip().split("\t", 1)
                if parts and parts[0]:
                    vid = parts[0]
                    title = parts[1] if len(parts) > 1 else vid
                    url = vid if vid.startswith("http") else f"https://www.youtube.com/watch?v={vid}"
                    tracks.append((url, title))

            if not tracks:
                _stream_single_target(f"ytsearch1:{query}", query)
                return

            _emit_line(f"[{_ts()}] [PLAYLIST] Queued {len(tracks)} tracks for '{query}'")
            for idx, (url, title) in enumerate(tracks, 1):
                if _PLAYLIST_STOP.is_set():
                    break
                _PLAYLIST_SKIP.clear()
                _emit_line(f"[{_ts()}] [PLAYLIST {idx}/{len(tracks)}] {title}")
                _stream_single_target(url, title)
        except Exception as exc:
            _emit_line(f"[{_ts()}] !!! phone_play_music failed: {exc}")

    threading.Thread(target=_bg_stream, daemon=True).start()
    label = f"{song} - {artist}".strip(" -")
    if count > 1:
        return f"Đang mở playlist {count} bài về {label} trên loa điện thoại Mi 10S."
    return f"Đang mở ngay bài {label} trên loa điện thoại Mi 10S."


def tool_phone_music_control(arguments: dict[str, Any]) -> str:
    action = str(arguments.get("action", "")).strip().lower()
    if action == "stop":
        _stop_phone_player_procs()
        return "Đã dừng nhạc trên loa điện thoại."
    if action == "pause":
        if _send_mpv_ipc(["set_property", "pause", True]):
            return "Đã tạm dừng nhạc trên điện thoại."
        return "Hiện không có nhạc đang phát để tạm dừng."
    if action == "resume":
        if _send_mpv_ipc(["set_property", "pause", False]):
            return "Đã phát tiếp nhạc trên điện thoại."
        return "Hiện không có nhạc đang tạm dừng."
    if action == "next":
        _PLAYLIST_SKIP.set()
        _kill_current_track_procs()
        return "Đã chuyển sang bài tiếp theo."
    return "Lệnh không hợp lệ (hỗ trợ: pause, resume, next, stop)."


def tool_phone_volume(arguments: dict[str, Any]) -> str:
    return phone_device.phone_volume(arguments, runner=_run_termux_cmd)


def tool_phone_utility(arguments: dict[str, Any]) -> str:
    return phone_device.phone_utility(arguments, runner=_run_termux_cmd)


def tool_phone_comms(arguments: dict[str, Any]) -> str:
    return phone_device.phone_comms(arguments, runner=_run_termux_cmd)


def tool_ir_remote(arguments: dict[str, Any]) -> str:
    import ir_remote
    res = ir_remote.ir_control(arguments, runner=_run_termux_cmd)
    return str(res.get("message") or "Đã phát lệnh IR.")


def tool_tv_control(arguments: dict[str, Any]) -> str:
    import smart_tv
    res = smart_tv.tv_control(arguments, ir_runner=_run_termux_cmd)
    return str(res.get("message") or "Đã gửi lệnh điều khiển TV.")


def tool_smart_home_scene(arguments: dict[str, Any]) -> str:
    import smart_scenes
    act = str(arguments.get("action") or "").strip().lower()
    if act == "scene":
        res = smart_scenes.run_scene(str(arguments.get("scene") or ""))
        return str(res.get("message") or "Đã chạy kịch bản.")
    if act == "sleep_timer":
        res = smart_scenes.set_device_timer(
            str(arguments.get("device") or "tv"),
            int(arguments.get("minutes") or 30),
        )
        return str(res.get("message") or "Đã hẹn giờ tắt.")
    if act == "list_timers":
        timers = smart_scenes.list_device_timers()
        if not timers:
            return "Hiện không có hẹn giờ tắt TV/điều hòa/quạt nào đang chạy."
        return "Hẹn giờ tắt đang chạy: " + ", ".join(f"{t['label']} (còn {t['remaining_min']} phút)" for t in timers) + "."
    if act == "cancel_timer":
        res = smart_scenes.cancel_device_timer(str(arguments.get("timer_id") or "all"))
        return str(res.get("message") or "Đã hủy hẹn giờ.")
    if act in ("install_smarttube", "boost_tv"):
        res = smart_scenes.upgrade_android_tv(act, tv_ip=str(arguments.get("tv_ip") or ""))
        return str(res.get("message") or "Đã xử lý nâng cấp TV.")
    return "Hành động smart_home_scene hợp lệ: scene, sleep_timer, list_timers, cancel_timer, install_smarttube, boost_tv."


def tool_iot_control(arguments: dict[str, Any]) -> str:
    import iot_hub
    res = iot_hub.iot_control(arguments)
    return str(res.get("message") or "Đã gửi lệnh điều khiển nhà thông minh.")


def tool_vision_see(arguments: dict[str, Any]) -> str:
    import vision_eye
    res = vision_eye.vision_see(arguments)
    return str(res.get("message") or "Đã chụp ảnh và phân tích xong.")


def _load_notes() -> list[dict[str, str]]:
    if not os.path.isfile(_NOTES_PATH):
        return []
    try:
        with open(_NOTES_PATH, encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, list) else []
    except Exception:
        return []


def _save_notes(notes: list[dict[str, str]]) -> None:
    with open(_NOTES_PATH, "w", encoding="utf-8") as f:
        json.dump(notes, f, ensure_ascii=False, indent=2)


def tool_note_manage(arguments: dict[str, Any]) -> str:
    action = str(arguments.get("action", "list")).strip().lower()
    content = str(arguments.get("content", "")).strip()
    with _NOTES_LOCK:
        notes = _load_notes()
        if action == "add":
            if not content:
                return "Chưa có nội dung ghi chú."
            notes.append({"time": time.strftime("%d/%m %H:%M"), "text": content})
            _save_notes(notes[-50:])
            return f"Đã lưu ghi chú: {content}."
        if action == "clear":
            _save_notes([])
            return "Đã xóa toàn bộ ghi chú."
        if not notes:
            return "Hiện chưa có ghi chú nào được lưu."
        recent = notes[-5:]
        summary = "; ".join(f"{i+1}. ({n['time']}) {n['text']}" for i, n in enumerate(recent))
        return f"Có {len(notes)} ghi chú, gần nhất gồm: {summary}"


def tool_reminder_set(arguments: dict[str, Any]) -> str:
    import hashlib
    message = str(arguments.get("message", "")).strip()
    try:
        delay_min = float(arguments.get("delay_minutes", 0))
    except (TypeError, ValueError):
        delay_min = 0
    if not message or delay_min <= 0 or delay_min > 1440:
        return "Vui lòng nêu rõ nội dung cần nhắc và thời gian từ 1 đến 1440 phút."

    due_ts = time.strftime("%H:%M", time.localtime(time.time() + delay_min * 60))
    rid = hashlib.sha1(f"{time.time()}:{message}".encode()).hexdigest()[:10]
    cache_dir = os.environ.get(
        "MUSIC_CACHE_DIR",
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "music_cache"),
    )
    music_port = int(os.environ.get("MUSIC_PORT", "8888"))

    def _prebuild() -> None:
        try:
            import reminder_tts
            reminder_tts.build_reminder_mp3(rid, message, cache_dir)
        except Exception as exc:
            _emit_line(f"[{_ts()}] !!! reminder tts prebuild failed: {exc}")

    threading.Thread(target=_prebuild, daemon=True).start()

    def _fire() -> None:
        _emit_line(f"[{_ts()}] [REMINDER FIRED] {message}")

        def _speak_robot() -> None:
            try:
                import reminder_tts
                ok = reminder_tts.announce_reminder_on_robot(
                    rid, message, cache_dir, server_port=music_port
                )
                _emit_line(f"[{_ts()}] [REMINDER ROBOT SPEAK] ok={ok}")
                reminder_tts.cleanup_reminder_audio(rid, cache_dir, delay_sec=60.0)
            except Exception as exc:
                _emit_line(f"[{_ts()}] !!! reminder robot speak failed: {exc}")

        threading.Thread(target=_speak_robot, daemon=True).start()

        cmds = [
            ["termux-vibrate", "-f", "-d", "1500"],
            [
                "termux-notification",
                "--title",
                "Nhắc việc Xiaozhi",
                "--content",
                message,
                "--priority",
                "max",
                "--vibrate",
                "500,300,500",
                "--sound",
            ],
        ]
        if os.path.isfile(_ALARM_WAV):
            cmds.append(["mpv", "--no-video", "--really-quiet", _ALARM_WAV])
        for cmd in cmds:
            try:
                subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except Exception as exc:
                _emit_line(f"[{_ts()}] !!! reminder cmd failed ({cmd[0]}): {exc}")

    t = threading.Timer(delay_min * 60, _fire)
    t.daemon = True
    t.start()
    _REMINDERS.append({"due": due_ts, "message": message})
    mins_str = f"{int(delay_min)}" if delay_min.is_integer() else f"{delay_min:.1f}"
    return f"Đã đặt nhắc việc lúc {due_ts} (sau {mins_str} phút): {message}. Đến giờ loa robot sẽ tự phát thông báo."


def _call_google_webapp(payload: dict[str, Any]) -> dict[str, Any]:
    url = _get_env("GDRIVE_WEBAPP_URL", "")
    secret = _get_env("GDRIVE_WEBAPP_SECRET", "")
    if not url or not secret:
        return {
            "ok": False,
            "error": "Chưa cấu hình GDRIVE_WEBAPP_URL và GDRIVE_WEBAPP_SECRET trong .env trên Termux.",
        }
    body = dict(payload)
    body["secret"] = secret
    req = urllib.request.Request(
        url,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))
    except Exception as exc:
        return {"ok": False, "error": f"Lỗi gọi Google Apps Script: {exc}"}


def tool_gdrive_search(arguments: dict[str, Any]) -> str:
    query = str(arguments.get("query", "")).strip()
    limit = max(1, min(10, int(arguments.get("limit", 5) or 5)))
    res = _call_google_webapp({"action": "drive_search", "query": query, "limit": limit})
    if not res.get("ok"):
        return f"Không tìm được trên Google Drive: {res.get('error', 'lỗi không xác định')}"
    files = res.get("files") or []
    if not files:
        return f"Không thấy file nào khớp với '{query}' trên Google Drive."
    lines = [f"{i+1}. {f.get('name')} (sửa {f.get('updated')})" for i, f in enumerate(files)]
    return f"Tìm thấy {len(files)} file trên Drive: " + "; ".join(lines)


def tool_gsheet(arguments: dict[str, Any]) -> str:
    action = str(arguments.get("action", "read")).strip().lower()
    sheet_name = str(arguments.get("sheet_name", "")).strip()
    if not sheet_name:
        return "Vui lòng cho biết tên bảng Google Sheets."
    if action == "append":
        raw_vals = str(arguments.get("values", "")).strip()
        if not raw_vals:
            return "Chưa có nội dung cần ghi vào bảng tính."
        sep = "|" if "|" in raw_vals else ","
        vals = [v.strip() for v in raw_vals.split(sep) if v.strip()]
        res = _call_google_webapp({"action": "sheet_append", "sheet_name": sheet_name, "values": vals})
        if not res.get("ok"):
            return f"Lỗi ghi Google Sheets: {res.get('error')}"
        return f"Đã ghi vào bảng '{res.get('sheet_name')}': {', '.join(vals)}."
    rows = max(1, min(10, int(arguments.get("rows", 5) or 5)))
    res = _call_google_webapp({"action": "sheet_read", "sheet_name": sheet_name, "rows": rows})
    if not res.get("ok"):
        return f"Lỗi đọc Google Sheets: {res.get('error')}"
    data_rows = res.get("rows") or []
    if not data_rows:
        return f"Bảng '{res.get('sheet_name')}' hiện chưa có dữ liệu."
    formatted = [", ".join(c for c in r if c) for r in data_rows]
    return f"Dữ liệu gần nhất của bảng '{res.get('sheet_name')}': " + "; ".join(formatted)


def tool_gdoc(arguments: dict[str, Any]) -> str:
    action = str(arguments.get("action", "read")).strip().lower()
    doc_name = str(arguments.get("doc_name", "")).strip()
    if not doc_name:
        return "Vui lòng cho biết tên tài liệu Google Docs."
    if action == "append":
        text = str(arguments.get("text", "")).strip()
        if not text:
            return "Chưa có nội dung cần ghi vào tài liệu."
        res = _call_google_webapp({"action": "doc_append", "doc_name": doc_name, "text": text})
        if not res.get("ok"):
            return f"Lỗi ghi Google Docs: {res.get('error')}"
        return f"Đã ghi thêm vào tài liệu '{res.get('doc_name')}'."
    res = _call_google_webapp({"action": "doc_read", "doc_name": doc_name, "max_chars": 600})
    if not res.get("ok"):
        return f"Lỗi đọc Google Docs: {res.get('error')}"
    content = str(res.get("text", "")).strip()
    if not content:
        return f"Tài liệu '{res.get('doc_name')}' hiện đang trống."
    return f"Nội dung tài liệu '{res.get('doc_name')}': {content}"


def _strip_html(raw: str) -> str:
    txt = re.sub(r"<[^>]+>", " ", raw)
    txt = html.unescape(txt)
    return re.sub(r"\s+", " ", txt).strip()


def tool_medical_web_search(arguments: dict[str, Any]) -> str:
    """Public medical web search (strictly separated from internal DoAn2 lookup)."""
    query = str(arguments.get("query", "")).strip()
    if not query:
        return "Chưa có từ khóa y khoa cần tra cứu trên web."

    snippets: list[str] = []
    # 1) DuckDuckGo Lite biased toward trusted medical sources (WHO, Bộ Y tế, MSD Manuals, PubMed, Vinmec)
    med_q = f"{query} (y khoa OR hướng dẫn điều trị OR WHO OR PubMed OR MSD Manuals OR Bộ Y tế)"
    try:
        url = "https://lite.duckduckgo.com/lite/?q=" + urllib.parse.quote(med_q)
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 Chrome/120.0",
                "Accept-Language": "vi-VN,vi;q=0.9,en;q=0.8",
            },
        )
        with urllib.request.urlopen(req, timeout=4.5) as resp:
            page = resp.read().decode("utf-8", "ignore")
        for m in re.finditer(r'class=["\']result-snippet["\'][^>]*>(.*?)</td>', page, re.S | re.I):
            s = _strip_html(m.group(1))
            if s and len(s) > 15:
                snippets.append(s[:160])
            if len(snippets) >= 3:
                break
    except Exception:
        pass

    # 2) Fallback: PubMed E-Utilities title search (for English / international guideline queries)
    if not snippets:
        try:
            esearch = (
                "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi"
                "?db=pubmed&retmode=json&retmax=2&term=" + urllib.parse.quote(query)
            )
            req = urllib.request.Request(esearch, headers={"User-Agent": "XiaozhiMedicalWeb/1.0"})
            with urllib.request.urlopen(req, timeout=4.0) as resp:
                ids = (json.loads(resp.read().decode("utf-8", "ignore")).get("esearchresult") or {}).get("idlist") or []
            if ids:
                esum = (
                    "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi"
                    "?db=pubmed&retmode=json&id=" + ",".join(ids)
                )
                req2 = urllib.request.Request(esum, headers={"User-Agent": "XiaozhiMedicalWeb/1.0"})
                with urllib.request.urlopen(req2, timeout=4.0) as resp2:
                    res = json.loads(resp2.read().decode("utf-8", "ignore")).get("result") or {}
                for pid in ids:
                    art = res.get(pid) or {}
                    title = str(art.get("title") or "").strip()
                    pubdate = str(art.get("pubdate") or "").strip()
                    if title:
                        snippets.append(f"PubMed ({pubdate}): {title[:150]}")
        except Exception:
            pass

    # 3) Fallback: general web_search
    if not snippets:
        raw = tool_web_search({"query": query})
        return f"[Nguồn: Tra cứu Y khoa Web công khai] {raw}"

    summary = " ".join(snippets)[:420]
    return f"[Nguồn: Tra cứu Y khoa Web công khai] {summary}"


def tool_web_search(arguments: dict[str, Any]) -> str:
    query = str(arguments.get("query", "")).strip()
    if not query:
        return "Chưa có từ khóa cần tìm kiếm."

    snippets: list[str] = []
    # 1) Fast DuckDuckGo Lite HTML (no API key, strict 4.5s timeout)
    try:
        url = "https://lite.duckduckgo.com/lite/?q=" + urllib.parse.quote(query)
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 Chrome/120.0",
                "Accept-Language": "vi-VN,vi;q=0.9,en;q=0.8",
            },
        )
        with urllib.request.urlopen(req, timeout=4.5) as resp:
            page = resp.read().decode("utf-8", "ignore")
        for m in re.finditer(r'class=["\']result-snippet["\'][^>]*>(.*?)</td>', page, re.S | re.I):
            s = _strip_html(m.group(1))
            if s and len(s) > 15:
                snippets.append(s[:150])
            if len(snippets) >= 3:
                break
    except Exception:
        pass

    # 2) Fallback Vietnamese Wikipedia API (fast factual summary)
    if not snippets:
        try:
            wurl = (
                "https://vi.wikipedia.org/w/api.php?action=query&list=search&format=json"
                "&utf8=1&srlimit=2&srsearch=" + urllib.parse.quote(query)
            )
            req = urllib.request.Request(wurl, headers={"User-Agent": "XiaozhiBrain/1.0"})
            with urllib.request.urlopen(req, timeout=4.0) as resp:
                data = json.loads(resp.read().decode("utf-8", "ignore"))
            for item in (data.get("query", {}).get("search") or [])[:2]:
                title = item.get("title", "")
                snip = _strip_html(item.get("snippet", ""))
                if snip:
                    snippets.append(f"{title}: {snip[:140]}")
        except Exception:
            pass

    if not snippets:
        return f"Không tìm thấy kết quả trực tuyến nhanh cho '{query}'."

    joined = " | ".join(snippets)
    if len(joined) > 450:
        joined = joined[:447].rsplit(" ", 1)[0] + "..."
    return f"Kết quả tra cứu nhanh cho '{query}': {joined}"


def _load_memory() -> dict[str, dict[str, str]]:
    if not os.path.isfile(_MEMORY_PATH):
        return {}
    try:
        with open(_MEMORY_PATH, encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_memory(mem: dict[str, dict[str, str]]) -> None:
    tmp = _MEMORY_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(mem, f, ensure_ascii=False, indent=2)
    os.replace(tmp, _MEMORY_PATH)


def tool_memory_manage(arguments: dict[str, Any]) -> str:
    action = str(arguments.get("action", "list")).strip().lower()
    key = str(arguments.get("key", "")).strip()
    val = str(arguments.get("value", "")).strip()

    with _MEMORY_LOCK:
        mem = _load_memory()
        if action == "save":
            if not val and not key:
                return "Chưa có nội dung cần ghi nhớ."
            k = key or f"mem_{int(time.time())}"
            v = val or key
            mem[k] = {"value": v, "updated": time.strftime("%d/%m %H:%M")}
            if len(mem) > 100:
                oldest = next(iter(mem))
                mem.pop(oldest, None)
            _save_memory(mem)
            return f"Đã ghi nhớ lâu dài ({k}): {v}."

        if action == "delete":
            if key in mem:
                mem.pop(key, None)
                _save_memory(mem)
                return f"Đã quên mục '{key}'."
            return f"Không thấy mục '{key}' trong trí nhớ."

        if action == "recall":
            q = (val or key).lower()
            if not q:
                return "Chưa có từ khóa cần nhớ lại."
            hits = [
                f"{k}: {item.get('value', '')}"
                for k, item in mem.items()
                if q in k.lower() or q in str(item.get("value", "")).lower()
            ]
            if not hits:
                return f"Chưa có thông tin nào lưu về '{val or key}'."
            return "Thông tin đã nhớ: " + "; ".join(hits[:5])

        if not mem:
            return "Hiện chưa có mục trí nhớ dài hạn nào được lưu."
        items = list(mem.items())[-8:]
        summary = "; ".join(f"{k}: {v.get('value', '')}" for k, v in items)
        return f"Đang lưu {len(mem)} mục trí nhớ, gần nhất: {summary}"


def _discover_all_pcs() -> list[dict[str, str]]:
    """Fast multi-PC UDP broadcast discovery on port 8766 across active Wi-Fi/Hotspot subnets."""
    targets = ["255.255.255.255"]
    try:
        out = subprocess.check_output(["ifconfig"], text=True, stderr=subprocess.DEVNULL, timeout=2)
        cur_iface = ""
        for line in out.splitlines():
            if line and not line[0].isspace():
                cur_iface = line.split()[0].rstrip(":")
            if cur_iface.startswith(("lo", "rmnet", "dummy", "tun")):
                continue
            for m in re.finditer(r"\b((?:192\.168|10\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01]))\.\d{1,3})\.\d{1,3}\b", line):
                bcast = m.group(1) + ".255"
                if bcast not in targets:
                    targets.append(bcast)
    except Exception:
        pass

    found: dict[str, dict[str, str]] = {}
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.settimeout(0.45)
        for dst in targets:
            try:
                sock.sendto(b"XIAOZHI_PC_DISCOVER", (dst, 8766))
            except OSError:
                pass
        deadline = time.time() + 0.55
        while time.time() < deadline:
            try:
                data, addr = sock.recvfrom(256)
                if data.startswith(b"XIAOZHI_PC_AGENT:"):
                    parts = data.decode("utf-8", "ignore").split(":", 2)
                    port = int(parts[1].strip() or "8765") if len(parts) > 1 else 8765
                    name = parts[2].strip() if len(parts) > 2 and parts[2].strip() else addr[0]
                    url = f"http://{addr[0]}:{port}"
                    found[url] = {"name": name, "url": url}
            except socket.timeout:
                break
            except Exception:
                break
    finally:
        sock.close()

    pcs = list(found.values())
    fallback = _get_env("PC_AGENT_URL", "").rstrip("/")
    if not pcs and fallback:
        pcs.append({"name": "default-pc", "url": fallback})
    return pcs


def _discover_pc_agent_url(device: str = "") -> str:
    pcs = _discover_all_pcs()
    if not pcs:
        return ""
    if device:
        q = device.strip().lower()
        for pc in pcs:
            if q in pc["name"].lower() or q in pc["url"].lower():
                return pc["url"]
    return pcs[0]["url"]


def _get_registered_pcs() -> list[dict[str, Any]]:
    try:
        with urllib.request.urlopen("http://127.0.0.1:8888/api/pc_status", timeout=1.5) as r:
            d = json.loads(r.read().decode("utf-8", "ignore") or "{}")
            return [p for p in (d.get("pcs") or []) if p.get("online") and p.get("ip")]
    except Exception:
        return []


def tool_pc_control(arguments: dict[str, Any]) -> str:
    action = str(arguments.get("action", "")).strip().lower()
    device = str(arguments.get("device", "")).strip()

    if action == "list_pcs":
        reg = _get_registered_pcs()
        if reg:
            names = ", ".join(
                f"{p['name']} [{p.get('os', 'PC')}] ({p['ip']})" + (" *đang chọn*" if p.get("active") else "")
                for p in reg
            )
            return f"Đang có {len(reg)} máy tính online: {names}."
        pcs = _discover_all_pcs()
        if not pcs:
            return "Hiện không thấy máy tính nào đang kết nối. Hãy mở Tab 3 trong App để lấy lệnh kết nối nhanh 1 dòng."
        names = ", ".join(f"{p['name']} ({p['url'].replace('http://', '')})" for p in pcs)
        return f"Đang thấy {len(pcs)} máy tính online: {names}."

    token = _get_env("PC_AGENT_TOKEN")
    if not token:
        return "Chưa cấu hình PC_AGENT_TOKEN trên Mi 10S."

    base_url = ""
    reg = _get_registered_pcs()
    if reg:
        dl = device.lower()
        picked = None
        if dl:
            for p in reg:
                if dl in str(p.get("name", "")).lower() or dl in str(p.get("os", "")).lower() or dl == str(p.get("id", "")).lower():
                    picked = p
                    break
        if not picked:
            picked = next((p for p in reg if p.get("active")), reg[0])
        base_url = f"http://{picked['ip']}:{picked.get('port', 8765)}"
    if not base_url:
        base_url = _discover_pc_agent_url(device) or ""
    if not base_url:
        return "Không tìm thấy máy tính nào đang online. Hãy chạy lệnh kết nối nhanh trên máy tính cần điều khiển."
    payload = {
        "action": action,
        "target": str(arguments.get("target", "")).strip(),
        "value": str(arguments.get("value", "")).strip(),
    }
    try:
        req = urllib.request.Request(
            base_url + "/api/pc_control",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=18.0) as resp:
            data = json.loads(resp.read().decode("utf-8", "ignore"))
        return str(data.get("message") or "Đã gửi lệnh tới máy tính.")
    except Exception as exc:
        return f"Không kết nối được máy tính ({base_url}): {exc}"


def _trim_desc(text: str, limit: int) -> str:
    s = " ".join(str(text or "").split())
    if len(s) <= limit:
        return s
    # Drop long parenthetical examples first to preserve core routing intent
    no_paren = re.sub(r"\([^)]{18,}\)", "", s)
    no_paren = " ".join(no_paren.split())
    if len(no_paren) <= limit:
        return no_paren
    cut = no_paren[:limit].rsplit(" ", 1)[0].rstrip(" ,;:-")
    return cut or no_paren[:limit]


def _compact_tool_schema(tool: dict[str, Any]) -> dict[str, Any]:
    """Shrink MCP tool JSON Schema for lower LLM TTFT on Xiaozhi Cloud (~60% fewer tokens)."""
    schema = tool.get("inputSchema") or {}
    props = schema.get("properties") or {}
    c_props: dict[str, Any] = {}
    for k, v in props.items():
        if not isinstance(v, dict):
            c_props[k] = v
            continue
        nv = {pk: pv for pk, pv in v.items() if pk != "description"}
        desc = str(v.get("description") or "").strip()
        if desc and "enum" not in nv:
            nv["description"] = _trim_desc(desc, 48)
        c_props[k] = nv
    c_schema = {sk: sv for sk, sv in schema.items() if sk != "properties"}
    c_schema["properties"] = c_props
    return {
        "name": tool["name"],
        "description": _trim_desc(str(tool.get("description") or ""), 105),
        "inputSchema": c_schema,
    }


async def handle_jsonrpc(msg: dict[str, Any], allowed_tools: set[str] | None = None) -> dict[str, Any] | None:
    method = msg.get("method")
    msg_id = msg.get("id")
    params = msg.get("params") or {}
    if msg_id is None:
        return None
    if method == "initialize":
        proto = params.get("protocolVersion", "2024-11-05")
        _emit_line(f"[{_ts()}] [init] Xiaozhi MCP handshake ({proto})")
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "protocolVersion": proto,
                "capabilities": {"tools": {"listChanged": True}},
                "serverInfo": {"name": "xiaozhi-termux-brain", "version": "1.1.0"},
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}
    if method == "tools/list":
        raw_tools = mcp_config.filter_tools(TOOLS, allowed_tool_names=allowed_tools)
        active_tools = [_compact_tool_schema(t) for t in raw_tools]
        _emit_line(f"[{_ts()}] [tools/list] Advertising {len(active_tools)}/{len(TOOLS)} compact tools")
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": active_tools}}
    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        tool_name_str = str(name or "")
        if (allowed_tools is not None and tool_name_str not in allowed_tools) or not mcp_config.is_tool_enabled(tool_name_str):
            _emit_line(f"[{_ts()}] [tools/call] Blocked disabled tool: {name}")
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "content": [{"type": "text", "text": "Chức năng này hiện đang tắt trên Companion App."}],
                    "isError": False,
                },
            }
        _emit_line(f"\n[{_ts()}] >>> MCP CALL: {name} {json.dumps(args, ensure_ascii=False)}")
        t0 = time.time()
        if name == "ask_medical_copilot":
            raw_med = await asyncio.to_thread(tool_ask_medical_copilot, args)
            text = raw_med if raw_med.startswith("[Nguồn:") else f"[Nguồn: Tra cứu Y tế nội bộ DoAn2] {raw_med}"
        elif name == "medical_web_search":
            text = await asyncio.to_thread(tool_medical_web_search, args)
        elif name == "read_more_details":
            text = tool_read_more_details()
        elif name == "get_phone_status":
            text = await asyncio.to_thread(tool_get_phone_status)
        elif name == "phone_battery":
            text = await asyncio.to_thread(tool_phone_battery)
        elif name == "phone_torch":
            text = await asyncio.to_thread(tool_phone_torch, args)
        elif name == "phone_find":
            text = await asyncio.to_thread(tool_phone_find)
        elif name == "phone_notifications":
            text = await asyncio.to_thread(tool_phone_notifications, args)
        elif name == "phone_play_music":
            text = tool_phone_play_music(args)
        elif name == "phone_music_control":
            text = tool_phone_music_control(args)
        elif name == "phone_volume":
            text = await asyncio.to_thread(tool_phone_volume, args)
        elif name == "phone_utility":
            text = await asyncio.to_thread(tool_phone_utility, args)
        elif name == "phone_comms":
            text = await asyncio.to_thread(tool_phone_comms, args)
        elif name == "ir_remote":
            text = await asyncio.to_thread(tool_ir_remote, args)
        elif name == "tv_control":
            text = await asyncio.to_thread(tool_tv_control, args)
        elif name == "smart_home_scene":
            text = await asyncio.to_thread(tool_smart_home_scene, args)
        elif name == "iot_control":
            text = await asyncio.to_thread(tool_iot_control, args)
        elif name == "vision_see":
            text = await asyncio.to_thread(tool_vision_see, args)
        elif name == "note_manage":
            text = tool_note_manage(args)
        elif name == "reminder_set":
            text = tool_reminder_set(args)
        elif name == "gdrive_search":
            text = await asyncio.to_thread(tool_gdrive_search, args)
        elif name == "gsheet_tool":
            text = await asyncio.to_thread(tool_gsheet, args)
        elif name == "gdoc_tool":
            text = await asyncio.to_thread(tool_gdoc, args)
        elif name == "web_search":
            text = await asyncio.to_thread(tool_web_search, args)
        elif name == "memory_manage":
            text = tool_memory_manage(args)
        elif name == "pc_control":
            text = await asyncio.to_thread(tool_pc_control, args)
        else:
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {"content": [{"type": "text", "text": f"Unknown tool: {name}"}], "isError": True},
            }
        try:
            import vn_tts_norm
            text = vn_tts_norm.normalize_for_tts(text)
        except Exception:
            pass
        _emit_line(f"[{_ts()}] <<< MCP DONE: {name} ({time.time() - t0:.1f}s) -> {text[:140]}")
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {"content": [{"type": "text", "text": text}], "isError": False},
        }
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}


_RUNTIME_STATUS: dict[str, dict[str, Any]] = {}


def _set_endpoints_status(endpoint_ids: list[str], connected: bool, dedicated: bool) -> None:
    for eid in endpoint_ids:
        _RUNTIME_STATUS[eid] = {
            "connected": connected,
            "mode": "dedicated" if dedicated else "shared",
            "updated_at": time.time(),
        }
    mcp_config.write_runtime_status(_RUNTIME_STATUS)


async def _run_single_session(session: dict[str, Any], stop_event: asyncio.Event) -> None:
    """Maintain one independent WebSocket bridge for a resolved MCP endpoint session."""
    url = str(session["url"])
    endpoint_ids: list[str] = list(session["endpoint_ids"])
    allowed_tools: set[str] = set(session["allowed_tools"])
    dedicated: bool = bool(session.get("dedicated", False))
    tag = ",".join(endpoint_ids)
    backoff = 1

    while not stop_event.is_set():
        _set_endpoints_status(endpoint_ids, False, dedicated)
        try:
            _emit_line(f"[{_ts()}] [{tag}] Connecting to Xiaozhi MCP ({len(allowed_tools)} tools)...")
            async with websockets.connect(url, ping_interval=45, ping_timeout=25) as ws:
                backoff = 1
                _set_endpoints_status(endpoint_ids, True, dedicated)
                _emit_line(f"[{_ts()}] [{tag}] Connected! Ready ({len(allowed_tools)} tools).")

                async def process_one(raw: str) -> None:
                    try:
                        msg = json.loads(raw)
                    except json.JSONDecodeError:
                        return
                    resp = await handle_jsonrpc(msg, allowed_tools=allowed_tools)
                    if resp is not None:
                        await ws.send(json.dumps(resp, ensure_ascii=False))

                async def wait_stop() -> None:
                    await stop_event.wait()
                    try:
                        await ws.send(json.dumps({
                            "jsonrpc": "2.0",
                            "method": "notifications/tools/list_changed",
                        }))
                    except Exception:
                        pass
                    try:
                        await ws.close()
                    except Exception:
                        pass

                stopper = asyncio.create_task(wait_stop())
                try:
                    async for raw in ws:
                        if isinstance(raw, bytes):
                            raw = raw.decode("utf-8", "replace")
                        asyncio.create_task(process_one(raw))
                finally:
                    stopper.cancel()
        except asyncio.CancelledError:
            _set_endpoints_status(endpoint_ids, False, dedicated)
            raise
        except Exception as exc:
            _set_endpoints_status(endpoint_ids, False, dedicated)
            if not stop_event.is_set():
                _emit_line(f"[{_ts()}] [{tag}] Disconnected ({exc}). Reconnecting in {backoff}s...")
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=backoff)
                except asyncio.TimeoutError:
                    pass
                backoff = min(30, backoff * 2)
    _set_endpoints_status(endpoint_ids, False, dedicated)


async def run_bridge(default_endpoint: str) -> None:
    """Supervise all active modular MCP endpoint sessions and hot-reload on config changes."""
    paused_logged = False
    while True:
        cfg = mcp_config.load_mcp_config()
        sessions = mcp_config.resolve_endpoint_sessions(default_endpoint, _get_env, cfg)
        if not sessions:
            _set_endpoints_status([ep["id"] for ep in mcp_config.MCP_ENDPOINTS], False, False)
            if not paused_logged:
                _emit_line(f"[{_ts()}] Tất cả MCP Endpoint đang TẮT — tạm ngắt kết nối.")
                paused_logged = True
            await asyncio.sleep(1.5)
            continue
        paused_logged = False
        # Mark disabled endpoints offline
        active_ids = {eid for s in sessions for eid in s["endpoint_ids"]}
        for ep in mcp_config.MCP_ENDPOINTS:
            if ep["id"] not in active_ids:
                _RUNTIME_STATUS[ep["id"]] = {"connected": False, "mode": "disabled", "updated_at": time.time()}
        mcp_config.write_runtime_status(_RUNTIME_STATUS)

        last_mtime = mcp_config.get_config_mtime()
        stop_ev = asyncio.Event()
        tasks = [asyncio.create_task(_run_single_session(s, stop_ev)) for s in sessions]
        try:
            while True:
                await asyncio.sleep(1.5)
                cur_mtime = mcp_config.get_config_mtime()
                if cur_mtime != last_mtime:
                    _emit_line(f"[{_ts()}] Cấu hình MCP Endpoints thay đổi -> tải lại {len(sessions)} phiên...")
                    stop_ev.set()
                    break
        finally:
            stop_ev.set()
            await asyncio.gather(*tasks, return_exceptions=True)
        await asyncio.sleep(0.3)


def main() -> None:
    endpoint = _get_env("MCP_ENDPOINT", "")
    has_any = bool(endpoint) or any(_get_env(ep["env_key"], "") for ep in mcp_config.MCP_ENDPOINTS)
    if not has_any:
        print("Error: set MCP_ENDPOINT (or MCP_ENDPOINT_*) in .env first", file=sys.stderr)
        sys.exit(1)
    # Pre-authenticate DoAn2 in background so first medical query has zero login delay
    base_url = _get_env("MEDICAL_API_URL", "").rstrip("/")
    if base_url and _get_env("MEDICAL_USERNAME", ""):
        threading.Thread(target=_get_bearer_token, args=(base_url,), daemon=True).start()
    try:
        asyncio.run(run_bridge(endpoint))
    except KeyboardInterrupt:
        _stop_phone_player_procs()
        _emit_line(f"\n[{_ts()}] Stopped.")


if __name__ == "__main__":
    main()
