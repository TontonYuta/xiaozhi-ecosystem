"""LG webOS Smart TV SSAP WebSocket Driver.

Reference: chros73/bscpylgtv (380 stars), supersaiyanmode/PyWebOSTV (317 stars),
and webosbrew/webos-homebrew-channel (1.9k stars).
Supports:
- Exact volume 0-100% (`ssap://audio/setVolume`), volumeUp/Down, setMute
- On-screen toast notifications (`ssap://system.notifications/createToast`)
- Launching webOS apps (YouTube / YouTube AdFree, Netflix, Spotify, Homebrew, FPT Play)
- Media play/pause, channel up/down, power off
"""

from __future__ import annotations

import asyncio
import json
import ssl
from typing import Any

LG_APP_IDS: dict[str, str] = {
    "youtube": "youtube.leanback.v4",
    "youtube_adfree": "youtube.leanback.v4",
    "netflix": "netflix",
    "spotify": "spotify-beehive",
    "homebrew": "org.webosbrew.hbchannel",
    "webosbrew": "org.webosbrew.hbchannel",
    "fptplay": "com.fptplay.app",
    "vtvgo": "com.vtv.vtvgo",
    "chrome": "com.webos.app.browser",
}

_REGISTER_MANIFEST: dict[str, Any] = {
    "manifestVersion": 1,
    "appVersion": "1.1",
    "permissions": [
        "LAUNCH", "LAUNCH_WEBAPP", "CONTROL_AUDIO", "CONTROL_DISPLAY",
        "CONTROL_INPUT_MEDIA_PLAYBACK", "CONTROL_INPUT_TV", "CONTROL_POWER",
        "READ_INSTALLED_APPS", "WRITE_NOTIFICATION_TOAST",
    ],
}


async def _ssap_request_async(
    tv_ip: str, uri: str, payload: dict[str, Any] | None = None, client_key: str = ""
) -> tuple[bool, str, str]:
    import websockets

    urls = [(f"ws://{tv_ip}:3000", False), (f"wss://{tv_ip}:3001", True)]
    last_err = ""
    for url, use_ssl in urls:
        ssl_ctx = None
        if use_ssl:
            ssl_ctx = ssl.create_default_context()
            ssl_ctx.check_hostname = False
            ssl_ctx.verify_mode = ssl.CERT_NONE
        try:
            async with websockets.connect(url, ssl=ssl_ctx, open_timeout=3.5, close_timeout=2.0) as ws:
                reg_payload: dict[str, Any] = {
                    "forcePairing": False,
                    "pairingType": "PROMPT",
                    "manifest": _REGISTER_MANIFEST,
                }
                if client_key:
                    reg_payload["client-key"] = client_key
                await ws.send(json.dumps({"id": "reg_1", "type": "register", "payload": reg_payload}))

                new_key = client_key
                for _ in range(3):
                    raw = await asyncio.wait_for(ws.recv(), timeout=4.0)
                    msg = json.loads(raw)
                    if msg.get("type") == "registered":
                        ck = (msg.get("payload") or {}).get("client-key")
                        if ck:
                            new_key = str(ck)
                        break
                    if msg.get("type") == "error":
                        return False, str(msg.get("error") or "LG TV từ chối kết nối"), new_key

                req: dict[str, Any] = {"id": "cmd_1", "type": "request", "uri": uri}
                if payload:
                    req["payload"] = payload
                await ws.send(json.dumps(req))
                resp_raw = await asyncio.wait_for(ws.recv(), timeout=3.0)
                resp = json.loads(resp_raw)
                ok = resp.get("type") != "error" and (resp.get("payload") or {}).get("returnValue", True) is not False
                return ok, ("OK" if ok else str(resp.get("error") or resp)), new_key
        except Exception as exc:
            last_err = str(exc)
    return False, last_err or "Không kết nối được LG webOS WebSocket", client_key


def send_command(
    tv_ip: str, action: str, *, value: Any = None, client_key: str = ""
) -> tuple[bool, str, str]:
    """Execute a high-level action on LG webOS TV. Returns (ok, msg, new_client_key)."""
    act = action.lower().strip()
    uri = ""
    payload: dict[str, Any] = {}

    if act == "set_volume":
        vol = max(0, min(100, int(float(value if value is not None else 25))))
        uri, payload = "ssap://audio/setVolume", {"volume": vol}
    elif act == "vol_up":
        uri = "ssap://audio/volumeUp"
    elif act == "vol_down":
        uri = "ssap://audio/volumeDown"
    elif act == "mute":
        uri, payload = "ssap://audio/setMute", {"mute": True if value is None else bool(value)}
    elif act == "power":
        uri = "ssap://system/turnOff"
    elif act == "ch_up":
        uri = "ssap://tv/channelUp"
    elif act == "ch_down":
        uri = "ssap://tv/channelDown"
    elif act == "play_pause":
        uri = "ssap://media.controls/pause" if value == "pause" else "ssap://media.controls/play"
    elif act == "notify":
        uri, payload = "ssap://system.notifications/createToast", {"message": str(value or "Xiaozhi Robot")[:160]}
    elif act == "open_app":
        app_id = LG_APP_IDS.get(str(value or "").lower().strip(), str(value or ""))
        uri, payload = "ssap://system.launcher/launch", {"id": app_id}
    else:
        return False, f"Hành động LG webOS '{action}' chưa hỗ trợ", client_key

    try:
        return asyncio.run(_ssap_request_async(tv_ip, uri, payload=payload, client_key=client_key))
    except Exception as exc:
        return False, str(exc), client_key
