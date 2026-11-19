from decimal import Decimal

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QComboBox, QDialog, QDialogButtonBox, QFormLayout, QLabel, QLineEdit

from fund_store import round_shares
from simulation import correction_amounts, subscription_fee
from ui_common import ISO_DATE, attempt, date_editor

AMOUNTS = {"amount": "实际投入", "nav": "申购日单位净值", "shares": "确认份额"}


class CorrectionForm(QDialog):
    def __init__(self, parent, record, local_nav, fetch_nav, save):
        super().__init__(parent)
        self.setWindowTitle("修正模拟定投记录")
        self.setMinimumWidth(510)
        self.record, self.local_nav, self.fetch_nav, self.save = record, local_nav, fetch_nav, save
        self.changed_amounts = False
        self.lookup_revision = 0
        self.active = True

        form = QFormLayout(self)
        self.platform = QLineEdit(record["platform"])
        self.day = date_editor(record["actual_day"])
        self.confirmed = date_editor(record["actual_confirmation"])
        form.addRow("实际平台", self.platform)
        form.addRow("实际申购日期", self.day)
        form.addRow("实际确认日期", self.confirmed)
        self.nav_status = QLabel()
        self.nav_status.setWordWrap(True)
        self.nav_status.hide()
        form.addRow(self.nav_status)

        self.target = QComboBox()
        for key in ("shares", "amount", "nav"):
            self.target.addItem(AMOUNTS[key], key)
        form.addRow("自动推算", self.target)
        self.amounts = {}
        for key, label in AMOUNTS.items():
            current = record["amount"] if key == "amount" else record[f"actual_{key}"]
            editor = QLineEdit(str(round_shares(current)) if key == "shares" else current)
            editor.setReadOnly(key == "shares")
            self.amounts[key] = editor
            form.addRow(label, editor)
            editor.textEdited.connect(lambda _, edited=key: self.amount_edited(edited))

        self.fee = QLineEdit()
        self.fee.setPlaceholderText(f'按计划计算：{record["actual_fee"]}')
        estimated = subscription_fee(record["amount"], record["rate"], record["discount"], record["fixed_fee"])
        if Decimal(record["actual_fee"]) != estimated:
            self.fee.setText(record["actual_fee"])
        form.addRow("实际申购费（可留空）", self.fee)

        self.trade_result = QComboBox()
        self.trade_result.addItem("已确认", False)
        self.trade_result.addItem("未成交", True)
        self.trade_result.setCurrentIndex(int(bool(record["failed"])))
        form.addRow("成交结果", self.trade_result)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("保存")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

        self.nav_retry = QTimer(self)
        self.nav_retry.setSingleShot(True)
        self.nav_retry.setInterval(250)
        self.nav_retry.timeout.connect(self.request_nav)
        self.finished.connect(self.close_lookup)
        self.target.currentIndexChanged.connect(self.change_target)
        self.fee.textEdited.connect(self.recalculate)
        self.day.dateChanged.connect(self.change_day)

    def calculate(self):
        target = self.target.currentData()
        inputs = ["" if key == target else editor.text().strip() for key, editor in self.amounts.items()]
        fee = self.fee.text().strip() or self.record["fixed_fee"]
        return correction_amounts(*inputs, rate=self.record["rate"], discount=self.record["discount"],
                                  fixed_fee=fee)

    def recalculate(self):
        self.changed_amounts = True
        target = self.target.currentData()
        try:
            result = self.calculate()
        except (ValueError, ArithmeticError):
            self.amounts[target].clear()
            self.fee.setPlaceholderText("留空按计划计算")
            return
        self.amounts[target].setText(str(result[tuple(AMOUNTS).index(target)]))
        self.fee.setPlaceholderText(f"按计划计算：{result[3]}")

    def change_target(self):
        target = self.target.currentData()
        for key, editor in self.amounts.items():
            editor.setReadOnly(key == target)
        if target == "nav":
            self.lookup_revision += 1
            self.nav_retry.stop()
            self.show_nav_status("用实际投入和确认份额推算申购日净值")
        self.recalculate()

    def amount_edited(self, key):
        if key == "nav":
            self.lookup_revision += 1
            self.nav_retry.stop()
            self.show_nav_status("已手动填写申购日净值")
        self.recalculate()

    def change_day(self):
        self.lookup_revision += 1
        self.nav_retry.stop()
        self.target.setCurrentIndex(self.target.findData("shares"))
        self.amounts["nav"].clear()
        self.recalculate()
        day = self.day.date().toString(ISO_DATE)
        cached = self.local_nav(day)
        if cached is not None:
            self.apply_nav(cached, "已载入申购日净值")
        else:
            self.show_nav_status("正在查找该日净值，也可手动填写")
            self.request_nav()

    def show_nav_status(self, message):
        self.nav_status.setText(message)
        self.nav_status.show()

    def apply_nav(self, nav, message):
        self.amounts["nav"].setText(str(nav))
        self.show_nav_status(message)
        self.recalculate()

    def request_nav(self):
        revision = self.lookup_revision
        day = self.day.date().toString(ISO_DATE)

        def done(nav, error):
            if not self.active or revision != self.lookup_revision:
                return
            if nav is None:
                self.show_nav_status(error or "该日暂无可用净值，请核对后手动填写")
            else:
                self.apply_nav(nav, "已查询到申购日净值")

        if not self.fetch_nav(day, done):
            self.nav_retry.start()

    def close_lookup(self):
        self.active = False
        self.nav_retry.stop()

    def accept(self):
        def save():
            if self.changed_amounts:
                amount, nav, shares, fee = self.calculate()
            else:
                amount, nav, shares, fee = (self.record[key] for key in
                                            ("amount", "actual_nav", "actual_shares", "actual_fee"))
            self.save(dict(platform=self.platform.text().strip(), day=self.day.date().toString(ISO_DATE),
                           confirmed=self.confirmed.date().toString(ISO_DATE), amount=amount, nav=nav,
                           shares=shares, fee=fee, failed=self.trade_result.currentData()))
        attempt(self, save, super().accept)

