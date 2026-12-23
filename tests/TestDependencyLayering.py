"""Architecture guard for the ``src`` dependency graph.

Two layering rules are locked in here:

* Module-level imports never form a cycle, so importing any ``src`` module is
  independent of import order.
* Deferred (function-level) imports may only close a cycle through the
  ok-script compatibility facade ``src.compat.ok_script``, the composition
  root that wires framework installers.  Removing that one node must leave the
  graph acyclic.

Everything is checked statically with ``ast`` only: no src module is imported
and no game/session is touched.
"""
from __future__ import annotations

import ast
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
FACADE = "src.compat.ok_script"
_IMPORTS: tuple[dict[str, set[str]], dict[str, set[str]]] | None = None


def _module_name(path: pathlib.Path) -> str:
    parts = list(path.relative_to(ROOT).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _imported_names(path: pathlib.Path, module: str, node: ast.AST) -> set[str]:
    """Names an Import/ImportFrom node refers to, relative imports expanded."""
    if isinstance(node, ast.Import):
        return {alias.name for alias in node.names}
    if not isinstance(node, ast.ImportFrom):
        return set()
    base = node.module or ""
    if node.level:
        package = module.split(".")
        if path.name != "__init__.py":
            package = package[:-1]
        package = package[: len(package) - node.level + 1]
        base = ".".join(package + ([base] if base else []))
    names = {base} if base else set()
    names.update(f"{base}.{alias.name}" if base else alias.name for alias in node.names)
    return names


def _collect_imports() -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    """Return (module-level imports, all imports including deferred ones)."""
    global _IMPORTS
    if _IMPORTS is not None:
        return _IMPORTS
    paths = sorted(SRC.rglob("*.py"))
    modules = {_module_name(path) for path in paths}
    top_level: dict[str, set[str]] = {}
    everything: dict[str, set[str]] = {}

    def resolve(name: str) -> str | None:
        while name:
            if name in modules:
                return name
            name = name.rpartition(".")[0]
        return None

    for path in paths:
        module = _module_name(path)
        tree = ast.parse(path.read_text(encoding="utf-8"))
        top_names: set[str] = set()
        for node in tree.body:
            top_names |= _imported_names(path, module, node)
        all_names: set[str] = set()
        for node in ast.walk(tree):
            all_names |= _imported_names(path, module, node)
        top_level[module] = {r for n in top_names if (r := resolve(n)) and r != module}
        everything[module] = {r for n in all_names if (r := resolve(n)) and r != module}
    _IMPORTS = (top_level, everything)
    return _IMPORTS


def _cycles(graph: dict[str, set[str]]) -> list[list[str]]:
    """Strongly connected components with more than one module (Tarjan)."""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    found: list[list[str]] = []
    counter = [0]

    def strong(v: str) -> None:
        index[v] = low[v] = counter[0]
        counter[0] += 1
        stack.append(v)
        on_stack.add(v)
        for w in graph.get(v, ()):
            if w not in index:
                strong(w)
                low[v] = min(low[v], low[w])
            elif w in on_stack:
                low[v] = min(low[v], index[w])
        if low[v] == index[v]:
            component = []
            while True:
                w = stack.pop()
                on_stack.discard(w)
                component.append(w)
                if w == v:
                    break
            if len(component) > 1:
                found.append(sorted(component))

    sys.setrecursionlimit(10000)
    for node in sorted(graph):
        if node not in index:
            strong(node)
    return sorted(found, key=len, reverse=True)


class DependencyLayeringTests(unittest.TestCase):
    def test_module_level_imports_are_acyclic(self):
        top_level, _ = _collect_imports()
        cycles = _cycles(top_level)
        self.assertEqual([], cycles, "module-level import cycle(s) found")

    def test_deferred_cycles_only_pass_through_the_compat_facade(self):
        _, everything = _collect_imports()
        without_facade = {
            module: {target for target in targets if target != FACADE}
            for module, targets in everything.items()
            if module != FACADE
        }
        cycles = _cycles(without_facade)
        self.assertEqual(
            [],
            cycles,
            "import cycle(s) avoiding the composition root src.compat.ok_script found: "
            + ", ".join("{" + ", ".join(cycle) + "}" for cycle in cycles),
        )


class ExtractedLeafTests(unittest.TestCase):
    """The leaves extracted from the layered modules must stay leaves."""

    def test_pure_leaf_modules_have_no_src_imports(self):
        top_level, _ = _collect_imports()
        leaves = ("src.click_timing", "src.error_artifacts", "src.ui_dialogs", "src.child_session_log")
        for module in leaves:
            with self.subTest(module=module):
                self.assertIn(module, top_level, "extracted leaf module is missing")
                self.assertEqual(set(), top_level[module])

    def test_config_options_does_not_import_its_consumers(self):
        _, everything = _collect_imports()
        consumers = {"src.config", "src.quick_launch", "src.screenshot_privacy", "src.auto_start"}
        self.assertEqual(set(), everything.get("src.config_options", set()) & consumers)

    def test_cardgame_shared_does_not_import_runner_pilot_or_shop(self):
        _, everything = _collect_imports()
        hosts = {"src.cardgame.runner", "src.cardgame.pilot", "src.cardgame.shop"}
        self.assertEqual(set(), everything.get("src.cardgame.shared", set()) & hosts)

    def test_foreground_click_no_longer_imports_the_daily_rewards_panel(self):
        _, everything = _collect_imports()
        self.assertNotIn("src.daily_rewards", everything.get("src.foreground_click", set()))


if __name__ == "__main__":
    unittest.main()
