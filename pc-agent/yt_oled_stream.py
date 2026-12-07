#!/usr/bin/env python3
"""Live YouTube (or local video) 1-bit 128x64 OLED + synced Robot Speaker streamer for Xiaozhi ESP32-S3.

Protocol (UDP port 8890):
  - Frame packet: b"XZV1" + 1024 bytes (128x64 MSB-first 1-bit monochrome, 1=lit)
  - Stop packet:  b"XZV0" (immediately restores normal robot eyes/face)

Audio sync (default ON via --robot-audio):
  - Extracts a clean 96 kbps ID3-free MP3 track from the same YouTube video
  - Serves it over a temporary local HTTP server and triggers POST /api/control {"action": "play_radio_url"}
  - Polls /api/status until is_playing==true so OLED video & robot speaker start in sync!

Usage:
  python3 yt_oled_stream.py "Nếu Em Còn Tồn Tại Trịnh Đình Quang" --ip 192.168.103.169
  python3 yt_oled_stream.py "Bad Apple" --no-audio
  python3 yt_oled_stream.py --demo --ip 192.168.103.169
"""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import http.server
import json
import math
import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

OLED_W = 128
OLED_H = 64
FRAME_BYTES = (OLED_W * OLED_H) // 8  # 1024 bytes
UDP_PORT = 8890
MAGIC_FRAME = b"XZV1"
MAGIC_STOP = b"XZV0"
CACHE_DIR = os.path.join(tempfile.gettempdir(), "xiaozhi_oled_cache")


def discover_robot_ip(timeout: float = 0.8) -> str | None:
    """Auto-discover Xiaozhi robot on active local /24 subnets via /api/status."""
    try:
        out = subprocess.check_output(["ip", "-4", "addr", "show"], text=True)
    except Exception:
        return None
    prefixes: list[tuple[str, int]] = []
    for m in re.finditer(r"inet (\d+\.\d+\.\d+)\.(\d+)/24", out):
        pref, host = m.group(1), int(m.group(2))
        if not pref.startswith(("127.", "172.")):
            prefixes.append((pref, host))

    def probe(args: tuple[str, int]) -> str | None:
        pref, idx = args
        ip = f"{pref}.{idx}"
        try:
            s = socket.create_connection((ip, 80), timeout=timeout)
            s.close()
            with urllib.request.urlopen(f"http://{ip}/api/status", timeout=1.5) as r:
                body = r.read().decode("utf-8", errors="ignore")
                if "free_sram_kb" in body or "state_label" in body:
                    return ip
        except Exception:
            pass
        return None

    tasks = [(p, i) for p, self_i in prefixes for i in range(1, 255) if i != self_i]
    with concurrent.futures.ThreadPoolExecutor(max_workers=64) as ex:
        for res in ex.map(probe, tasks):
            if res:
                return res
    return None


def get_local_ip_for(target_ip: str) -> str:
    """Return the local interface IP used to route packets to target_ip."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((target_ip, 80))
        return s.getsockname()[0]
    finally:
        s.close()


def _ytdlp_base_cmd() -> list[str]:
    cmd = ["yt-dlp", "--no-playlist"]
    for rt in ("node", "deno"):
        if subprocess.run(["which", rt], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
            cmd += ["--js-runtimes", rt]
            break
    return cmd


def prepare_media_files(query_or_url: str, need_audio: bool) -> tuple[str, str, str | None]:
    """Download/cache 360p video + optional 96kbps MP3 audio. Returns (title, video_path, mp3_path)."""
    os.makedirs(CACHE_DIR, exist_ok=True)
    if os.path.exists(query_or_url):
        title = os.path.basename(query_or_url)
        video_path = query_or_url
        key = hashlib.md5(os.path.abspath(video_path).encode()).hexdigest()[:12]
    else:
        target = query_or_url if re.match(r"^https?://", query_or_url) else f"ytsearch1:{query_or_url}"
        info_cmd = _ytdlp_base_cmd() + ["--print", "%(id)s\t%(title)s", "--skip-download", target]
        out = subprocess.check_output(info_cmd, text=True, stderr=subprocess.DEVNULL).strip().splitlines()
        if out and "\t" in out[0]:
            vid_id, title = out[0].split("\t", 1)
            key = re.sub(r"[^a-zA-Z0-9_-]", "", vid_id)[:16] or hashlib.md5(target.encode()).hexdigest()[:12]
        else:
            title = query_or_url
            key = hashlib.md5(target.encode()).hexdigest()[:12]

        video_path = os.path.join(CACHE_DIR, f"{key}.mp4")
        if not os.path.exists(video_path) or os.path.getsize(video_path) < 10_000:
            print(f"[OLED Stream] Downloading 360p media: {title} ...", flush=True)
            # Prefer muxed <=360p mp4, else merge <=360p video + audio
            fmt = "b[height<=360][ext=mp4]/bv*[height<=360]+ba/b[height<=480]/b" if need_audio else "bv*[height<=360]/b[height<=360]/b"
            dl_cmd = _ytdlp_base_cmd() + ["-q", "-f", fmt, "--merge-output-format", "mp4", "-o", video_path, target]
            subprocess.check_call(dl_cmd, stderr=subprocess.DEVNULL)

    mp3_path: str | None = None
    if need_audio:
        mp3_path = os.path.join(CACHE_DIR, f"{key}.mp3")
        if not os.path.exists(mp3_path) or os.path.getsize(mp3_path) < 4096:
            conv_cmd = [
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                "-i", video_path,
                "-vn", "-af", "highpass=f=180,volume=-4dB,alimiter=limit=0.85",
                "-ar", "24000", "-ac", "1", "-b:a", "96k",
                "-write_xing", "0", "-id3v2_version", "0",
                mp3_path,
            ]
            subprocess.check_call(conv_cmd)

    return title, video_path, mp3_path


def build_ffmpeg_cmd(stream_input: str, fps: int, contrast: float, invert: bool, duration: float | None, realtime_flag: bool = True) -> list[str]:
    """Build ffmpeg command that outputs raw 128x64 1-bit monob frames (1024 B/frame)."""
    vf_parts = [
        f"fps={fps}",
        f"scale={OLED_W}:{OLED_H}:force_original_aspect_ratio=decrease",
        f"pad={OLED_W}:{OLED_H}:(ow-iw)/2:(oh-ih)/2:black",
        "format=gray",
        f"eq=contrast={contrast:.2f}",
    ]
    if invert:
        vf_parts.append("negate")
    vf_parts.append("format=monob")

    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error"]
    if realtime_flag:
        cmd.append("-re")
    cmd += ["-i", stream_input]
    if duration and duration > 0:
        cmd += ["-t", str(duration)]
    cmd += ["-an", "-vf", ",".join(vf_parts), "-f", "rawvideo", "-pix_fmt", "monob", "pipe:1"]
    return cmd


def start_mp3_http_server(mp3_path: str) -> tuple[http.server.ThreadingHTTPServer, int]:
    """Start a lightweight HTTP server on an ephemeral port serving mp3_path at /audio.mp3."""
    with open(mp3_path, "rb") as f:
        mp3_bytes = f.read()

    class Mp3Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "audio/mpeg")
            self.send_header("Content-Length", str(len(mp3_bytes)))
            self.send_header("Connection", "close")
            self.end_headers()
            try:
                self.wfile.write(mp3_bytes)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def log_message(self, format: str, *args: object) -> None:
            return

    server = http.server.ThreadingHTTPServer(("0.0.0.0", 0), Mp3Handler)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    return server, port


def robot_api_control(ip: str, payload: dict) -> dict:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        f"http://{ip}/api/control",
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=4) as r:
        return json.loads(r.read().decode("utf-8", errors="ignore") or "{}")


def robot_api_status(ip: str) -> dict:
    with urllib.request.urlopen(f"http://{ip}/api/status", timeout=2) as r:
        return json.loads(r.read().decode("utf-8", errors="ignore") or "{}")


def make_demo_frame(t: float) -> bytes:
    """Generate a crisp 128x64 1-bit animated YouTube play-button + wave demo frame."""
    buf = bytearray(FRAME_BYTES)

    def set_px(x: int, y: int) -> None:
        if 0 <= x < OLED_W and 0 <= y < OLED_H:
            idx = y * 16 + (x >> 3)
            buf[idx] |= 0x80 >> (x & 7)

    bx0, by0, bx1, by1 = 42, 10, 86, 38
    for y in range(by0, by1 + 1):
        for x in range(bx0, bx1 + 1):
            dx = max(bx0 + 4 - x, 0, x - (bx1 - 4))
            dy = max(by0 + 4 - y, 0, y - (by1 - 4))
            if dx * dx + dy * dy <= 20:
                set_px(x, y)

    for y in range(17, 32):
        dy = abs(y - 24)
        span = max(0, 12 - int(dy * 1.6))
        for x in range(59, 59 + span):
            idx = y * 16 + (x >> 3)
            buf[idx] &= ~(0x80 >> (x & 7))

    for x in range(4, 124, 4):
        amp = int(7 + 7 * math.sin(t * 6.0 + x * 0.14))
        for y in range(61 - amp, 62):
            set_px(x, y)
            set_px(x + 1, y)

    return bytes(buf)


def send_stop(sock: socket.socket, ip: str, port: int = UDP_PORT) -> None:
    try:
        sock.sendto(MAGIC_STOP, (ip, port))
    except Exception:
        pass


def stream_demo(ip: str, fps: int, duration: float) -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    start = time.monotonic()
    frames = 0
    try:
        while time.monotonic() - start < duration:
            t = time.monotonic() - start
            sock.sendto(MAGIC_FRAME + make_demo_frame(t), (ip, UDP_PORT))
            frames += 1
            time.sleep(1.0 / max(1, fps))
    finally:
        send_stop(sock, ip)
        sock.close()
    return frames


def stream_youtube(
    query_or_url: str,
    ip: str,
    fps: int = 15,
    contrast: float = 1.35,
    invert: bool = False,
    duration: float | None = None,
    robot_audio: bool = True,
    volume: int | None = None,
) -> int:
    title, video_path, mp3_path = prepare_media_files(query_or_url, need_audio=robot_audio)
    print(f"[OLED Stream] Video: {title}", flush=True)

    http_srv: http.server.ThreadingHTTPServer | None = None
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

    if robot_audio and mp3_path:
        if volume is not None:
            try:
                robot_api_control(ip, {"action": "set_volume", "volume": max(0, min(100, volume))})
            except Exception:
                pass
        http_srv, port = start_mp3_http_server(mp3_path)
        local_ip = get_local_ip_for(ip)
        audio_url = f"http://{local_ip}:{port}/audio.mp3"
        print(f"[OLED Stream] Starting robot speaker audio: {audio_url}", flush=True)
        try:
            robot_api_control(ip, {"action": "play_radio_url", "url": audio_url})
        except Exception as e:
            print(f"[OLED Stream] Warning: failed to start robot audio ({e}), continuing video only.", flush=True)
        else:
            # Wait for robot audio pre-buffer to start playing so video & audio stay synced
            t0 = time.monotonic()
            while time.monotonic() - t0 < 8.0:
                try:
                    st = robot_api_status(ip)
                    if st.get("is_playing"):
                        break
                except Exception:
                    pass
                time.sleep(0.25)

    print(f"[OLED Stream] Streaming to {ip}:{UDP_PORT} @ {fps} FPS (Ctrl+C to stop)", flush=True)
    ff_cmd = build_ffmpeg_cmd(video_path, fps=fps, contrast=contrast, invert=invert, duration=duration, realtime_flag=True)
    proc = subprocess.Popen(ff_cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    stop_requested = False

    def handle_sig(_signum: int, _frame: object) -> None:
        nonlocal stop_requested
        stop_requested = True

    old_sigint = signal.signal(signal.SIGINT, handle_sig)
    old_sigterm = signal.signal(signal.SIGTERM, handle_sig)

    frames = 0
    try:
        assert proc.stdout is not None
        while not stop_requested:
            raw = proc.stdout.read(FRAME_BYTES)
            if len(raw) < FRAME_BYTES:
                break
            sock.sendto(MAGIC_FRAME + raw, (ip, UDP_PORT))
            frames += 1
    finally:
        signal.signal(signal.SIGINT, old_sigint)
        signal.signal(signal.SIGTERM, old_sigterm)
        proc.terminate()
        try:
            proc.wait(timeout=2)
        except Exception:
            proc.kill()
        send_stop(sock, ip)
        sock.close()
        if robot_audio:
            try:
                robot_api_control(ip, {"action": "stop_media"})
            except Exception:
                pass
        if http_srv:
            http_srv.shutdown()
            http_srv.server_close()

    print(f"[OLED Stream] Done ({frames} frames sent, audio stopped & robot face restored).", flush=True)
    return frames


def main() -> int:
    ap = argparse.ArgumentParser(description="Stream YouTube video + synced robot speaker audio to Xiaozhi.")
    ap.add_argument("query", nargs="?", help="YouTube URL, search query, or local video path")
    ap.add_argument("--ip", help="Robot IP (auto-discovered if omitted)")
    ap.add_argument("--fps", type=int, default=15, help="Target FPS (default: 15)")
    ap.add_argument("--contrast", type=float, default=1.35, help="Contrast boost (default: 1.35)")
    ap.add_argument("--invert", action="store_true", help="Invert black/white pixels")
    ap.add_argument("--duration", type=float, default=None, help="Limit stream duration in seconds")
    ap.add_argument("--no-audio", action="store_true", help="Stream video only (disable robot speaker audio)")
    ap.add_argument("--volume", type=int, default=None, help="Set robot speaker volume (0-100)")
    ap.add_argument("--demo", action="store_true", help="Send a 5-second YouTube OLED animation test")
    args = ap.parse_args()

    ip = args.ip or discover_robot_ip()
    if not ip:
        print("Error: Could not find Xiaozhi robot on LAN. Pass --ip <ROBOT_IP>.", file=sys.stderr)
        return 1

    if args.demo:
        dur = args.duration or 5.0
        n = stream_demo(ip, fps=args.fps, duration=dur)
        print(f"[OLED Demo] Sent {n} frames to {ip}:{UDP_PORT} and restored robot face.")
        return 0

    if not args.query:
        ap.error("Provide a YouTube URL/search query, or pass --demo")

    stream_youtube(
        args.query,
        ip=ip,
        fps=args.fps,
        contrast=args.contrast,
        invert=args.invert,
        duration=args.duration,
        robot_audio=not args.no_audio,
        volume=args.volume,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
