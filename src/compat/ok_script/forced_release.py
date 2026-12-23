"""Release-only escape hatch for held inputs after the game loses focus.

ok-script 3.0.31 gates every normal release behind ``interaction.clickable()``:

* ``PynputInteraction.send_key_up`` / ``mouse_up``
  (``ok/device/interaction_methods/pynput.py``);
* ``PyDirectInteraction.send_key_up`` / ``mouse_up``
  (``ok/device/interaction_methods/pydirect.py``).

When the game window loses the foreground while AutoBattle, Coffee Workshop or
the simplified-combat hold is still holding a button or key, those public
methods refuse to send the matching release and the physical input stays down.
Focus pause, task stop, MCP takeover and error cleanup therefore need a
release-only path that skips the foreground gate.  ok-script 3.0.31 exposes no
public API for that; the upstream request and its removal condition are in
``reports/issue_drafts/upstream/u1-forced-release-held-inputs.md``.  This
module is the single explicit adapter for the interactions the project uses
(Pynput, PyDirect, ChildSession and the project's own CursorSyncBackground).
For CursorSyncBackground the release goes through its ownership-aware
``mouse_up`` / ``send_key_up``: it only lifts a control that backend really
holds and keeps ownership when the release could not be delivered.

Safety contract (covered by ``tests/TestFocusPause.py``):

* release only: it never sends a key-down or mouse-down, never moves the
  pointer and never changes focus;
* it releases only a control the caller tracked as pressed through this very
  interaction (state lives in ``src.held_inputs``); this module is stateless;
* it accepts only interactions that are ``isinstance`` of the real ok-script
  3.0.31 backend classes, and fails closed (returns ``False``) when a required
  framework attribute is missing;
* the contract test pins ``ok-script==3.0.31`` and the private names used
  below.  Remove this adapter and call the public API once ok-script ships the
  upstream request.
"""

from __future__ import annotations

from ok import Logger

logger = Logger.get_logger(__name__)

PINNED_OK_SCRIPT_VERSION = "3.0.31"
_HELD_KINDS = ("mouse", "key")


def _release_pynput(interaction, name):
    """Release the very Button/Key object the framework's press used."""
    key_controller = getattr(interaction, "_key_controller", None)
    if not callable(key_controller):
        logger.warning("Pynput interaction has no _key_controller; cannot release")
        return False
    controller, parsed = key_controller(name)
    controller.release(parsed)
    return True


def _release_pydirect(interaction, kind, name):
    """Mirror PyDirectInteraction's own release primitives without its gate."""
    from ok.device.interaction_methods import pydirect as backend
    from ok.device.interaction_methods.keys import (
        MOUSEEVENTF_XUP,
        get_mouse_button,
        is_mouse_button,
        normalize_pydirect_key,
    )

    direct_input = getattr(backend, "pydirectinput", None)
    user32 = getattr(backend, "user32", None)
    if direct_input is None or user32 is None:
        logger.warning("PyDirect backend is missing its release primitives; cannot release")
        return False
    if kind == "mouse":
        direct_input.mouseUp(button=interaction.get_mouse_button(name))
        return True
    if is_mouse_button(name):
        user32.mouse_event(MOUSEEVENTF_XUP, 0, 0, get_mouse_button(name), 0)
        return True
    direct_input.keyUp(normalize_pydirect_key(name))
    return True


def _release_child_session(interaction, kind, name):
    """Ask the agent inside the child session to release its own input."""
    if kind == "mouse":
        interaction.mouse_up(key=name)
    else:
        interaction.send_key_up(name)
    return True


def _release_cursor_sync(interaction, kind, name, owner=None):
    """Release through CursorSyncBackground's own ownership-aware entry point."""
    if kind == "mouse":
        return bool(interaction.mouse_up(key=name))
    posted = bool(interaction.send_key_up(name))
    # 真实前台导航按键由 pynput Controller 直接按下，不在 CursorSync 的
    # 窗口消息键集合里；交给导航模块的只释放入口（同样不检查前台）。
    # 经由门面转交导航模块：navigation 依赖 src.held_inputs，而 held_inputs
    # 又回调本模块；直接导入会在依赖图里绕开门面形成环。
    from src.compat.ok_script import release_navigation_key

    navigation = bool(release_navigation_key(name, owner=owner))
    return posted or navigation


def force_release_input(interaction, kind, name, owner=None):
    """Send one release for a held input, bypassing ok-script's focus gate.

    ``kind`` is ``"mouse"`` or ``"key"`` and ``name`` is the same control name
    tracked by ``src.held_inputs``.  Returns ``True`` when the release was
    sent, ``False`` when the interaction is unsupported, the backend lacks
    the primitive, or ``owner`` does not own the tracked input.  ``owner`` is
    the executor (or task) the unified cleanup is acting for; navigation keys
    pressed by a real keyboard are only released when it is their owner.
    Errors raised by the backend propagate so the caller can log them and
    keep releasing the remaining controls.
    """
    from src.compat.ok_script.interactions import (
        is_child_session_interaction,
        is_cursor_sync_interaction,
        is_pydirect_interaction,
        is_pynput_interaction,
    )

    if interaction is None or kind not in _HELD_KINDS:
        return False
    if is_pynput_interaction(interaction):
        return _release_pynput(interaction, name)
    if is_pydirect_interaction(interaction):
        return _release_pydirect(interaction, kind, name)
    if is_child_session_interaction(interaction):
        return _release_child_session(interaction, kind, name)
    if is_cursor_sync_interaction(interaction):
        return _release_cursor_sync(interaction, kind, name, owner)
    return False
