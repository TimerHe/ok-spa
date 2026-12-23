"""Run the project's full local checks: unit tests, i18n consistency, strict docs build.

This is the commit / pull-request gate. During iteration run only related tests
with ``python run_tests.py <selector>`` (see run_tests.py --help).

Usage:
    python tools/check.py [--skip-docs] [--skip-i18n]
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _run(name: str, args: list[str]) -> int:
    print(f"\n==> {name}: {' '.join(args)}", flush=True)
    proc = subprocess.run(args, cwd=ROOT, env=os.environ.copy())
    if proc.returncode != 0:
        print(f"[FAILED] {name} exited with {proc.returncode}", file=sys.stderr)
    return proc.returncode


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skip-docs", action="store_true")
    parser.add_argument("--skip-i18n", action="store_true")
    args = parser.parse_args()

    steps: list[tuple[str, list[str]]] = [
        ("unit tests", [sys.executable, os.path.join("run_tests.py")]),
    ]
    if not args.skip_i18n:
        helper = os.path.join(
            ".agents", "skills", "ok-script-i18n", "scripts", "task_i18n_helper.py"
        )
        if os.path.isfile(os.path.join(ROOT, helper)):
            steps.append(
                ("i18n check", [sys.executable, helper, "check", "--i18n", "i18n"])
            )
        else:
            print(f"[skip] i18n helper not found: {helper}")
    if not args.skip_docs:
        steps.append(("docs build", [sys.executable, "-m", "mkdocs", "build", "--strict"]))

    for name, cmd in steps:
        rc = _run(name, cmd)
        if rc != 0:
            return rc
    print("\nAll checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
