"""Pure state and verification rules for the City Estate ordinary-income flow.

The controller never holds a mouse or a keyboard. It reads immutable snapshots
and returns one small action at a time; the task is responsible for confirming
that fresh frame and performing that action.
"""
from dataclasses import dataclass, field

HOME = "HOME"
MENU = "MENU"
CITY = "CITY"
ESTATE = "ESTATE"
REPORT = "ASSIST_REPORT"
UNKNOWN = "UNKNOWN"

ESC = "Esc"
INCOME = "当前可领取"
ASSIST = "协助完成，可领取奖励"
ONE_KEY = "一键协助"

ASSIST_CLICK_ATTEMPTS = 3
ASSIST_RETRY_DELAY = 1.5

EMPTY = (None, None)


def pair(values):
    return " / ".join("?" if value is None else f"{value:,}" for value in values)


def clock(seconds):
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


def delta(before, after):
    """Per-column balance change, or EMPTY when either reading is incomplete."""
    if None in before.balance + after.balance:
        return EMPTY
    return tuple(b - a for a, b in zip(before.balance, after.balance))


@dataclass(frozen=True)
class EstateView:
    """One page snapshot. Missing values stay None and are never guessed."""

    page: str = UNKNOWN
    amount: tuple = EMPTY
    rate: tuple = EMPTY
    balance: tuple = EMPTY
    available: bool = False
    cooldown: int | None = None
    conflict: bool = False

    @property
    def ready(self):
        return (self.available and self.cooldown is None and not self.conflict
                and None not in self.amount + self.rate
                and any(self.amount) and any(self.rate))

    def describe(self):
        return (f"ordinary income {pair(self.amount)}"
                f" ({pair(self.rate)}/min), balance {pair(self.balance)}")


@dataclass(frozen=True)
class EstateReading:
    """A page snapshot plus click points proven unique on that same frame."""

    view: EstateView
    buttons: dict = field(default_factory=dict)
    reason: str = ""


@dataclass(frozen=True)
class EstateAction:
    """An action whose target must be revalidated on a fresh frame before input."""

    kind: str  # "key" or "click"
    target: str
    point: tuple | None = None
    source: str = UNKNOWN

    @property
    def recovery(self):
        """A blind back key sent while no page could be recognized at the start."""
        return self.kind == "key" and self.source == UNKNOWN


class EstateSession:
    """Only accept two compatible frames (with a sane cooldown) as a stable view.

    Ordinary income keeps accruing and the wallet can tick while we look at it,
    so ``amount`` and ``balance`` values are deliberately not part of the
    stability key.  Their completeness, the rate and the claim state are:
    a transient OCR miss or a changed saving plan still invalidates the frame.
    """

    def __init__(self):
        self.last = None
        self.last_time = None

    def reset(self):
        self.last = None
        self.last_time = None

    @staticmethod
    def _identity(view):
        return (view.page, view.rate,
                tuple(value is not None for value in view.amount),
                any(value is not None and value > 0 for value in view.amount),
                tuple(value is not None for value in view.balance),
                view.available, view.cooldown is None, view.conflict)

    def feed(self, view, now):
        prev = self.last
        elapsed = now - self.last_time if self.last_time is not None else 0.0
        self.last = view
        self.last_time = now
        if view.page == UNKNOWN or prev is None or prev.page != view.page:
            return False
        if self._identity(prev) != self._identity(view):
            return False
        if prev.cooldown is not None and view.cooldown is not None:
            change = prev.cooldown - view.cooldown
            if change < 0 or change > elapsed + 1.5:
                return False
        return True


class EstateRun:
    """Single-pass ordinary-income controller.

    The income click is never retried: after it the only accepted results are an
    exact receipt or an explicit stop. Only the two assist clicks are repeated,
    at a fixed delay and a bounded number of attempts, while their source page
    still shows the same target after a stable reading. Every action invalidates
    the stability session so only frames captured after that action can drive
    the next step.
    """

    def __init__(self, now, *, navigate_timeout=30.0, step_timeout=10.0,
                 loading_timeout=60.0, read_only=False, accept_one_extra=False,
                 recover_after=3.0, assist_click_attempts=ASSIST_CLICK_ATTEMPTS,
                 assist_retry_delay=ASSIST_RETRY_DELAY):
        self.session = EstateSession()
        self.navigate_timeout = float(navigate_timeout)
        self.step_timeout = float(step_timeout)
        self.loading_timeout = float(loading_timeout)
        self.recover_after = float(recover_after)
        self.assist_click_attempts = max(1, int(assist_click_attempts))
        self.assist_retry_delay = max(0.0, float(assist_retry_delay))
        self.read_only = read_only
        self.accept_one_extra = accept_one_extra
        self.expected = HOME
        self.deadline = float(now) + self.navigate_timeout
        self.loading_deadline = float(now) + self.loading_timeout
        self._last_tick = None
        self._unreadable_since = None
        self.returning = False
        self.finished = False
        self.home = False
        self.pending = None
        self.assist_pending = None
        self.assist_done = False
        self.assist_attempts = 0
        self.assist_retry_at = 0.0
        self.before = None
        self.after = None
        self.confirmed = False
        self.outcome = None
        self.notes = []

    def _send(self, action):
        self.session.reset()
        return action

    def accept_fresh_claim(self, view):
        """Revalidate a claim on a brand-new frame and adopt it as the preview.

        The amount may have ticked up and the wallet may have changed since the
        stable reading.  The claim must still be ready with the same rate and a
        complete balance; the fresh snapshot is what the receipt uses.
        """
        old = self.before
        if (old is None or old.page != ESTATE or view.page != ESTATE
                or not old.ready or not view.ready or view.rate != old.rate
                or None in view.balance):
            return False
        self.before = view
        if view != old:
            self.notes.append("Preview refreshed immediately before the claim: "
                              f"{old.describe()} -> {view.describe()}.")
        return True

    def _leave(self, now):
        self.returning = True
        self.expected = CITY
        self.deadline = float(now) + self.step_timeout
        return self._send(EstateAction("key", ESC, source=ESTATE))

    def _finish(self, outcome, note=None):
        self.finished = True
        self.outcome = outcome
        if note:
            self.notes.append(note)
        return None

    def _finish_leave(self, outcome, note, now):
        self.outcome = outcome
        if note:
            self.notes.append(note)
        return self._leave(now)

    def _open_assist_report(self, reading, now):
        point = reading.buttons.get(ASSIST)
        if point is None:
            return self._finish("no_button", "The claimable assist prompt had no unique circular "
                                 "button beside it on the estate page; no click was sent.")
        self.assist_pending = ASSIST
        self.expected = REPORT
        self.deadline = float(now) + self.step_timeout
        self.assist_attempts = 1
        self.assist_retry_at = float(now) + self.assist_retry_delay
        return self._send(EstateAction("click", ASSIST, point, ESTATE))

    def _one_key_assist(self, reading, now):
        point = reading.buttons.get(ONE_KEY)
        if point is None:
            return self._finish("no_button", "'一键协助' was not a unique target on the assist "
                                 "report; no click was sent.")
        self.assist_pending = ONE_KEY
        self.expected = ESTATE
        self.deadline = float(now) + self.step_timeout
        self.assist_attempts = 1
        self.assist_retry_at = float(now) + self.assist_retry_delay
        return self._send(EstateAction("click", ONE_KEY, point, REPORT))

    def _retry_assist_click(self, reading, stable, now):
        """Retry a lost assist click only while its unchanged source page proves it."""
        if not stable or self.assist_pending not in (ASSIST, ONE_KEY):
            return None
        if self.assist_pending == ASSIST:
            source, label = ESTATE, ASSIST
        else:
            source, label = REPORT, ONE_KEY
        point = reading.buttons.get(label)
        if reading.view.page != source or point is None:
            return None
        if now < self.assist_retry_at:
            return None
        if self.assist_attempts >= self.assist_click_attempts:
            return self._finish(
                "assist_click_failed",
                f"'{label}' was still shown after {self.assist_attempts} click attempts; "
                "the click did not take effect, so the task stopped without further retries.")
        self.assist_attempts += 1
        self.assist_retry_at = float(now) + self.assist_retry_delay
        self.deadline = float(now) + self.step_timeout
        self.notes.append(
            f"'{label}' was still shown after click attempt {self.assist_attempts - 1}; "
            f"retrying the click (attempt {self.assist_attempts} of "
            f"{self.assist_click_attempts}).")
        return self._send(EstateAction("click", label, point, source))

    def _after_receipt(self, reading, now):
        """Handle the optional assist reward before leaving a verified claim."""
        if reading.buttons.get(ASSIST) is not None:
            self.notes.append("The assist reward was claimable after the verified income claim; "
                              "opening the assist report.")
            return self._open_assist_report(reading, now)
        return self._leave(now)

    def abort(self, outcome="aborted", note=None):
        """Task-side pre-input check failed; no input was sent."""
        self.pending = None
        return self._finish(outcome, note)

    def _click_or_stop(self, reading, label, expected, now):
        point = reading.buttons.get(label)
        if point is None:
            return self._finish("no_button", f"'{label}' was not a unique target on the "
                                 f"{reading.view.page} page; no click was sent.")
        self.expected = expected
        self.deadline = float(now) + self.step_timeout
        return self._send(EstateAction("click", label, point, reading.view.page))

    def _failure_view(self, view, now):
        if view.conflict:
            return self._finish("state_conflict",
                                "The estate page showed conflicting claim labels; no click was sent.")
        if view.cooldown is not None:
            if self.read_only:
                return self._finish_leave(
                    "read_only", "Read-only preview: ordinary income is on cooldown "
                    f"{clock(view.cooldown)}; {view.describe()}.", now)
            outcome = "skipped"
            note = f"Ordinary income is on cooldown {clock(view.cooldown)}; skipped without claiming."
        elif not view.ready:
            outcome = "not_ready"
            note = "Ordinary income is not ready or its income/rate reading is incomplete; no claim."
        elif None in view.balance:
            outcome = "incomplete"
            note = "The pre-claim balance was incomplete; no claim."
        else:
            return None
        return self._finish_leave(outcome, note + " " + view.describe() + ".", now)

    def tick(self, reading, now):
        """Consume one fresh reading and return at most one action to perform."""
        if self.finished:
            return None
        view = reading.view
        prev = self.session.last
        stable = self.session.feed(view, now)
        elapsed = 0.0 if self._last_tick is None else max(0.0, float(now) - self._last_tick)
        self._last_tick = float(now)

        # A run may start while the main menu is already open.
        if stable and self.expected == HOME and not self.returning and view.page == MENU:
            self.expected = MENU

        if view.page != self.expected:
            retry = self._retry_assist_click(reading, stable, now)
            if retry is not None or self.finished:
                return retry
            # Loading screens, cutscenes and page transitions are not a stuck
            # step: they pause the step clock and are bounded by the separate
            # loading budget, which restarts whenever the expected page is read.
            self.deadline += elapsed
            if now >= self.loading_deadline:
                return self._finish_loading()
            return self._recover(reading, now)

        self.loading_deadline = float(now) + self.loading_timeout
        self._unreadable_since = None

        if now >= self.deadline:
            if self.pending:
                return self._finish("unconfirmed",
                                    "Receipt not confirmed before the timeout. Stopped; no retry was made.")
            if self.assist_pending == ASSIST:
                return self._finish("timeout", "Timed out before confirming the assist report page; stopped.")
            if self.assist_pending == ONE_KEY:
                return self._finish("timeout", "Timed out before confirming the estate page after "
                                    "the assist report; stopped.")
            if self.returning:
                text = ("Ordinary-income receipt was verified, but returning to the main screen "
                        "was not confirmed." if self.confirmed
                        else "Could not confirm return to the main screen.")
                self.finished = True
                self.notes.append(text)
                return None
            return self._finish("timeout", f"Timed out before confirming the {self.expected} page; stopped.")

        if not stable:
            return None

        if self.returning:
            if view.page == HOME:
                self.home = True
                self.finished = True
                if self.outcome is None:
                    self.outcome = "returned"
                return None
            if view.page == CITY:
                self.expected = MENU
                self.deadline = float(now) + self.step_timeout
                return self._send(EstateAction("key", ESC, source=CITY))
            if view.page == MENU:
                self.expected = HOME
                self.deadline = float(now) + self.step_timeout
                return self._send(EstateAction("key", ESC, source=MENU))
            return None

        if view.page == HOME:
            self.expected = MENU
            self.deadline = float(now) + self.step_timeout
            return self._send(EstateAction("key", ESC, source=HOME))
        if view.page == MENU:
            return self._click_or_stop(reading, "城中动向", CITY, now)
        if view.page == CITY:
            return self._click_or_stop(reading, "地产", ESTATE, now)
        if view.page == REPORT:
            return self._one_key_assist(reading, now)

        if self.pending == INCOME:
            return self._verify(reading, prev, now)
        if self.assist_pending == ONE_KEY:
            self.assist_pending = None
            self.assist_done = True
            self.notes.append("Clicked '一键协助' on the assist report and returned to the estate page.")
            return self._leave(now)

        failure = self._failure_view(view, now)
        if failure is not None:
            return failure
        if self.finished:
            return None
        if self.read_only:
            return self._finish_leave(
                "read_only", "Read-only preview: ordinary income is claimable; "
                f"{view.describe()}. Nothing was submitted.", now)

        point = reading.buttons.get(INCOME)
        if point is None:
            return self._finish("no_button", "'当前可领取' was not a unique target inside its button "
                                "region; no click was sent.")
        self.before = view
        self.pending = INCOME
        self.expected = ESTATE
        self.deadline = float(now) + self.step_timeout
        return self._send(EstateAction("click", INCOME, point, ESTATE))

    def _finish_loading(self):
        """Stop after the loading/transition budget ran out without the expected page."""
        self.notes.append(f"No readable {self.expected} page for {self.loading_timeout:g}s "
                          "while waiting for loading or a page transition.")
        if self.pending:
            return self._finish("unconfirmed",
                                "Receipt not confirmed before the timeout. Stopped; no retry was made.")
        if self.assist_pending == ASSIST:
            return self._finish("timeout", "Timed out before the assist report became readable; stopped.")
        if self.assist_pending == ONE_KEY:
            return self._finish("timeout", "Timed out before the estate page returned after the "
                                "assist report; stopped.")
        if self.returning:
            text = ("Ordinary-income receipt was verified, but returning to the main screen "
                    "was not confirmed." if self.confirmed
                    else "Could not confirm return to the main screen.")
            self.finished = True
            self.notes.append(text)
            return None
        return self._finish("timeout", f"Timed out before confirming the {self.expected} page; stopped.")

    def _recover(self, reading, now):
        """Back out of a screen that never becomes readable, at the start only.

        The game may be left on an unknown popup or page when the task starts.
        A blind Esc is sent after ``recover_after`` seconds without a readable
        expected page; it repeats until the screen becomes recognizable or the
        loading budget runs out.
        """
        if self.returning or self.expected != HOME:
            self._unreadable_since = None
            return None
        if self._unreadable_since is None:
            self._unreadable_since = float(now)
            return None
        if now - self._unreadable_since < self.recover_after:
            return None
        self._unreadable_since = float(now)
        return self._send(EstateAction("key", ESC, source=UNKNOWN))

    def _verify(self, reading, prev, now):
        view = reading.view
        old = self.before
        change = delta(old, view)
        cd = view.cooldown
        exact = (view.amount == (0, 0) and not view.available and not view.conflict
                 and cd is not None and cd > 0 and view.rate == old.rate
                 and change == old.amount)
        if exact:
            self.notes.append(
                f"Ordinary income {pair(old.amount)} cleared; balance {pair(old.balance)} -> "
                f"{pair(view.balance)}, matching the preview; cooldown {clock(cd)}.")
            self.pending = None
            self.after = view
            self.confirmed = True
            self.outcome = "verified"
            return self._after_receipt(reading, now)

        one_extra = (all(value and value > 0 for value in old.amount)
                     and None not in change
                     and view.amount == (0, 0) and not view.available and not view.conflict
                     and view.rate == old.rate
                     and cd is not None and cd > 0
                     and prev is not None and prev.cooldown is not None and cd < prev.cooldown
                     and sum(change) == sum(old.amount) + 1
                     and all(d == a or (d == a + 1 and r > 0)
                             for d, a, r in zip(change, old.amount, old.rate)))
        if one_extra and self.accept_one_extra:
            self.notes.append(
                f"Ordinary income {pair(old.amount)} cleared; balance {pair(old.balance)} -> "
                f"{pair(view.balance)} (change {pair(change)}): one column is +1, accepted by config; "
                f"cooldown {clock(cd)}.")
            self.pending = None
            self.after = view
            self.confirmed = True
            self.outcome = "verified"
            return self._after_receipt(reading, now)
        if one_extra:
            return self._finish(
                "unconfirmed",
                f"Receipt differs from the preview by one extra in one column ({pair(change)}). "
                "It was not accepted as verified; stopped and no retry was made.")
        return None

    def report(self, scope="foreground game window"):
        lines = ["City Estate · " + scope, *self.notes]
        if self.home:
            lines.append("Returned to the main screen.")
        elif self.confirmed:
            lines.append("Receipt verified; main screen return was not confirmed.")
        else:
            lines.append("Main screen return was not confirmed.")
        return "\n".join(lines)

    @property
    def succeeded(self):
        return self.outcome in ("verified", "read_only", "skipped", "not_ready")
