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


def resolve_media_source(query_or_url: str, need_audio: bool = True) -> tuple[str, str, str]:
    """Download/cache media file and return (cache_key, title, local_media_path)."""
    os.makedirs(CACHE_DIR, exist_ok=True)
    if os.path.exists(query_or_url):
        title = os.path.basename(query_or_url)
        key = hashlib.md5(os.path.abspath(query_or_url).encode()).hexdigest()[:12]
        return key, title, query_or_url

    target = query_or_url if re.match(r"^https?://", query_or_url) else f"ytsearch1:{query_or_url}"
    info_cmd = ytdlp_base_cmd() + ["--print", "%(id)s\t%(title)s", "--skip-download", target]
    out = subprocess.check_output(info_cmd, text=True, stderr=subprocess.DEVNULL).strip().splitlines()
    if out and "\t" in out[0]:
        vid_id, title = out[0].split("\t", 1)
        key = re.sub(r"[^a-zA-Z0-9_-]", "", vid_id)[:16] or hashlib.md5(target.encode()).hexdigest()[:12]
    else:
        title = query_or_url
        key = hashlib.md5(target.encode()).hexdigest()[:12]

    ext = "mp4"
    media_path = os.path.join(CACHE_DIR, f"{key}.{ext}")
    if not os.path.exists(media_path) or os.path.getsize(media_path) < 10_000:
        print(f"[Media] Downloading 360p source: {title} ...", flush=True)
        fmt = (
            "b[height<=360][ext=mp4]/bv*[height<=360]+ba/b[height<=480]/b"
            if need_audio
            else "bv*[height<=360]/b[height<=360]/b"
        )
        dl_cmd = ytdlp_base_cmd() + ["-q", "-f", fmt, "--merge-output-format", "mp4", "-o", media_path, target]
        subprocess.check_call(dl_cmd, stderr=subprocess.DEVNULL)

    return key, title, media_path
