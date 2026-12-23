"""Temporary ok-script 3.0.31 child-task boundary.

_start_child_session emits done before returning. Use the framework's own
readiness check after the official launcher and leave completion, pending tasks
and executor startup to _do_start. Remove when upstream exposes a cancellable
pre-completion hook and rejects duplicate starts before Handler.post.
"""
from functools import wraps
from inspect import signature

from src import ui_patch_guard as guard
from src.child_session_safety import decide_input


def _cancelled(controller):
    # Calling _cancelled() here would emit done before the error is reported.
    return controller._cancel_requested.is_set() or controller.exit_event.is_set()


def _target_check(executor, controller, manager, window, client):
    method, interaction = executor.method, executor.interaction
    target = window.capture_target_signature

    def same_connection():
        return (not _cancelled(controller) and manager.uses_child_session()
                and manager.hwnd_window is window and executor.method is method
                and executor.interaction is interaction and manager.child_session_client() is client)

    def active():
        if not same_connection() or not target or not all(target):
            return False
        # The stock window_info.foreground only compares the main HWND. Use
        # the same live, read-only check as the agent immediately before input.
        reply = client.try_call('ok_probe')
        probe = reply.get('probe') if reply and reply.get('ok') else None
        if not probe or not decide_input('click', probe).allowed:
            return False
        info = probe['window']
        return ((info['hwnd'], info['width'], info['height']) == target
                and same_connection())

    return active


def _start_child_session_with_launcher(coordinator, original, controller,
                                       device, initial_refresh_done=False):
    """Connect the child session agent, start the game officially, then run ok-script's start."""
    from ok import og
    from ok.core.events import communicate
    from src.child_session_log import _get_logger
    from src.mcp_context import is_mcp_execution

    log = _get_logger()
    if is_mcp_execution(getattr(og, 'executor', None)):
        # MCP probes must not open the official launcher or take over the desktop.
        return original(controller, device, initial_refresh_done)
    manager = coordinator.manager()
    if manager is None:
        return original(controller, device, initial_refresh_done)
    client = manager.child_session_client()
    if client.try_call('ping') is None:
        log.info('child session agent not reachable, asking the UI to connect')
        communicate.child_session_connect.emit()
        communicate.starting_emulator.emit(False, None, int(controller.start_timeout))
        if not client.wait_until_reachable(controller.start_timeout, controller.exit_event, controller._cancelled):
            message = controller.tr('Child session is not ready. Open the Child Session tab and connect.')
            communicate.starting_emulator.emit(True, message, 0)
            return False
    # _active_task is an instance field created inside do_start, not a
    # class attribute. Fail closed if its lifecycle contract has changed.
    if getattr(controller, 'starting', False) and not hasattr(controller, '_active_task'):
        communicate.starting_emulator.emit(True, '子会话启动状态不可用，请检查框架版本', 0)
        return False
    task_start = getattr(controller, '_active_task', None) is not None
    existing = client.try_call('window_info') if task_start else None
    try:
        if not coordinator.ensure_game_started(controller=controller):
            return False
    except Exception as e:
        log.error('child session game launcher failed', e)
        communicate.starting_emulator.emit(True, f'在子会话中启动游戏失败：{e}', 0)
        return False
    if not task_start:
        return original(controller, device, initial_refresh_done)

    # The upstream child helper emits done=True before it returns. The official
    # launcher already found the game. Delegate readiness to the pinned helper.
    # _do_start owns the sole success event after it enables tasks.
    from src.child_login import LOGIN_TIMEOUT, confirm_login

    try:
        manager.do_refresh(True)
        if not controller._wait_until_device_ready(refresh_first=False):
            return False
        window = manager.hwnd_window
        if (_cancelled(controller) or not manager.uses_child_session() or
                not getattr(window, 'is_child_session', False) or not window.exists):
            error = '子会话启动已取消或窗口已切换'
        elif existing and existing.get('hwnd') and existing['hwnd'] != window.capture_target_signature[0]:
            error = '子会话游戏窗口已更换，请重新启动任务'
        elif not window.bring_to_front():
            error = '无法将子会话游戏窗口切换到前台'
        else:
            communicate.starting_emulator.emit(False, None, LOGIN_TIMEOUT)
            active = _target_check(og.executor, controller, manager, window, client)
            error = confirm_login(og.executor, active=active,
                                  fresh=not (existing and existing.get('exists')))
            if not error and _cancelled(controller):
                error = '子会话启动已取消'
    except Exception as exc:
        log.error('child login confirmation failed', exc)
        error = '子会话登录检查失败，请检查游戏画面'
    if error is not None:
        communicate.starting_emulator.emit(True, error, 0)
        return False
    return True


def install(controller_class, coordinator):
    if not guard.guard_ui_patch('child task startup', guard.CHILD_START_REQUIREMENTS):
        return False
    try:
        signature(controller_class.start).bind(None, task=None, exit_after=False)
        signature(controller_class._start_child_session).bind(None, {}, initial_refresh_done=False)
        signature(controller_class._wait_until_device_ready).bind(None, refresh_first=True)
    except (AttributeError, TypeError, ValueError) as exc:
        guard.logger.error(f'Skipped child task startup: incompatible StartController signature ({exc})')
        return False

    original = controller_class._start_child_session
    original_start = controller_class.start

    @wraps(original)
    def start_child(controller, device, initial_refresh_done=False):
        return _start_child_session_with_launcher(
            coordinator, original, controller, device, initial_refresh_done)

    @wraps(original_start)
    def start(controller, *args, **kwargs):
        # Use the controller's lifecycle, never a second busy flag or queue.
        if getattr(controller, '_active_task', None) is not None:
            from ok import og
            from src.mcp_context import is_mcp_execution

            if is_mcp_execution(getattr(og, 'executor', None)):
                return original_start(controller, *args, **kwargs)
            manager = coordinator.manager()
            if manager is not None and manager.uses_child_session():
                return False
        return original_start(controller, *args, **kwargs)

    controller_class._start_child_session = start_child
    controller_class.start = start
    return True
