"""One activity run, sharing the training ledger across restarts."""
from src.pending_charges import PendingChargeError, default_ledger


def valid_limit(value):
    return type(value) is int and 0 <= value <= 99


class ClaimBudget:
    def __init__(self, task, limit, stop, ledger=None, group=None, detail=None):
        self.limit = limit if valid_limit(limit) else 0
        self.remaining = self.limit
        self.confirmed = 0
        self.task = task
        self.stop = stop
        self.ledger = ledger if ledger is not None else default_ledger()
        self.group = group
        self.pending = None
        # Fixed detail shared by every attempt of this budget (source, run id...).
        self.detail = dict(detail or {})

    def _blocked(self, snapshot):
        """A corrupt ledger blocks everything; a record blocks only its group."""
        if self.group:
            return snapshot.blocked_for(self.group)
        return snapshot.blocked

    def preflight(self):
        """Check before navigation. begin() checks again immediately before input."""
        if self.remaining and self._blocked(self.ledger.snapshot()):
            raise self.stop("存在待核记录或文件损坏，请先核对，不启动新的领奖任务")

    @property
    def blocked(self) -> bool:
        """Read-only: does a pending record or a damaged ledger block this scope?"""
        return self._blocked(self.ledger.snapshot())

    def dispatch(self, click, *, kind="activity_reward", **detail):
        """Persist the plan, mark it dispatched, then click - never click first.

        If the ``dispatched`` mark cannot be written nothing is clicked and the
        prepared record is withdrawn (the attempt does not count).  An exception
        raised by ``click`` itself leaves the record dispatched: the outcome is
        unknown and needs a receipt or manual review.
        """
        if not self.remaining or self.pending:
            raise self.stop("领奖次数已用完或存在待核记录")
        try:
            merged = dict(self.detail)
            merged.update(detail)
            merged.update(limit=self.limit, attempt=self.limit - self.remaining + 1)
            self.pending = self.ledger.begin(kind, task=self.task, detail=merged,
                                             group=self.group)["id"]
        except (PendingChargeError, OSError) as exc:
            raise self.stop("无法登记领奖，请检查待核记录") from exc
        try:
            marked = self.ledger.mark_dispatched(self.pending)
        except (PendingChargeError, OSError) as exc:
            raise self.stop(self._discard_unsent("保存领奖状态失败，请核对待核记录")) from exc
        if not marked:
            self.pending = None
            raise self.stop("领奖状态未保存，未发送点击")
        self.remaining -= 1
        click()

    def _discard_unsent(self, message):
        """Withdraw a prepared record after the mark failed; nothing was sent."""
        try:
            if self.ledger.withdraw(self.pending):
                self.pending = None
                return "保存领奖状态失败，未发送点击，本次次数未扣除"
        except (PendingChargeError, OSError):
            pass
        return message

    def received(self):
        try:
            if not self.pending or not self.ledger.settle(self.pending):
                raise self.stop("无法核销领奖，请检查待核记录")
        except (PendingChargeError, OSError) as exc:
            raise self.stop("保存领奖回执失败，请核对待核记录") from exc
        self.pending = None
        self.confirmed += 1

    def with_pending(self, message):
        """Append the open pending-record id to a user-facing exit message."""
        if self.pending and self.pending not in message:
            separator = "" if message.endswith("。") else " " if message.endswith(".") else "。"
            return f"{message}{separator}请核对待核记录 {self.pending}"
        return message

    def check_complete(self):
        if self.pending:
            raise self.stop(f"领奖结果不明，请核对待核记录 {self.pending}")


class SingleClaimView:
    """Per-round view over a cumulative :class:`ClaimBudget`: one claim at most.

    An engine that keeps calling ``remaining``/``dispatch``/``received`` against
    this view sees at most one available attempt: ``dispatch`` spends the view
    before delegating, so after the single click ``remaining`` is already 0 and
    the engine ends its round after ``received()`` confirms it.  The view never
    keeps its own counts - ``limit``, ``confirmed``, ``pending`` and the ledger
    stay on the underlying budget, the only accounting owner.

    Creating a view is refused while the budget still has an unconfirmed charge
    or no quota left, so a second round cannot start before the first is closed.
    """

    def __init__(self, budget: ClaimBudget):
        if not isinstance(budget, ClaimBudget):
            raise TypeError("budget must be a ClaimBudget")
        if budget.pending:
            raise budget.stop(f"上一笔领取尚未确认，请核对待核记录 {budget.pending}")
        if not budget.remaining:
            raise budget.stop("领奖次数已用完，未创建新的单次领取授权")
        self.budget = budget
        self.spent = False

    @property
    def limit(self):
        return self.budget.limit

    @property
    def remaining(self):
        return 0 if self.spent else min(1, self.budget.remaining)

    @property
    def confirmed(self):
        return self.budget.confirmed

    @property
    def pending(self):
        return self.budget.pending

    @property
    def group(self):
        return self.budget.group

    @property
    def ledger(self):
        return self.budget.ledger

    @property
    def blocked(self):
        return self.budget.blocked

    def preflight(self):
        self.budget.preflight()

    def dispatch(self, click, *, kind="activity_reward", **detail):
        """Spend this view, then delegate the one attempt to the budget."""
        if self.spent:
            raise self.budget.stop("本次单次授权已使用，不能再次领取")
        self.spent = True
        return self.budget.dispatch(click, kind=kind, **detail)

    def received(self):
        if not self.spent:
            raise self.budget.stop("本次单次授权尚未使用，无法确认领取")
        return self.budget.received()

    def with_pending(self, message):
        return self.budget.with_pending(message)

    def check_complete(self):
        self.budget.check_complete()
