"""ok-script adapter for the Coffee Workshop state machine.

The original desktop script (Gloaming02/silverpalace-auto, MIT) drove Win32
capture and input directly.  This adapter supplies the same foreground-only
behaviour through ok-script's task frame/OCR/input APIs; the state machine and
the calibrated 1920x1080 vision code live in ``engine.py`` and ``vision.py``.
"""
from __future__ import annotations

import threading
import time

import cv2

from .engine import CoffeeExit
from src.foreground_session import ForegroundSession, redact_uid
from src.frame_geometry import (
    FrameGeometryError,
    REF_HEIGHT,
    REF_WIDTH,
    client_area,
    resize_reference,
)
from src.compat.ok_script.forced_release import force_release_input
from src.held_inputs import mark_released, register_pause_listener
from src.task_control import is_task_cancel


def reference_frame(frame):
    """Return a BGR 1920x1080 frame, or raise CoffeeExit for unusable input."""
    try:
        client = client_area(frame)
    except FrameGeometryError as error:
        if error.reason == "missing":
            raise CoffeeExit("未捕获到游戏画面，已停止") from None
        if error.reason == "invalid":
            raise CoffeeExit("游戏画面格式无效，已停止") from None
        raise CoffeeExit(
            "请将游戏客户区设为 16:9（咖啡工坊按 1920×1080 标定），已停止"
        ) from None
    return resize_reference(client, interpolation=cv2.INTER_LINEAR)


class CoffeeSession(ForegroundSession):
    """Foreground-only session backed by a running ``BaseTask``."""

    EXIT_ERROR = CoffeeExit
    NOT_FOREGROUND_MESSAGE = "游戏失去焦点或任务已暂停，已停止"
    CLICK_DOWN_TIME = 0.045
    CLICK_AFTER_SLEEP = 0.08
    SCREENSHOT_PREFIX = "coffee"
    _normalize_frame = staticmethod(reference_frame)

    def __init__(self, task):
        super().__init__(task)
        # Logical holds survive a focus/manual pause.  The pause controller
        # releases the real key at once; after resuming we press it again
        # before the engine's next frame, because the engine still believes
        # its long-lived key (for example the heat control) is down.
        self._hold_lock = threading.RLock()
        self._down_keys = {}
        self._physical_down = set()
        self._pause_unregister = register_pause_listener(task, self._on_pause_release)
        # The engine's original session interface uses no-argument methods.
        # Keep the class's static helpers for callers outside a running task,
        # while a real instance uses task timing that freezes on focus pause.
        self.sleep = self._active_sleep
        self.now = self._active_now

    def _on_pause_release(self):
        """The controller has just released our physical keys via its backend."""
        with self._hold_lock:
            interaction = getattr(getattr(self.task, "executor", None), "interaction", None)
            for name in list(self._physical_down):
                # Also covers a key_down that raced the controller's snapshot.
                try:
                    force_release_input(interaction, "key", self._down_keys.get(name, name))
                except Exception:
                    pass
                mark_released(self.task, "key", self._down_keys.get(name, name))
            self._physical_down.clear()

    def close(self):
        """Stop listening once this run's session is no longer used."""
        unregister = getattr(self, "_pause_unregister", None)
        if unregister is not None:
            unregister()
            self._pause_unregister = None

    def _restore_physical(self):
        """Re-press logical holds which a pause released on our behalf."""
        with self._hold_lock:
            for normalized, name in list(self._down_keys.items()):
                if normalized not in self._physical_down:
                    self.task.send_key_down(name)
                    self._physical_down.add(normalized)

    def _on_foreground_ready(self):
        self._restore_physical()

    def park_cursor(self):
        """Best-effort move to the reference's neutral (70%, 78%) position."""
        try:
            self._ensure_running()
            from src.frame_geometry import REF_HEIGHT, REF_WIDTH, map_reference_point
            relative_x, relative_y = map_reference_point(
                0.70 * REF_WIDTH, 0.78 * REF_HEIGHT, (REF_WIDTH, REF_HEIGHT),
                self._frame_geometry)
            self.task.move_relative(relative_x, relative_y)
        except CoffeeExit:
            raise
        except Exception as exc:
            if is_task_cancel(exc):
                raise
            # Parking the cursor is cosmetic for tile selection; the click has
            # already happened and the engine still performs the 0.115 s wait.
            pass

    def key_down(self, name):
        self._ensure_running()
        with self._hold_lock:
            self.task.send_key_down(name)
            normalized = str(name).strip().lower()
            self._down_keys[normalized] = name
            self._physical_down.add(normalized)

    def key_up(self, name):
        with self._hold_lock:
            normalized = str(name).strip().lower()
            try:
                self.task.send_key_up(name)
            finally:
                self._down_keys.pop(normalized, None)
                self._physical_down.discard(normalized)

    @staticmethod
    def sleep(seconds):
        time.sleep(max(0.0, float(seconds)))

    @staticmethod
    def now():
        return time.monotonic()

    def on_exit(self, message):
        """Called by the engine once with its final user-facing reason."""
        self.task.info_set("Coffee Reason", message)
