"""Offline tests for the Hilbert Hotel free-flow task (no real input or OCR)."""
from __future__ import annotations

from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch
from pathlib import Path

import cv2
import numpy as np

from src.hotel import engine as hotel_engine
from src.hotel import combat as hotel_combat
from src.hotel import vision
from src.hotel.combat import HotelCombat
from src.hotel.engine import HotelEngine
from src.hotel.vision import FrameView, OcrWord


class StubView:
    """A scripted view with the same read-only surface as ``FrameView``."""

    def __init__(self, *, texts=None, wordmap=None, locs=None, frame=None):
        self.frame = (
            frame if frame is not None
            else np.full((1080, 1920, 3), 255, dtype=np.uint8)
        )
        self.text_scale = 3
        self.door_scale = 2
        self.texts = {tuple(k): v for k, v in (texts or {}).items()}
        self.wordmap = {tuple(k): tuple(v) for k, v in (wordmap or {}).items()}
        self.locs = {tuple(k): tuple(v) for k, v in (locs or {}).items()}

    def valid(self):
        return True

    def _valid(self):
        return self.valid()

    def text(self, box, *, scale=None):
        key = tuple(box)
        if key in self.texts:
            return self.texts[key]
        return "".join(self.wordmap.get(key, ()))

    def words(self, box, *, scale=None):
        key = tuple(box)
        if key in self.wordmap:
            return self.wordmap[key]
        value = self.texts.get(key, "")
        return (value,) if value else ()

    def locate(self, box, *, scale=None, threshold=None):
        return self.locs.get(tuple(box), ())


def training_page_view(*, selected=False, ready=False):
    """A real-layout stand-in for the F2 training panel header."""
    subtitle = vision.HOTEL if selected else "城中漫游"
    texts = {vision.HEADER: vision.TRAINING_PANEL_TITLE + subtitle}
    if ready:
        texts[vision.TRAINING_HOTEL_SUMMARY] = "每周积分3000/3000"
    return StubView(texts=texts)


def entry_prompt_view():
    return StubView(texts={
        vision.INTERACTION: vision.HOTEL, vision.INTERACTION_KEY: "F",
    })


def world_hit(key, *args, **kwargs):
    return key in ("hud_h", "hud_tab")


def _paint_plus(frame, center):
    """Draw a bright plus like the one in each empty party slot."""
    frame[886:895, center - 12:center + 12] = 255
    frame[878:903, center - 3:center + 3] = 255


def registration_frame(
    available=("I", "II", "III"), selected="II", *,
    button="登记入住", team_empty=False,
):
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    for tier, center in zip(vision.TIERS, vision.DIFFICULTY_CENTERS):
        if tier in available:
            frame[945:1010, center - 70:center + 70] = (170, 170, 170)
    if selected in available:
        center = vision.DIFFICULTY_CENTERS[vision.TIERS.index(selected)]
        frame[1005:1019, center - 12:center + 18] = (245, 245, 245)
    for left, top, right, bottom in vision.REGISTER_BUTTON_WINGS:
        frame[top:bottom, left:right] = (125, 180, 230)
    if team_empty:
        for center in vision.PARTY_CENTERS:
            _paint_plus(frame, center)
    return frame


def registration_view(
    available=("I", "II", "III"), selected="II", mode_frame=None, *,
    button="登记入住", team_empty=False, level=vision.LAYER,
):
    wordmap = {}
    for tier, center in zip(vision.TIERS, vision.DIFFICULTY_CENTERS):
        if tier in available:
            caption = "度I" if tier == "I" else "难度" + tier
            wordmap[(center - 100, 935, center + 120, 1025)] = (caption,)
    if button == "配置阵容" or team_empty:
        wordmap[vision.RECOMMENDED_TAB_BOX] = ("推荐搭档",)
    texts = {
        vision.HEADER: vision.HOTEL,
        vision.REGISTER_TITLE: level,
        vision.REGISTER_DIFFICULTY: "难度" + selected,
        vision.REGISTER_BUTTON: button,
    }
    return StubView(
        texts=texts, wordmap=wordmap,
        frame=mode_frame if mode_frame is not None else registration_frame(
            available, selected, button=button, team_empty=team_empty,
        ),
    )


def room_view(
    current=1, total=3, tier="I", *, doors=(), prompt=True, start=False,
    start_hint=None, boss_hint=False, level=vision.LAYER,
):
    hud_level = f"{level}难度"
    if tier == "I":
        hud_words = ("进度", f"{current}/{total}", hud_level + "I")
        texts = {vision.ROOM_HUD_LINE: hud_level + "I"}
    else:
        hud_words = (hud_level + tier, "进度", f"{current}/{total}")
        texts = {}
    if prompt:
        texts[vision.ROOM_PROMPT] = "选择一扇门进入下一房间"
    if start:
        texts[vision.INTERACTION] = "开启战斗"
        texts[vision.INTERACTION_KEY] = "F"
        texts[vision.ROOM_START_HINT] = start_hint or "与目标交互后开启战斗"
    elif boss_hint:
        texts[vision.ROOM_START_HINT] = "与目标交互后开启战斗"
    locs = {}
    words = tuple(
        OcrWord("战斗", x=x - 40, y=300, width=80, height=30) for x in doors
    )
    if words:
        locs[vision.DOOR_SEARCH] = words
    return StubView(
        texts=texts,
        wordmap={vision.ROOM_HUD: hud_words},
        locs=locs,
    )


def card_view(title="催化剂选择", *, selected=False, tooltip=False):
    frame = np.zeros((1080,1920,3), dtype=np.uint8)
    if selected:
        frame[955:1020, 1650:1780] = (125, 160, 173)
    texts = {vision.ROOM_TITLE: title}
    if tooltip:
        texts[vision.CARD_TOOLTIP_HINT] = "点击空白处关闭"
    else:
        texts[vision.CARD_CONFIRM] = "F确认" if selected else "确认"
    return StubView(
        texts=texts,
        frame=frame,
    )


def bonus_modal_view(*, single=True, double=True, abandon=True):
    texts = {vision.MODAL_TITLE: "住宿激励"}
    if abandon:
        texts[vision.MODAL_ABANDON] = "放弃"
    if single:
        texts[vision.MODAL_SINGLE] = "单倍领取"
    if double:
        texts[vision.MODAL_DOUBLE] = "双倍领取"
    return StubView(texts=texts)


def reward_popup_view():
    return StubView(texts={
        vision.REWARD_POPUP_TITLE: "已获得",
        vision.REWARD_CLOSE_HINT: "点击空白区域关闭",
    })


def reward_card_view():
    """The 「获得礼宾卡」 reward card screen: banner above the card and the
    「点击空白处关闭」 hint below it (both bands from the real 1920x1080 frame)."""
    return StubView(texts={
        vision.SUMMARY_TITLE: "获得礼宾卡",
        vision.CARD_TOOLTIP_HINT: "点击空白处关闭",
    })


def settlement_prompt_view(current=1, total=1, *, interaction="领取奖励"):
    view = room_view(current, total, "I", prompt=False)
    view.texts[vision.ROOM_START_HINT] = "交互后结算本局(可选)消耗精力换取奖励"
    if interaction:
        view.texts[vision.SETTLEMENT_INTERACTION] = interaction
    return view


def final_target_view(
    stage="reward", *, x=None, interaction=None, current=12, total=12,
):
    """Final room with one floating post-boss label and an optional F prompt."""
    view = settlement_prompt_view(
        current, total, interaction=interaction or "",
    )
    if x is None:
        x = 1074 if stage == "reward" else 809
    y = 364 if stage == "reward" else 284
    view.locs[vision.DOOR_SEARCH] = (
        OcrWord(
            vision.FINAL_TARGET_LABELS[stage],
            x=x - 40, y=y - 15, width=80, height=30,
        ),
    )
    return view


def settlement_page_view():
    return StubView(texts={
        vision.SETTLEMENT_TITLE: "退房离店",
        vision.SETTLEMENT_EXIT: "退出",
    })


def home_view():
    return StubView(texts={vision.HOME_TRANSITION: "重归白银城"})


def pause_menu_view():
    """Template 63: paused battle menu opened by Esc."""
    return StubView(texts={
        vision.PAUSE_TITLE: "暂停中",
        vision.PAUSE_RESUME: "继续",
        vision.PAUSE_KEEP_PROGRESS: "保留进度",
    })


def run_menu_view(with_defeat=False):
    """Template 64: the in-progress difficulty page with both run buttons."""
    texts = {
        vision.RUN_SETTLE_BUTTON: "终止并结算",
        vision.RUN_REBOOK_BUTTON: "续订客房",
    }
    if with_defeat:
        texts[vision.FAILURE_TITLE] = "战斗失败"
    return StubView(texts=texts)


class FakeOcrTask:
    def __init__(self):
        self.calls = []

    def ocr(self, frame=None, **kwargs):
        self.calls.append((frame.shape, kwargs))
        return [SimpleNamespace(name=" 希尔伯特 旅馆 ", x=30, y=60, width=90, height=30)]


class TestFrameView(unittest.TestCase):
    def test_locate_maps_scaled_crop_back_to_reference_coordinates(self):
        task = FakeOcrTask()
        view = FrameView(np.zeros((1080, 1920, 3), dtype=np.uint8), task)
        words = view.locate((100, 50, 300, 150), scale=3)
        self.assertEqual(len(words), 1)
        word = words[0]
        self.assertEqual(word.text, "希尔伯特旅馆")
        self.assertEqual((word.x, word.y, word.width, word.height), (110, 70, 30, 10))
        self.assertEqual(task.calls[0][0], (300, 600, 3))
        self.assertEqual(task.calls[0][1]["threshold"], .80)
        self.assertFalse(task.calls[0][1]["log"])
        view.locate((100, 50, 300, 150), scale=3)
        self.assertEqual(len(task.calls), 1)

    def test_wrong_resolution_is_never_ocrd(self):
        task = FakeOcrTask()
        view = FrameView(np.zeros((1080, 1280, 3), dtype=np.uint8), task)
        self.assertFalse(view.valid())
        self.assertEqual(view.locate(vision.HEADER), ())
        self.assertEqual(task.calls, [])

    def test_ocr_exception_becomes_no_evidence(self):
        task = Mock()
        task.ocr.side_effect = RuntimeError("ocr unavailable")
        view = FrameView(np.zeros((1080, 1920, 3), dtype=np.uint8), task)
        self.assertEqual(view.locate(vision.HEADER), ())


class TestHotelVision(unittest.TestCase):
    def test_parse_progress_requires_counter_and_label(self):
        self.assertEqual(vision.parse_progress(("辉煌岁月层级", "进度", "2/5")), (2, 5))
        self.assertEqual(vision.parse_progress(("辉煌岁月层级", "进度2/5")), (2, 5))
        self.assertEqual(vision.parse_progress(("窃语与秘辛层级", "进度", "2/5")), (2, 5))
        self.assertIsNone(vision.parse_progress(("进度", "2/5")))
        self.assertIsNone(vision.parse_progress(("辉煌岁月层级", "2/5")))
        self.assertIsNone(vision.parse_progress(("辉煌岁月层级", "1/3", "2/3")))
        self.assertIsNone(vision.parse_progress(("辉煌岁月层级", "4/3")))

    def test_target_tier_mapping(self):
        self.assertEqual(vision.target_tier("lowest", None), "I")
        self.assertEqual(vision.target_tier("highest", "IV"), "IV")
        self.assertEqual(vision.target_tier("highest_minus_1", "IV", 1), "III")
        self.assertEqual(vision.target_tier("highest_minus_1", "I", 1), "I")
        self.assertEqual(vision.target_tier("III", None), "III")
        self.assertEqual(vision.target_tier("V", "II"), "V")
        self.assertIsNone(vision.target_tier("current", "IV"))
        self.assertIsNone(vision.target_tier("highest", None))
        self.assertIsNone(vision.target_tier("highest_minus_1", "IV", 0))
        self.assertIsNone(vision.target_tier("other", "IV"))

    def test_door_direction_tiers(self):
        self.assertEqual(vision.DOOR_AIM_X, 900)
        self.assertEqual(vision.door_direction(900), ("w", "靠近战斗门"))
        self.assertEqual(vision.door_direction(930), ("w", "靠近战斗门"))
        self.assertEqual(vision.door_direction(931), ("right_fine", "对准战斗门"))
        self.assertEqual(vision.door_direction(955), ("right_fine", "对准战斗门"))
        self.assertEqual(vision.door_direction(956), ("right_small", "对准战斗门"))
        self.assertEqual(vision.door_direction(1200), ("right_small", "对准战斗门"))
        self.assertEqual(vision.door_direction(1201), ("right", "对准战斗门"))
        self.assertEqual(vision.door_direction(599), ("left", "对准战斗门"))
        self.assertEqual(vision.door_direction(845), ("left_fine", "对准战斗门"))
        self.assertEqual(vision.door_direction(844), ("left_small", "对准战斗门"))
        self.assertEqual(vision.door_direction(640), ("left_small", "对准战斗门"))
        # The old screen-centre aim now intentionally sits left of the badge,
        # so a door at 960 is nudged toward the left-biased aim point.
        self.assertEqual(vision.door_direction(960), ("right_small", "对准战斗门"))

    def test_door_turn_probes_before_gain_then_scales_with_offset_and_gain(
        self,
    ):
        self.assertEqual(vision.door_turn(900), ("w", "靠近战斗门", None))
        key, label, step = vision.door_turn(1035)
        self.assertEqual((key, label), ("right_small", "对准战斗门"))
        # Unknown gain uses a short fixed probe so high mouse sensitivity
        # cannot throw the badge outside the OCR search area.
        self.assertEqual(step, vision.DOOR_TURN_PROBE_COUNTS)
        self.assertEqual(
            vision.door_turn(750)[2], -vision.DOOR_TURN_PROBE_COUNTS,
        )
        self.assertEqual(vision.door_turn(1035, 0.15)[2], 765)
        self.assertEqual(vision.door_turn(935, 0.8)[2], 37)
        # High sensitivity must scale the minimum turn down too; the old
        # 60-count floor could bounce 931 <-> 865 without ever aligning.
        self.assertEqual(vision.door_turn(935, 8)[2], 4)
        self.assertEqual(vision.door_turn(1600, 0.03)[2], 1800)
        self.assertEqual(
            vision.door_turn(1035, 0)[2], vision.DOOR_TURN_PROBE_COUNTS,
        )
        self.assertEqual(
            vision.door_turn(1035, float("nan"))[2],
            vision.DOOR_TURN_PROBE_COUNTS,
        )

    def test_door_target_prefers_leftmost_battle_door_deterministically(self):
        view = StubView(locs={vision.DOOR_SEARCH: (
            OcrWord("战斗", 800, 300, 80, 30),       # centre 840, offset 60
            OcrWord("精英战斗", 1135, 300, 90, 30),  # centre 1180, offset 280
        )})
        self.assertEqual(vision.door_target(view), (840, 315))
        # The right-hand door is exactly at the aim point, but the leftmost
        # battle door still wins.  Re-ranking by distance each frame made the
        # engine alternate between two doors while the camera turned.
        right_on_aim = StubView(locs={vision.DOOR_SEARCH: (
            OcrWord("战斗", 660, 300, 80, 30),        # centre 700, offset -200
            OcrWord("精英战斗", 860, 300, 80, 30),    # centre 900, offset 0
        )})
        self.assertEqual(vision.door_target(right_on_aim), (700, 315))
        tied = StubView(locs={vision.DOOR_SEARCH: (
            OcrWord("战斗", 830, 300, 80, 30),       # centre 870, offset 30
            OcrWord("战斗", 890, 300, 80, 30),       # centre 930, offset 30
        )})
        self.assertEqual(vision.door_target(tied), (870, 315))

    def test_door_target_accepts_common_battle_door_variants(self):
        labels = (
            "战斗", "普通战斗", "精英战斗", "战斗·困难", "战斗困难",
            "困难战斗", "战斗 困难", "无伤战斗", "首领战斗", "首领·战斗",
        )
        for label in labels:
            word = OcrWord(label, x=840, y=300, width=120, height=30)
            view = StubView(locs={vision.DOOR_SEARCH: (word,)})
            self.assertEqual(
                vision.door_target(view), word.center, label,
            )

    def test_door_target_chooses_one_of_several_battle_doors(self):
        battle = OcrWord("战斗", 780, 300, 80, 30)       # centre 820, offset 80
        boss = OcrWord("首领战斗", 1000, 300, 120, 30)  # centre 1060, offset 160
        view = StubView(locs={vision.DOOR_SEARCH: (battle, boss)})
        self.assertEqual(vision.door_target(view), battle.center)
        right_near_aim = OcrWord("精英战斗", 860, 300, 80, 30)  # centre 900
        view = StubView(locs={vision.DOOR_SEARCH: (right_near_aim, battle)})
        self.assertEqual(vision.door_target(view), battle.center)
        # A non-battle side door does not win over a battle door even when it
        # is closer to the aim point.
        supply = OcrWord("补给商店", 850, 300, 100, 30)  # centre 900, offset 0
        view = StubView(locs={vision.DOOR_SEARCH: (supply, battle)})
        self.assertEqual(vision.door_target(view), battle.center)

    def test_room_evidence_reads_hard_and_easy_tiers(self):
        hard = room_view(2, 4, "III")
        self.assertEqual(vision.room_evidence(hard), ((2, 4), "III"))
        easy = room_view(1, 3, "I")
        self.assertEqual(vision.room_evidence(easy), ((1, 3), "I"))
        partial = room_view(1, 3, "I")
        partial.texts[vision.ROOM_HUD_LINE] = "难度I"
        self.assertEqual(vision.room_evidence(partial), ((1, 3), None))

    def test_room_evidence_votes_across_scales_when_hud_misreads_iii_as_ii(self):
        class MisreadView(StubView):
            def words(self, box, *, scale=None):
                if tuple(box) == vision.ROOM_HUD:
                    if scale == 3:
                        return ("进度", "1/12", "150", "辉煌岁月层级 难度II")
                    if scale == 2:
                        return ("进度", "1/12", "150", "辉煌岁月层级 难度III")
                return super().words(box, scale=scale)

            def text(self, box, *, scale=None):
                if tuple(box) == vision.ROOM_HUD_MID and scale == 2:
                    return "难度Ⅲ"
                return super().text(box, scale=scale)

        view = MisreadView()
        self.assertEqual(vision.room_evidence(view, expected="III"), ((1, 12), "III"))
        self.assertEqual(vision.room_evidence(view), ((1, 12), "III"))

    def test_room_prompt_requires_explicit_text_and_remaining_rooms(self):
        view = room_view(1, 3)
        self.assertTrue(vision.room_prompt(view, (1, 3)))
        self.assertFalse(vision.room_prompt(view, (3, 3)))
        self.assertFalse(vision.room_prompt(view, None))
        view.texts[vision.ROOM_PROMPT] = "选择一扇门"
        self.assertFalse(vision.room_prompt(view, (1, 3)))
        view.texts[vision.ROOM_PROMPT] = "选择一扇门进入下一房闸商店"
        self.assertTrue(vision.room_prompt(view, (1, 3)))
        view.texts[vision.ROOM_PROMPT] = "选择一扇门进入下一房间 商店"
        self.assertTrue(vision.room_prompt(view, (1, 3)))
        # Real failure frame (2026-12-22 10:28): the supply-shop label was
        # merged into the prompt and replaced its first half.
        view.texts[vision.ROOM_PROMPT] = "选锋商店扇门进入下一房间"
        self.assertTrue(vision.room_prompt(view, (3, 12)))
        view.texts[vision.ROOM_PROMPT] = "选锋商店进入下一房间"
        self.assertTrue(vision.room_prompt(view, (3, 12)))
        # Real failure frames (2026-12-22 12:28): while the camera swept right,
        # the shop sign/icon covered the middle of the prompt.  OCR kept the
        # opening "选择一扇门" and trailing "房间" but garbled the middle.
        for garbled in (
            "选择一扇门进笑辛店房间",
            "选择一扇门进笑辛点房间",
            "选择一扇门进关下点房间",
            "选择一扇门进欠牵点房间",
        ):
            view.texts[vision.ROOM_PROMPT] = garbled
            self.assertTrue(vision.room_prompt(view, (9, 12)), garbled)
        view.texts[vision.ROOM_PROMPT] = "选择商店"
        self.assertFalse(vision.room_prompt(view, (3, 12)))
        view.texts[vision.ROOM_PROMPT] = "选择一扇门进入商店"
        self.assertFalse(vision.room_prompt(view, (3, 12)))

    def test_covered_room_prompt_keeps_scanning_instead_of_stopping(self):
        session = FakeSession()
        engine = HotelEngine(
            session, mode="III",
            reader=lambda frame: room_view(9, 12, "III", prompt=False),
            hit_factory=lambda f: None,
            clock=lambda: 10.0,
        )
        engine.register_sent = True
        engine.expected_tier = "III"
        engine._tier_verified = True
        engine.last_progress = (9, 12)
        engine.rooms = [(9, 12)]
        view = room_view(9, 12, "III", prompt=False)
        view.texts[vision.ROOM_PROMPT] = "选择一扇门进笑辛店房间"
        action = engine._next_action(view, view.frame)
        self.assertIsNotNone(action)
        self.assertEqual(
            (action.kind, action.label, action.key),
            ("turn", "寻找战斗门", "right"),
        )

    def test_registration_selects_lowest_and_confirms_when_ready(self):
        view = registration_view(selected="II")
        action = vision.registration_action(view, mode="lowest")
        self.assertEqual(
            (action.kind, action.label, action.point, action.tier),
            (
                "click", "选择难度 I",
                (vision.DIFFICULTY_CENTERS[0], vision.DIFFICULTY_Y), "I",
            ),
        )
        selected = registration_view(selected="I")
        action = vision.registration_action(selected, mode="lowest")
        self.assertEqual(
            (action.kind, action.label, action.point, action.tier),
            (
                "click", "登记入住难度I",
                vision.REGISTER_BUTTON_CLICK, "I",
            ),
        )
        self.assertEqual(
            vision.registration_action(
                registration_view(selected="I", available=("I",)), mode="highest").label,
            "登记入住难度I",
        )
        # OCR can drop the first tab's caption; the bright tab still counts.
        no_caption = registration_view(selected="I")
        no_caption.wordmap.pop(
            (vision.DIFFICULTY_CENTERS[0] - 100, 935,
             vision.DIFFICULTY_CENTERS[0] + 120, 1025), None,
        )
        self.assertEqual(
            vision.registration_action(no_caption, mode="lowest").label,
            "登记入住难度I",
        )
        self.assertIsNone(vision.registration_action(
            registration_view(selected="II"), mode="highest_minus_1", offset=0))
        self.assertIsNone(vision.registration_action(
            registration_view(selected="II"), mode="unknown_mode"))

    def test_registration_requires_bright_slots_and_button_wings(self):
        dark_locked = registration_view(selected="III")
        center = vision.DIFFICULTY_CENTERS[2]
        dark_locked.frame[940:1020, center - 70:center + 70] = 0
        # III has an OCR word but its tab is dark in the frame. I and II are
        # both bright and none of them is visibly selected, so the state is
        # ambiguous and no input is sent.
        self.assertIsNone(vision.registration_action(dark_locked, mode="lowest"))
        dim_wing = registration_view(selected="I")
        dim_wing.frame[969:994, 1510:1575] = 0
        self.assertIsNone(vision.registration_action(dim_wing, mode="lowest"))
        wrong_button = registration_view(selected="I")
        wrong_button.texts[vision.REGISTER_BUTTON] = "登记"
        self.assertIsNone(vision.registration_action(wrong_button, mode="lowest"))

    def test_registration_ignores_bright_background_leak_on_locked_tabs(self):
        view = registration_view(available=("I", "II"), selected="I")
        # Simulate bright lobby floor edge at the top of locked tab III and
        # glowing particles/padlock in the centre of locked tabs III and IV.
        for tier in ("III", "IV"):
            center = vision.DIFFICULTY_CENTERS[vision.TIERS.index(tier)]
            view.frame[940:950, center - 30:center + 60] = (230, 230, 230)
            view.frame[960:990, center - 20:center + 20] = (220, 220, 220)
        action = vision.registration_action(view, mode="highest")
        self.assertEqual(
            (action.kind, action.label, action.point, action.tier),
            (
                "click", "选择难度 II",
                (vision.DIFFICULTY_CENTERS[1], vision.DIFFICULTY_Y), "II",
            ),
        )
        # Only a bright numeral (without caption) or only a bright caption
        # (without numeral) must still be treated as locked.
        numeral_only = registration_view(available=("I", "II"), selected="I")
        center_iii = vision.DIFFICULTY_CENTERS[2]
        numeral_only.frame[950:992, center_iii - 90:center_iii - 40] = (220, 220, 220)
        self.assertEqual(
            vision.registration_action(numeral_only, mode="highest").tier, "II",
        )
        caption_only = registration_view(available=("I", "II"), selected="I")
        caption_only.frame[955:998, center_iii - 30:center_iii + 60] = (220, 220, 220)
        self.assertEqual(
            vision.registration_action(caption_only, mode="highest").tier, "II",
        )

    def test_registration_stops_immediately_on_unlock_notice(self):
        view = registration_view(available=("I", "II"), selected="II", button="")
        view.texts[vision.REGISTER_UNLOCK_NOTICE] = "危情等级达到4级且通关上一难度后解锁"
        action = vision.registration_action(view, mode="highest")
        self.assertEqual(action.kind, "stop")
        self.assertIn("尚未解锁", action.label)

    def test_registration_unlock_notice_falls_back_to_text_scale(self):
        base = registration_view(available=("I", "II"), selected="II", button="")
        calls = []

        class ScaleView(StubView):
            def text(self, box, *, scale=None):
                if tuple(box) == vision.REGISTER_UNLOCK_NOTICE:
                    calls.append(scale)
                    return "通关上一难度后解锁" if scale == self.text_scale else ""
                return super().text(box, scale=scale)

        view = ScaleView(frame=base.frame)
        view.texts = base.texts
        view.wordmap = base.wordmap
        view.locs = base.locs
        action = vision.registration_action(view, mode="highest")
        self.assertEqual(action.kind, "stop")
        self.assertIn("尚未解锁", action.label)
        self.assertEqual(calls, [2, view.text_scale])

    def test_registration_configures_empty_party_with_recommended_team(self):
        empty = registration_view(selected="I", button="配置阵容", team_empty=True)
        action = vision.registration_action(empty, mode="lowest")
        self.assertEqual(
            (action.kind, action.label, action.point, action.tier),
            (
                "click", "打开推荐搭档",
                vision.RECOMMENDED_TAB_POINT, "I",
            ),
        )
        occupied = registration_view(selected="I", button="配置阵容")
        self.assertEqual(
            vision.registration_action(occupied, mode="lowest").kind, "stop",
        )
        no_tab = registration_view(selected="I", button="配置阵容", team_empty=True)
        no_tab.wordmap.pop(tuple(vision.RECOMMENDED_TAB_BOX), None)
        self.assertEqual(
            vision.registration_action(no_tab, mode="lowest").kind, "stop",
        )

    def test_recommended_team_picks_first_enabled_action(self):
        first = OcrWord("应用", x=1210, y=550, width=48, height=24)
        view = StubView(locs={vision.RECOMMENDED_ACTIONS: (
            OcrWord("缺少主控", x=1180, y=350, width=120, height=24),
            first,
            OcrWord("应用", x=1210, y=700, width=48, height=24),
        )})
        action = vision.recommended_team_action(view)
        self.assertEqual(
            (action.kind, action.label, action.point),
            ("click", "应用推荐搭档", first.center),
        )
        missing = StubView(locs={vision.RECOMMENDED_ACTIONS: (
            OcrWord("缺少主控", x=1180, y=350, width=120, height=24),
        )})
        self.assertIsNone(vision.recommended_team_action(missing))

    def test_registration_current_and_fixed_difficulty_modes(self):
        action = vision.registration_action(
            registration_view(selected="II"), mode="current",
        )
        self.assertEqual(
            (action.kind, action.label, action.tier),
            ("click", "登记入住难度II", "II"),
        )
        action = vision.registration_action(
            registration_view(selected="I"), mode="III",
        )
        self.assertEqual(
            (action.kind, action.label, action.point, action.tier),
            (
                "click", "选择难度 III",
                (vision.DIFFICULTY_CENTERS[2], vision.DIFFICULTY_Y), "III",
            ),
        )
        locked = vision.registration_action(
            registration_view(selected="I"), mode="IV",
        )
        self.assertEqual(locked.kind, "stop")
        self.assertIn("尚未解锁", locked.label)

    def test_registration_selects_other_level_and_checks_expected_level(self):
        target = vision.HOTEL_LEVELS[1]
        view = registration_view(level=target, selected="II")
        self.assertEqual(vision.registration_level(view), target)
        action = vision.registration_action(view, mode="current", level=target)
        self.assertEqual(
            (action.kind, action.label), ("click", "登记入住难度II"),
        )
        self.assertIsNone(vision.registration_action(
            view, mode="current", level=vision.LAYER,
        ))
        self.assertEqual(
            vision.registration_action(view, mode="current").label,
            "登记入住难度II",
        )

    def test_recommended_team_picks_configured_row_and_stops_when_missing(self):
        first = OcrWord("应用", x=1210, y=330, width=48, height=24)
        second = OcrWord("应用", x=1210, y=550, width=48, height=24)
        third = OcrWord("应用", x=1210, y=700, width=48, height=24)
        view = StubView(locs={vision.RECOMMENDED_ACTIONS: (
            first,
            OcrWord("缺少主控", x=1180, y=400, width=120, height=24),
            second,
            third,
        )})
        self.assertEqual(vision.recommended_team_action(view).point, first.center)
        self.assertEqual(vision.recommended_team_action(view, team=2).point, second.center)
        self.assertEqual(vision.recommended_team_action(view, team=3).point, third.center)
        missing = StubView(locs={vision.RECOMMENDED_ACTIONS: (first, second)})
        action = vision.recommended_team_action(missing, team=3)
        self.assertEqual(action.kind, "stop")
        self.assertIn("推荐队伍 3", action.label)
        self.assertIsNone(vision.recommended_team_action(missing, team=4))

    def test_manual_team_stops_when_party_is_empty(self):
        empty = registration_view(
            selected="I", button="配置阵容", team_empty=True,
        )
        action = vision.registration_action(empty, mode="lowest", team=4)
        self.assertEqual(action.kind, "stop")
        self.assertIn("手动编队", action.label)
        ready = registration_view(selected="I")
        self.assertEqual(
            vision.registration_action(ready, mode="lowest", team=4).label,
            "登记入住难度I",
        )

    def test_entry_action_selects_configured_lobby_level(self):
        target = vision.HOTEL_LEVELS[1]
        word = OcrWord(target, x=1300, y=880, width=160, height=40)
        lobby = StubView(
            texts={
                vision.HEADER: vision.HOTEL,
                vision.WEEKLY_REWARD: "每周报酬",
                vision.HOTEL_LAYER_ENTRY: vision.LAYER,
            },
            locs={vision.LEVEL_ENTRY_BOX: (
                OcrWord(vision.LAYER, x=1030, y=880, width=160, height=40),
                word,
            )},
        )
        self.assertEqual(
            vision.entry_action(lobby),
            vision.HotelAction("click", "选择辉煌岁月层级", (1235, 981)),
        )
        action = vision.entry_action(lobby, level=target)
        self.assertEqual(
            (action.kind, action.label, action.point),
            ("click", f"选择{target}", word.center),
        )
        self.assertIsNone(vision.entry_action(
            lobby, level=vision.HOTEL_LEVELS[2],
        ))
        ambiguous = StubView(
            texts={
                vision.HEADER: vision.HOTEL,
                vision.WEEKLY_REWARD: "每周报酬",
                vision.HOTEL_LAYER_ENTRY: "无法识别",
            },
            locs={vision.LEVEL_ENTRY_BOX: (
                OcrWord(vision.LAYER, x=1030, y=880, width=160, height=40),
                word,
            )},
        )
        self.assertIsNone(vision.entry_action(ambiguous))
        self.assertEqual(
            vision.entry_action(ambiguous, level=target).point, word.center,
        )
        self.assertIsNone(vision.entry_action(
            registration_view(level=target, selected="I"), level=target,
        ))

    def test_room_evidence_reads_other_level_hud(self):
        view = room_view(2, 5, "II", level=vision.HOTEL_LEVELS[1])
        self.assertEqual(vision.room_evidence(view), ((2, 5), "II"))
        self.assertEqual(vision.room_level(view), vision.HOTEL_LEVELS[1])
        for level in vision.HOTEL_LEVELS:
            self.assertEqual(
                vision.room_level(room_view(1, 12, "III", level=level)),
                level,
            )
        missing = room_view(1, 12, "I")
        missing.wordmap[vision.ROOM_HUD] = ("进度", "1/12", "难度I")
        missing.texts.pop(vision.ROOM_HUD_LINE, None)
        self.assertIsNone(vision.room_level(missing))

    def test_entry_actions(self):
        interaction = StubView(texts={
            vision.INTERACTION: vision.HOTEL, vision.INTERACTION_KEY: "F",
        })
        self.assertEqual(
            vision.entry_action(interaction),
            vision.HotelAction("press", "进入希尔伯特旅馆", key="f"),
        )
        battle = StubView(texts={
            vision.INTERACTION: "开启战斗", vision.INTERACTION_KEY: "F",
        })
        self.assertEqual(vision.entry_action(battle).kind, "stop")

        unselected = training_page_view()
        action = vision.entry_action(unselected)
        self.assertEqual(
            (action.kind, action.label, action.point),
            ("click", "选择希尔伯特旅馆页签",
             vision.TRAINING_HOTEL_TAB_POINT),
        )

        # The tab subtitle changes before the ordered hotel cards are drawn.
        # No click is proposed in that gap, nor while OCR is still unreadable.
        self.assertIsNone(vision.entry_action(training_page_view(selected=True)))

        selected = training_page_view(selected=True, ready=True)
        action = vision.entry_action(selected)
        self.assertEqual(
            (action.kind, action.label, action.point),
            ("click", "打开希尔伯特旅馆", vision.TRAINING_HOTEL_CARD_POINT),
        )

        hud = StubView()
        action = vision.entry_action(
            hud, hit=lambda key, *a, **k: key in ("menu_anchor", "hud_h", "hud_tab"),
        )
        self.assertEqual(
            (action.kind, action.label, action.key),
            ("press", "打开待办事项", "f2"),
        )
        self.assertIsNone(vision.entry_action(StubView()))

    def test_special_pages_stop_without_proposing_input(self):
        # 战斗失败 now clicks 「终止并结算」 and retries in the engine instead
        # of stopping here; the vision layer only reports pages it owns.
        self.assertIsNone(vision.special_stop(StubView(texts={
            vision.FAILURE_TITLE: "战斗失败",
        })))
        self.assertIn("住宿中止", vision.special_stop(StubView(texts={
            vision.SUMMARY_TITLE: "住宿中止",
        })))
        self.assertIsNone(vision.special_stop(StubView(texts={
            vision.ROOM_TITLE: "纪念品选择",
        })))
        shop = StubView(texts={
            vision.ROOM_TITLE: "商店", vision.SHOP_BUY: "购买",
        })
        self.assertIsNone(vision.special_stop(shop))
        self.assertEqual(
            vision.shop_exit_action(shop),
            vision.HotelAction("press", "离开商店（不购买）", key="esc"),
        )
        self.assertIsNone(vision.shop_exit_action(room_view(1, 3, "I")))
        reshape = StubView(texts={
            vision.ROOM_TITLE: "催化剂重塑",
            vision.CARD_CONFIRM: "确认",
        })
        self.assertIsNone(vision.special_stop(reshape))
        self.assertTrue(vision.reshape_page(reshape))
        reshape_action = vision.reshape_action(reshape)
        self.assertEqual((reshape_action.kind, reshape_action.key), ("press", "f"))
        self.assertEqual(reshape_action.label, "催化剂重塑：按F确认")
        self.assertIsNone(vision.reshape_action(StubView(texts={
            vision.ROOM_TITLE: "催化剂重塑",
        })))
        self.assertFalse(vision.reshape_page(card_view()))
        self.assertIsNone(vision.reshape_action(card_view()))
        self.assertIsNone(vision.special_stop(bonus_modal_view()))
        self.assertIsNone(vision.special_stop(card_view()))
        self.assertIsNone(vision.special_stop(room_view(1, 3, "I")))

    def test_card_action_uses_number_key_then_confirms_gold_button(self):
        unselected = vision.card_action(card_view(selected=False))
        self.assertEqual(
            (unselected.kind, unselected.key), ("press", "2"),
        )
        self.assertEqual(unselected.label, "催化剂选择：按2选择中间卡牌")
        selected = vision.card_action(card_view(selected=True))
        self.assertEqual((selected.kind, selected.key), ("press", "f"))
        souvenir_unselected = vision.card_action(card_view(
            "纪念品选择", selected=False,
        ))
        self.assertEqual(
            (souvenir_unselected.kind, souvenir_unselected.key), ("press", "2"),
        )
        self.assertEqual(
            souvenir_unselected.label, "纪念品选择：按2选择中间卡牌",
        )
        souvenir_selected = vision.card_action(card_view(
            "纪念品选择", selected=True,
        ))
        self.assertEqual(
            (souvenir_selected.kind, souvenir_selected.key), ("press", "f"),
        )
        self.assertEqual(
            souvenir_selected.label, "纪念品选择：确认所选卡牌",
        )
        self.assertIsNone(vision.card_action(card_view(
            title="催化剂重塑", selected=False,
        )))
        self.assertIsNone(vision.card_action(StubView(texts={
            vision.ROOM_TITLE: "催化剂选择", vision.CARD_CONFIRM: "",
        })))

    def test_card_tooltip_is_closed_by_clicking_blank_before_selecting(self):
        view = card_view("催化剂选择", selected=False, tooltip=True)
        self.assertEqual(
            vision.card_tooltip_action(view),
            vision.HotelAction(
                "click", vision.CARD_TOOLTIP_CLOSE_LABEL, (300, 800),
            ),
        )
        action = vision.card_action(view)
        self.assertEqual((action.kind, action.point), ("click", (300, 800)))
        self.assertEqual(action.label, vision.CARD_TOOLTIP_CLOSE_LABEL)
        # A tooltip on another page must not make the card handler click blank.
        self.assertIsNone(vision.card_tooltip_action(StubView(texts={
            vision.ROOM_TITLE: "催化剂重塑",
            vision.CARD_TOOLTIP_HINT: "点击空白处关闭",
        })))
        self.assertEqual(
            vision.card_action(StubView(texts={
                vision.ROOM_TITLE: "催化剂选择",
                vision.CARD_TOOLTIP_HINT: "点击空白处关闭",
                vision.CARD_CONFIRM: "",
            })).label,
            vision.CARD_TOOLTIP_CLOSE_LABEL,
        )

    def test_bonus_modal_supports_decline_single_and_double(self):
        single = vision.lodging_bonus_action(bonus_modal_view(), "single")
        self.assertEqual((single.kind, single.point), ("click", (960, 761)))
        self.assertEqual(single.label, "住宿激励：单倍领取（消耗60精力）")
        double = vision.lodging_bonus_action(bonus_modal_view(), "double")
        self.assertEqual((double.kind, double.point), ("click", (1303, 761)))
        self.assertEqual(double.label, "住宿激励：双倍领取（消耗120精力）")
        action = vision.lodging_bonus_action(bonus_modal_view(), "decline")
        self.assertEqual((action.kind, action.point), ("click", (615, 755)))
        no_abandon = StubView(texts={
            vision.MODAL_TITLE: "住宿激励", vision.MODAL_ABANDON: "单倍领取",
        })
        self.assertIsNone(vision.lodging_bonus_action(no_abandon))
        self.assertIsNone(vision.lodging_bonus_action(
            bonus_modal_view(double=False), "double",
        ))
        self.assertIsNone(vision.lodging_bonus_action(
            bonus_modal_view(single=False), "single",
        ))
        with self.assertRaisesRegex(ValueError, "住宿激励选项无效"):
            vision.lodging_bonus_action(bonus_modal_view(), "other")

    def test_reward_popup_and_settlement_actions(self):
        reward = vision.reward_popup_action(reward_popup_view())
        self.assertEqual((reward.kind, reward.point), ("click", (300, 800)))
        missing_hint = StubView(texts={vision.REWARD_POPUP_TITLE: "已获得"})
        self.assertIsNone(vision.reward_popup_action(missing_hint))

        prompt = vision.settlement_action(settlement_prompt_view(), "reward")
        self.assertEqual((prompt.kind, prompt.key), ("press", "f"))
        checkout = vision.settlement_action(
            settlement_prompt_view(interaction="退房离店"), "exit",
        )
        self.assertEqual((checkout.kind, checkout.key), ("press", "f"))
        exit_prompt_only = vision.settlement_action(StubView(texts={
            vision.SETTLEMENT_INTERACTION: "退房离店",
        }), "exit")
        self.assertEqual((exit_prompt_only.kind, exit_prompt_only.key), ("press", "f"))
        hint_only = vision.settlement_action(
            settlement_prompt_view(interaction=""), "reward",
        )
        self.assertIsNone(hint_only)
        self.assertEqual(
            vision.settlement_action(
                settlement_prompt_view(interaction="单倍领取"), "reward",
            ),
            prompt,
        )
        self.assertNotEqual(
            vision.settlement_action(bonus_modal_view(), "reward"), prompt,
        )
        self.assertIsNone(vision.settlement_action(
            settlement_prompt_view(interaction="退房离店"), "reward",
        ))
        self.assertIsNone(vision.settlement_action(
            settlement_prompt_view(interaction="领取奖励"), "exit",
        ))
        exit_action = vision.settlement_exit_action(settlement_page_view())
        self.assertEqual((exit_action.kind, exit_action.point), ("click", (793, 988)))
        self.assertTrue(vision.returned_home(home_view()))
        self.assertFalse(vision.returned_home(settlement_page_view()))

    def test_reward_card_screen_is_closed_by_blank_click(self):
        # Real frame 2026-12-24 11:38:47: banner 「获得礼宾卡」 in SUMMARY_TITLE
        # and 「点击空白处关闭」 in CARD_TOOLTIP_HINT, with nothing readable in
        # the generic reward-popup bands and no card page title.
        view = reward_card_view()
        action = vision.reward_card_action(view)
        self.assertEqual(
            (action.kind, action.point, action.label),
            ("click", (300, 800), vision.REWARD_CARD_CLOSE_LABEL),
        )
        self.assertEqual(action.label, "关闭获得礼宾卡奖励卡")
        # It must not be mistaken for the card selection or tooltip flows: the
        # screen has no confirm key, so pressing F or 2 would be a guess.
        self.assertIsNone(vision.card_action(view))
        self.assertIsNone(vision.card_tooltip_action(view))
        self.assertFalse(vision.reshape_page(view))
        # The generic 「已获得」 popup matcher also stays quiet on this layout.
        self.assertIsNone(vision.reward_popup_action(view))
        self.assertIsNone(vision.special_stop(view))
        # Both the banner and the hint are required.
        self.assertIsNone(vision.reward_card_action(StubView(texts={
            vision.SUMMARY_TITLE: "获得礼宾卡",
        })))
        self.assertIsNone(vision.reward_card_action(StubView(texts={
            vision.CARD_TOOLTIP_HINT: "点击空白处关闭",
        })))
        self.assertIsNone(vision.reward_card_action(StubView(texts={
            vision.SUMMARY_TITLE: "住宿中止",
            vision.CARD_TOOLTIP_HINT: "点击空白处关闭",
        })))
        self.assertIsNone(vision.reward_card_action(StubView(texts={
            vision.SUMMARY_TITLE: "获得礼宾卡",
            vision.CARD_TOOLTIP_HINT: "点击空白处继续",
        })))

    def test_final_room_targets_world_labels_by_stage(self):
        view = final_target_view("reward")
        view.locs[vision.DOOR_SEARCH] = (
            OcrWord("退房离店", x=809 - 40, y=284 - 15, width=80, height=30),
            OcrWord("住宿激励", x=1074 - 40, y=364 - 15, width=80, height=30),
        )
        self.assertEqual(vision.final_room_target(view, "reward"), (1074, 364))
        self.assertEqual(vision.final_room_target(view, "exit"), (809, 284))
        self.assertIsNone(vision.final_room_target(StubView(), "reward"))
        self.assertIsNone(vision.final_room_target(StubView(locs={
            vision.DOOR_SEARCH: (
                OcrWord("住宿激励", x=900 - 40, y=560, width=80, height=30),
            ),
        }), "reward"))
        with self.assertRaisesRegex(ValueError, "最终房结算阶段无效"):
            vision.final_room_target(view, "other")

        self.assertEqual(vision.final_target_turn(1010)[0], "right_fine")
        self.assertEqual(vision.final_target_turn(1074)[0], "right_small")
        self.assertEqual(vision.final_target_turn(900)[0], "left_fine")
        self.assertEqual(vision.final_target_turn(809)[0], "left_small")
        self.assertEqual(vision.final_target_turn(960), ("w", "靠近最终房交互点", None))
        self.assertEqual(vision.final_target_turn(1300)[0], "right")
        self.assertEqual(vision.final_target_turn(600)[0], "left")
        self.assertLess(vision.final_target_turn(809)[2], 0)
        self.assertGreater(vision.final_target_turn(1074)[2], 0)

    def test_hourglass_targets_the_floating_badge_and_aims_at_the_centre(self):
        # Real 1920x1080 sample 40.png: the room is 5/12, the hourglass
        # carries a floating 「精英战斗」 badge at x=802 (the glass itself is
        # at x~807), so steering onto the badge lands on the hourglass.
        view = room_view(5, 12, "I", doors=(802,), prompt=False, boss_hint=True)
        self.assertEqual(vision.hourglass_target(view), (802, 315))
        self.assertIsNone(vision.hourglass_target(StubView()))
        # Template 60 (F prompt visible): the badge has risen and grown to
        # 135x44 px, just past the door recognizer's 130 px width cap.  It
        # must still be recognised as the hourglass target, while the door
        # recognizer's own bounds stay unchanged.
        close = StubView(locs={vision.DOOR_SEARCH: (
            OcrWord("精英战斗", 716, 84, 135, 44),
        )})
        self.assertEqual(vision.hourglass_target(close), (784, 106))
        self.assertEqual(vision.door_choices(close), (None, None))
        self.assertEqual(vision.hourglass_turn(960), ("w", "靠近沙漏", None))
        self.assertEqual(vision.hourglass_turn(1000), ("w", "靠近沙漏", None))
        self.assertEqual(vision.hourglass_turn(1010)[0], "right_fine")
        self.assertEqual(vision.hourglass_turn(1074)[0], "right_small")
        self.assertEqual(vision.hourglass_turn(900)[0], "left_fine")
        self.assertEqual(vision.hourglass_turn(809)[0], "left_small")
        self.assertEqual(vision.hourglass_turn(1300)[0], "right")
        self.assertEqual(vision.hourglass_turn(600)[0], "left")
        self.assertEqual(vision.hourglass_turn(1074)[1], "转向对准沙漏")
        self.assertLess(vision.hourglass_turn(809)[2], 0)
        self.assertGreater(vision.hourglass_turn(1074)[2], 0)
        self.assertEqual(
            vision.hourglass_turn(1035)[2], vision.DOOR_TURN_PROBE_COUNTS,
        )
        self.assertEqual(vision.hourglass_turn(1035, 0.125)[2], 510)

    def test_battle_result_banner(self):
        def result(text):
            return vision.battle_result(StubView(texts={vision.BATTLE_RESULT: text}))

        self.assertEqual(result("战斗胜利"), "victory")
        self.assertEqual(result("战斗失败"), "defeat")
        self.assertEqual(result("住宿中止"), "aborted")
        self.assertIsNone(result("选择一扇门"))

    def _door_template_frame(self):
        path = Path(__file__).resolve().parent / "images" / "hotel_door_36.png"
        frame = cv2.imread(str(path))
        self.assertIsNotNone(frame)
        self.assertEqual(frame.shape[:2], (1080, 1920))
        return frame

    def _top_door_template_frame(self):
        path = Path(__file__).resolve().parent / "images" / "hotel_door_41_top.png"
        crop = cv2.imread(str(path))
        self.assertIsNotNone(crop)
        self.assertEqual(crop.shape[:2], (150, 170))
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        frame[40:190, 760:930] = crop
        return frame

    def test_door_icon_template_finds_the_battle_door_without_ocr_label(self):
        target = vision.door_target(StubView(frame=self._door_template_frame()))
        self.assertIsNotNone(target)
        self.assertLessEqual(abs(target[0] - 916), 6)
        self.assertLessEqual(abs(target[1] - 348), 6)

    def test_door_target_accepts_battle_label_high_in_the_frame(self):
        label = OcrWord("战斗", 812, 121, 58, 36)
        view = StubView(locs={vision.DOOR_SEARCH: (label,)})
        self.assertEqual(vision.door_target(view), label.center)

    def test_door_icon_template_finds_top_battle_door_from_template_41(self):
        view = StubView(frame=self._top_door_template_frame())
        target = vision.door_target(view)
        self.assertIsNotNone(target)
        self.assertLessEqual(abs(target[0] - 839), 6)
        self.assertLessEqual(abs(target[1] - 90), 6)

    def test_door_icon_template_does_not_override_excluded_door_label(self):
        event_label = OcrWord("随机事件", x=850, y=360, width=130, height=30)
        view = StubView(
            locs={vision.DOOR_SEARCH: (event_label,)},
            frame=self._door_template_frame(),
        )
        self.assertIsNone(vision.door_target(view))

    def test_door_icon_template_keeps_allowed_battle_door_variants(self):
        hard_label = OcrWord("战斗·困难", x=850, y=360, width=130, height=30)
        view = StubView(
            locs={vision.DOOR_SEARCH: (hard_label,)},
            frame=self._door_template_frame(),
        )
        self.assertEqual(vision.door_target(view), hard_label.center)

    def test_non_battle_side_doors_are_not_selected(self):
        for label in ("随机事件", "恢复生命值", "休息"):
            word = OcrWord(label, x=840, y=300, width=120, height=30)
            view = StubView(locs={vision.DOOR_SEARCH: (word,)})
            self.assertIsNone(vision.door_target(view), label)

    def test_noisy_far_battle_label_is_still_a_battle_door(self):
        # 远端门牌只有约 18x12，转向时 OCR 会多读一个字或读错一个字；
        # 日志里的真实候选是「战斗用」「战汁」「融斗困推」。
        for text, width in (("战斗用", 39), ("战汁", 19), ("融斗困推", 39)):
            word = OcrWord(text, x=1000, y=400, width=width, height=12)
            view = StubView(locs={vision.DOOR_SEARCH: (word,)})
            self.assertEqual(vision.door_target(view), word.center, text)
            self.assertEqual(
                vision.door_choice_details(view), (word.center, None, True), text,
            )

    def test_supply_shop_is_a_fallback_only_without_a_battle_door(self):
        shop = OcrWord("补给商店", x=840, y=300, width=120, height=30)
        view = StubView(locs={vision.DOOR_SEARCH: (shop,)})
        self.assertEqual(vision.door_target(view), shop.center)

        other_shop = OcrWord("补给商店", x=1120, y=300, width=120, height=30)
        view = StubView(locs={vision.DOOR_SEARCH: (other_shop, shop)})
        self.assertEqual(vision.door_target(view), shop.center)

        # A supply-shop label beside the battle template must never turn the
        # shop icon into a battle door; it remains the shop fallback.
        view = StubView(
            locs={vision.DOOR_SEARCH: (shop,)},
            frame=self._door_template_frame(),
        )
        self.assertEqual(vision.door_target(view), shop.center)

    def test_truncated_supply_shop_label_is_still_a_fallback(self):
        for text in ("补给高", "补给"):
            shop = OcrWord(text, x=840, y=300, width=120, height=30)
            view = StubView(locs={vision.DOOR_SEARCH: (shop,)})
            self.assertEqual(vision.door_target(view), shop.center, text)

    def test_supply_label_suppresses_a_distant_battle_template_icon(self):
        # A shop NPC can have an overhead icon that matches the battle badge
        # template.  Once the shop label is readable, a template-only icon
        # must not be promoted to a battle door even when it is too far away
        # from the label for the old nearby-label rejection.
        shop = OcrWord("补给商店", x=1120, y=300, width=120, height=30)
        view = StubView(
            locs={vision.DOOR_SEARCH: (shop,)},
            frame=self._door_template_frame(),
        )
        self.assertEqual(vision.door_choices(view), (None, shop.center))
        self.assertEqual(vision.door_target(view), shop.center)
        self.assertIsNone(vision.door_target(view, allow_supply=False))

    def test_door_choices_keeps_battle_and_supply_targets_separate(self):
        shop = OcrWord("补给商店", x=1120, y=300, width=120, height=30)
        battle = OcrWord("战斗", x=860, y=300, width=80, height=30)
        view = StubView(locs={vision.DOOR_SEARCH: (shop, battle)})
        self.assertEqual(
            vision.door_choices(view), (battle.center, shop.center),
        )
        self.assertEqual(vision.door_target(view), battle.center)

    def test_supply_shop_fallback_can_be_disabled_while_approaching(self):
        shop = OcrWord("补给商店", x=840, y=300, width=120, height=30)
        battle = OcrWord("战斗", x=880, y=300, width=80, height=30)
        shop_only = StubView(locs={vision.DOOR_SEARCH: (shop,)})
        self.assertEqual(vision.door_target(shop_only), shop.center)
        self.assertIsNone(vision.door_target(shop_only, allow_supply=False))
        both = StubView(locs={vision.DOOR_SEARCH: (shop, battle)})
        self.assertEqual(
            vision.door_target(both, allow_supply=False), battle.center,
        )

    def test_elite_battle_door_label_is_still_accepted(self):
        elite = OcrWord("精英战斗", x=960, y=300, width=110, height=30)
        view = StubView(locs={vision.DOOR_SEARCH: (elite,)})
        self.assertEqual(vision.door_target(view), elite.center)

    def test_far_away_door_label_is_found_by_tiled_ocr_fallback(self):
        # Template 61 (1920x1080): both doors are far away and OCR over the
        # whole DOOR_SEARCH reads no door label at all.  Splitting the same
        # area into tiles finds the tiny 「战斗」 label around (1037, 441).
        far = OcrWord("战斗", x=1019, y=428, width=18, height=12)
        view = StubView(locs={vision.DOOR_SEARCH_TILES[5]: (far,)})
        self.assertEqual(
            vision.door_choice_details(view), (far.center, None, True),
        )
        self.assertEqual(vision.door_target(view), far.center)
        # Nothing in any tile still means "no door", never a guessed target.
        empty = StubView(locs={vision.DOOR_SEARCH_TILES[5]: ()})
        self.assertEqual(vision.door_choices(empty), (None, None))

    def test_far_away_door_label_is_retried_with_a_shifted_tile_crop(self):
        # Template 61: at some camera positions the base tiled crop reads
        # nothing at all, while the same tile a few pixels lower still reads
        # the tiny 「战斗」.  A miss must retry the tiles with the shifted crop.
        far = OcrWord("战斗", x=1019, y=428, width=18, height=12)
        offset_x, offset_y = vision.DOOR_SEARCH_TILE_RETRY_OFFSETS[0]
        tile = vision.DOOR_SEARCH_TILES[5]
        shifted = (
            tile[0] + offset_x, tile[1] + offset_y,
            tile[2] + offset_x, tile[3] + offset_y,
        )
        view = StubView(locs={shifted: (far,)})
        self.assertEqual(
            vision.door_choice_details(view), (far.center, None, True),
        )
        self.assertEqual(vision.door_target(view), far.center)
        # The base pass still wins: when it reads the label, the shifted crop
        # is never requested.
        calls = []

        class RecordingView(StubView):
            def locate(self, box, *, scale=None, threshold=None):
                calls.append(tuple(box))
                return super().locate(box, scale=scale, threshold=threshold)

        base = RecordingView(locs={vision.DOOR_SEARCH_TILES[5]: (far,)})
        self.assertEqual(vision.door_target(base), far.center)
        self.assertNotIn(shifted, calls)

    def test_tiled_door_scan_is_skipped_once_a_battle_label_is_read(self):
        calls = []

        class RecordingView(StubView):
            def locate(self, box, *, scale=None, threshold=None):
                calls.append(tuple(box))
                return super().locate(box, scale=scale, threshold=threshold)

        normal = OcrWord("战斗", x=860, y=300, width=80, height=30)
        view = RecordingView(locs={vision.DOOR_SEARCH: (normal,)})
        self.assertEqual(vision.door_target(view), normal.center)
        self.assertEqual(calls, [tuple(vision.DOOR_SEARCH)])

    def test_tiled_door_scan_reads_below_the_default_threshold(self):
        # After a turn the distant badge is read as 「战斗用」 with score 0.57,
        # 「战汁」 with 0.63 or 「融斗困推」 with 0.70.  The default 0.80 pass
        # drops those, so the tiled fallback must ask for a lower threshold.
        seen = []

        class RecordingView(StubView):
            def locate(self, box, *, scale=None, threshold=None):
                seen.append((tuple(box), threshold))
                return super().locate(box, scale=scale, threshold=threshold)

        noisy = OcrWord("战斗用", x=1055, y=403, width=39, height=12)
        view = RecordingView(locs={vision.DOOR_SEARCH_TILES[5]: (noisy,)})
        self.assertEqual(
            vision.door_choice_details(view), (noisy.center, None, True),
        )
        self.assertEqual(seen[0], (tuple(vision.DOOR_SEARCH), None))
        tiles = {tuple(tile) for tile in vision.DOOR_SEARCH_TILES}
        tile_thresholds = {
            threshold for box, threshold in seen if box in tiles
        }
        self.assertEqual(tile_thresholds, {vision.DOOR_LABEL_TILE_THRESHOLD})


    def _waypoint_view(self, *words):
        return StubView(locs={vision.FIFTH_ROOM_WAYPOINT_SEARCH: tuple(words)})

    def test_fifth_room_waypoint_reads_the_lodging_reward_label(self):
        # Real frame (ok_templates/62.png): 住宿激励 at 1024,470 46x18.
        label = OcrWord(
            vision.FINAL_REWARD_LABEL, x=1024, y=470, width=46, height=18,
        )
        self.assertEqual(
            vision.fifth_room_waypoint(self._waypoint_view(label)),
            (1047, 479),
        )

    def test_fifth_room_waypoint_prefers_the_label_closest_to_the_centre(self):
        far = OcrWord(
            vision.FINAL_REWARD_LABEL, x=400, y=470, width=46, height=18,
        )
        near = OcrWord(
            vision.FINAL_REWARD_LABEL, x=930, y=470, width=46, height=18,
        )
        self.assertEqual(
            vision.fifth_room_waypoint(self._waypoint_view(far, near)),
            (953, 479),
        )

    def test_fifth_room_waypoint_rejects_other_labels_and_out_of_range_words(self):
        cases = (
            OcrWord("战斗", x=1024, y=470, width=46, height=18),
            OcrWord(vision.FINAL_REWARD_LABEL, x=1024, y=40, width=46, height=18),
            OcrWord(vision.FINAL_REWARD_LABEL, x=1024, y=700, width=46, height=18),
            OcrWord(vision.FINAL_REWARD_LABEL, x=1024, y=470, width=400, height=18),
            OcrWord(vision.FINAL_REWARD_LABEL, x=1024, y=470, width=46, height=8),
        )
        for word in cases:
            with self.subTest(word=word.text, y=word.y):
                self.assertIsNone(
                    vision.fifth_room_waypoint(self._waypoint_view(word)),
                )

    def test_fifth_room_waypoint_ignores_words_outside_its_search_box(self):
        # A label seen through DOOR_SEARCH is a door candidate, not a waypoint.
        view = StubView(locs={
            vision.DOOR_SEARCH: (
                OcrWord(vision.FINAL_REWARD_LABEL, x=1024, y=470,
                        width=46, height=18),
            ),
        })
        self.assertIsNone(vision.fifth_room_waypoint(view))


class FakeSession:
    def __init__(self):
        self.time = 0.0
        self.actions = []
        self.logs = []
        self.saved = []
        self.task = Mock()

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

    def mouse_down(self, key="left"):
        self.actions.append(("mouse_down", key))

    def mouse_up(self, key="left"):
        self.actions.append(("mouse_up", key))

    def lock_target(self):
        self.actions.append(("lock",))

    def right_click(self):
        self.actions.append(("right_click",))

    def log(self, message):
        self.logs.append(message)

    def save(self, frame, tag):
        self.saved.append(tag)

    def _ensure_running(self):
        pass


def _clicks(session):
    return [action for action in session.actions if action[0] == "click"]


class TestHotelEngine(unittest.TestCase):
    def fake_turn(self, task, session, guard, direction, feature="旅馆", step=None):
        guard()
        session.actions.append(("turn", direction))

    def test_invalid_reward_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "旅馆结算奖励设置无效"):
            HotelEngine(FakeSession(), reward="other")

    def _shop_scan_engine(self):
        session = FakeSession()
        engine = HotelEngine(
            session, reader=lambda frame: StubView(),
            hit_factory=lambda f: None,
        )
        engine.register_sent = True
        engine.expected_tier = "I"
        engine.last_progress = (1, 3)
        return session, engine

    @staticmethod
    def _supply_room(shop_x=vision.DOOR_AIM_X):
        view = room_view(1, 3, "I", prompt=True, doors=())
        view.locs[vision.DOOR_SEARCH] = (
            OcrWord("补给商店", x=shop_x - 60, y=300, width=120, height=30),
        )
        return view

    def test_entry_flow_walks_rooms_and_hands_off_to_combat(self):
        session = FakeSession()

        def reader(frame):
            clicks = len(_clicks(session))
            if not any(a == ("press", "f2") for a in session.actions):
                return StubView()
            if clicks == 0:
                return training_page_view()
            if clicks == 1:
                return training_page_view(selected=True, ready=True)
            if clicks == 2:
                if ("press", "f") not in session.actions:
                    return entry_prompt_view()
                return StubView(texts={
                    vision.HEADER: vision.HOTEL,
                    vision.HOTEL_LAYER_ENTRY: vision.LAYER,
                    vision.WEEKLY_REWARD: "每周报酬",
                })
            if clicks == 3:
                return registration_view(selected="II")
            if clicks == 4:
                return registration_view(selected="I")
            downs = sum(1 for a in session.actions if a == ("down", "w"))
            ups = sum(1 for a in session.actions if a == ("up", "w"))
            turns = sum(1 for a in session.actions if a[0] == "turn")
            if downs == 0:
                return room_view(1, 3, "I", doors=(vision.DOOR_AIM_X,))
            if downs == 1:
                if ups == 0:
                    return room_view(2, 3, "I", doors=(1190,))
                if turns == 0:
                    return room_view(2, 3, "I", doors=(1190,))
                return room_view(2, 3, "I", doors=(vision.DOOR_AIM_X,))
            return room_view(3, 3, "I", prompt=False, start=True)

        combat = Mock()
        combat.run.return_value = SimpleNamespace(
            ok=False, message="测试用战斗停止。",
            frame=np.zeros((1080, 1920, 3), dtype=np.uint8),
        )
        engine = HotelEngine(
            session, mode="lowest", reader=reader,
            hit_factory=lambda f: world_hit,
            combat_factory=lambda s: combat,
        )
        with patch.object(hotel_engine, "turn_view", side_effect=self.fake_turn):
            result = engine.run()
        self.assertFalse(result.ok)
        self.assertEqual(result.message, "测试用战斗停止。")
        self.assertEqual(result.rooms, ((1, 3), (2, 3), (3, 3)))
        clicks = _clicks(session)
        self.assertEqual([c[1:] for c in clicks], [
            vision.TRAINING_HOTEL_TAB_POINT, vision.TRAINING_HOTEL_CARD_POINT,
            (1235, 981),
            (vision.DIFFICULTY_CENTERS[0], vision.DIFFICULTY_Y),
            vision.REGISTER_BUTTON_CLICK,
        ])
        self.assertEqual([a for a in session.actions if a[0] == "turn"],
                         [("turn", "right_small")])
        self.assertEqual(sum(a == ("down", "w") for a in session.actions), 2)
        self.assertEqual(sum(a == ("up", "w") for a in session.actions), 2)
        self.assertEqual(
            [a for a in session.actions if a[0] == "press"],
            [("press", "f2"), ("press", "f"), ("press", "f")],
        )
        self.assertEqual(
            [a for a in session.actions if a[0] in ("down", "up")][-1],
            ("up", "w"),
        )
        self.assertIn("stop", session.saved)
        combat.run.assert_called_once()

    def test_open_world_start_opens_training_panel_and_selects_hotel_tab(self):
        session = FakeSession()
        open_world = StubView()
        terminal = StubView(texts={vision.SUMMARY_TITLE: "住宿中止"})
        views = [
            open_world, open_world,
            training_page_view(), training_page_view(),
            terminal,
        ]

        def reader(frame):
            return views.pop(0) if views else terminal

        def hit_factory(frame):
            return world_hit

        engine = HotelEngine(
            session, mode="lowest", reader=reader, hit_factory=hit_factory,
        )
        result = engine.run()
        self.assertFalse(result.ok)
        self.assertEqual(session.actions[:2], [
            ("press", "f2"),
            ("click", *vision.TRAINING_HOTEL_TAB_POINT),
        ])
        self.assertIn("住宿中止", result.message)

    def test_arrival_hud_after_hotel_card_does_not_press_f2_again(self):
        """The landing HUD still matches world_hit; it must wait for the prompt."""
        session = FakeSession()
        arrival_started = {}

        def reader(frame):
            if not any(a == ("press", "f2") for a in session.actions):
                return StubView()  # open-world HUD
            clicks = len(_clicks(session))
            if clicks == 0:
                return training_page_view()
            if clicks == 1:
                return training_page_view(selected=True, ready=True)
            if ("press", "f") not in session.actions:
                started = arrival_started.setdefault("at", session.time)
                if session.time - started < 3.0:
                    return StubView()  # still the world HUD while teleporting
                return entry_prompt_view()
            return StubView(texts={vision.SUMMARY_TITLE: "住宿中止"})

        engine = HotelEngine(
            session, mode="lowest", reader=reader,
            hit_factory=lambda frame: world_hit,
        )
        result = engine.run()
        self.assertFalse(result.ok)
        self.assertIn("住宿中止", result.message)
        self.assertEqual(session.actions, [
            ("press", "f2"),
            ("click", *vision.TRAINING_HOTEL_TAB_POINT),
            ("click", *vision.TRAINING_HOTEL_CARD_POINT),
            ("press", "f"),
        ])
        self.assertGreaterEqual(session.time - arrival_started["at"], 3.0)

    def test_hotel_tab_waits_for_cards_before_clicking(self):
        session = FakeSession()
        selected_at = {}

        def reader(frame):
            if not any(a == ("press", "f2") for a in session.actions):
                return StubView()
            clicks = len(_clicks(session))
            if clicks == 0:
                return training_page_view()
            if clicks == 1:
                # Subtitle is selected first; cards render only after a delay.
                started = selected_at.setdefault("at", session.time)
                if session.time - started < 2.0:
                    return training_page_view(selected=True)
                return training_page_view(selected=True, ready=True)
            return StubView(texts={vision.SUMMARY_TITLE: "住宿中止"})

        engine = HotelEngine(
            session, mode="lowest", reader=reader,
            hit_factory=lambda frame: world_hit,
        )
        result = engine.run()
        self.assertFalse(result.ok)
        self.assertIn("住宿中止", result.message)
        self.assertEqual(session.actions, [
            ("press", "f2"),
            ("click", *vision.TRAINING_HOTEL_TAB_POINT),
            ("click", *vision.TRAINING_HOTEL_CARD_POINT),
        ])
        self.assertGreaterEqual(session.time - selected_at["at"], 2.0)

    def test_training_panel_open_stops_after_bounded_retries(self):
        session = FakeSession()
        engine = HotelEngine(
            session, mode="lowest", reader=lambda frame: StubView(),
            hit_factory=lambda frame: world_hit,
        )
        result = engine.run()
        self.assertFalse(result.ok)
        self.assertIn("打开待办事项后页面未切换", result.message)
        self.assertEqual(
            session.actions,
            [("press", "f2")] * hotel_engine.MAX_TRAINING_PANEL_PRESSES,
        )

    def test_hotel_card_click_stops_after_bounded_retries_when_page_stays(self):
        session = FakeSession()

        def reader(frame):
            if not any(a == ("press", "f2") for a in session.actions):
                return StubView()
            if not _clicks(session):
                return training_page_view()
            return training_page_view(selected=True, ready=True)

        engine = HotelEngine(
            session, mode="lowest", reader=reader,
            hit_factory=lambda frame: world_hit,
        )
        result = engine.run()
        self.assertEqual(session.actions, [
            ("press", "f2"),
            ("click", *vision.TRAINING_HOTEL_TAB_POINT),
            *([("click", *vision.TRAINING_HOTEL_CARD_POINT)]
              * hotel_engine.MAX_TRAINING_CARD_CLICKS),
        ])
        self.assertFalse(result.ok)
        self.assertIn("点击希尔伯特旅馆卡片后页面未切换", result.message)

    def test_room_start_accepts_later_room_short_hint_but_still_requires_f(self):
        self.assertTrue(HotelEngine._room_start(room_view(
            2, 3, "I", prompt=False, start=True, start_hint="开启战斗",
        )))
        self.assertTrue(HotelEngine._room_start(room_view(
            2, 3, "I", prompt=False, start=True,
        )))
        view = room_view(
            2, 3, "I", prompt=False, start=True, start_hint="开启战斗",
        )
        view.texts[vision.INTERACTION_KEY] = ""
        self.assertFalse(HotelEngine._room_start(view))

    def test_red_hourglass_long_hint_reads_past_old_crop_and_walks_to_f(self):
        self.assertTrue(vision._tier_from_ocr("摩登时代层级难度I"))
        room = room_view(
            5, 12, "I", doors=(vision.HOURGLASS_AIM_X,), prompt=False, boss_hint=True,
        )
        self.assertTrue(vision.ROOM_START_HINT[2] >= 510)
        self.assertTrue(vision.room_start_hint(room).endswith("开启战斗"))
        self.assertEqual(vision.room_evidence(room), ((5, 12), "I"))
        session = FakeSession()

        def reader(frame):
            if any(a == ("down", "w") for a in session.actions):
                return room_view(5, 12, "I", prompt=False, start=True)
            return room

        combat = Mock()
        combat.run.return_value = SimpleNamespace(
            ok=False, message="红沙漏测试战斗停止。",
            frame=np.zeros((1080, 1920, 3), dtype=np.uint8),
        )
        engine = HotelEngine(
            session, reader=reader, hit_factory=lambda f: None,
            combat_factory=lambda s: combat,
        )
        with patch.object(hotel_engine, "turn_view", side_effect=self.fake_turn):
            result = engine.run()
        self.assertEqual(result.message, "红沙漏测试战斗停止。")
        self.assertEqual(
            [a for a in session.actions if a[0] in ("down", "up")],
            [("down", "w"), ("up", "w")],
        )
        self.assertEqual([a for a in session.actions if a[0] == "press"], [("press", "f")])
        combat.run.assert_called_once()

    def test_short_battle_hint_in_a_later_room_still_presses_f(self):
        session = FakeSession()
        combat = Mock()
        combat.run.return_value = SimpleNamespace(
            ok=False, message="测试用战斗停止。", frame=None,
        )
        engine = HotelEngine(
            session, mode="lowest",
            reader=lambda frame: room_view(
                2, 3, "I", prompt=False, start=True, start_hint="开启战斗",
            ),
            hit_factory=lambda f: None,
            combat_factory=lambda s: combat,
        )
        result = engine.run()
        self.assertFalse(result.ok)
        self.assertEqual(result.message, "测试用战斗停止。")
        self.assertEqual(
            [a for a in session.actions if a[0] == "press"], [("press", "f")],
        )
        combat.run.assert_called_once()

    def test_combat_hud_after_room_entry_takes_over_without_pressing_f(self):
        session = FakeSession()
        combat_frame = np.full((1080, 1920, 3), 33, dtype=np.uint8)
        combat = Mock()
        combat.run.return_value = SimpleNamespace(
            ok=False, message="测试用战斗停止。", frame=None,
        )
        engine = HotelEngine(
            session, mode="lowest",
            reader=lambda frame: StubView(frame=combat_frame),
            hit_factory=lambda f: None,
            combat_factory=lambda s: combat,
        )
        engine.register_sent = True
        engine.expected_tier = "I"
        engine.last_progress = (1, 3)
        with patch.object(hotel_engine, "find_combat_hud", return_value=object()):
            result = engine.run()
        self.assertFalse(result.ok)
        self.assertEqual(result.message, "测试用战斗停止。")
        self.assertEqual(
            [a for a in session.actions if a[0] == "press"], [],
        )
        combat.run.assert_called_once()

    def test_team_setup_applies_recommended_team_then_registers(self):
        session = FakeSession()
        apply_word = OcrWord("应用", x=1210, y=550, width=48, height=24)

        def reader(frame):
            clicks = len(_clicks(session))
            if clicks == 0:
                return registration_view(
                    selected="I", button="配置阵容", team_empty=True,
                )
            if clicks == 1:
                return StubView(locs={vision.RECOMMENDED_ACTIONS: (
                    OcrWord("缺少主控", x=1180, y=350, width=120, height=24),
                    apply_word,
                )})
            if clicks == 2:
                return registration_view(selected="I")
            return StubView(texts={vision.MODAL_TITLE: "客房寻珍"})

        engine = HotelEngine(
            session, mode="lowest", reader=reader,
            hit_factory=lambda f: None, combat_factory=lambda s: Mock(),
        )
        result = engine.run()
        self.assertFalse(result.ok)
        self.assertIn("客房寻珍", result.message)
        self.assertEqual(
            [click[1:] for click in _clicks(session)],
            [
                vision.RECOMMENDED_TAB_POINT,
                apply_word.center,
                vision.REGISTER_BUTTON_CLICK,
            ],
        )

    def test_team_setup_never_repeats_tab_or_apply_while_page_stays(self):
        for stuck_at in ("tab", "apply"):
            with self.subTest(stuck_at=stuck_at):
                session = FakeSession()
                apply_word = OcrWord("应用", x=1210, y=550, width=48, height=24)

                def reader(frame, stuck_at=stuck_at):
                    clicks = len(_clicks(session))
                    if clicks == 0:
                        return registration_view(
                            selected="I", button="配置阵容", team_empty=True,
                        )
                    if stuck_at == "tab":
                        return registration_view(
                            selected="I", button="配置阵容", team_empty=True,
                        )
                    return StubView(locs={vision.RECOMMENDED_ACTIONS: (apply_word,)})

                engine = HotelEngine(
                    session, mode="lowest", reader=reader,
                    hit_factory=lambda f: None, combat_factory=lambda s: Mock(),
                )
                result = engine.run()
                self.assertFalse(result.ok)
                expected = (
                    [vision.RECOMMENDED_TAB_POINT] if stuck_at == "tab"
                    else [vision.RECOMMENDED_TAB_POINT, apply_word.center]
                )
                self.assertEqual(
                    [click[1:] for click in _clicks(session)], expected,
                )
                self.assertIn("未重复点击", result.message)

    def test_registration_click_retries_when_page_stays_after_click(self):
        session = FakeSession()

        def reader(frame):
            if len(_clicks(session)) < 2:
                return registration_view(selected="III")
            return StubView(texts={vision.SUMMARY_TITLE: "住宿中止"})

        engine = HotelEngine(
            session, mode="III", reader=reader,
            hit_factory=lambda f: None, combat_factory=lambda s: Mock(),
        )
        result = engine.run()
        self.assertFalse(result.ok)
        self.assertIn("住宿中止", result.message)
        self.assertEqual(
            [click[1:] for click in _clicks(session)],
            [vision.REGISTER_BUTTON_CLICK, vision.REGISTER_BUTTON_CLICK],
        )
        self.assertEqual(engine.actions, 2)

    def test_registration_click_retries_are_bounded(self):
        session = FakeSession()
        engine = HotelEngine(
            session, mode="III",
            reader=lambda frame: registration_view(selected="III"),
            hit_factory=lambda f: None, combat_factory=lambda s: Mock(),
        )
        result = engine.run()
        self.assertFalse(result.ok)
        self.assertIn("登记入住连续点击后页面仍未切换", result.message)
        self.assertEqual(
            [click[1:] for click in _clicks(session)],
            [vision.REGISTER_BUTTON_CLICK] * hotel_engine.MAX_REGISTER_CLICKS,
        )
        self.assertEqual(engine.actions, hotel_engine.MAX_REGISTER_CLICKS)

    def test_registration_loading_screen_does_not_repeat_the_click(self):
        session = FakeSession()

        def reader(frame):
            if not _clicks(session):
                return registration_view(selected="III")
            if session.time < 15.0:
                return StubView()
            return StubView(texts={vision.SUMMARY_TITLE: "住宿中止"})

        engine = HotelEngine(
            session, mode="III", reader=reader,
            hit_factory=lambda f: None, combat_factory=lambda s: Mock(),
        )
        result = engine.run()
        self.assertFalse(result.ok)
        self.assertIn("住宿中止", result.message)
        self.assertEqual(len(_clicks(session)), 1)

    def test_registration_transition_timeout_stops_after_one_click(self):
        session = FakeSession()

        def reader(frame):
            if not _clicks(session):
                return registration_view(selected="III")
            return StubView()

        engine = HotelEngine(
            session, mode="III", reader=reader,
            hit_factory=lambda f: None, combat_factory=lambda s: Mock(),
        )
        result = engine.run()
        self.assertFalse(result.ok)
        self.assertIn("登记入住后页面未进入房间", result.message)
        self.assertEqual(len(_clicks(session)), 1)

    def test_registration_timeout_does_not_fire_after_first_room(self):
        session = FakeSession()
        combat_done = {"value": False}

        def reader(frame):
            if not combat_done["value"]:
                return room_view(
                    1, 3, "I", prompt=False, start=True, start_hint="开启战斗",
                )
            if session.time < 30.0:
                return StubView()
            return StubView(texts={vision.SUMMARY_TITLE: "住宿中止"})

        def run_combat():
            combat_done["value"] = True
            session.time += 26.0
            return SimpleNamespace(ok=True, message="", frame=None)

        combat = Mock()
        combat.run.side_effect = run_combat
        engine = HotelEngine(
            session, mode="lowest", reader=reader,
            hit_factory=lambda f: None, combat_factory=lambda s: combat,
        )
        engine.register_sent = True
        engine._register_clicked_at = 0.0
        engine._register_clicks = 1
        engine.expected_tier = "I"
        result = engine.run()
        self.assertFalse(result.ok)
        self.assertIn("住宿中止", result.message)
        self.assertNotIn("登记入住后页面未进入房间", result.message)
        self.assertEqual(result.rooms, ((1, 3),))
        self.assertIsNone(engine._register_clicked_at)
        self.assertEqual(engine._register_clicks, 0)
        combat.run.assert_called_once()

    def test_team_setup_uses_configured_recommended_row(self):
        session = FakeSession()
        first = OcrWord("应用", x=1210, y=330, width=48, height=24)
        second = OcrWord("应用", x=1210, y=550, width=48, height=24)

        def reader(frame):
            clicks = len(_clicks(session))
            if clicks == 0:
                return registration_view(
                    selected="I", button="配置阵容", team_empty=True,
                )
            if clicks == 1:
                return StubView(locs={vision.RECOMMENDED_ACTIONS: (first, second)})
            if clicks == 2:
                return registration_view(selected="I")
            return StubView(texts={vision.MODAL_TITLE: "客房寻珍"})

        engine = HotelEngine(
            session, mode="lowest", team=2, reader=reader,
            hit_factory=lambda f: None, combat_factory=lambda s: Mock(),
        )
        result = engine.run()
        self.assertFalse(result.ok)
        self.assertIn("客房寻珍", result.message)
        self.assertEqual(
            [click[1:] for click in _clicks(session)],
            [
                vision.RECOMMENDED_TAB_POINT,
                second.center,
                vision.REGISTER_BUTTON_CLICK,
            ],
        )

    def test_level_switch_returns_to_lobby_selects_target_and_registers(self):
        target = vision.HOTEL_LEVELS[1]
        target_word = OcrWord(target, x=1290, y=880, width=170, height=40)
        session = FakeSession()

        def reader(frame):
            clicks = len(_clicks(session))
            if clicks == 0:
                return registration_view(level=vision.LAYER, selected="III")
            if clicks == 1:
                return StubView(
                    texts={
                        vision.HEADER: vision.HOTEL,
                        vision.WEEKLY_REWARD: "每周报酬",
                        vision.HOTEL_LAYER_ENTRY: vision.LAYER,
                    },
                    locs={vision.LEVEL_ENTRY_BOX: (
                        OcrWord(vision.LAYER, x=1020, y=880, width=170, height=40),
                        target_word,
                    )},
                )
            if clicks == 2:
                return registration_view(level=target, selected="I")
            return StubView(texts={vision.MODAL_TITLE: "客房寻珍"})

        engine = HotelEngine(
            session, mode="lowest", level=target, reader=reader,
            hit_factory=lambda f: None, combat_factory=lambda s: Mock(),
        )
        result = engine.run()
        self.assertFalse(result.ok)
        self.assertIn("客房寻珍", result.message)
        self.assertEqual(
            [click[1:] for click in _clicks(session)],
            [
                vision.LEVEL_BACK_POINT,
                target_word.center,
                vision.REGISTER_BUTTON_CLICK,
            ],
        )

    def test_level_switch_times_out_when_lobby_never_returns(self):
        session = FakeSession()
        engine = HotelEngine(
            session, mode="lowest", level=vision.HOTEL_LEVELS[1],
            reader=lambda frame: registration_view(
                level=vision.LAYER, selected="III",
            ),
            hit_factory=lambda f: None,
        )
        result = engine.run()
        self.assertFalse(result.ok)
        self.assertIn("页面未返回大厅", result.message)
        self.assertEqual(
            [click[1:] for click in _clicks(session)],
            [vision.LEVEL_BACK_POINT],
        )

    def test_unknown_doors_keep_turning_without_a_cap_or_action_budget_cost(self):
        session = FakeSession()

        def reader(frame):
            turns = sum(1 for action in session.actions if action[0] == "turn")
            if turns < 12:
                return room_view(1, 3, "I", doors=())
            return StubView(texts={vision.MODAL_TITLE: "客房寻珍"})

        engine = HotelEngine(session, reader=reader, hit_factory=lambda f: None)
        with patch.object(hotel_engine, "MAX_ACTIONS", 1), \
                patch.object(hotel_engine, "turn_view", side_effect=self.fake_turn):
            result = engine.run()
        self.assertFalse(result.ok)
        self.assertIn("客房寻珍", result.message)
        turns = [a for a in session.actions if a[0] == "turn"]
        self.assertEqual(len(turns), 12)
        self.assertTrue(all(a == ("turn", "right") for a in turns))
        self.assertEqual(result.actions, 0)

    def test_starting_inside_room_without_known_highest_tier_stops(self):
        session = FakeSession()
        engine = HotelEngine(
            session, mode="highest",
            reader=lambda frame: room_view(1, 3, "III", doors=(vision.DOOR_AIM_X,)),
        )
        result = engine.run()
        self.assertFalse(result.ok)
        self.assertIn("无法核实最高已解锁难度", result.message)
        self.assertEqual(session.actions, [])

    def test_wrong_difficulty_stops_without_any_input(self):
        session = FakeSession()
        engine = HotelEngine(
            session, mode="lowest",
            reader=lambda frame: room_view(1, 3, "II", doors=(vision.DOOR_AIM_X,)),
        )
        result = engine.run()
        self.assertIn("与目标难度 I 不符", result.message)
        self.assertEqual(session.actions, [])

    def test_resume_current_run_adopts_hud_and_keeps_scanning_after_merged_prompt(self):
        session = FakeSession()

        def reader(frame):
            if any(action[0] == "turn" for action in session.actions):
                return StubView(texts={vision.MODAL_TITLE: "客房寻珍"})
            view = room_view(3, 12, "III", doors=())
            view.texts[vision.ROOM_PROMPT] = "选锋商店扇门进入下一房间"
            return view

        engine = HotelEngine(
            session, mode="lowest",
            reader=reader, hit_factory=lambda f: None, resume=True,
        )
        with patch.object(hotel_engine, "turn_view", side_effect=self.fake_turn):
            result = engine.run()
        self.assertFalse(result.ok)
        self.assertIn("客房寻珍", result.message)
        self.assertEqual(
            [action for action in session.actions if action[0] == "turn"],
            [("turn", "right")],
        )
        self.assertTrue(engine.resumed)
        self.assertEqual(engine.expected_tier, "III")
        self.assertEqual(engine.level, vision.LAYER)
        self.assertEqual(engine.last_progress, (3, 12))

    def test_resume_waits_for_clear_hud_then_stops_without_guessing(self):
        session = FakeSession()
        view = room_view(1, 12, "I")
        view.wordmap[vision.ROOM_HUD] = (
            "进度", "1/12", vision.LAYER + "难度",
        )
        view.texts.pop(vision.ROOM_HUD_LINE, None)
        engine = HotelEngine(
            session, mode="lowest", reader=lambda frame: view,
            hit_factory=lambda f: None, resume=True,
        )
        with patch.object(hotel_engine, "turn_view", side_effect=self.fake_turn):
            result = engine.run()
        self.assertFalse(result.ok)
        self.assertIn("未能从左上角确认关卡与难度", result.message)
        self.assertFalse(engine.resumed)
        self.assertEqual(session.actions, [])
        self.assertGreaterEqual(session.time, hotel_engine.RESUME_OCR_TIMEOUT_SECONDS)

    def test_resume_disabled_keeps_old_in_room_stop(self):
        session = FakeSession()
        engine = HotelEngine(
            session, mode="lowest",
            reader=lambda frame: room_view(1, 3, "III", doors=(vision.DOOR_AIM_X,)),
            resume=False,
        )
        result = engine.run()
        self.assertIn("与目标难度 I 不符", result.message)
        self.assertEqual(session.actions, [])

    def test_registered_run_ignores_tier_misread_in_room(self):
        session = FakeSession()
        calls = {"n": 0}

        def reader(frame):
            calls["n"] += 1
            if calls["n"] <= 5:
                return room_view(1, 3, "II", doors=(vision.DOOR_AIM_X,))
            return StubView(texts={vision.MODAL_TITLE: "客房寻珍"})

        engine = HotelEngine(
            session, mode="lowest", reader=reader, hit_factory=lambda f: None,
        )
        engine.expected_tier = "III"
        engine.register_sent = True
        result = engine.run()
        self.assertFalse(result.ok)
        self.assertIn("客房寻珍", result.message)
        self.assertNotIn(("press", "f"), session.actions)

    def test_started_in_room_checks_tier_once_then_stops_monitoring(self):
        session = FakeSession()
        state = {"first": True}

        def reader(frame):
            downs = sum(1 for a in session.actions if a == ("down", "w"))
            if downs:
                return room_view(1, 3, "II", prompt=False, start=True)
            if state["first"]:
                state["first"] = False
                return room_view(1, 3, "I", doors=(vision.DOOR_AIM_X,))
            # After the first confirmed tier, the tiny HUD glyph can be
            # misread or covered while the camera turns; it must not stop.
            return room_view(1, 3, "II", doors=(vision.DOOR_AIM_X,))

        combat = Mock()
        combat.run.return_value = SimpleNamespace(
            ok=False, message="测试用战斗停止。",
            frame=np.zeros((1080, 1920, 3), dtype=np.uint8),
        )
        engine = HotelEngine(
            session, mode="lowest", reader=reader, hit_factory=lambda f: None,
            combat_factory=lambda s: combat,
        )
        with patch.object(hotel_engine, "turn_view", side_effect=self.fake_turn):
            result = engine.run()
        self.assertEqual(result.message, "测试用战斗停止。")
        self.assertTrue(engine._tier_verified)
        combat.run.assert_called_once()

    def test_registered_run_ignores_changed_tier_while_approaching_and_fights(self):
        session = FakeSession()

        def reader(frame):
            downs = sum(1 for a in session.actions if a == ("down", "w"))
            if downs:
                return room_view(2, 12, "II", prompt=False, start=True)
            return room_view(2, 12, "II", doors=(vision.DOOR_AIM_X,))

        combat = Mock()
        combat.run.return_value = SimpleNamespace(
            ok=False, message="测试用战斗停止。",
            frame=np.zeros((1080, 1920, 3), dtype=np.uint8),
        )
        engine = HotelEngine(
            session, mode="lowest", reader=reader, hit_factory=lambda f: None,
            combat_factory=lambda s: combat,
        )
        engine.expected_tier = "III"
        engine.register_sent = True
        with patch.object(hotel_engine, "turn_view", side_effect=self.fake_turn):
            result = engine.run()
        self.assertEqual(result.message, "测试用战斗停止。")
        self.assertIn(("press", "f"), session.actions)
        combat.run.assert_called_once()

    def test_two_battle_doors_commit_leftmost_without_oscillating(self):
        session = FakeSession()

        def reader(frame):
            turns = [a for a in session.actions if a[0] == "turn"]
            downs = sum(1 for a in session.actions if a == ("down", "w"))
            ups = sum(1 for a in session.actions if a == ("up", "w"))
            if not turns:
                return room_view(1, 3, "I", doors=(700, 1000))
            if downs == 0:
                return room_view(1, 3, "I", doors=(900, 1000))
            if downs > ups:
                # The chosen door's label fades; the other battle door stays
                # visible to the right of the aim point.
                return room_view(
                    1, 3, "I", prompt=False, doors=(1000,),
                )
            if downs == 1:
                # Still no start prompt after the first hold: the engine must
                # keep walking straight instead of turning back to the other
                # battle door.
                return room_view(
                    1, 3, "I", prompt=False, doors=(1000,),
                )
            return room_view(
                1, 3, "I", prompt=False, start=True,
            )

        combat = Mock()
        combat.run.return_value = SimpleNamespace(
            ok=False, message="测试用战斗停止。",
            frame=np.zeros((1080, 1920, 3), dtype=np.uint8),
        )
        engine = HotelEngine(
            session, reader=reader, hit_factory=lambda f: None,
            combat_factory=lambda s: combat,
        )
        with patch.object(hotel_engine, "turn_view", side_effect=self.fake_turn):
            result = engine.run()
        self.assertEqual(result.message, "测试用战斗停止。")
        turns = [a for a in session.actions if a[0] == "turn"]
        self.assertEqual(len(turns), 1)
        self.assertTrue(turns[0][1].startswith("left"), turns)
        self.assertEqual(
            [a for a in session.actions if a[0] in ("down", "up")],
            [("down", "w"), ("up", "w"), ("down", "w"), ("up", "w")],
        )
        self.assertEqual(
            [a for a in session.actions if a[0] == "press"], [("press", "f")],
        )
        combat.run.assert_called_once()

    def test_door_alignment_uses_fine_steps_before_walking(self):
        session = FakeSession()

        def reader(frame):
            if any(action == ("down", "w") for action in session.actions):
                return StubView(texts={vision.MODAL_TITLE: "客房寻珍"})
            turns = [action for action in session.actions if action[0] == "turn"]
            if not turns:
                return room_view(1, 3, "I", doors=(955,))
            if len(turns) == 1:
                return room_view(1, 3, "I", doors=(935,))
            return room_view(1, 3, "I", doors=(vision.DOOR_AIM_X,))

        engine = HotelEngine(session, reader=reader, hit_factory=lambda f: None)
        with patch.object(hotel_engine, "turn_view", side_effect=self.fake_turn):
            result = engine.run()
        self.assertFalse(result.ok)
        self.assertIn("客房寻珍", result.message)
        self.assertEqual(
            [action[1] for action in session.actions if action[0] == "turn"],
            ["right_fine", "right_fine"],
        )
        self.assertEqual(
            [action for action in session.actions if action[0] in ("down", "up")],
            [("down", "w"), ("up", "w")],
        )

    def test_proportional_turn_executes_on_one_frame_and_converges(self):
        session = FakeSession()
        calls = {"reader": 0, "first_turn_reads": None}
        turns = []

        def fake_turn(task, session, guard, direction, feature="旅馆", step=None):
            guard()
            if calls["first_turn_reads"] is None:
                calls["first_turn_reads"] = calls["reader"]
            turns.append((direction, step))
            session.actions.append(("turn", direction))

        def reader(frame):
            calls["reader"] += 1
            if any(action[0] == "down" for action in session.actions):
                return StubView(texts={vision.MODAL_TITLE: "客房寻珍"})
            moved = sum(step for _, step in turns if step is not None)
            # Model the live camera: a positive (right) count moves the badge
            # left by about 0.2 reference pixels per count.
            return room_view(1, 3, "I", doors=(1050 - round(moved * 0.2),))

        engine = HotelEngine(session, reader=reader, hit_factory=lambda f: None)
        engine.expected_tier = "I"
        engine.register_sent = True
        engine.last_progress = (1, 3)
        engine.rooms = [(1, 3)]
        with patch.object(hotel_engine, "turn_view", side_effect=fake_turn):
            result = engine.run()
        self.assertFalse(result.ok)
        self.assertIn("客房寻珍", result.message)
        self.assertEqual(calls["first_turn_reads"], 1)
        self.assertEqual(turns[0][1], vision.DOOR_TURN_PROBE_COUNTS)
        self.assertGreater(len(turns), 1)
        self.assertLessEqual(len(turns), 4)
        self.assertTrue(all(direction.startswith("right")
                            for direction, _ in turns))
        self.assertIsNotNone(engine._door_gain)
        self.assertAlmostEqual(engine._door_gain, 0.2, delta=0.05)
        self.assertEqual(
            [action for action in session.actions if action[0] in ("down", "up")],
            [("down", "w"), ("up", "w")],
        )

    def test_unknown_gain_probe_keeps_high_sensitivity_door_in_view(self):
        # The user screenshot puts the battle label at x~1044 with gain
        # unknown.  The old 0.09 first guess and 0.8 upper bound could both
        # send it out of view (or reject the measurement) and spin forever.
        for gain in (0.09, 0.6, 1.5, 8.0, 30.0):
            with self.subTest(gain=gain):
                session = FakeSession()
                turns = []
                position = {"x": 1044}

                def fake_turn(
                    task, session, guard, direction, feature="旅馆", step=None,
                ):
                    guard()
                    turns.append((direction, step))
                    session.actions.append(("turn", direction))
                    if step is not None:
                        position["x"] -= round(step * gain)

                def reader(frame):
                    if any(a[0] == "down" for a in session.actions):
                        return StubView(texts={vision.MODAL_TITLE: "客房寻珍"})
                    return room_view(1, 3, "I", doors=(position["x"],))

                engine = HotelEngine(
                    session, reader=reader, hit_factory=lambda f: None,
                )
                engine.expected_tier = "I"
                engine.register_sent = True
                engine.last_progress = (1, 3)
                engine.rooms = [(1, 3)]
                with patch.object(
                    hotel_engine, "turn_view", side_effect=fake_turn,
                ):
                    result = engine.run()
                self.assertFalse(result.ok)
                self.assertIn("客房寻珍", result.message)
                self.assertEqual(
                    abs(turns[0][1]), vision.DOOR_TURN_PROBE_COUNTS,
                )
                # A blind "寻找战斗门" sweep uses the bare "right" key and no
                # count.  No turn may escape the visible targeting steps.
                self.assertTrue(all(
                    step is not None and direction != "right"
                    for direction, step in turns
                ), turns)
                self.assertLessEqual(len(turns), 6)
                self.assertTrue(any(
                    action == ("down", "w") for action in session.actions
                ), turns)
                self.assertIsNotNone(engine._door_gain)
                self.assertAlmostEqual(
                    engine._door_gain, gain, delta=max(0.05, gain * 0.15),
                )

    def test_low_sensitivity_probe_sample_survives_understated_measurement(
        self,
    ):
        # Eight-count probes need several repeats to move 2-3 pixels at the
        # low end of the supported sensitivity range.  The first 2-pixel
        # movement (72 counts) reads 0.0278, just below the 0.03 floor; it
        # must keep accumulating instead of clearing the sample and looping.
        _session, engine = self._room_engine(lambda frame: None)
        engine._door_turn_sample = (1044, 72, 0.0)
        engine._learn_door_gain(1042, 1.0)
        self.assertIsNone(engine._door_gain)
        self.assertEqual(engine._door_turn_sample, (1044, 72, 0.0))
        engine._door_turn_sample = (1044, 88, 0.0)
        engine._learn_door_gain(1041, 1.0)
        self.assertAlmostEqual(engine._door_gain, 3 / 88)
        self.assertIsNone(engine._door_turn_sample)

    def test_conflicting_room_counter_stops(self):
        session = FakeSession()

        def reader(frame):
            if any(a[0] == "turn" for a in session.actions):
                return room_view(1, 3, "I", doors=())
            return room_view(2, 3, "I", doors=())

        engine = HotelEngine(session, reader=reader, hit_factory=lambda f: None)
        with patch.object(hotel_engine, "turn_view", side_effect=self.fake_turn):
            result = engine.run()
        self.assertFalse(result.ok)
        self.assertIn("与已确认进度不符", result.message)
        self.assertEqual([a for a in session.actions if a[0] == "turn"], [("turn", "right")])

    def test_special_page_stops_before_any_input_and_saves_frame(self):
        session = FakeSession()
        engine = HotelEngine(
            session,
            reader=lambda frame: StubView(texts={vision.MODAL_TITLE: "客房寻珍"}),
        )
        result = engine.run()
        self.assertFalse(result.ok)
        self.assertIn("客房寻珍", result.message)
        self.assertEqual(session.actions, [])
        self.assertEqual(session.saved, ["stop"])

    def test_unstable_actions_never_execute(self):
        session = FakeSession()
        counter = {"n": 0}

        def reader(frame):
            counter["n"] += 1
            if counter["n"] % 2:
                return StubView()
            return training_page_view()

        engine = HotelEngine(session, reader=reader, hit_factory=lambda f: world_hit)
        result = engine.run()
        self.assertFalse(result.ok)
        self.assertIn("未确认同一旅馆操作", result.message)
        self.assertEqual(session.actions, [])

    def test_walk_releases_w_when_room_evidence_disappears(self):
        session = FakeSession()
        counter = {"n": 0}

        def reader(frame):
            counter["n"] += 1
            if counter["n"] <= 2:
                return room_view(1, 3, "I", doors=(vision.DOOR_AIM_X,))
            return StubView(texts={})

        engine = HotelEngine(session, reader=reader, hit_factory=lambda f: None)
        result = engine.run()
        self.assertFalse(result.ok)
        # The hold released after one 0.08s poll, not after the 4s limit.
        self.assertEqual(session.actions, [("down", "w"), ("up", "w")])
        self.assertEqual(result.actions, 1)
        self.assertIn("未识别到可执行的旅馆操作", result.message)

    def test_walk_keeps_holding_w_when_the_door_label_disappears_nearby(self):
        session = FakeSession()
        held_since = {"at": None}

        def reader(frame):
            downs = sum(1 for a in session.actions if a == ("down", "w"))
            ups = sum(1 for a in session.actions if a == ("up", "w"))
            if downs == 0:
                return room_view(1, 3, "I", doors=(vision.DOOR_AIM_X,))
            if downs > ups:
                if held_since["at"] is None:
                    held_since["at"] = session.time
                if session.time - held_since["at"] >= 2.0:
                    return room_view(2, 3, "I", doors=())
                # The player is close enough that the floating door label is
                # gone, while the room prompt is still present.
                return room_view(1, 3, "I", doors=())
            return StubView(texts={vision.MODAL_TITLE: "客房寻珍"})

        engine = HotelEngine(session, reader=reader, hit_factory=lambda f: None)
        with patch.object(hotel_engine, "turn_view", side_effect=self.fake_turn):
            result = engine.run()
        self.assertFalse(result.ok)
        self.assertIn("客房寻珍", result.message)
        self.assertEqual(result.rooms, ((1, 3), (2, 3)))
        self.assertEqual(
            [a for a in session.actions if a[0] in ("down", "up")],
            [("down", "w"), ("up", "w")],
        )
        self.assertEqual([a for a in session.actions if a[0] == "turn"], [])
        self.assertGreaterEqual(session.time - held_since["at"], 2.0)

    def test_room_change_without_prompt_keeps_searching_until_timeout(self):
        session = FakeSession()
        held_since = {"at": None}

        def reader(frame):
            downs = sum(1 for a in session.actions if a == ("down", "w"))
            ups = sum(1 for a in session.actions if a == ("up", "w"))
            if downs == 0:
                return room_view(1, 3, "I", doors=(vision.DOOR_AIM_X,))
            if downs > ups:
                if held_since["at"] is None:
                    held_since["at"] = session.time
                if session.time - held_since["at"] >= 2.0:
                    return room_view(2, 3, "I", doors=(), prompt=False)
                return room_view(1, 3, "I", doors=(), prompt=False)
            return room_view(2, 3, "I", doors=(), prompt=False)

        engine = HotelEngine(session, reader=reader, hit_factory=lambda f: None)
        with patch.object(hotel_engine, "turn_view", side_effect=self.fake_turn):
            result = engine.run()
        self.assertFalse(result.ok)
        # The prompt disappeared for 20s without any findable door: the engine
        # now presses Esc to recover through 「保留进度」/「续订客房」.
        self.assertIn("按 Esc 保留进度并续订客房后未能重新进入房间", result.message)
        self.assertEqual(result.rooms, ((1, 3), (2, 3)))
        self.assertIn(("press", "esc"), session.actions)
        self.assertEqual(
            [a for a in session.actions if a[0] in ("down", "up")],
            [("down", "w"), ("up", "w")],
        )
        self.assertGreaterEqual(
            sum(1 for a in session.actions if a[0] == "turn"), 1,
        )
        self.assertGreaterEqual(
            session.time - held_since["at"],
            hotel_engine.ROOM_PROMPT_SEARCH_TIMEOUT_SECONDS,
        )
        self.assertGreaterEqual(session.time - held_since["at"], 2.0)

    def test_walk_to_battle_door_does_not_turn_back_to_nearby_supply_shop(self):
        session = FakeSession()
        held_since = {"at": None}

        def supply_only_view():
            view = room_view(1, 3, "I", prompt=False, doors=())
            view.locs[vision.DOOR_SEARCH] = (
                OcrWord("补给商店", x=1180, y=300, width=120, height=30),
            )
            return view

        def reader(frame):
            downs = sum(1 for a in session.actions if a == ("down", "w"))
            ups = sum(1 for a in session.actions if a == ("up", "w"))
            if downs == 0:
                view = room_view(1, 3, "I", doors=(vision.DOOR_AIM_X,))
                view.locs[vision.DOOR_SEARCH] = (
                    OcrWord(
                        "战斗", x=vision.DOOR_AIM_X - 40, y=300,
                        width=80, height=30,
                    ),
                    OcrWord("补给商店", x=1180, y=300, width=120, height=30),
                )
                return view
            if downs > ups:
                if held_since["at"] is None:
                    held_since["at"] = session.time
                if session.time - held_since["at"] >= 2.0:
                    return room_view(1, 3, "I", prompt=False, start=True)
                return supply_only_view()
            return room_view(1, 3, "I", prompt=False, start=True)

        combat = Mock()
        combat.run.return_value = SimpleNamespace(
            ok=False, message="测试用战斗停止。",
            frame=np.zeros((1080, 1920, 3), dtype=np.uint8),
        )
        engine = HotelEngine(
            session, reader=reader, hit_factory=lambda f: None,
            combat_factory=lambda s: combat,
        )
        with patch.object(hotel_engine, "turn_view", side_effect=self.fake_turn):
            result = engine.run()
        self.assertFalse(result.ok)
        self.assertEqual(result.message, "测试用战斗停止。")
        self.assertEqual(
            [a for a in session.actions if a[0] in ("down", "up", "press")],
            [("down", "w"), ("up", "w"), ("press", "f")],
        )
        self.assertEqual([a for a in session.actions if a[0] == "turn"], [])
        self.assertGreaterEqual(session.time - held_since["at"], 2.0)
        combat.run.assert_called_once()

    def test_supply_shop_is_scanned_before_approaching(self):
        session, engine = self._shop_scan_engine()
        view = self._supply_room()
        action = engine._next_action(view, view.frame)
        self.assertEqual((action.kind, action.key), ("turn", hotel_engine.SEEK_TURN))
        self.assertIn("暂不进入补给商店", action.label)
        self.assertFalse(engine._approach_supply)

        session.time = hotel_engine.SHOP_SCAN_SECONDS - 0.5
        action = engine._next_action(view, view.frame)
        self.assertEqual((action.kind, action.key), ("turn", hotel_engine.SEEK_TURN))
        self.assertFalse(engine._approach_supply)

        session.time = hotel_engine.SHOP_SCAN_SECONDS
        action = engine._next_action(view, view.frame)
        self.assertEqual((action.kind, action.key), ("walk", "w"))
        self.assertTrue(engine._approach_supply)

    def test_far_battle_door_found_in_a_tile_is_turned_to_not_blind_scanned(
        self,
    ):
        session, engine = self._shop_scan_engine()
        view = room_view(1, 3, "I", prompt=True, doors=())
        far = OcrWord("战斗", x=1019, y=428, width=18, height=12)
        view.locs[vision.DOOR_SEARCH_TILES[5]] = (far,)
        action = engine._next_action(view, view.frame)
        self.assertEqual(action.kind, "turn")
        self.assertEqual(action.label, "对准战斗门")
        self.assertEqual(action.key, "right_small")
        self.assertEqual(action.step, vision.DOOR_TURN_PROBE_COUNTS)

    def test_supply_scan_prefers_a_battle_door_seen_later(self):
        session, engine = self._shop_scan_engine()
        shop_view = self._supply_room()
        action = engine._next_action(shop_view, shop_view.frame)
        self.assertEqual(action.kind, "turn")
        session.time = 1.0
        battle_view = room_view(1, 3, "I", doors=(vision.DOOR_AIM_X,))
        action = engine._next_action(battle_view, battle_view.frame)
        self.assertEqual((action.kind, action.key), ("walk", "w"))
        self.assertFalse(engine._approach_supply)

    def test_supply_label_blocks_template_only_battle_match_for_the_room(self):
        session, engine = self._shop_scan_engine()
        shop_view = self._supply_room()
        action = engine._next_action(shop_view, shop_view.frame)
        self.assertEqual(action.kind, "turn")
        session.time = 0.5
        template_view = room_view(1, 3, "I", doors=())
        template_view.frame = TestHotelVision()._door_template_frame()
        action = engine._next_action(template_view, template_view.frame)
        self.assertEqual((action.kind, action.key), ("turn", hotel_engine.SEEK_TURN))
        self.assertFalse(engine._approach_supply)

        # Once a shop has been seen in this room, its NPC icon must not
        # become a battle-door target even after the old 2-second memory
        # window has passed.
        session.time = hotel_engine.SHOP_LABEL_MEMORY_SECONDS + 0.5
        action = engine._next_action(template_view, template_view.frame)
        self.assertEqual((action.kind, action.key), ("turn", hotel_engine.SEEK_TURN))
        self.assertFalse(engine._approach_supply)

        session.time = hotel_engine.SHOP_SCAN_SECONDS + 1.0
        action = engine._next_action(template_view, template_view.frame)
        self.assertEqual((action.kind, action.key), ("turn", hotel_engine.SEEK_TURN))
        self.assertFalse(engine._approach_supply)

    def test_supply_approach_keeps_walking_when_label_disappears(self):
        session, engine = self._shop_scan_engine()
        off_center = self._supply_room(shop_x=vision.DOOR_AIM_X - 198)
        first = engine._next_action(off_center, off_center.frame)
        self.assertEqual(first.kind, "turn")
        self.assertFalse(engine._approach_supply)
        session.time = hotel_engine.SHOP_SCAN_SECONDS
        action = engine._next_action(off_center, off_center.frame)
        self.assertTrue(engine._approach_supply)
        self.assertEqual(action.kind, "turn")
        self.assertEqual(action.label, "对准补给商店")
        self.assertTrue(engine._supply_turned)

        # The camera turned; OCR can no longer read the shop label.  This is
        # still a committed supply approach and must walk, not sweep right.
        session.time += 0.2
        empty = room_view(1, 3, "I", doors=())
        action = engine._next_action(empty, empty.frame)
        self.assertEqual((action.kind, action.key), ("walk", "w"))
        self.assertEqual(action.label, "继续靠近补给商店")
        self.assertTrue(engine._approach_supply)

        for _ in range(4):
            session.time += 0.5
            action = engine._next_action(empty, empty.frame)
            self.assertEqual((action.kind, action.key), ("walk", "w"))
            self.assertTrue(engine._approach_supply)

        session.time = (
            hotel_engine.SHOP_SCAN_SECONDS
            + hotel_engine.APPROACH_TIMEOUT_SECONDS
        )
        action = engine._next_action(empty, empty.frame)
        self.assertEqual(action.kind, "stop")
        self.assertIn("接近补给商店后仍未打开商店页面", action.label)

    def test_supply_approach_ignores_template_only_battle_icon(self):
        session, engine = self._shop_scan_engine()
        off_center = self._supply_room(shop_x=vision.DOOR_AIM_X - 198)
        first = engine._next_action(off_center, off_center.frame)
        self.assertEqual(first.kind, "turn")
        session.time = hotel_engine.SHOP_SCAN_SECONDS
        action = engine._next_action(off_center, off_center.frame)
        self.assertEqual(action.kind, "turn")
        self.assertTrue(engine._approach_supply)

        session.time += 0.2
        template_view = room_view(1, 3, "I", doors=())
        template_view.frame = TestHotelVision()._door_template_frame()
        action = engine._next_action(template_view, template_view.frame)
        self.assertEqual((action.kind, action.key), ("walk", "w"))
        self.assertEqual(action.label, "继续靠近补给商店")
        self.assertTrue(engine._approach_supply)

    def test_leaving_shop_keeps_supply_memory_until_the_room_changes(self):
        session, engine = self._shop_scan_engine()
        shop_view = self._supply_room()
        engine._next_action(shop_view, shop_view.frame)
        self.assertEqual(engine._shop_seen_room, (1, 3))
        engine._shop_visited_room = (1, 3)
        engine._shop_visited_at = 0.0
        engine._reset_approach()
        self.assertEqual(engine._shop_seen_room, (1, 3))

        template_view = room_view(1, 3, "I", doors=())
        template_view.frame = TestHotelVision()._door_template_frame()
        session.time = hotel_engine.SHOP_LABEL_MEMORY_SECONDS + 1.0
        action = engine._next_action(template_view, template_view.frame)
        self.assertEqual((action.kind, action.key), ("turn", hotel_engine.SEEK_TURN))
        self.assertEqual(action.label, "离开商店后继续寻找战斗门")

        self.assertTrue(engine._observe_room((2, 3)))
        self.assertIsNone(engine._shop_seen_room)
        self.assertIsNone(engine._shop_visited_room)

    def test_missing_room_prompt_keeps_scanning_instead_of_returning_none(self):
        session, engine = self._shop_scan_engine()
        view = room_view(1, 3, "I", prompt=False, doors=())
        action = engine._next_action(view, view.frame)
        self.assertIsNotNone(action)
        self.assertEqual(
            (action.kind, action.label, action.key),
            ("turn", "寻找战斗门", hotel_engine.SEEK_TURN),
        )

    def test_supply_scan_survives_missing_room_prompt_until_shop_commit(self):
        session, engine = self._shop_scan_engine()
        view = self._supply_room()
        del view.texts[vision.ROOM_PROMPT]
        action = engine._next_action(view, view.frame)
        self.assertEqual((action.kind, action.key), ("turn", hotel_engine.SEEK_TURN))
        self.assertIn("暂不进入补给商店", action.label)
        self.assertFalse(engine._approach_supply)

        session.time = hotel_engine.SHOP_SCAN_SECONDS
        action = engine._next_action(view, view.frame)
        self.assertEqual((action.kind, action.key), ("walk", "w"))
        self.assertEqual(action.label, "继续靠近补给商店")
        self.assertTrue(engine._approach_supply)

    def test_room_prompt_flicker_does_not_stop_the_run(self):
        session = FakeSession()

        def reader(frame):
            downs = sum(1 for a in session.actions if a == ("down", "w"))
            if downs > 0:
                return room_view(1, 3, "I", prompt=False, start=True)
            turns = sum(1 for a in session.actions if a[0] == "turn")
            if turns < 2:
                return room_view(1, 3, "I", prompt=False, doors=())
            return room_view(
                1, 3, "I", prompt=False, doors=(vision.DOOR_AIM_X,),
            )

        combat = Mock()
        combat.run.return_value = SimpleNamespace(
            ok=False, message="测试用战斗停止。",
            frame=np.zeros((1080, 1920, 3), dtype=np.uint8),
        )
        engine = HotelEngine(
            session, reader=reader, hit_factory=lambda f: None,
            combat_factory=lambda s: combat,
        )
        with patch.object(hotel_engine, "turn_view", side_effect=self.fake_turn):
            result = engine.run()
        self.assertFalse(result.ok)
        self.assertEqual(result.message, "测试用战斗停止。")
        self.assertGreaterEqual(
            sum(1 for action in session.actions if action[0] == "turn"), 2,
        )
        self.assertIn(("down", "w"), session.actions)
        self.assertIn(("press", "f"), session.actions)
        combat.run.assert_called_once()

    def test_shop_is_not_reentered_after_leaving_it_in_the_same_room(self):
        session, engine = self._shop_scan_engine()
        engine._shop_visited_room = (1, 3)
        engine._shop_visited_at = 0.0
        session.time = 1.0
        shop_view = self._supply_room()
        action = engine._next_action(shop_view, shop_view.frame)
        self.assertEqual((action.kind, action.key), ("turn", hotel_engine.SEEK_TURN))
        self.assertIn("离开商店后继续寻找战斗门", action.label)

        battle_view = room_view(1, 3, "I", doors=(vision.DOOR_AIM_X,))
        action = engine._next_action(battle_view, battle_view.frame)
        self.assertEqual((action.kind, action.key), ("walk", "w"))

    def test_shop_return_search_times_out_without_reentering(self):
        session, engine = self._shop_scan_engine()
        engine._shop_visited_room = (1, 3)
        engine._shop_visited_at = 0.0
        session.time = hotel_engine.SHOP_RETURN_SEARCH_TIMEOUT_SECONDS
        view = self._supply_room()
        action = engine._next_action(view, view.frame)
        self.assertEqual((action.kind, action.key), ("press", "esc"))
        self.assertEqual(action.label, hotel_engine.RECOVERY_ESC_LABEL)
        self.assertTrue(engine._recovery_active)

    def test_leaving_shop_records_the_visited_room_and_new_room_clears_it(self):
        session, engine = self._shop_scan_engine()
        engine._execute(
            vision.HotelAction("press", "离开商店（不购买）", key="esc"),
        )
        self.assertEqual(session.actions, [("press", "esc")])
        self.assertEqual(engine._shop_visited_room, (1, 3))
        self.assertIsNotNone(engine._shop_visited_at)
        self.assertTrue(engine._observe_room((2, 3)))
        self.assertIsNone(engine._shop_visited_room)
        self.assertIsNone(engine._shop_visited_at)

    def test_room_battle_hint_scans_until_hourglass_prompt_appears(self):
        session = FakeSession()

        def reader(frame):
            turns = sum(1 for a in session.actions if a[0] == "turn")
            if turns < 2:
                return room_view(5, 12, "I", prompt=False, boss_hint=True)
            return room_view(5, 12, "I", prompt=False, start=True)

        combat = Mock()
        combat.run.return_value = SimpleNamespace(
            ok=False, message="测试用战斗停止。",
            frame=np.zeros((1080, 1920, 3), dtype=np.uint8),
        )
        engine = HotelEngine(
            session, reader=reader, hit_factory=lambda f: None,
            combat_factory=lambda s: combat,
        )
        with patch.object(hotel_engine, "turn_view", side_effect=self.fake_turn):
            result = engine.run()
        self.assertFalse(result.ok)
        self.assertEqual(result.message, "测试用战斗停止。")
        self.assertEqual(
            [a for a in session.actions if a[0] == "turn"],
            [("turn", hotel_engine.SEEK_TURN), ("turn", hotel_engine.SEEK_TURN)],
        )
        # No badge is visible, so there is nothing to aim at: sweep until the
        # start prompt appears rather than walking blindly.
        self.assertNotIn(("down", "w"), session.actions)
        self.assertEqual(
            [a for a in session.actions if a[0] == "press"], [("press", "f")],
        )
        self.assertEqual(result.actions, 0)
        combat.run.assert_called_once()

    def test_hourglass_search_times_out_and_saves_frame(self):
        session = FakeSession()
        engine = HotelEngine(
            session,
            reader=lambda frame: room_view(
                5, 12, "I", prompt=False, boss_hint=True,
            ),
            hit_factory=lambda f: None,
        )
        with patch.object(
            hotel_engine, "HOURGLASS_SEARCH_TIMEOUT_SECONDS", 0.25,
        ), patch.object(hotel_engine, "turn_view", side_effect=self.fake_turn):
            result = engine.run()
        self.assertFalse(result.ok)
        self.assertIn("按 Esc 保留进度并续订客房后未能重新进入房间", result.message)
        self.assertEqual(session.saved, ["stop"])
        # No badge is visible: the engine blind-sweeps instead of walking
        # blindly into the room.  When the sweep times out it presses Esc to
        # offer 「保留进度」 recovery instead of stopping immediately.
        self.assertNotIn(("down", "w"), session.actions)
        self.assertGreaterEqual(
            sum(1 for action in session.actions if action[0] == "turn"), 1,
        )
        self.assertIn(("press", "esc"), session.actions)
        self.assertNotIn(("press", "f"), session.actions)

    def test_four_twelve_supply_bypasses_heal_then_turns_and_starts_elite_battle(self):
        session = FakeSession()
        turns = []
        held = set()
        scene = {"x": 1050.0, "base": 1050.0, "shifted": 0.0, "healing": True, "at": 0.0}
        frames = 0

        def reader(frame):
            x = int(scene["x"])
            view = room_view(4, 12, "I", doors=(x,) if 800 <= x <= 1369 else (), prompt=False)
            if not view.locate(vision.DOOR_SEARCH, scale=view.door_scale):
                view.locs.pop(vision.DOOR_SEARCH, None)
            if scene["healing"] or scene.get("fight"):
                view.texts[vision.INTERACTION] = "恢复生命值"
                view.texts[vision.INTERACTION_KEY] = "F"
            if scene["shifted"] >= 640:
                view = room_view(4, 12, "I", start=True, prompt=False)
            return view

        def hold(key):
            if key in ("w", "d") and key not in held:
                scene["base"] = scene["x"]
                scene["shifted"] = 0.0
                scene.pop("fight", None)
            held.symmetric_difference_update((key,))
            if not held:
                scene["healing"] = False
            session.actions.append(("down" if key in held else "up", key))

        def screen():
            if "w" in held and "d" in held:
                scene["shifted"] += 100.0
                scene["x"] = scene["base"] - scene["shifted"]
                if scene["shifted"] >= 320:
                    scene["healing"] = False
            if "w" in held and "d" not in held and not scene["healing"] and not scene.get("fight"):
                # Walking straight at the door keeps its badge near the aim
                # point; only the approach distance grows.
                scene["shifted"] += 25.0
            return FakeSession.screen(session)

        def turn(task, session, guard, direction, feature="旅馆", step=None):
            guard()
            turns.append((direction, step))
            session.actions.append(("turn", direction))
            if step is not None:
                scene["x"] -= step * 0.25
            else:
                scene["x"] += 80.0 * (-1 if direction.startswith("right") else 1)

        def press(key):
            session.actions.append(("press", key))
            if key == "f":
                scene["fight"] = True
        
        session.screen = screen
        session.key_down = hold
        session.key_up = hold
        session.press = press
        combat = Mock()
        combat.run.return_value = SimpleNamespace(
            ok=False, message="4/12 精英战斗测试停止。",
            frame=session.screen(),
        )
        engine = HotelEngine(session, reader=reader, hit_factory=lambda f: None, combat_factory=lambda s: combat)
        with patch.object(hotel_engine, "turn_view", side_effect=turn):
            for _ in range(30):
                result = engine.run()
                if result is not None and result.message != "旅馆初始页面尚未稳定，稍后继续等待。":
                    break
        self.assertEqual(result.message, "4/12 精英战斗测试停止。")
        self.assertEqual(
            session.actions,
            [("down", "w"), ("down", "d"), ("up", "d"), ("up", "w"),
             ("turn", "right_fine"), ("turn", "right_fine"),
             ("down", "w"), ("up", "w"), ("press", "f")],
        )
        combat.run.assert_called_once()

    def test_hourglass_badge_turns_then_walks_and_starts_the_battle(self):
        session = FakeSession()
        turns = []

        def fake_turn(task, session, guard, direction, feature="旅馆", step=None):
            guard()
            turns.append((direction, step))
            session.actions.append(("turn", direction))

        def reader(frame):
            if ("down", "w") in session.actions:
                return room_view(5, 12, "I", doors=(), prompt=False, start=True)
            moved = sum(step for _, step in turns if step is not None)
            return room_view(
                5, 12, "I", doors=(1050 - round(moved * 0.2),),
                prompt=False, boss_hint=True,
            )

        combat = Mock()
        combat.run.return_value = SimpleNamespace(
            ok=False, message="测试用战斗停止。",
            frame=np.zeros((1080, 1920, 3), dtype=np.uint8),
        )
        engine = HotelEngine(
            session, reader=reader, hit_factory=lambda f: None,
            combat_factory=lambda s: combat,
        )
        with patch.object(hotel_engine, "turn_view", side_effect=fake_turn):
            result = engine.run()
        self.assertFalse(result.ok)
        self.assertEqual(result.message, "测试用战斗停止。")
        self.assertGreaterEqual(len(turns), 2)
        # The first frame already contains the badge: steer by proportional
        # turns, never by the blind sweep (bare "right", not "right_small").
        self.assertEqual(abs(turns[0][1]), vision.DOOR_TURN_PROBE_COUNTS)
        self.assertTrue(all(
            direction != hotel_engine.SEEK_TURN and step is not None
            and direction.startswith("right")
            for direction, step in turns
        ), turns)
        self.assertAlmostEqual(engine._door_gain, 0.2, delta=0.1)
        self.assertEqual(
            [a for a in session.actions if a[0] in ("down", "up")],
            [("down", "w"), ("up", "w")],
        )
        self.assertEqual(
            [a for a in session.actions if a[0] == "press"], [("press", "f")],
        )
        combat.run.assert_called_once()

    def test_hourglass_walk_stops_when_the_badge_drifts_off_centre(self):
        session = FakeSession()

        def reader(frame):
            downs = sum(1 for a in session.actions if a == ("down", "w"))
            if downs == 0:
                return room_view(
                    5, 12, "I", doors=(vision.HOURGLASS_AIM_X,),
                    prompt=False, boss_hint=True,
                )
            # 前进途中徽章滑到左侧：应立刻松开 W 回到转向对准，而不是按满 3 秒。
            return room_view(
                5, 12, "I", doors=(800,), prompt=False, boss_hint=True,
            )

        engine = HotelEngine(
            session, reader=reader, hit_factory=lambda f: None,
        )
        with patch.object(hotel_engine, "turn_view", side_effect=self.fake_turn):
            result = engine.run()
        self.assertFalse(result.ok)
        self.assertIn("按 Esc 保留进度并续订客房后未能重新进入房间", result.message)
        self.assertEqual(
            [a for a in session.actions if a[0] in ("down", "up")],
            [("down", "w"), ("up", "w")],
        )
        first_up = session.actions.index(("up", "w"))
        self.assertIn(("turn", "left_small"), session.actions[first_up:])

    def test_hourglass_search_keeps_a_briefly_missing_badge_in_memory(self):
        session = FakeSession()
        calls = {"n": 0}

        def reader(frame):
            calls["n"] += 1
            if calls["n"] <= 2:
                return room_view(
                    5, 12, "I", doors=(1200,), prompt=False, boss_hint=True,
                )
            # The badge OCR drops out for a frame while the camera turns.
            return room_view(5, 12, "I", prompt=False, boss_hint=True)

        engine = HotelEngine(
            session, reader=reader, hit_factory=lambda f: None,
        )
        with patch.object(
            hotel_engine, "HOURGLASS_SEARCH_TIMEOUT_SECONDS", 2.0,
        ), patch.object(hotel_engine, "turn_view", side_effect=self.fake_turn):
            result = engine.run()
        self.assertFalse(result.ok)
        self.assertIn("按 Esc 保留进度并续订客房后未能重新进入房间", result.message)
        turns = [a[1] for a in session.actions if a[0] == "turn"]
        self.assertGreaterEqual(len(turns), 2)
        # The first turns are guided by the badge; the blind sweep only starts
        # once the memory window ran out, not on the frame the OCR dropped.
        self.assertEqual(turns[0], "right_small")
        self.assertIn(hotel_engine.SEEK_TURN, turns)
        first_blind = turns.index(hotel_engine.SEEK_TURN)
        self.assertTrue(all(
            direction != hotel_engine.SEEK_TURN for direction in turns[:first_blind]
        ), turns)
        self.assertNotIn(("down", "w"), session.actions)
        self.assertNotIn(("press", "f"), session.actions)

    def test_hourglass_search_survives_hint_disappearing(self):
        session = FakeSession()
        calls = {"n": 0}

        def reader(frame):
            calls["n"] += 1
            if calls["n"] == 1:
                return room_view(5, 12, "I", prompt=False, boss_hint=True)
            # The hourglass hint OCR drops out after the first frame and the
            # door-selection prompt has not returned yet.
            return room_view(5, 12, "I", prompt=False)

        engine = HotelEngine(
            session, reader=reader, hit_factory=lambda f: None,
        )
        with patch.object(
            hotel_engine, "HOURGLASS_WALK_SECONDS", 0.1,
        ), patch.object(
            hotel_engine, "HOURGLASS_SEARCH_TIMEOUT_SECONDS", 0.6,
        ), patch.object(hotel_engine, "turn_view", side_effect=self.fake_turn):
            result = engine.run()
        self.assertFalse(result.ok)
        self.assertIn("按 Esc 保留进度并续订客房后未能重新进入房间", result.message)
        self.assertNotIn("房间提示消失后仍未找到下一扇门", result.message)
        self.assertGreaterEqual(
            sum(1 for action in session.actions if action[0] == "turn"), 1,
        )
        self.assertIn(("press", "esc"), session.actions)

    def test_hourglass_walk_starts_battle_when_prompt_appears(self):
        session = FakeSession()

        def reader(frame):
            if ("down", "w") in session.actions:
                return room_view(5, 12, "I", prompt=False, start=True)
            return room_view(
                5, 12, "I", doors=(vision.HOURGLASS_AIM_X,),
                prompt=False, boss_hint=True,
            )

        combat = Mock()
        combat.run.return_value = SimpleNamespace(
            ok=False, message="测试用战斗停止。",
            frame=np.zeros((1080, 1920, 3), dtype=np.uint8),
        )
        engine = HotelEngine(
            session, reader=reader, hit_factory=lambda f: None,
            combat_factory=lambda s: combat,
        )
        with patch.object(hotel_engine, "turn_view", side_effect=self.fake_turn):
            result = engine.run()
        self.assertFalse(result.ok)
        self.assertEqual(result.message, "测试用战斗停止。")
        self.assertEqual(
            [a for a in session.actions if a[0] in ("down", "up")],
            [("down", "w"), ("up", "w")],
        )
        self.assertEqual(
            [a for a in session.actions if a[0] == "turn"], [],
        )
        self.assertEqual(
            [a for a in session.actions if a[0] == "press"], [("press", "f")],
        )
        combat.run.assert_called_once()

    def test_hourglass_prompt_presses_f_without_waiting_for_a_confirm_frame(self):
        session = FakeSession()
        reads = {"n": 0, "prompt_at": None}

        def reader(frame):
            reads["n"] += 1
            if ("down", "w") in session.actions:
                if reads["prompt_at"] is None:
                    reads["prompt_at"] = reads["n"]
                # Template 60 frame: the F prompt is up while W is still held.
                return room_view(5, 12, "I", prompt=False, start=True)
            return room_view(
                5, 12, "I", doors=(vision.HOURGLASS_AIM_X,),
                prompt=False, boss_hint=True,
            )

        seen = []
        combat = Mock()

        def run_combat():
            seen.append((reads["n"], list(session.actions)))
            return SimpleNamespace(
                ok=False, message="测试用战斗停止。",
                frame=np.zeros((1080, 1920, 3), dtype=np.uint8),
            )

        combat.run.side_effect = run_combat
        engine = HotelEngine(
            session, reader=reader, hit_factory=lambda f: None,
            combat_factory=lambda s: combat,
        )
        with patch.object(hotel_engine, "turn_view", side_effect=self.fake_turn):
            result = engine.run()
        self.assertFalse(result.ok)
        self.assertEqual(result.message, "测试用战斗停止。")
        self.assertEqual(len(seen), 1)
        reads_at_combat, actions_at_combat = seen[0]
        # F is pressed on the frame that showed the prompt: no main-loop read
        # (and OCR round-trip) may happen first, or the character can coast
        # out of the interaction range.
        self.assertEqual(reads_at_combat, reads["prompt_at"])
        self.assertEqual(
            actions_at_combat[-2:], [("up", "w"), ("press", "f")],
        )
        self.assertEqual(combat.run.call_count, 1)

    def test_registered_run_ignores_missing_tier_during_hourglass_search(self):
        session = FakeSession()
        view = room_view(
            5, 12, "I", doors=(vision.HOURGLASS_AIM_X,),
            prompt=False, boss_hint=True,
        )
        view.wordmap[vision.ROOM_HUD] = (
            "进度", "5/12", vision.LAYER + "难度",
        )
        view.texts.pop(vision.ROOM_HUD_LINE, None)
        engine = HotelEngine(
            session, reader=lambda frame: view, hit_factory=lambda f: None,
        )
        engine.expected_tier = "I"
        engine.register_sent = True
        with patch.object(
            hotel_engine, "HOURGLASS_WALK_SECONDS", 0.1,
        ), patch.object(
            hotel_engine, "HOURGLASS_SEARCH_TIMEOUT_SECONDS", 0.5,
        ), patch.object(hotel_engine, "turn_view", side_effect=self.fake_turn):
            result = engine.run()
        self.assertFalse(result.ok)
        self.assertIn("按 Esc 保留进度并续订客房后未能重新进入房间", result.message)
        self.assertNotIn("难度", result.message)
        self.assertEqual(session.saved, ["stop"])
        self.assertIn(("down", "w"), session.actions)
        self.assertIn(("press", "esc"), session.actions)
        self.assertNotIn(("press", "f"), session.actions)

    def test_approach_keeps_walking_after_first_hold_until_the_start_prompt(self):
        session = FakeSession()

        def reader(frame):
            downs = sum(1 for a in session.actions if a == ("down", "w"))
            if downs == 0:
                return room_view(1, 3, "I", doors=(vision.DOOR_AIM_X,))
            if downs == 1:
                # The floating label fades while the walk is still in
                # progress.  The next action must keep holding W instead of
                # turning away to scan for an hourglass prompt.
                return room_view(1, 3, "I", doors=(), prompt=False)
            return room_view(1, 3, "I", doors=(), prompt=False, start=True)

        combat = Mock()
        combat.run.return_value = SimpleNamespace(
            ok=False, message="测试用战斗停止。",
            frame=np.zeros((1080, 1920, 3), dtype=np.uint8),
        )
        engine = HotelEngine(
            session, reader=reader, hit_factory=lambda f: None,
            combat_factory=lambda s: combat,
        )
        with patch.object(hotel_engine, "turn_view", side_effect=self.fake_turn):
            result = engine.run()
        self.assertFalse(result.ok)
        self.assertEqual(result.message, "测试用战斗停止。")
        self.assertEqual(
            [a for a in session.actions if a[0] in ("down", "up")],
            [("down", "w"), ("up", "w"), ("down", "w"), ("up", "w")],
        )
        self.assertEqual(
            [a for a in session.actions if a[0] == "turn"], [],
        )
        self.assertEqual(
            [a for a in session.actions if a[0] == "press"], [("press", "f")],
        )
        combat.run.assert_called_once()

    def test_approaching_battle_door_turns_left_when_icon_drifts_left(self):
        session = FakeSession()
        hold_start = {}
        turns = []

        def fake_turn(task, session, guard, direction, feature="旅馆", step=None):
            guard()
            session.actions.append(("turn", direction))
            turns.append((direction, step))

        def reader(frame):
            downs = sum(1 for a in session.actions if a == ("down", "w"))
            ups = sum(1 for a in session.actions if a == ("up", "w"))
            if downs == 0:
                return room_view(1, 3, "I", doors=(vision.DOOR_AIM_X,))
            if downs > ups:
                hold_start.setdefault(downs, session.time)
                if downs == 1:
                    if session.time - hold_start[1] >= 1.0:
                        return room_view(
                            1, 3, "I", prompt=False, doors=(700,),
                        )
                    return room_view(1, 3, "I", doors=(vision.DOOR_AIM_X,))
                return room_view(1, 3, "I", prompt=False, start=True)
            if turns:
                if downs >= 2:
                    return room_view(1, 3, "I", prompt=False, start=True)
                return room_view(
                    1, 3, "I", prompt=False, doors=(vision.DOOR_AIM_X,),
                )
            return room_view(1, 3, "I", prompt=False, doors=(700,))

        combat = Mock()
        combat.run.return_value = SimpleNamespace(
            ok=False, message="测试用战斗停止。",
            frame=np.zeros((1080, 1920, 3), dtype=np.uint8),
        )
        engine = HotelEngine(
            session, reader=reader, hit_factory=lambda f: None,
            combat_factory=lambda s: combat,
        )
        with patch.object(hotel_engine, "turn_view", side_effect=fake_turn):
            result = engine.run()
        self.assertFalse(result.ok)
        self.assertEqual(result.message, "测试用战斗停止。")
        self.assertEqual(len(turns), 1)
        self.assertTrue(turns[0][0].startswith("left"), turns)
        self.assertIsNotNone(turns[0][1])
        self.assertLess(turns[0][1], 0)
        self.assertEqual(
            [a for a in session.actions if a[0] in ("down", "up", "press")],
            [("down", "w"), ("up", "w"), ("down", "w"), ("up", "w"),
             ("press", "f")],
        )
        self.assertNotIn(("down", "s"), session.actions)
        combat.run.assert_called_once()

    def test_approaching_left_offset_battle_door_returns_alignment_turn(self):
        session = FakeSession()
        engine = HotelEngine(
            session, mode="III",
            reader=lambda frame: room_view(1, 3, "III", prompt=False),
            hit_factory=lambda f: None,
            clock=lambda: 10.0,
        )
        engine.register_sent = True
        engine.last_progress = (1, 3)
        engine.rooms = [(1, 3)]
        engine._approach_started_at = 5.0
        engine._approach_room = (1, 3)
        view = room_view(
            1, 3, "III", prompt=False, doors=(vision.DOOR_AIM_X - 120,),
        )
        action = engine._next_action(view, view.frame)
        self.assertIsNotNone(action)
        self.assertEqual(action.kind, "turn")
        self.assertTrue(action.key.startswith("left"))
        self.assertIsNotNone(action.step)
        self.assertLess(action.step, 0)
        self.assertEqual(engine._door_x, vision.DOOR_AIM_X - 120)

    def test_approaching_right_offset_battle_door_keeps_walking(self):
        session = FakeSession()
        engine = HotelEngine(
            session, mode="III",
            reader=lambda frame: room_view(1, 3, "III", prompt=False),
            hit_factory=lambda f: None,
            clock=lambda: 10.0,
        )
        engine.register_sent = True
        engine.last_progress = (1, 3)
        engine.rooms = [(1, 3)]
        engine._approach_started_at = 5.0
        engine._approach_room = (1, 3)
        view = room_view(
            1, 3, "III", prompt=False, doors=(vision.DOOR_AIM_X + 100,),
        )
        action = engine._next_action(view, view.frame)
        self.assertIsNotNone(action)
        self.assertEqual(
            (action.kind, action.label, action.key),
            ("walk", "继续靠近战斗门", "w"),
        )

    def test_approach_times_out_and_saves_frame_without_the_start_prompt(self):
        session = FakeSession()

        def reader(frame):
            downs = sum(1 for a in session.actions if a == ("down", "w"))
            if downs == 0:
                return room_view(1, 3, "I", doors=(vision.DOOR_AIM_X,))
            return room_view(1, 3, "I", doors=(), prompt=False)

        engine = HotelEngine(session, reader=reader, hit_factory=lambda f: None)
        with patch.object(hotel_engine, "turn_view", side_effect=self.fake_turn):
            result = engine.run()
        self.assertFalse(result.ok)
        self.assertIn("接近战斗门后仍未出现开战提示", result.message)
        # The door label is gone, but the player is already approaching the
        # chosen door: only walk blind for two holds, then reverse diagonally
        # with S+A / S+D until the bounded approach timeout rather than
        # turning away or catching on the doorframe with pure S.
        self.assertGreaterEqual(result.actions, 2)
        self.assertEqual(session.saved, ["stop"])
        self.assertEqual([a for a in session.actions if a[0] == "turn"], [])
        self.assertEqual(
            session.actions.count(("down", "w"))
            + session.actions.count(("down", "s")),
            result.actions,
        )
        self.assertEqual(
            session.actions.count(("down", "w")),
            1 + hotel_engine.APPROACH_BLIND_WALK_LIMIT,
        )
        self.assertGreaterEqual(session.actions.count(("down", "s")), 1)
        self.assertEqual(
            session.actions.count(("down", "s")),
            session.actions.count(("up", "s")),
        )
        side_downs = [
            a[1] for a in session.actions
            if a in (("down", "a"), ("down", "d"))
        ]
        self.assertGreaterEqual(len(side_downs), 2)
        self.assertEqual(
            side_downs,
            [
                hotel_engine.APPROACH_BACK_SIDES[
                    i % len(hotel_engine.APPROACH_BACK_SIDES)
                ]
                for i in range(len(side_downs))
            ],
        )
        for side in hotel_engine.APPROACH_BACK_SIDES:
            self.assertEqual(
                session.actions.count(("down", side)),
                session.actions.count(("up", side)),
            )
        for i, action in enumerate(session.actions):
            if action != ("down", "s"):
                continue
            # Every reverse is diagonal (never pure S), and both keys are
            # released with the strafe key first.
            side_action = session.actions[i + 1]
            self.assertIn(side_action, (("down", "a"), ("down", "d")))
            side = side_action[1]
            self.assertEqual(session.actions[i + 2], ("up", side))
            self.assertEqual(session.actions[i + 3], ("up", "s"))
        first_back = next(
            i for i, a in enumerate(session.actions)
            if a == ("down", "s")
        )
        last_forward = max(
            i for i, a in enumerate(session.actions)
            if a == ("up", "w")
        )
        self.assertLess(last_forward, first_back)
        self.assertNotIn(("press", "f"), session.actions)

    def test_approach_blind_walks_are_limited_then_s_finds_the_door_again(self):
        session = FakeSession()
        limit = hotel_engine.APPROACH_BLIND_WALK_LIMIT
        back_started_at = {}

        def reader(frame):
            w_downs = sum(1 for a in session.actions if a == ("down", "w"))
            s_downs = sum(1 for a in session.actions if a == ("down", "s"))
            s_ups = sum(1 for a in session.actions if a == ("up", "s"))
            if w_downs == 0:
                return room_view(1, 3, "I", doors=(vision.DOOR_AIM_X,))
            if s_downs == 0:
                return room_view(1, 3, "I", doors=(), prompt=False)
            if s_downs > s_ups:
                back_started_at.setdefault("time", session.time)
                if session.time - back_started_at["time"] >= 0.4:
                    return room_view(
                        1, 3, "I", doors=(vision.DOOR_AIM_X,),
                    )
                return room_view(1, 3, "I", doors=(), prompt=False)
            if w_downs >= limit + 2:
                return room_view(
                    1, 3, "I", doors=(), prompt=False, start=True,
                )
            return room_view(1, 3, "I", doors=(vision.DOOR_AIM_X,))

        combat = Mock()
        combat.run.return_value = SimpleNamespace(
            ok=False, message="测试用战斗停止。",
            frame=np.zeros((1080, 1920, 3), dtype=np.uint8),
        )
        engine = HotelEngine(
            session, reader=reader, hit_factory=lambda f: None,
            combat_factory=lambda s: combat,
        )
        with patch.object(hotel_engine, "turn_view", side_effect=self.fake_turn):
            result = engine.run()
        self.assertFalse(result.ok)
        self.assertEqual(result.message, "测试用战斗停止。")
        # First walk follows the visible icon.  Two more blind holds are
        # allowed, then a diagonal S+A backoff brings the icon back and one
        # final W reaches the start prompt.
        self.assertEqual(
            [a[1] for a in session.actions if a[0] == "down"],
            ["w"] * (limit + 1) + ["s", "a", "w"],
        )
        self.assertEqual(
            [a[1] for a in session.actions if a[0] == "up"],
            ["w"] * (limit + 1) + ["a", "s", "w"],
        )
        self.assertEqual(
            [a for a in session.actions if a[0] == "turn"], [],
        )
        self.assertEqual(
            [a for a in session.actions if a[0] == "press"], [("press", "f")],
        )
        combat.run.assert_called_once()

    def test_approaching_visible_icon_resets_backing_and_blind_walk_budget(self):
        session = FakeSession()
        engine = HotelEngine(
            session, mode="III",
            reader=lambda frame: room_view(
                1, 3, "III", prompt=False, doors=(vision.DOOR_AIM_X,),
            ),
            hit_factory=lambda f: None,
            clock=lambda: 10.0,
        )
        engine.register_sent = True
        engine.last_progress = (1, 3)
        engine.rooms = [(1, 3)]
        engine._approach_started_at = 5.0
        engine._approach_room = (1, 3)
        engine._approach_blind_walks = hotel_engine.APPROACH_BLIND_WALK_LIMIT
        engine._approach_backing = True
        view = room_view(
            1, 3, "III", prompt=False, doors=(vision.DOOR_AIM_X,),
        )
        action = engine._next_action(view, view.frame)
        self.assertIsNotNone(action)
        self.assertEqual(
            (action.kind, action.label, action.key),
            ("walk", "继续靠近战斗门", "w"),
        )
        self.assertEqual(engine._approach_blind_walks, 0)
        self.assertFalse(engine._approach_backing)

    def test_approaching_badge_right_of_aim_inside_alignment_band_keeps_walking(self):
        session = FakeSession()
        engine = HotelEngine(
            session, mode="III",
            reader=lambda frame: room_view(1, 3, "III", prompt=False),
            hit_factory=lambda f: None,
            clock=lambda: 10.0,
        )
        engine.register_sent = True
        engine.last_progress = (1, 3)
        engine.rooms = [(1, 3)]
        engine._approach_started_at = 5.0
        engine._approach_room = (1, 3)
        engine._approach_blind_walks = 1
        x = vision.DOOR_AIM_X + vision.DOOR_ALIGN_PX - 10
        view = room_view(1, 3, "III", prompt=False, doors=(x,))
        action = engine._next_action(view, view.frame)
        self.assertIsNotNone(action)
        self.assertEqual(
            (action.kind, action.label, action.key),
            ("walk", "继续靠近战斗门", "w"),
        )
        # A badge just right of the aim point is still this door's badge: it
        # must not burn a blind walk and must not trigger the back-off.
        self.assertEqual(engine._approach_blind_walks, 0)
        self.assertFalse(engine._approach_walk_blind)
        self.assertFalse(engine._approach_backing)
        self.assertEqual(engine._door_x, x)

    def test_backing_off_stops_when_battle_door_reappears_right_of_aim(self):
        session = FakeSession()
        engine = HotelEngine(
            session, mode="III",
            reader=lambda frame: room_view(1, 3, "III", prompt=False),
            hit_factory=lambda f: None,
            clock=lambda: 10.0,
        )
        engine.register_sent = True
        engine.last_progress = (1, 3)
        engine.rooms = [(1, 3)]
        engine._approach_started_at = 5.0
        engine._approach_room = (1, 3)
        engine._approach_blind_walks = hotel_engine.APPROACH_BLIND_WALK_LIMIT
        engine._approach_backing = True
        view = room_view(1, 3, "III", prompt=False, doors=(1146,))
        action = engine._next_action(view, view.frame)
        self.assertIsNotNone(action)
        self.assertEqual(action.kind, "turn")
        self.assertTrue(action.key.startswith("right"), action.key)
        self.assertGreater(action.step, 0)
        # The door reappearing on the right ends the back-off immediately and
        # restarts the approach window that counted down while it was lost.
        self.assertFalse(engine._approach_backing)
        self.assertEqual(engine._approach_blind_walks, 0)
        self.assertEqual(engine._approach_started_at, 10.0)
        self.assertEqual(engine._door_x, 1146)
        self.assertTrue(engine._approach_realign)

    def test_realigning_battle_door_keeps_steering_while_right_of_aim(self):
        session = FakeSession()
        engine = HotelEngine(
            session, mode="III",
            reader=lambda frame: room_view(1, 3, "III", prompt=False),
            hit_factory=lambda f: None,
            clock=lambda: 10.0,
        )
        engine.register_sent = True
        engine.last_progress = (1, 3)
        engine.rooms = [(1, 3)]
        engine._approach_started_at = 5.0
        engine._approach_room = (1, 3)
        engine._approach_realign = True
        view = room_view(1, 3, "III", prompt=False, doors=(1000,))
        action = engine._next_action(view, view.frame)
        self.assertIsNotNone(action)
        self.assertEqual(action.kind, "turn")
        self.assertTrue(action.key.startswith("right"), action.key)
        # Once inside the alignment band the realign state ends and the run
        # walks in again.
        view = room_view(1, 3, "III", prompt=False, doors=(910,))
        action = engine._next_action(view, view.frame)
        self.assertIsNotNone(action)
        self.assertEqual(
            (action.kind, action.label, action.key),
            ("walk", "继续靠近战斗门", "w"),
        )
        self.assertFalse(engine._approach_realign)

    def test_backing_off_resumes_approach_when_right_door_reappears(self):
        session = FakeSession()
        position = {"x": 1146}
        back_started = {}
        turns = []

        def fake_turn(task, session, guard, direction, feature="旅馆", step=None):
            guard()
            session.actions.append(("turn", direction))
            turns.append(step)
            if step:
                position["x"] -= round(step * 0.144)

        def reader(frame):
            w_downs = sum(1 for a in session.actions if a == ("down", "w"))
            s_downs = sum(1 for a in session.actions if a == ("down", "s"))
            s_ups = sum(1 for a in session.actions if a == ("up", "s"))
            if w_downs == 0:
                return room_view(1, 3, "I", doors=(vision.DOOR_AIM_X,))
            if s_downs == 0:
                return room_view(1, 3, "I", doors=(), prompt=False)
            if s_downs > s_ups:
                back_started.setdefault("time", session.time)
                if session.time - back_started["time"] >= 0.4:
                    position["x"] = 1146
                    return room_view(1, 3, "I", doors=(position["x"],))
                return room_view(1, 3, "I", doors=(), prompt=False)
            if w_downs >= 4:
                return room_view(1, 3, "I", prompt=False, start=True)
            return room_view(1, 3, "I", doors=(position["x"],))

        combat = Mock()
        combat.run.return_value = SimpleNamespace(
            ok=False, message="测试用战斗停止。",
            frame=np.zeros((1080, 1920, 3), dtype=np.uint8),
        )
        engine = HotelEngine(
            session, reader=reader, hit_factory=lambda f: None,
            combat_factory=lambda s: combat,
        )
        with patch.object(hotel_engine, "turn_view", side_effect=fake_turn):
            result = engine.run()
        self.assertFalse(result.ok)
        self.assertEqual(result.message, "测试用战斗停止。")
        # While backing off the right-offset door badge appeared: the run must
        # stop reversing, turn right onto it, walk in and press F.
        self.assertEqual(session.actions.count(("down", "w")), 4)
        self.assertEqual(session.actions.count(("down", "s")), 1)
        self.assertEqual(session.actions.count(("up", "s")), 1)
        self.assertTrue(turns, session.actions)
        self.assertTrue(all(step and step > 0 for step in turns), turns)
        self.assertTrue(
            all(a[1].startswith("right") for a in session.actions
                if a[0] == "turn"),
        )
        self.assertEqual(
            [a for a in session.actions if a[0] == "press"], [("press", "f")],
        )
        combat.run.assert_called_once()

    def test_approaching_without_hint_keeps_walking_when_door_disappears(self):
        session = FakeSession()
        engine = HotelEngine(
            session, mode="III",
            reader=lambda frame: room_view(
                1, 3, "III", prompt=False, doors=(),
            ),
            hit_factory=lambda f: None,
            clock=lambda: 10.0,
        )
        engine.register_sent = True
        engine.last_progress = (1, 3)
        engine.rooms = [(1, 3)]
        engine._approach_started_at = 5.0
        engine._approach_room = (1, 3)
        view = room_view(1, 3, "III", prompt=False, doors=())
        action = engine._next_action(view, view.frame)
        self.assertIsNotNone(action)
        self.assertEqual(
            (action.kind, action.label, action.key),
            ("walk", "继续靠近战斗门", "w"),
        )

    def test_approaching_battle_hint_keeps_walking_without_turning_to_hourglass(self):
        session = FakeSession()
        engine = HotelEngine(
            session, mode="III",
            reader=lambda frame: room_view(
                4, 12, "III", prompt=False, boss_hint=True,
            ),
            hit_factory=lambda f: None,
            clock=lambda: 10.0,
        )
        engine.register_sent = True
        engine.last_progress = (4, 12)
        engine.rooms = [(4, 12)]
        engine._approach_started_at = 5.0
        engine._approach_room = (4, 12)
        view = room_view(4, 12, "III", prompt=False, boss_hint=True)
        action = engine._next_action(view, view.frame)
        self.assertIsNotNone(action)
        self.assertEqual(
            (action.kind, action.label, action.key),
            ("walk", "继续靠近战斗门", "w"),
        )

    def test_walk_to_elite_door_keeps_approaching_after_hint_switches_to_battle(self):
        session = FakeSession()
        hold_start = {}

        def reader(frame):
            downs = sum(1 for a in session.actions if a == ("down", "w"))
            ups = sum(1 for a in session.actions if a == ("up", "w"))
            if downs == 0:
                return room_view(4, 12, "III", doors=(vision.DOOR_AIM_X,))
            if downs > ups:
                hold_start.setdefault(downs, session.time)
                if downs == 1 and session.time - hold_start[1] >= 2.0:
                    # The door label drifts off-centre while walking and the
                    # left hint switches to 「开启战斗」 before the F prompt
                    # becomes readable.  The task must not turn away here.
                    return room_view(
                        4, 12, "III", prompt=False, boss_hint=True,
                        doors=(1250,),
                    )
                if downs >= 2:
                    return room_view(4, 12, "III", prompt=False, start=True)
                return room_view(4, 12, "III", doors=(vision.DOOR_AIM_X,))
            turns = sum(1 for a in session.actions if a[0] == "turn")
            if turns:
                return room_view(4, 12, "III", prompt=False, start=True)
            if downs == 1:
                return room_view(
                    4, 12, "III", prompt=False, boss_hint=True, doors=(),
                )
            return room_view(4, 12, "III", prompt=False, start=True)

        combat = Mock()
        combat.run.return_value = SimpleNamespace(
            ok=False, message="测试用战斗停止。",
            frame=np.zeros((1080, 1920, 3), dtype=np.uint8),
        )
        engine = HotelEngine(
            session, mode="III", reader=reader, hit_factory=lambda f: None,
            combat_factory=lambda s: combat,
        )
        with patch.object(hotel_engine, "turn_view", side_effect=self.fake_turn):
            result = engine.run()
        self.assertFalse(result.ok)
        self.assertEqual(result.message, "测试用战斗停止。")
        self.assertEqual(
            [a for a in session.actions if a[0] in ("down", "up", "press")],
            [("down", "w"), ("up", "w"), ("down", "w"), ("up", "w"),
             ("press", "f")],
        )
        self.assertEqual([a for a in session.actions if a[0] == "turn"], [])
        combat.run.assert_called_once()

    def test_walk_saves_frame_when_special_page_appears(self):
        session = FakeSession()
        counter = {"n": 0}

        def reader(frame):
            counter["n"] += 1
            if counter["n"] <= 2:
                return room_view(1, 3, "I", doors=(vision.DOOR_AIM_X,))
            return StubView(texts={vision.MODAL_TITLE: "客房寻珍"})

        engine = HotelEngine(session, reader=reader, hit_factory=lambda f: None)
        result = engine.run()
        self.assertFalse(result.ok)
        self.assertIn("客房寻珍", result.message)
        self.assertEqual(session.actions, [("down", "w"), ("up", "w")])
        self.assertEqual(session.saved, ["stop"])

    def test_shop_page_is_left_with_escape_without_buying(self):
        session = FakeSession()

        def reader(frame):
            presses = sum(1 for action in session.actions if action == ("press", "esc"))
            if presses == 0:
                return StubView(texts={
                    vision.ROOM_TITLE: "商店", vision.SHOP_BUY: "购买",
                })
            return StubView(texts={vision.MODAL_TITLE: "客房寻珍"})

        engine = HotelEngine(session, reader=reader, hit_factory=lambda f: None)
        engine.register_sent = True
        engine.expected_tier = "I"
        engine.last_progress = (1, 3)
        result = engine.run()
        self.assertFalse(result.ok)
        self.assertIn("客房寻珍", result.message)
        self.assertEqual(
            [a for a in session.actions if a[0] == "press"],
            [("press", "esc")],
        )
        self.assertEqual(_clicks(session), [])

    def test_shop_page_escape_retries_are_bounded(self):
        session = FakeSession()
        engine = HotelEngine(
            session,
            reader=lambda frame: StubView(texts={
                vision.ROOM_TITLE: "商店", vision.SHOP_BUY: "购买",
            }),
            hit_factory=lambda f: None,
        )
        result = engine.run()
        self.assertFalse(result.ok)
        self.assertIn("商店页面按 Esc 后仍未离开", result.message)
        self.assertEqual(
            [a for a in session.actions if a[0] == "press"],
            [("press", "esc")] * hotel_engine.MAX_SHOP_EXITS,
        )
        self.assertEqual(_clicks(session), [])

    def test_full_free_run_selects_cards_declines_bonus_and_exits(self):
        session = FakeSession()
        combat = Mock()
        combat.run.return_value = SimpleNamespace(ok=True, message="战斗胜利。", frame=None)

        def reader(frame):
            press_f = sum(1 for a in session.actions if a == ("press", "f"))
            selects = sum(1 for a in session.actions if a == ("press", "2"))
            clicks = len(_clicks(session))
            downs = sum(1 for a in session.actions if a == ("down", "w"))
            turns = sum(1 for a in session.actions if a[0] == "turn")
            if press_f == 0:
                return room_view(1, 1, "I", prompt=False, start=True)
            if press_f == 1:
                if selects < 1:
                    return card_view("催化剂选择", selected=False)
                return card_view("催化剂选择", selected=True)
            if press_f == 2:
                if selects < 2:
                    return card_view("礼宾卡选择", selected=False)
                return card_view("礼宾卡选择", selected=True)
            if press_f == 3 and clicks == 0:
                if turns == 0:
                    return final_target_view("reward", x=1074, current=1, total=1)
                if downs == 0:
                    return final_target_view("reward", x=960, current=1, total=1)
                return final_target_view(
                    "reward", x=960, interaction="领取奖励", current=1, total=1,
                )
            if press_f == 4 and clicks == 0:
                return bonus_modal_view()
            if clicks == 1 and press_f == 4:
                if turns == 1:
                    return final_target_view("exit", x=809, current=1, total=1)
                if downs < 2:
                    return final_target_view("exit", x=960, current=1, total=1)
                return final_target_view(
                    "exit", x=960, interaction="退房离店", current=1, total=1,
                )
            if clicks == 1 and press_f == 5:
                return reward_popup_view()
            if clicks == 2:
                return settlement_page_view()
            return home_view()

        engine = HotelEngine(
            session, mode="lowest", reader=reader, hit_factory=lambda f: None,
            combat_factory=lambda s: combat,
        )
        with patch.object(
            hotel_engine, "turn_view", side_effect=self.fake_turn,
        ):
            result = engine.run()
        self.assertTrue(result.ok, f"{result.message} actions={session.actions}")
        self.assertEqual(result.rooms, ((1, 1),))
        self.assertIn("已完成希尔伯特旅馆免费流程并退出", result.message)
        self.assertIn("1/1", result.message)
        self.assertEqual([c[1:] for c in _clicks(session)], [
            (615, 755), (300, 800), (793, 988),
        ])
        self.assertEqual(
            sum(1 for a in session.actions if a == ("press", "f")), 5,
        )
        self.assertEqual(
            sum(1 for a in session.actions if a == ("press", "2")), 2,
        )
        combat.run.assert_called_once()

    def test_full_run_claims_double_reward_and_exits_from_checkout_prompt(self):
        session = FakeSession()
        combat = Mock()
        combat.run.return_value = SimpleNamespace(ok=True, message="战斗胜利。", frame=None)

        def reader(frame):
            press_f = sum(1 for a in session.actions if a == ("press", "f"))
            clicks = len(_clicks(session))
            downs = sum(1 for a in session.actions if a == ("down", "w"))
            turns = sum(1 for a in session.actions if a[0] == "turn")
            if press_f == 0:
                return room_view(1, 1, "I", prompt=False, start=True)
            if press_f == 1 and clicks == 0:
                if turns == 0:
                    return final_target_view("reward", x=1074, current=1, total=1)
                if downs == 0:
                    return final_target_view("reward", x=960, current=1, total=1)
                return final_target_view(
                    "reward", x=960, interaction="领取奖励", current=1, total=1,
                )
            if press_f == 2 and clicks == 0:
                return bonus_modal_view()
            if clicks == 1 and press_f == 2:
                if turns == 1:
                    return final_target_view("exit", x=809, current=1, total=1)
                if downs < 2:
                    return final_target_view("exit", x=960, current=1, total=1)
                return final_target_view(
                    "exit", x=960, interaction="退房离店", current=1, total=1,
                )
            if clicks == 1 and press_f == 3:
                return reward_popup_view()
            if clicks == 2:
                return settlement_page_view()
            return home_view()

        engine = HotelEngine(
            session, mode="lowest", reader=reader, hit_factory=lambda f: None,
            combat_factory=lambda s: combat, reward="double",
        )
        with patch.object(
            hotel_engine, "turn_view", side_effect=self.fake_turn,
        ):
            result = engine.run()
        self.assertTrue(result.ok, f"{result.message} actions={session.actions}")
        self.assertIn("已完成希尔伯特旅馆流程并退出", result.message)
        self.assertIn("结算奖励：双倍领取", result.message)
        self.assertNotIn("免费流程", result.message)
        self.assertEqual([c[1:] for c in _clicks(session)], [
            (1303, 761), (300, 800), (793, 988),
        ])
        self.assertEqual(
            sum(1 for a in session.actions if a == ("press", "f")), 3,
        )
        self.assertEqual(
            sum(1 for a in session.actions if a == ("press", "2")), 0,
        )
        combat.run.assert_called_once()

    def _cleared_final_engine(self, reader):
        session = FakeSession()
        engine = HotelEngine(
            session, reader=reader, hit_factory=lambda f: None,
        )
        engine.register_sent = True
        engine.expected_tier = "I"
        engine._tier_verified = True
        engine.last_progress = (12, 12)
        engine._final_cleared_room = (12, 12)
        engine._set_final_stage("reward")
        return session, engine

    def test_final_cleared_hint_only_never_presses_f_without_target(self):
        view = settlement_prompt_view(12, 12, interaction="")
        session, engine = self._cleared_final_engine(lambda frame: view)
        action = engine._next_action(view, view.frame)
        self.assertEqual((action.kind, action.key), ("turn", hotel_engine.SEEK_TURN))
        self.assertNotEqual(action.kind, "press")
        session.time = hotel_engine.FINAL_TARGET_SEARCH_TIMEOUT_SECONDS
        action = engine._next_action(view, view.frame)
        self.assertEqual((action.kind, action.key), ("press", "esc"))
        self.assertEqual(action.label, hotel_engine.RECOVERY_ESC_LABEL)
        self.assertTrue(engine._recovery_active)
        self.assertEqual(
            [a for a in session.actions if a[0] == "press"], [],
        )

    def test_final_cleared_steers_to_reward_then_checkout_target(self):
        session, engine = self._cleared_final_engine(
            lambda frame: final_target_view("reward"),
        )
        far = final_target_view("reward", x=1074)
        action = engine._next_action(far, far.frame)
        self.assertEqual((action.kind, action.key), ("turn", "right_small"))
        self.assertIn("住宿激励", action.label)
        aligned = final_target_view("reward", x=960)
        action = engine._next_action(aligned, aligned.frame)
        self.assertEqual((action.kind, action.key), ("walk_final", "w"))
        self.assertIn("住宿激励", action.label)
        prompt = final_target_view("reward", x=960, interaction="领取奖励")
        action = engine._next_action(prompt, prompt.frame)
        self.assertEqual((action.kind, action.key), ("press", "f"))
        self.assertEqual(action.label, vision.SETTLEMENT_REWARD_PRESS)
        wrong = final_target_view("reward", x=960, interaction="退房离店")
        action = engine._next_action(wrong, wrong.frame)
        self.assertNotEqual(action.kind, "press")

        engine._set_final_stage("exit")
        exit_far = final_target_view("exit", x=809)
        action = engine._next_action(exit_far, exit_far.frame)
        self.assertEqual((action.kind, action.key), ("turn", "left_small"))
        self.assertIn("退房离店", action.label)
        exit_prompt = final_target_view(
            "exit", x=960, interaction="退房离店",
        )
        action = engine._next_action(exit_prompt, exit_prompt.frame)
        self.assertEqual((action.kind, action.key), ("press", "f"))
        self.assertEqual(action.label, vision.SETTLEMENT_EXIT_PRESS)
        wrong = final_target_view("exit", x=960, interaction="领取奖励")
        action = engine._next_action(wrong, wrong.frame)
        self.assertNotEqual(action.kind, "press")

    def test_final_cleared_settlement_search_times_out_without_target(self):
        session = FakeSession()
        combat = Mock()
        combat.run.return_value = SimpleNamespace(
            ok=True, message="战斗胜利。", frame=None,
        )

        def reader(frame):
            press_f = sum(1 for a in session.actions if a == ("press", "f"))
            if press_f == 0:
                return room_view(12, 12, "I", prompt=False, start=True)
            return room_view(12, 12, "I", prompt=False, boss_hint=True)

        engine = HotelEngine(
            session, mode="lowest", reader=reader, hit_factory=lambda f: None,
            combat_factory=lambda s: combat,
        )
        with patch.object(hotel_engine, "turn_view", side_effect=self.fake_turn):
            result = engine.run()
        self.assertFalse(result.ok)
        self.assertIn("按 Esc 保留进度并续订客房后未能重新进入房间", result.message)
        combat.run.assert_called_once()
        self.assertFalse(
            any(action[0] in ("down", "up") for action in session.actions),
        )
        self.assertTrue(
            any(
                action == ("turn", hotel_engine.SEEK_TURN)
                for action in session.actions
            ),
        )
        presses = [a for a in session.actions if a[0] == "press"]
        self.assertEqual(presses[0], ("press", "f"))
        self.assertTrue(any(a == ("press", "esc") for a in presses))

    def test_final_exit_stage_survives_settlement_search_recovery(self):
        hint_only = settlement_prompt_view(12, 12, interaction="")
        session, engine = self._cleared_final_engine(lambda frame: hint_only)
        engine._set_final_stage("exit")
        first = engine._next_action(hint_only, hint_only.frame)
        self.assertEqual(first.kind, "turn")
        session.time = hotel_engine.FINAL_TARGET_SEARCH_TIMEOUT_SECONDS
        action = engine._next_action(hint_only, hint_only.frame)
        self.assertEqual((action.kind, action.key), ("press", "esc"))
        self.assertTrue(engine._recovery_active)

        recovered_at = session.time + 1.0
        engine._finish_recovery(recovered_at, (12, 12))
        self.assertEqual(engine._final_cleared_room, (12, 12))
        self.assertEqual(engine._final_stage, "exit")
        self.assertFalse(engine._recovery_active)

        session.time = recovered_at
        exit_target = final_target_view("exit", x=960)
        action = engine._next_action(exit_target, exit_target.frame)
        self.assertEqual(action.kind, "walk_final")
        self.assertIn("退房离店", action.label)

    def test_final_reward_without_hint_gets_fresh_search_after_recovery(self):
        no_hint = room_view(12, 12, "I", prompt=False)
        session, engine = self._cleared_final_engine(lambda frame: no_hint)
        engine._begin_recovery(0.0, "最终房结算点搜索超时")
        engine._finish_recovery(1.0, (12, 12))
        self.assertEqual(engine._final_cleared_room, (12, 12))
        self.assertEqual(engine._final_stage, "reward")

        session.time = 1.0
        action = engine._next_action(no_hint, no_hint.frame)
        self.assertEqual(action.kind, "turn")
        self.assertIsNone(engine._prompt_missing_since)
        self.assertEqual(engine._settlement_search_since, 1.0)

        session.time = 1.0 + hotel_engine.ROOM_PROMPT_SEARCH_TIMEOUT_SECONDS + 1.0
        action = engine._next_action(no_hint, no_hint.frame)
        self.assertEqual(action.kind, "turn")
        self.assertFalse(engine._recovery_active)

    def test_final_room_walks_to_target_then_starts_boss(self):
        session = FakeSession()
        combat = Mock()
        combat.run.return_value = SimpleNamespace(
            ok=False, message="测试用战斗停止。", frame=None,
        )

        def reader(frame):
            downs = sum(1 for a in session.actions if a == ("down", "w"))
            return room_view(
                12, 12, "I", prompt=False, boss_hint=True,
                doors=(vision.HOURGLASS_AIM_X,), start=downs > 0,
            )

        engine = HotelEngine(
            session, mode="lowest", reader=reader, hit_factory=lambda f: None,
            combat_factory=lambda s: combat,
        )
        result = engine.run()
        self.assertFalse(result.ok)
        self.assertEqual(result.message, "测试用战斗停止。")
        self.assertEqual(
            [a for a in session.actions if a[0] in ("down", "up")],
            [("down", "w"), ("up", "w")],
        )
        self.assertEqual(
            [a for a in session.actions if a[0] == "press"], [("press", "f")],
        )
        combat.run.assert_called_once()

    def test_final_room_boss_hint_alone_turns_to_the_hourglass_then_starts_boss(self):
        session = FakeSession()
        combat = Mock()
        combat.run.return_value = SimpleNamespace(
            ok=False, message="测试用战斗停止。", frame=None,
        )

        def reader(frame):
            turns = sum(1 for a in session.actions if a[0] == "turn")
            if turns == 0:
                return room_view(12, 12, "I", prompt=False, boss_hint=True)
            downs = sum(1 for a in session.actions if a == ("down", "w"))
            if downs == 0:
                return room_view(
                    12, 12, "I", prompt=False, boss_hint=True,
                    doors=(vision.HOURGLASS_AIM_X,),
                )
            return room_view(12, 12, "I", prompt=False, start=True)

        engine = HotelEngine(
            session, mode="lowest", reader=reader,
            hit_factory=lambda f: None,
            combat_factory=lambda s: combat,
        )
        with patch.object(hotel_engine, "turn_view", side_effect=self.fake_turn):
            result = engine.run()
        self.assertFalse(result.ok)
        self.assertEqual(result.message, "测试用战斗停止。")
        self.assertEqual(
            [a for a in session.actions if a[0] in ("down", "up")],
            [("down", "w"), ("up", "w")],
        )
        first_turn = session.actions.index(("turn", hotel_engine.SEEK_TURN))
        first_walk = session.actions.index(("down", "w"))
        first_press = session.actions.index(("press", "f"))
        self.assertLess(first_turn, first_walk)
        self.assertLess(first_walk, first_press)
        self.assertEqual(
            [a for a in session.actions if a[0] == "press"], [("press", "f")],
        )
        self.assertEqual(
            [a for a in session.actions if a[0] == "turn"],
            [("turn", hotel_engine.SEEK_TURN)],
        )
        combat.run.assert_called_once()

    def test_card_select_retries_number_key_until_gold(self):
        session = FakeSession()

        def reader(frame):
            selects = sum(1 for a in session.actions if a == ("press", "2"))
            confirms = sum(1 for a in session.actions if a == ("press", "f"))
            if confirms:
                return home_view()
            return card_view("催化剂选择", selected=selects >= 3)

        engine = HotelEngine(
            session, mode="lowest",
            reader=reader,
        )
        engine._exit_clicked_at = 0.0
        result = engine.run()
        self.assertTrue(result.ok, result.message)
        self.assertGreater(session.time, 3.0)
        self.assertEqual(_clicks(session), [])
        self.assertEqual(session.actions.count(("press", "2")), 3)
        self.assertEqual(session.actions.count(("press", "f")), 1)

    def test_souvenir_selection_uses_number_key_then_confirms(self):
        session = FakeSession()

        def reader(frame):
            selects = sum(1 for a in session.actions if a == ("press", "2"))
            confirms = sum(1 for a in session.actions if a == ("press", "f"))
            if confirms:
                return home_view()
            return card_view("纪念品选择", selected=selects >= 2)

        engine = HotelEngine(
            session, mode="lowest", reader=reader,
        )
        engine._exit_clicked_at = 0.0
        result = engine.run()
        self.assertTrue(result.ok, result.message)
        self.assertEqual(_clicks(session), [])
        self.assertEqual(session.actions.count(("press", "2")), 2)
        self.assertEqual(session.actions.count(("press", "f")), 1)

    def test_consecutive_same_title_cards_use_fresh_selection_state(self):
        session = FakeSession()

        def reader(frame):
            selects = sum(1 for a in session.actions if a == ("press", "2"))
            confirms = sum(1 for a in session.actions if a == ("press", "f"))
            if confirms == 0:
                return card_view("礼宾卡选择", selected=selects >= 1)
            if confirms == 1:
                return card_view("礼宾卡选择", selected=selects >= 2)
            return home_view()

        engine = HotelEngine(session, mode="lowest", reader=reader)
        engine._exit_clicked_at = 0.0
        result = engine.run()
        self.assertTrue(result.ok, result.message)
        self.assertEqual(session.actions.count(("press", "2")), 2)
        self.assertEqual(session.actions.count(("press", "f")), 2)

    def test_card_selection_is_handled_before_registration_or_first_room(self):
        session = FakeSession()
        engine = HotelEngine(
            session, mode="lowest",
            reader=lambda frame: card_view("礼宾卡选择", selected=False),
            hit_factory=lambda f: None,
        )
        view = card_view("礼宾卡选择", selected=False)
        action = engine._next_action(view, view.frame)
        self.assertIsNotNone(action)
        self.assertEqual((action.kind, action.key), ("press", "2"))

    def test_card_confirm_does_not_repeat_while_page_persists(self):
        session = FakeSession()
        engine = HotelEngine(
            session, mode="lowest",
            reader=lambda frame: card_view("催化剂选择", selected=True),
        )
        result = engine.run()
        self.assertFalse(result.ok)
        self.assertIn("确认后选卡页面未切换", result.message)
        self.assertEqual(
            [a for a in session.actions if a[0] == "press"], [("press", "f")],
        )

    def test_card_tooltip_closes_then_selects_and_confirms(self):
        session = FakeSession()

        def reader(frame):
            selects = sum(1 for a in session.actions if a == ("press", "2"))
            confirms = sum(1 for a in session.actions if a == ("press", "f"))
            if confirms:
                return home_view()
            if not _clicks(session):
                return card_view("催化剂选择", selected=False, tooltip=True)
            return card_view("催化剂选择", selected=selects >= 1)

        engine = HotelEngine(session, mode="lowest", reader=reader)
        engine._exit_clicked_at = 0.0
        result = engine.run()
        self.assertTrue(result.ok, result.message)
        self.assertEqual(_clicks(session), [("click", 300, 800)])
        self.assertEqual(session.actions.count(("press", "2")), 1)
        self.assertEqual(session.actions.count(("press", "f")), 1)

    def test_card_tooltip_after_confirm_clears_stale_confirm_timer(self):
        session = FakeSession()

        def reader(frame):
            confirms = sum(1 for a in session.actions if a == ("press", "f"))
            if confirms >= 2:
                return home_view()
            if confirms == 1 and not _clicks(session):
                # The tooltip opened over the controls after F was sent.
                return card_view("催化剂选择", selected=True, tooltip=True)
            return card_view("催化剂选择", selected=True)

        engine = HotelEngine(session, mode="lowest", reader=reader)
        engine._exit_clicked_at = 0.0
        result = engine.run()
        self.assertTrue(result.ok, result.message)
        self.assertEqual(_clicks(session), [("click", 300, 800)])
        self.assertEqual(session.actions.count(("press", "f")), 2)
        self.assertLess(session.time, hotel_engine.CARD_CONFIRM_TIMEOUT_SECONDS)

    def test_card_tooltip_stops_after_bounded_clicks(self):
        session = FakeSession()
        engine = HotelEngine(
            session, mode="lowest",
            reader=lambda frame: card_view(
                "催化剂选择", selected=False, tooltip=True,
            ),
        )
        result = engine.run()
        self.assertFalse(result.ok)
        self.assertIn("关闭词条提示后仍未回到选卡页", result.message)
        self.assertEqual(
            session.actions.count(("click", 300, 800)),
            hotel_engine.MAX_CARD_TOOLTIP_CLICKS,
        )
        self.assertEqual(session.actions.count(("press", "2")), 0)
        self.assertEqual(session.actions.count(("press", "f")), 0)

    def test_catalyst_reshape_is_confirmed_with_f_and_continues(self):
        session = FakeSession()

        def reader(frame):
            confirms = sum(1 for a in session.actions if a == ("press", "f"))
            if confirms:
                return home_view()
            return card_view("催化剂重塑", selected=False)

        engine = HotelEngine(session, mode="lowest", reader=reader)
        engine._exit_clicked_at = 0.0
        result = engine.run()
        self.assertTrue(result.ok, result.message)
        self.assertEqual(session.actions.count(("press", "f")), 1)
        self.assertEqual(session.actions.count(("press", "2")), 0)
        self.assertEqual(_clicks(session), [])

    def test_catalyst_reshape_retries_f_until_page_changes(self):
        session = FakeSession()

        def reader(frame):
            confirms = sum(1 for a in session.actions if a == ("press", "f"))
            if confirms >= 3:
                return home_view()
            return card_view("催化剂重塑", selected=False)

        engine = HotelEngine(session, mode="lowest", reader=reader)
        engine._exit_clicked_at = 0.0
        result = engine.run()
        self.assertTrue(result.ok, result.message)
        self.assertEqual(session.actions.count(("press", "f")), 3)
        self.assertGreater(
            session.time, hotel_engine.RESHAPE_CONFIRM_RETRY_SECONDS * 2,
        )

    def test_catalyst_reshape_stops_after_bounded_f_retries(self):
        session = FakeSession()
        engine = HotelEngine(
            session, mode="lowest",
            reader=lambda frame: card_view("催化剂重塑", selected=False),
        )
        result = engine.run()
        self.assertFalse(result.ok)
        self.assertIn("催化剂重塑：按F确认后页面仍未切换", result.message)
        self.assertEqual(session.actions.count(("press", "f")), 3)
        self.assertEqual(session.actions.count(("press", "2")), 0)

    def test_walk_releases_w_for_reshape_page_before_confirming(self):
        session = FakeSession()
        counter = {"n": 0}

        def reader(frame):
            counter["n"] += 1
            if counter["n"] <= 2:
                return room_view(1, 3, "I", doors=(vision.DOOR_AIM_X,))
            if not any(action == ("press", "f") for action in session.actions):
                return card_view("催化剂重塑", selected=False)
            return StubView(texts={vision.MODAL_TITLE: "客房寻珍"})

        engine = HotelEngine(session, reader=reader, hit_factory=lambda f: None)
        result = engine.run()
        self.assertFalse(result.ok)
        self.assertIn("客房寻珍", result.message)
        self.assertEqual(
            [a for a in session.actions if a[0] in ("down", "up", "press")],
            [("down", "w"), ("up", "w"), ("press", "f")],
        )

    def test_bonus_click_retries_are_bounded(self):
        session = FakeSession()
        engine = HotelEngine(
            session, mode="lowest",
            reader=lambda frame: bonus_modal_view(),
            hit_factory=lambda f: None,
        )
        result = engine.run()
        self.assertFalse(result.ok)
        self.assertIn("住宿激励：点击放弃后仍未关闭", result.message)
        self.assertIn("未消耗精力", result.message)
        self.assertEqual([c[1:] for c in _clicks(session)], [(615, 755)] * 3)

    def test_double_and_single_reward_click_retries_are_bounded(self):
        for reward, point, label in (
            ("double", (1303, 761), "双倍领取"),
            ("single", (960, 761), "单倍领取"),
        ):
            with self.subTest(reward=reward):
                session = FakeSession()
                engine = HotelEngine(
                    session, mode="lowest",
                    reader=lambda frame: bonus_modal_view(),
                    hit_factory=lambda f: None, reward=reward,
                )
                result = engine.run()
                self.assertFalse(result.ok)
                self.assertIn(
                    f"住宿激励：点击{label}后仍未关闭", result.message,
                )
                self.assertIn("请确认精力充足", result.message)
                self.assertEqual(
                    [c[1:] for c in _clicks(session)], [point] * 3,
                )

    def test_reward_card_screen_closes_with_blank_click_and_continues(self):
        # 日志 2026-12-24 11:38:47：确认「纪念品选择」后出现「获得礼宾卡」
        # 奖励卡画面。点空白关闭后应继续走结算退出，而不是停在未识别画面。
        session = FakeSession()

        def reader(frame):
            clicks = _clicks(session)
            if not clicks:
                return reward_card_view()
            if not any(c[1:] == (793, 988) for c in clicks):
                return settlement_page_view()
            return home_view()

        engine = HotelEngine(
            session, mode="lowest", reader=reader,
            hit_factory=lambda f: None,
        )
        engine._exit_clicked_at = 0.0
        result = engine.run()
        self.assertTrue(result.ok, result.message)
        self.assertEqual(
            [c[1:] for c in _clicks(session)],
            [(300, 800), (793, 988)],
        )
        self.assertEqual(session.actions.count(("press", "f")), 0)
        self.assertEqual(session.actions.count(("press", "2")), 0)

    def test_reward_card_click_retries_are_bounded(self):
        session = FakeSession()
        engine = HotelEngine(
            session, mode="lowest",
            reader=lambda frame: reward_card_view(),
            hit_factory=lambda f: None,
        )
        result = engine.run()
        self.assertFalse(result.ok)
        self.assertIn("获得礼宾卡奖励卡点击空白后仍未关闭", result.message)
        self.assertEqual(
            [c[1:] for c in _clicks(session)], [(300, 800)] * 3,
        )
        self.assertEqual(session.actions.count(("press", "f")), 0)
        self.assertEqual(session.actions.count(("press", "2")), 0)

    def test_reward_card_retry_budget_resets_after_page_closes(self):
        session = FakeSession()
        engine = HotelEngine(
            session, mode="lowest", reader=lambda f: reward_card_view(),
        )
        screen = reward_card_view()
        other = settlement_page_view()
        # 第一次出现：点一次空白。
        action = engine._next_action(screen, screen.frame)
        self.assertEqual((action.kind, action.point), ("click", (300, 800)))
        engine._execute(action)
        # 页面关闭并稳定超过冷却时间后，重试计数清零。
        session.sleep(hotel_engine.REWARD_COOLDOWN_SECONDS)
        engine._next_action(other, other.frame)
        self.assertEqual(engine._reward_card_clicks, 0)
        self.assertIsNone(engine._reward_card_clicked_at)
        # 第二张奖励卡（同一轮里可能多次遇到）仍有完整的 3 次机会。
        for _ in range(3):
            action = engine._next_action(screen, screen.frame)
            self.assertEqual((action.kind, action.point), ("click", (300, 800)))
            engine._execute(action)
            session.sleep(hotel_engine.REWARD_COOLDOWN_SECONDS)
        action = engine._next_action(screen, screen.frame)
        self.assertEqual(action.kind, "stop")
        self.assertIn("获得礼宾卡奖励卡点击空白后仍未关闭", action.label)

    def test_settlement_press_retries_are_bounded(self):
        view = final_target_view("reward", x=900, interaction="领取奖励")
        session, engine = self._cleared_final_engine(
            lambda frame: view,
        )
        result = engine.run()
        self.assertFalse(result.ok)
        self.assertIn("「住宿激励」结算点：按下交互键后仍未打开住宿激励弹窗", result.message)
        self.assertEqual(
            [a for a in session.actions if a[0] == "press"],
            [("press", "f")] * 3,
        )

    def test_exit_prompt_press_retries_are_bounded(self):
        view = final_target_view("exit", x=900, interaction="退房离店")
        session, engine = self._cleared_final_engine(
            lambda frame: view,
        )
        engine._set_final_stage("exit")
        result = engine.run()
        self.assertFalse(result.ok)
        self.assertIn("「退房离店」退出点：按下交互键后仍未进入结算页", result.message)
        self.assertEqual(
            [a for a in session.actions if a[0] == "press"],
            [("press", "f")] * 3,
        )

    def test_final_walk_presses_f_as_soon_as_prompt_appears(self):
        views = iter([
            final_target_view("reward", x=960),
            final_target_view("reward", x=960, interaction="领取奖励"),
        ])
        session, engine = self._cleared_final_engine(lambda frame: next(views))

        result = engine._perform_walk(final=True)

        self.assertIsNone(result)
        self.assertEqual(
            session.actions,
            [("down", "w"), ("up", "w"), ("press", "f")],
        )
        self.assertEqual(engine._settlement_presses, 1)
        self.assertAlmostEqual(
            engine._settlement_pressed_at,
            2 * hotel_engine.WALK_POLL_SECONDS,
        )

    def test_final_walk_accepts_prompt_when_room_hud_is_unreadable(self):
        prompt = final_target_view("exit", x=960, interaction="退房离店")
        prompt.wordmap.clear()
        session, engine = self._cleared_final_engine(lambda frame: prompt)
        engine._set_final_stage("exit")

        result = engine._perform_walk(final=True)

        self.assertIsNone(result)
        self.assertEqual(
            session.actions,
            [("down", "w"), ("up", "w"), ("press", "f")],
        )
        self.assertEqual(engine._settlement_presses, 1)
        self.assertAlmostEqual(
            engine._settlement_pressed_at,
            hotel_engine.WALK_POLL_SECONDS,
        )

    def test_exit_click_retries_are_bounded(self):
        session = FakeSession()
        engine = HotelEngine(
            session, mode="lowest",
            reader=lambda frame: settlement_page_view(),
            hit_factory=lambda f: None,
        )
        result = engine.run()
        self.assertFalse(result.ok)
        self.assertIn("结算页：点击退出后仍未离开", result.message)
        self.assertEqual([c[1:] for c in _clicks(session)], [(793, 988)] * 3)

    def test_stale_room_hud_after_exit_waits_for_home(self):
        session = FakeSession()
        noise = {"left": 3}

        def reader(frame):
            if not _clicks(session):
                return settlement_page_view()
            if noise["left"] > 0:
                noise["left"] -= 1
                return room_view(2, 1, "I", doors=(vision.DOOR_AIM_X,))
            return home_view()

        engine = HotelEngine(
            session, mode="lowest", reader=reader, hit_factory=lambda f: None,
        )
        result = engine.run()
        self.assertTrue(result.ok, f"{result.message} actions={session.actions}")
        self.assertIn("已完成希尔伯特旅馆免费流程并退出", result.message)
        self.assertEqual([c[1:] for c in _clicks(session)], [(793, 988)])

    def _room_engine(self, reader):
        session = FakeSession()
        engine = HotelEngine(
            session, reader=reader, hit_factory=lambda f: None,
        )
        engine.register_sent = True
        engine.expected_tier = "I"
        engine._tier_verified = True
        engine.last_progress = (1, 3)
        return session, engine

    @staticmethod
    def _hook_prompt_room():
        view = room_view(1, 3, "I", prompt=True, doors=())
        view.texts[vision.INTERACTION] = "钩索"
        view.texts[vision.INTERACTION_KEY] = "F"
        return view

    def test_grapple_prompt_is_ignored_and_battle_door_still_chosen(self):
        battle = OcrWord("战斗", x=700, y=300, width=80, height=30)
        view = self._hook_prompt_room()
        view.locs[vision.DOOR_SEARCH] = (battle,)
        session, engine = self._room_engine(lambda frame: view)
        with patch.object(hotel_engine, "turn_view", side_effect=self.fake_turn):
            action = engine._next_action(view, view.frame)
        self.assertEqual(action.kind, "turn")
        self.assertIn("left", action.key)
        self.assertIn("战斗门", action.label)
        self.assertNotIn("钩索", action.label)

    def test_grapple_prompt_alone_never_presses_f(self):
        view = self._hook_prompt_room()
        session, engine = self._room_engine(lambda frame: view)
        with patch.object(hotel_engine, "turn_view", side_effect=self.fake_turn):
            action = engine._next_action(view, view.frame)
        self.assertIsNotNone(action)
        self.assertNotEqual((action.kind, action.key), ("press", "f"))
        self.assertNotIn("钩索", action.label)

    def test_walk_keeps_holding_w_when_grapple_prompt_appears(self):
        session, engine = self._room_engine(lambda frame: view)
        view = room_view(1, 3, "I", prompt=True, doors=(vision.DOOR_AIM_X,))
        view.texts[vision.INTERACTION] = "钩索"
        view.texts[vision.INTERACTION_KEY] = "F"
        engine._approach_started_at = 0.0
        engine._approach_room = (1, 3)
        outcome = engine._hold_walk(0.5)
        self.assertIsNone(outcome)
        self.assertGreaterEqual(session.time, 0.5)

    def test_random_event_door_does_not_outrank_battle_door(self):
        event = OcrWord("随机事件", x=1000, y=300, width=120, height=30)
        battle = OcrWord("战斗", x=700, y=300, width=80, height=30)
        view = room_view(1, 3, "I", prompt=True, doors=())
        view.locs[vision.DOOR_SEARCH] = (event, battle)
        session, engine = self._room_engine(lambda frame: view)
        with patch.object(hotel_engine, "turn_view", side_effect=self.fake_turn):
            action = engine._next_action(view, view.frame)
        self.assertEqual(action.kind, "turn")
        self.assertIn("left", action.key)
        self.assertIn("战斗门", action.label)
        self.assertNotIn("随机事件", action.label)

    @staticmethod
    def _fifth_room_view(
        *, doors=(), waypoint_x=1047, current=5, total=12, prompt=True,
        start=False,
    ):
        view = room_view(
            current, total, "I", prompt=prompt, doors=doors, start=start,
        )
        if waypoint_x is not None:
            view.locs[vision.FIFTH_ROOM_WAYPOINT_SEARCH] = (
                OcrWord(
                    vision.FINAL_REWARD_LABEL,
                    x=waypoint_x - 23, y=470, width=46, height=18,
                ),
            )
        return view

    def _fifth_room_engine(self, reader):
        session, engine = self._room_engine(reader)
        engine.last_progress = (5, 12)
        return session, engine

    def test_fifth_room_without_a_door_turns_toward_the_lodging_reward_label(self):
        view = self._fifth_room_view()
        session, engine = self._fifth_room_engine(lambda frame: view)
        action = engine._next_action(view, view.frame)
        self.assertIsNotNone(action)
        self.assertEqual(action.kind, "turn")
        self.assertIn("right", action.key)
        self.assertIn("住宿激励", action.label)
        self.assertEqual(action.anchor_x, 1047)
        self.assertNotEqual((action.kind, action.key), ("press", "f"))

    def test_fifth_room_centered_waypoint_walks_forward(self):
        view = self._fifth_room_view(waypoint_x=960)
        session, engine = self._fifth_room_engine(lambda frame: view)
        action = engine._next_action(view, view.frame)
        self.assertEqual((action.kind, action.key), ("walk_fifth", "w"))
        self.assertIn("住宿激励", action.label)

    def test_fifth_room_waypoint_is_only_used_in_room_five(self):
        for current, total in ((4, 12), (12, 12)):
            with self.subTest(current=current):
                view = self._fifth_room_view(current=current, total=total)
                session, engine = self._room_engine(lambda frame: view)
                engine.last_progress = (current, total)
                action = engine._next_action(view, view.frame)
                self.assertIsNotNone(action)
                self.assertEqual(action.kind, "turn")
                self.assertNotIn("住宿激励", action.label)

    def test_fifth_room_battle_door_wins_over_waypoint_and_clears_memory(self):
        view = self._fifth_room_view(doors=(vision.DOOR_AIM_X,))
        session, engine = self._fifth_room_engine(lambda frame: view)
        engine._fifth_waypoint_x = 1047
        engine._fifth_waypoint_seen_at = 0.0
        action = engine._next_action(view, view.frame)
        self.assertEqual((action.kind, action.key), ("walk", "w"))
        self.assertIn("战斗门", action.label)
        self.assertIsNone(engine._fifth_waypoint_x)
        self.assertIsNone(engine._fifth_waypoint_seen_at)

    def test_fifth_room_waypoint_turn_sample_never_teaches_the_door_gain(self):
        session, engine = self._fifth_room_engine(lambda frame: None)
        engine._door_turn_sample = (1000, -8, 0.0)
        engine._door_turn_sample_source = "door"
        engine._learn_door_gain(1020, 0.0, source="fifth")
        self.assertIsNone(engine._door_turn_sample)
        self.assertIsNone(engine._door_gain)
        engine._door_turn_sample = (1000, 10, 0.0)
        engine._door_turn_sample_source = "fifth"
        engine._learn_door_gain(980, 0.0, source="fifth")
        self.assertIsNone(engine._door_turn_sample)
        self.assertAlmostEqual(engine._door_gain, 2.0)

    def test_fifth_room_turn_records_its_waypoint_anchor_and_source(self):
        session, engine = self._fifth_room_engine(lambda frame: None)
        with patch.object(hotel_engine, "turn_view", side_effect=self.fake_turn):
            engine._execute(vision.HotelAction(
                "turn", "转向对准住宿激励路标",
                key="right_small", step=8, anchor_x=1047,
            ))
        self.assertEqual(engine._door_turn_sample[:2], (1047, 8))
        self.assertEqual(engine._door_turn_sample_source, "fifth")

    def test_fifth_room_waypoint_walk_switches_to_door_and_starts_battle(self):
        session = FakeSession()
        combat = Mock()
        combat.run.return_value = SimpleNamespace(
            ok=False, message="测试用战斗停止。", frame=None,
        )
        held = {}

        def reader(frame):
            downs = sum(1 for a in session.actions if a == ("down", "w"))
            ups = sum(1 for a in session.actions if a == ("up", "w"))
            turns = sum(1 for a in session.actions if a[0] == "turn")
            if downs == 0:
                if turns == 0:
                    return self._fifth_room_view()
                return self._fifth_room_view(waypoint_x=960)
            if downs == 1 and ups == 0:
                if held.get("first") is None:
                    held["first"] = session.time
                if session.time - held["first"] >= 0.16:
                    # A battle door becomes readable while W is still held.
                    return self._fifth_room_view(doors=(vision.DOOR_AIM_X,))
                return self._fifth_room_view(waypoint_x=960)
            if downs == 1 and ups == 1:
                return self._fifth_room_view(doors=(vision.DOOR_AIM_X,))
            if downs == 2 and ups == 1:
                if held.get("second") is None:
                    held["second"] = session.time
                if session.time - held["second"] >= 0.16:
                    return room_view(5, 12, "I", start=True, doors=())
                return self._fifth_room_view(doors=(vision.DOOR_AIM_X,))
            return room_view(5, 12, "I", start=True, doors=())

        engine = HotelEngine(
            session, mode="lowest", reader=reader, hit_factory=lambda f: None,
            combat_factory=lambda s: combat, resume=True,
        )
        with patch.object(hotel_engine, "turn_view", side_effect=self.fake_turn):
            result = engine.run()
        self.assertFalse(result.ok)
        self.assertEqual(result.message, "测试用战斗停止。")
        self.assertEqual(
            [a for a in session.actions if a[0] in ("down", "up")],
            [("down", "w"), ("up", "w"), ("down", "w"), ("up", "w")],
        )
        self.assertIn(("turn", "right_small"), session.actions)
        self.assertEqual(
            [a for a in session.actions if a[0] == "press"], [("press", "f")],
        )
        combat.run.assert_called_once()


class TestHotelRecovery(unittest.TestCase):
    """Failures that recover instead of ending the task (templates 63/64)."""

    def fake_turn(self, task, session, guard, direction, feature="旅馆", step=None):
        guard()
        session.actions.append(("turn", direction))

    def test_run_menu_and_pause_actions_only_click_confirmed_captions(self):
        pause = pause_menu_view()
        self.assertEqual(
            vision.pause_menu_action(pause),
            vision.HotelAction(
                "click", "暂停菜单：保留进度", vision.PAUSE_KEEP_PROGRESS_CLICK,
            ),
        )
        self.assertEqual(
            vision.pause_menu_action(StubView(texts={
                vision.PAUSE_RESUME: "继续",
                vision.PAUSE_KEEP_PROGRESS: "保留进度",
            })),
            vision.HotelAction(
                "click", "暂停菜单：保留进度", vision.PAUSE_KEEP_PROGRESS_CLICK,
            ),
        )
        self.assertIsNone(vision.pause_menu_action(room_view(1, 3, "I")))
        self.assertIsNone(vision.pause_menu_action(StubView(texts={
            vision.PAUSE_KEEP_PROGRESS: "保留进度",
        })))
        self.assertIsNone(vision.pause_menu_action(StubView(texts={
            vision.PAUSE_TITLE: "暂停中",
            vision.PAUSE_KEEP_PROGRESS: "继续",
        })))

        defeat = run_menu_view(with_defeat=True)
        self.assertIsNone(vision.special_stop(defeat))
        self.assertEqual(
            vision.abandon_run_action(defeat),
            vision.HotelAction("click", "终止并结算", vision.RUN_SETTLE_CLICK),
        )
        self.assertEqual(
            vision.rebook_run_action(run_menu_view()),
            vision.HotelAction("click", "续订客房", vision.RUN_REBOOK_CLICK),
        )
        self.assertIsNone(vision.rebook_run_action(StubView(texts={
            vision.RUN_REBOOK_BUTTON: "续订客房",
        })))
        self.assertIsNone(vision.abandon_run_action(room_view(1, 3, "I")))

        # Template 64 keeps the lobby header, so it must never be treated as a
        # fresh registration page (that would click 「登记入住」 on a live run).
        live = run_menu_view()
        live.texts[vision.HEADER] = vision.HOTEL
        live.texts[vision.REGISTER_TITLE] = vision.LAYER
        self.assertEqual(vision.registration_level(live), vision.LAYER)
        self.assertIsNone(vision.registration_action(live, mode="lowest"))
        fresh = vision.registration_action(registration_view(), mode="lowest")
        self.assertIsNotNone(fresh)
        self.assertEqual(fresh.point, (vision.DIFFICULTY_CENTERS[0], vision.DIFFICULTY_Y))

    def test_battle_defeat_terminates_then_retries_the_full_entry_flow(self):
        session = FakeSession()
        combat = Mock()
        combat.run.side_effect = [
            SimpleNamespace(ok=False, message="战斗失败", result="defeat",
                            frame=np.zeros((1080, 1920, 3), dtype=np.uint8)),
            SimpleNamespace(ok=False, message="测试用战斗停止。", result="aborted",
                            frame=np.zeros((1080, 1920, 3), dtype=np.uint8)),
        ]

        views = {
            "home": home_view(),
            "training": training_page_view(),
            "ready": training_page_view(selected=True, ready=True),
            "entry": entry_prompt_view(),
            "lobby": StubView(texts={
                vision.HEADER: vision.HOTEL,
                vision.HOTEL_LAYER_ENTRY: vision.LAYER,
                vision.WEEKLY_REWARD: "每周报酬",
            }),
            "reg2": registration_view(selected="II"),
            "reg1": registration_view(selected="I"),
            "room1": room_view(1, 3, "I", doors=(vision.DOOR_AIM_X,)),
            "room2_turn": room_view(2, 3, "I", doors=(1190,)),
            "room2_aim": room_view(2, 3, "I", doors=(vision.DOOR_AIM_X,)),
            "start": room_view(3, 3, "I", prompt=False, start=True),
            "defeat": run_menu_view(with_defeat=True),
            "settlement": settlement_page_view(),
        }

        def room_flow():
            last_f2 = max(
                (i for i, a in enumerate(session.actions)
                 if a == ("press", "f2")), default=-1,
            )
            since = session.actions[last_f2 + 1:]
            downs = sum(a == ("down", "w") for a in since)
            ups = sum(a == ("up", "w") for a in since)
            turns = sum(a[0] == "turn" for a in since)
            if downs == 0:
                return views["room1"]
            if downs == 1:
                if ups == 0 or turns == 0:
                    return views["room2_turn"]
                return views["room2_aim"]
            return views["start"]

        def entry_flow(local_clicks, pass_no):
            f2 = sum(a == ("press", "f2") for a in session.actions)
            if f2 < pass_no:
                return views["home"]
            if local_clicks == 0:
                return views["training"]
            if local_clicks == 1:
                return views["ready"]
            if local_clicks == 2:
                last_f2 = max(
                    (i for i, a in enumerate(session.actions)
                     if a == ("press", "f2")),
                )
                f_since = sum(
                    (a == ("press", "f")
                     for a in session.actions[last_f2 + 1:]),
                )
                if f_since == 0:
                    return views["entry"]
                return views["lobby"]
            if local_clicks == 3:
                return views["reg2"]
            return views["reg1"]

        def reader(frame):
            clicks = len(_clicks(session))
            calls = combat.run.call_count
            if clicks == 5:
                if calls == 0:
                    return room_flow()
                return views["defeat"]
            if clicks == 6:
                return views["settlement"]
            if clicks <= 4:
                return entry_flow(clicks, 1)
            if clicks <= 11:
                return entry_flow(clicks - 7, 2)
            if clicks == 12:
                return room_flow()
            return views["start"]

        engine = HotelEngine(
            session, mode="lowest", reader=reader,
            hit_factory=lambda f: world_hit,
            combat_factory=lambda s: combat,
        )
        with patch.object(hotel_engine, "turn_view", side_effect=self.fake_turn):
            result = engine.run()
        self.assertFalse(result.ok)
        self.assertEqual(result.message, "测试用战斗停止。")
        self.assertEqual(combat.run.call_count, 2)
        self.assertEqual(engine._combat_retries, 1)
        self.assertFalse(engine._retry_pending)
        # The failed run's rooms are discarded; only the retried run is kept.
        self.assertEqual(result.rooms, ((1, 3), (2, 3), (3, 3)))
        expected_pass = [
            vision.TRAINING_HOTEL_TAB_POINT, vision.TRAINING_HOTEL_CARD_POINT,
            (1235, 981),
            (vision.DIFFICULTY_CENTERS[0], vision.DIFFICULTY_Y),
            vision.REGISTER_BUTTON_CLICK,
        ]
        self.assertEqual(
            [c[1:] for c in _clicks(session)],
            expected_pass + [vision.RUN_SETTLE_CLICK, (793, 988)] + expected_pass,
        )
        self.assertEqual(
            [a for a in session.actions if a[0] == "press"],
            [("press", "f2"), ("press", "f"), ("press", "f"),
             ("press", "f2"), ("press", "f"), ("press", "f")],
        )
        self.assertIn("stop", session.saved)

    def test_defeat_without_terminate_button_stops_instead_of_guessing(self):
        session = FakeSession()
        combat = Mock()
        combat.run.return_value = SimpleNamespace(
            ok=False, message="战斗失败", result="defeat",
            frame=np.zeros((1080, 1920, 3), dtype=np.uint8),
        )
        start_room = room_view(1, 3, "I", prompt=False, start=True)
        engine = HotelEngine(
            session, mode="lowest",
            reader=lambda frame: start_room,
            hit_factory=lambda f: None, combat_factory=lambda s: combat,
            resume=True,
        )
        result = engine.run()
        self.assertFalse(result.ok)
        self.assertEqual(
            result.message,
            "战斗失败后未识别到「终止并结算」按钮，已停止并保留当前画面。",
        )
        self.assertEqual(_clicks(session), [])
        combat.run.assert_called_once()

    def test_terminate_click_is_sent_once_and_waits_then_stops_if_page_stays(self):
        session = FakeSession()
        combat = Mock()
        combat.run.return_value = SimpleNamespace(
            ok=False, message="战斗失败", result="defeat",
            frame=np.zeros((1080, 1920, 3), dtype=np.uint8),
        )

        start_room = room_view(1, 3, "I", prompt=False, start=True)
        defeat_view = run_menu_view(with_defeat=True)

        def reader(frame):
            if combat.run.call_count == 0:
                return start_room
            return defeat_view

        engine = HotelEngine(
            session, mode="lowest", reader=reader,
            hit_factory=lambda f: None, combat_factory=lambda s: combat,
            resume=True,
        )
        result = engine.run()
        self.assertFalse(result.ok)
        self.assertEqual(
            result.message,
            "点击「终止并结算」后仍停留在当前对局页面，已停止并保留当前画面。",
        )
        self.assertEqual(
            [c[1:] for c in _clicks(session)], [vision.RUN_SETTLE_CLICK],
        )

    def test_long_blind_search_keeps_progress_rebooks_and_resumes_the_same_room(self):
        session = FakeSession()
        combat = Mock()
        combat.run.return_value = SimpleNamespace(
            ok=False, message="测试用战斗停止。", result="aborted",
            frame=np.zeros((1080, 1920, 3), dtype=np.uint8),
        )

        empty_room = room_view(1, 3, "I", doors=())
        start_room = room_view(1, 3, "I", prompt=False, start=True)
        pause = pause_menu_view()
        run_menu = run_menu_view()

        def reader(frame):
            points = [c[1:] for c in _clicks(session)]
            if vision.RUN_REBOOK_CLICK in points:
                rebook = max(
                    i for i, a in enumerate(session.actions)
                    if a == ("click",) + vision.RUN_REBOOK_CLICK
                )
                turns = sum(
                    (a[0] == "turn" for a in session.actions[rebook:]),
                )
                if turns < 2:
                    return empty_room
                return start_room
            if vision.PAUSE_KEEP_PROGRESS_CLICK in points:
                return run_menu
            if any(a == ("press", "esc") for a in session.actions):
                return pause
            return empty_room

        engine = HotelEngine(
            session, mode="lowest", reader=reader,
            hit_factory=lambda f: None, combat_factory=lambda s: combat,
            resume=True,
        )
        with patch.object(
            hotel_engine, "SEARCH_RECOVERY_TIMEOUT_SECONDS", 0.4,
        ), patch.object(hotel_engine, "turn_view", side_effect=self.fake_turn):
            result = engine.run()
        self.assertFalse(result.ok)
        self.assertEqual(result.message, "测试用战斗停止。")
        self.assertEqual(engine._search_recoveries, 1)
        self.assertEqual(
            [a for a in session.actions if a[0] in ("press", "click")],
            [
                ("press", "esc"),
                ("click",) + vision.PAUSE_KEEP_PROGRESS_CLICK,
                ("click",) + vision.RUN_REBOOK_CLICK,
                ("press", "f"),
            ],
        )
        # The timer restarted cleanly after re-entering the same room: blind
        # turns happened again before the battle prompt was accepted.
        turns = [a for a in session.actions if a[0] == "turn"]
        self.assertGreater(len(turns), 2)
        combat.run.assert_called_once()
        self.assertEqual(engine.last_progress, (1, 3))

    def test_repeated_search_timeouts_are_bounded(self):
        session = FakeSession()

        empty_room = room_view(1, 3, "I", doors=())
        pause = pause_menu_view()
        run_menu = run_menu_view()

        def reader(frame):
            points = [c[1:] for c in _clicks(session)]
            esc_presses = sum(a == ("press", "esc") for a in session.actions)
            keep_clicks = points.count(vision.PAUSE_KEEP_PROGRESS_CLICK)
            rebook_clicks = points.count(vision.RUN_REBOOK_CLICK)
            if esc_presses > keep_clicks:
                return pause
            if keep_clicks > rebook_clicks:
                return run_menu
            return empty_room

        engine = HotelEngine(
            session, mode="lowest", reader=reader,
            hit_factory=lambda f: None, resume=True,
        )
        with patch.object(
            hotel_engine, "SEARCH_RECOVERY_TIMEOUT_SECONDS", 0.4,
        ), patch.object(hotel_engine, "turn_view", side_effect=self.fake_turn):
            result = engine.run()
        self.assertFalse(result.ok)
        self.assertIn("已连续恢复 3 次仍未找到可寻路目标", result.message)
        self.assertEqual(
            sum(a == ("press", "esc") for a in session.actions), 3,
        )
        self.assertEqual(
            [c[1:] for c in _clicks(session)],
            [
                vision.PAUSE_KEEP_PROGRESS_CLICK, vision.RUN_REBOOK_CLICK,
                vision.PAUSE_KEEP_PROGRESS_CLICK, vision.RUN_REBOOK_CLICK,
                vision.PAUSE_KEEP_PROGRESS_CLICK, vision.RUN_REBOOK_CLICK,
            ],
        )


class FakeCombatSession:
    """Scripted foreground session with a deterministic, advancing clock."""

    def __init__(self, frames, clock):
        self.task = SimpleNamespace(executor=SimpleNamespace(interaction=None))
        self.clock = clock
        self.frames = list(frames)
        self.last_frame = self.frames[-1]
        self.index = 0
        self.actions = []

    def now(self):
        return self.clock.now

    def sleep(self, seconds):
        self.clock.now += seconds

    def _ensure_running(self):
        pass

    def screen(self):
        if self.index < len(self.frames):
            frame = self.frames[self.index]
            self.index += 1
            return frame
        return self.last_frame

    def lock_target(self):
        self.actions.append("lock")

    def mouse_down(self, key="left"):
        self.actions.append(("down", key))

    def mouse_up(self, key="left"):
        self.actions.append(("up", key))

    def right_click(self):
        self.actions.append("resolve")

    def press(self, key):
        self.actions.append(("press", key))


class TestHotelCombat(unittest.TestCase):
    def _run(self, frames, *, reader=None):
        clock = SimpleNamespace(now=0.0)
        session = FakeCombatSession(frames, clock)
        if reader is None:
            def reader(frame):
                result = frame.get("result")
                return StubView(texts={vision.BATTLE_RESULT: result} if result else {})

        def marker(key):
            return lambda frame: object() if frame.get(key) else None

        with patch.object(hotel_combat, "find_combat_hud", marker("hud")), \
                patch.object(hotel_combat, "find_locked_marker", marker("locked")), \
                patch.object(hotel_combat, "find_resolve_prompt", marker("resolve")), \
                patch.object(hotel_combat, "find_dodge_prompt", marker("dodge")):
            outcome = HotelCombat(
                session, reader=reader, clock=lambda: clock.now,
            ).run()
        return outcome, session

    def test_locks_once_holds_left_answers_prompts_and_releases(self):
        frames = [
            {"hud": True, "locked": False},
            {"hud": True, "locked": False},
            {"hud": True, "locked": True, "resolve": True},
            {"hud": True, "locked": True, "dodge": True},
            {"hud": True, "locked": True},
            {"hud": False},
            {"hud": False},
            {"hud": False},
            {"hud": False},
            {"hud": False},
            {"hud": False, "result": "战斗胜利"},
        ]
        outcome, session = self._run(frames)
        self.assertTrue(outcome.ok)
        self.assertEqual(outcome.message, "战斗胜利。")
        self.assertEqual(session.actions, [
            "lock",
            ("down", "left"),
            ("up", "left"), "resolve",
            ("down", "left"),
            ("up", "left"), ("press", "shift"),
            ("down", "left"),
            ("up", "left"),
        ])

    def test_already_locked_target_does_not_get_another_lock_click(self):
        frames = [
            {"hud": True, "locked": True},
            {"hud": True, "locked": True},
        ] + [
            {"hud": False} for _ in range(10)
        ] + [{"hud": False, "result": "战斗胜利"}]
        outcome, session = self._run(frames)
        self.assertTrue(outcome.ok)
        self.assertNotIn("lock", session.actions)
        self.assertEqual(session.actions[0], ("down", "left"))
        self.assertEqual(session.actions[-1], ("up", "left"))

    def test_defeat_stops_after_releasing_left(self):
        frames = [
            {"hud": True, "locked": True},
            {"hud": True, "locked": True},
        ] + [
            {"hud": False, "result": "战斗失败"} for _ in range(10)
        ]
        outcome, session = self._run(frames)
        self.assertFalse(outcome.ok)
        self.assertIn("战斗失败", outcome.message)
        self.assertEqual(session.actions[-1], ("up", "left"))

    def test_missing_combat_hud_after_start_times_out_without_input(self):
        outcome, session = self._run([{"hud": False}])
        self.assertFalse(outcome.ok)
        self.assertIn("未确认简化战斗界面", outcome.message)
        self.assertEqual(session.actions, [])

    def test_fight_timeout_releases_left(self):
        with patch.object(hotel_combat, "FIGHT_TIMEOUT_SECONDS", 0.5):
            outcome, session = self._run([
                {"hud": True, "locked": True},
                {"hud": True, "locked": True},
            ])
        self.assertFalse(outcome.ok)
        self.assertIn("超过时限", outcome.message)
        self.assertEqual(session.actions, [("down", "left"), ("up", "left")])

    def test_long_ultimate_animation_hides_hud_then_resumes_combat(self):
        frames = [
            {"hud": True, "locked": True},
            {"hud": True, "locked": True},
        ] + [
            {"hud": False} for _ in range(100)
        ] + [
            {"hud": True, "locked": True},
            {"hud": False, "result": "战斗胜利"},
        ]
        outcome, session = self._run(frames)
        self.assertTrue(outcome.ok, outcome.message)
        self.assertEqual(outcome.message, "战斗胜利。")
        self.assertEqual(session.actions, [
            ("down", "left"),
            ("up", "left"),
            ("down", "left"),
            ("up", "left"),
        ])


class _SuspendedAttacker:
    """Trigger-task stand-in bound to the shared combat input coordinator."""

    def __init__(self):
        self.suspended = 0
        self.resumed = 0

    def suspend_attack_for_prompt(self):
        self.suspended += 1
        return True

    def resume_attack_after_prompt(self):
        self.resumed += 1


class TestHotelCombatInputOwnership(unittest.TestCase):
    """The hotel fight is the only combat driver while it runs.

    ok-script does not run trigger tasks during a one-shot task, but the
    shared coordinator is process-wide: a hotel fight must still hold
    exclusive ownership, suspend any held trigger attack and give ownership
    back on victory, failure and exceptions.
    """

    def _run(self, session, *, reader=None):
        if reader is None:
            def reader(frame):
                result = frame.get("result")
                return StubView(texts={vision.BATTLE_RESULT: result} if result else {})

        def marker(key):
            return lambda frame: object() if frame.get(key) else None

        with patch.object(hotel_combat, "find_combat_hud", marker("hud")), \
                patch.object(hotel_combat, "find_locked_marker", marker("locked")), \
                patch.object(hotel_combat, "find_resolve_prompt", marker("resolve")), \
                patch.object(hotel_combat, "find_dodge_prompt", marker("dodge")):
            outcome = HotelCombat(
                session, reader=reader, clock=lambda: session.now(),
            ).run()
        return outcome, session

    def test_whole_fight_holds_exclusive_input_and_releases_it(self):
        from src.combat_input import combat_input

        trigger = _SuspendedAttacker()
        combat_input.bind_attacker(trigger)
        self.addCleanup(combat_input.unbind_attacker, trigger)
        observed = []

        class Session(FakeCombatSession):
            def mouse_down(self, key="left"):
                observed.append((key, combat_input.can_drive(trigger)))
                super().mouse_down(key)

        session = Session([
            {"hud": True, "locked": False},
            {"hud": True, "locked": False},
            {"hud": False},
            {"hud": False},
            {"hud": False},
            {"hud": False},
            {"hud": False},
            {"hud": False},
            {"hud": False, "result": "战斗胜利"},
        ], SimpleNamespace(now=0.0))
        outcome, session = self._run(session)
        self.assertTrue(outcome.ok)
        # Trigger tasks may not drive while the hotel holds the left button.
        self.assertEqual(observed, [("left", False)])
        # The already-held trigger attack was suspended exactly once.
        self.assertEqual(trigger.suspended, 1)
        self.assertEqual(trigger.resumed, 0)
        self.assertEqual(session.actions[0], "lock")
        self.assertEqual(session.actions[-1], ("up", "left"))
        # Ownership is returned when the fight ends.
        self.assertTrue(combat_input.can_drive(trigger))

    def test_failure_releases_ownership_and_left_button(self):
        from src.combat_input import combat_input

        trigger = _SuspendedAttacker()
        combat_input.bind_attacker(trigger)
        self.addCleanup(combat_input.unbind_attacker, trigger)

        class Failing(FakeCombatSession):
            def screen(self):
                if self.index >= 2:
                    raise RuntimeError("capture failed")
                return super().screen()

        session = Failing(
            [{"hud": True, "locked": True}, {"hud": True, "locked": True}],
            SimpleNamespace(now=0.0),
        )
        with self.assertRaises(RuntimeError):
            self._run(session)
        self.assertEqual(trigger.suspended, 1)
        self.assertEqual(session.actions, [("down", "left"), ("up", "left")])
        self.assertTrue(combat_input.can_drive(trigger))

    def test_refuses_to_drive_while_another_owner_holds_exclusive_input(self):
        from src.combat_input import combat_input

        session = FakeCombatSession([{"hud": True}], SimpleNamespace(now=0.0))
        with combat_input.exclusive_input("other-combat-flow"):
            with self.assertRaises(RuntimeError):
                self._run(session)
        # The refused hotel fight sent no input and took no screenshot.
        self.assertEqual(session.actions, [])
        self.assertEqual(session.index, 0)
        self.assertTrue(combat_input.can_drive("other-combat-flow"))

    def test_session_lock_target_uses_shared_combat_input(self):
        from src.hotel.adapter import HotelSession

        interaction = object()
        task = SimpleNamespace(executor=SimpleNamespace(interaction=interaction))
        session = HotelSession(task)
        with patch.object(HotelSession, "_ensure_running"), \
                patch("src.combat_input.send_lock_click", return_value=True) as send:
            session.lock_target()
        send.assert_called_once()
        args, kwargs = send.call_args
        self.assertEqual(args, ("middle",))
        self.assertIs(kwargs["interaction"], interaction)
        self.assertTrue(callable(kwargs["stopped"]))

    def test_session_foreground_lets_shared_camera_turn_refuse_focus_loss(self):
        from src.camera_control import turn_view
        from src.hotel.adapter import HotelSession

        task = SimpleNamespace(
            _is_foreground=Mock(return_value=False),
            hwnd=None,
            executor=None,
        )
        session = HotelSession(task)
        with self.assertRaisesRegex(RuntimeError, "游戏失去焦点"):
            turn_view(task, session, lambda: None, "left", feature="旅馆")
        task._is_foreground.assert_called_once()

    def test_camera_turn_step_overrides_only_valid_signed_counts(self):
        from src import camera_control

        interaction = Mock()
        interaction.capture = SimpleNamespace(width=1920, height=1080)
        task = SimpleNamespace(
            executor=SimpleNamespace(interaction=interaction),
            hwnd=None,
        )
        session = SimpleNamespace(foreground=lambda: True)
        guard = Mock()
        with patch.object(camera_control, "is_background_interaction", return_value=True), \
                patch.object(camera_control, "is_child_session_interaction", return_value=False), \
                patch.object(camera_control, "is_cursor_sync_interaction",
                             return_value=False, create=True):
            camera_control.turn_view(
                task, session, guard, "right", feature="旅馆", step=537,
            )
        self.assertEqual(interaction.move.call_args_list, [call(960, 540), call(1497, 540)])
        guard.assert_called_once()
        for direction, step in (
            ("right", 0), ("right", 2001), ("right", -200), ("left", 200),
            ("right", True), ("right", "537"),
        ):
            interaction.move.reset_mock()
            with self.subTest(direction=direction, step=step), \
                    patch.object(camera_control, "is_background_interaction", return_value=True), \
                    patch.object(camera_control, "is_child_session_interaction", return_value=False), \
                    patch.object(camera_control, "is_cursor_sync_interaction",
                                 return_value=False, create=True):
                with self.assertRaisesRegex(RuntimeError, "转向幅度无效"):
                    camera_control.turn_view(
                        task, session, guard, direction, feature="旅馆", step=step,
                    )
            interaction.move.assert_not_called()
        interaction.move.reset_mock()
        with patch.object(camera_control, "is_background_interaction", return_value=True), \
                patch.object(camera_control, "is_child_session_interaction", return_value=False), \
                patch.object(camera_control, "is_cursor_sync_interaction",
                             return_value=False, create=True):
            with self.assertRaisesRegex(RuntimeError, "方向不明"):
                camera_control.turn_view(task, session, guard, "spin", feature="旅馆")
        interaction.move.assert_not_called()


class TestAutoHotelTask(unittest.TestCase):
    def make_task(self):
        from src.tasks.AutoHotelTask import AutoHotelTask

        task = AutoHotelTask(Mock(), None)
        task.config = dict(task.default_config)
        task.info_set = Mock()
        task.log_info = Mock()
        task.log_warning = Mock()
        return task

    def test_defaults_validation_and_icon(self):
        from src.task_icons import task_icon

        task = self.make_task()
        self.assertEqual(task.default_config, {
            "Difficulty": "Lowest",
            "Tier Offset": 1,
            "Level": "Current Level",
            "Team": "First Available",
            "Final Reward": "Double (x120)",
            "Resume Current Run": True,
        })
        self.assertEqual(
            task.config_type["Difficulty"]["options"],
            [
                "Follow Current", "Lowest", "Highest", "One Below Highest",
                "Difficulty I", "Difficulty II", "Difficulty III",
                "Difficulty IV", "Difficulty V",
            ],
        )
        self.assertEqual(
            task.config_type["Level"]["options"],
            [
                "Current Level", "Glory Years", "Whispers and Secrets",
                "Modern Times",
            ],
        )
        self.assertEqual(
            task.config_type["Team"]["options"],
            [
                "First Available", "Recommended 1", "Recommended 2",
                "Recommended 3", "Manual",
            ],
        )
        self.assertEqual(
            task.config_type["Final Reward"]["options"],
            ["Double (x120)", "Single (x60)", "Decline (Free)"],
        )
        self.assertEqual(task.icon, task_icon("hotel"))
        self.assertTrue(task.icon.endswith("hotel.svg"))
        for value in (
            "Follow Current", "Lowest", "Highest", "One Below Highest",
            "Difficulty I", "Difficulty II", "Difficulty III",
            "Difficulty IV", "Difficulty V",
        ):
            self.assertIsNone(task.validate_config("Difficulty", value))
        for offset in (1, 2, 3, 4):
            self.assertIsNone(task.validate_config("Tier Offset", offset))
        for value in (
            "Current Level", "Glory Years", "Whispers and Secrets",
            "Modern Times",
        ):
            self.assertIsNone(task.validate_config("Level", value))
        for value in (
            "First Available", "Recommended 1", "Recommended 2",
            "Recommended 3", "Manual",
        ):
            self.assertIsNone(task.validate_config("Team", value))
        for value in ("Double (x120)", "Single (x60)", "Decline (Free)"):
            self.assertIsNone(task.validate_config("Final Reward", value))
        for value in ("lowest", "Turbo", None):
            self.assertIsNotNone(task.validate_config("Difficulty", value))
        for value in (0, 5, -1, True, "2", 1.5):
            self.assertIsNotNone(task.validate_config("Tier Offset", value))
        for value in ("Glory", "辉煌岁月层级", "", None):
            self.assertIsNotNone(task.validate_config("Level", value))
        for value in ("Recommended 0", "Recommended 4", 0, None):
            self.assertIsNotNone(task.validate_config("Team", value))
        for value in ("Double", "double", 120, None):
            self.assertIsNotNone(task.validate_config("Final Reward", value))
        for value in (True, False):
            self.assertIsNone(task.validate_config("Resume Current Run", value))
        for value in ("True", 1, 0, None):
            self.assertIsNotNone(task.validate_config("Resume Current Run", value))

    def test_run_maps_difficulty_and_reports_stopped_result(self):
        from src.activity_nav import make_hit
        from src.hotel.engine import HotelResult

        task = self.make_task()
        task.config.update({"Difficulty": "One Below Highest", "Tier Offset": 2})
        result = HotelResult(False, "已到战斗入口，已停止。", ((1, 3),), 7)
        with patch("src.tasks.AutoHotelTask.HotelSession") as session_cls, \
                patch("src.tasks.AutoHotelTask.HotelEngine") as engine_cls, \
                patch("src.tasks.AutoHotelTask.record_diagnostic") as diagnostic:
            engine_cls.return_value.run.return_value = result
            self.assertFalse(task.run())
        session_cls.assert_called_once_with(task)
        engine_cls.assert_called_once_with(
            session_cls.return_value, mode="highest_minus_1", offset=2,
            level="", team=0, hit_factory=make_hit, resume=True,
            reward="double",
        )
        session_cls.return_value.close.assert_called_once()
        task.info_set.assert_called_once_with("Task Result", "已到战斗入口，已停止。")
        task.log_warning.assert_called_once_with("已到战斗入口，已停止。", notify=True)
        task.log_info.assert_not_called()
        self.assertEqual(diagnostic.call_args.kwargs["outcome"], "stopped")
        self.assertFalse(diagnostic.call_args.kwargs["result"])
        self.assertEqual(diagnostic.call_args.kwargs["rooms"], [(1, 3)])

    def test_run_maps_level_fixed_difficulty_and_recommended_team(self):
        from src.activity_nav import make_hit
        from src.hotel.engine import HotelResult
        from src.hotel.vision import HOTEL_LEVELS

        task = self.make_task()
        task.config.update({
            "Difficulty": "Difficulty III",
            "Level": "Whispers and Secrets",
            "Team": "Recommended 2",
        })
        result = HotelResult(False, "测试停止。", (), 0)
        with patch("src.tasks.AutoHotelTask.HotelSession") as session_cls, \
                patch("src.tasks.AutoHotelTask.HotelEngine") as engine_cls, \
                patch("src.tasks.AutoHotelTask.record_diagnostic"):
            engine_cls.return_value.run.return_value = result
            self.assertFalse(task.run())
        engine_cls.assert_called_once_with(
            session_cls.return_value, mode="III", offset=1,
            level=HOTEL_LEVELS[1], team=2, hit_factory=make_hit, resume=True,
            reward="double",
        )

    def test_run_maps_single_final_reward(self):
        from src.activity_nav import make_hit
        from src.hotel.engine import HotelResult

        task = self.make_task()
        task.config["Final Reward"] = "Single (x60)"
        result = HotelResult(True, "已完成希尔伯特旅馆流程并退出（本轮 1/12，结算奖励：单倍领取）。", ((1, 12),), 12)
        with patch("src.tasks.AutoHotelTask.HotelSession") as session_cls, \
                patch("src.tasks.AutoHotelTask.HotelEngine") as engine_cls, \
                patch("src.tasks.AutoHotelTask.record_diagnostic") as diagnostic:
            engine_cls.return_value.run.return_value = result
            self.assertTrue(task.run())
        engine_cls.assert_called_once_with(
            session_cls.return_value, mode="lowest", offset=1,
            level="", team=0, hit_factory=make_hit, resume=True,
            reward="single",
        )
        self.assertEqual(diagnostic.call_args.kwargs["reward"], "single")

    def test_invalid_level_or_team_stops_before_constructing_session(self):
        cases = (
            ("Level", "Glory", "Level must be Current Level, Glory Years, "
             "Whispers and Secrets, or Modern Times."),
            ("Team", "Recommended 4", "Team must be First Available, "
             "Recommended 1, Recommended 2, Recommended 3, or Manual."),
            ("Final Reward", "Double", "Final Reward must be Double (x120), "
             "Single (x60), or Decline (Free)."),
        )
        for key, value, message in cases:
            with self.subTest(key=key):
                task = self.make_task()
                task.config[key] = value
                with patch("src.tasks.AutoHotelTask.HotelSession") as session_cls, \
                        patch("src.tasks.AutoHotelTask.record_diagnostic"):
                    self.assertFalse(task.run())
                session_cls.assert_not_called()
                task.log_warning.assert_called_once_with(message, notify=True)

    def test_invalid_config_stops_before_constructing_session(self):
        task = self.make_task()
        task.config["Tier Offset"] = 9
        with patch("src.tasks.AutoHotelTask.HotelSession") as session_cls, \
                patch("src.tasks.AutoHotelTask.record_diagnostic"):
            self.assertFalse(task.run())
        session_cls.assert_not_called()
        task.log_warning.assert_called_once_with(
            "Tier Offset must be an integer from 1 to 4.", notify=True,
        )

    def test_unexpected_exception_releases_session_and_does_not_leak_detail(self):
        task = self.make_task()
        with patch("src.tasks.AutoHotelTask.HotelSession") as session_cls, \
                patch("src.tasks.AutoHotelTask.HotelEngine") as engine_cls, \
                patch("src.tasks.AutoHotelTask.record_diagnostic") as diagnostic, \
                patch("src.tasks.AutoHotelTask.logger") as logger:
            engine_cls.return_value.run.side_effect = RuntimeError("secret detail")
            self.assertFalse(task.run())
        session_cls.return_value.close.assert_called_once()
        logger.exception.assert_called_once()
        message = task.info_set.call_args.args[1]
        self.assertIn("RuntimeError", message)
        self.assertNotIn("secret detail", message)
        self.assertEqual(diagnostic.call_args.kwargs["error_type"], "RuntimeError")
        self.assertEqual(diagnostic.call_args.kwargs["outcome"], "unexpected_error")

    def test_cancellation_is_reraised_and_session_is_closed(self):
        from ok.task.exceptions import TaskDisabledException

        task = self.make_task()
        with patch("src.tasks.AutoHotelTask.HotelSession") as session_cls, \
                patch("src.tasks.AutoHotelTask.HotelEngine") as engine_cls, \
                patch("src.tasks.AutoHotelTask.record_diagnostic"):
            engine_cls.return_value.run.side_effect = TaskDisabledException()
            with self.assertRaises(TaskDisabledException):
                task.run()
        session_cls.return_value.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
