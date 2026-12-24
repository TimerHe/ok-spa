"""Hilbert Hotel automation: enter, register, clear rooms, and settle."""
from __future__ import annotations

from ok import Logger

from src.activity_nav import make_hit
from src.diagnostic_log import record_diagnostic
from src.hotel.adapter import HotelSession
from src.hotel.engine import HotelEngine
from src.hotel.vision import HOTEL_LEVELS
from src.task_control import is_task_cancel
from src.task_icons import task_icon
from src.tasks.foreground import ForegroundGuard
from src.tasks.MyBaseTask import MyBaseTask

logger = Logger.get_logger(__name__)

_DIFFICULTY_MODES = {
    "Follow Current": "current",
    "Lowest": "lowest",
    "Highest": "highest",
    "One Below Highest": "highest_minus_1",
    "Difficulty I": "I",
    "Difficulty II": "II",
    "Difficulty III": "III",
    "Difficulty IV": "IV",
    "Difficulty V": "V",
}
_LEVEL_MODES = {
    "Current Level": "",
    "Glory Years": HOTEL_LEVELS[0],
    "Whispers and Secrets": HOTEL_LEVELS[1],
    "Modern Times": HOTEL_LEVELS[2],
}
_TEAM_MODES = {
    "First Available": 0,
    "Recommended 1": 1,
    "Recommended 2": 2,
    "Recommended 3": 3,
    "Manual": 4,
}
_REWARD_MODES = {
    "Double (x120)": "double",
    "Single (x60)": "single",
    "Decline (Free)": "decline",
}


class AutoHotelTask(ForegroundGuard, MyBaseTask):
    """One foreground-only Hilbert Hotel run."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.icon = task_icon("hotel")
        self.name = "Hilbert Hotel"
        self.description = (
            "Automates the Hilbert Hotel run (Simplified Chinese UI, "
            "16:9 at 1920x1080 reference): from the open-world HUD open 待办事项 "
            "with F2, switch to the 希尔伯特旅馆 tab, wait for the 每周积分 "
            "summary, click the hotel card, then press F at the entrance. It can "
            "also start from an already-open 待办事项 page, the entrance prompt, "
            "lobby, or registration page. Choose the requested difficulty, register, find "
            "battle doors, walk through rooms, fight simplified battles, confirm "
            "the middle post-battle card, choose the configured final lodging reward "
            "(Double x120 by default, Single x60, or Decline for free), close reward "
            "popups, and exit from the settlement summary. When Resume "
            "Current Run is enabled, starting inside a room or fight reads the "
            "current level, difficulty and progress from the top-left HUD and "
            "continues that run instead of registering again. Stops and saves a "
            "screenshot on unclear difficulty or progress, untrusted pages, "
            "combat failure, lost focus, or timeout. It never buys items or "
            "stamina, and never retries a failed battle."
        )
        self.default_config.update({
            "Difficulty": "Lowest",
            "Tier Offset": 1,
            "Level": "Current Level",
            "Team": "First Available",
            "Final Reward": "Double (x120)",
            "Resume Current Run": True,
        })
        self.config_description.update({
            "Difficulty": (
                "Requested difficulty tier: Follow Current keeps the tier selected "
                "on the registration page; Lowest = first unlocked tier; Highest = "
                "highest unlocked tier; One Below Highest = highest unlocked tier "
                "minus Tier Offset; Difficulty I to Difficulty V requests that fixed tier."
            ),
            "Tier Offset": (
                "How many tiers below the highest unlocked tier to choose when "
                "Difficulty is One Below Highest (1-4). Ignored for other modes."
            ),
            "Level": (
                "Hotel level to enter: Current Level uses whichever level the lobby "
                "opens; Glory Years, Whispers and Secrets, and Modern Times select "
                "that level instead. Switching levels returns to the lobby first; "
                "the task stops if the level cannot be confirmed."
            ),
            "Team": (
                "Recommended team to use when the party is empty: First Available "
                "applies the first enabled suggestion; Recommended 1-3 choose the "
                "Nth enabled row; Manual stops and asks you to set the party yourself. "
                "Existing party members are never replaced."
            ),
            "Final Reward": (
                "Final lodging reward to claim after clearing the last room: "
                "Double (x120) claims the double reward for 120 stamina, "
                "Single (x60) claims the single reward for 60 stamina, and "
                "Decline (Free) declines and spends no stamina. The task never "
                "buys stamina."
            ),
            "Resume Current Run": (
                "When enabled and the task starts inside an active room or battle, "
                "read the current level, difficulty and room progress from the "
                "top-left HUD and continue that run. The observed level and "
                "difficulty take priority over the Level and Difficulty settings "
                "for that in-progress run; new runs still use those settings."
            ),
        })
        self.config_type.update({
            "Difficulty": {
                "options": list(_DIFFICULTY_MODES),
            },
            "Level": {
                "options": list(_LEVEL_MODES),
            },
            "Team": {
                "options": list(_TEAM_MODES),
            },
            "Final Reward": {
                "options": list(_REWARD_MODES),
            },
        })

    def validate_config(self, key, value):
        if key == "Difficulty":
            if value not in _DIFFICULTY_MODES:
                return (
                    "Difficulty must be Lowest, Highest, One Below Highest, "
                    "Follow Current, or Difficulty I to Difficulty V."
                )
        elif key == "Tier Offset":
            if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 4:
                return "Tier Offset must be an integer from 1 to 4."
        elif key == "Level":
            if value not in _LEVEL_MODES:
                return (
                    "Level must be Current Level, Glory Years, "
                    "Whispers and Secrets, or Modern Times."
                )
        elif key == "Team":
            if value not in _TEAM_MODES:
                return (
                    "Team must be First Available, Recommended 1, "
                    "Recommended 2, Recommended 3, or Manual."
                )
        elif key == "Final Reward":
            if value not in _REWARD_MODES:
                return (
                    "Final Reward must be Double (x120), Single (x60), "
                    "or Decline (Free)."
                )
        elif key == "Resume Current Run":
            if not isinstance(value, bool):
                return "Resume Current Run must be true or false."
        return None

    def run(self):
        difficulty = self.config.get("Difficulty", "Lowest")
        offset = self.config.get("Tier Offset", 1)
        level_choice = self.config.get("Level", "Current Level")
        team_choice = self.config.get("Team", "First Available")
        reward_choice = self.config.get("Final Reward", "Double (x120)")
        resume = self.config.get("Resume Current Run", True)
        error = None
        for key, value in (
            ("Difficulty", difficulty),
            ("Tier Offset", offset),
            ("Level", level_choice),
            ("Team", team_choice),
            ("Final Reward", reward_choice),
            ("Resume Current Run", resume),
        ):
            error = self.validate_config(key, value)
            if error is not None:
                break
        if error:
            self.info_set("Task Result", error)
            self.log_warning(error, notify=True)
            record_diagnostic(self, "task_outcome", outcome="invalid_config", result=False, error=error)
            self.capture_failure(error, code="invalid_config")
            return False
        mode = _DIFFICULTY_MODES[difficulty]
        level = _LEVEL_MODES[level_choice]
        team = _TEAM_MODES[team_choice]
        reward = _REWARD_MODES[reward_choice]
        session = HotelSession(self)
        try:
            result = HotelEngine(
                session, mode=mode, offset=offset, level=level, team=team,
                hit_factory=make_hit, resume=resume, reward=reward,
            ).run()
        except Exception as exc:
            if is_task_cancel(exc):
                raise
            logger.exception(exc)
            message = (
                f"Hilbert Hotel stopped after {type(exc).__name__}; "
                "check the game screen before retrying."
            )
            self.info_set("Task Result", message)
            self.log_warning(message, notify=True)
            record_diagnostic(
                self, "task_outcome", outcome="unexpected_error", result=False,
                mode=mode, offset=offset, level=level, team=team,
                resume=resume, reward=reward,
                error_type=type(exc).__name__, error=str(exc),
            )
            self.capture_failure(
                message, code="unexpected_error", error=f"{type(exc).__name__}: {exc}"
            )
            return False
        finally:
            close_session = getattr(session, "close", None)
            if callable(close_session):
                close_session()
        message = result.message
        self.record_income("rooms", len(result.rooms))
        self.info_set("Task Result", message)
        if result.ok:
            self.log_info(message, notify=True)
            record_diagnostic(
                self, "task_outcome", outcome="finished", result=True,
                mode=mode, offset=offset, level=level, team=team,
                resume=resume, reward=reward,
                rooms=list(result.rooms), actions=result.actions,
            )
        else:
            self.log_warning(message, notify=True)
            record_diagnostic(
                self, "task_outcome", outcome="stopped", result=False,
                mode=mode, offset=offset, level=level, team=team,
                resume=resume, reward=reward,
                rooms=list(result.rooms), actions=result.actions,
            )
            self.capture_failure(message, code="hotel_stopped")
        return result.ok

    def run_scope(self):
        """Statistics group by the difficulty this run is registered at."""

        difficulty = self.config.get("Difficulty", "Lowest")
        return _DIFFICULTY_MODES.get(difficulty, str(difficulty))

    def run_mode(self):
        return self.run_scope()
