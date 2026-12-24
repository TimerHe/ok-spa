import unittest
from unittest.mock import Mock, patch

from ok.core.translation import get_translations
from ok.task.exceptions import TaskDisabledException
from src.estate import (ASSIST, CITY, ESTATE, HOME, INCOME, MENU, ONE_KEY, REPORT,
                        EstateAction, EstateReading, EstateRun, EstateView)
from src import keybindings
from src.input_timing import KEY_HOLD_SECONDS
from src.tasks.AutoEstateTask import AutoEstateTask


def reading(view, buttons=None, reason=""):
    return EstateReading(view, buttons or {}, reason)


READY = EstateView(ESTATE, amount=(33, 0), rate=(1, 0), balance=(90, 40), available=True)


class TestAutoEstateTask(unittest.TestCase):
    def make_task(self):
        task = AutoEstateTask(Mock(), None)
        # The executor enables a task before starting it; a bare BaseTask
        # defaults to disabled, which now means "stop without sending input".
        task._enabled = True
        task.config = dict(task.default_config)
        task.sleep = Mock()
        task.info_set = Mock()
        task.log_info = Mock()
        task.log_warning = Mock()
        task.send_key = Mock()
        task.click_relative = Mock()
        task._is_foreground = lambda: True
        task.exit_is_set = Mock(return_value=False)
        return task

    def test_default_config_and_validation(self):
        task = self.make_task()
        self.assertTrue(task.default_config["Read Only (No Claim)"])
        self.assertFalse(task.default_config["Accept One Extra Column"])
        self.assertIsNone(task.validate_config("Read Only (No Claim)", False))
        self.assertIsNotNone(task.validate_config("Read Only (No Claim)", 1))
        self.assertIsNotNone(task.validate_config("Accept One Extra Column", "yes"))
        self.assertIsNone(task.validate_config("OCR Threshold", 0.8))
        self.assertIsNotNone(task.validate_config("OCR Threshold", True))
        self.assertIsNotNone(task.validate_config("OCR Threshold", 0))
        self.assertIsNone(task.validate_config("Step Timeout (s)", 10))
        self.assertIsNotNone(task.validate_config("Step Timeout (s)", 1))
        self.assertIsNotNone(task.validate_config("Navigation Timeout (s)", 121))
        self.assertEqual(task.default_config["Loading Timeout (s)"], 60.0)
        self.assertIsNone(task.validate_config("Loading Timeout (s)", 60))
        self.assertIsNotNone(task.validate_config("Loading Timeout (s)", 4))
        self.assertIsNotNone(task.validate_config("Loading Timeout (s)", 301))
        self.assertIsNotNone(task.validate_config("Loading Timeout (s)", True))
        self.assertIsNotNone(task.validate_config("Loading Timeout (s)", "60"))
        self.assertIsNone(task.validate_config("unknown", "ignored"))

    def test_back_key_is_held_long_enough_for_the_game_to_sample_it(self):
        """Esc must outlive a frame of the game's render loop (issue #44).

        ok's ``send_key`` default is 20 ms, which the game can miss entirely
        while it is busy; the estate menu then never opened and the step timed
        out after 60 s.
        """
        task = self.make_task()
        task._send(EstateAction("key", "esc", None, ESTATE))
        task.send_key.assert_called_once_with(
            keybindings.key_for("back"),
            down_time=KEY_HOLD_SECONDS,
            after_sleep=0.35,
        )
        self.assertGreaterEqual(KEY_HOLD_SECONDS, 0.15)
        self.assertGreaterEqual(KEY_HOLD_SECONDS, 10 * 0.02)

    def test_compiled_task_list_translation(self):
        task = self.make_task()
        tr = get_translations("zh_CN").gettext
        self.assertEqual(tr(task.name), "城市地产收益")
        self.assertNotEqual(tr(task.description), task.description)
        for text in (*task.config_description.keys(), *task.config_description.values()):
            self.assertNotEqual(tr(text), text)

    def test_aspect_failure_stops_without_navigation(self):
        task = self.make_task()
        fake_reader = Mock()
        fake_reader.read.return_value = reading(EstateView(), reason="aspect")
        with patch("src.tasks.AutoEstateTask.EstateReader", return_value=fake_reader), \
                patch("src.tasks.AutoEstateTask.record_event"):
            self.assertFalse(task.run())
        task.send_key.assert_not_called()
        task.click_relative.assert_not_called()
        report = task.info_set.call_args.args[1]
        self.assertIn("not 16:9", report)

    def test_disabled_task_stops_without_reading_or_input(self):
        task = self.make_task()
        task._enabled = False
        fake_reader = Mock()
        with patch("src.tasks.AutoEstateTask.EstateReader", return_value=fake_reader), \
                patch("src.tasks.AutoEstateTask.record_event"):
            with self.assertRaises(TaskDisabledException):
                task.run()
        fake_reader.read.assert_not_called()
        task.send_key.assert_not_called()
        task.click_relative.assert_not_called()
        report = task.info_set.call_args.args[1]
        self.assertIn("stopped before an action could be confirmed", report)
        task.log_info.assert_called_once_with(report, notify=False)

    def test_disabled_task_stops_while_waiting_for_the_foreground(self):
        task = self.make_task()
        task._is_foreground = lambda: False
        task._enabled = False
        self.assertFalse(task._wait_foreground(10))
        task.sleep.assert_not_called()

        task = self.make_task()
        task._is_foreground = lambda: False

        def stop_during_wait(delay):
            self.assertEqual(delay, 0.2)
            task._enabled = False

        task.sleep.side_effect = stop_during_wait
        self.assertFalse(task._wait_foreground(10))
        task.sleep.assert_called_once_with(0.2)

    def test_disabled_task_does_not_recheck_the_claim_frame(self):
        task = self.make_task()
        task._enabled = False
        task._observe = Mock()
        run = EstateRun(0, step_timeout=10)
        self.assertIsNone(task._confirm_income_click(run))
        task._observe.assert_not_called()
        self.assertEqual(run.outcome, "stopped")

    def test_stopped_estate_report_is_not_a_success_notification(self):
        task = self.make_task()
        run = EstateRun(0)
        run.abort("stopped", "The task was stopped.")
        with patch("src.tasks.AutoEstateTask.record_event"):
            report = task._report(run)
        task.log_info.assert_called_once_with(report, notify=False)
        task.log_warning.assert_not_called()

    def test_task_disabled_during_click_is_reraised_as_cancellation(self):
        task = self.make_task()
        task._input_guard_check = Mock(return_value=Mock(ok=True))
        task.click_relative = Mock(side_effect=TaskDisabledException())
        fresh = reading(READY, {INCOME: (371, 120)})
        task._observe = lambda: fresh
        run = EstateRun(0, step_timeout=10)
        run.before = READY
        action = EstateAction("click", INCOME, (370, 116), ESTATE)
        with self.assertRaises(TaskDisabledException):
            task._execute(action, run)
        self.assertIsNone(run.outcome)

    def test_execute_rechecks_fresh_frame_before_claim(self):
        task = self.make_task()
        run = EstateRun(0, step_timeout=10)
        run.before = READY
        run.pending = INCOME
        fresh = reading(READY, {INCOME: (371, 120)})
        task._observe = lambda: fresh
        action = EstateAction("click", INCOME, (370, 116), ESTATE)
        self.assertTrue(task._execute(action, run))
        task.click_relative.assert_called_once_with(371 / 1920, 120 / 1080, after_sleep=0.35)
        task.send_key.assert_not_called()

    def test_execute_allows_income_ticking_before_click_and_uses_fresh_preview(self):
        task = self.make_task()
        run = EstateRun(0, step_timeout=10)
        run.before = READY
        run.pending = INCOME
        changed = EstateView(ESTATE, amount=(34, 0), rate=(1, 0),
                             balance=(90, 40), available=True)
        task._observe = Mock(return_value=reading(changed, {INCOME: (371, 120)}))
        self.assertTrue(task._execute(EstateAction("click", INCOME, (370, 116), ESTATE), run))
        self.assertEqual(run.before, changed)
        task.click_relative.assert_called_once_with(371 / 1920, 120 / 1080, after_sleep=0.35)
        self.assertIn("Preview refreshed immediately before the claim", run.report())
        task._observe.assert_called_once()

    def test_execute_tolerates_one_unreadable_fresh_frame_without_skipping_recheck(self):
        task = self.make_task()
        run = EstateRun(0, step_timeout=10)
        run.before = READY
        run.pending = INCOME
        changed = EstateView(ESTATE, amount=(34, 0), rate=(1, 0),
                             balance=(90, 40), available=True)
        task._observe = Mock(side_effect=[
            reading(EstateView(), reason="panel_animating"),
            reading(changed, {INCOME: (371, 120)}),
        ])
        self.assertTrue(task._execute(EstateAction("click", INCOME, (370, 116), ESTATE), run))
        self.assertEqual(task._observe.call_count, 2)
        task.sleep.assert_called_once_with(0.15)
        self.assertEqual(run.before, changed)
        task.click_relative.assert_called_once_with(371 / 1920, 120 / 1080, after_sleep=0.35)

    def test_execute_refuses_when_income_rate_changed_before_click(self):
        task = self.make_task()
        run = EstateRun(0, step_timeout=10)
        run.before = READY
        run.pending = INCOME
        changed = EstateView(ESTATE, amount=(34, 0), rate=(2, 0),
                             balance=(90, 40), available=True)
        task._observe = lambda: reading(changed, {INCOME: (371, 120)})
        self.assertFalse(task._execute(EstateAction("click", INCOME, (370, 116), ESTATE), run))
        self.assertEqual(run.outcome, "confirmation_failed")
        task.click_relative.assert_not_called()

    def test_execute_does_not_click_if_income_is_no_longer_claimable(self):
        task = self.make_task()
        run = EstateRun(0, step_timeout=10)
        run.before = READY
        run.pending = INCOME
        claimed = EstateView(ESTATE, amount=(0, 0), rate=(1, 0),
                             balance=(123, 40), cooldown=298)
        task._observe = lambda: reading(claimed, {INCOME: (371, 120)})
        self.assertFalse(task._execute(EstateAction("click", INCOME, (370, 116), ESTATE), run))
        self.assertEqual(run.outcome, "confirmation_failed")
        task.click_relative.assert_not_called()

    def test_execute_refuses_non_unique_button_or_background(self):
        task = self.make_task()
        run = EstateRun(0, step_timeout=0)
        run.before = READY
        run.pending = INCOME
        task._observe = lambda: reading(READY, {})
        self.assertFalse(task._execute(EstateAction("click", INCOME, (370, 116), ESTATE), run))
        self.assertEqual(run.outcome, "confirmation_failed")

        run = EstateRun(0, step_timeout=0)
        run.before = READY
        run.pending = INCOME
        task._observe = lambda: reading(READY, {INCOME: (371, 120)})
        task._is_foreground = lambda: False
        self.assertFalse(task._execute(EstateAction("click", INCOME, (370, 116), ESTATE), run))
        self.assertEqual(run.outcome, "not_foreground")
        task.click_relative.assert_not_called()

    def test_send_error_stops_without_retry(self):
        task = self.make_task()
        run = EstateRun(0, step_timeout=10)
        run.before = READY
        run.pending = INCOME
        task._observe = lambda: reading(READY, {INCOME: (371, 120)})
        task.click_relative = Mock(side_effect=RuntimeError("boom"))
        self.assertFalse(task._execute(EstateAction("click", INCOME, (370, 116), ESTATE), run))
        self.assertEqual(run.outcome, "send_error")
        self.assertIn("Check the in-game balance", run.report())
        task.click_relative.assert_called_once()

    def test_claim_does_not_persist_any_state_between_runs(self):
        task = self.make_task()
        run = EstateRun(0, step_timeout=10)
        run.before = READY
        run.pending = INCOME
        task._observe = lambda: reading(READY, {INCOME: (371, 120)})
        self.assertTrue(task._execute(EstateAction("click", INCOME, (370, 116), ESTATE), run))
        self.assertFalse(hasattr(task, "_guard"))
        task.click_relative.assert_called_once()

    def test_execute_rechecks_the_assist_prompt_on_a_fresh_frame(self):
        claimed = EstateView(ESTATE, amount=(0, 0), rate=(1, 0), balance=(123, 40), cooldown=298)
        task = self.make_task()
        run = EstateRun(0, step_timeout=10)
        task._observe = lambda: reading(claimed, {ASSIST: (1843, 170)})
        action = EstateAction("click", ASSIST, (1841, 169), ESTATE)
        self.assertTrue(task._execute(action, run))
        task.click_relative.assert_called_once_with(1843 / 1920, 170 / 1080, after_sleep=0.35)

        task = self.make_task()
        run = EstateRun(0, step_timeout=10)
        task._observe = lambda: reading(claimed)
        self.assertFalse(task._execute(EstateAction("click", ASSIST, (1841, 169), ESTATE), run))
        self.assertEqual(run.outcome, "confirmation_failed")
        task.click_relative.assert_not_called()

    def test_execute_rechecks_one_key_on_a_fresh_report_frame(self):
        task = self.make_task()
        run = EstateRun(0, step_timeout=10)
        task._observe = lambda: reading(EstateView(REPORT), {ONE_KEY: (1217, 990)})
        action = EstateAction("click", ONE_KEY, (1219, 988), REPORT)
        self.assertTrue(task._execute(action, run))
        task.click_relative.assert_called_once_with(1217 / 1920, 990 / 1080, after_sleep=0.35)

        task = self.make_task()
        run = EstateRun(0, step_timeout=10)
        task._observe = lambda: reading(EstateView(ESTATE))
        self.assertFalse(task._execute(EstateAction("click", ONE_KEY, (1219, 988), REPORT), run))
        self.assertEqual(run.outcome, "confirmation_failed")
        task.click_relative.assert_not_called()

    def test_retry_is_skipped_when_the_assist_page_changed_before_input(self):
        task = self.make_task()
        run = EstateRun(0, step_timeout=10)
        run.assist_pending = ASSIST
        run.expected = REPORT
        task._observe = lambda: reading(EstateView(REPORT), {ONE_KEY: (1217, 990)})
        action = EstateAction("click", ASSIST, (1841, 169), ESTATE)
        self.assertTrue(task._execute(action, run))
        task.click_relative.assert_not_called()
        self.assertFalse(run.finished)
        self.assertIsNone(run.outcome)
        self.assertEqual(run.assist_pending, ASSIST)

        task = self.make_task()
        run = EstateRun(0, step_timeout=10)
        run.assist_pending = ONE_KEY
        run.expected = ESTATE
        claimed = EstateView(ESTATE, amount=(0, 0), rate=(1, 0), balance=(123, 40), cooldown=298)
        task._observe = lambda: reading(claimed)
        action = EstateAction("click", ONE_KEY, (1219, 988), REPORT)
        self.assertTrue(task._execute(action, run))
        task.click_relative.assert_not_called()
        self.assertFalse(run.finished)
        self.assertIsNone(run.outcome)

    def test_retry_is_skipped_when_the_target_vanishes_on_the_fresh_frame(self):
        task = self.make_task()
        run = EstateRun(0, step_timeout=10)
        run.assist_pending = ASSIST
        run.expected = REPORT
        claimed = EstateView(ESTATE, amount=(0, 0), rate=(1, 0), balance=(123, 40), cooldown=298)
        task._observe = lambda: reading(claimed)
        action = EstateAction("click", ASSIST, (1841, 169), ESTATE)
        self.assertTrue(task._execute(action, run))
        task.click_relative.assert_not_called()
        self.assertFalse(run.finished)
        self.assertIsNone(run.outcome)

    def test_retry_still_aborts_when_an_unexpected_page_appears(self):
        task = self.make_task()
        run = EstateRun(0, step_timeout=10)
        run.assist_pending = ASSIST
        run.expected = REPORT
        task._observe = lambda: reading(EstateView(CITY), {"地产": (500, 580)})
        action = EstateAction("click", ASSIST, (1841, 169), ESTATE)
        self.assertFalse(task._execute(action, run))
        task.click_relative.assert_not_called()
        self.assertTrue(run.finished)
        self.assertEqual(run.outcome, "confirmation_failed")

    def test_full_run_opens_the_assist_report_and_clicks_one_key_once(self):
        home = reading(EstateView(HOME))
        menu = reading(EstateView(MENU), {"城中动向": (400, 587)})
        city = reading(EstateView(CITY), {"地产": (500, 580)})
        ready = reading(EstateView(ESTATE, amount=(33, 0), rate=(1, 0), balance=(90, 40),
                                   available=True), {INCOME: (370, 116)})
        claimed = EstateView(ESTATE, amount=(0, 0), rate=(1, 0), balance=(123, 40), cooldown=298)
        receipt = reading(claimed, {ASSIST: (1841, 169)})
        receipt_after = reading(claimed)
        report = reading(EstateView(REPORT), {ONE_KEY: (1219, 988)})
        frames = [home, home, home, menu, menu, menu, city, city, city,
                  ready, ready, ready,
                  receipt, receipt, receipt,
                  report, report, report,
                  receipt_after, receipt_after, receipt_after,
                  city, city, city, menu, menu, menu, home, home]

        class ScriptedReader:
            last_geometry = None

            def __init__(self, readings):
                self.readings = list(readings)

            def read(self, frame=None):
                if not self.readings:
                    raise AssertionError("the task read a frame after the scripted run")
                return self.readings.pop(0)

        task = self.make_task()
        task.config["Read Only (No Claim)"] = False
        scripted = ScriptedReader(frames)
        with patch("src.tasks.AutoEstateTask.EstateReader", return_value=scripted), \
                patch("src.tasks.AutoEstateTask.record_event") as record_event:
            ok = task.run()
        self.assertTrue(ok, task.info_set.call_args)
        clicks = [(round(call.args[0] * 1920), round(call.args[1] * 1080))
                  for call in task.click_relative.call_args_list]
        self.assertEqual(clicks, [(400, 587), (500, 580), (370, 116), (1841, 169), (1219, 988)])
        self.assertEqual(task.send_key.call_count, 4)
        self.assertEqual(scripted.readings, [])
        record_event.assert_any_call("AutoEstateTask", "outcome_verified")
        report_text = task.info_set.call_args.args[1]
        self.assertIn("assist reward was claimable", report_text)
        self.assertIn("Clicked '一键协助'", report_text)
        self.assertTrue(report_text.endswith("Returned to the main screen."))


if __name__ == "__main__":
    unittest.main()
