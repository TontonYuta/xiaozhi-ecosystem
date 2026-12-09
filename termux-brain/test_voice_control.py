import http.client
import json
import os
import sys
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import music_server
import oled_proxy


class TestRemindersVoiceEnhancements(unittest.TestCase):
    def setUp(self):
        self._cancel_all_reminders()

    def tearDown(self):
        self._cancel_all_reminders()

    def _cancel_all_reminders(self):
        with music_server._REMINDERS_LOCK:
            for rem in music_server._REMINDERS.values():
                t = rem.get("timer")
                if t:
                    t.cancel()
            music_server._REMINDERS.clear()

    @mock.patch("reminder_tts.build_reminder_mp3", return_value="/tmp/mock.mp3")
    def test_add_with_in_minutes_and_text(self, _mock_tts):
        t0 = time.time()
        res = music_server.mutate_reminders({"action": "add", "text": "Uống nước", "in_minutes": 5})
        self.assertTrue(res["ok"])
        self.assertIn("Uống nước", res["message"])
        self.assertEqual(len(res["items"]), 1)
        self.assertEqual(res["items"][0]["message"], "Uống nước")
        self.assertAlmostEqual(res["due_ts"] - t0, 300.0, delta=3.0)

    @mock.patch("reminder_tts.build_reminder_mp3", return_value="/tmp/mock.mp3")
    def test_add_with_omitted_action_and_in_seconds(self, _mock_tts):
        t0 = time.time()
        res = music_server.mutate_reminders({"text": "Tắt bếp", "in_seconds": 45})
        self.assertTrue(res["ok"])
        self.assertEqual(res["items"][0]["message"], "Tắt bếp")
        self.assertAlmostEqual(res["due_ts"] - t0, 45.0, delta=3.0)

    @mock.patch("reminder_tts.build_reminder_mp3", return_value="/tmp/mock.mp3")
    def test_backward_compat_companion_minutes_and_message(self, _mock_tts):
        t0 = time.time()
        res = music_server.mutate_reminders({"action": "add", "message": "Đi họp", "minutes": 15})
        self.assertTrue(res["ok"])
        self.assertEqual(res["items"][0]["message"], "Đi họp")
        self.assertAlmostEqual(res["due_ts"] - t0, 900.0, delta=3.0)

    @mock.patch("reminder_tts.build_reminder_mp3", return_value="/tmp/mock.mp3")
    def test_backward_compat_hhmm_time_payload(self, _mock_tts):
        res = music_server.mutate_reminders({"action": "add", "time": "14:30", "text": "Họp nhóm"})
        self.assertTrue(res["ok"])
        self.assertEqual(res["due_str"], "14:30")
        self.assertEqual(res["items"][0]["message"], "Họp nhóm")
        self.assertGreater(res["due_ts"], time.time())
        self.assertLessEqual(res["due_ts"] - time.time(), 86400.0 + 2.0)

    def test_invalid_reminder_inputs(self):
        self.assertFalse(music_server.mutate_reminders({"action": "add", "text": "", "in_minutes": 5})["ok"])
        self.assertFalse(music_server.mutate_reminders({"action": "add", "text": "Test", "in_seconds": 0})["ok"])
        self.assertFalse(music_server.mutate_reminders({"action": "add", "text": "Test", "in_minutes": 2000})["ok"])
        self.assertFalse(music_server.mutate_reminders({"action": "add", "text": "Test", "time": "99:99"})["ok"])

    @mock.patch("reminder_tts.build_reminder_mp3", return_value="/tmp/mock.mp3")
    @mock.patch("reminder_tts.cleanup_reminder_audio")
    def test_delete_reminder(self, _mock_cleanup, _mock_tts):
        added = music_server.mutate_reminders({"text": "Nhắc xóa", "in_minutes": 10})
        rid = added["id"]
        deleted = music_server.mutate_reminders({"action": "delete", "id": rid})
        self.assertTrue(deleted["ok"])
        self.assertEqual(deleted["items"], [])


class TestVoiceCommandRouter(unittest.TestCase):
    def tearDown(self):
        with music_server._REMINDERS_LOCK:
            for rem in music_server._REMINDERS.values():
                t = rem.get("timer")
                if t:
                    t.cancel()
            music_server._REMINDERS.clear()

    @mock.patch.object(music_server, "proxy_robot_control", return_value=(200, {"ok": True}))
    def test_watch_faces(self, mock_ctrl):
        cases = [
            ("chuyển sang đồng hồ radar", {"action": "set_clock_style", "style": "radar"}),
            ("mở đồng hồ kim", {"action": "set_clock_style", "style": "analog"}),
            ("đồng hồ số", {"action": "set_clock_style", "style": "digital"}),
            ("đồng hồ tối giản", {"action": "set_clock_style", "style": "minimal"}),
            ("đồng hồ để bàn", {"action": "set_clock_style", "style": "desk"}),
            ("chuyển mặt phi hành gia", {"action": "set_clock_style", "style": "astro"}),
            ("hiển thị mặt robot", {"action": "set_display_mode", "mode": "face"}),
        ]
        for phrase, expected_payload in cases:
            mock_ctrl.reset_mock()
            res = music_server.handle_voice_command(phrase)
            self.assertTrue(res["ok"], f"Failed for phrase: {phrase}")
            self.assertEqual(res["intent"], "watch_face")
            mock_ctrl.assert_called_once_with(expected_payload)

    @mock.patch.object(music_server, "_fetch_robot_status", return_value={"brightness": 50, "volume": 40})
    @mock.patch.object(music_server, "proxy_robot_control", return_value=(200, {"ok": True}))
    def test_brightness_controls(self, mock_ctrl, _mock_status):
        res = music_server.handle_voice_command("độ sáng 50%")
        self.assertTrue(res["ok"])
        self.assertEqual(res["intent"], "brightness")
        self.assertEqual(res["brightness"], 50)
        mock_ctrl.assert_called_with({"action": "set_brightness", "brightness": 50})

        res_up = music_server.handle_voice_command("tăng độ sáng")
        self.assertTrue(res_up["ok"])
        self.assertEqual(res_up["brightness"], 70)
        mock_ctrl.assert_called_with({"action": "set_brightness", "brightness": 70})

        res_down = music_server.handle_voice_command("giảm độ sáng")
        self.assertTrue(res_down["ok"])
        self.assertEqual(res_down["brightness"], 30)
        mock_ctrl.assert_called_with({"action": "set_brightness", "brightness": 30})

    @mock.patch.object(music_server, "_fetch_robot_status", return_value={"brightness": 50, "volume": 40})
    @mock.patch.object(music_server, "proxy_robot_control", return_value=(200, {"ok": True}))
    def test_volume_controls(self, mock_ctrl, _mock_status):
        res = music_server.handle_voice_command("âm lượng 80%")
        self.assertTrue(res["ok"])
        self.assertEqual(res["intent"], "volume")
        self.assertEqual(res["volume"], 80)
        mock_ctrl.assert_called_with({"action": "set_volume", "volume": 80})

        res_up = music_server.handle_voice_command("tăng âm lượng")
        self.assertTrue(res_up["ok"])
        self.assertEqual(res_up["volume"], 55)
        mock_ctrl.assert_called_with({"action": "set_volume", "volume": 55})

        res_down = music_server.handle_voice_command("giảm âm lượng")
        self.assertTrue(res_down["ok"])
        self.assertEqual(res_down["volume"], 25)
        mock_ctrl.assert_called_with({"action": "set_volume", "volume": 25})

    @mock.patch.object(music_server, "proxy_robot_control", return_value=(200, {"ok": True}))
    def test_led_controls(self, mock_ctrl):
        res_on = music_server.handle_voice_command("bật đèn")
        self.assertTrue(res_on["ok"])
        self.assertEqual(res_on["intent"], "led")
        mock_ctrl.assert_called_with({"action": "set_led", "enabled": True})

        res_off = music_server.handle_voice_command("tắt đèn")
        self.assertTrue(res_off["ok"])
        self.assertEqual(res_off["intent"], "led")
        mock_ctrl.assert_called_with({"action": "set_led", "enabled": False})

    @mock.patch.object(oled_proxy, "stop_oled_video_from_app", return_value=(200, {"ok": True}))
    @mock.patch.object(music_server, "stop_everything", return_value={"ok": True, "message": "Đã dừng phát nhạc"})
    def test_media_stop(self, mock_stop_music, mock_stop_video):
        for phrase in ("dừng nhạc", "tắt nhạc", "tắt video"):
            mock_stop_music.reset_mock()
            mock_stop_video.reset_mock()
            res = music_server.handle_voice_command(phrase)
            self.assertTrue(res["ok"])
            self.assertEqual(res["intent"], "media_stop")
            mock_stop_music.assert_called_once()
            mock_stop_video.assert_called_once()

    @mock.patch("reminder_tts.build_reminder_mp3", return_value="/tmp/mock.mp3")
    def test_voice_relative_reminders(self, _mock_tts):
        t0 = time.time()
        res = music_server.handle_voice_command("nhắc tôi 5 phút nữa uống nước")
        self.assertTrue(res["ok"])
        self.assertEqual(res["intent"], "reminder")
        self.assertEqual(res["reminder"]["items"][0]["message"].lower(), "uống nước")
        self.assertAlmostEqual(res["reminder"]["due_ts"] - t0, 300.0, delta=3.0)

        # Ensure reminder intent wins over LED intent when both keywords appear
        res2 = music_server.handle_voice_command("nhắc tôi 30 giây nữa tắt đèn")
        self.assertTrue(res2["ok"])
        self.assertEqual(res2["intent"], "reminder")
        self.assertIn("tắt đèn", res2["reminder"]["message"].lower())

    @mock.patch.object(
        music_server,
        "_fetch_robot_status",
        return_value={"battery_supported": True, "battery_level": 78, "battery_charging": True},
    )
    def test_battery_query_charging(self, _mock_status):
        res = music_server.handle_voice_command("còn bao nhiêu pin")
        self.assertTrue(res["ok"])
        self.assertEqual(res["intent"], "battery")
        self.assertEqual(res["battery_level"], 78)
        self.assertTrue(res["battery_charging"])
        self.assertIn("78%", res["message"])
        self.assertIn("đang sạc", res["message"])

    @mock.patch.object(
        music_server,
        "_fetch_robot_status",
        return_value={"battery_supported": True, "battery_level": 42, "battery_charging": False},
    )
    def test_battery_query_discharging(self, _mock_status):
        res = music_server.handle_voice_command("kiểm tra pin")
        self.assertTrue(res["ok"])
        self.assertEqual(res["battery_level"], 42)
        self.assertFalse(res["battery_charging"])
        self.assertIn("42%", res["message"])
        self.assertIn("không sạc", res["message"])

    @mock.patch.object(music_server, "_fetch_robot_status", return_value=None)
    def test_battery_query_offline(self, _mock_status):
        res = music_server.handle_voice_command("kiểm tra pin")
        self.assertFalse(res["ok"])
        self.assertEqual(res["intent"], "battery")

    def test_unknown_and_empty_commands(self):
        self.assertFalse(music_server.handle_voice_command("")["ok"])
        res = music_server.handle_voice_command("hôm nay ăn gì ngon")
        self.assertFalse(res["ok"])
        self.assertEqual(res["intent"], "unknown")


class TestVoiceCommandHTTPEndpoint(unittest.TestCase):
    def setUp(self):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), music_server.MusicHandler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        with music_server._REMINDERS_LOCK:
            for rem in music_server._REMINDERS.values():
                t = rem.get("timer")
                if t:
                    t.cancel()
            music_server._REMINDERS.clear()

    def _post_json(self, path: str, payload: dict) -> tuple[int, dict]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3.0)
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        conn.request("POST", path, body=body, headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        data = json.loads(resp.read().decode("utf-8"))
        conn.close()
        return resp.status, data

    @mock.patch.object(music_server, "proxy_robot_control", return_value=(200, {"ok": True}))
    def test_http_voice_command_endpoint(self, mock_ctrl):
        status, data = self._post_json("/api/voice_command", {"text": "đồng hồ radar"})
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(data["intent"], "watch_face")
        mock_ctrl.assert_called_once_with({"action": "set_clock_style", "style": "radar"})

    @mock.patch("reminder_tts.build_reminder_mp3", return_value="/tmp/mock.mp3")
    def test_http_reminders_in_minutes_endpoint(self, _mock_tts):
        status, data = self._post_json("/api/reminders", {"action": "add", "text": "Uống nước", "in_minutes": 5})
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(data["items"][0]["message"], "Uống nước")


if __name__ == "__main__":
    unittest.main()
