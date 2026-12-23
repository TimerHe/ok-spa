"""Offline tests for Els-style foreground fallback during background navigation.

The real cursor, keyboard and Win32 modules are replaced with fakes so these
tests never touch the desktop or send input to a real game.
"""
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from src import keybindings
from src.camera_control import turn_view
from src.compat.ok_script import navigation
from src.compat.ok_script.cursor_sync import CursorSyncBackground
from src.compat.ok_script.navigation import (
    ensure_navigation_foreground,
    hold_navigation_key,
    press_navigation_key,
    release_navigation_key,
    uses_foreground_navigation,
)
from src.held_inputs import held_controls
from src.hotel.adapter import HotelSession
from src.training_flow import TrainingFlow, walk_hold_seconds

SCREEN = (100, 50)
GAME_HWND = 0x200
OTHER_HWND = 0x999


class FakeCapture:
    width = 1920
    height = 1080


class FakeWindow:
    def __init__(self, state):
        self.state = state
        self.hwnd = GAME_HWND
        self.top_hwnd = 0
        self.hwnds = []
        self.visible_monitors = []

    def get_top_window_cords(self, x, y):
        return int(x), int(y)

    def is_foreground(self):
        return self.state["foreground"]

    def bring_to_front(self):
        self.state["bring_calls"] += 1
        if self.state["bring_result"]:
            self.state["foreground"] = True
        return self.state["bring_result"]


def make_win32(state):
    """Fake win32 modules sharing one desktop state (cursor + game window)."""

    class Win32api:
        @staticmethod
        def SetCursorPos(point):
            state["cursor"] = (int(point[0]), int(point[1]))
            state["set_cursor"].append(state["cursor"])

        @staticmethod
        def mouse_event(flag, dx, dy, data, extra):
            state["moves"].append((flag, dx, dy))
            x, y = state["cursor"]
            state["cursor"] = (x + dx, y + dy)

    class Win32gui:
        @staticmethod
        def GetClientRect(hwnd):
            return 0, 0, 1920, 1080

        @staticmethod
        def GetCursorPos():
            return state["cursor"]

        @staticmethod
        def ScreenToClient(hwnd, point):
            return point[0] - SCREEN[0], point[1] - SCREEN[1]

        @staticmethod
        def ClientToScreen(hwnd, point):
            return point[0] + SCREEN[0], point[1] + SCREEN[1]

        @staticmethod
        def WindowFromPoint(point):
            x, y = point
            if SCREEN[0] <= x < SCREEN[0] + 1920 and SCREEN[1] <= y < SCREEN[1] + 1080:
                return GAME_HWND
            return OTHER_HWND

    return {
        "win32api": Win32api,
        "win32gui": Win32gui,
        "win32con": SimpleNamespace(MOUSEEVENTF_MOVE=1),
    }


def new_state(**overrides):
    state = {
        "foreground": False,
        "bring_result": True,
        "bring_calls": 0,
        "cursor": (5, 5),
        "set_cursor": [],
        "moves": [],
    }
    state.update(overrides)
    return state


class TestBackgroundTurnForeground(unittest.TestCase):
    def setUp(self):
        self.state = new_state()
        self.window = FakeWindow(self.state)
        self.interaction = CursorSyncBackground(FakeCapture(), self.window)
        self.task = SimpleNamespace(
            executor=SimpleNamespace(interaction=self.interaction), hwnd=self.window,
        )
        self.session = SimpleNamespace(foreground=Mock(return_value=False))
        self.guard = Mock()

    def test_turn_brings_game_to_front_when_cursor_is_outside(self):
        with patch.dict(sys.modules, make_win32(self.state)):
            turn_view(self.task, self.session, self.guard, "right", feature="旅馆")

        self.assertEqual(self.state["bring_calls"], 1)
        self.assertTrue(self.state["foreground"])
        self.session.foreground.assert_not_called()
        # Coarse right turn (1800 px) starts from the closest valid anchor to
        # the centre that still fits the delta, then restores the user cursor.
        self.assertEqual(self.state["set_cursor"][0], (SCREEN[0] + 111, SCREEN[1] + 540))
        self.assertEqual(self.state["moves"], [(1, 1800, 0)])
        self.assertEqual(self.state["cursor"], (5, 5))
        self.assertEqual(self.state["set_cursor"][-1], (5, 5))
        # Entry guard + guard after the window became foreground + final guard.
        self.assertEqual(self.guard.call_count, 3)

    def test_turn_restores_cursor_that_started_inside_game(self):
        self.state["cursor"] = (1000, 500)
        with patch.dict(sys.modules, make_win32(self.state)):
            turn_view(self.task, self.session, self.guard, "right_small", feature="历练")

        self.assertEqual(self.state["bring_calls"], 1)
        self.assertEqual(self.state["moves"], [(1, 600, 0)])
        self.assertEqual(self.state["cursor"], (1000, 500))
        self.assertEqual(self.state["set_cursor"], [(1000, 500)])

    def test_turn_raises_without_moving_when_game_cannot_be_activated(self):
        self.state["bring_result"] = False
        with patch.dict(sys.modules, make_win32(self.state)):
            with self.assertRaisesRegex(RuntimeError, "未能将游戏切回前台，未调整旅馆视角"):
                turn_view(self.task, self.session, self.guard, "right", feature="旅馆")

        self.assertEqual(self.state["bring_calls"], 1)
        self.assertFalse(self.state["foreground"])
        self.assertEqual(self.state["moves"], [])
        self.assertEqual(self.state["set_cursor"], [])
        # Only the entry guard ran; no input was sent after activation failed.
        self.assertEqual(self.guard.call_count, 1)


class TestNavigationKeyHelpers(unittest.TestCase):
    def setUp(self):
        self.state = new_state()
        self.window = FakeWindow(self.state)
        self.task = SimpleNamespace(hwnd=self.window)
        self.controller = Mock()
        patches = [
            patch.object(navigation, "_controller", return_value=self.controller),
            patch.object(navigation.time, "sleep"),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        self.addCleanup(navigation._held_keys.clear)

    def test_uses_foreground_navigation_only_for_cursor_sync_backend(self):
        window = FakeWindow(self.state)
        interaction = CursorSyncBackground(FakeCapture(), window)
        self.assertTrue(uses_foreground_navigation(
            SimpleNamespace(executor=SimpleNamespace(interaction=interaction)),
        ))
        self.assertFalse(uses_foreground_navigation(SimpleNamespace(
            executor=SimpleNamespace(interaction=object()),
        )))
        self.assertFalse(uses_foreground_navigation(SimpleNamespace(executor=None)))
        self.assertFalse(uses_foreground_navigation(object()))

    def test_press_activates_window_and_release_ignores_later_focus_loss(self):
        press_navigation_key(self.task, "w", "message")
        self.assertEqual(self.state["bring_calls"], 1)
        self.controller.press.assert_called_once_with("w")

        press_navigation_key(self.task, "w", "message")
        self.assertEqual(self.state["bring_calls"], 1)
        self.assertEqual(self.controller.press.call_count, 1)

        self.state["foreground"] = False
        release_navigation_key("w")
        self.controller.release.assert_called_once_with("w")
        release_navigation_key("w")
        self.assertEqual(self.controller.release.call_count, 1)
        self.assertNotIn("w", navigation._held_keys)

    def test_press_raises_when_activation_fails(self):
        self.state["bring_result"] = False
        with self.assertRaisesRegex(RuntimeError, "custom message"):
            press_navigation_key(self.task, "w", "custom message")
        self.controller.press.assert_not_called()
        self.assertNotIn("w", navigation._held_keys)

    def test_release_without_press_is_noop(self):
        release_navigation_key("a")
        self.controller.release.assert_not_called()

    def test_hold_presses_sleeps_and_releases(self):
        hold_navigation_key(self.task, "w", 0.3, "message", after_sleep=0.08)
        self.assertEqual(self.state["bring_calls"], 1)
        self.controller.press.assert_called_once_with("w")
        self.controller.release.assert_called_once_with("w")
        self.assertEqual(navigation.time.sleep.call_args_list, [
            call(navigation.FOREGROUND_SETTLE_SECONDS), call(0.3), call(0.08),
        ])
        self.assertNotIn("w", navigation._held_keys)


class TestActivationReleaseBeforeForeground(unittest.TestCase):
    def test_spoofed_activation_is_released_before_window_is_brought_to_front(self):
        state = new_state()
        window = FakeWindow(state)
        events = []
        original_bring = window.bring_to_front

        def bring():
            events.append("bring")
            return original_bring()

        window.bring_to_front = bring
        interaction = SimpleNamespace(
            release_spoofed_activation=lambda: events.append("release"),
        )
        task = SimpleNamespace(
            hwnd=window, executor=SimpleNamespace(interaction=interaction),
        )

        ensure_navigation_foreground(task, "custom message")

        self.assertEqual(events, ["release", "bring"])
        self.assertTrue(state["foreground"])


class TestHotelSessionForegroundKeys(unittest.TestCase):
    def setUp(self):
        self.state = new_state()
        self.window = FakeWindow(self.state)
        self.interaction = CursorSyncBackground(FakeCapture(), self.window)
        self.task = SimpleNamespace(
            executor=SimpleNamespace(interaction=self.interaction),
            hwnd=self.window,
            send_key=Mock(),
            send_key_down=Mock(),
            send_key_up=Mock(),
            mouse_down=Mock(),
            mouse_up=Mock(),
        )
        ensure = patch.object(HotelSession, "_ensure_running")
        ensure.start()
        self.addCleanup(ensure.stop)
        self.session = HotelSession(self.task)
        press = patch("src.hotel.adapter.press_navigation_key")
        release = patch("src.hotel.adapter.release_navigation_key")
        self.press = press.start()
        self.release = release.start()
        self.addCleanup(press.stop)
        self.addCleanup(release.stop)

    def test_key_down_and_up_use_real_keyboard_in_background(self):
        self.session.key_down("W")
        self.press.assert_called_once_with(
            self.task, "W", HotelSession.FOREGROUND_NAVIGATION_MESSAGE,
        )
        self.task.send_key_down.assert_not_called()
        self.assertIn("w", self.session._down_keys)

        self.session.key_up("W")
        self.release.assert_called_once_with("W", owner=self.task)
        self.task.send_key_up.assert_not_called()
        self.assertNotIn("w", self.session._down_keys)

    def test_release_held_releases_real_keys_once(self):
        self.session.key_down("w")
        self.session.release_held()
        self.release.assert_called_once_with("w", owner=self.task)
        self.assertEqual(self.session._down_keys, set())
        self.session.release_held()
        self.assertEqual(self.release.call_count, 1)

    def test_non_background_interaction_keeps_task_key_path(self):
        task = SimpleNamespace(
            executor=SimpleNamespace(interaction=None),
            hwnd=None,
            send_key=Mock(),
            send_key_down=Mock(),
            send_key_up=Mock(),
            mouse_down=Mock(),
            mouse_up=Mock(),
        )
        session = HotelSession(task)
        session.key_down("w")
        task.send_key_down.assert_called_once_with("w")
        self.press.assert_not_called()
        session.key_up("w")
        task.send_key_up.assert_called_once_with("w")
        self.release.assert_not_called()


class TestTrainingWalkForeground(unittest.TestCase):
    def setUp(self):
        self.state = new_state()
        self.window = FakeWindow(self.state)
        self.interaction = CursorSyncBackground(FakeCapture(), self.window)
        self.task = SimpleNamespace(
            executor=SimpleNamespace(interaction=self.interaction),
            hwnd=self.window,
            send_key=Mock(),
            send_key_down=Mock(),
            send_key_up=Mock(),
        )
        self.guard = Mock()
        session = SimpleNamespace(foreground=Mock(return_value=False), sleep=Mock())
        self.flow = TrainingFlow(self.task, session, "实战锻炼", self.guard)

    def _state(self):
        return SimpleNamespace(moves=0, walk_streak=0, reward=False)

    def test_background_walk_uses_real_key_through_navigation_helper(self):
        state = self._state()
        with patch("src.training_flow.hold_navigation_key") as hold:
            self.flow._approach_walk(state)

        hold.assert_called_once()
        args, kwargs = hold.call_args
        self.assertIs(args[0], self.task)
        self.assertEqual(args[1], keybindings.key_for("walk"))
        self.assertEqual(args[2], walk_hold_seconds(0))
        self.assertEqual(args[3], "未能将游戏切回前台，未在历练中移动")
        self.assertEqual(kwargs, {"after_sleep": 0.08})
        self.task.send_key.assert_not_called()
        self.assertEqual(self.guard.call_count, 2)
        self.assertEqual((state.moves, state.walk_streak), (1, 1))

    def test_non_background_interaction_keeps_send_key_path(self):
        task = SimpleNamespace(
            executor=SimpleNamespace(interaction=None), hwnd=None, send_key=Mock(),
        )
        session = SimpleNamespace(foreground=Mock(return_value=False), sleep=Mock())
        flow = TrainingFlow(task, session, "实战锻炼", Mock())
        state = self._state()
        with patch("src.training_flow.hold_navigation_key") as hold, \
                patch.object(flow, "_hold_key") as hold_key:
            flow._approach_walk(state)

        hold.assert_not_called()
        hold_key.assert_called_once_with(keybindings.key_for("walk"), walk_hold_seconds(0))
        self.assertEqual((state.moves, state.walk_streak), (1, 1))


class _NavigationExecutor:
    def __init__(self, interaction):
        self.interaction = interaction


class _NavigationOwner:
    """可弱引用的任务替身：executor 持有同一个 CursorSync 后端。"""

    def __init__(self, window, interaction):
        self.hwnd = window
        self.executor = _NavigationExecutor(interaction)


class TestNavigationKeyOwnership(unittest.TestCase):
    """导航真实按键纳入任务所有权：只能由按下它的任务释放。"""

    def setUp(self):
        self.state = new_state()
        self.window = FakeWindow(self.state)
        self.interaction = CursorSyncBackground(FakeCapture(), self.window)
        self.first = _NavigationOwner(self.window, self.interaction)
        self.second = _NavigationOwner(self.window, self.interaction)
        self.controller = Mock()
        patches = [
            patch.object(navigation, "_controller", return_value=self.controller),
            patch.object(navigation.time, "sleep"),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        self.addCleanup(navigation._held_keys.clear)
        self.addCleanup(navigation._held_owners.clear)

    def test_press_registers_key_in_ledger_for_the_pressing_task(self):
        press_navigation_key(self.first, "W", "message")
        self.assertEqual(
            held_controls(self.first.executor), frozenset({("key", "w")}),
        )
        self.assertEqual(held_controls(self.second.executor), frozenset())

    def test_other_task_cannot_release_a_key_pressed_by_first(self):
        press_navigation_key(self.first, "w", "message")
        self.assertFalse(release_navigation_key("w", owner=self.second))
        self.controller.release.assert_not_called()
        self.assertIn("w", navigation._held_keys)
        self.assertEqual(
            held_controls(self.first.executor), frozenset({("key", "w")}),
        )
        self.assertTrue(release_navigation_key("w", owner=self.first))
        self.controller.release.assert_called_once_with("w")
        self.assertNotIn("w", navigation._held_keys)
        self.assertEqual(held_controls(self.first.executor), frozenset())
        self.assertFalse(release_navigation_key("w", owner=self.first))
        self.assertEqual(self.controller.release.call_count, 1)

    def test_hold_releases_its_own_key_and_ledger(self):
        hold_navigation_key(self.first, "w", 0.3, "message", after_sleep=0.08)
        self.controller.press.assert_called_once_with("w")
        self.controller.release.assert_called_once_with("w")
        self.assertNotIn("w", navigation._held_keys)
        self.assertEqual(held_controls(self.first.executor), frozenset())

    def test_ownerless_release_still_works_for_legacy_callers(self):
        press_navigation_key(self.first, "a", "message")
        self.assertTrue(release_navigation_key("a"))
        self.controller.release.assert_called_once_with("a")
        self.assertEqual(held_controls(self.first.executor), frozenset())

    def test_activation_failure_does_not_register_ownership(self):
        self.state["bring_result"] = False
        with self.assertRaises(RuntimeError):
            press_navigation_key(self.first, "w", "message")
        self.controller.press.assert_not_called()
        self.assertEqual(held_controls(self.first.executor), frozenset())
        self.assertNotIn("w", navigation._held_keys)


if __name__ == "__main__":
    unittest.main()
