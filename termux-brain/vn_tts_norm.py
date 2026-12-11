"""Vietnamese TTS Text Normalizer (`vn_tts_norm.py`).

Converts slash (`/`) and common technical symbols into natural spoken Vietnamese
according to context (dates, units, ratios/blood pressure, fractions, word choices,
division, temperature, percentages) so all TTS engines read them smoothly.
"""

from __future__ import annotations

import re

_URL_RE = re.compile(r"https?://\S+")

# Ordered compound unit replacements (case-insensitive)
_UNIT_REPLACEMENTS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bmg\s*/\s*kg\s*/\s*ng[aà]y\b", re.IGNORECASE), "mi-li-gam trên ki-lô-gam mỗi ngày"),
    (re.compile(r"\bmg\s*/\s*kg\b", re.IGNORECASE), "mi-li-gam trên ki-lô-gam"),
    (re.compile(r"\bmg\s*/\s*ml\b", re.IGNORECASE), "mi-li-gam trên mi-li-lít"),
    (re.compile(r"\bmg\s*/\s*dl\b", re.IGNORECASE), "mi-li-gam trên đê-xi-lít"),
    (re.compile(r"\bmmol\s*/\s*l\b", re.IGNORECASE), "mi-li-mon trên lít"),
    (re.compile(r"\bkm\s*/\s*h\b", re.IGNORECASE), "ki-lô-mét trên giờ"),
    (re.compile(r"\bm\s*/\s*s\b", re.IGNORECASE), "mét trên giây"),
    (re.compile(r"\bl[aầ]n\s*/\s*ng[aà]y\b", re.IGNORECASE), "lần mỗi ngày"),
    (re.compile(r"\bvi[eê]n\s*/\s*l[aầ]n\b", re.IGNORECASE), "viên mỗi lần"),
    (re.compile(r"\bvi[eê]n\s*/\s*ng[aà]y\b", re.IGNORECASE), "viên mỗi ngày"),
    (re.compile(r"\bgi[oờ]\s*/\s*ng[aà]y\b", re.IGNORECASE), "giờ mỗi ngày"),
    (re.compile(r"\bng[aà]y\s*/\s*tu[aầ]n\b", re.IGNORECASE), "ngày mỗi tuần"),
    (re.compile(r"\bmmhg\b", re.IGNORECASE), "mi-li-mét thủy ngân"),
    (re.compile(r"\bkwh\b", re.IGNORECASE), "ki-lô-oát giờ"),
]

_TIME_DENOM_RE = re.compile(
    r"([A-Za-zÀ-ỹ]+)\s*/\s*(ngày|tuần|tháng|năm|giờ|phút|giây|lần)\b",
    re.IGNORECASE,
)

# Full date: DD/MM/YYYY (optionally preceded by "ngày")
_FULL_DATE_RE = re.compile(
    r"(?P<prefix>\bngày\s+)?(?P<d>0?[1-9]|[12]\d|3[01])/(?P<m>0?[1-9]|1[0-2])/(?P<y>(?:19|20)\d{2})\b",
    re.IGNORECASE,
)

# Short date when preceded by date cue word (ngày/hôm/mùng/từ/đến/tới/vào)
_SHORT_DATE_CUED_RE = re.compile(
    r"(?P<cue>\b(?:ngày|hôm|mùng|vào|từ|đến|tới)\s+)(?P<d>0?[1-9]|[12]\d|3[01])/(?P<m>0?[1-9]|1[0-2])\b",
    re.IGNORECASE,
)

# Math division with spaces around slash: "10 / 2"
_MATH_DIV_RE = re.compile(r"\b(\d+(?:[.,]\d+)?)\s+/\s+(\d+(?:[.,]\d+)?)\b")

# Common small fractions (1/2, 1/3, 2/3, 1/4, 3/4, 1/5..4/5)
_SMALL_FRAC_RE = re.compile(r"\b([1-9])/([2-9]|10)\b")

# General numeric ratio / blood pressure / 24/7 / 50/100 / 2120/7519
_NUM_RATIO_RE = re.compile(r"\b(\d+(?:[.,]\d+)?)\s*/\s*(\d+(?:[.,]\d+)?)\b")

# Word/word alternatives: "bật/tắt", "TV/điều hòa", "nam/nữ"
_WORD_ALT_RE = re.compile(r"([A-Za-zÀ-ỹ0-9]+)\s*/\s*([A-Za-zÀ-ỹ]+)")


def _norm_segment(seg: str) -> str:
    s = seg

    # 1) Full dates: 10/12/2026 -> ngày 10 tháng 12 năm 2026
    def _rep_full_date(m: re.Match[str]) -> str:
        d = str(int(m.group("d")))
        mo = str(int(m.group("m")))
        y = m.group("y")
        return f"ngày {d} tháng {mo} năm {y}"

    s = _FULL_DATE_RE.sub(_rep_full_date, s)

    # 2) Cued short dates: ngày 10/12 -> ngày 10 tháng 12
    def _rep_short_date(m: re.Match[str]) -> str:
        cue = m.group("cue")
        d = str(int(m.group("d")))
        mo = str(int(m.group("m")))
        return f"{cue}{d} tháng {mo}"

    s = _SHORT_DATE_CUED_RE.sub(_rep_short_date, s)

    # 3) Compound medical / speed / frequency units
    for pat, repl in _UNIT_REPLACEMENTS:
        s = pat.sub(repl, s)
    s = _TIME_DENOM_RE.sub(r"\1 mỗi \2", s)

    # 4) Explicit math division with spaces: "10 / 2" -> "10 chia 2"
    s = _MATH_DIV_RE.sub(r"\1 chia \2", s)

    # 5) 24/7 special ratio (before small fraction)
    s = re.sub(r"\b24\s*/\s*7\b", "24 trên 7", s)

    # 6) Small fractions: 3/4 -> 3 phần 4 (only when numerator < denominator)
    def _rep_frac(m: re.Match[str]) -> str:
        a, b = int(m.group(1)), int(m.group(2))
        if a < b:
            return f"{a} phần {b}"
        return f"{a} trên {b}"

    s = _SMALL_FRAC_RE.sub(_rep_frac, s)

    # 7) General numeric ratios (blood pressure 120/80, RAM 2120/7519, scores 9/100)
    s = _NUM_RATIO_RE.sub(r"\1 trên \2", s)

    # 8) Word/word alternatives (run twice to handle 3-part like TV/điều hòa/quạt)
    for _ in range(3):
        new_s = _WORD_ALT_RE.sub(r"\1 hoặc \2", s)
        if new_s == s:
            break
        s = new_s

    # 9) Temperature, percentage, arrows, ampersand
    s = re.sub(r"(\d+(?:[.,]\d+)?)\s*°\s*C\b", r"\1 độ C", s, flags=re.IGNORECASE)
    s = re.sub(r"(\d+(?:[.,]\d+)?)\s*°\s*F\b", r"\1 độ F", s, flags=re.IGNORECASE)
    s = re.sub(r"(\d+(?:[.,]\d+)?)\s*%", r"\1 phần trăm", s)
    s = s.replace("->", " thành ").replace("→", " thành ")
    s = re.sub(r"\s+&\s+", " và ", s)

    # 10) Strip stray CJK / Chinese characters so Vietnamese TTS never reads Chinese glitches
    s = re.sub(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+", " ", s)

    # Collapse extra spaces
    s = re.sub(r"[ \t]{2,}", " ", s)
    return s.strip()


def normalize_for_tts(text: str) -> str:
    """Normalize Vietnamese text for TTS while preserving any embedded HTTP(S) URLs."""
    raw = str(text or "")
    if not raw.strip():
        return raw
    # Split around URLs so URLs are never mangled
    parts: list[str] = []
    last = 0
    for m in _URL_RE.finditer(raw):
        if m.start() > last:
            parts.append(_norm_segment(raw[last : m.start()]))
        parts.append(m.group(0))
        last = m.end()
    if last < len(raw):
        parts.append(_norm_segment(raw[last:]))
    return " ".join(p for p in parts if p)
