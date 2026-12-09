"""Shared MCP Endpoint group toggle configuration for Termux Brain & Companion App."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

CONFIG_PATH = Path(__file__).resolve().parent / "mcp_config.json"

MCP_GROUPS: list[dict[str, Any]] = [
    {
        "id": "medical",
        "label": "Trợ lý Y tế",
        "desc": "Tra cứu nội bộ DoAn2 & tìm kiếm y khoa trên web công khai",
        "tools": ["ask_medical_copilot", "medical_web_search", "read_more_details"],
    },
    {
        "id": "phone",
        "label": "Điện thoại Mi 10S",
        "desc": "Pin, đèn pin, tìm máy, thông báo, âm lượng, tiện ích",
        "tools": [
            "get_phone_status",
            "phone_battery",
            "phone_torch",
            "phone_find",
            "phone_notifications",
            "phone_volume",
            "phone_utility",
        ],
    },
    {
        "id": "music",
        "label": "Nhạc trên điện thoại",
        "desc": "Phát nhạc YouTube và điều khiển trình phát trên Mi 10S",
        "tools": ["phone_play_music", "phone_music_control"],
    },
    {
        "id": "tasks",
        "label": "Ghi chú & Nhắc hẹn",
        "desc": "Lưu ghi chú và đặt lịch nhắc bằng giọng nói",
        "tools": ["note_manage", "reminder_set"],
    },
    {
        "id": "google",
        "label": "Google Drive / Sheet / Doc",
        "desc": "Tìm tài liệu, đọc/ghi Google Sheets và Docs",
        "tools": ["gdrive_search", "gsheet_tool", "gdoc_tool"],
    },
    {
        "id": "pc_web",
        "label": "PC, Web & Bộ nhớ AI",
        "desc": "Điều khiển laptop, tìm web nhanh và bộ nhớ dài hạn",
        "tools": ["pc_control", "web_search", "memory_manage"],
    },
]

TOOL_TO_GROUP: dict[str, str] = {
    tool: g["id"] for g in MCP_GROUPS for tool in g["tools"]
}


def default_config() -> dict[str, Any]:
    return {
        "enabled": True,
        "pc_enabled": False,
        "groups": {g["id"]: True for g in MCP_GROUPS},
    }


def load_mcp_config(path: Path | None = None) -> dict[str, Any]:
    cfg_path = path or CONFIG_PATH
    cfg = default_config()
    try:
        if cfg_path.exists():
            raw = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                if isinstance(raw.get("enabled"), bool):
                    cfg["enabled"] = raw["enabled"]
                if isinstance(raw.get("pc_enabled"), bool):
                    cfg["pc_enabled"] = raw["pc_enabled"]
                raw_groups = raw.get("groups")
                if isinstance(raw_groups, dict):
                    for g in MCP_GROUPS:
                        gid = g["id"]
                        if isinstance(raw_groups.get(gid), bool):
                            cfg["groups"][gid] = raw_groups[gid]
    except Exception:
        pass
    return cfg


def save_mcp_config(cfg: dict[str, Any], path: Path | None = None) -> dict[str, Any]:
    cfg_path = path or CONFIG_PATH
    clean = default_config()
    if isinstance(cfg.get("enabled"), bool):
        clean["enabled"] = cfg["enabled"]
    if isinstance(cfg.get("pc_enabled"), bool):
        clean["pc_enabled"] = cfg["pc_enabled"]
    raw_groups = cfg.get("groups")
    if isinstance(raw_groups, dict):
        for g in MCP_GROUPS:
            gid = g["id"]
            if isinstance(raw_groups.get(gid), bool):
                clean["groups"][gid] = raw_groups[gid]
    tmp = cfg_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(clean, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, cfg_path)
    return clean


def update_mcp_config(patch: dict[str, Any], path: Path | None = None) -> dict[str, Any]:
    cfg = load_mcp_config(path)
    if isinstance(patch.get("enabled"), bool):
        cfg["enabled"] = patch["enabled"]
    if isinstance(patch.get("pc_enabled"), bool):
        cfg["pc_enabled"] = patch["pc_enabled"]
    if isinstance(patch.get("group"), str) and isinstance(patch.get("value"), bool):
        gid = patch["group"]
        if gid in cfg["groups"]:
            cfg["groups"][gid] = patch["value"]
    if isinstance(patch.get("groups"), dict):
        for gid, val in patch["groups"].items():
            if gid in cfg["groups"] and isinstance(val, bool):
                cfg["groups"][gid] = val
    return save_mcp_config(cfg, path)


def is_pc_enabled(path: Path | None = None) -> bool:
    return bool(load_mcp_config(path).get("pc_enabled", False))


def get_config_mtime(path: Path | None = None) -> float:
    cfg_path = path or CONFIG_PATH
    try:
        return cfg_path.stat().st_mtime
    except OSError:
        return 0.0


def is_tool_enabled(tool_name: str, cfg: dict[str, Any] | None = None) -> bool:
    c = cfg if cfg is not None else load_mcp_config()
    if not c.get("enabled", True):
        return False
    gid = TOOL_TO_GROUP.get(tool_name)
    if gid is None:
        return True
    return bool(c.get("groups", {}).get(gid, True))


def filter_tools(tools: list[dict[str, Any]], cfg: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    c = cfg if cfg is not None else load_mcp_config()
    if not c.get("enabled", True):
        return []
    return [t for t in tools if is_tool_enabled(str(t.get("name", "")), c)]


def build_api_payload(path: Path | None = None) -> dict[str, Any]:
    cfg = load_mcp_config(path)
    groups_out = []
    enabled_tools_count = 0
    total_tools_count = 0
    for g in MCP_GROUPS:
        gid = g["id"]
        is_on = bool(cfg["groups"].get(gid, True))
        cnt = len(g["tools"])
        total_tools_count += cnt
        if cfg["enabled"] and is_on:
            enabled_tools_count += cnt
        groups_out.append({
            "id": gid,
            "label": g["label"],
            "desc": g["desc"],
            "enabled": is_on,
            "tool_count": cnt,
            "tools": g["tools"],
        })
    return {
        "ok": True,
        "enabled": cfg["enabled"],
        "pc_enabled": cfg.get("pc_enabled", False),
        "enabled_tools": enabled_tools_count,
        "total_tools": total_tools_count,
        "groups": groups_out,
    }
