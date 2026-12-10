"""Mi 10S AI Vision Eye (`termux-camera-photo` + Gemini / OpenAI-compatible Vision AI).

Cleanly separated modular architecture:
1. Config Layer (`vision_config.json` + `.env` fallback for `GEMINI_API_KEY` / `VISION_API_KEY`)
2. Camera Capture Layer (`capture_photo` via `termux-camera-photo` + Pillow 1024px JPEG compression)
3. Vision AI Provider Layer:
   - Google Gemini Vision API (`gemini-2.5-flash`, fallback `gemini-2.0-flash`)
   - OpenAI-compatible Vision API (OpenAI / OpenRouter / Groq / Ollama local LLaVA)
4. High-level Voice MCP & HTTP Facade (`vision_see`, `get_vision_status`)
"""

from __future__ import annotations

import base64
import io
import json
import os
import subprocess
import time
import urllib.error
import urllib.request
from typing import Any

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
VISION_CONFIG_PATH = os.path.join(BASE_DIR, "vision_config.json")
LAST_PHOTO_PATH = os.path.join(BASE_DIR, "last_vision.jpg")
ENV_PATH = os.path.join(BASE_DIR, ".env")

MODE_PROMPTS: dict[str, str] = {
    "general": (
        "Bạn là mắt AI của robot Xiaozhi. Hãy quan sát ảnh và trả lời câu hỏi của người dùng "
        "bằng tiếng Việt tự nhiên, ngắn gọn (2-4 câu) để robot đọc thành tiếng rõ ràng."
    ),
    "medicine": (
        "Bạn là trợ lý dược sĩ. Hãy đọc kỹ vỉ thuốc / hộp thuốc / đơn thuốc trong ảnh: "
        "nêu tên thuốc, hoạt chất, hàm lượng, công dụng chính và lưu ý an toàn quan trọng bằng tiếng Việt ngắn gọn. "
        "Luôn nhắc kiểm tra lại với bác sĩ/dược sĩ trước khi dùng."
    ),
    "translate": (
        "Hãy đọc toàn bộ chữ quan trọng trong ảnh và dịch mượt mà, chính xác sang tiếng Việt."
    ),
    "ocr": (
        "Hãy trích xuất chính xác chữ, con số, tổng tiền hoặc thông tin chính trong ảnh bằng tiếng Việt gọn gàng."
    ),
}


def _read_env_key(key: str) -> str:
    val = os.environ.get(key, "").strip()
    if val:
        return val
    if os.path.isfile(ENV_PATH):
        try:
            with open(ENV_PATH, encoding="utf-8") as f:
                for line in f:
                    s = line.strip()
                    if s and not s.startswith("#") and "=" in s:
                        k, v = s.split("=", 1)
                        if k.strip() == key:
                            return v.strip().strip('"').strip("'")
        except Exception:
            pass
    return ""


def load_vision_config() -> dict[str, Any]:
    default: dict[str, Any] = {
        "gemini_api_key": _read_env_key("GEMINI_API_KEY"),
        "gemini_model": _read_env_key("GEMINI_VISION_MODEL") or "gemini-2.5-flash",
        "openai_api_url": _read_env_key("VISION_API_URL"),
        "openai_api_key": _read_env_key("VISION_API_KEY") or _read_env_key("OPENAI_API_KEY"),
        "openai_model": _read_env_key("VISION_MODEL") or "gpt-4o-mini",
        "default_camera": "0",
    }
    try:
        if os.path.isfile(VISION_CONFIG_PATH):
            with open(VISION_CONFIG_PATH, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                for k, v in data.items():
                    if v is not None and str(v).strip() != "":
                        default[k] = v
    except Exception:
        pass
    return default


def save_vision_config(updates: dict[str, Any]) -> dict[str, Any]:
    cfg = load_vision_config()
    for k in ("gemini_api_key", "gemini_model", "openai_api_url", "openai_api_key", "openai_model", "default_camera"):
        if k in updates and updates[k] is not None:
            cfg[k] = str(updates[k]).strip()
    try:
        with open(VISION_CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except Exception:
        pass
    return cfg


def _run_cam_cmd(cmd: list[str], timeout: int = 12) -> tuple[int, str]:
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        out = (res.stdout or res.stderr or "").strip()
        return res.returncode, out
    except FileNotFoundError:
        return 127, f"Thiếu lệnh {cmd[0]} (chưa cài Termux:API)"
    except subprocess.TimeoutExpired:
        return 124, "Camera phản hồi quá lâu (hãy cấp quyền Camera cho Termux:API)"
    except Exception as exc:
        return 1, str(exc)


def _compress_jpeg(raw_bytes: bytes, max_side: int = 1024, quality: int = 80) -> bytes:
    """Resize large 4K Mi 10S photos down to ~1024px JPEG (~60-120KB) for fast Vision upload."""
    try:
        from PIL import Image, ImageOps
        img = Image.open(io.BytesIO(raw_bytes))
        img = ImageOps.exif_transpose(img).convert("RGB")
        if max(img.size) > max_side:
            img.thumbnail((max_side, max_side))
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=quality, optimize=True)
        return buf.getvalue()
    except Exception:
        return raw_bytes


def capture_photo(camera_id: str = "0", *, runner=_run_cam_cmd, out_path: str | None = None) -> tuple[bool, bytes | str]:
    """Capture a real photo using Mi 10S camera (`0`=back, `1`=front)."""
    target = out_path or LAST_PHOTO_PATH
    cam = "1" if str(camera_id).strip().lower() in ("1", "front", "trước") else "0"
    rc, out = runner(["termux-camera-photo", "-c", cam, target], timeout=12)
    if rc != 0:
        return False, f"Không chụp được ảnh từ camera Mi 10S: {out}"
    if not os.path.isfile(target) or os.path.getsize(target) < 500:
        return False, "Ảnh chụp bị rỗng (hãy cấp quyền Camera cho ứng dụng Termux:API)."
    with open(target, "rb") as f:
        raw = f.read()
    comp = _compress_jpeg(raw)
    try:
        with open(target, "wb") as f:
            f.write(comp)
    except Exception:
        pass
    return True, comp


def _call_gemini_vision(api_key: str, model: str, img_bytes: bytes, prompt: str, timeout: float = 25.0) -> tuple[bool, str]:
    b64 = base64.b64encode(img_bytes).decode("ascii")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
    payload = {
        "contents": [{
            "parts": [
                {"text": prompt},
                {"inline_data": {"mime_type": "image/jpeg", "data": b64}},
            ],
        }],
        "generationConfig": {"temperature": 0.3, "maxOutputTokens": 450},
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
        cands = data.get("candidates") or []
        if cands:
            parts = ((cands[0].get("content") or {}).get("parts") or [])
            txt = "".join(str(p.get("text") or "") for p in parts).strip()
            if txt:
                return True, txt
        return False, "Gemini Vision không trả về nội dung."
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="ignore")[:200]
        return False, f"Gemini HTTP {exc.code}: {body}"
    except Exception as exc:
        return False, str(exc)


def _call_openai_vision(api_url: str, api_key: str, model: str, img_bytes: bytes, prompt: str, timeout: float = 25.0) -> tuple[bool, str]:
    b64 = base64.b64encode(img_bytes).decode("ascii")
    url = api_url.rstrip("/")
    if not url.endswith("/chat/completions"):
        url += "/chat/completions"
    payload = {
        "model": model,
        "max_tokens": 450,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
            ],
        }],
    }
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
        choices = data.get("choices") or []
        if choices:
            txt = str((choices[0].get("message") or {}).get("content") or "").strip()
            if txt:
                return True, txt
        return False, "Vision API không trả về nội dung."
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="ignore")[:200]
        return False, f"Vision HTTP {exc.code}: {body}"
    except Exception as exc:
        return False, str(exc)


def analyze_image(
    img_bytes: bytes,
    question: str = "",
    mode: str = "general",
    *,
    cfg: dict[str, Any] | None = None,
    gemini_fn=_call_gemini_vision,
    openai_fn=_call_openai_vision,
) -> tuple[bool, str, str]:
    """Analyze JPEG image bytes with Gemini Vision or OpenAI-compatible Vision API."""
    c = cfg or load_vision_config()
    sys_prompt = MODE_PROMPTS.get(mode.lower().strip(), MODE_PROMPTS["general"])
    q = str(question or "").strip()
    full_prompt = f"{sys_prompt}\nCâu hỏi của người dùng: {q}" if q else sys_prompt

    g_key = str(c.get("gemini_api_key") or "").strip()
    if g_key:
        ok, txt = gemini_fn(g_key, str(c.get("gemini_model") or "gemini-2.5-flash"), img_bytes, full_prompt)
        if ok:
            return True, txt, "gemini"
        return False, txt, "gemini"

    o_url = str(c.get("openai_api_url") or "").strip()
    o_key = str(c.get("openai_api_key") or "").strip()
    if o_url or o_key:
        url = o_url or "https://api.openai.com/v1/chat/completions"
        ok, txt = openai_fn(url, o_key, str(c.get("openai_model") or "gpt-4o-mini"), img_bytes, full_prompt)
        return ok, txt, "openai"

    return (
        False,
        "Đã chụp xong ảnh từ camera Mi 10S! Để AI đọc và phân tích ảnh, hãy nhập 1 API Key miễn phí (Gemini AI Studio hoặc OpenAI/Groq) trong mục Mắt AI ở Tab Trợ lý.",
        "none",
    )


def get_vision_status() -> dict[str, Any]:
    cfg = load_vision_config()
    has_photo = os.path.isfile(LAST_PHOTO_PATH) and os.path.getsize(LAST_PHOTO_PATH) > 500
    photo_ts = int(os.path.getmtime(LAST_PHOTO_PATH)) if has_photo else 0
    provider = "gemini" if cfg.get("gemini_api_key") else ("openai" if (cfg.get("openai_api_key") or cfg.get("openai_api_url")) else "none")
    return {
        "ok": True,
        "ai_configured": provider != "none",
        "provider": provider,
        "has_photo": has_photo,
        "photo_ts": photo_ts,
        "default_camera": str(cfg.get("default_camera") or "0"),
    }


def vision_see(
    arguments: dict[str, Any],
    *,
    cam_runner=_run_cam_cmd,
    gemini_fn=_call_gemini_vision,
    openai_fn=_call_openai_vision,
    photo_path: str | None = None,
) -> dict[str, Any]:
    """Unified Voice MCP & HTTP entrypoint for Mi 10S AI Vision Eye."""
    t0 = time.monotonic()
    cfg = load_vision_config()
    question = str(arguments.get("question") or arguments.get("query") or "").strip()
    mode = str(arguments.get("mode") or "general").strip().lower()
    cam = str(arguments.get("camera") or cfg.get("default_camera") or "0").strip()

    # Auto-detect mode from Vietnamese question if mode not explicitly set
    ql = question.lower()
    if mode == "general":
        if any(k in ql for k in ("thuốc", "đơn thuốc", "vỉ thuốc", "liều dùng", "hoạt chất")):
            mode = "medicine"
        elif any(k in ql for k in ("dịch", "tiếng anh", "tiếng trung", "tiếng nhật")):
            mode = "translate"
        elif any(k in ql for k in ("hóa đơn", "số tiền", "đọc chữ", "mã số", "ocr")):
            mode = "ocr"

    # Support either direct base64 upload from browser OR real Mi 10S camera capture
    b64_in = str(arguments.get("image_b64") or "").strip()
    target_path = photo_path or LAST_PHOTO_PATH
    if b64_in:
        if "," in b64_in:
            b64_in = b64_in.split(",", 1)[1]
        try:
            img_bytes = _compress_jpeg(base64.b64decode(b64_in))
            with open(target_path, "wb") as f:
                f.write(img_bytes)
        except Exception as exc:
            return {"ok": False, "message": f"Ảnh tải lên không hợp lệ: {exc}"}
    else:
        ok_cap, cap_res = capture_photo(camera_id=cam, runner=cam_runner, out_path=target_path)
        if not ok_cap:
            return {"ok": False, "captured": False, "message": str(cap_res)}
        img_bytes = cap_res  # type: ignore[assignment]

    ok_ai, answer, provider = analyze_image(img_bytes, question=question, mode=mode, cfg=cfg, gemini_fn=gemini_fn, openai_fn=openai_fn)
    elapsed_ms = int((time.monotonic() - t0) * 1000)
    return {
        "ok": ok_ai,
        "captured": True,
        "mode": mode,
        "provider": provider,
        "elapsed_ms": elapsed_ms,
        "photo_url": f"/api/vision/last.jpg?t={int(time.time())}",
        "message": answer,
    }
