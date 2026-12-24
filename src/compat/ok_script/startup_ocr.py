"""Read-only adapter for OCR during a launcher-driven start.

This is a deliberately narrow compatibility seam.  StartController runs
before a task exists, so there is no BaseTask on which to call ``ocr()``.
The executor's public capture method and ``ocr_lib`` are sufficient for the
configured OnnxOCR backend; this module only maps its native result to
immutable words for the startup hot-update recognizer.  It never clicks,
registers a lease or modifies executor state beyond asking for one frame.
"""

from __future__ import annotations

import math

from ok import Logger

from src.hot_update import OcrWord


logger = Logger.get_logger(__name__)

STARTUP_OCR_FRAME_TIMEOUT = 0.75


def scan_startup_ocr_words(executor, *, frame_timeout: float = STARTUP_OCR_FRAME_TIMEOUT) -> list[OcrWord] | None:
    """Return words from one fresh frame, or ``None`` when capture/OCR is unavailable.

    A startup must remain able to follow the ordinary path when the optional
    hot-update recognizer cannot obtain a frame or an OCR engine.  Failures are
    therefore reported as unavailable, never as an empty (prompt-free) screen;
    after a confirmation click the hot-update state machine still bounds how
    long unavailable frames may persist before failing visibly.
    """
    if executor is None:
        return None
    try:
        # start_device() runs before TaskExecutor.start(), so executor.paused
        # is still True here.  TaskExecutor.next_frame() waits for the pause
        # to clear and never returns on that path; ask the capture method for
        # one frame directly, as launch_login does while the executor is paused.
        method = getattr(executor, 'method', None)
        get_frame = getattr(method, 'get_frame', None)
        if not callable(get_frame):
            logger.warning('startup hot-update OCR unavailable: executor has no capture method')
            return None
        frame = get_frame(busy_wait=frame_timeout)
        if frame is None:
            return None
        engine = executor.ocr_lib('default')
        if engine is None or not callable(getattr(engine, 'ocr', None)):
            logger.warning('startup hot-update OCR unavailable: default engine has no ocr()')
            return None
        raw = engine.ocr(frame)
        return _parse_onnx_ocr_result(raw)
    except Exception as exc:
        # This observer must not break ordinary startup.  The recognizer gets
        # None ("unavailable"), which never authorizes a click.
        logger.debug(f'startup hot-update OCR unavailable: {exc}')
        return None


def _parse_onnx_ocr_result(raw) -> list[OcrWord]:
    """Map OnnxOCR's ``[[[polygon, (text, score)], ...]]`` output strictly."""
    if not raw:
        return []
    try:
        rows = raw[0] if len(raw) == 1 else None
    except Exception as exc:
        raise ValueError('Unexpected startup OCR result shape') from exc
    if rows is None:
        raise ValueError('Unexpected startup OCR result shape')
    words: list[OcrWord] = []
    for row in rows:
        polygon, recognition = row
        text, confidence = recognition
        score = float(confidence)
        points = [(float(point[0]), float(point[1])) for point in polygon]
        if len(points) < 3 or not text or not math.isfinite(score):
            raise ValueError('Invalid startup OCR row')
        xs = [point[0] for point in points]
        ys = [point[1] for point in points]
        if not all(math.isfinite(value) for value in (*xs, *ys)):
            raise ValueError('Non-finite startup OCR coordinates')
        words.append(OcrWord(
            text=str(text),
            confidence=score,
            left=min(xs),
            top=min(ys),
            right=max(xs),
            bottom=max(ys),
        ))
    return words
