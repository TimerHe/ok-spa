"""Offline ledger tests for the P1-4 daily claims (roam / pass / plan / sign-in / mail).

Every test injects its own throw-away pending-charge ledger file: the default
ledger resolves to the user's real config folder and must never be touched.
"""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np

from src.daily_extras import DailyExtrasRunner
from src.daily_extras_reader import DailyExtrasReader
from src.daily_gifts import GIFT_GROUP
from src.daily_rewards import DailyRewardsRunner
from src.daily_rewards_reader import HEIGHT, WIDTH, load_templates
from src.pending_charges import PendingChargeError, PendingChargeLedger
from tests.TestDailyExtras import TestDailyExtrasRunner
from tests.TestDailyRewards import FakeOcrTask, FakeSession, ocr_box

_T = load_templates()


def blank():
    return np.zeros((HEIGHT, WIDTH, 3), np.uint8)


def put(img, key):
    t = _T.bank[key]
    x, y = (int(v) for v in _T.bank["xy_" + key])
    h, w = t.shape
    img[y:y + h, x:x + w] = t[:, :, None]


def world():
    img = blank()
    for key in ("mini_alt", "mini_tab", "mini_h"):
        put(img, key)
    return img


def roam():
    img = blank()
    for key in ("todo", "roam", "levels"):
        put(img, key)
    return img


def finished_roam():
    img = roam()
    put(img, "roam_claim")
    put(img, "roam_pts")
    return img


def got():
    img = blank()
    put(img, "got")
    put(img, "dismiss")
    return img


class _LedgerCase(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.path = Path(self._dir.name) / "pending_charges.json"
        self.ledger = PendingChargeLedger(self.path)
        patcher = patch("src.daily_rewards.default_ledger", return_value=self.ledger)
        patcher.start()
        self.addCleanup(patcher.stop)

    def park(self, kind, *, group=None):
        """Leave a dispatched (not yet verified) charge in the ledger."""
        record = self.ledger.begin(kind, task="AutoDailyTask",
                                   detail={"section": kind, "label": kind, "point": [1, 2]},
                                   group=group)
        self.assertTrue(self.ledger.mark_dispatched(record["id"]))
        return record


class TestDailyRewardsLedger(_LedgerCase):
    def _roam_session(self, *, intercept=None):
        frames = {"world": world(), "roam": finished_roam(), "got": got(), "after": roam()}

        def on_press(s, key):
            if key == "f2" and s.frame is frames["world"]:
                s.frame = frames["roam"]
            elif key == "esc":
                s.frame = frames["world"]

        def on_click(s, x, y):
            if intercept is not None:
                intercept(s, x, y)
            if s.frame is frames["roam"] and (x, y) == (1028, 244):
                s.frame = frames["got"]
            elif s.frame is frames["got"] and (x, y) == (640, 661):
                s.frame = frames["after"]

        task = FakeOcrTask([ocr_box("击败敌人", 420, 223), ocr_box("进度3/3", 420, 268)])
        return FakeSession(frames["world"], on_click, on_press, task=task), frames

    def _run_roam(self, session=None, ledger=None):
        session = session or self._roam_session()[0]
        runner = DailyRewardsRunner(session, stability_timeout=0.05, poll=0.001,
                                    sections=["roam"], report_unselected=False,
                                    ledger=ledger if ledger is not None else self.ledger)
        return runner.run(), session

    def test_roam_claim_is_on_disk_before_the_click_and_settled_on_receipt(self):
        observed = {}
        session, frames = self._roam_session()

        def intercept(s, x, y):
            if s.frame is frames["roam"] and (x, y) == (1028, 244):
                # A second ledger instance (another task/process) must already see
                # the dispatched record before the click leaves the process.
                fresh = PendingChargeLedger(self.path).snapshot()
                observed["pending"] = fresh.pending

        session.on_click, _ = self._with_intercept(session.on_click, intercept)
        report, _ = self._run_roam(session)
        self.assertEqual(report.outcome, "completed", report.reason)
        self.assertEqual(report.sections, {"roam": "rows_clicked"})
        self.assertTrue(report.claim_confirmed)
        self.assertEqual(len(observed["pending"]), 1)
        record = observed["pending"][0]
        self.assertEqual(record["kind"], "daily_roam")
        self.assertEqual(record["group"], "daily_roam")
        self.assertEqual(record["task"], "AutoDailyTask")
        self.assertEqual(record["phase"], "dispatched")
        self.assertEqual(record["detail"], {"section": "roam", "label": "task 击败敌人",
                                            "point": [1028, 244]})
        self.assertTrue(record["expected"]["evidence"])
        after = PendingChargeLedger(self.path).snapshot()
        self.assertEqual(after.pending, ())
        archived = after.archives[0]
        self.assertEqual(archived["id"], record["id"])
        self.assertEqual(archived["resolution"], "confirmed")

    @staticmethod
    def _with_intercept(first, extra):
        def both(s, x, y):
            extra(s, x, y)
            return first(s, x, y)
        return both, None

    def test_pending_roam_blocks_the_roam_section_without_any_input(self):
        record = self.park("daily_roam")
        report, session = self._run_roam()
        self.assertEqual(report.outcome, "blocked")
        self.assertEqual(report.sections, {"roam": "blocked"})
        self.assertFalse(report.claim_confirmed)
        self.assertEqual(session.clicks, [])
        self.assertEqual(session.keys, [])
        self.assertIn(record["id"], report.reason)
        self.assertEqual(len(self.ledger.snapshot().pending), 1)

    def test_pending_of_another_kind_does_not_block_roam(self):
        other = self.park("daily_pass")
        report, _ = self._run_roam()
        self.assertEqual(report.outcome, "completed", report.reason)
        snapshot = self.ledger.snapshot()
        self.assertEqual([r["id"] for r in snapshot.pending], [other["id"]])
        self.assertEqual([r["kind"] for r in snapshot.archives], ["daily_roam"])
        self.assertEqual(snapshot.archives[0]["resolution"], "confirmed")

    def test_pending_pass_and_plan_block_only_their_own_section(self):
        self.assertEqual(DailyRewardsRunner.CLAIM_KINDS,
                         {"roam": "daily_roam", "pass": "daily_pass", "plan": "daily_plan"})
        self.park("daily_pass")
        self.assertEqual(self.ledger.blocking_for("daily_plan"), ())
        for section in ("pass", "plan"):
            session = FakeSession(world())
            report = DailyRewardsRunner(session, stability_timeout=0.05, poll=0.001,
                                        sections=[section], report_unselected=False,
                                        ledger=self.ledger).run()
            if section == "pass":
                self.assertEqual(report.outcome, "blocked")
                self.assertEqual(report.sections, {"pass": "blocked"})
                self.assertEqual(session.clicks, [])
                self.assertEqual(session.keys, [])
        self.park("daily_plan")
        session = FakeSession(world())
        report = DailyRewardsRunner(session, stability_timeout=0.05, poll=0.001,
                                    sections=["plan"], report_unselected=False,
                                    ledger=self.ledger).run()
        self.assertEqual(report.outcome, "blocked")
        self.assertEqual(report.sections, {"plan": "blocked"})
        self.assertEqual(session.clicks, [])
        self.assertEqual(session.keys, [])

    def test_click_failure_leaves_the_record_pending_and_the_next_run_cannot_replay_it(self):
        session, frames = self._roam_session()

        def boom(s, x, y):
            if s.frame is frames["roam"] and (x, y) == (1028, 244):
                raise RuntimeError("input device lost")

        session.on_click = boom
        report, _ = self._run_roam(session)
        self.assertEqual(report.outcome, "failed")
        self.assertEqual(report.sections, {"roam": "failed"})
        self.assertFalse(report.claim_confirmed)
        self.assertIn("待核记录", "\n".join(report.notes))
        self.assertEqual(session.clicks, [(1028, 244)])
        pending = self.ledger.snapshot().pending
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["kind"], "daily_roam")
        self.assertEqual(pending[0]["phase"], "dispatched")
        self.assertEqual(self.ledger.snapshot().archives, ())

        second, second_session = self._run_roam()
        self.assertEqual(second.outcome, "blocked")
        self.assertEqual(second_session.clicks, [])
        self.assertEqual(second_session.keys, [])
        self.assertEqual(len(self.ledger.snapshot().pending), 1)

    def test_settle_failure_after_receipt_keeps_the_record_pending_and_stops(self):
        session, _ = self._roam_session()
        with patch.object(self.ledger, "settle", side_effect=PendingChargeError("disk full")):
            report, _ = self._run_roam(session)
        self.assertEqual(report.sections, {"roam": "failed"})
        self.assertTrue(report.claim_confirmed)
        self.assertEqual(report.outcome, "partial")
        self.assertIn("未能核销", report.reason)
        # The claim itself is clicked exactly once; the extra click is _home()
        # dismissing the receipt overlay during cleanup, not a replayed claim.
        self.assertEqual(session.clicks.count((1028, 244)), 1)
        pending = self.ledger.snapshot().pending
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["phase"], "dispatched")

        second, second_session = self._run_roam()
        self.assertEqual(second.outcome, "blocked")
        self.assertEqual(second_session.clicks, [])

    def test_dispatch_mark_failure_does_not_click_and_withdraws_the_prepared_record(self):
        session, _ = self._roam_session()
        with patch.object(self.ledger, "mark_dispatched", side_effect=OSError("disk full")):
            report, _ = self._run_roam(session)
        self.assertEqual(report.outcome, "failed")
        self.assertEqual(report.sections, {"roam": "failed"})
        self.assertIn("未点击", report.reason)
        self.assertEqual(session.clicks, [])
        snapshot = self.ledger.snapshot()
        self.assertEqual(snapshot.pending, ())
        self.assertEqual([r["resolution"] for r in snapshot.archives], ["withdrawn_before_send"])

    def test_corrupt_ledger_blocks_before_navigation(self):
        self.path.write_text("{not json", encoding="utf-8")
        session, _ = self._roam_session()
        report, _ = self._run_roam(session)
        self.assertTrue(self.ledger.snapshot().corrupt)
        self.assertEqual(report.outcome, "blocked")
        self.assertEqual(report.sections, {"roam": "blocked"})
        self.assertIn("损坏", report.reason)
        self.assertEqual(session.clicks, [])
        self.assertEqual(session.keys, [])


class TestDailyExtrasLedger(_LedgerCase):
    def _run_extras(self, sections, *, on_click=None):
        harness = TestDailyExtrasRunner("full_harness")
        session, ocr, st = harness.full_harness()
        if on_click is not None:
            session.on_click = on_click(session.on_click)
        runner = DailyExtrasRunner(session, reader=DailyExtrasReader(task=ocr),
                                   stability_timeout=0.05, poll=0.001,
                                   sections=sections, report_unselected=False,
                                   ledger=self.ledger)
        return runner.run(), session

    def test_signin_claim_goes_through_the_ledger_and_settles_on_receipt(self):
        report, session = self._run_extras(["signin"])
        self.assertEqual(report.outcome, "completed", report.reason)
        self.assertEqual(report.sections, {"signin": "claimed"})
        self.assertEqual(session.clicks.count((430, 560)), 1)
        snapshot = self.ledger.snapshot()
        self.assertEqual(snapshot.pending, ())
        self.assertEqual(len(snapshot.archives), 1)
        archived = snapshot.archives[0]
        self.assertEqual(archived["kind"], "daily_signin")
        self.assertEqual(archived["group"], "daily_signin")
        self.assertEqual(archived["task"], "AutoDailyTask")
        self.assertEqual(archived["resolution"], "confirmed")
        self.assertEqual(archived["detail"]["label"], "开幕签到 daily reward")

    def test_mail_claim_goes_through_the_ledger_and_settles_on_receipt(self):
        report, session = self._run_extras(["mail"])
        self.assertEqual(report.outcome, "completed", report.reason)
        self.assertEqual(report.sections, {"mail": "claimed"})
        archived = self.ledger.snapshot().archives[0]
        self.assertEqual(archived["kind"], "daily_mail")
        self.assertEqual(archived["group"], "daily_mail")
        self.assertEqual(archived["resolution"], "confirmed")

    def test_pending_signin_blocks_signin_but_not_mail(self):
        record = self.park("daily_signin")
        report, session = self._run_extras(["signin"])
        self.assertEqual(report.outcome, "blocked")
        self.assertEqual(report.sections, {"signin": "blocked"})
        self.assertEqual(session.clicks, [])
        self.assertEqual(session.keys, [])
        self.assertIn(record["id"], report.reason)

        mail_report, _ = self._run_extras(["mail"])
        self.assertEqual(mail_report.outcome, "completed", mail_report.reason)
        snapshot = self.ledger.snapshot()
        self.assertEqual([r["id"] for r in snapshot.pending], [record["id"]])
        self.assertEqual([r["kind"] for r in snapshot.archives], ["daily_mail"])

    def test_pending_mail_blocks_mail_but_not_signin(self):
        self.park("daily_mail")
        report, session = self._run_extras(["mail"])
        self.assertEqual(report.outcome, "blocked")
        self.assertEqual(report.sections, {"mail": "blocked"})
        self.assertEqual(session.clicks, [])
        signin_report, _ = self._run_extras(["signin"])
        self.assertEqual(signin_report.outcome, "completed", signin_report.reason)

    def test_signin_click_failure_leaves_a_pending_record_and_the_next_run_blocks(self):
        def make_boom(original):
            def on_click(s, x, y):
                if (x, y) == (430, 560):
                    raise RuntimeError("input device lost")
                return original(s, x, y)
            return on_click

        report, session = self._run_extras(["signin"], on_click=make_boom)
        self.assertEqual(report.sections, {"signin": "failed"})
        self.assertFalse(report.claim_confirmed)
        pending = self.ledger.snapshot().pending
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["kind"], "daily_signin")
        self.assertEqual(pending[0]["phase"], "dispatched")
        self.assertIn("待核记录", "\n".join(report.notes))

        second, second_session = self._run_extras(["signin"])
        self.assertEqual(second.outcome, "blocked")
        self.assertEqual(second_session.clicks, [])
        self.assertEqual(len(self.ledger.snapshot().pending), 1)


class TestGiftGroupIsolation(_LedgerCase):
    def test_partner_gift_pending_blocks_only_the_gifts_group(self):
        record = self.park("partner_gift", group=GIFT_GROUP)
        snapshot = self.ledger.snapshot()
        self.assertEqual([r["id"] for r in snapshot.blocking_for(GIFT_GROUP)], [record["id"]])
        self.assertTrue(snapshot.blocked_for(GIFT_GROUP))
        for kind in ("daily_roam", "daily_pass", "daily_plan", "daily_signin", "daily_mail",
                     "coffee", "training", "red_vine"):
            self.assertEqual(snapshot.blocking_for(kind), (), kind)
            self.assertFalse(snapshot.blocked_for(kind), kind)

    def test_daily_pending_does_not_block_the_gifts_group(self):
        self.park("daily_roam")
        snapshot = self.ledger.snapshot()
        self.assertEqual(snapshot.blocking_for(GIFT_GROUP), ())
        self.assertFalse(snapshot.blocked_for(GIFT_GROUP))
        self.assertEqual([r["kind"] for r in snapshot.blocking_for("daily_roam")], ["daily_roam"])


class TestDailyReviewLabels(unittest.TestCase):
    def test_every_daily_kind_has_a_title_and_a_task_label(self):
        from src import pending_review_ui as ui

        expected = {
            "daily_roam": ("日常漫游领奖", "自动日常（城中漫游）"),
            "daily_pass": ("日常行令领奖", "自动日常（侦探行令）"),
            "daily_plan": ("日常阶段礼领奖", "自动日常（阶段计划）"),
            "daily_signin": ("日常开幕签到领奖", "自动日常（开幕签到）"),
            "daily_mail": ("日常邮件领取", "自动日常（邮件）"),
            "fourteen_day_forecast": ("日常十四日推演领奖", "自动日常（十四日推演）"),
        }
        known = set(DailyRewardsRunner.CLAIM_KINDS.values()) | set(DailyExtrasRunner.CLAIM_KINDS.values())
        self.assertEqual(known, set(expected))
        with patch("src.pending_review_ui._pick", side_effect=lambda zh, en: zh):
            for kind, (title_label, task_label) in expected.items():
                ledger = PendingChargeLedger()
                record = ledger.begin(kind, task="AutoDailyTask",
                                      detail={"section": kind, "label": "label", "point": [1, 2]},
                                      expected={"evidence": "evidence"})
                ledger.mark_dispatched(record["id"])
                record = ledger.snapshot().pending[0]
                self.assertIn(title_label, ui.pending_title(record))
                lines = "\n".join(ui.pending_lines(record))
                self.assertIn(task_label, lines)
                self.assertIn("已发送领取点击", lines)
        self.assertTrue(PendingChargeError)


if __name__ == "__main__":
    unittest.main()
