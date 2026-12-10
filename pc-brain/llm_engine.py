"""Quantized Local LLM Engine for PC Host (Ollama + llama.cpp GGUF).

Cleanly separated from HTTP transport and TTS.
"""

from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import urllib.request
from typing import Any

from config import PcBrainConfig

DEFAULT_SYSTEM_PROMPT = (
    "Bạn là trợ lý robot Xiaozhi chạy cục bộ trên máy tính PC Host. "
    "Trả lời bằng tiếng Việt tự nhiên, chính xác, súc tích (2-4 câu) để robot đọc thành tiếng."
)


def _detect_ram_gb() -> tuple[float, float]:
    """Cross-platform RAM detector (Linux /proc/meminfo, macOS sysctl, Windows GlobalMemoryStatusEx)."""
    sys_name = platform.system()
    if sys_name == "Linux" and os.path.isfile("/proc/meminfo"):
        try:
            mt = ma = 0
            with open("/proc/meminfo", encoding="utf-8") as f:
                for ln in f:
                    if ln.startswith("MemTotal:"):
                        mt = int(ln.split()[1])
                    elif ln.startswith("MemAvailable:"):
                        ma = int(ln.split()[1])
            return round(mt / (1024 * 1024), 1), round(ma / (1024 * 1024), 1)
        except Exception:
            pass
    elif sys_name == "Darwin":
        try:
            tot = int(subprocess.check_output(["sysctl", "-n", "hw.memsize"], text=True, timeout=2).strip())
            gb = round(tot / (1024 ** 3), 1)
            return gb, round(gb * 0.6, 1)
        except Exception:
            pass
    elif sys_name == "Windows":
        try:
            import ctypes

            class _MemStat(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            ms = _MemStat()
            ms.dwLength = ctypes.sizeof(_MemStat)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms)):  # type: ignore[attr-defined]
                return round(ms.ullTotalPhys / (1024 ** 3), 1), round(ms.ullAvailPhys / (1024 ** 3), 1)
        except Exception:
            pass
    return 0.0, 0.0


def get_host_hardware() -> dict[str, Any]:
    """Detect PC CPU, RAM, GPU, and recommend optimal GGUF quantization tier (Windows/macOS/Linux)."""
    total_gb, avail_gb = _detect_ram_gb()

    gpu = "CPU-only"
    if shutil.which("nvidia-smi"):
        try:
            out = subprocess.check_output(
                ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"],
                text=True,
                timeout=2,
            ).strip()
            if out:
                gpu = out.splitlines()[0].strip()
        except Exception:
            pass
    elif platform.system() == "Darwin" and platform.machine() == "arm64":
        gpu = "Apple Silicon Metal"

    if total_gb >= 16:
        rec_model, rec_quant = "qwen2.5:7b", "Q4_K_M (~4.7 GB)"
    elif total_gb >= 8:
        rec_model, rec_quant = "qwen2.5:3b", "Q4_K_M (~1.9 GB)"
    else:
        rec_model, rec_quant = "qwen2.5:1.5b", "Q4_K_M (~986 MB)"

    return {
        "os": platform.system(),
        "arch": platform.machine(),
        "cpu_cores": os.cpu_count() or 1,
        "ram_total_gb": total_gb,
        "ram_avail_gb": avail_gb,
        "gpu": gpu,
        "recommended_model": rec_model,
        "recommended_quant": rec_quant,
    }


def _http_get_json(url: str, timeout: float = 1.5) -> tuple[bool, Any]:
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as r:
            if 200 <= r.status < 300:
                return True, json.loads(r.read().decode("utf-8", errors="ignore") or "{}")
    except Exception:
        pass
    return False, None


def detect_backend(cfg: PcBrainConfig, *, getter=_http_get_json) -> dict[str, Any]:
    """Detect whether Ollama (:11434) or llama.cpp server (:8080) is running on this PC."""
    ok_ol, data_ol = getter(f"{cfg.ollama_url}/api/tags", timeout=1.5)
    if ok_ol and isinstance(data_ol, dict):
        models = [str(m.get("name") or "") for m in (data_ol.get("models") or []) if m.get("name")]
        return {"ready": True, "backend": "ollama", "url": cfg.ollama_url, "models": models}

    ok_ll, data_ll = getter(f"{cfg.llama_cpp_url}/v1/models", timeout=1.5)
    if ok_ll and isinstance(data_ll, dict):
        models = [str(m.get("id") or "") for m in (data_ll.get("data") or []) if m.get("id")]
        return {"ready": True, "backend": "llama_cpp", "url": cfg.llama_cpp_url, "models": models}

    return {"ready": False, "backend": "none", "url": "", "models": []}


def _http_post_json(url: str, payload: dict[str, Any], timeout: float = 45.0) -> tuple[bool, Any]:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return True, json.loads(r.read().decode("utf-8", errors="ignore") or "{}")
    except Exception as exc:
        return False, str(exc)


def chat_completion(
    cfg: PcBrainConfig,
    messages: list[dict[str, str]],
    *,
    model: str = "",
    temperature: float = 0.4,
    max_tokens: int | None = None,
    backend_fn=detect_backend,
    poster=_http_post_json,
) -> dict[str, Any]:
    """Run quantized LLM inference on PC Host (Ollama or llama.cpp)."""
    info = backend_fn(cfg)
    if not info.get("ready"):
        return {
            "ok": False,
            "backend": "none",
            "message": "PC Brain chưa thấy Ollama (:11434) hoặc llama-server (:8080) đang chạy. Hãy chạy `bash pc-brain/install_pc_brain.sh`.",
        }

    chosen_model = (model or "").strip()
    avail = info.get("models") or []
    if not chosen_model:
        chosen_model = cfg.default_model if (not avail or cfg.default_model in avail) else avail[0]

    has_sys = any(m.get("role") == "system" for m in messages)
    full_msgs = messages if has_sys else ([{"role": "system", "content": DEFAULT_SYSTEM_PROMPT}] + messages)
    n_pred = int(max_tokens or cfg.num_predict)

    if info["backend"] == "ollama":
        payload = {
            "model": chosen_model,
            "stream": False,
            "options": {
                "num_ctx": cfg.num_ctx,
                "num_predict": n_pred,
                "num_thread": cfg.num_threads,
                "temperature": temperature,
            },
            "messages": full_msgs,
        }
        ok, data = poster(f"{info['url']}/api/chat", payload, timeout=60.0)
        if not ok or not isinstance(data, dict):
            return {"ok": False, "backend": "ollama", "message": f"Lỗi gọi Ollama trên PC: {data}"}
        txt = str((data.get("message") or {}).get("content") or "").strip()
        return {"ok": bool(txt), "backend": "ollama", "model": chosen_model, "message": txt or "Ollama không trả lời."}

    # llama.cpp OpenAI-compatible server
    payload = {
        "model": chosen_model,
        "temperature": temperature,
        "max_tokens": n_pred,
        "messages": full_msgs,
    }
    ok, data = poster(f"{info['url']}/v1/chat/completions", payload, timeout=60.0)
    if not ok or not isinstance(data, dict):
        return {"ok": False, "backend": "llama_cpp", "message": f"Lỗi gọi llama.cpp trên PC: {data}"}
    choices = data.get("choices") or []
    txt = str(((choices[0].get("message") or {}).get("content")) if choices else "").strip()
    return {"ok": bool(txt), "backend": "llama_cpp", "model": chosen_model, "message": txt or "llama.cpp không trả lời."}
