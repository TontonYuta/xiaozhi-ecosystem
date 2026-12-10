"""Mi 10S Termux RAM Monitor & Low-Memory Optimizer (`ram_optimizer.py`).

Keeps Snapdragon 870 / 8GB RAM cool and lean by:
- Reading `/proc/meminfo` with zero subprocess overhead.
- Unloading idle Ollama local models (`keep_alive: 0`).
- Releasing Piper ONNX Runtime sessions and WAV caches.
- Cleaning stale temp audio files and orphaned `TermuxApiReceiver` IR zombies.
"""

from __future__ import annotations

import gc
import json
import os
import signal
import subprocess
import tempfile
import time
import urllib.request
from typing import Any


def _read_proc_meminfo() -> dict[str, int]:
    info: dict[str, int] = {}
    try:
        with open("/proc/meminfo", encoding="utf-8") as f:
            for line in f:
                parts = line.split(":")
                if len(parts) == 2:
                    val = parts[1].strip().split()[0]
                    if val.isdigit():
                        info[parts[0].strip()] = int(val)
    except OSError:
        pass
    return info


def _current_process_rss_mb() -> float:
    try:
        with open("/proc/self/status", encoding="utf-8") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    kb = int(line.split()[1])
                    return round(kb / 1024.0, 1)
    except Exception:
        pass
    return 0.0


def get_ram_status() -> dict[str, Any]:
    """Return live RAM stats (MB) from `/proc/meminfo`."""
    m = _read_proc_meminfo()
    total_mb = round(m.get("MemTotal", 0) / 1024.0, 1)
    avail_mb = round(m.get("MemAvailable", m.get("MemFree", 0)) / 1024.0, 1)
    used_mb = round(max(0.0, total_mb - avail_mb), 1)
    used_pct = round((used_mb / total_mb) * 100.0, 1) if total_mb > 0 else 0.0
    return {
        "ok": True,
        "total_mb": total_mb,
        "available_mb": avail_mb,
        "used_mb": used_mb,
        "used_pct": used_pct,
        "server_rss_mb": _current_process_rss_mb(),
    }


def _unload_ollama_models(ollama_url: str = "http://127.0.0.1:11434") -> int:
    """Unload any loaded Ollama models from RAM via keep_alive=0."""
    unloaded = 0
    try:
        with urllib.request.urlopen(f"{ollama_url}/api/ps", timeout=1.5) as r:
            models = json.loads(r.read().decode("utf-8", errors="ignore")).get("models") or []
        for m in models:
            name = str(m.get("name") or m.get("model") or "").strip()
            if not name:
                continue
            req = urllib.request.Request(
                f"{ollama_url}/api/generate",
                data=json.dumps({"model": name, "keep_alive": 0}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=2.0):
                    unloaded += 1
            except Exception:
                pass
    except Exception:
        pass
    return unloaded


def _reap_termux_ir_zombies() -> int:
    """Terminate stuck orphaned `TermuxApiReceiver ... InfraredFrequencies` processes (~36MB each)."""
    killed = 0
    try:
        out = subprocess.check_output(["ps", "-eo", "pid,args"], text=True, timeout=2.0)
        me = {os.getpid(), os.getppid()}
        for line in out.splitlines():
            if "InfraredFrequencies" in line and ("TermuxApiReceiver" in line or "termux-api" in line):
                parts = line.strip().split(None, 1)
                if parts and parts[0].isdigit():
                    pid = int(parts[0])
                    if pid not in me:
                        try:
                            os.kill(pid, signal.SIGKILL)
                            killed += 1
                        except OSError:
                            pass
    except Exception:
        pass
    return killed


def _cleanup_stale_temp_audio(max_age_sec: float = 60.0) -> int:
    removed = 0
    tmp_dir = tempfile.gettempdir()
    now = time.time()
    try:
        for fn in os.listdir(tmp_dir):
            if fn.startswith("tmp") and fn.endswith((".wav", ".mp3")):
                full = os.path.join(tmp_dir, fn)
                try:
                    if os.path.isfile(full) and (now - os.path.getmtime(full)) > max_age_sec:
                        os.remove(full)
                        removed += 1
                except OSError:
                    pass
    except OSError:
        pass
    return removed


def optimize_ram() -> dict[str, Any]:
    """Release caches, unload idle Ollama/ONNX sessions, reap IR zombies, and run GC."""
    before = get_ram_status()
    released_voice = 0
    try:
        import offline_voice
        released_voice = int(offline_voice.release_voice_memory())
    except Exception:
        pass
    unloaded_ollama = _unload_ollama_models()
    reaped_zombies = _reap_termux_ir_zombies()
    removed_tmp = _cleanup_stale_temp_audio()
    gc.collect()
    after = get_ram_status()
    freed_mb = round(max(0.0, after["available_mb"] - before["available_mb"]), 1)
    return {
        "ok": True,
        "freed_mb": freed_mb,
        "unloaded_ollama": unloaded_ollama,
        "released_voice_items": released_voice,
        "reaped_zombies": reaped_zombies,
        "removed_tmp_files": removed_tmp,
        "before": before,
        "after": after,
        "message": (
            f"Đã tối ưu RAM Mi 10S (trống {after['available_mb']} MB / {after['total_mb']} MB"
            + (f", giải phóng +{freed_mb} MB" if freed_mb > 0 else "")
            + (f", dọn {reaped_zombies} tiến trình treo" if reaped_zombies > 0 else "")
            + ")."
        ),
    }
