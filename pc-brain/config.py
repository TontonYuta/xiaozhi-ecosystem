"""Configuration loader for Xiaozhi PC Brain Host (pure stdlib)."""

from __future__ import annotations

import os
import socket
from dataclasses import dataclass

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ENV_PATH = os.path.join(BASE_DIR, ".env")


def _read_env_file(path: str = ENV_PATH) -> dict[str, str]:
    out: dict[str, str] = {}
    if not os.path.isfile(path):
        return out
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                s = line.strip()
                if s and not s.startswith("#") and "=" in s:
                    k, v = s.split("=", 1)
                    out[k.strip()] = v.strip().strip('"').strip("'")
    except Exception:
        pass
    return out


def get_env(key: str, default: str = "") -> str:
    val = os.environ.get(key, "").strip()
    if val:
        return val
    return _read_env_file().get(key, default).strip()


@dataclass(frozen=True)
class PcBrainConfig:
    host: str
    port: int
    discovery_port: int
    pc_name: str
    ollama_url: str
    llama_cpp_url: str
    default_model: str
    num_ctx: int
    num_predict: int
    num_threads: int
    token: str


def load_config() -> PcBrainConfig:
    cpu_cnt = os.cpu_count() or 4
    return PcBrainConfig(
        host=get_env("PC_BRAIN_HOST", "0.0.0.0"),
        port=int(get_env("PC_BRAIN_PORT", "8890") or "8890"),
        discovery_port=int(get_env("PC_BRAIN_DISCOVERY_PORT", "8891") or "8891"),
        pc_name=get_env("PC_BRAIN_NAME", socket.gethostname() or "PC-Brain"),
        ollama_url=get_env("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/"),
        llama_cpp_url=get_env("LLAMA_CPP_URL", "http://127.0.0.1:8080").rstrip("/"),
        default_model=get_env("PC_BRAIN_MODEL", "qwen2.5:7b"),
        num_ctx=int(get_env("PC_BRAIN_NUM_CTX", "4096") or "4096"),
        num_predict=int(get_env("PC_BRAIN_NUM_PREDICT", "256") or "256"),
        num_threads=int(get_env("PC_BRAIN_THREADS", str(max(2, cpu_cnt - 1))) or "4"),
        token=get_env("PC_BRAIN_TOKEN", ""),
    )
