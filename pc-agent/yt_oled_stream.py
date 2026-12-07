#!/usr/bin/env python3
"""Thin CLI composing independent Xiaozhi audio and OLED video streaming modules.

Modes:
  --mode video : OLED 128x64 1-bit live video only (UDP :8890)
  --mode audio : Robot speaker MP3 audio only (HTTP + /api/control)
  --mode sync  : Synced OLED video + robot speaker audio (default)

Examples:
  python3 yt_oled_stream.py "Bad Apple" --mode video
  python3 yt_oled_stream.py "Nếu Em Còn Tồn Tại" --mode audio --volume 42
  python3 yt_oled_stream.py "Nếu Em Còn Tồn Tại" --mode sync --volume 42
  python3 yt_oled_stream.py --demo
"""

from __future__ import annotations

import argparse
import sys

from media.audio_streamer import RobotAudioSession, extract_clean_mp3
from media.oled_video import UDP_PORT, stream_demo_video, stream_video_file
from media.robot_client import discover_robot_ip
from media.yt_resolver import resolve_media_source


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

    cache_key, title, media_path = resolve_media_source(query_or_url, need_audio=need_audio)
    print(f"[Xiaozhi Media] Title: {title} | Mode: {mode}", flush=True)

    audio_session: RobotAudioSession | None = None
    if need_audio:
        mp3_path = extract_clean_mp3(cache_key, media_path, anti_crackle=True)
        audio_session = RobotAudioSession(ip, mp3_path, volume=volume)

    frames = 0
    try:
        if audio_session:
            try:
                audio_session.start(wait_for_playback_sec=8.0)
            except Exception as e:
                print(f"[Audio] Warning: failed to start robot speaker ({e})", flush=True)
                audio_session = None

        if need_video:
            frames = stream_video_file(
                media_path, ip=ip, fps=fps, contrast=contrast, invert=invert, duration=duration
            )
        elif audio_session:
            print("[Audio] Playing audio-only on robot speaker (Ctrl+C to stop)...", flush=True)
            audio_session.wait_until_finished(max_duration=duration)
    finally:
        if audio_session:
            audio_session.stop()

    return frames


def main() -> int:
    ap = argparse.ArgumentParser(description="Xiaozhi modular OLED video & robot audio streamer.")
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
