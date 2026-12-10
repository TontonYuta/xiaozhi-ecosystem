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
import io
import json
import os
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
LLM_API_KEY = os.environ.get("XIAOZHI_LLM_API_KEY", os.environ.get("GEMINI_API_KEY", "")).strip()
LLM_API_URL = os.environ.get(
    "XIAOZHI_LLM_URL",
    "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
).strip()
LLM_API_MODEL = os.environ.get("XIAOZHI_LLM_MODEL", "gemini-3.5-flash-lite").strip()
OLLAMA_URL = os.environ.get("XIAOZHI_OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
OLLAMA_MODEL = os.environ.get("XIAOZHI_OLLAMA_MODEL", "qwen2.5:1.5b")
TTS_VOICE = os.environ.get("XIAOZHI_TTS_VOICE", "Hải Đăng")
WHISPER_MODEL = os.environ.get("XIAOZHI_WHISPER_MODEL", "base")

SERVER_SR = 24000
FRAME_MS = 60
SAMPLES_PER_FRAME = SERVER_SR * FRAME_MS // 1000  # 1440 samples @ 24kHz

SYSTEM_PROMPT = (
    "Bạn là robot trợ lý thông minh Xiaozhi với giọng Hải Đăng. "
    "CHỈ trả lời 100% bằng tiếng Việt có dấu tự nhiên, TUYỆT ĐỐI KHÔNG dùng chữ Hán hay tiếng Trung. "
    "Trả lời CỰC KỲ NGẮN GỌN tối đa 1 đến 2 câu (dưới 35 từ), không dùng markdown, không dùng ký hiệu '/'."
)

_WHISPER_LOCK = threading.Lock()
_WHISPER_INST: Any = None
_STATE_LOCK = threading.Lock()
_ACTIVE_VOICE: str = TTS_VOICE
_CONNECTED_CLIENTS: dict[str, dict[str, Any]] = {}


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
        silence_thresh = max(0.012, self.noise_floor * 1.7)

        self.pcm_chunks.append(pcm)
        if not self.speech_started:
            # Keep 6-frame (~360ms) pre-roll and adapt background noise floor
            if len(self.pcm_chunks) > 6:
                del self.pcm_chunks[:-6]
            if rms < speech_thresh:
                self.noise_floor = max(0.003, min(0.035, 0.92 * self.noise_floor + 0.08 * rms))

        if rms >= speech_thresh:
            self.speech_started = True
            self.speech_frames += 1
            self.silence_frames = 0
        elif self.speech_started and rms < silence_thresh:
            self.silence_frames += 1

        if self.speech_started and (
            (self.speech_frames >= 3 and self.silence_frames >= 13)
            or len(self.pcm_chunks) >= 200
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
    "cảm ơn các bạn đã xem video",
    "hẹn gặp lại các bạn trong những video",
)


def transcribe_pcm16k(pcm: np.ndarray) -> str:
    if len(pcm) < 3200:  # < 0.2s
        return ""
    rms = float(np.sqrt(np.mean(pcm * pcm)))
    peak = float(np.max(np.abs(pcm)))
    if peak < 0.004:
        print(f"[Xiaozhi STT] Too quiet (rms={rms:.4f}, peak={peak:.4f}), skipping.", flush=True)
        return ""
    # Auto-gain normalize quiet ESP32-S3 mic audio so Whisper hears it clearly
    work = pcm
    if peak < 0.65:
        gain = min(18.0, 0.75 / max(peak, 1e-6))
        work = np.clip(pcm * gain, -1.0, 1.0).astype(np.float32)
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
        no_speech_threshold=0.7,
    )
    text = " ".join(s.text.strip() for s in segs if s.text.strip()).strip()
    print(f"[Xiaozhi STT raw] rms={rms:.4f} peak={peak:.4f} text={text!r}", flush=True)
    low = text.lower()
    if any(h in low for h in _STT_HALLUCINATIONS):
        print(f"[Xiaozhi STT] Filtered hallucination: {text!r}", flush=True)
        return ""
    return text


def query_ollama_llm(history: list[dict[str, str]], user_text: str) -> str:
    msgs = [{"role": "system", "content": SYSTEM_PROMPT}] + history[-6:] + [{"role": "user", "content": user_text}]
    # 1) Prefer fast Cloud OpenAI-compatible API (e.g. Gemini 2.5 Flash) when API key is configured
    if LLM_API_KEY:
        try:
            payload = json.dumps({
                "model": LLM_API_MODEL,
                "messages": msgs,
                "temperature": 0.4,
                "max_tokens": 120,
            }, ensure_ascii=False).encode("utf-8")
            req = urllib.request.Request(
                LLM_API_URL,
                data=payload,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {LLM_API_KEY}",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=15.0) as resp:
                d = json.loads(resp.read().decode("utf-8", errors="ignore"))
                choices = d.get("choices") or []
                if choices:
                    reply = str((choices[0].get("message") or {}).get("content") or "").strip()
                    if reply:
                        return reply
        except Exception as exc:
            print(f"[Xiaozhi LLM] Cloud API fallback to Ollama: {exc}", flush=True)

    # 2) Local Ollama fallback
    payload = json.dumps({
        "model": OLLAMA_MODEL,
        "messages": msgs,
        "stream": False,
        "options": {"temperature": 0.4, "num_ctx": 1024, "num_thread": 4, "num_predict": 80},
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
        return "Chưa cấu hình API Key hoặc Ollama trên máy chủ Laptop."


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
        text = await asyncio.to_thread(transcribe_pcm16k, pcm)
        if not text:
            print(f"[Xiaozhi WS] Empty STT ({len(pcm)} samples), resuming listen.", flush=True)
            vad.reset()
            listening = True
            return
        print(f"[Xiaozhi STT] ({time.perf_counter()-t0:.2f}s) User: {text}", flush=True)
        await send_json({"type": "stt", "text": text})

        t1 = time.perf_counter()
        reply = await asyncio.to_thread(query_ollama_llm, history, text)
        history.append({"role": "user", "content": text})
        history.append({"role": "assistant", "content": reply})
        if len(history) > 12:
            del history[:-12]
        print(f"[Xiaozhi LLM] ({time.perf_counter()-t1:.2f}s) Bot: {reply}", flush=True)

        t2 = time.perf_counter()
        with _STATE_LOCK:
            cur_voice = _ACTIVE_VOICE
        ok, wav_or_err = await asyncio.to_thread(tts_engine.synthesize_vieneu_wav, reply, cur_voice)
        if not ok or not isinstance(wav_or_err, (bytes, bytearray)):
            print(f"[Xiaozhi TTS] Error: {wav_or_err}", flush=True)
            return
        opus_frames = await asyncio.to_thread(encode_wav_to_opus_frames, bytes(wav_or_err), SERVER_SR, FRAME_MS)
        print(f"[Xiaozhi TTS] ({time.perf_counter()-t2:.2f}s) {cur_voice}: {len(opus_frames)} Opus frames", flush=True)

        await send_json({"type": "tts", "state": "start"})
        await send_json({"type": "tts", "state": "sentence_start", "text": reply})
        try:
            for idx, frame in enumerate(opus_frames):
                await ws.send(pack_binary_audio(frame, version))
                if idx >= 3:  # 180ms initial burst buffer, then pace at 55ms/frame
                    await asyncio.sleep(0.055)
        finally:
            await send_json({"type": "tts", "state": "stop"})

    try:
        async for raw in ws:
            if isinstance(raw, bytes):
                if not listening:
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
    threading.Thread(target=tts_engine.prewarm_vieneu, daemon=True).start()
    threading.Thread(target=_get_whisper, daemon=True).start()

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
    llm_info = f"Cloud ({LLM_API_MODEL})" if LLM_API_KEY else f"Ollama {OLLAMA_URL} ({OLLAMA_MODEL})"
    print(
        f"[Xiaozhi Voice Server] READY (aiohttp Unified Port :{WS_PORT} HTTP POST/GET OTA + WSS)!\n"
        f"  Unified OTA : http://{ip}:{WS_PORT}/xiaozhi/ota/\n"
        f"  WS URL      : ws://{ip}:{WS_PORT}/xiaozhi/v1/\n"
        f"  LLM         : {llm_info}\n"
        f"  TTS         : VieNeu-TTS ({TTS_VOICE}) 48kHz -> Opus {SERVER_SR}Hz",
        flush=True,
    )
    await asyncio.Future()


if __name__ == "__main__":
    asyncio.run(run_server())
