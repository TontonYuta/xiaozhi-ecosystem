#!/usr/bin/env python3
"""Vietnamese TTS reminder audio builder & ESP32-S3 speaker announcer.

Uses Microsoft Edge TTS (`vi-VN-HoaiMyNeural`) combined with a crisp ffmpeg
2-tone chime, encoded to 24kHz mono 64k MP3 matching the ESP32-S3 audio
pipeline. Falls back cleanly to a chime-only MP3 when offline.
"""

from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import threading
import urllib.request

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
VOICE_CONFIG_PATH = os.path.join(BASE_DIR, "voice_config.json")
VOICE_NAME = os.environ.get("REMINDER_TTS_VOICE", "vi-VN-HoaiMyNeural")

AVAILABLE_VOICES: list[dict[str, str]] = [
    {"id": "vieneu:Hải Đăng", "label": "VieNeu — Hải Đăng (Nam VN)", "mode": "hybrid"},
    {"id": "vieneu:Trúc Ly", "label": "VieNeu — Trúc Ly (Nữ VN)", "mode": "hybrid"},
    {"id": "vi-VN-HoaiMyNeural", "label": "Hoài My (Nữ VN)", "mode": "online"},
    {"id": "vi-VN-NamMinhNeural", "label": "Nam Minh (Nam VN)", "mode": "online"},
    {"id": "piper:vi_VN-vais1000-medium", "label": "Piper Neural VN", "mode": "offline"},
    {"id": "android:vi", "label": "Android TTS", "mode": "offline"},
    {"id": "en-US-JennyNeural", "label": "Jenny (English)", "mode": "online"},
]

ALLOWED_RATES = ("-15%", "+0%", "+15%")


def load_voice_config() -> dict[str, object]:
    default = {"voice": VOICE_NAME, "rate": "+0%"}
    try:
        if os.path.isfile(VOICE_CONFIG_PATH):
            with open(VOICE_CONFIG_PATH, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                default.update(data)
    except Exception:
        pass
    valid_ids = {v["id"] for v in AVAILABLE_VOICES}
    if default.get("voice") not in valid_ids:
        default["voice"] = VOICE_NAME
    if default.get("rate") not in ALLOWED_RATES:
        default["rate"] = "+0%"
    local_on = bool(default.get("local_voice_server", False))
    local_ota = str(default.get("local_ota_url") or "").strip()
    if not local_ota:
        try:
            import offline_voice
            urls = offline_voice._discover_pc_brain_tts_urls()
            if urls:
                host = urls[0].split("://", 1)[-1].split(":")[0]
                local_ota = f"http://{host}:8003/xiaozhi/ota/"
        except Exception:
            pass
    return {
        "voice": default["voice"],
        "rate": default["rate"],
        "local_voice_server": local_on,
        "local_ota_url": local_ota,
        "voices": AVAILABLE_VOICES,
    }


def save_voice_config(updates: dict[str, object]) -> dict[str, object]:
    cfg = load_voice_config()
    valid_ids = {v["id"] for v in AVAILABLE_VOICES}
    v = str(updates.get("voice") or "").strip()
    r = str(updates.get("rate") or "").strip()
    if v in valid_ids:
        cfg["voice"] = v
        if v.startswith("vieneu:"):
            try:
                import sync_state
                sync_state.push_voice_to_local_server(v, str(cfg.get("local_ota_url") or ""))
            except Exception:
                pass
    if r in ALLOWED_RATES:
        cfg["rate"] = r
    if "local_voice_server" in updates:
        cfg["local_voice_server"] = bool(updates.get("local_voice_server"))
    if "local_ota_url" in updates:
        cfg["local_ota_url"] = str(updates.get("local_ota_url") or "").strip()
    try:
        with open(VOICE_CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "voice": cfg["voice"],
                    "rate": cfg["rate"],
                    "local_voice_server": cfg["local_voice_server"],
                    "local_ota_url": cfg["local_ota_url"],
                },
                f,
                ensure_ascii=False,
                indent=2,
            )
    except Exception:
        pass
    return cfg


AUDIO_DSP_FILTER = os.environ.get(
    "REMINDER_DSP_FILTER",
    "highpass=f=120,dynaudnorm=f=150:g=15:p=0.9",
)
SAMPLE_RATE = 24000
BITRATE = "64k"


def sanitize_rid(rid: str) -> str:
    """Keep only safe filename characters for reminder IDs."""
    return re.sub(r"[^a-zA-Z0-9_-]", "", str(rid or ""))[:32]


def reminder_mp3_path(cache_dir: str, rid: str) -> str:
    safe = sanitize_rid(rid)
    return os.path.join(cache_dir, f"rem_{safe}.mp3")


def _generate_chime_wav(wav_path: str, timeout: float = 8.0) -> bool:
    """Synthesize a gentle 2-tone 'ting-tong' chime (880Hz -> 1318.5Hz)."""
    filter_complex = (
        "sine=frequency=880:duration=0.18:sample_rate=24000,"
        "afade=t=in:st=0:d=0.015,afade=t=out:st=0.08:d=0.10,volume=0.45[t1];"
        "sine=frequency=1318.5:duration=0.34:sample_rate=24000,"
        "afade=t=in:st=0:d=0.015,afade=t=out:st=0.14:d=0.20,volume=0.50[t2];"
        "[t1][t2]concat=n=2:v=0:a=1[out]"
    )
    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-filter_complex",
        filter_complex,
        "-map",
        "[out]",
        "-ar",
        str(SAMPLE_RATE),
        "-ac",
        "1",
        wav_path,
    ]
    try:
        res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=timeout)
        return res.returncode == 0 and os.path.isfile(wav_path) and os.path.getsize(wav_path) > 512
    except Exception:
        return False


def _synthesize_wav_to_mp3(wav_bytes: bytes, out_mp3: str) -> bool:
    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "wav", "-i", "pipe:0",
        "-ar", str(SAMPLE_RATE), "-ac", "1", "-b:a", BITRATE, out_mp3,
    ]
    res = subprocess.run(cmd, input=bytes(wav_bytes), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
    return res.returncode == 0 and os.path.isfile(out_mp3) and os.path.getsize(out_mp3) > 512


def _synthesize_piper_mp3(spoken: str, out_mp3: str) -> bool:
    try:
        import offline_voice
        ok, wav_bytes, _ = offline_voice.synthesize_vietnamese_wav(spoken)
        if not ok or not isinstance(wav_bytes, (bytes, bytearray)):
            return False
        return _synthesize_wav_to_mp3(bytes(wav_bytes), out_mp3)
    except Exception:
        return False


def _synthesize_vieneu_mp3(spoken: str, out_mp3: str, voice_name: str = "Hải Đăng") -> bool:
    try:
        import offline_voice
        ok, wav_bytes, _ = offline_voice.synthesize_vieneu_wav(spoken, voice=voice_name)
        if not ok or not isinstance(wav_bytes, (bytes, bytearray)):
            return False
        return _synthesize_wav_to_mp3(bytes(wav_bytes), out_mp3)
    except Exception:
        return False


def _synthesize_voice_mp3(
    text: str,
    out_mp3: str,
    voice: str = "",
    timeout: float = 18.0,
    prefix: str = "Đến giờ nhắc việc rồi: ",
) -> bool:
    """Generate speech using user-selected voice (VieNeu Hải Đăng Hybrid, Edge-TTS, or Piper Neural)."""
    vcfg = load_voice_config()
    chosen = str(voice or vcfg["voice"])
    rate = str(vcfg.get("rate") or "+0%")
    spoken = f"{prefix}{text.strip()}" if prefix else text.strip()
    try:
        import vn_tts_norm
        spoken = vn_tts_norm.normalize_for_tts(spoken)
    except Exception:
        pass

    if chosen.startswith("vieneu:"):
        v_name = chosen.split(":", 1)[1].strip() or "Hải Đăng"
        return _synthesize_vieneu_mp3(spoken, out_mp3, voice_name=v_name)

    if chosen.startswith("piper:") or chosen.startswith("android:"):
        return _synthesize_piper_mp3(spoken, out_mp3)

    cmd = [
        sys.executable,
        "-m",
        "edge_tts",
        "--voice",
        chosen,
        "--rate",
        rate,
        "--text",
        spoken,
        "--write-media",
        out_mp3,
    ]
    try:
        res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=timeout)
        if res.returncode == 0 and os.path.isfile(out_mp3) and os.path.getsize(out_mp3) > 512:
            return True
    except Exception:
        pass
    # Seamless offline fallback to Piper Neural Vietnamese TTS
    return _synthesize_piper_mp3(spoken, out_mp3)


_PREVIEW_PROC: subprocess.Popen | None = None
_LAST_PREVIEW_FILE: str = ""


def _stop_prev_preview() -> None:
    global _PREVIEW_PROC
    if _PREVIEW_PROC is not None and _PREVIEW_PROC.poll() is None:
        try:
            _PREVIEW_PROC.terminate()
        except Exception:
            pass
    _PREVIEW_PROC = None


def get_voice_preview_file() -> tuple[str, str]:
    """Return (file_path, mime_type) of the latest synthesized voice preview."""
    if _LAST_PREVIEW_FILE and os.path.isfile(_LAST_PREVIEW_FILE):
        mime = "audio/wav" if _LAST_PREVIEW_FILE.endswith(".wav") else "audio/mpeg"
        return _LAST_PREVIEW_FILE, mime
    return "", ""


def test_voice_preview(text: str = "", *, play_local: bool = True) -> tuple[bool, str]:
    """Synthesize preview audio (for browser <audio> AND optional Mi 10S speaker playback)."""
    global _PREVIEW_PROC, _LAST_PREVIEW_FILE
    import shutil
    import tempfile

    vcfg = load_voice_config()
    chosen = str(vcfg["voice"])
    sample = text.strip() or (
        "Hello, I am your Xiaozhi assistant."
        if chosen.startswith("en-")
        else "Xin chào, tôi là trợ lý Xiaozhi."
    )
    preview_dir = os.path.dirname(VOICE_CONFIG_PATH) or tempfile.gettempdir()
    os.makedirs(preview_dir, exist_ok=True)

    def _play_file_locally(path: str) -> None:
        global _PREVIEW_PROC
        if not play_local:
            return
        _stop_prev_preview()
        player = shutil.which("mpv") or shutil.which("play-audio") or shutil.which("aplay")
        if player:
            cmd = [player, "--no-video", "--really-quiet", path] if "mpv" in player else [player, path]
            _PREVIEW_PROC = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    if chosen.startswith("android:"):
        _LAST_PREVIEW_FILE = ""
        if shutil.which("termux-tts-speak"):
            subprocess.Popen(["termux-tts-speak", "-l", "vi", sample], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True, f"Đang phát thử giọng {chosen} trên Mi 10S."
        return False, "Thiếu termux-tts-speak trên Mi 10S."

    if chosen.startswith("vieneu:"):
        import offline_voice
        v_name = chosen.split(":", 1)[1].strip() or "Hải Đăng"
        ok, wav_data, eng = offline_voice.synthesize_vieneu_wav(sample, voice=v_name)
        if not ok or not isinstance(wav_data, (bytes, bytearray)):
            return False, f"Lỗi tổng hợp giọng VieNeu ({v_name}): {wav_data}"
        wav_path = os.path.join(preview_dir, "voice_preview.wav")
        with open(wav_path, "wb") as f:
            f.write(wav_data)
        _LAST_PREVIEW_FILE = wav_path
        _play_file_locally(wav_path)
        return True, f"Đang phát giọng VieNeu — {v_name} ({eng})."

    if chosen.startswith("piper:"):
        import offline_voice
        ok, wav_data, eng = offline_voice.synthesize_vietnamese_wav(sample)
        if not ok or not isinstance(wav_data, (bytes, bytearray)):
            return False, f"Lỗi phát thử Piper: {wav_data}"
        wav_path = os.path.join(preview_dir, "voice_preview.wav")
        with open(wav_path, "wb") as f:
            f.write(wav_data)
        _LAST_PREVIEW_FILE = wav_path
        _play_file_locally(wav_path)
        return True, f"Đang phát giọng Piper Neural ({eng})."

    mp3_path = os.path.join(preview_dir, "voice_preview.mp3")
    ok = _synthesize_voice_mp3(sample, mp3_path, voice=chosen, prefix="")
    if not ok:
        return False, f"Không tổng hợp được giọng thử {chosen}."
    _LAST_PREVIEW_FILE = mp3_path
    _play_file_locally(mp3_path)
    return True, f"Đang phát giọng {chosen}."


def build_reminder_mp3(
    rid: str,
    message: str,
    cache_dir: str,
    voice: str = VOICE_NAME,
) -> str | None:
    """Pre-build rem_<rid>.mp3 (chime + Hoai My voice, or chime-only offline fallback)."""
    safe = sanitize_rid(rid)
    if not safe or not message or not message.strip():
        return None
    os.makedirs(cache_dir, exist_ok=True)
    final_path = reminder_mp3_path(cache_dir, safe)
    tmp_final = final_path + ".tmp.mp3"
    chime_wav = os.path.join(cache_dir, f".rem_{safe}_chime.wav")
    raw_tts = os.path.join(cache_dir, f".rem_{safe}_tts.mp3")

    try:
        has_chime = _generate_chime_wav(chime_wav)
        has_tts = _synthesize_voice_mp3(message, raw_tts, voice=voice)

        if has_chime and has_tts:
            cmd = [
                "ffmpeg",
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                chime_wav,
                "-i",
                raw_tts,
                "-filter_complex",
                f"[0:a]aresample={SAMPLE_RATE},aformat=channel_layouts=mono[a0];"
                f"[1:a]aresample={SAMPLE_RATE},aformat=channel_layouts=mono[a1];"
                f"[a0][a1]concat=n=2:v=0:a=1,{AUDIO_DSP_FILTER}[out]",
                "-map",
                "[out]",
                "-c:a",
                "libmp3lame",
                "-b:a",
                BITRATE,
                "-ar",
                str(SAMPLE_RATE),
                "-ac",
                "1",
                tmp_final,
            ]
        elif has_tts:
            cmd = [
                "ffmpeg",
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                raw_tts,
                "-af",
                AUDIO_DSP_FILTER,
                "-c:a",
                "libmp3lame",
                "-b:a",
                BITRATE,
                "-ar",
                str(SAMPLE_RATE),
                "-ac",
                "1",
                tmp_final,
            ]
        elif has_chime:
            # Offline fallback: play the 2-tone chime twice cleanly
            cmd = [
                "ffmpeg",
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                chime_wav,
                "-filter_complex",
                "[0:a]apad=pad_dur=0.25[c1];[c1][0:a]concat=n=2:v=0:a=1[out]",
                "-map",
                "[out]",
                "-c:a",
                "libmp3lame",
                "-b:a",
                BITRATE,
                "-ar",
                str(SAMPLE_RATE),
                "-ac",
                "1",
                tmp_final,
            ]
        else:
            return None

        res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
        if res.returncode == 0 and os.path.isfile(tmp_final) and os.path.getsize(tmp_final) > 512:
            os.replace(tmp_final, final_path)
            return final_path
        return None
    except Exception:
        return None
    finally:
        for p in (chime_wav, raw_tts, tmp_final):
            try:
                if os.path.isfile(p):
                    os.remove(p)
            except OSError:
                pass


def _resolve_local_ip(target_ip: str) -> str:
    """Resolve local IPv4 interface able to reach target_ip (Termux Android 12+ safe)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect((target_ip, 80))
        return sock.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        sock.close()


def resolve_robot_ip(cache_dir: str, hint_ip: str = "") -> str:
    ip = (hint_ip or "").strip()
    if ip:
        return ip
    ip_file = os.path.join(cache_dir, "last_robot_ip.txt")
    if os.path.isfile(ip_file):
        try:
            with open(ip_file, encoding="utf-8") as f:
                return f.read().strip()
        except OSError:
            return ""
    return ""


def announce_reminder_on_robot(
    rid: str,
    message: str,
    cache_dir: str,
    robot_ip: str = "",
    server_port: int = 8888,
    timeout: float = 4.0,
) -> bool:
    """Play pre-built reminder MP3 directly on the ESP32-S3 speaker via play_radio_url."""
    safe = sanitize_rid(rid)
    if not safe:
        return False
    target_ip = resolve_robot_ip(cache_dir, robot_ip)
    if not target_ip:
        return False

    mp3_path = reminder_mp3_path(cache_dir, safe)
    if not os.path.isfile(mp3_path):
        built = build_reminder_mp3(safe, message, cache_dir)
        if not built:
            return False

    local_ip = _resolve_local_ip(target_ip)
    audio_url = f"http://{local_ip}:{server_port}/reminder_audio/{safe}.mp3"
    payload = json.dumps({"action": "play_radio_url", "url": audio_url}).encode("utf-8")
    req = urllib.request.Request(
        f"http://{target_ip}/api/control",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status == 200:
                body = json.loads(resp.read().decode("utf-8", errors="replace"))
                return bool(body.get("ok", True))
    except Exception:
        return False
    return False


def cleanup_reminder_audio(rid: str, cache_dir: str, delay_sec: float = 0.0) -> None:
    """Remove temporary rem_<rid>.mp3 immediately or after a grace period."""
    mp3_path = reminder_mp3_path(cache_dir, rid)

    def _rm() -> None:
        try:
            if os.path.isfile(mp3_path):
                os.remove(mp3_path)
        except OSError:
            pass

    if delay_sec > 0:
        t = threading.Timer(delay_sec, _rm)
        t.daemon = True
        t.start()
    else:
        _rm()
