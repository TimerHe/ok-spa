import threading
import time

from ok import Logger, communicate
from src.battle_vision import find_combat_hud, find_locked_marker
from src.combat_input import (
    clear_interrupt_presses,
    combat_input,
    drain_interrupt_presses,
    host_left_button_down,
    mouse_hold_state,
    refresh_mouse_hold,
    send_lock_click,
    supports_mouse_hold_state,
    supports_stationary_click,
)
from src.diagnostic_log import record_diagnostic
from src.held_inputs import register_pause_listener
from src.runtime_clock import active_monotonic
from src.tasks.GameTriggerTask import GameTriggerTask
from src.tasks.fresh_frame import FreshFrameMixin
from src.task_icons import task_icon
from src.tasks.foreground import ForegroundGuard
from src.task_control import task_stopped

logger = Logger.get_logger(__name__)

# Combat effects can hide the HUD for a few frames.  Keep an existing hold over
# that gap, but require a fresh HUD observation before ever starting a hold.
_HUD_LOSS_GRACE_SECONDS = 0.35
_DEFAULT_LOCK_THRESHOLD = 0.72
_DEFAULT_HUD_THRESHOLD = 0.55
# A middle-click is issued once per combat session, not once per screenshot.
# Preserve that session over a longer phase gap so returning combat does not
# toggle the game's lock off again.  Five seconds without a HUD starts fresh.
_LOCK_SESSION_GAP_SECONDS = 5.0


class AutoBattleTask(FreshFrameMixin, ForegroundGuard, GameTriggerTask):
    """Trigger task: lock a target and hold left click during simplified combat.

    The fixed simplified-combat HUD gates every new attack.  On a new combat
    session the task sends the configured lock-button click once (unless Auto
    Lock is off or a locked reticle is already visible), then holds left for
    combos.  An existing hold survives a short HUD gap caused by effects, while
    an independent deadline releases it if the next screenshot is late or
    combat has ended.  Dodge and resolve responses suspend the hold and chain
    it back when their action ends.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.icon = task_icon("battle")
        self.name = "Auto Battle"
        self.description = (
            "For in-game simplified combat with offensive assistance enabled: when the combat "
            "HUD appears, press the configured lock button once (middle by default), then hold "
            "the left button for combos. Turn Auto Lock off to lock targets manually. An already "
            "locked target is left alone. Keep the hold through brief HUD gaps in combat effects, "
            "and release it when combat cannot be confirmed. Keep Auto Resolve and Auto Dodge "
            "enabled for prompt responses."
        )
        self.trigger_branch = "Combat Assist"
        self.trigger_interval = 0.12
        self._state_lock = threading.RLock()
        self._holding_attack = False
        self._last_hud_at = 0.0
        self._lock_session_active = False
        self._grace_timer = None
        self._grace_generation = 0
        self._last_diagnostic_state = None
        self._pause_listener_unregister = None
        self.default_config.update({
            "_enabled": True,
            "Auto Lock": True,
            "Lock Button": "middle",
            "Lock Threshold": _DEFAULT_LOCK_THRESHOLD,
            "Combat HUD Threshold": _DEFAULT_HUD_THRESHOLD,
            "HUD Loss Grace (s)": _HUD_LOSS_GRACE_SECONDS,
            "Lock Session Gap (s)": _LOCK_SESSION_GAP_SECONDS,
        })
        self.config_description.update({
            "Auto Lock": "Automatically click Lock Button when combat starts. Off: hold left "
                         "only after you lock a target manually.",
            "Lock Button": "Mouse button used once to try to lock a target at the start of a fight.",
            "Lock Threshold": "Reticle match score needed to skip the automatic lock click "
                              "(0.30-0.99; default 0.72).",
            "Combat HUD Threshold": "Combat HUD match score required to start or keep attacking "
                                    "(0.30-0.99; default 0.55).",
            "HUD Loss Grace (s)": "Seconds an existing attack hold survives a missing combat HUD "
                                  "(0-10; default 0.35).",
            "Lock Session Gap (s)": "Seconds without the HUD before a new fight gets another "
                                    "automatic lock click (0-60; default 5.0).",
        })
        self.config_type.update({
            "Lock Button": {
                "options": ["left", "middle", "right"],
            },
        })

    def on_create(self):
        super().on_create()
        combat_input.bind_attacker(self)
        self._pause_listener_unregister = register_pause_listener(
            self, self._on_held_inputs_released)
        communicate.executor_paused.connect(self._on_executor_paused)

    def on_destroy(self):
        if self._pause_listener_unregister is not None:
            self._pause_listener_unregister()
            self._pause_listener_unregister = None
        self._release_inputs("destroy")
        combat_input.unbind_attacker(self)
        try:
            communicate.executor_paused.disconnect(self._on_executor_paused)
        except Exception:
            pass
        super().on_destroy()

    def disable(self):
        self._release_inputs("disable")
        super().disable()

    def _on_executor_paused(self, paused=False):
        if paused:
            self._release_inputs("executor_paused")

    def _on_held_inputs_released(self):
        """Forget the hold after the pause controller released it at OS level."""
        with self._state_lock:
            was_holding = self._holding_attack
            self._cancel_grace_timer_locked()
            self._holding_attack = False
            self._lock_session_active = False
            self._last_hud_at = 0.0
            if was_holding:
                record_diagnostic(
                    self, "attack_hold", action="release", result="ok",
                    reason="pause_raw_release",
                )
            self.info_set("State", "Waiting for Game")
            self._record_state("paused_inputs_released", interval=2.0)

    def validate_config(self, key, value):
        if key == "Auto Lock":
            if not isinstance(value, bool):
                return "Auto Lock must be true or false."
            return None
        if key == "Lock Button":
            if not isinstance(value, str) or value.strip().lower() not in ("left", "middle", "right"):
                return "Lock Button must be left, middle or right."
            return None
        if key in ("Lock Threshold", "Combat HUD Threshold"):
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0.30 <= value <= 0.99:
                return f"{key} must be a number between 0.30 and 0.99."
            return None
        if key == "HUD Loss Grace (s)":
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 10:
                return "HUD Loss Grace must be between 0 and 10 seconds."
            return None
        if key == "Lock Session Gap (s)":
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 60:
                return "Lock Session Gap must be between 0 and 60 seconds."
            return None
        return None

    def _detect_combat_hud(self, frame):
        threshold = float(self.config.get("Combat HUD Threshold", _DEFAULT_HUD_THRESHOLD))
        return find_combat_hud(frame, threshold=threshold)

    def _session_gap(self):
        return float(self.config.get("Lock Session Gap (s)", _LOCK_SESSION_GAP_SECONDS))

    def _hud_loss_grace(self):
        return float(self.config.get("HUD Loss Grace (s)", _HUD_LOSS_GRACE_SECONDS))

    def _release_inputs(self, reason="release_inputs"):
        """Release the hold and forget the lock session (pause/disable/focus)."""
        with self._state_lock:
            self._release_attack(reason)
            self._lock_session_active = False
            self._last_hud_at = 0.0

    def _cancel_grace_timer_locked(self):
        self._grace_generation += 1
        timer = self._grace_timer
        self._grace_timer = None
        if timer is not None:
            timer.cancel()

    def _release_attack(self, reason="release_attack"):
        """Release only the held left button; keep the target-lock session."""
        with self._state_lock:
            self._cancel_grace_timer_locked()
            if not self._holding_attack:
                return
            interaction = self._interaction()
            try:
                released = self.mouse_up(key="left")
            except Exception as exc:
                record_diagnostic(
                    self, "attack_hold", action="release",
                    result="error", reason=reason,
                    error_type=type(exc).__name__, error=str(exc),
                )
                logger.exception("failed to release attack button")
                # A backend that keeps a failed release owned must be retried;
                # forgetting our flag here would orphan that real/posted hold.
                return
            else:
                # BaseTask.mouse_up discards the backend's return value.  For a
                # backend that can attest ownership, the ledger is the result.
                still_owned = (
                    supports_mouse_hold_state(interaction)
                    and mouse_hold_state(interaction, "left") is not None
                )
                record_diagnostic(
                    self, "attack_hold", action="release",
                    result="failed" if released is False or still_owned else "ok",
                    reason=reason,
                )
                if released is False or still_owned:
                    return
            self._holding_attack = False

    def _hold_attack(self, reason="combat_hud"):
        with self._state_lock:
            if not self._holding_attack:
                interaction = self._interaction()
                try:
                    pressed = self.mouse_down(key="left")
                except Exception as exc:
                    record_diagnostic(
                        self, "attack_hold", action="press", result="error",
                        reason=reason, error_type=type(exc).__name__, error=str(exc),
                    )
                    logger.exception("failed to hold attack button")
                    return
                if pressed is False:
                    record_diagnostic(
                        self, "attack_hold", action="press",
                        result="failed", reason=reason,
                    )
                    return
                # ok-script's BaseTask wrappers return None even when
                # CursorSyncBackground refused the press.  Its ownership
                # attestation is therefore the authoritative result for this
                # backend; legacy backends keep the existing contract.
                state_supported = supports_mouse_hold_state(interaction)
                state = (
                    mouse_hold_state(interaction, "left")
                    if state_supported else None
                )
                if state_supported and state is None:
                    record_diagnostic(
                        self, "attack_hold", action="press",
                        result="failed", reason=reason,
                    )
                    return
                self._holding_attack = True
                if self._uses_host_pointer():
                    # Our own lock click / prompt input must not be mistaken
                    # for a manual dodge or resolve on the next poll.
                    clear_interrupt_presses()
                if state is not None and not getattr(state, "current", False):
                    # The route changed between our press and recording it.
                    # The backend owns the button, so ask it to lift that hold;
                    # a failed lift keeps _holding_attack set for the next frame.
                    record_diagnostic(
                        self, "attack_hold", action="route_lost",
                        result="stale", reason=reason,
                        mode=getattr(state, "mode", "unknown"),
                    )
                    self._release_attack("route_changed_during_press")
                    return
                record_diagnostic(
                    self, "attack_hold", action="press",
                    result="ok", reason=reason,
                )

    def _interaction(self):
        return getattr(getattr(self, "executor", None), "interaction", None)

    def _refresh_background_attack(self):
        """Re-post a background hold after a fresh HUD; the backend bounds it."""
        if not refresh_mouse_hold(self._interaction(), "left"):
            return False
        record_diagnostic(
            self, "attack_hold", action="refresh", result="posted",
            reason="combat_hud",
        )
        return True

    def _uses_host_pointer(self):
        """Whether the hold is real OS input whose state can be probed."""
        return supports_stationary_click(self._interaction())

    def _attack_hold_lost(self):
        """Why a hold the task still tracks is gone, or None if it is intact.

        A manual left click releases the OS button behind the task's back, and
        a manual Shift / right-click (dodge / resolve) makes the game drop the
        combo while the button stays down.  Neither passes through the task's
        release paths, so without this probe the hold stays "held" forever
        until a prompt response happens to release and resume it.
        """
        interaction = self._interaction()
        if supports_mouse_hold_state(interaction):
            state = mouse_hold_state(interaction, "left")
            if state is not None and not getattr(state, "current", False):
                # CursorSyncBackground sends real holds when the game is in
                # front and posted holds otherwise.  A foreground switch (or a
                # rebound target window) changes that route; the button may
                # still be physically/message held, but the game has dropped
                # the combo.  The caller releases and re-presses on this frame.
                return str(getattr(state, "mode", "backend")) + "_route_stale"
        if not self._uses_host_pointer():
            return None
        down = host_left_button_down()
        if down is None:
            return None
        if not down:
            return "left_button_released"
        foreign = drain_interrupt_presses()
        if foreign:
            return "foreign_" + "_".join(foreign)
        return None

    def _record_state(self, state, *, interval=2.0, **fields):
        """Log state changes immediately and heartbeats at a bounded rate."""
        with self._state_lock:
            previous = self._last_diagnostic_state
            if state != previous:
                self._last_diagnostic_state = state
                record_diagnostic(
                    self, "battle_state", state=state,
                    previous=previous, transition=True, **fields,
                )
            else:
                record_diagnostic(
                    self, "battle_state", throttle_key=state, interval=interval,
                    state=state, **fields,
                )

    def _try_lock_target(self, frame):
        """Click the lock button once for a new fight, unless disabled or already locked."""
        if not self.config.get("Auto Lock", True):
            record_diagnostic(self, "target_lock", action="skip", result="ok", reason="auto_lock_off")
            return False
        threshold = float(self.config.get("Lock Threshold", _DEFAULT_LOCK_THRESHOLD))
        button = str(self.config.get("Lock Button", "middle")).strip().lower()
        try:
            already_locked = find_locked_marker(frame, threshold=threshold) is not None
        except Exception as exc:
            # Reticle detection is only an optimisation; failing to inspect it
            # must not prevent the normal auto-lock attempt.
            already_locked = False
            record_diagnostic(
                self, "target_lock", action="check", result="error",
                error_type=type(exc).__name__, error=str(exc),
            )
        else:
            if already_locked:
                record_diagnostic(
                    self, "target_lock", action="skip", result="ok",
                    reason="already_locked",
                )
                return False
        try:
            sent = send_lock_click(
                button,
                interaction=getattr(self.executor, "interaction", None),
                stopped=lambda: task_stopped(self),
            )
        except Exception as exc:
            # The left-button hold itself may still work with the game's
            # offensive assistance, so do not abort the attack on lock failure.
            record_diagnostic(
                self, "target_lock", action="press", result="error",
                reason="combat_start", error_type=type(exc).__name__, error=str(exc),
            )
            logger.exception("failed to send the automatic target-lock click")
            return False
        if sent is False:
            # 输入守卫拒绝或前台后端发送失败：不把这次锁定记为已发送。
            record_diagnostic(
                self, "target_lock", action="press", result="refused",
                reason="input_guard", button=button,
            )
            return False
        record_diagnostic(
            self, "target_lock", action="press", result="ok",
            reason="combat_start", button=button,
        )
        return True

    def _arm_grace_timer_locked(self, deadline):
        """Release independently of task polling if the HUD stays absent."""
        self._cancel_grace_timer_locked()
        token = self._grace_generation
        delay = max(0.0, deadline - active_monotonic(self))
        timer = threading.Timer(delay, self._on_hud_grace_deadline, args=(token, deadline))
        timer.daemon = True
        self._grace_timer = timer
        timer.start()

    def _on_hud_grace_deadline(self, token, deadline):
        with self._state_lock:
            if token != self._grace_generation or not self._holding_attack:
                return
            now = active_monotonic(self)
            if now < deadline:
                # Timers are allowed to wake a little early. Never shorten the
                # configured grace or release before its actual deadline.
                self._arm_grace_timer_locked(deadline)
                return
            self._release_attack("hud_grace_expired")
            self.info_set("State", "Waiting for Combat HUD")
            self._record_state("waiting_combat_hud", interval=2.0)

    def _on_hud_present_locked(self, frame, hud, now):
        previous_hud = self._last_hud_at
        continuing_session = (
            self._lock_session_active
            and previous_hud > 0.0
            and now - previous_hud <= self._session_gap()
        )
        was_holding = self._holding_attack
        if was_holding:
            lost_reason = self._attack_hold_lost()
            if lost_reason is not None:
                # The real button state says the combo was interrupted outside
                # this task.  Drop the stale hold and press again below rather
                # than waiting for a prompt response to reset the flag.
                record_diagnostic(
                    self, "attack_hold", action="lost", result="ok",
                    reason=lost_reason,
                )
                self._release_attack("attack_hold_lost")
                was_holding = False
        if was_holding and not continuing_session:
            # The trigger loop may have been paused without a missing-HUD
            # tick. Do not carry a stale hold into a later, separate fight.
            self._release_attack("lock_session_expired")
            was_holding = False
        self._lock_session_active = True
        self._last_hud_at = now
        # A visible HUD invalidates any pending release deadline.  A fresh one
        # is armed if the next frame stops confirming combat.
        self._cancel_grace_timer_locked()
        locked_now = False
        if not was_holding:
            if not continuing_session:
                locked_now = self._try_lock_target(frame)
            self._hold_attack("combat_hud")
        else:
            self._refresh_background_attack()
        self.info_set("State", "Attacking")
        self._record_state(
            "attacking_hud", interval=2.0,
            holding=self._holding_attack,
            hud_confidence=round(hud.confidence, 3),
            preprocess=getattr(hud, "preprocess", "normal"),
            locked_now=locked_now,
        )
        return self._holding_attack

    def _on_hud_missing_locked(self, now):
        if self._holding_attack:
            has_timestamp = self._last_hud_at > 0.0
            elapsed = now - self._last_hud_at if has_timestamp else float("inf")
            grace = self._hud_loss_grace()
            if elapsed <= grace:
                # Only an already-held attack can bridge a missing HUD.  This
                # covers ultimate/effect animations which hide the fixed HUD;
                # an attack can never start from this branch.
                self._arm_grace_timer_locked(self._last_hud_at + grace)
                self.info_set("State", "Attacking")
                self._record_state(
                    "attacking_hud_brief_gap", interval=2.0,
                    holding=True, hud_confidence=0.0,
                )
                return True
            self._release_attack("hud_grace_expired")
        if self._lock_session_active:
            if self._last_hud_at <= 0.0 or now - self._last_hud_at > self._session_gap():
                self._lock_session_active = False
        self.info_set("State", "Waiting for Combat HUD")
        self._record_state("waiting_combat_hud", interval=2.0)
        return False

    def suspend_attack_for_prompt(self):
        """Called by the coordinator right before a dodge / resolve action."""
        with self._state_lock:
            if not self._holding_attack:
                record_diagnostic(self, "attack_suspend", result=False, reason="not_holding")
                return False
            self._release_attack("prompt_suspend")
            record_diagnostic(self, "attack_suspend", result=True, reason="prompt_response")
            return True

    def resume_attack_after_prompt(self):
        """Press and hold left again as soon as the prompt action finishes."""
        reason = None
        if combat_input.is_prompt_response_active():
            reason = "prompt_response_active"
        elif not combat_input.can_drive(self):
            reason = "training_owns_combat"
        elif not self.enabled:
            reason = "disabled"
        elif not self._is_foreground():
            reason = "not_foreground"
        if reason is not None:
            self._release_attack(f"resume_{reason}")
            record_diagnostic(self, "attack_resume", result=False, reason=reason)
            return False
        frame = getattr(self, "frame", None)
        if frame is None:
            self._release_attack("resume_no_frame")
            record_diagnostic(self, "attack_resume", result=False, reason="no_frame")
            return False
        if self._detect_combat_hud(frame) is None:
            self._release_attack("resume_hud_absent")
            record_diagnostic(self, "attack_resume", result=False, reason="hud_absent")
            return False
        now = active_monotonic(self)
        with self._state_lock:
            self._last_hud_at = now
            self._lock_session_active = True
            self._cancel_grace_timer_locked()
            self._hold_attack("prompt_resumed")
        if self._holding_attack:
            self.info_set("State", "Attacking")
        record_diagnostic(
            self, "attack_resume", result=self._holding_attack,
            reason="resumed" if self._holding_attack else "not_holding",
        )
        return self._holding_attack

    def run(self):
        if not combat_input.can_drive(self):
            # Auto Training/Auto Daily own the whole simplified-combat fight
            # (including lock, skills and prompt responses) in this window.
            # Yield instead of racing it with another held left button.
            self._release_attack("training_owns_combat")
            self.info_set("State", "Auto Training Controls Combat")
            self._record_state("yielded_to_training", interval=2.0)
            return False
        if not self._is_foreground():
            self._release_inputs("not_foreground")
            self.info_set("State", "Waiting for Game")
            self._record_state("waiting_game", interval=2.0)
            return False
        if combat_input.is_prompt_response_active():
            # A dodge / resolve action is using the mouse or Shift.  Do not
            # fight it by re-pressing left during the response itself.
            self._release_attack("prompt_response_active")
            self._record_state("prompt_response", interval=1.0)
            return False

        frame = getattr(self, "frame", None)
        if frame is None:
            now = active_monotonic(self)
            with self._state_lock:
                self._release_attack("no_frame")
                if self._lock_session_active and (
                    self._last_hud_at <= 0.0
                    or now - self._last_hud_at > self._session_gap()
                ):
                    self._lock_session_active = False
                self.info_set("State", "Waiting for Combat HUD")
                self._record_state("waiting_combat_hud", interval=2.0)
            return False

        # Vision can take several milliseconds. Do it outside the input guard
        # so a prompt response is never delayed by screenshot matching.
        hud = self._detect_combat_hud(frame)
        with combat_input.guard():
            # Recheck immediately before any input: the window or prompt may
            # have changed while this frame was being matched.
            if not self._is_foreground():
                self._release_inputs("not_foreground")
                self.info_set("State", "Waiting for Game")
                self._record_state("waiting_game", interval=2.0)
                return False
            if combat_input.is_prompt_response_active():
                self._release_attack("prompt_response_active")
                self._record_state("prompt_response", interval=1.0)
                return False
            now = active_monotonic(self)
            with self._state_lock:
                if hud is None:
                    return self._on_hud_missing_locked(now)
                return self._on_hud_present_locked(frame, hud, now)
