"""Offscreen UI tests for the row-based training queue editor."""
import os
import unittest


def _queue_item(category, dungeon, rounds):
    from src.training_queue import QueueItem
    return QueueItem(category=category, dungeon=dungeon, rounds=rounds)


class TestTrainingQueueDialog(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def _options(self):
        from src import training_options
        categories = training_options.SUPPORTED_CATEGORIES
        return categories, training_options.dungeons_in

    def test_rows_pick_category_dungeon_and_rounds_directly(self):
        from src.training_queue_dialog import TrainingQueueDialog
        categories, dungeons_in = self._options()
        dialog = TrainingQueueDialog()
        self.addCleanup(dialog.deleteLater)
        self.assertEqual(dialog.rows(), [])
        self.assertEqual(dialog.items(), [])
        self.assertFalse(dialog.empty_label.isHidden())
        self.assertTrue(dialog.add_button.isEnabled())

        dialog.add_button.click()
        self.assertEqual(len(dialog.rows()), 1)
        self.assertTrue(dialog.empty_label.isHidden())
        row = dialog.rows()[0]
        self.assertFalse(hasattr(row, "up_button"))
        self.assertFalse(hasattr(row, "down_button"))
        self.assertTrue(row.drag_handle.isEnabled())
        self.assertEqual(row.category_combo.currentText(), categories[0])
        self.assertEqual(
            [row.dungeon_combo.itemText(i) for i in range(row.dungeon_combo.count())],
            list(dungeons_in(categories[0])),
        )
        self.assertEqual(row.rounds_input.value(), 1)

        # Changing the category repopulates the dungeon choices with that
        # category's own dungeons instead of leaving a stale selection behind.
        other_category = categories[1]
        row.category_combo.setCurrentIndex(row.category_combo.findText(other_category))
        self.app.processEvents()
        other_dungeons = list(dungeons_in(other_category))
        self.assertEqual(
            [row.dungeon_combo.itemText(i) for i in range(row.dungeon_combo.count())],
            other_dungeons,
        )
        self.assertEqual(row.dungeon_combo.currentText(), other_dungeons[0])
        chosen_dungeon = other_dungeons[-1]
        row.dungeon_combo.setCurrentIndex(row.dungeon_combo.findText(chosen_dungeon))
        row.rounds_input.setValue(5)
        self.assertEqual(dialog.items(), [_queue_item(other_category, chosen_dungeon, 5)])
        self.assertEqual(dialog.items()[0].to_config(), {
            "category": other_category, "dungeon": chosen_dungeon, "rounds": 5})

    def test_option_notes_travel_with_both_training_combos(self):
        from src.training_queue_dialog import TrainingQueueDialog
        from src import training_options
        from src.ui_text import tr
        categories, dungeons_in = self._options()
        category = categories[0]
        dialog = TrainingQueueDialog(items=[_queue_item(
            category, dungeons_in(category)[0], 1)])
        self.addCleanup(dialog.deleteLater)
        row = dialog.rows()[0]
        for index, value in enumerate(categories):
            self.assertEqual(
                row.category_combo.option_note(index),
                tr(*training_options.option_note(value)),
            )
        for index, value in enumerate(dungeons_in(category)):
            self.assertEqual(
                row.dungeon_combo.option_note(index),
                tr(*training_options.option_note(value)),
            )

    def test_add_limit_reorder_and_remove_rows(self):
        from src.training_queue_dialog import TrainingQueueDialog
        from src import training_options, training_queue
        from PySide6.QtCore import QEvent, QPoint, Qt
        from PySide6.QtGui import QKeyEvent
        from PySide6.QtWidgets import QApplication
        categories = training_options.SUPPORTED_CATEGORIES
        items = [
            _queue_item(categories[index % len(categories)],
                        training_options.dungeons_in(categories[index % len(categories)])[0],
                        index + 1)
            for index in range(3)
        ]
        dialog = TrainingQueueDialog(items=items)
        self.addCleanup(dialog.deleteLater)
        dialog.show()
        self.app.processEvents()
        self.assertEqual(dialog.items(), items)
        self.assertEqual([row.position_label.text() for row in dialog.rows()],
                         ["1", "2", "3"])

        # Dragging the last grip above the first row reorders inline.
        dragged = dialog.rows()[2]
        handle = dragged.drag_handle
        press = handle.mapToGlobal(QPoint(handle.width() // 2, handle.height() // 2))
        self.assertTrue(dialog.start_drag(dragged, press))
        self.assertIsNotNone(dialog._drag_proxy)
        self.assertIsNotNone(dragged.graphicsEffect())
        top = dialog.rows()[0]
        target_y = (top.y() + 2 - dragged.height() // 2 + dialog._drag_offset)
        dialog.move_drag(dragged, dialog.host.mapToGlobal(QPoint(20, int(target_y))))
        self.assertEqual(dialog.items(), [items[2], items[0], items[1]])
        self.assertEqual([row.position_label.text() for row in dialog.rows()],
                         ["1", "2", "3"])
        dialog.finish_drag(commit=True)
        self.assertIsNone(dialog._drag_proxy)
        self.assertIsNone(dragged.graphicsEffect())
        self.assertEqual(dialog.items(), [items[2], items[0], items[1]])

        # Cancelling a drag restores the order from before the press.
        first = dialog.rows()[0]
        press = first.drag_handle.mapToGlobal(QPoint(12, 15))
        self.assertTrue(dialog.start_drag(first, press))
        last = dialog.rows()[-1]
        target_y = last.y() + last.height() + 10 - first.height() // 2 + dialog._drag_offset
        dialog.move_drag(first, dialog.host.mapToGlobal(QPoint(20, int(target_y))))
        self.assertEqual(dialog.items(), [items[0], items[1], items[2]])
        dialog.finish_drag(commit=False)
        self.assertEqual(dialog.items(), [items[2], items[0], items[1]])
        self.assertEqual(dialog._ordered_rows(), dialog.rows())

        # The focused grip keeps keyboard reordering as an accessible fallback.
        row = dialog.rows()[1]
        for key, expected in (
            (Qt.Key.Key_Up, [items[0], items[2], items[1]]),
            (Qt.Key.Key_Down, [items[2], items[0], items[1]]),
        ):
            QApplication.sendEvent(row.drag_handle, QKeyEvent(
                QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier))
            self.app.processEvents()
            self.assertEqual(dialog.items(), expected)

        dialog.rows()[1].remove_button.click()
        self.app.processEvents()
        self.assertEqual(len(dialog.rows()), 2)
        self.assertEqual(dialog.items(), [items[2], items[1]])
        self.assertEqual([row.position_label.text() for row in dialog.rows()], ["1", "2"])

        while len(dialog.rows()) < training_queue.QUEUE_MAX_ITEMS:
            dialog.add_button.click()
            self.app.processEvents()
        self.assertEqual(len(dialog.rows()), training_queue.QUEUE_MAX_ITEMS)
        self.assertFalse(dialog.add_button.isEnabled())
        self.assertEqual(dialog._append_row(items[0]), None)
        count_text = dialog.count_label.text()
        self.assertIn(str(training_queue.QUEUE_MAX_ITEMS), count_text)
        dialog.rows()[0].remove_button.click()
        self.app.processEvents()
        self.assertEqual(len(dialog.rows()), training_queue.QUEUE_MAX_ITEMS - 1)
        self.assertTrue(dialog.add_button.isEnabled())

    def test_direct_controls_do_not_open_hover_cards(self):
        from src.training_queue_dialog import TrainingQueueDialog
        from src import training_options
        category = training_options.SUPPORTED_CATEGORIES[0]
        item = _queue_item(category, training_options.dungeons_in(category)[0], 1)
        dialog = TrainingQueueDialog(items=[item])
        self.addCleanup(dialog.deleteLater)
        row = dialog.rows()[0]
        controls = (
            row.drag_handle, row.category_combo, row.dungeon_combo,
            row.rounds_input, row.remove_button,
            dialog.add_button, dialog.cancel_button, dialog.ok_button,
        )
        for control in controls:
            self.assertEqual(control.toolTip(), "")
        self.assertIn("拖动排序", row.drag_handle.accessibleName())

    def test_empty_state_complete_clear_and_invalid_notice(self):
        from src.training_queue_dialog import TrainingQueueDialog
        from src import training_options
        category = training_options.SUPPORTED_CATEGORIES[0]
        dungeon = training_options.dungeons_in(category)[0]
        item = _queue_item(category, dungeon, 2)
        dialog = TrainingQueueDialog(items=[item])
        self.addCleanup(dialog.deleteLater)
        self.assertTrue(dialog.notice_label.isHidden())
        self.assertTrue(dialog.empty_label.isHidden())
        dialog.rows()[0].remove_button.click()
        self.app.processEvents()
        self.assertEqual(dialog.items(), [])
        self.assertFalse(dialog.empty_label.isHidden())

        dialog.add_button.click()
        self.app.processEvents()
        self.assertEqual(len(dialog.rows()), 1)
        self.assertTrue(dialog.empty_label.isHidden())
        dialog.accept()
        self.assertEqual(dialog.result(), 1)

        invalid_dialog = TrainingQueueDialog(items=[], invalid=True)
        self.addCleanup(invalid_dialog.deleteLater)
        invalid_dialog.show()
        self.app.processEvents()
        self.assertTrue(invalid_dialog.notice_label.isVisible())
        self.assertFalse(invalid_dialog.notice_label.isHidden())
        invalid_dialog.close()
        self.app.processEvents()

    def test_unknown_item_values_never_escape_the_row_controls(self):
        from src.training_queue_dialog import TrainingQueueDialog
        from src import training_options
        category = training_options.SUPPORTED_CATEGORIES[1]
        dungeon = training_options.dungeons_in(category)[-1]
        item = _queue_item(category, dungeon, 8)
        dialog = TrainingQueueDialog(items=[item])
        self.addCleanup(dialog.deleteLater)
        row = dialog.rows()[0]
        self.assertEqual(row.category_combo.currentText(), category)
        self.assertEqual(row.dungeon_combo.currentText(), dungeon)
        self.assertEqual(row.rounds_input.value(), 8)
        # The dialog returns validated QueueItems that serialize straight back
        # into the structured config shape the task reads.
        self.assertEqual(dialog.items(), [item])

    def test_editor_previews_per_entry_and_total_estimate_from_policy(self):
        from src.training_queue_dialog import TrainingQueueDialog
        from src.training_queue import QueuePolicy
        from src import training_options
        categories = training_options.SUPPORTED_CATEGORIES
        first = _queue_item(categories[0], training_options.dungeons_in(categories[0])[0], 1)
        second = _queue_item(categories[1], training_options.dungeons_in(categories[1])[0], 3)
        dialog = TrainingQueueDialog(
            items=[first, second],
            policy=QueuePolicy(multiplier="auto", reserve=30, combat_timeout=180.0))
        self.addCleanup(dialog.deleteLater)
        dialog.show()
        self.app.processEvents()
        self.assertEqual([row.estimate_label.text() for row in dialog.rows()],
                         ["≈ 30–60 精力", "≈ 90–180 精力"])
        self.assertIn("预计精力 120–240（4 场", dialog.estimate_label.text())
        dialog.rows()[0].rounds_input.setValue(5)
        self.app.processEvents()
        self.assertEqual([row.estimate_label.text() for row in dialog.rows()],
                         ["≈ 150–300 精力", "≈ 90–180 精力"])
        self.assertIn("预计精力 240–480（8 场", dialog.estimate_label.text())

        fixed = TrainingQueueDialog(
            items=[first, second],
            policy=QueuePolicy(multiplier="2x", reserve=0, combat_timeout=180.0))
        self.addCleanup(fixed.deleteLater)
        self.assertEqual([row.estimate_label.text() for row in fixed.rows()],
                         ["≈ 60 精力", "≈ 180 精力"])
        self.assertIn("预计精力 240（4 场", fixed.estimate_label.text())

        empty = TrainingQueueDialog(policy=QueuePolicy())
        self.addCleanup(empty.deleteLater)
        self.assertEqual(empty.estimate_label.text(), "添加条目后显示预计精力。")


if __name__ == "__main__":
    unittest.main()
