from PySide6.QtWidgets import QComboBox, QDialog, QDialogButtonBox, QFormLayout, QLabel, QLineEdit, QSpinBox

from direct_sources import direct_source
from ui_common import ISO_DATE, attempt, date_editor

FREQUENCIES = {"每日": "daily", "每周": "weekly", "每月": "monthly"}
WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


class PlanForm(QDialog):
    def __init__(self, parent, title, values, save, *, start_day=None, fund_code=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(460)
        self.save = save
        self.form = QFormLayout(self)
        self.form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)

        self.inputs = {}
        for key, label, default in (
            ("platform", "购买平台", ""),
            ("amount", "投入金额", ""),
        ):
            self.add_input(key, label, values.get(key, default))

        self.fund_code = fund_code
        self.market_source = QLabel()
        self.form.addRow("行情来源", self.market_source)
        self.inputs["platform"].textChanged.connect(self.update_source)
        self.update_source(self.inputs["platform"].text())

        self.start_day = date_editor(start_day)
        self.form.addRow("生效日期", self.start_day)

        frequency = values.get("frequency", "daily")
        day = values.get("day", 1)
        self.frequency = self.add_options("频率", FREQUENCIES, frequency)
        self.weekday = self.add_options(
            "每周执行日", {label: day for day, label in enumerate(WEEKDAYS, 1)},
            day if frequency == "weekly" else 1,
        )
        self.month_day = self.add_options(
            "每月执行日", {f"{number} 日": number for number in range(1, 32)},
            day if frequency == "monthly" else 1,
        )
        self.month_end = self.add_options(
            "当月没有指定日期", {"月末执行": True, "跳过当月": False}, bool(values.get("month_end", True)),
        )
        self.confirmation_days = QSpinBox()
        self.confirmation_days.setRange(0, 30)
        self.confirmation_days.setPrefix("T+")
        self.confirmation_days.setValue(int(values.get("confirmation_days", 1)))
        self.confirmation_days.setToolTip("以申购日为 T 日，确认周期按基金交易日计算")
        self.form.addRow("份额确认周期（交易日）", self.confirmation_days)
        for key, label, default in (
            ("rate", "原始申购费率（%）", "0"),
            ("discount", "申购折扣（折，10 为原价）", "10"),
            ("fixed_fee", "固定申购费（留空使用外扣法）", ""),
        ):
            self.add_input(key, label, values.get(key, default))

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("确定")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        self.form.addRow(buttons)
        self.frequency.currentIndexChanged.connect(self.update_frequency)
        self.update_frequency()

    def add_input(self, key, label, value):
        editor = QLineEdit(str(value) if value is not None else "")
        self.inputs[key] = editor
        self.form.addRow(label, editor)

    def add_options(self, label, options, value):
        editor = QComboBox()
        for text, data in options.items():
            editor.addItem(text, data)
        editor.setCurrentIndex(max(0, editor.findData(value)))
        self.form.addRow(label, editor)
        return editor

    def update_source(self, platform):
        source = direct_source(self.fund_code, platform)
        self.market_source.setText(source.name if source is not None else "通用数据源")

    def update_frequency(self):
        frequency = self.frequency.currentData()
        self.form.setRowVisible(self.weekday, frequency == "weekly")
        self.form.setRowVisible(self.month_day, frequency == "monthly")
        self.form.setRowVisible(self.month_end, frequency == "monthly")
        self.adjustSize()

    def accept(self):
        frequency = self.frequency.currentData()
        day = {"daily": 1, "weekly": self.weekday.currentData(), "monthly": self.month_day.currentData()}[frequency]
        entry = {key: editor.text().strip() for key, editor in self.inputs.items()}
        entry.update(frequency=frequency, day=day, month_end=self.month_end.currentData(),
                     confirmation_days=self.confirmation_days.value())
        entry["start_day"] = self.start_day.date().toString(ISO_DATE)
        attempt(self, lambda: self.save(entry), super().accept)

