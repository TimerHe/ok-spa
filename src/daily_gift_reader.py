"""Observations in the daily runner's normalized 1280 × 720 client."""
from dataclasses import dataclass
import re

import cv2
import numpy as np

from src.daily_rewards_reader import RewardsReader
from src.gift_plan import BLUE, CATALOG, Counts, quality


@dataclass(frozen=True)
class Slot:
    x: int
    tier: str
    heart: bool


# The partner row on the 侧写 page: eight round avatars, one per partner.
AVATAR_ROW = tuple((326 + 80 * index, 40) for index in range(8))
_AVATAR_Y, _AVATAR_X = np.mgrid[0:120, 0:1280]
_AVATAR_RINGS = tuple(
    ((_AVATAR_X - x) ** 2 + (_AVATAR_Y - y) ** 2 >= 24 * 24)
    & ((_AVATAR_X - x) ** 2 + (_AVATAR_Y - y) ** 2 <= 31 * 31)
    for x, y in AVATAR_ROW)


def _selected_slot(frame):
    """The partner on show wears the ornate ring; the others wear plain ones."""
    light = cv2.cvtColor(np.ascontiguousarray(frame[:120]), cv2.COLOR_BGR2HSV)[:, :, 2]
    scores = [float((light[ring] > 170).mean()) for ring in _AVATAR_RINGS]
    best = max(scores)
    slot = scores.index(best)
    runner_up = max(scores[:slot] + scores[slot + 1:])
    return slot + 1 if best >= .2 and best - runner_up >= .08 else 0


def slots(frame):
    """Use the bright rarity underline, not the item's artwork or dimmed tiles."""
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    result = []
    for i in range(18):
        x = round((110 + 95 * i) / 1.5)
        stripe = hsv[618:620, x-20:x+20]
        hue, sat, light = cv2.split(stripe)
        if np.median(light) < 155:
            break
        tiers = [(low <= hue) & (hue <= high) & (sat >= 65) & (light >= 185)
                 for low, high in ((95, 119), (125, 145), (16, 28))]
        matches = [name for name, mask in zip((BLUE, "purple", "gold"), tiers)
                   if mask.mean() >= .78]
        if not matches:
            return None
        h, s, v = cv2.split(hsv[575:587, x-16:x-3])
        heart = ((h <= 4) | (h >= 176)) & (s >= 105) & (s <= 180) & (v >= 225)
        result.append(Slot(x, matches[0], bool(heart.mean() > .52)))
    return tuple(result)


@dataclass(frozen=True)
class Page:
    kind: str
    name: str = ""
    level: int = 0
    counts: Counts | None = None
    tiles: tuple = ()
    button: tuple = ()
    item: str = ""
    price: int = 0
    balance: int = 0
    stock: int = 0
    selected_x: int = 0


def _one(values):
    return values[0] if len(values) == 1 else None


class Words:
    def __init__(self, words):
        self.words = words

    def point(self, label, x=640, y=360, dx=640, dy=360):
        return _one([(cx, cy) for text, cx, cy in self.words if text == label
                     and abs(cx - x) <= dx and abs(cy - y) <= dy])

    def match(self, pattern, x=640, y=360, dx=640, dy=360):
        return _one([m.group(1) for text, cx, cy in self.words
                     if abs(cx - x) <= dx and abs(cy - y) <= dy
                     and (m := re.fullmatch(pattern, text))])

    def number(self, label):
        text = self.match(label + r":?([0-9]{1,8})")
        return int(text) if text is not None else None


class GiftReader(RewardsReader):
    PROFILE_STRICT_THRESHOLD = .86
    PROFILE_SOFT_THRESHOLD = .72
    PROFILE_LEVEL_SOFT_THRESHOLD = .84

    def read(self, frame):
        words = Words(self.words(frame, 0, 0, 1280, 720,
                                 threshold=self.PROFILE_STRICT_THRESHOLD))
        at = words.point
        if at("提示", 640, 276, 65, 22):
            name = words.match(r"是否返回事务所,向(.+)赠送礼物\?", 640, 352, 75, 24)
            confirm = at("确认", 754, 426, 70, 22)
            if name and confirm and at("取消", 525, 426, 70, 22):
                return Page("office", name, button=confirm)
            return None
        if at("同谋", 757, 400, 30, 23) and at("银河商港", 979, 399, 42, 23):
            return Page("menu")
        if self._locked(words):
            return Page("locked")
        profile = self._profile(frame, words)
        if profile is None:
            # A rotating character or a UI transition can blur the profile
            # labels just after the click. Re-read with a softer floor before
            # giving up; every other page keeps the strict threshold.
            soft = Words(self.words(frame, 0, 0, 1280, 720,
                                    threshold=self.PROFILE_SOFT_THRESHOLD))
            profile = self._profile(frame, soft, soft=True)
        if profile is not None:
            return profile
        if at("互动", 720, 350, 50, 18) and at("对话", 720, 401, 50, 20):
            return Page("talk", button=(720, 401))
        if at("默契等级", 1190, 110, 42, 15):
            name = words.match(r"([\u4e00-\u9fff·]{1,12})", 1060, 153, 85, 16)
            level = self._level(frame, (1140, 119, 1250, 185))
            if not name or level is None:
                return None
            if (at("赠送礼物", 995, 375, 55, 20) and at("更换访客", 980, 423, 60, 20)
                    and at("离开", 970, 475, 50, 20)):
                return Page("visitor", name, level)
            if at("赠送礼物", 106, 43, 52, 22) and at(name + "今日可接受", 1185, 481, 65, 14):
                return self._bag(frame, words, name, level)
            return None
        if at("内幕交换"):
            return self._shop(words)
        if at("银河商港"):
            return Page("shop")
        return None

    @staticmethod
    def _locked(words):
        """A locked partner shows a banner where the profile stats would be."""
        return any(abs(cx - 281) <= 230 and abs(cy - 332) <= 34
                   and "尚未解锁" in text for text, cx, cy in words.words)

    def locked_detail(self, frame):
        """Describe a locked partner by its avatar slot and unlock hint.

        The name in the top-left banner is blurred on this page, so the
        record kept for the user is the highlighted avatar slot plus the
        unlock hint the game prints under the banner.
        """
        if frame.shape[:2] != (720, 1280):
            return ""
        hint = _one([text for text, cx, cy in
                     self.words(frame, 60, 358, 520, 402,
                                threshold=self.PROFILE_STRICT_THRESHOLD)
                     if "解锁" in text])
        slot = _selected_slot(frame)
        return "，".join(filter(None, [f"第 {slot} 位" if slot else "", hint]))

    def _profile(self, frame, words, soft=False):
        """Recognise the partner profile without relying on the corner label.

        ``侧写`` sits under the top-left banner in failure screenshots and can
        be missed while the character model animates; ``默契等级`` beside the
        large level digit plus the repeated name is unique to this page.
        """
        at = words.point
        if not at("默契等级", 454, 182, 55, 22):
            return None
        # Read the large name in the portrait panel first (the one the user
        # sees next to the arrow). Cross-check the small header name when it
        # is readable; a hidden/blurred header must not reject the profile.
        name = words.match(r"([\u4e00-\u9fff·]{1,12})", 270, 216, 95, 22)
        if not name:
            return None
        header = words.match(r"([\u4e00-\u9fff·]{1,12})", 125, 52, 80, 12)
        if header and header != name:
            return None
        threshold = (.92 if not soft else self.PROFILE_LEVEL_SOFT_THRESHOLD)
        level = self._level(frame, (410, 194, 501, 278), threshold=threshold)
        if level is None or (level < 10 and not at("赠礼", 562, 162, 45, 22)):
            return None
        return Page("profile", name, level)

    def _level(self, frame, region, threshold=.92):
        digit = _one(self.words(frame, *region, scale=3, threshold=threshold))
        if digit and re.fullmatch(r"[1-9]|10", digit[0]):
            return int(digit[0])
        return None

    def _bag(self, frame, words, name, level):
        left = words.match(r"([0-3])/3(?:\(\+0\))?", 1200, 507, 60, 13)
        shared = words.match(r"今日可赠送:([0-9]|1[0-2])", 1190, 537, 65, 13)
        if left is None or shared is None:
            return None
        counts = Counts(int(left), int(shared))
        # Check all four arms of the gold X. The animation also has an X but
        # does not have either quota; never classify it as a closable bag.
        icon = cv2.cvtColor(frame[25:57, 1215:1247], cv2.COLOR_BGR2HSV)
        gold = cv2.inRange(icon, (14, 45, 143), (33, 180, 255))
        if not all(.08 <= quadrant.mean() / 255 <= .32
                   for half in np.vsplit(gold, 2) for quadrant in np.hsplit(half, 2)):
            return None
        tiles = slots(frame)
        if not counts.left or not counts.shared:
            return Page("bag", name, level, counts)
        if tiles is None:
            return None
        # A selected stack shows a round white minus badge in the top right.
        marked = [tile.x for tile in tiles
                  if (frame[567:588, tile.x+10:tile.x+29].min(axis=2) > 230).mean() > .55]
        send = words.point("赠送", 1168, 659, 62, 18)
        clear = words.point("清空选择", 991, 658, 64, 18)
        if words.point("请选择要赠送的礼物", 1178, 664, 74, 25):
            if not marked and not send and not clear:
                return Page("bag", name, level, counts, tiles)
            return None
        x = _one(marked)
        if not send or not clear or not x:
            return None
        amount = _one(self.words(frame, x-31, 596, x+27, 620, threshold=.92, scale=4))
        if not amount or not re.fullmatch(r"1/[1-9][0-9]*", amount[0]):
            return None
        item = words.match(r"《?([\u4e00-\u9fff()·]{2,16})》?", 220, 446, 100, 13)
        if item:
            return Page("selected", name, level, counts, tiles, send, item, selected_x=x)
        return None

    @staticmethod
    def _shop(words):
        tab = words.point("内幕交换")
        if not tab:
            return None
        items = tuple((text, (x, y)) for text, x, y in words.words if text in CATALOG)
        if items and not words.point("购买") and len(dict(items)) == len(items):
            return Page("listing", tiles=items)
        if words.point("银河商港") and not words.point("购买"):
            return Page("exchange", button=tab)
        item = _one([text for text, _ in items])
        price = words.number("单价")
        coins = words.number("古董币")
        stock = words.number("已拥有")
        button = words.point("购买")
        if not item or None in (price, coins, stock, button):
            return None
        color = "金色" if quality(item) == "gold" else "紫色"
        other = "紫色" if color == "金色" else "金色"
        if (words.number("数量") != 1 or not words.point(color) or words.point(other)
                or words.number("合计") != price):
            return None
        return Page("offer", button=button, item=item, price=price, balance=coins, stock=stock)
