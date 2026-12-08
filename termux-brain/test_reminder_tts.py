#!/usr/bin/env python3
"""Unit tests for reminder_tts.py and 3-mode repeat playlist control."""

import json
import os
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import music_server  # noqa: E402
import reminder_tts  # noqa: E402


class TestReminderTts(unittest.TestCase):
    def test_sanitize_rid_and_path(self):
        self.assertEqual(reminder_tts.sanitize_rid("../abc_123-!@#"), "abc_123-")
        p = reminder_tts.reminder_mp3_path("/tmp/cache", "abc123")
        self.assertEqual(p, "/tmp/cache/rem_abc123.mp3")

    def test_build_reminder_mp3_voice_and_chime(self):
        with tempfile.TemporaryDirectory() as td:
            def fake_run(cmd, **kwargs):
                # Write dummy >512 byte output file at last argument
                out = cmd[-1]
                with open(out, "wb") as f:
                    f.write(b"ID3" + b"\x00" * 1024)
                res = MagicMock()
                res.returncode = 0
                return res

            with patch.object(reminder_tts.subprocess, "run", side_effect=fake_run):
                out = reminder_tts.build_reminder_mp3("r1", "Uống thuốc nhé", td)
                self.assertIsNotNone(out)
                self.assertTrue(os.path.isfile(out))
                self.assertTrue(out.endswith("rem_r1.mp3"))

    def test_build_reminder_mp3_offline_chime_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            def fake_run(cmd, **kwargs):
                res = MagicMock()
                if "edge_tts" in cmd:
                    res.returncode = 1
                    return res
                out = cmd[-1]
                with open(out, "wb") as f:
                    f.write(b"RIFF" + b"\x00" * 1024)
                res.returncode = 0
                return res

            with patch.object(reminder_tts.subprocess, "run", side_effect=fake_run):
                out = reminder_tts.build_reminder_mp3("r2", "Họp nhóm", td)
                self.assertIsNotNone(out)
                self.assertTrue(os.path.isfile(out))

    def test_announce_reminder_on_robot_posts_play_radio_url(self):
        with tempfile.TemporaryDirectory() as td:
            mp3 = reminder_tts.reminder_mp3_path(td, "abc99")
            with open(mp3, "wb") as f:
                f.write(b"ID3" + b"\x00" * 1024)

            captured = {}

            class _FakeResp:
                status = 200
                def __enter__(self):
                    return self
                def __exit__(self, *a):
                    return False
                def read(self):
                    return b'{"ok": true}'

            def fake_urlopen(req, timeout=4.0):
                captured["url"] = req.full_url
                captured["body"] = json.loads(req.data.decode("utf-8"))
                return _FakeResp()

            with patch.object(reminder_tts, "_resolve_local_ip", return_value="192.168.103.8"), \
                 patch.object(reminder_tts.urllib.request, "urlopen", side_effect=fake_urlopen):
                ok = reminder_tts.announce_reminder_on_robot(
                    "abc99", "Tắt bếp", td, robot_ip="192.168.103.169", server_port=8888
                )
            self.assertTrue(ok)
            self.assertEqual(captured["url"], "http://192.168.103.169/api/control")
            self.assertEqual(captured["body"]["action"], "play_radio_url")
            self.assertEqual(
                captured["body"]["url"],
                "http://192.168.103.8:8888/reminder_audio/abc99.mp3",
            )


class TestRepeatModeAndLibraryFilter(unittest.TestCase):
    def setUp(self):
        with music_server._PL_LOCK:
            music_server._PL_STATE.update({
                "active": False,
                "shuffle": False,
                "repeat_one": False,
                "repeat_mode": "off",
                "queue": [],
                "index": 0,
                "skip": False,
                "stop": False,
            })

    def test_cycle_repeat_off_all_one_off(self):
        with patch.object(music_server.threading, "Thread"):
            r1 = music_server.control_playlist({"action": "cycle_repeat"})
            self.assertEqual(r1["repeat_mode"], "all")
            self.assertFalse(r1["repeat_one"])

            r2 = music_server.control_playlist({"action": "toggle_repeat"})
            self.assertEqual(r2["repeat_mode"], "one")
            self.assertTrue(r2["repeat_one"])

            r3 = music_server.control_playlist({"action": "cycle_repeat"})
            self.assertEqual(r3["repeat_mode"], "off")
            self.assertFalse(r3["repeat_one"])

    def test_reminder_mp3_excluded_from_music_library(self):
        with tempfile.TemporaryDirectory() as td:
            with open(os.path.join(td, "rem_abc123.mp3"), "wb") as f:
                f.write(b"\x00" * 1024)
            with open(os.path.join(td, "song1.mp3"), "wb") as f:
                f.write(b"\x00" * 1024)
            with patch.object(music_server, "CACHE_DIR", td):
                items, raw_count, _ = music_server._list_cached_items()
            self.assertEqual(raw_count, 1)
            self.assertEqual([i["id"] for i in items], ["song1"])

    def test_update_app_files_includes_reminder_tts(self):
        self.assertIn("reminder_tts.py", music_server.UPDATE_APP_FILES)


class TestMultiRobotSwitcher(unittest.TestCase):
    def test_register_select_rename_delete_robots(self):
        with tempfile.TemporaryDirectory() as td:
            rpath = os.path.join(td, "robots.json")
            ippath = os.path.join(td, "last_robot_ip.txt")
            with patch.object(music_server, "ROBOTS_PATH", rpath), \
                 patch.object(music_server, "LAST_ROBOT_IP_PATH", ippath), \
                 patch.object(music_server, "_ROBOTS", {}), \
                 patch.object(music_server, "_LAST_ROBOT_IP", ""):
                music_server._register_robot("192.168.103.169", {"display_mode": "clock", "ssid": "Mi 10S"})
                music_server._register_robot("192.168.103.64", {"display_mode": "", "ssid": "Mi 10S"})
                robots = music_server.list_robots()
                types = {r["ip"]: r["type"] for r in robots}
                self.assertEqual(types["192.168.103.169"], "oled")
                self.assertEqual(types["192.168.103.64"], "lcd")

                with patch.object(music_server, "_robot_request", return_value=(200, '{"ip":"192.168.103.64","ssid":"Mi 10S","display_mode":""}')):
                    res = music_server.mutate_robots({"action": "select", "ip": "192.168.103.64"})
                self.assertTrue(res["ok"])
                self.assertEqual(music_server._LAST_ROBOT_IP, "192.168.103.64")

                r_ren = music_server.mutate_robots({"action": "rename", "ip": "192.168.103.64", "name": "Moji Tròn"})
                self.assertTrue(r_ren["ok"])
                names = {r["ip"]: r["name"] for r in r_ren["robots"]}
                self.assertEqual(names["192.168.103.64"], "Moji Tròn")

                r_del = music_server.mutate_robots({"action": "delete", "ip": "192.168.103.169"})
                self.assertTrue(r_del["ok"])
                self.assertEqual(len(r_del["robots"]), 1)


class TestRoundLcdMjpegVideo(unittest.TestCase):
    def test_ffmpeg_cmd_lcd_color_240(self):
        import oled_local_worker
        cmd = oled_local_worker.build_ffmpeg_cmd(
            ff_in="pipe:0",
            mode="sync",
            mp3_path="/tmp/live.mp3",
            fps=15,
            target_type="lcd",
        )
        self.assertIn("mjpeg", cmd)
        self.assertIn("image2pipe", cmd)
        vf = cmd[cmd.index("-vf") + 1]
        self.assertIn("scale=240:240", vf)
        self.assertIn("crop=min(iw\\,ih):min(iw\\,ih)", vf)

    def test_pack_and_iter_mjpeg_frames(self):
        import io
        import struct
        import threading
        import oled_local_worker

        f1 = b"\xff\xd8" + b"\x11" * 200 + b"\xff\xd9"
        f2 = b"\xff\xd8" + b"\x22" * 300 + b"\xff\xd9"
        stream = io.BytesIO(b"junk" + f1 + f2)
        frames = list(oled_local_worker._iter_mjpeg_frames(stream, threading.Event()))
        self.assertEqual(frames, [f1, f2])

        pkt = oled_local_worker.pack_mjpeg_packet(f1)
        self.assertEqual(pkt[:4], b"MJPG")
        self.assertEqual(struct.unpack("<I", pkt[4:8])[0], len(f1))
        self.assertEqual(pkt[8:], f1)


if __name__ == "__main__":
    unittest.main()
