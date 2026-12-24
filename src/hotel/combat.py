"""Bounded simplified-combat driver for a single Hilbert Hotel room.

This is deliberately self-contained instead of calling the Auto Battle trigger
task: ok-script pauses trigger tasks while a one-shot task runs.  The rules
mirror the proven combat-assist policy: require the combat HUD, lock once, hold
left click, briefly release for a dodge/resolve prompt, and always release the
mouse before returning.  The shared vision, lock-click primitive and
``combat_input`` mutex are reused; why a common helper with the trigger tasks is
not extracted, and the conditions for removing this driver, are recorded in
``docs/development.md`` (section "酒店简化战斗驱动与触发任务策略边界").
"""
from __future__ import annotations

from dataclasses import dataclass

from ok import Logger

from src.battle_vision import (
    find_combat_hud,
    find_dodge_prompt,
    find_locked_marker,
    find_resolve_prompt,
)
from src.combat_input import combat_input
from src.hotel import vision
from src.task_control import is_task_cancel

logger = Logger.get_logger(__name__)

START_TIMEOUT_SECONDS = 12.0
HUD_LOSS_GRACE_SECONDS = 0.35
# A finishing ultimate can hide the combat HUD for several seconds before the
# result page appears.  Wait through that animation instead of treating it as
# a lost fight; defeat/aborted still stop immediately and the overall fight
# timeout below remains the upper bound.
RESULT_TIMEOUT_SECONDS = 20.0
FIGHT_TIMEOUT_SECONDS = 900.0
POLL_SECONDS = 0.08
PROMPT_COOLDOWN_SECONDS = 0.8


@dataclass(frozen=True)
class CombatOutcome:
    ok: bool
    message: str
    frame: object | None = None
    # ``"victory"`` / ``"defeat"`` / ``"aborted"`` when a result page was read;
    # ``None`` for timeouts and input failures.  The engine uses it to tell a
    # lost fight (retry after 「终止并结算」) from a page it must not touch.
    result: str | None = None


class HotelCombat:
    def __init__(self, session, *, reader=None, clock=None):
        self.session = session
        self.task = session.task
        self.reader = reader or (lambda frame: vision.FrameView(frame, self.task))
        self.clock = clock or session.now
        self.last_frame = None
        self._left_down = False

    def _guard(self):
        guard = getattr(self.session, "_ensure_running", None)
        if callable(guard):
            guard()

    def _release_left(self):
        if not self._left_down:
            return
        try:
            self.session.mouse_up("left")
        finally:
            self._left_down = False

    def _prompt(self, frame, last_prompt_at, now):
        if (find_resolve_prompt(frame) is not None
                and now - last_prompt_at["resolve"] >= PROMPT_COOLDOWN_SECONDS):
            return "resolve"
        if (find_dodge_prompt(frame) is not None
                and now - last_prompt_at["dodge"] >= PROMPT_COOLDOWN_SECONDS):
            return "dodge"
        return None

    def _respond(self, prompt):
        if prompt == "resolve":
            self.session.right_click()
        else:
            self.session.press("shift")

    def _wait_for_hud(self):
        start = self.clock()
        while self.clock() - start < START_TIMEOUT_SECONDS:
            self._guard()
            frame = self.session.screen()
            self.last_frame = frame
            if find_combat_hud(frame) is not None:
                return True
            self.session.sleep(POLL_SECONDS)
        return False

    def run(self) -> CombatOutcome:
        with combat_input.exclusive_input(self.task):
            try:
                return self._run()
            finally:
                try:
                    self._release_left()
                except Exception:
                    logger.exception("failed to release hotel combat left button")

    def _run(self) -> CombatOutcome:
        if not self._wait_for_hud():
            return CombatOutcome(
                False, "开战后未确认简化战斗界面，已停止并松开鼠标。", self.last_frame,
            )

        last_hud = self.clock()
        last_prompt_at = {"resolve": float("-inf"), "dodge": float("-inf")}
        missing_since = None
        locked = False
        deadline = last_hud + FIGHT_TIMEOUT_SECONDS

        while self.clock() < deadline:
            self._guard()
            frame = self.session.screen()
            self.last_frame = frame
            now = self.clock()
            hud = find_combat_hud(frame)
            if hud is not None:
                last_hud = now
                missing_since = None
                if not locked:
                    locked = True
                    try:
                        if find_locked_marker(frame) is None:
                            self.session.lock_target()
                    except Exception as exc:
                        if is_task_cancel(exc):
                            raise
                        logger.exception("failed to send the hotel target-lock click")
                if not self._left_down:
                    self.session.mouse_down("left")
                    self._left_down = True
                prompt = self._prompt(frame, last_prompt_at, now)
                if prompt is not None:
                    self._release_left()
                    last_prompt_at[prompt] = now
                    self._respond(prompt)
                    last_hud = self.clock()
                    continue
                self.session.sleep(POLL_SECONDS)
                continue

            if self._left_down:
                if now - last_hud <= HUD_LOSS_GRACE_SECONDS:
                    self.session.sleep(POLL_SECONDS)
                    continue
                self._release_left()
            if missing_since is None:
                missing_since = now

            view = self.reader(frame)
            result = vision.battle_result(view)
            if result == "victory":
                return CombatOutcome(True, "战斗胜利。", frame, "victory")
            if result == "defeat":
                return CombatOutcome(
                    False,
                    "识别到旅馆战斗失败页面，将点击「终止并结算」后自动重试。",
                    frame, "defeat",
                )
            if result == "aborted":
                return CombatOutcome(
                    False, "识别到住宿中止页面，未视为通关，已停止。", frame, "aborted",
                )
            if now - missing_since >= RESULT_TIMEOUT_SECONDS:
                return CombatOutcome(
                    False, "战斗界面消失后未确认战斗胜利，已停止并松开鼠标。", frame,
                )
            self.session.sleep(POLL_SECONDS)

        return CombatOutcome(
            False, "旅馆战斗超过时限，已停止并松开鼠标。", self.last_frame,
        )
