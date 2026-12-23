"""Launcher-side operations and short detection grace for startup hot updates.

The policy lives in :mod:`src.hot_update`.  This module only connects that
policy to the existing official-launcher window, process identity probing and
the default foreground input path.  It is used on a cold start, after the
launcher's start button was really clicked by this request.
"""

from __future__ import annotations

import math
import time

from ok import Logger

from src.compat.ok_script.screen_click import ScreenClickError, click_screen_point
from src.game_process_lease import GameProcessLease, _read_process_identity, probe_game_lease
from src.hot_update import (
    HotUpdateCancelled,
    HotUpdateResult,
    HotUpdateTimeouts,
    recover_hot_update,
)

logger = Logger.get_logger(__name__)

STARTUP_HOT_UPDATE_DETECTION_GRACE = 2.0
STARTUP_HOT_UPDATE_DETECTION_POLL = 0.25
_FALLBACK_WINDOW_TIMEOUT = 20.0


class StartupRecoveryOps:
    """Operations used by ``recover_hot_update``; no policy is duplicated here."""

    def __init__(self, executor, device: dict | None = None, *, launcher_exe: str | None = None,
                 raise_if_cancelled, launch_cancelled, game_process_ids,
                 find_game_window, activate_window, launch_fallback,
                 confirm_poll_interval: float,
                 clock=time.monotonic, sleep=time.sleep):
        self.executor = executor
        self.device = device
        self.launcher_exe = launcher_exe
        # Callbacks are injected by quick_launch.  Keeping this module below
        # the launcher owns avoids an import cycle in the dependency guard.
        self._raise_if_cancelled = raise_if_cancelled
        self._launch_cancelled = launch_cancelled
        self._game_process_ids = game_process_ids
        self._find_game_window = find_game_window
        self._activate_window = activate_window
        self._launch_fallback = launch_fallback
        self._confirm_poll_interval = float(confirm_poll_interval)
        self._clock = clock
        self._sleep = sleep
        self._prompt_pid: int | None = None
        self._prompt_window = 0

    @property
    def now(self) -> float:
        return float(self._clock())

    def sleep(self, seconds: float) -> None:
        self._sleep(max(0.0, seconds))

    def check_cancel(self) -> None:
        try:
            self._raise_if_cancelled()
        except self._launch_cancelled as exc:
            raise HotUpdateCancelled('用户取消了启动，已停止热更重启恢复') from exc

    def scan_words(self):
        from src.compat.ok_script.startup_ocr import scan_startup_ocr_words

        return scan_startup_ocr_words(self.executor)

    def game_pids(self) -> set[int]:
        self.check_cancel()
        return {int(pid) for pid in self._game_process_ids()}

    def _single_game_pid(self) -> int:
        pids = self.game_pids()
        if len(pids) != 1:
            raise RuntimeError(f'预期只有一个游戏进程，实际为 {sorted(pids)}')
        return next(iter(pids))

    def process_identity(self, pid: int):
        return _read_process_identity(int(pid))

    def pid_alive(self, pid: int, created: float) -> bool:
        status = probe_game_lease(GameProcessLease(pid=int(pid), create_time=float(created), exe=''))
        if status == 'unknown':
            # Unknown must never be interpreted as "old process exited" and
            # followed by a second launch.
            raise RuntimeError(f'无法确认旧游戏进程 {pid} 是否存活')
        return status == 'alive'

    def window_for(self, pids) -> int:
        windows: list[int] = []
        for pid in sorted({int(item) for item in pids}):
            window = int(self._find_game_window(int(pid)) or 0)
            if window:
                windows.append(window)
        if len(windows) > 1:
            raise RuntimeError(f'多个候选游戏窗口，无法唯一确认：{windows}')
        return windows[0] if windows else 0

    def activate_window(self) -> bool:
        self.check_cancel()
        pid = self._single_game_pid()
        hwnd = int(self._find_game_window(pid) or 0)
        if not hwnd:
            raise RuntimeError(f'游戏进程 {pid} 当前没有有效的 UnrealWindow')
        self._prompt_pid = pid
        self._prompt_window = hwnd
        return bool(self._activate_window(hwnd))

    def click(self, x: float, y: float) -> None:
        """Click an OCR client point after converting it to screen coordinates."""
        self.check_cancel()
        if not (math.isfinite(float(x)) and math.isfinite(float(y))):
            raise ScreenClickError('热更确认按钮坐标无效，已取消点击')
        pid = self._single_game_pid()
        hwnd = int(self._find_game_window(pid) or 0)
        if not hwnd or self._prompt_pid != pid or self._prompt_window != hwnd:
            raise ScreenClickError('热更确认目标进程或窗口已变化，已取消点击')
        try:
            import win32gui

            left, top, right, bottom = win32gui.GetClientRect(hwnd)
            client_x, client_y = (int(round(float(x))), int(round(float(y))))
            if client_x < left or client_y < top or client_x >= right or client_y >= bottom:
                raise ScreenClickError('热更确认按钮不在游戏客户端有效区域内，已取消点击')
            screen_x, screen_y = win32gui.ClientToScreen(hwnd, (client_x, client_y))
        except ScreenClickError:
            raise
        except Exception as exc:
            raise ScreenClickError(f'无法换算热更确认按钮到屏幕坐标：{exc}') from exc
        click_screen_point(hwnd, int(screen_x), int(screen_y), expected_pid=pid)

    def fallback_launch(self) -> int:
        """One bounded fallback launch that is positively owned by this request."""
        self.check_cancel()
        receipt = self._launch_fallback(self.device, self.launcher_exe)
        if not receipt.clicked:
            raise RuntimeError('官方启动器显示游戏已运行，未发送开始点击；不能把补拉起记为本进程所有')
        if len(receipt.new_pids) != 1:
            raise RuntimeError(f'补拉起后无法唯一确认新游戏进程：{receipt.new_pids}')
        pid = receipt.new_pids[0]
        deadline = self._clock() + _FALLBACK_WINDOW_TIMEOUT
        while True:
            self.check_cancel()
            hwnd = int(self._find_game_window(pid) or 0)
            if hwnd:
                return hwnd
            remaining = deadline - self._clock()
            if remaining <= 0:
                raise RuntimeError(f'补拉起的游戏进程 {pid} 未在限定时间内创建有效游戏窗口')
            self.sleep(min(self._confirm_poll_interval, remaining))


def run_startup_hot_update(
    executor,
    device: dict | None = None,
    *,
    ops: StartupRecoveryOps,
    launcher_exe: str | None = None,
    timeouts: HotUpdateTimeouts | None = None,
    detection_grace: float = STARTUP_HOT_UPDATE_DETECTION_GRACE,
    poll: float = STARTUP_HOT_UPDATE_DETECTION_POLL,
):
    """Observe for a short bounded window, then run the shared recovery policy.

    Each attempt uses the same single-flight policy.  No attempt waits for an
    ordinary startup screen: when no title/vocabulary match exists the policy
    returns immediately and only the small detection grace is consumed.
    """
    if poll <= 0 or detection_grace < 0:
        raise ValueError('启动热更检测的轮询必须大于 0，宽限时间不能为负')
    recovery_ops = ops
    deadline = recovery_ops.now + float(detection_grace)
    while True:
        result = recover_hot_update(recovery_ops, timeouts)
        if result.detected:
            return result
        remaining = deadline - recovery_ops.now
        if remaining <= 0:
            return result
        recovery_ops.sleep(min(poll, remaining))
