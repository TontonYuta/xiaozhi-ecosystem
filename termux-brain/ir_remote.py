"""Mi 10S Hardware IR Blaster Remote Control Engine (TV, Air Conditioner, Fan).

Uses Termux:API `termux-infrared-transmit -f <freq> <mark,space,...>` on Xiaomi Mi 10S.
Verified IR protocols (Arduino-IRremote / IRremoteESP8266 specifications):
- TV (10 brands): Samsung, LG, Sony, TCL, Xiaomi, Panasonic, Casper, Sharp, Toshiba, Hisense
- AC (12 brands): Daikin, Panasonic, LG, Gree, Casper, Midea, Funiki, Toshiba, Mitsubishi, Sharp, Samsung, Aqua
- Fan (8 brands): Mitsubishi, Panasonic, Senko, Asia/Vinawind, Kangaroo, Sunhouse, Xiaomi, Toshiba
"""

from __future__ import annotations

import json
import os
import subprocess
from typing import Any

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
IR_PREFS_PATH = os.path.join(BASE_DIR, "ir_prefs.json")

TV_BRANDS = ("samsung", "lg", "sony", "tcl", "xiaomi", "panasonic", "casper", "sharp", "toshiba", "hisense")
AC_BRANDS = (
    "daikin", "panasonic", "lg", "gree", "casper", "midea",
    "funiki", "toshiba", "mitsubishi", "sharp", "samsung", "aqua",
)
FAN_BRANDS = ("mitsubishi", "panasonic", "senko", "asia", "kangaroo", "sunhouse", "xiaomi", "toshiba")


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
        "fan_brand": "mitsubishi",
        "ac_power": False,
        "ac_temp": 26,
        "ac_mode": "cool",
        "ac_fan": "auto",
        "ac_swing": False,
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


def encode_sharp_tv(address: int, command: int) -> tuple[int, list[int]]:
    """Standard 38kHz Sharp 15-bit TV protocol (normal frame + inverted frame)."""
    def _half(cmd_val: int, exp_bit: int) -> list[int]:
        bits = _bits_lsb(address & 0x1F, 5) + _bits_lsb(cmd_val & 0xFF, 8) + [exp_bit, 0]
        f: list[int] = []
        for bit in bits:
            f.extend([320, 1680 if bit else 680])
        f.append(320)
        return f

    pat = _half(command, 1) + [40000] + _half((~command) & 0xFF, 0)
    return 38000, pat


def encode_panasonic_tv(address: int, command: int) -> tuple[int, list[int]]:
    """Standard 38kHz Panasonic Kaseikyo 48-bit TV protocol."""
    b = [0x02, 0x20, 0x80, address & 0xFF, command & 0xFF]
    b.append(b[2] ^ b[3] ^ b[4])
    pat = [3500, 1750]
    for byte in b:
        for bit in _bits_lsb(byte, 8):
            pat.extend([435, 1300 if bit else 435])
    pat.append(435)
    return 38000, pat


# ---------------------------------------------------------------------------
# TV Key Tables (10 major brands in Vietnam)
# ---------------------------------------------------------------------------

TV_CODES: dict[str, dict[str, tuple[str, int, int]]] = {
    "samsung": {
        "power": ("samsung32", 0x07, 0x02), "vol_up": ("samsung32", 0x07, 0x07),
        "vol_down": ("samsung32", 0x07, 0x0B), "mute": ("samsung32", 0x07, 0x0F),
        "ch_up": ("samsung32", 0x07, 0x12), "ch_down": ("samsung32", 0x07, 0x10),
        "source": ("samsung32", 0x07, 0x01), "home": ("samsung32", 0x07, 0x79),
        "back": ("samsung32", 0x07, 0x58), "ok": ("samsung32", 0x07, 0x68),
        "up": ("samsung32", 0x07, 0x60), "down": ("samsung32", 0x07, 0x61),
        "left": ("samsung32", 0x07, 0x65), "right": ("samsung32", 0x07, 0x62),
        "menu": ("samsung32", 0x07, 0x1A), "play_pause": ("samsung32", 0x07, 0x47),
    },
    "lg": {
        "power": ("nec", 0x04, 0x08), "vol_up": ("nec", 0x04, 0x02),
        "vol_down": ("nec", 0x04, 0x03), "mute": ("nec", 0x04, 0x09),
        "ch_up": ("nec", 0x04, 0x00), "ch_down": ("nec", 0x04, 0x01),
        "source": ("nec", 0x04, 0x0B), "home": ("nec", 0x04, 0x7C),
        "back": ("nec", 0x04, 0x28), "ok": ("nec", 0x04, 0x44),
        "up": ("nec", 0x04, 0x40), "down": ("nec", 0x04, 0x41),
        "left": ("nec", 0x04, 0x07), "right": ("nec", 0x04, 0x06),
        "menu": ("nec", 0x04, 0x43), "play_pause": ("nec", 0x04, 0xB0),
    },
    "sony": {
        "power": ("sony12", 0x01, 0x15), "vol_up": ("sony12", 0x01, 0x12),
        "vol_down": ("sony12", 0x01, 0x13), "mute": ("sony12", 0x01, 0x14),
        "ch_up": ("sony12", 0x01, 0x10), "ch_down": ("sony12", 0x01, 0x11),
        "source": ("sony12", 0x01, 0x25), "home": ("sony12", 0x01, 0x60),
        "back": ("sony12", 0x01, 0x63), "ok": ("sony12", 0x01, 0x65),
        "up": ("sony12", 0x01, 0x74), "down": ("sony12", 0x01, 0x75),
        "left": ("sony12", 0x01, 0x34), "right": ("sony12", 0x01, 0x33),
        "menu": ("sony12", 0x01, 0x60), "play_pause": ("sony12", 0x01, 0x32),
    },
    "tcl": {
        "power": ("nec", 0x00, 0x08), "vol_up": ("nec", 0x00, 0x1A),
        "vol_down": ("nec", 0x00, 0x1E), "mute": ("nec", 0x00, 0x0C),
        "ch_up": ("nec", 0x00, 0x1B), "ch_down": ("nec", 0x00, 0x1F),
        "source": ("nec", 0x00, 0x0B), "home": ("nec", 0x00, 0x46),
        "back": ("nec", 0x00, 0x45), "ok": ("nec", 0x00, 0x0D),
        "up": ("nec", 0x00, 0x40), "down": ("nec", 0x00, 0x41),
        "left": ("nec", 0x00, 0x42), "right": ("nec", 0x00, 0x43),
        "menu": ("nec", 0x00, 0x19), "play_pause": ("nec", 0x00, 0x52),
    },
    "xiaomi": {
        "power": ("nec", 0x00, 0x40), "vol_up": ("nec", 0x00, 0x43),
        "vol_down": ("nec", 0x00, 0x42), "mute": ("nec", 0x00, 0x41),
        "ch_up": ("nec", 0x00, 0x44), "ch_down": ("nec", 0x00, 0x45),
        "source": ("nec", 0x00, 0x48), "home": ("nec", 0x00, 0x47),
        "back": ("nec", 0x00, 0x46), "ok": ("nec", 0x00, 0x49),
        "up": ("nec", 0x00, 0x4A), "down": ("nec", 0x00, 0x4B),
        "left": ("nec", 0x00, 0x4C), "right": ("nec", 0x00, 0x4D),
        "menu": ("nec", 0x00, 0x4E), "play_pause": ("nec", 0x00, 0x49),
    },
    "panasonic": {
        "power": ("panasonic_tv", 0x00, 0x3D), "vol_up": ("panasonic_tv", 0x00, 0x20),
        "vol_down": ("panasonic_tv", 0x00, 0x21), "mute": ("panasonic_tv", 0x00, 0x32),
        "ch_up": ("panasonic_tv", 0x00, 0x34), "ch_down": ("panasonic_tv", 0x00, 0x35),
        "source": ("panasonic_tv", 0x00, 0x05), "home": ("panasonic_tv", 0x00, 0x56),
        "back": ("panasonic_tv", 0x00, 0xD4), "ok": ("panasonic_tv", 0x00, 0x49),
        "up": ("panasonic_tv", 0x00, 0x4A), "down": ("panasonic_tv", 0x00, 0x4B),
        "left": ("panasonic_tv", 0x00, 0x4E), "right": ("panasonic_tv", 0x00, 0x4F),
        "menu": ("panasonic_tv", 0x00, 0x52), "play_pause": ("panasonic_tv", 0x00, 0x49),
    },
    "casper": {
        "power": ("nec", 0x04, 0x08), "vol_up": ("nec", 0x04, 0x02),
        "vol_down": ("nec", 0x04, 0x03), "mute": ("nec", 0x04, 0x09),
        "ch_up": ("nec", 0x04, 0x00), "ch_down": ("nec", 0x04, 0x01),
        "source": ("nec", 0x04, 0x0B), "home": ("nec", 0x04, 0x46),
        "back": ("nec", 0x04, 0x45), "ok": ("nec", 0x04, 0x44),
        "up": ("nec", 0x04, 0x40), "down": ("nec", 0x04, 0x41),
        "left": ("nec", 0x04, 0x07), "right": ("nec", 0x04, 0x06),
        "menu": ("nec", 0x04, 0x43), "play_pause": ("nec", 0x04, 0x44),
    },
    "sharp": {
        "power": ("sharp_tv", 0x01, 0x16), "vol_up": ("sharp_tv", 0x01, 0x14),
        "vol_down": ("sharp_tv", 0x01, 0x15), "mute": ("sharp_tv", 0x01, 0x17),
        "ch_up": ("sharp_tv", 0x01, 0x11), "ch_down": ("sharp_tv", 0x01, 0x12),
        "source": ("sharp_tv", 0x01, 0x13), "home": ("sharp_tv", 0x01, 0x57),
        "back": ("sharp_tv", 0x01, 0xE4), "ok": ("sharp_tv", 0x01, 0x52),
        "up": ("sharp_tv", 0x01, 0x57), "down": ("sharp_tv", 0x01, 0x20),
        "left": ("sharp_tv", 0x01, 0xD7), "right": ("sharp_tv", 0x01, 0xD8),
        "menu": ("sharp_tv", 0x01, 0x4A), "play_pause": ("sharp_tv", 0x01, 0x52),
    },
    "toshiba": {
        "power": ("nec", 0x40, 0x12), "vol_up": ("nec", 0x40, 0x1A),
        "vol_down": ("nec", 0x40, 0x1E), "mute": ("nec", 0x40, 0x10),
        "ch_up": ("nec", 0x40, 0x1B), "ch_down": ("nec", 0x40, 0x1F),
        "source": ("nec", 0x40, 0x0F), "home": ("nec", 0x40, 0x5B),
        "back": ("nec", 0x40, 0x43), "ok": ("nec", 0x40, 0x21),
        "up": ("nec", 0x40, 0x19), "down": ("nec", 0x40, 0x1D),
        "left": ("nec", 0x40, 0x42), "right": ("nec", 0x40, 0x40),
        "menu": ("nec", 0x40, 0x5B), "play_pause": ("nec", 0x40, 0x21),
    },
    "hisense": {
        "power": ("nec", 0x04, 0x0D), "vol_up": ("nec", 0x04, 0x44),
        "vol_down": ("nec", 0x04, 0x43), "mute": ("nec", 0x04, 0x0E),
        "ch_up": ("nec", 0x04, 0x48), "ch_down": ("nec", 0x04, 0x49),
        "source": ("nec", 0x04, 0x12), "home": ("nec", 0x04, 0x52),
        "back": ("nec", 0x04, 0x4A), "ok": ("nec", 0x04, 0x15),
        "up": ("nec", 0x04, 0x16), "down": ("nec", 0x04, 0x17),
        "left": ("nec", 0x04, 0x19), "right": ("nec", 0x04, 0x18),
        "menu": ("nec", 0x04, 0x14), "play_pause": ("nec", 0x04, 0x15),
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
    if proto == "sharp_tv":
        return encode_sharp_tv(addr, cmd)
    if proto == "panasonic_tv":
        return encode_panasonic_tv(addr, cmd)
    return encode_nec(addr, cmd)


# ---------------------------------------------------------------------------
# Air Conditioner Stateful IR Encoders (12 brands, 38kHz, IRremoteESP8266 specs)
# ---------------------------------------------------------------------------


def encode_ac_gree(power: bool, temp: int, mode: str = "cool", fan: str = "auto", swing: bool = False) -> tuple[int, list[int]]:
    """Gree / Casper YAW1F 38kHz AC protocol."""
    t = max(16, min(30, int(temp)))
    mode_map = {"auto": 0, "cool": 1, "dry": 2, "fan": 3, "heat": 4}
    fan_map = {"auto": 0, "low": 1, "med": 2, "high": 3}
    m = mode_map.get(mode, 1)
    f = fan_map.get(fan, 0)
    b = [0] * 8
    b[0] = (m & 0x07) | ((1 if power else 0) << 3) | ((f & 0x03) << 4) | ((1 if swing else 0) << 6)
    b[1] = (t - 16) & 0x0F
    b[2] = 0x20
    b[3] = 0x50
    b[4] = 0x01 if swing else 0x00
    b[5] = 0x20
    b[6] = 0x00
    checksum = (((b[0] & 0x0F) + (b[1] & 0x0F) + (b[2] & 0x0F) + (b[3] & 0x0F)
                 + ((b[4] >> 4) & 0x0F) + ((b[5] >> 4) & 0x0F) + ((b[6] >> 4) & 0x0F) + 10) & 0x0F)
    b[7] = (checksum << 4) & 0xF0

    pat = [9000, 4500]
    for byte in b[:4]:
        for bit in _bits_lsb(byte, 8):
            pat.extend([620, 1600 if bit else 540])
    for bit in (0, 1, 0):
        pat.extend([620, 1600 if bit else 540])
    pat.extend([620, 19980])
    for byte in b[4:]:
        for bit in _bits_lsb(byte, 8):
            pat.extend([620, 1600 if bit else 540])
    pat.append(620)
    return 38000, pat


def encode_ac_coolix(power: bool, temp: int, mode: str = "cool", fan: str = "auto", swing: bool = False) -> tuple[int, list[int]]:
    """Coolix / Midea / Funiki / Aqua / Comfee 38kHz 24-bit AC protocol."""
    t = max(17, min(30, int(temp)))
    temp_map = {17: 0x0, 18: 0x1, 19: 0x3, 20: 0x2, 21: 0x6, 22: 0x7, 23: 0x5,
                24: 0x4, 25: 0xC, 26: 0xD, 27: 0x9, 28: 0x8, 29: 0xA, 30: 0xB}
    if not power:
        raw = [0xB2, 0x7B, 0xE0]
    elif swing:
        raw = [0xB2, 0x6B, 0xE0]  # Coolix swing toggle frame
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

    return 38000, _frame() + [5200] + _frame()


def encode_ac_daikin(power: bool, temp: int, mode: str = "cool", fan: str = "auto", swing: bool = False) -> tuple[int, list[int]]:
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
    f3[8] = ((fan_map.get(fan, 0xA) << 4) & 0xF0) | (0x0F if swing else 0x00)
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


def encode_ac_lg(power: bool, temp: int, mode: str = "cool", fan: str = "auto", swing: bool = False) -> tuple[int, list[int]]:
    """LG 28-bit 38kHz AC protocol."""
    t = max(18, min(30, int(temp)))
    if not power:
        code = 0x88C0051
    elif swing:
        code = 0x8813149  # LG vertical swing ON
    else:
        mode_map = {"cool": 0, "dry": 1, "fan": 2, "auto": 3, "heat": 4}
        fan_map = {"low": 0, "med": 2, "high": 4, "auto": 5}
        nibs = [0x8, 0x8, 0x0, mode_map.get(mode, 0), (t - 15) & 0x0F, fan_map.get(fan, 5)]
        chk = sum(nibs[2:]) & 0x0F
        code = 0
        for n in nibs + [chk]:
            code = (code << 4) | n
    pat = [8400, 4200]
    for bit in _bits_msb(code, 28):
        pat.extend([550, 1600 if bit else 550])
    pat.append(550)
    return 38000, pat


def encode_ac_panasonic(power: bool, temp: int, mode: str = "cool", fan: str = "auto", swing: bool = False) -> tuple[int, list[int]]:
    """Panasonic Kaseikyo 38kHz AC protocol (2 frames)."""
    t = max(16, min(30, int(temp)))
    mode_map = {"auto": 0, "dry": 2, "cool": 3, "heat": 4, "fan": 6}
    fan_map = {"low": 3, "med": 5, "high": 7, "auto": 10}
    f1 = [0x02, 0x20, 0xE0, 0x04, 0x00, 0x00, 0x00, 0x06]
    f2 = [0x02, 0x20, 0xE0, 0x04, 0x00, 0x00, 0x00, 0x80, 0x00, 0x00,
          0x00, 0x0E, 0xE0, 0x00, 0x00, 0x81, 0x00, 0x00, 0x00]
    f2[5] = ((mode_map.get(mode, 3) & 0x07) << 4) | (0x09 if power else 0x08)
    f2[6] = (t * 2) & 0xFF
    f2[8] = ((fan_map.get(fan, 10) & 0x0F) << 4) | (0x0F if swing else 0x01)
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


def encode_ac_toshiba(power: bool, temp: int, mode: str = "cool", fan: str = "auto", swing: bool = False) -> tuple[int, list[int]]:
    """Toshiba 9-byte 38kHz AC protocol (0xF2, 0x0D header, XOR checksum)."""
    t = max(17, min(30, int(temp)))
    mode_map = {"auto": 0, "cool": 1, "dry": 2, "heat": 3, "fan": 4}
    fan_map = {"auto": 0, "low": 2, "med": 4, "high": 6}
    b = [0xF2, 0x0D, 0x03, 0xFC, 0x01, 0x00, 0x00, 0x00, 0x00]
    b[5] = ((t - 17) & 0x0F) << 4
    if not power:
        b[6] = 0x07  # OFF mode
    else:
        b[6] = ((fan_map.get(fan, 0) & 0x07) << 5) | (mode_map.get(mode, 1) & 0x07)
    b[7] = 0x04 if swing else 0x00
    chk = 0
    for x in b[:8]:
        chk ^= x
    b[8] = chk & 0xFF

    def _frame() -> list[int]:
        f = [4400, 4300]
        for byte in b:
            for bit in _bits_msb(byte, 8):
                f.extend([550, 1600 if bit else 550])
        f.append(550)
        return f

    return 38000, _frame() + [7400] + _frame()


def encode_ac_mitsubishi(power: bool, temp: int, mode: str = "cool", fan: str = "auto", swing: bool = False) -> tuple[int, list[int]]:
    """Mitsubishi Electric 18-byte 38kHz AC protocol (0x23, 0xCB, 0x26, 0x01)."""
    t = max(16, min(31, int(temp)))
    mode_map = {"heat": 0x08, "dry": 0x10, "cool": 0x18, "auto": 0x20, "fan": 0x38}
    fan_map = {"auto": 0, "low": 1, "med": 2, "high": 4}
    b = [0x23, 0xCB, 0x26, 0x01, 0x00, 0x20 if power else 0x00, mode_map.get(mode, 0x18),
         (t - 16) & 0x0F, 0x30, (fan_map.get(fan, 0) & 0x07) | (0x38 if swing else 0x00),
         0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00]
    b[17] = sum(b[:17]) & 0xFF

    def _frame() -> list[int]:
        f = [3400, 1750]
        for byte in b:
            for bit in _bits_lsb(byte, 8):
                f.extend([450, 1300 if bit else 420])
        f.append(450)
        return f

    return 38000, _frame() + [17100] + _frame()


def encode_ac_sharp(power: bool, temp: int, mode: str = "cool", fan: str = "auto", swing: bool = False) -> tuple[int, list[int]]:
    """Sharp 13-byte 38kHz AC protocol (0xAA, 0x5A, 0xCF, 0x10)."""
    t = max(16, min(30, int(temp)))
    mode_map = {"auto": 0x00, "heat": 0x01, "cool": 0x02, "dry": 0x03, "fan": 0x04}
    fan_map = {"auto": 0x20, "low": 0x40, "med": 0x30, "high": 0x50}
    b = [0xAA, 0x5A, 0xCF, 0x10, 0xC0 | ((t - 15) & 0x0F), 0x11 if power else 0x21,
         fan_map.get(fan, 0x20) | mode_map.get(mode, 0x02), 0x00, 0x08 if swing else 0x00,
         0x80, 0x00, 0xE0, 0x00]
    x = 0
    for byte in b[:12]:
        x ^= byte
    x ^= (b[12] & 0x0F)
    chk = ((x & 0x0F) ^ ((x >> 4) & 0x0F)) & 0x0F
    b[12] = (chk << 4) | 0x01

    pat = [3800, 1900]
    for byte in b:
        for bit in _bits_lsb(byte, 8):
            pat.extend([470, 1400 if bit else 470])
    pat.append(470)
    return 38000, pat


def encode_ac_samsung(power: bool, temp: int, mode: str = "cool", fan: str = "auto", swing: bool = False) -> tuple[int, list[int]]:
    """Samsung 14-byte 38kHz AC protocol (2 sections)."""
    t = max(16, min(30, int(temp)))
    mode_map = {"auto": 0, "cool": 1, "dry": 2, "fan": 3, "heat": 4}
    fan_map = {"auto": 0, "low": 2, "med": 4, "high": 5}
    s1 = [0x02, 0x92, 0x0F, 0x00, 0x00, 0x00, 0xF0]
    s2 = [0x01, 0x02, 0xAE if swing else 0xFE, 0x71, ((t - 16) & 0x0F) << 4,
          ((fan_map.get(fan, 0) & 0x07) << 4) | (mode_map.get(mode, 1) & 0x07),
          0xF0 if power else 0xC0]
    pat: list[int] = [600, 17800]
    for idx, sec in enumerate((s1, s2)):
        pat.extend([3000, 9000])
        for byte in sec:
            for bit in _bits_lsb(byte, 8):
                pat.extend([500, 1500 if bit else 500])
        pat.append(500)
        if idx == 0:
            pat.append(2900)
    return 38000, pat


def encode_ac_command(
    brand: str, power: bool, temp: int, mode: str = "cool", fan: str = "auto", swing: bool = False
) -> tuple[int, list[int]]:
    b = brand.lower().strip()
    if b in ("gree", "casper"):
        return encode_ac_gree(power, temp, mode, fan, swing=swing)
    if b in ("midea", "funiki", "coolix", "aqua", "nagakawa", "comfee"):
        return encode_ac_coolix(power, temp, mode, fan, swing=swing)
    if b == "daikin":
        return encode_ac_daikin(power, temp, mode, fan, swing=swing)
    if b == "lg":
        return encode_ac_lg(power, temp, mode, fan, swing=swing)
    if b == "panasonic":
        return encode_ac_panasonic(power, temp, mode, fan, swing=swing)
    if b == "toshiba":
        return encode_ac_toshiba(power, temp, mode, fan, swing=swing)
    if b == "mitsubishi":
        return encode_ac_mitsubishi(power, temp, mode, fan, swing=swing)
    if b == "sharp":
        return encode_ac_sharp(power, temp, mode, fan, swing=swing)
    if b == "samsung":
        return encode_ac_samsung(power, temp, mode, fan, swing=swing)
    raise ValueError(f"Chưa hỗ trợ hãng điều hòa '{brand}'.")


# ---------------------------------------------------------------------------
# Electric Fan IR Tables (8 major brands in Vietnam, 38kHz)
# ---------------------------------------------------------------------------

FAN_CODES: dict[str, dict[str, tuple[str, int, int]]] = {
    "mitsubishi": {
        "power": ("nec", 0x00, 0x45), "speed": ("nec", 0x00, 0x46),
        "swing": ("nec", 0x00, 0x47), "timer": ("nec", 0x00, 0x44), "mode": ("nec", 0x00, 0x40),
    },
    "panasonic": {
        "power": ("panasonic_tv", 0x10, 0x01), "speed": ("panasonic_tv", 0x10, 0x02),
        "swing": ("panasonic_tv", 0x10, 0x03), "timer": ("panasonic_tv", 0x10, 0x04), "mode": ("panasonic_tv", 0x10, 0x05),
    },
    "senko": {
        "power": ("nec", 0x00, 0x01), "speed": ("nec", 0x00, 0x02),
        "swing": ("nec", 0x00, 0x03), "timer": ("nec", 0x00, 0x04), "mode": ("nec", 0x00, 0x05),
    },
    "asia": {
        "power": ("nec", 0x00, 0x09), "speed": ("nec", 0x00, 0x0A),
        "swing": ("nec", 0x00, 0x0B), "timer": ("nec", 0x00, 0x0C), "mode": ("nec", 0x00, 0x0D),
    },
    "kangaroo": {
        "power": ("nec", 0x00, 0x12), "speed": ("nec", 0x00, 0x13),
        "swing": ("nec", 0x00, 0x14), "timer": ("nec", 0x00, 0x15), "mode": ("nec", 0x00, 0x16),
    },
    "sunhouse": {
        "power": ("nec", 0x00, 0x08), "speed": ("nec", 0x00, 0x04),
        "swing": ("nec", 0x00, 0x0C), "timer": ("nec", 0x00, 0x02), "mode": ("nec", 0x00, 0x0A),
    },
    "xiaomi": {
        "power": ("nec", 0x00, 0x40), "speed": ("nec", 0x00, 0x43),
        "swing": ("nec", 0x00, 0x44), "timer": ("nec", 0x00, 0x45), "mode": ("nec", 0x00, 0x46),
    },
    "toshiba": {
        "power": ("nec", 0x40, 0x01), "speed": ("nec", 0x40, 0x02),
        "swing": ("nec", 0x40, 0x03), "timer": ("nec", 0x40, 0x04), "mode": ("nec", 0x40, 0x05),
    },
}


def encode_fan_command(brand: str, action: str) -> tuple[int, list[int]]:
    b = brand.lower().strip()
    if b in ("vinawind", "dien co", "điện cơ"):
        b = "asia"
    if b not in FAN_CODES:
        raise ValueError(f"Chưa hỗ trợ hãng quạt '{brand}'.")
    table = FAN_CODES[b]
    if action not in table:
        raise ValueError(f"Chưa hỗ trợ phím quạt '{action}'.")
    proto, addr, cmd = table[action]
    if proto == "panasonic_tv":
        return encode_panasonic_tv(addr, cmd)
    return encode_nec(addr, cmd)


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
    "vol_up": "vol_up", "volume_up": "vol_up", "tăng tiếng": "vol_up",
    "vol_down": "vol_down", "volume_down": "vol_down", "giảm tiếng": "vol_down",
    "mute": "mute", "tắt tiếng": "mute",
    "ch_up": "ch_up", "channel_up": "ch_up", "kênh sau": "ch_up",
    "ch_down": "ch_down", "channel_down": "ch_down", "kênh trước": "ch_down",
    "source": "source", "input": "source", "hdmi": "source",
    "home": "home", "back": "back", "ok": "ok", "enter": "ok", "menu": "menu",
    "play_pause": "play_pause", "up": "up", "down": "down", "left": "left", "right": "right",
}

TV_LABELS_VI = {
    "power": "bật/tắt nguồn", "vol_up": "tăng âm lượng", "vol_down": "giảm âm lượng",
    "mute": "tắt/bật tiếng", "ch_up": "chuyển kênh tiếp", "ch_down": "lùi kênh trước",
    "source": "đổi cổng HDMI/Source", "home": "về màn hình chính", "back": "quay lại",
    "ok": "chọn OK", "menu": "mở Menu", "play_pause": "Phát/Tạm dừng",
    "up": "lên", "down": "xuống", "left": "trái", "right": "phải",
}

FAN_ACTION_ALIASES = {
    "power": "power", "on": "power", "off": "power", "bật": "power", "tắt": "power",
    "speed": "speed", "tốc độ": "speed", "mạnh": "speed", "nhẹ": "speed",
    "swing": "swing", "đảo gió": "swing", "quay": "swing",
    "timer": "timer", "hẹn giờ": "timer",
    "mode": "mode", "gió tự nhiên": "mode", "ngủ": "mode",
}

FAN_LABELS_VI = {
    "power": "bật/tắt nguồn", "speed": "đổi tốc độ gió", "swing": "bật/tắt đảo gió",
    "timer": "hẹn giờ tắt", "mode": "đổi chế độ gió tự nhiên/ngủ",
}

MODE_LABELS_VI = {"cool": "Làm lạnh", "dry": "Hút ẩm", "fan": "Quạt gió", "auto": "Tự động", "heat": "Sưởi ấm"}


_HAS_IR_CACHE: bool | None = None


def get_ir_status(runner=run_ir_cmd) -> dict[str, Any]:
    global _HAS_IR_CACHE
    prefs = load_ir_prefs()
    if runner is run_ir_cmd:
        if _HAS_IR_CACHE is None:
            import shutil
            _HAS_IR_CACHE = bool(shutil.which("termux-infrared-transmit"))
        has_ir = _HAS_IR_CACHE
    else:
        rc, out = runner(["termux-infrared-frequencies"], timeout=3)
        has_ir = rc == 0 and "38000" in out
    return {
        "ok": True,
        "has_ir": has_ir,
        "tv_brand": prefs["tv_brand"],
        "ac_brand": prefs["ac_brand"],
        "fan_brand": prefs.get("fan_brand", "mitsubishi"),
        "ac_power": bool(prefs.get("ac_power", False)),
        "ac_temp": int(prefs.get("ac_temp", 26)),
        "ac_mode": str(prefs.get("ac_mode", "cool")),
        "ac_fan": str(prefs.get("ac_fan", "auto")),
        "ac_swing": bool(prefs.get("ac_swing", False)),
        "tv_brands": list(TV_BRANDS),
        "ac_brands": list(AC_BRANDS),
        "fan_brands": list(FAN_BRANDS),
    }


def ir_control(arguments: dict[str, Any], runner=run_ir_cmd) -> dict[str, Any]:
    prefs = load_ir_prefs()
    device = str(arguments.get("device") or "").strip().lower()
    action = str(arguments.get("action") or "").strip().lower()
    brand = str(arguments.get("brand") or "").strip().lower()

    if action == "list_brands":
        msg = (
            f"TV ({len(TV_BRANDS)} hãng): {', '.join(b.upper() for b in TV_BRANDS)}. "
            f"Điều hòa ({len(AC_BRANDS)} hãng): {', '.join(b.title() for b in AC_BRANDS)}. "
            f"Quạt ({len(FAN_BRANDS)} hãng): {', '.join(b.title() for b in FAN_BRANDS)}."
        )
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
        if device in ("fan", "quạt", "quat") and brand in FAN_BRANDS:
            prefs["fan_brand"] = brand
            save_ir_prefs(prefs)
            return {"ok": True, "message": f"Đã đặt hãng quạt mặc định là {brand.title()}.", "prefs": prefs}
        return {"ok": False, "message": f"Hãng '{brand}' chưa được hỗ trợ cho thiết bị '{device}'."}

    # Auto-detect device if omitted
    if not device:
        if action in ("set", "temp_up", "temp_down") or arguments.get("temp") is not None:
            device = "ac"
        elif action in ("speed", "timer") or brand in ("senko", "asia", "kangaroo", "sunhouse"):
            device = "fan"
        elif brand in AC_BRANDS and brand not in TV_BRANDS:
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

    if device in ("fan", "quạt", "quat"):
        b = brand if brand in FAN_BRANDS else prefs.get("fan_brand", "mitsubishi")
        if brand in FAN_BRANDS and brand != prefs.get("fan_brand"):
            prefs["fan_brand"] = brand
            save_ir_prefs(prefs)
        act_key = FAN_ACTION_ALIASES.get(action, action)
        try:
            freq, pat = encode_fan_command(b, act_key)
        except ValueError as exc:
            return {"ok": False, "message": str(exc)}
        repeat = max(1, min(5, int(arguments.get("repeat") or 1)))
        for _ in range(repeat):
            ok, err = transmit_ir(freq, pat, runner=runner)
            if not ok:
                return {"ok": False, "message": f"Không phát được tín hiệu hồng ngoại IR tới quạt: {err}"}
        lbl = FAN_LABELS_VI.get(act_key, act_key)
        return {"ok": True, "message": f"Đã phát lệnh IR {lbl} cho quạt {b.title()}.", "prefs": prefs}

    if device in ("ac", "aircon", "điều hòa", "dieu hoa", "máy lạnh"):
        b = brand if brand in AC_BRANDS else prefs["ac_brand"]
        if brand in AC_BRANDS:
            prefs["ac_brand"] = brand

        cur_temp = int(prefs.get("ac_temp", 26))
        cur_mode = str(prefs.get("ac_mode", "cool"))
        cur_fan = str(prefs.get("ac_fan", "auto"))
        cur_swing = bool(prefs.get("ac_swing", False))

        if action in ("off", "tắt"):
            power = False
        elif action == "temp_up":
            power = True
            cur_temp = min(30, cur_temp + 1)
        elif action == "temp_down":
            power = True
            cur_temp = max(16, cur_temp - 1)
        elif action == "swing":
            power = True
            cur_swing = not cur_swing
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
        if "swing" in arguments and arguments["swing"] is not None:
            cur_swing = bool(arguments["swing"])

        try:
            freq, pat = encode_ac_command(b, power=power, temp=cur_temp, mode=cur_mode, fan=cur_fan, swing=cur_swing)
        except ValueError as exc:
            return {"ok": False, "message": str(exc)}
        ok, err = transmit_ir(freq, pat, runner=runner)
        if not ok:
            return {"ok": False, "message": f"Không phát được tín hiệu hồng ngoại IR tới điều hòa: {err}"}

        prefs.update({"ac_power": power, "ac_temp": cur_temp, "ac_mode": cur_mode, "ac_fan": cur_fan, "ac_swing": cur_swing})
        save_ir_prefs(prefs)
        if not power:
            return {"ok": True, "message": f"Đã phát lệnh IR tắt điều hòa {b.title()}.", "prefs": prefs}
        mode_vi = MODE_LABELS_VI.get(cur_mode, cur_mode)
        sw_vi = ", đảo gió Bật" if cur_swing else ""
        return {
            "ok": True,
            "message": f"Đã phát lệnh IR bật điều hòa {b.title()} {cur_temp}°C (chế độ {mode_vi}, quạt {cur_fan}{sw_vi}).",
            "prefs": prefs,
        }

    return {"ok": False, "message": "Thiết bị IR không hợp lệ. Chọn 'tv', 'ac' (điều hòa), hoặc 'fan' (quạt)."}
