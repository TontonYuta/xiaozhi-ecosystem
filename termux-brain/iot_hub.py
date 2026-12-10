"""Modular Smart Home IoT Hub (Home Assistant + Local Wi-Fi LAN: Tasmota, Shelly, ESPHome, Webhook).

Cleanly separated architecture (100% Python stdlib, zero heavy dependencies):
1. Config & Device Registry (`iot_config.json`)
2. Home Assistant REST Driver (`_ha_request`, `sync_home_assistant_devices`)
3. Local LAN Drivers (Tasmota HTTP, Shelly Gen1/Gen2, ESPHome REST, Generic HTTP Webhook)
4. LAN Auto-Discovery (`discover_iot_hubs` — finds Home Assistant :8123 on local subnet)
5. High-level Voice & HTTP Facade (`iot_control`, `get_iot_status`, `control_all_lights`)
"""

from __future__ import annotations

import concurrent.futures
import json
import os
import socket
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
IOT_CONFIG_PATH = os.path.join(BASE_DIR, "iot_config.json")


def _norm(s: str) -> str:
    s = str(s or "").replace("đ", "d").replace("Đ", "D")
    return "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn").lower().strip()


# ---------------------------------------------------------------------------
# 1. Config & Device Registry Persistence
# ---------------------------------------------------------------------------


def load_iot_config() -> dict[str, Any]:
    default: dict[str, Any] = {
        "ha_url": os.environ.get("HA_URL", "").strip().rstrip("/"),
        "ha_token": os.environ.get("HA_TOKEN", "").strip(),
        "devices": [],
    }
    try:
        if os.path.isfile(IOT_CONFIG_PATH):
            with open(IOT_CONFIG_PATH, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                default.update(data)
    except Exception:
        pass
    return default


def save_iot_config(cfg: dict[str, Any]) -> None:
    try:
        with open(IOT_CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# 2. Home Assistant REST Driver
# ---------------------------------------------------------------------------


def _ha_request(
    ha_url: str,
    ha_token: str,
    path: str,
    *,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    timeout: float = 4.0,
) -> tuple[bool, Any]:
    if not ha_url or not ha_token:
        return False, "Chưa cấu hình Home Assistant URL/Token"
    url = f"{ha_url.rstrip('/')}{path}"
    headers = {
        "Authorization": f"Bearer {ha_token}",
        "Content-Type": "application/json",
    }
    raw = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=raw, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            txt = resp.read().decode("utf-8", errors="ignore")
            return True, (json.loads(txt) if txt else {})
    except urllib.error.HTTPError as exc:
        return False, f"HA HTTP {exc.code}"
    except Exception as exc:
        return False, str(exc)


def sync_home_assistant_devices(cfg: dict[str, Any], *, ha_fn=_ha_request) -> tuple[bool, str, list[dict[str, Any]]]:
    """Pull lights, switches, fans, covers, and sensors from Home Assistant."""
    ok, data = ha_fn(cfg.get("ha_url", ""), cfg.get("ha_token", ""), "/api/states", method="GET")
    if not ok or not isinstance(data, list):
        return False, f"Không đồng bộ được Home Assistant: {data}", []

    keep_domains = {"light", "switch", "fan", "cover", "sensor"}
    ha_devices: list[dict[str, Any]] = []
    for st in data:
        eid = str(st.get("entity_id") or "")
        if "." not in eid:
            continue
        domain = eid.split(".", 1)[0]
        if domain not in keep_domains:
            continue
        attrs = st.get("attributes") or {}
        if domain == "sensor" and attrs.get("device_class") not in ("temperature", "humidity", "power", "battery"):
            continue
        name = str(attrs.get("friendly_name") or eid).strip()
        unit = str(attrs.get("unit_of_measurement") or "")
        ha_devices.append({
            "id": eid,
            "name": name,
            "type": domain,
            "driver": "home_assistant",
            "state": str(st.get("state") or "unknown"),
            "unit": unit,
        })

    # Merge: keep user-added local devices + replace HA devices
    local_only = [d for d in (cfg.get("devices") or []) if d.get("driver") != "home_assistant"]
    cfg["devices"] = local_only + ha_devices
    save_iot_config(cfg)
    return True, f"Đã đồng bộ {len(ha_devices)} thiết bị từ Home Assistant.", ha_devices


# ---------------------------------------------------------------------------
# 3. Local Wi-Fi Drivers (Tasmota / Shelly / ESPHome / Webhook)
# ---------------------------------------------------------------------------


def _http_call(url: str, *, method: str = "GET", payload: dict[str, Any] | None = None, timeout: float = 3.5) -> tuple[bool, str]:
    headers = {"Content-Type": "application/json"} if payload is not None else {}
    raw = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=raw, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return (200 <= resp.status < 300), resp.read().decode("utf-8", errors="ignore")[:200]
    except Exception as exc:
        return False, str(exc)


def _control_local_device(dev: dict[str, Any], action: str, *, brightness: int | None = None, http_fn=_http_call) -> tuple[bool, str]:
    driver = str(dev.get("driver") or "webhook").lower()
    ip = str(dev.get("ip") or "").strip()
    ch = str(dev.get("channel") or "0").strip()
    act = action.lower().strip()

    if driver == "tasmota":
        if not ip:
            return False, "Thiếu IP thiết bị Tasmota"
        if brightness is not None:
            cmnd = f"Dimmer {max(0, min(100, int(brightness)))}"
        else:
            pwr = {"on": "On", "off": "Off", "toggle": "Toggle"}.get(act, "Toggle")
            idx = "" if ch in ("", "0", "1") else ch
            cmnd = f"Power{idx} {pwr}"
        url = f"http://{ip}/cm?cmnd={urllib.parse.quote(cmnd)}"
        return http_fn(url, method="GET")

    if driver == "shelly":
        if not ip:
            return False, "Thiếu IP thiết bị Shelly"
        turn = {"on": "on", "off": "off", "toggle": "toggle"}.get(act, "toggle")
        qs = f"turn={turn}"
        if brightness is not None:
            qs += f"&brightness={max(0, min(100, int(brightness)))}"
        endpoint = "light" if dev.get("type") == "light" else "relay"
        url = f"http://{ip}/{endpoint}/{ch}?{qs}"
        return http_fn(url, method="GET")

    if driver == "esphome":
        if not ip:
            return False, "Thiếu IP thiết bị ESPHome"
        domain = "light" if dev.get("type") == "light" else "switch"
        obj_id = str(dev.get("entity_id") or dev.get("id") or "relay")
        cmd = {"on": "turn_on", "off": "turn_off", "toggle": "toggle"}.get(act, "toggle")
        url = f"http://{ip}/{domain}/{obj_id}/{cmd}"
        if brightness is not None and domain == "light":
            url += f"?brightness={round(max(0, min(100, int(brightness))) * 255 / 100)}"
        return http_fn(url, method="POST")

    # Generic HTTP Webhook
    url = str(dev.get("on_url") if act == "on" else dev.get("off_url") or dev.get("on_url") or "").strip()
    if not url:
        return False, f"Thiết bị '{dev.get('name')}' chưa có URL điều khiển"
    return http_fn(url, method="GET")


# ---------------------------------------------------------------------------
# 4. LAN Auto-Discovery (Home Assistant :8123)
# ---------------------------------------------------------------------------


def _local_subnet_prefix() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        parts = ip.split(".")
        if len(parts) == 4:
            return ".".join(parts[:3])
    except Exception:
        pass
    finally:
        s.close()
    return "192.168.1"


def discover_iot_hubs(subnet_prefix: str | None = None) -> list[dict[str, Any]]:
    """Fast scan of local Wi-Fi subnet for Home Assistant (:8123) & ESPHome (:6052)."""
    prefix = subnet_prefix or _local_subnet_prefix()
    ports = ((8123, "Home Assistant"), (6052, "ESPHome"))

    def _probe(i: int) -> list[dict[str, Any]]:
        ip = f"{prefix}.{i}"
        hits: list[dict[str, Any]] = []
        for port, label in ports:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(0.25)
            try:
                sock.connect((ip, port))
                hits.append({"ip": ip, "port": port, "type": label, "url": f"http://{ip}:{port}"})
            except Exception:
                pass
            finally:
                sock.close()
        return hits

    found: list[dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=48) as ex:
        for res in ex.map(_probe, range(1, 255)):
            found.extend(res)
    return found


# ---------------------------------------------------------------------------
# 5. High-level Voice & HTTP Facade
# ---------------------------------------------------------------------------


def get_iot_status() -> dict[str, Any]:
    cfg = load_iot_config()
    devices = cfg.get("devices") or []
    return {
        "ok": True,
        "ha_configured": bool(cfg.get("ha_url") and cfg.get("ha_token")),
        "ha_url": cfg.get("ha_url", ""),
        "count": len(devices),
        "devices": devices,
    }


def _find_device(devices: list[dict[str, Any]], query: str) -> dict[str, Any] | None:
    q = _norm(query)
    if not q:
        return None
    for d in devices:
        if q == _norm(d.get("id", "")) or q == _norm(d.get("name", "")):
            return d
    for d in devices:
        if q in _norm(d.get("name", "")) or q in _norm(d.get("id", "")):
            return d
    return None


def control_all_lights(action: str, *, brightness: int | None = None, ha_fn=_ha_request, http_fn=_http_call) -> dict[str, Any]:
    """Turn ON/OFF or dim ALL registered lights (used by Smart Scenes & Voice)."""
    cfg = load_iot_config()
    lights = [d for d in (cfg.get("devices") or []) if d.get("type") == "light"]
    if not lights:
        return {"ok": False, "count": 0, "message": "Chưa có đèn thông minh nào được kết nối."}
    ok_n = 0
    for d in lights:
        res = _execute_device_action(cfg, d, action, brightness=brightness, ha_fn=ha_fn, http_fn=http_fn)
        if res.get("ok"):
            ok_n += 1
    save_iot_config(cfg)
    lbl = "bật" if action == "on" else ("tắt" if action == "off" else f"đặt {brightness}%")
    return {"ok": ok_n > 0, "count": ok_n, "message": f"Đã {lbl} {ok_n}/{len(lights)} đèn thông minh."}


def _execute_device_action(
    cfg: dict[str, Any],
    dev: dict[str, Any],
    action: str,
    *,
    brightness: int | None = None,
    ha_fn=_ha_request,
    http_fn=_http_call,
) -> dict[str, Any]:
    act = action.lower().strip()
    driver = str(dev.get("driver") or "webhook").lower()
    dtype = str(dev.get("type") or "switch").lower()
    name = str(dev.get("name") or dev.get("id") or "Thiết bị")

    if driver == "home_assistant":
        if dtype == "cover":
            svc = "open_cover" if act in ("on", "open", "mở") else ("close_cover" if act in ("off", "close", "đóng") else "toggle")
        else:
            svc = "turn_on" if act in ("on", "bật") else ("turn_off" if act in ("off", "tắt") else "toggle")
        payload: dict[str, Any] = {"entity_id": dev["id"]}
        if brightness is not None and dtype == "light" and svc == "turn_on":
            payload["brightness_pct"] = max(1, min(100, int(brightness)))
        ok, resp = ha_fn(cfg.get("ha_url", ""), cfg.get("ha_token", ""), f"/api/services/{dtype}/{svc}", method="POST", payload=payload)
        if not ok:
            return {"ok": False, "message": f"Lỗi điều khiển {name} qua Home Assistant: {resp}"}
        dev["state"] = "on" if svc in ("turn_on", "open_cover") else ("off" if svc in ("turn_off", "close_cover") else ("off" if dev.get("state") == "on" else "on"))
        return {"ok": True, "device": dev, "message": f"Đã {('bật' if dev['state']=='on' else 'tắt')} {name}." + (f" (độ sáng {brightness}%)" if brightness is not None else "")}

    ok, err = _control_local_device(dev, act, brightness=brightness, http_fn=http_fn)
    if not ok:
        return {"ok": False, "message": f"Không điều khiển được {name}: {err}"}
    dev["state"] = "on" if act == "on" else ("off" if act == "off" else ("off" if dev.get("state") == "on" else "on"))
    return {"ok": True, "device": dev, "message": f"Đã {('bật' if dev['state']=='on' else 'tắt')} {name} ({driver})."}


def iot_control(
    arguments: dict[str, Any],
    *,
    ha_fn=_ha_request,
    http_fn=_http_call,
    discover_fn=discover_iot_hubs,
) -> dict[str, Any]:
    """Unified Voice MCP & HTTP entrypoint for Smart Home IoT."""
    cfg = load_iot_config()
    action = str(arguments.get("action") or "").strip().lower()
    target = str(arguments.get("target") or arguments.get("name") or "").strip()

    if action == "list":
        devs = cfg.get("devices") or []
        if not devs:
            return {"ok": True, "devices": [], "message": "Chưa có thiết bị nhà thông minh nào. Hãy kết nối Home Assistant hoặc thêm đèn/ổ cắm Wi-Fi trong Tab Thiết bị → Nhà IoT."}
        summary = ", ".join(f"{d['name']} ({d.get('state', '?')}{d.get('unit', '')})" for d in devs[:12])
        return {"ok": True, "devices": devs, "message": f"Có {len(devs)} thiết bị IoT: {summary}."}

    if action == "discover":
        hubs = discover_fn()
        if not hubs:
            return {"ok": False, "hubs": [], "message": "Không tìm thấy Home Assistant (:8123) hoặc ESPHome (:6052) trên mạng Wi-Fi hiện tại."}
        names = ", ".join(f"{h['type']} ({h['url']})" for h in hubs)
        return {"ok": True, "hubs": hubs, "message": f"Đã tìm thấy: {names}."}

    if action == "configure_ha":
        url = str(arguments.get("ha_url") or "").strip().rstrip("/")
        tok = str(arguments.get("ha_token") or "").strip()
        if not url or not tok:
            return {"ok": False, "message": "Thiếu địa chỉ Home Assistant (VD: http://192.168.1.100:8123) hoặc Long-Lived Token."}
        cfg["ha_url"] = url
        cfg["ha_token"] = tok
        save_iot_config(cfg)
        ok, msg, devs = sync_home_assistant_devices(cfg, ha_fn=ha_fn)
        return {"ok": ok, "message": msg, "devices": devs}

    if action == "sync_ha":
        ok, msg, devs = sync_home_assistant_devices(cfg, ha_fn=ha_fn)
        return {"ok": ok, "message": msg, "devices": devs}

    if action == "add_device":
        name = str(arguments.get("name") or target).strip()
        driver = str(arguments.get("driver") or "tasmota").strip().lower()
        dtype = str(arguments.get("type") or "light").strip().lower()
        ip = str(arguments.get("ip") or "").strip()
        if not name:
            return {"ok": False, "message": "Thiếu tên thiết bị cần thêm (VD: Đèn phòng ngủ)."}
        if driver in ("tasmota", "shelly", "esphome") and not ip:
            return {"ok": False, "message": f"Thiếu địa chỉ IP của thiết bị {driver}."}
        dev_id = f"{driver}_{_norm(name).replace(' ', '_')}"
        entry: dict[str, Any] = {
            "id": dev_id,
            "name": name,
            "type": dtype,
            "driver": driver,
            "ip": ip,
            "channel": str(arguments.get("channel") or "0"),
            "entity_id": str(arguments.get("entity_id") or ""),
            "on_url": str(arguments.get("on_url") or ""),
            "off_url": str(arguments.get("off_url") or ""),
            "state": "off",
        }
        devs = [d for d in (cfg.get("devices") or []) if d.get("id") != dev_id]
        devs.append(entry)
        cfg["devices"] = devs
        save_iot_config(cfg)
        return {"ok": True, "device": entry, "devices": devs, "message": f"Đã thêm thiết bị '{name}' ({driver})."}

    if action == "remove_device":
        dev = _find_device(cfg.get("devices") or [], target)
        if not dev:
            return {"ok": False, "message": f"Không tìm thấy thiết bị '{target}' để xóa."}
        cfg["devices"] = [d for d in cfg["devices"] if d.get("id") != dev.get("id")]
        save_iot_config(cfg)
        return {"ok": True, "devices": cfg["devices"], "message": f"Đã xóa thiết bị '{dev['name']}'."}

    if action == "sensors":
        sensors = [d for d in (cfg.get("devices") or []) if d.get("type") == "sensor"]
        if not sensors:
            return {"ok": True, "sensors": [], "message": "Chưa có cảm biến nhiệt độ/độ ẩm nào được kết nối."}
        txt = ", ".join(f"{s['name']}: {s.get('state', '?')}{s.get('unit', '')}" for s in sensors)
        return {"ok": True, "sensors": sensors, "message": f"Cảm biến nhà thông minh: {txt}."}

    # Control actions: on / off / toggle / dim / open / close
    act_alias = {
        "bật": "on", "mở": "on", "open": "on", "on": "on",
        "tắt": "off", "đóng": "off", "close": "off", "off": "off",
        "toggle": "toggle", "đảo": "toggle", "dim": "on",
    }
    norm_act = act_alias.get(action, action)
    if norm_act not in ("on", "off", "toggle"):
        return {"ok": False, "message": "Hành động IoT hợp lệ: on, off, toggle, list, sensors, discover, configure_ha, sync_ha, add_device, remove_device."}

    brightness = None
    if arguments.get("brightness") is not None and str(arguments.get("brightness")).strip() != "":
        try:
            brightness = max(0, min(100, int(float(arguments["brightness"]))))
        except Exception:
            pass

    if _norm(target) in ("tat ca den", "het den", "all lights", "moi den", "all"):
        return control_all_lights(norm_act, brightness=brightness, ha_fn=ha_fn, http_fn=http_fn)

    dev = _find_device(cfg.get("devices") or [], target)
    if not dev:
        return {"ok": False, "message": f"Không tìm thấy thiết bị nhà thông minh '{target}'. Hãy thêm thiết bị trong Tab Thiết bị → Nhà IoT."}
    res = _execute_device_action(cfg, dev, norm_act, brightness=brightness, ha_fn=ha_fn, http_fn=http_fn)
    if res.get("ok"):
        save_iot_config(cfg)
    return res
