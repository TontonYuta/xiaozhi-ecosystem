"""Smart Home Scenes, Universal Device Sleep Timers & Android TV Upgrade/Boost Engine.

Cleanly separated orchestration module combining:
- `smart_tv` (TV Wi-Fi DIAL/WS/ADB + IR)
- `ir_remote` (AC 12 brands + Fan 8 brands)
- `phone_device` (Mi 10S silent mode / notifications)
- `oled_proxy` (PC Focus Mode / Lock)

Features:
1. One-tap & Voice Smart Scenes (`movie`, `sleep`, `work`, `welcome`)
2. Universal Sleep Timer for TV / AC / Fan (adds smart timer to ANY old TV/AC/Fan!)
3. Android TV Upgrader (`install_smarttube` from yuliskov/SmartTube GitHub releases via ADB,
   and `boost_tv` cache cleaner to speed up laggy Android TVs)
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
import urllib.request
from typing import Any

import iot_hub
import ir_remote
import oled_proxy
import phone_device
import smart_tv

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
APK_CACHE_DIR = os.path.join(BASE_DIR, "apk_cache")

_TIMERS_LOCK = threading.Lock()
_ACTIVE_TIMERS: dict[str, dict[str, Any]] = {}


# ---------------------------------------------------------------------------
# 1. Smart Home Scenes (1 command controls TV + AC + Fan + Phone + PC)
# ---------------------------------------------------------------------------


def run_scene(
    scene_name: str,
    *,
    tv_fn=smart_tv.tv_control,
    ir_fn=ir_remote.ir_control,
    phone_fn=phone_device.phone_utility,
    pc_fn=oled_proxy.proxy_pc_quick,
    lights_fn=iot_hub.control_all_lights,
) -> dict[str, Any]:
    s = str(scene_name or "").strip().lower()
    alias = {
        "xem phim": "movie", "phim": "movie", "movie": "movie", "cinema": "movie",
        "đi ngủ": "sleep", "ngủ": "sleep", "sleep": "sleep", "goodnight": "sleep",
        "làm việc": "work", "tập trung": "work", "work": "work", "focus": "work",
        "về nhà": "welcome", "welcome": "welcome", "home": "welcome",
    }
    key = alias.get(s, s)
    steps: list[str] = []

    if key == "movie":
        r_tv = tv_fn({"action": "open_app", "query": "smarttube"})
        if not r_tv.get("ok"):
            r_tv = tv_fn({"action": "power"})
        steps.append(f"TV: {r_tv.get('message', 'OK')}")
        r_ac = ir_fn({"device": "ac", "action": "set", "temp": 25, "mode": "cool", "fan": "low"})
        steps.append(f"Điều hòa: {r_ac.get('message', 'OK')}")
        r_lt = lights_fn("on", brightness=20)
        if r_lt.get("count", 0) > 0:
            steps.append(f"Đèn: {r_lt.get('message')}")
        r_ph = phone_fn({"action": "silent_mode", "target": "silent"})
        steps.append(f"Mi 10S: {r_ph}")
        return {"ok": True, "scene": "movie", "steps": steps, "message": "Đã bật chế độ Xem phim (TV + Điều hòa 25°C + Dịu đèn 20% + Điện thoại im lặng)."}

    if key == "sleep":
        r_tv = tv_fn({"action": "power"})
        steps.append(f"TV: {r_tv.get('message', 'OK')}")
        r_ac = ir_fn({"device": "ac", "action": "set", "temp": 27, "mode": "cool", "fan": "low"})
        steps.append(f"Điều hòa: {r_ac.get('message', 'OK')}")
        r_lt = lights_fn("off")
        if r_lt.get("count", 0) > 0:
            steps.append(f"Đèn: {r_lt.get('message')}")
        r_ph = phone_fn({"action": "silent_mode", "target": "silent"})
        steps.append(f"Mi 10S: {r_ph}")
        try:
            pc_fn({"action": "power", "target": "lock"})
            steps.append("PC: Đã khóa màn hình")
        except Exception:
            pass
        return {"ok": True, "scene": "sleep", "steps": steps, "message": "Đã bật chế độ Đi ngủ (Tắt TV + Tắt đèn + Điều hòa 27°C + Im lặng điện thoại + Khóa PC)."}

    if key == "work":
        r_tv = tv_fn({"action": "power"})
        steps.append(f"TV: {r_tv.get('message', 'OK')}")
        r_lt = lights_fn("on", brightness=100)
        if r_lt.get("count", 0) > 0:
            steps.append(f"Đèn: {r_lt.get('message')}")
        st, r_pc = pc_fn({"action": "focus_mode", "value": "on"})
        steps.append(f"PC: {r_pc.get('message') or r_pc.get('error') or st}")
        return {"ok": True, "scene": "work", "steps": steps, "message": "Đã bật chế độ Làm việc (Tắt TV + Đèn sáng 100% + Chế độ tập trung trên PC)."}

    if key == "welcome":
        r_lt = lights_fn("on")
        if r_lt.get("count", 0) > 0:
            steps.append(f"Đèn: {r_lt.get('message')}")
        r_ac = ir_fn({"device": "ac", "action": "set", "temp": 25, "mode": "cool", "fan": "auto"})
        steps.append(f"Điều hòa: {r_ac.get('message', 'OK')}")
        r_fan = ir_fn({"device": "fan", "action": "power"})
        steps.append(f"Quạt: {r_fan.get('message', 'OK')}")
        r_tv = tv_fn({"action": "power"})
        steps.append(f"TV: {r_tv.get('message', 'OK')}")
        return {"ok": True, "scene": "welcome", "steps": steps, "message": "Chào mừng bạn về nhà! Đã bật đèn, điều hòa 25°C, quạt và TV."}

    return {"ok": False, "message": f"Chưa hỗ trợ kịch bản '{scene_name}'. Hỗ trợ: movie (Xem phim), sleep (Đi ngủ), work (Làm việc), welcome (Về nhà)."}


# ---------------------------------------------------------------------------
# 2. Universal Device Sleep Timers (TV / AC / Fan)
# ---------------------------------------------------------------------------


def _execute_timer_action(timer_id: str, device: str, tv_fn=smart_tv.tv_control, ir_fn=ir_remote.ir_control) -> None:
    with _TIMERS_LOCK:
        _ACTIVE_TIMERS.pop(timer_id, None)
    try:
        if device in ("tv", "all"):
            tv_fn({"action": "power"})
        if device in ("ac", "all"):
            ir_fn({"device": "ac", "action": "off"})
        if device in ("fan", "all"):
            ir_fn({"device": "fan", "action": "power"})
    except Exception:
        pass


def set_device_timer(
    device: str,
    minutes: int,
    *,
    tv_fn=smart_tv.tv_control,
    ir_fn=ir_remote.ir_control,
) -> dict[str, Any]:
    d = str(device or "tv").strip().lower()
    d_map = {
        "tv": "tv", "tivi": "tv",
        "ac": "ac", "điều hòa": "ac", "máy lạnh": "ac",
        "fan": "fan", "quạt": "fan",
        "all": "all", "tất cả": "all",
    }
    norm = d_map.get(d)
    if not norm:
        return {"ok": False, "message": "Thiết bị hẹn tắt không hợp lệ (chọn: tv, ac, fan, hoặc all)."}
    try:
        mins = max(1, min(720, int(minutes)))
    except Exception:
        return {"ok": False, "message": "Số phút hẹn giờ không hợp lệ (1 đến 720 phút)."}

    tid = f"{norm}_{int(time.time()) % 100000}"
    fire_at = time.time() + mins * 60
    t = threading.Timer(mins * 60, _execute_timer_action, args=(tid, norm, tv_fn, ir_fn))
    t.daemon = True
    t.start()

    lbl = {"tv": "TV", "ac": "Điều hòa", "fan": "Quạt", "all": "TV, Điều hòa và Quạt"}[norm]
    with _TIMERS_LOCK:
        _ACTIVE_TIMERS[tid] = {"id": tid, "device": norm, "label": lbl, "minutes": mins, "fire_at": fire_at, "timer": t}
    return {"ok": True, "timer_id": tid, "message": f"Đã hẹn {mins} phút nữa tự động tắt {lbl}."}


def list_device_timers() -> list[dict[str, Any]]:
    now = time.time()
    out: list[dict[str, Any]] = []
    with _TIMERS_LOCK:
        for tid, item in list(_ACTIVE_TIMERS.items()):
            rem_s = max(0, int(item["fire_at"] - now))
            out.append({
                "id": tid,
                "device": item["device"],
                "label": item["label"],
                "remaining_min": max(1, (rem_s + 59) // 60) if rem_s > 0 else 0,
            })
    return out


def cancel_device_timer(timer_id: str = "") -> dict[str, Any]:
    with _TIMERS_LOCK:
        if not timer_id or timer_id == "all":
            n = len(_ACTIVE_TIMERS)
            for item in _ACTIVE_TIMERS.values():
                item["timer"].cancel()
            _ACTIVE_TIMERS.clear()
            return {"ok": True, "message": f"Đã hủy toàn bộ {n} hẹn giờ tắt thiết bị."}
        item = _ACTIVE_TIMERS.pop(timer_id, None)
        if not item:
            return {"ok": False, "message": f"Không tìm thấy hẹn giờ '{timer_id}'."}
        item["timer"].cancel()
        return {"ok": True, "message": f"Đã hủy hẹn giờ tắt {item['label']}."}


# ---------------------------------------------------------------------------
# 3. Android TV Upgrader & Speed Booster (SmartTube 1-Click Installer + Cache Clean)
# ---------------------------------------------------------------------------


def _fetch_latest_smarttube_apk_url(timeout: float = 8.0) -> tuple[str | None, str]:
    api_url = "https://api.github.com/repos/yuliskov/SmartTube/releases/latest"
    req = urllib.request.Request(api_url, headers={"User-Agent": "Xiaozhi-TV-Upgrader/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.loads(r.read().decode("utf-8", errors="ignore"))
    tag = str(data.get("tag_name") or "latest")
    for asset in data.get("assets") or []:
        name = str(asset.get("name") or "")
        url = str(asset.get("browser_download_url") or "")
        if name.endswith(".apk") and ("armeabi-v7a" in name or "universal" in name or "stable" in name.lower()):
            return url, tag
    for asset in data.get("assets") or []:
        url = str(asset.get("browser_download_url") or "")
        if url.endswith(".apk"):
            return url, tag
    return None, tag


def upgrade_android_tv(
    action: str,
    tv_ip: str = "",
    *,
    adb_runner=smart_tv._run_adb,
    release_fetcher=_fetch_latest_smarttube_apk_url,
) -> dict[str, Any]:
    """Upgrade or optimize an Android TV / Google TV over Wi-Fi ADB."""
    prefs = smart_tv.load_tv_prefs()
    ip = (tv_ip or prefs.get("tv_ip") or "").strip()
    if not ip:
        return {
            "ok": False,
            "message": "Chưa có IP Android TV. Hãy bấm 'Quét Smart TV' trong Tab Thiết bị → TV hoặc nhập IP Android TV trước.",
        }

    act = str(action or "").strip().lower()

    if act in ("boost", "boost_tv", "clean"):
        ok1, out1 = adb_runner(ip, ["shell", "pm", "trim-caches", "512M"])
        ok2, _ = adb_runner(ip, ["shell", "am", "kill-all"])
        if not ok1 and not ok2:
            return {
                "ok": False,
                "message": f"Không kết nối được ADB tới TV ({ip}:5555). Hãy bật 'Gỡ lỗi USB / Network Debugging' trong Cài đặt nhà phát triển trên Android TV ({out1}).",
            }
        return {"ok": True, "message": f"Đã dọn rác bộ nhớ đệm & giải phóng RAM giúp Android TV ({ip}) chạy mượt hơn!"}

    if act in ("install_smarttube", "smarttube", "upgrade_youtube"):
        if not shutil.which("adb") and adb_runner is smart_tv._run_adb:
            return {"ok": False, "message": "Trên Mi 10S chưa cài gói `android-tools` (chạy `pkg install android-tools` trong Termux để bật cài APK lên Android TV)."}
        try:
            apk_url, tag = release_fetcher()
        except Exception as exc:
            return {"ok": False, "message": f"Không tải được thông tin bản SmartTube mới nhất từ GitHub: {exc}"}
        if not apk_url:
            return {"ok": False, "message": "Không tìm thấy file APK SmartTube phù hợp trên GitHub."}

        os.makedirs(APK_CACHE_DIR, exist_ok=True)
        apk_path = os.path.join(APK_CACHE_DIR, f"smarttube_{tag}.apk")
        if not os.path.isfile(apk_path) or os.path.getsize(apk_path) < 100_000:
            try:
                urllib.request.urlretrieve(apk_url, apk_path)
            except Exception as exc:
                return {"ok": False, "message": f"Lỗi tải SmartTube APK ({tag}): {exc}"}

        ok_inst, out_inst = adb_runner(ip, ["install", "-r", apk_path])
        if not ok_inst:
            return {
                "ok": False,
                "message": f"Đã tải SmartTube {tag} nhưng chưa cài được lên TV ({ip}): {out_inst}. Hãy bật ADB Debugging trên TV và nhấn 'Cho phép' trên màn hình TV.",
            }
        return {"ok": True, "version": tag, "message": f"Đã cài đặt thành công SmartTube {tag} (YouTube không quảng cáo + SponsorBlock) lên Android TV ({ip})!"}

    return {"ok": False, "message": "Hành động nâng cấp TV hợp lệ: install_smarttube (cài YouTube không quảng cáo) hoặc boost_tv (dọn rác tăng tốc TV)."}
