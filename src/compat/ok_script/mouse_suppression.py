"""Short, settings-controlled suppression of physical mouse events for one controlled gesture (enabled by default).

The Windows hook is installed only while a lease is armed.  It never injects or
synthesises input; the normal ok-script foreground backend still sends the click.
"""

from __future__ import annotations

import ctypes
import os
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from ok import Logger

from src.click_timing import CLICK_HOLD_SECONDS
from src.compat.ok_script.forced_release import register_release_hook
from src.config_options import MOUSE_SUPPRESSION_KEY, mouse_suppression_option

MAX_GUARD_SECONDS = 0.2
DEFAULT_READY_TIMEOUT_SECONDS = 0.05
DEFAULT_RELEASE_CONFIRM_SECONDS = 0.05
FORCE_OFF_ENV = "OK_SPA_MOUSE_SUPPRESSION"
logger = Logger.get_logger(__name__)

WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN, WM_LBUTTONUP = 0x0201, 0x0202
WM_RBUTTONDOWN, WM_RBUTTONUP = 0x0204, 0x0205
WM_MBUTTONDOWN, WM_MBUTTONUP = 0x0207, 0x0208
WM_MOUSEWHEEL, WM_MOUSEHWHEEL = 0x020A, 0x020E
WM_XBUTTONDOWN, WM_XBUTTONUP = 0x020B, 0x020C
WH_MOUSE_LL = 14
PM_REMOVE = 1
LLMHF_INJECTED = 0x01
LLMHF_LOWER_IL_INJECTED = 0x02
_BUTTONS = {
    WM_LBUTTONDOWN: "left",
    WM_LBUTTONUP: "left",
    WM_RBUTTONDOWN: "right",
    WM_RBUTTONUP: "right",
    WM_MBUTTONDOWN: "middle",
    WM_MBUTTONUP: "middle",
}


def _forced_off() -> bool:
    return os.environ.get(FORCE_OFF_ENV, "").strip().lower() in {"0", "false", "off", "no"}


def mouse_suppression_enabled(task: Any) -> bool:
    """Read the global switch through the task's public global config API."""
    if _forced_off():
        return False
    try:
        getter = getattr(task, "get_global_config", None)
        if not callable(getter):
            return False
        return getter(mouse_suppression_option).get(MOUSE_SUPPRESSION_KEY) is True
    except Exception:
        return False


@dataclass(frozen=True)
class MouseHookEvent:
    """The small, platform-neutral part of a low-level mouse event the gate uses."""

    message: int
    wparam: int = 0
    flags: int = 0


@dataclass
class MouseSuppressionRecord:
    protection: str
    reason: str = ""
    dispatch: str = "not_attempted"
    action: str = "unverified"
    budget_seconds: float = 0.0
    requested_at: float | None = None
    ready_at: float | None = None
    released_at: float | None = None
    hook_installed: bool = False
    unhook_confirmed: bool = False
    install_attempts: int = 0
    unhook_attempts: int = 0
    counters: dict[str, int] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "protection": self.protection,
            "reason": self.reason,
            "dispatch": self.dispatch,
            "action": self.action,
            "budget_seconds": self.budget_seconds,
            "requested_at": self.requested_at,
            "ready_at": self.ready_at,
            "released_at": self.released_at,
            "hook_installed": self.hook_installed,
            "unhook_confirmed": self.unhook_confirmed,
            "install_attempts": self.install_attempts,
            "unhook_attempts": self.unhook_attempts,
            "counters": dict(self.counters),
        }


class MouseSuppressionCancelled(RuntimeError):
    """A lease was cancelled before its click was sent."""


def _executor_of(task: Any) -> Any:
    return task if hasattr(task, "interaction") else getattr(task, "executor", None)


def _driver_error(driver: Any) -> Any:
    try:
        return getattr(driver, "error", None)
    except Exception as exc:
        return exc


def _button_key(message: int, wparam: int) -> str | None:
    if message in _BUTTONS:
        return _BUTTONS[message]
    if message in (WM_XBUTTONDOWN, WM_XBUTTONUP):
        # XBUTTON1/XBUTTON2 are in the high word of the message mouse key state.
        button = ((int(wparam) >> 16) & 0xFFFF)
        if button == 1:
            return "x1"
        if button == 2:
            return "x2"
    return None


class ReleaseCancellation:
    """Bridge P0-1's forced-release notification into a pre-dispatch stop signal."""

    def __init__(self, task: Any):
        self.cancelled = threading.Event()
        self._lease: MouseSuppressionLease | None = None
        self._unregister = register_release_hook(task, self._on_release)

    def _on_release(self) -> threading.Event | None:
        self.cancelled.set()
        lease = self._lease
        if lease is not None and lease.protection in {"requested", "armed"}:
            return lease.released_event
        return None

    def attach(self, lease: "MouseSuppressionLease") -> None:
        self._lease = lease

    def close(self) -> None:
        if self._unregister is not None:
            self._unregister()
            self._unregister = None


class _WindowsLowLevelMouseHook:
    """One short-lived WH_MOUSE_LL pump, owned by exactly one lease."""

    def __init__(self) -> None:
        self.ready = threading.Event()
        self.released = threading.Event()
        self.go = threading.Event()
        self.stop = threading.Event()
        self.error: BaseException | None = None
        self.install_attempts = 0
        self.unhook_attempts = 0
        self.installed = False
        self.unhook_confirmed = False
        self._swallow: Callable[[MouseHookEvent], bool] | None = None
        self._keep_running: Callable[[], bool] | None = None
        self._thread: threading.Thread | None = None

    def start(self, swallow: Callable[[MouseHookEvent], bool], keep_running: Callable[[], bool]) -> None:
        self._swallow, self._keep_running = swallow, keep_running
        self._thread = threading.Thread(target=self._run, name="ok-spa-mouse-suppression", daemon=True)
        self._thread.start()

    def request_stop(self) -> None:
        self.stop.set()
        self.go.set()

    def _run(self) -> None:
        user32 = None
        kernel32 = None
        hook_handle = None
        hook_proc = None
        try:
            from ctypes import wintypes

            user32 = ctypes.WinDLL("user32", use_last_error=True)
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            lresult = ctypes.c_ssize_t
            hook_type = ctypes.WINFUNCTYPE(lresult, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)

            class _MsllHookStruct(ctypes.Structure):
                _fields_ = [
                    ("pt", wintypes.POINT), ("mouseData", wintypes.DWORD),
                    ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                    ("dwExtraInfo", ctypes.c_size_t),
                ]

            kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
            kernel32.GetModuleHandleW.restype = ctypes.c_void_p
            user32.SetWindowsHookExW.argtypes = [
                ctypes.c_int, hook_type, ctypes.c_void_p, wintypes.DWORD,
            ]
            user32.SetWindowsHookExW.restype = ctypes.c_void_p
            user32.CallNextHookEx.argtypes = [
                ctypes.c_void_p, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM,
            ]
            user32.CallNextHookEx.restype = lresult
            user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
            user32.UnhookWindowsHookEx.restype = wintypes.BOOL
            user32.PeekMessageW.argtypes = [
                ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT,
                wintypes.UINT, wintypes.UINT,
            ]
            user32.PeekMessageW.restype = wintypes.BOOL
            user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
            user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
            user32.DispatchMessageW.restype = lresult

            def _procedure(code: int, wparam: int, lparam: int) -> int:
                try:
                    if code == 0 and lparam and self._swallow is not None:
                        info = ctypes.cast(lparam, ctypes.POINTER(_MsllHookStruct)).contents
                        if self._swallow(MouseHookEvent(int(wparam), int(info.mouseData), int(info.flags))):
                            return 1
                except BaseException:
                    # A hook must fail open and must never unwind into user32.
                    pass
                try:
                    return int(user32.CallNextHookEx(hook_handle, code, wparam, lparam) or 0)
                except BaseException:
                    return 0

            hook_proc = hook_type(_procedure)  # keep a strong reference until after unhook
            self.install_attempts = 1
            hook_handle = user32.SetWindowsHookExW(WH_MOUSE_LL, hook_proc, kernel32.GetModuleHandleW(None), 0)
            if not hook_handle:
                self.error = ctypes.WinError(ctypes.get_last_error())
                return
            self.installed = True
            self.ready.set()
            self.go.wait()
            msg = wintypes.MSG()
            while not self.stop.is_set() and self._keep_running is not None and self._keep_running():
                while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
                    user32.TranslateMessage(ctypes.byref(msg))
                    user32.DispatchMessageW(ctypes.byref(msg))
                time.sleep(0.001)
        except BaseException as exc:
            self.error = exc
        finally:
            self.ready.set()
            if user32 is not None and hook_handle is not None:
                self.unhook_attempts = 1
                try:
                    ok = bool(user32.UnhookWindowsHookEx(hook_handle))
                    self.unhook_confirmed = ok
                    if not ok:
                        self.error = self.error or ctypes.WinError(ctypes.get_last_error())
                except BaseException as exc:
                    self.error = self.error or exc
            hook_handle = None
            hook_proc = None
            self.released.set()


class MouseSuppressionLease:
    """A single-use, bounded lease; all mutable hook state belongs to this object."""

    def __init__(
        self, task: Any, guard: ReleaseCancellation, foreground_check: Callable[[], bool] | None,
        clock: Callable[[], float], hook_factory: Callable[[], Any] | None,
        requested_budget: float, ready_timeout: float,
    ):
        self._task = task
        self._guard = guard
        self._executor = _executor_of(task)
        self._foreground_check = foreground_check
        self._clock = clock
        self._requested_budget = requested_budget
        self._ready_timeout = ready_timeout
        self._lock = threading.RLock()
        self._state = "requested"
        self._reason = ""
        self._requested_at: float | None = None
        self._ready_at: float | None = None
        self._released_at: float | None = None
        self._armed_at: float | None = None
        self._deadline: float | None = None
        self._budget = 0.0
        self._pending: set[str] = set()
        self._counters: dict[str, int] = {
            "swallowed_move": 0, "swallowed_button": 0, "swallowed_wheel": 0,
            "passed_injected": 0, "passed_unmatched_release": 0,
            "passed_inactive": 0, "passed_unknown_message": 0, "passed_error": 0,
        }
        self.released_event = threading.Event()
        self._driver: Any = None
        self._stop_exception: BaseException | None = None
        self.last_record: MouseSuppressionRecord | None = None
        guard.attach(self)
        self._start(hook_factory)

    @property
    def protection(self) -> str:
        with self._lock:
            return "requested" if self._state == "closing" else self._state

    @property
    def reason(self) -> str:
        with self._lock:
            return self._reason

    def _set_reason(self, state: str, reason: str) -> None:
        if self._state in {"requested", "armed"}:
            self._state = state
            self._reason = reason

    def _start(self, hook_factory: Callable[[], Any] | None) -> None:
        now = self._clock()
        if os.name != "nt" and hook_factory is None:
            self._requested_at = now
            self._set_reason("unavailable", "unsupported_platform")
            self.released_event.set()
            self._released_at = now
            return
        try:
            budget = float(self._requested_budget)
        except (TypeError, ValueError, OverflowError):
            budget = 0.0
        if not (budget > 0) or budget != budget:
            self._requested_at = now
            self._set_reason("unavailable", "invalid_budget")
            self.released_event.set()
            self._released_at = now
            return
        self._budget = min(budget, MAX_GUARD_SECONDS)
        self._requested_at = now
        try:
            self._driver = hook_factory() if hook_factory is not None else _WindowsLowLevelMouseHook()
            self._driver.start(self._on_hook_event, self._keep_running)
        except BaseException:
            self._requested_at = now
            self._set_reason("unavailable", "hook_start_failed")
            self.released_event.set()
            self._released_at = now
            return
        ready = self._driver.ready.wait(self._ready_timeout)
        with self._lock:
            if self._state == "closing":
                return
            error = _driver_error(self._driver)
            if error is not None:
                self._state, self._reason = "unavailable", "hook_install_failed"
            elif not ready:
                self._state, self._reason = "unavailable", "hook_not_ready"
            elif self._foreground_check is None:
                self._state, self._reason = "unavailable", "foreground_check_unavailable"
            elif self._guard.cancelled.is_set():
                self._state, self._reason = "cancelled", "forced_cleanup"
            elif not mouse_suppression_enabled(self._task):
                self._state, self._reason = "disabled", "config_disabled"
            else:
                now = self._clock()
                self._ready_at = now
                self._armed_at = now
                self._deadline = now + self._budget
                self._ready_at = now
                self._state = "armed"
                go = getattr(self._driver, "go", None)
                if go is not None:
                    go.set()
            armed = self._state == "armed"
        if not armed:
            self._request_stop()
            self._wait_released(self._ready_timeout)

    def _request_stop(self) -> None:
        if self._driver is not None:
            try:
                self._driver.request_stop()
            except BaseException as exc:
                with self._lock:
                    self._stop_exception = exc
                    if self._state in {"requested", "closing", "armed"}:
                        self._state, self._reason = "failed", "stop_request_failed"

    def _live_allowed(self) -> tuple[bool, str]:
        try:
            if _forced_off() or not mouse_suppression_enabled(self._task):
                return False, "config_disabled"
            exit_check = getattr(self._task, "exit_is_set", None)
            if callable(exit_check) and exit_check():
                return False, "stopped"
            if getattr(self._task, "enabled", True) is False:
                return False, "disabled_task"
            if getattr(self._task, "paused", False) is True:
                return False, "paused"
            executor = getattr(self._task, "executor", None)
            exit_event = getattr(executor, "exit_event", None)
            if exit_event is not None and exit_event.is_set():
                return False, "stopped"
            if getattr(executor, "is_paused", False) is True:
                return False, "paused"
            if self._executor is not None and executor is not self._executor:
                return False, "executor_changed"
            if self._foreground_check is None or self._foreground_check() is not True:
                return False, "not_foreground"
        except BaseException:
            return False, "live_check_failed"
        return True, ""

    def _keep_running(self) -> bool:
        with self._lock:
            if self._state != "armed":
                return False
            now = self._clock()
            if now >= self._deadline:
                self._stop_locked("expired", "deadline")
                return False
            if self._guard.cancelled.is_set():
                self._stop_locked("cancelled", "forced_cleanup")
                return False
            allowed, reason = self._live_allowed()
            if not allowed:
                state = "disabled" if reason == "config_disabled" else "cancelled"
                self._stop_locked(state, reason)
                return False
            return True

    def _stop_locked(self, state: str, reason: str) -> None:
        if self._state != "armed":
            return
        self._state, self._reason = state, reason
        self._pending.clear()
        self._request_stop()

    def _on_hook_event(self, event: MouseHookEvent) -> bool:
        try:
            return self.filter_event(event)
        except BaseException:
            with self._lock:
                self._counters["passed_error"] += 1
                self._stop_locked("failed", "filter_error")
            return False

    def filter_event(self, event: MouseHookEvent) -> bool:
        """Return True only for a physical event swallowed by an active lease."""
        with self._lock:
            if self._state != "armed":
                self._counters["passed_inactive"] += 1
                return False
            if not self._keep_running():
                self._counters["passed_inactive"] += 1
                return False
            if int(event.flags) & (LLMHF_INJECTED | LLMHF_LOWER_IL_INJECTED):
                self._counters["passed_injected"] += 1
                return False
            message = int(event.message)
            if message == WM_MOUSEMOVE:
                self._counters["swallowed_move"] += 1
                return True
            if message in {WM_MOUSEWHEEL, WM_MOUSEHWHEEL}:
                self._counters["swallowed_wheel"] += 1
                return True
            key = _button_key(message, int(event.wparam))
            if key is not None:
                if message in {WM_LBUTTONUP, WM_RBUTTONUP, WM_MBUTTONUP, WM_XBUTTONUP}:
                    if key in self._pending:
                        self._pending.remove(key)
                        self._counters["swallowed_button"] += 1
                        return True
                    self._counters["passed_unmatched_release"] += 1
                    return False
                if key not in self._pending:
                    self._pending.add(key)
                self._counters["swallowed_button"] += 1
                return True
            self._counters["passed_unknown_message"] += 1
            return False

    def _wait_released(self, timeout: float) -> bool:
        try:
            return bool(self._driver is not None and self._driver.released.wait(timeout))
        except BaseException:
            return False

    def _finish_release(self, ok: bool) -> None:
        with self._lock:
            error = _driver_error(self._driver) if self._driver is not None else None
            if self._state == "closing":
                if ok and error is None and getattr(self._driver, "unhook_confirmed", True) is not False:
                    self._state, self._reason = "released", self._reason
                    self._released_at = self._clock()
                else:
                    self._state = "failed"
                    self._reason = "driver_error" if error is not None else "unhook_timeout"
            elif self._state in {"expired", "cancelled", "disabled"}:
                if error is not None or (self._driver is not None and getattr(self._driver, "unhook_confirmed", True) is False):
                    self._state = "failed"
                    self._reason = "unhook_failed" if getattr(self._driver, "installed", False) else "driver_error"
            elif self._state == "requested" and error is not None:
                self._state, self._reason = "failed", "driver_error"
            self.released_event.set()

    def release(self) -> "MouseSuppressionLease":
        """Stop swallowing, wait a bounded time, and never retry installation."""
        with self._lock:
            if self._state == "armed":
                self._state, self._reason = "closing", "released_by_owner"
                self._pending.clear()
                self._request_stop()
            elif self._state == "requested":
                self._state, self._reason = "closing", "released_before_arm"
                self._request_stop()
                self._ready_at = self._requested_at
            elif self._state in {"unavailable", "released", "failed"} and self._driver is not None:
                self._request_stop()
        ok = self._wait_released(DEFAULT_RELEASE_CONFIRM_SECONDS)
        self._finish_release(ok)
        return self

    def cancellation_reason(self) -> str:
        with self._lock:
            if self._guard.cancelled.is_set():
                return "forced_cleanup"
            return self._reason if self._state == "cancelled" else ""

    def record(self, dispatch: str = "not_attempted") -> MouseSuppressionRecord:
        with self._lock:
            driver = self._driver
            protection = "requested" if self._state == "closing" else self._state
            record = MouseSuppressionRecord(
                protection=protection, reason=self._reason, dispatch=dispatch,
                action="unverified", budget_seconds=self._budget,
                requested_at=self._requested_at, ready_at=self._ready_at,
                released_at=self._released_at,
                hook_installed=bool(getattr(driver, "installed", False)),
                unhook_confirmed=bool(getattr(driver, "unhook_confirmed", False)),
                install_attempts=int(getattr(driver, "install_attempts", 0)),
                unhook_attempts=int(getattr(driver, "unhook_attempts", 0)),
                counters=dict(self._counters),
            )
            self.last_record = record
            return record


def open_mouse_suppression_lease(
    task: Any, guard: ReleaseCancellation, foreground_check: Callable[[], bool] | None,
    *, clock: Callable[[], float] = time.monotonic, hook_factory: Callable[[], Any] | None = None,
    budget: float = MAX_GUARD_SECONDS, ready_timeout: float = DEFAULT_READY_TIMEOUT_SECONDS,
) -> MouseSuppressionLease:
    return MouseSuppressionLease(task, guard, foreground_check, clock, hook_factory, budget, ready_timeout)


def click_with_mouse_suppression(
    task: Any, ticket: Any, raw_x: int, raw_y: int, *, guard: ReleaseCancellation,
    before_dispatch: Callable[[], None], after_sleep: float = 0.0,
    foreground_check: Callable[[], bool], clock: Callable[[], float] = time.monotonic,
    hook_factory: Callable[[], Any] | None = None,
    ready_timeout: float = DEFAULT_READY_TIMEOUT_SECONDS,
) -> MouseSuppressionRecord:
    """Dispatch once through ok-script, then sleep only after a confirmed release."""
    lease = open_mouse_suppression_lease(
        task, guard, foreground_check, clock=clock, hook_factory=hook_factory, ready_timeout=ready_timeout,
    )
    dispatch = "not_attempted"
    try:
        if lease.protection == "cancelled":
            raise MouseSuppressionCancelled(lease.cancellation_reason() or "cancelled")
        # Re-run the original safety check after hook negotiation, including
        # when protection became unavailable/disabled and we will fall back.
        before_dispatch()
        if guard.cancelled.is_set() or lease.protection == "cancelled":
            raise MouseSuppressionCancelled(lease.cancellation_reason() or "forced_cleanup")
        try:
            task.click(raw_x, raw_y, down_time=CLICK_HOLD_SECONDS, after_sleep=0)
            dispatch = "returned"
        except BaseException:
            dispatch = "raised"
            raise
    finally:
        lease.release()
        # One-shot bridge: do not leave this callback registered during the
        # post-click command sleep or any subsequent gesture.
        guard.close()
        finish = getattr(ticket, "finish", None)
        if callable(finish):
            finish(dispatch)
        record = lease.record(dispatch)
        try:
            logger.info(f"mouse suppression: {record.as_dict()}")
        except Exception:
            pass
    if dispatch == "returned" and after_sleep > 0:
        # Even a short-after-sleep command sleep belongs after the foreground release.
        task.sleep(after_sleep)
    return record
