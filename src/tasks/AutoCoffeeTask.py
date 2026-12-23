"""Coffee Workshop automation (ported from silverpalace-auto's coffee.py)."""
from __future__ import annotations

import uuid

from ok import Logger

from src.claim_budget import ClaimBudget, valid_limit
from src.activity_nav import NavigationError, ensure_ready
from src.coffee.adapter import CoffeeSession
from src.coffee.engine import CoffeeEngine, CoffeeExit
from src.diagnostic_log import record_diagnostic
from src.tasks.MyBaseTask import MyBaseTask
from src.task_icons import task_icon
from src.tasks.foreground import ForegroundGuard
from src.task_control import is_task_cancel

logger = Logger.get_logger(__name__)


class AutoCoffeeTask(ForegroundGuard, MyBaseTask):
    """One foreground-only Coffee Workshop session in the selected mode."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Opt in to the framework's opt-in Windows Task Scheduler integration.
        self.support_schedule_task = True
        self.icon = task_icon("coffee")
        self.name = "Coffee Workshop"
        self.description = (
            "Automatically serves customers in Coffee Workshop (Simplified Chinese UI, "
            "16:9 at 1920x1080 reference). Daily finishes every unstarred Daily Service "
            "level; Fast repeats the quick Daily clear; Peak repeats the full Peak "
            "Service shift. Never buys or refills stamina: an insufficient-stamina "
            "prompt is cancelled and the task stops."
        )
        self.default_config.update({
            "Reward Claim Limit": 0,
            "Mode": "Daily",
        })
        self.config_description.update({
            "Reward Claim Limit": "Maximum claims per run (0–99). Zero disables claims. Review uncertain claims in task settings.",
            "Mode": "Coffee Workshop mode: Daily = finish unstarred Daily Service levels; "
                    "Fast = quick clear of Daily Service; Peak = complete Peak Service shifts.",
        })
        self.config_type.update({
            "Mode": {
                "options": ["Daily", "Fast", "Peak"],
            },
        })

    def validate_config(self, key, value):
        if key == "Reward Claim Limit" and not valid_limit(value):
            return "Reward Claim Limit must be an integer from 0 to 99."
        if key == "Mode":
            if value not in ("Daily", "Fast", "Peak"):
                return "Mode must be Daily, Fast, or Peak."
        return None

    def run(self):
        limit = self.config.get("Reward Claim Limit", 0)
        if not valid_limit(limit):
            self.info_set("Task Result", "Reward Claim Limit must be an integer from 0 to 99.")
            return False
        mode = self.config.get("Mode", "Daily")
        error = self.validate_config("Mode", mode)
        if error:
            self.info_set("Task Result", error)
            self.log_warning(error, notify=True)
            record_diagnostic(self, "task_outcome", outcome="invalid_config", result=False, error=error)
            self.capture_failure(error, code="invalid_config")
            return False
        session = CoffeeSession(self)
        budget = None
        try:
            budget = ClaimBudget(
                self.name, limit, CoffeeExit, group="coffee",
                detail={"source": "coffee_manual", "run_id": uuid.uuid4().hex},
            )
            budget.preflight()
            ensure_ready("coffee", session)
            engine = CoffeeEngine(session)
            engine.claim_budget = budget
            engine.run(mode)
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
        except CoffeeExit as exc:
            message = budget.with_pending(str(exc)) if budget is not None else str(exc)
            self.info_set("Task Result", message)
            self.log_warning(message, notify=True)
            record_diagnostic(
                self, "task_outcome", outcome="coffee_exit", result=False, error=message,
            )
            self.capture_failure(message, code="coffee_exit")
            return False
        except Exception as exc:
            if is_task_cancel(exc):
                raise
            logger.exception(exc)
            message = (f"Coffee Workshop stopped after {type(exc).__name__}; "
                       "check the game screen before retrying.")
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
            close_session = getattr(session, "close", None)
            if callable(close_session):
                close_session()
            # Claims confirmed before a failure or a stop still count.
            if budget is not None:
                self.record_settled(budget.confirmed, "activity_reward")
        message = "Coffee Workshop run finished."
        if budget.limit:
            message += f"  Verified claims: {budget.confirmed}/{budget.limit}."
        self.info_set("Task Result", message)
        self.log_info(message, notify=True)
        record_diagnostic(self, "task_outcome", outcome="finished", result=True, mode=mode)
        return True

    def run_scope(self):
        """Statistics group by the workshop mode this run targets."""

        return str(self.config.get("Mode", "Daily") or "")

    def run_mode(self):
        return self.run_scope()
