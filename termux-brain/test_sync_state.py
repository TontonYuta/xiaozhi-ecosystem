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
