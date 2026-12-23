"""Foreground-only, one-pass check/claim of City Estate ordinary income."""
import time

from ok import Logger
from ok.task.exceptions import TaskDisabledException

from src import dungeon_pause, keybindings
from src.estate import (ESTATE, HOME, INCOME, MENU, UNKNOWN, EstateAction, EstateRun, delta)
from src.estate_reader import REF_HEIGHT, REF_WIDTH, EstateReader
from src.frame_geometry import map_reference_point
from src.input_timing import KEY_HOLD_SECONDS
from src.diagnostic_log import record_diagnostic
from src.event_log import record_event
from src.tasks.MyBaseTask import MyBaseTask
from src.task_icons import task_icon
from src.tasks.foreground import ForegroundGuard
from src.task_control import is_task_cancel, task_is_disabled

logger = Logger.get_logger(__name__)

# The rest of the app is 16:10 capable; this calibrated panel reader is 16:9 only.
FATAL_READER_REASONS = {"aspect", "capture"}


class _PauseGuardError(RuntimeError):
    """The input guard refused a click while leaving the pause overlay."""

    def __init__(self, code, detail):
        super().__init__(detail)
        self.code = code
        self.detail = detail


class AutoEstateTask(ForegroundGuard, MyBaseTask):
    """Navigate to City Estate, read ordinary income once, and return to HUD."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # This task (and the daily/training tasks built on it) can run from
        # ok-script's Windows Task Scheduler tab when the user creates one.
        self.support_schedule_task = True
        self.icon = task_icon("estate")
        self.name = "City Estate Income"
        self.description = (
            "From the main screen, open City Trends > Estate, check ordinary income once, "
            "optionally claim it, verify the receipt, and return to the main screen. "
            "This task requires the foreground game window at 16:9."
        )
        self.default_config.update({
            "Read Only (No Claim)": True,
            "Accept One Extra Column": False,
            "OCR Threshold": 0.75,
            "Navigation Timeout (s)": 30.0,
            "Step Timeout (s)": 10.0,
            "Loading Timeout (s)": 60.0,
        })
        self.config_description.update({
            "Read Only (No Claim)": "Preview the estate income without clicking '当前可领取'. "
                                    "Keep this on until the reader has been checked on the live game.",
            "Accept One Extra Column": "Accept a receipt where one balance column increases by "
                                       "one more than its preview. Only enable after checking the game rules.",
            "OCR Threshold": "Minimum OCR confidence (0-1) for estate text and numbers.",
            "Navigation Timeout (s)": "Seconds allowed for reaching the estate page at the start.",
            "Step Timeout (s)": "Seconds allowed for each page transition or for the claim receipt.",
            "Loading Timeout (s)": "Seconds allowed for loading screens, animations and page "
                                   "transitions to finish. Waiting time pauses the Navigation and "
                                   "Step Timeout clocks.",
        })
        self._reader = None

    def validate_config(self, key, value):
        if key in ("Read Only (No Claim)", "Accept One Extra Column"):
            if not isinstance(value, bool):
                return f"{key} must be true or false."
            return None
        if key == "OCR Threshold":
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return "OCR Threshold must be a number between 0 and 1."
            if not 0 < value <= 1:
                return "OCR Threshold must be between 0 and 1."
            return None
        if key in ("Navigation Timeout (s)", "Step Timeout (s)"):
            low = 3 if key.startswith("Navigation") else 2
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or not low <= value <= 120):
                return f"{key} must be between {low} and 120 seconds."
            return None
        if key == "Loading Timeout (s)":
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or not 5 <= value <= 300):
                return "Loading Timeout (s) must be between 5 and 300 seconds."
            return None
        return None

    def _now(self):
        return time.monotonic()

    def _observe(self):
        return self._reader.read()

    def _is_stopped(self):
        return bool(self.exit_is_set()) or task_is_disabled(self)

    def _wait_foreground(self, timeout):
        deadline = self._now() + timeout
        while not self._is_foreground():
            if self._is_stopped():
                return False
            if self._now() >= deadline:
                return False
            self.sleep(0.2)
        return True

    def _send(self, action):
        if action.kind == "key":
            key = action.target.lower()
            if key == "esc":
                key = keybindings.key_for("back")
            self.send_key(key, down_time=KEY_HOLD_SECONDS, after_sleep=0.35)
        else:
            x, y = action.point
            geometry = getattr(self._reader, "last_geometry", None)
            rx, ry = map_reference_point(x, y, (REF_WIDTH, REF_HEIGHT), geometry)
            self.click_relative(rx, ry, after_sleep=0.35)

    def _execute(self, action, run):
        """Recheck the action on a brand-new frame, then (and only then) input."""
        if action.kind == "click" and action.target == INCOME:
            action = self._confirm_income_click(run)
            if action is None:
                return False
            fresh = None
        else:
            fresh = self._observe()
            if fresh.reason in FATAL_READER_REASONS or fresh.reason.startswith("reader_error"):
                run.abort("reader_error", f"Could not recheck the click on a fresh frame ({fresh.reason}); "
                          "no input was sent.")
                return False
            if not action.recovery and fresh.view.page != action.source:
                run.abort("confirmation_failed", "The page changed before the action was confirmed; "
                          "no input was sent.")
                return False

        if action.kind == "click":
            if fresh is not None:
                point = fresh.buttons.get(action.target)
                if point is None:
                    run.abort("confirmation_failed", f"'{action.target}' was not unique on the fresh "
                              "frame; no click was sent.")
                    return False
            else:
                point = action.point
            action = EstateAction("click", action.target, point, action.source)

        if not self._wait_foreground(run.step_timeout):
            if self._is_stopped():
                run.abort("stopped", "The task was stopped before an action could be confirmed.")
            else:
                run.abort("not_foreground",
                          "The game window was not in the foreground; no input was sent.")
            return False
        decision = self._input_guard_check()
        if not decision.ok:
            code = {"stopped": "stopped", "not_foreground": "not_foreground"}.get(decision.code, "input_guard")
            run.abort(code, decision.detail)
            return False
        try:
            self._send(action)
        except Exception as error:
            if is_task_cancel(error):
                raise
            run.abort("send_error", f"The input call raised {type(error).__name__}; stopped without "
                      "retrying. Check the in-game balance before the next run.")
            return False
        return True

    def _confirm_income_click(self, run):
        """Confirm the claim on fresh frames, tolerating brief OCR/panel noise."""
        attempts = 0
        deadline = self._now() + min(1.5, max(0.0, float(run.step_timeout)))
        while True:
            if self._is_stopped():
                run.abort("stopped", "The task was stopped before an action could be confirmed.")
                return None
            attempts += 1
            fresh = self._observe()
            if fresh.reason in FATAL_READER_REASONS or fresh.reason.startswith("reader_error"):
                run.abort("reader_error", f"Could not recheck the click on a fresh frame ({fresh.reason}); "
                          "no input was sent.")
                return None
            view = fresh.view
            if view.page != ESTATE:
                if view.page != UNKNOWN:
                    run.abort("confirmation_failed", "The page changed before the action was confirmed; "
                              "no input was sent.")
                    return None
                problem = "the estate page was not readable on the fresh frame"
            elif view.conflict or view.cooldown is not None or not view.available:
                run.abort("confirmation_failed", "The income is no longer claimable on the fresh frame; "
                          "no click was sent.")
                return None
            elif not view.ready or None in view.balance:
                problem = "the income reading was incomplete on the fresh frame"
            elif fresh.buttons.get(INCOME) is None:
                problem = f"'{INCOME}' was not unique on the fresh frame"
            elif not run.accept_fresh_claim(view):
                run.abort("confirmation_failed", "The income rate changed before the claim click could "
                          "be confirmed; nothing was submitted.")
                return None
            else:
                return EstateAction("click", INCOME, fresh.buttons[INCOME], ESTATE)

            if attempts >= 12 or self._now() >= deadline:
                run.abort("confirmation_failed", f"Could not reconfirm the claim on a fresh frame "
                          f"({problem}); no input was sent.")
                return None
            self.sleep(0.15)

    def _pause_guard(self):
        if self._is_stopped():
            raise TaskDisabledException()

    def _pause_click(self, run):
        """Click one pause-menu button through the same guards as every other click."""
        def click(x, y):
            if not self._wait_foreground(run.step_timeout):
                if self._is_stopped():
                    raise TaskDisabledException()
                raise _PauseGuardError(
                    "not_foreground",
                    "The game window was not in the foreground; no input was sent.")
            decision = self._input_guard_check()
            if not decision.ok:
                code = {"stopped": "stopped", "not_foreground": "not_foreground"}.get(
                    decision.code, "input_guard")
                if code == "stopped":
                    raise TaskDisabledException()
                raise _PauseGuardError(code, decision.detail)
            try:
                self._send(EstateAction("click", dungeon_pause.PAUSE_EXIT, (int(x), int(y)), UNKNOWN))
            except Exception as error:
                if is_task_cancel(error):
                    raise
                raise _PauseGuardError(
                    "send_error",
                    f"The input call raised {type(error).__name__}; stopped without retrying.") from error
        return click

    def _pause_capture(self):
        self._observe()
        return self._reader.last_image

    def _leave_pause(self, run):
        """Leave the story-instance pause overlay, then let the estate run continue."""
        self.log_info("检测到剧情副本暂停界面，正在退出副本。")
        try:
            dungeon_pause.escape(
                self, self._reader.last_image,
                capture=self._pause_capture,
                click=self._pause_click(run),
                wait=self.sleep,
                clock=self._now,
                world=lambda image: self._reader.read_image(image).view.page in (HOME, MENU),
                guard=self._pause_guard,
                timeout=float(self.config.get("Loading Timeout (s)", 60.0)),
            )
        except _PauseGuardError as error:
            run.abort(error.code, error.detail)
            return False
        except dungeon_pause.PauseEscapeError as error:
            run.abort("pause", str(error))
            return False
        return True

    def _report(self, run):
        report = run.report()
        self.info_set("Task Result", report)
        self.log_info(report, notify=run.outcome != "stopped")
        record_event(type(self).__name__, f"outcome_{run.outcome or 'unknown'}")
        if not run.succeeded and run.outcome != "stopped":
            self.capture_failure(
                "\n".join(run.notes),
                code=f"estate_{run.outcome or 'failed'}",
                error=run.outcome or "estate_failed",
                details={"outcome": run.outcome, "notes": list(run.notes)},
            )
        record_diagnostic(
            self, "task_outcome", outcome=run.outcome or "unknown", result=bool(run.succeeded),
        )
        return report

    def run(self):
        self._reader = EstateReader(self, float(self.config.get("OCR Threshold", 0.75)))
        run = EstateRun(
            self._now(),
            navigate_timeout=float(self.config.get("Navigation Timeout (s)", 30.0)),
            step_timeout=float(self.config.get("Step Timeout (s)", 10.0)),
            loading_timeout=float(self.config.get("Loading Timeout (s)", 60.0)),
            read_only=bool(self.config.get("Read Only (No Claim)", True)),
            accept_one_extra=bool(self.config.get("Accept One Extra Column", False)),
        )
        try:
            while not run.finished:
                if self._is_stopped():
                    run.abort("stopped", "The task was stopped before an action could be confirmed.")
                    break
                reading = self._observe()
                if reading.reason in FATAL_READER_REASONS or reading.reason.startswith("reader_error"):
                    message = ("The captured client area is not 16:9; this calibrated estate reader "
                               "stopped without input." if reading.reason == "aspect" else
                               "Could not read a frame cleanly; stopped without input "
                               f"({reading.reason}).")
                    run.abort("reader_error", message)
                    break
                if reading.reason == "pause":
                    if run.pending is not None or run.returning or run.confirmed:
                        run.abort("pause", "The story-instance pause overlay appeared after the income "
                                           "claim; the receipt was not confirmed. Stopped; no retry was made.")
                        break
                    if not self._leave_pause(run):
                        break
                    run.notes.append("Left the story-instance pause overlay (退出副本) and returned "
                                     "to the world before starting the estate flow.")
                    run.resume_after_pause(self._now())
                    continue
                action = run.tick(reading, self._now())
                if action is not None:
                    if not self._execute(action, run):
                        break
                else:
                    self.sleep(0.15)
        except Exception as error:
            if is_task_cancel(error):
                run.abort("stopped", "The task was stopped before an action could be confirmed.")
            else:
                logger.exception(error)
                run.abort("error", f"Stopped after {type(error).__name__}. No retry was made; "
                          "check the in-game balance if a claim click may already have been sent.")
        # The stop button may be pressed after the last game action succeeded
        # but before this final report.  Do not announce that result as a
        # success or let the daily runner start its next module.
        if run.outcome != "stopped" and self._is_stopped():
            run.abort("stopped", "The task was stopped before the final report.")
        self._report(run)
        self._record_income(run)
        if run.outcome == "stopped":
            raise TaskDisabledException()
        return self.succeeded(run)

    def _record_income(self, run):
        """Remember the confirmed ordinary-income change for run statistics."""

        if not getattr(run, "confirmed", False):
            return
        try:
            change = delta(run.before, run.after) if (run.before and run.after) else ()
        except Exception:
            change = ()
        if not change:
            # Balance was incomplete: the amount is unknown, not zero.
            self.record_unknown("estate_income")
            return
        total = sum(value for value in change if isinstance(value, int))
        if total:
            self.record_income("estate", total)

    @staticmethod
    def succeeded(run):
        return run.succeeded
