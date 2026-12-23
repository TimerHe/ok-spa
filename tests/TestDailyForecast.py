"""P1-2 十四日推演：默认关闭、账本先行、只点一次、无回执不核销、待核不重放。"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np

from src.daily_extras import DailyExtrasRunner
from src.daily_extras_reader import DailyExtrasReader, ForecastSnapshot
from src.daily_plan import (
    DAILY_STEPS, DEFAULT_PLAN_ORDER, ORDER_KEY, VERSION_KEY,
    enabled_steps, plan_order,
)
from src.daily_rewards import RewardsError, RewardsReport
from src.pending_charges import PendingChargeLedger, PendingChargeError
from src.tasks.AutoDailyTask import AutoDailyTask

FORECAST_KEY = "Claim Fourteen-day Forecast"
GROUP = "fourteen_day_forecast"
READY = ForecastSnapshot("ready", (500, 600), "待领取")
DONE = ForecastSnapshot("done", None, "已领取")


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class Session:
    def __init__(self, clock, on_click=None):
        self.clock = clock
        self.frame = np.zeros((1080, 1920, 3), np.uint8)
        self.clicks = []
        self.notes = []
        self.stopped_flag = False
        self.on_click = on_click

    def capture(self):
        return self.frame

    def click(self, x, y):
        self.clicks.append((int(x), int(y)))
        if self.on_click is not None:
            self.on_click(int(x), int(y))

    def press(self, key):
        pass

    def sleep(self, seconds):
        self.clock.sleep(seconds)

    def stopped(self):
        return self.stopped_flag

    def foreground(self):
        return True

    def log(self, text):
        self.notes.append(text)


class ReaderStub:
    def __init__(self, snap):
        self.snap = snap
        self.got = False

    def forecast(self, image):
        return self.snap

    def scene(self, image):
        return "got" if self.got else "world"

    def world(self, gray_image):
        return True


class ForecastCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "pending_charges.json")
        self.ledger = PendingChargeLedger(self.path)
        self.clock = Clock()
        self.reader = ReaderStub(READY)
        self.session = Session(self.clock)
        self.opened = []

    def make_runner(self, ledger=None):
        runner = DailyExtrasRunner(
            self.session, reader=self.reader,
            stability_timeout=2.0, poll=.25, sections=["forecast"],
            report_unselected=False, clock=self.clock,
            ledger=ledger or self.ledger,
            navigation_timeout=1.0, unknown_grace=.2)
        # 页面导航与识别本身另有测试；这里只观察是否发出过输入。
        runner._open_extra = lambda kind: self.opened.append(kind)
        return runner

    def on_claim(self, x, y):
        if (x, y) == (500, 600):
            self.reader.got = True

    # ---- 正常路径 --------------------------------------------------
    def test_ready_claims_once_then_receipt_settles(self):
        self.session = Session(self.clock, on_click=self.on_claim)
        report = self.make_runner().run()
        self.assertEqual(report.outcome, "completed")
        self.assertEqual(report.sections, {"forecast": "claimed"})
        self.assertTrue(report.claim_confirmed)
        self.assertEqual(self.session.clicks, [(500, 600), (640, 661)])
        snap = self.ledger.snapshot()
        self.assertEqual(snap.pending, ())
        self.assertEqual(len(snap.archives), 1)
        self.assertEqual(snap.archives[0]["kind"], GROUP)
        self.assertEqual(snap.archives[0]["resolution"], "confirmed")

    def test_two_stable_done_frames_settle_without_overlay(self):
        def done(x, y):
            if (x, y) == (500, 600):
                self.reader.snap = DONE
        self.session = Session(self.clock, on_click=done)
        report = self.make_runner().run()
        self.assertEqual(report.outcome, "completed")
        self.assertEqual(report.sections, {"forecast": "claimed"})
        self.assertEqual(self.session.clicks, [(500, 600)])
        self.assertEqual(self.ledger.snapshot().pending, ())
        self.assertEqual(self.ledger.snapshot().archives[0]["resolution"], "confirmed")

    def test_already_claimed_needs_no_click_or_ledger_record(self):
        self.reader.snap = DONE
        report = self.make_runner().run()
        self.assertEqual(report.outcome, "completed")
        self.assertEqual(report.sections, {"forecast": "already_done"})
        self.assertEqual(self.session.clicks, [])
        snap = self.ledger.snapshot()
        self.assertEqual(snap.pending, ())
        self.assertEqual(snap.archives, ())

    # ---- 歧义/未知页面：不点击 -------------------------------------
    def test_unknown_page_never_clicks_and_creates_no_record(self):
        self.reader.snap = None
        report = self.make_runner().run()
        self.assertEqual(report.outcome, "failed")
        self.assertEqual(report.sections, {"forecast": "failed"})
        self.assertEqual(self.session.clicks, [])
        snap = self.ledger.snapshot()
        self.assertEqual(snap.pending, ())
        self.assertEqual(snap.archives, ())
        self.assertEqual(self.opened, ["forecast"])

    def test_ready_without_a_click_target_is_not_clicked(self):
        self.reader.snap = ForecastSnapshot("ready", None, "领取")
        report = self.make_runner().run()
        self.assertEqual(report.outcome, "failed")
        self.assertEqual(self.session.clicks, [])
        self.assertEqual(self.ledger.snapshot().pending, ())
        self.assertIn("点击前已变化", report.reasons["forecast"])
        self.assertIn("未登记待核记录", report.reasons["forecast"])

    # ---- 待核记录生命周期 -----------------------------------------
    def test_click_failure_keeps_pending_and_never_replays(self):
        def boom(x, y):
            raise RuntimeError("boom")
        self.session = Session(self.clock, on_click=lambda x, y: boom(x, y) if (x, y) == (500, 600) else self.on_claim(x, y))
        report = self.make_runner().run()
        self.assertEqual(report.outcome, "failed")
        self.assertEqual(report.sections, {"forecast": "failed"})
        self.assertIn("保持待核", report.reasons["forecast"])
        records = self.ledger.snapshot().pending
        self.assertEqual(len(records), 1)
        record = records[0]
        self.assertEqual(record["kind"], GROUP)
        self.assertEqual(record["group"], GROUP)
        self.assertEqual(record["phase"], "dispatched")
        self.assertEqual(record["detail"]["section"], "forecast")
        self.assertEqual(record["detail"]["point"], [500, 600])
        self.assertEqual(record["detail"]["label"], "待领取")
        self.assertIn("evidence", record["expected"])
        self.assertEqual(self.ledger.snapshot().archives, ())
        self.assertEqual(self.session.clicks, [(500, 600)])
        # 第二次运行：同组待核在预检就阻断，既不打开/点击，也不新增记录。
        again = self.make_runner().run()
        self.assertEqual(again.outcome, "blocked")
        self.assertEqual(again.sections, {"forecast": "blocked"})
        self.assertIn(record["id"], again.reasons["forecast"])
        self.assertEqual(self.session.clicks, [(500, 600)])
        self.assertEqual(len(self.ledger.snapshot().pending), 1)
        self.assertEqual(self.opened, ["forecast"])

    def test_no_receipt_no_settle_and_no_second_click(self):
        report = self.make_runner().run()
        self.assertEqual(report.outcome, "failed")
        self.assertIn("未确认", report.reasons["forecast"])
        self.assertEqual(self.session.clicks, [(500, 600)])
        snap = self.ledger.snapshot()
        self.assertEqual(len(snap.pending), 1)
        self.assertEqual(snap.pending[0]["phase"], "dispatched")
        self.assertEqual(snap.archives, ())
        self.assertFalse(report.claim_confirmed)
        self.assertIn(snap.pending[0]["id"], report.reasons["forecast"])

    def test_mark_dispatched_failure_withdraws_and_sends_nothing(self):
        with patch.object(self.ledger, "mark_dispatched", side_effect=OSError("disk")):
            report = self.make_runner().run()
        self.assertEqual(report.sections, {"forecast": "failed"})
        self.assertEqual(self.session.clicks, [])
        snap = self.ledger.snapshot()
        self.assertEqual(snap.pending, ())
        self.assertEqual(len(snap.archives), 1)
        self.assertEqual(snap.archives[0]["resolution"], "withdrawn_before_send")
        self.assertFalse(snap.blocked_for(GROUP))

    def test_mark_dispatched_failure_with_failed_withdraw_keeps_blocking(self):
        with patch.object(self.ledger, "mark_dispatched", side_effect=OSError("disk")), \
                patch.object(self.ledger, "withdraw", return_value=False):
            report = self.make_runner().run()
        self.assertEqual(report.sections, {"forecast": "failed"})
        self.assertEqual(self.session.clicks, [])
        snap = self.ledger.snapshot()
        self.assertEqual(len(snap.pending), 1)
        self.assertIn(snap.pending[0]["id"], report.reasons["forecast"])
        self.assertTrue(snap.blocked_for(GROUP))

    def test_same_group_pending_blocks_at_preflight_before_navigation(self):
        record = self.ledger.begin(GROUP, task="AutoDailyTask")
        self.assertTrue(self.ledger.mark_dispatched(record["id"]))
        report = self.make_runner().run()
        self.assertEqual(report.outcome, "blocked")
        self.assertEqual(report.sections, {"forecast": "blocked"})
        self.assertIn(record["id"], report.reasons["forecast"])
        self.assertEqual(self.opened, [])
        self.assertEqual(self.session.clicks, [])
        self.assertEqual(len(self.ledger.snapshot().pending), 1)

    def test_foreign_group_pending_does_not_block_forecast(self):
        self.session = Session(self.clock, on_click=self.on_claim)
        foreign = self.ledger.begin("daily_mail", task="AutoDailyTask")
        self.assertTrue(self.ledger.mark_dispatched(foreign["id"]))
        self.assertFalse(self.ledger.blocked_for(GROUP))
        report = self.make_runner().run()
        self.assertEqual(report.outcome, "completed")
        self.assertEqual(report.sections, {"forecast": "claimed"})
        snap = self.ledger.snapshot()
        self.assertEqual([r["id"] for r in snap.pending], [foreign["id"]])
        self.assertEqual([r["kind"] for r in snap.archives], [GROUP])

    def test_corrupt_ledger_blocks_without_click(self):
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write("{not json")
        ledger = PendingChargeLedger(self.path)
        report = self.make_runner(ledger).run()
        self.assertEqual(report.outcome, "blocked")
        self.assertEqual(report.sections, {"forecast": "blocked"})
        self.assertEqual(self.opened, [])
        self.assertEqual(self.session.clicks, [])

    def test_settle_failure_keeps_pending_and_reports(self):
        self.session = Session(self.clock, on_click=self.on_claim)
        with patch.object(self.ledger, "settle", return_value=False):
            report = self.make_runner().run()
        self.assertEqual(report.sections, {"forecast": "failed"})
        self.assertIn("未能核销", report.reasons["forecast"])
        snap = self.ledger.snapshot()
        self.assertEqual(len(snap.pending), 1)
        self.assertEqual(snap.archives, ())
        self.assertTrue(report.claim_confirmed)
        self.assertEqual(report.outcome, "partial")

    def test_stopped_before_claim_sends_nothing(self):
        self.session.stopped_flag = True
        report = self.make_runner().run()
        self.assertEqual(report.outcome, "stopped")
        self.assertEqual(report.sections, {"forecast": "stopped"})
        self.assertEqual(self.session.clicks, [])
        self.assertEqual(self.ledger.snapshot().pending, ())

    def test_begin_failure_before_dispatch_sends_nothing(self):
        with patch.object(self.ledger, "begin", side_effect=PendingChargeError("disk")):
            report = self.make_runner().run()
        self.assertEqual(report.sections, {"forecast": "failed"})
        self.assertEqual(self.session.clicks, [])
        self.assertEqual(self.ledger.snapshot().pending, ())


class ForecastWiring(unittest.TestCase):
    def test_shipped_reader_never_recognizes_forecast_page(self):
        reader = DailyExtrasReader()
        image = np.zeros((1080, 1920, 3), np.uint8)
        self.assertIsNone(reader.forecast(image))
        self.assertIsNone(reader.menu_entry(image, "forecast"))

    def test_step_is_optional_and_off_by_default(self):
        step = next(s for s in DAILY_STEPS if s.id == "forecast")
        self.assertEqual(step.config_key, FORECAST_KEY)
        self.assertEqual(step.group, "extras")
        self.assertFalse(step.default_enabled)
        self.assertIn("forecast", DEFAULT_PLAN_ORDER)
        self.assertIs(AutoDailyTask(Mock(), None).default_config[FORECAST_KEY], False)
        config = {VERSION_KEY: 4, ORDER_KEY: list(DEFAULT_PLAN_ORDER), FORECAST_KEY: False}
        self.assertNotIn("forecast", [s.id for s in enabled_steps(config)])
        self.assertIn("forecast", plan_order(config))
        config[FORECAST_KEY] = True
        self.assertIn("forecast", [s.id for s in enabled_steps(config)])

    def make_task(self):
        task = AutoDailyTask(Mock(), None)
        task._enabled = True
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

    @staticmethod
    def fake_estate(task, sink):
        from src.estate import EstateRun

        run = EstateRun(0)
        run.outcome, run.home, run.confirmed, run.notes = "verified", True, True, []
        sink.append("estate")
        task._report(run)
        return True

    def test_enabled_forecast_step_reaches_extras_runner(self):
        task = self.make_task()
        task.config.update({
            VERSION_KEY: 4, ORDER_KEY: list(DEFAULT_PLAN_ORDER),
            "Run City Estate Income": False, "Read Only (No Claim)": False,
            "Claim Roam Rewards": False, "Claim Pass Rewards": False,
            "Claim Stage Plan Rewards": False,
            FORECAST_KEY: True,
        })
        report = RewardsReport(outcome="completed", returned_home=True,
                               claim_confirmed=True, sections={"forecast": "claimed"})
        with patch("src.tasks.AutoDailyTask.DailyExtrasRunner") as extras, \
                patch("src.tasks.AutoDailyTask.record_event"), \
                patch("src.tasks.AutoDailyTask.record_diagnostic"):
            extras.return_value.run.return_value = report
            self.assertTrue(task.run())
        self.assertEqual(extras.call_args.kwargs["sections"], ["forecast"])
        files = list(task._reports_dir().glob("*.json"))
        self.assertEqual(len(files), 1)
        saved = json.loads(files[0].read_text(encoding="utf-8"))
        self.assertEqual(saved["status"], "completed")
        self.assertIn("forecast=claimed", saved["message"])

    def test_forecast_off_by_default_is_never_invoked(self):
        task = self.make_task()
        task.config.update({
            VERSION_KEY: 1, "Read Only (No Claim)": False,
            "Claim Pass Rewards": False, "Claim Roam Rewards": False,
        })
        calls = []
        with patch.object(AutoDailyTask.__mro__[1], "run",
                          side_effect=lambda: self.fake_estate(task, calls)), \
                patch("src.tasks.AutoDailyTask.DailyRewardsRunner") as rewards, \
                patch("src.tasks.AutoDailyTask.DailyExtrasRunner") as extras, \
                patch("src.tasks.AutoDailyTask.record_event"), \
                patch("src.tasks.AutoDailyTask.record_diagnostic"):
            rewards.return_value.run.return_value = RewardsReport(
                outcome="completed", returned_home=True, claim_confirmed=True,
                sections={"plan": "claimed"})
            self.assertTrue(task.run())
        extras.assert_not_called()
        self.assertEqual(calls, ["estate"])
        files = list(task._reports_dir().glob("*.json"))
        self.assertEqual(len(files), 1)
        saved = json.loads(files[0].read_text(encoding="utf-8"))
        self.assertTrue(saved["success"])
        self.assertIn("Disabled daily steps:", saved["message"])
        self.assertIn("forecast", saved["message"])


if __name__ == "__main__":
    unittest.main()
