from decimal import Decimal

from PySide6.QtCore import QThread, Qt, Signal
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHeaderView,
                               QLineEdit, QMessageBox, QPushButton, QTableWidget, QTableWidgetItem)

from scheduler import today


class Work(QThread):
    outcome = Signal(object, str)

    def __init__(self, parent, task):
        super().__init__(parent)
        self.task = task

    def run(self):
        try:
            self.outcome.emit(self.task(), "")
        except Exception as error:
            self.outcome.emit(None, str(error))


def fmt(value, places=2):
    return "—" if value is None else f"{Decimal(value):,.{places}f}"


def button(label, action):
    widget = QPushButton(label)
    widget.clicked.connect(action)
    return widget


def table(headers):
    widget = QTableWidget(0, len(headers))
    widget.setHorizontalHeaderLabels(headers)
    widget.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
    widget.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
    widget.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    widget.verticalHeader().hide()
    widget.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
    widget.horizontalHeader().setStretchLastSection(True)
    widget.setAlternatingRowColors(True)
    return widget


def populate(widget, rows, keys=None):
    widget.setRowCount(0)
    for index, row in enumerate(rows):
        widget.insertRow(index)
        for col, value in enumerate(row):
            item = QTableWidgetItem("—" if value is None else str(value))
            if keys is not None:
                item.setData(Qt.ItemDataRole.UserRole, keys[index])
            widget.setItem(index, col, item)


def selected(widget):
    item = widget.item(widget.currentRow(), 0)
    return item.data(Qt.ItemDataRole.UserRole) if item else None


def fields(parent, title, specs):
    dialog = QDialog(parent)
    dialog.setWindowTitle(title)
    dialog.setMinimumWidth(420)
    layout = QFormLayout(dialog)
    editors = {}
    for key, label, default in specs:
        if isinstance(default, dict):
            widget = QComboBox()
            for text, value in default.items():
                widget.addItem(text, value)
        else:
            widget = QLineEdit(str(default) if default is not None else "")
            if key == "day" or key.endswith("_day"):
                widget.setPlaceholderText("YYYY-MM-DD")
        editors[key] = widget
        layout.addRow(label, widget)
    controls = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
    controls.button(QDialogButtonBox.StandardButton.Ok).setText("确定")
    controls.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
    controls.accepted.connect(dialog.accept)
    controls.rejected.connect(dialog.reject)
    layout.addRow(controls)
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return None
    return {key: widget.currentData() if isinstance(widget, QComboBox) else widget.text().strip()
            for key, widget in editors.items()}


def attempt(parent, action, afterwards=None):
    try:
        action()
        if afterwards:
            afterwards()
    except (ValueError, ArithmeticError, OSError, RuntimeError) as error:
        QMessageBox.warning(parent, "操作未完成", str(error))
    except Exception as error:
        QMessageBox.warning(parent, "操作未完成", f"{type(error).__name__}：{error}")


def confirmed(parent, title, message):
    return QMessageBox.question(parent, title, message) == QMessageBox.StandardButton.Yes


def iso():
    return today().isoformat()
