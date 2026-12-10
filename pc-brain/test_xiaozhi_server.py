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


def test_streaming_opus_vad_triggers_on_speech_then_silence():
    sr = 16000
    # 0.3s silence + 0.5s speech tone + 1.0s silence
    sil1 = np.zeros(int(sr * 0.3), dtype=np.int16)
    t = np.linspace(0.0, 0.5, int(sr * 0.5), endpoint=False)
    speech = (np.sin(2 * np.pi * 400.0 * t) * 12000.0).astype(np.int16)
    sil2 = np.zeros(int(sr * 1.0), dtype=np.int16)
    full = np.concatenate([sil1, speech, sil2])
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(full.tobytes())
    frames = xs.encode_wav_to_opus_frames(buf.getvalue(), target_sr=16000, frame_ms=60)
    vad = xs._StreamingOpusVad()
    triggered_pcm = None
    for f in frames:
        trig, pcm = vad.feed(f)
        if trig:
            triggered_pcm = pcm
            break
    assert triggered_pcm is not None
    assert len(triggered_pcm) >= 8000


def test_streaming_opus_encoder_and_clause_splitter():
    clauses, rem = xs._pop_ready_clauses("Chào bạn, tôi khỏe lắm! Hôm nay bạn thế nào", flush=False)
    assert clauses == ["Chào bạn, tôi khỏe lắm!"]
    assert rem == "Hôm nay bạn thế nào"
    clauses2, rem2 = xs._pop_ready_clauses(rem, flush=True)
    assert clauses2 == ["Hôm nay bạn thế nào"]
    assert rem2 == ""

    enc = xs._StreamingOpusEncoder(target_sr=24000, frame_ms=60)
    # 0.32s @ 48kHz (same shape as VieNeu infer_stream chunk)
    t = np.linspace(0.0, 0.32, 15360, endpoint=False)
    chunk = (np.sin(2 * np.pi * 440.0 * t) * 0.5).astype(np.float32)
    pkts = enc.feed_float32(chunk, 48000) + enc.flush()
    assert len(pkts) >= 5


def test_local_tools_intent_routing():
    import local_tools

    r_time = local_tools.route_voice_intent("Bây giờ là mấy giờ rồi?")
    assert r_time["mode"] == "direct"
    assert "giờ" in r_time["reply"]

    r_weather = local_tools.route_voice_intent("Thời tiết Hà Nội hôm nay thế nào?")
    assert r_weather["mode"] == "tool" and r_weather["tool"] == "weather"

    r_music = local_tools.route_voice_intent("Mở bài hát Lạc Trôi giúp tôi")
    assert r_music["mode"] == "tool" and r_music["tool"] == "termux_voice"

    r_med = local_tools.route_voice_intent("Liều dùng paracetamol cho người lớn là bao nhiêu?")
    assert r_med["mode"] == "tool" and r_med["tool"] == "medical"

    r_web = local_tools.route_voice_intent("Giá vàng hôm nay bao nhiêu?")
    assert r_web["mode"] == "tool" and r_web["tool"] == "web_search"

    r_chat = local_tools.route_voice_intent("Kể tôi nghe một câu chuyện vui đi")
    assert r_chat["mode"] == "chat"
