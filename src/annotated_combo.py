"""Combo boxes that show a short muted annotation beside each popup option.

ok-script 3.0.31's ComboBox owns its popup delegate and has no public API for
per-option descriptions.  This subclass wraps that existing delegate instead of
patching it: option text stays the raw stored value, so ``findText`` and
``currentText`` keep working, while the popup draws an optional note from
:data:`OPTION_NOTE_ROLE` and widens to fit it.
"""
from __future__ import annotations

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QFontMetrics
from PySide6.QtWidgets import QStyleOptionViewItem, QStyledItemDelegate

from ok.ui.qt.kit import ComboBox
from ok.ui.qt.kit.theme import theme

OPTION_NOTE_ROLE = Qt.ItemDataRole.UserRole + 71

_NOTE_PADDING = 10
_NOTE_GAP = 14


class _OptionNoteDelegate(QStyledItemDelegate):
    def __init__(self, inner, parent=None):
        super().__init__(parent)
        self._inner = inner

    def paint(self, painter, option, index):
        self._inner.paint(painter, option, index)
        note = index.data(OPTION_NOTE_ROLE)
        if not note:
            return
        rect = option.rect
        metrics = QFontMetrics(option.font)
        text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        label_right = rect.left() + _NOTE_PADDING + metrics.horizontalAdvance(text)
        note_left = max(label_right + _NOTE_GAP, rect.right() - _NOTE_PADDING - metrics.horizontalAdvance(note))
        available = max(0, rect.right() - _NOTE_PADDING - note_left)
        painter.save()
        painter.setFont(option.font)
        painter.setPen(theme.color("text_tertiary"))
        painter.drawText(
            note_left,
            rect.top(),
            available,
            rect.height(),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            metrics.elidedText(str(note), Qt.TextElideMode.ElideRight, available),
        )
        painter.restore()

    def sizeHint(self, option, index):
        size = self._inner.sizeHint(option, index)
        note = index.data(OPTION_NOTE_ROLE)
        if not note:
            return size
        metrics = QFontMetrics(option.font)
        text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        width = (
            metrics.horizontalAdvance(text)
            + _NOTE_GAP
            + metrics.horizontalAdvance(str(note))
            + 2 * _NOTE_PADDING
            + 8
        )
        return QSize(max(size.width(), width), size.height())


class AnnotatedComboBox(ComboBox):
    """ComboBox whose popup rows can carry a short secondary annotation."""

    def __init__(self, parent=None):
        super().__init__(parent=parent)
        view = self.view()
        view.setItemDelegate(_OptionNoteDelegate(view.itemDelegate(), view))

    def set_option_note(self, index: int, note: str) -> None:
        self.setItemData(index, note or None, OPTION_NOTE_ROLE)
        self.setItemData(index, note or None, Qt.ItemDataRole.AccessibleDescriptionRole)

    def option_note(self, index: int) -> str:
        note = self.itemData(index, OPTION_NOTE_ROLE)
        return str(note) if note else ""
