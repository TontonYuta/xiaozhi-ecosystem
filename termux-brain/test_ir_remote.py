"""Unit tests for Mi 10S Hardware IR Blaster Remote Engine (`ir_remote.py`)."""

from __future__ import annotations

import ir_remote
import termux_bridge


def test_tv_encoders_all_brands_and_frequencies():
    for brand in ir_remote.TV_BRANDS:
        freq, pat = ir_remote.encode_tv_command(brand, "power")
        assert freq == (40000 if brand == "sony" else 38000)
        assert len(pat) >= 24
        assert all(isinstance(x, int) and x >= 300 for x in pat)


def test_ac_encoders_all_brands_on_and_off():
    for brand in ir_remote.AC_BRANDS:
        freq_on, pat_on = ir_remote.encode_ac_command(brand, power=True, temp=25, mode="cool", fan="auto")
        freq_off, pat_off = ir_remote.encode_ac_command(brand, power=False, temp=25, mode="cool", fan="auto")
        assert freq_on == 38000 and freq_off == 38000
        assert len(pat_on) >= 50 and len(pat_off) >= 50
        assert pat_on != pat_off


def test_ir_control_tv_ac_and_brand_prefs(tmp_path, monkeypatch):
    monkeypatch.setattr(ir_remote, "IR_PREFS_PATH", str(tmp_path / "ir_prefs.json"))
    calls: list[list[str]] = []

    def fake_runner(cmd: list[str], timeout: int = 5):
        calls.append(cmd)
        if cmd[0] == "termux-infrared-frequencies":
            return 0, '[{"min": 38000, "max": 38000}]'
        return 0, ""

    st = ir_remote.get_ir_status(runner=fake_runner)
    assert st["has_ir"] is True and st["tv_brand"] == "samsung"

    r_b = ir_remote.ir_control({"device": "tv", "action": "set_brand", "brand": "lg"}, runner=fake_runner)
    assert r_b["ok"] is True and "LG" in r_b["message"]

    r_tv = ir_remote.ir_control({"device": "tv", "action": "vol_up", "repeat": 2}, runner=fake_runner)
    assert r_tv["ok"] is True and "LG" in r_tv["message"]
    assert sum(1 for c in calls if c[0] == "termux-infrared-transmit") == 2

    r_ac = ir_remote.ir_control({"device": "ac", "brand": "casper", "action": "on", "temp": 24, "mode": "cool"}, runner=fake_runner)
    assert r_ac["ok"] is True and "Casper" in r_ac["message"] and "24°C" in r_ac["message"]

    r_off = ir_remote.ir_control({"device": "ac", "action": "off"}, runner=fake_runner)
    assert r_off["ok"] is True and "tắt điều hòa Casper" in r_off["message"]


def test_fan_encoders_all_brands():
    assert len(ir_remote.TV_BRANDS) == 10
    assert len(ir_remote.AC_BRANDS) == 12
    assert len(ir_remote.FAN_BRANDS) == 8
    for brand in ir_remote.FAN_BRANDS:
        for act in ("power", "speed", "swing", "timer", "mode"):
            freq, pat = ir_remote.encode_fan_command(brand, act)
            assert freq == 38000
            assert len(pat) >= 40


def test_ir_control_fan_and_ac_swing(tmp_path, monkeypatch):
    monkeypatch.setattr(ir_remote, "IR_PREFS_PATH", str(tmp_path / "ir_prefs.json"))
    calls: list[list[str]] = []

    def fake_runner(cmd: list[str], timeout: int = 5):
        calls.append(cmd)
        return 0, ""

    r_f = ir_remote.ir_control({"device": "fan", "brand": "senko", "action": "power"}, runner=fake_runner)
    assert r_f["ok"] is True and "Senko" in r_f["message"]

    r_fs = ir_remote.ir_control({"device": "fan", "action": "swing"}, runner=fake_runner)
    assert r_fs["ok"] is True and "Senko" in r_fs["message"] and "đảo gió" in r_fs["message"]

    r_ac = ir_remote.ir_control({"device": "ac", "brand": "mitsubishi", "action": "swing"}, runner=fake_runner)
    assert r_ac["ok"] is True and "Mitsubishi" in r_ac["message"] and "đảo gió Bật" in r_ac["message"]


def test_ir_remote_registered_in_termux_bridge():
    names = {t["name"] for t in termux_bridge.TOOLS}
    assert "ir_remote" in names
