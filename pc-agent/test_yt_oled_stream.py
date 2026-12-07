"""Unit tests for yt_oled_stream.py."""

import subprocess
import yt_oled_stream as yos


def test_demo_frame_format():
    frame = yos.make_demo_frame(0.5)
    assert len(frame) == 1024
    # Must contain both lit (1) and dark (0) pixels
    assert any(b != 0 for b in frame)
    assert any(b != 0xFF for b in frame)


def test_build_ffmpeg_cmd_flags():
    cmd = yos.build_ffmpeg_cmd("https://example.com/v.mp4", fps=12, contrast=1.4, invert=True, duration=5)
    assert "-t" in cmd and "5" in cmd
    assert "monob" in cmd
    vf = cmd[cmd.index("-vf") + 1]
    assert "fps=12" in vf
    assert "scale=128:64" in vf
    assert "negate" in vf
    assert vf.endswith("format=monob")


def test_ffmpeg_generates_exact_1024_byte_monob_frames():
    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "testsrc=duration=0.25:size=320x240:rate=12",
        "-vf", "scale=128:64,format=monob",
        "-f", "rawvideo", "-pix_fmt", "monob", "pipe:1",
    ]
    out = subprocess.check_output(cmd)
    assert len(out) >= 1024 * 2
    assert len(out) % 1024 == 0
