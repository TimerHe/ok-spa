"""Ordering and per-step switches for the one-click daily routine.

The task keeps stable English config keys for compatibility.  A daily plan is
an ordered list of stable step ids; each id also has its own boolean switch.
Only the execution order changes here -- the individual runners still enforce
their own fail-closed confirmation rules.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class DailyGroup:
    """Execution metadata shared by adjacent steps of one runner."""

    id: str
    module: str
    label: str


DAILY_GROUPS = (
    DailyGroup("estate", "city_estate", "City Estate"),
    DailyGroup("rewards", "daily_rewards", "Daily rewards"),
    DailyGroup("extras", "daily_extras", "Daily extras"),
    DailyGroup("gifts", "partner_gifts", "Partner gifts"),
    DailyGroup("training", "auto_training", "Auto Training"),
    DailyGroup("coffee_idle", "coffee_idle", "Peak Service with idle itinerary"),
    DailyGroup("coffee", "coffee_workshop", "Coffee Workshop"),
)
GROUP_BY_ID = {group.id: group for group in DAILY_GROUPS}


@dataclass(frozen=True)
class DailyStep:
    """One switch/step; UI text lives beside the execution metadata."""

    id: str
    config_key: str
    group: str                 # estate | rewards | extras | training | gifts
    default_enabled: bool
    title_zh: str
    help_zh: str
    title_en: str
    help_en: str


DAILY_STEPS = (
    DailyStep(
        "estate", "Run City Estate Income", "estate", True,
        "城市地产收益",
        "核对普通收益并领取，确认收款后返回主界面。",
        "City Estate income",
        "Check and claim ordinary income, verify the receipt, then return home.",
    ),
    DailyStep(
        "roam", "Claim Roam Rewards", "rewards", True,
        "城中漫游奖励",
        "领取已完成任务和 20–100 活跃度的免费奖励。",
        "Roam rewards",
        "Claim completed-task rewards and the free 20–100 activity tiers.",
    ),
    DailyStep(
        "pass", "Claim Pass Rewards", "rewards", True,
        "侦探行令 · 纪事与行录",
        "只领取带红点的奖励，不购买等级或通行证。",
        "Detective Pass rewards",
        "Claim red-dotted rewards only; never buy levels or passes.",
    ),
    DailyStep(
        "plan", "Claim Stage Plan Rewards", "rewards", True,
        "阶段计划奖励",
        "领取带红点的阶段奖励。",
        "Stage Plan rewards",
        "Claim the red-dotted stage rewards.",
    ),
    DailyStep(
        "activity", "Claim Activity Rewards", "extras", False,
        "活动页领取",
        "大世界按活动键（默认 F1，可在键位设置中修改）打开城中大事活动页；若当前是主菜单则点击“城中大事”。只领取明确的“待领取”奖励，并用回执或两帧状态确认。",
        "Activity page claims",
        "From the world press the activity key (F1 by default, remappable in key settings) to open the 城中大事 page, or click 城中大事 from the main menu. Claim only explicit 待领取 rewards and confirm with a receipt or two frames.",
    ),
    DailyStep(
        "mail", "Claim Mail Rewards", "extras", False,
        "邮件一键领取",
        "实验性 OCR：仅认单个“领取全部 / 一键领取”按钮，不处理单封附件；请先校准。",
        "Mail claim-all",
        "Experimental OCR: one 领取全部 / 一键领取 button only; no single attachments. Calibrate first.",
    ),
    DailyStep(
        "training", "Run Auto Training", "training", False,
        "自动历练",
        "选择副本、模式与倍率后执行；会真实消耗体力并按计划领取奖励，只读预览开启时跳过。",
        "Auto Training",
        "Run the selected dungeon, mode and multiplier; spends stamina and claims rewards. Skipped in read-only preview.",
    ),
    DailyStep(
        "gifts", "Send Partner Gifts", "gifts", False,
        "同谋赠礼",
        "按顺序核对默契等级和今日余量，优先使用已勾选的紫礼。实验性功能，未配置收礼人或只读时跳过。",
        "Partner gifts",
        "Check rapport and daily limits in order, preferring approved purple gifts. Experimental. Skipped in read-only mode or without recipients.",
    ),
    DailyStep(
        "coffee_idle", "Clean Up Coffee with Idle Itinerary", "coffee_idle", False,
        "用空闲行程清理咖啡营业",
        "实验性、仅前台：从已校准的咖啡工坊入口尝试读取空闲行程，高于保留值才启动峰值营业；每轮只授权一次领奖，以回执和再次读数决定是否继续。只读时跳过。",
        "Clean up Coffee with idle itinerary",
        "Experimental foreground-only Peak Service funded by idle itinerary. Tries to read the balance from the calibrated Coffee Workshop entry, claims at most once per round under the shared coffee ledger, and continues only after a confirmed receipt and a lower balance. Skipped in read-only mode.",
    ),
    DailyStep(
        "coffee", "Run Coffee Workshop", "coffee", False,
        "咖啡工坊（消耗行动值）",
        "调用咖啡工坊速刷：每次领奖消耗 20 空闲行程（行动值）；余额不足或低于保留值时不领取并返回主界面。保留行动值在任务设置「Coffee Reserved Action Points」调整。",
        "Coffee Workshop (action points)",
        "Run the Coffee Workshop quick-clear loop; each claim spends 20 action points. Skips without claiming when the balance is insufficient or would fall below the reserve. Set the reserve via the Coffee Reserved Action Points task setting.",
    ),
)
STEP_BY_ID = {step.id: step for step in DAILY_STEPS}
# Keep the opt-in training step ahead of the daily claims, as it was when it
# ran as an embedded option.  It can still be moved anywhere on the page.
DEFAULT_PLAN_ORDER = ("training", "estate", "roam", "pass", "plan", "activity", "mail", "gifts", "coffee_idle", "coffee")
_V6_PLAN_ORDER = ("training", "estate", "roam", "pass", "plan", "activity", "mail", "gifts", "coffee_idle")
_V5_PLAN_ORDER = ("training", "estate", "roam", "pass", "plan", "signin", "mail", "forecast", "gifts", "coffee_idle")
_V4_PLAN_ORDER = ("training", "estate", "roam", "pass", "plan", "signin", "mail", "forecast", "gifts")
_V3_PLAN_ORDER = ("training", "estate", "roam", "pass", "plan", "signin", "mail", "gifts")
_V2_PLAN_ORDER = ("training", "estate", "roam", "pass", "plan", "signin", "mail")
_ACTIVITY_LEGACY_IDS = ("signin", "forecast")
_OLD_ACTIVITY_KEYS = ("Claim Sign-in Rewards", "Claim Fourteen-day Forecast")
ACTIVITY_CONFIG_KEY = "Claim Activity Rewards"
STEP_CONFIG_KEYS = tuple(step.config_key for step in DAILY_STEPS)


def step_text(step_id: str) -> tuple[str, str, str, str]:
    """Return (Chinese title, Chinese help, English title, English help)."""
    step = STEP_BY_ID[step_id]
    return step.title_zh, step.help_zh, step.title_en, step.help_en


ORDER_KEY = "Daily Plan Order"
VERSION_KEY = "Daily Plan Version"
PLAN_VERSION = 7
_LEGACY_PLAN_ORDER = ("estate", "roam", "pass", "plan", "signin", "mail")
# Compatibility key from the original single-master implementation. It is read
# once during migration and is deliberately ignored after that: the
# individual step switches are the only runtime authority.
LEGACY_MASTER_KEY = "Claim Daily Rewards"
PROGRESS_CURRENT_KEY = "Daily Plan Current"
PROGRESS_DONE_KEY = "Daily Plan Done"
PROGRESS_TOTAL_KEY = "Daily Plan Total"
PROGRESS_PREFIX = "Daily Plan State: "
RESULT_REASON_PREFIX = "Daily Plan Reason: "


def step_state_key(step_id: str) -> str:
    """Stable task-info key holding the last published state of one step."""
    return f"{PROGRESS_PREFIX}{step_id}"


def step_reason_key(step_id: str) -> str:
    """Stable task-info key holding the failure/skip explanation for one step."""
    return f"{RESULT_REASON_PREFIX}{step_id}"


def validate_order(value) -> str | None:
    """Return a diagnostic, or None when ``value`` lists every step once."""
    if not isinstance(value, (list, tuple)):
        return f"{ORDER_KEY} must be a list of daily step ids."
    if any(not isinstance(item, str) for item in value):
        return f"{ORDER_KEY} must contain only daily step ids."
    duplicates = sorted({item for item in value if value.count(item) > 1})
    if duplicates:
        return f"{ORDER_KEY} contains duplicate steps: {', '.join(duplicates)}."
    unknown = sorted(set(value).difference(STEP_BY_ID))
    if unknown:
        return f"{ORDER_KEY} contains unknown steps: {', '.join(unknown)}."
    missing = [item for item in DEFAULT_PLAN_ORDER if item not in value]
    if missing:
        return f"{ORDER_KEY} is missing steps: {', '.join(missing)}."
    return None


def _collapse_activity(order):
    """Map legacy sign-in and forecast ids to one activity step in place."""
    result = []
    for item in order:
        if item in _ACTIVITY_LEGACY_IDS:
            if "activity" not in result:
                result.append("activity")
        else:
            result.append(item)
    return result


def upgrade_order(value):
    """Accept only complete legacy permutations; keep all user ordering.

    The two former opt-in steps (signin and forecast) are represented by one
    ``activity`` step at the position of whichever came first in the saved
    order.  Appended opt-in steps never disturb the relative order of steps
    the user already arranged.
    """
    if isinstance(value, (list, tuple)) and all(isinstance(x, str) for x in value):
        upgraded = value
        if len(value) == len(_V5_PLAN_ORDER) and set(value) == set(_V5_PLAN_ORDER):
            upgraded = _collapse_activity(value)
        elif len(value) == len(_V4_PLAN_ORDER) and set(value) == set(_V4_PLAN_ORDER):
            upgraded = _collapse_activity([*value, "coffee_idle"])
        elif len(value) == len(_V3_PLAN_ORDER) and set(value) == set(_V3_PLAN_ORDER):
            upgraded = _collapse_activity([*value, "forecast", "coffee_idle"])
        elif len(value) == len(_V2_PLAN_ORDER) and set(value) == set(_V2_PLAN_ORDER):
            upgraded = _collapse_activity([*value, "gifts", "forecast", "coffee_idle"])
        elif len(value) == len(_LEGACY_PLAN_ORDER) and set(value) == set(_LEGACY_PLAN_ORDER):
            upgraded = _collapse_activity(
                ["training", *value, "gifts", "forecast", "coffee_idle"])
        if len(upgraded) == len(_V6_PLAN_ORDER) and set(upgraded) == set(_V6_PLAN_ORDER):
            return [*upgraded, "coffee"]
    return value


def normalize_order(value) -> list[str]:
    """Use a valid saved order, otherwise fall back to the known default."""
    value = upgrade_order(value)
    if validate_order(value) is None:
        return list(value)
    return list(DEFAULT_PLAN_ORDER)


def migrate_plan(config) -> bool:
    """Upgrade legacy switches and preserve the order of existing steps.

    Keeping this explicit avoids a surprising upgrade: a user who had turned
    the old master off should not silently start claiming rewards again.
    A saved six-step order keeps that exact order with training in its former
    embedded position at the front.  The compatibility flag is re-armed
    afterwards and ignored, so visible switch changes never get overridden.
    """
    try:
        version = int(config.get(VERSION_KEY, 0))
    except (TypeError, ValueError):
        version = 0
    if version >= PLAN_VERSION:
        return False
    if version < 2 and not bool(config.get(LEGACY_MASTER_KEY, True)):
        # The legacy master also governed sign-in.  It becomes the activity
        # switch in migration; an old off master must not silently re-enable it.
        config[_OLD_ACTIVITY_KEYS[0]] = False
        for step in DAILY_STEPS:
            # The legacy master only governed the original six steps. Training
            # remains independently opt-in even when upgrading an old off plan.
            if step.id in _LEGACY_PLAN_ORDER and step.group != "estate":
                config[step.config_key] = False
    if version < 6:
        # Merge both old opt-in switches into one activity switch.  Default
        # config may already carry the new key without either legacy switch;
        # in that case it is already the live setting and must be preserved.
        legacy_keys = [key for key in _OLD_ACTIVITY_KEYS if key in config]
        if legacy_keys:
            config[ACTIVITY_CONFIG_KEY] = any(
                bool(config.get(key, False)) for key in legacy_keys)
    saved_order = config.get(ORDER_KEY)
    upgraded = upgrade_order(saved_order)
    if upgraded != saved_order:
        config[ORDER_KEY] = upgraded
    config[LEGACY_MASTER_KEY] = True
    config[VERSION_KEY] = PLAN_VERSION
    return True


def plan_order(config) -> list[str]:
    """Return the configured step order, migrating older configs first."""
    migrate_plan(config)
    return normalize_order(config.get(ORDER_KEY, DEFAULT_PLAN_ORDER))


def enabled_steps(config) -> list[DailyStep]:
    """Return enabled steps in their configured execution order."""
    migrate_plan(config)
    order = normalize_order(config.get(ORDER_KEY, DEFAULT_PLAN_ORDER))
    return [
        STEP_BY_ID[step_id]
        for step_id in order
        if bool(config.get(STEP_BY_ID[step_id].config_key,
                          STEP_BY_ID[step_id].default_enabled))
    ]


def execution_groups(steps: list[DailyStep]) -> list[tuple[str, tuple[str, ...]]]:
    """Coalesce adjacent reward/extra steps while preserving the exact order."""
    groups: list[tuple[str, tuple[str, ...]]] = []
    for step in steps:
        if groups and step.group != "estate" and groups[-1][0] == step.group:
            kind, members = groups[-1]
            groups[-1] = (kind, (*members, step.id))
        else:
            groups.append((step.group, (step.id,)))
    return groups


def coerce_order(value) -> list[str]:
    """Return a mutable valid order for UI interactions."""
    return normalize_order(value)


def move_step(order, step_id: str, target_id: str) -> list[str]:
    """Move ``step_id`` into ``target_id``'s position in the saved order."""
    order = normalize_order(order)
    if step_id not in order or target_id not in order or step_id == target_id:
        return order
    target = order.index(target_id)
    order.remove(step_id)
    order.insert(target, step_id)
    return order


def place_step(order, step_id: str, target_id: str, before: bool) -> list[str]:
    """Place a dragged step immediately before or after ``target_id``."""
    order = normalize_order(order)
    if step_id not in order or target_id not in order or step_id == target_id:
        return order
    order.remove(step_id)
    target = order.index(target_id)
    order.insert(target if before else target + 1, step_id)
    return order


def shift_step(order, step_id: str, offset: int) -> list[str]:
    """Move one row by one position for keyboard/button reordering."""
    order = normalize_order(order)
    if step_id not in order:
        return order
    source = order.index(step_id)
    target = max(0, min(len(order) - 1, source + int(offset)))
    if source == target:
        return order
    order[source], order[target] = order[target], order[source]
    return order
