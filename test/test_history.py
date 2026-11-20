from decimal import Decimal
import unittest

from dca import Plans
from fund_store import Store
from history import History
from ledger import Ledger
from market import Feed, Market, Quote
from simulation import Simulation


class HistoryTests(unittest.TestCase):
    def test_nasdaq_name_reports_profit_one_day_after_its_nav_date(self):
        store = Store(":memory:")
        self.addCleanup(store.db.close)
        Plans(store)
        Simulation(store)
        ledger = Ledger(store)
        market = Market(ledger)
        history = History(ledger)
        fund = "000099"
        store.save_fund(fund, "纳斯达克100指数", holdings=[("A", "2026-11-18", 10, 20, 2)])
        market.manual(fund, "2026-11-18", nav="2")
        market.manual(fund, "2026-11-19", nav="2.1")

        [opening] = history.nav_profits("2026-11-19", fund=fund)
        self.assertIsNone(opening.profit)
        _, profit = history.nav_profits("2026-11-20", fund=fund)
        self.assertEqual((profit.day, profit.nav_day, profit.previous_day, profit.profit),
                         ("2026-11-20", "2026-11-19", "2026-11-18", Decimal("1")))
        market.manual(fund, "2026-11-20", nav="2.3")
        self.assertEqual(list(history.nav_profits("2026-11-22", fund=fund))[-1], profit)
        monday = list(history.nav_profits("2026-11-23", fund=fund))[-1]
        self.assertEqual((monday.day, monday.nav_day, monday.profit),
                         ("2026-11-23", "2026-11-20", Decimal("2")))

    def test_nav_profit_uses_platform_flows_and_corrections(self):
        store = Store(":memory:")
        self.addCleanup(store.db.close)
        Plans(store)
        Simulation(store)
        ledger = Ledger(store)
        market = Market(ledger)
        history = History(ledger)
        fund = "000001"
        store.save_fund(fund, "Fund", holdings=[
            ("A", "2026-01-01", 10, 10, 1),
            ("B", "2026-01-01", 5, 5, 1),
        ])
        market.manual(fund, "2025-12-31", nav="0.9")
        market.manual(fund, "2026-01-01", nav=1)
        market.manual(fund, "2026-01-04", nav=2)
        ledger.record(fund, "A", "buy", "2026-01-02", amount=20, nav=2)
        ledger.record(fund, "A", "cash", "2026-01-03", amount=3)
        ledger.record(fund, "A", "sell", "2026-01-04", nav=2, shares=5, fee=1)

        def latest(platform=None):
            return list(history.nav_profits("2026-01-06", fund=fund, platform=platform))[-1]

        opening, _ = history.nav_profits("2026-01-06", fund=fund)
        self.assertEqual((opening.day, opening.previous_nav, opening.profit),
                         ("2026-01-01", Decimal("0.9"), None))
        self.assertEqual((latest().day, latest().previous_day, latest().profit),
                         ("2026-01-04", "2026-01-01", Decimal(17)))
        self.assertEqual((latest("A").profit, latest("B").profit), (12, 5))
        market.manual(fund, "2026-01-01", nav="1.2")
        self.assertEqual(latest().profit, 14)

    def test_failed_and_repeated_refresh_preserve_latest_nav_profit(self):
        store = Store(":memory:")
        self.addCleanup(store.db.close)
        Plans(store)
        Simulation(store)
        ledger = Ledger(store)
        market = Market(ledger)
        history = History(ledger)
        fund, first, last = "000001", "2026-01-01", "2026-01-02"
        store.save_fund(fund, "Fund", holdings=[("A", first, 10, 10, 1)])

        class Source:
            name = "行情测试"
            offline = False

            def fetch(self, code, start, end):
                if self.offline:
                    raise OSError("offline")
                return Feed(self.name, [Quote(code, first, "1"), Quote(code, last, "2")])

        source = Source()
        self.assertFalse(market.refresh(fund, first, last, [source]))
        expected = list(history.nav_profits(last, fund=fund))
        self.assertEqual((expected[-1].day, expected[-1].profit), (last, Decimal(10)))
        self.assertFalse(market.refresh(fund, first, last, [source]))
        source.offline = True
        self.assertTrue(market.refresh(fund, first, last, [source]))
        self.assertEqual(list(history.nav_profits("2026-01-03", fund=fund)), expected)
        self.assertEqual(list(ledger.events(fund=fund, through=last))[0]["kind"], "initial")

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

    def test_qdii_daily_profit_uses_previous_day_nav_and_confirmation_day_cash_flows(self):
        store = Store(":memory:")
        self.addCleanup(store.db.close)
        Plans(store)
        Simulation(store)
        ledger = Ledger(store)
        market = Market(ledger)
        history = History(ledger)
        for code, name, kind in (
            ("000001", "Domestic", "指数型-股票"),
            ("000002", "Overseas", "指数型-海外股票"),
            ("000003", "Overseas (qdii)", ""),
        ):
            store.save_fund(code, name, kind, holdings=[("A", "2026-11-18", 10, 20, 2)])
            for day, nav in (("2026-11-17", "1.8"), ("2026-11-18", "2"), ("2026-11-19", "2.1")):
                market.manual(code, day, nav=nav)
        ledger.record("000002", "A", "buy", "2026-11-18", confirmed="2026-11-19", amount=20, nav=2)

        self.assertIsNone(history.changes("2026-11-18")["daily_profit"])
        self.assertEqual(history.changes("2026-11-19", fund="000001")["daily_profit"], Decimal("1"))
        for code in ("000002", "000003"):
            self.assertEqual(history.changes("2026-11-19", fund=code)["daily_profit"], Decimal("2"))
        qdii = history.at("2026-11-19", fund="000002")
        self.assertEqual((qdii.nav_day, qdii.value), ("2026-11-19", Decimal("42")))
        self.assertEqual(history.changes("2026-11-19", fund="000002")["invested"], 20)
        self.assertEqual(history.changes("2026-11-19", platform="A")["daily_profit"], Decimal("5"))
        delayed = history.at("2026-11-20", fund="000002")
        self.assertEqual(delayed.daily_profit, Decimal("2"))
        self.assertTrue(delayed.daily_profit_observed)
        self.assertFalse(delayed.holding_observed)
        self.assertFalse(history.at("2026-11-21", fund="000002").daily_profit_observed)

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
