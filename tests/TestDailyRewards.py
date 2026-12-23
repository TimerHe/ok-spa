"""Offline tests for the ported daily reward pages.

Frames are composed from the public game-UI templates in assets/daily/ui.npz so
the tests never touch the live game, real input or WGC capture.
"""
import json
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import cv2
import numpy as np
from ok.task.exceptions import TaskDisabledException

from src.daily_rewards import (DailyRewardsRunner, RewardsError, RewardsReport,
                               TaskRewardsSession, report_text)
from src.daily_rewards_reader import (HEIGHT, PASS, WIDTH, RewardsReader,
                                      load_templates, normalize_frame)
from src.tasks.AutoDailyTask import AutoDailyTask

T = load_templates()


def blank():
    return np.zeros((HEIGHT, WIDTH, 3), np.uint8)


def put(img, key, dx=0, dy=0):
    t = T.bank[key]
    x, y = (int(v) for v in T.bank["xy_" + key])
    h, w = t.shape
    img[y + dy:y + dy + h, x + dx:x + dx + w] = t[:, :, None]
    return x + dx + w // 2, y + dy + h // 2


def dot(img, x, y, r=7):
    cv2.circle(img, (int(x), int(y)), r, (0, 0, 255), -1)


def world():
    img = blank()
    for key in ("mini_alt", "mini_tab", "mini_h"):
        put(img, key)
    return img


def real_world_tab():
    """World HUD with the bottom-right keycap as rendered by the 2026 client."""
    img = blank()
    for key in ("mini_alt", "mini_h"):
        put(img, key)
    fixture = cv2.imread(str(Path(__file__).parent / "images" / "daily_world_tab_keycap.png"),
                          cv2.IMREAD_GRAYSCALE)
    x, y = 1154, 676
    img[y:y + fixture.shape[0], x:x + fixture.shape[1]] = fixture[:, :, None]
    return img


def menu():
    img = blank()
    put(img, "menu_pass")
    put(img, "menu_plan")
    return img


def roam(extra=None):
    img = blank()
    put(img, "todo")
    put(img, "roam")
    put(img, "levels")
    if extra:
        extra(img)
    return img


def got():
    img = blank()
    put(img, "got")
    put(img, "dismiss")
    return img


def got_large():
    img = blank()
    put(img, "got_large")
    return img


def pass_frame(tab, *, ready=False):
    img = blank()
    if tab == "pass_tasks":
        put(img, "pass_tasks")
        put(img, "task_tab")
        dot_at = (615, 18)
    else:
        put(img, "pass_track")
        put(img, "track_tab")
        dot_at = (555, 18)
    put(img, "pass_all")
    if ready:
        dot(img, *dot_at)
    return img


def plan_frame(*, ready=False):
    img = blank()
    put(img, "plan")
    put(img, "plan_bar")
    x, y = put(img, "plan_claim")
    if ready:
        dot(img, x + 101, y - 269, 9)
    return img


def tier_frame(level, *, kind="red"):
    img = roam()
    i = level // 20 - 1
    y = 459 - round(i * 57.5)
    if kind == "red":
        put(img, "gift", dx=0, dy=(y - 12) - 447)
        dot(img, 235, y - 14)
    else:
        put(img, "check", dx=0, dy=(y - 12) - 447)
    return img


def finished_roam():
    img = roam()
    put(img, "roam_claim")
    put(img, "roam_pts")
    return img


class FakeOcrTask:
    def __init__(self, boxes):
        self.boxes = boxes
        self.calls = []

    def ocr(self, frame=None, threshold=None):
        self.calls.append((frame.shape, threshold))
        return self.boxes


def ocr_box(text, cx, cy, width=60, height=20, x0=354, y0=195, scale=2.5):
    return SimpleNamespace(
        name=text,
        x=(cx - x0) * scale - width / 2,
        y=(cy - y0) * scale - height / 2,
        width=width, height=height, confidence=.95,
    )


class FakeSession:
    def __init__(self, frame, on_click=None, on_press=None, task=None):
        self.frame = frame
        self.on_click = on_click
        self.on_press = on_press
        self.task = task
        self.clicks = []
        self.keys = []
        self.notes = []
        self.stopped_flag = False
        self.foreground_flag = True

    def capture(self):
        return self.frame

    def click(self, x, y):
        self.clicks.append((x, y))
        if self.on_click:
            self.on_click(self, x, y)

    def press(self, key):
        self.keys.append(key)
        if self.on_press:
            self.on_press(self, key)

    def sleep(self, seconds):
        pass

    def stopped(self):
        return self.stopped_flag

    def foreground(self):
        return self.foreground_flag

    def log(self, text):
        self.notes.append(text)


class FakeClock:
    """Deterministic clock advanced by the session's sleep calls."""

    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class TestRewardsReader(unittest.TestCase):
    def setUp(self):
        self.reader = RewardsReader()

    def test_scenes_are_distinguished(self):
        self.assertEqual(self.reader.scene(world()), "")
        self.assertEqual(self.reader.scene(menu()), "")
        self.assertTrue(self.reader.is_menu(cv2.cvtColor(menu(), cv2.COLOR_BGR2GRAY)))
        self.assertEqual(self.reader.scene(roam()), "roam")
        todo = blank()
        put(todo, "todo")
        self.assertEqual(self.reader.scene(todo), "todo")
        self.assertEqual(self.reader.scene(got()), "got")
        self.assertEqual(self.reader.scene(got_large()), "got")
        self.assertEqual(self.reader.scene(pass_frame("pass_tasks")), "pass_tasks")
        self.assertEqual(self.reader.scene(pass_frame("pass_track")), "pass_track")
        up = blank()
        put(up, "pass_up")
        self.assertEqual(self.reader.scene(up), "pass_up")
        self.assertEqual(self.reader.scene(plan_frame()), "plan")

    def test_world_and_menu_points(self):
        self.assertTrue(self.reader.world(cv2.cvtColor(world(), cv2.COLOR_BGR2GRAY)))
        self.assertFalse(self.reader.world(cv2.cvtColor(roam(), cv2.COLOR_BGR2GRAY)))
        g = cv2.cvtColor(menu(), cv2.COLOR_BGR2GRAY)
        self.assertEqual(self.reader.menu_point(g, "pass"), (977, 322))
        self.assertEqual(self.reader.menu_point(g, "plan"), (519, 399))
        self.assertIsNone(self.reader.menu_point(g, "other"))
        self.assertIsNone(self.reader.menu_point(
            cv2.cvtColor(world(), cv2.COLOR_BGR2GRAY), "pass"))

    def test_world_accepts_real_tab_keycap_below_raw_template_threshold(self):
        img = real_world_tab()
        g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        # The full keycap art no longer reaches the raw-template cutoff, but
        # its opaque lettering still matches .84-.85 on real captures.
        self.assertFalse(T.visible(g, "mini_tab", .70))
        self.assertTrue(self.reader.world(g))

    def test_world_only_needs_the_persistent_h_keycap(self):
        # Alt is contextual and Tab can drop below the match cutoff after a
        # page closes; H remains the reliable world anchor.
        img = blank()
        put(img, "mini_h")
        self.assertTrue(self.reader.world(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)))
        tab_only = blank()
        put(tab_only, "mini_tab")
        self.assertFalse(self.reader.world(cv2.cvtColor(tab_only, cv2.COLOR_BGR2GRAY)))
        self.assertFalse(self.reader.world(cv2.cvtColor(menu(), cv2.COLOR_BGR2GRAY)))

    def test_large_receipt_is_not_confused_with_world_or_old_popup(self):
        self.assertEqual(self.reader.scene(got_large()), "got")
        self.assertEqual(self.reader.scene(got()), "got")
        for frame in (got_large(), got()):
            self.assertFalse(self.reader.world(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)))

    def test_activity_tiers_red_then_checked(self):
        for level in (20, 40, 60, 80, 100):
            frame = tier_frame(level, kind="red")
            y = 459 - round((level // 20 - 1) * 57.5)
            self.assertEqual(self.reader.milestone(frame), (level, 219, y))
            self.assertEqual(self.reader.activity_step(frame), (level, 219, y))
            self.assertFalse(self.reader.collected(frame, level))
        clean = tier_frame(20, kind="checked")
        self.assertEqual(self.reader.milestone(clean), ())
        self.assertTrue(self.reader.collected(clean, 20))
        done = tier_frame(100, kind="checked")
        self.assertEqual(self.reader.activity_step(done), "complete")
        self.assertEqual(self.reader.activity_step(roam()), ())

    def test_pass_reward_needs_red_dot_and_button(self):
        for tab in PASS:
            self.assertEqual(self.reader.pass_reward(pass_frame(tab), tab), ())
            point = self.reader.pass_reward(pass_frame(tab, ready=True), tab)
            self.assertEqual(point, (936, 659))
            # The dot on the other tab must not count.
            other = "pass_track" if tab == "pass_tasks" else "pass_tasks"
            self.assertIsNone(self.reader.pass_reward(pass_frame(tab, ready=True), other))
            # A red dot without the confirmed 一键收取 button is "unsure", never a click.
            img = pass_frame(tab, ready=True)
            t = T.bank["pass_all"]
            x, y = (int(v) for v in T.bank["xy_pass_all"])
            img[y:y + t.shape[0], x:x + t.shape[1]] = 0
            self.assertIsNone(self.reader.pass_reward(img, tab))

    def test_stage_reward_requires_red_dot(self):
        self.assertEqual(self.reader.stage_reward(plan_frame()), ())
        point = self.reader.stage_reward(plan_frame(ready=True))
        self.assertEqual(point, (157, 562))
        self.assertIsNone(self.reader.stage_rewards(world()))
        self.assertEqual(self.reader.stage_rewards(plan_frame()), ())

    def test_stage_rewards_returns_every_red_dotted_claim_button_left_to_right(self):
        img = plan_frame(ready=True)
        for dx in (462, 231):
            x, y = put(img, "plan_claim", dx=dx)
            dot(img, x + 101, y - 269, 9)
        # Another button without its red dot is not claimable yet.
        put(img, "plan_claim", dx=693)
        self.assertEqual(self.reader.stage_rewards(img),
                         ((157, 562), (388, 562), (619, 562)))
        self.assertEqual(self.reader.stage_reward(img), (157, 562))

    def test_finished_task_row_needs_claim_button_badge_and_ocr(self):
        img = finished_roam()
        self.assertIsNone(self.reader.finished_task(img))  # no OCR attached yet
        name = ocr_box("击败敌人", 420, 223)
        progress = ocr_box("进度3/3", 420, 268)
        task = FakeOcrTask([name, progress])
        reader = RewardsReader(task=task)
        self.assertEqual(reader.finished_task(img), ("击败敌人", 1028, 244))
        self.assertEqual(task.calls[0][1], .78)

        # Wrong progress text is rejected.
        bad = RewardsReader(task=FakeOcrTask([name, ocr_box("进度2/3", 420, 268)]))
        self.assertIsNone(bad.finished_task(img))
        # A "前往" button (no bright 领取) is rejected before OCR.
        pending = roam()
        put(pending, "roam_pts")
        task = FakeOcrTask([name, progress])
        self.assertEqual(RewardsReader(task=task).finished_task(pending), ())
        self.assertEqual(task.calls, [])

    def test_normalize_frame(self):
        self.assertIsNone(normalize_frame(None))
        self.assertIsNone(normalize_frame(np.zeros((100, 100, 3), np.uint8)))
        frame = np.zeros((1080, 1920, 3), np.uint8)
        frame[:, :, 2] = 255
        out = normalize_frame(frame)
        self.assertEqual(out.shape, (HEIGHT, WIDTH, 3))
        self.assertEqual(int(out[0, 0, 2]), 255)
        desktop = np.zeros((1134, 1924, 3), np.uint8)
        self.assertEqual(normalize_frame(desktop).shape, (HEIGHT, WIDTH, 3))


class TestRewardsRunner(unittest.TestCase):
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

    def runner(self, session, reader=None, ledger=None):
        return DailyRewardsRunner(session, reader=reader, stability_timeout=0.05, poll=0.001,
                                  ledger=ledger or self.ledger)

    def test_full_flow_claims_only_confirmed_free_rewards(self):
        frames = {
            "world": world(), "menu": menu(), "roam": finished_roam(), "roam_after": roam(),
            "got": got(), "got_large": got_large(),
            "tasks0": pass_frame("pass_tasks"), "track_ready": pass_frame("pass_track", ready=True),
            "track0": pass_frame("pass_track"), "plan_ready": plan_frame(ready=True),
            "plan0": plan_frame(),
        }
        st = {"source": None}

        def on_press(s, key):
            if key == "f2" and s.frame is frames["world"]:
                s.frame = frames["roam"]
            elif key == "esc" and s.frame is frames["world"]:
                s.frame = frames["menu"]
            elif key == "esc" and s.frame is frames["menu"]:
                s.frame = frames["world"]
            elif key == "esc" and s.frame is not frames["world"]:
                s.frame = frames["world"]

        def on_click(s, x, y):
            if (x, y) == (1028, 244):  # finished 城中漫游 row
                s.frame = frames["got"]
                st["source"] = "roam"
            elif (x, y) == (640, 661):  # 已获得 dismiss
                s.frame = {"pass": frames["track0"], "plan": frames["plan0"]}.get(
                    st["source"], frames["roam_after"])
            elif (x, y) == (977, 322):  # menu 侦探行令
                if s.frame is frames["menu"]:
                    s.frame = frames["tasks0"]
            elif (x, y) == (532, 43):  # 行录 tab
                if s.frame is frames["tasks0"]:
                    s.frame = frames["track_ready"]
            elif (x, y) == (936, 659):  # 一键收取
                st["source"] = "pass"
                s.frame = frames["got_large"]
            elif (x, y) == (519, 399):  # menu 阶段计划
                if s.frame is frames["menu"]:
                    s.frame = frames["plan_ready"]
            elif (x, y) == (157, 562):  # stage reward
                st["source"] = "plan"
                s.frame = frames["got_large"]

        ocr_task = FakeOcrTask([ocr_box("击败敌人", 420, 223), ocr_box("进度3/3", 420, 268)])
        session = FakeSession(frames["world"], on_click, on_press, task=ocr_task)
        runner = self.runner(session)
        report = runner.run()
        self.assertEqual(report.outcome, "completed", report_text(report))
        self.assertTrue(report.returned_home)
        self.assertTrue(report.claim_confirmed)
        self.assertEqual(report.sections, {"roam": "rows_clicked", "pass": "claimed", "plan": "claimed"})
        self.assertIs(session.frame, frames["world"])
        self.assertIn((1028, 244), session.clicks)
        self.assertIn((936, 659), session.clicks)
        self.assertIn((157, 562), session.clicks)
        # 城中漫游 row was clicked once only, never repeated.
        self.assertEqual(session.clicks.count((1028, 244)), 1)
        self.assertEqual(session.keys, ["f2", "esc", "esc", "esc", "esc", "esc"])

    def test_activity_tier_claim_and_complete(self):
        session = FakeSession(tier_frame(40, kind="red"))
        def on_click(s, x, y):
            if (x, y) == (219, 401):
                s.frame = got()
            elif (x, y) == (640, 661):
                s.frame = tier_frame(40, kind="checked")
        def on_press(s, key):
            if key == "esc":
                s.frame = world()
        session.on_click, session.on_press = on_click, on_press
        runner = self.runner(session)
        runner._roam()
        self.assertEqual(runner.report.sections["roam"], "claimed")
        self.assertTrue(runner.report.claim_confirmed)

        done = FakeSession(tier_frame(100, kind="checked"))
        done.on_press = lambda s, key: setattr(s, "frame", world())
        runner = self.runner(done)
        runner._roam()
        self.assertEqual(runner.report.sections["roam"], "complete")
        self.assertEqual(done.clicks, [])

    def test_activity_tier_without_receipt_overlay_is_confirmed_by_claimed_mark(self):
        # The real portal can claim a tier without showing 已获得 at all.
        # A stable check mark is sufficient proof and the reward is not
        # clicked again while waiting for an overlay that will never appear.
        session = FakeSession(tier_frame(40, kind="red"))
        session.on_click = (
            lambda s, x, y: setattr(s, "frame", tier_frame(40, kind="checked"))
            if (x, y) == (219, 401) else None)
        session.on_press = (
            lambda s, key: setattr(s, "frame", world()) if key == "esc" else None)
        runner = self.runner(session)
        runner._roam()
        self.assertEqual(runner.report.sections["roam"], "claimed")
        self.assertTrue(runner.report.claim_confirmed)
        self.assertEqual(session.clicks, [(219, 401)])

    def test_unconfirmed_activity_tier_fails_once_after_waiting(self):
        clock = FakeClock()
        session = FakeSession(tier_frame(40, kind="red"))
        session.sleep = clock.sleep
        runner = DailyRewardsRunner(session, stability_timeout=1.0, poll=1.0, clock=clock)
        runner._claim("roam", "activity tier 40", 219, 401)
        with self.assertRaises(RewardsError) as caught:
            runner._roam_tier_receipt(40)
        self.assertEqual(caught.exception.code, "roam_tier_receipt")
        self.assertEqual(session.clicks, [(219, 401)])
        self.assertGreaterEqual(clock.now, 23.0)

    def test_section_failure_saves_masked_diagnostic_before_cleanup(self):
        session = FakeSession(blank())
        session.save_diagnostic = Mock(
            return_value="reports/daily/diagnostics/failure.png")
        session.save_failure_screenshot = Mock(
            return_value={"relative": "screenshots/error/roam.png"})
        report = DailyRewardsRunner(
            session, stability_timeout=0.05, poll=0.001, sections=["roam"]).run()
        self.assertEqual(report.outcome, "failed")
        session.save_diagnostic.assert_called_once()
        frame, section = session.save_diagnostic.call_args.args
        self.assertEqual(frame.shape, (HEIGHT, WIDTH, 3))
        self.assertEqual(section, "roam")
        self.assertTrue(session.save_diagnostic.call_args.kwargs["code"])
        self.assertTrue(session.save_diagnostic.call_args.kwargs["error"])
        session.save_failure_screenshot.assert_called_once()
        shot_frame, shot_section = session.save_failure_screenshot.call_args.args
        self.assertIs(shot_frame, frame)
        self.assertEqual(shot_section, "roam")
        self.assertEqual(
            session.save_failure_screenshot.call_args.kwargs["code"],
            session.save_diagnostic.call_args.kwargs["code"],
        )
        self.assertEqual(
            session.save_failure_screenshot.call_args.kwargs["error"],
            session.save_diagnostic.call_args.kwargs["error"],
        )
        self.assertIn("Failure diagnostic saved for roam", report_text(report))
        self.assertTrue(any("reports/daily/diagnostics/failure.png" in note
                            for note in report.notes))

    def test_stopped_section_does_not_save_a_failure_diagnostic(self):
        session = FakeSession(world())
        session.save_diagnostic = Mock(return_value="unexpected.png")
        session.save_failure_screenshot = Mock(return_value={"relative": "unexpected.png"})
        session.stopped_flag = True
        report = self.runner(session).run()
        self.assertEqual(report.outcome, "stopped")
        session.save_diagnostic.assert_not_called()
        session.save_failure_screenshot.assert_not_called()

    def test_dot_without_button_stops_before_click(self):
        session = FakeSession(pass_frame("pass_tasks", ready=True))
        img = session.frame
        t = T.bank["pass_all"]
        x, y = (int(v) for v in T.bank["xy_pass_all"])
        img[y:y + t.shape[0], x:x + t.shape[1]] = 0
        runner = self.runner(session)
        with self.assertRaises(RewardsError) as caught:
            runner._pass_page("pass_tasks")
        self.assertIn("一键收取", str(caught.exception))
        self.assertEqual(session.clicks, [])

    def test_lost_foreground_or_stop_sends_no_input(self):
        session = FakeSession(world())
        session.foreground_flag = False
        report = self.runner(session).run()
        self.assertEqual(report.outcome, "failed")
        self.assertEqual(session.clicks, [])
        self.assertEqual(session.keys, [])

        session = FakeSession(world())
        session.stopped_flag = True
        report = self.runner(session).run()
        self.assertEqual(report.outcome, "stopped")
        self.assertEqual(session.clicks, [])
        self.assertEqual(session.keys, [])

    def test_stop_during_click_ends_run_as_stopped_without_further_input(self):
        ocr_task = FakeOcrTask([ocr_box("击败敌人", 420, 223), ocr_box("进度3/3", 420, 268)])
        session = FakeSession(finished_roam(), task=ocr_task)

        def on_click(s, x, y):
            s.stopped_flag = True
            raise TaskDisabledException()

        session.on_click = on_click
        report = self.runner(session).run()
        self.assertEqual(report.outcome, "stopped")
        self.assertEqual(report.sections, {"roam": "stopped"})
        self.assertIn("stopped", report.reason)
        self.assertEqual(len(session.clicks), 1)
        self.assertEqual(session.keys, [])

    def test_unknown_screen_returns_home_without_claiming(self):
        session = FakeSession(blank())
        def on_press(s, key):
            if key == "esc":
                s.frame = world()
        session.on_press = on_press
        report = self.runner(session).run()
        # F2/ESC only: no click was made on the unreadable screen.
        self.assertEqual(session.clicks, [])
        self.assertTrue(report.returned_home)
        self.assertEqual(report.outcome, "failed")

    def test_only_enabled_sections_are_opened(self):
        frames = {"world": world(), "menu": menu(), "plan_ready": plan_frame(ready=True),
                  "plan0": plan_frame(), "got": got()}
        st = {"source": None}

        def on_press(s, key):
            if key == "esc" and s.frame is frames["world"]:
                s.frame = frames["menu"]
            elif key == "esc":
                s.frame = frames["world"]

        def on_click(s, x, y):
            if (x, y) == (519, 399) and s.frame is frames["menu"]:
                s.frame = frames["plan_ready"]
            elif (x, y) == (157, 562):
                st["source"] = "plan"
                s.frame = frames["got"]
            elif (x, y) == (640, 661):
                s.frame = frames["plan0"]

        session = FakeSession(frames["world"], on_click, on_press)
        report = DailyRewardsRunner(session, stability_timeout=0.05, poll=0.001,
                                    sections=["plan"]).run()
        self.assertEqual(report.outcome, "completed", report_text(report))
        self.assertEqual(report.sections,
                         {"roam": "disabled", "pass": "disabled", "plan": "claimed"})
        self.assertNotIn("f2", session.keys)          # 城中漫游 was never opened
        self.assertNotIn((977, 322), session.clicks)  # 侦探行令 was never clicked
        self.assertEqual(session.clicks, [(519, 399), (157, 562), (640, 661)])
        self.assertEqual(session.keys, ["esc", "esc"])

    def test_stage_plan_claim_is_confirmed_when_red_dotted_button_disappears_without_overlay(self):
        # The game does not always show 已获得 for a stage reward: after the
        # claim click the red-dotted 领取 button simply disappears.
        frames = {"world": world(), "menu": menu(), "plan_ready": plan_frame(ready=True),
                  "plan0": plan_frame()}

        def on_press(s, key):
            if key == "esc":
                s.frame = frames["world"] if s.frame is frames["menu"] else frames["menu"]

        def on_click(s, x, y):
            if (x, y) == (519, 399) and s.frame is frames["menu"]:
                s.frame = frames["plan_ready"]
            elif (x, y) == (157, 562) and s.frame is frames["plan_ready"]:
                s.frame = frames["plan0"]

        session = FakeSession(frames["world"], on_click, on_press)
        report = DailyRewardsRunner(session, stability_timeout=0.05, poll=0.001,
                                    sections=["plan"]).run()
        self.assertEqual(report.outcome, "completed", report_text(report))
        self.assertEqual(report.sections, {"roam": "disabled", "pass": "disabled", "plan": "claimed"})
        self.assertTrue(report.claim_confirmed)
        self.assertTrue(report.returned_home)
        self.assertEqual(session.clicks, [(519, 399), (157, 562)])

    def test_stage_plan_claim_with_red_dot_still_present_is_not_clicked_again(self):
        frames = {"world": world(), "menu": menu(), "plan_ready": plan_frame(ready=True)}
        clock = FakeClock()

        def on_press(s, key):
            if key == "esc":
                s.frame = frames["world"] if s.frame is frames["menu"] else frames["menu"]

        def on_click(s, x, y):
            if (x, y) == (519, 399) and s.frame is frames["menu"]:
                s.frame = frames["plan_ready"]
            # The claim click is ignored by the game: the red dot stays put.

        session = FakeSession(frames["world"], on_click, on_press)
        session.sleep = clock.sleep
        report = DailyRewardsRunner(session, stability_timeout=1.0, poll=0.5,
                                    sections=["plan"], clock=clock).run()
        self.assertEqual(report.outcome, "failed")
        self.assertFalse(report.claim_confirmed)
        self.assertEqual(session.clicks.count((157, 562)), 1)
        self.assertIn("not clicking again", report.reason)
        self.assertEqual(
            report.reasons,
            {"plan": "The stage reward claim was not confirmed; not clicking again."},
        )
        self.assertTrue(report.returned_home)

    def test_stage_plan_claims_every_red_dotted_button_even_when_others_remain(self):
        unsorted = plan_frame(ready=True)
        for dx in (462, 231):
            x, y = put(unsorted, "plan_claim", dx=dx)
            dot(unsorted, x + 101, y - 269, 9)
        after_first = plan_frame()
        for dx in (231, 462):
            x, y = put(after_first, "plan_claim", dx=dx)
            dot(after_first, x + 101, y - 269, 9)
        after_second = plan_frame()
        x, y = put(after_second, "plan_claim", dx=462)
        dot(after_second, x + 101, y - 269, 9)
        frames = {"world": world(), "menu": menu(), "plan_ready": unsorted,
                  "after_first": after_first, "after_second": after_second,
                  "plan0": plan_frame(), "got": got()}

        def on_press(s, key):
            if key == "esc":
                s.frame = frames["world"] if s.frame is frames["menu"] else frames["menu"]

        def on_click(s, x, y):
            if (x, y) == (519, 399) and s.frame is frames["menu"]:
                s.frame = frames["plan_ready"]
            elif (x, y) == (157, 562) and s.frame is frames["plan_ready"]:
                # The first claim shows the overlay; after dismissing it the
                # other two claimable buttons are still on the page.
                s.frame = frames["got"]
            elif (x, y) == (640, 661) and s.frame is frames["got"]:
                s.frame = frames["after_first"]
            elif (x, y) == (388, 562) and s.frame is frames["after_first"]:
                # No overlay this time; the third red-dotted button remains.
                s.frame = frames["after_second"]
            elif (x, y) == (619, 562) and s.frame is frames["after_second"]:
                s.frame = frames["plan0"]

        session = FakeSession(frames["world"], on_click, on_press)
        report = DailyRewardsRunner(session, stability_timeout=0.05, poll=0.001,
                                    sections=["plan"]).run()
        self.assertEqual(report.outcome, "completed", report_text(report))
        self.assertTrue(report.claim_confirmed)
        self.assertEqual(report.sections["plan"], "claimed")
        self.assertEqual(session.clicks,
                         [(519, 399), (157, 562), (640, 661), (388, 562), (619, 562)])

    def test_stage_plan_multiple_claims_confirm_without_overlay(self):
        both = plan_frame(ready=True)
        x, y = put(both, "plan_claim", dx=231)
        dot(both, x + 101, y - 269, 9)
        second_only = plan_frame()
        x, y = put(second_only, "plan_claim", dx=231)
        dot(second_only, x + 101, y - 269, 9)
        frames = {"world": world(), "menu": menu(), "plan_ready": both,
                  "first_gone": second_only, "plan0": plan_frame()}

        def on_press(s, key):
            if key == "esc":
                s.frame = frames["world"] if s.frame is frames["menu"] else frames["menu"]

        def on_click(s, x, y):
            if (x, y) == (519, 399) and s.frame is frames["menu"]:
                s.frame = frames["plan_ready"]
            elif (x, y) == (157, 562) and s.frame is frames["plan_ready"]:
                s.frame = frames["first_gone"]
            elif (x, y) == (388, 562) and s.frame is frames["first_gone"]:
                s.frame = frames["plan0"]

        session = FakeSession(frames["world"], on_click, on_press)
        report = DailyRewardsRunner(session, stability_timeout=0.05, poll=0.001,
                                    sections=["plan"]).run()
        self.assertEqual(report.outcome, "completed", report_text(report))
        self.assertTrue(report.claim_confirmed)
        self.assertEqual(session.clicks, [(519, 399), (157, 562), (388, 562)])

    def test_stage_plan_claims_every_shifted_card_in_the_first_slot_and_returns_home(self):
        # After each claim the next ready stage slides into the very same
        # leftmost position.  The world HUD deliberately lacks the contextual
        # Alt keycap, reproducing the repeated-Esc loop after the claim.
        hud = blank()
        put(hud, "mini_h")
        put(hud, "mini_tab")
        first_ready = plan_frame(ready=True)
        second_ready = plan_frame(ready=True)
        frames = {"world": hud, "menu": menu(), "first_ready": first_ready,
                  "second_ready": second_ready, "plan0": plan_frame(), "got": got()}
        progress = {"claims": 0}

        def on_press(s, key):
            if key == "esc":
                if s.frame is frames["menu"]:
                    s.frame = frames["world"]
                elif s.frame is frames["world"]:
                    s.frame = frames["menu"]
                else:  # Esc on the plan page closes directly back to the HUD
                    s.frame = frames["world"]

        def on_click(s, x, y):
            if (x, y) == (519, 399) and s.frame is frames["menu"]:
                s.frame = frames["first_ready"]
            elif (x, y) == (157, 562) and (
                    s.frame is frames["first_ready"] or s.frame is frames["second_ready"]):
                progress["claims"] += 1
                s.frame = frames["got"]
            elif (x, y) == (640, 661) and s.frame is frames["got"]:
                s.frame = frames["second_ready"] if progress["claims"] == 1 else frames["plan0"]

        session = FakeSession(frames["world"], on_click, on_press)
        report = DailyRewardsRunner(session, stability_timeout=0.05, poll=0.001,
                                    sections=["plan"]).run()
        self.assertEqual(report.outcome, "completed", report_text(report))
        self.assertEqual(progress["claims"], 2)
        self.assertEqual(report.sections["plan"], "claimed")
        self.assertTrue(report.claim_confirmed)
        self.assertTrue(report.returned_home)
        self.assertEqual(session.clicks,
                         [(519, 399), (157, 562), (640, 661), (157, 562), (640, 661)])
        # Esc opens the menu once and closes the plan page once.  Returning
        # home after the claims must not toggle the menu with extra Escs.
        self.assertEqual(session.keys, ["esc", "esc"])
        self.assertIs(session.frame, frames["world"])

    def test_home_does_not_repeat_esc_on_an_unrecognised_transition_frame(self):
        class SilentWorld(FakeSession):
            def press(self, key):
                # An unrecognisable frame that never changes: do not keep
                # toggling Esc through the menu.
                self.keys.append(key)

        session = SilentWorld(blank())
        runner = self.runner(session)
        self.assertFalse(runner._home())
        self.assertEqual(session.keys, ["esc"])

    def test_home_button_return_does_not_press_esc_when_world_hud_is_not_recognised(self):
        # Real client: clicking the plan page's home button returned to the
        # world, but the HUD was not matched and its art looked like the todo
        # anchor.  The old loop kept sending Esc, toggling the pause menu.
        source = plan_frame()
        put(source, "home")
        settled_world = blank()
        put(settled_world, "todo")  # deliberately not a recognised world HUD
        frames = {"source": source, "world": settled_world}

        def on_click(s, x, y):
            if (x, y) == (1182, 41) and s.frame is frames["source"]:
                s.frame = frames["world"]

        session = FakeSession(frames["source"], on_click=on_click)
        runner = self.runner(session)
        self.assertTrue(runner._home())
        self.assertEqual(session.clicks, [(1182, 41)])
        self.assertEqual(session.keys, [])
        self.assertIs(session.frame, frames["world"])

    def test_unknown_section_is_rejected(self):
        with self.assertRaises(ValueError):
            DailyRewardsRunner(FakeSession(world()), sections=["roam", "coffee"])

    def test_failure_before_first_enabled_section_is_failed_not_partial(self):
        session = FakeSession(blank())
        session.on_press = lambda s, key: setattr(s, "frame", world()) if key == "esc" else None
        report = DailyRewardsRunner(session, stability_timeout=0.05, poll=0.001,
                                    sections=["roam"]).run()
        self.assertEqual(report.outcome, "failed")
        self.assertEqual(session.clicks, [])
        self.assertEqual(report.sections,
                         {"roam": "failed", "pass": "disabled", "plan": "disabled"})

    def test_report_text_lists_sections(self):
        report = RewardsReport(outcome="completed", returned_home=True, claim_confirmed=True,
                               sections={"roam": "nothing_ready"}, notes=["note"])
        text = report_text(report)
        self.assertIn("Daily rewards: completed.", text)
        self.assertIn("roam=nothing_ready", text)
        self.assertIn("note", text)


class TestTaskRewardsSession(unittest.TestCase):
    def test_adapter_hovers_and_holds_clicks_and_lowercases_keys(self):
        task = Mock()
        task.exit_is_set.return_value = False
        task._is_foreground.return_value = True
        session = TaskRewardsSession(task)
        session.click(640, 360)
        task.move_relative.assert_called_once_with(0.5, 0.5)
        task.sleep.assert_called_once_with(TaskRewardsSession.CLICK_HOVER_SECONDS)
        task.click_relative.assert_called_once_with(
            0.5, 0.5, down_time=TaskRewardsSession.CLICK_HOLD_SECONDS, after_sleep=0.35)
        self.assertGreaterEqual(TaskRewardsSession.CLICK_HOLD_SECONDS, 0.08)
        session.press("esc")
        task.send_key.assert_called_once_with(
            "esc", down_time=TaskRewardsSession.KEY_HOLD_SECONDS, after_sleep=0.35)
        # ok's 20 ms default is shorter than a frame of the game's render loop;
        # a dropped F/Esc press costs a whole step (issue #44).
        self.assertGreaterEqual(TaskRewardsSession.KEY_HOLD_SECONDS, 0.15)
        self.assertFalse(session.stopped())
        self.assertTrue(session.foreground())

    def test_failure_screenshot_uses_task_capture_with_section_code(self):
        task = Mock()
        task.capture_failure.return_value = {
            "relative": "screenshots/error/roam.png",
        }
        session = TaskRewardsSession(task)
        frame = np.zeros((HEIGHT, WIDTH, 3), np.uint8)
        record = session.save_failure_screenshot(
            frame, "roam", code="roam_tier_receipt",
            error="not confirmed", details={"page": "double"},
        )
        self.assertIs(record, task.capture_failure.return_value)
        args, kwargs = task.capture_failure.call_args
        self.assertEqual(args, ("not confirmed",))
        self.assertIs(kwargs["frame"], frame)
        self.assertEqual(kwargs["code"], "roam_roam_tier_receipt")
        self.assertEqual(kwargs["error"], "not confirmed")
        self.assertEqual(kwargs["details"]["section"], "roam")
        self.assertEqual(kwargs["details"]["runner_code"], "roam_tier_receipt")
        self.assertEqual(kwargs["details"]["diagnostics"], {"page": "double"})


class TestAutoDailyRewardsIntegration(unittest.TestCase):
    def make_task(self):
        task = AutoDailyTask(Mock(), None)
        task._enabled = True  # executor enables a task before run()
        task.config = dict(task.default_config)
        task.info_set = Mock()
        task.log_info = Mock()
        task.log_warning = Mock()
        task.capture_failure = Mock(return_value=None)
        task.sleep = Mock()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.temp = Path(tmp.name)
        self.report_dir = self.temp / "reports" / "daily"
        task._reports_dir = lambda: self.report_dir
        return task

    def saved_report(self):
        files = list(self.report_dir.glob("*.json"))
        self.assertEqual(len(files), 1)
        return json.loads(files[0].read_text(encoding="utf-8"))

    def fake_estate(self, task, *, home=True, confirmed=True, estate_ok=None):
        from src.estate import EstateRun
        run = EstateRun(0)
        run.outcome = "verified"
        run.home = home
        run.confirmed = confirmed
        run.notes = ["ordinary income cleared"]
        task._report(run)
        return run.succeeded if estate_ok is None else estate_ok

    def test_new_setting_defaults_on_and_validates(self):
        task = self.make_task()
        self.assertIs(task.default_config["Claim Daily Rewards"], True)
        self.assertIn("Claim Daily Rewards", task.config_description)
        self.assertIsNone(task.validate_config("Claim Daily Rewards", False))
        self.assertIsNotNone(task.validate_config("Claim Daily Rewards", "yes"))
        for key in ("Claim Roam Rewards", "Claim Pass Rewards", "Claim Stage Plan Rewards"):
            self.assertIs(task.default_config[key], True)
            self.assertIn(key, task.config_description)
            self.assertIsNone(task.validate_config(key, False))
            self.assertIsNotNone(task.validate_config(key, "yes"))
        self.assertIsNone(task.validate_config("Read Only (No Claim)", True))

    def test_read_only_skips_rewards(self):
        task = self.make_task()
        with patch.object(AutoDailyTask.__mro__[1], "run",
                          side_effect=lambda: self.fake_estate(task)), \
                patch("src.tasks.AutoDailyTask.DailyRewardsRunner") as runner, \
                patch("src.tasks.AutoDailyTask.record_event"), \
                patch("src.tasks.AutoDailyTask.record_diagnostic"):
            self.assertTrue(task.run())
        runner.assert_not_called()
        report = self.saved_report()
        self.assertEqual(len(report["modules"]), 1)
        self.assertIn("Read Only (No Claim) is on", report["message"])

    def test_rewards_completed_aggregates_to_success(self):
        task = self.make_task()
        task.config["Read Only (No Claim)"] = False
        fake = RewardsReport(outcome="completed", returned_home=True, claim_confirmed=True,
                             sections={"roam": "claimed", "pass": "nothing_ready", "plan": "nothing_ready"},
                             notes=["侦探行令 · one-click collect · 行录"])
        with patch.object(AutoDailyTask.__mro__[1], "run",
                          side_effect=lambda: self.fake_estate(task)), \
                patch("src.tasks.AutoDailyTask.DailyRewardsRunner") as runner, \
                patch("src.tasks.AutoDailyTask.record_event") as event, \
                patch("src.tasks.AutoDailyTask.record_diagnostic"):
            runner.return_value.run.return_value = fake
            self.assertTrue(task.run())
        report = self.saved_report()
        self.assertEqual(report["status"], "completed")
        self.assertEqual([m["module"] for m in report["modules"]], ["city_estate", "daily_rewards"])
        rewards = report["modules"][1]
        self.assertEqual(rewards["status"], "completed")
        self.assertTrue(rewards["claim_confirmed"])
        self.assertEqual(rewards["outcome"], "roam=claimed; pass=nothing_ready; plan=nothing_ready")
        self.assertIn("Daily rewards: completed.", report["message"])
        self.assertIn("Daily rewards: completed.", report["message"])
        event.assert_called_once_with("AutoDailyTask", "daily_completed")

    def test_rewards_failure_makes_daily_fail_and_disabled_skips(self):
        task = self.make_task()
        task.config["Read Only (No Claim)"] = False
        fake = RewardsReport(outcome="partial", returned_home=True, claim_confirmed=True,
                             sections={"roam": "claimed"}, reason="Expected page was not confirmed; stopped without input.")
        with patch.object(AutoDailyTask.__mro__[1], "run",
                          side_effect=lambda: self.fake_estate(task)), \
                patch("src.tasks.AutoDailyTask.DailyRewardsRunner") as runner, \
                patch("src.tasks.AutoDailyTask.record_event") as event, \
                patch("src.tasks.AutoDailyTask.record_diagnostic"):
            runner.return_value.run.return_value = fake
            self.assertFalse(task.run())
        report = self.saved_report()
        self.assertEqual(report["status"], "partial")
        self.assertEqual(report["modules"][1]["status"], "partial")
        self.assertIn("Stopped: Expected page was not confirmed", report["message"])
        event.assert_called_once_with("AutoDailyTask", "daily_partial")

        # Legacy master off is inert; individual reward switches decide.
        task = self.make_task()
        task.config["Read Only (No Claim)"] = False
        task.config["Claim Daily Rewards"] = False
        for key in ("Claim Roam Rewards", "Claim Pass Rewards", "Claim Stage Plan Rewards"):
            task.config[key] = False
        with patch.object(AutoDailyTask.__mro__[1], "run",
                          side_effect=lambda: self.fake_estate(task)), \
                patch("src.tasks.AutoDailyTask.DailyRewardsRunner") as runner, \
                patch("src.tasks.AutoDailyTask.record_event"), \
                patch("src.tasks.AutoDailyTask.record_diagnostic"):
            self.assertTrue(task.run())
        runner.assert_not_called()
        report = self.saved_report()
        self.assertEqual(len(report["modules"]), 1)
        self.assertIn(
            "Disabled daily steps: roam, pass, plan, signin, mail, forecast, training, gifts, coffee_idle.",
            report["message"],
        )

    def test_failed_module_without_runner_capture_saves_annotated_screenshot(self):
        task = self.make_task()
        task.config["Read Only (No Claim)"] = False
        fake = RewardsReport(
            outcome="failed", returned_home=True, claim_confirmed=False,
            sections={"roam": "failed", "pass": "nothing_ready", "plan": "nothing_ready"},
            reason="roam: Roam reward was not confirmed.",
            reasons={"roam": "Roam reward was not confirmed."},
        )
        with patch.object(AutoDailyTask.__mro__[1], "run",
                          side_effect=lambda: self.fake_estate(task)), \
                patch("src.tasks.AutoDailyTask.DailyRewardsRunner") as runner, \
                patch("src.tasks.AutoDailyTask.record_event"), \
                patch("src.tasks.AutoDailyTask.record_diagnostic"):
            runner.return_value.run.return_value = fake
            self.assertFalse(task.run())
        task.capture_failure.assert_called_once()
        args, kwargs = task.capture_failure.call_args
        self.assertIn("Roam reward was not confirmed", args[0])
        self.assertEqual(kwargs["code"], "daily_daily_rewards_failed")
        self.assertEqual(kwargs["details"]["module"], "daily_rewards")
        self.assertEqual(kwargs["details"]["status"], "failed")
        self.assertEqual(kwargs["details"]["reasons"],
                         {"roam": "Roam reward was not confirmed."})

    def test_only_enabled_reward_pages_are_passed_to_the_runner(self):
        task = self.make_task()
        task.config["Read Only (No Claim)"] = False
        task.config["Claim Pass Rewards"] = False
        fake = RewardsReport(outcome="completed", returned_home=True, claim_confirmed=False,
                             sections={"roam": "nothing_ready", "pass": "disabled",
                                       "plan": "nothing_ready"})
        with patch.object(AutoDailyTask.__mro__[1], "run",
                          side_effect=lambda: self.fake_estate(task)), \
                patch("src.tasks.AutoDailyTask.DailyRewardsRunner") as runner, \
                patch("src.tasks.AutoDailyTask.record_event"), \
                patch("src.tasks.AutoDailyTask.record_diagnostic"):
            runner.return_value.run.return_value = fake
            self.assertTrue(task.run())
        self.assertEqual(runner.call_args.kwargs["sections"], ["roam", "plan"])
        report = self.saved_report()
        self.assertEqual(report["modules"][1]["outcome"],
                         "roam=nothing_ready; pass=disabled; plan=nothing_ready")

    def test_estate_not_home_is_reported_and_rewards_still_run(self):
        task = self.make_task()
        task.config["Read Only (No Claim)"] = False
        fake = RewardsReport(outcome="completed", returned_home=True, claim_confirmed=True,
                             sections={"roam": "claimed", "pass": "nothing_ready",
                                       "plan": "nothing_ready"})
        with patch.object(AutoDailyTask.__mro__[1], "run",
                          side_effect=lambda: self.fake_estate(task, home=False)), \
                patch("src.tasks.AutoDailyTask.DailyRewardsRunner") as runner, \
                patch("src.tasks.AutoDailyTask.record_event"), \
                patch("src.tasks.AutoDailyTask.record_diagnostic"):
            runner.return_value.run.return_value = fake
            self.assertFalse(task.run())
        runner.assert_called_once()
        self.assertEqual(runner.call_args.kwargs["sections"], ["roam", "pass", "plan"])
        report = self.saved_report()
        self.assertEqual([m["module"] for m in report["modules"]],
                         ["city_estate", "daily_rewards"])
        self.assertEqual(report["modules"][0]["status"], "partial")
        self.assertEqual(report["modules"][1]["status"], "completed")
        self.assertEqual(report["status"], "partial")
        self.assertIn(
            "Step results: City Estate income=partial; Roam rewards=completed; "
            "Detective Pass rewards=completed; Stage Plan rewards=completed.",
            report["message"],
        )
        self.assertNotIn("Skipped remaining daily steps", report["message"])

    def test_step_failure_reason_is_published_beside_the_result_and_cleared_next_run(self):
        from src.daily_plan import step_reason_key, step_state_key

        task = self.make_task()
        task.config["Read Only (No Claim)"] = False
        task.info = {}
        task.info_set = Mock(side_effect=lambda key, value: task.info.__setitem__(key, value))
        failed = RewardsReport(
            outcome="failed", returned_home=True, claim_confirmed=False,
            sections={"roam": "failed", "pass": "nothing_ready", "plan": "nothing_ready"},
            reason="roam: Roam reward was not confirmed.; pass: nothing; plan: nothing",
            reasons={"roam": "Roam reward was not confirmed."},
        )
        with patch.object(AutoDailyTask.__mro__[1], "run",
                          side_effect=lambda: self.fake_estate(task)), \
                patch("src.tasks.AutoDailyTask.DailyRewardsRunner") as runner, \
                patch("src.tasks.AutoDailyTask.record_event"), \
                patch("src.tasks.AutoDailyTask.record_diagnostic"):
            runner.return_value.run.return_value = failed
            self.assertFalse(task.run())
            self.assertEqual(task.info[step_state_key("roam")], "failed")
            self.assertEqual(task.info[step_reason_key("roam")],
                             "Roam reward was not confirmed.")
            # Steps that did not fail keep only their concise state.
            self.assertEqual(task.info[step_state_key("pass")], "completed")
            self.assertEqual(task.info[step_reason_key("pass")], "")
            report = self.saved_report()
            self.assertEqual(report["modules"][1]["reasons"],
                             {"roam": "Roam reward was not confirmed."})

            # The next run must not inherit the previous run's error tooltip.
            runner.return_value.run.return_value = RewardsReport(
                outcome="completed", returned_home=True, claim_confirmed=False,
                sections={"roam": "nothing_ready", "pass": "nothing_ready",
                          "plan": "nothing_ready"},
            )
            self.assertTrue(task.run())
            for name in ("roam", "pass", "plan"):
                self.assertEqual(task.info[step_state_key(name)], "completed")
                self.assertEqual(task.info[step_reason_key(name)], "")


if __name__ == "__main__":
    unittest.main()
