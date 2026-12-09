"""Unit tests for MCP Endpoint per-group toggle config and tool filtering."""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mcp_config  # noqa: E402
import termux_bridge  # noqa: E402


def test_default_config_enables_all_20_tools(tmp_path):
    cfg_path = tmp_path / "mcp_config.json"
    payload = mcp_config.build_api_payload(cfg_path)
    assert payload["ok"] is True
    assert payload["enabled"] is True
    assert payload["total_tools"] == len(termux_bridge.TOOLS) == 20
    assert payload["enabled_tools"] == 20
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
    assert len(filtered) == 17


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
    assert len(listed) == 17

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

