from decimal import Decimal
import unittest

from dca import Plans
from fund_store import Store
from simulation import Simulation, subscription


class SimulationTests(unittest.TestCase):
    def test_external_fee(self):
        fee, shares = subscription("100.15", "1.5", "1", "2")
        self.assertEqual((fee, shares), (Decimal("0.15"), Decimal("50")))

    def test_shares_are_rounded_to_cents(self):
        self.assertEqual(subscription("1.005", 0, 10, 1)[1], Decimal("1.01"))
        self.assertEqual(subscription("100", 0, 10, 3)[1], Decimal("33.33"))

    def test_fixed_fee(self):
        self.assertEqual(subscription("100", "1.5", "1", "2", "2"), (Decimal(2), Decimal(49)))

    def test_wait_for_data_and_retry_idempotently(self):
        store = Store(":memory:")
        self.addCleanup(store.db.close)
        store.save_fund("000001", "Fund")
        plans = Plans(store)
        plan = plans.save("000001", platform="A", amount="100", confirmation_days=0)
        simulation = Simulation(store)
        day = "2026-11-18"
        self.assertEqual(simulation.check(plan, day, 1), "pending")
        simulation.record_market_day("000001", day, subscription_open=True)
        self.assertEqual(simulation.check(plan, day, 1), "waiting_nav")
        simulation.record_market_day("000001", day, nav="2")
        self.assertEqual(simulation.check(plan, day, 1), "filled")
        plans.save("000001", plan=plan, amount="200")
        self.assertEqual(simulation.check(plan, day, 2), "filled")
        self.assertEqual(tuple(store.db.execute("SELECT version, shares FROM executions").fetchone()), (1, "50.00"))
        closed = "2026-11-19"
        simulation.record_market_day("000001", closed, subscription_open=False)
        self.assertEqual(simulation.check(plan, closed, 2), "failed")
