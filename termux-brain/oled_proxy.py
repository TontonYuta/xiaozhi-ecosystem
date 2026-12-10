"""Lightweight LAN proxy from Xiaozhi Companion App (Termux) to PC Agent OLED video streamer.

Discovers running xiaozhi-pc-agent instances via UDP broadcast (:8766) and forwards
`oled_video` / `oled_video_stop` commands without hardcoding songs or volume.
"""

from __future__ import annotations

import json
import os
import socket
import time
import urllib.request

DISCOVERY_PORT = 8766
_CACHED_AGENT: tuple[str, int, float] | None = None
_CACHE_TTL_S = 30.0
_LAST_MISS_TS: float = 0.0
_MISS_TTL_S = 60.0


def _load_token() -> str:
    tok = os.environ.get("PC_AGENT_TOKEN", "").strip()
    if tok:
        return tok
    env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    if os.path.exists(env_path):
        try:
            with open(env_path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    k, v = line.split("=", 1)
                    if k.strip() == "PC_AGENT_TOKEN":
                        return v.strip().strip("'\"")
        except Exception:
            pass
    return ""


def _broadcast_targets() -> list[str]:
    targets: list[str] = ["255.255.255.255"]
    # Works on Android 12+ Termux where `ip addr` is blocked by SELinux
    for probe_ip in ("192.168.103.169", "192.168.137.1", "192.168.1.1", "192.168.43.1", "8.8.8.8"):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect((probe_ip, 80))
            local_ip = s.getsockname()[0]
            s.close()
            if local_ip and not local_ip.startswith(("127.", "100.")):
                parts = local_ip.split(".")
                if len(parts) == 4:
                    bcast = f"{parts[0]}.{parts[1]}.{parts[2]}.255"
                    if bcast not in targets:
                        targets.insert(0, bcast)
        except Exception:
            pass
    try:
        import re
        import subprocess
        out = subprocess.check_output(["ip", "-4", "addr", "show"], text=True, timeout=2)
        for m in re.finditer(r"\bbrd\s+(\d+\.\d+\.\d+\.\d+)", out):
            b = m.group(1)
            if b not in targets and not b.startswith("127."):
                targets.insert(0, b)
    except Exception:
        pass
    return targets


def _load_env_var(name: str) -> str:
    val = os.environ.get(name, "").strip()
    if val:
        return val
    env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    if os.path.exists(env_path):
        try:
            with open(env_path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    k, v = line.split("=", 1)
                    if k.strip() == name:
                        return v.strip().strip("'\"")
        except Exception:
            pass
    return ""


def discover_pc_agent(timeout: float = 0.35) -> tuple[str, int] | None:
    """Broadcast XIAOZHI_PC_DISCOVER to all local subnet broadcasts on UDP :8766."""
    global _CACHED_AGENT, _LAST_MISS_TS
    now = time.monotonic()
    if _CACHED_AGENT and (now - _CACHED_AGENT[2]) < _CACHE_TTL_S:
        return _CACHED_AGENT[0], _CACHED_AGENT[1]
    if _LAST_MISS_TS and (now - _LAST_MISS_TS) < _MISS_TTL_S:
        return None

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.settimeout(timeout)
    try:
        for dst in _broadcast_targets():
            try:
                sock.sendto(b"XIAOZHI_PC_DISCOVER", (dst, DISCOVERY_PORT))
            except OSError:
                pass
        data, addr = sock.recvfrom(256)
        text = data.decode("utf-8", errors="ignore").strip()
        if text.startswith("XIAOZHI_PC_AGENT:"):
            parts = text.split(":")
            port = int(parts[1]) if len(parts) > 1 else 8765
            _CACHED_AGENT = (addr[0], port, now)
            _LAST_MISS_TS = 0.0
            return addr[0], port
    except Exception:
        pass
    finally:
        sock.close()

    fallback = _load_env_var("PC_AGENT_URL").rstrip("/")
    if fallback:
        from urllib.parse import urlparse
        u = urlparse(fallback)
        if u.hostname:
            return u.hostname, u.port or 8765
    _LAST_MISS_TS = time.monotonic()
    return None


_PC_REGISTRY: dict[str, dict] = {}
_ACTIVE_PC_ID: str = ""
_PC_ONLINE_TTL_S = 55.0
_PC_PRUNE_TTL_S = 600.0


def verify_pc_token(token: str) -> bool:
    expected = _load_token()
    if not expected:
        return True
    return bool(token) and token.strip() == expected


def register_pc(info: dict, client_ip: str = "") -> dict:
    """Register or refresh a PC Agent heartbeat in the Multi-PC Registry."""
    global _ACTIVE_PC_ID
    now = time.time()
    ip = str(info.get("ip") or client_ip or "").strip()
    if not ip or ip in ("127.0.0.1", "0.0.0.0", "::1"):
        ip = str(client_ip or "").strip()
    try:
        port = int(info.get("port") or 8765)
    except Exception:
        port = 8765
    name = str(info.get("name") or info.get("hostname") or ip or "PC").strip()[:64]
    os_name = str(info.get("os") or "PC").strip()[:32]
    pc_id = str(info.get("id") or f"{name.lower()}@{ip}:{port}").strip()
    entry = {
        "id": pc_id,
        "name": name,
        "os": os_name,
        "ip": ip,
        "port": port,
        "last_seen": now,
    }
    _PC_REGISTRY[pc_id] = entry
    # Auto-select if no active PC or previous active PC is offline
    cur = _PC_REGISTRY.get(_ACTIVE_PC_ID)
    if not cur or (now - float(cur.get("last_seen", 0))) > _PC_ONLINE_TTL_S:
        _ACTIVE_PC_ID = pc_id
    return {**entry, "online": True, "active": _ACTIVE_PC_ID == pc_id}


def select_pc(pc_id: str) -> tuple[bool, str]:
    """Select active PC by id, name, or OS."""
    global _ACTIVE_PC_ID
    q = str(pc_id or "").strip().lower()
    if not q:
        return False, "Thiếu ID hoặc tên máy tính."
    for pid, entry in _PC_REGISTRY.items():
        if pid.lower() == q or q in entry["name"].lower() or q in entry["os"].lower():
            _ACTIVE_PC_ID = pid
            return True, f"Đã chọn máy tính {entry['name']} ({entry['os']})."
    return False, f"Không tìm thấy máy tính '{pc_id}' trong danh sách."


def list_pcs() -> list[dict]:
    """List all registered PCs with online/active status."""
    now = time.time()
    stale = [pid for pid, e in _PC_REGISTRY.items() if (now - float(e.get("last_seen", 0))) > _PC_PRUNE_TTL_S]
    for pid in stale:
        _PC_REGISTRY.pop(pid, None)
    out: list[dict] = []
    for pid, e in _PC_REGISTRY.items():
        online = (now - float(e.get("last_seen", 0))) <= _PC_ONLINE_TTL_S
        out.append({
            "id": pid,
            "name": e["name"],
            "os": e["os"],
            "ip": e["ip"],
            "port": e["port"],
            "online": online,
            "active": pid == _ACTIVE_PC_ID,
        })
    out.sort(key=lambda x: (not x["online"], not x["active"], x["name"].lower()))
    return out


def resolve_pc(device_hint: str = "") -> tuple[str, int] | None:
    """Resolve target (ip, port) from Multi-PC Registry first, then fallback to discover_pc_agent()."""
    now = time.time()
    online_entries = [
        (pid, e) for pid, e in _PC_REGISTRY.items()
        if (now - float(e.get("last_seen", 0))) <= _PC_ONLINE_TTL_S and e.get("ip")
    ]
    hint = str(device_hint or "").strip().lower()
    if hint and online_entries:
        for pid, e in online_entries:
            if hint == pid.lower() or hint in e["name"].lower() or hint in e["os"].lower():
                return e["ip"], int(e["port"])
    if online_entries:
        if _ACTIVE_PC_ID in _PC_REGISTRY:
            cur = _PC_REGISTRY[_ACTIVE_PC_ID]
            if (now - float(cur.get("last_seen", 0))) <= _PC_ONLINE_TTL_S and cur.get("ip"):
                return cur["ip"], int(cur["port"])
        online_entries.sort(key=lambda item: float(item[1].get("last_seen", 0)), reverse=True)
        e0 = online_entries[0][1]
        return e0["ip"], int(e0["port"])
    return discover_pc_agent()


def _post_pc_agent(payload: dict, timeout: float = 5.0, device: str = "") -> tuple[int, dict]:
    global _CACHED_AGENT
    found = resolve_pc(device)
    if not found:
        return 503, {
            "ok": False,
            "error": "Không tìm thấy máy tính nào đang online. Hãy chạy lệnh kết nối nhanh trên máy tính cần điều khiển.",
        }
    ip, port = found
    headers = {"Content-Type": "application/json"}
    token = _load_token()
    if token:
        headers["Authorization"] = f"Bearer {token}"

    req = urllib.request.Request(
        f"http://{ip}:{port}/api/pc_control",
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = json.loads(r.read().decode("utf-8", errors="ignore") or "{}")
            return r.status, body
    except Exception as e:
        _CACHED_AGENT = None
        return 502, {"ok": False, "error": f"Không kết nối được PC Agent ({ip}:{port}): {e}"}


def _parse_bool(val: object, default: bool = False) -> bool:
    if isinstance(val, bool):
        return val
    if val is None:
        return default
    s = str(val).strip().lower()
    if s in ("1", "true", "yes", "on"):
        return True
    if s in ("0", "false", "no", "off"):
        return False
    return default


def _parse_contrast(val: object, default: float = 1.35) -> float:
    try:
        c = float(val) if val is not None and val != "" else default
    except (TypeError, ValueError):
        c = default
    return max(0.5, min(3.0, c))


def _pc_enabled() -> bool:
    try:
        import mcp_config
        return mcp_config.is_pc_enabled()
    except Exception:
        return False


def start_oled_video_from_app(
    body: dict,
    robot_ip: str | None = None,
    target_type: str = "oled",
    screen_width: int = 0,
    screen_height: int = 0,
) -> tuple[int, dict]:
    """Forward dynamic YouTube/video OLED/LCD stream request from Companion App.

    When PC Agent integration is disabled in Settings (default), streams directly
    from Mi 10S `oled_local_worker` with zero LAN discovery delay.
    """
    import oled_local_worker

    body = body or {}
    query = str(body.get("query") or body.get("target") or body.get("url") or "").strip()
    title = str(body.get("title") or "").strip()
    mode = str(body.get("mode") or "sync").strip().lower()
    preset = str(body.get("preset") or "detail").strip().lower()
    if not query:
        return 400, {"ok": False, "error": "Chưa nhập tên video hoặc link YouTube."}
    if mode not in ("sync", "video", "audio"):
        mode = "sync"
    if preset not in ("detail", "anime"):
        preset = "detail"
    invert = _parse_bool(body.get("invert"), default=False)
    contrast = _parse_contrast(body.get("contrast"), default=1.35)
    effective_robot_ip = (robot_ip or str(body.get("robot_ip") or "")).strip()

    effective_target_type = str(body.get("target_type") or target_type or "oled").strip().lower()
    if effective_target_type not in ("oled", "lcd"):
        effective_target_type = "oled"

    try:
        eff_w = int(body.get("screen_width") or screen_width or 0)
        eff_h = int(body.get("screen_height") or screen_height or 0)
    except (TypeError, ValueError):
        eff_w, eff_h = 0, 0

    audio_out = "phone" if str(body.get("audio_out") or "robot").strip().lower() == "phone" else "robot"

    if not _pc_enabled() or effective_target_type == "lcd":
        return oled_local_worker.start_local_stream(
            query=query,
            robot_ip=effective_robot_ip,
            mode=mode,
            invert=invert,
            contrast=contrast,
            preset=preset,
            title=title,
            target_type=effective_target_type,
            screen_width=eff_w,
            screen_height=eff_h,
            audio_out=audio_out,
        )

    payload = {
        "action": "oled_video",
        "target": query,
        "value": mode,
        "mode": mode,
        "invert": invert,
        "contrast": contrast,
    }
    st, resp = _post_pc_agent(payload)
    if 200 <= st < 300 and resp.get("ok", True):
        # Stop any lingering local worker when PC Agent takes over
        if oled_local_worker.get_local_stream_status().get("active"):
            oled_local_worker.stop_local_stream()
        out = dict(resp)
        out.setdefault("source", "pc")
        return st, out

    if st in (502, 503) and effective_robot_ip:
        return oled_local_worker.start_local_stream(
            query=query,
            robot_ip=effective_robot_ip,
            mode=mode,
            invert=invert,
            contrast=contrast,
            preset=preset,
            title=title,
        )

    return st, resp


def stop_oled_video_from_app() -> tuple[int, dict]:
    """Stop active OLED video stream on local Termux worker (and PC Agent if enabled)."""
    import oled_local_worker

    local_res = oled_local_worker.stop_local_stream()
    local_stopped = bool(local_res.get("stopped"))

    pc_stopped = False
    pc_msg = ""
    if _pc_enabled() and discover_pc_agent():
        st, pc_resp = _post_pc_agent({"action": "oled_video_stop"}, timeout=3.0)
        if 200 <= st < 300:
            pc_stopped = True
            pc_msg = str(pc_resp.get("message") or "")

    if local_stopped or pc_stopped:
        msg = pc_msg or local_res.get("message") or "Đã dừng chiếu video OLED."
        return 200, {
            "ok": True,
            "stopped_local": local_stopped,
            "stopped_pc": pc_stopped,
            "message": msg,
        }
    return 200, {
        "ok": True,
        "stopped_local": False,
        "stopped_pc": False,
        "message": "Hiện không có video OLED nào đang chiếu.",
    }


def get_oled_video_status() -> dict:
    """Return active OLED video status from local Termux worker (or PC Agent if enabled)."""
    import oled_local_worker

    local_st = oled_local_worker.get_local_stream_status()
    if local_st.get("active"):
        return {
            "active": True,
            "title": str(local_st.get("title") or ""),
            "mode": str(local_st.get("mode") or ""),
            "preset": str(local_st.get("preset") or "detail"),
            "fps": int(local_st.get("fps") or 18),
            "elapsed_s": int(local_st.get("elapsed_s") or 0),
            "engine": "local",
            "source": "termux",
        }

    if _pc_enabled() and discover_pc_agent():
        global _LAST_MISS_TS
        st, resp = _post_pc_agent({"action": "oled_video_status"}, timeout=0.6)
        if 200 <= st < 300 and isinstance(resp, dict):
            data = resp.get("data") if isinstance(resp.get("data"), dict) else resp
            if data.get("active"):
                return {
                    "active": True,
                    "title": str(data.get("title") or data.get("query") or ""),
                    "mode": str(data.get("mode") or ""),
                    "engine": "pc",
                    "source": "pc",
                }
        else:
            _LAST_MISS_TS = time.monotonic()

    return {"active": False, "title": "", "mode": "", "elapsed_s": 0, "engine": "idle", "source": "idle"}


def get_pc_status() -> dict:
    """Check online PCs from Multi-PC Registry or fallback to UDP discovery + GET /health."""
    global _CACHED_AGENT, _LAST_MISS_TS
    if not _pc_enabled():
        return {"online": False, "disabled": True, "name": "", "os": "", "ip": "", "port": 0, "pcs": []}
    pcs = list_pcs()
    online_pcs = [p for p in pcs if p["online"]]
    if online_pcs:
        active = next((p for p in online_pcs if p["active"]), online_pcs[0])
        return {
            "online": True,
            "active_id": active["id"],
            "name": active["name"],
            "os": active["os"],
            "ip": active["ip"],
            "port": int(active["port"]),
            "pcs": pcs,
        }
    found = discover_pc_agent()
    if not found:
        return {"online": False, "name": "", "os": "", "ip": "", "port": 0, "pcs": pcs}
    ip, port = found
    try:
        req = urllib.request.Request(f"http://{ip}:{port}/health", method="GET")
        with urllib.request.urlopen(req, timeout=0.6) as r:
            if 200 <= r.status < 300:
                info = json.loads(r.read().decode("utf-8", errors="ignore") or "{}")
                name = str(info.get("name") or "")
                os_name = str(info.get("os") or "")
                return {
                    "online": True,
                    "name": name,
                    "os": os_name,
                    "ip": ip,
                    "port": int(port),
                    "pcs": pcs or [{"id": f"{name.lower()}@{ip}:{port}", "name": name or ip, "os": os_name or "PC", "ip": ip, "port": int(port), "online": True, "active": True}],
                }
    except Exception:
        _CACHED_AGENT = None
        _LAST_MISS_TS = time.monotonic()
    return {"online": False, "name": "", "os": "", "ip": "", "port": 0, "pcs": pcs}


_SAFE_PC_QUICK_ACTIONS = {
    "media",
    "volume",
    "brightness",
    "power",
    "status",
    "open",
    "close_app",
    "focus_mode",
    "read_clipboard",
    "clipboard",
    "notify",
    "play_youtube",
    "web_search",
}


def proxy_pc_quick(body: dict) -> tuple[int, dict]:
    """Forward safe PC quick actions to PC Agent (blocks destructive shutdown)."""
    body = body or {}
    action = str(body.get("action") or "").strip().lower()
    target = str(body.get("target") or "").strip()
    value = str(body.get("value") or "").strip()

    if action not in _SAFE_PC_QUICK_ACTIONS:
        return 400, {
            "ok": False,
            "error": f"Hành động PC nhanh không được phép: '{action}'.",
        }

    device = str(body.get("device") or body.get("pc_id") or "").strip()
    if action == "power":
        power_cmd = (target or value).lower()
        if power_cmd not in ("lock", "sleep", "suspend"):
            return 403, {
                "ok": False,
                "error": "Chỉ cho phép khóa màn hình ('lock') hoặc ngủ ('sleep') qua phím nhanh PC.",
            }
        norm_cmd = "sleep" if power_cmd in ("sleep", "suspend") else "lock"
        p = {"action": "power", "target": norm_cmd, "value": norm_cmd}
        return _post_pc_agent(p, device=device) if device else _post_pc_agent(p)

    payload: dict[str, object] = {"action": action}
    if target:
        payload["target"] = target
    if value:
        payload["value"] = value
    return _post_pc_agent(payload, device=device) if device else _post_pc_agent(payload)
