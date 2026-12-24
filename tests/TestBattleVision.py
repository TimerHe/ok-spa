import unittest
from pathlib import Path

import cv2
import numpy as np

from src.battle_vision import (
    DEFAULT_PROMPT_REGION,
    LEGACY_PROMPT_REGION,
    find_combat_hud,
    find_dodge_prompt,
    find_locked_marker,
    find_pending_marker,
    find_prompt,
    find_resolve_prompt,
    prompt_region_from_config,
)


IMAGES = Path(__file__).resolve().parent / "images"
FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _read(name):
    frame = cv2.imread(str(IMAGES / name), cv2.IMREAD_COLOR)
    if frame is None:
        raise FileNotFoundError(IMAGES / name)
    return frame


def _read_fixture(name):
    frame = cv2.imread(str(FIXTURES / name), cv2.IMREAD_COLOR)
    if frame is None:
        raise FileNotFoundError(FIXTURES / name)
    return frame


class TestBattleVision(unittest.TestCase):
    def test_resolve_prompt_survives_compressed_video_capture(self):
        # A frame from the player's 1920x1080 QQ recording.  The old tight
        # high-pass scored this visible prompt at about 0.59, just under the
        # unchanged 0.60 threshold, so AutoResolveTask never clicked.
        frame = _read_fixture("recorded_resolve_1920x1080.jpg")
        found = find_resolve_prompt(frame)
        self.assertIsNotNone(found)
        self.assertEqual(found.kind, "resolve")
        self.assertEqual((found.frame_width, found.frame_height), (1920, 1080))
        self.assertGreater(found.confidence, 0.65)
        self.assertEqual((found.x, found.y, found.width, found.height), (940, 690, 47, 61))
        self.assertIsNone(find_dodge_prompt(frame))

    def test_blank_and_red_frames_have_no_target(self):
        blank = np.zeros((300, 400, 3), dtype=np.uint8)
        self.assertIsNone(find_locked_marker(blank))
        self.assertIsNone(find_pending_marker(blank))
        self.assertIsNone(find_locked_marker(None))
        self.assertIsNone(find_pending_marker(None))
        self.assertIsNone(find_locked_marker(np.zeros((0, 0, 3), dtype=np.uint8)))
        red_hud = blank.copy()
        cv2.circle(red_hud, (200, 150), 14, (0, 0, 255), -1)
        self.assertIsNone(find_locked_marker(red_hud))
        self.assertIsNone(find_pending_marker(red_hud))

    def test_pending_screenshot_has_icon_but_never_a_confirmed_lock(self):
        frame = _read("auto_battle_pending.png")
        self.assertIsNone(find_locked_marker(frame))
        marker = find_pending_marker(frame)
        self.assertIsNotNone(marker)
        self.assertGreater(marker.confidence, 0.70)
        self.assertEqual((marker.frame_width, marker.frame_height), (2304, 1440))
        # The annotated pending-target box is (674, 536, 48, 44); the clean
        # 20x20 pending-dot template is centred on the same icon at (701, 556).
        self.assertAlmostEqual(marker.center_x, 701 / 2304, places=4)
        self.assertAlmostEqual(marker.center_y, 556 / 1440, places=4)

    def test_small_neutral_dot_on_enemy_is_detected_for_auto_lock(self):
        # Regression frame reported by the player: the old 48x48 background-
        # heavy template missed this clean, small white dot at (1004, 685).
        frame = _read("auto_battle_pending_dot.png")
        self.assertIsNone(find_locked_marker(frame))
        marker = find_pending_marker(frame)
        self.assertIsNotNone(marker)
        self.assertGreater(marker.confidence, 0.90)
        self.assertEqual((marker.frame_width, marker.frame_height), (2304, 1440))
        self.assertAlmostEqual(marker.center_x, 1004 / 2304, places=4)
        self.assertAlmostEqual(marker.center_y, 685 / 1440, places=4)
        self.assertEqual((marker.x, marker.y, marker.width, marker.height), (994, 675, 20, 20))

    def test_locked_screenshot_needs_reticle_not_the_pending_icon(self):
        frame = _read("auto_battle_locked.png")
        self.assertIsNone(find_pending_marker(frame))
        marker = find_locked_marker(frame)
        self.assertIsNotNone(marker)
        self.assertGreater(marker.confidence, 0.90)
        self.assertEqual((marker.x, marker.y, marker.width, marker.height), (808, 524, 42, 46))
        self.assertAlmostEqual(marker.center_x, 829 / 2304, places=4)
        self.assertAlmostEqual(marker.center_y, 547 / 1440, places=4)

    def test_unrelated_screens_do_not_trigger_lock_or_pending(self):
        for name in ("login_screen.png", "main.png", "resolve_prompt.png", "dodge_prompt.png",
                     "exit_confirm_dialog.png", "exploration_hud_16x9.png",
                     "skip_story_screen_16x9.png"):
            with self.subTest(name=name):
                frame = _read(name)
                self.assertIsNone(find_locked_marker(frame))
                self.assertIsNone(find_pending_marker(frame))

    def test_native_sixteen_by_nine_locked_and_pending_captures(self):
        locked_boxes = {
            "combat_16x9_locked_a.png": (809, 480, 49, 50),
            "combat_16x9_locked_b.png": (938, 432, 55, 53),
        }
        new_captures = (
            "combat_16x9_resolve_a.png",
            "combat_16x9_dodge_a.png",
            "combat_16x9_dodge_b.png",
            "combat_16x9_pending_resolve.png",
            "combat_16x9_locked_a.png",
            "combat_16x9_locked_b.png",
            "exploration_hud_16x9.png",
            "skip_story_screen_16x9.png",
        )
        for name in new_captures:
            with self.subTest(name=name, detector="locked"):
                frame = _read(name)
                marker = find_locked_marker(frame)
                if name in locked_boxes:
                    self.assertIsNotNone(marker)
                    self.assertGreater(marker.confidence, 0.95)
                    self.assertEqual((marker.frame_width, marker.frame_height), (1920, 1080))
                    self.assertEqual((marker.x, marker.y, marker.width, marker.height),
                                     locked_boxes[name])
                else:
                    self.assertIsNone(marker)

        pending_boxes = {
            "combat_16x9_resolve_a.png": (1078, 417, 20, 20),
            "combat_16x9_pending_resolve.png": (896, 522, 20, 20),
        }
        for name in new_captures:
            with self.subTest(name=name, detector="pending"):
                if name not in pending_boxes and name in (
                        "combat_16x9_dodge_a.png", "combat_16x9_dodge_b.png"):
                    # Two dodge captures also contain an in-world small dot;
                    # their annotated assertions live in the prompt test.
                    continue
                frame = _read(name)
                marker = find_pending_marker(frame)
                if name in pending_boxes:
                    self.assertIsNotNone(marker)
                    self.assertGreater(marker.confidence, 0.95)
                    self.assertEqual((marker.frame_width, marker.frame_height), (1920, 1080))
                    self.assertEqual((marker.x, marker.y, marker.width, marker.height),
                                     pending_boxes[name])
                else:
                    self.assertIsNone(marker)

    def test_native_sixteen_by_nine_resolve_and_dodge_captures(self):
        expected = {
            "combat_16x9_resolve_a.png": ("resolve", (930, 682, 58, 79)),
            "combat_16x9_dodge_a.png": ("dodge", (915, 685, 92, 64)),
            "combat_16x9_dodge_b.png": ("dodge", (923, 679, 78, 76)),
            "combat_16x9_pending_resolve.png": ("resolve", (940, 690, 47, 61)),
            "combat_16x9_locked_a.png": ("resolve", (940, 690, 47, 61)),
            "combat_16x9_locked_b.png": ("resolve", (936, 681, 52, 75)),
        }
        for name in (*expected, "exploration_hud_16x9.png", "skip_story_screen_16x9.png"):
            frame = _read(name)
            expected_kind, expected_box = expected.get(name, (None, None))
            for kind, finder in (("resolve", find_resolve_prompt), ("dodge", find_dodge_prompt)):
                with self.subTest(name=name, kind=kind):
                    found = finder(frame)
                    if kind == expected_kind:
                        self.assertIsNotNone(found)
                        self.assertEqual(found.kind, kind)
                        self.assertGreater(found.confidence, 0.95)
                        self.assertEqual((found.frame_width, found.frame_height), (1920, 1080))
                        self.assertEqual((found.x, found.y, found.width, found.height), expected_box)
                    else:
                        self.assertIsNone(found)

    def test_sixteen_by_nine_profile_survives_720p_downscale(self):
        locked = {
            "combat_16x9_locked_a.png": (539, 320, 33, 33),
            "combat_16x9_locked_b.png": (626, 288, 37, 36),
        }
        prompt_boxes = {
            "combat_16x9_resolve_a.png": ("resolve", (620, 454, 39, 53)),
            "combat_16x9_dodge_a.png": ("dodge", (610, 457, 61, 43)),
            "combat_16x9_dodge_b.png": ("dodge", (616, 453, 52, 51)),
            "combat_16x9_pending_resolve.png": ("resolve", (627, 460, 31, 41)),
            "combat_16x9_locked_a.png": ("resolve", (627, 460, 31, 41)),
            "combat_16x9_locked_b.png": ("resolve", (624, 454, 35, 50)),
        }
        frames = {
            name: cv2.resize(_read(name), (1280, 720), interpolation=cv2.INTER_AREA)
            for name in (
                "combat_16x9_resolve_a.png", "combat_16x9_dodge_a.png",
                "combat_16x9_dodge_b.png", "combat_16x9_pending_resolve.png",
                "combat_16x9_locked_a.png", "combat_16x9_locked_b.png",
                "exploration_hud_16x9.png", "skip_story_screen_16x9.png",
            )
        }
        for name, frame in frames.items():
            with self.subTest(name=name, detector="locked"):
                marker = find_locked_marker(frame)
                if name in locked:
                    self.assertIsNotNone(marker)
                    self.assertGreater(marker.confidence, 0.80)
                    self.assertEqual((marker.frame_width, marker.frame_height), (1280, 720))
                    self.assertEqual((marker.x, marker.y, marker.width, marker.height), locked[name])
                else:
                    self.assertIsNone(marker)

        for name in ("combat_16x9_resolve_a.png", "combat_16x9_pending_resolve.png"):
            with self.subTest(name=name, detector="pending"):
                marker = find_pending_marker(frames[name])
                self.assertIsNotNone(marker)
                self.assertGreater(marker.confidence, 0.90)
                self.assertEqual((marker.frame_width, marker.frame_height), (1280, 720))
        for name in ("combat_16x9_locked_a.png", "combat_16x9_locked_b.png",
                     "exploration_hud_16x9.png", "skip_story_screen_16x9.png"):
            with self.subTest(name=name, detector="pending"):
                self.assertIsNone(find_pending_marker(frames[name]))

        for name, frame in frames.items():
            expected_kind, expected_box = prompt_boxes.get(name, (None, None))
            for kind, finder in (("resolve", find_resolve_prompt), ("dodge", find_dodge_prompt)):
                with self.subTest(name=name, kind=kind, size="720p"):
                    found = finder(frame)
                    if kind == expected_kind:
                        self.assertIsNotNone(found)
                        self.assertGreater(found.confidence, 0.70)
                        self.assertEqual((found.x, found.y, found.width, found.height), expected_box)
                    else:
                        self.assertIsNone(found)

    def test_combat_hud_is_present_in_every_native_combat_capture_only(self):
        combat = (
            "combat_16x9_locked_a.png",
            "combat_16x9_locked_b.png",
            "combat_16x9_pending_resolve.png",
            "combat_16x9_resolve_a.png",
            "combat_16x9_dodge_a.png",
            "combat_16x9_dodge_b.png",
        )
        for name in combat:
            with self.subTest(name=name):
                hud = find_combat_hud(_read(name))
                self.assertIsNotNone(hud)
                self.assertGreater(hud.confidence, 0.90)
                self.assertEqual((hud.frame_width, hud.frame_height), (1920, 1080))
                self.assertEqual({anchor for anchor, _ in hud.scores}, {"legend", "status"})
        for name in ("exploration_hud_16x9.png", "skip_story_screen_16x9.png"):
            with self.subTest(name=name):
                self.assertIsNone(find_combat_hud(_read(name)))

    def test_combat_hud_detects_shifted_legend_and_combat_effect_status_layout(self):
        # Real 1920x1080 capture of a boss fight.  The legend is 73 canvas
        # pixels to the right of the original layout, and combat effects repaint
        # the lower part of the player strip.  The old full-template matches
        # scored legend 0.05 and status 0.40, so AutoBattle waited forever.
        frame = _read("combat_16x9_shifted_hud.png")
        hud = find_combat_hud(frame)
        self.assertIsNotNone(hud)
        self.assertGreater(hud.confidence, 0.85)
        self.assertEqual({anchor for anchor, _ in hud.scores}, {"legend", "status"})
        self.assertEqual(hud.preprocess, "normal")
        self.assertEqual((hud.frame_width, hud.frame_height), (1920, 1080))

        small = cv2.resize(frame, (1280, 720), interpolation=cv2.INTER_AREA)
        hud = find_combat_hud(small)
        self.assertIsNotNone(hud)
        self.assertGreater(hud.confidence, 0.78)
        self.assertEqual((hud.frame_width, hud.frame_height), (1280, 720))

        dark = (frame.astype(np.float32) * 0.40).clip(0, 255).astype(np.uint8)
        hud = find_combat_hud(dark)
        self.assertIsNotNone(hud)
        self.assertGreater(hud.confidence, 0.85)

    def test_combat_hud_accepts_primary_legend_with_fallback_status_core(self):
        # Real boss capture reported by the player.  The legend remains at its
        # primary position, while combat effects replace the lower part of the
        # player strip.  Requiring both anchors from the same preset scored
        # only 0.412 (primary) or 0.047 (fallback), so auto-battle waited.
        frame = _read("combat_16x9_primary_legend_status_core.png")
        hud = find_combat_hud(frame)
        self.assertIsNotNone(hud)
        self.assertGreater(hud.confidence, 0.80)
        scores = dict(hud.scores)
        self.assertGreater(scores["legend"], 0.80)
        self.assertGreater(scores["status"], 0.90)
        self.assertEqual(hud.preprocess, "normal")
        self.assertEqual((hud.frame_width, hud.frame_height), (1919, 1079))

        small = cv2.resize(frame, (1280, 720), interpolation=cv2.INTER_AREA)
        small_hud = find_combat_hud(small)
        self.assertIsNotNone(small_hud)
        self.assertGreater(small_hud.confidence, 0.55)
        self.assertEqual((small_hud.frame_width, small_hud.frame_height), (1280, 720))

    def test_combat_hud_accepts_compact_legend_between_resolve_prompts(self):
        # Real 1920x1080 capture after a guard, while no resolve prompt is
        # visible.  The game collapses the right-hand legend from four rows to
        # three: the top rows move down 50 canvas pixels and the resolve row
        # disappears, while the bottom dodge row stays at its original position.
        # The full template formerly scored only 0.33, so AutoBattle released
        # its hold and never resumed between prompts.
        frame = _read("combat_16x9_compact_legend.png")
        hud = find_combat_hud(frame)
        self.assertIsNotNone(hud)
        self.assertGreater(hud.confidence, 0.85)
        scores = dict(hud.scores)
        self.assertGreater(scores["legend"], 0.85)
        self.assertGreater(scores["status"], 0.90)
        self.assertEqual(hud.preprocess, "normal")
        self.assertEqual((hud.frame_width, hud.frame_height), (1920, 1080))

        small = cv2.resize(frame, (1280, 720), interpolation=cv2.INTER_AREA)
        small_hud = find_combat_hud(small)
        self.assertIsNotNone(small_hud)
        self.assertGreater(small_hud.confidence, 0.75)
        self.assertEqual((small_hud.frame_width, small_hud.frame_height), (1280, 720))

    def test_combat_hud_survives_720p_downscale_and_legacy_16x10(self):
        for name in (
            "combat_16x9_locked_a.png",
            "combat_16x9_locked_b.png",
            "combat_16x9_pending_resolve.png",
            "combat_16x9_resolve_a.png",
            "combat_16x9_dodge_a.png",
            "combat_16x9_dodge_b.png",
        ):
            frame = cv2.resize(_read(name), (1280, 720), interpolation=cv2.INTER_AREA)
            with self.subTest(name=name, size="720p"):
                hud = find_combat_hud(frame)
                self.assertIsNotNone(hud)
                self.assertGreater(hud.confidence, 0.70)
                self.assertEqual((hud.frame_width, hud.frame_height), (1280, 720))

        for name in (
            "auto_battle_locked.png",
            "auto_battle_pending.png",
            "auto_battle_pending_dot.png",
            "auto_resolve_prompt.png",
            "auto_dodge_prompt.png",
        ):
            with self.subTest(name=name, size="legacy2304x1440"):
                hud = find_combat_hud(_read(name))
                self.assertIsNotNone(hud)
                self.assertGreater(hud.confidence, 0.90)
                self.assertEqual({anchor for anchor, _ in hud.scores}, {"legend"})
            legacy_small = cv2.resize(_read(name), (1280, 800), interpolation=cv2.INTER_AREA)
            with self.subTest(name=name, size="legacy1280x800"):
                hud = find_combat_hud(legacy_small)
                self.assertIsNotNone(hud)
                self.assertGreater(hud.confidence, 0.75)

        self.assertIsNone(find_combat_hud(None))
        self.assertIsNone(find_combat_hud(np.zeros((1440, 2304, 3), dtype=np.uint8)))
        self.assertIsNone(find_combat_hud(np.zeros((0, 0, 3), dtype=np.uint8)))

    def test_combat_hud_survives_uniform_darkening(self):
        # Night-time captures are darker overall.  The HUD gate uses local
        # high-pass contrast and must not become dependent on scene brightness.
        for name in (
            "combat_16x9_locked_a.png",
            "combat_16x9_locked_b.png",
            "combat_16x9_pending_resolve.png",
            "combat_16x9_resolve_a.png",
            "combat_16x9_dodge_a.png",
            "combat_16x9_dodge_b.png",
        ):
            original = _read(name)
            for scale in (0.65, 0.40, 0.25):
                with self.subTest(name=name, scale=scale):
                    darkened = (original.astype(np.float32) * scale).clip(0, 255).astype(np.uint8)
                    hud = find_combat_hud(darkened)
                    self.assertIsNotNone(hud)
                    self.assertGreater(hud.confidence, 0.90)

    def test_combat_hud_recovers_detail_from_gamma_darkened_night_frames(self):
        # A dim scene can also be tone-mapped: after gamma compression the
        # bright-to-dark HUD detail sits in the low end of the 8-bit range.
        # The fallback must recover the fixed anchors, not simply lower the
        # threshold until unrelated UI starts matching.
        combat = (
            "combat_16x9_locked_a.png",
            "combat_16x9_locked_b.png",
            "combat_16x9_pending_resolve.png",
            "combat_16x9_resolve_a.png",
            "combat_16x9_dodge_a.png",
            "combat_16x9_dodge_b.png",
        )
        lift_used = False
        for name in combat:
            with self.subTest(name=name):
                original = _read(name).astype(np.float32) / 255.0
                # The status-core observation already recovers some gamma-5
                # frames on the normal pass.  Gamma 6 still reaches the limit
                # of one of the six captures, so keep exercising the LUT path.
                night = np.power(original, 6.0) * 0.05 * 255.0
                night = np.clip(night + 0.5, 0, 255).astype(np.uint8)
                hud = find_combat_hud(night)
                self.assertIsNotNone(hud)
                self.assertGreaterEqual(hud.confidence, 0.55)
                self.assertIn(hud.preprocess, ("normal", "night_gamma_lift"))
                lift_used = lift_used or hud.preprocess == "night_gamma_lift"
        self.assertTrue(lift_used)

    def test_gamma_night_fallback_does_not_match_unrelated_screens(self):
        for name in (
            "exploration_hud_16x9.png",
            "skip_story_screen_16x9.png",
            "login_screen.png",
            "main.png",
            "resolve_prompt.png",
            "dodge_prompt.png",
            "exit_confirm_dialog.png",
        ):
            with self.subTest(name=name):
                original = _read(name).astype(np.float32) / 255.0
                night = np.power(original, 5.0) * 0.05 * 255.0
                night = np.clip(night + 0.5, 0, 255).astype(np.uint8)
                self.assertIsNone(find_combat_hud(night))

    def test_locked_reticle_survives_night_and_unrelated_frames_stay_rejected(self):
        def night(frame, gamma, factor):
            dark = np.power(frame.astype(np.float32) / 255.0, gamma) * factor * 255.0
            return np.clip(dark + 0.5, 0, 255).astype(np.uint8)

        locked = {
            "combat_16x9_locked_a.png": (809, 480, 49, 50),
            "combat_16x9_locked_b.png": (938, 432, 55, 53),
            "auto_battle_locked.png": (808, 524, 42, 46),
        }
        for name, box in locked.items():
            original = _read(name)
            variants = {
                "uniform_dark": (original.astype(np.float32) * 0.4).clip(0, 255).astype(np.uint8),
                "dusk": night(original, 1.5, 0.4),
                "night": night(original, 5.0, 0.05),
            }
            for variant, frame in variants.items():
                with self.subTest(name=name, variant=variant):
                    marker = find_locked_marker(frame)
                    self.assertIsNotNone(marker)
                    self.assertGreater(marker.confidence, 0.72)
                    self.assertEqual((marker.frame_width, marker.frame_height),
                                     (original.shape[1], original.shape[0]))
                    self.assertEqual((marker.x, marker.y, marker.width, marker.height), box)

        for name in (
            "combat_16x9_pending_resolve.png",
            "combat_16x9_resolve_a.png",
            "combat_16x9_dodge_a.png",
            "combat_16x9_dodge_b.png",
            "combat_16x9_walk_false_positive_a.jpg",
            "exploration_hud_16x9.png",
            "skip_story_screen_16x9.png",
            "auto_battle_pending.png",
        ):
            original = _read(name)
            for gamma, factor in ((1.5, 0.4), (5.0, 0.05)):
                with self.subTest(name=name, gamma=gamma):
                    self.assertIsNone(find_locked_marker(night(original, gamma, factor)))

    def test_locked_marker_rejects_walk_by_false_positives_from_recorded_video(self):
        # These three frames were recorded while walking, not fighting.  The
        # old bright-pixel-only reticle detector reported F1 scores of roughly
        # 0.72-0.77 on them; the grayscale high-pass confirmation rejects them.
        for name in (
            "combat_16x9_walk_false_positive_a.jpg",
            "combat_16x9_walk_false_positive_b.jpg",
            "combat_16x9_walk_false_positive_c.jpg",
        ):
            with self.subTest(name=name):
                frame = _read(name)
                self.assertEqual(frame.shape[:2], (1080, 1920))
                self.assertIsNone(find_locked_marker(frame))
                self.assertIsNone(find_combat_hud(frame))

    def test_detection_survives_downscaled_sixteen_by_ten_frames(self):
        pending = cv2.resize(_read("auto_battle_pending.png"), (1280, 800), interpolation=cv2.INTER_AREA)
        marker = find_pending_marker(pending)
        self.assertIsNotNone(marker)
        self.assertGreater(marker.confidence, 0.70)
        self.assertEqual((marker.frame_width, marker.frame_height), (1280, 800))
        self.assertIsNone(find_locked_marker(pending))

        locked = cv2.resize(_read("auto_battle_locked.png"), (1280, 800), interpolation=cv2.INTER_AREA)
        lock = find_locked_marker(locked)
        self.assertIsNotNone(lock)
        self.assertGreater(lock.confidence, 0.75)
        self.assertEqual((lock.frame_width, lock.frame_height), (1280, 800))
        self.assertIsNone(find_pending_marker(locked))

    def test_pending_detection_ignores_brightness_offset(self):
        frame = _read("auto_battle_pending.png")
        brighter = cv2.convertScaleAbs(frame, alpha=1.0, beta=20)
        marker = find_pending_marker(brighter)
        self.assertIsNotNone(marker)
        self.assertGreater(marker.confidence, 0.70)

        resized = cv2.resize(_read("auto_battle_pending_dot.png"), (1280, 800), interpolation=cv2.INTER_AREA)
        resized_marker = find_pending_marker(resized)
        self.assertIsNotNone(resized_marker)
        self.assertAlmostEqual(resized_marker.center_x, 1004 / 2304, places=3)
        self.assertAlmostEqual(resized_marker.center_y, 685 / 1440, places=3)

    def test_resolve_and_dodge_icons_are_distinguished_by_shape(self):
        resolve_frame = _read("auto_resolve_prompt.png")
        resolve = find_resolve_prompt(resolve_frame)
        self.assertIsNotNone(resolve)
        self.assertEqual(resolve.kind, "resolve")
        self.assertGreater(resolve.confidence, 0.95)
        self.assertEqual((resolve.x, resolve.y, resolve.width, resolve.height),
                         (1128, 964, 50, 90))
        self.assertIsNone(find_dodge_prompt(resolve_frame))

        dodge_frame = _read("auto_dodge_prompt.png")
        dodge = find_dodge_prompt(dodge_frame)
        self.assertIsNotNone(dodge)
        self.assertEqual(dodge.kind, "dodge")
        self.assertGreater(dodge.confidence, 0.95)
        self.assertEqual((dodge.x, dodge.y, dodge.width, dodge.height),
                         (1104, 966, 100, 86))
        self.assertIsNone(find_resolve_prompt(dodge_frame))

    def test_prompt_icons_ignore_unrelated_screens_and_hud_legend(self):
        for name in ("auto_battle_locked.png", "auto_battle_pending.png",
                     "login_screen.png", "main.png", "resolve_prompt.png",
                     "dodge_prompt.png", "exit_confirm_dialog.png"):
            with self.subTest(name=name):
                frame = _read(name)
                self.assertIsNone(find_resolve_prompt(frame))
                self.assertIsNone(find_dodge_prompt(frame))

    def test_exit_confirm_dialog_never_triggers_prompt_responses(self):
        """The dialog's emblem used to score as both prompts with the wide region."""
        frame = _read("exit_confirm_dialog.png")
        self.assertEqual(frame.shape[:2], (1440, 2304))
        for label, variant in (
                ("native", frame),
                ("downscaled", cv2.resize(frame, (1280, 800), interpolation=cv2.INTER_AREA))):
            with self.subTest(variant=label):
                self.assertIsNone(find_resolve_prompt(variant))
                self.assertIsNone(find_dodge_prompt(variant))

    def test_legacy_wide_region_migrates_to_combat_prompt_band(self):
        config = dict(zip(("Left", "Top", "Right", "Bottom"), LEGACY_PROMPT_REGION))
        self.assertEqual(prompt_region_from_config(config), DEFAULT_PROMPT_REGION)
        self.assertEqual(
            tuple(config[key] for key in ("Left", "Top", "Right", "Bottom")),
            (0.42, 0.62, 0.58, 0.76),
        )
        custom = {"Left": 0.44, "Top": 0.64, "Right": 0.56, "Bottom": 0.74}
        self.assertEqual(prompt_region_from_config(custom), (0.44, 0.64, 0.56, 0.74))
        self.assertEqual(custom["Left"], 0.44)

    def test_prompt_detection_survives_downscale_compression_and_brightness(self):
        for name, finder in (("auto_resolve_prompt.png", find_resolve_prompt),
                             ("auto_dodge_prompt.png", find_dodge_prompt)):
            frame = _read(name)
            with self.subTest(name=name, variant="downscale"):
                small = cv2.resize(frame, (1280, 800), interpolation=cv2.INTER_AREA)
                found = finder(small)
                self.assertIsNotNone(found)
                self.assertGreater(found.confidence, 0.70)
                self.assertEqual((found.frame_width, found.frame_height), (1280, 800))
            with self.subTest(name=name, variant="jpeg"):
                ok, encoded = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 70])
                self.assertTrue(ok)
                found = finder(cv2.imdecode(encoded, cv2.IMREAD_COLOR))
                self.assertIsNotNone(found)
                self.assertGreater(found.confidence, 0.85)
            with self.subTest(name=name, variant="darker"):
                found = finder((frame.astype(np.float32) * 0.65).astype(np.uint8))
                self.assertIsNotNone(found)
                self.assertGreater(found.confidence, 0.95)

    def test_prompt_rejects_faint_fade_ghost_of_real_icon(self):
        # Entering the weapon pool fades in from black.  While the frame is
        # almost black the game still draws a few-percent-opacity ghost of the
        # combat prompt icons; TM_CCOEFF_NORMED scores that ghost ~1.0, which
        # used to right-click/Shift on the weapon pool.  The contrast gate must
        # reject the ghost while the full-brightness icon stays detectable.
        import src.battle_vision as battle_vision
        for name, finder, other in (
                ("combat_16x9_resolve_a.png", find_resolve_prompt, find_dodge_prompt),
                ("combat_16x9_dodge_a.png", find_dodge_prompt, find_resolve_prompt),
                ("auto_resolve_prompt.png", find_resolve_prompt, find_dodge_prompt),
                ("auto_dodge_prompt.png", find_dodge_prompt, find_resolve_prompt)):
            frame = _read(name)
            box = finder(frame)
            self.assertIsNotNone(box)
            x, y, w, h = box.x, box.y, box.width, box.height
            for alpha in (0.04, 0.10):
                with self.subTest(name=name, alpha=alpha):
                    ghost = np.zeros_like(frame)
                    ghost[y:y + h, x:x + w] = (
                        frame[y:y + h, x:x + w].astype(np.float32) * alpha
                    ).astype(np.uint8)
                    # Without the contrast gate the faded ghost still matches.
                    original = battle_vision._PROMPT_MIN_CONTRAST_RATIO
                    battle_vision._PROMPT_MIN_CONTRAST_RATIO = 0.0
                    try:
                        unguarded = finder(ghost)
                    finally:
                        battle_vision._PROMPT_MIN_CONTRAST_RATIO = original
                    self.assertIsNotNone(unguarded)
                    self.assertGreater(unguarded.confidence, 0.95)
                    # With the gate enabled it is ignored, as is the other kind.
                    self.assertIsNone(finder(ghost))
                    self.assertIsNone(other(ghost))

    def test_prompt_rejects_blank_frames_bad_region_and_unknown_kind(self):
        for frame in (None, np.zeros((0, 0, 3), dtype=np.uint8),
                      np.zeros((720, 1152, 3), dtype=np.uint8)):
            self.assertIsNone(find_resolve_prompt(frame))
            self.assertIsNone(find_dodge_prompt(frame))
        valid = _read("auto_resolve_prompt.png")
        self.assertIsNone(find_resolve_prompt(valid, threshold=0.999999))
        self.assertIsNone(find_resolve_prompt(valid, region=(0.8, 0.25, 0.2, 0.8)))
        self.assertIsNone(find_resolve_prompt(valid, region=(-0.1, 0.25, 0.8, 0.8)))
        with self.assertRaises(ValueError):
            find_prompt(valid, "not_a_prompt")

    def test_prompt_local_high_pass_matches_full_frame_filtering(self):
        import src.battle_vision as battle_vision

        for name in ("auto_resolve_prompt.png", "auto_dodge_prompt.png",
                     "combat_16x9_resolve_a.png"):
            canvas = battle_vision._prepare_frame(_read(name))
            height, width = canvas.shape[:2]
            for region in (DEFAULT_PROMPT_REGION, (0.0, 0.0, 1.0, 1.0),
                           (0.0, 0.0, 0.02, 0.03), (0.97, 0.97, 1.0, 1.0)):
                with self.subTest(name=name, region=region):
                    bounds = battle_vision._prompt_search_region(canvas.shape, region)
                    x0, y0, x1, y1 = bounds
                    gray = cv2.cvtColor(canvas, cv2.COLOR_BGR2GRAY).astype(np.float32)
                    gray = cv2.GaussianBlur(gray, (0, 0), battle_vision._PROMPT_PREBLUR_SIGMA)
                    full_pass = gray - cv2.GaussianBlur(
                        gray, (0, 0), battle_vision._PROMPT_CONTRAST_SIGMA,
                    )
                    expected = full_pass[y0:y1, x0:x1]
                    actual = battle_vision._prompt_search_image(canvas, bounds)
                    self.assertEqual(actual.shape, expected.shape)
                    self.assertEqual(actual.shape[:2], (y1 - y0, x1 - x0))
                    np.testing.assert_allclose(actual, expected, rtol=0, atol=1e-4)


if __name__ == '__main__':
    unittest.main()
