"""Unit tests for Single-Source-of-Truth `sync_state.py`."""

from __future__ import annotations

import sync_state


def test_sync_state_reports_cloud_when_robot_not_on_local_ws():
    st = sync_state.build_sync_state(
        robot_info={"online": True, "ip": "192.168.94.55", "name": "Domee", "count": 1},
        probe_override={
            "pc_brain_online": True,
            "pc_brain_url": "http://192.168.94.163:8890",
            "local_server_online": True,
            "local_clients": [],
            "local_active_voice": "Hải Đăng",
            "local_ota_url": "http://192.168.94.163:8003/xiaozhi/ota/",
        },
    )
    assert st["ok"] is True
    assert st["robot"]["online"] is True
    assert st["voice"]["robot_on_local_server"] is False
    assert st["voice"]["direct_channel"] == "xiaozhi_cloud"
    assert st["ecosystem"]["pc_brain_online"] is True
    assert st["ram"]["total_mb"] > 0


def test_sync_state_reports_local_pc_when_robot_connected_to_ws():
    st = sync_state.build_sync_state(
        robot_info={"online": True, "ip": "192.168.94.55", "name": "Domee", "count": 1},
        probe_override={
            "pc_brain_online": True,
            "pc_brain_url": "http://192.168.94.163:8890",
            "local_server_online": True,
            "local_clients": [{"session_id": "abc", "ip": "192.168.94.55"}],
            "local_active_voice": "Hải Đăng",
            "local_ota_url": "http://192.168.94.163:8003/xiaozhi/ota/",
        },
    )
    assert st["voice"]["robot_on_local_server"] is True
    assert st["voice"]["direct_channel"] == "local_pc"


def test_play_music_does_not_fire_redundant_stop_media(monkeypatch):
    import music_server
    calls = []
    monkeypatch.setattr(music_server, "_LAST_ROBOT_IP", "192.168.94.127")
    monkeypatch.setattr(
        music_server,
        "_robot_request",
        lambda ip, method, path, body=None, timeout=3.0: (calls.append((path, body)), (200, '{"success":true}'))[1],
    )
    code, res = music_server.proxy_robot_control({"action": "play_music", "song": "Test"})
    assert code == 200 and res["ok"] is True
    assert len(calls) == 1 and b"play_music" in calls[0][1]


def test_autoplay_toggle_and_related_next(monkeypatch):
    import music_server
    with music_server._PL_LOCK:
        music_server._PL_STATE["autoplay"] = True
        music_server._PL_STATE["active"] = False
        music_server._PL_STATE["history"] = []
        music_server._PL_STATE["current"] = {"id": "abc12345678", "title": "Song A", "artist": "Artist A"}

    res = music_server.control_playlist({"action": "toggle_autoplay"})
    assert res["ok"] is True and res["autoplay"] is False
    res2 = music_server.control_playlist({"action": "toggle_autoplay", "enabled": True})
    assert res2["ok"] is True and res2["autoplay"] is True

    monkeypatch.setattr(
        music_server,
        "search_youtube",
        lambda q, limit=10: [
            {"id": "abc12345678", "title": "Song A", "artist": "Artist A", "duration": 200, "url": "https://youtube.com/watch?v=abc12345678"},
            {"id": "xyz98765432", "title": "Song B", "artist": "Artist B", "duration": 210, "url": "https://youtube.com/watch?v=xyz98765432"},
        ],
    )
    monkeypatch.setattr(music_server, "yt_dlp", None)
    picked = music_server._fetch_youtube_related("abc12345678", "Song A", "Artist A")
    assert picked is not None
    assert picked["id"] == "xyz98765432"

    played = []
    monkeypatch.setattr(music_server, "play_exact_item", lambda p: (played.append(p), (200, {"ok": True}))[1])
    nxt = music_server.control_playlist({"action": "next"})
    assert nxt["ok"] is True and nxt["title"] == "Song B"
    assert len(played) == 1 and played[0]["id"] == "xyz98765432"


def test_pc_device_detection_and_host_port(monkeypatch):
    import music_server
    assert music_server._split_host_port("192.168.237.163:8890") == ("192.168.237.163", 8890)
    assert music_server._split_host_port("192.168.237.127") == ("192.168.237.127", 80)
    assert music_server._detect_robot_type({"screen_type": "pc", "type": "pc"}) == "pc"
    assert music_server._default_robot_name("192.168.237.163:8890", "pc") == "Máy tính (.163)"

    sent = []
    monkeypatch.setattr(music_server, "_LAST_ROBOT_IP", "192.168.237.163:8890")
    monkeypatch.setattr(music_server, "_get_self_lan_ip", lambda peer="": "192.168.237.105")
    monkeypatch.setattr(
        music_server,
        "_robot_request",
        lambda ip, method, path, body=None, timeout=3.0: (sent.append((ip, body)), (200, '{"ok":true}'))[1],
    )
    code, res = music_server.proxy_robot_control({"action": "play_music", "song": "vid:abc12345678"})
    assert code == 200 and res["ok"] is True
    assert b"http://192.168.237.105:8888/stream/abc12345678.mp3" in sent[0][1]
