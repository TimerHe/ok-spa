"""One-click daily routine with individually ordered, independently verified steps.

The dedicated Daily Tasks page exposes each step's switch and a reorderable
plan. The task's original settings and run options stay unchanged. City Estate,
reward pages, extra pages and the optional training module each verify their
own claim receipt. Adjacent steps handled by the same runner are sent in the
chosen order. A failed step does not end the run: later independent steps are
still attempted; each step's result stays beside its Daily Tasks row with a
compact marker and hover reason, and the final message lists them as well.
Nothing is persisted between runs, so an unconfirmed claim never locks a later run.
"""
from datetime import datetime
from pathlib import Path
import time
import uuid

from ok import Logger
from ok.task.exceptions import TaskDisabledException

from src.daily import ModuleResult, build_report, report_filename, write_report
from src.coffee.workshop import (
    COFFEE_ACTION_POINT_COST, COFFEE_RESERVED_DEFAULT, COFFEE_RESERVED_KEY,
    COFFEE_RESERVED_MAX, COFFEE_RESERVED_MIN, CoffeeWorkshopRunner,
)
from src.daily_extras import DailyExtrasRunner
from src.daily_plan import (
    DAILY_STEPS, DEFAULT_PLAN_ORDER, GROUP_BY_ID, LEGACY_MASTER_KEY, ORDER_KEY,
    PROGRESS_CURRENT_KEY, PROGRESS_DONE_KEY, PROGRESS_TOTAL_KEY,
    STEP_BY_ID, STEP_CONFIG_KEYS, VERSION_KEY, enabled_steps, execution_groups,
    migrate_plan, step_reason_key, step_state_key, upgrade_order, validate_order,
)
from src.daily_rewards import DailyRewardsRunner, TaskRewardsSession, confirm_world, report_text
from src.diagnostic_log import record_diagnostic
from src.event_log import record_event
from src.game_close import (
    CLOSE_AFTER_DAILY_KEY, FORCE_CLOSE_AFTER_TIMEOUT_KEY, close_game_after_daily, close_message,
)
from src import gift_plan, training_options, training_queue
from src.training import TrainingReport, TrainingRunner, training_report_text
from src.task_icons import task_icon
from src.task_control import is_task_cancel, task_is_disabled
from src.task_failure_diagnostics import _recently_captured_by_task
from src.tasks.AutoEstateTask import AutoEstateTask

logger = Logger.get_logger(__name__)

DAILY_REPORTS_DIR = Path("reports") / "daily"


class AutoDailyTask(AutoEstateTask):
    """Run the daily routine from the HUD and finish only after returning home."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Kept registered as the runtime engine behind the dedicated Daily Tasks
        # page, but hidden from the manual task list so there is only one entry.
        self.visible = False
        self.icon = task_icon("daily")
        self.name = "Daily Automation"
        self.description = (
            "One-click daily routine with an independent switch for every step. Turn "
            "steps on or off and drag them into the order you want: City Estate ordinary "
            "income, 城中漫游 rewards, 侦探行令 rewards, 阶段计划 rewards, the merged activity "
            "rewards page, and mailbox claim-all. Activity and mail are opt-in OCR steps; "
            "activity opens with F1 from the world or 城中大事 from the main menu, "
            "then claims only explicit 待领取 rewards. A failed step does not end "
            "the run: later steps still run, and the final message lists which steps "
            "succeeded and which failed. Every claim is checked against its receipt and "
            "never buys levels, passes or bundles. The optional Run Auto Training module "
            "runs a chosen training dungeon before the daily steps. Weekly "
            "重案回顾 dungeons are also supported: they enter through the party page with the "
            "current team and always claim the single 60-stamina reward. Foreground, Simplified "
            "Chinese UI and 16:9 only."
        )
        self.default_config.update({
            step.config_key: step.default_enabled for step in DAILY_STEPS
        })
        self.default_config.update({
            LEGACY_MASTER_KEY: True,
            ORDER_KEY: list(DEFAULT_PLAN_ORDER),
            VERSION_KEY: 0,
            "Coffee Idle Keep": 240,
            COFFEE_RESERVED_KEY: COFFEE_RESERVED_DEFAULT,
            "Coffee Idle Max Rounds": 12,
            "Coffee Idle Max Claims": 12,
        })
        self.default_config.update(training_options.TRAINING_DEFAULTS)
        self.default_config[gift_plan.PLAN_KEY] = gift_plan.defaults()
        self.config_type[gift_plan.PLAN_KEY] = {"hidden": True}
        self.config_description[gift_plan.SWITCH] = "Configure recipients and gift limits in Daily Tasks."
        # Post-daily game shutdown: graceful close is opt-in from the Daily
        # Tasks page; forcing a still-running process after the graceful
        # timeout stays a separate advanced opt-in. Both are never part of the
        # daily plan (_PLAN_KEYS) so plan resets cannot change them.
        self.default_config.update({
            CLOSE_AFTER_DAILY_KEY: False,
            FORCE_CLOSE_AFTER_TIMEOUT_KEY: False,
        })
        training_options.configure(self)
        training_queue.configure(self)
        self.config_description.update({
            "Coffee Idle Keep": "Idle itinerary to keep untouched (0-999). Peak Service cleanup starts only above this value.",
            "Run Coffee Workshop": 'Opt-in step: call the Coffee Workshop quick-clear loop and claim its rewards while action points (空闲行程) allow another 20-point claim and the configured reserve stays untouched. Stops without claiming when the balance is insufficient or cannot be read. Skipped in read-only preview.',
            COFFEE_RESERVED_KEY: 'Action points (空闲行程, 0–300) kept out of the Coffee Workshop step. Each claim spends 20; the step stops when the balance is below 20 or a claim would drop it below this reserve.',
            "Coffee Idle Max Rounds": "Maximum Peak Service rounds for one Daily run (1-99). Every round still requires one confirmed coffee claim and a fresh balance read.",
            "Coffee Idle Max Claims": "Maximum confirmed coffee claims this idle-cleanup step may make in one Daily run (1-99). It is separate from the number of attempted rounds.",
            "Claim Daily Rewards": "Legacy compatibility setting. It is applied only once "
                                   "during migration to carry an old off state into the "
                                   "individual step switches, then ignored. Use the individual "
                                   "step switches on the Daily Tasks page.",
            "Claim Roam Rewards": "Claim free 城中漫游 rewards: completed task rows and "
                                  "red-dotted 20–100 activity tiers. Requires Read Only "
                                  "(No Claim) to be off.",
            "Claim Pass Rewards": "Claim the 侦探行令 纪事 and 行录 rewards only while the red "
                                  "dot is shown. Requires Read Only (No Claim) to be off; "
                                  "never buys levels or unlocks passes.",
            "Claim Stage Plan Rewards": "Claim red-dotted 阶段计划 stage rewards. Requires "
                                        "Read Only (No Claim) to be off.",
            "Claim Activity Rewards": "Opt-in OCR step for the merged 开幕签到 / 十四日推演 "
                                      "page (城中大事). From the world it presses F1; from the "
                                      "main menu it clicks 城中大事. Each explicit 待领取 reward "
                                      "is clicked one at a time and settled only by a receipt "
                                      "or a stable state change. Unknown layouts stop without "
                                      "input.",
            "Claim Mail Rewards": "Opt-in OCR step: use only the single visible 领取全部 / "
                                  "一键领取 button. Single attachments are left alone; never "
                                  "selects, deletes, or reads mail content.",
            "Daily Plan Order": "Ordered list of all daily step ids. Edit in the task's "
                                "dedicated Daily Tasks page.",
            "Daily Plan Version": "Internal version of the migrated daily plan settings.",
            "Run Auto Training": "Opt-in training module, executed before the daily plan. "
                                 "Choose a category under Training Dungeon Category and then "
                                 "a dungeon in the second-level list. 暂未选择 is the default "
                                 "and refuses to run. Never buys stamina or changes the team; "
                                 "weekly 重案回顾 dungeons use the current team and always "
                                 "claim the single 60-stamina reward. The standalone Auto "
                                 "Training task runs the same module without the daily routine.",
            "Training Mode": "Until Stamina Runs Out spends down to the last affordable "
                             "battle. Fixed Number of Runs stops after the specified number "
                             "of battles/claims. A doubled claim is still one run. Weekly "
                             "重案回顾 dungeons always claim the single 60-stamina reward and "
                             "stop when this week's reward count is used up.",
            "Training Runs": "Target number of completed battles/claims for Fixed Number of "
                             "Runs (1–99). One battle claimed with 2x counts as one run, so "
                             "any target is valid; each battle must still have enough stamina "
                             "for the selected multiplier.",
            "Training Claim Multiplier": "Auto uses 2x whenever the current stamina can pay "
                                         "the doubled bill and otherwise 1x. Explicit 1x/2x "
                                         "never switch billing.",
            "Training Combat Timeout (s)": "Maximum seconds per fight before releasing the "
                                           "held mouse button and stopping (30–900).",
            "Training Reserved Stamina": "Stamina kept aside for other activities (0–240, "
                                         "default 0). When above zero, Training never uses the "
                                         "result page's Retry button: after each verified "
                                         "receipt it exits to the world HUD, re-enters the "
                                         "training list and reads the actual balance before "
                                         "another battle. A balance equal to the reserve is not "
                                         "enough to enter, and the reserve is never spent. 0 "
                                         "keeps the previous behaviour.",
            CLOSE_AFTER_DAILY_KEY: "Off by default. Turn it on with the toggle at the bottom "
                                   "of the Daily Tasks page. Only after the whole daily run is "
                                   "completed and the world HUD is confirmed, ask the game "
                                   "process started by this ok-spa run to close. Only the process "
                                   "lease recorded by the launcher is eligible: a game that was "
                                   "already running, was recovered without a lease, or was "
                                   "started by a child session is never touched.",
            FORCE_CLOSE_AFTER_TIMEOUT_KEY: "Advanced option; only takes effect together with Close Game "
                                           "After Daily Tasks. If the game has not exited "
                                           "after the graceful wait and no exit dialog is "
                                           "open, terminate only that single leased game "
                                           "process. Never acts while a dialog is present. "
                                           "Off by default.",
        })
        # Plan-internal fields stay hidden in task settings. The task itself is
        # kept in the executor for scheduling but is not shown as a manual card.
        self.config_type.update({
            key: {"hidden": True}
            for key in (
                LEGACY_MASTER_KEY, "Run City Estate Income", ORDER_KEY, VERSION_KEY, gift_plan.SWITCH,
            )
        })
        self.config_type.update({
            "Training Mode": {
                "options": list(training_options.TRAINING_MODES),
            },
            "Training Claim Multiplier": {
                "options": list(training_options.TRAINING_CLAIM_MULTIPLIERS),
            },
        })
        # The merged standalone Auto Training task owns the visible training
        # settings. Keep their schema here for validation but never duplicate
        # the controls inside the automated Daily runner's settings.
        for key in (*training_options.SELECTION_KEYS, "Run Auto Training",
                    "Training Mode", "Training Runs", "Training Claim Multiplier",
                    training_options.TRAINING_RESERVED_STAMINA,
                    "Training Combat Timeout (s)", *training_queue.QUEUE_KEYS):
            self.config_type.setdefault(key, {})["hidden"] = True
        self._last_estate_run = None

    def validate_config(self, key, value):
        if key == ORDER_KEY:
            return validate_order(upgrade_order(value))
        if key == gift_plan.PLAN_KEY:
            return gift_plan.invalid(value)
        if key in {*STEP_CONFIG_KEYS, LEGACY_MASTER_KEY}:
            if not isinstance(value, bool):
                return f"{key} must be true or false."
            return None
        if key == VERSION_KEY:
            if isinstance(value, bool) or not isinstance(value, int):
                return f"{key} must be an integer."
            return None
        if key == "Run Auto Training":
            return None if isinstance(value, bool) else "Run Auto Training must be true or false."
        if key == "Training Mode" and value not in training_options.TRAINING_MODES:
            return "Training Mode must select a supported mode."
        if (key == "Training Claim Multiplier"
                and value not in training_options.TRAINING_CLAIM_MULTIPLIERS):
            return "Training Claim Multiplier must be Auto, 1x or 2x."
        if key in training_options.SELECTION_KEYS:
            return training_options.validation_error(key, value)
        if key == "Training Runs":
            if (isinstance(value, bool) or not isinstance(value, int)
                    or not training_options.TRAINING_RUNS_MIN
                    <= value
                    <= training_options.TRAINING_RUNS_MAX):
                return "Training Runs must be an integer from 1 to 99."
            return None
        if key == training_options.TRAINING_RESERVED_STAMINA:
            if (isinstance(value, bool) or not isinstance(value, int)
                    or not training_options.TRAINING_RESERVED_STAMINA_MIN
                    <= value
                    <= training_options.TRAINING_RESERVED_STAMINA_MAX):
                return "Training Reserved Stamina must be an integer from 0 to 240."
            return None
        if key == "Training Combat Timeout (s)":
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or not training_options.TRAINING_COMBAT_TIMEOUT_MIN
                    <= value
                    <= training_options.TRAINING_COMBAT_TIMEOUT_MAX):
                return "Training Combat Timeout (s) must be between 30 and 900."
            return None
        if key in training_queue.QUEUE_KEYS:
            return training_queue.validation_error(key, value)
        if key == COFFEE_RESERVED_KEY:
            if (isinstance(value, bool) or not isinstance(value, int)
                    or not COFFEE_RESERVED_MIN <= value <= COFFEE_RESERVED_MAX):
                return "Coffee Reserved Action Points must be an integer between 0 and 300."
            return None
        if key == "Coffee Idle Keep":
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 999:
                return "Coffee Idle Keep must be an integer from 0 to 999."
            return None
        if key in {"Coffee Idle Max Rounds", "Coffee Idle Max Claims"}:
            if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 99:
                return f"{key} must be an integer from 1 to 99."
            return None
        return super().validate_config(key, value)

    def _report(self, run):
        """Capture the estate result; the daily task publishes one final report."""
        self._last_estate_run = run
        return run.report()

    def _wall_now(self):
        return datetime.now().astimezone()

    def _reports_dir(self):
        return DAILY_REPORTS_DIR

    def _module_result(self, estate_ok):
        run = self._last_estate_run
        if run is None:
            reason = "City Estate ended without a result; no claim was confirmed."
            return ModuleResult(
                module="city_estate",
                status="failed",
                success=False,
                outcome="error",
                report=reason,
                reasons={"estate": reason},
            )
        if run.outcome == "stopped":
            status = "stopped"
        elif not (run.succeeded and estate_ok):
            status = "failed"
        elif not run.home:
            status = "partial"
        else:
            status = "completed"
        reasons = {}
        if status != "completed":
            details = [str(note).strip() for note in run.notes if str(note).strip()]
            if not run.home:
                details.append("Main screen return was not confirmed.")
            reason = "; ".join(dict.fromkeys(details)) or run.report()
            reasons["estate"] = reason
        return ModuleResult(
            module="city_estate",
            status=status,
            success=status == "completed",
            outcome=run.outcome or ("return_unconfirmed" if not run.home else "unknown"),
            returned_home=bool(run.home),
            claim_confirmed=bool(run.confirmed),
            notes=list(run.notes),
            report=run.report(),
            reasons=reasons,
        )

    def _reward_sections(self):
        """Enabled reward sections, in the user's saved execution order."""
        return [step.id for step in enabled_steps(self.config)
                if step.group == "rewards"]

    def _extra_sections(self):
        """Enabled opt-in OCR steps, in the user's saved execution order."""
        return [step.id for step in enabled_steps(self.config)
                if step.group == "extras"]

    def _run_rewards(self, sections=None):
        selected = list(self._reward_sections() if sections is None else sections)
        runner = DailyRewardsRunner(TaskRewardsSession(self),
                                    sections=selected,
                                    report_unselected=False)
        report = runner.run()
        status = ("failed" if report.outcome == "failed"
                  else report.outcome if report.outcome in ("completed", "partial", "stopped")
                  else "failed")
        summary = "; ".join(f"{name}={value}" for name, value in report.sections.items()) or "none"
        reasons = {
            name: str(report.reasons[name])
            for name, value in report.sections.items()
            if value in ("failed", "stopped", "blocked")
            and report.reasons.get(name)
        }
        steps = self._section_steps(report.sections, selected, report.outcome)
        if report.outcome == "stopped":
            for name in selected:
                reasons.setdefault(
                    name, str(report.reason) or "The task was stopped; no further input was sent.")
        return ModuleResult(
            module="daily_rewards",
            status=status,
            success=status == "completed",
            outcome=summary,
            returned_home=bool(report.returned_home),
            claim_confirmed=bool(report.claim_confirmed),
            notes=list(report.notes),
            report=report_text(report),
            steps=steps,
            reasons=reasons,
        )

    def _run_extras(self, sections=None):
        selected = list(self._extra_sections() if sections is None else sections)
        runner = DailyExtrasRunner(TaskRewardsSession(self),
                                   sections=selected,
                                   report_unselected=False)
        report = runner.run()
        status = ("failed" if report.outcome == "failed"
                  else report.outcome if report.outcome in ("completed", "partial", "stopped")
                  else "failed")
        summary = "; ".join(f"{name}={value}" for name, value in report.sections.items()) or "none"
        reasons = {
            name: str(report.reasons[name])
            for name, value in report.sections.items()
            if value in ("failed", "stopped", "blocked")
            and report.reasons.get(name)
        }
        steps = self._section_steps(report.sections, selected, report.outcome)
        if report.outcome == "stopped":
            for name in selected:
                reasons.setdefault(
                    name, str(report.reason) or "The task was stopped; no further input was sent.")
        return ModuleResult(
            module="daily_extras",
            status=status,
            success=status == "completed",
            outcome=summary,
            returned_home=bool(report.returned_home),
            claim_confirmed=bool(report.claim_confirmed),
            notes=list(report.notes),
            report=report_text(report),
            steps=steps,
            reasons=reasons,
        )

    @staticmethod
    def _section_steps(sections, selected, outcome=None):
        """Normalise runner section outcomes into final per-step states."""
        states = {}
        for name in selected:
            value = sections.get(name)
            if value is None:
                states[name] = "stopped" if outcome == "stopped" else "skipped"
            elif value in ("failed", "stopped", "blocked"):
                states[name] = value
            else:
                states[name] = "completed"
        return states

    def _run_training(self):
        mode = (
            "fixed"
            if self.config.get(
                "Training Mode", training_options.TRAINING_DEFAULTS["Training Mode"])
            == training_options.TRAINING_MODE_FIXED
            else "until_empty"
        )
        multiplier = {"Auto": "auto", "1x": "1x", "2x": "2x"}[
            self.config.get(
                "Training Claim Multiplier",
                training_options.TRAINING_DEFAULTS["Training Claim Multiplier"],
            )]
        combat_timeout = float(self.config.get(
            "Training Combat Timeout (s)",
            training_options.TRAINING_DEFAULTS["Training Combat Timeout (s)"],
        ))
        reserve = int(self.config.get(
            training_options.TRAINING_RESERVED_STAMINA,
            training_options.TRAINING_RESERVED_STAMINA_DEFAULT,
        ))
        if training_queue.enabled(self.config):
            try:
                items = training_queue.read(self.config)
            except training_queue.QueueError as exc:
                return TrainingReport(
                    outcome="not_applicable", mode="queue", reason=str(exc),
                ), None
            runner = training_queue.TrainingQueueRunner(
                TaskRewardsSession(self), items, multiplier=multiplier,
                combat_timeout=combat_timeout, reserve=reserve,
            )
        else:
            selection = training_options.selection(self.config)
            if selection is None:
                return TrainingReport(
                    outcome="not_applicable", mode=mode,
                    reason=("Choose a training dungeon category and a dungeon before running; "
                            "no click was sent."),
                ), None
            kind, value = selection
            dungeon, goal_material = (value, None) if kind == "dungeon" else (None, value)
            runner = TrainingRunner(
                TaskRewardsSession(self), mode=mode,
                limit_runs=int(self.config.get(
                    "Training Runs", training_options.TRAINING_DEFAULTS["Training Runs"])),
                multiplier=multiplier, dungeon=dungeon,
                combat_timeout=combat_timeout, reserve=reserve,
                goal_material=goal_material,
            )
        report = runner.run()
        if report.outcome in ("not_applicable", "skipped"):
            return report, None
        status = ("failed" if report.outcome == "failed"
                  else report.outcome if report.outcome in ("completed", "partial", "stopped", "blocked")
                  else "failed")
        reasons = ({"training": str(report.reason)}
                   if status != "completed" and report.reason else {})
        return report, ModuleResult(
            module="auto_training", status=status, success=status == "completed",
            outcome=report.outcome, returned_home=bool(report.returned_home),
            claim_confirmed=bool(report.claim_confirmed),
            notes=list(report.notes), report=training_report_text(report),
            reasons=reasons,
        )

    def _run_plan_group(self, kind, members):
        """Run one adjacent group without retrying or swallowing its failure."""
        if kind == "estate":
            self._last_estate_run = None
            estate_ok = super().run()
            return self._module_result(bool(estate_ok))
        if kind == "rewards":
            return self._run_rewards(members)
        if kind == "gifts":
            from src.daily_gifts import GiftRunner
            return GiftRunner(TaskRewardsSession(self)).run(self.config)
        if kind == "training":
            report, result = self._run_training()
            confirmed = getattr(report, "confirmed_runs", None)
            if isinstance(confirmed, int) and confirmed > 0:
                # The plan runs training itself, so the run statistics need
                # this hook: the nested task run never creates its own row.
                self.record_settled(confirmed, "training_reward")
            points = getattr(report, "confirmed_points", None)
            if isinstance(points, int) and points > 0:
                self.record_consumption("energy", points)
            if result is not None:
                return result
            return ModuleResult(
                module="auto_training",
                status=("not_applicable" if report.outcome in ("not_applicable", "skipped")
                        else "failed"),
                success=False, outcome=report.outcome,
                returned_home=bool(report.returned_home),
                claim_confirmed=False, notes=list(report.notes),
                report=training_report_text(report),
                reasons=({"training": str(report.reason)}
                         if report.reason else {}),
            )
        if kind == "coffee":
            return self._run_coffee(members)
        if kind == "coffee_idle":
            return self._run_coffee_idle(members)
        return self._run_extras(members)

    def _run_coffee(self, members=None):
        reserve = self.config.get(COFFEE_RESERVED_KEY, COFFEE_RESERVED_DEFAULT)
        error = self.validate_config(COFFEE_RESERVED_KEY, reserve)
        if error:
            return ModuleResult(
                module="coffee_workshop",
                status="failed",
                success=False,
                outcome="invalid_config",
                report=error,
                steps={"coffee": "failed"},
                reasons={"coffee": error},
            )
        report = CoffeeWorkshopRunner(self, reserve=reserve).run()
        if report.claims:
            self.record_settled(report.claims, "activity_reward")
            self.record_consumption(
                "travel_pass", report.claims * COFFEE_ACTION_POINT_COST
            )
        outcome = report.outcome
        if outcome == "stopped":
            return ModuleResult(
                module="coffee_workshop",
                status="stopped",
                success=False,
                outcome="stopped",
                returned_home=bool(report.returned_home),
                report=report.text(),
                steps={"coffee": "stopped"},
                reasons={"coffee": report.reason},
            )
        if outcome == "skipped":
            return ModuleResult(
                module="coffee_workshop",
                status="not_applicable",
                success=False,
                outcome="insufficient_action_points",
                returned_home=bool(report.returned_home),
                report=report.text(),
                steps={"coffee": "skipped"},
                reasons={"coffee": report.reason},
            )
        if outcome == "completed":
            status = "completed" if report.returned_home else "partial"
            reasons = {} if status == "completed" else {
                "coffee": report.reason + " 未能确认返回主界面。"
            }
            return ModuleResult(
                module="coffee_workshop",
                status=status,
                success=status == "completed",
                outcome="completed",
                returned_home=bool(report.returned_home),
                claim_confirmed=report.claims > 0,
                notes=[report.reason],
                report=report.text(),
                steps={"coffee": status},
                reasons=reasons,
            )
        return ModuleResult(
            module="coffee_workshop",
            status="failed",
            success=False,
            outcome="failed",
            returned_home=bool(report.returned_home),
            claim_confirmed=report.claims > 0,
            notes=[report.reason],
            report=report.text(),
            steps={"coffee": "failed"},
            reasons={"coffee": report.reason},
        )

    def _run_coffee_idle(self, members):
        """Run the opt-in idle-funded cleanup through the shared coffee ledger."""
        from src.coffee.idle import CoffeeIdleRunner, CoffeeIdleUI
        from src.coffee.adapter import CoffeeExit
        from src.claim_budget import ClaimBudget
        target = self.config.get("Coffee Idle Keep", 240)
        max_rounds = self.config.get("Coffee Idle Max Rounds", 12)
        max_claims = self.config.get("Coffee Idle Max Claims", 12)
        budget = None
        try:
            if isinstance(target, bool) or not isinstance(target, int) or not 0 <= target < 1000:
                raise ValueError("Coffee Idle Keep must be an integer from 0 to 999.")
            if isinstance(max_rounds, bool) or not isinstance(max_rounds, int) or not 1 <= max_rounds <= 99:
                raise ValueError("Coffee Idle Max Rounds must be an integer from 1 to 99.")
            if isinstance(max_claims, bool) or not isinstance(max_claims, int) or not 1 <= max_claims <= 99:
                raise ValueError("Coffee Idle Max Claims must be an integer from 1 to 99.")
            budget = ClaimBudget(self.name, max_claims, CoffeeExit, group="coffee",
                                 detail={"source": "coffee_idle"})
            budget.preflight()
            runner = CoffeeIdleRunner(budget, CoffeeIdleUI(self), target=target,
                                      max_rounds=max_rounds, log=self.log_info)
            ok = runner.run()
            budget.check_complete()
            summary = runner.summary
            outcome = summary["outcome"]
            if outcome == "target_met":
                status, state, success = "completed", "completed", True
                text = (f"Idle cleanup reached the keep target: {summary['confirmed']} confirmed coffee claim(s), "
                        f"{summary['rounds']} round(s), idle {summary['before']} -> {summary['after']}.")
            elif outcome == "below_target":
                status, state, success = "not_applicable", "skipped", True
                text = "Idle cleanup not needed: " + summary["skipped"]
            elif outcome == "limit_reached":
                status, state, success = "partial", "partial", False
                text = (f"Idle cleanup stopped at its configured limit, NOT at the keep target "
                        f"({summary['target']}): {summary['confirmed']} confirmed coffee claim(s), "
                        f"{summary['rounds']} round(s), idle {summary['before']} -> {summary['after']}. "
                        + (summary["skipped"] or "Configured round or claim budget is exhausted."))
            elif outcome == "blocked":
                status, state, success = "blocked", "blocked", False
                text = "Idle cleanup blocked: " + summary["skipped"]
            elif outcome == "read_failed":
                status, state, success = "failed", "failed", False
                text = "Idle cleanup could not read the workshop balance: " + summary["skipped"]
            elif outcome == "partial":
                status, state, success = "partial", "partial", False
                text = (
                    f"Idle cleanup confirmed {summary['confirmed']} claim(s), but could not verify "
                    f"that the keep target {summary['target']} was reached: {summary['skipped']}"
                )
            else:
                status, state, success = "failed", "failed", False
                text = "Idle cleanup stopped without a safe, confirmed next round: " + (
                    summary["skipped"] or "unconfirmed claim or balance did not decrease")
            return ModuleResult(
                module="coffee_idle", status=status, success=success, outcome=text,
                returned_home=False, claim_confirmed=bool(summary["confirmed"]),
                report=text, steps={"coffee_idle": state},
                reasons=({"coffee_idle": text} if not state == "completed" else {}),
            )
        except Exception as exc:
            if is_task_cancel(exc):
                raise
            message = budget.with_pending(str(exc)) if budget is not None else str(exc)
            pending = bool(budget is not None and budget.pending)
            # preflight raises before creating a pending charge when a saved
            # record already blocks this group.  That is a known blocked
            # outcome, not an unexplained read/dispatch failure.
            blocked = pending or bool(
                budget is not None and not budget.confirmed and budget.blocked
            )
            return ModuleResult(
                module="coffee_idle", status="blocked" if blocked else "failed", success=False,
                outcome=type(exc).__name__, report=message, returned_home=False,
                claim_confirmed=bool(budget.confirmed) if budget is not None else False,
                notes=[message], steps={"coffee_idle": "blocked" if blocked else "failed"},
                reasons={"coffee_idle": message},
            )
        finally:
            if budget is not None and budget.confirmed:
                self.record_settled(budget.confirmed, "activity_reward")

    def _stopped_group_result(self, module, label, members):
        """Normalise a group interrupted by the stop button into a stopped result."""
        return ModuleResult(
            module=module,
            status="stopped",
            success=False,
            outcome="stopped",
            report=f"{label} stopped because the task was stopped.",
            reasons={step_id: "The task was stopped by the user."
                     for step_id in members},
        )

    def _publish_plan_step(self, step_id, state, reason=""):
        self.info_set(step_state_key(step_id), state)
        # Always overwrite: a new run must never inherit last run's error text.
        self.info_set(step_reason_key(step_id), str(reason or "").strip())

    def _publish_plan_group(self, members, state, reason=""):
        for step_id in members:
            self._publish_plan_step(step_id, state, reason)

    def run(self):
        started_at = self._wall_now()
        started_clock = time.monotonic()
        self._last_estate_run = None
        migrate_plan(self.config)
        steps = enabled_steps(self.config)
        groups = execution_groups(steps)
        enabled_ids = {step.id for step in steps}
        disabled_ids = [step.id for step in DAILY_STEPS if step.id not in enabled_ids]
        read_only = bool(self.config.get("Read Only (No Claim)", True))
        read_only_skips = []
        notices = []
        results = []
        cancelled = False
        completed_steps = 0
        step_results = {}
        active_total = sum(
            len(members) for kind, members in groups
            if not (kind != "estate" and read_only)
        )
        for step in DAILY_STEPS:
            self._publish_plan_step(
                step.id, "pending" if step.id in enabled_ids else "off",
            )
        self.info_set(PROGRESS_DONE_KEY, 0)
        self.info_set(PROGRESS_TOTAL_KEY, active_total)
        self.info_set(PROGRESS_CURRENT_KEY, "")
        for kind, members in groups:
            # ok-script's stop button calls task.disable() (it does not set the
            # process exit event and task.sleep does not check it).  Check
            # between groups so a stop pressed while one module is finishing
            # can never start the next module.
            if task_is_disabled(self):
                cancelled = True
                break
            if kind != "estate" and read_only:
                # Read-only still allows the estate balance inspection, but no
                # claim page or training flow is opened. Name skipped switches.
                read_only_skips.extend(members)
                reason = "Read Only (No Claim) is on; this step was not run."
                self._publish_plan_group(members, "skipped", reason)
                for step_id in members:
                    step_results[step_id] = "skipped"
                continue
            group = GROUP_BY_ID[kind]
            module = group.module
            label = group.label
            self._publish_plan_group(members, "running")
            self.info_set(PROGRESS_CURRENT_KEY, ",".join(members))
            try:
                result = self._run_plan_group(kind, members)
            except Exception as error:  # a runner that raises is reported as failed; never retry
                if is_task_cancel(error) or task_is_disabled(self):
                    cancelled = True
                    result = self._stopped_group_result(module, label, members)
                else:
                    logger.exception(error)
                    result = ModuleResult(
                        module=module,
                        status="failed",
                        success=False,
                        outcome="error",
                        report=(f"{label} stopped after {type(error).__name__}. "
                                "No retry was made."),
                        reasons={
                            step_id: f"{type(error).__name__}: {error}"
                            for step_id in members
                        },
                    )
            # A runner can return normally just as the stop button is pressed
            # (for example during its final wait or report logging).  Do not
            # start another group and do not announce this run as completed.
            if result.status != "stopped" and task_is_disabled(self):
                result = self._stopped_group_result(module, label, members)
            if result.status == "not_applicable":
                # An unconfigured or unavailable training dungeon does not block
                # the independent daily rewards. Keep it visible as skipped,
                # without counting it as a completed or failed daily module.
                reason = (
                    (getattr(result, "reasons", None) or {}).get(members[0])
                    or result.report or f"{label} was not applicable."
                )
                self._publish_plan_group(members, "skipped", reason)
                for step_id in members:
                    step_results[step_id] = "skipped"
                active_total -= len(members)
                self.info_set(PROGRESS_TOTAL_KEY, active_total)
                notices.append(result.report or f"{label} was not applicable.")
                continue
            if (result.status in ("failed", "partial", "blocked")
                    and not task_is_disabled(self)
                    and _recently_captured_by_task(self) is None):
                reasons = getattr(result, "reasons", None) or {}
                error_text = "; ".join(
                    f"{key}: {value}" for key, value in reasons.items()
                    if str(value).strip()
                ) or str(result.report or result.outcome or result.status)
                self.capture_failure(
                    str(result.report or error_text),
                    code=f"daily_{result.module}_{result.status}",
                    error=error_text,
                    details={
                        "module": result.module,
                        "status": result.status,
                        "outcome": result.outcome,
                        "reasons": dict(reasons),
                        "report": result.report,
                    },
                )
            results.append(result)
            succeeded = result.status == "completed"
            group_states = {
                step_id: ("completed" if succeeded else result.status)
                for step_id in members
            }
            for step_id, state in (getattr(result, "steps", None) or {}).items():
                if step_id in group_states:
                    group_states[step_id] = state
            reasons = getattr(result, "reasons", None) or {}
            for step_id in members:
                state = group_states[step_id]
                reason = str(reasons.get(step_id, "") or "").strip()
                if (state in ("failed", "blocked", "partial", "stopped")
                        and not reason):
                    reason = (result.report or "").strip() or str(result.outcome or "")
                self._publish_plan_step(step_id, state, reason)
                step_results[step_id] = group_states[step_id]
            completed_steps = sum(
                1 for state in step_results.values() if state == "completed"
            )
            self.info_set(PROGRESS_DONE_KEY, completed_steps)
            # A failed step is reported but never ends the run: every later
            # independent step still gets its turn.
            if cancelled or result.status == "stopped":
                cancelled = True
                break
        if cancelled:
            # Stopping ends the run immediately: later enabled steps must stay
            # visibly unperformed instead of running or showing the previous
            # run's result.
            for kind, members in groups:
                for step_id in members:
                    if step_id in step_results:
                        continue
                    if kind != "estate" and read_only:
                        state = "skipped"
                        reason = "Read Only (No Claim) is on; this step was not run."
                    else:
                        state = "stopped"
                        reason = "The task was stopped before this step started."
                    self._publish_plan_step(step_id, state, reason)
                    step_results[step_id] = state
        self.info_set(PROGRESS_CURRENT_KEY, "")
        # The last group can finish normally just as its stop button is
        # pressed.  There is no next loop iteration to observe that, so do not
        # turn a run stopped before its final report into a success.
        if not cancelled and task_is_disabled(self):
            cancelled = True

        finished_at = self._wall_now()
        run_id = uuid.uuid4().hex[:8]
        parts = [f"Daily Automation · {{status}}"]
        if step_results:
            parts.append("Step results: " + "; ".join(
                f"{STEP_BY_ID[step_id].title_en}={state}"
                for step_id, state in step_results.items()
            ) + ".")
        for result in results:
            if result.module == "city_estate":
                parts.append(f"City Estate: {result.outcome}.")
            parts.append(result.report or f"{result.module}: {result.outcome}.")
        if disabled_ids:
            parts.append(f"Disabled daily steps: {', '.join(disabled_ids)}.")
        if not results and not read_only_skips:
            parts.append("All daily steps are disabled in the daily plan.")
        if read_only_skips:
            parts.append(
                "Daily rewards were skipped because Read Only (No Claim) is on. "
                f"Skipped steps: {', '.join(read_only_skips)}."
            )
        parts.extend(notice for notice in notices if notice)
        report = build_report(
            run_id=run_id,
            started_at=started_at,
            finished_at=finished_at,
            duration_seconds=time.monotonic() - started_clock,
            results=results,
            message="\n".join(parts),
            cancelled=cancelled,
        )
        status = report["status"]
        message = f"Daily Automation · {status}\n" + "\n".join(parts[1:])
        report["message"] = message
        # Keep the task return value tied to the aggregate report, not just one click.
        success = bool(report["success"])
        if success:
            # Optional post-daily shutdown.  It runs only after the daily
            # result is final, and whatever happens here must never change
            # that result: failures are recorded in report["close_game"] only.
            close_block = None
            try:
                close_block = close_game_after_daily(
                    self, report=report, world_check=lambda: confirm_world(self),
                )
            except Exception as error:
                logger.info(f"Game close after daily stopped unexpectedly ({type(error).__name__}).")
                close_block = {
                    "outcome": "skipped_internal_error",
                    "attempted": False,
                    "forced": False,
                    "pid": None,
                    "verified_exit": False,
                    "actions": [],
                    "reason": type(error).__name__,
                }
            if close_block is not None:
                report["close_game"] = close_block
                note = close_message(close_block)
                if note:
                    parts.append(note)
                    message = f"Daily Automation · {status}\n" + "\n".join(parts[1:])
                    report["message"] = message
                else:
                    logger.info(f"Game close after daily skipped: {close_block.get('outcome')}.")
        if not cancelled and task_is_disabled(self):
            # Frame reading and report assembly can also yield to the UI.  The
            # final stop check happens before any notification or report save.
            cancelled = True
            report["status"] = "stopped"
            report["success"] = False
            message = f"Daily Automation · stopped\n" + "\n".join(parts[1:])
            report["message"] = message
            success = False
        self.info_set("Task Result", message)
        if cancelled:
            self.log_info(message, notify=False)
        elif success:
            self.log_info(message, notify=True)
        else:
            self.log_warning(message, notify=True)
        record_event(type(self).__name__, f"daily_{report['status']}")
        record_diagnostic(
            self, "task_outcome", outcome=report["status"], result=success,
            module_outcome="; ".join(
                f"{item.module}:{item.outcome or 'unknown'}" for item in results
            ),
        )
        try:
            target = self._reports_dir() / report_filename(started_at, run_id)
            report["report_file"] = str(target)
            written = write_report(report, self._reports_dir(), filename=target.name)
            logger.info(f"Daily report saved: {written}")
        except (OSError, ValueError) as error:
            # Reporting must not turn an already-verified game action into a retry.
            self.log_warning(f"Daily report was not saved ({type(error).__name__}).", notify=False)
        if cancelled:
            # Unwind through ok-script's cancellation path so the executor
            # removes the running task and emits its normal Stopped event.
            raise TaskDisabledException()
        return success
