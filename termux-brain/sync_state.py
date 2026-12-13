"""Single-Source-of-Truth Ecosystem State Aggregator (`sync_state.py`).

Unifies Robot online/offline status, real Voice channel (Local PC WebSocket vs Xiaozhi Cloud),
PC Brain (:8890) / Ollama / Internet availability, and Mi 10S RAM into 1 fast atomic snapshot.
"""

from __future__ import annotations

import json
import time
import urllib.request
from typing import Any

_PC_PROBE_CACHE: tuple[float, dict[str, Any]] = (0.0, {})


def _probe_pc_services(local_ota_url: str = "", force: bool = False) -> dict[str, Any]:
    global _PC_PROBE_CACHE
    now = time.monotonic()
    if not force and _PC_PROBE_CACHE[1] and (now - _PC_PROBE_CACHE[0]) < 4.0:
        return dict(_PC_PROBE_CACHE[1])

    pc_brain_url = ""
    pc_brain_online = False
    local_server_online = False
    local_clients: list[dict[str, Any]] = []
    local_active_voice = ""
    ota_url = local_ota_url

    try:
        import offline_voice
        urls = offline_voice._discover_pc_brain_tts_urls()
        if urls:
            pc_brain_url = urls[0]
    except Exception:
        pass

    pc_host = ""
    if pc_brain_url:
        pc_host = pc_brain_url.split("://", 1)[-1].split(":")[0]
        try:
            with urllib.request.urlopen(pc_brain_url.rstrip("/") + "/api/pc_brain/voices", timeout=0.6) as r:
                if r.status == 200:
                    pc_brain_online = True
        except Exception:
            pc_brain_online = False
    elif ota_url and "://" in ota_url:
        pc_host = ota_url.split("://", 1)[-1].split(":")[0]

    if pc_host:
        if not ota_url:
            ota_url = f"http://{pc_host}:8003/xiaozhi/ota/"
        try:
            with urllib.request.urlopen(f"http://{pc_host}:8003/api/local_voice/status", timeout=0.6) as r:
                if r.status == 200:
                    d = json.loads(r.read().decode("utf-8", errors="ignore"))
                    local_server_online = bool(d.get("ok"))
                    local_clients = list(d.get("connected_clients") or [])
                    local_active_voice = str(d.get("voice") or "")
                    if d.get("ota_url"):
                        ota_url = str(d["ota_url"])
        except Exception:
            local_server_online = False

    res = {
        "pc_brain_url": pc_brain_url,
        "pc_brain_online": pc_brain_online,
        "local_server_online": local_server_online,
        "local_clients": local_clients,
        "local_active_voice": local_active_voice,
        "local_ota_url": ota_url,
    }
    _PC_PROBE_CACHE = (now, res)
    return dict(res)


def push_voice_to_local_server(voice_id: str, local_ota_url: str = "") -> bool:
    """Sync VieNeu voice choice immediately to running PC Local Voice Server (:8003)."""
    if not str(voice_id or "").startswith("vieneu:"):
        return False
    probe = _probe_pc_services(local_ota_url=local_ota_url)
    ota = probe.get("local_ota_url") or local_ota_url
    if not ota or "://" not in ota:
        return False
    host = ota.split("://", 1)[-1].split(":")[0]
    try:
        req = urllib.request.Request(
            f"http://{host}:8003/api/local_voice/voice",
            data=json.dumps({"voice": voice_id}, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=0.8) as r:
            return r.status == 200
    except Exception:
        return False


def build_sync_state(
    *,
    robot_info: dict[str, Any] | None = None,
    probe_override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return a single unified, honest live state snapshot for Companion UI."""
    import offline_brain
    import reminder_tts
    import ram_optimizer

    vcfg = reminder_tts.load_voice_config()
    off = offline_brain.get_offline_status()
    ram = ram_optimizer.get_ram_status()
    probe = probe_override if probe_override is not None else _probe_pc_services(str(vcfg.get("local_ota_url") or ""))

    r_in = robot_info or {}
    robot_ip = str(r_in.get("ip") or "").strip()
    robot_online = bool(r_in.get("online", False))

    local_clients = probe.get("local_clients") or []
    robot_on_local = bool(
        probe.get("local_server_online")
        and (
            (robot_ip and any(str(c.get("ip") or "") == robot_ip for c in local_clients))
            or (not robot_ip and len(local_clients) > 0)
        )
    )

    chosen_voice = str(vcfg.get("voice") or "vi-VN-HoaiMyNeural")
    voice_label = next(
        (str(v["label"]) for v in (vcfg.get("voices") or []) if v.get("id") == chosen_voice),
        chosen_voice,
    )
    if chosen_voice.startswith("vieneu:"):
        effective_engine = "vieneu_pc" if probe.get("pc_brain_online") else "piper_fallback"
    elif chosen_voice.startswith("piper:"):
        effective_engine = "piper_onnx"
    elif chosen_voice.startswith("android:"):
        effective_engine = "android_tts"
    else:
        effective_engine = "edge_tts" if off.get("internet_online") else "piper_fallback"

    return {
        "ok": True,
        "ts": int(time.time()),
        "robot": {
            "online": robot_online,
            "ip": robot_ip,
            "name": str(r_in.get("name") or (f"Robot ({robot_ip.split('.')[-1]})" if robot_ip else "")),
            "type": str(r_in.get("type") or ""),
            "state_label": str(r_in.get("state_label") or ""),
            "battery_level": r_in.get("battery_level"),
            "battery_charging": bool(r_in.get("battery_charging", False)),
            "rssi": r_in.get("rssi"),
            "playing": bool(r_in.get("playing", False)),
            "now_playing": str(r_in.get("now_playing") or ""),
            "song_position_ms": int(r_in.get("song_position_ms") or 0),
            "song_duration_ms": int(r_in.get("song_duration_ms") or 0),
            "count": int(r_in.get("count", 0)),
        },
        "voice": {
            "voice": chosen_voice,
            "label": voice_label,
            "rate": str(vcfg.get("rate") or "+0%"),
            "effective_engine": effective_engine,
            "local_voice_server": bool(vcfg.get("local_voice_server", False)),
            "local_ota_url": str(probe.get("local_ota_url") or vcfg.get("local_ota_url") or ""),
            "local_server_online": bool(probe.get("local_server_online", False)),
            "local_active_voice": str(probe.get("local_active_voice") or ""),
            "local_client_count": len(local_clients),
            "robot_on_local_server": robot_on_local,
            "direct_channel": "local_pc" if robot_on_local else "xiaozhi_cloud",
        },
        "ecosystem": {
            "internet_online": bool(off.get("internet_online", False)),
            "effective_mode": str(off.get("effective_mode") or "online"),
            "mode": str(off.get("mode") or "auto"),
            "pc_brain_online": bool(probe.get("pc_brain_online", False)),
            "pc_brain_url": str(probe.get("pc_brain_url") or ""),
            "ollama_ready": bool(off.get("local_llm_ready", False)),
            "piper_ready": bool(off.get("piper_neural_ready", False)),
        },
        "ram": {
            "available_mb": ram.get("available_mb", 0),
            "total_mb": ram.get("total_mb", 0),
            "used_pct": ram.get("used_pct", 0),
            "server_rss_mb": ram.get("server_rss_mb", 0),
        },
    }
