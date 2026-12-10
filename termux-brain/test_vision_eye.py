"""Unit tests for Mi 10S AI Vision Eye (`vision_eye.py`)."""

from __future__ import annotations

import base64
import io

import termux_bridge
import vision_eye


def _make_dummy_jpeg() -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (30, 120, 220)).save(buf, format="JPEG")
    return buf.getvalue()


def test_vision_see_capture_and_gemini_medicine_auto_mode(tmp_path, monkeypatch):
    monkeypatch.setattr(vision_eye, "VISION_CONFIG_PATH", str(tmp_path / "vision_config.json"))
    monkeypatch.setattr(vision_eye, "LAST_PHOTO_PATH", str(tmp_path / "last_vision.jpg"))
    monkeypatch.setattr(vision_eye, "ENV_PATH", str(tmp_path / ".env"))

    vision_eye.save_vision_config({"gemini_api_key": "FAKE_GEMINI_KEY"})
    dummy_jpg = _make_dummy_jpeg()

    def fake_cam(cmd: list[str], timeout: int = 12):
        with open(cmd[-1], "wb") as f:
            f.write(dummy_jpg)
        return 0, ""

    prompts: list[str] = []

    def fake_gemini(key: str, model: str, img_bytes: bytes, prompt: str):
        prompts.append(prompt)
        return True, "Đây là Paracetamol 500mg, giảm đau hạ sốt."

    res = vision_eye.vision_see(
        {"question": "Vỉ thuốc này uống liều sao?"},
        cam_runner=fake_cam,
        gemini_fn=fake_gemini,
    )
    assert res["ok"] is True and res["captured"] is True
    assert res["mode"] == "medicine" and res["provider"] == "gemini"
    assert "Paracetamol" in res["message"]
    assert "dược sĩ" in prompts[-1].lower()


def test_vision_see_base64_upload_and_no_key_graceful(tmp_path, monkeypatch):
    monkeypatch.setattr(vision_eye, "VISION_CONFIG_PATH", str(tmp_path / "vision_config.json"))
    monkeypatch.setattr(vision_eye, "LAST_PHOTO_PATH", str(tmp_path / "last_vision.jpg"))
    monkeypatch.setattr(vision_eye, "ENV_PATH", str(tmp_path / ".env"))

    b64 = base64.b64encode(_make_dummy_jpeg()).decode("ascii")
    res = vision_eye.vision_see({"question": "Dịch tờ này", "image_b64": b64})
    assert res["captured"] is True and res["mode"] == "translate"
    assert res["ok"] is False and "API Key" in res["message"]


def test_vision_see_registered_in_termux_bridge():
    names = {t["name"] for t in termux_bridge.TOOLS}
    assert "vision_see" in names
