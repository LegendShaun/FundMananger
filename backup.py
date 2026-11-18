from contextlib import closing
from datetime import datetime
from pathlib import Path
import os
import re
import sqlite3
from tempfile import NamedTemporaryFile

from application import Application
from fund_store import decimal
from ledger import day_string
from scheduler import today

FORMAT = "FundManager"
VERSION = 1
TABLES = (
    "funds", "platforms", "initial_holdings", "plans", "plan_versions", "plan_events",
    "market_days", "quote_sources", "quote_conflicts", "executions", "fee_schedules",
    "transactions", "execution_overrides", "corrections", "daily_snapshots", "app_settings",
)


def columns(db, table):
    return [row[1] for row in db.execute(f"PRAGMA table_info({table})")]


def inspect(db):
    if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok" or db.execute(
            "PRAGMA foreign_key_check").fetchone():
        raise ValueError("数据库完整性或关联校验失败")
    for code, name in db.execute("SELECT code,name FROM funds"):
        if not re.fullmatch(r"[0-9]{6}", code) or not name.strip():
            raise ValueError("基金代码或名称无效")
    for table, dates, numbers in (
        ("initial_holdings", ("day",), ("shares", "cost")),
        ("market_days", ("day",), ("nav",)),
        ("transactions", ("day", "confirmed", "record_day", "ex_day"), ("amount", "nav", "shares", "fee")),
        ("executions", ("day",), ("nav", "fee", "shares")),
        ("execution_overrides", ("day", "execution_day"), ("nav", "fee", "shares", "amount")),
        ("plan_versions", (), ("amount", "rate", "discount")),
    ):
        for row in db.execute(f"SELECT * FROM {table}"):
            for field in dates:
                if row[field] is not None and day_string(row[field]) != row[field]:
                    raise ValueError("日期必须为 YYYY-MM-DD")
            for field in numbers:
                if row[field] is not None and decimal(row[field]) == 0 and field in {"nav", "shares", "amount"}:
                    raise ValueError("净值、份额或金额必须大于零")


class Backups:
    def __init__(self, application):
        self.app = application
        self.db = application.store.db

    @staticmethod
    def temporary(path):
        with NamedTemporaryFile(dir=path.parent, delete=False) as file:
            return Path(file.name)

    def backup_sqlite(self, filename):
        path = Path(filename)
        if self.app.path != ":memory:" and path.resolve() == Path(self.app.path).resolve():
            raise ValueError("请选择与当前数据库不同的位置")
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.temporary(path)
        try:
            with closing(sqlite3.connect(temp)) as target:
                self.db.backup(target)
                target.execute(f"PRAGMA user_version = {VERSION}")
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)

    def auto(self, directory, retain=14):
        if retain < 1:
            raise ValueError("至少保留一份备份")
        path = Path(directory)
        prefix = f"funds-{today().isoformat()}-"
        if not any(path.glob(f"{prefix}*.sqlite3")):
            filename = datetime.now().strftime(f"{prefix}%H%M%S-%f.sqlite3")
            self.backup_sqlite(path / filename)
        files = sorted(path.glob("funds-????-??-??-??????-??????.sqlite3"), reverse=True)
        for old in files[retain:]:
            old.unlink()

    def export_xlsx(self, filename):
        from openpyxl import Workbook
        from openpyxl.cell import WriteOnlyCell

        path = Path(filename)
        if self.app.path != ":memory:" and path.resolve() == Path(self.app.path).resolve():
            raise ValueError("请选择与当前数据库不同的位置")
        temp = self.temporary(path)
        workbook = Workbook(write_only=True)
        def append(sheet, values):
            cells = []
            for value in values:
                cell = WriteOnlyCell(sheet, value)
                if isinstance(value, str):
                    cell.data_type = "s"
                cells.append(cell)
            sheet.append(cells)
        try:
            with self.app.store.write() as db:
                meta = workbook.create_sheet("manifest")
                append(meta, (FORMAT, VERSION))
                for table in TABLES:
                    sheet = workbook.create_sheet(table)
                    sheet.freeze_panes = "A2"
                    append(sheet, columns(db, table))
                    for row in db.execute(f"SELECT * FROM {table}"):
                        append(sheet, row)
                lots = workbook.create_sheet("holding_lots")
                append(lots, ("fund", "platform", "source", "request", "confirmation",
                              "remaining_shares", "remaining_cost"))
                for (code, platform), account in self.app.ledger.replay()[0].items():
                    for lot in account.lots:
                        append(lots, (code, platform, lot.source, lot.day, lot.confirmed,
                                      str(lot.shares), str(lot.cost)))
            workbook.save(temp)
            os.replace(temp, path)
        finally:
            workbook.close()
            temp.unlink(missing_ok=True)

    def _restore(self, staged):
        with staged.store.write() as db:
            db.execute("DELETE FROM daily_snapshots")
            inspect(db)
            staged.ledger.replay()
        staged.store.db.backup(self.db)

    def restore_xlsx(self, filename):
        from openpyxl import load_workbook

        staged = Application(":memory:")
        try:
            with open(filename, "rb") as stream, closing(load_workbook(stream, read_only=True)) as workbook:
                if ("manifest" not in workbook or not set(TABLES).issubset(workbook.sheetnames)
                        or next(workbook["manifest"].values, ()) != (FORMAT, VERSION)):
                    raise ValueError("备份文件格式或版本不兼容")
                with staged.store.write() as db:
                    for table in TABLES:
                        header = columns(db, table)
                        rows = workbook[table].iter_rows(max_col=len(header))
                        if [cell.value for cell in next(rows, ())] != header:
                            raise ValueError(f"{table} 表头不匹配")
                        placeholders = ",".join("?" for _ in header)
                        def validated_rows():
                            for row in rows:
                                if len(row) != len(header) or any(cell.data_type == "f" for cell in row):
                                    raise ValueError(f"{table} 数据列或公式无效")
                                yield tuple("" if cell.value is None and cell.data_type == "inlineStr"
                                            else cell.value for cell in row)
                        if table != "daily_snapshots":
                            db.executemany(f"INSERT INTO {table} VALUES ({placeholders})", validated_rows())
            self._restore(staged)
        finally:
            staged.close()

    def restore_sqlite(self, filename):
        path = Path(filename).resolve()
        if self.app.path != ":memory:" and path == Path(self.app.path).resolve():
            raise ValueError("请选择独立的数据库备份")
        staged = Application(":memory:")
        try:
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as source:
                if source.execute("PRAGMA user_version").fetchone()[0] != VERSION:
                    raise ValueError("数据库备份版本不兼容")
                for table in TABLES:
                    if columns(source, table) != columns(staged.store.db, table):
                        raise ValueError(f"{table} 结构不兼容")
                source.backup(staged.store.db)
            self._restore(staged)
        finally:
            staged.close()

