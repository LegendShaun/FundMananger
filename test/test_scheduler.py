from datetime import date, timedelta
from decimal import Decimal
import unittest

from application import Application
from dca import Plans
from fund_store import Store
from scheduler import Scheduler, today
from simulation import Simulation


class SchedulerTests(unittest.TestCase):
    def test_backdated_plan_generates_only_its_eligible_days(self):
        app = Application(":memory:")
        self.addCleanup(app.close)
        start = date(2026, 11, 18)
        through = start + timedelta(days=2)
        for code in ("000001", "000002"):
            app.store.save_fund(code, code)
        plan = app.plans.save("000001", start_day=start, platform="A", amount=100, confirmation_days=0)
        app.plans.save("000002", start_day=start, platform="A", amount=100)
        app.simulation.record_market_day("000001", start.isoformat(), subscription_open=True, nav=2)
        self.assertEqual(app.scheduler.run(start - timedelta(days=1), plan_id=plan), {})
        self.assertEqual(app.scheduler.run(through, plan_id=plan), {
            (plan, start): "filled",
            (plan, start + timedelta(days=1)): "pending",
            (plan, through): "pending",
        })
        app.scheduler.run(through, plan_id=plan)
        self.assertEqual(app.store.db.execute("SELECT COUNT(*) FROM executions").fetchone()[0], 3)

    def test_future_plan_keeps_a_pause_set_before_it_starts(self):
        app = Application(":memory:")
        self.addCleanup(app.close)
        app.store.save_fund("000001", "Fund")
        start = today() + timedelta(days=2)
        plan = app.plans.save("000001", start_day=start, platform="A", amount=100)
        self.assertEqual(list(app.scheduler.dates(plan, today(), start)), [(start, 1)])
        app.plans.change_state(plan, "paused")
        self.assertEqual(app.scheduler.run(start), {})

    def test_edit_reuses_plan_and_updates_pending_work_on_the_effective_day(self):
        app = Application(":memory:")
        self.addCleanup(app.close)
        app.store.save_fund("000001", "Fund")
        current = today()
        plan = app.plans.save("000001", start_day=current - timedelta(days=1), platform="A", amount=100)
        app.scheduler.run(current)
        self.assertEqual(app.plans.save("000001", plan=plan, confirmation_days=2), plan)
        app.scheduler.run(current)
        rows = app.store.db.execute("""
            SELECT e.plan, v.confirmation_days FROM executions e JOIN plan_versions v
            ON v.plan=e.plan AND v.version=e.version ORDER BY e.day
        """)
        self.assertEqual([tuple(row) for row in rows], [(plan, 1), (plan, 2)])

    def test_edit_start_backfills_and_postponing_keeps_accepted_executions(self):
        app = Application(":memory:")
        self.addCleanup(app.close)
        fund = "000001"
        app.store.save_fund(fund, "Fund")
        first = date(2026, 11, 18)
        later = date(2026, 11, 20)
        plan = app.plans.save(fund, start_day=later, platform="A", amount=100, confirmation_days=0)
        self.assertEqual(app.plans.save(fund, plan=plan, start_day=first), plan)
        app.simulation.record_market_day(fund, first.isoformat(), subscription_open=True, nav=2)
        app.scheduler.run(later, plan_id=plan)
        self.assertEqual([tuple(row) for row in app.store.db.execute(
            "SELECT day,status FROM executions ORDER BY day")],
            [("2026-11-18", "filled"), ("2026-11-19", "pending"), ("2026-11-20", "pending")])
        self.assertEqual(app.plans.save(fund, plan=plan, start_day=later), plan)
        self.assertIsNone(app.simulation.check(plan, "2026-11-19", 1, scheduled=True))
        app.scheduler.run(later, plan_id=plan)
        self.assertEqual([tuple(row) for row in app.store.db.execute(
            "SELECT day,status FROM executions ORDER BY day")],
            [("2026-11-18", "filled"), ("2026-11-20", "pending")])

    def test_plan_created_before_dawn_uses_the_same_beijing_trading_date(self):
        store = Store(":memory:")
        self.addCleanup(store.db.close)
        store.save_fund("000001", "Fund")
        plan = Plans(store).save("000001", platform="A", amount=100)
        sim = Simulation(store)
        scheduler = Scheduler(sim)
        day = date(2026, 11, 19)
        with store.write() as db:
            created = "2026-11-18T17:25:00+00:00"
            db.execute("UPDATE plans SET created=?", (created,))
            db.execute("UPDATE plan_versions SET effective=?", (created,))
            db.execute("UPDATE plan_events SET effective=?", (created,))
        sim.record_market_day("000001", "2026-11-18", subscription_open=True, nav=5)
        self.assertEqual(scheduler.run(day), {(plan, day): "pending"})
        sim.record_market_day("000001", day.isoformat(), subscription_open=True)
        self.assertEqual(scheduler.run(day), {(plan, day): "waiting_nav"})
        sim.record_market_day("000001", day.isoformat(), nav=4)
        self.assertEqual(scheduler.run(day), {(plan, day): "waiting_confirmation"})
        confirmation = date(2026, 11, 20)
        sim.record_market_day("000001", confirmation.isoformat(), nav=8, subscription_open=False)
        self.assertEqual(scheduler.run(confirmation)[(plan, day)], "filled")
        row = store.db.execute("SELECT day, confirmed, nav, shares FROM executions WHERE day=?",
                               (day.isoformat(),)).fetchone()
        self.assertEqual(tuple(row), (day.isoformat(), confirmation.isoformat(), "4", "25.00"))
        self.assertEqual(scheduler.run(confirmation), {})

    def test_pause_skip_resume_and_delayed_nav(self):
        store = Store(":memory:")
        self.addCleanup(store.db.close)
        store.save_fund("000001", "Fund")
        plans = Plans(store)
        plan = plans.save("000001", platform="A", amount=100, confirmation_days=0)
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

    def test_moved_applications_use_original_plan_date_and_corrected_nav(self):
        app = Application(":memory:")
        self.addCleanup(app.close)
        planned = "2026-11-19"
        applied = "2026-11-18"
        for code in ("000001", "000002"):
            app.store.save_fund(code, "Fund")
            app.simulation.record_market_day(code, applied, subscription_open=True, nav=5)
            app.simulation.record_market_day(code, planned, nav=4)
        pending = app.plans.save("000001", platform="A", amount=100)
        filled = app.plans.save("000002", platform="A", amount=100, confirmation_days=0)
        with app.store.write() as db:
            created = "2026-11-19T00:00:00+00:00"
            db.execute("UPDATE plans SET created=?", (created,))
            db.execute("UPDATE plan_versions SET effective=?", (created,))
            db.execute("UPDATE plan_events SET effective=?", (created,))
        self.assertEqual(app.simulation.check(pending, planned, 1), "pending")
        app.simulation.record_market_day("000002", planned, subscription_open=True)
        self.assertEqual(app.simulation.check(filled, planned, 1), "filled")

        self.assertEqual(app.ledger.change_simulation_application_dates(applied), 2)
        self.assertEqual(app.ledger.change_simulation_application_dates(applied), 0)
        self.assertEqual(app.scheduler.run(date.fromisoformat(planned)), {(pending, date.fromisoformat(planned)): "filled"})
        actual = app.store.db.execute("SELECT day, application_day, confirmed, nav, shares FROM executions ORDER BY plan")
        self.assertEqual([tuple(row) for row in actual], [(planned, applied, planned, "5", "20.00")] * 2)
        self.assertEqual(app.ledger.events(fund="000001")[0]["day"], applied)
        self.assertEqual(app.history.changes(applied, fund="000001")["daily_profit"], 0)
        self.assertEqual(app.history.changes(planned, fund="000001")["daily_profit"], Decimal("-20.00"))
        self.assertEqual(app.history.at(planned, fund="000002").shares, Decimal("20.00"))
