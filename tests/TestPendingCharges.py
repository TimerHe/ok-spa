"""Offline tests for the durable pending-charge ledger and its review UI.

No game input is sent: runner tests reuse the fake flow/session from
TestAutoTraining, and UI tests use the offscreen Qt platform.
"""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from src.daily import ModuleResult
from src.pending_charges import (LEDGER_VERSION, PendingChargeError,
                                 PendingChargeLedger, PendingSnapshot)
from src.tasks.AutoDailyTask import AutoDailyTask
from src.training import TrainingReport, TrainingRunner
from src.training_options import (SUPPORTED_CATEGORIES, TRAINING_DUNGEON_CATEGORY,
                                  dungeons_in)
from tests.TestAutoTraining import _FakeTrainingFlow
from tests.TestDailyRewards import FakeOcrTask, FakeSession, world


DETAIL = {
    "mode": "until_empty",
    "dungeon": "实战锻炼",
    "runs": 1,
    "points": 30,
    "doubled": False,
    "energy_before": 90,
    "energy_verified": 90,
}


def seed_pending(path: Path, records: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "version": LEDGER_VERSION,
        "next_id": len(records) + 1,
        "pending": records,
        "archives": [],
    }), encoding="utf-8")


def make_record(record_id: str = "charge-0001", **overrides) -> dict:
    record = {
        "id": record_id,
        "kind": "training",
        "task": "auto_training",
        "created_at": "2026-12-20T12:00:00+00:00",
        "created_ts": 1797768000.0,
        "phase": "dispatched",
        "dispatched_at": "2026-12-20T12:00:01+00:00",
        "detail": dict(DETAIL),
        "expected": {"runs": 1, "points": 30, "doubled": False},
    }
    record.update(overrides)
    return record


class _StrictFlow(_FakeTrainingFlow):
    """Model the real click order: authorize first, then send the click."""

    def confirm_claim(self, claim_view, *, on_verified=None):
        self._record("confirm", claim_view.page)
        if on_verified is not None:
            on_verified(claim_view)
        self._record("click", claim_view.page)
        if self.fail_confirm:
            raise RuntimeError("foreground rejected")


class _ObservingFlow(_StrictFlow):
    """Snapshot the ledger at the instant the claim is authorized."""

    def __init__(self, ledger: PendingChargeLedger, balances, **kwargs):
        super().__init__(balances, **kwargs)
        self.ledger = ledger
        self.seen_at_authorize: PendingSnapshot | None = None

    def confirm_claim(self, claim_view, *, on_verified=None):
        def observe(view):
            if on_verified is not None:
                on_verified(view)
            self.seen_at_authorize = self.ledger.snapshot()

        super().confirm_claim(claim_view, on_verified=observe)


class _FailingLedger(PendingChargeLedger):
    def begin(self, *args, **kwargs):
        raise PendingChargeError("disk full")


class TestPendingChargeLedger(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "recovery" / "pending_charges.json"

    def test_missing_file_is_clean_and_reading_does_not_create_it(self):
        ledger = PendingChargeLedger(self.path)
        snapshot = ledger.snapshot()
        self.assertFalse(snapshot.corrupt)
        self.assertFalse(snapshot.blocked)
        self.assertEqual(snapshot.pending, ())
        self.assertEqual(snapshot.archives, ())
        self.assertFalse(self.path.exists())

    def test_begin_persists_before_a_new_instance_reads_it(self):
        ledger = PendingChargeLedger(self.path)
        record = ledger.begin(
            "training", task="auto_training", detail=DETAIL,
            expected={"runs": 1, "points": 30, "doubled": False}, now=100.0)
        self.assertEqual(record["id"], "charge-0001")
        self.assertEqual(record["phase"], "prepared")
        self.assertEqual(record["created_ts"], 100.0)
        self.assertTrue(self.path.exists())

        other = PendingChargeLedger(self.path)
        snapshot = other.snapshot()
        self.assertEqual(len(snapshot.pending), 1)
        self.assertEqual(snapshot.pending[0]["id"], "charge-0001")
        self.assertEqual(snapshot.pending[0]["detail"]["dungeon"], "实战锻炼")
        self.assertTrue(snapshot.blocked)

    def test_second_begin_in_same_group_is_refused_until_the_first_is_cleared(self):
        ledger = PendingChargeLedger(self.path)
        first = ledger.begin("training", detail=DETAIL)
        with self.assertRaises(PendingChargeError):
            ledger.begin("training")
        # Same kind, or an explicit group equal to the pending one, is refused.
        with self.assertRaises(PendingChargeError):
            ledger.begin("other", group="training")
        self.assertEqual(len(ledger.snapshot().pending), 1)
        # A different risk group is an independent charge: it is allowed.
        other = ledger.begin("daily_roam", detail={"section": "roam"})
        self.assertEqual(other["group"], "daily_roam")
        self.assertEqual([r["id"] for r in ledger.snapshot().pending], [first["id"], other["id"]])

    def test_begin_is_grouped_by_scope_not_globally(self):
        ledger = PendingChargeLedger(self.path)
        self.assertEqual(ledger.begin("coffee")["group"], "coffee")
        self.assertEqual(ledger.begin("daily_plan", group="daily")["group"], "daily")
        self.assertEqual(ledger.begin("red_vine", group="  redvine  ")["group"], "redvine")
        snapshot = ledger.snapshot()
        self.assertEqual([r["kind"] for r in snapshot.pending], ["coffee", "daily_plan", "red_vine"])
        self.assertTrue(snapshot.blocked)
        # daily_plan belongs to the caller-chosen "daily" group.
        self.assertEqual([r["id"] for r in snapshot.blocking_for("daily")], ["charge-0002"])
        self.assertEqual([r["id"] for r in snapshot.blocking_for("coffee")], ["charge-0001"])
        self.assertTrue(snapshot.blocked_for("coffee"))
        self.assertFalse(snapshot.blocked_for("partner_gifts"))
        self.assertEqual(snapshot.blocking_for("partner_gifts"), ())
        self.assertTrue(ledger.blocked_for("daily"))
        self.assertEqual([r["id"] for r in ledger.blocking_for("  daily  ")], ["charge-0002"])

    def test_blank_group_is_rejected(self):
        ledger = PendingChargeLedger(self.path)
        with self.assertRaises(ValueError):
            ledger.begin("coffee", group="   ")
        with self.assertRaises(ValueError):
            ledger.snapshot().blocking_for("")
        self.assertFalse(self.path.exists())

    def test_legacy_record_without_group_blocks_every_group(self):
        legacy = make_record("charge-0001")
        seed_pending(self.path, [legacy])
        snapshot = PendingChargeLedger(self.path).snapshot()
        self.assertFalse(snapshot.corrupt)
        self.assertEqual([r["id"] for r in snapshot.blocking_for("coffee")], ["charge-0001"])
        self.assertEqual([r["id"] for r in snapshot.blocking_for("daily_roam")], ["charge-0001"])
        self.assertTrue(snapshot.blocked_for("partner_gifts"))
        with self.assertRaises(PendingChargeError):
            PendingChargeLedger(self.path).begin("coffee")
        # A record whose stored group is blank makes the file corrupt.
        bad = make_record("charge-0001")
        bad["group"] = "   "
        seed_pending(self.path, [bad])
        corrupt = PendingChargeLedger(self.path).snapshot()
        self.assertTrue(corrupt.corrupt)

    def test_corrupt_ledger_blocks_every_group(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text("{broken", encoding="utf-8")
        snapshot = PendingChargeLedger(self.path).snapshot()
        self.assertTrue(snapshot.blocked_for("coffee"))
        self.assertEqual(snapshot.blocking_for("coffee"), ())
        with self.assertRaises(PendingChargeError):
            PendingChargeLedger(self.path).begin("daily_roam")

    def test_withdraw_only_removes_a_prepared_record(self):
        ledger = PendingChargeLedger(self.path)
        prepared = ledger.begin("daily_roam", detail={"section": "roam"})
        self.assertTrue(ledger.withdraw(prepared["id"], now=120.0))
        snapshot = PendingChargeLedger(self.path).snapshot()
        self.assertEqual(snapshot.pending, ())
        self.assertEqual(snapshot.archives[0]["resolution"], "withdrawn_before_send")
        self.assertFalse(ledger.withdraw(prepared["id"]))
        self.assertFalse(ledger.withdraw("charge-9999"))
        # Once the click may have been sent, only manual review can archive it.
        dispatched = ledger.begin("daily_roam", detail={"section": "roam"})
        self.assertTrue(ledger.mark_dispatched(dispatched["id"]))
        with self.assertRaises(PendingChargeError):
            ledger.withdraw(dispatched["id"])
        self.assertEqual([r["id"] for r in ledger.snapshot().pending], [dispatched["id"]])

    def test_blank_kind_is_rejected(self):
        ledger = PendingChargeLedger()
        with self.assertRaises(ValueError):
            ledger.begin("  ")

    def test_dispatch_then_settle_archives_the_original(self):
        ledger = PendingChargeLedger(self.path)
        record = ledger.begin("training", detail=DETAIL, now=100.0)
        self.assertTrue(ledger.mark_dispatched(record["id"], now=105.0))
        pending = PendingChargeLedger(self.path).snapshot().pending
        self.assertEqual(pending[0]["phase"], "dispatched")
        self.assertTrue(pending[0]["dispatched_at"])

        self.assertTrue(ledger.settle(record["id"], now=110.0))
        snapshot = PendingChargeLedger(self.path).snapshot()
        self.assertEqual(snapshot.pending, ())
        self.assertEqual(len(snapshot.archives), 1)
        archived = snapshot.archives[0]
        self.assertEqual(archived["id"], record["id"])
        self.assertEqual(archived["resolution"], "confirmed")
        self.assertEqual(archived["user_note"], "")
        self.assertEqual(archived["detail"], DETAIL)
        self.assertEqual(archived["archived_ts"], 110.0)
        self.assertFalse(ledger.settle(record["id"]))

    def test_manual_archive_clears_only_one_record_and_keeps_it(self):
        first = make_record("charge-0001")
        second = make_record("charge-0002", phase="prepared")
        seed_pending(self.path, [first, second])
        ledger = PendingChargeLedger(self.path)

        self.assertTrue(ledger.archive_manually("charge-0001", note="  已核对奖励  ", now=200.0))
        snapshot = PendingChargeLedger(self.path).snapshot()
        self.assertEqual([item["id"] for item in snapshot.pending], ["charge-0002"])
        self.assertTrue(snapshot.blocked)
        self.assertEqual(len(snapshot.archives), 1)
        archived = snapshot.archives[0]
        self.assertEqual(archived["resolution"], "archived_by_user")
        self.assertEqual(archived["user_note"], "已核对奖励")
        self.assertEqual(archived["detail"], DETAIL)
        self.assertEqual(archived["expected"], first["expected"])
        self.assertEqual(archived["phase"], "dispatched")
        self.assertEqual(archived["archived_ts"], 200.0)
        self.assertFalse(ledger.archive_manually("charge-0001"))
        self.assertFalse(ledger.archive_manually("missing"))

    def test_ledger_has_no_bulk_clear_or_delete_api(self):
        ledger = PendingChargeLedger(self.path)
        for name in ("clear", "clear_pending", "reset", "delete", "remove"):
            self.assertFalse(hasattr(ledger, name), name)

    def test_corrupt_file_is_preserved_once_and_blocks_every_write(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text("{broken", encoding="utf-8")
        ledger = PendingChargeLedger(self.path)

        snapshot = ledger.snapshot()
        self.assertTrue(snapshot.corrupt)
        self.assertTrue(snapshot.blocked)
        self.assertEqual(snapshot.pending, ())
        backup = self.path.with_name("pending_charges.corrupt.json")
        self.assertEqual(snapshot.backup, str(backup))
        self.assertEqual(backup.read_text(encoding="utf-8"), "{broken")
        self.assertEqual(self.path.read_text(encoding="utf-8"), "{broken")

        again = ledger.snapshot()
        self.assertEqual(again.backup, str(backup))
        self.assertEqual(len(list(self.path.parent.glob("*corrupt*"))), 1)
        self.assertEqual(self.path.read_text(encoding="utf-8"), "{broken")

        with self.assertRaises(PendingChargeError):
            ledger.begin("training")
        with self.assertRaises(PendingChargeError):
            ledger.mark_dispatched("charge-0001")
        with self.assertRaises(PendingChargeError):
            ledger.settle("charge-0001")
        with self.assertRaises(PendingChargeError):
            ledger.archive_manually("charge-0001")
        self.assertEqual(self.path.read_text(encoding="utf-8"), "{broken")

    def test_valid_json_with_unsupported_shape_is_corrupt(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({"version": 99, "pending": []}), encoding="utf-8")
        snapshot = PendingChargeLedger(self.path).snapshot()
        self.assertTrue(snapshot.corrupt)
        self.assertIn("格式", snapshot.error)

    def test_repairing_the_file_unblocks_without_deleting_history(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text("not json", encoding="utf-8")
        self.assertTrue(PendingChargeLedger(self.path).snapshot().corrupt)
        self.path.write_text(json.dumps({
            "version": LEDGER_VERSION, "next_id": 2,
            "pending": [],
            "archives": [make_record(resolution="confirmed", user_note="",
                                     archived_at="2026-12-20T12:00:02+00:00",
                                     archived_ts=1797768002.0)],
        }), encoding="utf-8")
        snapshot = PendingChargeLedger(self.path).snapshot()
        self.assertFalse(snapshot.corrupt)
        self.assertEqual(len(snapshot.archives), 1)

    def test_memory_ledger_works_without_touching_disk(self):
        ledger = PendingChargeLedger()
        record = ledger.begin("coffee")
        self.assertEqual(record["kind"], "coffee")
        self.assertEqual(len(ledger.snapshot().pending), 1)
        self.assertEqual(PendingChargeLedger().snapshot().pending, ())
        self.assertTrue(ledger.archive_manually(record["id"]))
        self.assertEqual(len(ledger.snapshot().archives), 1)


class TestTrainingWithPendingLedger(unittest.TestCase):
    def make_runner(self, flow, ledger, **kwargs):
        session = FakeSession(world(), task=FakeOcrTask([]))
        runner = TrainingRunner(
            session, dungeon="实战锻炼", mode="fixed", limit_runs=1,
            multiplier="1x", stability_timeout=.03, poll=.001,
            combat_timeout=12, journal=ledger, **kwargs)
        runner.flow = flow
        return runner, session

    def test_record_is_on_disk_before_the_claim_click(self):
        ledger = PendingChargeLedger()
        flow = _ObservingFlow(ledger, [90])
        runner, session = self.make_runner(flow, ledger)
        report = runner.run()

        self.assertEqual(report.outcome, "completed")
        self.assertIsNotNone(flow.seen_at_authorize)
        self.assertEqual(len(flow.seen_at_authorize.pending), 1)
        written = flow.seen_at_authorize.pending[0]
        self.assertEqual(written["phase"], "prepared")
        self.assertEqual(written["detail"]["dungeon"], "实战锻炼")
        self.assertEqual(written["detail"]["points"], 30)
        self.assertEqual(written["detail"]["energy_verified"], 90)
        self.assertIn(("click", "single"), flow.calls)
        snapshot = ledger.snapshot()
        self.assertEqual(snapshot.pending, ())
        self.assertEqual(len(snapshot.archives), 1)
        self.assertEqual(snapshot.archives[0]["resolution"], "confirmed")
        self.assertEqual(session.clicks, [])
        self.assertEqual(session.keys, [])

    def test_lost_receipt_blocks_next_run_until_manual_archive(self):
        ledger = PendingChargeLedger()
        first_flow = _FakeTrainingFlow([90], fail_wait=True)
        first, first_session = self.make_runner(first_flow, ledger)
        first_report = first.run()

        self.assertEqual(first_report.outcome, "failed")
        self.assertEqual(first_report.confirmed_runs, 0)
        snapshot = ledger.snapshot()
        self.assertEqual(len(snapshot.pending), 1)
        pending_id = snapshot.pending[0]["id"]
        self.assertEqual(snapshot.pending[0]["phase"], "dispatched")
        self.assertEqual(snapshot.archives, ())
        self.assertEqual(first_session.clicks, [])

        second_flow = _FakeTrainingFlow([90])
        second, second_session = self.make_runner(second_flow, ledger)
        second_report = second.run()
        self.assertEqual(second_report.outcome, "blocked")
        self.assertEqual(second_report.confirmed_runs, 0)
        self.assertEqual(second_flow.calls, [])
        self.assertEqual(second_session.clicks, [])
        self.assertEqual(second_session.keys, [])
        self.assertIn("待人工核对", second_report.reason)
        self.assertEqual(len(ledger.snapshot().pending), 1)

        self.assertTrue(ledger.archive_manually(pending_id, note="游戏内核对"))
        third_flow = _FakeTrainingFlow([90])
        third, _ = self.make_runner(third_flow, ledger)
        third_report = third.run()
        self.assertEqual(third_report.outcome, "completed")
        self.assertEqual(third_report.confirmed_runs, 1)
        snapshot = ledger.snapshot()
        self.assertEqual(snapshot.pending, ())
        self.assertEqual([item["resolution"] for item in snapshot.archives],
                         ["archived_by_user", "confirmed"])
        self.assertEqual(snapshot.archives[0]["user_note"], "游戏内核对")

    def test_click_error_after_authorization_stays_pending(self):
        ledger = PendingChargeLedger()
        flow = _StrictFlow([90], fail_confirm=True)
        runner, session = self.make_runner(flow, ledger)
        report = runner.run()
        self.assertEqual(report.outcome, "failed")
        snapshot = ledger.snapshot()
        self.assertEqual(len(snapshot.pending), 1)
        self.assertEqual(snapshot.pending[0]["phase"], "prepared")
        self.assertEqual(snapshot.archives, ())
        self.assertEqual(session.clicks, [])
        self.assertIn(("click", "single"), flow.calls)

    def test_begin_failure_stops_before_any_click(self):
        ledger = _FailingLedger()
        flow = _StrictFlow([90])
        runner, session = self.make_runner(flow, ledger)
        report = runner.run()
        self.assertEqual(report.outcome, "failed")
        self.assertIn("待核记录未能安全写入，未发送领取点击", report.reason)
        self.assertIn("disk full", report.reason)
        self.assertEqual(report.confirmed_runs, 0)
        self.assertEqual(session.clicks, [])
        self.assertEqual(session.keys, [])
        self.assertNotIn("click", [call[0] for call in flow.calls])

    def test_corrupt_ledger_blocks_before_navigation(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "pending_charges.json"
            path.write_text("not json", encoding="utf-8")
            ledger = PendingChargeLedger(path)
            flow = _FakeTrainingFlow([90])
            runner, session = self.make_runner(flow, ledger)
            report = runner.run()
        self.assertEqual(report.outcome, "blocked")
        self.assertEqual(flow.calls, [])
        self.assertEqual(session.clicks, [])
        self.assertIn("待核记录文件无法安全读取", report.reason)


class TestBlockedDailyResult(unittest.TestCase):
    def test_blocked_training_status_is_kept_by_the_daily_task(self):
        task = AutoDailyTask(Mock(), None)
        task._enabled = True
        task.config = dict(task.default_config)
        category = SUPPORTED_CATEGORIES[0]
        task.config[TRAINING_DUNGEON_CATEGORY] = category
        task.config[category] = dungeons_in(category)[0]
        reason = "存在 1 条待人工核对的扣费记录，已停止历练领取，未发送任何点击。"
        report = TrainingReport(outcome="blocked", mode="until_empty",
                                dungeon=dungeons_in(category)[0], reason=reason)
        runner = Mock()
        runner.run.return_value = report
        with patch("src.tasks.AutoDailyTask.TrainingRunner", return_value=runner), \
                patch("src.tasks.AutoDailyTask.TaskRewardsSession"):
            got_report, result = task._run_training()
        self.assertIs(got_report, report)
        self.assertIsInstance(result, ModuleResult)
        self.assertEqual(result.status, "blocked")
        self.assertFalse(result.success)
        self.assertEqual(result.outcome, "blocked")
        self.assertEqual(result.reasons, {"training": reason})


class TestPendingReviewUi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def make_pending(self, ledger: PendingChargeLedger, kind: str = "training") -> dict:
        return ledger.begin(kind, task="auto_training", detail=DETAIL)

    def test_dialog_lists_record_and_archives_only_after_confirmation(self):
        from PySide6.QtWidgets import QLabel
        from src.pending_review_ui import PendingReviewDialog

        ledger = PendingChargeLedger()
        record = self.make_pending(ledger)
        dialog = PendingReviewDialog(ledger=ledger, running_provider=lambda: False)
        self.addCleanup(dialog.deleteLater)
        button = dialog.archive_buttons[record["id"]]
        self.assertTrue(button.isEnabled())
        self.assertEqual(button.toolTip(), "")
        self.assertIn("归档", button.accessibleName())
        body = "\n".join(
            label.text() for label in dialog.findChildren(QLabel)
        )
        self.assertIn(record["id"], body)
        self.assertIn("实战锻炼", body)
        self.assertIn("90/240", body)

        with patch("src.pending_review_ui._confirm_dialog", return_value=False):
            dialog._on_archive(record["id"], "不应归档")
        self.assertEqual(len(ledger.snapshot().pending), 1)

        with patch("src.pending_review_ui._confirm_dialog", return_value=True) as confirm:
            dialog._on_archive(record["id"], "游戏内已核对")
        self.assertTrue(confirm.called)
        snapshot = ledger.snapshot()
        self.assertEqual(snapshot.pending, ())
        self.assertEqual(len(snapshot.archives), 1)
        self.assertEqual(snapshot.archives[0]["resolution"], "archived_by_user")
        self.assertEqual(snapshot.archives[0]["user_note"], "游戏内已核对")
        self.assertNotIn(record["id"], dialog.archive_buttons)
        self.assertIn("已归档", dialog.status_label.text())

    def test_dialog_locks_archive_while_a_task_is_running(self):
        from src.pending_review_ui import PendingReviewDialog

        ledger = PendingChargeLedger()
        record = self.make_pending(ledger, "coffee")
        dialog = PendingReviewDialog(ledger=ledger, running_provider=lambda: True)
        self.addCleanup(dialog.deleteLater)
        button = dialog.archive_buttons[record["id"]]
        self.assertFalse(button.isEnabled())
        self.assertEqual(button.toolTip(), "")
        with patch("src.pending_review_ui._confirm_dialog") as confirm:
            dialog._on_archive(record["id"], "ignored")
        confirm.assert_not_called()
        self.assertEqual(len(ledger.snapshot().pending), 1)

    def test_trigger_polling_does_not_lock_archive(self):
        from src.pending_review_ui import PendingReviewDialog, _executor_running

        trigger = SimpleNamespace(running=True)
        for current in (trigger, None):
            executor = SimpleNamespace(current_task=current, trigger_tasks=[trigger],
                                       onetime_tasks=[])
            with self.subTest(current=current), patch("ok.og.executor", executor):
                self.assertFalse(_executor_running())
        executor = SimpleNamespace(current_task=trigger, trigger_tasks=[trigger],
                                   onetime_tasks=[])
        with patch("ok.og.executor", executor):
            ledger = PendingChargeLedger()
            record = self.make_pending(ledger)
            dialog = PendingReviewDialog(ledger=ledger)
            self.addCleanup(dialog.deleteLater)
            button = dialog.archive_buttons[record["id"]]
            self.assertTrue(button.isEnabled())
            with patch("src.pending_review_ui._confirm_dialog", return_value=True):
                dialog._on_archive(record["id"], "游戏内已核对")
            self.assertEqual(ledger.snapshot().pending, ())

    def test_one_time_and_mcp_tasks_still_lock_archive(self):
        from src.pending_review_ui import _executor_running

        trigger = SimpleNamespace(running=True)
        onetime = SimpleNamespace(running=True)
        for executor in (
            SimpleNamespace(current_task=trigger, trigger_tasks=[trigger],
                            onetime_tasks=[onetime]),
            SimpleNamespace(current_task=SimpleNamespace(running=True),
                            trigger_tasks=[trigger], onetime_tasks=[]),
        ):
            with self.subTest(executor=executor), patch("ok.og.executor", executor):
                self.assertTrue(_executor_running())

    def test_missing_or_broken_executor_state_fails_closed(self):
        from src.pending_review_ui import _executor_running

        with patch("ok.og.executor", None):
            self.assertFalse(_executor_running())
        with patch("ok.og.executor", SimpleNamespace()):
            self.assertFalse(_executor_running())

        class BrokenExecutor:
            @property
            def trigger_tasks(self):
                raise RuntimeError("executor state unavailable")

        with patch("ok.og.executor", BrokenExecutor()):
            self.assertTrue(_executor_running())

    def test_dialog_shows_corrupt_ledger_without_archive_buttons(self):
        from PySide6.QtWidgets import QLabel
        from src.pending_review_ui import PendingReviewDialog

        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "pending_charges.json"
            path.write_text("{oops", encoding="utf-8")
            ledger = PendingChargeLedger(path)
            dialog = PendingReviewDialog(ledger=ledger, running_provider=lambda: False)
            self.addCleanup(dialog.deleteLater)
            self.assertEqual(dialog.archive_buttons, {})
            self.assertTrue(dialog.snapshot.corrupt)
            warning = dialog.findChild(QLabel, "pendingReviewCorrupt")
            self.assertIsNotNone(warning)
            self.assertIn("待核记录文件无法安全读取", warning.text())
            self.assertIn("pending_charges.corrupt.json", warning.text())

    def test_activity_panel_opens_ledger_and_refreshes_count(self):
        from src.task_settings_panel import create_task_settings_panel
        from src.tasks.AutoCardGameTask import AutoCardGameTask
        from src.tasks.AutoCoffeeTask import AutoCoffeeTask

        for cls in (AutoCoffeeTask, AutoCardGameTask):
            ledger = PendingChargeLedger()
            record = ledger.begin("coffee", task="Coffee", detail={"limit": 2, "attempt": 1})
            task = cls(Mock(), None)
            task.config = dict(task.default_config)
            with (patch("src.pending_charges.default_ledger", return_value=ledger),
                  patch("src.pending_review_ui.open_pending_review",
                        side_effect=lambda _: ledger.archive_manually(record["id"])) as review):
                panel = create_task_settings_panel(task)
                self.addCleanup(panel.deleteLater)
                self.assertIn("1", panel.pending_button.text())
                panel.pending_button.click()
                review.assert_called_once_with(panel)
                self.assertNotIn("1", panel.pending_button.text())

    def test_activity_charge_summaries_and_legacy_records(self):
        from src.pending_review_ui import charge_summary

        ledger = PendingChargeLedger()
        coffee = ledger.begin("coffee", detail={"limit": 3, "attempt": 2, "mode": "daily", "level": 7})
        for text in ("2/3", "7"):
            self.assertIn(text, charge_summary(coffee))
        legacy = {"kind": "activity_reward", "detail": {"peak": False, "fast": True, "level": 6}}
        self.assertIn("7", charge_summary(legacy))
        card = {"kind": "red_vine", "detail": {"balance": 25, "travel_passes": 5}}
        self.assertIn("25/300", charge_summary(card))

    def test_training_panel_shows_pending_count_and_refreshes(self):
        from src.daily_training_panel import DailyTrainingOptions

        ledger = PendingChargeLedger()
        options = DailyTrainingOptions({}, ledger=ledger)
        self.addCleanup(options.deleteLater)
        self.assertIn(options.pending_label.text(), ("没有待核记录。", "No pending records."))
        options.set_editing_enabled(False, "busy")

        record = self.make_pending(ledger)
        # An unchanged editing state is refreshed on every page tick.
        options.set_editing_enabled(False, "busy")
        self.assertIn("1", options.pending_label.text())
        self.assertIn("1", options.pending_button.text())
        self.assertEqual(options.pending_button.toolTip(), "")
        self.assertIn(options.pending_button.text(), options.pending_button.accessibleName())

        ledger.archive_manually(record["id"], note="ok")
        options.refresh_pending_status()
        self.assertIn(options.pending_label.text(), ("没有待核记录。", "No pending records."))
        self.assertEqual(options.pending_button.text(), "待核记录" if "没有" in options.pending_label.text() else "Pending records")
        self.assertEqual(options.pending_button.toolTip(), "")
        self.assertIn(options.pending_button.text(), options.pending_button.accessibleName())

    def test_training_panel_opens_review_dialog_with_its_ledger(self):
        from src.daily_training_panel import DailyTrainingOptions

        ledger = PendingChargeLedger()
        options = DailyTrainingOptions({}, ledger=ledger)
        self.addCleanup(options.deleteLater)
        with patch("src.daily_training_panel.PendingReviewDialog") as dialog_class:
            dialog = dialog_class.return_value
            options._open_pending_review()
        dialog_class.assert_called_once_with(options, ledger=ledger)
        dialog.records_changed.connect.assert_called_once_with(options.refresh_pending_status)
        dialog.exec.assert_called_once_with()


class TestConfirmedCount(unittest.TestCase):
    def test_only_settled_receipts_count_and_filters_apply(self):
        ledger = PendingChargeLedger()
        first = ledger.begin("coffee", task="AutoCoffeeTask", group="coffee", now=100.0)
        ledger.mark_dispatched(first["id"], now=101.0)
        ledger.settle(first["id"], now=102.0)
        second = ledger.begin("coffee", task="AutoCoffeeTask", group="coffee", now=110.0)
        ledger.mark_dispatched(second["id"], now=111.0)
        ledger.archive_manually(second["id"], note="checked in game", now=112.0)
        third = ledger.begin("coffee", task="AutoCoffeeTask", group="coffee", now=120.0)
        ledger.withdraw(third["id"], now=121.0)
        fourth = ledger.begin("red_vine", task="AutoCardGameTask", group="red_vine", now=130.0)
        ledger.mark_dispatched(fourth["id"], now=131.0)
        ledger.settle(fourth["id"], now=132.0)
        fifth = ledger.begin("coffee", task="AutoCoffeeTask", group="coffee", now=140.0)
        ledger.mark_dispatched(fifth["id"], now=141.0)
        ledger.settle(fifth["id"], now=142.0)

        snapshot = ledger.snapshot()
        self.assertEqual(snapshot.confirmed_count(), 3)
        self.assertEqual(snapshot.confirmed_count("coffee"), 2)
        self.assertEqual(snapshot.confirmed_count(kind="red_vine"), 1)
        self.assertEqual(snapshot.confirmed_count("coffee", since=142.0), 1)
        self.assertEqual(snapshot.confirmed_count("coffee", since=143.0), 0)
        self.assertEqual(snapshot.confirmed_count(since=135.0), 1)
        resolutions = sorted(record["resolution"] for record in snapshot.archives)
        self.assertEqual(resolutions, ["archived_by_user", "confirmed", "confirmed",
                                       "confirmed", "withdrawn_before_send"])

    def test_delta_between_two_reads_is_the_confirmed_claims_of_one_round(self):
        ledger = PendingChargeLedger()
        before = ledger.snapshot().confirmed_count("coffee")
        record = ledger.begin("coffee", task="AutoCoffeeTask", group="coffee")
        ledger.mark_dispatched(record["id"])
        ledger.settle(record["id"])
        self.assertEqual(ledger.snapshot().confirmed_count("coffee") - before, 1)


if __name__ == "__main__":
    unittest.main()
