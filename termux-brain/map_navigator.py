"""Google Maps-style Mini Navigator for Xiaozhi LCD Robots (Mi 10S Brain -> ESP32-S3 :8891).

Architecture:
  - GPS source chain:
      1. Android Termux:API (`termux-location -p gps` / `-p network`)
      2. Browser / Companion App push (`POST /api/map/location`)
      3. IP geolocation fallback (`ip-api.com`) so map renders immediately
  - Map tiles:
      Google Maps Vietnamese Roadmap (`mt1.google.com/vt/lyrs=m&hl=vi`) with automatic
      OpenStreetMap fallback and bounded RAM + disk LRU tile cache.
  - Routing (optional destination):
      Nominatim geocoding + OSRM driving route polyline + Vietnamese turn-by-turn banner.
  - Display transport:
      Reuses the robot's existing Direct-DMA TCP :8891 MJPEG receiver (`MJPG` / `STOP`),
      requiring ZERO firmware modifications.
"""

from __future__ import annotations

import collections
import io
import json
import math
import os
import socket
import struct
import subprocess
import tempfile
import threading
import time
import urllib.parse
import urllib.request

LCD_TCP_PORT = 8891
MAGIC_MJPG = b"MJPG"
MAGIC_MJPG_STOP = b"STOP"
TILE_SIZE = 256
TILE_CACHE_DIR = os.path.join(tempfile.gettempdir(), "xiaozhi_map_tiles")
MAX_RAM_TILES = 96

DEFAULT_LAT = 21.028511  # Hanoi Hoan Kiem fallback
DEFAULT_LON = 105.854165
DEFAULT_ZOOM = 16
MIN_ZOOM = 12
MAX_ZOOM = 18

_USER_AGENT = "XiaozhiMapNav/1.0 (+https://github.com/TontonYuta/xiaozhi-ecosystem)"

_TILE_MEM_LOCK = threading.Lock()
_TILE_MEM: "collections.OrderedDict[tuple[int, int, int], bytes]" = collections.OrderedDict()

_STATE_LOCK = threading.Lock()
_ACTIVE_NAV: "_MapSession | None" = None
_MANUAL_LOC: dict | None = None  # {"lat", "lon", "speed_kmh", "bearing", "ts", "label"}


# ---------------------------------------------------------------------------
# Web Mercator projection helpers
# ---------------------------------------------------------------------------

def latlon_to_world_px(lat: float, lon: float, zoom: int) -> tuple[float, float]:
    """Convert WGS84 (lat, lon) to continuous Web Mercator pixel coordinates at `zoom`."""
    lat_clamped = max(-85.05112878, min(85.05112878, float(lat)))
    n = 2.0 ** int(zoom)
    x = ((float(lon) + 180.0) / 360.0) * n * TILE_SIZE
    lat_rad = math.radians(lat_clamped)
    y = (1.0 - math.log(math.tan(lat_rad) + (1.0 / math.cos(lat_rad))) / math.pi) / 2.0 * n * TILE_SIZE
    return x, y


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in meters between two WGS84 points."""
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return 2.0 * r * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def format_distance_vi(meters: float) -> str:
    m = max(0.0, float(meters))
    if m < 1000.0:
        rounded = max(10, int(round(m / 10.0) * 10))
        return f"{rounded} m"
    return f"{m / 1000.0:.1f} km"


def format_duration_vi(seconds: float) -> str:
    mins = max(1, int(round(float(seconds) / 60.0)))
    if mins < 60:
        return f"{mins} phút"
    hrs, rem = divmod(mins, 60)
    return f"{hrs}g {rem}p" if rem else f"{hrs} giờ"


def format_maneuver_vi(m_type: str, modifier: str = "", road_name: str = "") -> tuple[str, str]:
    """Return (arrow_glyph, Vietnamese instruction) for an OSRM step maneuver."""
    mt = (m_type or "").lower()
    mod = (modifier or "").lower()
    road = (road_name or "").strip()
    if mt == "arrive":
        return "★", "Đã tới đích"
    if mt in ("roundabout", "rotary"):
        arrow, act = "↻", "Vào vòng xuyến"
    elif "uturn" in mod:
        arrow, act = "↶", "Quay đầu"
    elif "sharp right" in mod:
        arrow, act = "↱", "Rẽ gấp phải"
    elif "slight right" in mod:
        arrow, act = "↗", "Chếch phải"
    elif "right" in mod:
        arrow, act = "→", "Rẽ phải"
    elif "sharp left" in mod:
        arrow, act = "↰", "Rẽ gấp trái"
    elif "slight left" in mod:
        arrow, act = "↖", "Chếch trái"
    elif "left" in mod:
        arrow, act = "←", "Rẽ trái"
    else:
        arrow, act = "↑", "Đi thẳng"
    if road:
        return arrow, f"{act} {road}"
    return arrow, act


# ---------------------------------------------------------------------------
# Tile fetching & caching (Google Maps VI Roadmap + OSM fallback)
# ---------------------------------------------------------------------------

def _fetch_bytes(url: str, timeout: float = 4.0) -> bytes | None:
    req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status == 200:
                return resp.read()
    except Exception:
        return None
    return None


def fetch_map_tile(z: int, x: int, y: int) -> bytes | None:
    """Fetch a 256x256 map tile with RAM + disk LRU cache."""
    n = 1 << z
    x = x % n
    if y < 0 or y >= n:
        return None
    key = (z, x, y)
    with _TILE_MEM_LOCK:
        cached = _TILE_MEM.get(key)
        if cached is not None:
            _TILE_MEM.move_to_end(key)
            return cached

    os.makedirs(TILE_CACHE_DIR, exist_ok=True)
    disk_path = os.path.join(TILE_CACHE_DIR, f"gm_{z}_{x}_{y}.png")
    if os.path.isfile(disk_path):
        try:
            raw = open(disk_path, "rb").read()
            if len(raw) > 200:
                with _TILE_MEM_LOCK:
                    _TILE_MEM[key] = raw
                    if len(_TILE_MEM) > MAX_RAM_TILES:
                        _TILE_MEM.popitem(last=False)
                return raw
        except OSError:
            pass

    urls = [
        f"https://mt1.google.com/vt/lyrs=m&hl=vi&x={x}&y={y}&z={z}",
        f"https://tile.openstreetmap.org/{z}/{x}/{y}.png",
    ]
    raw = None
    for u in urls:
        raw = _fetch_bytes(u, timeout=4.0)
        if raw and len(raw) > 200:
            break
    if not raw:
        return None

    try:
        with open(disk_path, "wb") as f:
            f.write(raw)
    except OSError:
        pass
    with _TILE_MEM_LOCK:
        _TILE_MEM[key] = raw
        if len(_TILE_MEM) > MAX_RAM_TILES:
            _TILE_MEM.popitem(last=False)
    return raw


# ---------------------------------------------------------------------------
# GPS & Geocoding / OSRM Routing
# ---------------------------------------------------------------------------

def _extract_json_obj(raw: str) -> dict | None:
    """Extract the first JSON object `{...}` even if Termux:API prints a warning line before it."""
    txt = (raw or "").strip()
    if not txt:
        return None
    start = txt.find("{")
    end = txt.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        obj = json.loads(txt[start : end + 1])
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


def get_termux_gps(timeout: float = 5.0, prefer_fast: bool = False) -> tuple[dict | None, bool]:
    """Query real Android Location via `termux-location -r once` (GPS satellite + fused network).

    Note: `-r last` fails with API_ERROR on MIUI/HyperOS (Mi 10S), whereas `-r once`
    returns real fused location in ~25ms indoors and satellite GPS outdoors.
    Returns `(location_dict_or_None, permission_denied_flag)`.
    """
    providers = ("network", "gps") if prefer_fast else ("gps", "network")
    for provider in providers:
        prov_timeout = min(timeout, 3.5) if provider == "gps" else min(timeout, 5.0)
        try:
            proc = subprocess.run(
                ["termux-location", "-p", provider, "-r", "once"],
                capture_output=True,
                text=True,
                timeout=prov_timeout,
                check=False,
            )
            data = _extract_json_obj(proc.stdout or "")
            if not data:
                continue
            if "error" in data:
                err_txt = str(data.get("error", ""))
                if "ACCESS_FINE_LOCATION" in err_txt or "permission" in err_txt.lower():
                    return None, True
                continue
            if "latitude" in data and "longitude" in data:
                speed_ms = float(data.get("speed") or 0.0)
                return {
                    "lat": float(data["latitude"]),
                    "lon": float(data["longitude"]),
                    "speed_kmh": max(0.0, speed_ms * 3.6),
                    "bearing": float(data.get("bearing") or 0.0),
                    "accuracy": float(data.get("accuracy") or 0.0),
                    "source": f"gps:{provider}",
                }, False
        except Exception:
            continue
    return None, False


def get_ip_location(timeout: float = 3.5) -> dict | None:
    raw = _fetch_bytes("http://ip-api.com/json/?fields=status,lat,lon,city,country", timeout=timeout)
    if not raw:
        return None
    try:
        d = json.loads(raw.decode("utf-8", errors="ignore"))
        if d.get("status") == "success" and "lat" in d and "lon" in d:
            return {
                "lat": float(d["lat"]),
                "lon": float(d["lon"]),
                "speed_kmh": 0.0,
                "bearing": 0.0,
                "label": str(d.get("city") or "").strip(),
                "source": "ip",
            }
    except Exception:
        pass
    return None


def geocode_destination(query: str, near_lat: float, near_lon: float) -> dict | None:
    """Resolve a Vietnamese place name to the CLOSEST (lat, lon, name) via proximity-biased Nominatim."""
    q = str(query or "").strip()
    if not q:
        return None

    def _query_nominatim(bounded: bool, radius_deg: float) -> list[dict]:
        params_dict: dict[str, object] = {
            "q": q,
            "format": "jsonv2",
            "limit": 8,
            "accept-language": "vi",
            "countrycodes": "vn",
            "addressdetails": 1,
        }
        if bounded:
            params_dict["viewbox"] = (
                f"{near_lon - radius_deg},{near_lat + radius_deg},"
                f"{near_lon + radius_deg},{near_lat - radius_deg}"
            )
            params_dict["bounded"] = 1
        params = urllib.parse.urlencode(params_dict)
        raw = _fetch_bytes(f"https://nominatim.openstreetmap.org/search?{params}", timeout=5.0)
        if not raw:
            return []
        try:
            items = json.loads(raw.decode("utf-8", errors="ignore"))
            return items if isinstance(items, list) else []
        except Exception:
            return []

    # 1) Prefer closest match within ~25 km of current GPS (fixes e.g. 'Nguyễn Trãi' -> Thanh Xuân, not 51km away!)
    items = _query_nominatim(bounded=True, radius_deg=0.25)
    # 2) Fallback: nationwide Vietnam search (for inter-province destinations like 'Sân bay Nội Bài', 'Hải Phòng')
    if not items:
        items = _query_nominatim(bounded=False, radius_deg=0.0)
    if not items:
        return None

    # Sort candidates by real Haversine distance to current GPS and pick the nearest
    best = min(
        items,
        key=lambda it: haversine_m(near_lat, near_lon, float(it["lat"]), float(it["lon"])),
    )
    name = str(best.get("name") or best.get("display_name") or q).split(",")[0].strip()
    return {
        "lat": float(best["lat"]),
        "lon": float(best["lon"]),
        "name": name or q,
    }


def fetch_osrm_route(
    from_lat: float,
    from_lon: float,
    to_lat: float,
    to_lon: float,
) -> dict | None:
    """Fetch driving route geometry + turn-by-turn steps from public OSRM."""
    url = (
        f"https://router.project-osrm.org/route/v1/driving/"
        f"{from_lon:.6f},{from_lat:.6f};{to_lon:.6f},{to_lat:.6f}"
        f"?overview=full&geometries=geojson&steps=true"
    )
    raw = _fetch_bytes(url, timeout=6.0)
    if not raw:
        return None
    try:
        data = json.loads(raw.decode("utf-8", errors="ignore"))
        routes = data.get("routes") or []
        if not routes:
            return None
        r0 = routes[0]
        coords = (r0.get("geometry") or {}).get("coordinates") or []
        points = [(float(c[1]), float(c[0])) for c in coords if len(c) >= 2]
        dist_m = float(r0.get("distance") or 0.0)
        dur_s = float(r0.get("duration") or 0.0)
        legs = r0.get("legs") or []
        next_arrow, next_text, next_dist = "↑", "Đi thẳng", dist_m
        if legs:
            steps = legs[0].get("steps") or []
            # Pick the first upcoming turn step (skip 0m depart if a real turn follows)
            chosen = steps[1] if len(steps) > 1 else (steps[0] if steps else None)
            if chosen:
                man = chosen.get("maneuver") or {}
                next_arrow, next_text = format_maneuver_vi(
                    str(man.get("type") or ""),
                    str(man.get("modifier") or ""),
                    str(chosen.get("name") or ""),
                )
                next_dist = float(steps[0].get("distance") or chosen.get("distance") or 0.0)
        return {
            "points": points,
            "distance_m": dist_m,
            "duration_s": dur_s,
            "next_arrow": next_arrow,
            "next_text": next_text,
            "next_dist_m": next_dist,
        }
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Google Maps-style Frame Renderer (Pillow -> 280x240 / 240x240 JPEG)
# ---------------------------------------------------------------------------

def _load_font(size: int, bold: bool = False):
    from PIL import ImageFont

    candidates = [
        "/system/fonts/Roboto-Bold.ttf" if bold else "/system/fonts/Roboto-Regular.ttf",
        "/system/fonts/DroidSans-Bold.ttf" if bold else "/system/fonts/DroidSans.ttf",
        "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ]
    for path in candidates:
        if os.path.isfile(path):
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                continue
    return ImageFont.load_default()


def render_map_frame_jpeg(
    lat: float,
    lon: float,
    zoom: int = DEFAULT_ZOOM,
    width: int = 280,
    height: int = 240,
    route: dict | None = None,
    dest_name: str = "",
    speed_kmh: float = 0.0,
    bearing: float = 0.0,
    gps_source: str = "gps",
    area_label: str = "",
    gps_permission_needed: bool = False,
) -> bytes:
    """Render a crisp Google Maps-style navigation JPEG frame."""
    from PIL import Image, ImageDraw

    w = max(160, int(width) & ~7)
    h = max(160, int(height) & ~7)
    z = max(MIN_ZOOM, min(MAX_ZOOM, int(zoom)))

    cx_world, cy_world = latlon_to_world_px(lat, lon, z)
    # Shift map center slightly down when routing so user sees more road ahead
    center_y_screen = int(h * 0.56) if route else int(h * 0.50)
    center_x_screen = w // 2

    top_left_x = cx_world - center_x_screen
    top_left_y = cy_world - center_y_screen

    tx0 = int(math.floor(top_left_x / TILE_SIZE))
    ty0 = int(math.floor(top_left_y / TILE_SIZE))
    tx1 = int(math.floor((top_left_x + w) / TILE_SIZE))
    ty1 = int(math.floor((top_left_y + h) / TILE_SIZE))

    canvas = Image.new("RGBA", (w, h), (236, 238, 241, 255))
    for ty in range(ty0, ty1 + 1):
        for tx in range(tx0, tx1 + 1):
            raw = fetch_map_tile(z, tx, ty)
            if not raw:
                continue
            try:
                tile_img = Image.open(io.BytesIO(raw)).convert("RGBA")
                px = int(round(tx * TILE_SIZE - top_left_x))
                py = int(round(ty * TILE_SIZE - top_left_y))
                canvas.paste(tile_img, (px, py))
            except Exception:
                continue

    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    # 1. Google Maps Blue Route Polyline + Red Destination Pin
    if route and route.get("points"):
        screen_pts: list[tuple[float, float]] = []
        for plat, plon in route["points"]:
            wx, wy = latlon_to_world_px(plat, plon, z)
            screen_pts.append((wx - top_left_x, wy - top_left_y))
        if len(screen_pts) >= 2:
            draw.line(screen_pts, fill=(13, 71, 161, 235), width=8, joint="curve")
            draw.line(screen_pts, fill=(66, 133, 244, 255), width=5, joint="curve")
        # Destination pin
        dx, dy = screen_pts[-1]
        if -20 <= dx <= w + 20 and -20 <= dy <= h + 20:
            draw.ellipse((dx - 7, dy - 7, dx + 7, dy + 7), fill=(234, 67, 53, 255), outline=(255, 255, 255, 255), width=2)
            draw.ellipse((dx - 2, dy - 2, dx + 2, dy + 2), fill=(255, 255, 255, 255))

    # 2. Glowing Blue GPS Accuracy Halo + Heading Cone + Blue Dot
    gx, gy = center_x_screen, center_y_screen
    draw.ellipse((gx - 18, gy - 18, gx + 18, gy + 18), fill=(66, 133, 244, 55), outline=(66, 133, 244, 110), width=1)
    if speed_kmh >= 2.0 or bearing != 0.0:
        rad = math.radians(bearing - 90.0)
        tip = (gx + 22 * math.cos(rad), gy + 22 * math.sin(rad))
        left = (gx + 10 * math.cos(rad - 0.55), gy + 10 * math.sin(rad - 0.55))
        right = (gx + 10 * math.cos(rad + 0.55), gy + 10 * math.sin(rad + 0.55))
        draw.polygon([tip, left, right], fill=(66, 133, 244, 140))
    draw.ellipse((gx - 7, gy - 7, gx + 7, gy + 7), fill=(255, 255, 255, 255))
    draw.ellipse((gx - 5, gy - 5, gx + 5, gy + 5), fill=(26, 115, 232, 255))

    font_sm = _load_font(12, bold=False)
    font_md = _load_font(14, bold=True)
    font_lg = _load_font(16, bold=True)

    # 3. Top Google Maps Dark-Green Turn Banner (when routing) or Compact Top Pill
    if route:
        draw.rounded_rectangle((8, 6, w - 8, 46), radius=10, fill=(15, 133, 73, 242))
        arrow = route.get("next_arrow") or "↑"
        next_dist = format_distance_vi(route.get("next_dist_m") or 0.0)
        next_txt = str(route.get("next_text") or dest_name or "Đang dẫn đường")
        if len(next_txt) > 22:
            next_txt = next_txt[:21] + "…"
        draw.text((16, 10), f"{arrow} {next_dist}", fill=(255, 255, 255, 255), font=font_lg)
        draw.text((16, 28), next_txt, fill=(220, 248, 232, 255), font=font_sm)
    else:
        badge = "GPS" if gps_source.startswith("gps") else ("IP" if gps_source == "ip" else "APP")
        badge_col = (15, 157, 88, 235) if badge == "GPS" else (245, 124, 0, 235)
        draw.rounded_rectangle((8, 8, 56, 28), radius=8, fill=badge_col)
        draw.text((16, 11), badge, fill=(255, 255, 255, 255), font=font_sm)
        draw.rounded_rectangle((w - 50, 8, w - 8, 28), radius=8, fill=(20, 24, 30, 210))
        draw.text((w - 41, 11), f"z{z}", fill=(255, 255, 255, 255), font=font_sm)

    # 4. Bottom Floating HUD Pill
    draw.rounded_rectangle((8, h - 38, w - 8, h - 6), radius=10, fill=(18, 22, 28, 232))
    if route:
        eta = format_duration_vi(route.get("duration_s") or 0.0)
        dist = format_distance_vi(route.get("distance_m") or 0.0)
        spd = f"{int(round(speed_kmh))} km/h"
        draw.text((16, h - 31), f"{eta}", fill=(76, 217, 100, 255), font=font_md)
        draw.text((86, h - 30), f"• {dist} • {spd}", fill=(230, 235, 240, 255), font=font_sm)
    else:
        if gps_permission_needed:
            line = "Cấp quyền Vị trí cho Termux:API"
        else:
            place = area_label or f"{lat:.4f}, {lon:.4f}"
            if len(place) > 18:
                place = place[:17] + "…"
            line = f"{place}  •  {int(round(speed_kmh))} km/h"
        draw.text((16, h - 30), line, fill=(240, 244, 248, 255), font=font_sm)

    final_img = Image.alpha_composite(canvas, overlay).convert("RGB")
    out = io.BytesIO()
    final_img.save(out, format="JPEG", quality=82, optimize=False)
    return out.getvalue()


# ---------------------------------------------------------------------------
# Live Navigation Session (Streams JPEG frames to Robot TCP :8891)
# ---------------------------------------------------------------------------

def _pack_mjpeg(jpeg_bytes: bytes) -> bytes:
    return MAGIC_MJPG + struct.pack("<I", len(jpeg_bytes)) + jpeg_bytes


class _MapSession:
    def __init__(
        self,
        robot_ip: str,
        screen_width: int = 284,
        screen_height: int = 240,
        zoom: int = DEFAULT_ZOOM,
        destination: str = "",
    ):
        self.robot_ip = robot_ip
        self.screen_width = max(160, int(screen_width or 280) & ~7)
        self.screen_height = max(160, int(screen_height or 240) & ~7)
        self.zoom = max(MIN_ZOOM, min(MAX_ZOOM, int(zoom)))
        self.destination = str(destination or "").strip()

        self.lat = DEFAULT_LAT
        self.lon = DEFAULT_LON
        self.speed_kmh = 0.0
        self.bearing = 0.0
        self.gps_source = "init"
        self.area_label = "Đang định vị..."
        self.gps_permission_needed = False
        self.route: dict | None = None
        self.dest_coord: dict | None = None

        self.active = False
        self.stop_event = threading.Event()
        self.redraw_event = threading.Event()
        self._send_event = threading.Event()
        self._lock = threading.Lock()
        self._sock: socket.socket | None = None
        self._latest_pkt: bytes | None = None
        self._latest_jpg: bytes | None = None
        self._gps_perm_denied_ts: float = 0.0
        self._worker_thread: threading.Thread | None = None
        self._sender_thread: threading.Thread | None = None

    def start(self) -> None:
        self.active = True
        self._worker_thread = threading.Thread(target=self._worker_loop, daemon=True)
        self._sender_thread = threading.Thread(target=self._sender_loop, daemon=True)
        self._worker_thread.start()
        self._sender_thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        self.redraw_event.set()
        self._send_event.set()
        self.active = False
        with self._lock:
            sock = self._sock
            self._sock = None
        if sock is not None:
            try:
                sock.sendall(MAGIC_MJPG_STOP)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass
        for th in (self._sender_thread, self._worker_thread):
            if th and th.is_alive() and th is not threading.current_thread():
                th.join(timeout=1.5)

    def set_zoom(self, zoom: int) -> int:
        self.zoom = max(MIN_ZOOM, min(MAX_ZOOM, int(zoom)))
        self.redraw_event.set()
        return self.zoom

    def set_destination(self, destination: str) -> None:
        self.destination = str(destination or "").strip()
        self.dest_coord = None
        self.route = None
        self.redraw_event.set()

    def _poll_location(self) -> None:
        global _MANUAL_LOC
        # 1. Fresh manual / Companion App GPS push (< 30s)
        with _STATE_LOCK:
            mloc = dict(_MANUAL_LOC) if _MANUAL_LOC else None
        if mloc and (time.monotonic() - float(mloc.get("ts", 0))) < 30.0:
            self.lat = float(mloc["lat"])
            self.lon = float(mloc["lon"])
            self.speed_kmh = float(mloc.get("speed_kmh", 0.0))
            self.bearing = float(mloc.get("bearing", 0.0))
            self.gps_source = "app"
            self.gps_permission_needed = False
            if mloc.get("label"):
                self.area_label = str(mloc["label"])
            return

        # 2. Android Termux:API live GPS (skip 30s if permission denied so we don't spam subprocess)
        if (time.monotonic() - self._gps_perm_denied_ts) >= 30.0:
            loc, perm_denied = get_termux_gps(timeout=5.0, prefer_fast=(self.gps_source == "init"))
            if loc is not None:
                self.lat = loc["lat"]
                self.lon = loc["lon"]
                self.speed_kmh = loc["speed_kmh"]
                self.bearing = loc["bearing"]
                self.gps_source = loc["source"]
                self.gps_permission_needed = False
                self.area_label = f"{self.lat:.4f}, {self.lon:.4f}"
                return
            if perm_denied:
                self.gps_permission_needed = True
                self._gps_perm_denied_ts = time.monotonic()

        # 3. IP Geolocation fallback (only once if still on init)
        if self.gps_source == "init":
            iploc = get_ip_location(timeout=3.5)
            if iploc is not None:
                self.lat = iploc["lat"]
                self.lon = iploc["lon"]
                self.gps_source = "ip"
                self.area_label = iploc.get("label") or "Vị trí IP"
            else:
                self.gps_source = "default"
                self.area_label = "Hà Nội"

    def _update_route_if_needed(self) -> None:
        if not self.destination:
            self.route = None
            self.dest_coord = None
            return
        if self.dest_coord is None:
            self.dest_coord = geocode_destination(self.destination, self.lat, self.lon)
        if self.dest_coord is not None:
            r = fetch_osrm_route(self.lat, self.lon, self.dest_coord["lat"], self.dest_coord["lon"])
            if r is not None:
                self.route = r

    def _send_packet(self, pkt: bytes) -> bool:
        with self._lock:
            sock = self._sock
        if sock is None:
            try:
                sock = socket.create_connection((self.robot_ip, LCD_TCP_PORT), timeout=3.0)
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                sock.settimeout(3.0)
                with self._lock:
                    self._sock = sock
            except OSError:
                return False
        try:
            sock.sendall(pkt)
            return True
        except OSError:
            with self._lock:
                if self._sock is sock:
                    self._sock = None
            try:
                sock.close()
            except OSError:
                pass
            return False

    def _sender_loop(self) -> None:
        """Dedicated non-blocking keepalive sender (0.75s) so ESP32's 2s SO_RCVTIMEO never triggers."""
        try:
            while not self.stop_event.is_set():
                with self._lock:
                    pkt = self._latest_pkt
                if pkt is not None:
                    self._send_packet(pkt)
                self._send_event.wait(timeout=0.75)
                self._send_event.clear()
        finally:
            self.active = False

    def _worker_loop(self) -> None:
        """Background GPS + tile + OSRM route renderer (never blocks TCP keepalive!)."""
        last_gps_ts = 0.0
        last_route_ts = 0.0
        first_rendered = False
        try:
            while not self.stop_event.is_set():
                now = time.monotonic()
                need_render = self.redraw_event.is_set() or not first_rendered
                self.redraw_event.clear()

                if now - last_gps_ts >= 4.0 or last_gps_ts == 0.0:
                    old_lat, old_lon = self.lat, self.lon
                    self._poll_location()
                    last_gps_ts = time.monotonic()
                    if haversine_m(old_lat, old_lon, self.lat, self.lon) >= 3.0 or not first_rendered:
                        need_render = True

                # Render initial map immediately BEFORE slow OSRM route so robot shows map in <1s
                if need_render and not first_rendered:
                    try:
                        jpg = render_map_frame_jpeg(
                            lat=self.lat,
                            lon=self.lon,
                            zoom=self.zoom,
                            width=self.screen_width,
                            height=self.screen_height,
                            route=self.route,
                            dest_name=(self.dest_coord or {}).get("name") or self.destination,
                            speed_kmh=self.speed_kmh,
                            bearing=self.bearing,
                            gps_source=self.gps_source,
                            area_label=self.area_label,
                            gps_permission_needed=self.gps_permission_needed,
                        )
                        with self._lock:
                            self._latest_jpg = jpg
                            self._latest_pkt = _pack_mjpeg(jpg)
                        first_rendered = True
                        self._send_event.set()
                    except Exception:
                        pass

                if self.destination and (self.route is None or now - last_route_ts >= 15.0):
                    self._update_route_if_needed()
                    last_route_ts = time.monotonic()
                    need_render = True

                if need_render:
                    try:
                        jpg = render_map_frame_jpeg(
                            lat=self.lat,
                            lon=self.lon,
                            zoom=self.zoom,
                            width=self.screen_width,
                            height=self.screen_height,
                            route=self.route,
                            dest_name=(self.dest_coord or {}).get("name") or self.destination,
                            speed_kmh=self.speed_kmh,
                            bearing=self.bearing,
                            gps_source=self.gps_source,
                            area_label=self.area_label,
                            gps_permission_needed=self.gps_permission_needed,
                        )
                        with self._lock:
                            self._latest_jpg = jpg
                            self._latest_pkt = _pack_mjpeg(jpg)
                        first_rendered = True
                        self._send_event.set()
                    except Exception:
                        pass

                self.redraw_event.wait(timeout=1.5)
        finally:
            self.active = False


# ---------------------------------------------------------------------------
# Public API (used by music_server.py & voice commands)
# ---------------------------------------------------------------------------

def start_map(
    robot_ip: str,
    screen_width: int = 284,
    screen_height: int = 240,
    zoom: int = DEFAULT_ZOOM,
    destination: str = "",
) -> dict:
    global _ACTIVE_NAV
    ip = str(robot_ip or "").strip()
    if not ip:
        return {"ok": False, "error": "Chưa có địa chỉ IP Robot."}

    # Stop any active OLED/LCD video first so TCP :8891 is free
    try:
        import oled_local_worker
        oled_local_worker.stop_local_stream()
    except Exception:
        pass

    with _STATE_LOCK:
        if _ACTIVE_NAV is not None:
            _ACTIVE_NAV.stop()
            _ACTIVE_NAV = None
        sess = _MapSession(
            robot_ip=ip,
            screen_width=screen_width,
            screen_height=screen_height,
            zoom=zoom,
            destination=destination,
        )
        _ACTIVE_NAV = sess
        sess.start()

    msg = f"Đang chỉ đường tới {destination} trên màn hình robot." if destination else "Đã mở bản đồ Google Maps trên màn hình robot."
    return {
        "ok": True,
        "active": True,
        "robot_ip": ip,
        "zoom": sess.zoom,
        "destination": destination,
        "message": msg,
    }


def stop_map() -> dict:
    global _ACTIVE_NAV
    with _STATE_LOCK:
        sess = _ACTIVE_NAV
        _ACTIVE_NAV = None
    if sess is not None:
        sess.stop()
        return {"ok": True, "active": False, "message": "Đã tắt bản đồ trên robot."}
    return {"ok": True, "active": False, "message": "Bản đồ hiện không bật."}


def set_map_zoom(delta: int = 0, zoom: int | None = None) -> dict:
    with _STATE_LOCK:
        sess = _ACTIVE_NAV
    if sess is None or not sess.active:
        return {"ok": False, "error": "Bản đồ chưa bật."}
    target = int(zoom) if zoom is not None else (sess.zoom + int(delta))
    new_z = sess.set_zoom(target)
    return {"ok": True, "zoom": new_z, "message": f"Đã chỉnh zoom bản đồ mức {new_z}."}


def push_manual_location(lat: float, lon: float, speed_kmh: float = 0.0, bearing: float = 0.0, label: str = "") -> dict:
    global _MANUAL_LOC
    with _STATE_LOCK:
        _MANUAL_LOC = {
            "lat": float(lat),
            "lon": float(lon),
            "speed_kmh": max(0.0, float(speed_kmh)),
            "bearing": float(bearing),
            "label": str(label or "").strip(),
            "ts": time.monotonic(),
        }
        sess = _ACTIVE_NAV
    if sess is not None and sess.active:
        sess.redraw_event.set()
    return {"ok": True, "lat": float(lat), "lon": float(lon)}


def get_latest_map_jpeg() -> bytes | None:
    with _STATE_LOCK:
        sess = _ACTIVE_NAV
    if sess is None or not sess.active:
        return None
    with sess._lock:
        return sess._latest_jpg


def get_map_status() -> dict:
    with _STATE_LOCK:
        sess = _ACTIVE_NAV
    if sess is None or not sess.active:
        return {"active": False}
    route_info = None
    if sess.route:
        route_info = {
            "distance": format_distance_vi(sess.route.get("distance_m") or 0.0),
            "duration": format_duration_vi(sess.route.get("duration_s") or 0.0),
            "next_instruction": f"{sess.route.get('next_arrow', '↑')} {sess.route.get('next_text', '')}".strip(),
        }
    with sess._lock:
        has_preview = sess._latest_jpg is not None
    return {
        "active": True,
        "has_preview": has_preview,
        "lat": round(sess.lat, 6),
        "lon": round(sess.lon, 6),
        "zoom": sess.zoom,
        "speed_kmh": round(sess.speed_kmh, 1),
        "gps_source": sess.gps_source,
        "gps_permission_needed": sess.gps_permission_needed,
        "area_label": sess.area_label,
        "destination": (sess.dest_coord or {}).get("name") or sess.destination,
        "route": route_info,
    }
