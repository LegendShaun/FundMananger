from PySide6.QtCore import QEvent, QSignalBlocker, Qt
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QFormLayout, QHeaderView,
                               QLabel, QLineEdit, QMessageBox, QVBoxLayout)

from ui_common import populate, selected, table


class FundForm(QDialog):
    def __init__(self, parent, catalog, status, exists):
        super().__init__(parent)
        self.setWindowTitle("新增基金")
        self.resize(620, 455)
        self.catalog, self.exists = catalog, exists
        self.query, self.matches = "", {}
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.code, self.name, self.kind = QLineEdit(), QLineEdit(), QLineEdit()
        self.code.setPlaceholderText("输入代码前缀，如 000001")
        self.name.setPlaceholderText("输入基金名称、拼音或首字母")
        self.kind.setPlaceholderText("选择建议后自动填写，可编辑")
        for label, editor in (("基金代码", self.code), ("基金名称", self.name), ("基金类型", self.kind)):
            form.addRow(label, editor)
        layout.addLayout(form)
        self.status = QLabel(status)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.results = table(["基金代码", "基金名称", "基金类型"])
        self.results.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.results.setMinimumHeight(155)
        self.results.setAccessibleName("基金建议")
        layout.addWidget(self.results, 1)
        self.code.textEdited.connect(self.update_suggestions)
        self.name.textEdited.connect(self.update_suggestions)
        self.results.cellClicked.connect(lambda *_: self.pick())
        for widget in (self.code, self.name, self.results):
            widget.installEventFilter(self)
        controls = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        controls.button(QDialogButtonBox.StandardButton.Ok).setText("下一步")
        controls.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        controls.accepted.connect(self.accept)
        controls.rejected.connect(self.reject)
        layout.addWidget(controls)
        self.code.setFocus()

    def update_catalog(self, catalog, status):
        self.catalog = catalog
        self.status.setText(status)
        self.update_suggestions(self.query)

    def update_suggestions(self, query):
        self.query = query
        matches = self.catalog.suggest(query)
        self.matches = {entry.code: entry for entry in matches}
        populate(self.results, [(entry.code, entry.name, entry.kind) for entry in matches], list(self.matches))

    def pick(self):
        entry = self.matches.get(selected(self.results))
        if not entry:
            return False
        with QSignalBlocker(self.code), QSignalBlocker(self.name):
            self.code.setText(entry.code)
            self.name.setText(entry.name)
        self.kind.setText(entry.kind)
        self.update_suggestions("")
        self.kind.setFocus()
        return True

    def eventFilter(self, widget, event):
        if event.type() == QEvent.Type.KeyPress:
            key = event.key()
            if widget in (self.code, self.name) and key == Qt.Key.Key_Down and self.results.rowCount():
                self.results.selectRow(0)
                self.results.setFocus()
                return True
            if widget is self.results and key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self.pick():
                return True
        return super().eventFilter(widget, event)

    def values(self):
        return dict(code=self.code.text().strip(), name=self.name.text().strip(), kind=self.kind.text().strip())

    def accept(self):
        values = self.values()
        code = values["code"]
        if len(code) != 6 or not code.isascii() or not code.isdigit():
            QMessageBox.warning(self, "基金代码", "请输入六位基金代码，或从建议中选择。")
            self.code.setFocus()
            return
        if self.exists(code):
            QMessageBox.warning(self, "基金已存在", "该基金已有档案。请在基金列表或已归档列表中查看。")
            self.code.setFocus()
            return
        entry = self.catalog.entries.get(code)
        if entry and not values["name"]:
            self.name.setText(entry.name)
            if not values["kind"]:
                self.kind.setText(entry.kind)
        super().accept()
