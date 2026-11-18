from PySide6.QtCore import QDate
from PySide6.QtWidgets import (QComboBox, QDateEdit, QDialog, QDialogButtonBox,
                               QFormLayout, QLabel, QLineEdit, QVBoxLayout)

from ui_common import attempt, iso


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
        day = existing["day"] if existing is not None else iso()
        self.day = QDateEdit(QDate.fromString(day, "yyyy-MM-dd"))
        self.day.setCalendarPopup(True)
        self.day.setDisplayFormat("yyyy-MM-dd")
        self.shares, self.cost, self.average = QLineEdit(), QLineEdit(), QLineEdit()
        self.average.setPlaceholderText("可留空，按持仓成本 ÷ 持有份额计算")
        if existing is not None:
            self.platform.setEditable(False)
            self.platform.setCurrentIndex(self.platform.findText(existing["platform"]))
            self.platform.setEnabled(False)
            self.shares.setText(existing["shares"])
            self.cost.setText(existing["cost"])

        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        for label, editor in (
            ("销售平台", self.platform),
            ("持仓起始日期", self.day),
            ("持有份额（份）", self.shares),
            ("持仓成本（元）", self.cost),
            ("平均成本（元／份）", self.average),
        ):
            form.addRow(label, editor)
        layout.addLayout(form)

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

    def accept(self):
        holding = (
            self.platform.currentText().strip(),
            self.day.date().toString("yyyy-MM-dd"),
            self.shares.text().strip(),
            self.cost.text().strip(),
            self.average.text().strip(),
        )
        attempt(self, lambda: self.save([holding]), super().accept)

    def save_without_holding(self):
        attempt(self, lambda: self.save([]), super().accept)

