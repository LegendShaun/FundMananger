from calendar import monthrange
from datetime import date, datetime, time, timedelta, timezone

from fund_store import decimal


CHINA = timezone(timedelta(hours=8))


def start_timestamp(day):
    return datetime.combine(date.fromisoformat(str(day)), time.min, CHINA).astimezone(timezone.utc)


def schedule(start, end, frequency, day=1, month_end=True):
    current = start
    while current <= end:
        last = monthrange(current.year, current.month)[1]
        if (frequency == "daily"
                or frequency == "weekly" and current.isoweekday() == day
                or frequency == "monthly" and current.day == (min(day, last) if month_end else day)):
            yield current
        current += timedelta(days=1)


def plan_terms(values):
    frequency = values["frequency"]
    fixed = values["fixed_fee"]
    return (values["platform"], decimal(values["amount"]), frequency,
            values["day"] if frequency != "daily" else None,
            decimal(values["rate"]), decimal(values["discount"]),
            bool(values["month_end"]) if frequency == "monthly" else None,
            decimal(fixed) if fixed not in (None, "") else None, values["confirmation_days"])


class Plans:
    def __init__(self, store):
        self.store = store
        store.db.executescript("""
            CREATE TABLE IF NOT EXISTS plans (
                id INTEGER PRIMARY KEY, fund TEXT NOT NULL REFERENCES funds(code),
                created TEXT NOT NULL,
                state TEXT NOT NULL CHECK(state IN ('running','paused','ended'))
            );
            CREATE UNIQUE INDEX IF NOT EXISTS one_active_plan ON plans(fund) WHERE state != 'ended';
            CREATE TABLE IF NOT EXISTS plan_versions (
                plan INTEGER REFERENCES plans(id), version INTEGER, effective TEXT NOT NULL,
                platform TEXT NOT NULL REFERENCES platforms(name), amount TEXT NOT NULL,
                frequency TEXT NOT NULL, day INTEGER NOT NULL, rate TEXT NOT NULL,
                discount TEXT NOT NULL, month_end INTEGER NOT NULL, PRIMARY KEY(plan,version)
            );
            CREATE TABLE IF NOT EXISTS plan_events (
                id INTEGER PRIMARY KEY, plan INTEGER NOT NULL REFERENCES plans(id),
                effective TEXT NOT NULL, state TEXT NOT NULL
            );
        """)
        with store.write() as db:
            columns = {row[1] for row in db.execute("PRAGMA table_info(plan_versions)")}
            if "fixed_fee" not in columns:
                db.execute("ALTER TABLE plan_versions ADD COLUMN fixed_fee TEXT")
            if "confirmation_days" not in columns:
                db.execute("ALTER TABLE plan_versions ADD COLUMN confirmation_days INTEGER NOT NULL DEFAULT 1")

    def save(self, fund, *, plan=None, start_day=None, **changes):
        now = datetime.now(timezone.utc)
        today = now.astimezone(CHINA).date()
        start_day = date.fromisoformat(str(start_day)) if start_day is not None else None
        with self.store.write() as db:
            previous = db.execute("""
                SELECT v.* FROM plan_versions v JOIN plans p ON p.id=v.plan
                WHERE p.fund=? AND (? IS NULL OR p.id=?)
                ORDER BY (p.state!='ended') DESC,p.id DESC,v.version DESC LIMIT 1
            """, (fund, plan, plan)).fetchone()
            options = dict(platform="", amount=0, frequency="daily", day=1, rate=0, discount=10,
                           month_end=True, fixed_fee=None, confirmation_days=1)
            if previous:
                options.update({key: previous[key] for key in options})
            if changes.keys() - options.keys():
                raise ValueError("Unknown plan parameter")
            options.update(changes)
            platform = options["platform"].strip()
            amount, rate, discount = (decimal(options[key]) for key in ("amount", "rate", "discount"))
            fixed = decimal(options["fixed_fee"]) if options["fixed_fee"] not in (None, "") else None
            frequency, day = options["frequency"], int(options["day"])
            confirmation_days = int(options["confirmation_days"])
            if (not platform or amount <= 0 or rate > 100 or discount > 10
                    or (fixed is not None and fixed >= amount)
                    or not 0 <= confirmation_days <= 30
                    or frequency not in {"daily", "weekly", "monthly"}
                    or not 1 <= day <= (7 if frequency == "weekly" else 31)):
                raise ValueError("Invalid plan parameters")
            active = db.execute("SELECT archived FROM funds WHERE code=?", (fund,)).fetchone()
            if not active or active["archived"]:
                raise ValueError("Select an active fund")
            options.update(platform=platform, day=day, confirmation_days=confirmation_days)
            current = db.execute("SELECT id,created FROM plans WHERE fund=? AND state!='ended'", (fund,)).fetchone()
            if plan is not None and (not current or current["id"] != plan or not previous):
                raise ValueError("Select an active plan")
            current_start = datetime.fromisoformat(current["created"]).astimezone(CHINA).date() if current else None
            if plan is not None and start_day is not None and start_day != current_start:
                self.move_start(db, plan, start_day, current_start)
                current_start = start_day
                previous = db.execute("SELECT * FROM plan_versions WHERE plan=? AND version=?",
                                      (plan, previous["version"])).fetchone()
            if current and previous and previous["plan"] == current["id"] and plan_terms(previous) == plan_terms(options):
                if start_day is None or current_start == start_day:
                    return current["id"]
            if plan is None and current:
                raise ValueError("This fund already has an active plan")
            if plan is None:
                version = 1
                effective = now if start_day in (None, today) else start_timestamp(start_day)
                plan = db.execute("INSERT INTO plans(fund,created,state) VALUES (?,?,'running')",
                                  (fund, effective.isoformat())).lastrowid
                db.execute("INSERT INTO plan_events(plan,effective,state) VALUES (?,?,'running')",
                           (plan, min(now, effective).isoformat()))
            else:
                version = previous["version"]
                previous_effective = datetime.fromisoformat(previous["effective"])
                effective = previous_effective
                has_executions = db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='executions'").fetchone()
                accepted = has_executions and db.execute("""
                    SELECT 1 FROM executions WHERE plan=? AND version=? AND status!='pending' LIMIT 1
                """, (plan, version)).fetchone()
                if previous_effective.astimezone(CHINA).date() < today or accepted:
                    version += 1
                    effective = max(now, previous_effective)
            db.execute("INSERT OR IGNORE INTO platforms VALUES (?)", (platform,))
            db.execute("""
                INSERT INTO plan_versions(plan,version,effective,platform,amount,frequency,day,rate,
                                          discount,month_end,fixed_fee,confirmation_days)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(plan,version) DO UPDATE SET platform=excluded.platform,amount=excluded.amount,
                    frequency=excluded.frequency,day=excluded.day,rate=excluded.rate,discount=excluded.discount,
                    month_end=excluded.month_end,fixed_fee=excluded.fixed_fee,confirmation_days=excluded.confirmation_days
            """, (plan, version, effective.isoformat(), platform, str(amount), frequency, day, str(rate),
                  str(discount), int(bool(options["month_end"])), str(fixed) if fixed is not None else None,
                  confirmation_days))
            return plan

    @staticmethod
    def move_start(db, plan, start_day, previous_start):
        effective = start_timestamp(start_day).isoformat()
        db.execute("UPDATE plans SET created=? WHERE id=?", (effective, plan))
        if start_day < previous_start:
            db.execute("""
                UPDATE plan_versions SET effective=?
                WHERE plan=? AND version=(SELECT MIN(version) FROM plan_versions WHERE plan=?)
                AND datetime(effective)>datetime(?)
            """, (effective, plan, plan, effective))
            db.execute("""
                UPDATE plan_events SET effective=?
                WHERE id=(SELECT id FROM plan_events WHERE plan=? ORDER BY effective,id LIMIT 1)
                AND datetime(effective)>datetime(?)
            """, (effective, plan, effective))
        elif db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='executions'").fetchone():
            db.execute("""
                DELETE FROM executions WHERE plan=? AND day<? AND status='pending'
                AND (application_day IS NULL OR application_day=day)
            """, (plan, start_day.isoformat()))

    def merge_duplicate_versions(self):
        with self.store.write() as db:
            kept = None
            merged = 0
            for row in db.execute("SELECT * FROM plan_versions ORDER BY plan,version").fetchall():
                terms = (row["plan"], plan_terms(row))
                if kept is None or terms != kept[0]:
                    kept = (terms, row["version"])
                    continue
                db.execute("UPDATE executions SET version=? WHERE plan=? AND version=?",
                           (kept[1], row["plan"], row["version"]))
                db.execute("DELETE FROM plan_versions WHERE plan=? AND version=?", (row["plan"], row["version"]))
                merged += 1
            return merged

    def change_state(self, plan, state):
        with self.store.write() as db:
            row = db.execute("SELECT state FROM plans WHERE id=?", (plan,)).fetchone()
            allowed = {"running": {"paused", "ended"}, "paused": {"running", "ended"}, "ended": set()}
            if not row or state not in allowed[row["state"]]:
                raise ValueError("Invalid plan transition")
            db.execute("UPDATE plans SET state=? WHERE id=?", (state, plan))
            db.execute("INSERT INTO plan_events(plan,effective,state) VALUES (?,?,?)",
                       (plan, datetime.now(timezone.utc).isoformat(), state))
