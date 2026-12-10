"""Unit tests for modular Offline Vietnamese Voice Engine (`offline_voice.py`)."""

from __future__ import annotations

import offline_voice


def test_phonemes_to_ids_mapping():
    id_map = {"^": [1], "$": [2], "_": [0], "a": [10], "b": [11]}
    ids = offline_voice._phonemes_to_ids(["a", "x", "b"], id_map)
    assert ids == [1, 10, 0, 11, 0, 2]


def test_get_offline_voice_status_structure():
    st = offline_voice.get_offline_voice_status()
    assert st["ok"] is True
    assert "piper_neural_ready" in st
    assert "offline_stt_ready" in st


def test_synthesize_vietnamese_wav_empty_rejected():
    ok, msg, eng = offline_voice.synthesize_vietnamese_wav("")
    assert ok is False and eng == "none" and isinstance(msg, str)


def test_voice_config_save_and_load(tmp_path, monkeypatch):
    import reminder_tts
    monkeypatch.setattr(reminder_tts, "VOICE_CONFIG_PATH", str(tmp_path / "voice_config.json"))
    d0 = reminder_tts.load_voice_config()
    assert d0["voice"] == "vi-VN-HoaiMyNeural" and d0["rate"] == "+0%"
    d1 = reminder_tts.save_voice_config({"voice": "piper:vi_VN-vais1000-medium", "rate": "+15%"})
    assert d1["voice"] == "piper:vi_VN-vais1000-medium" and d1["rate"] == "+15%"
    d2 = reminder_tts.load_voice_config()
    assert d2["voice"] == "piper:vi_VN-vais1000-medium" and len(d2["voices"]) == 7
    d3 = reminder_tts.save_voice_config({"voice": "vieneu:Hải Đăng", "rate": "+0%", "local_voice_server": True})
    assert d3["voice"] == "vieneu:Hải Đăng" and d3["local_voice_server"] is True


def test_synthesize_vieneu_wav_empty_rejected():
    ok, msg, eng = offline_voice.synthesize_vieneu_wav("", voice="Hải Đăng")
    assert ok is False and eng == "none" and isinstance(msg, str)


def test_ram_optimizer_status_and_release():
    import ram_optimizer
    st = ram_optimizer.get_ram_status()
    assert st["ok"] is True and st["total_mb"] > 0
    res = ram_optimizer.optimize_ram()
    assert res["ok"] is True and "after" in res
