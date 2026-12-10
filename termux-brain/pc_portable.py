#!/usr/bin/env python3
"""Xiaozhi Zero-Install Portable PC Agent (Linux / macOS / Windows).

Run on ANY computer with Python 3 (zero external packages, zero git clone):
  curl -sS "http://<MI10S_IP>:8888/pc_portable.py?token=<TOKEN>" | python3 - --hub "http://<MI10S_IP>:8888" --token "<TOKEN>"
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import platform
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

OS_NAME = platform.system() or "PC"
PC_NAME = socket.gethostname() or "PC"
TOKEN = ""
HUB_URL = ""
PORT = 8765


def _local_ip(hub_url: str) -> str:
    host = urllib.parse.urlparse(hub_url).hostname or "8.8.8.8"
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((host, 80))
        return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"
    finally:
        s.close()


def _desktop_env() -> dict[str, str]:
    env = os.environ.copy()
    if OS_NAME == "Linux":
        uid = os.getuid()
        rt = env.get("XDG_RUNTIME_DIR") or f"/run/user/{uid}"
        env["XDG_RUNTIME_DIR"] = rt
        env.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path={rt}/bus")
        env.setdefault("DISPLAY", ":0")
        if "WAYLAND_DISPLAY" not in env:
            socks = sorted(glob.glob(os.path.join(rt, "wayland-[0-9]")))
            if socks:
                env["WAYLAND_DISPLAY"] = os.path.basename(socks[0])
    return env


def _open_url(url: str) -> None:
    if OS_NAME == "Darwin":
        subprocess.Popen(["open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    elif OS_NAME == "Windows":
        os.startfile(url)  # type: ignore[attr-defined]
    else:
        subprocess.Popen(["xdg-open", url], env=_desktop_env(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _handle_action(body: dict) -> tuple[int, dict]:
    action = str(body.get("action") or "").strip().lower()
    target = str(body.get("target") or "").strip()
    value = str(body.get("value") or "").strip()
    env = _desktop_env()

    if action == "status":
        parts = [f"OS {OS_NAME}"]
        if OS_NAME == "Linux":
            try:
                parts.append(f"CPU load {os.getloadavg()[0]:.2f}")
            except Exception:
                pass
            try:
                mt = ma = 0
                with open("/proc/meminfo", encoding="utf-8") as f:
                    for ln in f:
                        if ln.startswith("MemTotal:"):
                            mt = int(ln.split()[1])
                        elif ln.startswith("MemAvailable:"):
                            ma = int(ln.split()[1])
                if mt:
                    parts.append(f"RAM {(mt - ma)/(1024*1024):.1f}/{mt/(1024*1024):.1f} GB")
            except Exception:
                pass
        return 200, {"ok": True, "message": f"Máy tính {PC_NAME}: " + ", ".join(parts) + "."}

    if action == "open":
        t = target.lower()
        web_map = {
            "youtube": "https://www.youtube.com",
            "gmail": "https://mail.google.com",
            "github": "https://github.com",
            "gemini": "https://gemini.google.com",
            "google": "https://www.google.com",
        }
        if t.startswith(("http://", "https://")):
            _open_url(target)
            return 200, {"ok": True, "message": f"Đã mở link trên {PC_NAME}."}
        if t in web_map:
            _open_url(web_map[t])
            return 200, {"ok": True, "message": f"Đã mở {target} trên {PC_NAME}."}
        if OS_NAME == "Darwin":
            mac_apps = {"chrome": "Google Chrome", "vscode": "Visual Studio Code", "code": "Visual Studio Code", "terminal": "Terminal", "files": "Finder"}
            subprocess.Popen(["open", "-a", mac_apps.get(t, target)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return 200, {"ok": True, "message": f"Đã mở {target} trên {PC_NAME}."}
        if OS_NAME == "Windows":
            win_apps = {"chrome": "chrome", "vscode": "code", "code": "code", "terminal": "wt", "files": "explorer"}
            subprocess.Popen(["cmd", "/c", "start", "", win_apps.get(t, target)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return 200, {"ok": True, "message": f"Đã mở {target} trên {PC_NAME}."}
        linux_apps = {
            "chrome": ["google-chrome", "chromium", "firefox"],
            "vscode": ["code", "codium"],
            "code": ["code", "codium"],
            "terminal": ["gnome-terminal", "kitty", "konsole", "x-terminal-emulator"],
            "files": ["nautilus", "dolphin", "thunar"],
        }
        for cmd in linux_apps.get(t, [target]):
            if shutil.which(cmd):
                subprocess.Popen([cmd], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return 200, {"ok": True, "message": f"Đã mở {target} trên {PC_NAME}."}
        return 200, {"ok": False, "message": f"Không tìm thấy app '{target}' trên {PC_NAME}."}

    if action == "play_youtube":
        q = target or value
        _open_url("https://www.youtube.com/results?search_query=" + urllib.parse.quote_plus(q))
        return 200, {"ok": True, "message": f"Đã mở YouTube tìm '{q}' trên {PC_NAME}."}

    if action == "web_search":
        q = target or value
        _open_url("https://www.google.com/search?q=" + urllib.parse.quote_plus(q))
        return 200, {"ok": True, "message": f"Đã tìm Google '{q}' trên {PC_NAME}."}

    if action == "volume":
        v = (value or target).lower()
        if OS_NAME == "Darwin":
            if v == "mute":
                subprocess.run(["osascript", "-e", "set volume output muted true"], timeout=4)
            elif v == "unmute":
                subprocess.run(["osascript", "-e", "set volume output muted false"], timeout=4)
            elif v in ("up", "+"):
                subprocess.run(["osascript", "-e", "set volume output volume ((output volume of (get volume settings)) + 10)"], timeout=4)
            elif v in ("down", "-"):
                subprocess.run(["osascript", "-e", "set volume output volume ((output volume of (get volume settings)) - 10)"], timeout=4)
            else:
                pct = max(0, min(100, int(float(v.replace("%", "") or 50))))
                subprocess.run(["osascript", "-e", f"set volume output volume {pct}"], timeout=4)
            return 200, {"ok": True, "message": f"Đã chỉnh âm lượng {PC_NAME} ({v})."}
        if OS_NAME == "Linux" and shutil.which("wpctl"):
            if v == "mute":
                subprocess.run(["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "1"], env=env, timeout=4)
            elif v == "unmute":
                subprocess.run(["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "0"], env=env, timeout=4)
            elif v in ("up", "+"):
                subprocess.run(["wpctl", "set-volume", "-l", "1.0", "@DEFAULT_AUDIO_SINK@", "10%+"], env=env, timeout=4)
            elif v in ("down", "-"):
                subprocess.run(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "10%-"], env=env, timeout=4)
            else:
                pct = max(0, min(100, int(float(v.replace("%", "") or 50))))
                subprocess.run(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", f"{pct}%"], env=env, timeout=4)
            return 200, {"ok": True, "message": f"Đã chỉnh âm lượng {PC_NAME} ({v})."}
        return 200, {"ok": True, "message": f"Đã gửi lệnh âm lượng ({v}) trên {PC_NAME}."}

    if action == "media":
        v = (value or target or "play_pause").lower()
        if OS_NAME == "Linux" and shutil.which("playerctl"):
            m = {"play_pause": "play-pause", "next": "next", "previous": "previous", "pause": "pause", "play": "play"}.get(v, "play-pause")
            subprocess.run(["playerctl", m], env=env, timeout=4)
        elif OS_NAME == "Darwin":
            key = {"next": "19", "previous": "20"}.get(v, "16")
            subprocess.run(["osascript", "-e", f'tell application "System Events" to key code {key}'], timeout=4)
        return 200, {"ok": True, "message": f"Đã gửi lệnh media ({v}) tới {PC_NAME}."}

    if action == "brightness":
        v = (value or target).lower()
        if OS_NAME == "Linux" and shutil.which("brightnessctl"):
            if v in ("up", "+"):
                subprocess.run(["brightnessctl", "set", "+15%"], timeout=3)
            elif v in ("down", "-"):
                subprocess.run(["brightnessctl", "set", "15%-"], timeout=3)
            elif v.isdigit():
                subprocess.run(["brightnessctl", "set", f"{max(5, min(100, int(v)))}%"], timeout=3)
        return 200, {"ok": True, "message": f"Đã chỉnh độ sáng màn hình {PC_NAME} ({v})."}

    if action == "notify":
        msg = (target or value)[:180]
        if OS_NAME == "Darwin":
            subprocess.Popen(["osascript", "-e", f'display notification "{msg}" with title "Xiaozhi Robot"'])
        elif OS_NAME == "Linux" and shutil.which("notify-send"):
            subprocess.Popen(["notify-send", "Xiaozhi Robot", msg], env=env)
        return 200, {"ok": True, "message": f"Đã gửi thông báo lên {PC_NAME}."}

    if action == "read_clipboard":
        cmds = [["pbpaste"]] if OS_NAME == "Darwin" else [["wl-paste", "--no-newline"], ["xclip", "-selection", "clipboard", "-o"]]
        for cmd in cmds:
            if shutil.which(cmd[0]):
                res = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=3)
                if res.returncode == 0:
                    return 200, {"ok": True, "message": f"Clipboard {PC_NAME}: {res.stdout.strip()[:400]}"}
        return 200, {"ok": False, "message": f"Không đọc được clipboard trên {PC_NAME}."}

    if action == "power":
        cmd = (target or value).lower()
        if cmd == "lock":
            if OS_NAME == "Darwin":
                subprocess.Popen(["pmset", "displaysleepnow"])
            elif OS_NAME == "Windows":
                subprocess.Popen(["rundll32.exe", "user32.dll,LockWorkStation"])
            else:
                subprocess.Popen(["loginctl", "lock-session"], env=env)
            return 200, {"ok": True, "message": f"Đã khóa màn hình {PC_NAME}."}
        if cmd in ("sleep", "suspend"):
            if OS_NAME == "Darwin":
                subprocess.Popen(["pmset", "sleepnow"])
            elif OS_NAME == "Linux":
                subprocess.Popen(["systemctl", "suspend"], env=env)
            return 200, {"ok": True, "message": f"Đã đưa {PC_NAME} vào chế độ ngủ."}

    return 400, {"ok": False, "error": f"Chưa hỗ trợ hành động '{action}' trên Portable Agent."}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args) -> None:
        return

    def _send(self, code: int, obj: dict) -> None:
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        if self.path.split("?", 1)[0] == "/health":
            self._send(200, {"ok": True, "service": "xiaozhi-pc-portable", "os": OS_NAME, "name": PC_NAME})
            return
        self._send(404, {"ok": False, "error": "Not found"})

    def do_POST(self) -> None:
        if self.headers.get("Authorization", "").strip() != f"Bearer {TOKEN}":
            self._send(401, {"ok": False, "error": "Unauthorized"})
            return
        n = int(self.headers.get("Content-Length", "0") or "0")
        body = json.loads(self.rfile.read(n).decode("utf-8", errors="ignore") or "{}")
        code, resp = _handle_action(body)
        self._send(code, resp)


def _heartbeat_loop() -> None:
    while True:
        try:
            payload = {
                "name": PC_NAME,
                "os": OS_NAME,
                "ip": _local_ip(HUB_URL),
                "port": PORT,
            }
            req = urllib.request.Request(
                HUB_URL.rstrip("/") + "/api/pc_register",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {TOKEN}"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=4):
                pass
        except Exception:
            pass
        time.sleep(15)


def main() -> None:
    global TOKEN, HUB_URL, PORT
    ap = argparse.ArgumentParser(description="Xiaozhi Portable PC Agent")
    ap.add_argument("--hub", default=os.environ.get("XIAOZHI_HUB_URL", ""))
    ap.add_argument("--token", default=os.environ.get("PC_AGENT_TOKEN", ""))
    ap.add_argument("--port", type=int, default=int(os.environ.get("PC_AGENT_PORT", "8765")))
    args = ap.parse_args()
    HUB_URL = args.hub.strip()
    TOKEN = args.token.strip()
    PORT = args.port
    if not HUB_URL or not TOKEN:
        print("Thiếu --hub hoặc --token", file=sys.stderr)
        sys.exit(1)
    threading.Thread(target=_heartbeat_loop, daemon=True).start()
    print(f"[Xiaozhi Portable PC] {PC_NAME} ({OS_NAME}) -> Hub {HUB_URL} | Listening :{PORT} (Ctrl+C để dừng)", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
