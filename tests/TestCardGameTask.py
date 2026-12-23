"""Offline tests for the card-game ok-script adapter, task and registration.

No game window, real OCR model or input backend is used here.  The pure
runner/recognition/strategy tests live in the other TestCard*.py modules.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
from ok.task.exceptions import FinishedException, TaskDisabledException

from src.cardgame.adapter import CardSession, clean_ocr_text, reference_frame
from src.cardgame.runner import CardGameExit
from src.pending_charges import PendingChargeLedger
from src.tasks.AutoCardGameTask import AutoCardGameTask


def make_task():
    task = Mock()
    task.exit_is_set.return_value = False
    task._is_foreground.return_value = True
    task.next_frame.return_value = np.zeros((1080, 1920, 3), dtype=np.uint8)
    return task


def box(name, x, y, width, height):
    return SimpleNamespace(name=name, x=x, y=y, width=width, height=height)


class TestCardSession(unittest.TestCase):
    def test_disabled_task_is_stopped_before_capture_or_click(self):
        task = make_task()
        task.enabled = False
        session = CardSession(task)
        for action in (session.screen, lambda: session.click(100, 100, delay=0)):
            with self.assertRaises(CardGameExit) as caught:
                action()
            self.assertEqual(str(caught.exception), "任务已停止")
        task.next_frame.assert_not_called()
        task.click_relative.assert_not_called()
        task.sleep.assert_not_called()

    def test_reference_frame_accepts_16_by_9_and_crops_title_bar(self):
        original = np.zeros((720, 1280, 3), dtype=np.uint8)
        resized = reference_frame(original)
        self.assertEqual(resized.shape, (1080, 1920, 3))
        self.assertEqual(resized.dtype, np.uint8)

        titled = np.zeros((1134, 1924, 3), dtype=np.uint8)
        titled[52:1132, :] = 73
        cropped = reference_frame(titled)
        self.assertEqual(cropped.shape, (1080, 1920, 3))
        self.assertTrue(np.all(cropped[20:40, 20:40] == 73))

    def test_reference_frame_rejects_missing_or_wrong_aspect(self):
        for frame in (None, np.zeros((1440, 2304, 3), dtype=np.uint8),
                      np.zeros((1080,), dtype=np.uint8)):
            with self.subTest(shape=getattr(frame, "shape", None)):
                with self.assertRaises(CardGameExit) as caught:
                    reference_frame(frame)
                self.assertIn("停止", str(caught.exception))
        with self.assertRaises(CardGameExit) as caught:
            reference_frame(np.zeros((1440, 2304, 3), dtype=np.uint8))
        self.assertIn("16:9", str(caught.exception))

    def test_ocr_text_cleanup_matches_reference(self):
        self.assertEqual(clean_ocr_text("开 始 竞 秘 \n"), "开始竞秘")
        self.assertEqual(clean_ocr_text("A B 挑战"), "A B 挑战")
        self.assertEqual(clean_ocr_text("  "), "")

    def test_screen_resizes_task_frame_and_honours_stop_and_focus(self):
        task = make_task()
        task.next_frame.return_value = np.zeros((720, 1280, 3), dtype=np.uint8)
        session = CardSession(task)
        self.assertEqual(session.screen().shape, (1080, 1920, 3))

        task.exit_is_set.return_value = True
        with self.assertRaises(CardGameExit) as caught:
            session.screen()
        self.assertIn("任务已停止", str(caught.exception))

        task = make_task()
        task._is_foreground.return_value = False
        with self.assertRaises(CardGameExit) as caught:
            CardSession(task).screen()
        self.assertIn("前台", str(caught.exception))
        task.next_frame.assert_not_called()

        task = make_task()
        task.next_frame.return_value = None
        with self.assertRaises(CardGameExit) as caught:
            CardSession(task).screen()
        self.assertIn("未捕获到游戏画面", str(caught.exception))

    def test_click_uses_relative_foreground_input_then_settle_delay(self):
        task = make_task()
        session = CardSession(task)
        with patch("src.cardgame.adapter.time.sleep") as sleep:
            session.click(960, 540, delay=0.7)
        task.click_relative.assert_called_once_with(
            0.5, 0.5, down_time=0.06, after_sleep=0.08)
        # 等待必须经过任务时钟，暂停期间不能按真实时间结束等待。
        task.sleep.assert_called_once_with(0.7)
        sleep.assert_not_called()

    def test_click_checks_foreground_before_and_after_input(self):
        task = make_task()
        task._is_foreground.side_effect = [True, False]
        with patch("src.cardgame.adapter.time.sleep") as sleep:
            with self.assertRaises(CardGameExit):
                CardSession(task).click(960, 540, delay=0.7)
        task.click_relative.assert_called_once()
        sleep.assert_not_called()
        task.sleep.assert_not_called()

    def test_ocr_normalises_lines_and_filters_account_id_corner(self):
        task = make_task()
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        task.ocr.return_value = [
            box("开 始 竞 秘", 10.4, 20.6, 100, 40),
            box("UID:123456789", 1500, 30, 200, 30),
            box("123456789", 10, 1040, 100, 20),
            box("  ", 800, 500, 20, 20),
        ]
        lines = CardSession(task).ocr(frame)
        task.ocr.assert_called_once_with(frame=frame)
        self.assertEqual(lines, [
            {"t": "开始竞秘", "x": 10, "y": 21, "cx": 60, "cy": 41},
        ])

    def test_ocr_honours_stop_before_invoking_model(self):
        task = make_task()
        task.exit_is_set.return_value = True
        with self.assertRaises(CardGameExit):
            CardSession(task).ocr(np.zeros((1080, 1920, 3), dtype=np.uint8))
        task.ocr.assert_not_called()

    def test_log_redacts_uids_and_save_is_best_effort(self):
        task = make_task()
        session = CardSession(task)
        session.log("UID: 123456789", "UID 987")
        task.log_info.assert_called_once_with("UID:**** UID:****")

        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        session.save(frame, "bad tag/name")
        task.screenshot.assert_called_once_with(
            name="cardgame_bad_tag_name", frame=frame)
        task.screenshot.side_effect = OSError("disk full")
        session.save(frame, "state")  # must not raise

    def test_default_state_dir_is_ignored_configs_subfolder(self):
        session = CardSession(make_task())
        self.assertEqual(session.state_dir.as_posix(), "configs/cardgame")


class TestAutoCardGameTask(unittest.TestCase):
    def make_task(self):
        task = AutoCardGameTask(Mock(), None)
        task.config = dict(task.default_config)
        task.info_set = Mock()
        task.log_info = Mock()
        task.log_warning = Mock()
        return task

    def test_silver_defaults_enable_automatic_claiming_and_are_validated(self):
        task = self.make_task()
        self.assertIs(task.default_config["Claim Rewards"], True)
        self.assertEqual(task.default_config["Reward Claim Limit"], 99)
        self.assertIs(task.default_config["Use E_s Strategy"], False)
        self.assertIs(task.default_config["Allow Selling Knowers"], False)
        self.assertIs(task.default_config["Kurati Flush Strategy"], False)
        self.assertIs(task.default_config["Stop After One Character"], False)
        self.assertIsNone(task.validate_config("Reward Claim Limit", 99))
        self.assertIsNotNone(task.validate_config("Reward Claim Limit", 100))
        self.assertIsNotNone(task.validate_config("Reward Claim Limit", True))
        self.assertIsNone(task.validate_config("Claim Rewards", True))
        self.assertIsNone(task.validate_config("Claim Rewards", False))
        self.assertIsNotNone(task.validate_config("Claim Rewards", 1))
        self.assertIsNotNone(task.validate_config("Claim Rewards", "true"))
        self.assertIsNone(task.validate_config("unknown", "ignored"))
        for text in (task.name, task.description, task.default_config["Claim Rewards"],
                     *task.config_description.values()):
            self.assertNotIn(text, ("", " "))
        self.assertIn("enabled by default", task.description)
        self.assertIn("5 travel passes", task.description)
        self.assertIn("Enabled by default", task.config_description["Claim Rewards"])
        self.assertIn("5 travel passes", task.config_description["Claim Rewards"])
        self.assertIn("cannot be verified", task.config_description["Claim Rewards"])

    def test_runs_campaign_with_rewards_enabled_by_default(self):
        task = self.make_task()
        session = object()
        with patch("src.tasks.AutoCardGameTask.CardSession", return_value=session) as session_cls, \
                patch("src.tasks.AutoCardGameTask.ensure_ready") as nav_cls, \
                patch("src.tasks.AutoCardGameTask.CardGameRunner") as runner_cls:
            runner_cls.return_value.run.return_value = "all_cleared"
            self.assertTrue(task.run())
        session_cls.assert_called_once_with(task)
        nav_cls.assert_called_once_with("vine", session)
        runner_cls.assert_called_once_with(session, rewards=True, mode="campaign")
        runner_cls.return_value.run.assert_called_once_with()
        message = task.info_set.call_args.args[1]
        self.assertIn("finished", message)
        task.log_info.assert_called_once_with(message, notify=True)
        task.log_warning.assert_not_called()

    def test_explicit_reward_opt_out_keeps_both_flags_effective(self):
        task = self.make_task()
        task.config["Claim Rewards"] = False
        with patch("src.tasks.AutoCardGameTask.CardSession"), \
                patch("src.tasks.AutoCardGameTask.ensure_ready"), \
                patch("src.tasks.AutoCardGameTask.CardGameRunner") as runner_cls:
            runner_cls.return_value.run.return_value = "all_cleared"
            self.assertTrue(task.run())
        self.assertIs(runner_cls.call_args.kwargs["rewards"], False)

    def test_zero_reward_limit_keeps_claiming_enabled_but_skips_rewards(self):
        task = self.make_task()
        task.config["Reward Claim Limit"] = 0
        with patch("src.tasks.AutoCardGameTask.CardSession"), \
                patch("src.tasks.AutoCardGameTask.ensure_ready"), \
                patch("src.tasks.AutoCardGameTask.CardGameRunner") as runner_cls:
            runner_cls.return_value.run.return_value = "all_cleared"
            self.assertTrue(task.run())
        self.assertIs(runner_cls.call_args.kwargs["rewards"], False)

    def load_with_disk_config(self, raw=None):
        """Load through the real ok-script Config, in an isolated cwd."""
        with TemporaryDirectory() as tmp:
            old_cwd = os.getcwd()
            os.chdir(tmp)
            try:
                config_dir = Path("configs")
                config_dir.mkdir()
                if raw is not None:
                    (config_dir / "AutoCardGameTask.json").write_text(
                        json.dumps(raw), encoding="utf-8")
                task = AutoCardGameTask(Mock(), None)
                task.load_config()
                saved = json.loads(
                    (config_dir / "AutoCardGameTask.json").read_text(encoding="utf-8"))
                return task, saved
            finally:
                os.chdir(old_cwd)

    def test_new_install_uses_new_defaults_without_legacy_notice(self):
        task, saved = self.load_with_disk_config()
        self.assertIs(task.config["Claim Rewards"], True)
        self.assertEqual(task.config["Reward Claim Limit"], 99)
        self.assertIs(task.config["Use E_s Strategy"], False)
        self.assertEqual(task.config["_cardgame_config_version"], 1)
        self.assertIs(saved["Claim Rewards"], True)
        self.assertEqual(saved["Reward Claim Limit"], 99)
        self.assertFalse(getattr(task, "first_run_alert", ""))

    def test_legacy_settings_are_preserved_and_upgrade_is_explained(self):
        legacy = {
            "Claim Rewards": False,
            "Reward Claim Limit": 2,
            "Use E_s Strategy": True,
            "Allow Selling Knowers": True,
            "Kurati Flush Strategy": True,
            "Stop After One Character": True,
        }
        task, saved = self.load_with_disk_config(legacy)
        for key, value in legacy.items():
            self.assertEqual(saved[key], value, key)
            self.assertEqual(task.config[key], value, key)
        self.assertEqual(saved["_cardgame_config_version"], 1)
        notice = task.first_run_alert
        self.assertIn("existing reward settings were kept unchanged", notice)
        self.assertIn("5 travel passes", notice)
        self.assertIn("up to 99", notice)

        # Reloading the migrated file is not an upgrade and does not nag again.
        migrated, _ = self.load_with_disk_config(saved)
        self.assertFalse(getattr(migrated, "first_run_alert", ""))
        self.assertEqual(migrated.config["Reward Claim Limit"], 2)
        self.assertIs(migrated.config["Claim Rewards"], False)

    def test_legacy_missing_or_invalid_reward_keys_fall_back_to_old_safe_defaults(self):
        for raw in ({"Reward Claim Limit": 3},
                    {"Claim Rewards": True},
                    {"Claim Rewards": 1, "Reward Claim Limit": True},
                    {"Claim Rewards": "yes", "Reward Claim Limit": 100},
                    {"Claim Rewards": False, "Reward Claim Limit": -1}):
            with self.subTest(raw=raw):
                task, saved = self.load_with_disk_config(raw)
                self.assertIsNone(task.validate_config(
                    "Claim Rewards", task.config["Claim Rewards"]))
                self.assertIsNone(task.validate_config(
                    "Reward Claim Limit", task.config["Reward Claim Limit"]))
                self.assertEqual(saved["Reward Claim Limit"], raw.get("Reward Claim Limit")
                                 if type(raw.get("Reward Claim Limit")) is int
                                 and 0 <= raw["Reward Claim Limit"] <= 99 else 0)
                self.assertIs(saved["Claim Rewards"], raw["Claim Rewards"]
                              if type(raw.get("Claim Rewards")) is bool else False)
                self.assertTrue(task.first_run_alert)

    def test_advanced_card_options_are_opt_in_and_forwarded_only_when_enabled(self):
        task = self.make_task()
        options = {
            "Use E_s Strategy": "experimental_strategy",
            "Allow Selling Knowers": "allow_sell",
            "Kurati Flush Strategy": "prefer_flush",
            "Stop After One Character": "stop_after_one",
        }
        for key in options:
            self.assertIs(task.default_config[key], False)
            self.assertIsNotNone(task.validate_config(key, 1))
            self.assertIsNotNone(task.validate_config(key, "true"))
        task.config["Use E_s Strategy"] = True
        task.config["Allow Selling Knowers"] = True
        task.config["Kurati Flush Strategy"] = True
        task.config["Stop After One Character"] = True
        with patch("src.tasks.AutoCardGameTask.CardSession"), \
                patch("src.tasks.AutoCardGameTask.ensure_ready"), \
                patch("src.tasks.AutoCardGameTask.CardGameRunner") as runner_cls:
            runner_cls.return_value.run.return_value = "character_cleared"
            self.assertTrue(task.run())
        for argument in options.values():
            self.assertIs(runner_cls.call_args.kwargs[argument], True)
        self.assertIn("current character is cleared", task.info_set.call_args.args[1])

    def test_passes_enabled_rewards_and_handles_normal_status(self):
        task = self.make_task()
        task.config["Claim Rewards"] = True
        task.config["Reward Claim Limit"] = 1
        with patch("src.tasks.AutoCardGameTask.CardSession"), \
                patch("src.tasks.AutoCardGameTask.ensure_ready"), \
                patch("src.claim_budget.default_ledger", return_value=PendingChargeLedger()), \
                patch("src.tasks.AutoCardGameTask.CardGameRunner") as runner_cls:
            runner_cls.return_value.run.return_value = "single_done"
            self.assertTrue(task.run())
        self.assertIs(runner_cls.call_args.kwargs["rewards"], True)
        self.assertIn("single_done", task.info_set.call_args.args[1])

    def test_expected_stops_are_reported_as_failure(self):
        for exc in (CardGameExit("行程不足，补充提示已取消"),
                    SystemExit("模板缺失：AS")):
            with self.subTest(exc=type(exc).__name__):
                task = self.make_task()
                with patch("src.tasks.AutoCardGameTask.CardSession"), \
                        patch("src.tasks.AutoCardGameTask.ensure_ready"), \
                        patch("src.tasks.AutoCardGameTask.CardGameRunner") as runner_cls:
                    runner_cls.return_value.run.side_effect = exc
                    self.assertFalse(task.run())
                self.assertEqual(task.info_set.call_args.args[1], str(exc))
                task.log_warning.assert_called_once_with(str(exc), notify=True)
                task.log_info.assert_not_called()

    def test_exit_after_dispatch_includes_pending_record_id(self):
        for exc in (CardGameExit("领奖中断，请检查待核记录"), RuntimeError("secret detail")):
            with self.subTest(exc=type(exc).__name__):
                task = self.make_task()
                task.config["Claim Rewards"] = True
                task.config["Reward Claim Limit"] = 1
                with patch("src.tasks.AutoCardGameTask.CardSession"), \
                        patch("src.tasks.AutoCardGameTask.ensure_ready"), \
                        patch("src.tasks.AutoCardGameTask.ClaimBudget") as budget_cls, \
                        patch("src.tasks.AutoCardGameTask.CardGameRunner") as runner_cls:
                    budget = budget_cls.return_value
                    budget.pending = "charge-0001"
                    budget.with_pending.side_effect = (
                        lambda message: f"{message}。请核对待核记录 charge-0001")
                    runner_cls.return_value.run.side_effect = exc
                    self.assertFalse(task.run())
                message = task.info_set.call_args.args[1]
                self.assertIn("请核对待核记录 charge-0001", message)
                task.log_warning.assert_called_once_with(message, notify=True)

    def test_unexpected_exception_is_logged_and_returned_as_failure(self):
        task = self.make_task()
        with patch("src.tasks.AutoCardGameTask.CardSession"), \
                patch("src.tasks.AutoCardGameTask.ensure_ready"), \
                patch("src.tasks.AutoCardGameTask.CardGameRunner") as runner_cls, \
                patch("src.tasks.AutoCardGameTask.logger") as logger:
            runner_cls.return_value.run.side_effect = RuntimeError("secret detail")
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
                with patch("src.tasks.AutoCardGameTask.CardSession"), \
                        patch("src.tasks.AutoCardGameTask.ensure_ready"), \
                        patch("src.tasks.AutoCardGameTask.CardGameRunner") as runner_cls, \
                        patch("src.tasks.AutoCardGameTask.logger") as logger:
                    runner_cls.return_value.run.side_effect = error_type()
                    with self.assertRaises(error_type):
                        task.run()
                logger.exception.assert_not_called()
                task.log_warning.assert_not_called()
                task.info_set.assert_not_called()

    def test_navigation_failure_stops_before_runner(self):
        from src.activity_nav import NavigationError

        task = self.make_task()
        with patch("src.tasks.AutoCardGameTask.CardSession"), \
                patch("src.tasks.AutoCardGameTask.ensure_ready",
                      side_effect=NavigationError("活动导航模板不完整")) as nav_cls, \
                patch("src.tasks.AutoCardGameTask.CardGameRunner") as runner_cls:
            self.assertFalse(task.run())
        nav_cls.assert_called_once()
        runner_cls.assert_not_called()
        self.assertEqual(task.info_set.call_args.args[1], "活动导航模板不完整")
        task.log_warning.assert_called_once_with("活动导航模板不完整", notify=True)
        task.log_info.assert_not_called()

    def test_both_new_tasks_are_registered_as_one_time_tasks(self):
        from src.config import config

        entries = config["onetime_tasks"]
        self.assertIn(["src.tasks.AutoCardGameTask", "AutoCardGameTask"], entries)
        self.assertIn(["src.tasks.AutoCoffeeTask", "AutoCoffeeTask"], entries)
        self.assertIn(["src.tasks.AutoEstateTask", "AutoEstateTask"], entries)


if __name__ == "__main__":
    unittest.main()
