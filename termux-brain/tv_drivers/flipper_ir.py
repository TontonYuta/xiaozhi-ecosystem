"""Flipper Zero `.ir` Database Loader & Encoder (Lucaslhm/Flipper-IRDB, 4.5k stars).

Drop ANY `.ir` file from Flipper-IRDB into `ir_custom/` (e.g. `ir_custom/sony_bravia.ir`)
and Xiaozhi can transmit every button immediately via Mi 10S hardware IR Blaster!
Supports both `type: raw` (microsecond timings) and `type: parsed` (NEC, NECext, Samsung32, SIRC).
"""

from __future__ import annotations

import os
from typing import Any

import ir_remote

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CUSTOM_IR_DIR = os.path.join(BASE_DIR, "ir_custom")


def parse_flipper_ir_text(text: str) -> dict[str, dict[str, Any]]:
    """Parse a Flipper Zero `.ir` file into `{button_name_lower: signal_dict}`."""
    buttons: dict[str, dict[str, Any]] = {}
    cur: dict[str, str] = {}

    def _commit() -> None:
        name = cur.get("name", "").strip()
        sig_type = cur.get("type", "").strip().lower()
        if not name or sig_type not in ("raw", "parsed"):
            return
        entry: dict[str, Any] = {"name": name, "type": sig_type}
        if sig_type == "raw":
            try:
                freq = int(cur.get("frequency", "38000").strip())
                data = [int(x) for x in cur.get("data", "").split() if x.isdigit()]
                if data:
                    entry["frequency"] = freq
                    entry["data"] = data
                    buttons[name.lower()] = entry
            except Exception:
                pass
        else:
            entry["protocol"] = cur.get("protocol", "").strip()
            entry["address"] = cur.get("address", "").strip()
            entry["command"] = cur.get("command", "").strip()
            if entry["protocol"] and entry["command"]:
                buttons[name.lower()] = entry

    for raw_ln in text.splitlines():
        ln = raw_ln.strip()
        if not ln:
            continue
        if ln.startswith("#"):
            _commit()
            cur = {}
            continue
        if ":" in ln:
            k, v = ln.split(":", 1)
            k = k.strip().lower()
            v = v.strip()
            if k == "name" and cur:
                _commit()
                cur = {}
            cur[k] = v
    _commit()
    return buttons


def _hex_bytes_to_int(hex_str: str) -> int:
    parts = [int(p, 16) for p in hex_str.split() if p]
    val = 0
    for i, b in enumerate(parts):
        val |= (b & 0xFF) << (8 * i)
    return val


def encode_flipper_button(sig: dict[str, Any]) -> tuple[int, list[int]]:
    """Convert a parsed Flipper `.ir` button dict into `(freq_hz, pattern_us)`."""
    if sig.get("type") == "raw":
        return int(sig.get("frequency", 38000)), list(sig.get("data") or [])
    proto = str(sig.get("protocol") or "").strip().lower()
    addr = _hex_bytes_to_int(str(sig.get("address") or "00"))
    cmd = _hex_bytes_to_int(str(sig.get("command") or "00"))
    if proto == "nec":
        return ir_remote.encode_nec(addr & 0xFF, cmd & 0xFF, extended=False)
    if proto in ("necext", "nec42", "nec42ext"):
        return ir_remote.encode_nec(addr & 0xFFFF, cmd & 0xFF, extended=True)
    if proto == "samsung32":
        return ir_remote.encode_samsung32(addr & 0xFF, cmd & 0xFF)
    if proto in ("sirc", "sirc15", "sirc20"):
        return ir_remote.encode_sony12(addr & 0x1F, cmd & 0x7F)
    if proto in ("kaseikyo", "panasonic"):
        return ir_remote.encode_panasonic_tv(addr & 0xFF, cmd & 0xFF)
    raise ValueError(f"Chưa hỗ trợ giao thức Flipper IR '{sig.get('protocol')}'.")


def list_custom_ir_files(ir_dir: str | None = None) -> list[dict[str, Any]]:
    """List all `.ir` files in `ir_custom/` along with their button names."""
    ir_dir = ir_dir or CUSTOM_IR_DIR
    if not os.path.isdir(ir_dir):
        return []
    out: list[dict[str, Any]] = []
    for fname in sorted(os.listdir(ir_dir)):
        if not fname.lower().endswith(".ir"):
            continue
        fpath = os.path.join(ir_dir, fname)
        try:
            with open(fpath, encoding="utf-8", errors="ignore") as f:
                btns = parse_flipper_ir_text(f.read())
            out.append({
                "file": fname[:-3],
                "buttons": [b["name"] for b in btns.values()],
            })
        except Exception:
            continue
    return out


def transmit_custom_ir(
    device_name: str, button_name: str, *, ir_dir: str | None = None, runner=ir_remote.run_ir_cmd
) -> dict[str, Any]:
    """Find a matching `.ir` file and transmit the requested button via Mi 10S IR Blaster."""
    ir_dir = ir_dir or CUSTOM_IR_DIR
    if not os.path.isdir(ir_dir):
        return {"ok": False, "message": "Chưa có thư mục ir_custom/. Hãy thả file .ir từ Flipper-IRDB vào ~/xiaozhi-termux-bundle/ir_custom/."}
    dev_q = device_name.strip().lower().removesuffix(".ir")
    btn_q = button_name.strip().lower()
    matched_path = ""
    for fname in sorted(os.listdir(ir_dir)):
        if fname.lower().endswith(".ir") and dev_q in fname[:-3].lower():
            matched_path = os.path.join(ir_dir, fname)
            break
    if not matched_path:
        return {"ok": False, "message": f"Không tìm thấy file Flipper IR nào khớp '{device_name}' trong ir_custom/."}
    with open(matched_path, encoding="utf-8", errors="ignore") as f:
        btns = parse_flipper_ir_text(f.read())
    sig = btns.get(btn_q)
    if not sig:
        for k, v in btns.items():
            if btn_q in k:
                sig = v
                break
    if not sig:
        return {"ok": False, "message": f"Không tìm thấy nút '{button_name}' trong {os.path.basename(matched_path)}. Các nút có sẵn: {', '.join(b['name'] for b in btns.values())[:180]}."}
    try:
        freq, pat = encode_flipper_button(sig)
    except ValueError as exc:
        return {"ok": False, "message": str(exc)}
    ok, err = ir_remote.transmit_ir(freq, pat, runner=runner)
    if not ok:
        return {"ok": False, "message": f"Lỗi phát Flipper IR: {err}"}
    return {"ok": True, "message": f"Đã phát nút '{sig['name']}' từ file {os.path.basename(matched_path)} ({freq}Hz)."}
