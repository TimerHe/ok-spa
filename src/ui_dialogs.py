"""Single seam for the project's modal confirmation dialog.

Kept free of ``ui_polish`` so dialogs such as the pending-charges review can
ask for confirmation without importing the window-patching layer.
"""
from __future__ import annotations


def confirm_dialog(parent, title: str, message: str, ok_text: str) -> bool:
    """Show the danger-styled confirmation dialog (easy to stub in tests)."""
    from ok.ui.qt.kit.dialogs import confirm

    return confirm(parent, title, message, ok_text=ok_text, danger=True)
