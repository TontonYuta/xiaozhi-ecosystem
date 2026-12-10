"""Unit tests for modular Smart TV + IR Hybrid controller (`smart_tv.py`)."""

from __future__ import annotations

import ir_remote
import smart_tv
import termux_bridge


def test_tv_discover_and_youtube_dial_cast(tmp_path, monkeypatch):
    monkeypatch.setattr(smart_tv, "TV_PREFS_PATH", str(tmp_path / "tv_prefs.json"))
    monkeypatch.setattr(ir_remote, "IR_PREFS_PATH", str(tmp_path / "ir_prefs.json"))

    dial_calls: list[tuple[str, str, str]] = []

    def fake_discover(timeout: float = 2.0):
        return [{
            "ip": "192.168.1.50",
            "name": "Living Room LG OLED",
            "brand": "lg",
            "dial_apps_url": "http://192.168.1.50:36866/apps",
        }]

    def fake_dial(url: str, app: str, data: str = ""):
        dial_calls.append((url, app, data))
        return True, "OK"

    res_d = smart_tv.tv_control({"action": "discover"}, discover_fn=fake_discover)
    assert res_d["ok"] is True and "Living Room LG OLED" in res_d["message"]

    res_yt = smart_tv.tv_control(
        {"action": "play_youtube", "query": "nhạc lofi chill"},
        yt_resolver=lambda q: ("dQw4w9WgXcQ", "Lofi Chill Mix"),
        dial_sender=fake_dial,
    )
    assert res_yt["ok"] is True and res_yt["via"] == "dial"
    assert dial_calls[-1] == ("http://192.168.1.50:36866/apps", "YouTube", "v=dQw4w9WgXcQ")

    res_app = smart_tv.tv_control({"action": "open_app", "query": "netflix"}, dial_sender=fake_dial)
    assert res_app["ok"] is True and dial_calls[-1][1] == "Netflix"


def test_tv_youtube_adb_fallback_and_volume_ir_hybrid(tmp_path, monkeypatch):
    monkeypatch.setattr(smart_tv, "TV_PREFS_PATH", str(tmp_path / "tv_prefs.json"))
    monkeypatch.setattr(ir_remote, "IR_PREFS_PATH", str(tmp_path / "ir_prefs.json"))

    smart_tv.tv_control({"action": "set_tv", "tv_ip": "192.168.1.60", "brand": "sony"})
    adb_calls: list[tuple[str, list[str]]] = []
    ir_calls: list[list[str]] = []

    def fake_adb(ip: str, args: list[str]):
        adb_calls.append((ip, args))
        return True, "Starting"

    def fake_ir(cmd: list[str], timeout: int = 5):
        ir_calls.append(cmd)
        return 0, ""

    # No DIAL URL -> seamlessly falls back to Android TV ADB for YouTube
    r_yt = smart_tv.tv_control(
        {"action": "play_youtube", "query": "https://youtu.be/abc12345678"},
        discover_fn=lambda timeout=2.0: [],
        adb_runner=fake_adb,
    )
    assert r_yt["ok"] is True and r_yt["via"] == "adb"
    assert "abc12345678" in " ".join(adb_calls[-1][1])

    # Volume without ADB enabled -> seamlessly uses Mi 10S IR Blaster (Sony 40kHz)
    r_vol = smart_tv.tv_control({"action": "vol_up", "repeat": 2}, ir_runner=fake_ir)
    assert r_vol["ok"] is True and r_vol["via"] == "ir"
    assert sum(1 for c in ir_calls if c[0] == "termux-infrared-transmit" and c[2] == "40000") == 2


def test_tv_control_registered_in_termux_bridge():
    names = {t["name"] for t in termux_bridge.TOOLS}
    assert "tv_control" in names and "ir_remote" in names
