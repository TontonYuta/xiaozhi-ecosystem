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


if __name__ == "__main__":
    unittest.main()
