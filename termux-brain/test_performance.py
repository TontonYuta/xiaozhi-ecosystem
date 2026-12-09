"""Performance & latency optimization unit tests for Termux Brain."""

from __future__ import annotations

import io
import socket
import threading
import time
from unittest import mock

import pytest

import music_server
import oled_local_worker


def test_url_ttl_cache_hit_normalization_and_expiry():
    oled_local_worker.clear_url_cache()
    t0 = 1000.0
    oled_local_worker.set_cached_resolved_url(
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        "https://cdn.example/video.mp4",
        "https://cdn.example/audio.mp4",
        "Test Video",
        mode="sync",
        ttl_s=900.0,
        now=t0,
    )

    # Equivalent short YouTube URL hits the same normalized cache key
    hit = oled_local_worker.get_cached_resolved_url(
        "https://youtu.be/dQw4w9WgXcQ",
        mode="sync",
        now=t0 + 899.0,
    )
    assert hit == (
        "https://cdn.example/video.mp4",
        "https://cdn.example/audio.mp4",
        "Test Video",
    )

    # Expired at TTL boundary (900s)
    expired = oled_local_worker.get_cached_resolved_url(
        "https://youtu.be/dQw4w9WgXcQ",
        mode="sync",
        now=t0 + 900.0,
    )
    assert expired is None


def test_url_ttl_cache_max_64_entries():
    oled_local_worker.clear_url_cache()
    t0 = 2000.0
    for i in range(70):
        oled_local_worker.set_cached_resolved_url(
            f"song query {i}",
            f"https://cdn.example/v{i}.mp4",
            f"https://cdn.example/a{i}.mp4",
            f"Title {i}",
            mode="sync",
            ttl_s=900.0,
            now=t0 + i,
        )

    assert len(oled_local_worker._URL_CACHE) == oled_local_worker.URL_CACHE_MAX_ENTRIES
    # Oldest entries evicted, newest entry preserved
    assert oled_local_worker.get_cached_resolved_url("song query 0", mode="sync", now=t0 + 100) is None
    assert oled_local_worker.get_cached_resolved_url("song query 69", mode="sync", now=t0 + 100) == (
        "https://cdn.example/v69.mp4",
        "https://cdn.example/a69.mp4",
        "Title 69",
    )


def test_resolve_media_url_caches_ytdlp_result():
    oled_local_worker.clear_url_cache()
    fake_proc = mock.Mock(
        returncode=0,
        stdout="My Song Title\nhttps://rr1.googlevideo.com/videoplayback?id=1\n",
    )
    with (
        mock.patch.object(oled_local_worker, "_resolve_inprocess_android", return_value=None),
        mock.patch.object(oled_local_worker.subprocess, "run", return_value=fake_proc) as run_mock,
    ):
        first = oled_local_worker.resolve_media_url("Lofi Beats", mode="sync")
        second = oled_local_worker.resolve_media_url("  lofi   beats ", mode="sync")

    assert first == (
        "https://rr1.googlevideo.com/videoplayback?id=1",
        "https://rr1.googlevideo.com/videoplayback?id=1",
        "My Song Title",
    )
    assert second == first
    assert run_mock.call_count == 1
    called_cmd = run_mock.call_args[0][0]
    assert "--no-playlist" in called_cmd
    assert "--no-warnings" in called_cmd
    assert "--socket-timeout" in called_cmd
    assert called_cmd[called_cmd.index("--socket-timeout") + 1] == "8"


def test_build_ffmpeg_cmd_low_delay_flags_before_input():
    cmd = oled_local_worker.build_ffmpeg_cmd(
        ff_in="https://cdn.example/stream.mp4",
        mode="sync",
        mp3_path="/tmp/test.mp3",
        target_type="lcd",
        screen_width=240,
        screen_height=240,
    )
    i_idx = cmd.index("-i")
    pre_input = cmd[:i_idx]

    assert "-fflags" in pre_input
    assert pre_input[pre_input.index("-fflags") + 1] == "nobuffer"
    assert "-flags" in pre_input
    assert pre_input[pre_input.index("-flags") + 1] == "low_delay"
    assert "-probesize" in pre_input
    assert pre_input[pre_input.index("-probesize") + 1] == "65536"
    assert "-analyzeduration" in pre_input
    assert pre_input[pre_input.index("-analyzeduration") + 1] == "500000"


def test_build_ytdlp_cmd_fast_extraction_flags():
    cmd = oled_local_worker._build_ytdlp_cmd("nhac chill", "sync")
    assert "--no-playlist" in cmd
    assert "--no-warnings" in cmd
    assert "--socket-timeout" in cmd
    assert cmd[cmd.index("--socket-timeout") + 1] == "8"


def test_stream_lcd_frames_sets_tcp_nodelay_and_sndbuf():
    fake_sock = mock.MagicMock()
    sess = oled_local_worker._LocalStreamSession(
        query="test",
        robot_ip="192.168.1.50",
        mode="video",
        target_type="lcd",
    )
    # Minimal valid JPEG SOI..EOI frame
    jpeg_stream = io.BytesIO(b"\xff\xd8\x01\x02\xff\xd9")

    with mock.patch.object(oled_local_worker.socket, "create_connection", return_value=fake_sock):
        sess._stream_lcd_frames(jpeg_stream)

    fake_sock.setsockopt.assert_any_call(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    fake_sock.setsockopt.assert_any_call(socket.SOL_SOCKET, socket.SO_SNDBUF, 65536)


def test_music_server_per_ip_locks_prevent_head_of_line_blocking():
    slow_ip = "192.168.1.201"
    fast_ip = "192.168.1.202"
    assert music_server._get_robot_lock(slow_ip) is not music_server._get_robot_lock(fast_ip)
    assert music_server._get_robot_lock(slow_ip) is music_server._get_robot_lock(slow_ip)

    slow_entered = threading.Event()
    release_slow = threading.Event()

    class FakeResp:
        def __init__(self, body: bytes):
            self.status = 200
            self._body = body

        def read(self) -> bytes:
            return self._body

    class FakeConn:
        def __init__(self, host: str, port: int, timeout: float = 2.5):
            self.host = host

        def request(self, method: str, path: str, body=None, headers=None):
            if self.host == slow_ip:
                slow_entered.set()
                release_slow.wait(timeout=2.0)

        def getresponse(self):
            return FakeResp(f'{{"ip":"{self.host}"}}'.encode("utf-8"))

        def close(self):
            pass

    results: dict[str, tuple[int, str]] = {}

    def run_slow():
        results["slow"] = music_server._robot_request(slow_ip, "GET", "/api/status", timeout=1.0)

    with mock.patch.object(music_server.http.client, "HTTPConnection", FakeConn):
        t = threading.Thread(target=run_slow)
        t.start()
        assert slow_entered.wait(timeout=1.0)

        t0 = time.monotonic()
        fast_res = music_server._robot_request(fast_ip, "GET", "/api/status", timeout=1.0)
        elapsed = time.monotonic() - t0

        release_slow.set()
        t.join(timeout=2.0)

    assert fast_res[0] == 200
    assert elapsed < 0.25, f"Fast IP was blocked by slow IP lock ({elapsed:.3f}s)"
    assert results["slow"][0] == 200


def test_robot_request_retries_policy_get_status_vs_post_control():
    calls: list[tuple[str, str]] = []

    class FlakyConn:
        def __init__(self, host: str, port: int, timeout: float = 2.5):
            self.host = host

        def request(self, method: str, path: str, body=None, headers=None):
            calls.append((method, path))
            if method == "GET":
                raise OSError("offline")
            if len([c for c in calls if c[0] == "POST"]) == 1:
                raise OSError("transient")

        def getresponse(self):
            resp = mock.Mock()
            resp.status = 200
            resp.read.return_value = b'{"ok":true}'
            return resp

        def close(self):
            pass

    with mock.patch.object(music_server.http.client, "HTTPConnection", FlakyConn), \
         mock.patch.object(music_server.time, "sleep") as sleep_mock:
        # GET /api/status -> retries=1, fails immediately without sleep
        with pytest.raises(OSError):
            music_server._robot_request("192.168.1.210", "GET", "/api/status", timeout=0.5)
        assert calls == [("GET", "/api/status")]
        assert sleep_mock.call_count == 0

        # POST /api/control -> retries=2, succeeds on second attempt after 0.2s sleep
        status, body = music_server._robot_request(
            "192.168.1.210", "POST", "/api/control", b'{"action":"stop_media"}', timeout=0.5
        )
        assert status == 200
        assert body == '{"ok":true}'
        assert [c for c in calls if c[0] == "POST"] == [
            ("POST", "/api/control"),
            ("POST", "/api/control"),
        ]
        assert sleep_mock.call_count == 1
