"""Optional sign-in, mailbox and fourteen-day forecast modules for Daily Automation.

Sign-in uses visible Chinese labels and its existing OCR flow.  The mailbox
uses calibrated visual evidence for its icon-only envelope shortcut and for
the enabled/disabled claim-all control, because OCR cannot distinguish the
greyed button from a bright one.  Both modules require repeated fresh readings
and verify the result before closing it.  Claim clicks are written to the
durable pending-charge ledger before they are sent (see ``src.daily_rewards``):
``daily_signin`` and ``daily_mail`` are separate blocking groups, so only the
module whose own record is unresolved is skipped.

The optional fourteen-day forecast module follows the same ledger-first
contract with its own blocking group ``fourteen_day_forecast``.  It clicks at
most one explicit, unambiguous claim action per run and only settles on a
receipt or two stable frames showing the action gone.  Its page has no real
16:9 calibration yet (see ``src.daily_extras_reader``), so the shipped reader
never authorizes a click for it.
"""

from src import keybindings
from src.daily_extras_reader import DailyExtrasReader
from src.daily_rewards import (
    STOPPED_MESSAGE, DailyRewardsRunner, RewardsError, _is_stopped_error,
)
from src.daily_rewards_reader import gray
from src.pending_charges import PendingChargeError


class DailyExtrasRunner(DailyRewardsRunner):
    """Claim one ready sign-in card, an explicit mailbox claim-all, or the forecast."""

    SECTIONS = ("signin", "mail", "forecast")
    SECTION_LABELS = {"signin": "开幕签到", "mail": "邮件", "forecast": "十四日推演"}
    CLAIM_KINDS = {
        "signin": "daily_signin",
        "mail": "daily_mail",
        "forecast": "fourteen_day_forecast",
    }
    CLAIM_EVIDENCE = {
        "signin": "开幕签到领取：已获得浮层，或待领取卡片变为已领取/等待",
        "mail": "邮件一键领取：已获得浮层，或领取按钮连续两帧保持不可领取",
        "forecast": "十四日推演领取：已获得浮层，或待领取动作连续两帧为已领取/已消失",
    }
    ENTRY_NAMES = {"signin": "activity", "mail": "mail", "forecast": "fourteen-day forecast"}
    PAGE_NAMES = {"signin": "开幕签到", "mail": "邮件", "forecast": "十四日推演"}

    def __init__(self, session, reader=None, stability_timeout=15.0, poll=.35,
                 sections=None, report_unselected=True, clock=None,
                 navigation_timeout=60.0, unknown_grace=8.0, ledger=None):
        if reader is None:
            reader = DailyExtrasReader(task=getattr(session, "task", None))
        super().__init__(
            session, reader=reader, stability_timeout=stability_timeout, poll=poll,
            sections=sections, report_unselected=report_unselected, clock=clock,
            ledger=ledger,
        )
        self.navigation_timeout = float(navigation_timeout)
        self.unknown_grace = float(unknown_grace)
        # A missing menu label is retried briefly because OCR can miss text on
        # one loading frame, but ambiguity must still stop without input.
        self.menu_confirm_seconds = min(1.5, max(self.timeout, 0.05))

    # ---- navigation -------------------------------------------------
    def _confirmed_extra(self, read, reason):
        """Wait for a known page state to repeat; unknown is not a state."""
        deadline = self._clock() + self.timeout
        previous = None
        while self._clock() < deadline:
            self._check()
            value = read(self._capture())
            if value is not None and value.kind != "unknown":
                if value == previous:
                    return value
                previous = value
            else:
                previous = None
            self._wait(self.poll)
        raise RewardsError(reason, code="extras_unknown")

    def _open_extra(self, kind):
        """Reach a recognized page without toggling it closed during slow loads.

        A navigation click is sent at most once.  If the old menu or an
        unrecognizable loading frame remains afterwards, the runner keeps
        observing until the navigation deadline and never presses Esc or
        repeats the entry click.  A real failure therefore leaves the failed
        page on screen for the automatic diagnostic screenshot.
        """
        detect = {
            "signin": self.reader.signin,
            "mail": self.reader.mail,
            "forecast": self.reader.forecast,
        }[kind]
        deadline = self._clock() + self.navigation_timeout
        clicked = None
        back_sent = False
        unknown_escape_done = False
        unknown_since = None
        missing_menu_since = None
        while self._clock() < deadline:
            self._check()
            image = self._capture()
            if self._leave_instance(image):
                # The pause overlay was left and the world HUD is back.  The
                # Esc that opened the overlay must not count as "already
                # pressed": from the world it is what opens the main menu.
                clicked = None
                back_sent = False
                unknown_escape_done = False
                unknown_since = None
                missing_menu_since = None
                continue
            if detect(image) is not None:
                return
            now = self._clock()
            if self.reader.scene(image) == "got":
                self._dismiss_got()
                unknown_since = None
                missing_menu_since = None
                continue
            # Prefer the hub tab before testing the world HUD: newer clients can
            # keep the world keycaps visible underneath a full-screen hub.
            if kind == "signin" and clicked in (None, "entry"):
                tab = self.reader.signin_tab(image)
                if tab is not None:
                    self._click(*tab)
                    clicked = "tab"
                    unknown_since = None
                    missing_menu_since = None
                    self._wait(.6)
                    continue
            if self.reader.is_menu(gray(image)):
                unknown_since = None
                if clicked is not None:
                    # The navigation click may still be opening the page.
                    self._wait(self.poll)
                    continue
                point = self.reader.menu_entry(image, kind)
                if point is None:
                    if missing_menu_since is None:
                        missing_menu_since = now
                    if self._clock() - missing_menu_since < self.menu_confirm_seconds:
                        self._wait(self.poll)
                        continue
                    raise RewardsError(
                        f"The game menu is open but the {self.ENTRY_NAMES.get(kind, kind)} "
                        "entry was not unambiguous; stopped without input.",
                        code="extras_menu",
                    )
                missing_menu_since = None
                self._click(*point)
                clicked = "entry"
                self._wait(.6)
                continue
            missing_menu_since = None
            if clicked is None and self._is_world(image):
                unknown_since = None
                if back_sent:
                    # We already pressed Esc.  A slow menu transition must not
                    # turn into a second Esc that opens and closes it again.
                    self._wait(self.poll)
                    continue
                self._press(keybindings.key_for("back"))
                back_sent = True
                self._wait(.55)
                continue
            if clicked is not None or back_sent:
                # In-flight navigation: loading frames are not a reason to
                # cancel the page we just asked the game to open.
                self._wait(self.poll)
                continue
            # A genuinely unrelated panel gets one blind Esc after a grace
            # period.  It is never retried in a loop.
            if unknown_since is None:
                unknown_since = now
            if self._clock() - unknown_since < self.unknown_grace:
                self._wait(self.poll)
                continue
            if unknown_escape_done:
                break
            self._press(keybindings.key_for("back"))
            unknown_escape_done = True
            unknown_since = self._clock()
            self._wait(.55)
        raise RewardsError(
            f"Could not open the {self.PAGE_NAMES.get(kind, kind)} page; "
            "stopped without claiming.",
            code=f"{kind}_page",
        )

    # ---- 开幕签到 ---------------------------------------------------
    def _signin(self):
        self._check_pending("signin")
        self._note("Daily extras · 开幕签到 (daily sign-in)")
        self._open_extra("signin")
        before = self._confirmed_extra(
            self.reader.signin,
            "开幕签到 page was not confirmed twice; stopped without claiming.",
        )
        if before.kind == "ready":
            self._note("开幕签到 · claim the single 待领取 daily reward")
            self._claim("signin", "开幕签到 daily reward", *before.point)
            outcome = self._finish_signin(before)
        else:
            outcome = "already_done" if before.kind == "done" else "waiting"
        self.report.sections["signin"] = outcome
        self._ensure_home()

    def _finish_signin(self, before):
        deadline = self._clock() + max(self.timeout, 10.0)
        receipt = False
        while self._clock() < deadline:
            self._check()
            image = self._capture()
            if self.reader.scene(image) == "got":
                if not receipt:
                    self._verified("receipt_overlay", "已获得 shown after claiming 开幕签到")
                    receipt = True
                self._dismiss_got()
                continue
            after = self.reader.signin(image)
            if after is not None and after.kind in ("done", "waiting"):
                self._verified("signin_state_changed", "the ready 开幕签到 card changed state")
                self._note(f"开幕签到 · {before.kind} → {after.kind}")
                return "claimed"
            self._wait(self.poll)
        if receipt:
            # The receipt is stronger evidence than a small footer OCR read.
            return "claimed"
        raise RewardsError(
            "开幕签到 claim was not confirmed by a receipt or a changed card state; "
            "check it manually before the next run.",
            code="signin_unconfirmed",
        )

    # ---- 邮件 -------------------------------------------------------
    def _mail(self):
        self._check_pending("mail")
        self._note("Daily extras · 邮件 (mailbox claim-all only)")
        self._open_extra("mail")
        before = self._confirmed_extra(
            self.reader.mail,
            "Mailbox state was not confirmed twice; stopped without claiming.",
        )
        if before.kind == "ready":
            self._note("邮件 · " + before.label)
            self._claim("mail", before.label, *before.point)
            outcome = self._finish_mail()
        else:
            outcome = "already_done" if before.kind == "done" else "nothing_confirmed"
        self.report.sections["mail"] = outcome
        self._ensure_home()

    def _finish_mail(self):
        """Require a receipt or two unchanged frames with the claim action gone."""
        deadline = self._clock() + max(self.timeout, 10.0)
        previous = None
        while self._clock() < deadline:
            self._check()
            image = self._capture()
            if self.reader.scene(image) == "got":
                self._verified("receipt_overlay", "已获得 shown after mailbox claim-all")
                self._dismiss_got()
                return "claimed"
            after = self.reader.mail(image)
            if after is not None and after.kind in ("done", "idle"):
                if after == previous:
                    self._verified("claim_control_changed",
                                   f"mailbox claim control disappeared or became {after.kind}")
                    return "claimed"
                previous = after
            else:
                previous = None
            self._wait(self.poll)
        raise RewardsError(
            "邮件 claim-all was not confirmed by a receipt or a vanished claim control; "
            "no retry was made. Check the in-game mailbox before the next run.",
            code="mail_unconfirmed",
        )

    # ---- 十四日推演 -------------------------------------------------
    def _forecast(self):
        """Claim one explicit fourteen-day forecast reward, or record why not."""
        self._check_pending("forecast")
        self._note("Daily extras · 十四日推演 (fourteen-day forecast)")
        self._open_extra("forecast")
        before = self._confirmed_extra(
            self.reader.forecast,
            "十四日推演 page was not confirmed twice; stopped without claiming.",
        )
        if before.kind == "ready":
            self._note("十四日推演 · " + (before.label or "待领取"))
            record_id = self._claim_forecast(before)
            outcome = self._finish_forecast(before, record_id)
        else:
            outcome = "already_done" if before.kind == "done" else "waiting"
        self.report.sections["forecast"] = outcome
        self._ensure_home()

    def _withdraw_prepared(self, record_id):
        """Withdraw our own prepared record after a pre-click failure.

        ``False`` means the record could not be withdrawn (for example the
        dispatch mark did persist); it then keeps blocking this group and the
        caller reports the id for manual review.  Never archives manually.
        """
        try:
            return bool(self.ledger.withdraw(record_id))
        except (PendingChargeError, OSError):
            return False

    def _claim_forecast(self, before):
        """Persist the pending record first, then send exactly one claim click."""
        self._check()
        kind = self._raise_if_blocked(self._claim_kind("forecast"))
        # Re-read immediately before committing: the same single ready action
        # must still be on screen.  A changed or ambiguous frame sends nothing.
        current = self.reader.forecast(self._capture())
        if (current is None or current.kind != "ready"
                or current != before or current.point is None):
            raise RewardsError(
                "十四日推演页面在点击前已变化或不再明确；未点击，未登记待核记录。",
                code="forecast_changed",
            )
        px, py = int(current.point[0]), int(current.point[1])
        label = current.label or "待领取"
        try:
            record = self.ledger.begin(
                kind, task="AutoDailyTask",
                detail={"section": "forecast", "label": label, "point": [px, py]},
                expected={"evidence": self.CLAIM_EVIDENCE.get("forecast", "")},
                group=kind)
        except (PendingChargeError, OSError) as exc:
            snapshot = self.ledger.snapshot()
            if snapshot.corrupt or snapshot.blocking_for(kind):
                self._raise_if_blocked(kind)
            raise RewardsError(
                f"无法保存待核记录（{type(exc).__name__}）；未点击十四日推演。",
                code="pending_store") from exc
        record_id = record["id"]
        self.pending = record_id
        self._active_claim = {"section": "forecast", "label": label, "record_id": record_id}
        why = ""
        try:
            marked = self.ledger.mark_dispatched(record_id)
        except (PendingChargeError, OSError) as exc:
            marked = False
            why = f"（{type(exc).__name__}）"
        if not marked:
            if self._withdraw_prepared(record_id):
                self._active_claim = None
                raise RewardsError(
                    f"待核记录 {record_id} 未能记录派发状态；已在点击前撤回，未点击十四日推演。",
                    code="pending_store")
            raise RewardsError(
                f"待核记录 {record_id} 未能记录派发状态，也无法在点击前撤回{why}；"
                "已保持阻断、未点击十四日推演，请人工核对。",
                code="pending_store")
        try:
            self.session.click(px, py)
        except Exception as exc:
            self._uncertain(f"claim click raised {type(exc).__name__}")
            if _is_stopped_error(exc, self.session):
                raise RewardsError(STOPPED_MESSAGE, code="stopped") from exc
            raise RewardsError(
                f"十四日推演领取点击失败（{type(exc).__name__}）；待核记录 {record_id} "
                "保持待核，不重试。",
                code="send_error") from exc
        return record_id

    def _finish_forecast(self, before, record_id):
        """Settle only on a receipt overlay or two stable frames showing it done."""
        deadline = self._clock() + max(self.timeout, 10.0)
        previous = None
        while self._clock() < deadline:
            self._check()
            image = self._capture()
            if self.reader.scene(image) == "got":
                self._verified("receipt_overlay", "已获得 shown after claiming 十四日推演")
                self._note(f"十四日推演 · {before.kind} → receipt")
                self._dismiss_got()
                return "claimed"
            after = self.reader.forecast(image)
            if after is not None and after.kind == "done":
                if after == previous:
                    self._verified("forecast_state_changed",
                                   "the ready 十四日推演 action disappeared or became done")
                    self._note(f"十四日推演 · {before.kind} → {after.kind}")
                    return "claimed"
                previous = after
            else:
                previous = None
            self._wait(self.poll)
        raise RewardsError(
            f"十四日推演领取结果未确认：待核记录 {record_id} 保持待核；未重试、未再次点击，"
            "请先人工核对该记录。",
            code="forecast_unconfirmed",
        )
