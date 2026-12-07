#!/usr/bin/env python3
"""Thin CLI composing independent Xiaozhi live-pipe audio and OLED video modules.

Starts streaming in ~3-5 seconds even for multi-hour YouTube videos (zero full-file wait).
Never hardcodes songs or robot volume.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import threading

from media.audio_streamer import ANTI_CRACKLE_AF, RobotAudioSession
from media.oled_video import (
    OLED_H,
    OLED_W,
    UDP_PORT,
    stream_demo_video,
    stream_raw_video_stdout,
)
from media.robot_client import discover_robot_ip
from media.yt_resolver import CACHE_DIR, open_ytdlp_pipe, resolve_live_target


def run_stream(
    query_or_url: str,
    ip: str,
    mode: str = "sync",
    fps: int = 15,
    contrast: float = 1.35,
    invert: bool = False,
    duration: float | None = None,
    volume: int | None = None,
) -> int:
    need_audio = mode in ("audio", "sync")
    need_video = mode in ("video", "sync")

    cache_key, title, target, is_local = resolve_live_target(query_or_url)
    print(f"[Xiaozhi Media] Title: {title} | Mode: {mode} (live-pipe)", flush=True)

    ytdlp_proc: subprocess.Popen | None = None
    if is_local:
        ff_in = target
        ff_stdin = None
    else:
        ytdlp_proc = open_ytdlp_pipe(target, need_audio=need_audio)
        ff_in = "pipe:0"
        ff_stdin = ytdlp_proc.stdout

    mp3_path = os.path.join(CACHE_DIR, f"{cache_key}_live.mp3")
    if need_audio and os.path.exists(mp3_path):
        try:
            os.remove(mp3_path)
        except OSError:
            pass

    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", ff_in]
    if need_video:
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
        cmd += ["-map", "0:v:0", "-an"]
        if duration and duration > 0:
            cmd += ["-t", str(duration)]
        cmd += ["-vf", ",".join(vf_parts), "-f", "rawvideo", "-pix_fmt", "monob", "pipe:1"]

    if need_audio:
        cmd += ["-map", "0:a:0", "-vn"]
        if duration and duration > 0:
            cmd += ["-t", str(duration)]
        cmd += [
            "-af", ANTI_CRACKLE_AF,
            "-ar", "24000", "-ac", "1", "-b:a", "96k",
            "-write_xing", "0", "-id3v2_version", "0", "-flush_packets", "1",
            "-f", "mp3", mp3_path,
        ]

    ff_proc = subprocess.Popen(
        cmd,
        stdin=ff_stdin,
        stdout=subprocess.PIPE if need_video else subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    if ytdlp_proc and ytdlp_proc.stdout:
        ytdlp_proc.stdout.close()

    done_event = threading.Event()
    audio_session: RobotAudioSession | None = None
    frames = 0

    def _watch_ff() -> None:
        ff_proc.wait()
        done_event.set()

    threading.Thread(target=_watch_ff, daemon=True).start()

    try:
        if need_audio:
            audio_session = RobotAudioSession(ip, mp3_path, volume=volume, done_event=done_event)

            def _start_audio_bg() -> None:
                assert audio_session is not None
                if audio_session.wait_for_min_bytes(min_bytes=73728, timeout=25.0):
                    try:
                        audio_session.start(wait_for_playback_sec=0)
                    except Exception as e:
                        print(f"[Audio] Warning: failed to start robot speaker ({e})", flush=True)

            if need_video:
                # Start audio in parallel so pipe:1 is drained immediately (zero ffmpeg deadlock)
                threading.Thread(target=_start_audio_bg, daemon=True).start()
            else:
                _start_audio_bg()

        if need_video:
            assert ff_proc.stdout is not None
            frames = stream_raw_video_stdout(ff_proc.stdout, ip=ip, fps=fps, pace_in_python=True)
        elif audio_session:
            print("[Audio] Playing live audio-only on robot speaker...", flush=True)
            audio_session.wait_until_finished(max_duration=duration)
    finally:
        done_event.set()
        for p in (ff_proc, ytdlp_proc):
            if p:
                p.terminate()
                try:
                    p.wait(timeout=2)
                except Exception:
                    p.kill()
        if audio_session:
            audio_session.stop()

    return frames


def main() -> int:
    ap = argparse.ArgumentParser(description="Xiaozhi live-pipe OLED video & robot audio streamer.")
    ap.add_argument("query", nargs="?", help="YouTube URL, search query, or local media path")
    ap.add_argument("--ip", help="Robot IP (auto-discovered if omitted)")
    ap.add_argument("--mode", choices=["video", "audio", "sync"], default="sync", help="Stream mode (default: sync)")
    ap.add_argument("--no-audio", action="store_true", help="Alias for --mode video")
    ap.add_argument("--fps", type=int, default=15, help="Target OLED FPS (default: 15)")
    ap.add_argument("--contrast", type=float, default=1.35, help="OLED contrast boost (default: 1.35)")
    ap.add_argument("--invert", action="store_true", help="Invert OLED black/white pixels")
    ap.add_argument("--duration", type=float, default=None, help="Limit stream duration in seconds")
    ap.add_argument("--volume", type=int, default=None, help="Set robot speaker volume (0-100)")
    ap.add_argument("--demo", action="store_true", help="Send a 5-second YouTube OLED animation test")
    args = ap.parse_args()

    ip = args.ip or discover_robot_ip()
    if not ip:
        print("Error: Could not find Xiaozhi robot on LAN. Pass --ip <ROBOT_IP>.", file=sys.stderr)
        return 1

    if args.demo:
        n = stream_demo_video(ip, fps=args.fps, duration=args.duration or 5.0)
        print(f"[OLED Demo] Sent {n} frames to {ip}:{UDP_PORT} and restored robot face.")
        return 0

    if not args.query:
        ap.error("Provide a YouTube URL/search query, or pass --demo")

    mode = "video" if args.no_audio else args.mode
    run_stream(
        args.query,
        ip=ip,
        mode=mode,
        fps=args.fps,
        contrast=args.contrast,
        invert=args.invert,
        duration=args.duration,
        volume=args.volume,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
