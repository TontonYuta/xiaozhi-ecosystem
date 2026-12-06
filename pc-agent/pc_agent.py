#!/usr/bin/env python3
"""Universal Linux Multi-PC Control Agent for Xiaozhi Robot (Wayland/X11, PipeWire/Pulse/ALSA).

Listens on HTTP 0.0.0.0:8765 (Bearer token protected) and UDP 0.0.0.0:8766 (auto-discovery).
"""

import glob
import hmac
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote

HOST = os.environ.get("PC_AGENT_HOST", "0.0.0.0")
PORT = int(os.environ.get("PC_AGENT_PORT", "8765"))
DISCOVERY_PORT = int(os.environ.get("PC_AGENT_DISCOVERY_PORT", "8766"))
PC_NAME = os.environ.get("PC_AGENT_NAME", socket.gethostname()).strip() or "linux-pc"
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
HOME_DIR = os.path.expanduser("~")

APP_CANDIDATES: dict[str, list[list[str]]] = {
    "chrome": [["google-chrome"], ["google-chrome-stable"], ["chromium"], ["chromium-browser"], ["brave-browser"]],
    "google chrome": [["google-chrome"], ["google-chrome-stable"], ["chromium"]],
    "trình duyệt": [["google-chrome"], ["firefox"], ["chromium"], ["brave-browser"]],
    "browser": [["google-chrome"], ["firefox"], ["chromium"], ["brave-browser"]],
    "firefox": [["firefox"]],
    "code": [["code"], ["codium"]],
    "vscode": [["code"], ["codium"]],
    "vs code": [["code"], ["codium"]],
    "terminal": [["kitty"], ["gnome-terminal"], ["konsole"], ["alacritty"], ["xfce4-terminal"], ["x-terminal-emulator"]],
    "kitty": [["kitty"]],
    "files": [["nautilus"], ["dolphin"], ["thunar"], ["nemo"], ["xdg-open", HOME_DIR]],
    "thư mục": [["nautilus"], ["dolphin"], ["thunar"], ["nemo"], ["xdg-open", HOME_DIR]],
    "settings": [["gnome-control-center"], ["systemsettings"], ["xfce4-settings-manager"]],
    "cài đặt": [["gnome-control-center"], ["systemsettings"], ["xfce4-settings-manager"]],
}
_SHUTDOWN_LOCK = threading.Lock()
_SHUTDOWN_TIMER: threading.Timer | None = None

SHORTCUT_URLS: dict[str, str] = {
    "youtube": "https://www.youtube.com",
    "facebook": "https://www.facebook.com",
    "gmail": "https://mail.google.com",
    "github": "https://github.com",
    "chatgpt": "https://chatgpt.com",
    "gemini": "https://gemini.google.com",
    "drive": "https://drive.google.com",
    "google": "https://www.google.com",
}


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


def _desktop_env() -> dict[str, str]:
    env = os.environ.copy()
    uid = os.getuid()
    runtime_dir = env.get("XDG_RUNTIME_DIR") or f"/run/user/{uid}"
    env["XDG_RUNTIME_DIR"] = runtime_dir
    env.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path={runtime_dir}/bus")
    env.setdefault("DISPLAY", ":0")
    if "WAYLAND_DISPLAY" not in env:
        socks = sorted(glob.glob(os.path.join(runtime_dir, "wayland-[0-9]")))
        if socks:
            env["WAYLAND_DISPLAY"] = os.path.basename(socks[0])
    return env


def action_status() -> str:
    parts: list[str] = []
    try:
        la = os.getloadavg()[0]
        parts.append(f"CPU load {la:.2f}")
    except Exception:
        pass
    try:
        mem_total = mem_avail = 0
        with open("/proc/meminfo", encoding="utf-8") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    mem_total = int(line.split()[1])
                elif line.startswith("MemAvailable:"):
                    mem_avail = int(line.split()[1])
        if mem_total > 0:
            used_gb = (mem_total - mem_avail) / (1024 * 1024)
            tot_gb = mem_total / (1024 * 1024)
            parts.append(f"RAM {used_gb:.1f}/{tot_gb:.1f} GB")
    except Exception:
        pass
    for bat in sorted(glob.glob("/sys/class/power_supply/BAT*")):
        try:
            with open(os.path.join(bat, "capacity"), encoding="utf-8") as f:
                cap = f.read().strip()
            with open(os.path.join(bat, "status"), encoding="utf-8") as f:
                st = f.read().strip()
            parts.append(f"Pin laptop {cap}% ({st})")
            break
        except Exception:
            pass
    try:
        with open("/proc/uptime", encoding="utf-8") as f:
            up = int(float(f.read().split()[0]))
        parts.append(f"đã chạy {up // 3600} giờ {(up % 3600) // 60} phút")
    except Exception:
        pass
    return f"Trạng thái máy tính ({PC_NAME}): " + (", ".join(parts) if parts else "đang hoạt động bình thường") + "."


def action_open(target: str) -> str:
    t = target.strip()
    if not t:
        return "Chưa có tên ứng dụng hoặc trang web cần mở."
    low = t.lower()
    env = _desktop_env()

    if low in SHORTCUT_URLS:
        url = SHORTCUT_URLS[low]
        subprocess.Popen(["xdg-open", url], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return f"Đã mở {low} trên máy tính."

    if re.match(r"^https?://", low):
        subprocess.Popen(["xdg-open", t], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return f"Đã mở trang web trên máy tính."

    if low in APP_CANDIDATES:
        for cmd in APP_CANDIDATES[low]:
            if shutil.which(cmd[0]):
                subprocess.Popen(cmd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return f"Đã mở {t} trên máy tính."
        return f"Máy tính chưa cài đặt ứng dụng phù hợp cho '{t}'."

    # Allow YouTube search directly on laptop browser if user says "mở youtube <từ khóa>"
    if low.startswith("youtube "):
        q = t[8:].strip()
        from urllib.parse import quote
        url = f"https://www.youtube.com/results?search_query={quote(q)}"
        subprocess.Popen(["xdg-open", url], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return f"Đã mở tìm kiếm YouTube '{q}' trên máy tính."

    return f"Chưa hỗ trợ mở '{t}'. Các ứng dụng sẵn có: Chrome, Firefox, VS Code, Terminal, Files, YouTube, Gmail, GitHub, Gemini."


def action_volume(value: str) -> str:
    """Universal Linux volume control: PipeWire (wpctl) -> PulseAudio (pactl) -> ALSA (amixer)."""
    v = str(value).strip().lower()
    env = _desktop_env()
    has_wpctl = bool(shutil.which("wpctl"))
    has_pactl = bool(shutil.which("pactl"))
    has_amixer = bool(shutil.which("amixer"))
    if not (has_wpctl or has_pactl or has_amixer):
        return "Máy tính chưa có công cụ chỉnh âm lượng (wpctl/pactl/amixer)."

    if v in ("mute", "tắt tiếng", "im lặng"):
        if has_wpctl:
            subprocess.run(["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "1"], env=env, timeout=4)
        elif has_pactl:
            subprocess.run(["pactl", "set-sink-mute", "@DEFAULT_SINK@", "1"], env=env, timeout=4)
        else:
            subprocess.run(["amixer", "sset", "Master", "mute"], env=env, timeout=4)
        return "Đã tắt tiếng loa máy tính."
    if v in ("unmute", "bật tiếng"):
        if has_wpctl:
            subprocess.run(["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "0"], env=env, timeout=4)
        elif has_pactl:
            subprocess.run(["pactl", "set-sink-mute", "@DEFAULT_SINK@", "0"], env=env, timeout=4)
        else:
            subprocess.run(["amixer", "sset", "Master", "unmute"], env=env, timeout=4)
        return "Đã bật tiếng loa máy tính."
    if v in ("up", "tăng", "+"):
        if has_wpctl:
            subprocess.run(["wpctl", "set-volume", "-l", "1.0", "@DEFAULT_AUDIO_SINK@", "10%+"], env=env, timeout=4)
        elif has_pactl:
            subprocess.run(["pactl", "set-sink-volume", "@DEFAULT_SINK@", "+10%"], env=env, timeout=4)
        else:
            subprocess.run(["amixer", "sset", "Master", "10%+"], env=env, timeout=4)
        return "Đã tăng âm lượng máy tính thêm 10%."
    if v in ("down", "giảm", "-"):
        if has_wpctl:
            subprocess.run(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "10%-"], env=env, timeout=4)
        elif has_pactl:
            subprocess.run(["pactl", "set-sink-volume", "@DEFAULT_SINK@", "-10%"], env=env, timeout=4)
        else:
            subprocess.run(["amixer", "sset", "Master", "10%-"], env=env, timeout=4)
        return "Đã giảm âm lượng máy tính 10%."
    try:
        pct = max(0, min(100, int(float(v.replace("%", "")))))
        if has_wpctl:
            subprocess.run(["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "0"], env=env, timeout=4)
            subprocess.run(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", f"{pct}%"], env=env, timeout=4)
        elif has_pactl:
            subprocess.run(["pactl", "set-sink-mute", "@DEFAULT_SINK@", "0"], env=env, timeout=4)
            subprocess.run(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{pct}%"], env=env, timeout=4)
        else:
            subprocess.run(["amixer", "sset", "Master", f"{pct}%", "unmute"], env=env, timeout=4)
        return f"Đã đặt âm lượng máy tính thành {pct}%."
    except ValueError:
        return "Giá trị âm lượng không hợp lệ (nhập 0 đến 100, hoặc mute/up/down)."


def action_media(value: str) -> str:
    v = str(value).strip().lower()
    env = _desktop_env()
    if not shutil.which("playerctl"):
        return "Máy tính chưa cài playerctl."
    mapping = {
        "play_pause": ("play-pause", "Đã chuyển trạng thái phát/tạm dừng media trên máy tính."),
        "pause": ("pause", "Đã tạm dừng media trên máy tính."),
        "play": ("play", "Đã phát tiếp media trên máy tính."),
        "resume": ("play", "Đã phát tiếp media trên máy tính."),
        "next": ("next", "Đã chuyển bài tiếp theo trên máy tính."),
        "previous": ("previous", "Đã quay lại bài trước trên máy tính."),
        "prev": ("previous", "Đã quay lại bài trước trên máy tính."),
    }
    if v not in mapping:
        return "Lệnh media hợp lệ: play_pause, pause, play, next, previous."
    cmd, msg = mapping[v]
    subprocess.run(["playerctl", cmd], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=4)
    return msg


def action_power(target: str, value: str) -> str:
    global _SHUTDOWN_TIMER
    t = target.strip().lower()
    env = _desktop_env()
    if t in ("lock", "khóa", "khóa màn hình"):
        subprocess.Popen(["loginctl", "lock-session"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return "Đã khóa màn hình máy tính."
    if t in ("suspend", "sleep", "ngủ"):
        threading.Timer(1.5, lambda: subprocess.Popen(["systemctl", "suspend"], env=env)).start()
        return "Máy tính sẽ chuyển sang chế độ ngủ ngay bây giờ."
    if t in ("cancel_shutdown", "hủy tắt máy"):
        with _SHUTDOWN_LOCK:
            if _SHUTDOWN_TIMER is not None:
                _SHUTDOWN_TIMER.cancel()
                _SHUTDOWN_TIMER = None
                return "Đã hủy lịch tắt máy tính."
        return "Hiện không có lịch hẹn tắt máy nào."
    if t in ("shutdown", "tắt máy"):
        try:
            mins = max(1, min(240, int(float(value or "1"))))
        except ValueError:
            mins = 1
        with _SHUTDOWN_LOCK:
            if _SHUTDOWN_TIMER is not None:
                _SHUTDOWN_TIMER.cancel()
            _SHUTDOWN_TIMER = threading.Timer(
                mins * 60.0,
                lambda: subprocess.Popen(["systemctl", "poweroff"], env=env),
            )
            _SHUTDOWN_TIMER.daemon = True
            _SHUTDOWN_TIMER.start()
        return f"Đã hẹn tắt máy tính sau {mins} phút (có thể nói hủy tắt máy để dừng)."
    return "Lệnh nguồn hợp lệ: lock, suspend, shutdown, cancel_shutdown."


def _search_files(keyword: str, limit: int = 5) -> list[str]:
    q = keyword.strip().lower()
    if not q:
        return []
    search_roots = [
        os.path.join(HOME_DIR, d)
        for d in ("Desktop", "Documents", "Downloads", "Music", "Videos", "Pictures")
        if os.path.isdir(os.path.join(HOME_DIR, d))
    ]
    hits: list[str] = []
    for root in search_roots:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if not d.startswith(".") and d not in ("node_modules", "__pycache__", ".git")]
            for fn in filenames:
                if q in fn.lower():
                    hits.append(os.path.join(dirpath, fn))
                    if len(hits) >= limit:
                        return hits
    return hits


def action_find_file(keyword: str) -> str:
    if not keyword.strip():
        return "Chưa có từ khóa tên file cần tìm."
    hits = _search_files(keyword, limit=5)
    if not hits:
        return f"Không tìm thấy tệp nào khớp với '{keyword}' trên máy tính."
    rels = [os.path.relpath(p, HOME_DIR) for p in hits]
    return f"Tìm thấy {len(rels)} tệp trên máy tính: " + "; ".join(rels)


def action_open_file(keyword: str) -> str:
    if not keyword.strip():
        return "Chưa có tên tệp cần mở."
    hits = _search_files(keyword, limit=1)
    if not hits:
        return f"Không tìm thấy tệp nào khớp với '{keyword}' để mở."
    fpath = hits[0]
    subprocess.Popen(["xdg-open", fpath], env=_desktop_env(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return f"Đã mở tệp '{os.path.basename(fpath)}' trên máy tính."


def action_play_youtube(query: str) -> str:
    q = query.strip()
    if not q:
        return "Chưa có tên bài hát hoặc video YouTube cần mở."
    env = _desktop_env()
    if re.match(r"^https?://(www\.|m\.)?(youtube\.com|youtu\.be)/", q, re.I):
        subprocess.Popen(["xdg-open", q], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return "Đã mở video YouTube trên máy tính."

    ytdlp = shutil.which("yt-dlp")
    if ytdlp:
        try:
            res = subprocess.run(
                [ytdlp, "--no-playlist", "--dump-single-json", "--flat-playlist", f"ytsearch1:{q}"],
                capture_output=True, text=True, timeout=15,
            )
            if res.returncode == 0 and res.stdout.strip():
                info = json.loads(res.stdout)
                if "entries" in info and info["entries"]:
                    info = info["entries"][0]
                vid = str(info.get("id") or "").strip()
                title = str(info.get("title") or q).strip()
                if vid:
                    url = f"https://www.youtube.com/watch?v={vid}"
                    subprocess.Popen(["xdg-open", url], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    return f"Đang mở phát '{title}' trên YouTube máy tính."
        except Exception:
            pass

    fallback_url = f"https://www.youtube.com/results?search_query={quote(q)}"
    subprocess.Popen(["xdg-open", fallback_url], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return f"Đã mở tìm kiếm YouTube '{q}' trên máy tính."


def action_web_search(query: str) -> str:
    q = query.strip()
    if not q:
        return "Chưa có từ khóa cần tìm trên trình duyệt."
    url = f"https://www.google.com/search?q={quote(q)}"
    subprocess.Popen(["xdg-open", url], env=_desktop_env(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return f"Đã mở tìm kiếm Google '{q}' trên máy tính."


def action_clipboard(text: str) -> str:
    t = text.strip()
    if not t:
        return "Chưa có nội dung để copy vào clipboard máy tính."
    env = _desktop_env()
    copied = False
    for cmd in (["wl-copy"], ["xclip", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"]):
        if shutil.which(cmd[0]):
            try:
                p = subprocess.Popen(cmd, stdin=subprocess.PIPE, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                assert p.stdin is not None
                p.stdin.write(t.encode("utf-8"))
                p.stdin.close()
                copied = True
                break
            except Exception:
                continue
    if not copied:
        return "Máy tính thiếu công cụ wl-copy/xclip để ghi clipboard."
    if shutil.which("notify-send"):
        subprocess.Popen(["notify-send", "Xiaozhi -> Clipboard", t[:120]], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return "Đã copy nội dung vào clipboard máy tính (bấm Ctrl+V để dán)."


def action_notify(text: str) -> str:
    t = text.strip()
    if not t:
        return "Chưa có nội dung thông báo."
    if shutil.which("notify-send"):
        subprocess.Popen(["notify-send", "Xiaozhi Robot", t[:200]], env=_desktop_env(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return "Đã gửi thông báo lên màn hình máy tính."
    return "Máy tính không có notify-send."


CLOSEABLE_APPS: dict[str, tuple[str, ...]] = {
    "chrome": ("chrome",),
    "google chrome": ("chrome",),
    "trình duyệt": ("chrome", "firefox"),
    "firefox": ("firefox", "firefox-bin"),
    "code": ("code",),
    "vscode": ("code",),
    "vlc": ("vlc",),
    "mpv": ("mpv",),
    "spotify": ("spotify",),
    "files": ("nautilus",),
    "thư mục": ("nautilus",),
}


def action_read_clipboard() -> str:
    env = _desktop_env()
    for cmd in (["wl-paste", "--no-newline"], ["xclip", "-selection", "clipboard", "-o"], ["xsel", "--clipboard", "--output"]):
        if shutil.which(cmd[0]):
            try:
                res = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=3)
                if res.returncode == 0:
                    txt = re.sub(r"\s+", " ", res.stdout).strip()
                    if not txt:
                        return "Clipboard máy tính hiện đang trống."
                    if len(txt) > 1200:
                        txt = txt[:1197].rsplit(" ", 1)[0] + "..."
                    return f"Nội dung trong clipboard máy tính: {txt}"
            except Exception:
                continue
    return "Không đọc được clipboard máy tính (trống hoặc thiếu wl-paste)."


def action_brightness(value: str) -> str:
    v = str(value).strip().lower()
    if not shutil.which("brightnessctl"):
        return "Máy tính chưa cài brightnessctl."
    if not v or v in ("get", "status"):
        res = subprocess.run(["brightnessctl", "-m"], capture_output=True, text=True, timeout=3)
        if res.returncode == 0 and "," in res.stdout:
            parts = res.stdout.strip().split(",")
            if len(parts) >= 4:
                return f"Độ sáng màn hình máy tính hiện tại là {parts[3]}."
        return "Không đọc được độ sáng màn hình."
    if v in ("up", "tăng", "+"):
        subprocess.run(["brightnessctl", "set", "+15%"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3)
        return "Đã tăng độ sáng màn hình máy tính thêm 15%."
    if v in ("down", "giảm", "-"):
        subprocess.run(["brightnessctl", "set", "15%-"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3)
        return "Đã giảm độ sáng màn hình máy tính 15%."
    try:
        pct = max(5, min(100, int(float(v.replace("%", "")))))
        subprocess.run(["brightnessctl", "set", f"{pct}%"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3)
        return f"Đã đặt độ sáng màn hình máy tính thành {pct}%."
    except ValueError:
        return "Giá trị độ sáng không hợp lệ (nhập 5 đến 100, hoặc up/down)."


def action_close_app(target: str) -> str:
    t = target.strip().lower()
    if not t:
        return "Chưa có tên ứng dụng cần đóng."
    if t not in CLOSEABLE_APPS:
        return f"Chỉ hỗ trợ đóng an toàn các ứng dụng: {', '.join(sorted(set(CLOSEABLE_APPS.keys())))}."
    comms = CLOSEABLE_APPS[t]
    closed = 0
    try:
        out = subprocess.check_output(["ps", "-eo", "pid=,comm="], text=True, timeout=3)
        me = os.getpid()
        for line in out.splitlines():
            parts = line.strip().split(None, 1)
            if len(parts) != 2:
                continue
            pid = int(parts[0])
            comm = parts[1].strip().lower()
            if pid != me and comm in comms:
                try:
                    os.kill(pid, signal.SIGTERM)
                    closed += 1
                except OSError:
                    pass
    except Exception:
        pass
    if closed:
        return f"Đã đóng {target} trên máy tính."
    return f"Không thấy {target} đang chạy trên máy tính."


def action_focus_mode(value: str) -> str:
    v = str(value).strip().lower()
    enable = v not in ("off", "tắt", "0", "false", "disable")
    env = _desktop_env()
    if shutil.which("gsettings"):
        banner_val = "false" if enable else "true"
        subprocess.run(
            ["gsettings", "set", "org.gnome.desktop.notifications", "show-banners", banner_val],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3,
        )
    elif shutil.which("dunstctl"):
        subprocess.run(
            ["dunstctl", "set-paused", "true" if enable else "false"],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3,
        )
    elif shutil.which("makoctl"):
        subprocess.run(
            ["makoctl", "mode", "-a" if enable else "-r", "do-not-disturb"],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3,
        )
    if enable:
        if shutil.which("brightnessctl"):
            subprocess.run(["brightnessctl", "set", "45%"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3)
        return "Đã bật chế độ tập trung trên máy tính (tắt thông báo pop-up, hạ độ sáng dịu 45%)."
    if shutil.which("notify-send"):
        subprocess.Popen(["notify-send", "Xiaozhi", "Đã tắt chế độ tập trung"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return "Đã tắt chế độ tập trung và bật lại thông báo trên máy tính."


def dispatch_command(payload: dict) -> tuple[int, dict]:
    act = str(payload.get("action", "")).strip().lower()
    target = str(payload.get("target", "")).strip()
    value = str(payload.get("value", "")).strip()

    if act == "status":
        return 200, {"ok": True, "message": action_status()}
    if act == "open":
        return 200, {"ok": True, "message": action_open(target or value)}
    if act == "play_youtube":
        return 200, {"ok": True, "message": action_play_youtube(target or value)}
    if act == "open_file":
        return 200, {"ok": True, "message": action_open_file(target or value)}
    if act == "web_search":
        return 200, {"ok": True, "message": action_web_search(target or value)}
    if act == "clipboard":
        return 200, {"ok": True, "message": action_clipboard(value or target)}
    if act == "read_clipboard":
        return 200, {"ok": True, "message": action_read_clipboard()}
    if act == "brightness":
        return 200, {"ok": True, "message": action_brightness(value or target)}
    if act == "close_app":
        return 200, {"ok": True, "message": action_close_app(target or value)}
    if act == "focus_mode":
        return 200, {"ok": True, "message": action_focus_mode(value or target)}
    if act == "notify":
        return 200, {"ok": True, "message": action_notify(value or target)}
    if act == "volume":
        return 200, {"ok": True, "message": action_volume(value or target)}
    if act == "media":
        return 200, {"ok": True, "message": action_media(value or target)}
    if act == "power":
        return 200, {"ok": True, "message": action_power(target or value, value)}
    if act == "find_file":
        return 200, {"ok": True, "message": action_find_file(target or value)}
    return 400, {"ok": False, "message": "Hành động hợp lệ: status, open, play_youtube, open_file, web_search, clipboard, read_clipboard, brightness, close_app, focus_mode, notify, volume, media, power, find_file."}


def _udp_discovery_loop() -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind(("0.0.0.0", DISCOVERY_PORT))
    except OSError as exc:
        print(f"[{_ts()}] [PC UDP] Bind {DISCOVERY_PORT} failed: {exc}", flush=True)
        return
    print(f"[{_ts()}] [PC UDP] Discovery listening on 0.0.0.0:{DISCOVERY_PORT} ({PC_NAME})", flush=True)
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
            self._send_json({"ok": True, "service": "xiaozhi-pc-agent"})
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


if __name__ == "__main__":
    if not _load_token():
        print("ERROR: Missing PC_AGENT_TOKEN in .env", flush=True)
        raise SystemExit(1)
    threading.Thread(target=_udp_discovery_loop, daemon=True).start()
    print(f"Xiaozhi PC Agent listening on http://{HOST}:{PORT}", flush=True)
    ThreadingHTTPServer((HOST, PORT), PcAgentHandler).serve_forever()
