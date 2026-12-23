"""Small UI refinements applied before the ok-script window is built.

The upstream task and settings pages always show their Reset buttons, even
when nothing differs from the defaults, and reset immediately without asking.
This module replaces those two widget classes at the integration boundary:

* Reset is only offered when the visible settings actually contain a change.
* Resetting asks for confirmation and names the task or settings section.
* Built-in task icons get a theme-aware color tile in both the task list and
  the selected task's header; unknown custom tasks keep their initial badge.

Only public config keys are compared. Runtime bookkeeping keys (prefixed with
``_``) must not make a pristine form look modified.
"""

from __future__ import annotations

import copy
import importlib
import re
from functools import lru_cache
from typing import Any, Mapping

from src.hover_help import move_description_to_hover
from src.ui_patch_guard import UI_POLISH_REQUIREMENTS, guard_ui_patch

# Artwork key -> (light theme ink, dark theme ink).  The tile background and
# border are derived from the same ink so every pair stays visually related.
_TASK_TONES = {
    "daily": ("#5A45D6", "#B4A7FF"),
    "estate": ("#A56A10", "#F0BE67"),
    "cardgame": ("#B83A66", "#FF8FB3"),
    "coffee": ("#9A5A2B", "#E2A878"),
    "login": ("#2468C9", "#7CB2FF"),
    "story": ("#0D7C8E", "#67D4E2"),
    "clues": ("#7450B8", "#C6ABFF"),
    "battle": ("#B93E38", "#FF9388"),
    "resolve": ("#16765F", "#6ADBB8"),
    "dodge": ("#2D6FA8", "#8BC8FF"),
    "_default": ("#5F5A70", "#C9C4DD"),
}
TASK_ROW_HEIGHT = 68
TASK_TILE_SIZE = 40
TASK_HEADER_TILE_SIZE = 50
# Below this page width the list and the detail card cannot both stay useful.
TASK_SINGLE_PANE_WIDTH = 760
# The shell can afford the expanded sidebar only when there is room left for
# the task panes beside it.
TASK_NAV_COLLAPSE_WIDTH = 1040

# The stock notification page puts every provider in one long card.  Assigning
# display-only group names lets ConfigSection give each provider its own
# heading while keeping the original switches, fields and stored keys intact.
_NOTIFICATION_GROUPS = (
    ("System Tray", ("System Notification",)),
    (
        "Bark",
        (
            "Bark Notification", "Bark Server URL", "Bark Device Key",
            "Bark Group", "Bark Icon", "Bark Sound", "Bark Level",
            "Bark URL", "Bark Archive",
        ),
    ),
    ("Discord", ("Discord Notification", "Discord Webhook")),
    (
        "Telegram",
        ("Telegram Notification", "Telegram Bot Token", "Telegram Chat ID"),
    ),
    (
        "WeCom",
        (
            "Enterprise WeChat Webhook Notification",
            "Enterprise WeChat Webhook URL",
        ),
    ),
    (
        "QQ Bot",
        (
            "QQ Bot API Notification", "QQ Bot API App ID",
            "QQ Bot API Token", "QQ Bot API Channel ID",
        ),
    ),
    (
        "PushPlus",
        ("PushPlus Notification", "PushPlus Token", "PushPlus Topic"),
    ),
    (
        "ntfy",
        ("ntfy Notification", "ntfy Topic URL", "ntfy Access Token"),
    ),
    (
        "SMTP Email",
        (
            "SMTP Notification", "SMTP Host", "SMTP Port", "SMTP Username",
            "SMTP Password", "SMTP Use TLS", "SMTP Default Sender",
            "SMTP Default Recipient",
        ),
    ),
    (
        "Desktop Clients (Unstable)",
        (
            "QQ Desktop Notification (Not Reliable)", "QQ Desktop Nickname",
            "WeChat Desktop Notification (Not Reliable)", "WeChat Desktop Nickname",
        ),
    ),
)


def notification_grouped_option(option):
    """Return a display-only copy of the notification option grouped by provider.

    The copied option gets a new ``config_type`` mapping so the shared option
    definition and its sub-field visibility rules are left untouched.  Unknown
    keys (for example a provider added by a future ok-script release) remain
    ungrouped and are collected under the framework's "Other" heading.
    """
    if getattr(option, "name", None) != "Notification":
        return option
    config_type = getattr(option, "config_type", None)
    if not isinstance(config_type, Mapping):
        return option

    grouped = dict(config_type)
    defaults = getattr(option, "default_config", None) or {}
    changed = False
    for group, keys in _NOTIFICATION_GROUPS:
        for key in keys:
            definition = grouped.get(key)
            if isinstance(definition, Mapping):
                grouped[key] = {**definition, "group": group}
                changed = True
            elif key in defaults:
                # Some stock options (notably System Notification) have no
                # config_type entry because they use the default boolean row.
                grouped[key] = {"group": group}
                changed = True
    if not changed:
        return option

    display_option = copy.copy(option)
    display_option.config_type = grouped
    return display_option


def task_visual_state(task, is_trigger: bool = False) -> str:
    """Return the task state used for the tile's accessible description.

    Status never changes the tile's colors: icons are for recognition, while
    the row's own status pill, switch, and action buttons carry the state.
    A trigger's ``running`` flag is only the brief polling lease used by the
    executor, so it is not a distinct state from the operator's perspective.
    """
    if task is None:
        return "disabled"
    if not bool(getattr(task, "enabled", False)):
        return "disabled"
    if bool(getattr(task, "paused", False)):
        return "paused"
    if is_trigger:
        return "armed"
    if bool(getattr(task, "running", False)):
        return "running"
    return "queued"


def trigger_status_is_transient(status) -> bool:
    """Whether a trigger's status pill adds information beyond the switch.

    Upstream ``task_status`` also describes the ordinary ``Queued`` / disabled
    states. Repeating those on every armed trigger makes the whole row look
    busy. An enabled trigger is always doing its polling job, so ``Running``
    is not news either: the executor sets ``task.running`` for every single
    poll, including polls that immediately find nothing to do. Only an
    exceptional pause or waiting for a one-time task is worth a pill.
    """
    if status is None:
        return False
    _text, tone, tooltip = status
    if tone == "warning":
        return True
    return bool(tone == "accent" and tooltip)


def _visual_state_text(state: str) -> tuple[str, str]:
    return {
        "disabled": ("已停用", "Disabled"),
        "armed": ("已启用，等待触发", "Armed — waiting for trigger"),
        "queued": ("已启用，等待执行", "Enabled — waiting to run"),
        "running": ("运行中", "Running"),
        "paused": ("已暂停", "Paused"),
    }.get(state, ("状态未知", "Status unavailable"))


def visible_config(config: Mapping | None) -> dict[str, Any]:
    """Return the public, user-facing keys of a config mapping."""
    return {key: value for key, value in (config or {}).items() if not str(key).startswith("_")}


def config_has_changes(
    config: Mapping | None,
    defaults: Mapping | None,
    keys: list[str] | tuple[str, ...] | None = None,
) -> bool:
    """Whether ``config`` differs from ``defaults`` for the keys being reset.

    Without ``keys``, extra public keys count as a change too because a full
    reset removes them. With ``keys`` (a grouped settings section), only those
    keys are owned and compared by that section.
    """
    current = visible_config(config)
    default_values = visible_config(defaults)
    # The plan migration stamp is bookkeeping, not a user preference.  It
    # starts at 0 in a fresh task default and becomes 1 once migration runs.
    current.pop("Daily Plan Version", None)
    default_values.pop("Daily Plan Version", None)
    if keys is not None:
        return any(current.get(key) != default_values.get(key) for key in keys)
    return current != default_values


_CREDENTIAL_WORDS = frozenset({
    "token", "tokens", "secret", "secrets", "password", "passwords",
    "passwd", "passphrase", "credential", "credentials", "cookie",
    "cookies", "authorization", "bearer", "webhook", "webhooks", "authcode",
})
_KEY_PREFIXES = frozenset({
    "api", "access", "private", "secret", "device", "app", "client",
    "bot", "license", "signing",
})


def is_credential_setting(key: str, title: str = "") -> bool:
    """Whether a text setting holds a credential that should start masked.

    The config key is the reliable signal across translations.  The visible
    title is also checked so custom tasks using keys such as ``value`` but
    titled "API key" are protected too.
    """
    raw = f"{key or ''} {title or ''}"
    tokens = re.findall(
        r"[a-z0-9]+", re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", raw).casefold()
    )
    for index, token in enumerate(tokens):
        if token not in _CREDENTIAL_WORDS:
            continue
        # "max_tokens" and friends are numeric limits, not credentials.
        if (
            token in ("token", "tokens") and index > 0
            and tokens[index - 1] in ("max", "min", "num", "total")
        ):
            continue
        return True
    return any(
        token in ("key", "keys") and index > 0
        and tokens[index - 1] in _KEY_PREFIXES
        for index, token in enumerate(tokens)
    )


def _tr(zh: str, en: str) -> str:
    """Pick dialog copy that matches the current ok-script UI language."""
    from src.ui_text import tr

    return tr(zh, en)


from src.ui_dialogs import confirm_dialog as _confirm_dialog  # noqa: E402  (keeps the old patch point)


def _tone_key(task) -> str:
    """Map a task to one of the local artwork tones without touching globals."""
    from pathlib import Path

    source = getattr(task, "icon", None)
    if not source or not isinstance(source, (str, Path)):
        return "_default"
    key = Path(source).stem
    return key if key in _TASK_TONES else "_default"


@lru_cache(maxsize=1)
def _task_icon_tile_class():
    from PySide6.QtCore import QPointF, QRectF, QSize, Qt
    from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen
    from PySide6.QtWidgets import QLabel
    from ok.ui.qt.kit.icons import tinted_icon
    from ok.ui.qt.kit.theme import theme
    from ok.ui.qt.tasks.tasks_page import (
        TaskIconTile,
        _app_tr,
        monogram,
        split_leading_symbol,
        task_icon,
    )

    class PolishedTaskIconTile(TaskIconTile):
        """A consistently colored tile that keeps each task easy to recognise."""

        def __init__(self, task, size: int = TASK_TILE_SIZE, parent=None, *, is_trigger=False):
            QLabel.__init__(self, parent)
            self.setObjectName("taskTile")
            self.setFixedSize(size, size)
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            self._task = task
            self._is_trigger = is_trigger
            self._source = None
            self._symbol = ""
            self._tone = "_default"
            theme.changed.connect(self.refresh)
            self.refresh()

        def set_task(self, task, is_trigger: bool = False) -> None:
            self._task = task
            self._is_trigger = is_trigger
            self.refresh()

        def refresh(self) -> None:
            task = self._task
            self._source = task_icon(task, self._is_trigger) if task is not None else None
            self._tone = _tone_key(task)
            self._visual_state = task_visual_state(task, self._is_trigger)
            if task is not None:
                label = _tr(*_visual_state_text(self._visual_state))
                # Manual task identity is already shown inline in both the
                # task list and the detail header; only trigger tiles need a
                # native status tooltip because their state is not obvious.
                self.setToolTip(label if self._is_trigger else "")
                self.setAccessibleName(
                    _tr(f"任务状态：{label}", f"Task status: {label}")
                )
            if task is None:
                self._symbol = ""
            elif self._source is None:
                symbol, name = split_leading_symbol(_app_tr(getattr(task, "name", "") or ""))
                self._symbol = symbol or monogram(name)
            else:
                self._symbol = ""
            self.update()

        def _paint_style(self) -> tuple[QColor, int, int, int, float, float]:
            """Return the tile's ink, fill/border alphas, border width and glyph opacity.

            The palette depends only on the task's artwork and the active
            theme. Enabled, waiting, running, and paused tasks all keep the
            same full-strength identity color; state lives in the row's text
            and controls, not in a muted tile or an overlaid mark.
            """
            dark = theme.is_dark()
            ink = self._ink()
            top, bottom = (62, 28) if dark else (42, 18)
            border = 96 if dark else 74
            return ink, top, bottom, border, 1.0, 1.0

        def _ink(self) -> QColor:
            light, dark = _TASK_TONES.get(self._tone, _TASK_TONES["_default"])
            return QColor(dark if theme.is_dark() else light)

        def paintEvent(self, event) -> None:
            size = min(self.width(), self.height())
            if size <= 0:
                return
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            ink, top_alpha, bottom_alpha, border_alpha, border_width, glyph_opacity = self._paint_style()
            inset = 1.0
            tile = QRectF(inset, inset, size - 2 * inset, size - 2 * inset)
            radius = size * 0.29
            shape = QPainterPath()
            shape.addRoundedRect(tile, radius, radius)

            fill = QLinearGradient(tile.topLeft(), tile.bottomLeft())
            top = QColor(ink)
            top.setAlpha(top_alpha)
            bottom = QColor(ink)
            bottom.setAlpha(bottom_alpha)
            fill.setColorAt(0.0, top)
            fill.setColorAt(1.0, bottom)
            painter.fillPath(shape, fill)

            edge = QColor(ink)
            edge.setAlpha(border_alpha)
            painter.setPen(QPen(edge, border_width))
            painter.drawPath(shape)

            painter.save()
            painter.setOpacity(glyph_opacity)
            if self._source is not None:
                glyph = max(12, round(size * 0.58))
                source = self._source
                if isinstance(source, str):
                    from ok.ui.qt.kit.icons import icon as kit_icon

                    source = kit_icon(source, "text")
                qicon = tinted_icon(source, ink) if self._tone != "_default" else source
                pixmap = qicon.pixmap(QSize(glyph, glyph), self.devicePixelRatioF())
                width = pixmap.width() / pixmap.devicePixelRatio()
                height = pixmap.height() / pixmap.devicePixelRatio()
                painter.drawPixmap(
                    QPointF((size - width) / 2.0, (size - height) / 2.0),
                    pixmap,
                )
            else:
                font = QFont(self.font())
                font.setPixelSize(max(11, round(size * 0.34)))
                font.setWeight(QFont.Weight.DemiBold)
                painter.setFont(font)
                painter.setPen(ink)
                painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self._symbol)
            painter.restore()
            painter.end()

    PolishedTaskIconTile.__name__ = "TaskIconTile"
    PolishedTaskIconTile.__qualname__ = PolishedTaskIconTile.__name__
    return PolishedTaskIconTile, TaskIconTile


@lru_cache(maxsize=1)
def _task_row_class():
    from ok.ui.qt.tasks.tasks_page import TaskRow

    def __init__(self, task, is_trigger: bool, parent=None):
        TaskRow.__init__(self, task, is_trigger, parent)
        self.setFixedHeight(TASK_ROW_HEIGHT)
        layout = self.layout()
        layout.setContentsMargins(12, 0, 12, 0)
        layout.setSpacing(12)
        self.tile.setFixedSize(TASK_TILE_SIZE, TASK_TILE_SIZE)
        self._sync_manual_tooltips()

    def _sync_manual_tooltips(self):
        # Manual rows show their identity and description inline. Do not
        # cover either (or the task icon) with a native hover tip.
        if not self.is_trigger:
            self.name_label.setToolTip("")
            self.description_label.setToolTip("")
            self.tile.setToolTip("")

    def _elide_description(self):
        TaskRow._elide_description(self)
        self._sync_manual_tooltips()

    def refresh(self):
        TaskRow.refresh(self)
        self.tile.refresh()
        self._sync_manual_tooltips()
        if self.is_trigger:
            from ok import og
            from ok.ui.qt.tasks.tasks_page import task_status

            status = task_status(self.task, og.executor)
            show = trigger_status_is_transient(status)
            self.status_pill.setVisible(show)
            if show:
                text, tone, tooltip = status
                self.status_pill.setText(text)
                self.status_pill.set_tone(tone)
                self.status_pill.setToolTip(tooltip)

    # The class is named TaskRow at creation so Qt's meta-object and the
    # upstream QSS selectors still recognize it as the widget they style.
    PolishedTaskRow = type(
        "TaskRow",
        (TaskRow,),
        {
            "__module__": TaskRow.__module__,
            "__init__": __init__,
            "_sync_manual_tooltips": _sync_manual_tooltips,
            "_elide_description": _elide_description,
            "refresh": refresh,
        },
    )
    return PolishedTaskRow, TaskRow


@lru_cache(maxsize=1)
def _tasks_page_class():
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtWidgets import QSizePolicy
    from ok.ui.qt.kit.buttons import Button
    from ok.ui.qt.tasks.tasks_page import LIST_WIDTH, TasksPage

    class PolishedTasksPage(TasksPage):
        """Task page that keeps a list/detail flow usable in narrow windows."""

        def __init__(self, parent=None, title: str = None):
            # refresh_tasks() runs inside TasksPage.__init__ and reaches the
            # overridden select_task(), so the responsive state must exist first.
            self._responsive_ready = False
            self._compact_tasks = False
            self._showing_task_detail = False
            self._syncing_navigation = False
            super().__init__(parent, title)
            self._wide_list_policy = self.list_holder.sizePolicy()
            self._showing_task_detail = False
            self.task_back_button = Button(
                _tr("返回任务列表", "All tasks"),
                "chevron-left",
                "subtle",
                "small",
            )
            self.task_back_button.setParent(self)
            self.task_back_button.setToolTip(
                _tr("返回任务列表", "Back to the task list")
            )
            self.task_back_button.setAccessibleName(
                _tr("返回任务列表", "Back to the task list")
            )
            self.task_back_button.clicked.connect(self._show_task_list)
            top = self.layout().itemAt(0).layout()
            top.insertWidget(0, self.task_back_button, 0, Qt.AlignmentFlag.AlignVCenter)
            self.task_back_button.hide()
            self._responsive_ready = True
            self._sync_task_responsive_layout()
            QTimer.singleShot(0, self, self._sync_task_responsive_layout)

        def _make_row(self, task, is_trigger: bool):
            row = super()._make_row(task, is_trigger)
            # A click is an explicit drill-in; programmatic selection while
            # refreshing or filtering must keep the list as the narrow landing.
            row.picked.disconnect(self.select_task)
            row.picked.connect(self._on_task_row_picked)
            return row

        def _on_task_row_picked(self, task) -> None:
            self._showing_task_detail = True
            self.select_task(task)
            self._sync_task_responsive_layout()

        def _show_task_list(self) -> None:
            self._showing_task_detail = False
            self._sync_task_responsive_layout()

        def select_task(self, task, scroll_to: bool = True) -> None:
            super().select_task(task, scroll_to)
            if task is None:
                self._showing_task_detail = False
            if self._responsive_ready:
                self._sync_task_responsive_layout()

        def resizeEvent(self, event) -> None:
            super().resizeEvent(event)
            if self._responsive_ready:
                self._sync_task_responsive_layout()

        def _sync_navigation_room(self, narrow_shell: bool) -> None:
            """Collapse/restore the sidebar with the window without rewriting taste.

            MainWindow saves ``navigation_expanded`` when NavigationView emits
            compact_changed. Temporarily blocking that signal keeps automatic
            responsive collapse separate from the user's saved preference.
            """
            if self._syncing_navigation:
                return
            window = self.window()
            navigation = getattr(window, "navigation", None)
            ok_config = getattr(window, "ok_config", None)
            if navigation is None or ok_config is None:
                return
            try:
                expanded = bool(ok_config.get("navigation_expanded", True))
                wanted_compact = narrow_shell or not expanded
                if navigation.is_compact() == wanted_compact:
                    return
                self._syncing_navigation = True
                blocked = navigation.blockSignals(True)
                try:
                    navigation.set_compact(wanted_compact, animate=window.isVisible())
                finally:
                    navigation.blockSignals(blocked)
            finally:
                self._syncing_navigation = False

        def _sync_task_responsive_layout(self, *_args) -> None:
            if not self._responsive_ready or not hasattr(self, "task_back_button"):
                return
            window = self.window()
            if window is not self:
                self._sync_navigation_room(window.width() < TASK_NAV_COLLAPSE_WIDTH)
            compact = self.width() < TASK_SINGLE_PANE_WIDTH
            self._compact_tasks = compact
            if compact:
                # The list takes the full pane while browsing; drilling into a
                # row swaps in the detail card and the explicit back action.
                self.list_holder.setSizePolicy(
                    QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
                )
                self.list_holder.setMinimumWidth(0)
                self.list_holder.setMaximumWidth(16777215)
                self.list_holder.setVisible(not self._showing_task_detail)
                self.detail.setVisible(self._showing_task_detail)
                self.task_back_button.setVisible(self._showing_task_detail)
                self.filter_tabs.setVisible(
                    not self._showing_task_detail and len(self.filter_tabs.keys()) > 1
                )
            else:
                self._showing_task_detail = False
                self.list_holder.setSizePolicy(self._wide_list_policy)
                self.list_holder.setMinimumWidth(LIST_WIDTH)
                self.list_holder.setMaximumWidth(LIST_WIDTH)
                self.list_holder.show()
                self.detail.show()
                self.task_back_button.hide()
                self.filter_tabs.setVisible(len(self.filter_tabs.keys()) > 1)
            self.layout().activate()

    PolishedTasksPage.__name__ = "TasksPage"
    PolishedTasksPage.__qualname__ = "TasksPage"
    return PolishedTasksPage, TasksPage


@lru_cache(maxsize=1)
def _task_detail_class():
    from PySide6.QtCore import Qt
    from ok.ui.qt.tasks.tasks_page import TaskDetail

    class PolishedTaskDetail(TaskDetail):
        """Task detail with a quiet, guarded Reset action."""

        def __init__(self, parent=None):
            super().__init__(parent)
            self.task_settings = None
            tile_cls, _ = _task_icon_tile_class()
            self.task_icon_tile = tile_cls(None, TASK_HEADER_TILE_SIZE, self)
            self.task_icon_tile.hide()
            # The header is the first item of the card's vertical layout:
            # [title/description column, action buttons].
            header = self.card.layout().itemAt(0).layout()
            header.insertWidget(0, self.task_icon_tile, 0, Qt.AlignmentFlag.AlignTop)

        def _set_has_task(self, has_task: bool) -> None:
            super()._set_has_task(has_task)
            tile = getattr(self, "task_icon_tile", None)
            if tile is not None:
                tile.setVisible(has_task)

        def show_task(self, task, is_trigger: bool) -> None:
            old_settings = getattr(self, "task_settings", None)
            if old_settings is not None:
                old_settings.setParent(None)
                old_settings.deleteLater()
            self.task_settings = None
            super().show_task(task, is_trigger)
            if self.form is not None:
                for widget in self.form.config_widgets:
                    widget.value_changed.connect(self._sync_reset_action)
                    # Generic ConfigForm rows keep their technical help beside
                    # the title, revealed only over the help icon.
                    move_description_to_hover(widget)
            if task is not None:
                from src.task_settings_panel import create_task_settings_panel

                task_settings = create_task_settings_panel(task, self.form_scroll)
                if task_settings is not None:
                    self.task_settings = task_settings
                    self.form_scroll.setWidget(task_settings)
                    task_settings.value_changed.connect(self._sync_reset_action)
                    summary = getattr(task_settings, "summary", "")
                    if summary:
                        self.description_label.setText(summary)
                    # setWidget owns and deletes the old generic ConfigForm.
                    # Do not leave a dangling reference for the no-task state.
                    self.form = None
            self._sync_reset_action()
            self.task_icon_tile.set_task(task, is_trigger)

        def _sync_reset_action(self, *_args) -> None:
            task = self.task
            editor = self.task_settings if self.task_settings is not None else self.form
            self.reset_button.setVisible(
                task is not None
                and self.tabs.current_key() == "settings"
                and bool(task.default_config)
                and editor is not None
                and not editor.is_empty
                and config_has_changes(task.config, task.default_config)
            )

        def refresh(self) -> None:
            super().refresh()
            self._sync_reset_action()
            task = getattr(self, "task", None)
            tile = getattr(self, "task_icon_tile", None)
            if task is not None and tile is not None:
                tile.refresh()

        def _show_tab(self, key: str) -> None:
            super()._show_tab(key)
            self._sync_reset_action()

        def reset_config(self) -> None:
            if self.task is None or not config_has_changes(self.task.config, self.task.default_config):
                self._sync_reset_action()
                return
            title = self.title_label.text() or _tr("任务设置", "Task settings")
            confirmed = _confirm_dialog(
                self,
                _tr("恢复默认设置？", "Reset to defaults?"),
                _tr(
                    f"“{title}”中的修改将全部丢失，并恢复为默认值。",
                    f"Your changes to “{title}” will be lost and replaced by the defaults.",
                ),
                _tr("恢复默认", "Reset"),
            )
            if not confirmed:
                return
            if self.task_settings is not None:
                self.task.config.reset_to_default()
                self.task_settings.update_config()
            else:
                super().reset_config()
            self._sync_reset_action()

    PolishedTaskDetail.__name__ = "TaskDetail"
    PolishedTaskDetail.__qualname__ = PolishedTaskDetail.__name__
    return PolishedTaskDetail, TaskDetail


@lru_cache(maxsize=1)
def _config_section_class():
    from ok.ui.qt.settings.config_section import ConfigSection

    class PolishedConfigSection(ConfigSection):
        """Settings section whose Reset appears only when it has work to do."""

        def __init__(self, config, option, *args, **kwargs):
            super().__init__(config, option, *args, **kwargs)
            self._has_reset_defaults = any(
                key in (option.default_config or {})
                for key in self._reset_keys()
            ) if self.keys is not None else bool(option.default_config)
            for form in self.forms:
                for widget in form.config_widgets:
                    # Global settings also reveal explanations only over the help icon.
                    move_description_to_hover(widget)
                    widget.value_changed.connect(self._sync_reset_action)
            self._sync_reset_action()

        def _reset_keys(self) -> list[str] | None:
            if self.keys is not None:
                return [key for key in self.keys if key in (self.option.default_config or {})]
            return None

        def _has_changes(self) -> bool:
            keys = self._reset_keys()
            return config_has_changes(self.config, self.option.default_config, keys=keys)

        def _sync_reset_action(self, *_args) -> None:
            self.reset_button.setVisible(
                self._has_reset_defaults and not self.is_empty and self._has_changes()
            )

        def reset_clicked(self) -> None:
            if not self._has_reset_defaults or not self._has_changes():
                self._sync_reset_action()
                return
            title = self.title_label.text() or _tr("这些设置", "These settings")
            confirmed = _confirm_dialog(
                self,
                _tr("恢复默认设置？", "Reset to defaults?"),
                _tr(
                    f"“{title}”中的修改将全部丢失，并恢复为默认值。",
                    f"Your changes to “{title}” will be lost and replaced by the defaults.",
                ),
                _tr("恢复默认", "Reset"),
            )
            if not confirmed:
                return
            super().reset_clicked()
            self._sync_reset_action()

    PolishedConfigSection.__name__ = "ConfigSection"
    PolishedConfigSection.__qualname__ = PolishedConfigSection.__name__
    return PolishedConfigSection, ConfigSection


@lru_cache(maxsize=1)
def _settings_page_class():
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import (
        QHBoxLayout, QLineEdit, QSizePolicy, QVBoxLayout, QWidget,
    )
    from ok.ui.qt.kit.icons import icon as kit_icon
    from ok.ui.qt.kit.labels import Label
    from ok.ui.qt.settings.settings_page import SettingsPage

    class PolishedSettingsPage(SettingsPage):
        """SettingsPage with a top search box and a useful no-match state."""

        def __init__(self, parent=None):
            self._settings_search_ready = False
            super().__init__(parent)

            # Move the stock body into a new page layout so the search field
            # belongs to the page, not to one scrolling settings card.
            old_layout = self.layout()
            anchor_holder = old_layout.itemAt(0).widget()
            scroll = old_layout.itemAt(1).widget()
            old_layout.removeWidget(anchor_holder)
            old_layout.removeWidget(scroll)
            # AnchorItem draws its label 12px inside its left edge.  The stock
            # page heading has no such inset, so it hangs to the left of the
            # navigation labels below it.  Share the navigation text's inset.
            heading = anchor_holder.layout().itemAt(0).widget()
            heading.setObjectName("settingsHeading")
            heading.setContentsMargins(12, 0, 0, 0)
            legacy_host = QWidget()
            legacy_host.setLayout(old_layout)
            self._legacy_settings_layout = legacy_host

            root = QVBoxLayout(self)
            root.setContentsMargins(0, 0, 0, 0)
            root.setSpacing(14)

            header = QHBoxLayout()
            header.setContentsMargins(
                max(0, anchor_holder.minimumWidth()) + 28, 20, 28, 0
            )
            header.setSpacing(0)
            header.addStretch(1)
            self.search_box = QLineEdit(self)
            self.search_box.setObjectName("settingsSearch")
            self.search_box.setClearButtonEnabled(True)
            self.search_box.addAction(
                kit_icon("search"), QLineEdit.ActionPosition.LeadingPosition
            )
            placeholder = _tr("搜索设置…", "Search settings…")
            self.search_box.setPlaceholderText(placeholder)
            self.search_box.setAccessibleName(placeholder)
            self.search_box.setMinimumWidth(160)
            self.search_box.setMaximumWidth(360)
            self.search_box.setSizePolicy(
                QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
            )
            header.addWidget(self.search_box)
            root.addLayout(header)

            body = QHBoxLayout()
            body.setContentsMargins(0, 0, 0, 0)
            body.setSpacing(28)
            body.addWidget(anchor_holder)
            body.addWidget(scroll, 1)
            root.addLayout(body, 1)

            # The search header now occupies the space above the cards.
            self.column.setContentsMargins(0, 10, 16, 40)
            self.search_empty_label = Label(
                _tr(
                    "没有找到匹配的设置。试试其他关键词。",
                    "No matching settings. Try a different search.",
                ),
                "secondary",
                scroll.widget(),
                word_wrap=True,
            )
            self.search_empty_label.setObjectName("settingsSearchEmpty")
            self.search_empty_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
            self.search_empty_label.hide()
            self.column.insertWidget(
                self.column.count() - 1, self.search_empty_label
            )
            self._search_entries = [
                (anchor, self._searchable_widget_text(anchor.target))
                for anchor in self.anchors
            ]
            self.search_box.textChanged.connect(self._apply_settings_search)
            self._settings_search_ready = True

        @staticmethod
        def _searchable_widget_text(widget):
            from PySide6.QtWidgets import QAbstractButton, QLabel

            parts = []
            for label in widget.findChildren(QLabel):
                if not label.isHidden():
                    parts.append(label.text())
                    parts.append(label.toolTip())
            for button in widget.findChildren(QAbstractButton):
                if not button.isHidden():
                    parts.append(button.text())
                    parts.append(button.toolTip())
            return "\n".join(parts).casefold()

        def _apply_settings_search(self, text):
            if not self._settings_search_ready:
                return
            tokens = text.strip().casefold().split()
            active = bool(tokens)
            matched = 0
            for anchor, haystack in self._search_entries:
                visible = not active or all(
                    token in haystack for token in tokens
                )
                anchor.target.setVisible(visible)
                anchor.setVisible(visible)
                if visible:
                    matched += 1
            self.search_empty_label.setVisible(active and matched == 0)
            if active:
                self.scroll.verticalScrollBar().setValue(0)
                visible_anchors = [
                    anchor for anchor, _ in self._search_entries
                    if not anchor.isHidden()
                ]
                if visible_anchors and not visible_anchors[0].isChecked():
                    visible_anchors[0].setChecked(True)
            else:
                # Clearing a filter returns to the top of the full list.
                self.scroll.verticalScrollBar().setValue(0)
                if self.anchors and not self.anchors[0].isChecked():
                    self.anchors[0].setChecked(True)

        def _sync_anchor(self, value: int) -> None:
            anchors = [
                anchor for anchor in self.anchors if not anchor.isHidden()
            ]
            if not anchors:
                return
            bar = self.scroll.verticalScrollBar()
            if value >= bar.maximum():
                anchors[-1].setChecked(True)
                return
            current = None
            for anchor in anchors:
                if anchor.target.y() - 24 <= value:
                    current = anchor
            if current is not None:
                current.setChecked(True)

    PolishedSettingsPage.__name__ = "SettingsPage"
    PolishedSettingsPage.__qualname__ = PolishedSettingsPage.__name__
    return PolishedSettingsPage, SettingsPage


@lru_cache(maxsize=1)
def _credential_editor_classes():
    from PySide6.QtCore import QPointF, QRectF, Qt
    from PySide6.QtGui import QPainter, QPainterPath, QPalette, QPen
    from PySide6.QtWidgets import (
        QHBoxLayout, QLineEdit, QSizePolicy, QToolButton, QWidget,
    )
    from ok.ui.qt.tasks.config_editors import LineEditEditor

    class _CredentialRevealButton(QToolButton):
        """Small painted eye button; no external image asset is required."""

        def __init__(self, parent=None):
            super().__init__(parent)
            self.setObjectName("credentialRevealButton")
            self.setCheckable(True)
            self.setFixedSize(30, 30)
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            self.setStyleSheet(
                "QToolButton { border: none; background: transparent; "
                "border-radius: 6px; padding: 0; } "
                "QToolButton:hover { background: rgba(128, 128, 128, 26); } "
                "QToolButton:focus { border: 1px solid palette(highlight); }"
            )
            self._update_accessible_text(False)
            self.toggled.connect(self._update_accessible_text)

        def _update_accessible_text(self, revealed):
            text = (
                _tr("隐藏凭据", "Hide credential") if revealed
                else _tr("显示凭据", "Show credential")
            )
            self.setToolTip(text)
            self.setAccessibleName(text)

        def paintEvent(self, event):
            super().paintEvent(event)
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            color = self.palette().color(QPalette.ColorRole.ButtonText)
            pen = QPen(color, 1.6)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)

            rect = QRectF(self.rect())
            cx, cy = rect.center().x(), rect.center().y()
            left, right = cx - 8.0, cx + 8.0
            top, bottom = cy - 5.0, cy + 5.0
            eye = QPainterPath(QPointF(left, cy))
            eye.quadTo(QPointF(cx, top - 3.0), QPointF(right, cy))
            eye.quadTo(QPointF(cx, bottom + 3.0), QPointF(left, cy))
            painter.drawPath(eye)
            painter.setBrush(color)
            painter.drawEllipse(QPointF(cx, cy), 2.25, 2.25)
            if self.isChecked():
                slash = QPen(color, 1.75)
                slash.setCapStyle(Qt.PenCapStyle.RoundCap)
                painter.setPen(slash)
                painter.drawLine(
                    QPointF(left + 1.0, bottom + 1.0),
                    QPointF(right - 1.0, top - 1.0),
                )

    class PolishedLineEditEditor(LineEditEditor):
        """Line-edit row that masks credentials until the eye is toggled."""

        def __init__(self, config_desc, config, key, options=None):
            super().__init__(config_desc, config, key, options)
            if not is_credential_setting(key, self.title_label.text()):
                return

            # Release the stock fixed width before placing the field and the
            # reveal button together in the same control column.
            self.line_edit.setMinimumWidth(0)
            self.line_edit.setMaximumWidth(16777215)
            self.line_edit.setSizePolicy(
                QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
            )
            self.line_edit.setEchoMode(QLineEdit.EchoMode.Password)
            self.reveal_button = _CredentialRevealButton(self)
            container = QWidget(self)
            container.setObjectName("credentialControl")
            row = QHBoxLayout(container)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(4)
            row.addWidget(self.reveal_button, 0)
            # Hand the wrapper to SettingRow first. set_control() detaches the
            # previous control (the line edit) and hides it, so adding the
            # field to the wrapper beforehand would leave the editor parentless
            # and invisible, with only its reveal eye floating on the page.
            self.set_control(container)
            row.insertWidget(0, self.line_edit, 1)
            self.line_edit.show()
            self.reveal_button.toggled.connect(self._set_credential_revealed)

        def _set_credential_revealed(self, revealed):
            self.line_edit.setEchoMode(
                QLineEdit.EchoMode.Normal if revealed
                else QLineEdit.EchoMode.Password
            )

    PolishedLineEditEditor.__name__ = "LineEditEditor"
    PolishedLineEditEditor.__qualname__ = PolishedLineEditEditor.__name__
    return PolishedLineEditEditor, LineEditEditor


@lru_cache(maxsize=1)
def _global_config_tab_class():
    from ok.ui.qt.settings.GlobalConfigTab import GlobalConfigTab

    class PolishedGlobalConfigTab(GlobalConfigTab):
        """Global options page with scannable provider cards on Notification."""

        def __init__(self, config, option, *args, **kwargs):
            super().__init__(
                config, notification_grouped_option(option), *args, **kwargs
            )

    PolishedGlobalConfigTab.__name__ = "GlobalConfigTab"
    PolishedGlobalConfigTab.__qualname__ = PolishedGlobalConfigTab.__name__
    return PolishedGlobalConfigTab, GlobalConfigTab


def install_ui_polish():
    """Install the polished widget classes before any page instance is built.

    ``tasks_page`` builds its rows and detail panel from module-level classes,
    while ``settings_page`` imports ``ConfigSection`` by name, so both the
    defining modules and the page modules need the replacement. Repeated calls
    are harmless.
    """
    if not guard_ui_patch("task/settings UI polish", UI_POLISH_REQUIREMENTS):
        return None

    from src.app_ui_i18n import install_app_ui_i18n
    from src.window_material import install_default_appearance, install_native_acrylic

    install_default_appearance()
    install_app_ui_i18n()
    install_native_acrylic()
    from src.hover_help import install_hover_help

    install_hover_help()
    tile_cls, _ = _task_icon_tile_class()
    row_cls, _ = _task_row_class()
    detail_cls, _ = _task_detail_class()
    tasks_page_cls, _ = _tasks_page_class()
    section_cls, _ = _config_section_class()
    tasks_module = importlib.import_module("ok.ui.qt.tasks.tasks_page")
    section_module = importlib.import_module("ok.ui.qt.settings.config_section")
    settings_module = importlib.import_module("ok.ui.qt.settings.settings_page")
    global_tab_module = importlib.import_module("ok.ui.qt.settings.GlobalConfigTab")
    editors_module = importlib.import_module("ok.ui.qt.tasks.config_editors")
    global_tab_cls, _ = _global_config_tab_class()
    settings_page_cls, _ = _settings_page_class()
    line_edit_cls, _ = _credential_editor_classes()

    tasks_module.TaskIconTile = tile_cls
    tasks_module.TaskRow = row_cls
    tasks_module.TaskDetail = detail_cls
    tasks_module.TasksPage = tasks_page_cls
    tasks_module.ROW_HEIGHT = TASK_ROW_HEIGHT
    tasks_module.TRIGGER_LIST_MAX_HEIGHT = 4 * TASK_ROW_HEIGHT
    section_module.ConfigSection = section_cls
    settings_module.ConfigSection = section_cls
    settings_module.SettingsPage = settings_page_cls
    # GlobalConfigTab imported ConfigSection by name at module load time.
    global_tab_module.ConfigSection = section_cls
    global_tab_module.GlobalConfigTab = global_tab_cls
    editors_module.LineEditEditor = line_edit_cls
    return row_cls, detail_cls, section_cls
