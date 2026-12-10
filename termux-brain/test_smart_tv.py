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


def test_smarttube_samsung_ws_lg_webos_and_flipper_ir(tmp_path, monkeypatch):
    from tv_drivers import flipper_ir

    monkeypatch.setattr(smart_tv, "TV_PREFS_PATH", str(tmp_path / "tv_prefs.json"))
    monkeypatch.setattr(ir_remote, "IR_PREFS_PATH", str(tmp_path / "ir_prefs.json"))
    monkeypatch.setattr(flipper_ir, "CUSTOM_IR_DIR", str(tmp_path / "ir_custom"))

    # 1) SmartTube Android TV mod launch
    smart_tv.tv_control({"action": "set_tv", "tv_ip": "192.168.1.70", "brand": "tcl", "adb_enabled": True})
    adb_cmds: list[list[str]] = []
    r_st = smart_tv.tv_control(
        {"action": "play_smarttube", "query": "nhạc thiền"},
        yt_resolver=lambda q: ("xyz98765432", "Nhạc Thiền"),
        adb_runner=lambda ip, args: (adb_cmds.append(args) or True, "OK"),
    )
    assert r_st["ok"] is True and r_st["via"] == "smarttube_adb"
    assert "com.teamsmart.videomanager.tv" in adb_cmds[-1]

    # 2) Samsung Tizen WebSocket + TizenTube REST + WOL
    smart_tv.tv_control({"action": "set_tv", "tv_ip": "192.168.1.71", "tv_mac": "AA:BB:CC:DD:EE:FF", "brand": "samsung"})
    r_ss_app = smart_tv.tv_control({"action": "open_app", "query": "tizentube"}, samsung_app_fn=lambda ip, k: (True, "HTTP 200"))
    assert r_ss_app["ok"] is True and r_ss_app["via"] == "samsung_rest"
    r_ss_key = smart_tv.tv_control({"action": "vol_up"}, samsung_key_fn=lambda ip, a, token="", repeat=1: (True, "OK", "TOK_999"))
    assert r_ss_key["ok"] is True and r_ss_key["via"] == "samsung_ws"
    assert smart_tv.load_tv_prefs()["samsung_token"] == "TOK_999"
    r_wol = smart_tv.tv_control({"action": "wol"}, wol_fn=lambda mac: (True, "OK"))
    assert r_wol["ok"] is True and r_wol["via"] == "wol"

    # 3) LG webOS exact volume 0-100% + on-screen Toast notification
    smart_tv.tv_control({"action": "set_tv", "tv_ip": "192.168.1.72", "brand": "lg"})
    r_lg_vol = smart_tv.tv_control({"action": "set_volume", "volume": 35}, lg_cmd_fn=lambda ip, a, value=None, client_key="": (True, "OK", "LG_KEY_1"))
    assert r_lg_vol["ok"] is True and r_lg_vol["via"] == "lg_webos" and "35%" in r_lg_vol["message"]
    r_lg_toast = smart_tv.tv_control({"action": "notify", "query": "Đến giờ uống thuốc!"}, lg_cmd_fn=lambda ip, a, value=None, client_key="": (True, "OK", client_key))
    assert r_lg_toast["ok"] is True and r_lg_toast["via"] == "lg_webos"

    # 4) Flipper Zero `.ir` file loader (both parsed NEC and raw timings)
    ir_dir = tmp_path / "ir_custom"
    ir_dir.mkdir()
    (ir_dir / "projector_benq.ir").write_text(
        "Filetype: IR signals file\nVersion: 1\n#\n"
        "name: Power\ntype: parsed\nprotocol: NEC\naddress: 00 00 00 00\ncommand: 08 00 00 00\n#\n"
        "name: Freeze\ntype: raw\nfrequency: 38000\nduty_cycle: 0.33\ndata: 9000 4500 560 560 560 1690 560\n",
        encoding="utf-8",
    )
    ir_tx: list[list[str]] = []
    r_list = smart_tv.tv_control({"action": "list_custom_ir"})
    assert r_list["ok"] is True and r_list["files"][0]["file"] == "projector_benq"
    r_p = flipper_ir.transmit_custom_ir("projector", "Power", ir_dir=str(ir_dir), runner=lambda cmd, timeout=5: (ir_tx.append(cmd) or 0, ""))
    assert r_p["ok"] is True and ir_tx[-1][2] == "38000"
    r_raw = flipper_ir.transmit_custom_ir("projector", "Freeze", ir_dir=str(ir_dir), runner=lambda cmd, timeout=5: (ir_tx.append(cmd) or 0, ""))
    assert r_raw["ok"] is True and "9000,4500" in ir_tx[-1][3]


def test_tv_control_registered_in_termux_bridge():
    names = {t["name"] for t in termux_bridge.TOOLS}
    assert "tv_control" in names and "ir_remote" in names
