from pathlib import Path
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
            self.backups.backup_sqlite(path)
            self.app.store.archive("000001")
            self.backups.restore_sqlite(path)
            self.assertEqual(self.app.store.funds()[0]["code"], "000001")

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
            import sqlite3
            with self.assertRaises(sqlite3.IntegrityError):
                self.backups.restore_xlsx(path)
            self.assertEqual(self.app.store.funds()[0]["code"], "000001")
