"""Opt-in Peak Service cleanup funded by idle itinerary, under one claim ledger.

The pure ``CoffeeIdleRunner`` owns ordering and accounting.  ``CoffeeIdleUI`` is
only a foreground adapter around already-calibrated navigation, OCR and engine
APIs.  In particular, the runner never decides that a claim happened: only the
shared ``ClaimBudget`` receipt counter can authorize another round.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
import time
from unicodedata import normalize
import uuid
from typing import Protocol

from src.claim_budget import ClaimBudget, SingleClaimView


@dataclass(frozen=True)
class IdleBalance:
    current: int | None
    capacity: int
    reason: str = ""

    @property
    def usable(self):
        return (
            self.current is not None
            and self.capacity > 0
            and 0 <= self.current <= self.capacity
        )


@dataclass(frozen=True)
class IdleRound:
    dispatched: bool
    error: str = ""
    budget_pending: bool = False


class IdleUI(Protocol):
    def read_balance(self) -> IdleBalance: ...
    def run_peak(self, view: SingleClaimView) -> IdleRound: ...


def _idle_label_only(text):
    """Whether a box contains only the idle wording, not another label."""
    remainder = text.replace("空闲", "").replace("闲置", "").replace("行程", "")
    return not re.search(r"\w", remainder)


def parse_balance(boxes):
    """Read N/cap from OCR, accepting only one balance anchored by an idle label.

    No screen coordinates, capacity constant or reward cost are assumed.  The
    label may share a box with the number or be the nearest box to its left.
    """
    texts = []
    for b in boxes or ():
        raw = normalize("NFKC", str(getattr(b, "name", "") or ""))
        # Joining OCR whitespace can turn "220/1000 30" into 220/100030.  A
        # whitespace-separated second number is not a readable fraction.
        if re.search(r"\d\s+\d", raw):
            return IdleBalance(None, 0, "空闲行程数字之间存在不明确的空白")
        text = "".join(raw.split())
        if text:
            texts.append((text, float(b.x), float(b.y), float(b.width), float(b.height)))
    fractions = []
    for text, x, y, w, h in texts:
        for m in re.finditer(r"(\d{1,6})/(\d{1,6})(?!\d)", text):
            fractions.append((int(m.group(1)), int(m.group(2)), x, y, w, h,
                              "空闲" in text or "闲置" in text, text, m))
    if len(fractions) != 1:
        return IdleBalance(None, 0, "未找到唯一的空闲行程数字")
    anchored = [v for v in fractions if v[6]]
    cur, cap, x, y, w, h, is_anchored, text, match = fractions[0]
    remainder = text[:match.start()] + text[match.end():]
    if is_anchored:
        # The literal idle label may share the OCR box, but another label or
        # number in that same box must not be attributed to this value.
        if not _idle_label_only(remainder):
            return IdleBalance(None, 0, "空闲数字所在框含有其他标签或数字")
    if len(anchored) != 1:
        # A value on its own row is allowed only when exactly one idle label is
        # immediately left of it on that row.  Two values remain unreadable.
        if re.search(r"[^\W\d_]", remainder) or re.search(r"\d", remainder):
            return IdleBalance(None, 0, "数字与其他标签写在同一个识别框内")
        labels = [(text, lx, ly, lw, lh) for text, lx, ly, lw, lh in texts
                  if _idle_label_only(text)
                  and ("空闲" in text or "闲置" in text) and not re.search(r"\d", text)
                  and abs((ly + lh / 2) - (y + h / 2)) <= max(h, lh) / 2
                  and lx + lw <= x + max(h, lh) / 2
                  and x - (lx + lw) <= max(w, lw)]
        if len(labels) != 1:
            return IdleBalance(None, 0, "空闲行程标签与数字不唯一")
        anchored = [(cur, cap, x, y, w, h, True, text, match)]
    cur, cap, *_ = anchored[0]
    if cap <= 0 or cur < 0 or cur > cap:
        return IdleBalance(None, cap, "空闲行程数字超出上限")
    return IdleBalance(cur, cap)


class CoffeeIdleRunner:
    """At most one ledger-backed Peak claim per round, bounded by reads.

    Target is the balance to leave untouched.  There is deliberately no built-in
    unit cost: the real engine refuses insufficient energy, and after every
    confirmed round the next balance read is the authority for continuing.
    """

    def __init__(self, budget: ClaimBudget, ui: IdleUI, *, target: int,
                 max_rounds: int, run_id: str | None = None, log=None):
        if not isinstance(budget, ClaimBudget):
            raise TypeError("budget must be a shared ClaimBudget")
        if budget.group != "coffee":
            raise ValueError("budget must use group=coffee")
        if isinstance(target, bool) or not isinstance(target, int) or not 0 <= target < 1000:
            raise ValueError("target must be a non-negative integer")
        if isinstance(max_rounds, bool) or not isinstance(max_rounds, int) or not 1 <= max_rounds <= 99:
            raise ValueError("max_rounds must be from 1 to 99")
        self.budget = budget
        self.ui = ui
        self.target = target
        self.max_rounds = max_rounds
        # The budget owns confirmed claims. Its limit is the separate maximum
        # number of claims configured for the same Daily run; it must not be
        # mistaken for the maximum number of engine attempts.
        self.max_claims = budget.limit
        if not 1 <= self.max_claims <= 99:
            raise ValueError("budget limit must be from 1 to 99")
        self.run_id = run_id or uuid.uuid4().hex
        self.log = log or (lambda _message: None)
        self._starting_confirmed = int(budget.confirmed)
        self._since = time.time()
        self._starting_archived = self._ledger_confirmed()
        self.summary = {"rounds": 0, "confirmed": 0, "before": None,
                        "after": None, "skipped": "", "outcome": "failed",
                        "target": self.target, "max_rounds": self.max_rounds,
                        "max_claims": self.max_claims, "limit": self.max_rounds,
                        "ledger_confirmed": 0}

    def _confirmed(self):
        return int(self.budget.confirmed) - self._starting_confirmed

    def _ledger_confirmed(self):
        return self.budget.ledger.snapshot().confirmed_count("coffee", since=self._since)

    def run(self):
        if self.budget.blocked:
            self.summary["skipped"] = "咖啡领奖已有待核记录或账本损坏，未开始"
            self.summary["outcome"] = "blocked"
            return False
        before = self.ui.read_balance()
        self.summary["before"] = before.current
        self.summary["after"] = before.current
        if not before.usable:
            self.summary["skipped"] = before.reason or "无法读取空闲行程"
            self.summary["outcome"] = "read_failed"
            return False
        if self.target >= before.capacity:
            self.summary["skipped"] = (
                f"空闲保留值 {self.target} 不低于读取上限 {before.capacity}，无法清理"
            )
            self.summary["outcome"] = "invalid_target"
            return False
        if before.current <= self.target:
            self.summary["skipped"] = f"空闲 {before.current} 未高于保留值 {self.target}"
            self.summary["outcome"] = "below_target"
            return False
        current = before.current
        while True:
            if self.budget.blocked:
                self.summary["skipped"] = "咖啡组出现待核记录或账本损坏，未开始下一轮"
                self.summary["outcome"] = "blocked"
                return bool(self.summary["confirmed"])
            if not self.budget.remaining:
                self.summary["skipped"] = (
                    f"达到配置的领取上限 {self.max_claims}，空闲仍高于保留值"
                )
                self.summary["outcome"] = "limit_reached"
                break
            if self.summary["rounds"] >= self.max_rounds:
                self.summary["skipped"] = (
                    f"达到配置的轮数上限 {self.max_rounds}，空闲仍高于保留值"
                )
                self.summary["outcome"] = "limit_reached"
                break
            view = SingleClaimView(self.budget)
            round_no = self.summary["rounds"] + 1
            # Preserve the durable source/run; engine supplies kind/mode/round.
            self.budget.detail.update(source="coffee_idle", run_id=self.run_id, round=round_no)
            settled_before = int(self.budget.confirmed)
            self.log(f"空闲行程 {current}/{before.capacity}，保留 {self.target}，开始第 {round_no} 轮")
            self.summary["rounds"] = round_no
            result = self.ui.run_peak(view)
            settled = self._confirmed()
            archived = self._ledger_confirmed() - self._starting_archived
            self.summary["confirmed"] = settled
            self.summary["ledger_confirmed"] = archived
            previous = settled_before - self._starting_confirmed
            if self.budget.pending:
                self.summary["skipped"] = result.error or "领奖结果待核对"
                self.summary["outcome"] = "blocked"
                return bool(settled)
            if archived != settled:
                self.summary["skipped"] = (
                    f"运行回执 {settled} 与持久账本确认 {archived} 不一致，停止清理"
                )
                self.summary["outcome"] = "partial" if settled or archived else "failed"
                return bool(settled or archived)
            if settled != previous + 1:
                # One round grants exactly one claim. Zero means no receipt;
                # more than one means this single-round boundary was bypassed.
                self.summary["skipped"] = (
                    "本轮未见唯一的新领奖回执，停止清理" if settled == previous
                    else "本轮确认了多于一次领奖，停止清理"
                )
                self.summary["outcome"] = "partial" if settled else "failed"
                return bool(settled)
            if result.error:
                self.summary["skipped"] = result.error
                self.summary["outcome"] = "partial"
                return True
            if not view.spent or not result.dispatched:
                self.summary["skipped"] = "本轮领奖授权与已确认回执不一致，停止清理"
                self.summary["outcome"] = "partial"
                return True
            after = self.ui.read_balance()
            self.summary["after"] = after.current
            if not after.usable:
                self.summary["outcome"] = "partial"
                self.summary["skipped"] = after.reason or "领奖已确认，但无法重读空闲行程"
                break
            if after.current <= self.target:
                self.summary["outcome"] = "target_met"
                break
            if after.current >= current:
                self.summary["skipped"] = "本轮前后空闲行程未下降，停止清理"
                self.summary["outcome"] = "partial"
                break
            current = after.current
        return bool(self.summary["confirmed"])


class CoffeeIdleUI:
    """Real foreground adapter.  It adds no coordinates or OCR thresholds."""

    def __init__(self, task, session=None):
        self.task = task
        self._session = session
        self._frame = None

    def _new_session(self):
        if self._session is not None:
            return self._session
        from src.coffee.adapter import CoffeeSession
        return CoffeeSession(self.task)

    def _close(self, session, owned):
        if owned:
            session.close()

    READ_ATTEMPTS = 8
    READ_POLL_SECONDS = 0.25

    def _read(self, frame):
        # EstateReader's default OCR confidence; this is not an idle-layout
        # calibration.  Every sample must still carry the literal idle label.
        boxes = self.task.ocr(frame=frame, threshold=0.75) or ()
        return parse_balance(boxes)

    def _read_stable(self, session):
        previous = None
        for attempt in range(self.READ_ATTEMPTS):
            balance = self._read(session.screen())
            if balance.usable and balance == previous:
                return balance
            previous = balance if balance.usable else None
            if attempt + 1 < self.READ_ATTEMPTS:
                session.sleep(self.READ_POLL_SECONDS)
        return IdleBalance(None, 0, "空闲行程未出现连续两次一致的读数")

    def read_balance(self):
        """Use the calibrated workshop entry; no idle reading coords are invented."""
        from src.activity_nav import ensure_ready
        session = self._new_session()
        owned = self._session is None
        try:
            ensure_ready("coffee", session)
            return self._read_stable(session)
        finally:
            self._close(session, owned)

    def run_peak(self, view: SingleClaimView):
        from src.activity_nav import ensure_ready
        from src.coffee.adapter import CoffeeExit
        from src.coffee.adapter import CoffeeSession
        from src.coffee.engine import CoffeeEngine
        session = self._new_session()
        owned = self._session is None
        try:
            ensure_ready("coffee", session)
            engine = CoffeeEngine(session, return_after_claim=True)
            engine.claim_budget = view
            try:
                engine.run("peak")
            except CoffeeExit as exc:
                # A refused/aborted engine is not a fabricated receipt.  If it
                # dispatched before aborting, pending makes this a safe block.
                return IdleRound(
                    bool(view.spent), str(exc), bool(view.budget.pending),
                )
            if view.budget.pending:
                return IdleRound(bool(view.spent), "领奖结果待核对", True)
            return IdleRound(bool(view.spent))
        finally:
            self._close(session, owned)
