"""Checklist-style, reorderable daily steps used by the Daily Tasks page.

The visual grammar follows ok-nte's Daily Routine page: compact rows with a
drag handle and a small checkbox, a selected-row tint, and an inline drag
placeholder.  The panel edits only the public daily task config through
:mod:`src.daily_plan`; the runners remain unaware of the UI.
"""
from __future__ import annotations

from PySide6.QtCore import QEvent, QPoint, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QFrame, QGraphicsOpacityEffect,
    QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget,
)

from ok.ui.qt.kit.labels import Label
from ok.ui.qt.kit.theme import rgba, set_style_property, theme
from src import gift_plan
from src.daily_plan import (
    DAILY_STEPS, DEFAULT_PLAN_ORDER, ORDER_KEY, DailyStep,
    migrate_plan, normalize_order, place_step, shift_step, step_reason_key,
    step_state_key, step_text,
)
from src.ui_text import tr as _tr


# Compact per-step outcome marks shown beside the title after (and during) a run.
# The colour token is resolved against the active theme on every render.
_RESULT_VIEWS = {
    "completed": ("✓", "success"),
    "failed": ("✗", "danger"),
    "blocked": ("✗", "danger"),
    "partial": ("!", "warning"),
    "stopped": ("✗", "warning"),
    "skipped": ("–", "text_tertiary"),
    "off": ("–", "text_tertiary"),
    "pending": ("·", "text_tertiary"),
    "running": ("…", "accent"),
}


def _result_tooltip(title: str, state: str, reason: str) -> str:
    """Return the hover explanation; raw runner details stay available verbatim."""
    reason = " ".join(str(reason or "").split())
    if state == "completed":
        detail = _tr("已完成。", "Completed.")
    elif state in ("failed", "blocked"):
        prefix = ("受阻原因：" if state == "blocked" else "失败原因：")
        prefix_en = ("Blocked: " if state == "blocked" else "Failed: ")
        detail = (_tr(prefix, prefix_en) + reason) if reason else _tr(
            "未记录详细原因。", "No details were recorded.",
        )
    elif state == "partial":
        detail = (_tr("部分完成：", "Partially completed: ") + reason) if reason else _tr(
            "部分步骤未能确认完成。", "Not every part could be confirmed.",
        )
    elif state == "stopped":
        detail = (_tr("运行已停止：", "Stopped: ") + reason) if reason else _tr(
            "本次运行已停止。", "This run was stopped.",
        )
    elif state == "skipped":
        detail = (_tr("已跳过：", "Skipped: ") + reason) if reason else _tr(
            "本次未执行。", "Not run in this pass.",
        )
    elif state == "off":
        detail = _tr("此步骤已停用。", "This step is off.")
    elif state == "pending":
        detail = _tr("等待本次运行。", "Waiting for this run.")
    elif state == "running":
        detail = _tr("正在执行此步骤。", "Running this step.")
    else:
        return ""
    return f"{title}\n{detail}"


def _result_color(token: str) -> str:
    if token == "accent":
        return theme.accent().name()
    return theme.color(token).name()


def _step_text(step_id: str) -> tuple[str, str, str, str]:
    """Compatibility wrapper; the table lives with the step metadata."""
    return step_text(step_id)


class _DragHandle(QWidget):
    """The six-dot handle; only dragging this handle reorders a step."""

    def __init__(self, step: DailyStep, panel: "DailyPlanPanel", parent=None):
        super().__init__(parent)
        self.step = step
        self._panel = panel
        self.press_position: QPoint | None = None
        self.dragging = False
        self.setFixedSize(24, 30)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        # The grip is a direct-action control. Keep its screen-reader name;
        # its empty tooltip leaves it silent while reordering.
        self.setAccessibleName(_tr(
            f"拖动排序：{_step_text(step.id)[0]}",
            f"Reorder handle: {_step_text(step.id)[2]}",
        ))

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self.hasFocus():
            painter.setPen(QPen(theme.accent(), 1.25))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(QRectF(1.0, 3.0, self.width() - 2, self.height() - 6), 5, 5)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(theme.color("text_tertiary" if self.isEnabled() else "text_disabled"))
        for row in range(3):
            for column in range(2):
                painter.drawEllipse(7 + column * 6, 8 + row * 6, 3, 3)
        painter.end()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.press_position = event.globalPosition().toPoint()
            self.dragging = False
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            self.grabMouse()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self.press_position is not None and event.buttons() & Qt.MouseButton.LeftButton:
            if (not self.dragging
                    and (event.globalPosition().toPoint() - self.press_position).manhattanLength() >= 8):
                self.dragging = self._panel.start_drag(self.step.id, self.press_position)
            if self.dragging:
                self._panel.move_drag(self.step.id, event.globalPosition().toPoint())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._end_press(commit=True)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event) -> None:
        if self.press_position is not None and event.key() == Qt.Key.Key_Escape:
            self._end_press(commit=False)
            event.accept()
            return
        if event.key() == Qt.Key.Key_Up:
            self._panel.shift_step(self.step.id, -1)
            event.accept()
            return
        if event.key() == Qt.Key.Key_Down:
            self._panel.shift_step(self.step.id, 1)
            event.accept()
            return
        super().keyPressEvent(event)

    def event(self, event) -> bool:
        if (event.type() in (QEvent.Type.UngrabMouse, QEvent.Type.Hide)
                and self.press_position is not None):
            self._end_press(commit=False)
        return super().event(event)

    def _end_press(self, *, commit: bool) -> None:
        was_dragging = self.dragging
        self.reset_press()
        if was_dragging:
            self._panel.finish_drag(commit=commit)

    def reset_press(self) -> None:
        self.press_position = None
        self.dragging = False
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        if QWidget.mouseGrabber() is self:
            self.releaseMouse()


class DailyPlanRow(QFrame):
    """One daily step: reorder handle, switch and title."""

    picked = Signal(object)
    enabled_changed = Signal(str, bool)

    def __init__(self, step: DailyStep, config, panel: "DailyPlanPanel"):
        super().__init__(panel)
        self.step = step
        self.config = config
        self._panel = panel
        self.setObjectName("dailyRoutineRow")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setMinimumHeight(50)

        zh_title, zh_help, en_title, en_help = _step_text(step.id)
        self.title = _tr(zh_title, en_title)
        self.help_text = _tr(zh_help, en_help)
        self.handle = _DragHandle(step, panel, self)
        self.switch = QCheckBox(self)
        self.switch.setObjectName("dailyRoutineCheck")
        # Toggling a step needs no hover explanation, and an empty tooltip
        # keeps the row's run-result summary from covering the checkbox.
        self.switch.setToolTip("")
        self.switch.setAccessibleName(_tr("纳入本次日常任务", "Include in this daily routine"))
        self.switch.toggled.connect(self._toggled)
        self.title_label = Label(self.title, "strong", self, word_wrap=True)
        self.title_label.setMinimumWidth(1)
        policy = self.title_label.sizePolicy()
        policy.setHorizontalPolicy(QSizePolicy.Policy.Ignored)
        self.title_label.setSizePolicy(policy)
        self.title_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.result_label = QLabel("", self)
        self.result_label.setObjectName("dailyStepResult")
        self.result_label.setFixedSize(22, 24)
        self.result_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.result_label.setTextFormat(Qt.TextFormat.PlainText)
        self.result_label.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.result_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.result_label.hide()
        self._result_key: tuple[str, str] | None = None
        self._result_state = ""
        self._result_reason = ""

        layout = QHBoxLayout(self)
        layout.setContentsMargins(6, 6, 12, 6)
        layout.setSpacing(8)
        layout.addWidget(self.handle, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(self.switch, 0, Qt.AlignmentFlag.AlignVCenter)
        if step.id == "gifts":
            labels = QVBoxLayout()
            labels.setSpacing(4)
            labels.addWidget(self.title_label)
            self.gift_progress = Label("", "secondary", self, word_wrap=True)
            self.gift_progress.setTextFormat(Qt.TextFormat.PlainText)
            self.gift_progress.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            self.gift_progress.hide()
            labels.addWidget(self.gift_progress)
            layout.addLayout(labels, 1)
        else:
            layout.addWidget(self.title_label, 1)
        layout.addWidget(self.result_label, 0, Qt.AlignmentFlag.AlignVCenter)

    def _toggled(self, checked: bool) -> None:
        self.enabled_changed.emit(self.step.id, bool(checked))

    def update_state(self) -> None:
        checked = bool(self.config.get(self.step.config_key, self.step.default_enabled))
        self.switch.blockSignals(True)
        self.switch.setChecked(checked)
        self.switch.blockSignals(False)
        self.title_label.setEnabled(checked)
        state_zh = "已启用" if checked else "已停用"
        state_en = "on" if checked else "off"
        editable = bool(self._panel._editing_enabled)
        self.switch.setEnabled(editable)
        if not editable:
            tip = self._panel._edit_reason or _tr(
                "当前不能调整日常计划。", "The daily plan cannot be edited right now.",
            )
            self.switch.setAccessibleName(f"{self.title}: {tip}")
        else:
            self.switch.setAccessibleName(_tr(
                f"{self.title}：{state_zh}。切换此步骤。",
                f"{self.title}: {state_en}. Toggle this step.",
            ))

    def set_order(self, index: int, total: int) -> None:
        editable = self._panel._editing_enabled
        self.handle.setEnabled(editable)
        self.handle.setAccessibleName(_tr(
            f"拖动排序：{self.title}（第 {index + 1} / {total} 步）",
            f"Reorder handle: {self.title} (step {index + 1} of {total})",
        ))
        self.handle.update()

    def set_selected(self, selected: bool) -> None:
        set_style_property(self, "selected", bool(selected))

    def update_result(self, state, reason="") -> None:
        """Show a compact outcome mark; unchanged state never repaints widgets."""
        normalized = str(state or "").strip().lower()
        if normalized not in _RESULT_VIEWS:
            normalized = ""
        cleaned = " ".join(str(reason or "").split())
        key = (normalized, cleaned)
        if key == self._result_key:
            return
        self._result_key = key
        self._result_state = normalized
        self._result_reason = cleaned
        self._render_result()

    def refresh_result_style(self) -> None:
        """Re-apply the active theme colours without changing the reported state."""
        self._render_result()

    def _render_result(self) -> None:
        state = self._result_state
        view = _RESULT_VIEWS.get(state)
        if view is None:
            self.result_label.hide()
            self.result_label.clear()
            self.setToolTip("")
            return
        glyph, color_token = view
        tooltip = _result_tooltip(self.title, state, self._result_reason)
        self.result_label.setText(glyph)
        self.result_label.setStyleSheet(
            "QLabel#dailyStepResult {"
            f" color: {_result_color(color_token)};"
            " background: transparent; border: none;"
            " font-weight: 700; padding: 0px; }"
        )
        self.result_label.setToolTip(tooltip)
        self.result_label.setAccessibleName(tooltip.replace("\n", "："))
        # The label is mouse-transparent so clicks still select the row; the
        # row carries the same tooltip, so hovering the mark shows the reason.
        self.setToolTip(tooltip)
        self.result_label.show()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(
                event.position().toPoint()):
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            self.picked.emit(self.step.id)
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.picked.emit(self.step.id)
            event.accept()
            return
        super().keyPressEvent(event)

class DailyOverviewRow(QFrame):
    """The parent 'Daily Tasks' row, used to return to the plan overview."""

    picked = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("dailyRoutineOverview")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setMinimumHeight(50)
        self.calendar = Label("", "strong", self)
        self.calendar.setFixedWidth(24)
        self.calendar.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.calendar.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.name_label = Label(_tr("日常任务", "Daily Tasks"), "strong", self)
        self.name_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(6, 6, 12, 6)
        layout.setSpacing(8)
        layout.addWidget(self.calendar)
        layout.addSpacing(24)
        layout.addWidget(self.name_label, 1)

    def set_selected(self, selected: bool) -> None:
        set_style_property(self, "selected", bool(selected))

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(
                event.position().toPoint()):
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            self.picked.emit(None)
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.picked.emit(None)
            event.accept()
            return
        super().keyPressEvent(event)


class Separator(QWidget):
    """Small theme-aware divider between the parent row and the step list."""

    def __init__(self, parent=None, *, spacing: int = 8):
        super().__init__(parent)
        self.setFixedHeight(spacing)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setPen(QPen(theme.color("border"), 1))
        y = self.height() // 2
        painter.drawLine(0, y, self.width(), y)
        painter.end()


class DailyPlanPanel(QWidget):
    """The step checklist on the Daily Tasks page."""

    value_changed = Signal(str)
    step_selected = Signal(object)

    def __init__(self, config, task=None, parent=None, *, show_heading: bool = True):
        super().__init__(parent)
        self.config = config
        self.task = task
        self._loading = True
        self._editing_enabled = True
        self._edit_reason = ""
        self._drag_row: DailyPlanRow | None = None
        self._drag_proxy: QLabel | None = None
        self._drag_offset = 0
        self._drag_start_order: list[str] = []
        self.selected_step_id: str | None = None
        self.setObjectName("dailyPlanPanel")
        migrate_plan(self.config)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(2)
        self._rows_layout = root

        # Compatibility for code/tests which still inspect the old names.
        # They are deliberately not shown: the new page uses no separate
        # section heading, count badge, or paragraph above the checklist.
        self.heading = Label(_tr("日常任务", "Daily Tasks"), "subtitle", self)
        self.heading.hide()
        self.help_label = Label("", "secondary", self, word_wrap=True)
        self.help_label.hide()
        self.count_label = QLabel("", self)
        self.count_label.hide()

        self.rows: dict[str, DailyPlanRow] = {}
        for step in DAILY_STEPS:
            row = DailyPlanRow(step, config, self)
            row.picked.connect(self._on_row_picked)
            row.enabled_changed.connect(self._on_row_toggled)
            self.rows[step.id] = row
            self._rows_layout.addWidget(row)
        self._rows_layout.addStretch(1)
        theme.changed.connect(self._apply_theme)
        self._apply_theme()
        self._loading = False
        self.reload()

    # -- styling --------------------------------------------------------------
    def _apply_theme(self, *_args) -> None:
        accent = theme.accent()
        self.setStyleSheet(
            "QFrame#dailyRoutineRow, QFrame#dailyRoutineOverview {"
            " background: transparent; border: 1px solid transparent; border-radius: 10px; }"
            "QFrame#dailyRoutineRow:hover, QFrame#dailyRoutineOverview:hover {"
            f" background: {theme.tokens()['control_hover']}; }}"
            "QFrame#dailyRoutineRow[selected=\"true\"],"
            " QFrame#dailyRoutineOverview[selected=\"true\"] {"
            f" background: {rgba(accent, 0.12)}; border-color: {rgba(accent, 0.24)}; }}"
            f"QFrame#dailyRoutineRow:focus, QFrame#dailyRoutineOverview:focus {{"
            f" border-color: {accent.name()}; }}"
        )
        for row in self.rows.values():
            row.refresh_result_style()

    def update_results(self, info=None) -> None:
        """Mirror the task's persisted step states/reasons onto the rows."""
        if info is None:
            info = getattr(self.task, "info", None)
        if not isinstance(info, dict):
            info = {}
        value = self.config.get(gift_plan.PLAN_KEY, gift_plan.defaults())
        progress = info.get(gift_plan.PROGRESS_KEY, {})
        lines = []
        if not gift_plan.invalid(value):
            for index, recipient in enumerate(value["rows"], 1):
                name = recipient["name"]
                status = progress.get(name) if isinstance(progress, dict) else None
                if isinstance(status, int) and 0 <= status <= 3:
                    text = _tr(f"已赠礼{'零一二三'[status]}次", f" · {status} gifts sent")
                elif status == "running":
                    text = _tr(" · 进行中", " · In progress")
                elif status == "skipped":
                    text = _tr(" · 已跳过", " · Skipped")
                elif status == "blocked":
                    text = _tr(" · 未完成", " · Incomplete")
                else:
                    text = _tr(" · 待赠礼", " · Pending")
                lines.append(f"{index}. {name}{text}")
        label = self.rows["gifts"].gift_progress
        summary = "\n".join(lines)
        if label.text() != summary:
            label.setText(summary)
            label.setVisible(bool(summary))
        for step in DAILY_STEPS:
            row = self.rows.get(step.id)
            if row is None:
                continue
            row.update_result(
                info.get(step_state_key(step.id)),
                info.get(step_reason_key(step.id), ""),
            )

    # -- data -----------------------------------------------------------------
    def _enabled_count(self) -> int:
        return sum(
            1 for step in DAILY_STEPS
            if bool(self.config.get(step.config_key, step.default_enabled))
        )

    def _update_summary(self) -> None:
        enabled = self._enabled_count()
        total = len(DAILY_STEPS)
        text = (_tr(f"已启用 {enabled} / {total}", f"{enabled} of {total} on")
                if enabled else _tr("全部已停用", "All steps off"))
        self.count_label.setText(text)

    def order(self) -> list[str]:
        return normalize_order(self.config.get(ORDER_KEY, DEFAULT_PLAN_ORDER))

    def reload(self) -> None:
        """Refresh rows after a reset or any other external config change."""
        if self._drag_row is not None:
            self._end_drag_visuals()
        was_loading = self._loading
        self._loading = True
        try:
            migrate_plan(self.config)
            order = self.order()
            for row in self.rows.values():
                self._rows_layout.removeWidget(row)
            for index, step_id in enumerate(order):
                self._rows_layout.insertWidget(index, self.rows[step_id])
            for index, step_id in enumerate(order):
                row = self.rows[step_id]
                row.update_state()
                row.set_order(index, len(order))
                row.set_selected(step_id == self.selected_step_id)
            self._update_summary()
        finally:
            self._loading = was_loading

    def update_value(self) -> None:
        self.reload()

    def set_editing_enabled(self, enabled: bool, reason: str = "") -> None:
        """Lock reordering/switching while a run snapshots the saved plan."""
        enabled = bool(enabled)
        if self._editing_enabled == enabled and self._edit_reason == reason:
            return
        self._editing_enabled = enabled
        self._edit_reason = reason
        if not enabled and self._drag_row is not None:
            self.finish_drag(commit=False)
        else:
            self.reload()

    def _on_row_picked(self, step_id: str) -> None:
        self.select_step(step_id)

    def select_step(self, step_id: str | None) -> None:
        step_id = step_id if step_id in self.rows else None
        self.selected_step_id = step_id
        for key, row in self.rows.items():
            row.set_selected(key == step_id)
        self.step_selected.emit(step_id)

    def _on_row_toggled(self, step_id: str, checked: bool) -> None:
        if step_id not in self.rows:
            return
        step = self.rows[step_id].step
        self._step_toggled(step, checked)

    def _step_toggled(self, step: DailyStep, checked: bool) -> None:
        if self._loading or not self._editing_enabled:
            self.rows[step.id].update_state()
            return
        self.config[step.config_key] = bool(checked)
        self.rows[step.id].update_state()
        self._update_summary()
        self.value_changed.emit(step.config_key)

    def _save_order(self, order: list[str], source_key: str) -> None:
        self.config[ORDER_KEY] = list(order)
        self.reload()
        self.value_changed.emit(source_key)

    def shift_step(self, step_id: str, offset: int) -> bool:
        if self._loading or not self._editing_enabled or step_id not in self.rows:
            return False
        if self._drag_row is not None:
            return False
        old = self.order()
        updated = shift_step(old, step_id, offset)
        if updated == old:
            return False
        self._save_order(updated, ORDER_KEY)
        return True

    def place_step(self, step_id: str, target_id: str, before: bool) -> bool:
        """Non-pointer placement API, retained for callers and accessibility."""
        if (self._loading or not self._editing_enabled
                or step_id not in self.rows or target_id not in self.rows):
            return False
        old = self.order()
        updated = place_step(old, step_id, target_id, before)
        if updated == old:
            return False
        self._save_order(updated, ORDER_KEY)
        return True

    # -- inline drag (same interaction model as ok-nte's Daily Routine) ------
    def _ordered_rows(self) -> list[DailyPlanRow]:
        widgets = []
        for index in range(self._rows_layout.count()):
            widget = self._rows_layout.itemAt(index).widget()
            if isinstance(widget, DailyPlanRow):
                widgets.append(widget)
        return widgets

    def start_drag(self, step_id: str, press_position: QPoint) -> bool:
        row = self.rows.get(step_id)
        if row is None or self._drag_row is not None or self._loading or not self._editing_enabled:
            return False
        self._drag_row = row
        self._drag_start_order = self.order()
        self._drag_offset = row.mapFromGlobal(press_position).y()
        proxy = QLabel(self)
        proxy.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        proxy.setPixmap(row.grab())
        proxy.resize(row.size())
        effect = QGraphicsOpacityEffect(proxy)
        effect.setOpacity(0.82)
        proxy.setGraphicsEffect(effect)
        self._drag_proxy = proxy
        row_effect = QGraphicsOpacityEffect(row)
        row_effect.setOpacity(0)
        row.setGraphicsEffect(row_effect)
        return True

    def move_drag(self, step_id: str, global_position: QPoint) -> None:
        row = self._drag_row
        if row is None or row.step.id != step_id:
            return
        local = self.mapFromGlobal(global_position)
        proxy = self._drag_proxy
        if proxy is not None:
            top = local.y() - self._drag_offset
            proxy.move(row.x(), max(-proxy.height(), min(top, self.height())))
            proxy.raise_()
            proxy.show()
        center = local.y() - self._drag_offset + row.height() // 2
        ordered = self._ordered_rows()
        others = [candidate for candidate in ordered if candidate is not row]
        index = next(
            (i for i, candidate in enumerate(others)
             if center < candidate.y() + candidate.height() // 2),
            len(others),
        )
        if ordered.index(row) != index:
            self._rows_layout.removeWidget(row)
            self._rows_layout.insertWidget(index, row)
            self._rows_layout.activate()

    def _end_drag_visuals(self) -> None:
        row = self._drag_row
        if row is not None:
            row.setGraphicsEffect(None)
            if isinstance(row.handle, _DragHandle):
                row.handle.reset_press()
        if self._drag_proxy is not None:
            self._drag_proxy.hide()
            self._drag_proxy.deleteLater()
            self._drag_proxy = None
        self._drag_row = None

    def finish_drag(self, *, commit: bool = True) -> None:
        row = self._drag_row
        if row is None:
            return
        self._end_drag_visuals()
        ordered_ids = [candidate.step.id for candidate in self._ordered_rows()]
        if ordered_ids == self._drag_start_order:
            return
        if commit:
            self._save_order(ordered_ids, ORDER_KEY)
        else:
            self.reload()

    def cancel_drag(self) -> None:
        self.finish_drag(commit=False)
