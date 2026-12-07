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
    assert "--invert" not in captured["cmd"]
    assert "--contrast" in captured["cmd"] and "1.35" in captured["cmd"]
    assert "Đã dừng" in stream_manager.stop_oled_stream()
    assert "Thiếu tên" in stream_manager.start_oled_stream("   ")


def test_stream_manager_invert_contrast_and_status(monkeypatch):
    from media import stream_manager

    captured = {}

    class DummyProc:
        def __init__(self):
            self.rc = None

        def poll(self):
            return self.rc

        def send_signal(self, _sig):
            self.rc = 0

        def wait(self, timeout=None):
            return 0

    proc_ref = {}

    def fake_popen(cmd, **_kwargs):
        captured["cmd"] = cmd
        p = DummyProc()
        proc_ref["p"] = p
        return p

    monkeypatch.setattr(stream_manager.subprocess, "Popen", fake_popen)
    stream_manager.stop_oled_stream()

    idle = stream_manager.get_oled_stream_status()
    assert idle["active"] is False
    assert idle["source"] == "pc"

    stream_manager.start_oled_stream("Bad Apple", mode="sync", invert=True, contrast=1.75)
    assert "--invert" in captured["cmd"]
    assert "--contrast" in captured["cmd"]
    assert captured["cmd"][captured["cmd"].index("--contrast") + 1] == "1.75"
    assert "--volume" not in captured["cmd"]

    st = stream_manager.get_oled_stream_status()
    assert st["active"] is True
    assert st["title"] == "Bad Apple"
    assert st["mode"] == "sync"
    assert st["invert"] is True
    assert st["contrast"] == 1.75
    assert st["started_at"] > 0
    assert st["source"] == "pc"

    # Auto-detect exited subprocess
    proc_ref["p"].rc = 0
    exited = stream_manager.get_oled_stream_status()
    assert exited["active"] is False
    assert exited["title"] == ""


def test_stream_manager_lru_cache_cap(tmp_path):
    import os
    from media import stream_manager

    f1 = tmp_path / "oldest.mp3"
    f2 = tmp_path / "middle.mp3"
    f3 = tmp_path / "newest.mp3"
    f1.write_bytes(b"a" * 100)
    f2.write_bytes(b"b" * 100)
    f3.write_bytes(b"c" * 100)
    os.utime(f1, (1000, 1000))
    os.utime(f2, (2000, 2000))
    os.utime(f3, (3000, 3000))

    deleted = stream_manager.cleanup_cache(str(tmp_path), max_bytes=150)
    assert deleted == 2
    assert not f1.exists()
    assert not f2.exists()
    assert f3.exists()


def test_pc_agent_dispatch_oled_video_and_status(monkeypatch):
    import pc_agent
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
    stream_manager.stop_oled_stream()

    code, data = pc_agent.dispatch_command({"action": "oled_video_status"})
    assert code == 200
    assert data["ok"] is True
    assert data["active"] is False
    assert data["source"] == "pc"

    code, res = pc_agent.dispatch_command({
        "action": "oled_video",
        "target": "Lofi Hip Hop",
        "mode": "video",
        "invert": True,
        "contrast": 1.6,
    })
    assert code == 200
    assert res["ok"] is True
    assert "--invert" in captured["cmd"]
    assert captured["cmd"][captured["cmd"].index("--contrast") + 1] == "1.60"
    assert captured["cmd"][captured["cmd"].index("--mode") + 1] == "video"

    code, active_status = pc_agent.dispatch_command({"action": "oled_video_status"})
    assert code == 200
    assert active_status["ok"] is True
    assert active_status["active"] is True
    assert active_status["title"] == "Lofi Hip Hop"
    assert active_status["invert"] is True
    assert active_status["contrast"] == 1.6

    stream_manager.stop_oled_stream()
