from datetime import date
import unittest

from application import Application


class ExchangeCalendarTests(unittest.TestCase):
    def test_opt_in_calendar_uses_closures_but_does_not_assume_open(self):
        app = Application(":memory:")
        self.addCleanup(app.close)
        app.store.save_fund("000001", "Fund")
        plan = app.plans.save("000001", platform="A", amount=100)
        with app.store.write() as db:
            effective = "2026-10-01T00:00:00+00:00"
            db.execute("UPDATE plans SET created=?", (effective,))
            db.execute("UPDATE plan_versions SET effective=?", (effective,))
            db.execute("UPDATE plan_events SET effective=?", (effective,))
        self.assertEqual(app.scheduler.run(date(2026, 10, 1))[(plan, date(2026, 10, 1))], "pending")
        app.set_settings({"sse_calendar:000001": "1"})
        states = app.scheduler.run(date(2026, 10, 10))
        self.assertEqual(states[(plan, date(2026, 10, 1))], "failed")
        self.assertEqual(states[(plan, date(2026, 10, 8))], "pending")
        self.assertEqual(states[(plan, date(2026, 10, 10))], "failed")
