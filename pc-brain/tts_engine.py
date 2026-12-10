"""Optional Offline TTS Engine for PC Host (`piper` ONNX or `espeak-ng`)."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile


def detect_tts_engine() -> str:
    if shutil.which("piper"):
        return "piper"
    if shutil.which("espeak-ng"):
        return "espeak-ng"
    if shutil.which("say"):
        return "say"
    return "none"


def synthesize_wav(text: str, *, piper_model: str = "") -> tuple[bool, bytes | str]:
    """Synthesize Vietnamese text to WAV bytes completely offline on PC Host."""
    clean = str(text or "").strip()[:500]
    if not clean:
        return False, "Thiếu nội dung văn bản."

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

    return False, "PC Host chưa cài `piper` hoặc `espeak-ng` cho TTS offline."
