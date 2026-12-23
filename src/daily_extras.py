"""Optional sign-in and mailbox modules for Daily Automation.

Sign-in uses visible Chinese labels and its existing OCR flow.  The mailbox
uses calibrated visual evidence for its icon-only envelope shortcut and for
the enabled/disabled claim-all control, because OCR cannot distinguish the
greyed button from a bright one.  Both modules require repeated fresh readings
and verify the result before closing it.  Claim clicks are written to the
durable pending-charge ledger before they are sent (see ``src.daily_rewards``):
``daily_signin`` and ``daily_mail`` are separate blocking groups, so only the
module whose own record is unresolved is skipped.
"""

from src import keybindings
from src.daily_extras_reader import DailyExtrasReader
from src.daily_rewards import DailyRewardsRunner, RewardsError
from src.daily_rewards_reader import gray


class DailyExtrasRunner(DailyRewardsRunner):
    """Claim one ready sign-in card, then an explicit mailbox claim-all action."""

    SECTIONS = ("signin", "mail")
    SECTION_LABELS = {"signin": "开幕签到", "mail": "邮件"}
    CLAIM_KINDS = {"signin": "daily_signin", "mail": "daily_mail"}
    CLAIM_EVIDENCE = {
        "signin": "开幕签到领取：已获得浮层，或待领取卡片变为已领取/等待",
        "mail": "邮件一键领取：已获得浮层，或领取按钮连续两帧保持不可领取",
    }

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
        detect = self.reader.signin if kind == "signin" else self.reader.mail
        deadline = self._clock() + self.navigation_timeout
        clicked = None
        back_sent = False
        unknown_escape_done = False
        unknown_since = None
        missing_menu_since = None
        while self._clock() < deadline:
            self._check()
            image = self._capture()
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
                        f"The game menu is open but the {'activity' if kind == 'signin' else 'mail'} "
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
            f"Could not open the {'开幕签到' if kind == 'signin' else '邮件'} page; "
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
