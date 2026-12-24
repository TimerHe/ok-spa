"""Automated driver for the card game (竞秘 / 红藤秘弈).

This is a port of the *active* upstream driver: ``campaign.py`` navigates the
menus and owns the safety stops, ``pilot.py`` plays and shops, and a few pure
helpers come from ``game.py`` and ``auto.py``.  The old interactive shop in
``auto.py`` is not part of that flow; the active shop (including rerolls and
level upgrades) lives in ``pilot.shop`` and is what is ported here.

Everything that touches the game goes through the small session protocol:

    session.screen() -> BGR uint8 ndarray, shape (1080, 1920, 3)
    session.click(x, y, delay=0.7)  # foreground click, then sleep(delay)
    session.sleep(seconds)
    session.now() -> monotonic float
    session.ocr(frame) -> [{'t', 'x', 'y', 'cx', 'cy'}, ...]
    session.log(*args)
    session.save(frame, tag)        # optional, best effort
    session.state_dir               # writable folder for state files

No screenshots, keyboard hooks, clicker sockets or OCR engines are touched by
this module.  Expected exits and safety stops raise :class:`CardGameExit`
with a user-facing Chinese message.  ``run()`` returns a short status string
for normal, intentional endings (for example ``'single_done'``).
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import os
import re

import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps

from src.task_control import is_task_cancel

try:  # imported as ``cardgame.runner`` / ``src.cardgame.runner``
    from . import advise, market, planner, recog, strategy, target_guard
    from .errors import CardGameExit, _Stop
    from .shared import (
        DISC_BTN,
        ME_BOX,
        OPP_BOX,
        PLAY_BTN,
        SHOP_NEXT,
        SHOP_REROLL,
        _ACTION_POLL,
        _CLICK_POLL,
        _DISCARD_SETTLE,
        _PLAY_SETTLE,
        _SETTLE_SLOW_POLL,
        _SETTLE_WARN_AFTER,
        _SHOP_CLICK_SETTLE,
        _UNKNOWN_PAGE_POLL,
        _UNSURE_POLL,
        _UNSURE_READS,
        _btn,
        _campaign_page,
        _continue_prompt,
        _ocr_signature,
        _text,
        check_action,
        confident,
        displayed_price,
        hand_size,
    )
    from .store import CardGameStore
except ImportError:  # pragma: no cover - direct script-style import
    import advise  # type: ignore
    import market  # type: ignore
    import planner  # type: ignore
    import recog  # type: ignore
    import strategy  # type: ignore
    import target_guard  # type: ignore
    from errors import CardGameExit, _Stop  # type: ignore
    from shared import (  # type: ignore
        DISC_BTN,
        ME_BOX,
        OPP_BOX,
        PLAY_BTN,
        SHOP_NEXT,
        SHOP_REROLL,
        _ACTION_POLL,
        _CLICK_POLL,
        _DISCARD_SETTLE,
        _PLAY_SETTLE,
        _SETTLE_SLOW_POLL,
        _SETTLE_WARN_AFTER,
        _SHOP_CLICK_SETTLE,
        _UNKNOWN_PAGE_POLL,
        _UNSURE_POLL,
        _UNSURE_READS,
        _btn,
        _campaign_page,
        _continue_prompt,
        _ocr_signature,
        _text,
        check_action,
        confident,
        displayed_price,
        hand_size,
    )
    from store import CardGameStore  # type: ignore


# Button centres measured from the 1920x1080 game client.  OCR only decides
# WHICH page is visible; these fixed buttons are never taken from OCR centres.
FIX = {
    "挑战": (1680, 950),
    "开始竞秘": (1666, 986),
    "继续游戏": (1776, 989),
    "右箭头": (1844, 530),
    "结算": (699, 969),
    "跳过": (706, 989),
    "取消": (788, 763),
    "继续": (960, 900),
}
MONEY_BOX = (330, 38, 430, 92)

# "已通关N/N" with OCR-tolerant spacing/noise; full completion requires the
# cleared count and the total difficulty count to be equal and greater than 0.
_DONE_RE = re.compile(r"已通[^\d|]{0,3}?(\d{1,3})\s*[/／]\s*(\d{1,3})(?!\d)")
_LOCKED_RE = re.compile(r"未解锁|解锁条件")


def _cleared(text):
    return any(
        int(match[1]) == int(match[2]) > 0
        for match in _DONE_RE.finditer(str(text))
    )


_STOP_WORDS = (
    "f8", "停止", "中止", "中断", "取消", "退出", "stop", "cancel", "abort",
    "interrupt", "session_locked", "会话已锁",
)
_PERMANENT_WORDS = ("模板缺失", "最小化", "尺寸变化", "分辨率", "无法独占", "session locked")
_TRANSIENT_WORDS = ("切换", "焦点", "前台", "activate", "foreground", "被占用", "遮挡", "focus", "激活")
_FOCUS_GIVE_UP = "游戏一直无法切到前台（窗口被遮挡、最小化或键鼠被占用）"

# 画面的稳定与动画等待留有余量，但避免每一步都用肉眼可见的长停顿。
_HAND_SETTLE = 0.32
_SELECT_SETTLE = 0.14
_SELECT_CONFIRM = 0.09
_SELECT_CLICK_SETTLE = 0.06
_BALANCE_READ_DELAY = 0.3
_BALANCE_POLL_DELAYS = (0.25, 0.3, 0.35, 0.45, 0.55, 0.7, 0.9, 1.0)
# 胜利结算返回角色页后，按钮会先出现但短暂不接受点击；只延后再次挑战。
_POST_WIN_CHALLENGE_DELAY = 1.0


def _contains_any(message, words):
    low = str(message).lower()
    return any(word.lower() in low for word in words)


def _is_stop(exc):
    return _contains_any(exc, _STOP_WORDS)


def _is_permanent(exc):
    return _contains_any(exc, _PERMANENT_WORDS)


def _is_transient(exc):
    return _contains_any(exc, _TRANSIENT_WORDS)


def _font(size):
    # Upstream uses arial.ttf.  Fall back to Pillow's bundled font on hosts
    # without it; OCR here only needs the same dark-on-white context style.
    for name in ("arial.ttf", os.path.join("C:\\Windows\\Fonts", "arial.ttf"), "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # older Pillow
        return ImageFont.load_default()


def _digits(lines):
    return re.sub(r"\D", "", " ".join(str(line.get("t", "")) for line in (lines or [])))


@dataclass
class _Transition:
    action: str
    x: float
    y: float
    retries: int = 0


class CardGameRunner:
    """Play the card game through a foreground UI session.

    ``mode`` is one of:

    * ``'campaign'`` (default): navigate menus and play until all characters
      are finished, a safety stop triggers, or ``idle_timeout`` expires.
    * ``'single'``: campaign navigation, but return ``'single_done'`` after
      the first settlement page has been handled (reward/skip/retry).
    * ``'pilot'``: only play/shop the match currently on screen; return
      ``'idle'`` when a campaign-owned page (settlement, reward, refill or
      lobby) is visible or after ``pilot_idle_timeout`` without progress.

    ``run()`` returns ``'single_done'`` or ``'all_cleared'`` for campaign
    modes, and ``'idle'`` for pilot mode.  Every stop/failure raises
    :class:`CardGameExit`.

    State is persisted atomically as ``state.json`` and ``character.json``
    under ``state_dir`` (default: ``session.state_dir``).  ``state_path``
    overrides the former while keeping the latter beside it.
    """

    def __init__(
        self,
        session,
        rewards=False,
        mode="campaign",
        *,
        state_dir=None,
        state_path=None,
        pilot_idle_timeout=24.0,
        idle_timeout=90.0,
        max_losses=5,
        max_errors=6,
        max_transient=120,
        max_character_hops=8,
        experimental_strategy=False,
        allow_sell=False,
        prefer_flush=False,
        stop_after_one=False,
    ):
        if mode not in ("campaign", "single", "pilot"):
            raise ValueError("mode must be 'campaign', 'single' or 'pilot'")
        for attr in ("screen", "click", "sleep", "now", "ocr", "log"):
            if not callable(getattr(session, attr, None)):
                raise TypeError(f"session.{attr} must be callable")
        for name, value, minimum in (
            ("pilot_idle_timeout", pilot_idle_timeout, 0.0),
            ("idle_timeout", idle_timeout, 0.0),
            ("max_losses", max_losses, 1),
            ("max_errors", max_errors, 1),
            ("max_transient", max_transient, 0),
            ("max_character_hops", max_character_hops, 1),
        ):
            if not isinstance(value, (int, float)) or isinstance(value, bool) or value < minimum or not math.isfinite(value):
                raise ValueError(f"{name} must be a finite number >= {minimum}")

        self.session = session
        self.claim_budget = None
        self.rewards = bool(rewards)
        self.mode = mode
        self.pilot_idle_timeout = float(pilot_idle_timeout)
        self.idle_timeout = float(idle_timeout)
        self.max_losses = int(max_losses)
        self.max_errors = int(max_errors)
        self.max_transient = int(max_transient)
        self.max_character_hops = int(max_character_hops)
        self.experimental_strategy = bool(experimental_strategy)
        # Selling is part of the E_s shop only; a stray switch must never
        # change the classic mode's transactions.
        self.allow_sell = bool(allow_sell and self.experimental_strategy)
        self.prefer_flush = bool(prefer_flush)
        self.stop_after_one = bool(stop_after_one)

        if state_path is None and state_dir is None:
            state_dir = getattr(session, "state_dir", None)
        self.store = CardGameStore(state_dir=state_dir, state_path=state_path)
        self.state_dir = self.store.state_dir
        self.state_path = self.store.state_path
        self.character_path = self.store.character_path

        self._last_frame = None
        # One already-observed OCR result may be consumed by the next _look(),
        # so an adaptive wait does not pay for the same frame twice.
        self._next_lines = None
        self._last_lines = []
        self._unconfirmed = None
        self._click_count = 0
        self._transient_failures = 0
        self.st = self._load_state()
        if __package__:
            from .pilot import CardGamePilot
            from .shop import CardGameShop
        else:  # pragma: no cover - direct script-style import
            from pilot import CardGamePilot  # type: ignore
            from shop import CardGameShop  # type: ignore

        self.pilot = CardGamePilot(self)
        self.shop = CardGameShop(self)

    # ------------------------------------------------------------------ state
    def _load_state(self):
        return self.store.load_state()

    @staticmethod
    def _atomic_write_json(path, obj, **dump):
        return CardGameStore.atomic_write_json(path, obj, **dump)

    def _save_state(self):
        self.store.save_state(self.st)

    def _read_character(self):
        return self.store.read_character()

    def _write_character(self, data):
        self.store.write_character(data)

    def _new_run(self):
        self.st = self.store.new_run(self.st)
        if self.st.get("moon_feather"):
            self.st["prefer_flush"] = self.prefer_flush
            self._save_state()

    # ------------------------------------------------------- session wrappers
    def _log(self, *args):
        try:
            self.session.log(*args)
        except Exception as exc:
            if is_task_cancel(exc):
                raise
            # Logging is diagnostic only and must never abort gameplay.
            pass

    def _sleep(self, seconds):
        self.session.sleep(float(seconds))

    def _click(self, x, y, delay=0.7, *, transition=None):
        # Only the synchronous retry inside _campaign_click can present the
        # same pending transition. Every other input must wait for confirmation.
        if self._unconfirmed is not None and (
                transition is not self._unconfirmed or transition.retries != 1
                or (x, y) != (transition.x, transition.y)):
            self._stop_unconfirmed()
        if transition is not None:
            self._unconfirmed = transition
        self._click_count += 1
        return self.session.click(float(x), float(y), delay=float(delay))

    def _click_verified(
        self,
        x,
        y,
        verify,
        *,
        name,
        timeout,
        delay=0.2,
        poll=_CLICK_POLL,
        attempts=2,
        before=None,
        confirm_reads=1,
        click=None,
    ):
        """Click and verify the expected OCR state; retry only if nothing moved.

        ``verify`` is a pure predicate over one OCR result. A changed screen
        that does not satisfy it is an ambiguous transition and is never
        clicked again. Two consecutive changed reads are required to count as
        a real transition so a single noisy OCR frame cannot suppress a retry.
        """
        baseline = _ocr_signature(before if before is not None else self._look())
        lines = []
        for attempt in range(max(1, attempts)):
            if attempt:
                self._log(f"{name}点击后画面未变化，重试点击（第{attempt + 1}次）")
            if click is not None:
                click()
            else:
                self._click(x, y, delay)
            deadline = self.session.now() + float(timeout)
            confirm = 0
            changed = 0
            moved = False
            while True:
                self._sleep(poll)
                lines = self._look()
                if _ocr_signature(lines) == baseline:
                    changed = 0
                else:
                    changed += 1
                    if changed >= 2:
                        moved = True
                if verify(lines):
                    confirm += 1
                    if confirm >= confirm_reads:
                        self._next_lines = lines
                        return True, lines
                else:
                    confirm = 0
                if self.session.now() >= deadline:
                    break
            self._next_lines = lines
            if moved:
                self._log(f"{name}点击后画面已变化但未到预期状态，停止重试")
                return False, lines
        return False, lines

    def _screen(self):
        frame = self.session.screen()
        if (
            not isinstance(frame, np.ndarray)
            or frame.shape != (1080, 1920, 3)
            or frame.dtype != np.uint8
        ):
            raise CardGameExit("游戏最小化或尺寸变化（需要 1920x1080 BGR uint8 画面）")
        # A fresh capture invalidates any one-shot OCR result not yet consumed.
        self._next_lines = None
        self._last_frame = frame
        return frame

    def _read_lines_from_frame(self, frame):
        lines = self.session.ocr(frame)
        if lines is None:
            return []
        if not isinstance(lines, (list, tuple)):
            raise CardGameExit("OCR 返回格式无效")
        out = []
        for line in lines:
            if isinstance(line, dict) and "t" in line:
                item = dict(line)
                item["t"] = str(item["t"])
                out.append(item)
        return out

    def _look(self):
        if self._next_lines is not None:
            lines = self._next_lines
            self._next_lines = None
            self._last_lines = lines
            return lines
        frame = self._screen()
        lines = self._read_lines_from_frame(frame)
        self._last_lines = lines
        return lines

    def _ocr_image(self, image):
        """OCR an in-memory Pillow image in the frozen BGR-array protocol."""
        if image.mode != "RGB":
            image = image.convert("RGB")
        rgb = np.asarray(image, dtype=np.uint8)
        bgr = np.ascontiguousarray(rgb[:, :, ::-1])
        return self.session.ocr(bgr)

    def _save_debug(self, frame, tag):
        save = getattr(self.session, "save", None)
        if not callable(save):
            return
        try:
            save(frame, tag)
        except Exception as exc:
            if is_task_cancel(exc):
                raise
            pass

    # ------------------------------------------------------- OCR/read numbers
    def _read_num(self, box, grab=True):
        """OCR a number inside ``box``; a new frame is read when ``grab``."""
        frame = self._screen() if (grab or self._last_frame is None) else self._last_frame
        x1, y1, x2, y2 = (int(v) for v in box)
        raw = Image.fromarray(np.ascontiguousarray(frame[y1:y2, x1:x2, ::-1]), "RGB")
        digits = _digits(self._ocr_image(raw))
        if digits:
            return int(digits)
        im = raw.convert("L")
        im = im.point(lambda v: 0 if v > 150 else 255)
        im = im.resize((im.width * 2, im.height * 2))
        canvas = Image.new("L", (im.width + 340, max(160, im.height + 40)), 255)
        canvas.paste(im, (320, 20))
        ImageDraw.Draw(canvas).text((20, 50), "Gold", fill=0, font=_font(56))
        digits = _digits(self._ocr_image(canvas))
        return int(digits) if digits else None

    def _num(self, box):
        return self._read_num(box, grab=False)

    def _money(self):
        frame = self._screen()
        x1, y1, x2, y2 = MONEY_BOX
        raw = Image.fromarray(np.ascontiguousarray(frame[y1:y2, x1:x2, ::-1]), "RGB")
        digits = _digits(self._ocr_image(raw))
        if digits:
            return int(digits)
        src = raw.convert("L")
        variants = [(150, 2), (100, 2), (190, 1.5), (None, 2)]
        for threshold, scale in variants:
            im = ImageOps.invert(src) if threshold is None else src.point(lambda v, th=threshold: 0 if v > th else 255)
            im = im.resize((int(100 * scale), int(54 * scale)), Image.LANCZOS)
            canvas = Image.new("L", (700, 200), 255)
            canvas.paste(im, (320, (200 - im.height) // 2))
            ImageDraw.Draw(canvas).text((20, 60), "Gold", fill=0, font=_font(56))
            digits = _digits(self._ocr_image(canvas))
            if digits:
                return int(digits)
        return self._read_num((342, 38, 420, 88), grab=False)

    def _stable_money(self):
        """Money read twice a short pause apart; only equal in-range reads are a balance."""
        a = self._money()
        self._sleep(_BALANCE_READ_DELAY)
        b = self._money()
        if a == b and a is not None and 0 <= a <= 150:
            return a
        return None

    def _verify_target(self, first, previous=None, full=None):
        value = target_guard.confirmed_target(
            first, lambda: self._read_num(OPP_BOX, grab=True), previous, full, self._log
        )
        if value is None:
            raise CardGameExit("目标分未确认")
        return value

    def _settled_balance(self, expected):
        """Wait for the purchase animation to show the expected balance."""
        balance = self._money()
        # Poll sooner, but keep the original ~4.5 s worst-case observation
        # window: a static longer sleep can miss a fast UI and is slower than
        # necessary, while shortening the deadline would weaken verification.
        for delay in _BALANCE_POLL_DELAYS:
            if balance == expected:
                return balance
            self._sleep(delay)
            balance = self._money()
        return balance

    def _balance_click(self, x, y, before, expected, *, name, attempts=2):
        """Click a balance-changing control, retrying only when nothing changed.

        A successful transaction can take several seconds to settle, so use
        the existing full balance window before deciding the click was lost.
        Once any different balance is observed the UI has acknowledged the
        input; never click again, even if the result is not the one expected.
        An unreadable balance is likewise not proof that the click failed.
        """
        after = before
        for attempt in range(attempts):
            if attempt:
                self._log(f"{name}点击后余额未变化，重试点击（第{attempt + 1}次）")
            self._click(x, y, _SHOP_CLICK_SETTLE)
            after = self._settled_balance(expected)
            if after == expected or after != before:
                return after
        return after

    def _price(self, btn):
        """Read only the price digits, preserving anti-aliased strokes."""
        if self._last_frame is None:
            self._screen()
        frame = self._last_frame
        x, y = btn
        raw = Image.fromarray(np.ascontiguousarray(frame[y - 12:y + 12, x - 36:x - 5, ::-1]), "RGB")
        gray = ImageOps.autocontrast(raw.convert("L"))
        gray = gray.resize((gray.width * 5, gray.height * 5), Image.Resampling.LANCZOS)
        lines = self._ocr_image(gray) or []
        if len(lines) == 1:
            price_text = str(lines[0].get("t", "")).strip()
            if re.fullmatch(r"[1-9]|1[0-8]", price_text):
                return int(price_text)
        return 99

    # ----------------------------------------------------------- hand/select
    def _hand(self, stable=True):
        """Return (last BGR frame, recognised hand); retry while still moving."""
        prev = None
        hand = []
        frame = None
        for _ in range(8):
            frame = self._screen()
            try:
                hand = recog.read_hand(frame)
            except SystemExit as exc:  # template validation in recog.templates()
                raise CardGameExit(str(exc) or "卡牌模板缺失，请重新安装") from exc
            sig = [(c.get("x"), c.get("card")) for c in hand]
            if not stable or (sig == prev and hand):
                return frame, hand
            prev = sig
            self._sleep(_HAND_SETTLE)
        return frame, hand

    def _select(self, idx, before=None):
        """Select exactly the 1-based card positions in ``idx`` before acting.

        ``before`` is the confirmed pre-selection hand.  With it, raised cards
        are verified against that known layout (raised-corner crop and the
        lower-edge strip) instead of trusting the reader's own flags; without
        it the reader's flags are used as before.
        """
        desired = set(idx)
        tpls = None
        if before is not None:
            try:
                tpls = recog.templates()
            except SystemExit as exc:
                raise CardGameExit(str(exc) or "卡牌模板缺失，请重新安装") from exc

        def scan():
            frame, hand = self._hand(stable=False)
            if before is not None:
                return hand, recog.checked_selection(frame, hand, before, tpls=tpls)

            def raised(cards):
                return {i + 1 for i, card in enumerate(cards) if card.get("selected")}

            return hand, raised(hand)

        got = None
        for attempt in range(4):
            self._sleep(_SELECT_SETTLE)
            hand, got = scan()
            if got is None:
                continue
            if attempt or got:
                self._sleep(_SELECT_CONFIRM)
                other, confirmed = scan()
                if len(other) != len(hand) or confirmed != got:
                    got = None
                    continue
            if got == desired:
                return
            if attempt == 3 or not desired.issubset(range(1, len(hand) + 1)):
                break
            for i in sorted(got ^ desired):
                card = hand[i - 1]
                if before is not None and i not in got:
                    # A false top may place the observed click point above the card.
                    card = before[i - 1]
                # A raised card's centre moved up by about 60px.
                self._click(card["x"], card["y"] - (60 if i in got else 0))
                self._sleep(_SELECT_CLICK_SETTLE)
        if got is None:
            raise CardGameExit("选牌后牌面或位置无法确认，未出牌")
        raise CardGameExit(f"选中不符: 想要 {sorted(idx)} 实际 {sorted(got)}，未出牌")

    # --------------------------------------------------------------- game text
    @staticmethod
    def _status(lines):
        """Port of game.status: round/plays/discards from one OCR result."""
        joined = " | ".join(str(line.get("t", "")) for line in lines)
        status = {}
        patterns = [
            ("round", r"回合\s*(\d+)\s*[/／]\s*(\d+)"),
            ("opp", r"对方\W*(\d+)"),
            ("me", r"我方\W*(\d+)"),
            ("plays", r"出牌\W*(\d+)"),
            ("discards", r"弃牌\W*(\d+)"),
            ("deck", r"(\d+)\s*[/／]\s*52"),
        ]
        for key, pattern in patterns:
            match = re.search(pattern, joined)
            if match:
                status[key] = "/".join(match.groups())
        if "me" not in status:
            anchor = next((line for line in lines if "方" in str(line.get("t", "")) and line.get("cx", 9999) < 1700 and line.get("cy", 9999) < 200), None)
            if anchor:
                nums = [
                    line for line in lines
                    if re.fullmatch(r"[\d,，]+", str(line.get("t", "")).replace(" ", ""))
                    and abs(line.get("cy", 1e9) - anchor["cy"]) < 20
                    and 0 < line.get("cx", -1e9) - anchor["cx"] < 200
                ]
                if nums:
                    status["me"] = re.sub(r"\D", "", str(nums[0]["t"]))
        return status, joined

    @staticmethod
    def _next_round_btn(lines):
        return any(
            str(line.get("t", "")).replace(" ", "") == "下一回合"
            and abs(line.get("cx", 1e9) - 1203) < 25
            and abs(line.get("cy", 1e9) - 967) < 20
            for line in lines
        )

    @staticmethod
    def _offer_present(rows, name, x, y):
        return any(tuple(row[1:4]) == (name, x, y) for row in rows)

    # ------------------------------------------------------------------ pilot
    def _settle_action(self, action):
        return self.pilot.settle_action(action)

    def _wait_markers_gone(self, markers, timeout):
        return self.pilot.wait_markers_gone(markers, timeout)

    def _table_click(self, x, y, markers, timeout):
        return self.pilot.table_click(x, y, markers, timeout)

    def _pilot_hand(self, ls, status):
        return self.pilot.hand(ls, status)

    def _shop(self, ls):
        return self.shop.run(ls)

    def _pilot_run(self):
        return self.pilot.run()

    # --------------------------------------------------------------- campaign
    def _stop_unconfirmed(self):
        pending = self._unconfirmed
        message = (f"过场未确认，已停止：{pending.action} ({pending.x}, {pending.y})，"
                   f"重试 {pending.retries} 次")
        self._log(message)
        self._save_debug(self._last_frame, "campaign_unconfirmed")
        if self.claim_budget and self.claim_budget.pending:
            message += f"，请核对待核记录 {self.claim_budget.pending}"
        raise _Stop(message)

    @staticmethod
    def _transition_seen(lines, action, baseline):
        if _btn(lines, action):
            return False
        if action in ("领取奖励", "跳过"):
            # A loading frame or unrelated OCR change cannot settle a claim.
            text = _text(lines)
            if action == "领取奖励" and _btn(lines, "取消") and any(
                    word in text for word in ("补充", "购买", "不足")):
                return True
            return bool(_btn(lines, "重新挑战") and _btn(lines, "退出")
                        and not _btn(lines, "领取奖励") and not _btn(lines, "跳过"))
        return any(label and label not in baseline and "加载中" not in label
                   for label in (_text([row]) for row in lines))

    def _wait_control_gone(self, before, action, timeout):
        baseline = {_text([item]) for item in before}
        deadline = self.session.now() + timeout
        confirmed = 0
        while True:
            self._sleep(_CLICK_POLL)
            lines = self._look()
            confirmed = confirmed + 1 if self._transition_seen(lines, action, baseline) else 0
            if confirmed >= 2:
                self._next_lines = lines
                return True
            if self.session.now() >= deadline:
                return False

    def _campaign_click(self, x, y, wait=4, *, action, retry=False, balance=None):
        if self._unconfirmed is not None:
            self._stop_unconfirmed()
        before = self._last_lines
        control = _btn(before, action)
        if not control:
            raise _Stop(f"未识别操作目标，已停止：{action}")
        transition = _Transition(action, x, y)
        while True:
            if action == "领取奖励" and self.claim_budget is not None:
                if type(balance) is not int or not 5 <= balance <= 300:
                    raise _Stop("无法核对行程，已停止")
                if transition.retries == 0:
                    try:
                        self.claim_budget.dispatch(
                            lambda: self._click(x, y, 0.0, transition=transition),
                            kind="red_vine", travel_passes=5, balance=balance,
                        )
                    except CardGameExit as exc:
                        raise _Stop(str(exc)) from exc
                else:
                    # Retry the same physical click after an unchanged receipt,
                    # never a second budget dispatch.
                    self._click(x, y, 0.0, transition=transition)
            else:
                self._click(x, y, 0.0, transition=transition)
            if self._wait_control_gone(before, action, wait * 0.55):
                self._unconfirmed = None
                return
            if transition.retries:
                self._stop_unconfirmed()
            # Compare the OCR box to its own baseline, not to the fixed click
            # position. The start button text can be far from its action point.
            for refresh in (False, True):
                lines = self._look() if refresh else self._last_lines
                current = _btn(lines, action)
                if (not current or any(abs(current[k] - control[k]) > 12 for k in ("cx", "cy"))
                        or any(word in _text(lines) for word in
                               ("购买", "补充", "领取奖励", "取消", "确认", "回合", "重新挑战"))):
                    self._stop_unconfirmed()
            transition.retries = 1
            self._log(f"{action}点击后画面未变化，重试点击（第2次）")

    def _verify_claim(self, reward, energy):
        self._sleep(_CLICK_POLL)
        lines = self._look()
        fresh = _btn(lines, "领取奖励")
        if (not fresh or self._stamina(lines) != energy
                or not (_btn(lines, "跳过") or _btn(lines, "重新挑战"))
                or any(word in _text(lines) for word in ("补充", "购买", "取消", "不足", "退出"))
                or any(abs(fresh[k] - reward[k]) > 12 for k in ("cx", "cy"))):
            raise _Stop("领奖页面或行程读数变化，未领取")
        return fresh

    @staticmethod
    def _stamina(ls):
        readings = set()
        for item in ls:
            if item.get("cx", 0) < 1480 or item.get("cy", 9999) > 130:
                continue
            match = re.search(r"(?<!\d)(\d{1,3})[/／]300(?!\d)", str(item.get("t", "")).replace(" ", ""))
            if match and int(match[1]) <= 300:
                readings.add(int(match[1]))
        return readings.pop() if len(readings) == 1 else None

    def _switch_character(self):
        """Advance past every cleared character; return switched/all_cleared."""
        for _hop in range(self.max_character_hops):
            before = self._look()
            ok, ls2 = self._click_verified(
                *FIX["右箭头"],
                lambda lines: bool(_btn(lines, "挑战") or _LOCKED_RE.search(_text(lines))),
                name="切换角色",
                timeout=4.5,
                delay=1.65,
                poll=1.5,
                before=before,
            )
            if not ok:
                raise _Stop("切换下一个角色点击未生效（看 char_done）")
            t2 = _text(ls2)
            if _LOCKED_RE.search(t2):
                return "all_cleared"
            if _btn(ls2, "挑战") and not _cleared(t2):
                return "switched"
        self._save_debug(self._last_frame, "char_done")
        raise _Stop("切换下一个角色失败（看 char_done）")

    def _campaign_body(self, state):
        if self._unconfirmed is not None:
            self._stop_unconfirmed()
        ls = self._look()
        t = _text(ls)
        # Refill/trip/iron-coin purchase prompts: cancel only, never confirm.
        if any(word in t for word in ("补充", "行程不足", "购买铁币", "铁币不足")) or (state["tried"] and "购买" in t):
            cancel = _btn(ls, "取消")
            if not cancel:
                raise _Stop("未识别取消，不购买")
            state["tried"] = True
            self._campaign_click(cancel["cx"], cancel["cy"], 2, action="取消")
            self._log("取消补充，不购买")
            if self.claim_budget and self.claim_budget.pending:
                raise _Stop("已取消补充，请核对待核记录")
            return None
        if self.claim_budget and self.claim_budget.pending:
            # The transition guard already requires two receipt frames.
            # Recheck the cached second frame before allowing a new action.
            if not (state["tried"] and _btn(ls, "重新挑战") and _btn(ls, "退出")
                    and not any(word in t for word in ("领取奖励", "跳过", "购买", "补充", "不足", "取消"))):
                raise _Stop("领奖结果不明，请检查待核记录")
            try:
                self.claim_budget.received()
            except CardGameExit as exc:
                raise _Stop(str(exc)) from exc
            self.rewards = self.claim_budget.remaining > 0
        # A saved challenge opens on the level-select page.  Its difficulty
        # card can also OCR as "红藤尽头" and "结算", so resume must win over
        # every short-label settlement/challenge branch below.
        if _btn(ls, "继续游戏"):
            self._log("选关，继续游戏")
            state["tried"] = False
            state["last"] = None
            self._campaign_click(*FIX["继续游戏"], 5, action="继续游戏", retry=True)
            return None
        if "关卡选择" in t and not _btn(ls, "开始竞秘"):
            raise _Stop("选关界面未识别继续游戏，已停止")
        if "红藤尽头" in t and _btn(ls, "结算"):
            self._log("通关，点结算")
            state["last"] = "win"
            state["losses"] = 0
            self._campaign_click(*FIX["结算"], 5, action="结算")
            return None
        if _continue_prompt(t):
            prompt = "点击空白处继续" if "点击空白处继续" in t else "点击任意处继续"
            self._campaign_click(*FIX["继续"], 3, action=prompt, retry=True)
            return None
        if "领取奖励" in t:
            reward = _btn(ls, "领取奖励")
            retry = _btn(ls, "重新挑战")
            skip = _btn(ls, "跳过")
            if not reward or not (retry or skip):
                raise _Stop("结算按钮未确认")
            lost = "失败" in t or bool(retry and not skip and state["last"] != "win")
            if lost:
                state["last"] = "loss"
            energy = self._stamina(ls)
            if self.rewards and not state["tried"] and energy is not None and energy >= 5:
                state["tried"] = True
                reward = self._verify_claim(reward, energy)
                self._log("尝试领取奖励，行程", energy)
                self._campaign_click(reward["cx"], reward["cy"], 5,
                                     action="领取奖励", balance=energy)
                return None
            if self.mode == "single" and lost:
                return "single_done"
            if lost:
                state["losses"] += 1
                if state["losses"] >= self.max_losses:
                    raise _Stop("连续失败，已停止")
                if not retry:
                    raise _Stop("未识别重新挑战")
                self._new_run()
                state["tried"] = False
                self._log("失败，重新挑战")
                self._campaign_click(retry["cx"], retry["cy"], 5, action="重新挑战")
                return None
            if not skip:
                raise _Stop("未识别跳过，保留结算页")
            self._log("跳过领奖")
            self._campaign_click(skip["cx"], skip["cy"], 4, action="跳过")
            if self.mode == "single":
                return "single_done"
            return None
        retry = _btn(ls, "重新挑战")
        exit_btn = _btn(ls, "退出")
        if retry and exit_btn:  # after claim/skip
            if self.mode == "single":
                return "single_done"
            state["tried"] = False
            target = retry if state["last"] == "loss" else exit_btn
            if state["last"] == "loss":
                self._new_run()
            name = "重新挑战" if state["last"] == "loss" else "退出"
            self._log("点", name)
            self._campaign_click(target["cx"], target["cy"], 5, action=name)
            return None
        if "开始竞秘" in t:
            state["tried"] = False
            state["last"] = None
            self._new_run()
            difficulty = re.search(r"难度\S{0,4}", t)
            self._log("开新局", difficulty[0] if difficulty else "")
            self._campaign_click(*FIX["开始竞秘"], 6, action="开始竞秘", retry=True)
            return None
        if _btn(ls, "挑战"):  # character page
            if _cleared(t):  # character done: right arrow -> next character
                if self.stop_after_one:
                    self._log("当前角色已通关，按设置停止")
                    return "character_cleared"
                result = self._switch_character()
                if result == "all_cleared":
                    self._log("STOP 下一个角色未解锁，全部角色已打完")
                    return "all_cleared"
                self._log("角色全通，切到下一个角色", t[:80])
                return None
            moon_feather = "库拉蒂" in t or ("26张月亮" in t and "26张羽毛" in t)
            rules = dict(no_face="没有人物" in t)
            if moon_feather:
                rules["moon_feather"] = True
            self._write_character(rules)
            if state["last"] == "win":
                self._log("胜利返回角色页，等待挑战按钮响应")
                self._sleep(_POST_WIN_CHALLENGE_DELAY)
            self._log("点挑战")
            self._campaign_click(*FIX["挑战"], 5, action="挑战", retry=True)
            return None
        return "pilot"

    def _campaign_run(self):
        state = {"losses": 0, "errors": 0, "last": None, "tried": False}
        kicks = 0
        transient = 0
        mark = self._click_count
        moved = self.session.now()
        self._log("自动推关开始")
        while True:
            if self._click_count != mark:
                mark = self._click_count
                transient = 0
                kicks = 0
                moved = self.session.now()
            now = self.session.now()
            if now - moved >= self.idle_timeout:
                raise _Stop("长时间无进展（界面未识别或没有可点击的按钮），已停止")
            before = self._click_count
            try:
                action = self._campaign_body(state)
                if action == "pilot":
                    self._pilot_run()
                    if self._click_count != before:
                        kicks = 0
                    else:
                        kicks += 1
                        # The pilot spins internally on unknown pages; when it
                        # returns without a click, pause briefly so the idle
                        # deadline (rather than a hot loop) bounds retries.
                        self._sleep(_UNKNOWN_PAGE_POLL)
                    if kicks >= 120:
                        raise _Stop("长时间无可操作按钮，已停止")
                    continue
                if action in ("single_done", "all_cleared", "character_cleared"):
                    if self._unconfirmed is not None:
                        self._stop_unconfirmed()
                    return action
                if self._click_count == before:
                    kicks += 1
            except _Stop:
                raise
            except CardGameExit as exc:
                if _is_stop(exc) or _is_permanent(exc):
                    raise
                if self._unconfirmed is not None:
                    self._stop_unconfirmed()
                if self.claim_budget and self.claim_budget.pending:
                    raise _Stop("领奖中断，请检查待核记录") from exc
                if _is_transient(exc):
                    transient += 1
                    if transient > self.max_transient:
                        raise CardGameExit(_FOCUS_GIVE_UP) from exc
                    self._log("窗口/焦点暂不可用，重试", transient, str(exc))
                    self._sleep(1.5)
                    continue
                state["errors"] += 1
                self._log("本轮异常", state["errors"], str(exc))
                if state["errors"] >= self.max_errors:
                    raise CardGameExit(f"异常过多，已停止：{exc}") from exc
                self._sleep(2.0)
                continue
            except Exception as exc:
                # A disabled/finished task is a terminal cancellation from
                # ok-script, not a transient game error.  Swallowing it here
                # would leave this worker clicking with no current task for
                # the framework to stop on the next sleep.
                if is_task_cancel(exc):
                    raise
                if self._unconfirmed is not None:
                    self._stop_unconfirmed()
                if self.claim_budget and self.claim_budget.pending:
                    raise _Stop("领奖中断，请检查待核记录") from exc
                state["errors"] += 1
                self._log("本轮异常", state["errors"], repr(exc))
                if state["errors"] >= self.max_errors:
                    raise CardGameExit(f"异常过多，已停止：{exc}") from exc
                self._sleep(2.0)
                continue
            except KeyboardInterrupt:
                raise CardGameExit("用户已停止（F8）") from None
            if kicks >= 120:
                raise _Stop("长时间无可操作按钮，已停止")

    def run(self):
        """Run the configured mode.  Returns a status; raises CardGameExit."""
        if self.mode == "pilot":
            return self._pilot_run()
        return self._campaign_run()


__all__ = ["CardGameExit", "CardGameRunner", "FIX", "PLAY_BTN", "DISC_BTN"]
