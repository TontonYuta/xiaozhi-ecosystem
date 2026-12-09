"""Universal Android (Termux:API) device control module for Xiaozhi Brain.

Works on any Android phone (Xiaomi, Samsung, Oppo, Pixel...) without hardcoding device model.
All actions are 100% automated with zero manual permission popups.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import socket
import subprocess
import time
from typing import Any

_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
_ALARM_WAV = os.path.join(_BASE_DIR, "alarm.wav")
_DEVICE_NAME_CACHE: str | None = None

STREAM_NAMES_VI: dict[str, str] = {
    "music": "nhạc",
    "ring": "chuông cuộc gọi",
    "alarm": "báo thức",
    "notification": "thông báo",
    "call": "cuộc gọi",
}


def get_device_name() -> str:
    """Return configured DEVICE_NAME, Android ro.product.model, or generic fallback."""
    global _DEVICE_NAME_CACHE
    env_name = os.environ.get("DEVICE_NAME", "").strip()
    if env_name:
        return env_name
    if _DEVICE_NAME_CACHE is not None:
        return _DEVICE_NAME_CACHE
    for prop in ("ro.product.marketname", "ro.product.vendor.marketname", "ro.product.model"):
        try:
            res = subprocess.run(["getprop", prop], capture_output=True, text=True, timeout=2)
            model = res.stdout.strip()
            if res.returncode == 0 and model:
                _DEVICE_NAME_CACHE = model
                return model
        except Exception:
            pass
    _DEVICE_NAME_CACHE = "điện thoại Android"
    return _DEVICE_NAME_CACHE


def run_termux_cmd(cmd: list[str], timeout: int = 3) -> tuple[int, str]:
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return res.returncode, (res.stdout or res.stderr).strip()
    except subprocess.TimeoutExpired:
        return -2, "Termux:API không phản hồi trong 3 giây (cần bật Tự khởi chạy + Không hạn chế pin cho app Termux:API)."
    except FileNotFoundError:
        return -1, "Chưa cài gói termux-api trong Termux (chạy: pkg install termux-api)."
    except Exception as exc:
        return -1, str(exc)


def parse_termux_json(raw: str) -> Any:
    """Parse JSON from Termux:API output, stripping any leading non-JSON warnings."""
    s = (raw or "").strip()
    if not s:
        raise ValueError("Empty Termux:API output")
    starts = [i for i in (s.find("{"), s.find("[")) if i != -1]
    if starts:
        s = s[min(starts):]
    return json.loads(s)


def get_phone_volumes(runner=run_termux_cmd) -> dict[str, tuple[int, int]]:
    rc, out = runner(["termux-volume"], timeout=3)
    if rc != 0:
        return {}
    try:
        items = parse_termux_json(out)
        result: dict[str, tuple[int, int]] = {}
        if isinstance(items, list):
            for it in items:
                st = str(it.get("stream", "")).strip().lower()
                if st:
                    result[st] = (int(it.get("volume", 0) or 0), int(it.get("max_volume", 15) or 15))
        return result
    except Exception:
        return {}


def get_local_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except Exception:
        return "không rõ"


def phone_battery(runner=run_termux_cmd) -> str:
    dev = get_device_name()
    rc, out = runner(["termux-battery-status"])
    if rc != 0:
        return f"Không đọc được pin điện thoại: {out}"
    try:
        d = parse_termux_json(out)
        pct = d.get("percentage", "?")
        st = d.get("status", "")
        temp = d.get("temperature", "")
        st_vi = {"CHARGING": "đang sạc", "FULL": "đã đầy", "DISCHARGING": "đang dùng pin"}.get(st, st)
        return f"Điện thoại {dev} hiện còn {pct}% pin ({st_vi}), nhiệt độ {temp} độ C."
    except Exception:
        return f"Trạng thái pin: {out}"


def phone_torch(arguments: dict[str, Any], runner=run_termux_cmd) -> str:
    on = bool(arguments.get("on", True))
    rc, out = runner(["termux-torch", "on" if on else "off"])
    if rc != 0:
        return f"Không điều khiển được đèn pin: {out}"
    return "Đã bật đèn pin trên điện thoại." if on else "Đã tắt đèn pin trên điện thoại."


def phone_find() -> str:
    dev = get_device_name()
    try:
        subprocess.Popen(["termux-vibrate", "-f", "-d", "1500"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if os.path.isfile(_ALARM_WAV):
            subprocess.Popen(
                ["mpv", "--no-video", "--really-quiet", "--loop=2", _ALARM_WAV],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        return f"Đang rung và phát chuông tìm điện thoại {dev}."
    except Exception as exc:
        return f"Không tìm được điện thoại: {exc}"


def phone_notifications(arguments: dict[str, Any], runner=run_termux_cmd) -> str:
    limit = max(1, min(10, int(arguments.get("limit", 5) or 5)))
    app_filter = str(arguments.get("app", "") or "").strip().lower()
    rc, out = runner(["termux-notification-list"], timeout=10)
    if rc != 0:
        return f"Không đọc được thông báo (cần cấp quyền Notification Access cho Termux:API): {out}"
    try:
        items = parse_termux_json(out)
        if not isinstance(items, list) or not items:
            return "Hiện không có thông báo mới nào trên điện thoại."
        lines: list[str] = []
        seen: set[str] = set()
        for it in items:
            pkg = str(it.get("packageName", "")).strip()
            title = str(it.get("title", "")).strip()
            content = str(it.get("content", "")).strip()
            if not title and not content:
                continue
            haystack = f"{pkg} {title} {content}".lower()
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


def phone_volume(arguments: dict[str, Any], runner=run_termux_cmd) -> str:
    dev = get_device_name()
    pct = max(0, min(100, int(arguments.get("percent", 70) or 0)))
    stream = str(arguments.get("stream", "music") or "music").strip().lower()
    if stream not in STREAM_NAMES_VI:
        stream = "music"
    vols = get_phone_volumes(runner=runner)
    max_vol = vols.get(stream, (0, 15))[1]
    level = round(pct * max_vol / 100)
    rc2, out2 = runner(["termux-volume", stream, str(level)], timeout=3)
    if rc2 != 0:
        return f"Không chỉnh được âm lượng điện thoại: {out2}"
    return f"Đã đặt âm lượng {STREAM_NAMES_VI[stream]} điện thoại {dev} ở mức {pct}% ({level}/{max_vol})."


def phone_utility(arguments: dict[str, Any], runner=run_termux_cmd) -> str:
    dev = get_device_name()
    action = str(arguments.get("action", "") or "").strip().lower()
    target = str(arguments.get("target", "") or "").strip().lower()
    title = str(arguments.get("title", "") or "").strip()
    text = str(arguments.get("text", "") or "").strip()
    url = str(arguments.get("url", "") or "").strip()

    if action == "device_health":
        parts: list[str] = []
        rc_b, out_b = runner(["termux-battery-status"], timeout=3)
        if rc_b == 0:
            try:
                b = parse_termux_json(out_b)
                st_vi = {"CHARGING": "đang sạc", "FULL": "đầy", "DISCHARGING": "đang xả"}.get(b.get("status", ""), "")
                parts.append(f"Pin {b.get('percentage', '?')}% ({st_vi}, {b.get('temperature', '?')}°C)")
            except Exception:
                pass
        try:
            mem: dict[str, int] = {}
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
        try:
            st_path = "/data" if os.path.exists("/data") else "/"
            du = shutil.disk_usage(st_path)
            parts.append(f"Bộ nhớ trống {du.free / (1024 ** 3):.1f}/{du.total / (1024 ** 3):.1f} GB")
        except Exception:
            pass
        rc_a, out_a = runner(["termux-audio-info"], timeout=3)
        if rc_a == 0:
            try:
                au = parse_termux_json(out_a)
                if au.get("BLUETOOTH_A2DP_IS_ON"):
                    parts.append("Đang kết nối tai nghe/loa Bluetooth")
                elif au.get("WIREDHEADSET_IS_CONNECTED"):
                    parts.append("Đang cắm tai nghe dây")
                else:
                    parts.append("Đang dùng loa ngoài")
            except Exception:
                pass
        vols = get_phone_volumes(runner=runner)
        if vols:
            m_v, m_max = vols.get("music", (0, 15))
            r_v, r_max = vols.get("ring", (0, 15))
            parts.append(f"Âm lượng nhạc {round(m_v * 100 / m_max) if m_max else 0}%, chuông {round(r_v * 100 / r_max) if r_max else 0}%")
        parts.append(f"IP {get_local_ip()}")
        return f"Tình trạng {dev}: " + " | ".join(parts) + "."

    if action == "silent_mode":
        mode = target or "silent"
        vols = get_phone_volumes(runner=runner)
        ring_max = vols.get("ring", (0, 15))[1]
        notif_max = vols.get("notification", (0, 15))[1]
        if mode in ("silent", "mute", "off", "im_lang"):
            r_lvl, n_lvl, label = 0, 0, "im lặng (tắt chuông và thông báo)"
        elif mode in ("loud", "max", "to"):
            r_lvl, n_lvl, label = ring_max, notif_max, "chuông to tối đa (100%)"
        else:
            r_lvl, n_lvl, label = round(ring_max * 0.7), round(notif_max * 0.7), "bình thường (chuông 70%)"
        rc1, out1 = runner(["termux-volume", "ring", str(r_lvl)], timeout=3)
        rc2, out2 = runner(["termux-volume", "notification", str(n_lvl)], timeout=3)
        if rc1 != 0 or rc2 != 0:
            return f"Không đổi được chế độ chuông điện thoại: {out1 or out2}"
        return f"Đã chuyển điện thoại {dev} sang chế độ {label}."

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
        rc, out = runner(cmd, timeout=4)
        if rc != 0:
            return f"Không gửi được thông báo lên điện thoại: {out}"
        return f"Đã gửi thông báo '{notif_title}' lên màn hình điện thoại {dev}."

    if action == "toast":
        if not text:
            return "Thiếu nội dung để hiện toast trên điện thoại."
        rc, out = runner(["termux-toast", "-s", text[:180]], timeout=3)
        if rc != 0:
            return f"Không hiện được toast trên điện thoại: {out}"
        return f"Đã hiện thông báo nhanh trên màn hình {dev}: {text[:80]}"

    if action == "copy_clipboard":
        if not text:
            return "Thiếu nội dung cần chép vào clipboard điện thoại."
        rc, out = runner(["termux-clipboard-set", text[:2000]], timeout=3)
        if rc != 0:
            return f"Không chép được vào clipboard điện thoại: {out}"
        return f"Đã chép vào bộ nhớ tạm điện thoại {dev} ({len(text[:2000])} ký tự), bạn chỉ cần nhấn Dán."

    if action == "vibrate":
        try:
            dur = max(100, min(2000, int(arguments.get("duration_ms", 400) or 400)))
        except Exception:
            dur = 400
        rc, out = runner(["termux-vibrate", "-f", "-d", str(dur)], timeout=3)
        if rc != 0:
            return f"Không rung được điện thoại: {out}"
        return f"Đã rung điện thoại {dev} ({dur}ms)."

    if action == "brightness":
        raw_val = str(arguments.get("target") or arguments.get("text") or arguments.get("percent") or "").strip().lower()
        if raw_val in ("auto", "tu_dong", "tự động"):
            rc, out = runner(["termux-brightness", "auto"], timeout=3)
            if rc != 0:
                return f"Không bật được sáng tự động (cần cấp quyền Modify System Settings cho Termux:API): {out}"
            return f"Đã bật độ sáng tự động trên điện thoại {dev}."
        try:
            pct = max(0, min(100, int(float(raw_val or 60))))
        except Exception:
            return "Mức độ sáng không hợp lệ (nhập 0-100 hoặc 'auto')."
        lvl = round(pct * 255 / 100)
        rc, out = runner(["termux-brightness", str(lvl)], timeout=3)
        if rc != 0:
            return f"Không chỉnh được độ sáng điện thoại (cần cấp quyền Modify System Settings cho Termux:API): {out}"
        return f"Đã đặt độ sáng màn hình {dev} ở mức {pct}%."

    if action == "read_clipboard":
        rc, out = runner(["termux-clipboard-get"], timeout=3)
        if rc != 0:
            return f"Không đọc được clipboard điện thoại: {out}"
        # Strip Termux:API warning line if present
        lines = [ln for ln in out.splitlines() if "Unsupported argument type:" not in ln]
        clip = "\n".join(lines).strip()
        if not clip:
            return f"Clipboard trên điện thoại {dev} hiện đang trống."
        return f"Nội dung clipboard trên {dev}: {clip[:300]}"

    if action == "wifi_info":
        rc, out = runner(["termux-wifi-connectioninfo"], timeout=4)
        if rc != 0:
            return f"Không đọc được thông tin Wi-Fi điện thoại: {out}"
        try:
            d = parse_termux_json(out)
            ssid = d.get("ssid") or "chưa kết nối"
            ip = d.get("ip") or get_local_ip()
            spd = d.get("link_speed_mbps", -1)
            spd_str = f", tốc độ {spd} Mbps" if isinstance(spd, (int, float)) and spd > 0 else ""
            return f"Wi-Fi {dev}: SSID {ssid}, IP {ip}{spd_str}."
        except Exception:
            return f"Wi-Fi {dev}: IP {get_local_ip()}."

    if action == "open_url":
        if not url or not url.startswith(("http://", "https://")):
            return "Thiếu đường link hợp lệ (http:// hoặc https://) để mở trên điện thoại."
        rc, out = runner(["termux-open-url", url], timeout=4)
        if rc != 0:
            return f"Không mở được link trên điện thoại: {out}"
        return f"Đã mở link trên điện thoại {dev}."

    if action == "open_app":
        app_key = (target or text).strip().lower()
        if not app_key:
            return "Chưa nói tên ứng dụng cần mở (VD: youtube, zalo, facebook, messenger, tiktok, maps, chrome, spotify, gmail, telegram, shopee, grab, camera, settings)."
        return _open_android_app(app_key, dev, runner=runner)

    return (
        "Hành động phone_utility không hợp lệ. Hỗ trợ: device_health, silent_mode, brightness, "
        "open_app, open_url, read_clipboard, copy_clipboard, wifi_info, send_notification, toast, vibrate."
    )


_PKG_CACHE: tuple[float, list[str]] = (0.0, [])

# (aliases, display_label, package_match_rules, exclude_substrs, fallback_url)
_APP_CATALOG: list[tuple[tuple[str, ...], str, list[str], list[str], str | None]] = [
    (("youtube music", "yt music"), "YouTube Music", ["youtube.music"], [], "https://music.youtube.com"),
    (("youtube", "ytb"), "YouTube", ["com.google.android.youtube", "android.youtube", "youtube"], ["music"], "https://www.youtube.com"),
    (("zalopay", "zalo pay"), "ZaloPay", ["zalopay"], [], None),
    (("zalo",), "Zalo", ["com.zing.zalo"], ["zalopay"], "https://zalo.me"),
    (("messenger",), "Messenger", ["com.facebook.orca"], [], "https://m.me"),
    (("facebook", "fb"), "Facebook", ["com.facebook.katana", "com.facebook.lite"], [], "https://www.facebook.com"),
    (("tiktok",), "TikTok", ["com.ss.android.ugc.trill", "com.zhiliaoapp.musically"], [], "https://www.tiktok.com"),
    (("google maps", "bản đồ", "maps"), "Google Maps", ["com.google.android.apps.maps"], [], "https://maps.google.com"),
    (("chrome", "trình duyệt"), "Chrome", ["com.android.chrome"], [], "https://www.google.com"),
    (("gmail", "email"), "Gmail", ["com.google.android.gm"], [], None),
    (("telegram",), "Telegram", ["org.telegram.messenger", "telegram"], [], None),
    (("spotify",), "Spotify", ["com.spotify.music"], [], "https://open.spotify.com"),
    (("shopee",), "Shopee", ["com.shopee.vn", "shopee"], ["spx"], None),
    (("grab",), "Grab", ["com.grabtaxi.passenger", "grab"], [], None),
    (("camera", "máy ảnh"), "Camera", ["com.android.camera"], ["tools", "extensions"], None),
]


def _list_installed_packages(runner=run_termux_cmd) -> list[str]:
    global _PKG_CACHE
    now = time.time()
    if runner is run_termux_cmd and _PKG_CACHE[1] and (now - _PKG_CACHE[0]) < 60.0:
        return _PKG_CACHE[1]
    rc, out = runner(["/system/bin/pm", "list", "packages", "--user", "0"], timeout=4)
    if rc != 0 or not out:
        return []
    pkgs = [ln.split("package:", 1)[1].strip() for ln in out.splitlines() if ln.startswith("package:")]
    if runner is run_termux_cmd and pkgs:
        _PKG_CACHE = (now, pkgs)
    return pkgs


def _resolve_launcher_activity(pkg: str, runner=run_termux_cmd) -> str | None:
    rc, out = runner(["/system/bin/cmd", "package", "resolve-activity", "--brief", "--user", "0", pkg], timeout=4)
    if rc != 0 or not out or "No activity found" in out:
        return None
    for ln in reversed(out.splitlines()):
        s = ln.strip()
        if "/" in s and " " not in s:
            return s
    return None


def _open_android_app(app_key: str, dev: str, runner=run_termux_cmd) -> str:
    if any(k in app_key for k in ("settings", "cài đặt")):
        rc, out = runner(["am", "start", "--user", "0", "-a", "android.settings.SETTINGS"], timeout=4)
        if rc == 0 and "Error:" not in out and "Exception" not in out:
            return f"Đã mở Cài đặt trên điện thoại {dev}."
        return f"Không mở được Cài đặt trên điện thoại: {out}"

    label = app_key.title()
    match_rules: list[str] = []
    excludes: list[str] = []
    fallback_url: str | None = None

    for aliases, disp, rules, excl, fb_url in _APP_CATALOG:
        if any(a in app_key for a in aliases):
            label, match_rules, excludes, fallback_url = disp, rules, excl, fb_url
            break

    pkgs = _list_installed_packages(runner=runner)
    candidate_pkgs: list[str] = []

    if match_rules:
        for rule in match_rules:
            for p in pkgs:
                if rule in p.lower() and not any(ex in p.lower() for ex in excludes):
                    if p not in candidate_pkgs:
                        candidate_pkgs.append(p)
        # If pm list didn't return anything (e.g. restricted env), still try exact dotted rules
        if not candidate_pkgs:
            candidate_pkgs = [r for r in match_rules if "." in r]
    else:
        token = _strip_vi_accents(app_key).replace(" ", "")
        if len(token) >= 2:
            for p in pkgs:
                if token in p.lower():
                    candidate_pkgs.append(p)

    last_err = ""
    for pkg in candidate_pkgs:
        comp = _resolve_launcher_activity(pkg, runner=runner)
        if comp:
            rc, out = runner(["am", "start", "--user", "0", "-n", comp], timeout=4)
            if rc == 0 and "Error:" not in out and "Exception" not in out:
                return f"Đã mở {label} ({pkg}) trên điện thoại {dev}."
            last_err = out

    if fallback_url:
        rc, out = runner(["am", "start", "--user", "0", "-a", "android.intent.action.VIEW", "-d", fallback_url], timeout=4)
        if rc == 0 and "Error:" not in out and "Exception" not in out:
            return f"Đã mở {label} trên điện thoại {dev}."
        last_err = out

    if not candidate_pkgs and not fallback_url:
        return f"Không tìm thấy ứng dụng '{app_key}' trên điện thoại {dev}."
    return f"Không mở được {label} trên điện thoại: {last_err}"


def _strip_vi_accents(s: str) -> str:
    import unicodedata
    s = s.replace("đ", "d").replace("Đ", "D")
    return "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn").lower().strip()


def _resolve_contact_number(query: str, runner=run_termux_cmd) -> tuple[str | None, str]:
    """Resolve a phone number directly or search Android contacts by name (accent-insensitive)."""
    raw = str(query or "").strip()
    digits = "".join(ch for ch in raw if ch.isdigit() or ch == "+")
    if len(digits) >= 7:
        return digits, raw
    rc, out = runner(["termux-contact-list"], timeout=6)
    if rc != 0:
        return None, f"Không đọc được danh bạ (cần cấp quyền Danh bạ cho Termux:API): {out}"
    try:
        contacts = parse_termux_json(out)
        if not isinstance(contacts, list):
            return None, "Danh bạ trống."
        q_norm = _strip_vi_accents(raw)
        for c in contacts:
            cname = str(c.get("name") or "").strip()
            cnum = str(c.get("number") or "").strip()
            if cname and cnum and q_norm in _strip_vi_accents(cname):
                return cnum, cname
        return None, f"Không tìm thấy liên hệ '{raw}' trong danh bạ."
    except Exception as exc:
        return None, f"Lỗi đọc danh bạ: {exc}"


def phone_comms(arguments: dict[str, Any], runner=run_termux_cmd) -> str:
    """Phone communication controls: call_log, find_contact, call, sms_read, sms_send."""
    dev = get_device_name()
    action = str(arguments.get("action") or "").strip().lower()
    target = str(arguments.get("target") or "").strip()
    message = str(arguments.get("message") or "").strip()
    try:
        limit = max(1, min(10, int(arguments.get("limit") or 5)))
    except Exception:
        limit = 5

    if action == "call_log":
        rc, out = runner(["termux-call-log", "-l", str(limit)], timeout=6)
        if rc != 0:
            return f"Không đọc được nhật ký cuộc gọi (cần cấp quyền Call Log cho Termux:API): {out}"
        try:
            items = parse_termux_json(out)
            if not isinstance(items, list) or not items:
                return "Chưa có cuộc gọi gần đây nào."
            type_vi = {"INCOMING": "Gọi đến", "OUTGOING": "Gọi đi", "MISSED": "Gọi nhỡ", "REJECTED": "Từ chối"}
            lines = []
            for it in items[:limit]:
                who = str(it.get("name") or it.get("phone_number") or "Ẩn danh").strip()
                tp = type_vi.get(str(it.get("type") or "").upper(), str(it.get("type") or ""))
                dt = str(it.get("date") or "")[:16]
                lines.append(f"{tp} {who} ({dt})")
            return f"Cuộc gọi gần nhất trên {dev}: " + "; ".join(lines) + "."
        except Exception as exc:
            return f"Lỗi đọc cuộc gọi: {exc}"

    if action == "find_contact":
        if not target:
            return "Chưa nói tên người cần tìm trong danh bạ."
        num, info = _resolve_contact_number(target, runner=runner)
        if not num:
            return info
        return f"Liên hệ {info}: số điện thoại {num}."

    if action == "call":
        if not target:
            return "Chưa nói tên hoặc số điện thoại cần gọi."
        num, info = _resolve_contact_number(target, runner=runner)
        if not num:
            return info
        rc, out = runner(["termux-telephony-call", num], timeout=5)
        if rc != 0:
            return f"Không thực hiện được cuộc gọi (cần cấp quyền Điện thoại cho Termux:API): {out}"
        return f"Đang gọi {info} ({num}) trên điện thoại {dev}."

    if action == "sms_read":
        rc, out = runner(["termux-sms-list", "-l", str(limit)], timeout=6)
        if rc != 0:
            return f"Không đọc được tin nhắn SMS (cần cấp quyền SMS cho Termux:API): {out}"
        try:
            items = parse_termux_json(out)
            if not isinstance(items, list) or not items:
                return "Không có tin nhắn SMS mới nào."
            lines = []
            for it in items[:limit]:
                sender = str(it.get("sender") or it.get("number") or "Ẩn danh").strip()
                body = str(it.get("body") or "").replace("\n", " ").strip()[:100]
                lines.append(f"[{sender}] {body}")
            return f"Tin nhắn SMS gần nhất trên {dev}: " + "; ".join(lines)
        except Exception as exc:
            return f"Lỗi đọc SMS: {exc}"

    if action == "sms_send":
        if not target or not message:
            return "Cần nhập cả người nhận (tên/số điện thoại) và nội dung tin nhắn."
        num, info = _resolve_contact_number(target, runner=runner)
        if not num:
            return info
        rc, out = runner(["termux-sms-send", "-n", num, message[:300]], timeout=6)
        if rc != 0:
            return f"Không gửi được SMS (cần cấp quyền SMS cho Termux:API): {out}"
        return f"Đã gửi tin nhắn SMS tới {info} ({num}): '{message[:80]}'."

    return "Hành động phone_comms không hợp lệ. Hỗ trợ: call_log, find_contact, call, sms_read, sms_send."
