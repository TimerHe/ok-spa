"""Player-facing review of pending charge records.

The dialog only reads and archives what :mod:`src.pending_charges` persisted.
Archiving one record requires an explicit confirmation; there is no bulk
clear.  While a task is running the archive controls stay locked so the GUI
cannot race the runner's own settle/begin transitions.
"""
from __future__ import annotations

import json
from datetime import datetime

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QLineEdit, QScrollArea, QVBoxLayout, QWidget,
)

from ok.ui.qt.kit import Button, Card, Label
from ok.ui.qt.kit.theme import theme
from src.pending_charges import (PendingChargeError, PendingChargeLedger,
                                 default_ledger)
from src.ui_dialogs import confirm_dialog as _confirm_dialog
from src.ui_text import tr as _tr

_KIND_LABELS = {
    "partner_gift": ("同谋赠礼", "Partner gift"),
    "gift_purchase": ("礼物补买", "Gift restock"),
    "training": ("历练领奖", "Training claim"),
    "activity_reward": ("活动领奖", "Activity claim"),
    "coffee": ("咖啡领取", "Coffee claim"),
    "red_vine": ("红藤领奖", "Red vine claim"),
    "daily_roam": ("日常漫游领奖", "Daily roam reward"),
    "daily_pass": ("日常行令领奖", "Daily pass reward"),
    "daily_plan": ("日常阶段礼领奖", "Daily stage-plan reward"),
    "daily_signin": ("日常开幕签到领奖", "Daily sign-in reward"),
    "daily_mail": ("日常邮件领取", "Daily mailbox claim"),
    "fourteen_day_forecast": ("日常十四日推演领奖", "Daily fourteen-day forecast claim"),
}
_TASK_LABELS = {
    "training": ("自动日常（历练步骤）、自动历练", "Auto Daily (training step), Auto Training"),
    "daily_roam": ("自动日常（城中漫游）", "Auto Daily (roam activity)"),
    "daily_pass": ("自动日常（侦探行令）", "Auto Daily (battle pass)"),
    "daily_plan": ("自动日常（阶段计划）", "Auto Daily (stage plan)"),
    "daily_signin": ("自动日常（开幕签到）", "Auto Daily (sign-in)"),
    "daily_mail": ("自动日常（邮件）", "Auto Daily (mailbox)"),
    "fourteen_day_forecast": ("自动日常（十四日推演）", "Auto Daily (fourteen-day forecast)"),
}
_MODE_LABELS = {
    "until_empty": ("刷到体力不足", "Until stamina runs out"),
    "fixed": ("固定轮数", "Fixed number of runs"),
    "daily": ("日常营业", "Daily"),
    "fast": ("速刷", "Fast"),
    "peak": ("峰值营业", "Peak"),
}


def _pick(zh: str, en: str) -> str:
    return _tr(zh, en)


def format_record_time(ts_value, iso_value: str = "") -> str:
    try:
        if ts_value is not None:
            moment = datetime.fromtimestamp(float(ts_value)).astimezone()
        else:
            moment = datetime.fromisoformat(str(iso_value)).astimezone()
        return moment.strftime("%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError, OverflowError, OSError):
        return str(iso_value or "")


def _kind_text(kind: str) -> str:
    zh, en = _KIND_LABELS.get(kind, (kind, kind))
    return _pick(zh, en) if zh != en else kind


def _tasks_text(record: dict) -> str:
    zh, en = _TASK_LABELS.get(record.get("kind"), ("", ""))
    if zh:
        return _pick(zh, en)
    return str(record.get("task") or "—")


def _detail_dict(record: dict) -> dict:
    for key in ("detail", "expected"):
        value = record.get(key)
        if isinstance(value, dict):
            return value
    return {}


def charge_summary(record: dict) -> str:
    """One-line human summary of the planned charge (no secrets involved)."""
    detail = _detail_dict(record)
    parts: list[str] = []
    if record.get("kind") in {"partner_gift", "gift_purchase"}:
        parts.append(f"{detail.get('partner', '—')} · {detail.get('item', '—')} × 1")
        if detail.get("price"):
            price = detail["price"]
            parts.append(_pick(f"{price} 古董币", f"{price} Antique Coins"))
    # Early activity records used a shared kind and a zero-based level.
    if record.get("kind") == "activity_reward" and "fast" in detail:
        detail = dict(detail, mode="peak" if detail.get("peak") else "fast" if detail["fast"] else "daily")
        if type(detail.get("level")) is int and not detail.get("peak"):
            detail["level"] += 1
        else:
            detail["level"] = None
    attempt, limit = detail.get("attempt"), detail.get("limit")
    if attempt and limit:
        parts.append(_pick(f"本次第 {attempt}/{limit} 次", f"Claim {attempt}/{limit}"))
    if detail.get("travel_passes") is not None:
        passes, balance = detail["travel_passes"], detail.get("balance", "—")
        parts.append(_pick(f"{passes} 行程，领取前 {balance}/300",
                           f"{passes} travel passes, balance {balance}/300"))
    if detail.get("level"):
        parts.append(_pick(f"第 {detail['level']} 关", f"Level {detail['level']}"))
    if detail.get("round"):
        parts.append(_pick(f"第 {detail['round']} 局", f"Round {detail['round']}"))
    if record.get("kind") == "coffee" or "fast" in detail:
        parts.append(_pick("消耗以游戏结算页为准", "Check the price in game"))
    if detail.get("dungeon"):
        parts.append(str(detail["dungeon"]))
    mode = detail.get("mode")
    if mode:
        zh, en = _MODE_LABELS.get(str(mode), (str(mode), str(mode)))
        parts.append(_pick(zh, en) if zh != en else str(mode))
    runs = detail.get("runs")
    points = detail.get("points")
    doubled = detail.get("doubled")
    if runs is not None and points is not None:
        rate = "2×" if doubled else "1×"
        parts.append(_pick(
            f"{int(runs)} 场 × {rate} = {int(points)} 精力",
            f"{int(runs)} run(s) × {rate} = {int(points)} stamina",
        ))
    return " · ".join(parts) if parts else _kind_text(str(record.get("kind") or ""))


def pending_title(record: dict) -> str:
    return f"{_kind_text(str(record.get('kind') or ''))} · {record.get('id', '')}"


def pending_lines(record: dict) -> list[str]:
    detail = _detail_dict(record)
    lines = [
        _pick(
            f"记录时间：{format_record_time(record.get('created_ts'), str(record.get('created_at') or ''))}",
            f"Recorded: {format_record_time(record.get('created_ts'), str(record.get('created_at') or ''))}",
        ),
        _pick(f"计划扣费：{charge_summary(record)}", f"Planned charge: {charge_summary(record)}"),
    ]
    verified = detail.get("energy_verified")
    before = detail.get("energy_before")
    if verified is not None and before is not None:
        lines.append(_pick(
            f"领奖前核实精力：{verified}/240（进入前读数 {before}）",
            f"Stamina verified before the claim: {verified}/240 (earlier reading {before})",
        ))
    elif verified is not None:
        lines.append(_pick(
            f"领奖前核实精力：{verified}/240",
            f"Stamina verified before the claim: {verified}/240",
        ))
    if record.get("phase") == "dispatched":
        lines.append(_pick(
            "状态：已发送领取点击，但尚未收到能核验的回执。",
            "State: the claim click was sent, but no verifiable receipt has arrived.",
        ))
    else:
        lines.append(_pick(
            "状态：正在准备发送（点击可能已经发生，请以游戏内记录为准）。",
            "State: preparing to send (the click may already have happened; trust the in-game records).",
        ))
    lines.append(_pick(f"受影响的任务：{_tasks_text(record)}",
                       f"Affected tasks: {_tasks_text(record)}"))
    return lines


def archived_lines(record: dict) -> list[str]:
    resolution = record.get("resolution")
    if resolution == "confirmed":
        label = _pick("回执已核验，自动归档", "Receipt verified — archived automatically")
    else:
        label = _pick("玩家核对后归档", "Archived after player verification")
    when = format_record_time(record.get("archived_ts"), str(record.get("archived_at") or ""))
    lines = [
        f"{record.get('id', '')} · {_kind_text(str(record.get('kind') or ''))} · {label}",
        f"{_pick('记录时间', 'Recorded')}: {format_record_time(record.get('created_ts'), str(record.get('created_at') or ''))} · "
        f"{_pick('归档时间', 'Archived')}: {when}",
        _pick(f"原计划：{charge_summary(record)}", f"Original plan: {charge_summary(record)}"),
    ]
    note = str(record.get("user_note") or "").strip()
    if note:
        lines.append(_pick(f"核对备注：{note}", f"Review note: {note}"))
    return lines


def _executor_running() -> bool:
    """Return True when a task may be changing the ledger; unknown is busy.

    Trigger tasks are armed pollers: the executor sets ``task.running`` for
    every short poll, even when the poll does nothing. Treating those leases
    as a running task keeps the archive buttons disabled almost permanently.
    Ledger writers are one-time tasks (or MCP runs whose task is not in
    ``trigger_tasks``), so ignore only trigger-task polling leases.
    """
    try:
        from ok import og

        executor = getattr(og, "executor", None)
        if executor is None:
            return False
        triggers = tuple(getattr(executor, "trigger_tasks", None) or ())
        current = getattr(executor, "current_task", None)
        if (current is not None and getattr(current, "running", False)
                and not any(current is task for task in triggers)):
            return True
        for task in getattr(executor, "onetime_tasks", None) or ():
            if getattr(task, "running", False):
                return True
        return False
    except Exception:
        return True


class PendingReviewDialog(QDialog):
    """List pending charge records and archive them one at a time."""

    records_changed = Signal()

    def __init__(self, parent=None, *, ledger: PendingChargeLedger | None = None,
                 running_provider=None):
        super().__init__(parent)
        theme.install(self)
        self.ledger = ledger if ledger is not None else default_ledger()
        self._running_provider = running_provider or _executor_running
        self.snapshot = None
        self.archive_buttons: dict[str, Button] = {}
        self.note_edits: dict[str, QLineEdit] = {}
        self.setObjectName("pendingChargeDialog")
        self.setWindowTitle(_tr("待核记录", "Pending charge records"))
        self.resize(760, 600)
        self._build_ui()
        self.reload()

    # -- construction ---------------------------------------------------------
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(10)
        root.addWidget(Label(
            _tr("待核扣费记录", "Pending charge records"), "title", self, word_wrap=True))
        self.intro_label = Label(
            _tr(
                "以下操作已记录在磁盘上，但还没有收到能确认的领奖回执。为防止重复扣费，"
                "同一类别的后续领取会暂停，其他类别照常执行。请进入游戏核对余额与奖励，确认后逐条归档；"
                "归档只解除该条阻断，不会补记或恢复预算，也不会删除原记录。",
                "These operations are on disk without a verifiable reward receipt. To avoid "
                "charging twice, later claims of the same category pause while other categories keep working. "
                "Check balances and rewards in the "
                "game, then archive each record separately. Archiving only clears that block; "
                "it does not restore the budget or delete the original record.",
            ),
            "secondary", self, word_wrap=True,
        )
        root.addWidget(self.intro_label)
        self.status_label = Label("", "body", self, word_wrap=True)
        self.status_label.setObjectName("pendingReviewStatus")
        root.addWidget(self.status_label)

        self.scroll = QScrollArea(self)
        self.scroll.setObjectName("pendingReviewScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.host = QWidget(self.scroll)
        self.host.setObjectName("pendingReviewHost")
        self.list_layout = QVBoxLayout(self.host)
        self.list_layout.setContentsMargins(0, 0, 4, 0)
        self.list_layout.setSpacing(10)
        self.scroll.setWidget(self.host)
        root.addWidget(self.scroll, 1)

        footer = QHBoxLayout()
        footer.addStretch(1)
        self.refresh_button = Button(
            _tr("刷新", "Refresh"), variant="subtle", size="small", parent=self)
        self.refresh_button.setObjectName("pendingReviewRefresh")
        self.refresh_button.clicked.connect(self.reload)
        self.close_button = Button(
            _tr("关闭", "Close"), variant="secondary", size="small", parent=self)
        self.close_button.setObjectName("pendingReviewClose")
        self.close_button.clicked.connect(self.accept)
        footer.addWidget(self.refresh_button)
        footer.addWidget(self.close_button)
        root.addLayout(footer)

    # -- data -----------------------------------------------------------------
    def _clear_list(self) -> None:
        self.archive_buttons.clear()
        self.note_edits.clear()
        while self.list_layout.count():
            item = self.list_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

    def reload(self) -> None:
        self.snapshot = self.ledger.snapshot()
        self._clear_list()
        host = self.host
        running = self._is_running()

        if self.snapshot.corrupt:
            warning = _pick(
                "待核记录文件无法安全读取，所有领取步骤已暂停。请修复或恢复该文件，"
                "不要直接删除它。",
                "The pending-record file cannot be read safely, so every claim step is paused. "
                "Repair or restore that file; do not delete it.",
            )
            text = f"{warning}\n{self.snapshot.error}"
            if self.snapshot.backup:
                text += "\n" + _pick(
                    f"已保留副本：{self.snapshot.backup}", f"Preserved copy: {self.snapshot.backup}")
            warning_label = Label(text, "strong", host, word_wrap=True)
            warning_label.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse)
            warning_label.setObjectName("pendingReviewCorrupt")
            self.list_layout.addWidget(warning_label)

        if self.snapshot.pending:
            self.list_layout.addWidget(Label(
                _pick(f"待核对（{len(self.snapshot.pending)}）",
                      f"Awaiting review ({len(self.snapshot.pending)})"),
                "strong", host, word_wrap=True,
            ))
            for record in self.snapshot.pending:
                self.list_layout.addWidget(self._pending_card(record, running))
        elif not self.snapshot.corrupt:
            self.list_layout.addWidget(Label(
                _pick("当前没有待核记录。", "There are no pending charge records."),
                "secondary", host, word_wrap=True,
            ))

        if self.snapshot.archives:
            self.list_layout.addWidget(Label(
                _pick(f"已归档记录（{len(self.snapshot.archives)}）",
                      f"Archived records ({len(self.snapshot.archives)})"),
                "strong", host, word_wrap=True,
            ))
            ordered = sorted(self.snapshot.archives,
                             key=lambda item: float(item.get("archived_ts") or 0), reverse=True)
            for archived in ordered[:50]:
                item = Label("\n".join(archived_lines(archived)), "secondary", host, word_wrap=True)
                item.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                self.list_layout.addWidget(item)
            if len(ordered) > 50:
                self.list_layout.addWidget(Label(
                    _pick("仅显示最近 50 条；完整记录保存在待核记录文件中。",
                          "Only the latest 50 are shown; the full ledger stays in the pending-record file."),
                    "secondary", host, word_wrap=True,
                ))
        self.list_layout.addStretch(1)

    def _pending_card(self, record: dict, running: bool) -> Card:
        card = Card(self.host, look="inset")
        card.setObjectName(f"pendingRecord_{record.get('id', '')}")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(6)
        layout.addWidget(Label(pending_title(record), "strong", card, word_wrap=True))
        body = Label("\n".join(pending_lines(record)), "body", card, word_wrap=True)
        body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(body)

        note = QLineEdit(card)
        note.setObjectName(f"pendingNote_{record.get('id', '')}")
        note.setPlaceholderText(_tr(
            "核对备注（可选），例如：游戏内精力已减少 60，奖励已到账",
            "Review note (optional), e.g. stamina fell by 60 and the rewards arrived",
        ))
        note.setMaxLength(500)
        layout.addWidget(note)
        self.note_edits[str(record.get("id"))] = note

        row = QHBoxLayout()
        row.addStretch(1)
        button = Button(
            _tr("核对完成，归档此记录", "Verified in game — archive this record"),
            variant="secondary", size="small", parent=card,
        )
        button.setObjectName(f"pendingArchive_{record.get('id', '')}")
        button.setToolTip("")
        if running:
            button.setEnabled(False)
            archive_help = _tr(
                "任务运行期间不能归档；请先停止任务后重试。",
                "Records cannot be archived while a task is running; stop it and try again.",
            )
        else:
            archive_help = _tr(
                "仅在进入游戏核对精力与奖励后使用。归档只解除此条记录的阻断。",
                "Use only after checking stamina and rewards in the game. This clears only this record's block.",
            )
            record_id = str(record.get("id"))
            button.clicked.connect(
                lambda _checked=False, rid=record_id, edit=note: self._on_archive(rid, edit.text()))
        button.setAccessibleName(f"{button.text()}. {archive_help}")
        self.archive_buttons[str(record.get("id"))] = button
        row.addWidget(button)
        layout.addLayout(row)
        return card

    def _is_running(self) -> bool:
        try:
            return bool(self._running_provider())
        except Exception:
            return True

    def _on_archive(self, record_id: str, note: str) -> None:
        if self._is_running():
            self.status_label.setText(_tr(
                "任务仍在运行，不能归档；请先停止任务后重试。",
                "A task is still running; stop it before archiving.",
            ))
            return
        if not _confirm_dialog(
            self,
            _tr("归档待核记录", "Archive pending record"),
            _tr(
                f"确认已在游戏内核对记录 {record_id} 对应的余额与奖励？\n"
                "归档只解除这一条记录的阻断：不会补记、不会恢复预算，也不会删除原记录。",
                f"Confirm you checked the balance and rewards for record {record_id} in the game?\n"
                "Archiving clears only this record's block: nothing is re-credited, restored to "
                "the budget, or deleted from the archive.",
            ),
            _tr("已核对，归档此记录", "Verified — archive this record"),
        ):
            return
        try:
            archived = self.ledger.archive_manually(record_id, note=note)
        except PendingChargeError as exc:
            self.status_label.setText(_pick(f"归档失败：{exc}", f"Archive failed: {exc}"))
            return
        if archived:
            message = _pick(
                "已归档该条记录。原记录保留在“已归档记录”中。",
                "Record archived. The original stays under Archived records.",
            )
            self.records_changed.emit()
        else:
            message = _pick(
                "该记录已不在待核列表中（可能已自动归档）。",
                "That record is no longer pending (it may have been archived automatically).",
            )
        self.reload()
        self.status_label.setText(message)


def open_pending_review(parent=None, *, ledger: PendingChargeLedger | None = None,
                        running_provider=None) -> PendingReviewDialog:
    dialog = PendingReviewDialog(parent, ledger=ledger, running_provider=running_provider)
    dialog.exec()
    return dialog
