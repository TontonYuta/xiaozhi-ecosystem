"""Unit tests for modular Xiaozhi OLED video and robot audio streaming modules."""

import subprocess
from media import audio_streamer, oled_video


def test_demo_frame_format():
    frame = oled_video.make_demo_frame(0.5)
    assert len(frame) == 1024
    assert any(b != 0 for b in frame)
    assert any(b != 0xFF for b in frame)


def test_build_video_ffmpeg_cmd_flags():
    cmd = oled_video.build_video_ffmpeg_cmd(
        "/tmp/v.mp4", fps=12, contrast=1.4, invert=True, duration=5
    )
    assert "-t" in cmd and "5" in cmd
    assert "monob" in cmd
    vf = cmd[cmd.index("-vf") + 1]
    assert "fps=12" in vf
    assert "scale=128:64" in vf
    assert "negate" in vf
    assert vf.endswith("format=monob")


def test_build_mp3_convert_cmd_anti_crackle():
    cmd = audio_streamer.build_mp3_convert_cmd("/tmp/v.mp4", "/tmp/a.mp3", anti_crackle=True)
    assert "-vn" in cmd
    assert "-af" in cmd
    assert "highpass=f=180" in cmd[cmd.index("-af") + 1]
    assert "alimiter" in cmd[cmd.index("-af") + 1]
    assert "96k" in cmd


def test_build_mp3_convert_cmd_raw():
    cmd = audio_streamer.build_mp3_convert_cmd("/tmp/v.mp4", "/tmp/a.mp3", anti_crackle=False)
    assert "-af" not in cmd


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


def test_stream_manager_never_hardcodes_volume(monkeypatch):
    from media import stream_manager
    captured = {}

    class DummyProc:
        def poll(self):
            return None
        def send_signal(self, _sig):
            pass
        def wait(self, timeout=None):
            return 0

    def fake_popen(cmd, **_kwargs):
        captured["cmd"] = cmd
        return DummyProc()

    monkeypatch.setattr(stream_manager.subprocess, "Popen", fake_popen)
    msg = stream_manager.start_oled_stream("Video bat ky", mode="video")
    assert "Video bat ky" in msg
    assert "--volume" not in captured["cmd"]
    assert "--mode" in captured["cmd"] and "video" in captured["cmd"]
    assert "Đã dừng" in stream_manager.stop_oled_stream()
    assert "Thiếu tên" in stream_manager.start_oled_stream("   ")
