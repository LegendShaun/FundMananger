from decimal import Decimal
import unittest

from dca import Plans
from fund_store import Store
from simulation import Simulation, subscription


class SimulationTests(unittest.TestCase):
    def test_t_plus_two_uses_calendar_and_only_the_application_nav(self):
        store = Store(":memory:")
        self.addCleanup(store.db.close)
        fund, day = "000001", "2026-09-30"
        store.save_fund(fund, "Fund")
        simulation = Simulation(store)
        plan = Plans(store).save(fund, platform="A", amount="100", confirmation_days=2)
        simulation.record_market_day(fund, day, subscription_open=True)
        self.assertEqual(simulation.check(plan, day, 1, through="2026-10-09"), "waiting_nav")
        simulation.record_market_day(fund, day, nav="5")
        self.assertEqual(simulation.check(plan, day, 1, through="2026-10-08"), "waiting_confirmation")
        self.assertEqual(simulation.check(plan, day, 1, through="2026-10-11"), "filled")
        self.assertEqual(tuple(store.db.execute("SELECT confirmed,nav,shares FROM executions").fetchone()),
                         ("2026-10-09", "5", "20.00"))

    def test_platform_rules_and_daily_total(self):
        store = Store(":memory:")
        self.addCleanup(store.db.close)
        fund, day = "000001", "2026-11-18"
        store.save_fund(fund, "Fund")
        plans = Plans(store)
        simulation = Simulation(store)
        simulation.record_market_day(fund, day, subscription_open=True, nav="2")
        plan = plans.save(fund, platform="支付宝", amount="70", confirmation_days=0)
        self.assertEqual(simulation.check(plan, day, 1), "pending")
        with store.write() as db:
            db.executemany("INSERT INTO subscription_rules VALUES (?,?,?,?,?,?,?)", [
                (fund, day, "支付宝", "limited", "100", "test", 0),
                (fund, day, "同花顺", "limited", "50", "test", 0),
            ])
        self.assertEqual(simulation.check(plan, day, 1), "filled")
        plans.change_state(plan, "ended")
        for platform, amount, expected in (
            ("支付宝", "40", "filled"),
            ("同花顺", "50", "filled"),
        ):
            plan = plans.save(fund, platform=platform, amount=amount, confirmation_days=0)
            self.assertEqual(simulation.check(plan, day, 1), expected)
            if platform == "支付宝":
                self.assertEqual(tuple(store.db.execute(
                    "SELECT capped_amount,shares FROM executions WHERE plan=?", (plan,)).fetchone()),
                    ("30", "15.00"))
            plans.change_state(plan, "ended")

    def test_other_platform_does_not_advance_confirmation(self):
        store = Store(":memory:")
        self.addCleanup(store.db.close)
        fund, day, following = "000001", "2026-11-18", "2026-11-19"
        store.save_fund(fund, "Fund")
        plan = Plans(store).save(fund, platform="支付宝", amount="100", confirmation_days=1)
        simulation = Simulation(store)
        simulation.record_market_day(fund, day, nav="2")
        with store.write() as db:
            db.executemany("INSERT INTO subscription_rules VALUES (?,?,?,?,?,?,?)", [
                (fund, day, "支付宝", "open", None, "test", 0),
                (fund, following, "同花顺", "open", None, "test", 0),
            ])
        self.assertEqual(simulation.check(plan, day, 1, through=following), "waiting_confirmation")
        with store.write() as db:
            db.execute("INSERT INTO subscription_rules VALUES (?,?,?,?,?,?,?)",
                       (fund, following, "支付宝", "limited", "100", "test", 1))
        self.assertEqual(simulation.check(plan, day, 1, through=following), "filled")
        self.assertEqual(tuple(store.db.execute("SELECT nav,confirmed FROM executions").fetchone()),
                         ("2", following))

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
