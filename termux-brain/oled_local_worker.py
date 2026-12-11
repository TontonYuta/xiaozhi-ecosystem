"""Independent Termux-local OLED video & robot audio streamer fallback.

Used automatically when no PC Agent is online on LAN.
Streams 128x64 1-bit `monob` frames (`XZV1` + 1024B) via UDP :8890 to the robot IP
using a live `yt-dlp` -> `ffmpeg` pipe, and sends `XZV0` on stop.

For `sync` / `audio` modes, transcodes audio with an anti-crackle filter to a
growing MP3 file in cache, serves it over an ephemeral HTTP server, and triggers
`POST http://<robot_ip>/api/control {"action": "play_radio_url", "url": ...}`
after a 72 KB pre-buffer. Never hardcodes volume or song.
"""

from __future__ import annotations

import hashlib
import http.server
import json
import math
import os
import re
import shutil
import socket
import socketserver
import struct
import subprocess
import tempfile
import threading
import time
import urllib.request

OLED_W = 128
OLED_H = 64
FRAME_BYTES = (OLED_W * OLED_H) // 8  # 1024 bytes
UDP_PORT = 8890
LCD_TCP_PORT = 8891
LCD_SIZE = 240
LCD_FPS = 10
LCD_WIDE_FPS = 12  # Cool thermal sweet spot for 280x240 Direct-DMA + robot audio (~30% cooler ESP32-S3)
MAGIC_FRAME = b"XZV1"
MAGIC_STOP = b"XZV0"
MAGIC_MJPG = b"MJPG"
MAGIC_MJPG_STOP = b"STOP"

ANTI_CRACKLE_AF = (
    "highpass=f=200,lowpass=f=8000,"
    "equalizer=f=3200:t=q:w=1.5:g=-1.5,"
    "volume=-6dB,alimiter=limit=0.78:attack=5:release=50"
)
PREBUFFER_BYTES = 48 * 1024  # 48 KB (~6s of 64kbps 24kHz mono MP3 to eliminate Wi-Fi/CPU audio underruns)
DEFAULT_FPS = 18
DEFAULT_CONTRAST = 1.35
DEFAULT_PRESET = "detail"  # "detail" (Floyd-Steinberg dither) or "anime" (crisp edges)
SYNC_AUDIO_HOLD_S = 0.2  # Minimal A/V sync hold so video starts immediately with audio

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CACHE_DIR = os.path.join(tempfile.gettempdir(), "xiaozhi_oled_cache")
MAX_CACHE_BYTES = 200 * 1024 * 1024  # 200 MB

_STATE_LOCK = threading.Lock()
_ACTIVE_SESSION: "_LocalStreamSession | None" = None

URL_CACHE_TTL_S = 900.0  # 15-minute in-memory TTL cache for resolved stream URLs
URL_CACHE_MAX_ENTRIES = 64
_URL_CACHE_LOCK = threading.Lock()
# Maps (normalized_query, mode) -> (expires_at_monotonic, (video_url, audio_url, title))
_URL_CACHE: dict[tuple[str, str], tuple[float, tuple[str, str, str]]] = {}


def _normalize_url_cache_key(query: str, mode: str = "sync") -> tuple[str, str]:
    raw = str(query or "").strip()
    yt_id = _extract_yt_id(raw)
    if yt_id:
        norm_q = f"yt:{yt_id}"
    elif raw.startswith(("http://", "https://")):
        norm_q = raw
    else:
        norm_q = " ".join(raw.lower().split())
    return norm_q, str(mode or "sync").strip().lower()


def get_cached_resolved_url(
    query: str,
    mode: str = "sync",
    now: float | None = None,
) -> tuple[str, str, str] | None:
    """Return cached (video_url, audio_url, title) if present and unexpired, else None."""
    key = _normalize_url_cache_key(query, mode)
    ts = time.monotonic() if now is None else float(now)
    with _URL_CACHE_LOCK:
        entry = _URL_CACHE.get(key)
        if entry is None:
            return None
        expires_at, value = entry
        if ts >= expires_at:
            _URL_CACHE.pop(key, None)
            return None
        return value


def set_cached_resolved_url(
    query: str,
    video_url: str,
    audio_url: str,
    title: str = "",
    mode: str = "sync",
    ttl_s: float = URL_CACHE_TTL_S,
    now: float | None = None,
) -> None:
    """Store resolved (video_url, audio_url, title) in the bounded TTL cache."""
    key = _normalize_url_cache_key(query, mode)
    ts = time.monotonic() if now is None else float(now)
    expires_at = ts + max(0.0, float(ttl_s))
    with _URL_CACHE_LOCK:
        # Evict expired entries first
        expired = [k for k, (exp, _) in _URL_CACHE.items() if ts >= exp]
        for k in expired:
            _URL_CACHE.pop(k, None)
        # Enforce max entry cap (evict earliest-expiring entry)
        if key not in _URL_CACHE and len(_URL_CACHE) >= URL_CACHE_MAX_ENTRIES:
            oldest_key = min(_URL_CACHE.items(), key=lambda item: item[1][0])[0]
            _URL_CACHE.pop(oldest_key, None)
        _URL_CACHE[key] = (expires_at, (str(video_url), str(audio_url), str(title)))


def clear_url_cache() -> None:
    """Clear all entries from the in-memory URL resolution cache."""
    with _URL_CACHE_LOCK:
        _URL_CACHE.clear()


def prune_cache(cache_dir: str = CACHE_DIR, max_bytes: int = MAX_CACHE_BYTES) -> int:
    """Enforce LRU cache cap (default 200 MB) by removing oldest files first.

    Returns the number of files deleted.
    """
    if not os.path.isdir(cache_dir):
        return 0
    entries: list[tuple[float, int, str]] = []
    total = 0
    try:
        for name in os.listdir(cache_dir):
            full = os.path.join(cache_dir, name)
            if not os.path.isfile(full):
                continue
            try:
                st = os.stat(full)
                # Use the newer of atime/mtime for LRU ordering
                lru_ts = max(st.st_atime, st.st_mtime)
                entries.append((lru_ts, st.st_size, full))
                total += st.st_size
            except OSError:
                continue
    except OSError:
        return 0

    if total <= max_bytes:
        return 0

    entries.sort(key=lambda item: item[0])  # oldest first
    deleted = 0
    for _ts, size, full in entries:
        if total <= max_bytes:
            break
        try:
            os.remove(full)
            total -= size
            deleted += 1
        except OSError:
            continue
    return deleted


def _get_local_ip_for(robot_ip: str) -> str:
    """Find the local LAN IPv4 address used to reach `robot_ip`."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect((robot_ip, 80))
        return sock.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        sock.close()


def _send_udp_stop(robot_ip: str, port: int = UDP_PORT) -> None:
    """Send `XZV0` stop packet to restore the robot's OLED face."""
    if not robot_ip:
        return
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        for _ in range(3):
            sock.sendto(MAGIC_STOP, (robot_ip, port))
            time.sleep(0.015)
    except OSError:
        pass
    finally:
        sock.close()


def _post_robot_control(robot_ip: str, payload: dict, timeout: float = 4.0) -> bool:
    if not robot_ip:
        return False
    req = urllib.request.Request(
        f"http://{robot_ip}/api/control",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return 200 <= resp.status < 300
    except Exception:
        return False


def _resolve_robot_ip(robot_ip: str | None) -> str:
    ip = (robot_ip or "").strip()
    if ip:
        return ip
    try:
        import music_server  # type: ignore

        return str(getattr(music_server, "_LAST_ROBOT_IP", "") or "").strip()
    except Exception:
        return ""


class _ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class _EphemeralAudioServer:
    """Lightweight ephemeral HTTP server that streams a growing MP3 file."""

    def __init__(self, mp3_path: str, done_event: threading.Event, stop_event: threading.Event):
        self.mp3_path = mp3_path
        self.done_event = done_event
        self.stop_event = stop_event
        self._httpd: _ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.port: int = 0

    def start(self) -> int:
        mp3_path = self.mp3_path
        done_event = self.done_event
        stop_event = self.stop_event

        class _Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args) -> None:  # noqa: A002
                return

            def do_HEAD(self) -> None:
                self.send_response(200)
                self.send_header("Content-Type", "audio/mpeg")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()

            def do_GET(self) -> None:
                if not os.path.exists(mp3_path):
                    self.send_error(404, "Audio not ready")
                    return
                self.send_response(200)
                self.send_header("Content-Type", "audio/mpeg")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                try:
                    with open(mp3_path, "rb") as f:
                        while not stop_event.is_set():
                            chunk = f.read(16384)
                            if chunk:
                                self.wfile.write(chunk)
                                self.wfile.flush()
                            else:
                                if done_event.is_set():
                                    break
                                time.sleep(0.05)
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass

        self._httpd = _ThreadingHTTPServer(("0.0.0.0", 0), _Handler)
        self.port = int(self._httpd.server_address[1])
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()
        return self.port

    def stop(self) -> None:
        if self._httpd is not None:
            try:
                self._httpd.shutdown()
                self._httpd.server_close()
            except Exception:
                pass
            self._httpd = None


def _extract_yt_id(query: str) -> str:
    s = str(query or "").strip()
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", s):
        return s
    m = re.search(r"(?:v=|youtu\.be/|shorts/)([A-Za-z0-9_-]{11})", s)
    return m.group(1) if m else ""


def _make_loading_frame(phase: float) -> bytes:
    """Crisp 128x64 1-bit animated YouTube play-icon + spinning bar while buffering."""
    buf = bytearray(FRAME_BYTES)

    def set_px(x: int, y: int) -> None:
        if 0 <= x < OLED_W and 0 <= y < OLED_H:
            buf[y * 16 + (x >> 3)] |= 0x80 >> (x & 7)

    # Rounded YouTube badge outline (44..84, 12..38)
    for x in range(46, 83):
        set_px(x, 12); set_px(x, 13); set_px(x, 37); set_px(x, 38)
    for y in range(14, 37):
        set_px(44, y); set_px(45, y); set_px(83, y); set_px(84, y)
    # Play triangle inside
    for y in range(19, 32):
        dy = abs(y - 25)
        span = max(0, 10 - int(dy * 1.6))
        for x in range(60, 60 + span):
            set_px(x, y)
    # Animated sliding progress bar (y=48..52, x=24..104)
    for x in range(24, 105):
        set_px(x, 47); set_px(x, 53)
    for y in range(47, 54):
        set_px(24, y); set_px(104, y)
    pos = int((math.sin(phase * 3.5) * 0.5 + 0.5) * 56)
    for x in range(26 + pos, min(103, 26 + pos + 22)):
        for y in range(49, 52):
            set_px(x, y)
    return bytes(buf)


def build_ffmpeg_cmd(
    ff_in: str,
    mode: str,
    mp3_path: str,
    fps: int = DEFAULT_FPS,
    contrast: float = DEFAULT_CONTRAST,
    invert: bool = False,
    preset: str = DEFAULT_PRESET,
    target_type: str = "oled",
    screen_width: int = 0,
    screen_height: int = 0,
    audio_out: str = "robot",
) -> list[str]:
    """Construct the ffmpeg command for 1-bit OLED or adaptive MJPEG LCD video (240x240 / 284x240) and/or anti-crackle MP3 audio."""
    need_video = mode in ("video", "sync")
    need_audio = mode in ("audio", "sync")
    clamped_contrast = max(0.5, min(3.0, float(contrast)))
    p = str(preset or DEFAULT_PRESET).strip().lower()
    tt = str(target_type or "oled").strip().lower()

    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-fflags", "nobuffer",
        "-flags", "low_delay",
        "-probesize", "65536",
        "-analyzeduration", "500000",
        "-i", ff_in,
    ]
    if need_video:
        if tt == "lcd":
            try:
                lcd_w = int(screen_width or 0)
                lcd_h = int(screen_height or 0)
            except (TypeError, ValueError):
                lcd_w, lcd_h = 0, 0
            if lcd_w <= 0 or lcd_h <= 0:
                lcd_w, lcd_h = LCD_SIZE, LCD_SIZE
            # Align to 8px JPEG MCU boundary (e.g. 284 -> 280x240) for fast, clean ESP32-S3 decode
            lcd_w = max(16, lcd_w & ~7)
            lcd_h = max(16, lcd_h & ~7)
            if lcd_w == lcd_h:
                vf_lcd = f"fps={fps},crop=min(iw\\,ih):min(iw\\,ih),scale={lcd_w}:{lcd_h}:flags=fast_bilinear"
            else:
                # Full-screen widescreen fill (280x240, 0 top/bottom black bars, 20 FPS on Direct-DMA SIMD)
                vf_lcd = (
                    f"fps={fps},"
                    f"scale={lcd_w}:{lcd_h}:force_original_aspect_ratio=increase:flags=fast_bilinear,"
                    f"crop={lcd_w}:{lcd_h}"
                )
            cmd += [
                "-map",
                "0:v:0",
                "-an",
                "-vf",
                vf_lcd,
                "-f",
                "image2pipe",
                "-vcodec",
                "mjpeg",
                "-q:v",
                "17",
                "-pix_fmt",
                "yuvj420p",
                "pipe:1",
            ]
        else:
            if p == "anime":
                vf_parts = [
                    f"fps={fps}",
                    f"scale={OLED_W}:{OLED_H}:force_original_aspect_ratio=increase:flags=lanczos",
                    f"crop={OLED_W}:{OLED_H}",
                    "unsharp=5:5:1.4",
                    "format=gray",
                    f"eq=contrast={max(1.6, clamped_contrast):.2f}:brightness=0.04",
                ]
                if invert:
                    vf_parts.append("negate")
                vf_parts.append("format=monob")
            else:
                # "detail" preset: full-screen 128x64 + gentle unsharp + Floyd-Steinberg error-diffusion dithering
                vf_parts = [
                    f"fps={fps}",
                    f"scale={OLED_W}:{OLED_H}:force_original_aspect_ratio=increase:flags=lanczos",
                    f"crop={OLED_W}:{OLED_H}",
                    "unsharp=3:3:0.9",
                    "format=gray",
                    f"eq=contrast={clamped_contrast:.2f}:gamma=1.05",
                ]
                if invert:
                    vf_parts.append("negate")
                vf_parts.append(f"scale={OLED_W}:{OLED_H}:sws_dither=ed")
                vf_parts.append("format=monob")
            cmd += [
                "-map",
                "0:v:0",
                "-an",
                "-vf",
                ",".join(vf_parts),
                "-f",
                "rawvideo",
                "-pix_fmt",
                "monob",
                "pipe:1",
            ]

    if need_audio:
        if str(audio_out or "robot").strip().lower() == "phone":
            # Hi-Fi stereo 128k MP3 for Mi 10S Bluetooth / wired headphones / stereo speakers (no bass cut!)
            cmd += [
                "-map",
                "0:a:0",
                "-vn",
                "-ar",
                "44100",
                "-ac",
                "2",
                "-b:a",
                "128k",
                "-write_xing",
                "0",
                "-id3v2_version",
                "0",
                "-flush_packets",
                "1",
                "-f",
                "mp3",
                mp3_path,
            ]
        else:
            cmd += [
                "-map",
                "0:a:0",
                "-vn",
                "-af",
                ANTI_CRACKLE_AF,
                "-ar",
                "24000",
                "-ac",
                "1",
                "-b:a",
                "64k",
                "-map_metadata",
                "-1",
                "-write_id3v1",
                "0",
                "-write_xing",
                "0",
                "-id3v2_version",
                "0",
                "-flush_packets",
                "1",
                "-f",
                "mp3",
                mp3_path,
            ]
    return cmd


def _select_ytdlp_format(mode: str) -> str:
    # Format 18 (360p H.264+AAC muxed MP4) streams cleanly with zero merging
    if mode == "audio":
        return "bestaudio[abr<=128]/bestaudio/best"
    if mode == "video":
        return "worstvideo[height>=144][ext=mp4]/18/best[height<=360]/best"
    return "18/best[height<=360][ext=mp4]/best[height<=360]/worst[height>=144]/best"


def _build_ytdlp_cmd(query: str, mode: str) -> list[str]:
    target = query if query.startswith(("http://", "https://")) else f"ytsearch1:{query}"
    fmt = _select_ytdlp_format(mode)
    cmd = ["yt-dlp", "--force-ipv4", "--no-playlist", "--no-warnings", "--socket-timeout", "8", "--quiet"]
    if shutil.which("node"):
        cmd += ["--js-runtimes", "node", "--remote-components", "ejs:github"]
    cmd += ["-f", fmt, "-o", "-", target]
    return cmd


def _build_ytdlp_resolve_cmd(query: str, mode: str) -> list[str]:
    target = query if query.startswith(("http://", "https://")) else f"ytsearch1:{query}"
    fmt = _select_ytdlp_format(mode)
    cmd = [
        "yt-dlp",
        "--force-ipv4",
        "--no-playlist",
        "--no-warnings",
        "--socket-timeout",
        "8",
        "--quiet",
    ]
    if shutil.which("node"):
        cmd += ["--js-runtimes", "node", "--remote-components", "ejs:github"]
    cmd += ["-f", fmt, "--print", "%(title)s", "--get-url", target]
    return cmd


_YDL_POOL_LOCK = threading.Lock()
_YDL_POOL: dict[str, object] = {}


def _get_warm_ydl(mode: str, fmt: str):
    """Return a warm, reusable yt_dlp.YoutubeDL instance configured with IPv4 + Node EJS."""
    import yt_dlp  # type: ignore

    key = f"{mode}:{fmt}"
    ydl = _YDL_POOL.get(key)
    if ydl is None:
        opts: dict = {
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "source_address": "0.0.0.0",
            "format": fmt,
            "socket_timeout": 8,
        }
        if shutil.which("node"):
            opts["js_runtimes"] = {"node": {}}
            opts["remote_components"] = ["ejs:github"]
        ydl = yt_dlp.YoutubeDL(opts)
        _YDL_POOL[key] = ydl
    return ydl


def _resolve_inprocess_android(query: str, mode: str) -> tuple[str, str, str] | None:
    """Fast in-process yt_dlp resolution with warm instance, IPv4 & Node EJS (prevents CDN 403)."""
    try:
        import yt_dlp  # type: ignore  # noqa: F401
    except Exception:
        return None
    target = query.strip()
    if not target.startswith(("http://", "https://")):
        target = f"ytsearch1:{target}"
    if mode == "audio":
        fmt = "bestaudio[abr<=128]/bestaudio/18/best"
    elif mode == "video":
        fmt = "18/worstvideo[height>=144][ext=mp4]/best[height<=480]/best"
    else:
        fmt = "18/best[height<=480][vcodec!=none][acodec!=none]/best[vcodec!=none][acodec!=none]/best"
    try:
        with _YDL_POOL_LOCK:
            ydl = _get_warm_ydl(mode, fmt)
            info = ydl.extract_info(target, download=False)
        if not info:
            return None
        if "entries" in info and info["entries"]:
            info = info["entries"][0]
        if not info:
            return None
        title = str(info.get("title") or "").strip()
        direct = str(info.get("url") or "").strip()
        if direct.startswith(("http://", "https://")):
            return direct, direct, title
        req_fmts = info.get("requested_formats") or []
        urls = [str(f.get("url") or "").strip() for f in req_fmts if str(f.get("url") or "").startswith(("http://", "https://"))]
        if urls:
            return urls[0], (urls[1] if len(urls) > 1 else urls[0]), title
    except Exception:
        return None
    return None


def resolve_media_url(
    query: str,
    mode: str = "sync",
    timeout: float = 15.0,
) -> tuple[str, str, str] | None:
    """Resolve and cache direct (video_url, audio_url, title) with fast Android in-process path & 15-min TTL."""
    cached = get_cached_resolved_url(query, mode)
    if cached is not None:
        return cached

    # Fast path (~2.5s): in-process yt_dlp Android client (no Node.js / ejs:github overhead!)
    fast = _resolve_inprocess_android(query, mode)
    if fast is not None:
        set_cached_resolved_url(query, fast[0], fast[1], fast[2], mode=mode)
        return fast

    # Safe fallback: CLI yt-dlp subprocess
    try:
        proc = subprocess.run(
            _build_ytdlp_resolve_cmd(query, mode),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        if proc.returncode != 0:
            return None
        lines = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
        urls = [ln for ln in lines if ln.startswith(("http://", "https://"))]
        if not urls:
            return None
        non_urls = [ln for ln in lines if not ln.startswith(("http://", "https://"))]
        title = non_urls[0] if non_urls else ""
        video_url = urls[0]
        audio_url = urls[1] if len(urls) > 1 else urls[0]
        set_cached_resolved_url(query, video_url, audio_url, title, mode=mode)
        return video_url, audio_url, title
    except Exception:
        return None


_SPLASH_CACHE: dict[str, bytes] = {}


def load_youtube_splash_jpeg(screen_width: int = 240, screen_height: int = 240) -> bytes | None:
    """Load pre-rendered YouTube loading splash JPEG (280x240 for wide LCD, 240x240 for round LCD)."""
    fname = "youtube_splash_280x240.jpg" if int(screen_width or 0) >= 260 else "youtube_splash_240x240.jpg"
    if fname in _SPLASH_CACHE:
        return _SPLASH_CACHE[fname]
    fpath = os.path.join(BASE_DIR, fname)
    try:
        if os.path.isfile(fpath):
            data = open(fpath, "rb").read()
            if data[:2] == b"\xff\xd8":
                _SPLASH_CACHE[fname] = data
                return data
    except OSError:
        pass
    return None


def _tee_stream_to_cache(
    src,
    dst_pipe,
    tmp_file: str,
    final_file: str,
    stop_event: threading.Event,
) -> None:
    """Forward yt-dlp stdout to ffmpeg stdin while teeing to a temp cache file."""
    completed = False
    try:
        with open(tmp_file, "wb") as f:
            while not stop_event.is_set():
                chunk = src.read(32768)
                if not chunk:
                    completed = True
                    break
                f.write(chunk)
                try:
                    dst_pipe.write(chunk)
                except BrokenPipeError:
                    break
    except Exception:
        pass
    finally:
        for stream in (src, dst_pipe):
            try:
                stream.close()
            except Exception:
                pass
        if (
            completed
            and not stop_event.is_set()
            and os.path.exists(tmp_file)
            and os.path.getsize(tmp_file) > 32 * 1024
        ):
            try:
                os.replace(tmp_file, final_file)
            except OSError:
                pass
        else:
            try:
                if os.path.exists(tmp_file):
                    os.remove(tmp_file)
            except OSError:
                pass


def _iter_mjpeg_frames(stdout, stop_event: threading.Event):
    """Yield complete JPEG frames (SOI 0xFFD8 .. EOI 0xFFD9) from an ffmpeg image2pipe stream."""
    buf = bytearray()
    while not stop_event.is_set():
        chunk = stdout.read(16384)
        if not chunk:
            break
        buf.extend(chunk)
        while True:
            soi = buf.find(b"\xff\xd8")
            if soi < 0:
                if len(buf) > 65536:
                    buf.clear()
                break
            if soi > 0:
                del buf[:soi]
            eoi = buf.find(b"\xff\xd9", 2)
            if eoi < 0:
                if len(buf) > 131072:
                    buf.clear()
                break
            frame = bytes(buf[: eoi + 2])
            del buf[: eoi + 2]
            if len(frame) <= 32768:
                yield frame


def pack_mjpeg_packet(jpeg_bytes: bytes) -> bytes:
    """Pack a single JPEG frame for ESP32-S3 TCP :8891 receiver."""
    return MAGIC_MJPG + struct.pack("<I", len(jpeg_bytes)) + jpeg_bytes


def _send_lcd_stop(robot_ip: str, port: int = LCD_TCP_PORT) -> None:
    if not robot_ip:
        return
    try:
        with socket.create_connection((robot_ip, port), timeout=1.0) as s:
            s.sendall(MAGIC_MJPG_STOP)
    except OSError:
        pass


class _LocalStreamSession:
    """Manages one active Termux-local OLED/LCD/audio live-pipe session."""

    def __init__(
        self,
        query: str,
        robot_ip: str,
        mode: str = "sync",
        invert: bool = False,
        contrast: float = DEFAULT_CONTRAST,
        fps: int = DEFAULT_FPS,
        preset: str = DEFAULT_PRESET,
        title: str = "",
        target_type: str = "oled",
        screen_width: int = 0,
        screen_height: int = 0,
        audio_out: str = "robot",
    ):
        self.query = query
        self.title = (title or query).strip()
        self.robot_ip = robot_ip
        self.mode = mode
        self.invert = bool(invert)
        self.contrast = float(contrast)
        self.target_type = str(target_type or "oled").strip().lower()
        self.screen_width = int(screen_width or 0)
        self.screen_height = int(screen_height or 0)
        self.audio_out = "phone" if str(audio_out or "robot").strip().lower() == "phone" else "robot"
        if self.target_type == "lcd":
            # 15 FPS when audio is offloaded to Mi 10S (cool & smooth), 12 FPS when robot also decodes MP3
            if self.screen_width >= 260:
                self.fps = 15 if (self.mode == "video" or self.audio_out == "phone") else int(LCD_WIDE_FPS)
            else:
                self.fps = int(LCD_FPS)
        else:
            self.fps = int(fps)
        self.preset = str(preset or DEFAULT_PRESET).strip().lower()
        self.started_at = time.monotonic()

        self.active = False
        self.stop_event = threading.Event()
        self.done_event = threading.Event()
        self.audio_ready_event = threading.Event()
        self.first_frame_event = threading.Event()
        self._ytdlp_proc: subprocess.Popen | None = None
        self._ff_proc: subprocess.Popen | None = None
        self._mpv_proc: subprocess.Popen | None = None
        self._audio_server: _EphemeralAudioServer | None = None
        self._audio_started = False
        self._lcd_sock: socket.socket | None = None
        self._lcd_sock_lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def _close_lcd_sock(self, send_stop: bool = False) -> None:
        with self._lcd_sock_lock:
            sock = self._lcd_sock
            self._lcd_sock = None
        if sock is not None:
            if send_stop:
                try:
                    sock.sendall(MAGIC_MJPG_STOP)
                except OSError:
                    pass
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass

    def start(self) -> None:
        self.active = True
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        self.done_event.set()
        self.audio_ready_event.set()
        self.first_frame_event.set()
        self._terminate_procs()
        if self._audio_server is not None:
            self._audio_server.stop()
            self._audio_server = None
        if self.mode in ("video", "sync"):
            if self.target_type == "lcd":
                self._close_lcd_sock(send_stop=True)
                _send_lcd_stop(self.robot_ip)
            else:
                _send_udp_stop(self.robot_ip)
        if self._audio_started:
            _post_robot_control(self.robot_ip, {"action": "stop_media"}, timeout=2.0)
            self._audio_started = False
        self.active = False

    def _terminate_procs(self) -> None:
        for proc in (self._mpv_proc, self._ff_proc, self._ytdlp_proc):
            if proc is None:
                continue
            try:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=2)
                    except Exception:
                        proc.kill()
            except Exception:
                pass
        self._mpv_proc = None
        self._ff_proc = None
        self._ytdlp_proc = None

    def _wait_and_trigger_audio(self, mp3_path: str) -> None:
        deadline = time.monotonic() + 25.0
        while not self.stop_event.is_set() and time.monotonic() < deadline:
            try:
                if os.path.exists(mp3_path) and os.path.getsize(mp3_path) >= PREBUFFER_BYTES:
                    break
            except OSError:
                pass
            if self.done_event.is_set():
                break
            time.sleep(0.1)

        if self.stop_event.is_set():
            return
        if not os.path.exists(mp3_path) or os.path.getsize(mp3_path) == 0:
            return

        if self.audio_out == "phone":
            # Output Hi-Fi stereo audio through Mi 10S (Bluetooth speaker/headphones, wired USB-C headphones, or phone speakers)
            try:
                self._mpv_proc = subprocess.Popen(
                    ["mpv", "--no-video", "--really-quiet", mp3_path],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                self._audio_started = True
            except Exception:
                pass
            self.audio_ready_event.set()
            return

        if self.stop_event.is_set():
            return
        self._audio_server = _EphemeralAudioServer(mp3_path, self.done_event, self.stop_event)
        port = self._audio_server.start()
        local_ip = _get_local_ip_for(self.robot_ip)
        url = f"http://{local_ip}:{port}/live.mp3"
        if not self.stop_event.is_set() and _post_robot_control(self.robot_ip, {"action": "play_radio_url", "url": url}):
            self._audio_started = True
        self.audio_ready_event.set()

    def _loading_spinner_loop(self) -> None:
        """Show instant animated loading indicator on OLED until first real frame arrives."""
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        t0 = time.monotonic()
        try:
            while not self.stop_event.is_set() and not self.first_frame_event.is_set():
                frame = _make_loading_frame(time.monotonic() - t0)
                try:
                    sock.sendto(MAGIC_FRAME + frame, (self.robot_ip, UDP_PORT))
                except OSError:
                    pass
                time.sleep(0.1)
        finally:
            sock.close()

    def _stream_frames(self, stdout) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        frame_interval = 1.0 / max(1, self.fps)
        buffered: list[bytes] = []
        # In sync mode, drain frames into a small RAM queue while waiting for audio
        # to trigger on the robot (prevents ffmpeg pipe deadlock AND aligns frame 0 with audio!)
        if self.mode == "sync":
            sync_deadline = time.monotonic() + 2.5
            while not self.stop_event.is_set() and not self.audio_ready_event.is_set() and time.monotonic() < sync_deadline:
                buf = stdout.read(FRAME_BYTES)
                if not buf or len(buf) < FRAME_BYTES:
                    break
                if len(buffered) < self.fps * 5:
                    buffered.append(buf)
            if not self.stop_event.is_set() and self.audio_ready_event.is_set():
                end_hold = time.monotonic() + SYNC_AUDIO_HOLD_S
                while not self.stop_event.is_set() and time.monotonic() < end_hold:
                    time.sleep(0.05)

        self.started_at = time.monotonic()
        next_t = time.monotonic()
        buf_idx = 0
        try:
            while not self.stop_event.is_set():
                if buf_idx < len(buffered):
                    buf = buffered[buf_idx]
                    buf_idx += 1
                    if buf_idx == len(buffered):
                        buffered.clear()
                else:
                    buf = stdout.read(FRAME_BYTES)
                    if not buf or len(buf) < FRAME_BYTES:
                        break
                if not self.first_frame_event.is_set():
                    self.first_frame_event.set()
                try:
                    sock.sendto(MAGIC_FRAME + buf, (self.robot_ip, UDP_PORT))
                except OSError:
                    pass
                next_t += frame_interval
                sleep_s = next_t - time.monotonic()
                if sleep_s > 0:
                    time.sleep(sleep_s)
                else:
                    next_t = time.monotonic()
        finally:
            self.first_frame_event.set()
            sock.close()

    def _lcd_splash_loop(self) -> None:
        """Instantly display YouTube icon splash on LCD (<50ms) and keep TCP :8891 warm until frame 1."""
        splash = load_youtube_splash_jpeg(self.screen_width, self.screen_height)
        if not splash:
            return
        pkt = pack_mjpeg_packet(splash)
        sock = None
        try:
            sock = socket.create_connection((self.robot_ip, LCD_TCP_PORT), timeout=2.5)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 65536)
            sock.settimeout(3.0)
            with self._lcd_sock_lock:
                self._lcd_sock = sock
                if not self.first_frame_event.is_set():
                    sock.sendall(pkt)
            # Keep splash alive every 0.9s (well under ESP32's 2s SO_RCVTIMEO) until video starts
            while not self.stop_event.is_set() and not self.first_frame_event.is_set():
                if self.stop_event.wait(0.9) or self.first_frame_event.is_set():
                    break
                with self._lcd_sock_lock:
                    if self.first_frame_event.is_set() or self._lcd_sock is not sock:
                        break
                    try:
                        sock.sendall(pkt)
                    except OSError:
                        break
        except OSError:
            pass

    def _stream_lcd_frames(self, stdout) -> None:
        frame_interval = 1.0 / max(1, self.fps)
        frame_iter = _iter_mjpeg_frames(stdout, self.stop_event)
        buffered: list[bytes] = []

        if self.mode == "sync":
            sync_deadline = time.monotonic() + 1.0
            while not self.stop_event.is_set() and not self.audio_ready_event.is_set() and time.monotonic() < sync_deadline:
                try:
                    fr = next(frame_iter)
                except StopIteration:
                    break
                if len(buffered) < 2:
                    buffered.append(fr)
                else:
                    buffered[-1] = fr  # Latest-frame-only: never dump stale queued frames!
            if not self.stop_event.is_set() and self.audio_ready_event.is_set():
                end_hold = time.monotonic() + SYNC_AUDIO_HOLD_S
                while not self.stop_event.is_set() and time.monotonic() < end_hold:
                    time.sleep(0.05)

        # Reuse the already-open splash TCP :8891 socket for seamless YouTube icon -> Frame 1 transition!
        self.first_frame_event.set()
        with self._lcd_sock_lock:
            sock = self._lcd_sock
        if sock is None:
            try:
                sock = socket.create_connection((self.robot_ip, LCD_TCP_PORT), timeout=4.0)
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 65536)
                sock.settimeout(4.0)
                with self._lcd_sock_lock:
                    self._lcd_sock = sock
            except OSError:
                return

        self.started_at = time.monotonic()
        next_t = time.monotonic()
        buf_idx = 0
        try:
            while not self.stop_event.is_set():
                if buf_idx < len(buffered):
                    fr = buffered[buf_idx]
                    buf_idx += 1
                    if buf_idx == len(buffered):
                        buffered.clear()
                else:
                    try:
                        fr = next(frame_iter)
                    except StopIteration:
                        break
                if not self.first_frame_event.is_set():
                    self.first_frame_event.set()
                t_send0 = time.monotonic()
                try:
                    sock.sendall(pack_mjpeg_packet(fr))
                except OSError:
                    break
                send_dt = time.monotonic() - t_send0
                # Adaptive frame-drop: if Wi-Fi/TCP stalled >1.4x frame interval, skip 1 stale frame
                if send_dt > frame_interval * 1.4 and buf_idx >= len(buffered):
                    try:
                        next(frame_iter)
                    except StopIteration:
                        break
                    next_t = time.monotonic()
                    continue
                next_t += frame_interval
                sleep_s = next_t - time.monotonic()
                if sleep_s > 0:
                    time.sleep(sleep_s)
                else:
                    next_t = time.monotonic()
        finally:
            self.first_frame_event.set()
            self._close_lcd_sock(send_stop=True)

    def _run(self) -> None:
        os.makedirs(CACHE_DIR, exist_ok=True)
        prune_cache(CACHE_DIR, MAX_CACHE_BYTES)

        need_video = self.mode in ("video", "sync")
        need_audio = self.mode in ("audio", "sync")
        cache_key = hashlib.sha1(f"{self.query}|{time.time()}".encode("utf-8")).hexdigest()[:12]
        mp3_path = os.path.join(CACHE_DIR, f"{cache_key}_live.mp3")

        if need_video:
            if self.target_type == "lcd":
                threading.Thread(target=self._lcd_splash_loop, daemon=True).start()
            else:
                threading.Thread(target=self._loading_spinner_loop, daemon=True).start()

        yt_id = _extract_yt_id(self.query)
        cached_mp4 = os.path.join(CACHE_DIR, f"vid_{yt_id}.mp4") if yt_id else ""
        use_cached_mp4 = bool(cached_mp4 and os.path.isfile(cached_mp4) and os.path.getsize(cached_mp4) > 32 * 1024)
        tee_tmp_path = f"{cached_mp4}.tmp" if (cached_mp4 and not use_cached_mp4 and self.mode == "sync") else ""

        try:
            is_local = os.path.isfile(self.query)
            if is_local:
                ff_in = self.query
                ff_stdin = None
            elif use_cached_mp4:
                # Instant replay from local disk cache (~0.15s startup!)
                try:
                    os.utime(cached_mp4, None)
                except OSError:
                    pass
                ff_in = cached_mp4
                ff_stdin = None
            else:
                resolved = resolve_media_url(self.query, self.mode)
                direct_url = ""
                if resolved is not None:
                    v_url, a_url, _ = resolved
                    if self.mode == "audio":
                        direct_url = a_url
                    elif self.mode == "video":
                        direct_url = v_url
                    elif v_url == a_url:
                        direct_url = v_url

                if direct_url.startswith(("http://", "https://")):
                    # Direct CDN URL (instant <1.5s start on TTL cache hit, no yt-dlp pipe overhead)
                    ff_in = direct_url
                    ff_stdin = None
                    tee_tmp_path = ""
                else:
                    self._ytdlp_proc = subprocess.Popen(
                        _build_ytdlp_cmd(self.query, self.mode),
                        stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL,
                    )
                    ff_in = "pipe:0"
                    ff_stdin = subprocess.PIPE if tee_tmp_path else self._ytdlp_proc.stdout

            ff_cmd = build_ffmpeg_cmd(
                ff_in=ff_in,
                mode=self.mode,
                mp3_path=mp3_path,
                fps=self.fps,
                contrast=self.contrast,
                invert=self.invert,
                preset=self.preset,
                target_type=self.target_type,
                screen_width=self.screen_width,
                screen_height=self.screen_height,
                audio_out=self.audio_out,
            )
            self._ff_proc = subprocess.Popen(
                ff_cmd,
                stdin=ff_stdin,
                stdout=subprocess.PIPE if need_video else subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            if tee_tmp_path and self._ytdlp_proc and self._ytdlp_proc.stdout and self._ff_proc.stdin:
                threading.Thread(
                    target=_tee_stream_to_cache,
                    args=(self._ytdlp_proc.stdout, self._ff_proc.stdin, tee_tmp_path, cached_mp4, self.stop_event),
                    daemon=True,
                ).start()
            elif self._ytdlp_proc and self._ytdlp_proc.stdout:
                self._ytdlp_proc.stdout.close()

            def _watch_ff() -> None:
                if self._ff_proc is not None:
                    self._ff_proc.wait()
                self.done_event.set()

            threading.Thread(target=_watch_ff, daemon=True).start()

            if need_audio:
                if need_video:
                    threading.Thread(
                        target=self._wait_and_trigger_audio,
                        args=(mp3_path,),
                        daemon=True,
                    ).start()
                else:
                    self._wait_and_trigger_audio(mp3_path)

            if need_video and self._ff_proc and self._ff_proc.stdout is not None:
                if self.target_type == "lcd":
                    self._stream_lcd_frames(self._ff_proc.stdout)
                else:
                    self._stream_frames(self._ff_proc.stdout)
            elif need_audio:
                while not self.stop_event.is_set() and not self.done_event.is_set():
                    time.sleep(0.2)
                # Keep ephemeral HTTP server alive briefly so robot drains trailing bytes
                if not self.stop_event.is_set():
                    time.sleep(2.0)
        except Exception:
            pass
        finally:
            self.done_event.set()
            self._terminate_procs()
            if self._audio_server is not None:
                self._audio_server.stop()
                self._audio_server = None
            if need_video:
                if self.target_type == "lcd":
                    _send_lcd_stop(self.robot_ip)
                else:
                    _send_udp_stop(self.robot_ip)
            self.active = False
            prune_cache(CACHE_DIR, MAX_CACHE_BYTES)


def start_local_stream(
    query: str,
    robot_ip: str | None = None,
    mode: str = "sync",
    invert: bool = False,
    contrast: float = DEFAULT_CONTRAST,
    preset: str = DEFAULT_PRESET,
    title: str = "",
    target_type: str = "oled",
    screen_width: int = 0,
    screen_height: int = 0,
    audio_out: str = "robot",
) -> tuple[int, dict]:
    """Start a Termux-local OLED/audio stream targeting `robot_ip`."""
    global _ACTIVE_SESSION

    q = str(query or "").strip()
    if not q:
        return 400, {"ok": False, "error": "Chưa nhập tên video hoặc link YouTube."}

    ip = _resolve_robot_ip(robot_ip)
    if not ip:
        return 400, {
            "ok": False,
            "error": "Chưa có địa chỉ IP Robot để phát trực tiếp từ Termux.",
        }

    m = str(mode or "sync").strip().lower()
    if m not in ("sync", "video", "audio"):
        m = "sync"

    p = str(preset or DEFAULT_PRESET).strip().lower()
    if p not in ("detail", "anime"):
        p = DEFAULT_PRESET

    try:
        c = float(contrast)
    except (TypeError, ValueError):
        c = DEFAULT_CONTRAST
    c = max(0.5, min(3.0, c))

    if not shutil.which("ffmpeg"):
        return 500, {"ok": False, "error": "Thiếu ffmpeg trên Termux (pkg install ffmpeg)."}
    if not os.path.isfile(q) and not shutil.which("yt-dlp"):
        return 500, {"ok": False, "error": "Thiếu yt-dlp trên Termux (pip install yt-dlp)."}

    display_title = str(title or "").strip() or q

    is_lcd = str(target_type or "oled").strip().lower() == "lcd"
    try:
        eff_w = int(screen_width or 0)
        eff_h = int(screen_height or 0)
    except (TypeError, ValueError):
        eff_w, eff_h = 0, 0
    if is_lcd:
        if eff_w <= 0 or eff_h <= 0:
            eff_w, eff_h = LCD_SIZE, LCD_SIZE
    else:
        if eff_w <= 0 or eff_h <= 0:
            eff_w, eff_h = OLED_W, OLED_H

    with _STATE_LOCK:
        if _ACTIVE_SESSION is not None:
            _ACTIVE_SESSION.stop()
            _ACTIVE_SESSION = None
        session = _LocalStreamSession(
            query=q,
            robot_ip=ip,
            mode=m,
            invert=bool(invert),
            contrast=c,
            preset=p,
            title=display_title,
            target_type=target_type,
            screen_width=eff_w,
            screen_height=eff_h,
            audio_out=audio_out,
        )
        _ACTIVE_SESSION = session
        session.start()

    dim_lbl = f"{eff_w}×{eff_h}"
    mode_label = {
        "video": f"chỉ hình màu {dim_lbl}" if is_lcd else "chỉ hình OLED",
        "audio": "chỉ tiếng loa robot",
        "sync": f"hình màu {dim_lbl} kèm tiếng" if is_lcd else "hình OLED kèm tiếng",
    }[m]
    return 200, {
        "ok": True,
        "source": "termux",
        "engine": "local",
        "mode": m,
        "preset": p,
        "target_type": "lcd" if is_lcd else "oled",
        "screen_width": eff_w,
        "screen_height": eff_h,
        "fps": session.fps,
        "title": display_title,
        "robot_ip": ip,
        "message": f"Đang chiếu từ Mi 10S: '{display_title}' ({mode_label}).",
    }


def stop_local_stream() -> dict:
    """Stop any active Termux-local OLED/audio stream and send `XZV0`."""
    global _ACTIVE_SESSION
    stopped = False
    with _STATE_LOCK:
        if _ACTIVE_SESSION is not None:
            stopped = _ACTIVE_SESSION.active
            _ACTIVE_SESSION.stop()
            _ACTIVE_SESSION = None
    return {
        "ok": True,
        "stopped": stopped,
        "source": "termux",
        "message": (
            "Đã dừng phát OLED cục bộ trên Termux."
            if stopped
            else "Không có luồng OLED cục bộ nào đang chạy trên Termux."
        ),
    }


def get_local_stream_status() -> dict:
    """Return current status of the Termux-local OLED worker."""
    with _STATE_LOCK:
        if _ACTIVE_SESSION is not None and _ACTIVE_SESSION.active:
            return {
                "active": True,
                "title": _ACTIVE_SESSION.title,
                "mode": _ACTIVE_SESSION.mode,
                "preset": _ACTIVE_SESSION.preset,
                "fps": _ACTIVE_SESSION.fps,
                "elapsed_s": max(0, int(time.monotonic() - _ACTIVE_SESSION.started_at)),
                "engine": "local",
                "source": "termux",
            }
    return {
        "active": False,
        "title": "",
        "mode": "",
        "preset": DEFAULT_PRESET,
        "fps": DEFAULT_FPS,
        "elapsed_s": 0,
        "engine": "idle",
        "source": "termux",
    }
