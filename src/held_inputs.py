"""Track sustained foreground holds so losing focus can release them safely."""
from __future__ import annotations

import threading
import weakref

from ok import Logger

from src.compat.ok_script.forced_release import force_release_input, notify_release_hooks

logger = Logger.get_logger(__name__)

_lock = threading.RLock()
_held = weakref.WeakKeyDictionary()
_pause_listeners = weakref.WeakKeyDictionary()


def _executor_of(subject):
    return getattr(subject, "executor", subject)


def mark_held(subject, kind, name):
    executor = _executor_of(subject)
    if executor is None:
        return
    try:
        with _lock:
            entries = _held.setdefault(executor, set())
            entries.add((kind, str(name).lower()))
    except (TypeError, AttributeError):
        # A non-weak-referenceable unit-test stub does not need tracking.
        pass


def mark_released(subject, kind, name):
    executor = _executor_of(subject)
    if executor is None:
        return
    try:
        with _lock:
            entries = _held.get(executor)
            if entries is not None:
                entries.discard((kind, str(name).lower()))
                if not entries:
                    _held.pop(executor, None)
    except (TypeError, AttributeError):
        pass


def held_controls(subject):
    executor = _executor_of(subject)
    try:
        with _lock:
            return frozenset(_held.get(executor, ()))
    except (TypeError, AttributeError):
        return frozenset()


def register_pause_listener(subject, callback):
    """Call ``callback`` before pause; returns an idempotent unregister function."""
    executor = _executor_of(subject)
    if executor is None or not callable(callback):
        return lambda: None
    try:
        with _lock:
            _pause_listeners.setdefault(executor, []).append(callback)
    except (TypeError, AttributeError):
        return lambda: None

    def unregister():
        try:
            with _lock:
                callbacks = _pause_listeners.get(executor)
                if callbacks and callback in callbacks:
                    callbacks.remove(callback)
                    if not callbacks:
                        _pause_listeners.pop(executor, None)
        except (TypeError, AttributeError):
            pass

    return unregister


def _take_pause_listeners(executor):
    try:
        with _lock:
            return list(_pause_listeners.get(executor, ()))
    except (TypeError, AttributeError):
        return []


def _owner_still_holds(interaction, kind, name):
    """Whether an ownership-aware backend still reports this control as held.

    Only backends exposing ``input_ownership()`` (the CursorSync family) can
    answer this; everything else returns ``False`` so legacy behaviour is kept.
    """
    view = getattr(interaction, "input_ownership", None)
    if not callable(view):
        return False
    try:
        ownership = view()
        if kind == "mouse":
            return bool(ownership.owns_mouse(name))
        return bool(ownership.owns_key(name))
    except Exception:
        return False


def release_held_inputs(executor, *, run_listeners=True):
    """Best-effort release of every sustained hold owned by this executor.

    A control the backend still reports as held (or whose release raised) stays
    tracked so a later pause/stop pass can retry it; only a confirmed release
    drops it from the ledger.
    """
    if executor is None:
        return 0
    # Cancel unsolicited foreground gestures before a single release event is
    # dispatched.  This runs even when the ledger is empty: a pause or stop
    # must revoke an issued ticket even if nothing was pressed yet.  The call
    # is made outside ``_lock`` because hooks may inspect the held ledger.
    notify_release_hooks(executor)
    with _lock:
        try:
            entries = list(_held.pop(executor, ()))
        except TypeError:
            entries = []
    interaction = getattr(executor, "interaction", None)
    released = 0
    retry = []
    # A set has no stable iteration order.  Release mouse buttons before keys
    # so a focus change stops held attack/aim input deterministically.
    for kind, name in sorted(entries, key=lambda item: (item[0] != "mouse", item[1])):
        try:
            # Backend-specific release calls live in the ok-script compat
            # adapter; this module only knows which controls are still held.
            # Hooks were already notified once for this batch; do not repeat
            # them per control.
            if force_release_input(interaction, kind, name, owner=executor, notify=False):
                released += 1
            elif _owner_still_holds(interaction, kind, name):
                retry.append((kind, name))
        except Exception as exc:
            logger.warning(f"could not release tracked {kind} {name} on focus loss: {exc}")
            retry.append((kind, name))
    if retry:
        with _lock:
            try:
                _held.setdefault(executor, set()).update(retry)
            except (TypeError, AttributeError):
                pass
    if run_listeners:
        for callback in _take_pause_listeners(executor):
            try:
                callback()
            except Exception as exc:
                logger.warning(f"pause listener failed while releasing input: {exc}")
    return released


def release_all_on_executor(executor):
    """Drain listeners too when a paused task is finally released."""
    return release_held_inputs(executor)
