"""Offline tests for automatic training combat, without sending real input."""
from types import SimpleNamespace
import unittest
from unittest.mock import ANY, Mock, patch

import cv2
import numpy as np

from src.activity_nav import load_templates, make_hit
from src.combat_input import CombatInputCoordinator
from src.training_combat import AttackHold, CombatPolicy, CombatState, combat_state
from src.training_flow import EXERCISE, Scene, TrainingFlow, recognize


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class FakeTimer:
    def __init__(self, delay, callback):
        self.delay = delay
        self.callback = callback
        self.cancelled = False
        self.started = False

    def start(self):
        self.started = True

    def cancel(self):
        self.cancelled = True

    def fire(self):
        if not self.cancelled:
            self.callback()


def blank_combat_frame(*, e_lit=False, q_lit=False, dx=0, q_ring=True, q_key=True,
                       q_alt=False, weekly_objective=False):
    """Compose the known HUD patches on a blank 16:9 frame."""
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    templates = load_templates()
    patches = {
        "combat_clock": (900, 163),
        ("combat_objective_weekly" if weekly_objective else "combat_objective"): (78, 254),
        "combat_e_key": (1758 + dx, 887),
        "combat_shift": (1774 + dx, 623),
    }
    if e_lit:
        patches["combat_e_lit"] = (1784 + dx, 845)
    if q_lit:
        if q_key:
            patches["combat_q_key"] = (1649 + dx, 969)
        patches["combat_q_lit"] = (1665 + dx, 935)
    if q_alt:
        patches["combat_q_alt"] = (1673 + dx, 940)
    if q_lit and q_ring:
        # The outer orange ring extends beyond the lit-icon template.  A real
        # ready Q always carries this ring; the cropped template alone is
        # deliberately not enough to authorise an ultimate.
        y, x = 975, 1694 + dx
        yy, xx = np.ogrid[-45:46, -45:46]
        ring = (xx ** 2 + yy ** 2 > 35 ** 2) & (xx ** 2 + yy ** 2 < 44 ** 2)
        icon = frame[y - 45:y + 46, x - 45:x + 46]
        icon[ring] = (40, 100, 240)  # BGR: orange with r-g > 44, g-b > 16
    for key, (x, y) in patches.items():
        template = templates[key]
        height, width = template.shape[:2]
        frame[y:y + height, x:x + width] = template
    return frame


class TestCombatVision(unittest.TestCase):
    def test_real_dodge_and_parry_frames_are_classified(self):
        dodge = cv2.imread("tests/images/combat_16x9_dodge_a.png")
        parry = cv2.imread("tests/images/combat_16x9_resolve_a.png")
        exploration = cv2.imread("tests/images/exploration_hud_16x9.png")
        self.assertIsNotNone(dodge)
        self.assertIsNotNone(parry)
        self.assertIsNotNone(exploration)
        self.assertEqual(combat_state(dodge, make_hit(dodge)), CombatState(dodge=True))
        self.assertEqual(combat_state(parry, make_hit(parry)), CombatState(parry=True))
        self.assertIsNone(combat_state(exploration, make_hit(exploration)))
        self.assertIsNone(combat_state(np.zeros((720, 1280, 3), np.uint8), lambda *_: object()))

    def test_lit_skill_templates_only_classify_with_complete_training_hud(self):
        e_only = blank_combat_frame(e_lit=True)
        self.assertEqual(combat_state(e_only, make_hit(e_only)), CombatState(skill_ready=True))
        q_only = blank_combat_frame(q_lit=True)
        self.assertEqual(
            combat_state(q_only, make_hit(q_only)), CombatState(ultimate_ready=True)
        )
        both = blank_combat_frame(e_lit=True, q_lit=True)
        self.assertEqual(
            combat_state(both, make_hit(both)),
            CombatState(skill_ready=True, ultimate_ready=True),
        )
        # A skill-coloured patch without the timed HUD is never combat evidence.
        incomplete = np.zeros((1080, 1920, 3), np.uint8)
        template = load_templates()["combat_e_lit"]
        incomplete[845:845 + template.shape[0], 1784:1784 + template.shape[1]] = template
        self.assertIsNone(combat_state(incomplete, make_hit(incomplete)))

    @staticmethod
    def spaced_goal(dx=0):
        frame = blank_combat_frame(dx=dx)
        # Scale only the existing goal template to reproduce the spacing mismatch.
        goal = cv2.resize(load_templates()["combat_objective"], None, fx=1.03, fy=1.03)
        frame[254:254 + goal.shape[0], 77:77 + goal.shape[1]] = goal
        return frame

    @staticmethod
    def read_exercise_goal(frame, task, hit):
        task.ocr.reset_mock()
        view = recognize(frame, task, hit, in_run=True, target=EXERCISE)
        task.ocr.assert_called_once_with(frame=ANY, threshold=.80, log=False, screenshot=False)
        return view

    def test_exercise_requires_one_complete_unfinished_goal(self):
        for dx in (0, 60):
            frame = self.spaced_goal(dx)
            hit = make_hit(frame)
            self.assertIsNone(combat_state(frame, hit))
            word = SimpleNamespace(x=120, y=45, width=540, height=75)
            task = SimpleNamespace(ocr=Mock(return_value=[word]))
            for count in (0, 9):
                word.name = f"击败所有敌人：{count}/10"
                view = self.read_exercise_goal(frame, task, hit)
                self.assertEqual(view.page, "battle")
                self.assertEqual(view.exercise_count, count)
                self.assertIsNotNone(combat_state(frame, hit, exercise_count=count))
            for text in ("击败所有敌人:10/10", "击败所有敌人:0/1", "击败所有敌人"):
                word.name = text
                self.assertNotEqual(self.read_exercise_goal(frame, task, hit).page, "battle")
            word.name = "击败所有敌人:0/10"
            task.ocr.return_value = [word, word]
            self.assertNotEqual(self.read_exercise_goal(frame, task, hit).page, "battle")
            frame[510:670, 1750:] = 0
            self.assertIsNone(combat_state(frame, make_hit(frame), exercise_count=0))

    def test_exercise_does_not_read_goals_outside_the_timed_hud(self):
        word = SimpleNamespace(name="击败所有敌人:9/10", x=120, y=45, width=540, height=75)
        task = SimpleNamespace(ocr=Mock(return_value=[word]))
        frame = self.spaced_goal()
        view = recognize(frame, task, make_hit(frame), in_run=True, target="腐化实验")
        self.assertNotEqual(view.page, "battle")
        for roi in (np.s_[140:214, 870:999], np.s_[870:928, 1740:1855]):
            missing = frame.copy()
            missing[roi] = 0
            view = recognize(missing, task, make_hit(missing), in_run=True, target=EXERCISE)
            self.assertNotEqual(view.page, "battle")
        task.ocr.assert_not_called()
        task.ocr.side_effect = RuntimeError("OCR unavailable")
        self.assertEqual(self.read_exercise_goal(frame, task, make_hit(frame)).page, "unknown")

    def test_weekly_objective_only_counts_in_weekly_combat(self):
        frame = blank_combat_frame(weekly_objective=True, e_lit=True)
        # 周本目标整行不同：普通流程不能拿前缀模板放行。
        self.assertIsNone(combat_state(frame, make_hit(frame)))
        self.assertEqual(
            combat_state(frame, make_hit(frame), weekly=True),
            CombatState(skill_ready=True),
        )
        # 周本流程里仍需完整的限时 HUD，不能只凭目标文字。
        incomplete = blank_combat_frame(weekly_objective=True, e_lit=True)
        incomplete[163:163 + load_templates()["combat_clock"].shape[0], 900:900 + load_templates()["combat_clock"].shape[1]] = 0
        self.assertIsNone(combat_state(incomplete, make_hit(incomplete), weekly=True))

    def test_both_observed_skill_layouts_need_full_evidence(self):
        for dx in (0, 60):
            frame = blank_combat_frame(e_lit=True, q_lit=True, dx=dx)
            self.assertEqual(
                combat_state(frame, make_hit(frame)),
                CombatState(skill_ready=True, ultimate_ready=True),
                f"skill layout offset {dx}",
            )
        # A keycap placed between the two known layouts is not permission to act.
        shifted = blank_combat_frame(e_lit=True, q_lit=True, dx=30)
        self.assertIsNone(combat_state(shifted, make_hit(shifted)))

    def test_lit_q_template_needs_ring_keycap_and_no_alternate_art(self):
        cases = {
            "template only without the orange ring": blank_combat_frame(
                q_lit=True, q_ring=False
            ),
            "ring and template without the Q keycap": blank_combat_frame(
                q_lit=True, q_key=False
            ),
            "alternate post-cinematic artwork": blank_combat_frame(
                q_lit=True, q_alt=True
            ),
        }
        for label, frame in cases.items():
            with self.subTest(label):
                self.assertEqual(combat_state(frame, make_hit(frame)), CombatState())

    def test_skill_icon_does_not_authorise_input_without_combat_context(self):
        frame = blank_combat_frame(e_lit=True, q_lit=True)
        identity = load_templates()["combat_shift"].shape
        height, width = identity[:2]
        x, y = 1774, 623
        frame[y:y + height, x:x + width] = 0
        self.assertIsNone(combat_state(frame, make_hit(frame)))


class TestCombatPolicy(unittest.TestCase):
    def setUp(self):
        self.policy = CombatPolicy()
        self.dark = CombatState()

    def test_steady_dark_hud_requests_attack(self):
        self.assertEqual(self.policy.next_action(self.dark, 0), "attack")
        self.assertEqual(self.policy.next_action(self.dark, .03), "attack")

    def test_skill_needs_confirmation_is_consumed_once_and_resets_after_three_dark_frames(self):
        ready = CombatState(skill_ready=True)
        self.assertIsNone(self.policy.next_action(ready, 0))
        self.assertEqual(self.policy.next_action(ready, .03), "skill")
        self.assertIsNone(self.policy.next_action(ready, .07))
        self.assertEqual(self.policy.next_action(ready, .30), "attack")
        self.assertEqual(self.policy.next_action(ready, .40), "attack")  # still consumed
        # One or two dark frames are not enough to interpret as a new cast.
        self.assertEqual(self.policy.next_action(self.dark, .43), "attack")
        self.assertEqual(self.policy.next_action(self.dark, .46), "attack")
        self.assertEqual(self.policy.next_action(self.dark, .48), "attack")
        self.assertIsNone(self.policy.next_action(ready, .49))
        self.assertEqual(self.policy.next_action(ready, .52), "skill")

    def test_ultimate_is_edge_triggered_and_has_priority_over_e(self):
        both = CombatState(skill_ready=True, ultimate_ready=True)
        self.assertIsNone(self.policy.next_action(both, 0))
        self.assertEqual(self.policy.next_action(both, .03), "ultimate")
        self.assertIsNone(self.policy.next_action(both, .08))
        self.assertEqual(self.policy.next_action(both, .30), "skill")
        self.assertIsNone(self.policy.next_action(both, .40))

    def test_prompt_repeats_with_cooldown_but_never_falls_through_to_attack(self):
        parry = CombatState(parry=True)
        self.assertEqual(self.policy.next_action(parry, 0), "parry")
        self.assertIsNone(self.policy.next_action(parry, .05))
        self.assertEqual(self.policy.next_action(parry, .17), "parry")
        dodge = CombatState(dodge=True)
        self.assertEqual(self.policy.next_action(dodge, .20), "dodge")
        self.assertIsNone(self.policy.next_action(dodge, .30))
        self.assertEqual(self.policy.next_action(dodge, .47), "dodge")
        self.assertEqual(self.policy.next_action(self.dark, .70), "attack")

    def test_lost_hud_resets_skill_confirmation_and_never_fires_across_a_gap(self):
        ready = CombatState(skill_ready=True)
        self.assertIsNone(self.policy.next_action(ready, 0))
        self.assertIsNone(self.policy.next_action(None, .03))
        self.assertEqual(self.policy.next_action(self.dark, .06), "attack")
        self.assertIsNone(self.policy.next_action(ready, .10))
        self.assertEqual(self.policy.next_action(ready, .13), "skill")


class TestAttackHold(unittest.TestCase):
    def test_hold_starts_once_renews_only_on_keep_alive_and_timer_releases(self):
        clock = FakeClock()
        timers = []

        def timer_factory(delay, callback):
            timer = FakeTimer(delay, callback)
            timers.append(timer)
            return timer

        task = SimpleNamespace(down=0, up=0)
        hold = AttackHold(
            lambda: setattr(task, "down", task.down + 1),
            lambda: setattr(task, "up", task.up + 1),
            clock=clock, hold_seconds=.24, timer_factory=timer_factory,
        )
        hold.keep_alive()
        self.assertEqual((task.down, task.up, hold.holding), (1, 0, True))
        first = timers[-1]
        self.assertFalse(first.cancelled)

        clock.now += .10
        hold.keep_alive()
        self.assertEqual((task.down, task.up), (1, 0))
        self.assertTrue(first.cancelled)
        current = timers[-1]
        self.assertAlmostEqual(current.delay, .24)

        clock.now += .10  # before the renewed deadline
        current.fire()
        self.assertTrue(hold.holding)
        self.assertTrue(current.cancelled)
        renewed = timers[-1]
        self.assertGreater(renewed.delay, .13)

        clock.now += .24
        renewed.fire()
        self.assertEqual((task.down, task.up, hold.holding), (1, 1, False))
        # A second keep_alive starts a new lease; releasing cancels its timer.
        hold.keep_alive()
        self.assertEqual((task.down, task.up, hold.holding), (2, 1, True))
        hold.release()
        self.assertEqual((task.down, task.up, hold.holding), (2, 2, False))
        hold.release()
        self.assertEqual(task.up, 2)

    def test_stale_timer_callback_cannot_release_a_newer_lease(self):
        clock = FakeClock()
        timers = []

        def timer_factory(delay, callback):
            timer = FakeTimer(delay, callback)
            timers.append(timer)
            return timer

        released = []
        hold = AttackHold(
            lambda: None, lambda: released.append(clock.now),
            clock=clock, hold_seconds=.24, timer_factory=timer_factory,
        )
        hold.keep_alive()
        stale = timers[-1]
        stale.cancelled = False  # even a timer which ignored cancellation
        hold.release()
        hold.keep_alive()
        stale.fire()
        self.assertEqual(released, [0.0])
        self.assertTrue(hold.holding)
        hold.release()
        self.assertEqual(len(released), 2)

    def test_lost_route_releases_and_represses_on_the_same_fresh_frame(self):
        clock = FakeClock()
        timers = []
        calls = []
        current = {"ok": True}

        def timer_factory(delay, callback):
            timer = FakeTimer(delay, callback)
            timers.append(timer)
            return timer

        hold = AttackHold(
            lambda: calls.append("down"), lambda: calls.append("up"),
            clock=clock, hold_seconds=.24, timer_factory=timer_factory,
            is_current=lambda: current["ok"],
        )
        self.assertTrue(hold.keep_alive())
        self.assertEqual(calls, ["down"])
        # The game switched foreground route between two fresh HUD frames.
        current["ok"] = False
        self.assertTrue(hold.keep_alive())
        self.assertEqual(calls, ["down", "up", "down"])
        self.assertTrue(hold.holding)
        self.assertTrue(timers[0].cancelled)
        self.assertFalse(timers[1].cancelled)
        hold.release()
        self.assertEqual(calls, ["down", "up", "down", "up"])

    def test_failed_press_does_not_take_ownership_or_arm_a_deadline(self):
        clock = FakeClock()
        timers, calls = [], []

        def timer_factory(delay, callback):
            timer = FakeTimer(delay, callback)
            timers.append(timer)
            return timer

        hold = AttackHold(
            lambda: calls.append("down") or False,
            lambda: calls.append("up"),
            clock=clock, hold_seconds=.24,
            timer_factory=timer_factory,
        )
        self.assertFalse(hold.keep_alive())
        self.assertFalse(hold.holding)
        self.assertEqual(calls, ["down"])
        self.assertEqual(timers, [])
        self.assertTrue(hold.release())
        self.assertEqual(calls, ["down"])

    def test_failed_release_keeps_the_lease_for_a_later_retry(self):
        clock = FakeClock()
        timers, calls = [], []
        release_ok = {"ok": False}

        def release():
            calls.append("up")
            return release_ok["ok"]

        hold = AttackHold(
            lambda: calls.append("down"),
            release,
            clock=clock, hold_seconds=.24,
            timer_factory=lambda delay, callback: FakeTimer(delay, callback),
            is_current=lambda: False,
        )
        self.assertTrue(hold.keep_alive())
        # Route loss must first lift the old hold.  If the backend refuses the
        # lift, don't issue a second down over the still-owned button.
        self.assertFalse(hold.keep_alive())
        self.assertEqual(calls, ["down", "up"])
        self.assertTrue(hold.holding)
        release_ok["ok"] = True
        self.assertTrue(hold.keep_alive())
        self.assertEqual(calls, ["down", "up", "up", "down"])
        self.assertTrue(hold.holding)


class TestTrainingOwnsCombatInput(unittest.TestCase):
    def _flow(self):
        flow = object.__new__(TrainingFlow)
        flow._holding = False
        flow.task = SimpleNamespace(
            executor=SimpleNamespace(interaction=object()),
            mouse_down=lambda **_: None,
            mouse_up=lambda **_: None,
        )
        return flow

    def test_wrapped_press_without_backend_ownership_does_not_take_the_hold(self):
        flow = self._flow()
        with patch("src.training_flow.supports_mouse_hold_state", return_value=True), \
                patch("src.training_flow.mouse_hold_state", return_value=None):
            self.assertFalse(flow._mouse_down())
        self.assertFalse(flow._holding)

    def test_wrapped_release_keeps_the_hold_until_backend_ownership_is_gone(self):
        flow = self._flow()
        flow._holding = True
        with patch("src.training_flow.supports_mouse_hold_state", return_value=True), \
                patch("src.training_flow.mouse_hold_state", return_value=object()):
            self.assertFalse(flow._mouse_up())
        self.assertTrue(flow._holding)
        with patch("src.training_flow.supports_mouse_hold_state", return_value=True), \
                patch("src.training_flow.mouse_hold_state", return_value=None):
            self.assertTrue(flow._mouse_up())
        self.assertFalse(flow._holding)

    def test_exclusive_training_suspends_trigger_and_blocks_other_combat_tasks(self):
        coordinator = CombatInputCoordinator()

        class Trigger:
            called = 0

            def suspend_attack_for_prompt(self):
                self.called += 1
                return True

        trigger = Trigger()
        owner = object()
        other = object()
        coordinator.bind_attacker(trigger)
        self.assertTrue(coordinator.can_drive(trigger))
        with coordinator.exclusive_input(owner):
            self.assertTrue(coordinator.can_drive(owner))
            self.assertFalse(coordinator.can_drive(trigger))
            self.assertFalse(coordinator.can_drive(other))
            self.assertEqual(trigger.called, 1)
            with coordinator.exclusive_input(owner):
                self.assertEqual(trigger.called, 1)
            self.assertFalse(coordinator.can_drive(trigger))
            with self.assertRaises(RuntimeError):
                with coordinator.exclusive_input(other):
                    pass
        self.assertTrue(coordinator.can_drive(trigger))
        self.assertEqual(trigger.called, 1)


class TestTrainingFightIntegration(unittest.TestCase):
    def test_fight_sends_real_attack_skill_and_prompt_actions_without_lock_click(self):
        clock = FakeClock()
        states = (
            [CombatState(skill_ready=True)] * 2
            + [CombatState()] * 2
            + [CombatState(parry=True), CombatState(dodge=True)]
            + [CombatState(ultimate_ready=True)] * 4
            + [CombatState()] * 10
        )
        events = []
        call_index = {"recognize": 0}
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)

        class Task:
            def __init__(self):
                self.executor = SimpleNamespace(interaction=object())

            def mouse_down(self, key="left"):
                self.assert_key(key)
                events.append(("down", key))

            def mouse_up(self, key="left"):
                self.assert_key(key)
                events.append(("up", key))

            @staticmethod
            def assert_key(key):
                assert key == "left", key

            def send_key(self, key, down_time=.0, after_sleep=.0):
                assert .02 <= down_time <= .1
                events.append(("key", key))

            def log_info(self, message, **kwargs):
                pass

        def recognize(*args, **kwargs):
            idx = call_index["recognize"]
            call_index["recognize"] += 1
            return Scene("reward_walk") if idx >= len(states) else Scene("battle")

        def combat_state_for(_frame, _hit, **kwargs):
            self.assertFalse(kwargs.get("weekly", False))
            return states[call_index["recognize"] - 1]

        flow = object.__new__(TrainingFlow)
        flow.task = Task()
        flow._holding = False
        flow.target = "实战锻炼"
        flow.combat_timeout = 4.0
        flow.clock = clock
        flow.guard = lambda: None
        flow._sleep = clock.sleep
        flow.session = SimpleNamespace(capture=lambda: frame)
        flow._raw_shape = frame.shape

        def right_click(button, hold_seconds=.045, interaction=None, *, stopped=None):
            assert button == "right"
            assert callable(stopped)
            events.append(("click", button))

        with patch("src.training_flow.recognize", side_effect=recognize), patch(
            "src.training_flow.make_hit", return_value=lambda *_: None
        ), patch(
            "src.training_flow.combat_state", side_effect=combat_state_for
        ), patch(
            "src.training_flow.send_lock_click", side_effect=right_click
        ):
            result = flow._fight()

        self.assertEqual(result.page, "reward_walk")
        self.assertEqual(events, [
            ("key", "e"),
            ("click", "right"),
            ("key", "shift"),
            ("key", "q"),
            ("down", "left"),
            ("up", "left"),
        ])
        self.assertFalse(flow._holding)

    def test_fight_returns_postbattle_search_state_without_holding_attack(self):
        clock = FakeClock()
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        events = []

        class Task:
            def __init__(self):
                self.executor = SimpleNamespace(interaction=object())

            def mouse_down(self, key="left"):
                events.append(("down", key))

            def mouse_up(self, key="left"):
                events.append(("up", key))

            def send_key(self, key, down_time=.0, after_sleep=.0):
                events.append(("key", key))

        flow = object.__new__(TrainingFlow)
        flow.task = Task()
        flow._holding = False
        flow.target = "实战锻炼"
        flow.combat_timeout = 4.0
        flow.clock = clock
        flow.guard = lambda: None
        flow._sleep = clock.sleep
        flow.session = SimpleNamespace(capture=lambda: frame)
        flow._raw_shape = frame.shape

        with patch("src.training_flow.recognize", return_value=Scene("reward_scan")), patch(
            "src.training_flow.make_hit", return_value=lambda *_: None
        ):
            result = flow._fight()

        self.assertEqual(result.page, "reward_scan")
        self.assertEqual(events, [])
        self.assertFalse(flow._holding)


if __name__ == "__main__":
    unittest.main()
