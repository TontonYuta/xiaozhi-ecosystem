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
    """Resolve YouTube URL/query or local path WITHOUT downloading the full video.

    Returns (cache_key, title, target_or_path, is_local_file).
    """
    os.makedirs(CACHE_DIR, exist_ok=True)
    if os.path.exists(query_or_url):
        title = os.path.basename(query_or_url)
        key = hashlib.md5(os.path.abspath(query_or_url).encode()).hexdigest()[:12]
        return key, title, query_or_url, True

    target = query_or_url if re.match(r"^https?://", query_or_url) else f"ytsearch1:{query_or_url}"
    info_cmd = ytdlp_base_cmd() + ["--print", "%(id)s\t%(title)s", "--skip-download", target]
    out = subprocess.check_output(info_cmd, text=True, stderr=subprocess.DEVNULL).strip().splitlines()
    if out and "\t" in out[0]:
        vid_id, title = out[0].split("\t", 1)
        key = re.sub(r"[^a-zA-Z0-9_-]", "", vid_id)[:16] or hashlib.md5(target.encode()).hexdigest()[:12]
    else:
        title = query_or_url
        key = hashlib.md5(target.encode()).hexdigest()[:12]
    return key, title, target, False


def open_ytdlp_pipe(target: str, need_audio: bool = True) -> subprocess.Popen:
    """Start yt-dlp streaming progressive video (+audio) directly to stdout."""
    fmt = "18/b[height<=360][ext=mp4]/b[height<=480]/b" if need_audio else "bv*[height<=240]/bv*[height<=360]/18/b"
    cmd = ytdlp_base_cmd() + ["-q", "-f", fmt, "-o", "-", target]
    return subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
