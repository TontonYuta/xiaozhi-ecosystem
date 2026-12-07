"""Xiaozhi ESP32-S3 LAN discovery and HTTP /api/status + /api/control client."""

from __future__ import annotations

import concurrent.futures
import json
import re
import socket
import subprocess
import urllib.request


def discover_robot_ip(timeout: float = 0.8) -> str | None:
    """Auto-discover Xiaozhi robot on active local /24 subnets via /api/status."""
    try:
        out = subprocess.check_output(["ip", "-4", "addr", "show"], text=True)
    except Exception:
        return None
    prefixes: list[tuple[str, int]] = []
    for m in re.finditer(r"inet (\d+\.\d+\.\d+)\.(\d+)/24", out):
        pref, host = m.group(1), int(m.group(2))
        if not pref.startswith(("127.", "172.")):
            prefixes.append((pref, host))

    def probe(args: tuple[str, int]) -> str | None:
        pref, idx = args
        ip = f"{pref}.{idx}"
        try:
            s = socket.create_connection((ip, 80), timeout=timeout)
            s.close()
            with urllib.request.urlopen(f"http://{ip}/api/status", timeout=1.5) as r:
                body = r.read().decode("utf-8", errors="ignore")
                if "free_sram_kb" in body or "state_label" in body:
                    return ip
        except Exception:
            pass
        return None

    tasks = [(p, i) for p, self_i in prefixes for i in range(1, 255) if i != self_i]
    with concurrent.futures.ThreadPoolExecutor(max_workers=64) as ex:
        for res in ex.map(probe, tasks):
            if res:
                return res
    return None


def get_local_ip_for(target_ip: str) -> str:
    """Return the local interface IP used to route packets to target_ip."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((target_ip, 80))
        return s.getsockname()[0]
    finally:
        s.close()


def robot_api_control(ip: str, payload: dict) -> dict:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        f"http://{ip}/api/control",
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=4) as r:
        return json.loads(r.read().decode("utf-8", errors="ignore") or "{}")


def robot_api_status(ip: str) -> dict:
    with urllib.request.urlopen(f"http://{ip}/api/status", timeout=2) as r:
        return json.loads(r.read().decode("utf-8", errors="ignore") or "{}")
