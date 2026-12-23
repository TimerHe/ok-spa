"""Run the project's unittest suite with the current Python interpreter.

No arguments runs the whole suite: this is the commit / pull-request gate.
For fast iteration pass selectors to run only related test modules:

    python run_tests.py HotelEngine            # test module name substring
    python run_tests.py tests/TestHotel.py     # one test file
    python run_tests.py src/hotel/engine.py    # tests that import or mention this module
    python run_tests.py --changed              # tests related to changed files
    python run_tests.py --list Hotel           # print the selection, run nothing

A source module is matched against test files that import it (``from src.hotel
import engine`` included) or contain its dotted name (for example in a
``patch("src.hotel.engine.X")`` string). The match is not transitive: shared
infrastructure changes still need the full suite.
"""
from __future__ import annotations

import argparse
import ast
import os
import re
import subprocess
import sys
import unittest
import warnings

ROOT = os.path.dirname(os.path.abspath(__file__))
TESTS_DIRNAME = "tests"


def _test_files(root: str) -> list[str]:
    tests_dir = os.path.join(root, TESTS_DIRNAME)
    return sorted(
        f"{TESTS_DIRNAME}/{name}"
        for name in os.listdir(tests_dir)
        if name.startswith("Test") and name.endswith(".py")
    )


def _source_dotted(rel_path: str) -> str | None:
    rel = rel_path.replace("\\", "/").lstrip("./")
    if not rel.startswith("src/") or not rel.endswith(".py"):
        return None
    parts = rel[:-3].split("/")
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _imported_modules(path: str) -> set[str]:
    """Every dotted name a test file imports, with ``from pkg import name`` assembled."""
    with open(path, encoding="utf-8") as handle:
        source = handle.read()
    with warnings.catch_warnings():
        # Test sources are only scanned, never executed here: their escape
        # sequence warnings are not this command's business.
        warnings.simplefilter("ignore", SyntaxWarning)
        tree = ast.parse(source, filename=path)
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                names.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if module:
                names.add(module)
            for alias in node.names:
                if alias.name != "*":
                    names.add(f"{module}.{alias.name}" if module else alias.name)
    return names


def _references(path: str, dotted: str) -> bool:
    if any(name == dotted or name.startswith(dotted + ".") for name in _imported_modules(path)):
        return True
    with open(path, encoding="utf-8") as handle:
        text = handle.read()
    return re.search(r"(?<![\w.])" + re.escape(dotted) + r"(?![\w])", text) is not None


def _tests_for_source(root: str, rel_path: str, test_files: list[str]) -> list[str]:
    dotted = _source_dotted(rel_path)
    if not dotted:
        return []
    return [
        rel
        for rel in test_files
        if _references(os.path.join(root, rel), dotted)
    ]


def _changed_files(root: str) -> list[str]:
    def git(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", *args], cwd=root, capture_output=True, text=True, check=False
        )

    diff = git("diff", "--name-only", "HEAD")
    if diff.returncode != 0:
        # No HEAD yet (bare init) or not a git repository: let the caller report it.
        return []
    names = set(filter(None, (line.strip() for line in diff.stdout.splitlines())))
    untracked = git("ls-files", "--others", "--exclude-standard")
    names.update(filter(None, (line.strip() for line in untracked.stdout.splitlines())))
    return sorted(names)


def select_tests(
    root: str,
    selectors: list[str] | tuple[str, ...] = (),
    *,
    changed: bool = False,
    changed_files: list[str] | None = None,
) -> tuple[list[str], list[str]]:
    """Return ``(selected test files, problems)`` for the given selectors.

    Test files are paths relative to *root* (``tests/TestX.py``). Problems are
    human-readable messages: any problem makes the selection unusable.
    """
    test_files = _test_files(root)
    picked: set[str] = set()
    problems: list[str] = []

    for raw in selectors:
        selector = raw.strip().replace("\\", "/")
        if os.path.isabs(raw):
            selector = os.path.relpath(raw, root).replace("\\", "/")
        if selector.startswith("./"):
            selector = selector[2:]
        path = os.path.join(root, selector)

        is_source = (
            selector == "src" or selector.startswith("src/") or selector.startswith("src.")
        )
        if is_source:
            base: str | None = None
            if selector.endswith(".py") and os.path.isfile(path):
                base = selector
            elif "/" not in selector:
                stem = selector.replace(".", "/")
                base = next(
                    (
                        candidate
                        for candidate in (stem + ".py", stem + "/__init__.py")
                        if os.path.isfile(os.path.join(root, candidate))
                    ),
                    None,
                )
            if base is None:
                problems.append(f"{raw}: source module not found")
                continue
            related = _tests_for_source(root, base, test_files)
            if related:
                picked.update(related)
            else:
                problems.append(f"{raw}: no test imports or mentions {_source_dotted(base)}")
        elif selector.endswith(".py") or selector.startswith(f"{TESTS_DIRNAME}/"):
            if selector in test_files:
                picked.add(selector)
            else:
                problems.append(f"{raw}: not a tests/Test*.py file")
        else:
            needle = selector.rsplit(".", 1)[-1].lower()
            hits = [rel for rel in test_files if needle in os.path.basename(rel).lower()]
            if hits:
                picked.update(hits)
            else:
                problems.append(f"{raw}: no test file name contains {needle!r}")

    if changed:
        files = _changed_files(root) if changed_files is None else changed_files
        notes: list[str] = []
        for name in files:
            rel = name.replace("\\", "/")
            if rel.startswith(f"{TESTS_DIRNAME}/") and rel in test_files:
                picked.add(rel)
            elif rel.endswith(".py") and rel.startswith("src/"):
                related = _tests_for_source(root, rel, test_files)
                if related:
                    picked.update(related)
                else:
                    notes.append(f"{rel}: no test imports or mentions {_source_dotted(rel)}")
        if not picked and notes:
            problems.extend(notes)
        elif notes:
            print("note: " + "; ".join(notes), file=sys.stderr)

    return sorted(picked), problems


def _build_suite(files: list[str], root: str) -> unittest.TestSuite:
    tests_dir = os.path.join(root, TESTS_DIRNAME)
    loader = unittest.TestLoader()
    suite = unittest.TestSuite()
    for rel in files:
        suite.addTests(
            loader.discover(tests_dir, pattern=os.path.basename(rel), top_level_dir=tests_dir)
        )
    return suite


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run all tests, or only those related to the given selectors."
    )
    parser.add_argument(
        "selectors",
        nargs="*",
        help="test file / test name substring / src module path (see module docstring)",
    )
    parser.add_argument(
        "--changed",
        action="store_true",
        help="also select tests related to changed or untracked files (git)",
    )
    parser.add_argument("--list", action="store_true", help="print the selection and exit")
    args = parser.parse_args(argv)

    previous = os.getcwd()
    os.chdir(ROOT)
    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)
    try:
        if not args.selectors and not args.changed:
            suite = _build_suite(_test_files(ROOT), ROOT)
        else:
            files, problems = select_tests(ROOT, args.selectors, changed=args.changed)
            for problem in problems:
                print(f"[selector] {problem}", file=sys.stderr)
            if problems or not files:
                if not problems:
                    print("[selector] no tests selected", file=sys.stderr)
                return 2
            print(
                f"Selected {len(files)} of {len(_test_files(ROOT))} test modules: "
                + ", ".join(files),
                flush=True,
            )
            if args.list:
                return 0
            suite = _build_suite(files, ROOT)

        result = unittest.TextTestRunner(verbosity=2).run(suite)
        return 0 if result.wasSuccessful() else 1
    finally:
        os.chdir(previous)


if __name__ == "__main__":
    sys.exit(main())
