import sys
import unittest
from unittest.mock import Mock, patch

from src.compat.ok_script import screen_click


class TestScreenClick(unittest.TestCase):
    def setUp(self):
        self.gui = Mock()
        self.gui.GetAncestor.side_effect = lambda hwnd, flag: hwnd
        self.gui.IsWindow.return_value = True
        self.gui.IsWindowVisible.return_value = True
        self.gui.IsIconic.return_value = False
        self.gui.GetForegroundWindow.return_value = 123
        self.gui.WindowFromPoint.return_value = 123
        self.process = Mock()
        self.process.GetWindowThreadProcessId.return_value = (0, 777)
        self.interaction = Mock()
        self.interaction.clickable.return_value = True

    def _context(self):
        return (patch.dict(sys.modules, {"win32gui": self.gui, "win32process": self.process}),
                patch.object(screen_click, "_pynput_interaction", return_value=self.interaction))

    def test_foreground_click_uses_pynput_and_checks_expected_pid(self):
        modules, factory = self._context()
        with modules, factory as make:
            screen_click.click_screen_point(123, 1619, 918, expected_pid=777)
        self.process.GetWindowThreadProcessId.assert_called_once_with(123)
        make.assert_called_once_with(123)
        self.interaction.clickable.assert_called_once_with()
        self.interaction.click.assert_called_once_with(1619, 918, down_time=0.05)

    def test_wrong_pid_is_refused_before_factory_or_click(self):
        self.process.GetWindowThreadProcessId.return_value = (0, 888)
        modules, factory = self._context()
        with modules, factory as make:
            with self.assertRaisesRegex(screen_click.ScreenClickError, "不属于预期"):
                screen_click.click_screen_point(123, 1619, 918, expected_pid=777)
        make.assert_not_called()
        self.interaction.click.assert_not_called()

    def test_pid_probe_failure_is_refused_without_click(self):
        self.process.GetWindowThreadProcessId.side_effect = OSError("no pid")
        modules, factory = self._context()
        with modules, factory as make:
            with self.assertRaisesRegex(screen_click.ScreenClickError, "无法确认"):
                screen_click.click_screen_point(123, 1619, 918, expected_pid=777)
        make.assert_not_called()
        self.interaction.click.assert_not_called()

    def test_refusal_raises_instead_of_falling_back_to_background_input(self):
        self.gui.GetForegroundWindow.return_value = 456
        modules, factory = self._context()
        with modules, factory as make:
            with self.assertRaisesRegex(screen_click.ScreenClickError, "不在前台"):
                screen_click.click_screen_point(123, 1619, 918, expected_pid=777)
        make.assert_not_called()
        self.interaction.click.assert_not_called()


if __name__ == "__main__":
    unittest.main()
