"""Non-blocking background process manager for Xiaozhi OLED video / audio streaming.

Never hardcodes song names or volume — always uses the user's dynamic query
and preserves whatever volume the user configured by voice or app.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading

_LOCK = threading.Lock()
_ACTIVE_PROC: subprocess.Popen | None = None
_SCRIPT_PATH = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "yt_oled_stream.py"))


def _terminate_locked() -> bool:
    global _ACTIVE_PROC
    if _ACTIVE_PROC is None or _ACTIVE_PROC.poll() is not None:
        _ACTIVE_PROC = None
        return False
    try:
        _ACTIVE_PROC.send_signal(signal.SIGTERM)
        _ACTIVE_PROC.wait(timeout=3)
    except Exception:
        try:
            _ACTIVE_PROC.kill()
        except Exception:
            pass
    _ACTIVE_PROC = None
    return True


def start_oled_stream(query: str, mode: str = "sync") -> str:
    """Start streaming a user-requested YouTube query/URL in background without touching volume."""
    global _ACTIVE_PROC
    q = (query or "").strip()
    if not q:
        return "Thiếu tên video hoặc link YouTube cần chiếu."

    m = (mode or "sync").strip().lower()
    if m not in ("video", "audio", "sync"):
        m = "sync"

    with _LOCK:
        _terminate_locked()
        cmd = [sys.executable, _SCRIPT_PATH, q, "--mode", m]
        _ACTIVE_PROC = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )

    mode_label = {"video": "chỉ hình OLED", "audio": "chỉ tiếng loa robot", "sync": "hình OLED kèm tiếng"}[m]
    return f"Đã bắt đầu phát '{q}' ({mode_label}, giữ nguyên âm lượng hiện tại của robot)."


def stop_oled_stream() -> str:
    """Stop any active OLED video/audio stream and restore the robot face."""
    with _LOCK:
        stopped = _terminate_locked()
    if stopped:
        return "Đã dừng chiếu video và khôi phục màn hình robot."
    return "Hiện không có video nào đang chiếu trên màn hình robot."
