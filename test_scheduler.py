from datetime import date
import unittest

from dca import Plans
from fund_store import Store
from scheduler import Scheduler
from simulation import Simulation


class SchedulerTests(unittest.TestCase):
    def test_pause_skip_resume_and_delayed_nav(self):
        store = Store(":memory:")
        self.addCleanup(store.db.close)
        store.save_fund("000001", "Fund")
        plans = Plans(store)
        plan = plans.save("000001", platform="A", amount=100)
        sim = Simulation(store)
        scheduler = Scheduler(sim)
        with store.write() as db:
            start = "2026-03-01T00:00:00+00:00"
            db.execute("UPDATE plans SET created=?", (start,))
            db.execute("UPDATE plan_versions SET effective=?", (start,))
            db.execute("UPDATE plan_events SET effective=?", (start,))
            db.executemany("INSERT INTO plan_events(plan,effective,state) VALUES (?,?,?)", [
                (plan, "2026-03-02T00:00:00+00:00", "paused"),
                (plan, "2026-03-04T00:00:00+00:00", "running")])
        sim.record_market_day("000001", "2026-03-05", subscription_open=False)
        statuses = scheduler.run(date(2026, 3, 5))
        self.assertEqual(statuses, {(plan, date(2026, 3, 1)): "pending",
                                    (plan, date(2026, 3, 5)): "failed"})
        sim.record_market_day("000001", "2026-03-01", subscription_open=True, nav=2)
        self.assertEqual(scheduler.run(date(2026, 3, 5)), {(plan, date(2026, 3, 1)): "filled"})
        self.assertEqual(scheduler.run(date(2026, 3, 5)), {})
