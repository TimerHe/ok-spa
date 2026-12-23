import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from src.claim_budget import ClaimBudget, SingleClaimView, valid_limit
from src.pending_charges import PendingChargeLedger
from src.cardgame.runner import CardGameRunner, CardGameExit
from tests.TestCardGameRunner import FakeSession, L, click_transition, page


class TestClaimBudget(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "pending.json"
        self.ledger = PendingChargeLedger(self.path)
        self.budget = ClaimBudget("Coffee", 1, RuntimeError, self.ledger)

    def test_records_before_input_then_blocks_restart(self):
        def click():
            self.assertTrue(PendingChargeLedger(self.path).snapshot().blocked)
            raise OSError("response lost")

        with self.assertRaises(OSError):
            self.budget.dispatch(click)
        other = ClaimBudget("Redvine", 2, RuntimeError, PendingChargeLedger(self.path))
        with self.assertRaisesRegex(RuntimeError, "待核"):
            other.dispatch(lambda: self.fail("second spend"))

    def test_with_pending_annotates_message_once(self):
        self.assertEqual("已停止", self.budget.with_pending("已停止"))
        self.budget.dispatch(Mock())
        message = self.budget.with_pending("已停止")
        self.assertEqual(f"已停止。请核对待核记录 {self.budget.pending}", message)
        self.assertEqual(message, self.budget.with_pending(message))
        self.assertEqual(
            f"Stopped. 请核对待核记录 {self.budget.pending}",
            self.budget.with_pending("Stopped."),
        )

    def test_limit_and_confirmation(self):
        click = Mock()
        self.budget.dispatch(click)
        self.assertEqual("dispatched", self.ledger.pending_records()[0]["phase"])
        self.budget.received()
        self.assertFalse(self.ledger.snapshot().blocked)
        with self.assertRaises(RuntimeError):
            self.budget.dispatch(click)
        click.assert_called_once()

    def test_invalid_or_zero(self):
        for limit in [True, -1, 100, "1", 0]:
            if limit != 0:
                self.assertFalse(valid_limit(limit))
            with self.assertRaises(RuntimeError):
                ClaimBudget("Coffee", limit, RuntimeError, self.ledger).dispatch(lambda: self.fail())

    def test_coffee_stops_after_last_receipt_before_retry(self):
        from src.coffee.engine import CoffeeEngine, _RunState

        session = Mock()
        engine = CoffeeEngine(session)
        engine.claim_budget = self.budget
        engine._save = Mock()
        engine._screen = Mock()
        state = _RunState(peak=False, fast=False, stage="play", target=2)
        engine._match = lambda _, key: float(key in ("claim", "cost"))
        engine._handle_daily_claim(state, lambda: 0)
        self.assertTrue(self.ledger.snapshot().blocked)
        engine._match = lambda _, key: float(key in ("exit", "again"))
        self.assertTrue(engine._handle_daily_claim(state, lambda: 1))
        session.click.assert_called_once_with(1205, 990)
        self.assertFalse(self.ledger.snapshot().blocked)

    def test_coffee_refill_and_claim_timeout_report_record_without_settling(self):
        from src.coffee.engine import CoffeeEngine, CoffeeExit, _RunState

        for label in ("refill", "claim3"):
            with self.subTest(label=label):
                session = Mock()
                engine = CoffeeEngine(session)
                ledger = PendingChargeLedger(self.path.parent / (label + ".json"))
                budget = engine.claim_budget = ClaimBudget("Coffee", 2, CoffeeExit, ledger)
                budget.dispatch(Mock(), kind="coffee")
                engine._save = Mock()
                engine._screen = Mock()
                engine._match = lambda _, key: float(key == label)
                state = _RunState(peak=False, fast=True, stage="claim", claim_at=0)
                with self.assertRaises(CoffeeExit) as caught:
                    handler = engine._handle_refill if label == "refill" else engine._handle_reward
                    handler(state, lambda: 6)
                self.assertIn(f"待核记录 {budget.pending}", str(caught.exception))
                self.assertIn("已点取消" if label == "refill" else "没有反应", str(caught.exception))
                self.assertTrue(ledger.snapshot().blocked)
                self.assertEqual(ledger.pending_records()[0]["id"], budget.pending)
                if label == "refill":
                    session.click.assert_called_once_with(788, 763)
                else:
                    session.click.assert_not_called()

    def test_mark_failure_before_input_does_not_click_and_withdraws_record(self):
        click = Mock()
        with patch.object(self.ledger, "mark_dispatched", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(RuntimeError, "未发送点击"):
                self.budget.dispatch(click, kind="coffee")
        click.assert_not_called()
        # Nothing was sent: the prepared record is withdrawn (kept in the
        # archive) and the attempt does not count against the limit.
        self.assertIsNone(self.budget.pending)
        self.assertEqual((self.budget.remaining, self.budget.confirmed), (1, 0))
        snapshot = PendingChargeLedger(self.path).snapshot()
        self.assertEqual(snapshot.pending, ())
        self.assertFalse(snapshot.blocked)
        self.assertEqual(snapshot.archives[0]["resolution"], "withdrawn_before_send")
        self.assertEqual(snapshot.archives[0]["detail"], {"limit": 1, "attempt": 1})
        ClaimBudget("Coffee", 1, RuntimeError, PendingChargeLedger(self.path), group="coffee").preflight()
        click2 = Mock()
        self.budget.dispatch(click2, kind="coffee")
        click2.assert_called_once()
        self.assertEqual(self.budget.remaining, 0)

    def test_mark_failure_that_cannot_withdraw_keeps_record_pending(self):
        from src.pending_charges import PendingChargeError
        with patch.object(self.ledger, "mark_dispatched", side_effect=OSError("disk full")), \
                patch.object(self.ledger, "withdraw", side_effect=PendingChargeError("still broken")):
            with self.assertRaisesRegex(RuntimeError, "待核"):
                self.budget.dispatch(Mock(), kind="coffee")
        self.assertEqual(self.budget.pending, "charge-0001")
        self.assertEqual(self.budget.remaining, 1)
        pending = PendingChargeLedger(self.path).pending_records()[0]
        self.assertEqual(pending["phase"], "prepared")
        self.assertTrue(PendingChargeLedger(self.path).snapshot().blocked)
        with self.assertRaisesRegex(RuntimeError, "待核"):
            ClaimBudget("Coffee", 1, RuntimeError, PendingChargeLedger(self.path), group="coffee").preflight()

    def test_receipt_save_failure_does_not_replenish_or_continue(self):
        self.budget.dispatch(Mock())
        with patch.object(self.ledger, "settle", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(RuntimeError, "待核"):
                self.budget.received()
        self.assertEqual((self.budget.confirmed, self.budget.remaining), (0, 0))
        self.assertTrue(PendingChargeLedger(self.path).snapshot().blocked)

    def test_manual_archive_unblocks_new_run_only(self):
        self.budget.dispatch(Mock(), kind="red_vine", travel_passes=5, balance=15)
        reopened = PendingChargeLedger(self.path)
        reopened.archive_manually(self.budget.pending, note="verified")
        with self.assertRaises(RuntimeError):
            self.budget.dispatch(lambda: self.fail())
        other = ClaimBudget("Coffee", 2, RuntimeError, reopened)
        other.preflight()
        for number in (1, 2):
            other.dispatch(Mock(), kind="coffee", mode="daily", level=3)
            self.assertEqual(reopened.pending_records()[0]["detail"]["attempt"], number)
            other.received()
        self.assertEqual(other.confirmed, 2)
        self.assertEqual(len(reopened.snapshot().archives), 3)
        with self.assertRaises(RuntimeError):
            other.dispatch(lambda: self.fail())

    def test_preflight_blocks_only_the_same_risk_group_before_navigation(self):
        from src.tasks.AutoCardGameTask import AutoCardGameTask
        from src.tasks.AutoCoffeeTask import AutoCoffeeTask

        def run_task(cls):
            task = cls(Mock(), None)
            task.config = {**task.default_config, "Reward Claim Limit": 1, "Claim Rewards": True}
            task.log_warning = Mock()
            with (patch("src.claim_budget.default_ledger", return_value=self.ledger),
                  patch(f"src.tasks.{cls.__name__}.ensure_ready") as navigate):
                result = task.run()
            return result, navigate

        # A pending coffee record blocks coffee only.
        coffee = self.ledger.begin("coffee", task="AutoCoffeeTask")
        result, navigate = run_task(AutoCoffeeTask)
        self.assertFalse(result)
        navigate.assert_not_called()
        ClaimBudget("Redvine", 1, RuntimeError, self.ledger, group="red_vine").preflight()
        self.ledger.archive_manually(coffee["id"])

        # A pending red_vine record blocks the card game only.
        red_vine = self.ledger.begin("red_vine", task="AutoCardGameTask")
        result, navigate = run_task(AutoCardGameTask)
        self.assertFalse(result)
        navigate.assert_not_called()
        ClaimBudget("Coffee", 1, RuntimeError, self.ledger, group="coffee").preflight()
        ClaimBudget("Redvine", 0, RuntimeError, self.ledger, group="red_vine").preflight()
        self.ledger.archive_manually(red_vine["id"])

        # A record without a group (written before grouped ledgers) blocks all groups.
        self.ledger.begin("training", task="auto_training")
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        for record in raw["pending"]:
            record.pop("group", None)
        self.path.write_text(json.dumps(raw), encoding="utf-8")
        for name, group in (("Coffee", "coffee"), ("Redvine", "red_vine")):
            with self.assertRaises(RuntimeError):
                ClaimBudget(name, 1, RuntimeError, PendingChargeLedger(self.path), group=group).preflight()

    def test_peak_and_fast_stop_before_rechallenge(self):
        from src.coffee.engine import CoffeeEngine, CoffeeExit
        from tests.TestCoffeeFeature import FastSession, PeakSession, patch_vision

        for name, cls in (("Fast", FastSession), ("Peak", PeakSession)):
            for limit in (0, 1):
                with self.subTest(mode=name, limit=limit):
                    session = cls()
                    engine = CoffeeEngine(session)
                    engine.claim_budget = ClaimBudget("Coffee", limit, CoffeeExit, self.ledger)
                    with patch_vision(session):
                        if limit:
                            self.assertTrue(engine.run(name))
                        else:
                            with self.assertRaisesRegex(CoffeeExit, "上限"):
                                engine.run(name)
                    self.assertEqual(session.clicks.count((1298, 988)), limit)
                    self.assertNotIn((1213, 988), session.clicks)
                    self.assertFalse(self.ledger.snapshot().blocked)
                    if limit:
                        record = self.ledger.snapshot().archives[-1]
                        self.assertEqual(record["detail"]["mode"], name.lower())
                        self.assertEqual(record["kind"], "coffee")

    def test_redvine_pending_survives_static_loss_page(self):
        session = FakeSession(state_dir=self.path.parent)
        session.set_page([L("领取奖励", 840, 760), L("跳过", 706, 989), L("竞秘失败"),
                          L("重新挑战", 700, 900), L("5/300", 1600, 80)])
        runner = CardGameRunner(session, rewards=True, mode="campaign", max_losses=5)
        runner.claim_budget = ClaimBudget("Redvine", 5, CardGameExit, self.ledger)
        with self.assertRaisesRegex(CardGameExit, "待核记录"):
            runner.run()
        self.assertEqual(session.clicks, [(840.0, 760.0, 0.0)])
        record = PendingChargeLedger(self.path).pending_records()[0]
        self.assertEqual(record["kind"], "red_vine")
        self.assertEqual(record["detail"], {"attempt": 1, "limit": 5, "balance": 5, "travel_passes": 5})

    def test_redvine_receipt_required(self):
        for received in (True, False):
            session = FakeSession(state_dir=self.path.parent)
            reward = page([L("领取奖励", 840, 760), L("跳过", 706, 989), L("5/300", 1600, 80)])
            if received:
                reward["on_click"] = click_transition(page([L("重新挑战", 700, 900), L("退出", 900, 900)]),
                                                      expected=(840.0, 760.0))
            session.set_page(reward)
            runner = CardGameRunner(session, rewards=True, mode="single")
            runner.claim_budget = ClaimBudget("Redvine", 1, CardGameExit, self.ledger)
            if received:
                self.assertEqual("single_done", runner.run())
            else:
                with self.assertRaisesRegex(CardGameExit, "待核"):
                    runner.run()
            self.assertEqual(self.ledger.snapshot().blocked, not received)
            self.assertEqual(len(session.clicks), 1)


class TestSingleClaimView(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "pending.json"
        self.ledger = PendingChargeLedger(self.path)
        self.budget = ClaimBudget("Coffee", 3, RuntimeError, self.ledger, group="coffee",
                                  detail={"source": "daily_idle", "run_id": "run-7"})

    def test_one_view_authorises_exactly_one_claim_of_the_cumulative_budget(self):
        view = SingleClaimView(self.budget)
        self.assertEqual((view.remaining, view.confirmed, view.pending), (1, 0, None))
        clicks = []
        while view.remaining:
            view.dispatch(lambda: clicks.append("click"), kind="coffee", mode="idle", round=2)
            self.assertEqual(view.remaining, 0)
            self.assertEqual(self.budget.remaining, 2)
            self.assertTrue(self.ledger.snapshot().blocked)
            view.received()
        self.assertEqual(len(clicks), 1)
        self.assertEqual((view.confirmed, self.budget.confirmed), (1, 1))
        self.assertEqual(self.budget.remaining, 2)
        self.assertIsNone(view.pending)
        with self.assertRaisesRegex(RuntimeError, "已使用"):
            view.dispatch(lambda: clicks.append("again"))
        self.assertEqual(len(clicks), 1)

    def test_budget_detail_is_merged_with_call_detail(self):
        view = SingleClaimView(self.budget)
        view.dispatch(Mock(), kind="coffee", round=2, limit=99, attempt=99)
        view.received()
        record = self.ledger.snapshot().archives[0]
        self.assertEqual(record["detail"], {"source": "daily_idle", "run_id": "run-7",
                                           "round": 2, "limit": 3, "attempt": 1})
        self.assertEqual(record["group"], "coffee")
        self.assertEqual(record["kind"], "coffee")
        self.assertEqual(self.budget.detail, {"source": "daily_idle", "run_id": "run-7"})

    def test_new_view_is_refused_until_the_previous_claim_is_confirmed(self):
        view = SingleClaimView(self.budget)
        view.dispatch(Mock(), kind="coffee")
        with self.assertRaisesRegex(RuntimeError, "尚未确认"):
            SingleClaimView(self.budget)
        self.assertEqual(self.budget.remaining, 2)
        view.received()
        second = SingleClaimView(self.budget)
        self.assertEqual((second.remaining, second.confirmed), (1, 1))

    def test_view_refuses_without_quota_and_before_use(self):
        with self.assertRaisesRegex(RuntimeError, "尚未使用"):
            SingleClaimView(self.budget).received()
        budget = ClaimBudget("Coffee", 1, RuntimeError, self.ledger, group="coffee")
        view = SingleClaimView(budget)
        view.dispatch(Mock(), kind="coffee")
        view.received()
        with self.assertRaisesRegex(RuntimeError, "次数已用完"):
            SingleClaimView(budget)

    def test_coffee_engine_ends_after_one_claim_through_view(self):
        from src.coffee.engine import CoffeeEngine, _RunState

        session = Mock()
        engine = CoffeeEngine(session)
        view = SingleClaimView(self.budget)
        engine.claim_budget = view
        engine._save = Mock()
        engine._screen = Mock()
        state = _RunState(peak=False, fast=False, stage="play", target=2)
        engine._match = lambda _, key: float(key in ("claim", "cost"))
        engine._handle_daily_claim(state, lambda: 0)
        self.assertEqual(view.remaining, 0)
        self.assertTrue(self.ledger.snapshot().blocked)
        engine._match = lambda _, key: float(key in ("exit", "again"))
        self.assertTrue(engine._handle_daily_claim(state, lambda: 1))
        session.click.assert_called_once_with(1205, 990)
        self.assertFalse(self.ledger.snapshot().blocked)
        self.assertEqual((self.budget.remaining, self.budget.confirmed), (2, 1))
        self.assertEqual(self.ledger.snapshot().confirmed_count("coffee"), 1)
