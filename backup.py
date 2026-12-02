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
VERSION = 7
LEGACY_OPTIONAL = {"plan_versions": "fixed_fee", "transactions": "declared"}
TABLES = (
    "funds", "platforms", "initial_holdings", "plans", "plan_versions", "plan_events",
    "market_days", "quote_sources", "quote_conflicts", "subscription_rules", "executions", "fee_schedules",
    "transactions", "execution_overrides", "corrections", "daily_snapshots", "app_settings",
)


def backup_tables(version):
    return (table for table in TABLES if version >= 6 or table != "subscription_rules")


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
        ("subscription_rules", ("day",), ("daily_limit",)),
        ("transactions", ("day", "confirmed", "record_day", "ex_day"), ("amount", "nav", "shares", "fee", "declared")),
        ("executions", ("day", "confirmed", "application_day"), ("nav", "fee", "shares", "capped_amount")),
        ("execution_overrides", ("day", "execution_day", "confirmed"), ("nav", "fee", "shares", "amount")),
        ("plan_versions", (), ("amount", "rate", "discount", "fixed_fee")),
    ):
        for row in db.execute(f"SELECT * FROM {table}"):
            for field in dates:
                if row[field] is not None and day_string(row[field]) != row[field]:
                    raise ValueError("日期必须为 YYYY-MM-DD")
            for field in numbers:
                if row[field] is not None and decimal(row[field]) == 0 and field in {"nav", "shares", "amount", "daily_limit"}:
                    raise ValueError("净值、份额、金额或限额必须大于零")


    invalid = db.execute("""
        SELECT 'plan' FROM plan_versions
        WHERE frequency NOT IN ('daily','weekly','monthly') OR day<1
            OR day>CASE frequency WHEN 'weekly' THEN 7 ELSE 31 END
            OR confirmation_days NOT BETWEEN 0 AND 30
            OR CAST(rate AS REAL)>100 OR CAST(discount AS REAL)>10
            OR (fixed_fee IS NOT NULL AND CAST(fixed_fee AS REAL)>=CAST(amount AS REAL))
        UNION ALL SELECT 'transaction' FROM transactions
        WHERE confirmed<day OR (kind='sell' AND (nav IS NULL OR shares IS NULL
            OR (fee IS NULL AND schedule IS NULL)))
            OR (kind IN ('buy','reinvest') AND (amount IS NULL OR nav IS NULL OR shares IS NULL))
            OR (kind='cash' AND amount IS NULL)
            OR (kind IN ('cash','reinvest') AND (record_day IS NULL OR ex_day IS NULL
                OR record_day>ex_day OR ex_day>confirmed
                OR (declared IS NOT NULL AND CAST(declared AS REAL)<CAST(amount AS REAL))))
        UNION ALL SELECT 'execution' FROM executions
        WHERE (status='filled' AND (nav IS NULL OR fee IS NULL OR shares IS NULL))
           OR confirmed<COALESCE(application_day,day)
        UNION ALL SELECT 'execution_override' FROM execution_overrides WHERE confirmed<day
        LIMIT 1
    """).fetchone()
    if invalid:
        raise ValueError(f"{invalid[0]} 数据字段无效")


def header_for(db, table, version):
    header = columns(db, table)
    if version < 7 and table == "executions":
        header.remove("capped_amount")
    if version < 5 and table == "executions":
        header.pop()
    if version < 4 and table == "transactions":
        header.pop()
    if version < 3 and table in {"plan_versions", "executions", "execution_overrides"}:
        header.pop()
    if version == 1 and LEGACY_OPTIONAL.get(table) == header[-1]:
        header.pop()
    return header


def insert_rows(db, table, header, rows):
    if table != "daily_snapshots":
        placeholders = ",".join("?" for _ in header)
        db.executemany(f"INSERT INTO {table}({','.join(header)}) VALUES ({placeholders})", rows)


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
                if "manifest" not in workbook:
                    raise ValueError("备份文件格式不兼容")
                metadata = next(workbook["manifest"].values, ())
                if metadata not in {(FORMAT, version) for version in range(1, VERSION + 1)}:
                    raise ValueError("备份文件版本不兼容")
                version = metadata[1]
                tables = tuple(backup_tables(version))
                if not set(tables).issubset(workbook.sheetnames):
                    raise ValueError("备份文件格式不兼容")
                with staged.store.write() as db:
                    for table in tables:
                        header = header_for(db, table, version)
                        rows = workbook[table].iter_rows(max_col=len(header))
                        if [cell.value for cell in next(rows, ())] != header:
                            raise ValueError(f"{table} 表头不匹配")
                        def validated_rows():
                            for row in rows:
                                if len(row) != len(header) or any(cell.data_type == "f" for cell in row):
                                    raise ValueError(f"{table} 数据列或公式无效")
                                yield tuple("" if cell.value is None and cell.data_type == "inlineStr"
                                            else cell.value for cell in row)
                        insert_rows(db, table, header, validated_rows())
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
                source.execute("PRAGMA trusted_schema=OFF")
                version = source.execute("PRAGMA user_version").fetchone()[0]
                if version not in range(1, VERSION + 1):
                    raise ValueError("数据库备份版本不兼容")
                table_types = {row[1]: row[2] for row in source.execute("PRAGMA table_list")}
                with staged.store.write() as db:
                    for table in backup_tables(version):
                        header = header_for(db, table, version)
                        if table_types.get(table) != "table" or columns(source, table) != header:
                            raise ValueError(f"{table} 结构不兼容")
                        insert_rows(db, table, header, source.execute(f"SELECT * FROM {table}"))
            self._restore(staged)
        finally:
            staged.close()

