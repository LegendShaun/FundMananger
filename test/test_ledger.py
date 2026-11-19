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

    def test_rounded_shares_drive_fifo_and_market_value_inputs(self):
        buy = self.ledger.record("000001", "A", "buy", "2026-02-08", amount=100, nav=3)
        sale = self.ledger.record("000001", "A", "sell", "2026-02-09", nav=3, shares="10.005", fee=0)
        accounts, sales = self.ledger.replay()
        self.assertEqual(accounts[("000001", "A")].shares, Decimal("33.32"))
        self.assertEqual(sum(part["proceeds"] for part in sales[sale]), Decimal("30.03"))
        row = self.store.db.execute("SELECT shares,shares_rounded FROM transactions WHERE id=?", (buy,)).fetchone()
        self.assertEqual(tuple(row), ("33.33", 1))

    def test_legacy_fractional_redemption_can_close_rounded_lots(self):
        with self.store.write() as db:
            db.executemany("""
                INSERT INTO transactions(fund,platform,kind,day,confirmed,amount,nav,shares,fee)
                VALUES ('000001','B',?,?,?,?,?,?,?)
            """, [
                ("buy", "2026-02-08", "2026-02-08", "1", "3", "0.334", "0"),
                ("buy", "2026-02-09", "2026-02-09", "1", "3", "0.334", "0"),
                ("sell", "2026-02-10", "2026-02-10", None, "3", "20.668", "0"),
            ])
        accounts, sales = self.ledger.replay()
        account = accounts[("000001", "B")]
        self.assertEqual((account.shares, account.cost, account.proceeds),
                         (0, 0, Decimal("61.98")))
        self.assertEqual(sum(part["shares"] for part in next(iter(sales.values()))), Decimal("20.66"))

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

    def test_initial_edit_is_audited_and_invalid_sales_roll_back(self):
        self.ledger.record("000001", "A", "sell", "2026-01-02", nav=2, shares=5, fee=0)
        self.ledger.correct_initial("000001", "New name", "Mixed",
                                    ("A", "2025-12-31", "12", "18", "1.5"))
        account = self.ledger.replay(fund="000001", platform="A")[0][("000001", "A")]
        self.assertEqual((account.shares, account.cost), (7, Decimal("10.5")))
        with self.assertRaises(ValueError):
            self.ledger.correct_initial("000001", "Discard", "",
                                        ("A", "2026-01-01", "4", "6", ""))
        self.assertEqual(self.store.funds()[0]["name"], "New name")
        row = self.store.db.execute("SELECT shares FROM initial_holdings WHERE platform='A'").fetchone()
        self.assertEqual(row["shares"], "12.00")
        audit = self.store.db.execute("SELECT subject,target FROM corrections").fetchall()
        self.assertEqual([tuple(row) for row in audit], [("initial_holding", "000001/A")])

    def test_simulation_is_replayed_and_corrections_are_audited(self):
        plan = self.plans.save("000001", platform="A", amount=100)
        day = "2026-11-18"
        self.simulation.record_market_day("000001", day, subscription_open=True, nav=2)
        self.assertEqual(self.simulation.check(plan, day, 1), "waiting_confirmation")
        self.simulation.record_market_day("000001", "2026-11-19", nav=3)
        self.simulation.check(plan, day, 1, through="2026-11-19")
        self.assertEqual(self.ledger.replay(through=day)[0][("000001", "A")].shares, 10)
        self.assertEqual(self.ledger.replay(through="2026-11-19")[0][("000001", "A")].shares, 60)
        self.ledger.correct_execution(plan, day, platform="B", day=day, amount=120,
                                      nav=2, shares=60, fee=0, failed=False, confirmed="2026-11-20")
        accounts, _ = self.ledger.replay(through="2026-11-19")
        self.assertEqual((accounts[("000001", "A")].shares, accounts[("000001", "B")].shares), (10, 20))
        accounts, _ = self.ledger.replay(through="2026-11-20")
        self.assertEqual((accounts[("000001", "A")].shares, accounts[("000001", "B")].shares), (10, 80))
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM corrections").fetchone()[0], 1)
