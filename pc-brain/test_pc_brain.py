"""Unit tests for modular Xiaozhi PC Brain Host (`pc-brain/`)."""

from __future__ import annotations

import config
import llm_engine
import server
import tts_engine


def test_config_defaults_and_hardware_profile():
    cfg = config.load_config()
    assert cfg.port == 8890
    assert cfg.discovery_port == 8891
    hw = llm_engine.get_host_hardware()
    assert hw["cpu_cores"] >= 1
    assert hw["recommended_model"] in ("qwen2.5:7b", "qwen2.5:3b", "qwen2.5:1.5b")


def test_llm_engine_detects_ollama_and_llama_cpp():
    cfg = config.load_config()
    # Ollama detected
    bk_ol = llm_engine.detect_backend(
        cfg,
        getter=lambda url, timeout=1.5: (True, {"models": [{"name": "qwen2.5:7b"}]}) if "/api/tags" in url else (False, None),
    )
    assert bk_ol["ready"] is True and bk_ol["backend"] == "ollama" and "qwen2.5:7b" in bk_ol["models"]

    # Fallback to llama.cpp when Ollama offline
    bk_ll = llm_engine.detect_backend(
        cfg,
        getter=lambda url, timeout=1.5: (True, {"data": [{"id": "qwen2.5-7b-q4_k_m.gguf"}]}) if "/v1/models" in url else (False, None),
    )
    assert bk_ll["ready"] is True and bk_ll["backend"] == "llama_cpp"


def test_chat_completion_ollama_and_llama_cpp():
    cfg = config.load_config()
    posted: list[tuple[str, dict]] = []

    def fake_post(url: str, payload: dict, timeout: float = 45.0):
        posted.append((url, payload))
        if "/api/chat" in url:
            return True, {"message": {"content": "Xin chào từ PC Brain Ollama!"}}
        return True, {"choices": [{"message": {"content": "Xin chào từ PC Brain llama.cpp!"}}]}

    r1 = llm_engine.chat_completion(
        cfg,
        [{"role": "user", "content": "Chào"}],
        backend_fn=lambda c: {"ready": True, "backend": "ollama", "url": "http://127.0.0.1:11434", "models": ["qwen2.5:7b"]},
        poster=fake_post,
    )
    assert r1["ok"] is True and "Ollama" in r1["message"]
    assert posted[-1][1]["options"]["num_ctx"] == cfg.num_ctx

    r2 = llm_engine.chat_completion(
        cfg,
        [{"role": "user", "content": "Chào"}],
        backend_fn=lambda c: {"ready": True, "backend": "llama_cpp", "url": "http://127.0.0.1:8080", "models": ["qwen.gguf"]},
        poster=fake_post,
    )
    assert r2["ok"] is True and "llama.cpp" in r2["message"]


def test_build_status_and_tts_detect():
    st = server.build_status(config.load_config())
    assert st["ok"] is True and st["service"] == "xiaozhi-pc-brain"
    assert tts_engine.detect_tts_engine() in ("vieneu", "piper", "espeak-ng", "say", "none")


def test_desktop_ui_and_termux_url_present():
    import os
    assert os.path.isfile(server._DESKTOP_UI_PATH)
    with open(server._DESKTOP_UI_PATH, encoding="utf-8") as f:
        html = f.read()
    assert "Xiaozhi Desktop" in html
    assert "/api/proxy/sync_state" in html
    assert "Ctrl+K" in html or "cmdk" in html.lower()
    assert server.get_termux_base_url().startswith("http")


def test_pc_media_status_and_volume(monkeypatch):
    import pc_media
    monkeypatch.setattr(pc_media, "_run_quiet", lambda cmd, timeout=2.5: (0, "Volume: 0.72"))
    st = pc_media.get_status("Test PC", "192.168.1.50")
    assert st["screen_type"] == "pc" and st["type"] == "pc"
    assert st["name"] == "Test PC" and st["is_playing"] is False
    res = pc_media.set_system_volume(55)
    assert res["ok"] is True and res["volume"] == 55
    br = pc_media.set_system_brightness(45)
    assert br["ok"] is True and br["brightness"] == 45
    mk = pc_media.media_key("media_next")
    assert "ok" in mk
