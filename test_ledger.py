from decimal import Decimal
import unittest

from dca import Plans
from fund_store import Store
from ledger import Ledger
from simulation import Simulation


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.db.close)
        self.plans = Plans(self.store)
        self.simulation = Simulation(self.store)
        self.ledger = Ledger(self.store)
        self.store.save_fund("000001", "Fund", holdings=[
            ("A", "2026-01-01", 10, 10, 1), ("B", "2026-01-01", 20, 30, "1.5")])

    def test_fifo_fees_and_dividends(self):
        ledger = self.ledger
        ledger.redemption_rules("000001", [(0, 2), (7, 1), (30, 0)])
        ledger.record("000001", "A", "buy", "2026-02-08", amount=20, nav=2)
        sale = ledger.record("000001", "A", "sell", "2026-02-10", nav=2, shares=15)
        cash = ledger.record("000001", "A", "cash", "2026-02-11", amount=3, declared=4)
        self.assertEqual(self.store.db.execute("SELECT declared FROM transactions WHERE id=?", (cash,)).fetchone()[0], "4")
        ledger.record("000001", "A", "reinvest", "2026-02-11", amount=4, nav=2)
        accounts, sales = ledger.replay()
        first, second = sales[sale]
        self.assertEqual((first["shares"], first["fee"], second["shares"], second["fee"]),
                         (10, 0, 5, Decimal("0.2")))
        a, b = (accounts[("000001", platform)] for platform in ("A", "B"))
        self.assertEqual((a.shares, a.cost, a.invested, a.proceeds, a.dividends, a.realized),
                         (7, 14, 30, Decimal("29.8"), 3, Decimal("9.8")))
        self.assertEqual((b.shares, b.cost), (20, 30))
        with self.assertRaises(ValueError):
            ledger.record("000001", "A", "sell", "2026-02-12", nav=2, shares=8)
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM transactions").fetchone()[0], 4)

    def test_simulation_is_replayed_and_corrections_are_audited(self):
        plan = self.plans.save("000001", platform="A", amount=100)
        day = "2026-11-18"
        self.simulation.record_market_day("000001", day, subscription_open=True, nav=2)
        self.simulation.check(plan, day, 1)
        self.assertEqual(self.ledger.replay()[0][("000001", "A")].shares, 60)
        self.ledger.correct_execution(plan, day, platform="B", day=day, amount=120,
                                      nav=2, shares=60, fee=0, failed=False)
        accounts, _ = self.ledger.replay()
        self.assertEqual((accounts[("000001", "A")].shares, accounts[("000001", "B")].shares), (10, 80))
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM corrections").fetchone()[0], 1)
