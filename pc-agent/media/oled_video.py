"""Independent 128x64 1-bit OLED live video streaming module (UDP port 8890).

Completely decoupled from audio playback: only encodes raw 1-bit frames (1024 B/frame)
and pushes UDP datagrams (XZV1 + 1024B frame, XZV0 to stop and restore robot face).
"""

from __future__ import annotations

import math
import signal
import socket
import subprocess
import time

OLED_W = 128
OLED_H = 64
FRAME_BYTES = (OLED_W * OLED_H) // 8  # 1024 bytes
UDP_PORT = 8890
MAGIC_FRAME = b"XZV1"
MAGIC_STOP = b"XZV0"


def build_video_ffmpeg_cmd(
    video_path: str,
    fps: int = 15,
    contrast: float = 1.35,
    invert: bool = False,
    duration: float | None = None,
    realtime_flag: bool = True,
) -> list[str]:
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
    cmd += ["-i", video_path]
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


def send_video_stop(sock: socket.socket, ip: str, port: int = UDP_PORT) -> None:
    try:
        sock.sendto(MAGIC_STOP, (ip, port))
    except Exception:
        pass


def stream_demo_video(ip: str, fps: int = 15, duration: float = 5.0) -> int:
    """Stream animated demo frames to robot OLED and restore face."""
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
        send_video_stop(sock, ip)
        sock.close()
    return frames


def stream_raw_video_stdout(
    stdout_stream,
    ip: str,
    fps: int = 15,
    pace_in_python: bool = True,
) -> int:
    """Read 1024-byte monob frames from an ffmpeg stdout pipe and push via UDP :8890."""
    print(f"[Video] Streaming OLED 128x64 to {ip}:{UDP_PORT} @ {fps} FPS (Ctrl+C to stop)", flush=True)
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    stop_requested = False

    def handle_sig(_signum: int, _frame: object) -> None:
        nonlocal stop_requested
        stop_requested = True

    old_sigint = signal.signal(signal.SIGINT, handle_sig)
    old_sigterm = signal.signal(signal.SIGTERM, handle_sig)

    frames = 0
    interval = 1.0 / max(1, fps)
    next_tick = time.monotonic()
    try:
        while not stop_requested:
            raw = stdout_stream.read(FRAME_BYTES)
            if len(raw) < FRAME_BYTES:
                break
            if pace_in_python:
                now = time.monotonic()
                if frames == 0:
                    next_tick = now
                else:
                    next_tick += interval
                    delay = next_tick - now
                    if delay > 0:
                        time.sleep(delay)
                    elif delay < -0.5:
                        next_tick = now
            sock.sendto(MAGIC_FRAME + raw, (ip, UDP_PORT))
            frames += 1
    finally:
        signal.signal(signal.SIGINT, old_sigint)
        signal.signal(signal.SIGTERM, old_sigterm)
        send_video_stop(sock, ip)
        sock.close()
    print(f"[Video] Done ({frames} frames sent, robot face restored).", flush=True)
    return frames


def stream_video_file(
    video_path: str,
    ip: str,
    fps: int = 15,
    contrast: float = 1.35,
    invert: bool = False,
    duration: float | None = None,
) -> int:
    """Stream a local/cached video file to robot OLED via UDP :8890."""
    ff_cmd = build_video_ffmpeg_cmd(video_path, fps=fps, contrast=contrast, invert=invert, duration=duration, realtime_flag=True)
    proc = subprocess.Popen(ff_cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        assert proc.stdout is not None
        return stream_raw_video_stdout(proc.stdout, ip=ip, fps=fps, pace_in_python=False)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=2)
        except Exception:
            proc.kill()
