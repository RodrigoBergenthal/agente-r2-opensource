"""
Screen & webcam capture for JARVIS vision.

Provides the two capture entry points main.py uses — `_capture_screen()` and
`_capture_camera()` — plus their helpers (compression, camera auto-detection,
config access). main.py grabs a frame here on demand, then injects it into the
main Gemini Live session; there is no separate vision session here.
"""
from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import numpy as np

from core.lazyimport import LazyModule, installed

# OpenCV is 224 ms and is only ever touched by the webcam path — see
# core/lazyimport.py. Screen capture, which is what this action does on almost
# every call, never reaches it. numpy above stays eager: main.py already
# imports it for audio, so it is in memory before this file is read.
_CV2 = installed("cv2")

cv2 = LazyModule("cv2")

try:
    import mss
    import mss.tools
    _MSS = True
except ImportError:
    _MSS = False

try:
    import PIL.Image
    import PIL.ImageDraw
    import PIL.ImageFont
    _PIL = True
except ImportError:
    _PIL = False


def _base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


_BASE        = _base_dir()
_CONFIG_PATH = _BASE / "config" / "api_keys.json"


def _load_config() -> dict:
    try:
        return json.loads(_CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_config_key(key: str, value) -> None:
    try:
        cfg = _load_config()
        cfg[key] = value
        _CONFIG_PATH.write_text(json.dumps(cfg, indent=4), encoding="utf-8")
    except Exception as e:
        print(f"[Vision] ⚠️  Could not save config key '{key}': {e}")


def _get_os() -> str:
    return _load_config().get("os_system", "windows").lower()


_IMG_MAX_W = 1280
_IMG_MAX_H = 720
_JPEG_Q    = 82


def _compress(img_bytes: bytes, source_format: str = "PNG") -> tuple[bytes, str]:
    if not _PIL:
        return img_bytes, f"image/{source_format.lower()}"

    try:
        img = PIL.Image.open(io.BytesIO(img_bytes)).convert("RGB")
        img.thumbnail((_IMG_MAX_W, _IMG_MAX_H), PIL.Image.BILINEAR)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=_JPEG_Q, optimize=False)
        return buf.getvalue(), "image/jpeg"
    except Exception as e:
        print(f"[Vision] ⚠️  Image compress failed: {e}")
        return img_bytes, f"image/{source_format.lower()}"


def _ensure_per_monitor_dpi() -> None:
    """See each display in its own pixels.

    A 4K monitor at 150% and a 1080p monitor at 100% report the wrong size
    when the process is DPI-unaware, and a click mapped from that image lands
    off the control. Awareness has to be set before the first grab.
    """
    if sys.platform != "win32":
        return
    import ctypes
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def _mss_instance():
    """mss.mss() is deprecated; MSS() is the same grabber under the new name."""
    factory = getattr(mss, "MSS", None) or mss.mss
    return factory()


def _shot_image(shot) -> "PIL.Image.Image":
    return PIL.Image.frombytes("RGB", shot.size, shot.rgb)


def _fit(img: "PIL.Image.Image", max_w: int, max_h: int) -> "PIL.Image.Image":
    """Scale one screen down to a budget. A 4K frame and a 1080p frame each
    keep their own scale, so neither is crushed to make the other fit."""
    scale = min(max_w / img.width, max_h / img.height, 1)
    if scale >= 1:
        return img
    size = (max(1, int(img.width * scale)), max(1, int(img.height * scale)))
    resample = getattr(PIL.Image, "Resampling", PIL.Image).LANCZOS
    return img.resize(size, resample)


def _real_monitors(sct) -> list[dict]:
    monitors = sct.monitors          # [0] = all combined, [1..n] = real screens
    reals = list(monitors[1:] if len(monitors) > 1 else monitors[:1])
    if not reals and monitors:
        reals = [monitors[0]]
    return reals


def _primary(monitors: list[dict]) -> dict:
    for mon in monitors:
        if mon.get("is_primary"):
            return mon
        if int(mon.get("left", 0)) == 0 and int(mon.get("top", 0)) == 0:
            return mon
    return monitors[0]


def _screen_place(mon: dict, primary: dict) -> str:
    """Where this monitor sits relative to the primary, in plain words."""
    if mon["left"] == primary["left"] and mon["top"] == primary["top"]:
        return "primary"
    parts = []
    if mon["top"] + mon["height"] <= primary["top"] + 40:
        parts.append("above the primary")
    elif mon["top"] >= primary["top"] + primary["height"] - 40:
        parts.append("below the primary")
    if mon["left"] + mon["width"] <= primary["left"] + 40:
        parts.append("left of the primary")
    elif mon["left"] >= primary["left"] + primary["width"] - 40:
        parts.append("right of the primary")
    return ", ".join(parts) or "another screen"


def list_displays() -> list[dict]:
    """Every attached monitor, with its own resolution and where it sits.

    Resolutions stay per display: a 3840x2160 panel and a 1920x1080 panel are
    reported as those sizes, not as one combined desktop.
    """
    if not _MSS:
        raise RuntimeError("mss is not installed. Run: pip install mss")
    _ensure_per_monitor_dpi()
    with _mss_instance() as sct:
        reals = _real_monitors(sct)
    if not reals:
        return []
    primary = _primary(reals)
    ordered = sorted(reals, key=lambda mon: (mon["top"], mon["left"]))
    return [
        {
            "index": i,
            "width": int(mon["width"]),
            "height": int(mon["height"]),
            "left": int(mon["left"]),
            "top": int(mon["top"]),
            "place": _screen_place(mon, primary),
            "resolution": f"{int(mon['width'])}x{int(mon['height'])}",
        }
        for i, mon in enumerate(ordered, start=1)
    ]


def _label_bar(text: str, width: int) -> "PIL.Image.Image":
    bar_h = 36
    bar = PIL.Image.new("RGB", (width, bar_h), (24, 24, 24))
    draw = PIL.ImageDraw.Draw(bar)
    try:
        font = PIL.ImageFont.truetype(r"C:\Windows\Fonts\segoeui.ttf", 18)
    except Exception:
        font = PIL.ImageFont.load_default()
    draw.text((12, 8), text, fill=(235, 235, 235), font=font)
    return bar


def _compose_screens(screens: list[tuple[dict, "PIL.Image.Image"]], primary: dict) -> "PIL.Image.Image":
    """One picture that contains every monitor, each still large enough to read.

    A single thumbnail of the whole desktop squeezes a 4K screen and a 1080p
    screen into 720p, and windows on the second monitor disappear. Each screen
    is scaled on its own and stacked, with a line saying which one it is.
    """
    fitted = []
    for mon, img in screens:
        frame = _fit(img, _IMG_MAX_W, _IMG_MAX_H)
        place = _screen_place(mon, primary)
        label = f"Screen {len(fitted) + 1}: {mon['width']}x{mon['height']} ({place})"
        fitted.append((_label_bar(label, frame.width), frame))

    width = max(bar.width for bar, frame in fitted)
    height = sum(bar.height + frame.height for bar, frame in fitted)
    sheet = PIL.Image.new("RGB", (width, height), (12, 12, 12))
    y = 0
    for bar, frame in fitted:
        sheet.paste(bar, (0, y))
        y += bar.height
        sheet.paste(frame, (0, y))
        y += frame.height
    return sheet


def _capture_screen() -> tuple[bytes, str]:

    if not _MSS:
        raise RuntimeError("mss is not installed. Run: pip install mss")
    _ensure_per_monitor_dpi()

    if not _PIL:
        with _mss_instance() as sct:
            reals = _real_monitors(sct)
            target = reals[0] if reals else sct.monitors[0]
            shot = sct.grab(target)
            png = mss.tools.to_png(shot.rgb, shot.size)
        return _compress(png, "PNG")

    with _mss_instance() as sct:
        shots = [(mon, _shot_image(sct.grab(mon))) for mon in _real_monitors(sct)]

    if not shots:
        raise RuntimeError("No display was found to capture.")

    if len(shots) == 1:
        mon, img = shots[0]
        buf = io.BytesIO()
        _fit(img, _IMG_MAX_W, _IMG_MAX_H).save(buf, format="JPEG", quality=_JPEG_Q)
        print(f"[Vision] Screen: 1 monitor {mon['width']}x{mon['height']}")
        return buf.getvalue(), "image/jpeg"

    primary = _primary([mon for mon, _ in shots])
    # Top-most first, then left-to-right, so "the upper monitor" is the first
    # band in the picture rather than whichever Windows numbered as 1.
    shots.sort(key=lambda item: (item[0]["top"], item[0]["left"]))
    sheet = _compose_screens(shots, primary)
    buf = io.BytesIO()
    sheet.save(buf, format="JPEG", quality=_JPEG_Q, optimize=False)
    summary = ", ".join(f"{mon['width']}x{mon['height']}" for mon, _ in shots)
    print(f"[Vision] Screen: {len(shots)} monitors ({summary})")
    return buf.getvalue(), "image/jpeg"


def image_point_to_screen(x: float, y: float, origin_x: int, origin_y: int,
                          scale: float) -> tuple[int, int]:
    """Map a pixel in a scaled desktop image back to a real screen coordinate.

    The desktop image includes every monitor, so the origin can be negative
    when a screen sits above or to the left of the primary. `scale` is the
    factor applied to that capture, so a 4K desktop and a 1080p desktop both
    land on the pixel that was actually clicked.
    """
    factor = scale if scale else 1
    return (int(round(origin_x + x / factor)),
            int(round(origin_y + y / factor)))


def capture_desktop(max_edge: int = 1600):
    """The whole desktop as one image, plus how to turn a pixel into a click.

    Returns (image, origin_x, origin_y, scale). A pixel (px, py) in the image
    is the screen point (origin_x + px/scale, origin_y + py/scale).
    """
    if not _MSS or not _PIL:
        raise RuntimeError("Desktop capture needs mss and Pillow.")
    _ensure_per_monitor_dpi()

    with _mss_instance() as sct:
        virtual = sct.monitors[0]
        shot = sct.grab(virtual)
        image = _shot_image(shot)

    src_w = image.width
    scale = min(max_edge / src_w, max_edge / image.height, 1)
    if scale < 1:
        image = _fit(image, max_edge, max_edge)
        # _fit truncates to whole pixels, so the scale that was applied is
        # the resized width over the original, not the float we asked for.
        scale = image.width / src_w
    return image, int(virtual["left"]), int(virtual["top"]), float(scale or 1)


def capture_region(left: int, top: int, right: int, bottom: int,
                    max_edge: int = 1600):
    """One rectangle of the desktop, plus how to turn a pixel into a click.

    Same mapping as capture_desktop: screen = (left + px/scale, top + py/scale).
    The rectangle may sit on any monitor, at that monitor's own resolution.
    """
    if not _MSS or not _PIL:
        raise RuntimeError("Desktop capture needs mss and Pillow.")
    width = int(right - left)
    height = int(bottom - top)
    if width < 40 or height < 40:
        raise RuntimeError("That window is too small to read.")
    _ensure_per_monitor_dpi()
    with _mss_instance() as sct:
        shot = sct.grab({
            "left": int(left), "top": int(top),
            "width": width, "height": height,
        })
        image = _shot_image(shot)
    src_w = image.width
    scale = min(max_edge / src_w, max_edge / image.height, 1)
    if scale < 1:
        image = _fit(image, max_edge, max_edge)
        scale = image.width / src_w
    return image, int(left), int(top), float(scale or 1)


def _cv2_backend() -> int:
    """Return the best OpenCV camera backend for the current OS."""
    if not _CV2:
        return 0
    os_name = _get_os()
    if os_name == "windows":
        return cv2.CAP_DSHOW
    if os_name == "mac":
        return cv2.CAP_AVFOUNDATION
    return cv2.CAP_ANY


def _probe_camera(index: int, backend: int, warmup: int = 5) -> bool:

    if not _CV2:
        return False
    cap = cv2.VideoCapture(index, backend)
    if not cap.isOpened():
        cap.release()
        return False
    for _ in range(warmup):
        cap.read()
    ret, frame = cap.read()
    cap.release()
    if not ret or frame is None:
        return False
    return bool(np.mean(frame) > 8)


def _detect_camera_index() -> int:

    backend = _cv2_backend()
    print("[Vision] 🔍 Auto-detecting camera...")
    for idx in range(6):
        if _probe_camera(idx, backend):
            print(f"[Vision] ✅ Camera found at index {idx}")
            _save_config_key("camera_index", idx)
            return idx
        print(f"[Vision] ⚠️  Camera index {idx}: no usable frame")

    print("[Vision] ⚠️  No camera found — defaulting to index 0")
    _save_config_key("camera_index", 0)
    return 0


def _get_camera_index() -> int:
    cfg = _load_config()
    if "camera_index" in cfg:
        return int(cfg["camera_index"])
    return _detect_camera_index()


def _capture_camera() -> tuple[bytes, str]:
    if not _CV2:
        raise RuntimeError("OpenCV (cv2) is not installed. Run: pip install opencv-python")

    index   = _get_camera_index()
    backend = _cv2_backend()
    cap     = cv2.VideoCapture(index, backend)

    if not cap.isOpened():
        raise RuntimeError(f"Camera index {index} could not be opened.")

    for _ in range(10):
        cap.read()

    ret, frame = cap.read()
    cap.release()

    if not ret or frame is None:
        raise RuntimeError("Camera returned no frame.")

    if _PIL:
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        img = PIL.Image.fromarray(rgb)
        img.thumbnail((_IMG_MAX_W, _IMG_MAX_H), PIL.Image.BILINEAR)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=_JPEG_Q)
        return buf.getvalue(), "image/jpeg"

    _, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, _JPEG_Q])
    return buf.tobytes(), "image/jpeg"
