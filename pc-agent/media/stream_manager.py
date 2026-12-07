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
import time

from media.yt_resolver import CACHE_DIR

_LOCK = threading.Lock()
_ACTIVE_PROC: subprocess.Popen | None = None
_SCRIPT_PATH = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "yt_oled_stream.py"))
MAX_CACHE_BYTES = 300 * 1024 * 1024  # 300 MB LRU cap


def _default_meta() -> dict:
    return {
        "active": False,
        "title": "",
        "mode": "sync",
        "invert": False,
        "contrast": 1.35,
        "started_at": 0.0,
        "source": "pc",
    }


_STREAM_META: dict = _default_meta()


def cleanup_cache(cache_dir: str | None = None, max_bytes: int = MAX_CACHE_BYTES) -> int:
    """Evict oldest files in CACHE_DIR until total size is <= max_bytes. Returns deleted file count."""
    target_dir = cache_dir or CACHE_DIR
    if not os.path.isdir(target_dir):
        return 0

    entries: list[tuple[float, int, str]] = []
    total = 0
    try:
        for name in os.listdir(target_dir):
            path = os.path.join(target_dir, name)
            try:
                st = os.stat(path)
            except OSError:
                continue
            if not os.path.isfile(path):
                continue
            entries.append((st.st_mtime, st.st_size, path))
            total += st.st_size
    except OSError:
        return 0

    if total <= max_bytes:
        return 0

    entries.sort(key=lambda item: item[0])
    deleted = 0
    for _mtime, size, path in entries:
        if total <= max_bytes:
            break
        try:
            os.remove(path)
            total -= size
            deleted += 1
        except OSError:
            continue
    return deleted


def _terminate_locked() -> bool:
    global _ACTIVE_PROC, _STREAM_META
    if _ACTIVE_PROC is None or _ACTIVE_PROC.poll() is not None:
        _ACTIVE_PROC = None
        _STREAM_META = _default_meta()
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
    _STREAM_META = _default_meta()
    return True


def get_oled_stream_status() -> dict:
    """Return current OLED stream status dict, auto-detecting exited processes."""
    global _ACTIVE_PROC, _STREAM_META
    with _LOCK:
        if _ACTIVE_PROC is None or _ACTIVE_PROC.poll() is not None:
            _ACTIVE_PROC = None
            _STREAM_META = _default_meta()
        return dict(_STREAM_META)


def start_oled_stream(
    query: str,
    mode: str = "sync",
    invert: bool = False,
    contrast: float = 1.35,
) -> str:
    """Start streaming a user-requested YouTube query/URL in background without touching volume."""
    global _ACTIVE_PROC, _STREAM_META
    q = (query or "").strip()
    if not q:
        return "Thiếu tên video hoặc link YouTube cần chiếu."

    m = (mode or "sync").strip().lower()
    if m not in ("video", "audio", "sync"):
        m = "sync"

    inv = bool(invert)
    try:
        c = float(contrast)
    except (TypeError, ValueError):
        c = 1.35
    c = max(0.2, min(3.0, c))

    cleanup_cache()

    with _LOCK:
        _terminate_locked()
        cmd = [sys.executable, _SCRIPT_PATH, q, "--mode", m, "--contrast", f"{c:.2f}"]
        if inv:
            cmd.append("--invert")
        _ACTIVE_PROC = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        _STREAM_META = {
            "active": True,
            "title": q,
            "mode": m,
            "invert": inv,
            "contrast": c,
            "started_at": time.time(),
            "source": "pc",
        }

    mode_label = {"video": "chỉ hình OLED", "audio": "chỉ tiếng loa robot", "sync": "hình OLED kèm tiếng"}[m]
    return f"Đã bắt đầu phát '{q}' ({mode_label}, giữ nguyên âm lượng hiện tại của robot)."


def stop_oled_stream() -> str:
    """Stop any active OLED video/audio stream and restore the robot face."""
    with _LOCK:
        stopped = _terminate_locked()
    if stopped:
        return "Đã dừng chiếu video và khôi phục màn hình robot."
    return "Hiện không có video nào đang chiếu trên màn hình robot."
