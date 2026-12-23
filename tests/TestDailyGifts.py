"""Offline replay only. No game, spending, or device input."""
from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock

import cv2
import numpy as np

from src import gift_plan as plan
from src.daily_gift_reader import GiftReader, Page, Slot, Words, slots
from src.daily_gifts import GiftRunner
from src.daily_plan import DEFAULT_PLAN_ORDER, ORDER_KEY, VERSION_KEY, migrate_plan
from src.gift_plan import Counts
from src.pending_charges import PendingChargeLedger


NAME = "阿芙"
PURPLE = "大耳兔牛奶糖"
GOLD = "观赏型液银生物"
WORLD = Page("world")
MENU = Page("menu")
PROFILE = Page("profile", NAME, 2)
OFFICE = Page("office", NAME, button=(754, 424))
TALK = Page("talk", button=(720, 401))
VISITOR = Page("visitor", NAME, 2)
BAG = Page("bag", NAME, 2, Counts(3, 12),
           (Slot(73, "gold", True), Slot(137, "purple", True), Slot(200, "blue", False)))
EMPTY = replace(BAG, tiles=())
SEND = (1150, 660)
OFFER = Page("offer", button=(1100, 650), item=PURPLE, price=2000, balance=2010)
START = [WORLD, MENU, PROFILE, OFFICE, TALK, VISITOR]
SHOP = [VISITOR, WORLD, MENU, Page("exchange", button=(90, 320)),
        Page("listing", tiles=((PURPLE, (370, 270)),)), OFFER]


def config(goal=1, allow=None, **options):
    row = plan.default_row(NAME)
    row["goal"] = goal
    if allow is not None:
        row["allow"] = allow
    return {plan.PLAN_KEY: {**plan.defaults(), "rows": [row], **options},
            plan.SWITCH: True, "Read Only (No Claim)": False}


def selected(bag=BAG, item="蓝色礼物"):
    return replace(bag, kind="selected", button=SEND, item=item,
                   selected_x={GOLD: 73, PURPLE: 137}.get(item, 200))


class Replay:
    """Keep showing the same page until one input is dispatched."""
    def __init__(self, pages, ledger=None):
        self.actions = []
        self.pages = pages
        self.time = 0
        self.image = np.zeros((720, 1280, 3), np.uint8)
        self.locked_text = ""
        self.runner = GiftRunner(self, self, ledger or PendingChargeLedger(), clock=lambda: self.time,
                                 poll=.5)

    def capture(self):
        return self.image

    def read(self, frame):
        return self.pages[min(len(self.actions), len(self.pages) - 1)]

    def locked_detail(self, frame):
        return self.locked_text

    def world(self, frame):
        return self.read(frame) == WORLD

    def stopped(self):
        return False

    def foreground(self):
        return True

    def log(self, message):
        pass

    def press(self, key):
        self.actions.append(key)

    def click(self, x, y):
        self.actions.append((x, y))

    def sleep(self, seconds):
        self.time += seconds


class TestDailyGifts(TestCase):
    def test_upgrade_and_defaults(self):
        order = list(reversed(DEFAULT_PLAN_ORDER[:-1]))
        saved = {VERSION_KEY: 2, ORDER_KEY: order}
        migrate_plan(saved)
        self.assertEqual(saved[ORDER_KEY], [*order, "gifts"])
        self.assertNotIn(GOLD, plan.default_row(NAME)["allow"])
        self.assertEqual(plan.maximum(config()[plan.PLAN_KEY]), 0)
        self.assertTrue(plan.invalid(config(4)[plan.PLAN_KEY]))
        self.assertTrue(plan.invalid(config(allow=["永生花束"])[plan.PLAN_KEY]))
        self.assertTrue(plan.invalid(config(budget=True)[plan.PLAN_KEY]))
        self.assertEqual(plan.maximum(config(3, [GOLD], restock=True, budget=25000)[plan.PLAN_KEY]), 25000)

    def test_no_input_without_authorization(self):
        for patch in ({"Read Only (No Claim)": True}, {plan.SWITCH: False},
                      {plan.PLAN_KEY: plan.defaults()}, {plan.PLAN_KEY: {}}):
            replay = Replay([WORLD])
            self.assertFalse(replay.runner.run({**config(), **patch}).success)
            self.assertFalse(replay.actions)

    def test_priority_office_and_receipt(self):
        replay = Replay([*START, BAG, selected(), replace(BAG, counts=Counts(2, 11)), VISITOR, WORLD])
        result = replay.runner.run(config(allow=[GOLD, PURPLE, "blue"]))
        self.assertTrue(result.success, result.report)
        self.assertEqual(replay.actions[1:], [(757, 382), (547, 192), OFFICE.button, TALK.button,
                                              (995, 375), (200, 594), SEND, (1231, 41), (970, 475)])
        self.assertFalse(replay.runner.ledger.snapshot().blocked)

    def test_seek_both_directions_skip_level_ten(self):
        other = replace(PROFILE, name="法索")
        replay = Replay([WORLD, MENU, other, other, replace(PROFILE, level=10), WORLD])
        result = replay.runner.run(config())
        self.assertTrue(result.success, result.report)
        self.assertEqual(replay.actions[2:4], ["e", "q"])
        self.assertNotIn((547, 192), replay.actions)
        # Name mismatch drives E/Q quickly; no long settle between presses.
        self.assertLessEqual(replay.runner.SEEK_DELAY, .2)

    def test_locked_partner_is_skipped_with_e(self):
        locked = Page("locked")
        replay = Replay([WORLD, MENU, locked, PROFILE, OFFICE, TALK, VISITOR, BAG, selected(),
                         replace(BAG, counts=Counts(2, 11)), VISITOR, WORLD])
        result = replay.runner.run(config(allow=[GOLD, PURPLE, "blue"]))
        self.assertTrue(result.success, result.report)
        self.assertEqual(replay.actions[1:3], [(757, 382), "e"])
        self.assertIn((200, 594), replay.actions)

    def test_consecutive_locked_partners_do_not_end_the_scan(self):
        locked = Page("locked")
        other = replace(PROFILE, name="法索")
        # Two locked partners in a row: the identical "locked" reading must
        # not be mistaken for the wrap-around that ends the E walk.
        replay = Replay([WORLD, MENU, locked, locked, PROFILE, OFFICE, TALK, VISITOR, BAG, selected(),
                         replace(BAG, counts=Counts(2, 11)), VISITOR, WORLD])
        result = replay.runner.run(config(allow=[GOLD, PURPLE, "blue"]))
        self.assertTrue(result.success, result.report)
        self.assertEqual(replay.actions[1:4], [(757, 382), "e", "e"])
        # E wraps around and stops on the previous partner; Q then walks
        # back past a locked partner to the requested one.
        replay = Replay([WORLD, MENU, other, other, locked, PROFILE, OFFICE, TALK, VISITOR, BAG,
                         selected(), replace(BAG, counts=Counts(2, 11)), VISITOR, WORLD])
        result = replay.runner.run(config(allow=[GOLD, PURPLE, "blue"]))
        self.assertTrue(result.success, result.report)
        self.assertEqual(replay.actions[1:5], [(757, 382), "e", "q", "q"])

    def test_locked_partner_is_recorded_once_in_the_report(self):
        locked = Page("locked")
        replay = Replay([WORLD, MENU, locked, locked, PROFILE, OFFICE, TALK, VISITOR, BAG,
                         selected(), replace(BAG, counts=Counts(2, 11)), VISITOR, WORLD])
        replay.locked_text = "第 6 位，完成重案追踪-焚尽灰姑娘后解锁"
        result = replay.runner.run(config(allow=[GOLD, PURPLE, "blue"]))
        self.assertTrue(result.success, result.report)
        note = "未解锁的同谋（第 6 位，完成重案追踪-焚尽灰姑娘后解锁），已跳过。"
        self.assertEqual(result.report.count(note), 1)
        self.assertIn(note, replay.runner.report.notes)
        # Without a readable hint or slot the skip is still recorded.
        replay = Replay([WORLD, MENU, locked, PROFILE, OFFICE, TALK, VISITOR, BAG, selected(),
                         replace(BAG, counts=Counts(2, 11)), VISITOR, WORLD])
        result = replay.runner.run(config(allow=[GOLD, PURPLE, "blue"]))
        self.assertTrue(result.success, result.report)
        self.assertIn("未解锁的同谋，已跳过。", replay.runner.report.notes)

    def test_mismatch_never_confirms(self):
        for page in (OFFICE, VISITOR, BAG):
            pages = [*START, BAG]
            index = pages.index(page)
            pages[index] = replace(page, name="法索")
            replay = Replay(pages)
            self.assertFalse(replay.runner.run(config()).success)
            self.assertEqual(len(replay.actions), index)

    def test_shared_zero_stops_before_next_recipient(self):
        cfg = config()
        cfg[plan.PLAN_KEY]["rows"].append(plan.default_row("法索"))
        replay = Replay([*START, replace(EMPTY, counts=Counts(3, 0)), WORLD])
        result = replay.runner.run(cfg)
        self.assertTrue(result.success, result.report)
        self.assertEqual(replay.actions.count((757, 382)), 1)

    def test_no_prompt_partial_day_and_shared_limits(self):
        for counts in (Counts(2, 11), Counts(3, 0), Counts(0, 3)):
            replay = Replay([WORLD, MENU, PROFILE, TALK, VISITOR, replace(BAG, counts=counts),
                             VISITOR, WORLD])
            result = replay.runner.run(config(restock=True, budget=10000))
            self.assertTrue(result.success, result.report)
            self.assertNotIn(SEND, replay.actions)

    def test_three_two_one_zero_closes_once_after_animation(self):
        pages = [*START]
        for left in range(3, 0, -1):
            bag = replace(BAG, counts=Counts(left, 9 + left))
            pages.extend([bag, selected(bag)])
        pages.extend([replace(EMPTY, counts=Counts(0, 9)), VISITOR, WORLD])
        replay = Replay(pages)
        normal_read = replay.read

        def animated(frame):
            if replay.actions and replay.actions[-1] == SEND and replay.time < 9:
                return None
            return normal_read(frame)

        replay.read = animated
        result = replay.runner.run(config(3))
        self.assertTrue(result.success, result.report)
        self.assertEqual(replay.actions.count(SEND), 3)
        self.assertEqual(replay.actions.count((1231, 41)), 1)
        self.assertEqual(replay.actions[-2:], [(1231, 41), (970, 475)])

    def test_enter_at_zero_closes_without_selecting(self):
        replay = Replay([*START, replace(EMPTY, counts=Counts(0, 9)), WORLD])
        result = replay.runner.run(config(3))
        self.assertTrue(result.success, result.report)
        self.assertEqual(replay.actions[-1], (1231, 41))
        self.assertNotIn(SEND, replay.actions)

    def test_unconfirmed_is_not_retried_or_reopened(self):
        for receipt in (BAG, replace(BAG, counts=Counts(2, 12)), replace(BAG, counts=Counts(3, 11)),
                        replace(BAG, name="法索", counts=Counts(2, 11))):
            replay = Replay([*START, BAG, selected(), receipt])
            result = replay.runner.run(config(3))
            self.assertEqual(result.status, "blocked")
            self.assertIn("charge-0001", result.report)
            self.assertEqual(replay.actions.count(SEND), 1)
            follow = Replay([WORLD], replay.runner.ledger)
            self.assertFalse(follow.runner.run(config()).success)
            self.assertFalse(follow.actions)

    def test_unapproved_gold_or_missing_heart_skips(self):
        bag = replace(BAG, tiles=(Slot(73, "gold", True), Slot(137, "purple", False)))
        for cfg in (config(), config(restock=True, budget=1999), config(restock=False, budget=5000)):
            replay = Replay([*START, bag, VISITOR, WORLD])
            self.assertTrue(replay.runner.run(cfg).success)
            self.assertNotIn((73, 594), replay.actions)
            self.assertNotIn((137, 594), replay.actions)
            self.assertNotIn((979, 382), replay.actions)

    def test_gold_requires_named_permission(self):
        replay = Replay([*START, BAG, selected(item=GOLD), replace(BAG, counts=Counts(2, 11)), VISITOR, WORLD])
        self.assertTrue(replay.runner.run(config(allow=[GOLD])).success)
        self.assertIn((73, 594), replay.actions)
        self.assertEqual(replay.actions.count(SEND), 1)

    def test_changed_selection_or_quality_blocks(self):
        for page in (selected(item=GOLD), replace(selected(), name="法索"),
                     replace(selected(), counts=Counts(2, 11)), selected(EMPTY)):
            replay = Replay([*START, BAG, page])
            self.assertFalse(replay.runner.run(config()).success)
            self.assertNotIn(SEND, replay.actions)

    def test_price_balance_stock_and_receipt(self):
        for offer in (replace(OFFER, price=2001), replace(OFFER, balance=1999),
                      replace(OFFER, stock=1), replace(OFFER, item=GOLD)):
            replay = Replay([*START, EMPTY, *SHOP[:-1], offer, WORLD])
            replay.runner.run(config(restock=True, budget=2000))
            self.assertNotIn(OFFER.button, replay.actions)
        for receipt in (replace(OFFER, stock=1), replace(OFFER, balance=10)):
            replay = Replay([*START, EMPTY, *SHOP, receipt])
            result = replay.runner.run(config(restock=True, budget=2000))
            self.assertIn("charge-0001", result.report)
            self.assertEqual(replay.actions.count(OFFER.button), 1)
            self.assertNotIn(SEND, replay.actions)

    def test_one_purchase_per_gap_and_budget_spans_run(self):
        replay = Replay([*START, EMPTY, *SHOP, replace(OFFER, stock=1, balance=10),
                         *START, BAG, selected(item=PURPLE), replace(EMPTY, counts=Counts(2, 11)),
                         VISITOR, WORLD])
        result = replay.runner.run(config(3, restock=True, budget=2000))
        self.assertTrue(result.success, result.report)
        self.assertEqual(replay.actions.count(OFFER.button), 1)
        self.assertEqual(replay.actions.count(SEND), 1)
        self.assertEqual(replay.runner.spent, 2000)

    def test_profile_transient_animation_delays_without_blocking(self):
        replay = Replay([*START, BAG, selected(), replace(BAG, counts=Counts(2, 11)), VISITOR, WORLD])
        normal_read = replay.read
        misses = {"left": 16}

        def animated(frame):
            if replay.actions == [(757, 382)]:
                if misses["left"] > 0:
                    misses["left"] -= 1
                    return None
                return PROFILE
            return normal_read(frame)

        replay.read = animated
        result = replay.runner.run(config())
        self.assertTrue(result.success, result.report)
        self.assertEqual(replay.actions[1:3], [(757, 382), (547, 192)])


class TestGiftReader(TestCase):
    def test_color_and_dimmed_tiles(self):
        hsv = np.zeros((720, 1280, 3), np.uint8)
        for x, hue, light in ((73, 22, 248), (137, 132, 246), (200, 110, 245), (263, 22, 82)):
            hsv[618:620, x-20:x+20] = (hue, 120, light)
        hsv[575:587, 121:134] = (0, 144, 255)
        self.assertEqual(slots(cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)),
                         (Slot(73, "gold", False), Slot(137, "purple", True), Slot(200, "blue", False)))

    def test_ambiguous_counts_block(self):
        image = np.zeros((720, 1280, 3), np.uint8)
        image[25:57, 1215:1247:6] = (105, 175, 205)
        base = [("今日可赠送:12", 1192, 536), ("请选择要赠送的礼物", 1179, 663)]
        for counter in ("3/3(+0)", "3/3(+1)", "4/3", "3/8"):
            page = GiftReader(templates=Mock())._bag(image, Words(base + [(counter, 1203, 507)]), NAME, 2)
            self.assertEqual(page == EMPTY, counter == "3/3(+0)")

    def test_selected_stack_must_be_single_and_unambiguous(self):
        reader = GiftReader(templates=Mock())
        frame = np.zeros((720, 1280, 3), np.uint8)
        frame[25:57, 1215:1247:6] = (105, 175, 205)
        frame[618:620, 53:93] = (75, 190, 250)
        frame[567:588, 83:102] = 255
        words = Words([("今日可赠送:12", 1192, 536), ("3/3(+0)", 1203, 507),
                       ("赠送", 1168, 658), ("清空选择", 991, 658), ("永生花束", 158, 446)])
        for count in ("2/10", "1/0", "1/10"):
            reader.words = Mock(return_value=[(count, 73, 609)])
            page = reader._bag(frame, words, NAME, 2)
            if count == "1/10":
                self.assertEqual((page.item, page.selected_x), ("永生花束", 73))
            else:
                self.assertIsNone(page)
        frame[25:57, 1215:1247] = 0
        self.assertIsNone(reader._bag(frame, words, NAME, 2))

    def test_shop_requires_exact_offer_currency_and_quantity(self):
        labels = ["内幕交换", PURPLE, "古董币:2010", "已拥有:0", "紫色",
                  "单价:2000", "数量:1", "合计:2000", "购买"]

        def offer(values):
            return GiftReader._shop(Words([(text, 1100, 650) for text in values]))

        self.assertEqual(offer(labels), OFFER)
        for invalid in ("数量:2", "合计:4000", "金色", "古董币:2010"):
            self.assertIsNone(offer(labels + [invalid]))
        self.assertIsNone(offer(labels[1:]))

    def test_prompt_is_specific(self):
        reader = GiftReader(templates=Mock())
        for prompt in ("是否返回事务所,向阿芙赠送礼物?", "是否返回事务所?", "确认购买?"):
            reader.words = Mock(return_value=[("提示", 640, 276), (prompt, 635, 352),
                                               ("确认", 754, 424), ("取消", 524, 425)])
            self.assertEqual(reader.read(None), OFFICE if NAME in prompt else None)

    def test_profile_tolerates_hidden_corner_label_and_soft_ocr(self):
        reader = GiftReader(templates=Mock())
        frame = np.zeros((720, 1280, 3), np.uint8)
        # No ``侧写`` corner label, and both labels drifted outside the old
        # tight boxes while the character model finishes its entrance spin.
        labels = [("默契等级", 505, 200), (NAME, 130, 60), (NAME, 280, 220), ("赠礼", 600, 178)]
        level = [("1", 460, 230)]
        calls = []

        def fake_words(frame, *args, **kwargs):
            threshold = kwargs.get("threshold", 1)
            calls.append((kwargs.get("scale") == 3, threshold))
            if kwargs.get("scale") == 3:
                return level if threshold <= reader.PROFILE_LEVEL_SOFT_THRESHOLD else []
            return labels if threshold <= reader.PROFILE_STRICT_THRESHOLD else []

        reader.words = fake_words
        self.assertEqual(reader.read(frame), Page("profile", NAME, 1))
        self.assertIn((True, reader.PROFILE_LEVEL_SOFT_THRESHOLD), calls)
        self.assertIn((False, reader.PROFILE_SOFT_THRESHOLD), calls)
        level.clear()
        calls.clear()
        self.assertIsNone(reader.read(frame))

    def test_profile_reads_large_name_first_and_rejects_conflicting_header(self):
        reader = GiftReader(templates=Mock())
        frame = np.zeros((720, 1280, 3), np.uint8)
        labels = [("默契等级", 460, 188), ("考狄莱", 270, 216), ("赠礼", 570, 168)]
        level = [("1", 460, 230)]

        def fake_words(frame, *args, **kwargs):
            if kwargs.get("scale") == 3:
                return level
            return labels

        reader.words = fake_words
        # Header name hidden/blurred: the large portrait name still identifies
        # the partner so E/Q comparison uses the text the user sees.
        self.assertEqual(reader.read(frame), Page("profile", "考狄莱", 1))
        labels.append(("法索", 120, 55))
        self.assertIsNone(reader.read(frame))

    def test_locked_partner_banner_is_not_a_profile(self):
        reader = GiftReader(templates=Mock())
        frame = np.zeros((720, 1280, 3), np.uint8)
        reader.words = Mock(return_value=[
            ("侧写", 85, 33),
            ("尚未解锁该与角色的同谋", 281, 332),
            ("完成重案追踪-焚尽灰姑娘后解锁", 212, 380),
            ("提前揭示", 155, 429),
        ])
        self.assertEqual(reader.read(frame), Page("locked"))
        # A banner elsewhere on screen is not the locked-portrait page.
        reader.words = Mock(return_value=[("尚未解锁该与角色的同谋", 900, 600)])
        self.assertIsNone(reader.read(frame))

    def test_locked_partner_detail_reads_avatar_slot_and_unlock_hint(self):
        reader = GiftReader(templates=Mock())
        frame = np.zeros((720, 1280, 3), np.uint8)
        reader.words = Mock(return_value=[("完成重案追踪-焚尽灰姑娘后解锁", 152, 22)])
        self.assertEqual(reader.locked_detail(frame), "完成重案追踪-焚尽灰姑娘后解锁")
        # The highlighted avatar wears the ornate, bright ring.
        cv2.circle(frame, (726, 40), 27, (255, 255, 255), 3)
        self.assertEqual(reader.locked_detail(frame),
                         "第 6 位，完成重案追踪-焚尽灰姑娘后解锁")
        reader.words = Mock(return_value=[])
        self.assertEqual(reader.locked_detail(frame), "第 6 位")
        frame[:120] = 0
        self.assertEqual(reader.locked_detail(frame), "")

    def test_magnified_region_is_resampled_with_cubic(self):
        """The large 默契等级 digit is a thin stroke: enlargement must not use AREA."""
        seen = {}

        class Task:
            @staticmethod
            def ocr(frame=None, threshold=0, **_):
                seen["frame"] = frame
                return []

        reader = GiftReader(task=Task(), templates=Mock())
        frame = np.zeros((40, 60, 3), np.uint8)
        frame[10:20, 12:15] = 255
        reader.words(frame, 0, 0, 60, 40, scale=3, threshold=.9)
        roi = frame[0:40, 0:60]
        expected = cv2.resize(roi, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
        area = cv2.resize(roi, None, fx=3, fy=3, interpolation=cv2.INTER_AREA)
        np.testing.assert_array_equal(seen["frame"], expected)
        self.assertFalse(np.array_equal(area, expected))
