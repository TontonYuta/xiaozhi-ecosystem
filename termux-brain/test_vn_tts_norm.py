"""Unit tests for Vietnamese TTS Text Normalizer (`vn_tts_norm.py`)."""

from __future__ import annotations

from vn_tts_norm import normalize_for_tts


def test_dates():
    assert normalize_for_tts("Hôm nay là 10/12/2026") == "Hôm nay là ngày 10 tháng 12 năm 2026"
    assert normalize_for_tts("Hẹn ngày 05/09/2026") == "Hẹn ngày 5 tháng 9 năm 2026"
    assert normalize_for_tts("Nhắc ngày 15/12 đi họp") == "Nhắc ngày 15 tháng 12 đi họp"


def test_units_medical_and_speed():
    assert normalize_for_tts("Tốc độ 60 km/h") == "Tốc độ 60 ki-lô-mét trên giờ"
    assert normalize_for_tts("Liều 15 mg/kg/ngày") == "Liều 15 mi-li-gam trên ki-lô-gam mỗi ngày"
    assert normalize_for_tts("Uống 2 lần/ngày") == "Uống 2 lần mỗi ngày"
    assert normalize_for_tts("Huyết áp 120/80 mmHg") == "Huyết áp 120 trên 80 mi-li-mét thủy ngân"


def test_ratios_fractions_and_division():
    assert normalize_for_tts("Hoạt động 24/7") == "Hoạt động 24 trên 7"
    assert normalize_for_tts("Uống 3/4 cốc nước") == "Uống 3 phần 4 cốc nước"
    assert normalize_for_tts("Tính 10 / 2 bằng 5") == "Tính 10 chia 2 bằng 5"
    assert normalize_for_tts("RAM trống 2120/7519 MB") == "RAM trống 2120 trên 7519 MB"


def test_word_alternatives_and_symbols():
    assert normalize_for_tts("Chế độ bật/tắt TV/điều hòa/quạt") == "Chế độ bật hoặc tắt TV hoặc điều hòa hoặc quạt"
    assert normalize_for_tts("Nhiệt độ 26°C, pin 85%") == "Nhiệt độ 26 độ C, pin 85 phần trăm"


def test_preserves_urls():
    out = normalize_for_tts("Mở link http://192.168.94.163:8003/xiaozhi/ota/ lúc 10/12/2026")
    assert "http://192.168.94.163:8003/xiaozhi/ota/" in out
    assert "ngày 10 tháng 12 năm 2026" in out


def test_strips_stray_chinese_cjk():
    assert normalize_for_tts("Xin chào 你好, hôm nay 10/12/2026 rất tốt 很好") == "Xin chào , hôm nay ngày 10 tháng 12 năm 2026 rất tốt"
