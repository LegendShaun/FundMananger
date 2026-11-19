from datetime import date, datetime, timedelta

from dca import CHINA, schedule


def today():
    return datetime.now(CHINA).date()


def local_day(timestamp):
    return datetime.fromisoformat(timestamp).astimezone(CHINA).date()


class Scheduler:
    def __init__(self, simulation, is_closed=None):
        self.simulation = simulation
        self.db = simulation.store.db
        self.is_closed = is_closed or (lambda code, day: False)

    def dates(self, plan, start, end):
        versions = self.db.execute("SELECT * FROM plan_versions WHERE plan=? ORDER BY version",
                                   (plan,)).fetchall()
        events = list(self.db.execute("SELECT * FROM plan_events WHERE plan=? ORDER BY effective,id", (plan,)))
        if not versions or not events:
            return
        versions = iter(versions)
        events = iter(events)
        version = next(versions)
        following_version = next(versions, None)
        state = next(events)
        initial_event = state["id"]
        following_state = next(events, None)
        current = max(start, local_day(version["effective"]))
        while current <= end:
            while following_version and local_day(following_version["effective"]) <= current:
                version, following_version = following_version, next(versions, None)
            while following_state and local_day(following_state["effective"]) <= current:
                state, following_state = following_state, next(events, None)
            resumed_today = state["id"] != initial_event and local_day(state["effective"]) == current
            if state["state"] == "running" and not resumed_today:
                if next(schedule(current, current, version["frequency"],
                                 version["day"], version["month_end"]), None):
                    yield current, version["version"]
            current += timedelta(days=1)

    def run(self, through=None, *, plan_id=None):
        through = through or today()
        statuses = {}
        plans = self.db.execute("""
            SELECT p.*,f.archived
            FROM plans p JOIN funds f ON f.code=p.fund
            WHERE (? IS NULL OR p.id=?)
        """, (plan_id, plan_id)).fetchall()
        for plan in plans:
            current_plan = plan["id"]
            previous = {date.fromisoformat(row["day"]): row for row in self.db.execute(
                "SELECT day,status,version,application_day FROM executions WHERE plan=? AND day<=?", (current_plan, through.isoformat()))}
            if plan["archived"]:
                continue
            scheduled = dict(self.dates(current_plan, local_day(plan["created"]), through))
            for day, version in scheduled.items():
                if day not in previous:
                    status = self.simulation.check(
                        current_plan, day.isoformat(), version,
                        known_closed=self.is_closed(plan["fund"], day), through=through, scheduled=True)
                    if status is not None:
                        statuses[(current_plan, day)] = status
            for day, record in previous.items():
                if record["status"] in {"pending", "waiting_nav", "waiting_confirmation"}:
                    application_day = date.fromisoformat(record["application_day"]) if record["application_day"] else day
                    if application_day <= through:
                        version = record["version"]
                        if record["status"] == "pending" and application_day == day:
                            version = scheduled.get(day, version)
                        status = self.simulation.check(
                            current_plan, day.isoformat(), version,
                            known_closed=self.is_closed(plan["fund"], application_day), through=through, scheduled=True)
                        if status is not None:
                            statuses[(current_plan, day)] = status
        return statuses
