"""Modular Offline Vietnamese Neural Voice Engine (Piper ONNX TTS + Sherpa-ONNX / Whisper.cpp STT).

Cleanly separated architecture:
1. Offline Neural TTS (`synthesize_vietnamese_wav` / `speak_vietnamese`):
   - Engine A: Native `piper` CLI binary (Linux / macOS / Windows PC Brain)
   - Engine B: Pure `onnxruntime` + `espeak` / `espeak-ng` phonemizer (Android Termux ARM64 — zero glibc issues!)
     running official `rhasspy/piper-voices` `vi_VN-vais1000-medium.onnx` (~63 MB)
   - Engine C: Fallback `termux-tts-speak -l vi` (Android built-in offline TTS)
2. Offline Vietnamese STT (`transcribe_wav`):
   - Engine A: `sherpa-onnx-offline` (Zipformer Vietnamese INT8)
   - Engine B: `whisper-cli` / `whisper.cpp` (PhoWhisper / Whisper-small Q5_1)
3. Unified Status & Diagnostics (`get_offline_voice_status`)
"""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import tempfile
import wave
from typing import Any

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
VOICE_MODELS_DIR = os.path.join(os.path.expanduser("~"), "xiaozhi-models", "voice")
DEFAULT_PIPER_MODEL = os.path.join(VOICE_MODELS_DIR, "vi_VN-vais1000-medium.onnx")
DEFAULT_PIPER_CONFIG = DEFAULT_PIPER_MODEL + ".json"

_ORT_SESSION_CACHE: dict[str, tuple[Any, dict[str, Any]]] = {}


def _find_piper_model(model_path: str = "") -> tuple[str, str]:
    candidates = [
        model_path,
        os.environ.get("PIPER_MODEL_PATH", "").strip(),
        DEFAULT_PIPER_MODEL,
        os.path.join(BASE_DIR, "vi_VN-vais1000-medium.onnx"),
    ]
    for p in candidates:
        if p and os.path.isfile(p) and os.path.isfile(p + ".json"):
            return p, p + ".json"
    return "", ""


def _has_onnxruntime() -> bool:
    try:
        import onnxruntime  # noqa: F401
        return True
    except Exception:
        return False


def _phonemizer_bin() -> str:
    for b in ("espeak-ng", "espeak"):
        if shutil.which(b):
            return b
    return ""


def _phonemize_vi(text: str, espeak_voice: str = "vi") -> list[str]:
    """Convert Vietnamese text into IPA phoneme list using espeak-ng / espeak."""
    exe = _phonemizer_bin()
    if not exe:
        return list(text)
    res = subprocess.run(
        [exe, "-q", "--ipa=3", "-v", espeak_voice, text],
        capture_output=True,
        text=True,
        timeout=6,
    )
    ipa = (res.stdout or "").replace("\r", " ").replace("\n", " ").strip()
    # Piper expects individual unicode codepoints (NFD-normalized or direct lookup in phoneme_id_map)
    return [ch for ch in ipa if ch != "\ufeff"]


def _phonemes_to_ids(phonemes: list[str], id_map: dict[str, list[int]]) -> list[int]:
    ids: list[int] = []
    bos = id_map.get("^", [1])
    eos = id_map.get("$", [2])
    pad = id_map.get("_", [0])
    ids.extend(bos)
    for ph in phonemes:
        mapped = id_map.get(ph)
        if mapped:
            ids.extend(mapped)
            ids.extend(pad)
    ids.extend(eos)
    return ids


def _synthesize_via_onnxruntime(text: str, model_path: str, config_path: str) -> tuple[bool, bytes | str]:
    """Run Piper VITS ONNX model natively via onnxruntime (works on Android Termux Python 3.14!)."""
    try:
        import numpy as np
        import onnxruntime as ort
    except Exception as exc:
        return False, f"Thiếu onnxruntime/numpy: {exc}"

    try:
        if model_path not in _ORT_SESSION_CACHE:
            with open(config_path, encoding="utf-8") as f:
                cfg = json.load(f)
            opts = ort.SessionOptions()
            opts.intra_op_num_threads = 2
            opts.inter_op_num_threads = 1
            opts.enable_mem_pattern = False
            sess = ort.InferenceSession(model_path, sess_options=opts, providers=["CPUExecutionProvider"])
            _ORT_SESSION_CACHE[model_path] = (sess, cfg)
        sess, cfg = _ORT_SESSION_CACHE[model_path]

        voice = ((cfg.get("espeak") or {}).get("voice")) or "vi"
        id_map = cfg.get("phoneme_id_map") or {}
        phonemes = _phonemize_vi(text, espeak_voice=voice)
        phoneme_ids = _phonemes_to_ids(phonemes, id_map)
        if len(phoneme_ids) <= 2:
            return False, "Không chuyển đổi được âm vị tiếng Việt cho Piper."

        inf = cfg.get("inference") or {}
        noise_scale = float(inf.get("noise_scale", 0.667))
        length_scale = float(inf.get("length_scale", 1.0))
        noise_w = float(inf.get("noise_w", 0.8))
        sample_rate = int(((cfg.get("audio") or {}).get("sample_rate")) or 22050)

        inputs = {
            "input": np.array([phoneme_ids], dtype=np.int64),
            "input_lengths": np.array([len(phoneme_ids)], dtype=np.int64),
            "scales": np.array([noise_scale, length_scale, noise_w], dtype=np.float32),
        }
        out = sess.run(None, inputs)[0]
        audio = np.squeeze(out)
        audio_i16 = np.clip(audio * 32767.0, -32768.0, 32767.0).astype(np.int16)

        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sample_rate)
            wf.writeframes(audio_i16.tobytes())
        return True, buf.getvalue()
    except Exception as exc:
        return False, f"Lỗi chạy Piper ONNX: {exc}"


def _synthesize_via_piper_cli(text: str, model_path: str) -> tuple[bool, bytes | str]:
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
        wav_path = tf.name
    try:
        res = subprocess.run(
            ["piper", "--model", model_path, "--output_file", wav_path],
            input=text.encode("utf-8"),
            capture_output=True,
            timeout=15,
        )
        if res.returncode == 0 and os.path.isfile(wav_path) and os.path.getsize(wav_path) > 44:
            with open(wav_path, "rb") as f:
                return True, f.read()
        return False, (res.stderr or b"").decode("utf-8", errors="ignore")[:200]
    except Exception as exc:
        return False, str(exc)
    finally:
        try:
            os.remove(wav_path)
        except OSError:
            pass


_VIENEU_LOCAL_INST: Any = None


def _local_broadcast_targets() -> list[str]:
    targets = ["255.255.255.255"]
    for cmd in (["ifconfig"], ["ip", "-4", "addr"], ["/system/bin/ip", "-4", "addr"]):
        try:
            out = subprocess.check_output(cmd, text=True, stderr=subprocess.DEVNULL, timeout=1.5)
        except Exception:
            continue
        tokens = out.split()
        for i, tok in enumerate(tokens):
            if tok == "broadcast" and i + 1 < len(tokens) and tokens[i + 1].count(".") == 3:
                if tokens[i + 1] not in targets:
                    targets.append(tokens[i + 1])
            elif "/" in tok and tok.count(".") == 3:
                ip = tok.split("/")[0]
                if not ip.startswith("127."):
                    bcast = ".".join(ip.split(".")[:3]) + ".255"
                    if bcast not in targets:
                        targets.append(bcast)
        if len(targets) > 1:
            break
    return targets


def _discover_pc_brain_udp(timeout: float = 0.5) -> str:
    """Broadcast UDP :8891 probe to zero-config discover any Xiaozhi PC Brain on LAN/Hotspot."""
    import socket
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.settimeout(timeout)
        for bcast in _local_broadcast_targets():
            try:
                sock.sendto(b"XIAOZHI_PC_BRAIN_DISCOVER", (bcast, 8891))
            except Exception:
                continue
        data, addr = sock.recvfrom(256)
        txt = data.decode("utf-8", errors="ignore").strip()
        if txt.startswith("XIAOZHI_PC_BRAIN:"):
            parts = txt.split(":")
            port = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else 8890
            return f"http://{addr[0]}:{port}"
    except Exception:
        pass
    finally:
        sock.close()
    return ""


_PC_BRAIN_CACHE: tuple[float, list[str]] = (0.0, [])
_VIENEU_WAV_CACHE: dict[tuple[str, str], tuple[bytes, str]] = {}


def _discover_pc_brain_tts_urls() -> list[str]:
    global _PC_BRAIN_CACHE
    import time
    now = time.monotonic()
    if _PC_BRAIN_CACHE[1] and (now - _PC_BRAIN_CACHE[0]) < 60.0:
        return list(_PC_BRAIN_CACHE[1])
    urls: list[str] = []
    env_u = os.environ.get("PC_BRAIN_URL", "").strip().rstrip("/")
    if env_u:
        urls.append(env_u)
    udp_u = _discover_pc_brain_udp(timeout=0.45)
    if udp_u and udp_u not in urls:
        urls.append(udp_u)
    try:
        import oled_proxy
        for p in oled_proxy.list_pcs():
            if p.get("online") and p.get("ip"):
                u = f"http://{p['ip']}:8890"
                if u not in urls:
                    urls.append(u)
        if not urls:
            found = oled_proxy.discover_pc_agent(timeout=0.35)
            if found:
                u = f"http://{found[0]}:8890"
                if u not in urls:
                    urls.append(u)
    except Exception:
        pass
    if urls:
        _PC_BRAIN_CACHE = (now, list(urls))
    return urls


def synthesize_vieneu_wav(text: str, voice: str = "Hải Đăng", *, pc_urls: list[str] | None = None) -> tuple[bool, bytes | str, str]:
    """Hybrid VieNeu-TTS (Cách B: PC Brain :8890 -> Cách A: Local vieneu on Mi 10S -> Piper fallback)."""
    global _VIENEU_LOCAL_INST, _PC_BRAIN_CACHE
    import urllib.request

    clean = str(text or "").strip()[:500]
    if not clean:
        return False, "Thiếu nội dung cần đọc.", "none"
    try:
        import vn_tts_norm
        clean = vn_tts_norm.normalize_for_tts(clean)[:500]
    except Exception:
        pass

    cache_key = (str(voice or "Hải Đăng").strip(), clean)
    if pc_urls is None and cache_key in _VIENEU_WAV_CACHE:
        wav_cached, eng_cached = _VIENEU_WAV_CACHE[cache_key]
        return True, wav_cached, eng_cached

    # 1) Cách B — Offload to PC Brain (:8890) if online (48kHz studio quality, keeps Mi 10S cool!)
    for base in (pc_urls if pc_urls is not None else _discover_pc_brain_tts_urls()):
        try:
            req = urllib.request.Request(
                base.rstrip("/") + "/api/pc_brain/tts",
                data=json.dumps({"text": clean, "voice": voice}, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=20.0) as r:
                wav_data = r.read()
                if r.status == 200 and len(wav_data) > 44:
                    if len(_VIENEU_WAV_CACHE) >= 6:
                        _VIENEU_WAV_CACHE.pop(next(iter(_VIENEU_WAV_CACHE)))
                    _VIENEU_WAV_CACHE[cache_key] = (wav_data, "vieneu_pc")
                    return True, wav_data, "vieneu_pc"
        except Exception:
            _PC_BRAIN_CACHE = (0.0, [])
            continue

    # 2) Cách A — Local `vieneu` directly on Mi 10S (100% portable offline!)
    try:
        import numpy as np
        import vieneu

        if _VIENEU_LOCAL_INST is None:
            _VIENEU_LOCAL_INST = vieneu.Vieneu()
        v_obj = _VIENEU_LOCAL_INST.get_preset_voice(voice) if hasattr(_VIENEU_LOCAL_INST, "get_preset_voice") else voice
        audio = _VIENEU_LOCAL_INST.infer(text=clean, voice=v_obj)
        arr = np.asarray(audio, dtype=np.float32).squeeze()
        pcm = np.clip(arr * 32767.0, -32768.0, 32767.0).astype(np.int16)
        sr = int(getattr(_VIENEU_LOCAL_INST, "sample_rate", 48000) or 48000)
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(pcm.tobytes())
        return True, buf.getvalue(), "vieneu_local"
    except Exception:
        pass

    # 3) Seamless fallback to Piper Neural VN on Mi 10S
    return synthesize_vietnamese_wav(clean)


def synthesize_vietnamese_wav(text: str, *, model_path: str = "") -> tuple[bool, bytes | str, str]:
    """Synthesize Vietnamese text offline to WAV bytes. Returns (ok, wav_or_err, engine_name)."""
    clean = str(text or "").strip()[:500]
    if not clean:
        return False, "Thiếu nội dung cần đọc.", "none"
    try:
        import vn_tts_norm
        clean = vn_tts_norm.normalize_for_tts(clean)[:500]
    except Exception:
        pass

    m_path, c_path = _find_piper_model(model_path)
    if m_path:
        if shutil.which("piper"):
            ok, data = _synthesize_via_piper_cli(clean, m_path)
            if ok:
                return True, data, "piper_cli"
        if _has_onnxruntime() and _phonemizer_bin():
            ok, data = _synthesize_via_onnxruntime(clean, m_path, c_path)
            if ok:
                return True, data, "piper_onnx"

    exe = _phonemizer_bin()
    if exe:
        try:
            p = subprocess.run([exe, "-v", "vi", "--stdout", clean], capture_output=True, timeout=8)
            if p.returncode == 0 and len(p.stdout) > 44:
                return True, p.stdout, exe
        except Exception:
            pass

    return False, "Chưa cài Piper model (vi_VN-vais1000-medium.onnx) hoặc espeak.", "none"


def speak_vietnamese_offline(text: str, *, model_path: str = "") -> tuple[bool, str]:
    """Speak Vietnamese offline on Mi 10S speaker (Piper Neural WAV via mpv -> fallback termux-tts-speak)."""
    ok, wav_or_err, eng = synthesize_vietnamese_wav(text, model_path=model_path)
    if ok and isinstance(wav_or_err, (bytes, bytearray)) and eng.startswith("piper"):
        player = shutil.which("mpv") or shutil.which("play-audio") or shutil.which("aplay")
        if player:
            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
                tf.write(wav_or_err)
                wav_path = tf.name
            try:
                cmd = [player, "--no-video", "--really-quiet", wav_path] if "mpv" in player else [player, wav_path]
                subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return True, eng
            except Exception:
                pass
    if shutil.which("termux-tts-speak"):
        try:
            subprocess.Popen(["termux-tts-speak", "-l", "vi", str(text)[:400]], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True, "termux_tts"
        except Exception:
            pass
    return False, str(wav_or_err)


# ---------------------------------------------------------------------------
# Offline Vietnamese STT (`sherpa-onnx` or `whisper-cli`)
# ---------------------------------------------------------------------------


def detect_offline_stt() -> dict[str, Any]:
    if shutil.which("sherpa-onnx-offline"):
        return {"ready": True, "engine": "sherpa-onnx"}
    if shutil.which("whisper-cli") or shutil.which("whisper"):
        return {"ready": True, "engine": "whisper.cpp"}
    return {"ready": False, "engine": "none"}


def transcribe_wav(wav_path: str, *, stt_model_dir: str = "") -> tuple[bool, str, str]:
    """Transcribe a 16kHz mono WAV file offline using sherpa-onnx or whisper.cpp."""
    if not os.path.isfile(wav_path):
        return False, "Không tìm thấy tệp âm thanh WAV.", "none"
    stt = detect_offline_stt()
    mdir = stt_model_dir or os.path.join(VOICE_MODELS_DIR, "stt")
    if stt["engine"] == "sherpa-onnx":
        enc = os.path.join(mdir, "encoder.int8.onnx")
        dec = os.path.join(mdir, "decoder.int8.onnx")
        joi = os.path.join(mdir, "joiner.int8.onnx")
        tok = os.path.join(mdir, "tokens.txt")
        if all(os.path.isfile(p) for p in (enc, dec, joi, tok)):
            res = subprocess.run(
                [
                    "sherpa-onnx-offline",
                    f"--tokens={tok}", f"--encoder={enc}", f"--decoder={dec}", f"--joiner={joi}",
                    wav_path,
                ],
                capture_output=True,
                text=True,
                timeout=15,
            )
            txt = (res.stdout or "").strip().splitlines()[-1] if (res.stdout or "").strip() else ""
            return bool(txt), txt or "Không nhận diện được giọng nói.", "sherpa-onnx"
    if stt["engine"] == "whisper.cpp":
        w_bin = shutil.which("whisper-cli") or shutil.which("whisper") or "whisper-cli"
        w_model = os.path.join(mdir, "ggml-small-q5_1.bin")
        if os.path.isfile(w_model):
            res = subprocess.run(
                [w_bin, "-m", w_model, "-l", "vi", "-nt", "-f", wav_path],
                capture_output=True,
                text=True,
                timeout=20,
            )
            txt = (res.stdout or "").strip()
            return bool(txt), txt or "Không nhận diện được giọng nói.", "whisper.cpp"
    return False, "Chưa cài model STT offline (sherpa-onnx Zipformer / whisper.cpp).", "none"


def release_voice_memory() -> int:
    """Release cached ONNX Runtime sessions and WAV buffers to free RAM on Mi 10S."""
    global _VIENEU_LOCAL_INST
    freed = len(_ORT_SESSION_CACHE) + len(_VIENEU_WAV_CACHE)
    _ORT_SESSION_CACHE.clear()
    _VIENEU_WAV_CACHE.clear()
    if _VIENEU_LOCAL_INST is not None:
        _VIENEU_LOCAL_INST = None
        freed += 1
    return freed


def get_offline_voice_status() -> dict[str, Any]:
    m_path, _ = _find_piper_model()
    piper_ready = bool(m_path and (shutil.which("piper") or (_has_onnxruntime() and _phonemizer_bin())))
    stt = detect_offline_stt()
    return {
        "ok": True,
        "piper_neural_ready": piper_ready,
        "piper_model": os.path.basename(m_path) if m_path else "",
        "onnxruntime_ready": _has_onnxruntime(),
        "phonemizer": _phonemizer_bin() or "none",
        "android_tts_ready": bool(shutil.which("termux-tts-speak")),
        "offline_stt_ready": bool(stt["ready"]),
        "offline_stt_engine": stt["engine"],
    }
