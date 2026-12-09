"""Unit tests for expanded Android phone controls (`phone_device.py`)."""

from __future__ import annotations

import json

import phone_device


def test_phone_utility_brightness_open_app_clipboard_wifi():
    calls: list[list[str]] = []

    def fake_runner(cmd: list[str], timeout: int = 3):
        calls.append(cmd)
        if cmd[0] == "termux-clipboard-get":
            return 0, "Unsupported argument type: --el\nhttps://example.com/otp"
        if cmd[0] == "termux-wifi-connectioninfo":
            return 0, json.dumps({"ssid": "Mi 10S", "ip": "192.168.236.85", "link_speed_mbps": 144})
        if cmd[:3] == ["/system/bin/pm", "list", "packages"]:
            return 0, (
                "package:com.zing.zalo\n"
                "package:app.morphe.android.youtube\n"
                "package:app.revanced.android.apps.youtube.music\n"
                "package:com.shopee.vn\n"
            )
        if cmd[:3] == ["/system/bin/cmd", "package", "resolve-activity"]:
            pkg = cmd[-1]
            mapping = {
                "com.zing.zalo": "priority=0\ncom.zing.zalo/.ui.SplashActivity\n",
                "app.morphe.android.youtube": "priority=0\napp.morphe.android.youtube/.morphe_black_1\n",
                "app.revanced.android.apps.youtube.music": "priority=0\napp.revanced.android.apps.youtube.music/.revanced_rounded_2\n",
                "com.shopee.vn": "priority=0\ncom.shopee.vn/com.shopee.app.biz.home.ui.home.HomeActivity\n",
            }
            return 0, mapping.get(pkg, "No activity found")
        return 0, ""

    r_br = phone_device.phone_utility({"action": "brightness", "target": "50"}, runner=fake_runner)
    assert "50%" in r_br and calls[-1] == ["termux-brightness", "128"]

    r_auto = phone_device.phone_utility({"action": "brightness", "target": "auto"}, runner=fake_runner)
    assert "tự động" in r_auto and calls[-1] == ["termux-brightness", "auto"]

    r_app = phone_device.phone_utility({"action": "open_app", "target": "zalo"}, runner=fake_runner)
    assert "Zalo" in r_app and calls[-1] == ["am", "start", "--user", "0", "-n", "com.zing.zalo/.ui.SplashActivity"]

    r_yt = phone_device.phone_utility({"action": "open_app", "target": "youtube"}, runner=fake_runner)
    assert "YouTube" in r_yt and calls[-1] == ["am", "start", "--user", "0", "-n", "app.morphe.android.youtube/.morphe_black_1"]

    r_ytm = phone_device.phone_utility({"action": "open_app", "target": "youtube music"}, runner=fake_runner)
    assert "YouTube Music" in r_ytm and calls[-1] == ["am", "start", "--user", "0", "-n", "app.revanced.android.apps.youtube.music/.revanced_rounded_2"]

    r_sh = phone_device.phone_utility({"action": "open_app", "target": "shopee"}, runner=fake_runner)
    assert "Shopee" in r_sh and calls[-1] == ["am", "start", "--user", "0", "-n", "com.shopee.vn/com.shopee.app.biz.home.ui.home.HomeActivity"]

    r_clip = phone_device.phone_utility({"action": "read_clipboard"}, runner=fake_runner)
    assert "https://example.com/otp" in r_clip

    r_wifi = phone_device.phone_utility({"action": "wifi_info"}, runner=fake_runner)
    assert "Mi 10S" in r_wifi and "144 Mbps" in r_wifi


def test_phone_comms_contacts_call_sms_and_log():
    calls: list[list[str]] = []

    def fake_runner(cmd: list[str], timeout: int = 3):
        calls.append(cmd)
        if cmd[0] == "termux-contact-list":
            return 0, json.dumps([{"name": "Mẹ Yêu", "number": "0912345678"}])
        if cmd[0] == "termux-call-log":
            return 0, json.dumps([{"name": "Bố", "type": "MISSED", "date": "2026-12-10 02:10"}])
        if cmd[0] == "termux-sms-list":
            return 0, json.dumps([{"sender": "VCB", "body": "Ma OTP cua quy khach la 482910"}])
        return 0, ""

    r_call = phone_device.phone_comms({"action": "call", "target": "Me Yeu"}, runner=fake_runner)
    assert "0912345678" in r_call and calls[-1] == ["termux-telephony-call", "0912345678"]

    r_log = phone_device.phone_comms({"action": "call_log", "limit": 3}, runner=fake_runner)
    assert "Gọi nhỡ" in r_log and "Bố" in r_log

    r_sms = phone_device.phone_comms({"action": "sms_read", "limit": 3}, runner=fake_runner)
    assert "482910" in r_sms

    r_send = phone_device.phone_comms({"action": "sms_send", "target": "Me Yeu", "message": "Con ve roi"}, runner=fake_runner)
    assert "Đã gửi tin nhắn SMS" in r_send and calls[-1] == ["termux-sms-send", "-n", "0912345678", "Con ve roi"]
