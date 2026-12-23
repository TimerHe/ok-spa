"""Opt-in post-daily shutdown of the game process started by this ok-spa run.

The daily task itself never decides that a process may be closed.  Only the
in-memory lease recorded by the launcher (``current_game_lease``) names one
process this ok-spa session started; every check re-reads that lease and stops
the moment it changes.  The default path sends a normal close request to that
process' main window and, if the game opens its own top-level exit dialog,
confirms it through the validated foreground click helper.  Force termination
happens only with the second opt-in switch, only for the single leased PID,
and only when no dialog is present.

Both switches are off by default.  The main switch can be turned on from the
Daily Tasks page; the force switch remains an advanced task setting.

Exit is reported only after two independent probes observe the process gone.
Anything unconfirmed is recorded as unconfirmed and never changes the daily
result.  All side effects are injectable so tests drive the state machine
without real processes, windows, clocks or input.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
import time

from ok import Logger

from src.task_control import task_stopped

logger = Logger.get_logger(__name__)

CLOSE_AFTER_DAILY_KEY = "Close Game After Daily Tasks"
FORCE_CLOSE_AFTER_TIMEOUT_KEY = "Force Close Game Process After Graceful Timeout"

# Tunables; the first real-machine calibration pass still has to confirm them.
GRACEFUL_TIMEOUT_S = 20.0
FORCE_TIMEOUT_S = 10.0
POLL_INTERVAL_S = 0.25
SETTLE_S = 0.5
CONFIRM_RETRY_S = 0.5
PROMPT_RETRY_S = 2.0
MAX_CONFIRM_CLICKS = 2
WM_CLOSE = 0x0010

EXIT_WORDS = ("退出", "关闭", "结束", "离开", "quit", "exit", "close")
PROMPT_EXCLUDE_WORDS = (
    "更新", "登录", "奖励", "下载", "重启", "实名", "防沉迷",
    "update", "upgrade", "login", "log in", "sign in", "reward", "download",
    "restart", "patch",
)
CONFIRM_WORDS = ("确定", "确认", "退出", "是", "yes", "ok", "confirm", "exit", "quit")
CANCEL_WORDS = ("取消", "否", "返回", "继续", "cancel", "no", "back", "continue")

_ASCII_WORD = re.compile(r"^[a-z]+$")

UNVERIFIED_NOTE = (
    "The close-dialog path and the force-termination path have not been "
    "verified against the real game; the outcome only reflects the probes "
    "and window observations made here."
)


@dataclass(frozen=True)
class PromptButton:
    """One UIA button of a candidate exit dialog, in screen pixels."""

    name: str
    left: int
    top: int
    right: int
    bottom: int

    @property
    def center(self):
        return ((self.left + self.right) // 2, (self.top + self.bottom) // 2)


@dataclass(frozen=True)
class PromptWindow:
    """What UIA exposed for one top-level window of the leased PID."""

    hwnd: int
    title: str
    text: str
    buttons: tuple = ()


def _contains_word(text, word):
    if _ASCII_WORD.match(word):
        return re.search(rf"(?<![a-z]){re.escape(word)}(?![a-z])", text) is not None
    return word in text


def _contains_any(text, words):
    lowered = str(text or "").casefold()
    return any(_contains_word(lowered, word) for word in words)


def recognize_prompt(window):
    """Return the single confirm button of an exit dialog, or ``None``.

    Recognition is deliberately strict: the window must mention leaving the
    game and must not look like an update/login/reward prompt, and exactly one
    of its buttons may match the confirm words without matching cancel words.
    """
    if window is None:
        return None
    text = f"{window.title}\n{window.text}"
    if not _contains_any(text, EXIT_WORDS) or _contains_any(text, PROMPT_EXCLUDE_WORDS):
        return None
    candidates = []
    for button in getattr(window, "buttons", ()) or ():
        name = str(getattr(button, "name", "") or "")
        if not _contains_any(name, CONFIRM_WORDS) or _contains_any(name, CANCEL_WORDS):
            continue
        if button.right <= button.left or button.bottom <= button.top:
            continue
        candidates.append(button)
    if len(candidates) != 1:
        return None
    return candidates[0]


def _default_lease_provider():
    from src.game_process_lease import current_game_lease
    return current_game_lease()


def _default_probe(lease):
    from src.game_process_lease import probe_game_lease
    return probe_game_lease(lease)


def _default_window_for_pid(pid):
    from src.quick_launch import find_game_window
    return find_game_window(pid=pid)


def _default_post_close(hwnd, message):
    import win32con
    import win32gui
    return win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)


def _default_click_point(hwnd, x, y, *, expected_pid):
    from src.compat.ok_script.screen_click import click_screen_point
    click_screen_point(hwnd, x, y, expected_pid=expected_pid)


def _default_terminate(lease):
    import psutil
    process = psutil.Process(lease.pid)
    if abs(float(process.create_time()) - lease.create_time) > 1e-3:
        # The PID was reused: this is no longer the process we were leased.
        raise psutil.NoSuchProcess(lease.pid)
    process.terminate()


def _default_list_windows(pid):
    """Visible top-level windows owned by ``pid`` (Win32, read-only)."""
    import win32gui
    import win32process
    found = []

    def collect(hwnd, _):
        try:
            _thread, owner = win32process.GetWindowThreadProcessId(hwnd)
            if owner == pid and win32gui.IsWindowVisible(hwnd):
                found.append(int(hwnd))
        except Exception:
            pass
        return True

    # Enumeration errors propagate on purpose: callers must treat "could not
    # list the windows" as "cannot rule out a dialog", never as "no dialog".
    win32gui.EnumWindows(collect, None)
    return found


def _default_read_prompt(hwnd):
    """Read title, descendant names and button rectangles through UIA.

    Read-only: nothing is invoked.  Any failure yields ``None`` so the dialog
    stays unrecognised instead of being guessed.
    """
    try:
        import win32gui
        from src import quick_launch
        title = win32gui.GetWindowText(hwnd) or ""
        uia, UIA = quick_launch._get_uia()
        root = uia.ElementFromHandle(hwnd)
        if root is None:
            return None
        elements = root.FindAll(UIA.TreeScope_Descendants, uia.CreateTrueCondition())
        button_type = getattr(UIA, "UIA_ButtonControlTypeId", 50000)
        text_type = getattr(UIA, "UIA_TextControlTypeId", 50020)
        texts = []
        buttons = []
        for index in range(elements.Length):
            element = elements.GetElement(index)
            name = (element.CurrentName or "").strip()
            if not name:
                continue
            control_type = int(element.CurrentControlType)
            if control_type == int(button_type):
                rect = element.CurrentBoundingRectangle
                buttons.append(PromptButton(
                    name, int(rect.left), int(rect.top), int(rect.right), int(rect.bottom),
                ))
            elif control_type == int(text_type) or name not in texts:
                if name not in texts:
                    texts.append(name)
        return PromptWindow(hwnd=int(hwnd), title=title, text="\n".join(texts), buttons=tuple(buttons))
    except Exception as error:
        logger.debug(f"game_close: failed to read prompt window {hwnd}: {error}")
        return None


def _click_refusal_reason(error):
    message = str(error)
    lowered = message.casefold()
    if "遮挡" in message or "covered" in lowered:
        return "covered"
    if "最小化" in message or "不可见" in message or "hidden" in lowered:
        return "hidden"
    if "不属于预期" in message or "所属进程" in message:
        return "stale"
    if "前台" in message or "焦点" in message or "foreground" in lowered or "focus" in lowered:
        return "foreground_refused"
    return "click_refused"


def _terminate_error_code(error):
    try:
        import psutil
    except Exception:
        return "terminate_failed"
    if isinstance(error, psutil.AccessDenied):
        return "access_denied"
    if isinstance(error, psutil.NoSuchProcess):
        return "no_such_process"
    return "terminate_failed"


def _field(item, name, default=None):
    if isinstance(item, dict):
        return item.get(name, default)
    return getattr(item, name, default)


def _run_complete(report):
    """True only for a completed, successful run whose every module returned home."""
    if not isinstance(report, dict):
        return False
    if report.get("status") != "completed" or report.get("success") is not True:
        return False
    modules = report.get("modules")
    if modules is None:
        modules = report.get("results")
    if not modules:
        return False
    for item in modules:
        if _field(item, "status") != "completed" or _field(item, "success") is not True:
            return False
        if _field(item, "returned_home") is not True:
            return False
    return True


def close_game_after_daily(
    task,
    *,
    report,
    world_check,
    lease_provider=None,
    probe=None,
    window_for_pid=None,
    click_point=None,
    post_close=None,
    terminate=None,
    clock=None,
    sleep=None,
    list_windows=None,
    read_prompt=None,
    graceful_timeout=GRACEFUL_TIMEOUT_S,
    force_timeout=FORCE_TIMEOUT_S,
    settle=SETTLE_S,
):
    """Try to close the leased game after a completed daily run.

    Returns ``None`` when the first switch is off (nothing is read or
    touched); otherwise a JSON-serialisable report block.  Never raises for a
    close failure: the caller keeps its daily status untouched.
    """
    config = getattr(task, "config", None) or {}
    if not bool(config.get(CLOSE_AFTER_DAILY_KEY, False)):
        return None
    force_enabled = bool(config.get(FORCE_CLOSE_AFTER_TIMEOUT_KEY, False))
    lease_provider = lease_provider or _default_lease_provider
    probe = probe or _default_probe
    window_for_pid = window_for_pid or _default_window_for_pid
    click_point = click_point or _default_click_point
    post_close = post_close or _default_post_close
    terminate = terminate or _default_terminate
    clock = clock or time.monotonic
    sleep = sleep or time.sleep
    list_windows = list_windows or _default_list_windows
    read_prompt = read_prompt or _default_read_prompt
    actions = []

    def block(outcome, *, attempted=False, pid=None, verified_exit=False, reason=""):
        return {
            "outcome": outcome,
            "attempted": bool(attempted),
            "forced": "terminate" in actions,
            "pid": pid,
            "verified_exit": bool(verified_exit),
            "actions": list(actions),
            "reason": str(reason or ""),
        }

    # ---- PREFLIGHT: every check is read-only ---------------------------------
    if not _run_complete(report):
        return block("skipped_run_incomplete", reason="run_incomplete")
    if task_stopped(task):
        return block("skipped_stop_requested", reason="stop_requested")
    try:
        world_ok = bool(world_check())
    except Exception as error:
        logger.info(f"game_close: world check failed: {error}")
        world_ok = False
    if not world_ok:
        return block("skipped_world_unconfirmed", reason="world_unconfirmed")
    lease = lease_provider()
    if lease is None:
        return block("skipped_not_owned", reason="not_owned")
    pid = int(lease.pid)

    def confirm_exited_after_settle():
        """Turn one "exited" observation into a verified result or a state.

        A single probe never proves the process is gone: stop requests and the
        lease are checked again, one settle interval passes, and only a second
        independent "exited" probe reports ``skipped_already_exited`` as
        verified.  ``alive`` means the process was only just exiting; the
        normal flow continues.  Anything else stays unverified.
        """
        if task_stopped(task):
            return block("aborted_stop_requested", pid=pid, reason="stop_requested"), None
        if lease_provider() != lease:
            return block("aborted_lease_changed", pid=pid, reason="lease_changed"), None
        sleep(settle)
        if task_stopped(task):
            return block("aborted_stop_requested", pid=pid, reason="stop_requested"), None
        if lease_provider() != lease:
            return block("aborted_lease_changed", pid=pid, reason="lease_changed"), None
        second = probe(lease)
        if second == "exited":
            return block("skipped_already_exited", pid=pid, verified_exit=True, reason="already_exited"), None
        if second == "alive":
            return None, "alive"
        return block("skipped_unverified_identity", pid=pid, reason="probe_unknown"), None

    state = probe(lease)
    if state == "exited":
        finished, state = confirm_exited_after_settle()
        if finished is not None:
            return finished
    if state != "alive":
        return block("skipped_unverified_identity", pid=pid, reason="probe_unknown")
    try:
        hwnd = int(window_for_pid(pid=pid) or 0)
    except Exception as error:
        logger.info(f"game_close: game window lookup failed: {error}")
        hwnd = 0
    if not hwnd:
        return block("skipped_no_window", pid=pid, reason="no_window")
    # Last look before the first side effect.
    if task_stopped(task):
        return block("skipped_stop_requested", pid=pid, reason="stop_requested")
    if lease_provider() != lease:
        return block("aborted_lease_changed", pid=pid, reason="lease_changed")
    state = probe(lease)
    if state == "exited":
        finished, state = confirm_exited_after_settle()
        if finished is not None:
            return finished
    if state != "alive":
        return block("skipped_unverified_identity", pid=pid, reason="probe_unknown")
    if task_stopped(task):
        return block("skipped_stop_requested", pid=pid, reason="stop_requested")
    if lease_provider() != lease:
        return block("aborted_lease_changed", pid=pid, reason="lease_changed")

    # ---- GRACEFUL: one normal close request, then observe -------------------
    actions.append("wm_close")
    try:
        post_close(hwnd, WM_CLOSE)
    except Exception as error:
        logger.info(f"game_close: WM_CLOSE delivery failed: {error}")

    started = clock()
    deadline = started + float(graceful_timeout)
    confirm_clicks = 0
    last_click_at = None
    next_click_at = started
    prompt_present = False
    prompt_reason = ""
    state = "alive"

    while True:
        if task_stopped(task):
            return block("aborted_stop_requested", attempted=True, pid=pid, reason="stop_requested")
        if lease_provider() != lease:
            return block("aborted_lease_changed", attempted=True, pid=pid, reason="lease_changed")
        state = probe(lease)
        if state == "exited":
            sleep(settle)
            if task_stopped(task):
                return block("aborted_stop_requested", attempted=True, pid=pid, reason="stop_requested")
            if lease_provider() != lease:
                return block("aborted_lease_changed", attempted=True, pid=pid, reason="lease_changed")
            reverified = probe(lease)
            if reverified == "exited":
                return block("closed_gracefully", attempted=True, pid=pid, verified_exit=True)
            state = reverified if reverified else "unknown"

        candidates = []
        try:
            candidates = [int(w) for w in (list_windows(pid) or []) if int(w) != hwnd]
        except Exception as error:
            logger.info(f"game_close: window enumeration failed: {error}")
            candidates = []
        prompt_present = bool(candidates)
        if prompt_present:
            window = read_prompt(candidates[0])
            button = recognize_prompt(window)
            if button is None:
                return block("confirmation_unconfirmed", attempted=True, pid=pid, reason="dialog_unrecognized")
            if confirm_clicks >= MAX_CONFIRM_CLICKS:
                if last_click_at is not None and clock() - last_click_at >= PROMPT_RETRY_S:
                    return block("confirmation_unconfirmed", attempted=True, pid=pid, reason="dialog_still_open")
            elif state == "alive" and clock() >= next_click_at:
                try:
                    click_point(window.hwnd, *button.center, expected_pid=pid)
                except Exception as error:
                    prompt_reason = _click_refusal_reason(error)
                    next_click_at = clock() + CONFIRM_RETRY_S
                    logger.info(f"game_close: exit prompt click refused: {error}")
                else:
                    confirm_clicks += 1
                    actions.append("confirm_click")
                    last_click_at = clock()
                    next_click_at = last_click_at + PROMPT_RETRY_S
        if clock() >= deadline:
            break
        sleep(POLL_INTERVAL_S)

    if prompt_present:
        reason = prompt_reason or ("probe_unknown" if state == "unknown" else "dialog_unconfirmed")
        return block("confirmation_unconfirmed", attempted=True, pid=pid, reason=reason)
    if state == "unknown":
        # Identity of the process could not be confirmed at the end of the
        # graceful wait; never escalate to force-kill on an unknown process.
        return block("graceful_unverified", attempted=True, pid=pid, reason="probe_unknown")
    if not force_enabled:
        return block(
            "graceful_unverified", attempted=True, pid=pid,
            reason="probe_unknown" if state == "unknown" else "timeout",
        )

    # ---- FORCE: second opt-in switch, single leased PID, no dialog present --
    if task_stopped(task):
        return block("aborted_stop_requested", attempted=True, pid=pid, reason="stop_requested")
    if lease_provider() != lease:
        return block("aborted_lease_changed", attempted=True, pid=pid, reason="lease_changed")
    try:
        still_open = [int(w) for w in (list_windows(pid) or []) if int(w) != hwnd]
    except Exception as error:
        logger.info(f"game_close: window enumeration failed before force: {error}")
        return block("confirmation_unconfirmed", attempted=True, pid=pid, reason="window_enumeration_failed")
    if still_open:
        return block("confirmation_unconfirmed", attempted=True, pid=pid, reason=prompt_reason or "dialog_still_open")
    state = probe(lease)
    if state == "exited":
        sleep(settle)
        if task_stopped(task):
            return block("aborted_stop_requested", attempted=True, pid=pid, reason="stop_requested")
        if lease_provider() != lease:
            return block("aborted_lease_changed", attempted=True, pid=pid, reason="lease_changed")
        if probe(lease) == "exited":
            return block("closed_gracefully", attempted=True, pid=pid, verified_exit=True)
        state = probe(lease)
    if state != "alive":
        return block("force_unverified", attempted=True, pid=pid, reason="probe_unknown")
    if task_stopped(task):
        return block("aborted_stop_requested", attempted=True, pid=pid, reason="stop_requested")
    if lease_provider() != lease:
        return block("aborted_lease_changed", attempted=True, pid=pid, reason="lease_changed")
    try:
        terminate(lease)
    except Exception as error:
        logger.info(f"game_close: terminate failed: {error}")
        return block("force_failed", attempted=True, pid=pid, reason=_terminate_error_code(error))
    actions.append("terminate")

    deadline = clock() + float(force_timeout)
    while True:
        if task_stopped(task):
            return block("aborted_stop_requested", attempted=True, pid=pid, reason="stop_requested")
        if lease_provider() != lease:
            return block("aborted_lease_changed", attempted=True, pid=pid, reason="lease_changed")
        state = probe(lease)
        if state == "exited":
            sleep(settle)
            if task_stopped(task):
                return block("aborted_stop_requested", attempted=True, pid=pid, reason="stop_requested")
            if lease_provider() != lease:
                return block("aborted_lease_changed", attempted=True, pid=pid, reason="lease_changed")
            if probe(lease) == "exited":
                return block("closed_by_force", attempted=True, pid=pid, verified_exit=True)
            state = "unknown"
        if clock() >= deadline:
            return block(
                "force_unverified", attempted=True, pid=pid,
                reason="probe_unknown" if state == "unknown" else "timeout",
            )
        sleep(POLL_INTERVAL_S)


def close_message(block):
    """One-line user-facing note for a close block, or ``None`` for no attempt."""
    if not block or not block.get("attempted"):
        return None
    outcome = block.get("outcome")
    pid = block.get("pid")
    if outcome == "closed_gracefully":
        return f"Game: closed (PID {pid} exit verified)."
    if outcome == "closed_by_force":
        return f"Game: force-closed (PID {pid} exit verified)."
    if outcome in ("confirmation_unconfirmed", "graceful_unverified", "force_unverified", "force_failed"):
        return f"Game: close not confirmed; the process may still be running (PID {pid}, {outcome})."
    if outcome == "aborted_stop_requested":
        return f"Game: close aborted by stop request; exit not verified (PID {pid})."
    if outcome == "aborted_lease_changed":
        return f"Game: close aborted because the game lease changed; exit not verified (PID {pid})."
    return None
