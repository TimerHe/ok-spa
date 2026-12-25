"""Automatic training selection and reward flow.

Every action is gated by a freshly recognised frame: the selected category,
dungeon title, price, difficulty row, reward radio and receipt page are all
verified before the next click.  Unknown or conflicting screens stop input.

The flow is synchronous business page recognition called by a runner inside
one ok-script one-time task; it is not a task scheduler.  See
``docs/development.md#training-queue-boundary`` for the verified boundary.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
import re
from time import monotonic
import unicodedata

import cv2
import numpy as np

from src.activity_nav import (
    MultipleMatchesError,
    NavigationError,
    load_templates,
    make_hit,
    walk_hold_seconds,
)
from src.camera_control import (
    TURN_STEPS as _TURN_STEPS,
    turn_anchor_x as _turn_anchor_x,
    turn_view,
)
from src.combat_input import (
    combat_input,
    mouse_hold_state,
    send_lock_click,
    supports_mouse_hold_state,
)
from src.compat.ok_script.navigation import (
    hold_navigation_key,
    uses_foreground_navigation,
)
from src.daily_rewards import RewardsError
from src.foreground_click import click_training_point
from src.frame_geometry import (
    attach_geometry,
    geometry_of,
    FrameGeometryError,
    client_area,
    resize_reference,
)
from src.input_guard import is_background_interaction, is_foreground_interaction
from src.held_inputs import register_pause_listener
from src import keybindings
from src.task_control import task_stopped
from src.training_combat import (
    _WEEKLY_OBJECTIVE_SCORE,
    AttackHold,
    CombatPolicy,
    combat_state,
)
from src.training_options import GOAL_MATERIALS
from src.training_reader import TRAINING_DUNGEON_OPTIONS, TRAINING_GROUPS


EXERCISE = "实战锻炼"
_RATIO = re.compile(r"(\d{1,4})/(\d{1,4})")
_MAP_TEMPLATES = {
    EXERCISE: "map",
    "燃烧实验": "flame_map",
    "重力实验": "gravity_map",
    "狼王的狩猎": "wolf_map",
    "乱党的骚动": "riot_map",
}
_TABS = {
    "日常筹备": ("prep_entry", 424),
    "潜质探索": ("potential", 520),
    "行装整顿": ("gear", 618),
    "手法积累": ("catalog_method", 716),
}
# 重案回顾（周本）：左侧页签用 OCR 定位，详情页与普通副本同栅格但整体低
# 31 像素（录屏 1920x1080 标定），并有独立的「本周可收取奖励次数」读数。
_WEEKLY_CATEGORY = "重案回顾"
_WEEKLY_DUNGEONS = TRAINING_GROUPS[_WEEKLY_CATEGORY]
_WEEKLY_LEVEL_OFFSET = 31
_WEEKLY_TAB_POINT = (350, 775)
_WEEKLY_ATTEMPTS = re.compile(r"本周可收取奖励次数:?(\d+)/(\d+)")
# The title and the four category labels are drawn over the blurred training
# backdrop.  On a real 2560x1440 WGC frame (and its 1280x720..2304x1296
# rescales) the title scored 0.882-0.898 and the unselected tabs 0.756-0.836,
# while unrelated 16:9 screens stayed below 0.43.  The old .90/.86 cutoffs
# therefore rejected the selected 培养目标 overview before its category tab
# could be opened.  Keep separate margins here; the selected marker (.82),
# target card, and every post-click check remain strict.
_HEADING_SCORE = .86
_TAB_SCORE = .73
# On a real 1600x900 WGC frame normalized to 1920x1080, the unselected
# 「历练」 tab inside the F2 to-do panel scored 0.879 while the selected
# 「城中漫游」 tab and the bottom-left foot glyph scored 0.922 and 0.983.
# Unrelated screens stay below 0.34, and the brightness checks below still
# have to pass, so .85 keeps a wide margin without accepting a wrong tab.
_NAV_TAB_SCORE = .85
# Camera deltas live in camera_control and are re-exported above for callers
# and tests that calibrate the training reward search.
_TURNS = {"reward_" + name: name
          for name in ("left", "right", "left_small", "right_small")}
_REWARD_WALK_STEPS = 18
# A full in-place search is bounded so a missed marker/prompt stops with a
# clear reason instead of rotating forever.  Steering turns have their own
# generous cap to contain a pathological feedback loop.
_REWARD_SEARCH_TURNS = 120
_REWARD_TURN_LIMIT = 180
# After a forward step the guidance crest may vanish a frame or two before the
# F prompt is drawn.  Poll in place for this long before resuming the search;
# never send another W while the marker is missing.
_REWARD_PROMPT_WAIT = .8
# Only walk while the reward crest is tightly centred.  A wider tolerance
# walked diagonally past the interaction point and never produced the F prompt.
_REWARD_ALIGN_PX = 64
# 战后「历练完成」画面到「F 领取奖励」提示：录屏标定约 8 秒，期间画面没有
# 移动或转视角。先原地等待这个领奖点；超时后原地向右转动视角继续寻找，
# 每转一次都留出提示绘制的时间，总次数有上限，绝不前进或点击。
_FINISHED_PROMPT_WAIT = 12.0
_FINISHED_TURN_WAIT = 2.5
_FINISHED_SEARCH_TURNS = 11
# 重案回顾战后「历练完成」画面上的奖励光点：由模板 57 的奖励点标注裁剪
# （1920x1080 上的 (841,305)-(1000,400)，159x95）。 光点越远越小，走近则
# 变大，所以在固定 ROI 里做多尺度匹配；只在识别出「历练完成」后使用。
_WEEKLY_POINT_TEMPLATE = "training_weekly_point"
_WEEKLY_POINT_ROI = (288, 151, 1632, 972)
_WEEKLY_POINT_SCALES = (.40, .48, .55, .62, .72, .85, .95, 1.0, 1.1, 1.25)
_WEEKLY_POINT_SCORE = .81
_LEVEL_TEMPLATES = (
    "training_level_selected",
    "training_level_row",
    "training_level_lock",
    "training_level_tier",
    "training_level_edge",
    "training_level_lock_selected",
    "training_level_tier_inverse",
)
_APPROACH_STEPS = 42
# 「跟随培养目标刷取」 reads the training-goal overview (templates 38/39).  Its
# right-hand resource panel lists a material header followed by task cards.
# Stamina-consuming cards draw a narrow stamina icon plus digits in the cost
# column; free tasks draw one wide, number-less icon.  The panel bounds exclude
# the left tab column (which repeats 手法钻研材料 as a tab subtitle) and the
# page hint above the list.  Coordinates are on the 1920x1080 reference.
_GOAL_TAB = (349, 326)
_GOAL_POINT = (930, 600)
_GOAL_PANEL = (520, 334, 1640, 872)
_GOAL_SCROLL_UP = 12
_GOAL_SCROLL_LIMIT = 24
# One wheel notch moves the overview list only a little, and each OCR round
# costs far more than the wheel event itself.  After the first notch the scan
# measures how far the list really moved and scrolls several notches per round,
# capped so two consecutive frames still overlap well beyond the read window.
_GOAL_SCROLL_SAFE = 300
_GOAL_SCROLL_MAX = 8
_GOAL_ACTION = "前往"
_GOAL_OTHER = ("更换培养目标", "前往")
# Card titles are left-aligned at x≈600 and even the longest free-task title
# ends before x≈900.  The translucent panel lets resource/currency counters
# show through further right (x≈1080-1300, e.g. ``1798450``/``409`` on
# templates 38/39); OCR occasionally reads such a fragment as a letter.  Only
# words inside the title column may become part of a card title.
_GOAL_TITLE_RIGHT = 960
_STAMINA_THRESHOLD = 130


class TrainingSkip(RuntimeError):
    """The screen is safe to leave but the selected target is not payable."""


class TrainingTargetUnavailable(TrainingSkip):
    """The selected dungeon has no direct travel button on its detail page.

    This is raised before any stamina is spent or any battle starts.  Callers
    may close the detail page with the Back key and continue with the next queue entry;
    other ``TrainingSkip`` cases still stop the run.
    """


class TrainingExhausted(TrainingSkip):
    """重案回顾本周可收取奖励次数已经用尽，未进入或领奖。"""


@dataclass(frozen=True)
class Scene:
    page: str = "unknown"
    point: tuple | None = None
    energy: int | None = None
    level: int | None = None
    alternate: tuple | None = None
    double_badge: bool = False
    # Steering measurement only; it must not make a stable page look new when
    # template detection jitters by a pixel between frames.
    reward_dx: int | None = field(default=None, compare=False)
    # Diagnostic only: the wide side crest was visible, but neither the forward
    # crest templates nor the distance readout confirmed a reachable reward.
    reward_crest: bool = field(default=False, compare=False)
    # Secondary action on the result page.  Its template position can jitter,
    # and the exit button remains the primary point for leaving the dungeon.
    retry: tuple | None = field(default=None, compare=False)
    # 重案回顾详情页的本周可收取奖励次数剩余值（如 2/3 读作 2）。
    attempts: int | None = None
    # Same-frame OCR fallback only. Never carry this count between observations.
    exercise_count: int | None = field(default=None, compare=False)


@dataclass
class _ApproachState:
    """Mutable counters shared by the split approach actions."""

    routes: set[str]
    reward: bool
    moves: int = 0
    walk_moves: int = 0
    scan_turns: int = 0
    turns_made: int = 0
    last_side: str | None = None
    turn_level: int = 0
    last_action: str | None = None
    steps: int = 0
    walk_streak: int = 0


@dataclass(frozen=True)
class _Word:
    text: str
    x: float
    y: float


def normalize_frame(frame):
    """Return a 1920x1080 BGR frame for the calibrated training templates."""
    try:
        client = client_area(frame)
    except FrameGeometryError as error:
        if error.reason == "aspect":
            raise RuntimeError(
                "请将游戏客户区设为 16:9（历练按 1920×1080 标定），已停止"
            ) from None
        raise RuntimeError("未捕获到游戏画面，已停止") from None
    geometry = geometry_of(client)
    frame = resize_reference(client, interpolation=cv2.INTER_LINEAR)
    if frame.ndim == 2:
        frame = cv2.cvtColor(frame, cv2.COLOR_GRAY2BGR)
    return attach_geometry(np.ascontiguousarray(frame[:, :, :3]), geometry)


def _ratio(text):
    match = _RATIO.fullmatch(text)
    if match:
        number, total = map(int, match.groups())
        if total and 0 <= number <= total:
            return number, total
    return None


def _read(task, frame, region):
    """OCR one 1920x1080 region, returning normalised coordinates like the reference."""
    x, y, right, bottom = region
    crop = cv2.resize(frame[y:bottom, x:right, :3], None, fx=3, fy=3)
    try:
        boxes = task.ocr(frame=np.ascontiguousarray(crop), threshold=.80,
                         log=False, screenshot=False) or ()
    except TypeError:
        boxes = task.ocr(frame=np.ascontiguousarray(crop), threshold=.80) or ()
    words = []
    for box in boxes:
        raw = getattr(box, "name", None) or getattr(box, "text", "") or ""
        text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(raw)))
        if not text:
            continue
        words.append(_Word(
            text,
            (x + (box.x + box.width / 2) / 3) / 1920,
            (y + (box.y + box.height / 2) / 3) / 1080,
        ))
    return words


def _energy(words):
    right = [word for word in words if word.x > .74 and word.y < .14]
    labels = [word for word in right if word.text.startswith("精力")]
    if labels:
        if len(labels) != 1:
            return None
        anchor = labels[0]
        rest = anchor.text[len("精力"):].lstrip(":").rstrip("+")
        nearby = [word.text.rstrip("+") for word in right
                  if anchor.x < word.x < anchor.x + .22 and abs(word.y - anchor.y) < .025
                  and _ratio(word.text.rstrip("+")) is not None]
        if rest:
            value = _ratio(rest) if not nearby else None
        else:
            value = _ratio(nearby[0]) if len(nearby) == 1 else None
    else:
        readings = [value for word in right
                    if (value := _ratio(word.text.rstrip("+"))) is not None]
        value = readings[0] if len(readings) == 1 else None
    return value[0] if value and value[1] == 240 else None


def _balance(task, frame, x):
    return _energy(_read(task, frame, (x, 34, x + 99, 83)))


def _category(target):
    return next((group for group, names in TRAINING_GROUPS.items() if target in names), None)


def _indirect(hit):
    return bool(
        (hit("training_notice", 878, 360, 1046, 476, .86)
         and hit("training_indirect", 655, 463, 1265, 591, .86))
        or (hit("training_track", 1664, 940, 1842, 1032, .85)
            and hit("training_nearby", 1396, 940, 1595, 1032, .85))
    )


def _direct(frame, hit):
    if _indirect(hit):
        return None
    button = hit("training_travel", 1490, 932, 1793, 1035, .84)
    if (button and hit("training_direct_left", 1385, 943, 1496, 1040, .78)
            and hit("training_direct_right", 1755, 942, 1888, 1040, .78)
            and (frame[975:1000, 1460:1540, :3].min(axis=2) > 153).mean() > .80):
        return button
    return None


def _list_target(frame, hit, target):
    group = _category(target)
    if group not in _TABS or frame is None or frame.shape[:2] != (1080, 1920):
        return None

    def find(key, x, y, right, bottom, threshold=.86):
        return hit("training_" + key, x, y, right, bottom, threshold)

    if (not find("heading", 560, 182, 784, 290, _HEADING_SCORE)
            or find("notice", 878, 360, 1046, 476)):
        return None
    tab_key, base_y = _TABS[group]
    tab = find(tab_key, 267, base_y - 70, 462, base_y + 37, _TAB_SCORE)
    active = find("catalog_active", 244, 280, 303, 830, .82)
    if not tab or not active:
        return None
    if abs(tab[1] - active[1] - 10) > 9:
        if target == EXERCISE and find("target", 510, 276, 805, 382):
            if find("exercise", 548, 590, 780, 694):
                point = find("route", 1455, 587, 1610, 722, .83)
                if point:
                    return "list", point
        return "prep", tab

    names = TRAINING_GROUPS[group]
    index = names.index(target)
    if group == "行装整顿":
        x = 673 + 283 * index
        keys = ("wolf", "catalog_inspector", "riot", "catalog_stone")
        if (find(keys[index], x - 148, 284, x + 19, 365)
                and find("catalog_gear_price", x + 65, 293, x + 137, 367)):
            point = find("gear_go", x - 62, 790, x + 64, 880, .83)
            if point:
                return "list", point
        return None

    x = 871 + 379 * (index % 3)
    title_keys = {
        "日常筹备": ("book", "catalog_analysis", "catalog_money"),
        "潜质探索": ("flame", "catalog_ice", "catalog_electric", "gravity",
                     "catalog_radiation", "catalog_pure", "catalog_decay"),
        "手法积累": ("catalog_hero", "catalog_guard", "catalog_killer",
                     "catalog_oracle", "catalog_savior", "catalog_witness"),
    }
    title = find(title_keys[group][index], x - 141, 287, x + 51, 785, .85)
    if not title:
        return None
    button_y = title[1] + 135
    if target == "腐化实验" and 804 < button_y < 904:
        return "scroll", (1160, 672)
    if not 360 <= button_y <= 804:
        return None
    point = find("go" if group == "日常筹备" else "potential_go",
                 x - 52, button_y - 29, x + 53, button_y + 29, .83)
    price = find("catalog_price", x - 133, button_y - 27, x - 53, button_y + 27)
    if (point and price and abs(point[1] - price[1]) <= 6
            and 80 <= point[0] - price[0] <= 104
            and (frame[point[1] - 9:point[1] + 9, x - 50:x - 28, :3].min(axis=2) > 155).mean() > .75):
        return "list", point
    return None


def _locked_detail(frame, hit):
    if not (hit("training_return_enemy", 1415, 306, 1614, 405, .86)
            and hit("training_return_preview", 1415, 779, 1607, 860, .86)):
        return False
    b, g, r = frame[947:1025, 1439:1884, :3].astype("int16").transpose(2, 0, 1)
    return ((r > 148) & (r - g > 78) & (r - b > 75)).sum() >= 120


def _weekly_balance(task, frame):
    """重案回顾详情页的精力读数：比普通详情页更靠右（x ≈ 1626-1750）。"""
    return _energy(_read(task, frame, (1620, 34, 1760, 83)))


def _weekly_attempts(task, frame):
    """读取「本周可收取奖励次数：n/3」的剩余次数 n，读不到返回 None。"""
    text = "".join(word.text for word in _read(task, frame, (10, 92, 300, 145)))
    match = _WEEKLY_ATTEMPTS.search(text)
    if not match or match[2] != "3":
        return None
    number = int(match[1])
    return number if 0 <= number <= 3 else None


def _weekly_tab(task, frame):
    """重案回顾页签：未选中(约 351,812)与选中(约 350,774)的 OCR 中心都接受。"""
    for word in _read(task, frame, (285, 735, 470, 845)):
        if word.text != _WEEKLY_CATEGORY:
            continue
        x, y = word.x * 1920, word.y * 1080
        if abs(x - _WEEKLY_TAB_POINT[0]) <= 30 and 755 <= y <= 840:
            return round(x), round(y)
    return None


def _weekly_list_target(frame, task, hit, target):
    """重案回顾的碎片页：未选中页签时返回跳转点，选中时返回目标卡片的前往按钮。"""
    if (target not in _WEEKLY_DUNGEONS or frame is None
            or frame.shape[:2] != (1080, 1920)):
        return None
    if (not hit("training_heading", 560, 182, 784, 290, _HEADING_SCORE)
            or hit("training_notice", 878, 360, 1046, 476)):
        return None
    active = hit("training_catalog_active", 244, 280, 303, 830, .82)
    tab = _weekly_tab(task, frame)
    if not active or tab is None:
        return None
    if abs(tab[1] - active[1] - 10) > 9:
        return "prep", tab
    titles = [word for word in _read(task, frame, (500, 290, 1100, 360))
              if word.text in _WEEKLY_DUNGEONS]
    links = [word for word in _read(task, frame, (560, 800, 1080, 880))
             if word.text == "前往"]
    if len(titles) != 2 or sum(word.text == target for word in titles) != 1 or len(links) != 2:
        return None
    title = next(word for word in titles if word.text == target)
    matches = [word for word in links
               if abs(word.x - title.x) * 1920 <= 90 and 790 <= word.y * 1080 <= 880]
    if len(matches) != 1:
        return None
    link = matches[0]
    return "list", (round(link.x * 1920), round(link.y * 1080))


def _weekly_party(task, frame):
    """搭档编队页（重案回顾入场后）：左上标题「搭档」+ 右下「开始战斗」。"""
    if not any(word.text == "搭档" for word in _read(task, frame, (70, 30, 210, 100))):
        return None
    for word in _read(task, frame, (1600, 950, 1820, 1030)):
        if "开" in word.text and "战" in word.text:
            return round(word.x * 1920), round(word.y * 1080)
    return None


def _weekly_confirm(task, frame):
    """重案回顾结算页的「确认」按钮（无再来一次按钮）。"""
    for word in _read(task, frame, (880, 940, 1050, 1040)):
        if word.text == "确认":
            return round(word.x * 1920), round(word.y * 1080)
    return None


def _level_point(level, offset=0):
    if type(level) is not int or not 1 <= level <= 6:
        raise ValueError("历练难度必须为一阶至六阶")
    return 210, 145 + 81 * (level - 1) + offset


def _read_level_row(frame, hit, y):
    def mark(name, left, right, margin, threshold):
        return hit("training_level_" + name, left, y - margin, right, y + margin, threshold)

    tier = mark("tier", 184, 271, 22, .80)
    inverse = not tier and mark("tier_inverse", 184, 271, 22, .87)
    if not (tier or inverse) or abs((tier or inverse)[1] - y) > 5:
        return None
    selected = mark("selected", 12, 68, 36, .86)
    row = mark("row", 21, 64, 36, .87)
    if not selected and not row:
        edge = mark("edge", 12, 52, 36, .88)
        flower = frame[y - 19:y + 20, 44:98, :3].min(axis=2)
        if (not edge or abs(edge[0] - 30) > 3 or (flower > 99).mean() < .72
                or (flower > 231).mean() > .08 or (flower < 45).mean() > .22):
            return None
        selected = edge
    if bool(row) == bool(selected) or abs((row or selected)[1] - y) > 4:
        return None
    lock = mark("lock", 306, 355, 24, .86)
    name = frame[y - 15:y + 14, 102:181, :3].min(axis=2)
    roman = frame[y - 18:y + 18, 52:76, :3].min(axis=2)
    fill = frame[y - 15:y + 19, 263:296, :3].min(axis=2)
    badge = frame[y - 12:y + 17, 317:342, :3].min(axis=2)
    if selected:
        if lock or (fill > 132).mean() < .95:
            return None
        locked_selection = mark("lock_selected", 306, 355, 24, .90)
        if inverse:
            if (not locked_selection or abs(locked_selection[1] - y) > 5
                    or (badge < 112).sum() < 190 or (badge > 172).sum() < 220
                    or (name < 139).sum() < 135 or (roman < 122).sum() < 32):
                return None
            return "selected_locked"
        if (locked_selection or (badge > 128).mean() < .9
                or (name > 193).sum() < 75 or (roman < 92).sum() < 20):
            return None
        return "selected"
    if inverse or not 8 <= fill.mean() <= 42:
        return None
    if lock:
        if (abs(lock[1] - y) > 5 or (badge > 48).sum() < 160 or (name > 70).sum() > 30
                or (name > 31).sum() < 190 or (roman > 32).sum() < 18):
            return None
        return "locked"
    if ((name > 80).sum() < 220 or (roman > 76).sum() < 28
            or not 8 <= badge.mean() <= 42 or (badge > 50).sum() > 25):
        return None
    return "unlocked"


def _read_levels(frame, hit, *, offset=0):
    if frame is None or len(frame.shape) != 3 or frame.shape[:2] != (1080, 1920) or frame.shape[2] < 3:
        return None
    selected, first_locked = None, 7
    for level in range(1, 7):
        state = _read_level_row(frame, hit, _level_point(level, offset)[1])
        if state is None:
            return None
        if state in ("selected", "selected_locked"):
            if selected is not None:
                return None
            selected = level
        if state in ("locked", "selected_locked"):
            first_locked = min(first_locked, level)
        elif first_locked <= level:
            return None
    if selected is None or first_locked == 1:
        return None
    return selected, first_locked - 1


def _difficulty(frame, task, hit, target, enter):
    weekly = _category(target) == _WEEKLY_CATEGORY
    levels = _read_levels(frame, hit, offset=_WEEKLY_LEVEL_OFFSET if weekly else 0)
    if not levels:
        return Scene()
    selected, highest = levels
    if not (1 <= selected <= 6 and 1 <= highest <= 6):
        return Scene()
    if (selected > highest) != (enter is None):
        return Scene()

    def text(box):
        return "".join(word.text for word in _read(task, frame, box)).replace(" ", "")

    if text((97, 37, 292, 98)) != target:
        return Scene()
    expected = target + "·" + "一二三四五六"[selected - 1] + "阶"
    if text((1432, 88, 1720, 157)) != expected:
        return Scene()
    attempts = None
    if weekly:
        energy = _weekly_balance(task, frame)
        attempts = _weekly_attempts(task, frame)
        if energy is None or attempts is None:
            return Scene()
    else:
        energy = _balance(task, frame, 1623)
    if selected != highest:
        return Scene("difficulty", _level_point(highest, _WEEKLY_LEVEL_OFFSET if weekly else 0),
                     energy, highest, attempts=attempts)
    return Scene("enter", enter, energy, highest, attempts=attempts)


def _world_hud(hit):
    """Positive open-world HUD evidence used after the training fight."""
    return bool(
        hit("hud_h", 310, 25, 365, 88, .84)
        and (hit("hud_alt", 1780, 77, 1895, 135, .81)
             or hit("hud_esc", 1780, 77, 1895, 135, .81))
    )


def _battle_finished(task, frame):
    """战后左上角的「历练完成」提示（领奖提示出现前的战后画面）。"""
    if frame is None or frame.shape[:2] != (1080, 1920):
        return False
    return any(word.text == "历练完成"
               for word in _read(task, frame, (30, 235, 300, 320)))


def _weekly_reward_point(frame):
    """在「历练完成」画面上定位奖励光点，返回全帧中心；未确认时返回 None。

    光点的大小随距离变化（录屏里约 0.40 到 1.25 倍），因此用固定 ROI 内的
    多尺度模板匹配取最高分。阈值由真实帧标定：无光点的战后帧最高 0.804，
    可见光点的帧最低 0.825；再低就会被背景亮斑误认成领奖点。
    """
    if frame is None or frame.shape[:2] != (1080, 1920):
        return None
    try:
        template = load_templates().get(_WEEKLY_POINT_TEMPLATE)
    except NavigationError:
        return None
    if template is None:
        return None
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    x1, y1, x2, y2 = _WEEKLY_POINT_ROI
    roi = gray[y1:y2, x1:x2]
    base = cv2.cvtColor(template, cv2.COLOR_BGR2GRAY)
    best = None
    for scale in _WEEKLY_POINT_SCALES:
        width = max(1, round(base.shape[1] * scale))
        height = max(1, round(base.shape[0] * scale))
        if roi.shape[1] < width or roi.shape[0] < height:
            continue
        small = cv2.resize(base, (width, height), interpolation=cv2.INTER_AREA)
        result = cv2.matchTemplate(roi, small, cv2.TM_CCOEFF_NORMED)
        np.nan_to_num(result, copy=False, nan=0.0, posinf=0.0, neginf=0.0)
        _, score, _, loc = cv2.minMaxLoc(result)
        if best is None or score > best[0]:
            best = (score, loc, width, height)
    if best is None or best[0] < _WEEKLY_POINT_SCORE:
        return None
    _, loc, width, height = best
    return (x1 + loc[0] + width // 2, y1 + loc[1] + height // 2)


def _reward_distance_visible(frame, centre_x, centre_y):
    """Require the distance readout that accompanies a reachable reward.

    When the reward point is behind the character, its overhead crest is
    replaced by an arrow variant without a distance label.  Walking straight
    at that crest only carries the character farther past it.  On live frames
    the visible forms show a crisp white ``4m``/``5m`` below the crest, while
    the behind forms show only the crest/arrow there.  Bright scenery alone is
    smooth, so count bright pixels with strong local contrast instead of
    testing brightness or saturation over the whole badge area.
    """
    # ``make_hit`` returns the crest centre.  The 41x29 side template's
    # top-left is therefore about (centre_x - 20, centre_y - 14); the distance
    # glyphs sit just below it.  Using the centre keeps the check stable across
    # the close/regular crest templates, whose boxes differ by a few pixels.
    left, top = centre_x - 20, centre_y - 14
    roi = frame[top + 36:top + 57, left + 6:left + 42, :3]
    if roi.shape[:2] != (21, 36):
        return False
    gray = cv2.cvtColor(np.ascontiguousarray(roi), cv2.COLOR_BGR2GRAY).astype(np.float32)
    local = gray - cv2.GaussianBlur(gray, (0, 0), 2.0)
    return int(((gray > 210) & (local > 12)).sum()) >= 24


def _reward_marker(frame, hit):
    if not _world_hud(hit):
        return Scene()
    # The wide side crest is also used by the behind/overshot form, so it must
    # not be the only evidence used for steering.  The forward reward crest is
    # visible in the narrower ROI too: it matches training_mark_close and/or
    # training_mark at high confidence even when no distance text is drawn.
    # Live frames measure .89/.98 for that label-less forward crest, while the
    # side-only behind form measures only .36/.46.  Keep the distance readout as
    # a second, independent confirmation for the nearer side-on form.
    # Prefer the strict forward-crest template.  Only when it misses may the
    # permissive fallback be queried: the latter accepts translucent crests at
    # .54, and on real frames it also picks up background scenery.  Probing it
    # unconditionally turned such a background hit into "multiple matches"
    # even though the close crest had already located the marker (#60).
    close = hit("training_mark_close", 360, 140, 1560, 435, .65)
    regular = None
    if not close:
        regular = hit("training_mark", 360, 140, 1560, 435, .54)
    marker = close or regular
    forward_crest = bool(marker)
    if not marker:
        # The wide side crest is also used by the behind/overshot form; it is
        # only a fallback for positions the forward crest has not confirmed.
        marker = hit("training_reward_side", 50, 100, 1870, 700, .70)
    if not marker:
        # The fight is over and the open-world HUD is present, but the
        # reachable reward is behind us or outside the camera view.  Keep this
        # separate from ``unknown``: only the post-battle caller may turn.
        return Scene("reward_scan")
    readout = _reward_distance_visible(frame, marker[0], marker[1])
    if not forward_crest and not readout:
        # Only the wide side template matched and there is no distance text.
        # That is the behind/overshot form; walking toward it would carry the
        # character farther away, so let the caller search in place instead.
        return Scene("reward_scan", reward_crest=True)
    dx = marker[0] - 960
    label_less = not readout
    if abs(dx) <= _REWARD_ALIGN_PX:
        return Scene("reward_walk", reward_dx=dx, reward_crest=label_less)
    turn = "right" if dx > 0 else "left"
    return Scene("reward_" + turn + ("_small" if abs(dx) < 340 else ""),
                 reward_dx=dx, reward_crest=label_less)


def _energy_not_lower(before, after):
    """Natural recovery may raise stamina; a loss has no business in this flow."""
    return before is not None and after is not None and before <= after <= 240


def _same_view(before, after):
    if not before or not after or before.page != after.page:
        return False
    # Fight-to-claim takes tens of seconds and stamina can recover one point
    # between two reads.  It is still the same page and the balance is only
    # moving in the safe direction.  A decrease, or a reading appearing or
    # disappearing, must never be treated as the same stable view.
    if before.energy is not None or after.energy is not None:
        if not _energy_not_lower(before.energy, after.energy):
            return False
        before = replace(before, energy=after.energy)
    if before == after:
        return True
    return bool(
        before.page in ("prep", "list", "travel", "party") and before.point and after.point
        and replace(before, point=after.point) == after
        and max(abs(a - b) for a, b in zip(before.point, after.point)) <= 4)


@dataclass(frozen=True)
class _GoalWord:
    """One OCR word of the training-goal resource panel, in 1920x1080 pixels."""

    text: str
    x: float
    y: float


def _stamina_cost(frame, y):
    """Return True when the goal card's cost column shows a stamina cost.

    Calibrated on the real 1920x1080 training-goal overview (templates 38/39,
    including 1280x720/1600x900/2304x1296 rescales): a stamina card draws the
    narrow stamina icon followed by digits, leaving at least one fully dark
    column around x=1367..1377 between them; a free task draws one wide,
    number-less icon that spans that gap.  OCR alone is not reliable here
    (``130`` for 30, ``49``/``5`` for the wide icon), so the structure decides.
    """
    top, bottom = int(y) - 26, int(y) + 26
    if top < 0 or bottom > frame.shape[0] or frame.shape[1] < 1410:
        return False
    strip = np.asarray(frame[top:bottom, 1320:1410, :3])
    gray = cv2.cvtColor(strip, cv2.COLOR_BGR2GRAY)
    bright = (gray > _STAMINA_THRESHOLD).sum(axis=0) > 0
    xs = np.nonzero(bright)[0]
    if not len(xs):
        return False
    left, right = int(xs[0]), int(xs[-1])
    gap = [index for index in range(1367 - 1320, 1377 - 1320 + 1) if not bright[index]]
    left_bright = int(bright[:1365 - 1320].sum())
    right_bright = int(bright[1374 - 1320:1404 - 1320].sum())
    return bool(
        left >= 1338 - 1320 and 1390 - 1320 <= right <= 1405 - 1320
        and gap and left_bright >= 12 and right_bright >= 10)


def _goal_words(task, frame):
    """OCR the right-hand training-goal resource panel at native scale."""
    x, y, right, bottom = _GOAL_PANEL
    crop = np.ascontiguousarray(frame[y:bottom, x:right, :3])
    try:
        boxes = task.ocr(frame=crop, threshold=.80, log=False, screenshot=False) or ()
    except TypeError:
        boxes = task.ocr(frame=crop, threshold=.80) or ()
    words = []
    for box in boxes:
        raw = getattr(box, "name", None) or getattr(box, "text", "") or ""
        text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(raw)))
        if not text:
            continue
        words.append(_GoalWord(
            text,
            x + box.x + box.width / 2,
            y + box.y + box.height / 2,
        ))
    return words


def _goal_layout(words):
    """Group the goal panel's OCR words into material headers and task cards.

    Returns ``(headers, cards)`` where headers is ``[(material, y)]`` and cards
    is ``[(owner, title, point, y)]`` sorted top-to-bottom.  ``owner`` is the
    material header closest above the card row, or None when that header has
    scrolled out of view.  A card row is one 前往 button plus the title words
    on the same horizontal band to its left.  Rows whose button is clipped at
    the panel edge are skipped; they are read on the next scroll step.
    """
    headers = sorted(
        ((word.text, word.y) for word in words if word.text in GOAL_MATERIALS),
        key=lambda item: item[1])
    buttons = sorted((word for word in words if word.text == _GOAL_ACTION),
                     key=lambda word: word.y)
    cards = []
    for button in buttons:
        if not (_GOAL_PANEL[1] + 40 <= button.y <= _GOAL_PANEL[3] - 30):
            continue
        row = [
            word for word in words
            if word != button
            and abs(word.y - button.y) <= 24
            and 540 <= word.x < _GOAL_TITLE_RIGHT
            and word.text not in GOAL_MATERIALS
            and word.text not in _GOAL_OTHER
            and not re.fullmatch(r"[0-9/]+", word.text)
        ]
        if not row:
            continue
        row.sort(key=lambda word: (round(word.y / 14), word.x))
        # A stray Latin letter (OCR reading of a cost/counter digit that got
        # merged into the title box) never belongs to a dungeon title; drop
        # ASCII alphanumeric noise at the edges instead of rejecting the card.
        title = "".join(word.text for word in row)
        title = re.sub(r"^[0-9A-Za-z]+|[0-9A-Za-z]+$", "", title)
        if not title:
            continue
        owner = None
        for material, header_y in headers:
            if header_y < button.y - 20:
                owner = material
        cards.append((owner, title, (int(round(button.x)), int(round(button.y))), button.y))
    cards.sort(key=lambda card: card[3])
    return headers, cards


def _goal_shift(previous, cards):
    """Return how many pixels the goal list moved up between two OCR reads.

    Card titles are matched between the two frames; returns None when no card
    stayed in view long enough to measure the movement.
    """
    before = {}
    for _owner, title, _point, y in previous:
        before.setdefault(title, y)
    shifts = []
    for _owner, title, _point, y in cards:
        if title in before:
            shifts.append(before[title] - y)
    if not shifts:
        return None
    shifts.sort()
    return shifts[len(shifts) // 2]


def _goal_scroll_step(shift, used):
    """Pick how many wheel notches the next scroll round should send.

    ``shift`` is the measured displacement of the previous ``used`` notches.
    The next round scrolls up to ``_GOAL_SCROLL_SAFE`` pixels, which is well
    below the panel's read window so no card can slip past between two frames.
    Unknown or zero movement keeps the previous count.
    """
    if not used or used < 1 or shift is None or shift <= 0:
        return max(1, used or 1)
    per_notch = shift / used
    if per_notch <= 0:
        return 1
    return max(1, min(_GOAL_SCROLL_MAX, int(_GOAL_SCROLL_SAFE / per_notch)))


def _goal_choice(material, cards, *, missing=None):
    """Collect every stamina-consuming dungeon seen for the material.

    ``cards`` holds ``(title, stamina)`` pairs seen for the material.
    ``material`` names the chosen material category, or is None when the whole
    page is used.  ``missing`` names a chosen category whose header was not
    recognized; the cards then come from the other material categories found
    on the page.  Returns ``(dungeons, reason)``; ``dungeons`` lists the
    supported stamina-consuming dungeons in the order they appear on the page,
    or is None with a user-facing reason when nothing payable exists or a
    paid task is not supported.  Free tasks never take part in the decision.
    """
    entries = []
    for title, stamina in cards:
        entry = (title, bool(stamina))
        if entry not in entries:
            entries.append(entry)
    if material:
        where = f"的「{material}」分类下"
    elif missing:
        where = f"未找到「{missing}」分类，其他分类下"
    else:
        where = ""
    if not entries:
        return None, f"培养目标页{where}没有可刷取的副本，未前往"
    stamina_titles = []
    for title, stamina in entries:
        if stamina and title not in stamina_titles:
            stamina_titles.append(title)
    if not stamina_titles:
        return None, (f"培养目标页{where}只有不消耗体力的任务，"
                      "已自动排除，未前往")
    unsupported = [title for title in stamina_titles
                   if title not in TRAINING_DUNGEON_OPTIONS]
    if unsupported:
        return None, (f"培养目标页{where}的消耗体力任务"
                      f"「{'、'.join(unsupported)}」不在自动历练支持的副本中，未前往")
    return stamina_titles, ""


def goal_scene(frame, task, hit):
    """Recognise training pages while a followed training goal is unresolved.

    The 培养目标 overview is identified by its selected left tab marker and the
    right-hand resource heading; any other training page shows the same tab
    unselected and can be switched to the overview by clicking it.
    """
    if _indirect(hit) or hit("training_notice", 878, 360, 1046, 476, .86):
        return Scene()
    if not hit("training_heading", 560, 182, 784, 290, _HEADING_SCORE):
        return Scene()
    active = hit("training_catalog_active", 244, 280, 303, 830, .82)
    energy = _balance(task, frame, 1571)
    overview = bool(active and abs(active[1] - 314) <= 12)
    if overview and not hit("training_target", 510, 276, 805, 382, .86):
        # The target-card template can lose the right-hand heading; the
        # overview's own OCR title still identifies the page.
        words = _read(task, frame, (536, 290, 790, 340))
        overview = any("培养还需获取资源" in word.text for word in words)
    if overview:
        return Scene("goal", _GOAL_TAB, energy)
    return Scene("goal_tab", _GOAL_TAB, energy)


def _recognize_target(frame, task, hit, target):
    if target not in TRAINING_DUNGEON_OPTIONS or _indirect(hit):
        return Scene()

    def words(box):
        return tuple(word.text.strip().replace(" ", "") for word in _read(task, frame, box))

    if hit("training_heading", 560, 182, 784, 290, _HEADING_SCORE):
        if _category(target) == _WEEKLY_CATEGORY:
            step = _weekly_list_target(frame, task, hit, target)
        else:
            step = _list_target(frame, hit, target)
        if step:
            return Scene(*step, _balance(task, frame, 1571))
        return Scene()
    if hit("training_travel_cost", 1482, 851, 1779, 962, .86):
        point = _direct(frame, hit)
        if point:
            marker = _MAP_TEMPLATES.get(target)
            title = marker and hit("training_" + marker, 1362, 14, 1646, 114, .90)
            if title or words((1412, 33, 1614, 92)) == (target,):
                return Scene("travel", point)
        return Scene()
    if hit("hud_h", 310, 25, 365, 88, .84):
        if target == EXERCISE and any(
                hit("training_" + key, 641, 221, 1055, 473, .76)
                for key in ("gate", "gate_med", "gate_mid", "gate_walk", "gate_near", "portal1", "portal2")):
            return Scene("gate_walk")
        if words((641, 214, 1056, 464)) == (target, _category(target)):
            return Scene("gate_walk")
    return Scene()


def _has_double_badge(hit):
    """Check whether any reward card shows the double badge across 1/2 rows."""
    # Single-row reward grids center vertically lower than two-row layouts
    # (e.g. y=516 vs y=433), shift horizontally with item count, and draw
    # multiple identical double badges across the reward band.
    try:
        return bool(hit("training_double", 450, 390, 1470, 620, .84))
    except MultipleMatchesError:
        return True


def recognize(frame, task, hit, in_run=False, target=EXERCISE):
    """Recognise one training page from a 1920x1080 frame (reference contract)."""
    if _indirect(hit):
        raise TrainingTargetUnavailable("没有副本直达按钮，未前往或追踪")

    def mark(name, x, y, right, bottom, threshold=.90):
        return hit("training_" + name, x, y, right, bottom, threshold)

    unknown = Scene()
    if target not in TRAINING_DUNGEON_OPTIONS:
        return unknown
    weekly = _category(target) == _WEEKLY_CATEGORY
    if mark("done", 838, 185, 1090, 296, .84):
        if weekly:
            # 重案回顾结算页只有「确认」，没有普通副本的「退出」/「再来一次」。
            confirm = _weekly_confirm(task, frame)
            if confirm and mark("got", 895, 253, 1033, 333):
                return Scene("result", confirm)
            return unknown
        leave = mark("exit", 601, 936, 809, 1037, .83)
        if leave and mark("got", 895, 253, 1033, 333):
            return Scene(
                "result", leave,
                double_badge=_has_double_badge(hit),
                retry=mark("retry", 1130, 936, 1300, 1037, .90),
            )
        return unknown
    if mark("payout", 438, 246, 701, 351):
        confirm = mark("confirm", 1040, 711, 1223, 813, .83)
        if weekly:
            # 重案回顾领奖弹窗只有 x1 的单倍选项「消耗x60获取奖励」，没有 x2；
            # 出现双倍选项或文字不符时必须当作未知页面，绝不照着普通页点击。
            if not (confirm and mark("confirm_text", 513, 337, 1039, 415)
                    and mark("x1", 673, 439, 963, 521, .85)
                    and not mark("x2", 669, 567, 1004, 669, .85)):
                return unknown
            texts = tuple(word.text.lower() for word in _read(task, frame, (761, 451, 941, 508)))
            if texts != ("x60获取奖励",):
                return unknown
            energy = _balance(task, frame, 1742)
            if (energy is None or frame[746:780, 1028:1070, :3].mean() < 165
                    or not mark("selected", 1284, 451, 1345, 503, .91)
                    or (frame[472:483, 1309:1320, :3].min(axis=2) > 93).sum() < 45):
                return unknown
            return Scene("weekly_single", confirm, energy)
        if not (confirm and mark("confirm_text", 513, 337, 1039, 415)
                and mark("x1", 673, 439, 963, 521, .85)
                and mark("x2", 669, 567, 1004, 669, .85)):
            return unknown
        texts = [tuple(word.text.lower() for word in _read(task, frame, roi))
                 for roi in ((761, 451, 941, 508), (763, 585, 1013, 640))]
        if texts != [("x30获取奖励",), ("x60获取2倍奖励",)]:
            return unknown
        energy = _balance(task, frame, 1742)
        if energy is None or frame[746:780, 1028:1070, :3].mean() < 165:
            return unknown

        def radio(key, y):
            return mark(key, 1284, y - 26, 1345, y + 26, .91)

        one, two = radio("selected", 477), radio("selected", 611)
        empty1 = radio("clear1", 477) or radio("clear", 477)
        empty2 = radio("clear", 611) or radio("clear1", 611)

        def dots(y):
            return (frame[y - 5:y + 6, 1309:1320, :3].min(axis=2) > 93).sum()

        if one and not two and empty2 and not empty1 and dots(477) >= 45 and dots(611) < 10:
            return Scene("single", confirm, energy, alternate=empty2)
        if two and not one and empty1 and not empty2 and dots(611) >= 45 and dots(477) < 10:
            return Scene("double", confirm, energy, alternate=empty1)
        return unknown

    # 限时目标与 E 键提示必须同时可见；残留的倒计时模板不能单独证明仍在战斗。
    # 重案回顾的目标整行更长，只在该流程中额外接受其「击败」前缀模板。
    objective = (hit("combat_objective", 54, 235, 275, 308, .67)
                 or hit("combat_objective_light", 54, 235, 275, 308, .78)
                 or (weekly and hit("combat_objective_weekly", 54, 235, 275, 308,
                                    _WEEKLY_OBJECTIVE_SCORE)))
    clock = hit("combat_clock", 870, 140, 999, 214, .74)
    if (clock
            and (objective or (target == EXERCISE and callable(getattr(task, "ocr", None))))
            and hit("combat_e_key", 1740, 870, 1855, 928, .71)):
        if objective:
            return Scene("battle")
        # 实战锻炼一阶的目标字距可能不同。仅在其余两项命中后读当前帧整行。
        try:
            words = _read(task, frame, (33, 235, 294, 304))
        except (RuntimeError, ValueError, TypeError, TimeoutError, cv2.error):
            return unknown
        if len(words) == 1:
            match = re.fullmatch(r"击败所有敌人:([0-9])/10", words[0].text)
            if match:
                return Scene("battle", exercise_count=int(match[1]))
    key = mark("interact", 896, 504, 986, 628, .81) or mark("reward_f", 896, 504, 986, 628, .85)
    if key and mark("take", 1021, 505, 1223, 630, .84):
        return Scene("reward_prompt")
    # 半透明提示可能只命中 F 键。仅实战锻炼战后补读同帧、同行的完整交互文案。
    if (key and in_run and target == EXERCISE and not clock and not objective
            and not mark("start", 1021, 505, 1223, 630, .86)
            and callable(getattr(task, "ocr", None))):
        try:
            words = _read(task, frame, (1021, 505, 1223, 630))
        except (RuntimeError, ValueError, TypeError, TimeoutError, cv2.error):
            return unknown
        if len(words) == 1 and words[0].text == "领取奖励":
            dx = words[0].x * 1920 - key[0]
            dy = words[0].y * 1080 - key[1]
            if 143 <= dx <= 174 and abs(dy) <= 9:
                return Scene("reward_prompt")
    if weekly and in_run and _battle_finished(task, frame):
        point = _weekly_reward_point(frame)
        if point is None:
            return Scene("battle_done")
        # 光点可能离得很远：按它在画面中的横向位置转向/前进，与普通战后
        # 领奖标记共用 _approach(reward=True) 的前进与转视角状态机。
        dx = point[0] - 960
        if abs(dx) <= _REWARD_ALIGN_PX:
            return Scene("reward_walk", reward_dx=dx)
        turn = "right" if dx > 0 else "left"
        return Scene("reward_" + turn + ("_small" if abs(dx) < 340 else ""),
                     reward_dx=dx)
    if in_run:
        return unknown if key else _reward_marker(frame, hit)
    if key and mark("start", 1021, 505, 1223, 630, .86):
        return Scene("open_prompt")
    if weekly:
        party = _weekly_party(task, frame)
        if party and not key:
            return Scene("party", party)
    if mark("fee", 1553, 877, 1808, 964):
        enter = mark("enter", 1525, 950, 1817, 1035, .83)
        return _difficulty(frame, task, hit, target, enter) if enter else unknown
    if _locked_detail(frame, hit):
        return _difficulty(frame, task, hit, target, None)
    return unknown if key else _recognize_target(frame, task, hit, target)


def navigation_scene(frame, task, hit):
    """Recognise world/menu/roam/todo pages from the same 1920x1080 frame."""
    if hit("roam", 290, 191, 497, 281, .90):
        point = hit("training_nav_tab", 547, 200, 775, 276, _NAV_TAB_SCORE)
        if (point and hit("foot", 215, 732, 352, 880, .90)
                and frame[225:255, 251:295, :3].mean() > 135
                and frame[225:255, 540:600, :3].mean() < 55):
            return Scene("roam", point)
        return Scene()
    menu = hit("menu_anchor", 250, 255, 475, 355, .84)
    if menu:
        point = hit("roam_entry", 501, 445, 619, 515, .85)
        if point and hit("menu_label", 490, 568, 632, 644, .90):
            return Scene("menu", point)
        return Scene()
    h = hit("hud_h", 310, 25, 365, 88, .84)
    tab = hit("hud_tab", 1780, 1008, 1895, 1069, .84)
    j = not tab and hit("hud_j", 38, 134, 108, 220, .81)
    esc = hit("hud_esc", 1780, 77, 1895, 135, .81)
    alt = not esc and hit("hud_alt", 1780, 77, 1895, 135, .81)
    if h and (tab or j) and (esc or alt):
        return Scene("world")
    return Scene()


class TrainingFlow:
    """Drive one training run from a confirmed page to a verified reward page."""

    def __init__(self, task, session, target, guard, *, combat_guard=None,
                 clock=monotonic, sleep=None, goal_material=None):
        self.task = task
        self.session = session
        self.target = target
        # Follow-goal mode starts with target=None and reads the dungeon from
        # the 培养目标 overview; ``goal_material`` is the chosen material
        # category, or None to use every stamina-consuming task on the page.
        # A normal run passes a fixed target and no goal_material.
        self.goal_material = goal_material
        # Every stamina-consuming dungeon found under the followed material
        # (or on the whole page when none is specified), in page order; the
        # runner rotates through them run by run.
        self.goal_dungeons = []
        # True when the chosen material category was not recognized and the
        # other material categories found on the page were used instead.
        self.goal_material_missing = False
        self.guard = guard
        self.combat_guard = combat_guard or guard
        self.clock = clock
        self._sleep = sleep or session.sleep
        self._scrolled = False
        self._holding = False
        self.combat_timeout = 270.0
        self._raw_shape = None
        # Keep the last rendered frame and recognition history so a failed
        # training run can leave the same privacy-masked evidence as the other
        # daily sections instead of losing the page after the run returns.
        self.last_frame = None
        self.last_view = None
        self.observed_pages = []
        self.last_sample_reward = False
        self.last_sample_in_run = False

    @property
    def weekly(self):
        return _category(self.target) == _WEEKLY_CATEGORY

    # ---- session adapters ------------------------------------------------
    def _capture(self):
        raw = self.session.capture()
        if raw is None:
            raise RuntimeError("未捕获到游戏画面，已停止")
        self._raw_shape = getattr(raw, "shape", None)
        frame = normalize_frame(raw)
        self._frame_geometry = geometry_of(frame)
        setter = getattr(self.session, "set_frame_geometry", None)
        if callable(setter):
            setter(self._frame_geometry)
        self.last_frame = frame
        return frame

    def _click(self, point):
        interaction = getattr(getattr(self.task, "executor", None), "interaction", None)
        if is_foreground_interaction(interaction) or is_background_interaction(interaction):
            # The default Pynput/PyDirect backends send the real click through
            # ok-script's task.click -> interaction.click; the helper adds the
            # stop/user-input/focus/occlusion checks.  CursorSyncBackground is
            # accepted through its cursor-synchronised click without raising the
            # game; a plain PostMessage backend still cannot switch training
            # category tabs and is refused instead of bypassing the framework.
            self.guard()
            geometry = getattr(self, "_frame_geometry", None)
            if geometry is None:
                click_training_point(self.task, point, self._raw_shape)
            else:
                click_training_point(self.task, point, self._raw_shape, geometry=geometry)
            return
        # TaskRewardsSession.click uses the old 1280x720 calibration and scales
        # by relative coordinates, so convert from the 1920x1080 reference.
        # ChildSession runs inside the child session; test doubles have no
        # executor interaction and keep this path as well.
        self.session.click(point[0] * 1280 / 1920, point[1] * 720 / 1080)

    def _press(self, key):
        self.session.press(key)

    def _hold_key(self, key, seconds):
        self.guard()
        if hasattr(self.task, "send_key"):
            self.task.send_key(key, down_time=seconds, after_sleep=.08)
        else:
            self.session.press(key)

    def _scroll(self, point):
        if self._scrolled:
            raise RuntimeError("本次已下翻历练列表，不重复滚动")
        self._scrolled = True
        self.guard()
        # TaskRewardsSession.scroll takes 1280x720 coordinates and count.
        self.session.scroll(point[0] * 1280 / 1920, point[1] * 720 / 1080, -1)

    def _turn(self, direction):
        turn_view(self.task, self.session, self.guard, direction)

    def _mouse_down(self):
        if not self._holding:
            accepted = self.task.mouse_down(key="left")
            if accepted is False:
                return False
            interaction = getattr(
                getattr(self.task, "executor", None), "interaction", None
            )
            # BaseTask.mouse_down returns None even when the backend refused.
            # For a backend with an ownership ledger, a missing entry proves
            # the press did not happen.
            if (supports_mouse_hold_state(interaction)
                    and mouse_hold_state(interaction, "left") is None):
                return False
            self._holding = True
        return True

    def _mouse_up(self):
        if self._holding:
            interaction = getattr(
                getattr(self.task, "executor", None), "interaction", None
            )
            try:
                released = self.task.mouse_up(key="left")
            except Exception:
                return False
            still_owned = (
                supports_mouse_hold_state(interaction)
                and mouse_hold_state(interaction, "left") is not None
            )
            if released is False or still_owned:
                # CursorSyncBackground keeps ownership after a failed lift.
                # Retain our mirror too, so a later keep_alive/finalizer retries
                # instead of forgetting a real or posted button.
                return False
            self._holding = False
        return True

    # ---- recognition -----------------------------------------------------
    def sample(self, reward=False, in_run=False):
        self.guard()
        frame = self._capture()
        try:
            hit = make_hit(frame)
        except NavigationError as exc:
            raise RuntimeError(str(exc)) from exc
        try:
            if self.target is None and not (in_run or reward):
                view = goal_scene(frame, self.task, hit)
            else:
                view = recognize(frame, self.task, hit, in_run=in_run or reward,
                                 target=self.target)
            if not in_run and not reward and view.page == "unknown":
                nav = navigation_scene(frame, self.task, hit)
                if nav.page != "unknown":
                    view = nav
        except NavigationError as exc:
            raise RuntimeError(str(exc)) from exc
        self.last_view = view
        self.last_sample_reward = bool(reward)
        self.last_sample_in_run = bool(in_run)
        if not self.observed_pages or self.observed_pages[-1] != view.page:
            self.observed_pages.append(view.page)
            del self.observed_pages[:-12]
        self.guard()
        return view

    def diagnostic_context(self):
        """Return the last recognizer evidence for a masked failure sidecar."""
        view = self.last_view
        return {
            "last_page": str(getattr(view, "page", "") or "unknown"),
            "last_energy": getattr(view, "energy", None),
            "last_level": getattr(view, "level", None),
            "last_double_badge": bool(getattr(view, "double_badge", False)),
            "last_sample_reward": self.last_sample_reward,
            "last_sample_in_run": self.last_sample_in_run,
            "observed_pages": list(self.observed_pages),
        }

    def wait(self, accepted, timeout=10, *, reason="未确认历练下一步，停止操作",
             reward=False, expected=None):
        accepted = set(accepted)
        deadline = self.clock() + timeout
        last = None
        while self.clock() < deadline:
            self.guard()
            view = self.sample(reward)
            if expected and view.page == "result":
                if expected == "single" and view.double_badge:
                    raise RuntimeError("单倍提交后出现双倍标记，需人工核对")
                if expected == "double" and not view.double_badge:
                    view = Scene()
            if view.page in accepted and _same_view(last, view):
                return view
            last = view
            self._sleep(.08)
        raise RuntimeError(reason)

    def send(self, view, *, reward=False):
        self.guard()
        fresh = self.sample(reward)
        if not _same_view(view, fresh):
            raise RuntimeError("历练目标已变化，未发送")
        view = fresh
        if view.page == "scroll":
            if self.target != "腐化实验":
                raise TrainingSkip("列表与所选目标不符")
            self._scroll(view.point)
            self._sleep(.40)
        elif view.page in ("single", "double"):
            if not view.alternate:
                raise RuntimeError("未确认目标倍率的未选中圆点")
            self._click(view.alternate)
        elif view.point:
            self._click(view.point)
        elif view.page in ("open_prompt", "reward_prompt"):
            self._press(keybindings.key_for("interact"))
        else:
            raise RuntimeError("没有可执行的历练动作")
        self._sleep(.06)

    # ---- resume an unfinished post-battle reward ------------------------
    def resume_claim(self):
        """从战后未领取的画面续接领奖，返回领奖倍率页；不是续局画面返回 None。

        任务可能停在了「历练完成」画面（战斗已结束，但还没领奖）：
        此时 ``goto_list`` 不认识该画面，直接重开会失败。这里原地寻找领奖点
        （「F 领取奖励」提示），按下交互键并返回领奖倍率页，后续的预算、
        写前账本和确认点击仍由运行器完成。不前进、不点击按钮、不消耗精力。
        如果任务就停在提示或领奖页上，也接着走同一套领奖流程。
        """
        view = self.sample()
        if view.page == "unknown":
            # 普通识别（非 reward/in_run）不认识「历练完成」的战后画面，
            # 这里用与战斗内相同的 OCR 证据补认一次。
            if (_category(self.target) == _WEEKLY_CATEGORY
                    and _battle_finished(self.task, self.last_frame)):
                view = Scene("battle_done")
                self.last_view = view
        if view.page in ("single", "double", "weekly_single"):
            return view
        if view.page == "reward_prompt":
            self._report_navigation("识别到领奖点「F 领取奖励」，按交互键领取")
            self.send(view, reward=True)
            return self.wait({"single", "double", "weekly_single"}, 10,
                             reason="未确认历练奖励倍率页面", reward=True)
        if view.page != "battle_done":
            return None
        return self._find_finished_reward_point()

    def _find_finished_reward_point(self):
        """在「历练完成」画面找到领奖点并按交互键，返回领奖倍率页。"""
        self._report_navigation("识别到「历练完成」，正在寻找领奖点")
        deadline = self.clock() + _FINISHED_PROMPT_WAIT
        turns = 0
        while True:
            self.guard()
            view = self.sample(reward=True)
            if view.page in ("reward_walk", "reward_scan", *_TURNS):
                # 光点可能还不在「F 领取奖励」的交互范围内：像普通世界领奖
                # 标记一样按它的横向位置转向、向前走到提示出现为止。
                view = self._approach(view, "reward_walk", "reward_prompt", reward=True)
            if view.page == "reward_prompt":
                self._report_navigation("找到领奖点「F 领取奖励」，按交互键领取")
                self.send(view, reward=True)
                return self.wait({"single", "double", "weekly_single"}, 10,
                                 reason="未确认历练奖励倍率页面", reward=True)
            if view.page in ("single", "double", "weekly_single"):
                return view
            if view.page != "battle_done":
                raise RuntimeError(
                    f"寻找领奖点时画面变成 {view.page}，未继续移动或领取")
            if self.clock() < deadline:
                self._sleep(.08)
                continue
            if turns >= _FINISHED_SEARCH_TURNS:
                raise RuntimeError(
                    "识别到「历练完成」，但原地等待并转动视角寻找后仍未看到"
                    "「F 领取奖励」领奖点，停止操作")
            turns += 1
            self._turn("right")
            self._report_navigation(
                f"未看到领奖点，向右转动视角继续寻找（第 {turns}/{_FINISHED_SEARCH_TURNS} 步）")
            deadline = self.clock() + _FINISHED_TURN_WAIT

    # ---- navigation ------------------------------------------------------
    def goto_list(self):
        """Navigate from world/menu/roam/training pages to the target card list."""
        follow = self.target is None
        panel_pages = {"prep", "scroll", "list"}
        if follow:
            panel_pages |= {"goal", "goal_tab"}
        view = self.wait(
            {"world", "menu", "roam", "travel", "gate_walk", "open_prompt",
             "difficulty", "enter", "battle"} | panel_pages, 8,
            reason="未确认历练入口或下一页")
        for _ in range(8):
            if view.page == "world":
                # F2 opens the to-do panel directly.  In the current client a
                # training selection is already visible there, so do not go
                # through Esc -> main menu -> to-do entry first.
                self._press(keybindings.key_for("training_panel"))
                view = self.wait({"roam"} | panel_pages, 8,
                                 reason="按 F2 后未确认历练页签")
            elif view.page == "menu":
                self._press(keybindings.key_for("back"))
                view = self.wait({"world"}, 3,
                                 reason="关闭主菜单后未确认世界界面")
            elif view.page in ("enter", "difficulty"):
                # F2 可能停在上次退出的重案回顾详情页：返回上一级历练列表。
                self._press(keybindings.key_for("back"))
                view = self.wait(
                    {"world", "menu", "roam", "travel", "gate_walk", "open_prompt",
                     "difficulty", "enter", "battle", "pause", "instance"} | panel_pages, 6,
                    reason="从历练详情返回后未确认历练入口")
            elif view.page == "roam":
                if not view.point:
                    raise RuntimeError("未确认漫游页中的历练页签")
                self._click(view.point)
                view = self.wait(panel_pages, 8,
                                 reason="切换到历练后未确认副本列表")
            elif view.page == "goal_tab":
                self._click(view.point or _GOAL_TAB)
                view = self.wait({"goal"}, 6,
                                 reason="切换到培养目标页后未确认资源列表")
            elif view.page == "goal":
                dungeons = self._resolve_goal()
                self.goal_dungeons = list(dungeons)
                self.target = self.goal_dungeons[0]
                # The overview is now read as the normal training flow: it is
                # either the category tab to open or, for 实战锻炼, the card's
                # own 前往 button already visible on this page.
                view = self.wait({"prep", "scroll", "list"}, 8,
                                 reason="读取培养目标后未确认历练列表")
            elif view.page == "prep":
                if not view.point or view.energy is None:
                    raise TrainingSkip("未确认历练分类或精力读数，未前往")
                self.send(view)
                switched = self.wait({"list", "scroll"}, 8, reason="切换历练分类后未确认副本按钮")
                if not _energy_not_lower(view.energy, switched.energy):
                    raise TrainingSkip("切换历练分类时精力读数变化，未前往")
                view = switched
            elif view.page == "scroll":
                if view.energy is None:
                    raise TrainingSkip("未确认精力读数，未翻动列表")
                self.send(view)
                view = self.wait({"list"}, 4, reason="下翻一次后未确认副本按钮")
            elif view.page == "list":
                if view.energy is None:
                    raise TrainingSkip("未确认历练列表中的精力读数，未前往")
                return view
            else:
                raise TrainingSkip("当前页面不是可选择的历练列表，未继续")
        raise RuntimeError("未能进入历练副本列表")

    # ---- follow training goal -------------------------------------------
    def _goal_scroll(self, count):
        self.guard()
        # TaskRewardsSession.scroll takes 1280x720 coordinates and a wheel count.
        self.session.scroll(_GOAL_POINT[0] * 1280 / 1920,
                            _GOAL_POINT[1] * 720 / 1080, count)
        self._sleep(.35)

    def _resolve_goal(self):
        """Read the training-goal overview and return the dungeons to farm.

        Only stamina-consuming cards count; free tasks are ignored.  The list
        is scanned from the top so a material category whose header or cards
        are below the fold is still read.  With a chosen material category
        that is recognized, only its paid tasks are returned.  When it cannot
        be recognized, the other material categories found on the page are
        used instead; when no category was specified (the default
        「请选择培养目标分类」) every paid task on the page is used from the
        top down.  In every case the dungeons keep their page order so the
        runner can rotate through them.  Anything ambiguous stops before a
        tab, travel or stamina action is sent.
        """
        material = self.goal_material
        if material is not None and material not in GOAL_MATERIALS:
            raise TrainingSkip("未选择培养目标分类，未前往")
        # A previous visit may have left the list scrolled to the bottom.
        self._goal_scroll(_GOAL_SCROLL_UP)
        self._sleep(.20)
        seen = []
        fallback = []
        started = False
        finished = False
        signature = None
        stable = 0
        previous_cards = None
        scroll_count = 1
        for _ in range(_GOAL_SCROLL_LIMIT):
            self.guard()
            frame = self._capture()
            words = _goal_words(self.task, frame)
            headers, cards = _goal_layout(words)
            if previous_cards is not None:
                # ``scroll_count`` was the wheel count that produced this
                # frame; measure its real displacement before choosing the
                # next one.  The first scroll stays at one notch so the
                # calibration itself can never skip a card.
                scroll_count = _goal_scroll_step(
                    _goal_shift(previous_cards, cards), scroll_count)
            previous_cards = cards
            target_ys = ([header_y for name, header_y in headers if name == material]
                         if material is not None else [])
            if target_ys:
                started = True
                top = max(target_ys)
            elif started and material is not None and headers:
                # The chosen category's header scrolled off the top edge.  Rows
                # still visible above the next material header are its
                # remaining cards, exactly as in the original scan.
                top = None
            else:
                top = None
            next_y = min((header_y for _name, header_y in headers), default=None)
            # Cards are attributed to the recognized material header above
            # them.  With no category specified every card on the page is
            # considered (free ones are filtered by their stamina cost below).
            for owner, title, _point, y in cards:
                target_row = (material is None or owner == material
                              or (started and not target_ys and owner is None
                                  and (next_y is None or y <= next_y)))
                entry = (title, bool(_stamina_cost(frame, y)))
                if target_row:
                    # Unspecified category: every paid task on the page in
                    # page order.  Chosen category: its own paid tasks.
                    if entry not in seen:
                        seen.append(entry)
                elif owner in GOAL_MATERIALS and entry not in fallback:
                    # Other material categories, kept for the fallback when
                    # the chosen category's header is never recognized.
                    fallback.append(entry)
            if material is not None:
                if target_ys:
                    if any(name != material and header_y > top + 20
                           for name, header_y in headers):
                        finished = True
                elif started and headers:
                    # Its remaining rows were collected above; stop once the
                    # next material header has entered view.
                    finished = True
            if finished:
                break
            signature_now = tuple(sorted(word.text for word in words))
            if signature_now == signature:
                stable += 1
                if stable >= 2:
                    finished = True
                    break
            else:
                stable = 0
                signature = signature_now
            self._goal_scroll(-scroll_count)
        else:
            if material is None:
                raise TrainingSkip("培养目标页滚动后仍未读完，未前往")
            raise TrainingSkip(f"培养目标页滚动后仍未读完「{material}」分类，未前往")
        self.goal_material_missing = bool(material is not None and not started)
        if self.goal_material_missing:
            # The chosen category is not on the page (not offered by the
            # current goal, or its header stayed unrecognized): automatically
            # use every other recognized material category's paid tasks.
            dungeons, reason = _goal_choice(None, fallback, missing=material)
            if dungeons is None:
                raise TrainingSkip(reason)
            self._report_navigation(
                f"培养目标页未识别到「{material}」分类，改用其他分类 → {'、'.join(dungeons)}")
            return dungeons
        dungeons, reason = _goal_choice(material, seen)
        if dungeons is None:
            raise TrainingSkip(reason)
        label = f"「{material}」" if material else "（未指定材料分类）"
        self._report_navigation(f"跟随培养目标{label} → {'、'.join(dungeons)}")
        return dungeons

    def _approach(self, view, walk, prompt, *, reward=False):
        routes = {walk, prompt}
        if reward:
            routes.update(_TURNS)
            routes.add("reward_scan")
            # 周本战后光点暂时丢失时识别器返回 battle_done；对领奖导航而言
            # 它与无标记的 reward_scan 同义（原地等待或转向寻找，不盲走）。
            routes.add("battle_done")
        if view.page not in routes:
            return view
        state = _ApproachState(routes=routes, reward=reward)

        # Non-reward entry guidance keeps its old bound.  Reward steering has
        # no small old-mouse budget, but search and total turns are bounded so
        # a missing marker/prompt cannot rotate the camera forever.
        while reward or state.steps < _APPROACH_STEPS:
            state.steps += 1
            if view.page == prompt:
                return view
            self.guard()
            fresh = self.sample(reward)
            if fresh != view:
                state.walk_streak = 0
                if fresh.page not in routes and fresh.page not in ("unknown", "world"):
                    raise RuntimeError("接近目标时页面变化，停止移动")
                view = self.wait({prompt} if fresh.page == prompt else routes, 3,
                                 reason="未确认目标指引或交互提示，停止移动", reward=reward)
                continue
            if view.page == prompt:
                return view
            if view.page == walk and (
                    (not reward and state.moves < _REWARD_WALK_STEPS)
                    or (reward and state.walk_moves < _REWARD_WALK_STEPS)):
                self._approach_walk(state)
            elif reward and view.page in ("reward_scan", "battle_done"):
                view, finished = self._approach_scan(view, state, prompt)
                if finished:
                    return view
            elif reward and view.page in _TURNS:
                self._approach_turn(view, state)
            else:
                break
            self._sleep(.06)
            view = self.wait(routes, 3, reason="未确认目标指引或交互提示，停止移动", reward=reward)
        raise RuntimeError("接近目标未完成，未继续移动")

    def _report_navigation(self, text):
        reporter = getattr(self.task, "info_set", None)
        if callable(reporter):
            reporter("历练导航", text)

    def _approach_walk(self, state):
        key = keybindings.key_for("walk")
        seconds = walk_hold_seconds(state.walk_streak)
        if uses_foreground_navigation(self.task):
            # 后台窗口消息无法让角色走动，按住移动键前先把游戏切回
            # 真实前台，再用真实键盘按住；转视角同样由 turn_view 切回前台。
            self.guard()
            hold_navigation_key(
                self.task, key, seconds,
                "未能将游戏切回前台，未在历练中移动",
                after_sleep=0.08,
            )
            self.guard()
        else:
            self._hold_key(key, seconds)
        state.moves += 1
        state.walk_streak += 1
        if state.reward:
            state.walk_moves += 1
            state.scan_turns = 0
            # Keep the learned correction level across a step.  A lateral
            # drift after walking needs a fine correction, not a fresh coarse
            # turn followed by another blind step.
            state.last_action = "walk"
            self._report_navigation(
                f"领奖标记可见，跟随标记向前移动（第 {state.walk_moves}/{_REWARD_WALK_STEPS} 步）"
            )

    def _approach_scan(self, view, state, prompt):
        """Handle a post-battle reward scan; return ``(view, reached_prompt)``."""
        state.walk_streak = 0
        crest_only = bool(getattr(view, "reward_crest", False))
        if state.last_action == "walk":
            # The marker can disappear in the last stride just before the F
            # prompt is drawn.  Wait for that prompt without sending another W:
            # a missing marker is also what happens after walking past the
            # point, and blind forward taps then push into the scenery.
            state.last_action = "lost_wait"
            self._report_navigation("领奖标记消失，原地等待交互提示")
            deadline = self.clock() + _REWARD_PROMPT_WAIT
            polled = view
            while self.clock() < deadline:
                self._sleep(.08)
                polled = self.sample(True)
                if polled.page == prompt:
                    return polled, True
                if polled.page not in ("reward_scan", "battle_done"):
                    break
            return polled, False

        # Either no crest is visible or only the behind/overshot side form is
        # left.  Never walk in this state; search in place with visible
        # progress and a hard limit.
        state.last_side = None
        state.turn_level = 0
        if state.scan_turns >= _REWARD_SEARCH_TURNS:
            reason = "领奖标记仍在身后" if crest_only else "未找到领奖标记或交互提示"
            raise RuntimeError(
                f"已转动视角寻找 {state.scan_turns} 步，{reason}，停止操作"
            )
        if state.turns_made >= _REWARD_TURN_LIMIT:
            raise RuntimeError(
                f"历练领奖视角调整超过 {_REWARD_TURN_LIMIT} 步仍未确认交互提示，停止操作"
            )
        state.scan_turns += 1
        state.turns_made += 1
        self._turn("right")
        state.last_action = "scan"
        note = "，仅见无距离读数的背向标记" if crest_only else ""
        self._report_navigation(
            f"未看到可交互的领奖标记{note}，向右转动视角寻找"
            f"（第 {state.scan_turns}/{_REWARD_SEARCH_TURNS} 步，"
            f"本步转动 {abs(_TURN_STEPS['right'])} 像素）"
        )
        return view, False

    def _approach_turn(self, view, state):
        state.walk_streak = 0
        state.scan_turns = 0
        direction = _TURNS[view.page]
        side = direction.split("_", 1)[0]
        near_centre = direction.endswith("_small")
        dx = getattr(view, "reward_dx", None)
        # 0: coarse 1800px, 1: medium 600px, 2: fine 200px.  The level is sticky
        # while turning toward the same side; only real feedback changes it.
        if state.last_side is None:
            if dx is not None:
                state.turn_level = 0 if abs(dx) >= 340 else (1 if abs(dx) >= 150 else 2)
            else:
                state.turn_level = 1 if near_centre else 0
        else:
            if side != state.last_side:
                # Crossing the marker switches to a medium correction.  Another
                # flip backs off further; never resume a coarse sweep while
                # fine-adjusting around the target.
                state.turn_level = min(2, state.turn_level + 1)
            if near_centre:
                state.turn_level = max(state.turn_level, 1)
        suffix = ("", "_small", "_fine")[state.turn_level]
        command = side + suffix
        if state.turns_made >= _REWARD_TURN_LIMIT:
            raise RuntimeError(
                f"历练领奖视角调整超过 {_REWARD_TURN_LIMIT} 步仍未确认交互提示，停止操作"
            )
        self._turn(command)
        state.turns_made += 1
        label = "右" if side == "right" else "左"
        offset = f"，偏差 {dx:+d}px" if dx is not None else ""
        self._report_navigation(
            f"领奖目标在{label}侧{offset}，本步转动 {abs(_TURN_STEPS[command])} 像素"
        )
        state.last_side = side
        state.last_action = "turn"

    def _fight(self):
        """Fight from fresh training-HUD frames until the reward page appears.

        Auto Battle / Auto Dodge / Auto Resolve normally watch the same screen.
        Take exclusive input ownership for this fight so two loops cannot hold
        and release the same left button, send a second target-lock click, or
        race a skill with the trigger tasks.  The hold has its own deadline
        timer; every other action releases it first.
        """
        deadline = self.clock() + self.combat_timeout
        policy = CombatPolicy()
        combat_guard = getattr(self, "combat_guard", None)
        interaction = getattr(
            getattr(self.task, "executor", None), "interaction", None
        )

        def hold_still_current():
            if not supports_mouse_hold_state(interaction):
                return True
            state = mouse_hold_state(interaction, "left")
            return state is not None and bool(getattr(state, "current", False))

        hold = AttackHold(
            self._mouse_down, self._mouse_up, clock=self.clock,
            is_current=hold_still_current,
        )
        unregister_pause = register_pause_listener(self.task, hold.release)
        last_action = None
        try:
            with combat_input.exclusive_input(self.task):
                while self.clock() < deadline:
                    self._check_combat_guard(hold, combat_guard)
                    frame, hit, view = self._combat_frame()
                    if view.page in ("reward_walk", "reward_prompt", "reward_scan", *_TURNS):
                        hold.release()
                        return view
                    if view.page in ("result", "single", "double", "weekly_single",
                                     "battle_done"):
                        hold.release()
                        return view
                    action = self._combat_action(
                        frame, hit, view, hold, policy, interaction
                    )
                    if action != last_action and action is not None:
                        self._log_combat_action(action)
                        last_action = action
                    self._sleep(.03)
                raise RuntimeError("历练战斗未在限时内结束；已释放攻击输入")
        finally:
            unregister_pause()
            hold.release()

    def _check_combat_guard(self, hold, combat_guard):
        # A long attack hold sets the same Win32 button state the physical-user
        # probe reads.  While (and only while) the hold owns that exact left
        # button, exclude it from the busy list.  Stop, focus and every other
        # held control are still checked here; after release no exemption
        # remains.
        owns_left = ("Left mouse button",) if hold.holding else ()
        if combat_guard is None:
            self.guard()
        else:
            combat_guard(owned_controls=owns_left)

    def _combat_frame(self):
        frame = self._capture()
        try:
            hit = make_hit(frame)
            view = recognize(frame, self.task, hit, in_run=True, target=self.target)
        except NavigationError as exc:
            raise RuntimeError(str(exc)) from exc
        return frame, hit, view

    def _combat_action(self, frame, hit, view, hold, policy, interaction):
        # Only the current timed training HUD may authorise input.  The generic
        # legacy combat HUD is not training evidence.
        state = None
        if view.page == "battle":
            if self.target == EXERCISE and view.exercise_count is not None:
                state = combat_state(frame, hit, exercise_count=view.exercise_count)
            else:
                state = combat_state(frame, hit, weekly=self.weekly)
        action = policy.next_action(state, self.clock())
        if action == "attack":
            # This starts or renews the hold.  The lease expires by itself if
            # the next confirmed frame does not arrive.
            hold.keep_alive(self.clock())
        else:
            hold.release()
            if action is not None:
                self.guard()
                if action == "parry":
                    send_lock_click(
                        "right", hold_seconds=.045, interaction=interaction,
                        stopped=lambda: task_stopped(self.task),
                    )
                elif action == "dodge":
                    self._hold_key(keybindings.key_for("dodge"), .05)
                elif action == "ultimate":
                    self._hold_key(keybindings.key_for("ultimate"), .05)
                elif action == "skill":
                    self._hold_key(keybindings.key_for("skill"), .05)
        return action

    def _log_combat_action(self, action):
        labels = {
            "attack": "左键长按普攻",
            "parry": "右键格挡",
            "dodge": "Shift 闪避",
            "ultimate": "Q 大招",
            "skill": "E 技能",
        }
        try:
            self.task.log_info(f"历练战斗：{labels.get(action, action)}")
        except Exception:
            pass

    def enter_and_reach_claim(self, list_view, *, limit, baseline, combat_timeout=270.0):
        """Select the target card, clear highest difficulty, fight, return claim view."""
        if not _energy_not_lower(baseline, list_view.energy):
            raise TrainingSkip("未确认历练列表精力基线")
        if baseline < limit:
            raise TrainingSkip("精力或授权不足，未从历练列表出发")
        # A natural recovery tick can occur while navigating.  Keep the
        # strongest observed balance so later pages must be at least as high;
        # unlike the old exact-equality check this neither rejects recovery
        # nor accepts a stamina charge before the claim button was pressed.
        stamina = list_view.energy
        self.combat_timeout = float(combat_timeout)
        self.send(list_view)
        view = self.wait({"travel", "open_prompt", "difficulty", "enter"}, 10,
                         reason="选择副本后未确认快速移动或详情")
        if view.page == "travel":
            self.send(view)
            view = self.wait({"gate_walk", "open_prompt", "difficulty", "enter"}, 32,
                             reason="快速移动后未确认历练入口")
        view = self._approach(view, "gate_walk", "open_prompt")
        if view.page == "open_prompt":
            self.send(view)
            view = self.wait({"difficulty", "enter"}, 5,
                             reason="未确认最高已解锁难度或标价")
        if view.page == "difficulty":
            if view.energy is None or view.energy < limit or not _energy_not_lower(stamina, view.energy):
                raise TrainingSkip("切换难度前精力或授权不足")
            stamina = view.energy
            wanted = view.level
            self.send(view)
            view = self.wait({"enter"}, 5, reason="最高档选择后未确认难度")
            if view.level != wanted:
                raise TrainingSkip("选中难度与最高已解锁档不符")
        if view.page == "enter":
            if view.energy is None or view.energy < limit or not _energy_not_lower(stamina, view.energy):
                raise TrainingSkip("入场前未确认精力与授权，未进入")
            if self.weekly:
                if view.attempts is None:
                    raise TrainingSkip("未确认重案回顾本周剩余奖励次数，未进入")
                if view.attempts <= 0:
                    raise TrainingExhausted("重案回顾本周可收取奖励次数已用尽，未进入")
            self.send(view)
            if self.weekly:
                # 周本入场后先到搭档编队页，再点「开始战斗」进入战斗。
                view = self.wait({"party"}, 20,
                                 reason="进入重案回顾后未确认搭档编队页面")
                self.send(view)
            view = self.wait({"battle"}, 32, reason="入场后未确认限时战斗")
        if view.page != "battle":
            raise RuntimeError("未确认限时战斗")
        return self._reach_claim_after_battle(baseline)

    def _reach_claim_after_battle(self, baseline):
        """Finish this fight and return the verified reward page or result."""
        view = self._fight()
        if view.page in ("result", "single", "double", "weekly_single"):
            return view, baseline
        if view.page == "battle_done":
            # 战斗结束后先出现「历练完成」，约 8 秒后才出现「F 领取奖励」提示。
            return self._find_finished_reward_point(), baseline
        view = self.wait({"reward_walk", "reward_prompt", "reward_scan", *_TURNS}, 14,
                         reason="未确认战后奖励指引，未移动或领奖", reward=True)
        view = self._approach(view, "reward_walk", "reward_prompt", reward=True)
        self.send(view, reward=True)
        view = self.wait({"single", "double", "weekly_single"}, 10,
                         reason="未确认历练奖励倍率页面", reward=True)
        return view, baseline

    def retry_and_reach_claim(self, result, *, limit, baseline, combat_timeout=270.0):
        """Use the result page's own retry action for the next planned run.

        This path never opens the training list or repeats fast travel.  The
        click is sent once against a fresh result page; the following fight
        uses the same reward verification as a run entered from the menu.
        """
        if result.page != "result" or not _energy_not_lower(limit, baseline):
            raise TrainingSkip("未确认领奖后的精力预算，未点击再来一次")
        self.combat_timeout = float(combat_timeout)
        self.guard()
        fresh = self.sample(reward=False)
        if not _same_view(result, fresh):
            raise RuntimeError("结算页或奖励倍率已变化，未点击再来一次")
        if fresh.page != "result" or not fresh.retry:
            raise RuntimeError("未确认结算页的再来一次按钮，未重复挑战")
        # The game starts another attempt directly from this button.  No exit,
        # F2, list selection or travel action is sent between these battles.
        self._click(fresh.retry)
        self._sleep(.06)
        view = self.wait(
            {"battle"}, 32, reason="点击再来一次后未确认新的限时战斗，未重复点击")
        return self._reach_claim_after_battle(baseline)

    def choose_rate(self, claim_view, desired, *, baseline):
        if not _energy_not_lower(baseline, claim_view.energy):
            raise TrainingSkip("战后精力已变化，不确认领取")
        stamina = claim_view.energy
        if claim_view.page != desired:
            if desired == "weekly_single":
                raise RuntimeError("未确认重案回顾领奖页面，未发送领取点击")
            self.send(claim_view, reward=True)
            claim_view = self.wait({desired}, 10, reason="未确认目标领取倍率", reward=True)
        if (not _energy_not_lower(stamina, claim_view.energy) or not claim_view.point
                or not (1040 <= claim_view.point[0] < 1223 and 711 <= claim_view.point[1] < 813)):
            raise RuntimeError("领奖前未确认精力、倍率选项和领取按钮")
        return claim_view

    def verify_claim(self, claim_view):
        """Re-read the claim page immediately before authorising the click.

        A claim prompt recognised after the battle can disappear (for example
        the player moved the mouse) while recovery or report saving is still
        running.  Never click a saved point from that older frame.
        """
        self.guard()
        fresh = self.sample(reward=False)
        if not _same_view(claim_view, fresh):
            raise RuntimeError("确认领奖前页面、倍率或精力已变化，未发送领取点击")
        weekly = fresh.page == "weekly_single"
        if (fresh.page not in ("single", "double", "weekly_single") or fresh.energy is None
                or (not weekly and not fresh.alternate) or not fresh.point
                or not (1040 <= fresh.point[0] < 1223 and 711 <= fresh.point[1] < 813)):
            raise RuntimeError("确认领奖前未复核到目标倍率、精力与领取按钮")
        return fresh

    def confirm_claim(self, claim_view, *, on_verified=None):
        fresh = self.verify_claim(claim_view)
        # ``on_verified`` lets the runner record its planned charge after the
        # fresh read and immediately before the click.  If the read fails, no
        # action is authorised.
        if on_verified is not None:
            on_verified(fresh)
        self.guard()
        self._click(fresh.point)
        self._sleep(.06)

    def exit_result(self, result):
        # The result page needs the ordinary recognizer: ``reward=True`` forces
        # the in-run detector, which deliberately cannot confirm world/menu
        # navigation.  Using it here made every successful exit end in the
        # fallback ``Scene()`` and prevented a second run.
        self.send(result, reward=False)
        if self.weekly:
            return self._exit_weekly_result()
        reason = "退出结算后未确认历练入口或世界主界面"
        try:
            end = self.wait({"world", "open_prompt", "gate_walk"}, 20,
                            reason=reason, reward=False)
        except RewardsError:
            raise
        except RuntimeError as exc:
            if str(exc) != reason:
                raise
            return Scene()
        if end.page == "world":
            return end
        # Exiting can leave the player at the gate while the world HUD is still
        # loading.  Wait read-only for the HUD; never press Esc/F at the gate.
        # Twelve seconds covers a scene transition so an "until empty" run can
        # start its next confirmed menu navigation without manual help.
        try:
            return self.wait({"world"}, 12, reason=reason, reward=False)
        except RewardsError:
            raise
        except RuntimeError as exc:
            if str(exc) != reason:
                raise
            return end

    def _exit_weekly_result(self):
        """周本结算的「确认」回到重案回顾详情页，再按返回键回到世界。"""
        reason = "重案回顾结算确认后未回到详情页或世界主界面"
        accepted = {"world", "enter", "difficulty", "list"}
        try:
            view = self.wait(accepted, 45, reason=reason, reward=False)
        except RuntimeError as exc:
            if str(exc) != reason:
                raise
            return Scene()
        closable = ("enter", "difficulty", "list", "prep", "scroll", "menu", "roam")
        for _ in range(4):
            if view.page == "world":
                return view
            if view.page not in closable:
                raise TrainingSkip(
                    f"重案回顾结算后页面不可安全关闭（{view.page}），未发送返回按键")
            self._press(keybindings.key_for("back"))
            try:
                view = self.wait({"world", *closable}, 6,
                                 reason="关闭重案回顾面板后未确认世界主界面")
            except RuntimeError as exc:
                if str(exc) != "关闭重案回顾面板后未确认世界主界面":
                    raise
                return view
        raise RuntimeError("关闭重案回顾面板后未确认世界主界面")

    def leave_panel_to_world(self):
        """Close the F2 training panel and confirm the world HUD.

        Used only when a configured stamina reserve makes the runner re-read
        the balance inside the training panel and then stop there.  Esc is a
        pure panel-closing key: no option row, purchase button or retry button
        is clicked.
        """
        view = self.sample()
        closable = ["menu", "roam", "prep", "scroll", "list"]
        if self.weekly:
            closable += ["enter", "difficulty"]
        for _ in range(4):
            if view.page == "world":
                return view
            if view.page not in closable:
                raise TrainingSkip(f"当前页面不是可关闭的历练面板（{view.page}），未发送返回按键")
            self._press(keybindings.key_for("back"))
            view = self.wait(
                {"world", *closable}, 6,
                reason="关闭历练面板后未确认世界主界面")
        raise RuntimeError("关闭历练面板后未确认世界主界面")

    def dismiss_indirect_to_world(self):
        """Close a non-travelable dungeon page with the Back key and confirm the world HUD.

        Only the Back key is sent.  The detail page itself is recognised as an indirect
        target (which raises :class:`TrainingTargetUnavailable`), so each fresh
        frame is sampled defensively until the page is gone.  A frame that
        shows a battle, result, purchase or travel prompt is never dismissed:
        the method stops with ``TrainingSkip`` instead of pressing more keys.
        """
        closable = ("menu", "roam", "prep", "scroll", "list")
        deadline = self.clock() + 8.0
        next_escape = self.clock()
        while self.clock() < deadline:
            self.guard()
            try:
                view = self.sample()
            except TrainingSkip:
                # Still on the indirect detail page.  Back is the only key we
                # send; retry it at a bounded pace if the first press did not
                # register, without clicking any card or button again.
                if self.clock() >= next_escape:
                    self._press(keybindings.key_for("back"))
                    next_escape = self.clock() + .25
                    self._sleep(.20)
                else:
                    self._sleep(.08)
                continue
            if view.page == "world":
                return view
            if view.page in closable:
                self._press(keybindings.key_for("back"))
                self._sleep(.20)
                next_escape = self.clock() + .25
                continue
            raise TrainingSkip(
                f"无法确认可安全关闭的不可直达副本页面（{view.page}），未继续按键")
        raise RuntimeError("关闭不可直达副本页面后未确认世界主界面")
