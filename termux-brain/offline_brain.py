"""Hybrid Online/Offline AI Brain for Xiaozhi 3-Robot Ecosystem.

Cleanly separated 3-tier Offline Failover architecture:
1. Connectivity & Mode Manager (`auto` Hybrid | `online` | `offline`) with 15s cached probe
2. Tier 1 — Zero-Latency Local Intent Router (0ms, 0 MB RAM):
   Executes Vietnamese voice commands 100% offline:
   - Smart Scenes (Xem phim, Đi ngủ, Làm việc, Về nhà) & Sleep Timers
   - TV / AC / Fan (IR Blaster + LAN)
   - Smart Home IoT LAN (Lights, Switches, Curtains, Sensors)
   - Phone Mi 10S (Torch, Battery, Silent mode, Open apps)
   - Multi-PC LAN (Volume, Media, Lock, Status)
   - Offline Cached Music (`music_cache/*.mp3`)
   - Time / Date / Local Notes
3. Tier 2 — Local Quantized LLM (GGUF Q4_K_M via `llama.cpp` :8080 or `Ollama` :11434)
   Handles open-ended Vietnamese conversation when offline.
4. Tier 3 — Offline TTS (`piper` ONNX or Android built-in `termux-tts-speak`).
"""

from __future__ import annotations

import datetime
import json
import os
import re
import shutil
import socket
import subprocess
import time
import unicodedata
import urllib.request
from typing import Any

import iot_hub
import ir_remote
import oled_proxy
import phone_device
import smart_scenes
import smart_tv

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
OFFLINE_CONFIG_PATH = os.path.join(BASE_DIR, "offline_config.json")
MUSIC_CACHE_DIR = os.path.join(BASE_DIR, "music_cache")

_NET_CACHE: tuple[float, bool] = (0.0, True)


def _norm(s: str) -> str:
    s = str(s or "").replace("đ", "d").replace("Đ", "D")
    return "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn").lower().strip()


# ---------------------------------------------------------------------------
# 1. Config & Connectivity Manager
# ---------------------------------------------------------------------------


def load_offline_config() -> dict[str, Any]:
    default: dict[str, Any] = {
        "mode": "auto",  # auto (Hybrid), online, offline
        "local_llm_url": os.environ.get("LOCAL_LLM_URL", "http://127.0.0.1:8080").strip().rstrip("/"),
        "local_llm_model": os.environ.get("LOCAL_LLM_MODEL", "qwen2.5:1.5b").strip(),
        "offline_tts": "auto",  # auto (piper -> termux-tts-speak)
    }
    try:
        if os.path.isfile(OFFLINE_CONFIG_PATH):
            with open(OFFLINE_CONFIG_PATH, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                default.update(data)
    except Exception:
        pass
    if default.get("mode") not in ("auto", "online", "offline"):
        default["mode"] = "auto"
    return default


def save_offline_config(updates: dict[str, Any]) -> dict[str, Any]:
    cfg = load_offline_config()
    if updates.get("mode") in ("auto", "online", "offline"):
        cfg["mode"] = updates["mode"]
    for k in ("local_llm_url", "local_llm_model", "offline_tts"):
        if k in updates and updates[k] is not None:
            cfg[k] = str(updates[k]).strip().rstrip("/") if k == "local_llm_url" else str(updates[k]).strip()
    try:
        with open(OFFLINE_CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except Exception:
        pass
    return cfg


def check_internet(force: bool = False) -> bool:
    """Fast cached (<30ms) internet reachability probe."""
    global _NET_CACHE
    now = time.monotonic()
    if not force and (now - _NET_CACHE[0]) < 15.0:
        return _NET_CACHE[1]
    ok = False
    for host, port in (("1.1.1.1", 53), ("8.8.8.8", 53)):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(0.8)
        try:
            s.connect((host, port))
            ok = True
            break
        except Exception:
            pass
        finally:
            s.close()
    _NET_CACHE = (now, ok)
    return ok


def _discover_pc_brain_url() -> str:
    """Auto-discover PC Brain Host (:8890) via registered PC IP or UDP :8891."""
    try:
        pcs = oled_proxy.list_pcs()
        for p in pcs:
            if p.get("online") and p.get("ip"):
                return f"http://{p['ip']}:8890"
    except Exception:
        pass
    return ""


def detect_local_llm(base_url: str = "") -> tuple[bool, str]:
    """Check PC Brain Host (:8890) -> configured URL -> Mi 10S Ollama (:11434) -> llama.cpp (:8080)."""
    cfg = load_offline_config()
    pc_brain = _discover_pc_brain_url()
    candidates = [
        u for u in (
            base_url,
            cfg.get("local_llm_url"),
            pc_brain,
            "http://127.0.0.1:11434",
            "http://127.0.0.1:8080",
        ) if u
    ]
    seen: set[str] = set()
    for url in candidates:
        u = url.rstrip("/")
        if u in seen:
            continue
        seen.add(u)
        for ep in ("/health", "/v1/models", "/api/tags"):
            try:
                req = urllib.request.Request(u + ep, method="GET")
                with urllib.request.urlopen(req, timeout=0.9) as r:
                    if 200 <= r.status < 300:
                        return True, u
            except Exception:
                continue
    return False, cfg.get("local_llm_url", "")


def count_cached_songs() -> int:
    if not os.path.isdir(MUSIC_CACHE_DIR):
        return 0
    return sum(1 for f in os.listdir(MUSIC_CACHE_DIR) if f.lower().endswith((".mp3", ".ogg", ".wav", ".m4a")))


def should_use_offline(cfg: dict[str, Any] | None = None, *, net_probe=check_internet) -> bool:
    c = cfg or load_offline_config()
    m = c.get("mode", "auto")
    if m == "offline":
        return True
    if m == "online":
        return False
    return not net_probe()


def get_offline_status(*, net_probe=check_internet, llm_probe=detect_local_llm) -> dict[str, Any]:
    cfg = load_offline_config()
    net_ok = bool(net_probe())
    eff_offline = should_use_offline(cfg, net_probe=lambda: net_ok)
    llm_ok, llm_url = llm_probe(cfg.get("local_llm_url", ""))
    try:
        import offline_voice
        vs = offline_voice.get_offline_voice_status()
    except Exception:
        vs = {}
    has_tts = bool(vs.get("piper_neural_ready") or vs.get("android_tts_ready") or shutil.which("termux-tts-speak"))
    return {
        "ok": True,
        "mode": cfg["mode"],
        "internet_online": net_ok,
        "effective_mode": "offline" if eff_offline else "online",
        "local_llm_ready": llm_ok,
        "local_llm_url": llm_url,
        "local_llm_model": cfg.get("local_llm_model", "qwen2.5:1.5b"),
        "cached_songs": count_cached_songs(),
        "offline_tts_ready": has_tts,
        "piper_neural_ready": bool(vs.get("piper_neural_ready", False)),
        "offline_stt_ready": bool(vs.get("offline_stt_ready", False)),
    }


# ---------------------------------------------------------------------------
# 2. Tier 1 — Zero-Latency Offline Vietnamese Intent Router
# ---------------------------------------------------------------------------


def _match_offline_intent(
    text: str,
    *,
    scene_fn=smart_scenes.run_scene,
    timer_fn=smart_scenes.set_device_timer,
    tv_fn=smart_tv.tv_control,
    ir_fn=ir_remote.ir_control,
    iot_fn=iot_hub.iot_control,
    phone_fn=phone_device.phone_utility,
    pc_fn=oled_proxy.proxy_pc_quick,
) -> dict[str, Any] | None:
    raw = str(text or "").strip()
    n = _norm(raw)
    if not n:
        return None

    # Time & Date (100% local)
    if any(k in n for k in ("may gio", "gio hien tai", "xem gio")):
        now = datetime.datetime.now()
        return {"ok": True, "tier": "local_intent", "message": f"Bây giờ là {now.hour} giờ {now.minute:02d} phút."}
    if any(k in n for k in ("hom nay ngay may", "ngay bao nhieu", "thu may")):
        now = datetime.datetime.now()
        days = ["Thứ Hai", "Thứ Ba", "Thứ Tư", "Thứ Năm", "Thứ Sáu", "Thứ Bảy", "Chủ Nhật"]
        return {"ok": True, "tier": "local_intent", "message": f"Hôm nay là {days[now.weekday()]}, ngày {now.day} tháng {now.month} năm {now.year}."}

    # Smart Home Scenes
    if any(k in n for k in ("xem phim", "che do phim")):
        res = scene_fn("movie")
        return {"ok": bool(res.get("ok")), "tier": "local_intent", "message": res.get("message", "")}
    if any(k in n for k in ("di ngu", "chuc ngu ngon", "che do ngu")):
        res = scene_fn("sleep")
        return {"ok": bool(res.get("ok")), "tier": "local_intent", "message": res.get("message", "")}
    if any(k in n for k in ("che do lam viec", "bat tap trung")):
        res = scene_fn("work")
        return {"ok": bool(res.get("ok")), "tier": "local_intent", "message": res.get("message", "")}
    if "ve nha" in n:
        res = scene_fn("welcome")
        return {"ok": bool(res.get("ok")), "tier": "local_intent", "message": res.get("message", "")}

    # Device Sleep Timers ("hen 30 phut tat tv/dieu hoa/quat")
    m_timer = re.search(r"(\d+)\s*(phut|gio|tieng)", n)
    if m_timer and ("hen" in n or "sau" in n) and "tat" in n:
        val = int(m_timer.group(1))
        mins = val * 60 if m_timer.group(2) in ("gio", "tieng") else val
        dev = "all" if "tat ca" in n or "het" in n else ("ac" if "dieu hoa" in n or "may lanh" in n else ("fan" if "quat" in n else "tv"))
        res = timer_fn(dev, mins)
        return {"ok": bool(res.get("ok")), "tier": "local_intent", "message": res.get("message", "")}

    # Air Conditioner (IR)
    if "dieu hoa" in n or "may lanh" in n:
        if "tat" in n:
            res = ir_fn({"device": "ac", "action": "off"})
            return {"ok": bool(res.get("ok")), "tier": "local_intent", "message": res.get("message", "")}
        m_t = re.search(r"(1[6-9]|2[0-9]|30)\s*do", n)
        temp = int(m_t.group(1)) if m_t else None
        mode = "dry" if "hut am" in n else ("fan" if "quat" in n else ("auto" if "tu dong" in n else "cool"))
        args: dict[str, Any] = {"device": "ac", "action": "set", "mode": mode}
        if temp is not None:
            args["temp"] = temp
        if "dao gio" in n:
            args["swing"] = True
        res = ir_fn(args)
        return {"ok": bool(res.get("ok")), "tier": "local_intent", "message": res.get("message", "")}

    # Electric Fan (IR)
    if "quat" in n and "dieu hoa" not in n:
        act = "swing" if ("dao gio" in n or "quay" in n) else ("speed" if "toc do" in n else ("timer" if "hen gio" in n else "power"))
        res = ir_fn({"device": "fan", "action": act})
        return {"ok": bool(res.get("ok")), "tier": "local_intent", "message": res.get("message", "")}

    # TV (IR / LAN)
    if "tv" in n or "tivi" in n:
        if "tang tieng" in n or "tang am" in n or "to len" in n:
            res = tv_fn({"action": "vol_up", "repeat": 2})
        elif "giam tieng" in n or "giam am" in n or "nho xuong" in n:
            res = tv_fn({"action": "vol_down", "repeat": 2})
        elif "tat tieng" in n or "im lang" in n:
            res = tv_fn({"action": "mute"})
        elif "kenh sau" in n or "chuyen kenh" in n:
            res = tv_fn({"action": "ch_up"})
        elif "kenh truoc" in n:
            res = tv_fn({"action": "ch_down"})
        else:
            res = tv_fn({"action": "power"})
        return {"ok": bool(res.get("ok")), "tier": "local_intent", "message": res.get("message", "")}

    # Smart Home IoT Lights / Switches / Curtains
    if any(k in n for k in ("den", "o cam", "cong tac", "rem")):
        if "den pin" not in n:
            act = "off" if ("tat" in n or "dong" in n) else "on"
            target = "tat ca den" if ("het den" in n or "tat ca den" in n) else raw.replace("bật", "").replace("tắt", "").replace("mở", "").replace("đóng", "").strip()
            res = iot_fn({"action": act, "target": target or "tat ca den"})
            return {"ok": bool(res.get("ok")), "tier": "local_intent", "message": res.get("message", "")}

    # Phone Mi 10S local controls
    if "den pin" in n:
        on = "tat" not in n
        msg = phone_device.phone_torch(on)
        return {"ok": True, "tier": "local_intent", "message": msg}
    if "pin dien thoai" in n or "suc khoe dien thoai" in n:
        return {"ok": True, "tier": "local_intent", "message": phone_fn({"action": "device_health"})}
    if "im lang" in n and "dien thoai" in n:
        return {"ok": True, "tier": "local_intent", "message": phone_fn({"action": "silent_mode", "target": "silent"})}

    # PC LAN local controls
    if "may tinh" in n or "laptop" in n or "pc" in n:
        if "khoa" in n:
            st, res = pc_fn({"action": "power", "target": "lock"})
        elif "tang am" in n or "to len" in n:
            st, res = pc_fn({"action": "volume", "value": "up"})
        elif "giam am" in n or "nho xuong" in n:
            st, res = pc_fn({"action": "volume", "value": "down"})
        elif "tat tieng" in n:
            st, res = pc_fn({"action": "volume", "value": "mute"})
        else:
            st, res = pc_fn({"action": "status"})
        return {"ok": 200 <= st < 300, "tier": "local_intent", "message": res.get("message") or res.get("error") or "Đã gửi lệnh tới PC."}

    return None


# ---------------------------------------------------------------------------
# 3. Tier 2 — Local Quantized LLM (llama.cpp / Ollama GGUF Q4_K_M)
# ---------------------------------------------------------------------------


def query_local_llm(prompt: str, *, cfg: dict[str, Any] | None = None, timeout: float = 35.0) -> tuple[bool, str]:
    """Query local quantized GGUF LLM (`Ollama` :11434 with Snapdragon big.LITTLE tuning or `llama-server` :8080)."""
    c = cfg or load_offline_config()
    llm_ok, base_url = detect_local_llm(c.get("local_llm_url", ""))
    if not llm_ok:
        return False, "Chưa khởi chạy Local LLM (Ollama / llama.cpp) cho câu hỏi mở khi Offline."
    messages = [
        {
            "role": "system",
            "content": "Bạn là trợ lý robot Xiaozhi chạy offline. Trả lời bằng tiếng Việt tự nhiên, ngắn gọn tối đa 2-3 câu.",
        },
        {"role": "user", "content": prompt},
    ]
    is_ollama = ":11434" in base_url
    if is_ollama:
        endpoint = base_url.rstrip("/") + "/api/chat"
        payload: dict[str, Any] = {
            "model": c.get("local_llm_model") or "qwen2.5:1.5b",
            "stream": False,
            "options": {"num_ctx": 1024, "num_predict": 120, "num_thread": 4, "temperature": 0.4},
            "messages": messages,
        }
    else:
        endpoint = base_url.rstrip("/") + "/v1/chat/completions"
        payload = {
            "model": c.get("local_llm_model") or "qwen2.5:1.5b",
            "temperature": 0.4,
            "max_tokens": 120,
            "messages": messages,
        }
    req = urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8", errors="ignore"))
        if is_ollama:
            txt = str((data.get("message") or {}).get("content") or "").strip()
            if txt:
                return True, txt
        else:
            choices = data.get("choices") or []
            if choices:
                txt = str((choices[0].get("message") or {}).get("content") or "").strip()
                if txt:
                    return True, txt
        return False, "Local LLM không trả về câu trả lời."
    except Exception as exc:
        return False, f"Lỗi gọi Local LLM ({base_url}): {exc}"


# ---------------------------------------------------------------------------
# 4. Tier 3 — Offline TTS (`piper` or Android `termux-tts-speak`)
# ---------------------------------------------------------------------------


def speak_offline(text: str) -> bool:
    """Speak Vietnamese text 100% offline (Piper Neural TTS -> fallback Android termux-tts-speak)."""
    try:
        import offline_voice
        ok, _ = offline_voice.speak_vietnamese_offline(text)
        if ok:
            return True
    except Exception:
        pass
    clean = str(text or "").strip()[:400]
    if not clean:
        return False
    if shutil.which("termux-tts-speak"):
        try:
            subprocess.Popen(["termux-tts-speak", "-l", "vi", clean], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
        except Exception:
            pass
    return False


def handle_offline_command(
    text: str,
    *,
    speak: bool = False,
    intent_fn=_match_offline_intent,
    llm_fn=query_local_llm,
) -> dict[str, Any]:
    """Unified Hybrid Offline Brain entrypoint: Tier 1 Local Router -> Tier 2 Quantized LLM."""
    res = intent_fn(text)
    if res is not None:
        if speak and res.get("message"):
            speak_offline(res["message"])
        return {**res, "offline": True}

    ok_llm, ans = llm_fn(text)
    if ok_llm:
        if speak:
            speak_offline(ans)
        return {"ok": True, "offline": True, "tier": "local_llm", "message": ans}

    fallback_msg = (
        "Đang ở chế độ Offline: tôi có thể điều khiển TV, Điều hòa, Quạt, Đèn IoT, Máy tính, Điện thoại và xem giờ ngay lập tức. "
        "Để trò chuyện AI tự do hoàn toàn không cần mạng, hãy chạy `install_offline_llm.sh` (Qwen2.5-1.5B Q4_K_M)."
    )
    return {"ok": False, "offline": True, "tier": "fallback", "message": fallback_msg, "llm_detail": ans}
