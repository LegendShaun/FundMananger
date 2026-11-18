import unittest
from fund_store import Store


class FundTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.db.close)

    def test_multi_platform(self):
        self.store.save_fund("000001", "Fund", holdings=[
            ("A", "2026-01-01", "10", "12", "1.2"),
            ("B", "2026-01-01", "20", "22", "1.1"),
        ])
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM initial_holdings").fetchone()[0], 2)
        with self.assertRaises(ValueError):
            self.store.delete("000001")
        self.store.archive("000001")
        self.assertEqual(len(self.store.funds(True)), 1)

    def test_invalid_holding_rolls_back_fund(self):
        with self.assertRaises(ValueError):
            self.store.save_fund("000001", "Fund", holdings=[("A", "2026-01-01", 10, 12, 1)])
        self.assertEqual(self.store.funds(), [])

    def test_order_and_delete(self):
        self.store.save_fund("000001", "One")
        self.store.save_fund("000002", "Two")
        self.store.move("000002", -1)
        self.assertEqual([row["code"] for row in self.store.funds()], ["000002", "000001"])
        self.store.delete("000001")
        self.assertEqual(len(self.store.funds()), 1)
