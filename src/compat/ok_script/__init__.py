"""Single startup boundary for ok-script and pyappify compatibility patches.

ok-script is pinned to 3.0.31 and some adapters necessarily touch private or
semi-private framework surfaces.  Keep those adapters in their focused modules,
but install them through :func:`install` so entry points do not grow their own
ordered copy of the compatibility list.  ``INSTALLER_REGISTRY`` below is the
single registry of installer callables; the guard test derives its allow-list
from it and fails when another module patches ok-script/pyappify directly.

Framework surfaces covered by the installers behind this facade:

* WGC probe: ``ok.util.win32_window`` / ``ok.util.window`` and the
  ``ok.rotypes`` capture interfaces.
* Config guard: ``ok.util.file.read_json_file`` / ``write_json_file`` and
  the aliases already imported into ``ok.*`` modules.
* Capture health: ``ok.device.capture_methods.base.BaseCaptureMethod.get_frame``
  (passive counters only, read by the log exporter).
* Capture fallback: the same ``BaseCaptureMethod.get_frame`` also watches for
  runs of black frames and switches to the next configured backend through
  ``DeviceManager.set_capture`` (ok-script only falls back when the first frame
  never arrives, so a backend that returns black frames looks healthy; see
  ``src.compat.ok_script``'s ``src.capture_fallback``).
* Child session: ``ok.device.capture_methods.child_session.ChildSessionCaptureMethod``
  uses a dedicated agent connection for WGC frames.
* Child-session input safety: ``ok.child_session.host.agent_script`` routes
  every agent entrypoint to the generated guarded wrapper, and
  ``ChildSessionInteraction._call`` re-raises refused inputs instead of
  swallowing them (see ``src.child_session_safety``).
* Screenshot privacy: ``ok.core.screenshot.Screenshot.to_pil_image`` and
  ``ok.notification.manager.NotificationManager._send``.
* Error capture: ``ok.task.TaskExecutor.error_screenshot_name``,
  ``ok.core.screenshot.Screenshot.add_task`` / ``_cleanup_folders`` and
  ``ok.util.log_export.build_log_archive``.
* MCP guard: ``ok.task.TaskExecutor.TaskExecutor.acquire_exclusive``,
  ``_prepare_task_for_run`` and its ``_exclusive_owner`` / ``_job_queue`` /
  ``_wake_executor`` state.
* Update adapters: ``pyappify.package_update._open``,
  ``pyappify.package_range.RemoteFile._open``, ``pyappify.versions`` and
  ``ok.ui.qt.about.UpdateCard`` / ``MirrorChyan`` / ``AboutTab``.
* UI adapters: ``ok.ui.qt.tasks.tasks_page`` widget classes,
  ``ok.ui.qt.tasks.TemplateTab``, ``ok.ui.qt.settings.config_section``,
  ``settings_page``, ``GlobalConfigTab``, ``config_editors`` and
  ``ok.ui.qt.shell.run_bar.RunBar.refresh`` (shows the child-session launch
  stage published by ``src.child_session_launch``) and
  ``ok.ui.qt.child_session.child_session_tab.ChildSessionTab`` /
  ``ok.device.DeviceManager.close`` (selects the ChildSession capture and
  interaction while the child session is in use, see ``src.child_session_methods``).
* Child-session launch: ``ok.core.start_controller.StartController._start_child_session``
  and ``StartController.start`` in ``child_start`` (wait for the official launcher and verify login
  before completing a task start, rejecting duplicate starts during that wait),
  ``ok.child_session.host._pythonw`` (uses the project ``.venv`` pythonw when
  the host runs under the base interpreter), ``ok.child_session.launcher.launch_agent_in_session``
  (waits for the user's desktop shell in the child session and drops stale
  SYSTEM-owned agents before delegating) and the agent's ``launch`` command
  used by ``src.child_session_launch``.
* Start controller: ``ok.core.start_controller.StartController.start_device`` /
  ``do_start`` / ``check_resolution`` (official launcher start, focus after an
  explicit task start and supported-resolution validation).  Launcher button
  clicks go through ok-script's public ``PynputInteraction`` with foreground
  and hit-test re-checks (see ``src.compat.ok_script.launcher_click``).  These
  adapters are installed through :func:`install_start_controller` when
  ok-script constructs its ``App`` (called from ``Globals.__init__``): the
  ``OK(config)`` object passed to :func:`install` has no ``start_controller``
  yet, because ``App`` and its controller are created lazily by ``ok.start()``.
* Window adapters: admin-mode banner and run-toggle notifications are installed
  on the main window through :func:`install_window`.
* Run-control monitors: the global stop hotkey (``RegisterHotKey`` +
  native event filter) and the connection/auto-start/focus-pause Qt timers are
  installed through :func:`install_run_controls` (see
  ``src.compat.ok_script.run_controls_adapter``).  run-toggle notifications
  hook ``RunBar.toggle_requested`` / ``toggle_executor`` behind the facade and
  derive the action from public executor/start-controller state; per-executor
  collaborators live in ``src.compat.ok_script.run_registry`` instead of
  private attributes on framework objects.
* Executor clock and stop controls: pause-aware ``sleep`` / ``next_frame``
  timing is attached through :func:`attach_executor_clock`, the explicit
  lifecycle hook called by ``RunCoordinator`` once an executor and its
  ``ActiveClock`` exist.  Both it and the ``RunCoordinator``/``stop_executor``
  manual stop sequence first validate the ok-script 3.0.31 TaskExecutor
  contract (``src.compat.ok_script.executor_contract``) and fail closed with a
  logged reason without touching the executor when a member is missing.
* Held-input release: ``force_release_input`` sends one release through the
  Pynput, PyDirect or ChildSession backend without the framework's foreground
  gate (see ``src.compat.ok_script.forced_release``); ``src.held_inputs`` is
  its only caller and tracks which controls are still held.

A future ok-script upgrade should start by checking this module and the tests
that exercise these installers, rather than searching the entry points.
"""

from __future__ import annotations

__all__ = [
    "attach_executor_clock",
    "force_release_input",
    "install",
    "install_run_controls",
    "install_start_controller",
    "install_window",
    "invalidate_foreground_tickets",
    "issue_foreground_ticket",
    "register_release_hook",
    "release_navigation_key",
]

_MODES = {"full", "minimal"}

# function name -> module that defines the installer.  ``install()`` below is
# the only caller for startup installers; nested installers are invoked by
# another registered installer module, window adapters by install_window().
INSTALLER_REGISTRY = {
    # Pre-construction phase (app=None).
    "install_config_guard": "src.config_guard",
    "install_capture_health": "src.capture_health",
    "install_capture_fallback": "src.capture_fallback",
    "install_child_session_capture": "src.child_session_capture",
    "install_wgc_compat": "src.wgc_compat",
    # Per-executor lifecycle hook (attach_executor_clock).
    "install_executor_clock": "src.runtime_clock",
    # Start-controller adapters, invoked through install_start_controller()
    # once ok-script has built its App (Globals.__init__).
    "install_game_launch": "src.quick_launch",
    "install_resolution_check": "src.resolution",
    "install_task_focus": "src.game_focus",
    # After OK(config) exists.
    "install_screenshot_privacy": "src.screenshot_privacy",
    "install_error_screenshots": "src.error_screenshots",
    "install_log_export": "src.log_export",
    "install_child_session_python_patch": "src.child_session_python",
    "install_child_session_safety": "src.child_session_safety",
    "install_child_session_launch_guard": "src.child_session_launch_guard",
    "disable_auto_shortcuts": "src.shortcut_policy",
    "disable_auto_start_game": "src.startup_policy",
    "prefer_manual_child_session_start": "src.startup_policy",
    "install_child_session_game_launch": "src.child_session_launch",
    "install_mcp_task_guard": "src.mcp_task_guard",
    "install_update_mirror": "src.update_mirror",
    "install_update_versions": "src.update_versions",
    "install_dev_update_source": "src.dev_update_source",
    "install_update_source_ui": "src.update_source_ui",
    "install_update_mirror_ui": "src.update_mirror",
    "install_update_changelog_ui": "src.update_changelog_ui",
    "install_task_ui_i18n": "src.task_ui_i18n",
    "install_template_groups": "src.template_groups_ui",
    "install_ui_polish": "src.ui_polish",
    "install_run_bar_phase": "src.run_bar_phase",
    "install_child_session_methods": "src.child_session_methods",
    # Nested installers, invoked by another registered installer module.
    "install_app_ui_i18n": "src.app_ui_i18n",
    "install_default_appearance": "src.window_material",
    "install_native_acrylic": "src.window_material",
    "install_hover_help": "src.hover_help",
    # Window-scoped adapters, invoked through install_window(window).
    "install_admin_mode": "src.admin_mode_ui",
    "install_run_toggle_notifications": "src.run_state_notify",
    # Run-control monitors and the global stop hotkey, invoked through
    # install_run_controls(owner) once the main window exists.
    "install_run_monitors": "src.compat.ok_script.run_controls_adapter",
}


def _install_wgc_probe():
    from src.wgc_compat import install_wgc_compat

    install_wgc_compat()


def _install_foundations():
    from src.config_guard import install_config_guard
    from src.capture_fallback import install_capture_fallback
    from src.capture_health import install_capture_health
    from src.child_session_capture import install_child_session_capture

    install_config_guard()
    install_capture_health()
    install_capture_fallback()
    install_child_session_capture()


def install_start_controller(app=None):
    """Wrap the framework start controller once ok-script has built its App.

    ``ok-script`` 3.0.31 creates ``App`` (and ``App.start_controller``) lazily
    inside ``ok.start()``, after ``OK(config)`` has been constructed.  The
    project's ``Globals`` application hook is constructed from ``App.__init__``
    right after ``og.app`` is assigned, so it calls this facade entry point
    there.  ``install()`` must not call it: the ``OK`` object has no
    ``start_controller`` attribute.

    With ``app=None`` the framework ``og.app`` is used.  When no start
    controller is available yet the adapters are skipped and the failure is
    logged instead of crashing the GUI silently under ``pythonw``.
    """
    if app is None:
        from ok import og

        app = getattr(og, "app", None)
    controller = getattr(app, "start_controller", None)
    if controller is None:
        from ok import Logger

        Logger.get_logger(__name__).error(
            "ok-script App.start_controller is not available; "
            "start-controller adapters were not installed"
        )
        return False

    from src.game_focus import install_task_focus
    from src.quick_launch import install_game_launch
    from src.resolution import install_resolution_check

    install_game_launch(controller)
    install_resolution_check(controller)
    install_task_focus(controller)
    return True


def _install_runtime_policies(app):
    from src.child_session_safety import install_child_session_safety
    from src.child_session_launch import install_child_session_game_launch
    from src.child_session_launch_guard import install_child_session_launch_guard
    from src.child_session_python import install_child_session_python_patch
    from src.shortcut_policy import disable_auto_shortcuts
    from src.startup_policy import disable_auto_start_game, prefer_manual_child_session_start

    install_child_session_python_patch()
    install_child_session_safety()
    install_child_session_launch_guard()
    disable_auto_shortcuts(app)
    disable_auto_start_game(app)
    prefer_manual_child_session_start()
    install_child_session_game_launch(app)


def _install_privacy(app):
    from src.screenshot_privacy import install_screenshot_privacy

    install_screenshot_privacy(app)


def _install_error_capture(app):
    from src.error_screenshots import install_error_screenshots
    from src.log_export import install_log_export

    install_error_screenshots(app)
    install_log_export()


def _install_mcp_guard():
    from src.mcp_task_guard import install_mcp_task_guard

    install_mcp_task_guard()


def _install_updates(rid):
    from src.update_mirror import install_update_mirror, install_update_mirror_ui
    from src.update_versions import install_update_versions
    from src.dev_update_source import install_dev_update_source
    from src.update_source_ui import install_update_source_ui
    from src.update_changelog_ui import install_update_changelog_ui

    install_update_mirror()
    install_update_versions()
    install_dev_update_source(rid)
    install_update_source_ui()
    install_update_mirror_ui()
    install_update_changelog_ui()


def _install_ui():
    from src.run_bar_phase import install_run_bar_phase
    from src.task_ui_i18n import install_task_ui_i18n
    from src.template_groups_ui import install_template_groups
    from src.ui_polish import install_ui_polish

    install_task_ui_i18n()
    install_template_groups()
    install_ui_polish()
    install_run_bar_phase()
    from src.child_session_methods import install_child_session_methods

    install_child_session_methods()


def install_window(window):
    """Install the window-scoped UI adapters once the main window is built."""
    from src.admin_mode_ui import install_admin_mode
    from src.run_state_notify import install_run_toggle_notifications

    install_admin_mode(window)
    install_run_toggle_notifications(window)


def install_run_controls(owner):
    """Attach the run-control monitors to ``owner`` (the application Globals).

    Installs the connection, auto-start and focus-pause timers as well as the
    global stop hotkey through ``src.compat.ok_script.run_controls_adapter``;
    the adapter validates the ok-script 3.0.31 contract before registering
    anything and returns ``False`` (with a logged reason) on mismatch.
    Idempotent per owner.
    """
    from src.compat.ok_script.run_controls_adapter import install_run_monitors

    return install_run_monitors(owner)


def attach_executor_clock(executor, *, clock):
    """Attach pause-aware timing to ``executor`` for an ``ActiveClock``.

    ``RunCoordinator`` creates its ``ActiveClock`` only after the main window
    exists, so this explicit lifecycle hook is its installation entry point.
    Other clock objects are left alone; returns whether timing was attached.
    """
    from src.runtime_clock import ActiveClock, install_executor_clock

    if not isinstance(clock, ActiveClock):
        return False
    try:
        return bool(install_executor_clock(executor, clock))
    except Exception as exc:
        from ok import Logger

        Logger.get_logger(__name__).warning(
            f"could not install pause-aware executor timing: {exc}"
        )
        return False


def force_release_input(interaction, kind, name, owner=None):
    """Release a held mouse button or key without ok-script's focus gate.

    The adapter lives in ``src.compat.ok_script.forced_release``; this facade
    only exposes it so callers do not import framework internals themselves.
    ``owner`` (executor or task) scopes the release of task-owned inputs such
    as navigation keys pressed by a real keyboard.
    """
    from src.compat.ok_script.forced_release import force_release_input as _force

    return _force(interaction, kind, name, owner=owner)


def release_navigation_key(key, owner=None):
    """Release a real-keyboard navigation key pressed by ``navigation.py``.

    Exposed on the facade so ``forced_release`` can reach the navigation
    module without importing it directly: ``navigation`` marks its held keys
    in ``src.held_inputs``, which calls back into ``forced_release``.  Only
    the task that pressed the key may release it when ``owner`` is given.
    """
    from src.compat.ok_script.navigation import release_navigation_key as _release

    return _release(key, owner=owner)


def issue_foreground_ticket(task, *, hwnd, point=None, window=None):
    """Validate a foreground target now and return a one-shot gesture ticket.

    The adapter lives in ``src.compat.ok_script.gesture_gate``; callers claim
    the ticket immediately before their normal ok-script input call and
    finish it with the observed outcome.  Raises ``GestureTicketDenied``
    (with ``.code``) when the gesture is not allowed.
    """
    from src.compat.ok_script.gesture_gate import issue_foreground_ticket as _issue

    return _issue(task, hwnd=hwnd, point=point, window=window)


def invalidate_foreground_tickets(reason="invalidated"):
    """Revoke every foreground gesture ticket issued so far."""
    from src.compat.ok_script.gesture_gate import invalidate_foreground_tickets as _invalidate

    return _invalidate(reason)


def register_release_hook(subject, callback):
    """Run ``callback`` before forced cleanup releases anything for ``subject``.

    Returns an idempotent unregister callable.  Part of the gesture-ticket
    cleanup contract (``src.compat.ok_script.forced_release``).
    """
    from src.compat.ok_script.forced_release import register_release_hook as _register

    return _register(subject, callback)


def install(app=None, *, rid=None, mode="full"):
    """Install the compatibility adapters for this application entry point.

    With ``app=None`` this is the pre-construction phase: the config I/O guard,
    the passive capture-health probe and the WGC probe patch run before
    ``ok.OK(config)`` reads config files or chooses capture methods.

    With an initialized OK/App instance, ``mode="full"`` is the normal desktop
    launcher (privacy, policies, MCP guard, update adapters and UI), while
    ``mode="minimal"`` keeps the debug and compatibility launchers' smaller set
    (shortcut/auto-start policies and UI).  Installers are idempotent, so
    repeated calls are harmless.
    """
    if app is None:
        _install_foundations()
        _install_wgc_probe()
        return

    if mode not in _MODES:
        raise ValueError(f"unknown ok-script compatibility mode: {mode!r}")

    # Idempotent safety net for callers that reach this facade only after
    # OK(config) was constructed.
    _install_foundations()

    # Preserve the established ordering: image privacy is installed before
    # tasks or MCP services can save anything; MCP is guarded before update and
    # UI adapters run.
    if mode == "full":
        _install_privacy(app)
    _install_error_capture(app)
    _install_runtime_policies(app)
    if mode == "full":
        _install_mcp_guard()
        _install_updates(rid)
    _install_ui()
