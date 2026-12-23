"""Contract tests for the single ok-script / pyappify compatibility boundary.

Besides checking the install order, these tests statically scan ``src/`` so a
new compatibility patch cannot quietly bypass the facade: direct writes to
framework modules/classes and references to registered installers outside the
facade (or the installer modules themselves) fail the guard test.
"""

import ast
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from src.compat.ok_script import (
    INSTALLER_REGISTRY,
    attach_executor_clock,
    install as install_ok_compat,
    install_run_controls,
    install_start_controller,
    install_window,
)

ROOT = Path(__file__).resolve().parent.parent
FRAMEWORK_ROOTS = ("ok", "pyappify")
FACADE_PATH = "src/compat/ok_script/__init__.py"

# Installers that are not called directly by ``install()``: nested installers
# are invoked by another registered installer module, window adapters through
# ``install_window`` and the executor clock through ``attach_executor_clock``.
NESTED_INSTALLERS = {
    "install_app_ui_i18n",
    "install_default_appearance",
    "install_native_acrylic",
    "install_hover_help",
}


class _FakeActiveClock:
    pass


def _module(name, **attributes):
    module = types.ModuleType(name)
    module.__dict__.update(attributes)
    return module


# --------------------------------------------------------------------------- #
# AST helpers used by the src/ guard tests
# --------------------------------------------------------------------------- #

def _call_name(func):
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _dotted(node):
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return None


def _is_framework_module_string(node):
    return (
        isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and any(
            node.value == root or node.value.startswith(root + ".")
            for root in FRAMEWORK_ROOTS
        )
    )


def _is_framework_value(value, bound):
    """Whether an expression evaluates to an ok-script / pyappify object."""
    if isinstance(value, ast.Name):
        return value.id in bound
    if isinstance(value, ast.Attribute):
        root = value
        while isinstance(root, ast.Attribute):
            root = root.value
        return isinstance(root, ast.Name) and root.id in bound
    if isinstance(value, ast.Subscript):
        # sys.modules["ok.ui.qt..."]
        target = value.value
        return (
            isinstance(target, ast.Attribute)
            and target.attr == "modules"
            and isinstance(target.value, ast.Name)
            and target.value.id == "sys"
            and _is_framework_module_string(value.slice)
        )
    if isinstance(value, ast.Call):
        name = _dotted(value.func) or ""
        if (
            name == "import_module"
            or name.endswith(".import_module")
            or name in ("__import__", "builtins.__import__")
        ):
            return bool(value.args) and _is_framework_module_string(value.args[0])
    return False


def _framework_bindings(tree):
    """Names in a module that refer to ok-script / pyappify modules or classes."""
    bound = set()
    changed = True
    while changed:
        changed = False
        for node in ast.walk(tree):
            new_names = []
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".")[0]
                    if root in FRAMEWORK_ROOTS:
                        new_names.append(alias.asname or root)
            elif isinstance(node, ast.ImportFrom):
                if node.module and node.module.split(".")[0] in FRAMEWORK_ROOTS:
                    for alias in node.names:
                        if alias.name != "*":
                            new_names.append(alias.asname or alias.name)
            elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                value = node.value
                if value is not None and _is_framework_value(value, bound):
                    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                    new_names.extend(
                        target.id for target in targets if isinstance(target, ast.Name)
                    )
            for name in new_names:
                if name not in bound:
                    bound.add(name)
                    changed = True
    return bound


def _is_framework_object(node, bound):
    """Whether ``node`` is an object living in ok-script / pyappify."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        # String targets such as mock.patch("ok.ui.qt...").
        return _is_framework_module_string(node)
    if isinstance(node, ast.Name):
        return node.id in bound
    if isinstance(node, ast.Attribute):
        return _is_framework_object(node.value, bound)
    if isinstance(node, ast.Subscript):
        target = node.value
        return (
            isinstance(target, ast.Attribute)
            and target.attr == "modules"
            and isinstance(target.value, ast.Name)
            and target.value.id == "sys"
            and _is_framework_module_string(node.slice)
        )
    if isinstance(node, ast.Call):
        # getattr(ok.util.file, "write_json_file") is still a framework target.
        return _is_framework_object(node.func, bound) or any(
            _is_framework_object(arg, bound) for arg in node.args[:1]
        )
    return False


def _target_leaves(target):
    if isinstance(target, (ast.Tuple, ast.List)):
        for element in target.elts:
            yield from _target_leaves(element)
    elif isinstance(target, ast.Starred):
        yield from _target_leaves(target.value)
    else:
        yield target


def _is_framework_write(target, bound):
    if isinstance(target, ast.Attribute):
        return _is_framework_object(target.value, bound)
    if isinstance(target, ast.Subscript):
        container = target.value
        # ok.util.file.__dict__["write_json_file"] = ...
        if (
            isinstance(container, ast.Attribute)
            and container.attr == "__dict__"
            and _is_framework_object(container.value, bound)
        ):
            return True
        # sys.modules["ok.ui.qt..."].attr via subscription on a framework object
        return _is_framework_object(container, bound) and isinstance(
            container, ast.Subscript
        )
    return False


def _framework_writes(tree, bound):
    findings = []
    for node in ast.walk(tree):
        targets = []
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, (ast.AugAssign, ast.AnnAssign)):
            targets = [node.target]
        elif isinstance(node, (ast.For, ast.AsyncFor)):
            targets = [node.target]
        elif isinstance(node, ast.withitem) and node.optional_vars is not None:
            targets = [node.optional_vars]
        elif isinstance(node, ast.Delete):
            targets = node.targets
        for target in targets:
            for leaf in _target_leaves(target):
                if _is_framework_write(leaf, bound):
                    findings.append((node.lineno, ast.unparse(leaf)))
        if isinstance(node, ast.Call):
            name = _dotted(node.func) or ""
            if name in ("setattr", "delattr", "builtins.setattr", "builtins.delattr"):
                if node.args and _is_framework_object(node.args[0], bound):
                    findings.append((node.lineno, ast.unparse(node)))
            elif name in ("patch", "patch.object") or name.endswith((".patch", ".patch.object")):
                if node.args and _is_framework_object(node.args[0], bound):
                    findings.append((node.lineno, ast.unparse(node)))
    return findings


def _installer_references(tree, installer_names):
    findings = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id in installer_names:
            findings.append((node.lineno, node.id))
        elif isinstance(node, ast.Attribute) and node.attr in installer_names:
            findings.append((node.lineno, ast.unparse(node)))
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name in installer_names:
                    findings.append((node.lineno, alias.name))
    return findings


class TestOkScriptCompatibilityFacade(unittest.TestCase):
    def setUp(self):
        self.events = []

    def _installer(self, label, returns=None):
        def install(*args, **kwargs):
            self.events.append((label, args, kwargs))
            return returns

        return install

    def _app(self):
        # ``OK(config)`` has no ``start_controller``: ok-script creates its
        # ``App`` (and the controller) lazily inside ``ok.start()``.
        return types.SimpleNamespace()

    def _modules(self):
        return {
            "src.config_guard": _module(
                "src.config_guard",
                install_config_guard=self._installer("config_guard"),
            ),
            "src.capture_health": _module(
                "src.capture_health",
                install_capture_health=self._installer("capture_health"),
            ),
            "src.capture_fallback": _module(
                "src.capture_fallback",
                install_capture_fallback=self._installer("capture_fallback"),
            ),
            "src.child_session_capture": _module(
                "src.child_session_capture",
                install_child_session_capture=self._installer("child_session_capture"),
            ),
            "src.wgc_compat": _module(
                "src.wgc_compat", install_wgc_compat=self._installer("wgc")
            ),
            "src.runtime_clock": _module(
                "src.runtime_clock",
                ActiveClock=_FakeActiveClock,
                install_executor_clock=self._installer("executor_clock", returns=True),
            ),
            "src.quick_launch": _module(
                "src.quick_launch",
                install_game_launch=self._installer("game_launch"),
            ),
            "src.resolution": _module(
                "src.resolution",
                install_resolution_check=self._installer("resolution_check"),
            ),
            "src.game_focus": _module(
                "src.game_focus", install_task_focus=self._installer("task_focus")
            ),
            "src.admin_mode_ui": _module(
                "src.admin_mode_ui", install_admin_mode=self._installer("admin_mode")
            ),
            "src.run_state_notify": _module(
                "src.run_state_notify",
                install_run_toggle_notifications=self._installer("run_toggle_notifications"),
            ),
            "src.compat.ok_script.run_controls_adapter": _module(
                "src.compat.ok_script.run_controls_adapter",
                install_run_monitors=self._installer("run_monitors", returns=True),
            ),
            "src.screenshot_privacy": _module(
                "src.screenshot_privacy",
                install_screenshot_privacy=self._installer("privacy"),
            ),
            "src.error_screenshots": _module(
                "src.error_screenshots",
                install_error_screenshots=self._installer("error_screenshots"),
            ),
            "src.log_export": _module(
                "src.log_export", install_log_export=self._installer("log_export")
            ),
            "src.shortcut_policy": _module(
                "src.shortcut_policy", disable_auto_shortcuts=self._installer("shortcuts")
            ),
            "src.startup_policy": _module(
                "src.startup_policy",
                disable_auto_start_game=self._installer("autostart"),
                prefer_manual_child_session_start=self._installer("child_session"),
            ),
            "src.child_session_python": _module(
                "src.child_session_python",
                install_child_session_python_patch=self._installer("child_session_python"),
            ),
            "src.child_session_launch_guard": _module(
                "src.child_session_launch_guard",
                install_child_session_launch_guard=self._installer("child_session_launch_guard"),
            ),
            "src.child_session_safety": _module(
                "src.child_session_safety",
                install_child_session_safety=self._installer("child_session_safety"),
            ),
            "src.child_session_launch": _module(
                "src.child_session_launch",
                install_child_session_game_launch=self._installer("child_session_launch"),
            ),
            "src.mcp_task_guard": _module(
                "src.mcp_task_guard", install_mcp_task_guard=self._installer("mcp")
            ),
            "src.update_mirror": _module(
                "src.update_mirror",
                install_update_mirror=self._installer("mirror"),
                install_update_mirror_ui=self._installer("mirror_ui"),
            ),
            "src.update_versions": _module(
                "src.update_versions", install_update_versions=self._installer("versions")
            ),
            "src.dev_update_source": _module(
                "src.dev_update_source",
                install_dev_update_source=self._installer("dev_source"),
            ),
            "src.update_source_ui": _module(
                "src.update_source_ui", install_update_source_ui=self._installer("source_ui")
            ),
            "src.update_changelog_ui": _module(
                "src.update_changelog_ui",
                install_update_changelog_ui=self._installer("changelog_ui"),
            ),
            "src.task_ui_i18n": _module(
                "src.task_ui_i18n", install_task_ui_i18n=self._installer("task_i18n")
            ),
            "src.template_groups_ui": _module(
                "src.template_groups_ui",
                install_template_groups=self._installer("template_groups"),
            ),
            "src.ui_polish": _module(
                "src.ui_polish", install_ui_polish=self._installer("ui_polish")
            ),
            "src.run_bar_phase": _module(
                "src.run_bar_phase", install_run_bar_phase=self._installer("run_bar_phase")
            ),
            "src.child_session_methods": _module(
                "src.child_session_methods",
                install_child_session_methods=self._installer("child_session_methods"),
            ),
        }

    def _call(self, *args, **kwargs):
        with patch.dict(sys.modules, self._modules()):
            install_ok_compat(*args, **kwargs)
        return self.events

    def test_preconstruction_installs_foundations_and_wgc_probe(self):
        events = self._call()

        self.assertEqual(
            events,
            [
                ("config_guard", (), {}),
                ("capture_health", (), {}),
                ("capture_fallback", (), {}),
                ("child_session_capture", (), {}),
                ("wgc", (), {}),
            ],
        )

    def test_full_mode_preserves_startup_order_and_forwards_rid(self):
        app = self._app()
        events = self._call(app, rid="test-rid")

        self.assertEqual(
            events,
            [
                ("config_guard", (), {}),
                ("capture_health", (), {}),
                ("capture_fallback", (), {}),
                ("child_session_capture", (), {}),
                ("privacy", (app,), {}),
                ("error_screenshots", (app,), {}),
                ("log_export", (), {}),
                ("child_session_python", (), {}),
                ("child_session_safety", (), {}),
                ("child_session_launch_guard", (), {}),
                ("shortcuts", (app,), {}),
                ("autostart", (app,), {}),
                ("child_session", (), {}),
                ("child_session_launch", (app,), {}),
                ("mcp", (), {}),
                ("mirror", (), {}),
                ("versions", (), {}),
                ("dev_source", ("test-rid",), {}),
                ("source_ui", (), {}),
                ("mirror_ui", (), {}),
                ("changelog_ui", (), {}),
                ("task_i18n", (), {}),
                ("template_groups", (), {}),
                ("ui_polish", (), {}),
                ("run_bar_phase", (), {}),
                ("child_session_methods", (), {}),
            ],
        )

    def test_minimal_mode_keeps_debug_and_web_launchers_light(self):
        app = self._app()
        events = self._call(app, mode="minimal", rid="ignored")

        self.assertEqual(
            events,
            [
                ("config_guard", (), {}),
                ("capture_health", (), {}),
                ("capture_fallback", (), {}),
                ("child_session_capture", (), {}),
                ("error_screenshots", (app,), {}),
                ("log_export", (), {}),
                ("child_session_python", (), {}),
                ("child_session_safety", (), {}),
                ("child_session_launch_guard", (), {}),
                ("shortcuts", (app,), {}),
                ("autostart", (app,), {}),
                ("child_session", (), {}),
                ("child_session_launch", (app,), {}),
                ("task_i18n", (), {}),
                ("template_groups", (), {}),
                ("ui_polish", (), {}),
                ("run_bar_phase", (), {}),
                ("child_session_methods", (), {}),
            ],
        )

    def test_install_window_routes_through_window_ui_adapters(self):
        window = object()
        with patch.dict(sys.modules, self._modules()):
            install_window(window)

        self.assertEqual(
            self.events,
            [
                ("admin_mode", (window,), {}),
                ("run_toggle_notifications", (window,), {}),
            ],
        )

    def test_install_start_controller_routes_through_facade_adapters(self):
        controller = object()
        app = types.SimpleNamespace(start_controller=controller)

        with patch.dict(sys.modules, self._modules()):
            result = install_start_controller(app)

        self.assertIs(result, True)
        self.assertEqual(
            self.events,
            [
                ("game_launch", (controller,), {}),
                ("resolution_check", (controller,), {}),
                ("task_focus", (controller,), {}),
            ],
        )

    def test_install_start_controller_defaults_to_framework_app(self):
        controller = object()
        og = types.SimpleNamespace(app=types.SimpleNamespace(start_controller=controller))

        with patch.dict(sys.modules, self._modules()), patch("ok.og", og):
            result = install_start_controller()

        self.assertIs(result, True)
        self.assertEqual(
            [label for label, _, _ in self.events],
            ["game_launch", "resolution_check", "task_focus"],
        )
        self.assertTrue(all(args == (controller,) for _, args, _ in self.events))

    def test_install_start_controller_fails_closed_without_controller(self):
        og = types.SimpleNamespace(app=None)

        with patch.dict(sys.modules, self._modules()), patch("ok.og", og), patch(
            "ok.Logger"
        ) as logger_cls:
            result = install_start_controller()

        self.assertIs(result, False)
        self.assertEqual(self.events, [])
        logger_cls.get_logger.return_value.error.assert_called_once()

    def test_globals_installs_start_controller_when_app_is_constructed(self):
        from src.globals import Globals

        with patch("src.compat.ok_script.install_start_controller") as installer:
            Globals(None)

        installer.assert_called_once_with()

    def test_install_run_controls_routes_through_facade_adapter(self):
        owner = object()
        with patch.dict(sys.modules, self._modules()):
            result = install_run_controls(owner)

        self.assertIs(result, True)
        self.assertEqual(self.events, [("run_monitors", (owner,), {})])

    def test_attach_executor_clock_only_installs_for_active_clock(self):
        executor = object()
        clock = _FakeActiveClock()
        with patch.dict(sys.modules, self._modules()):
            self.assertTrue(attach_executor_clock(executor, clock=clock))
            self.assertFalse(attach_executor_clock(executor, clock=object()))

        self.assertEqual(self.events, [("executor_clock", (executor, clock), {})])

    def test_attach_executor_clock_swallows_installer_errors(self):
        executor = object()
        clock = _FakeActiveClock()

        def boom(*args, **kwargs):
            raise RuntimeError("boom")

        modules = self._modules()
        modules["src.runtime_clock"] = _module(
            "src.runtime_clock", ActiveClock=_FakeActiveClock, install_executor_clock=boom
        )
        with patch.dict(sys.modules, modules), patch("ok.Logger") as logger_cls:
            self.assertFalse(attach_executor_clock(executor, clock=clock))

        logger_cls.get_logger.assert_called_once()
        self.assertTrue(logger_cls.get_logger.return_value.warning.called)

    def test_unknown_mode_fails_before_installing_anything(self):
        with self.assertRaises(ValueError):
            self._call(object(), mode="unknown")

        self.assertEqual(self.events, [])

    def test_entry_points_only_call_the_facade(self):
        expectations = {
            "main.py": {"rid"},
            "main_debug.py": {"mode"},
            "web_main.py": {"mode"},
            "web_main_debug.py": {"mode"},
        }
        installer_names = set(INSTALLER_REGISTRY)
        installer_modules = set(INSTALLER_REGISTRY.values())
        for filename, expected_kwargs in expectations.items():
            tree = ast.parse((ROOT / filename).read_text(encoding="utf-8"), filename)
            facade_aliases = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    names = {alias.name for alias in node.names}
                    if node.module == "src.compat.ok_script":
                        for alias in node.names:
                            if alias.name == "install":
                                facade_aliases.add(alias.asname or "install")
                        continue
                    self.assertFalse(
                        names & installer_names,
                        f"{filename} imports a compatibility installer directly: "
                        f"{sorted(names & installer_names)}",
                    )
                    self.assertFalse(
                        node.module in installer_modules,
                        f"{filename} imports an installer module directly: {node.module}",
                    )
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertNotIn(alias.name, installer_modules, filename)
            self.assertEqual(len(facade_aliases), 1, filename)
            alias = facade_aliases.pop()
            calls = sorted(
                (
                    node
                    for node in ast.walk(tree)
                    if isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id == alias
                ),
                key=lambda node: (node.lineno, node.col_offset),
            )
            self.assertEqual(len(calls), 2, filename)
            first, second = calls
            self.assertEqual(first.args, [], filename)
            self.assertEqual(first.keywords, [], filename)
            app_name = _ok_assignment_name(tree)
            self.assertIsNotNone(app_name, filename)
            self.assertEqual(len(second.args), 1, filename)
            self.assertIsInstance(second.args[0], ast.Name, filename)
            self.assertEqual(second.args[0].id, app_name, filename)
            kwargs = {keyword.arg: keyword.value for keyword in second.keywords}
            self.assertEqual(set(kwargs), expected_kwargs, filename)
            if "mode" in kwargs:
                self.assertIsInstance(kwargs["mode"], ast.Constant, filename)
                self.assertEqual(kwargs["mode"].value, "minimal", filename)
            else:
                self.assertEqual(
                    ast.unparse(kwargs["rid"]), "config.get('mirrorchyan_rid')", filename
                )

            ok_calls = [
                node
                for node in ast.walk(tree)
                if isinstance(node, ast.Call) and _call_name(node.func) == "OK"
            ]
            start_calls = [
                node
                for node in ast.walk(tree)
                if isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "start"
            ]
            self.assertEqual(len(ok_calls), 1, filename)
            self.assertEqual(len(start_calls), 1, filename)
            self.assertLess(first.lineno, ok_calls[0].lineno, filename)
            self.assertLess(ok_calls[0].lineno, second.lineno, filename)
            self.assertLess(second.lineno, start_calls[0].lineno, filename)

    def test_installer_registry_matches_real_definitions(self):
        facade_tree = ast.parse(
            (ROOT / FACADE_PATH).read_text(encoding="utf-8"), FACADE_PATH
        )
        facade_calls = {
            node.func.id
            for node in ast.walk(facade_tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
        }
        for function_name, module_name in INSTALLER_REGISTRY.items():
            path = ROOT / (module_name.replace(".", "/") + ".py")
            self.assertTrue(path.is_file(), f"{module_name} has no module file")
            tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
            definitions = {
                node.name
                for node in tree.body
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            }
            self.assertIn(
                function_name,
                definitions,
                f"{function_name} is not defined at top level of {module_name}",
            )
            if function_name not in NESTED_INSTALLERS:
                self.assertIn(
                    function_name,
                    facade_calls,
                    f"{function_name} is registered but never called by the facade",
                )

    def test_src_framework_patches_only_live_in_registered_installers(self):
        installer_names = set(INSTALLER_REGISTRY)
        installer_modules = set(INSTALLER_REGISTRY.values())
        violations = []
        for path in sorted((ROOT / "src").rglob("*.py")):
            relative = path.relative_to(ROOT).as_posix()
            if relative == FACADE_PATH:
                continue
            module_name = relative[: -len(".py")].replace("/", ".")
            if module_name.endswith(".__init__"):
                module_name = module_name[: -len(".__init__")]
            if module_name in installer_modules:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"), relative)
            bound = _framework_bindings(tree)
            for lineno, expression in _framework_writes(tree, bound):
                violations.append(
                    f"{relative}:{lineno}: writes ok-script/pyappify state "
                    f"outside a registered installer: {expression}"
                )
            for lineno, name in _installer_references(tree, installer_names):
                violations.append(
                    f"{relative}:{lineno}: uses compatibility installer {name} "
                    "outside the facade"
                )
        self.assertEqual(
            violations,
            [],
            "src/ must patch ok-script/pyappify only through the compatibility "
            "facade:\n" + "\n".join(violations),
        )


def _ok_assignment_name(tree):
    """Return the variable receiving ``OK(config)`` in an entry point."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            if _call_name(node.value.func) == "OK":
                target = node.targets[0]
                if isinstance(target, ast.Name):
                    return target.id
    return None


class TestStartControllerContract(unittest.TestCase):
    """Pins the StartController surfaces wrapped by the start-controller adapters.

    ``src.quick_launch.install_game_launch`` replaces ``start_device`` and then
    waits with ``_wait_until_started_window_stable()`` /
    ``_wait_until_device_ready()`` and calls ``resize_to_requested_size()``.
    ``_cancellation_scope`` reads the optional ``_cancelled`` and
    ``_is_taskless_controller_start`` reads the optional ``starting`` /
    ``_active_task`` (missing ones degrade instead of raising).
    ``src.game_focus`` wraps ``do_start``; ``src.resolution`` wraps
    ``check_resolution`` and calls ``try_capture_a_frame`` / ``tr``.

    ok-script 3.0.31 has no public equivalent for the two post-launch waits.
    If these pin tests fail after an upgrade, adapt the wrappers (or drop them
    once the framework exposes public equivalents) instead of letting an
    AttributeError surface during a launch.
    """

    def test_pinned_ok_script_start_controller_surface_is_present(self):
        import inspect
        from importlib.metadata import version
        from ok.core.start_controller import StartController

        self.assertEqual(version("ok-script"), "3.0.31")
        for name in (
            "start_device", "do_start", "check_resolution", "resize_to_requested_size",
            "try_capture_a_frame", "tr", "_wait_until_started_window_stable",
            "_wait_until_device_ready", "_cancelled",
        ):
            self.assertTrue(callable(getattr(StartController, name, None)), name)
        for name in ("task", "exit_after", "from_queue"):
            self.assertIn(name, inspect.signature(StartController.do_start).parameters)
        self.assertIn("frame", inspect.signature(StartController.check_resolution).parameters)

        # ``starting`` is a plain instance attribute set in __init__; ``_active_task``
        # only exists while do_start runs.  Pin both attribute names ok-spa reads to
        # tell a task-less start from a task start.
        self.assertIn("self.starting = False", inspect.getsource(StartController.__init__))
        self.assertIn("_active_task", inspect.getsource(StartController.do_start))


if __name__ == "__main__":
    unittest.main()
