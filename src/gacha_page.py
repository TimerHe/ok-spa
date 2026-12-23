"""Read-only visual analysis of locally stored Silver Palace gacha records."""
from __future__ import annotations

import json
from pathlib import Path

from PySide6.QtCore import Qt, QStandardPaths, QThread, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QComboBox, QFileDialog, QHBoxLayout, QHeaderView,
    QMessageBox, QSizePolicy, QTableWidget, QTableWidgetItem, QVBoxLayout,
    QWidget,
)

from ok.ui.qt.kit import Button, Card, Label
from ok.ui.qt.widget.CustomTab import CustomTab

from src import gacha_analysis
from src.gacha_store import GachaStore, GachaStoreError
from src.silver_gacha_api import SilverGachaError, sync_all
from src.ui_text import tr as _tr

UNKNOWN = "—"

_POOL_COLUMNS = (
    ("卡池", "Pool"),
    ("抽数", "Pulls"),
    ("五星", "5★"),
    ("其中UP", "UP 5★"),
    ("四星", "4★"),
    ("当前垫抽", "Current pity"),
    ("平均出金", "Avg pulls / 5★"),
)
_EVENT_COLUMNS = (
    ("时间", "Time"),
    ("卡池", "Pool"),
    ("角色 / 动机", "Character / Motive"),
    ("类型", "Type"),
    ("结果", "Result"),
    ("出金间隔", "Pulls since last 5★"),
    ("UP 间隔", "Pulls since last UP"),
)


def _number(value) -> str:
    if value is None:
        return UNKNOWN
    return f"{float(value):.2f}"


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
        self._build_ui()
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.shutdown)

    # -- construction ---------------------------------------------------------
    def _stat_card(self, caption: str) -> tuple[Card, Label]:
        card = Card(self.content)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(2)
        caption_label = Label(caption, "caption", card)
        value_label = Label(UNKNOWN, "display", card)
        layout.addWidget(caption_label)
        layout.addWidget(value_label)
        return card, value_label

    def _table(self, parent, name: str, columns: tuple) -> QTableWidget:
        table = QTableWidget(0, len(columns), parent)
        table.setObjectName(name)
        table.setHorizontalHeaderLabels([_tr(zh, en) for zh, en in columns])
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.verticalHeader().setVisible(False)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        table.horizontalHeader().setStretchLastSection(True)
        return table

    def _build_ui(self) -> None:
        self.content = QWidget(self.view)
        self.content.setObjectName("gachaContent")
        self.content.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.vBoxLayout.addWidget(self.content, 1)
        root = QVBoxLayout(self.content)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        root.addWidget(Label(_tr("抽卡分析", "Gacha Analysis"), "title", self.content))
        intro = Label(
            _tr(
                "从《白银之城》国服客户端已登录的账号读取「破幕记录」，也可导入已有的 JSON 记录。"
                "统计只根据已有记录计算：不会估算抽卡概率，也不会把缺失的历史当成 0 垫抽。"
                "记录仅保存在本机，同步只在你点击按钮后进行；本页不会操作游戏。",
                "Reads the in-game Break Records for the signed-in China mainland Windows client, "
                "or imports an existing JSON export. All figures come from recorded history only: "
                "no drop probabilities are estimated, and missing earlier history is never treated "
                "as zero pity. Records stay on this PC, and syncing starts only when you click.",
            ),
            "secondary", self.content, word_wrap=True,
        )
        intro.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        root.addWidget(intro)

        controls = QWidget(self.content)
        bar = QHBoxLayout(controls)
        bar.setContentsMargins(0, 0, 0, 0)
        bar.setSpacing(8)
        bar.addWidget(Label(_tr("账号", "Account"), "secondary", controls))
        self.account_box = QComboBox(controls)
        self.account_box.setObjectName("gachaAccount")
        self.account_box.setMinimumWidth(170)
        self.account_box.currentIndexChanged.connect(self._on_account_changed)
        bar.addWidget(self.account_box)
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
        for button in (self.sync_button, self.import_button, self.export_button, self.remove_button):
            bar.addWidget(button)
        bar.addStretch(1)
        root.addWidget(controls)

        self.status = Label(
            _tr(
                "尚未读取本机记录。可同步官方记录，或导入 NekoGame / UIGF 风格的 JSON。",
                "No local records loaded yet. Sync official records or import NekoGame / UIGF-style JSON.",
            ),
            "secondary", self.content, word_wrap=True,
        )
        self.status.setObjectName("gachaStatus")
        root.addWidget(self.status)

        stats_row = QWidget(self.content)
        stats_layout = QHBoxLayout(stats_row)
        stats_layout.setContentsMargins(0, 0, 0, 0)
        stats_layout.setSpacing(8)
        card, self.total_label = self._stat_card(_tr("总抽数", "Total pulls"))
        stats_layout.addWidget(card, 1)
        card, self.five_label = self._stat_card(_tr("五星", "5★ pulls"))
        stats_layout.addWidget(card, 1)
        card, self.average_label = self._stat_card(_tr("平均出金抽数", "Avg pulls per 5★"))
        stats_layout.addWidget(card, 1)
        card, self.average_up_label = self._stat_card(_tr("平均UP抽数", "Avg pulls per UP 5★"))
        stats_layout.addWidget(card, 1)
        self.limited_caption = Label(_tr("限定 UP 率", "Limited UP rate"), "caption", self.content)
        card = Card(self.content)
        limited_layout = QVBoxLayout(card)
        limited_layout.setContentsMargins(12, 8, 12, 8)
        limited_layout.setSpacing(2)
        limited_layout.addWidget(self.limited_caption)
        self.limited_label = Label(UNKNOWN, "display", card)
        limited_layout.addWidget(self.limited_label)
        stats_layout.addWidget(card, 1)
        root.addWidget(stats_row)

        self.pools_title = Label(_tr("各卡池统计", "Stats by pool"), "subtitle", self.content)
        root.addWidget(self.pools_title)
        self.pool_card = Card(self.content)
        pool_layout = QVBoxLayout(self.pool_card)
        pool_layout.setContentsMargins(8, 8, 8, 8)
        self.pool_table = self._table(self.pool_card, "gachaPoolTable", _POOL_COLUMNS)
        self.pool_table.setMinimumHeight(170)
        pool_layout.addWidget(self.pool_table)
        root.addWidget(self.pool_card)

        self.events_title = Label(_tr("五星明细", "5★ history"), "subtitle", self.content)
        root.addWidget(self.events_title)
        self.event_card = Card(self.content)
        self.event_card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        event_layout = QVBoxLayout(self.event_card)
        event_layout.setContentsMargins(8, 8, 8, 8)
        self.event_table = self._table(self.event_card, "gachaEventTable", _EVENT_COLUMNS)
        self.event_table.setMinimumHeight(135)
        event_layout.addWidget(self.event_table, 1)
        root.addWidget(self.event_card, 1)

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
            "caption", self.content, word_wrap=True,
        )
        self.footnote.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        root.addWidget(self.footnote)

    # -- data / rendering -----------------------------------------------------
    def _fill_table(self, table: QTableWidget, rows: list[list[str]]) -> None:
        table.setRowCount(0)
        table.setRowCount(len(rows))
        for row_index, row in enumerate(rows):
            for column, text in enumerate(row):
                item = QTableWidgetItem(str(text))
                item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                if column:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                table.setItem(row_index, column, item)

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
        records: list[dict] = []
        error = ""
        if uid:
            try:
                records = self.store.load(uid)
            except GachaStoreError as exc:
                error = str(exc)
        self._render(gacha_analysis.summarise(records))
        self._loaded = True
        if error:
            self.status.setText(error)
        elif not uid:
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
        self._fill_table(self.pool_table, display_pool_rows(summary))
        self._fill_table(self.event_table, display_event_rows(summary))
        has_records = bool(summary["total_pulls"])
        self.export_button.setEnabled(has_records and self._sync_worker is None)
        self.remove_button.setEnabled(bool(self.current_uid()) and self._sync_worker is None)
        self.import_button.setEnabled(self._sync_worker is None)

    def showEvent(self, event):  # noqa: N802 - Qt override
        super().showEvent(event)
        if not self._loaded:
            self._refresh_accounts()
            self.refresh()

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
