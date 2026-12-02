from contextlib import closing
from decimal import Decimal
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from application import Application
from backup import Backups


class BackupTests(unittest.TestCase):
    def setUp(self):
        self.app = Application(":memory:")
        self.addCleanup(self.app.close)
        self.backups = Backups(self.app)
        self.app.store.save_fund("000001", "=literal", holdings=[("A", "2026-01-01", 10, 12, "1.2")])

    def test_sqlite_round_trip(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "copy.sqlite3"
            with self.app.store.write() as db:
                self.app.market.save_purchase_rule(
                    db, "000001", "2026-01-02", "A", "limited", "10.00", "Test")
            self.backups.backup_sqlite(path)
            with self.app.store.write() as db:
                db.execute("DELETE FROM subscription_rules")
            self.app.store.archive("000001")
            self.backups.restore_sqlite(path)
            self.assertEqual(self.app.store.funds()[0]["code"], "000001")
            self.assertEqual(self.app.store.db.execute(
                "SELECT daily_limit FROM subscription_rules").fetchone()[0], "10.00")

    def test_version_three_backup_keeps_original_fractions_and_uses_rounded_shares(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "previous.sqlite3"
            self.backups.backup_sqlite(path)
            with closing(sqlite3.connect(path)) as source, source:
                source.execute("ALTER TABLE transactions DROP COLUMN shares_rounded")
                source.execute("ALTER TABLE executions DROP COLUMN application_day")
                source.execute("ALTER TABLE executions DROP COLUMN capped_amount")
                source.execute("DROP TABLE subscription_rules")
                source.execute("PRAGMA user_version = 3")
                source.execute("""
                    INSERT INTO transactions(fund,platform,kind,day,confirmed,amount,nav,shares,fee)
                    VALUES ('000001','A','buy','2026-01-02','2026-01-02','3','2','1.005','0')
                """)
            self.backups.restore_sqlite(path)
            self.assertEqual(self.app.store.db.execute("SELECT shares FROM transactions").fetchone()[0], "1.005")
            self.assertEqual(self.app.history.at("2026-01-03", fund="000001").shares, Decimal("11.01"))

    def test_excel_round_trip_and_invalid_import(self):
        from openpyxl import load_workbook

        with TemporaryDirectory() as directory:
            path = Path(directory) / "copy.xlsx"
            self.backups.export_xlsx(path)
            self.app.store.archive("000001")
            self.backups.restore_xlsx(path)
            self.assertEqual(self.app.store.funds()[0]["name"], "=literal")
            workbook = load_workbook(path)
            workbook["initial_holdings"]["A2"] = "111111"
            workbook.save(path)
            workbook.close()
            with self.assertRaises(sqlite3.IntegrityError):
                self.backups.restore_xlsx(path)
            self.assertEqual(self.app.store.funds()[0]["code"], "000001")
