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
            plans.save("000001")
        plans.change_state(plan, "paused")
        plans.change_state(plan, "running")
        plans.save("000001", plan=plan, amount=200)
        plans.change_state(plan, "ended")
        with self.assertRaises(ValueError):
            plans.change_state(plan, "running")
        new_plan = plans.save("000001")
        self.assertNotEqual(plan, new_plan)
        self.assertEqual([row[0] for row in store.db.execute(
            "SELECT amount FROM plan_versions ORDER BY plan,version")], ["100","200","200"])
