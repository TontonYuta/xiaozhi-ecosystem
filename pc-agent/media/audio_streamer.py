"""Independent audio/music streaming module for Xiaozhi ESP32-S3 speaker.

Extracts a clean 96 kbps mono MP3 with mini-speaker anti-crackle filtering
(180Hz highpass + -4dB gain + limiter), serves it via an ephemeral HTTP server,
and controls playback on the robot via POST /api/control (play_radio_url / stop_media).
"""

from __future__ import annotations

import http.server
import os
import subprocess
import threading
import time

from .robot_client import get_local_ip_for, robot_api_control, robot_api_status
from .yt_resolver import CACHE_DIR

ANTI_CRACKLE_AF = "highpass=f=180,volume=-4dB,alimiter=limit=0.85"


def build_mp3_convert_cmd(src_path: str, dst_mp3_path: str, anti_crackle: bool = True) -> list[str]:
    """Build ffmpeg command to extract clean 24kHz mono 96kbps ID3-free MP3."""
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", src_path, "-vn"]
    if anti_crackle:
        cmd += ["-af", ANTI_CRACKLE_AF]
    cmd += [
        "-ar", "24000", "-ac", "1", "-b:a", "96k",
        "-write_xing", "0", "-id3v2_version", "0",
        dst_mp3_path,
    ]
    return cmd


def extract_clean_mp3(cache_key: str, src_path: str, anti_crackle: bool = True) -> str:
    """Convert media source to a cached anti-crackle MP3 file."""
    os.makedirs(CACHE_DIR, exist_ok=True)
    suffix = "clean" if anti_crackle else "raw"
    mp3_path = os.path.join(CACHE_DIR, f"{cache_key}_{suffix}.mp3")
    if not os.path.exists(mp3_path) or os.path.getsize(mp3_path) < 4096:
        subprocess.check_call(build_mp3_convert_cmd(src_path, mp3_path, anti_crackle=anti_crackle))
    return mp3_path


class RobotAudioSession:
    """Manages an isolated HTTP MP3 stream + playback lifecycle on the robot speaker."""

    def __init__(self, robot_ip: str, mp3_path: str, volume: int | None = None) -> None:
        self.robot_ip = robot_ip
        self.mp3_path = mp3_path
        self.volume = volume
        self._server: http.server.ThreadingHTTPServer | None = None
        self.audio_url: str = ""

    def _start_http_server(self) -> int:
        with open(self.mp3_path, "rb") as f:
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

        self._server = http.server.ThreadingHTTPServer(("0.0.0.0", 0), Mp3Handler)
        port = self._server.server_address[1]
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return port

    def start(self, wait_for_playback_sec: float = 8.0) -> bool:
        """Start audio playback on robot speaker; optionally wait until is_playing==true."""
        if self.volume is not None:
            try:
                robot_api_control(self.robot_ip, {"action": "set_volume", "volume": max(0, min(100, self.volume))})
            except Exception:
                pass

        port = self._start_http_server()
        local_ip = get_local_ip_for(self.robot_ip)
        self.audio_url = f"http://{local_ip}:{port}/audio.mp3"
        print(f"[Audio] Robot speaker stream: {self.audio_url}", flush=True)
        robot_api_control(self.robot_ip, {"action": "play_radio_url", "url": self.audio_url})

        if wait_for_playback_sec > 0:
            t0 = time.monotonic()
            while time.monotonic() - t0 < wait_for_playback_sec:
                try:
                    if robot_api_status(self.robot_ip).get("is_playing"):
                        return True
                except Exception:
                    pass
                time.sleep(0.25)
        return False

    def wait_until_finished(self, max_duration: float | None = None) -> None:
        """Block until the robot finishes playing the audio (used in audio-only mode)."""
        t0 = time.monotonic()
        while True:
            if max_duration and (time.monotonic() - t0) >= max_duration:
                break
            try:
                if not robot_api_status(self.robot_ip).get("is_playing"):
                    break
            except Exception:
                pass
            time.sleep(1.0)

    def stop(self) -> None:
        """Stop playback on robot and shut down temporary HTTP server."""
        try:
            robot_api_control(self.robot_ip, {"action": "stop_media"})
        except Exception:
            pass
        if self._server:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
