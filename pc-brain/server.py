#!/usr/bin/env python3
"""Xiaozhi PC Brain Host — OpenAI-compatible Offline AI Server + UDP LAN Discovery.

Exposes:
- GET  /health               -> service & hardware readiness
- GET  /v1/models            -> OpenAI-compatible model list (auto-detected by Mi 10S offline_brain.py!)
- POST /v1/chat/completions  -> OpenAI-compatible chat endpoint (used seamlessly by Mi 10S / Xiaozhi!)
- GET  /api/pc_brain/status  -> full hardware + quantized backend + TTS status
- POST /api/pc_brain/ask     -> simple `{text, model?}` Vietnamese ask endpoint
- UDP  :8891                 -> responds to `XIAOZHI_PC_BRAIN_DISCOVER` with `XIAOZHI_PC_BRAIN:<port>:<name>`
"""

from __future__ import annotations

import json
import os
import socket
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from config import PcBrainConfig, load_config
import llm_engine
import local_tools
import pc_media
import tts_engine

CFG: PcBrainConfig = load_config()
_TERMUX_OVERRIDE_URL: str = ""
_DESKTOP_UI_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "desktop_ui.html")


def get_termux_base_url() -> str:
    if _TERMUX_OVERRIDE_URL:
        return _TERMUX_OVERRIDE_URL
    return local_tools.discover_termux_url()


def build_status(cfg: PcBrainConfig = CFG) -> dict[str, Any]:
    hw = llm_engine.get_host_hardware()
    bk = llm_engine.detect_backend(cfg)
    return {
        "ok": True,
        "service": "xiaozhi-pc-brain",
        "name": cfg.pc_name,
        "port": cfg.port,
        "llm_ready": bool(bk.get("ready")),
        "backend": bk.get("backend", "none"),
        "models": bk.get("models", []),
        "default_model": cfg.default_model,
        "tts_engine": tts_engine.detect_tts_engine(),
        "hardware": hw,
    }


def _udp_discovery_loop(cfg: PcBrainConfig) -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind(("0.0.0.0", cfg.discovery_port))
    except OSError as exc:
        print(f"[PC Brain UDP] Bind :{cfg.discovery_port} failed: {exc}", flush=True)
        return
    reply = f"XIAOZHI_PC_BRAIN:{cfg.port}:{cfg.pc_name}".encode("utf-8")
    print(f"[PC Brain UDP] Discovery listening on 0.0.0.0:{cfg.discovery_port}", flush=True)
    while True:
        try:
            data, addr = sock.recvfrom(256)
            if data.strip() == b"XIAOZHI_PC_BRAIN_DISCOVER":
                sock.sendto(reply, addr)
        except Exception:
            time.sleep(0.2)


class PcBrainHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args) -> None:
        return

    def _authorized(self) -> bool:
        if not CFG.token:
            return True
        return self.headers.get("Authorization", "").strip() == f"Bearer {CFG.token}"

    def _send_json(self, obj: dict[str, Any], code: int = 200) -> None:
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _read_json(self) -> dict[str, Any]:
        n = int(self.headers.get("Content-Length", "0") or "0")
        raw = self.rfile.read(n).decode("utf-8", errors="ignore") if n > 0 else "{}"
        try:
            d = json.loads(raw)
            return d if isinstance(d, dict) else {}
        except Exception:
            return {}

    def _proxy_termux(self, method: str, sub_path: str, raw_body: bytes | None = None) -> None:
        base = get_termux_base_url().rstrip("/")
        url = f"{base}/api/{sub_path.lstrip('/')}"
        headers = {"Accept": "application/json"}
        if raw_body is not None:
            headers["Content-Type"] = self.headers.get("Content-Type") or "application/json"
        req = urllib.request.Request(url, data=raw_body, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=25.0) as resp:
                data = resp.read()
                ctype = resp.headers.get("Content-Type") or "application/json; charset=utf-8"
                self.send_response(resp.status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
        except urllib.error.HTTPError as exc:
            data = exc.read()
            self.send_response(exc.code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except Exception as exc:
            self._send_json({"ok": False, "error": f"Không kết nối được Mi 10S ({base}): {exc}"}, 502)

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        qs = ("?" + self.path.split("?", 1)[1]) if "?" in self.path else ""
        if path in ("/", "/desktop", "/index.html"):
            if os.path.isfile(_DESKTOP_UI_PATH):
                with open(_DESKTOP_UI_PATH, "rb") as f:
                    data = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            self._send_json({"ok": False, "error": "desktop_ui.html missing"}, 404)
            return
        if path == "/api/control":
            act = str(body.get("action") or "").strip().lower()
            if act in ("set_volume", "volume"):
                vol = int(body.get("volume", body.get("value", 65)))
                res = pc_media.set_system_volume(vol)
                self._send_json(res, 200)
                return
            if act in ("set_brightness", "brightness"):
                br = int(body.get("brightness", body.get("value", 70)))
                res = pc_media.set_system_brightness(br)
                self._send_json(res, 200)
                return
            if act == "pc_action":
                sub = str(body.get("cmd") or body.get("sub_action") or "").strip().lower()
                if sub == "mute":
                    self._send_json(pc_media.toggle_mute(), 200)
                elif sub in ("media_play_pause", "media_next", "media_prev"):
                    self._send_json(pc_media.media_key(sub), 200)
                elif sub == "open_url":
                    self._send_json(pc_media.open_url(str(body.get("url") or "")), 200)
                elif sub == "speak":
                    self._send_json(pc_media.speak_text(str(body.get("text") or ""), tts_engine), 200)
                elif sub in ("lock", "sleep", "shutdown"):
                    self._send_json(pc_media.pc_power_action(sub), 200)
                else:
                    self._send_json({"ok": False, "error": f"Lệnh PC không hợp lệ: {sub}"}, 400)
                return
            if act == "stop_media":
                self._send_json(pc_media.stop_media(), 200)
                return
            if act in ("play_music", "play_radio"):
                url = str(body.get("url") or "").strip()
                song = str(body.get("song") or "").strip()
                title = str(body.get("title") or song or "Nhạc PC").strip()
                artist = str(body.get("artist") or "YouTube").strip()
                dur_ms = int(body.get("duration_ms") or (int(body.get("duration") or 0) * 1000))
                if not url and song.startswith("vid:"):
                    vid = song[4:]
                    url = f"{get_termux_base_url()}/stream/{vid}.mp3"
                if not url:
                    self._send_json({"ok": False, "success": False, "error": "Thiếu URL stream nhạc cho PC"}, 400)
                    return
                res = pc_media.play_music(url, title=title, artist=artist, duration_ms=dur_ms)
                self._send_json(res, 200 if res.get("ok") else 500)
                return
            self._send_json({"ok": True, "success": True, "message": f"PC bỏ qua lệnh {act}"}, 200)
            return

        if path == "/api/desktop/config":
            self._send_json({
                "ok": True,
                "pc_name": CFG.pc_name,
                "port": CFG.port,
                "termux_url": get_termux_base_url(),
            })
            return
        if path.startswith("/api/proxy/"):
            sub = path[len("/api/proxy/"):] + qs
            self._proxy_termux("GET", sub)
            return
        if path == "/health":
            self._send_json({"ok": True, "service": "xiaozhi-pc-brain", "name": CFG.pc_name})
            return
        if path == "/api/status":
            host_ip = str(self.headers.get("Host") or "").split(":", 1)[0]
            self._send_json(pc_media.get_status(CFG.pc_name, host_ip))
            return
        if path == "/api/pc_brain/status":
            self._send_json(build_status(CFG))
            return
        if path == "/v1/models":
            bk = llm_engine.detect_backend(CFG)
            models = [{"id": m, "object": "model"} for m in (bk.get("models") or [CFG.default_model])]
            self._send_json({"object": "list", "data": models})
            return
        if path == "/api/pc_brain/voices":
            self._send_json({"ok": True, "engine": tts_engine.detect_tts_engine(), "voices": tts_engine.list_vieneu_voices()})
            return
        self._send_json({"ok": False, "error": "not found"}, 404)

    def do_POST(self) -> None:
        if not self._authorized():
            self._send_json({"ok": False, "error": "Unauthorized"}, 401)
            return
        path = self.path.split("?", 1)[0]
        qs = ("?" + self.path.split("?", 1)[1]) if "?" in self.path else ""
        if path.startswith("/api/proxy/"):
            n = int(self.headers.get("Content-Length", "0") or "0")
            raw_body = self.rfile.read(n) if n > 0 else b"{}"
            sub = path[len("/api/proxy/"):] + qs
            self._proxy_termux("POST", sub, raw_body)
            return
        body = self._read_json()

        if path == "/api/control":
            act = str(body.get("action") or "").strip().lower()
            if act in ("set_volume", "volume"):
                vol = int(body.get("volume", body.get("value", 65)))
                res = pc_media.set_system_volume(vol)
                self._send_json(res, 200)
                return
            if act in ("set_brightness", "brightness"):
                br = int(body.get("brightness", body.get("value", 70)))
                res = pc_media.set_system_brightness(br)
                self._send_json(res, 200)
                return
            if act == "pc_action":
                sub = str(body.get("cmd") or body.get("sub_action") or "").strip().lower()
                if sub == "mute":
                    self._send_json(pc_media.toggle_mute(), 200)
                elif sub in ("media_play_pause", "media_next", "media_prev"):
                    self._send_json(pc_media.media_key(sub), 200)
                elif sub == "open_url":
                    self._send_json(pc_media.open_url(str(body.get("url") or "")), 200)
                elif sub == "speak":
                    self._send_json(pc_media.speak_text(str(body.get("text") or ""), tts_engine), 200)
                elif sub in ("lock", "sleep", "shutdown"):
                    self._send_json(pc_media.pc_power_action(sub), 200)
                else:
                    self._send_json({"ok": False, "error": f"Lệnh PC không hợp lệ: {sub}"}, 400)
                return
            if act == "stop_media":
                self._send_json(pc_media.stop_media(), 200)
                return
            if act in ("play_music", "play_radio"):
                url = str(body.get("url") or "").strip()
                song = str(body.get("song") or "").strip()
                title = str(body.get("title") or song or "Nhạc PC").strip()
                artist = str(body.get("artist") or "YouTube").strip()
                dur_ms = int(body.get("duration_ms") or (int(body.get("duration") or 0) * 1000))
                if not url and song.startswith("vid:"):
                    vid = song[4:]
                    url = f"{get_termux_base_url()}/stream/{vid}.mp3"
                if not url:
                    self._send_json({"ok": False, "success": False, "error": "Thiếu URL stream nhạc cho PC"}, 400)
                    return
                res = pc_media.play_music(url, title=title, artist=artist, duration_ms=dur_ms)
                self._send_json(res, 200 if res.get("ok") else 500)
                return
            self._send_json({"ok": True, "success": True, "message": f"PC bỏ qua lệnh {act}"}, 200)
            return

        if path == "/api/desktop/config":
            global _TERMUX_OVERRIDE_URL
            new_url = str(body.get("termux_url") or "").strip().rstrip("/")
            if new_url and not new_url.startswith("http"):
                new_url = "http://" + new_url
            _TERMUX_OVERRIDE_URL = new_url
            self._send_json({"ok": True, "termux_url": get_termux_base_url()})
            return

        if path == "/api/pc_brain/ask":
            text = str(body.get("text") or body.get("prompt") or "").strip()
            if not text:
                self._send_json({"ok": False, "message": "Thiếu nội dung câu hỏi."}, 400)
                return
            res = llm_engine.chat_completion(
                CFG,
                [{"role": "user", "content": text}],
                model=str(body.get("model") or ""),
            )
            self._send_json(res, 200 if res.get("ok") else 503)
            return

        if path in ("/api/pc_brain/tts", "/v1/audio/speech"):
            text = str(body.get("text") or body.get("input") or "").strip()
            voice = str(body.get("voice") or "Hải Đăng").strip()
            if voice.lower() in ("alloy", "echo", "fable", "onyx", "nova", "shimmer", "default"):
                voice = "Hải Đăng"
            ok, data = tts_engine.synthesize_wav(text, voice=voice)
            if not ok or not isinstance(data, (bytes, bytearray)):
                self._send_json({"ok": False, "error": str(data)}, 503)
                return
            self.send_response(200)
            self.send_header("Content-Type", "audio/wav")
            self.send_header("X-TTS-Engine", tts_engine.detect_tts_engine())
            self.send_header("X-TTS-Voice", voice.encode("ascii", "ignore").decode("ascii") or "vieneu")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return

        if path == "/v1/chat/completions":
            msgs = body.get("messages") or []
            if not isinstance(msgs, list) or not msgs:
                self._send_json({"error": "messages required"}, 400)
                return
            res = llm_engine.chat_completion(
                CFG,
                msgs,
                model=str(body.get("model") or ""),
                temperature=float(body.get("temperature") or 0.4),
                max_tokens=body.get("max_tokens"),
            )
            if not res.get("ok"):
                self._send_json({"error": res.get("message", "PC Brain error")}, 503)
                return
            self._send_json({
                "id": f"pcbrain-{int(time.time())}",
                "object": "chat.completion",
                "model": res.get("model", CFG.default_model),
                "choices": [{
                    "index": 0,
                    "message": {"role": "assistant", "content": res["message"]},
                    "finish_reason": "stop",
                }],
            })
            return

        self._send_json({"ok": False, "error": "not found"}, 404)


def main() -> None:
    threading.Thread(target=_udp_discovery_loop, args=(CFG,), daemon=True).start()
    threading.Thread(target=tts_engine.prewarm_vieneu, daemon=True).start()
    st = build_status(CFG)
    hw = st["hardware"]
    print(
        f"[Xiaozhi PC Brain] {CFG.pc_name} ({hw['os']} {hw['cpu_cores']}C / {hw['ram_total_gb']}GB RAM / {hw['gpu']}) "
        f"| LLM={st['backend']} | Listening http://{CFG.host}:{CFG.port}",
        flush=True,
    )
    ThreadingHTTPServer((CFG.host, CFG.port), PcBrainHandler).serve_forever()


if __name__ == "__main__":
    main()
