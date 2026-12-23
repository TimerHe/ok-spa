"""Start the game through its official launcher inside the ok-script child session.

ok-script's child session runs the game on a separate Windows desktop session.
Its ``StartController._start_child_session`` launches the game's Shipping
executable directly, but Silver Palace only accepts a launch token issued by
its official launcher.  This module bridges the two:

* Host side (:class:`ChildSessionGameLauncher`): watches the child-session
  agent.  As soon as the agent is reachable (the user connected the child
  session) and no game window exists yet, it asks the agent to run this same
  module as a helper *inside* the child session.  The helper automates the
  official launcher (see :mod:`src.quick_launch`) on that desktop and reports
  its progress through a status file.  ``StartController._start_child_session``
  is wrapped so that starting a task waits for that game window instead of
  launching the executable directly.  The helper writes the launcher stage it
  is in (waiting for the launcher, updating, clicking start, ...) and any
  update countdown into the status file; the host shows that stage in the run
  bar.  Every stage report also refreshes the heartbeat, so a hung helper stops
  updating it and the host can detect it by pid and end it.

* Helper side (``python -m src.child_session_launch``): runs in the child
  session, drives the official launcher and records progress in
  ``logs/child_session_launch.json`` (log: ``logs/child_session_launch.log``).

This file only imports the standard library at module level so the helper can
redirect its output before ok-script's logger is configured.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import threading
import time
import traceback

from src.child_session_log import _get_logger

STATUS_FILE_NAME = 'child_session_launch.json'
LOG_FILE_NAME = 'child_session_launch.log'
CANCEL_FILE_NAME = 'child_session_launch.cancel'
HELPER_MODULE = 'src.child_session_launch'

WATCH_INTERVAL = 1.5
WAIT_POLL_INTERVAL = 0.5
HELPER_HEARTBEAT_INTERVAL = 2.0
HELPER_STALE_SECONDS = 25.0
STARTED_WINDOW_GRACE_SECONDS = 120.0
GAME_START_TIMEOUT = 30 * 60.0
PROGRESS_INTERVAL = 5.0

TERMINAL_HELPER_STATES = ('failed', 'cancelled')


# ---------------------------------------------------------------------------
# Helper side (runs inside the child session)
# ---------------------------------------------------------------------------


def _atomic_write_json(path: str, data: dict) -> None:
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    temp = f'{path}.{os.getpid()}.tmp'
    with open(temp, 'w', encoding='utf-8') as handle:
        json.dump(data, handle, ensure_ascii=False)
    os.replace(temp, path)


def read_status_file(path: str) -> dict | None:
    try:
        with open(path, 'r', encoding='utf-8') as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _redirect_output(log_file: str):
    folder = os.path.dirname(log_file)
    if folder:
        os.makedirs(folder, exist_ok=True)
    stream = open(log_file, 'a', encoding='utf-8', buffering=1)
    sys.stdout = stream
    sys.stderr = stream
    return stream


class _HelperStatus:
    """Writes the helper's status file.

    Every update refreshes the ``updated`` timestamp.  There is deliberately no
    background heartbeat thread: the launch thread reports each stage, so when
    it hangs the timestamp goes stale and the host can tell it is stuck.
    """

    def __init__(self, path: str):
        self.path = path
        self._lock = threading.Lock()
        self._data: dict | None = None

    def update(self, state: str, message: str = '', **extra) -> None:
        with self._lock:
            self._data = {
                'state': state,
                'message': message or '',
                'pid': os.getpid(),
                'updated': time.time(),
                **extra,
            }
            self._write_locked()

    def _write_locked(self) -> None:
        if self._data is None:
            return
        try:
            _atomic_write_json(self.path, self._data)
        except OSError:
            pass


def helper_main(argv=None) -> int:
    """Entry point of the helper process that runs inside the child session."""
    parser = argparse.ArgumentParser(
        prog=HELPER_MODULE,
        description='Launch Silver Palace through its official launcher inside the ok-script child session.',
    )
    parser.add_argument('--launcher-exe', required=True)
    parser.add_argument('--status-file', required=True)
    parser.add_argument('--log-file', required=True)
    parser.add_argument('--cancel-file', default='')
    parser.add_argument('--window-size', default='',
                        help='Optional client size (WIDTHxHEIGHT) to resize the game window to.')
    args = parser.parse_args(argv)

    stream = _redirect_output(args.log_file)
    print(f'{time.strftime("%Y-%m-%d %H:%M:%S")} child session launch helper started '
          f'(pid {os.getpid()}): {args.launcher_exe}', flush=True)
    status = _HelperStatus(args.status_file)
    status.update('launching', '正在准备启动游戏', phase='preparing', launcher_exe=args.launcher_exe)
    quick_launch = None
    cancel_token = None
    reporter_token = None
    last_report = {'key': None, 'at': 0.0}
    try:
        try:
            import src.quick_launch as quick_launch
        except Exception as e:
            traceback.print_exc()
            status.update('failed', f'无法加载 ok-spa 的游戏启动模块：{e}', launcher_exe=args.launcher_exe)
            return 1

        if args.cancel_file:
            cancel_token = quick_launch._cancel_check.set(lambda: os.path.exists(args.cancel_file))
        # UIA returns physical pixels; make Win32 coordinates in this process match
        # before any launcher button is clicked or the game window is resized.
        quick_launch.enable_dpi_awareness()

        def report(phase, message, remaining=None):
            """Publish the launcher stage (throttled); also serves as the heartbeat."""
            now = time.monotonic()
            key = (phase, message)
            if key == last_report['key'] and now - last_report['at'] < HELPER_HEARTBEAT_INTERVAL:
                return
            last_report['key'] = key
            last_report['at'] = now
            active = getattr(quick_launch, '_active_launch', None) or {}
            status.update(
                'launching', message, phase=phase,
                remaining=None if remaining is None else round(max(0.0, float(remaining)), 1),
                launcher_exe=args.launcher_exe,
                launcher_pid=active.get('launcher_pid'),
                launcher_owned=bool(active.get('launcher_owned')),
            )

        reporter_token = quick_launch._launch_reporter.set(report)
        report('preparing', '正在准备启动游戏')
        try:
            hwnd = quick_launch.launch_via_official_launcher(launcher_exe=args.launcher_exe)
        except quick_launch._LaunchCancelled:
            print('game launch cancelled by user', flush=True)
            status.update('cancelled', '已取消启动游戏', launcher_exe=args.launcher_exe)
            return 1
        except quick_launch.QuickLaunchError as e:
            print(f'official launcher failed: {e}', flush=True)
            status.update('failed', str(e), launcher_exe=args.launcher_exe)
            return 1
        except Exception as e:
            traceback.print_exc()
            status.update('failed', f'启动游戏失败：{e}', launcher_exe=args.launcher_exe)
            return 1
        status.update('started', '游戏已通过官方启动器启动',
                      launcher_exe=args.launcher_exe, hwnd=int(hwnd or 0))
        print(f'game was started through the official launcher (launcher window {hwnd})', flush=True)
        # The game renders inside this child session.  Leave its window exactly as
        # the game created it unless the user chose a resolution in Game Launch
        # settings; then only the runtime window size changes (the game's own
        # display settings, shared with the main session, are never written).
        # A failure here must never turn a running game into a failed launch.
        requested_size = quick_launch.parse_window_resolution(args.window_size)
        applied_size = None
        if requested_size:
            try:
                resized = bool(quick_launch.ensure_game_window_resolution(*requested_size))
            except Exception:
                traceback.print_exc()
                resized = False
            if resized:
                applied_size = list(requested_size)
                print(f'game window client area is {requested_size[0]}x{requested_size[1]}', flush=True)
            else:
                print('game window resize was not applied; the game keeps its own window size', flush=True)
        else:
            print('game window keeps the resolution chosen by the game', flush=True)
        status.update('started', '游戏已通过官方启动器启动', launcher_exe=args.launcher_exe,
                      hwnd=int(hwnd or 0), window_size=applied_size)
        return 0
    finally:
        if cancel_token is not None:
            quick_launch._cancel_check.reset(cancel_token)
        if reporter_token is not None:
            quick_launch._launch_reporter.reset(reporter_token)
        try:
            stream.flush()
            stream.close()
        except OSError:
            pass


# ---------------------------------------------------------------------------
# Host side
# ---------------------------------------------------------------------------


def _default_manager():
    from ok import og

    return getattr(og, 'device_manager', None)


def _default_launcher_resolver(device):
    from src.quick_launch import resolve_launcher_exe

    return resolve_launcher_exe(device)


def _default_project_dir() -> str:
    from ok.child_session import host

    return host.project_dir()


def _pythonw_executable() -> str:
    """The pythonw.exe used for child-session processes (the project .venv when present)."""
    from src.child_session_python import pythonw_executable

    return pythonw_executable()


def _process_alive(pid) -> bool | None:
    """Whether *pid* is alive; None when it cannot be determined."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return None
    if pid <= 0:
        return None
    try:
        import psutil

        return bool(psutil.pid_exists(pid))
    except Exception:
        return None


def _describe_process(pid) -> tuple[str, str, str] | None:
    """Return (lower-case name, command line, executable) of *pid*, if readable."""
    try:
        import psutil

        process = psutil.Process(int(pid))
        name = (process.name() or '').lower()
        cmdline = ' '.join(process.cmdline() or []).lower()
        exe = (process.exe() or '').lower()
        return name, cmdline, exe
    except Exception:
        return None


def _kill_process(pid) -> bool:
    try:
        import psutil

        psutil.Process(int(pid)).kill()
        return True
    except Exception:
        return False


class ChildSessionGameLauncher:
    """Starts the official launcher in the child session and waits for its game window."""

    def __init__(self, *, manager_provider=None, launcher_resolver=None, project_dir_provider=None,
                 clock=time.time, sleep=time.sleep, watch_interval: float = WATCH_INTERVAL):
        self._manager_provider = manager_provider or _default_manager
        self._launcher_resolver = launcher_resolver or _default_launcher_resolver
        self._project_dir_provider = project_dir_provider or _default_project_dir
        self._clock = clock
        self._sleep = sleep
        self._watch_interval = watch_interval
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        # Episode = one connected child-session agent (session, pid).
        self._episode = None
        self._window_ready = False
        # {'requested_at', 'launcher_exe', 'state', 'message', 'failed',
        #  'phase', 'remaining', 'pid', 'launcher_pid', 'launcher_owned'}
        self._helper: dict | None = None

    # -- public API ---------------------------------------------------------

    def manager(self):
        return self._manager_provider()

    def start(self):
        """Start the background watcher thread (idempotent)."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return self._thread
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._watch_loop, name='child-session-game-launcher', daemon=True)
            self._thread.start()
            return self._thread

    def stop(self, timeout: float = 2.0) -> None:
        with self._lock:
            self._cancel_helper()
        self._stop.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)
        self._thread = None

    def tick(self) -> str:
        """Run one watcher poll; returns idle/offline/launching/failed/ready/closed."""
        with self._lock:
            return self._poll_once()

    def ensure_game_started(self, *, controller=None, timeout: float | None = None,
                            poll_interval: float = WAIT_POLL_INTERVAL,
                            progress_interval: float = PROGRESS_INTERVAL) -> bool:
        """Wait for the game window in the child session, starting the official launcher if needed.

        Emits ok-script's ``starting_emulator`` progress/error events like the
        normal start flow does.
        """
        from ok.core.events import communicate

        timeout = GAME_START_TIMEOUT if timeout is None else timeout
        cancelled = getattr(controller, '_cancelled', None)
        exit_event = getattr(controller, 'exit_event', None)
        from src.run_bar_phase import set_starting_phase

        with self._lock:
            if self._helper is not None and self._helper.get('failed'):
                # A new start is the user's explicit retry: forget the previous
                # failure so the launcher helper is run again.
                _get_logger().info('retrying the child session game launch after a previous failure')
                self._helper = None
            deadline = self._clock() + timeout
            last_progress = None
            try:
                while True:
                    state = self._poll_once()
                    set_starting_phase(self._starting_phase_text())
                    if state == 'ready':
                        return True
                    if state == 'failed':
                        communicate.starting_emulator.emit(True, self._failure_message(), 0)
                        return False
                    if state == 'offline':
                        communicate.starting_emulator.emit(
                            True, '子会话未连接，无法启动游戏。请先在子会话页面点击开始连接。', 0)
                        return False
                    if state == 'idle':
                        communicate.starting_emulator.emit(
                            True, '当前未选择子会话抓屏方式，无法在子会话中启动游戏。', 0)
                        return False
                    if state == 'closed':
                        # The game was running in this agent episode and its window
                        # is gone.  Starting a task again is an explicit request to
                        # launch it once more.
                        _get_logger().info('child session game window is closed; starting the game again')
                        self._window_ready = False
                        self._helper = None
                        self._discard_helper_status()
                        continue
                    if exit_event is not None and exit_event.is_set():
                        self._cancel_helper()
                        return False
                    if callable(cancelled):
                        try:
                            if cancelled():
                                self._cancel_helper()
                                return False
                        except Exception as e:
                            _get_logger().debug(f'failed to read the start cancellation state: {e}')
                    now = self._clock()
                    if now >= deadline:
                        communicate.starting_emulator.emit(
                            True, '等待子会话中的游戏窗口超时，请检查官方启动器状态后重试。', 0)
                        return False
                    if last_progress is None or now - last_progress >= progress_interval:
                        last_progress = now
                        seconds = deadline - now
                        remaining = self._helper_remaining()
                        if remaining is not None:
                            seconds = remaining
                        communicate.starting_emulator.emit(False, None, int(max(0.0, seconds)))
                    set_starting_phase(self._starting_phase_text())
                    self._sleep(poll_interval)
            finally:
                set_starting_phase('')

    # -- watcher internals --------------------------------------------------

    def _watch_loop(self) -> None:
        while not self._stop.is_set():
            try:
                with self._lock:
                    self._poll_once()
            except Exception as e:
                _get_logger().error('child session game launcher watcher failed', e)
            self._stop.wait(self._watch_interval)

    def _paths(self) -> tuple[str, str, str]:
        logs = os.path.join(self._project_dir_provider(), 'logs')
        return (os.path.join(logs, STATUS_FILE_NAME),
                os.path.join(logs, LOG_FILE_NAME),
                os.path.join(logs, CANCEL_FILE_NAME))

    def _reset_episode(self, reason: str) -> None:
        if self._episode is None and self._helper is None and not self._window_ready:
            return
        _get_logger().info(f'child session game launcher is idle: {reason}')
        self._episode = None
        self._window_ready = False
        self._helper = None

    def _agent_offline(self) -> None:
        if self._episode is not None:
            _get_logger().info(
                'child session agent is offline; the game will be started after it reconnects')
        self._episode = None
        self._window_ready = False
        self._helper = None

    @staticmethod
    def _episode_key(client, info: dict):
        pid = None
        try:
            agent = client.agent_info()
            if isinstance(agent, dict):
                pid = agent.get('pid')
        except Exception:
            pid = None
        return info.get('session'), pid

    def _begin_episode(self, key) -> None:
        self._episode = key
        self._window_ready = False
        self._helper = None
        _get_logger().info(
            f'child session agent is online (session={key[0]} pid={key[1]}); '
            'checking whether the game needs to be started')

    def _mark_window_ready(self, window: dict) -> None:
        if not self._window_ready:
            self._window_ready = True
            _get_logger().info(
                f'child session game window is ready: {window.get("title") or ""}'.rstrip())

    def _failure_message(self) -> str:
        if self._helper and self._helper.get('message'):
            return self._helper['message']
        return '在子会话中启动游戏失败，请查看日志 logs/child_session_launch.log 后重试。'

    def _starting_phase_text(self) -> str:
        """The launch stage shown next to ok-script's countdown in the run bar."""
        helper = self._helper
        if helper is None or helper.get('failed'):
            return ''
        if helper.get('state') == 'started':
            return '游戏已启动，正在等待游戏窗口'
        return str(helper.get('message') or '') or '正在准备启动游戏'

    def _helper_remaining(self) -> float | None:
        """Seconds left until the launcher update times out, when the helper reports one."""
        helper = self._helper
        if helper is None or helper.get('state') != 'launching':
            return None
        remaining = helper.get('remaining')
        try:
            return max(0.0, float(remaining))
        except (TypeError, ValueError):
            return None

    def _set_failure(self, message: str) -> None:
        self._helper = {'requested_at': self._clock(), 'launcher_exe': '',
                        'state': 'failed', 'message': message, 'failed': True,
                        'phase': None, 'remaining': None, 'pid': None,
                        'launcher_pid': None, 'launcher_owned': False}
        _get_logger().error(f'child session auto launch failed: {message}')

    def _cancel_helper(self) -> None:
        """Ask a helper that is still launching to stop (quick_launch polls the cancel file)."""
        helper = self._helper
        if helper is None or helper.get('failed'):
            return
        try:
            _, _, cancel_file = self._paths()
            os.makedirs(os.path.dirname(cancel_file), exist_ok=True)
            with open(cancel_file, 'w', encoding='utf-8') as handle:
                handle.write('cancel')
        except OSError as e:
            _get_logger().warning(f'could not cancel the child session launch helper: {e}')
            return
        _get_logger().info('child session game launch cancelled; asked the launch helper to stop')

    def _discard_helper_status(self) -> None:
        """Forget the previous helper's status so a fresh launch is requested."""
        try:
            os.remove(self._paths()[0])
        except OSError:
            pass

    def _poll_once(self) -> str:
        manager = self._manager_provider()
        if manager is None:
            self._reset_episode('device manager is not available')
            return 'idle'
        if not getattr(manager, 'child_session_config', None):
            self._reset_episode('the child session is not configured')
            return 'idle'
        uses_child_session = getattr(manager, 'uses_child_session', None)
        if not callable(uses_child_session) or not uses_child_session():
            self._reset_episode('the child session capture is not selected')
            return 'idle'
        client = manager.child_session_client()
        info = client.try_call('ping')
        if not info:
            self._agent_offline()
            return 'offline'
        key = self._episode_key(client, info)
        if key != self._episode:
            self._begin_episode(key)
        window = client.try_call('window_info')
        if window is None:
            self._agent_offline()
            return 'offline'
        if window.get('exists'):
            self._mark_window_ready(window)
            return 'ready'
        if self._window_ready:
            # The game was running for this agent and its window is gone (the
            # user closed the game).  Do not start it again behind their back.
            return 'closed'
        if self._helper is not None:
            self._refresh_helper()
            return 'failed' if self._helper.get('failed') else 'launching'
        status = self._read_helper_status()
        if status is not None and self._helper_is_active(status):
            self._attach_helper(status)
            return 'failed' if self._helper.get('failed') else 'launching'
        self._request_launch(client, manager)
        if self._helper is None:
            return 'idle'
        return 'failed' if self._helper.get('failed') else 'launching'

    def _read_helper_status(self) -> dict | None:
        return read_status_file(self._paths()[0])

    def _helper_is_active(self, status: dict) -> bool:
        state = status.get('state')
        if state in TERMINAL_HELPER_STATES:
            return False
        if state != 'started' and _process_alive(status.get('pid')) is False:
            # The helper process is gone, so its status file is left over.
            return False
        age = self._clock() - self._status_updated(status)
        if state == 'started':
            return age <= STARTED_WINDOW_GRACE_SECONDS
        return age <= HELPER_STALE_SECONDS

    @staticmethod
    def _status_updated(status: dict) -> float:
        try:
            return float(status.get('updated') or 0)
        except (TypeError, ValueError):
            return 0.0

    def _attach_helper(self, status: dict) -> None:
        _get_logger().info('found a child session launch helper that is already running; waiting for the game window')
        self._helper = {'requested_at': 0.0, 'launcher_exe': status.get('launcher_exe') or '',
                        'state': None, 'message': '', 'failed': False,
                        'phase': None, 'remaining': None, 'pid': None,
                        'launcher_pid': None, 'launcher_owned': False}
        self._refresh_helper()

    def _refresh_helper(self) -> None:
        helper = self._helper
        now = self._clock()
        status = self._read_helper_status()
        updated = self._status_updated(status) if status is not None else 0.0
        if status is not None and updated + 0.001 >= helper['requested_at']:
            state = str(status.get('state') or '')
            message = str(status.get('message') or '')
            helper['phase'] = status.get('phase')
            helper['remaining'] = status.get('remaining')
            helper['pid'] = status.get('pid')
            helper['launcher_pid'] = status.get('launcher_pid')
            helper['launcher_owned'] = bool(status.get('launcher_owned'))
            if state != helper.get('state'):
                helper['state'] = state
                if state == 'failed':
                    _get_logger().error(f'child session launch helper failed: {message}')
                elif state == 'cancelled':
                    _get_logger().info(f'child session launch helper was cancelled: {message}')
                elif state == 'started':
                    _get_logger().info('child session launch helper started the game; waiting for its window')
                else:
                    _get_logger().info(f'child session launch helper: {state} {message}'.rstrip())
            if message:
                helper['message'] = message
            if state in TERMINAL_HELPER_STATES:
                helper['failed'] = True
                helper['message'] = message or ('游戏启动已取消' if state == 'cancelled' else '启动游戏失败')
                return
            if state != 'started' and _process_alive(status.get('pid')) is False:
                helper['failed'] = True
                helper['message'] = ('子会话中的游戏启动助手已退出，未能启动游戏。'
                                     '请查看 logs/child_session_launch.log 后重试。')
                _get_logger().error(f'child session auto launch failed: {helper["message"]}')
                return
        reference = max(updated, float(helper['requested_at'] or 0.0))
        if helper.get('state') == 'started':
            if now - reference > STARTED_WINDOW_GRACE_SECONDS:
                helper['failed'] = True
                helper['message'] = ('官方启动器已启动游戏，但在子会话中没有找到游戏窗口。'
                                     '请查看 logs/child_session_launch.log 后重试。')
                _get_logger().error(f'child session auto launch failed: {helper["message"]}')
            return
        if now - reference > HELPER_STALE_SECONDS:
            helper['failed'] = True
            ended = False
            if _process_alive(helper.get('pid')):
                ended = self._end_stuck_helper(helper)
            if ended:
                helper['message'] = ('子会话中的游戏启动助手没有响应，已结束卡死的启动进程。'
                                     '请查看 logs/child_session_launch.log 后重试。')
            else:
                helper['message'] = ('子会话中的游戏启动助手没有响应。'
                                     '请查看 logs/child_session_launch.log 后重试。')
            _get_logger().error(f'child session auto launch failed: {helper["message"]}')

    def _end_stuck_helper(self, helper: dict) -> bool:
        """End the helper (and a launcher this launch started) that stopped responding.

        Processes are only ended when they still look like what we started:
        the helper's command line names this module, and the launcher matches
        the official launcher executable.  A launcher that was already running
        (reused) is never touched.
        """
        ended = False
        log = _get_logger()
        pid = helper.get('pid')
        if pid:
            described = _describe_process(pid)
            if described is not None:
                name, cmdline, exe = described
                if 'child_session_launch' in cmdline:
                    if _kill_process(pid):
                        log.warning(f'ended the unresponsive child session launch helper (pid {pid})')
                        ended = True
                else:
                    log.warning(f'not ending pid {pid}: it is no longer the child session launch helper')
        launcher_pid = helper.get('launcher_pid')
        if helper.get('launcher_owned') and launcher_pid:
            described = _describe_process(launcher_pid)
            if described is not None:
                name, _cmdline, exe = described
                from src.quick_launch import is_launcher_process

                if is_launcher_process(name, exe):
                    if _kill_process(launcher_pid):
                        log.warning(
                            f'ended the unresponsive official launcher started by the helper (pid {launcher_pid})')
                        ended = True
                else:
                    log.warning(f'not ending pid {launcher_pid}: it is no longer the official launcher')
        return ended

    def _request_launch(self, client, manager) -> bool:
        log = _get_logger()
        try:
            getter = getattr(manager, 'get_preferred_device', None)
            device = getter() if callable(getter) else None
            launcher_exe = self._launcher_resolver(device)
        except Exception as e:
            self._set_failure(str(e) or e.__class__.__name__)
            return False
        if not launcher_exe:
            self._set_failure('没有找到《白银之城》的官方启动器。请在设置中填写 Game Path 后重试。')
            return False
        try:
            status_file, log_file, cancel_file = self._paths()
            os.makedirs(os.path.dirname(status_file), exist_ok=True)
            if os.path.exists(cancel_file):
                os.remove(cancel_file)
        except OSError as e:
            self._set_failure(f'无法准备子会话启动日志目录：{e}')
            return False
        from src.quick_launch import child_session_game_window_size
        helper_argv = [
            '-m', HELPER_MODULE,
            '--launcher-exe', launcher_exe,
            '--status-file', status_file,
            '--log-file', log_file,
            '--cancel-file', cancel_file,
        ]
        window_size = child_session_game_window_size()
        if window_size:
            helper_argv += ['--window-size', f'{window_size[0]}x{window_size[1]}']
        arguments = subprocess.list2cmdline(helper_argv)
        requested_at = self._clock()
        log.info(f'child session auto launch: running the official launcher helper in the child session: {launcher_exe}')
        try:
            client.call('launch', path=_pythonw_executable(), args=arguments,
                        cwd=self._project_dir_provider())
        except Exception as e:
            self._set_failure(f'无法在子会话中运行游戏启动助手：{e}')
            return False
        self._helper = {'requested_at': requested_at, 'launcher_exe': launcher_exe,
                        'state': None, 'message': '', 'failed': False,
                        'phase': None, 'remaining': None, 'pid': None,
                        'launcher_pid': None, 'launcher_owned': False}
        return True


_coordinator: ChildSessionGameLauncher | None = None


def install_child_session_game_launch(app=None, *, controller_class=None,
                                      coordinator: ChildSessionGameLauncher | None = None):
    """Start the game through the official launcher when ok-spa starts in the child session.

    Wraps ``StartController._start_child_session`` (idempotent) and starts the
    watcher that launches the game as soon as the child session agent becomes
    reachable, before any task is started.
    """
    global _coordinator
    from src.ui_patch_guard import (
        CHILD_SESSION_GAME_LAUNCH_REQUIREMENTS,
        CHILD_SESSION_GAME_LAUNCH_SIGNATURES,
        guard_ui_patch,
    )

    if not guard_ui_patch(
        "child session game launch",
        CHILD_SESSION_GAME_LAUNCH_REQUIREMENTS,
        CHILD_SESSION_GAME_LAUNCH_SIGNATURES,
    ):
        return None
    if controller_class is None:
        from ok.core.start_controller import StartController as controller_class
    if getattr(controller_class, '_ok_spa_child_session_launch_installed', False):
        return _coordinator
    coordinator = coordinator or ChildSessionGameLauncher()
    from src.compat.ok_script.child_start import install

    if not install(controller_class, coordinator):
        return None
    controller_class._ok_spa_child_session_launch_installed = True
    _coordinator = coordinator
    coordinator.start()
    return coordinator


if __name__ == '__main__':
    sys.exit(helper_main())
