"""Training selection controls embedded in the Daily Tasks detail panel."""
from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QCheckBox, QFormLayout, QHBoxLayout, QLabel, QWidget

from ok.ui.qt.kit import Button, ComboBox, Label, NumberBox
from src import training_options, training_queue
from src.annotated_combo import AnnotatedComboBox
from src.hover_help import HelpCue, merge_help
from src.pending_charges import PendingChargeLedger, default_ledger
from src.pending_review_ui import PendingReviewDialog
from src.training_queue_dialog import TrainingQueueDialog
from src.ui_text import tr as _tr


_MODE_OPTIONS = (
    (training_options.TRAINING_MODE_UNTIL_EMPTY, "刷到体力不足", "Until stamina runs out"),
    (training_options.TRAINING_MODE_FIXED, "固定轮数", "Fixed number of runs"),
)

_FIELD_HELP = {
    "trainingDungeonCategory": (
        "要挑战的历练副本分类。",
        "Training dungeon category.",
    ),
    "trainingDungeon": (
        "当前分类中要挑战的具体副本。选择「跟随培养目标刷取」时，这里改为选择培养目标页上的材料分类。",
        "Dungeon to clear in the selected category. With 跟随培养目标刷取 selected, "
        "this row picks the material category shown on the training-goal page instead.",
    ),
    "trainingMode": (
        "历练的结束方式：刷到体力不足，或完成固定轮数。",
        "How training ends: until stamina runs out or after a fixed number of runs.",
    ),
    "trainingRuns": (
        "固定轮数模式下要完成的历练轮数。",
        "Number of runs to complete in Fixed number of runs mode.",
    ),
    "trainingMultiplier": (
        "领取历练奖励时的倍率：自动、单倍或双倍。",
        "Reward claim multiplier: Auto, 1×, or 2×.",
    ),
    "trainingTimeout": (
        "单场战斗的超时时间（秒）。",
        "Timeout for one battle, in seconds.",
    ),
    "trainingReserve": (
        "保留不参与历练的精力（0–240）。大于 0 时每场结算后不点「再来一次」，"
        "而是退回世界界面并重新进入历练列表读取实际余额，再决定是否继续；"
        "余额等于预留值时不入场。0 表示保持原有行为。",
        "Stamina kept out of training (0–240). When above zero, each verified receipt "
        "exits through the world HUD and re-reads the actual balance from the training "
        "list instead of using Retry. A balance equal to the reserve never enters. "
        "0 keeps the previous behaviour.",
    ),
    "trainingQueueEnabled": (
        "按顺序执行多个历练条目。开启后，上方的副本分类、具体副本、模式和目标轮数不参与队列；"
        "领奖倍率、预留精力与战斗超时对整队生效。某项未按计划完成、扣费待人工核对、"
        "窗口失焦或手动停止时，整队停止。",
        "Run several training entries in order. When enabled, the category, dungeon, mode and "
        "run count above do not apply to the queue; the reward multiplier, reserved stamina "
        "and combat timeout apply to the whole queue. The queue stops when an entry does not "
        "finish as requested, a claim needs manual review, focus is lost or the task is stopped.",
    ),
    "trainingQueueList": (
        "按顺序编辑队列条目。每条包含分类、副本与 1–8 场，最多 8 条，可以重复添加。"
        "整队共用同一份精力预算与预留；结果不明或余额不够开下一场时停止。"
        "无法直达且尚未发出任何输入时，按返回键返回世界并尝试下一条。",
        "Edit the ordered queue entries. Each entry is a category, a dungeon and 1–8 runs; "
        "up to 8 entries are allowed and duplicates are fine. Every entry shares the same "
        "stamina budget and reserve; the queue stops when a result is uncertain or the "
        "balance cannot pay for another run. A dungeon that cannot be entered directly is "
        "closed with the Back key and skipped only while no input has been sent for it.",
    ),
}

_GOAL_MATERIAL_HELP = (
    "选择培养目标页上要刷取的材料分类（通用材料、阅历材料或手法钻研材料）。"
    "任务会读取该分类下消耗体力的副本并自动排除不消耗体力的任务。",
    "Material category to farm on the training-goal page (通用材料, 阅历材料 or "
    "手法钻研材料). The task reads the stamina-consuming dungeon under that category "
    "and excludes tasks that cost no stamina.",
)


def _sync_enabled(widget, enabled: bool) -> None:
    enabled = bool(enabled)
    if widget.isEnabled() != enabled:
        widget.setEnabled(enabled)


def _sync_visible(widget, visible: bool) -> None:
    visible = bool(visible)
    if widget.isHidden() == visible:
        widget.setVisible(visible)


def _set_option_notes(combo: AnnotatedComboBox, values) -> None:
    for index, value in enumerate(values):
        note = training_options.option_note(value)
        combo.set_option_note(index, _tr(*note) if note else "")


class DailyTrainingOptions(QWidget):
    """Edit the existing AutoDailyTask training keys, without touching the game.

    The task remains the sole authority for validation and execution.  This
    panel only mirrors its values and reports edits so the page can refresh
    its Start gating and lock state.
    """

    value_changed = Signal()

    def __init__(self, config=None, parent=None, ledger: PendingChargeLedger | None = None):
        super().__init__(parent)
        self.setObjectName("dailyTrainingOptions")
        self._config = config if config is not None else {}
        self._ledger = ledger if ledger is not None else default_ledger()
        self._loading = False
        self._editing = False
        self._lock_reason = ""
        self._build_ui()
        self.reload()

    def _build_ui(self) -> None:
        form = QFormLayout(self)
        form.setContentsMargins(0, 8, 0, 8)
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(8)
        self.form = form
        self._note_text = _tr(
            "实际运行将按所选副本、模式和倍率消耗体力并领取奖励；只读预览不执行历练。",
            "A real run uses stamina and claims rewards for the selected dungeon, "
            "mode and multiplier; Read-only preview skips training.",
        )
        self._help_tips: list[tuple[HelpCue, str]] = []
        self._row_titles: dict[QWidget, QWidget] = {}
        self._cues: dict[QWidget, HelpCue] = {}
        self._row_labels: dict[QWidget, QLabel] = {}

        self.category_combo = AnnotatedComboBox(parent=self)
        self.category_combo.setObjectName("trainingDungeonCategory")
        self.category_combo.setAccessibleName(_tr("历练副本分类", "Training dungeon category"))
        categories = list(training_options.TRAINING_DUNGEON_CATEGORIES)
        self.category_combo.addItems(categories)
        _set_option_notes(self.category_combo, categories)
        self.category_combo.currentIndexChanged.connect(self._on_category_changed)
        self._add_help_row(form, _tr("副本分类", "Category"), self.category_combo)

        self.dungeon_combo = AnnotatedComboBox(parent=self)
        self.dungeon_combo.setObjectName("trainingDungeon")
        self.dungeon_combo.setAccessibleName(_tr("具体副本", "Training dungeon"))
        self.dungeon_combo.currentIndexChanged.connect(self._on_dungeon_changed)
        self._add_help_row(form, _tr("具体副本", "Dungeon"), self.dungeon_combo)

        self.mode_combo = ComboBox(parent=self)
        self.mode_combo.setObjectName("trainingMode")
        self.mode_combo.setAccessibleName(_tr("历练模式", "Training mode"))
        for value, zh, en in _MODE_OPTIONS:
            self.mode_combo.addItem(_tr(zh, en), value)
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        self._add_help_row(form, _tr("历练模式", "Mode"), self.mode_combo)

        self.runs_input = NumberBox(
            training_options.TRAINING_RUNS_DEFAULT,
            training_options.TRAINING_RUNS_MIN,
            training_options.TRAINING_RUNS_MAX,
            1, 0, self,
        )
        self.runs_input.setObjectName("trainingRuns")
        self.runs_input.setAccessibleName(_tr("目标完成轮数", "Runs to complete"))
        self.runs_input.valueChanged.connect(self._on_runs_changed)
        self._add_help_row(form, _tr("目标轮数", "Runs"), self.runs_input)

        self.queue_checkbox = QCheckBox(_tr("按队列执行", "Run as queue"), self)
        self.queue_checkbox.setObjectName("trainingQueueEnabled")
        self.queue_checkbox.setAccessibleName(_tr("启用历练队列", "Enable training queue"))
        self.queue_checkbox.stateChanged.connect(self._on_queue_enabled_changed)
        self._add_help_row(form, _tr("历练队列", "Training queue"), self.queue_checkbox)

        queue_row = QWidget(self)
        queue_row.setObjectName("trainingQueueList")
        queue_layout = QHBoxLayout(queue_row)
        queue_layout.setContentsMargins(0, 0, 0, 0)
        queue_layout.setSpacing(8)
        self.queue_summary = Label("", "secondary", queue_row, word_wrap=True)
        self.queue_summary.setObjectName("trainingQueueSummary")
        self.queue_button = Button(
            _tr("编辑队列…", "Edit queue…"), variant="subtle", size="small", parent=queue_row)
        self.queue_button.setObjectName("trainingQueueButton")
        self.queue_button.setAccessibleName(_tr("编辑历练队列", "Edit training queue"))
        self.queue_button.clicked.connect(self._edit_queue)
        queue_layout.addWidget(self.queue_summary, 1)
        queue_layout.addWidget(self.queue_button, 0)
        self.queue_row = queue_row
        self._add_help_row(form, _tr("队列条目", "Queue entries"), self.queue_row)

        self.multiplier_combo = ComboBox(parent=self)
        self.multiplier_combo.setObjectName("trainingMultiplier")
        self.multiplier_combo.setAccessibleName(_tr("领奖倍率", "Claim multiplier"))
        multiplier_labels = {
            "Auto": ("自动", "Auto"),
            "1x": ("单倍", "1×"),
            "2x": ("双倍", "2×"),
        }
        for value in training_options.TRAINING_CLAIM_MULTIPLIERS:
            zh, en = multiplier_labels[value]
            self.multiplier_combo.addItem(_tr(zh, en), value)
        self.multiplier_combo.currentIndexChanged.connect(self._on_multiplier_changed)
        self._add_help_row(form, _tr("领奖倍率", "Rewards"), self.multiplier_combo)

        self.reserve_input = NumberBox(
            training_options.TRAINING_RESERVED_STAMINA_DEFAULT,
            training_options.TRAINING_RESERVED_STAMINA_MIN,
            training_options.TRAINING_RESERVED_STAMINA_MAX,
            5, 0, self,
        )
        self.reserve_input.setObjectName("trainingReserve")
        self.reserve_input.setAccessibleName(_tr("预留精力", "Reserved stamina"))
        self.reserve_input.valueChanged.connect(self._on_reserve_changed)
        self._add_help_row(form, _tr("预留精力", "Reserve"), self.reserve_input)

        self.timeout_input = NumberBox(
            int(training_options.TRAINING_COMBAT_TIMEOUT_DEFAULT),
            training_options.TRAINING_COMBAT_TIMEOUT_MIN,
            training_options.TRAINING_COMBAT_TIMEOUT_MAX,
            30, 0, self,
        )
        self.timeout_input.setObjectName("trainingTimeout")
        self.timeout_input.setAccessibleName(_tr("单场战斗超时（秒）", "Combat timeout in seconds"))
        self.timeout_input.valueChanged.connect(self._on_timeout_changed)
        self._add_help_row(form, _tr("战斗超时（秒）", "Combat timeout (s)"), self.timeout_input)

        self.note = Label(
            self._note_text,
            "secondary", self, word_wrap=True,
        )
        form.addRow("", self.note)
        self.note.hide()

        self.pending_label = Label("", "secondary", self, word_wrap=True)
        self.pending_label.setObjectName("trainingPendingStatus")
        self.pending_button = Button(
            _tr("待核记录", "Pending records"),
            variant="subtle", size="small", parent=self,
        )
        self.pending_button.setObjectName("trainingPendingButton")
        self.pending_button.clicked.connect(self._open_pending_review)
        pending_row = QWidget(self)
        pending_row.setObjectName("trainingPendingRow")
        pending_layout = QHBoxLayout(pending_row)
        pending_layout.setContentsMargins(0, 0, 0, 0)
        pending_layout.setSpacing(8)
        pending_layout.addWidget(self.pending_label, 1)
        pending_layout.addWidget(self.pending_button, 0)
        form.addRow("", pending_row)
        self.pending_row = pending_row

    def refresh_pending_status(self) -> None:
        """Show whether a charge record is blocking the next training claim."""
        snapshot = self._ledger.snapshot()
        count = len(snapshot.pending)
        if snapshot.corrupt:
            self.pending_label.setText(_tr(
                "待核记录文件无法读取，历练领取已暂停。请先修复或恢复该文件，不要直接删除。",
                "The pending-record file cannot be read, so training claims are paused. "
                "Repair or restore that file; do not delete it.",
            ))
            self.pending_button.setText(_tr("处理待核记录…", "Review pending records…"))
            pending_help = _tr(
                "打开待核记录窗口查看损坏文件的信息与保留的副本路径。",
                "Open the pending-record window for the damaged file's details and preserved copy path.",
            )
        elif count:
            self.pending_label.setText(_tr(
                f"{count} 条待核记录，历练领取已暂停；请进入游戏核对后逐条归档。",
                f"{count} pending record(s); training claims are paused. "
                "Check in game and archive each one.",
            ))
            self.pending_button.setText(_tr(
                f"查看并归档（{count}）…", f"Review and archive ({count})…"))
            pending_help = _tr(
                "查看待核扣费记录，并在核对游戏内精力与奖励后逐条归档。"
                "归档只解除阻断，不会补记或恢复预算。",
                "Review pending charge records and archive them one by one after checking "
                "stamina and rewards in game. Archiving only clears the block; it does not "
                "restore the budget.",
            )
        else:
            self.pending_label.setText(_tr("没有待核记录。", "No pending records."))
            self.pending_button.setText(_tr("待核记录", "Pending records"))
            pending_help = _tr(
                "查看已归档的扣费记录。", "View archived charge records.")
        # Direct buttons stay silent on hover; the question-mark HelpCues are
        # the only controls that open explanatory cards. Keep the same text
        # available to screen readers without a hover tooltip.
        self.pending_button.setToolTip("")
        self.pending_button.setAccessibleName(
            f"{self.pending_button.text()}. {pending_help}")

    def _open_pending_review(self) -> None:
        dialog = PendingReviewDialog(self, ledger=self._ledger)
        dialog.records_changed.connect(self.refresh_pending_status)
        dialog.exec()
        self.refresh_pending_status()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh_pending_status()

    def _add_help_row(self, form: QFormLayout, title: str, widget: QWidget) -> None:
        """Put a question-mark icon beside a field label; only it opens help."""
        title_row = QWidget(self)
        title_row.setObjectName((widget.objectName() or "trainingField") + "TitleRow")
        title_line = QHBoxLayout(title_row)
        title_line.setContentsMargins(0, 0, 0, 0)
        title_line.setSpacing(5)
        label = QLabel(title, title_row)
        label.setBuddy(widget)
        cue = HelpCue(title_row)
        cue.setObjectName((widget.objectName() or "trainingField") + "Help")
        field_zh, field_en = _FIELD_HELP[widget.objectName()]
        tip = _tr(field_zh, field_en)
        cue.setToolTip(tip)
        cue.setAccessibleName(tip)
        cue.bind(title_row, label, widget)
        title_line.addWidget(label)
        title_line.addWidget(cue)
        title_line.addStretch(1)
        form.addRow(title_row, widget)
        self._row_titles[widget] = title_row
        self._cues[widget] = cue
        self._row_labels[widget] = label
        self._help_tips.append((cue, tip))

    def _sync_help_tips(self) -> None:
        follow = self.category_combo.currentText() == training_options.FOLLOW_GOAL
        for cue, field_tip in self._help_tips:
            if follow and cue is self._cues.get(self.dungeon_combo):
                field_tip = _tr(*_GOAL_MATERIAL_HELP)
            tip = merge_help(field_tip, self._lock_reason)
            cue.setToolTip(tip)
            cue.setAccessibleName(tip)

    def set_config(self, config) -> None:
        self._config = config if config is not None else {}
        self.reload()

    def set_editing_enabled(self, enabled: bool, reason: str = "") -> None:
        enabled = bool(enabled)
        lock_reason = "" if enabled else str(reason or "")
        if self._editing == enabled and self._lock_reason == lock_reason:
            self.refresh_pending_status()
            return
        self._editing = enabled
        self._lock_reason = lock_reason
        self.reload()

    def reload(self) -> None:
        if self._loading:
            return
        self._loading = True
        try:
            config = self._config
            category = config.get(training_options.TRAINING_DUNGEON_CATEGORY,
                                  training_options.NOT_SELECTED)
            if category not in training_options.TRAINING_DUNGEON_CATEGORIES:
                category = training_options.NOT_SELECTED
            category_index = max(0, self.category_combo.findText(category))
            if self.category_combo.currentIndex() != category_index:
                self.category_combo.setCurrentIndex(category_index)

            follow = category == training_options.FOLLOW_GOAL
            supported = category in training_options.PICKER_CATEGORIES
            if follow:
                dungeons = (training_options.GOAL_CHOOSE, *training_options.GOAL_MATERIALS)
                field_key = training_options.FOLLOW_GOAL
                placeholder = training_options.GOAL_CHOOSE
            else:
                dungeons = ((training_options.CHOOSE, *training_options.dungeons_in(category))
                            if supported else (training_options.CHOOSE,))
                field_key = category
                placeholder = training_options.CHOOSE
            desired_dungeons = list(dungeons)
            current_dungeons = [
                self.dungeon_combo.itemText(index)
                for index in range(self.dungeon_combo.count())
            ]
            # Reload also runs after every field edit.  Rebuilding an unchanged
            # combo would close its popup and make the form flicker.
            if current_dungeons != desired_dungeons:
                self.dungeon_combo.clear()
                self.dungeon_combo.addItems(desired_dungeons)
                _set_option_notes(self.dungeon_combo, desired_dungeons)
            selected_dungeon = (config.get(field_key, placeholder)
                                if follow or supported else placeholder)
            dungeon_index = self.dungeon_combo.findText(str(selected_dungeon))
            dungeon_index = max(0, dungeon_index)
            if self.dungeon_combo.currentIndex() != dungeon_index:
                self.dungeon_combo.setCurrentIndex(dungeon_index)

            mode = config.get("Training Mode", training_options.TRAINING_DEFAULTS["Training Mode"])
            mode_index = max(0, self.mode_combo.findData(mode))
            if self.mode_combo.currentIndex() != mode_index:
                self.mode_combo.setCurrentIndex(mode_index)
            multiplier = config.get(
                "Training Claim Multiplier",
                training_options.TRAINING_DEFAULTS["Training Claim Multiplier"],
            )
            multiplier_index = max(0, self.multiplier_combo.findData(multiplier))
            if self.multiplier_combo.currentIndex() != multiplier_index:
                self.multiplier_combo.setCurrentIndex(multiplier_index)
            runs = int(config.get(
                "Training Runs", training_options.TRAINING_DEFAULTS["Training Runs"]))
            if int(self.runs_input.value()) != runs:
                self.runs_input.setValue(runs)
            timeout = int(float(config.get(
                "Training Combat Timeout (s)",
                training_options.TRAINING_DEFAULTS["Training Combat Timeout (s)"],
            )))
            if int(self.timeout_input.value()) != timeout:
                self.timeout_input.setValue(timeout)
            reserve = int(config.get(
                training_options.TRAINING_RESERVED_STAMINA,
                training_options.TRAINING_RESERVED_STAMINA_DEFAULT,
            ))
            if int(self.reserve_input.value()) != reserve:
                self.reserve_input.setValue(reserve)
            queue_enabled = training_queue.enabled(config)
            if self.queue_checkbox.isChecked() != queue_enabled:
                self.queue_checkbox.setChecked(queue_enabled)
            self.queue_summary.setText(self._queue_summary_text(config, queue_enabled))

            _sync_enabled(self.category_combo, self._editing and not queue_enabled)
            _sync_enabled(self.dungeon_combo,
                          self._editing and (follow or supported) and not queue_enabled)
            _sync_enabled(self.mode_combo, self._editing and not queue_enabled)
            fixed = mode == training_options.TRAINING_MODE_FIXED
            _sync_visible(self.runs_input, fixed)
            _sync_visible(self._row_titles[self.runs_input], fixed)
            _sync_enabled(self.runs_input, self._editing and fixed and not queue_enabled)
            _sync_enabled(self.multiplier_combo, self._editing)
            _sync_enabled(self.reserve_input, self._editing)
            _sync_enabled(self.timeout_input, self._editing)
            _sync_enabled(self.queue_checkbox, self._editing)
            _sync_enabled(self.queue_button, self._editing)
            self.note.setText(self._note_text)
            if follow:
                self._row_labels[self.dungeon_combo].setText(_tr("培养目标分类", "Goal material"))
                self.dungeon_combo.setAccessibleName(_tr("培养目标分类", "Goal material"))
            else:
                self._row_labels[self.dungeon_combo].setText(_tr("具体副本", "Dungeon"))
                self.dungeon_combo.setAccessibleName(_tr("具体副本", "Training dungeon"))
            self._sync_help_tips()
        finally:
            self._loading = False
        self.refresh_pending_status()

    def _commit(self, key: str, value) -> None:
        if self._loading or not self._editing:
            return
        if key in self._config and self._config[key] == value:
            return
        self._config[key] = value
        self.reload()
        self.value_changed.emit()

    def _on_category_changed(self, _index: int) -> None:
        self._commit(training_options.TRAINING_DUNGEON_CATEGORY,
                     str(self.category_combo.currentText()))

    def _on_dungeon_changed(self, _index: int) -> None:
        category = self.category_combo.currentText()
        if category in training_options.PICKER_CATEGORIES:
            self._commit(category, str(self.dungeon_combo.currentText()))
        elif category == training_options.FOLLOW_GOAL:
            self._commit(training_options.FOLLOW_GOAL, str(self.dungeon_combo.currentText()))

    def _on_mode_changed(self, _index: int) -> None:
        value = self.mode_combo.currentData()
        if value is not None:
            self._commit("Training Mode", str(value))

    def _on_runs_changed(self, value) -> None:
        self._commit("Training Runs", int(value))

    def _on_multiplier_changed(self, _index: int) -> None:
        value = self.multiplier_combo.currentData()
        if value is not None:
            self._commit("Training Claim Multiplier", str(value))

    def _on_timeout_changed(self, value) -> None:
        self._commit("Training Combat Timeout (s)", float(value))

    def _on_reserve_changed(self, value) -> None:
        self._commit(training_options.TRAINING_RESERVED_STAMINA, int(value))

    def _on_queue_enabled_changed(self, _state: int) -> None:
        self._commit(training_queue.TRAINING_QUEUE_ENABLED,
                     bool(self.queue_checkbox.isChecked()))

    def _queue_summary_text(self, config, queue_enabled: bool) -> str:
        try:
            items = training_queue.parse_queue(
                config.get(training_queue.TRAINING_QUEUE, []))
        except training_queue.QueueError:
            return _tr(
                "队列条目无效，请打开编辑器重新选择。",
                "The queue entries are invalid. Open the editor and choose them again.",
            )
        if not items:
            return _tr("队列为空，请添加条目。", "The queue is empty. Add entries.")
        numbered = "\n".join(
            f"{index}. {item.label}" for index, item in enumerate(items, 1))
        estimate = training_queue.estimate_queue(
            items, training_queue.policy_from_config(config))
        low, high = estimate.min_stamina, estimate.max_stamina
        span = f"{low}" if low == high else f"{low}–{high}"
        plan = _tr(
            "预计精力 {span}（{runs} 场；按每条都完成计划场数估算，实际以回执为准，不是上限）",
            "Estimated stamina {span} for {runs} planned run(s) if every entry finishes; "
            "actual receipts decide and this is not a cap.",
        ).format(span=span, runs=estimate.planned_runs)
        prefix = "" if queue_enabled else _tr("未启用。已配置：", "Off. Configured: ") + "\n"
        return prefix + numbered + "\n" + plan

    def _edit_queue(self) -> None:
        if not self._editing:
            return
        invalid = False
        try:
            items = training_queue.parse_queue(
                self._config.get(training_queue.TRAINING_QUEUE, []))
        except training_queue.QueueError:
            items = ()
            invalid = True
        dialog = TrainingQueueDialog(
            self, items=items, invalid=invalid,
            policy=training_queue.policy_from_config(self._config))
        if dialog.exec():
            self._apply_queue_items(dialog.items())

    def _apply_queue_items(self, items) -> None:
        if not self._editing:
            return
        try:
            selected = training_queue.to_config(list(items))
        except training_queue.QueueError:
            return
        self._commit(training_queue.TRAINING_QUEUE, selected)
