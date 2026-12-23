"""One-shot tickets for unsolicited foreground gestures.

A gesture that checks ``held_user_controls()`` and then calls ``task.click``
holds no lease: between the check and the synthetic mouse event the user can
grab the mouse, the window can lose focus, a pause or a forced cleanup can
start.  This module closes that gap without re-implementing ok-script input:

* the check, the claim and the ``attempt`` outcome live in a ticket object
  (D1/D5/D6) -- a ticket is claimed exactly once, before any input is sent,
  and records whether the gesture was attempted and whether it was reported
  as returned or raised;
* every denial is a ``GestureTicketDenied`` naming its reason, and a ticket
  re-validates right before the claim (D2);
* a process-wide generation counter is bumped by the pause/stop/forced-release
  entry points (``invalidate_foreground_tickets``), and forced cleanup also
  invokes registered release hooks before dispatching any release event
  (D3/D4);
* the ticket only becomes useless: it never sends or releases input itself.

The gate is an adapter: it reuses ``src.input_guard.held_user_controls`` and
``src.compat.ok_script.window_probe`` for the facts, ``src.held_inputs`` for
who is holding what, and ``forced_release.register_release_hook`` for the
cleanup-side cancellation.  Callers (e.g. foreground click) keep using their
normal ok-script ``task.click``/``task.move`` calls after ``claim()`` returns
``True``.
"""

from __future__ import annotations

import atexit
import itertools
import math
import threading
import time
import weakref

from ok import Logger

from src.compat.ok_script import window_probe
from src.compat.ok_script.forced_release import register_release_hook
from src.held_inputs import held_controls
from src.input_guard import held_user_controls

logger = Logger.get_logger(__name__)

OUTCOMES = frozenset({"not_attempted", "returned", "raised", "unknown"})

_gate_lock = threading.RLock()
_generation = 0
_last_reason = ""
_tokens = itertools.count(1)
_tickets: "weakref.WeakSet[ForegroundTicket]" = weakref.WeakSet()
_wired: "weakref.WeakKeyDictionary[object, object]" = weakref.WeakKeyDictionary()


class GestureTicketDenied(PermissionError):
    """A foreground gesture was refused before any input was sent."""

    def __init__(self, code, detail=""):
        self.code = str(code)
        self.detail = str(detail)
        super().__init__(f"{self.code}: {self.detail}" if self.detail else self.code)


def invalidate_foreground_tickets(reason="invalidated"):
    """Revoke every foreground ticket issued so far; returns the new generation.

    Called on pause/stop/forced cleanup (and at process exit).  Reason is the
    code a later ``validity()`` reports for tickets of older generations.
    """
    global _generation, _last_reason
    with _gate_lock:
        _generation += 1
        _last_reason = str(reason or "invalidated")
        return _generation


def _gate_snapshot():
    with _gate_lock:
        return _generation, _last_reason


def _invalidate_on_release():
    # A release hook has no acknowledgement to wait for; invalidation is
    # synchronous and happens before forced cleanup sends any release event.
    invalidate_foreground_tickets("forced_cleanup")
    return None


atexit.register(invalidate_foreground_tickets, "process_exit")


def _ownership_of(executor):
    """Return ``(snapshot, known)`` for the executor's current input ownership.

    Only backends exposing ``input_ownership()`` (the CursorSync family) can
    answer; every other backend is *unknown* rather than "owns nothing".
    """
    interaction = getattr(executor, "interaction", None)
    view = getattr(interaction, "input_ownership", None)
    if not callable(view):
        return None, False
    try:
        return view(), True
    except Exception as exc:
        logger.warning(f"could not read input ownership: {exc}")
        return None, False


def _resolve_window(task, hwnd, window=None):
    """Return ``(window_object_or_None, handle)`` for the requested target."""
    if window is not None:
        return window, int(getattr(window, "hwnd", 0) or 0)
    if hwnd is None:
        candidate = getattr(task, "hwnd", None)
        return candidate, int(getattr(candidate, "hwnd", 0) or 0)
    if isinstance(hwnd, bool):
        return None, 0
    if isinstance(hwnd, int):
        candidate = getattr(task, "hwnd", None)
        if getattr(candidate, "hwnd", None) == hwnd:
            return candidate, hwnd
        return None, hwnd
    return hwnd, int(getattr(hwnd, "hwnd", 0) or 0)


def _live_denial(executor, task, window, handle, root, point):
    """Re-check every live condition; return a denial code or ``""``."""
    if getattr(task, "executor", executor) is not executor:
        return "executor_changed"
    stopped = getattr(task, "exit_is_set", None)
    if callable(stopped):
        try:
            if stopped():
                return "stopped"
        except Exception:
            return "stopped"
    exit_event = getattr(executor, "exit_event", None)
    is_set = getattr(exit_event, "is_set", None)
    if callable(is_set):
        try:
            if is_set():
                return "stopped"
        except Exception:
            return "stopped"
    if not getattr(task, "enabled", True):
        return "task_disabled"
    if getattr(task, "paused", False):
        return "task_paused"
    if getattr(executor, "paused", False):
        return "paused"
    if window is None or handle <= 0:
        return "no_window"
    if root <= 0:
        return "no_window"
    try:
        if window_probe.is_window_shown(handle) is not True:
            return "window_hidden"
    except Exception:
        return "window_hidden"
    foreground = getattr(window, "is_foreground", None)
    try:
        if not callable(foreground) or foreground() is not True:
            return "not_foreground"
    except Exception:
        return "not_foreground"
    if point is not None:
        try:
            if window_probe.point_hits_window(root, point[0], point[1]) is not True:
                return "target_covered"
        except Exception:
            return "target_covered"
    try:
        held = held_user_controls()
    except Exception:
        return "user_controls_unknown"
    if held is None:
        return "user_controls_unknown"
    if held:
        return "user_busy"
    return ""


class ForegroundTicket:
    """A single-use permission to perform one foreground gesture.

    Lifecycle: issued open -> ``claim()`` (validates again, marks claimed) ->
    caller performs the gesture -> ``finish(outcome)``.  ``finish`` may be
    called without a claim with ``not_attempted``.  A ticket never sends
    input; it only lets its holder know whether it still may.
    """

    def __init__(self, *, token, generation, task, executor, window, hwnd, root, point,
                 ownership, ownership_known, ledger, issued_at):
        self.token = token
        self.generation = generation
        self._task = task
        self._executor = executor
        self._window = window
        self.hwnd = hwnd
        self.point = point
        self._root = root
        self.ownership = ownership
        self.ownership_known = ownership_known
        self.ledger = ledger
        self.issued_at = issued_at
        self._lock = threading.RLock()
        self._claimed = False
        self._finished = False
        self._outcome = None

    # -- state -----------------------------------------------------------
    @property
    def state(self):
        with self._lock:
            if self._finished:
                return "finished"
            if self._claimed:
                return "claimed"
            return "open"

    @property
    def outcome(self):
        with self._lock:
            return self._outcome

    @property
    def attempted(self):
        """Tri-state: True if the gesture was attempted, False if not, None if unknown.

        ``returned`` and ``raised`` mean an input call was made (D5: a click
        that raised after a real press is not a clean "not clicked"); only
        ``not_attempted`` means no input was sent.  ``unknown`` is never
        treated as success.
        """
        outcome = self.outcome
        if outcome in ("returned", "raised"):
            return True
        if outcome == "not_attempted":
            return False
        return None

    @property
    def epoch(self):
        return getattr(self.ownership, "epoch", 0) if self.ownership is not None else 0

    @property
    def held_mouse(self):
        return getattr(self.ownership, "mouse", frozenset()) if self.ownership is not None else frozenset()

    @property
    def held_keys(self):
        return getattr(self.ownership, "keys", frozenset()) if self.ownership is not None else frozenset()

    @property
    def borrowed_cursor(self):
        return bool(getattr(self.ownership, "borrowed_cursor", False)) if self.ownership is not None else False

    # -- validation --------------------------------------------------------
    def validity(self):
        """Return ``(ok, reason)`` for the ticket at this moment."""
        with self._lock:
            if self._finished:
                return False, "finished"
            if self._claimed:
                return False, "already_claimed"
            generation, reason = _gate_snapshot()
            if self.generation != generation:
                return False, reason or "invalidated"
        code = _live_denial(self._executor, self._task, self._window, self.hwnd, self._root, self.point)
        if code:
            return False, code
        if self.ownership_known:
            now, known = _ownership_of(self._executor)
            if not known or now != self.ownership:
                return False, "ownership_changed"
        if held_controls(self._executor) != self.ledger:
            return False, "held_inputs_changed"
        return True, ""

    def is_valid(self):
        return self.validity()[0]

    def claim(self):
        """Atomically validate and consume the ticket; True only for one caller."""
        with self._lock:
            if self._claimed or self._finished:
                return False
            if _live_denial(self._executor, self._task, self._window, self.hwnd, self._root, self.point):
                return False
            if self.ownership_known:
                now, known = _ownership_of(self._executor)
                if not known or now != self.ownership:
                    return False
            if held_controls(self._executor) != self.ledger:
                return False
            # The slow live probes above run without the gate lock.  Take the
            # lock only for the linearisation point so an invalidation either
            # happens before it (claim fails) or after (the claim already won).
            with _gate_lock:
                if _gate_snapshot()[0] != self.generation:
                    return False
                self._claimed = True
            return True

    def finish(self, outcome):
        """Record the gesture outcome; only the first call wins (D6)."""
        if outcome not in OUTCOMES:
            raise ValueError(f"unknown foreground gesture outcome: {outcome!r}")
        with self._lock:
            if not self._finished:
                self._finished = True
                self._claimed = True
                self._outcome = outcome
            return self._outcome

    def observation(self):
        """A log/diagnostics-friendly snapshot; never touches interaction state."""
        ok, reason = self.validity()
        return {
            "token": self.token,
            "state": self.state,
            "outcome": self.outcome,
            "attempted": self.attempted,
            "valid": bool(ok),
            "reason": reason,
            "hwnd": self.hwnd,
            "point": self.point,
            "ownership_known": bool(self.ownership_known),
            "epoch": self.epoch,
            "held_mouse": sorted(self.held_mouse),
            "held_keys": sorted(self.held_keys),
            "borrowed_cursor": self.borrowed_cursor,
            "ledger": sorted(self.ledger),
            "issued_at": self.issued_at,
        }

    def __repr__(self):
        return f"<ForegroundTicket token={self.token} state={self.state} outcome={self.outcome!r}>"


def _wire(executor):
    """Ensure forced cleanup for ``executor`` cancels this executor's tickets."""
    try:
        if executor in _wired:
            return
        _wired[executor] = register_release_hook(executor, _invalidate_on_release)
    except (TypeError, AttributeError):
        pass


def issue_foreground_ticket(task, *, hwnd, point=None, window=None):
    """Validate a foreground target now and return a one-shot ticket (D1/D2).

    Raises ``GestureTicketDenied`` (with ``.code``) instead of returning None
    whenever the task, window, point or user state does not allow the gesture.
    ``hwnd`` may be the ok-script window object (``.hwnd`` + ``.is_foreground``)
    or a handle int; ``window`` overrides it.  ``point`` is the already-resolved
    screen pixel the gesture would hit (checked against the window rectangle).
    """
    if task is None:
        raise GestureTicketDenied("no_task", "no task owns the gesture")
    executor = getattr(task, "executor", None)
    if executor is None:
        raise GestureTicketDenied("no_executor", "task has no executor")
    window_object, handle = _resolve_window(task, hwnd, window)
    if point is not None:
        try:
            if len(point) != 2:
                raise ValueError("point must have two coordinates")
            point = (float(point[0]), float(point[1]))
            valid_point = math.isfinite(point[0]) and math.isfinite(point[1])
        except (TypeError, KeyError, IndexError, ValueError):
            valid_point = False
            point = None
        if not valid_point:
            raise GestureTicketDenied("invalid_point", "point must be a 2-sequence")
    with _gate_lock:
        # Validate and issue under the gate lock: invalidation cannot slip in
        # between the checks and the generation stamped onto the ticket.
        root = 0
        if window_object is not None and handle > 0:
            try:
                root = int(window_probe.window_root(handle))
            except Exception:
                root = 0
        code = _live_denial(executor, task, window_object, handle, root, point)
        if code:
            raise GestureTicketDenied(code, f"hwnd={handle}")
        ownership, known = _ownership_of(executor)
        ticket = ForegroundTicket(
            token=next(_tokens),
            generation=_generation,
            task=task,
            executor=executor,
            window=window_object,
            hwnd=handle,
            root=root,
            point=point,
            ownership=ownership if known else None,
            ownership_known=known,
            ledger=held_controls(executor),
            issued_at=time.monotonic_ns(),
        )
    _wire(executor)
    try:
        _tickets.add(ticket)
    except TypeError:
        pass
    return ticket


def open_foreground_tickets():
    """Observation dicts of tickets that were not finished yet (D6 diagnostics)."""
    return [ticket.observation() for ticket in list(_tickets) if ticket.state != "finished"]
