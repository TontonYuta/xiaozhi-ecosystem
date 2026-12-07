#!/usr/bin/env python3
"""Live YouTube (or local video) 1-bit 128x64 OLED streamer for Xiaozhi ESP32-S3.

Protocol (UDP port 8890):
  - Frame packet: b"XZV1" + 1024 bytes (128x64 MSB-first 1-bit monochrome, 1=lit)
  - Stop packet:  b"XZV0" (immediately restores normal robot eyes/face)

Usage:
  python3 yt_oled_stream.py "Bad Apple" --ip 192.168.103.169
  python3 yt_oled_stream.py "https://www.youtube.com/watch?v=FtutLA63Cp8" --fps 15 --audio
  python3 yt_oled_stream.py --demo --ip 192.168.103.169
"""

from __future__ import annotations

import argparse
import concurrent.futures
import math
import os
import re
import signal
import socket
import subprocess
import sys
import time
import urllib.request

OLED_W = 128
OLED_H = 64
FRAME_BYTES = (OLED_W * OLED_H) // 8  # 1024 bytes
UDP_PORT = 8890
MAGIC_FRAME = b"XZV1"
MAGIC_STOP = b"XZV0"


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


def resolve_youtube_stream(query_or_url: str) -> tuple[str, str]:
    """Resolve YouTube URL or search query via yt-dlp to (title, direct_stream_url)."""
    if os.path.exists(query_or_url):
        return os.path.basename(query_or_url), query_or_url

    target = query_or_url if re.match(r"^https?://", query_or_url) else f"ytsearch1:{query_or_url}"
    cmd = [
        "yt-dlp",
        "--no-playlist",
        "-f",
        "best[height<=360][ext=mp4]/best[height<=480]/best",
        "--print",
        "%(title)s",
        "--get-url",
        target,
    ]
    out = subprocess.check_output(cmd, text=True, stderr=subprocess.PIPE).strip().splitlines()
    if len(out) < 2:
        raise RuntimeError(f"yt-dlp did not return title + stream URL for: {query_or_url}")
    return out[0].strip(), out[1].strip()


def build_ffmpeg_cmd(stream_url: str, fps: int, contrast: float, invert: bool, duration: float | None) -> list[str]:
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

    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-re", "-i", stream_url]
    if duration and duration > 0:
        cmd += ["-t", str(duration)]
    cmd += ["-an", "-vf", ",".join(vf_parts), "-f", "rawvideo", "-pix_fmt", "monob", "pipe:1"]
    return cmd


def make_demo_frame(t: float) -> bytes:
    """Generate a crisp 128x64 1-bit animated YouTube play-button + wave demo frame."""
    buf = bytearray(FRAME_BYTES)

    def set_px(x: int, y: int) -> None:
        if 0 <= x < OLED_W and 0 <= y < OLED_H:
            idx = y * 16 + (x >> 3)
            buf[idx] |= 0x80 >> (x & 7)

    # Rounded YouTube box centered at (64, 24), size 44x28
    bx0, by0, bx1, by1 = 42, 10, 86, 38
    for y in range(by0, by1 + 1):
        for x in range(bx0, bx1 + 1):
            # Round corners
            dx = max(bx0 + 4 - x, 0, x - (bx1 - 4))
            dy = max(by0 + 4 - y, 0, y - (by1 - 4))
            if dx * dx + dy * dy <= 20:
                set_px(x, y)

    # Cut out play triangle inside box
    for y in range(17, 32):
        dy = abs(y - 24)
        span = max(0, 12 - int(dy * 1.6))
        for x in range(59, 59 + span):
            idx = y * 16 + (x >> 3)
            buf[idx] &= ~(0x80 >> (x & 7))

    # Animated equalizer wave at bottom (y=44..61)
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
    play_audio_pc: bool = False,
) -> int:
    title, url = resolve_youtube_stream(query_or_url)
    print(f"[OLED Stream] Video: {title}")
    print(f"[OLED Stream] Target: {ip}:{UDP_PORT} @ {fps} FPS (Ctrl+C to stop)")

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    audio_proc: subprocess.Popen | None = None
    if play_audio_pc:
        try:
            audio_proc = subprocess.Popen(
                ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", url],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except FileNotFoundError:
            print("[OLED Stream] Warning: ffplay not found, streaming video only.")

    ff_cmd = build_ffmpeg_cmd(url, fps=fps, contrast=contrast, invert=invert, duration=duration)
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
        if audio_proc:
            audio_proc.terminate()
        send_stop(sock, ip)
        sock.close()
    print(f"[OLED Stream] Done ({frames} frames sent, robot face restored).")
    return frames


def main() -> int:
    ap = argparse.ArgumentParser(description="Stream YouTube video live to Xiaozhi 128x64 OLED.")
    ap.add_argument("query", nargs="?", help="YouTube URL, search query, or local video path")
    ap.add_argument("--ip", help="Robot IP (auto-discovered if omitted)")
    ap.add_argument("--fps", type=int, default=15, help="Target FPS (default: 15)")
    ap.add_argument("--contrast", type=float, default=1.35, help="Contrast boost (default: 1.35)")
    ap.add_argument("--invert", action="store_true", help="Invert black/white pixels")
    ap.add_argument("--duration", type=float, default=None, help="Limit stream duration in seconds")
    ap.add_argument("--audio", action="store_true", help="Also play audio on PC via ffplay")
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
        play_audio_pc=args.audio,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
