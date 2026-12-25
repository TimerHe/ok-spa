"""Visual combat policy used while an automatic training run is fighting.

The training screens reuse the game's simplified-combat controls.  A single
held left click is not enough: the player also has to use the lit E/Q skills
and answer the short parry (right click) and dodge (Shift) prompts.  This
module only decides from a fresh 1920x1080 frame.  It never starts an action
without proof of the timed training HUD and it owns the release timer so a
stalled capture loop cannot leave the left button held.
"""
from __future__ import annotations

from dataclasses import dataclass
import threading
import time

import numpy as np

from src.battle_vision import find_dodge_prompt

# These are recognition thresholds for the training HUD, not input timings.
# They follow the reference training flow: the clock, objective and E keycap
# must all be visible before any combat input is allowed.
_HUD_CLOCK = (870, 140, 999, 214, .74)
_HUD_OBJECTIVE = (54, 235, 275, 308)
_HUD_E_KEY = (1740, 870, 1855, 928, .71)
# 重案回顾目标的「击败」前缀模板（整行更长，旧整行模板不再命中）。
_WEEKLY_OBJECTIVE_SCORE = .82

# A movement prompt can recur while it remains on screen.  These intervals
# avoid flooding the game but deliberately do not consume the prompt forever.
_PARRY_INTERVAL = .16
_DODGE_INTERVAL = .24
_ACTION_GAP = .12
_ATTACK_BLOCK = .18
_ULTIMATE_BLOCK = .24
# Require three fresh dark/missing observations before a consumed skill may be
# considered ready again.  Cache/effects can hide the icon for one frame.
_SKILL_RESET_FRAMES = 3

# The hold lease is renewed only by fresh confirmed combat frames.  If frame
# capture stalls, the game stops updating the HUD, or the process leaves the
# loop, the independent timer releases even without another polling tick.
_ATTACK_HOLD_SECONDS = .24


@dataclass(frozen=True)
class CombatState:
    """Combat evidence from one freshly recognised training frame."""

    skill_ready: bool = False
    ultimate_ready: bool = False
    parry: bool = False
    dodge: bool = False


_ULTIMATE_Y, _ULTIMATE_X = np.ogrid[-45:46, -45:46]
_ULTIMATE_RADIUS = _ULTIMATE_X ** 2 + _ULTIMATE_Y ** 2
_ULTIMATE_RING = (_ULTIMATE_RADIUS > 35 ** 2) & (_ULTIMATE_RADIUS < 44 ** 2)


def _ultimate_lit(frame, dx, dy):
    """Require the bright body and orange outer ring of the Q icon.

    One of the observed characters swaps the Q artwork after a cinematic, so
    the lit template alone can miss the ready state.  The white centre and
    orange ring on at least three sides are the additional visual evidence.
    """
    x, y = 1694 + dx, 975 + dy
    if not (46 <= x < frame.shape[1] - 46 and 46 <= y < frame.shape[0] - 46):
        return False
    icon = frame[y - 45:y + 46, x - 45:x + 46, :3].astype(np.int16)
    if np.count_nonzero(icon[18:72, 18:72].min(axis=2) > 180) < 260:
        return False
    b, g, r = (icon[:, :, index] for index in range(3))
    orange = _ULTIMATE_RING & (r > 207) & (r - g > 44) & (g - b > 16)
    if np.count_nonzero(orange) < 120:
        return False
    return sum(
        np.count_nonzero(orange[top:top + 45, left:left + 45]) >= 12
        for top in (0, 46) for left in (0, 46)
    ) >= 3


def _center_parry(hit):
    """Right-click icon plus the centred 化解 label, with layout checks."""
    icon = hit("combat_parry_icon", 947, 689, 973, 721, .90)
    if icon is None:
        return False
    text = hit("combat_parry_text", 940, 723, 981, 751, .75)
    if text is not None and abs(icon[0] - text[0]) <= 5 and 22 <= text[1] - icon[1] <= 37:
        return True
    return (
        hit("combat_parry_bright", 920, 668, 1001, 770, .94) is not None
        or hit("combat_parry_dark", 920, 668, 1001, 770, .88) is not None
    )


def combat_state(frame, hit, *, dodge_finder=find_dodge_prompt, weekly=False,
                 exercise_count=None):
    """Classify one training frame, returning ``None`` when combat is unproven.

    ``hit`` is the repo's ``activity_nav.make_hit`` contract.  A frame is only
    accepted at the exact 1920x1080 reference size after normalisation by the
    caller.  The generic, legacy combat-HUD template is explicitly *not* used
    to authorise training input: the timed training HUD is the current,
    calibrated evidence for these dungeons.

    Weekly boss battles (重案回顾) keep the same clock, E key and context
    legends but their objective line is longer.  ``weekly`` adds the shorter
    「击败」 prefix template captured from that HUD; it is only consulted when
    the caller is already in a weekly flow, never as generic combat evidence.
    """
    if (frame is None or getattr(frame, "shape", None) is None
            or len(frame.shape) != 3 or frame.shape[:2] != (1080, 1920)
            or frame.shape[2] < 3):
        return None
    try:
        clock = hit("combat_clock", *_HUD_CLOCK)
        if clock is None:
            return None
        objective = hit("combat_objective", *_HUD_OBJECTIVE[:4], .67)
        objective_light = hit(
            "combat_objective_light", *_HUD_OBJECTIVE[:4], .78
        )
        weekly_objective = (
            hit("combat_objective_weekly", *_HUD_OBJECTIVE[:4], _WEEKLY_OBJECTIVE_SCORE)
            if weekly else None
        )
        # Only the full, current-frame exercise objective with an unfinished
        # counter can replace a missed objective template. Keep all other gates.
        exercise = not weekly and type(exercise_count) is int and 0 <= exercise_count < 10
        if (objective is None and objective_light is None
                and weekly_objective is None and not exercise):
            return None
        e_key = hit("combat_e_key", *_HUD_E_KEY)
        if e_key is None:
            return None

        # The combat HUD has two layouts, shifted 60 pixels horizontally.  All
        # skill and key-hint regions move with the anchor; anything else is
        # unconfirmed and must not authorise an input.
        dx, dy = e_key[0] - 1768, e_key[1] - 897
        if min(abs(dx), abs(dx - 60)) > 8 or abs(dy) > 5:
            return None

        def right(name, left, top, right_edge, bottom, threshold):
            return hit(
                name, left + dx, top + dy, min(1920, right_edge + dx),
                bottom + dy, threshold,
            )

        # Right-side key legends prove the combat context but are never, by
        # themselves, permission to send an action.
        context = (
            right("combat_lock_hint", 1780, 528, 1859, 571, .76) is not None
            or right("combat_shift", 1767, 614, 1856, 655, .67) is not None
            or right("combat_shift_key", 1789, 608, 1860, 660, .80) is not None
            or right("combat_guard_hint", 1780, 568, 1859, 616, .73) is not None
        )
        if not context:
            return None

        e_match = right("combat_e_lit", 1775, 834, 1844, 909, .77)
        white_crop = frame[
            845 + dy:899 + dy, 1781 + dx:1835 + dx, :3
        ]
        white_pixels = int(np.count_nonzero(white_crop.min(axis=2) > 180))
        skill_ready = bool(e_match is not None and white_pixels > 220)

        alternate = right("combat_q_alt", 1656, 922, 1738, 1019, .76) is not None
        ultimate_ready = bool(
            not alternate
            and _ultimate_lit(frame, dx, dy)
            and right("combat_q_key", 1639, 951, 1683, 1003, .76) is not None
            and right("combat_q_lit", 1656, 922, 1738, 1019, .84) is not None
        )
        parry = _center_parry(hit)
    except Exception:
        # Missing/corrupt templates or an unrecognised frame must fail closed.
        return None

    dodge = False
    if not parry:
        try:
            dodge = dodge_finder(frame) is not None
        except Exception:
            dodge = False
    return CombatState(
        skill_ready=skill_ready,
        ultimate_ready=ultimate_ready,
        parry=parry,
        dodge=dodge,
    )


class CombatPolicy:
    """Edge-trigger skills, answer prompts, and otherwise request a left hold.

    ``next_action`` returns ``"parry"``, ``"dodge"``, ``"ultimate"``,
    ``"skill"``, ``"attack"`` or ``None``.  The caller must release the left
    hold before every non-attack action and before sleeping on ``None``.
    """

    def __init__(self, *, parry_interval=.16, dodge_interval=.24,
                 action_gap=.12):
        self.parry_interval = float(parry_interval)
        self.dodge_interval = float(dodge_interval)
        self.action_gap = float(action_gap)
        self._previous = None
        self._skill_ready_previous = False
        self._ultimate_ready_previous = False
        self._skill_consumed = False
        self._ultimate_consumed = False
        self._skill_dark_frames = 0
        self._ultimate_dark_frames = 0
        self._next_parry = 0.0
        self._next_dodge = 0.0
        self._block_attack_until = 0.0
        self._last_nonattack = float("-inf")
        self.pressed = []

    def _reset_edges(self):
        self._skill_ready_previous = False
        self._ultimate_ready_previous = False
        self._skill_dark_frames = 0
        self._ultimate_dark_frames = 0

    def _update_skill(self, ready, previous, consumed, dark_frames,
                      reset_frames=_SKILL_RESET_FRAMES):
        """Return (previous_ready, consumed, dark_frames)."""
        if ready:
            dark_frames = 0
        elif previous:
            # This is the first not-lit observation after a lit one; count it
            # towards the receipt reset.  Initial dark frames reset nothing
            # because the corresponding consumed flag is already false.
            dark_frames = 1
        else:
            dark_frames += 1 if consumed else 0
        if consumed and not ready and dark_frames >= reset_frames:
            consumed = False
        return ready, consumed, dark_frames

    def next_action(self, state, now):
        """Decide exactly one action for this fresh observation."""
        now = float(now)
        if state is None:
            # Losing confirmation cancels edge memory.  A later HUD may belong
            # to an ult animation or a different layout; never fire a skill
            # merely because it was lit before the gap.
            self._previous = None
            self._reset_edges()
            self._block_attack_until = max(self._block_attack_until, now)
            return None

        if self._previous is None:
            self._reset_edges()
        prev = self._previous
        skill_prev = self._skill_ready_previous
        ultimate_prev = self._ultimate_ready_previous
        self._skill_ready_previous, self._skill_consumed, self._skill_dark_frames = self._update_skill(
            state.skill_ready, skill_prev, self._skill_consumed,
            self._skill_dark_frames,
        )
        self._ultimate_ready_previous, self._ultimate_consumed, self._ultimate_dark_frames = self._update_skill(
            state.ultimate_ready, ultimate_prev, self._ultimate_consumed,
            self._ultimate_dark_frames,
        )
        self._previous = state

        # Prompts interrupt the hold.  While one is visible never fall through
        # to attack just because the prompt's repeat cooldown is active.
        if state.parry:
            if now >= self._next_parry:
                self._next_parry = now + self.parry_interval
                self._last_nonattack = now
                self._block_attack_until = max(self._block_attack_until, now + _ATTACK_BLOCK)
                self.pressed.append(("parry", now))
                return "parry"
            return None
        if state.dodge:
            if now >= self._next_dodge:
                self._next_dodge = now + self.dodge_interval
                self._last_nonattack = now
                self._block_attack_until = max(self._block_attack_until, now + _ATTACK_BLOCK)
                self.pressed.append(("dodge", now))
                return "dodge"
            return None

        # Do not start a hold on the first lit frame while the skill awaits a
        # second-frame confirmation: that would produce a one-frame click just
        # before the real skill input.
        pending = (
            (state.ultimate_ready and not self._ultimate_consumed and not ultimate_prev)
            or (state.skill_ready and not self._skill_consumed and not skill_prev)
        )
        if pending:
            return None

        # A skill is acted on only after it is lit in two consecutive fresh
        # frames (or two frames within one live HUD observation sequence), and
        # only once until it has been observed dark for three frames.  This is
        # a dispatch receipt reset, not an assertion that the game applied it.
        action_window = now - self._last_nonattack >= self.action_gap
        if state.ultimate_ready and ultimate_prev and not self._ultimate_consumed and action_window:
            self._ultimate_consumed = True
            self._last_nonattack = now
            self._block_attack_until = max(self._block_attack_until, now + _ULTIMATE_BLOCK)
            self.pressed.append(("ultimate", now))
            return "ultimate"
        if state.skill_ready and skill_prev and not self._skill_consumed and action_window:
            self._skill_consumed = True
            self._last_nonattack = now
            self._block_attack_until = max(self._block_attack_until, now + _ATTACK_BLOCK)
            self.pressed.append(("skill", now))
            return "skill"

        if now >= self._block_attack_until:
            return "attack"
        return None


class AttackHold:
    """Own one left-button hold with an independent, non-renewing deadline.

    ``press`` and ``release`` are injected, which keeps the state machine
    usable with a fake clock and timer in tests.  The timer factory receives a
    delay and callback, mirroring ``threading.Timer``.  ``keep_alive`` is only
    called after a confirmed fresh combat frame.  A missing frame never renews
    or starts the hold.
    """

    def __init__(self, press, release, *, clock=time.monotonic,
                 hold_seconds=_ATTACK_HOLD_SECONDS,
                 timer_factory=threading.Timer, is_current=None):
        self._press = press
        self._release_callback = release
        self._clock = clock
        # Optional read-only check supplied by a backend that can tell whether
        # a hold still reaches the game on the route where it was sent.  Legacy
        # callbacks and backends without this capability keep the old contract.
        self._is_current = is_current
        self.hold_seconds = float(hold_seconds)
        self._timer_factory = timer_factory
        self._lock = threading.RLock()
        self._holding = False
        self._deadline = 0.0
        self._generation = 0
        self._timer = None

    @property
    def holding(self):
        with self._lock:
            return self._holding

    def _cancel_locked(self):
        self._generation += 1
        timer = self._timer
        self._timer = None
        if timer is not None:
            try:
                timer.cancel()
            except Exception:
                pass

    def _arm_locked(self, deadline):
        delay = max(0.0, deadline - float(self._clock()))
        token = self._generation
        timer = self._timer_factory(delay, lambda: self._expire(token))
        # Allow simple fake timers which do not expose daemon; real timers do.
        try:
            timer.daemon = True
        except Exception:
            pass
        self._timer = timer
        timer.start()

    def keep_alive(self, now=None):
        """Start or renew the hold for a freshly confirmed combat frame."""
        with self._lock:
            now = float(self._clock() if now is None else now)
            if self._holding and not self._hold_is_current():
                self._release_locked()
                if self._holding:
                    # The backend kept ownership because its release failed.
                    # Do not overwrite that hold with a second press; the next
                    # fresh frame (or the final release) retries the lift.
                    return False
            if not self._holding:
                # The callback must not set _holding itself: only after the
                # task accepts the press do we take ownership of a release.
                accepted = self._press()
                if accepted is False:
                    return False
                self._holding = True
            self._cancel_locked()
            self._deadline = now + self.hold_seconds
            self._arm_locked(self._deadline)
            return True

    def _hold_is_current(self):
        if self._is_current is None:
            return True
        try:
            return bool(self._is_current())
        except Exception:
            # An unreadable route cannot attest a valid hold.  Releasing through
            # the idempotent callback and pressing again is safer than keeping a
            # hold that the game may have dropped.
            return False

    def _expire(self, token):
        with self._lock:
            if token != self._generation or not self._holding:
                return
            now = float(self._clock())
            if now < self._deadline:
                # Timers may wake early; otherwise the next stale callback is
                # ignored by the generation check.
                self._cancel_locked()
                self._arm_locked(self._deadline)
                return
            self._release_locked()

    def _release_locked(self):
        self._cancel_locked()
        if not self._holding:
            return True
        try:
            released = self._release_callback()
        except Exception:
            released = False
        if released is False:
            # The backend still owns the button (or could not be verified as
            # released).  Keep the lease so a later frame/finalizer retries;
            # clearing it here would orphan a held real/message button.
            return False
        self._holding = False
        return True

    def release(self):
        """Cancel the deadline and release the button if this lease owns it."""
        with self._lock:
            return self._release_locked()
