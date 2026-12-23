"""Redvine card-game automation, ported from silverpalace-auto (MIT)."""
from __future__ import annotations

from ok import Logger
from ok.util.config import read_json_file

from src.claim_budget import ClaimBudget, valid_limit
from src.activity_nav import NavigationError, ensure_ready
from src.cardgame.adapter import CardSession
from src.cardgame.runner import CardGameExit, CardGameRunner
from src.diagnostic_log import record_diagnostic
from src.tasks.MyBaseTask import MyBaseTask
from src.task_icons import task_icon
from src.tasks.foreground import ForegroundGuard
from src.task_control import is_task_cancel

logger = Logger.get_logger(__name__)

_CARD_CONFIG_VERSION = "_cardgame_config_version"
_CARD_LEGACY_DEFAULTS = {"Claim Rewards": False, "Reward Claim Limit": 0}
_CARD_LEGACY_NOTICE = (
    "Card Game update: your existing reward settings were kept unchanged. "
    "New installs enable automatic claiming: each claim costs 5 travel passes, "
    "up to 99 claims per run. To adopt the new default, enable Claim Rewards "
    "and set a positive Reward Claim Limit."
)


class AutoCardGameTask(ForegroundGuard, MyBaseTask):
    """Play/advance the Redvine card campaign with optional in-game rewards."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Opt in to the framework's opt-in Windows Task Scheduler integration.
        self.support_schedule_task = True
        self.icon = task_icon("cardgame")
        self.name = "Redvine Card Game"
        self.description = (
            "Automatically plays the Redvine card campaign: recognises your own hand, "
            "chooses plays and discards, shops, retries losses and advances characters "
            "and difficulties until all are cleared. Foreground only; Simplified Chinese "
            "UI with a 16:9 game client. Automatic claiming is enabled by default; each "
            "claim costs 5 travel passes. Stamina or travel-pass refill/supplement prompts are always "
            "cancelled and stop the task; never selects End of Redvine."
        )
        self.default_config.update({
            "Reward Claim Limit": 99,
            "Claim Rewards": True,
            _CARD_CONFIG_VERSION: 1,
            "_first_run_alert": "",
            "Use E_s Strategy": False,
            "Allow Selling Knowers": False,
            "Kurati Flush Strategy": False,
            "Stop After One Character": False,
        })
        self.config_description.update({
            "Reward Claim Limit": "Maximum confirmed claims per run (0–99). Zero disables claims; the default is 99. Every claim costs 5 travel passes and uncertain claims remain pending for review.",
            "Claim Rewards": (
                "After a win, click 结算 → 继续 → 领取奖励 instead of 跳过. Each claim costs "
                "5 travel passes. Enabled by default with a 99-claim limit. If stamina is "
                "known to be below 5 or cannot be verified, no claim is made. Any stamina "
                "or travel-pass refill/supplement prompt, or purchase prompt, is always cancelled."
            ),
            "Use E_s Strategy": (
                "Opt in to the upstream E_s turn planner: paired rollouts over the full hand, "
                "higher shopping targets and optional knower selling. Off by default. Its shop "
                "rules apply only on rounds 1–13 of the 14-round model; round 14 uses classic shop rules."
            ),
            "Allow Selling Knowers": (
                "Only with Use E_s Strategy: let the shop sell a verified, non-core, non-fated "
                "knower when that funds a better offer. Every sale rechecks the popup name, "
                "description and refund, and stops on an unconfirmed balance or knower count. "
                "Disabled by default."
            ),
            "Kurati Flush Strategy": (
                "Only on Kurati's moon/feather deck: prefer same-family flush planning. "
                "Ignored on other characters; disabled by default."
            ),
            "Stop After One Character": (
                "When the current character reaches 3/3, report success and stop instead "
                "of advancing to the next character. Disabled by default."
            ),
        })

    def validate_config(self, key, value):
        if key == "Reward Claim Limit" and not valid_limit(value):
            return "Reward Claim Limit must be an integer from 0 to 99."
        if key == "Claim Rewards" and not isinstance(value, bool):
            return "Claim Rewards must be true or false."
        if key in (
            "Use E_s Strategy",
            "Allow Selling Knowers",
            "Kurati Flush Strategy",
            "Stop After One Character",
        ) and not isinstance(value, bool):
            return {
                "Use E_s Strategy": "Use E_s Strategy must be true or false.",
                "Allow Selling Knowers": "Allow Selling Knowers must be true or false.",
                "Kurati Flush Strategy": "Kurati Flush Strategy must be true or false.",
                "Stop After One Character": "Stop After One Character must be true or false.",
            }[key]
        return None

    def load_config(self):
        """Keep saved pre-1.0.21 settings; new installs get the Silver GUI defaults.

        Config() normally fills a missing key from the new default. For an old
        file that would silently turn claiming on (or raise its limit), so the
        legacy defaults are restored before the file is first saved.
        """
        from ok import BaseTask

        raw = read_json_file(f"configs/{self.__class__.__name__}.json")
        legacy = isinstance(raw, dict) and raw.get(_CARD_CONFIG_VERSION) != 1
        BaseTask.load_config(self)
        if not legacy:
            return
        for key, old_default in _CARD_LEGACY_DEFAULTS.items():
            value = raw.get(key, old_default)
            valid_type = type(value) is type(old_default)
            valid = (valid_limit(value) if key == "Reward Claim Limit" else valid_type)
            if not valid_type or not valid:
                value = old_default
            if self.config.get(key) != value:
                self.config[key] = value
        self.first_run_alert = _CARD_LEGACY_NOTICE

    def run(self):
        limit = self.config.get("Reward Claim Limit", 0)
        if not valid_limit(limit):
            self.info_set("Task Result", "Reward Claim Limit must be an integer from 0 to 99.")
            return False
        rewards = self.config.get("Claim Rewards") is True and limit > 0
        session = CardSession(self)
        budget = None
        try:
            budget = ClaimBudget(self.name, limit if rewards else 0, CardGameExit,
                                 group="red_vine")
            budget.preflight()
            ensure_ready("vine", session)
            options = {}
            for key, argument in (
                ("Use E_s Strategy", "experimental_strategy"),
                ("Allow Selling Knowers", "allow_sell"),
                ("Kurati Flush Strategy", "prefer_flush"),
                ("Stop After One Character", "stop_after_one"),
            ):
                if self.config.get(key) is True:
                    options[argument] = True
            runner = CardGameRunner(session, rewards=rewards, mode="campaign", **options)
            runner.claim_budget = budget
            status = runner.run()
            budget.check_complete()
        except NavigationError as exc:
            message = budget.with_pending(str(exc)) if budget is not None else str(exc)
            self.info_set("Task Result", message)
            self.log_warning(message, notify=True)
            record_diagnostic(
                self, "task_outcome", outcome="navigation_failed", result=False, error=message,
            )
            self.capture_failure(message, code="navigation_failed")
            return False
        except CardGameExit as exc:
            message = budget.with_pending(str(exc)) if budget is not None else str(exc)
            self.info_set("Task Result", message)
            self.log_warning(message, notify=True)
            record_diagnostic(
                self, "task_outcome", outcome="card_game_exit", result=False, error=message,
            )
            self.capture_failure(message, code="card_game_exit")
            return False
        except SystemExit as exc:
            # recog.templates() uses SystemExit for missing/unreadable card files.
            message = str(exc) or "Card Game template files are missing or unusable."
            if budget is not None:
                message = budget.with_pending(message)
            self.info_set("Task Result", message)
            self.log_warning(message, notify=True)
            record_diagnostic(
                self, "task_outcome", outcome="missing_templates", result=False, error=message,
            )
            self.capture_failure(message, code="missing_templates")
            return False
        except Exception as exc:
            if is_task_cancel(exc):
                raise
            logger.exception(exc)
            message = (
                f"Card Game stopped after an unexpected {type(exc).__name__}; "
                "check the game screen before retrying."
            )
            if budget is not None:
                message = budget.with_pending(message)
            self.info_set("Task Result", message)
            self.log_warning(message, notify=True)
            record_diagnostic(
                self, "task_outcome", outcome="unexpected_error", result=False,
                error_type=type(exc).__name__, error=str(exc),
            )
            self.capture_failure(
                message, code="unexpected_error", error=f"{type(exc).__name__}: {exc}"
            )
            return False
        finally:
            # Claims confirmed before a failure or a stop still count, so the
            # statistics row keeps what the run really spent.
            if budget is not None:
                self.record_settled(budget.confirmed, "activity_reward")
                self.record_consumption("travel_pass", 5 * budget.confirmed)
        if status == "all_cleared":
            message = "Card Game campaign finished: all characters are cleared."
        elif status == "character_cleared":
            message = "Card Game run finished: the current character is cleared."
        else:
            message = f"Card Game run finished ({status})."
        if budget.limit:
            message += f"  Verified claims: {budget.confirmed}/{budget.limit}."
        self.info_set("Task Result", message)
        self.log_info(message, notify=True)
        record_diagnostic(
            self, "task_outcome", outcome=str(status), result=True, rewards=rewards,
        )
        return True

    def run_scope(self):
        """Statistics group the card campaign as one scope."""

        return "campaign"

    def run_mode(self):
        return "campaign"
