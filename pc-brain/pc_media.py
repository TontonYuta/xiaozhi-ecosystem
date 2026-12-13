"""Cross-platform PC speaker playback & system volume controller for Xiaozhi PC Brain."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import threading
import time
from typing import Any

_LOCK = threading.Lock()
_PLAYER_PROC: subprocess.Popen | None = None
_STATE: dict[str, Any] = {
    "title": "",
    "artist": "",
    "url": "",
    "duration_ms": 0,
    "started_at": 0.0,
    "volume": 65,
    "brightness": 70,
}


def _run_quiet(cmd: list[str], timeout: float = 2.5) -> tuple[int, str]:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, (r.stdout or "").strip()
    except Exception:
        return 1, ""


def get_system_volume() -> int:
    """Read current OS speaker volume (0..100) across Linux, macOS, and Windows."""
    if sys.platform.startswith("linux"):
        if shutil.which("wpctl"):
            rc, out = _run_quiet(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"])
            m = re.search(r"([0-9]+(?:\.[0-9]+)?)", out)
            if rc == 0 and m:
                return max(0, min(100, int(round(float(m.group(1)) * 100))))
        if shutil.which("pactl"):
            rc, out = _run_quiet(["pactl", "get-sink-volume", "@DEFAULT_SINK@"])
            m = re.search(r"(\d+)%", out)
            if rc == 0 and m:
                return max(0, min(100, int(m.group(1))))
        if shutil.which("amixer"):
            rc, out = _run_quiet(["amixer", "get", "Master"])
            m = re.search(r"\[(\d+)%\]", out)
            if rc == 0 and m:
                return max(0, min(100, int(m.group(1))))
    elif sys.platform == "darwin" and shutil.which("osascript"):
        rc, out = _run_quiet(["osascript", "-e", "output volume of (get volume settings)"])
        if rc == 0 and out.isdigit():
            return max(0, min(100, int(out)))
    elif os.name == "nt":
        ps = (
            "Add-Type -TypeDefinition '"
            "using System.Runtime.InteropServices;"
            "[Guid(\"5CDF2C82-841E-4546-9722-0CF74078229A\"),InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]"
            "interface IAudioEndpointVolume{int f();int g();int h();int i();int SetMasterVolumeLevelScalar(float v,System.Guid g);"
            "int j();int GetMasterVolumeLevelScalar(out float v);}"
            "[Guid(\"D666063F-1587-4E43-81F1-B948E807363F\"),InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]"
            "interface IMMDevice{int Activate(ref System.Guid id,int cls,System.IntPtr p,[MarshalAs(UnmanagedType.IUnknown)] out object o);}"
            "[Guid(\"A95664D2-9614-4F35-A746-DE8DB63617E6\"),InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]"
            "interface IMMDeviceEnumerator{int f();int GetDefaultAudioEndpoint(int df,int r,out IMMDevice d);}"
            "[ComImport,Guid(\"BCDE0395-E52F-467C-8E3D-C4579291692E\")]class MMDE{}"
            "';$e=(New-Object MMDE) -as [IMMDeviceEnumerator];$d=$null;$e.GetDefaultAudioEndpoint(0,1,[ref]$d)|Out-Null;"
            "$g=[Guid]'5CDF2C82-841E-4546-9722-0CF74078229A';$o=$null;$d.Activate([ref]$g,23,[IntPtr]::Zero,[ref]$o)|Out-Null;"
            "$v=0.0;[void]([IAudioEndpointVolume]$o).GetMasterVolumeLevelScalar([ref]$v);[int]($v*100)"
        )
        rc, out = _run_quiet(["powershell", "-NoProfile", "-Command", ps], timeout=3.5)
        if rc == 0 and out.isdigit():
            return max(0, min(100, int(out)))
    with _LOCK:
        return int(_STATE["volume"])


def set_system_volume(level: int) -> dict[str, Any]:
    """Set OS speaker volume (0..100) across Linux, macOS, and Windows."""
    vol = max(0, min(100, int(level)))
    ok = False
    if sys.platform.startswith("linux"):
        if shutil.which("wpctl"):
            rc, _ = _run_quiet(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", f"{vol / 100.0:.2f}"])
            ok = rc == 0
        if not ok and shutil.which("pactl"):
            rc, _ = _run_quiet(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{vol}%"])
            ok = rc == 0
        if not ok and shutil.which("amixer"):
            rc, _ = _run_quiet(["amixer", "-q", "sset", "Master", f"{vol}%"])
            ok = rc == 0
    elif sys.platform == "darwin" and shutil.which("osascript"):
        rc, _ = _run_quiet(["osascript", "-e", f"set volume output volume {vol}"])
        ok = rc == 0
    elif os.name == "nt":
        if shutil.which("nircmd"):
            rc, _ = _run_quiet(["nircmd", "setsysvolume", str(int(vol * 655.35))])
            ok = rc == 0
        else:
            ps = (
                "Add-Type -TypeDefinition '"
                "using System.Runtime.InteropServices;"
                "[Guid(\"5CDF2C82-841E-4546-9722-0CF74078229A\"),InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]"
                "interface IAudioEndpointVolume{int f();int g();int h();int i();int SetMasterVolumeLevelScalar(float v,System.Guid g);}"
                "[Guid(\"D666063F-1587-4E43-81F1-B948E807363F\"),InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]"
                "interface IMMDevice{int Activate(ref System.Guid id,int cls,System.IntPtr p,[MarshalAs(UnmanagedType.IUnknown)] out object o);}"
                "[Guid(\"A95664D2-9614-4F35-A746-DE8DB63617E6\"),InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]"
                "interface IMMDeviceEnumerator{int f();int GetDefaultAudioEndpoint(int df,int r,out IMMDevice d);}"
                "[ComImport,Guid(\"BCDE0395-E52F-467C-8E3D-C4579291692E\")]class MMDE{}"
                "';$e=(New-Object MMDE) -as [IMMDeviceEnumerator];$d=$null;$e.GetDefaultAudioEndpoint(0,1,[ref]$d)|Out-Null;"
                "$g=[Guid]'5CDF2C82-841E-4546-9722-0CF74078229A';$o=$null;$d.Activate([ref]$g,23,[IntPtr]::Zero,[ref]$o)|Out-Null;"
                f"[void]([IAudioEndpointVolume]$o).SetMasterVolumeLevelScalar({vol / 100.0:.3f},[Guid]::Empty)"
            )
            rc, _ = _run_quiet(["powershell", "-NoProfile", "-Command", ps], timeout=3.5)
            ok = rc == 0

    with _LOCK:
        _STATE["volume"] = vol
    return {"ok": True, "success": True, "volume": vol, "os_applied": ok, "message": f"Âm lượng PC: {vol}%"}


def get_system_brightness() -> int:
    """Read current screen brightness (0..100) across Linux, macOS, and Windows."""
    if sys.platform.startswith("linux"):
        if shutil.which("brightnessctl"):
            rc, out = _run_quiet(["brightnessctl", "-m"])
            m = re.search(r",(\d+)%", out)
            if rc == 0 and m:
                return max(0, min(100, int(m.group(1))))
        try:
            bl_root = "/sys/class/backlight"
            if os.path.isdir(bl_root):
                for entry in os.listdir(bl_root):
                    cur_p = os.path.join(bl_root, entry, "brightness")
                    max_p = os.path.join(bl_root, entry, "max_brightness")
                    if os.path.isfile(cur_p) and os.path.isfile(max_p):
                        with open(cur_p) as f1, open(max_p) as f2:
                            cur_v, max_v = int(f1.read().strip()), int(f2.read().strip())
                        if max_v > 0:
                            return max(0, min(100, int(round((cur_v * 100) / max_v))))
        except Exception:
            pass
    elif os.name == "nt":
        ps = "(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness | Select-Object -First 1).CurrentBrightness"
        rc, out = _run_quiet(["powershell", "-NoProfile", "-Command", ps], timeout=3.0)
        if rc == 0 and out.isdigit():
            return max(0, min(100, int(out)))
    with _LOCK:
        return int(_STATE["brightness"])


def set_system_brightness(level: int) -> dict[str, Any]:
    """Set screen brightness (1..100) across Linux, macOS, and Windows."""
    pct = max(1, min(100, int(level)))
    ok = False
    if sys.platform.startswith("linux"):
        if shutil.which("brightnessctl"):
            rc, _ = _run_quiet(["brightnessctl", "-q", "set", f"{pct}%"])
            ok = rc == 0
        if not ok:
            try:
                bl_root = "/sys/class/backlight"
                if os.path.isdir(bl_root):
                    for entry in os.listdir(bl_root):
                        cur_p = os.path.join(bl_root, entry, "brightness")
                        max_p = os.path.join(bl_root, entry, "max_brightness")
                        if os.path.isfile(cur_p) and os.path.isfile(max_p):
                            with open(max_p) as fm:
                                max_v = int(fm.read().strip())
                            target = max(1, int(round((max_v * pct) / 100.0)))
                            with open(cur_p, "w") as fc:
                                fc.write(str(target))
                            ok = True
                            break
            except Exception:
                pass
        if not ok and shutil.which("gdbus"):
            rc, _ = _run_quiet([
                "gdbus", "call", "--session",
                "--dest", "org.gnome.SettingsDaemon.Power",
                "--object-path", "/org/gnome/SettingsDaemon/Power",
                "--method", "org.freedesktop.DBus.Properties.Set",
                "org.gnome.SettingsDaemon.Power.Screen", "Brightness",
                f"<int32 {pct}>",
            ])
            ok = rc == 0
        if not ok and shutil.which("xrandr") and os.environ.get("DISPLAY"):
            rc, out = _run_quiet(["xrandr", "--query"])
            if rc == 0:
                for line in out.splitlines():
                    if " connected" in line:
                        disp = line.split()[0]
                        _run_quiet(["xrandr", "--output", disp, "--brightness", f"{max(0.2, pct / 100.0):.2f}"])
                        ok = True
    elif sys.platform == "darwin" and shutil.which("brightness"):
        rc, _ = _run_quiet(["brightness", f"{pct / 100.0:.2f}"])
        ok = rc == 0
    elif os.name == "nt":
        ps = f"(Get-WmiObject -Namespace root/WMI -Class WmiMonitorBrightnessMethods).WmiSetBrightness(1, {pct})"
        rc, _ = _run_quiet(["powershell", "-NoProfile", "-Command", ps], timeout=3.0)
        ok = rc == 0

    with _LOCK:
        _STATE["brightness"] = pct
    return {"ok": True, "success": True, "brightness": pct, "os_applied": ok, "message": f"Độ sáng PC: {pct}%"}


def toggle_mute() -> dict[str, Any]:
    ok = False
    if sys.platform.startswith("linux"):
        if shutil.which("wpctl"):
            rc, _ = _run_quiet(["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "toggle"])
            ok = rc == 0
        elif shutil.which("pactl"):
            rc, _ = _run_quiet(["pactl", "set-sink-mute", "@DEFAULT_SINK@", "toggle"])
            ok = rc == 0
        elif shutil.which("amixer"):
            rc, _ = _run_quiet(["amixer", "-q", "sset", "Master", "toggle"])
            ok = rc == 0
    elif os.name == "nt":
        ps = "(New-Object -ComObject WScript.Shell).SendKeys([char]173)"
        rc, _ = _run_quiet(["powershell", "-NoProfile", "-Command", ps], timeout=2.5)
        ok = rc == 0
    elif sys.platform == "darwin" and shutil.which("osascript"):
        rc, _ = _run_quiet(["osascript", "-e", "set volume output muted not (output muted of (get volume settings))"])
        ok = rc == 0
    return {"ok": ok, "success": ok, "message": "Đã bật/tắt tiếng PC" if ok else "Không hỗ trợ tắt tiếng trên máy này"}


def media_key(action: str) -> dict[str, Any]:
    act_map = {
        "media_play_pause": ("play-pause", 179),
        "media_next": ("next", 176),
        "media_prev": ("previous", 177),
    }
    if action not in act_map:
        return {"ok": False, "success": False, "error": f"Lệnh media không hợp lệ: {action}"}
    p_cmd, vk = act_map[action]
    ok = False
    if sys.platform.startswith("linux") and shutil.which("playerctl"):
        rc, _ = _run_quiet(["playerctl", p_cmd])
        ok = rc == 0
    elif os.name == "nt":
        ps = f"(New-Object -ComObject WScript.Shell).SendKeys([char]{vk})"
        rc, _ = _run_quiet(["powershell", "-NoProfile", "-Command", ps], timeout=2.5)
        ok = rc == 0
    return {"ok": ok, "success": ok, "message": f"Đã gửi phím media ({p_cmd})" if ok else "Cần cài playerctl trên Linux để điều khiển media"}


def open_url(url: str) -> dict[str, Any]:
    u = str(url or "").strip()
    if not u:
        return {"ok": False, "success": False, "error": "Thiếu đường dẫn URL"}
    if not u.startswith(("http://", "https://")):
        u = "https://" + u
    try:
        if sys.platform.startswith("linux"):
            subprocess.Popen(["xdg-open", u], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif sys.platform == "darwin":
            subprocess.Popen(["open", u], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif os.name == "nt":
            os.startfile(u)  # type: ignore[attr-defined]
        return {"ok": True, "success": True, "message": f"Đã mở trên trình duyệt PC: {u}"}
    except Exception as exc:
        return {"ok": False, "success": False, "error": str(exc)}


def speak_text(text: str, tts_mod: Any = None) -> dict[str, Any]:
    msg = str(text or "").strip()
    if not msg:
        return {"ok": False, "success": False, "error": "Thiếu nội dung cần đọc"}
    if tts_mod is None:
        import tts_engine as tts_mod  # type: ignore
    ok, data = tts_mod.synthesize_wav(msg, voice="Hải Đăng")
    if not ok or not isinstance(data, (bytes, bytearray)):
        return {"ok": False, "success": False, "error": str(data)}

    def _play_tmp() -> None:
        import tempfile
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
            tf.write(data)
            p = tf.name
        try:
            cmd = _build_player_cmd(p)
            if cmd:
                subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
        finally:
            try:
                os.unlink(p)
            except OSError:
                pass

    threading.Thread(target=_play_tmp, daemon=True).start()
    return {"ok": True, "success": True, "message": f"PC đang đọc: {msg[:40]}"}


def pc_power_action(action: str) -> dict[str, Any]:
    try:
        if action == "lock":
            if sys.platform.startswith("linux"):
                if shutil.which("loginctl"):
                    subprocess.Popen(["loginctl", "lock-session"])
                elif shutil.which("xdg-screensaver"):
                    subprocess.Popen(["xdg-screensaver", "lock"])
            elif os.name == "nt":
                subprocess.Popen(["rundll32.exe", "user32.dll,LockWorkStation"])
            elif sys.platform == "darwin":
                subprocess.Popen(["pmset", "displaysleepnow"])
            return {"ok": True, "success": True, "message": "Đã khóa màn hình PC"}
        if action == "sleep":
            if sys.platform.startswith("linux"):
                subprocess.Popen(["systemctl", "suspend"])
            elif os.name == "nt":
                subprocess.Popen(["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"])
            elif sys.platform == "darwin":
                subprocess.Popen(["pmset", "sleepnow"])
            return {"ok": True, "success": True, "message": "PC đang chuyển sang chế độ ngủ"}
        if action == "shutdown":
            if sys.platform.startswith("linux"):
                subprocess.Popen(["systemctl", "poweroff"])
            elif os.name == "nt":
                subprocess.Popen(["shutdown", "/s", "/t", "5"])
            return {"ok": True, "success": True, "message": "PC đang chuẩn bị tắt máy"}
    except Exception as exc:
        return {"ok": False, "success": False, "error": str(exc)}
    return {"ok": False, "success": False, "error": f"Lệnh không hợp lệ: {action}"}


def _stop_player_locked() -> None:
    global _PLAYER_PROC
    if _PLAYER_PROC is not None:
        try:
            _PLAYER_PROC.terminate()
            _PLAYER_PROC.wait(timeout=1.5)
        except Exception:
            try:
                _PLAYER_PROC.kill()
            except Exception:
                pass
        _PLAYER_PROC = None
    _STATE["title"] = ""
    _STATE["artist"] = ""
    _STATE["url"] = ""
    _STATE["duration_ms"] = 0
    _STATE["started_at"] = 0.0


def stop_media() -> dict[str, Any]:
    with _LOCK:
        _stop_player_locked()
    return {"ok": True, "success": True, "message": "Đã dừng phát nhạc trên PC"}


def _build_player_cmd(url: str) -> list[str] | None:
    if shutil.which("ffplay"):
        return ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", url]
    if shutil.which("mpv"):
        return ["mpv", "--no-video", "--really-quiet", url]
    if shutil.which("cvlc"):
        return ["cvlc", "--intf", "dummy", "--play-and-exit", "--quiet", url]
    return None


def play_music(url: str, title: str = "", artist: str = "", duration_ms: int = 0) -> dict[str, Any]:
    global _PLAYER_PROC
    cmd = _build_player_cmd(url)
    if not cmd:
        return {"ok": False, "success": False, "error": "Máy tính chưa cài ffplay, mpv hoặc vlc để phát âm thanh"}
    with _LOCK:
        _stop_player_locked()
        _PLAYER_PROC = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        _STATE["title"] = title or "Nhạc PC"
        _STATE["artist"] = artist or "YouTube"
        _STATE["url"] = url
        _STATE["duration_ms"] = max(0, int(duration_ms or 0))
        _STATE["started_at"] = time.time()
    return {"ok": True, "success": True, "message": f"Đang phát trên PC: {_STATE['title']}"}


def get_status(pc_name: str = "PC Desktop", ip: str = "") -> dict[str, Any]:
    with _LOCK:
        playing = _PLAYER_PROC is not None and _PLAYER_PROC.poll() is None
        if not playing and _PLAYER_PROC is not None:
            _stop_player_locked()
        pos_ms = int((time.time() - _STATE["started_at"]) * 1000) if playing and _STATE["started_at"] > 0 else 0
        dur_ms = int(_STATE["duration_ms"] or 0) if playing else 0
        if dur_ms > 0 and pos_ms > dur_ms:
            pos_ms = dur_ms
        title = _STATE["title"] if playing else ""
        artist = _STATE["artist"] if playing else ""
    vol = get_system_volume()
    bright = get_system_brightness()
    return {
        "state": 3,
        "state_label": "Đang phát" if playing else "Sẵn sàng",
        "ip": ip,
        "name": pc_name,
        "board_name": pc_name,
        "screen_type": "pc",
        "display_type": "pc",
        "type": "pc",
        "screen_width": 0,
        "screen_height": 0,
        "battery_supported": False,
        "battery_level": -1,
        "battery_charging": False,
        "volume": vol,
        "brightness": bright,
        "is_playing": playing,
        "song_title": title,
        "song_artist": artist,
        "song_position_ms": pos_ms,
        "song_duration_ms": dur_ms,
    }
