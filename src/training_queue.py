"""Run a short, ordered list of training dungeon entries.

Each entry is executed by the ordinary :class:`TrainingRunner` with a fixed run
count.  The queue only decides which entries to run and when to stop: the
runner keeps all of its safety checks, including the durable pending-claim
ledger, receipt verification, stamina reserve and the stop on lost focus or
a manual stop.  Every entry shares the same multiplier, stamina budget and
reserve; no stamina is bought and no skipped entry is replaced with another.

The stamina estimate shown before a run is a plan, not a guarantee: it assumes
every earlier entry finishes its planned runs and the single-claim price stays
30 stamina (60 when doubled; weekly 重案回顾 entries always claim the single
60-stamina reward regardless of the multiplier setting).  The runner snapshots that policy and the plan in
its report.  When an indirect dungeon has no travel button and no input was
    sent yet, the runner closes the detail page with the configured Back key and
    confirms the world HUD before the queue may continue with the next entry.

The queue is opt-in and disabled by default.  When disabled the single-dungeon
selection in the task settings behaves exactly as before.

The queue is business-level batch orchestration inside one ok-script one-time
task's ``run()``; it does not replace or duplicate the framework's task
scheduler.  See ``docs/development.md#training-queue-boundary`` for the
verified boundary.
"""
import math
from dataclasses import dataclass, field

from src.daily_rewards import STOPPED_MESSAGE
from src.task_control import is_task_cancel, task_is_disabled
from src.training import TrainingReport, TrainingRunner
from src.training_reader import training_unit
from src.training_options import (
    SUPPORTED_CATEGORIES, TRAINING_CLAIM_MULTIPLIERS,
    TRAINING_COMBAT_TIMEOUT_DEFAULT, TRAINING_COMBAT_TIMEOUT_MAX,
    TRAINING_COMBAT_TIMEOUT_MIN, TRAINING_DEFAULTS, TRAINING_RESERVED_STAMINA,
    TRAINING_RESERVED_STAMINA_DEFAULT, TRAINING_RESERVED_STAMINA_MAX,
    TRAINING_RESERVED_STAMINA_MIN, dungeons_in,
)

# Internal multiplier codes accepted by TrainingRunner (the UI uses Auto/1x/2x).
_TRAINING_CLAIM_MODES = ("auto", "1x", "2x")
TRAINING_STAMINA_UNIT = 30
TRAINING_QUEUE_ENABLED = "Training Queue Enabled"
TRAINING_QUEUE = "Training Queue"
QUEUE_KEYS = (TRAINING_QUEUE_ENABLED, TRAINING_QUEUE)
QUEUE_MAX_ITEMS = 8
QUEUE_MIN_ROUNDS = 1
QUEUE_MAX_ROUNDS = 8

QUEUE_ENABLED_HELP = (
    "Run the training queue in order. When enabled, the single dungeon, mode and run count "
    "above are ignored; the reward multiplier, stamina reserve and combat timeout apply to "
    "every entry. The queue stops when an entry does not finish as requested, a claim needs "
    "manual review, focus is lost or the task is stopped. It never buys stamina or changes "
    "your team."
)
QUEUE_LIST_HELP = (
    "Choose the entries to run, in order. Each entry is a category, a dungeon and 1–8 runs; "
    "up to 8 entries are allowed and duplicates are fine. Every entry shares the same stamina "
    "budget and reserve. A claim whose receipt cannot be verified blocks the rest of the queue "
    "until it is reviewed in Pending charges. If a dungeon cannot be entered directly and no "
    "input was sent, the Back key from Key Bindings is used to return to the world HUD and "
    "the next entry is tried."
)
TRAINING_QUEUE_DEFAULTS = {
    TRAINING_QUEUE_ENABLED: False,
    TRAINING_QUEUE: [],
}


@dataclass(frozen=True)
class QueueItem:
    category: str
    dungeon: str
    rounds: int

    @property
    def label(self):
        """Stable text for logs, reports and the task-settings summary."""
        return f"{self.category} · {self.dungeon} · {self.rounds} 场"

    def to_config(self):
        """Structured value saved in the task configuration."""
        return {"category": self.category, "dungeon": self.dungeon, "rounds": self.rounds}


@dataclass(frozen=True)
class QueuePolicy:
    """Frozen execution policy shared by the estimate and every queue entry."""

    multiplier: str = "auto"
    reserve: int = 0
    combat_timeout: float = 270.0
    skip_unavailable: bool = True

    def __post_init__(self):
        if self.multiplier not in _TRAINING_CLAIM_MODES:
            raise ValueError(f"Unsupported training claim multiplier: {self.multiplier}")
        if (isinstance(self.reserve, bool) or not isinstance(self.reserve, int)
                or not TRAINING_RESERVED_STAMINA_MIN <= self.reserve <= TRAINING_RESERVED_STAMINA_MAX):
            raise ValueError("Training reserved stamina must be an integer from 0 to 240")
        if (isinstance(self.combat_timeout, bool)
                or not isinstance(self.combat_timeout, (int, float))
                or not math.isfinite(self.combat_timeout)):
            raise ValueError("Training combat timeout must be a finite number")
        if not isinstance(self.skip_unavailable, bool):
            raise ValueError("skip_unavailable must be true or false")

    def as_dict(self):
        return {
            "multiplier": self.multiplier,
            "reserve": self.reserve,
            "combat_timeout": float(self.combat_timeout),
            "skip_unavailable": self.skip_unavailable,
            "stamina_unit": TRAINING_STAMINA_UNIT,
        }


def policy_from_config(config):
    """Build the frozen queue policy from task settings for the editor summary."""
    raw_multiplier = config.get(
        "Training Claim Multiplier", TRAINING_DEFAULTS["Training Claim Multiplier"])
    if raw_multiplier not in TRAINING_CLAIM_MULTIPLIERS:
        raw_multiplier = "Auto"
    multiplier = {"Auto": "auto", "1x": "1x", "2x": "2x"}[raw_multiplier]
    reserve = config.get(TRAINING_RESERVED_STAMINA, TRAINING_RESERVED_STAMINA_DEFAULT)
    if (isinstance(reserve, bool) or not isinstance(reserve, int)
            or not TRAINING_RESERVED_STAMINA_MIN <= reserve <= TRAINING_RESERVED_STAMINA_MAX):
        reserve = TRAINING_RESERVED_STAMINA_DEFAULT
    timeout = config.get(
        "Training Combat Timeout (s)", TRAINING_DEFAULTS["Training Combat Timeout (s)"])
    try:
        timeout = float(timeout)
    except (TypeError, ValueError):
        timeout = TRAINING_COMBAT_TIMEOUT_DEFAULT
    if (not math.isfinite(timeout)
            or not TRAINING_COMBAT_TIMEOUT_MIN <= timeout <= TRAINING_COMBAT_TIMEOUT_MAX):
        timeout = TRAINING_COMBAT_TIMEOUT_DEFAULT
    return QueuePolicy(
        multiplier=multiplier, reserve=reserve, combat_timeout=timeout,
        skip_unavailable=True,
    )


@dataclass(frozen=True)
class QueueEntryEstimate:
    index: int
    label: str
    category: str
    dungeon: str
    planned_runs: int
    min_stamina: int
    max_stamina: int

    def as_dict(self):
        return {
            "index": self.index,
            "label": self.label,
            "category": self.category,
            "dungeon": self.dungeon,
            "planned_runs": self.planned_runs,
            "min_stamina": self.min_stamina,
            "max_stamina": self.max_stamina,
        }


@dataclass(frozen=True)
class QueueEstimate:
    """Planning estimate: each entry's planned runs at 30 (or doubled, 60) each."""

    policy: QueuePolicy
    entries: tuple[QueueEntryEstimate, ...]
    min_stamina: int
    max_stamina: int
    planned_runs: int

    def as_dict(self):
        return {
            "policy": self.policy.as_dict(),
            "entries": [entry.as_dict() for entry in self.entries],
            "min_stamina": self.min_stamina,
            "max_stamina": self.max_stamina,
            "planned_runs": self.planned_runs,
        }


def _stamina_per_run(multiplier):
    """Return (min, max) stamina per verified claim for the selected multiplier."""
    if multiplier == "1x":
        return TRAINING_STAMINA_UNIT, TRAINING_STAMINA_UNIT
    if multiplier == "2x":
        return TRAINING_STAMINA_UNIT * 2, TRAINING_STAMINA_UNIT * 2
    return TRAINING_STAMINA_UNIT, TRAINING_STAMINA_UNIT * 2


def estimate_queue(items, policy):
    """Estimate stamina if every earlier entry completes its planned runs.

    This is a planning range, not a cap or a promise: the live receipt decides
    the actual charge, and a skipped/failed entry stops or shortens the rest.
    """
    if not isinstance(policy, QueuePolicy):
        raise ValueError("policy must be a QueuePolicy")
    per_min, per_max = _stamina_per_run(policy.multiplier)
    entries = []
    total_min = total_max = planned = 0
    for index, item in enumerate(items, 1):
        if training_unit(item.dungeon) == TRAINING_STAMINA_UNIT:
            low, high = item.rounds * per_min, item.rounds * per_max
        else:
            # 重案回顾没有双倍选项：无论队列倍率如何，每场固定消耗 60 精力。
            low = high = item.rounds * training_unit(item.dungeon)
        entries.append(QueueEntryEstimate(
            index=index, label=item.label, category=item.category,
            dungeon=item.dungeon, planned_runs=item.rounds,
            min_stamina=low, max_stamina=high,
        ))
        total_min += low
        total_max += high
        planned += item.rounds
    return QueueEstimate(
        policy=policy, entries=tuple(entries), min_stamina=total_min,
        max_stamina=total_max, planned_runs=planned,
    )


def estimate_text(estimate):
    """Compact English summary for the task-settings queue preview."""
    if not estimate.entries:
        return ""
    low, high = estimate.min_stamina, estimate.max_stamina
    total = f"{low}" if low == high else f"{low}–{high}"
    lines = [f"Plan: {estimate.planned_runs} run(s), estimated stamina {total}."]
    for entry in estimate.entries:
        span = (f"{entry.min_stamina}" if entry.min_stamina == entry.max_stamina
                else f"{entry.min_stamina}–{entry.max_stamina}")
        lines.append(f"  {entry.index}. {entry.label} — up to {span} stamina")
    return "\n".join(lines)


def _item_from_fields(category, dungeon, rounds):
    if not isinstance(category, str) or category not in SUPPORTED_CATEGORIES:
        return None
    if not isinstance(dungeon, str) or dungeon not in dungeons_in(category):
        return None
    if (isinstance(rounds, bool) or not isinstance(rounds, int)
            or not QUEUE_MIN_ROUNDS <= rounds <= QUEUE_MAX_ROUNDS):
        return None
    return QueueItem(category=category, dungeon=dungeon, rounds=rounds)


def _legacy_item(text):
    """Read the old ``分类 · 副本 · N 场`` label written by earlier releases."""
    parts = text.rsplit(" · ", 2)
    if len(parts) != 3 or not parts[2].endswith(" 场"):
        return None
    try:
        rounds = int(parts[2][:-2])
    except ValueError:
        return None
    item = _item_from_fields(parts[0], parts[1], rounds)
    if item is None or item.label != text:
        return None
    return item


class QueueError(ValueError):
    """The configured training queue cannot be run safely as written."""


def enabled(config):
    """Only an explicit boolean True turns the queue on."""
    return config.get(TRAINING_QUEUE_ENABLED, False) is True


def configure(task):
    """Install the opt-in queue settings on an ok-script task instance."""
    task.default_config.update(TRAINING_QUEUE_DEFAULTS)
    task.config_type[TRAINING_QUEUE_ENABLED] = {}
    # The queue is edited by the dedicated row editor, never as a flat list of
    # pre-generated labels.  Keep the generic type empty so ok-script's generic
    # list editor does not filter the structured entries out.
    task.config_type[TRAINING_QUEUE] = {}
    task.config_description[TRAINING_QUEUE_ENABLED] = QUEUE_ENABLED_HELP
    task.config_description[TRAINING_QUEUE] = QUEUE_LIST_HELP


def parse_queue(value):
    """Return validated QueueItems; an empty list is valid but not runnable."""
    if not isinstance(value, list):
        raise QueueError("Training Queue must be a list of queue entries.")
    if len(value) > QUEUE_MAX_ITEMS:
        raise QueueError(f"Training Queue can contain at most {QUEUE_MAX_ITEMS} entries.")
    items = []
    for index, entry in enumerate(value, 1):
        if isinstance(entry, QueueItem):
            item = _item_from_fields(entry.category, entry.dungeon, entry.rounds)
        elif isinstance(entry, str):
            item = _legacy_item(entry)
        elif isinstance(entry, dict) and set(entry) == {"category", "dungeon", "rounds"}:
            item = _item_from_fields(entry["category"], entry["dungeon"], entry["rounds"])
        else:
            item = None
        if item is None:
            raise QueueError(
                f"Training Queue entry {index} must be a valid category, dungeon and 1–8 runs.")
        items.append(item)
    return tuple(items)


def to_config(items):
    """Serialize dialog items into the list of mappings kept in the config."""
    return [item.to_config() for item in parse_queue(list(items))]


def read(config):
    """Return the enabled queue, or an empty tuple while the queue is off."""
    if not enabled(config):
        return ()
    items = parse_queue(config.get(TRAINING_QUEUE, []))
    if not items:
        raise QueueError(
            "Training queue is empty. Add at least one entry before running, "
            "or turn the training queue off.")
    return items


def validation_error(key, value):
    if key == TRAINING_QUEUE_ENABLED:
        if not isinstance(value, bool):
            return "Training Queue Enabled must be true or false."
        return None
    if key == TRAINING_QUEUE:
        try:
            parse_queue(value)
        except QueueError as exc:
            return str(exc)
        return None
    return None


@dataclass
class TrainingQueueReport(TrainingReport):
    queue_items: list[dict] = field(default_factory=list)
    policy: dict = field(default_factory=dict)
    estimate: dict = field(default_factory=dict)


class TrainingQueueRunner:
    """Execute queue entries one after another through TrainingRunner."""

    def __init__(self, session, items, *, multiplier="auto", reserve=0,
                 combat_timeout=270.0, poll=.20, stability_timeout=8.0,
                 journal=None, runner_factory=None, skip_unavailable=True):
        items = tuple(items)
        if not items:
            raise ValueError("Training queue needs at least one entry")
        if len(items) > QUEUE_MAX_ITEMS:
            raise ValueError(f"Training queue can contain at most {QUEUE_MAX_ITEMS} entries")
        if any(not isinstance(item, QueueItem) for item in items):
            raise ValueError("Training queue items must be QueueItem values")
        self.policy = QueuePolicy(
            multiplier=multiplier, reserve=reserve,
            combat_timeout=combat_timeout, skip_unavailable=skip_unavailable,
        )
        self.session = session
        self.items = items
        self.multiplier = self.policy.multiplier
        self.reserve = self.policy.reserve
        self.combat_timeout = float(self.policy.combat_timeout)
        self.skip_unavailable = self.policy.skip_unavailable
        self.poll = float(poll)
        self.stability_timeout = float(stability_timeout)
        self.journal = journal
        self._runner_factory = runner_factory
        self.report = None

    def _new_runner(self, item):
        options = dict(
            mode="fixed", limit_runs=item.rounds, multiplier=self.multiplier,
            reserve=self.reserve, dungeon=item.dungeon,
            combat_timeout=self.combat_timeout, poll=self.poll,
            stability_timeout=self.stability_timeout, journal=self.journal,
            skip_unavailable=self.skip_unavailable,
        )
        if self._runner_factory is not None:
            return self._runner_factory(item, **options)
        return TrainingRunner(self.session, **options)

    def _note(self, text):
        self.report.notes.append(text)
        self.session.log(text)

    def _entry_failure(self, item, exc):
        task = getattr(self.session, "task", None)
        if is_task_cancel(exc) or (task is not None and task_is_disabled(task)):
            return "stopped", STOPPED_MESSAGE
        return "failed", f"Unexpected {type(exc).__name__} while running this entry: {exc}"

    def run(self):
        total = len(self.items)
        estimate = estimate_queue(self.items, self.policy)
        self.report = TrainingQueueReport(
            mode="queue", requested_runs=estimate.planned_runs,
            reserved_stamina=self.reserve,
            policy=self.policy.as_dict(), estimate=estimate.as_dict(),
        )
        report = self.report
        completed_entries = 0
        for index, item in enumerate(self.items, 1):
            self._note(f"Training queue · entry {index}/{total}: {item.label}")
            planned = estimate.entries[index - 1]
            try:
                part = self._new_runner(item).run()
            except Exception as exc:
                outcome, reason = self._entry_failure(item, exc)
                part = TrainingReport(
                    outcome=outcome, mode="queue", dungeon=item.dungeon,
                    requested_runs=item.rounds, reserved_stamina=self.reserve,
                    reason=reason,
                )
            report.confirmed_runs += int(part.confirmed_runs or 0)
            report.confirmed_points += int(part.confirmed_points or 0)
            report.started_battles += int(part.started_battles or 0)
            report.claim_confirmed = report.claim_confirmed or bool(part.claim_confirmed)
            report.returned_home = bool(part.returned_home)
            report.notes.extend(part.notes or ())
            entry = {
                "label": item.label,
                "category": item.category,
                "dungeon": item.dungeon,
                "rounds": item.rounds,
                "confirmed_runs": int(part.confirmed_runs or 0),
                "confirmed_points": int(part.confirmed_points or 0),
                "outcome": part.outcome,
                "reason": part.reason,
                "returned_home": bool(part.returned_home),
                "estimated_min_stamina": planned.min_stamina,
                "estimated_max_stamina": planned.max_stamina,
            }
            report.queue_items.append(entry)
            if part.outcome == "skipped" and part.returned_home:
                self._note(
                    f"Training queue · entry {index}/{total} skipped safely; "
                    "continuing with the next entry.")
                continue
            if part.outcome != "completed" or not part.returned_home:
                report.outcome = (
                    part.outcome if part.outcome in ("partial", "stopped", "blocked", "failed")
                    else "failed")
                detail = part.reason or (
                    f"Entry ended with outcome '{part.outcome or 'missing'}'"
                    + ("" if part.returned_home else " and did not confirm the world HUD.")
                )
                report.reason = (
                    f"Queue stopped at entry {index}/{total} ({item.label}): {detail}")
                return report
            completed_entries += 1
        if completed_entries:
            report.outcome = "completed"
        else:
            report.outcome = "skipped"
            report.returned_home = True
            report.reason = (
                "Every queue entry was unavailable for direct travel; "
                "no stamina was spent.")
        return report
