"""Unit tests for Hybrid Online/Offline AI Brain (`offline_brain.py`)."""

from __future__ import annotations

import offline_brain


def test_hybrid_mode_auto_failover(tmp_path, monkeypatch):
    monkeypatch.setattr(offline_brain, "OFFLINE_CONFIG_PATH", str(tmp_path / "offline_config.json"))

    # Default auto: online when net=True, offline when net=False
    assert offline_brain.should_use_offline(net_probe=lambda: True) is False
    assert offline_brain.should_use_offline(net_probe=lambda: False) is True

    # Forced offline
    offline_brain.save_offline_config({"mode": "offline"})
    assert offline_brain.should_use_offline(net_probe=lambda: True) is True

    # Forced online
    offline_brain.save_offline_config({"mode": "online"})
    assert offline_brain.should_use_offline(net_probe=lambda: False) is False


def test_tier1_offline_vietnamese_local_intent_router():
    ir_calls: list[dict] = []
    iot_calls: list[dict] = []
    scene_calls: list[str] = []
    timer_calls: list[tuple[str, int]] = []

    r_time = offline_brain._match_offline_intent("Mấy giờ rồi?")
    assert r_time and r_time["ok"] is True and "giờ" in r_time["message"]

    r_ac = offline_brain._match_offline_intent(
        "Bật điều hòa 25 độ đảo gió",
        ir_fn=lambda a: (ir_calls.append(a) or {"ok": True, "message": "AC 25 OK"}),
    )
    assert r_ac and r_ac["ok"] is True and ir_calls[-1]["temp"] == 25 and ir_calls[-1]["swing"] is True

    r_lt = offline_brain._match_offline_intent(
        "Tắt hết đèn",
        iot_fn=lambda a: (iot_calls.append(a) or {"ok": True, "message": "Lights off"}),
    )
    assert r_lt and r_lt["ok"] is True and iot_calls[-1]["action"] == "off"

    r_sc = offline_brain._match_offline_intent(
        "Bật chế độ xem phim",
        scene_fn=lambda s: (scene_calls.append(s) or {"ok": True, "message": "Movie OK"}),
    )
    assert r_sc and scene_calls[-1] == "movie"

    r_tm = offline_brain._match_offline_intent(
        "Hẹn 30 phút nữa tắt điều hòa",
        timer_fn=lambda d, m: (timer_calls.append((d, m)) or {"ok": True, "message": "Timer OK"}),
    )
    assert r_tm and timer_calls[-1] == ("ac", 30)


def test_tier2_local_llm_fallback_for_open_questions():
    res = offline_brain.handle_offline_command(
        "Giải thích ngắn về định luật Newton",
        intent_fn=lambda t: None,
        llm_fn=lambda p: (True, "Định luật 1 Newton nói về quán tính của vật thể."),
    )
    assert res["ok"] is True and res["offline"] is True and res["tier"] == "local_llm"
    assert "quán tính" in res["message"]
