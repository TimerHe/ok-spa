"""Relative mouse-delta camera steering shared by training and hotel flows.

The reference game turns the camera from raw horizontal mouse deltas rather
than absolute screen coordinates.  Foreground windows, child sessions and the
explicit experimental background backend each deliver those deltas through a
different transport, so the transport selection lives here instead of being
copied into every feature that needs to look around.

``CursorSyncBackground`` 的窗口消息不能转动镜头：本项目实测表明游戏在后台
会忽略镜头/移动消息，且镜头只认真实鼠标的相对位移。因此它
在转向时先把游戏窗口切回真实前台，用 ``mouse_event`` 发相对位移，再把临时
借用的光标还给用户；其它菜单点击与战斗按键仍留在后台后端。
"""
from __future__ import annotations

from src.compat.ok_script.navigation import (
    ensure_navigation_foreground,
    uses_foreground_navigation,
)
from src.compat.ok_script.interactions import is_cursor_sync_interaction
from src.input_guard import is_background_interaction, is_child_session_interaction

# These are relative mouse deltas in a 1920-wide game client.  The reference's
# 100px/25px nudges were much too slow on this client.  Live reward steering
# measured about 0.083 screen pixels per mouse count, so the former 900px/300px/
# 100px steps often needed a dozen tiny corrections.  Double every step; after
# crossing the marker, keep using the smaller medium/fine levels instead of
# jumping back to a coarse turn on every frame.
TURN_STEPS = {
    "left": -1800, "right": 1800,
    "left_small": -600, "right_small": 600,
    "left_fine": -200, "right_fine": 200,
}
TURN_CURSOR_MARGIN = 8


def turn_anchor_x(width, dx):
    """Return the in-client start closest to centre that fits the whole delta."""
    margin = TURN_CURSOR_MARGIN
    low = max(margin, margin - dx)
    high = min(width - 1 - margin, width - 1 - margin - dx)
    if low > high:
        raise RuntimeError("视角目标超出游戏画面，未调整视角")
    return min(max(width // 2, low), high)


def turn_view(task, session, guard, direction, feature="历练", step: int | None = None):
    """Turn the in-game camera by ``direction`` and re-check the input guard.

    Raises :class:`RuntimeError` with a user-facing reason when the window is
    not 16:9, focus or cursor ownership was lost, or the requested direction is
    unknown.  ``guard`` is called before and after the input; transports that
    are not foreground sessions still run it explicitly.

    ``step`` optionally overrides the fixed relative-mouse count for
    proportional steering (for example when aligning a hotel door); it must
    have the same sign as ``direction`` and stay within one full sweep.
    """
    if direction not in TURN_STEPS:
        raise RuntimeError(f"{feature}视角方向不明")
    if step is None:
        step = TURN_STEPS[direction]
    if (not isinstance(step, int) or isinstance(step, bool) or step == 0
            or abs(step) > abs(TURN_STEPS["right"])
            or (step > 0) != direction.startswith("right")):
        raise RuntimeError(f"{feature}视角转向幅度无效")
    guard()
    interaction = getattr(getattr(task, "executor", None), "interaction", None)
    if is_child_session_interaction(interaction):
        # 子会话里游戏窗口的 hwnd 只存在于子会话，宿主拿不到（hwnd=0）。
        # 由 agent 在子会话内移动指针：先绝对定位到合法锚点，再发一次相对
        # 移动（对应前台路径的 SetCursorPos + mouse_event），让游戏收到真正
        # 的鼠标位移来转动镜头，同时不碰宿主桌面上的鼠标。
        capture = getattr(interaction, "capture", None)
        width = int(getattr(capture, "width", 0) or 0)
        height = int(getattr(capture, "height", 0) or 0)
        if width <= 0 or height <= 0 or abs(width / height - 16 / 9) > 0.015:
            raise RuntimeError(f"游戏画面不是 16:9，未调整{feature}视角")
        dx = round(step * width / 1920)
        x = turn_anchor_x(width, dx)
        y = height // 2
        interaction.move(x, y)
        interaction.move_relative(dx, 0)
        guard()
        return
    if is_background_interaction(interaction) and not is_cursor_sync_interaction(interaction):
        # 显式实验后端 PostMessage：保持原有窗口消息路径（不改行为）。
        capture = getattr(interaction, "capture", None)
        width = int(getattr(capture, "width", 0) or 0)
        height = int(getattr(capture, "height", 0) or 0)
        if width <= 0 or height <= 0 or abs(width / height - 16 / 9) > 0.015:
            raise RuntimeError(f"游戏画面不是 16:9，未调整{feature}视角")
        dx = round(step * width / 1920)
        # Doubled coarse turns can be wider than half a 1920-wide client.
        # Pick the valid start closest to the centre so the whole relative
        # delta stays inside the captured frame without being split.
        x = turn_anchor_x(width, dx)
        y = height // 2
        # 用 PostMessage 向游戏窗口发送 WM_MOUSEMOVE，不移动真实光标。
        interaction.move(x, y)
        interaction.move(x + dx, y)
        return
    if uses_foreground_navigation(task):
        # 镜头与移动消息在后台会被忽略；先把游戏切回真实前台。
        ensure_navigation_foreground(task, f"未能将游戏切回前台，未调整{feature}视角")
        guard()
        _turn_with_real_mouse(task, guard, step, feature, reposition=True)
        return
    if not session.foreground():
        raise RuntimeError(f"游戏失去焦点，未调整{feature}视角")
    _turn_with_real_mouse(task, guard, step, feature, reposition=False)


def _restore_cursor(win32gui, win32api, original, moved):
    """后台导航临时借用光标后归还；用户已经移动光标时不抢回。"""
    try:
        if tuple(win32gui.GetCursorPos()) == tuple(moved):
            win32api.SetCursorPos(original)
    except Exception:
        pass


def _turn_with_real_mouse(task, guard, step, feature, *, reposition):
    """用真实鼠标相对位移转向。

    ``reposition`` 为真时表示这是从后台导航切回前台的场景：用户光标可能
    不在游戏窗口内，先放到能容纳整段位移的锚点，转完再把光标还给用户。
    前台模式保持原行为：光标必须在游戏内，不移动用户光标。
    """
    try:
        import win32api
        import win32con
        import win32gui
    except ImportError as exc:
        raise RuntimeError(f"当前环境无法调整{feature}视角") from exc
    hwnd = getattr(getattr(task, "hwnd", None), "hwnd", None)
    if not isinstance(hwnd, int) or hwnd <= 0:
        raise RuntimeError(f"未确认游戏窗口，未调整{feature}视角")
    left, top, right, bottom = win32gui.GetClientRect(hwnd)
    width, height = right - left, bottom - top
    if width <= 0 or height <= 0 or abs(width / height - 16 / 9) > 0.015:
        raise RuntimeError(f"游戏客户区不是 16:9，未调整{feature}视角")
    dx = round(step * width / 1920)
    pos = win32gui.GetCursorPos()
    x, y = win32gui.ScreenToClient(hwnd, pos)
    original = pos if reposition else None
    inside = (0 <= x < width and 0 <= y < height
              and win32gui.WindowFromPoint(pos) == hwnd)
    if not inside:
        if not reposition:
            raise RuntimeError(f"鼠标位置或目标被遮挡，未调整{feature}视角")
        anchor_x = turn_anchor_x(width, dx)
        anchor = win32gui.ClientToScreen(hwnd, (anchor_x, height // 2))
        win32api.SetCursorPos(anchor)
        pos = win32gui.GetCursorPos()
        x, y = win32gui.ScreenToClient(hwnd, pos)
        if (not (0 <= x < width and 0 <= y < height)
                or win32gui.WindowFromPoint(pos) != hwnd):
            raise RuntimeError(f"鼠标位置或目标被遮挡，未调整{feature}视角")
    if not 0 <= x + dx < width:
        # A full reward search needs more horizontal travel than one
        # cursor sweep.  A doubled coarse step is wider than half of the
        # client, so a fixed centre would still leave from the edge.  Pick
        # the valid start closest to the centre that fits the whole delta.
        anchor_x = turn_anchor_x(width, dx)
        anchor = win32gui.ClientToScreen(hwnd, (anchor_x, height // 2))
        win32api.SetCursorPos(anchor)
        pos = win32gui.GetCursorPos()
        x, y = win32gui.ScreenToClient(hwnd, pos)
    moved = (pos[0] + dx, pos[1])
    if (not (0 <= x < width and 0 <= x + dx < width and 0 <= y < height)
            or win32gui.WindowFromPoint(pos) != hwnd
            or win32gui.WindowFromPoint(moved) != hwnd):
        raise RuntimeError(f"鼠标位置或目标被遮挡，未调整{feature}视角")
    try:
        win32api.mouse_event(win32con.MOUSEEVENTF_MOVE, dx, 0, 0, 0)
    finally:
        if original is not None:
            _restore_cursor(win32gui, win32api, original, moved)
    guard()
