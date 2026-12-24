"""Shared layout constants and pure OCR helpers for the card-game modules.

``runner`` drives ``pilot`` and ``shop``; all three need the same button
centres, polling budgets and OCR predicates.  Keeping them in this leaf module
(which imports only ``re`` and the card-game errors) lets the runner import the
helpers without ``pilot`` / ``shop`` importing the runner back.
"""
from __future__ import annotations

import re

try:  # imported as ``src.cardgame.shared``
    from .errors import CardGameExit
except ImportError:  # pragma: no cover - direct script-style import
    from errors import CardGameExit  # type: ignore

# Button centres measured from the 1920x1080 game client.  OCR only decides
# WHICH page is visible; these fixed buttons are never taken from OCR centres.
PLAY_BTN = (1227, 692)
DISC_BTN = (692, 692)
SHOP_REROLL = (748, 967)
SHOP_NEXT = (1203, 967)
ME_BOX = (1576, 137, 1656, 177)
OPP_BOX = (1803, 137, 1900, 177)

_UNSURE_READS = 8
_UNSURE_POLL = 0.35

# 出牌/弃牌不再盲等：看到次数已扣减或明确换页就立即返回。这两个值只是
# 切换为低频观察的时点，不是等待上限；画面变化得早，仍然会在第一帧确认。
# 出牌后的计分/胜利动画可能让次数读数消失数秒（真机日志约 3 秒以上），
# 超过这个阶段后仍继续观察，不能把短暂读不到当成失败并停止或重试。
_PLAY_SETTLE = 10.0
_DISCARD_SETTLE = 3.0
# 长时间等待时降低 OCR 频率；60 秒只用于记录一次警告，不停止任务、不禁用
# 功能，也不重新点击。暂停或停止任务仍会立即中断观察。
_SETTLE_SLOW_POLL = 1.0
_SETTLE_WARN_AFTER = 60.0
_ACTION_POLL = 0.12
_CLICK_POLL = 0.12
_SHOP_CLICK_SETTLE = 0.35
_UNKNOWN_PAGE_POLL = 0.28


def _text(lines):
    return "|".join(str(line.get("t", "")).replace(" ", "").replace("／", "/") for line in lines)


def _ocr_signature(lines):
    """Comparable OCR text used to tell "unchanged" from "went elsewhere".

    Positions are intentionally excluded: small camera/UI jitter must not look
    like an accepted action, while a changed label (balance, page title,
    button set) is enough to stop before retrying an uncertain click.
    """
    return tuple(
        sorted(
            str(line.get("t", "")).replace(" ", "").strip()
            for line in lines
            if str(line.get("t", "")).strip()
        )
    )


def hand_size(lines):
    """Read the ``n/12`` hand counter shown above the cards."""
    for line in lines:
        if abs(line.get("cx", 1e9) - 965) > 80 or not 980 <= line.get("cy", -1e9) <= 1030:
            continue
        match = re.fullmatch(r"(\d{1,2})/(\d{1,2})", _text([line]))
        if match and 5 <= int(match[1]) <= int(match[2]) <= 12:
            return int(match[1])
    return None


def confident(cards, expected=None):
    """Accept five or more cards only when OCR confidence is high enough."""
    return (
        len(cards) >= 5
        and (expected is None or len(cards) == expected)
        and all(card["rank_conf"] >= 0.8 and card["suit_conf"] >= 0.6 for card in cards)
    )


def check_action(action, idx, size, discards):
    """Reject malformed strategy output before any card is clicked."""
    if (
        action not in ("play", "discard")
        or not isinstance(idx, (list, tuple))
        or not 1 <= len(idx) <= 5
        or any(type(i) is not int or not 1 <= i <= size for i in idx)
        or len(set(idx)) != len(idx)
        or (action == "discard" and discards < 1)
    ):
        raise CardGameExit("选牌指令异常，未点击")


def displayed_price(lines, x, y):
    """Read a shop price printed at the offer row, not inferred from change."""
    digits = []
    for line in lines:
        if abs(line.get("cy", -1e9) - y) > 12:
            continue
        label = str(line.get("t", "")).replace(" ", "")
        merged = label.endswith("购买")
        if abs(line.get("cx", 1e9) - (x if merged else x - 22)) > (20 if merged else 14):
            continue
        match = re.fullmatch(r"值?([1-9]|1[0-8])(?:[|丨]购买)?", label)
        if match:
            digits.append(int(match[1]))
    return digits[0] if len(digits) == 1 else None


def _btn(lines, name):
    """Return the OCR line whose whole text (ignoring spaces) is ``name``."""
    for line in lines:
        if str(line.get("t", "")).replace(" ", "") == name:
            return line
    return None


def _continue_prompt(text):
    return "回合" not in text and ("点击空白处继续" in text or "点击任意处继续" in text)


def _table_round_start(text):
    """Whether OCR shows the in-table round-start screen.

    The table header prints the current difficulty name (``红藤尽头`` at
    difficulty VII) under the round counter, next to the round-start button
    and the opponent score.  Campaign pages reuse that difficulty name, so
    the title alone must not hand the table back to the campaign.
    """
    return "回合开始" in text and "对手得分" in text


def _campaign_summary(text):
    """Whether OCR shows campaign-owned controls, even with stale table labels.

    The campaign summary is rendered immediately after the in-table victory
    overlay, so one OCR frame can retain both sets of labels (for example
    ``胜利奖励`` / ``剩余出牌次数`` / ``回合14/14`` from the table plus the
    settlement controls).  Explicit campaign controls are authoritative: the
    pilot must hand this page back instead of clicking the now-empty table
    area where the reward prompt used to be.
    """
    labels = set(text.split("|"))
    return (
        ("红藤尽头" in labels and not _table_round_start(text))
        or "结算" in labels
        or ("领取奖励" in labels and ("跳过" in labels or "重新挑战" in labels))
        or ("重新挑战" in labels and "退出" in labels)
    )


def _table_victory_reward(text):
    """Whether OCR shows the in-table victory reward, not the campaign summary.

    The campaign summary also says ``竞秘成功`` and ``点击空白处继续``.  In
    contrast, the reward overlay keeps the table's remaining-play counter or
    round number.  OCR occasionally drops the counter, so accept either the
    full reward pair or a campaign-success label together with a round count.
    """
    if _campaign_summary(text):
        return False
    if _table_round_start(text):
        return False
    return (
        "剩余出牌次数" in text
        or ("胜利奖励" in text and "秘密线索" in text)
        or (
            "竞秘成功" in text
            and re.search(r"回合\s*\d+\s*[/／]\s*\d+", text) is not None
        )
    )


def _campaign_page(lines, text):
    """Pages owned by the campaign, even when a loading frame sent us to the pilot."""
    # The in-table victory overlay combines these labels with the campaign's
    # "竞秘成功"; it must stay with the pilot so its reward is consumed first.
    if _table_victory_reward(text):
        return False
    # The table header repeats the difficulty name; keep the round-start
    # screen with the pilot so it can click "回合开始".
    if _table_round_start(text):
        return False
    return (
        any(word in text for word in ("竞秘成功", "竞秘失败", "领取奖励", "重新挑战", "红藤尽头", "结算"))
        or _continue_prompt(text)
        or _btn(lines, "挑战") is not None
        or _btn(lines, "开始竞秘") is not None
        or "关卡选择" in text
    )
