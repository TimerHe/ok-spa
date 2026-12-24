"""User-remappable keyboard shortcuts for built-in automation.

The game actions used by the training flow, activity navigation and story
skipping used to be hard-coded at each call site.  This module keeps one
validated action -> key table in ``configs/keybindings.json``.  Defaults are
exactly the keys the tasks sent before, so an untouched installation behaves
the same; only the act of saving a new mapping changes what is sent.

Keys are resolved when an input is sent.  That makes a saved change effective
for the next key press without restarting the app.  Mouse actions and typing
(verification codes, for example) are intentionally outside this table.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import logging
from pathlib import Path
from typing import Mapping

from src.config_guard import atomic_write_json, backup_corrupt_json

logger = logging.getLogger(__name__)

VERSION = 1
FILENAME = "keybindings.json"


@dataclass(frozen=True)
class KeyAction:
    id: str
    default: str
    zh: str
    en: str
    description_zh: str
    description_en: str


ACTIONS: tuple[KeyAction, ...] = (
    KeyAction(
        "interact", "f", "交互", "Interact",
        "对话、拾取以及进入活动或咖啡工坊时使用的交互键。",
        "Interact key for dialogue, prompts and entering activities or the coffee shop.",
    ),
    KeyAction(
        "training_panel", "f2", "打开历练", "Open training",
        "从大世界打开历练入口的按键。",
        "Opens the training panel from the open world.",
    ),
    KeyAction(
        "activity", "f1", "打开活动", "Open activity",
        "从大世界打开城中大事活动页的按键；主菜单中仍点击“城中大事”。",
        "Opens the 城中大事 activity page from the open world; the main menu still uses the 城中大事 button.",
    ),
    KeyAction(
        "back", "esc", "返回", "Back",
        "关闭面板或返回上一层的按键，也用于日常领奖和地产离开。",
        "Closes a panel or goes back; also used when leaving daily rewards and the estate.",
    ),
    KeyAction(
        "walk", "w", "前进", "Walk",
        "走向交互点时长按的前进键。",
        "Held to walk toward an interaction point.",
    ),
    KeyAction(
        "dodge", "shift", "闪避（历练战斗）", "Dodge (training combat)",
        "内置历练战斗响应闪避提示时使用；自动闪避触发任务仍使用它自己的 Dodge Key。",
        "Used by the built-in training combat for dodge prompts; the Auto Dodge trigger keeps its own Dodge Key setting.",
    ),
    KeyAction(
        "ultimate", "q", "终结技", "Ultimate",
        "内置历练战斗中释放终结技的按键。",
        "Ultimate key used by the built-in training combat.",
    ),
    KeyAction(
        "skill", "e", "技能", "Skill",
        "内置历练战斗中释放技能的按键。",
        "Skill key used by the built-in training combat.",
    ),
    KeyAction(
        "advance_story", "Space", "推进剧情", "Advance story",
        "自动跳过剧情时用于推进对话的按键。",
        "Advances dialogue when auto-skipping story.",
    ),
)

ACTIONS_BY_ID = {action.id: action for action in ACTIONS}
DEFAULT_BINDINGS = {action.id: action.default for action in ACTIONS}

# ok-script uses F9 for its own Start/Stop hotkey.  Binding an automation key
# to it would make an in-game press toggle the whole task unexpectedly.
RESERVED_KEYS = frozenset({"f9"})

_NAMED_KEYS = frozenset({
    "space", "esc", "tab", "enter", "backspace", "delete", "insert",
    "home", "end", "page_up", "page_down", "up", "down", "left", "right",
    "shift", "ctrl", "alt",
    *{f"f{number}" for number in range(1, 13)},
})
# Ordered choices for the settings page.  F9 is deliberately absent because
# it belongs to ok-script; validation rejects it even if typed into the file.
KEY_CHOICES = tuple(
    [chr(code) for code in range(ord("a"), ord("z") + 1)]
    + [str(number) for number in range(10)]
    + [
        "space", "esc", "tab", "enter", "backspace", "delete", "insert",
        "home", "end", "page_up", "page_down", "up", "down", "left", "right",
        "shift", "ctrl", "alt",
    ]
    + [f"f{number}" for number in range(1, 13) if f"f{number}" not in RESERVED_KEYS]
)


class KeybindingError(ValueError):
    """A key map is malformed, unsupported or conflicts with another binding."""


@dataclass(frozen=True)
class KeybindingState:
    bindings: dict[str, str]
    warning: str | None = None


def normalize_key(value) -> str:
    """Return the stored spelling of a supported single key, or raise."""
    if not isinstance(value, str):
        raise KeybindingError(f"按键必须是文本，收到 {type(value).__name__}")
    key = value.strip()
    folded = key.casefold()
    if not folded:
        raise KeybindingError("按键不能为空")
    if folded in RESERVED_KEYS:
        raise KeybindingError(f"按键 {key} 被 ok-script 的启动/停止热键占用，请换一个")
    if len(folded) == 1 and folded.isascii() and folded.isalnum():
        return folded
    if folded in _NAMED_KEYS:
        return folded
    raise KeybindingError(f"不支持的按键：{key}（可用字母、数字、方向键、Space、Esc、F1–F12 等）")


def validate_bindings(values: Mapping[str, str] | None) -> dict[str, str]:
    """Validate a (possibly partial) action map and return all actions.

    Missing actions keep their defaults, so an older or hand-edited file that
    only mentions one action remains usable.  Unknown action names are rejected
    rather than silently dropped: a typo while saving should not look saved.
    """
    if values is None:
        values = {}
    if not isinstance(values, Mapping):
        raise KeybindingError("键位配置必须是“动作 → 按键”的映射")
    unknown = [str(action) for action in values if action not in ACTIONS_BY_ID]
    if unknown:
        raise KeybindingError(f"未知的键位动作：{unknown[0]}")
    resolved: dict[str, str] = {}
    owners: dict[str, str] = {}
    for action in ACTIONS:
        raw = values[action.id] if action.id in values else action.default
        key = normalize_key(raw)
        folded = key.casefold()
        owner = owners.get(folded)
        if owner is not None:
            raise KeybindingError(
                f"按键 {key} 同时分配给了「{ACTIONS_BY_ID[owner].zh}」和「{action.zh}」"
            )
        owners[folded] = action.id
        resolved[action.id] = key
    return resolved


def default_store_path() -> Path:
    """Key bindings live beside the app's other runtime configs, not a task config."""
    folder = ""
    try:
        from ok import og

        config = getattr(getattr(og, "app", None), "config", None)
        if isinstance(config, dict):
            folder = str(config.get("config_folder") or "")
    except Exception:
        folder = ""
    if not folder:
        try:
            from ok.util.config import Config

            folder = str(getattr(Config, "config_folder", "") or "")
        except Exception:
            folder = ""
    return Path(folder or "configs") / FILENAME


class KeybindingStore:
    """Crash-safe JSON persistence for the action map."""

    def __init__(self, path=None):
        self.path = Path(path) if path is not None else default_store_path()

    def load(self) -> KeybindingState:
        """Read the mapping; never raise for a missing, corrupt or invalid file.

        A corrupt JSON file is copied aside before falling back to defaults so
        a later save cannot erase the user's original file without a trace.
        Invalid values are left untouched until the user explicitly saves.
        """
        defaults = dict(DEFAULT_BINDINGS)
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return KeybindingState(defaults)
        except (json.JSONDecodeError, UnicodeDecodeError):
            backup_corrupt_json(self.path)
            logger.warning("unreadable keybindings file %s; using defaults", self.path)
            return KeybindingState(defaults, "corrupt")
        except OSError as error:
            logger.warning("could not read keybindings file %s: %s", self.path, error)
            return KeybindingState(defaults, "unreadable")
        if not isinstance(raw, dict) or not isinstance(raw.get("bindings"), dict):
            logger.warning("invalid keybindings structure in %s; using defaults", self.path)
            return KeybindingState(defaults, "invalid")
        if raw.get("version", VERSION) != VERSION:
            logger.warning("unsupported keybindings version in %s; using defaults", self.path)
            return KeybindingState(defaults, "invalid")
        stored = raw["bindings"]
        known = {action.id: stored[action.id] for action in ACTIONS if action.id in stored}
        try:
            return KeybindingState(validate_bindings(known))
        except KeybindingError as error:
            logger.warning("invalid keybindings in %s (%s); using defaults", self.path, error)
            return KeybindingState(defaults, "invalid")

    def save(self, values: Mapping[str, str]) -> dict[str, str]:
        """Validate and atomically persist a full mapping; return what was written."""
        resolved = validate_bindings(values)
        payload = {"version": VERSION, "bindings": resolved}
        atomic_write_json(self.path, payload)
        return resolved


_ACTIVE: dict[str, str] | None = None


def active_bindings() -> dict[str, str]:
    """Return the process-wide mapping, loading the file at first use."""
    global _ACTIVE
    if _ACTIVE is None:
        try:
            state = KeybindingStore().load()
            _ACTIVE = dict(state.bindings)
        except Exception:
            logger.exception("could not load keybindings; using defaults")
            _ACTIVE = dict(DEFAULT_BINDINGS)
    return _ACTIVE


def key_for(action: str) -> str:
    """Resolve the key currently assigned to ``action``."""
    if action not in ACTIONS_BY_ID:
        raise KeyError(f"unknown keybinding action: {action}")
    return active_bindings().get(action, DEFAULT_BINDINGS[action])


def set_active_bindings(values: Mapping[str, str] | None) -> dict[str, str] | None:
    """Install an in-process mapping (used after a save and by isolated tests)."""
    global _ACTIVE
    if values is None:
        _ACTIVE = None
        return None
    _ACTIVE = validate_bindings(values)
    return dict(_ACTIVE)


__all__ = [
    "ACTIONS",
    "ACTIONS_BY_ID",
    "DEFAULT_BINDINGS",
    "KEY_CHOICES",
    "KeyAction",
    "KeybindingError",
    "KeybindingState",
    "KeybindingStore",
    "RESERVED_KEYS",
    "VERSION",
    "active_bindings",
    "default_store_path",
    "key_for",
    "normalize_key",
    "set_active_bindings",
    "validate_bindings",
]
