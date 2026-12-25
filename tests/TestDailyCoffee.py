"""Offline tests for the daily Coffee Workshop action-point budget."""
from __future__ import annotations

import unittest
from unittest.mock import Mock, patch

import numpy as np

from src.coffee.engine import CoffeeEngine, CoffeeExit, CoffeeReserveReached
from src.coffee.workshop import (
    ACTION_POINTS_OCR_SCALE,
    ACTION_POINTS_REGION,
    COFFEE_ACTION_POINT_COST,
    COFFEE_RESERVED_KEY,
    CoffeeWorkshopReport,
    CoffeeWorkshopRunner,
    parse_action_points,
    read_action_points,
)



class _Box:
    def __init__(self, text):
        self.text = text


class _FakeSession:
    def __init__(self, frame="menu"):
        self.frame = frame
        self.clicks = []
        self.sleeps = []
        self.closed = False
        self.time = 0.0

    def screen(self):
        return self.frame

    def click(self, x, y):
        self.clicks.append((x, y))

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.time += seconds

    def now(self):
        return self.time

    def close(self):
        self.closed = True


class _FakeBudget:
    instances = []

    def __init__(self, task_name, limit, stop, **kwargs):
        self.task_name = task_name
        self.group = kwargs.get("group")
        self.detail = kwargs.get("detail", {})
        self.limit = limit
        self.remaining = limit
        self.confirmed = 0
        self.pending = None
        self.preflight_called = False
        self.check_complete_called = False
        _FakeBudget.instances.append(self)

    def preflight(self):
        self.preflight_called = True

    def check_complete(self):
        self.check_complete_called = True

    def with_pending(self, message):
        if self.pending:
            return f"{message} 请核对待核记录 {self.pending}"
        return message


class _FakeEngine:
    instances = []
    side_effect = None

    def __init__(self, session):
        self.session = session
        self.claim_budget = None
        self.claim_guard = None
        self.mode = None
        _FakeEngine.instances.append(self)

    def run(self, mode):
        self.mode = mode
        if _FakeEngine.side_effect is not None:
            _FakeEngine.side_effect(self)
            return
        if self.claim_guard is not None:
            reason = self.claim_guard("reward", None)
            if reason:
                raise CoffeeReserveReached(reason)
        self.claim_budget.confirmed = self.claim_budget.limit
        self.claim_budget.remaining = 0


class TestActionPointReading(unittest.TestCase):
    def test_parses_unique_balance_only(self):
        self.assertEqual(parse_action_points(["123/300"]), 123)
        self.assertEqual(parse_action_points(["空闲行程", " 300 / 300 "]), 300)
        self.assertEqual(parse_action_points(["0/300", "0/300"]), 0)
        self.assertIsNone(parse_action_points(["123/300", "4/300"]))
        self.assertIsNone(parse_action_points(["301/300"]))
        self.assertIsNone(parse_action_points(["123/30"]))
        self.assertIsNone(parse_action_points([]))

    def test_reads_top_right_region_and_fails_closed(self):
        task = Mock()
        task.ocr.return_value = [_Box("空闲行程"), _Box("135/300")]
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        self.assertEqual(read_action_points(task, frame), 135)
        crop = task.ocr.call_args.kwargs["frame"]
        left, top, right, bottom = ACTION_POINTS_REGION
        self.assertEqual(
            crop.shape[:2],
            ((bottom - top) * ACTION_POINTS_OCR_SCALE, (right - left) * ACTION_POINTS_OCR_SCALE),
        )
        task.ocr.return_value = [_Box("135/300"), _Box("999")]
        self.assertEqual(read_action_points(task, frame), 135)
        task.ocr.return_value = []
        self.assertIsNone(read_action_points(task, frame))
        self.assertIsNone(read_action_points(task, None))
        self.assertIsNone(read_action_points(task, np.zeros((720, 1280, 3), dtype=np.uint8)))


class TestCoffeeWorkshopRunner(unittest.TestCase):
    def run_runner(self, *, points, reserve=0, after=35, home=True, frame="menu"):
        session = _FakeSession(frame)
        _FakeBudget.instances = []
        _FakeEngine.instances = []
        _FakeEngine.side_effect = None
        task = Mock()
        class FakeHome:
            def __init__(self, rewards_session):
                self.rewards_session = rewards_session
            def _home(self):
                return home
        if isinstance(points, (list, tuple)):
            points_sequence = list(points)
        elif points is None:
            points_sequence = [None, None]
        else:
            points_sequence = [points, points if after is None else after]
        with patch("src.coffee.workshop.CoffeeSession", return_value=session), \
                patch("src.coffee.workshop.ensure_ready") as ready, \
                patch("src.coffee.workshop.vision.match",
                      side_effect=lambda f, key: 0.99 if key == "daily" and f == "menu" else 0.0), \
                patch("src.coffee.workshop.read_action_points",
                      side_effect=lambda t, f: points_sequence.pop(0)
                      if len(points_sequence) > 1 else points_sequence[0]), \
                patch("src.coffee.workshop.ClaimBudget", _FakeBudget), \
                patch("src.coffee.workshop.CoffeeEngine", _FakeEngine), \
                patch("src.coffee.workshop.DailyRewardsRunner", FakeHome), \
                patch("src.coffee.workshop.TaskRewardsSession", return_value=object()):
            report = CoffeeWorkshopRunner(task, reserve=reserve).run()
        return report, session, _FakeBudget.instances, _FakeEngine.instances, ready

    def test_insufficient_action_points_skips_without_claims(self):
        for points, reserve in ((19, 0), (35, 20), (20, 1)):
            with self.subTest(points=points, reserve=reserve):
                report, session, budgets, engines, ready = self.run_runner(
                    points=points, reserve=reserve
                )
                self.assertEqual(report.outcome, "skipped")
                self.assertEqual(report.claims, 0)
                self.assertEqual(report.action_points_before, points)
                self.assertIn("无需继续", report.reason)
                self.assertEqual(budgets, [])
                self.assertEqual(engines, [])
                self.assertTrue(report.returned_home)
                self.assertTrue(session.closed)
                ready.assert_called_once()

    def test_plans_claims_from_balance_and_reserve(self):
        report, session, budgets, engines, _ = self.run_runner(
            points=75, reserve=20, after=35
        )
        self.assertEqual(report.outcome, "completed")
        self.assertEqual(report.claims, 2)
        self.assertEqual(report.planned_claims, 2)
        self.assertEqual(report.action_points_before, 75)
        self.assertEqual(report.action_points_after, 35)
        self.assertEqual(report.cost, COFFEE_ACTION_POINT_COST)
        self.assertEqual(report.action_points_after, 75 - 2 * COFFEE_ACTION_POINT_COST)
        self.assertEqual(len(budgets), 1)
        self.assertEqual(budgets[0].limit, 2)
        self.assertEqual(budgets[0].group, "coffee")
        self.assertEqual(budgets[0].detail.get("source"), "coffee_action_points")
        self.assertTrue(budgets[0].preflight_called)
        self.assertTrue(budgets[0].check_complete_called)
        self.assertEqual(engines[0].mode, "Fast")
        self.assertEqual(engines[0].claim_budget, budgets[0])
        self.assertTrue(report.returned_home)
        self.assertIn("2/2", report.text())
        self.assertTrue(session.closed)

    def test_maximum_balance_never_exceeds_claim_budget_cap(self):
        report, _, budgets, _, _ = self.run_runner(points=300, reserve=0, after=0)
        self.assertEqual(budgets[0].limit, 15)
        self.assertEqual(report.planned_claims, 15)

    def test_balance_reading_failure_spends_nothing(self):
        report, session, budgets, engines, _ = self.run_runner(points=None)
        self.assertEqual(report.outcome, "failed")
        self.assertIn("未能读取账号行动值", report.reason)
        self.assertEqual(report.claims, 0)
        self.assertEqual(len(budgets), 1)
        self.assertEqual(budgets[0].limit, 15)
        self.assertEqual(len(engines), 1)
        self.assertIsNotNone(engines[0].claim_guard)
        self.assertTrue(session.closed)

    def test_reward_guard_fallback_uses_actual_balance_and_stops_at_reserve(self):
        session = _FakeSession("menu")
        task = Mock()
        class FakeHome:
            def __init__(self, rewards_session):
                pass
            def _home(self):
                return True

        def run_engine(engine):
            guard = engine.claim_guard
            while engine.claim_budget.remaining:
                reason = guard("reward", None)
                if reason:
                    raise CoffeeReserveReached(reason)
                engine.claim_budget.confirmed += 1
                engine.claim_budget.remaining -= 1

        values = iter([None, None, None, None, 55, 35, 15, 15])
        with patch("src.coffee.workshop.CoffeeSession", return_value=session),                 patch("src.coffee.workshop.ensure_ready"),                 patch("src.coffee.workshop.vision.match",
                      side_effect=lambda f, key: 0.99 if key == "daily" else 0.0),                 patch("src.coffee.workshop.read_action_points", side_effect=lambda t, f: next(values)),                 patch("src.coffee.workshop.ClaimBudget", _FakeBudget),                 patch("src.coffee.workshop.CoffeeEngine", _FakeEngine),                 patch("src.coffee.workshop.DailyRewardsRunner", FakeHome),                 patch("src.coffee.workshop.TaskRewardsSession", return_value=object()):
            _FakeBudget.instances = []
            _FakeEngine.instances = []
            _FakeEngine.side_effect = run_engine
            report = CoffeeWorkshopRunner(task, reserve=0).run()
        self.assertEqual(report.outcome, "completed")
        self.assertEqual(report.claims, 2)
        self.assertEqual(report.planned_claims, 2)
        self.assertEqual(report.action_points_before, 55)
        self.assertIn("领取 2 次", report.reason)
        self.assertIn("当前行动值 15", report.reason)
        self.assertTrue(session.closed)

    def test_engine_exit_preserves_confirmed_claims_and_pending_record(self):
        def fail(engine):
            engine.claim_budget.confirmed = 1
            engine.claim_budget.pending = "charge-0001"
            raise CoffeeExit("体力不足，不再领取，已停止。共领奖 1 次")
        session = _FakeSession("menu")
        task = Mock()
        class FakeHome:
            def __init__(self, rewards_session):
                pass
            def _home(self):
                return True
        with patch("src.coffee.workshop.CoffeeSession", return_value=session), \
                patch("src.coffee.workshop.ensure_ready"), \
                patch("src.coffee.workshop.vision.match",
                      side_effect=lambda f, key: 0.99 if key == "daily" else 0.0), \
                patch("src.coffee.workshop.read_action_points", return_value=100), \
                patch("src.coffee.workshop.ClaimBudget", _FakeBudget), \
                patch("src.coffee.workshop.CoffeeEngine", _FakeEngine), \
                patch("src.coffee.workshop.DailyRewardsRunner", FakeHome), \
                patch("src.coffee.workshop.TaskRewardsSession", return_value=object()):
            _FakeBudget.instances = []
            _FakeEngine.instances = []
            _FakeEngine.side_effect = fail
            report = CoffeeWorkshopRunner(task, reserve=0).run()
        self.assertEqual(report.outcome, "failed")
        self.assertEqual(report.claims, 1)
        self.assertIn("请核对待核记录 charge-0001", report.reason)
        self.assertTrue(session.closed)

    def test_task_stop_is_reported_as_stopped(self):
        session = _FakeSession("menu")
        task = Mock()
        class FakeHome:
            def __init__(self, rewards_session):
                pass
            def _home(self):
                return True
        with patch("src.coffee.workshop.CoffeeSession", return_value=session), \
                patch("src.coffee.workshop.ensure_ready"), \
                patch("src.coffee.workshop.vision.match",
                      side_effect=lambda f, key: 0.99 if key == "daily" else 0.0), \
                patch("src.coffee.workshop.read_action_points", return_value=100), \
                patch("src.coffee.workshop.ClaimBudget", _FakeBudget), \
                patch("src.coffee.workshop.CoffeeEngine", _FakeEngine), \
                patch("src.coffee.workshop.DailyRewardsRunner", FakeHome), \
                patch("src.coffee.workshop.TaskRewardsSession", return_value=object()), \
                patch("src.coffee.workshop.task_is_disabled", return_value=True):
            _FakeBudget.instances = []
            _FakeEngine.instances = []
            _FakeEngine.side_effect = lambda engine: (_ for _ in ()).throw(
                CoffeeExit("任务已停止"))
            report = CoffeeWorkshopRunner(task, reserve=0).run()
        self.assertEqual(report.outcome, "stopped")
        self.assertTrue(session.closed)

    def test_return_home_confirms_end_run_dialog_after_reward_skip(self):
        session = _FakeSession("reward")
        task = Mock()

        def click(x, y):
            session.clicks.append((x, y))
            if (x, y) == (621, 989):
                session.frame = "dialog"
            elif (x, y) == (1131, 640):
                session.frame = "home"

        session.click = click
        home_frames = []

        class FakeHome:
            def __init__(self, rewards_session):
                pass

            def _is_world(self, frame):
                return frame == "home"

            def _home(self):
                home_frames.append(session.frame)
                return session.frame == "home"

        def match(frame, key):
            if frame == "reward" and key in ("claim3", "skip3"):
                return 0.99
            if frame == "dialog" and key == "endrun":
                return 0.99
            return 0.0

        report = CoffeeWorkshopReport()
        runner = CoffeeWorkshopRunner(task, reserve=0)
        with patch("src.coffee.workshop.vision.match", side_effect=match), \
                patch("src.coffee.workshop.DailyRewardsRunner", FakeHome), \
                patch("src.coffee.workshop.TaskRewardsSession", return_value=object()):
            returned = runner._return_home(session, "reward", report)
        self.assertTrue(returned)
        self.assertTrue(report.returned_home)
        self.assertEqual(session.clicks, [(621, 989), (1131, 640)])
        self.assertEqual(home_frames, ["home"])

    def test_engine_guard_raises_before_claim_without_sending_click(self):
        session = _FakeSession(np.zeros((1080, 1920, 3), dtype=np.uint8))
        engine = CoffeeEngine(session)
        from src.coffee.engine import _RunState
        state = _RunState(peak=False, fast=True, stage="play")
        engine._match = lambda a, key: 0.99 if key == "claim3" else 0.0
        engine.claim_guard = lambda current, state: "当前行动值 10，低于单次咖啡消耗 20；无需继续，未领取。"
        with self.assertRaises(CoffeeReserveReached) as caught:
            engine._handle_reward(state, lambda: 0.0)
        self.assertIn("当前行动值 10", str(caught.exception))
        claim_clicks = [c for c in session.clicks if c == (1298, 988)]
        self.assertEqual(claim_clicks, [])
        self.assertEqual(state.stage, "play")
        self.assertIsNone(engine.claim_budget)

    def test_engine_guard_allows_claim_when_balance_is_enough(self):
        session = _FakeSession("reward")
        engine = CoffeeEngine(session)
        engine.claim_guard = lambda current, state: None
        engine._guard_claim("reward", None)

    def test_invalid_reserve_is_rejected(self):
        for value in (-1, 301, 1.5, True, "20"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    CoffeeWorkshopRunner(Mock(), reserve=value)


class TestDailyCoffeeIntegration(unittest.TestCase):
    def make_task(self):
        from src.tasks.AutoDailyTask import AutoDailyTask
        task = AutoDailyTask(Mock(), None)
        task.config = dict(task.default_config)
        task.info_set = Mock()
        task.log_info = Mock()
        task.log_warning = Mock()
        task.record_settled = Mock()
        task.record_consumption = Mock()
        return task

    def run_result(self, report, reserve=0):
        from src.tasks.AutoDailyTask import AutoDailyTask
        task = self.make_task()
        task.config[COFFEE_RESERVED_KEY] = reserve
        with patch("src.tasks.AutoDailyTask.CoffeeWorkshopRunner") as runner:
            runner.return_value.run.return_value = report
            result = task._run_coffee()
        return task, runner, result

    def test_defaults_and_validation(self):
        task = self.make_task()
        self.assertEqual(task.default_config[COFFEE_RESERVED_KEY], 0)
        self.assertFalse(task.default_config["Run Coffee Workshop"])
        self.assertIsNone(task.validate_config(COFFEE_RESERVED_KEY, 0))
        self.assertIsNone(task.validate_config(COFFEE_RESERVED_KEY, 300))
        for bad in (-1, 301, True, 1.5, "20"):
            with self.subTest(bad=bad):
                self.assertIsNotNone(task.validate_config(COFFEE_RESERVED_KEY, bad))
        self.assertIsNone(task.validate_config("Run Coffee Workshop", True))
        self.assertIsNotNone(task.validate_config("Run Coffee Workshop", "yes"))
        self.assertIn("Run Coffee Workshop", task.config_description)
        self.assertIn(COFFEE_RESERVED_KEY, task.config_description)
        self.assertFalse(task.config_type.get(COFFEE_RESERVED_KEY, {}).get("hidden", False))

    def test_completed_result_records_claims_and_consumption(self):
        report = CoffeeWorkshopReport(
            outcome="completed", reason="ok", claims=2, planned_claims=2,
            action_points_before=75, action_points_after=35, returned_home=True,
        )
        task, runner, result = self.run_result(report, reserve=20)
        runner.assert_called_once_with(task, reserve=20)
        self.assertEqual(result.status, "completed")
        self.assertTrue(result.success)
        self.assertEqual(result.module, "coffee_workshop")
        self.assertTrue(result.claim_confirmed)
        task.record_settled.assert_called_once_with(2, "activity_reward")
        task.record_consumption.assert_called_once_with("travel_pass", 40)

    def test_skipped_result_is_not_a_failure(self):
        report = CoffeeWorkshopReport(
            outcome="skipped", reason="当前行动值 10，低于单次咖啡消耗 20；无需继续，未领取。",
            action_points_before=10, returned_home=True,
        )
        task, _, result = self.run_result(report)
        self.assertEqual(result.status, "not_applicable")
        self.assertFalse(result.success)
        self.assertEqual(result.outcome, "insufficient_action_points")
        self.assertIn("当前行动值 10", result.reasons["coffee"])
        task.record_settled.assert_not_called()
        task.record_consumption.assert_not_called()

    def test_completed_without_home_is_partial(self):
        report = CoffeeWorkshopReport(
            outcome="completed", reason="ok", claims=1, planned_claims=1,
            action_points_before=40, action_points_after=20, returned_home=False,
        )
        _, _, result = self.run_result(report)
        self.assertEqual(result.status, "partial")
        self.assertFalse(result.success)
        self.assertIn("未能确认返回主界面", result.reasons["coffee"])

    def test_failed_and_stopped_results(self):
        for outcome, status in (("failed", "failed"), ("stopped", "stopped")):
            with self.subTest(outcome=outcome):
                report = CoffeeWorkshopReport(
                    outcome=outcome, reason="stopped reason", claims=1, returned_home=False,
                )
                task, _, result = self.run_result(report)
                self.assertEqual(result.status, status)
                self.assertFalse(result.success)
                task.record_settled.assert_called_once_with(1, "activity_reward")

    def test_invalid_reserve_fails_before_runner(self):
        task, runner, result = self.run_result(
            CoffeeWorkshopReport(outcome="completed", returned_home=True), reserve=400
        )
        runner.assert_not_called()
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.outcome, "invalid_config")

    def test_plan_group_dispatches_to_coffee_runner(self):
        from src.tasks.AutoDailyTask import AutoDailyTask
        task = self.make_task()
        with patch.object(task, "_run_coffee", return_value="coffee-result") as coffee:
            self.assertEqual(task._run_plan_group("coffee", ("coffee",)), "coffee-result")
        coffee.assert_called_once_with(("coffee",))



if __name__ == "__main__":
    unittest.main()
