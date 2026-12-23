"""Offline fail-closed tests for optional OCR daily sign-in/mail modules."""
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


def signin_boxes(states=None, actions=None):
    states = states or ["已领取", "待领取", "已领取", "已领取", "待签到", "已领取", "已领取"]
    actions = [(430, 560)] if actions is None else actions
    boxes = [full_box("开幕签到", 220, 120)]
    boxes += [full_box(text, 300 + i * 100, 600) for i, text in enumerate(states)]
    boxes += [full_box("领取", x, y) for x, y in actions]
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
    def test_signin_needs_seven_states_and_one_claim_per_ready_card(self):
        reader = DailyExtrasReader(task=FakeOcrTask(signin_boxes()))
        snap = reader.signin(blank())
        self.assertEqual(snap.kind, "ready")
        self.assertEqual(snap.point, (430, 560))  # action sits above the footer state
        self.assertEqual(snap.ready_x, 400)
        self.assertEqual(len(snap.states), 7)

        for states, actions, kind in [
            (["已领取"] * 7, [None], "done"),
            (["已领取"] * 6 + ["待签到"], [None], "waiting"),
            (["待领取"] * 2 + ["已领取"] * 5, [(430, 560)], "unknown"),
            (["已领取", "待领取"] + ["已领取"] * 5, [None], "unknown"),
            (["已领取"] * 6, [None], "unknown"),
        ]:
            if actions == [None]:
                actual = signin_boxes(states, actions=[])
                # Remove the default ready card so non-ready fixtures do not gain one.
                actual = [box for box in actual
                          if not (box.name == "待领取" and box.name not in states)]
            else:
                actual = signin_boxes(states, actions)
            value = DailyExtrasReader(task=FakeOcrTask(actual)).signin(blank())
            self.assertEqual(value.kind, kind)
            if kind == "ready":
                self.assertIsNotNone(value.point)
            else:
                self.assertIsNone(value.point)

    def test_signin_ambiguous_or_misaligned_action_never_offers_a_click(self):
        for actions in ([], [(500, 560)], [(430, 560), (400, 640)], [(430, 300)]):
            reader = DailyExtrasReader(task=FakeOcrTask(signin_boxes(actions=actions)))
            value = reader.signin(blank())
            self.assertEqual(value.kind, "unknown")
            self.assertIsNone(value.point)
        below = signin_boxes(actions=[(400, 650)])
        self.assertEqual(DailyExtrasReader(task=FakeOcrTask(below)).signin(blank()).point,
                         (400, 650))
        self.assertIsNone(DailyExtrasReader(task=FakeOcrTask([full_box("领取", 100, 100)]))
                          .signin(blank()))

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

    def test_menu_and_event_tab_require_a_unique_label_on_the_expected_screen(self):
        boxes = [full_box("城中大事", 200, 400)]
        reader = DailyExtrasReader(task=FakeOcrTask(boxes))
        frame = menu()
        self.assertEqual(reader.menu_entry(frame, "signin"), (200, 400))
        self.assertIsNone(reader.menu_entry(world(), "signin"))
        duplicate = DailyExtrasReader(task=FakeOcrTask(boxes + [full_box("城中大事", 300, 430)]))
        self.assertIsNone(duplicate.menu_entry(frame, "signin"))
        self.assertIsNone(reader.menu_entry(frame, "unknown"))
        # The old generic guesses could match a different menu entry and
        # never opened the real sign-in hub.
        for old_label in ("活动", "活动中心", "十四日推演"):
            old = DailyExtrasReader(task=FakeOcrTask([full_box(old_label, 200, 400)]))
            self.assertIsNone(old.menu_entry(frame, "signin"))

        envelope_menu = menu()
        paste_mail_template(envelope_menu, "../mail_entry_1920x1080.png", 1394, 311)
        self.assertEqual(reader.menu_entry(envelope_menu, "mail"), (942, 218))
        self.assertIsNone(reader.menu_entry(frame, "mail"))
        self.assertIsNone(reader.menu_entry(world(), "mail"))

        # The hub's parent-tab wording is not part of the task contract.
        entry = DailyExtrasReader(task=FakeOcrTask([full_box("开幕签到", 250, 230)]))
        self.assertEqual(entry.signin_tab(blank()), (250, 230))
        outside = DailyExtrasReader(task=FakeOcrTask([full_box("开幕签到", 250, 700)]))
        self.assertIsNone(outside.signin_tab(blank()))
        doubled = DailyExtrasReader(task=FakeOcrTask([
            full_box("城中大事", 150, 200), full_box("开幕签到", 250, 230),
            full_box("开幕签到", 350, 230),
        ]))
        self.assertIsNone(doubled.signin_tab(blank()))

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
            elif screen == "signin_ready":
                st["boxes"] = signin_boxes()
                s.frame = pages
            elif screen == "signin_done":
                st["boxes"] = signin_boxes(["已领取"] * 7, actions=[])
                s.frame = pages
            elif screen == "mail_ready":
                st["boxes"] = []
                s.frame = mail_frame("ready")
            elif screen == "mail_done":
                st["boxes"] = []
                s.frame = mail_frame("done")

        def on_press(s, key):
            if key != "esc":
                return
            if st["screen"] == "world":
                show(s, "menu")
            else:
                show(s, "world")

        def on_click(s, x, y):
            if st["screen"] == "menu" and (x, y) == (200, 400):
                show(s, "signin_ready")
            elif st["screen"] == "menu" and (x, y) == (942, 218):
                show(s, "mail_ready")
            elif st["screen"] == "signin_ready" and (x, y) == (430, 560):
                st["return_after_got"] = "signin_done"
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
            elif screen == "signin_ready":
                st["boxes"] = signin_boxes()
                s.frame = pages
            elif screen == "signin_done":
                st["boxes"] = signin_boxes(["已领取"] * 7, actions=[])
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
            if key == "esc":
                show(s, "menu" if st["screen"] == "world" else "world")

        def on_click(s, x, y):
            if st["screen"] == "menu" and (x, y) == (200, 400):
                start_loading(s, "signin_ready")
            elif st["screen"] == "menu" and (x, y) == (942, 218):
                start_loading(s, "mail_ready")
            elif st["screen"] == "signin_ready" and (x, y) == (430, 560):
                st["return_after_got"] = "signin_done"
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

    def test_slow_signin_loading_is_waited_out_without_repeating_or_closing_it(self):
        session, ocr, st, clock = self.slow_harness("signin_ready")
        runner = DailyExtrasRunner(session, reader=DailyExtrasReader(task=ocr),
                                   stability_timeout=2.0, poll=.5, sections=["signin"],
                                   report_unselected=False, clock=clock,
                                   navigation_timeout=20.0)
        report = runner.run()
        self.assertEqual(report.outcome, "completed", report.reason)
        self.assertEqual(report.sections, {"signin": "claimed"})
        self.assertEqual(session.clicks, [(200, 400), (430, 560), (640, 661)])
        self.assertEqual(session.clicks.count((200, 400)), 1)
        self.assertEqual(session.keys, ["esc", "esc"])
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

    def test_full_signin_and_mail_flow_claims_and_confirms_receipts(self):
        session, ocr, _ = self.full_harness()
        report = DailyExtrasRunner(session, reader=DailyExtrasReader(task=ocr),
                                   stability_timeout=.05, poll=.001,
                                   sections=["signin", "mail"]).run()
        self.assertEqual(report.outcome, "completed", report.reason)
        self.assertTrue(report.claim_confirmed)
        self.assertTrue(report.returned_home)
        self.assertEqual(report.sections,
                         {"signin": "claimed", "mail": "claimed", "forecast": "disabled"})
        ready_point = mail_ready_point()
        self.assertEqual(session.clicks,
                         [(200, 400), (430, 560), (640, 661),
                          (942, 218), ready_point, (640, 661)])
        # Leave the hub after sign-in, open the menu for mail, then leave the
        # mailbox after its receipt; the initial Escape opens the menu.
        self.assertEqual(session.keys, ["esc", "esc", "esc", "esc"])

    def test_failed_signin_does_not_stop_mail(self):
        session, ocr, _ = self.full_harness()
        runner = DailyExtrasRunner(session, reader=DailyExtrasReader(task=ocr),
                                   stability_timeout=.05, poll=.001,
                                   sections=["signin", "mail"])

        def fail_signin():
            raise RewardsError("sign-in page was not confirmed")

        runner._signin = fail_signin
        report = runner.run()
        self.assertEqual(report.outcome, "partial")
        self.assertTrue(report.claim_confirmed)
        self.assertEqual(report.sections,
                         {"signin": "failed", "mail": "claimed", "forecast": "disabled"})
        self.assertIn("signin: sign-in page was not confirmed", report.reason)
        self.assertTrue(report.returned_home)

    def test_ambiguous_signin_menu_entry_stops_without_a_claim(self):
        state = {
            "screen": "world",
            "boxes": [full_box("城中大事", 200, 400), full_box("城中大事", 300, 430)],
        }
        session = FakeSession(world())

        def on_press(s, key):
            if key == "esc":
                state["screen"] = "menu" if state["screen"] == "world" else "world"
                s.frame = menu() if state["screen"] == "menu" else world()

        session.on_press = on_press
        report = DailyExtrasRunner(session, reader=DailyExtrasReader(task=StateOcr(state)),
                                   stability_timeout=.05, poll=.001, sections=["signin"],
                                   ).run()
        self.assertEqual(report.outcome, "failed")
        self.assertFalse(report.claim_confirmed)
        self.assertIn("not unambiguous", report.reason)
        self.assertEqual(session.clicks, [])

    def test_interrupted_claim_is_reported_stopped_without_a_receipt(self):
        session, ocr, st = self.full_harness()
        original_click = session.click

        def stop_after_claim(x, y):
            original_click(x, y)
            if x == 430 and y == 560:
                session.stopped_flag = True

        session.click = stop_after_claim
        report = DailyExtrasRunner(session, reader=DailyExtrasReader(task=ocr),
                                   stability_timeout=.05, poll=.001, sections=["signin"],
                                   ).run()
        self.assertEqual(report.outcome, "stopped")
        self.assertFalse(report.claim_confirmed)
        self.assertEqual(report.sections.get("signin"), "stopped")
        self.assertEqual(session.clicks.count((430, 560)), 1)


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
        for key in ("Claim Sign-in Rewards", "Claim Mail Rewards"):
            self.assertIs(task.default_config[key], False)
            self.assertIn(key, task.config_description)
            self.assertIsNone(task.validate_config(key, True))
            self.assertIsNotNone(task.validate_config(key, "yes"))
        task.config.update({"Claim Sign-in Rewards": True, "Claim Mail Rewards": True})
        self.assertEqual(task._extra_sections(), ["signin", "mail"])
        # The legacy master was migrated once.  After migration it is inert:
        # the individually visible switches alone decide what runs.
        task.config["Claim Daily Rewards"] = False
        self.assertEqual(task._extra_sections(), ["signin", "mail"])
        task.config["Claim Mail Rewards"] = False
        self.assertEqual(task._extra_sections(), ["signin"])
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
        task.config["Claim Sign-in Rewards"] = True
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
                               claim_confirmed=True, sections={"signin": "claimed"})
        with patch.object(AutoDailyTask.__mro__[1], "run", side_effect=lambda: fake_estate()), \
                patch("src.tasks.AutoDailyTask.DailyRewardsRunner") as rewards_runner, \
                patch("src.tasks.AutoDailyTask.DailyExtrasRunner") as extras_runner, \
                patch("src.tasks.AutoDailyTask.record_event"), \
                patch("src.tasks.AutoDailyTask.record_diagnostic"):
            rewards_runner.return_value.run.return_value = failed
            extras_runner.return_value.run.return_value = extras
            self.assertFalse(task.run())
        extras_runner.assert_called_once()
        self.assertEqual(extras_runner.call_args.kwargs["sections"], ["signin"])
        saved = self.saved_report()
        self.assertEqual(saved["status"], "failed")
        self.assertEqual([m["module"] for m in saved["modules"]],
                         ["city_estate", "daily_rewards", "daily_extras"])
        self.assertEqual([m["status"] for m in saved["modules"]],
                         ["completed", "failed", "completed"])
        self.assertEqual(saved["modules"][1]["steps"],
                         {"roam": "failed", "pass": "failed", "plan": "failed"})
        self.assertEqual(saved["modules"][2]["steps"], {"signin": "completed"})
        self.assertIn(
            "Step results: City Estate income=completed; Roam rewards=failed; "
            "Detective Pass rewards=failed; Stage Plan rewards=failed; "
            "Opening sign-in=completed.",
            saved["message"],
        )
        self.assertNotIn("Skipped remaining daily steps", saved["message"])


if __name__ == "__main__":
    unittest.main()
