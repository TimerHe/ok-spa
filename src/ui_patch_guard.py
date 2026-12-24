"""Runtime contracts for monkey patches applied to the pinned ok-script UI.

The UI integrations in this project replace or subclass classes from the
``ok`` package.  Those classes are not a public plugin API, so installing a
patch against an unexpected ok-script version can break startup in subtle
ways.  Each installer calls :func:`guard_ui_patch` first: the patch is only
applied when the installed version and the upstream attributes it relies on
are present, and - when the installer passes ``signatures`` - the upstream
callables still accept the positional parameters the wrapper forwards.
Otherwise the stock ok-script UI is kept and the reason is logged.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import importlib
import importlib.metadata
import inspect

from ok import Logger


logger = Logger.get_logger(__name__)

# Keep this in sync with the exact pin in pyproject.toml.  The UI patches are
# written and tested against this build of ok-script.
SUPPORTED_OK_SCRIPT_VERSION = "3.0.31"

UI_POLISH_REQUIREMENTS: dict[str, tuple[str, ...]] = {
    "ok.ui.qt.tasks.tasks_page": (
        "TaskIconTile",
        "TaskIconTile.__init__",
        "TaskIconTile.refresh",
        "TaskRow",
        "TaskRow.__init__",
        "TaskRow.refresh",
        "TaskDetail",
        "TaskDetail.__init__",
        "TaskDetail.refresh",
        "TaskDetail.show_task",
        "TaskDetail.reset_config",
        "TaskDetail._show_tab",
        "TasksPage",
        "TasksPage.__init__",
        "ROW_HEIGHT",
        "TRIGGER_LIST_MAX_HEIGHT",
    ),
    "ok.ui.qt.settings.config_section": (
        "ConfigSection",
        "ConfigSection.__init__",
        "ConfigSection.reset_clicked",
    ),
    "ok.ui.qt.settings.settings_page": (
        "ConfigSection",
        "SettingsPage",
        "SettingsPage.__init__",
        "SettingsPage._sync_anchor",
    ),
    "ok.ui.qt.settings.GlobalConfigTab": (
        "ConfigSection",
        "GlobalConfigTab",
        "GlobalConfigTab.__init__",
    ),
    "ok.ui.qt.tasks.config_editors": (
        "LineEditEditor",
        "LineEditEditor.__init__",
        "LineEditEditor.set_control",
    ),
}

TEMPLATE_GROUPS_REQUIREMENTS: dict[str, tuple[str, ...]] = {
    "ok.ui.qt.tasks.TemplateTab": (
        "TemplateTab",
        "TemplateTab.__init__",
        "TemplateTab.init_ui",
        "TemplateTab._on_load_finished",
        "TemplateTab.apply_filter",
        "TemplateTab._update_selection_buttons",
        "TemplateTab.delete_image",
        "TemplateTab._add_image_to_coco",
    ),
}

RUN_BAR_PHASE_REQUIREMENTS: dict[str, tuple[str, ...]] = {
    "ok.ui.qt.shell.run_bar": (
        "RunBar",
        "RunBar.refresh",
    ),
}

CHILD_START_REQUIREMENTS: dict[str, tuple[str, ...]] = {
    "ok.core.start_controller": (
        "StartController.start", "StartController.do_start", "StartController._do_start",
        "StartController._start_child_session", "StartController._wait_until_device_ready",
        "StartController._cancel_requested", "StartController._cancelled", "StartController.cancel_start",
    ),
    "ok.device.DeviceManager": (
        "DeviceManager.child_session_client", "DeviceManager.uses_child_session", "DeviceManager.do_refresh",
    ),
    "ok.device.capture_methods.child_session": (
        "ChildSessionWindow.capture_target_signature", "ChildSessionWindow.exists",
        "ChildSessionWindow.bring_to_front", "ChildSessionWindow.is_child_session",
    ),
    "ok.child_session.client": ("AgentClient.try_call", "AgentClient.wait_until_reachable"),
    "ok.task.TaskExecutor": ("TaskExecutor.method", "TaskExecutor.interaction"),
}

CHILD_SESSION_CAPTURE_REQUIREMENTS: dict[str, tuple[str, ...]] = {
    "ok.device.capture_methods.child_session": (
        "ChildSessionCaptureMethod.__init__",
        "ChildSessionCaptureMethod.do_get_frame",
        "ChildSessionCaptureMethod.close",
    ),
    "ok.child_session.client": (
        "AgentClient.frame", "AgentClient.close", "AgentClient.request",
        "AgentClient._connect", "AgentClient.agent_info",
    ),
}

CHILD_SESSION_METHODS_REQUIREMENTS: dict[str, tuple[str, ...]] = {
    "ok.ui.qt.child_session.child_session_tab": (
        "ChildSessionTab",
        "ChildSessionTab.__init__",
        "ChildSessionTab._apply_status",
        "ChildSessionTab.enable_child_sessions",
        "ChildSessionTab._on_login_complete",
        "ChildSessionTab.stop_session",
    ),
    "ok.device.DeviceManager": (
        "DeviceManager",
        "DeviceManager.close",
    ),
}

CHILD_SESSION_CAPTURE_SIGNATURES: dict[str, dict[str, tuple[str, ...]]] = {
    "ok.device.capture_methods.child_session": {
        "ChildSessionCaptureMethod.__init__": ("self", "client", "window", "exit_event"),
        "ChildSessionCaptureMethod.do_get_frame": ("self",),
        "ChildSessionCaptureMethod.close": ("self",),
    },
    "ok.child_session.client": {
        "AgentClient.frame": ("self",),
        "AgentClient.close": ("self",),
        "AgentClient.request": ("self", "cmd"),
        "AgentClient._connect": ("self",),
        "AgentClient.agent_info": ("self",),
    },
}

CHILD_SESSION_WINDOW_REQUIREMENTS: dict[str, tuple[str, ...]] = {
    "ok.device.capture_methods.child_session": (
        "ChildSessionWindow.__init__",
        "ChildSessionWindow.info",
        "ChildSessionWindow.stop",
    ),
}

CHILD_SESSION_WINDOW_SIGNATURES: dict[str, dict[str, tuple[str, ...]]] = {
    "ok.device.capture_methods.child_session": {
        "ChildSessionWindow.__init__": ("self", "client", "exit_event"),
        "ChildSessionWindow.info": ("self", "refresh"),
        "ChildSessionWindow.stop": ("self",),
    },
}

CHILD_SESSION_METHODS_SIGNATURES: dict[str, dict[str, tuple[str, ...]]] = {
    "ok.ui.qt.child_session.child_session_tab": {
        "ChildSessionTab.__init__": ("self", "config", "device_manager"),
        "ChildSessionTab._apply_status": ("self", "status"),
        "ChildSessionTab.enable_child_sessions": ("self",),
        "ChildSessionTab._on_login_complete": ("self",),
        "ChildSessionTab.stop_session": ("self",),
    },
    "ok.device.DeviceManager": {
        "DeviceManager.close": ("self",),
    },
}

# Host-side contract for the child-session input safety adapter.  The wrapper
# installed into the generated agent script uses the smaller agent-side
# contract below instead, because the host-only entry points are not needed
# there.
CHILD_SESSION_SAFETY_SIGNATURES: dict[str, dict[str, tuple[str, ...]]] = {
    "ok.child_session.host": {
        "agent_script": (),
        "autostart_arguments": ("project",),
        "install_autostart": ("project",),
        "shortcut_path": ("project",),
    },
    "ok.child_session.agent_server": {
        "Agent.handle": ("self", "cmd", "req"),
        "Agent.restart": ("self",),
        "_relaunch_elevated": ("project_dir", "log"),
    },
    "ok.device.interaction_methods.child_session": {
        "ChildSessionInteraction._call": ("self", "cmd"),
    },
}

CHILD_SESSION_AGENT_REQUIREMENTS: dict[str, tuple[str, ...]] = {
    "ok.child_session.host": ("agent_script",),
    "ok.child_session.agent_server": (
        "Agent",
        "AgentLog",
        "Agent.handle",
        "Agent.restart",
        "_relaunch_elevated",
        "protocol",
        "run",
        "win_api",
    ),
}

CHILD_SESSION_AGENT_SIGNATURES: dict[str, dict[str, tuple[str, ...]]] = {
    "ok.child_session.host": {"agent_script": ()},
    "ok.child_session.agent_server": {
        "Agent.handle": ("self", "cmd", "req"),
        "Agent.restart": ("self",),
        "_relaunch_elevated": ("project_dir", "log"),
        "run": ("project_dir", "elevated_relaunch", "any_session"),
    },
}

CHILD_SESSION_PYTHON_REQUIREMENTS: dict[str, tuple[str, ...]] = {
    "ok.child_session.host": ("_pythonw",),
}

CHILD_SESSION_PYTHON_SIGNATURES: dict[str, dict[str, tuple[str, ...]]] = {
    "ok.child_session.host": {"_pythonw": ()},
}

CHILD_SESSION_LAUNCH_GUARD_REQUIREMENTS: dict[str, tuple[str, ...]] = {
    "ok.child_session.launcher": ("launch_agent_in_session",),
}

CHILD_SESSION_LAUNCH_GUARD_SIGNATURES: dict[str, dict[str, tuple[str, ...]]] = {
    "ok.child_session.launcher": {
        "launch_agent_in_session": ("session_id", "project_dir", "elevate"),
    },
}

CHILD_SESSION_GAME_LAUNCH_REQUIREMENTS: dict[str, tuple[str, ...]] = {
    "ok.core.start_controller": ("StartController", "StartController._start_child_session"),
}

CHILD_SESSION_GAME_LAUNCH_SIGNATURES: dict[str, dict[str, tuple[str, ...]]] = {
    "ok.core.start_controller": {
        "StartController._start_child_session": ("self", "device", "initial_refresh_done"),
    },
}

UPDATE_SOURCE_UI_REQUIREMENTS: dict[str, tuple[str, ...]] = {
    "ok.ui.qt.about.AboutTab": (
        "AboutTab",
        "AboutTab.__init__",
        "should_choose_source",
    ),
    "ok.ui.qt.about.MirrorChyan": (
        "MIRRORCHYAN",
        "MirrorChyanCard",
        "MirrorChyanCard.__init__",
        "MirrorChyanCard._show_source_hint",
        "MirrorChyanCard.selected_source",
        "should_choose_source",
    ),
}

UPDATE_MIRROR_UI_REQUIREMENTS: dict[str, tuple[str, ...]] = {
    "ok.ui.qt.about.UpdateCard": (
        "UpdateCard",
        "UpdateCard.__init__",
    ),
}

UPDATE_CHANGELOG_UI_REQUIREMENTS: dict[str, tuple[str, ...]] = {
    "ok.ui.qt.about.UpdateCard": (
        "ChangeLogView",
        "ChangeLogView.__init__",
        "ChangeLogView.setPlainText",
        "ChangeLogView.toPlainText",
    ),
    "ok.ui.qt.about.AboutTab": (
        "ChangeLogView",
    ),
}

# The appearance adapter edits ok-script's live config defaults and switches
# off the painted Mica workaround for native Acrylic.  Both surfaces are
# private to the kit window, so they are guarded like the other UI patches.
APPEARANCE_DEFAULTS_REQUIREMENTS: dict[str, tuple[str, ...]] = {
    "ok.ui.qt.common.config": (
        "DEFAULT_BACKDROP",
        "BACKDROPS",
        "UiConfig",
        "cfg",
        "cfg._read",
        "cfg.theme_mode",
        "cfg.backdrop",
        "cfg.theme_changed",
    ),
}

WINDOW_MATERIAL_REQUIREMENTS: dict[str, tuple[str, ...]] = {
    "ok.ui.qt.kit.window": (
        "KitWindow",
        "KitWindow._draws_mica",
        "ContentLayer",
        "ContentLayer.paintEvent",
    ),
    "ok.ui.qt.kit.theme": (
        "Backdrop",
        "Backdrop.ACRYLIC",
        "theme",
        "theme.backdrop",
    ),
}

WINDOW_MATERIAL_SIGNATURES: dict[str, dict[str, tuple[str, ...]]] = {
    "ok.ui.qt.kit.window": {
        "KitWindow._draws_mica": ("self",),
        "ContentLayer.paintEvent": ("self", "_event"),
    },
}

SCREENSHOT_PRIVACY_REQUIREMENTS: dict[str, tuple[str, ...]] = {
    "ok.core.screenshot": (
        "Screenshot",
        "Screenshot.to_pil_image",
    ),
    "ok.notification.manager": (
        "NotificationManager",
        "NotificationManager._send",
    ),
}

SCREENSHOT_PRIVACY_SIGNATURES: dict[str, dict[str, tuple[str, ...]]] = {
    "ok.core.screenshot": {
        "Screenshot.to_pil_image": ("self", "frame", "processor"),
    },
    "ok.notification.manager": {
        "NotificationManager._send": ("self", "title", "message", "images"),
    },
}

ERROR_SCREENSHOTS_REQUIREMENTS: dict[str, tuple[str, ...]] = {
    "ok.core.screenshot": (
        "Screenshot",
        "Screenshot.add_task",
        "Screenshot._cleanup_folders",
    ),
    "ok.task.TaskExecutor": (
        "TaskExecutor",
        "error_screenshot_name",
    ),
}

ERROR_SCREENSHOTS_SIGNATURES: dict[str, dict[str, tuple[str, ...]]] = {
    "ok.core.screenshot": {
        "Screenshot.add_task": ("self", "frame", "folder", "name", "show_box", "frame_box"),
        "Screenshot._cleanup_folders": ("self",),
    },
    "ok.task.TaskExecutor": {
        "error_screenshot_name": ("task", "error"),
    },
}

TEMPLATE_GROUPS_SIGNATURES: dict[str, dict[str, tuple[str, ...]]] = {
    "ok.ui.qt.tasks.TemplateTab": {
        "TemplateTab.__init__": ("self", "config"),
        "TemplateTab.init_ui": ("self",),
        "TemplateTab._on_load_finished": ("self", "items", "seq"),
        "TemplateTab.apply_filter": ("self",),
        "TemplateTab._update_selection_buttons": ("self",),
        "TemplateTab.delete_image": ("self",),
        "TemplateTab._add_image_to_coco": ("self", "image_path"),
    },
}

RUN_BAR_PHASE_SIGNATURES: dict[str, dict[str, tuple[str, ...]]] = {
    "ok.ui.qt.shell.run_bar": {
        "RunBar.refresh": ("self",),
    },
}


def installed_ok_script_version() -> str | None:
    """Return the installed ok-script distribution version, if known."""
    try:
        return importlib.metadata.version("ok-script")
    except importlib.metadata.PackageNotFoundError:
        return None


@dataclass(frozen=True)
class UiPatchCheck:
    feature: str
    supported_version: str
    installed_version: str | None
    missing: tuple[str, ...] = ()
    signature_mismatches: tuple[str, ...] = ()

    @property
    def version_matches(self) -> bool:
        return self.installed_version == self.supported_version

    @property
    def ok(self) -> bool:
        return self.version_matches and not self.missing and not self.signature_mismatches

    def reason(self) -> str:
        parts: list[str] = []
        if not self.version_matches:
            installed = self.installed_version or "not installed / unknown"
            parts.append(
                f"installed ok-script {installed} does not match supported "
                f"{self.supported_version}"
            )
        if self.missing:
            parts.append("missing upstream API: " + ", ".join(self.missing))
        if self.signature_mismatches:
            parts.append("upstream call signature changed: " + ", ".join(self.signature_mismatches))
        return "; ".join(parts)


def _attribute_missing(module, path: str) -> str | None:
    target = module
    for part in path.split("."):
        try:
            target = getattr(target, part)
        except AttributeError:
            return f"{module.__name__}.{path}"
        except Exception as exc:  # upstream descriptors may fail at import time
            return f"{module.__name__}.{path} ({type(exc).__name__})"
        if target is None:
            return f"{module.__name__}.{path}"
    return None


def _signature_issue(module, path: str, expected: Sequence[str]) -> str | None:
    """Describe how ``module.path`` stopped accepting the wrapped parameters."""
    name = f"{module.__name__}.{path}"
    target = module
    try:
        for part in path.split("."):
            target = getattr(target, part)
        signature = inspect.signature(target)
    except (AttributeError, TypeError, ValueError) as exc:
        return f"{name} is not callable with an inspectable signature ({type(exc).__name__})"
    parameters = list(signature.parameters.values())
    positional = [
        parameter
        for parameter in parameters
        if parameter.kind
        in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    ]
    has_var_positional = any(
        parameter.kind is inspect.Parameter.VAR_POSITIONAL for parameter in parameters
    )
    wanted = list(expected)
    for index, expected_name in enumerate(wanted):
        if index >= len(positional):
            if has_var_positional:
                continue
            return f"{name} no longer accepts positional parameter '{expected_name}'"
        actual = positional[index]
        if actual.name != expected_name:
            return f"{name} parameter {index} is '{actual.name}', expected '{expected_name}'"
    for parameter in positional[len(wanted):]:
        if parameter.default is inspect.Parameter.empty:
            return f"{name} requires extra parameter '{parameter.name}'"
    return None


def check_ui_patch(
    feature: str,
    requirements: Mapping[str, Sequence[str]],
    *,
    version: str | None = None,
    signatures: Mapping[str, Mapping[str, Sequence[str]]] | None = None,
) -> UiPatchCheck:
    """Check the runtime version, attributes and call signatures without mutating UI.

    ``signatures`` maps an upstream module name to ``{dotted attribute: expected
    positional parameter names}``.  Extra positional parameters are accepted
    only when they are optional (or covered by ``*args``); renamed, removed or
    newly required parameters fail the check.  Attributes listed in
    ``signatures`` should also be listed in ``requirements`` so absence is
    reported as a missing API rather than a signature change.
    """
    installed = installed_ok_script_version() if version is None else version
    if installed != SUPPORTED_OK_SCRIPT_VERSION:
        # Do not import upstream modules when the version already mismatches:
        # imports may execute Qt-dependent code or fail for unrelated reasons.
        return UiPatchCheck(feature, SUPPORTED_OK_SCRIPT_VERSION, installed)

    missing: list[str] = []
    signature_mismatches: list[str] = []
    for module_name, attributes in requirements.items():
        try:
            module = importlib.import_module(module_name)
        except Exception as exc:
            missing.append(f"{module_name} ({type(exc).__name__}: {exc})")
            continue
        for attribute in attributes:
            problem = _attribute_missing(module, attribute)
            if problem is not None:
                missing.append(problem)
        for attribute, expected in (signatures or {}).get(module_name, {}).items():
            if _attribute_missing(module, attribute) is not None:
                continue
            problem = _signature_issue(module, attribute, expected)
            if problem is not None:
                signature_mismatches.append(problem)
    return UiPatchCheck(
        feature,
        SUPPORTED_OK_SCRIPT_VERSION,
        installed,
        tuple(missing),
        tuple(signature_mismatches),
    )


def guard_ui_patch(
    feature: str,
    requirements: Mapping[str, Sequence[str]],
    signatures: Mapping[str, Mapping[str, Sequence[str]]] | None = None,
) -> bool:
    """Return whether an upstream UI patch is safe to install, logging failures."""
    result = check_ui_patch(feature, requirements, signatures=signatures)
    if not result.ok:
        logger.error(
            f"Skipped {feature} because {result.reason()}. "
            "Keeping the stock ok-script UI."
        )
        return False
    return True
