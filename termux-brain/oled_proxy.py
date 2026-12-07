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


def discover_pc_agent(timeout: float = 0.9) -> tuple[str, int] | None:
    """Broadcast XIAOZHI_PC_DISCOVER to all local subnet broadcasts on UDP :8766."""
    global _CACHED_AGENT
    now = time.monotonic()
    if _CACHED_AGENT and (now - _CACHED_AGENT[2]) < _CACHE_TTL_S:
        return _CACHED_AGENT[0], _CACHED_AGENT[1]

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
    return None


def _post_pc_agent(payload: dict) -> tuple[int, dict]:
    found = discover_pc_agent()
    if not found:
        return 503, {
            "ok": False,
            "error": "Không tìm thấy PC Agent trên mạng LAN. Hãy mở máy tính có chạy xiaozhi-pc-agent.",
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
        with urllib.request.urlopen(req, timeout=5) as r:
            body = json.loads(r.read().decode("utf-8", errors="ignore") or "{}")
            return r.status, body
    except Exception as e:
        return 502, {"ok": False, "error": f"Không kết nối được PC Agent ({ip}:{port}): {e}"}


def start_oled_video_from_app(body: dict) -> tuple[int, dict]:
    """Forward dynamic YouTube/video OLED stream request from Companion App."""
    query = str(body.get("query") or body.get("target") or "").strip()
    mode = str(body.get("mode") or "sync").strip().lower()
    if not query:
        return 400, {"ok": False, "error": "Chưa nhập tên video hoặc link YouTube."}
    if mode not in ("sync", "video", "audio"):
        mode = "sync"
    return _post_pc_agent({"action": "oled_video", "target": query, "value": mode})


def stop_oled_video_from_app() -> tuple[int, dict]:
    """Stop active OLED video stream from Companion App."""
    return _post_pc_agent({"action": "oled_video_stop"})
