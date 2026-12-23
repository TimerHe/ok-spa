"""Training catalogue and legacy fail-closed OCR readings.

The catalogue is shared by the task configuration and the automatic selection
flow in :mod:`src.training_flow`.  The older 1280x720 ``TrainingReader`` below
is kept for callers that still need the old page assertions, but the live
runner now uses the 1920x1080 flow calibrated from Xicheng-Z/ok-sp.
"""
from dataclasses import dataclass
import re

from src.daily_rewards_reader import RewardsReader, gray, number


# Game titles are both configuration values and OCR targets.  The order follows
# the F2 category tabs and the cards inside each tab (cross-checked with ok-sp's
# public dungeon catalogue).  Materials are not part of the card title.
TRAINING_GROUPS = {
    "日常筹备": ("实战锻炼", "动机分析", "资金筹集"),
    "潜质探索": ("燃烧实验", "凝结实验", "电激实验", "重力实验", "辐射实验",
                 "纯化实验", "腐化实验"),
    "行装整顿": ("狼王的狩猎", "督察的管制", "乱党的骚动", "滚石的炮火"),
    "手法积累": ("英雄的道路", "护卫的刚韧", "凶手的执意", "亡者的谕示",
                 "救星的援手", "证人的裁决"),
    "重案回顾": ("永恒与瞬息", "告别与焚毁"),
}
TRAINING_DUNGEONS = tuple(name for names in TRAINING_GROUPS.values() for name in names)
# All 22 cards, including the two weekly review dungeons.  The weekly ones open
# a separate party flow, cost 60 stamina per single claim and are recognised by
# OCR (see training_flow); the other 20 also have 16:9 card templates.
TRAINING_DUNGEON_OPTIONS = tuple(name for names in TRAINING_GROUPS.values() for name in names)


def training_group(name):
    """Return the F2 category containing ``name``; unknown names are rejected."""
    for group, names in TRAINING_GROUPS.items():
        if name in names:
            return group
    raise ValueError(f"Unknown training dungeon: {name}")


def training_unit(name):
    group = training_group(name)
    return 60 if group == "重案回顾" else 30


@dataclass(frozen=True)
class TrainingBill:
    available: int
    unit: int
    selected: int                  # 1 = one run, 2 = doubled reward


@dataclass(frozen=True)
class TrainingReceipt:
    points: int
    runs: int
    doubled: bool = False


@dataclass(frozen=True)
class TrainingDetail:
    name: str
    rank: int
    cost: int | None
    available: int | None


def parse_bill(available, rows, *, opt1, opt2, selected):
    """Validate OCR rows plus button/radio evidence; return None when unsure."""
    if available is None or not (0 <= available <= 240) or not opt1 or not opt2:
        return None
    if selected not in (1, 2):
        return None
    charges = {}
    for text, x, y in rows:
        match = re.fullmatch(r"消耗[^0-9]{0,3}(\d{2,3})获取(2倍)?奖励", number(text))
        if not match:
            continue
        slot = 2 if match[2] else 1
        if abs(y - (320 if slot == 1 else 408)) > 10 or slot in charges:
            return None
        charges[slot] = int(match[1])
    if charges.get(1) not in (30, 60) or charges.get(2) != charges.get(1) * 2:
        return None
    return TrainingBill(available, charges[1], selected)


class TrainingReader(RewardsReader):
    """Recognize training pages and read only what the claim needs."""

    def scene(self, img):
        state = super().scene(img)
        if state and state != "todo":
            return state
        g = gray(img)
        has = self.tpl.visible
        if has(g, "reward") and has(g, "collect"):
            return "claim"
        if has(g, "success") and has(g, "retry") and has(g, "exit"):
            return "result"
        if has(g, "todo", .70):
            if (has(g, "training", .73)
                    and has(g, "training_side", .63, (171, 216, 332, 350))):
                return "training"
        if has(g, "start", .78):
            return "detail"
        # A plain 待办事项 frame is not a training page.  This must be checked
        # after the nested list markers: the base reader otherwise returns
        # "todo" first and hides a confirmed training list.
        return "todo" if state == "todo" else ""

    def detail(self, img):
        """Read the opened dungeon name, difficulty, per-run cost and stamina."""
        if self.scene(img) != "detail":
            return None
        name = rank = None
        try:
            titles = self.words(img, 952, 56, 1192, 113, .75, 2)
        except RuntimeError:
            return None
        tiers = ("一阶", "二阶", "三阶", "四阶", "五阶", "六阶")
        for text, _, _ in titles:
            match = re.fullmatch(r"(.+?)[·•.・]?(" + "|".join(tiers) + r")", number(text))
            if match and match[1] in TRAINING_DUNGEONS:
                name, rank = match[1], tiers.index(match[2])
                break
        if name is None:
            return None
        cost = None
        try:
            rows = self.words(img, 1037, 603, 1175, 637, .75, 3)
        except RuntimeError:
            return None
        if len(rows) == 2:
            (label, x, y), (fee, u, t) = sorted(rows, key=lambda row: row[1])
            if (abs(x - 1094) <= 16 and abs(u - 1143) <= 12
                    and abs(y - 622) <= 6 and abs(t - y) <= 4
                    and number(label) in ("消耗", "消耗:") and fee in ("30", "60", "120")):
                cost = int(fee)
        else:
            for text, _, _ in rows:
                match = re.fullmatch(r"消耗:?[^0-9]?(30|60|120)", number(text))
                if match:
                    cost = int(match[1])
                    break
        return TrainingDetail(name, rank, cost, self.energy(img, "detail"))

    def category(self, img, group):
        """Return the visible category tab for ``group`` when its label is unique."""
        if self.scene(img) != "training" or group not in TRAINING_GROUPS:
            return None
        try:
            names = self.words(img, 158, 178, 360, 596, .73, 3)
        except RuntimeError:
            return None
        catalogue = {text for text, _, _ in names if text in TRAINING_GROUPS}
        hits = [(x, y) for text, x, y in names if text == group]
        return hits[0] if len(hits) == 1 and len(catalogue) >= 2 else None

    def destination(self, img, name):
        """Locate a named ordinary dungeon's 前往 link on the training list.

        OCR must see exactly one matching title/link pair.  A missed link, an
        ambiguous duplicate or a different page returns ``None``.
        """
        if self.scene(img) != "training" or name not in TRAINING_DUNGEON_OPTIONS:
            return None
        try:
            grid = self.words(img, 354, 188, 1119, 583, .73, 2)
            cards = self.words(img, 354, 188, 1113, 236, .73, 3)
            buttons = self.words(img, 354, 526, 1113, 578, .75, 3)
        except RuntimeError:
            return None
        for text, x, y in grid:
            if text == name:
                links = [(u, t) for label, u, t in grid
                         if label == "前往" and abs(u - x) < 54 and 69 < t - y < 109]
                if len(links) == 1:
                    return links[0]
        for text, x, y in cards:
            if text == name:
                links = [(u, t) for label, u, t in buttons
                         if label == "前往" and abs(u - x) < 84]
                if len(links) == 1:
                    return links[0]
        for text, x, y in grid:
            if text == name and x < 720:
                links = [(u, t) for label, u, t in grid
                         if label == "前往" and u > 840 and abs(t - y) < 21]
                if len(links) == 1:
                    return links[0]
        return None

    def energy(self, img, area="claim"):
        rect = {"claim": (1125, 20, 1220, 55), "detail": (1056, 26, 1185, 56),
                "training": (1005, 24, 1154, 56)}[area]
        try:
            rows = self.words(img, *rect, .76, 3)
        except RuntimeError:
            return None
        for text, _, _ in rows:
            match = re.fullmatch(r"(\d{1,3})/240\+?", number(text))
            if match and int(match[1]) <= 240:
                return int(match[1])
        return None

    def bill(self, img):
        if self.scene(img) != "claim":
            return None
        g = gray(img)
        available = self.energy(img)
        try:
            rows = self.words(img, 446, 293, 697, 442, .73, 3)
        except RuntimeError:
            return None
        opt1 = self.tpl.visible(g, "opt1", .76)
        opt2 = self.tpl.visible(g, "opt2", .76)
        radios = [slot for slot, y in ((1, 319), (2, 408))
                  if self.tpl.locate(g, "radio", (856, y - 18, 898, y + 19), .88)]
        selected = radios[0] if len(radios) == 1 else None
        return parse_bill(available, rows, opt1=opt1, opt2=opt2, selected=selected)

    def receipt(self, img):
        if self.scene(img) != "result":
            return None
        g = gray(img)
        doubled = self.tpl.visible(g, "x2", .72, (300, 256, 972, 504))
        try:
            rows = self.words(img, 286, 551, 940, 698, .75, 2.5)
        except RuntimeError:
            return None
        retry = any(text == "再来一次" and 776 <= x <= 845 and 648 <= y <= 670
                    for text, x, y in rows)
        if not retry:
            return None
        amounts = [int(match[1]) for text, x, y in rows
                   if 777 <= x <= 844 and 614 <= y <= 635
                   and (match := re.fullmatch(r"消耗:?(30|60|120)", number(text)))]
        if len(amounts) != 1:
            return None
        # A doubled claim is one completed battle/run; the x2 badge only
        # changes its price and rewards, never the run count.
        return TrainingReceipt(amounts[0], 1, doubled)
