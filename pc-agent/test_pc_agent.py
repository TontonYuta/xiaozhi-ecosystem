#!/usr/bin/env python3
"""Unit tests for xiaozhi-pc-agent/pc_agent.py."""
import unittest
import pc_agent


class TestPcAgent(unittest.TestCase):
    def test_status(self):
        code, res = pc_agent.dispatch_command({"action": "status"})
        self.assertEqual(code, 200)
        self.assertTrue(res["ok"])
        self.assertIn("Trạng thái máy tính", res["message"])

    def test_invalid_action(self):
        code, res = pc_agent.dispatch_command({"action": "rm_rf"})
        self.assertEqual(code, 400)
        self.assertFalse(res["ok"])

    def test_open_unknown_app_rejected(self):
        code, res = pc_agent.dispatch_command({"action": "open", "target": "dangerous_binary"})
        self.assertEqual(code, 200)
        self.assertIn("Chưa hỗ trợ", res["message"])

    def test_find_file_empty(self):
        code, res = pc_agent.dispatch_command({"action": "find_file", "target": ""})
        self.assertEqual(code, 200)
        self.assertIn("Chưa có từ khóa", res["message"])

    def test_new_actions_validation(self):
        for act in ("play_youtube", "open_file", "web_search", "clipboard", "notify", "close_app"):
            code, res = pc_agent.dispatch_command({"action": act, "target": "", "value": ""})
            self.assertEqual(code, 200)
            self.assertIn("Chưa có", res["message"])

    def test_close_unknown_app_rejected(self):
        code, res = pc_agent.dispatch_command({"action": "close_app", "target": "systemd"})
        self.assertEqual(code, 200)
        self.assertIn("Chỉ hỗ trợ đóng an toàn", res["message"])

    def test_brightness_invalid(self):
        code, res = pc_agent.dispatch_command({"action": "brightness", "value": "abc"})
        self.assertEqual(code, 200)
        self.assertIn("không hợp lệ", res["message"])

    def test_shutdown_schedule_and_cancel(self):
        code, res = pc_agent.dispatch_command({"action": "power", "target": "shutdown", "value": "60"})
        self.assertEqual(code, 200)
        self.assertIn("sau 60 phút", res["message"])
        code2, res2 = pc_agent.dispatch_command({"action": "power", "target": "cancel_shutdown"})
        self.assertEqual(code2, 200)
        self.assertIn("Đã hủy lịch tắt máy", res2["message"])


if __name__ == "__main__":
    unittest.main()
