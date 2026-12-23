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
switching already uses).  That entry point *is* the supported way to change the
backend, and like the UI it saves the choice into the device config
(``configs/devices.json``): a fallback that fires stays selected for later runs,
so the user can see and change it.  It never patches recognition and never
raises: capture keeps working even when the fallback cannot (no device manager,
no other backend, a switch that throws).

A single black frame is not enough.  Fades, cutscenes and loading screens
legitimately produce near-black frames (``src.battle_vision`` treats a near
black frame as a fade), so only a *run* of :data:`BLANK_RUN` consecutive black
frames from the same backend lasting at least :data:`BLANK_MIN_SECONDS`
triggers a switch.  The time floor also keeps a caller polling faster than
the capture thread refreshes from counting one cached black frame three times.
"""

from __future__ import annotations

import threading
import time

__all__ = [
    "BLANK_MAX_MEAN",
    "BLANK_MAX_VALUE",
    "BLANK_MIN_SECONDS",
    "BLANK_RUN",
    "CAPTURE_IDENTITIES",
    "MAX_SWITCHES",
    "CaptureFallback",
    "blank_frame",
    "capture_identity",
    "install_capture_fallback",
]

#: A frame is "black" when its brightest sample stays at or below this value
#: (uint8, any channel) ...
BLANK_MAX_VALUE = 24
#: ... and its average sample stays below this value.
BLANK_MAX_MEAN = 6.0
#: Consecutive black frames before the current backend is treated as broken.
BLANK_RUN = 3
#: Minimum time the near-black run must last before switching backends.
BLANK_MIN_SECONDS = 1.0
#: How many backend switches one run may perform.
MAX_SWITCHES = 2

#: Config capture identifiers (``ok.device.capture_methods.update`` accepts
#: these in ``capture_method``) and the ``BaseCaptureMethod.get_name()`` text
#: each one reports.  ``DeviceManager.set_capture`` and
#: ``available_capture_methods`` speak identifiers, while a live capture object
#: only knows its display name, so the adapter translates between the two.
#: ``TestOkScriptCaptureContract`` pins this table against the installed
#: ok-script sources.
CAPTURE_IDENTITIES: dict[str, tuple[str, ...]] = {
    "WGC": ("Windows Graphics Capture",),
    "WGC_HDR": ("Windows Graphics Capture HDR",),
    "BitBlt": ("BitBlt_False",),
    "BitBlt_RenderFull": ("BitBlt_True",),
    "ForegroundBitBlt": ("ForegroundBitBlt",),
    "DXGI": ("Direct3D Desktop Duplication",),
}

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


def capture_identity(capture, names) -> str:
    """Return the configured backend identifier for a live capture object.

    ``names`` is the configured identifier list.  A capture object only reports
    its display name (``get_name``), so map that back to the identifier that
    produced it; an unrecognised capture keeps its display name, which callers
    treat as an unconfigured backend.
    """

    try:
        display = _backend_name(capture)
    except Exception:
        return ""
    if not display or not names:
        return display
    for name in names:
        if display == name or display in CAPTURE_IDENTITIES.get(name, ()):
            return name
    return display


def _configured_backends(manager) -> list[str]:
    """Capture backend identifiers the user allows, in preference order."""

    raw = ()
    try:
        windows_config = getattr(manager, "windows_capture_config", None)
        if isinstance(windows_config, dict):
            raw = windows_config.get("capture_method") or ()
    except Exception:
        raw = ()
    if not raw:
        # ``available_capture_methods`` reads the same window config, but only
        # for a selected device: without one the no-argument form returns [].
        getter = getattr(manager, "available_capture_methods", None)
        if callable(getter):
            try:
                raw = getter({"device": "windows"}) or ()
            except TypeError:
                try:
                    raw = getter() or ()
                except Exception:
                    raw = ()
            except Exception:
                raw = ()
    if isinstance(raw, (str, bytes)):
        raw = (raw,)
    names: list[str] = []
    try:
        items = list(raw)
    except TypeError:
        items = []
    for item in items:
        text = item.__name__ if isinstance(item, type) else str(item)
        if text and text not in names:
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
        blank_min_seconds: float = BLANK_MIN_SECONDS,
        max_switches: int = MAX_SWITCHES,
        logger=None,
        clock=None,
    ):
        if not callable(switch):
            raise TypeError("switch must be callable")
        self._switch = switch
        self._candidates = candidates
        self._enabled = enabled
        self._blank_run = max(1, int(blank_run))
        self._blank_min_seconds = max(0.0, float(blank_min_seconds))
        self._max_switches = max(0, int(max_switches))
        self._logger = logger
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._streak = 0
        self._streak_since: float | None = None
        self._switches = 0
        self._tried: set[str] = set()
        self._exhausted = False
        self._awaiting: str | None = None
        self._names: list[str] | None = None
        self._switching = False

    @property
    def switches(self) -> int:
        return self._switches

    @property
    def exhausted(self) -> bool:
        return self._exhausted

    def reset(self) -> None:
        with self._lock:
            self._streak = 0
            self._streak_since = None
            self._switches = 0
            self._tried.clear()
            self._exhausted = False
            self._awaiting = None
            self._switching = False

    def candidates(self) -> list[str]:
        """Configured backend identifiers, cached for the run."""

        if self._names is None:
            names: list[str] = []
            if self._candidates is not None:
                try:
                    names = [
                        item.__name__ if isinstance(item, type) else str(item)
                        for item in (self._candidates() or ())
                    ]
                except Exception:
                    names = []
            self._names = names
        return list(self._names)

    def backend_identity(self, capture) -> str:
        """Configured identifier for ``capture`` (see :func:`capture_identity`)."""

        return capture_identity(capture, self.candidates())

    def observe(self, backend: str, frame) -> str | None:
        """Note one frame; return the backend switched to, or ``None``."""

        try:
            if self._enabled is not None and not self._enabled():
                return None
            black = blank_frame(frame)
        except Exception:
            return None
        now = self._clock()
        with self._lock:
            if self._switching:
                # Another thread is performing set_capture(); its frames (and
                # ours) must not start a second switch.
                return None
            if self._awaiting is not None:
                if backend != self._awaiting:
                    # Frames still arriving from the previous backend while
                    # ``set_capture`` restarts capture say nothing about the
                    # backend just chosen; ignore them until it reports.
                    return None
                self._awaiting = None
            if not black:
                self._streak = 0
                self._streak_since = None
                return None
            if self._exhausted:
                return None
            if self._streak == 0:
                self._streak_since = now
            self._streak += 1
            if self._streak < self._blank_run:
                return None
            if (
                self._blank_min_seconds > 0
                and self._streak_since is not None
                and now - self._streak_since < self._blank_min_seconds
            ):
                # The run is still too short: a fade or a cached black frame
                # can produce several calls within milliseconds.
                return None
            if self._switches >= self._max_switches:
                self._exhausted = True
                self._streak = 0
                self._streak_since = None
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
                self._streak = 0
                self._streak_since = None
                self._log(
                    "error",
                    "capture backend %s keeps returning black frames and no "
                    "other configured backend is left to try",
                    backend,
                )
                return None
            # Call set_capture() without holding the lock: switching stops the
            # old capture thread and starts a new one, so a capture thread
            # entering observe() while the switch waits would deadlock on this
            # non-reentrant lock.  _switching blocks other observers meanwhile.
            self._switching = True
            self._streak = 0
            self._streak_since = None
        try:
            outcome = self._perform_switch(target)
        finally:
            with self._lock:
                self._switching = False
        error, switched = outcome
        with self._lock:
            if error is not None:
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
            self._awaiting = target
            self._log(
                "warning",
                "capture backend %s returned %d black frames in a row; "
                "switched to %s",
                backend,
                self._blank_run,
                target,
            )
            return target

    def _perform_switch(self, target: str):
        """Invoke the external switcher, capturing any exception as a value."""

        try:
            return None, bool(self._switch(target))
        except Exception as error:
            return error, False

    def _next_candidate(self, backend: str) -> str | None:
        names = self.candidates()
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


def _fallback_for(
    manager,
    *,
    blank_run: int,
    blank_min_seconds: float = BLANK_MIN_SECONDS,
    max_switches: int,
    logger=None,
    clock=None,
):
    if manager is None:
        return None
    setter = getattr(manager, "set_capture", None)
    if not callable(setter):
        return None

    def switch(name: str) -> bool:
        setter(name)
        # ``set_capture`` writes the chosen identifier into the device config
        # and restarts capture.  A refused or unknown identifier leaves the
        # config on its previous value, so compare it instead of reporting a
        # no-op as a successful switch.
        try:
            config = getattr(manager, "config", None)
            active = config.get("capture") if hasattr(config, "get") else None
        except Exception:
            active = None
        return active == name

    def enabled() -> bool:
        return not getattr(manager, "in_child_session", False)

    return CaptureFallback(
        switch,
        candidates=lambda: _configured_backends(manager),
        enabled=enabled,
        blank_run=blank_run,
        blank_min_seconds=blank_min_seconds,
        max_switches=max_switches,
        logger=logger,
        clock=clock,
    )


def install_capture_fallback(
    base_class=None,
    manager=None,
    *,
    blank_run: int = BLANK_RUN,
    blank_min_seconds: float = BLANK_MIN_SECONDS,
    max_switches: int = MAX_SWITCHES,
    logger=None,
    clock=None,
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
    state = {"fallback": None, "resolved": False, "manager": None}

    def _fallback():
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
        if resolved is None:
            # ok-script creates the device manager only after the compat
            # installers run.  Do not cache the miss: retry on the next frame.
            state["fallback"] = None
            state["resolved"] = False
            state["manager"] = None
            return None
        if state["resolved"] and state["manager"] is resolved:
            return state["fallback"]
        state["fallback"] = _fallback_for(
            resolved,
            blank_run=blank_run,
            blank_min_seconds=blank_min_seconds,
            max_switches=max_switches,
            logger=logger,
            clock=clock,
        )
        state["manager"] = resolved
        state["resolved"] = True
        return state["fallback"]

    def get_frame(self, *args, **kwargs):
        frame = original(self, *args, **kwargs)
        try:
            watcher = _fallback()
            if watcher is not None:
                watcher.observe(watcher.backend_identity(self), frame)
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
