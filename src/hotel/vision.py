"""Read-only screen recognition for the Hilbert Hotel free-flow task.

All coordinates are on a 1920x1080, 16:9 game client.  The functions here only
interpret a frame and propose one action; they never send input.  Anything that
is not positively recognised returns ``None`` so the engine waits or stops.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from math import isfinite
from pathlib import Path
import re
import unicodedata

import cv2
import numpy as np

from src.keybindings import key_for

HOTEL = "希尔伯特旅馆"
LAYER = "辉煌岁月层级"
HOTEL_LEVELS = ("辉煌岁月层级", "窃语与秘辛层级", "摩登时代层级")
TIERS = ("I", "II", "III", "IV", "V")
# Difficulty tabs run left-to-right across the bottom bar.  These are
# centres on the 1920x1080 reference frame.
DIFFICULTY_CENTERS = (165, 450, 735, 1020, 1305)
DIFFICULTY_Y = 981
# Relative to each tab's center on the 1920x1080 reference frame.  Unlocked
# tabs render both a bright left Roman numeral and a bright right "难度 X"
# caption; locked tabs darken the numeral and swap the caption for a padlock.
# Keeping both checks inside these tight boxes prevents bright lobby floor
# edges or particles from making locked tabs (especially III and IV) look open.
DIFFICULTY_NUMERAL_BOX = (-95, 950, -35, 992)
DIFFICULTY_CAPTION_BOX = (-35, 955, 65, 998)
DIFFICULTY_BRIGHT_THRESHOLD = 160
DIFFICULTY_MIN_BRIGHT_PIXELS = 150
PARTY_CENTERS = (1489, 1608, 1705, 1806)
RECOMMENDED_TAB_POINT = (1778, 810)
RECOMMENDED_TAB_BOX = (1680, 760, 1900, 870)
RECOMMENDED_ACTIONS = (1060, 330, 1370, 780)
REGISTER_BUTTON_CLICK = (1640, 989)
TIER_MODES = (
    "lowest", "highest", "highest_minus_1", "current",
    "I", "II", "III", "IV", "V",
)
# The floating door badge sits slightly to the right of the actual entrance.
# Align the badge left of the screen centre so that holding W carries the
# character into the doorway rather than stopping at its left edge.
DOOR_SCREEN_CENTER_X = 960
DOOR_AIM_OFFSET = -60
DOOR_AIM_X = DOOR_SCREEN_CENTER_X + DOOR_AIM_OFFSET
DOOR_ALIGN_PX = 30
DOOR_FINE_PX = 55
DOOR_SMALL_PX = 300
# Camera steering uses proportional relative-mouse counts once the engine has
# measured this user's pixels-per-count gain.  Before that, a short fixed
# probe keeps the badge inside the OCR search area even at high sensitivity;
# the engine measures the resulting displacement and refines the gain.  A
# large proportional first guess (the old 0.09 px/count assumption) could
# throw the badge out of view before any measurement was possible.
DOOR_TURN_PROBE_COUNTS = 8
DOOR_TURN_DAMPING = 0.85
DOOR_TURN_MAX_COUNTS = 1800
# After the final boss dies, two plain floating labels mark the settlement
# point (住宿激励) and the checkout point (退房离店).  Unlike the door badge,
# these labels sit above their interaction points, so aim at the screen centre.
FINAL_REWARD_LABEL = "住宿激励"
FINAL_EXIT_LABEL = "退房离店"
FINAL_TARGET_LABELS = {
    "reward": FINAL_REWARD_LABEL,
    "exit": FINAL_EXIT_LABEL,
}
FINAL_AIM_X = DOOR_SCREEN_CENTER_X
FINAL_ALIGN_PX = 40
FINAL_FINE_PX = 70
FINAL_SMALL_PX = 300
FINAL_TARGET_Y_MIN = 100
FINAL_TARGET_Y_MAX = 480
# In the fifth room (template 62) the distant door badge can fade out while
# the floating lodging-reward label is still readable.  That label is only a
# temporary walking waypoint there: never an interaction target.  It sits
# lower than the final-room labels, so search a taller region and do not reuse
# the final-room vertical bound.
FIFTH_ROOM_WAYPOINT_SEARCH = (320, 40, 1880, 660)
FIFTH_ROOM_WAYPOINT_Y_MIN = 100
FIFTH_ROOM_WAYPOINT_Y_MAX = 620
# A fight room's hourglass carries the same floating battle badge as a door
# (for example 精英战斗).  Unlike a door badge, it floats directly above the
# glass, so the horizontal aim point is the screen centre.
HOURGLASS_AIM_X = DOOR_SCREEN_CENTER_X
HOURGLASS_ALIGN_PX = 40
HOURGLASS_FINE_PX = 70
HOURGLASS_SMALL_PX = 300
# Door badges stay small, so the door recognizer caps labels at 130 px wide.
# The hourglass badge is read from close range, where it grows on screen: on
# the frame that shows the F prompt (template 60) it is 135x44 px near the top
# of the search area.  The cap dropped it exactly when the walk was about to
# bring up the prompt, so the hourglass recognizer allows the close-up size.
HOURGLASS_LABEL_MAX_WIDTH = 260
HOURGLASS_LABEL_MAX_HEIGHT = 80
HOURGLASS_LABEL_Y_MIN = 40

# Page layout on the 1920x1080 reference frame.
HEADER = (100, 29, 297, 98)
# The training-panel entry replaces the old city-menu route.  The title and
# subtitle of the page share HEADER; the selected hotel page is confirmed by
# its weekly-score line before the hotel card is opened.
TRAINING_PANEL_TITLE = "待办事项"
TRAINING_HOTEL_TAB_POINT = (962, 236)
TRAINING_HOTEL_SUMMARY = (300, 320, 620, 390)
TRAINING_HOTEL_CARD_POINT = (636, 527)
HOTEL_LAYER_ENTRY = (1115, 947, 1350, 1011)
LEVEL_ENTRY_BOX = (1023, 745, 1913, 1035)
LEVEL_BACK_POINT = (1847, 65)
WEEKLY_REWARD = (72, 285, 235, 356)
INTERACTION = (1050, 537, 1300, 590)
INTERACTION_KEY = (913, 533, 983, 599)
EVENT_TITLE = (103, 43, 241, 91)
EVENT_HOTEL = (1620, 169, 1890, 218)
EVENT_GO = (1560, 953, 1735, 1026)
EVENT_GO_BRIGHT = (1490, 969, 1810, 1007)
EVENT_LIST = (74, 138, 306, 978)
MENU_EVENTS = (402, 469, 497, 497)
MENU_ROAM = (402, 589, 497, 618)
REGISTER_TITLE = (1430, 97, 1650, 138)
REGISTER_DIFFICULTY = (1430, 132, 1565, 174)
REGISTER_BUTTON = (1539, 953, 1742, 1026)
REGISTER_BUTTON_WINGS = ((1510, 970, 1575, 1006), (1700, 970, 1765, 1006))
REGISTER_UNLOCK_NOTICE = (1430, 965, 1860, 1015)
ROOM_HUD = (30, 108, 395, 281)
ROOM_HUD_LINE = (28, 235, 410, 280)
ROOM_HUD_TIGHT = (30, 240, 290, 275)
ROOM_HUD_MID = (50, 238, 370, 276)
ROOM_PROMPT = (20, 280, 510, 335)
ROOM_COUNTER = (49, 111, 160, 187)
# 红沙漏的完整提示比选门提示长：「与目标交互后开启战斗」右端超过 365 px。
# 保留同一行的裁剪高度，向右覆盖 ROOM_PROMPT，避免截断后误判为没有沙漏。
ROOM_START_HINT = (72, 287, 510, 328)
# The floating badge can sit high in the frame when the player is close to a
# door; template 41 has the battle icon around y=90 and its label around y=124.
# Keep the search area above the old 140px line so those doors are not missed.
DOOR_SEARCH = (320, 40, 1880, 500)
DOOR_SEARCH_NARROW = (350, 40, 1550, 500)
# Far-away door labels shrink to about 20x12 pixels (template 61).  The OCR
# detector skips them when the whole search area is downscaled at once, but
# still reads them from a small crop.  Used only after both searches above
# found no battle door, so a nearby door keeps its single-pass cost.
DOOR_SEARCH_TILES = (
    (320, 40, 820, 280),
    (700, 40, 1200, 280),
    (1080, 40, 1580, 280),
    (1400, 40, 1880, 280),
    (320, 280, 820, 500),
    (700, 280, 1200, 500),
    (1080, 280, 1580, 500),
    (1400, 280, 1880, 500),
)
# The tiny distant label is an OCR coin flip: measured on template 61, moving
# the camera by a single pixel drops the base tiled pass from 15/23 to 12/23
# hits.  When the first pass over the tiles finds no battle door, scan the same
# tiles through a crop shifted a few pixels down; that lifts the measured hit
# rate to 22/23 without touching the thresholds of a nearby readable door.
DOOR_SEARCH_TILE_RETRY_OFFSETS = ((0, 6),)
# While the camera turns, the tiny distant badge is read with low confidence
# (0.57-0.70 measured on the after-turn frames) and with one stray or wrong
# character, e.g. 「战斗用」/「战汁」/「融斗困推」.  Tiled passes therefore read
# below the default 0.80 acceptance and rely on the short noisy battle-label
# filter below; nearby labels keep the strict threshold on the main passes.
DOOR_LABEL_TILE_THRESHOLD = 0.5
# Template 61's distant 「战斗」 label is 18x12 at 1920x1080; the old 20x10
# floor would drop it even when a tiled OCR pass finds it.
DOOR_LABEL_MIN_WIDTH = 12
DOOR_LABEL_MIN_HEIGHT = 8
MODAL_TITLE = (466, 262, 626, 326)
FAILURE_TITLE = (815, 207, 1104, 279)
SUMMARY_TITLE = (835, 29, 1078, 86)
ROOM_TITLE = (101, 45, 259, 94)
SHOP_BUY = (1580, 965, 1743, 1015)
# Post-battle and settlement pages captured from the full-run recording.
SETTLEMENT_INTERACTION = (900, 510, 1320, 605)
MODAL_ABANDON = (550, 715, 690, 800)
MODAL_SINGLE = (790, 715, 1140, 800)
MODAL_DOUBLE = (1140, 715, 1480, 800)
MODAL_SINGLE_POINT = (960, 761)
MODAL_DOUBLE_POINT = (1303, 761)
REWARD_POPUP_TITLE = (840, 170, 1080, 290)
REWARD_CLOSE_HINT = (800, 950, 1120, 1025)
REWARD_BLANK_POINT = (300, 800)
CARD_CONFIRM = (1620, 945, 1790, 1025)
CARD_CONFIRM_GOLD = (1650, 955, 1780, 1020)
CARD_TOOLTIP_HINT = (760, 840, 1160, 920)
CARD_TOOLTIP_BLANK_POINT = (300, 800)
CARD_TOOLTIP_CLOSE_LABEL = "关闭卡牌词条提示"
# The 「获得礼宾卡」 reward card screen is a full-screen display of the obtained
# card: its banner sits in the summary-title band and the hint under the card
# sits in the same band as the card tooltip hint.  There is no confirm button,
# so the only safe way to leave it is a click on blank space.
REWARD_CARD_TITLE = SUMMARY_TITLE
REWARD_CARD_TITLE_TEXT = "获得礼宾卡"
REWARD_CARD_HINT = CARD_TOOLTIP_HINT
REWARD_CARD_CLOSE_LABEL = "关闭获得礼宾卡奖励卡"
SETTLEMENT_TITLE = (835, 29, 1078, 86)
SETTLEMENT_EXIT = (720, 940, 870, 1035)
HOME_TRANSITION = (20, 900, 500, 1000)
# In-progress run pages captured from templates 63 and 64 (1920x1080).
# Template 63 is the paused battle menu: 「继续」「保留进度」「退出战斗」.
# Template 64 is the difficulty page of a run still in progress: its bottom
# right corner offers 「终止并结算」 and 「续订客房」 instead of 「登记入住」.
PAUSE_TITLE = (49, 43, 295, 144)
PAUSE_KEEP_PROGRESS = (138, 878, 242, 911)
PAUSE_RESUME = (136, 788, 196, 824)
PAUSE_KEEP_PROGRESS_CLICK = (190, 895)
RUN_SETTLE_BUTTON = (1452, 968, 1574, 1007)
RUN_SETTLE_CLICK = (1513, 987)
RUN_REBOOK_BUTTON = (1686, 971, 1786, 1005)
RUN_REBOOK_CLICK = (1736, 988)
BATTLE_RESULT = (800, 200, 1120, 370)
_CARD_TITLES = ("催化剂选择", "礼宾卡选择", "纪念品选择")
RESHAPE_TITLE = "催化剂重塑"
RESHAPE_CONFIRM_LABEL = "催化剂重塑：按F确认"

_LEVEL_PATTERN = "|".join(re.escape(level) for level in HOTEL_LEVELS)
_TIER_TEXT = re.compile(rf"(?:{_LEVEL_PATTERN})难度(III|IV|II|V|I)(?![IV])")
_BARE_TIER = re.compile(r"难度(III|IV|II|V|I)")
_EASY = f"{LAYER}难度I"
_PROGRESS = re.compile(r"(?:进度)?([1-9][0-9]*)/([1-9][0-9]*)")
# Floating door labels after stripping OCR punctuation and whitespace.  Battle
# doors always win; a supply shop is only a fallback when no battle door is
# visible, and its page is left with Esc without buying anything.
_DOOR_NAMES = frozenset({
    "战斗",
    "普通战斗",
    "精英战斗",
    "战斗困难",
    "困难战斗",
    "无伤战斗",
    "战斗无伤",
    "首领战斗",
    "战斗首领",
})
_SUPPLY_DOOR_NAMES = frozenset({"补给商店", "补给店"})
_DOOR_TEMPLATE_DIR = Path(__file__).resolve().parents[2] / "assets" / "hotel"
_DOOR_TEMPLATE_NAMES = ("door_battle.png", "door_elite.png")
_DOOR_TEMPLATE_SCALES = (0.85, 1.0, 1.15, 1.3, 1.45, 1.6, 1.75)
_DOOR_TEMPLATE_THRESHOLD = 0.78
_DOOR_TEMPLATE_FACTOR = 0.5
_FOREIGN_DOOR_WORDS = (
    "商店", "休息", "恢复", "治疗", "事件", "纪念品", "重塑",
)


@dataclass(frozen=True)
class HotelAction:
    """One proposed or executed step.  ``kind`` describes what input it needs."""

    kind: str
    label: str
    point: tuple[int, int] | None = None
    key: str | None = None
    tier: str | None = None
    step: int | None = None
    # Optional camera-gain anchor for a turn that is not tied to a door badge.
    # ``None`` keeps the existing door/anchor behaviour.
    anchor_x: int | None = None


@dataclass(frozen=True)
class OcrWord:
    text: str
    x: int
    y: int
    width: int
    height: int

    @property
    def center(self) -> tuple[int, int]:
        return (round(self.x + self.width / 2), round(self.y + self.height / 2))


def _clean(text) -> str:
    if not isinstance(text, str):
        return ""
    return "".join(unicodedata.normalize("NFKC", text).split())


def room_start_hint(view: FrameView) -> str:
    """Read the full battle/rest hint; red hourglasses have a longer line."""
    return _clean(view.text(ROOM_START_HINT, scale=view.text_scale))


class FrameView:
    """Cached OCR access to one fresh 1920x1080 BGR frame.

    ``task.ocr(frame=...)`` returns ok-script words whose coordinates are
    relative to the supplied crop.  Crops are enlarged before OCR for the small
    Chinese labels and the coordinates are mapped back to the reference frame.
    """

    def __init__(self, frame, task, *, text_scale: int = 3, door_scale: int = 2):
        self.frame = frame
        self.task = task
        self.text_scale = text_scale
        self.door_scale = door_scale
        self._cache: dict[tuple, tuple[OcrWord, ...]] = {}

    def valid(self) -> bool:
        return (
            isinstance(self.frame, np.ndarray)
            and self.frame.shape[:2] == (1080, 1920)
            and self.frame.ndim == 3
        )

    # Backwards-friendly alias for callers that treated validity as internal.
    _valid = valid

    def locate(
        self, box, *, scale: int | None = None, threshold: float = .80,
    ) -> tuple[OcrWord, ...]:
        if not self._valid():
            return ()
        l, t, r, b = (int(v) for v in box)
        scale = self.door_scale if scale is None else int(scale)
        threshold = float(threshold)
        key = (l, t, r, b, scale, threshold)
        if key in self._cache:
            return self._cache[key]
        crop = self.frame[t:b, l:r, :3]
        if crop.size == 0:
            self._cache[key] = ()
            return ()
        if scale > 1:
            crop = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
        try:
            raw = self.task.ocr(
                frame=crop, threshold=threshold, log=False, screenshot=False,
            ) or ()
        except Exception:
            raw = ()
        words: list[OcrWord] = []
        for word in raw:
            name = _clean(getattr(word, "name", ""))
            if not name:
                continue
            values = [getattr(word, k, None) for k in ("x", "y", "width", "height")]
            if any(not isinstance(v, (int, float)) or not isfinite(v) for v in values):
                continue
            x, y, width, height = (float(v) / scale for v in values)
            if width <= 0 or height <= 0:
                continue
            words.append(OcrWord(name, round(l + x), round(t + y), round(width), round(height)))
        result = tuple(words)
        self._cache[key] = result
        return result

    def words(self, box, *, scale: int | None = None) -> tuple[str, ...]:
        return tuple(word.text for word in self.locate(box, scale=scale))

    def text(self, box, *, scale: int | None = None) -> str:
        return "".join(self.words(box, scale=scale))


def _bright(frame, box, minimum: int = 3000) -> bool:
    l, t, r, b = box
    return int((frame[t:b, l:r, :3].min(axis=2) > 175).sum()) >= minimum


def parse_progress(words) -> tuple[int, int] | None:
    """Read exactly one consistent ``current/total`` hotel counter."""
    values: set[tuple[int, int]] = set()
    words = tuple(words)
    joined = "".join(words)
    if not any(level in joined for level in HOTEL_LEVELS):
        return None
    for index, word in enumerate(words):
        match = _PROGRESS.fullmatch(word)
        if not match:
            continue
        if not word.startswith("进度") and "进度" not in words[max(index - 1, 0):index + 2]:
            return None
        values.add((int(match.group(1)), int(match.group(2))))
    if len(values) != 1:
        return None
    current, total = values.pop()
    return (current, total) if current <= total else None


def target_tier(mode: str, highest: str | None, offset: int = 1) -> str | None:
    """Map the user's difficulty preference onto an unlocked tier."""
    if mode == "current":
        return None
    if mode in TIERS:
        return mode
    if mode not in TIER_MODES:
        return None
    if mode == "lowest":
        return "I"
    if highest not in TIERS:
        return None
    if mode == "highest":
        return highest
    if type(offset) is int and 1 <= offset < len(TIERS):
        return TIERS[max(0, TIERS.index(highest) - offset)]
    return None


def _difficulty_available(frame, center: int) -> bool:
    """A difficulty tab is available only when both numeral and caption are lit.

    Locked tabs darken the left Roman numeral and replace the right "难度 X"
    caption with a dim padlock.  Checking only one wide box let bright lobby
    floor edges and particles leak through locked tabs (III/IV) and caused
    ``mode="highest"`` to click a locked difficulty.
    """
    num_l, num_t, num_r, num_b = DIFFICULTY_NUMERAL_BOX
    cap_l, cap_t, cap_r, cap_b = DIFFICULTY_CAPTION_BOX
    numeral = frame[num_t:num_b, center + num_l:center + num_r, :3]
    caption = frame[cap_t:cap_b, center + cap_l:center + cap_r, :3]
    if numeral.size == 0 or caption.size == 0:
        return False
    num_bright = int((numeral.min(axis=2) > DIFFICULTY_BRIGHT_THRESHOLD).sum())
    cap_bright = int((caption.min(axis=2) > DIFFICULTY_BRIGHT_THRESHOLD).sum())
    return (
        num_bright >= DIFFICULTY_MIN_BRIGHT_PIXELS
        and cap_bright >= DIFFICULTY_MIN_BRIGHT_PIXELS
    )


def _selected_difficulty(frame, available: list[str]) -> str | None:
    """Read the selected tab from its under-tab glow, not from ambiguous OCR."""
    if not available:
        return None
    glows = []
    for tier in available:
        center = DIFFICULTY_CENTERS[TIERS.index(tier)]
        glows.append(float(frame[1005:1019, center - 12:center + 18].mean()))
    order = sorted(range(len(available)), key=lambda index: glows[index], reverse=True)
    if len(order) > 1 and glows[order[0]] - glows[order[1]] < 8.0:
        return None
    return available[order[0]]


def _plus_template(size: int) -> np.ndarray:
    template = np.zeros((size, size), dtype=np.uint8)
    middle = size // 2
    width = max(2, size // 9)
    template[middle - width:middle + width + 1, :] = 255
    template[:, middle - width:middle + width + 1] = 255
    return template


def _empty_party(frame) -> bool:
    """Return True only when all four party slots clearly show a white plus."""
    for center in PARTY_CENTERS:
        area = frame[860:920, center - 36:center + 36, :3]
        if area.shape[:2] != (60, 72):
            return False
        gray = cv2.cvtColor(area, cv2.COLOR_BGR2GRAY)
        score = max(
            cv2.minMaxLoc(cv2.matchTemplate(gray, _plus_template(size), cv2.TM_CCOEFF_NORMED))[1]
            for size in (24, 28, 32)
        )
        if score < .68:
            return False
    return True


def _recommended_tab_visible(view: FrameView) -> bool:
    return "推荐搭档" in view.words(RECOMMENDED_TAB_BOX, scale=2)


def registration_level(view: FrameView) -> str | None:
    """Return the hotel level shown on the level/registration page."""
    if HOTEL not in view.text(HEADER, scale=view.text_scale):
        return None
    title = view.text(REGISTER_TITLE, scale=view.text_scale)
    matches = [level for level in HOTEL_LEVELS if level in title]
    return matches[0] if len(matches) == 1 else None


def _button_caption(view: FrameView, box, names: tuple[str, ...]) -> str:
    """Read one compact button caption; scale 2 is most reliable on gold buttons."""
    for scale in (2, view.text_scale):
        text = view.text(box, scale=scale)
        for name in names:
            if name in text:
                return name
    return ""


def pause_menu_action(view: FrameView) -> HotelAction | None:
    """Template 63: paused battle menu.  Only 「保留进度」 is ever clicked."""
    if _button_caption(view, PAUSE_KEEP_PROGRESS, ("保留进度",)) != "保留进度":
        return None
    title = view.text(PAUSE_TITLE, scale=view.text_scale)
    resume = _button_caption(view, PAUSE_RESUME, ("继续",))
    if "暂停" not in title and resume != "继续":
        return None
    return HotelAction("click", "暂停菜单：保留进度", PAUSE_KEEP_PROGRESS_CLICK)


def abandon_run_action(view: FrameView) -> HotelAction | None:
    """Template 64 (or a defeat page): 「终止并结算」 ends the failed run."""
    if _button_caption(view, RUN_SETTLE_BUTTON, ("终止并结算",)) != "终止并结算":
        return None
    return HotelAction("click", "终止并结算", RUN_SETTLE_CLICK)


def rebook_run_action(view: FrameView) -> HotelAction | None:
    """Template 64: the in-progress difficulty page offers 「续订客房」."""
    if _button_caption(view, RUN_REBOOK_BUTTON, ("续订客房",)) != "续订客房":
        return None
    if abandon_run_action(view) is None:
        return None
    return HotelAction("click", "续订客房", RUN_REBOOK_CLICK)


def registration_action(
    view: FrameView,
    *,
    mode: str = "lowest",
    offset: int = 1,
    level: str | None = None,
    team: int = 0,
) -> HotelAction | None:
    """Return the next action on the hotel difficulty registration page."""
    frame = view.frame
    current_level = registration_level(view)
    if current_level is None:
        return None
    if level is not None and current_level != level:
        return None
    # Template 64 reuses the difficulty page for a run still in progress.  It
    # shows 「续订客房」/「终止并结算」 instead of a fresh registration button.
    if rebook_run_action(view) is not None:
        return None

    available: list[str] = []
    for tier, center in zip(TIERS, DIFFICULTY_CENTERS):
        if _difficulty_available(frame, center):
            available.append(tier)
    # Slots must be a contiguous unlocked prefix; never infer from a gap.
    if not available or available != list(TIERS[:len(available)]):
        return None
    selected_tier = _selected_difficulty(frame, available)
    if selected_tier is None:
        return None
    highest = available[-1]
    if mode == "current":
        wanted = selected_tier
    elif mode in TIERS:
        wanted = mode
    else:
        wanted = target_tier(mode, highest, offset)
    if wanted is None:
        return None
    if wanted not in available:
        return HotelAction(
            "stop",
            f"目标难度 {wanted} 尚未解锁或无法确认，已停止（未入住）。",
        )
    if wanted != selected_tier:
        index = TIERS.index(wanted)
        return HotelAction(
            "click", f"选择难度 {wanted}",
            (DIFFICULTY_CENTERS[index], DIFFICULTY_Y),
            tier=wanted,
        )

    # Scale 2 is more reliable than scale 3 for this compact gold button.
    # Match the caption inside the crop so a stray OCR fragment cannot hide it.
    button = ""
    scales = tuple(dict.fromkeys((2, view.text_scale)))
    for scale in scales:
        text = view.text(REGISTER_BUTTON, scale=scale)
        button = next(
            (name for name in ("登记入住", "配置阵容") if name in text), "",
        )
        if button:
            break
    if not button:
        # Same scale fallback as the button caption, so a missed OCR pass
        # at scale 2 cannot leave the task waiting until timeout.
        for scale in scales:
            if "解锁" in view.text(REGISTER_UNLOCK_NOTICE, scale=scale):
                return HotelAction(
                    "stop",
                    f"目标难度 {wanted} 尚未解锁或无法确认，已停止（未入住）。",
                )
        return None
    # The gold button has an animation; verify bright wings on both sides
    # instead of trusting OCR alone.
    for wing in REGISTER_BUTTON_WINGS:
        l, t, r, b = wing
        patch = frame[t:b, l:r, :3]
        if (patch.min(axis=2) > 116).mean() < .70 or patch[:, :, 1].mean() < 160:
            return None
    if button == "配置阵容":
        if not _empty_party(frame):
            return HotelAction(
                "stop",
                "旅馆阵容需要配置，但已有角色或无法确认四个槽位，"
                "已停止并保留原阵容（未入住）。",
            )
        if team == 4:
            return HotelAction(
                "stop",
                "当前阵容为空且设置为手动编队，已停止（未入住）。",
            )
        if not _recommended_tab_visible(view):
            return HotelAction(
                "stop",
                "旅馆阵容为空，但未确认推荐搭档入口，已停止（未入住）。",
            )
        return HotelAction(
            "click", "打开推荐搭档", RECOMMENDED_TAB_POINT, tier=wanted,
        )
    return HotelAction(
        "click", f"登记入住难度{wanted}", REGISTER_BUTTON_CLICK, tier=wanted,
    )


def recommended_team_action(view: FrameView, *, team: int = 0) -> HotelAction | None:
    """Choose the configured enabled recommended team, if that list is open."""
    words = [
        word for word in view.locate(RECOMMENDED_ACTIONS, scale=2)
        if word.text == "应用"
    ]
    if not words:
        return None
    ordered = sorted(words, key=lambda item: (item.y, item.x))
    if team in (1, 2, 3):
        if len(ordered) < team:
            return HotelAction(
                "stop",
                f"没有符合设置的可用推荐队伍（推荐队伍 {team}），已停止（未入住）。",
            )
        word = ordered[team - 1]
    elif team == 0:
        word = ordered[0]
    else:
        return None
    return HotelAction("click", "应用推荐搭档", word.center)


@lru_cache(maxsize=4)
def _load_door_template(name: str):
    """Load a door icon template without relying on cv2's non-ASCII paths."""
    try:
        data = np.fromfile(str(_DOOR_TEMPLATE_DIR / name), dtype=np.uint8)
    except OSError:
        return None
    if data.size == 0:
        return None
    image = cv2.imdecode(data, cv2.IMREAD_GRAYSCALE)
    return image if image is not None and image.size else None


def _door_icon_targets(view: FrameView) -> list[tuple[int, int]]:
    """Find battle-door icons by template matching, for when the label fades."""
    frame = view.frame
    if (not isinstance(frame, np.ndarray) or frame.ndim != 3
            or frame.shape[:2] != (1080, 1920) or float(frame.std()) < 1.0):
        return []
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    left, top, right, bottom = DOOR_SEARCH
    factor = _DOOR_TEMPLATE_FACTOR
    search = cv2.resize(
        gray[top:bottom, left:right], None, fx=factor, fy=factor,
        interpolation=cv2.INTER_AREA,
    )
    candidates: list[tuple[float, int, int]] = []
    for name in _DOOR_TEMPLATE_NAMES:
        template = _load_door_template(name)
        if template is None:
            continue
        for scale in _DOOR_TEMPLATE_SCALES:
            width = int(round(template.shape[1] * scale * factor))
            height = int(round(template.shape[0] * scale * factor))
            if (width < 8 or height < 8
                    or width >= search.shape[1] or height >= search.shape[0]):
                continue
            resized = cv2.resize(template, (width, height), interpolation=cv2.INTER_AREA)
            response = cv2.matchTemplate(search, resized, cv2.TM_CCOEFF_NORMED)
            mask = (response >= _DOOR_TEMPLATE_THRESHOLD).astype(np.uint8)
            count, _labels, _stats, centroids = cv2.connectedComponentsWithStats(
                mask, connectivity=8,
            )
            for index in range(1, count):
                cx, cy = centroids[index]
                px = left + int(round((cx + (width - 1) / 2) / factor))
                py = top + int(round((cy + (height - 1) / 2) / factor))
                if not (400 <= px <= 1780 and 60 <= py <= 500):
                    continue
                row = min(max(int(round(cy)), 0),
                          response.shape[0] - 1)
                col = min(max(int(round(cx)), 0),
                          response.shape[1] - 1)
                candidates.append((float(response[row, col]), px, py))
    candidates.sort(reverse=True)
    found: list[tuple[int, int]] = []
    for _score, x, y in candidates:
        if any(abs(x - ux) <= 30 and abs(y - uy) <= 30 for ux, uy in found):
            continue
        found.append((x, y))
    found.sort(key=lambda point: abs(point[0] - DOOR_AIM_X))
    return found


def _door_label_allows(cx: int, cy: int, words) -> bool:
    """Reject an icon match when nearby OCR names an excluded door type."""
    nearby = [
        word for word in words
        if (abs(word.center[0] - cx) <= 70
            and abs(word.center[1] - cy) <= 80)
    ]
    if not nearby:
        return True
    text = _clean("".join(word.text for word in nearby))
    if any(marker in text for marker in _FOREIGN_DOOR_WORDS):
        return False
    return True


def _door_key(text: str) -> str:
    """Normalize a door label for matching across OCR punctuation slips."""
    return "".join(
        char for char in _clean(text)
        if "\u4e00" <= char <= "\u9fff"
    )


def _battle_door_key(key: str) -> bool:
    """Whether a cleaned door label can name a battle door.

    Distant badges are only ~18 px wide, so OCR sometimes appends a stray
    glyph (「战斗用」) or misreads one of the two characters (「战汁」,
    「融斗困推」) while the camera is turning.  Exact names from
    ``_DOOR_NAMES`` always match; other short labels that still carry
    「战」 or 「斗」 count as a noisy battle badge.
    """
    if key in _DOOR_NAMES:
        return True
    return 2 <= len(key) <= 4 and ("战" in key or "斗" in key)


def _door_groups(
    view: FrameView,
) -> tuple[list[tuple[int, int]], list[tuple[int, int]], bool]:
    """Return the battle-door and supply-shop targets seen in this frame."""
    battle: list[tuple[int, int]] = []
    supply: list[tuple[int, int]] = []
    search_words: list = []

    def collect(words) -> None:
        for word in words:
            key = _door_key(word.text)
            if _battle_door_key(key):
                target_list = battle
            elif key in _SUPPLY_DOOR_NAMES or key.startswith("补给"):
                # OCR often truncates 「补给商店」 to 「补给高」 or 「补给」
                # while the camera turns.  No battle-door name starts with
                # 「补给」, so the prefix is safe and keeps the fallback target
                # visible across more frames.
                target_list = supply
            else:
                continue
            x, y = word.center
            if not (DOOR_LABEL_MIN_WIDTH <= word.width <= 130
                    and DOOR_LABEL_MIN_HEIGHT <= word.height <= 60):
                continue
            if not (400 <= x <= 1780 and 60 <= word.y <= 440):
                continue
            if not any(
                abs(x - ux) <= 12 and abs(y - uy) <= 15
                for ux, uy in target_list
            ):
                target_list.append((x, y))

    for box in (DOOR_SEARCH, DOOR_SEARCH_NARROW):
        words = view.locate(box, scale=view.door_scale)
        if not search_words:
            search_words = list(words)
        collect(words)
        if battle:
            break
    if not battle:
        # Template 61: 在两个门的远景下整块搜索区读不到门牌，只有切成小块后
        # OCR 才能认出约 18x12 的「战斗」。仅当整块扫描没有战斗门时逐块重试，
        # 一旦找到就停，避免对已经可识别的画面增加开销。
        for offset_x, offset_y in ((0, 0), *DOOR_SEARCH_TILE_RETRY_OFFSETS):
            for box in DOOR_SEARCH_TILES:
                shifted = (
                    box[0] + offset_x, box[1] + offset_y,
                    box[2] + offset_x, box[3] + offset_y,
                )
                words = view.locate(
                    shifted, scale=view.door_scale,
                    threshold=DOOR_LABEL_TILE_THRESHOLD,
                )
                if not search_words:
                    search_words = list(words)
                collect(words)
                if battle:
                    break
            if battle:
                break
    labeled = bool(battle)
    # The supply-shop NPC has an overhead icon that can resemble the battle
    # badge in a template match.  Once a shop sign is readable, do not let a
    # template-only icon become a battle door: a real battle door will either
    # show its own label or be re-checked after the shop leaves the view.
    if not battle and not supply:
        for x, y in _door_icon_targets(view):
            # The label OCR finds the door first when it is readable; the icon
            # fills the gap after the floating label has faded near the doorway.
            if any(abs(x - ux) <= 40 for ux, _uy in battle):
                continue
            if not _door_label_allows(x, y, search_words):
                continue
            battle.append((x, y))
    # Several battle doors can be visible at once (for example a normal and a
    # hard battle side by side).  Always take the leftmost one instead of
    # re-ranking by distance on every frame; as the camera turns, the nearest
    # door can change and make the player alternate left and right without
    # entering either doorway.
    battle.sort(key=lambda point: (point[0], point[1]))
    supply.sort(key=lambda point: (abs(point[0] - DOOR_AIM_X), point[0]))
    return battle, supply, labeled


def door_choices(
    view: FrameView,
) -> tuple[tuple[int, int] | None, tuple[int, int] | None]:
    """Return the leftmost battle and nearest supply targets separately.

    The engine uses the supply target to decide whether to scan the room
    before taking the shop fallback.  Battle doors always take precedence.
    """
    battle, supply, _labeled = _door_groups(view)
    return (
        battle[0] if battle else None,
        supply[0] if supply else None,
    )


def door_choice_details(
    view: FrameView,
) -> tuple[tuple[int, int] | None, tuple[int, int] | None, bool]:
    """Return battle and supply targets plus whether a label found the door.

    The third value is ``False`` when the battle target came only from a
    template match.  Callers can then ignore a template-only icon while a
    recently seen shop label is merely flickering out for a frame.
    """
    battle, supply, labeled = _door_groups(view)
    return (
        battle[0] if battle else None,
        supply[0] if supply else None,
        labeled,
    )


def _door_targets(
    view: FrameView, *, allow_supply: bool = True,
) -> list[tuple[int, int]]:
    """Find a battle door, optionally falling back to a supply shop."""
    battle, supply, _labeled = _door_groups(view)
    found = battle if battle else (supply if allow_supply else [])
    return list(found)


def door_target(
    view: FrameView, *, allow_supply: bool = True,
) -> tuple[int, int] | None:
    """Return the leftmost recognized battle door centre, or ``None``.

    When several battle doors are visible the leftmost one is chosen
    deterministically, so camera movement cannot change the target between
    frames.  If no battle door is visible, the nearest clearly labelled supply
    shop is used as a fallback so a room cannot dead-end on a missing battle
    label.
    Callers that are already walking through a chosen battle doorway pass
    ``allow_supply=False`` so a nearby shop sign cannot pull the walk back.
    """
    battle, supply = door_choices(view)
    if battle is not None:
        return battle
    if allow_supply:
        return supply
    return None


def final_room_target(
    view: FrameView, stage: str = "reward",
) -> tuple[int, int] | None:
    """Return the floating settlement/checkout label centre in the final room.

    Only the world label is searched; the left-hand objective text and the
    central F prompt are deliberately excluded by the search region and the
    vertical bounds.  The caller must already have confirmed that the boss is
    defeated, because the checkout label can also appear as a page title.
    """
    if stage not in FINAL_TARGET_LABELS:
        raise ValueError(f"最终房结算阶段无效：{stage}")
    target = FINAL_TARGET_LABELS[stage]
    candidates: list[tuple[int, int, int]] = []
    for word in view.locate(DOOR_SEARCH, scale=view.door_scale):
        if target not in _door_key(word.text):
            continue
        x, y = word.center
        if not (FINAL_TARGET_Y_MIN <= y <= FINAL_TARGET_Y_MAX):
            continue
        if word.width < 20 or word.width > 360 or word.height < 10:
            continue
        candidates.append((x, y, word.width))
    if not candidates:
        return None
    x, y, _width = min(
        candidates,
        key=lambda item: (abs(item[0] - FINAL_AIM_X), item[1]),
    )
    return (x, y)


def fifth_room_waypoint(view: FrameView) -> tuple[int, int] | None:
    """Return the floating 住宿激励 label used as a temporary room-5 waypoint.

    The caller must only use this while no door target is visible, must switch
    back to a door as soon as one is recognized, and must never press F from
    this label alone.  The wider lower range covers the label position seen in
    template 62 (about y=470) at long range.
    """
    candidates: list[tuple[int, int, int]] = []
    for word in view.locate(FIFTH_ROOM_WAYPOINT_SEARCH, scale=view.door_scale):
        if FINAL_REWARD_LABEL not in _door_key(word.text):
            continue
        x, y = word.center
        if not (FIFTH_ROOM_WAYPOINT_Y_MIN <= y <= FIFTH_ROOM_WAYPOINT_Y_MAX):
            continue
        if word.width < 20 or word.width > 360 or word.height < 10:
            continue
        candidates.append((x, y, word.width))
    if not candidates:
        return None
    x, y, _width = min(
        candidates,
        key=lambda item: (abs(item[0] - FINAL_AIM_X), item[1]),
    )
    return (x, y)


def shop_exit_action(view: FrameView) -> HotelAction | None:
    """Leave the shop page without touching any purchase control."""
    if view.text(ROOM_TITLE, scale=view.text_scale) != "商店":
        return None
    return HotelAction("press", "离开商店（不购买）", key="esc")


def _tier_from_ocr(text: str, *, allow_bare: bool = False) -> str | None:
    """Return a complete tier from the HUD, not a truncated or extra glyph.

    The narrow ``ROOM_HUD_MID`` crop contains only ``难度III``; allow that
    single clean phrase there, but never accept a bare fragment from the wider
    HUD crops (which can drop the leading words and misread a stray stroke).
    """
    cleaned = _clean(text)
    match = _TIER_TEXT.search(cleaned)
    if match:
        return match.group(1)
    if allow_bare:
        bare = _BARE_TIER.fullmatch(cleaned)
        if bare:
            return bare.group(1)
    return None


def _choose_tier(
    votes: dict[str, int],
    non_hud: set[str],
    expected: str | None,
) -> str | None:
    """Pick a tier only from agreeing samples, never a single misread glyph."""
    if not votes:
        return None
    top_count = max(votes.values())
    if (expected is not None
            and votes.get(expected, 0) >= 2
            and votes[expected] >= top_count
            and (expected != "I" or expected in non_hud)):
        return expected
    ranked = sorted(votes.items(), key=lambda item: item[1], reverse=True)
    best, count = ranked[0]
    second = ranked[1][1] if len(ranked) > 1 else 0
    if (count >= 2 and count > second
            and (best != "I" or best in non_hud)):
        return best
    return None


def room_evidence(
    view: FrameView,
    expected: str | None = None,
    *,
    include_tier: bool = True,
) -> tuple[tuple[int, int] | None, str | None]:
    """Read ``(current/total, difficulty)`` from the in-room HUD.

    The HUD tier is tiny and OCR regularly turns ``III`` into ``II`` or adds
    an extra vertical stroke at one crop/scale.  Take agreeing readings from
    the wide HUD, a second scale and the mid crop; only fall back to the
    line/tight crops when those samples are inconclusive.  Tier ``I`` still
    needs one of the non-HUD crops to agree.
    """
    words = view.words(ROOM_HUD, scale=view.text_scale)
    progress = parse_progress(words)
    if progress is None:
        return None, None
    if not include_tier:
        # Once the difficulty for this run is known, callers only need the
        # room counter.  Skipping the tiny tier OCR avoids false mismatches
        # when a door label or camera turn obscures the HUD.
        return progress, None

    votes: dict[str, int] = {}
    non_hud: set[str] = set()

    def add(text: str, *, from_hud: bool, allow_bare: bool = False):
        tier = _tier_from_ocr(text, allow_bare=allow_bare)
        if tier is None:
            return
        votes[tier] = votes.get(tier, 0) + 1
        if not from_hud:
            non_hud.add(tier)

    add("".join(words), from_hud=True)
    add("".join(view.words(ROOM_HUD, scale=2)), from_hud=True)
    add(view.text(ROOM_HUD_MID, scale=2), from_hud=False, allow_bare=True)
    tier = _choose_tier(votes, non_hud, expected)
    if tier is not None:
        return progress, tier

    add("".join(view.words(ROOM_HUD, scale=4)), from_hud=True)
    add(view.text(ROOM_HUD_LINE, scale=view.text_scale), from_hud=False)
    add(view.text(ROOM_HUD_TIGHT, scale=view.text_scale), from_hud=False)
    add(view.text(ROOM_HUD_MID, scale=4), from_hud=False, allow_bare=True)
    return progress, _choose_tier(votes, non_hud, expected)


def room_prompt(view: FrameView, progress: tuple[int, int] | None) -> bool:
    """Require the room counter and the explicit next-room prompt on one frame."""
    if not progress or progress[0] >= progress[1]:
        return False
    text = _clean(view.text(ROOM_PROMPT, scale=view.text_scale))
    # Nearby shop signs can be merged into this OCR line while the camera
    # turns.  Keep the distinctive suffix instead of requiring the whole line
    # to equal the exact prompt; one-character OCR slips such as 房闸 must not
    # turn a cleared room into an unknown frame either.  A shop label can also
    # overwrite the first half of the prompt (for example
    # "选锋商店扇门进入下一房间"), so accept the intact "进入下一房" suffix
    # together with door-choice evidence.
    if "选择一扇门进入下一房" in text:
        return True
    if "进入下一房" in text and any(
        marker in text for marker in ("门", "选择", "商店")
    ):
        return True
    # The middle of the prompt is the part the shop sign covers while the
    # camera sweeps.  OCR then still reads the opening "选择一扇门" and the
    # trailing "房间", but garbles everything between them (real failure:
    # "选择一扇门进笑辛店房间").  Accept that stable head + tail instead of
    # turning a covered prompt into an unknown frame and stopping.
    prefix = text.find("选择一扇门")
    return prefix >= 0 and "房" in text[prefix + len("选择一扇门"):]


def room_level(view: FrameView) -> str | None:
    """Read the hotel level name from the in-room HUD.

    The level name sits next to the tiny difficulty suffix.  OCR may return
    the whole HUD as one word or split it across words, so collect samples
    from the same crops used for the room evidence and only accept a name
    that is either unique or wins a multi-sample vote.
    """
    votes: dict[str, int] = {}

    def add(text: str):
        for name in HOTEL_LEVELS:
            if name in text:
                votes[name] = votes.get(name, 0) + 1

    add("".join(view.words(ROOM_HUD, scale=view.text_scale)))
    add("".join(view.words(ROOM_HUD, scale=2)))
    add(view.text(ROOM_HUD_LINE, scale=view.text_scale))
    add(view.text(ROOM_HUD_TIGHT, scale=view.text_scale))
    if not votes:
        return None
    ranked = sorted(votes.items(), key=lambda item: item[1], reverse=True)
    if len(ranked) == 1:
        return ranked[0][0]
    best, count = ranked[0]
    second = ranked[1][1]
    if count >= 2 and count > second:
        return best
    return None


def door_direction(x: int) -> tuple[str, str]:
    """Return ``(turn command, label)`` for a door centre at ``x``.

    The aim point is left of the screen centre so walking forward enters the
    doorway instead of hugging its left side.
    """
    offset = x - DOOR_AIM_X
    if abs(offset) <= DOOR_ALIGN_PX:
        return "w", "靠近战斗门"
    side = "left" if offset < 0 else "right"
    if abs(offset) <= DOOR_SMALL_PX:
        if abs(offset) <= DOOR_FINE_PX:
            return side + "_fine", "对准战斗门"
        return side + "_small", "对准战斗门"
    return side, "对准战斗门"


def door_turn(x: int, gain: float | None = None) -> tuple[str, str, int | None]:
    """Return ``(command, label, signed mouse counts)`` for a door centre.

    ``door_direction`` keeps the coarse/fine command names.  The engine also
    passes the signed proportional count to ``turn_view`` so a far door turns
    quickly while a nearby door cannot bounce across the aim point.
    """
    key, label = door_direction(x)
    if key == "w":
        return key, label, None
    offset = x - DOOR_AIM_X
    return key, label, _proportional_turn(offset, gain)


def _proportional_turn(offset: int, gain: float | None = None) -> int:
    """Return signed relative-mouse counts for a horizontal target offset.

    Without a measured gain, take a small fixed probe instead of assuming a
    default sensitivity.  Once the gain is known, never impose a fixed large
    minimum: sixty counts overshoot the aim point by more than the alignment
    tolerance at high sensitivity and make the camera bounce left and right.
    """
    if gain is None:
        counts = DOOR_TURN_PROBE_COUNTS
    else:
        use_gain = float(gain)
        if not isfinite(use_gain) or use_gain <= 0:
            counts = DOOR_TURN_PROBE_COUNTS
        else:
            counts = int(round(
                abs(offset) / use_gain * DOOR_TURN_DAMPING,
            ))
            counts = max(1, min(DOOR_TURN_MAX_COUNTS, counts))
    return -counts if offset < 0 else counts


def final_target_turn(
    x: int, gain: float | None = None,
) -> tuple[str, str, int | None]:
    """Steer onto a final-room floating label at the screen centre."""
    offset = x - FINAL_AIM_X
    if abs(offset) <= FINAL_ALIGN_PX:
        return "w", "靠近最终房交互点", None
    side = "left" if offset < 0 else "right"
    if abs(offset) <= FINAL_SMALL_PX:
        if abs(offset) <= FINAL_FINE_PX:
            return side + "_fine", "对准最终房交互点", _proportional_turn(offset, gain)
        return side + "_small", "对准最终房交互点", _proportional_turn(offset, gain)
    return side, "对准最终房交互点", _proportional_turn(offset, gain)


def hourglass_target(view: FrameView) -> tuple[int, int] | None:
    """Return the floating battle badge above the room's hourglass, if seen.

    A fight room shows 「与目标交互后开启战斗」 and no next-room prompt while
    the hourglass is still active.  The hourglass carries the common floating
    battle label (for example 精英战斗) directly above the glass.

    The door recognizer caps floating labels at 130 px wide because door
    badges stay small.  The hourglass badge is read from close range and
    grows: template 60 (F prompt visible) shows 「精英战斗」 at 135x44 px.
    That cap dropped the badge just before the interaction range, so the walk
    alternated between blind sweeps and short steps and never reached the
    prompt.  Read the same label names here with limits that cover the
    close-up size and pick the one nearest the screen centre line.
    """
    candidates: list[tuple[int, int]] = []
    for word in view.locate(DOOR_SEARCH, scale=view.door_scale):
        if not _battle_door_key(_door_key(word.text)):
            continue
        x, y = word.center
        if not (20 <= word.width <= HOURGLASS_LABEL_MAX_WIDTH
                and 10 <= word.height <= HOURGLASS_LABEL_MAX_HEIGHT):
            continue
        if not (400 <= x <= 1780
                and HOURGLASS_LABEL_Y_MIN <= word.y <= 440):
            continue
        candidates.append((x, y))
    if not candidates:
        return None
    return min(
        candidates,
        key=lambda point: (abs(point[0] - HOURGLASS_AIM_X), point[1]),
    )


def hourglass_turn(
    x: int, gain: float | None = None,
) -> tuple[str, str, int | None]:
    """Steer onto the hourglass badge, which floats above the glass."""
    offset = x - HOURGLASS_AIM_X
    if abs(offset) <= HOURGLASS_ALIGN_PX:
        return "w", "靠近沙漏", None
    side = "left" if offset < 0 else "right"
    if abs(offset) <= HOURGLASS_SMALL_PX:
        if abs(offset) <= HOURGLASS_FINE_PX:
            return side + "_fine", "转向对准沙漏", _proportional_turn(offset, gain)
        return side + "_small", "转向对准沙漏", _proportional_turn(offset, gain)
    return side, "转向对准沙漏", _proportional_turn(offset, gain)


def entry_action(
    view: FrameView, hit=None, *, level: str = "",
) -> HotelAction | None:
    """Return one entry/menu step towards the hotel registration page."""
    frame = view.frame
    if not view._valid():
        return None
    header = view.text(HEADER, scale=view.text_scale)
    if TRAINING_PANEL_TITLE in header:
        # F2 opens the book of tasks with its last selected category.  Switch
        # to the Hilbert Hotel category; the subtitle follows the selected tab.
        if HOTEL not in header:
            return HotelAction(
                "click", "选择希尔伯特旅馆页签", TRAINING_HOTEL_TAB_POINT,
            )
        # Only the hotel category shows the weekly-score card.  Wait for OCR to
        # confirm it instead of clicking the card slot during the tab animation.
        summary = view.text(TRAINING_HOTEL_SUMMARY, scale=view.text_scale)
        if "每周积分" not in summary:
            return None
        return HotelAction(
            "click", "打开希尔伯特旅馆", TRAINING_HOTEL_CARD_POINT,
        )
    if HOTEL in header:
        if registration_level(view) is not None:
            return None  # registration_action handles this page
        if any(name in header for name in HOTEL_LEVELS):
            return None  # registration_action handles this page
        if "每周报酬" not in view.text(WEEKLY_REWARD, scale=view.text_scale):
            return None
        target = level if level in HOTEL_LEVELS else None
        shown = view.text(HOTEL_LAYER_ENTRY, scale=view.text_scale)
        if shown in HOTEL_LEVELS and (target is None or shown == target):
            return HotelAction("click", f"选择{shown}", (1235, 981))
        # The lobby can show more than one level entry.  Read the wider row
        # before choosing: the current level alone is never assumed to be the
        # requested one.
        words = [
            word for word in view.locate(LEVEL_ENTRY_BOX, scale=view.door_scale)
            if word.text in HOTEL_LEVELS
        ]
        if target is not None:
            matches = [word for word in words if word.text == target]
        else:
            names = {word.text for word in words}
            matches = words if len(names) == 1 else []
        if matches:
            word = min(matches, key=lambda item: (item.y, item.x))
            return HotelAction("click", f"选择{word.text}", word.center)
        return None

    interaction = view.text(INTERACTION, scale=view.text_scale)
    key = view.text(INTERACTION_KEY, scale=view.text_scale)
    if interaction == HOTEL and key == "F":
        return HotelAction("press", "进入希尔伯特旅馆", key="f")
    if interaction == "开启战斗" and key == "F":
        return HotelAction(
            "stop", "看到开战交互但未确认房号与进度，已停止（不发送猜测输入）。",
        )

    if hit is not None and (
            hit("menu_anchor", 250, 255, 475, 355, threshold=.84)
            or (hit("hud_h", 310, 25, 365, 88, threshold=.84)
                and (hit("hud_tab", 1780, 1008, 1895, 1069, threshold=.84)
                     or hit("hud_j", 38, 134, 108, 220, threshold=.81)))
    ):
        return HotelAction(
            "press", "打开待办事项", key=key_for("training_panel"),
        )
    return None


def battle_result(view: FrameView) -> str | None:
    """Return the positive battle outcome shown on the centred result banner."""
    text = view.text(BATTLE_RESULT, scale=view.text_scale)
    if "战斗胜利" in text:
        return "victory"
    if "战斗失败" in text:
        return "defeat"
    if "住宿中止" in text:
        return "aborted"
    return None


def card_confirm_active(frame) -> bool:
    """Whether the card confirm button is gold (a card was selected).

    The grey confirm button has a dark red channel; selecting a card turns the
    whole button gold.  OCR often misses the small ``F`` keycap, so the button
    colour is the reliable signal for advancing from "select" to "confirm".
    """
    if not isinstance(frame, np.ndarray) or frame.ndim != 3:
        return False
    if frame.shape[0] < CARD_CONFIRM_GOLD[3] or frame.shape[1] < CARD_CONFIRM_GOLD[2]:
        return False
    l, t, r, b = CARD_CONFIRM_GOLD
    roi = frame[t:b, l:r, :3]
    if roi.size == 0:
        return False
    blue = float(roi[:, :, 0].mean())
    green = float(roi[:, :, 1].mean())
    red = float(roi[:, :, 2].mean())
    return red > 110.0 and green > 95.0 and red > blue * 1.15


def card_tooltip_action(view: FrameView) -> HotelAction | None:
    """Dismiss a keyword tooltip that hides the card confirm controls."""
    title = view.text(ROOM_TITLE, scale=view.text_scale)
    if title not in _CARD_TITLES:
        return None
    hint = view.text(CARD_TOOLTIP_HINT, scale=view.text_scale)
    if "空白处" not in hint or "关闭" not in hint:
        return None
    return HotelAction(
        "click", CARD_TOOLTIP_CLOSE_LABEL, CARD_TOOLTIP_BLANK_POINT,
    )


def card_action(view: FrameView) -> HotelAction | None:
    """Select the middle card with 2, or confirm a gold selection with F."""
    title = view.text(ROOM_TITLE, scale=view.text_scale)
    if title not in _CARD_TITLES:
        return None
    tooltip = card_tooltip_action(view)
    if tooltip is not None:
        return tooltip
    button = view.text(CARD_CONFIRM, scale=view.text_scale)
    if "确认" not in button:
        return None
    if card_confirm_active(view.frame):
        return HotelAction("press", f"{title}：确认所选卡牌", key="f")
    # Clicking the card face can land on a keyword tooltip inside the card and
    # stall the selection. The game accepts the number keys 1/2/3 for the
    # three cards; pressing 2 keeps the fixed middle-card policy and never
    # touches the card contents.
    return HotelAction("press", f"{title}：按2选择中间卡牌", key="2")


def reshape_page(view: FrameView) -> bool:
    """Whether the visible page is the catalyst-reshape confirmation."""
    return view.text(ROOM_TITLE, scale=view.text_scale) == RESHAPE_TITLE


def reshape_action(view: FrameView) -> HotelAction | None:
    """Confirm catalyst reshaping with F without picking a catalyst."""
    if not reshape_page(view):
        return None
    if "确认" not in view.text(CARD_CONFIRM, scale=view.text_scale):
        return None
    return HotelAction("press", RESHAPE_CONFIRM_LABEL, key="f")


def lodging_bonus_action(
    view: FrameView, reward: str = "decline",
) -> HotelAction | None:
    """Choose the configured final lodging reward, or decline it."""
    if view.text(MODAL_TITLE, scale=view.text_scale) != "住宿激励":
        return None
    if reward == "decline":
        if "放弃" not in view.text(MODAL_ABANDON, scale=view.text_scale):
            return None
        return HotelAction("click", "住宿激励：放弃（不消耗精力）", (615, 755))
    if reward == "single":
        if "单倍" not in view.text(MODAL_SINGLE, scale=view.text_scale):
            return None
        return HotelAction(
            "click", "住宿激励：单倍领取（消耗60精力）", MODAL_SINGLE_POINT,
        )
    if reward == "double":
        if "双倍" not in view.text(MODAL_DOUBLE, scale=view.text_scale):
            return None
        return HotelAction(
            "click", "住宿激励：双倍领取（消耗120精力）", MODAL_DOUBLE_POINT,
        )
    raise ValueError(f"住宿激励选项无效：{reward}")


def reward_popup_action(view: FrameView) -> HotelAction | None:
    """Close the generic obtained-reward popup by clicking a blank area."""
    title = view.text(REWARD_POPUP_TITLE, scale=view.text_scale)
    hint = view.text(REWARD_CLOSE_HINT, scale=view.text_scale)
    if "已获得" not in title:
        return None
    if "点击空白" not in hint or "关闭" not in hint:
        return None
    return HotelAction("click", "关闭已获得奖励弹窗", REWARD_BLANK_POINT)


def reward_card_action(view: FrameView) -> HotelAction | None:
    """Close the 「获得礼宾卡」 reward card screen by clicking a blank area.

    Unlike the card selection pages, this screen has no confirm key: it is a
    full-screen display of the obtained card with the 「点击空白处关闭」 hint
    below it.  The generic reward popup matcher cannot see it because its
    banner and hint sit in different bands, so it is matched separately.
    """
    title = view.text(REWARD_CARD_TITLE, scale=view.text_scale)
    if REWARD_CARD_TITLE_TEXT not in title:
        return None
    hint = view.text(REWARD_CARD_HINT, scale=view.text_scale)
    if "点击空白" not in hint or "关闭" not in hint:
        return None
    return HotelAction("click", REWARD_CARD_CLOSE_LABEL, REWARD_BLANK_POINT)


SETTLEMENT_REWARD_PRESS = "结算点：按F领取住宿激励"
SETTLEMENT_EXIT_PRESS = "退出点：按F退房离店"


def settlement_action(
    view: FrameView, stage: str = "reward",
) -> HotelAction | None:
    """Press F only on the central prompt at the current final-room point.

    The persistent left-hand hint is not sufficient: it is visible as soon as
    the boss dies, long before the player reaches either interaction point.
    The caller must confirm that the room is the cleared final room and pass
    the current stage so the reward point cannot trigger checkout (or the
    reverse).
    """
    if stage not in FINAL_TARGET_LABELS:
        raise ValueError(f"最终房结算阶段无效：{stage}")
    if view.text(MODAL_TITLE, scale=view.text_scale) == "住宿激励":
        return None
    interaction = view.text(SETTLEMENT_INTERACTION, scale=view.text_scale)
    if stage == "reward":
        if "领取" not in interaction and "住宿激励" not in interaction:
            return None
        return HotelAction("press", SETTLEMENT_REWARD_PRESS, key="f")
    if "退房离店" not in interaction:
        return None
    return HotelAction("press", SETTLEMENT_EXIT_PRESS, key="f")


def final_boss_action(view: FrameView) -> HotelAction | None:
    """Recognise the final room's boss interaction from its persistent hint.

    Unlike ordinary battle doors, the boss room recording never showed an
    ``F`` keycap or an ``开启战斗`` interaction label: only the room hint
    ``与目标交互后开启战斗`` was readable before the battle began.  Callers
    must already have confirmed that this is the final room.
    """
    hint = room_start_hint(view)
    if "与目标交互后开启战斗" not in hint:
        return None
    if "选择一扇门" in hint:
        return None
    return HotelAction("battle", "开始旅馆首领战斗", key="f")


def settlement_exit_action(view: FrameView) -> HotelAction | None:
    """Click only the exit button on the post-run settlement summary."""
    if view.text(SETTLEMENT_TITLE, scale=view.text_scale) != "退房离店":
        return None
    if "退出" not in view.text(SETTLEMENT_EXIT, scale=view.text_scale):
        return None
    return HotelAction("click", "结算页：退出（不重新挑战）", (793, 988))


def returned_home(view: FrameView) -> bool:
    """Positive evidence that the run ended and the hotel/lobby was re-entered."""
    if "重归白银城" in view.text(HOME_TRANSITION, scale=view.text_scale):
        return True
    if HOTEL in view.text(HEADER, scale=view.text_scale):
        return True
    return (
        view.text(MENU_EVENTS, scale=view.text_scale) == "城中大事"
        and view.text(MENU_ROAM, scale=view.text_scale) == "城中动向"
    )


def special_stop(view: FrameView) -> str | None:
    """Recognise pages that this task must not touch.

    These checks use the title regions observed in real captures.  Only exact
    titles stop the run; unknown or ambiguous wording waits for another frame
    or reaches the bounded no-action stop instead of guessing an action.
    """
    modal = view.text(MODAL_TITLE, scale=view.text_scale)
    if modal == "客房寻珍":
        return "遇到客房寻珍（终止结算确认）页面，未提交，已停止。"
    # 「战斗失败」 is no longer a stop page: the engine clicks 「终止并结算」
    # and retries the run.  「住宿中止」 remains an unhandled page.
    if view.text(SUMMARY_TITLE, scale=view.text_scale) == "住宿中止":
        return "识别到住宿中止页面，不视为通关，未退出或重新挑战，已停止。"
    return None
