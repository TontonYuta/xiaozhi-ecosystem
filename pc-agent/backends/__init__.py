"""Platform backend selector for Xiaozhi PC Agent."""

from __future__ import annotations

import platform

from .base import BaseBackend
from .linux import LinuxBackend
from .macos import MacOSBackend
from .windows import WindowsBackend


def get_backend(pc_name: str, home_dir: str, system_override: str | None = None) -> BaseBackend:
    sys_name = (system_override or platform.system()).strip().lower()
    if sys_name.startswith("win"):
        return WindowsBackend(pc_name=pc_name, home_dir=home_dir)
    if sys_name in ("darwin", "macos", "mac"):
        return MacOSBackend(pc_name=pc_name, home_dir=home_dir)
    return LinuxBackend(pc_name=pc_name, home_dir=home_dir)


__all__ = ["BaseBackend", "LinuxBackend", "WindowsBackend", "MacOSBackend", "get_backend"]
