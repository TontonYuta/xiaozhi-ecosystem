"""Modular Smart TV Controller (Wi-Fi DIAL / Android TV ADB + IR Blaster Hybrid).

Cleanly separated architecture:
1. Discovery Layer: SSDP DIAL auto-discovery on Wi-Fi LAN (`discover_smart_tvs`)
2. Media Resolver Layer: YouTube voice query -> `video_id` (`resolve_youtube_video`)
3. Transport Layer:
   - DIAL REST API (`_dial_launch_app`, works on Samsung/LG/Sony/Android TV/TCL/Xiaomi/Hisense)
   - Android TV ADB over Wi-Fi (`_adb_keyevent`, `_adb_open_url`, `_adb_launch_pkg`)
   - Seamless IR Blaster fallback via `ir_remote.ir_control(device="tv", ...)`
4. High-level Voice & HTTP Facade (`tv_control`, `get_tv_status`)
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

import ir_remote

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
TV_PREFS_PATH = os.path.join(BASE_DIR, "tv_prefs.json")

_YT_ID_RE = re.compile(r"(?:v=|youtu\.be/|shorts/|embed/)([A-Za-z0-9_-]{11})")

# Standard DIAL app names + Android TV package names
SMART_TV_APPS: dict[str, dict[str, str]] = {
    "youtube": {"label": "YouTube", "dial": "YouTube", "pkg": "com.google.android.youtube.tv"},
    "netflix": {"label": "Netflix", "dial": "Netflix", "pkg": "com.netflix.ninja"},
    "spotify": {"label": "Spotify", "dial": "Spotify", "pkg": "com.spotify.tv.android"},
    "fptplay": {"label": "FPT Play", "dial": "FPTPlay", "pkg": "com.fptplay.activity"},
    "fpt play": {"label": "FPT Play", "dial": "FPTPlay", "pkg": "com.fptplay.activity"},
    "vtvgo": {"label": "VTVgo", "dial": "VTVgo", "pkg": "com.vtv.vtvgo.tv"},
    "vtv go": {"label": "VTVgo", "dial": "VTVgo", "pkg": "com.vtv.vtvgo.tv"},
    "zingmp3": {"label": "Zing MP3", "dial": "ZingMP3", "pkg": "com.zing.mp3"},
    "vieon": {"label": "VieON", "dial": "VieON", "pkg": "com.vieon.tv"},
    "chrome": {"label": "Trình duyệt", "dial": "Browser", "pkg": "com.android.chrome"},
}

ADB_KEYEVENTS: dict[str, int] = {
    "power": 26,
    "vol_up": 24,
    "vol_down": 25,
    "mute": 164,
    "ch_up": 166,
    "ch_down": 167,
    "home": 3,
    "back": 4,
    "ok": 23,
    "up": 19,
    "down": 20,
    "left": 21,
    "right": 22,
    "menu": 82,
    "source": 178,
    "play_pause": 85,
    "next": 87,
    "previous": 88,
}

TV_ACTION_ALIASES: dict[str, str] = {
    **ir_remote.TV_ACTION_ALIASES,
    "play": "play_pause",
    "pause": "play_pause",
    "tạm dừng": "play_pause",
    "phát tiếp": "play_pause",
    "next": "next",
    "bài sau": "next",
    "previous": "previous",
    "prev": "previous",
    "bài trước": "previous",
}


# ---------------------------------------------------------------------------
# Preferences Persistence
# ---------------------------------------------------------------------------


def load_tv_prefs() -> dict[str, Any]:
    default: dict[str, Any] = {
        "tv_ip": "",
        "tv_name": "",
        "tv_brand": ir_remote.load_ir_prefs().get("tv_brand", "samsung"),
        "dial_apps_url": "",
        "adb_enabled": False,
        "discovered": [],
    }
    try:
        if os.path.isfile(TV_PREFS_PATH):
            with open(TV_PREFS_PATH, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                default.update(data)
    except Exception:
        pass
    return default


def save_tv_prefs(prefs: dict[str, Any]) -> None:
    try:
        with open(TV_PREFS_PATH, "w", encoding="utf-8") as f:
            json.dump(prefs, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Layer 1: SSDP DIAL Smart TV Discovery
# ---------------------------------------------------------------------------


def _fetch_dial_info(location_url: str, timeout: float = 2.5) -> dict[str, str] | None:
    try:
        req = urllib.request.Request(location_url, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            apps_url = (resp.headers.get("Application-URL") or "").strip().rstrip("/")
            xml = resp.read().decode("utf-8", errors="ignore")
        name_m = re.search(r"<friendlyName>(.*?)</friendlyName>", xml, re.I | re.S)
        manuf_m = re.search(r"<manufacturer>(.*?)</manufacturer>", xml, re.I | re.S)
        host = urllib.parse.urlparse(location_url).hostname or ""
        return {
            "ip": host,
            "name": (name_m.group(1).strip() if name_m else host) or "Smart TV",
            "manufacturer": (manuf_m.group(1).strip() if manuf_m else ""),
            "dial_apps_url": apps_url,
            "location": location_url,
        }
    except Exception:
        return None


def _guess_brand(name: str, manufacturer: str = "") -> str:
    hay = f"{name} {manufacturer}".lower()
    for b in ir_remote.TV_BRANDS:
        if b in hay:
            return b
    if "bravia" in hay:
        return "sony"
    if "webos" in hay:
        return "lg"
    if "tizen" in hay:
        return "samsung"
    if "mi tv" in hay or "mitv" in hay:
        return "xiaomi"
    return ""


def discover_smart_tvs(timeout: float = 2.0) -> list[dict[str, str]]:
    """Discover Smart TVs supporting DIAL (YouTube/Netflix Cast) on Wi-Fi LAN via SSDP."""
    msg = (
        "M-SEARCH * HTTP/1.1\r\n"
        "HOST: 239.255.255.250:1900\r\n"
        'MAN: "ssdp:discover"\r\n'
        "MX: 1\r\n"
        "ST: urn:dial-multiscreen-org:service:dial:1\r\n\r\n"
    ).encode("ascii")

    locations: set[str] = set()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.settimeout(timeout)
        sock.sendto(msg, ("239.255.255.250", 1900))
        while True:
            try:
                data, _ = sock.recvfrom(2048)
            except socket.timeout:
                break
            text = data.decode("utf-8", errors="ignore")
            m = re.search(r"^LOCATION:\s*(\S+)", text, re.I | re.M)
            if m:
                locations.add(m.group(1).strip())
    except Exception:
        pass
    finally:
        sock.close()

    found: list[dict[str, str]] = []
    seen_ips: set[str] = set()
    for loc in sorted(locations):
        info = _fetch_dial_info(loc)
        if info and info["ip"] and info["ip"] not in seen_ips:
            seen_ips.add(info["ip"])
            b = _guess_brand(info["name"], info["manufacturer"])
            if b:
                info["brand"] = b
            found.append(info)
    return found


# ---------------------------------------------------------------------------
# Layer 2: YouTube Video ID Resolver (Voice Query -> video_id + title)
# ---------------------------------------------------------------------------


def resolve_youtube_video(query: str) -> tuple[str | None, str]:
    """Resolve a YouTube URL or Vietnamese/English voice query to (video_id, title)."""
    q = str(query or "").strip()
    if not q:
        return None, ""
    m = _YT_ID_RE.search(q)
    if m:
        return m.group(1), q
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", q):
        return q, q

    # Try yt_dlp flat search (already installed on Mi 10S)
    try:
        import yt_dlp
        opts = {
            "quiet": True,
            "no_warnings": True,
            "extract_flat": True,
            "skip_download": True,
            "source_address": "0.0.0.0",
        }
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(f"ytsearch1:{q}", download=False)
        entries = (info or {}).get("entries") or []
        if entries:
            e0 = entries[0] or {}
            vid = str(e0.get("id") or "").strip()
            title = str(e0.get("title") or q).strip()
            if vid:
                return vid, title
    except Exception:
        pass

    # Lightweight HTML fallback if yt_dlp unavailable
    try:
        url = "https://www.youtube.com/results?search_query=" + urllib.parse.quote_plus(q)
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=5.0) as r:
            html = r.read().decode("utf-8", errors="ignore")
        m2 = re.search(r'"videoId":"([A-Za-z0-9_-]{11})"', html)
        if m2:
            return m2.group(1), q
    except Exception:
        pass

    return None, q


# ---------------------------------------------------------------------------
# Layer 3: Smart TV Transports (DIAL REST + Android TV ADB)
# ---------------------------------------------------------------------------


def _dial_launch_app(dial_apps_url: str, app_name: str, post_data: str = "", timeout: float = 4.0) -> tuple[bool, str]:
    if not dial_apps_url:
        return False, "Chưa có DIAL URL của Smart TV"
    url = f"{dial_apps_url.rstrip('/')}/{app_name}"
    raw = post_data.encode("utf-8")
    req = urllib.request.Request(
        url,
        data=raw,
        headers={"Content-Type": "text/plain; charset=utf-8"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if 200 <= resp.status < 300:
                return True, "OK"
            return False, f"HTTP {resp.status}"
    except urllib.error.HTTPError as exc:
        return False, f"HTTP {exc.code}"
    except Exception as exc:
        return False, str(exc)


def _run_adb(tv_ip: str, adb_args: list[str], timeout: int = 5) -> tuple[bool, str]:
    if not tv_ip or not shutil.which("adb"):
        return False, "Không có ADB hoặc chưa có IP TV"
    target = tv_ip if ":" in tv_ip else f"{tv_ip}:5555"
    try:
        subprocess.run(["adb", "connect", target], capture_output=True, text=True, timeout=3)
        res = subprocess.run(["adb", "-s", target] + adb_args, capture_output=True, text=True, timeout=timeout)
        out = (res.stdout or res.stderr or "").strip()
        return res.returncode == 0 and "error:" not in out.lower(), out
    except Exception as exc:
        return False, str(exc)


# ---------------------------------------------------------------------------
# Layer 4: High-level Voice & HTTP Facade
# ---------------------------------------------------------------------------


def get_tv_status(ir_runner=ir_remote.run_ir_cmd) -> dict[str, Any]:
    prefs = load_tv_prefs()
    ir_st = ir_remote.get_ir_status(runner=ir_runner)
    return {
        "ok": True,
        "tv_ip": prefs.get("tv_ip", ""),
        "tv_name": prefs.get("tv_name", ""),
        "tv_brand": prefs.get("tv_brand") or ir_st.get("tv_brand", "samsung"),
        "dial_ready": bool(prefs.get("dial_apps_url")),
        "adb_enabled": bool(prefs.get("adb_enabled", False)),
        "has_ir": bool(ir_st.get("has_ir", False)),
        "discovered": prefs.get("discovered", []),
        "supported_apps": sorted({v["label"] for v in SMART_TV_APPS.values()}),
        "supported_brands": list(ir_remote.TV_BRANDS),
    }


def _ensure_smart_tv_prefs(prefs: dict[str, Any], discover_fn=discover_smart_tvs) -> dict[str, Any]:
    if prefs.get("dial_apps_url") or prefs.get("tv_ip"):
        return prefs
    found = discover_fn(timeout=1.8)
    if found:
        t0 = found[0]
        prefs["tv_ip"] = t0.get("ip", "")
        prefs["tv_name"] = t0.get("name", "")
        prefs["dial_apps_url"] = t0.get("dial_apps_url", "")
        if t0.get("brand"):
            prefs["tv_brand"] = t0["brand"]
        prefs["discovered"] = found
        save_tv_prefs(prefs)
    return prefs


def tv_control(
    arguments: dict[str, Any],
    *,
    discover_fn=discover_smart_tvs,
    yt_resolver=resolve_youtube_video,
    dial_sender=_dial_launch_app,
    adb_runner=_run_adb,
    ir_runner=ir_remote.run_ir_cmd,
) -> dict[str, Any]:
    """Unified Smart TV + IR Hybrid controller for Voice MCP & Companion App."""
    prefs = load_tv_prefs()
    action = str(arguments.get("action") or "").strip().lower()
    query = str(arguments.get("query") or arguments.get("target") or "").strip()
    brand = str(arguments.get("brand") or "").strip().lower()
    tv_ip = str(arguments.get("tv_ip") or "").strip()

    if brand and brand in ir_remote.TV_BRANDS:
        prefs["tv_brand"] = brand
        save_tv_prefs(prefs)
        ir_remote.ir_control({"device": "tv", "action": "set_brand", "brand": brand}, runner=ir_runner)

    if action == "discover":
        found = discover_fn(timeout=2.2)
        prefs["discovered"] = found
        if found:
            t0 = found[0]
            prefs["tv_ip"] = t0.get("ip", "")
            prefs["tv_name"] = t0.get("name", "")
            prefs["dial_apps_url"] = t0.get("dial_apps_url", "")
            if t0.get("brand"):
                prefs["tv_brand"] = t0["brand"]
            save_tv_prefs(prefs)
            names = ", ".join(f"{t['name']} ({t['ip']})" for t in found)
            return {"ok": True, "message": f"Đã tìm thấy {len(found)} Smart TV trên Wi-Fi: {names}.", "discovered": found, "prefs": prefs}
        save_tv_prefs(prefs)
        return {
            "ok": False,
            "message": "Không tìm thấy Smart TV hỗ trợ DIAL trên cùng Wi-Fi (hãy bật TV cùng mạng Wi-Fi với Mi 10S, hoặc vẫn điều khiển bình thường qua hồng ngoại IR).",
            "discovered": [],
            "prefs": prefs,
        }

    if action == "set_tv":
        if tv_ip:
            prefs["tv_ip"] = tv_ip
            prefs["tv_name"] = query or tv_ip
        if arguments.get("adb_enabled") is not None:
            prefs["adb_enabled"] = bool(arguments["adb_enabled"])
        save_tv_prefs(prefs)
        return {"ok": True, "message": f"Đã lưu cấu hình TV: {prefs.get('tv_name') or prefs.get('tv_brand', '').upper()} ({prefs.get('tv_ip') or 'IR'}).", "prefs": prefs}

    if action in ("play_youtube", "youtube"):
        if not query:
            # Just open YouTube app
            return tv_control(
                {"action": "open_app", "target": "youtube", "brand": brand},
                discover_fn=discover_fn,
                yt_resolver=yt_resolver,
                dial_sender=dial_sender,
                adb_runner=adb_runner,
                ir_runner=ir_runner,
            )
        prefs = _ensure_smart_tv_prefs(prefs, discover_fn=discover_fn)
        vid, title = yt_resolver(query)
        if not vid:
            return {"ok": False, "message": f"Không tìm thấy video YouTube phù hợp cho '{query}'."}

        # 1) Try DIAL (works on Samsung, LG, Sony, TCL, Xiaomi, Android TV without PIN!)
        dial_url = prefs.get("dial_apps_url", "")
        if dial_url:
            ok, err = dial_sender(dial_url, "YouTube", f"v={vid}")
            if ok:
                return {"ok": True, "video_id": vid, "title": title, "via": "dial", "message": f"Đã mở YouTube phát '{title}' trên {prefs.get('tv_name') or 'Smart TV'}."}

        # 2) Try Android TV ADB over Wi-Fi
        if prefs.get("tv_ip"):
            ok_adb, _ = adb_runner(
                prefs["tv_ip"],
                ["shell", "am", "start", "-a", "android.intent.action.VIEW", "-d", f"https://www.youtube.com/watch?v={vid}"],
            )
            if ok_adb:
                return {"ok": True, "video_id": vid, "title": title, "via": "adb", "message": f"Đã mở YouTube phát '{title}' trên TV ({prefs['tv_ip']})."}

        return {
            "ok": False,
            "video_id": vid,
            "title": title,
            "message": (
                f"Đã tìm thấy video '{title}' nhưng chưa kết nối được Smart TV qua Wi-Fi. "
                "Hãy đảm bảo Smart TV đang bật cùng mạng Wi-Fi với Mi 10S rồi bấm 'Quét Smart TV' trong Tab 3."
            ),
        }

    if action == "open_app":
        app_key = query.lower()
        app_info = SMART_TV_APPS.get(app_key)
        if not app_info:
            for k, v in SMART_TV_APPS.items():
                if k in app_key:
                    app_info = v
                    break
        if not app_info:
            avail = ", ".join(sorted({v["label"] for v in SMART_TV_APPS.values()}))
            return {"ok": False, "message": f"Chưa hỗ trợ mở ứng dụng '{query}' trên TV. Hỗ trợ: {avail}."}
        prefs = _ensure_smart_tv_prefs(prefs, discover_fn=discover_fn)
        if prefs.get("dial_apps_url"):
            ok, _ = dial_sender(prefs["dial_apps_url"], app_info["dial"], "")
            if ok:
                return {"ok": True, "via": "dial", "message": f"Đã mở {app_info['label']} trên {prefs.get('tv_name') or 'Smart TV'}."}
        if prefs.get("tv_ip"):
            ok_adb, _ = adb_runner(
                prefs["tv_ip"],
                ["shell", "monkey", "-p", app_info["pkg"], "-c", "android.intent.category.LAUNCHER", "1"],
            )
            if ok_adb:
                return {"ok": True, "via": "adb", "message": f"Đã mở {app_info['label']} trên TV ({prefs['tv_ip']})."}
        return {
            "ok": False,
            "message": f"Chưa kết nối được Smart TV qua Wi-Fi để mở {app_info['label']}. Hãy bật Smart TV cùng Wi-Fi rồi bấm 'Quét Smart TV'.",
        }

    # Standard remote actions (volume, power, channel, nav, play_pause, next, prev)
    act_key = TV_ACTION_ALIASES.get(action, action)
    repeat = max(1, min(10, int(arguments.get("repeat") or 1)))

    # 1) Try ADB keyevent if user enabled ADB on Android TV
    if prefs.get("adb_enabled") and prefs.get("tv_ip") and act_key in ADB_KEYEVENTS:
        code = str(ADB_KEYEVENTS[act_key])
        ok_all = True
        for _ in range(repeat):
            ok_adb, _ = adb_runner(prefs["tv_ip"], ["shell", "input", "keyevent", code])
            if not ok_adb:
                ok_all = False
                break
        if ok_all:
            lbl = ir_remote.TV_LABELS_VI.get(act_key, act_key)
            return {"ok": True, "via": "adb", "message": f"Đã gửi lệnh {lbl} tới Smart TV ({prefs.get('tv_name') or prefs['tv_ip']})."}

    # 2) Seamless IR Blaster fallback (works on EVERY TV even when turned off!)
    if act_key in ir_remote.TV_CODES.get(prefs.get("tv_brand") or "samsung", {}):
        res = ir_remote.ir_control(
            {"device": "tv", "brand": prefs.get("tv_brand"), "action": act_key, "repeat": min(5, repeat)},
            runner=ir_runner,
        )
        res["via"] = "ir"
        return res

    return {"ok": False, "message": f"Chưa hỗ trợ lệnh TV '{action}'."}
