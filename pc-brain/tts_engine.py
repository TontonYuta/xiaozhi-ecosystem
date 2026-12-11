"""Offline Neural TTS Engine for PC Host (`VieNeu-TTS v3turbo`, `piper`, `espeak-ng`).

Supports `pnnbao97/VieNeu-TTS` (25 built-in Vietnamese voices including 'Hải Đăng', 48kHz torch-free ONNX/GGUF).
"""

from __future__ import annotations

from collections import OrderedDict
import io
import os
import shutil
import subprocess
import tempfile
import threading
import wave
from typing import Any

_VIENEU_LOCK = threading.Lock()
_VIENEU_INSTANCE: Any = None
_WAV_CACHE_LOCK = threading.Lock()
_WAV_CACHE: OrderedDict[tuple[str, str], bytes] = OrderedDict()
_WAV_CACHE_MAX = 64
_DEFAULT_PREVIEW_TEXT = "Xin chào, tôi là trợ lý Xiaozhi."


def _has_vieneu() -> bool:
    try:
        import vieneu  # noqa: F401
        return True
    except Exception:
        return False


def _get_vieneu() -> Any:
    global _VIENEU_INSTANCE
    with _VIENEU_LOCK:
        if _VIENEU_INSTANCE is None:
            import vieneu
            _VIENEU_INSTANCE = vieneu.Vieneu()
        return _VIENEU_INSTANCE


def detect_tts_engine() -> str:
    if _has_vieneu():
        return "vieneu"
    if shutil.which("piper"):
        return "piper"
    if shutil.which("espeak-ng"):
        return "espeak-ng"
    if shutil.which("say"):
        return "say"
    return "none"


def list_vieneu_voices() -> list[str]:
    if not _has_vieneu():
        return []
    try:
        tts = _get_vieneu()
        raw = tts.list_preset_voices() if hasattr(tts, "list_preset_voices") else []
        return [str(v[1] if isinstance(v, (list, tuple)) and len(v) > 1 else v) for v in raw]
    except Exception:
        return ["Hải Đăng", "Trúc Ly", "Mai Anh", "Thùy Dung", "Ngọc Huyền"]


def synthesize_vieneu_wav(text: str, voice: str = "Hải Đăng") -> tuple[bool, bytes | str]:
    """Synthesize Vietnamese speech using VieNeu-TTS v3turbo (e.g. 'Hải Đăng') with RAM LRU cache."""
    if not _has_vieneu():
        return False, "PC Brain chưa cài gói `vieneu` (chạy `pip install vieneu`)."
    clean = str(text or "").strip()[:600]
    if not clean:
        return False, "Thiếu nội dung văn bản."
    try:
        import vn_tts_norm
        clean = vn_tts_norm.normalize_for_tts(clean)[:600]
    except Exception:
        pass
    v_key = str(voice or "Hải Đăng").strip() or "Hải Đăng"
    cache_key = (v_key, clean)
    with _WAV_CACHE_LOCK:
        hit = _WAV_CACHE.get(cache_key)
        if hit is not None:
            _WAV_CACHE.move_to_end(cache_key)
            return True, hit
    try:
        import numpy as np

        tts = _get_vieneu()
        v_obj = tts.get_preset_voice(v_key) if hasattr(tts, "get_preset_voice") else v_key
        with _VIENEU_LOCK:
            audio = tts.infer(text=clean, voice=v_obj)
        arr = np.asarray(audio, dtype=np.float32).squeeze()
        pcm = np.clip(arr * 32767.0, -32768.0, 32767.0).astype(np.int16)
        sr = int(getattr(tts, "sample_rate", 48000) or 48000)

        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(pcm.tobytes())
        wav_bytes = buf.getvalue()
        with _WAV_CACHE_LOCK:
            _WAV_CACHE[cache_key] = wav_bytes
            _WAV_CACHE.move_to_end(cache_key)
            while len(_WAV_CACHE) > _WAV_CACHE_MAX:
                _WAV_CACHE.popitem(last=False)
        return True, wav_bytes
    except Exception as exc:
        return False, f"Lỗi tổng hợp giọng VieNeu ({v_key}): {exc}"


def iter_vieneu_pcm_stream(text: str, voice: str = "Hải Đăng"):
    """Yield (float32_mono_chunk, sample_rate) progressively via VieNeu infer_stream (~0.5s TTFA)."""
    if not _has_vieneu():
        return
    clean = str(text or "").strip()[:600]
    if not clean:
        return
    try:
        import vn_tts_norm
        clean = vn_tts_norm.normalize_for_tts(clean)[:600]
    except Exception:
        pass
    import numpy as np

    v_key = str(voice or "Hải Đăng").strip() or "Hải Đăng"
    tts = _get_vieneu()
    sr = int(getattr(tts, "sample_rate", 48000) or 48000)
    v_obj = tts.get_preset_voice(v_key) if hasattr(tts, "get_preset_voice") else v_key
    with _VIENEU_LOCK:
        if hasattr(tts, "infer_stream"):
            for chunk in tts.infer_stream(text=clean, voice=v_obj, apply_watermark=False):
                arr = np.asarray(chunk, dtype=np.float32).squeeze()
                if arr.size:
                    yield arr, sr
        else:
            audio = tts.infer(text=clean, voice=v_obj)
            arr = np.asarray(audio, dtype=np.float32).squeeze()
            if arr.size:
                yield arr, sr


def prewarm_vieneu() -> None:
    """Pre-load VieNeu model and warm default Hải Đăng / Trúc Ly previews in background."""
    if not _has_vieneu():
        return
    try:
        _get_vieneu()
        for v in ("Hải Đăng", "Trúc Ly"):
            synthesize_vieneu_wav(_DEFAULT_PREVIEW_TEXT, voice=v)
        print("[PC Brain TTS] VieNeu pre-warmed (Hải Đăng & Trúc Ly ready in RAM cache)", flush=True)
    except Exception as exc:
        print(f"[PC Brain TTS] Pre-warm warning: {exc}", flush=True)


def synthesize_wav(text: str, *, voice: str = "Hải Đăng", piper_model: str = "") -> tuple[bool, bytes | str]:
    """Synthesize Vietnamese text to WAV bytes completely offline on PC Host."""
    clean = str(text or "").strip()[:600]
    if not clean:
        return False, "Thiếu nội dung văn bản."

    if _has_vieneu():
        ok, res = synthesize_vieneu_wav(clean, voice=voice or "Hải Đăng")
        if ok:
            return True, res

    eng = detect_tts_engine()
    if eng == "piper" and piper_model and os.path.isfile(piper_model):
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
            wav_path = tf.name
        try:
            p = subprocess.run(
                ["piper", "--model", piper_model, "--output_file", wav_path],
                input=clean.encode("utf-8"),
                capture_output=True,
                timeout=15,
            )
            if p.returncode == 0 and os.path.isfile(wav_path):
                with open(wav_path, "rb") as f:
                    return True, f.read()
            return False, (p.stderr or b"").decode("utf-8", errors="ignore")
        finally:
            try:
                os.remove(wav_path)
            except OSError:
                pass

    if eng == "espeak-ng":
        try:
            p = subprocess.run(["espeak-ng", "-v", "vi", "--stdout", clean], capture_output=True, timeout=10)
            if p.returncode == 0 and p.stdout:
                return True, p.stdout
        except Exception as exc:
            return False, str(exc)

    return False, "PC Host chưa cài `vieneu`, `piper` hoặc `espeak-ng` cho TTS offline."
