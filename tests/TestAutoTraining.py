"""Offline tests for the opt-in Auto Training port.

No game input is sent: page frames include a real diagnostic screenshot and
compositions of copied public UI templates, OCR is a region-sized fake, and
complete-flow tests use mocks.
"""
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np
from ok.device.interaction_methods import (
    PyDirectInteraction as FrameworkPyDirectInteraction,
    PynputInteraction as FrameworkPynputInteraction,
)

from src.activity_nav import MultipleMatchesError, NavigationError, load_templates, make_hit
from src.daily import ModuleResult
from src.daily_rewards import RewardsError
from src.daily_rewards_reader import gray
from src.foreground_click import (ForegroundClickError, click_training_point,
                                  normalized_to_raw_point)
from src.compat.ok_script.cursor_sync import CursorSyncBackground
from src.tasks.AutoDailyTask import AutoDailyTask
from src.tasks.AutoTrainingTask import AutoTrainingTask
from src.training import TrainingReport, TrainingRunner, training_report_text
from src.pending_charges import PendingChargeLedger
from src import training_queue
from src.training_options import (CHOOSE, FOLLOW_GOAL, GOAL_CHOOSE, GOAL_MATERIALS,
                                  NOT_SELECTED, PICKER_CATEGORIES, SUPPORTED_CATEGORIES,
                                  TRAINING_DUNGEON_CATEGORY, dungeons_in)
from src.training_budget import TrainingBudget, TrainingBudgetError, TrainingCharge
from src.training_flow import (EXERCISE, Scene, TrainingExhausted, TrainingSkip,
                               TrainingTargetUnavailable, _GoalWord,
                               _REWARD_ALIGN_PX,
                               _REWARD_PROMPT_WAIT, _REWARD_SEARCH_TURNS,
                               _REWARD_TURN_LIMIT, _TURN_STEPS, _Word,
                               _battle_finished,
                               _difficulty, _energy, _goal_choice, _goal_layout,
                               _goal_shift, _goal_scroll_step, _goal_words,
                               _reward_marker,
                               _same_view, _stamina_cost, _turn_anchor_x,
                               _weekly_attempts, _weekly_list_target, _weekly_party,
                               goal_scene,
                               navigation_scene, normalize_frame, recognize,
                               TrainingFlow)
from src.training_reader import (TRAINING_DUNGEON_OPTIONS, TRAINING_GROUPS,
                                 TrainingBill, TrainingDetail,
                                 TrainingReader, TrainingReceipt, parse_bill,
                                 training_group, training_unit)
from src import keybindings
from tests.TestDailyRewards import FakeOcrTask, FakeSession, T, blank, put, world


def claim_frame():
    frame = blank()
    put(frame, "reward")
    put(frame, "collect")
    put(frame, "opt1")
    put(frame, "opt2")
    return frame


def reward_distance_frame(*centres):
    """Dark 16:9 frame with crisp distance glyphs below the given crest centres."""
    frame = np.full((1080, 1920, 3), 35, np.uint8)
    for centre_x, centre_y in centres:
        cv2.putText(frame, "4m", (centre_x - 14, centre_y + 41),
                    cv2.FONT_HERSHEY_SIMPLEX, .62, (255, 255, 255), 2, cv2.LINE_AA)
    return frame


def result_frame(*, doubled):
    frame = blank()
    for key in ("success", "retry", "exit"):
        put(frame, key)
    if doubled:
        put(frame, "x2")
    return frame


def training_frame():
    frame = blank()
    for key in ("todo", "training", "training_side"):
        put(frame, key)
    return frame


def local_box(text, x, y, width=90, height=34):
    """Box in one already-resized OCR ROI, not in 1280x720 coordinates."""
    return SimpleNamespace(name=text, x=x - width / 2, y=y - height / 2,
                           width=width, height=height, confidence=.95)


class RegionOcr:
    """Return training OCR only for the three expected resized ROI shapes."""

    def __init__(self, *, available=180, points=30, retry=True):
        self.available = available
        self.points = points
        self.retry = retry
        self.shapes = []

    def ocr(self, frame=None, threshold=None):
        height, width = frame.shape[:2]
        self.shapes.append((width, height))
        if (width, height) == (285, 105):             # energy: scale 3
            return [local_box(f"{self.available}/240", 135, 54)]
        if (width, height) == (753, 447):             # bill: scale 3
            return [
                local_box("消耗30获取奖励", 180, (320 - 293) * 3),
                local_box("消耗60获取2倍奖励", 180, (408 - 293) * 3),
            ]
        if width == 1635 and height in (367, 368):    # receipt: scale 2.5
            boxes = [local_box(f"消耗:{self.points}", 1310, (625 - 551) * 2.5)]
            if self.retry:
                boxes.append(local_box("再来一次", 1310, (659 - 551) * 2.5))
            return boxes
        return []


class FlowOcr(RegionOcr):
    """OCR values follow the live balance and receipt drawn by the fake game."""

    def __init__(self, session):
        super().__init__()
        self.session = session

    def ocr(self, frame=None, threshold=None):
        self.available = self.session.available
        self.points = self.session.points
        return super().ocr(frame, threshold)


class SelectionOcr(FlowOcr):
    """Detail-page OCR with a fixed shown title and per-run price."""

    def __init__(self, session, *, dungeon="实战锻炼", shown="实战锻炼", cost=30):
        super().__init__(session)
        self.dungeon = dungeon
        self.shown = shown
        self.cost = cost

    def ocr(self, frame=None, threshold=None):
        height, width = frame.shape[:2]
        shape = (width, height)
        if shape == (480, 114):                       # detail title, scale 2
            return [local_box(f"{self.shown}·一阶", (1100 - 952) * 2, (85 - 56) * 2,
                              190, 38)]
        if shape == (414, 102):                       # detail cost, scale 3
            return [
                local_box("消耗", (1094 - 1037) * 3, (622 - 603) * 3, 62, 24),
                local_box(str(self.cost), (1143 - 1037) * 3, (622 - 603) * 3, 42, 24),
            ]
        if shape == (387, 90):                        # detail stamina, scale 3
            return [local_box("30/240", (1120 - 1056) * 3, (41 - 26) * 3, 100, 26)]
        return super().ocr(frame, threshold)


class CatalogueOcr:
    """OCR at the three 1280x720-relative rectangles used for list selection."""

    def __init__(self, *, categories=None, grid=None, cards=None, buttons=None):
        self.data = {
            (606, 1254): categories or [],
            (1530, 790): grid or [],
            (2277, 144): cards or [],
            (2277, 156): buttons or [],
        }
        self.shapes = []

    def ocr(self, frame=None, threshold=None):
        shape = (frame.shape[1], frame.shape[0])
        self.shapes.append(shape)
        geometry = {
            (606, 1254): (158, 178, 3),
            (1530, 790): (354, 188, 2),
            (2277, 144): (354, 188, 3),
            (2277, 156): (354, 526, 3),
        }
        x0, y0, scale = geometry[shape]
        return [SimpleNamespace(
            name=text, x=(x - x0) * scale - 45, y=(y - y0) * scale - 17,
            width=90, height=34, confidence=.95,
        ) for text, x, y in self.data.get(shape, [])]


class TestTrainingBudget(unittest.TestCase):
    def test_auto_prefers_double_when_affordable_then_uses_single(self):
        budget = TrainingBudget("until_empty", multiplier="auto")
        self.assertEqual(budget.next_charge(90), TrainingCharge(60, 1, True))
        budget.settle(TrainingReceipt(60, 1, True))
        self.assertEqual(budget.next_charge(30), TrainingCharge(30, 1, False))
        budget.settle(TrainingReceipt(30, 1, False))
        self.assertTrue(budget.finished(0))
        self.assertEqual((budget.confirmed_runs, budget.confirmed_points), (2, 90))

    def test_fixed_mode_counts_each_battle_claim_once_even_when_doubled(self):
        budget = TrainingBudget("fixed", limit_runs=3, multiplier="auto")
        for balance in (240, 180, 120):
            self.assertEqual(budget.next_charge(balance), TrainingCharge(60, 1, True))
            budget.settle(TrainingReceipt(60, 1, True))
        self.assertEqual((budget.confirmed_runs, budget.confirmed_points), (3, 180))
        self.assertTrue(budget.finished(60))
        self.assertIsNone(budget.next_charge(60))

    def test_explicit_double_never_switches_to_single(self):
        budget = TrainingBudget("until_empty", multiplier="2x")
        self.assertEqual(budget.next_charge(30), None)
        self.assertEqual(budget.next_charge(90), TrainingCharge(60, 1, True))
        budget.settle(TrainingReceipt(60, 1, True))
        self.assertTrue(budget.finished(30))
        self.assertFalse(budget.can_afford_next(30))
        self.assertIsNone(budget.next_charge(30))
        self.assertEqual((budget.confirmed_runs, budget.confirmed_points), (1, 60))

    def test_requested_fixed_rounds_are_not_reported_complete_when_stamina_is_short(self):
        budget = TrainingBudget("fixed", limit_runs=5, multiplier="2x")
        for balance in (240, 180, 120, 60):
            self.assertEqual(budget.next_charge(balance), TrainingCharge(60, 1, True))
            budget.settle(TrainingReceipt(60, 1, True))
        self.assertEqual((budget.confirmed_runs, budget.confirmed_points), (4, 240))
        self.assertFalse(budget.finished(0))
        self.assertFalse(budget.can_afford_next(0))
        self.assertIsNone(budget.next_charge(0))

    def test_fixed_one_run_with_explicit_double_is_one_doubled_battle(self):
        budget = TrainingBudget("fixed", limit_runs=1, multiplier="2x")
        self.assertEqual(budget.next_charge(240), TrainingCharge(60, 1, True))
        budget.settle(TrainingReceipt(60, 1, True))
        self.assertTrue(budget.finished(180))
        self.assertEqual((budget.confirmed_runs, budget.confirmed_points), (1, 60))
        self.assertIsNone(budget.next_charge(180))

    def test_mismatched_receipt_does_not_advance_or_disarm_the_plan(self):
        budget = TrainingBudget("fixed", limit_runs=4, multiplier="auto")
        self.assertEqual(budget.next_charge(180), TrainingCharge(60, 1, True))
        with self.assertRaises(TrainingBudgetError):
            budget.settle(TrainingReceipt(60, 1, False))
        self.assertEqual((budget.confirmed_runs, budget.confirmed_points), (0, 0))
        self.assertEqual(budget.pending, TrainingCharge(60, 1, True))
        with self.assertRaises(TrainingBudgetError):
            budget.next_charge(180)

    def test_invalid_stamina_and_counter_values_are_rejected(self):
        budget = TrainingBudget()
        for value in (-1, 241, True, "180", 18.5):
            with self.assertRaises(TrainingBudgetError):
                budget.next_charge(value)
        for kwargs in ({"mode": "other"}, {"multiplier": "3x"}, {"limit_runs": 0},
                       {"limit_runs": True}, {"limit_runs": 100}, {"unit": 45}):
            with self.assertRaises(ValueError):
                TrainingBudget(**kwargs)

    def test_current_selection_adopts_a_verified_60_stamina_bill_once(self):
        budget = TrainingBudget("until_empty", multiplier="auto")
        budget.observe_unit(60)
        self.assertEqual(budget.next_charge(120), TrainingCharge(120, 1, True))
        budget.settle(TrainingReceipt(120, 1, True))
        with self.assertRaises(TrainingBudgetError):
            budget.observe_unit(30)
        self.assertEqual((budget.confirmed_runs, budget.confirmed_points), (1, 120))
        self.assertEqual(training_unit("告别与焚毁"), 60)
        self.assertEqual(training_unit("实战锻炼"), 30)
        self.assertEqual(training_group("告别与焚毁"), "重案回顾")

    def test_reserve_is_never_spendable_and_an_equal_balance_never_enters(self):
        for balance, expected in (
                (30, None), (59, None),
                (60, TrainingCharge(30, 1, False)),
                (90, TrainingCharge(60, 1, True))):
            probe = TrainingBudget("until_empty", multiplier="auto", reserve=30)
            self.assertEqual(probe.next_charge(balance), expected)
        budget = TrainingBudget("until_empty", multiplier="auto", reserve=30)
        self.assertEqual(budget.next_charge(90), TrainingCharge(60, 1, True))
        budget.settle(TrainingReceipt(60, 1, True))
        self.assertTrue(budget.finished(30))
        self.assertFalse(budget.finished(90))
        self.assertIsNone(budget.next_charge(30))

        fixed = TrainingBudget("fixed", limit_runs=2, multiplier="2x", reserve=30)
        self.assertIsNone(fixed.next_charge(89))
        self.assertEqual(fixed.next_charge(90), TrainingCharge(60, 1, True))
        for invalid in (-1, 241, True, "30", 1.5):
            with self.assertRaises(ValueError):
                TrainingBudget(reserve=invalid)


class TestTrainingReader(unittest.TestCase):
    def test_scene_recognizes_only_the_supported_training_pages(self):
        reader = TrainingReader(task=FakeOcrTask([]))
        self.assertEqual(reader.scene(claim_frame()), "claim")
        self.assertEqual(reader.scene(result_frame(doubled=False)), "result")
        detail = blank()
        put(detail, "start")
        self.assertEqual(reader.scene(detail), "detail")
        self.assertEqual(reader.scene(blank()), "")
        self.assertTrue(reader.world(gray(world())))
        self.assertEqual(reader.scene(training_frame()), "training")
        plain = blank()
        put(plain, "todo")
        self.assertEqual(reader.scene(plain), "todo")

    def test_detail_reads_title_difficulty_price_and_stamina(self):
        session = SimpleNamespace(available=30, points=0)
        detail = blank()
        put(detail, "start")
        reader = TrainingReader(task=SelectionOcr(session, shown="告别与焚毁", cost=60))
        self.assertEqual(reader.detail(detail), TrainingDetail("告别与焚毁", 0, 60, 30))

    def test_catalogue_reader_locates_a_unique_category_and_grid_link(self):
        task = CatalogueOcr(
            categories=[("日常筹备", 250, 220), ("潜质探索", 250, 285),
                        ("行装整顿", 250, 350)],
            grid=[("实战锻炼", 470, 286), ("前往", 470, 365),
                  ("动机分析", 748, 286), ("前往", 750, 365)],
        )
        reader = TrainingReader(task=task)
        self.assertEqual(reader.category(training_frame(), "潜质探索"), (250, 285))
        self.assertIsNone(reader.category(training_frame(), "重案回顾"))
        self.assertEqual(reader.destination(training_frame(), "实战锻炼"), (470, 365))
        self.assertEqual(reader.destination(training_frame(), "动机分析"), (750, 365))
        self.assertIsNone(reader.destination(training_frame(), "资金筹集"))
        self.assertIsNone(reader.destination(blank(), "实战锻炼"))

    def test_catalogue_reader_handles_row_cards_and_rejects_ambiguous_links(self):
        reader = TrainingReader(task=CatalogueOcr(
            grid=[("狼王的狩猎", 480, 246), ("前往", 1010, 246)],
            cards=[("督察的管制", 520, 209), ("前往", 518, 552),
                   ("乱党的骚动", 520, 209), ("前往", 518, 552)],
            buttons=[("前往", 518, 552), ("前往", 518, 552)],
        ))
        self.assertEqual(reader.destination(training_frame(), "狼王的狩猎"), (1010, 246))
        self.assertIsNone(reader.destination(training_frame(), "督察的管制"))
        self.assertIsNone(reader.destination(training_frame(), "乱党的骚动"))

    def test_bill_requires_both_options_and_one_radio_at_the_expected_slot(self):
        reader = TrainingReader(task=RegionOcr())
        frame = claim_frame()
        put(frame, "radio", dy=319 - 408)
        self.assertEqual(reader.bill(frame), TrainingBill(180, 30, 1))
        put(frame, "radio")                            # now both slots look selected
        self.assertIsNone(reader.bill(frame))
        self.assertIsNone(TrainingReader(task=RegionOcr(available=None)).bill(claim_frame()))

    def test_bill_parser_rejects_nonstandard_prices_duplicate_rows_and_bad_anchors(self):
        rows = [("消耗30获取奖励", 520, 320), ("消耗60获取2倍奖励", 520, 408)]
        kwargs = dict(opt1=True, opt2=True, selected=1)
        self.assertEqual(parse_bill(180, rows, **kwargs), TrainingBill(180, 30, 1))
        for bad_rows in (
            rows + [("消耗30获取奖励", 520, 320)],
            [("消耗45获取奖励", 520, 320), ("消耗90获取2倍奖励", 520, 408)],
            [("消耗30获取奖励", 520, 340), rows[1]],
        ):
            self.assertIsNone(parse_bill(180, bad_rows, **kwargs))
        self.assertIsNone(parse_bill(None, rows, **kwargs))
        self.assertIsNone(parse_bill(180, rows, opt1=True, opt2=False, selected=1))
        self.assertIsNone(parse_bill(180, rows, opt1=True, opt2=True, selected=None))
        self.assertIsNone(parse_bill(180, rows[:1], **kwargs))

    def test_receipt_requires_retry_amount_and_reads_double_from_the_x2_badge(self):
        self.assertEqual(TrainingReader(task=RegionOcr(points=60)).receipt(result_frame(doubled=True)),
                         TrainingReceipt(60, 1, True))
        self.assertEqual(TrainingReader(task=RegionOcr(points=30)).receipt(result_frame(doubled=False)),
                         TrainingReceipt(30, 1, False))
        self.assertIsNone(TrainingReader(task=RegionOcr(retry=False)).receipt(result_frame(doubled=False)))
        self.assertIsNone(TrainingReader(task=RegionOcr(points=45)).receipt(result_frame(doubled=False)))


class TestTrainingFlowRecognition(unittest.TestCase):
    @staticmethod
    def interaction_frame(*, key=True, label="take", faded=True):
        frame = np.zeros((1080, 1920, 3), np.uint8)
        templates = load_templates()
        if key:
            cap = templates["training_reward_f"]
            h, w = cap.shape[:2]
            frame[548:548 + h, 928:928 + w] = cap
        text = templates["training_" + label]
        if faded:
            # The template is still legible over a patterned background.
            backdrop = np.full_like(text, 40)
            for x in range(0, text.shape[1], 24):
                backdrop[:, x:x + 12] = 195
            text = cv2.addWeighted(text, .65, backdrop, .35, 0)
        height, width = text.shape[:2]
        frame[546:546 + height, 1055:1055 + width] = text
        return frame

    def test_faded_reward_needs_the_exact_interaction_on_the_same_line(self):
        frame = self.interaction_frame()
        hit = make_hit(frame)
        self.assertFalse(hit("training_take", 1021, 505, 1223, 630, .84))
        task = SimpleNamespace(ocr=Mock())
        box = local_box("领取奖励", 243, 177)
        for boxes, expected in (([box], "reward_prompt"), ([], "unknown"),
                                ([local_box("开启历练", 243, 177)], "unknown"),
                                ([local_box("领取奖励", 243, 267)], "unknown"),
                                ([local_box("领取奖励", 417, 177)], "unknown"),
                                ([box, box], "unknown")):
            task.ocr.reset_mock()
            task.ocr.return_value = boxes
            view = recognize(frame, task, hit, in_run=True, target=EXERCISE)
            self.assertEqual(view.page, expected)
            task.ocr.assert_called_once()
            self.assertEqual(task.ocr.call_args.kwargs["frame"].shape, (375, 606, 3))
        task.ocr.side_effect = RuntimeError("OCR unavailable")
        task.ocr.reset_mock()
        self.assertEqual(recognize(frame, task, hit, in_run=True, target=EXERCISE).page, "unknown")
        task.ocr.assert_called_once()

    def test_reward_ocr_is_limited_to_an_unresolved_exercise_prompt(self):
        task = SimpleNamespace(ocr=Mock(return_value=[local_box("领取奖励", 243, 177)]))
        frame = self.interaction_frame()
        timed = frame.copy()
        clock = load_templates()["combat_clock"]
        h, w = clock.shape[:2]
        timed[163:163 + h, 900:900 + w] = clock
        for sample, in_run, target in (
                (frame, False, EXERCISE), (frame, True, "腐化实验"), (timed, True, EXERCISE),
                (self.interaction_frame(key=False), True, EXERCISE),
                (self.interaction_frame(label="start", faded=False), True, EXERCISE)):
            view = recognize(sample, task, make_hit(sample), in_run=in_run, target=target)
            self.assertNotEqual(view.page, "reward_prompt")
        direct = self.interaction_frame(faded=False)
        self.assertEqual(recognize(direct, task, make_hit(direct), in_run=True,
                                   target=EXERCISE).page, "reward_prompt")
        task.ocr.assert_not_called()

    def test_reward_key_is_not_pressed_if_the_prompt_changes_before_send(self):
        reward = self.interaction_frame()
        entry = self.interaction_frame(label="start", faded=False)
        task = SimpleNamespace(ocr=Mock(return_value=[local_box("领取奖励", 243, 177)]))
        session = SimpleNamespace(capture=Mock(side_effect=[reward, reward, entry]), press=Mock())
        flow = TrainingFlow(task, session, EXERCISE, lambda: None, sleep=lambda _: None)
        prompt = flow.wait({"reward_prompt"}, 2, reward=True)
        with self.assertRaisesRegex(RuntimeError, "历练目标已变化"):
            flow.send(prompt, reward=True)
        self.assertEqual(task.ocr.call_count, 2)
        session.press.assert_not_called()

    def test_energy_requires_one_unambiguous_reading_of_240(self):
        word = _Word
        self.assertEqual(_energy([word("精力", .80, .05), word("120/240", .90, .05)]), 120)
        self.assertEqual(_energy([word("精力:90/240", .80, .05)]), 90)
        self.assertEqual(_energy([word("45/240", .85, .05)]), 45)
        self.assertIsNone(_energy([word("90/240", .80, .05), word("100/240", .90, .05)]))
        self.assertIsNone(_energy([word("90/160", .85, .05)]))
        self.assertIsNone(_energy([word("精力", .80, .05)]))

    def test_normalize_frame_crops_titlebar_and_rejects_non_16_9(self):
        self.assertEqual(normalize_frame(np.zeros((720, 1280, 3), np.uint8)).shape,
                         (1080, 1920, 3))
        self.assertEqual(normalize_frame(np.zeros((1134, 1924, 3), np.uint8)).shape,
                         (1080, 1920, 3))
        self.assertEqual(normalize_frame(np.zeros((1296, 2304, 3), np.uint8)).shape,
                         (1080, 1920, 3))
        with self.assertRaises(RuntimeError):
            normalize_frame(np.zeros((800, 1280, 3), np.uint8))

    def test_same_view_allows_only_small_card_shift_on_list_like_pages(self):
        self.assertTrue(_same_view(Scene("prep", (100, 200), 90),
                                   Scene("prep", (102, 198), 90)))
        self.assertTrue(_same_view(Scene("list", (100, 200), 90),
                                   Scene("list", (104, 200), 90)))
        self.assertFalse(_same_view(Scene("list", (100, 200), 90),
                                    Scene("list", (106, 200), 90)))
        self.assertFalse(_same_view(Scene("battle", (100, 200), 90),
                                    Scene("battle", (101, 200), 90)))

    def test_same_view_allows_natural_stamina_recovery_but_not_a_loss_or_rate_change(self):
        single = Scene("single", (1160, 477), 133, alternate=(1290, 611))
        self.assertTrue(_same_view(single, Scene("single", (1160, 477), 134,
                                                 alternate=(1290, 611))))
        self.assertFalse(_same_view(single, Scene("single", (1160, 477), 132,
                                                  alternate=(1290, 611))))
        self.assertFalse(_same_view(single, Scene("double", (1160, 477), 134,
                                                  alternate=(1290, 611))))
        self.assertFalse(_same_view(single, Scene("single", (1160, 477), None,
                                                  alternate=(1290, 611))))
        self.assertFalse(_same_view(single, Scene("single", (1160, 477), 241,
                                                  alternate=(1290, 611))))

    def test_result_recognizer_returns_the_retry_button_without_requiring_it(self):
        frame = np.zeros((1080, 1920, 3), np.uint8)
        points = {
            "training_done": (970, 240),
            "training_got": (960, 292),
            "training_exit": (700, 980),
            "training_retry": (1213, 987),
        }
        thresholds = {}

        def hit(name, left, top, right, bottom, threshold=.90):
            thresholds[name] = (left, top, right, bottom, threshold)
            return points.get(name)

        result = recognize(frame, object(), hit)
        self.assertEqual(result.page, "result")
        self.assertEqual((result.point, result.retry),
                         ((700, 980), (1213, 987)))
        self.assertEqual(thresholds["training_retry"], (1130, 936, 1300, 1037, .90))

        del points["training_retry"]
        optional_retry = recognize(frame, object(), hit)
        self.assertEqual((optional_retry.page, optional_retry.retry), ("result", None))

        del points["training_got"]
        self.assertEqual(recognize(frame, object(), hit).page, "unknown")

    def test_result_recognizer_checks_full_reward_band_for_double_badge(self):
        frame = np.zeros((1080, 1920, 3), np.uint8)
        points = {
            "training_done": (970, 240),
            "training_got": (960, 292),
            "training_exit": (700, 980),
            "training_retry": (1213, 987),
        }
        seen = {}

        def hit(name, left, top, right, bottom, threshold=.90):
            seen[name] = (left, top, right, bottom, threshold)
            if name == "training_double":
                pt = points.get(name)
                if pt and left <= pt[0] <= right and top <= pt[1] <= bottom:
                    return pt
                return None
            return points.get(name)

        for label, pos in (
            ("two_row", (628, 452)),
            ("single_row_six", (628, 535)),
            ("single_row_centered_few", (850, 535)),
        ):
            points["training_double"] = pos
            with self.subTest(layout=label):
                result = recognize(frame, object(), hit)
                self.assertEqual(result.page, "result")
                self.assertTrue(result.double_badge)
                self.assertEqual(seen["training_double"],
                                 (450, 390, 1470, 620, .84))

        del points["training_double"]
        self.assertFalse(recognize(frame, object(), hit).double_badge)

        def multi_hit(name, left, top, right, bottom, threshold=.90):
            if name == "training_double":
                raise MultipleMatchesError("视觉目标存在多个匹配：training_double")
            return points.get(name)

        self.assertTrue(recognize(frame, object(), multi_hit).double_badge)

        def missing_hit(name, left, top, right, bottom, threshold=.90):
            if name == "training_double":
                raise NavigationError("缺少活动导航模板：training_double")
            return points.get(name)

        with self.assertRaises(NavigationError):
            recognize(frame, object(), missing_hit)

    def test_real_single_row_double_result_frame_is_recognized(self):
        raw = cv2.imread(
            "tests/images/training_result_single_row_double_16x9.png",
            cv2.IMREAD_COLOR,
        )
        self.assertIsNotNone(raw)
        frame = normalize_frame(raw)
        result = recognize(frame, object(), make_hit(frame))
        self.assertEqual(result.page, "result")
        self.assertTrue(result.double_badge)
        self.assertIsNotNone(result.retry)

        # Erasing the orange double badges must return double_badge=False so
        # single-reward settlements cannot be mistaken for doubled ones.
        cleared = frame.copy()
        cleared[500:565, 580:970] = cleared[420:485, 580:970]
        single_result = recognize(cleared, object(), make_hit(cleared))
        self.assertEqual(single_result.page, "result")
        self.assertFalse(single_result.double_badge)

    def test_combat_requires_clock_objective_and_e_key_together(self):
        frame = np.zeros((1080, 1920, 3), np.uint8)
        present = {"combat_clock"}
        task = SimpleNamespace(ocr=lambda **kwargs: [])  # no completion OCR on this frame

        def hit(name, *args, **kwargs):
            return (960, 540) if name in present else None

        self.assertEqual(recognize(frame, task, hit, in_run=True).page, "unknown")
        present.add("combat_objective")
        self.assertEqual(recognize(frame, task, hit, in_run=True).page, "unknown")
        present.add("combat_e_key")
        self.assertEqual(recognize(frame, task, hit, in_run=True).page, "battle")
        present.remove("combat_objective")
        present.add("combat_objective_light")
        self.assertEqual(recognize(frame, task, hit, in_run=True).page, "battle")

        # 重案回顾战斗的目标整行更长：周本流程接受「击败」前缀模板，普通流程不接受。
        present.remove("combat_objective_light")
        present.add("combat_objective_weekly")
        self.assertEqual(recognize(frame, object(), hit, in_run=True).page, "unknown")
        self.assertEqual(
            recognize(frame, object(), hit, in_run=True, target="永恒与瞬息").page,
            "battle",
        )

    def test_flow_keeps_last_frame_and_recognizer_history_for_diagnostics(self):
        session = FakeSession(world())
        flow = TrainingFlow(object(), session, "实战锻炼", lambda: None)
        no_hit = lambda *args, **kwargs: None
        with patch("src.training_flow.make_hit", return_value=no_hit), \
                patch("src.training_flow.recognize",
                      return_value=Scene("double", (1160, 611), energy=30)):
            view = flow.sample(reward=True)
        self.assertEqual(view.page, "double")
        self.assertEqual(flow.last_frame.shape, (1080, 1920, 3))
        context = flow.diagnostic_context()
        self.assertEqual(context["last_page"], "double")
        self.assertEqual(context["last_energy"], 30)
        self.assertEqual(context["last_sample_reward"], True)
        self.assertEqual(context["observed_pages"], ["double"])
        with patch("src.training_flow.make_hit", return_value=no_hit), \
                patch("src.training_flow.recognize", return_value=Scene("unknown")):
            flow.sample()
        self.assertEqual(flow.diagnostic_context()["observed_pages"],
                         ["double", "unknown"])

    def test_real_todo_roam_frame_identifies_the_training_tab_to_click(self):
        frame = cv2.imread("tests/images/training_todo_roam_16x9.png",
                           cv2.IMREAD_COLOR)
        self.assertIsNotNone(frame)
        self.assertEqual(frame.shape[:2], (1080, 1920))

        view = navigation_scene(frame, object(), make_hit(frame))

        self.assertEqual((view.page, view.point), ("roam", (669, 240)))

    def test_f2_training_overview_selects_the_target_category(self):
        frame = np.zeros((1080, 1920, 3), np.uint8)
        points = {
            "training_heading": (664, 239),
            "training_catalog_method": (352, 716),
            "training_catalog_active": (270, 314),
        }

        def hit(name, *args, **kwargs):
            return points.get(name)

        with patch("src.training_flow._balance", return_value=240):
            view = recognize(frame, object(), hit, target="英雄的道路")

        self.assertEqual((view.page, view.point, view.energy),
                         ("prep", (352, 716), 240))

    def test_f2_real_training_overview_opens_each_unselected_category(self):
        raw = cv2.imread("tests/images/training_overview_16x9.png", cv2.IMREAD_COLOR)
        self.assertIsNotNone(raw)
        self.assertEqual(raw.shape[:2], (1440, 2560))
        frame = normalize_frame(raw)
        hit = make_hit(frame)
        expected_points = {
            "日常筹备": (350, 424),
            "潜质探索": (351, 520),
            "行装整顿": (350, 617),
            "手法积累": (352, 716),
        }

        for group, expected_point in expected_points.items():
            with self.subTest(group=group), \
                    patch("src.training_flow._balance", return_value=240):
                view = recognize(frame, object(), hit,
                                 target=TRAINING_GROUPS[group][0])
            self.assertEqual((view.page, view.point, view.energy),
                             ("prep", expected_point, 240))

    def test_f2_training_overview_has_a_direct_exercise_card(self):
        frame = np.zeros((1080, 1920, 3), np.uint8)
        points = {
            "training_heading": (664, 239),
            "training_prep_entry": (352, 424),
            "training_catalog_active": (270, 314),
            "training_target": (656, 317),
            "training_exercise": (656, 646),
            "training_route": (1524, 646),
        }

        def hit(name, *args, **kwargs):
            return points.get(name)

        with patch("src.training_flow._balance", return_value=240):
            view = recognize(frame, object(), hit, target="实战锻炼")

        self.assertEqual((view.page, view.point, view.energy),
                         ("list", (1524, 646), 240))

    def _difficulty_scene(self, *, name="动机分析", label="动机分析·一阶",
                          levels=(1, 3), enter=(1160, 990)):
        def fake_read(task, frame, region):
            if region == (97, 37, 292, 98):
                return [_Word(name, .05, .05)]
            if region == (1432, 88, 1720, 157):
                return [_Word(label, .70, .05)]
            return []

        with patch("src.training_flow._read_levels", return_value=levels), \
                patch("src.training_flow._read", side_effect=fake_read), \
                patch("src.training_flow._balance", return_value=90):
            return _difficulty(np.zeros((1080, 1920, 3), np.uint8), object(),
                               lambda *args, **kwargs: None, "动机分析", enter)

    def test_difficulty_upgrades_to_highest_unlocked_and_checks_title(self):
        scene = self._difficulty_scene()
        self.assertEqual((scene.page, scene.point, scene.level, scene.energy),
                         ("difficulty", (210, 307), 3, 90))
        wrong_name = self._difficulty_scene(name="实战锻炼")
        self.assertEqual(wrong_name.page, "unknown")
        wrong_label = self._difficulty_scene(label="动机分析·二阶")
        self.assertEqual(wrong_label.page, "unknown")
        missing_enter = self._difficulty_scene(levels=(2, 2), enter=None)
        self.assertEqual(missing_enter.page, "unknown")
        ready = self._difficulty_scene(levels=(2, 2), label="动机分析·二阶",
                                      enter=(1160, 990))
        self.assertEqual((ready.page, ready.level, ready.energy), ("enter", 2, 90))


class _FakeTrainingFlow:
    """Deterministic flow surface: records decisions without touching a game."""

    def __init__(self, balances, *, fail_confirm=False, fail_wait=False,
                 goto_error=None, exit_page="world", claim_gain=0, retry_error=None,
                 enter_error=None, enter_error_after=0, dismiss_error=None,
                 dismiss_page="world", retry_unavailable=None):
        self.balances = list(balances)
        self.fail_confirm = fail_confirm
        self.fail_wait = fail_wait
        self.goto_error = goto_error
        self.exit_page = exit_page
        self.claim_gain = claim_gain
        self.retry_error = retry_error
        self.retry_unavailable = retry_unavailable
        self.enter_error = enter_error
        self.enter_error_after = enter_error_after
        self.enters = 0
        self.dismiss_error = dismiss_error
        self.dismiss_page = dismiss_page
        self.calls = []
        self.released = False
        self.last_frame = None
        self.last_view = None
        self.observed_pages = []

    def diagnostic_context(self):
        view = self.last_view
        return {
            "last_page": str(getattr(view, "page", "") or "unknown"),
            "last_energy": getattr(view, "energy", None),
            "last_double_badge": bool(getattr(view, "double_badge", False)),
            "observed_pages": list(self.observed_pages),
        }

    def _record(self, name, *args):
        self.calls.append((name,) + args)

    def goto_list(self):
        if self.goto_error:
            raise TrainingSkip(self.goto_error)
        energy = self.balances.pop(0) if len(self.balances) > 1 else self.balances[0]
        self._record("goto_list", energy)
        return Scene("list", (1240, 145), energy=energy)

    def enter_and_reach_claim(self, list_view, *, limit, baseline, combat_timeout):
        self.enters += 1
        self._record("enter", limit, baseline, combat_timeout)
        if self.enter_error and self.enters > self.enter_error_after:
            raise TrainingTargetUnavailable(self.enter_error)
        page = "double" if limit == 60 else "single"
        y = 611 if page == "double" else 477
        return Scene(page, (1160, y), energy=baseline + self.claim_gain), baseline

    def retry_and_reach_claim(self, result, *, limit, baseline, combat_timeout):
        self._record("retry", result.page, limit, baseline, combat_timeout)
        if self.retry_unavailable:
            raise TrainingTargetUnavailable(self.retry_unavailable)
        if self.retry_error:
            raise RuntimeError(self.retry_error)
        page = "double" if limit == 60 else "single"
        y = 611 if page == "double" else 477
        return Scene(page, (1160, y), energy=baseline + self.claim_gain), baseline

    def choose_rate(self, claim_view, desired, *, baseline):
        self._record("choose_rate", claim_view.page, desired, baseline)
        if claim_view.page != desired:
            raise AssertionError("fake flow only returns the already-selected rate")
        return claim_view

    def confirm_claim(self, claim_view, *, on_verified=None):
        self._record("confirm", claim_view.page)
        if on_verified is not None:
            on_verified(claim_view)
        if self.fail_confirm:
            raise RuntimeError("foreground rejected")

    def wait(self, accepted, timeout=10, *, reason="", reward=False, expected=None):
        self._record("wait", tuple(sorted(accepted)), reward, expected)
        if self.fail_wait:
            raise RuntimeError("settlement not found")
        return Scene("result", double_badge=expected == "double")

    def exit_result(self, result):
        self._record("exit_result", result.page)
        return Scene(self.exit_page)

    def leave_panel_to_world(self):
        self._record("leave_panel_to_world")
        return Scene(self.exit_page)

    def dismiss_indirect_to_world(self):
        self._record("dismiss_indirect")
        if self.dismiss_error:
            raise RuntimeError(self.dismiss_error)
        return Scene(self.dismiss_page)

    def _mouse_up(self):
        self.released = True


class TestTrainingRunnerGuard(unittest.TestCase):
    def test_runner_requires_a_chosen_dungeon(self):
        session = FakeSession(world(), task=FakeOcrTask([]))
        with self.assertRaises(ValueError):
            TrainingRunner(session, stability_timeout=.03, poll=.001,
                           journal=PendingChargeLedger())

    def test_unconfirmed_entry_page_stops_without_input(self):
        session = FakeSession(world(), task=FakeOcrTask([]))
        flow = _FakeTrainingFlow([90], goto_error="未确认历练入口")
        runner = TrainingRunner(session, dungeon="实战锻炼",
                                stability_timeout=.03, poll=.001,
                                journal=PendingChargeLedger())
        runner.flow = flow
        report = runner.run()
        self.assertEqual(report.outcome, "failed")
        self.assertEqual(report.confirmed_runs, 0)
        self.assertIn("未确认", report.reason)
        self.assertEqual(session.clicks, [])
        self.assertEqual(session.keys, [])
        self.assertEqual(flow.calls, [])
        self.assertTrue(flow.released)

class TestTrainingRunnerFlow(unittest.TestCase):
    def make_runner(self, flow, *, mode="until_empty",
                    limit_runs=3, multiplier="auto", reserve=0):
        session = FakeSession(world(), task=FakeOcrTask([]))
        runner = TrainingRunner(
            session, dungeon="实战锻炼", mode=mode, limit_runs=limit_runs,
            multiplier=multiplier, reserve=reserve, stability_timeout=.03, poll=.001,
            combat_timeout=12, journal=PendingChargeLedger())
        runner.flow = flow
        return runner, session

    def test_auto_until_empty_retries_from_result_then_exits_after_final_claim(self):
        flow = _FakeTrainingFlow([90, 30])
        runner, session = self.make_runner(flow)
        report = runner.run()
        self.assertEqual(report.outcome, "completed")
        self.assertTrue(report.claim_confirmed)
        self.assertTrue(report.returned_home)
        self.assertEqual((report.confirmed_runs, report.confirmed_points), (2, 90))
        self.assertEqual(report.started_battles, 2)
        self.assertEqual(session.clicks, [])
        self.assertEqual(session.keys, [])
        self.assertEqual(flow.calls, [
            ("goto_list", 90),
            ("enter", 60, 90, 12),
            ("choose_rate", "double", "double", 90),
            ("confirm", "double"),
            ("wait", ("result",), True, "double"),
            ("retry", "result", 30, 30, 12),
            ("choose_rate", "single", "single", 30),
            ("confirm", "single"),
            ("wait", ("result",), True, "single"),
            ("exit_result", "result"),
        ])
        self.assertTrue(flow.released)

    def test_fixed_double_stops_before_an_unaffordable_next_battle(self):
        flow = _FakeTrainingFlow([90])
        runner, session = self.make_runner(flow, mode="fixed", limit_runs=4,
                                           multiplier="2x")
        report = runner.run()
        self.assertEqual(report.outcome, "partial")
        self.assertEqual(report.confirmed_runs, 1)
        self.assertEqual(report.confirmed_points, 60)
        self.assertTrue(report.claim_confirmed)
        self.assertTrue(report.returned_home)
        self.assertIn("Training target not reached: 1 of 4 run(s) verified", report.reason)
        self.assertIn("30 stamina cannot pay the next selected bill", report.reason)
        self.assertEqual(sum(1 for call in flow.calls if call[0] == "confirm"), 1)
        self.assertEqual(sum(1 for call in flow.calls if call[0] == "goto_list"), 1)
        self.assertNotIn("retry", [call[0] for call in flow.calls])
        self.assertEqual(flow.calls[-1], ("exit_result", "result"))
        self.assertEqual(session.clicks, [])

    def test_auto_chooses_one_run_for_the_odd_remainder(self):
        flow = _FakeTrainingFlow([45])
        runner, _ = self.make_runner(flow)
        report = runner.run()
        self.assertEqual(report.outcome, "completed")
        self.assertEqual((report.confirmed_runs, report.confirmed_points), (1, 30))
        self.assertIn(("enter", 30, 45, 12), flow.calls)
        self.assertIn(("choose_rate", "single", "single", 45), flow.calls)
        self.assertNotIn("double", [call[1] for call in flow.calls
                                    if call[0] == "choose_rate"])

    def test_natural_recovery_before_claim_is_carried_into_the_next_budget(self):
        # 59 only affords one single run.  Naturally recovering to 60 before
        # the claim leaves 30, enough for a second run.  Settling against the
        # stale 59 baseline would incorrectly leave 29 and stop early.
        flow = _FakeTrainingFlow([59, 30], claim_gain=1)
        runner, _ = self.make_runner(flow)
        report = runner.run()
        self.assertEqual(report.outcome, "completed")
        self.assertEqual((report.confirmed_runs, report.confirmed_points), (2, 60))
        self.assertEqual(report.started_battles, 2)
        self.assertEqual([call[1] for call in flow.calls if call[0] == "goto_list"], [59])
        self.assertIn(("retry", "result", 30, 30, 12), flow.calls)
        self.assertEqual(sum(1 for call in flow.calls if call[0] == "enter"), 1)
        self.assertEqual(sum(1 for call in flow.calls if call[0] == "confirm"), 2)

    def test_retry_rejection_after_a_verified_receipt_is_partial_and_does_not_reenter(self):
        flow = _FakeTrainingFlow([90], retry_error="未确认结算页的再来一次按钮")
        runner, session = self.make_runner(flow)
        report = runner.run()
        self.assertEqual(report.outcome, "partial")
        self.assertTrue(report.claim_confirmed)
        self.assertFalse(report.returned_home)
        self.assertEqual((report.confirmed_runs, report.confirmed_points), (1, 60))
        self.assertIn("未确认结算页的再来一次按钮", report.reason)
        self.assertEqual([call[0] for call in flow.calls], [
            "goto_list", "enter", "choose_rate", "confirm", "wait", "retry",
        ])
        self.assertEqual(sum(1 for call in flow.calls if call[0] == "goto_list"), 1)
        self.assertNotIn("exit_result", [call[0] for call in flow.calls])
        self.assertEqual(session.clicks, [])
        self.assertTrue(flow.released)

    def test_retry_keeps_auto_multiplier_for_the_next_round(self):
        flow = _FakeTrainingFlow([150])
        runner, _ = self.make_runner(flow, mode="fixed", limit_runs=2)
        report = runner.run()
        self.assertEqual(report.outcome, "completed")
        self.assertEqual((report.confirmed_runs, report.confirmed_points), (2, 120))
        self.assertEqual(flow.calls, [
            ("goto_list", 150),
            ("enter", 60, 150, 12),
            ("choose_rate", "double", "double", 150),
            ("confirm", "double"),
            ("wait", ("result",), True, "double"),
            ("retry", "result", 60, 90, 12),
            ("choose_rate", "double", "double", 90),
            ("confirm", "double"),
            ("wait", ("result",), True, "double"),
            ("exit_result", "result"),
        ])
        self.assertEqual(sum(1 for call in flow.calls if call[0] in ("enter", "goto_list")), 2)

    def test_claim_click_failure_stops_without_waiting_for_result(self):
        flow = _FakeTrainingFlow([90], fail_confirm=True)
        runner, _ = self.make_runner(flow)
        report = runner.run()
        self.assertEqual(report.outcome, "failed")
        self.assertFalse(report.claim_confirmed)
        self.assertEqual((report.confirmed_runs, report.confirmed_points), (0, 0))
        self.assertEqual([call[0] for call in flow.calls],
                         ["goto_list", "enter", "choose_rate", "confirm"])
        self.assertNotIn("wait", [call[0] for call in flow.calls])
        self.assertNotIn("exit_result", [call[0] for call in flow.calls])

    def test_stale_claim_check_stops_before_authorising_or_clicking(self):
        flow = _FakeTrainingFlow([90])

        def stale(claim_view, *, on_verified=None):
            flow._record("confirm", claim_view.page)
            raise RuntimeError("领奖页面已变化")

        flow.confirm_claim = stale
        runner, _ = self.make_runner(flow)
        report = runner.run()
        self.assertEqual(report.outcome, "failed")
        self.assertIn("未发送领取点击", report.reason)
        self.assertEqual([call[0] for call in flow.calls],
                         ["goto_list", "enter", "choose_rate", "confirm"])

    def test_unconfirmed_settlement_stops_without_retrying(self):
        flow = _FakeTrainingFlow([90], fail_wait=True)
        runner, _ = self.make_runner(flow)
        report = runner.run()
        self.assertEqual(report.outcome, "failed")
        self.assertFalse(report.claim_confirmed)
        self.assertIn(("wait", ("result",), True, "double"), flow.calls)
        self.assertNotIn("exit_result", [call[0] for call in flow.calls])

    def test_failed_training_saves_diagnostic_with_last_recognizer_page(self):
        flow = _FakeTrainingFlow([90], fail_wait=True)
        flow.last_view = Scene("double", (1160, 611), energy=30)
        flow.observed_pages = ["world", "roam", "double"]
        flow.last_frame = np.full((1080, 1920, 3), 70, np.uint8)
        runner, session = self.make_runner(flow)
        session.save_diagnostic = Mock(
            return_value="reports/daily/diagnostics/training-failure.png")
        report = runner.run()
        self.assertEqual(report.outcome, "failed")
        session.save_diagnostic.assert_called_once()
        frame, section = session.save_diagnostic.call_args.args
        self.assertEqual(frame.shape, (720, 1280, 3))
        self.assertEqual(section, "training")
        options = session.save_diagnostic.call_args.kwargs
        self.assertEqual(options["code"], "training_receipt")
        self.assertIn("no retry is allowed", options["error"])
        details = options["details"]
        self.assertEqual(details["last_page"], "double")
        self.assertEqual(details["observed_pages"], ["world", "roam", "double"])
        self.assertEqual(details["mode"], "until_empty")
        self.assertEqual(details["confirmed_runs"], 0)
        self.assertIn("Failure diagnostic saved for training", training_report_text(report))

    def test_failed_training_falls_back_to_flow_frame_when_capture_unavailable(self):
        flow = _FakeTrainingFlow([90], fail_wait=True)
        flow.last_frame = np.full((1080, 1920, 3), 77, np.uint8)
        runner, session = self.make_runner(flow)
        session.capture = lambda: None
        session.save_diagnostic = Mock(
            return_value="reports/daily/diagnostics/training-fallback.png")
        report = runner.run()
        self.assertEqual(report.outcome, "failed")
        session.save_diagnostic.assert_called_once()
        frame = session.save_diagnostic.call_args.args[0]
        self.assertEqual(frame.shape, (720, 1280, 3))
        self.assertEqual(int(frame.mean()), 77)
        self.assertEqual(session.save_diagnostic.call_args.kwargs["details"]["last_page"],
                         "unknown")

    def test_stopped_training_does_not_save_a_failure_diagnostic(self):
        flow = _FakeTrainingFlow([90])

        def stopped():
            raise RewardsError("已停止", code="stopped")

        flow.goto_list = stopped
        runner, session = self.make_runner(flow)
        session.save_diagnostic = Mock(return_value="unexpected.png")
        report = runner.run()
        self.assertEqual(report.outcome, "stopped")
        session.save_diagnostic.assert_not_called()

    def test_entrance_view_after_exit_is_not_reported_as_world(self):
        flow = _FakeTrainingFlow([90], exit_page="gate_walk")
        runner, _ = self.make_runner(flow, mode="fixed", limit_runs=2,
                                     multiplier="2x")
        report = runner.run()
        self.assertEqual(report.outcome, "partial")
        self.assertTrue(report.claim_confirmed)
        self.assertEqual((report.confirmed_runs, report.confirmed_points), (1, 60))
        self.assertFalse(report.returned_home)
        self.assertIn("未确认回到世界主界面", report.reason)
        self.assertEqual(sum(1 for call in flow.calls if call[0] == "goto_list"), 1)

    def test_fixed_one_run_with_explicit_double_completes_one_doubled_battle(self):
        flow = _FakeTrainingFlow([240])
        runner, session = self.make_runner(flow, mode="fixed", limit_runs=1,
                                           multiplier="2x")
        report = runner.run()
        self.assertEqual(report.outcome, "completed")
        self.assertTrue(report.claim_confirmed)
        self.assertEqual((report.confirmed_runs, report.confirmed_points), (1, 60))
        self.assertEqual(report.started_battles, 1)
        self.assertIn(("enter", 60, 240, 12), flow.calls)
        self.assertIn(("choose_rate", "double", "double", 240), flow.calls)
        self.assertIn(("confirm", "double"), flow.calls)
        self.assertEqual(sum(1 for call in flow.calls if call[0] == "goto_list"), 1)
        self.assertNotIn("retry", [call[0] for call in flow.calls])
        self.assertEqual(session.clicks, [])
        self.assertEqual(session.keys, [])
        self.assertTrue(flow.released)

    def test_reserve_exits_after_each_claim_and_rereads_instead_of_retrying(self):
        flow = _FakeTrainingFlow([150, 90, 60, 30])
        runner, session = self.make_runner(flow, reserve=30)
        report = runner.run()
        self.assertEqual(report.outcome, "completed")
        self.assertTrue(report.returned_home)
        self.assertEqual(report.reserved_stamina, 30)
        self.assertEqual((report.confirmed_runs, report.confirmed_points), (3, 150))
        self.assertEqual(report.started_battles, 3)
        names = [call[0] for call in flow.calls]
        self.assertNotIn("retry", names)
        self.assertEqual(names.count("exit_result"), 3)
        self.assertEqual(names.count("enter"), 3)
        self.assertEqual(names.count("goto_list"), 4)
        self.assertEqual([call[1] for call in flow.calls if call[0] == "goto_list"],
                         [150, 90, 60, 30])
        self.assertEqual(flow.calls[-1], ("leave_panel_to_world",))
        self.assertTrue(any("stamina re-read after receipt: 30/240" in note
                            for note in report.notes))
        self.assertEqual(session.clicks, [])
        self.assertTrue(flow.released)

    def test_reserve_uses_actual_balance_reread_after_a_battle(self):
        # 90 with 30 reserved buys one doubled battle, not two.  The receipt
        # estimate leaves 30; natural recovery before the re-read raises the
        # actual balance to 60, which then pays one more single battle.
        flow = _FakeTrainingFlow([90, 60, 30])
        runner, _ = self.make_runner(flow, reserve=30)
        report = runner.run()
        self.assertEqual(report.outcome, "completed")
        self.assertEqual((report.confirmed_runs, report.confirmed_points), (2, 90))
        self.assertEqual([call[1] for call in flow.calls if call[0] == "goto_list"],
                         [90, 60, 30])
        self.assertNotIn("retry", [call[0] for call in flow.calls])
        self.assertIn(("enter", 30, 60, 12), flow.calls)
        self.assertEqual(flow.calls[-1], ("leave_panel_to_world",))

    def test_reserve_never_enters_when_balance_equals_the_reserve(self):
        flow = _FakeTrainingFlow([30, 60])
        runner, _ = self.make_runner(flow, reserve=30)
        report = runner.run()
        self.assertEqual(report.outcome, "completed")
        self.assertEqual((report.confirmed_runs, report.confirmed_points), (0, 0))
        self.assertTrue(report.returned_home)
        self.assertEqual(report.started_battles, 0)
        self.assertEqual(flow.calls, [("goto_list", 30), ("leave_panel_to_world",)])

    def test_reserve_fixed_target_partial_still_leaves_panel_and_reports_shortfall(self):
        flow = _FakeTrainingFlow([150, 90, 30])
        runner, _ = self.make_runner(flow, mode="fixed", limit_runs=3,
                                     multiplier="2x", reserve=30)
        report = runner.run()
        self.assertEqual(report.outcome, "partial")
        self.assertTrue(report.returned_home)
        self.assertEqual((report.confirmed_runs, report.confirmed_points), (2, 120))
        self.assertIn("Training target not reached: 2 of 3 run(s) verified", report.reason)
        self.assertIn("30 stamina cannot pay the next selected bill with 30 reserved",
                      report.reason)
        self.assertEqual(flow.calls[-1], ("leave_panel_to_world",))
        self.assertNotIn("retry", [call[0] for call in flow.calls])

    def test_indirect_dungeon_skips_only_before_any_confirmed_input(self):
        ledger = PendingChargeLedger()
        flow = _FakeTrainingFlow([90], enter_error="没有副本直达按钮，未前往或追踪")
        runner, session = self.make_runner(flow, mode="fixed", limit_runs=1)
        runner.journal = ledger
        runner.skip_unavailable = True
        report = runner.run()
        self.assertEqual(report.outcome, "skipped")
        self.assertEqual((report.confirmed_runs, report.confirmed_points), (0, 0))
        self.assertEqual(report.started_battles, 0)
        self.assertTrue(report.returned_home)
        self.assertFalse(report.claim_confirmed)
        self.assertIn("跳过此项", report.reason)
        self.assertEqual(session.clicks, [])
        self.assertEqual(session.keys, [])
        self.assertIn(("dismiss_indirect",), flow.calls)
        self.assertEqual(ledger.pending_records(), ())

    def test_indirect_skip_is_disabled_by_default(self):
        flow = _FakeTrainingFlow([90], enter_error="没有副本直达按钮，未前往或追踪")
        runner, _ = self.make_runner(flow, mode="fixed", limit_runs=1)
        report = runner.run()
        self.assertEqual(report.outcome, "failed")
        self.assertIn("没有副本直达按钮", report.reason)
        self.assertNotIn(("dismiss_indirect",), flow.calls)

    def test_indirect_skip_never_dismisses_after_a_confirmed_battle(self):
        flow = _FakeTrainingFlow([120], retry_unavailable="没有副本直达按钮，未前往或追踪")
        runner, _ = self.make_runner(flow, mode="fixed", limit_runs=2)
        runner.skip_unavailable = True
        report = runner.run()
        self.assertEqual(report.outcome, "partial")
        self.assertEqual(report.confirmed_runs, 1)
        self.assertEqual(report.started_battles, 1)
        self.assertNotIn(("dismiss_indirect",), flow.calls)
        self.assertIn("没有副本直达按钮", report.reason)

    def test_indirect_skip_requires_confirmed_world_return(self):
        flow = _FakeTrainingFlow([90], enter_error="没有副本直达按钮，未前往或追踪",
                                 dismiss_page="battle")
        runner, _ = self.make_runner(flow, mode="fixed", limit_runs=1)
        runner.skip_unavailable = True
        report = runner.run()
        self.assertEqual(report.outcome, "failed")
        self.assertFalse(report.returned_home)
        self.assertIn("未确认回到世界主界面", report.reason)


class _FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class _FlowSession:
    def __init__(self):
        self.clicks = []
        self.keys = []
        self.scrolls = []

    def click(self, x, y):
        self.clicks.append((x, y))

    def press(self, key):
        self.keys.append(key)

    def scroll(self, x, y, count):
        self.scrolls.append((x, y, count))


class TestTrainingFlowExit(unittest.TestCase):
    def make_flow(self, pages, *, task=None):
        pages = list(pages)
        clock = _FakeClock()
        session = _FlowSession()

        def sleep(seconds):
            clock.sleep(seconds)

        flow = TrainingFlow(task or SimpleNamespace(), session, "实战锻炼", lambda: None,
                            clock=clock, sleep=sleep)
        seen = []

        def sample(reward=False, in_run=False):
            seen.append((reward, in_run))
            return pages.pop(0) if len(pages) > 1 else pages[0]

        flow.sample = sample
        return flow, session, seen

    def test_exit_clicks_result_with_ordinary_recognizer_and_confirms_world(self):
        flow, session, seen = self.make_flow([
            Scene("result", (700, 980)), Scene("world"),
        ])
        end = flow.exit_result(Scene("result", (700, 980)))
        self.assertEqual(end.page, "world")
        self.assertEqual(seen, [(False, False), (False, False), (False, False)])
        self.assertEqual(len(session.clicks), 1)
        self.assertAlmostEqual(session.clicks[0][0], 700 * 1280 / 1920)
        self.assertAlmostEqual(session.clicks[0][1], 980 * 720 / 1080)
        self.assertEqual(session.keys, [])

    def test_dismiss_indirect_only_presses_escape_until_world_is_confirmed(self):
        flow, session, seen = self.make_flow([Scene("world")])
        frames = [TrainingTargetUnavailable("没有副本直达按钮，未前往或追踪"),
                  TrainingSkip("仍是间接详情页"),
                  TrainingTargetUnavailable("没有副本直达按钮，未前往或追踪"),
                  Scene("world")]

        def sample(reward=False, in_run=False):
            seen.append((reward, in_run))
            frame = frames.pop(0) if len(frames) > 1 else frames[0]
            if isinstance(frame, BaseException):
                raise frame
            return frame

        flow.sample = sample
        end = flow.dismiss_indirect_to_world()
        self.assertEqual(end.page, "world")
        self.assertEqual(session.keys, ["esc", "esc"])
        self.assertEqual(session.clicks, [])
        self.assertEqual(session.scrolls, [])
        self.assertEqual(seen, [(False, False)] * 4)

    def test_dismiss_indirect_stops_when_a_battle_or_result_page_appears(self):
        for page in ("battle", "result", "double", "single", "unknown"):
            with self.subTest(page=page):
                flow, session, _ = self.make_flow([
                    TrainingTargetUnavailable("没有副本直达按钮，未前往或追踪"), Scene(page)])
                calls = []

                def sample(reward=False, in_run=False):
                    calls.append((reward, in_run))
                    if len(calls) == 1:
                        raise TrainingTargetUnavailable("没有副本直达按钮，未前往或追踪")
                    return Scene(page)

                flow.sample = sample
                with self.assertRaisesRegex(TrainingSkip, "未继续按键"):
                    flow.dismiss_indirect_to_world()
                # Only the initial Esc used to leave the indirect page was sent;
                # nothing more is pressed once a battle/result page is seen.
                self.assertEqual(session.keys, ["esc"])
                self.assertEqual(session.clicks, [])

    def test_dismiss_indirect_times_out_without_sending_extra_keys(self):
        flow, session, _ = self.make_flow([Scene("world")])

        def sample(reward=False, in_run=False):
            raise TrainingTargetUnavailable("没有副本直达按钮，未前往或追踪")

        flow.sample = sample
        with self.assertRaisesRegex(RuntimeError, "未确认世界主界面"):
            flow.dismiss_indirect_to_world()
        self.assertTrue(session.keys)
        self.assertEqual(set(session.keys), {"esc"})
        self.assertEqual(session.clicks, [])

    def test_retry_clicks_result_button_once_and_enters_combat_flow(self):
        result = Scene("result", (700, 980), double_badge=True, retry=(1213, 987))
        flow, session, seen = self.make_flow([
            result, Scene("battle"), Scene("battle"),
        ])
        expected_claim = Scene("single", (1160, 477), 30)
        flow._fight = lambda: expected_claim
        claim, base = flow.retry_and_reach_claim(result, limit=30, baseline=30,
                                                 combat_timeout=12)
        self.assertEqual((claim, base), (expected_claim, 30))
        self.assertEqual(len(session.clicks), 1)
        self.assertAlmostEqual(session.clicks[0][0], 1213 * 1280 / 1920)
        self.assertAlmostEqual(session.clicks[0][1], 987 * 720 / 1080)
        self.assertEqual(session.keys, [])
        self.assertEqual(seen, [(False, False)] * 3)
        self.assertEqual(flow.combat_timeout, 12)

    def test_retry_without_a_confirmed_button_clicks_nothing(self):
        result = Scene("result", (700, 980), retry=(1213, 987))
        for fresh, message in [
            (Scene("result", (700, 980)), "未确认结算页的再来一次按钮"),
            (Scene("single", (1160, 477), 30), "结算页或奖励倍率已变化"),
        ]:
            with self.subTest(message=message):
                flow, session, seen = self.make_flow([fresh])
                with self.assertRaisesRegex(RuntimeError, message):
                    flow.retry_and_reach_claim(result, limit=30, baseline=30)
                self.assertEqual(session.clicks, [])
                self.assertEqual(session.keys, [])
                self.assertEqual(seen, [(False, False)])

    def test_retry_requires_an_affordable_verified_budget_before_reading_the_frame(self):
        result = Scene("result", (700, 980), retry=(1213, 987))
        flow, session, seen = self.make_flow([result])
        with self.assertRaisesRegex(TrainingSkip, "未确认领奖后的精力预算"):
            flow.retry_and_reach_claim(result, limit=60, baseline=30)
        self.assertEqual((session.clicks, session.keys, seen), ([], [], []))

    def test_retry_timing_out_after_one_click_never_repeats_the_input(self):
        result = Scene("result", (700, 980), retry=(1213, 987))
        flow, session, seen = self.make_flow([result, result])
        with self.assertRaisesRegex(RuntimeError, "未重复点击"):
            flow.retry_and_reach_claim(result, limit=30, baseline=30)
        self.assertEqual(len(session.clicks), 1)
        self.assertEqual(session.keys, [])
        self.assertGreaterEqual(len(seen), 2)
        self.assertTrue(all(flag == (False, False) for flag in seen))

    def test_transient_entrance_is_observed_without_extra_input(self):
        flow, session, seen = self.make_flow([
            Scene("result", (700, 980)), Scene("gate_walk"),
        ])
        end = flow.exit_result(Scene("result", (700, 980)))
        self.assertEqual(end.page, "gate_walk")
        self.assertEqual(len(session.clicks), 1)
        self.assertEqual(session.keys, [])
        self.assertGreater(len(seen), 3)
        self.assertTrue(all(flag == (False, False) for flag in seen))

    def test_delayed_world_hud_after_exit_is_awaited_read_only(self):
        flow, session, seen = self.make_flow(
            [Scene("result", (700, 980))] + [Scene("gate_walk")] * 20 + [Scene("world")])
        end = flow.exit_result(Scene("result", (700, 980)))
        self.assertEqual(end.page, "world")
        self.assertGreater(flow.clock(), 1.5)
        self.assertEqual(len(session.clicks), 1)
        self.assertEqual(session.keys, [])
        self.assertTrue(all(flag == (False, False) for flag in seen))

    def test_leave_panel_closes_with_escape_only_and_confirms_world(self):
        flow, session, seen = self.make_flow([
            Scene("list", (1240, 145), energy=30), Scene("roam"), Scene("world"),
        ])
        end = flow.leave_panel_to_world()
        self.assertEqual(end.page, "world")
        self.assertEqual(session.keys, ["esc"])
        self.assertEqual(session.clicks, [])
        self.assertTrue(all(flag == (False, False) for flag in seen))

    def test_leave_panel_never_presses_a_key_outside_the_training_panel(self):
        flow, session, seen = self.make_flow([Scene("battle")])
        with self.assertRaisesRegex(TrainingSkip, "未发送返回按键"):
            flow.leave_panel_to_world()
        self.assertEqual((session.keys, session.clicks), ([], []))
        self.assertEqual(seen, [(False, False)])

    def test_reward_hud_without_a_marker_requests_bounded_camera_search(self):
        frame = reward_distance_frame((960, 540))
        present = set()

        def hit(name, *args, **kwargs):
            return (960, 540) if name in present else None

        self.assertEqual(_reward_marker(frame, hit).page, "unknown")
        present.update({"hud_h", "hud_alt"})
        self.assertEqual(_reward_marker(frame, hit).page, "reward_scan")
        present.add("training_mark")
        self.assertEqual(_reward_marker(frame, hit).page, "reward_walk")
        present.remove("training_mark")
        present.add("training_mark_close")
        self.assertEqual(_reward_marker(frame, hit).page, "reward_walk")
        present.remove("hud_alt")
        self.assertEqual(_reward_marker(frame, hit).page, "unknown")

    def test_reward_marker_uses_side_icon_position_without_the_old_artifacts(self):
        placements = [(324, 366), (1644, 366), (700, 366), (1250, 366), (930, 366)]
        frame = reward_distance_frame(*placements)
        point = {"side": (324, 366)}
        requested = []

        def hit(name, *args, **kwargs):
            requested.append(name)
            if name in {"hud_h", "hud_alt"}:
                return 960, 540
            if name == "training_reward_side":
                return point["side"]
            return None

        # A side crest with its distance readout is valid at any horizontal
        # position; visible real frames measure below the old right-edge gate.
        for x, page in [(324, "reward_left"), (1644, "reward_right"),
                        (700, "reward_left_small"), (1250, "reward_right_small"),
                        (930, "reward_walk")]:
            point["side"] = (x, 366)
            self.assertEqual(_reward_marker(frame, hit).page, page)
        self.assertNotIn("training_reward_right", requested)
        self.assertNotIn("training_reward_arrow", requested)
        # The narrow forward-crest templates are checked independently of the
        # wide side template; they confirm whether an unlabeled crest is ahead.
        self.assertIn("training_mark", requested)
        self.assertIn("training_mark_close", requested)

    def test_reward_marker_admits_the_close_marker_measured_on_real_frames(self):
        frame = reward_distance_frame((1046, 196))
        thresholds = {}

        def hit(name, *args, **kwargs):
            if name in {"hud_h", "hud_alt"}:
                return 960, 540
            if name == "training_reward_side":
                return None
            if name == "training_mark_close":
                thresholds[name] = args[-1]
                return 1046, 196
            if name == "training_mark":
                thresholds[name] = args[-1]
            return None

        marker = _reward_marker(frame, hit)
        self.assertEqual(marker.page, "reward_right_small")
        self.assertEqual(marker.reward_dx, 86)
        # The strict template already found the crest; do not ask the
        # permissive fallback as well.
        self.assertEqual(thresholds, {"training_mark_close": .65})

    def test_reward_marker_does_not_query_the_permissive_crest_after_close_matches(self):
        # Regression for #60: on the reported frame the close crest matched at
        # the true marker, while the low-threshold regular template also hit
        # background scenery.  make_hit() rejects multiple regular matches, so
        # probing it after close had succeeded turned a valid marker into
        # ``视觉目标存在多个匹配：training_mark``.
        frame = np.full((1080, 1920, 3), 35, np.uint8)
        asked = []

        def hit(name, *args, **kwargs):
            asked.append(name)
            if name in {"hud_h", "hud_alt"}:
                return 960, 540
            if name in {"training_reward_side", "training_mark_close"}:
                return 1522, 307
            if name == "training_mark":
                raise NavigationError("视觉目标存在多个匹配：training_mark")
            return None

        marker = _reward_marker(frame, hit)
        self.assertEqual(marker.page, "reward_right")
        self.assertEqual(marker.reward_dx, 562)
        self.assertTrue(marker.reward_crest)
        self.assertNotIn("training_mark", asked)

    def test_reward_marker_separates_label_less_forward_crest_from_behind_side_form(self):
        # The wide side template also matches the behind/overshot form.  The
        # forward reward crest without its distance text matches the narrower
        # close/regular templates as well.  Live measurements: forward
        # .89/.98, behind side-only .36/.46 for those two templates.
        frame = np.full((1080, 1920, 3), 35, np.uint8)
        centre = [1105, 183]
        present = {"training_reward_side"}

        def hit(key, *args, **kwargs):
            if key in {"hud_h", "hud_alt"}:
                return 960, 540
            return tuple(centre) if key in present else None

        behind = _reward_marker(frame, hit)
        self.assertEqual(behind.page, "reward_scan")
        self.assertTrue(behind.reward_crest)

        for forward in ("training_mark_close", "training_mark"):
            present.add(forward)
            marker = _reward_marker(frame, hit)
            self.assertEqual(marker.page, "reward_right_small")
            self.assertEqual(marker.reward_dx, 145)
            self.assertTrue(marker.reward_crest)
            present.remove(forward)

        # Either narrow forward template alone is also enough at screen centre.
        centre[0] = 960
        present.clear()
        for forward in ("training_mark_close", "training_mark"):
            present.add(forward)
            marker = _reward_marker(frame, hit)
            self.assertEqual(marker.page, "reward_walk")
            self.assertTrue(marker.reward_crest)
            present.remove(forward)

    def test_reward_readout_uses_local_contrast_not_just_a_bright_background(self):
        centre = (1046, 196)
        frame = reward_distance_frame(centre)

        def side_only(key, *args, **kwargs):
            if key in {"hud_h", "hud_alt"}:
                return 960, 540
            return centre if key == "training_reward_side" else None

        self.assertEqual(_reward_marker(frame, side_only).page, "reward_right_small")
        # Smooth bright scenery is not a distance readout.  With only the wide
        # side template present, it must not be mistaken for a forward crest.
        bright = np.full((1080, 1920, 3), 230, np.uint8)
        behind = _reward_marker(bright, side_only)
        self.assertEqual(behind.page, "reward_scan")
        self.assertTrue(behind.reward_crest)
        missing = _reward_marker(bright, lambda key, *a, **k: (
            (960, 540) if key in {"hud_h", "hud_alt"} else None
        ))
        self.assertEqual(missing.page, "reward_scan")
        self.assertFalse(missing.reward_crest)

    def test_reward_approach_turns_until_marker_is_visible_then_walks(self):
        flow, session, _ = self.make_flow([])
        state = {"turns": 0, "prompt": False}

        def sample(reward=False, in_run=False):
            if state["prompt"]:
                return Scene("reward_prompt")
            return Scene("reward_walk") if state["turns"] >= 3 else Scene("reward_scan")

        def turn(direction):
            self.assertEqual(direction, "right")
            state["turns"] += 1

        def walk(key, seconds):
            self.assertEqual((key, seconds), ("w", .12))
            state["prompt"] = True

        flow.sample = sample
        flow._turn = turn
        flow._hold_key = walk
        result = flow._approach(
            Scene("reward_scan"), "reward_walk", "reward_prompt", reward=True
        )

        self.assertEqual(result.page, "reward_prompt")
        self.assertEqual(state["turns"], 3)
        self.assertEqual(session.keys, [])
        self.assertEqual(session.clicks, [])

    def test_reward_camera_search_keeps_going_after_the_old_bounded_sweep(self):
        flow, session, _ = self.make_flow([])
        state = {"turns": 0, "prompt": False}
        calls = []

        def sample(reward=False, in_run=False):
            if state["prompt"]:
                return Scene("reward_prompt")
            return (Scene("reward_walk") if state["turns"] >= 40
                    else Scene("reward_scan"))

        def turn(direction):
            calls.append(direction)
            state["turns"] += 1

        def walk(key, seconds):
            state["prompt"] = True

        flow.sample = sample
        flow._turn = turn
        flow._hold_key = walk
        result = flow._approach(
            Scene("reward_scan"), "reward_walk", "reward_prompt", reward=True
        )

        self.assertEqual(result.page, "reward_prompt")
        self.assertEqual(calls, ["right"] * 40)
        self.assertEqual(session.keys, [])
        self.assertEqual(session.clicks, [])

    def test_reward_approach_turns_left_and_overshoot_reverses_only_one_small_step(self):
        flow, session, _ = self.make_flow([])
        state = {"stage": "reward_left", "turns": []}

        def sample(reward=False, in_run=False):
            return Scene(state["stage"])

        def turn(direction):
            state["turns"].append(direction)
            state["stage"] = ("reward_right" if direction == "left"
                              else "reward_prompt")

        flow.sample = sample
        flow._turn = turn
        result = flow._approach(
            Scene("reward_left"), "reward_walk", "reward_prompt", reward=True
        )

        self.assertEqual(result.page, "reward_prompt")
        self.assertEqual(state["turns"], ["left", "right_small"])
        self.assertEqual(session.keys, [])
        self.assertEqual(session.clicks, [])

    def test_reward_marker_lost_after_facing_waits_without_blind_walk(self):
        flow, session, _ = self.make_flow([])
        state = {"stage": "reward_left"}
        pressed = []
        turns = []

        def sample(reward=False, in_run=False):
            return Scene(state["stage"])

        def turn(direction):
            turns.append(direction)
            # The marker disappears after the left correction without drawing
            # the prompt yet.  The next right search finds the prompt.
            state["stage"] = "reward_scan" if direction == "left" else "reward_prompt"

        def walk(key, seconds):
            pressed.append((key, seconds))

        flow.sample = sample
        flow._turn = turn
        flow._hold_key = walk
        result = flow._approach(
            Scene("reward_left"), "reward_walk", "reward_prompt", reward=True
        )

        self.assertEqual(result.page, "reward_prompt")
        self.assertEqual(pressed, [])
        self.assertEqual(turns, ["left", "right"])
        self.assertEqual(session.keys, [])
        self.assertEqual(session.clicks, [])

    def test_reward_turn_following_does_not_stop_at_the_old_mouse_budget(self):
        flow, session, _ = self.make_flow([])
        calls = []
        state = {"prompt": False}

        def sample(reward=False, in_run=False):
            if state["prompt"]:
                return Scene("reward_prompt")
            return (Scene("reward_walk") if len(calls) >= 42
                    else Scene("reward_left"))

        flow._turn = calls.append
        flow._hold_key = lambda key, seconds: state.update(prompt=True)
        flow.sample = sample

        result = flow._approach(
            Scene("reward_left"), "reward_walk", "reward_prompt", reward=True
        )

        self.assertEqual(result.page, "reward_prompt")
        self.assertEqual(len(calls), 42)
        self.assertEqual(set(calls), {"left"})
        self.assertEqual(session.keys, [])
        self.assertEqual(session.clicks, [])

    def test_reward_approach_keeps_fine_correcting_after_overshoot(self):
        flow, session, _ = self.make_flow([])
        state = {"stage": "reward_left", "turns": []}

        def sample(reward=False, in_run=False):
            return Scene(state["stage"])

        def turn(command):
            state["turns"].append(command)
            # First coarse turn overshoots, the medium correction also crosses
            # the centre, then fine corrections stay on the needed side and
            # eventually reach the centred walk state.
            if state["stage"] == "reward_left" and command == "left":
                state["stage"] = "reward_right"
            elif state["stage"] == "reward_right" and command == "right_small":
                state["stage"] = "reward_left_small"
            elif state["stage"] == "reward_left_small" and command == "left_fine":
                state["stage"] = "reward_walk"
            elif state["stage"] == "reward_right_small" and command == "right_fine":
                state["stage"] = "reward_prompt"

        def walk(key, seconds):
            if state["stage"] == "reward_walk":
                state["stage"] = "reward_right_small"

        flow.sample = sample
        flow._turn = turn
        flow._hold_key = walk
        result = flow._approach(
            Scene("reward_left"), "reward_walk", "reward_prompt", reward=True
        )

        self.assertEqual(result.page, "reward_prompt")
        self.assertEqual(state["turns"], ["left", "right_small", "left_fine", "right_fine"])
        self.assertEqual(session.keys, [])
        self.assertEqual(session.clicks, [])

    def test_reward_marker_lost_after_walking_waits_then_searches_without_blind_taps(self):
        flow, session, _ = self.make_flow([])
        state = {"stage": "reward_walk"}
        pressed = []
        turns = []
        infos = []
        flow.task = SimpleNamespace(
            info_set=lambda title, message: infos.append((title, message))
        )

        def sample(reward=False, in_run=False):
            return Scene(state["stage"])

        def walk(key, seconds):
            pressed.append((key, seconds))
            # The last step carried the character past the interaction point;
            # the guidance marker is gone rather than showing a close prompt.
            state["stage"] = "reward_scan"

        def turn(command):
            turns.append(command)
            state["stage"] = "reward_prompt"

        flow.sample = sample
        flow._hold_key = walk
        flow._turn = turn
        result = flow._approach(
            Scene("reward_walk"), "reward_walk", "reward_prompt", reward=True
        )

        self.assertEqual(result.page, "reward_prompt")
        # One visible-marker step, then a stationary prompt poll; no forward
        # taps while the marker is missing.  Only then does it turn.
        self.assertEqual(pressed, [("w", .12)])
        self.assertEqual(turns, ["right"])
        self.assertGreaterEqual(flow.clock(), _REWARD_PROMPT_WAIT)
        self.assertTrue(any("原地等待交互提示" in message for _, message in infos))
        self.assertEqual(session.keys, [])
        self.assertEqual(session.clicks, [])

    def test_reward_marker_lost_after_walking_catches_late_prompt_while_waiting(self):
        flow, session, _ = self.make_flow([])
        state = {"stage": "reward_walk", "polls": 0}
        pressed = []
        turns = []

        def sample(reward=False, in_run=False):
            if state["stage"] == "reward_scan":
                state["polls"] += 1
                if state["polls"] >= 8:
                    return Scene("reward_prompt")
            return Scene(state["stage"])

        def walk(key, seconds):
            pressed.append((key, seconds))
            state["stage"] = "reward_scan"

        flow.sample = sample
        flow._hold_key = walk
        flow._turn = lambda command: turns.append(command)
        result = flow._approach(
            Scene("reward_walk"), "reward_walk", "reward_prompt", reward=True
        )

        self.assertEqual(result.page, "reward_prompt")
        self.assertEqual(pressed, [("w", .12)])
        # The F prompt appeared while polling in place, so the camera never
        # turned away from it and no extra forward tap was sent.
        self.assertEqual(turns, [])
        self.assertGreaterEqual(flow.clock(), .2)
        self.assertEqual(session.keys, [])
        self.assertEqual(session.clicks, [])

    def test_reward_drift_after_a_step_uses_fine_correction_before_walking_again(self):
        flow, session, _ = self.make_flow([])
        state = {"stage": "reward_walk", "dx": 0}
        pressed = []
        turns = []

        def sample(reward=False, in_run=False):
            return Scene(state["stage"], reward_dx=state["dx"])

        def walk(key, seconds):
            pressed.append((key, seconds))
            # Walking drifts the crest slightly to the right (86px).  It is
            # still visible, but no longer centred enough for another step.
            state["stage"] = "reward_right_small"
            state["dx"] = 86

        def turn(command):
            turns.append(command)
            self.assertEqual(command, "right_fine")
            state["stage"] = "reward_prompt"

        flow.sample = sample
        flow._hold_key = walk
        flow._turn = turn
        result = flow._approach(
            Scene("reward_walk", reward_dx=0), "reward_walk", "reward_prompt", reward=True
        )

        self.assertEqual(result.page, "reward_prompt")
        self.assertEqual(pressed, [("w", .12)])
        self.assertEqual(turns, ["right_fine"])
        self.assertEqual(session.keys, [])
        self.assertEqual(session.clicks, [])

    def test_reward_walk_lengthens_hold_toward_visible_marker_then_stops_at_prompt(self):
        flow, session, _ = self.make_flow([])
        state = {"prompt": False}
        pressed = []

        def walk(key, seconds):
            self.assertEqual(key, "w")
            pressed.append(seconds)
            state["prompt"] = len(pressed) >= 7

        flow.sample = lambda reward=False, in_run=False: (
            Scene("reward_prompt") if state["prompt"] else Scene("reward_walk")
        )
        flow._hold_key = walk
        result = flow._approach(
            Scene("reward_walk"), "reward_walk", "reward_prompt", reward=True
        )

        self.assertEqual(result.page, "reward_prompt")
        self.assertEqual(pressed, [.12, .12, .22, .22, .36, .36, .36])
        self.assertEqual(session.keys, [])
        self.assertEqual(session.clicks, [])

    def test_reward_walk_resets_to_short_probe_after_marker_is_lost(self):
        flow, session, _ = self.make_flow([])
        state = {"stage": "reward_walk", "walks": 0}
        pressed = []
        turns = []
        flow.task = SimpleNamespace(info_set=lambda title, message: None)

        def walk(key, seconds):
            self.assertEqual(key, "w")
            pressed.append(seconds)
            state["walks"] += 1
            if state["walks"] == 5:
                state["stage"] = "reward_scan"
            elif state["walks"] == 7:
                state["stage"] = "reward_prompt"

        def turn(command):
            turns.append(command)
            state["stage"] = "reward_walk"

        flow.sample = lambda reward=False, in_run=False: Scene(state["stage"])
        flow._hold_key = walk
        flow._turn = turn
        result = flow._approach(
            Scene("reward_walk"), "reward_walk", "reward_prompt", reward=True
        )

        self.assertEqual(result.page, "reward_prompt")
        self.assertEqual(pressed, [.12, .12, .22, .22, .36, .12, .12])
        self.assertEqual(turns, ["right"])
        self.assertEqual(session.keys, [])
        self.assertEqual(session.clicks, [])

    def test_gate_walk_uses_the_same_tiered_holds_and_stops_at_open_prompt(self):
        flow, session, _ = self.make_flow([])
        pressed = []

        flow.sample = lambda reward=False, in_run=False: (
            Scene("open_prompt") if len(pressed) >= 5 else Scene("gate_walk")
        )
        flow._hold_key = lambda key, seconds: pressed.append((key, seconds))
        result = flow._approach(Scene("gate_walk"), "gate_walk", "open_prompt")

        self.assertEqual(result.page, "open_prompt")
        self.assertEqual(
            pressed,
            [("w", .12), ("w", .12), ("w", .22), ("w", .22), ("w", .36)],
        )
        self.assertEqual(session.keys, [])
        self.assertEqual(session.clicks, [])

    def test_reward_turn_steps_are_doubled(self):
        self.assertEqual(_TURN_STEPS, {
            "left": -1800, "right": 1800,
            "left_small": -600, "right_small": 600,
            "left_fine": -200, "right_fine": 200,
        })

    def test_turn_anchor_fits_every_large_step_inside_the_client(self):
        for width in (1280, 1600, 1920):
            for step in _TURN_STEPS.values():
                dx = round(step * width / 1920)
                x = _turn_anchor_x(width, dx)
                self.assertGreaterEqual(x, 8)
                self.assertGreaterEqual(x + dx, 8)
                self.assertLessEqual(x, width - 1 - 8)
                self.assertLessEqual(x + dx, width - 1 - 8)
        with self.assertRaises(RuntimeError):
            _turn_anchor_x(1280, 2000)

    def test_reward_crest_without_distance_never_walks_again_and_searches(self):
        flow, session, _ = self.make_flow([])
        state = {"stage": "reward_walk", "crest": False}
        pressed = []
        turns = []
        infos = []
        flow.task = SimpleNamespace(
            info_set=lambda title, message: infos.append((title, message))
        )

        def sample(reward=False, in_run=False):
            return Scene(state["stage"], reward_crest=state["crest"])

        def walk(key, seconds):
            pressed.append((key, seconds))
            # After the step only the behind/arrow crest remains: no distance
            # readout and no interaction prompt.  Walking again hits the wall.
            state.update(stage="reward_scan", crest=True)

        def turn(command):
            turns.append(command)
            state.update(stage="reward_prompt", crest=False)

        flow.sample = sample
        flow._hold_key = walk
        flow._turn = turn
        result = flow._approach(
            Scene("reward_walk"), "reward_walk", "reward_prompt", reward=True
        )

        self.assertEqual(result.page, "reward_prompt")
        self.assertEqual(pressed, [("w", .12)])
        self.assertEqual(turns, ["right"])
        self.assertEqual(infos[0][0], "历练导航")
        self.assertIn("背向标记", infos[-1][1])
        self.assertIn(str(abs(_TURN_STEPS["right"])), infos[-1][1])
        self.assertEqual(session.keys, [])
        self.assertEqual(session.clicks, [])

    def test_reward_search_is_bounded_with_progress_logs(self):
        flow, session, _ = self.make_flow([])
        turns = []
        infos = []
        flow.task = SimpleNamespace(
            info_set=lambda title, message: infos.append((title, message))
        )
        flow.sample = lambda reward=False, in_run=False: Scene("reward_scan")
        flow._turn = turns.append
        flow._hold_key = lambda key, seconds: self.fail("must not walk without a marker")

        with self.assertRaisesRegex(RuntimeError, f"寻找 {_REWARD_SEARCH_TURNS} 步"):
            flow._approach(
                Scene("reward_scan"), "reward_walk", "reward_prompt", reward=True
            )

        self.assertEqual(turns, ["right"] * _REWARD_SEARCH_TURNS)
        self.assertEqual(len(infos), _REWARD_SEARCH_TURNS)
        self.assertIn(
            f"第 {_REWARD_SEARCH_TURNS}/{_REWARD_SEARCH_TURNS} 步", infos[-1][1]
        )
        self.assertEqual(session.keys, [])
        self.assertEqual(session.clicks, [])

    def test_reward_steering_has_a_total_turn_limit(self):
        flow, session, _ = self.make_flow([])
        turns = []
        flow.sample = lambda reward=False, in_run=False: Scene("reward_left")
        flow._turn = turns.append
        flow._hold_key = lambda key, seconds: self.fail("must not walk while steering")

        with self.assertRaisesRegex(RuntimeError, f"超过 {_REWARD_TURN_LIMIT} 步"):
            flow._approach(
                Scene("reward_left"), "reward_walk", "reward_prompt", reward=True
            )

        self.assertEqual(turns, ["left"] * _REWARD_TURN_LIMIT)
        self.assertEqual(session.keys, [])
        self.assertEqual(session.clicks, [])

    def test_turn_recenters_cursor_before_a_full_step_would_leave_the_client(self):
        flow, session, _ = self.make_flow([])
        session.foreground = lambda: True
        flow.task = SimpleNamespace(hwnd=SimpleNamespace(hwnd=123))
        cursor = {"pos": (1900, 500)}
        moved = []

        class Win32api:
            @staticmethod
            def SetCursorPos(point):
                cursor["pos"] = point

            @staticmethod
            def mouse_event(flag, dx, dy, data, extra):
                moved.append((dx, dy))
                cursor["pos"] = (cursor["pos"][0] + dx, cursor["pos"][1] + dy)

        class Win32gui:
            @staticmethod
            def GetClientRect(hwnd):
                return 0, 0, 1920, 1080

            @staticmethod
            def GetCursorPos():
                return cursor["pos"]

            @staticmethod
            def ScreenToClient(hwnd, point):
                return point[0], point[1]

            @staticmethod
            def ClientToScreen(hwnd, point):
                return point

            @staticmethod
            def WindowFromPoint(point):
                return 123 if 0 <= point[0] < 1920 and 0 <= point[1] < 1080 else 999

        with patch.dict(sys.modules, {
            "win32api": Win32api,
            "win32gui": Win32gui,
            "win32con": SimpleNamespace(MOUSEEVENTF_MOVE=1),
        }):
            flow._turn("right")

        self.assertEqual(moved, [(1800, 0)])
        # A doubled coarse step is wider than half the client.  Start at the
        # closest valid anchor to the middle that still fits the full delta.
        self.assertEqual((cursor["pos"][0] - moved[0][0], cursor["pos"][1] - moved[0][1]),
                         (111, 540))

    def test_claim_is_rechecked_and_authorised_immediately_before_click(self):
        claim = Scene("single", (1160, 760), energy=90, alternate=(1290, 590))
        flow, session, seen = self.make_flow([claim])
        authorised = []

        def arm(verified):
            self.assertEqual(verified, claim)
            self.assertEqual(session.clicks, [])
            authorised.append(verified.page)

        flow.confirm_claim(claim, on_verified=arm)
        self.assertEqual(authorised, ["single"])
        self.assertEqual(len(session.clicks), 1)
        self.assertAlmostEqual(session.clicks[0][0], 1160 * 1280 / 1920)
        self.assertAlmostEqual(session.clicks[0][1], 760 * 720 / 1080)
        self.assertEqual(seen, [(False, False)])

    def test_claim_recheck_failure_never_authorises_or_clicks_stale_point(self):
        claim = Scene("single", (1160, 760), energy=90, alternate=(1290, 590))
        changed = Scene("single", (1160, 760), energy=60, alternate=(1290, 590))
        flow, session, _ = self.make_flow([changed])
        authorised = []
        with self.assertRaises(RuntimeError):
            flow.confirm_claim(claim, on_verified=authorised.append)
        self.assertEqual(authorised, [])
        self.assertEqual(session.clicks, [])

    def test_recovered_stamina_is_accepted_through_rate_selection_and_fresh_claim_check(self):
        flow, session, _ = self.make_flow([])
        claim = Scene("single", (1160, 760), 133, alternate=(1290, 611))
        # Two stable reads are required after each UI change.  Stamina can
        # recover between them: 133 on arrival, 134 before the radio click,
        # then 135 once the double rate is selected.
        pages = [
            Scene("single", (1160, 760), 134, alternate=(1290, 611)),
            Scene("single", (1160, 760), 135, alternate=(1290, 611)),
            Scene("double", (1160, 760), 135, alternate=(1290, 477)),
            Scene("double", (1160, 760), 135, alternate=(1290, 477)),
        ]
        flow.sample = lambda reward=False, in_run=False: pages.pop(0)
        chosen = flow.choose_rate(claim, "double", baseline=132)
        self.assertEqual(chosen, Scene("double", (1160, 760), 135,
                                       alternate=(1290, 477)))
        self.assertEqual(len(session.clicks), 1)
        self.assertAlmostEqual(session.clicks[0][0], 1290 * 1280 / 1920)
        self.assertAlmostEqual(session.clicks[0][1], 611 * 720 / 1080)

        fresh = Scene("double", (1160, 760), 136, alternate=(1290, 477))
        flow.sample = lambda reward=False, in_run=False: fresh
        authorised = []
        flow.confirm_claim(chosen, on_verified=authorised.append)
        self.assertEqual(authorised, [fresh])
        self.assertEqual(len(session.clicks), 2)
        self.assertAlmostEqual(session.clicks[1][0], 1160 * 1280 / 1920)
        self.assertAlmostEqual(session.clicks[1][1], 760 * 720 / 1080)

    def test_already_selected_rate_is_payable_after_natural_recovery(self):
        flow, session, _ = self.make_flow([])
        claim = Scene("double", (1160, 760), 133, alternate=(1290, 477))
        self.assertEqual(flow.choose_rate(claim, "double", baseline=132), claim)
        self.assertEqual(session.clicks, [])

    def test_claim_verification_rejects_stamina_loss_after_recovery(self):
        flow, session, _ = self.make_flow([])
        claim = Scene("double", (1160, 760), 134, alternate=(1290, 477))
        flow.sample = lambda reward=False, in_run=False: Scene(
            "double", (1160, 760), 133, alternate=(1290, 477))
        authorised = []
        with self.assertRaisesRegex(RuntimeError, "页面、倍率或精力已变化"):
            flow.confirm_claim(claim, on_verified=authorised.append)
        self.assertEqual(authorised, [])
        self.assertEqual(session.clicks, [])

    def test_exit_does_not_swallow_stop_or_foreground_guard_errors(self):
        flow, session, _ = self.make_flow([
            Scene("result", (700, 980)), Scene("reward_prompt"),
        ])

        def denied(reward=False, in_run=False):
            if reward or in_run:
                raise AssertionError("exit must not use the in-run recognizer")
            raise RewardsError("task stopped", code="stopped")

        flow.sample = denied
        with self.assertRaises(RewardsError) as caught:
            flow.exit_result(Scene("result", (700, 980)))
        self.assertEqual(caught.exception.code, "stopped")
        self.assertEqual(session.clicks, [])

    def test_goto_list_never_presses_escape_at_a_training_entrance(self):
        flow, session, _ = self.make_flow([Scene("gate_walk")])
        with self.assertRaises(TrainingSkip):
            flow.goto_list()
        self.assertEqual(session.clicks, [])
        self.assertEqual(session.keys, [])

    def test_goto_list_opens_training_from_world_with_f2(self):
        prep = Scene("prep", (352, 424), energy=90)
        target = Scene("list", (1240, 145), energy=90)
        flow, session, _ = self.make_flow([
            Scene("world"), Scene("world"),
            prep, prep,
            prep,
            target, target,
        ])

        selected = flow.goto_list()

        self.assertEqual(selected, target)
        self.assertEqual(session.keys, ["f2"])
        self.assertEqual(len(session.clicks), 1)
        self.assertAlmostEqual(session.clicks[0][0], 352 * 1280 / 1920)
        self.assertAlmostEqual(session.clicks[0][1], 424 * 720 / 1080)

    def test_goto_list_closes_main_menu_then_uses_f2_instead_of_entry_click(self):
        menu = Scene("menu", (560, 480))
        prep = Scene("prep", (352, 424), energy=90)
        target = Scene("list", (1240, 145), energy=90)
        flow, session, _ = self.make_flow([
            menu, menu,
            Scene("world"), Scene("world"),
            prep, prep,
            prep,
            target, target,
        ])

        selected = flow.goto_list()

        self.assertEqual(selected, target)
        self.assertEqual(session.keys, ["esc", "f2"])
        self.assertEqual(len(session.clicks), 1)
        self.assertAlmostEqual(session.clicks[0][0], 352 * 1280 / 1920)
        self.assertAlmostEqual(session.clicks[0][1], 424 * 720 / 1080)

    def test_goto_list_accepts_already_open_training_page_without_input(self):
        prep = Scene("prep", (352, 424), energy=90)
        target = Scene("list", (1240, 145), energy=90)
        flow, session, _ = self.make_flow([
            prep, prep,
            prep,
            target, target,
        ])

        selected = flow.goto_list()

        self.assertEqual(selected, target)
        self.assertEqual(session.keys, [])
        self.assertEqual(len(session.clicks), 1)
        self.assertAlmostEqual(session.clicks[0][0], 352 * 1280 / 1920)
        self.assertAlmostEqual(session.clicks[0][1], 424 * 720 / 1080)

    def test_goto_list_f2_category_click_opens_cards_without_switching_tabs(self):
        prep = Scene("prep", (352, 716), energy=90)
        target = Scene("list", (1240, 145), energy=90)
        flow, session, _ = self.make_flow([
            Scene("world"), Scene("world"),
            prep, prep,
            prep,
            target, target,
        ])

        selected = flow.goto_list()

        self.assertEqual(selected, target)
        self.assertEqual(session.keys, ["f2"])
        self.assertEqual(len(session.clicks), 1)
        self.assertAlmostEqual(session.clicks[0][0], 352 * 1280 / 1920)
        self.assertAlmostEqual(session.clicks[0][1], 716 * 720 / 1080)

    def test_goto_list_f2_roam_tab_switches_to_training(self):
        roam = Scene("roam", (659, 238))
        prep = Scene("prep", (352, 424), energy=90)
        target = Scene("list", (1240, 145), energy=90)
        flow, session, _ = self.make_flow([
            Scene("world"), Scene("world"),
            roam, roam,
            prep, prep,
            prep,
            target, target,
        ])

        selected = flow.goto_list()

        self.assertEqual(selected, target)
        self.assertEqual(session.keys, ["f2"])
        self.assertEqual(len(session.clicks), 2)
        self.assertAlmostEqual(session.clicks[0][0], 659 * 1280 / 1920)
        self.assertAlmostEqual(session.clicks[0][1], 238 * 720 / 1080)
        self.assertAlmostEqual(session.clicks[1][0], 352 * 1280 / 1920)
        self.assertAlmostEqual(session.clicks[1][1], 424 * 720 / 1080)

    def test_goto_list_does_not_click_when_f2_page_is_not_recognised(self):
        flow, session, _ = self.make_flow([
            Scene("world"), Scene("world"), Scene(),
        ])

        with self.assertRaisesRegex(RuntimeError, "按 F2 后未确认历练页签"):
            flow.goto_list()

        self.assertEqual(session.keys, ["f2"])
        self.assertEqual(session.clicks, [])

    def test_background_training_click_is_refused_instead_of_sending_raw_win32_input(self):
        from ok.device.interaction_methods.post_message import PostMessageInteraction

        interaction = object.__new__(PostMessageInteraction)
        task = SimpleNamespace(
            executor=SimpleNamespace(interaction=interaction),
            exit_is_set=lambda: False,
        )
        flow, session, _ = self.make_flow([], task=task)
        flow._raw_shape = (1134, 1924)

        with self.assertRaisesRegex(ForegroundClickError, "不是默认前台键鼠"):
            flow._click((352, 716))

        self.assertEqual(session.clicks, [])


class _FakeHwndWindow:
    """Minimal ok-script HwndWindow surface used by the training click guard."""

    def __init__(self, hwnd=100, *, foreground=True, brings_to_front=True):
        self.hwnd = hwnd
        self.foreground = foreground
        self.brings_to_front = brings_to_front
        self.bring_calls = 0

    def is_foreground(self):
        return self.foreground

    def bring_to_front(self):
        self.bring_calls += 1
        if self.brings_to_front:
            self.foreground = True
        return self.brings_to_front


class _FakePynputInteraction(FrameworkPynputInteraction):
    """A real ok-script Pynput backend type whose OS input is replaced."""

    def __init__(self, capture):
        self.capture = capture
        self.events = []

    def clickable(self):
        return True

    def move(self, x, y):
        if self.clickable():
            self.events.append(("move", *self.capture.get_abs_cords(x, y)))

    def click(self, x=-1, y=-1, move_back=False, name=None, down_time=0.01,
              move=False, key="left"):
        if not self.clickable():
            return
        self.events.append(("click", *self.capture.get_abs_cords(x, y), key, down_time))


class _FakePyDirectInteraction(FrameworkPyDirectInteraction):
    """The PyDirect backend type with the same recording surface."""

    def __init__(self, capture):
        self.capture = capture
        self.events = []

    def clickable(self):
        return True

    def move(self, x, y):
        if self.clickable():
            self.events.append(("move", *self.capture.get_abs_cords(x, y)))

    def click(self, x=-1, y=-1, move_back=False, name=None, down_time=0.01,
              move=False, key="left"):
        if not self.clickable():
            return
        self.events.append(("click", *self.capture.get_abs_cords(x, y), key, down_time))


class _FakeCursorSyncInteraction(CursorSyncBackground):
    """Cursor-sync background backend type with its OS input replaced."""

    def __init__(self, capture):
        self.capture = capture
        self.events = []
        self.last_click_succeeded = None
        self.result = True

    def move(self, x, y):
        self.events.append(("move", x, y))

    def click(self, x=-1, y=-1, move_back=False, name=None, down_time=0.01,
              move=True, key="left"):
        self.events.append(("click", x, y, key, down_time))
        self.last_click_succeeded = self.result
        return self.result


class _ForegroundTrainingTask:
    """Task double exposing ok-script's public move/click surface."""

    def __init__(self, interaction, window):
        self.executor = SimpleNamespace(interaction=interaction)
        self.hwnd = window
        self.stopped = False
        self.moves = []
        self.clicks = []

    def exit_is_set(self):
        return self.stopped

    def move(self, x, y):
        self.moves.append((x, y))
        self.executor.interaction.move(x, y)

    def click(self, x, y=-1, move_back=False, name=None, interval=-1, move=True,
              down_time=0.02, after_sleep=0, key="left", hcenter=False, vcenter=False):
        self.clicks.append((x, y, down_time, after_sleep))
        self.executor.interaction.click(x, y, move_back=move_back, name=name,
                                        move=move, down_time=down_time, key=key)
        return True


class TestTrainingForegroundClick(unittest.TestCase):
    """Training clicks go through the ok-script foreground interaction."""

    def test_maps_normalised_points_back_to_capture_coordinates(self):
        self.assertEqual(normalized_to_raw_point((352, 716), (1080, 1920)), (352, 716))
        x, y = normalized_to_raw_point((352, 716), (1134, 1924))
        self.assertAlmostEqual(x, 352 * 1924 / 1920)
        self.assertEqual(y, 768)
        with self.assertRaises(ForegroundClickError):
            normalized_to_raw_point((352, 716), (1200, 1600))

    def make_click(self, *, backend="pynput", stopped=False, held=(), foreground=True,
                   brings_to_front=True):
        hwnd = 100
        window = _FakeHwndWindow(hwnd, foreground=foreground,
                                 brings_to_front=brings_to_front)
        capture = SimpleNamespace(
            get_abs_cords=Mock(side_effect=lambda x, y: (x + 1000, y + 200)))
        backend_cls = {
            "pydirect": _FakePyDirectInteraction,
            "cursor_sync": _FakeCursorSyncInteraction,
        }.get(backend, _FakePynputInteraction)
        interaction = backend_cls(capture)
        task = _ForegroundTrainingTask(interaction, window)
        task.stopped = stopped
        gui = Mock()
        gui.IsWindow.return_value = True
        gui.IsWindowVisible.return_value = True
        gui.IsIconic.return_value = False
        gui.GetAncestor.side_effect = lambda handle, flag: handle
        gui.WindowFromPoint.return_value = hwnd
        held_probe = held if isinstance(held, Mock) else Mock(return_value=tuple(held))
        return task, interaction, window, capture, gui, held_probe

    def click(self, task, gui, held, point=(352, 716), raw_shape=(1080, 1920), sleep=None):
        """Run click_training_point with the Win32 probes and sleeps replaced."""
        sleep_patch = (patch("src.foreground_click.time.sleep", side_effect=sleep)
                       if sleep is not None else patch("src.foreground_click.time.sleep"))
        with patch.dict(sys.modules, {"win32gui": gui}), \
                patch("src.foreground_click.held_user_controls", held), \
                sleep_patch as sleep_mock:
            click_training_point(task, point, raw_shape)
        return sleep_mock

    def test_pynput_click_goes_through_framework_task_click(self):
        task, interaction, window, capture, gui, held = self.make_click()
        sleep = self.click(task, gui, held)

        # Raw frame coordinates go to task.move/task.click; the interaction
        # (through capture.get_abs_cords) turns them into screen coordinates.
        self.assertEqual(task.moves, [(352, 716)])
        self.assertEqual(task.clicks, [(352, 716, 0.10, 0.35)])
        self.assertEqual(interaction.events, [
            ("move", 1352, 916), ("click", 1352, 916, "left", 0.10),
        ])
        capture.get_abs_cords.assert_called_with(352, 716)
        sleep.assert_called_once_with(0.08)
        self.assertEqual(window.bring_calls, 0)

    def test_pydirect_backend_is_supported(self):
        task, interaction, window, capture, gui, held = self.make_click(backend="pydirect")
        self.click(task, gui, held)

        self.assertEqual(task.clicks, [(352, 716, 0.10, 0.35)])
        self.assertEqual(interaction.events, [
            ("move", 1352, 916), ("click", 1352, 916, "left", 0.10),
        ])

    def test_title_bar_capture_maps_to_raw_frame_coordinates(self):
        task, interaction, window, capture, gui, held = self.make_click()
        self.click(task, gui, held, raw_shape=(1134, 1924))

        self.assertEqual(task.clicks, [(353, 768, 0.10, 0.35)])
        self.assertEqual(interaction.events[0], ("move", 1353, 968))

    def test_covered_target_is_not_clicked(self):
        task, interaction, window, capture, gui, held = self.make_click()
        gui.WindowFromPoint.return_value = 999
        with self.assertRaisesRegex(ForegroundClickError, "遮挡"):
            self.click(task, gui, held)

        self.assertEqual(interaction.events, [])
        self.assertEqual(task.clicks, [])

    def test_user_input_prevents_focus_change_and_click(self):
        task, interaction, window, capture, gui, held = self.make_click(
            foreground=False, held=("鼠标左键",))
        with self.assertRaisesRegex(ForegroundClickError, "用户正在使用输入"):
            self.click(task, gui, held)

        self.assertEqual(window.bring_calls, 0)
        self.assertEqual(interaction.events, [])
        self.assertEqual(task.clicks, [])

    def test_stopped_task_is_not_clicked(self):
        task, interaction, window, capture, gui, held = self.make_click(stopped=True)
        with self.assertRaisesRegex(ForegroundClickError, "任务已停止"):
            self.click(task, gui, held)

        self.assertEqual(window.bring_calls, 0)
        self.assertEqual(task.moves, [])
        self.assertEqual(interaction.events, [])
        self.assertEqual(task.clicks, [])

    def test_minimized_window_is_not_clicked(self):
        task, interaction, window, capture, gui, held = self.make_click()
        gui.IsIconic.return_value = True
        with self.assertRaisesRegex(ForegroundClickError, "隐藏或最小化"):
            self.click(task, gui, held)

        self.assertEqual(window.bring_calls, 0)
        self.assertEqual(interaction.events, [])

    def test_lost_focus_is_raised_through_public_bring_to_front(self):
        task, interaction, window, capture, gui, held = self.make_click(foreground=False)
        self.click(task, gui, held)

        self.assertEqual(window.bring_calls, 1)
        self.assertEqual(interaction.events, [
            ("move", 1352, 916), ("click", 1352, 916, "left", 0.10),
        ])

    def test_failed_bring_to_front_is_not_clicked(self):
        task, interaction, window, capture, gui, held = self.make_click(
            foreground=False, brings_to_front=False)
        with self.assertRaisesRegex(ForegroundClickError, "无法将游戏切到前台"):
            self.click(task, gui, held)

        self.assertEqual(window.bring_calls, 1)
        self.assertEqual(interaction.events, [])
        self.assertEqual(task.clicks, [])

    def test_focus_loss_during_hover_is_not_clicked(self):
        task, interaction, window, capture, gui, held = self.make_click()

        def lose_focus(seconds):
            window.foreground = False

        with self.assertRaisesRegex(ForegroundClickError, "失去前台焦点"):
            self.click(task, gui, held, sleep=lose_focus)

        self.assertEqual(task.moves, [(352, 716)])
        self.assertEqual([event[0] for event in interaction.events], ["move"])
        self.assertEqual(task.clicks, [])

    def test_user_input_during_hover_is_not_clicked(self):
        task, interaction, window, capture, gui, _ = self.make_click()
        held = Mock(side_effect=[(), (), ("鼠标左键",)])
        with self.assertRaisesRegex(ForegroundClickError, "用户正在使用输入"):
            self.click(task, gui, held)

        self.assertEqual([event[0] for event in interaction.events], ["move"])
        self.assertEqual(task.clicks, [])

    def test_target_covered_during_hover_is_not_clicked(self):
        task, interaction, window, capture, gui, held = self.make_click()
        gui.WindowFromPoint.side_effect = [100, 999]
        with self.assertRaisesRegex(ForegroundClickError, "遮挡"):
            self.click(task, gui, held)

        self.assertEqual([event[0] for event in interaction.events], ["move"])
        self.assertEqual(task.clicks, [])

    def test_post_message_backend_is_refused_without_any_click(self):
        from ok.device.interaction_methods.post_message import PostMessageInteraction

        interaction = object.__new__(PostMessageInteraction)
        window = _FakeHwndWindow(100)
        task = _ForegroundTrainingTask(interaction, window)
        with self.assertRaisesRegex(ForegroundClickError, "不是默认前台键鼠"):
            click_training_point(task, (352, 716), (1080, 1920))

        self.assertEqual(task.moves, [])
        self.assertEqual(task.clicks, [])
        self.assertEqual(window.bring_calls, 0)

    def test_cursor_sync_background_clicks_without_foreground_focus_or_occlusion(self):
        task, interaction, window, capture, gui, held = self.make_click(
            backend="cursor_sync", foreground=False)
        self.click(task, gui, held)

        self.assertEqual(task.moves, [(352, 716)])
        self.assertEqual(task.clicks, [(352, 716, 0.10, 0.35)])
        self.assertEqual(interaction.events, [
            ("move", 352, 716), ("click", 352, 716, "left", 0.10),
        ])
        self.assertEqual(window.bring_calls, 0)
        gui.WindowFromPoint.assert_not_called()
        capture.get_abs_cords.assert_not_called()

    def test_cursor_sync_background_click_still_checks_stop_input_and_window(self):
        task, interaction, window, capture, gui, held = self.make_click(
            backend="cursor_sync", foreground=False, held=("鼠标左键",))
        with self.assertRaisesRegex(ForegroundClickError, "用户正在使用输入"):
            self.click(task, gui, held)
        self.assertEqual(interaction.events, [])
        self.assertEqual(task.clicks, [])

        task, interaction, window, capture, gui, held = self.make_click(
            backend="cursor_sync", foreground=False, stopped=True)
        with self.assertRaisesRegex(ForegroundClickError, "任务已停止"):
            self.click(task, gui, held)
        self.assertEqual(interaction.events, [])

        task, interaction, window, capture, gui, held = self.make_click(
            backend="cursor_sync", foreground=False)
        gui.IsIconic.return_value = True
        with self.assertRaisesRegex(ForegroundClickError, "隐藏或最小化"):
            self.click(task, gui, held)
        self.assertEqual(interaction.events, [])

    def test_cursor_sync_background_reports_an_aborted_click(self):
        task, interaction, window, capture, gui, held = self.make_click(
            backend="cursor_sync", foreground=False)
        interaction.result = False
        with self.assertRaisesRegex(ForegroundClickError, "光标同步点击被放弃"):
            self.click(task, gui, held)
        self.assertEqual(interaction.events, [
            ("move", 352, 716), ("click", 352, 716, "left", 0.10),
        ])

    def test_source_has_no_raw_win32_mouse_injection(self):
        source = (Path(__file__).resolve().parents[1] / "src" / "foreground_click.py").read_text(
            encoding="utf-8")
        for forbidden in ("mouse_event", "SetCursorPos", "_activate_window", "win32api",
                          "GetCursorPos", "quick_launch"):
            self.assertNotIn(forbidden, source)
        self.assertIn("task.click(", source)
        self.assertIn("task.move(", source)


class TestAutoTrainingIntegration(unittest.TestCase):
    def make_task(self):
        task = AutoDailyTask(Mock(), None)
        task._enabled = True  # executor enables a task before run()
        task.config = dict(task.default_config)
        task.config.update({"Run Auto Training": True, "Read Only (No Claim)": False,
                            "Claim Daily Rewards": False})
        task.info_set = Mock()
        task.log_info = Mock()
        task.log_warning = Mock()
        task.sleep = Mock()
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.temp = Path(tmp.name)
        self.report_dir = self.temp / "reports" / "daily"
        task._reports_dir = lambda: self.report_dir
        return task

    @staticmethod
    def fake_estate(task):
        from src.estate import EstateRun
        run = EstateRun(0)
        run.outcome, run.home, run.confirmed, run.notes = "verified", True, True, []
        task._report(run)
        return run.succeeded

    @staticmethod
    def training_result(status="completed"):
        report = TrainingReport(outcome=("completed" if status == "completed" else "failed"),
                                returned_home=True, claim_confirmed=status == "completed",
                                mode="fixed",
                                requested_runs=3, confirmed_runs=(3 if status == "completed" else 0),
                                confirmed_points=(90 if status == "completed" else 0))
        result = ModuleResult(module="auto_training", status=status,
                              success=status == "completed", outcome=report.outcome,
                              returned_home=True, report=training_report_text(report))
        return report, result

    def saved_report(self):
        files = list(self.report_dir.glob("*.json"))
        self.assertEqual(len(files), 1)
        return json.loads(files[0].read_text(encoding="utf-8"))

    def test_training_runs_before_estate_and_success_allows_estate(self):
        task = self.make_task()
        order = []
        def training():
            order.append("training")
            return self.training_result()
        def estate():
            order.append("estate")
            return self.fake_estate(task)
        task._run_training = training
        with patch.object(AutoDailyTask.__mro__[1], "run", side_effect=estate), \
                patch("src.tasks.AutoDailyTask.record_event"), \
                patch("src.tasks.AutoDailyTask.record_diagnostic", return_value=""):
            self.assertTrue(task.run())
        self.assertEqual(order, ["training", "estate"])
        report = self.saved_report()
        self.assertEqual(report["status"], "completed")
        self.assertEqual([m["module"] for m in report["modules"]],
                         ["auto_training", "city_estate"])

    def test_failed_training_does_not_skip_estate_and_rewards(self):
        task = self.make_task()
        task.config["Claim Daily Rewards"] = True
        order = []
        def training():
            order.append("training")
            return self.training_result("failed")
        def estate():
            order.append("estate")
            return self.fake_estate(task)
        def rewards(sections=None):
            order.append(("rewards", list(sections)))
            return ModuleResult(
                module="daily_rewards", status="completed", success=True,
                outcome="; ".join(f"{name}=claimed" for name in sections),
                returned_home=True, claim_confirmed=True,
                steps={name: "completed" for name in sections},
            )
        task._run_training = training
        task._run_rewards = rewards
        with patch.object(AutoDailyTask.__mro__[1], "run", side_effect=estate) as estate_mock, \
                patch("src.tasks.AutoDailyTask.record_event"), \
                patch("src.tasks.AutoDailyTask.record_diagnostic", return_value=""):
            self.assertFalse(task.run())
        self.assertEqual(order, ["training", "estate",
                                 ("rewards", ["roam", "pass", "plan"])])
        estate_mock.assert_called_once()
        report = self.saved_report()
        self.assertEqual(report["status"], "failed")
        self.assertEqual([m["module"] for m in report["modules"]],
                         ["auto_training", "city_estate", "daily_rewards"])
        self.assertEqual([m["status"] for m in report["modules"]],
                         ["failed", "completed", "completed"])
        self.assertIn(
            "Step results: Auto Training=failed; City Estate income=completed; "
            "Roam rewards=completed; Detective Pass rewards=completed; "
            "Stage Plan rewards=completed.",
            report["message"],
        )
        self.assertNotIn("Skipped remaining daily steps", report["message"])

    def test_wrong_start_page_is_explained_and_normal_daily_still_runs(self):
        task = self.make_task()
        report = TrainingReport(outcome="not_applicable", mode="until_empty",
                                reason="Open a training dungeon detail page or its earned claim screen first.")
        task._run_training = Mock(return_value=(report, None))
        with patch.object(AutoDailyTask.__mro__[1], "run",
                          side_effect=lambda: self.fake_estate(task)), \
                patch("src.tasks.AutoDailyTask.record_event"), \
                patch("src.tasks.AutoDailyTask.record_diagnostic"):
            self.assertTrue(task.run())
        saved = self.saved_report()
        self.assertEqual([m["module"] for m in saved["modules"]], ["city_estate"])
        self.assertIn("Open a training dungeon detail page", saved["message"])

    def test_read_only_does_not_call_training_and_explains_skip(self):
        task = self.make_task()
        task.config["Read Only (No Claim)"] = True
        task._run_training = Mock()
        with patch.object(AutoDailyTask.__mro__[1], "run",
                          side_effect=lambda: self.fake_estate(task)), \
                patch("src.tasks.AutoDailyTask.record_event"), \
                patch("src.tasks.AutoDailyTask.record_diagnostic"):
            self.assertTrue(task.run())
        task._run_training.assert_not_called()
        self.assertIn("Read Only (No Claim) is on", self.saved_report()["message"])

    def test_training_configuration_is_validated(self):
        task = self.make_task()
        queue_item = {
            "category": SUPPORTED_CATEGORIES[0],
            "dungeon": dungeons_in(SUPPORTED_CATEGORIES[0])[0],
            "rounds": 1,
        }
        for key, good, bad in (
            ("Run Auto Training", True, "yes"),
            ("Training Mode", "Fixed Number of Runs", "one"),
            ("Training Claim Multiplier", "2x", "3x"),
            (TRAINING_DUNGEON_CATEGORY, SUPPORTED_CATEGORIES[0], "不存在的分类"),
            (SUPPORTED_CATEGORIES[0], dungeons_in(SUPPORTED_CATEGORIES[0])[0], "告别与焚毁"),
            ("Training Runs", 3, 0),
            ("Training Reserved Stamina", 30, 241),
            ("Training Combat Timeout (s)", 300.0, 29),
            (training_queue.TRAINING_QUEUE_ENABLED, True, "yes"),
            (training_queue.TRAINING_QUEUE, [queue_item],
             ["not an available entry"]),
        ):
            self.assertIsNone(task.validate_config(key, good))
            self.assertIsNotNone(task.validate_config(key, bad))
        self.assertIsNone(task.validate_config(training_queue.TRAINING_QUEUE, []))
        self.assertIsNotNone(task.validate_config(
            training_queue.TRAINING_QUEUE,
            [queue_item] * (training_queue.QUEUE_MAX_ITEMS + 1)))
        self.assertEqual(task.validate_config("Training Mode", "Fixed Number of Runs"), None)
        self.assertEqual(task.validate_config(TRAINING_DUNGEON_CATEGORY, NOT_SELECTED), None)
        self.assertEqual(task.config_type[TRAINING_DUNGEON_CATEGORY]["options"],
                         [NOT_SELECTED, *PICKER_CATEGORIES, FOLLOW_GOAL])
        self.assertEqual(task.config_type[TRAINING_DUNGEON_CATEGORY]["sub_configs"],
                         {FOLLOW_GOAL: [FOLLOW_GOAL],
                          **{group: [group] for group in PICKER_CATEGORIES}})
        self.assertEqual(task.config_type[FOLLOW_GOAL]["options"],
                         [GOAL_CHOOSE, *GOAL_MATERIALS])
        self.assertEqual(task.default_config[FOLLOW_GOAL], GOAL_CHOOSE)
        self.assertIsNone(task.validate_config(FOLLOW_GOAL, GOAL_MATERIALS[0]))
        self.assertIsNotNone(task.validate_config(FOLLOW_GOAL, "不存在的材料"))
        self.assertIn("重案回顾", task.config_type[TRAINING_DUNGEON_CATEGORY]["options"])
        self.assertEqual(task.config_type["重案回顾"]["options"],
                         [CHOOSE, "永恒与瞬息", "告别与焚毁"])
        self.assertNotIn("Training Dungeon", task.default_config)
        for group in PICKER_CATEGORIES:
            self.assertEqual(task.config_type[group]["options"], [CHOOSE, *dungeons_in(group)])
            self.assertEqual(task.default_config[group], CHOOSE)
            self.assertEqual(task.validate_config(group, CHOOSE), None)
        self.assertEqual(task.default_config[TRAINING_DUNGEON_CATEGORY], NOT_SELECTED)
        self.assertEqual(
            {name for group in SUPPORTED_CATEGORIES for name in dungeons_in(group)},
            set(TRAINING_DUNGEON_OPTIONS))
        self.assertNotIn("Current Game Selection", TRAINING_DUNGEON_OPTIONS)
        self.assertNotIn("Current Game Selection",
                         task.config_type[TRAINING_DUNGEON_CATEGORY]["options"])
        weekly_item = {"category": "重案回顾", "dungeon": "永恒与瞬息", "rounds": 1}
        self.assertIsNone(task.validate_config(training_queue.TRAINING_QUEUE, [weekly_item]))

    def test_configured_training_dungeon_is_passed_to_the_runner(self):
        task = self.make_task()
        category = SUPPORTED_CATEGORIES[1]
        dungeon = dungeons_in(category)[0]
        task.config[TRAINING_DUNGEON_CATEGORY] = category
        task.config[category] = dungeon
        training = Mock()
        training.run.return_value = TrainingReport(outcome="failed", mode="until_empty",
                                                   dungeon=dungeon)
        with patch("src.tasks.AutoDailyTask.TrainingRunner", return_value=training) as factory, \
                patch("src.tasks.AutoDailyTask.TaskRewardsSession"):
            task._run_training()
        self.assertEqual(factory.call_args.kwargs["dungeon"], dungeon)

    def test_not_selected_refuses_without_constructing_a_runner(self):
        task = self.make_task()
        self.assertEqual(task.config[TRAINING_DUNGEON_CATEGORY], NOT_SELECTED)
        with patch("src.tasks.AutoDailyTask.TrainingRunner") as factory, \
                patch("src.tasks.AutoDailyTask.TaskRewardsSession"):
            report, result = task._run_training()
        factory.assert_not_called()
        self.assertIsNone(result)
        self.assertEqual(report.outcome, "not_applicable")
        self.assertEqual(report.dungeon, "")
        self.assertIn("Choose a training dungeon category", report.reason)
        self.assertNotIn("Dungeon:", training_report_text(report))

    def test_incomplete_or_mismatched_selection_refuses_without_constructing_a_runner(self):
        category = SUPPORTED_CATEGORIES[0]
        other_category = SUPPORTED_CATEGORIES[1]
        for overrides in (
            {TRAINING_DUNGEON_CATEGORY: NOT_SELECTED},
            {TRAINING_DUNGEON_CATEGORY: category},
            {TRAINING_DUNGEON_CATEGORY: category,
             category: dungeons_in(other_category)[0]},
            {TRAINING_DUNGEON_CATEGORY: "不存在的分类"},
        ):
            task = self.make_task()
            task.config.update(overrides)
            with patch("src.tasks.AutoDailyTask.TrainingRunner") as factory, \
                    patch("src.tasks.AutoDailyTask.TaskRewardsSession"):
                report, result = task._run_training()
            factory.assert_not_called()
            self.assertIsNone(result)
            self.assertEqual(report.outcome, "not_applicable")
            self.assertIn("Choose a training dungeon category", report.reason)
            self.assertNotIn("Dungeon:", training_report_text(report))


class TestAutoTrainingTask(unittest.TestCase):
    def test_standalone_is_visible_in_manual_task_list(self):
        from types import SimpleNamespace
        from ok.ui.qt.tasks.tasks_page import visible_tasks

        training = AutoTrainingTask(Mock(), None)
        daily = AutoDailyTask(Mock(), None)
        daily._enabled = True  # executor enables a task before run()
        other = SimpleNamespace(visible=True)
        executor = SimpleNamespace(onetime_tasks=[daily, training, other], trigger_tasks=[])

        self.assertTrue(training.visible)
        self.assertFalse(daily.visible)
        self.assertEqual(visible_tasks(executor), ([training, other], []))

    def test_standalone_exposes_only_training_configuration_and_no_estate(self):
        task = AutoTrainingTask(Mock(), None)
        self.assertEqual(task.name, "Auto Training")
        self.assertEqual(set(task.default_config), {
            TRAINING_DUNGEON_CATEGORY, FOLLOW_GOAL, *PICKER_CATEGORIES,
            "Training Mode", "Training Runs",
            "Training Claim Multiplier", "Training Reserved Stamina",
            "Training Combat Timeout (s)", training_queue.TRAINING_QUEUE_ENABLED,
            training_queue.TRAINING_QUEUE,
        })
        self.assertFalse(task.default_config[training_queue.TRAINING_QUEUE_ENABLED])
        self.assertEqual(task.default_config[training_queue.TRAINING_QUEUE], [])
        self.assertEqual(task.config_type[training_queue.TRAINING_QUEUE], {})
        self.assertIn("Fixed Number of Runs", task.config_type["Training Mode"]["options"])
        self.assertIn("Auto", task.config_type["Training Claim Multiplier"]["options"])
        self.assertEqual(task.config_type[TRAINING_DUNGEON_CATEGORY]["sub_configs"],
                         {FOLLOW_GOAL: [FOLLOW_GOAL],
                          **{group: [group] for group in PICKER_CATEGORIES}})
        first_category = SUPPORTED_CATEGORIES[0]
        other_category = SUPPORTED_CATEGORIES[1]
        self.assertEqual(task.config_type[first_category]["options"],
                         [CHOOSE, *dungeons_in(first_category)])
        self.assertIn(dungeons_in(first_category)[0],
                      task.config_type[first_category]["options"])
        self.assertNotIn(dungeons_in(other_category)[0],
                         task.config_type[first_category]["options"])
        every_option = [option
                        for info in task.config_type.values()
                        for option in info.get("options", ())]
        self.assertIn("告别与焚毁", every_option)
        self.assertIn("永恒与瞬息", every_option)
        self.assertNotIn("Current Game Selection", every_option)
        self.assertIn(NOT_SELECTED, task.config_type[TRAINING_DUNGEON_CATEGORY]["options"])
        self.assertEqual(task.default_config[TRAINING_DUNGEON_CATEGORY], NOT_SELECTED)
        self.assertIn("重案回顾", task.config_type[TRAINING_DUNGEON_CATEGORY]["options"])
        self.assertTrue(task._reports_dir().as_posix().endswith("reports/training"))
        self.assertNotIn("Run Auto Training", task.default_config)
        daily = AutoDailyTask(Mock(), None)
        daily._enabled = True  # executor enables a task before run()
        for key in (TRAINING_DUNGEON_CATEGORY, *PICKER_CATEGORIES):
            self.assertTrue(daily.config_type[key]["hidden"])
            standalone_schema = {
                field: value for field, value in task.config_type[key].items()
                if field != "hidden"
            }
            daily_schema = {
                field: value for field, value in daily.config_type[key].items()
                if field != "hidden"
            }
            self.assertEqual(standalone_schema, daily_schema)

    def test_standalone_success_has_its_own_report_and_never_calls_estate(self):
        task = AutoTrainingTask(Mock(), None)
        task._enabled = True  # executor enables a task before run()
        task.config = dict(task.default_config)
        task.info_set = Mock()
        task.log_info = Mock()
        task.log_warning = Mock()
        task.capture_failure = Mock(return_value=None)
        task.sleep = Mock()
        with TemporaryDirectory() as tmp:
            task._reports_dir = lambda: Path(tmp)
            task._runtime_guard_check = Mock()
            report = TrainingReport(outcome="completed", returned_home=True,
                                    claim_confirmed=True, mode="until_empty",
                                    confirmed_runs=3, confirmed_points=90)
            task._run_training = Mock(return_value=(
                report, ModuleResult(module="auto_training", status="completed", success=True,
                                     outcome="completed", returned_home=True, report="ok"),
            ))
            with patch.object(AutoDailyTask.__mro__[1], "run") as estate, \
                    patch("src.tasks.AutoDailyTask.record_event"), \
                    patch("src.tasks.AutoDailyTask.record_diagnostic"):
                self.assertTrue(task.run())
            estate.assert_not_called()
            files = list(Path(tmp).glob("*.json"))
            self.assertEqual(len(files), 1)
            saved = json.loads(files[0].read_text(encoding="utf-8"))
            self.assertEqual(saved["task"], "AutoTrainingTask")
            self.assertEqual(saved["modules"][0]["module"], "auto_training")

    def test_standalone_wrong_page_is_not_success_and_has_clear_report(self):
        task = AutoTrainingTask(Mock(), None)
        task._enabled = True  # executor enables a task before run()
        task.config = dict(task.default_config)
        task.info_set = Mock()
        task.log_info = Mock()
        task.log_warning = Mock()
        task.capture_failure = Mock(return_value=None)
        task.sleep = Mock()
        with TemporaryDirectory() as tmp:
            task._reports_dir = lambda: Path(tmp)
            task._runtime_guard_check = Mock()
            report = TrainingReport(outcome="not_applicable", reason="Open a training detail page first.")
            task._run_training = Mock(return_value=(report, None))
            with patch("src.tasks.AutoDailyTask.record_event"), \
                    patch("src.tasks.AutoDailyTask.record_diagnostic"):
                self.assertFalse(task.run())
            saved = json.loads(next(Path(tmp).glob("*.json")).read_text(encoding="utf-8"))
            self.assertEqual(saved["status"], "failed")
            self.assertEqual(saved["modules"][0]["outcome"], "not_applicable")
            self.assertEqual(saved["task"], "AutoTrainingTask")
            self.assertIn("Open a training detail page first", saved["message"])
        task.capture_failure.assert_called_once()
        _args, kwargs = task.capture_failure.call_args
        self.assertEqual(kwargs["code"], "training_not_applicable")
        self.assertEqual(kwargs["details"]["status"], "failed")
        self.assertEqual(kwargs["details"]["outcome"], "not_applicable")


class TestTrainingGoalFollow(unittest.TestCase):
    """跟随培养目标刷取：按培养目标页的材料分类只刷消耗体力的任务。"""

    @staticmethod
    def _w(text, x, y):
        return _GoalWord(text, x, y)

    def _words38(self):
        # Real 1920x1080 template 38: 通用材料→资金筹集 30, 阅历材料→实战锻炼 30.
        return [
            self._w("培养还需获取资源", 651, 317),
            self._w("通用材料", 600, 353),
            self._w("资金筹集", 656, 448), self._w("30", 1373, 448),
            self._w("前往", 1523, 447),
            self._w("阅历材料", 600, 549),
            self._w("实战锻炼", 656, 646), self._w("30", 1373, 646),
            self._w("前往", 1523, 646),
            self._w("更换培养目标", 1473, 832),
        ]

    def _words39(self):
        # Real 1920x1080 template 39 after scrolling: two free tasks (no cost
        # digits), then 手法钻研材料→英雄的道路 30.
        return [
            self._w("于采集区获取", 684, 434), self._w("前往", 1523, 435),
            self._w("大世界击败", 650, 578), self._w("【狼人】类敌人后获取", 760, 578),
            self._w("前往", 1523, 579),
            self._w("手法钻研材料", 620, 679),
            self._w("英雄的道路", 669, 772), self._w("30", 1373, 772),
            self._w("前往", 1523, 772),
            self._w("更换培养目标", 1473, 832),
        ]

    def test_picker_offers_follow_goal_and_every_game_category(self):
        task = AutoTrainingTask(Mock(), None)
        info = task.config_type[TRAINING_DUNGEON_CATEGORY]
        self.assertEqual(info["options"], [NOT_SELECTED, *PICKER_CATEGORIES, FOLLOW_GOAL])
        self.assertIn("重案回顾", info["options"])
        self.assertEqual(info["sub_configs"][FOLLOW_GOAL], [FOLLOW_GOAL])
        self.assertEqual(task.config_type[FOLLOW_GOAL],
                         {"type": "drop_down", "options": [GOAL_CHOOSE, *GOAL_MATERIALS]})
        self.assertEqual(GOAL_MATERIALS, ("通用材料", "阅历材料", "手法钻研材料"))
        self.assertEqual(task.default_config[FOLLOW_GOAL], GOAL_CHOOSE)
        self.assertEqual(task.default_config[TRAINING_DUNGEON_CATEGORY], NOT_SELECTED)
        self.assertIsNone(task.validate_config(TRAINING_DUNGEON_CATEGORY, FOLLOW_GOAL))
        self.assertIsNotNone(task.validate_config(TRAINING_DUNGEON_CATEGORY, GOAL_MATERIALS[0]))
        for material in GOAL_MATERIALS:
            self.assertIsNone(task.validate_config(FOLLOW_GOAL, material))
        self.assertIsNotNone(task.validate_config(FOLLOW_GOAL, "不存在的材料"))
        self.assertIsNotNone(task.validate_config(FOLLOW_GOAL, CHOOSE))
        # The category tabs' own dungeon lists stay untouched.
        for group in PICKER_CATEGORIES:
            self.assertEqual(task.config_type[group]["options"], [CHOOSE, *dungeons_in(group)])

    def test_selection_follows_the_goal_with_or_without_a_material(self):
        from src.training_options import goal_material, selected, selection

        task = AutoTrainingTask(Mock(), None)
        task.config = dict(task.default_config)
        task.config[TRAINING_DUNGEON_CATEGORY] = FOLLOW_GOAL
        # Follow-goal chosen but no material yet: scan the whole page and run
        # every stamina-consuming task found there.
        self.assertEqual(selection(task.config), ("goal", None))
        self.assertIsNone(selected(task.config))
        self.assertIsNone(goal_material(task.config))
        training = Mock()
        training.run.return_value = TrainingReport(
            outcome="completed", mode="until_empty", dungeon="资金筹集、实战锻炼")
        with patch("src.tasks.AutoDailyTask.TrainingRunner") as factory, \
                patch("src.tasks.AutoDailyTask.TaskRewardsSession"):
            factory.return_value = training
            report, result = task._run_training()
        self.assertIsNone(factory.call_args.kwargs["dungeon"])
        self.assertIsNone(factory.call_args.kwargs["goal_material"])
        self.assertEqual(report.outcome, "completed")
        self.assertIsNotNone(result)

        task.config[FOLLOW_GOAL] = "阅历材料"
        self.assertEqual(selection(task.config), ("goal", "阅历材料"))
        self.assertEqual(goal_material(task.config), "阅历材料")
        # A follow-goal selection never masquerades as a fixed dungeon.
        self.assertIsNone(selected(task.config))
        training.run.return_value = TrainingReport(
            outcome="completed", mode="until_empty", dungeon="实战锻炼")
        with patch("src.tasks.AutoDailyTask.TrainingRunner") as factory, \
                patch("src.tasks.AutoDailyTask.TaskRewardsSession"):
            factory.return_value = training
            report, result = task._run_training()
        self.assertIsNone(factory.call_args.kwargs["dungeon"])
        self.assertEqual(factory.call_args.kwargs["goal_material"], "阅历材料")
        self.assertEqual(report.outcome, "completed")
        self.assertIsNotNone(result)

    def test_runner_accepts_follow_goal_with_or_without_a_supported_material(self):
        session = FakeSession(world(), task=FakeOcrTask([]))
        # No material specified: explicit None or the picker's default value
        # both mean "scan the whole goal page".
        for value in (None, GOAL_CHOOSE):
            runner = TrainingRunner(session, goal_material=value, stability_timeout=.03,
                                    poll=.001, journal=PendingChargeLedger())
            self.assertTrue(runner.follow_goal)
            self.assertIsNone(runner.selected_dungeon)
            self.assertIsNone(runner.goal_material)
            self.assertIsNone(runner.flow.target)
            self.assertIsNone(runner.flow.goal_material)
        with self.assertRaises(ValueError):
            TrainingRunner(session, goal_material="不存在的材料", stability_timeout=.03,
                           poll=.001, journal=PendingChargeLedger())
        runner = TrainingRunner(session, goal_material="手法钻研材料", stability_timeout=.03,
                                poll=.001, journal=PendingChargeLedger())
        self.assertIsNone(runner.selected_dungeon)
        self.assertEqual(runner.goal_material, "手法钻研材料")
        self.assertIsNone(runner.flow.target)
        self.assertEqual(runner.flow.goal_material, "手法钻研材料")

    def test_runner_reports_the_dungeon_resolved_from_the_training_goal(self):
        session = FakeSession(world(), task=FakeOcrTask([]))
        runner = TrainingRunner(session, goal_material="通用材料", stability_timeout=.03,
                                poll=.001, combat_timeout=12, journal=PendingChargeLedger())
        flow = _FakeTrainingFlow([90])
        original = flow.goto_list

        def goto_list():
            flow.target = "资金筹集"
            return original()

        flow.goto_list = goto_list
        runner.flow = flow
        report = runner.run()
        self.assertEqual(report.dungeon, "资金筹集")
        self.assertEqual(report.outcome, "completed")
        self.assertTrue(any("跟随培养目标「通用材料」" in note for note in report.notes))
        self.assertTrue(any("资金筹集" in note for note in report.notes))

    def test_runner_reports_every_paid_task_when_no_material_is_specified(self):
        session = FakeSession(world(), task=FakeOcrTask([]))
        runner = TrainingRunner(session, goal_material=None, stability_timeout=.03,
                                poll=.001, combat_timeout=12, journal=PendingChargeLedger())
        flow = _FakeTrainingFlow([90])
        original = flow.goto_list

        def goto_list():
            flow.target = "资金筹集"
            return original()

        flow.goto_list = goto_list
        runner.flow = flow
        report = runner.run()
        self.assertEqual(report.dungeon, "资金筹集")
        self.assertEqual(report.outcome, "completed")
        self.assertTrue(any("跟随培养目标（未指定材料分类）" in note for note in report.notes))

    def _goal_runner(self, flow, *, material="阅历材料", mode="fixed", limit_runs=3,
                     multiplier="1x", reserve=0, dungeons=("实战锻炼", "重力实验")):
        session = FakeSession(world(), task=FakeOcrTask([]))
        runner = TrainingRunner(
            session, goal_material=material, mode=mode, limit_runs=limit_runs,
            multiplier=multiplier, reserve=reserve, stability_timeout=.03, poll=.001,
            combat_timeout=12, journal=PendingChargeLedger())
        flow.target = None
        flow.goal_dungeons = []
        original = flow.goto_list
        visited = []

        def goto_list():
            if flow.target is None:
                flow.goal_dungeons = list(dungeons)
                flow.target = flow.goal_dungeons[0]
            visited.append(flow.target)
            return original()

        flow.goto_list = goto_list
        runner.flow = flow
        return runner, flow, visited

    def test_runner_rotates_through_every_stamina_dungeon_under_the_goal_material(self):
        flow = _FakeTrainingFlow([150])
        runner, flow, visited = self._goal_runner(flow, mode="fixed", limit_runs=3,
                                                  multiplier="1x")
        report = runner.run()
        self.assertEqual(report.outcome, "completed")
        self.assertTrue(report.returned_home)
        self.assertEqual(report.confirmed_runs, 3)
        self.assertEqual(report.confirmed_points, 90)
        self.assertEqual(report.dungeon, "实战锻炼、重力实验")
        self.assertEqual(visited, ["实战锻炼", "重力实验", "实战锻炼"])
        names = [call[0] for call in flow.calls]
        self.assertEqual(names.count("enter"), 3)
        self.assertEqual(names.count("retry"), 0)
        self.assertEqual(names.count("exit_result"), 3)
        self.assertTrue(any("轮换到消耗体力的任务「重力实验」" in note for note in report.notes))
        self.assertTrue(any("轮换到消耗体力的任务「实战锻炼」" in note for note in report.notes))

    def test_runner_rotates_until_stamina_cannot_pay_the_next_stamina_task(self):
        flow = _FakeTrainingFlow([90, 60, 30])
        runner, flow, visited = self._goal_runner(flow, mode="until_empty",
                                                  multiplier="1x")
        report = runner.run()
        self.assertEqual(report.outcome, "completed")
        self.assertTrue(report.returned_home)
        self.assertEqual(report.confirmed_runs, 3)
        self.assertEqual(report.confirmed_points, 90)
        self.assertEqual(report.dungeon, "实战锻炼、重力实验")
        self.assertEqual(visited, ["实战锻炼", "重力实验", "实战锻炼"])
        names = [call[0] for call in flow.calls]
        self.assertEqual(names.count("enter"), 3)
        self.assertEqual(names.count("retry"), 0)
        self.assertEqual(names.count("exit_result"), 3)

    def test_runner_keeps_retrying_the_only_stamina_dungeon_under_the_material(self):
        flow = _FakeTrainingFlow([150])
        runner, flow, visited = self._goal_runner(flow, mode="fixed", limit_runs=3,
                                                  multiplier="1x", dungeons=("英雄的道路",))
        report = runner.run()
        self.assertEqual(report.outcome, "completed")
        self.assertEqual(report.confirmed_runs, 3)
        self.assertEqual(report.dungeon, "英雄的道路")
        self.assertEqual(visited, ["英雄的道路"])
        names = [call[0] for call in flow.calls]
        self.assertEqual(names.count("enter"), 1)
        self.assertEqual(names.count("retry"), 2)
        self.assertEqual(names.count("exit_result"), 1)
        self.assertFalse(any("轮换到消耗体力的任务" in note for note in report.notes))

    def test_runner_rotates_all_stamina_dungeons_when_no_material_is_specified(self):
        flow = _FakeTrainingFlow([150])
        runner, flow, visited = self._goal_runner(
            flow, material=None, mode="fixed", limit_runs=2, multiplier="1x",
            dungeons=("资金筹集", "实战锻炼"))
        report = runner.run()
        self.assertEqual(report.outcome, "completed")
        self.assertEqual(report.confirmed_runs, 2)
        self.assertEqual(report.dungeon, "资金筹集、实战锻炼")
        self.assertEqual(visited, ["资金筹集", "实战锻炼"])
        self.assertTrue(any("跟随培养目标（未指定材料分类）" in note for note in report.notes))

    def test_stamina_cost_structure_on_real_templates_38_and_39(self):
        cases = (
            ("38", {448: True, 646: True}),
            ("39", {435: False, 579: False, 773: True}),
        )
        root = Path(__file__).resolve().parents[1]
        for name, rows in cases:
            frame = cv2.imread(str(root / "ok_templates" / f"{name}.png"), cv2.IMREAD_COLOR)
            if frame is None:
                self.skipTest(f"local ok_templates/{name}.png fixture is unavailable")
            self.assertIsNotNone(frame)
            self.assertEqual(frame.shape[:2], (1080, 1920))
            for y, expected in rows.items():
                with self.subTest(template=name, y=y):
                    self.assertIs(_stamina_cost(frame, y), expected)
            # 1280x720 is the minimum supported 16:9 resolution; frames are
            # normalised to the 1920x1080 reference before the structure check.
            small = cv2.resize(frame, (1280, 720), interpolation=cv2.INTER_AREA)
            normalized = normalize_frame(small)
            self.assertEqual(normalized.shape[:2], (1080, 1920))
            for y, expected in rows.items():
                with self.subTest(template=name, y=y, scale="1280x720"):
                    self.assertIs(_stamina_cost(normalized, y), expected)
        self.assertIs(_stamina_cost(np.zeros((1080, 1920, 3), np.uint8), 448), False)

    def test_goal_scene_recognises_overview_and_unselected_tab(self):
        frame = np.zeros((1080, 1920, 3), np.uint8)
        points = {
            "training_heading": (664, 239),
            "training_catalog_active": (270, 314),
            "training_target": (656, 317),
        }

        def hit(name, *args, **kwargs):
            return points.get(name)

        with patch("src.training_flow._balance", return_value=240):
            self.assertEqual(goal_scene(frame, object(), hit), Scene("goal", (349, 326), 240))
            del points["training_target"]
            with patch("src.training_flow._read",
                       return_value=[_Word("培养还需获取资源", .34, .29)]):
                self.assertEqual(goal_scene(frame, object(), hit), Scene("goal", (349, 326), 240))
            with patch("src.training_flow._read", return_value=[]):
                self.assertEqual(goal_scene(frame, object(), hit).page, "goal_tab")
            points["training_catalog_active"] = (270, 520)
            self.assertEqual(goal_scene(frame, object(), hit).page, "goal_tab")
            del points["training_heading"]
            self.assertEqual(goal_scene(frame, object(), hit).page, "unknown")

    def test_goal_words_maps_ocr_boxes_back_to_1920x1080_panel_coordinates(self):
        boxes = [
            SimpleNamespace(name=" 手法 钻研材料 ", x=100, y=330, width=140, height=28),
            SimpleNamespace(name="", x=0, y=0, width=10, height=10),
        ]
        task = FakeOcrTask(boxes)
        frame = np.zeros((1080, 1920, 3), np.uint8)
        words = _goal_words(task, frame)
        self.assertEqual(len(words), 1)
        self.assertEqual(words[0].text, "手法钻研材料")
        self.assertAlmostEqual(words[0].x, 520 + 100 + 70)
        self.assertAlmostEqual(words[0].y, 334 + 330 + 14)
        self.assertEqual(task.calls[0][0], (538, 1120, 3))
        self.assertEqual(task.calls[0][1], .80)

    def test_goal_layout_groups_titles_with_buttons_and_material_headers(self):
        headers, cards = _goal_layout(self._words38())
        self.assertEqual(headers, [("通用材料", 353), ("阅历材料", 549)])
        self.assertEqual([(owner, title, point) for owner, title, point, _y in cards], [
            ("通用材料", "资金筹集", (1523, 447)),
            ("阅历材料", "实战锻炼", (1523, 646)),
        ])
        headers, cards = _goal_layout(self._words39())
        self.assertEqual(headers, [("手法钻研材料", 679)])
        self.assertEqual([(owner, title, point) for owner, title, point, _y in cards], [
            (None, "于采集区获取", (1523, 435)),
            (None, "大世界击败【狼人】类敌人后获取", (1523, 579)),
            ("手法钻研材料", "英雄的道路", (1523, 772)),
        ])
        # A row clipped at the panel edge is skipped until a later scroll.
        clipped = _goal_layout([self._w("通用材料", 600, 353),
                                self._w("资金筹集", 656, 858), self._w("前往", 1523, 858)])
        self.assertEqual(clipped[1], [])

    def test_goal_layout_ignores_counter_noise_outside_the_title_column(self):
        # Real failing run (2026-12-24 00:25): on the 手法钻研材料 overview OCR
        # read the supported dungeon 凶手的执意 plus a stray letter from the
        # numbers showing through the translucent panel, right of the title.
        # The polluted title then failed the supported-dungeon check.
        words = [
            self._w("手法钻研材料", 622, 352),
            self._w("凶手的执意", 668, 448),
            self._w("30", 1386, 448),
            self._w("a", 1190, 472),
            self._w("8", 1284, 472),
            self._w("前往", 1524, 448),
            self._w("更换培养目标", 1472, 832),
        ]
        headers, cards = _goal_layout(words)
        self.assertEqual(headers, [("手法钻研材料", 352)])
        self.assertEqual([(owner, title, point) for owner, title, point, _y in cards], [
            ("手法钻研材料", "凶手的执意", (1524, 448)),
        ])
        # Template 38 shows 1798450 / 409 through the panel in the same band;
        # neither may leak into the titles even if OCR returns them as words.
        polluted = self._words38() + [self._w("1798450", 1262, 472),
                                      self._w("409", 1276, 669)]
        cards = _goal_layout(polluted)[1]
        self.assertEqual([title for _owner, title, _point, _y in cards],
                         ["资金筹集", "实战锻炼"])
        # A stray Latin letter merged into the title box itself is trimmed too.
        merged = [self._w("手法钻研材料", 622, 352),
                  self._w("凶手的执意a", 668, 448),
                  self._w("30", 1386, 448), self._w("前往", 1524, 448)]
        self.assertEqual(_goal_layout(merged)[1][0][1], "凶手的执意")
        self.assertEqual(_goal_choice("手法钻研材料", [("凶手的执意", True)]),
                         (["凶手的执意"], ""))

    def test_goal_choice_collects_every_supported_stamina_consuming_task(self):
        self.assertEqual(_goal_choice("阅历材料", [("实战锻炼", True)]), (["实战锻炼"], ""))
        # Several paid tasks under one material are all farmed, in page order.
        self.assertEqual(
            _goal_choice("阅历材料", [("实战锻炼", True), ("重力实验", True)]),
            (["实战锻炼", "重力实验"], ""))
        # Free tasks are excluded even when they sit under the same material.
        self.assertEqual(
            _goal_choice("通用材料", [("资金筹集", True), ("于采集区获取", False),
                                      ("大世界击败【狼人】类敌人后获取", False)]),
            (["资金筹集"], ""))
        self.assertEqual(
            _goal_choice("阅历材料", [("于采集区获取", False), ("实战锻炼", True),
                                      ("大世界击败【狼人】类敌人后获取", False),
                                      ("重力实验", True)]),
            (["实战锻炼", "重力实验"], ""))
        # Repeated sightings from overlapping scroll steps are de-duplicated.
        self.assertEqual(
            _goal_choice("阅历材料", [("实战锻炼", True), ("重力实验", True),
                                      ("实战锻炼", True)]),
            (["实战锻炼", "重力实验"], ""))
        dungeon, reason = _goal_choice("通用材料", [("于采集区获取", False)])
        self.assertIsNone(dungeon)
        self.assertIn("只有不消耗体力的任务", reason)
        self.assertIn("已自动排除", reason)
        dungeon, reason = _goal_choice("通用材料", [("资金筹集", True), ("不存在的任务", True)])
        self.assertIsNone(dungeon)
        self.assertIn("不在自动历练支持的副本中", reason)
        self.assertIn("不存在的任务", reason)
        dungeon, reason = _goal_choice("通用材料", [("不存在的任务", True)])
        self.assertIsNone(dungeon)
        self.assertIn("不在自动历练支持的副本中", reason)
        dungeon, reason = _goal_choice("通用材料", [])
        self.assertIsNone(dungeon)
        self.assertIn("没有可刷取的副本", reason)

    def test_goal_choice_without_a_material_uses_every_paid_task_on_the_page(self):
        # No material specified: everything paid across every material
        # category, kept in page order, with free tasks still excluded.
        self.assertEqual(
            _goal_choice(None, [("于采集区获取", False), ("资金筹集", True),
                                ("实战锻炼", True), ("大世界击败【狼人】类敌人后获取", False),
                                ("重力实验", True), ("英雄的道路", True)]),
            (["资金筹集", "实战锻炼", "重力实验", "英雄的道路"], ""))
        # Repeated sightings from overlapping scroll steps are de-duplicated.
        self.assertEqual(
            _goal_choice(None, [("资金筹集", True), ("实战锻炼", True),
                                ("资金筹集", True)]),
            (["资金筹集", "实战锻炼"], ""))
        dungeon, reason = _goal_choice(None, [("于采集区获取", False)])
        self.assertIsNone(dungeon)
        self.assertIn("只有不消耗体力的任务", reason)
        self.assertIn("已自动排除", reason)
        dungeon, reason = _goal_choice(None, [("不存在的任务", True)])
        self.assertIsNone(dungeon)
        self.assertIn("不在自动历练支持的副本中", reason)
        dungeon, reason = _goal_choice(None, [])
        self.assertIsNone(dungeon)
        self.assertIn("没有可刷取的副本", reason)
        # Fallback wording names the missing chosen material.
        dungeon, reason = _goal_choice(None, [], missing="通用材料")
        self.assertIsNone(dungeon)
        self.assertIn("未找到「通用材料」分类", reason)
        self.assertIn("其他分类下", reason)

    def _goal_flow(self, material):
        session = _FlowSession()
        flow = TrainingFlow(SimpleNamespace(), session, None, lambda: None,
                            sleep=lambda seconds: None, goal_material=material)
        return flow, session

    def test_resolve_goal_scans_from_top_and_picks_stamina_task_under_material(self):
        frames38, frames39 = object(), object()
        words = [self._words38(), self._words39()]
        stamina = {447: True, 646: True, 435: False, 579: False, 772: True}

        # 阅历材料: 实战锻炼 is on template 38; the free tasks below it (39) are
        # collected as non-stamina and excluded, so 实战锻炼 still wins.
        flow, session = self._goal_flow("阅历材料")
        flow._capture = Mock(side_effect=[frames38, frames39])
        with patch("src.training_flow._goal_words", side_effect=words), \
                patch("src.training_flow._stamina_cost",
                      side_effect=lambda frame, y: stamina[y]):
            self.assertEqual(flow._resolve_goal(), ["实战锻炼"])
        self.assertEqual(session.clicks, [])
        self.assertEqual(session.scrolls, [(620.0, 400.0, 12), (620.0, 400.0, -1)])

        # 手法钻研材料: header is below the fold on 38; read on 39 and stop
        # once the same page repeats.
        flow, session = self._goal_flow("手法钻研材料")
        flow._capture = Mock(side_effect=[frames38, frames39, frames39, frames39])
        with patch("src.training_flow._goal_words",
                   side_effect=[self._words38(), self._words39(),
                                self._words39(), self._words39()]), \
                patch("src.training_flow._stamina_cost",
                      side_effect=lambda frame, y: stamina[y]):
            self.assertEqual(flow._resolve_goal(), ["英雄的道路"])
        self.assertEqual(session.clicks, [])
        self.assertEqual(session.scrolls[0], (620.0, 400.0, 12))
        self.assertTrue(all(count == -1 for _x, _y, count in session.scrolls[1:]))

    def test_goal_shift_measures_how_far_common_cards_moved_up(self):
        before = [(None, "资金筹集", (1523, 447), 447),
                  (None, "实战锻炼", (1523, 646), 646)]
        after = [(None, "资金筹集", (1523, 407), 407),
                 (None, "实战锻炼", (1523, 606), 606)]
        self.assertEqual(_goal_shift(before, after), 40)
        self.assertIsNone(_goal_shift(
            before, [(None, "于采集区获取", (1523, 500), 500)]))

    def test_goal_scroll_step_scrolls_several_notches_from_the_measured_shift(self):
        # One notch moved 40 px: scroll 7 notches (~280 px) per OCR round.
        self.assertEqual(_goal_scroll_step(40, 1), 7)
        self.assertEqual(_goal_scroll_step(280, 7), 7)
        # One notch moved 150 px: two notches stay under the 300 px cap.
        self.assertEqual(_goal_scroll_step(150, 1), 2)
        self.assertEqual(_goal_scroll_step(300, 2), 2)
        # A large per-notch movement, or no measurement, never speeds up blindly.
        self.assertEqual(_goal_scroll_step(200, 1), 1)
        self.assertEqual(_goal_scroll_step(None, 3), 3)
        self.assertEqual(_goal_scroll_step(0, 3), 3)
        # Very small notches are capped at 8 notches per round.
        self.assertEqual(_goal_scroll_step(10, 1), 8)

    def test_resolve_goal_scrolls_several_notches_per_ocr_round_after_measuring(self):
        entries = [
            ("通用材料", 600, 353), ("资金筹集", 656, 448), ("30", 1350, 448),
            ("前往", 1523, 447),
            ("阅历材料", 600, 549), ("实战锻炼", 656, 646), ("30", 1350, 646),
            ("前往", 1523, 646),
            ("于采集区获取", 684, 787), ("前往", 1523, 787),
            ("大世界击败【狼人】类敌人后获取", 700, 931), ("前往", 1523, 931),
            ("手法钻研材料", 600, 1032), ("英雄的道路", 656, 1125), ("30", 1350, 1125),
            ("前往", 1523, 1125),
        ]

        def page(shift):
            return [self._w(text, x, y - shift) for text, x, y in entries
                    if 334 <= y - shift <= 872]

        stamina_bases = (447, 646, 1125)
        flow, session = self._goal_flow("阅历材料")
        # Each wheel notch moves the list 40 px.  The first scroll stays at one
        # notch; after measuring that 40 px shift the next scroll uses 7 notches.
        flow._capture = Mock(side_effect=[0, 40, 320])
        with patch("src.training_flow._goal_words",
                   side_effect=lambda task, frame: page(frame)), \
                patch("src.training_flow._stamina_cost",
                      side_effect=lambda frame, y: any(
                          abs(y - (base - frame)) <= 2 for base in stamina_bases)):
            self.assertEqual(flow._resolve_goal(), ["实战锻炼"])
        self.assertEqual(session.clicks, [])
        self.assertEqual(session.scrolls, [(620.0, 400.0, 12),
                                           (620.0, 400.0, -1),
                                           (620.0, 400.0, -7)])

    def test_resolve_goal_returns_all_stamina_dungeons_under_material(self):
        # The live goal page lists two paid tasks under 阅历材料: 实战锻炼 and
        # 重力实验, with free tasks around them.  Both paid tasks are returned
        # in page order and the free ones are still excluded.
        page = [
            self._w("通用材料", 600, 353), self._w("资金筹集", 656, 448),
            self._w("30", 1350, 448), self._w("前往", 1523, 447),
            self._w("于采集区获取", 684, 434), self._w("前往", 1523, 435),
            self._w("阅历材料", 600, 549), self._w("实战锻炼", 656, 646),
            self._w("30", 1350, 646), self._w("前往", 1523, 646),
            self._w("大世界击败【狼人】类敌人后获取", 700, 579), self._w("前往", 1523, 579),
            self._w("重力实验", 656, 772), self._w("30", 1350, 772),
            self._w("前往", 1523, 772),
        ]
        stamina = {447: True, 435: False, 579: False, 646: True, 772: True}
        flow, session = self._goal_flow("阅历材料")
        flow._capture = Mock(return_value=object())
        with patch("src.training_flow._goal_words", return_value=page), \
                patch("src.training_flow._stamina_cost",
                      side_effect=lambda frame, y: stamina[y]):
            self.assertEqual(flow._resolve_goal(), ["实战锻炼", "重力实验"])
        self.assertEqual(session.clicks, [])
        self.assertEqual(session.keys, [])
        self.assertIsNone(flow.target)

    def test_resolve_goal_stops_before_any_click_when_only_free_tasks_exist(self):
        frame = object()
        free_only = [self._w("通用材料", 600, 353),
                     self._w("于采集区获取", 684, 434), self._w("前往", 1523, 435)]
        flow, session = self._goal_flow("通用材料")
        flow._capture = Mock(return_value=frame)
        with patch("src.training_flow._goal_words", return_value=free_only), \
                patch("src.training_flow._stamina_cost", return_value=False):
            with self.assertRaises(TrainingSkip) as caught:
                flow._resolve_goal()
        self.assertIn("只有不消耗体力的任务", str(caught.exception))
        self.assertIsNone(flow.target)
        self.assertEqual(session.clicks, [])
        self.assertEqual(session.keys, [])
        self.assertEqual(session.scrolls[0], (620.0, 400.0, 12))

    def test_resolve_goal_rejects_missing_material_without_scrolling(self):
        flow, session = self._goal_flow("通用材料")
        flow._capture = Mock(return_value=object())
        with patch("src.training_flow._goal_words", return_value=self._words39()), \
                patch("src.training_flow._stamina_cost", return_value=False):
            with self.assertRaises(TrainingSkip) as caught:
                flow._resolve_goal()
        self.assertIn("未找到「通用材料」分类", str(caught.exception))
        self.assertIn("其他分类下", str(caught.exception))
        self.assertEqual(session.clicks, [])
        self.assertTrue(all(count == -1 for _x, _y, count in session.scrolls[1:]))

    def test_resolve_goal_falls_back_to_other_categories_when_chosen_material_is_missing(self):
        # 通用材料 is not on the page (only template 39's content is): the
        # recognized 手法钻研材料 paid task 英雄的道路 is used instead, while
        # its two free tasks are still excluded.
        flow, session = self._goal_flow("通用材料")
        flow.task.info_set = Mock()
        flow._capture = Mock(return_value=object())
        stamina = {435: False, 579: False, 772: True}
        with patch("src.training_flow._goal_words", return_value=self._words39()), \
                patch("src.training_flow._stamina_cost",
                      side_effect=lambda frame, y: stamina[y]):
            self.assertEqual(flow._resolve_goal(), ["英雄的道路"])
        self.assertTrue(flow.goal_material_missing)
        self.assertIsNone(flow.target)
        self.assertEqual(session.clicks, [])
        self.assertEqual(session.keys, [])
        notes = [call.args[1] for call in flow.task.info_set.call_args_list]
        self.assertTrue(any("未识别到「通用材料」分类，改用其他分类" in text for text in notes))
        self.assertTrue(any("英雄的道路" in text for text in notes))

    def test_resolve_goal_fallback_stops_when_other_categories_only_have_free_tasks(self):
        page = [self._w("阅历材料", 600, 549),
                self._w("于采集区获取", 684, 434), self._w("前往", 1523, 435),
                self._w("大世界击败【狼人】类敌人后获取", 700, 579),
                self._w("前往", 1523, 579)]
        flow, session = self._goal_flow("通用材料")
        flow._capture = Mock(return_value=object())
        with patch("src.training_flow._goal_words", return_value=page), \
                patch("src.training_flow._stamina_cost", return_value=False):
            with self.assertRaises(TrainingSkip) as caught:
                flow._resolve_goal()
        self.assertIn("其他分类下", str(caught.exception))
        self.assertIn("只有不消耗体力的任务", str(caught.exception))
        self.assertEqual(session.clicks, [])
        self.assertEqual(session.keys, [])

    def test_resolve_goal_without_a_material_farms_every_paid_task_from_the_top(self):
        frames38, frames39 = object(), object()
        stamina = {447: True, 646: True, 435: False, 579: False, 772: True}
        flow, session = self._goal_flow(None)
        flow._capture = Mock(side_effect=[frames38, frames39, frames39, frames39])
        with patch("src.training_flow._goal_words",
                   side_effect=[self._words38(), self._words39(),
                                self._words39(), self._words39()]), \
                patch("src.training_flow._stamina_cost",
                      side_effect=lambda frame, y: stamina[y]):
            self.assertEqual(flow._resolve_goal(), ["资金筹集", "实战锻炼", "英雄的道路"])
        self.assertFalse(flow.goal_material_missing)
        self.assertIsNone(flow.target)
        self.assertEqual(session.clicks, [])
        self.assertEqual(session.keys, [])
        self.assertEqual(session.scrolls[0], (620.0, 400.0, 12))
        self.assertTrue(all(count == -1 for _x, _y, count in session.scrolls[1:]))

    def test_resolve_goal_without_a_material_stops_when_only_free_tasks_exist(self):
        page = [self._w("于采集区获取", 684, 434), self._w("前往", 1523, 435),
                self._w("大世界击败【狼人】类敌人后获取", 700, 579),
                self._w("前往", 1523, 579)]
        flow, session = self._goal_flow(None)
        flow._capture = Mock(return_value=object())
        with patch("src.training_flow._goal_words", return_value=page), \
                patch("src.training_flow._stamina_cost", return_value=False):
            with self.assertRaises(TrainingSkip) as caught:
                flow._resolve_goal()
        self.assertIn("只有不消耗体力的任务", str(caught.exception))
        self.assertEqual(session.clicks, [])
        self.assertEqual(session.keys, [])

    def test_goto_list_follow_goal_reads_overview_then_opens_the_resolved_category(self):
        clock = _FakeClock()
        session = _FlowSession()
        flow = TrainingFlow(SimpleNamespace(), session, None, lambda: None,
                            clock=clock, sleep=clock.sleep, goal_material="手法钻研材料")
        pages = [
            Scene("goal", (349, 326), energy=90), Scene("goal", (349, 326), energy=90),
            Scene("prep", (352, 716), energy=90), Scene("prep", (352, 716), energy=90),
            Scene("prep", (352, 716), energy=90),
            Scene("list", (1240, 145), energy=90), Scene("list", (1240, 145), energy=90),
        ]
        flow.sample = lambda reward=False, in_run=False: pages.pop(0)
        flow._resolve_goal = Mock(return_value=["英雄的道路"])
        selected_view = flow.goto_list()
        self.assertEqual(selected_view, Scene("list", (1240, 145), energy=90))
        self.assertEqual(flow.target, "英雄的道路")
        self.assertEqual(flow.goal_dungeons, ["英雄的道路"])
        self.assertEqual(len(session.clicks), 1)
        self.assertAlmostEqual(session.clicks[0][0], 352 * 1280 / 1920)
        self.assertAlmostEqual(session.clicks[0][1], 716 * 720 / 1080)

    def test_goto_list_follow_goal_clicks_unselected_tab_to_reach_overview(self):
        clock = _FakeClock()
        session = _FlowSession()
        flow = TrainingFlow(SimpleNamespace(), session, None, lambda: None,
                            clock=clock, sleep=clock.sleep, goal_material="通用材料")
        pages = [
            Scene("goal_tab", (349, 326), energy=90), Scene("goal_tab", (349, 326), energy=90),
            Scene("goal", (349, 326), energy=90), Scene("goal", (349, 326), energy=90),
            Scene("list", (1524, 646), energy=90), Scene("list", (1524, 646), energy=90),
        ]
        flow.sample = lambda reward=False, in_run=False: pages.pop(0)
        flow._resolve_goal = Mock(return_value=["实战锻炼"])
        selected_view = flow.goto_list()
        self.assertEqual(selected_view, Scene("list", (1524, 646), energy=90))
        self.assertEqual(flow.target, "实战锻炼")
        self.assertEqual(flow.goal_dungeons, ["实战锻炼"])
        self.assertEqual(len(session.clicks), 1)
        self.assertAlmostEqual(session.clicks[0][0], 349 * 1280 / 1920)
        self.assertAlmostEqual(session.clicks[0][1], 326 * 720 / 1080)


class _FakeWeeklyFlow:
    """Weekly boss flow surface: no retry button, one x1 claim at 60 stamina."""

    weekly = True

    def __init__(self, energy=240, *, exhausted=False):
        self.energy = energy
        self.exhausted = exhausted
        self.calls = []
        self.last_frame = None
        self.last_view = None
        self.observed_pages = []
        self.released = False

    def diagnostic_context(self):
        return {"last_page": "", "last_energy": self.energy,
                "last_double_badge": False, "observed_pages": []}

    def goto_list(self):
        self.calls.append(("goto_list", self.energy))
        return Scene("list", (671, 838), energy=self.energy)

    def enter_and_reach_claim(self, list_view, *, limit, baseline, combat_timeout):
        self.calls.append(("enter", limit, baseline, combat_timeout))
        if self.exhausted:
            raise TrainingExhausted("重案回顾本周可收取奖励次数已用尽，未进入")
        return Scene("weekly_single", (1131, 762), energy=self.energy), baseline

    def choose_rate(self, claim_view, desired, *, baseline):
        self.calls.append(("choose_rate", claim_view.page, desired, baseline))
        if claim_view.page != desired:
            raise AssertionError("weekly fake only returns the already-selected x60 rate")
        return claim_view

    def confirm_claim(self, claim_view, *, on_verified=None):
        self.calls.append(("confirm", claim_view.page))
        if on_verified is not None:
            on_verified(claim_view)
        self.energy -= 60

    def wait(self, accepted, timeout=10, *, reason="", reward=False, expected=None):
        self.calls.append(("wait", tuple(sorted(accepted)), reward, expected))
        return Scene("result", (959, 989))

    def exit_result(self, result):
        self.calls.append(("exit_result", result.page))
        return Scene("world")

    def leave_panel_to_world(self):
        self.calls.append(("leave_panel_to_world",))
        return Scene("world")

    def dismiss_indirect_to_world(self):
        self.calls.append(("dismiss_indirect",))
        return Scene("world")

    def _mouse_up(self):
        self.released = True


class TestWeeklyTraining(unittest.TestCase):
    def make_runner(self, flow, *, mode="until_empty", limit_runs=3, multiplier="auto"):
        session = FakeSession(world(), task=FakeOcrTask([]))
        runner = TrainingRunner(
            session, dungeon="永恒与瞬息", mode=mode, limit_runs=limit_runs,
            multiplier=multiplier, stability_timeout=.03, poll=.001,
            combat_timeout=12, journal=PendingChargeLedger())
        runner.flow = flow
        return runner

    def test_weekly_runner_uses_single_60_stamina_battles_and_reopens_the_list(self):
        flow = _FakeWeeklyFlow(240)
        runner = self.make_runner(flow, multiplier="auto")
        report = runner.run()
        self.assertEqual(report.outcome, "completed")
        self.assertTrue(report.returned_home)
        self.assertEqual((report.confirmed_runs, report.confirmed_points), (4, 240))
        self.assertEqual(report.started_battles, 4)
        self.assertEqual([call for call in flow.calls if call[0] == "enter"],
                         [("enter", 60, 240, 12), ("enter", 60, 180, 12),
                          ("enter", 60, 120, 12), ("enter", 60, 60, 12)])
        rates = [call for call in flow.calls if call[0] == "choose_rate"]
        self.assertEqual([call[2] for call in rates], ["weekly_single"] * 4)
        self.assertEqual([call[1] for call in rates], ["weekly_single"] * 4)
        self.assertNotIn("retry", [call[0] for call in flow.calls])
        self.assertEqual(sum(call[0] == "goto_list" for call in flow.calls), 4)
        self.assertEqual(sum(call[0] == "exit_result" for call in flow.calls), 4)
        waits = [call for call in flow.calls if call[0] == "wait"]
        self.assertTrue(all(call[3] is None for call in waits))

    def test_weekly_exhausted_attempts_stop_cleanly_without_claiming(self):
        flow = _FakeWeeklyFlow(240, exhausted=True)
        runner = self.make_runner(flow)
        report = runner.run()
        self.assertEqual(report.outcome, "skipped")
        self.assertTrue(report.returned_home)
        self.assertEqual(report.confirmed_runs, 0)
        self.assertEqual(report.started_battles, 0)
        self.assertEqual(flow.calls, [("goto_list", 240), ("enter", 60, 240, 12),
                                      ("leave_panel_to_world",)])
        self.assertIn("本周可收取奖励次数已用尽", report.reason)


class TestWeeklyTrainingRecognition(unittest.TestCase):
    @staticmethod
    def _word(text, x, y):
        return _Word(text, x / 1920, y / 1080)

    @staticmethod
    def _frame(fill=0):
        return np.full((1080, 1920, 3), fill, np.uint8)

    def test_weekly_attempts_reads_the_remaining_count_and_rejects_unknown_layouts(self):
        for text, expected in (("本周可收取奖励次数:2/3", 2), ("本周可收取奖励次数:0/3", 0),
                               ("本周可收取奖励次数3/3", 3)):
            with self.subTest(text=text), patch("src.training_flow._read",
                                                return_value=[self._word(text, 149, 119)]):
                self.assertEqual(_weekly_attempts(object(), self._frame()), expected)
        for text in ("本周可收取奖励次数:2/2", "本周可收取奖励次数:4/3", "剩余两次"):
            with self.subTest(text=text), patch("src.training_flow._read",
                                                return_value=[self._word(text, 149, 119)]):
                self.assertIsNone(_weekly_attempts(object(), self._frame()))

    def test_weekly_tab_selects_the_weekly_category_and_returns_the_matching_visit_button(self):
        frame = self._frame()
        active = {"y": 762}

        def hit(name, *args, **kwargs):
            if name == "training_heading":
                return (664, 239)
            if name == "training_catalog_active":
                return (270, active["y"])
            return None

        def fake_read(task, frame, region):
            if region == (285, 735, 470, 845):
                return [self._word("重案回顾", 350, 775)]
            if region == (500, 290, 1100, 360):
                return [self._word("永恒与瞬息", 613, 322), self._word("告别与焚毁", 898, 322)]
            if region == (560, 800, 1080, 880):
                return [self._word("前往", 671, 837), self._word("前往", 953, 837)]
            return []

        with patch("src.training_flow._read", side_effect=fake_read):
            self.assertEqual(_weekly_list_target(frame, object(), hit, "永恒与瞬息"),
                             ("list", (671, 837)))
            self.assertEqual(_weekly_list_target(frame, object(), hit, "告别与焚毁"),
                             ("list", (953, 837)))
        active["y"] = 314
        with patch("src.training_flow._read", side_effect=fake_read):
            self.assertEqual(_weekly_list_target(frame, object(), hit, "永恒与瞬息"),
                             ("prep", (350, 775)))

        # 真实失败帧：面板停在「培养目标」页时，未选中的「重案回顾」页签在 y≈812
        # （选中后才升到 y≈775）。旧读数窗口止于 812 把它整行切掉，面板永远判 unknown。
        def unselected_read(task, frame, region):
            if region == (285, 735, 470, 845):
                return [self._word("重案回顾", 351, 812)]
            return []

        active["y"] = 313
        with patch("src.training_flow._read", side_effect=unselected_read):
            self.assertEqual(_weekly_list_target(frame, object(), hit, "永恒与瞬息"),
                             ("prep", (351, 812)))
        self.assertIsNone(_weekly_list_target(
            frame, object(), lambda *args, **kwargs: None, "永恒与瞬息"))

    def test_weekly_party_page_needs_both_the_partner_header_and_start_battle(self):
        def fake_read(task, frame, region):
            if region == (70, 30, 210, 100):
                return [self._word("搭档", 130, 65)]
            if region == (1600, 950, 1820, 1030):
                return [self._word("开始战斗", 1715, 988)]
            return []

        with patch("src.training_flow._read", side_effect=fake_read):
            self.assertEqual(_weekly_party(object(), self._frame()), (1715, 988))

        def short_read(task, frame, region):
            if region == (70, 30, 210, 100):
                return [self._word("搭档", 130, 65)]
            if region == (1600, 950, 1820, 1030):
                return [self._word("开战斗", 1714, 989)]
            return []

        with patch("src.training_flow._read", side_effect=short_read):
            self.assertEqual(_weekly_party(object(), self._frame()), (1714, 989))

        with patch("src.training_flow._read", return_value=[]):
            self.assertIsNone(_weekly_party(object(), self._frame()))

    def test_weekly_result_uses_the_confirm_button_and_never_exposes_a_retry_button(self):
        frame = self._frame()
        seen = []

        def hit(name, *args, **kwargs):
            seen.append(name)
            return (960, 240) if name in ("training_done", "training_got") else None

        with patch("src.training_flow._weekly_confirm", return_value=(959, 989)) as confirm, \
                patch("src.training_flow._read", return_value=[]):
            view = recognize(frame, object(), hit, target="永恒与瞬息")
        self.assertEqual(view, Scene("result", (959, 989)))
        self.assertIsNone(view.retry)
        self.assertNotIn("training_exit", seen)
        confirm.assert_called_once()

    def test_weekly_payout_recognizes_only_the_x60_dialog_with_the_selected_radio(self):
        frame = self._frame(fill=220)
        hits = {"training_payout": (544, 291), "training_confirm": (1132, 762),
                "training_confirm_text": (770, 373), "training_x1": (805, 478),
                "training_selected": (1314, 476)}

        def hit(name, *args, **kwargs):
            return hits.get(name)

        def fake_read(task, frame, region):
            if region == (761, 451, 941, 508):
                return [self._word("x60获取奖励", 851, 479)]
            return []

        with patch("src.training_flow._read", side_effect=fake_read), \
                patch("src.training_flow._balance", return_value=240):
            view = recognize(frame, object(), hit, target="永恒与瞬息")
        self.assertEqual(view, Scene("weekly_single", (1132, 762), 240))

        # A stray x2 template or a second reward line must never be clicked as x60.
        with patch("src.training_flow._read", side_effect=fake_read), \
                patch("src.training_flow._balance", return_value=240):
            doubled = recognize(frame, object(),
                                lambda name, *args, **kwargs: hits.get(name) or
                                ((670, 600) if name == "training_x2" else None),
                                target="永恒与瞬息")
        self.assertEqual(doubled.page, "unknown")

    def test_weekly_party_page_is_recognized_only_outside_a_prompt(self):
        frame = self._frame()
        with patch("src.training_flow._weekly_party", return_value=(1715, 988)), \
                patch("src.training_flow._read", return_value=[]):
            view = recognize(frame, object(), lambda *args, **kwargs: None,
                             target="永恒与瞬息")
        self.assertEqual(view, Scene("party", (1715, 988)))
        with patch("src.training_flow._weekly_party", return_value=(1715, 988)):
            plain = recognize(frame, object(), lambda *args, **kwargs: None,
                              target="实战锻炼")
        self.assertNotEqual(plain.page, "party")

    def test_weekly_difficulty_uses_the_31px_offset_and_the_weekly_attempt_counter(self):
        frame = self._frame()

        def fake_read(task, frame, region):
            if region == (97, 37, 292, 98):
                return [self._word("永恒与瞬息", 170, 66)]
            if region == (1432, 88, 1720, 157):
                return [self._word("永恒与瞬息·二阶", 1552, 122)]
            return []

        hit = lambda *args, **kwargs: None
        with patch("src.training_flow._read_levels", return_value=(2, 2)) as levels, \
                patch("src.training_flow._read", side_effect=fake_read), \
                patch("src.training_flow._weekly_balance", return_value=240), \
                patch("src.training_flow._weekly_attempts", return_value=2):
            view = _difficulty(frame, object(), hit, "永恒与瞬息", (1675, 987))
        self.assertEqual(view, Scene("enter", (1675, 987), 240, 2, attempts=2))
        levels.assert_called_once_with(frame, hit, offset=31)

        def selected_first(task, frame, region):
            if region == (1432, 88, 1720, 157):
                return [self._word("永恒与瞬息·一阶", 1552, 122)]
            return fake_read(task, frame, region)

        with patch("src.training_flow._read_levels", return_value=(1, 2)), \
                patch("src.training_flow._read", side_effect=selected_first), \
                patch("src.training_flow._weekly_balance", return_value=240), \
                patch("src.training_flow._weekly_attempts", return_value=2):
            upgrade = _difficulty(frame, object(), hit, "永恒与瞬息", (1675, 987))
        self.assertEqual(upgrade, Scene("difficulty", (210, 257), 240, 2, attempts=2))

        with patch("src.training_flow._read_levels", return_value=(2, 2)), \
                patch("src.training_flow._read", side_effect=fake_read), \
                patch("src.training_flow._weekly_balance", return_value=240), \
                patch("src.training_flow._weekly_attempts", return_value=None):
            missing = _difficulty(frame, object(), hit, "永恒与瞬息", (1675, 987))
        self.assertEqual(missing.page, "unknown")

    def test_weekly_enter_stops_before_clicking_when_attempts_are_missing_or_exhausted(self):
        flow = TrainingFlow(object(), FakeSession(world()), "永恒与瞬息", lambda: None)
        list_view = Scene("list", (671, 838), energy=240)
        for attempts, expected in ((0, TrainingExhausted), (None, TrainingSkip)):
            enter = Scene("enter", (1675, 987), energy=240, level=2, attempts=attempts)
            with self.subTest(attempts=attempts), patch.object(flow, "send") as send, \
                    patch.object(flow, "wait", return_value=enter):
                with self.assertRaises(expected) as caught:
                    flow.enter_and_reach_claim(list_view, limit=60, baseline=240)
                self.assertIs(type(caught.exception), expected)
                send.assert_called_once_with(list_view)

    def test_weekly_enter_clicks_the_party_start_button_before_waiting_for_battle(self):
        flow = TrainingFlow(object(), FakeSession(world()), "永恒与瞬息", lambda: None)
        list_view = Scene("list", (671, 838), energy=240)
        enter = Scene("enter", (1675, 987), energy=240, level=2, attempts=2)
        party = Scene("party", (1715, 988))
        flow._fight = Mock(return_value=Scene("weekly_single", (1131, 762), energy=240))
        with patch.object(flow, "send") as send, \
                patch.object(flow, "wait", side_effect=[enter, party, Scene("battle")]) as wait:
            claim, baseline = flow.enter_and_reach_claim(list_view, limit=60, baseline=240)
        self.assertEqual(claim.page, "weekly_single")
        self.assertEqual(baseline, 240)
        self.assertEqual([call.args[0] for call in send.call_args_list],
                         [list_view, enter, party])
        self.assertEqual([call.args[0] for call in wait.call_args_list],
                         [{"travel", "open_prompt", "difficulty", "enter"},
                          {"party"}, {"battle"}])


class _ResumeWeeklyFlow(_FakeWeeklyFlow):
    """Weekly flow that starts on the post-battle 历练完成 screen with a claim pending."""

    def __init__(self, energy=240, claim=None):
        super().__init__(energy)
        self.pending = claim
        self.resume_calls = 0

    def resume_claim(self):
        self.resume_calls += 1
        claim, self.pending = self.pending, None
        return claim


class TestTrainingFinishedReward(unittest.TestCase):
    """战斗结束后的「历练完成」画面：原地等领奖点，不重开、不重打。"""

    @staticmethod
    def _finished():
        return _Word("历练完成", 119 / 1920, 269 / 1080)

    def _flow(self):
        clock = _FakeClock()
        session = _FlowSession()
        flow = TrainingFlow(SimpleNamespace(), session, "永恒与瞬息", lambda: None,
                            clock=clock, sleep=clock.sleep)
        return flow, session, clock

    def test_completion_screen_uses_only_the_top_left_ocr_word(self):
        frame = np.zeros((1080, 1920, 3), np.uint8)
        with patch("src.training_flow._read", return_value=[self._finished()]) as read:
            self.assertTrue(_battle_finished(object(), frame))
        self.assertEqual(read.call_args.args[1:], (frame, (30, 235, 300, 320)))
        with patch("src.training_flow._read", return_value=[]):
            self.assertFalse(_battle_finished(object(), frame))
        with patch("src.training_flow._read") as read:
            self.assertFalse(_battle_finished(object(), np.zeros((720, 1280, 3), np.uint8)))
        read.assert_not_called()

    def test_completion_screen_is_routed_only_while_running(self):
        frame = np.zeros((1080, 1920, 3), np.uint8)
        no_hit = lambda *args, **kwargs: None
        with patch("src.training_flow._read", return_value=[self._finished()]), \
                patch("src.training_flow._weekly_reward_point", return_value=None), \
                patch("src.training_flow._reward_marker", return_value=Scene()):
            self.assertEqual(recognize(frame, object(), no_hit, in_run=True,
                                       target="永恒与瞬息").page, "battle_done")
            self.assertEqual(recognize(frame, object(), no_hit,
                                       target="永恒与瞬息").page, "unknown")
            # 普通实战锻炼不启用周本的战后画面分支，行为保持不变。
            self.assertEqual(recognize(frame, object(), no_hit, in_run=True).page, "unknown")

    def test_completion_screen_steers_toward_the_weekly_reward_glow(self):
        frame = np.zeros((1080, 1920, 3), np.uint8)
        no_hit = lambda *args, **kwargs: None
        cases = [
            ((1100, 500), Scene("reward_right_small", reward_dx=140)),
            ((850, 500), Scene("reward_left_small", reward_dx=-110)),
            ((300, 500), Scene("reward_left", reward_dx=-660)),
            ((1300, 500), Scene("reward_right", reward_dx=340)),
            ((1000, 500), Scene("reward_walk", reward_dx=40)),
        ]
        for point, expected in cases:
            with self.subTest(point=point), \
                    patch("src.training_flow._read", return_value=[self._finished()]), \
                    patch("src.training_flow._weekly_reward_point", return_value=point):
                view = recognize(frame, object(), no_hit, in_run=True, target="永恒与瞬息")
            self.assertEqual(view, expected)

    def test_weekly_reward_glow_template_is_found_through_the_real_asset(self):
        from src.training_flow import _weekly_reward_point
        template = load_templates()["training_weekly_point"]
        height, width = template.shape[:2]
        rng = np.random.default_rng(57)
        # A deterministic textured backdrop so the normalised correlation is
        # defined; the pasted glow patch is the only thing that matches.
        backdrop = rng.integers(0, 200, size=(1080, 1920, 3), dtype=np.uint8)
        for scale in (.5, .85, 1.0):
            with self.subTest(scale=scale):
                glow = cv2.resize(template, (round(width * scale), round(height * scale)),
                                  interpolation=cv2.INTER_AREA)
                h, w = glow.shape[:2]
                frame = backdrop.copy()
                frame[450:450 + h, 800:800 + w] = glow
                point = _weekly_reward_point(frame)
                self.assertIsNotNone(point)
                self.assertLessEqual(abs(point[0] - (800 + w // 2)), 2)
                self.assertLessEqual(abs(point[1] - (450 + h // 2)), 2)
        self.assertIsNone(_weekly_reward_point(backdrop))

    def test_finished_screen_walks_to_the_glow_then_presses_interact(self):
        flow, session, clock = self._flow()
        views = [Scene("reward_walk", reward_dx=10), Scene("reward_prompt"),
                 Scene("weekly_single", (1131, 762), 240),
                 Scene("weekly_single", (1131, 762), 240)]
        flow.sample = lambda reward=False, in_run=False: views.pop(0)
        approach = Mock(return_value=Scene("reward_prompt"))
        flow._approach = approach
        claim = flow._find_finished_reward_point()
        self.assertEqual(claim, Scene("weekly_single", (1131, 762), 240))
        self.assertEqual(approach.call_args.args,
                         (Scene("reward_walk", reward_dx=10), "reward_walk", "reward_prompt"))
        self.assertEqual(approach.call_args.kwargs, {"reward": True})
        self.assertEqual(session.keys, [keybindings.key_for("interact")])
        self.assertEqual(session.clicks, [])
        self.assertEqual(views, [])

    def test_resume_waits_in_place_then_presses_interact_to_reach_the_claim_page(self):
        flow, session, clock = self._flow()
        views = [Scene("battle_done"), Scene("battle_done"), Scene("reward_prompt"),
                 Scene("reward_prompt"), Scene("weekly_single", (1131, 762), 240),
                 Scene("weekly_single", (1131, 762), 240)]
        flow.sample = lambda reward=False, in_run=False: views.pop(0)
        claim = flow.resume_claim()
        self.assertEqual(claim, Scene("weekly_single", (1131, 762), 240))
        self.assertEqual(session.keys, [keybindings.key_for("interact")])
        self.assertEqual(session.clicks, [])
        self.assertEqual(views, [])
        # 等待领奖点期间只在原地等待（没有转动视角、没有移动）。
        self.assertLess(clock.now, 1.0)

    def test_resume_stops_after_bounded_view_turns_without_prompt(self):
        flow, session, clock = self._flow()
        flow.sample = lambda reward=False, in_run=False: Scene("battle_done")
        turns = []
        flow._turn = lambda direction: turns.append(direction)
        with self.assertRaisesRegex(RuntimeError, "仍未看到"):
            flow._find_finished_reward_point()
        self.assertEqual(turns, ["right"] * 11)
        self.assertEqual(session.keys, [])
        self.assertEqual(session.clicks, [])

    def test_resume_only_claims_unfinished_post_battle_pages(self):
        for page in ("world", "list", "battle", "result"):
            flow, _, _ = self._flow()
            flow.sample = lambda reward=False, in_run=False, page=page: Scene(page)
            self.assertIsNone(flow.resume_claim())
        for page in ("single", "double", "weekly_single"):
            flow, _, _ = self._flow()
            claim = Scene(page, (1131, 762), 240, alternate=(1290, 611))
            flow.sample = lambda reward=False, in_run=False, claim=claim: claim
            self.assertIs(flow.resume_claim(), claim)

    def test_resume_rechecks_completion_ocr_when_plain_recognizer_is_unknown(self):
        flow, _, _ = self._flow()
        flow.sample = lambda reward=False, in_run=False: Scene()
        flow.last_frame = np.zeros((1080, 1920, 3), np.uint8)
        claim = Scene("weekly_single", (1131, 762), 240)
        with patch("src.training_flow._battle_finished", return_value=True) as finished, \
                patch.object(flow, "_find_finished_reward_point", return_value=claim) as find:
            self.assertIs(flow.resume_claim(), claim)
        finished.assert_called_once()
        find.assert_called_once_with()

    def test_reach_claim_after_battle_resumes_from_completion_screen(self):
        flow, _, _ = self._flow()
        flow._fight = Mock(return_value=Scene("battle_done"))
        claim = Scene("weekly_single", (1131, 762), 240)
        flow._find_finished_reward_point = Mock(return_value=claim)
        with patch.object(flow, "wait") as wait:
            result = flow._reach_claim_after_battle(240)
        self.assertIs(result[0], claim)
        self.assertEqual(result[1], 240)
        wait.assert_not_called()

    def test_runner_claims_the_pending_weekly_reward_without_reopening_the_list(self):
        claim = Scene("weekly_single", (1131, 762), energy=240)
        flow = _ResumeWeeklyFlow(240, claim)
        runner = TrainingRunner(
            FakeSession(world(), task=FakeOcrTask([])), dungeon="永恒与瞬息",
            mode="fixed", limit_runs=1, stability_timeout=.03, poll=.001,
            combat_timeout=12, journal=PendingChargeLedger())
        runner.flow = flow
        report = runner.run()
        self.assertEqual(report.outcome, "completed")
        self.assertTrue(report.returned_home)
        self.assertEqual(flow.resume_calls, 1)
        self.assertEqual(report.started_battles, 0)
        self.assertEqual((report.confirmed_runs, report.confirmed_points), (1, 60))
        self.assertNotIn("goto_list", [call[0] for call in flow.calls])
        self.assertNotIn("enter", [call[0] for call in flow.calls])
        self.assertIn(("choose_rate", "weekly_single", "weekly_single", 240), flow.calls)
        self.assertIn(("confirm", "weekly_single"), flow.calls)
        self.assertIn(("exit_result", "result"), flow.calls)

    def test_runner_refuses_to_claim_a_pending_reward_it_cannot_afford(self):
        claim = Scene("weekly_single", (1131, 762), energy=30)
        flow = _ResumeWeeklyFlow(30, claim)
        runner = TrainingRunner(
            FakeSession(world(), task=FakeOcrTask([])), dungeon="永恒与瞬息",
            mode="fixed", limit_runs=1, stability_timeout=.03, poll=.001,
            combat_timeout=12, journal=PendingChargeLedger())
        runner.flow = flow
        report = runner.run()
        self.assertEqual(report.outcome, "failed")
        self.assertEqual(report.confirmed_runs, 0)
        self.assertIn("从战后画面续接时", report.reason)
        self.assertFalse(any(call[0] in ("confirm", "goto_list", "enter")
                             for call in flow.calls))


if __name__ == "__main__":
    unittest.main()
