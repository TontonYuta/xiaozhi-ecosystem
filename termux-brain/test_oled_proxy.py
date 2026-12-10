"""Unit tests for Termux OLED fallback worker, OLED/PC proxy, and music_server routes."""

from __future__ import annotations

import io
import json
import os
import socket
import sys
import threading
import time
import urllib.request

import pytest

BUNDLE_DIR = os.path.dirname(os.path.abspath(__file__))
if BUNDLE_DIR not in sys.path:
    sys.path.insert(0, BUNDLE_DIR)

import music_server
import oled_local_worker
import oled_proxy


class _FakeHTTPResponse:
    def __init__(self, status: int, body: bytes):
        self.status = status
        self._body = body

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


@pytest.fixture(autouse=True)
def _reset_state(monkeypatch):
    oled_proxy._CACHED_AGENT = None
    oled_local_worker.stop_local_stream()
    yield
    oled_proxy._CACHED_AGENT = None
    oled_local_worker.stop_local_stream()


# ---------------------------------------------------------------------------
# oled_local_worker tests
# ---------------------------------------------------------------------------


def test_build_ffmpeg_cmd_sync_and_invert():
    cmd = oled_local_worker.build_ffmpeg_cmd(
        ff_in="pipe:0",
        mode="sync",
        mp3_path="/tmp/test.mp3",
        fps=15,
        contrast=1.5,
        invert=True,
    )
    assert "-pix_fmt" in cmd
    assert "monob" in cmd
    vf_idx = cmd.index("-vf")
    vf = cmd[vf_idx + 1]
    assert "scale=128:64" in vf
    assert "eq=contrast=1.50" in vf
    assert "negate" in vf
    assert "format=monob" in vf

    af_idx = cmd.index("-af")
    assert cmd[af_idx + 1] == oled_local_worker.ANTI_CRACKLE_AF
    assert "highpass=f=200" in cmd[af_idx + 1]
    assert "alimiter=limit=0.78" in cmd[af_idx + 1]
    assert "/tmp/test.mp3" in cmd


def test_build_ffmpeg_cmd_video_only_no_audio():
    cmd = oled_local_worker.build_ffmpeg_cmd(
        ff_in="pipe:0",
        mode="video",
        mp3_path="/tmp/unused.mp3",
        contrast=1.35,
        invert=False,
    )
    assert "-af" not in cmd
    assert "negate" not in cmd[cmd.index("-vf") + 1]


def test_prune_cache_lru_enforces_cap(tmp_path):
    f1 = tmp_path / "oldest.mp3"
    f2 = tmp_path / "middle.mp3"
    f3 = tmp_path / "newest.mp3"

    f1.write_bytes(b"a" * 600)
    f2.write_bytes(b"b" * 600)
    f3.write_bytes(b"c" * 600)

    now = time.time()
    os.utime(f1, (now - 300, now - 300))
    os.utime(f2, (now - 200, now - 200))
    os.utime(f3, (now - 100, now - 100))

    deleted = oled_local_worker.prune_cache(str(tmp_path), max_bytes=1000)
    assert deleted == 2
    assert not f1.exists()
    assert not f2.exists()
    assert f3.exists()


def test_local_worker_validation(monkeypatch):
    monkeypatch.setattr(music_server, "_LAST_ROBOT_IP", "")
    st, body = oled_local_worker.start_local_stream("", robot_ip="192.168.1.50")
    assert st == 400 and not body["ok"]

    st, body = oled_local_worker.start_local_stream("Bad Apple", robot_ip="")
    assert st == 400 and not body["ok"]


def test_local_worker_streams_udp_frames_and_sends_xzv0(monkeypatch):
    received: list[bytes] = []
    srv = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    srv.bind(("127.0.0.1", 0))
    srv.settimeout(2.0)
    udp_port = srv.getsockname()[1]

    def _recv_loop():
        while True:
            try:
                data, _ = srv.recvfrom(4096)
                received.append(data)
                if data == oled_local_worker.MAGIC_STOP:
                    break
            except socket.timeout:
                break

    t = threading.Thread(target=_recv_loop, daemon=True)
    t.start()

    monkeypatch.setattr(oled_local_worker, "UDP_PORT", udp_port)
    sess = oled_local_worker._LocalStreamSession(
        query="test",
        robot_ip="127.0.0.1",
        mode="video",
        fps=60,
    )
    fake_stdout = io.BytesIO(b"\xaa" * 1024 + b"\x55" * 1024)
    sess._stream_frames(fake_stdout)
    oled_local_worker._send_udp_stop("127.0.0.1", port=udp_port)
    t.join(timeout=2.0)
    srv.close()

    frame_pkts = [p for p in received if p.startswith(b"XZV1")]
    stop_pkts = [p for p in received if p == b"XZV0"]
    assert len(frame_pkts) == 2
    assert len(frame_pkts[0]) == 4 + 1024
    assert len(stop_pkts) >= 1


def test_local_worker_ephemeral_audio_prebuffer_and_control(monkeypatch, tmp_path):
    mp3_path = tmp_path / "live.mp3"
    mp3_path.write_bytes(b"\xff\xfb" * (oled_local_worker.PREBUFFER_BYTES // 2 + 10))

    posted: list[tuple[str, dict]] = []
    fetched_audio = []

    def _fake_post(robot_ip: str, payload: dict, timeout: float = 4.0) -> bool:
        posted.append((robot_ip, payload))
        if payload.get("action") == "play_radio_url":
            with urllib.request.urlopen(payload["url"], timeout=2) as resp:
                fetched_audio.append(resp.read(1024))
        return True

    monkeypatch.setattr(oled_local_worker, "_post_robot_control", _fake_post)
    monkeypatch.setattr(oled_local_worker, "_get_local_ip_for", lambda _ip: "127.0.0.1")

    sess = oled_local_worker._LocalStreamSession(query="lofi", robot_ip="192.168.1.99", mode="audio")
    sess.done_event.set()
    sess._wait_and_trigger_audio(str(mp3_path))
    try:
        assert len(posted) == 1
        assert posted[0][0] == "192.168.1.99"
        assert posted[0][1]["action"] == "play_radio_url"
        assert posted[0][1]["url"].startswith("http://127.0.0.1:")
        assert fetched_audio and len(fetched_audio[0]) == 1024
    finally:
        sess.stop()


def test_local_worker_state_tracking(monkeypatch):
    monkeypatch.setattr(oled_local_worker.shutil, "which", lambda _cmd: "/usr/bin/fake")

    def _fake_run(self):
        while not self.stop_event.is_set():
            time.sleep(0.02)
        self.active = False

    monkeypatch.setattr(oled_local_worker._LocalStreamSession, "_run", _fake_run)
    monkeypatch.setattr(oled_local_worker, "_send_udp_stop", lambda *_a, **_kw: None)

    st, body = oled_local_worker.start_local_stream(
        "Lofi Girl", robot_ip="192.168.1.77", mode="sync", invert=True, contrast=1.6
    )
    assert st == 200
    assert body["ok"] is True
    assert body["source"] == "termux"

    status = oled_local_worker.get_local_stream_status()
    assert status["active"] is True
    assert status["title"] == "Lofi Girl"
    assert status["mode"] == "sync"
    assert status["source"] == "termux"
    assert status["fps"] == oled_local_worker.DEFAULT_FPS

    stop_res = oled_local_worker.stop_local_stream()
    assert stop_res["ok"] is True
    assert stop_res["stopped"] is True
    assert oled_local_worker.get_local_stream_status()["active"] is False


# ---------------------------------------------------------------------------
# oled_proxy tests
# ---------------------------------------------------------------------------


def test_proxy_start_prefers_pc_agent(monkeypatch):
    monkeypatch.setattr(oled_proxy, "_pc_enabled", lambda: True)
    captured: list[dict] = []

    def _fake_post(payload: dict, timeout: float = 5.0):
        captured.append(payload)
        return 200, {"ok": True, "message": "PC started"}

    monkeypatch.setattr(oled_proxy, "_post_pc_agent", _fake_post)

    st, body = oled_proxy.start_oled_video_from_app(
        {"query": "Bad Apple", "mode": "video", "invert": True, "contrast": 1.8},
        robot_ip="192.168.1.50",
    )
    assert st == 200
    assert body["ok"] is True
    assert body["source"] == "pc"
    assert captured == [
        {
            "action": "oled_video",
            "target": "Bad Apple",
            "value": "video",
            "mode": "video",
            "invert": True,
            "contrast": 1.8,
        }
    ]


def test_proxy_start_falls_back_to_termux_when_pc_offline(monkeypatch):
    monkeypatch.setattr(oled_proxy, "_pc_enabled", lambda: True)
    monkeypatch.setattr(oled_proxy, "discover_pc_agent", lambda timeout=0.9: None)
    fallback_calls: list[dict] = []

    def _fake_local(query, robot_ip=None, mode="sync", invert=False, contrast=1.35, preset="detail", title=""):
        fallback_calls.append(
            {
                "query": query,
                "robot_ip": robot_ip,
                "mode": mode,
                "invert": invert,
                "contrast": contrast,
                "preset": preset,
            }
        )
        return 200, {"ok": True, "source": "termux", "mode": mode, "title": query}

    monkeypatch.setattr(oled_local_worker, "start_local_stream", _fake_local)

    st, body = oled_proxy.start_oled_video_from_app(
        {"query": "Nhạc Chill", "mode": "sync", "invert": False, "contrast": 1.4},
        robot_ip="192.168.1.88",
    )
    assert st == 200
    assert body["source"] == "termux"
    assert fallback_calls == [
        {
            "query": "Nhạc Chill",
            "robot_ip": "192.168.1.88",
            "mode": "sync",
            "invert": False,
            "contrast": 1.4,
            "preset": "detail",
        }
    ]


def test_proxy_start_returns_503_when_no_pc_and_no_robot_ip(monkeypatch):
    monkeypatch.setattr(oled_proxy, "_pc_enabled", lambda: True)
    monkeypatch.setattr(oled_proxy, "discover_pc_agent", lambda timeout=0.9: None)
    st, body = oled_proxy.start_oled_video_from_app({"query": "Test"}, robot_ip="")
    assert st == 503
    assert body["ok"] is False


def test_proxy_skips_pc_when_disabled_in_settings(monkeypatch):
    monkeypatch.setattr(oled_proxy, "_pc_enabled", lambda: False)
    called_local: list[dict] = []
    monkeypatch.setattr(
        oled_local_worker,
        "start_local_stream",
        lambda **kw: (called_local.append(kw) or (200, {"ok": True, "source": "termux"})),
    )
    st, body = oled_proxy.start_oled_video_from_app(
        {"query": "Bad Apple", "mode": "sync", "preset": "anime", "title": "Bad Apple!!"},
        robot_ip="192.168.103.169",
    )
    assert st == 200
    assert body["source"] == "termux"
    assert called_local[0]["preset"] == "anime"
    assert called_local[0]["title"] == "Bad Apple!!"
    assert oled_proxy.get_pc_status()["disabled"] is True


def test_proxy_stop_stops_both_local_and_pc(monkeypatch):
    monkeypatch.setattr(oled_proxy, "_pc_enabled", lambda: True)
    called = {"local": False, "pc": False}

    def _fake_stop_local():
        called["local"] = True
        return {"ok": True, "stopped": True, "source": "termux", "message": "Stopped local"}

    monkeypatch.setattr(oled_local_worker, "stop_local_stream", _fake_stop_local)
    monkeypatch.setattr(oled_proxy, "discover_pc_agent", lambda timeout=0.9: ("192.168.1.10", 8765))

    def _fake_post(payload: dict, timeout: float = 5.0):
        assert payload == {"action": "oled_video_stop"}
        called["pc"] = True
        return 200, {"ok": True, "message": "Stopped PC"}

    monkeypatch.setattr(oled_proxy, "_post_pc_agent", _fake_post)

    st, body = oled_proxy.stop_oled_video_from_app()
    assert st == 200
    assert body["ok"] is True
    assert body["stopped_local"] is True
    assert body["stopped_pc"] is True
    assert called == {"local": True, "pc": True}


def test_proxy_oled_status_termux_pc_and_idle(monkeypatch):
    monkeypatch.setattr(oled_proxy, "_pc_enabled", lambda: True)
    # 1. Local active wins
    monkeypatch.setattr(
        oled_local_worker,
        "get_local_stream_status",
        lambda: {"active": True, "title": "Termux Vid", "mode": "sync", "preset": "detail", "fps": 18, "elapsed_s": 5, "source": "termux"},
    )
    st_local = oled_proxy.get_oled_video_status()
    assert st_local["active"] is True
    assert st_local["title"] == "Termux Vid"
    assert st_local["source"] == "termux"

    # 2. Local inactive -> PC active
    monkeypatch.setattr(
        oled_local_worker,
        "get_local_stream_status",
        lambda: {"active": False, "title": "", "mode": "", "source": "termux"},
    )
    monkeypatch.setattr(oled_proxy, "discover_pc_agent", lambda timeout=0.9: ("192.168.1.10", 8765))
    monkeypatch.setattr(
        oled_proxy,
        "_post_pc_agent",
        lambda payload, timeout=2.5: (200, {"ok": True, "active": True, "title": "PC Vid", "mode": "video"}),
    )
    st_pc = oled_proxy.get_oled_video_status()
    assert st_pc["active"] is True
    assert st_pc["title"] == "PC Vid"
    assert st_pc["source"] == "pc"

    # 3. Both inactive -> idle
    monkeypatch.setattr(oled_proxy, "discover_pc_agent", lambda timeout=0.9: None)
    assert oled_proxy.get_oled_video_status()["active"] is False


def test_proxy_get_pc_status_online_and_offline(monkeypatch):
    monkeypatch.setattr(oled_proxy, "_pc_enabled", lambda: True)
    monkeypatch.setattr(oled_proxy, "discover_pc_agent", lambda timeout=0.9: ("192.168.1.20", 8765))
    monkeypatch.setattr(
        oled_proxy.urllib.request,
        "urlopen",
        lambda req, timeout=2.0: _FakeHTTPResponse(
            200, json.dumps({"ok": True, "name": "Yuta-PC", "os": "Linux"}).encode("utf-8")
        ),
    )
    st_on = oled_proxy.get_pc_status()
    assert st_on["online"] is True
    assert st_on["name"] == "Yuta-PC"
    assert st_on["os"] == "Linux"
    assert st_on["ip"] == "192.168.1.20"
    assert st_on["port"] == 8765
    assert len(st_on["pcs"]) == 1

    monkeypatch.setattr(oled_proxy, "discover_pc_agent", lambda timeout=0.9: None)
    st_off = oled_proxy.get_pc_status()
    assert st_off["online"] is False
    assert st_off["ip"] == ""
    assert st_off["port"] == 0


def test_proxy_pc_quick_whitelist_and_safety(monkeypatch):
    forwarded: list[dict] = []

    def _fake_post(payload: dict, timeout: float = 5.0):
        forwarded.append(payload)
        return 200, {"ok": True, "message": "done"}

    monkeypatch.setattr(oled_proxy, "_post_pc_agent", _fake_post)

    # Allowed actions
    st, _ = oled_proxy.proxy_pc_quick({"action": "media", "value": "play_pause"})
    assert st == 200
    st, _ = oled_proxy.proxy_pc_quick({"action": "volume", "value": "up"})
    assert st == 200
    st, _ = oled_proxy.proxy_pc_quick({"action": "power", "target": "lock"})
    assert st == 200
    st, _ = oled_proxy.proxy_pc_quick({"action": "status"})
    assert st == 200
    st, _ = oled_proxy.proxy_pc_quick({"action": "brightness", "value": "up"})
    assert st == 200
    st, _ = oled_proxy.proxy_pc_quick({"action": "open", "target": "chrome"})
    assert st == 200
    st, _ = oled_proxy.proxy_pc_quick({"action": "focus_mode", "value": "on"})
    assert st == 200
    st, _ = oled_proxy.proxy_pc_quick({"action": "read_clipboard"})
    assert st == 200
    st, _ = oled_proxy.proxy_pc_quick({"action": "play_youtube", "target": "lofi"})
    assert st == 200
    st, _ = oled_proxy.proxy_pc_quick({"action": "power", "target": "sleep"})
    assert st == 200
    assert len(forwarded) == 10

    # Disallowed power subcommands
    st, body = oled_proxy.proxy_pc_quick({"action": "power", "target": "shutdown"})
    assert st == 403 and body["ok"] is False

    # Disallowed action
    st, body = oled_proxy.proxy_pc_quick({"action": "shell", "value": "rm -rf /"})
    assert st == 400 and body["ok"] is False


def test_multi_pc_registry_register_select_resolve(monkeypatch):
    monkeypatch.setattr(oled_proxy, "_PC_REGISTRY", {})
    monkeypatch.setattr(oled_proxy, "_ACTIVE_PC_ID", "")

    e1 = oled_proxy.register_pc({"name": "WorkWin", "os": "Windows", "ip": "192.168.1.10", "port": 8765})
    e2 = oled_proxy.register_pc({"name": "MacBook", "os": "Darwin", "ip": "192.168.1.20", "port": 8765})
    assert e1["active"] is True
    assert e2["online"] is True

    pcs = oled_proxy.list_pcs()
    assert len(pcs) == 2

    # Default resolves to active PC (WorkWin)
    assert oled_proxy.resolve_pc() == ("192.168.1.10", 8765)
    # Hint resolves by name or OS
    assert oled_proxy.resolve_pc("macbook") == ("192.168.1.20", 8765)
    assert oled_proxy.resolve_pc("darwin") == ("192.168.1.20", 8765)

    ok, msg = oled_proxy.select_pc("MacBook")
    assert ok is True and "MacBook" in msg
    assert oled_proxy.resolve_pc() == ("192.168.1.20", 8765)


# ---------------------------------------------------------------------------
# music_server update_app_from_github tests
# ---------------------------------------------------------------------------


def test_update_app_from_github_atomic_success(monkeypatch, tmp_path):
    fake_files = {
        "companion_ui.html": b"<!doctype html><html><body>Updated Companion UI</body></html>",
        "mcp_config.py": b"# updated mcp_config\nENABLED = True\nprint(ENABLED)\n",
        "oled_proxy.py": b"# updated oled_proxy\nVALUE = 42\nprint(VALUE)\n",
        "oled_local_worker.py": b"# updated oled_local_worker\nOK = True\nprint(OK)\n",
        "reminder_tts.py": b"# updated reminder_tts\nVOICE = 'vi-VN-HoaiMyNeural'\n",
        "music_server.py": b"# updated music_server\nPORT = 8888\nprint(PORT)\n",
        "termux_bridge.py": b"# updated termux_bridge\nBRIDGE = 1\nprint(BRIDGE)\n",
    }

    def _fake_urlopen(req, timeout=15.0):
        fname = req.full_url.rsplit("/", 1)[-1]
        return _FakeHTTPResponse(200, fake_files.get(fname, f"# updated {fname}\nOK = True\nprint(OK)\n".encode("utf-8")))

    monkeypatch.setattr(music_server.urllib.request, "urlopen", _fake_urlopen)

    st, body = music_server.update_app_from_github(target_dir=str(tmp_path))
    assert st == 200
    assert body["ok"] is True
    assert "Đã cập nhật App" in body["message"]
    for fname, expected in fake_files.items():
        assert (tmp_path / fname).read_bytes() == expected


def test_update_app_from_github_rejects_broken_python_without_overwriting(monkeypatch, tmp_path):
    existing = tmp_path / "oled_proxy.py"
    existing.write_bytes(b"ORIGINAL = True\n")

    def _fake_urlopen(req, timeout=15.0):
        fname = req.full_url.rsplit("/", 1)[-1]
        if fname == "oled_proxy.py":
            return _FakeHTTPResponse(200, b"def broken(:\n    pass # invalid syntax payload")
        return _FakeHTTPResponse(200, b"# valid content long enough to pass length check\nX = 1\n")

    monkeypatch.setattr(music_server.urllib.request, "urlopen", _fake_urlopen)

    st, body = music_server.update_app_from_github(target_dir=str(tmp_path))
    assert st == 502
    assert body["ok"] is False
    # Existing file untouched
    assert existing.read_bytes() == b"ORIGINAL = True\n"


def test_load_youtube_splash_jpeg_wide_and_round():
    oled_local_worker._SPLASH_CACHE.clear()
    wide = oled_local_worker.load_youtube_splash_jpeg(284, 240)
    assert wide is not None and wide[:2] == b"\xff\xd8" and len(wide) > 1000
    rnd = oled_local_worker.load_youtube_splash_jpeg(240, 240)
    assert rnd is not None and rnd[:2] == b"\xff\xd8" and len(rnd) > 1000
    assert wide != rnd


def test_video_audio_out_phone_hifi_stereo_and_20fps():
    cmd = oled_local_worker.build_ffmpeg_cmd(
        ff_in="https://example.com/v.mp4",
        mode="sync",
        mp3_path="/tmp/hifi.mp3",
        fps=20,
        target_type="lcd",
        screen_width=284,
        screen_height=240,
        audio_out="phone",
    )
    assert "-af" not in cmd
    assert cmd[cmd.index("-ac") + 1] == "2"
    assert cmd[cmd.index("-b:a") + 1] == "128k"
    sess = oled_local_worker._LocalStreamSession(
        query="test", robot_ip="192.168.236.127", mode="sync",
        target_type="lcd", screen_width=284, screen_height=240, audio_out="phone",
    )
    assert sess.fps == 15


