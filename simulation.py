from datetime import date
from fund_store import decimal


def subscription(amount, rate, discount, nav, fixed_fee=None):
    amount, rate, discount, nav = map(decimal, (amount, rate, discount, nav))
    if amount <= 0 or nav <= 0 or rate > 100 or discount > 10:
        raise ValueError("Invalid subscription input")
    if fixed_fee is not None:
        fee = decimal(fixed_fee)
        if fee >= amount:
            raise ValueError("Fixed subscription fee must be smaller than amount")
        return fee, (amount - fee) / nav
    net = amount / (1 + rate * discount / 1000)
    return amount - net, net / nav


class Simulation:
    def __init__(self, store):
        self.store = store
        store.db.executescript("""
            CREATE TABLE IF NOT EXISTS executions (
                plan INTEGER NOT NULL, day TEXT NOT NULL, version INTEGER NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('pending','waiting_nav','failed','filled')),
                nav TEXT, fee TEXT, shares TEXT,
                PRIMARY KEY(plan,day), FOREIGN KEY(plan,version) REFERENCES plan_versions(plan,version)
            );
            CREATE TABLE IF NOT EXISTS market_days (
                fund TEXT NOT NULL REFERENCES funds(code), day TEXT NOT NULL,
                subscription_open INTEGER CHECK(subscription_open IN (0,1)),
                nav TEXT, PRIMARY KEY(fund,day)
            );
        """)

    def record_market_day(self, fund, day, *, subscription_open=None, nav=None):
        day = date.fromisoformat(day).isoformat()
        if subscription_open not in (None, True, False):
            raise ValueError("Invalid subscription status")
        if nav is not None:
            nav = decimal(nav)
            if nav <= 0:
                raise ValueError("NAV must be positive")
        with self.store.write() as db:
            db.execute("""
                INSERT INTO market_days VALUES (?,?,?,?) ON CONFLICT(fund,day) DO UPDATE SET
                    subscription_open=COALESCE(excluded.subscription_open,market_days.subscription_open),
                    nav=COALESCE(excluded.nav,market_days.nav)
            """, (fund, day, subscription_open, str(nav) if nav is not None else None))

    def check(self, plan, day, version, *, known_closed=False):
        day = date.fromisoformat(day).isoformat()
        with self.store.write() as db:
            previous = db.execute("SELECT status FROM executions WHERE plan=? AND day=?",
                                  (plan, day)).fetchone()
            if previous and previous["status"] in ("filled", "failed"):
                return previous["status"]
            terms = db.execute("""
                SELECT v.*, m.subscription_open, m.nav FROM plan_versions v
                JOIN plans p ON p.id=v.plan
                LEFT JOIN market_days m ON m.fund=p.fund AND m.day=?
                WHERE v.plan=? AND v.version=?
            """, (day, plan, version)).fetchone()
            if terms is None:
                raise ValueError("Unknown plan version")
            conflict_table = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='quote_conflicts'").fetchone()
            conflict = conflict_table and db.execute("""
                SELECT 1 FROM quote_conflicts c JOIN plans p ON p.fund=c.fund
                WHERE p.id=? AND c.day=?
            """, (plan, day)).fetchone()
            status = "pending"
            fee = shares = nav = None
            if not conflict and (terms["subscription_open"] == 0
                                 or (terms["subscription_open"] is None and known_closed)):
                status = "failed"
            elif not conflict and terms["subscription_open"] == 1:
                status = "waiting_nav"
                if terms["nav"] is not None:
                    nav = terms["nav"]
                    fee, shares = subscription(terms["amount"], terms["rate"], terms["discount"],
                                               nav, terms["fixed_fee"])
                    status = "filled"
            db.execute("""
                INSERT INTO executions VALUES (?,?,?,?,?,?,?) ON CONFLICT(plan,day) DO UPDATE SET
                    version=excluded.version,status=excluded.status,nav=excluded.nav,
                    fee=excluded.fee,shares=excluded.shares
                WHERE executions.version IS NOT excluded.version OR executions.status IS NOT excluded.status
                   OR executions.nav IS NOT excluded.nav OR executions.fee IS NOT excluded.fee
                   OR executions.shares IS NOT excluded.shares
            """, (plan, day, version, status, nav,
                  str(fee) if fee is not None else None, str(shares) if shares is not None else None))
            return status
