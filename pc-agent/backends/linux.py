"""Universal Linux backend (Wayland/X11, PipeWire/PulseAudio/ALSA, systemd)."""

from __future__ import annotations

import glob
import os
import re
import shutil
import signal
import subprocess

from .base import BaseBackend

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
    "files": ("nautilus", "dolphin", "thunar"),
    "thư mục": ("nautilus", "dolphin", "thunar"),
}


class LinuxBackend(BaseBackend):
    os_name = "Linux"

    def _app_candidates(self) -> dict[str, list[list[str]]]:
        return {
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
            "files": [["nautilus"], ["dolphin"], ["thunar"], ["nemo"], ["xdg-open", self.home_dir]],
            "thư mục": [["nautilus"], ["dolphin"], ["thunar"], ["nemo"], ["xdg-open", self.home_dir]],
            "settings": [["gnome-control-center"], ["systemsettings"], ["xfce4-settings-manager"]],
            "cài đặt": [["gnome-control-center"], ["systemsettings"], ["xfce4-settings-manager"]],
        }

    def _desktop_env(self) -> dict[str, str]:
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

    def status(self) -> str:
        parts: list[str] = []
        try:
            parts.append(f"CPU load {os.getloadavg()[0]:.2f}")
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
                parts.append(f"RAM {(mem_total - mem_avail) / (1024 * 1024):.1f}/{mem_total / (1024 * 1024):.1f} GB")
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
        return f"Trạng thái máy tính ({self.pc_name}): " + (", ".join(parts) if parts else "đang hoạt động bình thường") + "."

    def open_url(self, url: str) -> None:
        subprocess.Popen(["xdg-open", url], env=self._desktop_env(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def launch_app(self, app_key: str, raw_name: str) -> str:
        candidates = self._app_candidates()
        if app_key in candidates:
            env = self._desktop_env()
            for cmd in candidates[app_key]:
                if shutil.which(cmd[0]):
                    subprocess.Popen(cmd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    return f"Đã mở {raw_name} trên máy tính."
            return f"Máy tính chưa cài đặt ứng dụng phù hợp cho '{raw_name}'."
        return f"Chưa hỗ trợ mở '{raw_name}'. Các ứng dụng sẵn có: Chrome, Firefox, VS Code, Terminal, Files, YouTube, Gmail, GitHub, Gemini."

    def close_app(self, target: str) -> str:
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
                if len(parts) == 2 and int(parts[0]) != me and parts[1].strip().lower() in comms:
                    try:
                        os.kill(int(parts[0]), signal.SIGTERM)
                        closed += 1
                    except OSError:
                        pass
        except Exception:
            pass
        return f"Đã đóng {target} trên máy tính." if closed else f"Không thấy {target} đang chạy trên máy tính."

    def volume(self, value: str) -> str:
        v = str(value).strip().lower()
        env = self._desktop_env()
        has_wpctl, has_pactl, has_amixer = bool(shutil.which("wpctl")), bool(shutil.which("pactl")), bool(shutil.which("amixer"))
        if not (has_wpctl or has_pactl or has_amixer):
            return "Máy tính chưa có công cụ chỉnh âm lượng (wpctl/pactl/amixer)."
        if v in ("mute", "tắt tiếng", "im lặng"):
            cmd = ["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "1"] if has_wpctl else (
                ["pactl", "set-sink-mute", "@DEFAULT_SINK@", "1"] if has_pactl else ["amixer", "sset", "Master", "mute"]
            )
            subprocess.run(cmd, env=env, timeout=4)
            return "Đã tắt tiếng loa máy tính."
        if v in ("unmute", "bật tiếng"):
            cmd = ["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "0"] if has_wpctl else (
                ["pactl", "set-sink-mute", "@DEFAULT_SINK@", "0"] if has_pactl else ["amixer", "sset", "Master", "unmute"]
            )
            subprocess.run(cmd, env=env, timeout=4)
            return "Đã bật tiếng loa máy tính."
        if v in ("up", "tăng", "+"):
            cmd = ["wpctl", "set-volume", "-l", "1.0", "@DEFAULT_AUDIO_SINK@", "10%+"] if has_wpctl else (
                ["pactl", "set-sink-volume", "@DEFAULT_SINK@", "+10%"] if has_pactl else ["amixer", "sset", "Master", "10%+"]
            )
            subprocess.run(cmd, env=env, timeout=4)
            return "Đã tăng âm lượng máy tính thêm 10%."
        if v in ("down", "giảm", "-"):
            cmd = ["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "10%-"] if has_wpctl else (
                ["pactl", "set-sink-volume", "@DEFAULT_SINK@", "-10%"] if has_pactl else ["amixer", "sset", "Master", "10%-"]
            )
            subprocess.run(cmd, env=env, timeout=4)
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

    def media(self, value: str) -> str:
        v = str(value).strip().lower()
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
        subprocess.run(["playerctl", cmd], env=self._desktop_env(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=4)
        return msg

    def clipboard_write(self, text: str) -> str:
        t = text.strip()
        if not t:
            return "Chưa có nội dung để copy vào clipboard máy tính."
        env = self._desktop_env()
        for cmd in (["wl-copy"], ["xclip", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"]):
            if shutil.which(cmd[0]):
                try:
                    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    assert p.stdin is not None
                    p.stdin.write(t.encode("utf-8"))
                    p.stdin.close()
                    if shutil.which("notify-send"):
                        subprocess.Popen(["notify-send", "Xiaozhi -> Clipboard", t[:120]], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    return "Đã copy nội dung vào clipboard máy tính (bấm Ctrl+V để dán)."
                except Exception:
                    continue
        return "Máy tính thiếu công cụ wl-copy/xclip để ghi clipboard."

    def clipboard_read(self) -> str:
        env = self._desktop_env()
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

    def brightness(self, value: str) -> str:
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

    def notify(self, text: str) -> str:
        t = text.strip()
        if not t:
            return "Chưa có nội dung thông báo."
        if shutil.which("notify-send"):
            subprocess.Popen(["notify-send", "Xiaozhi Robot", t[:200]], env=self._desktop_env(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return "Đã gửi thông báo lên màn hình máy tính."
        return "Máy tính không có notify-send."

    def focus_mode(self, value: str) -> str:
        v = str(value).strip().lower()
        enable = v not in ("off", "tắt", "0", "false", "disable")
        env = self._desktop_env()
        if shutil.which("gsettings"):
            subprocess.run(
                ["gsettings", "set", "org.gnome.desktop.notifications", "show-banners", "false" if enable else "true"],
                env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3,
            )
        elif shutil.which("dunstctl"):
            subprocess.run(["dunstctl", "set-paused", "true" if enable else "false"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3)
        elif shutil.which("makoctl"):
            subprocess.run(["makoctl", "mode", "-a" if enable else "-r", "do-not-disturb"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3)
        if enable:
            if shutil.which("brightnessctl"):
                subprocess.run(["brightnessctl", "set", "45%"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3)
            return "Đã bật chế độ tập trung trên máy tính (tắt thông báo pop-up, hạ độ sáng dịu 45%)."
        if shutil.which("notify-send"):
            subprocess.Popen(["notify-send", "Xiaozhi", "Đã tắt chế độ tập trung"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return "Đã tắt chế độ tập trung và bật lại thông báo trên máy tính."

    def do_lock(self) -> None:
        subprocess.Popen(["loginctl", "lock-session"], env=self._desktop_env(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def do_suspend(self) -> None:
        subprocess.Popen(["systemctl", "suspend"], env=self._desktop_env(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def do_poweroff(self) -> None:
        subprocess.Popen(["systemctl", "poweroff"], env=self._desktop_env(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
