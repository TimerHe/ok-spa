"""Tests for user-remappable automation keys and the Key Bindings page."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest
from types import SimpleNamespace
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]


class TestKeybindings(unittest.TestCase):
    def setUp(self):
        from src import keybindings
        keybindings.set_active_bindings(None)
        self.addCleanup(keybindings.set_active_bindings, None)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "keybindings.json"

    def test_defaults_match_the_original_hard_coded_keys(self):
        from src import keybindings
        expected = {
            "interact": "f", "training_panel": "f2", "activity": "f1", "back": "esc",
            "walk": "w", "dodge": "shift", "ultimate": "q",
            "skill": "e", "advance_story": "Space",
        }
        self.assertEqual(keybindings.DEFAULT_BINDINGS, expected)
        keybindings.set_active_bindings(keybindings.DEFAULT_BINDINGS)
        self.assertEqual(keybindings.key_for("interact"), "f")
        self.assertEqual(keybindings.key_for("advance_story").casefold(), "space")

    def test_normalization_and_validation(self):
        from src import keybindings
        self.assertEqual(keybindings.normalize_key(" A "), "a")
        self.assertEqual(keybindings.normalize_key("F2"), "f2")
        self.assertEqual(keybindings.normalize_key("Page_Up"), "page_up")
        for bad in ("", "F9", "f9", "not-a-key", "ctrl+a", "spacebar", None, 7):
            with self.subTest(bad=bad):
                with self.assertRaises(keybindings.KeybindingError):
                    keybindings.normalize_key(bad)
        self.assertNotIn("f9", keybindings.KEY_CHOICES)
        self.assertIn("f8", keybindings.KEY_CHOICES)

        resolved = keybindings.validate_bindings({"interact": "G"})
        self.assertEqual(resolved["interact"], "g")
        self.assertEqual(resolved["walk"], "w")  # omitted actions keep defaults
        for bad in (
            {"interact": "f9"},
            {"interact": "g", "walk": "G"},
            {"interact": "g", "not_an_action": "h"},
            [],
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(keybindings.KeybindingError):
                    keybindings.validate_bindings(bad)

    def test_store_round_trip_and_file_shape(self):
        from src import keybindings
        store = keybindings.KeybindingStore(self.path)
        state = store.load()
        self.assertEqual(state.bindings, keybindings.DEFAULT_BINDINGS)
        self.assertIsNone(state.warning)

        saved = store.save({"interact": "g", "back": "H"})
        self.assertEqual(saved["interact"], "g")
        self.assertEqual(saved["back"], "h")
        self.assertEqual(saved["walk"], "w")
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(raw, {"version": 1, "bindings": saved})
        loaded = store.load()
        self.assertEqual(loaded.bindings, saved)
        self.assertIsNone(loaded.warning)

    def test_corrupt_file_is_backed_up_and_defaults_are_used(self):
        from src import keybindings
        self.path.write_text('{"broken', encoding="utf-8")
        store = keybindings.KeybindingStore(self.path)
        state = store.load()
        self.assertEqual(state.warning, "corrupt")
        self.assertEqual(state.bindings, keybindings.DEFAULT_BINDINGS)
        backups = [
            p for p in Path(self.tmp.name).iterdir()
            if p != self.path and p.name.startswith("keybindings")
        ]
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(encoding="utf-8"), '{"broken')
        # A later explicit save must not erase the original bytes.
        store.save({"interact": "g"})
        self.assertEqual(backups[0].read_text(encoding="utf-8"), '{"broken')
        self.assertEqual(store.load().bindings["interact"], "g")

    def test_invalid_file_falls_back_without_overwriting_it(self):
        from src import keybindings
        original = json.dumps({"version": 1, "bindings": {"interact": "f9"}})
        self.path.write_text(original, encoding="utf-8")
        store = keybindings.KeybindingStore(self.path)
        state = store.load()
        self.assertEqual(state.warning, "invalid")
        self.assertEqual(state.bindings, keybindings.DEFAULT_BINDINGS)
        self.assertEqual(self.path.read_text(encoding="utf-8"), original)

        for bad in ("[]", '{"version": 99, "bindings": {}}', '{"version": 1}'):
            with self.subTest(bad=bad):
                self.path.write_text(bad, encoding="utf-8")
                self.assertEqual(store.load().warning, "invalid")

    def test_failed_save_leaves_the_previous_file_untouched(self):
        from src import keybindings
        store = keybindings.KeybindingStore(self.path)
        store.save({"interact": "g"})
        before = self.path.read_text(encoding="utf-8")
        with patch("src.keybindings.atomic_write_json", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                store.save({"interact": "h"})
        self.assertEqual(self.path.read_text(encoding="utf-8"), before)

    def test_active_binding_applies_to_the_next_story_key(self):
        from src import keybindings
        from src.tasks.AutoSkipStoryTask import AutoSkipStoryTask
        keybindings.set_active_bindings({"interact": "X", "advance_story": "H"})
        self.assertEqual(keybindings.key_for("interact"), "x")
        self.assertEqual(keybindings.key_for("walk"), "w")

        task = object.__new__(AutoSkipStoryTask)
        task._is_foreground = lambda: True
        task._box_from_target = lambda target, shape: None
        sent = []
        task.send_key = lambda key, after_sleep=0.0: sent.append((key, after_sleep))
        task.info_set = lambda *args: None
        task.log_info = lambda *args: None
        target = SimpleNamespace(kind="subtitle", confidence=0.9)
        with patch("src.tasks.AutoSkipStoryTask.record_diagnostic"), \
                patch("src.tasks.AutoSkipStoryTask.describe_box", return_value={}):
            self.assertTrue(task._send_advance_space(target, stage="test"))
        self.assertEqual(sent, [("h", 0.1)])
        self.assertEqual(task._last_click_at > 0, True)

        keybindings.set_active_bindings(None)
        self.assertEqual(keybindings.key_for("advance_story").casefold(), "space")

    def test_settings_page_edits_saves_rejects_and_warns(self):
        env = os.environ.copy()
        env["QT_QPA_PLATFORM"] = "offscreen"
        env["PYTHONIOENCODING"] = "utf-8"
        broken = str(Path(self.tmp.name) / "broken-keybindings.json")
        script = textwrap.dedent(r'''
            from pathlib import Path
            from PySide6.QtWidgets import QApplication
            from ok.ui.qt.common.config import Language, cfg
            from ok.ui.qt.kit.theme import theme, Theme

            app = QApplication.instance() or QApplication([])
            cfg.language = Language.CHINESE_SIMPLIFIED
            theme.set_theme(Theme.LIGHT)
            theme.install(app)

            from src import keybindings
            from src.keybindings import KeybindingStore
            from src.keybindings_page import KeybindingsPage

            path = __PATH__
            store = KeybindingStore(path)
            page = KeybindingsPage(store=store)
            page.resize(1000, 760)
            page.show()
            app.processEvents()
            try:
                assert page.name == "按键设置", page.name
                assert list(page.combos) == [a.id for a in keybindings.ACTIONS]
                for action in keybindings.ACTIONS:
                    combo = page.combos[action.id]
                    assert combo.findData(action.default.casefold()) >= 0
                    assert combo.currentData() == action.default.casefold()
                assert page.combos["advance_story"].currentText() == "Space"
                assert not page.grab().isNull()

                interact = page.combos["interact"]
                interact.setCurrentIndex(interact.findData("g"))
                back = page.combos["back"]
                back.setCurrentIndex(back.findData("h"))
                page.save_button.click()
                app.processEvents()
                assert "已保存" in page.status_label.text(), page.status_label.text()
                assert keybindings.key_for("interact") == "g"
                assert KeybindingStore(path).load().bindings["back"] == "h"

                # A duplicate is rejected in the page and never reaches disk.
                back.setCurrentIndex(back.findData("g"))
                page.save_button.click()
                app.processEvents()
                assert "同时分配" in page.status_label.text(), page.status_label.text()
                assert KeybindingStore(path).load().bindings["back"] == "h"
                assert keybindings.key_for("back") == "h"

                # Reset fills defaults, but only Save writes and applies them.
                page.reset_button.click()
                app.processEvents()
                assert page.combos["interact"].currentData() == "f"
                assert KeybindingStore(path).load().bindings["interact"] == "g"
                page.save_button.click()
                app.processEvents()
                assert KeybindingStore(path).load().bindings["interact"] == "f"
                assert keybindings.key_for("interact") == "f"

                broken = __BROKEN__
                Path(broken).write_text('{"broken', encoding="utf-8")
                page2 = KeybindingsPage(store=KeybindingStore(broken))
                try:
                    assert "损坏" in page2.status_label.text(), page2.status_label.text()
                    assert page2.combos["interact"].currentData() == "f"
                    assert Path(broken).read_text(encoding="utf-8") == '{"broken'
                finally:
                    page2.deleteLater()
                print("KEYBINDINGS_PAGE_OK")
            finally:
                page.deleteLater()
                app.processEvents()
        ''').replace("__PATH__", repr(str(self.path))).replace(
            "__BROKEN__", repr(broken))
        result = subprocess.run(
            [sys.executable, "-c", script], cwd=ROOT, env=env,
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=90,
        )
        self.assertEqual(result.returncode, 0, msg=result.stdout + "\n" + result.stderr)
        self.assertIn("KEYBINDINGS_PAGE_OK", result.stdout)


if __name__ == "__main__":
    unittest.main()
