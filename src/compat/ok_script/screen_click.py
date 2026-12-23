"""Validated foreground click for a screen point in a game/launcher window.

Reuses the existing PynputInteraction contract already pinned by the launcher
click tests.  It is deliberately narrower than task input: callers must know
the exact window and screen point; refusal raises and never falls back to
PostMessage/background input.
"""

from __future__ import annotations

from src.compat.ok_script import launcher_click
from src.compat.ok_script.launcher_click import BUTTON_HOLD_SECONDS


class ScreenClickError(RuntimeError):
    """The point was not clicked safely; the message is user-facing."""


def click_screen_point(
    hwnd,
    x,
    y,
    *,
    hold_seconds: float = BUTTON_HOLD_SECONDS,
    expected_pid: int | None = None,
) -> None:
    """Click a screen pixel using the default foreground Pynput path.

    The window must be visible, not minimised, own the foreground, resolve via
    ``WindowFromPoint`` and (when supplied) belong to ``expected_pid``.  The
    actual button press remains ``PynputInteraction.click`` re-checking focus;
    there is no background-input fallback.
    """
    launcher_click.click_validated_point(
        hwnd,
        x,
        y,
        hold_seconds=hold_seconds,
        expected_pid=expected_pid,
        interaction_factory=_pynput_interaction,
        error_type=ScreenClickError,
        label='游戏',
    )


def _pynput_interaction(hwnd):
    # Kept as a module-level seam so contract tests can replace the framework
    # interaction without sending real mouse input (same pattern as launcher).
    return launcher_click._pynput_interaction(hwnd)
