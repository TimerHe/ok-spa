"""Row editor for the ordered training queue.

Each row picks a category, one of its dungeons and a run count directly.
The dialog only edits a local list of :class:`QueueItem` values; the task
settings panel commits the returned items to the task configuration.
"""
from __future__ import annotations

from PySide6.QtCore import QEvent, QPoint, QRectF, Qt
from PySide6.QtGui import QPainter, QPen
from PySide6.QtWidgets import (
    QDialog, QFrame, QGraphicsOpacityEffect, QHBoxLayout, QLabel,
    QScrollArea, QVBoxLayout, QWidget,
)

from ok.ui.qt.kit import Button, Label, NumberBox
from ok.ui.qt.kit.theme import theme
from src import training_options, training_queue
from src.annotated_combo import AnnotatedComboBox
from src.ui_text import tr as _tr


def _set_option_notes(combo: AnnotatedComboBox, values) -> None:
    for index, value in enumerate(values):
        note = training_options.option_note(value)
        combo.set_option_note(index, _tr(*note) if note else "")


class QueueDragHandle(QWidget):
    """Six-dot grip that reorders a queue row by pressing and dragging."""

    def __init__(self, row: "QueueEntryRow", dialog: "TrainingQueueDialog", parent=None):
        super().__init__(parent)
        self._row = row
        self._dialog = dialog
        self.press_position: QPoint | None = None
        self.dragging = False
        self.setObjectName("trainingQueueEntryHandle")
        self.setFixedSize(24, 30)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        # The grip is a direct-action control: keep its screen-reader name and
        # leave its tooltip empty so nothing covers the dialog on hover.

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self.hasFocus():
            painter.setPen(QPen(theme.accent(), 1.25))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(
                QRectF(1.0, 3.0, self.width() - 2, self.height() - 6), 5, 5)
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
                self.dragging = self._dialog.start_drag(self._row, self.press_position)
            if self.dragging:
                self._dialog.move_drag(self._row, event.globalPosition().toPoint())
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
            self._dialog.shift_row(self._row, -1)
            event.accept()
            return
        if event.key() == Qt.Key.Key_Down:
            self._dialog.shift_row(self._row, 1)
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
            self._dialog.finish_drag(commit=commit)

    def reset_press(self) -> None:
        self.press_position = None
        self.dragging = False
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        if QWidget.mouseGrabber() is self:
            self.releaseMouse()


class QueueEntryRow(QWidget):
    """One queue entry: drag grip, category, dungeon, 1–8 runs and remove."""

    def __init__(self, item: training_queue.QueueItem, dialog: "TrainingQueueDialog", parent=None):
        super().__init__(parent)
        self._dialog = dialog
        self.setObjectName("trainingQueueEntry")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        self.drag_handle = QueueDragHandle(self, dialog, self)
        layout.addWidget(self.drag_handle)

        self.position_label = Label("", "secondary", self)
        self.position_label.setObjectName("trainingQueueEntryPosition")
        self.position_label.setFixedWidth(22)
        self.position_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.position_label)

        self.category_combo = AnnotatedComboBox(parent=self)
        self.category_combo.setObjectName("trainingQueueEntryCategory")
        self.category_combo.setAccessibleName(_tr("队列条目的副本分类", "Queue entry category"))
        categories = list(training_options.SUPPORTED_CATEGORIES)
        self.category_combo.addItems(categories)
        _set_option_notes(self.category_combo, categories)
        self.category_combo.currentIndexChanged.connect(self._on_category_changed)
        layout.addWidget(self.category_combo, 1)

        self.dungeon_combo = AnnotatedComboBox(parent=self)
        self.dungeon_combo.setObjectName("trainingQueueEntryDungeon")
        self.dungeon_combo.setAccessibleName(_tr("队列条目的具体副本", "Queue entry dungeon"))
        layout.addWidget(self.dungeon_combo, 1)

        self.rounds_input = NumberBox(
            training_queue.QUEUE_MIN_ROUNDS,
            training_queue.QUEUE_MIN_ROUNDS,
            training_queue.QUEUE_MAX_ROUNDS,
            1, 0, self,
        )
        self.rounds_input.setObjectName("trainingQueueEntryRounds")
        self.rounds_input.setAccessibleName(_tr("队列条目的场数", "Queue entry runs"))
        self.rounds_input.setFixedWidth(126)
        layout.addWidget(self.rounds_input)

        self.estimate_label = Label("", "secondary", self)
        self.estimate_label.setObjectName("trainingQueueEntryEstimate")
        self.estimate_label.setFixedWidth(118)
        self.estimate_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(self.estimate_label)

        self.remove_button = self._icon_button(
            "x", "trainingQueueEntryRemove", _tr("删除条目", "Remove entry"))
        layout.addWidget(self.remove_button)

        self._select_category(item.category)
        self._populate_dungeons(item.dungeon)
        self.rounds_input.setValue(item.rounds)

    def _icon_button(self, icon: str, object_name: str, accessible_name: str) -> Button:
        button = Button(icon=icon, variant="subtle", size="small", parent=self)
        button.setObjectName(object_name)
        button.setAccessibleName(accessible_name)
        # Direct actions stay silent on hover; their accessible name carries
        # the label and the tooltip stays empty.
        button.setToolTip("")
        return button

    def _select_category(self, category: str) -> None:
        index = self.category_combo.findText(category)
        if index < 0:
            index = 0
        self.category_combo.blockSignals(True)
        try:
            self.category_combo.setCurrentIndex(index)
        finally:
            self.category_combo.blockSignals(False)

    def _populate_dungeons(self, selected: str = "") -> None:
        category = str(self.category_combo.currentText())
        dungeons = training_options.dungeons_in(category)
        self.dungeon_combo.blockSignals(True)
        try:
            self.dungeon_combo.clear()
            dungeons = list(dungeons)
            self.dungeon_combo.addItems(dungeons)
            _set_option_notes(self.dungeon_combo, dungeons)
            index = self.dungeon_combo.findText(selected)
            if index < 0:
                index = 0
            self.dungeon_combo.setCurrentIndex(index)
        finally:
            self.dungeon_combo.blockSignals(False)

    def _on_category_changed(self, _index: int) -> None:
        self._populate_dungeons()

    def set_position(self, index: int, total: int) -> None:
        self.position_label.setText(str(index + 1))
        self.drag_handle.setAccessibleName(_tr(
            f"拖动排序：第 {index + 1} 条", f"Reorder handle: entry {index + 1}",
        ))

    def item(self) -> training_queue.QueueItem:
        return training_queue.QueueItem(
            category=str(self.category_combo.currentText()),
            dungeon=str(self.dungeon_combo.currentText()),
            rounds=int(self.rounds_input.value()),
        )


class TrainingQueueDialog(QDialog):
    """Edit the ordered queue as a list of rows instead of a label catalog."""

    def __init__(self, parent=None, *, items=(), invalid: bool = False, policy=None):
        super().__init__(parent)
        theme.install(self)
        self.setObjectName("trainingQueueDialog")
        self.setWindowTitle(_tr("编辑历练队列", "Edit training queue"))
        self.resize(840, 560)
        self._rows: list[QueueEntryRow] = []
        self._drag_row: QueueEntryRow | None = None
        self._drag_proxy: QLabel | None = None
        self._drag_offset = 0
        self._drag_start_order: list[QueueEntryRow] = []
        self._invalid = bool(invalid)
        self._policy = (
            policy if isinstance(policy, training_queue.QueuePolicy)
            else training_queue.QueuePolicy())
        self._build_ui()
        for item in items:
            self._append_row(item)
        self._refresh()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(10)
        root.addWidget(Label(
            _tr("编辑历练队列", "Edit training queue"), "title", self, word_wrap=True))
        self.intro_label = Label(
            _tr(
                "条目按从上到下的顺序执行。每条直接选择副本分类、具体副本和 1–8 场；"
                "最多 8 条，可以重复。整队共用同一份精力预算、预留精力、领奖倍率和战斗超时。"
                "预计精力按每条都完成计划场数估算，实际以结算回执为准；"
                "无法直达且尚未发出输入的副本会用返回键退回世界后跳过。",
                "Entries run from top to bottom. For each entry, pick a category, a dungeon "
                "and 1–8 runs; up to 8 entries are allowed, duplicates included. The whole "
                "queue shares the stamina budget, reserve, claim multiplier and combat timeout. "
                "The estimate assumes every entry completes its planned runs; actual receipts "
                "decide. An indirect dungeon is closed with the Back key and skipped only when "
                "no input was sent yet.",
            ),
            "secondary", self, word_wrap=True,
        )
        root.addWidget(self.intro_label)

        self.notice_label = Label(
            _tr(
                "原队列条目无效，未载入；保存后将用这里的新列表替换。",
                "The existing queue entries were invalid and were not loaded; saving replaces "
                "them with this list.",
            ),
            "secondary", self, word_wrap=True,
        )
        self.notice_label.setObjectName("trainingQueueNotice")
        self.notice_label.setVisible(self._invalid)
        root.addWidget(self.notice_label)

        header = QWidget(self)
        header.setObjectName("trainingQueueHeader")
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(0, 4, 4, 0)
        header_layout.setSpacing(8)
        handle_header = Label("", "caption", header)
        handle_header.setFixedWidth(24)
        header_layout.addWidget(handle_header)
        position_header = Label("", "caption", header)
        position_header.setFixedWidth(22)
        header_layout.addWidget(position_header)
        header_layout.addWidget(Label(_tr("分类", "Category"), "caption", header), 1)
        header_layout.addWidget(Label(_tr("副本", "Dungeon"), "caption", header), 1)
        runs_header = Label(_tr("场数", "Runs"), "caption", header)
        runs_header.setFixedWidth(126)
        runs_header.setAlignment(Qt.AlignmentFlag.AlignCenter)
        header_layout.addWidget(runs_header)
        estimate_header = Label(_tr("预计精力", "Est. stamina"), "caption", header)
        estimate_header.setFixedWidth(118)
        estimate_header.setAlignment(Qt.AlignmentFlag.AlignRight)
        header_layout.addWidget(estimate_header)
        actions_header = Label("", "caption", header)
        actions_header.setFixedWidth(30)
        header_layout.addWidget(actions_header)
        root.addWidget(header)

        self.scroll = QScrollArea(self)
        self.scroll.setObjectName("trainingQueueScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.host = QWidget(self.scroll)
        self.host.setObjectName("trainingQueueHost")
        self.list_layout = QVBoxLayout(self.host)
        self.list_layout.setContentsMargins(0, 0, 4, 0)
        self.list_layout.setSpacing(8)
        self.list_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.empty_label = Label(
            _tr(
                "队列为空。点击“添加副本”创建第一条。",
                "The queue is empty. Click “Add dungeon” to create the first entry.",
            ),
            "secondary", self.host, word_wrap=True,
        )
        self.empty_label.setObjectName("trainingQueueEmpty")
        self.list_layout.addWidget(self.empty_label)
        self.scroll.setWidget(self.host)
        root.addWidget(self.scroll, 1)

        self.estimate_label = Label("", "secondary", self, word_wrap=True)
        self.estimate_label.setObjectName("trainingQueueEstimate")
        root.addWidget(self.estimate_label)

        controls = QHBoxLayout()
        controls.setSpacing(8)
        self.add_button = Button(
            _tr("添加副本", "Add dungeon"), icon="plus",
            variant="tonal", size="small", parent=self,
        )
        self.add_button.setObjectName("trainingQueueAdd")
        self.add_button.clicked.connect(self._add_entry)
        self.count_label = Label("", "secondary", self)
        self.count_label.setObjectName("trainingQueueCount")
        controls.addWidget(self.add_button)
        controls.addStretch(1)
        controls.addWidget(self.count_label)
        root.addLayout(controls)

        footer = QHBoxLayout()
        footer.setSpacing(8)
        footer.addStretch(1)
        self.cancel_button = Button(
            _tr("取消", "Cancel"), variant="secondary", size="small", parent=self)
        self.cancel_button.setObjectName("trainingQueueCancel")
        self.cancel_button.clicked.connect(self.reject)
        self.ok_button = Button(
            _tr("保存队列", "Save queue"), variant="primary", size="small", parent=self)
        self.ok_button.setObjectName("trainingQueueSave")
        self.ok_button.setDefault(True)
        self.ok_button.clicked.connect(self.accept)
        footer.addWidget(self.cancel_button)
        footer.addWidget(self.ok_button)
        root.addLayout(footer)

    def rows(self) -> list[QueueEntryRow]:
        return list(self._rows)

    def items(self) -> list[training_queue.QueueItem]:
        return [row.item() for row in self._rows]

    def _add_entry(self) -> None:
        category = training_options.SUPPORTED_CATEGORIES[0]
        self._append_row(training_queue.QueueItem(
            category=category,
            dungeon=training_options.dungeons_in(category)[0],
            rounds=training_queue.QUEUE_MIN_ROUNDS,
        ))

    def _append_row(self, item) -> QueueEntryRow | None:
        if len(self._rows) >= training_queue.QUEUE_MAX_ITEMS:
            return None
        row = QueueEntryRow(item, self, self.host)
        row.remove_button.clicked.connect(lambda _checked=False, r=row: self._remove_row(r))
        row.category_combo.currentIndexChanged.connect(lambda *_: self._refresh())
        row.dungeon_combo.currentIndexChanged.connect(lambda *_: self._refresh())
        row.rounds_input.valueChanged.connect(lambda *_: self._refresh())
        # Keep the empty-state label last so rows always start at the top.
        self.list_layout.insertWidget(self.list_layout.count() - 1, row)
        self._rows.append(row)
        self._refresh()
        return row

    def _ordered_rows(self) -> list[QueueEntryRow]:
        rows: list[QueueEntryRow] = []
        for index in range(self.list_layout.count()):
            widget = self.list_layout.itemAt(index).widget()
            if isinstance(widget, QueueEntryRow):
                rows.append(widget)
        return rows

    def shift_row(self, row: QueueEntryRow, delta: int) -> bool:
        """Keyboard fallback for the focused grip; pointer reordering is drag."""
        if row not in self._rows:
            return False
        if self._drag_row is not None:
            return False
        index = self._rows.index(row)
        target = index + delta
        if target < 0 or target >= len(self._rows):
            return False
        self._rows.pop(index)
        self._rows.insert(target, row)
        self.list_layout.removeWidget(row)
        self.list_layout.insertWidget(target, row)
        self.list_layout.activate()
        self._refresh()
        row.drag_handle.setFocus(Qt.FocusReason.OtherFocusReason)
        return True

    # -- inline drag (same interaction model as the Daily Tasks checklist) ----
    def start_drag(self, row: QueueEntryRow, press_position: QPoint) -> bool:
        if row not in self._rows or self._drag_row is not None:
            return False
        self._drag_row = row
        self._drag_start_order = list(self._rows)
        self._drag_offset = row.mapFromGlobal(press_position).y()
        proxy = QLabel(self.host)
        proxy.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        proxy.setPixmap(row.grab())
        proxy.resize(row.size())
        proxy.move(row.pos())
        effect = QGraphicsOpacityEffect(proxy)
        effect.setOpacity(0.82)
        proxy.setGraphicsEffect(effect)
        self._drag_proxy = proxy
        row_effect = QGraphicsOpacityEffect(row)
        row_effect.setOpacity(0)
        row.setGraphicsEffect(row_effect)
        return True

    def move_drag(self, row: QueueEntryRow, global_position: QPoint) -> None:
        if self._drag_row is not row:
            return
        local = self.host.mapFromGlobal(global_position)
        proxy = self._drag_proxy
        if proxy is not None:
            top = local.y() - self._drag_offset
            proxy.move(row.x(), max(-proxy.height(), min(top, self.host.height())))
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
            self.list_layout.removeWidget(row)
            self.list_layout.insertWidget(index, row)
            self._rows = self._ordered_rows()
            self.list_layout.activate()
            self._refresh()

    def _end_drag_visuals(self) -> None:
        row = self._drag_row
        if row is not None:
            row.setGraphicsEffect(None)
            row.drag_handle.reset_press()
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
        ordered = self._ordered_rows()
        if ordered != self._drag_start_order:
            if commit:
                self._rows = ordered
            else:
                for candidate in ordered:
                    self.list_layout.removeWidget(candidate)
                for index, candidate in enumerate(self._drag_start_order):
                    self.list_layout.insertWidget(index, candidate)
                self._rows = list(self._drag_start_order)
                self.list_layout.activate()
        self._refresh()

    def cancel_drag(self) -> None:
        self.finish_drag(commit=False)

    def _remove_row(self, row: QueueEntryRow) -> None:
        if row not in self._rows:
            return
        if self._drag_row is row:
            self.finish_drag(commit=False)
        self._rows.remove(row)
        self.list_layout.removeWidget(row)
        row.setParent(None)
        row.deleteLater()
        self._refresh()

    def _refresh(self) -> None:
        total = len(self._rows)
        estimate = training_queue.estimate_queue(self.items(), self._policy)
        for index, row in enumerate(self._rows):
            row.set_position(index, total)
            entry = estimate.entries[index]
            span = (f"{entry.min_stamina}" if entry.min_stamina == entry.max_stamina
                    else f"{entry.min_stamina}–{entry.max_stamina}")
            row.estimate_label.setText(
                _tr("≈ {span} 精力", "≈ {span} stamina").format(span=span))
        if estimate.entries:
            low, high = estimate.min_stamina, estimate.max_stamina
            span = f"{low}" if low == high else f"{low}–{high}"
            self.estimate_label.setText(_tr(
                "预计精力 {span}（{runs} 场；按每条都完成计划场数估算，实际以回执为准，不是上限）",
                "Estimated stamina {span} for {runs} planned run(s) if every entry finishes; "
                "actual receipts decide and this is not a cap.",
            ).format(span=span, runs=estimate.planned_runs))
        else:
            self.estimate_label.setText(_tr(
                "添加条目后显示预计精力。", "Add an entry to see the stamina estimate."))
        self.empty_label.setVisible(not self._rows)
        self.add_button.setEnabled(total < training_queue.QUEUE_MAX_ITEMS)
        self.count_label.setText(_tr(
            "{count} / {limit} 条", "{count} / {limit} entries",
        ).format(count=total, limit=training_queue.QUEUE_MAX_ITEMS))
