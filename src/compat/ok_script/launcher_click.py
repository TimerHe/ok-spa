"""Click official-launcher buttons through ok-script's public foreground interaction.

Why this adapter exists (ok-script 3.0.31)
------------------------------------------
The official Silver Palace launcher is clicked before any ok-script task or
executor exists, so ``BaseTask.click`` / ``executor.interaction`` are not
available there.  ``src.quick_launch`` used to press the button with raw
``win32api.SetCursorPos`` + ``win32api.mouse_event`` calls.  This adapter
instead builds ok-script's public ``PynputInteraction``
(``ok.device.interaction_methods.pynput``) around two small read-only
descriptors of the launcher window:

* ``_ScreenPointCapture`` — ``get_abs_cords(x, y)`` returns the screen point
  unchanged (the launcher button rectangle already comes from UI Automation in
  screen pixels);
* ``_LauncherWindow`` — ``is_foreground()`` reports whether the launcher is
  still the foreground window, which is exactly what
  ``PynputInteraction.clickable()`` checks before it presses a button.

``PynputInteraction.click`` then moves the real cursor with the Pynput mouse
controller, presses and releases the left button after ``down_time`` seconds.

Safety checks that stay here, before the framework interaction is called: the
window must still be shown and not minimised, it must own the foreground, and
``WindowFromPoint`` must resolve to it (``src.compat.ok_script.window_probe``).
Losing the foreground at any check refuses the click; it never clicks whatever
window happens to be in front.

Version guard
-------------
ok-script is pinned to 3.0.31 (``requirements.txt`` / ``pyproject.toml``).
``TestLauncherClickContract`` in ``tests/TestInputGuard.py`` pins the
``PynputInteraction.__init__(capture, hwnd_window)`` /
``click(x, y, down_time=...)`` signature and the ``get_abs_cords`` /
``is_foreground`` / ``clickable`` contract this adapter relies on.  An upgrade
that changes them fails that test loudly instead of raising ``AttributeError``
in the middle of a launch.

Impact scope and removal
------------------------
Only ``src/quick_launch.py`` (``_mouse_click_button``) calls this module.  No
other input path changes; tasks keep using ``executor.interaction``.  Remove
this adapter when ok-script offers a standalone foreground click helper that
takes a window handle and a screen point (or the launcher becomes an ok-script
device the executor can drive).
"""

from __future__ import annotations

from src.compat.ok_script.window_probe import (
    is_window_shown,
    point_hits_window,
    window_root,
)

BUTTON_HOLD_SECONDS = 0.05


class LauncherClickError(RuntimeError):
    """The launcher button could not be clicked safely; the message is user-facing."""


def _foreground_root() -> int:
    try:
        import win32gui

        return window_root(win32gui.GetForegroundWindow())
    except Exception:
        return 0


def is_launcher_clickable(hwnd) -> bool:
    """Whether ``hwnd`` is currently shown and owns the desktop foreground."""
    root = window_root(hwnd)
    if not root or not is_window_shown(root):
        return False
    return _foreground_root() == root


class _ScreenPointCapture:
    """Capture stand-in whose frame coordinates are screen coordinates."""

    def __init__(self, hwnd):
        self.hwnd = hwnd

    def get_abs_cords(self, x, y):
        return int(x), int(y)


class _LauncherWindow:
    """Window stand-in exposing the ``is_foreground`` gate PynputInteraction reads."""

    def __init__(self, hwnd):
        self.hwnd = window_root(hwnd)

    def is_foreground(self) -> bool:
        return is_launcher_clickable(self.hwnd)


def _pynput_interaction(hwnd):
    from ok.device.interaction_methods.pynput import PynputInteraction

    return PynputInteraction(_ScreenPointCapture(hwnd), _LauncherWindow(hwnd))


def _window_pid(hwnd):
    import win32process

    return int(win32process.GetWindowThreadProcessId(int(hwnd))[1])


def click_validated_point(
    hwnd,
    x,
    y,
    *,
    hold_seconds: float,
    expected_pid: int | None,
    interaction_factory,
    error_type,
    label: str,
) -> None:
    """Shared foreground-only click gate for the launcher and a game window."""
    root = window_root(hwnd)
    if not root or not is_window_shown(root):
        raise error_type(f'{label}窗口不可见或已最小化，已取消点击。请将窗口显示出来后重试。')
    if expected_pid is not None:
        try:
            actual_pid = _window_pid(root)
        except Exception as e:
            raise error_type(f'无法确认{label}窗口所属进程，已取消点击。') from e
        if actual_pid != int(expected_pid):
            raise error_type(f'{label}窗口不属于预期的游戏进程，已取消点击。')
    if _foreground_root() != root:
        raise error_type(f'{label}不在前台，已取消点击以避免误点其他窗口。请切回{label}后重试。')
    try:
        point = (int(x), int(y))
    except (TypeError, ValueError) as e:
        raise error_type(f'{label}按钮坐标无效，已取消点击。') from e
    if not point_hits_window(root, point[0], point[1]):
        raise error_type(f'{label}按钮被其他窗口遮挡，已取消点击。请移开遮挡窗口后重试。')
    interaction = interaction_factory(root)
    if not interaction.clickable():
        raise error_type(f'{label}刚刚失去前台焦点，已取消点击。请重试。')
    # PynputInteraction.click re-checks clickable(), moves to the screen point,
    # holds the left button for down_time seconds and releases it.
    interaction.click(point[0], point[1], down_time=float(hold_seconds))


def click_launcher_point(hwnd, x, y, *, hold_seconds: float = BUTTON_HOLD_SECONDS) -> None:
    """Click screen point ``(x, y)`` inside the launcher window ``hwnd``.

    Raises :class:`LauncherClickError` without sending any input when the
    launcher is hidden, minimised, unfocused or covered at the target point.
    """
    click_validated_point(
        hwnd,
        x,
        y,
        hold_seconds=hold_seconds,
        expected_pid=None,
        interaction_factory=_pynput_interaction,
        error_type=LauncherClickError,
        label='官方启动器',
    )
