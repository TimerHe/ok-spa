"""Fail-closed input checks for ok-script's child-session agent.

ok-script forwards every interaction to a separate agent process running in the
game's Windows session.  The stock agent only tries to bring the game window to
the front; a vanished window, an overlay with focus, or the real user pressing a
key can still make the next click/keypress land somewhere unintended.

This adapter installs a small guard on both sides:

* the host launches the generated ``cache/child_session_agent.py`` wrapper
  instead of the stock agent script, including elevated relaunches, restarts
  and the sign-in shortcut;
* the wrapper patches ``Agent.handle`` so each non-release input first reads a
  snapshot of the game window, foreground owner, agent-held controls and
  currently pressed virtual keys.  If anything is unexpected the command is
  refused with ``not sent: ...`` before pynput is called;
* ``ChildSessionInteraction._call`` re-raises those refusals instead of
  swallowing them like ordinary agent errors, so a task cannot continue as if
  a click had happened.

``mouse_up`` and ``key_up`` are always forwarded so held inputs can still be
released after focus loss or a manual stop.  The probe is best effort (a user
can press a key immediately after the snapshot); it is a safety guard, not a
security boundary or an anti-cheat feature.
"""

from __future__ import annotations

import os
import sys
import threading
from dataclasses import dataclass
from typing import Any, Iterable, Mapping

from ok import Logger

logger = Logger.get_logger(__name__)

# Commands that can produce a new click/key press.  mouse_up/key_up are kept
# separate: releasing an input is always allowed, even when focus is gone.
INPUT_COMMANDS = frozenset({
    "click",
    "mouse_down",
    "move",
    "move_relative",
    "scroll",
    "swipe",
    "key_down",
    "send_key",
    "input_text",
})
RELEASE_COMMANDS = frozenset({"mouse_up", "key_up"})
ALL_INPUT_COMMANDS = INPUT_COMMANDS | RELEASE_COMMANDS

# Keys that ok-script accepts as mouse buttons in ``mouse_down``/``mouse_up``
# and as XButtons in ``key_down``/``key_up``.
_MOUSE_BUTTON_VKS = {
    "left": 1,
    "right": 2,
    "middle": 4,
    "mouse4": 5,
    "xbutton1": 5,
    "mouse5": 6,
    "xbutton2": 6,
}
_MOUSE_VK_NAMES = {
    1: "mouse_left",
    2: "mouse_right",
    4: "mouse_middle",
    5: "mouse4",
    6: "mouse5",
}
_MODIFIER_FAMILIES = (
    frozenset({0x10, 0xA0, 0xA1}),  # Shift / LShift / RShift
    frozenset({0x11, 0xA2, 0xA3}),  # Ctrl / LCtrl / RCtrl
    frozenset({0x12, 0xA4, 0xA5}),  # Alt / LAlt / RAlt
)
_KEY_ALIASES = {
    "shift": 0xA0,
    "shift_l": 0xA0,
    "lshift": 0xA0,
    "shift_r": 0xA1,
    "rshift": 0xA1,
    "ctrl": 0xA2,
    "ctrl_l": 0xA2,
    "lctrl": 0xA2,
    "lcontrol": 0xA2,
    "ctrl_r": 0xA3,
    "rctrl": 0xA3,
    "rcontrol": 0xA3,
    "alt": 0xA4,
    "alt_l": 0xA4,
    "lalt": 0xA4,
    "alt_r": 0xA5,
    "ralt": 0xA5,
    "cmd": 0x5B,
    "cmd_l": 0x5B,
    "cmd_r": 0x5C,
    "command": 0x5B,
    "meta": 0x5B,
    "windows": 0x5B,
    "win": 0x5B,
    "enter": 0x0D,
    "return": 0x0D,
    "space": 0x20,
    "esc": 0x1B,
    "escape": 0x1B,
    "tab": 0x09,
    "backspace": 0x08,
    "delete": 0x2E,
    "del": 0x2E,
    "insert": 0x2D,
    "home": 0x24,
    "end": 0x23,
    "page_up": 0x21,
    "pageup": 0x21,
    "page_down": 0x22,
    "pagedown": 0x22,
    "caps_lock": 0x14,
    "capslock": 0x14,
    "num_lock": 0x90,
    "numlock": 0x90,
    "scroll_lock": 0x91,
    "scrolllock": 0x91,
    "print_screen": 0x2C,
    "printscreen": 0x2C,
    "pause": 0x13,
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
}
_VK_LABELS = dict(_MOUSE_VK_NAMES)
_VK_LABELS.update({vk: name for name, vk in _KEY_ALIASES.items()})
for _i in range(1, 25):
    _VK_LABELS.setdefault(0x6F + _i, f"f{_i}")
for _c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
    _VK_LABELS.setdefault(ord(_c), _c.lower())
for _c in "0123456789":
    _VK_LABELS.setdefault(ord(_c), _c)


@dataclass(frozen=True)
class SafetyDecision:
    """The result of checking one agent input command."""

    allowed: bool
    code: str = ""
    detail: str = ""

    @property
    def message(self) -> str:
        if self.code and self.detail:
            return f"{self.code}: {self.detail}"
        return self.code or self.detail


_ALLOW = SafetyDecision(True)


def _deny(code: str, detail: str) -> SafetyDecision:
    return SafetyDecision(False, code, detail)


def normalize_key_name(key: Any) -> str:
    """Return the lower-case ok-script/pynput name of a key."""
    text = str(key).strip()
    if "." in text:
        prefix, _, rest = text.rpartition(".")
        if prefix.lower() in {"key", "button"} and rest:
            text = rest
    return text.lower()


def mouse_button_vk(key: Any) -> int | None:
    return _MOUSE_BUTTON_VKS.get(normalize_key_name(key))


def keyboard_vk(key: Any) -> int | None:
    """Resolve a keyboard key name or character to a Windows virtual key."""
    if isinstance(key, int) and not isinstance(key, bool):
        return key if 0 < key < 256 else None
    name = normalize_key_name(key)
    if not name:
        return None
    if name in _MOUSE_BUTTON_VKS and name in {"mouse4", "mouse5", "xbutton1", "xbutton2"}:
        return _MOUSE_BUTTON_VKS[name]
    if name in _KEY_ALIASES:
        return _KEY_ALIASES[name]
    if len(name) == 1:
        char = name
        try:
            import win32api

            result = win32api.VkKeyScan(char)
            if result != -1:
                # High byte contains the required modifier shift state.
                return result & 0xFF
        except Exception:
            pass
        if "a" <= char <= "z":
            return ord(char.upper())
        if "0" <= char <= "9":
            return ord(char)
        if char == " ":
            return 0x20
        return None
    try:
        from pynput.keyboard import Key

        member = getattr(Key, name, None)
        value = getattr(member, "value", None)
        vk = getattr(value, "vk", None)
        if isinstance(vk, int) and 0 < vk < 256:
            return vk
    except Exception:
        pass
    return None


def control_vk(command: str, key: Any) -> int | None:
    """Resolve the VK that a key_down/key_up or mouse_down/mouse_up holds."""
    if command in {"mouse_down", "mouse_up"}:
        return mouse_button_vk(key)
    return keyboard_vk(key)


def control_label(vk: int) -> str:
    return _VK_LABELS.get(vk, f"vk_{vk:02x}")


def modifier_family(vk: int) -> frozenset[int]:
    for family in _MODIFIER_FAMILIES:
        if vk in family:
            return family
    return frozenset({vk})


def held_family(held_vks: Iterable[int]) -> set[int]:
    ignored: set[int] = set()
    for vk in held_vks:
        ignored.update(modifier_family(vk))
    return ignored


def user_controls(pressed_vks: Iterable[int], held_vks: Iterable[int]) -> list[int]:
    """Pressed VKs that were not produced by the agent itself."""
    ignored = held_family(held_vks)
    return sorted({vk for vk in pressed_vks if 0 < vk < 256 and vk not in ignored})


class SafetyState:
    """Tracks the controls the agent is holding and builds fail-closed probes."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._held: set[int] = set()

    def held_vks(self) -> frozenset[int]:
        with self._lock:
            return frozenset(self._held)

    def clear(self) -> None:
        with self._lock:
            self._held.clear()

    def observe(self, command: str, request: Mapping[str, Any], succeeded: bool) -> None:
        """Update held inputs after a successful command.

        Failures leave the state untouched: the stock input methods only
        report errors before pressing a key, while mouse_up/key_up always
        report success and are safe to forget.
        """
        if not succeeded:
            return
        if command not in {"key_down", "key_up", "mouse_down", "mouse_up"}:
            return
        vk = control_vk(command, request.get("key", "left" if command.startswith("mouse") else ""))
        if vk is None:
            return
        with self._lock:
            if command.endswith("_down"):
                self._held.add(vk)
            else:
                self._held.discard(vk)
                # Releasing a generic modifier must also clear a specific one
                # and vice versa (pynput may report either virtual key).
                if vk in {0x10, 0xA0, 0xA1, 0x11, 0xA2, 0xA3, 0x12, 0xA4, 0xA5}:
                    self._held.difference_update(modifier_family(vk))


def decide_input(
    command: str,
    snapshot: Mapping[str, Any],
    held_vks: Iterable[int] = (),
) -> SafetyDecision:
    """Decide whether one input command may be sent for a probe snapshot."""
    if command in RELEASE_COMMANDS or command not in INPUT_COMMANDS:
        return _ALLOW
    window = snapshot.get("window")
    if not isinstance(window, Mapping):
        return _deny("window_missing", "the child-session agent has no game window")
    if not window.get("hwnd"):
        return _deny("window_missing", "the game window is not present in the child session")
    agent_session = snapshot.get("agent_session")
    window_session = window.get("session")
    if agent_session is not None and window_session is not None and agent_session != window_session:
        return _deny("session_mismatch", "the game window is not in the agent's session")
    if window.get("is_paused"):
        return _deny("window_paused", "the game window is suspended or frozen")
    if not window.get("visible"):
        return _deny("window_hidden", "the game window is not visible")
    if window.get("minimized"):
        return _deny("window_minimized", "the game window is minimized")
    if int(window.get("width") or 0) <= 0 or int(window.get("height") or 0) <= 0:
        return _deny("window_empty", "the game client area is empty")
    if not snapshot.get("foreground_is_game"):
        foreground = snapshot.get("foreground") or {}
        title = foreground.get("title") or "another window"
        return _deny("not_foreground", f"the game does not own the foreground (now: {title})")
    pressed = [vk for vk in snapshot.get("user_controls") or () if vk not in held_family(held_vks)]
    if pressed:
        names = ", ".join(control_label(int(vk)) for vk in pressed[:5])
        if len(pressed) > 5:
            names += ", ..."
        return _deny("user_control", f"the user is pressing {names}")
    return _ALLOW


# --- Agent-side probe (Windows) -------------------------------------------------


def _process_session(pid: int) -> int | None:
    try:
        from ok.child_session import win_api

        return int(win_api.process_session_id(pid))
    except Exception:
        return None


def _current_session() -> int | None:
    try:
        from ok.child_session import win_api

        return int(win_api.current_session_id())
    except Exception:
        return None


def _is_elevated() -> bool:
    try:
        from ok.child_session import win_api

        return bool(win_api.is_elevated())
    except Exception:
        return False


def pressed_virtual_keys() -> list[int]:
    """Currently down virtual keys (keyboard and mouse buttons)."""
    try:
        import ctypes

        user32 = ctypes.windll.user32
        get_state = user32.GetAsyncKeyState
        get_state.argtypes = [ctypes.c_int]
        get_state.restype = ctypes.c_short
        result = []
        for vk in range(1, 255):
            state = int(get_state(vk)) & 0xFFFF
            if state & 0x8000:
                result.append(vk)
        return result
    except Exception:
        return []


def read_probe(window: Any, state: SafetyState | None = None) -> dict[str, Any]:
    """Read a best-effort, read-only snapshot used before each input."""
    snapshot: dict[str, Any] = {
        "agent_pid": os.getpid(),
        "agent_session": _current_session(),
        "agent_elevated": _is_elevated(),
        "held": [],
        "user_controls": [],
    }
    hwnd = 0
    try:
        hwnd = int(getattr(window, "hwnd", 0) or 0)
    except Exception:
        hwnd = 0
    info: dict[str, Any] = {"hwnd": hwnd, "visible": False, "minimized": False, "width": 0, "height": 0}
    try:
        import win32gui
        import win32process

        if hwnd and win32gui.IsWindow(hwnd):
            info["visible"] = bool(win32gui.IsWindowVisible(hwnd))
            info["minimized"] = bool(win32gui.IsIconic(hwnd))
            left, top, right, bottom = win32gui.GetClientRect(hwnd)
            info["width"] = max(0, int(right - left))
            info["height"] = max(0, int(bottom - top))
            info["title"] = win32gui.GetWindowText(hwnd)
            info["class"] = win32gui.GetClassName(hwnd)
            _thread, pid = win32process.GetWindowThreadProcessId(hwnd)
            info["pid"] = int(pid)
            info["session"] = _process_session(int(pid))
    except Exception as exc:
        info["error"] = str(exc)

    foreground: dict[str, Any] = {"hwnd": 0, "is_game": False}
    try:
        import win32gui

        fg = int(win32gui.GetForegroundWindow() or 0)
        root = int(win32gui.GetAncestor(fg, 2) or 0) if fg else 0
        if fg:
            foreground["title"] = win32gui.GetWindowText(fg)
            foreground["class"] = win32gui.GetClassName(fg)
        foreground["hwnd"] = root
        wins = set()
        try:
            wins = {int(w) for w in window.game_windows()}
        except Exception:
            pass
        # Match AgentInput's definition of game UI: the main window, a
        # registered overlay, or a dialog owned by the same nonzero PID.
        # Never infer ownership from two failed PID lookups.
        owned = fg == hwnd or fg in wins or root in wins
        if fg and not owned and info.get("pid"):
            _, owner_pid = win32process.GetWindowThreadProcessId(fg)
            owned = int(owner_pid) == info["pid"]
        foreground["is_game"] = bool(hwnd and fg and owned)
    except Exception as exc:
        foreground["error"] = str(exc)
    snapshot["window"] = info
    snapshot["foreground"] = foreground
    snapshot["foreground_is_game"] = bool(foreground.get("is_game"))

    held = state.held_vks() if state is not None else frozenset()
    pressed = pressed_virtual_keys()
    snapshot["held"] = [control_label(vk) for vk in sorted(held)]
    snapshot["user_controls"] = user_controls(pressed, held)
    return snapshot


# --- Installation ---------------------------------------------------------------

_WRAPPER_SOURCE = '''"""Generated by ok-spa: guarded ok-script child-session agent entrypoint."""
import ctypes
import os
import sys

# The agent reads window sizes through Win32 APIs.  Without DPI awareness a
# scaled desktop returns virtualized client rects (e.g. 1920x1080 -> 1536x864
# at 125%), which crop the physical WGC frame to the wrong resolution.  Set
# the same awareness the main app gets from ok-script before any window
# metrics are read.
if os.name == "nt":
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from src.child_session_safety import install_agent_safety

install_agent_safety(__file__)

from ok.child_session.agent import main

if __name__ == "__main__":
    sys.exit(main())
'''

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_AGENT_LOCK = threading.Lock()


def wrapper_path(project_root: str | None = None) -> str:
    root = os.path.abspath(project_root) if project_root else _PROJECT_ROOT
    return os.path.join(root, "cache", "child_session_agent.py")


def write_agent_wrapper(project_root: str | None = None) -> str:
    """Create the generated agent entrypoint (idempotent, atomic replace)."""
    path = wrapper_path(project_root)
    folder = os.path.dirname(path)
    os.makedirs(folder, exist_ok=True)
    try:
        with open(path, "r", encoding="utf-8") as handle:
            existing = handle.read()
    except OSError:
        existing = None
    if existing != _WRAPPER_SOURCE:
        temporary = f"{path}.{os.getpid()}.tmp"
        with open(temporary, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(_WRAPPER_SOURCE)
        os.replace(temporary, path)
    return path


def _patch_host_script(host: Any, path: str) -> None:
    if getattr(host.agent_script, "_ok_spa_safety", False):
        return

    def agent_script() -> str:
        return path

    agent_script._ok_spa_safety = True  # type: ignore[attr-defined]
    agent_script._ok_spa_original = host.agent_script  # type: ignore[attr-defined]
    host.agent_script = agent_script


def _patch_agent_server(agent_server: Any, path: str) -> None:
    Agent = agent_server.Agent
    original_handle = Agent.handle
    if not getattr(original_handle, "_ok_spa_safety", False):

        def handle(self, cmd, req):
            state = getattr(self, "_ok_spa_safety_state", None)
            if state is None:
                state = SafetyState()
                self._ok_spa_safety_state = state
            if cmd == "ok_probe":
                return {"ok": True, "probe": read_probe(self.window, state)}, None
            if cmd in INPUT_COMMANDS:
                snapshot = read_probe(self.window, state)
                decision = decide_input(cmd, snapshot, state.held_vks())
                if not decision.allowed:
                    message = f"not sent: {decision.message}"
                    try:
                        self.log(f"{cmd} {message}")
                    except Exception:
                        pass
                    return {"error": message}, None
            reply, payload = original_handle(self, cmd, req)
            succeeded = isinstance(reply, Mapping) and reply.get("ok") is True
            state.observe(cmd, req, succeeded)
            return reply, payload

        handle._ok_spa_safety = True  # type: ignore[attr-defined]
        handle._ok_spa_original = original_handle  # type: ignore[attr-defined]
        Agent.handle = handle

    if not getattr(Agent.restart, "_ok_spa_safety", False):
        import subprocess

        def restart(self):
            flag = " --elevated" if self.elevated else ""
            command = (
                f'cmd.exe /c timeout /t 2 /nobreak >nul & start "" "{sys.executable}" "{path}" '
                f'--project "{self.project_dir}"{flag}'
            )
            subprocess.Popen(command, creationflags=subprocess.CREATE_NO_WINDOW)
            self.log("restarting")
            self.exit_event.set()

        restart._ok_spa_safety = True  # type: ignore[attr-defined]
        restart._ok_spa_original = Agent.restart  # type: ignore[attr-defined]
        Agent.restart = restart

    if not getattr(agent_server._relaunch_elevated, "_ok_spa_safety", False):

        def _relaunch_elevated(project_dir, log) -> bool:
            import ctypes

            params = f'"{path}" --project "{project_dir}" --elevated'
            result = ctypes.windll.shell32.ShellExecuteW(
                None, "runas", sys.executable, params, project_dir, 0
            )
            if result > 32:
                log("relaunched elevated (UAC prompt in the child session)")
                return True
            log(f"elevated relaunch declined or failed ({result}); continuing without admin")
            return False

        _relaunch_elevated._ok_spa_safety = True  # type: ignore[attr-defined]
        _relaunch_elevated._ok_spa_original = agent_server._relaunch_elevated  # type: ignore[attr-defined]
        agent_server._relaunch_elevated = _relaunch_elevated

    if not getattr(agent_server.run, "_ok_spa_safety", False):
        original_run = agent_server.run

        def run(project_dir, elevated_relaunch=False, any_session=False):
            # The sign-in autostart shortcut starts this wrapper without
            # ``--elevated``.  With "Run the agent as admin" enabled the stock
            # agent answers that by ShellExecuteW("runas") inside the child
            # session, which is the Python UAC prompt nobody can answer
            # unattended.  A non-elevated process cannot elevate silently, so
            # let this fallback instance exit instead: the host launches the
            # real agent through the linked elevated token or its SYSTEM task.
            is_child, _reason = agent_server.win_api.in_child_session()
            if (
                (is_child or any_session)
                and not elevated_relaunch
                and not agent_server.win_api.is_elevated()
            ):
                config = (
                    agent_server.protocol.read_json(
                        agent_server.protocol.config_file(project_dir)
                    )
                    or {}
                )
                if config.get("elevate", True):
                    agent_server.AgentLog(project_dir)(
                        f"agent start pid={os.getpid()} "
                        f"session={agent_server.win_api.current_session_id()} "
                        f"child={is_child} elevated=False; elevate is enabled, so the "
                        "sign-in autostart fallback will not relaunch through UAC in "
                        "the child session; waiting for the host to launch the "
                        "elevated agent"
                    )
                    return 0
            return original_run(
                project_dir,
                elevated_relaunch=elevated_relaunch,
                any_session=any_session,
            )

        run._ok_spa_safety = True  # type: ignore[attr-defined]
        run._ok_spa_original = original_run  # type: ignore[attr-defined]
        agent_server.run = run


def install_agent_safety(wrapper_script: str | None = None) -> bool:
    """Patch the stock child-session agent in-process.

    The generated wrapper calls this before ``ok.child_session.agent.main`` so
    helper/elevated invocations also keep launching the wrapped script.
    Returns ``False`` without patching anything when the installed ok-script
    version or the upstream agent contract no longer matches.
    """
    from src.ui_patch_guard import (
        CHILD_SESSION_AGENT_REQUIREMENTS,
        CHILD_SESSION_AGENT_SIGNATURES,
        guard_ui_patch,
    )

    if not guard_ui_patch(
        "child session agent safety",
        CHILD_SESSION_AGENT_REQUIREMENTS,
        CHILD_SESSION_AGENT_SIGNATURES,
    ):
        return False
    with _AGENT_LOCK:
        path = os.path.abspath(wrapper_script or wrapper_path())
        from ok.child_session import agent_server, host

        _patch_host_script(host, path)
        _patch_agent_server(agent_server, path)
        return True


# --- Host-side installation -----------------------------------------------------

CHILD_SESSION_SAFETY_REQUIREMENTS: dict[str, tuple[str, ...]] = {
    "ok.child_session.host": (
        "agent_script",
        "autostart_arguments",
        "install_autostart",
        "shortcut_path",
    ),
    "ok.child_session.agent_server": (
        "Agent",
        "Agent.handle",
        "Agent.restart",
        "_relaunch_elevated",
        "run",
    ),
    "ok.device.interaction_methods.child_session": (
        "ChildSessionInteraction",
        "ChildSessionInteraction._call",
    ),
}


class ChildSessionInputRefused(RuntimeError):
    """The agent's safety probe refused an input; it was not sent."""


def _install_interaction_errors() -> None:
    from ok.child_session.protocol import AgentError
    from ok.device.interaction_methods import child_session as interaction_module

    interaction = interaction_module.ChildSessionInteraction
    original_call = interaction._call
    if getattr(original_call, "_ok_spa_safety", False):
        return

    def _call(self, cmd, **kwargs):
        try:
            return self.client.call(cmd, **kwargs)
        except AgentError as error:
            message = str(error)
            if message.startswith("not sent:"):
                logger.error(f"child session {cmd} refused by safety probe: {message}")
                raise ChildSessionInputRefused(
                    f"child session {cmd} refused by safety probe: {message}"
                ) from error
            # Connection errors keep ok-script's historical non-fatal
            # behaviour; only our explicit probe refusals abort the task.
            logger.error(f"child session {cmd} failed: {error}")
            return None

    _call._ok_spa_safety = True  # type: ignore[attr-defined]
    _call._ok_spa_original = original_call  # type: ignore[attr-defined]
    interaction._call = _call


def install_child_session_safety() -> bool:
    """Host-side installer: route agent launches to the wrapper and never
    silently swallow a refused input."""
    from src.ui_patch_guard import CHILD_SESSION_SAFETY_SIGNATURES, guard_ui_patch

    if not guard_ui_patch(
        "child session input safety",
        CHILD_SESSION_SAFETY_REQUIREMENTS,
        CHILD_SESSION_SAFETY_SIGNATURES,
    ):
        return False
    from ok.child_session import host

    path = write_agent_wrapper()
    _patch_host_script(host, path)
    _install_interaction_errors()
    return True
