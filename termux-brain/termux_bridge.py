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
        "description": "Hỏi hệ thống y tế DoAn2 về thuốc, liều dùng, tương tác DDI, tồn kho, BHYT.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Câu hỏi y tế."},
                "user_role": {"type": "string", "description": "nurse/doctor/pharmacist."},
                "session_id": {"type": "string", "description": "Mã phiên (tùy chọn)."},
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
        "description": "Xem % pin, trạng thái sạc và nhiệt độ điện thoại Mi 10S.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "phone_torch",
        "description": "Bật/tắt đèn pin điện thoại Mi 10S.",
        "inputSchema": {
            "type": "object",
            "properties": {"on": {"type": "boolean", "description": "true=bật, false=tắt."}},
            "required": ["on"],
        },
    },
    {
        "name": "phone_find",
        "description": "Rung và phát tiếng để tìm điện thoại Mi 10S.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "phone_notifications",
        "description": "Đọc các thông báo mới trên điện thoại Mi 10S (có thể lọc theo ứng dụng như zalo, messenger, gmail).",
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
        "description": "CHỈ dùng khi người dùng nói rõ phát nhạc trên LOA ĐIỆN THOẠI / Mi 10S. Nếu chỉ nói 'mở bài ...' hoặc 'phát nhạc' bình thường thì KHÔNG gọi tool này (hãy dùng self.music.play_song của robot).",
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
        "description": "CHỈ dùng để điều khiển nhạc đang phát trên loa điện thoại Mi 10S (pause, resume, next, stop).",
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
        "description": "Chỉnh âm lượng điện thoại Mi 10S theo phần trăm (0 đến 100) cho từng kênh: music (nhạc, mặc định), ring (chuông), alarm (báo thức), notification (thông báo), call (cuộc gọi).",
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
        "description": "Tiện ích điều khiển điện thoại Mi 10S tự động 100% (không popup): xem sức khỏe máy/RAM/bộ nhớ/Bluetooth (device_health), bật/tắt chế độ im lặng (silent_mode), gửi thông báo có nút mở link (send_notification), hiện thông báo nhanh (toast), chép text/link vào clipboard điện thoại (copy_clipboard), rung nhẹ (vibrate).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "description": "device_health, silent_mode, send_notification, toast, copy_clipboard, hoặc vibrate.",
                },
                "target": {"type": "string", "description": "Cho silent_mode: silent (im lặng), normal (bình thường), loud (chuông to)."},
                "title": {"type": "string", "description": "Tiêu đề thông báo (cho send_notification)."},
                "text": {"type": "string", "description": "Nội dung văn bản (cho send_notification, toast, copy_clipboard)."},
                "url": {"type": "string", "description": "Đường dẫn web tùy chọn để gắn nút mở nhanh (cho send_notification)."},
                "duration_ms": {"type": "integer", "description": "Thời gian rung tính bằng ms (100-2000, cho vibrate)."},
            },
            "required": ["action"],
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
        "description": "CHỈ gọi khi cần tra cứu thông tin thời gian thực hoặc kiến thức mới (thời tiết, tin tức, giá vàng, tỷ giá, sự kiện mới). KHÔNG gọi khi hỏi thuốc/y tế (dùng ask_medical_copilot) hoặc trò chuyện bình thường.",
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
        "description": "CHỈ dùng khi người dùng ra lệnh điều khiển MÁY TÍNH / LAPTOP (hỗ trợ nhiều máy Linux): xem máy online (list_pcs), trạng thái (status), phát thẳng video/nhạc YouTube (play_youtube), mở app/web (open), đóng app (close_app), mở tệp (open_file), tìm Google (web_search), copy vào clipboard (clipboard), đọc đoạn vừa Ctrl+C trên máy tính để dịch/giải thích/tóm tắt (read_clipboard), chỉnh độ sáng màn hình (brightness: 5-100/up/down), chế độ tập trung (focus_mode: on/off), gửi thông báo (notify), âm lượng (volume), media (media), nguồn (power), tìm tệp (find_file).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "description": "list_pcs, status, play_youtube, open, close_app, open_file, web_search, clipboard, read_clipboard, brightness, focus_mode, notify, volume, media, power, hoặc find_file."},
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


def _run_termux_cmd(cmd: list[str], timeout: int = 3) -> tuple[int, str]:
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return res.returncode, (res.stdout or res.stderr).strip()
    except subprocess.TimeoutExpired:
        return -2, "Termux:API không phản hồi trong 3 giây (cần bật Tự khởi chạy + Không hạn chế pin cho app Termux:API trên Xiaomi)."
    except FileNotFoundError:
        return -1, "Chưa cài gói termux-api trong Termux (chạy: pkg install termux-api)."
    except Exception as exc:
        return -1, str(exc)


def _parse_termux_json(raw: str) -> Any:
    """Parse JSON from Termux:API output, stripping any leading non-JSON warnings."""
    s = (raw or "").strip()
    if not s:
        raise ValueError("Empty Termux:API output")
    starts = [i for i in (s.find("{"), s.find("[")) if i != -1]
    if starts:
        s = s[min(starts):]
    return json.loads(s)


def _get_phone_volumes() -> dict[str, tuple[int, int]]:
    """Return {stream: (volume, max_volume)} from termux-volume."""
    rc, out = _run_termux_cmd(["termux-volume"], timeout=3)
    if rc != 0:
        return {}
    try:
        items = _parse_termux_json(out)
        result: dict[str, tuple[int, int]] = {}
        if isinstance(items, list):
            for it in items:
                st = str(it.get("stream", "")).strip().lower()
                if st:
                    result[st] = (int(it.get("volume", 0) or 0), int(it.get("max_volume", 15) or 15))
        return result
    except Exception:
        return {}


def _get_local_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except Exception:
        return "không rõ"


def tool_phone_battery() -> str:
    rc, out = _run_termux_cmd(["termux-battery-status"])
    if rc != 0:
        return f"Không đọc được pin điện thoại: {out}"
    try:
        d = _parse_termux_json(out)
        pct = d.get("percentage", "?")
        st = d.get("status", "")
        temp = d.get("temperature", "")
        st_vi = {"CHARGING": "đang sạc", "FULL": "đã đầy", "DISCHARGING": "đang dùng pin"}.get(st, st)
        return f"Điện thoại Mi 10S hiện còn {pct}% pin ({st_vi}), nhiệt độ {temp} độ C."
    except Exception:
        return f"Trạng thái pin: {out}"


def tool_phone_torch(arguments: dict[str, Any]) -> str:
    on = bool(arguments.get("on", True))
    rc, out = _run_termux_cmd(["termux-torch", "on" if on else "off"])
    if rc != 0:
        return f"Không điều khiển được đèn pin: {out}"
    return "Đã bật đèn pin trên điện thoại." if on else "Đã tắt đèn pin trên điện thoại."


def tool_phone_find() -> str:
    try:
        subprocess.Popen(["termux-vibrate", "-f", "-d", "1500"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if os.path.isfile(_ALARM_WAV):
            subprocess.Popen(
                ["mpv", "--no-video", "--really-quiet", "--loop=2", _ALARM_WAV],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        return "Đang rung và phát chuông tìm điện thoại Mi 10S."
    except Exception as exc:
        return f"Không tìm được điện thoại: {exc}"


def tool_phone_notifications(arguments: dict[str, Any]) -> str:
    limit = max(1, min(10, int(arguments.get("limit", 5) or 5)))
    app_filter = str(arguments.get("app", "") or "").strip().lower()
    rc, out = _run_termux_cmd(["termux-notification-list"], timeout=10)
    if rc != 0:
        return f"Không đọc được thông báo (cần cấp quyền Notification Access cho Termux:API): {out}"
    try:
        items = _parse_termux_json(out)
        if not isinstance(items, list) or not items:
            return "Hiện không có thông báo mới nào trên điện thoại."
        lines = []
        seen: set[str] = set()
        for it in items:
            pkg = str(it.get("packageName", "")).strip()
            title = str(it.get("title", "")).strip()
            content = str(it.get("content", "")).strip()
            if not title and not content:
                continue
            haystack = f"{pkg} {title} {content}".lower()
            # Skip Termux/Termux:API internal & error notifications unless specifically asked
            if not app_filter and (
                pkg.lower() in ("com.termux", "com.termux.api")
                or "termux:api error" in haystack
            ):
                continue
            if app_filter and app_filter not in haystack:
                continue
            app_short = pkg.split(".")[-1] if pkg else ""
            prefix = f"[{app_short}] " if app_short and app_short.lower() not in title.lower() else ""
            entry = f"{prefix}{title}: {content}".strip(": ")
            if entry in seen:
                continue
            seen.add(entry)
            lines.append(entry)
            if len(lines) >= limit:
                break
        if not lines:
            if app_filter:
                return f"Không có thông báo mới nào từ '{app_filter}' trên điện thoại."
            return "Hiện không có thông báo mới nào trên điện thoại."
        header = f"Thông báo từ {app_filter} trên điện thoại: " if app_filter else "Thông báo mới trên điện thoại: "
        return header + "; ".join(lines)
    except Exception as exc:
        return f"Lỗi đọc thông báo: {exc}"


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


_STREAM_NAMES_VI = {
    "music": "nhạc",
    "ring": "chuông cuộc gọi",
    "alarm": "báo thức",
    "notification": "thông báo",
    "call": "cuộc gọi",
}


def tool_phone_volume(arguments: dict[str, Any]) -> str:
    pct = max(0, min(100, int(arguments.get("percent", 70) or 0)))
    stream = str(arguments.get("stream", "music") or "music").strip().lower()
    if stream not in _STREAM_NAMES_VI:
        stream = "music"
    vols = _get_phone_volumes()
    max_vol = vols.get(stream, (0, 15))[1]
    level = round(pct * max_vol / 100)
    rc2, out2 = _run_termux_cmd(["termux-volume", stream, str(level)], timeout=3)
    if rc2 != 0:
        return f"Không chỉnh được âm lượng điện thoại: {out2}"
    label = _STREAM_NAMES_VI[stream]
    return f"Đã đặt âm lượng {label} điện thoại Mi 10S ở mức {pct}% ({level}/{max_vol})."


def tool_phone_utility(arguments: dict[str, Any]) -> str:
    action = str(arguments.get("action", "") or "").strip().lower()
    target = str(arguments.get("target", "") or "").strip().lower()
    title = str(arguments.get("title", "") or "").strip()
    text = str(arguments.get("text", "") or "").strip()
    url = str(arguments.get("url", "") or "").strip()

    if action == "device_health":
        parts = []
        # Battery
        rc_b, out_b = _run_termux_cmd(["termux-battery-status"], timeout=3)
        if rc_b == 0:
            try:
                b = _parse_termux_json(out_b)
                st_vi = {"CHARGING": "đang sạc", "FULL": "đầy", "DISCHARGING": "đang xả"}.get(b.get("status", ""), "")
                parts.append(f"Pin {b.get('percentage', '?')}% ({st_vi}, {b.get('temperature', '?')}°C)")
            except Exception:
                pass
        # RAM from /proc/meminfo
        try:
            mem = {}
            with open("/proc/meminfo", encoding="utf-8") as f:
                for line in f:
                    k, v = line.split(":", 1)
                    mem[k.strip()] = int(v.strip().split()[0])
            tot_gb = mem.get("MemTotal", 0) / (1024 * 1024)
            avail_gb = mem.get("MemAvailable", 0) / (1024 * 1024)
            if tot_gb > 0:
                parts.append(f"RAM trống {avail_gb:.1f}/{tot_gb:.1f} GB")
        except Exception:
            pass
        # Storage
        try:
            st_path = "/data" if os.path.exists("/data") else "/"
            du = shutil.disk_usage(st_path)
            free_gb = du.free / (1024 ** 3)
            tot_gb = du.total / (1024 ** 3)
            parts.append(f"Bộ nhớ trống {free_gb:.1f}/{tot_gb:.1f} GB")
        except Exception:
            pass
        # Audio output (Bluetooth / Headset)
        rc_a, out_a = _run_termux_cmd(["termux-audio-info"], timeout=3)
        if rc_a == 0:
            try:
                au = _parse_termux_json(out_a)
                if au.get("BLUETOOTH_A2DP_IS_ON"):
                    parts.append("Đang kết nối tai nghe/loa Bluetooth")
                elif au.get("WIREDHEADSET_IS_CONNECTED"):
                    parts.append("Đang cắm tai nghe dây")
                else:
                    parts.append("Đang dùng loa ngoài")
            except Exception:
                pass
        # Volumes
        vols = _get_phone_volumes()
        if vols:
            m_v, m_max = vols.get("music", (0, 15))
            r_v, r_max = vols.get("ring", (0, 15))
            m_pct = round(m_v * 100 / m_max) if m_max else 0
            r_pct = round(r_v * 100 / r_max) if r_max else 0
            parts.append(f"Âm lượng nhạc {m_pct}%, chuông {r_pct}%")
        parts.append(f"IP {_get_local_ip()}")
        return "Tình trạng Mi 10S: " + " | ".join(parts) + "."

    if action == "silent_mode":
        mode = target or "silent"
        vols = _get_phone_volumes()
        ring_max = vols.get("ring", (0, 15))[1]
        notif_max = vols.get("notification", (0, 15))[1]
        if mode in ("silent", "mute", "off", "im_lang"):
            r_lvl, n_lvl, label = 0, 0, "im lặng (tắt chuông và thông báo)"
        elif mode in ("loud", "max", "to"):
            r_lvl, n_lvl, label = ring_max, notif_max, "chuông to tối đa (100%)"
        else:
            r_lvl, n_lvl, label = round(ring_max * 0.7), round(notif_max * 0.7), "bình thường (chuông 70%)"
        rc1, out1 = _run_termux_cmd(["termux-volume", "ring", str(r_lvl)], timeout=3)
        rc2, out2 = _run_termux_cmd(["termux-volume", "notification", str(n_lvl)], timeout=3)
        if rc1 != 0 or rc2 != 0:
            return f"Không đổi được chế độ chuông điện thoại: {out1 or out2}"
        return f"Đã chuyển điện thoại Mi 10S sang chế độ {label}."

    if action == "send_notification":
        if not text and not title:
            return "Thiếu nội dung thông báo cần gửi lên điện thoại."
        notif_title = title or "Xiaozhi"
        notif_text = text or title
        nid = f"xz_{int(time.time()) % 100000}"
        cmd = ["termux-notification", "--id", nid, "--title", notif_title, "--content", notif_text]
        if url and (url.startswith("http://") or url.startswith("https://")):
            safe_url = shlex.quote(url)
            cmd += ["--action", f"termux-open-url {safe_url}", "--button1", "Mở link", "--button1-action", f"termux-open-url {safe_url}"]
        rc, out = _run_termux_cmd(cmd, timeout=4)
        if rc != 0:
            return f"Không gửi được thông báo lên điện thoại: {out}"
        return f"Đã gửi thông báo '{notif_title}' lên màn hình điện thoại Mi 10S."

    if action == "toast":
        if not text:
            return "Thiếu nội dung để hiện toast trên điện thoại."
        rc, out = _run_termux_cmd(["termux-toast", "-s", text[:180]], timeout=3)
        if rc != 0:
            return f"Không hiện được toast trên điện thoại: {out}"
        return f"Đã hiện thông báo nhanh trên màn hình Mi 10S: {text[:80]}"

    if action == "copy_clipboard":
        if not text:
            return "Thiếu nội dung cần chép vào clipboard điện thoại."
        rc, out = _run_termux_cmd(["termux-clipboard-set", text[:2000]], timeout=3)
        if rc != 0:
            return f"Không chép được vào clipboard điện thoại: {out}"
        return f"Đã chép vào bộ nhớ tạm điện thoại Mi 10S ({len(text[:2000])} ký tự), bạn chỉ cần nhấn Dán."

    if action == "vibrate":
        try:
            dur = max(100, min(2000, int(arguments.get("duration_ms", 400) or 400)))
        except Exception:
            dur = 400
        rc, out = _run_termux_cmd(["termux-vibrate", "-f", "-d", str(dur)], timeout=3)
        if rc != 0:
            return f"Không rung được điện thoại: {out}"
        return f"Đã rung điện thoại Mi 10S ({dur}ms)."

    return "Hành động phone_utility không hợp lệ. Hỗ trợ: device_health, silent_mode, send_notification, toast, copy_clipboard, vibrate."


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
    message = str(arguments.get("message", "")).strip()
    try:
        delay_min = float(arguments.get("delay_minutes", 0))
    except (TypeError, ValueError):
        delay_min = 0
    if not message or delay_min <= 0 or delay_min > 1440:
        return "Vui lòng nêu rõ nội dung cần nhắc và thời gian từ 1 đến 1440 phút."

    due_ts = time.strftime("%H:%M", time.localtime(time.time() + delay_min * 60))

    def _fire() -> None:
        _emit_line(f"[{_ts()}] [REMINDER FIRED] {message}")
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
    return f"Đã đặt nhắc việc lúc {due_ts} (sau {mins_str} phút): {message}."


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


def tool_pc_control(arguments: dict[str, Any]) -> str:
    action = str(arguments.get("action", "")).strip().lower()
    device = str(arguments.get("device", "")).strip()

    if action == "list_pcs":
        pcs = _discover_all_pcs()
        if not pcs:
            return "Hiện không thấy máy tính nào đang chạy Xiaozhi PC Agent trên mạng."
        names = ", ".join(f"{p['name']} ({p['url'].replace('http://', '')})" for p in pcs)
        return f"Đang thấy {len(pcs)} máy tính online: {names}."

    token = _get_env("PC_AGENT_TOKEN")
    if not token:
        return "Chưa cấu hình PC_AGENT_TOKEN trên Mi 10S."
    base_url = _discover_pc_agent_url(device)
    if not base_url:
        return "Không tìm thấy máy tính đang bật trên mạng Wi-Fi hiện tại."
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


async def handle_jsonrpc(msg: dict[str, Any]) -> dict[str, Any] | None:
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
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "xiaozhi-termux-brain", "version": "1.0.0"},
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}
    if method == "tools/list":
        _emit_line(f"[{_ts()}] [tools/list] Advertising {len(TOOLS)} tools")
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        _emit_line(f"\n[{_ts()}] >>> MCP CALL: {name} {json.dumps(args, ensure_ascii=False)}")
        t0 = time.time()
        if name == "ask_medical_copilot":
            text = await asyncio.to_thread(tool_ask_medical_copilot, args)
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
        _emit_line(f"[{_ts()}] <<< MCP DONE: {name} ({time.time() - t0:.1f}s) -> {text[:140]}")
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {"content": [{"type": "text", "text": text}], "isError": False},
        }
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}


async def run_bridge(endpoint: str) -> None:
    backoff = 1
    while True:
        try:
            _emit_line(f"[{_ts()}] Connecting to Xiaozhi MCP...")
            async with websockets.connect(endpoint, ping_interval=20, ping_timeout=20) as ws:
                backoff = 1
                _emit_line(f"[{_ts()}] Connected! Termux Brain is ready for robot commands.")

                async def process_one(raw: str) -> None:
                    try:
                        msg = json.loads(raw)
                    except json.JSONDecodeError:
                        return
                    resp = await handle_jsonrpc(msg)
                    if resp is not None:
                        await ws.send(json.dumps(resp, ensure_ascii=False))

                async for raw in ws:
                    if isinstance(raw, bytes):
                        raw = raw.decode("utf-8", "replace")
                    asyncio.create_task(process_one(raw))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            _emit_line(f"[{_ts()}] Disconnected ({exc}). Reconnecting in {backoff}s...")
            await asyncio.sleep(backoff)
            backoff = min(30, backoff * 2)


def main() -> None:
    endpoint = _get_env("MCP_ENDPOINT", "")
    if not endpoint:
        print("Error: set MCP_ENDPOINT in .env first", file=sys.stderr)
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
