#!/usr/bin/env python3
"""Unit tests for xiaozhi-termux-bundle/termux_bridge.py."""
import asyncio
import os
import tempfile
import unittest

import termux_bridge


class TestTermuxBridge(unittest.TestCase):
    def test_handshake_and_tools_list(self):
        r1 = asyncio.run(
            termux_bridge.handle_jsonrpc(
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}}
            )
        )
        self.assertEqual(r1["result"]["serverInfo"]["name"], "xiaozhi-termux-brain")
        r2 = asyncio.run(termux_bridge.handle_jsonrpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}))
        names = [t["name"] for t in r2["result"]["tools"]]
        for expected in [
            "ask_medical_copilot",
            "read_more_details",
            "get_phone_status",
            "phone_battery",
            "phone_torch",
            "phone_find",
            "phone_notifications",
            "phone_play_music",
            "phone_music_control",
            "phone_volume",
            "phone_utility",
            "note_manage",
            "reminder_set",
            "gdrive_search",
            "gsheet_tool",
            "gdoc_tool",
            "web_search",
            "memory_manage",
            "pc_control",
        ]:
            self.assertIn(expected, names)

    def test_voice_summary_and_read_more(self):
        long_reply = "Paracetamol 500mg dùng để hạ sốt và giảm đau nhẹ. " * 20
        short_text, rem = termux_bridge.format_copilot_for_voice({"reply_text": long_reply})
        self.assertLessEqual(len(short_text), 500)
        self.assertIn("đọc chi tiết hơn", short_text)
        self.assertTrue(len(rem) > 50)
        termux_bridge._LAST_REMAINDER = rem
        self.assertEqual(termux_bridge.tool_read_more_details(), rem)

    def test_notes_and_reminder_validation(self):
        old_path = termux_bridge._NOTES_PATH
        with tempfile.TemporaryDirectory() as td:
            termux_bridge._NOTES_PATH = os.path.join(td, "notes.json")
            try:
                self.assertIn("Đã lưu ghi chú", termux_bridge.tool_note_manage({"action": "add", "content": "Họp 8h"}))
                listed = termux_bridge.tool_note_manage({"action": "list"})
                self.assertIn("Họp 8h", listed)
                self.assertIn("Đã xóa", termux_bridge.tool_note_manage({"action": "clear"}))
            finally:
                termux_bridge._NOTES_PATH = old_path

        bad_rem = termux_bridge.tool_reminder_set({"message": "Test", "delay_minutes": 0})
        self.assertIn("từ 1 đến 1440 phút", bad_rem)

    def test_ngrok_header_present(self):
        h = termux_bridge._base_headers("abc")
        self.assertEqual(h["ngrok-skip-browser-warning"], "true")
        self.assertEqual(h["Authorization"], "Bearer abc")

    def test_memory_and_web_search_validation(self):
        old_mem = termux_bridge._MEMORY_PATH
        with tempfile.TemporaryDirectory() as td:
            termux_bridge._MEMORY_PATH = os.path.join(td, "memory.json")
            try:
                self.assertIn("Đã ghi nhớ", termux_bridge.tool_memory_manage({"action": "save", "key": "do_uong", "value": "Cà phê sữa đá"}))
                recalled = termux_bridge.tool_memory_manage({"action": "recall", "value": "cà phê"})
                self.assertIn("Cà phê sữa đá", recalled)
                self.assertIn("Đã quên", termux_bridge.tool_memory_manage({"action": "delete", "key": "do_uong"}))
            finally:
                termux_bridge._MEMORY_PATH = old_mem
        self.assertIn("Chưa có từ khóa", termux_bridge.tool_web_search({"query": ""}))

    def test_parse_termux_json_strips_prefix(self):
        raw = 'Unsupported argument type: --el api_server_starttime 1720736\n{"percentage": 80, "status": "CHARGING"}'
        data = termux_bridge._parse_termux_json(raw)
        self.assertEqual(data["percentage"], 80)
        raw_arr = 'Unsupported argument type: --el api_server_starttime 123\n[{"stream": "music", "volume": 75, "max_volume": 150}]'
        arr = termux_bridge._parse_termux_json(raw_arr)
        self.assertEqual(arr[0]["max_volume"], 150)

    def test_phone_utility_and_notifications_mocked(self):
        from unittest.mock import patch

        # Test notifications filter (skips Termux self-notification, filters by app)
        sample_notifs = (
            'Unsupported argument type: --el api_server_starttime 999\n'
            '[{"packageName": "com.termux", "title": "Xiaozhi Brain", "content": "Running"},'
            ' {"packageName": "com.zing.zalo", "title": "Minh", "content": "Đi ăn không?"},'
            ' {"packageName": "com.google.android.gm", "title": "Gmail", "content": "Hóa đơn"}]'
        )
        with patch.object(termux_bridge, "_run_termux_cmd", return_value=(0, sample_notifs)):
            all_res = termux_bridge.tool_phone_notifications({"limit": 5})
            self.assertNotIn("Xiaozhi Brain", all_res)
            self.assertIn("Minh: Đi ăn không?", all_res)
            zalo_res = termux_bridge.tool_phone_notifications({"app": "zalo"})
            self.assertIn("Minh: Đi ăn không?", zalo_res)
            self.assertNotIn("Hóa đơn", zalo_res)

        # Test phone_volume stream scaling (ring max=15 -> 80% = 12)
        sample_vols = '[{"stream": "ring", "volume": 5, "max_volume": 15}, {"stream": "music", "volume": 70, "max_volume": 150}]'
        calls = []

        def fake_cmd(cmd, timeout=3):
            calls.append(cmd)
            if cmd == ["termux-volume"]:
                return 0, sample_vols
            return 0, ""

        with patch.object(termux_bridge, "_run_termux_cmd", side_effect=fake_cmd):
            res_vol = termux_bridge.tool_phone_volume({"percent": 80, "stream": "ring"})
            self.assertIn("chuông cuộc gọi", res_vol)
            self.assertIn("12/15", res_vol)
            self.assertIn(["termux-volume", "ring", "12"], calls)

            res_silent = termux_bridge.tool_phone_utility({"action": "silent_mode", "target": "silent"})
            self.assertIn("im lặng", res_silent)

            res_clip = termux_bridge.tool_phone_utility({"action": "copy_clipboard", "text": "Hello Mi 10S"})
            self.assertIn("Đã chép vào bộ nhớ tạm", res_clip)

            res_notif = termux_bridge.tool_phone_utility({
                "action": "send_notification",
                "title": "Test",
                "text": "Xem link",
                "url": "https://example.com",
            })
            self.assertIn("Đã gửi thông báo", res_notif)

            res_bad = termux_bridge.tool_phone_utility({"action": "unknown_xyz"})
            self.assertIn("không hợp lệ", res_bad)


if __name__ == "__main__":
    unittest.main()
