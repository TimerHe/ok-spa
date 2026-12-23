"""Offscreen regression: app dialogs follow the app theme, not the OS palette.

Runs in a subprocess so the test's QApplication never leaks into the rest of
the suite (see tests/TestDailyPlan.py for the same pattern).
"""
import os
import subprocess
import sys
import textwrap
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

SCRIPT = r'''
    from PySide6.QtGui import QColor, QPalette
    from PySide6.QtWidgets import QApplication, QLabel, QWidget

    app = QApplication([])

    # Simulate Windows dark mode: the OS palette differs from the app theme.
    dark = QPalette()
    dark.setColor(QPalette.ColorRole.Window, QColor("#202020"))
    dark.setColor(QPalette.ColorRole.WindowText, QColor("#f0f0f0"))
    dark.setColor(QPalette.ColorRole.Base, QColor("#2a2a2a"))
    dark.setColor(QPalette.ColorRole.Text, QColor("#f0f0f0"))
    dark.setColor(QPalette.ColorRole.Button, QColor("#2d2d2d"))
    dark.setColor(QPalette.ColorRole.ButtonText, QColor("#f0f0f0"))
    app.setPalette(dark)

    from ok.ui.qt.kit.theme import Theme, theme
    theme.set_theme(Theme.LIGHT)

    from src import gift_plan as plan
    from src.daily_gift_panel import DailyGiftOptions, GiftDialog
    from src.pending_charges import PendingChargeLedger
    from src.pending_review_ui import PendingReviewDialog
    from src.training_queue_dialog import TrainingQueueDialog

    page = QWidget()
    options = DailyGiftOptions(page)
    options.set_config({})
    theme.install(page)

    dialogs = [
        GiftDialog(plan.defaults(), options),
        TrainingQueueDialog(options, items=()),
        PendingReviewDialog(options, ledger=PendingChargeLedger()),
    ]
    for dialog in dialogs:
        assert dialog.palette().color(QPalette.ColorRole.Window) == theme.color("window"), (
            dialog.windowTitle(), dialog.palette().color(QPalette.ColorRole.Window).name(),
            theme.color("window").name())

    dialog = dialogs[0]
    dialog.show()
    app.processEvents()
    background = dialog.grab().toImage().pixelColor(6, 6).name()
    assert background == theme.color("window").name(), background
    label_text = dialog.findChild(QLabel).palette().color(QPalette.ColorRole.WindowText)
    assert label_text == theme.color("text"), label_text.name()
    print("OK")
'''


class TestDialogTheme(unittest.TestCase):
    def test_dialogs_use_the_kit_theme_palette(self):
        env = os.environ.copy()
        env["QT_QPA_PLATFORM"] = "offscreen"
        env["PYTHONIOENCODING"] = "utf-8"
        result = subprocess.run([sys.executable, "-c", textwrap.dedent(SCRIPT)],
                                cwd=ROOT, env=env, capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=120)
        self.assertEqual(result.returncode, 0, msg=result.stdout + "\n" + result.stderr)
        self.assertIn("OK", result.stdout)


if __name__ == "__main__":
    unittest.main()
