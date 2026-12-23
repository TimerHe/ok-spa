"""Standalone, opt-in Auto Training task.

The two-level picker chooses a category and a dungeon.  The task
then opens the game's training list itself, selects that category tab and
card, travels to the entrance, takes the highest unlocked difficulty, fights,
and claims the planned single or doubled reward.  Weekly 重案回顾 dungeons
enter through the party page with the current team, always claim the single
60-stamina reward and stop when this week's reward count is used up.
暂未选择 is the default and refuses to run.  It never buys stamina or changes
the team.
"""
from datetime import datetime
from pathlib import Path
import time
import uuid

from src.event_log import record_event
from src.diagnostic_log import record_diagnostic
from src.daily import ModuleResult, build_report, report_filename, write_report
from src.task_control import task_is_disabled
from src.task_failure_diagnostics import _recently_captured_by_task
from src.training import training_report_text
from src import training_options, training_queue
from src.tasks.AutoDailyTask import AutoDailyTask


TRAINING_REPORTS_DIR = Path("reports") / "training"


class AutoTrainingTask(AutoDailyTask):
    """Select and clear the chosen training dungeon with a verified receipt."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # AutoDailyTask hides itself because the dedicated Daily Tasks page is
        # its visible entry. This standalone task is the manual Auto Training
        # entry and must remain visible in the task list.
        self.visible = True
        self.name = "Auto Training"
        self.description = (
            "Automatically select and clear a training dungeon and claim its rewards. Pick a "
            "category under Training Dungeon Category and then a dungeon in the second-level "
            "list; 暂未选择 is the default and does not run. The task opens 待办事项 → 漫游 → "
            "历练, selects the matching category tab and dungeon card, travels to the entrance, "
            "chooses the highest unlocked difficulty, fights and claims the planned reward. "
            "Weekly 重案回顾 dungeons are supported as well: they enter through the party page "
            "with the current team, always claim the single 60-stamina reward and stop when "
            "this week's reward count is used up. Choose a fixed number of completed battles, "
            "or keep running while you have enough stamina for the next battle; a doubled "
            "claim still counts as one run. Optionally enable Training Queue "
            "to run up to eight category/dungeon/run-count entries in order under the same "
            "stamina budget and reserve. Each charge and receipt is "
            "verified before continuing. "
            "It never buys stamina or changes your team. "
            "Uses the default foreground mouse/keyboard, or the experimental "
            "CursorSyncBackground backend for background clicks. Simplified "
            "Chinese UI and 16:9 only."
        )
        keys = (*training_options.SELECTION_KEYS, "Training Mode", "Training Runs",
                "Training Claim Multiplier", training_options.TRAINING_RESERVED_STAMINA,
                "Training Combat Timeout (s)", *training_queue.QUEUE_KEYS)
        # The standalone task should not show the daily switches or City Estate
        # options inherited from its runner helper parent.
        self.default_config = {key: self.default_config[key] for key in keys}
        self.config_description = {key: self.config_description[key] for key in keys}
        # AutoDailyTask hides embedded training controls in favor of this
        # standalone task. Re-expose the training-only schema here without
        # changing the shared parent instance's validation metadata.
        inherited_types = self.config_type
        self.config_type = {}
        for key in (*training_options.SELECTION_KEYS, "Training Mode",
                    "Training Claim Multiplier", *training_queue.QUEUE_KEYS):
            entry = dict(inherited_types[key])
            entry.pop("hidden", None)
            self.config_type[key] = entry

    def _reports_dir(self):
        return TRAINING_REPORTS_DIR

    def run(self):
        started_at = datetime.now().astimezone()
        started_clock = time.monotonic()
        try:
            report, outcome = self._run_training()
            if outcome is None:
                if report is not None and report.outcome == "skipped":
                    # Nothing was spent: every indirect dungeon was closed
                    # safely with the Back key before any battle or claim input.
                    outcome = ModuleResult(
                        module="auto_training", status="not_applicable", success=False,
                        outcome="skipped", returned_home=True,
                        report=training_report_text(report),
                    )
                else:
                    # A task opened on the wrong page is a non-success, not an
                    # exception and not a successful claim.
                    outcome = ModuleResult(
                        module="auto_training", status="failed", success=False,
                        outcome="not_applicable", returned_home=True,
                        report=training_report_text(report),
                    )
        except Exception as error:
            report = None
            outcome = ModuleResult(
                module="auto_training", status="failed", success=False, outcome="error",
                report=(f"Auto Training stopped after {type(error).__name__}. "
                        "No retry was made."),
            )
        text = outcome.report or (training_report_text(report) if report is not None else "")
        confirmed = getattr(report, "confirmed_runs", None)
        if isinstance(confirmed, int) and confirmed > 0:
            self.record_settled(confirmed, "training_reward")
        points = getattr(report, "confirmed_points", None)
        if isinstance(points, int) and points > 0:
            self.record_consumption("energy", points)
        finished_at = datetime.now().astimezone()
        payload = build_report(
            run_id=uuid.uuid4().hex[:8], started_at=started_at, finished_at=finished_at,
            duration_seconds=time.monotonic() - started_clock, results=[outcome],
            message=f"Auto Training · {outcome.status}\n{text}",
            task_name="AutoTrainingTask",
        )
        success = bool(payload["success"])
        message = payload["message"]
        if (not success and outcome.status in ("failed", "partial", "blocked")
                and not task_is_disabled(self)
                and _recently_captured_by_task(self) is None):
            self.capture_failure(
                text or message,
                code=f"training_{outcome.outcome or outcome.status}",
                error=text or message,
                details={
                    "status": outcome.status,
                    "outcome": outcome.outcome,
                    "report": outcome.report,
                },
            )
        self.info_set("Task Result", message)
        if success:
            self.log_info(message, notify=True)
        else:
            self.log_warning(message, notify=True)
        record_event(type(self).__name__, f"training_{payload['status']}")
        record_diagnostic(self, "task_outcome", outcome=outcome.outcome, result=success)
        try:
            target = self._reports_dir() / report_filename(started_at, payload["run_id"])
            payload["report_file"] = str(target)
            write_report(payload, self._reports_dir(), filename=target.name)
        except (OSError, ValueError):
            self.log_warning("Auto Training report was not saved.", notify=False)
        return success

    def run_scope(self):
        """Statistics group by dungeon, e.g. ``Categories/Dungeon``."""

        category = str(self.config.get(training_options.TRAINING_DUNGEON_CATEGORY, "") or "")
        if not category or category == training_options.NOT_SELECTED:
            return ""
        dungeon = str(self.config.get(category, "") or "")
        if not dungeon or dungeon == training_options.NOT_SELECTED:
            return category
        return f"{category}/{dungeon}"

    def run_mode(self):
        return str(self.config.get("Training Mode", "") or "")
