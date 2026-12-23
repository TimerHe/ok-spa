"""Recognise the story-instance pause overlay and leave the instance.

Inside a story instance Esc opens a pause overlay ("暂停中" / "继续" / "退出副本" /
"脱离卡死") instead of the main menu.  Tasks that press Esc expecting the main
menu would otherwise keep pressing Esc until they time out.  This module reads
the overlay from one frame and clicks only the observed "退出副本" button (plus
an observed confirmation dialog, if the client asks one); it never invents a
button and never clicks on a frame it could not classify.

All regions and returned points use the 1920x1080 reference client area.  Frames
of another size are read by scaling the regions to that frame; callers that
work in a smaller space (for example the 1280x720 reward pages) scale the point
when they click.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from unicodedata import normalize as _unicode_normalize

import cv2
import numpy as np

PAUSE_TITLE = "暂停中"
PAUSE_CONTINUE = "继续"
PAUSE_EXIT = "退出副本"
PAUSE_UNSTUCK = "脱离卡死"
INSTANCE_HUD = "功能轮盘"

# 1920x1080 reference regions, calibrated from the issue #63 capture.
TITLE_REGION = (0, 10, 520, 210)
MENU_REGION = (40, 820, 520, 1040)
UNSTUCK_REGION = (1640, 900, 1920, 1060)
HUD_REGION = (1640, 940, 1920, 1060)
CORNER_REGION = (0, 30, 200, 140)
DIALOG_REGION = (0, 0, 1920, 1080)

REFERENCE_WIDTH = 1920
REFERENCE_HEIGHT = 1080
OCR_THRESHOLD = 0.80
POLL_SECONDS = 0.35
DEFAULT_TIMEOUT = 60.0
EXIT_CLICKS = 2
CONFIRM_CLICKS = 2
DIALOG_ROW_TOLERANCE = 60

_CONFIRM_WORDS = ("确认", "确定", "确认退出", "确定退出")
_CANCEL_WORDS = ("取消", "返回")


class PauseEscapeError(RuntimeError):
    """The pause overlay was shown but leaving the instance was not confirmed."""


@dataclass(frozen=True)
class PauseMenu:
    """The story-instance pause overlay with its verified 退出副本 button."""

    point: tuple[int, int]


@dataclass(frozen=True)
class Overlay:
    """What the frame shows: the pause menu, or only the in-instance HUD."""

    kind: str
    point: tuple[int, int] | None = None


def _normalise(text):
    return re.sub(r"\s+", "", _unicode_normalize("NFKC", text or ""))


def read_words(task, image, region, threshold=OCR_THRESHOLD, scale=1.0):
    """OCR one reference region and return ``(text, cx, cy)`` in 1920x1080 space."""
    if task is None or image is None or getattr(image, "ndim", 0) < 2:
        return []
    height, width = image.shape[:2]
    if width < 2 or height < 2:
        return []
    x, y, right, bottom = region
    x = round(x * width / REFERENCE_WIDTH)
    right = round(right * width / REFERENCE_WIDTH)
    y = round(y * height / REFERENCE_HEIGHT)
    bottom = round(bottom * height / REFERENCE_HEIGHT)
    x = max(0, min(x, width))
    right = max(0, min(right, width))
    y = max(0, min(y, height))
    bottom = max(0, min(bottom, height))
    if right - x < 2 or bottom - y < 2:
        return []
    roi = image[y:bottom, x:right]
    if roi.ndim == 2:
        roi = cv2.cvtColor(roi, cv2.COLOR_GRAY2BGR)
    if scale != 1.0:
        roi = cv2.resize(roi, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    try:
        found = task.ocr(frame=np.ascontiguousarray(roi), threshold=threshold) or ()
        rows = []
        for box in found:
            text = _normalise(getattr(box, "name", "") or "")
            cx = (x + (box.x + box.width / 2) / scale) * REFERENCE_WIDTH / width
            cy = (y + (box.y + box.height / 2) / scale) * REFERENCE_HEIGHT / height
            rows.append((text, round(cx), round(cy)))
        return rows
    except Exception:
        # A reader that cannot answer OCR is "no overlay seen", never an error
        # that would break the task's existing page recognition.
        return []


def pause_menu(words):
    """Return the exit button when ``words`` describe the pause overlay.

    The overlay is accepted only with exactly one "暂停中" title, exactly one
    "退出副本" entry in its menu column and at least one of its companions
    ("继续" or "脱离卡死").  A half-read screen therefore never becomes a click.
    """
    items = [(text, x, y) for text, x, y in words if text]
    titles = [item for item in items if PAUSE_TITLE in item[0] and item[1] < 480 and item[2] < 220]
    exits = [item for item in items if item[0] == PAUSE_EXIT and item[1] < 560 and item[2] > 880]
    if len(titles) != 1 or len(exits) != 1:
        return None
    companions = [
        item for item in items
        if (item[0] == PAUSE_CONTINUE and item[1] < 560 and item[2] > 800)
        or (item[0] == PAUSE_UNSTUCK and item[1] > 1500 and item[2] > 880)
    ]
    if not companions:
        return None
    return PauseMenu(point=(exits[0][1], exits[0][2]))


def exit_confirm(words):
    """Return the confirm button when ``words`` show a leave-instance dialog."""
    confirms = [
        (x, y) for text, x, y in words
        if text in _CONFIRM_WORDS and 360 <= x <= 1560 and 200 <= y <= 900
    ]
    cancels = [
        (x, y) for text, x, y in words
        if text in _CANCEL_WORDS and 360 <= x <= 1560 and 200 <= y <= 900
    ]
    if len(confirms) != 1 or len(cancels) != 1:
        return None
    confirm, cancel = confirms[0], cancels[0]
    if abs(confirm[1] - cancel[1]) > DIALOG_ROW_TOLERANCE or confirm[0] <= cancel[0]:
        return None
    return confirm


def read_overlay(task, image, *, threshold=OCR_THRESHOLD):
    """Return the :class:`PauseMenu` shown in ``image``, or None."""
    title = read_words(task, image, TITLE_REGION, threshold=threshold)
    if not any(PAUSE_TITLE in text for text, _x, _y in title):
        return None
    words = list(title)
    words += read_words(task, image, MENU_REGION, threshold=threshold)
    words += read_words(task, image, UNSTUCK_REGION, threshold=threshold)
    return pause_menu(words)


def inspect(task, image, *, threshold=OCR_THRESHOLD):
    """Classify a frame as the pause menu, the in-instance HUD, or neither."""
    menu = read_overlay(task, image, threshold=threshold)
    if menu is not None:
        return Overlay("pause", menu.point)
    hud = read_words(task, image, HUD_REGION, threshold=threshold)
    if not any(INSTANCE_HUD in text for text, _x, _y in hud):
        return None
    corner = read_words(task, image, CORNER_REGION, threshold=threshold)
    if not any(text.lower() == "esc" for text, _x, _y in corner):
        return None
    return Overlay("instance")


def leave(task, image, *, capture, click, press, wait, clock, world, guard=None,
          timeout=DEFAULT_TIMEOUT, poll=POLL_SECONDS):
    """Leave the pause overlay, or the in-instance HUD, shown in ``image``.

    The HUD state is left by pressing Esc once (``press()``) to open the pause
    overlay; nothing is clicked unless the overlay then reads as valid.
    Returns False when ``image`` shows neither state.
    """
    overlay = inspect(task, image)
    if overlay is None:
        return False
    if overlay.kind == "pause":
        return escape(task, image, capture=capture, click=click, wait=wait, clock=clock,
                      world=world, guard=guard, timeout=timeout, poll=poll)
    guard = guard or (lambda: None)
    guard()
    press()
    deadline = clock() + float(timeout)
    while True:
        wait(poll)
        image = capture()
        if world(image):
            return True
        if clock() >= deadline:
            raise PauseEscapeError("按 Esc 后未确认出现剧情副本暂停界面或回到大世界，已停止操作。")
        if read_overlay(task, image) is not None:
            break
    return escape(task, image, capture=capture, click=click, wait=wait, clock=clock,
                  world=world, guard=guard, timeout=timeout, poll=poll)


def escape(task, image, *, capture, click, wait, clock, world, guard=None, note=None,
           timeout=DEFAULT_TIMEOUT, poll=POLL_SECONDS):
    """Leave the pause overlay shown in ``image`` and wait until ``world(frame)``.

    ``click(x, y)`` clicks in the 1920x1080 reference space, ``wait(seconds)``
    sleeps, ``clock()`` returns monotonic seconds and ``world(frame)`` says
    whether a frame is the world (or main menu) again.  Returns False when
    ``image`` is not the pause overlay, True once ``world`` confirmed it was
    left, and raises :class:`PauseEscapeError` when that is not confirmed within
    ``timeout`` seconds.  The exit click is sent at most :data:`EXIT_CLICKS`
    times and a confirmation click at most :data:`CONFIRM_CLICKS` times; the
    overlay is re-read from a fresh frame before every click.
    """
    if read_overlay(task, image) is None:
        return False
    guard = guard or (lambda: None)
    if note is not None:
        note("检测到剧情副本暂停界面，正在退出副本")
    deadline = clock() + float(timeout)
    exits = 0
    confirms = 0
    while True:
        if world(image):
            return True
        if clock() >= deadline:
            raise PauseEscapeError("退出副本后未确认回到大世界，已停止操作。")
        overlay = read_overlay(task, image)
        if overlay is not None:
            if exits < EXIT_CLICKS:
                guard()
                click(*overlay.point)
                exits += 1
            wait(poll)
        else:
            dialog = exit_confirm(read_words(task, image, DIALOG_REGION))
            if dialog is not None and confirms < CONFIRM_CLICKS:
                guard()
                click(*dialog)
                confirms += 1
            wait(poll)
        image = capture()
