"""Tests for the per-step daily plan, its persistence migration and UI tasks."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest.mock import Mock, patch

from src.daily_plan import (
    DAILY_GROUPS, DAILY_STEPS, DEFAULT_PLAN_ORDER, GROUP_BY_ID, LEGACY_MASTER_KEY, ORDER_KEY,
    STEP_BY_ID, STEP_CONFIG_KEYS, VERSION_KEY, PLAN_VERSION, DailyStep, enabled_steps,
    execution_groups, migrate_plan, normalize_order, place_step, shift_step,
    step_text, validate_order,
)
from src.daily_rewards import DailyRewardsRunner, RewardsError, RewardsReport


ROOT = Path(__file__).resolve().parents[1]


class TestDailyPlanModel(unittest.TestCase):
    def test_step_and_group_metadata_cover_every_step_once(self):
        self.assertEqual(len(DAILY_STEPS), len({step.id for step in DAILY_STEPS}))
        self.assertEqual({step.id for step in DAILY_STEPS}, set(STEP_BY_ID))
        self.assertEqual({step.group for step in DAILY_STEPS}, set(GROUP_BY_ID))
        self.assertEqual(len(DAILY_GROUPS), len(GROUP_BY_ID))
        for step in DAILY_STEPS:
            self.assertEqual(
                step_text(step.id),
                (step.title_zh, step.help_zh, step.title_en, step.help_en),
            )
            self.assertTrue(all((step.title_zh, step.help_zh, step.title_en, step.help_en)))
            self.assertIn(step.group, GROUP_BY_ID)

    def test_training_defaults_have_one_runtime_source(self):
        from src import training_options
        from src.daily_tasks_page import _default_display_config
        from src.tasks.AutoDailyTask import AutoDailyTask

        task = AutoDailyTask(Mock(), None)
        task._enabled = True  # executor enables a task before run()
        display = _default_display_config()
        for key, value in training_options.TRAINING_DEFAULTS.items():
            self.assertEqual(task.default_config[key], value)
            self.assertEqual(display[key], value)
        self.assertEqual(
            tuple(task.config_type["Training Mode"]["options"]),
            training_options.TRAINING_MODES,
        )
        self.assertEqual(
            tuple(task.config_type["Training Claim Multiplier"]["options"]),
            training_options.TRAINING_CLAIM_MULTIPLIERS,
        )

    def test_order_must_list_every_known_step_exactly_once(self):
        self.assertIsNone(validate_order(list(DEFAULT_PLAN_ORDER)))
        self.assertIsNotNone(validate_order("roam,pass,plan"))
        self.assertIsNotNone(validate_order(["roam", "roam", "pass"]))
        self.assertIsNotNone(validate_order(["roam", "coffee"]))
        self.assertIsNotNone(validate_order(["roam", "pass", 3]))
        self.assertIsNotNone(validate_order(["roam"]))
        self.assertIn("missing", validate_order(["roam"]))
        self.assertIn("unknown", validate_order([*DEFAULT_PLAN_ORDER, "not_a_step"]))
        self.assertIn("duplicate", validate_order([*DEFAULT_PLAN_ORDER[:-1], "roam"]))

    def test_invalid_saved_order_normalizes_to_default_instead_of_dropping_steps(self):
        self.assertEqual(normalize_order(["bad"]), list(DEFAULT_PLAN_ORDER))
        self.assertEqual(normalize_order(None), list(DEFAULT_PLAN_ORDER))
        saved = ["training", "mail", "roam", "estate", "signin", "pass", "plan"]
        self.assertEqual(normalize_order(saved), [
            "training", "mail", "roam", "estate", "activity", "pass", "plan",
            "gifts", "coffee_idle", "coffee",
        ])

    def test_migration_runs_once_and_legacy_off_does_not_reactivate_claims(self):
        from src.tasks.AutoDailyTask import AutoDailyTask

        legacy = dict(AutoDailyTask(Mock(), None).default_config)
        for key in ("Claim Sign-in Rewards", "Claim Mail Rewards"):
            legacy[key] = True
        legacy[LEGACY_MASTER_KEY] = False
        self.assertTrue(migrate_plan(legacy))
        self.assertEqual(legacy[VERSION_KEY], PLAN_VERSION)
        self.assertTrue(legacy[LEGACY_MASTER_KEY])
        self.assertEqual(enabled_steps(legacy), [DAILY_STEPS[0]])
        for key in STEP_CONFIG_KEYS[1:]:
            self.assertFalse(legacy[key])
        # A later manual edit of the hidden legacy key cannot override switches.
        legacy[LEGACY_MASTER_KEY] = True
        self.assertFalse(migrate_plan(legacy))
        self.assertEqual(enabled_steps(legacy), [DAILY_STEPS[0]])
        legacy["Claim Mail Rewards"] = True
        self.assertEqual([step.id for step in enabled_steps(legacy)], ["estate", "mail"])

    def test_migration_preserves_individual_switches_when_legacy_master_was_on(self):
        defaults = {step.config_key: step.default_enabled for step in DAILY_STEPS}
        defaults.update({ORDER_KEY: list(DEFAULT_PLAN_ORDER), VERSION_KEY: 0,
                         LEGACY_MASTER_KEY: True})
        defaults["Claim Mail Rewards"] = True
        defaults["Claim Pass Rewards"] = False
        self.assertTrue(migrate_plan(defaults))
        self.assertEqual(
            [step.id for step in enabled_steps(defaults)],
            ["estate", "roam", "plan", "mail"],
        )
        self.assertFalse(migrate_plan(defaults))

    def test_upgrade_inserts_training_into_saved_six_step_order(self):
        old_order = ["mail", "roam", "estate", "signin", "pass", "plan"]
        config = {ORDER_KEY: list(old_order), VERSION_KEY: 1,
                  "Run Auto Training": True}
        self.assertTrue(migrate_plan(config))
        self.assertEqual(config[ORDER_KEY], [
            "training", "mail", "roam", "estate", "activity", "pass", "plan",
            "gifts", "coffee_idle", "coffee",
        ])
        self.assertEqual(config[VERSION_KEY], PLAN_VERSION)
        self.assertFalse(migrate_plan(config))

    def test_new_default_runs_opt_in_training_before_existing_steps(self):
        from src.tasks.AutoDailyTask import AutoDailyTask

        config = dict(AutoDailyTask(Mock(), None).default_config)
        self.assertFalse(config["Run Auto Training"])
        self.assertEqual(config[ORDER_KEY], list(DEFAULT_PLAN_ORDER))
        self.assertEqual([step.id for step in enabled_steps(config)],
                         ["estate", "roam", "pass", "plan"])

    def test_enabled_steps_follow_saved_order_and_each_own_switch(self):
        config = {step.config_key: step.default_enabled for step in DAILY_STEPS}
        order = ["mail", "plan", "training", "activity", "estate", "pass", "roam",
                 "gifts", "coffee_idle"]
        config.update({ORDER_KEY: order, VERSION_KEY: 1, LEGACY_MASTER_KEY: True})
        self.assertEqual([s.id for s in enabled_steps(config)], ["plan", "estate", "pass", "roam"])
        config["Claim Pass Rewards"] = False
        config["Claim Mail Rewards"] = True
        config["Claim Activity Rewards"] = True
        config["Run Auto Training"] = True
        self.assertEqual([s.id for s in enabled_steps(config)],
                         ["mail", "plan", "training", "activity", "estate", "roam"])
        # The legacy master is migration-only; it cannot override visible switches.
        config[LEGACY_MASTER_KEY] = False
        self.assertEqual(
            [s.id for s in enabled_steps(config)],
            ["mail", "plan", "training", "activity", "estate", "roam"],
        )

    def test_execution_groups_coalesce_adjacent_steps_without_reordering(self):
        by_id = {step.id: step for step in DAILY_STEPS}
        steps = [by_id[x] for x in ("roam", "pass", "mail", "plan", "activity", "estate")]
        self.assertEqual(execution_groups(steps), [
            ("rewards", ("roam", "pass")), ("extras", ("mail",)),
            ("rewards", ("plan",)), ("extras", ("activity",)), ("estate", ("estate",)),
        ])
        self.assertEqual(execution_groups([]), [])

    def test_shift_and_drop_helpers_preserve_all_steps_and_handle_edges(self):
        original = list(DEFAULT_PLAN_ORDER)
        self.assertEqual(shift_step(original, "training", -1), original)
        self.assertEqual(shift_step(original, "gifts", 1), [*original[:-3], "coffee_idle", "gifts", "coffee"])
        self.assertEqual(shift_step(original, "unknown", 1), original)
        self.assertEqual(shift_step(original, "plan", 1)[3:6], ["pass", "activity", "plan"])
        self.assertEqual(shift_step(original, "plan", -1)[2:5], ["roam", "plan", "pass"])
        # Drop before/after accounts for removing the source first, both ways.
        self.assertEqual(place_step(original, "mail", "estate", True),
                         ["training", "mail", "estate", "roam", "pass", "plan", "activity",
                          "gifts", "coffee_idle", "coffee"])
        self.assertEqual(place_step(original, "estate", "mail", False),
                         ["training", "roam", "pass", "plan", "activity", "mail", "estate",
                          "gifts", "coffee_idle", "coffee"])
        self.assertEqual(place_step(original, "mail", "roam", False)[:4],
                         ["training", "estate", "roam", "mail"])
        self.assertEqual(place_step(original, "roam", "roam", True), original)
        self.assertEqual(place_step(original, "unknown", "mail", True), original)


class TestOrderedRunners(unittest.TestCase):
    def test_rewards_runner_executes_requested_order_and_can_report_only_this_pass(self):
        calls = []
        runner = DailyRewardsRunner(Mock(), reader=Mock(), sections=["plan", "roam"],
                                    report_unselected=False)
        for name in ("plan", "roam"):
            def perform(name=name):
                calls.append(name)
                runner.report.sections[name] = "completed"
            setattr(runner, f"_{name}", perform)
        runner._home = lambda: True
        report = runner.run()
        self.assertEqual(calls, ["plan", "roam"])
        self.assertEqual(report.outcome, "completed")
        self.assertEqual(report.sections, {"plan": "completed", "roam": "completed"})

    def test_runner_continues_with_later_sections_after_a_failure(self):
        calls = []
        homes = []
        runner = DailyRewardsRunner(Mock(), reader=Mock(), sections=["plan", "roam"],
                                    report_unselected=False)
        def fail_plan():
            calls.append("plan")
            runner.report.sections["plan"] = "nothing_ready"
            raise RewardsError("expected page absent")
        def claim_roam():
            calls.append("roam")
            runner.report.sections["roam"] = "claimed"
        runner._plan = fail_plan
        runner._roam = claim_roam
        runner._home = lambda: homes.append(True) or True
        report = runner.run()
        self.assertEqual(calls, ["plan", "roam"])
        self.assertGreaterEqual(len(homes), 1)
        self.assertEqual(report.outcome, "partial")
        self.assertEqual(report.sections, {"plan": "failed", "roam": "claimed"})
        self.assertIn("plan: expected page absent", report.reason)

    def test_failed_section_with_no_success_is_failed_and_all_sections_are_attempted(self):
        calls = []
        runner = DailyRewardsRunner(Mock(), reader=Mock(), sections=["plan", "roam"],
                                    report_unselected=False)
        def fail(name):
            def perform():
                calls.append(name)
                raise RewardsError(f"{name} page absent")
            return perform
        runner._plan = fail("plan")
        runner._roam = fail("roam")
        runner._home = lambda: True
        report = runner.run()
        self.assertEqual(calls, ["plan", "roam"])
        self.assertEqual(report.outcome, "failed")
        self.assertEqual(report.sections, {"plan": "failed", "roam": "failed"})
        self.assertIn("plan: plan page absent; roam: roam page absent", report.reason)

    def test_unconfirmed_claim_is_reported_and_later_sections_still_run(self):
        calls = []
        runner = DailyRewardsRunner(Mock(), reader=Mock(), sections=["plan", "roam"],
                                    report_unselected=False)
        def fail_plan():
            calls.append("plan")
            runner._active_claim = {"section": "plan", "label": "stage reward"}
            raise RewardsError("The stage reward claim was not confirmed; not clicking again.",
                               code="plan_receipt")
        def claim_roam():
            calls.append("roam")
            runner.report.sections["roam"] = "claimed"
        runner._plan = fail_plan
        runner._roam = claim_roam
        runner._home = lambda: True
        report = runner.run()
        self.assertEqual(calls, ["plan", "roam"])
        self.assertIsNone(runner._active_claim)
        self.assertFalse(report.claim_confirmed)
        self.assertEqual(report.outcome, "partial")
        self.assertEqual(report.sections, {"plan": "failed", "roam": "claimed"})
        self.assertIn("plan: The stage reward claim was not confirmed", report.reason)

    def test_stopped_task_marks_the_section_stopped_and_skips_the_rest(self):
        calls = []
        runner = DailyRewardsRunner(Mock(), reader=Mock(), sections=["plan", "roam"],
                                    report_unselected=False)
        def stop_plan():
            calls.append("plan")
            raise RewardsError("The task was stopped; no further input was sent.", code="stopped")
        runner._plan = stop_plan
        runner._roam = lambda: calls.append("roam")
        runner._home = lambda: True
        report = runner.run()
        self.assertEqual(calls, ["plan"])
        self.assertEqual(report.outcome, "stopped")
        self.assertEqual(report.sections, {"plan": "stopped"})

    def test_switches_off_are_reported_as_disabled_without_input(self):
        session = Mock()
        calls = []
        runner = DailyRewardsRunner(session, reader=Mock(), sections=["plan"])
        def claim_plan():
            calls.append("plan")
            runner.report.sections["plan"] = "nothing_ready"
        runner._plan = claim_plan
        runner._home = lambda: True
        report = runner.run()
        self.assertEqual(calls, ["plan"])
        self.assertEqual(report.outcome, "completed")
        self.assertEqual(report.sections, {"plan": "nothing_ready", "roam": "disabled", "pass": "disabled"})
        session.click.assert_not_called()


class TestAutoDailyPlanIntegration(unittest.TestCase):
    def make_task(self):
        from src.tasks.AutoDailyTask import AutoDailyTask

        task = AutoDailyTask(Mock(), None)
        task._enabled = True  # executor enables a task before run()
        task.config = dict(task.default_config)
        task.info_set = Mock()
        task.log_info = Mock()
        task.log_warning = Mock()
        task.sleep = Mock()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.temp = Path(tmp.name)
        task._reports_dir = lambda: self.temp / "reports" / "daily"
        return task

    def saved_report(self, task):
        files = list(task._reports_dir().glob("*.json"))
        self.assertEqual(len(files), 1)
        return json.loads(files[0].read_text(encoding="utf-8"))

    @staticmethod
    def fake_estate(task, sink):
        from src.estate import EstateRun

        run = EstateRun(0)
        run.outcome, run.home, run.confirmed, run.notes = "verified", True, True, []
        sink.append("estate")
        task._report(run)
        return True

    def test_task_uses_each_switch_and_requested_order_even_when_kinds_interleave(self):
        from src.tasks.AutoDailyTask import AutoDailyTask

        task = self.make_task()
        order = ["plan", "estate", "signin", "roam", "mail", "pass"]
        task.config.update({
            ORDER_KEY: order, VERSION_KEY: 1, "Read Only (No Claim)": False,
            "Claim Mail Rewards": True, "Claim Sign-in Rewards": True,
            "Run Auto Training": True,
        })
        from src.training import TrainingReport
        task._run_training = Mock(return_value=(TrainingReport(
            outcome="not_applicable", mode="until_empty",
            reason="No training session is available in this daily-only test."), None))
        calls = []

        with patch.object(AutoDailyTask.__mro__[1], "run",
                          side_effect=lambda: self.fake_estate(task, calls)), \
                patch("src.tasks.AutoDailyTask.DailyRewardsRunner") as rewards, \
                patch("src.tasks.AutoDailyTask.DailyExtrasRunner") as extras, \
                patch("src.tasks.AutoDailyTask.record_event"), \
                patch("src.tasks.AutoDailyTask.record_diagnostic"):
            # The task module imported both runner classes by name at import time.
            def make_rewards(*args, **kwargs):
                def execute():
                    calls.append(("rewards", list(kwargs["sections"])))
                    self.assertFalse(kwargs["report_unselected"])
                    return RewardsReport(outcome="completed", returned_home=True,
                                         claim_confirmed=True,
                                         sections={s: "claimed" for s in kwargs["sections"]})
                made = Mock()
                made.run.side_effect = execute
                return made
            def make_extras(*args, **kwargs):
                def execute():
                    calls.append(("extras", list(kwargs["sections"])))
                    self.assertFalse(kwargs["report_unselected"])
                    return RewardsReport(outcome="completed", returned_home=True,
                                         claim_confirmed=True,
                                         sections={s: "claimed" for s in kwargs["sections"]})
                made = Mock()
                made.run.side_effect = execute
                return made
            rewards.side_effect = make_rewards
            extras.side_effect = make_extras
            self.assertTrue(task.run())
        self.assertEqual(calls, [
            ("rewards", ["plan"]), "estate", ("extras", ["activity"]),
            ("rewards", ["roam"]), ("extras", ["mail"]), ("rewards", ["pass"]),
        ])
        report = self.saved_report(task)
        self.assertEqual(report["status"], "completed")
        self.assertEqual([item["module"] for item in report["modules"]],
                         ["daily_rewards", "city_estate", "daily_extras", "daily_rewards",
                          "daily_extras", "daily_rewards"])
        self.assertEqual(report["modules"][0]["outcome"], "plan=claimed")
        self.assertIn("Disabled daily steps: gifts, coffee_idle, coffee.", report["message"])
        task._run_training.assert_called_once_with()

    def test_disabled_step_is_skipped_without_calling_its_runner(self):
        from src.tasks.AutoDailyTask import AutoDailyTask

        task = self.make_task()
        task.config.update({VERSION_KEY: 1, "Read Only (No Claim)": False,
                            "Claim Pass Rewards": False, "Claim Roam Rewards": False})
        calls = []
        report = RewardsReport(outcome="completed", returned_home=True,
                               claim_confirmed=True, sections={"plan": "claimed"})
        with patch.object(AutoDailyTask.__mro__[1], "run",
                          side_effect=lambda: self.fake_estate(task, calls)), \
                patch("src.tasks.AutoDailyTask.DailyRewardsRunner") as rewards, \
                patch("src.tasks.AutoDailyTask.record_event"), \
                patch("src.tasks.AutoDailyTask.record_diagnostic"):
            rewards.return_value.run.side_effect = lambda: (calls.append(
                ("rewards", list(rewards.call_args.kwargs["sections"])))) or report
            self.assertTrue(task.run())
        self.assertEqual(calls, ["estate", ("rewards", ["plan"])])
        saved = self.saved_report(task)
        self.assertIn("Disabled daily steps: roam, pass, activity, mail, training, gifts, coffee_idle, coffee.",
                      saved["message"])

    def test_failed_group_does_not_stop_later_groups_and_message_lists_each_step(self):
        from src.tasks.AutoDailyTask import AutoDailyTask

        task = self.make_task()
        task.config.update({ORDER_KEY: ["mail", "pass", "signin", "estate", "roam", "plan", "training"],
                            VERSION_KEY: 1, "Read Only (No Claim)": False,
                            "Claim Mail Rewards": True, "Claim Sign-in Rewards": True})
        calls = []
        with patch.object(AutoDailyTask.__mro__[1], "run",
                          side_effect=lambda: self.fake_estate(task, calls)) as estate, \
                patch("src.tasks.AutoDailyTask.DailyExtrasRunner") as extras, \
                patch("src.tasks.AutoDailyTask.DailyRewardsRunner") as rewards, \
                patch("src.tasks.AutoDailyTask.record_event"), \
                patch("src.tasks.AutoDailyTask.record_diagnostic"):
            def make_extras(*args, **kwargs):
                sections = list(kwargs["sections"])
                def execute():
                    calls.append(("extras", sections))
                    return RewardsReport(outcome="failed", returned_home=True,
                                         claim_confirmed=False,
                                         sections={name: "failed" for name in sections})
                made = Mock()
                made.run.side_effect = execute
                return made
            extras.side_effect = make_extras
            def make_rewards(*args, **kwargs):
                sections = list(kwargs["sections"])
                def execute():
                    calls.append(("rewards", sections))
                    states = {
                        name: ("claimed" if name == "plan" else "failed")
                        for name in sections
                    }
                    claimed = any(value == "claimed" for value in states.values())
                    return RewardsReport(
                        outcome="completed" if claimed and all(
                            value == "claimed" for value in states.values()) else "failed",
                        returned_home=True, claim_confirmed=claimed, sections=states,
                    )
                made = Mock()
                made.run.side_effect = execute
                return made
            rewards.side_effect = make_rewards
            self.assertFalse(task.run())
        self.assertEqual(calls, [
            ("extras", ["mail"]), ("rewards", ["pass"]), ("extras", ["activity"]),
            "estate", ("rewards", ["roam", "plan"]),
        ])
        extras.assert_called()
        rewards.assert_called()
        estate.assert_called_once()
        saved = self.saved_report(task)
        self.assertEqual(saved["status"], "failed")
        self.assertFalse(saved["success"])
        self.assertEqual(len(saved["modules"]), 5)
        self.assertEqual([item["module"] for item in saved["modules"]],
                         ["daily_extras", "daily_rewards", "daily_extras",
                          "city_estate", "daily_rewards"])
        self.assertIn(
            "Step results: Mail claim-all=failed; Detective Pass rewards=failed; "
            "Activity page claims=failed; City Estate income=completed; Roam rewards=failed; "
            "Stage Plan rewards=completed.",
            saved["message"],
        )
        self.assertNotIn("Skipped remaining daily steps", saved["message"])
        # Each step's final state is published to the daily plan page as well.
        published = {
            args[0][0]: args[0][1]
            for args in task.info_set.call_args_list
            if isinstance(args[0][0], str) and args[0][0].startswith("Daily Plan State: ")
        }
        self.assertEqual(published["Daily Plan State: mail"], "failed")
        self.assertEqual(published["Daily Plan State: activity"], "failed")
        self.assertEqual(published["Daily Plan State: estate"], "completed")
        self.assertEqual(published["Daily Plan State: plan"], "completed")
        self.assertEqual(published["Daily Plan State: training"], "off")

    def test_read_only_runs_only_enabled_estate_and_names_skipped_steps(self):
        from src.tasks.AutoDailyTask import AutoDailyTask

        task = self.make_task()
        task.config.update({ORDER_KEY: ["mail", "pass", "estate", "signin", "roam", "plan", "training"],
                            VERSION_KEY: 1, "Claim Mail Rewards": True,
                            "Claim Sign-in Rewards": True, "Claim Roam Rewards": False,
                            "Claim Pass Rewards": False, "Claim Stage Plan Rewards": False})
        calls = []
        with patch.object(AutoDailyTask.__mro__[1], "run",
                          side_effect=lambda: self.fake_estate(task, calls)), \
                patch("src.tasks.AutoDailyTask.DailyRewardsRunner") as rewards, \
                patch("src.tasks.AutoDailyTask.DailyExtrasRunner") as extras, \
                patch("src.tasks.AutoDailyTask.record_event"), \
                patch("src.tasks.AutoDailyTask.record_diagnostic"):
            self.assertTrue(task.run())
        self.assertEqual(calls, ["estate"])
        rewards.assert_not_called()
        extras.assert_not_called()
        saved = self.saved_report(task)
        self.assertEqual(len(saved["modules"]), 1)
        self.assertIn("Read Only (No Claim) is on. Skipped steps: mail, activity.",
                      saved["message"])

    def test_all_steps_off_is_a_failed_noop_with_a_clear_reason(self):
        from src.tasks.AutoDailyTask import AutoDailyTask

        task = self.make_task()
        task.config.update({VERSION_KEY: 1, "Read Only (No Claim)": False,
                            "Run City Estate Income": False,
                            **{key: False for key in STEP_CONFIG_KEYS if key != "Run City Estate Income"}})
        with patch.object(AutoDailyTask.__mro__[1], "run") as estate, \
                patch("src.tasks.AutoDailyTask.DailyRewardsRunner") as rewards, \
                patch("src.tasks.AutoDailyTask.DailyExtrasRunner") as extras, \
                patch("src.tasks.AutoDailyTask.record_event"), \
                patch("src.tasks.AutoDailyTask.record_diagnostic"):
            self.assertFalse(task.run())
        estate.assert_not_called()
        rewards.assert_not_called()
        extras.assert_not_called()
        saved = self.saved_report(task)
        self.assertEqual(saved["status"], "failed")
        self.assertEqual(saved["modules"], [])
        self.assertIn("All daily steps are disabled in the daily plan.", saved["message"])


class TestDailyPlanPanel(unittest.TestCase):
    def _run_script(self, script):
        env = os.environ.copy()
        env["QT_QPA_PLATFORM"] = "offscreen"
        env["PYTHONIOENCODING"] = "utf-8"
        result = subprocess.run([sys.executable, "-c", textwrap.dedent(script)],
                                cwd=ROOT, env=env, capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=90)
        self.assertEqual(result.returncode, 0, msg=result.stdout + "\n" + result.stderr)
        return result.stdout

    def test_plan_control_supports_switches_arrows_drag_and_keyboard(self):
        script = r'''
            from PySide6.QtWidgets import QApplication
            from ok.ui.qt.common.config import Language, cfg

            app = QApplication.instance() or QApplication([])
            cfg.language = Language.CHINESE_SIMPLIFIED
            from src.daily_plan import DAILY_STEPS, DEFAULT_PLAN_ORDER, ORDER_KEY, VERSION_KEY
            from src.daily_plan_panel import DailyPlanPanel
            config = {step.config_key: step.default_enabled for step in DAILY_STEPS}
            config.update({ORDER_KEY: [step.id for step in DAILY_STEPS], VERSION_KEY: 1})
            panel = DailyPlanPanel(config)
            panel.resize(860, 680)
            panel.show()
            app.processEvents()
            assert [r.step.id for r in panel.rows.values()] == ['estate','roam','pass','plan','activity','mail','training','gifts','coffee_idle','coffee']
            assert panel.rows['mail'].switch.isChecked() is False
            assert panel.count_label.text() == '已启用 4 / 10'

            panel.rows['mail'].switch.click()
            app.processEvents()
            assert config['Claim Mail Rewards'] is True
            assert panel.count_label.text() == '已启用 5 / 10'
            assert panel.rows['mail'].switch.accessibleName().endswith('切换此步骤。')
            assert all(row.switch.toolTip() == '' for row in panel.rows.values())

            # The six-dot grip moves rows inline, with no native drag pixmap.
            from PySide6.QtCore import QPoint, Qt
            original = ['estate','roam','pass','plan','activity','mail','training','gifts','coffee_idle','coffee']
            handle = panel.rows['activity'].handle
            press = handle.mapToGlobal(QPoint(handle.width() // 2, handle.height() // 2))
            assert panel.start_drag('activity', press)
            assert panel._drag_proxy is not None
            assert panel.rows['activity'].graphicsEffect() is not None
            target_y = (panel.rows['plan'].y() + 12
                        - panel.rows['activity'].height() // 2 + panel._drag_offset)
            panel.move_drag('activity', panel.mapToGlobal(QPoint(20, target_y)))
            assert [panel._ordered_rows()[i].step.id for i in range(6)] == [
                'estate','roam','pass','activity','plan','mail']
            panel.finish_drag(commit=True)
            assert config[ORDER_KEY] == ['estate','roam','pass','activity','plan','mail','training','gifts','coffee_idle','coffee']
            assert panel._drag_proxy is None and panel.rows['activity'].graphicsEffect() is None

            # Cancelling a drag restores the previous order without saving.
            config[ORDER_KEY] = list(original)
            panel.reload()
            mail_handle = panel.rows['mail'].handle
            mail_press = mail_handle.mapToGlobal(QPoint(12, 15))
            assert panel.start_drag('mail', mail_press)
            panel.move_drag('mail', panel.mapToGlobal(QPoint(20, 2)))
            assert panel._ordered_rows()[0].step.id == 'mail'
            panel.finish_drag(commit=False)
            assert panel.order() == original
            assert [panel._rows_layout.itemAt(i).widget().step.id for i in range(10)] == original

            # Keyboard reordering works on the focused grip, in both directions.
            from PySide6.QtCore import QEvent
            from PySide6.QtGui import QKeyEvent
            panel.rows['estate'].handle.setFocus()
            app.processEvents()
            for key in (Qt.Key.Key_Down, Qt.Key.Key_Up):
                key_event = QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier)
                QApplication.sendEvent(panel.rows['estate'].handle, key_event)
                app.processEvents()
                if key == Qt.Key.Key_Down:
                    assert panel.order()[:2] == ['roam','estate']
                else:
                    assert panel.order()[:2] == ['estate','roam']
            assert panel.rows['estate'].handle.toolTip() == ''
            assert panel.rows['estate'].handle.accessibleName().startswith('拖动排序：')

            # Every row paints and stays within the control without overflowing.
            assert panel.width() >= 560
            for row in panel.rows.values():
                assert row.switch.isVisible() and row.handle.isVisible()
                assert row.switch.width() <= 50 and row.handle.width() == 24
                assert row.switch.geometry().right() <= row.width()
                assert row.handle.geometry().left() >= 0
                assert row.height() >= 50
                assert not hasattr(row, 'up_button') and not hasattr(row, 'badge')
                assert not row.grab().isNull()
            assert not hasattr(panel.rows['estate'], 'state_label')
            assert not hasattr(panel.rows['estate'], 'update_run_state')
            print('DAILY_PLAN_UI_OK')
            '''
        out = self._run_script(script)
        self.assertIn("DAILY_PLAN_UI_OK", out)

    def test_task_settings_keep_task_controls_without_plan_or_legacy_master(self):
        script = r'''
            from types import SimpleNamespace
            from unittest.mock import Mock
            from PySide6.QtWidgets import QApplication
            from ok import og
            from ok.ui.qt.common.config import Language, cfg

            app = QApplication.instance() or QApplication([])
            cfg.language = Language.CHINESE_SIMPLIFIED
            import src.ui_polish as polish
            polish.install_ui_polish()
            og.executor = SimpleNamespace(
                waiting_for_task=lambda task: None,
                global_config=SimpleNamespace(get_all_visible_configs=lambda: []),
            )
            from ok.ui.qt.tasks import tasks_page
            from src.daily_plan import LEGACY_MASTER_KEY, ORDER_KEY, VERSION_KEY
            from src.tasks.AutoDailyTask import AutoDailyTask

            class Config(dict):
                def __init__(self, defaults):
                    super().__init__(defaults)
                    self.defaults = dict(defaults)
                def has_user_config(self):
                    return True
                def get_default(self, key):
                    return self.defaults[key]
                def reset_to_default(self):
                    self.clear()
                    self.update(self.defaults)

            task = AutoDailyTask(Mock(), None)
            task._enabled = True  # executor enables a task before run()
            task.config = Config(task.default_config)
            original_values = {
                'Claim Daily Rewards': True,
                'Claim Roam Rewards': True,
                'Claim Pass Rewards': True,
                'Claim Stage Plan Rewards': True,
                'Claim Activity Rewards': False,
                'Claim Mail Rewards': False,
            }
            assert {key: task.default_config[key] for key in original_values} == original_values
            plan_keys = {
                LEGACY_MASTER_KEY, 'Run City Estate Income', ORDER_KEY, VERSION_KEY,
            }
            assert plan_keys.issubset(task.config_type)
            # Scheduled tasks can embed training too; those controls belong to
            # the standalone training task and stay out of the manual settings.
            training_keys = set(task.config_type) - plan_keys
            assert 'Run Auto Training' in training_keys
            assert 'Training Dungeon Category' in training_keys
            assert all(task.config_type[key].get('hidden') for key in training_keys)
            assert all(entry.get('hidden') for entry in task.config_type.values())
            assert 'independent switch for every step' in task.description
            legacy_help = task.config_description['Claim Daily Rewards']
            assert 'migration' in legacy_help and 'then ignored' in legacy_help
            for key in original_values:
                if key != 'Claim Daily Rewards':
                    help_text = task.config_description[key]
                    assert 'Claim Daily Rewards to be on' not in help_text
                    if key in {
                        'Claim Roam Rewards', 'Claim Pass Rewards',
                        'Claim Stage Plan Rewards',
                    }:
                        assert 'Read Only (No Claim)' in help_text

            detail = tasks_page.TaskDetail()
            detail.resize(900, 1020)
            detail.show_task(task, False)
            detail.show()
            app.processEvents()
            assert not hasattr(detail, 'daily_plan_panel')
            assert not detail.form.is_empty
            assert detail.tabs.current_key() == 'settings'
            keys = set(detail.form.config_widget_by_key)
            visible_controls = set(original_values) - {LEGACY_MASTER_KEY}
            assert visible_controls.issubset(keys)
            assert {
                'Read Only (No Claim)', 'Accept One Extra Column', 'OCR Threshold',
                'Navigation Timeout (s)', 'Step Timeout (s)',
            }.issubset(keys)
            assert not keys.intersection({
                LEGACY_MASTER_KEY, 'Run City Estate Income', ORDER_KEY, VERSION_KEY,
            })
            for key in visible_controls:
                assert detail.form.config_widget_by_key[key].isVisible()
            assert detail.reset_button.isHidden()
            assert not detail.grab().isNull()
            print('CLEAN_TASK_SETTINGS_OK')
            '''
        out = self._run_script(script)
        self.assertIn("CLEAN_TASK_SETTINGS_OK", out)

    def test_panel_follows_english_locale_and_update_value_refreshes_external_edits(self):
        script = r'''
            from PySide6.QtWidgets import QApplication
            from ok.ui.qt.common.config import Language, cfg
            app = QApplication.instance() or QApplication([])
            cfg.language = Language.ENGLISH
            from src.daily_plan_panel import DailyPlanPanel
            from src.daily_plan import ORDER_KEY, VERSION_KEY
            config = {VERSION_KEY: 1, ORDER_KEY: ['estate','roam','pass','plan','signin','mail'],
                      'Run City Estate Income': True, 'Claim Roam Rewards': False,
                      'Claim Pass Rewards': True, 'Claim Stage Plan Rewards': True,
                      'Claim Sign-in Rewards': False, 'Claim Mail Rewards': False}
            panel = DailyPlanPanel(config)
            assert panel.heading.isHidden()
            assert panel.count_label.text() == '3 of 10 on'
            assert panel.rows['estate'].title_label.text() == 'City Estate income'
            assert panel.rows['roam'].switch.accessibleName().startswith('Roam rewards: off')
            config['Claim Roam Rewards'] = True
            config[ORDER_KEY] = ['training','estate','plan','pass','roam','signin','mail']
            changed = []
            panel.value_changed.connect(changed.append)
            panel.update_value()
            assert panel.count_label.text() == '4 of 10 on'
            assert panel.rows['roam'].switch.isChecked()
            assert panel.order()[2:5] == ['plan','pass','roam']
            assert [panel._rows_layout.itemAt(i).widget().step.id for i in range(10)] == panel.order()
            assert changed == []
            assert not panel.grab().isNull()
            print('DAILY_PLAN_EN_OK')
            '''
        self.assertIn("DAILY_PLAN_EN_OK", self._run_script(script))


class TestDailyTasksPage(unittest.TestCase):
    def _run_script(self, script):
        env = os.environ.copy()
        env["QT_QPA_PLATFORM"] = "offscreen"
        env["PYTHONIOENCODING"] = "utf-8"
        result = subprocess.run([sys.executable, "-c", textwrap.dedent(script)],
                                cwd=ROOT, env=env, capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=90)
        self.assertEqual(result.returncode, 0, msg=result.stdout + "\n" + result.stderr)
        return result.stdout

    def test_dedicated_page_renders_switches_order_and_run_gating(self):
        script = r'''
            from types import SimpleNamespace
            from unittest.mock import Mock, patch
            from PySide6.QtWidgets import QApplication
            from ok import og
            from ok.ui.qt.common.config import Language, cfg

            app = QApplication.instance() or QApplication([])
            cfg.language = Language.CHINESE_SIMPLIFIED
            from ok.ui.qt.kit.theme import theme, Theme
            theme.set_theme(Theme.LIGHT)
            theme.install(app)

            from src.daily_plan import DAILY_STEPS, DEFAULT_PLAN_ORDER, ORDER_KEY, VERSION_KEY
            from src.game_close import CLOSE_AFTER_DAILY_KEY
            import src.daily_tasks_page as page_module
            from src.daily_tasks_page import DailyTasksPage

            class Config(dict):
                def __init__(self, defaults):
                    super().__init__(defaults)
                    self.defaults = dict(defaults)
                def get_default(self, key):
                    return self.defaults[key]
                def reset_to_default(self):
                    self.clear()
                    self.update(self.defaults)

            defaults = {step.config_key: step.default_enabled for step in DAILY_STEPS}
            defaults.update({
                'Claim Daily Rewards': True, ORDER_KEY: list(DEFAULT_PLAN_ORDER),
                VERSION_KEY: 1, 'Read Only (No Claim)': True,
                CLOSE_AFTER_DAILY_KEY: False,
            })
            task = SimpleNamespace(
                config=Config(defaults), default_config=Config(defaults), info={},
                enabled=False, running=False, paused=False,
                first_run_alert=None,
            )
            executor = SimpleNamespace(get_task_by_class=lambda cls: task,
                                       exclusive_owner=None)
            og.executor = executor
            page = DailyTasksPage()
            page.executor = executor
            page.resize(1100, 1000)
            page.show()
            app.processEvents()
            try:
                assert page.name == 'Daily Tasks'
                assert page.detail_title.text() == '日常任务'
                assert not page.detail_description.isHidden()
                assert page.detail_title.toolTip() == ''
                assert list(page._plan.rows) == [s.id for s in DAILY_STEPS]
                assert page._plan.heading.isHidden() and page._plan.help_label.isHidden()
                for removed in (
                    'tabs', 'pages', 'detail_fields', 'info_table', 'info_tab',
                    'settings_scroll', 'header_run_button', 'status_label',
                    'state_pill', 'state_detail',
                ):
                    assert not hasattr(page, removed), removed
                from PySide6.QtCore import Qt
                assert page.select_all_checkbox.checkState() == Qt.CheckState.PartiallyChecked
                assert page.select_all_checkbox.isEnabled()
                assert page.run_button.isEnabled() and not page.stop_button.isEnabled()
                assert not page.reset_button.isEnabled()
                assert page.close_game_checkbox.isEnabled()
                assert not page.close_game_checkbox.isChecked()
                assert '默认关闭' in page.close_game_checkbox.toolTip()
                assert not hasattr(page._plan.rows['estate'], 'state_label')
                assert '只读预览只核对城市地产' in page.run_button.toolTip()
                assert not page.grab().isNull()

                # Select-all cycles all ten switches and reports tri-state clearly.
                page.select_all_checkbox.click()
                app.processEvents()
                assert all(task.config[s.config_key] for s in DAILY_STEPS)
                assert page.select_all_checkbox.checkState() == Qt.CheckState.Checked
                assert page._plan.count_label.text() == '已启用 10 / 10'
                assert task.config[CLOSE_AFTER_DAILY_KEY] is False
                assert not page.close_game_checkbox.isChecked()
                page.select_all_checkbox.click()
                app.processEvents()
                assert not any(task.config[s.config_key] for s in DAILY_STEPS)
                assert page.select_all_checkbox.checkState() == Qt.CheckState.Unchecked
                assert page._plan.count_label.text() == '全部已停用'
                assert not page.run_button.isEnabled()
                assert '没有启用的步骤' in page.run_button.toolTip()
                calls = []
                with patch.object(page_module, '_confirm_dialog',
                                  side_effect=lambda *args: calls.append(args) or True):
                    page.reset_button.click()
                app.processEvents()
                assert len(calls) == 1 and calls[0][0] is page and calls[0][1] == '恢复默认日常计划'
                assert page._plan.count_label.text() == '已启用 4 / 10'
                assert page.select_all_checkbox.checkState() == Qt.CheckState.PartiallyChecked

                # Individual switches persist immediately; grip reordering updates
                # the saved order, while the right side shows only title and help.
                page._plan.rows['mail'].switch.click()
                app.processEvents()
                assert task.config['Claim Mail Rewards'] is True
                assert page._plan.count_label.text() == '已启用 5 / 10'
                assert page.reset_button.isEnabled()
                assert page._plan.shift_step('mail', -1) is True
                app.processEvents()
                assert task.config[ORDER_KEY][-4:] == ['activity', 'gifts', 'coffee_idle', 'coffee']
                page._plan.select_step('mail')
                app.processEvents()
                assert page.detail_title.text() == page._plan.rows['mail'].title
                assert page.detail_description.text() == page._plan.rows['mail'].help_text
                assert not page.detail_description.isHidden()
                assert page.detail_title.toolTip() == ''
                from ok.ui.qt.kit import Label
                visible_detail = ' '.join(
                    label.text() for label in page.detail_card.findChildren(Label)
                    if label.isVisible()
                )
                for hidden_term in (
                    '当前状态', '执行顺序', '运行选项', '安全规则', '运行信息',
                    '它在计划中的位置', '当前开关', '只读模式', '运行状态',
                    '只读（不领取）', '尚未运行', '将执行', '恢复默认日常计划',
                ):
                    assert hidden_term not in visible_detail, hidden_term
                assert page.select_all_checkbox.isVisible()
                assert page.reset_button.isVisible()
                assert page.run_button.isVisible() and page.stop_button.isVisible()
                page._plan.select_step(None)
                app.processEvents()
                assert page.detail_title.text() == '日常任务'

                # Read Only does not run enabled claims, and no-estate means no run.
                page._plan.rows['estate'].switch.click()
                app.processEvents()
                assert not page.run_button.isEnabled()
                assert '只读模式只会核对城市地产' in page.run_button.toolTip()
                page._plan.rows['estate'].switch.click()
                assert page.run_button.isEnabled()

                # Confirmed reset restores order/switches but preserves run options.
                with patch.object(page_module, '_confirm_dialog',
                                  side_effect=lambda *args: calls.append(args) or False):
                    page.reset_button.click()
                assert task.config['Claim Mail Rewards'] is True
                assert len(calls) == 2 and calls[1][0] is page and calls[1][1] == '恢复默认日常计划'
                assert page.read_only_checkbox.isChecked()
                page.read_only_checkbox.click()
                app.processEvents()
                assert task.config['Read Only (No Claim)'] is False
                page.close_game_checkbox.click()
                app.processEvents()
                assert task.config[CLOSE_AFTER_DAILY_KEY] is True
                assert page.close_game_checkbox.isChecked()
                with patch.object(page_module, '_confirm_dialog',
                                  side_effect=lambda *args: calls.append(args) or True):
                    page.reset_button.click()
                app.processEvents()
                assert len(calls) == 3
                assert task.config['Claim Mail Rewards'] is False
                assert task.config[ORDER_KEY] == ['training','estate','roam','pass','plan','activity','mail','gifts','coffee_idle','coffee']
                assert task.config['Read Only (No Claim)'] is False
                assert task.config[CLOSE_AFTER_DAILY_KEY] is True
                assert page.close_game_checkbox.isChecked()
                assert not page.reset_button.isEnabled()
                assert page._plan.count_label.text() == '已启用 4 / 10'
                page.close_game_checkbox.click()
                app.processEvents()
                assert task.config[CLOSE_AFTER_DAILY_KEY] is False
                assert not page.reset_button.isEnabled()
                page.close_game_checkbox.click()
                app.processEvents()
                assert task.config[CLOSE_AFTER_DAILY_KEY] is True

                # The training row edits the same embedded task settings that
                # the standalone task uses; an enabled but incomplete setup
                # is explained and cannot be started from this page.
                from src import training_options, training_queue
                from src.hover_help import HelpCue
                def pick(combo, value):
                    index = combo.findData(value)
                    if index < 0:
                        index = combo.findText(value)
                    assert index >= 0, value
                    combo.setCurrentIndex(index)
                    app.processEvents()

                panel = page.training_panel
                page._plan.select_step('mail')
                app.processEvents()
                assert not panel.isVisible()
                assert panel.category_combo.currentText() == training_options.NOT_SELECTED
                assert panel.dungeon_combo.currentText() == training_options.CHOOSE
                assert not panel.dungeon_combo.isEnabled()
                assert panel.mode_combo.currentData() == 'Until Stamina Runs Out'
                assert panel.multiplier_combo.currentData() == 'Auto'
                assert not panel.runs_input.isVisible()
                assert not panel._row_titles[panel.runs_input].isVisible()
                # Enabling training reveals its own settings automatically;
                # the switch alone does not guess a dungeon for the user.
                page._plan.rows['training'].switch.click()
                app.processEvents()
                assert task.config['Run Auto Training'] is True
                assert page._plan.selected_step_id == 'training'
                assert panel.isVisible() and page.read_only_checkbox.isVisible()
                assert page.detail_title.text() == page._plan.rows['training'].title
                assert page.detail_description.text() == page._plan.rows['training'].help_text
                assert not page.detail_description.isHidden()
                assert page.detail_title.toolTip() == ''
                assert not page.run_button.isEnabled()
                assert '已启用自动历练，但还没选好副本' in page.run_button.toolTip()

                category = training_options.SUPPORTED_CATEGORIES[0]
                dungeon = training_options.dungeons_in(category)[0]
                pick(panel.category_combo, category)
                assert task.config[training_options.TRAINING_DUNGEON_CATEGORY] == category
                assert panel.dungeon_combo.isEnabled()
                assert panel.dungeon_combo.currentText() == training_options.CHOOSE
                assert not page.run_button.isEnabled()
                pick(panel.dungeon_combo, dungeon)
                assert task.config[category] == dungeon
                assert page.run_button.isEnabled()
                pick(panel.mode_combo, 'Fixed Number of Runs')
                assert task.config['Training Mode'] == 'Fixed Number of Runs'
                assert panel.runs_input.isVisible() and panel.runs_input.isEnabled()
                assert panel._row_titles[panel.runs_input].isVisible()
                panel.runs_input.setValue(5)
                pick(panel.multiplier_combo, '2x')
                panel.reserve_input.setValue(30)
                panel.timeout_input.setValue(180)
                app.processEvents()
                assert task.config['Training Runs'] == 5
                assert task.config['Training Claim Multiplier'] == '2x'
                assert task.config['Training Reserved Stamina'] == 30
                assert task.config['Training Combat Timeout (s)'] == 180.0
                assert '偶数' not in panel.note.text()
                assert '消耗体力' in panel.note.text()
                assert '只读预览不执行历练' in panel.note.text()
                assert panel.note.isHidden()
                assert panel.category_combo.toolTip() == ''
                training_cues = panel.findChildren(HelpCue)
                assert len(training_cues) == 9
                training_help = {cue.objectName(): cue.toolTip() for cue in training_cues}
                assert training_help == {
                    'trainingDungeonCategoryHelp': '要挑战的历练副本分类。',
                    'trainingDungeonHelp': '当前分类中要挑战的具体副本。选择「跟随培养目标刷取」时，这里改为选择培养目标页上的材料分类。',
                    'trainingModeHelp': '历练的结束方式：刷到体力不足，或完成固定轮数。',
                    'trainingRunsHelp': '固定轮数模式下要完成的历练轮数。',
                    'trainingMultiplierHelp': '领取历练奖励时的倍率：自动、单倍或双倍。',
                    'trainingReserveHelp': '保留不参与历练的精力（0–240）。大于 0 时每场结算后不点「再来一次」，而是退回世界界面并重新进入历练列表读取实际余额，再决定是否继续；余额等于预留值时不入场。0 表示保持原有行为。',
                    'trainingTimeoutHelp': '单场战斗的超时时间（秒）。',
                    'trainingQueueEnabledHelp': '按顺序执行多个历练条目。开启后，上方的副本分类、具体副本、模式和目标轮数不参与队列；领奖倍率、预留精力与战斗超时对整队生效。某项未按计划完成、扣费待人工核对、窗口失焦或手动停止时，整队停止。',
                    'trainingQueueListHelp': '按顺序编辑队列条目。每条包含分类、副本与 1–8 场，最多 8 条，可以重复添加。整队共用同一份精力预算与预留；结果不明或余额不够开下一场时停止。无法直达且尚未发出任何输入时，按返回键返回世界并尝试下一条。',
                }
                assert not any(
                    phrase in tip
                    for tip in training_help.values()
                    for phrase in ('默认', '不会', '报错', '释放', '消耗', '重案回顾', '最高已解锁')
                ), training_help
                assert all(cue.toolTip() != panel.note.text() for cue in training_cues)
                assert all(cue.accessibleName() == cue.toolTip() for cue in training_cues)
                base_tips = [cue.toolTip() for cue in training_cues]

                # Queue mode replaces the single-dungeon controls. It gates
                # starting until at least one valid entry is configured, and
                # the dedicated row editor stores structured entries in order
                # (duplicates kept) instead of a flat catalog of labels.
                panel.queue_checkbox.setChecked(True)
                app.processEvents()
                assert task.config[training_queue.TRAINING_QUEUE_ENABLED] is True
                assert not page.run_button.isEnabled()
                assert '历练队列' in page.run_button.toolTip()
                assert not panel.category_combo.isEnabled()
                assert not panel.dungeon_combo.isEnabled()
                assert not panel.mode_combo.isEnabled()
                assert not panel.runs_input.isEnabled()
                assert panel.multiplier_combo.isEnabled()
                assert panel.reserve_input.isEnabled()
                assert panel.queue_button.isEnabled()
                assert panel.queue_summary.text() == '队列为空，请添加条目。'
                first_category = training_options.SUPPORTED_CATEGORIES[0]
                second_category = training_options.SUPPORTED_CATEGORIES[-1]
                first_entry = {
                    'category': first_category,
                    'dungeon': training_options.dungeons_in(first_category)[0],
                    'rounds': 1,
                }
                second_entry = {
                    'category': second_category,
                    'dungeon': training_options.dungeons_in(second_category)[0],
                    'rounds': 3,
                }
                first_item = training_queue.QueueItem(**first_entry)
                second_item = training_queue.QueueItem(**second_entry)
                queue_dialogs = []

                class FakeQueueDialog:
                    def __init__(self, parent=None, *, items=(), invalid=False, policy=None):
                        self.items_in = list(items)
                        self.parent = parent
                        self.invalid = invalid
                        self.policy = policy
                        queue_dialogs.append(self)

                    def exec(self):
                        return 1

                    def items(self):
                        return [first_item, second_item, first_item]

                with patch('src.daily_training_panel.TrainingQueueDialog', FakeQueueDialog):
                    panel.queue_button.click()
                    app.processEvents()
                assert queue_dialogs[-1].invalid is False
                assert queue_dialogs[-1].items_in == []
                assert task.config[training_queue.TRAINING_QUEUE] == [
                    first_entry, second_entry, first_entry]
                assert panel.queue_summary.text() == (
                    f'1. {first_item.label}\n'
                    f'2. {second_item.label}\n'
                    f'3. {first_item.label}\n'
                    '预计精力 300（5 场；按每条都完成计划场数估算，实际以回执为准，不是上限）'
                )
                assert page.run_button.isEnabled()

                # Corrupt or hand-edited entries are rejected, never guessed.
                task.config[training_queue.TRAINING_QUEUE] = ['not a valid entry']
                panel.reload()
                page._refresh()
                app.processEvents()
                assert '无效' in panel.queue_summary.text()
                assert not page.run_button.isEnabled()
                # Opening the editor on a corrupt list starts empty and explains
                # that saving replaces it; it never silently drops the bad rows.
                with patch('src.daily_training_panel.TrainingQueueDialog', FakeQueueDialog):
                    panel.queue_button.click()
                    app.processEvents()
                assert queue_dialogs[-1].invalid is True
                assert queue_dialogs[-1].items_in == []
                assert task.config[training_queue.TRAINING_QUEUE] == [
                    first_entry, second_entry, first_entry]
                assert page.run_button.isEnabled()
                panel._apply_queue_items([first_item, second_item])
                app.processEvents()
                assert task.config[training_queue.TRAINING_QUEUE] == [first_entry, second_entry]
                assert page.run_button.isEnabled()

                panel.queue_checkbox.setChecked(False)
                app.processEvents()
                assert task.config[training_queue.TRAINING_QUEUE_ENABLED] is False
                assert panel.queue_summary.text().startswith('未启用。已配置：')
                assert panel.category_combo.isEnabled()
                assert panel.dungeon_combo.isEnabled()
                assert panel.mode_combo.isEnabled()
                assert panel.runs_input.isEnabled()
                assert page.run_button.isEnabled()
                panel._apply_queue_items([])
                app.processEvents()
                assert task.config[training_queue.TRAINING_QUEUE] == []

                # Read-only preview gates the real run but keeps the training
                # choices untouched for the next non-preview run.
                page.read_only_checkbox.click()
                app.processEvents()
                assert task.config['Read Only (No Claim)'] is True
                assert page.run_button.isEnabled()
                assert '也不执行历练' in page.run_button.toolTip()
                page.read_only_checkbox.click()
                app.processEvents()
                assert task.config['Read Only (No Claim)'] is False
                # Fixed odd/even targets are both valid with 2x: one doubled
                # claim is still one battle and one completed run.
                assert page.run_button.isEnabled()
                assert '偶数' not in page.run_button.toolTip()
                panel.runs_input.setValue(1)
                app.processEvents()
                assert task.config['Training Runs'] == 1
                assert page.run_button.isEnabled()
                assert '偶数' not in panel.note.text()

                # Run/Stop use the framework drivers; busy state locks the plan.
                started = []
                stopped = []
                def fake_start(target, parent):
                    started.append((target, parent))
                    task.enabled = True
                def fake_stop(target):
                    stopped.append(target)
                    task.enabled = False
                    task.running = False
                    task.info = {}
                def visible_texts():
                    from ok.ui.qt.kit import Label
                    return [label.text() for label in page.findChildren(Label) if label.isVisible()]
                with patch.object(page_module, 'start_task', side_effect=fake_start), \
                        patch.object(page_module, 'stop_task', side_effect=fake_stop):
                    page.run_button.click()
                    app.processEvents()
                    assert started == [(task, page)]
                    assert not page.run_button.isEnabled() and page.stop_button.isEnabled()
                    assert not page._plan.rows['roam'].switch.isEnabled()
                    assert page._plan.rows['estate'].handle.isEnabled() is False
                    assert not page.select_all_checkbox.isEnabled()
                    assert not page.reset_button.isEnabled()
                    assert not panel.category_combo.isEnabled()
                    assert not panel.dungeon_combo.isEnabled()
                    assert not panel.mode_combo.isEnabled()
                    assert not panel.runs_input.isEnabled()
                    assert not panel.multiplier_combo.isEnabled()
                    assert not panel.timeout_input.isEnabled()
                    assert not page.read_only_checkbox.isEnabled()
                    assert not page.close_game_checkbox.isEnabled()
                    assert all(
                        base in cue.toolTip() and '任务运行时计划已锁定' in cue.toolTip()
                        for cue, base in zip(training_cues, base_tips)
                    )
                    # A queued/running plan cannot be modified through stale controls.
                    before = dict(task.config)
                    page._plan.rows['roam'].switch.click()
                    panel._on_mode_changed(0)
                    panel._on_runs_changed(9)
                    page.read_only_checkbox.click()
                    page.close_game_checkbox.click()
                    assert task.config == before

                    task.enabled = True
                    task.running = True
                    task.info = {'daily_plan_current': 'roam'}
                    page._refresh()
                    assert not any(text in visible_texts() for text in (
                        '运行中', '正在执行：城中漫游奖励', '已完成', '待执行', '排队中',
                    ))
                    assert page.run_button.isVisible() and page.stop_button.isVisible()
                    assert page._plan.rows['roam'].switch.isEnabled() is False
                    assert page.reset_button.isEnabled() is False
                    page.stop_button.click()
                    app.processEvents()
                    assert stopped == [task]
                    assert task.enabled is False
                    assert page.run_button.isEnabled() and not page.stop_button.isEnabled()
                    assert page._plan.rows['roam'].switch.isEnabled()
                    assert panel.category_combo.isEnabled()
                    assert panel.runs_input.isEnabled()
                    assert page.read_only_checkbox.isEnabled()
                    assert page.close_game_checkbox.isEnabled()
                    assert page.reset_button.isVisible()
                    assert [cue.toolTip() for cue in training_cues] == base_tips

                # Another exclusive task blocks starting but not plan editing.
                executor.exclusive_owner = 'AnotherTask'
                page._refresh()
                assert not page.run_button.isEnabled()
                assert '另一个独占任务' in page.run_button.toolTip()
                assert page._plan.rows['roam'].switch.isEnabled()
                executor.exclusive_owner = None
                task.enabled = True
                task.paused = True
                page._refresh()
                assert page.run_button.isEnabled() and page.run_button.text() == '继续'
                assert not page._plan.rows['roam'].switch.isEnabled()
                print('DAILY_TASKS_PAGE_OK')
            finally:
                page.dispose()
                page.close()
                app.processEvents()
            '''
        out = self._run_script(script)
        self.assertIn("DAILY_TASKS_PAGE_OK", out)

    def test_page_english_copy_without_status_or_rule_details(self):
        script = r'''
            from PySide6.QtWidgets import QApplication
            from ok import og
            from ok.ui.qt.common.config import Language, cfg
            app = QApplication.instance() or QApplication([])
            cfg.language = Language.ENGLISH
            from ok.ui.qt.kit.theme import theme, Theme
            theme.set_theme(Theme.DARK)
            theme.install(app)
            from src.daily_tasks_page import DailyTasksPage
            og.executor = None
            page = DailyTasksPage()
            page.executor = None
            page.resize(1000, 900)
            page.show()
            app.processEvents()
            try:
                assert page.detail_title.text() == 'Daily Tasks'
                assert page._plan.count_label.text() == '4 of 10 on'
                assert page._plan.rows['estate'].title == 'City Estate income'
                assert page.close_game_checkbox.text() == 'Close the game after all daily steps finish'
                assert not page.close_game_checkbox.isChecked()
                assert not page.close_game_checkbox.isEnabled()
                from ok.ui.qt.kit import Label
                visible_detail = ' '.join(
                    label.text() for label in page.detail_card.findChildren(Label)
                    if label.isVisible()
                )
                for hidden_term in (
                    'Current state', 'Execution order', 'Run options', 'Safety rules',
                    'Run information', 'Waiting for the task list', 'Read-only mode',
                    'Not run yet', 'Will run', 'Restore default daily plan',
                ):
                    assert hidden_term not in visible_detail, hidden_term
                for removed in (
                    'tabs', 'pages', 'detail_fields', 'info_table', 'info_tab',
                    'settings_scroll', 'header_run_button', 'status_label',
                    'state_pill', 'state_detail',
                ):
                    assert not hasattr(page, removed), removed
                assert not page.run_button.isEnabled() and not page.stop_button.isEnabled()
                assert not page.reset_button.isEnabled()
                assert not page.grab().isNull()
                print('DAILY_TASKS_PAGE_EN_OK')
            finally:
                page.dispose()
                page.close()
                app.processEvents()
            '''
        out = self._run_script(script)
        self.assertIn("DAILY_TASKS_PAGE_EN_OK", out)

    def test_hidden_manual_entry_stays_addressable_and_runs_from_dedicated_page(self):
        script = r'''
            from types import SimpleNamespace
            from unittest.mock import Mock
            from PySide6.QtWidgets import QApplication
            from ok import og
            from ok.ui.qt.common.config import Language, cfg
            from ok.task.TaskExecutor import TaskExecutor
            from ok.ui.qt.tasks.tasks_page import visible_tasks

            app = QApplication.instance() or QApplication([])
            cfg.language = Language.CHINESE_SIMPLIFIED
            from src.tasks.AutoDailyTask import AutoDailyTask
            from src.daily_tasks_page import DailyTasksPage

            task = AutoDailyTask(Mock(), None)
            task.config = dict(task.default_config)
            task.first_run_alert = None
            other = SimpleNamespace(visible=True)
            executor = TaskExecutor.__new__(TaskExecutor)
            executor.onetime_tasks = [task, other]
            executor.trigger_tasks = []
            executor._exclusive_owner = None

            # The task stays in the executor for lookup and scheduling, but its
            # manual card is removed from the visible task list.
            assert task.visible is False
            assert visible_tasks(executor) == ([other], [])
            assert executor.get_task_by_class(AutoDailyTask) is task

            started = []
            previous_executor, previous_app = og.executor, getattr(og, 'app', None)
            og.executor = executor
            og.app = SimpleNamespace(
                start_controller=SimpleNamespace(start=started.append)
            )
            page = DailyTasksPage()
            page.resize(1000, 850)
            page.show()
            try:
                app.processEvents()
                assert page._task is task
                assert page.detail_title.text() == '日常任务'
                assert page.run_button.isEnabled()
                page.run_button.click()
                app.processEvents()
                assert started == [task]
                print('HIDDEN_DAILY_PAGE_RUN_OK')
            finally:
                page.dispose()
                page.close()
                og.executor, og.app = previous_executor, previous_app
                app.processEvents()
            '''
        out = self._run_script(script)
        self.assertIn("HIDDEN_DAILY_PAGE_RUN_OK", out)

    def test_step_results_show_compact_badges_with_hover_reasons(self):
        script = r'''
            from types import SimpleNamespace
            from unittest.mock import Mock
            from PySide6.QtWidgets import QApplication
            from ok import og
            from ok.ui.qt.common.config import Language, cfg
            from ok.task.TaskExecutor import TaskExecutor

            app = QApplication.instance() or QApplication([])
            cfg.language = Language.CHINESE_SIMPLIFIED
            from src.daily_plan import step_reason_key, step_state_key
            from src.daily_tasks_page import DailyTasksPage
            from src.tasks.AutoDailyTask import AutoDailyTask

            task = AutoDailyTask(Mock(), None)
            task.config = dict(task.default_config)
            task.first_run_alert = None
            task.info = {}
            executor = TaskExecutor.__new__(TaskExecutor)
            executor.onetime_tasks = [task]
            executor.trigger_tasks = []
            executor._exclusive_owner = None
            previous_executor, previous_app = og.executor, getattr(og, 'app', None)
            og.executor = executor
            og.app = SimpleNamespace(start_controller=SimpleNamespace(start=lambda task: None))
            page = DailyTasksPage()
            page.resize(1000, 850)
            page.show()
            try:
                app.processEvents()
                plan = page._plan
                rows = plan.rows
                assert all(row.result_label.isHidden() for row in rows.values())

                task.info[step_state_key('estate')] = 'completed'
                task.info[step_state_key('roam')] = 'failed'
                task.info[step_reason_key('roam')] = '漫游行令 reward state was not confirmed.'
                page._refresh()
                app.processEvents()
                estate, roam = rows['estate'], rows['roam']
                assert not estate.result_label.isHidden()
                assert estate.result_label.text() == '✓'
                assert '已完成' in estate.toolTip()
                assert not roam.result_label.isHidden()
                assert roam.result_label.text() == '✗'
                assert '失败原因：漫游行令 reward state was not confirmed.' in roam.toolTip()
                assert roam.result_label.toolTip() == roam.toolTip()
                # Reorder grips and step checkboxes stay silent, and no
                # clickable row ever opens the interactive hover card.
                from PySide6.QtCore import QCoreApplication, QEvent, QPoint
                from PySide6.QtGui import QCursor
                from src.hover_help import install_hover_help
                hover = install_hover_help()
                hover.show_delay_ms = 0
                hover.dismiss()
                for control in (estate.handle, estate.switch, roam.handle, roam.switch):
                    assert control.toolTip() == ''
                    # Put the pointer on the control: Qt also delivers Enter
                    # to its parent row, which carries the result summary.
                    QCursor.setPos(control.mapToGlobal(control.rect().center()))
                    QCoreApplication.sendEvent(control, QEvent(QEvent.Type.Enter))
                    QCoreApplication.sendEvent(control.parentWidget(), QEvent(QEvent.Type.Enter))
                    app.processEvents()
                    assert not hover.visible, (
                        f'{type(control).__name__} opened {hover._target!r}: {hover.text!r}'
                    )
                    assert hover._pending_target is None
                # The row keeps its result summary as a native Qt tooltip,
                # which does not intercept the click, but opens no card.
                blank = estate.rect().bottomRight() - QPoint(4, 4)
                QCursor.setPos(estate.mapToGlobal(blank))
                QCoreApplication.sendEvent(estate, QEvent(QEvent.Type.Enter))
                QCoreApplication.sendEvent(estate, QEvent(QEvent.Type.ToolTip))
                app.processEvents()
                assert not hover.visible and hover._pending_target is None
                assert estate.toolTip().startswith('城市地产收益\n已完成。')
                # The marker sits beside the title; the title keeps its name.
                assert roam.title_label.text() == '城中漫游奖励'

                # A later successful run replaces the old mark and drops its reason.
                task.info[step_state_key('roam')] = 'completed'
                task.info[step_reason_key('roam')] = ''
                page._refresh()
                assert roam.result_label.text() == '✓'
                assert '失败原因' not in roam.toolTip()

                # A cleared result leaves no stale mark behind.
                task.info.clear()
                page._refresh()
                assert all(row.result_label.isHidden() for row in rows.values())
                assert all(row.toolTip() == '' for row in rows.values())
                print('DAILY_STEP_RESULT_BADGES_OK')
            finally:
                page.dispose()
                page.close()
                og.executor, og.app = previous_executor, previous_app
                app.processEvents()
            '''
        out = self._run_script(script)
        self.assertIn("DAILY_STEP_RESULT_BADGES_OK", out)

    def test_idle_refresh_skips_unchanged_widgets_and_training_combo_rebuilds(self):
        script = r'''
            from types import SimpleNamespace
            from unittest.mock import Mock
            from PySide6.QtWidgets import QApplication
            from ok import og
            from ok.ui.qt.common.config import Language, cfg
            from ok.task.TaskExecutor import TaskExecutor

            app = QApplication.instance() or QApplication([])
            cfg.language = Language.CHINESE_SIMPLIFIED
            from src import training_options
            from src.daily_tasks_page import DailyTasksPage
            from src.tasks.AutoDailyTask import AutoDailyTask

            task = AutoDailyTask(Mock(), None)
            task.config = dict(task.default_config)
            task.first_run_alert = None
            category = training_options.SUPPORTED_CATEGORIES[0]
            dungeon = training_options.dungeons_in(category)[0]
            task.config[training_options.TRAINING_DUNGEON_CATEGORY] = category
            task.config[category] = dungeon
            task.config['Run Auto Training'] = True

            executor = TaskExecutor.__new__(TaskExecutor)
            executor.onetime_tasks = [task]
            executor.trigger_tasks = []
            executor._exclusive_owner = None
            previous_executor, previous_app = og.executor, getattr(og, 'app', None)
            og.executor = executor
            og.app = SimpleNamespace(start_controller=SimpleNamespace(start=lambda task: None))
            page = DailyTasksPage()
            page.resize(1000, 850)
            page.show()
            try:
                app.processEvents()
                panel = page.training_panel
                assert task.config['Training Runs'] != 4
                # Patch the real widget methods so the assertions cover what
                # Qt would have been asked to repaint, not an internal cache.
                clear_mock = Mock(wraps=panel.dungeon_combo.clear)
                add_mock = Mock(wraps=panel.dungeon_combo.addItems)
                reload_mock = Mock(wraps=panel.reload)
                text_mock = Mock(wraps=page.run_button.setText)
                enable_mock = Mock(wraps=page.run_button.setEnabled)
                panel.dungeon_combo.clear = clear_mock
                panel.dungeon_combo.addItems = add_mock
                panel.reload = reload_mock
                page.run_button.setText = text_mock
                page.run_button.setEnabled = enable_mock

                # The page timer and task events both land in _refresh(). An
                # idle refresh must not repaint widgets or reload the form.
                page._refresh()
                page._refresh()
                assert reload_mock.call_count == 0
                assert clear_mock.call_count == 0
                assert add_mock.call_count == 0
                assert text_mock.call_count == 0
                assert enable_mock.call_count == 0

                # Editing a training field still commits and reloads the form,
                # but the unchanged dungeon list is not cleared/rebuilt.
                panel.runs_input.setValue(4)
                app.processEvents()
                assert task.config['Training Runs'] == 4
                assert reload_mock.call_count == 1
                assert clear_mock.call_count == 0
                assert add_mock.call_count == 0

                page._refresh()
                assert reload_mock.call_count == 1
                assert clear_mock.call_count == 0

                # A real category change does change the dungeon list, so that
                # one path must still rebuild the combo.
                new_category = training_options.SUPPORTED_CATEGORIES[1]
                index = panel.category_combo.findText(new_category)
                assert index >= 0
                panel.category_combo.setCurrentIndex(index)
                app.processEvents()
                assert task.config[training_options.TRAINING_DUNGEON_CATEGORY] == new_category
                assert clear_mock.call_count == 1
                assert add_mock.call_count == 1
                print('DAILY_PAGE_DIFF_REFRESH_OK')
            finally:
                page.dispose()
                page.close()
                og.executor, og.app = previous_executor, previous_app
                app.processEvents()
            '''
        out = self._run_script(script)
        self.assertIn("DAILY_PAGE_DIFF_REFRESH_OK", out)


if __name__ == "__main__":
    unittest.main()
