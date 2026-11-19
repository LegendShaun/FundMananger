from calendar import monthrange
from datetime import date, datetime, timedelta, timezone

from fund_store import decimal


def schedule(start, end, frequency, day=1, month_end=True):
    current = start
    while current <= end:
        last = monthrange(current.year, current.month)[1]
        if (frequency == "daily"
                or frequency == "weekly" and current.isoweekday() == day
                or frequency == "monthly" and current.day == (min(day, last) if month_end else day)):
            yield current
        current += timedelta(days=1)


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

    def save(self, fund, *, plan=None, **changes):
        now = datetime.now(timezone.utc).isoformat()
        with self.store.write() as db:
            previous = db.execute("""
                SELECT v.* FROM plan_versions v JOIN plans p ON p.id=v.plan
                WHERE p.fund=? AND (? IS NULL OR p.id=?) ORDER BY p.id DESC,v.version DESC LIMIT 1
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
            version = 1
            if plan is None:
                if db.execute("SELECT 1 FROM plans WHERE fund=? AND state!='ended'", (fund,)).fetchone():
                    raise ValueError("This fund already has an active plan")
                plan = db.execute("INSERT INTO plans(fund,created,state) VALUES (?,?,'running')",
                                  (fund, now)).lastrowid
                db.execute("INSERT INTO plan_events(plan,effective,state) VALUES (?,?,'running')", (plan, now))
            else:
                if not previous or db.execute("SELECT state FROM plans WHERE id=?", (plan,)).fetchone()[0] == "ended":
                    raise ValueError("Select an active plan")
                version = previous["version"] + 1
            db.execute("INSERT OR IGNORE INTO platforms VALUES (?)", (platform,))
            db.execute("""
                INSERT INTO plan_versions(plan,version,effective,platform,amount,frequency,day,rate,
                                          discount,month_end,fixed_fee,confirmation_days)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
            """, (plan, version, now, platform, str(amount), frequency, day, str(rate),
                  str(discount), int(bool(options["month_end"])), str(fixed) if fixed is not None else None,
                  confirmation_days))
            return plan

    def change_state(self, plan, state):
        with self.store.write() as db:
            row = db.execute("SELECT state FROM plans WHERE id=?", (plan,)).fetchone()
            allowed = {"running": {"paused", "ended"}, "paused": {"running", "ended"}, "ended": set()}
            if not row or state not in allowed[row["state"]]:
                raise ValueError("Invalid plan transition")
            db.execute("UPDATE plans SET state=? WHERE id=?", (state, plan))
            db.execute("INSERT INTO plan_events(plan,effective,state) VALUES (?,?,?)",
                       (plan, datetime.now(timezone.utc).isoformat(), state))
