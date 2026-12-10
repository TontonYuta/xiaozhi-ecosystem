"""Samsung Tizen Smart TV WebSocket & REST Driver.

Reference: xchwarze/samsung-tv-ws-api (463 stars) & reisxd/TizenTube (2.7k stars).
Supports:
- Wake-on-LAN (`send_wol`) to turn on Samsung TV over LAN/Wi-Fi
- Remote keys via WebSocket (`wss://<ip>:8002` / `ws://<ip>:8001`) with persistent token
- Launching Tizen apps (YouTube, TizenTube/TizenBrew, Netflix, Spotify, FPT Play, VTVgo)
"""

from __future__ import annotations

import asyncio
import base64
import json
import socket
import ssl
import urllib.request
from typing import Any

SAMSUNG_APP_IDS: dict[str, str] = {
    "youtube": "111299001912",
    "tizentube": "xvC402s994.TizenBrew",
    "tizenbrew": "xvC402s994.TizenBrew",
    "netflix": "11101200001",
    "spotify": "3201606009684",
    "fptplay": "3201908018944",
    "vtvgo": "3202006021094",
    "vieon": "3202007021244",
    "chrome": "org.tizen.browser",
}

SAMSUNG_KEY_MAP: dict[str, str] = {
    "power": "KEY_POWER",
    "vol_up": "KEY_VOLUP",
    "vol_down": "KEY_VOLDOWN",
    "mute": "KEY_MUTE",
    "ch_up": "KEY_CHUP",
    "ch_down": "KEY_CHDOWN",
    "home": "KEY_HOME",
    "back": "KEY_RETURN",
    "ok": "KEY_ENTER",
    "up": "KEY_UP",
    "down": "KEY_DOWN",
    "left": "KEY_LEFT",
    "right": "KEY_RIGHT",
    "menu": "KEY_MENU",
    "source": "KEY_SOURCE",
    "play_pause": "KEY_PLAY_PAUSE",
    "next": "KEY_FF",
    "previous": "KEY_REWIND",
}


def send_wol(mac_address: str, broadcast_ip: str = "255.255.255.255") -> tuple[bool, str]:
    """Send a Wake-on-LAN magic packet (UDP :9) to wake up a Smart TV."""
    clean = mac_address.replace(":", "").replace("-", "").replace(".", "").strip()
    if len(clean) != 12:
        return False, f"Địa chỉ MAC không hợp lệ: {mac_address}"
    try:
        mac_bytes = bytes.fromhex(clean)
        packet = b"\xff" * 6 + mac_bytes * 16
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.sendto(packet, (broadcast_ip, 9))
        finally:
            sock.close()
        return True, "OK"
    except Exception as exc:
        return False, str(exc)


def launch_app_rest(tv_ip: str, app_key: str, timeout: float = 4.0) -> tuple[bool, str]:
    """Launch an installed Tizen app (including TizenTube/YouTube) via Samsung REST API (:8001)."""
    app_id = SAMSUNG_APP_IDS.get(app_key.lower().strip(), app_key)
    url = f"http://{tv_ip}:8001/api/v2/applications/{app_id}"
    req = urllib.request.Request(url, data=b"", method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return (200 <= resp.status < 300), f"HTTP {resp.status}"
    except Exception as exc:
        return False, str(exc)


async def _ws_send_key_async(tv_ip: str, key: str, token: str = "", repeat: int = 1) -> tuple[bool, str, str]:
    import websockets

    b64_name = base64.b64encode(b"XiaozhiRobot").decode("ascii")
    urls = []
    if token:
        urls.append((f"wss://{tv_ip}:8002/api/v2/channels/samsung.remote.control?name={b64_name}&token={token}", True))
    else:
        urls.append((f"wss://{tv_ip}:8002/api/v2/channels/samsung.remote.control?name={b64_name}", True))
    urls.append((f"ws://{tv_ip}:8001/api/v2/channels/samsung.remote.control?name={b64_name}", False))

    last_err = ""
    for url, use_ssl in urls:
        ssl_ctx = None
        if use_ssl:
            ssl_ctx = ssl.create_default_context()
            ssl_ctx.check_hostname = False
            ssl_ctx.verify_mode = ssl.CERT_NONE
        try:
            async with websockets.connect(url, ssl=ssl_ctx, open_timeout=3.5, close_timeout=2.0) as ws:
                new_token = token
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=2.5)
                    evt = json.loads(raw)
                    t = (evt.get("data") or {}).get("token")
                    if t:
                        new_token = str(t)
                except Exception:
                    pass
                payload = json.dumps({
                    "method": "ms.remote.control",
                    "params": {
                        "Cmd": "Click",
                        "DataOfCmd": key,
                        "Option": "false",
                        "TypeOfRemote": "SendRemoteKey",
                    },
                })
                for i in range(max(1, min(10, repeat))):
                    await ws.send(payload)
                    if i + 1 < repeat:
                        await asyncio.sleep(0.18)
                return True, "OK", new_token
        except Exception as exc:
            last_err = str(exc)
    return False, last_err or "Không kết nối được Samsung TV WebSocket", token


def send_key(tv_ip: str, action: str, token: str = "", repeat: int = 1) -> tuple[bool, str, str]:
    """Send a remote key to Samsung Tizen TV over WebSocket. Returns (ok, msg, new_token)."""
    key = SAMSUNG_KEY_MAP.get(action.lower().strip())
    if not key:
        return False, f"Phím Samsung '{action}' không hỗ trợ", token
    try:
        return asyncio.run(_ws_send_key_async(tv_ip, key, token=token, repeat=repeat))
    except Exception as exc:
        return False, str(exc), token
