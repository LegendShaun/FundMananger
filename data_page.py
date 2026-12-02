import json
from pathlib import Path

from PySide6.QtWidgets import QFileDialog, QLabel, QTabWidget, QVBoxLayout, QWidget

from application import backup_directory
from backup import Backups
from fund_page import toolbar
from ui_common import attempt, button, confirmed, display_time, fields, fmt, iso, populate, table


CORRECTION_TYPES = {
    "initial_holding": ("初始持仓", ("day", "shares", "cost")),
    "simulation": ("模拟定投成交", ("failed", "platform", "day", "confirmed", "amount", "nav", "shares", "fee")),
    "simulation_application_day": ("模拟定投申购日期", ("day",)),
    "simulation_nav": ("净值修正影响的定投", ("nav", "shares", "fee")),
    "nav": ("单位净值", ("nav", "nav_source")),
}
CORRECTION_FIELDS = {
    "day": "日期", "confirmed": "确认日期", "platform": "平台", "failed": "成交结果",
    "shares": "份额", "cost": "成本", "amount": "金额", "nav": "单位净值", "fee": "费用", "nav_source": "来源",
}


def correction_data(payload):
    try:
        data = json.loads(payload)
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def correction_changes(subject, previous, replacement):
    before, after = map(correction_data, (previous, replacement))
    label, keys = CORRECTION_TYPES.get(subject, ("其他修正", tuple(after)))
    if subject == "simulation" and "status" in before:
        before["day"] = before.get("application_day") or before.get("day")
        before["failed"] = before["status"] != "filled"
    lines_before, lines_after = [], []
    for key in keys:
        if key not in after:
            continue
        old, new = before.get(key), after[key]
        if key in {"day", "confirmed"}:
            old, new = display_time(old), display_time(new)
        elif key == "failed":
            old, new = ("未成交" if value else "已成交" for value in (old, new))
        elif key in {"shares", "cost", "amount", "nav", "fee"}:
            old, new = (fmt(value, 4 if key == "nav" else 2) for value in (old, new))
        if old == new:
            continue
        field = CORRECTION_FIELDS.get(key, key)
        lines_before.append(f"{field}　{old if old is not None else '—'}")
        lines_after.append(f"{field}　{new if new is not None else '—'}")
    return label, "\n".join(lines_before) or "—", "\n".join(lines_after) or "—"


class DataPage(QWidget):
    def __init__(self, app, on_change, refresh_market, busy):
        super().__init__()
        self.app, self.on_change, self.busy = app, on_change, busy
        self.backups = Backups(app)
        layout = QVBoxLayout(self)
        layout.addLayout(toolbar(button("联网刷新净值与申购状态", refresh_market),
                                 button("重新生成历史快照", self.snapshots)))
        layout.addLayout(toolbar(
            button("导出 Excel", lambda: self.transfer("xlsx", False)),
            button("从 Excel 恢复", lambda: self.transfer("xlsx", True)),
            button("备份 SQLite", lambda: self.transfer("sqlite3", False)),
            button("从 SQLite 恢复", lambda: self.transfer("sqlite3", True)),
        ))
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        tabs = QTabWidget()
        self.corrections = table(["时间", "类型", "记录", "修正前", "修正后"])
        self.conflicts = table(["基金", "日期", "检测时间", "来源详情"])
        tabs.addTab(self.corrections, "修正记录")
        tabs.addTab(self.conflicts, "数据冲突")
        layout.addWidget(tabs)

    def refresh(self):
        settings = self.app.settings()
        last = display_time(settings.get("last_refresh", "尚未刷新"))
        error = settings.get("refresh_error", "")
        self.status.setText("最近联网刷新 " + last + ("\n" + error if error else ""))
        db = self.app.store.db
        corrections = db.execute("""
            SELECT changed,subject,target,previous,replacement FROM corrections ORDER BY id DESC
        """).fetchall()
        funds = dict(db.execute("SELECT code,name FROM funds"))
        plans = {str(plan): fund for plan, fund in db.execute("SELECT id,fund FROM plans")}
        rows = []
        for changed, subject, target, previous, replacement in corrections:
            label, before, after = correction_changes(subject, previous, replacement)
            key, _, detail = target.partition("/")
            code = plans.get(key, key) if subject.startswith("simulation") else key
            record = f"{code} {funds.get(code, '')}".strip()
            if detail:
                record += "\n" + (display_time(detail) if subject != "initial_holding" else detail)
            rows.append((display_time(changed), label, record, before, after))
        populate(self.corrections, rows)
        self.corrections.resizeRowsToContents()
        conflicts = db.execute("""
            SELECT fund,day,detected,detail FROM quote_conflicts ORDER BY day DESC,fund
        """).fetchall()
        populate(self.conflicts, [(fund, display_time(day), display_time(detected), detail)
                                  for fund, day, detected, detail in conflicts])

    def transfer(self, suffix, restore):
        file_filter = ("Excel 工作簿 (*.xlsx)" if suffix == "xlsx" else "SQLite 数据库 (*.sqlite3)")
        folder = backup_directory(self.app.path, self.app.settings())
        browser_folder = folder if folder.is_dir() else Path(self.app.path).parent
        if restore:
            if self.busy():
                self.status.setText("后台更新正在运行，请在刷新完成后恢复。")
                return
            name, _ = QFileDialog.getOpenFileName(self, "选择备份", str(browser_folder), file_filter)
            if not name or not confirmed(self, "恢复备份", "将用备份替换当前数据库，并先保留一份恢复前的副本。继续？"):
                return

            def run():
                from datetime import datetime
                self.backups.backup_sqlite(folder / datetime.now().strftime("before-restore-%Y%m%d-%H%M%S-%f.sqlite3"))
                action = self.backups.restore_xlsx if suffix == "xlsx" else self.backups.restore_sqlite
                action(name)
            attempt(self, run, self.on_change)
        else:
            name, _ = QFileDialog.getSaveFileName(
                self, "保存备份", str(browser_folder / f"基金管理-{iso()}.{suffix}"), file_filter)
            if not name:
                return
            if not name.lower().endswith("." + suffix):
                name += "." + suffix
            action = self.backups.export_xlsx if suffix == "xlsx" else self.backups.backup_sqlite
            attempt(self, lambda: action(name), lambda: self.status.setText(f"备份已保存至 {name}"))

    def snapshots(self):
        def run():
            end = iso()
            history = self.app.history
            history.rebuild(end)
            for code, in self.app.store.db.execute("SELECT code FROM funds").fetchall():
                history.rebuild(end, fund=code)
            for platform, in self.app.store.db.execute("SELECT name FROM platforms").fetchall():
                history.rebuild(end, platform=platform)
        attempt(self, run, lambda: self.status.setText("已重新生成全局、按基金和按平台的每日快照。"))


class SettingsPage(QWidget):
    def __init__(self, app, on_change, relocate):
        super().__init__()
        self.app, self.on_change, self.relocate = app, on_change, relocate
        layout = QVBoxLayout(self)
        self.details = QLabel()
        self.details.setWordWrap(True)
        layout.addWidget(self.details)
        layout.addLayout(toolbar(button("更改数据库位置", self.choose_database),
                                 button("选择备份目录", self.choose_backup_directory),
                                 button("编辑数据源、刷新和备份设置", self.edit)))
        layout.addStretch()

    def refresh(self):
        config = self.app.settings()
        self.details.setText(
            f"数据库  {self.app.path}\n\n"
            f"主数据源  {'天天基金' if config.get('primary', '1') == '1' else '关闭'}\n"
            f"备用数据源  {config.get('backup_source') or ('天天基金净值走势' if config.get('primary', '1') == '1' else '未配置')}\n"
            f"启动并定时联网刷新  {'开启' if config.get('auto_refresh', '1') == '1' else '关闭'}\n"
            f"自动备份  {'开启' if config.get('auto_backup', '1') == '1' else '关闭'}\n"
            f"备份目录  {backup_directory(self.app.path, config)}\n"
            f"历史备份保留数  {config.get('retain', '14')}"
        )

    def choose_database(self):
        name, _ = QFileDialog.getSaveFileName(
            self, "选择数据库的新保存位置", str(Path(self.app.path)),
            "SQLite 数据库 (*.sqlite3 *.sqlite *.db)",
            options=QFileDialog.Option.DontConfirmOverwrite,
        )
        if name:
            destination = Path(name)
            if not destination.suffix:
                destination = destination.with_suffix(".sqlite3")
            attempt(self, lambda: self.relocate(destination))

    def choose_backup_directory(self):
        current = backup_directory(self.app.path, self.app.settings())
        start = current if current.is_dir() else Path(self.app.path).parent
        selected = QFileDialog.getExistingDirectory(self, "选择备份目录", str(start))
        if selected:
            attempt(self, lambda: self.app.set_settings({"backup_dir": str(Path(selected))}), self.on_change)

    def edit(self):
        config = self.app.settings()

        def toggle(key):
            choices = {"开启": "1", "关闭": "0"}
            return dict(reversed(list(choices.items()))) if config.get(key, "1") == "0" else choices

        entry = fields(self, "系统设置", [
            ("primary", "启用天天基金历史净值", toggle("primary")),
            ("backup_source", "备用 JSON 地址（可留空）", config.get("backup_source", "")),
            ("auto_refresh", "启动及每 30 分钟刷新", toggle("auto_refresh")),
            ("auto_backup", "每日自动备份", toggle("auto_backup")),
            ("retain", "保留备份数量", config.get("retain", "14")),
        ])
        if entry:
            def save():
                from urllib.parse import urlsplit
                retain = int(entry["retain"])
                endpoint = urlsplit(entry["backup_source"])
                if not 1 <= retain <= 365:
                    raise ValueError("保留数量应为 1 至 365")
                if entry["backup_source"] and (endpoint.scheme not in {"http", "https"} or not endpoint.hostname):
                    raise ValueError("请输入完整的 HTTP 或 HTTPS 数据源地址")
                entry["retain"] = str(retain)
                self.app.set_settings(entry)
            attempt(self, save, self.on_change)
