from decimal import Decimal
import unittest

from dca import Plans
from fund_store import Store
from ledger import Ledger
from market import Feed, Market, Quote
from simulation import Simulation


class Source:
    def __init__(self, name, nav):
        self.name, self.nav = name, nav

    def fetch(self, code, start, end):
        return Feed(self.name, [Quote(code, end, self.nav, True)])


class MarketTests(unittest.TestCase):
    def test_exact_day_lookup_requires_matching_sources(self):
        day = "2026-01-02"
        self.assertIsNone(Market.lookup_nav("000001", day, []))
        self.assertEqual(Decimal(Market.lookup_nav("000001", day, [Source("A", "2"), Source("B", "2.00")])), 2)
        with self.assertRaises(ValueError):
            Market.lookup_nav("000001", day, [Source("A", "2"), Source("B", "3")])

    def test_conflict_does_not_create_quote_and_manual_reprices_simulation(self):
        store = Store(":memory:")
        self.addCleanup(store.db.close)
        store.save_fund("000001", "Fund")
        plan = Plans(store).save("000001", platform="A", amount=100, confirmation_days=0)
        simulation = Simulation(store)
        ledger = Ledger(store)
        market = Market(ledger)
        day = "2026-01-02"
        errors = market.refresh("000001", day, day, [Source("A", "2"), Source("B", "3")])
        self.assertEqual(len(errors), 1)
        self.assertEqual(simulation.check(plan, day, 1), "pending")
        market.manual("000001", day, nav="2", opened=True)
        self.assertEqual(simulation.check(plan, day, 1), "filled")
        market.manual("000001", day, nav="2.5")
        self.assertEqual(ledger.replay()[0][("000001", "A")].shares, Decimal(40))
        self.assertFalse(market.refresh("000001", day, day, [Source("A", "1")]))
        self.assertEqual(market.metadata(store.db, "000001", day)["nav"], "2.5")
