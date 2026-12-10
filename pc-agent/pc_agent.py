#!/usr/bin/env python3
"""Cross-Platform Multi-PC Control Agent for Xiaozhi Robot (Linux / Windows / macOS).

Listens on HTTP 0.0.0.0:8765 (Bearer token protected) and UDP 0.0.0.0:8766 (auto-discovery).
OS-specific actions are cleanly separated under `backends/{linux,windows,macos}.py`.
"""

from __future__ import annotations

import hmac
import json
import os
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from backends import BaseBackend, get_backend
from media.stream_manager import get_oled_stream_status, start_oled_stream, stop_oled_stream

HOST = os.environ.get("PC_AGENT_HOST", "0.0.0.0")
PORT = int(os.environ.get("PC_AGENT_PORT", "8765"))
DISCOVERY_PORT = int(os.environ.get("PC_AGENT_DISCOVERY_PORT", "8766"))
PC_NAME = os.environ.get("PC_AGENT_NAME", socket.gethostname()).strip() or "xiaozhi-pc"
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
HOME_DIR = os.path.expanduser("~")

BACKEND: BaseBackend = get_backend(PC_NAME, HOME_DIR)


def _ts() -> str:
    return time.strftime("%H:%M:%S")


def _load_token() -> str:
    tok = os.environ.get("PC_AGENT_TOKEN", "").strip()
    if tok:
        return tok
    env_path = os.path.join(BASE_DIR, ".env")
    if os.path.isfile(env_path):
        with open(env_path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                if k.strip() == "PC_AGENT_TOKEN":
                    return v.strip().strip("'\"")
    return ""


def _parse_bool(raw: object, default: bool = False) -> bool:
    if raw is None:
        return default
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        return raw.strip().lower() in ("1", "true", "yes", "on")
    return bool(raw)


def _parse_float(raw: object, default: float = 1.35) -> float:
    if raw is None or raw == "":
        return default
    try:
        return float(raw)
    except (TypeError, ValueError):
        return default


def dispatch_command(payload: dict, backend: BaseBackend | None = None) -> tuple[int, dict]:
    b = backend or BACKEND
    act = str(payload.get("action", "")).strip().lower()
    target = str(payload.get("target", "")).strip()
    value = str(payload.get("value", "")).strip()

    if act == "oled_video_status":
        return 200, {"ok": True, **get_oled_stream_status()}

    oled_query = target or str(payload.get("query", "")).strip() or value
    oled_mode = str(payload.get("mode") or (value if target else "") or "sync").strip() or "sync"
    oled_invert = _parse_bool(payload.get("invert"), default=False)
    oled_contrast = _parse_float(payload.get("contrast"), default=1.35)

    routes = {
        "status": lambda: b.status(),
        "open": lambda: b.open_target(target or value),
        "play_youtube": lambda: b.play_youtube(target or value),
        "open_file": lambda: b.open_file(target or value),
        "web_search": lambda: b.web_search(target or value),
        "clipboard": lambda: b.clipboard_write(value or target),
        "read_clipboard": lambda: b.clipboard_read(),
        "brightness": lambda: b.brightness(value or target),
        "close_app": lambda: b.close_app(target or value),
        "focus_mode": lambda: b.focus_mode(value or target),
        "notify": lambda: b.notify(value or target),
        "volume": lambda: b.volume(value or target),
        "media": lambda: b.media(value or target),
        "power": lambda: b.power(target or value, value),
        "find_file": lambda: b.find_file(target or value),
        "oled_video": lambda: start_oled_stream(
            oled_query,
            mode=oled_mode,
            invert=oled_invert,
            contrast=oled_contrast,
        ),
        "oled_video_stop": lambda: stop_oled_stream(),
    }
    fn = routes.get(act)
    if fn is None:
        valid = list(routes.keys()) + ["oled_video_status"]
        return 400, {
            "ok": False,
            "message": "Hành động hợp lệ: " + ", ".join(valid) + ".",
        }
    return 200, {"ok": True, "message": fn()}


def _udp_discovery_loop() -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind(("0.0.0.0", DISCOVERY_PORT))
    except OSError as exc:
        print(f"[{_ts()}] [PC UDP] Bind {DISCOVERY_PORT} failed: {exc}", flush=True)
        return
    print(f"[{_ts()}] [PC UDP] Discovery listening on 0.0.0.0:{DISCOVERY_PORT} ({PC_NAME} / {BACKEND.os_name})", flush=True)
    reply = f"XIAOZHI_PC_AGENT:{PORT}:{PC_NAME}".encode("utf-8")
    while True:
        try:
            data, addr = sock.recvfrom(256)
            if data.strip().startswith(b"XIAOZHI_PC_DISCOVER"):
                sock.sendto(reply, addr)
                print(f"[{_ts()}] [PC UDP] Replied to {addr[0]}:{addr[1]}", flush=True)
        except Exception:
            time.sleep(0.2)


class PcAgentHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        print(f"[{_ts()}] [PC] {self.client_address[0]} {fmt % args}", flush=True)

    def _send_json(self, obj: dict, status: int = 200) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self) -> bool:
        expected = _load_token()
        if not expected:
            return False
        hdr = self.headers.get("Authorization", "")
        if not hdr.startswith("Bearer "):
            return False
        return hmac.compare_digest(hdr[7:].strip(), expected)

    def do_GET(self):
        if self.path == "/health":
            self._send_json({"ok": True, "service": "xiaozhi-pc-agent", "os": BACKEND.os_name, "name": PC_NAME})
            return
        self._send_json({"ok": False, "error": "not found"}, 404)

    def do_POST(self):
        if self.path != "/api/pc_control":
            self._send_json({"ok": False, "error": "not found"}, 404)
            return
        if not self._authorized():
            self._send_json({"ok": False, "message": "Sai mã xác thực PC Agent"}, 401)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            payload = json.loads(raw.decode("utf-8", "ignore"))
        except Exception:
            self._send_json({"ok": False, "message": "JSON không hợp lệ"}, 400)
            return
        try:
            code, res = dispatch_command(payload)
            self._send_json(res, code)
        except Exception as exc:
            self._send_json({"ok": False, "message": f"Lỗi thực thi trên máy tính: {exc}"}, 500)


def _hub_heartbeat_loop():
    import urllib.parse
    import urllib.request
    hub = os.environ.get("XIAOZHI_HUB_URL", "").strip()
    if not hub and os.path.exists(ENV_PATH):
        try:
            with open(ENV_PATH, encoding="utf-8") as f:
                for line in f:
                    s = line.strip()
                    if s.startswith("XIAOZHI_HUB_URL="):
                        hub = s.split("=", 1)[1].strip().strip('"').strip("'")
                        break
        except Exception:
            pass
    hub = (hub or "http://192.168.236.85:8888").rstrip("/")
    tok = _load_token()
    while True:
        try:
            host = urllib.parse.urlparse(hub).hostname or "192.168.236.85"
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                s.connect((host, 80))
                lan_ip = s.getsockname()[0]
            finally:
                s.close()
            payload = {"name": PC_NAME, "os": BACKEND.os_name, "ip": lan_ip, "port": PORT}
            req = urllib.request.Request(
                hub + "/api/pc_register",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {tok}"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=4):
                pass
        except Exception:
            pass
        time.sleep(15)


if __name__ == "__main__":
    if not _load_token():
        print("ERROR: Missing PC_AGENT_TOKEN in .env", flush=True)
        raise SystemExit(1)
    threading.Thread(target=_udp_discovery_loop, daemon=True).start()
    threading.Thread(target=_hub_heartbeat_loop, daemon=True).start()
    print(f"Xiaozhi PC Agent ({BACKEND.os_name}) listening on http://{HOST}:{PORT}", flush=True)
    ThreadingHTTPServer((HOST, PORT), PcAgentHandler).serve_forever()
