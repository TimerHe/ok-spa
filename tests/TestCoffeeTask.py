"""Offline tests for the Coffee Workshop ok-script adapter and task wrapper."""
from __future__ import annotations

import time
import unittest
from unittest.mock import Mock, patch

import numpy as np
from ok.task.exceptions import FinishedException, TaskDisabledException

from src.coffee.adapter import CoffeeSession, redact_uid, reference_frame
from src.coffee.engine import CoffeeExit
from src.foreground_session import ForegroundSession
from src.tasks.AutoCoffeeTask import AutoCoffeeTask


def make_task():
    task = Mock()
    task.exit_is_set.return_value = False
    task._is_foreground.return_value = True
    task.next_frame.return_value = np.zeros((1080, 1920, 3), dtype=np.uint8)
    return task


class TestCoffeeSession(unittest.TestCase):
    def test_disabled_task_is_stopped_before_capture_or_click(self):
        task = make_task()
        task.enabled = False
        session = CoffeeSession(task)
        for action in (session.screen, lambda: session.click(960, 540)):
            with self.assertRaises(CoffeeExit) as caught:
                action()
            self.assertEqual(str(caught.exception), "任务已停止")
        task.next_frame.assert_not_called()
        task.click_relative.assert_not_called()

    def test_reference_frame_resizes_16_by_9_and_crops_known_title_bar(self):
        resized = reference_frame(np.zeros((720, 1280, 3), dtype=np.uint8))
        self.assertEqual(resized.shape, (1080, 1920, 3))
        self.assertEqual(resized.dtype, np.uint8)

        titled = np.zeros((1134, 1924, 3), dtype=np.uint8)
        titled[52:1132, :] = 91
        cropped = reference_frame(titled)
        self.assertEqual(cropped.shape, (1080, 1920, 3))
        self.assertTrue(np.all(cropped[20:40, 20:40] == 91))

    def test_reference_frame_rejects_missing_and_wrong_aspect(self):
        for frame in (None, np.zeros((1440, 2304, 3), dtype=np.uint8),
                      np.zeros((1080,), dtype=np.uint8)):
            with self.subTest(shape=getattr(frame, "shape", None)):
                with self.assertRaises(CoffeeExit):
                    reference_frame(frame)
        with self.assertRaises(CoffeeExit) as caught:
            reference_frame(np.zeros((1440, 2304, 3), dtype=np.uint8))
        self.assertIn("16:9", str(caught.exception))

    def test_uid_redaction(self):
        self.assertEqual(redact_uid("UID: 123456789 ok"), "UID:**** ok")
        self.assertEqual(redact_uid("uid： 42"), "UID:****")
        self.assertEqual(redact_uid("no account here"), "no account here")

    def test_screen_checks_stop_focus_and_capture(self):
        task = make_task()
        task.next_frame.return_value = np.zeros((720, 1280, 3), dtype=np.uint8)
        session = CoffeeSession(task)
        self.assertEqual(session.screen().shape, (1080, 1920, 3))

        task.exit_is_set.return_value = True
        with self.assertRaises(CoffeeExit) as caught:
            session.screen()
        self.assertIn("任务已停止", str(caught.exception))

        task = make_task()
        task._is_foreground.return_value = False
        with self.assertRaises(CoffeeExit) as caught:
            CoffeeSession(task).screen()
        self.assertIn("失去焦点", str(caught.exception))
        task.next_frame.assert_not_called()

        task = make_task()
        task.next_frame.return_value = None
        with self.assertRaises(CoffeeExit) as caught:
            CoffeeSession(task).screen()
        self.assertIn("未捕获到游戏画面", str(caught.exception))

    def test_click_uses_relative_foreground_input_with_reference_timing(self):
        task = make_task()
        CoffeeSession(task).click(960, 540)
        task.click_relative.assert_called_once_with(
            0.5, 0.5, down_time=0.045, after_sleep=0.08)

    def test_click_checks_foreground_after_input_before_returning(self):
        task = make_task()
        task._is_foreground.side_effect = [True, False]
        with self.assertRaises(CoffeeExit):
            CoffeeSession(task).click(960, 540)
        task.click_relative.assert_called_once()

    def test_park_cursor_is_best_effort_except_on_task_stop(self):
        task = make_task()
        session = CoffeeSession(task)
        session.park_cursor()
        task.move_relative.assert_called_once_with(0.70, 0.78)

        task = make_task()
        task.move_relative.side_effect = OSError("cursor unavailable")
        CoffeeSession(task).park_cursor()  # cosmetic, must not abort

        task = make_task()
        task.exit_is_set.return_value = True
        with self.assertRaises(CoffeeExit):
            CoffeeSession(task).park_cursor()
        task.move_relative.assert_not_called()

    def test_keys_release_even_after_stop_is_requested(self):
        task = make_task()
        session = CoffeeSession(task)
        session.key_down("space")
        task.send_key_down.assert_called_once_with("space")
        session.key_up("space")
        task.send_key_up.assert_called_once_with("space")
        session.press("esc")
        task.send_key.assert_called_once_with(
            "esc", down_time=ForegroundSession.KEY_DOWN_TIME, after_sleep=0.08)

        task.exit_is_set.return_value = True
        with self.assertRaises(CoffeeExit):
            session.key_down("space")
        session.key_up("space")  # finally-block cleanup must still run
        self.assertEqual(task.send_key_up.call_count, 2)

    def test_log_and_save_are_safe(self):
        task = make_task()
        session = CoffeeSession(task)
        session.log("selected", "UID: 123456789")
        task.log_info.assert_called_once_with("selected UID:****")

        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        session.save(frame, "peak state/1")
        task.screenshot.assert_called_once_with(name="coffee_peak_state_1", frame=frame)
        task.screenshot.side_effect = OSError("disk full")
        session.save(frame, "state")  # must not raise

        session.on_exit("体力不足，已停止")
        task.info_set.assert_called_once_with("Coffee Reason", "体力不足，已停止")

    def test_clock_helpers(self):
        before = time.monotonic()
        self.assertGreaterEqual(CoffeeSession.now(), before)
        with patch("src.coffee.adapter.time.sleep") as sleep:
            CoffeeSession.sleep(0.25)
            CoffeeSession.sleep(-1)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [0.25, 0.0])


class TestAutoCoffeeTask(unittest.TestCase):
    def make_task(self):
        task = AutoCoffeeTask(Mock(), None)
        task.config = dict(task.default_config)
        task.info_set = Mock()
        task.log_info = Mock()
        task.log_warning = Mock()
        return task

    def test_default_config_options_and_validation(self):
        task = self.make_task()
        self.assertEqual(task.default_config["Mode"], "Daily")
        self.assertEqual(task.config_type["Mode"]["options"], ["Daily", "Fast", "Peak"])
        self.assertIsNone(task.validate_config("Mode", "Peak"))
        self.assertIsNotNone(task.validate_config("Mode", "daily"))
        self.assertIsNotNone(task.validate_config("Mode", "Turbo"))
        self.assertIsNone(task.validate_config("unknown", "ignored"))

    def test_each_mode_is_passed_to_engine(self):
        for mode in ("Daily", "Fast", "Peak"):
            with self.subTest(mode=mode):
                task = self.make_task()
                task.config["Mode"] = mode
                session = object()
                with patch("src.tasks.AutoCoffeeTask.CoffeeSession", return_value=session) as session_cls, \
                        patch("src.tasks.AutoCoffeeTask.ensure_ready") as nav_cls, \
                        patch("src.tasks.AutoCoffeeTask.CoffeeEngine") as engine_cls:
                    self.assertTrue(task.run())
                session_cls.assert_called_once_with(task)
                nav_cls.assert_called_once_with("coffee", session)
                engine_cls.assert_called_once_with(session)
                engine_cls.return_value.run.assert_called_once_with(mode)
                task.info_set.assert_called_once()
                task.log_info.assert_called_once_with("Coffee Workshop run finished.", notify=True)
                task.log_warning.assert_not_called()

    def test_invalid_mode_stops_before_constructing_session(self):
        task = self.make_task()
        task.config["Mode"] = "Turbo"
        with patch("src.tasks.AutoCoffeeTask.CoffeeSession") as session_cls:
            self.assertFalse(task.run())
        session_cls.assert_not_called()
        self.assertIn("Mode must be", task.info_set.call_args.args[1])
        task.log_warning.assert_called_once_with(
            "Mode must be Daily, Fast, or Peak.", notify=True)

    def test_expected_exit_is_reported_as_failure(self):
        task = self.make_task()
        with patch("src.tasks.AutoCoffeeTask.CoffeeSession"), \
                patch("src.tasks.AutoCoffeeTask.ensure_ready"), \
                patch("src.tasks.AutoCoffeeTask.CoffeeEngine") as engine_cls:
            engine_cls.return_value.run.side_effect = CoffeeExit("体力不足，已停止")
            self.assertFalse(task.run())
        self.assertEqual(task.info_set.call_args.args[1], "体力不足，已停止")
        task.log_warning.assert_called_once_with("体力不足，已停止", notify=True)
        task.log_info.assert_not_called()

    def test_exit_after_dispatch_includes_pending_record_id(self):
        for exc in (CoffeeExit("游戏失去焦点或任务已暂停，已停止"),
                    RuntimeError("secret detail")):
            with self.subTest(exc=type(exc).__name__):
                task = self.make_task()
                task.config["Reward Claim Limit"] = 1
                with patch("src.tasks.AutoCoffeeTask.CoffeeSession"), \
                        patch("src.tasks.AutoCoffeeTask.ensure_ready"), \
                        patch("src.tasks.AutoCoffeeTask.ClaimBudget") as budget_cls, \
                        patch("src.tasks.AutoCoffeeTask.CoffeeEngine") as engine_cls:
                    budget = budget_cls.return_value
                    budget.pending = "charge-0001"
                    budget.with_pending.side_effect = (
                        lambda message: f"{message}。请核对待核记录 charge-0001")
                    engine_cls.return_value.run.side_effect = exc
                    self.assertFalse(task.run())
                message = task.info_set.call_args.args[1]
                self.assertIn("请核对待核记录 charge-0001", message)
                task.log_warning.assert_called_once_with(message, notify=True)

    def test_unexpected_exception_is_logged_without_leaking_detail(self):
        task = self.make_task()
        with patch("src.tasks.AutoCoffeeTask.CoffeeSession"), \
                patch("src.tasks.AutoCoffeeTask.ensure_ready"), \
                patch("src.tasks.AutoCoffeeTask.CoffeeEngine") as engine_cls, \
                patch("src.tasks.AutoCoffeeTask.logger") as logger:
            engine_cls.return_value.run.side_effect = RuntimeError("secret detail")
            self.assertFalse(task.run())
        logger.exception.assert_called_once()
        message = task.info_set.call_args.args[1]
        self.assertIn("RuntimeError", message)
        self.assertNotIn("secret detail", message)
        task.log_warning.assert_called_once_with(message, notify=True)

    def test_task_cancellation_propagates_without_error_notification(self):
        for error_type in (TaskDisabledException, FinishedException):
            with self.subTest(error=error_type.__name__):
                task = self.make_task()
                with patch("src.tasks.AutoCoffeeTask.CoffeeSession"), \
                        patch("src.tasks.AutoCoffeeTask.ensure_ready"), \
                        patch("src.tasks.AutoCoffeeTask.CoffeeEngine") as engine_cls, \
                        patch("src.tasks.AutoCoffeeTask.logger") as logger:
                    engine_cls.return_value.run.side_effect = error_type()
                    with self.assertRaises(error_type):
                        task.run()
                logger.exception.assert_not_called()
                task.log_warning.assert_not_called()
                task.info_set.assert_not_called()

    def test_navigation_failure_stops_before_engine(self):
        from src.activity_nav import NavigationError

        task = self.make_task()
        with patch("src.tasks.AutoCoffeeTask.CoffeeSession"), \
                patch("src.tasks.AutoCoffeeTask.ensure_ready",
                      side_effect=NavigationError("活动导航按钮位置异常")) as nav_cls, \
                patch("src.tasks.AutoCoffeeTask.CoffeeEngine") as engine_cls:
            self.assertFalse(task.run())
        nav_cls.assert_called_once()
        engine_cls.assert_not_called()
        self.assertEqual(task.info_set.call_args.args[1], "活动导航按钮位置异常")
        task.log_warning.assert_called_once_with("活动导航按钮位置异常", notify=True)
        task.log_info.assert_not_called()


if __name__ == "__main__":
    unittest.main()
