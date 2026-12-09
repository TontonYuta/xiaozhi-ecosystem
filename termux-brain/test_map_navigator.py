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


def test_handle_medical_qa_internal_and_web(monkeypatch):
    import termux_bridge

    monkeypatch.setattr(termux_bridge, "tool_ask_medical_copilot", lambda args: "Paracetamol 500mg còn 100 viên.")
    monkeypatch.setattr(termux_bridge, "tool_medical_web_search", lambda args: "[Nguồn: Tra cứu Y khoa Web công khai] WHO 2024...")
    monkeypatch.setattr(termux_bridge, "tool_read_more_details", lambda: "Chi tiết phác đồ nội bộ...")

    r_empty = music_server.handle_medical_qa({"mode": "internal", "query": ""})
    assert r_empty["ok"] is False

    r_int = music_server.handle_medical_qa({"mode": "internal", "query": "tồn kho paracetamol"})
    assert r_int["ok"] is True and r_int["source"] == "internal"
    assert "nội bộ DoAn2" in r_int["answer"]

    r_web = music_server.handle_medical_qa({"mode": "web", "query": "WHO hypertension"})
    assert r_web["ok"] is True and r_web["source"] == "web"
    assert "Web công khai" in r_web["answer"]

    r_det = music_server.handle_medical_qa({"mode": "details"})
    assert r_det["ok"] is True and "Chi tiết" in r_det["answer"]


def test_voice_command_video_music_medical_and_stop_all(monkeypatch):
    import oled_proxy
    import termux_bridge

    stopped = {"map": False, "video": False}
    monkeypatch.setattr(music_server, "_LAST_ROBOT_IP", "192.168.236.127")
    monkeypatch.setattr(music_server, "get_robot_stream_target", lambda ip: ("lcd", 284, 240))
    monkeypatch.setattr(music_server, "phone_stop_song", lambda: None)
    monkeypatch.setattr(music_server, "proxy_robot_control", lambda payload: (200, {"ok": True}))
    monkeypatch.setattr(music_server, "_abort_active_streams", lambda: None)
    monkeypatch.setattr(map_navigator, "stop_map", lambda: (stopped.__setitem__("map", True) or {"ok": True}))
    monkeypatch.setattr(oled_proxy, "stop_oled_video_from_app", lambda: (stopped.__setitem__("video", True) or (200, {"ok": True})))
    monkeypatch.setattr(oled_proxy, "start_oled_video_from_app", lambda *a, **kw: (200, {"ok": True, "message": "Đang chiếu video"}))
    monkeypatch.setattr(music_server, "play_exact_item", lambda payload: (200, {"ok": True, "message": f"Đang phát {payload['query']}"}))
    monkeypatch.setattr(termux_bridge, "tool_ask_medical_copilot", lambda args: "Tồn kho 50 hộp.")
    monkeypatch.setattr(termux_bridge, "tool_medical_web_search", lambda args: "[Nguồn: Tra cứu Y khoa Web công khai] WHO 2024.")

    rv = music_server.handle_voice_command("Mở video Lạc Trôi")
    assert rv["ok"] is True and rv["intent"] == "video_play"

    rm = music_server.handle_voice_command("Phát nhạc Sơn Tùng MTP")
    assert rm["ok"] is True and rm["intent"] == "music_play"

    ri = music_server.handle_voice_command("Kiểm tra tồn kho Paracetamol")
    assert ri["ok"] is True and ri["intent"] == "medical_internal" and "nội bộ DoAn2" in ri["message"]

    rw = music_server.handle_voice_command("Tra web y khoa phác đồ WHO tăng huyết áp")
    assert rw["ok"] is True and rw["intent"] == "medical_web" and "Web công khai" in rw["message"]

    res_stop = music_server.stop_everything()
    assert res_stop["ok"] is True
    assert stopped["map"] is True and stopped["video"] is True


