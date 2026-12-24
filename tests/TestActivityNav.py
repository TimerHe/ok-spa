"""Offline tests for world/main-menu navigation to Coffee and Redvine."""
from __future__ import annotations

import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from src import activity_nav


class FakeSession:
    def __init__(self):
        self.actions = []
        self.time = 0.0
        self.task = Mock()
        self.logs = []

    def now(self):
        return self.time

    def sleep(self, seconds):
        self.time += max(0.0, float(seconds))

    def screen(self):
        return np.zeros((1080, 1920, 3), dtype=np.uint8)

    def click(self, x, y):
        self.actions.append(("click", x, y))

    def press(self, key):
        self.actions.append(("press", key))

    def key_down(self, key):
        self.actions.append(("down", key))

    def key_up(self, key):
        self.actions.append(("up", key))

    def log(self, message):
        self.logs.append(message)


class TestActivityTemplates(unittest.TestCase):
    def test_all_navigation_templates_are_loaded(self):
        templates = activity_nav.load_templates()
        # 51 navigation templates plus 126 training/combat templates from the
        # same 1920x1080 calibration set, plus the weekly-boss reward glow crop
        # taken from template 57.
        self.assertEqual(len(templates), 178)
        self.assertEqual(activity_nav.missing_templates("coffee"), [])
        self.assertEqual(activity_nav.missing_templates("vine"), [])

    def test_make_hit_requires_reference_resolution(self):
        hit = activity_nav.make_hit(np.zeros((1080, 1920, 3), dtype=np.uint8))
        self.assertIsNone(hit("hud_h", 310, 25, 365, 88))
        wrong = activity_nav.make_hit(np.zeros((1080, 1280, 3), dtype=np.uint8))
        self.assertIsNone(wrong("hud_h", 310, 25, 365, 88))

    def test_make_hit_locates_unique_template_patch(self):
        templates = activity_nav.load_templates()
        key = "hud_h"
        patch = templates[key]
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        left, top = 335, 40
        height, width = patch.shape[:2]
        frame[top:top + height, left:left + width] = patch
        hit = activity_nav.make_hit(frame)
        point = hit(key, 310, 25, 365, 88)
        self.assertIsNotNone(point)
        self.assertEqual(point, (round(left + width / 2), round(top + height / 2)))

    def test_make_hit_rejects_ambiguous_matches(self):
        templates = activity_nav.load_templates()
        key = "hud_h"
        patch = templates[key]
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        height, width = patch.shape[:2]
        frame[40:40 + height, 100:100 + width] = patch
        frame[400:400 + height, 900:900 + width] = patch
        hit = activity_nav.make_hit(frame)
        with self.assertRaises(activity_nav.MultipleMatchesError) as raised:
            hit(key, 80, 25, 1250, 500)
        self.assertIsInstance(raised.exception, activity_nav.NavigationError)

    def test_make_hit_rejects_missing_template_key(self):
        hit = activity_nav.make_hit(np.zeros((1080, 1920, 3), dtype=np.uint8))
        with self.assertRaises(activity_nav.NavigationError):
            hit("no_such_template", 0, 0, 1920, 1080)


class TestActivityObserve(unittest.TestCase):
    def frame(self):
        return np.zeros((1080, 1920, 3), dtype=np.uint8)

    def paste_template(self, frame, templates, name, center):
        patch = templates[name]
        height, width = patch.shape[:2]
        left = round(center[0] - width / 2)
        top = round(center[1] - height / 2)
        frame[top:top + height, left:left + width] = patch
        return round(left + width / 2), round(top + height / 2)

    def vine_scene(self, key_center=(800, 575), prompt_center=(938, 575), marker=True):
        frame = self.frame()
        templates = activity_nav.load_templates()
        centers = {"hud_h": self.paste_template(frame, templates, "hud_h", (335, 50))}
        if marker:
            centers["vine_nav_cards"] = self.paste_template(
                frame, templates, "vine_nav_cards", (900, 130))
            centers["vine_nav_title"] = self.paste_template(
                frame, templates, "vine_nav_title", (900, 180))
        centers["vine_nav_key"] = self.paste_template(
            frame, templates, "vine_nav_key", key_center)
        centers["vine_nav_prompt"] = self.paste_template(
            frame, templates, "vine_nav_prompt", prompt_center)
        return frame, centers

    def test_vine_interact_follows_prompt_shifted_left_by_camera(self):
        frame, centers = self.vine_scene()
        # Issue #37: both prompts sit left of the old fixed key/prompt boxes.
        self.assertLess(centers["vine_nav_key"][0], 911)
        self.assertLess(centers["vine_nav_prompt"][0], 992)
        hit = activity_nav.make_hit(frame)
        self.assertEqual(
            activity_nav.observe("vine", frame, hit, local_only=True),
            ("interact", "f"),
        )

    def test_vine_interact_does_not_require_navigation_marker(self):
        frame, _ = self.vine_scene(marker=False)
        hit = activity_nav.make_hit(frame)
        self.assertEqual(
            activity_nav.observe("vine", frame, hit, local_only=True),
            ("interact", "f"),
        )

    def test_vine_interact_rejects_misaligned_key_at_shifted_prompt(self):
        frame, _ = self.vine_scene(key_center=(820, 575))
        hit = activity_nav.make_hit(frame)
        self.assertIsNone(activity_nav.observe("vine", frame, hit, local_only=True))

    def test_coffee_ready_requires_key_and_prompt_alignment(self):
        frame = self.frame()
        frame[544:587, 1012:1147] = 220
        points = {
            "hud_h": (335, 50),
            "coffee_enter_key": (940, 565),
            "coffee_enter_hint": (1075, 565),
        }
        hit = lambda key, *args, **kwargs: points.get(key)
        self.assertEqual(activity_nav.observe("coffee", frame, hit), ("ready", None))

        points["coffee_enter_hint"] = (1250, 565)
        self.assertIsNone(activity_nav.observe("coffee", frame, hit))

    def test_coffee_travel_requires_map_anchors_and_enabled_button(self):
        frame = self.frame()
        frame[962:1018, 1520:1710] = 220
        points = {
            "coffee_nav_map": (1470, 55),
            "coffee_nav_pin": (150, 250),
            "coffee_nav_location": (1480, 130),
            "coffee_nav_travel": (1600, 990),
        }
        hit = lambda key, *args, **kwargs: points.get(key)
        self.assertEqual(
            activity_nav.observe("coffee", frame, hit, local_only=True),
            ("travel", (1600, 990)),
        )

        frame[962:1018, 1520:1710] = 0
        self.assertIsNone(activity_nav.observe("coffee", frame, hit, local_only=True))

    def test_coffee_approach_requires_aligned_counter_text(self):
        frame = self.frame()
        points = {"hud_h": (335, 50), "coffee_nav_cup": (830, 330),
                  "coffee_nav_counter": (830, 390)}
        hit = lambda key, *args, **kwargs: points.get(key)
        self.assertEqual(
            activity_nav.observe("coffee", frame, hit, local_only=True),
            ("approach", "w"),
        )
        points["coffee_nav_counter"] = (900, 390)
        self.assertIsNone(activity_nav.observe("coffee", frame, hit, local_only=True))

    def test_vine_ready_requires_rose_and_challenge_button(self):
        frame = self.frame()
        points = {
            "vine_title": (180, 65),
            "vine_rose": (360, 390),
            "vine_challenge": (1670, 940),
        }
        hit = lambda key, *args, **kwargs: points.get(key)
        self.assertEqual(
            activity_nav.observe("vine", frame, hit, local_only=True),
            ("ready", None),
        )
        points["vine_challenge"] = None
        self.assertIsNone(activity_nav.observe("vine", frame, hit, local_only=True))

    def test_vine_interact_requires_aligned_prompt(self):
        frame = self.frame()
        frame[544:587, 1012:1147] = 220
        points = {
            "hud_h": (335, 50),
            "vine_nav_cards": (900, 130),
            "vine_nav_title": (900, 180),
            "vine_nav_key": (950, 565),
            "vine_nav_prompt": (1080, 565),
        }
        hit = lambda key, *args, **kwargs: points.get(key)
        self.assertEqual(
            activity_nav.observe("vine", frame, hit, local_only=True),
            ("interact", "f"),
        )
        points["vine_nav_prompt"] = (1080, 600)
        self.assertIsNone(activity_nav.observe("vine", frame, hit, local_only=True))

    def test_home_and_menu_page_detection(self):
        frame = self.frame()
        points = {
            "hud_h": (335, 50),
            "hud_tab": (1830, 1040),
            "hud_esc": (1830, 100),
        }
        hit = lambda key, *args, **kwargs: points.get(key)
        self.assertEqual(
            activity_nav.observe("coffee", frame, hit),
            ("menu", "esc"),
        )
        for guard in ("roam", "todo_training"):
            with self.subTest(guard=guard):
                guarded = {**points, guard: (350, 300)}
                self.assertIsNone(
                    activity_nav.observe("coffee", frame, lambda key, *a, **k: guarded.get(key))
                )

        points = {"menu_anchor": (350, 300), "menu_label": (560, 600),
                  "activity_city": (450, 590)}
        hit = lambda key, *args, **kwargs: points.get(key)
        self.assertEqual(
            activity_nav.observe("coffee", frame, hit),
            ("city", (450, 590)),
        )

    def test_activity_hub_requires_three_aligned_anchors(self):
        frame = self.frame()
        points = {
            "activity_hub": (950, 400),
            "activity_income": (520, 590),
            "activity_insights": (1380, 590),
        }
        hit = lambda key, *args, **kwargs: points.get(key)
        self.assertEqual(
            activity_nav.observe("coffee", frame, hit),
            ("hub", (950, 400)),
        )
        points["activity_insights"] = None
        self.assertIsNone(activity_nav.observe("coffee", frame, hit))

    def test_activity_card_requires_art_and_label(self):
        frame = self.frame()
        points = {
            "activity_coffee": (190, 790),
            "activity_vine": (790, 790),
            "activity_coffee_art": (200, 540),
        }
        hit = lambda key, *args, **kwargs: points.get(key)
        # A clickable card is bright. A dark card is already pressed or masked.
        frame[515:565, 175:225] = 180
        self.assertEqual(
            activity_nav.observe("coffee", frame, hit),
            ("coffee", (200, 540)),
        )
        frame[515:565, 175:225] = 0
        self.assertIsNone(activity_nav.observe("coffee", frame, hit))
        frame[515:565, 175:225] = 180
        points["activity_coffee_art"] = (260, 540)
        self.assertIsNone(activity_nav.observe("coffee", frame, hit))

    def test_coffee_and_redvine_cards_are_clickable_on_real_activity_selection_screen(self):
        frame = cv2.imread("tests/images/activity_hub_16x9.png", cv2.IMREAD_COLOR)
        self.assertIsNotNone(frame)
        self.assertEqual(frame.shape[:2], (1080, 1920))
        hit = activity_nav.make_hit(frame)
        for mode in ("coffee", "vine"):
            with self.subTest(mode=mode):
                self.assertEqual(
                    activity_nav.observe(mode, frame, hit),
                    (mode, hit("activity_" + mode + "_art", *activity_nav.CARD_ART[mode])),
                )


class TestActivityNavigate(unittest.TestCase):
    def test_ensure_ready_leaves_unrecognised_screen_untouched(self):
        session = FakeSession()
        observe = Mock(return_value=None)
        self.assertFalse(activity_nav.ensure_ready("coffee", session, observe_fn=observe))
        self.assertEqual(session.actions, [])
        observe.assert_called_once()
        self.assertEqual(observe.call_args.args[0], "coffee")
        self.assertEqual(observe.call_args.kwargs["local_only"], False)

    def test_ensure_ready_leaves_redvine_ready_screen_untouched(self):
        session = FakeSession()
        observe = Mock(return_value=("ready", None))
        self.assertFalse(activity_nav.ensure_ready("vine", session, observe_fn=observe))
        self.assertEqual(session.actions, [])
        observe.assert_called_once()

    def test_coffee_ready_presses_f_after_two_confirmations(self):
        session = FakeSession()
        calls = []

        def observe(mode, frame, local_only=False):
            calls.append(local_only)
            if len(calls) <= 3:
                return ("ready", None)
            return None

        self.assertTrue(activity_nav.ensure_ready("coffee", session, observe_fn=observe))
        self.assertEqual(session.actions, [("press", "f")])
        self.assertEqual(calls, [False, True, True, True])

    def test_coffee_default_observer_also_confirms_entrance(self):
        session = FakeSession()
        calls = []

        def observe(mode, frame, hit, local_only=False):
            calls.append(local_only)
            return ("ready", None) if len(calls) <= 3 else None

        with patch.object(activity_nav, "observe", side_effect=observe):
            self.assertTrue(activity_nav.ensure_ready("coffee", session))
        self.assertEqual(session.actions, [("press", "f")])
        self.assertEqual(calls, [False, True, True, True])

    def test_coffee_entrance_stops_after_three_unanswered_presses(self):
        session = FakeSession()
        observe = Mock(return_value=("ready", None))
        with self.assertRaises(activity_nav.NavigationError) as raised:
            activity_nav.ensure_ready("coffee", session, observe_fn=observe)
        self.assertIn("咖啡工坊入口未响应", str(raised.exception))
        self.assertEqual(session.actions, [("press", "f"), ("press", "f"), ("press", "f")])

    def test_ensure_ready_navigates_from_home_and_then_runs(self):
        session = FakeSession()
        seen = []

        def observe(mode, frame, local_only=False):
            seen.append((mode, local_only))
            return ("menu", "esc") if len(seen) <= 4 else ("ready", None)

        self.assertTrue(activity_nav.ensure_ready("vine", session, observe_fn=observe))
        self.assertEqual(session.actions, [("press", "esc")])
        self.assertEqual(seen[0], ("vine", False))

    def test_ensure_ready_raises_on_navigation_failure(self):
        session = FakeSession()
        observe = Mock(return_value=("menu", "esc"))
        with self.assertRaises(activity_nav.NavigationError) as raised:
            activity_nav.ensure_ready("coffee", session, observe_fn=observe)
        self.assertIn("打开主菜单后未确认下一步", str(raised.exception))

    def test_coffee_navigation_happy_path(self):
        session = FakeSession()
        states = ["menu", "city", "hub", "coffee", "travel", "approach", "interact", "ready"]
        index = {"value": 0}
        handled = {"length": 0}

        def observe(mode, frame, local_only=False):
            current = states[index["value"]]
            return ("ready", None) if current == "ready" else (current, {
                "menu": "esc", "city": (450, 590), "hub": (950, 400),
                "coffee": (200, 540), "travel": (1600, 990),
                "approach": "w", "interact": "f",
            }[current])

        def screen():
            current = states[index["value"]]
            terminal = {
                "menu": ("press", "esc"),
                "city": ("click", 450, 590),
                "hub": ("click", 950, 400),
                "coffee": ("click", 200, 540),
                "travel": ("click", 1600, 990),
                "approach": ("up", "w"),
                "interact": ("up", "f"),
            }.get(current)
            if (len(session.actions) > handled["length"]
                    and terminal is not None and session.actions[-1] == terminal):
                if index["value"] < len(states) - 1:
                    index["value"] += 1
                handled["length"] = len(session.actions)
            return None

        session.screen = screen
        self.assertIsNone(
            activity_nav.navigate("coffee", ("menu", "esc"), session, observe_fn=observe)
        )
        self.assertIn(("press", "esc"), session.actions)
        self.assertIn(("click", 450, 590), session.actions)
        self.assertIn(("click", 950, 400), session.actions)
        self.assertIn(("click", 200, 540), session.actions)
        self.assertIn(("click", 1600, 990), session.actions)
        self.assertIn(("down", "w"), session.actions)
        self.assertIn(("up", "w"), session.actions)
        self.assertIn(("down", "f"), session.actions)
        self.assertIn(("up", "f"), session.actions)

    def test_navigation_stops_when_interaction_prompt_never_appears(self):
        session = FakeSession()
        observe = Mock(return_value=("approach", "w"))
        reason = activity_nav.navigate("coffee", ("approach", "w"), session, observe_fn=observe)
        self.assertEqual(reason, "未找到活动交互提示，已停止前进")
        self.assertEqual(sum(1 for action in session.actions if action == ("down", "w")), 8)
        self.assertEqual(session.actions[-1], ("up", "w"))

    def test_walk_holds_grow_and_release_early_when_target_disappears(self):
        session = FakeSession()
        holds = []
        held_at = {}

        def key_down(key):
            session.actions.append(("down", key))
            if key == "w":
                held_at[key] = session.time

        def key_up(key):
            session.actions.append(("up", key))
            if key == "w":
                holds.append(round(session.time - held_at[key], 6))

        session.key_down = key_down
        session.key_up = key_up
        lost_once = {"value": False}

        def observe(mode, frame, local_only=False):
            if (not lost_once["value"]
                    and sum(action == ("down", "w") for action in session.actions) == 5):
                lost_once["value"] = True
                return None
            return ("approach", "w")

        reason = activity_nav.navigate(
            "coffee", ("approach", "w"), session, observe_fn=observe
        )
        self.assertEqual(reason, "未找到活动交互提示，已停止前进")
        # The fifth hold sees the prompt disappear on its first frame poll, so
        # W is released after one poll instead of waiting out the 0.36s tier.
        self.assertEqual(holds, [0.12, 0.12, 0.22, 0.22, 0.05, 0.12, 0.12, 0.22])
        self.assertEqual(session.actions[-1], ("up", "w"))

    def test_walk_releases_immediately_when_state_changes_mid_hold(self):
        session = FakeSession()
        held_at = {}
        holds = []

        def key_down(key):
            session.actions.append(("down", key))
            if key == "w":
                held_at[key] = session.time

        def key_up(key):
            session.actions.append(("up", key))
            if key == "w":
                holds.append(round(session.time - held_at[key], 6))

        session.key_down = key_down
        session.key_up = key_up
        changed = {"value": False}

        def observe(mode, frame, local_only=False):
            if changed["value"]:
                return ("interact", "f")
            if (sum(action == ("down", "w") for action in session.actions) == 1
                    and "w" in held_at
                    and session.time - held_at["w"] >= 0.10):
                changed["value"] = True
                return ("interact", "f")
            return ("approach", "w")

        reason = activity_nav.navigate(
            "coffee", ("approach", "w"), session, observe_fn=observe
        )
        self.assertIn("未确认", reason)
        self.assertEqual(holds[0], 0.1)
        self.assertIn(("down", "f"), session.actions)
        self.assertIn(("up", "f"), session.actions)

    def test_walk_hold_ladder_is_bounded_at_the_longest_tier(self):
        self.assertEqual(activity_nav.WALK_HOLD_TIERS, (0.12, 0.22, 0.36))
        self.assertEqual(activity_nav.walk_hold_seconds(-1), 0.12)
        self.assertEqual(
            [activity_nav.walk_hold_seconds(step) for step in range(8)],
            [0.12, 0.12, 0.22, 0.22, 0.36, 0.36, 0.36, 0.36],
        )

    def test_navigation_rejects_target_outside_known_button_area(self):
        session = FakeSession()

        def observe(mode, frame, local_only=False):
            if not any(action[0] == "press" for action in session.actions):
                return ("menu", "esc")
            return ("city", (1900, 100))

        reason = activity_nav.navigate("coffee", ("menu", "esc"), session, observe_fn=observe)
        self.assertEqual(reason, "活动导航按钮位置异常")
        self.assertEqual(session.actions, [("press", "esc")])

    def test_navigation_times_out_without_confirmed_transition(self):
        session = FakeSession()
        observe = Mock(return_value=("menu", "esc"))
        reason = activity_nav.navigate("coffee", ("menu", "esc"), session, observe_fn=observe)
        self.assertIn("打开主菜单后未确认下一步", reason)

    def test_navigation_missing_templates_is_reported(self):
        session = FakeSession()
        with patch.object(activity_nav, "missing_templates", return_value=["hud_h"]):
            reason = activity_nav.navigate("vine", ("menu", "esc"), session,
                                           observe_fn=Mock(return_value=("ready", None)))
        self.assertIn("hud_h", reason)
        self.assertEqual(session.actions, [])

    def test_guard_exception_releases_held_key(self):
        session = FakeSession()
        observe = Mock(return_value=("approach", "w"))

        def guard():
            if any(action == ("down", "w") for action in session.actions):
                raise RuntimeError("focus lost")

        with self.assertRaises(RuntimeError):
            activity_nav.navigate("coffee", ("approach", "w"), session,
                                  guard=guard, observe_fn=observe)
        self.assertEqual(session.actions[-1], ("up", "w"))

if __name__ == "__main__":
    unittest.main()
