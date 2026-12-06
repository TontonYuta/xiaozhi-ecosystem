"""Base backend and cross-platform shared logic for Xiaozhi PC Agent."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
from urllib.parse import quote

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


class BaseBackend:
    """Shared cross-OS actions; OS-specific subclasses implement hardware/desktop hooks."""

    os_name: str = "generic"

    def __init__(self, pc_name: str, home_dir: str) -> None:
        self.pc_name = pc_name
        self.home_dir = home_dir
        self._shutdown_lock = threading.Lock()
        self._shutdown_timer: threading.Timer | None = None

    # ---- Hooks to override in OS subclasses ----
    def status(self) -> str:
        return f"Trạng thái máy tính ({self.pc_name}): đang hoạt động."

    def open_url(self, url: str) -> None:
        raise NotImplementedError

    def open_path(self, path: str) -> None:
        self.open_url(path)

    def launch_app(self, app_key: str, raw_name: str) -> str:
        return f"Chưa hỗ trợ mở '{raw_name}' trên {self.os_name}."

    def close_app(self, target: str) -> str:
        return f"Chưa hỗ trợ đóng ứng dụng trên {self.os_name}."

    def volume(self, value: str) -> str:
        return f"Chưa hỗ trợ chỉnh âm lượng trên {self.os_name}."

    def media(self, value: str) -> str:
        return f"Chưa hỗ trợ điều khiển media trên {self.os_name}."

    def clipboard_write(self, text: str) -> str:
        return f"Chưa hỗ trợ ghi clipboard trên {self.os_name}."

    def clipboard_read(self) -> str:
        return f"Chưa hỗ trợ đọc clipboard trên {self.os_name}."

    def brightness(self, value: str) -> str:
        return f"Chưa hỗ trợ chỉnh độ sáng trên {self.os_name}."

    def notify(self, text: str) -> str:
        return f"Chưa hỗ trợ thông báo màn hình trên {self.os_name}."

    def focus_mode(self, value: str) -> str:
        return f"Chưa hỗ trợ chế độ tập trung trên {self.os_name}."

    def do_lock(self) -> None:
        raise NotImplementedError

    def do_suspend(self) -> None:
        raise NotImplementedError

    def do_poweroff(self) -> None:
        raise NotImplementedError

    # ---- Cross-platform shared actions ----
    def open_target(self, target: str) -> str:
        t = target.strip()
        if not t:
            return "Chưa có tên ứng dụng hoặc trang web cần mở."
        low = t.lower()

        if low in SHORTCUT_URLS:
            self.open_url(SHORTCUT_URLS[low])
            return f"Đã mở {low} trên máy tính."

        if re.match(r"^https?://", low):
            self.open_url(t)
            return "Đã mở trang web trên máy tính."

        if low.startswith("youtube "):
            q = t[8:].strip()
            self.open_url(f"https://www.youtube.com/results?search_query={quote(q)}")
            return f"Đã mở tìm kiếm YouTube '{q}' trên máy tính."

        return self.launch_app(low, t)

    def play_youtube(self, query: str) -> str:
        q = query.strip()
        if not q:
            return "Chưa có tên bài hát hoặc video YouTube cần mở."
        if re.match(r"^https?://(www\.|m\.)?(youtube\.com|youtu\.be)/", q, re.I):
            self.open_url(q)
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
                        self.open_url(f"https://www.youtube.com/watch?v={vid}")
                        return f"Đang mở phát '{title}' trên YouTube máy tính."
            except Exception:
                pass

        self.open_url(f"https://www.youtube.com/results?search_query={quote(q)}")
        return f"Đã mở tìm kiếm YouTube '{q}' trên máy tính."

    def web_search(self, query: str) -> str:
        q = query.strip()
        if not q:
            return "Chưa có từ khóa cần tìm trên trình duyệt."
        self.open_url(f"https://www.google.com/search?q={quote(q)}")
        return f"Đã mở tìm kiếm Google '{q}' trên máy tính."

    def search_files(self, keyword: str, limit: int = 5) -> list[str]:
        q = keyword.strip().lower()
        if not q:
            return []
        search_roots = [
            os.path.join(self.home_dir, d)
            for d in ("Desktop", "Documents", "Downloads", "Music", "Videos", "Pictures")
            if os.path.isdir(os.path.join(self.home_dir, d))
        ]
        hits: list[str] = []
        for root in search_roots:
            for dirpath, dirnames, filenames in os.walk(root):
                dirnames[:] = [
                    d for d in dirnames
                    if not d.startswith(".") and d not in ("node_modules", "__pycache__", ".git")
                ]
                for fn in filenames:
                    if q in fn.lower():
                        hits.append(os.path.join(dirpath, fn))
                        if len(hits) >= limit:
                            return hits
        return hits

    def find_file(self, keyword: str) -> str:
        if not keyword.strip():
            return "Chưa có từ khóa tên file cần tìm."
        hits = self.search_files(keyword, limit=5)
        if not hits:
            return f"Không tìm thấy tệp nào khớp với '{keyword}' trên máy tính."
        rels = [os.path.relpath(p, self.home_dir) for p in hits]
        return f"Tìm thấy {len(rels)} tệp trên máy tính: " + "; ".join(rels)

    def open_file(self, keyword: str) -> str:
        if not keyword.strip():
            return "Chưa có tên tệp cần mở."
        hits = self.search_files(keyword, limit=1)
        if not hits:
            return f"Không tìm thấy tệp nào khớp với '{keyword}' để mở."
        fpath = hits[0]
        self.open_path(fpath)
        return f"Đã mở tệp '{os.path.basename(fpath)}' trên máy tính."

    def power(self, target: str, value: str) -> str:
        t = target.strip().lower()
        if t in ("lock", "khóa", "khóa màn hình"):
            self.do_lock()
            return "Đã khóa màn hình máy tính."
        if t in ("suspend", "sleep", "ngủ"):
            threading.Timer(1.5, self.do_suspend).start()
            return "Máy tính sẽ chuyển sang chế độ ngủ ngay bây giờ."
        if t in ("cancel_shutdown", "hủy tắt máy"):
            with self._shutdown_lock:
                if self._shutdown_timer is not None:
                    self._shutdown_timer.cancel()
                    self._shutdown_timer = None
                    return "Đã hủy lịch tắt máy tính."
            return "Hiện không có lịch hẹn tắt máy nào."
        if t in ("shutdown", "tắt máy"):
            try:
                mins = max(1, min(240, int(float(value or "1"))))
            except ValueError:
                mins = 1
            with self._shutdown_lock:
                if self._shutdown_timer is not None:
                    self._shutdown_timer.cancel()
                self._shutdown_timer = threading.Timer(mins * 60.0, self.do_poweroff)
                self._shutdown_timer.daemon = True
                self._shutdown_timer.start()
            return f"Đã hẹn tắt máy tính sau {mins} phút (có thể nói hủy tắt máy để dừng)."
        return "Lệnh nguồn hợp lệ: lock, suspend, shutdown, cancel_shutdown."
