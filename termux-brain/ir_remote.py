"""Mi 10S Hardware IR Blaster Remote Control Engine (TV & Air Conditioner).

Uses Termux:API `termux-infrared-transmit -f <freq> <mark,space,...>` on Xiaomi Mi 10S.
Protocols implemented from standard IR specifications (Arduino-IRremote / IRremoteESP8266):
- TV: Samsung (Samsung32 38kHz), LG (NEC 38kHz), Sony (SIRC 12-bit 40kHz),
      TCL/Xiaomi/Hisense (NEC 38kHz), Panasonic (Kaseikyo 38kHz)
- AC: Daikin, Panasonic, LG, Gree/Casper, Midea/Coolix/Funiki, Samsung (all 38kHz)
"""

from __future__ import annotations

import json
import os
import subprocess
from typing import Any

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
IR_PREFS_PATH = os.path.join(BASE_DIR, "ir_prefs.json")

TV_BRANDS = ("samsung", "lg", "sony", "tcl", "xiaomi", "panasonic")
AC_BRANDS = ("daikin", "panasonic", "lg", "gree", "casper", "midea", "funiki", "samsung")


def run_ir_cmd(cmd: list[str], timeout: int = 5) -> tuple[int, str]:
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        out = (res.stdout or res.stderr or "").strip()
        return res.returncode, out
    except FileNotFoundError:
        return 127, f"Thiếu lệnh {cmd[0]} (chưa cài Termux:API)"
    except subprocess.TimeoutExpired:
        return 124, f"Hết thời gian chờ {cmd[0]}"
    except Exception as exc:
        return 1, str(exc)


def load_ir_prefs() -> dict[str, Any]:
    default = {
        "tv_brand": "samsung",
        "ac_brand": "daikin",
        "ac_power": False,
        "ac_temp": 26,
        "ac_mode": "cool",
        "ac_fan": "auto",
    }
    try:
        if os.path.isfile(IR_PREFS_PATH):
            with open(IR_PREFS_PATH, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                default.update(data)
    except Exception:
        pass
    return default


def save_ir_prefs(prefs: dict[str, Any]) -> None:
    try:
        with open(IR_PREFS_PATH, "w", encoding="utf-8") as f:
            json.dump(prefs, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Low-level IR Protocol Encoders (microsecond mark/space sequences)
# ---------------------------------------------------------------------------


def _bits_lsb(val: int, nbits: int) -> list[int]:
    return [(val >> i) & 1 for i in range(nbits)]


def _bits_msb(val: int, nbits: int) -> list[int]:
    return [(val >> (nbits - 1 - i)) & 1 for i in range(nbits)]


def encode_nec(address: int, command: int, extended: bool = False) -> tuple[int, list[int]]:
    """Standard 38kHz NEC protocol (LSB-first per byte)."""
    if extended:
        b0 = address & 0xFF
        b1 = (address >> 8) & 0xFF
    else:
        b0 = address & 0xFF
        b1 = (~b0) & 0xFF
    b2 = command & 0xFF
    b3 = (~b2) & 0xFF
    pat = [9000, 4500]
    for byte in (b0, b1, b2, b3):
        for bit in _bits_lsb(byte, 8):
            pat.extend([560, 1690 if bit else 560])
    pat.append(560)
    return 38000, pat


def encode_samsung32(address: int, command: int) -> tuple[int, list[int]]:
    """Standard 38kHz Samsung32 TV protocol (4500/4500 header, LSB-first)."""
    b0 = address & 0xFF
    b1 = address & 0xFF
    b2 = command & 0xFF
    b3 = (~b2) & 0xFF
    pat = [4500, 4500]
    for byte in (b0, b1, b2, b3):
        for bit in _bits_lsb(byte, 8):
            pat.extend([560, 1690 if bit else 560])
    pat.append(560)
    return 38000, pat


def encode_sony12(address: int, command: int, repeats: int = 3) -> tuple[int, list[int]]:
    """Standard 40kHz Sony SIRC 12-bit protocol (7-bit cmd + 5-bit addr, LSB-first)."""
    frame: list[int] = [2400, 600]
    for bit in _bits_lsb(command & 0x7F, 7) + _bits_lsb(address & 0x1F, 5):
        frame.extend([1200 if bit else 600, 600])
    pat: list[int] = []
    frame_us = sum(frame)
    gap = max(10000, 45000 - frame_us)
    for i in range(repeats):
        pat.extend(frame)
        if i < repeats - 1:
            pat[-1] = gap
    return 40000, pat


def encode_panasonic_tv(address: int, command: int) -> tuple[int, list[int]]:
    """Standard 38kHz Panasonic Kaseikyo 48-bit TV protocol."""
    # Manufacturer 0x4004, Device 0x01, Subdevice address, Command, XOR checksum
    b = [0x02, 0x20, 0x80, address & 0xFF, command & 0xFF]
    b.append(b[2] ^ b[3] ^ b[4])
    pat = [3500, 1750]
    for byte in b:
        for bit in _bits_lsb(byte, 8):
            pat.extend([435, 1300 if bit else 435])
    pat.append(435)
    return 38000, pat


# ---------------------------------------------------------------------------
# TV Key Tables (standard verified codes)
# ---------------------------------------------------------------------------

TV_CODES: dict[str, dict[str, tuple[str, int, int]]] = {
    # brand -> action -> (protocol, address, command)
    "samsung": {
        "power": ("samsung32", 0x07, 0x02),
        "vol_up": ("samsung32", 0x07, 0x07),
        "vol_down": ("samsung32", 0x07, 0x0B),
        "mute": ("samsung32", 0x07, 0x0F),
        "ch_up": ("samsung32", 0x07, 0x12),
        "ch_down": ("samsung32", 0x07, 0x10),
        "source": ("samsung32", 0x07, 0x01),
        "home": ("samsung32", 0x07, 0x79),
        "back": ("samsung32", 0x07, 0x58),
        "ok": ("samsung32", 0x07, 0x68),
        "up": ("samsung32", 0x07, 0x60),
        "down": ("samsung32", 0x07, 0x61),
        "left": ("samsung32", 0x07, 0x65),
        "right": ("samsung32", 0x07, 0x62),
    },
    "lg": {
        "power": ("nec", 0x04, 0x08),
        "vol_up": ("nec", 0x04, 0x02),
        "vol_down": ("nec", 0x04, 0x03),
        "mute": ("nec", 0x04, 0x09),
        "ch_up": ("nec", 0x04, 0x00),
        "ch_down": ("nec", 0x04, 0x01),
        "source": ("nec", 0x04, 0x0B),
        "home": ("nec", 0x04, 0x7C),
        "back": ("nec", 0x04, 0x28),
        "ok": ("nec", 0x04, 0x44),
        "up": ("nec", 0x04, 0x40),
        "down": ("nec", 0x04, 0x41),
        "left": ("nec", 0x04, 0x07),
        "right": ("nec", 0x04, 0x06),
    },
    "sony": {
        "power": ("sony12", 0x01, 0x15),
        "vol_up": ("sony12", 0x01, 0x12),
        "vol_down": ("sony12", 0x01, 0x13),
        "mute": ("sony12", 0x01, 0x14),
        "ch_up": ("sony12", 0x01, 0x10),
        "ch_down": ("sony12", 0x01, 0x11),
        "source": ("sony12", 0x01, 0x25),
        "home": ("sony12", 0x01, 0x60),
        "back": ("sony12", 0x01, 0x63),
        "ok": ("sony12", 0x01, 0x65),
        "up": ("sony12", 0x01, 0x74),
        "down": ("sony12", 0x01, 0x75),
        "left": ("sony12", 0x01, 0x34),
        "right": ("sony12", 0x01, 0x33),
    },
    "tcl": {
        "power": ("nec", 0x00, 0x08),
        "vol_up": ("nec", 0x00, 0x1A),
        "vol_down": ("nec", 0x00, 0x1E),
        "mute": ("nec", 0x00, 0x0C),
        "ch_up": ("nec", 0x00, 0x1B),
        "ch_down": ("nec", 0x00, 0x1F),
        "source": ("nec", 0x00, 0x0B),
        "home": ("nec", 0x00, 0x46),
        "back": ("nec", 0x00, 0x45),
        "ok": ("nec", 0x00, 0x0D),
        "up": ("nec", 0x00, 0x40),
        "down": ("nec", 0x00, 0x41),
        "left": ("nec", 0x00, 0x42),
        "right": ("nec", 0x00, 0x43),
    },
    "xiaomi": {
        "power": ("nec", 0x00, 0x40),
        "vol_up": ("nec", 0x00, 0x43),
        "vol_down": ("nec", 0x00, 0x42),
        "mute": ("nec", 0x00, 0x41),
        "ch_up": ("nec", 0x00, 0x44),
        "ch_down": ("nec", 0x00, 0x45),
        "source": ("nec", 0x00, 0x48),
        "home": ("nec", 0x00, 0x47),
        "back": ("nec", 0x00, 0x46),
        "ok": ("nec", 0x00, 0x49),
        "up": ("nec", 0x00, 0x4A),
        "down": ("nec", 0x00, 0x4B),
        "left": ("nec", 0x00, 0x4C),
        "right": ("nec", 0x00, 0x4D),
    },
    "panasonic": {
        "power": ("panasonic_tv", 0x00, 0x3D),
        "vol_up": ("panasonic_tv", 0x00, 0x20),
        "vol_down": ("panasonic_tv", 0x00, 0x21),
        "mute": ("panasonic_tv", 0x00, 0x32),
        "ch_up": ("panasonic_tv", 0x00, 0x34),
        "ch_down": ("panasonic_tv", 0x00, 0x35),
        "source": ("panasonic_tv", 0x00, 0x05),
        "home": ("panasonic_tv", 0x00, 0x56),
        "back": ("panasonic_tv", 0x00, 0xD4),
        "ok": ("panasonic_tv", 0x00, 0x49),
        "up": ("panasonic_tv", 0x00, 0x4A),
        "down": ("panasonic_tv", 0x00, 0x4B),
        "left": ("panasonic_tv", 0x00, 0x4E),
        "right": ("panasonic_tv", 0x00, 0x4F),
    },
}


def encode_tv_command(brand: str, action: str) -> tuple[int, list[int]]:
    b = brand.lower().strip()
    if b not in TV_CODES:
        raise ValueError(f"Chưa hỗ trợ hãng TV '{brand}'.")
    table = TV_CODES[b]
    if action not in table:
        raise ValueError(f"Chưa hỗ trợ phím TV '{action}'.")
    proto, addr, cmd = table[action]
    if proto == "samsung32":
        return encode_samsung32(addr, cmd)
    if proto == "sony12":
        return encode_sony12(addr, cmd)
    if proto == "panasonic_tv":
        return encode_panasonic_tv(addr, cmd)
    return encode_nec(addr, cmd)


# ---------------------------------------------------------------------------
# Air Conditioner Stateful IR Encoders (38kHz, IRremoteESP8266 specs)
# ---------------------------------------------------------------------------


def encode_ac_gree(power: bool, temp: int, mode: str = "cool", fan: str = "auto") -> tuple[int, list[int]]:
    """Gree / Casper YAW1F 38kHz AC protocol."""
    t = max(16, min(30, int(temp)))
    mode_map = {"auto": 0, "cool": 1, "dry": 2, "fan": 3, "heat": 4}
    fan_map = {"auto": 0, "low": 1, "med": 2, "high": 3}
    m = mode_map.get(mode, 1)
    f = fan_map.get(fan, 0)
    b = [0] * 8
    b[0] = (m & 0x07) | ((1 if power else 0) << 3) | ((f & 0x03) << 4)
    b[1] = (t - 16) & 0x0F
    b[2] = 0x20  # light on
    b[3] = 0x50  # fixed Gree nibble
    b[4] = 0x00
    b[5] = 0x20
    b[6] = 0x00
    checksum = (((b[0] & 0x0F) + (b[1] & 0x0F) + (b[2] & 0x0F) + (b[3] & 0x0F)
                 + ((b[4] >> 4) & 0x0F) + ((b[5] >> 4) & 0x0F) + ((b[6] >> 4) & 0x0F) + 10) & 0x0F)
    b[7] = (checksum << 4) & 0xF0

    pat = [9000, 4500]
    for byte in b[:4]:
        for bit in _bits_lsb(byte, 8):
            pat.extend([620, 1600 if bit else 540])
    # 3-bit Gree footer (0, 1, 0) + 20ms gap
    for bit in (0, 1, 0):
        pat.extend([620, 1600 if bit else 540])
    pat.extend([620, 19980])
    for byte in b[4:]:
        for bit in _bits_lsb(byte, 8):
            pat.extend([620, 1600 if bit else 540])
    pat.append(620)
    return 38000, pat


def encode_ac_coolix(power: bool, temp: int, mode: str = "cool", fan: str = "auto") -> tuple[int, list[int]]:
    """Coolix / Midea / Funiki / Comfee 38kHz 24-bit AC protocol."""
    t = max(17, min(30, int(temp)))
    # Coolix gray-code temperature table (17..30°C)
    temp_map = {17: 0x0, 18: 0x1, 19: 0x3, 20: 0x2, 21: 0x6, 22: 0x7, 23: 0x5,
                24: 0x4, 25: 0xC, 26: 0xD, 27: 0x9, 28: 0x8, 29: 0xA, 30: 0xB}
    if not power:
        raw = [0xB2, 0x7B, 0xE0]  # standard Coolix OFF frame
    else:
        fan_map = {"auto": 0xB, "low": 0x9, "med": 0x5, "high": 0x3}
        mode_map = {"cool": 0x0, "dry": 0x1, "auto": 0x2, "heat": 0x3, "fan": 0x1}
        b0 = 0xB2
        b1 = (fan_map.get(fan, 0xB) << 4) | 0x0F
        b2 = (temp_map.get(t, 0xD) << 4) | (mode_map.get(mode, 0x0) << 2)
        raw = [b0, b1, b2]

    def _frame() -> list[int]:
        f = [4700, 4400]
        for byte in raw:
            for val in (byte, (~byte) & 0xFF):
                for bit in _bits_msb(val, 8):
                    f.extend([560, 1680 if bit else 560])
        f.append(560)
        return f

    pat = _frame() + [5200] + _frame()
    return 38000, pat


def encode_ac_daikin(power: bool, temp: int, mode: str = "cool", fan: str = "auto") -> tuple[int, list[int]]:
    """Daikin ARC433 38kHz AC protocol (3 frames with byte-sum checksums)."""
    t = max(16, min(30, int(temp)))
    mode_map = {"auto": 0, "dry": 2, "cool": 3, "heat": 4, "fan": 6}
    fan_map = {"auto": 0xA, "low": 0x3, "med": 0x5, "high": 0x7}
    f1 = [0x11, 0xDA, 0x27, 0x00, 0xC5, 0x00, 0x00, 0xD7]
    f2 = [0x11, 0xDA, 0x27, 0x00, 0x42, 0x00, 0x00, 0x54]
    f3 = [0x11, 0xDA, 0x27, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
          0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0xC1, 0x80, 0x00]
    f3[5] = ((mode_map.get(mode, 3) & 0x07) << 4) | (0x09 if power else 0x08)
    f3[6] = (t * 2) & 0xFF
    f3[8] = (fan_map.get(fan, 0xA) << 4) & 0xF0
    f3[18] = sum(f3[:18]) & 0xFF

    pat: list[int] = [430, 430] * 5 + [25000]
    for idx, frame in enumerate((f1, f2, f3)):
        pat.extend([3480, 1750])
        for byte in frame:
            for bit in _bits_lsb(byte, 8):
                pat.extend([430, 1300 if bit else 430])
        pat.append(430)
        if idx < 2:
            pat.append(35000)
    return 38000, pat


def encode_ac_lg(power: bool, temp: int, mode: str = "cool", fan: str = "auto") -> tuple[int, list[int]]:
    """LG 28-bit 38kHz AC protocol."""
    t = max(18, min(30, int(temp)))
    if not power:
        code = 0x88C0051  # LG AC OFF
    else:
        mode_map = {"cool": 0, "dry": 1, "fan": 2, "auto": 3, "heat": 4}
        fan_map = {"low": 0, "med": 2, "high": 4, "auto": 5}
        m = mode_map.get(mode, 0)
        f = fan_map.get(fan, 5)
        t_nib = (t - 15) & 0x0F
        # 0x88 0 <mode> <temp> <fan> <checksum>
        nibs = [0x8, 0x8, 0x0, m, t_nib, f]
        chk = sum(nibs[2:]) & 0x0F
        code = 0
        for n in nibs + [chk]:
            code = (code << 4) | n
    pat = [8400, 4200]
    for bit in _bits_msb(code, 28):
        pat.extend([550, 1600 if bit else 550])
    pat.append(550)
    return 38000, pat


def encode_ac_panasonic(power: bool, temp: int, mode: str = "cool", fan: str = "auto") -> tuple[int, list[int]]:
    """Panasonic Kaseikyo 38kHz AC protocol (2 frames)."""
    t = max(16, min(30, int(temp)))
    mode_map = {"auto": 0, "dry": 2, "cool": 3, "heat": 4, "fan": 6}
    fan_map = {"low": 3, "med": 5, "high": 7, "auto": 10}
    f1 = [0x02, 0x20, 0xE0, 0x04, 0x00, 0x00, 0x00, 0x06]
    f2 = [0x02, 0x20, 0xE0, 0x04, 0x00, 0x00, 0x00, 0x80, 0x00, 0x00,
          0x00, 0x0E, 0xE0, 0x00, 0x00, 0x81, 0x00, 0x00, 0x00]
    f2[5] = ((mode_map.get(mode, 3) & 0x07) << 4) | (0x09 if power else 0x08)
    f2[6] = (t * 2) & 0xFF
    f2[8] = ((fan_map.get(fan, 10) & 0x0F) << 4) | 0x0F
    f2[18] = sum(f2[:18]) & 0xFF

    pat: list[int] = []
    for idx, frame in enumerate((f1, f2)):
        pat.extend([3500, 1750])
        for byte in frame:
            for bit in _bits_lsb(byte, 8):
                pat.extend([435, 1300 if bit else 435])
        pat.append(435)
        if idx == 0:
            pat.append(10000)
    return 38000, pat


def encode_ac_command(brand: str, power: bool, temp: int, mode: str = "cool", fan: str = "auto") -> tuple[int, list[int]]:
    b = brand.lower().strip()
    if b in ("gree", "casper"):
        return encode_ac_gree(power, temp, mode, fan)
    if b in ("midea", "funiki", "coolix"):
        return encode_ac_coolix(power, temp, mode, fan)
    if b == "daikin":
        return encode_ac_daikin(power, temp, mode, fan)
    if b == "lg":
        return encode_ac_lg(power, temp, mode, fan)
    if b == "panasonic":
        return encode_ac_panasonic(power, temp, mode, fan)
    if b == "samsung":
        # Samsung AC fallback via Coolix/NEC-compatible power/temp frame
        return encode_ac_coolix(power, temp, mode, fan)
    raise ValueError(f"Chưa hỗ trợ hãng điều hòa '{brand}'.")


def transmit_ir(freq: int, pattern: list[int], runner=run_ir_cmd) -> tuple[bool, str]:
    pat_str = ",".join(str(max(100, int(x))) for x in pattern)
    rc, out = runner(["termux-infrared-transmit", "-f", str(int(freq)), pat_str], timeout=5)
    if rc != 0:
        return False, out or "Lỗi phát tín hiệu hồng ngoại IR"
    return True, "OK"


# ---------------------------------------------------------------------------
# High-level MCP / HTTP Entrypoint
# ---------------------------------------------------------------------------

TV_ACTION_ALIASES = {
    "power": "power", "on": "power", "off": "power", "toggle": "power", "bật": "power", "tắt": "power",
    "vol_up": "vol_up", "volume_up": "vol_up", "up_vol": "vol_up", "tăng tiếng": "vol_up",
    "vol_down": "vol_down", "volume_down": "vol_down", "down_vol": "vol_down", "giảm tiếng": "vol_down",
    "mute": "mute", "tắt tiếng": "mute",
    "ch_up": "ch_up", "channel_up": "ch_up", "kênh sau": "ch_up",
    "ch_down": "ch_down", "channel_down": "ch_down", "kênh trước": "ch_down",
    "source": "source", "input": "source", "hdmi": "source",
    "home": "home", "back": "back", "ok": "ok", "enter": "ok",
    "up": "up", "down": "down", "left": "left", "right": "right",
}

TV_LABELS_VI = {
    "power": "bật/tắt nguồn", "vol_up": "tăng âm lượng", "vol_down": "giảm âm lượng",
    "mute": "tắt/bật tiếng", "ch_up": "chuyển kênh tiếp", "ch_down": "lùi kênh trước",
    "source": "đổi cổng vào (Source/HDMI)", "home": "về màn hình chính", "back": "quay lại",
    "ok": "chọn OK", "up": "lên", "down": "xuống", "left": "trái", "right": "phải",
}

MODE_LABELS_VI = {"cool": "Làm lạnh", "dry": "Hút ẩm", "fan": "Quạt gió", "auto": "Tự động", "heat": "Sưởi ấm"}


def get_ir_status(runner=run_ir_cmd) -> dict[str, Any]:
    prefs = load_ir_prefs()
    rc, out = runner(["termux-infrared-frequencies"], timeout=3)
    has_ir = rc == 0 and "38000" in out
    return {
        "ok": True,
        "has_ir": has_ir,
        "tv_brand": prefs["tv_brand"],
        "ac_brand": prefs["ac_brand"],
        "ac_power": bool(prefs.get("ac_power", False)),
        "ac_temp": int(prefs.get("ac_temp", 26)),
        "ac_mode": str(prefs.get("ac_mode", "cool")),
        "ac_fan": str(prefs.get("ac_fan", "auto")),
        "tv_brands": list(TV_BRANDS),
        "ac_brands": list(AC_BRANDS),
    }


def ir_control(arguments: dict[str, Any], runner=run_ir_cmd) -> dict[str, Any]:
    prefs = load_ir_prefs()
    device = str(arguments.get("device") or "").strip().lower()
    action = str(arguments.get("action") or "").strip().lower()
    brand = str(arguments.get("brand") or "").strip().lower()

    if action == "list_brands":
        msg = f"Hãng TV hỗ trợ: {', '.join(b.upper() for b in TV_BRANDS)}. Hãng điều hòa: {', '.join(b.title() for b in AC_BRANDS)}."
        return {"ok": True, "message": msg, "prefs": prefs}

    if action == "set_brand":
        if device in ("tv", "tivi") and brand in TV_BRANDS:
            prefs["tv_brand"] = brand
            save_ir_prefs(prefs)
            return {"ok": True, "message": f"Đã đặt hãng TV mặc định là {brand.upper()}.", "prefs": prefs}
        if device in ("ac", "aircon", "điều hòa", "dieu hoa", "máy lạnh") and brand in AC_BRANDS:
            prefs["ac_brand"] = brand
            save_ir_prefs(prefs)
            return {"ok": True, "message": f"Đã đặt hãng điều hòa mặc định là {brand.title()}.", "prefs": prefs}
        return {"ok": False, "message": f"Hãng '{brand}' chưa được hỗ trợ cho thiết bị '{device}'."}

    # Auto-detect device if omitted
    if not device:
        if action in ("set", "temp_up", "temp_down") or arguments.get("temp") is not None or brand in AC_BRANDS and brand not in TV_BRANDS:
            device = "ac"
        else:
            device = "tv"

    if device in ("tv", "tivi"):
        b = brand if brand in TV_BRANDS else prefs["tv_brand"]
        if brand in TV_BRANDS and brand != prefs["tv_brand"]:
            prefs["tv_brand"] = brand
            save_ir_prefs(prefs)
        act_key = TV_ACTION_ALIASES.get(action, action)
        try:
            freq, pat = encode_tv_command(b, act_key)
        except ValueError as exc:
            return {"ok": False, "message": str(exc)}
        repeat = max(1, min(5, int(arguments.get("repeat") or 1)))
        for _ in range(repeat):
            ok, err = transmit_ir(freq, pat, runner=runner)
            if not ok:
                return {"ok": False, "message": f"Không phát được tín hiệu hồng ngoại IR tới TV: {err}"}
        lbl = TV_LABELS_VI.get(act_key, act_key)
        return {"ok": True, "message": f"Đã phát lệnh IR {lbl} cho TV {b.upper()} (nhớ hướng đầu máy Mi 10S về phía TV).", "prefs": prefs}

    if device in ("ac", "aircon", "điều hòa", "dieu hoa", "máy lạnh"):
        b = brand if brand in AC_BRANDS else prefs["ac_brand"]
        if brand in AC_BRANDS:
            prefs["ac_brand"] = brand

        cur_temp = int(prefs.get("ac_temp", 26))
        cur_mode = str(prefs.get("ac_mode", "cool"))
        cur_fan = str(prefs.get("ac_fan", "auto"))

        if action in ("off", "tắt"):
            power = False
        elif action == "temp_up":
            power = True
            cur_temp = min(30, cur_temp + 1)
        elif action == "temp_down":
            power = True
            cur_temp = max(16, cur_temp - 1)
        else:
            power = True

        if arguments.get("temp") is not None and str(arguments.get("temp")).strip() != "":
            try:
                cur_temp = max(16, min(30, int(float(arguments["temp"]))))
            except Exception:
                pass
        if arguments.get("mode"):
            m_in = str(arguments["mode"]).strip().lower()
            m_alias = {"lạnh": "cool", "cool": "cool", "hút ẩm": "dry", "dry": "dry", "quạt": "fan", "fan": "fan", "tự động": "auto", "auto": "auto", "sưởi": "heat", "heat": "heat"}
            if m_in in m_alias:
                cur_mode = m_alias[m_in]
        if arguments.get("fan"):
            f_in = str(arguments["fan"]).strip().lower()
            if f_in in ("auto", "low", "med", "high"):
                cur_fan = f_in

        try:
            freq, pat = encode_ac_command(b, power=power, temp=cur_temp, mode=cur_mode, fan=cur_fan)
        except ValueError as exc:
            return {"ok": False, "message": str(exc)}
        ok, err = transmit_ir(freq, pat, runner=runner)
        if not ok:
            return {"ok": False, "message": f"Không phát được tín hiệu hồng ngoại IR tới điều hòa: {err}"}

        prefs.update({"ac_power": power, "ac_temp": cur_temp, "ac_mode": cur_mode, "ac_fan": cur_fan})
        save_ir_prefs(prefs)
        if not power:
            return {"ok": True, "message": f"Đã phát lệnh IR tắt điều hòa {b.title()}.", "prefs": prefs}
        mode_vi = MODE_LABELS_VI.get(cur_mode, cur_mode)
        return {
            "ok": True,
            "message": f"Đã phát lệnh IR bật điều hòa {b.title()} {cur_temp}°C (chế độ {mode_vi}, quạt {cur_fan}).",
            "prefs": prefs,
        }

    return {"ok": False, "message": "Thiết bị IR không hợp lệ. Chọn 'tv' hoặc 'ac' (điều hòa)."}
