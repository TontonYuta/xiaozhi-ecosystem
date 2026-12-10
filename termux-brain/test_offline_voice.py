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
