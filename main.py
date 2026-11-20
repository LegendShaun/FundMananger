import argparse
from datetime import datetime
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory

from PySide6.QtCore import QTimer, Qt, Signal, Slot
from PySide6.QtWidgets import (QApplication, QHBoxLayout, QLabel, QListWidget, QMainWindow, QMessageBox,
                               QStackedWidget, QVBoxLayout, QWidget)

from application import Application, backup_directory, default_db, preferred_db
from backup import Backups
from dashboard import Dashboard
from dca_overview import DcaOverview
from direct_sources import direct_source, plan_sources
from data_page import DataPage, SettingsPage
from fund_page import FundPage
from holding_form import InitialHoldingForm
from market import Eastmoney, EastmoneyArchive, JsonSource, Market
from scheduler import CHINA, today
from ui_common import Work, attempt

STYLE = """
QWidget { background: #101820; color: #e8eff5; font-family: "Microsoft YaHei UI"; font-size: 13px; }
QListWidget { border: 0; padding: 12px 6px; background: #18232d; }
QListWidget::item { padding: 13px 10px; border-radius: 5px; }
QListWidget::item:selected { color: #81ead2; background: #24413f; }
QLabel#heading { font-size: 21px; font-weight: bold; }
QLabel#metric { color: #81ead2; font-size: 21px; font-weight: bold; padding-bottom: 8px; }
QPushButton, QComboBox, QLineEdit, QDateEdit { padding: 7px; border: 1px solid #34495c;
    border-radius: 5px; background: #21303d; }
QPushButton:hover { background: #32495b; }
QTableWidget, QPlainTextEdit { background: #18232d; alternate-background-color: #1c2934;
    border: 1px solid #34495c; gridline-color: #2d4050; selection-background-color: #315a57; }
QHeaderView::section { background: #263b49; padding: 6px; border: 0; }
QTabBar::tab { padding: 8px 10px; background: #21303d; }
QTabBar::tab:selected { color: #81ead2; background: #2b414e; }
QToolTip { background: #223b4c; color: #ffffff; }
"""


def sources(config):
    active = [Eastmoney()] if config.get("primary", "1") == "1" else []
    if config.get("backup_source"):
        active.append(JsonSource(config["backup_source"]))
    elif active:
        active.append(EastmoneyArchive())
    return active


class Window(QMainWindow):
    fund_quotes_updated = Signal()

    def __init__(self, app, autostart=True):
        super().__init__()
        self.app, self.worker = app, None
        self.funds_to_refresh = set()
        self.next_database = None
        self.setWindowTitle("个人基金定投管理系统")
        self.resize(1230, 780)
        self.setMinimumSize(940, 620)
        root = QWidget()
        self.setCentralWidget(root)
        layout = QHBoxLayout(root)
        layout.setContentsMargins(14, 14, 14, 14)
        side = QVBoxLayout()
        name = QLabel("基金管理")
        name.setObjectName("heading")
        side.addWidget(name)
        self.nav = QListWidget()
        self.nav.setFixedWidth(148)
        side.addWidget(self.nav)
        layout.addLayout(side)
        self.stack = QStackedWidget()
        layout.addWidget(self.stack, 1)
        self.dashboard = Dashboard(app)
        self.funds = FundPage(app, self.lookup, self.changed, self.changed_with_quote_refresh, self.lookup_nav)
        self.dca_overview = DcaOverview(app, self.open_fund_plan, self.funds.detail.correct_record)
        self.data = DataPage(app, self.changed, lambda: self.poll(forced=True), self.busy)
        self.settings = SettingsPage(app, self.changed, self.relocate_database)
        for label, page in (("首页", self.dashboard), ("基金管理", self.funds), ("定投总览", self.dca_overview),
                            ("数据管理", self.data), ("系统设置", self.settings)):
            self.nav.addItem(label)
            self.stack.addWidget(page)
        self.nav.currentRowChanged.connect(self.select_page)
        self.nav.setCurrentRow(0)
        self.refresh()
        self.timer = QTimer(self)
        self.timer.setInterval(30 * 60 * 1000)
        self.timer.timeout.connect(self.poll)
        self.fund_quotes_updated.connect(self.refresh_fund_quotes, Qt.ConnectionType.QueuedConnection)
        if autostart:
            self.timer.start()
            QTimer.singleShot(0, self.poll)

    def select_page(self, index):
        self.stack.setCurrentIndex(index)
        if self.stack.currentWidget() is self.dca_overview:
            attempt(self, self.dca_overview.refresh)

    def open_fund_plan(self, code):
        self.nav.setCurrentRow(self.stack.indexOf(self.funds))
        self.funds.show_detail(code, self.funds.detail.plan_tab)

    def busy(self):
        return self.worker is not None

    def relocate_database(self, destination):
        if self.busy() or self.funds.catalog_worker is not None:
            raise ValueError("请等后台更新结束后再更改数据库位置")
        moved = self.app.relocate(destination)
        if moved is not None:
            self.next_database = moved
            self.timer.stop()
            QApplication.exit()

    def refresh(self):
        self.dashboard.refresh()
        self.funds.refresh()
        if self.stack.currentWidget() is self.dca_overview:
            self.dca_overview.refresh()
        self.data.refresh()
        self.settings.refresh()

    @Slot()
    def refresh_fund_quotes(self):
        attempt(self, self.dashboard.refresh)
        attempt(self, self.funds.refresh)

    def changed(self):
        attempt(self, lambda: self.app.scheduler.run(), self.refresh)

    def changed_with_quote_refresh(self, code):
        self.changed()
        self.funds_to_refresh.add(code)
        self.refresh_queued_quotes()

    def refresh_queued_quotes(self):
        if not self.busy() and self.funds_to_refresh:
            codes = tuple(sorted(self.funds_to_refresh))
            self.funds_to_refresh.clear()
            self.poll(codes=codes)

    def start_work(self, task, callback):
        if self.busy():
            self.statusBar().showMessage("后台更新正在运行", 5000)
            return False
        self.worker = Work(self, task)
        self.worker.outcome.connect(callback, Qt.ConnectionType.QueuedConnection)
        self.worker.finished.connect(self.work_finished)
        self.worker.start()
        return True

    def work_finished(self):
        worker, self.worker = self.worker, None
        worker.deleteLater()
        if self.funds_to_refresh:
            QTimer.singleShot(0, self.refresh_queued_quotes)

    def lookup(self, code, accept):
        config = self.app.settings()

        def task():
            failures = []
            for source in sources(config):
                try:
                    if isinstance(source, Eastmoney):
                        name, kind = source.profile(code)
                    else:
                        current = today().isoformat()
                        feed = source.fetch(code, current, current)
                        name, kind = feed.name_of_fund, feed.kind
                    if name:
                        return name, kind
                except (OSError, ValueError, KeyError, TypeError) as error:
                    failures.append(str(error))
            raise ValueError("；".join(failures) or "未查到基金名称")

        def done(result, error):
            if error:
                QMessageBox.information(self, "基金档案查询", error + "。可手动填写名称。")
            name, kind = result or ("", "")
            accept(name, kind)

        if self.start_work(task, done):
            self.statusBar().showMessage("正在查询基金档案…", 5000)

    def lookup_nav(self, code, day, callback, *, platform=None):
        if self.busy():
            return False
        active = sources(self.app.settings())
        official = direct_source(code, platform)
        if official is not None:
            active.append(official)
        return self.start_work(lambda: Market.lookup_nav(code, day, active), callback)

    def poll(self, forced=False, *, codes=None):
        if self.next_database is not None:
            return
        if self.busy():
            self.statusBar().showMessage("后台更新正在运行", 5000)
            return
        path = self.app.path
        config = self.app.settings()
        remote = forced or codes is not None or config.get("auto_refresh", "1") == "1"

        def task():
            app = Application(path)
            try:
                errors = []
                active = sources(config)
                official = plan_sources(app.store.db) if remote else {}
                if codes is not None:
                    official = {code: direct for code, direct in official.items() if code in codes}
                if remote and (active or official):
                    errors.extend(app.market.update_all(active, codes=codes, direct_sources=official,
                                                        on_fund_updated=self.fund_quotes_updated.emit))
                    app.set_settings({"last_refresh": datetime.now(CHINA).isoformat(timespec="minutes"),
                                      "refresh_error": "\n".join(errors[:12])})
                elif forced or codes is not None:
                    errors.append("请在设置中启用数据源")
                end = today()
                app.scheduler.run(end)
                app.history.rebuild(end.isoformat())
                if config.get("auto_backup", "1") == "1":
                    folder = backup_directory(path, config)
                    try:
                        Backups(app).auto(folder, int(config.get("retain", "14")))
                    except (OSError, ValueError) as error:
                        errors.append(f"自动备份失败：{error}")
                return errors
            finally:
                app.close()

        def done(result, error):
            if error or result:
                self.statusBar().showMessage(error or f"本地数据可用 · {len(result)} 项更新或备份提示", 15000)
                if forced:
                    QMessageBox.information(self, "数据更新", error or "\n".join(result[:12]))
            else:
                self.statusBar().showMessage("数据已更新", 5000)
            attempt(self, self.refresh)

        if self.start_work(task, done):
            self.statusBar().showMessage("处理净值、定投任务和本地备份…")

    def closeEvent(self, event):
        if self.busy() or self.funds.catalog_worker is not None:
            self.statusBar().showMessage("后台操作完成后即可退出。", 5000)
            event.ignore()
        else:
            super().closeEvent(event)


def main(argv=None):
    parser = argparse.ArgumentParser(description="个人基金定投管理系统")
    parser.add_argument("--database", type=Path)
    parser.add_argument("--smoke-test", action="store_true")
    args = parser.parse_args(argv)
    qt = QApplication(sys.argv[:1])
    qt.setStyle("Fusion")
    qt.setStyleSheet(STYLE)
    if args.smoke_test:
        with TemporaryDirectory() as path:
            app = Application(Path(path) / "smoke.sqlite3")
            try:
                holding = InitialHoldingForm(
                    None, "000001 · 窗口自检", ["测试平台"],
                    lambda holdings: app.store.save_fund("000001", "窗口自检", holdings=holdings),
                )
                holding.platform.setCurrentIndex(0)
                holding.shares.setText("10")
                holding.cost.setText("12")
                holding.accept()
                assert app.store.db.execute("SELECT platform FROM initial_holdings").fetchone()[0] == "测试平台"
                app.market.manual("000001", "2026-01-02", nav="1.5")
                window = Window(app, autostart=False)
                window.show()
                window.funds.list.selectRow(0)
                window.funds.detail.code = "000001"
                window.funds.setCurrentIndex(1)
                window.funds.detail.refresh()
                assert window.funds.detail.title.text().startswith("000001")
                assert window.funds.detail.positions.rowCount() == 1
                assert window.funds.detail.quotes.rowCount() == 1
                for row in range(window.nav.count()):
                    window.nav.setCurrentRow(row)
                    qt.processEvents()
                window.close()
            finally:
                app.close()
        return 0
    location = args.database or preferred_db()
    if args.database is None and location != default_db() and not location.is_file():
        QMessageBox.critical(None, "数据库不可用", f"找不到已选择的数据库：\n{location}")
        return 1
    reopened = False
    while True:
        try:
            app = Application(location)
        except (OSError, sqlite3.Error) as error:
            QMessageBox.critical(None, "无法打开数据库", f"{location}\n{error}")
            return 1
        try:
            window = Window(app)
            if reopened:
                window.nav.setCurrentRow(window.stack.indexOf(window.settings))
            window.show()
            result = qt.exec()
            next_database = window.next_database
            window.hide()
            window.deleteLater()
        finally:
            app.close()
        if next_database is None:
            return result
        location, reopened = next_database, True


if __name__ == "__main__":
    raise SystemExit(main())
