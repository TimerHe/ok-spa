"""Dedicated Daily Tasks page, laid out like ok-nte's Daily Routine panel.

The page only coordinates the existing AutoDailyTask with ok-script's own
``start_task`` / ``stop_task`` helpers.  The game work and all fail-closed
checks remain in the task; this file is only the compact checklist UI.
"""
from __future__ import annotations

from PySide6.QtCore import QSignalBlocker, Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox, QFrame, QHBoxLayout, QScrollArea, QSizePolicy, QVBoxLayout, QWidget,
)

from ok import og
from ok.ui.qt.Communicate import communicate
from ok.ui.qt.kit import Button, Card, Label, icon as kit_icon
from ok.ui.qt.kit.theme import theme
from ok.ui.qt.tasks.tasks_page import start_pending, start_task, stop_task
from ok.ui.qt.widget.CustomTab import CustomTab
from src.daily_plan import (
    DAILY_STEPS, DEFAULT_PLAN_ORDER, ORDER_KEY,
    PLAN_VERSION, STEP_CONFIG_KEYS, VERSION_KEY, enabled_steps,
)
from src.daily_plan_panel import DailyPlanPanel, DailyOverviewRow, Separator, _tr
from src.daily_gift_panel import DailyGiftOptions
from src.daily_training_panel import DailyTrainingOptions
from src.game_close import CLOSE_AFTER_DAILY_KEY
from src.task_icons import task_icon
from src import training_options, training_queue
from src.ui_dialogs import confirm_dialog as _confirm_dialog
from src.ui_polish import config_has_changes


_PLAN_KEYS = (*STEP_CONFIG_KEYS, ORDER_KEY)


def _sync_enabled(widget, enabled: bool) -> None:
    enabled = bool(enabled)
    if widget.isEnabled() != enabled:
        widget.setEnabled(enabled)


def _sync_visible(widget, visible: bool) -> None:
    visible = bool(visible)
    if widget.isHidden() == visible:
        widget.setVisible(visible)


def _sync_text(widget, text: str) -> None:
    if widget.text() != text:
        widget.setText(text)


def _sync_tooltip(widget, text: str) -> None:
    if widget.toolTip() != text:
        widget.setToolTip(text)


def _default_display_config() -> dict:
    config = {step.config_key: step.default_enabled for step in DAILY_STEPS}
    config.update({
        ORDER_KEY: list(DEFAULT_PLAN_ORDER),
        VERSION_KEY: PLAN_VERSION,
        training_options.TRAINING_DUNGEON_CATEGORY: training_options.NOT_SELECTED,
    })
    config.update(training_options.TRAINING_DEFAULTS)
    config.update(training_queue.TRAINING_QUEUE_DEFAULTS)
    config[training_options.FOLLOW_GOAL] = training_options.GOAL_CHOOSE
    for category in training_options.SUPPORTED_CATEGORIES:
        config[category] = training_options.CHOOSE
    return config


class DailyTasksPage(CustomTab):
    """A focused one-click daily checklist mounted as a Game-section tab."""

    icon = task_icon("daily")
    add_after_default_tabs = True

    @property
    def name(self):
        return "Daily Tasks"

    def __init__(self):
        super().__init__()
        self._task = None
        self._plan: DailyPlanPanel | None = None
        self._disposed = False
        self._syncing_select_all = False
        self._syncing_read_only = False
        self._syncing_close_game = False

        self._build_ui()
        self._apply_theme()
        theme.changed.connect(self._apply_theme)

        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._refresh)
        self._signals = (
            communicate.task,
            communicate.task_done,
            communicate.task_list_updated,
            communicate.executor_exclusive,
            communicate.executor_paused,
        )
        for signal in self._signals:
            signal.connect(self._on_task_event)
        self._refresh()

    # -- construction ---------------------------------------------------------
    def _build_ui(self) -> None:
        self.content = QWidget(self.view)
        self.content.setObjectName("dailyTasksContent")
        self.content.setSizePolicy(QSizePolicy.Policy.Expanding,
                                   QSizePolicy.Policy.Expanding)
        self.vBoxLayout.addWidget(self.content, 1)
        root = QVBoxLayout(self.content)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        body = QWidget(self.content)
        self.body = body
        body_layout = QHBoxLayout(body)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(16)
        body.setMinimumHeight(430)
        root.addWidget(body, 1)

        # Left: a compact parent row and its reorderable routine steps.
        self.list_card = Card(body)
        self.list_card.setSizePolicy(QSizePolicy.Policy.Expanding,
                                     QSizePolicy.Policy.Expanding)
        left = QVBoxLayout(self.list_card)
        left.setContentsMargins(8, 10, 8, 10)
        left.setSpacing(6)
        self.overview_row = DailyOverviewRow(self.list_card)
        self.overview_row.picked.connect(self._on_overview_picked)
        left.addWidget(self.overview_row)
        left.addWidget(Separator(self.list_card, spacing=10))

        self.task_scroll = QScrollArea(self.list_card)
        self.task_scroll.setObjectName("dailyRoutineListScroll")
        self.task_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.task_scroll.setWidgetResizable(True)
        self.task_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.task_scroll.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.task_scroll.setStyleSheet(
            "QScrollArea#dailyRoutineListScroll { background: transparent; border: none; }"
        )
        self.task_scroll.viewport().setAutoFillBackground(False)
        self.task_scroll.viewport().setAttribute(
            Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.plan_host = QWidget(self.task_scroll)
        self.plan_host.setObjectName("dailyRoutineListHost")
        self.plan_host.setStyleSheet(
            "QWidget#dailyRoutineListHost { background: transparent; }"
        )
        self.plan_host_layout = QVBoxLayout(self.plan_host)
        self.plan_host_layout.setContentsMargins(0, 0, 0, 0)
        self.plan_host_layout.setSpacing(0)
        self.task_scroll.setWidget(self.plan_host)
        left.addWidget(self.task_scroll, 1)
        body_layout.addWidget(self.list_card, 1)

        # Right: the selected step's explanation and the settings it needs.
        self.detail_card = Card(body)
        self.detail_card.setSizePolicy(QSizePolicy.Policy.Expanding,
                                       QSizePolicy.Policy.Expanding)
        detail = QVBoxLayout(self.detail_card)
        detail.setContentsMargins(28, 24, 28, 18)
        detail.setSpacing(10)

        self.detail_title = Label(_tr("日常任务", "Daily Tasks"), "title", self.detail_card)
        detail.addWidget(self.detail_title)
        self.detail_description = Label("", "secondary", self.detail_card, word_wrap=True)
        self.detail_description.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        detail.addWidget(self.detail_description)
        self.training_panel = DailyTrainingOptions(
            _default_display_config(), self.detail_card,
        )
        self.training_panel.value_changed.connect(self._on_training_changed)
        self.training_panel.hide()
        detail.addWidget(self.training_panel)
        self.gift_panel = DailyGiftOptions(self.detail_card)
        self.gift_panel.hide()
        detail.addWidget(self.gift_panel)
        detail.addStretch(1)

        self.read_only_checkbox = QCheckBox(
            _tr("只读预览（不领取、不执行历练）",
                "Read-only preview (no claims or training)"),
            self.detail_card,
        )
        self.read_only_checkbox.setObjectName("dailyReadOnlyPreview")
        self.read_only_checkbox.stateChanged.connect(self._on_read_only_changed)
        detail.addWidget(self.read_only_checkbox)
        self.close_game_checkbox = QCheckBox(
            _tr("日常全部完成后关闭游戏",
                "Close the game after all daily steps finish"),
            self.detail_card,
        )
        self.close_game_checkbox.setObjectName("dailyCloseGameAfterRun")
        self.close_game_checkbox.stateChanged.connect(self._on_close_game_changed)
        detail.addWidget(self.close_game_checkbox)
        detail.addWidget(Separator(self.detail_card, spacing=8))
        self.action_bar = QFrame(self.detail_card)
        self.action_bar.setObjectName("dailyActionBar")
        self.action_bar.setFixedHeight(48)
        bar = QHBoxLayout(self.action_bar)
        bar.setContentsMargins(0, 4, 0, 4)
        bar.setSpacing(8)
        self.select_all_checkbox = QCheckBox(_tr("全选", "Select all"), self.action_bar)
        self.select_all_checkbox.setTristate(True)
        self.select_all_checkbox.setEnabled(False)
        self.select_all_checkbox.stateChanged.connect(self._on_select_all)
        self.reset_button = Button(
            _tr("恢复默认", "Reset"), icon="reset", variant="subtle",
            size="small", parent=self.action_bar,
        )
        self.reset_button.clicked.connect(self._on_reset_plan)
        self.stop_button = Button(
            _tr("停止", "Stop"), icon="stop", variant="secondary",
            parent=self.action_bar,
        )
        self.run_button = Button(
            _tr("开始", "Start"), icon="play", variant="primary",
            parent=self.action_bar,
        )
        self.stop_button.clicked.connect(self._on_stop)
        self.run_button.clicked.connect(self._on_run)
        bar.addWidget(self.select_all_checkbox)
        bar.addWidget(self.reset_button)
        bar.addStretch(1)
        bar.addWidget(self.stop_button)
        bar.addWidget(self.run_button)
        detail.addWidget(self.action_bar)
        body_layout.addWidget(self.detail_card, 2)

        self._replace_plan(None)

    # -- theme ---------------------------------------------------------------
    def _apply_theme(self, *_args) -> None:
        self.overview_row.calendar.setPixmap(
            kit_icon("calendar", "text_secondary", 1.75).pixmap(20, 20)
        )

    # -- task resolution ------------------------------------------------------
    def _executor(self):
        executor = self.executor if self.executor is not None else getattr(og, "executor", None)
        return executor

    def _resolve_task(self):
        executor = self._executor()
        if executor is None:
            return None
        getter = getattr(executor, "get_task_by_class", None)
        if not callable(getter):
            return None
        from src.tasks.AutoDailyTask import AutoDailyTask

        try:
            return getter(AutoDailyTask)
        except Exception as error:  # task registry may be mid-reload
            self.logger.warning(f"Could not resolve AutoDailyTask: {error}")
            return None

    def _replace_plan(self, task) -> None:
        if self._plan is not None:
            for signal, slot in (
                (self._plan.value_changed, self._on_plan_changed),
                (self._plan.step_selected, self._on_plan_selected),
            ):
                try:
                    signal.disconnect(slot)
                except (RuntimeError, TypeError):
                    pass
            self.plan_host_layout.removeWidget(self._plan)
            self._plan.setParent(None)
            self._plan.deleteLater()
            self._plan = None
        config = task.config if task is not None else _default_display_config()
        self._plan = DailyPlanPanel(
            config, task, self.plan_host, show_heading=False,
        )
        self._plan.value_changed.connect(self._on_plan_changed)
        self._plan.step_selected.connect(self._on_plan_selected)
        self.plan_host_layout.addWidget(self._plan)
        self.training_panel.set_config(config)
        self.gift_panel.set_config(config)

    @staticmethod
    def _is_pending(task) -> bool:
        try:
            return bool(start_pending(task))
        except Exception:
            return False

    def _is_busy(self, task) -> bool:
        if task is None:
            return False
        return bool(
            getattr(task, "enabled", False)
            or getattr(task, "running", False)
            or self._is_pending(task)
        )

    def _effective_steps(self) -> list:
        if self._plan is None:
            return []
        return enabled_steps(self._plan.config)

    def _runnable_steps(self) -> list:
        """Steps which this run will actually attempt under the run options."""
        steps = self._effective_steps()
        if self._plan is not None and self._plan.config.get(
                "Read Only (No Claim)", True):
            return [step for step in steps if step.group == "estate"]
        return steps

    def _plan_is_dirty(self, task) -> bool:
        if task is None:
            return False
        return config_has_changes(task.config, task.default_config, list(_PLAN_KEYS))

    def _training_selection_missing(self, task) -> bool:
        """Whether a real (non-preview) run would try training without a valid choice."""
        if task is None or self._plan is None:
            return False
        config = self._plan.config
        if (config.get("Read Only (No Claim)", True)
                or not config.get("Run Auto Training", False)):
            return False
        if training_queue.enabled(config):
            try:
                return not training_queue.read(config)
            except training_queue.QueueError:
                return True
        return training_options.selection(config) is None

    def _selected_step(self, task=None):
        task = self._task if task is None else task
        if task is None or self._plan is None or not self._plan.selected_step_id:
            return None
        row = self._plan.rows.get(self._plan.selected_step_id)
        return row.step if row is not None else None

    # -- state ---------------------------------------------------------------
    def _on_task_event(self, *_args) -> None:
        self._refresh()

    def _on_overview_picked(self, *_args) -> None:
        if self._plan is not None:
            self._plan.select_step(None)

    def _on_plan_selected(self, *_args) -> None:
        self._refresh()

    def _refresh(self) -> None:
        if self._disposed:
            return
        task = self._resolve_task()
        if task is not self._task:
            self._task = task
            self._replace_plan(task)
        plan = self._plan
        if plan is None:
            return
        paused = bool(task is not None and getattr(task, "paused", False))
        busy = self._is_busy(task)
        editing = task is not None and not busy
        if task is None:
            lock_reason = _tr("尚未找到日常任务，暂时不能调整。",
                              "The daily task is not available yet.")
        else:
            lock_reason = _tr(
                "任务运行时计划已锁定；停止后可调整下一轮。",
                "The plan is locked while the task runs. Stop it to edit the next run.",
            )
        plan.set_editing_enabled(editing, lock_reason)
        self.training_panel.set_editing_enabled(editing, lock_reason)
        _sync_enabled(self.gift_panel, editing)
        plan.update_results(task.info if task is not None else {})
        read_only = bool(plan.config.get("Read Only (No Claim)", True))
        if self.read_only_checkbox.isChecked() != read_only:
            self._syncing_read_only = True
            try:
                blocker = QSignalBlocker(self.read_only_checkbox)
                self.read_only_checkbox.setChecked(read_only)
                del blocker
            finally:
                self._syncing_read_only = False
        _sync_enabled(self.read_only_checkbox, editing)
        _sync_tooltip(
            self.read_only_checkbox,
            lock_reason if not editing else _tr(
                "开启时只核对城市地产，不领取奖励也不执行自动历练。",
                "When checked, only City Estate is checked; no rewards are claimed and Auto Training is skipped.",
            ),
        )
        close_game = bool(plan.config.get(CLOSE_AFTER_DAILY_KEY, False))
        if self.close_game_checkbox.isChecked() != close_game:
            self._syncing_close_game = True
            try:
                blocker = QSignalBlocker(self.close_game_checkbox)
                self.close_game_checkbox.setChecked(close_game)
                del blocker
            finally:
                self._syncing_close_game = False
        _sync_enabled(self.close_game_checkbox, editing)
        _sync_tooltip(
            self.close_game_checkbox,
            lock_reason if not editing else _tr(
                "默认关闭。开启后仅在整轮日常完成并确认回到世界 HUD 时，"
                "向本次 ok-spa 启动的游戏进程发送正常关闭请求；"
                "不会触碰此前已在运行的游戏，强制结束仍在任务详细设置中单独开启。",
                "Off by default. When enabled, only after the whole daily run completes "
                "and the world HUD is confirmed does this ok-spa run ask the game process "
                "it started to close normally. A game that was already running is never "
                "touched; force termination remains a separate advanced task setting.",
            ),
        )

        enabled_count = len(self._effective_steps())
        if enabled_count == len(DAILY_STEPS):
            select_all_state = Qt.CheckState.Checked
        elif enabled_count == 0:
            select_all_state = Qt.CheckState.Unchecked
        else:
            select_all_state = Qt.CheckState.PartiallyChecked
        if self.select_all_checkbox.checkState() != select_all_state:
            self._syncing_select_all = True
            try:
                blocker = QSignalBlocker(self.select_all_checkbox)
                self.select_all_checkbox.setCheckState(select_all_state)
                del blocker
            finally:
                self._syncing_select_all = False
        _sync_enabled(self.select_all_checkbox, editing)

        _sync_enabled(
            self.reset_button,
            task is not None and not busy and self._plan_is_dirty(task),
        )

        executor = self._executor()
        exclusive_owner = getattr(executor, "exclusive_owner", None)
        can_run = (
            task is not None
            and not exclusive_owner
            and (paused or (
                not busy and bool(self._runnable_steps())
                and not self._training_selection_missing(task)
            ))
        )
        can_stop = task is not None and busy
        _sync_enabled(self.run_button, can_run)
        _sync_enabled(self.stop_button, can_stop)
        _sync_text(
            self.run_button,
            _tr("继续", "Resume") if paused else _tr("开始", "Start"),
        )
        if task is None:
            run_tip = _tr("日常任务尚未就绪。", "The daily task is not ready yet.")
        elif exclusive_owner:
            run_tip = _tr("另一个独占任务正在使用自动化，结束后才能启动日常任务。",
                          "Another exclusive task owns automation. Run daily after it finishes.")
        elif paused:
            run_tip = _tr("继续执行已暂停的日常计划。", "Resume the paused daily run.")
        elif not self._runnable_steps():
            read_only = bool(self._plan is not None and self._plan.config.get(
                "Read Only (No Claim)", True))
            if read_only and self._effective_steps():
                run_tip = _tr(
                    "只读模式只会核对城市地产；请先开启城市地产，或关闭只读选项。",
                    "Read Only checks only the City Estate step. Turn that step on, or "
                    "switch off Read Only.",
                )
            else:
                run_tip = _tr("没有启用的步骤。打开至少一个开关后再运行。",
                              "No steps are enabled. Switch one on before running.")
        elif busy:
            run_tip = _tr("任务正在启动、排队或运行中。",
                          "The task is starting, queued, or running.")
        elif self._plan is not None and self._plan.config.get(
                "Read Only (No Claim)", True):
            run_tip = _tr("只读预览只核对城市地产，不领取奖励，也不执行历练。",
                          "Read-only preview checks City Estate only; no rewards or training.")
        elif self._training_selection_missing(task):
            if self._plan is not None and training_queue.enabled(self._plan.config):
                run_tip = _tr(
                    "已启用历练队列，但队列为空或条目无效。请打开「编辑队列…」添加有效条目。",
                    "The training queue is on but empty or invalid. Open Edit queue and "
                    "add valid entries.",
                )
            else:
                run_tip = _tr(
                    "已启用自动历练，但还没选好副本。请选择副本分类和具体副本。",
                    "Auto Training is on but no dungeon is ready. Choose a category and dungeon.",
                )
        else:
            run_tip = _tr("按当前顺序运行已启用的步骤。",
                          "Run the enabled steps in their saved order.")
        _sync_tooltip(self.run_button, run_tip)
        _sync_tooltip(
            self.stop_button,
            _tr("停止当前日常任务。", "Stop the current daily task.")
            if can_stop else _tr("当前没有运行中的日常任务。",
                                 "No daily task is running."),
        )
        self._refresh_detail(task)

    def _on_select_all(self, state) -> None:
        if self._syncing_select_all or self._plan is None:
            return
        task = self._task
        if task is None or self._is_busy(task):
            return
        desired = Qt.CheckState(state) == Qt.CheckState.Checked
        for step in DAILY_STEPS:
            task.config[step.config_key] = desired
        self._plan.reload()
        self._refresh()

    def _refresh_detail(self, task) -> None:
        selected = self._selected_step(task)
        _sync_visible(
            self.training_panel,
            selected is not None and selected.id == "training",
        )
        _sync_visible(self.gift_panel, selected is not None and selected.id == "gifts")
        overview_selected = selected is None
        if bool(self.overview_row.property("selected")) != overview_selected:
            self.overview_row.set_selected(overview_selected)
        if selected is None:
            _sync_text(self.detail_title, _tr("日常任务", "Daily Tasks"))
            _sync_text(self.detail_description, _tr(
                "按自己的顺序勾选并安排每天要执行的步骤。拖动左侧手柄调整先后，"
                "点击一行查看说明；更改会自动保存。",
                "Choose and arrange the steps for your daily routine. Drag the handle "
                "to reorder, click a row for details; changes save automatically.",
            ))
            return
        row = self._plan.rows[selected.id]
        _sync_text(self.detail_title, row.title)
        _sync_text(self.detail_description, row.help_text)

    # -- actions -------------------------------------------------------------
    def _on_run(self) -> None:
        task = self._task
        if task is None or self._is_busy(task) and not getattr(task, "paused", False):
            return
        self.run_button.setEnabled(False)
        try:
            start_task(task, self)
        except Exception as error:
            self.logger.warning(f"Could not start AutoDailyTask: {error}")
        self._refresh()

    def _on_stop(self) -> None:
        task = self._task
        if task is None or not self._is_busy(task):
            return
        self.stop_button.setEnabled(False)
        try:
            stop_task(task)
        except Exception as error:
            self.logger.warning(f"Could not stop AutoDailyTask: {error}")
        self._refresh()

    def _on_plan_changed(self, key=None) -> None:
        # Turning training on is not enough to run it: its dungeon choices must
        # be configured.  Reveal those controls immediately instead of leaving
        # the user with a disabled Start button and no indication of what to do.
        # Turning it off (or changing another step) leaves the current detail
        # selection alone.
        if key in ("Run Auto Training", "Send Partner Gifts") and self._plan is not None:
            config = self._plan.config
            if config.get(key, False):
                self._plan.select_step("training" if key == "Run Auto Training" else "gifts")
            else:
                self._refresh()
            return
        self._refresh()

    def _on_training_changed(self) -> None:
        self._refresh()

    def _on_read_only_changed(self, state) -> None:
        if self._syncing_read_only or self._plan is None:
            return
        task = self._task
        if task is None or self._is_busy(task):
            return
        self._plan.config["Read Only (No Claim)"] = (
            Qt.CheckState(state) == Qt.CheckState.Checked
        )
        self._refresh()

    def _on_close_game_changed(self, state) -> None:
        if self._syncing_close_game or self._plan is None:
            return
        task = self._task
        if task is None or self._is_busy(task):
            return
        self._plan.config[CLOSE_AFTER_DAILY_KEY] = (
            Qt.CheckState(state) == Qt.CheckState.Checked
        )
        self._refresh()

    def _on_reset_plan(self) -> None:
        task = self._task
        if task is None or self._plan is None or self._is_busy(task):
            return
        if not self._plan_is_dirty(task):
            return
        if not _confirm_dialog(
            self,
            _tr("恢复默认日常计划", "Reset daily plan"),
            _tr(
                "把八个步骤的开关和执行顺序恢复为默认值？"
                "只读、完成后关闭游戏、历练和同谋赠礼的详细设置不会改变。",
                "Restore the eight step switches and their order to defaults? "
                "Read Only, post-daily shutdown, training and partner gift settings stay unchanged.",
            ),
            _tr("恢复默认", "Reset"),
        ):
            return
        for step in DAILY_STEPS:
            task.config[step.config_key] = step.default_enabled
        task.config[ORDER_KEY] = list(DEFAULT_PLAN_ORDER)
        self._plan.reload()
        self._refresh()

    # -- lifecycle -----------------------------------------------------------
    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._refresh()
        if not self._disposed:
            self._timer.start()

    def hideEvent(self, event) -> None:
        self._timer.stop()
        super().hideEvent(event)

    def dispose(self) -> None:
        """Release the timer and EventBus callbacks (safe to call twice)."""
        if self._disposed:
            return
        self._disposed = True
        self._timer.stop()
        for signal in self._signals:
            try:
                signal.disconnect(self._on_task_event)
            except (RuntimeError, TypeError):
                pass
        try:
            theme.changed.disconnect(self._apply_theme)
        except (RuntimeError, TypeError):
            pass
