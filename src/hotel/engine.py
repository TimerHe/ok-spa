"""Bounded free-flow driver for the Hilbert Hotel activity.

The driver enters, registers, walks through battle doors, fights simplified
combat, handles every recognised card-selection page (including talent-triggered
picks before the first room), declines the stamina offer, closes the
obtained-reward popup and exits through the settlement summary.
Anything that is not positively recognised stops with a screenshot.  Clicks,
key presses and walks are confirmed on two consecutive fresh frames, while a
reversible camera turn acts on one recognised frame and uses a proportional
relative-mouse count.  Every W hold polls frames until its target changes or
disappears.
"""
from __future__ import annotations

from dataclasses import dataclass

from src.battle_vision import find_combat_hud
from src.camera_control import turn_view
from src.hotel.combat import HotelCombat
from src.hotel import vision
from src.hotel.vision import (
    FrameView,
    HotelAction,
    door_direction,
    door_target,
    entry_action,
    registration_action,
    room_evidence,
    room_level,
    room_prompt,
    special_stop,
    target_tier,
)

# The first room shows the door label only until the player gets close; the
# old 1.6 s hold stopped at the doorway before the interaction prompt could
# appear, so the loop turned away instead of entering.  Keep walking long
# enough to reach the prompt, but still stop on room changes or prompts.
ROOM_WALK_SECONDS = 4.0
WALK_POLL_SECONDS = 0.08
ACTION_POLL_SECONDS = 0.12
UNKNOWN_FRAME_LIMIT = 40
UNSTABLE_FRAME_LIMIT = 20
MAX_ACTIONS = 240
SEEK_TURN = "right"
# The 4/12 shop room has a free heal point beside the shop and the elite door.
# Pass on their right before aligning to the fight; no F or shop input here.
SUPPLY_ROOM_BYPASS = (4, 12)
SUPPLY_ROOM_BYPASS_WALK_SECONDS = 1.0
SUPPLY_ROOM_BYPASS_WALK_LIMIT = 3
CARD_SELECT_RETRY_SECONDS = 1.0
CARD_SELECT_TIMEOUT_SECONDS = 30.0
CARD_CONFIRM_TIMEOUT_SECONDS = 6.0
CARD_TOOLTIP_RETRY_SECONDS = 1.0
MAX_CARD_TOOLTIP_CLICKS = 3
RESHAPE_CONFIRM_RETRY_SECONDS = 2.0
MAX_RESHAPE_CONFIRMS = 3
RETRY_SECONDS = 2.5
REGISTER_RETRY_SECONDS = 3.0
REGISTER_TRANSITION_TIMEOUT_SECONDS = 25.0
MAX_REGISTER_CLICKS = 3
# A fight lost in the hotel returns to the in-progress difficulty page where
# 「终止并结算」 ends the failed run; the engine then registers a fresh run.
MAX_COMBAT_RETRIES = 3
RETRY_CONFIRM_TIMEOUT_SECONDS = 20.0
# When blind turn-sweeps find no pathable target for this long, press Esc,
# choose 「保留进度」 on the pause menu and 「续订客房」 on the difficulty page
# to re-enter the same run before searching the room again.
SEARCH_RECOVERY_TIMEOUT_SECONDS = 30.0
RECOVERY_ESC_LABEL = "搜索超时：按Esc保留进度"
RECOVERY_ESC_RETRY_SECONDS = 2.0
MAX_RECOVERY_ESC_PRESSES = 3
MAX_KEEP_PROGRESS_CLICKS = 3
MAX_REBOOK_CLICKS = 3
RECOVERY_TIMEOUT_SECONDS = 30.0
MAX_SEARCH_RECOVERIES = 3
# Training-panel entry: F2 -> hotel tab -> hotel card -> interaction prompt.
# Latches consume the transition frames so one physical input cannot be sent
# again while the game is still animating; each stage has both a retry delay
# for a visibly unchanged page and a hard upper bound for an unrecognised one.
TRAINING_PANEL_RETRY_SECONDS = 1.5
TRAINING_PANEL_TIMEOUT_SECONDS = 5.0
MAX_TRAINING_PANEL_PRESSES = 3
TRAINING_TAB_RETRY_SECONDS = 1.5
TRAINING_TAB_TIMEOUT_SECONDS = 8.0
MAX_TRAINING_TAB_CLICKS = 3
TRAINING_CARD_RETRY_SECONDS = 2.0
TRAINING_CARD_TIMEOUT_SECONDS = 30.0
MAX_TRAINING_CARD_CLICKS = 3
TRAINING_ENTER_RETRY_SECONDS = 1.5
TRAINING_ENTER_TIMEOUT_SECONDS = 15.0
MAX_TRAINING_ENTER_PRESSES = 3
REWARD_COOLDOWN_SECONDS = 1.5
MAX_REWARD_POPUPS = 3
MAX_REWARD_CARD_CLICKS = 3
MAX_BONUS_CLICKS = 3
MAX_SETTLEMENT_PRESSES = 3
MAX_EXIT_CLICKS = 3
MAX_SHOP_EXITS = 3
HOME_CONFIRM_FRAMES = 2
TEAM_SETUP_TIMEOUT_SECONDS = 4.0
LEVEL_SWITCH_TIMEOUT_SECONDS = 6.0
TIER_MISMATCH_FRAMES = 3
# When the task is started in the middle of a run, give the small top-left HUD
# a short window to produce a clear level name and difficulty.  Never guess
# those values from the lobby settings when adopting an in-progress room.
RESUME_OCR_TIMEOUT_SECONDS = 6.0
DOOR_MEMORY_SECONDS = 1.5
# A visible supply shop is not an immediate target.  Sweep the room first so
# a battle door on the other side of the camera is not skipped in favour of
# the shop NPC's overhead icon.
SHOP_SCAN_SECONDS = 4.0
# OCR can lose a shop label for a frame while the camera turns.  Remember a
# recently seen shop in the same room so the NPC's overhead icon cannot win a
# template-only battle match during that flicker.
SHOP_LABEL_MEMORY_SECONDS = 2.0
# After leaving a shop the same room is searched for a battle door only; do
# not walk back into that shop in a loop.
SHOP_RETURN_SEARCH_TIMEOUT_SECONDS = 20.0
# Walking up to the hourglass can overshoot the interaction range, and both
# the floating door label and the F prompt can be outside the current view.
# Keep a bounded window for turn-scanning back onto the prompt.
APPROACH_TIMEOUT_SECONDS = 30.0
# A chosen battle door's floating badge fades as the player gets close.  If it
# stays missing, only continue straight for a couple more holds before backing
# up diagonally (S+A / S+D) to bring the door back into view.  Pure S can catch
# on a doorframe, while a diagonal sidestep clears it.  This avoids running
# against a wall for the rest of the approach timeout when the doorway was
# missed.
APPROACH_BLIND_WALK_LIMIT = 2
APPROACH_BACK_WALK_SECONDS = 2.0
APPROACH_BACK_SIDES = ("a", "d")
HOURGLASS_SEARCH_TIMEOUT_SECONDS = 30.0
# The next-room prompt is a separate OCR region and can vanish while the
# camera turns or a shop sign passes over it.  Keep searching for a bounded
# window instead of counting those frames as unrecognised input and stopping
# immediately; the room counter is still confirmed during this search.
ROOM_PROMPT_SEARCH_TIMEOUT_SECONDS = 20.0
# A room can open with the hourglass hint already visible while the player is
# still a short walk outside its interaction range.  Move toward it for a few
# seconds first, then alternate a short turn and another walk so the search can
# still find an hourglass that started off-centre.  Both phases stay inside the
# bounded hourglass timeout above.
HOURGLASS_WALK_SECONDS = 3.0
# After the final boss dies the player must walk to two floating world labels:
# 住宿激励 (settlement) first, then 退房离店 (checkout).  Each target is steered
# onto with the same proportional camera gain as a battle door.
FINAL_TARGET_WALK_SECONDS = 3.0
FINAL_TARGET_SEARCH_TIMEOUT_SECONDS = 30.0
# In the fifth room the distant door labels can fade while the floating
# 住宿激励 label is still readable.  That label is only a temporary walking
# waypoint: no F is pressed from it, and a readable battle door always wins.
FIFTH_ROOM_WAYPOINT_WALK_SECONDS = 1.5
# The tiny HUD difficulty can disappear from OCR for a moment while the camera
# turns.  Once the room counter and expected tier are known, keep acting for a
# bounded grace period instead of treating the empty OCR result as an unknown
# frame and stopping with a generic message.
TIER_OCR_GRACE_SECONDS = 10.0
TURN_POLL_SECONDS = 0.08
DOOR_GAIN_MIN = 0.03
# High-DPI mice can rotate far more than 0.8 reference pixels per count.  The
# old upper bound rejected that measurement, leaving the default first guess
# in place forever and throwing the badge off-screen on every attempt.
DOOR_GAIN_MAX = 100.0
DOOR_GAIN_SMOOTHING = 0.5
DOOR_TURN_SAMPLE_SECONDS = 6.0
DOOR_TURN_SAMPLE_MIN_COUNTS = 100
DOOR_TURN_SAMPLE_MIN_PIXELS = 6
# Initial short probes intentionally move only a little at low sensitivity;
# accumulate several of them until the displacement is large enough to read.
DOOR_PROBE_MIN_PIXELS = 2.0


@dataclass(frozen=True)
class HotelResult:
    ok: bool
    message: str
    rooms: tuple[tuple[int, int], ...] = ()
    actions: int = 0


def _same_action(left: HotelAction | None, right: HotelAction | None) -> bool:
    if left is None or right is None:
        return False
    if (left.kind, left.label, left.key) != (right.kind, right.label, right.key):
        return False
    if left.point is None or right.point is None:
        return left.point == right.point
    return (abs(left.point[0] - right.point[0]) <= 20
            and abs(left.point[1] - right.point[1]) <= 20)


def _debug_words(view) -> list:
    """Temporary: OCR candidates around the far door for diagnosing misses."""
    import cv2

    if not isinstance(view, vision.FrameView) or not view.valid():
        return []
    frame = view.frame
    out = []
    for box in (vision.DOOR_SEARCH, *vision.DOOR_SEARCH_TILES):
        l, t, r, b = (int(v) for v in box)
        crop = frame[t:b, l:r, :3]
        if crop.size == 0:
            continue
        crop = cv2.resize(crop, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
        try:
            raw = view.task.ocr(
                frame=crop, threshold=.3, log=False, screenshot=False,
            ) or ()
        except Exception:
            raw = ()
        for word in raw:
            name = str(getattr(word, "name", "")).strip()
            if "战" not in name and "斗" not in name:
                continue
            out.append(
                f"{name} s={float(getattr(word, 'score', 0)):.2f} "
                f"x={l + float(word.x) / 2 + float(word.width) / 4:.0f} "
                f"y={t + float(word.y) / 2 + float(word.height) / 4:.0f} "
                f"w={float(word.width) / 2:.0f}x{float(word.height) / 2:.0f}"
            )
    return out


class HotelEngine:
    def __init__(
        self,
        session,
        *,
        mode: str = "lowest",
        offset: int = 1,
        level: str = "",
        team: int = 0,
        reader=None,
        hit_factory=None,
        clock=None,
        combat_factory=None,
        resume: bool = False,
        reward: str = "decline",
    ):
        if mode not in vision.TIER_MODES:
            raise ValueError("旅馆难度模式无效")
        if level not in ("", *vision.HOTEL_LEVELS):
            raise ValueError("旅馆关卡设置无效")
        if type(team) is not int or team not in (0, 1, 2, 3, 4):
            raise ValueError("旅馆队伍设置无效")
        if not isinstance(resume, bool):
            raise ValueError("旅馆中途继续设置无效")
        if reward not in ("double", "single", "decline"):
            raise ValueError("旅馆结算奖励设置无效")
        self.session = session
        self.mode = mode
        self.offset = offset
        self.level = level
        self.team = team
        self.resume = resume
        self.reward = reward
        self.resumed = False
        self._resume_since = None
        self.task = session.task
        self.reader = reader or (lambda frame: FrameView(frame, self.task))
        self.hit_factory = hit_factory
        self.clock = clock or session.now
        self.combat_factory = combat_factory
        self.guard = getattr(session, "_ensure_running", lambda: None)
        self.expected_tier = (
            target_tier(mode, None)
            if mode in ("lowest", *vision.TIERS)
            else None
        )
        self.register_sent = False
        self._register_clicked_at = None
        self._register_clicks = 0
        self._search_since = None
        self._search_room = None
        self._search_recoveries = 0
        self._recovery_active = False
        self._recovery_started_at = None
        self._recovery_reason = ""
        self._recovery_esc_at = None
        self._recovery_esc_presses = 0
        self._keep_progress_at = None
        self._keep_progress_clicks = 0
        self._keep_progress_clicked = False
        self._rebook_at = None
        self._rebook_clicks = 0
        self._combat_retries = 0
        self._retry_pending = False
        self._retry_started_at = None
        self._abandon_clicked_at = None
        self._training_panel_at = None
        self._training_panel_presses = 0
        self._training_tab_at = None
        self._training_tab_clicks = 0
        self._training_card_at = None
        self._training_card_clicks = 0
        self._training_enter_at = None
        self._training_enter_presses = 0
        self.last_progress: tuple[int, int] | None = None
        self.rooms: list[tuple[int, int]] = []
        self.actions = 0
        self._pending: HotelAction | None = None
        self._walk_stop_frame = None
        self._unknown = 0
        self._unstable = 0
        self._known_wait = False
        self._debug_grab = False
        self._card_page = None
        self._card_select_at = None
        self._card_select_started_at = None
        self._card_confirm_at = None
        self._pending_card_title = None
        self._card_tooltip_at = None
        self._card_tooltip_clicks = 0
        self._reshape_pressed_at = None
        self._reshape_presses = 0
        self._settlement_pressed_at = None
        self._bonus_clicked_at = None
        self._bonus_clicks = 0
        self._settlement_presses = 0
        self._reward_clicks = 0
        self._reward_clicked_at = None
        self._reward_card_clicks = 0
        self._reward_card_clicked_at = None
        self._exit_clicked_at = None
        self._exit_clicks = 0
        self._shop_exit_at = None
        self._shop_exits = 0
        self._home_frames = 0
        self._team_tab_at = None
        self._team_apply_at = None
        self._team_apply_clicks = 0
        self._level_back_at = None
        self._tier_mismatch = None
        self._tier_mismatch_frames = 0
        self._tier_mismatch_room = None
        # Once the difficulty has been chosen at registration or confirmed
        # from the in-room HUD at takeover, later room frames must not keep
        # OCRing the tiny tier glyph.  It is frequently covered by a door
        # label or misread while the camera turns, and is no longer needed to
        # play the run.
        self._tier_verified = False
        self._door_x = None
        self._door_seen_at = None
        self._approach_started_at = None
        self._approach_room = None
        self._approach_supply = False
        self._approach_blind_walks = 0
        self._approach_backing = False
        self._approach_back_side = APPROACH_BACK_SIDES[0]
        self._approach_walk_blind = False
        self._approach_realign = False
        self._supply_turned = False
        self._supply_bypass_room = None
        self._supply_bypass_at = None
        self._supply_bypass_walks = 0
        self._supply_bypass_frame = None
        self._shop_scan_started_at = None
        self._shop_visited_room = None
        self._shop_visited_at = None
        self._shop_seen_room = None
        self._shop_seen_at = None
        self._hourglass_room = None
        self._hourglass_since = None
        self._final_cleared_room = None
        self._final_stage = None
        self._prompt_missing_since = None
        self._settlement_search_since = None
        self._tier_missing_since = None
        self._door_gain = None
        self._door_turn_sample = None
        self._door_turn_sample_source = None
        self._fifth_waypoint_x = None
        self._fifth_waypoint_seen_at = None

    # ---- reporting -------------------------------------------------------
    def _info(self, label: str, message: str):
        setter = getattr(self.task, "info_set", None)
        if callable(setter):
            try:
                setter(label, message)
            except Exception:
                pass

    def _log(self, message: str):
        try:
            self.session.log(f"旅馆：{message}")
        except Exception:
            pass

    def _stop(self, message: str, frame=None) -> HotelResult:
        self._info("旅馆停止", message)
        self._log(message)
        if frame is not None:
            save = getattr(self.session, "save", None)
            if callable(save):
                try:
                    save(frame, "stop")
                except Exception:
                    pass
        return HotelResult(False, message, tuple(self.rooms), self.actions)

    def _reset_run_state(self):
        """Clear per-run state after a failed run is abandoned for a retry."""
        self.last_progress = None
        self.rooms = []
        self.register_sent = False
        self._register_clicked_at = None
        self._register_clicks = 0
        self._tier_verified = False
        self._tier_mismatch = None
        self._tier_mismatch_frames = 0
        self._tier_mismatch_room = None
        self._tier_missing_since = None
        self._resume_since = None
        self._home_frames = 0
        self._exit_clicked_at = None
        self._exit_clicks = 0
        self._level_back_at = None
        self._team_tab_at = None
        self._team_apply_at = None
        self._team_apply_clicks = 0
        self._training_panel_at = None
        self._training_panel_presses = 0
        self._training_tab_at = None
        self._training_tab_clicks = 0
        self._training_card_at = None
        self._training_card_clicks = 0
        self._training_enter_at = None
        self._training_enter_presses = 0
        self._shop_exit_at = None
        self._shop_exits = 0
        self._shop_visited_room = None
        self._shop_visited_at = None
        self._shop_seen_room = None
        self._shop_seen_at = None
        self._settlement_pressed_at = None
        self._settlement_presses = 0
        self._bonus_clicked_at = None
        self._bonus_clicks = 0
        self._reward_clicks = 0
        self._reward_clicked_at = None
        self._reward_card_clicks = 0
        self._reward_card_clicked_at = None
        self._reshape_pressed_at = None
        self._reshape_presses = 0
        self._pending = None
        self._unknown = 0
        self._unstable = 0
        self._reset_approach()
        self._reset_card()

    def _search_turn_action(
        self, room: tuple[int, int], label: str, now: float,
    ) -> HotelAction:
        """Blind turn-sweep; recover the run when it finds nothing for too long."""
        if self._search_since is None or self._search_room != room:
            self._search_since = now
            self._search_room = room
        if now - self._search_since >= SEARCH_RECOVERY_TIMEOUT_SECONDS:
            return self._begin_recovery(
                now,
                f"在房间 {room[0]}/{room[1]} 转圈寻找可寻路目标超过 "
                f"{SEARCH_RECOVERY_TIMEOUT_SECONDS:g} 秒",
            )
        return HotelAction("turn", label, key=SEEK_TURN)

    def _begin_recovery(self, now: float, reason: str) -> HotelAction:
        if self._search_recoveries >= MAX_SEARCH_RECOVERIES:
            return HotelAction(
                "stop",
                f"{reason}；已连续恢复 {MAX_SEARCH_RECOVERIES} 次仍未找到可寻路目标，"
                "已停止并保留当前画面。",
            )
        self._search_recoveries += 1
        self._recovery_active = True
        self._recovery_started_at = now
        self._recovery_reason = reason
        self._recovery_esc_at = None
        self._recovery_esc_presses = 0
        self._keep_progress_at = None
        self._keep_progress_clicks = 0
        self._keep_progress_clicked = False
        self._rebook_at = None
        self._rebook_clicks = 0
        self._search_since = None
        self._search_room = None
        self._pending = None
        self._log(f"{reason}，按 Esc 选择「保留进度」并「续订客房」重新进入")
        return HotelAction("press", RECOVERY_ESC_LABEL, key="esc")

    def _recovery_action(self, view, frame, now: float) -> HotelAction | None:
        pause = vision.pause_menu_action(view)
        if pause is not None:
            if self._keep_progress_clicks >= MAX_KEEP_PROGRESS_CLICKS:
                return HotelAction(
                    "stop",
                    "点击「保留进度」后仍未返回难度选择界面，已停止并保留当前画面。",
                )
            if (
                self._keep_progress_at is None
                or now - self._keep_progress_at >= RETRY_SECONDS
            ):
                return pause
            self._known_wait = True
            return None
        if self._keep_progress_clicked:
            rebook = vision.rebook_run_action(view)
            if rebook is not None:
                if self._rebook_clicks >= MAX_REBOOK_CLICKS:
                    return HotelAction(
                        "stop",
                        "点击「续订客房」后仍未进入房间，已停止并保留当前画面。",
                    )
                if (
                    self._rebook_at is None
                    or now - self._rebook_at >= RETRY_SECONDS
                ):
                    return rebook
                self._known_wait = True
                return None
            room, _tier = room_evidence(
                view, expected=self.expected_tier, include_tier=False,
            )
            if room is not None:
                if self.last_progress is not None and room != self.last_progress:
                    return HotelAction(
                        "stop",
                        f"续订客房后进入的房间 {room[0]}/{room[1]} 与原进度不符，"
                        "已停止并保留当前画面。",
                    )
                self._finish_recovery(now, room)
                return None
        elif (
            self._recovery_esc_at is None
            or (
                now - self._recovery_esc_at >= RECOVERY_ESC_RETRY_SECONDS
                and self._recovery_esc_presses < MAX_RECOVERY_ESC_PRESSES
            )
        ):
            return HotelAction("press", RECOVERY_ESC_LABEL, key="esc")
        if (
            self._recovery_started_at is not None
            and now - self._recovery_started_at >= RECOVERY_TIMEOUT_SECONDS
        ):
            return HotelAction(
                "stop",
                "按 Esc 保留进度并续订客房后未能重新进入房间，已停止并保留当前画面。",
            )
        self._known_wait = True
        return None

    def _finish_recovery(self, now: float, room: tuple[int, int]):
        self._recovery_active = False
        self._recovery_started_at = None
        self._recovery_reason = ""
        self._recovery_esc_at = None
        self._recovery_esc_presses = 0
        self._keep_progress_at = None
        self._keep_progress_clicks = 0
        self._keep_progress_clicked = False
        self._rebook_at = None
        self._rebook_clicks = 0
        self._search_since = None
        self._search_room = None
        self._pending = None
        final_cleared_room = self._final_cleared_room
        final_stage = self._final_stage
        self._reset_approach()
        if final_cleared_room == room:
            # 最终房已击败首领后寻找结算点也会触发恢复；重进同一房间时
            # 必须保留领奖/退房阶段，避免重新寻找已经消失的「住宿激励」。
            self._final_cleared_room = final_cleared_room
            self._final_stage = final_stage
        if self._shop_visited_room == room:
            # 重新进入同一房间后给它一个新的战斗门搜索窗口；商店仍记为
            # 已离开，避免再次走进商店形成循环。
            self._shop_visited_at = now
        self._log(
            f"已通过「保留进度」→「续订客房」重新进入房间 "
            f"{room[0]}/{room[1]}，继续寻找目标"
        )

    def _begin_retry(self, outcome) -> HotelResult | None:
        if self._combat_retries >= MAX_COMBAT_RETRIES:
            return self._stop(
                f"旅馆战斗失败后已自动重试 {MAX_COMBAT_RETRIES} 次仍未通过，"
                "已停止并保留当前画面。",
                outcome.frame,
            )
        self._combat_retries += 1
        self._retry_pending = True
        self._retry_started_at = self.clock()
        self._abandon_clicked_at = None
        self._search_since = None
        self._search_room = None
        self._pending = None
        self._reset_approach()
        self._log(
            f"战斗失败，准备点击「终止并结算」后自动重试"
            f"（第 {self._combat_retries} 次）"
        )
        return None

    def _retry_action(self, view, frame, now: float) -> HotelAction | None:
        if self._abandon_clicked_at is None:
            abandon = vision.abandon_run_action(view)
            if abandon is not None:
                return abandon
            if now - self._retry_started_at >= RETRY_CONFIRM_TIMEOUT_SECONDS:
                return HotelAction(
                    "stop",
                    "战斗失败后未识别到「终止并结算」按钮，已停止并保留当前画面。",
                )
            self._known_wait = True
            return None
        if (
            vision.abandon_run_action(view) is not None
            or vision.rebook_run_action(view) is not None
        ):
            if now - self._abandon_clicked_at >= RECOVERY_TIMEOUT_SECONDS:
                return HotelAction(
                    "stop",
                    "点击「终止并结算」后仍停留在当前对局页面，已停止并保留当前画面。",
                )
            self._known_wait = True
            return None
        if vision.settlement_exit_action(view) is not None:
            # 终止后若先出现结算摘要页，由正常的「退出」流程离开；离开大厅后
            # 这里再清空本轮状态并重新登记，不会把失败结算当成通关。
            return None
        if (
            vision.registration_level(view) is not None
            or vision.returned_home(view)
        ):
            self._finish_retry()
            return None
        if now - self._abandon_clicked_at >= RECOVERY_TIMEOUT_SECONDS:
            return HotelAction(
                "stop",
                "点击「终止并结算」后未能返回旅馆大厅，已停止并保留当前画面。",
            )
        self._known_wait = True
        return None

    def _finish_retry(self):
        self._retry_pending = False
        self._retry_started_at = None
        self._abandon_clicked_at = None
        self._search_recoveries = 0
        self._reset_run_state()
        self._log("已终止失败的住宿，重新登记入住")

    # ---- input -----------------------------------------------------------
    def _execute(self, action: HotelAction) -> HotelResult | None:
        """Perform a confirmed action.  Returns a result only when stopping."""
        kind = action.kind
        if not (kind == "turn" and action.step is None):
            # Only blind sweeps count toward the no-target search timer.  Any
            # steered turn, walk, press or click means a target was found.
            self._search_since = None
            self._search_room = None
        if kind != "turn":
            # Walking or interacting invalidates a pending camera-gain sample.
            # It must only combine consecutive turns from one observed badge.
            self._door_turn_sample = None
            self._door_turn_sample_source = None
        if kind == "stop":
            return self._stop(action.label)
        if action.label not in (
            "打开待办事项",
            "选择希尔伯特旅馆页签",
            "打开希尔伯特旅馆",
            "进入希尔伯特旅馆",
        ):
            # Another confirmed action means the entry stage has handed over
            # to the lobby/registration flow; its latches must not leak into
            # the rest of the run.
            self._training_panel_at = None
            self._training_panel_presses = 0
            self._training_tab_at = None
            self._training_tab_clicks = 0
            self._training_card_at = None
            self._training_card_clicks = 0
            self._training_enter_at = None
            self._training_enter_presses = 0
        if action.label != vision.RESHAPE_CONFIRM_LABEL:
            self._reshape_pressed_at = None
            self._reshape_presses = 0
        if kind in ("battle", "combat"):
            self._reset_approach()
            if kind == "battle":
                if not action.key:
                    return self._stop("旅馆开战按键缺失，已停止")
                self.session.press(action.key)
            result = self._run_combat()
            if result is not None:
                return result
        elif kind == "click":
            if action.point is None:
                return self._stop("旅馆点击目标缺失，已停止")
            self.session.click(*action.point)
        elif kind == "press":
            if not action.key:
                return self._stop("旅馆按键目标缺失，已停止")
            self.session.press(action.key)
        elif kind == "turn":
            if not action.key:
                return self._stop("旅馆转向方向缺失，已停止")
            if action.step is None:
                # A blind sweep changes the view without a known start/end
                # position, so it cannot be used as a gain sample.
                self._door_turn_sample = None
            turn_view(
                self.task, self.session, self.guard, action.key,
                feature="旅馆", step=action.step,
            )
            if action.step is not None and not getattr(self, "_debug_grab", False):
                self._debug_grab = True
        else:
            return self._stop("旅馆动作无法识别，已停止")
        now = self.clock()
        anchor_x = (
            action.anchor_x if action.anchor_x is not None else self._door_x
        )
        if kind == "turn" and action.step is not None and anchor_x is not None:
            source = "fifth" if action.anchor_x is not None else "door"
            pending = self._door_turn_sample
            if pending is not None and self._door_turn_sample_source == source:
                # The badge can blink out for a frame after a turn.  If the
                # memory fallback sends another turn before it reappears, keep
                # accumulating counts from the last observed badge position.
                self._door_turn_sample = (pending[0], pending[1] + action.step, now)
            else:
                self._door_turn_sample = (anchor_x, action.step, now)
                self._door_turn_sample_source = source
        if kind == "click":
            if self._pending_card_title is not None:
                # Kept for a stray click action; card selection normally arrives
                # as a press of the number key below.
                if self._card_select_started_at is None:
                    self._card_select_started_at = now
                self._card_select_at = now
            elif action.label == "打开推荐搭档":
                self._team_tab_at = now
            elif action.label == "选择希尔伯特旅馆页签":
                self._training_tab_at = now
                self._training_tab_clicks += 1
            elif action.label == "打开希尔伯特旅馆":
                self._training_card_at = now
                self._training_card_clicks += 1
            elif action.label.startswith("应用推荐搭档"):
                self._team_apply_at = now
                self._team_apply_clicks += 1
            elif action.label.startswith("登记入住"):
                # A click can be lost during a game frame hitch or an input
                # focus transition.  Record the attempt so the engine can
                # verify that the page changed and retry a bounded number of
                # times instead of treating the first click as final.
                self._register_clicked_at = now
                self._register_clicks += 1
            elif action.label.startswith("住宿激励："):
                self._bonus_clicked_at = now
                self._bonus_clicks += 1
                if (
                    self._final_cleared_room is not None
                    and self._final_cleared_room == self.last_progress
                ):
                    # Choosing or declining the lodging reward completes the
                    # first post-boss point.  The next target is 退房离店.
                    self._set_final_stage("exit")
            elif action.label == "关闭已获得奖励弹窗":
                self._reward_clicks += 1
                self._reward_clicked_at = now
            elif action.label == vision.REWARD_CARD_CLOSE_LABEL:
                self._reward_card_clicks += 1
                self._reward_card_clicked_at = now
            elif action.label == vision.CARD_TOOLTIP_CLOSE_LABEL:
                # The hint opened over the card controls and may have eaten
                # the preceding F press.  Re-evaluate the card page from a
                # clean state instead of inheriting the old confirm timer.
                self._card_tooltip_at = now
                self._card_tooltip_clicks += 1
                self._card_confirm_at = None
                self._card_select_at = None
                self._card_select_started_at = None
            elif action.label.startswith("结算页：退出"):
                self._exit_clicked_at = now
                self._exit_clicks += 1
            elif action.label == "暂停菜单：保留进度":
                self._keep_progress_at = now
                self._keep_progress_clicks += 1
                self._keep_progress_clicked = True
            elif action.label == "续订客房":
                self._rebook_at = now
                self._rebook_clicks += 1
            elif action.label == "终止并结算":
                # 只点一次：结算过程可能仍有过渡帧，重复点击可能误触其它按钮。
                self._abandon_clicked_at = now
        elif kind == "press":
            if self._pending_card_title is not None:
                if action.key == "f":
                    self._card_confirm_at = now
                else:
                    if self._card_select_started_at is None:
                        self._card_select_started_at = now
                    self._card_select_at = now
            elif action.label == vision.RESHAPE_CONFIRM_LABEL:
                self._reshape_pressed_at = now
                self._reshape_presses += 1
            elif action.label in (
                vision.SETTLEMENT_REWARD_PRESS,
                vision.SETTLEMENT_EXIT_PRESS,
            ):
                self._settlement_pressed_at = now
                self._settlement_presses += 1
            elif action.label == "离开商店（不购买）":
                self._shop_exit_at = now
                self._shop_exits += 1
                self._shop_visited_room = self.last_progress
                self._shop_visited_at = now
                self._shop_scan_started_at = None
            elif action.label == "打开待办事项":

                self._training_panel_at = now
                self._training_panel_presses += 1
            elif action.label == "进入希尔伯特旅馆":
                self._training_enter_at = now
                self._training_enter_presses += 1
            elif action.label == RECOVERY_ESC_LABEL:
                self._recovery_esc_at = now
                self._recovery_esc_presses += 1
        self._pending_card_title = None
        # Searching for a door must not consume the action budget: rooms may
        # need more than a few full-width sweeps before a door label is seen.
        if kind != "turn":
            self.actions += 1
        self._pending = None
        self._info("旅馆阶段", action.label)
        self._log(action.label)
        self.session.sleep(TURN_POLL_SECONDS if kind == "turn" else ACTION_POLL_SECONDS)
        return None

    def _run_combat(self) -> HotelResult | None:
        if self.combat_factory is None:
            combat = HotelCombat(self.session, reader=self.reader, clock=self.clock)
        else:
            combat = self.combat_factory(self.session)
        self._info("旅馆阶段", "旅馆简化战斗")
        self._log("开始旅馆简化战斗")
        outcome = combat.run()
        if outcome.ok:
            if (
                self.last_progress is not None
                and self.last_progress[0] == self.last_progress[1]
            ):
                # The final room keeps showing 12/12 after the boss dies.  Do
                # not let a stale pre-battle hourglass hint walk the player
                # back toward the target and start another fight.
                self._final_cleared_room = self.last_progress
                self._set_final_stage("reward")
                self._log("首领已击败，开始寻找「住宿激励」结算点")
            return None
        if getattr(outcome, "result", None) == "defeat":
            return self._begin_retry(outcome)
        return self._stop(outcome.message, outcome.frame)

    def _hold_walk(
        self, seconds: float, *, final: bool = False, fifth: bool = False,
        hourglass: bool = False,
        back: bool = False, back_side: str | None = None, bypass: bool = False,
    ):
        """Hold W (optionally with D), S, or S plus a strafe key while polling frames."""
        session = self.session
        if back:
            side = back_side if back_side in APPROACH_BACK_SIDES else None
            keys = ["s", side] if side is not None else ["s"]
        else:
            keys = ["w", "d"] if bypass else ["w"]
        for key in keys:
            session.key_down(key)
        try:
            end = self.clock() + float(seconds)
            while True:
                self.guard()
                remaining = end - self.clock()
                if remaining <= 0:
                    return None
                session.sleep(min(WALK_POLL_SECONDS, remaining))
                self.guard()
                frame = session.screen()
                view = self.reader(frame)
                if hourglass and self._room_start(view):
                    # The hourglass F prompt only stays while the character is
                    # inside the interaction range.  Notice it on this frame,
                    # before the popup/HUD OCR runs, so W is released before
                    # momentum carries the character past the glass.
                    self._walk_stop_frame = frame
                    return ("start", None)
                stop = special_stop(view)
                if stop:
                    self._walk_stop_frame = frame
                    return ("stop", stop)
                if vision.reshape_page(view):
                    if bypass:
                        self._walk_stop_frame = frame
                    return ("lost", None)
                # In the cleared final room the central F prompt can appear
                # while W is still held.  Check it before HUD OCR and stop
                # immediately: waiting for another stable main-loop frame
                # lets the player's momentum carry them past the reward or
                # checkout point before F is pressed.
                if (
                    final
                    and self._final_cleared_room is not None
                    and self._final_cleared_room == self.last_progress
                ):
                    prompt = vision.settlement_action(
                        view, self._final_stage or "reward",
                    )
                    if prompt is not None:
                        self._walk_stop_frame = frame
                        return ("settlement", prompt)
                room, _tier = room_evidence(view, include_tier=False)
                if room is None:
                    if bypass:
                        self._walk_stop_frame = frame
                    return ("lost", None)
                if self.last_progress and room != self.last_progress:
                    return ("room", room)
                final_cleared = (
                    final and self._final_cleared_room == room
                )
                if self._room_start(view) or (
                    final
                    and not final_cleared
                    and vision.final_boss_action(view) is not None
                ):
                    self._walk_stop_frame = frame
                    return ("start", None)
                if bypass:
                    # Any heal or shop F within the bypass must not swallow W+D.
                    if (
                        self._supply_room_heal(view, room)
                        or vision.shop_exit_action(view) is not None
                        or (
                            room == SUPPLY_ROOM_BYPASS
                            and self._room_start(view)
                        )
                    ):
                        self._walk_stop_frame = frame
                        return ("bypass", None)
                if back:
                    # Stop reversing as soon as the chosen battle door's badge
                    # or icon is back in view; the next action resumes walking.
                    if self._visible_battle_target(
                        view, room, self.clock(),
                    ) is not None:
                        return ("lost", None)
                elif hourglass:
                    # Reaching the hourglass returns to the normal door-choice
                    # prompt.  Stop moving as soon as that prompt is back so
                    # the next action can pick a door without overshooting.
                    if room_prompt(view, room):
                        return ("lost", None)
                    # The hourglass badge can drift off the centre line while
                    # walking.  Stop early and let the main loop steer again
                    # instead of holding W past the hourglass for the whole
                    # hold window.
                    target = vision.hourglass_target(view)
                    if (
                        target is not None
                        and abs(target[0] - vision.HOURGLASS_AIM_X)
                        > vision.HOURGLASS_ALIGN_PX
                    ):
                        return ("lost", None)
                elif fifth:
                    # A battle door may become readable again while walking to
                    # the temporary 住宿激励 waypoint in room five.  Release W
                    # at once so the next action steers onto the door instead.
                    if self._visible_battle_target(
                        view, room, self.clock(),
                    ) is not None:
                        return ("lost", None)
                elif (
                    not final
                    and self._approach_started_at is not None
                    and not self._approach_supply
                ):
                    # The chosen battle door can drift left of the aim point
                    # while walking.  Stop holding W as soon as that happens so
                    # the next action can turn back onto it.  A target to the
                    # right of the aim point may be another battle door left
                    # over after the chosen badge faded; never chase it.
                    target = self._visible_battle_target(
                        view, room, self.clock(),
                    )
                    if (
                        target is not None
                        and target[0]
                        < vision.DOOR_AIM_X - vision.DOOR_ALIGN_PX
                    ):
                        return ("lost", None)
                elif not final and (
                    self._approach_started_at is None or self._approach_supply
                ):
                    target = door_target(
                        view, allow_supply=self._approach_supply,
                    )
                    # Near the door the floating label disappears before the
                    # interaction prompt does.  That is expected: keep holding
                    # W until the room changes or the walk timeout expires.
                    if target is not None and door_direction(target[0])[0] != "w":
                        return ("lost", None)
                if self.clock() >= end:
                    return None
        finally:
            for key in reversed(keys):
                session.key_up(key)

    @staticmethod
    def _room_start(view: FrameView) -> bool:
        hint = vision.room_start_hint(view)
        return (
            view.text(vision.INTERACTION, scale=view.text_scale) == "开启战斗"
            and view.text(vision.INTERACTION_KEY, scale=view.text_scale) == "F"
            and "开启战斗" in hint
            and "选择一扇门" not in hint
        )

    @staticmethod
    def _supply_room_heal(view: FrameView, room: tuple[int, int]) -> bool:
        return (
            room == SUPPLY_ROOM_BYPASS
            and view.text(vision.INTERACTION, scale=view.text_scale) == "恢复生命值"
            and view.text(vision.INTERACTION_KEY, scale=view.text_scale) == "F"
        )

    def _perform_supply_bypass(self) -> HotelResult | None:
        """Go forward-right around the heal point/NPC, then resume normal targeting."""
        self.actions += 1
        self._pending = None
        self._walk_stop_frame = None
        self._info("旅馆阶段", "4/12 右前绕行补给点")
        self._log("4/12 补给点：按住 W+D 右前绕开回血点和商店 NPC，不按 F")
        outcome = self._hold_walk(
            SUPPLY_ROOM_BYPASS_WALK_SECONDS, bypass=True,
        )
        if outcome is not None:
            kind, value = outcome
            if kind == "stop":
                return self._stop(value, self._walk_stop_frame)
            if kind == "start":
                self.session.sleep(ACTION_POLL_SECONDS)
                return None
            if kind == "corridor":
                return self._stop("右前绕行后未确认4/12补给房，已停止并保留当前画面。",
                                  self._walk_stop_frame)
            if kind == "bypass":
                self._log("右前绕行途中出现交互提示，松开 W+D 后回到补给的绕行步骤")
            if kind == "lost":
                return self._stop(
                    "右前绕行后未确认4/12补给房，已停止并保留当前画面。",
                    self._walk_stop_frame,
                )
            if kind == "room":
                self._observe_room(value)
        self._supply_bypass_frame = self.session.screen()
        self.session.sleep(ACTION_POLL_SECONDS)
        return None

    def _perform_hourglass_walk(self) -> HotelResult | None:
        self.actions += 1
        self._pending = None
        self._walk_stop_frame = None
        self._info("旅馆阶段", "靠近沙漏")
        self._log("按住前进靠近沙漏并监听开战提示")
        outcome = self._hold_walk(HOURGLASS_WALK_SECONDS, hourglass=True)
        if outcome is not None:
            kind, value = outcome
            if kind == "stop":
                return self._stop(value, self._walk_stop_frame)
            if kind == "start":
                # _hold_walk already confirmed the same three-field F prompt
                # the main loop checks.  Press F right away instead of waiting
                # for a second stable main-loop frame: W has just been
                # released and the extra OCR round-trip can carry the
                # character out of interaction range.
                final_room = (
                    self.last_progress is not None
                    and self.last_progress[0] == self.last_progress[1]
                )
                return self._execute(HotelAction(
                    "battle",
                    "开始旅馆首领战斗" if final_room else "开始旅馆简化战斗",
                    key="f",
                ))
            if kind == "room":
                self._observe_room(value)
        self.session.sleep(ACTION_POLL_SECONDS)
        return None

    def _perform_walk(
        self, *, final: bool = False, fifth: bool = False,
        hourglass: bool = False,
        back: bool = False, back_key: str | None = None, bypass: bool = False,
    ) -> HotelResult | None:
        if hourglass:
            return self._perform_hourglass_walk()
        if bypass:
            return self._perform_supply_bypass()
        if back:
            return self._perform_back_walk(back_key)
        if not final and not fifth and self._approach_started_at is None:
            self._approach_started_at = self.clock()
            self._approach_room = self.last_progress
        if not final and not fifth and self._approach_walk_blind:
            self._approach_blind_walks += 1
            self._approach_walk_blind = False
        self.actions += 1
        self._pending = None
        self._walk_stop_frame = None
        phase = (
            "靠近最终房交互点" if final
            else "靠近第五房住宿激励路标" if fifth
            else "靠近补给商店" if self._approach_supply
            else "靠近战斗门"
        )
        self._info("旅馆阶段", phase)
        self._log(
            "按住前进前往最终房交互点并监听中央交互提示"
            if final
            else "按住前进前往第五房住宿激励临时路标，发现门牌后切换"
            if fifth else "按住前进并监听新帧"
        )
        if final:
            seconds = FINAL_TARGET_WALK_SECONDS
        elif fifth:
            seconds = FIFTH_ROOM_WAYPOINT_WALK_SECONDS
        else:
            seconds = ROOM_WALK_SECONDS
        outcome = self._hold_walk(
            seconds, final=final, fifth=fifth,
        )
        if outcome is not None:
            kind, value = outcome
            if kind == "stop":
                return self._stop(value, self._walk_stop_frame)
            if kind == "start":
                self.session.sleep(ACTION_POLL_SECONDS)
                return None
            if kind == "settlement":
                return self._press_settlement_from_walk(value)
            if kind == "room":
                self._observe_room(value)
        self.session.sleep(ACTION_POLL_SECONDS)
        return None

    def _press_settlement_from_walk(
        self, action: HotelAction,
    ) -> HotelResult | None:
        """Press F immediately after spotting a final-room prompt mid-walk."""
        stage = self._final_stage or "reward"
        if self._settlement_presses >= MAX_SETTLEMENT_PRESSES:
            return self._stop(
                self._final_press_failure_message(stage),
                self._walk_stop_frame,
            )
        now = self.clock()
        if (
            self._settlement_pressed_at is not None
            and now - self._settlement_pressed_at < RETRY_SECONDS
        ):
            self._known_wait = True
            self.session.sleep(ACTION_POLL_SECONDS)
            return None
        self._log(
            f"奔跑途中识别到「{self._final_target_name(stage)}」交互提示，"
            "立即松开前进并按 F"
        )
        return self._execute(action)

    def _perform_back_walk(self, back_key: str | None = None) -> HotelResult | None:
        side = (
            back_key[-1]
            if back_key and back_key[-1] in APPROACH_BACK_SIDES
            else self._approach_back_side
        )
        self._approach_back_side = "d" if side == "a" else "a"
        self.actions += 1
        self._pending = None
        self._walk_stop_frame = None
        self._info("旅馆阶段", "斜向后撤寻找战斗门图标")
        self._log(f"按住 S+{side.upper()} 斜向后撤寻找战斗门图标")
        outcome = self._hold_walk(
            APPROACH_BACK_WALK_SECONDS, back=True, back_side=side,
        )
        if outcome is not None:
            kind, value = outcome
            if kind == "stop":
                return self._stop(value, self._walk_stop_frame)
            if kind == "start":
                self.session.sleep(ACTION_POLL_SECONDS)
                return None
            if kind == "bypass":
                self._walk_stop_frame = None
            if kind == "room":
                self._observe_room(value)
        self.session.sleep(ACTION_POLL_SECONDS)
        return None

    # ---- state -----------------------------------------------------------
    def _set_final_stage(self, stage: str | None):
        """Switch the post-boss target and clear the previous steering memory."""
        self._final_stage = stage
        self._prompt_missing_since = None
        self._settlement_search_since = None
        self._settlement_pressed_at = None
        self._settlement_presses = 0
        self._door_x = None
        self._door_seen_at = None
        self._door_turn_sample = None
        self._door_turn_sample_source = None
        self._fifth_waypoint_x = None
        self._fifth_waypoint_seen_at = None

    def _reset_approach(self):
        self._door_x = None
        self._door_seen_at = None
        self._approach_started_at = None
        self._approach_room = None
        self._approach_supply = False
        self._approach_blind_walks = 0
        self._approach_backing = False
        self._approach_back_side = APPROACH_BACK_SIDES[0]
        self._approach_walk_blind = False
        self._approach_realign = False
        self._supply_turned = False
        self._supply_bypass_room = None
        self._supply_bypass_at = None
        self._supply_bypass_walks = 0
        self._supply_bypass_frame = None
        self._shop_scan_started_at = None
        self._hourglass_room = None
        self._hourglass_since = None
        self._final_cleared_room = None
        self._final_stage = None
        self._prompt_missing_since = None
        self._settlement_search_since = None
        self._tier_missing_since = None
        self._door_turn_sample = None
        self._door_turn_sample_source = None
        self._fifth_waypoint_x = None
        self._fifth_waypoint_seen_at = None

    def _observe_room(self, room: tuple[int, int]) -> bool:
        """Track room progress; return False on a conflicting counter."""
        previous = self.last_progress
        if previous is not None:
            if previous[1] != room[1] or room[0] < previous[0]:
                self._info("旅馆进度", f"{previous[0]}/{previous[1]} → {room[0]}/{room[1]}")
                return False
            if room[0] == previous[0]:
                return True
        if previous is not None and room[0] != previous[0]:
            self._reset_approach()
            self._shop_visited_room = None
            self._shop_visited_at = None
            # Remembering that this room had a supply shop must survive
            # leaving the shop with Esc (otherwise its NPC icon can look like
            # a battle door again), but not a move to the next room.
            self._shop_seen_room = None
            self._shop_seen_at = None
        if previous is None:
            # The first confirmed room proves registration completed.  Keep
            # the pre-room click retry timeout from firing after a fight or
            # during a post-victory transition.
            self._register_clicked_at = None
            self._register_clicks = 0
        self.last_progress = room
        if not self.rooms or self.rooms[-1] != room:
            self.rooms.append(room)
        self._info("旅馆房间", f"{room[0]}/{room[1]}")
        self._log(f"已确认房间 {room[0]}/{room[1]}")
        return True

    def _reset_card(self):
        self._card_page = None
        self._card_select_at = None
        self._card_select_started_at = None
        self._card_confirm_at = None
        self._pending_card_title = None
        self._card_tooltip_at = None
        self._card_tooltip_clicks = 0

    def _reshape_step(self, view: FrameView, now: float) -> HotelAction | None:
        action = vision.reshape_action(view)
        if action is None:
            return None
        if (self._reshape_pressed_at is not None
                and now - self._reshape_pressed_at < RESHAPE_CONFIRM_RETRY_SECONDS):
            self._known_wait = True
            return None
        if self._reshape_presses >= MAX_RESHAPE_CONFIRMS:
            return HotelAction(
                "stop", "催化剂重塑：按F确认后页面仍未切换，已停止。",
            )
        return action

    def _card_step(self, view: FrameView, now: float) -> HotelAction | None:
        action = vision.card_action(view)
        title = view.text(vision.ROOM_TITLE, scale=view.text_scale)
        if action is None:
            if title not in vision._CARD_TITLES and self._card_page is not None:
                self._reset_card()
            return None
        if title != self._card_page:
            self._card_page = title
            self._card_select_at = None
            self._card_select_started_at = None
            self._card_confirm_at = None
            self._card_tooltip_at = None
            self._card_tooltip_clicks = 0
        if action.label == vision.CARD_TOOLTIP_CLOSE_LABEL:
            if self._card_tooltip_clicks >= MAX_CARD_TOOLTIP_CLICKS:
                return HotelAction(
                    "stop", f"{title}：关闭词条提示后仍未回到选卡页，已停止。",
                )
            if (self._card_tooltip_at is not None
                    and now - self._card_tooltip_at < CARD_TOOLTIP_RETRY_SECONDS):
                self._known_wait = True
                return None
            return action
        if action.key != "f":
            if self._card_confirm_at is not None:
                # Confirming a card can reveal another card with the same title
                # (for example a talent that grants several picks).  The new
                # page starts unlit again, so it needs its own selection
                # timers instead of inheriting the previous card's deadlines.
                self._card_confirm_at = None
                self._card_select_at = None
                self._card_select_started_at = None
                self._card_tooltip_at = None
                self._card_tooltip_clicks = 0
            if self._card_select_started_at is not None:
                if now - self._card_select_started_at >= CARD_SELECT_TIMEOUT_SECONDS:
                    return HotelAction(
                        "stop", f"{title}：按数字键选卡后确认按钮未点亮，已停止。",
                    )
                if (self._card_select_at is not None
                        and now - self._card_select_at < CARD_SELECT_RETRY_SECONDS):
                    self._known_wait = True
                    return None
            self._pending_card_title = title
            return action
        if self._card_confirm_at is not None:
            if now - self._card_confirm_at >= CARD_CONFIRM_TIMEOUT_SECONDS:
                return HotelAction(
                    "stop", f"{title}：确认后选卡页面未切换，已停止。",
                )
            self._known_wait = True
            return None
        self._pending_card_title = title
        return action

    def _learn_door_gain(self, x: int, now: float, *, source: str = "door"):
        """Measure pixels-per-count from the last door turn(s).

        With no gain yet, the vision layer sends short probes.  Their motion
        can be only a pixel or two at low sensitivity, so keep the original
        badge position and let ``_execute`` add the next probe's counts until
        the displacement is measurable.  After the gain is known, a normal
        proportional turn is big enough to refine it directly.
        """
        sample = self._door_turn_sample
        if sample is None:
            return
        if (self._door_turn_sample_source or "door") != source:
            # A turn toward the temporary fifth-room waypoint and a turn toward
            # a battle door have different anchors; never mix them.
            self._door_turn_sample = None
            self._door_turn_sample_source = None
            return
        before_x, step, at = sample
        if now - at > DOOR_TURN_SAMPLE_SECONDS:
            self._door_turn_sample = None
            return
        if step == 0:
            self._door_turn_sample = None
            return
        delta = x - before_x
        if delta * step > 0:
            self._door_turn_sample = None
            return
        known_gain = self._door_gain is not None
        min_pixels = (
            DOOR_TURN_SAMPLE_MIN_PIXELS
            if known_gain else DOOR_PROBE_MIN_PIXELS
        )
        if abs(delta) < min_pixels:
            # Keep the reference x and accumulated counts for the next probe.
            return
        if known_gain and abs(step) < DOOR_TURN_SAMPLE_MIN_COUNTS:
            self._door_turn_sample = None
            return
        measured = abs(delta) / abs(step)
        if measured > DOOR_GAIN_MAX:
            self._door_turn_sample = None
            return
        if measured < DOOR_GAIN_MIN:
            # At very low sensitivity the first accumulated probe crossing
            # two pixels can still understate the true gain.  Keep the sample
            # so a few more probes produce a more precise ratio; once a gain
            # is known, reject noisy tiny movements instead.
            if known_gain:
                self._door_turn_sample = None
            return
        self._door_turn_sample = None
        if self._door_gain is None:
            self._door_gain = measured
        else:
            self._door_gain = (
                self._door_gain * (1.0 - DOOR_GAIN_SMOOTHING)
                + measured * DOOR_GAIN_SMOOTHING
            )

    def _door_action(
        self, x: int, *, approaching: bool, supply: bool = False,
    ) -> HotelAction:
        key, label, step = vision.door_turn(x, self._door_gain)
        self._log(
            f"DEBUG门牌 x={x} 偏移={x - vision.DOOR_AIM_X} 步长={step} "
            f"增益={self._door_gain} 样本={self._door_turn_sample}"
        )
        if key == "w":
            if supply:
                label = "继续靠近补给商店"
            elif approaching:
                label = "继续靠近战斗门"
            return HotelAction("walk", label, key="w")
        if supply:
            label = "对准补给商店"
        return HotelAction("turn", label, key=key, step=step)

    def _hourglass_action(self, x: int) -> HotelAction:
        """Steer onto the hourglass badge or walk once it is centred."""
        key, _label, step = vision.hourglass_turn(x, self._door_gain)
        self._log(
            f"DEBUG沙漏牌 x={x} 偏移={x - vision.HOURGLASS_AIM_X} 步长={step} "
            f"增益={self._door_gain} 样本={self._door_turn_sample}"
        )
        if key == "w":
            return HotelAction("walk_hourglass", "靠近沙漏", key="w")
        return HotelAction("turn", "转向对准沙漏", key=key, step=step)

    @staticmethod
    def _final_target_name(stage: str) -> str:
        return vision.FINAL_TARGET_LABELS.get(
            stage, vision.FINAL_REWARD_LABEL,
        )

    def _final_target_action(self, x: int, stage: str) -> HotelAction:
        name = self._final_target_name(stage)
        key, _label, step = vision.final_target_turn(x, self._door_gain)
        if key == "w":
            return HotelAction("walk_final", f"继续靠近{name}", key="w")
        return HotelAction(
            "turn", f"转向对准{name}", key=key, step=step,
        )

    def _fifth_waypoint_action(self, x: int) -> HotelAction:
        """Steer onto the fifth room's temporary 住宿激励 waypoint."""
        key, _label, step = vision.final_target_turn(x, self._door_gain)
        self._log(
            f"DEBUG第五房路标 x={x} 偏移={x - vision.FINAL_AIM_X} 步长={step} "
            f"增益={self._door_gain} 样本={self._door_turn_sample}"
        )
        if key == "w":
            return HotelAction("walk_fifth", "靠近住宿激励路标", key="w")
        return HotelAction(
            "turn", "转向对准住宿激励路标", key=key, step=step, anchor_x=x,
        )

    def _final_press_failure_message(self, stage: str) -> str:
        name = self._final_target_name(stage)
        if stage == "reward":
            return (
                f"「{name}」结算点：按下交互键后仍未打开住宿激励弹窗，"
                "已停止。"
            )
        return (
            f"「{name}」退出点：按下交互键后仍未进入结算页，已停止。"
        )

    def _visible_battle_target(
        self, view: FrameView, room: tuple[int, int], now: float,
    ) -> tuple[int, int] | None:
        """Return a battle-door target, ignoring a flickering shop icon."""
        battle_target, _supply, battle_labeled = (
            vision.door_choice_details(view)
        )
        if (
            battle_target is not None
            and not battle_labeled
            and self._shop_seen_room == room
            and self._shop_seen_at is not None
            and now - self._shop_seen_at <= SHOP_LABEL_MEMORY_SECONDS
        ):
            return None
        return battle_target

    def _fifth_waypoint_step(
        self, view: FrameView, now: float,
    ) -> HotelAction | None:
        """Steer onto the fifth room's temporary 住宿激励 walking waypoint.

        Only called when no door or shop target was returned above.  A recent
        label position bridges a one-frame OCR flicker; without one the caller
        keeps sweeping.  This never presses F.
        """
        target = vision.fifth_room_waypoint(view)
        if target is not None:
            x = target[0]
            self._learn_door_gain(x, now, source="fifth")
            self._fifth_waypoint_x = x
            self._fifth_waypoint_seen_at = now
            return self._fifth_waypoint_action(x)
        recent = (
            self._fifth_waypoint_x is not None
            and self._fifth_waypoint_seen_at is not None
            and now - self._fifth_waypoint_seen_at <= DOOR_MEMORY_SECONDS
        )
        if recent and self._door_turn_sample is None:
            return self._fifth_waypoint_action(self._fifth_waypoint_x)
        if recent:
            self._known_wait = True
            return None
        return None

    def _next_action(self, view: FrameView, frame) -> HotelAction | None:
        self._known_wait = False
        self._pending_card_title = None
        self._approach_walk_blind = False
        now = self.clock()

        if self._retry_pending:
            retry = self._retry_action(view, frame, now)
            if retry is not None:
                return retry
            if self._known_wait:
                return None
        if self._recovery_active:
            recovered = self._recovery_action(view, frame, now)
            if recovered is not None:
                return recovered
            if self._known_wait:
                return None

        # Card selection is a standalone page, not a post-battle phase.  A
        # talent can open it before registration or the first room, and a
        # single reward can show several cards in a row; always handle it
        # before room/registration/battle logic.
        card = self._card_step(view, now)
        if card is not None:
            return card

        reshape = self._reshape_step(view, now)
        if reshape is not None:
            return reshape
        if vision.reshape_page(view):
            # The reshape title is readable but its confirm button is not.
            # Keep this modal page from falling through to lobby shortcuts.
            return None

        shop = vision.shop_exit_action(view)
        if shop is not None:
            if self._shop_exit_at is None:
                # Entering a supply shop interrupts the room approach.  Start
                # a fresh search after Esc instead of carrying over the old
                # door memory or an already-running approach timer.
                self._reset_approach()
            if self._shop_exits >= MAX_SHOP_EXITS:
                return HotelAction(
                    "stop", "商店页面按 Esc 后仍未离开，已停止（未购买）。",
                )
            if self._shop_exit_at is None or now - self._shop_exit_at >= RETRY_SECONDS:
                return shop
            self._known_wait = True
            return None
        if (self._shop_exit_at is not None
                and now - self._shop_exit_at >= RETRY_SECONDS):
            self._shop_exit_at = None
            self._shop_exits = 0
        if self._supply_bypass_frame is not None:
            frame_after_bypass = view.frame is self._supply_bypass_frame
            self._supply_bypass_frame = None
            if frame_after_bypass:
                return None

        bonus = vision.lodging_bonus_action(view, self.reward)
        if bonus is not None:
            if self._bonus_clicks >= MAX_BONUS_CLICKS:
                return HotelAction("stop", self._bonus_failure_message())
            if (self._bonus_clicked_at is None
                    or now - self._bonus_clicked_at >= RETRY_SECONDS):
                return bonus
            self._known_wait = True
            return None

        reward = vision.reward_popup_action(view)
        if reward is not None:
            if self._reward_clicks >= MAX_REWARD_POPUPS:
                return HotelAction("stop", "奖励弹窗关闭后仍未消失，已停止。")
            if (self._reward_clicked_at is None
                    or now - self._reward_clicked_at >= REWARD_COOLDOWN_SECONDS):
                return reward
            self._known_wait = True
            return None

        # 「获得礼宾卡」奖励卡大图：顶部读到「获得礼宾卡」、卡面下方提示
        # 「点击空白处关闭」时点空白处关闭。它是独立的奖励展示页，没有确认
        # 键，因此不能走选卡流程（按 F / 数字键都不合适）。
        reward_card = vision.reward_card_action(view)
        if reward_card is not None:
            if self._reward_card_clicks >= MAX_REWARD_CARD_CLICKS:
                return HotelAction(
                    "stop", "获得礼宾卡奖励卡点击空白后仍未关闭，已停止。",
                )
            if (self._reward_card_clicked_at is None
                    or now - self._reward_card_clicked_at >= REWARD_COOLDOWN_SECONDS):
                return reward_card
            self._known_wait = True
            return None
        if (self._reward_card_clicked_at is not None
                and now - self._reward_card_clicked_at >= REWARD_COOLDOWN_SECONDS):
            # 页面消失并稳定一段时间后清零，下一张奖励卡仍有完整的重试次数。
            self._reward_card_clicked_at = None
            self._reward_card_clicks = 0

        exit_action = vision.settlement_exit_action(view)
        if exit_action is not None:
            if self._exit_clicks >= MAX_EXIT_CLICKS:
                return HotelAction(
                    "stop", "结算页：点击退出后仍未离开，已停止（不会重新挑战）。",
                )
            if (self._exit_clicked_at is None
                    or now - self._exit_clicked_at >= RETRY_SECONDS):
                return exit_action
            self._known_wait = True
            return None

        # A later room can begin its encounter without the original
        # "与目标交互后开启战斗" hint (the HUD prompt is shorter) and, if that
        # short-lived prompt is missed, the fight may already be running.
        # Only take over after registration and once a room has been seen, so
        # lobby or registration UI can never be mistaken for combat.
        if (
            self.register_sent
            and self.last_progress is not None
            and self._exit_clicked_at is None
            and find_combat_hud(view.frame) is not None
        ):
            return HotelAction("combat", "接管已开始的简化战斗")

        # Starting the task during a fight is also a valid mid-run start.  The
        # fight can finish before a room counter is readable; the room HUD is
        # adopted afterwards, before any room/door decision is made.
        if (
            self.resume
            and not self.register_sent
            and self.last_progress is None
            and self._exit_clicked_at is None
            and find_combat_hud(view.frame) is not None
        ):
            return HotelAction("combat", "接管当前对局中已开始的简化战斗")

        # Only verify the difficulty while it is still unknown: either at the
        # very start of an already-running room, or while adopting a resumed
        # run.  A new run has already chosen its tier on the registration page.
        needs_tier = (
            (self.resume and not self.resumed)
            or (not self.register_sent and not self._tier_verified)
        )
        room, tier = room_evidence(
            view, expected=self.expected_tier, include_tier=needs_tier,
        )
        if room is not None:
            # After clicking Exit the settlement animation can still expose a
            # stale room HUD for a frame.  It must not be mistaken for a new
            # (or conflicting) room while we wait for the lobby.
            if self._exit_clicked_at is not None:
                return None
            if not self._observe_room(room):
                return HotelAction("stop", "房号或总数与已确认进度不符，未继续输入。")
            if self.resume and not self.resumed and not self.register_sent:
                if self._resume_since is None:
                    self._resume_since = now
                observed_level = (
                    room_level(view) if tier is not None else None
                )
                if tier is None or observed_level is None:
                    if now - self._resume_since >= RESUME_OCR_TIMEOUT_SECONDS:
                        return HotelAction(
                            "stop",
                            "当前在房间内，但未能从左上角确认关卡与难度；"
                            "请保持房间信息清晰后重试。",
                        )
                    self._known_wait = True
                    return None
                # The HUD is the source of truth for an already-started run:
                # configured difficulty/level describe a new registration, not
                # the room the player is standing in right now.
                self.expected_tier = tier
                self.level = observed_level
                self.register_sent = True
                self.resumed = True
                self._tier_verified = True
                self._register_clicked_at = None
                self._register_clicks = 0
                self._resume_since = None
                message = (
                    f"检测到进行中的对局：{observed_level}，难度{tier}，"
                    f"进度{room[0]}/{room[1]}；从当前房间继续。"
                )
                self._info("旅馆中途继续", message)
                self._log(message)
            if needs_tier and self.expected_tier is None:
                return HotelAction(
                    "stop",
                    "当前在房间内，无法核实最高已解锁难度；请从旅馆大厅或登记页启动。",
                )
            if needs_tier and not self._tier_verified:
                if self._tier_mismatch_room != room:
                    self._tier_mismatch = None
                    self._tier_mismatch_frames = 0
                    self._tier_mismatch_room = room
                if tier is None:
                    # The room counter is still positive evidence that we are
                    # in the same confirmed room.  Difficulty OCR can drop out
                    # while the camera turns; do not turn that into an unknown
                    # frame that blocks the hourglass approach.  Stop only
                    # after the bounded grace period if the tier remains
                    # unreadable during this initial check.
                    if self._tier_missing_since is None:
                        self._tier_missing_since = now
                    if now - self._tier_missing_since >= TIER_OCR_GRACE_SECONDS:
                        return HotelAction(
                            "stop",
                            "当前房间进度已确认，但连续多帧无法从左上角确认难度"
                            f"（目标难度 {self.expected_tier}），已停止并保留当前画面。",
                        )
                    self._known_wait = True
                    self._tier_mismatch = None
                    self._tier_mismatch_frames = 0
                else:
                    self._tier_missing_since = None
                    if tier != self.expected_tier:
                        if tier == self._tier_mismatch:
                            self._tier_mismatch_frames += 1
                        else:
                            self._tier_mismatch = tier
                            self._tier_mismatch_frames = 1
                        if self._tier_mismatch_frames < TIER_MISMATCH_FRAMES:
                            self._known_wait = True
                            return None
                        return HotelAction(
                            "stop",
                            f"当前显示难度 {tier}，与目标难度 {self.expected_tier} 不符，已停止。",
                        )
                    self._tier_mismatch = None
                    self._tier_mismatch_frames = 0
                    self._tier_verified = True
            final_room = room[0] == room[1]
            if (
                final_room
                and self._final_cleared_room != room
                and "交互后结算本局" in view.text(
                    vision.ROOM_START_HINT, scale=view.text_scale,
                )
            ):
                # This persistent hint appears as soon as the boss dies, so
                # it proves the fight is over but is not an interaction prompt.
                self._final_cleared_room = room
                self._set_final_stage("reward")
                self._log("通过最终房提示确认首领已击败，开始寻找「住宿激励」结算点")
            if final_room and self._final_cleared_room == room:
                # After the boss dies, walk to the floating 住宿激励 label and
                # press F only when the central interaction prompt appears.
                # Declining or claiming that reward moves to the second stage,
                # 退房离店; only then may the checkout prompt be pressed.
                stage = self._final_stage or "reward"
                target_name = self._final_target_name(stage)
                prompt = vision.settlement_action(view, stage)
                if prompt is not None:
                    if self._settlement_presses >= MAX_SETTLEMENT_PRESSES:
                        return HotelAction(
                            "stop", self._final_press_failure_message(stage),
                        )
                    if (self._settlement_pressed_at is None
                            or now - self._settlement_pressed_at
                            >= RETRY_SECONDS):
                        return prompt
                    self._known_wait = True
                    return None
                if self._settlement_search_since is None:
                    self._settlement_search_since = now
                if (
                    now - self._settlement_search_since
                    >= FINAL_TARGET_SEARCH_TIMEOUT_SECONDS
                ):
                    return self._begin_recovery(
                        now,
                        f"最终房寻找「{target_name}」交互点超过 "
                        f"{FINAL_TARGET_SEARCH_TIMEOUT_SECONDS:g} 秒未找到可寻路目标",
                    )
                target = vision.final_room_target(view, stage)
                if target is not None:
                    x = target[0]
                    self._learn_door_gain(x, now)
                    self._door_x = x
                    self._door_seen_at = now
                    return self._final_target_action(x, stage)
                recent = (
                    self._door_x is not None
                    and self._door_seen_at is not None
                    and now - self._door_seen_at <= DOOR_MEMORY_SECONDS
                )
                if recent and self._door_turn_sample is None:
                    return self._final_target_action(self._door_x, stage)
                if recent:
                    self._known_wait = True
                    return None
                return self._search_turn_action(room, f"寻找{target_name}", now)
            if self._room_start(view):
                return HotelAction(
                    "battle",
                    "开始旅馆首领战斗" if final_room else "开始旅馆简化战斗",
                    key="f",
                )
            approaching = (
                self._approach_started_at is not None
                and self._approach_room == room
            )
            # Later rooms ask the player to interact with the hourglass before
            # the door-selection prompt returns.  Entering while the camera is
            # still turning can leave the hourglass off-screen, so steer onto
            # the hourglass' floating battle badge and walk once it is centred
            # instead of waiting for a door label.
            hint = vision.room_start_hint(view)
            hourglass_hint = "开启战斗" in hint and "选择一扇门" not in hint
            prompt_visible = room_prompt(view, room)
            # Once the hourglass prompt has been seen, its OCR can drop for a
            # frame while turning.  Keep steering with the remembered badge
            # position until the next-room prompt comes back, bounded by the
            # same hourglass timeout.  Without this, a missing prompt used to
            # stop the run while the player was still outside the interaction
            # range.
            hourglass_active = hourglass_hint or (
                self._hourglass_room == room
                and self._hourglass_since is not None
                and not prompt_visible
            )
            if hourglass_active and not approaching:
                if self._hourglass_room != room:
                    self._hourglass_room = room
                    self._hourglass_since = now
                    self._approach_started_at = None
                    self._approach_room = None
                    self._approach_supply = False
                    self._approach_blind_walks = 0
                    self._approach_backing = False
                    self._approach_back_side = APPROACH_BACK_SIDES[0]
                    self._approach_walk_blind = False
                    self._approach_realign = False
                    self._supply_bypass_room = None
                    self._supply_bypass_at = None
                    self._supply_bypass_walks = 0
                    self._shop_scan_started_at = None
                    self._door_x = None
                    self._door_seen_at = None
                    self._door_turn_sample = None
                    self._door_turn_sample_source = None
                elif (
                    self._hourglass_since is not None
                    and now - self._hourglass_since >= HOURGLASS_SEARCH_TIMEOUT_SECONDS
                ):
                    return self._begin_recovery(
                        now,
                        "靠近沙漏后仍未出现开战提示，"
                        f"超过 {HOURGLASS_SEARCH_TIMEOUT_SECONDS:g} 秒未找到可寻路目标",
                    )
                # The hourglass carries the same floating battle badge as a
                # door (for example 精英战斗) directly above the glass.  Steer
                # onto that badge like the final-room target: the old blind
                # walk/turn alternation never aimed at the glass, so it only
                # passed by instead of bringing up the F battle prompt.
                target = vision.hourglass_target(view)
                if target is not None:
                    x = target[0]
                    self._learn_door_gain(x, now)
                    self._door_x = x
                    self._door_seen_at = now
                    return self._hourglass_action(x)
                recent = (
                    self._door_x is not None
                    and self._door_seen_at is not None
                    and now - self._door_seen_at <= DOOR_MEMORY_SECONDS
                )
                if recent and self._door_turn_sample is None:
                    # The badge blinked out for a frame while turning: keep
                    # steering with the last seen x instead of sweeping away.
                    return self._hourglass_action(self._door_x)
                if recent:
                    self._known_wait = True
                    return None
                return self._search_turn_action(room, "寻找沙漏", now)
            if self._hourglass_room == room and prompt_visible:
                # Reaching the hourglass brought the door-selection prompt
                # back; the next action can choose a battle door normally.
                self._hourglass_room = None
                self._hourglass_since = None
            if self._supply_room_heal(view, room):
                # Only this room's explicit F=heal prompt proves the bypass is
                # needed.  Normal fight rooms and healing elsewhere stay intact.
                if self._supply_bypass_room != room:
                    self._supply_bypass_room = room
                    self._supply_bypass_at = now
                    self._supply_bypass_walks = 0
                elif now - self._supply_bypass_at >= APPROACH_TIMEOUT_SECONDS:
                    return HotelAction(
                        "stop", "4/12 补给房右前绕行后仍未找到战斗门，已停止并保留当前画面。",
                    )
                if self._supply_bypass_walks >= SUPPLY_ROOM_BYPASS_WALK_LIMIT:
                    return HotelAction(
                        "stop", "4/12 补给房右前绕行次数已达上限，未再靠近回血点，已停止并保留当前画面。",
                    )
                return HotelAction("walk_bypass", "右前绕开回血点和商店 NPC", key="wd")
            if (approaching
                    and now - self._approach_started_at >= APPROACH_TIMEOUT_SECONDS):
                if self._approach_supply:
                    return HotelAction(
                        "stop",
                        "接近补给商店后仍未打开商店页面，已停止并保留当前画面。",
                    )
                return HotelAction(
                    "stop",
                    "接近战斗门后仍未出现开战提示，已停止并保留当前画面。",
                )
            # The room counter is already confirmed on this frame.  The
            # next-room prompt is a separate OCR region and often disappears
            # for a few frames while the camera turns, while a shop label is
            # being swept, or after cards close.  Returning None here made
            # those frames count as unknown input and stopped the run before
            # the bounded search below could find the door/shop again.
            # Keep sweeping from the confirmed room instead; the existing
            # shop/approach/hourglass timeouts still bound the search.
            if not approaching and not prompt_visible:
                if self._prompt_missing_since is None:
                    self._prompt_missing_since = now
                elif (
                    now - self._prompt_missing_since
                    >= ROOM_PROMPT_SEARCH_TIMEOUT_SECONDS
                ):
                    return self._begin_recovery(
                        now,
                        (
                            "最终房提示消失后仍未找到沙漏"
                            if final_room
                            else "房间提示消失后仍未找到下一扇门"
                        )
                        + f"超过 {ROOM_PROMPT_SEARCH_TIMEOUT_SECONDS:g} 秒未找到可寻路目标",
                    )
            else:
                self._prompt_missing_since = None
            if approaching and not self._approach_supply:
                # A battle door has been chosen and approached.  Do not turn
                # after another door while walking: a drifting badge used to
                # make the camera oscillate.  If the chosen icon drifts left
                # of the aim point, however, stop walking and turn back onto
                # it: the chosen door is always the leftmost battle door, so
                # a left-offset target cannot be another door to its right.
                # A right-offset target is ignored because it may be another
                # battle door left over after the chosen badge faded.
                battle_target = self._visible_battle_target(view, room, now)
                if battle_target is not None and (
                    # The chosen door's badge can sit right of the aim point
                    # and still be inside the alignment band (for example
                    # x=920): it still belongs to the chosen door, and
                    # ignoring it used to count blind walks until the
                    # engine backed off.
                    battle_target[0]
                    <= vision.DOOR_AIM_X + vision.DOOR_ALIGN_PX
                    # While backing off, any recognised battle door is the
                    # landmark the back-off is looking for.  Stop reversing
                    # and steer back onto it, even when it is right of aim.
                    or self._approach_backing
                    # Steering back onto a door recovered right of the aim
                    # point keeps accepting it while its badge moves across
                    # the screen: a large turn can leave it still right of
                    # the alignment band for the next frame.
                    or self._approach_realign
                ):
                    x = battle_target[0]
                    self._learn_door_gain(x, now)
                    self._door_x = x
                    self._door_seen_at = now
                    if self._approach_backing:
                        # The 30s approach deadline kept counting down while
                        # the badge was lost.  A recovered door starts a
                        # fresh approach window; otherwise the run would
                        # stop on the very next frame after backing off.
                        self._approach_started_at = now
                        self._approach_realign = True
                    self._approach_blind_walks = 0
                    self._approach_backing = False
                    if abs(x - vision.DOOR_AIM_X) > vision.DOOR_ALIGN_PX:
                        return self._door_action(x, approaching=True)
                    self._approach_realign = False
                    return HotelAction("walk", "继续靠近战斗门", key="w")
                if self._approach_backing:
                    return HotelAction(
                        "walk_back", "后退寻找战斗门图标",
                        key=f"s{self._approach_back_side}",
                    )
                if self._approach_blind_walks >= APPROACH_BLIND_WALK_LIMIT:
                    self._approach_backing = True
                    self._log(
                        f"门牌消失后已前进 {self._approach_blind_walks} 次，"
                        "改为斜向后撤寻找图标"
                    )
                    return HotelAction(
                        "walk_back", "后退寻找战斗门图标",
                        key=f"s{self._approach_back_side}",
                    )
                self._approach_walk_blind = True
                return HotelAction("walk", "继续靠近战斗门", key="w")
            battle_target, supply_target, battle_labeled = (
                vision.door_choice_details(view)
            )
            if supply_target is not None:
                self._shop_seen_room = room
                self._shop_seen_at = now
            if (
                battle_target is not None
                and not battle_labeled
                and self._shop_seen_room == room
            ):
                # Once a supply shop has been seen in this room, its NPC icon
                # can keep matching the battle template even after the shop
                # label disappears.  Never let that template-only icon start
                # a battle-door approach or restart the 4-second shop scan;
                # only a real battle-door label may override the scan.
                battle_target = None
            if battle_target is not None:
                target = battle_target
                self._approach_supply = False
                self._shop_scan_started_at = None
                # A readable battle door always wins over the temporary
                # fifth-room 住宿激励 waypoint.
                self._fifth_waypoint_x = None
                self._fifth_waypoint_seen_at = None
            elif (
                not approaching
                and self._shop_visited_room == room
                and self._shop_visited_at is not None
                and now - self._shop_visited_at
                >= SHOP_RETURN_SEARCH_TIMEOUT_SECONDS
            ):
                return self._begin_recovery(
                    now,
                    "离开补给商店后仍未找到战斗门，"
                    f"超过 {SHOP_RETURN_SEARCH_TIMEOUT_SECONDS:g} 秒未找到可寻路目标",
                )
            elif self._approach_supply:
                # The room scan already finished and the shop was chosen.
                # Keep walking toward it until its page opens or a battle
                # door becomes visible.
                target = supply_target
            elif supply_target is None:
                target = None
            elif self._shop_visited_room == room:
                # This room's shop was already left with Esc.  Searching for
                # a battle door must not walk straight back into it.
                target = None
            else:
                # Seeing a supply shop must not send the player straight at
                # the NPC icon.  Keep sweeping first; the shop is only the
                # fallback when no battle door can be found.
                if self._shop_scan_started_at is None:
                    self._shop_scan_started_at = now
                if now - self._shop_scan_started_at >= SHOP_SCAN_SECONDS:
                    target = supply_target
                    self._approach_supply = True
                    # Committing to the shop must make it a real approach even
                    # if the camera turns toward it and the floating label
                    # disappears before the first W hold.
                    self._approach_started_at = now
                    self._approach_room = room
                else:
                    target = None
            if target is not None:
                x = target[0]
                self._learn_door_gain(x, now)
                self._door_x = x
                self._door_seen_at = now
                action = self._door_action(
                    x, approaching=approaching, supply=self._approach_supply,
                )
                if self._approach_supply:
                    self._supply_turned = action.kind == "turn"
                return action
            recent = (
                self._door_x is not None
                and self._door_seen_at is not None
                and now - self._door_seen_at <= DOOR_MEMORY_SECONDS
            )
            if self._approach_supply:
                # The shop was already chosen after the 4-second scan.  Its
                # floating label often vanishes as the camera turns it toward
                # the aim point.  Never fall back to the rightward battle-door
                # sweep here: turn toward the last seen position at most once,
                # then keep walking until the shop page opens or the approach
                # timeout fires.
                if not self._supply_turned and recent:
                    action = self._door_action(
                        self._door_x, approaching=True, supply=True,
                    )
                    if action.kind == "turn":
                        self._supply_turned = True
                    return action
                return HotelAction("walk", "继续靠近补给商店", key="w")
            if recent and self._door_turn_sample is None:
                return self._door_action(self._door_x, approaching=approaching)
            if recent:
                # Wait for the post-turn frame to expose the badge before
                # issuing another turn from stale coordinates.
                self._log(
                    f"DEBUG门牌未重现 记忆x={self._door_x} 增益={self._door_gain} "
                    f"样本={self._door_turn_sample} 距上次={now - self._door_seen_at:.2f}s"
                )
                self._log("DEBUG候选 " + " | ".join(_debug_words(view)[:20]))
                self._known_wait = True
                return None
            if approaching:
                # The floating door label and the left-hand hint can both
                # disappear while the player is still walking toward the
                # hourglass.  Once a battle door has been chosen, keep moving
                # in the aligned direction instead of turning away to hunt for
                # a hint or a badge; turning here made the player circle in
                # front of the first door without ever reaching the prompt.
                # The approach timeout and the prompt/room checks in
                # _hold_walk still bound this walk.
                return HotelAction("walk", "继续靠近战斗门", key="w")
            # Use the full-width sweep for a blind search.  Turns do not
            # consume the action budget and there is no turn-count cap.
            if room[0] == 5 and not final_room and not self._approach_supply:
                waypoint_action = self._fifth_waypoint_step(view, now)
                if waypoint_action is not None or self._known_wait:
                    return waypoint_action
            if self._shop_visited_room == room:
                return self._search_turn_action(
                    room, "离开商店后继续寻找战斗门", now,
                )
            if supply_target is not None and not self._approach_supply:
                return self._search_turn_action(
                    room, "先寻找战斗门（暂不进入补给商店）", now,
                )
            return self._search_turn_action(
                room, "寻找沙漏" if final_room else "寻找战斗门", now,
            )

        if self.register_sent:
            if self._register_clicked_at is None:
                return None
            elapsed = now - self._register_clicked_at
            if elapsed >= REGISTER_RETRY_SECONDS:
                registration = registration_action(
                    view, mode=self.mode, offset=self.offset,
                    level=self.level or None, team=self.team,
                )
                if (registration is not None
                        and registration.label.startswith("登记入住")):
                    if self._register_clicks >= MAX_REGISTER_CLICKS:
                        return HotelAction(
                            "stop",
                            "登记入住连续点击后页面仍未切换，已停止（未重复入住）。",
                        )
                    # The registration page is still actionable after the
                    # grace period, so the click was not accepted.  Clear the
                    # latch and let the normal two-frame confirmation send one
                    # more click; a loading screen or first room is still
                    # waited for normally.
                    self.register_sent = False
                elif elapsed >= REGISTER_TRANSITION_TIMEOUT_SECONDS:
                    return HotelAction(
                        "stop",
                        "登记入住后页面未进入房间，已停止并保留当前画面。",
                    )
                else:
                    self._known_wait = True
                    return None
            else:
                self._known_wait = True
                return None
        current_level = vision.registration_level(view)
        if current_level is not None:
            if self.level and current_level != self.level:
                if self._level_back_at is not None:
                    if now - self._level_back_at >= LEVEL_SWITCH_TIMEOUT_SECONDS:
                        return HotelAction(
                            "stop",
                            "切换旅馆关卡后页面未返回大厅，已停止。",
                        )
                    self._known_wait = True
                    return None
                return HotelAction(
                    "click", "返回旅馆大厅", vision.LEVEL_BACK_POINT,
                )
            self._level_back_at = None
        recommended = None
        if self._team_tab_at is not None or self._team_apply_at is not None:
            recommended = vision.recommended_team_action(view, team=self.team)
        if recommended is not None:
            if self._team_apply_at is not None:
                if now - self._team_apply_at >= TEAM_SETUP_TIMEOUT_SECONDS:
                    return HotelAction(
                        "stop",
                        "应用推荐搭档后列表仍未关闭，已停止（未重复点击）。",
                    )
                self._known_wait = True
                return None
            if self._team_apply_clicks:
                return None
            return recommended
        registration = registration_action(
            view, mode=self.mode, offset=self.offset,
            level=self.level or None, team=self.team,
        )
        if registration is not None:
            if registration.label == "打开推荐搭档":
                if self._team_apply_at is not None:
                    if now - self._team_apply_at >= TEAM_SETUP_TIMEOUT_SECONDS:
                        return HotelAction(
                            "stop",
                            "应用推荐搭档后阵容仍未就绪，已停止（未重复输入）。",
                        )
                    self._known_wait = True
                    return None
                if self._team_tab_at is not None:
                    if now - self._team_tab_at >= TEAM_SETUP_TIMEOUT_SECONDS:
                        return HotelAction(
                            "stop",
                            "打开推荐搭档后页面未切换，已停止（未重复点击）。",
                        )
                    self._known_wait = True
                    return None
            return registration
        if (self._team_apply_at is not None
                and now - self._team_apply_at < TEAM_SETUP_TIMEOUT_SECONDS):
            self._known_wait = True
            return None
        if (self._team_tab_at is not None
                and now - self._team_tab_at < TEAM_SETUP_TIMEOUT_SECONDS):
            self._known_wait = True
            return None
        hit = None
        if self.hit_factory is not None:
            try:
                hit = self.hit_factory(frame)
            except Exception:
                hit = None
        return self._training_entry_action(view, hit, now)

    def _training_entry_action(self, view, hit, now):
        """Drive the training-panel entry without acting on transition frames."""
        action = entry_action(view, hit, level=self.level)
        label = action.label if action is not None else None

        # Once the card has been clicked, the menu closes, the screen loads
        # and the player lands in the open world.  That arrival still shows
        # the HUD hit used to open F2, so it must wait for the hotel prompt
        # instead of toggling the training panel again.
        if (self._training_card_at is not None
                and self._training_enter_at is None
                and label != "打开希尔伯特旅馆"):
            # Still seeing the card page falls through to the bounded click
            # retry below.  Any other recognized follow-up (entrance prompt,
            # lobby, registration or a stop rule) means the entry menu has
            # handed over and must not be hidden behind the arrival wait.
            if label not in (
                None,
                "打开待办事项",
                "选择希尔伯特旅馆页签",
            ):
                return action
            if now - self._training_card_at < TRAINING_CARD_TIMEOUT_SECONDS:
                self._known_wait = True
                return None
            return HotelAction(
                "stop",
                "打开希尔伯特旅馆后未到达旅馆入口，已停止（未发送猜测输入）。",
            )

        if label == "打开待办事项" and self._training_panel_at is not None:
            elapsed = now - self._training_panel_at
            if elapsed < TRAINING_PANEL_RETRY_SECONDS:
                self._known_wait = True
                return None
            if self._training_panel_presses >= MAX_TRAINING_PANEL_PRESSES:
                return HotelAction(
                    "stop",
                    "打开待办事项后页面未切换，已停止（未继续重复按键）。",
                )
            return action

        if label == "选择希尔伯特旅馆页签" and self._training_tab_at is not None:
            elapsed = now - self._training_tab_at
            if elapsed < TRAINING_TAB_RETRY_SECONDS:
                self._known_wait = True
                return None
            if self._training_tab_clicks >= MAX_TRAINING_TAB_CLICKS:
                return HotelAction(
                    "stop",
                    "点击希尔伯特旅馆页签后页面未切换，已停止（未继续重复点击）。",
                )
            return action

        if label == "打开希尔伯特旅馆" and self._training_card_at is not None:
            elapsed = now - self._training_card_at
            if elapsed < TRAINING_CARD_RETRY_SECONDS:
                self._known_wait = True
                return None
            if self._training_card_clicks >= MAX_TRAINING_CARD_CLICKS:
                return HotelAction(
                    "stop",
                    "点击希尔伯特旅馆卡片后页面未切换，已停止（未继续重复点击）。",
                )
            return action

        if label == "进入希尔伯特旅馆" and self._training_enter_at is not None:
            elapsed = now - self._training_enter_at
            if elapsed < TRAINING_ENTER_RETRY_SECONDS:
                self._known_wait = True
                return None
            if self._training_enter_presses >= MAX_TRAINING_ENTER_PRESSES:
                return HotelAction(
                    "stop",
                    "进入希尔伯特旅馆后页面未切换，已停止（未继续重复按键）。",
                )
            return action

        if action is None:
            if self._training_panel_at is not None and self._training_tab_at is None:
                if now - self._training_panel_at < TRAINING_PANEL_TIMEOUT_SECONDS:
                    self._known_wait = True
                    return None
                return HotelAction(
                    "stop",
                    "打开待办事项后未识别到待办事项页面，已停止（未发送猜测输入）。",
                )
            if self._training_tab_at is not None and self._training_card_at is None:
                if now - self._training_tab_at < TRAINING_TAB_TIMEOUT_SECONDS:
                    self._known_wait = True
                    return None
                return HotelAction(
                    "stop",
                    "切换到希尔伯特旅馆页签后未识别到旅馆页面，已停止（未发送猜测输入）。",
                )
            if self._training_enter_at is not None:
                if now - self._training_enter_at < TRAINING_ENTER_TIMEOUT_SECONDS:
                    self._known_wait = True
                    return None
                return HotelAction(
                    "stop",
                    "进入希尔伯特旅馆后未识别到旅馆大厅，已停止（未发送猜测输入）。",
                )
        return action

    def _bonus_failure_message(self) -> str:
        if self.reward == "single":
            return "住宿激励：点击单倍领取后仍未关闭，已停止（请确认精力充足）。"
        if self.reward == "double":
            return "住宿激励：点击双倍领取后仍未关闭，已停止（请确认精力充足）。"
        return "住宿激励：点击放弃后仍未关闭，已停止（未消耗精力）。"

    def run(self) -> HotelResult:
        self._log("开始识别旅馆流程")
        while True:
            self.guard()
            frame = self.session.screen()
            view = self.reader(frame)
            if getattr(self, "_debug_grab", False):
                self._debug_grab = False
                self.session.save(frame, "after_turn")
            if (
                self._exit_clicked_at is not None
                and not self._retry_pending
                and not self._recovery_active
                and vision.returned_home(view)
            ):
                self._home_frames += 1
                if self._home_frames >= HOME_CONFIRM_FRAMES:
                    progress = (
                        f"{self.last_progress[0]}/{self.last_progress[1]}"
                        if self.last_progress else "未知"
                    )
                    if self.reward == "decline":
                        message = (
                            f"已完成希尔伯特旅馆免费流程并退出（本轮 {progress}）。"
                        )
                    else:
                        reward_name = "单倍" if self.reward == "single" else "双倍"
                        message = (
                            f"已完成希尔伯特旅馆流程并退出（本轮 {progress}，"
                            f"结算奖励：{reward_name}领取）。"
                        )
                    self._info("旅馆完成", message)
                    self._log(message)
                    return HotelResult(True, message, tuple(self.rooms), self.actions)
            else:
                self._home_frames = 0
            stop = special_stop(view)
            if stop:
                return self._stop(stop, frame)
            action = self._next_action(view, frame)
            if action is None:
                if self._known_wait:
                    self._unstable = 0
                    self._unknown = 0
                    self.session.sleep(ACTION_POLL_SECONDS)
                    continue
                self._unstable = 0
                self._unknown += 1
                if self._unknown >= UNKNOWN_FRAME_LIMIT:
                    return self._stop("未识别到可执行的旅馆操作，已停止（未发送猜测输入）。", frame)
                self.session.sleep(ACTION_POLL_SECONDS)
                continue
            self._unknown = 0
            if action.kind == "stop":
                return self._stop(action.label, frame)
            if action.kind in (
                "walk", "walk_final", "walk_fifth", "walk_hourglass",
                "walk_back", "walk_bypass",
            ):
                if not _same_action(self._pending, action):
                    self._pending = action
                    self._unstable += 1
                    if self._unstable >= UNSTABLE_FRAME_LIMIT:
                        return self._stop("连续多帧未确认同一旅馆操作，已停止（未发送猜测输入）。", frame)
                    self.session.sleep(ACTION_POLL_SECONDS)
                    continue
                self._unstable = 0
                if action.kind == "walk_bypass":
                    self._supply_bypass_walks += 1
                result = self._perform_walk(
                    final=action.kind == "walk_final",
                    fifth=action.kind == "walk_fifth",
                    hourglass=action.kind == "walk_hourglass",
                    back=action.kind == "walk_back",
                    back_key=action.key,
                    bypass=action.kind == "walk_bypass",
                )
                if result is not None:
                    return result
                continue
            if action.kind != "turn":
                if not _same_action(self._pending, action):
                    self._pending = action
                    self._unstable += 1
                    if self._unstable >= UNSTABLE_FRAME_LIMIT:
                        return self._stop("连续多帧未确认同一旅馆操作，已停止（未发送猜测输入）。", frame)
                    self.session.sleep(ACTION_POLL_SECONDS)
                    continue
                self._unstable = 0
            # A registration click is the commitment boundary.  Record its
            # target before the click so a duplicate frame cannot click again.
            if action.label.startswith("登记入住"):
                self.expected_tier = action.tier
                self._tier_missing_since = None
                self._tier_verified = True
                self.register_sent = True
            elif action.label.startswith("选择难度"):
                self.expected_tier = action.tier
                self._tier_missing_since = None
                self._tier_verified = False
            elif action.label == "返回旅馆大厅":
                self._level_back_at = self.clock()
            if action.kind != "turn" and self.actions >= MAX_ACTIONS:
                return self._stop("旅馆操作次数达到上限，已停止。", frame)
            result = self._execute(action)
            if result is not None:
                return result
