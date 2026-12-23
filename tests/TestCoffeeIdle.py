"""P1-3 offline contract: idle cleanup only spends confirmed, bounded claims."""
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from src.claim_budget import ClaimBudget, SingleClaimView
from src.coffee.idle import CoffeeIdleRunner, CoffeeIdleUI, IdleBalance, IdleRound, parse_balance
from src.coffee.adapter import CoffeeExit
from src.coffee.engine import CoffeeEngine
from src.pending_charges import PendingChargeLedger
from src.tasks.AutoDailyTask import AutoDailyTask


class ScriptedUI:
    def __init__(self, balances, *, receipt=True, dispatch=True, extra_confirmed=0,
                 error_after="", report_dispatched=True, after_read=None):
        self.balances = list(balances)
        self.reads = 0
        self.rounds = 0
        self.receipt = receipt
        self.dispatch = dispatch
        self.extra_confirmed = extra_confirmed
        self.error_after = error_after
        self.report_dispatched = report_dispatched
        self.after_read = after_read
        self.views = []
        self.clicks = []
        self.initial_remaining = []

    def read_balance(self):
        self.reads += 1
        value = self.balances.pop(0)
        if self.after_read is not None:
            self.after_read(self, value)
        if isinstance(value, IdleBalance):
            return value
        return IdleBalance(value, 100)

    def run_peak(self, view):
        self.rounds += 1
        self.views.append(view)
        before = view.remaining
        self.initial_remaining.append(before)
        if not self.dispatch:
            return IdleRound(False, "nothing dispatched")
        detail = {"kind": "coffee", "mode": "peak", "level": None}
        if "round" not in view.budget.detail:
            detail["round"] = 1
        view.dispatch(lambda: self.clicks.append((self.rounds, before)), **detail)
        self.assert_spent(view)
        if self.receipt:
            view.received()
        view.budget.confirmed += self.extra_confirmed
        return IdleRound(self.report_dispatched, self.error_after)

    @staticmethod
    def assert_spent(view):
        if view.remaining != 0 or not view.spent:
            raise AssertionError("dispatch must consume the single-round view")


class CoffeeIdleCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ledger = PendingChargeLedger()
        self.budget = ClaimBudget(
            "AutoDailyTask", 5, RuntimeError, ledger=self.ledger,
            group="coffee", detail={"source": "coffee_idle"},
        )

    def make_runner(self, ui, *, target=50, max_rounds=5, budget=None):
        return CoffeeIdleRunner(budget or self.budget, ui, target=target, max_rounds=max_rounds, run_id="idle-run")

    def test_two_deliberate_rounds_reach_target_through_shared_ledger(self):
        ui = ScriptedUI([70, 60, 50])
        runner = self.make_runner(ui)
        self.assertTrue(runner.run())
        self.assertEqual(runner.summary["outcome"], "target_met")
        self.assertEqual((runner.summary["rounds"], runner.summary["confirmed"]), (2, 2))
        self.assertEqual((runner.summary["before"], runner.summary["after"]), (70, 50))
        self.assertEqual(ui.reads, 3)
        self.assertEqual(ui.initial_remaining, [1, 1])
        self.assertTrue(all(v.spent and v.remaining == 0 for v in ui.views))
        self.assertEqual(len({id(v.budget) for v in ui.views}), 1)
        snap = self.ledger.snapshot()
        self.assertEqual(snap.pending, ())
        self.assertEqual(len(snap.archives), 2)
        for index, record in enumerate(snap.archives, 1):
            self.assertEqual(record["kind"], "coffee")
            self.assertEqual(record["group"], "coffee")
            self.assertEqual(record["detail"]["source"], "coffee_idle")
            self.assertEqual(record["detail"]["run_id"], "idle-run")
            self.assertEqual(record["detail"]["round"], index)

    def test_configured_limit_is_not_reported_as_target_reached(self):
        ui = ScriptedUI([90, 70])
        runner = self.make_runner(ui, target=50, max_rounds=1, budget=ClaimBudget(
            "AutoDailyTask", 1, RuntimeError, ledger=self.ledger, group="coffee",
            detail={"source": "coffee_idle"},
        ))
        self.assertTrue(runner.run())
        self.assertEqual(runner.summary["outcome"], "limit_reached")
        self.assertEqual((runner.summary["rounds"], runner.summary["confirmed"]), (1, 1))
        self.assertEqual(runner.summary["after"], 70)
        self.assertEqual(ui.rounds, 1)
        self.assertEqual(len(self.ledger.snapshot().archives), 1)

    def test_balance_at_or_below_keep_target_sends_no_input(self):
        for current in (50, 30):
            with self.subTest(current=current):
                ui = ScriptedUI([current])
                runner = self.make_runner(ui, budget=ClaimBudget(
                    "AutoDailyTask", 2, RuntimeError, ledger=self.ledger, group="coffee",
                ))
                self.assertFalse(runner.run())
                self.assertEqual(runner.summary["outcome"], "below_target")
                self.assertEqual((ui.reads, ui.rounds), (1, 0))
                self.assertEqual(self.ledger.snapshot().archives, ())
                self.assertEqual(self.ledger.snapshot().pending, ())

    def test_missing_receipt_keeps_dispatched_pending_and_blocks_next_attempt(self):
        ui = ScriptedUI([80, 80], receipt=False)
        runner = self.make_runner(ui, max_rounds=3)
        self.assertFalse(runner.run())
        self.assertEqual(runner.summary["outcome"], "blocked")
        self.assertEqual((runner.summary["rounds"], runner.summary["confirmed"]), (1, 0))
        self.assertEqual((ui.reads, ui.rounds), (1, 1))
        pending = self.ledger.snapshot().pending
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["phase"], "dispatched")
        record_id = pending[0]["id"]
        self.assertTrue(self.budget.pending)
        again = self.make_runner(ui, max_rounds=3)
        self.assertFalse(again.run())
        self.assertEqual(again.summary["outcome"], "blocked")
        self.assertEqual(again.summary["rounds"], 0)
        self.assertEqual(ui.rounds, 1)
        self.assertEqual(self.ledger.snapshot().pending[0]["id"], record_id)
        self.assertEqual(self.ledger.snapshot().archives, ())
        self.assertFalse(self.ledger.snapshot().blocked_for("daily_mail"))
        self.assertTrue(self.ledger.snapshot().blocked_for("coffee"))

    def test_read_or_dispatch_failure_never_counts_as_a_round_with_a_claim(self):
        for balances in ([IdleBalance(None, 0, "无法识读")],):
            ui = ScriptedUI(balances)
            runner = self.make_runner(ui)
            self.assertFalse(runner.run())
            self.assertEqual(runner.summary["outcome"], "read_failed")
            self.assertEqual((ui.rounds, ui.reads), (0, 1))
        ui = ScriptedUI([80], dispatch=False)
        runner = self.make_runner(ui, max_rounds=2, budget=ClaimBudget(
            "AutoDailyTask", 2, RuntimeError, ledger=self.ledger, group="coffee",
        ))
        self.assertFalse(runner.run())
        self.assertEqual(runner.summary["outcome"], "failed")
        self.assertEqual((runner.summary["confirmed"], ui.rounds), (0, 1))
        snap = self.ledger.snapshot()
        self.assertEqual((snap.pending, snap.archives), ((), ()))

    def test_same_or_unreadable_post_claim_balance_stops_without_another_click(self):
        cases = [
            ([80, 80], "partial", 80),
            ([80, IdleBalance(None, 0, "本轮余额读取失败")], "partial", None),
        ]
        for balances, outcome, after in cases:
            with self.subTest(outcome=outcome, after=after):
                self.setUp()
                ui = ScriptedUI(balances)
                runner = self.make_runner(ui, max_rounds=4)
                self.assertTrue(runner.run())
                self.assertEqual(runner.summary["outcome"], outcome)
                self.assertEqual((runner.summary["confirmed"], runner.summary["rounds"]), (1, 1))
                self.assertEqual(runner.summary["after"], after)
                self.assertEqual((ui.reads, ui.rounds), (2, 1))
                self.assertEqual(len(self.ledger.snapshot().archives), 1)
                self.assertEqual(self.ledger.snapshot().pending, ())

    def test_round_limit_and_claim_limit_are_independent(self):
        ui = ScriptedUI([90, 80, 70])
        runner = self.make_runner(ui, max_rounds=2)
        self.assertTrue(runner.run())
        self.assertEqual(runner.summary["outcome"], "limit_reached")
        self.assertEqual((runner.summary["rounds"], runner.summary["confirmed"]), (2, 2))
        self.assertEqual(runner.summary["after"], 70)
        self.assertEqual((ui.reads, ui.rounds), (3, 2))
        self.assertEqual(runner.summary["max_rounds"], 2)
        self.assertEqual(runner.summary["max_claims"], 5)

        ledger = PendingChargeLedger()
        ui = ScriptedUI([90, 80, 70])
        runner = self.make_runner(ui, max_rounds=5, budget=ClaimBudget(
            "AutoDailyTask", 2, RuntimeError, ledger=ledger, group="coffee",
            detail={"source": "coffee_idle"},
        ))
        self.assertTrue(runner.run())
        self.assertEqual(runner.summary["outcome"], "limit_reached")
        self.assertEqual((runner.summary["rounds"], runner.summary["confirmed"]), (2, 2))
        self.assertEqual((ui.reads, ui.rounds), (3, 2))
        self.assertEqual(len(ledger.snapshot().archives), 2)

    def test_target_must_be_below_the_read_capacity(self):
        for target in (100, 150):
            with self.subTest(target=target):
                ui = ScriptedUI([80])
                runner = self.make_runner(ui, target=target)
                self.assertFalse(runner.run())
                self.assertEqual(runner.summary["outcome"], "invalid_target")
                self.assertEqual((ui.reads, ui.rounds), (1, 0))
                self.assertEqual(self.ledger.snapshot().archives, ())

    def test_more_than_one_confirmed_claim_stops_after_the_round(self):
        ui = ScriptedUI([80, 70], extra_confirmed=1)
        runner = self.make_runner(ui)
        self.assertTrue(runner.run())
        self.assertEqual(runner.summary["outcome"], "partial")
        self.assertEqual((runner.summary["rounds"], runner.summary["confirmed"]), (1, 2))
        self.assertEqual((ui.reads, ui.rounds), (1, 1))
        self.assertEqual(len(self.ledger.snapshot().archives), 1)
        self.assertEqual(runner.summary["ledger_confirmed"], 1)
        self.assertIn("持久账本确认 1 不一致", runner.summary["skipped"])

    def test_new_coffee_pending_between_rounds_blocks_before_another_dispatch(self):
        def inject_pending(ui, value):
            if ui.reads == 1:
                self.ledger.begin("coffee", group="coffee", detail={"source": "test"})

        ui = ScriptedUI([80, 70], after_read=inject_pending)
        runner = self.make_runner(ui)
        self.assertFalse(runner.run())
        self.assertEqual(runner.summary["outcome"], "blocked")
        self.assertEqual((runner.summary["confirmed"], ui.reads, ui.rounds), (0, 1, 0))
        self.assertIn("未开始下一轮", runner.summary["skipped"])
        self.assertEqual(len(self.ledger.snapshot().pending), 1)

    def test_claim_receipt_with_engine_or_dispatch_disagreement_stops(self):
        for options, error in (
            ({"error_after": "退出回执页失败"}, "退出回执页失败"),
            ({"report_dispatched": False}, "本轮领奖授权与已确认回执不一致，停止清理"),
        ):
            with self.subTest(error=error):
                self.setUp()
                ui = ScriptedUI([80, 70], **options)
                runner = self.make_runner(ui)
                self.assertTrue(runner.run())
                self.assertEqual(runner.summary["outcome"], "partial")
                self.assertEqual((runner.summary["confirmed"], ui.reads, ui.rounds), (1, 1, 1))
                self.assertEqual(runner.summary["skipped"], error)
                self.assertEqual(len(self.ledger.snapshot().archives), 1)
                self.assertEqual(self.ledger.snapshot().pending, ())

    def test_pending_at_entry_blocks_before_any_observation_or_dispatch(self):
        record = self.ledger.begin("coffee", task="previous", detail={}, group="coffee")
        self.ledger.mark_dispatched(record["id"])
        ui = ScriptedUI([80])
        runner = self.make_runner(ui)
        self.assertFalse(runner.run())
        self.assertEqual(runner.summary["outcome"], "blocked")
        self.assertEqual((ui.reads, ui.rounds), (0, 0))
        self.assertEqual(len(self.ledger.snapshot().pending), 1)
        self.assertEqual(self.ledger.snapshot().archives, ())

    def test_constructor_rejects_unshared_or_invalid_scope(self):
        ui = ScriptedUI([])
        for budget, target, limit in [
            (ClaimBudget("x", 1, RuntimeError, ledger=self.ledger, group="other"), 1, 1),
            (self.budget, -1, 1), (self.budget, 1000, 1),
            (self.budget, 1, 0), (self.budget, 1, 100), (self.budget, 1, True),
        ]:
            with self.assertRaises(ValueError):
                CoffeeIdleRunner(budget, ui, target=target, max_rounds=limit)
        with self.assertRaises(TypeError):
            CoffeeIdleRunner(Mock(), ui, target=1, max_rounds=1)
        for limit in (0, 100):
            budget = ClaimBudget("x", limit, RuntimeError, ledger=self.ledger, group="coffee")
            with self.assertRaises(ValueError):
                CoffeeIdleRunner(budget, ui, target=1, max_rounds=1)


class TestCoffeeIdleAdapter(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ledger = PendingChargeLedger()

    def test_adapter_reuses_calibrated_entry_and_closes_owned_session(self):
        session = Mock()
        session.screen.return_value = "frame"
        task = Mock()
        box = Mock()
        box.name = "空闲 220/1000"
        for attr, value in (("x", 10.0), ("y", 10.0), ("width", 180.0), ("height", 20.0)):
            setattr(box, attr, value)
        task.ocr.return_value = [box]
        ui = CoffeeIdleUI(task)
        with patch("src.coffee.adapter.CoffeeSession", return_value=session) as session_cls, \
                patch("src.activity_nav.ensure_ready") as ready:
            balance = ui.read_balance()
        self.assertEqual(balance, IdleBalance(220, 1000))
        session_cls.assert_called_once_with(task)
        ready.assert_called_once_with("coffee", session)
        session.close.assert_called_once_with()
        self.assertEqual(task.ocr.call_count, 2)
        task.ocr.assert_called_with(frame="frame", threshold=0.75)

    def test_injected_session_is_not_closed_and_peak_gets_single_claim_view(self):
        session = Mock()
        session.screen.return_value = "frame"
        task = Mock()
        ui = CoffeeIdleUI(task, session=session)
        budget = ClaimBudget(
            "AutoDailyTask", 1, RuntimeError, ledger=self.ledger, group="coffee",
            detail={"source": "coffee_idle", "run_id": "x", "round": 3},
        )

        class FakeEngine:
            def __init__(self, supplied, *, return_after_claim=False):
                assert supplied is session
                assert return_after_claim is True
                self.claim_budget = None

            def run(self, mode):
                assert mode == "peak"
                assert isinstance(self.claim_budget, SingleClaimView)
                self.claim_budget.dispatch(
                    lambda: session.click(11, 22), kind="coffee", mode="peak", level=None,
                )
                self.claim_budget.received()

        with patch("src.activity_nav.ensure_ready") as ready, \
                patch("src.coffee.engine.CoffeeEngine", FakeEngine):
            result = ui.run_peak(SingleClaimView(budget))
        self.assertTrue(result.dispatched)
        ready.assert_called_once_with("coffee", session)
        session.click.assert_called_once_with(11, 22)
        session.close.assert_not_called()
        self.assertEqual((budget.confirmed, budget.remaining, budget.pending), (1, 0, None))
        self.assertEqual(self.ledger.snapshot().archives[0]["detail"]["round"], 3)

    def test_parse_balance_requires_exactly_one_anchored_value(self):
        def box(name, x=100, y=100, w=150, h=20):
            value = Mock()
            value.name = name
            value.x, value.y, value.width, value.height = x, y, w, h
            return value

        self.assertEqual(parse_balance([box("空闲 220/1000")]), IdleBalance(220, 1000))
        for boxes in (
            [], [box("220/1000")], [box("空闲 220/1000"), box("每日 30/100")],
            [box("空闲 0/0")], [box("空闲 1200/1000")],
        ):
            value = parse_balance(boxes)
            self.assertFalse(value.usable)
        self.assertFalse(IdleBalance(1200, 1000).usable)
        self.assertFalse(IdleBalance(-1, 1000).usable)
        self.assertFalse(IdleBalance(None, 1000).usable)

    def test_parse_balance_accepts_normalised_adjacent_label_and_rejects_ambiguity(self):
        def box(name, x=100, y=100, w=150, h=20):
            value = Mock()
            value.name = name
            value.x, value.y, value.width, value.height = x, y, w, h
            return value

        self.assertEqual(parse_balance([box("空闲　２２０／１０００")]), IdleBalance(220, 1000))
        self.assertEqual(
            parse_balance([box("空闲行程", x=100, w=80), box("220/1000", x=210, w=90)]),
            IdleBalance(220, 1000),
        )
        self.assertFalse(parse_balance([box("每日：220/1000")]).usable)
        rejected = [
            [box("空闲行程", x=100, w=80), box("220/1000", x=400, w=90)],
            [box("空闲行程", x=100, w=80), box("220/1000", x=1000, y=300, w=90)],
            [box("空闲行程", x=100, w=80), box("每日 220/1000", x=210, w=160)],
            [box("每日空闲行程", x=100, w=80), box("220/1000", x=210, w=90)],
            [box("空闲 每日 220/1000")],
            [box("空闲 220/1000 30")],
            [box("空闲 220/200"), box("其他 10/20")],
        ]
        for boxes in rejected:
            with self.subTest(boxes=[item.name for item in boxes]):
                self.assertFalse(parse_balance(boxes).usable)

    def test_adapter_requires_two_consistent_fresh_readings_and_retries_transition(self):
        def box():
            value = Mock()
            value.name = "空闲 220/1000"
            value.x, value.y, value.width, value.height = 100, 100, 150, 20
            return value

        session = Mock()
        session.screen.side_effect = ["receipt", "menu", "menu"]
        task = Mock()
        task.ocr.side_effect = [[], [box()], [box()]]
        ui = CoffeeIdleUI(task, session=session)
        with patch("src.activity_nav.ensure_ready") as ready:
            self.assertEqual(ui.read_balance(), IdleBalance(220, 1000))
        ready.assert_called_once_with("coffee", session)
        self.assertEqual(session.screen.call_count, 3)
        self.assertEqual(session.sleep.call_count, 2)
        session.sleep.assert_called_with(0.25)
        session.close.assert_not_called()

        session = Mock()
        session.screen.side_effect = ["bad"] * CoffeeIdleUI.READ_ATTEMPTS
        task = Mock()
        task.ocr.return_value = []
        ui = CoffeeIdleUI(task, session=session)
        with patch("src.activity_nav.ensure_ready"):
            self.assertFalse(ui.read_balance().usable)
        self.assertEqual(session.screen.call_count, CoffeeIdleUI.READ_ATTEMPTS)
        self.assertEqual(session.sleep.call_count, CoffeeIdleUI.READ_ATTEMPTS - 1)

    def test_abort_before_or_after_dispatch_never_invents_a_receipt(self):
        for after_dispatch in (False, True):
            with self.subTest(after_dispatch=after_dispatch):
                ledger = PendingChargeLedger()
                session = Mock()
                task = Mock()
                ui = CoffeeIdleUI(task, session=session)
                budget = ClaimBudget(
                    "AutoDailyTask", 1, CoffeeExit, ledger=ledger, group="coffee",
                    detail={"source": "coffee_idle", "run_id": "x", "round": 1},
                )

                class FakeEngine:
                    def __init__(self, supplied, *, return_after_claim=False):
                        self.claim_budget = None

                    def run(self, mode):
                        if after_dispatch:
                            self.claim_budget.dispatch(
                                lambda: session.click(11, 22), kind="coffee",
                                mode="peak", level=None,
                            )
                        raise CoffeeExit("aborted")

                with patch("src.activity_nav.ensure_ready"), \
                        patch("src.coffee.engine.CoffeeEngine", FakeEngine):
                    result = ui.run_peak(SingleClaimView(budget))
                self.assertEqual(result.dispatched, after_dispatch)
                self.assertEqual(result.budget_pending, after_dispatch)
                self.assertEqual(result.error, "aborted")
                self.assertEqual(budget.confirmed, 0)
                self.assertEqual(bool(ledger.snapshot().pending), after_dispatch)
                self.assertEqual(ledger.snapshot().archives, ())


class TestCoffeeIdleEngineReceipt(unittest.TestCase):
    def test_only_the_idle_adapter_exits_the_receipt_via_the_existing_control(self):
        for enabled in (False, True):
            with self.subTest(return_after_claim=enabled):
                session = Mock()
                ledger = PendingChargeLedger()
                budget = ClaimBudget(
                    "AutoDailyTask", 1, RuntimeError, ledger=ledger, group="coffee",
                    detail={"source": "coffee_idle", "run_id": "x", "round": 1},
                )
                view = SingleClaimView(budget)
                view.dispatch(lambda: None, kind="coffee", mode="peak", level=None)
                engine = CoffeeEngine(session, return_after_claim=enabled)
                engine.claim_budget = view
                state = SimpleNamespace(frame=None, claims=0)
                self.assertTrue(engine._finish_claim(state))
                self.assertEqual((state.claims, budget.confirmed, budget.pending), (1, 1, None))
                if enabled:
                    session.click.assert_called_once_with(705, 990)
                    session.sleep.assert_called_once_with(0.8)
                else:
                    session.click.assert_not_called()
                    session.sleep.assert_not_called()
                self.assertEqual(len(ledger.snapshot().archives), 1)


class TestDailyCoffeeIdleIntegration(unittest.TestCase):
    def make_task(self):
        task = AutoDailyTask(Mock(), None)
        task.name = "AutoDailyTask"
        task.config = dict(task.default_config)
        task.config.update({
            "Clean Up Coffee with Idle Itinerary": True,
            "Coffee Idle Keep": 50, "Coffee Idle Max Rounds": 1,
            "Coffee Idle Max Claims": 1,
        })
        task.log_info = Mock()
        task.log_warning = Mock()
        task.sleep = Mock()
        task.record_settled = Mock()
        return task

    def test_task_is_off_by_default(self):
        task = AutoDailyTask(Mock(), None)
        self.assertIs(task.default_config["Clean Up Coffee with Idle Itinerary"], False)
        self.assertEqual(task.default_config["Coffee Idle Keep"], 240)
        self.assertEqual(task.default_config["Coffee Idle Max Rounds"], 12)
        self.assertEqual(task.default_config["Coffee Idle Max Claims"], 12)

    def test_idle_settings_are_validated_as_bounded_integers(self):
        task = self.make_task()
        for key, values in {
            "Coffee Idle Keep": (0, 999),
            "Coffee Idle Max Rounds": (1, 99),
            "Coffee Idle Max Claims": (1, 99),
        }.items():
            for value in values:
                with self.subTest(key=key, value=value):
                    self.assertIsNone(task.validate_config(key, value))
            for value in (-1, 1000, 1.5, "1", None, True):
                with self.subTest(key=key, invalid=value):
                    self.assertIsNotNone(task.validate_config(key, value))

    def test_task_reports_completed_only_after_fresh_read_reaches_target(self):
        ledger = PendingChargeLedger()
        ui = ScriptedUI([90, 70, 50])
        task = self.make_task()
        task.config.update({"Coffee Idle Max Rounds": 2, "Coffee Idle Max Claims": 2})
        with patch("src.claim_budget.default_ledger", return_value=ledger), \
                patch("src.coffee.idle.CoffeeIdleUI", return_value=ui):
            result = task._run_coffee_idle(())
        self.assertEqual((result.status, result.steps["coffee_idle"]), ("completed", "completed"))
        self.assertTrue(result.success)
        self.assertTrue(result.claim_confirmed)
        self.assertEqual((ui.rounds, ui.reads), (2, 3))
        self.assertEqual([record["detail"]["round"] for record in ledger.snapshot().archives], [1, 2])
        task.record_settled.assert_called_once_with(2, "activity_reward")

    def test_task_blocks_at_pending_without_construction_and_never_hides_cancellation(self):
        ledger = PendingChargeLedger()
        record = ledger.begin("coffee", group="coffee", detail={"source": "manual"})
        ledger.mark_dispatched(record["id"])
        task = self.make_task()
        with patch("src.claim_budget.default_ledger", return_value=ledger), \
                patch("src.coffee.idle.CoffeeIdleUI") as ui_cls:
            result = task._run_coffee_idle(())
        self.assertEqual((result.status, result.steps["coffee_idle"]), ("blocked", "blocked"))
        self.assertFalse(result.success)
        self.assertFalse(result.claim_confirmed)
        ui_cls.assert_not_called()
        self.assertEqual(len(ledger.snapshot().pending), 1)
        self.assertEqual(ledger.snapshot().archives, ())
        task.record_settled.assert_not_called()

        from ok.task.exceptions import TaskDisabledException
        empty = PendingChargeLedger()
        with patch("src.claim_budget.default_ledger", return_value=empty), \
                patch("src.coffee.idle.CoffeeIdleRunner", side_effect=TaskDisabledException("stop")):
            with self.assertRaises(TaskDisabledException):
                task._run_coffee_idle(())
        task.record_settled.assert_not_called()

    def test_task_reports_partial_when_limit_keeps_balance_above_target(self):
        ledger = PendingChargeLedger()
        ui = ScriptedUI([90, 70])
        task = self.make_task()
        with patch("src.claim_budget.default_ledger", return_value=ledger), \
                patch("src.coffee.idle.CoffeeIdleUI", return_value=ui):
            result = task._run_coffee_idle(())
        self.assertEqual(result.status, "partial")
        self.assertEqual(result.steps["coffee_idle"], "partial")
        self.assertFalse(result.success)
        self.assertTrue(result.claim_confirmed)
        self.assertIn("NOT at the keep target", result.report)
        task.record_settled.assert_called_once_with(1, "activity_reward")
        snap = ledger.snapshot()
        self.assertEqual(snap.pending, ())
        self.assertEqual(snap.archives[0]["detail"]["source"], "coffee_idle")


if __name__ == "__main__":
    unittest.main()
