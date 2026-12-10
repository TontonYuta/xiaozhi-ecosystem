"""Shared Modular MCP Endpoint configuration for Termux Brain & Companion App.

Supports 4 cleanly separated MCP Endpoints (each can have its own Xiaozhi MCP URL
in `.env` or Companion App, or share the default `MCP_ENDPOINT` transparently):
  1. `med_internal`  (MCP_ENDPOINT_MED_INTERNAL): Internal DoAn2 clinical lookup
  2. `web_research`  (MCP_ENDPOINT_WEB):          Public Medical Web (WHO/PubMed) + General Web
  3. `device_media`  (MCP_ENDPOINT_DEVICE):       Mi 10S Phone, Music, Notes, Reminders, Memory
  4. `workspace_pc`  (MCP_ENDPOINT_WORKSPACE):    Google Drive/Sheets/Docs + PC Control
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Callable

CONFIG_PATH = Path(__file__).resolve().parent / "mcp_config.json"
RUNTIME_STATUS_PATH = Path(__file__).resolve().parent / "mcp_runtime_status.json"

MCP_ENDPOINTS: list[dict[str, Any]] = [
    {
        "id": "med_internal",
        "env_key": "MCP_ENDPOINT_MED_INTERNAL",
        "label": "Y tế Nội bộ (DoAn2)",
        "desc": "Tồn kho thuốc, BHYT, đơn thuốc, tương tác DDI & phác đồ nội bộ",
        "color": "#10B981",
        "tools": ["ask_medical_copilot", "read_more_details"],
    },
    {
        "id": "web_research",
        "env_key": "MCP_ENDPOINT_WEB",
        "label": "Web Search & Y khoa công khai",
        "desc": "Tra cứu phác đồ WHO/PubMed/Bộ Y tế & thông tin đời sống ngoài web",
        "color": "#38BDF8",
        "tools": ["medical_web_search", "web_search"],
    },
    {
        "id": "device_media",
        "env_key": "MCP_ENDPOINT_DEVICE",
        "label": "Điện thoại, Nhạc & Nhắc việc",
        "desc": "Điều khiển Mi 10S, phát nhạc, ghi chú, hẹn nhắc việc & bộ nhớ AI",
        "color": "#F59E0B",
        "tools": [
            "get_phone_status",
            "phone_battery",
            "phone_torch",
            "phone_find",
            "phone_notifications",
            "phone_volume",
            "phone_utility",
            "phone_comms",
            "tv_control",
            "ir_remote",
            "smart_home_scene",
            "iot_control",
            "vision_see",
            "phone_play_music",
            "phone_music_control",
            "note_manage",
            "reminder_set",
            "memory_manage",
        ],
    },
    {
        "id": "workspace_pc",
        "env_key": "MCP_ENDPOINT_WORKSPACE",
        "label": "Google Workspace & PC",
        "desc": "Google Drive/Sheets/Docs & điều khiển laptop từ xa",
        "color": "#A78BFA",
        "tools": ["gdrive_search", "gsheet_tool", "gdoc_tool", "pc_control"],
    },
]

TOOL_TO_ENDPOINT: dict[str, str] = {
    tool: ep["id"] for ep in MCP_ENDPOINTS for tool in ep["tools"]
}

# Fine-grained legacy groups (preserved for 100% backward compatibility)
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
            "phone_comms",
            "tv_control",
            "ir_remote",
            "smart_home_scene",
            "iot_control",
            "vision_see",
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
        "endpoints": {
            ep["id"]: {"enabled": True, "url": ""}
            for ep in MCP_ENDPOINTS
        },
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
                raw_eps = raw.get("endpoints")
                if isinstance(raw_eps, dict):
                    for ep in MCP_ENDPOINTS:
                        eid = ep["id"]
                        rec = raw_eps.get(eid)
                        if isinstance(rec, dict):
                            if isinstance(rec.get("enabled"), bool):
                                cfg["endpoints"][eid]["enabled"] = rec["enabled"]
                            if isinstance(rec.get("url"), str):
                                cfg["endpoints"][eid]["url"] = rec["url"].strip()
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
    raw_eps = cfg.get("endpoints")
    if isinstance(raw_eps, dict):
        for ep in MCP_ENDPOINTS:
            eid = ep["id"]
            rec = raw_eps.get(eid)
            if isinstance(rec, dict):
                if isinstance(rec.get("enabled"), bool):
                    clean["endpoints"][eid]["enabled"] = rec["enabled"]
                if isinstance(rec.get("url"), str):
                    clean["endpoints"][eid]["url"] = rec["url"].strip()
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
    # Per-endpoint toggle or custom URL update
    if isinstance(patch.get("endpoint"), str):
        eid = patch["endpoint"]
        if eid in cfg["endpoints"]:
            if isinstance(patch.get("value"), bool):
                cfg["endpoints"][eid]["enabled"] = patch["value"]
            if isinstance(patch.get("url"), str):
                cfg["endpoints"][eid]["url"] = patch["url"].strip()
    if isinstance(patch.get("endpoints"), dict):
        for eid, rec in patch["endpoints"].items():
            if eid in cfg["endpoints"] and isinstance(rec, dict):
                if isinstance(rec.get("enabled"), bool):
                    cfg["endpoints"][eid]["enabled"] = rec["enabled"]
                if isinstance(rec.get("url"), str):
                    cfg["endpoints"][eid]["url"] = rec["url"].strip()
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
    eid = TOOL_TO_ENDPOINT.get(tool_name)
    if eid is not None:
        ep_cfg = c.get("endpoints", {}).get(eid, {})
        if not bool(ep_cfg.get("enabled", True)):
            return False
    gid = TOOL_TO_GROUP.get(tool_name)
    if gid is None:
        return True
    return bool(c.get("groups", {}).get(gid, True))


def filter_tools(
    tools: list[dict[str, Any]],
    cfg: dict[str, Any] | None = None,
    allowed_tool_names: set[str] | None = None,
) -> list[dict[str, Any]]:
    c = cfg if cfg is not None else load_mcp_config()
    if not c.get("enabled", True):
        return []
    out = []
    for t in tools:
        name = str(t.get("name", ""))
        if allowed_tool_names is not None and name not in allowed_tool_names:
            continue
        if is_tool_enabled(name, c):
            out.append(t)
    return out


def resolve_endpoint_sessions(
    default_url: str,
    env_lookup: Callable[[str, str], str] | None = None,
    cfg: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Group enabled MCP endpoints by effective WebSocket URL.

    - If all 4 endpoints share `default_url`, returns 1 merged session (zero duplicate sockets).
    - If any endpoint has a dedicated URL (via Companion App or `.env` `MCP_ENDPOINT_*`),
      returns independent sessions, each advertising ONLY its own tools!
    """
    c = cfg if cfg is not None else load_mcp_config()
    if not c.get("enabled", True):
        return []
    get_env = env_lookup or (lambda k, d="": os.environ.get(k, d))
    by_url: dict[str, dict[str, Any]] = {}
    for ep in MCP_ENDPOINTS:
        eid = ep["id"]
        ep_cfg = c.get("endpoints", {}).get(eid, {})
        if not bool(ep_cfg.get("enabled", True)):
            continue
        custom_url = str(ep_cfg.get("url") or "").strip()
        env_url = str(get_env(ep["env_key"], "") or "").strip()
        eff_url = custom_url or env_url or str(default_url or "").strip()
        if not eff_url:
            continue
        enabled_tools = [t for t in ep["tools"] if is_tool_enabled(t, c)]
        if not enabled_tools:
            continue
        if eff_url not in by_url:
            by_url[eff_url] = {
                "url": eff_url,
                "dedicated": bool(custom_url or env_url) and (eff_url != str(default_url or "").strip()),
                "endpoint_ids": [],
                "allowed_tools": set(),
            }
        by_url[eff_url]["endpoint_ids"].append(eid)
        by_url[eff_url]["allowed_tools"].update(enabled_tools)
    return list(by_url.values())


def write_runtime_status(status_map: dict[str, Any], path: Path | None = None) -> None:
    st_path = path or RUNTIME_STATUS_PATH
    try:
        payload = {"updated_at": time.time(), "endpoints": status_map}
        tmp = st_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, st_path)
    except OSError:
        pass


def read_runtime_status(path: Path | None = None) -> dict[str, Any]:
    st_path = path or RUNTIME_STATUS_PATH
    try:
        if st_path.exists():
            data = json.loads(st_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("endpoints"), dict):
                return data["endpoints"]
    except Exception:
        pass
    return {}


def _mask_url(url: str) -> str:
    u = str(url or "").strip()
    if not u:
        return ""
    if "token=" in u:
        head, tok = u.split("token=", 1)
        return head + "token=" + (tok[:6] + "…" + tok[-4:] if len(tok) > 12 else "***")
    return u[:48] + ("…" if len(u) > 48 else "")


def build_api_payload(path: Path | None = None) -> dict[str, Any]:
    cfg = load_mcp_config(path)
    rt = read_runtime_status()
    groups_out = []
    enabled_tools_count = 0
    total_tools_count = 0
    for g in MCP_GROUPS:
        gid = g["id"]
        is_on = bool(cfg["groups"].get(gid, True))
        cnt = len(g["tools"])
        total_tools_count += cnt
        if cfg["enabled"] and is_on:
            enabled_tools_count += sum(1 for t in g["tools"] if is_tool_enabled(t, cfg))
        groups_out.append({
            "id": gid,
            "label": g["label"],
            "desc": g["desc"],
            "enabled": is_on,
            "tool_count": cnt,
            "tools": g["tools"],
        })

    endpoints_out = []
    for ep in MCP_ENDPOINTS:
        eid = ep["id"]
        ep_cfg = cfg["endpoints"].get(eid, {"enabled": True, "url": ""})
        custom_url = str(ep_cfg.get("url") or "").strip()
        env_url = str(os.environ.get(ep["env_key"], "") or "").strip()
        rt_info = rt.get(eid) if isinstance(rt.get(eid), dict) else {}
        endpoints_out.append({
            "id": eid,
            "env_key": ep["env_key"],
            "label": ep["label"],
            "desc": ep["desc"],
            "color": ep["color"],
            "enabled": bool(ep_cfg.get("enabled", True)),
            "custom_url": custom_url,
            "url_masked": _mask_url(custom_url or env_url),
            "mode": "dedicated" if (custom_url or env_url) else "shared",
            "connected": bool(rt_info.get("connected", False)),
            "tool_count": len(ep["tools"]),
            "tools": ep["tools"],
        })

    return {
        "ok": True,
        "enabled": cfg["enabled"],
        "pc_enabled": cfg.get("pc_enabled", False),
        "enabled_tools": enabled_tools_count,
        "total_tools": total_tools_count,
        "groups": groups_out,
        "endpoints": endpoints_out,
    }
