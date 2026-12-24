"""Automatic navigation from the open world / main menu to an activity.

Every action is confirmed by the current frame only; when the task is already
inside the activity or the screen is not recognised, no input is
sent so the existing Coffee / Card Game driver can resume the current match.
"""

from __future__ import annotations

import re
from pathlib import Path

import cv2
import numpy as np

from src import keybindings


class NavigationError(RuntimeError):
    """The navigation cannot continue safely."""


class MultipleMatchesError(NavigationError):
    """Raised when a unique-template check finds more than one match.

    Subclasses :class:`NavigationError` so existing callers catching
    ``NavigationError`` remain compatible.
    """


_TEMPLATE_DIR = Path(__file__).resolve().parent.parent / "assets" / "navigation" / "templates"
_TEMPLATE_RE = re.compile(r"^sp_auto_(.+)_1920x1080_\d+_\d+\.png$")
_TEMPLATES: dict[str, np.ndarray] | None = None

CARDS = {
    "coffee": (100, 723, 274, 850),
    "riding": (380, 723, 598, 850),
    "vine": (695, 723, 887, 850),
}
CARD_ART = {
    "coffee": (98, 441, 308, 646),
    "riding": (392, 424, 590, 633),
    "vine": (689, 428, 882, 641),
}
AREAS = {"city": (370, 544, 534, 646), "hub": (850, 324, 1066, 491)}
LABELS = {
    "menu": "打开主菜单",
    "city": "城中动向",
    "hub": "万能事务",
    "coffee": "咖啡工坊",
    "vine": "红藤秘弈",
    "riding": "皇家骑术竞技赛",
    "course": "白日大道教堂北区",
    "travel": "快速移动",
    "approach": "靠近活动",
    "near": "靠近接待员",
    "interact": "进入红藤秘弈",
    "talk": "与接待员对话",
    "join": "参加皇家骑术竞技赛",
}

ROUTE_AREAS = {
    "coffee": {"travel": (1370, 930, 1850, 1050)},
    "vine": {"travel": (1420, 936, 1818, 1031)},
}
MAX_STEPS = {"coffee": 8, "vine": 12}
# Forward walking uses short probes first so a nearby interaction prompt is not
# overshot.  While the same approach target stays visible, the W hold grows
# after every two completed steps; losing sight of it (or any other action)
# resets the ladder.  Recognition still happens between holds and stops the
# walk as soon as the prompt or ready page appears.
WALK_HOLD_TIERS = (0.12, 0.22, 0.36)
_WALK_STEPS_PER_TIER = 2


def walk_hold_seconds(completed_steps):
    """Return the W hold for a target already followed for completed_steps."""
    tier = min(
        len(WALK_HOLD_TIERS) - 1,
        max(0, int(completed_steps)) // _WALK_STEPS_PER_TIER,
    )
    return WALK_HOLD_TIERS[tier]

_COMMON_TEMPLATES = (
    "hud_h", "hud_j", "hud_esc", "hud_alt", "hud_tab", "menu_anchor",
    "menu_label", "obtained", "mail_got", "close_text", "roam", "todo_training",
)
_ACTIVITY_TEMPLATES = (
    "activity_city", "activity_hub", "activity_hover", "activity_income",
    "activity_insights", "activity_coffee", "activity_coffee_art",
    "activity_vine", "activity_vine_art", "activity_riding", "activity_riding_art",
)
_COFFEE_TEMPLATES = (
    "coffee_nav_map", "coffee_nav_location", "coffee_nav_pin", "coffee_nav_travel",
    "coffee_nav_cup", "coffee_nav_counter", "coffee_nav_cup_near",
    "coffee_nav_counter_near", "coffee_enter_key", "coffee_enter_hint",
)
_VINE_TEMPLATES = (
    "vine_nav_map", "vine_nav_location", "vine_nav_pin", "vine_nav_travel",
    "vine_nav_cards", "vine_nav_title", "vine_nav_bridge", "vine_nav_mid_cards",
    "vine_nav_mid", "vine_nav_close", "vine_nav_close_cards", "vine_nav_near_cards",
    "vine_nav_near", "vine_nav_key", "vine_nav_prompt", "vine_title", "vine_rose",
    "vine_challenge",
)
REQUIRED_TEMPLATES = {
    "coffee": _COMMON_TEMPLATES + _ACTIVITY_TEMPLATES + _COFFEE_TEMPLATES,
    "vine": _COMMON_TEMPLATES + _ACTIVITY_TEMPLATES + _VINE_TEMPLATES,
}

_FOLLOWING = {
    "menu": ("city",),
    "city": ("hub",),
    "hub": ("coffee", "vine"),
    "coffee": ("travel",),
    "vine": ("travel",),
    "travel": ("approach", "near", "interact", "talk", "ready"),
    "approach": ("approach", "interact", "ready"),
    "near": ("near", "talk"),
    "interact": ("ready",),
    "talk": ("join",),
    "join": ("ready",),
}


def load_templates() -> dict[str, np.ndarray]:
    """Load the 1920x1080 navigation patches once (BGR, like task frames)."""
    global _TEMPLATES
    if _TEMPLATES is None:
        templates: dict[str, np.ndarray] = {}
        try:
            paths = sorted(_TEMPLATE_DIR.glob("*.png"))
        except OSError as exc:
            raise NavigationError(f"无法读取活动导航模板：{exc}") from exc
        for path in paths:
            match = _TEMPLATE_RE.match(path.name)
            if not match:
                continue
            image = cv2.imread(str(path), cv2.IMREAD_COLOR)
            if image is None or image.size == 0:
                raise NavigationError(f"活动导航模板不可用：{path.name}")
            templates[match.group(1)] = image
        if not templates:
            raise NavigationError("缺少活动导航模板，请检查 assets/navigation/templates")
        _TEMPLATES = templates
    return _TEMPLATES


def missing_templates(mode: str) -> list[str]:
    templates = load_templates()
    return [key for key in REQUIRED_TEMPLATES[mode] if key not in templates]


def make_hit(frame: np.ndarray):
    """Return a unique-template hit function matching the reference contract."""

    templates = load_templates()
    height, width = frame.shape[:2]

    def hit(key, x1, y1, x2, y2, threshold=0.90):
        template = templates.get(key)
        if template is None:
            raise NavigationError(f"缺少活动导航模板：{key}")
        if (height, width) != (1080, 1920):
            return None
        left, top, right, bottom = max(0, int(x1)), max(0, int(y1)), int(x2), int(y2)
        region = frame[top:bottom, left:right, :3]
        template_height, template_width = template.shape[:2]
        if region.shape[0] < template_height or region.shape[1] < template_width:
            return None
        result = cv2.matchTemplate(region, template, cv2.TM_CCOEFF_NORMED)
        np.nan_to_num(result, copy=False, nan=0.0, posinf=0.0, neginf=0.0)
        ys, xs = np.nonzero(result >= float(threshold))
        if xs.size == 0:
            return None
        scores = result[ys, xs]
        order = np.argsort(-scores, kind="stable")
        # Same greedy non-overlap rule as ok-script's filter_and_sort_matches.
        covered = np.zeros(result.shape, dtype=bool)
        found: list[tuple[int, int]] = []
        for index in order:
            x, y = int(xs[index]), int(ys[index])
            if covered[y, x]:
                continue
            found.append((x, y))
            if len(found) > 1:
                raise MultipleMatchesError(f"视觉目标存在多个匹配：{key}")
            covered[
                max(0, y - template_height + 1):y + template_height,
                max(0, x - template_width + 1):x + template_width,
            ] = True
        x, y = found[0]
        point = (
            round(left + x + template_width / 2),
            round(top + y + template_height / 2),
        )
        if not (0 <= point[0] < 1920 and 0 <= point[1] < 1080):
            return None
        return point

    return hit


def _coffee_step(frame, hit):
    if frame is None or frame.shape[:2] != (1080, 1920):
        return None
    title = hit("coffee_nav_map", 1314, 10, 1625, 106)
    pin = hit("coffee_nav_pin", 43, 213, 264, 305)
    hud = hit("hud_h", 310, 25, 365, 88, threshold=.84)
    if title or pin:
        if hud or not (title and pin and hit("coffee_nav_location", 1341, 106, 1630, 160)):
            return None
        travel = hit("coffee_nav_travel", 1370, 930, 1850, 1050)
        if travel and (frame[962:1018, 1520:1710, :3].min(axis=2) > 177).sum() >= 300:
            return "travel", travel
        return None
    if not hud:
        return None
    key = hit("coffee_enter_key", 903, 529, 982, 600, threshold=.78)
    hint = hit("coffee_enter_hint", 986, 526, 1170, 602, threshold=.85)
    if key or hint:
        if (key and hint and abs(key[1] - hint[1]) <= 5
                and 128 <= hint[0] - key[0] <= 141
                and (frame[544:587, 1012:1147, :3].min(axis=2) > 175).sum() >= 175):
            return "ready", None
        return None
    for suffix in ("", "_near"):
        cup = hit("coffee_nav_cup" + suffix, 731, 200, 915, 488, threshold=.85)
        if not cup or not 807 <= cup[0] <= 855:
            continue
        x, y = cup
        text = hit("coffee_nav_counter" + suffix, x - 58, y + 30, x + 58, y + 92, threshold=.82)
        if text and abs(x - text[0]) <= 8 and 53 <= text[1] - y <= 69:
            return "approach", "w"
    return None


def _vine_marker(hit):
    for icon, names in (
        ("cards", ("title", "bridge")),
        ("mid_cards", ("bridge", "mid", "close")),
        ("close_cards", ("close",)),
        ("near_cards", ("close", "near")),
    ):
        top = hit("vine_nav_" + icon, 787, 80, 1050, 300, threshold=.75)
        if not top or not 843 <= top[0] <= 990:
            continue
        for name in names:
            text = hit("vine_nav_" + name, 746, 143, 1080, 352, threshold=.76)
            if text and abs(top[0] - text[0]) <= 10 and 42 <= text[1] - top[1] <= 70:
                return text
    return None


def _vine_step(frame, hit):
    if frame is None or frame.shape[:2] != (1080, 1920):
        return None
    hud = hit("hud_h", 310, 25, 365, 88, threshold=.84)
    map_title = hit("vine_nav_map", 1320, 17, 1630, 110)
    pin = hit("vine_nav_pin", 44, 215, 262, 305)
    challenge = hit("vine_title", 56, 24, 318, 111)
    if map_title or pin:
        if (hud or challenge or not map_title or not pin
                or not hit("vine_nav_location", 1340, 107, 1664, 165)):
            return None
        point = hit("vine_nav_travel", 1420, 936, 1818, 1031)
        if (point and 1580 <= point[0] <= 1650 and 973 <= point[1] <= 1003
                and (frame[962:1018, 1520:1710, :3].min(axis=2) > 177).sum() >= 300):
            return "travel", point
        return None
    if challenge:
        if (not hud and hit("vine_rose", 211, 312, 517, 470)
                and hit("vine_challenge", 1535, 871, 1810, 1012, threshold=.84)):
            return "ready", None
        return None
    if not hud:
        return None

    # The prompt is anchored to the table's projection, so camera angle can move
    # it well away from the centre calibration. Locate the text first, then
    # validate the key and its bright glyphs relative to that actual position.
    prompt = hit("vine_nav_prompt", 0, 0, 1920, 1080, threshold=.85)
    if prompt:
        x, y = prompt
        key = hit("vine_nav_key", x - 190, y - 55, x - 80, y + 55, threshold=.80)
        top, left = max(0, y - 21), max(0, x - 68)
        if (key and abs(key[1] - y) <= 5
                and 122 <= x - key[0] <= 143
                and (frame[top:top + 43, left:left + 135, :3].min(axis=2) > 175).sum() >= 200):
            return "interact", "f"
        return None
    marker = _vine_marker(hit)
    if marker and marker[1] >= 202:
        return "approach", "w"
    return None


def _read_page(frame, hit):
    """Recognise the open-world HUD or the opened main menu."""
    title = hit("obtained", 874, 182, 1046, 284, threshold=.83)
    if not title:
        title = hit("mail_got", 874, 182, 1046, 284, threshold=.83)
    hint = hit("close_text", 814, 932, 1106, 1030, threshold=.81)
    if title or hint:
        return None

    menu = hit("menu_anchor", 250, 255, 475, 355, threshold=.84)
    label = hit("menu_label", 490, 568, 632, 644)
    h = hit("hud_h", 310, 25, 365, 88, threshold=.84)
    tab = hit("hud_tab", 1780, 1008, 1895, 1069, threshold=.84)
    j = not tab and hit("hud_j", 38, 134, 108, 220, threshold=.81)
    esc = hit("hud_esc", 1780, 77, 1895, 135, threshold=.81)
    alt = not esc and hit("hud_alt", 1780, 77, 1895, 135, threshold=.81)
    home = h and (tab or j) and (esc or alt)
    # The open-world HUD can remain visible under another page's overlay; the
    # selected Roam tab or Todo/Training header means this is not the home HUD.
    if home and (
            hit("roam", 290, 191, 497, 281)
            or hit("todo_training", 26, 24, 222, 110)):
        home = False
    if menu or label:
        if home or not (menu and label):
            return None
        return "menu"
    if home:
        return "home"
    return None


def observe(mode, frame, hit, local_only=False):
    """Return ``(kind, target)`` for the current frame, or ``None`` if unsure."""
    if mode not in ("coffee", "vine"):
        raise ValueError("mode must be 'coffee' or 'vine'")
    step = _coffee_step if mode == "coffee" else _vine_step
    local = step(frame, hit)
    if local or local_only:
        return local
    if hit("hud_h", 310, 25, 365, 88, threshold=.84) or hit(
            "menu_anchor", 250, 255, 475, 355, threshold=.84):
        page = _read_page(frame, hit)
        if page == "home":
            return "menu", "esc"
        if page == "menu":
            city = hit("activity_city", *AREAS["city"], threshold=.84)
            if city:
                return "city", city
        return None
    hub = hit("activity_hub", *AREAS["hub"], threshold=.84) or hit(
        "activity_hover", *AREAS["hub"], threshold=.86)
    if hub and hit("activity_income", 425, 491, 617, 687, threshold=.83) and hit(
            "activity_insights", 1256, 491, 1510, 687, threshold=.83):
        return "hub", hub
    label = hit("activity_" + mode, *CARDS[mode])
    if not label or not any(
            hit("activity_" + name, *box) for name, box in CARDS.items() if name != mode):
        return None
    art = hit("activity_" + mode + "_art", *CARD_ART[mode], threshold=.85)
    if not art or abs(art[0] - label[0]) > 38 or not 215 <= label[1] - art[1] <= 280:
        return None
    # The card art darkens first after a click while the label can still match.
    x, y = art
    if (frame[y - 75:y + 75, x - 75:x + 75, :3].min(axis=2) > 126).sum() >= 500:
        return mode, art
    return None


_WALK_POLL_SECONDS = 0.05
_WALK_LOST = object()


def _hold_key(session, guard, clock, key, seconds, observe=None):
    """Hold ``key`` for at most ``seconds``, polling fresh frames for feedback.

    ``observe`` is optional and returns ``None`` to keep walking or the new
    recognised state to stop immediately.  The key is always released in
    ``finally``, including when the guard or frame capture raises.
    """
    session.key_down(key)
    try:
        end = clock() + float(seconds)
        while True:
            guard()
            remaining = end - clock()
            if remaining <= 0:
                return None
            session.sleep(min(_WALK_POLL_SECONDS, remaining))
            guard()
            if observe is not None:
                early = observe()
                if early is not None:
                    return early
            if clock() >= end:
                return None
    finally:
        session.key_up(key)


def navigate(mode, first, session, guard=None, clock=None, observe_fn=None):
    """Follow confirmed page transitions from ``first`` to the activity ready state.

    Returns ``None`` on success (including when already ready), otherwise a
    short Chinese reason.  Template ambiguity raises :class:`NavigationError`.
    """
    if mode not in ROUTE_AREAS:
        raise ValueError("mode must be 'coffee' or 'vine'")
    if not first or first[0] == "ready":
        return None
    missing = missing_templates(mode)
    if missing:
        return f"活动导航模板不完整（缺少 {missing[0]}），请从活动现场启动"

    guard = guard or getattr(session, "_ensure_running", lambda: None)
    clock = clock or session.now
    if observe_fn is None:
        def observe_fn(mode, frame, local_only=False):
            return observe(mode, frame, make_hit(frame), local_only=local_only)

    following = _FOLLOWING
    last, previous, moved = None, first, 0
    walk_streak = 0
    start = clock()
    local_states = (mode, "course", "travel", "approach", "near", "interact", "talk", "join")
    while True:
        if previous and previous[0] == mode:
            session.sleep(0.70)
            guard()
        else:
            session.sleep(0.07)
        frame = session.screen()
        current = observe_fn(mode, frame, local_only=last in local_states)
        if clock() - start >= (35 if last == "travel" else 14):
            name = LABELS[last] if last else "活动入口"
            return f"{name}后未确认下一步，已停止导航"
        if not current:
            previous = None
            walk_streak = 0
            continue
        if current[0] == "ready":
            return None
        if last and current[0] not in following[last]:
            previous = None
            walk_streak = 0
            continue
        key, target = current
        if current != previous:
            previous = current
            continue
        guard()
        if key == "menu" and target == "esc":
            session.press(keybindings.key_for("back"))
        elif key in ("approach", "near") and target == "w":
            if moved >= MAX_STEPS[mode]:
                return "未找到活动交互提示，已停止前进"
            def during_walk():
                state = observe_fn(mode, session.screen(), local_only=True)
                if state is None:
                    return _WALK_LOST
                if state != (key, target):
                    return state
                return None

            early = _hold_key(
                session, guard, clock, keybindings.key_for("walk"),
                walk_hold_seconds(walk_streak), observe=during_walk,
            )
            moved += 1
            walk_streak = 0 if early is not None else walk_streak + 1
        elif key in ("interact", "talk", "join") and target == "f":
            _hold_key(session, guard, clock, keybindings.key_for("interact"), 0.06)
        else:
            areas = {**AREAS, mode: CARD_ART[mode], **ROUTE_AREAS[mode]}
            if key not in areas:
                return f"活动导航页面无法识别：{key}"
            left, top, right, bottom = areas[key]
            if not (left <= target[0] < right and top <= target[1] < bottom):
                return "活动导航按钮位置异常"
            session.click(*target)
        if last != key:
            label = LABELS[key]
            try:
                session.task.info_set("活动导航", label)
            except Exception:
                pass
            try:
                session.log(f"活动导航：{label}")
            except Exception:
                pass
        if not (key in ("approach", "near") and target == "w"):
            walk_streak = 0
        last, previous, start = key, None, clock()


def ensure_ready(mode, session, guard=None, clock=None, observe_fn=None):
    """Navigate to the activity when needed; leave in-activity screens untouched.

    For Coffee the entrance ``F`` prompt is confirmed on two frames and pressed
    here, because the Coffee engine starts at the Daily/Peak menu.  Redvine's
    ready page is already the activity's main screen, so no extra key is sent.
    Returns ``True`` when navigation (or entering Coffee) was performed,
    ``False`` when the task was already inside or the current screen is not
    recognised.  Raises :class:`NavigationError` when navigation was attempted
    but could not finish.
    """
    if mode not in ROUTE_AREAS:
        raise ValueError("mode must be 'coffee' or 'vine'")
    guard = guard or getattr(session, "_ensure_running", lambda: None)
    clock = clock or session.now
    if observe_fn is None:
        def observe_fn(mode, frame, local_only=False):
            return observe(mode, frame, make_hit(frame), local_only=local_only)
    frame = session.screen()
    first = observe_fn(mode, frame, local_only=False)
    if not first:
        return False
    performed = False
    if first[0] != "ready":
        reason = navigate(mode, first, session, guard=guard, clock=clock, observe_fn=observe_fn)
        if reason:
            raise NavigationError(reason)
        performed = True
    entered = False
    if mode == "coffee":
        entered = _enter_coffee(session, guard, clock, observe_fn)
    return performed or entered


def _enter_coffee(session, guard, clock, observe_fn):
    """Confirm the entrance ``F`` prompt twice before pressing it."""
    start = clock()
    ready_frames = 0
    presses = 0
    pressed = False
    while True:
        guard()
        frame = session.screen()
        current = observe_fn("coffee", frame, local_only=True)
        if not current or current[0] != "ready":
            return pressed
        ready_frames += 1
        if ready_frames >= 2:
            session.press(keybindings.key_for("interact"))
            presses += 1
            pressed = True
            ready_frames = 0
            session.sleep(0.65)
            if presses >= 3:
                raise NavigationError("咖啡工坊入口未响应，已停止")
            continue
        session.sleep(0.08)
        if clock() - start > 8.0:
            raise NavigationError("进入咖啡工坊入口超时，已停止")


__all__ = [
    "MultipleMatchesError",
    "NavigationError",
    "AREAS",
    "CARD_ART",
    "CARDS",
    "LABELS",
    "REQUIRED_TEMPLATES",
    "WALK_HOLD_TIERS",
    "ensure_ready",
    "load_templates",
    "make_hit",
    "missing_templates",
    "navigate",
    "observe",
    "walk_hold_seconds",
]
