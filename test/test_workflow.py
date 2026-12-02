from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from application import Application
from backup import Backups
from fund_page import execution_cells, execution_rows
from market import Feed, PurchaseRule, Quote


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
                app.market.manual("000001", day, nav="2")
                app.simulation.record_market_day("000001", day, subscription_open=True)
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

    def test_refreshed_nav_is_visible_while_purchase_status_is_pending(self):
        day = "2026-11-18"
        fund = "000001"
        app = Application(":memory:")
        self.addCleanup(app.close)
        app.store.save_fund(fund, "Fund")
        plan = app.plans.save(fund, start_day=day, platform="A", amount=10, confirmation_days=0)
        app.scheduler.run(date.fromisoformat(day))

        class Source:
            def __init__(self, rule):
                self.rule = rule

            def fetch(self, code, start, end):
                return Feed("Test", [Quote(code, end, nav="2")], purchase_rules=[self.rule])

        def update(rule):
            self.assertFalse(app.market.refresh(fund, day, day, [Source(rule)]))
            app.scheduler.run(date.fromisoformat(day))
            row, = execution_rows(app.store.db, fund)
            return row, execution_cells(row)

        row, cells = update(PurchaseRule(fund, day, "", "limited"))
        self.assertEqual((row["status"], row["actual_nav"]), ("pending", None))
        self.assertEqual((cells[6], cells[8], cells[10]), ("限大额（待核实购买平台限额）", "2.0000", "—"))

        row, cells = update(PurchaseRule(fund, day, "A", "limited", "9"))
        self.assertEqual((row["status"], cells[6], cells[7], cells[8]),
                         ("filled", "模拟已确认 · 按限额（原计划 10.00 元）", "9.00", "2.0000"))

        row, cells = update(PurchaseRule(fund, day, "A", "limited", "10"))
        self.assertEqual((row["status"], cells[8], cells[10]), ("filled", "2.0000", "4.50"))
        accounts, _ = app.ledger.replay(fund=fund, through=day)
        self.assertEqual(accounts[(fund, "A")].cost, 9)
        self.assertEqual(row["plan"], plan)
