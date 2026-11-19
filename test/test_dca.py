from datetime import date
import unittest

from dca import Plans, schedule
from fund_store import Store


class PlanTests(unittest.TestCase):
    def test_frequencies(self):
        start, end = date(2026, 2, 1), date(2026, 2, 28)
        self.assertEqual(len(list(schedule(start, end, "daily"))), 28)
        self.assertEqual(len(list(schedule(start, end, "weekly", 1))), 4)
        self.assertEqual(list(schedule(start, end, "monthly", 31)), [end])
        self.assertEqual(list(schedule(start, end, "monthly", 31, False)), [])

    def test_versions_and_states(self):
        store = Store(":memory:")
        self.addCleanup(store.db.close)
        store.save_fund("000001", "Fund")
        plans = Plans(store)
        plan = plans.save("000001", platform="A", amount=100)
        with self.assertRaises(ValueError):
            plans.save("000001", amount=125)
        self.assertEqual(plans.save("000001", amount="100.00"), plan)
        self.assertEqual(plans.save("000001", plan=plan, day=2), plan)
        plans.change_state(plan, "paused")
        plans.change_state(plan, "running")
        plans.save("000001", plan=plan, amount=200)
        plans.change_state(plan, "ended")
        with self.assertRaises(ValueError):
            plans.change_state(plan, "running")
        new_plan = plans.save("000001")
        self.assertNotEqual(plan, new_plan)
        self.assertEqual([row[0] for row in store.db.execute(
            "SELECT amount FROM plan_versions ORDER BY plan,version")], ["200","200"])

    def test_merge_keeps_execution_references(self):
        from application import Application

        app = Application(":memory:")
        self.addCleanup(app.close)
        app.store.save_fund("000001", "Fund")
        plan = app.plans.save("000001", platform="A", amount=100, confirmation_days=0)
        app.simulation.record_market_day("000001", "2026-11-18", subscription_open=True, nav=2)
        self.assertEqual(app.simulation.check(plan, "2026-11-18", 1), "filled")
        app.plans.save("000001", plan=plan, amount=125)
        self.assertEqual(app.store.db.execute("SELECT amount FROM plan_versions WHERE version=1").fetchone()[0], "100")
        with app.store.write() as db:
            db.execute("UPDATE plan_versions SET amount='100.00' WHERE version=2")
        app.simulation.check(plan, "2026-11-19", 2)
        self.assertEqual(app.plans.merge_duplicate_versions(), 1)
        self.assertEqual(app.plans.merge_duplicate_versions(), 0)
        self.assertEqual([row[0] for row in app.store.db.execute(
            "SELECT version FROM executions ORDER BY day")], [1, 1])
