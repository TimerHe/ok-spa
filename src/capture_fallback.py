"""Switch capture backends when one of them keeps returning black frames.

ok-script 3.0.31 only falls back to the next capture method when the first
frame never arrives (``ok.device.capture_methods.update`` gives each method
``WGC_FIRST_FRAME_TIMEOUT`` seconds).  A backend that returns a *black but
otherwise valid* frame counts as healthy, so a screen the current backend
cannot present leaves the run recognizing nothing while the log stays quiet.
That is issue #46: the to-do screen on Windows 11 at 2560x1440 captures black
through WGC at 1.0.0, so every step on that screen times out.

This adapter watches the frames that reach the framework and, after a short
run of near-black frames, switches to the next configured backend through the
public ``DeviceManager.set_capture`` entry point (the same one the child-session
switching already uses).  It never patches recognition, never touches the
config, and never raises: capture keeps working even when the fallback cannot
(no device manager, no other backend, a switch that throws).

A single black frame is not enough.  Fades, cutscenes and loading screens
legitimately produce near-black frames (``src.battle_vision`` treats a near
black frame as a fade), so only a *run* of :data:`BLANK_RUN` consecutive black
frames from the same backend triggers a switch.
"""

from __future__ import annotations

import threading

__all__ = [
    "BLANK_MAX_MEAN",
    "BLANK_MAX_VALUE",
    "BLANK_RUN",
    "MAX_SWITCHES",
    "CaptureFallback",
    "blank_frame",
    "install_capture_fallback",
]

#: A frame is "black" when its brightest sample stays at or below this value
#: (uint8, any channel) ...
BLANK_MAX_VALUE = 24
#: ... and its average sample stays below this value.
BLANK_MAX_MEAN = 6.0
#: Consecutive black frames before the current backend is treated as broken.
BLANK_RUN = 3
#: How many backend switches one run may perform.
MAX_SWITCHES = 2

_MARKER = "_ok_spa_capture_fallback_original"


def blank_frame(frame) -> bool:
    """Return whether ``frame`` is (near) black, e.g. a failed capture.

    ``None``, empty and non-image inputs are never black: a missing frame is
    handled by ok-script's own first-frame fallback, and guessing there would
    switch backends for no reason.

    The frame is inspected through its own ``ndim`` / ``size`` / ``shape`` and
    ``max()`` / ``mean()``, so this module stays free of a numpy import: the
    compatibility facade is imported very early, and pulling numpy in there
    makes re-imports in embedded/reloaded processes fail.
    """

    if frame is None:
        return False
    try:
        ndim = int(getattr(frame, "ndim", 0))
        size = int(getattr(frame, "size", 0))
    except (TypeError, ValueError):
        return False
    if ndim < 2 or size == 0:
        return False
    view = frame
    try:
        shape = getattr(frame, "shape", ())
        if len(shape) == 3 and shape[2] > 3:
            # Drop the alpha channel: an opaque black frame (BGRA 0,0,0,255)
            # would otherwise look bright.
            view = frame[:, :, :3]
    except Exception:
        return False
    try:
        peak = float(view.max())
        average = float(view.mean())
    except (TypeError, ValueError):
        return False
    except Exception:
        return False
    return peak <= BLANK_MAX_VALUE and average < BLANK_MAX_MEAN


def _backend_name(capture) -> str:
    try:
        getter = getattr(capture, "get_name", None)
        name = getter() if callable(getter) else None
        if name:
            return str(name)
    except Exception:
        pass
    return type(capture).__name__


def _configured_backends(manager) -> list[str]:
    """Capture backends the user allows, in configured preference order."""

    try:
        raw = (getattr(manager, "config", None) or {}).get("capture_method") or ()
    except Exception:
        raw = ()
    available = None
    getter = getattr(manager, "available_capture_methods", None)
    if callable(getter):
        try:
            available = {str(name) for name in (getter() or ())}
        except Exception:
            available = None
    names: list[str] = []
    for name in raw:
        text = str(name)
        if available is not None and text not in available:
            continue
        if text not in names:
            names.append(text)
    return names


class CaptureFallback:
    """Count black frames and switch the backend once a run of them appears.

    ``switch`` performs the actual switch and returns whether it worked;
    ``candidates`` returns the configured backend names in preference order;
    ``enabled`` (optional) gates every observation, so a caller can skip the
    child session, which switches capture on purpose.
    """

    def __init__(
        self,
        switch,
        *,
        candidates=None,
        enabled=None,
        blank_run: int = BLANK_RUN,
        max_switches: int = MAX_SWITCHES,
        logger=None,
    ):
        if not callable(switch):
            raise TypeError("switch must be callable")
        self._switch = switch
        self._candidates = candidates
        self._enabled = enabled
        self._blank_run = max(1, int(blank_run))
        self._max_switches = max(0, int(max_switches))
        self._logger = logger
        self._lock = threading.Lock()
        self._streak = 0
        self._switches = 0
        self._tried: set[str] = set()
        self._exhausted = False

    @property
    def switches(self) -> int:
        return self._switches

    @property
    def exhausted(self) -> bool:
        return self._exhausted

    def reset(self) -> None:
        with self._lock:
            self._streak = 0
            self._switches = 0
            self._tried.clear()
            self._exhausted = False

    def observe(self, backend: str, frame) -> str | None:
        """Note one frame; return the backend switched to, or ``None``."""

        try:
            if self._enabled is not None and not self._enabled():
                return None
            black = blank_frame(frame)
        except Exception:
            return None
        with self._lock:
            if not black:
                self._streak = 0
                return None
            if self._exhausted:
                return None
            self._streak += 1
            if self._streak < self._blank_run:
                return None
            if self._switches >= self._max_switches:
                self._exhausted = True
                self._log(
                    "error",
                    "capture backend %s keeps returning black frames; "
                    "the switch limit is reached, so recognition may stay empty",
                    backend,
                )
                return None
            target = self._next_candidate(backend)
            if target is None:
                self._exhausted = True
                self._log(
                    "error",
                    "capture backend %s keeps returning black frames and no "
                    "other configured backend is left to try",
                    backend,
                )
                return None
            try:
                switched = bool(self._switch(target))
            except Exception as error:
                self._exhausted = True
                self._log(
                    "error",
                    "could not switch the capture backend from %s to %s: %s",
                    backend,
                    target,
                    error,
                )
                return None
            if not switched:
                self._exhausted = True
                self._log(
                    "error",
                    "switching the capture backend from %s to %s was refused",
                    backend,
                    target,
                )
                return None
            self._tried.add(backend)
            self._tried.add(target)
            self._switches += 1
            self._streak = 0
            self._log(
                "warning",
                "capture backend %s returned %d black frames in a row; "
                "switched to %s",
                backend,
                self._blank_run,
                target,
            )
            return target

    def _next_candidate(self, backend: str) -> str | None:
        names: list[str] = []
        if self._candidates is not None:
            try:
                names = [str(name) for name in (self._candidates() or ())]
            except Exception:
                names = []
        if backend not in names:
            # An unconfigured backend (the child session, a dev override) is
            # not something this adapter reasons about: leaving it alone beats
            # switching to a backend that may well be the current one.
            return None
        index = names.index(backend)
        names = names[index + 1 :] + names[:index]
        for name in names:
            if name != backend and name not in self._tried:
                return name
        return None

    def _log(self, level: str, message: str, *args) -> None:
        try:
            logger = self._logger
            if logger is None:
                from ok import Logger

                logger = Logger.get_logger(__name__)
                self._logger = logger
            text = message % args if args else message
            getattr(logger, level)(text)
        except Exception:
            pass


def _default_manager():
    from ok import og

    return getattr(og, "device_manager", None)


def _fallback_for(manager, *, blank_run: int, max_switches: int, logger=None):
    if manager is None:
        return None
    setter = getattr(manager, "set_capture", None)
    if not callable(setter):
        return None

    def switch(name: str) -> bool:
        setter(name)
        return True

    def enabled() -> bool:
        return not getattr(manager, "in_child_session", False)

    return CaptureFallback(
        switch,
        candidates=lambda: _configured_backends(manager),
        enabled=enabled,
        blank_run=blank_run,
        max_switches=max_switches,
        logger=logger,
    )


def install_capture_fallback(
    base_class=None,
    manager=None,
    *,
    blank_run: int = BLANK_RUN,
    max_switches: int = MAX_SWITCHES,
    logger=None,
) -> bool:
    """Instrument ``BaseCaptureMethod.get_frame`` once; idempotent.

    ``base_class`` and ``manager`` can be injected by tests.  ``manager`` may
    also be a callable returning the live device manager, because ok-script
    creates it after the compat installers run.  Returns ``False`` when the
    capture base class is unavailable.
    """

    if base_class is None:
        try:
            from ok.device.capture_methods.base import BaseCaptureMethod as base_class
        except ImportError:
            return False
    current = getattr(base_class, "get_frame", None)
    if not callable(current):
        return False
    if getattr(current, _MARKER, None) is not None:
        return True
    original = current
    state = {"fallback": None, "resolved": False}

    def _fallback():
        if state["resolved"]:
            return state["fallback"]
        resolved = None
        try:
            if callable(manager):
                resolved = manager()
            elif manager is not None:
                resolved = manager
            else:
                resolved = _default_manager()
        except Exception:
            resolved = None
        state["fallback"] = _fallback_for(
            resolved, blank_run=blank_run, max_switches=max_switches, logger=logger
        )
        state["resolved"] = True
        return state["fallback"]

    def get_frame(self, *args, **kwargs):
        frame = original(self, *args, **kwargs)
        try:
            watcher = _fallback()
            if watcher is not None:
                watcher.observe(_backend_name(self), frame)
        except Exception:
            pass
        return frame

    get_frame.__name__ = getattr(original, "__name__", "get_frame")
    get_frame.__doc__ = getattr(original, "__doc__", None)
    try:
        get_frame.__wrapped__ = original
    except (AttributeError, TypeError):
        pass
    setattr(get_frame, _MARKER, original)
    base_class.get_frame = get_frame
    return True
