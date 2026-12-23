"""Tests for run_tests.py's selector used for fast iteration."""
from __future__ import annotations

import contextlib
import io
import os
import sys
import tempfile
import unittest
import uuid
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import run_tests


class SelectorTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = self._tmp.name
        os.makedirs(os.path.join(self.root, "tests"))
        os.makedirs(os.path.join(self.root, "src", "hotel"))
        self._write("src/hotel/__init__.py", "")
        self._write("src/hotel/engine.py", "X = 1\n")
        self._write("src/hotel/vision.py", "Y = 1\n")
        self._write("tests/TestAlpha.py", "from src.hotel import engine\n")
        self._write("tests/TestBeta.py", "from src.hotel.vision import Y\n")
        self._write("tests/TestGamma.py", "PATCH = 'src.hotel.engine.X'\n")
        self._write("tests/TestDelta.py", "import os\n")

    def _write(self, rel, text):
        path = os.path.join(self.root, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)

    def test_no_selectors_selects_nothing(self):
        self.assertEqual(([], []), run_tests.select_tests(self.root))

    def test_test_name_substring_and_dotted_name(self):
        picked, problems = run_tests.select_tests(self.root, ["alpha"])
        self.assertEqual((["tests/TestAlpha.py"], []), (picked, problems))
        picked, problems = run_tests.select_tests(self.root, ["tests.TestGamma"])
        self.assertEqual((["tests/TestGamma.py"], []), (picked, problems))

    def test_test_file_path(self):
        picked, problems = run_tests.select_tests(self.root, ["tests/TestDelta.py"])
        self.assertEqual((["tests/TestDelta.py"], []), (picked, problems))

    def test_source_path_matches_imports_and_mentions(self):
        # TestAlpha uses ``from src.hotel import engine``; TestGamma only has the
        # dotted name in a patch string. TestBeta targets a sibling module.
        picked, problems = run_tests.select_tests(self.root, ["src/hotel/engine.py"])
        self.assertEqual((["tests/TestAlpha.py", "tests/TestGamma.py"], []), (picked, problems))

    def test_dotted_source_module(self):
        picked, problems = run_tests.select_tests(self.root, ["src.hotel.vision"])
        self.assertEqual((["tests/TestBeta.py"], []), (picked, problems))

    def test_changed_files_map_sources_and_tests(self):
        picked, problems = run_tests.select_tests(
            self.root,
            changed=True,
            changed_files=["src/hotel/vision.py", "tests/TestDelta.py", "README.md"],
        )
        self.assertEqual((["tests/TestBeta.py", "tests/TestDelta.py"], []), (picked, problems))

    def test_changed_files_that_are_only_docs_select_nothing(self):
        picked, problems = run_tests.select_tests(
            self.root, changed=True, changed_files=["README.md"]
        )
        self.assertEqual(([], []), (picked, problems))

    def test_unknown_selector_is_reported(self):
        for selector in ("NopeMissing", "src.hotel.missing", "src/hotel/missing.py"):
            with self.subTest(selector=selector):
                picked, problems = run_tests.select_tests(self.root, [selector])
                self.assertEqual([], picked)
                self.assertEqual(1, len(problems))

    def test_test_mentioned_only_in_patch_string_is_still_matched(self):
        self._write("src/hotel/other.py", "Z = 1\n")
        self._write("tests/TestEpsilon.py", "PATCH = 'src.hotel.other.Z'\n")
        picked, problems = run_tests.select_tests(self.root, ["src/hotel/other.py"])
        self.assertEqual((["tests/TestEpsilon.py"], []), (picked, problems))


class MainTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = self._tmp.name
        os.makedirs(os.path.join(self.root, "tests"))
        suffix = uuid.uuid4().hex[:10]
        self.pass_name = f"TestPass{suffix}"
        self.fail_name = f"TestFail{suffix}"
        self._write(
            f"tests/{self.pass_name}.py",
            _TEST_BODY.format(name=self.pass_name, assertion="self.assertTrue(True)"),
        )
        self._write(
            f"tests/{self.fail_name}.py",
            _TEST_BODY.format(name=self.fail_name, assertion="self.assertTrue(False)"),
        )
        saved_path = list(sys.path)
        self.addCleanup(lambda: sys.path.__setitem__(slice(None), saved_path))
        names = (self.pass_name, self.fail_name)
        self.addCleanup(lambda: [sys.modules.pop(name, None) for name in names])

    def _write(self, rel, text):
        with open(os.path.join(self.root, *rel.split("/")), "w", encoding="utf-8") as handle:
            handle.write(text)

    def _call(self, argv):
        out = io.StringIO()
        err = io.StringIO()
        with patch.object(run_tests, "ROOT", self.root), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = run_tests.main(argv)
        return code, out.getvalue() + err.getvalue()

    def test_list_prints_selection_without_running(self):
        code, out = self._call(["--list", self.pass_name])
        self.assertEqual(0, code)
        self.assertIn(
            f"Selected 1 of 2 test modules: tests/{self.pass_name}.py", out
        )
        self.assertNotIn("Ran ", out)

    def test_selector_runs_only_matching_module(self):
        code, combined = self._call([self.pass_name])
        self.assertEqual(0, code)
        self.assertIn("Ran 1 test", combined)
        self.assertNotIn(f"tests/{self.fail_name}.py", combined)

    def test_failing_selected_module_returns_one(self):
        code, combined = self._call([self.fail_name])
        self.assertEqual(1, code)
        self.assertIn("Ran 1 test", combined)

    def test_no_selector_still_runs_the_whole_suite(self):
        code, combined = self._call([])
        self.assertEqual(1, code)  # the failing module makes the run fail
        self.assertIn("Ran 2 tests", combined)

    def test_unknown_selector_returns_two(self):
        code, _combined = self._call(["NoSuchTest"])
        self.assertEqual(2, code)


_TEST_BODY = '''import unittest


class {name}(unittest.TestCase):
    def test_case(self):
        {assertion}
'''


if __name__ == "__main__":
    unittest.main()
