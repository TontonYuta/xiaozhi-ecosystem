"""Unit tests for Google Maps Mini Navigator (`map_navigator.py`) and voice routing."""

from __future__ import annotations

import io
from unittest import mock

from PIL import Image

import map_navigator
import music_server


def _make_fake_tile_png() -> bytes:
    img = Image.new("RGB", (256, 256), (232, 238, 244))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_mercator_and_haversine():
    x, y = map_navigator.latlon_to_world_px(21.028511, 105.854165, 16)
    assert x > 0 and y > 0
    d = map_navigator.haversine_m(21.028511, 105.854165, 21.037511, 105.854165)
    assert 950.0 < d < 1050.0


def test_vietnamese_formatters():
    assert map_navigator.format_distance_vi(245) == "240 m" or map_navigator.format_distance_vi(245) == "250 m"
    assert map_navigator.format_distance_vi(1450) == "1.4 km" or map_navigator.format_distance_vi(1450) == "1.5 km"
    assert map_navigator.format_duration_vi(720) == "12 phút"
    assert map_navigator.format_duration_vi(4500) == "1g 15p"
    arrow, text = map_navigator.format_maneuver_vi("turn", "right", "Đinh Tiên Hoàng")
    assert arrow == "→"
    assert "Rẽ phải" in text and "Đinh Tiên Hoàng" in text


def test_render_map_frame_jpeg_browse_and_route():
    fake_tile = _make_fake_tile_png()
    with mock.patch.object(map_navigator, "fetch_map_tile", return_value=fake_tile):
        jpg_browse = map_navigator.render_map_frame_jpeg(
            lat=21.0285,
            lon=105.8542,
            zoom=16,
            width=284,
            height=240,
            gps_source="gps:gps",
            area_label="Hoàn Kiếm",
        )
        assert jpg_browse[:2] == b"\xff\xd8"
        im = Image.open(io.BytesIO(jpg_browse))
        assert im.size == (280, 240)

        route = {
            "points": [(21.0285, 105.8542), (21.0310, 105.8560), (21.0350, 105.8580)],
            "distance_m": 1250.0,
            "duration_s": 300.0,
            "next_arrow": "→",
            "next_text": "Rẽ phải Lê Thái Tổ",
            "next_dist_m": 220.0,
        }
        jpg_route = map_navigator.render_map_frame_jpeg(
            lat=21.0285,
            lon=105.8542,
            zoom=16,
            width=284,
            height=240,
            route=route,
            dest_name="Hồ Hoàn Kiếm",
            speed_kmh=28.0,
            bearing=45.0,
        )
        assert jpg_route[:2] == b"\xff\xd8"
        assert len(jpg_route) > 2000


def test_voice_commands_for_map(monkeypatch):
    calls: list[tuple] = []
    monkeypatch.setattr(music_server, "_LAST_ROBOT_IP", "192.168.236.127")
    monkeypatch.setattr(music_server, "get_robot_stream_target", lambda ip: ("lcd", 284, 240))
    monkeypatch.setattr(
        map_navigator,
        "start_map",
        lambda **kw: (calls.append(("start", kw)) or {"ok": True, "active": True, "destination": kw.get("destination", ""), "message": "ok"}),
    )
    monkeypatch.setattr(
        map_navigator,
        "set_map_zoom",
        lambda delta=0, zoom=None: (calls.append(("zoom", delta)) or {"ok": True, "zoom": 17, "message": "zoom"}),
    )
    monkeypatch.setattr(
        map_navigator,
        "stop_map",
        lambda: (calls.append(("stop", None)) or {"ok": True, "active": False, "message": "stopped"}),
    )

    r1 = music_server.handle_voice_command("Chỉ đường tới Hồ Hoàn Kiếm")
    assert r1["ok"] is True and r1["intent"] == "map_start"
    assert calls[-1][1]["destination"] == "Hồ Hoàn Kiếm"

    r2 = music_server.handle_voice_command("Phóng to bản đồ")
    assert r2["ok"] is True and r2["intent"] == "map_zoom"
    assert calls[-1] == ("zoom", 1)

    r3 = music_server.handle_voice_command("Tắt bản đồ")
    assert r3["ok"] is True and r3["intent"] == "map_stop"
    assert calls[-1] == ("stop", None)
