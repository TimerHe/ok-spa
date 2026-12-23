"""Launch Silver Palace through the official launcher.

The game verifies a launch token created by the official launcher, so ok-spa no
longer starts the Shipping executable directly.  Instead it starts
``Launcher.exe`` (or reuses an already running launcher), finds the launcher's
"开始游戏" button through Windows UI Automation, brings the launcher to the
foreground and performs a real mouse click.  When the launcher needs an update
it clicks the update button (or resumes a paused update) and waits for the
update to finish before clicking "开始游戏".  ok-script's normal startup flow
then waits for the game window.
"""
from __future__ import annotations

import os
import re
import subprocess
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from ok import Logger
from ok.core.events import communicate

from src.config_options import (
    AUTO_START_KEY,
    GAME_PATH_KEY,
    GAME_WINDOW_RESOLUTION_KEY,
    GAME_WINDOW_RESOLUTION_OPTIONS,
    KEEP_GAME_WINDOW_RESOLUTION,
    game_launch_option,
)
from src.mcp_context import is_mcp_execution
from src import startup_recovery

logger = Logger.get_logger(__name__)

SHIPPING_EXE_NAME = 'SilverPalaceClient-Win64-Shipping.exe'
LAUNCHER_EXE_NAME = 'Launcher.exe'
LAUNCHER_UI_EXE_NAME = 'SilverPalaceLauncherCN.exe'
LAUNCHER_UI_EXE_NAMES = (LAUNCHER_UI_EXE_NAME, 'SilverPalaceLauncherGlobal.exe')
_LAUNCHER_UI_EXE_NAMES_CASEFOLD = frozenset(name.casefold() for name in LAUNCHER_UI_EXE_NAMES)
GAME_WINDOW_CLASS = 'UnrealWindow'
LAUNCHER_WINDOW_TITLE = '白银之城'
START_BUTTON_TEXT = '开始游戏'
RUNNING_BUTTON_TEXT = '游戏运行中'

# The official launcher can change its main button to an update prompt.  These
# labels are normalized (all whitespace removed) before classification.
UPDATE_ACTION_TEXTS = frozenset({
    '更新', '更新游戏', '立即更新', '现在更新', '开始更新', '下载更新', '更新资源',
    '更新客户端', '更新版本', '版本更新', '检查更新', '获取更新', '安装更新',
    '应用更新', '重启并更新', '更新并重启', '立即安装', '安装', '升级', '立即升级',
    '升级游戏', '更新补丁', '安装补丁', '下载补丁', '应用补丁', '继续', '继续更新',
    '继续下载', '恢复下载', '继续下载更新', '继续更新下载', '重启', '重启启动器',
    '重启以更新', '重启并安装', '重试', '重试更新', '重新更新', '重新下载',
})
UPDATE_FAILURE_KEYWORDS = (
    '失败', '出错', '错误', '异常', '无法更新', '无法下载', '无法安装',
    '磁盘空间不足', '网络异常', '校验不通过',
)
# While an update is running the main button may offer to pause or cancel it.
# Those labels must never be clicked as if they started/resumed the update.
UPDATE_NON_ACTION_KEYWORDS = (
    '停止更新', '取消更新', '暂停更新', '停止下载', '取消下载', '暂停下载',
    '停止安装', '取消安装', '暂停安装', '停止解压', '取消解压', '暂停解压',
    '停止校验', '取消校验', '暂停校验',
)
UPDATE_POSTPONE_KEYWORDS = ('稍后更新', '稍后安装', '稍后下载', '暂不更新', '暂不升级')
UPDATE_PROGRESS_MARKERS = (
    '正在', '中', '%', '％', '…', '...', '完成', '准备', '等待', '排队', '暂停',
)
UPDATE_PROGRESS_WORDS = (
    '更新', '升级', '下载', '校验', '验证', '检查', '解压', '安装', '应用', '补丁',
    '资源', '版本', '重启', '修复',
)

LAUNCHER_WINDOW_TIMEOUT = 30.0
LAUNCHER_BUTTON_TIMEOUT = 90.0
LAUNCHER_POLL_INTERVAL = 0.5
LAUNCHER_UPDATE_TIMEOUT = 12 * 60 * 60.0
LAUNCHER_UPDATE_PROGRESS_INTERVAL = 5.0
LAUNCHER_UPDATE_LOG_INTERVAL = 30.0
LAUNCHER_UPDATE_CLICK_RETRY = 10.0
LAUNCHER_UPDATE_MAX_CLICKS = 2
LAUNCHER_RESTART_GRACE = 15.0
LAUNCHER_MAX_RESTARTS = 2
LAUNCH_CONFIRM_TIMEOUT = 30.0
LAUNCH_CONFIRM_POLL_INTERVAL = 0.25

# When the user picks a child-session game resolution, the launch helper resizes
# the game window's client area after the official launcher started the game.
# By default the window is left exactly as the game created it.  Resizing only
# changes the window size at runtime; the game's saved display settings (shared
# with the main session) are never touched.
GAME_WINDOW_RESIZE_TIMEOUT = 90.0
GAME_WINDOW_RESIZE_POLL_INTERVAL = 0.5
GAME_WINDOW_RESIZE_SETTLE_DELAY = 0.6
GAME_WINDOW_RESIZE_APPLY_ATTEMPTS = 3

# A closing game process can linger for a few seconds after its window is gone.
# Wait for it to exit (then launch once) or for a starting window to appear
# (then restore it) instead of giving up or starting a duplicate process.
_RUNNING_GAME_RESTORE_GRACE = 20.0
_RUNNING_GAME_RESTORE_POLL = 0.25

_LAUNCHER_PATH_NOT_FOUND = (
    '无法启动《白银之城》：没有找到官方启动器 Launcher.exe。'
    '请在 设置 → Game Launch → Game Path 填写官方启动器 Launcher.exe 或其安装目录。'
)
_LAUNCHER_PATH_INVALID = (
    '无法启动《白银之城》：设置中的 Game Path 无效：{path}。'
    '请填写官方启动器 Launcher.exe 或其安装目录。'
)


class QuickLaunchError(RuntimeError):
    """A launch could not be prepared or started; the message is user-facing."""


class _LaunchCancelled(Exception):
    """The user cancelled the current start from ok-script's run bar."""


# Set by install_game_launch() while a StartController start is in progress.
# StartController._cancelled() reports the cancel button, logs the cancellation
# and finishes the run bar's "starting" state, so all launcher waits just need
# to unwind quietly without showing an error.
_cancel_check: ContextVar = ContextVar('quick_launch_cancel_check', default=None)

# Set by the child-session launch helper (src.child_session_launch) so the
# launcher stages it drives are written to its status file.  The helper runs in
# another process, so ok-script's starting_emulator events emitted here never
# reach the run bar.  ``reporter(phase, message, remaining)`` is called from the
# thread that is driving the launcher; ``remaining`` is the seconds left until
# the launcher update times out, or None when the stage has no deadline.
_launch_reporter: ContextVar = ContextVar('quick_launch_launch_reporter', default=None)

# The launcher window this launch is driving: its pid, and whether this process
# started the launcher (a reused launcher belongs to the user).
_active_launch: dict = {'launcher_pid': None, 'launcher_owned': False}

# A start callback publishes its receipt only to the caller that installed
# this context.  This keeps the public return value of the historical launch
# helper (the launcher hwnd) unchanged while giving startup ownership and
# hot-update recovery unambiguous evidence about whether this process clicked.
_launch_receipt_sink: ContextVar = ContextVar('quick_launch_receipt_sink', default=None)
_launch_mutex = threading.Lock()
_start_mutex = threading.Lock()


def _report_launch_progress(phase: str, message: str, remaining: float | None = None) -> None:
    reporter = _launch_reporter.get()
    if reporter is None:
        return
    try:
        reporter(phase, message, remaining)
    except Exception as e:
        logger.debug(f'failed to report the launch stage: {e}')


def _window_pid(hwnd) -> int | None:
    try:
        import win32process

        _thread, pid = win32process.GetWindowThreadProcessId(hwnd)
        return int(pid) or None
    except Exception:
        return None


def _raise_if_cancelled() -> None:
    check = _cancel_check.get()
    if check is None:
        return
    try:
        cancelled = bool(check())
    except Exception as e:
        logger.debug(f'failed to read the start cancellation state: {e}')
        return
    if cancelled:
        raise _LaunchCancelled()


@contextmanager
def _cancellation_scope(controller):
    check = getattr(controller, '_cancelled', None)
    if not callable(check):
        yield
        return
    token = _cancel_check.set(check)
    try:
        yield
    finally:
        _cancel_check.reset(token)


@dataclass(frozen=True)
class LauncherButton:
    text: str
    left: int
    top: int
    right: int
    bottom: int

    @property
    def center(self) -> tuple[int, int]:
        return (self.left + self.right) // 2, (self.top + self.bottom) // 2


@dataclass(frozen=True)
class GameLaunchReceipt:
    """Evidence from one completed official-launcher request.

    ``clicked`` is true only when this request sent the start-button click.
    ``new_pids`` are identities that appeared after that click; a process the
    launcher merely reported as already running is never owned by this app.
    """

    window: int
    clicked: bool
    baseline_pids: frozenset[int]
    new_pids: tuple[int, ...]


def running_game_exe() -> str | None:
    """Return the Shipping exe path of an already running game, if any."""
    try:
        import psutil
    except Exception:
        return None
    try:
        for process in psutil.process_iter(['name', 'exe']):
            info = process.info
            if (info.get('name') or '').casefold() == SHIPPING_EXE_NAME.casefold():
                exe = info.get('exe')
                if exe and os.path.isfile(exe):
                    return os.path.abspath(exe)
                return ''
    except Exception as e:
        logger.debug(f'failed to inspect running game process: {e}')
    return None


def is_game_running() -> bool:
    return running_game_exe() is not None


def _game_process_ids() -> set[int]:
    """Return the PIDs of running Silver Palace game processes."""
    pids: set[int] = set()
    try:
        import psutil
        for process in psutil.process_iter(['name', 'pid']):
            try:
                if (process.info.get('name') or '').casefold() == SHIPPING_EXE_NAME.casefold():
                    pids.add(process.info['pid'])
            except Exception:
                continue
    except Exception as e:
        logger.debug(f'failed to get game process ids: {e}')
    return pids


def find_game_window(pid: int | None = None) -> int:
    """Return the game's real Unreal window even when it is minimized or hidden.

    A running Shipping process can own hidden helper/message windows (for
    example ``Base_PowerMessageWindow`` or ``ClassRGH36APC``).  Those are not
    the game window; passing one to ShowWindow/SetForegroundWindow can block
    the start thread indefinitely and prevents the official launcher from
    ever being opened.  Only ``UnrealWindow`` is a real game window.
    """
    if os.name != 'nt':
        return 0
    pids = _game_process_ids()
    if pid is not None:
        pids &= {int(pid)}
    if not pids:
        return 0
    try:
        import win32gui
        import win32process
    except Exception as e:
        logger.debug(f'failed to import win32 window helpers: {e}')
        return 0
    candidates: list[int] = []

    def collect(hwnd, _):
        try:
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            if pid in pids:
                class_name = win32gui.GetClassName(hwnd)
                if class_name == GAME_WINDOW_CLASS:
                    candidates.append(hwnd)
        except Exception:
            pass
        return True

    try:
        win32gui.EnumWindows(collect, None)
    except Exception as e:
        logger.debug(f'failed to enumerate game windows: {e}')
    return min(candidates) if candidates else 0


def _ensure_window_visible(hwnd) -> None:
    import win32con
    import win32gui

    if not win32gui.IsWindowVisible(hwnd):
        win32gui.ShowWindow(hwnd, win32con.SW_SHOW)
    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)


def _activate_window(hwnd) -> bool:
    """Restore a window and bring it to the foreground; return whether it worked."""
    try:
        import win32con
        import win32gui

        _ensure_window_visible(hwnd)
        try:
            win32gui.BringWindowToTop(hwnd)
            win32gui.SetForegroundWindow(hwnd)
            if win32gui.GetForegroundWindow() == hwnd:
                return True
        except Exception:
            pass
        # Windows blocks SetForegroundWindow from a background process unless it
        # recently received input; an Alt tap satisfies that rule in the session,
        # and toggling HWND_TOPMOST lifts the window above other windows.
        try:
            import win32api
            win32api.keybd_event(win32con.VK_MENU, 0, 0, 0)
            win32api.keybd_event(win32con.VK_MENU, 0, win32con.KEYEVENTF_KEYUP, 0)
        except Exception:
            pass
        flags = win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_SHOWWINDOW
        try:
            win32gui.SetWindowPos(hwnd, win32con.HWND_TOPMOST, 0, 0, 0, 0, flags)
            win32gui.SetWindowPos(hwnd, win32con.HWND_NOTOPMOST, 0, 0, 0, 0, flags)
        except Exception:
            pass
        try:
            win32gui.BringWindowToTop(hwnd)
            win32gui.SetForegroundWindow(hwnd)
            return win32gui.GetForegroundWindow() == hwnd
        except Exception:
            return False
    except Exception as e:
        logger.debug(f'failed to activate window {hwnd}: {e}')
        return False


def restore_game_window(*, quiet: bool = False) -> int:
    """Restore and bring the running game's window to the front; return its hwnd."""
    if os.name != 'nt':
        return 0
    hwnd = find_game_window()
    if not hwnd:
        if not quiet:
            logger.warning('Silver Palace is running but its window could not be found')
        return 0
    if _activate_window(hwnd):
        logger.info(f'restored the running Silver Palace window {hwnd}')
    elif quiet:
        logger.debug(f'could not bring the running Silver Palace window {hwnd} to the front')
    else:
        logger.warning(f'could not bring the running Silver Palace window {hwnd} to the front')
    return hwnd


def enable_dpi_awareness() -> None:
    """Use physical pixels for Win32/UIA coordinates in the calling process."""
    if os.name != 'nt':
        return
    try:
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            ctypes.windll.user32.SetProcessDPIAware()
    except Exception as e:
        logger.debug(f'failed to enable DPI awareness: {e}')


def parse_window_resolution(value) -> tuple[int, int] | None:
    """Return the ``(width, height)`` named by a configured resolution option.

    None means "keep the game's own resolution": the default option, an empty
    value, or anything that is not a WIDTHxHEIGHT pair.
    """
    if isinstance(value, (tuple, list)):
        if len(value) != 2:
            return None
        try:
            width, height = int(value[0]), int(value[1])
        except (TypeError, ValueError):
            return None
    elif isinstance(value, str):
        text = value.strip().lower().replace('×', 'x').replace('*', 'x')
        if not text or text == KEEP_GAME_WINDOW_RESOLUTION.lower():
            return None
        match = re.fullmatch(r'(\d{3,5})\s*x\s*(\d{3,5})', text)
        if not match:
            return None
        width, height = int(match.group(1)), int(match.group(2))
    else:
        return None
    if width <= 0 or height <= 0:
        return None
    return width, height


def child_session_game_window_size() -> tuple[int, int] | None:
    """Return the configured child-session game window client size.

    None (the default) tells the launch helper to leave the game window at the
    resolution the game itself picked.
    """
    try:
        from ok import og
        config = og.global_config.get_config(game_launch_option)
        return parse_window_resolution(config.get(GAME_WINDOW_RESOLUTION_KEY))
    except Exception as e:
        logger.debug(f'could not read Child Session Game Resolution setting: {e}')
        return None


def is_window_client_size(hwnd, width: int, height: int) -> bool:
    """Return whether the window is visible and its client area is exactly width x height."""
    if os.name != 'nt' or not hwnd or width <= 0 or height <= 0:
        return False
    try:
        import win32gui
        if not win32gui.IsWindow(hwnd) or not win32gui.IsWindowVisible(hwnd) or win32gui.IsIconic(hwnd):
            return False
        left, top, right, bottom = win32gui.GetClientRect(hwnd)
        return (right - left, bottom - top) == (int(width), int(height))
    except Exception as e:
        logger.debug(f'failed to read the client size of window {hwnd}: {e}')
        return False


def _outer_size_for_client(width: int, height: int, style: int, exstyle: int,
                           has_menu: bool, hwnd: int = 0) -> tuple[int, int]:
    """Outer window size (frame included) for a width x height client area."""
    try:
        import ctypes
        from ctypes import wintypes
        rect = wintypes.RECT(0, 0, int(width), int(height))
        user32 = ctypes.windll.user32
        adjusted = False
        adjust_for_dpi = getattr(user32, 'AdjustWindowRectExForDpi', None)
        if adjust_for_dpi is not None:
            dpi = int(getattr(user32, 'GetDpiForWindow', lambda _hwnd: 96)(hwnd) or 96)
            adjusted = bool(adjust_for_dpi(ctypes.byref(rect), int(style), bool(has_menu), int(exstyle), dpi))
        if not adjusted:
            adjusted = bool(user32.AdjustWindowRectEx(ctypes.byref(rect), int(style), bool(has_menu), int(exstyle)))
        if not adjusted:
            return 0, 0
        return rect.right - rect.left, rect.bottom - rect.top
    except Exception as e:
        logger.debug(f'could not calculate the window frame: {e}')
        return 0, 0


def _window_outer_size(hwnd, width: int, height: int) -> tuple[int, int]:
    """Outer window size (frame included) that gives a width x height client area."""
    try:
        import win32con
        import win32gui
        style = win32gui.GetWindowLong(hwnd, win32con.GWL_STYLE)
        exstyle = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
        menu = bool(win32gui.GetMenu(hwnd))
        return _outer_size_for_client(width, height, style, exstyle, menu, hwnd)
    except Exception as e:
        logger.debug(f'could not calculate the frame of window {hwnd}: {e}')
        return 0, 0


def make_window_client_size(hwnd, width: int, height: int) -> bool:
    """Resize the window so its client area is exactly width x height.

    The window is moved to the desktop origin and keeps the style (title bar,
    frame) the game chose; only the runtime window size changes.  A minimized or
    maximized window is restored first.  Best effort: failures are logged and
    reported as False.
    """
    if os.name != 'nt' or not hwnd or width <= 0 or height <= 0:
        return False
    try:
        import win32con
        import win32gui
        if not win32gui.IsWindow(hwnd):
            return False
        style = win32gui.GetWindowLong(hwnd, win32con.GWL_STYLE)
        if win32gui.IsIconic(hwnd) or style & win32con.WS_MAXIMIZE:
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        outer_width, outer_height = _window_outer_size(hwnd, width, height)
        if outer_width <= 0 or outer_height <= 0:
            return False
        flags = win32con.SWP_FRAMECHANGED | win32con.SWP_SHOWWINDOW
        win32gui.SetWindowPos(hwnd, win32con.HWND_TOP, 0, 0, outer_width, outer_height, flags)
        _activate_window(hwnd)
        return is_window_client_size(hwnd, width, height)
    except Exception as e:
        logger.warning(f'failed to resize window {hwnd} to a {width}x{height} client area: {e}')
        return False


def ensure_game_window_resolution(width: int, height: int, hwnd: int | None = None, *,
                                  timeout: float | None = None) -> bool:
    """Wait for the game window, then resize its client area to width x height.

    Only the child-session launch helper calls this when the user picked a
    resolution in Game Launch settings.  Failures are logged and never abort
    the launch.
    """
    if os.name != 'nt' or width <= 0 or height <= 0:
        return False
    timeout = GAME_WINDOW_RESIZE_TIMEOUT if timeout is None else timeout
    deadline = time.monotonic() + timeout
    while not hwnd:
        hwnd = find_game_window()
        if hwnd:
            break
        if time.monotonic() >= deadline:
            logger.warning(
                f'game window did not appear within {timeout:.0f}s; keeping the resolution chosen by the game')
            return False
        time.sleep(GAME_WINDOW_RESIZE_POLL_INTERVAL)
    for attempt in range(1, GAME_WINDOW_RESIZE_APPLY_ATTEMPTS + 1):
        if make_window_client_size(hwnd, width, height):
            time.sleep(GAME_WINDOW_RESIZE_SETTLE_DELAY)
            if is_window_client_size(hwnd, width, height):
                logger.info(f'game window {hwnd} client area is {width}x{height}')
                return True
        if attempt < GAME_WINDOW_RESIZE_APPLY_ATTEMPTS:
            logger.debug(f'window resize attempt {attempt} for window {hwnd} did not stick, retrying')
            time.sleep(GAME_WINDOW_RESIZE_POLL_INTERVAL)
    logger.warning(f'could not resize the game window {hwnd} to a {width}x{height} client area')
    return False


def _registry_install_roots() -> list[str]:
    roots = []
    if os.name != 'nt':
        return roots
    try:
        import winreg
    except ImportError:
        return roots
    uninstall = r'SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall'
    views = [winreg.KEY_READ | winreg.KEY_WOW64_64KEY, winreg.KEY_READ | winreg.KEY_WOW64_32KEY]
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for view in views:
            try:
                with winreg.OpenKey(hive, uninstall, 0, view) as parent:
                    index = 0
                    while True:
                        try:
                            name = winreg.EnumKey(parent, index)
                        except OSError:
                            break
                        index += 1
                        try:
                            with winreg.OpenKey(parent, name, 0, view) as item:
                                display = str(_reg_value(item, 'DisplayName') or '')
                                folded = display.casefold()
                                if not any(word in folded for word in
                                           ('silverpalace', 'silver palace', '白银之城')):
                                    continue
                                for key in ('InstallLocation', 'DisplayIcon', 'UninstallString'):
                                    value = _reg_value(item, key)
                                    if value:
                                        roots.append(_clean_registry_path(str(value)))
                        except OSError:
                            continue
            except OSError:
                continue
    return [root for root in roots if root]


def _reg_value(key, name):
    try:
        import winreg
        value, _ = winreg.QueryValueEx(key, name)
        return value
    except OSError:
        return None


def _clean_registry_path(value: str) -> str:
    value = value.strip().strip('"')
    if ',' in value:
        value = value.split(',', 1)[0].strip('"')
    value = value.strip().strip('"')
    if os.path.isfile(value):
        return os.path.dirname(value)
    return value


def _default_install_roots() -> list[str]:
    roots = []
    for env_name in ('ProgramFiles', 'ProgramFiles(x86)', 'LOCALAPPDATA'):
        base = os.environ.get(env_name)
        if not base:
            continue
        for name in ('SilverPalaceLauncherCN', 'SilverPalaceLauncherGlobal', 'SilverPalace', 'Silver Palace'):
            roots.append(os.path.join(base, name))
    return roots


def _launcher_in_install_root(root: str) -> str | None:
    """Return Launcher.exe (or the versioned UI exe) under an install root."""
    root = os.path.abspath(root)
    direct = os.path.join(root, LAUNCHER_EXE_NAME)
    if os.path.isfile(direct):
        return direct
    if not os.path.isdir(root):
        return None
    try:
        with os.scandir(root) as entries:
            for entry in entries:
                if not entry.is_dir():
                    continue
                for ui_name in LAUNCHER_UI_EXE_NAMES:
                    candidate = os.path.join(entry.path, ui_name)
                    if os.path.isfile(candidate):
                        return candidate
    except OSError:
        pass
    return None


def normalize_launcher_exe(raw: str | os.PathLike | None) -> str | None:
    """Accept Launcher.exe, the install root, a versioned launcher exe, or a game path."""
    if not raw:
        return None
    path = os.path.expandvars(os.path.expanduser(str(raw).strip().strip('"')))
    if not path:
        return None
    path = os.path.abspath(path)
    if os.path.isfile(path):
        basename = os.path.basename(path).casefold()
        if basename == LAUNCHER_EXE_NAME.casefold():
            return path
        if basename in _LAUNCHER_UI_EXE_NAMES_CASEFOLD:
            parent = os.path.dirname(path)
            for candidate in (os.path.join(os.path.dirname(parent), LAUNCHER_EXE_NAME),
                              os.path.join(parent, LAUNCHER_EXE_NAME)):
                if os.path.isfile(candidate):
                    return candidate
            return path
        directory = os.path.dirname(path)
    elif os.path.isdir(path):
        directory = path
    else:
        return None
    # Walk up from a game folder or versioned launcher folder to the install root.
    for _ in range(6):
        found = _launcher_in_install_root(directory)
        if found:
            return found
        parent = os.path.dirname(directory)
        if parent == directory:
            break
        directory = parent
    return None


def is_launcher_process(name: str | None, exe: str | None = '') -> bool:
    """Whether a process name/path belongs to the CN or Global official launcher."""
    normalized_name = (name or '').casefold()
    normalized_exe = (exe or '').casefold()
    return (
        normalized_name in _LAUNCHER_UI_EXE_NAMES_CASEFOLD
        or (
            normalized_name == LAUNCHER_EXE_NAME.casefold()
            and 'silverpalace' in normalized_exe
        )
    )


def _launcher_process_ids() -> set[int]:
    pids: set[int] = set()
    try:
        import psutil
        for process in psutil.process_iter(['name', 'pid', 'exe']):
            try:
                info = process.info
                name = info.get('name') or ''
                exe = info.get('exe') or ''
                if is_launcher_process(name, exe):
                    pids.add(info['pid'])
            except Exception:
                continue
    except Exception as e:
        logger.debug(f'failed to get launcher process ids: {e}')
    return pids


def running_launcher_exe() -> str | None:
    """Return the executable path of a running official launcher, if any."""
    try:
        import psutil
    except Exception:
        return None
    try:
        for process in psutil.process_iter(['name', 'exe']):
            info = process.info
            name = info.get('name') or ''
            exe = info.get('exe') or ''
            if not is_launcher_process(name, exe):
                continue
            if name.casefold() in _LAUNCHER_UI_EXE_NAMES_CASEFOLD:
                return os.path.abspath(exe) if exe and os.path.isfile(exe) else ''
            if exe and os.path.isfile(exe):
                return os.path.abspath(exe)
            return ''
    except Exception as e:
        logger.debug(f'failed to inspect running launcher process: {e}')
    return None


def discover_launcher_exe(device_exe: str | None = None) -> str | None:
    """Find the official launcher from env/running process/registry/default folders."""
    candidates = [
        os.environ.get('SILVER_PALACE_LAUNCHER_PATH'),
        os.environ.get('SILVER_PALACE_GAME_PATH'),
        running_launcher_exe(),
        running_game_exe(),
        device_exe,
    ]
    candidates.extend(_registry_install_roots())
    candidates.extend(_default_install_roots())
    for candidate in candidates:
        exe = normalize_launcher_exe(candidate)
        if exe:
            return exe
    return None


def _configured_game_path() -> str:
    try:
        from ok import og
        config = og.global_config.get_config(game_launch_option)
        return str(config.get(GAME_PATH_KEY) or '').strip()
    except Exception as e:
        logger.debug(f'could not read Game Path setting: {e}')
        return ''


def resolve_launcher_exe(device: dict | None = None) -> str:
    """Resolve Launcher.exe, preferring the explicit Game Path setting."""
    raw = _configured_game_path()
    if raw:
        exe = normalize_launcher_exe(raw)
        if not exe:
            raise QuickLaunchError(_LAUNCHER_PATH_INVALID.format(path=raw))
        return exe
    exe = discover_launcher_exe(device_exe=(device or {}).get('full_path'))
    if not exe:
        raise QuickLaunchError(_LAUNCHER_PATH_NOT_FOUND)
    return exe


def find_launcher_window() -> int:
    """Return the official launcher's real top-level UI window.

    Qt creates several internal top-level helper windows in the launcher
    process.  In particular ``QTrayIconMessageWindow`` is a hidden message
    window; calling ShowWindow on it turns it into a large blank white window.
    Only real ``QWindow`` UI windows are eligible here, and any tray helper that
    was previously shown is restored to its hidden state.
    """
    if os.name != 'nt':
        return 0
    pids = _launcher_process_ids()
    if not pids:
        return 0
    try:
        import win32gui
        import win32process
    except Exception as e:
        logger.debug(f'failed to import win32 window helpers: {e}')
        return 0
    candidates: list[tuple[int, int, int, int]] = []
    tray_helpers: list[int] = []

    def collect(hwnd, _):
        try:
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            if pid not in pids:
                return True
            class_name = win32gui.GetClassName(hwnd) or ''
            if class_name == 'ConsoleWindowClass':
                return True
            title = win32gui.GetWindowText(hwnd) or ''
            if 'TrayIcon' in class_name or 'TrayIcon' in title:
                if win32gui.IsWindowVisible(hwnd):
                    tray_helpers.append(hwnd)
                return True
            if 'QWindow' not in class_name:
                return True
            rect = win32gui.GetWindowRect(hwnd)
            width = max(0, rect[2] - rect[0])
            height = max(0, rect[3] - rect[1])
            # Qt creates hidden 1x1 placeholder QWindows before the real UI is
            # ready; they are not the launcher window and must never be shown.
            if width <= 1 or height <= 1:
                return True
            area = width * height
            visible = 1 if win32gui.IsWindowVisible(hwnd) else 0
            candidates.append((
                0 if title == LAUNCHER_WINDOW_TITLE else 1,
                -visible,
                -area,
                hwnd,
            ))
        except Exception:
            pass
        return True

    try:
        win32gui.EnumWindows(collect, None)
    except Exception as e:
        logger.debug(f'failed to enumerate launcher windows: {e}')
    for helper in tray_helpers:
        try:
            logger.info(f'hiding the official launcher tray helper window {helper}')
            win32gui.ShowWindow(helper, 0)
        except Exception as e:
            logger.debug(f'failed to hide launcher tray helper window {helper}: {e}')
    candidates.sort()
    return candidates[0][3] if candidates else 0


_uia_lock = threading.Lock()
_uia_thread_local = threading.local()


def _get_uia():
    cached = getattr(_uia_thread_local, 'value', None)
    if cached is not None:
        return cached
    with _uia_lock:
        import comtypes
        import comtypes.client
        try:
            comtypes.CoInitialize()
        except Exception as e:
            # Another component may already have initialized COM with a different
            # threading model; UIA can still be used from this thread.
            logger.debug(f'COM initialization note: {e}')
        comtypes.client.GetModule('UIAutomationCore.dll')
        from comtypes.gen import UIAutomationClient as UIA
        uia = comtypes.client.CreateObject(UIA.CUIAutomation, interface=UIA.IUIAutomation)
    value = (uia, UIA)
    _uia_thread_local.value = value
    return value


def _find_status_button(uia, UIA, root) -> LauncherButton | None:
    """Find the text/rect of the launcher's status button (开始游戏/游戏运行中/...)."""
    walker = uia.ControlViewWalker
    elements = root.FindAll(UIA.TreeScope_Descendants, uia.CreateTrueCondition())
    count = elements.Length
    found: list[LauncherButton] = []
    for index in range(count):
        element = elements.GetElement(index)
        text = (element.CurrentName or '').strip()
        if not text:
            continue
        parent = walker.GetParentElement(element)
        if not parent or parent.CurrentClassName != 'GameStatusButton':
            continue
        rect = parent.CurrentBoundingRectangle
        if rect.right <= rect.left or rect.bottom <= rect.top:
            continue
        found.append(LauncherButton(text, int(rect.left), int(rect.top),
                                    int(rect.right), int(rect.bottom)))
    for button in found:
        if button.text == START_BUTTON_TEXT:
            return button
    if found:
        return found[0]
    # Fallback: some launcher builds expose the text directly on the button.
    for index in range(count):
        element = elements.GetElement(index)
        if element.CurrentClassName != 'GameStatusButton':
            continue
        text = (element.CurrentName or '').strip()
        if not text:
            continue
        rect = element.CurrentBoundingRectangle
        if rect.right > rect.left and rect.bottom > rect.top:
            return LauncherButton(text, int(rect.left), int(rect.top),
                                  int(rect.right), int(rect.bottom))
    return None


def launcher_status(hwnd) -> LauncherButton | None:
    """Read the launcher's current status button through UI Automation."""
    if os.name != 'nt' or not hwnd:
        return None
    uia, UIA = _get_uia()
    try:
        root = uia.ElementFromHandle(hwnd)
        return _find_status_button(uia, UIA, root)
    except Exception as e:
        logger.debug(f'failed to read official launcher UI state: {e}')
        return None


def launch_launcher(exe_path: str) -> subprocess.Popen:
    """Start the official launcher bootstrap process."""
    if not os.path.isfile(exe_path):
        raise QuickLaunchError(f'官方启动器不存在：{exe_path}')
    try:
        process = subprocess.Popen(
            [exe_path],
            cwd=os.path.dirname(exe_path),
            close_fds=True,
        )
    except Exception as e:
        raise QuickLaunchError(f'启动官方启动器失败：{e}') from e
    logger.info(f'started official Silver Palace launcher: {exe_path}, pid {process.pid}')
    return process


def _wait_for_launcher_window(timeout: float | None = None) -> int:
    timeout = LAUNCHER_WINDOW_TIMEOUT if timeout is None else timeout
    deadline = time.monotonic() + timeout
    while True:
        _raise_if_cancelled()
        _report_launch_progress('launcher', '正在等待官方启动器窗口出现')
        hwnd = find_launcher_window()
        if hwnd:
            return hwnd
        if time.monotonic() >= deadline:
            return 0
        time.sleep(LAUNCHER_POLL_INTERVAL)


def _normalize_status_text(text: str) -> str:
    """Remove whitespace/newlines that Qt may insert into UIA label text."""
    return ''.join((text or '').split())


def _classify_launcher_status(text: str) -> str:
    """Classify the launcher's main button text into a startup state.

    Returns ``start``, ``running``, ``update_action``, ``updating``, ``failed``
    or ``unknown``.  The launcher's exact update wording is not documented, so
    classification is deliberately keyword based instead of matching one label.
    """
    normalized = _normalize_status_text(text)
    if normalized == START_BUTTON_TEXT:
        return 'start'
    if normalized == RUNNING_BUTTON_TEXT:
        return 'running'
    if any(keyword in normalized for keyword in UPDATE_FAILURE_KEYWORDS):
        return 'failed'
    if any(keyword in normalized for keyword in UPDATE_NON_ACTION_KEYWORDS):
        return 'updating'
    if any(keyword in normalized for keyword in UPDATE_POSTPONE_KEYWORDS):
        return 'unknown'
    if normalized in UPDATE_ACTION_TEXTS:
        return 'update_action'
    if normalized in ('暂停', '已暂停', '下载暂停', '下载已暂停', '更新暂停', '更新已暂停'):
        return 'updating'
    if any(marker in normalized for marker in UPDATE_PROGRESS_MARKERS):
        if any(word in normalized for word in UPDATE_PROGRESS_WORDS):
            return 'updating'
    if any(word in normalized for word in ('更新', '升级')):
        if any(word in normalized for word in ('校验', '解压', '安装', '应用', '补丁', '资源')):
            return 'updating'
        return 'update_action'
    if any(word in normalized for word in ('校验', '解压', '补丁')):
        return 'updating'
    return 'unknown'


def _emit_update_progress(remaining: float) -> None:
    """Keep the ok-script run bar alive while an update exceeds a normal launch."""
    try:
        communicate.starting_emulator.emit(False, None, max(1, int(remaining)))
    except Exception as e:
        logger.debug(f'failed to report official launcher update progress: {e}')


# StartController methods the official-launcher start relies on after the
# launch request.  ok-script is pinned to 3.0.31; TestStartControllerContract
# in tests/TestCompatibilityFacade.py pins these surfaces.
_POST_LAUNCH_CONTROLLER_METHODS = ('_wait_until_started_window_stable', '_wait_until_device_ready',
                                   'resize_to_requested_size')


def _mouse_click_button(hwnd, button: LauncherButton, label: str) -> None:
    """Click a launcher button through ok-script's foreground interaction.

    ``src.compat.ok_script.launcher_click`` re-checks that the launcher is still
    shown, in front and not covered at the button centre before it lets
    ok-script's ``PynputInteraction`` press the button.
    """
    from src.compat.ok_script.launcher_click import click_launcher_point
    x, y = button.center
    try:
        click_launcher_point(hwnd, x, y)
    except Exception as e:
        raise QuickLaunchError(f'点击官方启动器的「{label}」按钮失败：{e}') from e
    logger.info(f'clicked the official launcher button 「{label}」 at ({x}, {y})')


def _click_update_button(hwnd) -> None:
    """Bring the launcher forward and click its update/resume button."""
    _raise_if_cancelled()
    if not _activate_window(hwnd):
        raise QuickLaunchError(
            '官方启动器需要更新，但无法将启动器切换到前台。请手动切到官方启动器并点击更新。')
    button = launcher_status(hwnd)
    if button is None:
        raise QuickLaunchError('无法读取官方启动器的更新按钮，请重试。')
    if _classify_launcher_status(button.text) != 'update_action':
        logger.info(f'official launcher state changed before clicking update: 「{button.text}」')
        return
    logger.info(f'official launcher update button detected: 「{button.text}」')
    _mouse_click_button(hwnd, button, button.text)


def _wait_for_start_button(timeout: float | None = None, update_timeout: float | None = None,
                           launcher_exe: str | None = None) -> tuple[int, LauncherButton]:
    """Wait until the launcher is ready to start, driving its update flow if needed."""
    timeout = LAUNCHER_BUTTON_TIMEOUT if timeout is None else timeout
    update_timeout = LAUNCHER_UPDATE_TIMEOUT if update_timeout is None else update_timeout
    started = time.monotonic()
    deadline = started + timeout
    update_deadline = None
    update_started = False
    update_clicks: dict[str, int] = {}
    update_click_times: dict[str, float] = {}
    last_text = ''
    last_log_time = 0.0
    last_progress_emit = 0.0
    missing_since = None
    launcher_restarts = 0
    status_hwnd = None
    while True:
        _raise_if_cancelled()
        now = time.monotonic()
        hwnd = find_launcher_window()
        if hwnd:
            missing_since = None
            if hwnd != status_hwnd:
                status_hwnd = hwnd
                _active_launch['launcher_pid'] = _window_pid(hwnd)
            try:
                _ensure_window_visible(hwnd)
            except Exception as e:
                logger.debug(f'failed to show official launcher window: {e}')
            button = launcher_status(hwnd)
            if button:
                last_text = button.text
                kind = _classify_launcher_status(button.text)
                if kind == 'start':
                    return hwnd, button
                if kind == 'failed':
                    raise QuickLaunchError(
                        f'官方启动器更新失败（当前状态：{button.text}）。请手动处理更新后重试。')
                if kind == 'update_action':
                    if not update_started:
                        update_started = True
                        update_deadline = now + update_timeout
                        logger.info(
                            f'official launcher needs an update before start: 「{button.text}」')
                    _report_launch_progress('update_action', f'官方启动器需要更新：{button.text}')
                    label = _normalize_status_text(button.text)
                    clicks = update_clicks.get(label, 0)
                    last_click = update_click_times.get(label, 0.0)
                    if clicks >= LAUNCHER_UPDATE_MAX_CLICKS:
                        if now - last_click >= LAUNCHER_UPDATE_CLICK_RETRY:
                            raise QuickLaunchError(
                                f'官方启动器更新操作未生效（当前按钮：{button.text}）。'
                                '请手动处理更新后重试。')
                    elif clicks == 0 or now - last_click >= LAUNCHER_UPDATE_CLICK_RETRY:
                        _raise_if_cancelled()
                        _click_update_button(hwnd)
                        update_clicks[label] = clicks + 1
                        update_click_times[label] = time.monotonic()
                        last_progress_emit = 0.0
                elif kind == 'updating':
                    if not update_started:
                        update_started = True
                        update_deadline = now + update_timeout
                        logger.info(
                            f'official launcher is updating before start: 「{button.text}」')
                    # A new update phase (download -> verify -> install) may show
                    # the same action label again; allow it to be clicked afresh.
                    update_clicks.clear()
                    update_click_times.clear()
                    if now - last_log_time >= LAUNCHER_UPDATE_LOG_INTERVAL:
                        logger.info(f'official launcher update in progress: 「{button.text}」')
                        last_log_time = now
                    if now - last_progress_emit >= LAUNCHER_UPDATE_PROGRESS_INTERVAL:
                        _emit_update_progress(update_deadline - now)
                        _report_launch_progress(
                            'updating', f'官方启动器正在更新：{button.text}', update_deadline - now)
                        last_progress_emit = now
                elif kind == 'running':
                    _report_launch_progress('starting_game', '官方启动器显示游戏正在运行，正在等待游戏窗口')
                else:
                    _report_launch_progress('waiting_start', '正在等待官方启动器就绪')
        elif update_started and launcher_exe:
            if missing_since is None:
                missing_since = now
            elif (now - missing_since >= LAUNCHER_RESTART_GRACE
                  and launcher_restarts < LAUNCHER_MAX_RESTARTS
                  and not _launcher_process_ids()):
                logger.info('official launcher exited during update, restarting it')
                launch_launcher(launcher_exe)
                _report_launch_progress('restarting', '官方启动器在更新时退出，正在重新打开')
                launcher_restarts += 1
                missing_since = None
        if not hwnd:
            _report_launch_progress('launcher', '正在等待官方启动器窗口出现')
        now = time.monotonic()
        if update_started:
            if now >= update_deadline:
                state = f'当前状态：{last_text}。' if last_text else '未读取到启动器按钮。'
                raise QuickLaunchError(
                    f'官方启动器仍在更新，等待 {int(now - started)} 秒后仍未完成。{state}'
                    '请等待更新完成后再启动游戏。')
        elif now >= deadline:
            break
        time.sleep(LAUNCHER_POLL_INTERVAL)
    if last_text == RUNNING_BUTTON_TEXT:
        raise QuickLaunchError('官方启动器显示「游戏运行中」，但没有检测到游戏进程。请稍后重试或重启官方启动器。')
    state = f'当前按钮：{last_text}。' if last_text else '未读取到启动按钮。'
    raise QuickLaunchError(
        f'官方启动器未出现「{START_BUTTON_TEXT}」按钮。{state}请确认启动器已完成更新并已登录。')


def click_start_button(hwnd) -> bool:
    """Bring the launcher forward and click its 开始游戏 button with real mouse input.

    Returns ``True`` when a real click was sent, or ``False`` when the
    launcher already reports that the game is running and no click was needed.
    """
    _raise_if_cancelled()
    if not _activate_window(hwnd):
        raise QuickLaunchError('无法将官方启动器切换到前台，请手动切到官方启动器后重试。')
    button = launcher_status(hwnd)
    if button is None:
        raise QuickLaunchError('无法读取官方启动器的启动按钮，请重试。')
    kind = _classify_launcher_status(button.text)
    if kind == 'running':
        logger.info('official launcher reports the game is already running; skip clicking')
        return False
    if kind in ('update_action', 'updating'):
        raise QuickLaunchError(
            f'官方启动器正在更新或需要更新（当前按钮：{button.text}），请等待更新完成后重试。')
    if button.text != START_BUTTON_TEXT:
        raise QuickLaunchError(f'官方启动器当前按钮为「{button.text}」，暂时无法启动游戏。')
    _raise_if_cancelled()
    _mouse_click_button(hwnd, button, START_BUTTON_TEXT)
    return True


def _wait_for_game_process(timeout: float | None = None, existing_pids: set[int] | None = None,
                           require_window: bool = False) -> bool:
    """Wait for the game to appear after clicking the launcher button.

    ``existing_pids`` are game processes that were already alive before the
    click (for example a stale, windowless Shipping process).  They must not
    count as confirmation of the new launch; wait for a new PID or a real
    game window instead.  ``require_window`` is used when the launcher said
    the game was already running and no click was sent.
    """
    timeout = LAUNCH_CONFIRM_TIMEOUT if timeout is None else timeout
    deadline = time.monotonic() + timeout
    while True:
        _raise_if_cancelled()
        if require_window:
            _report_launch_progress('starting_game', '官方启动器显示游戏正在运行，正在等待游戏窗口')
        else:
            _report_launch_progress('starting_game', '已点击「开始游戏」，正在等待游戏进程启动')
        if require_window:
            if find_game_window():
                return True
        elif existing_pids:
            if find_game_window() or (_game_process_ids() - existing_pids):
                return True
        elif is_game_running():
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(LAUNCH_CONFIRM_POLL_INTERVAL)


def launch_via_official_launcher_details(
        device: dict | None = None, launcher_exe: str | None = None) -> GameLaunchReceipt:
    """Run one launcher request and return evidence; reject concurrent starts."""
    if not _launch_mutex.acquire(blocking=False):
        raise QuickLaunchError('已有游戏启动流程正在进行，已拒绝并发重复启动')
    try:
        return _launch_via_official_launcher_locked(device=device, launcher_exe=launcher_exe)
    finally:
        _launch_mutex.release()


def launch_via_official_launcher(device: dict | None = None, launcher_exe: str | None = None) -> int:
    """Compatibility wrapper: return the official launcher hwnd, as before."""
    return launch_via_official_launcher_details(device=device, launcher_exe=launcher_exe).window


def _launch_via_official_launcher_locked(
        device: dict | None = None, launcher_exe: str | None = None) -> GameLaunchReceipt:
    """Start the official launcher if needed, click 开始游戏, and confirm the game process.

    ``launcher_exe`` lets the child-session launch helper use the path that was
    resolved on the host desktop; when it is omitted the path is resolved here.
    """
    _raise_if_cancelled()
    if launcher_exe is None:
        launcher_exe = resolve_launcher_exe(device)
    else:
        resolved = normalize_launcher_exe(launcher_exe)
        if not resolved:
            raise QuickLaunchError(_LAUNCHER_PATH_INVALID.format(path=launcher_exe))
        launcher_exe = resolved
    existing_game_pids = _game_process_ids()
    _active_launch['launcher_pid'] = None
    _active_launch['launcher_owned'] = False
    hwnd = find_launcher_window()
    if hwnd:
        logger.info('official Silver Palace launcher is already running, reusing its window')
    else:
        _report_launch_progress('launcher', '正在打开官方启动器')
        launch_launcher(launcher_exe)
        _active_launch['launcher_owned'] = True
        _report_launch_progress('launcher', '正在等待官方启动器窗口出现')
        hwnd = _wait_for_launcher_window()
        if not hwnd:
            raise QuickLaunchError('官方启动器已启动，但没有找到启动器窗口。请手动打开官方启动器后重试。')
    hwnd, _button = _wait_for_start_button(launcher_exe=launcher_exe)
    _raise_if_cancelled()
    _report_launch_progress('starting_game', f'正在点击官方启动器的「{START_BUTTON_TEXT}」')
    clicked = click_start_button(hwnd)
    if clicked:
        if existing_game_pids:
            confirmed = _wait_for_game_process(existing_pids=existing_game_pids)
        else:
            confirmed = _wait_for_game_process()
    else:
        confirmed = _wait_for_game_process(require_window=True)
    if not confirmed:
        if clicked:
            raise QuickLaunchError(
                f'已点击官方启动器的「{START_BUTTON_TEXT}」，但没有检测到游戏进程启动。请检查启动器状态后重试。')
        raise QuickLaunchError(
            '官方启动器显示「游戏运行中」，但没有找到游戏窗口。'
            '可能存在残留的游戏进程，请关闭后重试。')
    logger.info('Silver Palace was started through the official launcher')
    new_pids = tuple(sorted(_game_process_ids() - existing_game_pids)) if clicked else ()
    receipt = GameLaunchReceipt(
        window=int(hwnd),
        clicked=bool(clicked),
        baseline_pids=frozenset(existing_game_pids),
        new_pids=new_pids,
    )
    sink = _launch_receipt_sink.get()
    if sink is not None:
        sink.append(receipt)
    return receipt


def _launch_for_device(controller, device):
    launch_via_official_launcher(device)


def _launch_for_device_with_receipt(controller, device):
    """Return this request's receipt, or None when a legacy wrapper was used."""
    receipts: list[GameLaunchReceipt] = []
    token = _launch_receipt_sink.set(receipts)
    try:
        _launch_for_device(controller, device)
    finally:
        _launch_receipt_sink.reset(token)
    return receipts[-1] if receipts else None


def _startup_recovery_ops(executor, device=None, launcher_exe=None):
    """Bind launcher-owned callbacks for the startup recovery policy."""
    return startup_recovery.StartupRecoveryOps(
        executor,
        device,
        launcher_exe=launcher_exe,
        raise_if_cancelled=_raise_if_cancelled,
        launch_cancelled=_LaunchCancelled,
        game_process_ids=_game_process_ids,
        find_game_window=find_game_window,
        activate_window=_activate_window,
        launch_fallback=launch_via_official_launcher_details,
        confirm_poll_interval=LAUNCH_CONFIRM_POLL_INTERVAL,
    )


def _restore_running_game(grace: float | None = None) -> str:
    """Restore a running game, or wait for a closing process to exit.

    Returns ``'restored'`` when the existing window was brought back,
    ``'exited'`` when no game process is left (launch a fresh instance), or
    ``'running'`` when a process is still alive without a restorable window
    after ``grace`` seconds.
    """
    _raise_if_cancelled()
    if restore_game_window():
        logger.info('Silver Palace is already running, restored its window')
        return 'restored'
    if grace is None:
        grace = _RUNNING_GAME_RESTORE_GRACE
    deadline = time.monotonic() + grace
    while is_game_running():
        _raise_if_cancelled()
        if restore_game_window(quiet=True):
            logger.info('Silver Palace is already running, restored its window')
            return 'restored'
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            logger.info(
                'Silver Palace process is running but has no restorable game window; '
                'falling back to the official launcher')
            return 'running'
        time.sleep(min(_RUNNING_GAME_RESTORE_POLL, remaining))
    logger.info('Silver Palace exited while restoring its window, launching a new instance')
    return 'exited'


def _is_taskless_controller_start(controller):
    """Whether StartController is currently running its no-task start path."""
    return (bool(getattr(controller, 'starting', False))
            and getattr(controller, '_active_task', None) is None)


def _handle_launch_login(controller, executor, wait_for_appear):
    """Click through the game login screen before a task is started.

    Returns True when the start was cancelled and must stop.
    """
    from src.launch_login import LOGIN_CANCELLED, handle_launch_login
    from src.run_bar_phase import set_starting_phase
    set_starting_phase('正在处理游戏登录界面')
    try:
        result = handle_launch_login(
            executor,
            controller=controller,
            wait_for_appear=wait_for_appear,
            allow_focus=not _is_taskless_controller_start(controller),
        )
    except Exception as e:
        # A login helper failure must never prevent the game/task from starting.
        logger.error(f'launch login unexpected error: {e}', e)
        return False
    finally:
        set_starting_phase('')
    return result == LOGIN_CANCELLED


def install_game_launch(controller):
    """Route the app's normal Windows start action through the official launcher."""
    original_start_device = controller.start_device

    def start_device(initial_refresh_done=False):
        from ok import og
        manager = getattr(og, 'device_manager', None)
        device = manager.get_preferred_device() if manager else None
        uses_child_session = getattr(manager, 'uses_child_session', lambda: False)()
        if not device or device.get('device') != 'windows' or uses_child_session:
            return original_start_device(initial_refresh_done=initial_refresh_done)
        if is_mcp_execution(getattr(og, 'executor', None)):
            # MCP screenshots and code probes use the normal start/prepare path
            # before running.  They are not a user request to launch the game,
            # restore its window, or move focus away from the current app.
            if not device.get('connected'):
                logger.info('MCP probe will not launch or restore the game window')
                return False
            return original_start_device(initial_refresh_done=initial_refresh_done)
        taskless_start = _is_taskless_controller_start(controller)
        if device.get('connected'):
            # Resuming the executor or opening the app must not pull the game
            # forward. Only an explicitly requested task may change focus.
            if not taskless_start and is_game_running():
                restore_game_window()
                # The connected game may still be showing the login screen.
                # Handle it before the onetime task takes over the executor
                # (which would starve the Auto Login trigger task).
                if _handle_launch_login(controller, getattr(og, 'executor', None), wait_for_appear=False):
                    return False
            return original_start_device(initial_refresh_done=initial_refresh_done)
        with _cancellation_scope(controller):
            try:
                _raise_if_cancelled()
                launch_receipt = None
                # The top-right run switch calls start() without a task. When the
                # game is not connected, pressing that switch is an explicit request
                # to launch it; do not skip the official launcher just because no
                # one-time task was selected.
                if is_game_running():
                    # The game can lose its window handle when minimized; never start
                    # a duplicate while it lives.  If the old process is shutting down
                    # and exits while we wait, launch a fresh instance afterwards.
                    # A stale process without a real UnrealWindow must not stop the
                    # official launcher from being opened either.
                    if _restore_running_game() != 'restored':
                        launch_receipt = _launch_for_device_with_receipt(controller, device)
                else:
                    launch_receipt = _launch_for_device_with_receipt(controller, device)
            except _LaunchCancelled:
                # controller._cancelled() has already finished the run bar's
                # starting state and logged the cancellation.
                logger.info('official launcher start cancelled by user')
                return False
            except QuickLaunchError as e:
                logger.error(f'official launcher failed: {e}')
                communicate.starting_emulator.emit(True, str(e), 0)
                return False
            except Exception as e:
                logger.error(f'official launcher unexpected error: {e}', e)
                communicate.starting_emulator.emit(True, f'启动游戏失败：{e}', 0)
                return False
            missing = [name for name in _POST_LAUNCH_CONTROLLER_METHODS
                       if not callable(getattr(controller, name, None))]
            if missing:
                message = (f'当前 ok-script 版本不兼容：StartController 缺少 {", ".join(missing)}，'
                           '无法确认游戏已启动，已停止本次启动流程。')
                logger.error(message)
                communicate.starting_emulator.emit(True, message, 0)
                return False
            launch_pid = None
            if not controller._wait_until_started_window_stable():
                return False
            if launch_receipt is not None and launch_receipt.clicked:
                from src.hot_update import HotUpdateCancelled

                with _cancellation_scope(controller):
                    try:
                        executor = getattr(og, 'executor', None)
                        recovery = startup_recovery.run_startup_hot_update(
                            executor, device, ops=_startup_recovery_ops(executor, device))
                    except HotUpdateCancelled:
                        logger.info('official launcher start cancelled while recovering hot update')
                        return False
                    except Exception as e:
                        logger.error(f'startup hot update recovery failed: {e}', e)
                        communicate.starting_emulator.emit(True, f'启动游戏失败：热更新恢复失败：{e}', 0)
                        return False
                if recovery.recovered:
                    if not recovery.new_pid:
                        message = '热更新恢复后无法确认新游戏进程，已停止本次启动流程。'
                        logger.error(message)
                        communicate.starting_emulator.emit(True, message, 0)
                        return False
                    if not controller._wait_until_started_window_stable():
                        return False
                    if not controller._wait_until_device_ready():
                        return False
                    launch_pid = recovery.new_pid
                elif not controller._wait_until_device_ready():
                    return False
                else:
                    if len(launch_receipt.new_pids) == 1:
                        launch_pid = launch_receipt.new_pids[0]
            elif not controller._wait_until_device_ready():
                return False
            controller.resize_to_requested_size()
            if launch_pid is not None:
                from src.game_process_lease import remember_game_lease
                lease = remember_game_lease(launch_pid)
                if lease is None:
                    logger.warning(f'could not remember the launched game process lease for pid {launch_pid}')
            # The game may stop at the login screen ("CLICK TO START"). Handle
            # it here, while the start sequence is still waiting and before a
            # onetime task is enabled and starves the Auto Login trigger.
            if _handle_launch_login(controller, getattr(og, 'executor', None), wait_for_appear=True):
                return False
            communicate.starting_emulator.emit(True, None, 0)
            return True

    def start_device_serialized(initial_refresh_done=False):
        if not _start_mutex.acquire(blocking=False):
            message = '已有游戏启动流程正在进行，已拒绝并发重复启动。'
            logger.warning(message)
            communicate.starting_emulator.emit(True, message, 0)
            return False
        try:
            return start_device(initial_refresh_done=initial_refresh_done)
        finally:
            _start_mutex.release()

    controller.start_device = start_device_serialized
    return start_device_serialized
