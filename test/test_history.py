from decimal import Decimal
import unittest

from dca import Plans
from fund_store import Store
from history import History
from ledger import Ledger
from market import Market
from simulation import Simulation


class HistoryTests(unittest.TestCase):
    def test_observations_exclude_days_filled_in_for_valuation(self):
        store = Store(":memory:")
        self.addCleanup(store.db.close)
        Plans(store)
        Simulation(store)
        ledger = Ledger(store)
        market = Market(ledger)
        history = History(ledger)
        store.save_fund("000001", "Held", holdings=[("A", "2026-01-01", 10, 10, 1)])
        store.save_fund("000002", "Not held")
        market.manual("000001", "2026-01-08", nav=2)
        market.manual("000002", "2026-01-09", nav=3)
        rows = list(history.series("2026-01-02", "2026-01-31", platform="A"))
        self.assertEqual([row.day for row in rows if row.holding_observed], ["2026-01-08"])
        self.assertEqual(rows[-1].value, Decimal(20))
        ledger.record("000001", "A", "buy", "2026-01-15", amount=2, nav=2)
        self.assertEqual([row.day for row in history.series("2026-01-02", "2026-01-31")
                          if row.holding_observed], ["2026-01-08", "2026-01-15"])

    def test_daily_profit_excludes_purchase_principal_and_reflects_net_redemption_and_dividends(self):
        store = Store(":memory:")
        self.addCleanup(store.db.close)
        Plans(store)
        Simulation(store)
        ledger = Ledger(store)
        market = Market(ledger)
        history = History(ledger)
        store.save_fund("000001", "Fund", holdings=[("A", "2026-01-01", 10, 10, 1)])
        market.manual("000001", "2026-01-01", nav=1)
        market.manual("000001", "2026-01-02", nav=2)
        ledger.record("000001", "A", "buy", "2026-01-02", amount=20, nav=2)
        ledger.record("000001", "A", "cash", "2026-01-03", amount=3)
        ledger.record("000001", "A", "sell", "2026-01-04", nav=2, shares=5, fee=1)
        timeline = list(history.timeline("2026-01-02", "2026-01-04", fund="000001", platform="A"))
        self.assertEqual([(row.day, changes["daily_profit"], changes["investment_profit"], changes["invested"])
                          for row, changes in timeline if row.holding_observed],
                         [("2026-01-02", 10, 10, 20), ("2026-01-03", 3, 3, 0), ("2026-01-04", -1, -1, 0)])
        [(_, no_data)] = history.timeline("2026-01-02", "2026-01-02", platform="B")
        self.assertEqual(no_data["investment_profit"], 0)

    def test_daily_profit_skips_only_the_fund_and_platform_opened_that_day(self):
        store = Store(":memory:")
        self.addCleanup(store.db.close)
        Plans(store)
        Simulation(store)
        ledger = Ledger(store)
        market = Market(ledger)
        history = History(ledger)
        store.save_fund("000001", "Fund", holdings=[
            ("A", "2026-01-01", 10, 10, 1),
            ("B", "2026-01-02", 10, 10, 1),
        ])
        for day, nav in (("2026-01-01", "1"), ("2026-01-02", "1.2"), ("2026-01-03", "1.3")):
            market.manual("000001", day, nav=nav)
        store.save_fund("000002", "Other", holdings=[("A", "2026-01-02", 10, 10, 1)])
        market.manual("000002", "2026-01-02", nav=3)
        market.manual("000002", "2026-01-03", nav="3.2")

        rows = list(history.timeline("2026-01-01", "2026-01-03"))
        self.assertEqual([delta["daily_profit"] for _, delta in rows], [None, Decimal("2"), Decimal("4")])
        self.assertTrue(all(row.holding_observed for row, _ in rows))
        self.assertEqual(history.changes("2026-01-02", fund="000001")["daily_profit"], 2)
        self.assertEqual(history.changes("2026-01-02", platform="A")["daily_profit"], 2)
        self.assertIsNone(history.changes("2026-01-02", fund="000002")["daily_profit"])
        self.assertIsNone(history.changes("2026-01-02", platform="B")["daily_profit"])

    def test_correcting_the_opening_date_recalculates_daily_profit(self):
        store = Store(":memory:")
        self.addCleanup(store.db.close)
        Plans(store)
        Simulation(store)
        ledger = Ledger(store)
        market = Market(ledger)
        history = History(ledger)
        store.save_fund("000001", "Fund", holdings=[("A", "2026-01-02", 10, 10, 1)])
        market.manual("000001", "2026-01-01", nav="1.25")
        market.manual("000001", "2026-01-02", nav="1.32")
        filters = dict(fund="000001", platform="A")
        self.assertIsNone(history.changes("2026-01-02", **filters)["daily_profit"])
        history.rebuild("2026-01-02", **filters)
        ledger.correct_initial("000001", "Fund", "", ("A", "2026-01-01", 10, 10, ""))
        self.assertEqual(store.db.execute("SELECT count(*) FROM daily_snapshots").fetchone()[0], 0)
        self.assertIsNone(history.changes("2026-01-01", **filters)["daily_profit"])
        self.assertEqual(history.changes("2026-01-02", **filters)["daily_profit"], Decimal("0.70"))

    def test_daily_profit_is_unavailable_without_a_previous_valuation(self):
        store = Store(":memory:")
        self.addCleanup(store.db.close)
        Plans(store)
        Simulation(store)
        ledger = Ledger(store)
        market = Market(ledger)
        history = History(ledger)
        store.save_fund("000001", "Fund", holdings=[("A", "2026-01-01", 10, 10, 1)])
        market.manual("000001", "2026-01-03", nav=2)
        [(snapshot, changes)] = history.timeline("2026-01-03", "2026-01-03")
        self.assertEqual(snapshot.cumulative, 10)
        self.assertIsNone(changes["daily_profit"])
        self.assertIsNone(changes["investment_profit"])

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
