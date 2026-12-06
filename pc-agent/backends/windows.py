"""Windows 10/11 backend (zero external pip dependencies)."""

from __future__ import annotations

import ctypes
import os
import re
import subprocess

from .base import BaseBackend

WIN_APPS: dict[str, list[str]] = {
    "chrome": ["cmd", "/c", "start", "", "chrome"],
    "google chrome": ["cmd", "/c", "start", "", "chrome"],
    "edge": ["cmd", "/c", "start", "", "msedge"],
    "trình duyệt": ["cmd", "/c", "start", "", "msedge"],
    "browser": ["cmd", "/c", "start", "", "msedge"],
    "firefox": ["cmd", "/c", "start", "", "firefox"],
    "code": ["cmd", "/c", "start", "", "code"],
    "vscode": ["cmd", "/c", "start", "", "code"],
    "vs code": ["cmd", "/c", "start", "", "code"],
    "terminal": ["cmd", "/c", "start", "", "wt"],
    "notepad": ["notepad.exe"],
    "calculator": ["calc.exe"],
    "files": ["explorer.exe"],
    "thư mục": ["explorer.exe"],
    "settings": ["cmd", "/c", "start", "", "ms-settings:"],
    "cài đặt": ["cmd", "/c", "start", "", "ms-settings:"],
}

WIN_CLOSEABLE: dict[str, tuple[str, ...]] = {
    "chrome": ("chrome.exe",),
    "google chrome": ("chrome.exe",),
    "edge": ("msedge.exe",),
    "trình duyệt": ("chrome.exe", "msedge.exe", "firefox.exe"),
    "firefox": ("firefox.exe",),
    "code": ("Code.exe",),
    "vscode": ("Code.exe",),
    "vlc": ("vlc.exe",),
    "spotify": ("Spotify.exe",),
    "notepad": ("notepad.exe",),
}

# Windows Virtual-Key codes for volume & media
_VK_VOLUME_MUTE = 0xAD
_VK_VOLUME_DOWN = 0xAE
_VK_VOLUME_UP = 0xAF
_VK_MEDIA_NEXT = 0xB0
_VK_MEDIA_PREV = 0xB1
_VK_MEDIA_PLAY_PAUSE = 0xB3


def _ps(script: str, timeout: int = 5) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True, text=True, timeout=timeout,
    )


def _send_vk(vk_code: int, times: int = 1) -> None:
    user32 = getattr(ctypes, "windll", None)
    if user32 is None:
        return
    u32 = user32.user32
    for _ in range(times):
        u32.keybd_event(vk_code, 0, 0, 0)
        u32.keybd_event(vk_code, 0, 2, 0)


class WindowsBackend(BaseBackend):
    os_name = "Windows"

    def status(self) -> str:
        script = (
            "$os = Get-CimInstance Win32_OperatingSystem; "
            "$tot = [math]::Round($os.TotalVisibleMemorySize/1MB,1); "
            "$used = [math]::Round(($os.TotalVisibleMemorySize - $os.FreePhysicalMemory)/1MB,1); "
            "$bat = Get-CimInstance Win32_Battery | Select-Object -First 1; "
            "$btxt = if ($bat) { \", Pin $($bat.EstimatedChargeRemaining)%\" } else { '' }; "
            "Write-Output \"RAM $used/$tot GB$btxt\""
        )
        try:
            res = _ps(script, timeout=6)
            info = res.stdout.strip() if res.returncode == 0 else "đang hoạt động"
        except Exception:
            info = "đang hoạt động"
        return f"Trạng thái máy tính Windows ({self.pc_name}): {info}."

    def open_url(self, url: str) -> None:
        if hasattr(os, "startfile"):
            os.startfile(url)  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["cmd", "/c", "start", "", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def launch_app(self, app_key: str, raw_name: str) -> str:
        if app_key in WIN_APPS:
            subprocess.Popen(WIN_APPS[app_key], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return f"Đã mở {raw_name} trên máy tính Windows."
        return f"Chưa hỗ trợ mở '{raw_name}'. Sẵn có: Chrome, Edge, Firefox, VS Code, Terminal, Notepad, Files, Settings, YouTube, Gmail."

    def close_app(self, target: str) -> str:
        t = target.strip().lower()
        if not t:
            return "Chưa có tên ứng dụng cần đóng."
        if t not in WIN_CLOSEABLE:
            return f"Chỉ hỗ trợ đóng an toàn: {', '.join(sorted(set(WIN_CLOSEABLE.keys())))}."
        closed = False
        for exe in WIN_CLOSEABLE[t]:
            res = subprocess.run(["taskkill", "/IM", exe, "/F"], capture_output=True, text=True, timeout=4)
            if res.returncode == 0:
                closed = True
        return f"Đã đóng {target} trên máy tính." if closed else f"Không thấy {target} đang chạy trên máy tính."

    def volume(self, value: str) -> str:
        v = str(value).strip().lower()
        if v in ("mute", "tắt tiếng", "im lặng", "unmute", "bật tiếng"):
            _send_vk(_VK_VOLUME_MUTE, 1)
            return "Đã bật/tắt tiếng loa máy tính Windows."
        if v in ("up", "tăng", "+"):
            _send_vk(_VK_VOLUME_UP, 5)
            return "Đã tăng âm lượng máy tính Windows thêm 10%."
        if v in ("down", "giảm", "-"):
            _send_vk(_VK_VOLUME_DOWN, 5)
            return "Đã giảm âm lượng máy tính Windows 10%."
        try:
            pct = max(0, min(100, int(float(v.replace("%", "")))))
            _send_vk(_VK_VOLUME_DOWN, 50)
            _send_vk(_VK_VOLUME_UP, pct // 2)
            return f"Đã đặt âm lượng máy tính Windows khoảng {pct}%."
        except ValueError:
            return "Giá trị âm lượng không hợp lệ (nhập 0 đến 100, hoặc mute/up/down)."

    def media(self, value: str) -> str:
        v = str(value).strip().lower()
        mapping = {
            "play_pause": (_VK_MEDIA_PLAY_PAUSE, "Đã chuyển phát/tạm dừng media trên máy tính."),
            "pause": (_VK_MEDIA_PLAY_PAUSE, "Đã tạm dừng media trên máy tính."),
            "play": (_VK_MEDIA_PLAY_PAUSE, "Đã phát tiếp media trên máy tính."),
            "resume": (_VK_MEDIA_PLAY_PAUSE, "Đã phát tiếp media trên máy tính."),
            "next": (_VK_MEDIA_NEXT, "Đã chuyển bài tiếp theo trên máy tính."),
            "previous": (_VK_MEDIA_PREV, "Đã quay lại bài trước trên máy tính."),
            "prev": (_VK_MEDIA_PREV, "Đã quay lại bài trước trên máy tính."),
        }
        if v not in mapping:
            return "Lệnh media hợp lệ: play_pause, pause, play, next, previous."
        vk, msg = mapping[v]
        _send_vk(vk, 1)
        return msg

    def clipboard_write(self, text: str) -> str:
        t = text.strip()
        if not t:
            return "Chưa có nội dung để copy vào clipboard máy tính."
        safe = t.replace("'", "''")
        res = _ps(f"Set-Clipboard -Value '{safe}'", timeout=4)
        if res.returncode == 0:
            return "Đã copy nội dung vào clipboard máy tính Windows (bấm Ctrl+V để dán)."
        return "Không ghi được vào clipboard Windows."

    def clipboard_read(self) -> str:
        res = _ps("Get-Clipboard -Raw", timeout=4)
        if res.returncode == 0:
            txt = re.sub(r"\s+", " ", res.stdout).strip()
            if not txt:
                return "Clipboard máy tính hiện đang trống."
            if len(txt) > 1200:
                txt = txt[:1197].rsplit(" ", 1)[0] + "..."
            return f"Nội dung trong clipboard máy tính: {txt}"
        return "Không đọc được clipboard máy tính Windows."

    def brightness(self, value: str) -> str:
        v = str(value).strip().lower()
        if not v or v in ("get", "status"):
            res = _ps("(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness).CurrentBrightness", timeout=4)
            if res.returncode == 0 and res.stdout.strip().isdigit():
                return f"Độ sáng màn hình máy tính hiện tại là {res.stdout.strip()}%."
            return "Không đọc được độ sáng màn hình (màn hình rời không hỗ trợ WMI)."
        if v in ("up", "tăng", "+"):
            _ps("$b = (Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness).CurrentBrightness; "
                "$n = [math]::Min(100, $b + 15); "
                "(Get-WmiObject -Namespace root/WMI -Class WmiMonitorBrightnessMethods).WmiSetBrightness(1, $n)", timeout=4)
            return "Đã tăng độ sáng màn hình máy tính thêm 15%."
        if v in ("down", "giảm", "-"):
            _ps("$b = (Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness).CurrentBrightness; "
                "$n = [math]::Max(5, $b - 15); "
                "(Get-WmiObject -Namespace root/WMI -Class WmiMonitorBrightnessMethods).WmiSetBrightness(1, $n)", timeout=4)
            return "Đã giảm độ sáng màn hình máy tính 15%."
        try:
            pct = max(5, min(100, int(float(v.replace("%", "")))))
            _ps(f"(Get-WmiObject -Namespace root/WMI -Class WmiMonitorBrightnessMethods).WmiSetBrightness(1, {pct})", timeout=4)
            return f"Đã đặt độ sáng màn hình máy tính thành {pct}%."
        except ValueError:
            return "Giá trị độ sáng không hợp lệ (nhập 5 đến 100, hoặc up/down)."

    def notify(self, text: str) -> str:
        t = text.strip()
        if not t:
            return "Chưa có nội dung thông báo."
        safe = t[:200].replace("'", "''")
        script = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "$n = New-Object System.Windows.Forms.NotifyIcon; "
            "$n.Icon = [System.Drawing.SystemIcons]::Information; "
            "$n.Visible = $true; "
            f"$n.ShowBalloonTip(4000, 'Xiaozhi Robot', '{safe}', [System.Windows.Forms.ToolTipIcon]::Info)"
        )
        subprocess.Popen(["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", script],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return "Đã gửi thông báo lên màn hình máy tính Windows."

    def focus_mode(self, value: str) -> str:
        v = str(value).strip().lower()
        enable = v not in ("off", "tắt", "0", "false", "disable")
        if enable:
            self.brightness("45")
            return "Đã bật chế độ tập trung trên Windows (hạ độ sáng dịu 45%)."
        self.brightness("75")
        return "Đã tắt chế độ tập trung trên Windows."

    def do_lock(self) -> None:
        subprocess.Popen(["rundll32.exe", "user32.dll,LockWorkStation"])

    def do_suspend(self) -> None:
        subprocess.Popen(["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"])

    def do_poweroff(self) -> None:
        subprocess.Popen(["shutdown", "/s", "/t", "0"])
