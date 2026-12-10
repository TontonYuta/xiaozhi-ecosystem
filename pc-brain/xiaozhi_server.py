"""Self-Hosted Xiaozhi ESP32-S3 Voice Server (100% Offline, VieNeu Hải Đăng TTS + Mi 10S Ollama).

Replaces Xiaozhi Cloud (`api.tenclass.net`) completely for Domee / Round LCD / OLED robots:
  - HTTP OTA Server   (:8003) -> `POST /xiaozhi/ota/` returns local WebSocket URL
  - WebSocket Server  (:8000) -> `/xiaozhi/v1/` (Xiaozhi binary v1/v2/v3 Opus protocol)
  - STT (Vietnamese)  -> `faster-whisper` (int8 CPU, offline)
  - LLM (Vietnamese)  -> Mi 10S Ollama (`http://192.168.94.192:11434`, `qwen2.5:1.5b`)
  - TTS (48kHz->24k)  -> `VieNeu-TTS` (`Hải Đăng` / `Trúc Ly`) via `tts_engine.py`
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import re
import socket
import struct
import threading
import time
import urllib.request
import uuid
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import av
import numpy as np

import local_tools
import tts_engine


def _load_dotenv_file() -> None:
    env_p = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    if not os.path.isfile(env_p):
        return
    try:
        with open(env_p, encoding="utf-8") as f:
            for line in f:
                s = line.strip()
                if not s or s.startswith("#") or "=" not in s:
                    continue
                k, v = s.split("=", 1)
                k = k.strip()
                v = v.strip().strip("'\"")
                if k and k not in os.environ:
                    os.environ[k] = v
    except OSError:
        pass


_load_dotenv_file()

OTA_PORT = int(os.environ.get("XIAOZHI_OTA_PORT", "8003"))
WS_PORT = int(os.environ.get("XIAOZHI_WS_PORT", "8000"))
PUBLIC_URL = os.environ.get("XIAOZHI_PUBLIC_URL", "").strip().rstrip("/")
OLLAMA_URL = os.environ.get("XIAOZHI_OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
OLLAMA_MODEL = os.environ.get("XIAOZHI_OLLAMA_MODEL", "qwen2.5:3b")
TTS_VOICE = os.environ.get("XIAOZHI_TTS_VOICE", "Hải Đăng")
WHISPER_MODEL = os.environ.get("XIAOZHI_WHISPER_MODEL", "small")

SERVER_SR = 24000
FRAME_MS = 60
SAMPLES_PER_FRAME = SERVER_SR * FRAME_MS // 1000  # 1440 samples @ 24kHz

SYSTEM_PROMPT = (
    "Bạn là robot Xiaozhi giọng Hải Đăng. "
    "CHỈ trả lời tiếng Việt có dấu, ngắn gọn 1-2 câu, không dùng chữ Trung hay markdown."
)

_WHISPER_LOCK = threading.Lock()
_WHISPER_INST: Any = None
_STATE_LOCK = threading.Lock()
_ACTIVE_VOICE: str = TTS_VOICE
_CONNECTED_CLIENTS: dict[str, dict[str, Any]] = {}
_FILLER_OPUS_CACHE: dict[str, list[bytes]] = {}
_FILLER_TEXT = "Để mình xem chút nhé."


def prewarm_filler_opus() -> None:
    """Pre-synthesize 0ms RAM-cached Opus filler frames for active voice (instant ack during tool calls)."""
    try:
        tts_engine.prewarm_vieneu()
        with _STATE_LOCK:
            v = _ACTIVE_VOICE
        ok, wav = tts_engine.synthesize_vieneu_wav(_FILLER_TEXT, v)
        if ok and isinstance(wav, (bytes, bytearray)):
            frames = encode_wav_to_opus_frames(bytes(wav), SERVER_SR, FRAME_MS)
            if frames:
                _FILLER_OPUS_CACHE[v] = frames
                print(f"[Xiaozhi Local] 0ms Filler Opus cached for '{v}' ({len(frames)} frames)", flush=True)
    except Exception as exc:
        print(f"[Xiaozhi Local] Filler cache skipped: {exc}", flush=True)


def get_local_voice_status() -> dict[str, Any]:
    with _STATE_LOCK:
        clients = list(_CONNECTED_CLIENTS.values())
        voice = _ACTIVE_VOICE
    return {
        "ok": True,
        "voice": voice,
        "client_count": len(clients),
        "connected_clients": clients,
        "ota_url": f"http://{get_lan_ip()}:{OTA_PORT}/xiaozhi/ota/",
    }


def set_active_voice(voice_name: str) -> str:
    global _ACTIVE_VOICE
    clean = str(voice_name or "").strip()
    if clean.startswith("vieneu:"):
        clean = clean.split(":", 1)[1].strip()
    if clean:
        with _STATE_LOCK:
            _ACTIVE_VOICE = clean
        print(f"[Xiaozhi Local] Active voice switched live -> {clean}", flush=True)
    with _STATE_LOCK:
        return _ACTIVE_VOICE


def get_lan_ip() -> str:
    env_ip = os.environ.get("XIAOZHI_LAN_IP", "").strip()
    if env_ip:
        return env_ip
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.168.94.192", 80))
        return s.getsockname()[0]
    except OSError:
        try:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
        except OSError:
            return "127.0.0.1"
    finally:
        s.close()


def _get_whisper() -> Any:
    global _WHISPER_INST
    with _WHISPER_LOCK:
        if _WHISPER_INST is None:
            from faster_whisper import WhisperModel
            print(f"[Xiaozhi Local] Loading faster-whisper '{WHISPER_MODEL}' (int8 CPU)...", flush=True)
            _WHISPER_INST = WhisperModel(WHISPER_MODEL, device="cpu", compute_type="int8", cpu_threads=4)
            print(f"[Xiaozhi Local] faster-whisper '{WHISPER_MODEL}' ready!", flush=True)
        return _WHISPER_INST


def build_ota_response(
    host_ip: str | None = None,
    ws_port: int = WS_PORT,
    *,
    public_base_url: str = "",
) -> dict[str, Any]:
    pub = (public_base_url or PUBLIC_URL).strip().rstrip("/")
    if pub:
        ws_url = pub.replace("https://", "wss://", 1).replace("http://", "ws://", 1) + "/xiaozhi/v1/"
    else:
        ip = host_ip or get_lan_ip()
        ws_url = f"ws://{ip}:{ws_port}/xiaozhi/v1/"
    return {
        "websocket": {
            "url": ws_url,
            "token": "local-haidang",
            "version": 1,
        },
        "server_time": {
            "timestamp": int(time.time() * 1000),
            "timezone_offset": 420,
        },
        "firmware": {
            "version": "0.0.1",
            "url": "",
        },
    }


def unpack_binary_audio(data: bytes, version: int) -> bytes:
    if version == 2 and len(data) > 16:
        _, _, _, _, payload_size = struct.unpack("!HHIII", data[:16])
        return data[16 : 16 + payload_size] if len(data) >= 16 + payload_size else data[16:]
    if version == 3 and len(data) > 4:
        _, _, payload_size = struct.unpack("!BBH", data[:4])
        return data[4 : 4 + payload_size] if len(data) >= 4 + payload_size else data[4:]
    return data


def pack_binary_audio(opus_payload: bytes, version: int, timestamp: int = 0) -> bytes:
    if version == 2:
        return struct.pack("!HHIII", 2, 0, 0, timestamp, len(opus_payload)) + opus_payload
    if version == 3:
        return struct.pack("!BBH", 0, 0, len(opus_payload)) + opus_payload
    return opus_payload


class _StreamingOpusVad:
    """Real-time PCM-RMS adaptive VAD for ESP32-S3 CBR Opus frames (16kHz mono)."""

    def __init__(self) -> None:
        self._dec = av.CodecContext.create("opus", "r")
        self._dec.sample_rate = 16000
        self._dec.layout = "mono"
        self._resampler = av.AudioResampler(format="fltp", layout="mono", rate=16000)
        self.reset()

    def reset(self) -> None:
        self.pcm_chunks: list[np.ndarray] = []
        self.speech_started = False
        self.speech_frames = 0
        self.silence_frames = 0
        self.noise_floor = 0.008
        self.peak_rms = 0.0

    def feed(self, payload: bytes) -> tuple[bool, np.ndarray | None]:
        """Feed one raw Opus payload. Returns (triggered, pcm_float32_or_None)."""
        if not payload:
            return False, None
        frame_chunks: list[np.ndarray] = []
        try:
            for frame in self._dec.decode(av.Packet(payload)):
                for rf in self._resampler.resample(frame):
                    frame_chunks.append(rf.to_ndarray().reshape(-1).astype(np.float32))
        except Exception:
            return False, None
        if not frame_chunks:
            return False, None
        pcm = np.concatenate(frame_chunks)
        rms = float(np.sqrt(np.mean(pcm * pcm))) if pcm.size else 0.0
        if rms > self.peak_rms:
            self.peak_rms = rms

        speech_thresh = max(0.018, self.noise_floor * 2.5)
        # Also detect silence when volume drops sharply below user's speaking peak (handles room TV/fan noise)
        silence_thresh = max(0.012, self.noise_floor * 1.7, self.peak_rms * 0.25 if self.speech_started else 0.0)

        self.pcm_chunks.append(pcm)
        if not self.speech_started:
            # Keep 6-frame (~360ms) pre-roll and adapt background noise floor
            if len(self.pcm_chunks) > 6:
                del self.pcm_chunks[:-6]
            if rms < speech_thresh:
                self.noise_floor = max(0.003, min(0.035, 0.92 * self.noise_floor + 0.08 * rms))

        if rms >= speech_thresh and rms >= silence_thresh:
            self.speech_started = True
            self.speech_frames += 1
            self.silence_frames = 0
        elif self.speech_started and rms < silence_thresh:
            self.silence_frames += 1

        if self.speech_started and (
            (self.speech_frames >= 3 and self.silence_frames >= 8)
            or len(self.pcm_chunks) >= 110
        ):
            full_pcm = np.concatenate(self.pcm_chunks)
            self.reset()
            return True, full_pcm
        return False, None

    def flush(self) -> np.ndarray:
        if not self.pcm_chunks:
            return np.zeros(0, dtype=np.float32)
        full_pcm = np.concatenate(self.pcm_chunks)
        self.reset()
        return full_pcm


def decode_opus_packets_to_pcm16k(packets: list[bytes]) -> np.ndarray:
    """Decode raw Opus packets from ESP32-S3 (16kHz mono) into float32 numpy array."""
    if not packets:
        return np.zeros(0, dtype=np.float32)
    dec = av.CodecContext.create("opus", "r")
    dec.sample_rate = 16000
    dec.layout = "mono"
    resampler = av.AudioResampler(format="fltp", layout="mono", rate=16000)
    chunks: list[np.ndarray] = []
    for raw in packets:
        if not raw:
            continue
        try:
            for frame in dec.decode(av.Packet(raw)):
                for rf in resampler.resample(frame):
                    arr = rf.to_ndarray().reshape(-1).astype(np.float32)
                    chunks.append(arr)
        except Exception:
            continue
    return np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.float32)


class _StreamingOpusEncoder:
    """Continuous 48kHz/any -> 24kHz mono 60ms Opus frame encoder with zero inter-chunk clicks."""

    def __init__(self, target_sr: int = SERVER_SR, frame_ms: int = FRAME_MS) -> None:
        self.target_sr = target_sr
        self.step = target_sr * frame_ms // 1000
        self._enc = av.CodecContext.create("opus", "w")
        self._enc.sample_rate = target_sr
        self._enc.layout = "mono"
        self._enc.format = "s16"
        self._enc.bit_rate = 32000
        self._enc.options = {"frame_duration": str(frame_ms), "application": "voip"}
        self._enc.open()
        self._buf = np.zeros(0, dtype=np.int16)
        self._pts = 0

    def feed_float32(self, arr: np.ndarray, in_sr: int) -> list[bytes]:
        if arr.size == 0:
            return []
        if in_sr == self.target_sr * 2 and arr.size >= 2:
            # Exact 2:1 fast decimation (48kHz -> 24kHz) with 2-tap anti-alias average
            n = (arr.size // 2) * 2
            arr = 0.5 * (arr[:n:2] + arr[1:n:2])
        elif in_sr != self.target_sr and arr.size > 1:
            n_out = int(round(arr.size * self.target_sr / in_sr))
            x_old = np.linspace(0.0, 1.0, arr.size, endpoint=False)
            x_new = np.linspace(0.0, 1.0, n_out, endpoint=False)
            arr = np.interp(x_new, x_old, arr).astype(np.float32)
        pcm = np.clip(arr * 32767.0, -32768.0, 32767.0).astype(np.int16)
        self._buf = np.concatenate([self._buf, pcm]) if self._buf.size else pcm
        out: list[bytes] = []
        while self._buf.size >= self.step:
            chunk = self._buf[: self.step].reshape(1, -1)
            self._buf = self._buf[self.step :]
            af = av.AudioFrame.from_ndarray(chunk, format="s16", layout="mono")
            af.sample_rate = self.target_sr
            af.pts = self._pts
            self._pts += self.step
            for pkt in self._enc.encode(af):
                out.append(bytes(pkt))
        return out

    def flush(self) -> list[bytes]:
        out: list[bytes] = []
        if self._buf.size > 0:
            padded = np.pad(self._buf, (0, self.step - self._buf.size), mode="constant").reshape(1, -1)
            self._buf = np.zeros(0, dtype=np.int16)
            af = av.AudioFrame.from_ndarray(padded, format="s16", layout="mono")
            af.sample_rate = self.target_sr
            af.pts = self._pts
            self._pts += self.step
            for pkt in self._enc.encode(af):
                out.append(bytes(pkt))
        for pkt in self._enc.encode(None):
            out.append(bytes(pkt))
        return out


def _normalize_pcm16k(pcm: np.ndarray) -> tuple[np.ndarray, float, float]:
    rms = float(np.sqrt(np.mean(pcm * pcm))) if pcm.size else 0.0
    peak = float(np.max(np.abs(pcm))) if pcm.size else 0.0
    work = pcm
    if peak > 0.95:
        # Attenuate hot/clipped close-mic ESP32-S3 audio so Whisper & Silero don't misclassify it
        work = (pcm * (0.82 / peak)).astype(np.float32)
    elif 0.004 <= peak < 0.65:
        gain = min(18.0, 0.75 / max(peak, 1e-6))
        work = np.clip(pcm * gain, -1.0, 1.0).astype(np.float32)
    return work, rms, peak


def _pcm16k_to_wav_bytes(pcm: np.ndarray) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes((np.clip(pcm, -1.0, 1.0) * 32767.0).astype(np.int16).tobytes())
    return buf.getvalue()


_CLAUSE_SPLIT_RE = re.compile(r"([.!?\n]+|[,;:]\s+)")


def _pop_ready_clauses(buf: str, *, flush: bool = False) -> tuple[list[str], str]:
    clauses: list[str] = []
    while True:
        m = _CLAUSE_SPLIT_RE.search(buf)
        if not m:
            break
        end = m.end()
        piece = buf[:end].strip()
        is_soft = m.group(1).strip() in (",", ";", ":")
        if is_soft and len(piece) < 22:
            # Look for next punctuation after this short comma
            m2 = _CLAUSE_SPLIT_RE.search(buf, end)
            if not m2:
                break
            end = m2.end()
            piece = buf[:end].strip()
        if piece:
            clauses.append(piece)
        buf = buf[end:].lstrip()
    if flush and buf.strip():
        clauses.append(buf.strip())
        buf = ""
    return clauses, buf


def iter_ollama_stream_clauses(
    history: list[dict[str, str]],
    user_text: str,
    *,
    tool_context: str = "",
):
    """Stream Vietnamese reply clauses directly from 100% local Ollama (`stream: true`)."""
    sys_msg = SYSTEM_PROMPT
    if tool_context:
        sys_msg = f"{SYSTEM_PROMPT}\nDữ liệu thực tế vừa tra cứu (hãy tóm tắt tự nhiên 1-2 câu): {tool_context}"
    msgs = [{"role": "system", "content": sys_msg}] + history[-6:] + [{"role": "user", "content": user_text}]
    payload = json.dumps({
        "model": OLLAMA_MODEL,
        "messages": msgs,
        "stream": True,
        "keep_alive": -1,
        "options": {"temperature": 0.4, "num_ctx": 768 if tool_context else 512, "num_predict": 80},
    }, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        f"{OLLAMA_URL}/api/chat",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    buf = ""
    with urllib.request.urlopen(req, timeout=25.0) as resp:
        for raw_line in resp:
            line = raw_line.decode("utf-8", errors="ignore").strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            delta = str((obj.get("message") or {}).get("content") or "")
            if delta:
                buf += delta
                ready, buf = _pop_ready_clauses(buf, flush=False)
                for c in ready:
                    yield c
            if obj.get("done"):
                break
    if buf.strip():
        ready, _ = _pop_ready_clauses(buf, flush=True)
        for c in ready:
            yield c


def prewarm_ollama() -> None:
    """Load local Ollama model into RAM once at startup so first voice turn has zero cold-start."""
    try:
        payload = json.dumps({
            "model": OLLAMA_MODEL,
            "messages": [{"role": "user", "content": "chào"}],
            "stream": False,
            "keep_alive": -1,
            "options": {"num_predict": 1},
        }).encode("utf-8")
        req = urllib.request.Request(
            f"{OLLAMA_URL}/api/chat",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=30.0):
            pass
        print(f"[Xiaozhi Local] Ollama '{OLLAMA_MODEL}' pre-warmed in RAM!", flush=True)
    except Exception as exc:
        print(f"[Xiaozhi Local] Ollama pre-warm skipped ({OLLAMA_URL}): {exc}", flush=True)


def encode_wav_to_opus_frames(wav_bytes: bytes, target_sr: int = SERVER_SR, frame_ms: int = FRAME_MS) -> list[bytes]:
    """Convert WAV bytes (e.g. 48kHz VieNeu) into fixed 60ms Opus frames for ESP32-S3."""
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        in_sr = wf.getframerate()
        n_ch = wf.getnchannels()
        raw_pcm = wf.readframes(wf.getnframes())
    pcm = np.frombuffer(raw_pcm, dtype=np.int16)
    if n_ch > 1:
        pcm = pcm.reshape(-1, n_ch).mean(axis=1).astype(np.int16)

    # Linear resample to target_sr (24kHz)
    if in_sr != target_sr and len(pcm) > 1:
        n_out = int(round(len(pcm) * target_sr / in_sr))
        x_old = np.linspace(0.0, 1.0, len(pcm), endpoint=False)
        x_new = np.linspace(0.0, 1.0, n_out, endpoint=False)
        pcm = np.interp(x_new, x_old, pcm.astype(np.float32)).astype(np.int16)

    enc = av.CodecContext.create("opus", "w")
    enc.sample_rate = target_sr
    enc.layout = "mono"
    enc.format = "s16"
    enc.bit_rate = 32000
    enc.options = {"frame_duration": str(frame_ms), "application": "voip"}
    enc.open()

    step = target_sr * frame_ms // 1000
    rem = len(pcm) % step
    if rem:
        pcm = np.pad(pcm, (0, step - rem), mode="constant")

    frames_out: list[bytes] = []
    pts = 0
    for i in range(0, len(pcm), step):
        chunk = pcm[i : i + step].reshape(1, -1)
        af = av.AudioFrame.from_ndarray(chunk, format="s16", layout="mono")
        af.sample_rate = target_sr
        af.pts = pts
        pts += step
        for pkt in enc.encode(af):
            frames_out.append(bytes(pkt))
    for pkt in enc.encode(None):
        frames_out.append(bytes(pkt))
    return frames_out


_STT_HALLUCINATIONS = (
    "la la school",
    "lalaschool",
    "ghiền mì gõ",
    "subscribe cho kênh",
    "đăng ký kênh",
    "cảm ơn các bạn đã xem",
    "hẹn gặp lại các bạn",
    "xin chào tất cả các bạn",
    "xin chào các bạn",
    "cảm ơn các bạn đã theo dõi",
)


def transcribe_pcm16k(pcm: np.ndarray) -> str:
    if len(pcm) < 3200:  # < 0.2s
        return ""
    work, rms, peak = _normalize_pcm16k(pcm)
    if peak < 0.004:
        print(f"[Xiaozhi STT] Too quiet (rms={rms:.4f}, peak={peak:.4f}), skipping.", flush=True)
        return ""
    # Silero VAD ONNX (~6ms): reject quiet background noise; NEVER drop loud close-mic speech (rms >= 0.025)
    try:
        from faster_whisper.vad import VadOptions, get_speech_timestamps
        ts = get_speech_timestamps(
            work,
            VadOptions(threshold=0.25, min_speech_duration_ms=140, min_silence_duration_ms=300),
        )
        if ts:
            s0 = max(0, int(ts[0]["start"]) - 2400)
            s1 = min(len(work), int(ts[-1]["end"]) + 2400)
            work = work[s0:s1]
        elif rms < 0.025:
            print(f"[Xiaozhi Silero VAD] Quiet non-speech rejected (rms={rms:.4f}, peak={peak:.4f})", flush=True)
            return ""
        else:
            print(f"[Xiaozhi Silero VAD] Keeping loud close-mic audio (rms={rms:.4f}, peak={peak:.4f})", flush=True)
    except Exception:
        pass
    try:
        with wave.open("/tmp/last_domee_stt.wav", "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(16000)
            wf.writeframes((np.clip(work, -1.0, 1.0) * 32767.0).astype(np.int16).tobytes())
    except Exception:
        pass
    model = _get_whisper()
    segs, _ = model.transcribe(
        work,
        language="vi",
        beam_size=1,
        vad_filter=False,
        condition_on_previous_text=False,
        no_speech_threshold=0.80,
        log_prob_threshold=-1.0,
        compression_ratio_threshold=2.2,
    )
    kept_parts: list[str] = []
    for s in segs:
        t = s.text.strip()
        if not t:
            continue
        # Only reject very low-confidence noise hallucinations; ESP32-S3 mics naturally have nsp ~0.6-0.8
        if getattr(s, "no_speech_prob", 0.0) > 0.90 or getattr(s, "avg_logprob", 0.0) < -1.15:
            print(f"[Xiaozhi STT] Dropped low-conf seg (lp={getattr(s, 'avg_logprob', 0):.2f}, nsp={getattr(s, 'no_speech_prob', 0):.2f}): {t!r}", flush=True)
            continue
        kept_parts.append(t)
        if len(kept_parts) >= 3:  # Cap runaway repetition loops
            break
    text = " ".join(kept_parts).strip()
    print(f"[Xiaozhi STT raw] rms={rms:.4f} peak={peak:.4f} text={text!r}", flush=True)
    low = text.lower()
    if any(h in low for h in _STT_HALLUCINATIONS):
        print(f"[Xiaozhi STT] Filtered hallucination: {text!r}", flush=True)
        return ""
    return text


def query_ollama_llm(history: list[dict[str, str]], user_text: str) -> str:
    msgs = [{"role": "system", "content": SYSTEM_PROMPT}] + history[-6:] + [{"role": "user", "content": user_text}]
    payload = json.dumps({
        "model": OLLAMA_MODEL,
        "messages": msgs,
        "stream": False,
        "keep_alive": -1,
        "options": {"temperature": 0.4, "num_ctx": 512, "num_predict": 70},
    }, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        f"{OLLAMA_URL}/api/chat",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=25.0) as resp:
            d = json.loads(resp.read().decode("utf-8", errors="ignore"))
            reply = str((d.get("message") or {}).get("content") or "").strip()
            return reply or "Xin lỗi, tôi chưa nghe rõ, bạn nói lại nhé."
    except Exception as exc:
        print(f"[Xiaozhi Local LLM] Ollama error ({OLLAMA_URL}): {exc}", flush=True)
        return "Ollama trên máy chủ Laptop chưa sẵn sàng."


class OtaHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args) -> None:
        return

    def _send_ota(self) -> None:
        host_hdr = (self.headers.get("Host") or "").split(":")[0].strip()
        ip = host_hdr if (host_hdr and host_hdr not in ("localhost", "0.0.0.0")) else get_lan_ip()
        raw = json.dumps(build_ota_response(host_ip=ip), ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _send_json(self, obj: dict[str, Any], code: int = 200) -> None:
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        if self.path.startswith("/api/local_voice/status"):
            self._send_json(get_local_voice_status(), 200)
            return
        if self.path.startswith("/xiaozhi/ota") or self.path == "/health":
            self._send_ota()
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self) -> None:
        n = int(self.headers.get("Content-Length") or "0")
        raw_body = self.rfile.read(min(n, 65536)) if n > 0 else b""
        if self.path.startswith("/api/local_voice/voice"):
            try:
                body = json.loads(raw_body.decode("utf-8", errors="ignore") or "{}")
            except Exception:
                body = {}
            v = set_active_voice(str(body.get("voice") or ""))
            self._send_json({"ok": True, "voice": v}, 200)
            return
        print(f"[Xiaozhi OTA] Device check-in from {self.client_address[0]} ({self.path})", flush=True)
        self._send_ota()


def start_ota_http_thread() -> ThreadingHTTPServer:
    srv = ThreadingHTTPServer(("0.0.0.0", OTA_PORT), OtaHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    print(f"[Xiaozhi OTA] Listening http://0.0.0.0:{OTA_PORT}/xiaozhi/ota/", flush=True)
    return srv


async def handle_ws_client(ws: Any) -> None:
    session_id = uuid.uuid4().hex[:12]
    version = 1
    listening = False
    ignore_audio_until = 0.0
    vad = _StreamingOpusVad()
    history: list[dict[str, str]] = []
    tts_task: asyncio.Task[None] | None = None
    peer = getattr(ws, "remote_address", ("?", 0))
    peer_ip = str(peer[0]) if isinstance(peer, (list, tuple)) and peer else "?"
    with _STATE_LOCK:
        _CONNECTED_CLIENTS[session_id] = {"session_id": session_id, "ip": peer_ip, "connected_at": int(time.time())}
    print(f"[Xiaozhi WS] Connected: {peer} (session={session_id})", flush=True)

    async def send_json(obj: dict[str, Any]) -> None:
        obj.setdefault("session_id", session_id)
        await ws.send(json.dumps(obj, ensure_ascii=False))

    async def cancel_tts() -> None:
        nonlocal tts_task
        if tts_task and not tts_task.done():
            tts_task.cancel()
            try:
                await tts_task
            except BaseException:
                pass
        tts_task = None

    async def process_utterance(pcm: np.ndarray) -> None:
        nonlocal listening
        t0 = time.perf_counter()
        if len(pcm) < 3200:
            vad.reset()
            listening = True
            return
        work, rms, peak = _normalize_pcm16k(pcm)
        if peak < 0.004:
            print(f"[Xiaozhi WS] Too quiet (rms={rms:.4f}, peak={peak:.4f}), resuming listen.", flush=True)
            vad.reset()
            listening = True
            return

        with _STATE_LOCK:
            cur_voice = _ACTIVE_VOICE

        loop = asyncio.get_running_loop()
        q: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()
        stop_ev = threading.Event()

        def _producer() -> None:
            full_reply_parts: list[str] = []
            user_text_ref = ""
            enc = _StreamingOpusEncoder(SERVER_SR, FRAME_MS)

            def _stream_tts_clause(clause_txt: str) -> None:
                # Strip any stray non-Vietnamese scripts (Arabic/CJK/Cyrillic) from local LLM
                clean_clause = re.sub(r"[\u0600-\u06FF\u4E00-\u9FFF\u3040-\u30FF\u0400-\u04FF]+", "", clause_txt).strip()
                if not clean_clause:
                    return
                full_reply_parts.append(clean_clause)
                loop.call_soon_threadsafe(q.put_nowait, ("clause", clean_clause))
                for chunk_f32, sr in tts_engine.iter_vieneu_pcm_stream(clean_clause, cur_voice):
                    if stop_ev.is_set():
                        return
                    for pkt in enc.feed_float32(chunk_f32, sr):
                        loop.call_soon_threadsafe(q.put_nowait, ("audio", pkt))

            try:
                # 1) 100% Local STT (Silero VAD + faster-whisper small)
                text = transcribe_pcm16k(pcm)
                if not text or stop_ev.is_set():
                    return
                user_text_ref = text
                print(f"[Xiaozhi STT] ({time.perf_counter()-t0:.2f}s) User: {text}", flush=True)
                loop.call_soon_threadsafe(q.put_nowait, ("stt", text))

                # 2) Sub-ms Local Tool & Intent Router (Time, Weather, Music, Web, Medical, Phone)
                route = local_tools.route_voice_intent(text)
                mode = route.get("mode", "chat")
                tool_context = ""

                if mode == "direct":
                    direct_reply = str(route.get("reply") or "").strip()
                    if direct_reply:
                        print(f"[Xiaozhi Direct] ({time.perf_counter()-t0:.2f}s) -> {direct_reply!r}", flush=True)
                        _stream_tts_clause(direct_reply)
                        for pkt in enc.flush():
                            if stop_ev.is_set():
                                return
                            loop.call_soon_threadsafe(q.put_nowait, ("audio", pkt))
                        return

                if mode == "tool":
                    # Emit 0ms RAM-cached Hải Đăng filler immediately so user hears instant response!
                    filler_frames = _FILLER_OPUS_CACHE.get(cur_voice)
                    if filler_frames and not stop_ev.is_set():
                        loop.call_soon_threadsafe(q.put_nowait, ("clause", _FILLER_TEXT))
                        for fp in filler_frames:
                            loop.call_soon_threadsafe(q.put_nowait, ("audio", fp))
                    tool_name = str(route.get("tool") or "")
                    direct_reply, tool_context = local_tools.execute_tool(tool_name, str(route.get("query") or text))
                    print(f"[Xiaozhi Tool:{tool_name}] ({time.perf_counter()-t0:.2f}s) direct={bool(direct_reply)} ctx={len(tool_context)}B", flush=True)
                    if direct_reply and not stop_ev.is_set():
                        _stream_tts_clause(direct_reply)
                        for pkt in enc.flush():
                            if stop_ev.is_set():
                                return
                            loop.call_soon_threadsafe(q.put_nowait, ("audio", pkt))
                        return

                # 3) Local Ollama Streaming (`qwen2.5:3b`) -> VieNeu Hải Đăng `infer_stream` -> Opus
                first_clause_logged = False
                for clause in iter_ollama_stream_clauses(list(history), text, tool_context=tool_context):
                    if stop_ev.is_set():
                        return
                    if not first_clause_logged:
                        print(f"[Xiaozhi Ollama] First clause in {time.perf_counter()-t0:.2f}s: {clause!r}", flush=True)
                        first_clause_logged = True
                    _stream_tts_clause(clause)
                for pkt in enc.flush():
                    if stop_ev.is_set():
                        return
                    loop.call_soon_threadsafe(q.put_nowait, ("audio", pkt))
            except Exception as exc:
                print(f"[Xiaozhi Local Pipeline] Error: {exc}", flush=True)
                if not full_reply_parts and not stop_ev.is_set():
                    fallback_msg = "Hệ thống nội bộ đang khởi động, bạn nói lại giúp mình nhé."
                    try:
                        _stream_tts_clause(fallback_msg)
                        for pkt in enc.flush():
                            loop.call_soon_threadsafe(q.put_nowait, ("audio", pkt))
                    except Exception:
                        pass
            finally:
                loop.call_soon_threadsafe(q.put_nowait, ("done", (user_text_ref, " ".join(full_reply_parts).strip())))

        prod_thread = threading.Thread(target=_producer, daemon=True)
        prod_thread.start()

        tts_started = False
        frames_sent = 0
        pending_clauses: list[str] = []
        full_reply = ""
        try:
            while True:
                kind, val = await q.get()
                if kind == "stt":
                    await send_json({"type": "stt", "text": val})
                elif kind == "clause":
                    if tts_started:
                        await send_json({"type": "tts", "state": "sentence_start", "text": val})
                    else:
                        pending_clauses.append(val)
                elif kind == "audio":
                    if not tts_started:
                        tts_started = True
                        ttfa = time.perf_counter() - t0
                        print(f"[Xiaozhi TTFA] {ttfa:.2f}s ({cur_voice} streaming!)", flush=True)
                        await send_json({"type": "tts", "state": "start"})
                        for cl in pending_clauses:
                            await send_json({"type": "tts", "state": "sentence_start", "text": cl})
                        pending_clauses.clear()
                    await ws.send(pack_binary_audio(val, version))
                    frames_sent += 1
                    if frames_sent > 3:
                        await asyncio.sleep(0.055)
                elif kind == "done":
                    user_text_done, full_reply = val if isinstance(val, tuple) else ("", str(val or ""))
                    break
        except asyncio.CancelledError:
            stop_ev.set()
            raise
        finally:
            stop_ev.set()
            if tts_started:
                await send_json({"type": "tts", "state": "stop"})
                ignore_audio_until = time.monotonic() + 0.55  # 550ms post-TTS speaker echo guard
                print(f"[Xiaozhi Stream Done] {time.perf_counter()-t0:.2f}s total | {frames_sent} Opus frames | Bot: {full_reply}", flush=True)
                if full_reply:
                    history.append({"role": "user", "content": user_text_done or "(người dùng nói)"})
                    history.append({"role": "assistant", "content": full_reply})
                    if len(history) > 12:
                        del history[:-12]
            else:
                print(f"[Xiaozhi WS] Silent/empty turn ({time.perf_counter()-t0:.2f}s), resuming listen.", flush=True)
                vad.reset()
                listening = True

    try:
        async for raw in ws:
            if isinstance(raw, bytes):
                if not listening or time.monotonic() < ignore_audio_until:
                    continue
                payload = unpack_binary_audio(raw, version)
                triggered, pcm_snap = vad.feed(payload)
                if triggered and pcm_snap is not None:
                    print(f"[Xiaozhi VAD] Speech end detected ({len(pcm_snap)/16000:.2f}s audio)", flush=True)
                    listening = False
                    await cancel_tts()
                    tts_task = asyncio.create_task(process_utterance(pcm_snap))
            else:
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                mtype = msg.get("type")
                if mtype == "hello":
                    version = int(msg.get("version") or 1)
                    print(f"[Xiaozhi WS] Hello v{version} (session={session_id})", flush=True)
                    await send_json({
                        "type": "hello",
                        "transport": "websocket",
                        "audio_params": {
                            "format": "opus",
                            "sample_rate": SERVER_SR,
                            "channels": 1,
                            "frame_duration": FRAME_MS,
                        },
                    })
                elif mtype == "listen":
                    state = msg.get("state")
                    mode = msg.get("mode", "")
                    print(f"[Xiaozhi WS] Listen state={state} mode={mode}", flush=True)
                    if state == "start":
                        await cancel_tts()
                        listening = True
                        vad.reset()
                    elif state == "stop" and listening:
                        listening = False
                        pcm_snap = vad.flush()
                        await cancel_tts()
                        if pcm_snap.size > 0:
                            tts_task = asyncio.create_task(process_utterance(pcm_snap))
                    elif state == "detect":
                        # Wake word detected; robot immediately enters listening right after
                        vad.reset()
                elif mtype == "abort":
                    print(f"[Xiaozhi WS] Abort ({msg.get('reason', '')})", flush=True)
                    await cancel_tts()
                    listening = False
                    vad.reset()
    except Exception as exc:
        print(f"[Xiaozhi WS] Closed ({peer}): {exc}", flush=True)
    finally:
        with _STATE_LOCK:
            _CONNECTED_CLIENTS.pop(session_id, None)
        await cancel_tts()


class _AiohttpWsAdapter:
    """Thin adapter exposing websockets-like async iterator & send() over aiohttp WebSocketResponse."""

    def __init__(self, ws_resp: Any, remote: tuple[str, int]) -> None:
        self._ws = ws_resp
        self.remote_address = remote

    async def send(self, data: str | bytes) -> None:
        if isinstance(data, bytes):
            await self._ws.send_bytes(data)
        else:
            await self._ws.send_str(data)

    def __aiter__(self):
        return self._iter_msgs()

    async def _iter_msgs(self):
        from aiohttp import WSMsgType
        async for msg in self._ws:
            if msg.type == WSMsgType.TEXT:
                yield msg.data
            elif msg.type == WSMsgType.BINARY:
                yield msg.data
            elif msg.type in (WSMsgType.CLOSE, WSMsgType.ERROR):
                break


async def run_server() -> None:
    from aiohttp import web

    start_ota_http_thread()
    threading.Thread(target=prewarm_filler_opus, daemon=True).start()
    threading.Thread(target=_get_whisper, daemon=True).start()
    threading.Thread(target=prewarm_ollama, daemon=True).start()

    async def handle_ota(request: web.Request) -> web.Response:
        if request.method == "POST":
            try:
                await request.read()
            except Exception:
                pass
        host = str(request.headers.get("Host") or "").strip()
        proto = str(request.headers.get("X-Forwarded-Proto") or "").lower().strip()
        if not proto and host and not host.startswith(("127.", "192.168.", "10.", "localhost")):
            proto = "https"
        pub = f"{proto}://{host}" if (proto == "https" and host) else (f"http://{host}" if host else "")
        print(f"[Xiaozhi Unified OTA] {request.method} {request.path} from {request.remote} (host={host}, proto={proto or 'http'})", flush=True)
        return web.json_response(build_ota_response(public_base_url=pub))

    async def handle_status(_request: web.Request) -> web.Response:
        return web.json_response(get_local_voice_status())

    async def handle_set_voice(request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except Exception:
            body = {}
        v = set_active_voice(str((body or {}).get("voice") or ""))
        return web.json_response({"ok": True, "voice": v})

    async def handle_ws(request: web.Request) -> web.WebSocketResponse:
        ws_resp = web.WebSocketResponse(max_msg_size=2**20)
        await ws_resp.prepare(request)
        peer_ip = str(request.headers.get("CF-Connecting-IP") or request.headers.get("X-Forwarded-For") or request.remote or "?")
        adapter = _AiohttpWsAdapter(ws_resp, (peer_ip, 0))
        await handle_ws_client(adapter)
        return ws_resp

    app = web.Application()
    app.router.add_route("*", "/xiaozhi/ota/", handle_ota)
    app.router.add_route("*", "/xiaozhi/ota", handle_ota)
    app.router.add_get("/health", handle_ota)
    app.router.add_get("/api/local_voice/status", handle_status)
    app.router.add_post("/api/local_voice/voice", handle_set_voice)
    app.router.add_get("/xiaozhi/v1/", handle_ws)
    app.router.add_get("/xiaozhi/v1", handle_ws)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", WS_PORT)
    await site.start()

    ip = get_lan_ip()
    print(
        f"[Xiaozhi Voice Server] READY (100% LOCAL — aiohttp Unified Port :{WS_PORT})!\n"
        f"  Unified OTA : http://{ip}:{WS_PORT}/xiaozhi/ota/\n"
        f"  WS URL      : ws://{ip}:{WS_PORT}/xiaozhi/v1/\n"
        f"  STT         : faster-whisper '{WHISPER_MODEL}' (int8 CPU, 100% offline)\n"
        f"  LLM         : Local Ollama {OLLAMA_URL} ({OLLAMA_MODEL}, streaming)\n"
        f"  TTS         : VieNeu-TTS ({TTS_VOICE}) 48kHz -> Opus {SERVER_SR}Hz",
        flush=True,
    )
    await asyncio.Future()


if __name__ == "__main__":
    asyncio.run(run_server())
