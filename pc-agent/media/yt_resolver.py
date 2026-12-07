"""YouTube / local media resolver and cache helper using yt-dlp."""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import tempfile

CACHE_DIR = os.path.join(tempfile.gettempdir(), "xiaozhi_oled_cache")


def ytdlp_base_cmd() -> list[str]:
    cmd = ["yt-dlp", "--no-playlist"]
    for rt in ("node", "deno"):
        if subprocess.run(["which", rt], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
            cmd += ["--js-runtimes", rt]
            break
    return cmd


def resolve_live_target(query_or_url: str) -> tuple[str, str, str, bool]:
    """Resolve YouTube URL/query or local path instantly WITHOUT an extra yt-dlp roundtrip."""
    os.makedirs(CACHE_DIR, exist_ok=True)
    if os.path.exists(query_or_url):
        title = os.path.basename(query_or_url)
        key = hashlib.md5(os.path.abspath(query_or_url).encode()).hexdigest()[:12]
        return key, title, query_or_url, True

    target = query_or_url if re.match(r"^https?://", query_or_url) else f"ytsearch1:{query_or_url}"
    m = re.search(r"(?:v=|youtu\.be/)([a-zA-Z0-9_-]{6,16})", target)
    key = m.group(1) if m else hashlib.md5(target.encode()).hexdigest()[:12]
    return key, query_or_url, target, False


def open_ytdlp_pipe(target: str, need_audio: bool = True) -> subprocess.Popen:
    """Start yt-dlp streaming progressive video (+audio) directly to stdout."""
    fmt = "18/b[height<=360][ext=mp4]/b[height<=480]/b" if need_audio else "bv*[height<=240]/bv*[height<=360]/18/b"
    cmd = ytdlp_base_cmd() + ["-q", "-f", fmt, "-o", "-", target]
    return subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
