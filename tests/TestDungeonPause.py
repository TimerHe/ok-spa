import unittest
from unittest.mock import Mock, patch

import numpy as np
from ok import Box
from ok.task.exceptions import TaskDisabledException

from src import dungeon_pause, keybindings
from src.dungeon_pause import (EXIT_CLICKS, PauseEscapeError, PauseMenu,
                               escape, exit_confirm, inspect, leave,
                               pause_menu, read_overlay, read_words)
from src.estate import (CITY, ESTATE, HOME, MENU, UNKNOWN, EstateAction,
                        EstateReading, EstateRun, EstateView)
from src.estate_reader import EstateReader
from src.tasks.AutoEstateTask import AutoEstateTask

TAG_PAUSE = 1
TAG_DIALOG = 2
TAG_WORLD = 3
TAG_HUD = 4


def frame(tag):
    image = np.zeros((1080, 1920, 3), dtype=np.uint8)
    image[:] = tag
    return image


def box(x, y, name, width=40, height=20):
    return Box(x, y, width, height, 0.95, name)


# Reference ROI size (height, width) -> (region x, region y,
# [(text, centre x, centre y, box w, box h), ...]) in 1920x1080 space.
_REF_BOXES = {
    (200, 520): (0, 10, [("暂停中", 120, 95, 120, 30)]),
    (220, 480): (40, 820, [("继续", 130, 935, 100, 30), ("退出副本", 150, 1005, 140, 30)]),
    (160, 280): (1640, 900, [("脱离卡死", 1760, 985, 160, 30)]),
    (120, 280): (1640, 940, [("功能轮盘", 1760, 1005, 160, 30)]),
    (110, 200): (0, 30, [("ESC", 55, 70, 50, 20)]),
}


def pause_ocr(frame=None, **kwargs):
    """Fake OCR that answers by frame tag and ROI geometry at any 16:9 size."""
    if frame is None:
        return []
    tag = int(frame[0, 0, 0])
    height, width = frame.shape[:2]
    if tag in (TAG_PAUSE, TAG_HUD):
        keys = ((200, 520), (220, 480), (160, 280)) if tag == TAG_PAUSE else ((120, 280), (110, 200))
        match = None
        best = 99
        for key in keys:
            scale = width / key[1]
            difference = abs(round(key[0] * scale) - height)
            if difference <= 2 and difference < best:
                match, best = (key, scale), difference
        if match is None:
            return []
        (_, _), scale = match
        rx, ry, boxes = _REF_BOXES[match[0]]
        ox, oy = round(rx * scale), round(ry * scale)
        out = []
        for name, ref_x, ref_y, bw, bh in boxes:
            cx = ref_x * scale - ox
            cy = ref_y * scale - oy
            out.append(Box(cx - bw * scale / 2, cy - bh * scale / 2,
                           bw * scale, bh * scale, 0.95, name))
        return out
    if tag == TAG_DIALOG:
        if width < 1000:
            return []
        sx = width / 1920.0
        sy = height / 1080.0
        return [Box(700 * sx, 600 * sy, 80 * sx, 30 * sy, 0.95, "取消"),
                Box(900 * sx, 600 * sy, 80 * sx, 30 * sy, 0.95, "确定")]
    return []


def make_ocr_task(ocr):
    task = Mock()
    task.ocr = Mock(side_effect=ocr)
    return task


def pause_words():
    return [("暂停中", 120, 95), ("继续", 130, 935), ("退出副本", 150, 1005),
            ("脱离卡死", 1760, 985)]


class TestPauseWords(unittest.TestCase):
    def test_complete_overlay_yields_the_exit_button(self):
        menu = pause_menu(pause_words())
        self.assertEqual(menu, PauseMenu(point=(150, 1005)))

    def test_continue_alone_is_enough_as_a_companion(self):
        words = [("暂停中", 120, 95), ("继续", 130, 935), ("退出副本", 150, 1005)]
        self.assertEqual(pause_menu(words).point, (150, 1005))

    def test_incomplete_or_ambiguous_overlays_never_become_a_target(self):
        self.assertIsNone(pause_menu([("继续", 130, 935), ("退出副本", 150, 1005), ("脱离卡死", 1760, 985)]))
        self.assertIsNone(pause_menu([("暂停中", 120, 95), ("退出副本", 150, 1005)]))
        self.assertIsNone(pause_menu(pause_words() + [("退出副本", 150, 1005)]))
        self.assertIsNone(pause_menu([("暂停中", 120, 95), ("继续", 130, 935), ("退出副本", 600, 1005)]))
        self.assertIsNone(pause_menu([("暂停中", 120, 95), ("继续", 130, 935), ("退出副本", 150, 800)]))
        self.assertIsNone(pause_menu([("暂停中", 120, 95), ("暂停中", 400, 150), ("继续", 130, 935),
                                      ("退出副本", 150, 1005)]))
        self.assertIsNone(pause_menu([]))

    def test_exit_confirm_requires_one_cancel_left_of_one_confirm_on_the_same_row(self):
        self.assertEqual(exit_confirm([("确定", 940, 615), ("取消", 740, 615)]), (940, 615))
        self.assertIsNone(exit_confirm([("确定", 740, 615), ("取消", 940, 615)]))
        self.assertIsNone(exit_confirm([("确定", 940, 615), ("取消", 740, 700)]))
        self.assertIsNone(exit_confirm([("确定", 940, 615)]))
        self.assertIsNone(exit_confirm([("确定", 940, 615), ("确定", 1000, 615), ("取消", 740, 615)]))
        self.assertIsNone(exit_confirm([("取消", 740, 615)]))
        self.assertIsNone(exit_confirm([]))


class TestPauseReader(unittest.TestCase):
    def test_read_overlay_uses_the_three_observable_regions(self):
        task = make_ocr_task(pause_ocr)
        self.assertEqual(read_overlay(task, frame(TAG_PAUSE)), PauseMenu(point=(150, 1005)))
        self.assertIsNone(read_overlay(task, frame(TAG_WORLD)))
        self.assertIsNone(read_overlay(task, frame(TAG_HUD)))
        self.assertIsNone(read_overlay(task, frame(TAG_DIALOG)))

    def test_overlay_needs_a_title_before_the_menu_is_even_read(self):
        task = make_ocr_task(lambda frame=None, **kwargs: [])
        self.assertIsNone(read_overlay(task, frame(TAG_PAUSE)))
        self.assertEqual(task.ocr.call_count, 1)  # only the title region was scanned

    def test_inspect_separates_the_pause_menu_from_the_instance_hud(self):
        task = make_ocr_task(pause_ocr)
        overlay = inspect(task, frame(TAG_PAUSE))
        self.assertEqual((overlay.kind, overlay.point), ("pause", (150, 1005)))
        overlay = inspect(task, frame(TAG_HUD))
        self.assertEqual((overlay.kind, overlay.point), ("instance", None))
        self.assertIsNone(inspect(task, frame(TAG_WORLD)))
        self.assertIsNone(inspect(task, frame(TAG_DIALOG)))

    def test_regions_scale_with_the_captured_frame_and_points_stay_in_reference_space(self):
        calls = [
            [box(30, 30, "暂停中", 60, 15)],
            [box(20, 50, "继续", 50, 15), box(20, 85, "退出副本", 70, 15)],
            [box(10, 10, "脱离卡死", 60, 15)],
        ]
        task = make_ocr_task(lambda frame=None, **kwargs: calls.pop(0))
        menu = read_overlay(task, np.zeros((720, 1280, 3), dtype=np.uint8))
        self.assertIsNotNone(menu)
        self.assertAlmostEqual(menu.point[0], 123, delta=2)
        self.assertAlmostEqual(menu.point[1], 959, delta=2)

    def test_read_words_returns_reference_space_centres(self):
        task = make_ocr_task(lambda frame=None, **kwargs: [box(10, 20, "退出副本", 60, 20)])
        words = read_words(task, np.zeros((1080, 1920, 3), dtype=np.uint8),
                           dungeon_pause.MENU_REGION)
        self.assertEqual(words, [("退出副本", 80, 850)])


class TestEstateReaderPause(unittest.TestCase):
    def make_reader(self, tag):
        class Task:
            def next_frame(self):
                return frame(tag)

            def ocr(self, frame=None, **kwargs):
                return pause_ocr(frame=frame, **kwargs)

        return EstateReader(Task())

    def test_pause_overlay_is_a_pause_reading_with_one_exit_button(self):
        reader = self.make_reader(TAG_PAUSE)
        reading = reader.read()
        self.assertEqual(reading.reason, "pause")
        self.assertEqual(reading.view.page, UNKNOWN)
        self.assertEqual(reading.buttons, {"退出副本": (150, 1005)})

    def test_world_and_hud_frames_are_not_pause_readings(self):
        for tag in (TAG_WORLD, TAG_HUD, TAG_DIALOG):
            reader = self.make_reader(tag)
            self.assertNotEqual(reader.read().reason, "pause")


class TestPauseEscape(unittest.TestCase):
    def make_task(self):
        return make_ocr_task(pause_ocr)

    def test_clicks_exit_then_confirm_and_returns_when_the_world_is_observed(self):
        task = self.make_task()
        clicks = []
        frames = [frame(TAG_DIALOG), frame(TAG_WORLD)]

        def capture():
            return frames.pop(0)

        result = escape(
            task, frame(TAG_PAUSE), capture=capture,
            click=lambda x, y: clicks.append((x, y)),
            wait=lambda seconds: None, clock=lambda: 0.0,
            world=lambda image: int(image[0, 0, 0]) == TAG_WORLD,
        )
        self.assertTrue(result)
        self.assertEqual(clicks, [(150, 1005), (940, 615)])

    def test_never_clicks_when_the_frame_is_not_the_pause_overlay(self):
        task = self.make_task()
        clicks = []
        result = escape(
            task, frame(TAG_HUD), capture=lambda: frame(TAG_WORLD),
            click=lambda x, y: clicks.append((x, y)),
            wait=lambda seconds: None, clock=lambda: 0.0,
            world=lambda image: True,
        )
        self.assertFalse(result)
        self.assertEqual(clicks, [])

    def test_exit_clicks_are_bounded_and_timeout_raises(self):
        task = self.make_task()
        clicks = []
        now = [0.0]

        def wait(seconds):
            now[0] += seconds

        with self.assertRaises(PauseEscapeError):
            escape(
                task, frame(TAG_PAUSE), capture=lambda: frame(TAG_PAUSE),
                click=lambda x, y: clicks.append((x, y)),
                wait=wait, clock=lambda: now[0],
                world=lambda image: False, timeout=1.0,
            )
        self.assertEqual(clicks, [(150, 1005)] * EXIT_CLICKS)

    def test_an_unconfirmed_dialog_is_not_clicked(self):
        def confirm_only(frame=None, **kwargs):
            if frame is not None and frame.shape[:2] == (1080, 1920):
                return [box(900, 600, "确定", 80, 30)]
            return pause_ocr(frame=frame, **kwargs)

        task = make_ocr_task(confirm_only)
        clicks = []
        now = [0.0]

        def wait(seconds):
            now[0] += seconds

        with self.assertRaises(PauseEscapeError):
            escape(
                task, frame(TAG_PAUSE), capture=lambda: frame(TAG_DIALOG),
                click=lambda x, y: clicks.append((x, y)),
                wait=wait, clock=lambda: now[0],
                world=lambda image: False, timeout=0.5,
            )
        self.assertEqual(clicks, [(150, 1005)])

    def test_guard_runs_before_every_click(self):
        task = self.make_task()
        calls = []

        def guard():
            calls.append("guard")
            raise RuntimeError("stop")

        with self.assertRaises(RuntimeError):
            escape(
                task, frame(TAG_PAUSE), capture=lambda: frame(TAG_PAUSE),
                click=lambda x, y: calls.append("click"),
                wait=lambda seconds: None, clock=lambda: 0.0,
                world=lambda image: False,
                guard=guard,
            )
        self.assertEqual(calls, ["guard"])


READY = EstateView(ESTATE, amount=(33, 0), rate=(1, 0), balance=(90, 40), available=True)


def reading(view, buttons=None, reason=""):
    return EstateReading(view, buttons or {}, reason)


PAUSE_READING = reading(EstateView(), {dungeon_pause.PAUSE_EXIT: (150, 1005)}, "pause")
HOME_READING = reading(EstateView(HOME))
MENU_READING = reading(EstateView(MENU), {"城中动向": (438, 542)})
CITY_READING = reading(EstateView(CITY), {"地产": (500, 500)})
ESTATE_READING = reading(READY)
CLAIM_READING = reading(READY, {"当前可领取": (371, 120)})


class ScriptedReader:
    """Serves scripted readings for ``read`` and classifies frames for ``read_image``."""

    def __init__(self, script):
        self.script = list(script)
        self.last_image = None
        self.last_geometry = None
        self.threshold = 0.75

    def read(self):
        item = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        if item.reason == "pause":
            self.last_image = frame(TAG_PAUSE)
        else:
            self.last_image = frame(TAG_WORLD)
        return item

    def read_image(self, image):
        tag = int(image[0, 0, 0])
        if tag == TAG_PAUSE:
            return PAUSE_READING
        if tag == TAG_WORLD:
            return HOME_READING
        return reading(EstateView(), reason="page_unrecognized")


class TestAutoEstateTaskPause(unittest.TestCase):
    def make_task(self, script):
        task = AutoEstateTask(Mock(), None)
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
        task._input_guard_check = Mock(return_value=Mock(ok=True))
        task.ocr = Mock(side_effect=pause_ocr)
        task._reader = ScriptedReader(script)
        return task

    def run_task(self, task):
        with patch("src.tasks.AutoEstateTask.EstateReader", return_value=task._reader), \
                patch("src.tasks.AutoEstateTask.record_event"), \
                patch("src.tasks.AutoEstateTask.record_diagnostic"):
            return task.run()

    def test_pause_overlay_at_start_is_left_then_the_read_only_flow_completes(self):
        script = [
            PAUSE_READING, HOME_READING,
            HOME_READING, HOME_READING, HOME_READING,
            MENU_READING, MENU_READING, MENU_READING,
            CITY_READING, CITY_READING, CITY_READING,
            ESTATE_READING, ESTATE_READING, ESTATE_READING,
            CITY_READING, CITY_READING, CITY_READING,
            MENU_READING, MENU_READING, MENU_READING,
            HOME_READING, HOME_READING,
        ]
        task = self.make_task(script)
        self.assertTrue(self.run_task(task))
        clicks = task.click_relative.call_args_list
        self.assertEqual(len(clicks), 3)
        self.assertEqual(clicks[0].args, (150 / 1920, 1005 / 1080))
        self.assertEqual(clicks[0].kwargs, {"after_sleep": 0.35})
        self.assertEqual(task.send_key.call_count, 4)
        self.assertTrue(all(call.args[0] == keybindings.key_for("back")
                            for call in task.send_key.call_args_list))
        report = task.info_set.call_args.args[1]
        self.assertIn("Left the story-instance pause overlay", report)

    def test_pause_after_the_claim_stops_without_any_further_input(self):
        script = [
            HOME_READING, HOME_READING, HOME_READING,
            MENU_READING, MENU_READING, MENU_READING,
            CITY_READING, CITY_READING, CITY_READING,
            CLAIM_READING, CLAIM_READING, CLAIM_READING, CLAIM_READING,
            PAUSE_READING,
        ]
        task = self.make_task(script)
        task.config["Read Only (No Claim)"] = False
        self.assertFalse(self.run_task(task))
        self.assertEqual(task.click_relative.call_count, 3)
        task.click_relative.assert_called_with(371 / 1920, 120 / 1080, after_sleep=0.35)
        self.assertEqual(task.send_key.call_count, 1)
        report = task.info_set.call_args.args[1]
        self.assertIn("after the income claim", report)
        self.assertIn("no retry was made", report)

    def test_pause_exit_is_not_clicked_when_the_window_is_not_foreground(self):
        task = self.make_task([PAUSE_READING])
        task.config["Step Timeout (s)"] = 0.02
        task._is_foreground = lambda: False
        self.assertFalse(self.run_task(task))
        task.click_relative.assert_not_called()
        task.send_key.assert_not_called()
        report = task.info_set.call_args.args[1]
        self.assertIn("not in the foreground", report)

    def test_stop_while_the_pause_overlay_is_shown_ends_without_more_input(self):
        task = self.make_task([PAUSE_READING])
        stopped = iter([False, False, True, True, True])
        task.exit_is_set = Mock(side_effect=lambda: next(stopped))
        with self.assertRaises(TaskDisabledException):
            self.run_task(task)
        task.click_relative.assert_called_once_with(150 / 1920, 1005 / 1080, after_sleep=0.35)
        task.send_key.assert_not_called()

    def test_send_error_while_leaving_the_pause_overlay_stops_without_retry(self):
        task = self.make_task([PAUSE_READING])
        task.click_relative = Mock(side_effect=RuntimeError("boom"))
        self.assertFalse(self.run_task(task))
        task.click_relative.assert_called_once()
        report = task.info_set.call_args.args[1]
        self.assertIn("stopped without retrying", report)

    def test_a_plain_frame_never_gets_a_pause_click(self):
        task = self.make_task([HOME_READING])
        task._reader.read = Mock(return_value=reading(EstateView(), reason="aspect"))
        self.assertFalse(self.run_task(task))
        task.click_relative.assert_not_called()
        task.send_key.assert_not_called()


class TestPauseLeave(unittest.TestCase):
    def make_task(self):
        return make_ocr_task(pause_ocr)

    def test_leave_from_the_instance_hud_presses_escape_then_clicks_exit_and_confirm(self):
        task = self.make_task()
        clicks, presses = [], []
        frames = [frame(TAG_PAUSE), frame(TAG_DIALOG), frame(TAG_WORLD)]

        def capture():
            return frames[0] if len(frames) == 1 else frames.pop(0)

        result = leave(
            task, frame(TAG_HUD), capture=capture,
            click=lambda x, y: clicks.append((x, y)),
            press=lambda: presses.append("back"),
            wait=lambda seconds: None, clock=lambda: 0.0,
            world=lambda image: int(image[0, 0, 0]) == TAG_WORLD,
        )
        self.assertTrue(result)
        self.assertEqual(presses, ["back"])
        self.assertEqual(clicks, [(150, 1005), (940, 615)])

    def test_leave_does_nothing_when_neither_overlay_is_shown(self):
        task = self.make_task()
        clicks, presses = [], []
        result = leave(
            task, frame(TAG_WORLD), capture=lambda: frame(TAG_WORLD),
            click=lambda x, y: clicks.append((x, y)),
            press=lambda: presses.append("back"),
            wait=lambda seconds: None, clock=lambda: 0.0,
            world=lambda image: int(image[0, 0, 0]) == TAG_WORLD,
        )
        self.assertFalse(result)
        self.assertEqual((clicks, presses), ([], []))

    def test_leave_never_clicks_when_escape_does_not_open_the_pause_menu(self):
        task = self.make_task()
        now = [0.0]

        def wait(seconds):
            now[0] += seconds

        with self.assertRaises(PauseEscapeError):
            leave(
                task, frame(TAG_HUD), capture=lambda: frame(TAG_HUD),
                click=lambda x, y: self.fail("no click expected"),
                press=lambda: None, wait=wait, clock=lambda: now[0],
                world=lambda image: False, timeout=1.0,
            )


class TestRewardsPauseWiring(unittest.TestCase):
    def test_home_leaves_the_story_instance_pause_overlay_before_reading_pages(self):
        from src.daily_rewards import DailyRewardsRunner
        from tests.TestDailyRewards import FakeSession

        task = make_ocr_task(pause_ocr)
        frames = [frame(TAG_PAUSE), frame(TAG_DIALOG), frame(TAG_WORLD)]

        class WorldReader:
            def world(self, g):
                return int(g[0, 0]) == TAG_WORLD

            def scene(self, image):
                return ""

            class tpl:
                @staticmethod
                def visible(g, name):
                    return False

            def is_menu(self, g):
                return False

        session = FakeSession(frames[0], task=task)
        session.capture = lambda: frames[0] if len(frames) == 1 else frames.pop(0)
        runner = DailyRewardsRunner(session, reader=WorldReader(),
                                    stability_timeout=0.05, poll=0.001)
        self.assertTrue(runner._home())
        self.assertEqual(len(session.clicks), 2)
        # The 1280x720 reader rounds recovered reference points to whole pixels.
        self.assertLessEqual(abs(session.clicks[0][0] - 150), 1)
        self.assertEqual(session.clicks[0][1], 1005)
        self.assertEqual(session.clicks[1], (940, 615))
        self.assertEqual(session.keys, [])


class TestTrainingPauseWiring(unittest.TestCase):
    def make_flow(self, task):
        from src.training_flow import TrainingFlow
        from tests.TestDailyRewards import FakeSession

        session = FakeSession(frame(TAG_PAUSE))
        return TrainingFlow(task, session, "实战锻炼", lambda: None), session

    def test_sample_recognizes_the_pause_overlay_and_the_instance_hud(self):
        from src.training_flow import Scene

        task = make_ocr_task(pause_ocr)
        flow, session = self.make_flow(task)
        with patch("src.training_flow.make_hit", return_value=lambda image: None), \
                patch("src.training_flow.recognize", return_value=Scene()), \
                patch("src.training_flow.navigation_scene", return_value=Scene()):
            session.frame = frame(TAG_PAUSE)
            view = flow.sample()
            self.assertEqual(view.page, "pause")
            self.assertLessEqual(abs(view.point[0] - 150), 1)
            self.assertEqual(view.point[1], 1005)
            session.frame = frame(TAG_HUD)
            view = flow.sample()
            self.assertEqual((view.page, view.point), ("instance", None))

    def test_goto_list_leaves_a_story_instance_and_continues_from_the_world(self):
        from unittest.mock import Mock

        from src.training_flow import Scene

        task = make_ocr_task(pause_ocr)
        flow, session = self.make_flow(task)
        flow.wait = Mock(side_effect=[
            Scene("pause", point=(150, 1005)),
            Scene("world"),
            Scene("roam", point=(650, 238)),
            Scene("list", energy=(90, 0)),
        ])
        flow._leave_instance = Mock()
        view = flow.goto_list()
        self.assertEqual((view.page, view.energy), ("list", (90, 0)))
        flow._leave_instance.assert_called_once_with()
        self.assertEqual(session.keys, ["f2"])
        self.assertEqual(len(session.clicks), 1)


if __name__ == "__main__":
    unittest.main()
