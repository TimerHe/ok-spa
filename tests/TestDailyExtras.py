"""Offline fail-closed tests for the optional activity/mail modules."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import cv2
import numpy as np

from src.daily_extras import DailyExtrasRunner
from src.daily_extras_reader import DailyExtrasReader, mail_entry_point
from src.daily_rewards import RewardsError, RewardsReport
from src.tasks.AutoDailyTask import AutoDailyTask
from tests.TestDailyRewards import (FakeClock, FakeOcrTask, FakeSession, blank, got_large,
                                    menu, ocr_box, world)


def full_box(text, cx, cy, width=60, height=20):
    """OCR coordinates for a whole-frame ROI (scale 1, origin 0, 0)."""
    return ocr_box(text, cx, cy, width, height, x0=0, y0=0, scale=1)


# Real labels observed on the 1920x1080 城中大事 page, downscaled to 1280x720.
_ACTIVITY_STATE_POSITIONS = (
    (718, 384), (850, 383), (984, 383), (1116, 382),
    (694, 416), (716, 565), (850, 564), (1048, 563),
)
_ACTIVITY_STATE_LABELS = (
    "已领取", "已领取", "已领取", "待领取",
    "明日可领", "待签到", "待签到", "待签到",
)


def activity_boxes(states=None, extra=()):
    """Build OCR rows from the real activity page layout (1280x720 coords)."""
    labels = _ACTIVITY_STATE_LABELS if states is None else states
    boxes = [full_box("城中大事", 104, 42)]
    boxes += [full_box(text, x, y) for text, (x, y) in
              zip(labels, _ACTIVITY_STATE_POSITIONS)]
    boxes += list(extra)
    return boxes


_ASSETS = Path(__file__).resolve().parents[1] / "assets" / "daily"


def paste_mail_template(frame, filename, x, y):
    """Paste a template at its canonical 1920x1080 top-left into a 1280 frame."""
    raw = cv2.imread(str(_ASSETS / "templates" / filename), cv2.IMREAD_GRAYSCALE)
    w, h = round(raw.shape[1] * 1280 / 1920), round(raw.shape[0] * 720 / 1080)
    tile = cv2.resize(raw, (w, h), interpolation=cv2.INTER_AREA)
    left, top = round(x * 1280 / 1920), round(y * 720 / 1080)
    frame[top:top + h, left:left + w] = cv2.cvtColor(tile, cv2.COLOR_GRAY2BGR)


def mail_frame(state):
    """Synthetic mailbox using the real mailbox crops, without a game screenshot."""
    frame = np.full((720, 1280, 3), 255 if state == "ready" else 30, np.uint8)
    for filename, x, y in [
        ("sp_auto_mail_anchor_1920x1080_107_46.png", 107, 46),
        ("sp_auto_mail_footer_1920x1080_114_962.png", 114, 962),
    ]:
        paste_mail_template(frame, filename, x, y)
    if state == "ready":
        paste_mail_template(frame, "sp_auto_all_text_1920x1080_333_966.png", 333, 966)
    elif state in ("done", "single"):
        paste_mail_template(frame, "sp_auto_all_off_1920x1080_333_966.png", 333, 966)
        if state == "single":
            paste_mail_template(
                frame, "sp_auto_single_on_1920x1080_1658_968.png", 1658, 968)
    return frame


def mail_ready_point():
    return DailyExtrasReader().mail(mail_frame("ready")).point


class TestDailyExtrasReader(unittest.TestCase):
    def test_activity_reads_title_and_explicit_ready_labels_only(self):
        reader = DailyExtrasReader(task=FakeOcrTask(activity_boxes()))
        snap = reader.activity(blank())
        self.assertEqual(snap.kind, "ready")
        self.assertEqual(snap.ready_points, ((1116, 382),))
        # States are ordered by reading position and carry wording only, so
        # harmless OCR jitter in coordinates does not break frame agreement.
        self.assertEqual(snap.states, (
            "待领取", "已领取", "已领取", "已领取", "明日可领",
            "待签到", "待签到", "待签到",
        ))

        for states, kind in [
            (["已领取"] * 8, "done"),
            (["待签到"] * 8, "waiting"),
            (["已领取"] * 7 + ["待签到"], "waiting"),
            (["待领取"] * 2 + ["已领取"] * 6, "ready"),
            ([], "unknown"),
        ]:
            value = DailyExtrasReader(task=FakeOcrTask(activity_boxes(states))).activity(blank())
            self.assertEqual(value.kind, kind, states)
            if kind == "ready":
                self.assertEqual(len(value.ready_points), 2)
            else:
                self.assertEqual(value.ready_points, ())

        two = DailyExtrasReader(task=FakeOcrTask(activity_boxes(
            ["待领取", "待领取", "已领取", "已领取", "明日可领",
             "待签到", "待签到", "待签到"],
        ))).activity(blank())
        self.assertEqual(two.kind, "ready")
        self.assertEqual(two.ready_points, ((850, 383), (718, 384)))

    def test_activity_needs_the_page_title_in_the_header(self):
        default = activity_boxes()
        no_title = [box for box in default if box.name != "城中大事"]
        self.assertIsNone(DailyExtrasReader(task=FakeOcrTask(no_title)).activity(blank()))
        low_title = [box for box in default if box.name != "城中大事"]
        low_title.append(full_box("城中大事", 104, 230))
        self.assertIsNone(DailyExtrasReader(task=FakeOcrTask(low_title)).activity(blank()))
        for wrong in ("活动", "活动中心", "十四日推演"):
            wrong_title = [box for box in default if box.name != "城中大事"]
            wrong_title.append(full_box(wrong, 104, 42))
            self.assertIsNone(DailyExtrasReader(task=FakeOcrTask(wrong_title)).activity(blank()))

    def test_activity_states_outside_the_reward_grid_are_ignored(self):
        labels = ["已领取"] * 8
        boxes = activity_boxes(labels)
        boxes.append(full_box("待领取", 500, 300))
        boxes.append(full_box("待领取", 1200, 750))
        snap = DailyExtrasReader(task=FakeOcrTask(boxes)).activity(blank())
        self.assertEqual(snap.kind, "done")
        self.assertEqual(snap.ready_points, ())

    def test_activity_duplicate_ready_text_never_offers_a_click(self):
        boxes = activity_boxes(extra=[full_box("待领取", 1100, 382)])
        snap = DailyExtrasReader(task=FakeOcrTask(boxes)).activity(blank())
        self.assertEqual(snap.kind, "unknown")
        self.assertEqual(snap.ready_points, ())
        self.assertTrue(snap.states)

    def test_only_unambiguous_duplicate_done_labels_count_as_one_cell(self):
        for rows, kind, size in [
            ([("已领取", 850), ("已领取", 874)], "done", 1),
            ([("已签到", 875), ("已签到", 850)], "done", 2),
            ([("已领取", 850), ("已领取", 870), ("已领取", 890)], "unknown", 0),
            ([("已领取", 850), ("已签到", 850)], "unknown", 0),
            ([("已签到", 850), ("待领取", 851)], "unknown", 0),
            ([("待领取", 850), ("待领取", 880)], "unknown", 0),
        ]:
            with self.subTest(rows=rows):
                boxes = activity_boxes([], extra=[full_box(t, x, 382) for t, x in rows])
                snap = DailyExtrasReader(task=FakeOcrTask(boxes)).activity(blank())
                self.assertEqual(snap.kind, kind)
                self.assertEqual(snap.ready_points, ())
                if kind == "done":
                    self.assertEqual(len(snap.states), size)

    def test_mail_distinguishes_bright_ready_from_disabled_all_read_button(self):
        reader = DailyExtrasReader(task=FakeOcrTask([]))
        ready = reader.mail(mail_frame("ready"))
        self.assertEqual((ready.kind, ready.label), ("ready", "领取全部"))
        self.assertIsNotNone(ready.point)
        self.assertIn(ready.point[0], range(250, 260))
        self.assertIn(ready.point[1], range(650, 660))
        done = reader.mail(mail_frame("done"))
        self.assertEqual((done.kind, done.point), ("done", None))
        # OCR reads the grey claim-all label in both states; it is not used to
        # authorize a click.  Unknown/missing writes or a surviving bright row
        # control also fail closed.
        self.assertEqual(reader.mail(mail_frame("single")).kind, "unknown")
        self.assertEqual(reader.mail(mail_frame("missing")).kind, "unknown")
        self.assertIsNone(reader.mail(blank()))

    def test_menu_and_event_entry_require_a_unique_label_on_the_right_screen(self):
        boxes = [full_box("城中大事", 200, 400)]
        reader = DailyExtrasReader(task=FakeOcrTask(boxes))
        frame = menu()
        self.assertEqual(reader.menu_entry(frame, "activity"), (200, 400))
        self.assertIsNone(reader.menu_entry(world(), "activity"))
        duplicate = DailyExtrasReader(task=FakeOcrTask(boxes + [full_box("城中大事", 300, 430)]))
        self.assertIsNone(duplicate.menu_entry(frame, "activity"))
        self.assertIsNone(reader.menu_entry(frame, "unknown"))
        # The real Esc menu labels the activity hub 城中大事.  Generic 活动 /
        # 活动中心 / tab guesses are not accepted entry labels.
        for wrong_label in ("活动", "活动中心", "十四日推演", "开幕签到"):
            wrong = DailyExtrasReader(task=FakeOcrTask([full_box(wrong_label, 200, 400)]))
            self.assertIsNone(wrong.menu_entry(frame, "activity"))
        low = DailyExtrasReader(task=FakeOcrTask([full_box("城中大事", 200, 100)]))
        self.assertIsNone(low.menu_entry(frame, "activity"))

        envelope_menu = menu()
        paste_mail_template(envelope_menu, "../mail_entry_1920x1080.png", 1394, 311)
        self.assertEqual(reader.menu_entry(envelope_menu, "mail"), (942, 218))
        self.assertIsNone(reader.menu_entry(frame, "mail"))
        self.assertIsNone(reader.menu_entry(world(), "mail"))

    def test_mail_menu_shortcut_rejects_ambiguous_and_non_menu_matches(self):
        frame = menu()
        scores = np.full((1, 50), .1, dtype=np.float32)
        scores[0, [0, 1, 40]] = [.99, .50, .98]
        with patch("src.daily_extras_reader.cv2.matchTemplate", return_value=scores):
            self.assertIsNone(mail_entry_point(frame))
        self.assertIsNone(mail_entry_point(np.zeros((5, 5, 3), np.uint8)))


class StateOcr:
    def __init__(self, state):
        self.state = state

    def ocr(self, frame=None, threshold=None):
        return list(self.state["boxes"])


class TestDailyExtrasRunner(unittest.TestCase):
    def setUp(self):
        # Never touch the real pending-charge ledger: every runner test gets
        # its own throw-away ledger file.
        from src.pending_charges import PendingChargeLedger
        self._ledger_dir = tempfile.TemporaryDirectory()
        self.ledger = PendingChargeLedger(Path(self._ledger_dir.name) / "pending_charges.json")
        patcher = patch("src.daily_rewards.default_ledger", return_value=self.ledger)
        patcher.start()
        self.addCleanup(self._ledger_dir.cleanup)
        self.addCleanup(patcher.stop)

    def full_harness(self):
        st = {"screen": "world", "boxes": [], "return_after_got": None}
        ocr = StateOcr(st)
        pages = blank()
        receipt = got_large()
        envelope_menu = menu()
        paste_mail_template(envelope_menu, "../mail_entry_1920x1080.png", 1394, 311)
        ready_point = mail_ready_point()
        # Build callbacks before the session exists; they receive it as ``s``.
        def show(s, screen):
            st["screen"] = screen
            if screen == "world":
                st["boxes"] = []
                s.frame = world()
            elif screen == "menu":
                st["boxes"] = [full_box("城中大事", 200, 400)]
                s.frame = envelope_menu
            elif screen == "got":
                st["boxes"] = []
                s.frame = receipt
            elif screen == "activity_ready":
                st["boxes"] = activity_boxes()
                s.frame = pages
            elif screen == "activity_done":
                st["boxes"] = activity_boxes(["已领取"] * 8)
                s.frame = pages
            elif screen == "mail_ready":
                st["boxes"] = []
                s.frame = mail_frame("ready")
            elif screen == "mail_done":
                st["boxes"] = []
                s.frame = mail_frame("done")

        def on_press(s, key):
            if key == "f1" and st["screen"] == "world":
                show(s, "activity_ready")
            elif key == "esc":
                show(s, "menu" if st["screen"] == "world" else "world")

        def on_click(s, x, y):
            if st["screen"] == "menu" and (x, y) == (200, 400):
                show(s, "activity_ready")
            elif st["screen"] == "menu" and (x, y) == (942, 218):
                show(s, "mail_ready")
            elif st["screen"] == "activity_ready" and (x, y) == (1116, 382):
                st["return_after_got"] = "activity_done"
                show(s, "got")
            elif st["screen"] == "mail_ready" and (x, y) == ready_point:
                st["return_after_got"] = "mail_done"
                show(s, "got")
            elif st["screen"] == "got" and (x, y) == (640, 661):
                show(s, st["return_after_got"])

        session = FakeSession(world(), on_click, on_press)
        show(session, "world")
        return session, ocr, st

    def slow_harness(self, ready_screen, delay=5.0):
        """Enter the chosen page after a long unrecognizable loading period."""
        st = {"screen": "world", "boxes": [], "loading_until": None, "ready": ready_screen}
        clock = FakeClock()
        ocr = StateOcr(st)
        pages = blank()
        receipt = got_large()
        envelope_menu = menu()
        paste_mail_template(envelope_menu, "../mail_entry_1920x1080.png", 1394, 311)
        ready_point = mail_ready_point()

        def show(s, screen):
            st["screen"] = screen
            if screen == "world":
                st["boxes"] = []
                s.frame = world()
            elif screen == "menu":
                st["boxes"] = [full_box("城中大事", 200, 400)]
                s.frame = envelope_menu
            elif screen == "got":
                st["boxes"] = []
                s.frame = receipt
            elif screen == "activity_ready":
                st["boxes"] = activity_boxes()
                s.frame = pages
            elif screen == "activity_done":
                st["boxes"] = activity_boxes(["已领取"] * 8)
                s.frame = pages
            elif screen == "mail_ready":
                st["boxes"] = []
                s.frame = mail_frame("ready")
            elif screen == "mail_done":
                st["boxes"] = []
                s.frame = mail_frame("done")

        def start_loading(s, target):
            st["screen"] = "loading"
            st["boxes"] = []
            s.frame = blank()  # Unrecognizable loading/transition frame.
            st["loading_until"] = clock() + delay
            st["return_after_got"] = target

        def on_press(s, key):
            if key == "f1" and st["screen"] == "world":
                start_loading(s, "activity_ready")
            elif key == "esc":
                show(s, "menu" if st["screen"] == "world" else "world")

        def on_click(s, x, y):
            if st["screen"] == "menu" and (x, y) == (200, 400):
                start_loading(s, "activity_ready")
            elif st["screen"] == "menu" and (x, y) == (942, 218):
                start_loading(s, "mail_ready")
            elif st["screen"] == "activity_ready" and (x, y) == (1116, 382):
                st["return_after_got"] = "activity_done"
                show(s, "got")
            elif st["screen"] == "mail_ready" and (x, y) == ready_point:
                st["return_after_got"] = "mail_done"
                show(s, "got")
            elif st["screen"] == "got" and (x, y) == (640, 661):
                show(s, st["return_after_got"])

        session = FakeSession(world(), on_click, on_press)
        session.sleep = clock.sleep

        def capture_after_loading():
            if (st["screen"] == "loading" and st["loading_until"] is not None
                    and clock() >= st["loading_until"]):
                show(session, st["ready"])
            return session.frame

        session.capture = capture_after_loading
        return session, ocr, st, clock

    def test_slow_activity_loading_is_waited_out_without_repeating_or_closing_it(self):
        session, ocr, st, clock = self.slow_harness("activity_ready")
        runner = DailyExtrasRunner(session, reader=DailyExtrasReader(task=ocr),
                                   stability_timeout=2.0, poll=.5, sections=["activity"],
                                   report_unselected=False, clock=clock,
                                   navigation_timeout=20.0)
        report = runner.run()
        self.assertEqual(report.outcome, "completed", report.reason)
        self.assertEqual(report.sections, {"activity": "claimed"})
        self.assertEqual(session.clicks, [(1116, 382), (640, 661)])
        self.assertEqual(session.clicks.count((1116, 382)), 1)
        self.assertEqual(session.keys.count("f1"), 1)
        self.assertEqual(session.keys[-1], "esc")
        self.assertGreaterEqual(clock(), 5.0)

    def test_slow_mail_loading_is_waited_out_without_repeating_or_closing_it(self):
        session, ocr, st, clock = self.slow_harness("mail_ready")
        runner = DailyExtrasRunner(session, reader=DailyExtrasReader(task=ocr),
                                   stability_timeout=2.0, poll=.5, sections=["mail"],
                                   report_unselected=False, clock=clock,
                                   navigation_timeout=20.0)
        report = runner.run()
        self.assertEqual(report.outcome, "completed", report.reason)
        self.assertEqual(report.sections, {"mail": "claimed"})
        self.assertEqual(session.clicks.count((942, 218)), 1)
        self.assertEqual(session.clicks, [(942, 218), mail_ready_point(), (640, 661)])
        self.assertEqual(session.keys, ["esc", "esc"])
        self.assertGreaterEqual(clock(), 5.0)

    def _play_activity(self, labels, *, ledger=None, sections=("activity",)):
        """Move only OCR labels in the normal activity and mail harness."""
        session, ocr, state = self.full_harness()
        clock = FakeClock()
        session.sleep = clock.sleep

        def capture():
            if state["screen"] == "activity_ready":
                rows = [full_box(text, x, 382) for text, x in labels(len(session.clicks))]
                state["boxes"] = activity_boxes([], extra=rows)
            if state["screen"] == "got" and state["return_after_got"] == "activity_done":
                # The existing harness shows a receipt for the card at (1116, 382).
                state["return_after_got"] = "activity_ready"
            return session.frame

        session.capture = capture
        runner = DailyExtrasRunner(session, reader=DailyExtrasReader(task=ocr),
                                   stability_timeout=1, poll=.25, clock=clock,
                                   sections=sections, ledger=ledger or self.ledger)
        return runner.run(), session.clicks

    def test_moving_activity_target_requires_two_stable_frames(self):
        from itertools import cycle

        positions = cycle((850, 875))
        report, clicks = self._play_activity(
            lambda n: [("已领取", 850)] if n else [("待领取", next(positions))])
        self.assertEqual(clicks, [])
        self.assertFalse(report.claim_confirmed)
        self.assertEqual(self.ledger.snapshot().pending, ())

    def test_duplicate_done_labels_do_not_block_or_invent_a_receipt(self):
        from itertools import cycle
        from src.pending_charges import PendingChargeLedger

        for offset in (24, 25):
            with self.subTest(offset=offset):
                duplicates = cycle((True, False))

                def labels(n):
                    old = [("已领取", 718), ("已领取", 720)]
                    if not n:
                        return old + [("待领取", 850)]
                    done = [("已签到", 850 + offset)]
                    if next(duplicates):
                        done.append(("已签到", 851))
                    return old + done

                ledger = PendingChargeLedger()
                report, clicks = self._play_activity(labels, ledger=ledger)
                self.assertEqual(clicks, [(850, 382)])
                self.assertEqual(report.claim_confirmed, offset == 24)
                self.assertEqual(len(ledger.snapshot().pending), int(offset == 25))

    def test_shifted_activity_target_is_not_a_receipt_and_mail_can_run_after_restart(self):
        from src.pending_charges import PendingChargeLedger

        def moved(n):
            return [("待领取", 875 if n else 850)]

        report, clicks = self._play_activity(moved)
        self.assertEqual(clicks, [(850, 382)])
        self.assertFalse(report.claim_confirmed)
        self.assertEqual(len(self.ledger.snapshot().pending), 1)
        self.assertEqual(self.ledger.snapshot().archives, ())

        reopened = PendingChargeLedger(self.ledger.path)
        report, clicks = self._play_activity(moved, ledger=reopened, sections=("activity", "mail"))
        self.assertEqual(report.sections, {"activity": "blocked", "mail": "claimed"})
        self.assertEqual(clicks, [(942, 218), mail_ready_point(), (640, 661)])
        self.assertEqual([p["kind"] for p in reopened.snapshot().pending], ["daily_activity"])

    def test_old_done_label_and_disappearing_activity_target_are_not_receipts(self):
        report, clicks = self._play_activity(
            lambda n: [("已领取", 718)] + ([] if n else [("待领取", 850)]))
        self.assertEqual(clicks, [(850, 382)])
        self.assertFalse(report.claim_confirmed)
        self.assertEqual(len(self.ledger.snapshot().pending), 1)

    def test_activity_claim_cannot_be_settled_by_a_waiting_label(self):
        report, clicks = self._play_activity(
            lambda n: [("待签到" if n else "待领取", 850)])
        self.assertEqual(clicks, [(850, 382)])
        self.assertFalse(report.claim_confirmed)
        self.assertEqual(len(self.ledger.snapshot().pending), 1)

    def test_activity_jitter_and_two_explicit_claims_without_overlays(self):
        pages = [
            [("待领取", 850), ("待领取", 984)],
            [("已领取", 874), ("待领取", 986)],
            [("已领取", 852), ("已签到", 985)],
        ]
        report, clicks = self._play_activity(lambda n: pages[n])
        self.assertEqual(report.sections["activity"], "claimed")
        self.assertEqual(clicks, [(850, 382), (986, 382)])
        self.assertEqual(self.ledger.snapshot().confirmed_count("daily_activity"), 2)

    def test_activity_receipt_does_not_replay_target_when_a_different_card_vanishes(self):
        from src.pending_charges import PendingChargeLedger

        def pages(n):
            if not n:
                return [("待领取", 1116), ("待领取", 1190)]
            return [("待领取" if n == 2 else "已领取", x)]

        for x in (1116, 1141):
            with self.subTest(x=x):
                ledger = PendingChargeLedger()
                report, clicks = self._play_activity(pages, ledger=ledger)
                self.assertEqual(clicks, [(1116, 382), (640, 661)])
                self.assertTrue(report.claim_confirmed)
                self.assertEqual(report.outcome, "partial")
                self.assertEqual(ledger.snapshot().confirmed_count("daily_activity"), 1)
                self.assertEqual(ledger.snapshot().pending, ())

    def test_activity_receipt_settles_before_dismissal_even_if_the_grid_closes(self):
        session, ocr, state = self.full_harness()
        on_click = session.on_click
        at_dismissal = []

        def close_activity(s, x, y):
            if state["screen"] == "got":
                at_dismissal.append(self.ledger.snapshot().confirmed_count("daily_activity"))
                state["return_after_got"] = "world"
            on_click(s, x, y)

        session.on_click = close_activity
        clock = FakeClock()
        session.sleep = clock.sleep
        report = DailyExtrasRunner(session, reader=DailyExtrasReader(task=ocr), clock=clock,
                                   sections=["activity"], ledger=self.ledger).run()
        self.assertEqual(at_dismissal, [1])
        self.assertEqual(session.clicks, [(1116, 382), (640, 661)])
        self.assertEqual(report.outcome, "completed")
        self.assertTrue(report.claim_confirmed)
        self.assertEqual(self.ledger.snapshot().pending, ())

    def test_activity_receipt_waits_for_updated_grid_before_another_claim(self):
        # A stale grid persists for two frames after the receipt is dismissed.
        stale = iter([True, True, False, False])

        def pages(n):
            if not n or (n == 2 and next(stale, False)):
                return [("待领取", 1116), ("待领取", 1190)]
            if n == 2:
                return [("已领取", 1116), ("待领取", 852)]
            return [("已领取", 1116), ("已领取", 852)]

        report, clicks = self._play_activity(pages)
        self.assertEqual(report.sections["activity"], "claimed")
        self.assertEqual(clicks, [(1116, 382), (640, 661), (852, 382)])
        self.assertEqual(self.ledger.snapshot().confirmed_count("daily_activity"), 2)

    def test_full_activity_and_mail_flow_claims_and_confirms_receipts(self):
        session, ocr, _ = self.full_harness()
        report = DailyExtrasRunner(session, reader=DailyExtrasReader(task=ocr),
                                   stability_timeout=.05, poll=.001,
                                   sections=["activity", "mail"]).run()
        self.assertEqual(report.outcome, "completed", report.reason)
        self.assertTrue(report.claim_confirmed)
        self.assertTrue(report.returned_home)
        self.assertEqual(report.sections, {"activity": "claimed", "mail": "claimed"})
        ready_point = mail_ready_point()
        self.assertEqual(session.clicks,
                         [(1116, 382), (640, 661), (942, 218), ready_point, (640, 661)])
        # The open-world hotkey opens the activity page without Escape.  After
        # the receipt, one Escape returns home; mail opens via the menu.
        self.assertEqual(session.keys, ["f1", "esc", "esc", "esc"])

    def test_activity_can_open_from_main_menu_when_world_has_no_hint(self):
        session, ocr, _ = self.full_harness()
        # Start from the Esc menu, then click 城中大事 once instead of a hotkey.
        session.press("esc")
        report = DailyExtrasRunner(session, reader=DailyExtrasReader(task=ocr),
                                   stability_timeout=.05, poll=.001,
                                   sections=["activity"], report_unselected=False).run()
        self.assertEqual(report.outcome, "completed", report.reason)
        self.assertEqual(report.sections, {"activity": "claimed"})
        self.assertEqual(session.clicks,
                         [(200, 400), (1116, 382), (640, 661)])
        self.assertNotIn("f1", session.keys)

    def test_failed_activity_does_not_stop_mail(self):
        session, ocr, _ = self.full_harness()
        # Begin with mail only so a failed activity probe never leaves an
        # ambiguous page that mail could mistake for its own.  We patch the
        # activity opener to fail before sending any input.
        runner = DailyExtrasRunner(session, reader=DailyExtrasReader(task=ocr),
                                   stability_timeout=.05, poll=.001,
                                   sections=["activity", "mail"])

        def fail_activity():
            raise RewardsError("activity page was not confirmed")

        runner._activity = fail_activity
        report = runner.run()
        self.assertEqual(report.outcome, "partial")
        self.assertTrue(report.claim_confirmed)
        self.assertEqual(report.sections, {"activity": "failed", "mail": "claimed"})
        self.assertIn("activity: activity page was not confirmed", report.reason)
        self.assertTrue(report.returned_home)

    def test_ambiguous_activity_menu_entry_stops_without_a_claim(self):
        state = {
            "screen": "menu",
            "boxes": [full_box("城中大事", 200, 400), full_box("城中大事", 300, 430)],
        }
        clock = FakeClock()
        session = FakeSession(menu())
        session.sleep = clock.sleep
        report = DailyExtrasRunner(session, reader=DailyExtrasReader(task=StateOcr(state)),
                                   stability_timeout=.05, poll=.001, sections=["activity"],
                                   clock=clock).run()
        self.assertEqual(report.outcome, "failed")
        self.assertFalse(report.claim_confirmed)
        self.assertIn("not unambiguous", report.reason)
        self.assertEqual(session.clicks, [])
        self.assertNotIn("f1", session.keys)
        self.assertTrue(all(key == "esc" for key in session.keys))

    def test_interrupted_claim_is_reported_stopped_without_a_receipt(self):
        session, ocr, st = self.full_harness()
        original_click = session.click

        def stop_after_claim(x, y):
            original_click(x, y)
            if x == 1116 and y == 382:
                session.stopped_flag = True

        session.click = stop_after_claim
        report = DailyExtrasRunner(session, reader=DailyExtrasReader(task=ocr),
                                   stability_timeout=.05, poll=.001, sections=["activity"],
                                   ).run()
        self.assertEqual(report.outcome, "stopped")
        self.assertFalse(report.claim_confirmed)
        self.assertEqual(report.sections.get("activity"), "stopped")
        self.assertEqual(session.clicks.count((1116, 382)), 1)


class TestDailyExtrasAggregation(unittest.TestCase):
    def make_task(self):
        task = AutoDailyTask(Mock(), None)
        task._enabled = True  # executor enables a task before run()
        task.config = dict(task.default_config)
        task.info_set = Mock()
        task.log_info = Mock()
        task.log_warning = Mock()
        task.sleep = Mock()
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)
        task._reports_dir = lambda: self.temp / "reports" / "daily"
        return task

    def saved_report(self):
        files = list((self.temp / "reports" / "daily").glob("*.json"))
        self.assertEqual(len(files), 1)
        import json
        return json.loads(files[0].read_text(encoding="utf-8"))

    def test_opt_in_defaults_false_validate_bool_and_independent_switches(self):
        task = self.make_task()
        for key in ("Claim Activity Rewards", "Claim Mail Rewards"):
            self.assertIs(task.default_config[key], False)
            self.assertIn(key, task.config_description)
            self.assertIsNone(task.validate_config(key, True))
            self.assertIsNotNone(task.validate_config(key, "yes"))
        task.config.update({"Claim Activity Rewards": True, "Claim Mail Rewards": True})
        self.assertEqual(task._extra_sections(), ["activity", "mail"])
        # The legacy master was migrated once.  After migration it is inert:
        # the individually visible switches alone decide what runs.
        task.config["Claim Daily Rewards"] = False
        self.assertEqual(task._extra_sections(), ["activity", "mail"])
        task.config["Claim Mail Rewards"] = False
        self.assertEqual(task._extra_sections(), ["activity"])
        task.config["Claim Daily Rewards"] = True

    def test_extras_run_after_rewards_and_aggregate_completion(self):
        task = self.make_task()
        task.config["Read Only (No Claim)"] = False
        task.config["Claim Mail Rewards"] = True
        from src.tasks.AutoDailyTask import ModuleResult

        def fake_estate():
            run = Mock()
            run.succeeded = True
            run.home = True
            run.confirmed = True
            run.notes = []
            run.outcome = "verified"
            run.report.return_value = "estate ok"
            task._report(run)
            return True

        rewards = RewardsReport(outcome="completed", returned_home=True, claim_confirmed=True,
                                sections={"roam": "nothing_ready", "pass": "nothing_ready",
                                          "plan": "nothing_ready"})
        extras = RewardsReport(outcome="completed", returned_home=True, claim_confirmed=True,
                               sections={"mail": "claimed"})
        with patch.object(AutoDailyTask.__mro__[1], "run", side_effect=lambda: fake_estate()), \
                patch("src.tasks.AutoDailyTask.DailyRewardsRunner") as rewards_runner, \
                patch("src.tasks.AutoDailyTask.DailyExtrasRunner") as extras_runner, \
                patch("src.tasks.AutoDailyTask.record_event"), \
                patch("src.tasks.AutoDailyTask.record_diagnostic"):
            rewards_runner.return_value.run.return_value = rewards
            extras_runner.return_value.run.return_value = extras
            self.assertTrue(task.run())
        self.assertEqual(rewards_runner.call_args.kwargs["sections"], ["roam", "pass", "plan"])
        self.assertEqual(extras_runner.call_args.kwargs["sections"], ["mail"])
        report = self.saved_report()
        self.assertEqual(report["status"], "completed")
        self.assertEqual([m["module"] for m in report["modules"]],
                         ["city_estate", "daily_rewards", "daily_extras"])
        self.assertEqual(report["modules"][2]["outcome"], "mail=claimed")

    def test_failed_rewards_do_not_skip_extras(self):
        task = self.make_task()
        task.config["Read Only (No Claim)"] = False
        task.config["Claim Activity Rewards"] = True
        from src.estate import EstateRun

        def fake_estate():
            run = EstateRun(0)
            run.outcome = "verified"
            run.home = True
            run.confirmed = True
            run.notes = []
            task._report(run)
            return run.succeeded

        failed = RewardsReport(
            outcome="failed", returned_home=True, claim_confirmed=False,
            sections={"roam": "failed", "pass": "failed", "plan": "failed"},
            reason="roam: Expected page was not confirmed; stopped without input.")
        extras = RewardsReport(outcome="completed", returned_home=True,
                               claim_confirmed=True, sections={"activity": "claimed"})
        with patch.object(AutoDailyTask.__mro__[1], "run", side_effect=lambda: fake_estate()), \
                patch("src.tasks.AutoDailyTask.DailyRewardsRunner") as rewards_runner, \
                patch("src.tasks.AutoDailyTask.DailyExtrasRunner") as extras_runner, \
                patch("src.tasks.AutoDailyTask.record_event"), \
                patch("src.tasks.AutoDailyTask.record_diagnostic"):
            rewards_runner.return_value.run.return_value = failed
            extras_runner.return_value.run.return_value = extras
            self.assertFalse(task.run())
        extras_runner.assert_called_once()
        self.assertEqual(extras_runner.call_args.kwargs["sections"], ["activity"])
        saved = self.saved_report()
        self.assertEqual(saved["status"], "failed")
        self.assertEqual([m["module"] for m in saved["modules"]],
                         ["city_estate", "daily_rewards", "daily_extras"])
        self.assertEqual([m["status"] for m in saved["modules"]],
                         ["completed", "failed", "completed"])
        self.assertEqual(saved["modules"][1]["steps"],
                         {"roam": "failed", "pass": "failed", "plan": "failed"})
        self.assertEqual(saved["modules"][2]["steps"], {"activity": "completed"})
        self.assertIn(
            "Step results: City Estate income=completed; Roam rewards=failed; "
            "Detective Pass rewards=failed; Stage Plan rewards=failed; "
            "Activity page claims=completed.",
            saved["message"],
        )
        self.assertNotIn("Skipped remaining daily steps", saved["message"])


if __name__ == "__main__":
    unittest.main()
