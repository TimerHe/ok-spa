"""Read-only visual analysis of locally stored Silver Palace gacha records."""
from __future__ import annotations

import json
import unicodedata
from pathlib import Path

from PySide6.QtCore import Qt, QStandardPaths, QThread, Signal
from PySide6.QtWidgets import (
    QApplication, QComboBox, QFileDialog, QFrame, QGridLayout, QHBoxLayout,
    QLineEdit, QMessageBox, QScrollArea, QSizePolicy, QVBoxLayout, QWidget,
)

from ok.ui.qt.kit import Button, Card, ComboBox, Label
from ok.ui.qt.widget.CustomTab import CustomTab

from src import gacha_analysis
from src.gacha_visuals import (
    GachaEmptyState, GachaEventRow, GachaHero, GachaIconTile, GachaMetricCard,
    GachaPoolCard, GachaSectionHeader,
)
from src.gacha_store import GachaStore, GachaStoreError
from src.silver_gacha_api import SilverGachaError, sync_all
from src.ui_text import tr as _tr

UNKNOWN = "—"
EVENT_PAGE_SIZE = 40


def _number(value) -> str:
    if value is None:
        return UNKNOWN
    return f"{float(value):.2f}"


def responsive_columns(
    available: int,
    minimum_width: int,
    candidates: tuple[int, ...],
    *,
    spacing: int = 0,
    preferred_width: int = 0,
) -> int:
    """Pick the widest candidate whose cells still show their full contents.

    ``minimum_width`` is the widest child's real minimum size hint. The optional
    preferred width keeps a grid readable before it reaches that hard limit;
    it never overrides the minimum-width guard.
    """

    slot_width = max(1, int(minimum_width), int(preferred_width))
    for columns in sorted(set(candidates), reverse=True):
        if columns < 1:
            continue
        needed = columns * slot_width + (columns - 1) * spacing
        if needed <= available:
            return columns
    return 1


def pity_text(stats: dict) -> str:
    """Never present a lower bound as an exact pity count."""

    if stats["status"] == "empty":
        return UNKNOWN
    if stats["status"] == "invalid":
        return _tr("记录异常", "Invalid records")
    if stats["status"] == "lower_bound":
        return _tr("≥{n}（缺更早记录）", "≥{n} (earlier history may be missing)").format(n=stats["current_pity"])
    count = stats["current_pity"]
    hard = stats["hard_pity"]
    if hard:
        text = f"{count} / {hard}"
        if stats["status"] == "debut_limit":
            text += _tr("（已达上限）", " (limit reached)")
        return text
    return str(count)


def display_pool_rows(summary: dict) -> list[list[str]]:
    rows = []
    for stats in summary["pools"]:
        rows.append([
            stats["pool_name"], str(stats["pulls"]), str(stats["five_stars"]),
            str(stats["up_five_stars"]), str(stats["four_stars"]),
            pity_text(stats), _number(stats["average_five_stars"]),
        ])
    return rows


def display_event_rows(summary: dict) -> list[list[str]]:
    rows = []
    for event in summary["five_star_events"]:
        if event["limited"]:
            result = _tr("UP", "UP") if event["is_up"] else _tr("未UP", "Off-rate")
        else:
            result = _tr("常驻", "Standard")
        rows.append([
            event["time"], event["pool_name"], event["name"], event.get("item_type", ""),
            result, str(event["five_pity"]),
            UNKNOWN if event.get("up_pity") is None else str(event["up_pity"]),
        ])
    return rows


def _search_text(value) -> str:
    return unicodedata.normalize("NFKC", str(value or "")).casefold()


def event_result_key(event: dict) -> str:
    """Return the filtering key for a five-star result."""

    if not event.get("limited"):
        return "standard"
    return "up" if event.get("is_up") else "off"


def event_matches(
    event: dict, *, query: str = "", pool_id: str = "", result: str = "all",
) -> bool:
    """Match one five-star event without changing the original record order."""

    if pool_id and str(event.get("pool_id", "")) != str(pool_id):
        return False
    if result != "all" and event_result_key(event) != result:
        return False
    tokens = _search_text(query).split()
    if not tokens:
        return True
    haystack = _search_text(" ".join(str(event.get(field, "")) for field in (
        "name", "pool_name", "item_type", "time",
    )))
    return all(token in haystack for token in tokens)


def filter_five_star_events(
    events: list[dict], *, query: str = "", pool_id: str = "", result: str = "all",
) -> list[dict]:
    """Filter events for display only; aggregate statistics are never derived here."""

    return [
        event for event in (events or [])
        if event_matches(event, query=query, pool_id=pool_id, result=result)
    ]


class _SyncWorker(QThread):
    progress = Signal(str)
    completed = Signal(object)
    failed = Signal(str)

    def run(self):  # noqa: D401 - QThread entry point
        try:
            result = sync_all(
                progress=self.progress.emit, should_cancel=self.isInterruptionRequested,
            )
        except SilverGachaError as exc:
            if self.isInterruptionRequested():
                return
            self.failed.emit(str(exc))
        except Exception:
            if self.isInterruptionRequested():
                return
            self.failed.emit(_tr(
                "同步时发生意外错误，本机已有记录未改动。请稍后重试。",
                "Unexpected sync error. Existing local records were left unchanged.",
            ))
        else:
            if not self.isInterruptionRequested():
                self.completed.emit(result)


class GachaPage(CustomTab):
    """A custom page for syncing, importing and analysing gacha history."""

    add_after_default_tabs = True

    @property
    def name(self):
        return _tr("抽卡分析", "Gacha Analysis")

    def __init__(self, store: GachaStore | None = None):
        super().__init__()
        self.store = store if store is not None else GachaStore()
        self._loaded = False
        self._sync_worker: _SyncWorker | None = None
        self._sync_cancelled = False
        self._summary: dict = gacha_analysis.summarise([])
        self._pool_cards: list[GachaPoolCard] = []
        self._filtered_events: list[dict] = []
        self._event_load_more: Button | None = None
        self._last_rendered_uid: str | None = None
        self._build_ui()
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.shutdown)

    # -- construction ---------------------------------------------------------
    def _build_ui(self) -> None:
        self.content = QWidget(self.view)
        self.content.setObjectName("gachaContent")
        self.content.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.vBoxLayout.addWidget(self.content, 1)
        root = QVBoxLayout(self.content)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(14)

        self.hero = GachaHero(
            _tr("星轨回望", "Starfall Retrospective"),
            _tr(
                "从《白银之城》国服或国际服客户端读取「破幕记录」，或导入 NekoGame / UIGF 风格的 JSON。"
                "这里只回望已经发生的历史：不估算概率，不把缺失的过去当作 0 垫抽。"
                "抽卡记录只留在本机，同步只在你点击后开始，本页不会操作游戏。",
                "Reads the in-game Break Records from the signed-in China mainland or Global "
                "Windows client, or imports NekoGame / UIGF-style JSON. This page reflects "
                "recorded history only: no drop probabilities are guessed, and missing earlier "
                "records never become zero pity. Records stay on this PC, syncing starts only on "
                "your click, and this page never controls the game.",
            ),
            self.content,
        )
        root.addWidget(self.hero)

        controls = Card(self.content)
        self.controls = controls
        controls.setObjectName("gachaControlsCard")
        controls_layout = QVBoxLayout(controls)
        controls_layout.setContentsMargins(14, 11, 14, 11)
        controls_layout.setSpacing(8)
        bar = QHBoxLayout()
        bar.setContentsMargins(0, 0, 0, 0)
        bar.setSpacing(8)
        bar.addWidget(Label(_tr("账号", "Account"), "secondary", controls))
        self.account_box = QComboBox(controls)
        self.account_box.setObjectName("gachaAccount")
        self.account_box.setMinimumWidth(170)
        self.account_box.currentIndexChanged.connect(self._on_account_changed)
        bar.addWidget(self.account_box, 1)
        self.sync_button = Button(_tr("同步官方记录", "Sync official records"), parent=controls)
        self.sync_button.setObjectName("gachaSync")
        self.sync_button.clicked.connect(self.start_sync)
        self.import_button = Button(_tr("导入 JSON", "Import JSON"), parent=controls)
        self.import_button.setObjectName("gachaImport")
        self.import_button.clicked.connect(self.import_records)
        self.export_button = Button(_tr("导出 JSON", "Export JSON"), parent=controls)
        self.export_button.setObjectName("gachaExport")
        self.export_button.clicked.connect(self.export_records)
        self.remove_button = Button(_tr("删除本机记录", "Delete local records"), parent=controls)
        self.remove_button.setObjectName("gachaRemove")
        self.remove_button.clicked.connect(self.remove_records)
        controls_layout.addLayout(bar)
        self._action_buttons = (
            self.sync_button, self.import_button, self.export_button, self.remove_button,
        )
        self.actions_grid = QGridLayout()
        self.actions_grid.setContentsMargins(0, 0, 0, 0)
        self.actions_grid.setHorizontalSpacing(8)
        self.actions_grid.setVerticalSpacing(8)
        for column, button in enumerate(self._action_buttons):
            self.actions_grid.addWidget(button, 0, column)
            self.actions_grid.setColumnStretch(column, 1)
        controls_layout.addLayout(self.actions_grid)

        self.status = Label(
            _tr(
                "尚未读取本机记录。可同步官方记录，或导入 NekoGame / UIGF 风格的 JSON。",
                "No local records loaded yet. Sync official records or import NekoGame / UIGF-style JSON.",
            ),
            "secondary", self.content, word_wrap=True,
        )
        self.status.setParent(controls)
        self.status.setObjectName("gachaStatus")
        controls_layout.addWidget(self.status)
        root.addWidget(controls)

        self.error_state = GachaEmptyState(
            _tr("暂时无法读取这个账号的记录", "This account's records could not be read"),
            _tr(
                "本机文件保持原样。请查看上方状态提示，检查文件权限或稍后重试；"
                "也可以先备份原文件，再删除该账号的本机记录并重新同步。",
                "The local file is untouched. Check the status above for the cause, file "
                "permissions, or try again later. You can also back up the original file, "
                "delete this account's local records, and sync again.",
            ),
            self.content,
        )
        self.error_state.setObjectName("gachaReadError")
        self.error_state.hide()
        root.addWidget(self.error_state)

        stats_row = QWidget(self.content)
        self.stats_row = stats_row
        self.stats_grid = QGridLayout(stats_row)
        self.stats_grid.setContentsMargins(0, 0, 0, 0)
        self.stats_grid.setHorizontalSpacing(10)
        self.stats_grid.setVerticalSpacing(10)
        self._metric_cards = []
        card = GachaMetricCard(_tr("总抽数", "Total pulls"), "pulls", "violet", stats_row)
        self.total_label = card.value_label
        self._metric_cards.append(card)
        card = GachaMetricCard(_tr("五星", "5★ pulls"), "star", "gold", stats_row)
        self.five_label = card.value_label
        self._metric_cards.append(card)
        card = GachaMetricCard(
            _tr("平均出金抽数", "Avg pulls per 5★"), "rate", "gold", stats_row,
        )
        self.average_label = card.value_label
        self._metric_cards.append(card)
        card = GachaMetricCard(
            _tr("平均UP抽数", "Avg pulls per UP 5★"), "spark", "violet", stats_row,
        )
        self.average_up_label = card.value_label
        self._metric_cards.append(card)
        card = GachaMetricCard(_tr("限定 UP 率", "Limited UP rate"), "up", "accent", stats_row)
        self.limited_caption = card.caption_label
        self.limited_label = card.value_label
        self._metric_cards.append(card)
        for column, card in enumerate(self._metric_cards):
            self.stats_grid.addWidget(card, 0, column)
            self.stats_grid.setColumnStretch(column, 1)
        root.addWidget(stats_row)

        self.pool_header = GachaSectionHeader(
            _tr("卡池一览", "Pool overview"),
            _tr("出金节奏 · UP 表现 · 当前垫抽", "5★ pace · UP results · current pity"),
            "debut", "gold", self.content,
        )
        self.pools_title = self.pool_header.title_label
        root.addWidget(self.pool_header)
        self.pool_card = QWidget(self.content)
        self.pool_card.setObjectName("gachaPoolArea")
        self.pool_grid = QGridLayout(self.pool_card)
        self.pool_grid.setContentsMargins(0, 0, 0, 0)
        self.pool_grid.setHorizontalSpacing(12)
        self.pool_grid.setVerticalSpacing(12)
        root.addWidget(self.pool_card)

        self.events_header = GachaSectionHeader(
            _tr("五星轨迹", "5★ trail"),
            _tr("最近出金在上方 · 筛选只影响此列表", "Newest first · filters affect this list only"),
            "spark", "gold", self.content,
        )
        self.events_title = self.events_header.title_label
        root.addWidget(self.events_header)

        self.event_filters = Card(self.content)
        self.event_filters.setObjectName("gachaEventFilters")
        self.events_filter_grid = QGridLayout(self.event_filters)
        self.events_filter_grid.setContentsMargins(12, 10, 12, 10)
        self.events_filter_grid.setHorizontalSpacing(8)
        self.events_filter_grid.setVerticalSpacing(8)
        self.event_search = QLineEdit(self.event_filters)
        self.event_search.setObjectName("gachaEventSearch")
        self.event_search.setClearButtonEnabled(True)
        self.event_search.setMinimumWidth(160)
        search_placeholder = _tr(
            "搜索五星名称、卡池或类型", "Search 5★ name, pool, or type",
        )
        self.event_search.setPlaceholderText(search_placeholder)
        self.event_search.setAccessibleName(search_placeholder)
        self.event_search.textChanged.connect(self._on_event_filter_changed)

        self.event_pool_filter = ComboBox(parent=self.event_filters)
        self.event_pool_filter.setObjectName("gachaEventPoolFilter")
        self.event_pool_filter.setMinimumWidth(150)
        self.event_pool_filter.setAccessibleName(_tr("按卡池筛选五星记录", "Filter 5★ records by pool"))
        self.event_pool_filter.currentIndexChanged.connect(self._on_event_filter_changed)

        self.event_result_filter = ComboBox(parent=self.event_filters)
        self.event_result_filter.setObjectName("gachaEventResultFilter")
        self.event_result_filter.setMinimumWidth(150)
        self.event_result_filter.setAccessibleName(_tr("按结果筛选五星记录", "Filter 5★ records by result"))
        for text, value in (
            (_tr("全部结果", "All results"), "all"),
            (_tr("限定 UP", "Limited UP"), "up"),
            (_tr("限定未 UP", "Limited off-rate"), "off"),
            (_tr("常驻五星", "Standard 5★"), "standard"),
        ):
            self.event_result_filter.addItem(text, value)
        self.event_result_filter.currentIndexChanged.connect(self._on_event_filter_changed)

        self.reset_event_filters_button = Button(
            _tr("清除筛选", "Clear filters"), parent=self.event_filters,
        )
        self.reset_event_filters_button.setObjectName("gachaEventClearFilters")
        self.reset_event_filters_button.clicked.connect(self.reset_event_filters)
        self._event_filter_widgets = (
            self.event_search, self.event_pool_filter, self.event_result_filter,
            self.reset_event_filters_button,
        )
        for widget in self._event_filter_widgets:
            widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        root.addWidget(self.event_filters)

        self.event_card = QWidget(self.content)
        self.event_card.setObjectName("gachaEventArea")
        self.event_card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        event_layout = QVBoxLayout(self.event_card)
        event_layout.setContentsMargins(0, 0, 0, 0)
        self.event_scroll = QScrollArea(self.event_card)
        self.event_scroll.setObjectName("gachaEventScroll")
        self.event_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.event_scroll.setWidgetResizable(True)
        self.event_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.event_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.event_scroll.setStyleSheet(
            "QScrollArea { background: transparent; border: none; }"
            "QWidget#gachaEventList { background: transparent; }"
        )
        self.event_scroll.viewport().setStyleSheet("background: transparent;")
        self.event_list = QWidget(self.event_scroll)
        self.event_list.setObjectName("gachaEventList")
        self.event_list.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.event_layout = QVBoxLayout(self.event_list)
        self.event_layout.setContentsMargins(0, 0, 8, 0)
        self.event_layout.setSpacing(8)
        self.event_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.event_scroll.setWidget(self.event_list)
        event_layout.addWidget(self.event_scroll)
        root.addWidget(self.event_card, 1)

        notes = QWidget(self.content)
        notes_layout = QHBoxLayout(notes)
        notes_layout.setContentsMargins(0, 2, 0, 0)
        notes_layout.setSpacing(10)
        notes_layout.addWidget(GachaIconTile("info", "neutral", 30, notes), 0, Qt.AlignmentFlag.AlignTop)
        self.footnote = Label(
            _tr(
                "「出金间隔」按卡池内每抽累计，出五星后归零；限定 UP 卡的「UP 间隔」只在抽到 UP 五星后归零。"
                "已满 50 抽的首演池不再继续累计。显示「≥」表示记录起点未知，真实垫抽可能更高；"
                "记录互相矛盾时只提示异常，不给出垫抽结论。平均出金与平均UP抽数按卡池内已结算到目标五星的"
                "记录计算，不含尚未出货的当前垫抽；缺少更早记录时可能偏低。",
                "Pulls-per-5★ counts every pull in a pool and resets on any 5★; the UP interval for "
                "limited pools resets only on an UP 5★. The 50-pull debut pool stops accumulating at "
                "its limit. \u2265 means the starting history is unknown, so real pity may be higher; "
                "contradictory records are flagged instead of producing a pity conclusion. Average pulls "
                "per 5★ and per UP 5★ only count completed in-pool windows ending at that target, not "
                "ongoing pity, and can be low when earlier history is missing.",
            ),
            "caption", notes, word_wrap=True,
        )
        self.footnote.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        notes_layout.addWidget(self.footnote, 1)
        root.addWidget(notes)

    # -- data / rendering -----------------------------------------------------
    @staticmethod
    def _clear_layout(layout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.deleteLater()

    def _arrange_pool_cards(self) -> None:
        if not self._pool_cards or not hasattr(self, "pool_grid"):
            return
        available = max(0, self.viewport().width() - 56)
        minimum_width = max(card.minimumSizeHint().width() for card in self._pool_cards)
        candidates = tuple(c for c in (3, 2, 1) if c <= len(self._pool_cards))
        columns = responsive_columns(
            available, minimum_width, candidates, spacing=12, preferred_width=300,
        )
        while self.pool_grid.count():
            self.pool_grid.takeAt(0)
        for index, card in enumerate(self._pool_cards):
            self.pool_grid.addWidget(card, index // columns, index % columns)
        for column in range(max(3, len(self._pool_cards))):
            self.pool_grid.setColumnStretch(column, 1 if column < columns else 0)

    def _arrange_metric_cards(self) -> None:
        if not self._metric_cards or not hasattr(self, "stats_grid"):
            return
        available = max(0, self.viewport().width() - 56)
        minimum_width = max(card.minimumSizeHint().width() for card in self._metric_cards)
        columns = responsive_columns(
            available, minimum_width, (5, 3, 2, 1), spacing=10, preferred_width=160,
        )
        while self.stats_grid.count():
            self.stats_grid.takeAt(0)
        for index, card in enumerate(self._metric_cards):
            self.stats_grid.addWidget(card, index // columns, index % columns)
        for column in range(5):
            self.stats_grid.setColumnStretch(column, 1 if column < columns else 0)

    def _arrange_action_buttons(self) -> None:
        if not hasattr(self, "actions_grid"):
            return
        available = max(0, self.viewport().width() - 56 - 28)
        widths = [button.sizeHint().width() for button in self._action_buttons]
        columns = responsive_columns(
            available, max(widths), (4, 2, 1), spacing=8,
        )
        while self.actions_grid.count():
            self.actions_grid.takeAt(0)
        for index, button in enumerate(self._action_buttons):
            self.actions_grid.addWidget(button, index // columns, index % columns)
        for column in range(len(self._action_buttons)):
            self.actions_grid.setColumnStretch(column, 1 if column < columns else 0)

    def _arrange_event_filters(self) -> None:
        if not self._event_filter_widgets:
            return
        available = max(0, self.viewport().width() - 56 - 24)
        minimum_width = max(widget.minimumSizeHint().width() for widget in self._event_filter_widgets)
        columns = responsive_columns(
            available, minimum_width, (4, 2, 1), spacing=8, preferred_width=180,
        )
        while self.events_filter_grid.count():
            self.events_filter_grid.takeAt(0)
        for index, widget in enumerate(self._event_filter_widgets):
            self.events_filter_grid.addWidget(widget, index // columns, index % columns)
        for column in range(len(self._event_filter_widgets)):
            self.events_filter_grid.setColumnStretch(column, 1 if column < columns else 0)

    def _render_pools(self, summary: dict) -> None:
        self._clear_layout(self.pool_grid)
        self._pool_cards = []
        pools = summary.get("pools", [])
        if not pools:
            for column in range(3):
                self.pool_grid.setColumnStretch(column, 0)
            self.pool_header.set_count("")
            self.pool_grid.addWidget(GachaEmptyState(
                _tr("卡池尚未点亮", "No pools to show yet"),
                _tr(
                    "同步官方记录或导入 JSON 后，各卡池的出金节奏与垫抽会陈列在这里。",
                    "Sync official records or import JSON to see each pool's 5★ pace and pity here.",
                ),
                self.pool_card,
            ), 0, 0)
            return
        for stats in pools:
            self._pool_cards.append(GachaPoolCard(stats, self.pool_card))
        self.pool_header.set_count(_tr("{n} 个卡池", "{n} pools").format(n=len(pools)))
        self._arrange_pool_cards()

    def _render_events(self, summary: dict) -> None:
        self._refresh_event_pool_filter(summary)
        self._refresh_event_view()

    def _refresh_event_pool_filter(self, summary: dict) -> None:
        events = summary.get("five_star_events", [])
        event_pool_ids = {str(event.get("pool_id", "")) for event in events}
        ordered_ids: list[str] = []
        names: dict[str, str] = {}
        for stats in summary.get("pools", []):
            pool_id = str(stats.get("pool_id", ""))
            if pool_id in event_pool_ids and pool_id not in names:
                ordered_ids.append(pool_id)
                names[pool_id] = str(stats.get("pool_name") or pool_id)
        for event in events:
            pool_id = str(event.get("pool_id", ""))
            if pool_id not in names:
                ordered_ids.append(pool_id)
                names[pool_id] = str(event.get("pool_name") or pool_id or UNKNOWN)
        previous = str(self.event_pool_filter.currentData() or "")
        self.event_pool_filter.blockSignals(True)
        self.event_pool_filter.clear()
        self.event_pool_filter.addItem(_tr("全部卡池", "All pools"), "")
        for pool_id in ordered_ids:
            self.event_pool_filter.addItem(names[pool_id], pool_id)
        index = self.event_pool_filter.findData(previous)
        self.event_pool_filter.setCurrentIndex(max(0, index))
        self.event_pool_filter.blockSignals(False)
        if previous and index < 0:
            self.event_pool_filter.setCurrentIndex(0)

    def _on_event_filter_changed(self, *_args) -> None:
        self._refresh_event_view()

    def _clear_event_filter_values(self) -> None:
        for widget in self._event_filter_widgets:
            widget.blockSignals(True)
        try:
            self.event_search.clear()
            self.event_pool_filter.setCurrentIndex(max(0, self.event_pool_filter.findData("")))
            self.event_result_filter.setCurrentIndex(
                max(0, self.event_result_filter.findData("all"))
            )
        finally:
            for widget in self._event_filter_widgets:
                widget.blockSignals(False)

    def reset_event_filters(self, *_args) -> None:
        self._clear_event_filter_values()
        self._refresh_event_view()

    def _remove_event_load_more(self) -> None:
        button = self._event_load_more
        if button is None:
            return
        self.event_layout.removeWidget(button)
        button.hide()
        button.deleteLater()
        self._event_load_more = None

    def _add_event_rows(self, events: list[dict], hard_by_pool: dict) -> None:
        for event in events:
            row = GachaEventRow(
                event, hard_by_pool.get(event.get("pool_id")), self.event_list,
            )
            self.event_rows.append(row)
            self.event_layout.addWidget(row)

    def _set_event_tail(self) -> None:
        total = len(self._summary.get("five_star_events", []))
        matched = len(self._filtered_events)
        shown = len(self.event_rows)
        filters_active = self._has_active_event_filters()
        self.reset_event_filters_button.setEnabled(filters_active)
        remaining = matched - shown
        if remaining > 0:
            count = min(EVENT_PAGE_SIZE, remaining)
            button = self._event_load_more
            if button is None:
                button = Button("", parent=self.event_list)
                button.setObjectName("gachaEventLoadMore")
                button.clicked.connect(self._show_more_events)
                self._event_load_more = button
            button.setText(_tr("再显示 {n} 条", "Show {n} more").format(n=count))
            button.setAccessibleName(_tr("再显示 {n} 条五星记录", "Show {n} more 5★ records").format(n=count))
            # Keep the same button (and keyboard focus) while paging. Newly
            # appended rows go after it, so move it back to the tail.
            self.event_layout.removeWidget(button)
            self.event_layout.addWidget(button, 0, Qt.AlignmentFlag.AlignHCenter)
            button.show()
        else:
            self._remove_event_load_more()
        if filters_active:
            if remaining > 0:
                count_text = _tr("显示 {shown} / {matched} 条匹配", "Showing {shown} of {matched} matches")
            else:
                count_text = _tr("匹配 {n} 条", "{n} matching records")
            count_text = count_text.format(shown=shown, matched=matched, n=matched)
        elif remaining > 0:
            count_text = _tr("显示 {shown} / {total} 条", "Showing {shown} of {total}").format(
                shown=shown, total=total,
            )
        else:
            count_text = _tr("{n} 条记录", "{n} records").format(n=total)
        self.events_header.set_count(count_text)
        self.events_header.count_pill.setToolTip(_tr(
            "共 {total} 条五星记录。下方筛选与分页只影响列表显示，不改变上方统计。",
            "There are {total} five-star records. Filters and paging below only change this list, "
            "not the statistics above.",
        ).format(total=total))
        estimated = 12 + shown * 84 + (46 if remaining > 0 else 0)
        self.event_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.event_scroll.setFixedHeight(min(520, estimated))

    def _show_more_events(self, *_args) -> None:
        start = len(self.event_rows)
        target = min(len(self._filtered_events), start + EVENT_PAGE_SIZE)
        if target <= start:
            return
        hard_by_pool = {
            stats.get("pool_id"): stats.get("hard_pity") for stats in self._summary.get("pools", [])
        }
        self._add_event_rows(self._filtered_events[start:target], hard_by_pool)
        self._set_event_tail()

    def _has_active_event_filters(self) -> bool:
        query = _search_text(self.event_search.text()).strip()
        return bool(
            query or str(self.event_pool_filter.currentData() or "")
            or str(self.event_result_filter.currentData() or "all") != "all"
        )

    def _refresh_event_view(self) -> None:
        if not hasattr(self, "event_layout"):
            return
        self._clear_layout(self.event_layout)
        self._event_load_more = None
        # Replacing the match set should reveal its newest rows, even when the
        # previous result set had the same length and was scrolled to the end.
        self.event_scroll.verticalScrollBar().setValue(0)
        self.event_rows = []
        summary = self._summary
        events = summary.get("five_star_events", [])
        self.event_filters.setVisible(bool(events))
        if not events:
            has_records = bool(summary.get("total_pulls"))
            self.event_layout.addWidget(GachaEmptyState(
                _tr("还没有五星记录", "No 5★ records yet") if has_records
                else _tr("星轨尚未启程", "Your star trail has not begun"),
                _tr(
                    "继续抽取后，这里会记录每一次出金的间隔与 UP 结果。",
                    "Your next 5★ will be traced here with its interval and UP result.",
                ) if has_records else _tr(
                    "先同步官方记录，或导入一份已有的抽卡 JSON。第一颗五星会出现在这里。",
                    "Sync official records or import an existing gacha JSON. Your first 5★ will appear here.",
                ),
                self.event_list,
            ))
            self.event_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self.event_scroll.setFixedHeight(166)
            self.events_header.set_count("")
            self.events_header.count_pill.setToolTip("")
            return
        self._filtered_events = filter_five_star_events(
            events,
            query=self.event_search.text(),
            pool_id=str(self.event_pool_filter.currentData() or ""),
            result=str(self.event_result_filter.currentData() or "all"),
        )
        if not self._filtered_events:
            self.event_layout.addWidget(GachaEmptyState(
                _tr("没有符合条件的五星", "No 5★ matches these filters"),
                _tr(
                    "换个关键词，或清除筛选查看全部记录。上方统计仍基于全部记录。",
                    "Try another search or clear the filters to see every record. "
                    "The statistics above still cover all records.",
                ),
                self.event_list,
            ))
            self.reset_event_filters_button.setEnabled(True)
            self.event_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self.event_scroll.setFixedHeight(166)
            self.events_header.set_count(_tr("匹配 0 条", "0 matching records"))
            self.events_header.count_pill.setToolTip(_tr(
                "共 {total} 条五星记录。下方筛选与分页只影响列表显示，不改变上方统计。",
                "There are {total} five-star records. Filters and paging below only change this list, "
                "not the statistics above.",
            ).format(total=len(events)))
            return
        hard_by_pool = {
            stats.get("pool_id"): stats.get("hard_pity") for stats in summary.get("pools", [])
        }
        self._add_event_rows(
            self._filtered_events[:EVENT_PAGE_SIZE], hard_by_pool,
        )
        self._set_event_tail()

    def current_uid(self) -> str:
        return str(self.account_box.currentData() or "")

    def _on_account_changed(self, *_args) -> None:
        self.refresh()

    def _refresh_accounts(self, select: str | None = None) -> None:
        wanted = self.current_uid() if select is None else str(select)
        self.account_box.blockSignals(True)
        self.account_box.clear()
        for uid in self.store.accounts():
            self.account_box.addItem(uid, uid)
        index = self.account_box.findData(wanted)
        if index >= 0:
            self.account_box.setCurrentIndex(index)
        self.account_box.blockSignals(False)

    def refresh(self) -> None:
        uid = self.current_uid()
        if uid != self._last_rendered_uid:
            self._clear_event_filter_values()
            self._last_rendered_uid = uid
        records: list[dict] = []
        error = ""
        if uid:
            try:
                records = self.store.load(uid)
            except GachaStoreError as exc:
                error = str(exc)
        if error:
            self._render_read_error()
            self._loaded = True
            self.status.setText(error)
            return
        self._render(gacha_analysis.summarise(records))
        self._loaded = True
        if not uid:
            self.status.setText(_tr(
                "暂无本机记录。点击「同步官方记录」或「导入 JSON」开始。",
                "No local records yet. Use Sync official records or Import JSON.",
            ))
        elif not records:
            self.status.setText(_tr(
                "这个账号还没有本机记录。同步官方记录或导入 JSON 后会在此分析。",
                "No local records for this account yet. Sync or import JSON to analyse them here.",
            ))
        else:
            self.status.setText(_tr("已读取 {n} 条本机记录。", "{n} local record(s) loaded.").format(n=len(records)))

    def _render(self, summary: dict) -> None:
        self.error_state.hide()
        for widget in (
            self.stats_row, self.pool_header, self.pool_card, self.events_header, self.event_card,
        ):
            widget.show()
        self._summary = summary
        self.total_label.setText(str(summary["total_pulls"]))
        self.five_label.setText(str(summary["five_stars"]))
        self.average_label.setText(_number(summary["average_five_stars"]))
        self.average_up_label.setText(_number(summary["average_up_five_stars"]))
        rate = summary["limited_up_rate"]
        self.limited_label.setText(UNKNOWN if rate is None else f"{rate * 100:.1f}%")
        self.limited_caption.setText(
            _tr("限定 UP 率（{up}/{total}）", "Limited UP rate ({up}/{total})").format(
                up=summary["limited_up"], total=summary["limited_up"] + summary["limited_off"],
            )
            )
        self._arrange_metric_cards()
        self._render_pools(summary)
        self._render_events(summary)
        has_records = bool(summary["total_pulls"])
        self.export_button.setEnabled(has_records and self._sync_worker is None)
        self.remove_button.setEnabled(bool(self.current_uid()) and self._sync_worker is None)
        self.import_button.setEnabled(self._sync_worker is None)

    def _render_read_error(self) -> None:
        """Show a dedicated error state instead of misreporting an empty account."""
        self._render(gacha_analysis.summarise([]))
        for widget in (
            self.stats_row, self.pool_header, self.pool_card, self.events_header, self.event_card,
        ):
            widget.hide()
        self.total_label.setText(UNKNOWN)
        self.five_label.setText(UNKNOWN)
        self.average_label.setText(UNKNOWN)
        self.average_up_label.setText(UNKNOWN)
        self.limited_label.setText(UNKNOWN)
        self.limited_caption.setText(_tr("限定 UP 率（读取失败）", "Limited UP rate (read failed)"))
        self.error_state.show()
        self.export_button.setEnabled(False)
        self.remove_button.setEnabled(bool(self.current_uid()) and self._sync_worker is None)

    def showEvent(self, event):  # noqa: N802 - Qt override
        super().showEvent(event)
        if not self._loaded:
            self._refresh_accounts()
            self.refresh()
        self._arrange_all()

    def _arrange_all(self) -> None:
        self._arrange_pool_cards()
        self._arrange_metric_cards()
        self._arrange_action_buttons()
        self._arrange_event_filters()

    def resizeEvent(self, event):  # noqa: N802 - Qt override
        super().resizeEvent(event)
        self._arrange_all()

    # -- sync -----------------------------------------------------------------
    def _set_sync_controls(self, busy: bool) -> None:
        self.account_box.setEnabled(not busy)
        self.sync_button.setEnabled(True)
        self.sync_button.setText(
            _tr("取消同步", "Cancel sync") if busy else _tr("同步官方记录", "Sync official records")
        )
        self.import_button.setEnabled(not busy)
        self.export_button.setEnabled(not busy and self._summary.get("total_pulls", 0) > 0)
        self.remove_button.setEnabled(not busy and bool(self.current_uid()))
        self._arrange_action_buttons()

    def start_sync(self):
        if self._sync_worker is not None:
            self.cancel_sync()
            return self._sync_worker
        worker = _SyncWorker(self)
        worker.progress.connect(self.status.setText)
        worker.completed.connect(self._on_sync_completed)
        worker.failed.connect(self._on_sync_failed)
        worker.finished.connect(self._on_sync_finished)
        self._sync_worker = worker
        self._sync_cancelled = False
        self._set_sync_controls(True)
        self.status.setText(_tr("正在读取本机登录态…", "Reading local login session…"))
        worker.start()
        return worker

    def cancel_sync(self) -> bool:
        worker = self._sync_worker
        if worker is None or not worker.isRunning():
            return False
        if not worker.isInterruptionRequested():
            worker.requestInterruption()
            self._sync_cancelled = True
            self.status.setText(_tr("正在取消同步，本机记录不会改动…", "Cancelling sync; local records are unchanged…"))
        return True

    def _on_sync_completed(self, result) -> None:
        self._sync_cancelled = False
        try:
            inserted, total = self.store.merge(result.uid, result.records)
        except GachaStoreError as exc:
            self.status.setText(str(exc))
            return
        self._refresh_accounts(result.uid)
        self.refresh()
        count = len(result.records)
        if result.errors:
            names = "、".join(error["pool_name"] for error in result.errors)
            first = result.errors[0]["message"]
            message = _tr(
                "已读取 {count} 条（新增 {added} 条）；以下卡池未成功：{names}。{first}",
                "Read {count} record(s) ({added} new); failed pools: {names}. {first}",
            ).format(count=count, added=inserted, names=names, first=first)
        else:
            message = _tr(
                "同步完成：读取 {count} 条，新增 {added} 条，本机共 {total} 条。",
                "Sync complete: {count} read, {added} new, {total} stored locally.",
            ).format(count=count, added=inserted, total=total)
        self.status.setText(message)

    def _on_sync_failed(self, message: str) -> None:
        self._sync_cancelled = False
        self.status.setText(_tr("同步失败：", "Sync failed: ") + message)

    def _on_sync_finished(self) -> None:
        worker = self._sync_worker
        cancelled = self._sync_cancelled
        self._sync_cancelled = False
        self._sync_worker = None
        if worker is not None:
            worker.deleteLater()
        self._set_sync_controls(False)
        if cancelled:
            self.status.setText(_tr("同步已取消，本机记录未改动。", "Sync cancelled; local records were unchanged."))

    def shutdown(self) -> None:
        """Stop an in-flight sync before the page or application is destroyed."""

        worker = self._sync_worker
        if worker is None or not worker.isRunning():
            return
        worker.requestInterruption()
        self._sync_cancelled = True
        # Network calls have a bounded timeout and check the flag after returning.
        worker.wait()

    def closeEvent(self, event):  # noqa: N802 - Qt override
        self.shutdown()
        super().closeEvent(event)

    # -- import / export / delete --------------------------------------------
    def import_payload(self, payload, fallback_uid: str | None = None) -> bool:
        """Merge parsed JSON into the selected account; pure enough for tests."""

        try:
            uid, records = gacha_analysis.parse_import(payload, fallback_uid)
            inserted, total = self.store.merge(uid, records)
        except (gacha_analysis.GachaFormatError, GachaStoreError) as exc:
            self.status.setText(_tr("导入失败：", "Import failed: ") + str(exc))
            return False
        self._refresh_accounts(uid)
        self.refresh()
        self.status.setText(_tr(
            "已导入 {count} 条到账号 {uid}，新增 {added} 条，本机共 {total} 条。",
            "Imported {count} record(s) for account {uid}; {added} new, {total} stored locally.",
        ).format(count=len(records), uid=uid, added=inserted, total=total))
        return True

    def import_records(self):
        path, _ = QFileDialog.getOpenFileName(
            self, _tr("导入抽卡记录", "Import gacha records"), "",
            _tr("JSON 文件 (*.json);;所有文件 (*)", "JSON files (*.json);;All files (*)"),
        )
        if not path:
            return False
        source = Path(path)
        try:
            if source.stat().st_size > gacha_analysis.MAX_IMPORT_BYTES:
                self.status.setText(_tr("导入失败：文件过大。", "Import failed: file is too large."))
                return False
            payload = json.loads(source.read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeError, ValueError, RecursionError):
            self.status.setText(_tr("导入失败：文件不是可读取的 JSON 或编码不是 UTF-8。", "Import failed: file is not readable UTF-8 JSON."))
            return False
        return self.import_payload(payload, self.current_uid() or None)

    def export_records(self):
        uid = self.current_uid()
        if not uid:
            self.status.setText(_tr("请先同步或导入一个账号。", "Sync or import an account first."))
            return None
        documents = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation)
        export_dir = Path(documents) if documents else Path.home()
        path, _ = QFileDialog.getSaveFileName(
            self, _tr("导出抽卡记录", "Export gacha records"),
            str(export_dir / "silver_palace_gacha.json"),
            _tr("JSON 文件 (*.json)", "JSON files (*.json)"),
        )
        if not path:
            return None
        try:
            target = self.store.export(uid, path)
        except GachaStoreError as exc:
            self.status.setText(_tr("导出失败：", "Export failed: ") + str(exc))
            return None
        self.status.setText(_tr("已导出 {name}", "Exported {name}").format(name=Path(target).name))
        return target

    def remove_records(self):
        uid = self.current_uid()
        if not uid:
            return False
        answer = QMessageBox.question(
            self, _tr("删除本机记录", "Delete local records"),
            _tr("确定删除账号 {uid} 的本机抽卡记录吗？不会影响游戏内数据。",
                "Delete local gacha records for account {uid}? In-game data is not affected.").format(uid=uid),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return False
        try:
            removed = self.store.delete(uid)
        except GachaStoreError:
            self.status.setText(_tr("删除失败：请检查文件权限。", "Delete failed: check file permissions."))
            return False
        self._refresh_accounts("")
        self.refresh()
        if removed:
            self.status.setText(_tr("已删除该账号的本机抽卡记录。", "Local gacha records for that account were deleted."))
        return removed
