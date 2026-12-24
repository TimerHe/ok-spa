"""Coordinate the held light attack with dodge / resolve prompt responses.

The game's simplified combat expects a held left mouse button for its combo.
Shift (dodge) and right-click (resolve) interrupt that hold, so prompt tasks
temporarily release the button, send their own input, then let AutoBattle
press and hold left again immediately after the response.
"""

from contextlib import contextmanager
from threading import RLock
import time

from ok import Logger

logger = Logger.get_logger(__name__)


def _release_after_failed_click(interaction, name):
    """Best-effort button release after a failed foreground lock click.

    ``interaction.click()`` presses the button itself, so a failure may happen
    after the down event.  This recovery path deliberately skips the focus
    gate: the button must be released even if focus changed mid-click.
    """
    from src.compat.ok_script.interactions import is_pydirect_interaction

    is_pydirect = is_pydirect_interaction(interaction)
    try:
        if is_pydirect:
            # PyDirectInteraction.click() drives buttons through the ``mouse``
            # library's per-button primitives; its own mouse_down/mouse_up map
            # a middle-button request to the right button, so they cannot undo
            # a middle press.
            import mouse
            mouse.release(name)
        else:
            # Pynput: release the very Button object the click pressed, via the
            # compat release adapter, which uses the same controller accessor
            # the framework's click uses but skips its focus gate.
            from src.compat.ok_script.forced_release import force_release_input
            force_release_input(interaction, "mouse", name)
    except Exception:
        logger.exception(f"failed to release the {name} button after a lock click error")


def send_lock_click(button="middle", hold_seconds=0.045, interaction=None, *, stopped=None):
    """Send the configured target-lock click through the selected input backend.

    Returns True when the click was sent and False when it was refused or
    failed.  Input problems are logged instead of raised so a trigger tick
    keeps running.

    Background backends keep their coordinate-free path: PostMessage posts the
    button-down/up to the game window without focus, and ChildSession forwards
    the press to the agent inside the child session, so the host's own cursor
    and buttons are never touched.

    Foreground clicks go through ok-script's public ``interaction.click`` at
    the current cursor position, after the shared input guard checked that the
    task is still running (``stopped``), the game still has focus and the user
    is not holding a control.  Both real foreground backends send a real
    middle button: Pynput directly, PyDirect through the ``mouse`` library used
    by its ``click`` (its ``mouse_down``/``mouse_up`` only know left/right, so
    the lock click is not built from them).
    """
    from src.input_guard import (
        InputGuard,
        held_user_controls,
        is_background_interaction,
        is_child_session_interaction,
    )

    name = str(button).strip().lower()
    if name not in ("left", "middle", "right"):
        raise ValueError(f"unsupported lock button: {button!r}")
    if is_background_interaction(interaction) or is_child_session_interaction(interaction):
        # PostMessage 的 Down 复用上次鼠标位置；子会话的 Down 若不带坐标则按
        # agent 内当前指针位置按下。两者都先移到画面中央确保有有效坐标。
        # 真实 ok-script 交互对象把画面尺寸放在 capture 上；width/height 是
        # 供轻量测试替身直接声明尺寸的兼容路径。
        capture = getattr(interaction, "capture", None)
        width = int(getattr(capture, "width", 0) or getattr(interaction, "width", 0) or 0)
        height = int(getattr(capture, "height", 0) or getattr(interaction, "height", 0) or 0)
        if width > 0 and height > 0:
            interaction.move(width // 2, height // 2)
        interaction.mouse_down(key=name)
        try:
            time.sleep(float(hold_seconds))
        finally:
            interaction.mouse_up(key=name)
        return True

    if not supports_stationary_click(interaction):
        logger.warning(
            f"target-lock {name} click skipped: the interaction is not an ok-script "
            "foreground backend, so only background clicks are supported"
        )
        return False
    if stopped is None:
        logger.warning(f"target-lock {name} click skipped: no task stop check was provided")
        return False
    clickable = getattr(interaction, "clickable", None)
    decision = InputGuard(
        stopped=stopped,
        foreground=lambda: bool(callable(clickable) and clickable()),
        user_controls=held_user_controls,
    ).check()
    if not decision.ok:
        logger.info(f"target-lock {name} click skipped: {decision.code}: {decision.detail}")
        return False
    try:
        interaction.click(x=-1, y=-1, key=name, down_time=float(hold_seconds))
    except Exception:
        logger.exception(f"target-lock {name} click failed; releasing the button")
        _release_after_failed_click(interaction, name)
        return False
    return True


def send_middle_click(hold_seconds=0.045, interaction=None, *, stopped=None):
    """Backward-compatible helper for the default middle-button lock."""
    return send_lock_click(
        "middle", hold_seconds=hold_seconds, interaction=interaction, stopped=stopped
    )


def supports_stationary_click(interaction):
    """Whether ``right_click(-1, -1)`` presses at the current cursor position.

    Only ok-script's real foreground backends use (-1, -1) as that sentinel.
    Background backends instead reuse an earlier posted position, so they must
    keep receiving the prompt coordinates.  The backend classification lives in
    ``src.compat.ok_script.interactions``: it checks ``isinstance`` against the
    classes ok-script 3.0.31 exports, so subclasses count while mocks and test
    doubles that only borrow a class name do not.  The import is lazy and a
    missing framework class fails closed.
    """
    from src.compat.ok_script.interactions import is_foreground_interaction

    return is_foreground_interaction(interaction)


def supports_mouse_hold_state(interaction):
    """Whether the backend can attest which route currently owns a held button."""
    return callable(getattr(interaction, "mouse_hold_state", None))


def mouse_hold_state(interaction, key="left"):
    """Read the backend's route attestation, or None when it cannot provide one.

    A backend which supports attestation returns None for a button it no longer
    owns.  Exceptions are treated as "unknown" so a read-only route probe never
    makes a still-valid hold look released; callers can distinguish unsupported
    backends with :func:`supports_mouse_hold_state`.
    """
    query = getattr(interaction, "mouse_hold_state", None)
    if not callable(query):
        return None
    try:
        return query(str(key).strip().lower())
    except Exception:
        logger.debug("mouse hold route probe failed", exc_info=True)
        return None


def refresh_mouse_hold(interaction, key="left"):
    """Ask the backend to re-post an owned background hold on a fresh frame.

    A backend without this optional capability keeps the old single-post
    behaviour.  A refusal, throttled call or exhausted retry budget all return
    False; the caller still owns the hold and releases it through its normal
    path.  The backend enforces route, input ownership and retry limits.
    """
    refresh = getattr(interaction, "refresh_mouse_hold", None)
    if not callable(refresh):
        return False
    try:
        return bool(refresh(str(key).strip().lower()))
    except Exception:
        logger.debug("mouse hold refresh failed", exc_info=True)
        return False


# GetAsyncKeyState virtual-key codes for controls that break a held combo.
# Right-click is Resolve and Shift is Dodge: a manual press of either makes
# the game drop the combo even though our left button is still physically
# down.  The left button itself is tracked separately.
_LEFT_BUTTON_VK = 0x01
_INTERRUPT_KEYS = (("right_button", 0x02), ("shift", 0x10))
_KEY_DOWN = 0x8000
_KEY_PRESSED_SINCE_LAST = 0x0001


def _async_key_state(vk):
    """Raw GetAsyncKeyState word, or None when the OS state is unavailable."""
    try:
        import ctypes
        return int(ctypes.windll.user32.GetAsyncKeyState(vk))
    except Exception:
        return None


def host_left_button_down():
    """Whether the OS sees the left mouse button held, or None if unknown.

    AutoBattle's ``_holding_attack`` flag only knows about releases the task
    made itself.  A manual left click releases the button behind its back, so
    the game stops receiving the hold while the flag still says "held".  Only
    the "currently down" bit is used; Pynput/PyDirect synthetic input updates
    the same state, so the task's own hold reads as down.
    """
    state = _async_key_state(_LEFT_BUTTON_VK)
    if state is None:
        return None
    return bool(state & _KEY_DOWN)


def drain_interrupt_presses():
    """Names of dodge/resolve controls pressed since the previous call.

    ``GetAsyncKeyState`` sets the low bit once per press, for real and
    synthetic input alike, and clears it when read.  A user tapping Shift or
    right-click during AutoBattle's hold breaks the game's combo; reporting
    that press lets AutoBattle release and re-press left to start a new one.
    The low bit (not the down bit) is used so holding a key down does not
    re-trigger on every poll.  Returns None when the OS state cannot be read.
    """
    pressed = []
    for name, vk in _INTERRUPT_KEYS:
        state = _async_key_state(vk)
        if state is None:
            return None
        if state & _KEY_PRESSED_SINCE_LAST:
            pressed.append(name)
    return tuple(pressed)


def clear_interrupt_presses():
    """Forget presses already accounted for, such as our own synthetic input."""
    drain_interrupt_presses()


class CombatInputCoordinator:
    def __init__(self):
        self._lock = RLock()
        self._attacker = None
        self._suspended_attacker = None
        self._exclusive_owner = None
        self._exclusive_depth = 0
        self._response_depth = 0

    def bind_attacker(self, task):
        with self._lock:
            self._attacker = task

    def unbind_attacker(self, task):
        with self._lock:
            if self._attacker is task:
                self._attacker = None
            if self._suspended_attacker is task:
                self._suspended_attacker = None

    def is_prompt_response_active(self):
        with self._lock:
            return self._response_depth > 0

    def can_drive(self, owner):
        """Return whether ``owner`` may send combat input right now.

        A one-shot training run takes exclusive ownership of the simplified
        combat for the duration of its fight.  Trigger tasks must then yield
        instead of adding a second attacker (or a second target-lock click).
        Outside such a run every task may drive as before.
        """
        with self._lock:
            return self._exclusive_owner in (None, owner)

    @contextmanager
    def exclusive_input(self, owner):
        """Temporarily make ``owner`` the only combat input driver.

        The lock is not held while the fight runs: it is used only to change
        ownership and suspend an already-held trigger attack.  Otherwise the
        trigger loop would block on ``guard()`` and could not observe that it
        is supposed to yield.  Re-entering from the same owner is harmless.
        """
        with self._lock:
            current = self._exclusive_owner
            if current is not None and current is not owner:
                raise RuntimeError("另一个战斗流程正在使用自动战斗输入")
            first = current is None
            if first:
                self._exclusive_owner = owner
            self._exclusive_depth += 1
            if first:
                attacker = self._attacker
                if attacker is not None and attacker is not owner:
                    try:
                        # The trigger starts again from a fresh frame after the
                        # one-shot fight; do not resume its old hold here.
                        attacker.suspend_attack_for_prompt()
                    except Exception:
                        logger.exception("failed to suspend trigger attack for training")
        try:
            yield
        finally:
            with self._lock:
                self._exclusive_depth = max(0, self._exclusive_depth - 1)
                if self._exclusive_depth == 0:
                    if self._exclusive_owner is owner:
                        self._exclusive_owner = None

    @contextmanager
    def guard(self):
        """Serialize an auto-battle input decision with prompt responses."""
        with self._lock:
            yield

    @contextmanager
    def prompt_response(self):
        """Release a held attack around one prompt action and chain it back."""
        with self._lock:
            self._response_depth += 1
            attacker = self._attacker
            if attacker is not None and self._suspended_attacker is None:
                try:
                    if attacker.suspend_attack_for_prompt():
                        self._suspended_attacker = attacker
                except Exception:
                    logger.exception("failed to suspend held attack for prompt response")
        try:
            yield
        finally:
            attacker = None
            with self._lock:
                self._response_depth = max(0, self._response_depth - 1)
                if self._response_depth == 0 and self._suspended_attacker is not None:
                    attacker = self._suspended_attacker
                    self._suspended_attacker = None
            if attacker is not None:
                try:
                    attacker.resume_attack_after_prompt()
                except Exception:
                    logger.exception("failed to resume held attack after prompt response")


combat_input = CombatInputCoordinator()
