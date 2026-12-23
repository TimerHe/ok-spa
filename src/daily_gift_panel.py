"""Edit a copy. Commit the complete validated gift plan in one config write."""
from copy import deepcopy

from PySide6.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QPushButton, QSpinBox, QVBoxLayout, QWidget,
)

from ok.ui.qt.kit.theme import theme

from src import gift_plan as plan
from src.ui_text import tr as _tr


def _summary(value):
    n, cost = len(value["rows"]), plan.maximum(value)
    return _tr(f"{n} 位同谋 · 本次最多花费 {cost:,} 古董币",
               f"{n} recipients · Up to {cost:,} Antique Coins this run")


class DailyGiftOptions(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        button = QPushButton(_tr("设置同谋与礼物", "Configure partners and gifts"))
        button.clicked.connect(self._edit)
        layout.addWidget(button)

    def set_config(self, config):
        self.config = config
        value = config.get(plan.PLAN_KEY, plan.defaults())
        self.summary.setText(plan.invalid(value) or _summary(value))

    def _edit(self):
        config = self.config
        value = config.get(plan.PLAN_KEY, plan.defaults())
        dialog = GiftDialog(plan.defaults() if plan.invalid(value) else value, self)
        if dialog.exec() and self.isEnabled() and config is self.config:
            config[plan.PLAN_KEY] = dialog.value
            self.set_config(config)


class GiftDialog(QDialog):
    def __init__(self, value, parent=None):
        super().__init__(parent)
        theme.install(self)
        self.value = deepcopy(value)
        self.rows = self.value["rows"]
        self.setWindowTitle(_tr("同谋赠礼", "Partner gifts"))
        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        layout.addWidget(QLabel(_tr(
            "按名单顺序赠礼，默契达到 10 级跳过。每日目标包含今天已送的份数。",
            "Process in list order. Skip rapport 10. Daily totals include earlier gifts.")))
        columns = QHBoxLayout()
        layout.addLayout(columns)
        left, middle, right = QVBoxLayout(), QVBoxLayout(), QVBoxLayout()
        for column in (left, middle, right):
            columns.addLayout(column)
        self.search = QLineEdit()
        self.search.setPlaceholderText(_tr("搜索同谋或偏好礼物", "Find partner or gift"))
        self.search.textChanged.connect(self._filter)
        left.addWidget(self.search)
        self.names = QListWidget()
        left.addWidget(self.names)
        self._filter("")
        add = QPushButton(_tr("添加到名单 →", "Add to list →"))
        add.clicked.connect(self._add)
        self.names.itemDoubleClicked.connect(self._add)
        left.addWidget(add)
        middle.addWidget(QLabel(_tr("赠礼顺序", "Recipient order")))
        self.queue = QListWidget()
        self.queue.setMaximumWidth(185)
        self.queue.currentRowChanged.connect(self._select)
        middle.addWidget(self.queue)
        buttons = QHBoxLayout()
        middle.addLayout(buttons)
        for text, delta in (("↑", -1), ("↓", 1), (_tr("移除", "Remove"), 0)):
            button = QPushButton(text)
            button.clicked.connect(lambda checked=False, d=delta: self._move(d))
            buttons.addWidget(button)
        self.goal = QSpinBox()
        self.goal.setRange(1, 3)
        self.goal.setPrefix(_tr("每日目标   ", "Daily target   "))
        self.goal.valueChanged.connect(self._change_goal)
        right.addWidget(self.goal)
        right.addWidget(QLabel(_tr("允许的礼物 · 参考价（古董币）", "Allowed gifts · Antique Coins")))
        self.checks = QVBoxLayout()
        right.addLayout(self.checks)
        right.addStretch()
        right.addWidget(QLabel(_tr("蓝礼优先，紫礼和金礼需有爱心标记。\n金礼须为每位同谋单独勾选。",
                                   "Blue first. Purple and gold require a heart.\nAllow gold separately for each partner.")))
        purchase = QHBoxLayout()
        layout.addLayout(purchase)
        self.restock = QCheckBox(_tr("缺货时在内幕交换补买（实验性）", "Restock at Insider Exchange (experimental)"))
        self.restock.setChecked(value["restock"])
        self.budget = QSpinBox()
        self.budget.setPrefix(_tr("本次预算   ", "Run budget   "))
        self.budget.setRange(0, 120000)
        self.budget.setSingleStep(2000)
        self.budget.setValue(value["budget"])
        self.restock.toggled.connect(self._update)
        self.budget.valueChanged.connect(self._update)
        purchase.addWidget(self.restock)
        purchase.addWidget(self.budget)
        self.total = QLabel()
        layout.addWidget(self.total)
        actions = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        actions.accepted.connect(self.accept)
        actions.rejected.connect(self.reject)
        actions.button(QDialogButtonBox.StandardButton.Save).setText(_tr("保存", "Save"))
        actions.button(QDialogButtonBox.StandardButton.Cancel).setText(_tr("取消", "Cancel"))
        layout.addWidget(actions)
        self._reload(0)

    def _filter(self, query):
        self.names.clear()
        self.names.addItems([name for name in plan.PARTNERS
                             if query.strip() in " ".join([name, *plan.options(name)])])
        self.names.setCurrentRow(0)

    def _add(self):
        item = self.names.currentItem()
        if item is None:
            return
        for i, row in enumerate(self.rows):
            if row["name"] == item.text():
                self.queue.setCurrentRow(i)
                return
        self.rows.append(plan.default_row(item.text()))
        self._reload(len(self.rows) - 1)

    def _move(self, delta):
        i = self.queue.currentRow()
        if i < 0 or not 0 <= i + delta < len(self.rows):
            return
        row = self.rows.pop(i)
        if delta:
            self.rows.insert(i + delta, row)
        self._reload(min(i + delta, len(self.rows) - 1))

    def _reload(self, index):
        self.queue.clear()
        self.queue.addItems([row["name"] for row in self.rows])
        self.queue.setCurrentRow(index)
        self.goal.setEnabled(bool(self.rows))
        self._update()

    def _select(self, index):
        while self.checks.count():
            old = self.checks.takeAt(0).widget()
            old.hide()
            old.deleteLater()
        if index < 0:
            return
        row = self.rows[index]
        self.goal.setValue(row["goal"])
        for item in plan.options(row["name"]):
            tier = plan.quality(item)
            label = _tr("蓝色礼物 · 仅背包", "Blue gifts · bag only")
            if tier != plan.BLUE:
                color = _tr("紫", "Purple") if tier == "purple" else _tr("金", "Gold")
                label = f"{color} · {item} · {plan.PRICES[tier]:,}"
            check = QCheckBox(label)
            check.setChecked(item in row["allow"])
            check.toggled.connect(lambda enabled, gift=item: self._toggle(gift, enabled))
            self.checks.addWidget(check)

    def _toggle(self, item, enabled):
        allow = self.rows[self.queue.currentRow()]["allow"]
        if enabled:
            allow.append(item)
        else:
            allow.remove(item)
        self._update()

    def _change_goal(self, goal):
        self.rows[self.queue.currentRow()]["goal"] = goal
        self._update()

    def _update(self):
        self.budget.setEnabled(self.restock.isChecked())
        self.value.update(restock=self.restock.isChecked(), budget=self.budget.value())
        self.total.setText(_summary(self.value))
