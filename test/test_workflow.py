from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from application import Application
from backup import Backups


class WorkflowTests(unittest.TestCase):
    def test_persistence_after_offline_execution_and_backup(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            path = root / "working.sqlite3"
            workbook = root / "copy.xlsx"
            day = "2026-09-01"
            app = Application(path)
            try:
                app.store.save_fund("000001", "Fund", holdings=[("A", "2026-08-31", 10, 12, "1.2")])
                plan = app.plans.save("000001", platform="B", amount=120, confirmation_days=0)
                timestamp = f"{day}T00:00:00+00:00"
                with app.store.write() as db:
                    db.execute("UPDATE plans SET created=? WHERE id=?", (timestamp, plan))
                    db.execute("UPDATE plan_versions SET effective=? WHERE plan=?", (timestamp, plan))
                    db.execute("UPDATE plan_events SET effective=? WHERE plan=?", (timestamp, plan))
                self.assertEqual(list(app.scheduler.run(date.fromisoformat(day)).values()), ["pending"])
            finally:
                app.close()

            app = Application(path)
            try:
                app.market.manual("000001", day, nav="2", opened=True)
                self.assertEqual(list(app.scheduler.run(date.fromisoformat(day)).values()), ["filled"])
                app.history.rebuild(day)
                self.assertEqual(len(app.scheduler.run(date.fromisoformat(day))), 0)
                snapshot = app.history.at(day, fund="000001")
                self.assertEqual((snapshot.shares, snapshot.invested, snapshot.value, snapshot.cumulative),
                                 (70, 132, 140, 8))
                Backups(app).export_xlsx(workbook)

                restored = Application(":memory:")
                try:
                    Backups(restored).restore_xlsx(workbook)
                    self.assertEqual(restored.history.at(day, fund="000001"), snapshot)
                    self.assertEqual(len(restored.scheduler.run(date.fromisoformat(day))), 0)
                finally:
                    restored.close()
            finally:
                app.close()
