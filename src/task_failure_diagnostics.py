"""Annotated, privacy-masked screenshots for failed ok-spa tasks.

Every task failure should leave one picture that can be understood without the
live game: the last frame, the boxes and clicks that led to it, and a JSON
sidecar with the task/error metadata.  Files are written to
``<screenshots>/error`` so the existing "Export Logs" archive and retention
logic pick them up together with the runtime logs.

Only a masked 1280x720 image is persisted; the raw frame is never written.
Diagnostics are best-effort: a capture error must never replace the original
task error.
"""

from __future__ import annotations

from collections import OrderedDict
from datetime import datetime
import json
import os
from pathlib import Path
import re
import threading
import time
import uuid

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from src.daily_rewards_reader import normalize_frame
from src.diagnostic_log import record_diagnostic
from src.error_artifacts import ERROR_SCREENSHOT_SUBDIR
from src.screenshot_diagnostic import DEFAULT_MASKS, mask_private, parse_region


PROJECT_ROOT = Path(__file__).resolve().parent.parent
REFERENCE_SIZE = (1280, 720)
_SAFE_NAME = re.compile(r"[^A-Za-z0-9_-]+")
_MARKER_LIMIT = 8
_RECENT_CAPTURE_LIMIT = 64
_DEDUPE_SECONDS = 3.0

_recent_lock = threading.Lock()
_recent_captures: "OrderedDict[str, tuple[float, dict]]" = OrderedDict()

_COLORS = {
    "red": (255, 72, 72),
    "orange": (255, 159, 64),
    "yellow": (255, 220, 80),
    "green": (80, 230, 120),
    "cyan": (80, 220, 255),
    "blue": (100, 160, 255),
    "magenta": (255, 100, 230),
}
_DEFAULT_COLORS = {"click": "orange", "match": "cyan", "box": "red", "explicit": "yellow"}


def _safe_token(value, fallback):
    token = _SAFE_NAME.sub("_", str(value or "")).strip("_")
    return token[:32] or fallback


def _display_path(path):
    """Prefer a portable project-relative path; fall back to the absolute path."""
    try:
        return path.resolve().relative_to(PROJECT_ROOT.resolve()).as_posix()
    except (OSError, ValueError):
        return str(path)


def _screenshot_root():
    """Resolve the configured ok-script screenshots folder when the app is live."""
    try:
        from ok import og

        screenshot = getattr(getattr(og, "ok", None), "screenshot", None)
        folder = getattr(screenshot, "screenshot_folder", None)
        if folder:
            return Path(folder)
    except Exception:
        pass
    return PROJECT_ROOT / "screenshots"


def _error_directory():
    return _screenshot_root() / ERROR_SCREENSHOT_SUBDIR


def _task_name(task):
    return type(task).__name__ if task is not None else "Task"


def _remember_capture(task_name, info):
    with _recent_lock:
        _recent_captures[task_name] = (time.time(), info)
        _recent_captures.move_to_end(task_name)
        while len(_recent_captures) > _RECENT_CAPTURE_LIMIT:
            _recent_captures.popitem(last=False)


def has_recent_capture(task_name, within=15.0):
    """True when the unified layer already saved a screenshot for this task."""
    with _recent_lock:
        item = _recent_captures.get(task_name)
    return bool(item and time.time() - item[0] <= within)


def _forget_recent_captures():
    """Drop the recent-capture registry (used by tests)."""
    with _recent_lock:
        _recent_captures.clear()


def _recently_captured_by_task(task):
    info = getattr(task, "_okspa_failure_capture", None)
    if not isinstance(info, dict):
        return None
    captured = info.get("monotonic")
    if isinstance(captured, (int, float)) and time.monotonic() - captured <= _DEDUPE_SECONDS:
        return info
    return None


def _screen_size(task):
    for width_name, height_name in (("screen_width", "screen_height"), ("width", "height")):
        try:
            width = float(getattr(task, width_name, 0) or 0)
            height = float(getattr(task, height_name, 0) or 0)
        except (TypeError, ValueError):
            continue
        if width > 0 and height > 0:
            return width, height
    return 1920.0, 1080.0


def _number(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if np.isfinite(number) else None


def _box_from_mapping(mapping):
    if all(key in mapping for key in ("x", "y", "width", "height")):
        x, y = _number(mapping.get("x")), _number(mapping.get("y"))
        width, height = _number(mapping.get("width")), _number(mapping.get("height"))
        if None not in (x, y, width, height):
            return [x, y, x + width, y + height]
    return None


def _coerce_annotation(item, screen_size):
    """Return one JSON-safe normalized annotation, or ``None`` when unusable."""
    if item is None:
        return None
    if isinstance(item, (tuple, list)) and len(item) == 4:
        item = {"box": list(item)}
    elif isinstance(item, (tuple, list)) and len(item) == 2:
        item = {"point": list(item), "kind": "click"}
    elif not isinstance(item, dict):
        box = _box_from_mapping(item)
        if box is None:
            return None
        item = {"box": box}
    else:
        item = dict(item)

    space = str(item.get("space") or item.get("coordinate_space") or "normalized").lower()
    screen_width, screen_height = screen_size
    if space == "screen":
        scale_x = REFERENCE_SIZE[0] / screen_width
        scale_y = REFERENCE_SIZE[1] / screen_height
    else:
        scale_x = scale_y = 1.0

    kind = str(item.get("kind") or ("click" if "point" in item else "box"))
    label = str(item.get("label") or item.get("name") or "")
    color = str(item.get("color") or _DEFAULT_COLORS.get(kind, "yellow"))
    if color not in _COLORS:
        color = _DEFAULT_COLORS.get(kind, "yellow")
    result = {"kind": kind, "label": label, "color": color}

    point = item.get("point")
    if isinstance(point, (tuple, list)) and len(point) == 2:
        x, y = _number(point[0]), _number(point[1])
        if None not in (x, y):
            x, y = x * scale_x, y * scale_y
            if -32 <= x <= REFERENCE_SIZE[0] + 32 and -32 <= y <= REFERENCE_SIZE[1] + 32:
                result["point"] = [
                    max(0.0, min(float(REFERENCE_SIZE[0]), x)),
                    max(0.0, min(float(REFERENCE_SIZE[1]), y)),
                ]
                return result

    box = item.get("box")
    if box is None:
        box = _box_from_mapping(item)
    if isinstance(box, (tuple, list)) and len(box) == 4:
        x1, y1, x2, y2 = (_number(value) for value in box)
        if None not in (x1, y1, x2, y2):
            left, right = sorted((x1 * scale_x, x2 * scale_x))
            top, bottom = sorted((y1 * scale_y, y2 * scale_y))
            left = max(0.0, min(float(REFERENCE_SIZE[0]), left))
            right = max(0.0, min(float(REFERENCE_SIZE[0]), right))
            top = max(0.0, min(float(REFERENCE_SIZE[1]), top))
            bottom = max(0.0, min(float(REFERENCE_SIZE[1]), bottom))
            if right - left >= 1 and bottom - top >= 1:
                result["box"] = [round(left, 2), round(top, 2), round(right, 2), round(bottom, 2)]
                return result
    return None


def _annotation_from_marker(marker):
    """Keep the marker format small and stable in the sidecar."""
    if not isinstance(marker, dict):
        return None
    item = {"space": "screen", "kind": marker.get("kind", "box")}
    for key in ("box", "point", "label", "color"):
        if key in marker:
            item[key] = marker[key]
    return item


def _collect_annotations(task, annotations, include_recent):
    items = []
    if include_recent:
        for marker in getattr(task, "_okspa_failure_markers", ()) or ():
            converted = _annotation_from_marker(marker)
            if converted is not None:
                items.append(converted)
    if annotations:
        items.extend(list(annotations))
    screen_size = _screen_size(task)
    result = []
    for item in items:
        converted = _coerce_annotation(item, screen_size)
        if converted is not None:
            result.append(converted)
    return result[-_MARKER_LIMIT:]


def _load_font(size=17):
    for name in ("msyh.ttc", "msyh.ttf", "simsun.ttc", "simhei.ttf", "arial.ttf"):
        try:
            path = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / name
            if path.exists():
                return ImageFont.truetype(str(path), size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size)
    except TypeError:
        return ImageFont.load_default()


def _draw_label(draw, xy, text, font, color):
    if not text:
        return
    x, y = xy
    try:
        left, top, right, bottom = draw.textbbox((0, 0), text, font=font)
        width, height = right - left, bottom - top
    except Exception:
        width, height = len(text) * 9, 18
    width, height = int(width), int(height)
    x = max(0, min(REFERENCE_SIZE[0] - width - 8, int(x)))
    y = max(0, min(REFERENCE_SIZE[1] - height - 8, int(y)))
    draw.rectangle((x - 3, y - 2, x + width + 4, y + height + 3), fill=(18, 18, 18))
    draw.text((x, y), text, font=font, fill=color)


def _annotate(image, *, task_name, code, error, annotations, font):
    """Draw a banner and numbered markers on an RGB image."""
    canvas = Image.fromarray(cv2.cvtColor(image, cv2.COLOR_BGR2RGB))
    draw = ImageDraw.Draw(canvas)
    banner_height = 34
    banner_top = REFERENCE_SIZE[1] - banner_height
    # Keep the failure banner at the bottom: the top-left corner carries the
    # profile page's ``侧写`` label used by daily gift detection.
    draw.rectangle((0, banner_top, REFERENCE_SIZE[0], REFERENCE_SIZE[1]),
                   fill=(16, 16, 16))
    headline = f"FAIL {task_name} | {code}"
    summary = " ".join(str(error or "").split())
    if summary:
        headline += f" | {summary[:110]}"
    # Start the headline right of the bottom-left UID privacy mask so the
    # banner never paints over the ``侧写`` label or the blacked-out UID.
    _draw_label(draw, (160, banner_top + 6), headline, font, (255, 255, 255))
    draw.rectangle((0, banner_top + 11, 150, REFERENCE_SIZE[1]), fill=(0, 0, 0))

    for index, annotation in enumerate(annotations, start=1):
        rgb = _COLORS.get(annotation.get("color"), _COLORS["yellow"])
        label = annotation.get("label") or annotation.get("kind") or "marker"
        label = f"#{index} {label}"
        if "point" in annotation:
            x, y = annotation["point"]
            radius = 12
            draw.ellipse((x - radius, y - radius, x + radius, y + radius), outline=rgb, width=4)
            draw.line((x - radius - 8, y, x + radius + 8, y), fill=rgb, width=3)
            draw.line((x, y - radius - 8, x, y + radius + 8), fill=rgb, width=3)
            _draw_label(draw, (x + radius + 8, max(4, y - 24)), label, font, rgb)
        elif "box" in annotation:
            x1, y1, x2, y2 = annotation["box"]
            draw.rectangle((x1, y1, x2, y2), outline=rgb, width=4)
            label_y = (y1 - 24 if y1 - 24 > 4
                       else min(y2 + 4, banner_top - 24))
            _draw_label(draw, (x1 + 2, label_y), label, font, rgb)
    return cv2.cvtColor(np.asarray(canvas), cv2.COLOR_RGB2BGR)


def _task_frame(task):
    """Prefer a fresh frame; fall back to the last cached frame."""
    next_frame = getattr(task, "next_frame", None)
    if callable(next_frame):
        try:
            frame = next_frame()
            if frame is not None:
                return frame
        except Exception:
            pass
    try:
        return getattr(task, "frame", None)
    except Exception:
        return None


def capture_task_failure(task, *, code="task_failed", error="", reason="", annotations=None,
                         frame=None, details=None, directory=None, now=None,
                         include_recent=True):
    """Save one annotated failure screenshot and its JSON sidecar.

    Returns a record dict (``image``, ``sidecar``, ``annotations``) on success
    and ``None`` when the frame or files could not be written.  Explicit
    ``annotations`` use 1280x720 normalized coordinates by default; pass
    ``{"space": "screen", ...}`` for 1920x1080 task-screen pixels.  Recent
    click/feature boxes recorded by :class:`TaskDiagnosticsMixin` are appended
    automatically when ``include_recent`` is true.
    """
    task_name = _task_name(task)
    try:
        if frame is None:
            frame = _task_frame(task)
        if frame is None:
            # Tasks without a live frame (unit-test doubles, capture already
            # shut down) have nothing to save and should not add log noise.
            return None
        image = normalize_frame(frame)
        if image is None:
            raise ValueError("No usable 16:9 frame for the failure diagnostic.")
        markers = _collect_annotations(task, annotations, include_recent)
        font = _load_font(17)
        annotated = _annotate(
            image, task_name=task_name, code=str(code or "task_failed"),
            error=str(error or reason or ""), annotations=markers, font=font,
        )
        regions = tuple(parse_region(name) for name in DEFAULT_MASKS)
        masked = mask_private(annotated, regions)
        folder = Path(directory) if directory is not None else _error_directory()
        folder.mkdir(parents=True, exist_ok=True)
        moment = now or datetime.now()
        stamp = moment.strftime("%Y%m%d-%H%M%S-%f")
        task_token = _safe_token(task_name, "Task")
        code_token = _safe_token(code, "failure")
        stem = f"{stamp}_{task_token}_{code_token}_{uuid.uuid4().hex[:6]}"
        target = folder / f"{stem}.png"
        sidecar = folder / f"{stem}.json"
        encoded_ok, encoded = cv2.imencode(".png", masked)
        if not encoded_ok:
            raise RuntimeError("The failure diagnostic could not be encoded as PNG.")
        metadata = {
            "schema": 1,
            "captured_at": moment.isoformat(timespec="seconds"),
            "task": task_name,
            "failure_code": str(code or "task_failed"),
            "reason": str(reason or "")[:1600],
            "error": str(error or "")[:1600],
            "resolution": list(REFERENCE_SIZE),
            "masks": list(DEFAULT_MASKS),
            "screenshot": target.name,
            "annotations": markers,
        }
        if details is not None:
            try:
                metadata["details"] = json.loads(
                    json.dumps(details, ensure_ascii=False, default=str)
                )
            except Exception as exc:
                metadata["details_error"] = f"{type(exc).__name__}: {exc}"
        temporary_png = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
        temporary_json = sidecar.with_name(f".{sidecar.name}.{uuid.uuid4().hex}.tmp")
        try:
            encoded.tofile(str(temporary_png))
            os.replace(temporary_png, target)
            with temporary_json.open("w", encoding="utf-8", newline="\n") as stream:
                json.dump(metadata, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary_json, sidecar)
        finally:
            for temporary in (temporary_png, temporary_json):
                try:
                    if temporary.exists():
                        temporary.unlink()
                except OSError:
                    pass
        record = {
            "image": target,
            "sidecar": sidecar,
            "relative": _display_path(target),
            "annotations": markers,
        }
        try:
            setattr(task, "_okspa_failure_capture", {
                "monotonic": time.monotonic(),
                "image": str(target),
                "code": str(code or "task_failed"),
            })
        except Exception:
            pass
        _remember_capture(task_name, record)
        try:
            record_diagnostic(
                task, "failure_screenshot",
                screenshot=record["relative"],
                sidecar=_display_path(sidecar),
                code=str(code or "task_failed"),
                annotations=len(markers),
            )
        except Exception:
            pass
        return record
    except Exception as exc:
        try:
            record_diagnostic(
                task, "failure_screenshot_error",
                code=str(code or "task_failed"),
                error_type=type(exc).__name__,
                error=str(exc),
            )
        except Exception:
            pass
        return None


def _record_marker(task, marker):
    """Remember one recent click/match for the next failure screenshot."""
    try:
        markers = getattr(task, "_okspa_failure_markers", None)
        if not isinstance(markers, list):
            markers = []
            setattr(task, "_okspa_failure_markers", markers)
        markers.append(dict(marker))
        del markers[:-_MARKER_LIMIT]
    except Exception:
        pass


def _marker_click(task, x, y, *, button="left", target=None):
    x_number, y_number = _number(x), _number(y)
    if x_number is None or y_number is None:
        return
    label = f"click {button}"
    if isinstance(target, str) and target:
        label += f" {target}"
    _record_marker(task, {"kind": "click", "point": [x_number, y_number], "label": label})


def _marker_feature(task, name, top):
    if not isinstance(top, dict):
        return
    if not all(key in top for key in ("x", "y", "width", "height")):
        return
    _record_marker(task, {
        "kind": "match",
        "box": [top["x"], top["y"], top["x"] + top["width"], top["y"] + top["height"]],
        "label": f"template {name}",
    })
