"""Unit tests for MCP Endpoint per-group toggle config and tool filtering."""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mcp_config  # noqa: E402
import termux_bridge  # noqa: E402


def test_default_config_enables_all_21_tools(tmp_path):
    cfg_path = tmp_path / "mcp_config.json"
    payload = mcp_config.build_api_payload(cfg_path)
    assert payload["ok"] is True
    assert payload["enabled"] is True
    assert payload["total_tools"] == len(termux_bridge.TOOLS) == 25
    assert payload["enabled_tools"] == 25
    assert len(payload["groups"]) == 6


def test_toggle_single_group_filters_tools(tmp_path):
    cfg_path = tmp_path / "mcp_config.json"
    mcp_config.update_mcp_config({"group": "medical", "value": False}, cfg_path)
    cfg = mcp_config.load_mcp_config(cfg_path)

    filtered = mcp_config.filter_tools(termux_bridge.TOOLS, cfg)
    names = {t["name"] for t in filtered}
    assert "ask_medical_copilot" not in names
    assert "medical_web_search" not in names
    assert "read_more_details" not in names
    assert "pc_control" in names
    assert len(filtered) == 22


def test_master_disable_blocks_all_tools(tmp_path):
    cfg_path = tmp_path / "mcp_config.json"
    mcp_config.update_mcp_config({"enabled": False}, cfg_path)
    cfg = mcp_config.load_mcp_config(cfg_path)

    assert mcp_config.filter_tools(termux_bridge.TOOLS, cfg) == []
    assert mcp_config.is_tool_enabled("pc_control", cfg) is False
    payload = mcp_config.build_api_payload(cfg_path)
    assert payload["enabled"] is False
    assert payload["enabled_tools"] == 0


def test_handle_jsonrpc_respects_disabled_group(tmp_path, monkeypatch):
    cfg_path = tmp_path / "mcp_config.json"
    monkeypatch.setattr(mcp_config, "CONFIG_PATH", cfg_path)
    mcp_config.update_mcp_config({"group": "google", "value": False})

    res_list = asyncio.run(
        termux_bridge.handle_jsonrpc({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    )
    listed = {t["name"] for t in res_list["result"]["tools"]}
    assert "gdrive_search" not in listed
    assert "gsheet_tool" not in listed
    assert "gdoc_tool" not in listed
    assert len(listed) == 22

    res_call = asyncio.run(
        termux_bridge.handle_jsonrpc({
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "gdrive_search", "arguments": {"query": "test"}},
        })
    )
    assert "đang tắt" in res_call["result"]["content"][0]["text"]


def test_medical_internal_vs_web_search_attribution(tmp_path, monkeypatch):
    cfg_path = tmp_path / "mcp_config.json"
    monkeypatch.setattr(mcp_config, "CONFIG_PATH", cfg_path)
    monkeypatch.setattr(termux_bridge, "tool_ask_medical_copilot", lambda args: "Paracetamol 500mg còn 120 viên.")
    monkeypatch.setattr(termux_bridge, "tool_medical_web_search", lambda args: "[Nguồn: Tra cứu Y khoa Web công khai] WHO khuyến cáo...")

    r_int = asyncio.run(
        termux_bridge.handle_jsonrpc({
            "jsonrpc": "2.0", "id": 10, "method": "tools/call",
            "params": {"name": "ask_medical_copilot", "arguments": {"query": "tồn kho paracetamol"}},
        })
    )
    txt_int = r_int["result"]["content"][0]["text"]
    assert "nội bộ DoAn2" in txt_int and "120 viên" in txt_int

    r_web = asyncio.run(
        termux_bridge.handle_jsonrpc({
            "jsonrpc": "2.0", "id": 11, "method": "tools/call",
            "params": {"name": "medical_web_search", "arguments": {"query": "WHO hypertension guideline"}},
        })
    )
    txt_web = r_web["result"]["content"][0]["text"]
    assert "Web công khai" in txt_web


def test_modular_4_endpoints_shared_vs_dedicated(tmp_path, monkeypatch):
    cfg_path = tmp_path / "mcp_config.json"
    monkeypatch.setattr(mcp_config, "CONFIG_PATH", cfg_path)

    # 1) Shared default URL -> merges cleanly into 1 session covering all 20 tools
    sessions_shared = mcp_config.resolve_endpoint_sessions(
        "wss://api.xiaozhi.me/mcp/?token=SHARED",
        env_lookup=lambda k, d="": "",
        cfg=mcp_config.load_mcp_config(cfg_path),
    )
    assert len(sessions_shared) == 1
    assert len(sessions_shared[0]["allowed_tools"]) == 25
    assert set(sessions_shared[0]["endpoint_ids"]) == {"med_internal", "web_research", "device_media", "workspace_pc"}

    # 2) Dedicated URLs for med_internal & web_research -> spawns 3 isolated sessions
    mcp_config.update_mcp_config({"endpoint": "med_internal", "url": "wss://api.xiaozhi.me/mcp/?token=MED_INT"}, cfg_path)
    mcp_config.update_mcp_config({"endpoint": "web_research", "url": "wss://api.xiaozhi.me/mcp/?token=WEB_PUB"}, cfg_path)
    sessions_split = mcp_config.resolve_endpoint_sessions(
        "wss://api.xiaozhi.me/mcp/?token=SHARED",
        env_lookup=lambda k, d="": "",
        cfg=mcp_config.load_mcp_config(cfg_path),
    )
    assert len(sessions_split) == 3
    by_url = {s["url"]: s for s in sessions_split}
    assert by_url["wss://api.xiaozhi.me/mcp/?token=MED_INT"]["allowed_tools"] == {"ask_medical_copilot", "read_more_details"}
    assert by_url["wss://api.xiaozhi.me/mcp/?token=WEB_PUB"]["allowed_tools"] == {"medical_web_search", "web_search"}
    assert len(by_url["wss://api.xiaozhi.me/mcp/?token=SHARED"]["allowed_tools"]) == 21

    # 3) handle_jsonrpc strictly enforces allowed_tools per endpoint session
    med_only = by_url["wss://api.xiaozhi.me/mcp/?token=MED_INT"]["allowed_tools"]
    res_list = asyncio.run(
        termux_bridge.handle_jsonrpc({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, allowed_tools=med_only)
    )
    assert {t["name"] for t in res_list["result"]["tools"]} == {"ask_medical_copilot", "read_more_details"}

    # Calling web_search on the med_internal-only session is blocked
    res_blocked = asyncio.run(
        termux_bridge.handle_jsonrpc(
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "web_search", "arguments": {"query": "test"}}},
            allowed_tools=med_only,
        )
    )
    assert "đang tắt" in res_blocked["result"]["content"][0]["text"]


