"""Unit tests for Self-Hosted Xiaozhi Local Voice Server (`xiaozhi_server.py`)."""

from __future__ import annotations

import io
import wave
import numpy as np

import xiaozhi_server as xs


def test_build_ota_response_structure():
    res = xs.build_ota_response(host_ip="192.168.94.163", ws_port=8000)
    assert res["websocket"]["url"] == "ws://192.168.94.163:8000/xiaozhi/v1/"
    assert res["websocket"]["version"] == 1
    assert "firmware" in res
    pub = xs.build_ota_response(public_base_url="https://demo-robot.trycloudflare.com")
    assert pub["websocket"]["url"] == "wss://demo-robot.trycloudflare.com/xiaozhi/v1/"


def test_opus_encode_and_decode_roundtrip():
    # Generate 0.3s 440Hz sine wave WAV at 48kHz mono
    sr = 48000
    t = np.linspace(0.0, 0.3, int(sr * 0.3), endpoint=False)
    pcm = (np.sin(2 * np.pi * 440.0 * t) * 16000.0).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())
    frames = xs.encode_wav_to_opus_frames(buf.getvalue(), target_sr=24000, frame_ms=60)
    assert len(frames) >= 5
    decoded = xs.decode_opus_packets_to_pcm16k(frames)
    assert len(decoded) >= 3200
