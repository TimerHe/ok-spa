"""Single owner for project-initiated run pauses and the explicit stop action.

ok-script's executor is still the actuator: its ``paused`` flag stops task
workers and its ``start()`` wakes them.  What used to be scattered across the
focus timer, the stop hotkey and several private controller fields is the
*reason* a run is being held.  This coordinator keeps those reasons in one
place and is the only project code that pauses on focus loss, resumes that
specific pause, or performs the explicit stop sequence.

External changes (the framework run bar, task pause buttons, MCP ownership)
remain authoritative.  ``tick()`` reconciles them against the pause we own, so
a focus pause can never undo a manual pause or stop.
"""
from __future__ import annotations

import threading

from ok import Logger

from src.compat.ok_script.executor_contract import executor_contract_issues, stop_sequence_issues
from src.compat.ok_script.gesture_gate import invalidate_foreground_tickets
from src.held_inputs import release_held_inputs
from src.input_guard import is_background_interaction
from src.runtime_clock import ActiveClock, timing_paused

logger = Logger.get_logger(__name__)

PAUSE_FOCUS = "focus"
PAUSE_MANUAL = "manual"
PAUSE_TASK = "task"
PAUSE_EXCLUSIVE = "exclusive"
PAUSE_STARTING = "starting"
PAUSE_DEBUG = "debug"
PAUSE_SHUTDOWN = "shutdown"


def stop_executor(executor, controller=None):
    """Cancel enabled one-time tasks and leave the executor manually paused.

    ``Task.unpause()`` calls ``executor.start()``, so the executor is paused
    again after disabling the tasks.  Returns False when the run is not ours
    to stop (MCP exclusive owner or application shutdown).
    """
    if executor is None:
        return False
    issues = stop_sequence_issues(executor, controller)
    if issues:
        logger.error(
            "explicit stop skipped: ok-script 3.0.31 TaskExecutor/StartController "
            f"contract mismatch: {'; '.join(issues)}"
        )
        return False
    if (
        getattr(executor, "exclusive_owner", None) is not None
        or executor.exit_event.is_set()
    ):
        return False
    # Stop revokes every foreground gesture ticket issued before this moment;
    # a gesture that was between its user-input check and its click must not
    # send anything after the user asked to stop.
    invalidate_foreground_tickets("stop")
    if controller is not None and getattr(controller, "starting", False):
        controller.cancel_start()
    # executor.stop() shuts down the entire application. Pause scheduling instead.
    executor.pause()
    for task in list(executor.onetime_tasks):
        if task.enabled:
            task.disable()
            task.unpause()
    # Neither the focus controller nor a pending task wake-up may turn a stop
    # into a resumed run.
    executor.pause()
    return True


class RunCoordinator:
    """Own focus pauses and reconcile them with ok-script's executor state."""

    def __init__(self, executor, start_controller=None, *, window_getter=None,
                 clock=None):
        self.executor = executor
        self.start_controller = start_controller
        self._window_getter = window_getter
        self.clock = clock if clock is not None else ActiveClock()
        self._lock = threading.RLock()
        self._owned_pauses = set()
        self._owned_task = None
        self._resume_override = False
        issues = (
            executor_contract_issues(executor)
            if executor is not None
            else ["executor is None"]
        )
        self._available = not issues
        if issues:
            logger.error(
                "focus pause and explicit stop disabled: ok-script 3.0.31 "
                f"TaskExecutor contract mismatch: {'; '.join(issues)}"
            )
        self._was_timing_paused = (
            timing_paused(executor=executor) if self._available else False
        )
        if self._available:
            from src.compat.ok_script import attach_executor_clock

            attach_executor_clock(executor, clock=self.clock)
        if executor is not None:
            from src.compat.ok_script.run_registry import register_run_coordinator

            register_run_coordinator(executor, self)

    # ------------------------------------------------------------- observable state
    @property
    def available(self):
        """False when the installed ok-script TaskExecutor lacks our contract."""
        return self._available

    @property
    def auto_paused(self):
        with self._lock:
            return PAUSE_FOCUS in self._owned_pauses

    @property
    def owned_task(self):
        with self._lock:
            return self._owned_task

    def pause_reasons(self):
        """Reasons the run is currently held, combining owned and external ones."""
        with self._lock:
            if not self._available:
                return frozenset()
            reasons = set(self._owned_pauses)
            executor = self.executor
            if getattr(executor, "exit_event", None) is not None:
                try:
                    if executor.exit_event.is_set():
                        reasons.add(PAUSE_SHUTDOWN)
                except Exception:
                    reasons.add(PAUSE_SHUTDOWN)
            if getattr(executor, "exclusive_owner", None) is not None:
                reasons.add(PAUSE_EXCLUSIVE)
            if self.start_controller is not None and getattr(
                self.start_controller, "starting", False
            ):
                reasons.add(PAUSE_STARTING)
            if getattr(executor, "debug_mode", False):
                reasons.add(PAUSE_DEBUG)
            if getattr(executor, "paused", False) is True and PAUSE_FOCUS not in reasons:
                reasons.add(PAUSE_MANUAL)
            if getattr(getattr(executor, "current_task", None), "paused", False) is True:
                reasons.add(PAUSE_TASK)
            return frozenset(reasons)

    # ------------------------------------------------------------ focus observations
    def _is_blocked(self):
        executor = self.executor
        if getattr(executor, "exit_event", None) is not None:
            try:
                if executor.exit_event.is_set():
                    return True
            except Exception:
                return True
        if getattr(executor, "exclusive_owner", None) is not None:
            return True
        if self.start_controller is not None and getattr(self.start_controller, "starting", False):
            return True
        return bool(getattr(executor, "debug_mode", False))

    def _has_work(self):
        executor = self.executor
        try:
            tasks = list(getattr(executor, "onetime_tasks", ()) or ()) + list(
                getattr(executor, "trigger_tasks", ()) or ())
        except Exception:
            tasks = []
        return any(bool(getattr(task, "enabled", False)) for task in tasks) if tasks else True

    def _window_focused(self):
        """True/False for a known game window; None when auto-pause is unsupported."""
        if self._window_getter is not None:
            try:
                value = self._window_getter(self.executor)
            except Exception:
                return None
            return None if value is None else bool(value)
        executor = self.executor
        interaction = getattr(executor, "interaction", None)
        if interaction is None or is_background_interaction(interaction):
            return None
        manager = getattr(executor, "device_manager", None)
        window = getattr(manager, "hwnd_window", None)
        probe = getattr(window, "is_foreground", None)
        if not callable(probe):
            return None
        try:
            return bool(probe())
        except Exception:
            return None

    # ------------------------------------------------------------- pause ownership
    def _drop_focus_pause(self):
        self._owned_pauses.discard(PAUSE_FOCUS)
        self._owned_task = None

    def _resume_clock(self):
        if isinstance(self.clock, ActiveClock):
            self.clock.resume()

    def _pause_clock(self):
        if isinstance(self.clock, ActiveClock):
            self.clock.pause()

    def _sync_clock(self):
        if isinstance(self.clock, ActiveClock):
            self.clock.sync(timing_paused(executor=self.executor))

    def cancel_auto_resume(self):
        """Disarm the pending focus resume; used by the explicit stop action."""
        with self._lock:
            if PAUSE_FOCUS not in self._owned_pauses:
                return False
            self._drop_focus_pause()
            self._resume_clock()
            return True

    def stop(self, controller=None):
        """Explicit user stop (F8): never resumes on the next focus return."""
        executor = self.executor
        if not self._available:
            return False
        if (
            executor is None
            or getattr(executor, "exclusive_owner", None) is not None
            or executor.exit_event.is_set()
        ):
            return False
        ctl = controller if controller is not None else self.start_controller
        with self._lock:
            self.cancel_auto_resume()
            stopped = stop_executor(executor, ctl)
            if stopped:
                # stop_executor ends with a manual executor.pause(); reflect it
                # in the active-time clock immediately instead of waiting for
                # the next focus-timer tick.
                self._sync_clock()
                self._was_timing_paused = timing_paused(executor=executor)
            return stopped

    # ---------------------------------------------------------------- focus state machine
    def tick(self):
        """Observe one poll interval; returns True if this call paused or resumed."""
        with self._lock:
            executor = self.executor
            if not self._available or executor is None:
                return False
            paused_now = timing_paused(executor=executor)
            if isinstance(self.clock, ActiveClock) and not self.auto_paused:
                self.clock.sync(paused_now)
            if paused_now and not self._was_timing_paused:
                # A manual pause (whole executor or just a onetime task) does
                # not wait for the next framework sleep boundary.  Release any
                # held keys/buttons now, through the raw backend, and let
                # listeners reset their logical hold before it becomes stale.
                # ``release_held_inputs`` also cancels in-flight foreground
                # gesture tickets before dispatching any release.
                release_held_inputs(executor)
            self._was_timing_paused = paused_now
            if self._is_blocked():
                if self.auto_paused:
                    self.cancel_auto_resume()
                return False

            if self.auto_paused:
                return self._reconcile_focus_pause(paused_now)

            if paused_now or not self._has_work():
                return False
            focused = self._window_focused()
            if self._resume_override:
                if focused is not True:
                    return False
                # The previous run was explicitly resumed while off-focus.
                # Re-arm normal focus tracking only after the game has come
                # back once, so a later loss of focus pauses as usual.
                self._resume_override = False
            if focused is None or focused:
                return False

            return self._pause_for_focus()

    def _reconcile_focus_pause(self, paused_now):
        executor = self.executor
        owned_task = self._owned_task
        manually_taken_over = owned_task is not None and (
            getattr(owned_task, "enabled", True) is False
            or getattr(owned_task, "paused", False) is True
        )
        if manually_taken_over:
            # A focus pause must never undo the user's pause or stop.
            # Task.disable()/Task.pause() may run while focus is away;
            # dropping ownership here also prevents the later focus
            # return from calling executor.start() on a stopped task.
            self._drop_focus_pause()
            self._sync_clock()
            if self._window_focused() is not True:
                # If the user explicitly resumes this task while still
                # off-focus, that manual choice must win as well.
                self._resume_override = True
            return False
        if not bool(getattr(executor, "paused", False)):
            # Someone explicitly resumed while we owned the pause.
            # If this happened off-focus, respect that manual override
            # until the game regains focus; otherwise the next timer
            # tick would immediately undo the user's resume and trap
            # the run-bar control in a pause/resume fight.
            self._drop_focus_pause()
            self._resume_clock()
            if self._window_focused() is not True:
                self._resume_override = True
            return False
        if self._window_focused() is not True:
            return False
        self._drop_focus_pause()
        self._resume_clock()
        try:
            executor.start()
        except Exception as exc:
            self._pause_clock()
            logger.error(f"automatic focus resume failed: {exc}", exc)
            return False
        logger.info("game focus restored; automation resumed")
        return True

    def _pause_for_focus(self):
        executor = self.executor
        # Freeze the project's active-time clock and release inputs *before*
        # executor.pause emits its Qt signal (where foreground mouse_up is
        # already blocked by the capture backend).
        # ``release_held_inputs`` notifies registered release hooks (foreground
        # gesture tickets are revoked there) before it sends a release.
        self._pause_clock()
        self._owned_pauses.add(PAUSE_FOCUS)
        self._owned_task = getattr(executor, "current_task", None)
        try:
            release_held_inputs(executor)
            executor.pause()
        except Exception as exc:
            self._drop_focus_pause()
            self._resume_clock()
            logger.error(f"automatic focus pause failed: {exc}", exc)
            return False
        if not bool(getattr(executor, "paused", False)):
            self._drop_focus_pause()
            self._was_timing_paused = timing_paused(executor=executor)
            self._resume_clock()
            return False
        self._was_timing_paused = True
        logger.info("game lost focus; automation paused until the game returns")
        return True
