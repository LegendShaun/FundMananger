from PySide6.QtCore import QDate
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox,
                               QFormLayout, QLabel, QLineEdit, QVBoxLayout)

from fund_store import holding_amounts, round_shares
from ui_common import ISO_DATE, attempt, date_editor, iso


class InitialHoldingForm(QDialog):
    def __init__(self, parent, fund_label, platforms, save, *, allow_skip=False, existing=None):
        super().__init__(parent)
        self.setWindowTitle("编辑初始持仓" if existing is not None else "录入初始持仓")
        self.setMinimumWidth(460)
        self.save = save
        layout = QVBoxLayout(self)
        title = QLabel(fund_label)
        title.setWordWrap(True)
        title.setObjectName("heading")
        layout.addWidget(title)

        self.platform = QComboBox()
        self.platform.setEditable(True)
        self.platform.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.platform.addItems(platforms)
        self.platform.setCurrentIndex(-1)
        self.platform.lineEdit().setPlaceholderText("选择已有平台，或输入新平台名称")
        self.day = date_editor(existing["day"] if existing is not None else None)
        self.day.setMaximumDate(QDate.fromString(iso(), ISO_DATE))
        self.shares, self.cost, self.average = QLineEdit(), QLineEdit(), QLineEdit()
        self.amount_fields = (self.shares, self.cost, self.average)
        if existing is not None:
            self.platform.setEditable(False)
            self.platform.setCurrentIndex(self.platform.findText(existing["platform"]))
            self.platform.setEnabled(False)
            self.shares.setText(str(round_shares(existing["shares"])))
            self.cost.setText(existing["cost"])

        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        for label, editor in (
            ("销售平台", self.platform),
            ("持仓起始日期", self.day),
            ("持有份额（份）", self.shares),
            ("持仓成本（元）", self.cost),
            ("持仓单价（元／份）", self.average),
        ):
            form.addRow(label, editor)
        layout.addLayout(form)
        hint = QLabel("持有份额、持仓成本、持仓单价填任意两项即可。")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        for editor in self.amount_fields:
            editor.textChanged.connect(self.preview_amounts)
        self.preview_amounts()

        controls = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        controls.button(QDialogButtonBox.StandardButton.Save).setText("保存")
        controls.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        controls.accepted.connect(self.accept)
        controls.rejected.connect(self.reject)
        if allow_skip:
            skip = controls.addButton("仅保存基金档案", QDialogButtonBox.ButtonRole.ActionRole)
            skip.clicked.connect(self.save_without_holding)
        layout.addWidget(controls)
        (self.shares if existing is not None else self.platform).setFocus()

    def entered_amounts(self):
        return tuple(editor.text().strip() for editor in self.amount_fields)

    def preview_amounts(self):
        for editor in self.amount_fields:
            editor.setPlaceholderText("")
        entered = self.entered_amounts()
        if entered.count("") != 1:
            return
        try:
            computed = holding_amounts(*entered)
        except (ValueError, ArithmeticError):
            return
        missing = entered.index("")
        self.amount_fields[missing].setPlaceholderText(f"自动计算：{computed[missing]}")

    def accept(self):
        holding = (
            self.platform.currentText().strip(),
            self.day.date().toString(ISO_DATE),
            *self.entered_amounts(),
        )
        def save_holding():
            if holding[1] > iso():
                raise ValueError("持仓起始日期不能晚于今天，请检查年份。")
            self.save([holding])

        attempt(self, save_holding, super().accept)

    def save_without_holding(self):
        attempt(self, lambda: self.save([]), super().accept)

