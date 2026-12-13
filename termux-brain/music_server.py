#!/usr/bin/env python3
"""Fast Termux MP3 music server for Xiaozhi ESP32-S3 and Mi 10S speaker.

Features:
- Zero-wait live pipe streaming (yt-dlp -> ffmpeg -> HTTP) while teeing to cache.
- Video-ID deduplicated cache with query alias index and automatic LRU eviction (<= 500 MB).
- UDP LAN discovery responder (port 8889) so ESP32 finds Mi 10S on both Hotspot and Home Wi-Fi.
"""

import concurrent.futures
import hashlib
import json
import os
import random
import re
import signal
import socket
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse
import http.client
import urllib.request

try:
    import yt_dlp  # type: ignore
except ImportError:
    yt_dlp = None

HOST = os.environ.get("MUSIC_HOST", "0.0.0.0")
PORT = int(os.environ.get("MUSIC_PORT", "8888"))
DISCOVERY_PORT = int(os.environ.get("MUSIC_DISCOVERY_PORT", "8889"))
CACHE_DIR = os.environ.get(
    "MUSIC_CACHE_DIR",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "music_cache"),
)
BITRATE = os.environ.get("MUSIC_BITRATE", "96k")
SAMPLE_RATE = os.environ.get("MUSIC_SAMPLE_RATE", "32000")
# Warm, clear, zero-clipping (<5ms) DSP tuned for small 3W robot I2S speakers:
# - Cuts <210Hz cone rattle & >10.5kHz MP3 hiss
# - Tames 3.2kHz plastic-enclosure screech, adds gentle 450Hz warmth & 6.5kHz air
# - Soft compressor + -6dB / 0.72 limiter prevents hardware Class-D amp clipping
AUDIO_DSP_FILTER = os.environ.get(
    "MUSIC_DSP_FILTER",
    "highpass=f=210,lowpass=f=10500,"
    "equalizer=f=450:t=q:w=1.1:g=1.2,"
    "equalizer=f=3200:t=q:w=1.5:g=-1.5,"
    "equalizer=f=6500:t=q:w=1.2:g=1.2,"
    "acompressor=threshold=-16dB:ratio=3:attack=8:release=120:makeup=1dB,"
    "volume=-6dB,alimiter=limit=0.72:attack=5:release=60",
)
_DIRECT_AUDIO_CACHE: dict[str, tuple[float, str]] = {}
_DIRECT_AUDIO_CACHE_TTL_S = 900.0
MAX_CACHE_BYTES = int(os.environ.get("MUSIC_MAX_CACHE_MB", "500")) * 1024 * 1024

os.makedirs(CACHE_DIR, exist_ok=True)
QUERY_INDEX_PATH = os.path.join(CACHE_DIR, "query_index.json")

_STATE_LOCK = threading.Lock()
_MEDIA_TRANSITION_LOCK = threading.Lock()
_DOWNLOADING_IDS: set[str] = set()
_EXTRACTION_EVENTS: dict[str, threading.Event] = {}
_PENDING: dict[str, dict] = {}
_QUERY_INDEX: dict[str, str] = {}
_START_TIME = time.time()
_LAST_ROBOT_IP = ""

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
UI_HTML_PATH = os.path.join(BASE_DIR, "companion_ui.html")
WATCHFACES_DIR = os.path.join(BASE_DIR, "watchfaces")
NOTES_PATH = os.path.join(BASE_DIR, "notes.json")
FAVORITES_PATH = os.path.join(CACHE_DIR, "favorites.json")
LAST_ROBOT_IP_PATH = os.path.join(CACHE_DIR, "last_robot_ip.txt")
ROBOTS_PATH = os.path.join(CACHE_DIR, "robots.json")
ALARM_WAV = os.path.join(BASE_DIR, "alarm.wav")
_ROBOTS_LOCK = threading.Lock()
_ROBOTS: dict[str, dict] = {}
_SCAN_LOCK = threading.Lock()
_SCAN_IN_PROGRESS = False
_LAST_SCAN_TS = 0.0
_SCAN_MISS_COUNT = 0
_NOTES_LOCK = threading.Lock()
_REMINDERS_LOCK = threading.Lock()
_REMINDERS: dict[str, dict] = {}
_PHONE_PROCS: list[subprocess.Popen] = []
_FAVORITES: set[str] = set()
_PL_LOCK = threading.Lock()
_PL_STATE: dict = {
    "active": False,
    "shuffle": False,
    "autoplay": True,
    "repeat_one": False,
    "repeat_mode": "off",  # "off" | "all" | "one"
    "queue": [],
    "index": 0,
    "current": None,
    "up_next": None,
    "history": [],
    "monitor_only": False,
    "skip": False,
    "stop": False,
}
_PL_WORKER_RUNNING = False
_STREAM_GEN = 0
_ACTIVE_STREAMS = 0
_LAST_PLAYED_VID = ""
CURRENT_AUDIO_FORMAT = "32k_mono_96k_dsp3"


def _abort_active_streams() -> None:
    global _STREAM_GEN
    _STREAM_GEN += 1

ICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">'
    '<rect width="128" height="128" rx="28" fill="#0f172a"/>'
    '<rect x="22" y="42" width="84" height="54" rx="20" fill="#1e293b" stroke="#3b82f6" stroke-width="6"/>'
    '<line x1="64" y1="42" x2="64" y2="22" stroke="#3b82f6" stroke-width="6" stroke-linecap="round"/>'
    '<circle cx="64" cy="18" r="6" fill="#10b981"/>'
    '<circle cx="48" cy="69" r="7" fill="#3b82f6"/>'
    '<circle cx="80" cy="69" r="7" fill="#3b82f6"/>'
    '</svg>'
).encode("utf-8")

MANIFEST_JSON = json.dumps({
    "name": "Xiaozhi Companion",
    "short_name": "Xiaozhi",
    "start_url": "/",
    "display": "standalone",
    "background_color": "#090b10",
    "theme_color": "#090b10",
    "icons": [{"src": "/icon.svg", "sizes": "any", "type": "image/svg+xml"}],
}).encode("utf-8")


def _load_ui_html() -> bytes:
    if os.path.isfile(UI_HTML_PATH):
        with open(UI_HTML_PATH, "rb") as f:
            return f.read()
    return b"<h1>Xiaozhi Companion</h1><p>companion_ui.html not found</p>"


def _is_bridge_running() -> bool:
    try:
        out = subprocess.check_output(["ps", "-ef"], text=True, timeout=2)
        return any("termux_bridge.py" in line and "python" in line for line in out.splitlines())
    except Exception:
        return False


_ROBOT_LOCKS_GUARD = threading.Lock()
_ROBOT_IP_LOCKS: dict[str, threading.Lock] = {}
_ROBOT_STATE_LOCK = threading.Lock()
_MEDIA_TRANSITION_LOCK = threading.Lock()
_DOWNLOADING_IDS: set[str] = set()
_EXTRACTION_EVENTS: dict[str, threading.Event] = {}
_ROBOT_EPOCH: int = 0
_ROBOT_CONN: http.client.HTTPConnection | None = None
_ROBOT_CONN_IP: str = ""
_ROBOT_CACHE_DATA: dict | None = None
_ROBOT_CACHE_TS: float = 0.0


def _get_robot_lock(ip: str) -> threading.Lock:
    """Return a dedicated per-IP lock so an offline robot never blocks an online robot."""
    key = str(ip or "").strip()
    with _ROBOT_LOCKS_GUARD:
        lock = _ROBOT_IP_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _ROBOT_IP_LOCKS[key] = lock
        return lock


def _close_robot_conn() -> None:
    global _ROBOT_CONN, _ROBOT_CONN_IP
    if _ROBOT_CONN is not None:
        try:
            _ROBOT_CONN.close()
        except Exception:
            pass
    _ROBOT_CONN = None
    _ROBOT_CONN_IP = ""


def _split_host_port(addr: str, default_port: int = 80) -> tuple[str, int]:
    s = str(addr or "").strip()
    if ":" in s:
        h, p = s.rsplit(":", 1)
        try:
            return h.strip(), int(p.strip())
        except ValueError:
            return s, default_port
    return s, default_port


def _get_self_lan_ip(peer_ip: str = "") -> str:
    try:
        target = _split_host_port(peer_ip)[0] if peer_ip else "8.8.8.8"
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect((target, 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def _robot_request(
    ip: str,
    method: str,
    path: str,
    body_bytes: bytes | None = None,
    timeout: float = 2.5,
    retries: int | None = None,
) -> tuple[int, str]:
    """Per-IP serialized short-lived HTTP client for ESP32-S3 (never holds idle httpd sockets open)."""
    headers = {"Connection": "close"}
    if body_bytes is not None:
        headers["Content-Type"] = "application/octet-stream" if path.startswith("/api/watchface_pack") else "application/json"
        headers["Content-Length"] = str(len(body_bytes))

    if retries is None:
        # Fast fail for read-only GET /api/status polls (no 0.2s retry sleep);
        # keep retries=2 for mutating POST /api/control commands.
        attempts = 1 if (method.upper() == "GET" and path == "/api/status") else 2
    else:
        attempts = max(1, int(retries))

    ip_lock = _get_robot_lock(ip)
    with ip_lock:
        last_exc: Exception | None = None
        for attempt in range(attempts):
            conn = None
            try:
                host, port = _split_host_port(ip, 80)
                conn = http.client.HTTPConnection(host, port, timeout=timeout)
                conn.request(method, path, body=body_bytes, headers=headers)
                resp = conn.getresponse()
                text = resp.read().decode("utf-8", "ignore")
                return resp.status, text
            except Exception as exc:
                last_exc = exc
                if attempt + 1 < attempts:
                    time.sleep(0.2)
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
        raise last_exc or RuntimeError("robot connection failed")


def _detect_robot_type(data: dict | None) -> str:
    if not isinstance(data, dict):
        return "unknown"
    st = str(data.get("screen_type") or data.get("type") or "").strip().lower()
    if st in ("oled", "lcd", "pc"):
        return st
    if data.get("eye_style") or data.get("display_mode") or data.get("clock_style"):
        return "oled"
    return "lcd"


def _resolve_screen_dims(
    rtype: str,
    status_data: dict | None = None,
    saved: dict | None = None,
) -> tuple[int, int]:
    for src in (status_data, saved):
        if isinstance(src, dict):
            try:
                sw = int(src.get("screen_width") or 0)
                sh = int(src.get("screen_height") or 0)
                if sw > 0 and sh > 0:
                    return sw, sh
            except (TypeError, ValueError):
                pass
    if rtype == "lcd":
        return 240, 240
    if rtype == "oled":
        return 128, 64
    return 0, 0


def _default_robot_name(ip: str, rtype: str, screen_width: int = 0, screen_height: int = 0) -> str:
    host, _ = _split_host_port(ip)
    suffix = host.rsplit(".", 1)[-1] if "." in host else host
    if rtype == "pc":
        return f"Máy tính (.{suffix})"
    if rtype == "oled":
        return f"Robot OLED (.{suffix})"
    if rtype == "lcd":
        if screen_width >= 280 or (screen_width > 0 and screen_height > 0 and screen_width > screen_height):
            return f"Domee Wide (.{suffix})"
        return f"Robot Màn Tròn (.{suffix})"
    return f"Robot (.{suffix})"


def _save_robots() -> None:
    tmp = ROBOTS_PATH + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(_ROBOTS, f, ensure_ascii=False, indent=2)
        os.replace(tmp, ROBOTS_PATH)
    except OSError:
        pass


def _load_robots() -> None:
    if not os.path.isfile(ROBOTS_PATH):
        return
    try:
        with open(ROBOTS_PATH, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            with _ROBOTS_LOCK:
                for ip, info in data.items():
                    if re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}(:\d{1,5})?", str(ip)) and isinstance(info, dict):
                        rtype = str(info.get("type") or "unknown")
                        sw, sh = _resolve_screen_dims(rtype, None, info)
                        _ROBOTS[ip] = {
                            "ip": ip,
                            "name": str(info.get("name") or _default_robot_name(ip, rtype, sw, sh)),
                            "type": rtype,
                            "screen_width": sw,
                            "screen_height": sh,
                            "battery_supported": bool(info.get("battery_supported", False)),
                            "custom_name": bool(info.get("custom_name", False)),
                            "last_seen": float(info.get("last_seen") or 0),
                        }
    except Exception:
        pass


def _register_robot(ip: str, status_data: dict | None = None) -> dict | None:
    if not ip or not re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}(:\d{1,5})?", ip):
        return None
    now = time.time()
    detected = _detect_robot_type(status_data) if status_data is not None else "unknown"
    with _ROBOTS_LOCK:
        cur = _ROBOTS.get(ip)
        if cur is None:
            rtype = detected
            sw, sh = _resolve_screen_dims(rtype, status_data, None)
            bat_sup = bool(status_data.get("battery_supported", False)) if isinstance(status_data, dict) else False
            bat_lvl = None
            bat_chg = False
            if isinstance(status_data, dict) and bat_sup:
                raw_lvl = status_data.get("battery_level", status_data.get("battery_percent", status_data.get("battery")))
                if raw_lvl is not None:
                    try:
                        bat_lvl = max(0, min(100, int(round(float(raw_lvl)))))
                    except (TypeError, ValueError):
                        bat_lvl = None
                bat_chg = bool(status_data.get("battery_charging", status_data.get("charging", False)))
            cur = {
                "ip": ip,
                "name": _default_robot_name(ip, rtype, sw, sh),
                "type": rtype,
                "screen_width": sw,
                "screen_height": sh,
                "battery_supported": bat_sup,
                "battery_level": bat_lvl,
                "battery_charging": bat_chg,
                "custom_name": False,
                "last_seen": now if status_data is not None else 0.0,
            }
            _ROBOTS[ip] = cur
        else:
            prev_type = cur.get("type", "unknown")
            prev_w = int(cur.get("screen_width") or 0)
            prev_h = int(cur.get("screen_height") or 0)
            rtype = detected if detected != "unknown" else prev_type
            cur["type"] = rtype
            sw, sh = _resolve_screen_dims(rtype, status_data, cur)
            cur["screen_width"] = sw
            cur["screen_height"] = sh
            if isinstance(status_data, dict) and "battery_supported" in status_data:
                cur["battery_supported"] = bool(status_data.get("battery_supported"))
            else:
                cur.setdefault("battery_supported", False)
            if isinstance(status_data, dict) and cur.get("battery_supported"):
                raw_lvl = status_data.get("battery_level", status_data.get("battery_percent", status_data.get("battery")))
                if raw_lvl is not None:
                    try:
                        cur["battery_level"] = max(0, min(100, int(round(float(raw_lvl)))))
                    except (TypeError, ValueError):
                        pass
                if "battery_charging" in status_data or "charging" in status_data:
                    cur["battery_charging"] = bool(status_data.get("battery_charging", status_data.get("charging", False)))
            cur_name = str(cur.get("name") or "")
            is_generic_round = cur_name.startswith("Robot Màn Tròn (") or cur_name.startswith("Robot Wide (")
            if sw >= 280 and is_generic_round:
                cur["name"] = _default_robot_name(ip, rtype, sw, sh)
                cur["custom_name"] = False
            elif (rtype != prev_type or sw != prev_w or sh != prev_h) and not cur.get("custom_name"):
                cur["name"] = _default_robot_name(ip, rtype, sw, sh)
            if status_data is not None:
                cur["last_seen"] = now
        _save_robots()
        return dict(cur)


def _touch_robot_seen(ip: str) -> None:
    """Update last_seen for `ip` without hijacking a user-selected `_LAST_ROBOT_IP`."""
    if not ip or not re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}(:\d{1,5})?", ip):
        return
    now = time.time()
    with _ROBOTS_LOCK:
        cur = _ROBOTS.get(ip)
        if cur is None:
            _ROBOTS[ip] = {
                "ip": ip,
                "name": _default_robot_name(ip, "unknown"),
                "type": "unknown",
                "screen_width": 0,
                "screen_height": 0,
                "battery_supported": False,
                "custom_name": False,
                "last_seen": now,
            }
        else:
            cur["last_seen"] = now
        _save_robots()
    with _ROBOT_STATE_LOCK:
        if not _LAST_ROBOT_IP:
            _save_last_robot_ip(ip)


def get_robot_stream_target(ip: str | None = None) -> tuple[str, int, int]:
    """Return `(target_type, screen_width, screen_height)` for streaming to a robot."""
    with _ROBOT_STATE_LOCK:
        target_ip = ip or _LAST_ROBOT_IP
        cache_data = _ROBOT_CACHE_DATA if (isinstance(_ROBOT_CACHE_DATA, dict) and _ROBOT_CACHE_DATA.get("ip") == target_ip) else None
    saved = None
    with _ROBOTS_LOCK:
        if target_ip and target_ip in _ROBOTS:
            saved = dict(_ROBOTS[target_ip])
    if cache_data is not None:
        rtype = _detect_robot_type(cache_data)
    elif saved and saved.get("type") in ("oled", "lcd"):
        rtype = str(saved["type"])
    else:
        rtype = "oled"
    sw, sh = _resolve_screen_dims(rtype, cache_data, saved)
    return rtype, sw, sh


def list_robots() -> list[dict]:
    now = time.time()
    try:
        active_prefixes, _ = _get_local_lan_prefixes()
    except Exception:
        active_prefixes = []
    with _ROBOT_STATE_LOCK:
        active_ip = _LAST_ROBOT_IP
    with _ROBOTS_LOCK:
        items = []
        for ip, r in _ROBOTS.items():
            online = (now - float(r.get("last_seen") or 0)) < 120.0
            # Prune offline ghosts from previous hotspot subnets (e.g. 192.168.103.x, 192.168.236.x)
            if active_prefixes and not online and ip != active_ip:
                if not any(ip.startswith(p + ".") for p in active_prefixes):
                    continue
            rtype = r.get("type", "unknown")
            sw, sh = _resolve_screen_dims(rtype, None, r)
            items.append({
                "ip": ip,
                "name": r.get("name") or _default_robot_name(ip, rtype, sw, sh),
                "type": rtype,
                "screen_width": sw,
                "screen_height": sh,
                "battery_supported": bool(r.get("battery_supported", False)),
                "battery_level": r.get("battery_level"),
                "battery_charging": bool(r.get("battery_charging", False)),
                "active": ip == active_ip,
                "online": online,
                "last_seen": float(r.get("last_seen") or 0),
            })
    items.sort(key=lambda x: (0 if x["active"] else 1, 0 if x["online"] else 1, -x["last_seen"], x["ip"]))
    return items


def _save_last_robot_ip(ip: str) -> None:
    global _LAST_ROBOT_IP
    if not ip:
        return
    if _LAST_ROBOT_IP != ip:
        _LAST_ROBOT_IP = ip
        try:
            with open(LAST_ROBOT_IP_PATH, "w", encoding="utf-8") as f:
                f.write(ip)
        except OSError:
            pass


def _select_active_robot_ip(ip: str, clear_cache: bool = True) -> int:
    global _ROBOT_EPOCH, _ROBOT_CACHE_DATA, _ROBOT_CACHE_TS
    with _ROBOT_STATE_LOCK:
        _ROBOT_EPOCH += 1
        _save_last_robot_ip(ip)
        if clear_cache:
            _ROBOT_CACHE_DATA = None
            _ROBOT_CACHE_TS = 0.0
        return _ROBOT_EPOCH


def _load_last_robot_ip() -> None:
    global _LAST_ROBOT_IP
    _load_robots()
    if os.path.isfile(LAST_ROBOT_IP_PATH):
        try:
            ip = open(LAST_ROBOT_IP_PATH, encoding="utf-8").read().strip()
            if re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", ip):
                _LAST_ROBOT_IP = ip
                _register_robot(ip)
        except OSError:
            pass


def _get_local_lan_prefixes() -> tuple[list[str], set[str]]:
    """Detect active Wi-Fi/Hotspot /24 prefixes on Mi 10S (ignoring loopback and mobile rmnet)."""
    prefixes: list[str] = []
    own_ips: set[str] = set()
    cmds = [["ip", "-4", "-brief", "addr"], ["ifconfig"]]
    out = ""
    for cmd in cmds:
        try:
            out = subprocess.check_output(cmd, text=True, stderr=subprocess.DEVNULL, timeout=2)
            if out.strip():
                break
        except Exception:
            continue
    # Parse both `ip -4 -brief addr` and `ifconfig` formats
    cur_iface = ""
    for line in out.splitlines():
        if line and not line[0].isspace():
            cur_iface = line.split()[0].rstrip(":")
        if cur_iface.startswith(("lo", "rmnet", "dummy", "tun")):
            continue
        for m in re.finditer(r"\b((?:192\.168|10\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01]))\.\d{1,3})\.(\d{1,3})\b", line):
            prefix = m.group(1)
            full_ip = m.group(0)
            if full_ip.endswith(".255") or full_ip.endswith(".0"):
                continue
            own_ips.add(full_ip)
            if prefix not in prefixes:
                prefixes.append(prefix)
    return prefixes, own_ips


def scan_for_robot(force: bool = False) -> dict | None:
    """Fast parallel /24 scan on active Wi-Fi/Hotspot interfaces to auto-locate Xiaozhi ESP32-S3."""
    global _SCAN_IN_PROGRESS, _LAST_SCAN_TS, _SCAN_MISS_COUNT, _ROBOT_CACHE_DATA, _ROBOT_CACHE_TS
    now = time.time()
    with _SCAN_LOCK:
        if _SCAN_IN_PROGRESS:
            return None
        if not force and (now - _LAST_SCAN_TS) < 25.0:
            return None
        _SCAN_IN_PROGRESS = True
        _LAST_SCAN_TS = now

    try:
        prefixes, own_ips = _get_local_lan_prefixes()
        if not prefixes:
            return None
        t0 = time.time()
        targets = [f"{p}.{i}" for p in prefixes for i in range(2, 255) if f"{p}.{i}" not in own_ips]
        found_all: list[tuple[str, dict]] = []

        def _probe(ip: str):
            found: list[tuple[str, dict]] = []
            for port, key_addr in ((80, ip), (8890, f"{ip}:8890")):
                try:
                    s = socket.create_connection((ip, port), timeout=0.35)
                    s.close()
                except Exception:
                    continue
                try:
                    conn = http.client.HTTPConnection(ip, port, timeout=1.2)
                    conn.request("GET", "/api/status", headers={"Connection": "close"})
                    r = conn.getresponse()
                    txt = r.read().decode("utf-8", "ignore")
                    conn.close()
                    if r.status == 200 and (('"free_sram_kb"' in txt and '"ssid"' in txt) or '"screen_type":"pc"' in txt or '"screen_type": "pc"' in txt):
                        found.append((key_addr, json.loads(txt)))
                except Exception:
                    continue
            return found

        with concurrent.futures.ThreadPoolExecutor(max_workers=48) as ex:
            for res_list in ex.map(_probe, targets):
                if res_list:
                    found_all.extend(res_list)

        with _ROBOT_STATE_LOCK:
            snap_epoch = _ROBOT_EPOCH
            cur_selected_ip = _LAST_ROBOT_IP

        if found_all:
            for f_ip, f_data in found_all:
                _register_robot(f_ip, f_data)
            # Keep currently selected robot if it is online; do NOT silently hijack if user selected another robot
            chosen_ip, chosen_data = None, None
            for f_ip, f_data in found_all:
                if f_ip == cur_selected_ip:
                    chosen_ip, chosen_data = f_ip, f_data
                    break
            if chosen_ip is None and not cur_selected_ip:
                chosen_ip, chosen_data = found_all[0]
            with _ROBOT_STATE_LOCK:
                if _ROBOT_EPOCH == snap_epoch and chosen_ip is not None:
                    _save_last_robot_ip(chosen_ip)
                    _ROBOT_CACHE_DATA = chosen_data
                    _ROBOT_CACHE_TS = time.time()
            _SCAN_MISS_COUNT = 0
            ips_str = ", ".join(ip for ip, _ in found_all)
            print(f"[{_ts()}] [ROBOT AUTO-DISCOVERED] {ips_str} in {time.time()-t0:.2f}s", flush=True)
            return chosen_data if chosen_data is not None else found_all[0][1]
        _SCAN_MISS_COUNT = min(_SCAN_MISS_COUNT + 1, 4)
        print(f"[{_ts()}] [ROBOT SCAN] Not found on {prefixes} ({time.time()-t0:.2f}s)", flush=True)
        return None
    finally:
        with _SCAN_LOCK:
            _SCAN_IN_PROGRESS = False


def _trigger_bg_robot_scan() -> None:
    interval = min(300.0, 60.0 * (2 ** min(_SCAN_MISS_COUNT, 3)))
    if not _SCAN_IN_PROGRESS and (time.time() - _LAST_SCAN_TS) >= interval:
        threading.Thread(target=scan_for_robot, args=(False,), daemon=True).start()


def _fetch_robot_status(force: bool = False) -> dict | None:
    global _ROBOT_CACHE_DATA, _ROBOT_CACHE_TS
    now = time.time()
    with _ROBOT_STATE_LOCK:
        snap_epoch = _ROBOT_EPOCH
        active_ip = _LAST_ROBOT_IP
        cached_data = _ROBOT_CACHE_DATA
        cached_ts = _ROBOT_CACHE_TS
    if not force and cached_data is not None and (now - cached_ts) < 15.0:
        return cached_data

    candidates = []
    if active_ip:
        # Never silently hijack a user-selected robot with hardcoded fallback IPs
        candidates.append(active_ip)
    else:
        prefixes, _ = _get_local_lan_prefixes()
        for p in prefixes:
            for host in (169, 43):
                cand = f"{p}.{host}"
                if cand not in candidates:
                    candidates.append(cand)

    for ip in candidates:
        try:
            status, text = _robot_request(ip, "GET", "/api/status", None, timeout=1.8)
            if status == 200 and text:
                data = json.loads(text)
                _register_robot(ip, data)
                with _ROBOT_STATE_LOCK:
                    if _ROBOT_EPOCH != snap_epoch:
                        return _ROBOT_CACHE_DATA
                    if not _LAST_ROBOT_IP:
                        _save_last_robot_ip(ip)
                    _ROBOT_CACHE_DATA = data
                    _ROBOT_CACHE_TS = time.time()
                return data
        except Exception:
            continue

    # Not reachable at previous IP -> trigger fast background subnet scan (throttled 25s)
    _trigger_bg_robot_scan()

    # Grace period: avoid UI flickering "offline" on brief Wi-Fi/buffering hiccups
    with _ROBOT_STATE_LOCK:
        if _ROBOT_EPOCH == snap_epoch and _ROBOT_CACHE_DATA is not None and (now - _ROBOT_CACHE_TS) < 25.0:
            return _ROBOT_CACHE_DATA
    return None


def _prepare_robot_transition(
    target_mode: str,
    target_ip: str = "",
    *,
    keep_playlist: bool = False,
) -> None:
    """Single-flight state coordinator preventing conflicts across music, video, map, and watch faces."""
    ip = (target_ip or _LAST_ROBOT_IP or "").strip()
    with _MEDIA_TRANSITION_LOCK:
        stopped_visual = False
        stopped_audio = False

        # 1) Stop active playlist if user explicitly switches away from playlist or to video/map/watch_face
        if not keep_playlist or target_mode in ("video", "map", "watch_face"):
            try:
                with _PL_LOCK:
                    if _PL_STATE.get("active") or _PL_STATE.get("repeat_one"):
                        _PL_STATE["stop"] = True
                        _PL_STATE["active"] = False
                        _PL_STATE["repeat_one"] = False
            except Exception:
                pass

        # 2) Stop active Video stream whenever entering music/radio/video/map/watch_face
        if target_mode in ("music", "radio", "video", "map", "watch_face", "watch_face_keep_music"):
            try:
                import oled_local_worker
                if oled_local_worker.get_local_stream_status().get("active"):
                    import oled_proxy
                    oled_proxy.stop_oled_video_from_app()
                    stopped_visual = True
            except Exception:
                pass

        # 3) Stop active Map stream whenever entering music/radio/video/map/watch_face
        if target_mode in ("music", "radio", "video", "map", "watch_face", "watch_face_keep_music"):
            try:
                import map_navigator
                if map_navigator.get_map_status().get("active"):
                    map_navigator.stop_map()
                    stopped_visual = True
            except Exception:
                pass

        # 4) Abort in-flight MP3 transcode pipes & phone audio on mode switch
        if target_mode in ("music", "radio", "video", "map", "watch_face"):
            try:
                _abort_active_streams()
                stopped_audio = True
            except Exception:
                pass

        # 5) Explicitly stop robot playback when entering video, map, or watch_face
        if ip and target_mode in ("video", "map", "watch_face"):
            try:
                _robot_request(ip, "POST", "/api/control", b'{"action":"stop_media"}', timeout=2.5)
                stopped_audio = True
            except Exception:
                pass

        if stopped_visual:
            time.sleep(0.45)
        elif stopped_audio and target_mode in ("video", "map", "watch_face"):
            time.sleep(0.25)


def proxy_robot_control(payload: dict, *, keep_playlist: bool = False) -> tuple[int, dict]:
    global _ROBOT_CACHE_TS
    if not _LAST_ROBOT_IP:
        _fetch_robot_status(force=True)
    if not _LAST_ROBOT_IP:
        return 503, {"ok": False, "error": "Chưa tìm thấy IP robot trên mạng"}
    # Normalize action names to match ESP32 ota_server.cc exact contract
    norm_payload = dict(payload)
    act = str(norm_payload.get("action", "")).strip()
    if act == "stop":
        norm_payload["action"] = "stop_media"
    elif act == "volume":
        norm_payload["action"] = "set_volume"
    elif act in ("play_music", "play_radio"):
        mode = "radio" if act == "play_radio" else "music"
        _prepare_robot_transition(mode, _LAST_ROBOT_IP, keep_playlist=keep_playlist)
        # If target is a PC (:8890), provide direct stream URL & title/artist so PC ffplay/mpv streams from Mi 10S
        with _ROBOTS_LOCK:
            is_pc = str((_ROBOTS.get(_LAST_ROBOT_IP) or {}).get("type") or "") == "pc"
        if is_pc or _LAST_ROBOT_IP.endswith(":8890"):
            song_val = str(norm_payload.get("song") or "").strip()
            if song_val.startswith("vid:") and not norm_payload.get("url"):
                vid = song_val[4:]
                lan_ip = _get_self_lan_ip(_LAST_ROBOT_IP)
                norm_payload["url"] = f"http://{lan_ip}:{PORT}/stream/{vid}.mp3"
                meta_p = os.path.join(CACHE_DIR, f"{vid}.json")
                if os.path.isfile(meta_p):
                    try:
                        with open(meta_p, encoding="utf-8") as mf:
                            md = json.load(mf)
                        norm_payload.setdefault("title", md.get("title") or vid)
                        norm_payload.setdefault("artist", md.get("artist") or "YouTube")
                        if not norm_payload.get("duration_ms") and md.get("duration"):
                            norm_payload["duration_ms"] = int(md["duration"]) * 1000
                    except Exception:
                        pass
    elif act == "set_display_mode":
        _prepare_robot_transition("watch_face", _LAST_ROBOT_IP)
    elif act == "set_clock_style":
        _prepare_robot_transition("watch_face_keep_music", _LAST_ROBOT_IP, keep_playlist=True)
        wf_id = re.sub(r"[^a-zA-Z0-9_-]", "", str(norm_payload.get("style") or "").strip().lower())
        wf_meta_path = os.path.join(WATCHFACES_DIR, f"{wf_id}.json")
        wf_bin_path = os.path.join(WATCHFACES_DIR, f"{wf_id}.bin")
        if wf_id and os.path.isfile(wf_meta_path) and os.path.isfile(wf_bin_path):
            try:
                with open(wf_meta_path, encoding="utf-8") as f:
                    wf_meta = json.load(f)
                with open(wf_bin_path, "rb") as f:
                    wf_blob = f.read()
                q = urllib.parse.urlencode({
                    "name": wf_id,
                    "w": int(wf_meta.get("w") or 102),
                    "h": int(wf_meta.get("h") or 140),
                    "accent": str(wf_meta.get("accent") or "F97316"),
                })
                st, txt = _robot_request(_LAST_ROBOT_IP, "POST", f"/api/watchface_pack?{q}", wf_blob, timeout=15.0, retries=1)
                body = json.loads(txt) if txt else {}
                body.setdefault("ok", bool(body.get("success", st == 200)))
                _ROBOT_CACHE_TS = 0.0
                return st, body
            except Exception as exc:
                return 502, {"ok": False, "error": f"Không đẩy được mặt đồng hồ {wf_id} ({_LAST_ROBOT_IP}): {exc}"}
    try:
        raw = json.dumps(norm_payload, ensure_ascii=False).encode("utf-8")
        status, text = _robot_request(_LAST_ROBOT_IP, "POST", "/api/control", raw, timeout=4.0)
        body = json.loads(text) if text else {}
        body.setdefault("ok", bool(body.get("success", status == 200)))
        _ROBOT_CACHE_TS = 0.0  # force next poll to fetch fresh state
        return status, body
    except Exception as exc:
        return 502, {"ok": False, "error": f"Không gọi được robot ({_LAST_ROBOT_IP}): {exc}"}


def phone_stop_song() -> None:
    global _PHONE_PROCS
    for p in _PHONE_PROCS:
        try:
            p.terminate()
        except Exception:
            pass
    _PHONE_PROCS = []


def phone_play_song(song: str) -> dict:
    def _bg() -> None:
        phone_stop_song()
        try:
            meta = resolve_metadata(song, "")
            vid = meta["audio_url"].split("/")[-1][:-4]
            fpath = os.path.join(CACHE_DIR, f"{vid}.mp3")
            if os.path.isfile(fpath) and os.path.getsize(fpath) > 4096:
                p = subprocess.Popen(["mpv", "--no-video", "--really-quiet", fpath])
                _PHONE_PROCS.append(p)
                return
            with _STATE_LOCK:
                pending = _PENDING.get(vid)
            if not pending:
                return
            dl = subprocess.Popen(
                ["yt-dlp", "--no-playlist", "-q", "-f", "ba/b", "-o", "-", pending["video_url"]],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            )
            mpv = subprocess.Popen(["mpv", "--no-video", "--really-quiet", "-"], stdin=dl.stdout)
            if dl.stdout:
                dl.stdout.close()
            _PHONE_PROCS.extend([dl, mpv])
        except Exception as exc:
            print(f"[{_ts()}] [PHONE PLAY ERR] {exc}", flush=True)

    threading.Thread(target=_bg, daemon=True).start()
    return {"ok": True, "message": f"Đang phát '{song}' trên loa Mi 10S..."}


def _load_notes() -> list[dict]:
    if not os.path.isfile(NOTES_PATH):
        return []
    try:
        with open(NOTES_PATH, encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, list) else []
    except Exception:
        return []


def _save_notes(notes: list[dict]) -> None:
    tmp = NOTES_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(notes[-50:], f, ensure_ascii=False, indent=2)
    os.replace(tmp, NOTES_PATH)


def mutate_notes(payload: dict) -> dict:
    action = str(payload.get("action", "")).strip()
    with _NOTES_LOCK:
        notes = _load_notes()
        if action == "add":
            text = str(payload.get("text", "")).strip()
            if text:
                notes.append({"time": time.strftime("%d/%m %H:%M"), "text": text})
                _save_notes(notes)
        elif action == "delete":
            idx = int(payload.get("index", -1))
            if 0 <= idx < len(notes):
                notes.pop(idx)
                _save_notes(notes)
        elif action == "clear":
            _save_notes([])
            notes = []
    return {"ok": True, "items": notes}


def list_reminders() -> list[dict]:
    with _REMINDERS_LOCK:
        items = [
            {"id": rid, "message": r["message"], "due_str": r["due_str"], "due_ts": r["due_ts"]}
            for rid, r in _REMINDERS.items()
        ]
    items.sort(key=lambda x: x["due_ts"])
    return items


def _parse_reminder_delay_seconds(payload: dict, now: float) -> float | None:
    """Resolve reminder delay in seconds from in_seconds, in_minutes, minutes, time (HH:MM), or at_ts."""
    if payload.get("in_seconds") is not None and str(payload.get("in_seconds")).strip() != "":
        try:
            return float(payload["in_seconds"])
        except (TypeError, ValueError):
            return None
    if payload.get("in_minutes") is not None and str(payload.get("in_minutes")).strip() != "":
        try:
            return float(payload["in_minutes"]) * 60.0
        except (TypeError, ValueError):
            return None
    if payload.get("minutes") is not None and str(payload.get("minutes")).strip() != "":
        try:
            return float(payload["minutes"]) * 60.0
        except (TypeError, ValueError):
            return None
    raw_time = str(payload.get("time", "")).strip()
    if raw_time:
        m = re.match(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?$", raw_time)
        if not m:
            return None
        hh, mm, ss = int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)
        if not (0 <= hh <= 23 and 0 <= mm <= 59 and 0 <= ss <= 59):
            return None
        lt = time.localtime(now)
        target_struct = time.struct_time((lt.tm_year, lt.tm_mon, lt.tm_mday, hh, mm, ss, lt.tm_wday, lt.tm_yday, lt.tm_isdst))
        target_ts = time.mktime(target_struct)
        if target_ts <= now:
            target_ts += 86400.0
        return target_ts - now
    raw_ts = payload.get("at_ts", payload.get("trigger_ts"))
    if raw_ts is not None and str(raw_ts).strip() != "":
        try:
            return float(raw_ts) - now
        except (TypeError, ValueError):
            return None
    return None


def mutate_reminders(payload: dict) -> dict:
    action = str(payload.get("action", "")).strip().lower() or "add"
    if action == "delete":
        rid = str(payload.get("id", ""))
        with _REMINDERS_LOCK:
            rem = _REMINDERS.pop(rid, None)
        if rem and rem.get("timer"):
            rem["timer"].cancel()
        try:
            import reminder_tts
            reminder_tts.cleanup_reminder_audio(rid, CACHE_DIR)
        except Exception:
            pass
        return {"ok": True, "items": list_reminders()}

    if action == "add":
        message = str(payload.get("message") or payload.get("text") or "").strip()
        now = time.time()
        delay_sec = _parse_reminder_delay_seconds(payload, now)
        if not message or delay_sec is None or delay_sec <= 0 or delay_sec > 86400:
            return {"ok": False, "error": "Nội dung trống hoặc thời gian không hợp lệ (1 giây - 24 giờ)"}
        rid = hashlib.sha1(f"{now}:{message}".encode()).hexdigest()[:10]
        due_ts = now + delay_sec
        due_str = time.strftime("%H:%M", time.localtime(due_ts))

        def _prebuild() -> None:
            try:
                import reminder_tts
                reminder_tts.build_reminder_mp3(rid, message, CACHE_DIR)
            except Exception as exc:
                print(f"[{_ts()}] [REMINDER TTS PREBUILD ERROR] {exc}", flush=True)

        threading.Thread(target=_prebuild, daemon=True).start()

        def _fire() -> None:
            with _REMINDERS_LOCK:
                _REMINDERS.pop(rid, None)
            print(f"[{_ts()}] [APP REMINDER FIRED] {message}", flush=True)

            def _speak_robot() -> None:
                try:
                    import reminder_tts
                    ok = reminder_tts.announce_reminder_on_robot(
                        rid, message, CACHE_DIR, robot_ip=_LAST_ROBOT_IP, server_port=PORT
                    )
                    print(f"[{_ts()}] [REMINDER ROBOT SPEAK] ok={ok}", flush=True)
                    reminder_tts.cleanup_reminder_audio(rid, CACHE_DIR, delay_sec=60.0)
                except Exception as exc:
                    print(f"[{_ts()}] [REMINDER ROBOT ERROR] {exc}", flush=True)

            threading.Thread(target=_speak_robot, daemon=True).start()

            cmds = [
                ["termux-vibrate", "-f", "-d", "1500"],
                ["termux-notification", "--title", "Nhắc việc Xiaozhi", "--content", message, "--priority", "max", "--vibrate", "500,300,500", "--sound"],
            ]
            if os.path.isfile(ALARM_WAV):
                cmds.append(["mpv", "--no-video", "--really-quiet", ALARM_WAV])
            for c in cmds:
                try:
                    subprocess.Popen(c, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                except Exception:
                    pass

        t = threading.Timer(delay_sec, _fire)
        t.daemon = True
        t.start()
        with _REMINDERS_LOCK:
            _REMINDERS[rid] = {"message": message, "due_str": due_str, "due_ts": due_ts, "timer": t}
        return {
            "ok": True,
            "id": rid,
            "due_str": due_str,
            "due_ts": due_ts,
            "message": f"Đã hẹn nhắc lúc {due_str}: {message} (báo trên loa Robot)",
            "items": list_reminders(),
        }

    return {"ok": False, "error": "action không hợp lệ"}


def handle_phone_control(payload: dict) -> dict:
    """Unified Phone Control endpoint for Companion App & voice commands."""
    import phone_device

    action = str(payload.get("action") or "").strip().lower()
    if action == "torch":
        msg = phone_device.phone_torch({"on": bool(payload.get("on", True))})
    elif action == "find":
        msg = phone_device.phone_find()
    elif action == "battery":
        msg = phone_device.phone_battery()
    elif action == "notifications":
        msg = phone_device.phone_notifications({"limit": int(payload.get("limit") or 5), "app": str(payload.get("app") or "")})
    elif action == "volume":
        msg = phone_device.phone_volume({"percent": int(payload.get("percent") or 70), "stream": str(payload.get("stream") or "music")})
    elif action in ("call_log", "find_contact", "call", "sms_read", "sms_send"):
        msg = phone_device.phone_comms(payload)
    else:
        msg = phone_device.phone_utility(payload)
    return {"ok": True, "action": action, "message": msg}


def handle_medical_qa(payload: dict) -> dict:
    """Medical Q&A endpoint for Companion App (strictly splits Internal DoAn2 vs Public Medical Web)."""
    mode = str(payload.get("mode") or "internal").strip().lower()
    query = str(payload.get("query") or "").strip()
    speak = bool(payload.get("speak", False))
    user_role = str(payload.get("user_role") or "nurse").strip().lower()

    if mode != "details" and not query:
        return {"ok": False, "error": "Chưa nhập câu hỏi y tế."}

    import termux_bridge

    t0 = time.monotonic()
    if mode == "web":
        answer = termux_bridge.tool_medical_web_search({"query": query})
        source = "web"
        source_label = "Tra cứu Y khoa Web công khai"
    elif mode == "details":
        answer = termux_bridge.tool_read_more_details()
        source = "internal"
        source_label = "Chi tiết Y tế nội bộ DoAn2"
    else:
        raw = termux_bridge.tool_ask_medical_copilot({"query": query, "user_role": user_role})
        answer = raw if raw.startswith("[Nguồn:") else f"[Nguồn: Tra cứu Y tế nội bộ DoAn2] {raw}"
        source = "internal"
        source_label = "Hệ thống Y tế nội bộ DoAn2"

    spoken = False
    if speak and answer and _LAST_ROBOT_IP:
        try:
            import reminder_tts
            rid = f"med_{int(time.time())}"
            clean = re.sub(r"^\[Nguồn:[^\]]+\]\s*", "", answer).strip()[:320]
            if clean:
                threading.Thread(
                    target=lambda: (
                        reminder_tts.build_reminder_mp3(rid, clean, CACHE_DIR),
                        reminder_tts.announce_reminder_on_robot(
                            rid, clean, CACHE_DIR, robot_ip=_LAST_ROBOT_IP, server_port=PORT
                        ),
                        reminder_tts.cleanup_reminder_audio(rid, CACHE_DIR, delay_sec=45.0),
                    ),
                    daemon=True,
                ).start()
                spoken = True
        except Exception:
            spoken = False

    return {
        "ok": True,
        "mode": mode,
        "source": source,
        "source_label": source_label,
        "query": query,
        "answer": answer,
        "spoken": spoken,
        "elapsed_ms": int(round((time.monotonic() - t0) * 1000)),
    }


def handle_voice_command(text: str) -> dict:
    """Deterministic Vietnamese voice-intent router for Robot MCP / Companion voice control."""
    raw = str(text or "").strip()
    if not raw:
        return {"ok": False, "intent": "unknown", "error": "Chưa có nội dung câu lệnh"}
    low = re.sub(r"\s+", " ", raw.lower())

    # 1. Reminder intent (check first so phrases like "nhắc tôi 5 phút nữa tắt đèn" don't trigger LED)
    rem_dur = re.search(r"(\d+(?:[.,]\d+)?)\s*(phút|giây|giờ|tiếng)\b", low)
    if rem_dur and any(k in low for k in ("nhắc", "hẹn", "báo thức", "đếm ngược")):
        qty = float(rem_dur.group(1).replace(",", "."))
        unit = rem_dur.group(2)
        if unit == "giây":
            delay_payload = {"action": "add", "in_seconds": int(round(qty))}
        elif unit in ("giờ", "tiếng"):
            delay_payload = {"action": "add", "in_minutes": qty * 60.0}
        else:
            delay_payload = {"action": "add", "in_minutes": qty}

        # Extract reminder content by stripping trigger prefix & duration clause
        msg = raw
        msg = re.sub(r"(?i)^\s*(?:đặt\s+)?(?:nhắc\s+nhở|nhắc\s+việc|nhắc\s+tôi|nhắc\s+mình|nhắc|hẹn\s+giờ|hẹn|báo\s+thức|đếm\s+ngược)\b\s*", "", msg)
        msg = re.sub(r"(?i)\b(?:sau|trong|khoảng)?\s*\d+(?:[.,]\d+)?\s*(?:phút|giây|giờ|tiếng)\s*(?:nữa|sau|tới)?\b", " ", msg)
        msg = re.sub(r"(?i)^\s*(?:là|rằng|để|đi|:|,|-)+\s*", "", msg)
        msg = re.sub(r"\s+", " ", msg).strip(" .,:;-")
        if not msg:
            msg = "Đến giờ nhắc việc"

        delay_payload["text"] = msg
        res = mutate_reminders(delay_payload)
        return {
            "ok": bool(res.get("ok")),
            "intent": "reminder",
            "reminder": res,
            "message": res.get("message") or res.get("error", ""),
        }

    # 2. Battery status query
    if any(k in low for k in ("bao nhiêu pin", "kiểm tra pin", "xem pin", "phần trăm pin", "mức pin", "pin còn", "pin robot")):
        st = _fetch_robot_status(force=True)
        if not isinstance(st, dict):
            return {"ok": False, "intent": "battery", "error": "Không kết nối được robot để kiểm tra pin"}
        raw_lvl = st.get("battery_level", st.get("battery_percent", st.get("battery")))
        charging = bool(st.get("battery_charging", st.get("charging", False)))
        supported = bool(st.get("battery_supported", raw_lvl is not None))
        if not supported or raw_lvl is None:
            return {
                "ok": True,
                "intent": "battery",
                "battery_supported": False,
                "battery_level": None,
                "battery_charging": False,
                "message": "Robot hiện tại không hỗ trợ đo pin (đang dùng nguồn trực tiếp).",
            }
        pct = max(0, min(100, int(round(float(raw_lvl)))))
        chg_label = "đang sạc" if charging else "không sạc"
        return {
            "ok": True,
            "intent": "battery",
            "battery_supported": True,
            "battery_level": pct,
            "battery_charging": charging,
            "message": f"Pin robot hiện còn {pct}% ({chg_label}).",
        }

    # 2b. Google Maps Mini Navigator (Mi 10S GPS -> Robot LCD :8891)
    if any(k in low for k in ("tắt bản đồ", "đóng bản đồ", "dừng bản đồ", "tắt google map", "tắt map")):
        import map_navigator
        res = map_navigator.stop_map()
        return {"ok": True, "intent": "map_stop", **res}

    if any(k in low for k in ("phóng to bản đồ", "zoom to bản đồ", "zoom bản đồ to")):
        import map_navigator
        res = map_navigator.set_map_zoom(delta=1)
        return {"intent": "map_zoom", **res}

    if any(k in low for k in ("thu nhỏ bản đồ", "zoom nhỏ bản đồ", "zoom bản đồ nhỏ")):
        import map_navigator
        res = map_navigator.set_map_zoom(delta=-1)
        return {"intent": "map_zoom", **res}

    if any(k in low for k in ("chỉ đường", "dẫn đường", "mở bản đồ", "xem bản đồ", "bật bản đồ", "mở google map", "bật google map", "xem google map")):
        import map_navigator
        dest = ""
        m_dest = re.search(r"(?:chỉ đường|dẫn đường)\s+(?:tới|đến|đi|ra|về)?\s*(.+)", raw, re.IGNORECASE)
        if m_dest:
            dest = m_dest.group(1).strip(" .?!,")
        _, active_w, active_h = get_robot_stream_target(_LAST_ROBOT_IP)
        res = map_navigator.start_map(
            robot_ip=_LAST_ROBOT_IP,
            screen_width=active_w or 284,
            screen_height=active_h or 240,
            destination=dest,
        )
        return {"intent": "map_start", **res}

    # 3. Media Stop (music + OLED/LCD video + map)
    if any(k in low for k in ("dừng nhạc", "tắt nhạc", "ngừng nhạc", "tắt video", "dừng video", "ngừng video", "dừng phát", "tắt phát")):
        music_res = stop_everything()
        try:
            import map_navigator
            map_navigator.stop_map()
        except Exception:
            pass
        video_res: dict = {"ok": True}
        try:
            import oled_proxy
            _, video_res = oled_proxy.stop_oled_video_from_app()
        except Exception as exc:
            video_res = {"ok": False, "error": str(exc)}
        return {
            "ok": True,
            "intent": "media_stop",
            "music": music_res,
            "video": video_res,
            "message": "Đã dừng nhạc và video.",
        }

    # 4. Watch faces & display modes
    watch_face_rules: list[tuple[tuple[str, ...], dict, str]] = [
        (("đồng hồ radar", "mặt radar", "radar", "ra đa"), {"action": "set_clock_style", "style": "radar"}, "đồng hồ radar"),
        (("đồng hồ kim", "mặt kim", "analog"), {"action": "set_clock_style", "style": "analog"}, "đồng hồ kim"),
        (("đồng hồ số", "mặt số", "digital"), {"action": "set_clock_style", "style": "digital"}, "đồng hồ số"),
        (("đồng hồ tối giản", "tối giản", "minimal"), {"action": "set_clock_style", "style": "minimal"}, "đồng hồ tối giản"),
        (("đồng hồ để bàn", "để bàn", "desk"), {"action": "set_clock_style", "style": "desk"}, "đồng hồ để bàn"),
        (("phi hành gia", "astro"), {"action": "set_clock_style", "style": "astro"}, "đồng hồ phi hành gia"),
        (("mặt robot", "khuôn mặt robot", "mặt mắt"), {"action": "set_display_mode", "mode": "face"}, "mặt robot"),
        (("chữ và mắt", "chữ + mắt", "wechat"), {"action": "set_display_mode", "mode": "wechat"}, "chữ và mắt"),
    ]
    for keywords, ctrl_payload, label in watch_face_rules:
        if any(k in low for k in keywords):
            code, body = proxy_robot_control(ctrl_payload)
            ok = code == 200 and bool(body.get("ok", True))
            return {
                "ok": ok,
                "intent": "watch_face",
                "control": ctrl_payload,
                "robot": body,
                "message": f"Đã chuyển sang {label}." if ok else body.get("error", f"Không chuyển được sang {label}"),
            }

    # 5. LED control
    if any(k in low for k in ("bật đèn", "mở đèn", "tắt đèn")):
        enabled = not ("tắt đèn" in low)
        ctrl_payload = {"action": "set_led", "enabled": enabled}
        code, body = proxy_robot_control(ctrl_payload)
        ok = code == 200 and bool(body.get("ok", True))
        return {
            "ok": ok,
            "intent": "led",
            "enabled": enabled,
            "control": ctrl_payload,
            "robot": body,
            "message": ("Đã bật đèn LED." if enabled else "Đã tắt đèn LED.") if ok else body.get("error", "Không điều khiển được đèn LED"),
        }

    # 6. Brightness control
    if any(k in low for k in ("độ sáng", "tăng sáng", "giảm sáng", "sáng hơn", "tối hơn", "tối đi")):
        m_num = re.search(r"(\d{1,3})\s*%?", low)
        if m_num:
            pct = max(0, min(100, int(m_num.group(1))))
        elif any(k in low for k in ("tối đa", "cao nhất", "hết cỡ")):
            pct = 100
        elif any(k in low for k in ("thấp nhất", "tối thiểu")):
            pct = 10
        else:
            st = _fetch_robot_status()
            cur = int(st.get("brightness", 60)) if isinstance(st, dict) and st.get("brightness") is not None else 60
            if any(k in low for k in ("tăng", "sáng hơn", "sáng lên")):
                pct = min(100, cur + 20)
            else:
                pct = max(10, cur - 20)
        ctrl_payload = {"action": "set_brightness", "brightness": pct}
        code, body = proxy_robot_control(ctrl_payload)
        ok = code == 200 and bool(body.get("ok", True))
        return {
            "ok": ok,
            "intent": "brightness",
            "brightness": pct,
            "control": ctrl_payload,
            "robot": body,
            "message": f"Đã đặt độ sáng {pct}%." if ok else body.get("error", "Không chỉnh được độ sáng"),
        }

    # 7. Volume control
    if any(k in low for k in ("âm lượng", "tắt tiếng", "im tiếng", "to hơn", "to lên", "nhỏ hơn", "nhỏ đi", "nhỏ xuống")) or (
        any(k in low for k in ("loa", "tiếng")) and any(k in low for k in ("tăng", "giảm", "to", "nhỏ", "%"))
    ):
        m_num = re.search(r"(\d{1,3})\s*%?", low)
        if any(k in low for k in ("tắt tiếng", "im tiếng")):
            vol = 0
        elif m_num:
            vol = max(0, min(100, int(m_num.group(1))))
        elif any(k in low for k in ("tối đa", "to nhất", "hết cỡ")):
            vol = 100
        else:
            st = _fetch_robot_status()
            cur = int(st.get("volume", 50)) if isinstance(st, dict) and st.get("volume") is not None else 50
            if any(k in low for k in ("tăng", "to hơn", "to lên")):
                vol = min(100, cur + 15)
            else:
                vol = max(0, cur - 15)
        ctrl_payload = {"action": "set_volume", "volume": vol}
        code, body = proxy_robot_control(ctrl_payload)
        ok = code == 200 and bool(body.get("ok", True))
        return {
            "ok": ok,
            "intent": "volume",
            "volume": vol,
            "control": ctrl_payload,
            "robot": body,
            "message": f"Đã đặt âm lượng {vol}%." if ok else body.get("error", "Không chỉnh được âm lượng"),
        }

    # 8. YouTube video playback ("mở video ...", "chiếu video ...", "xem youtube ...")
    m_vid = re.search(r"(?:mở|bật|chiếu|xem|phát)\s+(?:video|youtube|mv)\s+(.+)", raw, re.IGNORECASE)
    if m_vid:
        q = m_vid.group(1).strip(" .?!,")
        if q:
            try:
                import map_navigator
                map_navigator.stop_map()
            except Exception:
                pass
            import oled_proxy
            active_type, active_w, active_h = get_robot_stream_target(_LAST_ROBOT_IP)
            st, body = oled_proxy.start_oled_video_from_app(
                {"query": q, "mode": "sync"},
                robot_ip=_LAST_ROBOT_IP,
                target_type=active_type,
                screen_width=active_w,
                screen_height=active_h,
            )
            return {
                "ok": st == 200 and bool(body.get("ok", True)),
                "intent": "video_play",
                "video": body,
                "message": body.get("message") or body.get("error") or f"Đang mở video '{q}'",
            }

    # 9. Music playback & next track ("phát nhạc ...", "mở bài ...", "chuyển bài")
    if any(k in low for k in ("chuyển bài", "bài tiếp theo", "bài kế tiếp", "next bài", "qua bài")):
        res = control_playlist({"action": "next"})
        return {"ok": bool(res.get("ok", True)), "intent": "music_next", "message": res.get("message") or "Đang chuyển bài tiếp theo."}

    m_mus = re.search(r"(?:phát|mở|bật|nghe)\s+(?:nhạc|bài hát|bài)\s+(.+)", raw, re.IGNORECASE)
    if m_mus:
        q = m_mus.group(1).strip(" .?!,")
        if q:
            st, res = play_exact_item({"query": q, "target": "robot"})
            return {
                "ok": st == 200 and bool(res.get("ok", True)),
                "intent": "music_play",
                "music": res,
                "message": res.get("message") or res.get("error") or f"Đang phát bài '{q}'",
            }

    # 10. Medical Q&A (clearly split Web Medical Search vs Internal DoAn2)
    if any(k in low for k in ("tra web y khoa", "tìm web y khoa", "tìm trên mạng y tế", "phác đồ who", "phác đồ quốc tế", "pubmed")):
        res = handle_medical_qa({"query": raw, "mode": "web", "speak": False})
        return {"intent": "medical_web", **res, "message": res.get("answer") or res.get("error", "")}

    if any(k in low for k in ("hỏi y tế", "tra cứu thuốc", "tồn kho", "tương tác thuốc", "liều dùng", "bhyt", "chỉ định", "chống chỉ định", "paracetamol", "warfarin", "aspirin")):
        res = handle_medical_qa({"query": raw, "mode": "internal", "speak": False})
        return {"intent": "medical_internal", **res, "message": res.get("answer") or res.get("error", "")}

    return {"ok": False, "intent": "unknown", "error": f"Chưa nhận diện được lệnh giọng nói: '{raw}'"}


def _load_favorites() -> None:
    global _FAVORITES
    if os.path.isfile(FAVORITES_PATH):
        try:
            with open(FAVORITES_PATH, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, list):
                _FAVORITES = {str(x) for x in data}
        except Exception:
            _FAVORITES = set()


def _save_favorites() -> None:
    tmp = FAVORITES_PATH + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(sorted(_FAVORITES), f, ensure_ascii=False)
        os.replace(tmp, FAVORITES_PATH)
    except Exception:
        pass


def _is_protected(vid: str) -> bool:
    if vid in _FAVORITES:
        return True
    meta_path = os.path.join(CACHE_DIR, f"{vid}.json")
    if os.path.isfile(meta_path):
        try:
            with open(meta_path, encoding="utf-8") as f:
                return bool(json.load(f).get("uploaded"))
        except Exception:
            pass
    return False


def _list_cached_items() -> tuple[list[dict], int, int]:
    songs = []
    seen_titles = set()
    total_bytes = 0
    raw_count = 0
    for name in os.listdir(CACHE_DIR):
        if name.endswith(".mp3") and ".tmp" not in name and not name.startswith("rem_") and not name.startswith("."):
            fpath = os.path.join(CACHE_DIR, name)
            vid = name[:-4]
            try:
                st = os.stat(fpath)
                total_bytes += st.st_size
                raw_count += 1
                meta_path = fpath[:-4] + ".json"
                title, artist, duration, uploaded = vid, "", 0, False
                if os.path.isfile(meta_path):
                    with open(meta_path, encoding="utf-8") as f:
                        m = json.load(f)
                        title = m.get("title") or title
                        artist = m.get("artist") or ""
                        duration = int(m.get("duration") or 0)
                        uploaded = bool(m.get("uploaded"))
                fav = vid in _FAVORITES
                songs.append((
                    1 if fav else 0,
                    st.st_mtime,
                    {
                        "id": vid,
                        "title": title,
                        "artist": artist,
                        "duration": duration,
                        "favorite": fav,
                        "uploaded": uploaded,
                    },
                ))
            except Exception:
                pass
    songs.sort(key=lambda x: (x[0], x[1]), reverse=True)
    dedup_items = []
    for _, _, item in songs:
        key = item["title"].strip().lower()
        if key not in seen_titles:
            seen_titles.add(key)
            dedup_items.append(item)
    return dedup_items, raw_count, total_bytes


def _is_youtube_url(text: str) -> bool:
    return bool(re.match(r"^https?://(www\.|m\.)?(youtube\.com|youtu\.be)/", text.strip(), re.I))


def _score_entry(entry: dict, query: str) -> int:
    q = query.lower()
    title = str(entry.get("title") or "").lower()
    dur = int(entry.get("duration") or 0)
    score = 0
    if 90 <= dur <= 540:
        score += 30
    elif 0 < dur < 60 or dur > 900:
        score -= 25
    for good in ("official", "mv", "audio", "lyric", "lyrics", "zing mp3"):
        if good in title:
            score += 12
    for bad in ("vũ đoàn", "karaoke", "reaction", "live", "cover", "remix", "1 hour", "sped up", "slowed"):
        if bad in title and bad not in q:
            score -= 22
    return score


def search_youtube(query: str, limit: int = 5) -> list[dict]:
    q = query.strip()
    if not q:
        return []
    target = q if _is_youtube_url(q) else f"ytsearch{limit}:{q}"
    info = None
    if yt_dlp is not None:
        try:
            opts = {
                "quiet": True,
                "no_warnings": True,
                "noplaylist": True,
                "extract_flat": "in_playlist",
            }
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(target, download=False)
        except Exception:
            info = None
    if info is None:
        cmd = [
            "yt-dlp",
            "--no-playlist",
            "--dump-single-json",
            "--flat-playlist",
            target,
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        if res.returncode != 0 or not res.stdout.strip():
            raise RuntimeError(f"yt-dlp search failed: {res.stderr[-180:]}")
        info = json.loads(res.stdout)
    entries = info.get("entries") if isinstance(info.get("entries"), list) else [info]
    results = []
    for e in entries:
        if not isinstance(e, dict):
            continue
        raw_id = str(e.get("id") or "")
        vid = _safe_id(raw_id, f"{q}:{len(results)}")
        url = e.get("url") or e.get("webpage_url") or (f"https://www.youtube.com/watch?v={raw_id}" if raw_id else "")
        if url and not url.startswith("http"):
            url = f"https://www.youtube.com/watch?v={url}"
        if not url:
            continue
        results.append({
            "id": vid,
            "title": e.get("title") or q,
            "artist": e.get("artist") or e.get("uploader") or e.get("channel") or "YouTube",
            "duration": int(e.get("duration") or 0),
            "url": url,
        })
    top = results[:limit]
    # Pre-resolve direct CDN URLs for top 2 results in background so 1st tap starts in <1s!
    if top:
        def _prewarm_search(items_snap: list[dict]) -> None:
            for it in items_snap[:2]:
                _get_or_extract_direct_url(it["id"], it["url"])
        threading.Thread(target=_prewarm_search, args=(list(top),), daemon=True).start()
    return top


def _get_or_extract_direct_url(vid: str, video_url: str) -> str:
    """Single-flight direct audio URL extraction with 15-min RAM cache."""
    now = time.time()
    ev = None
    is_owner = False
    with _STATE_LOCK:
        hit = _DIRECT_AUDIO_CACHE.get(vid)
        if hit and (now - hit[0]) < _DIRECT_AUDIO_CACHE_TTL_S:
            return hit[1]
        ev = _EXTRACTION_EVENTS.get(vid)
        if ev is None:
            ev = threading.Event()
            _EXTRACTION_EVENTS[vid] = ev
            is_owner = True
    if not is_owner and ev is not None:
        ev.wait(timeout=8.0)
        with _STATE_LOCK:
            hit = _DIRECT_AUDIO_CACHE.get(vid)
            return hit[1] if hit else ""
    try:
        du = _extract_direct_audio_url(video_url)
        if du:
            with _STATE_LOCK:
                _DIRECT_AUDIO_CACHE[vid] = (time.time(), du)
        return du
    finally:
        with _STATE_LOCK:
            _EXTRACTION_EVENTS.pop(vid, None)
        if ev is not None:
            ev.set()


def _extract_direct_audio_url(video_url: str) -> str:
    """Fast in-process audio stream URL extraction (default client, no broken android/ios SABR)."""
    if yt_dlp is None:
        return ""
    try:
        opts = {
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "format": "ba/b",
        }
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(video_url, download=False)
        if isinstance(info, dict) and isinstance(info.get("entries"), list) and info["entries"]:
            info = info["entries"][0]
        if isinstance(info, dict):
            return str(info.get("url") or "")
    except Exception:
        return ""
    return ""


def play_exact_item(payload: dict) -> tuple[int, dict]:
    raw_id = str(payload.get("id") or "").strip()
    if raw_id.startswith("vid:"):
        raw_id = raw_id[4:]
    if raw_id.endswith(".mp3"):
        raw_id = raw_id[:-4]
    url = str(payload.get("url") or "").strip()
    if not raw_id and url:
        m_yt = re.search(r"(?:v=|youtu\.be/)([A-Za-z0-9_-]{11})", url)
        if m_yt:
            raw_id = m_yt.group(1)
    vid = _safe_id(raw_id, str(payload.get("title") or url or "song"))
    title = str(payload.get("title") or vid).strip()
    artist = str(payload.get("artist") or "YouTube").strip()
    duration = int(payload.get("duration") or 0)
    target = str(payload.get("target") or "robot").strip().lower()

    # Stop any active map/video before starting robot music so LCD MusicVisualizer never skips/blanks
    if target == "robot":
        had_screen_stream = False
        try:
            import map_navigator
            if map_navigator.get_map_status().get("active"):
                map_navigator.stop_map()
                had_screen_stream = True
        except Exception:
            pass
        try:
            import oled_proxy
            if oled_proxy.get_oled_video_status().get("active"):
                oled_proxy.stop_oled_video_from_app()
                had_screen_stream = True
        except Exception:
            pass
        if had_screen_stream:
            time.sleep(0.15)

    if url:
        resolved_video_url = url
    elif re.fullmatch(r"[A-Za-z0-9_-]{11}", vid):
        resolved_video_url = f"https://www.youtube.com/watch?v={vid}"
    else:
        resolved_video_url = f"ytsearch1:{title}"

    meta = {
        "title": title,
        "artist": artist,
        "duration": duration,
        "audio_url": f"/stream/{vid}.mp3",
        "video_url": resolved_video_url,
    }
    meta_path = os.path.join(CACHE_DIR, f"{vid}.json")
    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False)
    with _STATE_LOCK:
        _PENDING[vid] = {"video_url": resolved_video_url, "meta": meta, "ts": time.time()}

    # Pre-resolve direct audio CDN URL in background while command travels to robot
    mp3_path = os.path.join(CACHE_DIR, f"{vid}.mp3")
    if not (os.path.isfile(mp3_path) and os.path.getsize(mp3_path) > 4096):
        threading.Thread(
            target=_get_or_extract_direct_url,
            args=(vid, resolved_video_url),
            daemon=True,
        ).start()

    if target == "phone":
        return 200, phone_play_song(f"vid:{vid}")
    ctrl_payload = {"action": "play_music", "song": f"vid:{vid}", "artist": ""}
    if duration > 0:
        ctrl_payload["duration_ms"] = int(duration) * 1000
    st, body = proxy_robot_control(ctrl_payload, keep_playlist=True)
    if st == 200 and body.get("ok"):
        with _PL_LOCK:
            hist = _PL_STATE.setdefault("history", [])
            if not hist or hist[-1] != vid:
                hist.append(vid)
                if len(hist) > 30:
                    del hist[:-30]
            _PL_STATE["current"] = {"id": vid, "title": title, "artist": artist, "duration": duration}
            _PL_STATE["up_next"] = None
            if _PL_STATE.get("autoplay", True):
                _PL_STATE["stop"] = False
                _PL_STATE["skip"] = False
                _PL_STATE["active"] = True
                _PL_STATE["monitor_only"] = True
                need_start = not _PL_WORKER_RUNNING
                need_prefetch = True
            else:
                need_start = False
                need_prefetch = False
        if need_prefetch:
            threading.Thread(target=_prefetch_up_next_bg, args=(vid, title, artist), daemon=True).start()
        if need_start:
            threading.Thread(target=_robot_playlist_worker, daemon=True).start()
    return st, body


def _prefetch_up_next_bg(vid: str, title: str = "", artist: str = "") -> None:
    try:
        picked = _fetch_youtube_related(vid, title, artist)
        if not picked:
            return
        with _PL_LOCK:
            cur = _PL_STATE.get("current") or {}
            if cur.get("id") == vid and _PL_STATE.get("autoplay", True):
                _PL_STATE["up_next"] = picked
                print(f"[{_ts()}] [AUTOPLAY PREFETCH] Queued: {picked.get('title')} ({picked.get('id')})", flush=True)
    except Exception:
        pass


def _fetch_youtube_related(vid: str, title: str = "", artist: str = "") -> dict | None:
    """Discover a random related YouTube track (like YT Autoplay) or fallback to random cached item."""
    with _PL_LOCK:
        recent = set(_PL_STATE.get("history", []))
    if vid:
        recent.add(vid)

    candidates: list[dict] = []
    # Strategy A: YouTube Mix / Up-Next playlist (RD<vid>)
    if vid and re.fullmatch(r"[A-Za-z0-9_-]{11}", vid) and yt_dlp is not None:
        try:
            mix_url = f"https://www.youtube.com/watch?v={vid}&list=RD{vid}"
            opts = {
                "quiet": True,
                "no_warnings": True,
                "extract_flat": "in_playlist",
                "playlistend": 12,
                "socket_timeout": 8,
            }
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(mix_url, download=False)
            for e in (info.get("entries") or []):
                if not isinstance(e, dict):
                    continue
                rid = str(e.get("id") or "").strip()
                if not rid:
                    continue
                candidates.append({
                    "id": _safe_id(rid, rid),
                    "title": e.get("title") or rid,
                    "artist": e.get("uploader") or e.get("channel") or "YouTube",
                    "duration": int(e.get("duration") or 0),
                    "url": f"https://www.youtube.com/watch?v={rid}",
                })
        except Exception:
            candidates = []

    # Strategy B: YouTube search by current track title/artist
    if not candidates:
        q = f"{title} {artist}".strip()
        if not q or q == vid:
            q = "nhạc trẻ việt nam hay"
        try:
            candidates = search_youtube(q, limit=10)
        except Exception:
            candidates = []

    fresh = [c for c in candidates if c.get("id") not in recent]
    pool = fresh if fresh else [c for c in candidates if c.get("id") != vid]
    if pool:
        picked = random.choice(pool[:min(6, len(pool))])
    else:
        # Strategy C: Offline fallback from local music cache
        cached, _, _ = _list_cached_items()
        cached_pool = [c for c in cached if c.get("id") not in recent] or [c for c in cached if c.get("id") != vid] or cached
        if not cached_pool:
            return None
        c = random.choice(cached_pool)
        picked = {
            "id": c["id"],
            "title": c.get("title") or c["id"],
            "artist": c.get("artist") or "Cache",
            "duration": int(c.get("duration") or 0),
            "url": f"https://www.youtube.com/watch?v={c['id']}" if re.fullmatch(r"[A-Za-z0-9_-]{11}", c["id"]) else "",
        }

    nvid = picked["id"]
    meta = {
        "title": picked["title"],
        "artist": picked.get("artist") or "YouTube",
        "duration": int(picked.get("duration") or 0),
        "audio_url": f"/stream/{nvid}.mp3",
        "video_url": picked.get("url") or f"ytsearch1:{picked['title']}",
    }
    try:
        with open(os.path.join(CACHE_DIR, f"{nvid}.json"), "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False)
    except Exception:
        pass
    with _STATE_LOCK:
        _PENDING[nvid] = {"video_url": meta["video_url"], "meta": meta, "ts": time.time()}
    mp3_path = os.path.join(CACHE_DIR, f"{nvid}.mp3")
    if meta["video_url"] and not (os.path.isfile(mp3_path) and os.path.getsize(mp3_path) > 4096):
        threading.Thread(target=_get_or_extract_direct_url, args=(nvid, meta["video_url"]), daemon=True).start()
    return picked


def _robot_playlist_worker() -> None:
    global _PL_WORKER_RUNNING
    with _PL_LOCK:
        if _PL_WORKER_RUNNING:
            return
        _PL_WORKER_RUNNING = True
    try:
        first_loop = True
        while True:
            with _PL_LOCK:
                if _PL_STATE["stop"] or (not _PL_STATE["active"] and not _PL_STATE["repeat_one"]):
                    _PL_STATE["active"] = False
                    return
                repeat_one = _PL_STATE["repeat_one"]
                monitor_only = _PL_STATE.pop("monitor_only", False)
                if monitor_only and _PL_STATE.get("current"):
                    cur = _PL_STATE["current"]
                    vid = cur["id"]
                    title = cur["title"]
                    just_monitor = True
                elif _PL_STATE["queue"]:
                    idx = _PL_STATE["index"] % len(_PL_STATE["queue"])
                    _PL_STATE["index"] = idx
                    item = _PL_STATE["queue"][idx]
                    vid = item["id"]
                    title = item["title"]
                    _PL_STATE["current"] = item
                    just_monitor = first_loop and repeat_one and not _PL_STATE["active"]
                elif repeat_one and _LAST_PLAYED_VID:
                    vid = _LAST_PLAYED_VID
                    title = vid
                    just_monitor = first_loop and not _PL_STATE["active"]
                elif _PL_STATE.get("autoplay", True):
                    cur = _PL_STATE.get("current") or {"id": _LAST_PLAYED_VID, "title": "", "artist": ""}
                    just_monitor = False
                    vid = ""
                    title = ""
                else:
                    _PL_STATE["active"] = False
                    return
                _PL_STATE["skip"] = False
                first_loop = False

            if not just_monitor:
                next_dur = 0
                next_artist = ""
                if not vid and _PL_STATE.get("autoplay", True):
                    with _PL_LOCK:
                        picked = _PL_STATE.pop("up_next", None)
                        cur = _PL_STATE.get("current") or {"id": _LAST_PLAYED_VID, "title": "", "artist": ""}
                    if not picked:
                        picked = _fetch_youtube_related(cur.get("id", ""), cur.get("title", ""), cur.get("artist", ""))
                    if not picked:
                        with _PL_LOCK:
                            _PL_STATE["active"] = False
                        return
                    vid = picked["id"]
                    title = picked["title"]
                    next_artist = picked.get("artist", "")
                    next_dur = int(picked.get("duration") or 0)
                    with _PL_LOCK:
                        _PL_STATE["current"] = picked
                        _PL_STATE["up_next"] = None
                        hist = _PL_STATE.setdefault("history", [])
                        if not hist or hist[-1] != vid:
                            hist.append(vid)
                            if len(hist) > 30:
                                del hist[:-30]
                    print(f"[{_ts()}] [AUTOPLAY] Up Next: {title} ({vid})", flush=True)
                    threading.Thread(target=_prefetch_up_next_bg, args=(vid, title, next_artist), daemon=True).start()
                else:
                    print(f"[{_ts()}] [PLAYLIST] Playing ({'repeat-1' if repeat_one else 'queue'}): {title}", flush=True)
                ctrl = {"action": "play_music", "song": f"vid:{vid}", "artist": ""}
                if next_dur > 0:
                    ctrl["duration_ms"] = next_dur * 1000
                proxy_robot_control(ctrl, keep_playlist=True)

            started_playing = False
            for _ in range(35):
                time.sleep(1.0)
                with _PL_LOCK:
                    if _PL_STATE["stop"] or _PL_STATE["skip"]:
                        break
                st = _fetch_robot_status(force=True)
                if st and st.get("is_playing"):
                    started_playing = True
                    break

            idle_ticks = 0
            while started_playing:
                time.sleep(3.0)
                with _PL_LOCK:
                    if _PL_STATE["stop"] or _PL_STATE["skip"] or (not _PL_STATE["active"] and not _PL_STATE["repeat_one"]):
                        break
                st = _fetch_robot_status(force=True)
                if st and not st.get("is_playing"):
                    idle_ticks += 1
                    if idle_ticks >= 2:
                        break
                else:
                    idle_ticks = 0

            with _PL_LOCK:
                if _PL_STATE["stop"] or (not _PL_STATE["active"] and not _PL_STATE["repeat_one"]):
                    _PL_STATE["active"] = False
                    return
                if not _PL_STATE["repeat_one"] or _PL_STATE["skip"]:
                    if _PL_STATE["queue"]:
                        if _PL_STATE.get("shuffle") and len(_PL_STATE["queue"]) > 1:
                            choices = [i for i in range(len(_PL_STATE["queue"])) if i != _PL_STATE["index"]]
                            _PL_STATE["index"] = random.choice(choices)
                        else:
                            next_idx = _PL_STATE["index"] + 1
                            if next_idx >= len(_PL_STATE["queue"]):
                                if _PL_STATE["repeat_mode"] == "all" or _PL_STATE["skip"]:
                                    _PL_STATE["index"] = 0
                                elif _PL_STATE.get("autoplay", True):
                                    _PL_STATE["queue"] = []
                                else:
                                    _PL_STATE["active"] = False
                                    return
                            else:
                                _PL_STATE["index"] = next_idx
    finally:
        with _PL_LOCK:
            _PL_WORKER_RUNNING = False


def stop_everything() -> dict:
    with _PL_LOCK:
        _PL_STATE["stop"] = True
        _PL_STATE["active"] = False
        _PL_STATE["repeat_one"] = False
        _PL_STATE["repeat_mode"] = "off"
    phone_stop_song()
    try:
        import map_navigator
        map_navigator.stop_map()
    except Exception:
        pass
    try:
        import oled_proxy
        oled_proxy.stop_oled_video_from_app()
    except Exception:
        pass
    status, body = proxy_robot_control({"action": "stop_media"})
    _abort_active_streams()
    if status == 200 and body.get("ok"):
        return {"ok": True, "message": "Đã dừng phát nhạc, video và bản đồ"}
    return {"ok": True, "message": "Đã ngắt luồng nhạc, video và bản đồ"}


def control_playlist(payload: dict) -> dict:
    action = str(payload.get("action", "")).strip().lower()
    if action == "stop":
        return stop_everything()

    if action in ("cycle_repeat", "toggle_repeat", "repeat_one"):
        explicit = str(payload.get("mode", "")).strip().lower()
        cycle = {"off": "all", "all": "one", "one": "off"}
        with _PL_LOCK:
            if explicit in ("off", "all", "one"):
                new_mode = explicit
            else:
                new_mode = cycle.get(_PL_STATE.get("repeat_mode", "off"), "off")
            _PL_STATE["repeat_mode"] = new_mode
            _PL_STATE["repeat_one"] = new_mode == "one"
            _PL_STATE["stop"] = False
            need_worker = (new_mode == "one") and not _PL_STATE["active"]
        if need_worker:
            threading.Thread(target=_robot_playlist_worker, daemon=True).start()
        msgs = {
            "off": "Đã tắt lặp lại",
            "all": "Lặp toàn bộ danh sách",
            "one": "Lặp lại 1 bài",
        }
        return {
            "ok": True,
            "repeat_mode": new_mode,
            "repeat_one": new_mode == "one",
            "message": msgs[new_mode],
        }

    if action in ("toggle_autoplay", "autoplay"):
        with _PL_LOCK:
            if "enabled" in payload:
                new_ap = bool(payload.get("enabled"))
            else:
                new_ap = not bool(_PL_STATE.get("autoplay", True))
            _PL_STATE["autoplay"] = new_ap
        return {
            "ok": True,
            "autoplay": new_ap,
            "message": "Đã bật tự phát bài tiếp theo (YouTube Autoplay)" if new_ap else "Đã tắt tự phát bài tiếp theo",
        }

    if action == "next":
        with _PL_LOCK:
            is_active = _PL_STATE["active"]
            if is_active:
                _PL_STATE["skip"] = True
                _PL_STATE["stop"] = False
        if is_active:
            return {"ok": True, "message": "Đang chuyển sang bài tiếp theo..."}
        cur = _PL_STATE.get("current") or {"id": _LAST_PLAYED_VID, "title": "", "artist": ""}
        picked = _fetch_youtube_related(cur.get("id", ""), cur.get("title", ""), cur.get("artist", ""))
        if not picked:
            return {"ok": False, "error": "Không tìm được bài tiếp theo"}
        play_exact_item({"id": picked["id"], "title": picked["title"], "artist": picked.get("artist", ""), "url": picked.get("url", ""), "target": "robot"})
        return {"ok": True, "title": picked["title"], "message": f"Đang phát ngẫu nhiên: {picked['title']}"}

    if action == "start":
        shuffle = bool(payload.get("shuffle", False))
        fav_only = bool(payload.get("favorites_only", False))
        items, _, _ = _list_cached_items()
        if fav_only:
            items = [i for i in items if i["favorite"]]
        if not items:
            return {"ok": False, "error": "Kho nhạc chưa có bài nào để phát"}
        if shuffle:
            random.shuffle(items)
        with _PL_LOCK:
            was_running = _PL_STATE["active"] or _PL_STATE["repeat_one"]
            _PL_STATE["queue"] = items
            _PL_STATE["index"] = 0
            _PL_STATE["shuffle"] = shuffle
            if _PL_STATE.get("repeat_mode") == "one":
                _PL_STATE["repeat_mode"] = "off"
            _PL_STATE["repeat_one"] = False
            _PL_STATE["stop"] = False
            _PL_STATE["skip"] = True
            _PL_STATE["active"] = True
        if not was_running:
            threading.Thread(target=_robot_playlist_worker, daemon=True).start()
        mode = "trộn bài" if shuffle else "phát lần lượt"
        return {"ok": True, "message": f"Đang {mode} {len(items)} bài trên loa Robot"}

    return {"ok": False, "error": "action không hợp lệ"}


def download_to_library(payload: dict) -> tuple[int, dict]:
    """Download & transcode a YouTube track into Mi 10S music_cache in background (zero robot impact)."""
    raw_id = str(payload.get("id") or "").strip()
    if raw_id.startswith("vid:"):
        raw_id = raw_id[4:]
    if raw_id.endswith(".mp3"):
        raw_id = raw_id[:-4]
    url = str(payload.get("url") or "").strip()
    if not raw_id and url:
        m_yt = re.search(r"(?:v=|youtu\.be/)([A-Za-z0-9_-]{11})", url)
        if m_yt:
            raw_id = m_yt.group(1)
    vid = _safe_id(raw_id, str(payload.get("title") or url or "song"))
    title = str(payload.get("title") or vid).strip()
    artist = str(payload.get("artist") or "YouTube").strip()
    duration = int(payload.get("duration") or 0)

    if not url:
        if re.fullmatch(r"[A-Za-z0-9_-]{11}", vid):
            url = f"https://www.youtube.com/watch?v={vid}"
        else:
            url = f"ytsearch1:{title}"

    mp3_path = os.path.join(CACHE_DIR, f"{vid}.mp3")
    meta_path = os.path.join(CACHE_DIR, f"{vid}.json")
    if os.path.isfile(mp3_path) and os.path.getsize(mp3_path) > 4096:
        return 200, {
            "ok": True,
            "already_cached": True,
            "id": vid,
            "message": f"Bài '{title}' đã có sẵn trong kho nhạc.",
        }

    with _STATE_LOCK:
        if vid in _DOWNLOADING_IDS:
            return 200, {
                "ok": True,
                "downloading": True,
                "id": vid,
                "message": f"Đang tải '{title}' vào kho rồi...",
            }
        _DOWNLOADING_IDS.add(vid)

    meta = {
        "title": title,
        "artist": artist,
        "duration": duration,
        "audio_url": f"/stream/{vid}.mp3",
    }

    def _bg_download() -> None:
        tmp_path = f"{mp3_path}.dl.{threading.get_ident()}.tmp"
        dl_proc = None
        try:
            direct = _extract_direct_audio_url(url)
            ff_in = direct if direct else "pipe:0"
            if not direct:
                dl_proc = subprocess.Popen(
                    ["yt-dlp", "--no-playlist", "-q", "-f", "ba/b", "-o", "-", url],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                )
            cmd = [
                "nice", "-n", "15", "ffmpeg", "-y", "-loglevel", "error",
                "-i", ff_in,
                "-vn", "-af", AUDIO_DSP_FILTER,
                "-acodec", "libmp3lame", "-ab", BITRATE, "-ar", SAMPLE_RATE, "-ac", "1",
                "-map_metadata", "-1", "-id3v2_version", "0", "-write_id3v1", "0", "-write_xing", "0",
                "-f", "mp3", tmp_path,
            ]
            res = subprocess.run(
                cmd,
                stdin=dl_proc.stdout if dl_proc else None,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                timeout=180,
            )
            if dl_proc and dl_proc.stdout:
                dl_proc.stdout.close()
            if dl_proc:
                dl_proc.wait(timeout=5)
            if res.returncode == 0 and os.path.isfile(tmp_path) and os.path.getsize(tmp_path) > 4096:
                os.replace(tmp_path, mp3_path)
                with open(meta_path, "w", encoding="utf-8") as mf:
                    json.dump(meta, mf, ensure_ascii=False)
                with _STATE_LOCK:
                    _QUERY_INDEX[title.lower()] = vid
                    _save_query_index()
                kb = os.path.getsize(mp3_path) // 1024
                print(f"[{_ts()}] [LIBRARY SAVE] Cached '{title}' ({vid}, {kb} KB)", flush=True)
            else:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
        except Exception as exc:
            print(f"[{_ts()}] [LIBRARY SAVE ERR] {vid}: {exc}", flush=True)
            if os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass
        finally:
            if dl_proc and dl_proc.poll() is None:
                try:
                    dl_proc.terminate()
                except Exception:
                    pass
            with _STATE_LOCK:
                _DOWNLOADING_IDS.discard(vid)

    threading.Thread(target=_bg_download, daemon=True).start()
    return 200, {
        "ok": True,
        "downloading": True,
        "id": vid,
        "message": f"Đang tải '{title}' vào kho Mi 10S (không ảnh hưởng robot).",
    }


def mutate_library(payload: dict) -> dict:
    action = str(payload.get("action", "")).strip().lower()
    vid = str(payload.get("id", "")).strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{6,32}", vid):
        return {"ok": False, "error": "ID bài hát không hợp lệ"}

    if action == "favorite":
        with _STATE_LOCK:
            if vid in _FAVORITES:
                _FAVORITES.remove(vid)
                fav = False
            else:
                _FAVORITES.add(vid)
                fav = True
            _save_favorites()
        return {"ok": True, "favorite": fav, "message": "Đã ghim yêu thích ★" if fav else "Đã bỏ ghim ★"}

    if action == "delete":
        with _STATE_LOCK:
            _FAVORITES.discard(vid)
            _save_favorites()
            _PENDING.pop(vid, None)
            for k in [k for k, v in _QUERY_INDEX.items() if v == vid]:
                _QUERY_INDEX.pop(k, None)
            _save_query_index()
            for ext in (".mp3", ".json"):
                p = os.path.join(CACHE_DIR, vid + ext)
                if os.path.isfile(p):
                    try:
                        os.remove(p)
                    except OSError:
                        pass
        return {"ok": True, "message": "Đã xóa bài hát khỏi kho"}

    return {"ok": False, "error": "action không hợp lệ"}


def handle_upload_mp3(filename: str, raw_bytes: bytes) -> dict:
    if not raw_bytes or len(raw_bytes) < 1024:
        return {"ok": False, "error": "File âm thanh trống hoặc quá nhỏ"}
    clean_name = os.path.splitext(os.path.basename(unquote(filename or "Bai_hat")))[0].strip() or "Nhạc Offline"
    vid = "upl_" + hashlib.sha1(raw_bytes[:65536] + clean_name.encode("utf-8", "ignore")).hexdigest()[:12]
    tmp_in = os.path.join(CACHE_DIR, f"{vid}.in.tmp")
    tmp_out = os.path.join(CACHE_DIR, f"{vid}.mp3.tmp")
    mp3_path = os.path.join(CACHE_DIR, f"{vid}.mp3")
    meta_path = os.path.join(CACHE_DIR, f"{vid}.json")

    try:
        with open(tmp_in, "wb") as f:
            f.write(raw_bytes)
        ff_cmd = [
            "ffmpeg", "-y", "-loglevel", "error", "-i", tmp_in,
            "-vn", "-af", AUDIO_DSP_FILTER,
            "-acodec", "libmp3lame", "-ab", BITRATE, "-ar", SAMPLE_RATE, "-ac", "1",
            "-map_metadata", "-1", "-id3v2_version", "0", "-write_id3v1", "0", "-write_xing", "0",
            "-f", "mp3", tmp_out,
        ]
        res = subprocess.run(ff_cmd, capture_output=True, text=True, timeout=90)
        if res.returncode != 0 or not os.path.isfile(tmp_out) or os.path.getsize(tmp_out) < 2048:
            return {"ok": False, "error": f"Không chuyển đổi được file âm thanh: {res.stderr[-120:]}"}
        os.replace(tmp_out, mp3_path)
        size = os.path.getsize(mp3_path)
        duration = max(1, int(size / 8000))
        meta = {
            "title": clean_name,
            "artist": "Nhạc Offline",
            "duration": duration,
            "audio_url": f"/stream/{vid}.mp3",
            "uploaded": True,
            "format": CURRENT_AUDIO_FORMAT,
        }
        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False)
        with _STATE_LOCK:
            _FAVORITES.add(vid)
            _save_favorites()
        return {"ok": True, "id": vid, "title": clean_name, "message": f"Đã lưu '{clean_name}' vào kho Offline ★"}
    finally:
        for p in (tmp_in, tmp_out):
            if os.path.exists(p):
                try:
                    os.remove(p)
                except OSError:
                    pass


def mutate_robots(payload: dict) -> dict:
    global _LAST_ROBOT_IP, _ROBOT_CACHE_DATA, _ROBOT_CACHE_TS, _ROBOT_EPOCH
    action = str(payload.get("action", "")).strip().lower()
    if action == "scan":
        data = scan_for_robot(force=True)
        robots = list_robots()
        if data:
            return {
                "ok": True,
                "ip": _LAST_ROBOT_IP,
                "count": len(robots),
                "robots": robots,
                "message": f"Tìm thấy {len(robots)} robot trên mạng",
            }
        return {"ok": False, "count": len(robots), "robots": robots, "error": "Chưa tìm thấy Robot trên mạng hiện tại"}

    if action == "select":
        ip = str(payload.get("ip", "")).strip()
        if not re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}(:\d{1,5})?", ip):
            return {"ok": False, "error": "Địa chỉ IP robot không hợp lệ"}
        sel_epoch = _select_active_robot_ip(ip, clear_cache=True)
        data = None
        try:
            st, txt = _robot_request(ip, "GET", "/api/status", None, timeout=2.0)
            if st == 200 and txt:
                data = json.loads(txt)
                with _ROBOT_STATE_LOCK:
                    if _ROBOT_EPOCH == sel_epoch:
                        _ROBOT_CACHE_DATA = data
                        _ROBOT_CACHE_TS = time.time()
        except Exception:
            pass
        entry = _register_robot(ip, data)
        name = entry["name"] if entry else ip
        return {
            "ok": True,
            "ip": ip,
            "online": data is not None,
            "robot": data,
            "robots": list_robots(),
            "message": f"Đã chuyển sang {name}" + ("" if data else " (đang offline)"),
        }

    if action == "rename":
        ip = str(payload.get("ip", "")).strip()
        name = str(payload.get("name", "")).strip()[:32]
        if not ip or not name:
            return {"ok": False, "error": "Thiếu IP hoặc tên robot"}
        with _ROBOTS_LOCK:
            if ip not in _ROBOTS:
                return {"ok": False, "error": "Không tìm thấy robot trong danh sách"}
            _ROBOTS[ip]["name"] = name
            _ROBOTS[ip]["custom_name"] = True
            _save_robots()
        return {"ok": True, "robots": list_robots(), "message": f"Đã đổi tên thành {name}"}

    if action == "delete":
        ip = str(payload.get("ip", "")).strip()
        with _ROBOTS_LOCK:
            _ROBOTS.pop(ip, None)
            _save_robots()
        with _ROBOT_STATE_LOCK:
            was_active = (_LAST_ROBOT_IP == ip)
        if was_active:
            rem = list_robots()
            next_ip = rem[0]["ip"] if rem else ""
            with _ROBOT_STATE_LOCK:
                _ROBOT_EPOCH += 1
                _LAST_ROBOT_IP = next_ip
                _ROBOT_CACHE_DATA = None
                _ROBOT_CACHE_TS = 0.0
                try:
                    with open(LAST_ROBOT_IP_PATH, "w", encoding="utf-8") as f:
                        f.write(_LAST_ROBOT_IP)
                except OSError:
                    pass
        return {"ok": True, "robots": list_robots(), "message": f"Đã xóa {ip} khỏi danh sách"}

    if action == "prune_offline":
        now = time.time()
        with _ROBOT_STATE_LOCK:
            active_ip = _LAST_ROBOT_IP
        removed = []
        with _ROBOTS_LOCK:
            for ip in list(_ROBOTS.keys()):
                if ip == active_ip:
                    continue
                last_seen = float(_ROBOTS[ip].get("last_seen") or 0)
                if (now - last_seen) >= 120.0:
                    _ROBOTS.pop(ip, None)
                    removed.append(ip)
            if removed:
                _save_robots()
        robots = list_robots()
        msg = f"Đã dọn {len(removed)} robot offline" if removed else "Không có robot offline nào cần dọn"
        return {
            "ok": True,
            "removed": len(removed),
            "removed_ips": removed,
            "robots": robots,
            "message": msg,
        }

    return {"ok": False, "error": "action không hợp lệ"}


def get_brain_status() -> dict:
    dedup_items, raw_count, total_bytes = _list_cached_items()
    robot = _fetch_robot_status()
    with _PL_LOCK:
        up_next_item = _PL_STATE.get("up_next")
        pl_info = {
            "active": _PL_STATE["active"],
            "shuffle": _PL_STATE["shuffle"],
            "autoplay": bool(_PL_STATE.get("autoplay", True)),
            "repeat_one": _PL_STATE["repeat_one"],
            "repeat_mode": _PL_STATE.get("repeat_mode", "off"),
            "index": _PL_STATE["index"] + 1 if _PL_STATE["active"] else 0,
            "total": len(_PL_STATE["queue"]) if _PL_STATE["active"] else 0,
            "up_next": {"id": up_next_item.get("id"), "title": up_next_item.get("title")} if up_next_item else None,
        }
    return {
        "music_ok": True,
        "bitrate": BITRATE,
        "bridge_running": _is_bridge_running(),
        "cache_songs": raw_count,
        "cache_mb": round(total_bytes / (1024 * 1024), 1),
        "max_cache_mb": MAX_CACHE_BYTES // (1024 * 1024),
        "last_robot_ip": _LAST_ROBOT_IP,
        "robot": robot,
        "robots": list_robots(),
        "playlist": pl_info,
        "uptime_sec": int(time.time() - _START_TIME),
        "cached_items": dedup_items[:40],
        "recent_songs": [i["title"] for i in dedup_items[:8]],
    }


def clear_music_cache() -> dict:
    deleted = 0
    freed = 0
    with _STATE_LOCK:
        for name in os.listdir(CACHE_DIR):
            if name in ("favorites.json", "query_index.json", "robots.json", "last_robot_ip.txt"):
                continue
            full = os.path.join(CACHE_DIR, name)
            if not os.path.isfile(full):
                continue
            base = name[:-4] if name.endswith(".mp3") else (name[:-5] if name.endswith(".json") else "")
            if base and _is_protected(base):
                continue
            try:
                freed += os.path.getsize(full)
                os.remove(full)
                deleted += 1
            except OSError:
                pass
        _QUERY_INDEX.clear()
        _save_query_index()
        _PENDING.clear()
    return {"ok": True, "deleted_files": deleted, "freed_mb": round(freed / (1024 * 1024), 1)}


def trigger_restart_brain() -> None:
    def _do_restart() -> None:
        time.sleep(0.4)
        try:
            out = subprocess.check_output(["ps", "-ef"], text=True, timeout=2)
            for line in out.splitlines():
                if "termux_bridge.py" in line and "python" in line:
                    os.kill(int(line.split()[1]), signal.SIGTERM)
        except Exception:
            pass
        os.kill(os.getpid(), signal.SIGTERM)

    threading.Thread(target=_do_restart, daemon=True).start()


UPDATE_APP_BASE_URL = (
    "https://raw.githubusercontent.com/TontonYuta/xiaozhi-ecosystem/domee-nv3023/termux-brain"
)
UPDATE_APP_FILES = (
    "companion_ui.html",
    "mcp_config.py",
    "oled_proxy.py",
    "oled_local_worker.py",
    "reminder_tts.py",
    "phone_device.py",
    "map_navigator.py",
    "ir_remote.py",
    "smart_tv.py",
    "smart_scenes.py",
    "iot_hub.py",
    "vision_eye.py",
    "offline_brain.py",
    "pc_portable.py",
    "pc_portable.ps1",
    "music_server.py",
    "termux_bridge.py",
)


def update_app_from_github(
    target_dir: str | None = None,
    base_url: str = UPDATE_APP_BASE_URL,
    files: tuple[str, ...] = UPDATE_APP_FILES,
    timeout: float = 15.0,
) -> tuple[int, dict]:
    """Pull latest termux-brain files safely from GitHub using atomic writes."""
    dest_dir = target_dir or os.path.dirname(os.path.abspath(__file__))
    downloaded: dict[str, bytes] = {}

    for fname in files:
        url = f"{base_url.rstrip('/')}/{fname}"
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "Xiaozhi-Termux-Updater/1.0", "Cache-Control": "no-cache"},
            method="GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if not (200 <= resp.status < 300):
                    return 502, {"ok": False, "error": f"Tải {fname} thất bại (HTTP {resp.status})."}
                raw = resp.read()
        except Exception as exc:
            return 502, {"ok": False, "error": f"Không tải được {fname} từ GitHub: {exc}"}

        if not raw or len(raw) < 32:
            return 502, {"ok": False, "error": f"File {fname} tải về bị rỗng hoặc lỗi."}
        if fname.endswith(".py"):
            try:
                compile(raw, fname, "exec")
            except SyntaxError as exc:
                return 502, {"ok": False, "error": f"File {fname} lỗi cú pháp Python: {exc}"}
        downloaded[fname] = raw

    tmp_paths: list[str] = []
    try:
        for fname, raw in downloaded.items():
            final_path = os.path.join(dest_dir, fname)
            tmp_path = os.path.join(dest_dir, f".{fname}.tmp.{os.getpid()}")
            tmp_paths.append(tmp_path)
            with open(tmp_path, "wb") as f:
                f.write(raw)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, final_path)
            tmp_paths.remove(tmp_path)
    except Exception as exc:
        for p in tmp_paths:
            try:
                if os.path.exists(p):
                    os.remove(p)
            except OSError:
                pass
        return 500, {"ok": False, "error": f"Lỗi ghi file cập nhật: {exc}"}

    return 200, {
        "ok": True,
        "updated": list(files),
        "message": "Đã cập nhật App & đang khởi động lại Brain...",
    }


def _ts() -> str:
    return time.strftime("%H:%M:%S")


def _norm_query(song: str, artist: str) -> str:
    return re.sub(r"\s+", " ", f"{song} {artist}".strip().lower())


def _safe_id(raw_id: str, fallback_text: str) -> str:
    if raw_id and re.fullmatch(r"[A-Za-z0-9_-]{6,32}", raw_id):
        return raw_id
    return hashlib.sha1(fallback_text.encode("utf-8")).hexdigest()[:16]


def _load_query_index() -> None:
    global _QUERY_INDEX
    if os.path.isfile(QUERY_INDEX_PATH):
        try:
            with open(QUERY_INDEX_PATH, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                _QUERY_INDEX = {str(k): str(v) for k, v in data.items()}
        except Exception:
            _QUERY_INDEX = {}


def _save_query_index() -> None:
    tmp = QUERY_INDEX_PATH + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(_QUERY_INDEX, f, ensure_ascii=False)
        os.replace(tmp, QUERY_INDEX_PATH)
    except Exception:
        pass


def cleanup_cache() -> None:
    """Remove leftover .tmp files and evict oldest MP3 entries if cache exceeds MAX_CACHE_BYTES."""
    entries = []
    total = 0
    for name in os.listdir(CACHE_DIR):
        full = os.path.join(CACHE_DIR, name)
        if not os.path.isfile(full):
            continue
        if ".tmp" in name:
            # Only delete tmp files older than 3 minutes (or at startup)
            try:
                if time.time() - os.path.getmtime(full) > 180:
                    os.remove(full)
            except OSError:
                pass
            continue
        if name.endswith(".mp3"):
            try:
                st = os.stat(full)
                entries.append((st.st_mtime, st.st_size, full))
                total += st.st_size
            except OSError:
                pass

    if total <= MAX_CACHE_BYTES:
        return

    entries.sort(key=lambda x: x[0])  # oldest mtime first
    for _, size, mp3_path in entries:
        if total <= MAX_CACHE_BYTES:
            break
        base = mp3_path[:-4]
        vid = os.path.basename(base)
        if _is_protected(vid):
            continue
        try:
            os.remove(mp3_path)
            total -= size
            if os.path.isfile(base + ".json"):
                os.remove(base + ".json")
            print(f"[{_ts()}] [CACHE EVICT] {os.path.basename(mp3_path)} ({size//1024} KB)", flush=True)
        except OSError:
            pass


def _startup_cleanup() -> None:
    """Clean any orphaned .tmp files from previous runs immediately on startup."""
    for name in os.listdir(CACHE_DIR):
        if ".tmp" in name:
            try:
                os.remove(os.path.join(CACHE_DIR, name))
            except OSError:
                pass
    _load_favorites()
    _load_last_robot_ip()
    _load_query_index()
    cleanup_cache()


def _touch(path: str) -> None:
    try:
        os.utime(path, None)
    except OSError:
        pass


def resolve_metadata(song: str, artist: str = "") -> dict:
    song_s = song.strip()
    if song_s.startswith("vid:"):
        vid = song_s[4:].strip()
        if re.fullmatch(r"[A-Za-z0-9_-]{6,32}", vid):
            mp3_path = os.path.join(CACHE_DIR, f"{vid}.mp3")
            meta_path = os.path.join(CACHE_DIR, f"{vid}.json")
            if os.path.isfile(meta_path):
                with open(meta_path, encoding="utf-8") as f:
                    meta = json.load(f)
                if os.path.isfile(mp3_path) and os.path.getsize(mp3_path) > 4096:
                    _touch(mp3_path)
                else:
                    fallback_url = (
                        str(meta.get("video_url") or "").strip()
                        or (f"https://www.youtube.com/watch?v={vid}" if re.fullmatch(r"[A-Za-z0-9_-]{11}", vid) else f"ytsearch1:{meta.get('title') or vid}")
                    )
                    with _STATE_LOCK:
                        _PENDING.setdefault(vid, {
                            "video_url": fallback_url,
                            "meta": meta,
                            "ts": time.time(),
                        })
                print(f"[{_ts()}] [MUSIC DIRECT VID] {meta.get('title')} ({vid})", flush=True)
                return meta

    norm = _norm_query(song, artist)

    with _STATE_LOCK:
        cached_vid = _QUERY_INDEX.get(norm)
    if cached_vid:
        mp3_path = os.path.join(CACHE_DIR, f"{cached_vid}.mp3")
        meta_path = os.path.join(CACHE_DIR, f"{cached_vid}.json")
        if os.path.isfile(mp3_path) and os.path.getsize(mp3_path) > 4096 and os.path.isfile(meta_path):
            _touch(mp3_path)
            with open(meta_path, encoding="utf-8") as f:
                meta = json.load(f)
            print(f"[{_ts()}] [MUSIC CACHE HIT] {meta.get('title')} ({cached_vid})", flush=True)
            return meta

    query = f"{song} {artist}".strip()
    started = time.time()
    if _is_youtube_url(song_s):
        print(f"[{_ts()}] [MUSIC URL] {song_s}", flush=True)
        entries = search_youtube(song_s, limit=1)
    else:
        print(f"[{_ts()}] [MUSIC SMART SEARCH] ytsearch3: {query}", flush=True)
        entries = search_youtube(query, limit=3)

    if not entries:
        raise RuntimeError("Không tìm thấy bài hát phù hợp")

    best = max(entries, key=lambda e: _score_entry(e, query)) if len(entries) > 1 else entries[0]
    vid = best["id"]
    title = best["title"]
    uploader = artist or best["artist"]
    duration = int(best["duration"] or 0)
    video_url = best["url"]

    mp3_path = os.path.join(CACHE_DIR, f"{vid}.mp3")
    meta_path = os.path.join(CACHE_DIR, f"{vid}.json")
    meta = {
        "title": title,
        "artist": uploader,
        "duration": duration,
        "audio_url": f"/stream/{vid}.mp3",
        "format": CURRENT_AUDIO_FORMAT,
    }

    with _STATE_LOCK:
        _QUERY_INDEX[norm] = vid
        _save_query_index()
        _PENDING[vid] = {"video_url": video_url, "meta": meta, "ts": time.time()}

    if os.path.isfile(mp3_path) and os.path.getsize(mp3_path) > 4096:
        _touch(mp3_path)
        print(f"[{_ts()}] [MUSIC DEDUP HIT] {title} ({vid}) in {time.time()-started:.1f}s", flush=True)
        if not os.path.isfile(meta_path):
            with open(meta_path, "w", encoding="utf-8") as f:
                json.dump(meta, f, ensure_ascii=False)
        return meta

    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False)

    print(f"[{_ts()}] [MUSIC RESOLVED] {title} ({vid}) in {time.time()-started:.1f}s -> live pipe ready", flush=True)
    return meta


def _udp_discovery_loop() -> None:
    """Respond to ESP32 LAN UDP broadcasts so robot finds Mi 10S on any Wi-Fi (Hotspot or Home Router)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind(("0.0.0.0", DISCOVERY_PORT))
    except OSError as exc:
        print(f"[{_ts()}] [UDP DISCOVERY] Failed to bind port {DISCOVERY_PORT}: {exc}", flush=True)
        return
    print(f"[{_ts()}] [UDP DISCOVERY] Listening on 0.0.0.0:{DISCOVERY_PORT}", flush=True)
    reply = f"XIAOZHI_MUSIC_SERVER:{PORT}".encode("ascii")
    while True:
        try:
            data, addr = sock.recvfrom(256)
            if data.strip().startswith(b"XIAOZHI_MUSIC_DISCOVER"):
                global _LAST_ROBOT_IP
                if addr[0] not in ("127.0.0.1", "0.0.0.0"):
                    _register_robot(addr[0])
                    if not _LAST_ROBOT_IP:
                        _save_last_robot_ip(addr[0])
                sock.sendto(reply, addr)
                print(f"[{_ts()}] [UDP DISCOVERY] Replied to {addr[0]}:{addr[1]}", flush=True)
        except Exception:
            time.sleep(0.2)


class MusicHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        print(f"[{_ts()}] [MUSIC] {self.client_address[0]} {fmt % args}", flush=True)

    def _send_json(self, obj: dict, status: int = 200) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _serve_cached_mp3(self, fpath: str) -> None:
        global _ACTIVE_STREAMS
        _touch(fpath)
        file_size = os.path.getsize(fpath)
        range_hdr = self.headers.get("Range", "")
        start, end = 0, file_size - 1
        status = 200
        if range_hdr.startswith("bytes="):
            m = re.match(r"bytes=(\d+)-(\d*)", range_hdr)
            if m:
                start = int(m.group(1))
                if m.group(2):
                    end = min(int(m.group(2)), file_size - 1)
                if start >= file_size:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{file_size}")
                    self.end_headers()
                    return
                status = 206

        length = end - start + 1
        self.send_response(status)
        self.send_header("Content-Type", "audio/mpeg")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
        self.end_headers()

        my_gen = _STREAM_GEN
        sent_bytes = 0
        _ACTIVE_STREAMS += 1
        try:
            with open(fpath, "rb") as f:
                f.seek(start)
                remaining = length
                while remaining > 0:
                    if _STREAM_GEN != my_gen:
                        break
                    chunk = f.read(min(8192, remaining))
                    if not chunk:
                        break
                    try:
                        self.wfile.write(chunk)
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        break
                    sent_bytes += len(chunk)
                    remaining -= len(chunk)
                    # Burst first 128 KB for instant start, then pace to ~100 KB/s (8.3x realtime)
                    # so ESP32 Core 0 stays responsive to Stop/Volume/Status HTTP commands.
                    if sent_bytes > 131072 and remaining > 0:
                        time.sleep(0.08)
        finally:
            _ACTIVE_STREAMS = max(0, _ACTIVE_STREAMS - 1)

    def _stream_live_and_cache(self, vid: str, video_url: str, mp3_path: str) -> None:
        """Stream fast direct-URL -> ffmpeg (or fallback yt-dlp | ffmpeg) while teeing to cache."""
        started = time.time()
        tmp_path = f"{mp3_path}.tmp.{threading.get_ident()}"

        def _make_ff_cmd(input_src: str) -> list[str]:
            return [
                "ffmpeg",
                "-loglevel",
                "error",
                "-fflags",
                "nobuffer",
                "-probesize",
                "32768",
                "-analyzeduration",
                "300000",
                "-i",
                input_src,
                "-vn",
                "-af",
                AUDIO_DSP_FILTER,
                "-acodec",
                "libmp3lame",
                "-ab",
                BITRATE,
                "-ar",
                SAMPLE_RATE,
                "-ac",
                "1",
                "-map_metadata",
                "-1",
                "-id3v2_version",
                "0",
                "-write_id3v1",
                "0",
                "-write_xing",
                "0",
                "-f",
                "mp3",
                "pipe:1",
            ]

        dl_proc = None
        ff_proc = None
        first_chunk = b""

        # Fast path: single-flight direct audio URL extraction (reuses search/play pre-resolve)
        direct_url = _get_or_extract_direct_url(vid, video_url)
        if direct_url:
            ff_proc = subprocess.Popen(
                _make_ff_cmd(direct_url), stdout=subprocess.PIPE, stderr=subprocess.PIPE
            )
            assert ff_proc.stdout is not None
            first_chunk = ff_proc.stdout.read(4096)
            if not first_chunk:
                try:
                    ff_proc.terminate()
                    ff_proc.wait(timeout=3)
                except Exception:
                    pass
                ff_proc = None

        # Safe fallback: yt-dlp | ffmpeg
        if not first_chunk:
            dl_cmd = [
                "yt-dlp",
                "--no-playlist",
                "-q",
                "-f",
                "ba/b",
                "-o",
                "-",
                video_url,
            ]
            dl_proc = subprocess.Popen(dl_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            ff_proc = subprocess.Popen(
                _make_ff_cmd("pipe:0"), stdin=dl_proc.stdout, stdout=subprocess.PIPE, stderr=subprocess.PIPE
            )
            assert dl_proc.stdout is not None and ff_proc.stdout is not None
            dl_proc.stdout.close()
            first_chunk = ff_proc.stdout.read(8192)

        client_aborted = False
        total_bytes = 0
        try:
            if not first_chunk or ff_proc is None or ff_proc.stdout is None:
                self._send_json({"error": "live transcode returned no data"}, 500)
                return

            mode_tag = "DIRECT" if dl_proc is None else "FALLBACK"
            print(
                f"[{_ts()}] [LIVE PIPE {mode_tag}] First audio chunk ({vid}) ready in {time.time()-started:.1f}s",
                flush=True,
            )
            self.send_response(200)
            self.send_header("Content-Type", "audio/mpeg")
            self.send_header("Connection", "close")
            self.end_headers()

            my_gen = _STREAM_GEN
            with open(tmp_path, "wb") as cache_f:
                chunk = first_chunk
                while chunk:
                    if _STREAM_GEN != my_gen:
                        client_aborted = True
                        break
                    cache_f.write(chunk)
                    total_bytes += len(chunk)
                    try:
                        self.wfile.write(chunk)
                        self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        client_aborted = True
                        break
                    chunk = ff_proc.stdout.read(8192)
        finally:
            if ff_proc and ff_proc.stdout:
                try:
                    ff_proc.stdout.close()
                except Exception:
                    pass
            procs = [p for p in (ff_proc, dl_proc) if p is not None]
            if client_aborted:
                for p in procs:
                    try:
                        p.terminate()
                    except Exception:
                        pass
            for p in procs:
                try:
                    p.wait(timeout=10)
                except Exception:
                    try:
                        p.kill()
                    except Exception:
                        pass

        if not client_aborted and ff_proc.returncode == 0 and total_bytes > 4096:
            try:
                os.replace(tmp_path, mp3_path)
                print(
                    f"[{_ts()}] [LIVE CACHED] {vid} ({total_bytes//1024} KB) in {time.time()-started:.1f}s",
                    flush=True,
                )
                cleanup_cache()
            except OSError:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
        else:
            if os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass

    def _read_json_body(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            return json.loads(raw.decode("utf-8", "ignore"))
        except Exception:
            return {}

    def do_POST(self):
        parsed = urlparse(self.path)
        path = re.sub(r"/+", "/", parsed.path)
        if path == "/api/robot_control":
            st, body = proxy_robot_control(self._read_json_body())
            self._send_json(body, st)
            return
        if path == "/api/phone_play":
            song = str(self._read_json_body().get("song", "")).strip()
            if not song:
                self._send_json({"ok": False, "error": "Chưa có tên bài hát"}, 400)
                return
            self._send_json(phone_play_song(song), 200)
            return
        if path == "/api/phone_stop":
            phone_stop_song()
            self._send_json({"ok": True}, 200)
            return
        if path == "/api/play_item":
            st, body = play_exact_item(self._read_json_body())
            self._send_json(body, st)
            return
        if path == "/api/stop_all":
            self._send_json(stop_everything(), 200)
            return
        if path == "/api/scan_robot":
            self._send_json(mutate_robots({"action": "scan"}), 200)
            return
        if path == "/api/robots":
            self._send_json(mutate_robots(self._read_json_body()), 200)
            return
        if path == "/api/playlist":
            self._send_json(control_playlist(self._read_json_body()), 200)
            return
        if path == "/api/library":
            self._send_json(mutate_library(self._read_json_body()), 200)
            return
        if path == "/api/library/download":
            st, body = download_to_library(self._read_json_body())
            self._send_json(body, st)
            return
        if path == "/api/upload_mp3":
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 35 * 1024 * 1024:
                self._send_json({"ok": False, "error": "File quá lớn (tối đa 35 MB)"}, 400)
                return
            raw = self.rfile.read(length)
            fname = self.headers.get("X-Filename", "Nhac_Offline.mp3")
            self._send_json(handle_upload_mp3(fname, raw), 200)
            return
        if path == "/api/notes":
            self._send_json(mutate_notes(self._read_json_body()), 200)
            return
        if path == "/api/reminders":
            self._send_json(mutate_reminders(self._read_json_body()), 200)
            return
        if path == "/api/voice_command":
            body = self._read_json_body()
            cmd_txt = str(body.get("text", ""))
            import offline_brain
            if offline_brain.should_use_offline():
                self._send_json(offline_brain.handle_offline_command(cmd_txt, speak=bool(body.get("speak", False))), 200)
                return
            self._send_json(handle_voice_command(cmd_txt), 200)
            return
        if path == "/api/medical_qa":
            body = self._read_json_body()
            res = handle_medical_qa(body)
            self._send_json(res, 200 if res.get("ok") else 400)
            return
        if path == "/api/phone_control":
            body = self._read_json_body()
            res = handle_phone_control(body)
            self._send_json(res, 200 if res.get("ok") else 400)
            return
        if path == "/api/clear_cache":
            self._send_json(clear_music_cache(), 200)
            return
        if path == "/api/restart_brain":
            self._send_json({"ok": True, "message": "restarting"}, 200)
            trigger_restart_brain()
            return
        if path == "/api/oled_video":
            import oled_proxy
            payload = self._read_json_body()
            caller_ip = (self.client_address[0] if self.client_address else "") or ""
            target_ip = str(payload.get("robot_ip") or "").strip()
            if not target_ip:
                # If request came directly from a robot on LAN (not localhost/browser), target that robot!
                with _ROBOTS_LOCK:
                    known_ips = set(_ROBOTS.keys())
                target_ip = caller_ip if (caller_ip and caller_ip != "127.0.0.1" and caller_ip in known_ips) else _LAST_ROBOT_IP
            _prepare_robot_transition("video", target_ip)
            active_type, active_w, active_h = get_robot_stream_target(target_ip)
            st, body = oled_proxy.start_oled_video_from_app(
                payload,
                robot_ip=target_ip,
                target_type=active_type,
                screen_width=active_w,
                screen_height=active_h,
            )
            self._send_json(body, st)
            return
        if path == "/api/oled_video_stop":
            import oled_proxy
            st, body = oled_proxy.stop_oled_video_from_app()
            self._send_json(body, st)
            return
        if path == "/api/map/start":
            import map_navigator
            payload = self._read_json_body()
            caller_ip = (self.client_address[0] if self.client_address else "") or ""
            ip = str(payload.get("robot_ip") or "").strip()
            if not ip:
                with _ROBOTS_LOCK:
                    known_ips = set(_ROBOTS.keys())
                ip = caller_ip if (caller_ip and caller_ip != "127.0.0.1" and caller_ip in known_ips) else (_LAST_ROBOT_IP or "")
            _prepare_robot_transition("map", ip)
            _, active_w, active_h = get_robot_stream_target(ip)
            res = map_navigator.start_map(
                robot_ip=ip,
                screen_width=int(payload.get("screen_width") or active_w or 284),
                screen_height=int(payload.get("screen_height") or active_h or 240),
                zoom=int(payload.get("zoom") or map_navigator.DEFAULT_ZOOM),
                destination=str(payload.get("destination") or ""),
            )
            self._send_json(res, 200 if res.get("ok") else 400)
            return
        if path == "/api/map/stop":
            import map_navigator
            self._send_json(map_navigator.stop_map(), 200)
            return
        if path == "/api/map/zoom":
            import map_navigator
            payload = self._read_json_body()
            res = map_navigator.set_map_zoom(
                delta=int(payload.get("delta") or 0),
                zoom=payload.get("zoom"),
            )
            self._send_json(res, 200 if res.get("ok") else 400)
            return
        if path == "/api/map/location":
            import map_navigator
            payload = self._read_json_body()
            if "lat" not in payload or "lon" not in payload:
                self._send_json({"ok": False, "error": "Thiếu lat/lon"}, 400)
                return
            res = map_navigator.push_manual_location(
                lat=float(payload["lat"]),
                lon=float(payload["lon"]),
                speed_kmh=float(payload.get("speed_kmh") or 0.0),
                bearing=float(payload.get("bearing") or 0.0),
                label=str(payload.get("label") or ""),
            )
            self._send_json(res, 200)
            return
        if path == "/api/pc_quick":
            import oled_proxy
            st, body = oled_proxy.proxy_pc_quick(self._read_json_body())
            self._send_json(body, st)
            return
        if path == "/api/pc_register":
            import oled_proxy
            auth = self.headers.get("Authorization", "").strip()
            tok = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
            if not oled_proxy.verify_pc_token(tok):
                self._send_json({"ok": False, "error": "Unauthorized"}, 401)
                return
            info = self._read_json_body()
            entry = oled_proxy.register_pc(info, client_ip=self.client_address[0])
            self._send_json({"ok": True, "pc": entry, "pcs": oled_proxy.list_pcs()}, 200)
            return
        if path == "/api/pc_select":
            import oled_proxy
            body = self._read_json_body()
            ok, msg = oled_proxy.select_pc(str(body.get("id") or body.get("pc_id") or ""))
            self._send_json({"ok": ok, "message": msg, "pcs": oled_proxy.list_pcs()}, 200 if ok else 404)
            return
        if path == "/api/ir_control":
            import ir_remote
            res = ir_remote.ir_control(self._read_json_body())
            self._send_json(res, 200 if res.get("ok") else 400)
            return
        if path == "/api/tv_control":
            import smart_tv
            res = smart_tv.tv_control(self._read_json_body())
            self._send_json(res, 200 if res.get("ok") else 400)
            return
        if path == "/api/scene":
            import smart_scenes
            body = self._read_json_body()
            act = str(body.get("action") or "scene").strip().lower()
            if act == "sleep_timer":
                res = smart_scenes.set_device_timer(str(body.get("device") or "tv"), int(body.get("minutes") or 30))
            elif act == "cancel_timer":
                res = smart_scenes.cancel_device_timer(str(body.get("timer_id") or "all"))
            elif act in ("install_smarttube", "boost_tv"):
                res = smart_scenes.upgrade_android_tv(act, tv_ip=str(body.get("tv_ip") or ""))
            else:
                res = smart_scenes.run_scene(str(body.get("scene") or body.get("name") or ""))
            self._send_json(res, 200 if res.get("ok") else 400)
            return
        if path == "/api/iot_control":
            import iot_hub
            res = iot_hub.iot_control(self._read_json_body())
            self._send_json(res, 200 if res.get("ok") else 400)
            return
        if path == "/api/vision/ask":
            import vision_eye
            body = self._read_json_body()
            res = vision_eye.vision_see(body)
            if body.get("speak") and res.get("ok") and res.get("message"):
                try:
                    import reminder_tts
                    threading.Thread(target=reminder_tts.speak_on_robot, args=(res["message"][:500],), daemon=True).start()
                except Exception:
                    pass
            self._send_json(res, 200 if res.get("captured") else 400)
            return
        if path == "/api/vision/config":
            import vision_eye
            body = self._read_json_body()
            vision_eye.save_vision_config(body)
            self._send_json({"ok": True, "status": vision_eye.get_vision_status(), "message": "Đã lưu cấu hình Mắt AI thành công!"}, 200)
            return
        if path == "/api/offline/config":
            import offline_brain
            body = self._read_json_body()
            offline_brain.save_offline_config(body)
            st = offline_brain.get_offline_status()
            mode_vi = {"auto": "Tự động (Hybrid)", "online": "Chỉ Online", "offline": "Offline 100%"}.get(st["mode"], st["mode"])
            self._send_json({"ok": True, "status": st, "message": f"Đã chuyển sang chế độ {mode_vi}."}, 200)
            return
        if path == "/api/offline/ask":
            import offline_brain
            body = self._read_json_body()
            res = offline_brain.handle_offline_command(
                str(body.get("text") or body.get("command") or ""),
                speak=bool(body.get("speak", False)),
            )
            self._send_json(res, 200)
            return
        if path == "/api/offline/tts":
            import offline_voice
            body = self._read_json_body()
            txt = str(body.get("text") or "").strip()
            if body.get("play"):
                ok, eng = offline_voice.speak_vietnamese_offline(txt)
                self._send_json({"ok": ok, "engine": eng, "message": f"Đã đọc offline ({eng})." if ok else eng}, 200 if ok else 400)
                return
            ok, data, eng = offline_voice.synthesize_vietnamese_wav(txt)
            if not ok or not isinstance(data, (bytes, bytearray)):
                self._send_json({"ok": False, "engine": eng, "error": str(data)}, 400)
                return
            self.send_response(200)
            self.send_header("Content-Type", "audio/wav")
            self.send_header("X-TTS-Engine", eng)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if path == "/v1/audio/speech":
            import offline_voice
            import reminder_tts
            body = self._read_json_body()
            txt = str(body.get("input") or body.get("text") or "").strip()
            v_req = str(body.get("voice") or "").strip()
            if not v_req or v_req.lower() in ("alloy", "echo", "fable", "onyx", "nova", "shimmer", "default"):
                v_cfg = str(reminder_tts.load_voice_config().get("voice") or "vieneu:Hải Đăng")
                v_req = v_cfg.split(":", 1)[1] if v_cfg.startswith("vieneu:") else "Hải Đăng"
            ok, data, eng = offline_voice.synthesize_vieneu_wav(txt, voice=v_req)
            if not ok or not isinstance(data, (bytes, bytearray)):
                self._send_json({"ok": False, "engine": eng, "error": str(data)}, 503)
                return
            self.send_response(200)
            self.send_header("Content-Type", "audio/wav")
            self.send_header("X-TTS-Engine", eng)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if path == "/api/system/optimize_ram":
            import ram_optimizer
            self._send_json(ram_optimizer.optimize_ram(), 200)
            return
        if path == "/api/system/eco_mode":
            payload = self._read_json_body()
            enabled = bool(payload.get("enabled", True))
            eco_flag = os.path.join(BASE_DIR, ".eco_mode")
            try:
                if enabled:
                    with open(eco_flag, "w", encoding="utf-8") as ef:
                        ef.write("1\n")
                    subprocess.Popen(["termux-wake-unlock"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                else:
                    if os.path.exists(eco_flag):
                        os.remove(eco_flag)
                    subprocess.Popen(["termux-wake-lock"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except Exception:
                pass
            self._send_json({
                "ok": True,
                "eco_mode": enabled,
                "message": "Đã bật Tiết kiệm Pin (nhả wake-lock)." if enabled else "Đã tắt Tiết kiệm Pin (giữ wake-lock 24/7).",
            }, 200)
            return
        if path == "/api/voice/config":
            import reminder_tts
            payload = self._read_json_body()
            cfg = reminder_tts.save_voice_config(payload)
            lbl = next((v["label"] for v in cfg["voices"] if v["id"] == cfg["voice"]), cfg["voice"])
            msg = f"Đã đổi giọng robot sang {lbl} ({cfg['rate']})."
            if "local_voice_server" in payload:
                target_url = str(cfg.get("local_ota_url") or "") if cfg.get("local_voice_server") else ""
                if cfg.get("local_voice_server") and not target_url:
                    msg = "Chưa tìm thấy OTA URL của Server Laptop."
                else:
                    st_code, r_body = proxy_robot_control({"action": "set_ota_url", "url": target_url})
                    if st_code == 200 and r_body.get("ok"):
                        msg = str(r_body.get("message") or ("Đã chuyển robot sang Server Hải Đăng!" if target_url else "Đã trả robot về Xiaozhi Cloud!"))
                    else:
                        msg = ("Đã bật chế độ Local (robot chưa hỗ trợ chuyển tự động hoặc đang offline)." if target_url else "Đã tắt chế độ Local.")
            self._send_json({"ok": True, **cfg, "message": msg}, 200)
            return
        if path == "/api/voice/test":
            import reminder_tts
            body = self._read_json_body()
            client_audio = bool(body.get("client_audio"))
            ok, msg = reminder_tts.test_voice_preview(str(body.get("text") or ""), play_local=not client_audio)
            p_path, _ = reminder_tts.get_voice_preview_file()
            audio_url = f"/api/voice/preview_audio?t={int(time.time() * 1000)}" if (ok and p_path) else ""
            self._send_json({"ok": ok, "message": msg, "audio_url": audio_url}, 200 if ok else 400)
            return
        if path == "/api/mcp_config":
            import mcp_config
            payload = self._read_json_body()
            mcp_config.update_mcp_config(payload)
            self._send_json(mcp_config.build_api_payload(), 200)
            return
        if path == "/api/update_app":
            st, body = update_app_from_github()
            self._send_json(body, st)
            if body.get("ok"):
                trigger_restart_brain()
            return
        self._send_json({"error": "not found"}, 404)

    def do_GET(self):
        global _LAST_ROBOT_IP
        parsed = urlparse(self.path)
        path = re.sub(r"/+", "/", parsed.path)

        if path == "/" or path == "/index.html":
            html = _load_ui_html()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)
            return

        if path == "/icon.svg":
            self.send_response(200)
            self.send_header("Content-Type", "image/svg+xml")
            self.send_header("Content-Length", str(len(ICON_SVG)))
            self.end_headers()
            self.wfile.write(ICON_SVG)
            return

        if path == "/manifest.json":
            self.send_response(200)
            self.send_header("Content-Type", "application/manifest+json; charset=utf-8")
            self.send_header("Content-Length", str(len(MANIFEST_JSON)))
            self.end_headers()
            self.wfile.write(MANIFEST_JSON)
            return

        if path == "/api/brain_status":
            self._send_json(get_brain_status(), 200)
            return

        if path == "/api/oled_status":
            import oled_proxy
            self._send_json(oled_proxy.get_oled_video_status(), 200)
            return

        if path == "/api/map/status":
            import map_navigator
            self._send_json(map_navigator.get_map_status(), 200)
            return

        if path == "/api/map/preview.jpg":
            import map_navigator
            jpg = map_navigator.get_latest_map_jpeg()
            if not jpg:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(jpg)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(jpg)
            return

        if path == "/api/pc_status":
            import oled_proxy
            self._send_json(oled_proxy.get_pc_status(), 200)
            return

        if path == "/api/ir_status":
            import ir_remote
            self._send_json(ir_remote.get_ir_status(), 200)
            return

        if path == "/api/tv_status":
            import smart_tv
            self._send_json(smart_tv.get_tv_status(), 200)
            return

        if path == "/api/device_timers":
            import smart_scenes
            self._send_json({"ok": True, "timers": smart_scenes.list_device_timers()}, 200)
            return

        if path == "/api/iot_status":
            import iot_hub
            self._send_json(iot_hub.get_iot_status(), 200)
            return

        if path == "/api/vision/status":
            import vision_eye
            self._send_json(vision_eye.get_vision_status(), 200)
            return

        if path == "/api/offline/status":
            import offline_brain
            self._send_json(offline_brain.get_offline_status(), 200)
            return

        if path == "/api/offline/voice_status":
            import offline_voice
            self._send_json(offline_voice.get_offline_voice_status(), 200)
            return

        if path == "/api/system/ram":
            import ram_optimizer
            st = ram_optimizer.get_ram_status()
            st["eco_mode"] = os.path.exists(os.path.join(BASE_DIR, ".eco_mode"))
            self._send_json(st, 200)
            return

        if path == "/api/watchfaces":
            items = []
            if os.path.isdir(WATCHFACES_DIR):
                for fn in sorted(os.listdir(WATCHFACES_DIR)):
                    if not fn.endswith(".json"):
                        continue
                    cid = fn[:-5]
                    if not os.path.isfile(os.path.join(WATCHFACES_DIR, f"{cid}.bin")):
                        continue
                    try:
                        with open(os.path.join(WATCHFACES_DIR, fn), encoding="utf-8") as f:
                            meta = json.load(f)
                        items.append({
                            "id": str(meta.get("id") or cid),
                            "label": str(meta.get("label") or cid.title()),
                            "series": str(meta.get("series") or "Anime khác"),
                            "accent": str(meta.get("accent") or "F97316"),
                            "w": int(meta.get("w") or 102),
                            "h": int(meta.get("h") or 140),
                        })
                    except Exception:
                        pass
            self._send_json({"ok": True, "items": items}, 200)
            return

        if path == "/api/sync_state":
            import sync_state
            r_data = _fetch_robot_status(force=False)
            with _ROBOT_STATE_LOCK:
                r_ip = _LAST_ROBOT_IP
                r_rec = _ROBOTS.get(r_ip) or {}
                r_cnt = len(_ROBOTS)
            rd = r_data or {}
            r_name = str(rd.get("board_name") or rd.get("name") or r_rec.get("name") or "").strip()
            r_playing = bool(rd.get("is_playing") or rd.get("playing", False))
            r_pos_ms = int(rd.get("song_position_ms") or 0) if r_playing else 0
            r_dur_ms = int(rd.get("song_duration_ms") or 0) if r_playing else 0
            with _PL_LOCK:
                cur_meta = _PL_STATE.get("current") or {}
                if r_playing and r_dur_ms <= 0 and cur_meta.get("duration"):
                    r_dur_ms = int(cur_meta["duration"]) * 1000
                up_next_item = _PL_STATE.get("up_next")
                pl_sync = {
                    "active": _PL_STATE["active"],
                    "shuffle": _PL_STATE["shuffle"],
                    "autoplay": bool(_PL_STATE.get("autoplay", True)),
                    "repeat_one": _PL_STATE["repeat_one"],
                    "repeat_mode": _PL_STATE.get("repeat_mode", "off"),
                    "up_next": {"id": up_next_item.get("id"), "title": up_next_item.get("title")} if up_next_item else None,
                }
            r_info = {
                "online": bool(r_data),
                "ip": r_ip,
                "name": r_name,
                "type": str(rd.get("display_type") or r_rec.get("type") or ""),
                "state_label": str(rd.get("state_label") or ""),
                "battery_level": rd.get("battery_level") if rd.get("battery_supported") else None,
                "battery_charging": bool(rd.get("battery_charging", False)),
                "rssi": rd.get("rssi"),
                "playing": r_playing,
                "now_playing": str(rd.get("song_title") or cur_meta.get("title") or ""),
                "song_position_ms": r_pos_ms,
                "song_duration_ms": r_dur_ms,
                "count": r_cnt,
            }
            st = sync_state.build_sync_state(robot_info=r_info)
            st["robots"] = list_robots()
            st["playlist"] = pl_sync
            st["server_ts"] = time.time()
            self._send_json(st, 200)
            return

        if path == "/api/voice/config":
            import reminder_tts
            self._send_json({"ok": True, **reminder_tts.load_voice_config()}, 200)
            return

        if path == "/api/voice/preview_audio":
            import reminder_tts
            p_path, mime = reminder_tts.get_voice_preview_file()
            if p_path and os.path.isfile(p_path):
                with open(p_path, "rb") as f:
                    data = f.read()
                self.send_response(200)
                self.send_header("Content-Type", mime)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            else:
                self._send_json({"ok": False, "error": "no preview audio"}, 404)
            return

        if path == "/api/vision/last.jpg":
            import vision_eye
            if os.path.isfile(vision_eye.LAST_PHOTO_PATH):
                with open(vision_eye.LAST_PHOTO_PATH, "rb") as f:
                    jpg = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(jpg)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(jpg)
                return
            self._send_json({"ok": False, "error": "Chưa có ảnh chụp nào"}, 404)
            return

        if path == "/api/pc_pair_info":
            import oled_proxy
            host_hdr = self.headers.get("Host", "").strip()
            hub_url = f"http://{host_hdr}" if host_hdr else f"http://{get_local_ip()}:{PORT}"
            tok = oled_proxy._load_token()
            q_tok = urllib.parse.quote(tok, safe="")
            self._send_json({
                "ok": True,
                "hub_url": hub_url,
                "windows_cmd": f'irm "{hub_url}/pc_portable.ps1?token={q_tok}" | iex',
                "unix_cmd": f'curl -sS "{hub_url}/pc_portable.py?token={q_tok}" | python3 - --hub "{hub_url}" --token "{tok}"',
            }, 200)
            return

        if path in ("/pc_portable.py", "/pc_portable.ps1"):
            import oled_proxy
            qs = urllib.parse.parse_qs(parsed.query)
            tok = (qs.get("token") or [""])[0].strip()
            if not tok:
                auth = self.headers.get("Authorization", "").strip()
                tok = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
            if not oled_proxy.verify_pc_token(tok):
                self._send_json({"ok": False, "error": "Unauthorized"}, 401)
                return
            fname = "pc_portable.py" if path == "/pc_portable.py" else "pc_portable.ps1"
            fpath = os.path.join(BASE_DIR, fname)
            if not os.path.isfile(fpath):
                self._send_json({"ok": False, "error": "Not found"}, 404)
                return
            with open(fpath, "r", encoding="utf-8") as f:
                content = f.read()
            if fname == "pc_portable.ps1":
                host_hdr = self.headers.get("Host", "").strip()
                hub_url = f"http://{host_hdr}" if host_hdr else f"http://{get_local_ip()}:{PORT}"
                content = content.replace("__HUB_URL__", hub_url).replace("__TOKEN__", tok)
            raw = content.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return

        if path == "/api/mcp_config":
            import mcp_config
            self._send_json(mcp_config.build_api_payload(), 200)
            return

        if path == "/api/search":
            qs = parse_qs(parsed.query)
            q = (qs.get("q") or [""])[0].strip()
            if not q:
                self._send_json({"ok": False, "items": [], "error": "Chưa nhập từ khóa"}, 400)
                return
            try:
                items = search_youtube(q, limit=5)
                self._send_json({"ok": True, "items": items}, 200)
            except Exception as exc:
                self._send_json({"ok": False, "items": [], "error": str(exc)}, 500)
            return

        if path == "/api/notes":
            self._send_json({"ok": True, "items": _load_notes()}, 200)
            return

        if path == "/api/reminders":
            self._send_json({"ok": True, "items": list_reminders()}, 200)
            return

        if path.startswith("/reminder_audio/") and path.endswith(".mp3"):
            import reminder_tts
            rid = path[len("/reminder_audio/"):-4]
            fpath = reminder_tts.reminder_mp3_path(CACHE_DIR, rid)
            if not os.path.isfile(fpath):
                self._send_json({"error": "reminder audio not found"}, 404)
                return
            try:
                size = os.path.getsize(fpath)
                self.send_response(200)
                self.send_header("Content-Type", "audio/mpeg")
                self.send_header("Content-Length", str(size))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                with open(fpath, "rb") as f:
                    while True:
                        chunk = f.read(16384)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
            except (BrokenPipeError, ConnectionResetError):
                pass
            return

        if path == "/health":
            self._send_json({"ok": True, "bitrate": BITRATE, "live_pipe": True, "dsp": True})
            return

        if path == "/stream_pcm":
            client_ip = self.client_address[0]
            if client_ip not in ("127.0.0.1", "0.0.0.0"):
                _touch_robot_seen(client_ip)
            qs = parse_qs(parsed.query)
            song = (qs.get("song") or [""])[0].strip()
            artist = (qs.get("artist") or [""])[0].strip()
            if not song:
                self._send_json({"error": "missing song"}, 400)
                return
            try:
                global _LAST_PLAYED_VID
                meta = resolve_metadata(song, artist)
                aud = str(meta.get("audio_url") or "")
                if aud.startswith("/stream/") and aud.endswith(".mp3"):
                    _LAST_PLAYED_VID = aud[len("/stream/"):-4]
                self._send_json(meta, 200)
            except Exception as exc:
                print(f"[{_ts()}] [MUSIC ERROR] {exc}", flush=True)
                self._send_json({"error": str(exc)}, 500)
            return

        if path.startswith("/stream/") and path.endswith(".mp3"):
            fname = os.path.basename(path)
            vid = fname[:-4]
            if not re.fullmatch(r"[A-Za-z0-9_-]{6,32}", vid):
                self._send_json({"error": "invalid"}, 400)
                return
            fpath = os.path.join(CACHE_DIR, fname)
            if os.path.isfile(fpath) and os.path.getsize(fpath) > 4096:
                self._serve_cached_mp3(fpath)
                return

            with _STATE_LOCK:
                pending = _PENDING.get(vid)
            if pending and pending.get("video_url"):
                self._stream_live_and_cache(vid, pending["video_url"], fpath)
                return

            self._send_json({"error": "not found"}, 404)
            return

        self._send_json({"error": "not found"}, 404)


def _trim_large_logs() -> None:
    """Keep music.log and bridge.log <= 1 MB (last 500 lines) to prevent disk/IO bloat."""
    for fname in ("music.log", "bridge.log"):
        path = os.path.join(BASE_DIR, fname)
        try:
            if os.path.isfile(path) and os.path.getsize(path) > 1024 * 1024:
                with open(path, "r", encoding="utf-8", errors="ignore") as f:
                    lines = f.readlines()[-500:]
                with open(path, "w", encoding="utf-8") as f:
                    f.writelines(lines)
        except Exception:
            pass


def _optimize_legacy_cache_once() -> int:
    """Re-encode legacy 44.1kHz Stereo cached MP3s to lightweight 24kHz Mono 64k + DSP when idle."""
    converted = 0
    for name in sorted(os.listdir(CACHE_DIR)):
        if not name.endswith(".mp3") or ".tmp" in name:
            continue
        while _ACTIVE_STREAMS > 0:
            time.sleep(2.0)
        mp3_path = os.path.join(CACHE_DIR, name)
        meta_path = mp3_path[:-4] + ".json"
        if not os.path.isfile(meta_path):
            continue
        try:
            with open(meta_path, encoding="utf-8") as f:
                meta = json.load(f)
            if meta.get("format") == CURRENT_AUDIO_FORMAT:
                continue
            old_kb = os.path.getsize(mp3_path) // 1024
            tmp_out = mp3_path + ".opt.tmp"
            cmd = [
                "nice", "-n", "15", "ffmpeg", "-y", "-loglevel", "error", "-i", mp3_path,
                "-vn", "-af", AUDIO_DSP_FILTER,
                "-acodec", "libmp3lame", "-ab", BITRATE, "-ar", SAMPLE_RATE, "-ac", "1",
                "-map_metadata", "-1", "-id3v2_version", "0", "-write_id3v1", "0", "-write_xing", "0",
                "-f", "mp3", tmp_out,
            ]
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
            if res.returncode == 0 and os.path.isfile(tmp_out) and os.path.getsize(tmp_out) > 2048:
                os.replace(tmp_out, mp3_path)
                new_kb = os.path.getsize(mp3_path) // 1024
                meta["format"] = CURRENT_AUDIO_FORMAT
                with open(meta_path, "w", encoding="utf-8") as f:
                    json.dump(meta, f, ensure_ascii=False)
                converted += 1
                print(f"[{_ts()}] [AUTO-OPT] {name}: {old_kb} KB -> {new_kb} KB (24k Mono + DSP)", flush=True)
            elif os.path.exists(tmp_out):
                os.remove(tmp_out)
        except Exception:
            pass
        time.sleep(0.5)
    return converted


def _auto_maintenance_loop() -> None:
    """Zero-impact background maintenance on Mi 10S (never touches robot)."""
    time.sleep(5.0)
    _optimize_legacy_cache_once()
    while True:
        time.sleep(1800.0)
        if _ACTIVE_STREAMS == 0:
            cleanup_cache()
            _trim_large_logs()


if __name__ == "__main__":
    _startup_cleanup()
    threading.Thread(target=_udp_discovery_loop, daemon=True).start()
    threading.Thread(target=_auto_maintenance_loop, daemon=True).start()
    print(
        f"Termux Music Server listening on http://{HOST}:{PORT} ({BITRATE}, live-pipe, max {MAX_CACHE_BYTES//(1024*1024)}MB)",
        flush=True,
    )
    ThreadingHTTPServer((HOST, PORT), MusicHandler).serve_forever()
