"""Fast Local Tools & Mi 10S MCP Bridge for Xiaozhi 100% Local Voice Server.

Provides sub-second deterministic intent routing so local `qwen2.5:3b` stays
fast AND smart on real-time queries:
  - Current Vietnamese date/time (0ms)
  - Real-time weather via Open-Meteo (~0.3s, no API key)
  - Real-time web search snippets via DuckDuckGo (~0.6s, no API key)
  - Music, Phone control, Notes, Reminders, Medical Copilot via Mi 10S (:8888)
"""

from __future__ import annotations

import datetime
import html
import json
import os
import re
import subprocess
import urllib.parse
import urllib.request
from typing import Any


_VN_CITIES: dict[str, tuple[str, float, float]] = {
    "hà nội": ("Hà Nội", 21.0285, 105.8542),
    "ha noi": ("Hà Nội", 21.0285, 105.8542),
    "hàm nội": ("Hà Nội", 21.0285, 105.8542),
    "sài gòn": ("TP. Hồ Chí Minh", 10.8231, 106.6297),
    "sai gon": ("TP. Hồ Chí Minh", 10.8231, 106.6297),
    "hồ chí minh": ("TP. Hồ Chí Minh", 10.8231, 106.6297),
    "tphcm": ("TP. Hồ Chí Minh", 10.8231, 106.6297),
    "đà nẵng": ("Đà Nẵng", 16.0544, 108.2022),
    "da nang": ("Đà Nẵng", 16.0544, 108.2022),
    "hải phòng": ("Hải Phòng", 20.8449, 106.6881),
    "cần thơ": ("Cần Thơ", 10.0452, 105.7469),
    "nha trang": ("Nha Trang", 12.2388, 109.1967),
    "đà lạt": ("Đà Lạt", 11.9404, 108.4583),
    "huế": ("Huế", 16.4637, 107.5909),
}

_WMO_VN: dict[int, str] = {
    0: "trời quang đãng",
    1: "ít mây",
    2: "có mây rải rác",
    3: "nhiều mây",
    45: "có sương mù",
    48: "có sương mù dày",
    51: "có mưa phùn nhẹ",
    53: "có mưa phùn",
    55: "có mưa phùn dày",
    61: "có mưa nhỏ",
    63: "có mưa vừa",
    65: "có mưa to",
    80: "có mưa rào nhẹ",
    81: "có mưa rào",
    82: "có mưa rào lớn",
    95: "có mưa dông",
}

_WEEKDAY_VN = ["Thứ Hai", "Thứ Ba", "Thứ Tư", "Thứ Năm", "Thứ Sáu", "Thứ Bảy", "Chủ Nhật"]


def discover_termux_url() -> str:
    env_u = os.environ.get("XIAOZHI_TERMUX_URL", "").strip().rstrip("/")
    if env_u:
        return env_u
    try:
        if os.name == "nt":
            out = subprocess.check_output(["route", "print", "0.0.0.0"], text=True, timeout=2.0)
            m = re.search(r"0\.0\.0\.0\s+0\.0\.0\.0\s+(\d+\.\d+\.\d+\.\d+)", out)
            if m:
                return f"http://{m.group(1)}:8888"
        elif os.uname().sysname == "Darwin":
            out = subprocess.check_output(["route", "-n", "get", "default"], text=True, timeout=1.5)
            m = re.search(r"gateway:\s*(\d+\.\d+\.\d+\.\d+)", out)
            if m:
                return f"http://{m.group(1)}:8888"
        else:
            out = subprocess.check_output(["ip", "route", "show", "default"], text=True, timeout=1.5)
            m = re.search(r"default via (\d+\.\d+\.\d+\.\d+)", out)
            if m:
                return f"http://{m.group(1)}:8888"
    except Exception:
        pass
    return "http://192.168.57.214:8888"


def _post_termux(path: str, payload: dict[str, Any], timeout: float = 3.5) -> dict[str, Any] | None:
    url = f"{discover_termux_url()}{path}"
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", errors="ignore"))
    except Exception:
        return None


def get_vn_datetime_reply(low: str) -> str:
    now = datetime.datetime.now()
    wd = _WEEKDAY_VN[now.weekday()]
    if any(k in low for k in ("mấy giờ", "mây giờ", "bây giờ là")):
        return f"Bây giờ là {now.hour} giờ {now.minute:02d} phút, {wd} ngày {now.day} tháng {now.month} nhé."
    return f"Hôm nay là {wd}, ngày {now.day} tháng {now.month} năm {now.year}, hiện tại {now.hour} giờ {now.minute:02d} phút."


def fetch_weather_summary(text: str) -> str | None:
    low = text.lower()
    city_name, lat, lon = "Hà Nội", 21.0285, 105.8542
    for key, val in _VN_CITIES.items():
        if key in low:
            city_name, lat, lon = val
            break
    url = (
        f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}"
        "&current=temperature_2m,relative_humidity_2m,weather_code,wind_speed_10m"
        "&timezone=Asia%2FBangkok"
    )
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "XiaozhiLocal/1.0"})
        with urllib.request.urlopen(req, timeout=3.5) as resp:
            d = json.loads(resp.read().decode("utf-8", errors="ignore"))
        cur = d.get("current") or {}
        temp = round(float(cur.get("temperature_2m", 0)))
        hum = int(round(float(cur.get("relative_humidity_2m", 0))))
        code = int(cur.get("weather_code", 0))
        desc = _WMO_VN.get(code, "thời tiết ôn hòa")
        return f"Thời tiết tại {city_name} hiện tại khoảng {temp} độ C, độ ẩm {hum} phần trăm, {desc}."
    except Exception:
        return None


def fetch_web_snippets(query: str, max_items: int = 3) -> str:
    """Fast keyless DuckDuckGo HTML search returning concise Vietnamese snippets."""
    q = urllib.parse.urlencode({"q": query, "kl": "vn-vi"})
    url = f"https://html.duckduckgo.com/html/?{q}"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/124.0 Safari/537.36",
            "Accept-Language": "vi-VN,vi;q=0.9,en;q=0.8",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=4.0) as resp:
            raw = resp.read().decode("utf-8", errors="ignore")
        snippets = re.findall(r'class="result__snippet"[^>]*>(.*?)</a>', raw, flags=re.S)
        cleaned: list[str] = []
        for s in snippets[:max_items]:
            txt = html.unescape(re.sub(r"<[^>]+>", "", s))
            txt = re.sub(r"\s+", " ", txt).strip()
            if txt:
                cleaned.append(txt)
        return " | ".join(cleaned)[:700]
    except Exception:
        return ""


def route_voice_intent(user_text: str) -> dict[str, Any]:
    """Classify user utterance in <1ms and decide direct action, tool context, or plain chat.

    Returns dict:
      {"mode": "direct", "reply": "..."}
      {"mode": "tool", "tool": "web_search"|"medical", "query": "...", "needs_filler": True}
      {"mode": "chat"}
    """
    clean = str(user_text or "").strip()
    low = clean.lower()
    if not clean:
        return {"mode": "chat"}

    # 1. Instant date / time (0ms)
    if any(k in low for k in ("mấy giờ", "ngày mấy", "hôm nay thứ mấy", "ngày bao nhiêu")):
        return {"mode": "direct", "reply": get_vn_datetime_reply(low)}

    # 2. Instant weather via Open-Meteo
    if any(k in low for k in ("thời tiết", "nhiệt độ", "trời có mưa", "trời nắng", "hôm nay lạnh")):
        return {"mode": "tool", "tool": "weather", "query": clean, "needs_filler": True}

    # 3. Stop music / media on robot
    if any(k in low for k in ("dừng nhạc", "tắt nhạc", "ngừng phát nhạc", "tạm dừng nhạc")):
        _post_termux("/api/stop_all", {}, timeout=2.0)
        return {"mode": "direct", "reply": "Đã dừng phát nhạc rồi nhé."}

    # 4. Play music / notes / reminders / phone control via Mi 10S voice_command
    if any(
        k in low
        for k in (
            "mở nhạc",
            "bật nhạc",
            "phát nhạc",
            "mở bài",
            "phát bài",
            "bật bài",
            "đèn pin điện thoại",
            "pin điện thoại",
            "tìm điện thoại",
            "ghi chú",
            "nhắc tôi",
            "nhắc mình",
        )
    ):
        return {"mode": "tool", "tool": "termux_voice", "query": clean, "needs_filler": True}

    # 5. Medical Q&A -> Mi 10S medical_qa
    if any(
        k in low
        for k in (
            "liều dùng",
            "tương tác thuốc",
            "uống thuốc",
            "paracetamol",
            "kháng sinh",
            "tác dụng phụ",
            "huyết áp",
        )
    ):
        return {"mode": "tool", "tool": "medical", "query": clean, "needs_filler": True}

    # 6. Real-time web search triggers
    if any(
        k in low
        for k in (
            "giá vàng",
            "tỷ giá",
            "tin tức",
            "mới nhất",
            "bóng đá",
            "chứng khoán",
            "bitcoin",
            "tìm kiếm",
            "tra cứu",
            "google",
        )
    ):
        return {"mode": "tool", "tool": "web_search", "query": clean, "needs_filler": True}

    return {"mode": "chat"}


def execute_tool(tool: str, query: str) -> tuple[str | None, str]:
    """Execute routed tool. Returns (direct_reply_or_None, llm_context_str)."""
    if tool == "weather":
        summary = fetch_weather_summary(query)
        if summary:
            return summary, ""
        return None, ""

    if tool == "termux_voice":
        res = _post_termux("/api/voice_command", {"text": query}, timeout=4.0)
        if isinstance(res, dict) and res.get("ok"):
            reply = str(res.get("reply") or res.get("message") or "").strip()
            if reply:
                return reply, ""
        return None, ""

    if tool == "medical":
        res = _post_termux("/api/medical_qa", {"question": query}, timeout=6.0)
        if isinstance(res, dict) and res.get("ok"):
            ans = str(res.get("answer") or res.get("reply") or "").strip()
            if ans:
                return None, f"Dữ liệu y khoa tham khảo: {ans[:500]}"
        return None, ""

    if tool == "web_search":
        snips = fetch_web_snippets(query)
        if snips:
            return None, f"Kết quả tìm kiếm web mới nhất: {snips}"
        return None, ""

    return None, ""
