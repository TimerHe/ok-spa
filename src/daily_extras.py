"""Optional activity-page and mailbox modules for Daily Automation.

The merged activity module replaces the former separate 开幕签到 and
十四日推演 steps.  From the open world it presses the remappable activity key
(F1 by default) to open 城中大事; from the main menu it clicks the single
城中大事 entry.  It reads explicit 待领取 labels from the reward grid and
claims them one at a time.  Already claimed, 待签到 and 明日可领 labels are
never clicked.

The mailbox uses calibrated visual evidence for its icon-only envelope
shortcut and for the enabled/disabled claim-all control, because OCR cannot
distinguish the greyed button from a bright one.  Both modules require
repeated fresh readings and verify the result before closing it.  Claim clicks
are written to the durable pending-charge ledger before they are sent (see
``src.daily_rewards``): ``daily_activity`` and ``daily_mail`` are separate
blocking groups, so only the module whose own record is unresolved is skipped.
A receipt immediately settles the current claim. Only a refreshed grid
can authorize another click. Without a receipt the target must change from
ready to claimed, not just move or disappear.
"""

from src import keybindings
from src.daily_extras_reader import ActivitySnapshot, DailyExtrasReader, same_activity_cell
from src.daily_rewards import (
    STOPPED_MESSAGE, DailyRewardsRunner, RewardsError, _is_stopped_error,
)
from src.daily_rewards_reader import gray
from src.pending_charges import PendingChargeError


def _same_done_cell(first, second):
    return all(same_activity_cell(a, b) for a in first for b in second)


def _same_cells(first, second, match=same_activity_cell):
    """Require a unique match both ways, allowing the existing 24px OCR jitter."""
    if len(first) != len(second):
        return False
    for source, targets in ((first, second), (second, first)):
        for point in source:
            if sum(match(point, other) for other in targets) != 1:
                return False
    return True


def _stable_extra(current, previous):
    if current != previous:
        return False
    return not isinstance(current, ActivitySnapshot) or (
        _same_cells(current.ready_points, previous.ready_points)
        and _same_cells(current.done_cells, previous.done_cells, _same_done_cell)
    )


def _activity_updated(before, after, receipt):
    """A smaller count alone cannot identify which card disappeared."""
    point = before.ready_points[0]
    if (len(after.ready_points) >= len(before.ready_points)
            or any(same_activity_cell(point, other) for other in after.ready_points)):
        return False
    others_match = _same_cells(before.ready_points[1:], after.ready_points)
    expected = before.done_cells + ((point,),)
    target_claimed = _same_cells(expected, after.done_cells, _same_done_cell)
    if receipt:
        # A receipt can cover several cards, and the remaining row may reflow.
        return not after.ready_points or others_match or target_claimed
    return others_match and target_claimed


class DailyExtrasRunner(DailyRewardsRunner):
    """Claim explicit activity-page rewards and an explicit mailbox claim-all."""

    SECTIONS = ("activity", "mail")
    SECTION_LABELS = {"activity": "活动页", "mail": "邮件"}
    CLAIM_KINDS = {
        "activity": "daily_activity",
        "mail": "daily_mail",
    }
    CLAIM_EVIDENCE = {
        "activity": "活动页领取：已获得浮层，或连续两帧确认目标卡从待领取变为已领取或已签到",
        "mail": "邮件一键领取：已获得浮层，或领取按钮连续两帧保持不可领取",
    }
    ENTRY_NAMES = {"activity": "activity", "mail": "mail"}
    PAGE_NAMES = {"activity": "活动页", "mail": "邮件"}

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
                if _stable_extra(value, previous):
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

        ``activity`` enters from the world with its remappable activity key or
        from the Esc menu with its single 城中大事 label.  ``mail`` keeps its
        existing Esc-menu envelope shortcut.
        """
        detect = {
            "activity": self.reader.activity,
            "mail": self.reader.mail,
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
            if detect(image) is not None:
                return
            now = self._clock()
            if self.reader.scene(image) == "got":
                self._dismiss_got()
                unknown_since = None
                missing_menu_since = None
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
            if clicked is None and not back_sent and self._is_world(image):
                unknown_since = None
                if kind == "activity":
                    # The world HUD can remain visible under a slow-loading hub,
                    # so mark the hotkey as spent before waiting for the page.
                    self._press(keybindings.key_for("activity"))
                    clicked = "hotkey"
                    self._wait(.6)
                else:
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

    # ---- 活动页（城中大事）------------------------------------------
    def _activity(self):
        """Claim every explicit 待领取 button on the activity page, one at a time."""
        self._check_pending("activity")
        self._note("Daily extras · 活动页 (activity claim rewards)")
        self._open_extra("activity")
        before = self._confirmed_extra(
            self.reader.activity,
            "活动页 was not confirmed twice; stopped without claiming.",
        )
        claimed = 0
        while before is not None and before.kind == "ready":
            point = before.ready_points[0]
            self._note(f"活动页 · 待领取 #{claimed + 1} ({point[0]}, {point[1]})")
            self._claim("activity", "活动页待领取", *point)
            record_id = (self._active_claim or {}).get("record_id", "")
            before = self._finish_activity(before, record_id)
            claimed += 1
        outcome = "claimed" if claimed else (
            "already_done" if before.kind == "done" else "waiting")
        self.report.sections["activity"] = outcome
        self._ensure_home()

    def _finish_activity(self, before, record_id):
        """Settle this claim separately from permission to click the next card."""
        deadline = self._clock() + max(self.timeout, 10.0)
        previous = None
        receipt = False
        while self._clock() < deadline:
            self._check()
            image = self._capture()
            if self.reader.scene(image) == "got":
                if not receipt:
                    self._check()
                    self._verified("receipt_overlay", "已获得 shown after claiming 活动页 reward")
                    self._note("活动页 · 待领取 → receipt")
                    receipt = True
                    self._dismiss_got()
                previous = None
            elif receipt and self._is_world(image):
                # The activity closed. There is nothing else to click here.
                return None
            else:
                after = self.reader.activity(image)
                if (after is not None and after.kind in ("ready", "done", "waiting")
                        and _stable_extra(after, previous)
                        and _activity_updated(before, previous, receipt)
                        and _activity_updated(before, after, receipt)):
                    self._check()
                    if not receipt:
                        self._verified("activity_state_changed", "the targeted card changed to claimed")
                        self._note("活动页 · 待领取 → claimed")
                    return after
                previous = after
            self._wait(self.poll)
        if receipt:
            raise RewardsError(
                "活动页已确认本次领取，但未确认刷新后的页面，未继续点击。",
                code="activity_refresh",
            )
        raise RewardsError(
            f"活动页领取结果未确认：待核记录 {record_id} 保持待核；未重试、未再次点击，"
            "请先人工核对。",
            code="activity_unconfirmed",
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
