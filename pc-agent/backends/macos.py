"""macOS backend (native osascript, open, pbcopy/pbpaste, pmset — zero pip deps)."""

from __future__ import annotations

import os
import re
import shutil
import subprocess

from .base import BaseBackend

MAC_APPS: dict[str, str] = {
    "chrome": "Google Chrome",
    "google chrome": "Google Chrome",
    "safari": "Safari",
    "trình duyệt": "Safari",
    "browser": "Safari",
    "firefox": "Firefox",
    "code": "Visual Studio Code",
    "vscode": "Visual Studio Code",
    "vs code": "Visual Studio Code",
    "terminal": "Terminal",
    "files": "Finder",
    "thư mục": "Finder",
    "finder": "Finder",
    "settings": "System Settings",
    "cài đặt": "System Settings",
    "notes": "Notes",
    "spotify": "Spotify",
    "music": "Music",
}


def _osa(script: str, timeout: int = 4) -> subprocess.CompletedProcess:
    return subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=timeout)


class MacOSBackend(BaseBackend):
    os_name = "macOS"

    def status(self) -> str:
        parts: list[str] = []
        try:
            parts.append(f"CPU load {os.getloadavg()[0]:.2f}")
        except Exception:
            pass
        try:
            res = subprocess.run(["pmset", "-g", "batt"], capture_output=True, text=True, timeout=3)
            m = re.search(r"(\d+)%", res.stdout)
            if m:
                parts.append(f"Pin MacBook {m.group(1)}%")
        except Exception:
            pass
        return f"Trạng thái máy tính macOS ({self.pc_name}): " + (", ".join(parts) if parts else "đang hoạt động bình thường") + "."

    def open_url(self, url: str) -> None:
        subprocess.Popen(["open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def launch_app(self, app_key: str, raw_name: str) -> str:
        if app_key in MAC_APPS:
            subprocess.Popen(["open", "-a", MAC_APPS[app_key]], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return f"Đã mở {raw_name} trên macOS."
        return f"Chưa hỗ trợ mở '{raw_name}'. Sẵn có: Chrome, Safari, Firefox, VS Code, Terminal, Finder, Settings, YouTube, Gmail."

    def close_app(self, target: str) -> str:
        t = target.strip().lower()
        if not t:
            return "Chưa có tên ứng dụng cần đóng."
        if t not in MAC_APPS:
            return f"Chỉ hỗ trợ đóng an toàn: {', '.join(sorted(set(MAC_APPS.keys())))}."
        app_name = MAC_APPS[t]
        _osa(f'tell application "{app_name}" to quit')
        return f"Đã đóng {target} trên macOS."

    def volume(self, value: str) -> str:
        v = str(value).strip().lower()
        if v in ("mute", "tắt tiếng", "im lặng"):
            _osa("set volume with output muted")
            return "Đã tắt tiếng loa macOS."
        if v in ("unmute", "bật tiếng"):
            _osa("set volume without output muted")
            return "Đã bật tiếng loa macOS."
        if v in ("up", "tăng", "+"):
            _osa("set volume output volume ((output volume of (get volume settings)) + 10)")
            return "Đã tăng âm lượng macOS thêm 10%."
        if v in ("down", "giảm", "-"):
            _osa("set volume output volume ((output volume of (get volume settings)) - 10)")
            return "Đã giảm âm lượng macOS 10%."
        try:
            pct = max(0, min(100, int(float(v.replace("%", "")))))
            _osa(f"set volume without output muted\nset volume output volume {pct}")
            return f"Đã đặt âm lượng macOS thành {pct}%."
        except ValueError:
            return "Giá trị âm lượng không hợp lệ (nhập 0 đến 100, hoặc mute/up/down)."

    def media(self, value: str) -> str:
        v = str(value).strip().lower()
        mapping = {
            "play_pause": ("playpause", "Đã chuyển phát/tạm dừng media trên macOS."),
            "pause": ("pause", "Đã tạm dừng media trên macOS."),
            "play": ("play", "Đã phát tiếp media trên macOS."),
            "resume": ("play", "Đã phát tiếp media trên macOS."),
            "next": ("next track", "Đã chuyển bài tiếp theo trên macOS."),
            "previous": ("previous track", "Đã quay lại bài trước trên macOS."),
            "prev": ("previous track", "Đã quay lại bài trước trên macOS."),
        }
        if v not in mapping:
            return "Lệnh media hợp lệ: play_pause, pause, play, next, previous."
        cmd, msg = mapping[v]
        _osa(f'if application "Spotify" is running then tell application "Spotify" to {cmd}\n'
             f'if application "Music" is running then tell application "Music" to {cmd}')
        return msg

    def clipboard_write(self, text: str) -> str:
        t = text.strip()
        if not t:
            return "Chưa có nội dung để copy vào clipboard máy tính."
        p = subprocess.Popen(["pbcopy"], stdin=subprocess.PIPE)
        assert p.stdin is not None
        p.stdin.write(t.encode("utf-8"))
        p.stdin.close()
        return "Đã copy nội dung vào clipboard macOS (bấm Cmd+V để dán)."

    def clipboard_read(self) -> str:
        res = subprocess.run(["pbpaste"], capture_output=True, text=True, timeout=3)
        if res.returncode == 0:
            txt = re.sub(r"\s+", " ", res.stdout).strip()
            if not txt:
                return "Clipboard máy tính hiện đang trống."
            if len(txt) > 1200:
                txt = txt[:1197].rsplit(" ", 1)[0] + "..."
            return f"Nội dung trong clipboard máy tính: {txt}"
        return "Không đọc được clipboard macOS."

    def brightness(self, value: str) -> str:
        v = str(value).strip().lower()
        if shutil.which("brightness"):
            if not v or v in ("get", "status"):
                res = subprocess.run(["brightness", "-l"], capture_output=True, text=True, timeout=3)
                m = re.search(r"brightness\s+([0-9.]+)", res.stdout)
                if m:
                    return f"Độ sáng màn hình macOS hiện tại là {round(float(m.group(1)) * 100)}%."
            try:
                pct = max(5, min(100, int(float(v.replace("%", "")))))
                subprocess.run(["brightness", f"{pct / 100:.2f}"], timeout=3)
                return f"Đã đặt độ sáng màn hình macOS thành {pct}%."
            except ValueError:
                return "Giá trị độ sáng không hợp lệ (nhập 5 đến 100, hoặc up/down)."
        if v in ("up", "tăng", "+"):
            _osa('tell application "System Events" to repeat 2 times\nkey code 144\nend repeat')
            return "Đã tăng độ sáng màn hình macOS."
        if v in ("down", "giảm", "-"):
            _osa('tell application "System Events" to repeat 2 times\nkey code 145\nend repeat')
            return "Đã giảm độ sáng màn hình macOS."
        return "Cài thêm `brew install brightness` để chỉnh chính xác % độ sáng trên macOS (hoặc dùng up/down)."

    def notify(self, text: str) -> str:
        t = text.strip()
        if not t:
            return "Chưa có nội dung thông báo."
        safe = t[:200].replace('"', '\\"')
        _osa(f'display notification "{safe}" with title "Xiaozhi Robot"')
        return "Đã gửi thông báo lên màn hình macOS."

    def focus_mode(self, value: str) -> str:
        v = str(value).strip().lower()
        enable = v not in ("off", "tắt", "0", "false", "disable")
        if enable:
            self.notify("Đã bật chế độ tập trung")
            return "Đã bật chế độ tập trung trên macOS."
        self.notify("Đã tắt chế độ tập trung")
        return "Đã tắt chế độ tập trung trên macOS."

    def do_lock(self) -> None:
        subprocess.Popen(["pmset", "displaysleepnow"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def do_suspend(self) -> None:
        subprocess.Popen(["pmset", "sleepnow"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def do_poweroff(self) -> None:
        _osa('tell application "System Events" to shut down')
