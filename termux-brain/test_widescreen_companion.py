import json
import os
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import music_server
import oled_local_worker
import oled_proxy


class TestWidescreenMJPEGAndMetadata(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self._orig_robots_path = music_server.ROBOTS_PATH
        self._orig_last_ip_path = music_server.LAST_ROBOT_IP_PATH
        self._orig_robots = dict(music_server._ROBOTS)
        self._orig_last_ip = music_server._LAST_ROBOT_IP
        self._orig_cache_data = music_server._ROBOT_CACHE_DATA
        self._orig_cache_ts = music_server._ROBOT_CACHE_TS
        self._orig_epoch = music_server._ROBOT_EPOCH

        music_server.ROBOTS_PATH = os.path.join(self._tmpdir.name, "robots.json")
        music_server.LAST_ROBOT_IP_PATH = os.path.join(self._tmpdir.name, "last_robot_ip.txt")
        music_server._ROBOTS.clear()
        music_server._LAST_ROBOT_IP = ""
        music_server._ROBOT_CACHE_DATA = None
        music_server._ROBOT_CACHE_TS = 0.0

    def tearDown(self):
        music_server.ROBOTS_PATH = self._orig_robots_path
        music_server.LAST_ROBOT_IP_PATH = self._orig_last_ip_path
        music_server._ROBOTS.clear()
        music_server._ROBOTS.update(self._orig_robots)
        music_server._LAST_ROBOT_IP = self._orig_last_ip
        music_server._ROBOT_CACHE_DATA = self._orig_cache_data
        music_server._ROBOT_CACHE_TS = self._orig_cache_ts
        music_server._ROBOT_EPOCH = self._orig_epoch
        self._tmpdir.cleanup()

    def test_ffmpeg_mjpeg_284x240_vs_240x240(self):
        cmd_wide = oled_local_worker.build_ffmpeg_cmd(
            ff_in="pipe:0",
            mode="video",
            mp3_path="/tmp/x.mp3",
            fps=10,
            target_type="lcd",
            screen_width=284,
            screen_height=240,
        )
        vf_wide = cmd_wide[cmd_wide.index("-vf") + 1]
        self.assertIn("mjpeg", cmd_wide)
        # 284x240 streams native 16:9 cinema letterbox (280x160, 16px MCU aligned) for 20 FPS ESP32-S3 SIMD decode
        self.assertIn("scale=280:160:force_original_aspect_ratio=increase:flags=fast_bilinear", vf_wide)
        self.assertIn("crop=280:160", vf_wide)
        self.assertIn("15", cmd_wide)
        self.assertEqual(oled_local_worker.LCD_FPS, 10)

        cmd_round = oled_local_worker.build_ffmpeg_cmd(
            ff_in="pipe:0",
            mode="video",
            mp3_path="/tmp/x.mp3",
            fps=10,
            target_type="lcd",
            screen_width=240,
            screen_height=240,
        )
        vf_round = cmd_round[cmd_round.index("-vf") + 1]
        self.assertIn("scale=240:240", vf_round)
        self.assertIn("crop=min(iw\\,ih):min(iw\\,ih)", vf_round)

        # Fallback when dimensions are missing (0, 0)
        cmd_fallback = oled_local_worker.build_ffmpeg_cmd(
            ff_in="pipe:0",
            mode="video",
            mp3_path="/tmp/x.mp3",
            fps=10,
            target_type="lcd",
        )
        vf_fb = cmd_fallback[cmd_fallback.index("-vf") + 1]
        self.assertIn("scale=240:240", vf_fb)
        self.assertIn("crop=min(iw\\,ih):min(iw\\,ih)", vf_fb)

    def test_music_server_stream_target_dimension_selection(self):
        # 1. Domee Wide 284x240
        music_server._register_robot(
            "192.168.1.50",
            {"screen_type": "lcd", "screen_width": 284, "screen_height": 240, "battery_supported": True},
        )
        self.assertEqual(music_server.get_robot_stream_target("192.168.1.50"), ("lcd", 284, 240))

        # 2. Round LCD with missing dims -> fallback 240x240
        music_server._register_robot("192.168.1.51", {"screen_type": "lcd"})
        self.assertEqual(music_server.get_robot_stream_target("192.168.1.51"), ("lcd", 240, 240))

        # 3. OLED with missing dims -> fallback 128x64
        music_server._register_robot("192.168.1.52", {"screen_type": "oled"})
        self.assertEqual(music_server.get_robot_stream_target("192.168.1.52"), ("oled", 128, 64))

    def test_oled_proxy_forwards_widescreen_dims(self):
        with mock.patch.object(oled_proxy, "_pc_enabled", return_value=False), \
             mock.patch.object(oled_local_worker, "start_local_stream", return_value=(200, {"ok": True})) as m_start:
            st, body = oled_proxy.start_oled_video_from_app(
                {"query": "lofi hip hop", "mode": "sync"},
                robot_ip="192.168.1.50",
                target_type="lcd",
                screen_width=284,
                screen_height=240,
            )
            self.assertEqual(st, 200)
            self.assertTrue(body["ok"])
            _, kwargs = m_start.call_args
            self.assertEqual(kwargs["target_type"], "lcd")
            self.assertEqual(kwargs["screen_width"], 284)
            self.assertEqual(kwargs["screen_height"], 240)

    def test_robot_metadata_persistence_roundtrip(self):
        music_server._register_robot(
            "192.168.1.88",
            {"screen_type": "lcd", "screen_width": 284, "screen_height": 240, "battery_supported": True},
        )
        music_server._register_robot(
            "192.168.1.89",
            {"screen_type": "lcd", "screen_width": 240, "screen_height": 240, "battery_supported": False},
        )
        self.assertTrue(os.path.isfile(music_server.ROBOTS_PATH))

        # Clear in-memory cache and reload from robots.json
        music_server._ROBOTS.clear()
        music_server._load_robots()

        robots = {r["ip"]: r for r in music_server.list_robots()}
        self.assertEqual(robots["192.168.1.88"]["screen_width"], 284)
        self.assertEqual(robots["192.168.1.88"]["screen_height"], 240)
        self.assertTrue(robots["192.168.1.88"]["battery_supported"])
        self.assertIn("Wide", robots["192.168.1.88"]["name"])

        self.assertEqual(robots["192.168.1.89"]["screen_width"], 240)
        self.assertEqual(robots["192.168.1.89"]["screen_height"], 240)
        self.assertFalse(robots["192.168.1.89"]["battery_supported"])

    def test_lcd_stop_closes_active_socket_before_send_lcd_stop(self):
        events = []

        class FakeSock:
            def sendall(self, data):
                events.append(("sendall", data))

            def shutdown(self, how):
                events.append(("shutdown", how))

            def close(self):
                events.append(("close", None))

        sess = oled_local_worker._LocalStreamSession(
            query="test",
            robot_ip="192.168.1.50",
            mode="video",
            target_type="lcd",
            screen_width=284,
            screen_height=240,
        )
        sess._lcd_sock = FakeSock()

        with mock.patch.object(oled_local_worker, "_send_lcd_stop", side_effect=lambda ip: events.append(("send_lcd_stop", ip))):
            sess.stop()

        names = [e[0] for e in events]
        self.assertIn("close", names)
        self.assertIn("send_lcd_stop", names)
        self.assertLess(names.index("close"), names.index("send_lcd_stop"))

    def test_no_silent_robot_hijack_on_stream_pcm_or_fallback_ips(self):
        music_server._select_active_robot_ip("192.168.1.50")
        # Another robot hits /stream_pcm -> _touch_robot_seen must NOT hijack _LAST_ROBOT_IP
        music_server._touch_robot_seen("192.168.1.99")
        self.assertEqual(music_server._LAST_ROBOT_IP, "192.168.1.50")
        self.assertIn("192.168.1.99", music_server._ROBOTS)

        # When selected robot .50 fails to respond, _fetch_robot_status must NOT probe .169/.43
        probed_ips = []

        def fake_req(ip, method, path, body=None, timeout=1.8):
            probed_ips.append(ip)
            raise OSError("timeout")

        with mock.patch.object(music_server, "_robot_request", side_effect=fake_req), \
             mock.patch.object(music_server, "_trigger_bg_robot_scan"):
            music_server._fetch_robot_status(force=True)

        self.assertEqual(probed_ips, ["192.168.1.50"])
        self.assertEqual(music_server._LAST_ROBOT_IP, "192.168.1.50")

    def test_robot_switching_epoch_prevents_stale_poll_overwrite(self):
        music_server._select_active_robot_ip("192.168.1.50")
        poll_started = threading.Event()
        release_poll = threading.Event()

        def slow_req(ip, method, path, body=None, timeout=1.8):
            if ip == "192.168.1.50":
                poll_started.set()
                release_poll.wait(timeout=3.0)
                return 200, json.dumps({"ip": "192.168.1.50", "screen_type": "lcd", "screen_width": 240, "screen_height": 240})
            return 200, json.dumps({"ip": "192.168.1.60", "screen_type": "lcd", "screen_width": 284, "screen_height": 240})

        with mock.patch.object(music_server, "_robot_request", side_effect=slow_req):
            t = threading.Thread(target=music_server._fetch_robot_status, kwargs={"force": True})
            t.start()
            self.assertTrue(poll_started.wait(timeout=2.0))

            # User switches to Robot B while Robot A's poll is in flight
            res = music_server.mutate_robots({"action": "select", "ip": "192.168.1.60"})
            self.assertTrue(res["ok"])
            self.assertEqual(music_server._LAST_ROBOT_IP, "192.168.1.60")

            # Release Robot A's stale HTTP response
            release_poll.set()
            t.join(timeout=3.0)

        # Active IP and cached status must remain Robot B (284x240), not overwritten by Robot A
        self.assertEqual(music_server._LAST_ROBOT_IP, "192.168.1.60")
        self.assertIsNotNone(music_server._ROBOT_CACHE_DATA)
        self.assertEqual(music_server._ROBOT_CACHE_DATA["ip"], "192.168.1.60")
        self.assertEqual(music_server._ROBOT_CACHE_DATA["screen_width"], 284)

    def test_companion_ui_battery_and_widescreen_284_elements(self):
        ui_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "companion_ui.html")
        with open(ui_path, encoding="utf-8") as f:
            html = f.read()

        # Battery pill gated strictly on battery_supported === true
        self.assertIn('id="battery-pill"', html)
        self.assertIn('id="bat-bolt"', html)
        self.assertIn('id="kpi-battery"', html)
        self.assertIn("rb.battery_supported === true", html)

        # 3-form-factor badges in switcher
        self.assertIn("OLED 128×64", html)
        self.assertIn("Tròn 240×240", html)
        self.assertIn("Wide 284×240", html)
        self.assertIn("getRobotFormFactorBadge", html)

        # Domee 284x240 Cyber-Desk watch face labels & YouTube video label
        for label in (
            "Cyber Deck",
            "Chrono Cockpit",
            "Retro VFD",
            "Swiss Minimal",
            "Sonar HUD",
            "Orbital Deck",
            "YouTube Màu 284×240",
        ):
            self.assertIn(label, html)

    def test_prune_offline_removes_only_non_active_offline_robots(self):
        import time

        now = time.time()
        # Active robot (offline, should NOT be pruned)
        music_server._register_robot("192.168.1.50", {"screen_type": "lcd", "screen_width": 284, "screen_height": 240})
        music_server._select_active_robot_ip("192.168.1.50")
        music_server._ROBOTS["192.168.1.50"]["last_seen"] = now - 600.0

        # Online non-active robot (should NOT be pruned)
        music_server._register_robot("192.168.1.51", {"screen_type": "oled"})
        music_server._ROBOTS["192.168.1.51"]["last_seen"] = now - 10.0

        # Offline non-active robots (SHOULD be pruned)
        music_server._register_robot("192.168.1.52", {"screen_type": "lcd"})
        music_server._ROBOTS["192.168.1.52"]["last_seen"] = now - 300.0
        music_server._register_robot("192.168.1.53", {"screen_type": "oled"})
        music_server._ROBOTS["192.168.1.53"]["last_seen"] = 0.0

        res = music_server.mutate_robots({"action": "prune_offline"})
        self.assertTrue(res["ok"])
        self.assertEqual(res["removed"], 2)
        self.assertEqual(set(res["removed_ips"]), {"192.168.1.52", "192.168.1.53"})
        remaining_ips = {r["ip"] for r in res["robots"]}
        self.assertEqual(remaining_ips, {"192.168.1.50", "192.168.1.51"})

    def test_domee_wide_auto_rename_from_generic_round_name(self):
        # Initially registered as generic round LCD robot
        music_server._register_robot("192.168.1.77", {"screen_type": "lcd", "screen_width": 240, "screen_height": 240})
        self.assertEqual(music_server._ROBOTS["192.168.1.77"]["name"], "Robot Màn Tròn (.77)")

        # Later reports widescreen 284x240 -> auto-upgrades to Domee Wide (.77)
        music_server._register_robot("192.168.1.77", {"screen_type": "lcd", "screen_width": 284, "screen_height": 240})
        self.assertEqual(music_server._ROBOTS["192.168.1.77"]["name"], "Domee Wide (.77)")

        # Custom user rename must NOT be overwritten
        music_server.mutate_robots({"action": "rename", "ip": "192.168.1.77", "name": "Bàn Làm Việc"})
        music_server._register_robot("192.168.1.77", {"screen_type": "lcd", "screen_width": 284, "screen_height": 240})
        self.assertEqual(music_server._ROBOTS["192.168.1.77"]["name"], "Bàn Làm Việc")

    def test_companion_ui_mobile_ux_redesign_invariants(self):
        ui_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "companion_ui.html")
        with open(ui_path, encoding="utf-8") as f:
            html = f.read()

        # 1. Unified 390px topbar with robot switcher pill + compact state badge
        self.assertIn('class="robot-switcher-btn"', html)
        self.assertIn('id="robot-pill-name"', html)
        self.assertIn('id="robot-state-badge"', html)
        self.assertNotIn('id="sub-header"', html)

        # 2. Switcher sheet: prune_offline + inline rename (no window.prompt)
        self.assertIn('id="btn-prune-offline"', html)
        self.assertIn("prune_offline", html)
        self.assertIn("rb-rename-input", html)
        self.assertNotIn("prompt(", html)

        # 3. Tab 2: Display Controls card ABOVE YouTube Video Casting card + SVG watch face grid
        self.assertLess(html.index('id="display-ctrl-card"'), html.index('id="oled-video-card"'))
        self.assertIn('class="wf-grid"', html)
        for ck_id in ("ck-face", "ck-digital", "ck-analog", "ck-desk", "ck-minimal", "ck-radar", "ck-astro"):
            self.assertIn(f'id="{ck_id}"', html)
        self.assertIn("ALL_CLOCK_STYLES", html)

        # 4. Zero hardcoded "OLED đang rảnh" & dynamic getScreenName()
        self.assertIn("function getScreenName()", html)
        self.assertNotIn("OLED đang rảnh", html)

        # 5. .icon-btn scoping (42px hero transport, .item .icon-btn for 32px list rows) + toast lift
        self.assertIn("min-width: 42px; height: 42px;", html)
        self.assertIn(".item .icon-btn {", html)
        self.assertIn("body.has-mini .toast", html)

        # 6. Tab 4 KPI symmetry & Danger Zone
        self.assertIn(".kpi-grid.has-battery #kpi-cache { grid-column: 1 / -1; }", html)
        self.assertIn("Cấu hình &amp; Bảo trì", html)
        self.assertIn("Vùng nguy hiểm", html)


if __name__ == "__main__":
    unittest.main()
