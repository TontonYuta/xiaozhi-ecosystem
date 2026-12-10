"""Unit tests for modular Smart Home IoT Hub (`iot_hub.py`)."""

from __future__ import annotations

import iot_hub
import termux_bridge


def test_iot_local_tasmota_shelly_and_all_lights(tmp_path, monkeypatch):
    monkeypatch.setattr(iot_hub, "IOT_CONFIG_PATH", str(tmp_path / "iot_config.json"))
    http_calls: list[tuple[str, str]] = []

    def fake_http(url: str, *, method: str = "GET", payload=None, timeout: float = 3.5):
        http_calls.append((method, url))
        return True, "OK"

    r1 = iot_hub.iot_control({"action": "add_device", "name": "Đèn phòng ngủ", "driver": "tasmota", "type": "light", "ip": "192.168.1.80"})
    r2 = iot_hub.iot_control({"action": "add_device", "name": "Ổ cắm quạt", "driver": "shelly", "type": "switch", "ip": "192.168.1.81"})
    assert r1["ok"] is True and r2["ok"] is True

    # Accent-insensitive voice lookup + brightness dimmer
    r_on = iot_hub.iot_control({"action": "on", "target": "den phong ngu", "brightness": 40}, http_fn=fake_http)
    assert r_on["ok"] is True and "Dimmer%2040" in http_calls[-1][1]

    r_sw = iot_hub.iot_control({"action": "off", "target": "o cam quat"}, http_fn=fake_http)
    assert r_sw["ok"] is True and "relay/0?turn=off" in http_calls[-1][1]

    r_all = iot_hub.iot_control({"action": "off", "target": "tất cả đèn"}, http_fn=fake_http)
    assert r_all["ok"] is True and r_all["count"] == 1


def test_iot_home_assistant_sync_control_and_sensors(tmp_path, monkeypatch):
    monkeypatch.setattr(iot_hub, "IOT_CONFIG_PATH", str(tmp_path / "iot_config.json"))
    ha_calls: list[tuple[str, str, dict | None]] = []

    def fake_ha(url: str, token: str, path: str, *, method: str = "GET", payload=None, timeout: float = 4.0):
        ha_calls.append((method, path, payload))
        if path == "/api/states":
            return True, [
                {"entity_id": "light.living_room", "state": "off", "attributes": {"friendly_name": "Đèn phòng khách"}},
                {"entity_id": "cover.curtain", "state": "closed", "attributes": {"friendly_name": "Rèm phòng khách"}},
                {"entity_id": "sensor.room_temp", "state": "26.5", "attributes": {"friendly_name": "Nhiệt độ phòng", "device_class": "temperature", "unit_of_measurement": "°C"}},
            ]
        return True, {}

    r_cfg = iot_hub.iot_control(
        {"action": "configure_ha", "ha_url": "http://192.168.1.100:8123", "ha_token": "SECRET_TOK"},
        ha_fn=fake_ha,
    )
    assert r_cfg["ok"] is True and len(r_cfg["devices"]) == 3

    r_lt = iot_hub.iot_control({"action": "on", "target": "đèn phòng khách", "brightness": 75}, ha_fn=fake_ha)
    assert r_lt["ok"] is True and ha_calls[-1] == ("POST", "/api/services/light/turn_on", {"entity_id": "light.living_room", "brightness_pct": 75})

    r_cv = iot_hub.iot_control({"action": "open", "target": "rèm phòng khách"}, ha_fn=fake_ha)
    assert r_cv["ok"] is True and ha_calls[-1][1] == "/api/services/cover/open_cover"

    r_sn = iot_hub.iot_control({"action": "sensors"})
    assert r_sn["ok"] is True and "26.5°C" in r_sn["message"]


def test_iot_control_registered_in_termux_bridge():
    names = {t["name"] for t in termux_bridge.TOOLS}
    assert "iot_control" in names
