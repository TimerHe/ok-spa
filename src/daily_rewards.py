"""Foreground claim runner for the daily reward pages ported from ok-sp.

The runner only touches confirmed, free rewards that are visible on the live
page:

* 城中漫游 (F2 → 城中漫游 tab): completed task rows whose 领取 button and points
  badge are visible, then activity tiers 20–100 whose gift icon carries a red
  dot.  The 100-point tick ends the scan even above 100 activity.
* 侦探行令 (Esc menu → 侦探行令): 纪事 / 行录 one-click reward, and only while the
  tab shows its red dot.  Level-up overlays are dismissed; nothing is bought.
* 阶段计划 (Esc menu → 阶段计划): a stage reward whose claim button carries a
  red dot.

Each section can be enabled or disabled independently; disabled sections are
never opened or touched.  It never buys levels, unlocks passes, confirms a
purchase/choice dialog, runs dungeons, coffee shifts or consumables.  A claim
whose receipt cannot be confirmed ends that section as failed and the runner
still tries to return to the world HUD before the next section.  Every click
re-checks stop/foreground first.

Every claim click is recorded in the durable pending-charge ledger
(``src.pending_charges``) *before* it is sent: begin (persist the prepared
record) -> mark dispatched (persist the ``dispatched`` phase) -> click.  Only
a verified receipt (``_verified``) archives the record; an unknown outcome
leaves it pending across restarts and blocks only the same claim kind
(``CLAIM_KINDS`` maps each section to its risk group).  Unrelated sections and
unrelated task groups keep running.
"""
from dataclasses import dataclass, field
import time

from src import dungeon_pause, keybindings
from src.click_timing import (
    CLICK_AFTER_SLEEP as REWARD_CLICK_AFTER_SLEEP,
    CLICK_HOLD_SECONDS as REWARD_CLICK_HOLD_SECONDS,
    CLICK_HOVER_SECONDS as REWARD_CLICK_HOVER_SECONDS,
)
from src.daily_rewards_reader import (HEIGHT, PASS, WIDTH, RewardsReader,
                                      gray, normalize_frame)
from src.estate import HOME
from src.input_timing import KEY_HOLD_SECONDS
from src.runtime_clock import active_monotonic, wait_while_paused
from src.task_control import is_task_cancel, task_is_disabled
from src.frame_geometry import geometry_of, map_reference_point
from src.pending_charges import PendingChargeError, default_ledger


STOPPED_MESSAGE = "The task was stopped; no further input was sent."


def _is_stopped_error(error, session):
    """Recognise both ok-script cancellation and a runner's normalised stop."""
    return (is_task_cancel(error) or getattr(error, "code", "") == "stopped"
            or task_is_disabled(getattr(session, "task", None)))


class RewardsError(RuntimeError):
    """A confirmed-input safety stop; ``code`` classifies the report outcome."""

    def __init__(self, message, code="unconfirmed"):
        super().__init__(message)
        self.code = code


@dataclass
class RewardsReport:
    outcome: str = "unknown"          # completed | partial | failed | blocked | stopped
    reason: str = ""
    returned_home: bool = False
    claim_confirmed: bool = False
    notes: list[str] = field(default_factory=list)
    sections: dict[str, str] = field(default_factory=dict)
    # Per-section error text for the daily-plan hover badge; not every runner
    # failure is attributable to a single selected section.
    reasons: dict[str, str] = field(default_factory=dict)


class TaskRewardsSession:
    """Adapt a BaseTask (AutoDailyTask) to the small session surface the runner needs.

    Required task methods: ``next_frame``, ``move_relative``, ``click_relative``,
    ``send_key``, ``sleep``, ``exit_is_set``, ``_is_foreground`` and optionally
    ``log_info``.
    """

    # ok's default click settles only 20 ms over the target and holds the
    # button for 20 ms.  The game UI is polled by its own render loop, so on
    # a heavy page (Stage Plan card strip) such a short press can fall between
    # two frames and be lost.  Hover, hold and post-click waits are all kept
    # comfortably above one slow frame.
    CLICK_HOVER_SECONDS = REWARD_CLICK_HOVER_SECONDS
    CLICK_HOLD_SECONDS = REWARD_CLICK_HOLD_SECONDS
    CLICK_AFTER_SLEEP = REWARD_CLICK_AFTER_SLEEP
    # F and Esc are single decisions: a press the game never samples costs a
    # whole step, so they are held far longer than ok's 20 ms default.
    KEY_HOLD_SECONDS = KEY_HOLD_SECONDS

    def __init__(self, task):
        self.task = task
        self._frame_geometry = None

    def set_frame_geometry(self, geometry):
        self._frame_geometry = geometry

    def capture(self):
        return self.task.next_frame()

    def click(self, x, y):
        rx, ry = map_reference_point(x, y, (WIDTH, HEIGHT), self._frame_geometry)
        self.task.move_relative(rx, ry)
        self.sleep(self.CLICK_HOVER_SECONDS)
        self.task.click_relative(rx, ry, down_time=self.CLICK_HOLD_SECONDS,
                                 after_sleep=self.CLICK_AFTER_SLEEP)

    def press(self, key):
        self.task.send_key(key, down_time=self.KEY_HOLD_SECONDS, after_sleep=0.35)

    def scroll(self, x, y, count):
        sx, sy = map_reference_point(x, y, (WIDTH, HEIGHT), self._frame_geometry)
        self.task.scroll_relative(sx, sy, count)

    def sleep(self, seconds):
        self.task.sleep(seconds)

    def stopped(self):
        # The page's stop button calls task.disable() and unpause(); it does
        # not set the executor's process exit event.  Treat either as a stop.
        return task_is_disabled(self.task) or bool(self.task.exit_is_set())

    def foreground(self):
        # A focus pause is temporary.  Do not turn it into a terminal claim
        # error: wait until the controller resumes (or the task is stopped).
        if not wait_while_paused(self.task):
            return False
        return bool(self.task._is_foreground())

    def input_ready(self, *, owned_controls=()):
        """Ask the task's shared input guard (stop / foreground / keys held)."""
        probe = getattr(type(self.task), "_input_guard_check", None)
        if probe is None:
            return True, "", ""
        if owned_controls:
            decision = probe(self.task, owned_controls=owned_controls)
        else:
            decision = probe(self.task)
        return decision.ok, decision.code, decision.detail

    def world_hint(self, frame):
        """Let the calibrated estate OCR confirm the world HUD when keycaps differ."""
        reader = getattr(self.task, "_reader", None)
        if reader is None:
            return False
        try:
            return reader.read(frame=frame).view.page == HOME
        except Exception:
            return False

    def log(self, text):
        try:
            self.task.log_info(text)
        except Exception:
            pass

    def save_diagnostic(self, frame, section, *, code="", error="", details=None):
        """Persist a masked failure frame without relying on ok's async queue."""
        from src.daily_diagnostics import save_failure_diagnostic
        return save_failure_diagnostic(
            frame, section, code=code, error=error, details=details)

    def save_failure_screenshot(self, frame, section, *, code="", error="", details=None):
        """Save the annotated, exportable failure screenshot for a daily runner."""
        task = getattr(self, "task", None)
        capture = getattr(task, "capture_failure", None)
        if not callable(capture):
            return None
        payload = {"section": str(section), "runner_code": str(code or "")}
        if details is not None:
            payload["diagnostics"] = details
        return capture(
            error,
            code=f"{section}_{code or 'failed'}",
            error=error,
            frame=frame,
            details=payload,
        )


class DailyRewardsRunner:
    """Drive 城中漫游 → 侦探行令 → 阶段计划 on a foreground 16:9 game window."""

    SECTIONS = ("roam", "pass", "plan")
    SECTION_LABELS = {"roam": "城中漫游", "pass": "侦探行令", "plan": "阶段计划"}
    #: Pending-charge ledger kind (also the blocking group) per section.
    CLAIM_KINDS = {"roam": "daily_roam", "pass": "daily_pass", "plan": "daily_plan"}
    CLAIM_EVIDENCE = {
        "roam": "城中漫游任务/活跃度领取：已获得浮层、领取按钮消失或活跃度档位已领取标记",
        "pass": "侦探行令一键收取：已获得浮层、升级浮层或对应页签红点消失",
        "plan": "阶段计划领取：已获得浮层或红点领取按钮消失",
    }

    def __init__(self, session, reader=None, stability_timeout=7.0, poll=0.13, sections=None,
                 report_unselected=True, clock=None, ledger=None):
        self.session = session
        self.reader = reader if reader is not None else RewardsReader(
            task=getattr(session, "task", None))
        self.timeout = float(stability_timeout)
        self.poll = float(poll)
        if sections is None:
            chosen = self.SECTIONS
        else:
            requested = tuple(sections)
            unknown = set(requested).difference(self.SECTIONS)
            if unknown:
                raise ValueError("Unknown reward sections: " + ", ".join(sorted(unknown)))
            duplicates = sorted({name for name in requested if requested.count(name) > 1})
            if duplicates:
                raise ValueError("Duplicate reward sections: " + ", ".join(duplicates))
            # Keep the caller's order: the daily plan decides which page to
            # open first, rather than silently restoring the old fixed order.
            chosen = requested
        #: Sections this runner is allowed to open, in requested execution order.
        self.enabled_sections = chosen
        # A multi-pass daily plan can call the same runner more than once.  In
        # that case a section outside this call is not "disabled"; the caller
        # only needs the results for the steps in this pass.
        self.report_unselected = bool(report_unselected)
        self.report = RewardsReport()
        self._active_claim = None
        self._last_frame = None
        #: Durable pending-charge ledger; unit tests inject an in-memory one.
        self.ledger = ledger if ledger is not None else default_ledger()
        task = getattr(session, "task", None)
        self._clock = clock or (lambda: active_monotonic(task))

    # ---- primitives -------------------------------------------------
    def _note(self, text):
        self.report.notes.append(text)
        self.session.log(text)

    def _check(self, *, owned_controls=()):
        if self.session.stopped():
            raise RewardsError(STOPPED_MESSAGE, code="stopped")
        if not self.session.foreground():
            raise RewardsError("The game window is not in the foreground; stopped without input.",
                               code="foreground")
        ready = getattr(self.session, "input_ready", None)
        if ready is not None:
            try:
                if owned_controls:
                    ok, code, detail = ready(owned_controls=owned_controls)
                else:
                    ok, code, detail = ready()
            except Exception as exc:
                if _is_stopped_error(exc, self.session):
                    raise RewardsError(STOPPED_MESSAGE, code="stopped") from exc
                raise RewardsError(
                    f"The input guard check failed ({type(exc).__name__}); no input was sent.",
                    code="input_guard")
            if not ok:
                raise RewardsError(detail or "The input guard refused input.",
                                   code=code or "input_guard")

    def _capture(self):
        image = normalize_frame(self.session.capture())
        if image is None:
            raise RewardsError("No usable 16:9 game frame; stopped without input.", code="capture")
        setter = getattr(self.session, "set_frame_geometry", None)
        if callable(setter):
            setter(geometry_of(image))
        self._last_frame = image
        return image

    def _click(self, x, y):
        self._check()
        self.session.click(int(x), int(y))

    def _claim_kind(self, section):
        return self.CLAIM_KINDS.get(section, "daily_" + section)

    def _raise_if_blocked(self, kind):
        """Fail closed when this claim kind (or the whole ledger) is unresolved."""
        snapshot = self.ledger.snapshot()
        if snapshot.corrupt:
            raise RewardsError(
                f"待核账本损坏或不可读（{snapshot.error or '状态无效'}）；"
                "无法确认可以安全领取，本次未点击。", code="pending_review")
        blocked = snapshot.blocking_for(kind)
        if blocked:
            ids = ", ".join(str(record.get("id", "?")) for record in blocked)
            raise RewardsError(
                f"待核记录 {ids} 尚未核对（{kind}）；已跳过，未点击、未重放该领取，"
                "请先在待核记录中人工核对。", code="pending_review")
        return kind

    def _check_pending(self, section):
        """Called before navigation: a pending kind blocks only its own section."""
        return self._raise_if_blocked(self._claim_kind(section))

    def _discard_prepared(self, record_id):
        """Withdraw a prepared record whose dispatch mark could not be persisted."""
        try:
            if self.ledger.withdraw(record_id):
                self._active_claim = None
                return "保存发送状态失败；未点击，本次领取未计入。"
        except (PendingChargeError, OSError):
            pass
        return f"保存发送状态失败；未点击，待核记录 {record_id} 仍待人工核对。"

    def _claim(self, section, label, x, y):
        """Ledger first, then exactly one click: begin -> mark dispatched -> click.

        The prepared record and then the ``dispatched`` mark are persisted
        before the click.  If either write fails nothing is clicked.  Once the
        click is attempted the record stays pending until ``_verified``
        archives it on a real receipt, or the player archives it manually.
        """
        self._check()
        kind = self._raise_if_blocked(self._claim_kind(section))
        px, py = int(x), int(y)
        try:
            record = self.ledger.begin(
                kind, task="AutoDailyTask",
                detail={"section": section, "label": label, "point": [px, py]},
                expected={"evidence": self.CLAIM_EVIDENCE.get(section, "")},
                group=kind)
        except (PendingChargeError, OSError) as exc:
            snapshot = self.ledger.snapshot()
            if snapshot.corrupt or snapshot.blocking_for(kind):
                self._raise_if_blocked(kind)
            raise RewardsError(
                f"无法保存待核记录（{type(exc).__name__}）；未点击。",
                code="pending_store") from exc
        record_id = record["id"]
        self._active_claim = {"section": section, "label": label, "record_id": record_id}
        try:
            marked = self.ledger.mark_dispatched(record_id)
        except (PendingChargeError, OSError) as exc:
            raise RewardsError(self._discard_prepared(record_id),
                               code="pending_store") from exc
        if not marked:
            self._active_claim = None
            raise RewardsError(
                f"待核记录 {record_id} 在发送前已不在待核列表；未点击。",
                code="pending_store")
        try:
            self.session.click(px, py)
        except Exception as exc:
            self._uncertain(f"claim click raised {type(exc).__name__}")
            if _is_stopped_error(exc, self.session):
                raise RewardsError(STOPPED_MESSAGE, code="stopped") from exc
            raise RewardsError(
                f"The claim click raised {type(exc).__name__}; stopped without retrying.",
                code="send_error")

    def _verified(self, evidence, note=""):
        """Archive the dispatched record after the screen showed the receipt.

        Settling happens only here, on verified evidence.  If archiving fails
        the record stays pending and this section stops (fail closed).
        """
        if not self._active_claim:
            return
        record_id = self._active_claim.get("record_id")
        if record_id:
            settled = False
            try:
                settled = self.ledger.settle(record_id)
            except (PendingChargeError, OSError):
                settled = False
            if not settled:
                self.report.claim_confirmed = True
                self._active_claim = None
                raise RewardsError(
                    f"回执已确认（{evidence}），但待核记录 {record_id} 未能核销；"
                    "记录保持待核，请人工核对并归档。", code="pending_settle")
        self.report.claim_confirmed = True
        self._active_claim = None

    def _uncertain(self, note=""):
        """Forget the active claim; its record stays pending (never auto-settled)."""
        record_id = (self._active_claim or {}).get("record_id")
        if record_id:
            self.report.notes.append(
                f"待核记录 {record_id} 保持待核（{note or 'receipt not verified'}）。")
        self._active_claim = None

    def _press(self, key):
        self._check()
        self.session.press(key)

    def _wait(self, seconds):
        self.session.sleep(seconds)

    def _stable(self, read, reason, timeout=None):
        """Return the first non-None reading that two consecutive fresh frames agree on."""
        deadline = self._clock() + (self.timeout if timeout is None else timeout)
        previous = None
        while self._clock() < deadline:
            if self.session.stopped():
                raise RewardsError(STOPPED_MESSAGE, code="stopped")
            value = read(self._capture())
            if value is not None and value == previous:
                return value
            previous = value
            self._wait(self.poll)
        raise RewardsError(reason)

    def _page(self, *names, timeout=9.0):
        def read(image):
            state = self.reader.scene(image)
            return state if state in names else None
        return self._stable(read, "Expected page was not confirmed; stopped without input.", timeout)

    def _is_world(self, image):
        if self.reader.world(gray(image)):
            return True
        hint = getattr(self.session, "world_hint", None)
        if hint is None:
            return False
        try:
            return bool(hint(image))
        except Exception:
            return False

    def _leave_instance(self, image):
        """Leave the story-instance pause overlay (or HUD); False when neither is shown."""
        task = getattr(self.session, "task", None)
        try:
            return dungeon_pause.leave(
                task, image,
                capture=self._capture,
                click=self._click,
                press=lambda: self._press(keybindings.key_for("back")),
                wait=self._wait,
                clock=self._clock,
                world=self._is_world,
                guard=self._check,
                timeout=30.0,
            )
        except dungeon_pause.PauseEscapeError as error:
            raise RewardsError(str(error), code="pause") from error

    # ---- shared transitions ----------------------------------------
    def _home(self):
        """Close overlays/pages and confirm the world HUD, never repeating an unconfirmed click."""
        unknown_escapes = 0
        clicked_home = False
        settled = 0
        for _ in range(14):
            image = self._capture()
            if self._leave_instance(image):
                # Back in the world after leaving the story instance: restart
                # this transition from the world HUD.
                unknown_escapes = 0
                clicked_home = False
                settled = 0
                continue
            g = gray(image)
            if self._is_world(image):
                return True
            state = self.reader.scene(image)
            if state == "got":
                self._click(640, 661)
                self._wait(.35)
                settled = 0
                continue
            if not clicked_home and self.reader.tpl.visible(g, "home"):
                self._click(1182, 41)
                self._wait(.7)
                clicked_home = True
                settled = 0
                continue
            if clicked_home:
                # The page's home button returns straight to the world.  Its
                # HUD art can fade in late or resemble a page anchor, so Esc
                # here is what used to reopen and close the pause menu over
                # and over.  Give the transition a short settle window and,
                # once the plan page is gone, accept the returned HUD even if
                # its keycaps are not recognised.
                if state == "plan":
                    settled = 0
                else:
                    settled += 1
                    if settled >= 3:
                        self.session.log(
                            "Daily rewards · home confirmed by settled HUD after the home button.")
                        return True
                self._wait(.25)
                continue
            known_page = bool(state) or self.reader.is_menu(g)
            if known_page:
                self._press(keybindings.key_for("back"))
                self._wait(.5)
                continue
            # A frame between transitions can be unrecognisable.  One blind Esc
            # handles an unclassified full-screen panel; after that only wait
            # and re-read, so a transient frame can never toggle the menu open
            # and closed again.
            if not unknown_escapes:
                unknown_escapes += 1
                self._press(keybindings.key_for("back"))
                self._wait(.5)
            else:
                self._wait(.25)
        return self._is_world(self._capture())

    def _ensure_home(self):
        if not self._home():
            raise RewardsError("Could not confirm the world HUD after this section.", code="home")

    def _dismiss_got(self):
        # The 已获得 overlay closes by clicking the empty area below it.
        self._click(640, 661)
        self._wait(.35)

    def _roam_tier_receipt(self, level):
        """Accept either a 已获得 overlay or the stable claimed mark for a tier.

        Activity tiers do not always show the receipt overlay.  Waiting only
        for 已获得 used to spend 23 seconds on a successfully claimed tier and
        then report failure.  A tier is confirmed by either a dismissed
        receipt followed by the roam page, or two fresh frames showing its
        claimed mark with no red dot.  The claim click is never repeated.
        """
        deadline = self._clock() + 23.0
        marked = False
        while self._clock() < deadline:
            self._check()
            image = self._capture()
            if self.reader.scene(image) == "got":
                self._dismiss_got()
                self._page("roam")
                self._verified(
                    "receipt_overlay",
                    f"已获得 shown after claiming the {level}-point activity reward",
                )
                return
            if self.reader.collected(image, level):
                if marked:
                    self._verified(
                        "tier_collected_mark",
                        f"The {level}-point activity reward shows its claimed mark; no red dot remains",
                    )
                    return
                marked = True
            else:
                marked = False
            self._wait(self.poll)
        raise RewardsError(
            f"The {level}-point activity reward claim was not confirmed by 已获得 or its claimed mark; "
            "not clicking again.",
            code="roam_tier_receipt",
        )

    def _save_failure_diagnostic(self, section, error, *, details=None):
        """Best-effort masked capture of the failed page before cleanup."""
        code = str(getattr(error, "code", "") or "")
        frame = None
        try:
            frame = normalize_frame(self.session.capture())
        except Exception:
            frame = None
        if frame is None and code != "capture":
            frame = self._last_frame
        if frame is None:
            note = f"Failure diagnostic unavailable for {section}: no usable frame."
            self.report.notes.append(note)
            self.session.log(note)
            return
        save = getattr(self.session, "save_diagnostic", None)
        if callable(save):
            try:
                if details is None:
                    path = save(frame, section, code=code, error=str(error))
                else:
                    path = save(frame, section, code=code, error=str(error),
                                details=details)
            except Exception as exc:
                note = f"Could not save the failure diagnostic for {section}: {type(exc).__name__}: {exc}"
            else:
                note = f"Failure diagnostic saved for {section}: {path}" if path else ""
            if note:
                self.report.notes.append(note)
                self.session.log(note)
        screenshot = getattr(self.session, "save_failure_screenshot", None)
        if callable(screenshot):
            try:
                record = screenshot(
                    frame, section, code=code, error=str(error), details=details,
                )
            except Exception as exc:
                self.session.log(
                    f"Could not save the annotated failure screenshot for {section}: "
                    f"{type(exc).__name__}: {exc}"
                )
            else:
                if isinstance(record, dict) and record.get("relative"):
                    self.session.log(
                        f"Annotated failure screenshot saved for {section}: "
                        f"{record['relative']}"
                    )

    def _menu(self, key):
        """Open Esc menu if needed and click the confirmed 侦探行令 / 阶段计划 entry."""
        for _ in range(5):
            image = self._capture()
            if self._leave_instance(image):
                continue
            g = gray(image)
            point = self.reader.menu_point(g, key)
            if point:
                self._click(*point)
                self._wait(.45)
                return
            if self.reader.is_menu(g):
                raise RewardsError("The game menu is open but the target entry was not found.",
                                   code="menu")
            if self._is_world(image):
                self._press(keybindings.key_for("back"))
                self._wait(.6)
                continue
            if self.reader.scene(image) == "got":
                self._dismiss_got()
                continue
            self._press(keybindings.key_for("back"))
            self._wait(.55)
        raise RewardsError("The game menu did not show the target entry.", code="menu")

    # ---- 城中漫游 ---------------------------------------------------
    def _open_roam(self):
        for _ in range(6):
            image = self._capture()
            if self._leave_instance(image):
                continue
            state = self.reader.scene(image)
            if state == "roam":
                return
            if state == "todo":
                self._click(244, 160)
                self._wait(.45)
                continue
            if state == "got":
                self._dismiss_got()
                continue
            if state in (*PASS, "pass_up", "plan") or self.reader.is_menu(gray(image)):
                self._press(keybindings.key_for("back"))
                self._wait(.55)
                continue
            self._press(keybindings.key_for("training_panel"))
            self._wait(.6)
        raise RewardsError("Could not open 城中漫游 in the 待办事项 panel; stopped without claiming.",
                           code="roam_page")

    def _roam_row(self, image, done):
        if self.reader.scene(image) == "got":
            return "got"
        task = self.reader.finished_task(image)
        if task and task[0] in done:
            return None
        return task

    def _collect_roam_rows(self):
        done = set()
        clicked = 0
        for _ in range(12):
            row = self._stable(lambda image: self._roam_row(image, done),
                               "城中漫游 task progress was not confirmed; not clicking again.", timeout=8.0)
            if row == "got":
                if self._active_claim is not None:
                    self._verified("got_overlay", f"已获得 shown after claiming {self._active_claim['label']}")
                self._dismiss_got()
                continue
            if self._active_claim is not None:
                # The previous claim's 领取 button is gone (or the next row is shown).
                self._verified("claim_button_gone",
                               f"claim button gone after claiming {self._active_claim['label']}")
            if not row:
                break
            name, x, y = row
            done.add(name)
            self._note(f"城中漫游 · claim finished task reward · {name}")
            self._claim("roam", f"task {name}", x, y)
            self._wait(.38)
            clicked += 1
        return clicked

    def _collect_tiers(self):
        seen = set()
        claimed = 0
        for _ in range(5):
            step = self._stable(self.reader.activity_step, "Activity reward state was not confirmed.")
            if step == "complete":
                return True, claimed
            if not step:
                return False, claimed
            level, x, y = step
            if level in seen:
                raise RewardsError("Activity reward state did not refresh; stopped.", code="roam_tier")
            seen.add(level)
            self._note(f"城中漫游 · claim {level}-point activity reward")
            self._claim("roam", f"activity tier {level}", x, y)
            self._roam_tier_receipt(level)
            claimed += 1
            if level == 100:
                return True, claimed
        return False, claimed

    def _roam(self):
        self._check_pending("roam")
        self._note("Daily rewards · 城中漫游 (roam activity)")
        self._open_roam()
        rows = self._collect_roam_rows()
        full, tiers = self._collect_tiers()
        if full:
            outcome = "complete"
        elif tiers:
            outcome = "claimed"
        elif rows:
            outcome = "rows_clicked"
        else:
            outcome = "nothing_ready"
        self.report.sections["roam"] = outcome
        self._note(f"城中漫游 · task rows clicked: {rows}; activity tiers confirmed: {tiers}"
                   + ("; 100-point tier already claimed" if full else ""))
        self._ensure_home()

    # ---- 侦探行令 ---------------------------------------------------
    def _pass_page(self, tab):
        # Page artwork can appear while tab switching is still disabled.
        for _ in range(2):
            if self._stable(lambda image: self.reader.scene(image) if self.reader.scene(image) in PASS else None,
                            "侦探行令 page was not confirmed.") == tab:
                break
            self._click(593 if tab == "pass_tasks" else 532, 43)
            self._wait(.40)
        self._page(tab)
        return self._stable(lambda image: self.reader.pass_reward(image, tab),
                            "侦探行令 shows a red dot but 一键收取 was not confirmed; check it manually.")

    def _pass_finish(self, tab):
        # 纪事 can grant experience directly or show a level-up overlay.
        # 行录 can show 已获得.  Never confirm a purchase or a choice dialog.
        for _ in range(3):
            state = self._page(*PASS, "pass_up", "got", timeout=11.0)
            if state == "got":
                self._dismiss_got()
            elif state == "pass_up":
                self._wait(1.2)
                if self._page(*PASS, "pass_up", "got") == "pass_up":
                    self._click(640, 555)
            else:
                if state == tab:
                    self._stable(lambda image: True if self.reader.pass_reward(image, tab) == () else None,
                                 "侦探行令 reward state did not refresh; not clicking again.", timeout=5.0)
                elif tab != "pass_tasks":
                    raise RewardsError("行录 page changed unexpectedly; check it manually.", code="pass")
                self.report.claim_confirmed = True
                return
        raise RewardsError("侦探行令 settlement did not finish.", code="pass")

    def _pass(self):
        self._check_pending("pass")
        self._note("Daily rewards · 侦探行令 (battle pass)")
        self._menu("pass")
        self._page(*PASS, timeout=10.0)
        claimed = False
        for tab in PASS:
            point = self._pass_page(tab)
            if point:
                self._note("侦探行令 · one-click collect · " + ("纪事" if tab == "pass_tasks" else "行录"))
                self._claim("pass", "one-click collect " + ("纪事" if tab == "pass_tasks" else "行录"), *point)
                self._pass_finish(tab)
                self._verified("pass_settlement", f"{tab} reward state refreshed after the claim")
                claimed = True
        self.report.sections["pass"] = "claimed" if claimed else "nothing_ready"
        self._ensure_home()

    # ---- 阶段计划 ---------------------------------------------------
    PLAN_OPEN_SETTLE_SECONDS = 0.6
    PLAN_POINT_TOLERANCE = 4

    @classmethod
    def _same_plan_point(cls, first, second):
        return (abs(int(first[0]) - int(second[0])) <= cls.PLAN_POINT_TOLERANCE
                and abs(int(first[1]) - int(second[1])) <= cls.PLAN_POINT_TOLERANCE)

    def _plan_receipt(self, point):
        """Confirm a stage reward claim by the 已获得 overlay or by the red-dotted button disappearing.

        The stage plan does not always show the 已获得 overlay.  When it does
        not, the claimed reward's 领取 button (and its red dot) disappears from
        the plan page; that stable change is accepted as settlement evidence,
        also while other red-dotted 领取 buttons stay visible.  If the click
        was ignored and a red-dotted button remains at the clicked point, the
        claim times out and that click is not retried.  A later confirmed
        iteration may click the same coordinates again because the following
        stage card slides into the first slot.
        """
        deadline = self._clock() + 23.0
        settled = False
        while self._clock() < deadline:
            if self.session.stopped():
                raise RewardsError(STOPPED_MESSAGE, code="stopped")
            image = self._capture()
            state = self.reader.scene(image)
            if state == "got":
                self._dismiss_got()
                self._page("plan")
                self._verified("receipt_overlay", "已获得 shown after claiming the stage reward")
                self.report.claim_confirmed = True
                return
            remaining = self.reader.stage_rewards(image) if state == "plan" else None
            if remaining is None:
                settled = False
            else:
                gone = not any(self._same_plan_point(other, point) for other in remaining)
                if gone and settled:
                    self._verified("claim_button_gone",
                                   "Red-dotted stage reward button gone after claiming the stage reward")
                    self.report.claim_confirmed = True
                    return
                settled = gone
            self._wait(self.poll)
        raise RewardsError("The stage reward claim was not confirmed; not clicking again.",
                           code="plan_receipt")

    def _plan(self):
        self._check_pending("plan")
        self._note("Daily rewards · 阶段计划 (stage plan)")
        self._menu("plan")
        self._page("plan")
        # The card strip slides in after the page title appears.  Let that
        # animation finish before reading and pressing the 领取 button.
        self._wait(self.PLAN_OPEN_SETTLE_SECONDS)
        claimed = 0
        for _ in range(12):
            # Always re-read the first claimable slot.  Once a stage reward is
            # claimed the following stage slides into that same slot, so the
            # next target intentionally has the same coordinates as the last.
            # Receipt confirmation below guarantees the previous claim landed
            # before this slot is pressed again.
            point = self._stable(self.reader.stage_reward, "阶段计划 reward state was not confirmed.")
            if not point:
                break
            self._note(f"阶段计划 · claim stage reward ({point[0]}, {point[1]})")
            self._claim("plan", "stage reward", *point)
            self._plan_receipt(point)
            claimed += 1
        self.report.sections["plan"] = "claimed" if claimed else "nothing_ready"
        self._ensure_home()

    # ---- entry point ------------------------------------------------
    def run(self):
        self.report = RewardsReport()
        errors = []
        cancelled = False
        try:
            for position, name in enumerate(self.enabled_sections):
                try:
                    getattr(self, f"_{name}")()
                except RewardsError as exc:
                    error = exc
                except Exception as exc:  # unexpected -> fail closed, never retry
                    if _is_stopped_error(exc, self.session):
                        error = RewardsError(STOPPED_MESSAGE, code="stopped")
                    else:
                        error = RewardsError(f"Unexpected {type(exc).__name__}: {exc}", code="error")
                else:
                    continue
                errors.append((name, error))
                self.report.reasons[name] = str(error)
                code = getattr(error, "code", "")
                stopped = code == "stopped"
                blocked = code == "pending_review"
                self.report.sections[name] = (
                    "stopped" if stopped else "blocked" if blocked else "failed")
                if self._active_claim is not None:
                    self._uncertain(str(error))
                if stopped:
                    break
                if not blocked:
                    try:
                        self._save_failure_diagnostic(name, error)
                    except Exception as exc:
                        self.report.notes.append(
                            f"Could not save the failure diagnostic for {name}: {type(exc).__name__}: {exc}")
                # One failed section must not end the whole run.  Close whatever
                # it left open, then continue with the next independent section.
                try:
                    if not self._home():
                        self.report.notes.append(
                            f"Could not confirm the world HUD after {name} failed.")
                except Exception as exc:
                    if _is_stopped_error(exc, self.session):
                        cancelled = True
                        break
                    self.report.notes.append(
                        f"Could not return home after {name} failed: {exc}")
        finally:
            try:
                self.report.returned_home = bool(self._home())
            except Exception as exc:
                self.report.returned_home = False
                if _is_stopped_error(exc, self.session):
                    cancelled = True
        if not errors:
            if self.report.returned_home:
                self.report.outcome = "completed"
            else:
                self.report.outcome = "partial"
                self.report.reason = "Could not confirm the world HUD after the rewards."
        else:
            self.report.reason = "; ".join(f"{name}: {error}" for name, error in errors)
            failed = {name for name, _ in errors}
            if any(getattr(error, "code", "") == "stopped" for _, error in errors):
                self.report.outcome = "stopped"
            elif all(getattr(error, "code", "") == "pending_review" for _, error in errors) \
                    and not self.report.claim_confirmed:
                # Nothing was clicked: every enabled section is waiting for
                # pending records of its own kind to be reviewed.
                self.report.outcome = "blocked"
            elif self.report.claim_confirmed or any(
                    name not in failed and value not in ("failed", "blocked", "stopped")
                    for name, value in self.report.sections.items()):
                self.report.outcome = "partial"
            else:
                self.report.outcome = "failed"
        if cancelled:
            self.report.outcome = "stopped"
            if not errors:
                self.report.reason = STOPPED_MESSAGE
        # Record the switches that were off only after the outcome is decided,
        # so a run that failed before its first enabled section still says failed.
        ordered = {}
        for name in self.enabled_sections:
            if name in self.report.sections:
                ordered[name] = self.report.sections[name]
        if self.report_unselected:
            for name in self.SECTIONS:
                if name not in self.enabled_sections:
                    ordered[name] = "disabled"
        self.report.sections = ordered
        return self.report


def report_text(report):
    """Human-readable summary used in the daily report and task message."""
    sections = ", ".join(f"{name}={value}" for name, value in report.sections.items()) or "none"
    lines = [
        f"Daily rewards: {report.outcome}.",
        f"Sections: {sections}.",
        f"Receipt confirmed: {'yes' if report.claim_confirmed else 'no'}; "
        f"returned to world HUD: {'yes' if report.returned_home else 'no'}.",
    ]
    if report.reason:
        lines.append(f"Stopped: {report.reason}")
    lines.extend(report.notes)
    return "\n".join(lines)


def confirm_world(task):
    """Read-only world-HUD check used before an optional post-daily game close.

    Returns True only when the current frame is confirmed to be the world HUD
    by the same readers the rewards runner uses.  Never clicks or changes the
    task state; any failure is an unconfirmed world.
    """
    try:
        image = normalize_frame(task.next_frame())
        if image is None:
            return False
        return bool(DailyRewardsRunner(TaskRewardsSession(task))._is_world(image))
    except Exception:
        return False
