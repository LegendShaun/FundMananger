from decimal import Decimal
import unittest

from dca import Plans
from fund_store import Store
from history import History
from ledger import Ledger
from market import Market
from simulation import Simulation


class HistoryTests(unittest.TestCase):
    def test_cash_flows_and_historical_revaluation(self):
        store = Store(":memory:")
        self.addCleanup(store.db.close)
        Plans(store)
        Simulation(store)
        ledger = Ledger(store)
        market = Market(ledger)
        history = History(ledger)
        store.save_fund("000001", "Fund", holdings=[("A", "2026-01-01", 10, 10, 1)])
        self.assertIsNone(history.at("2026-01-01").value)
        market.manual("000001", "2026-01-01", nav=2)
        ledger.record("000001", "A", "buy", "2026-01-02", amount=10, nav=2)
        ledger.record("000001", "A", "reinvest", "2026-01-02", amount=4, nav=2)
        ledger.record("000001", "A", "cash", "2026-01-02", amount=1)
        row = history.at("2026-01-02", fund="000001", platform="A")
        self.assertEqual((row.shares, row.cost, row.value, row.cumulative, row.cumulative_pct),
                         (17, 24, 34, 15, 75))
        self.assertEqual(history.changes("2026-01-02")["invested"], 10)
        self.assertEqual(history.changes("2026-01-02")["investment_profit"], 5)
        history.rebuild("2026-01-02")
        self.assertEqual(store.db.execute("SELECT count(*) FROM daily_snapshots").fetchone()[0], 2)
        market.manual("000001", "2026-01-01", nav="1.5")
        self.assertEqual(store.db.execute("SELECT count(*) FROM daily_snapshots").fetchone()[0], 0)
        self.assertEqual(history.at("2026-01-02").cumulative, Decimal("6.5"))
