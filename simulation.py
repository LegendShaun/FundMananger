from datetime import date, timedelta
from exchange_calendar import exchange_closed
from fund_store import decimal, positive_shares, round_shares

PLATFORM_RULE_REQUIRED = {"支付宝", "支付宝app", "蚂蚁财富", "蚂蚁基金", "同花顺", "同花顺爱基金", "爱基金", "天天基金"}

EXECUTION_SCHEMA = """
    plan INTEGER NOT NULL, day TEXT NOT NULL, version INTEGER NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('pending','waiting_nav','waiting_confirmation','failed','filled')),
    nav TEXT, fee TEXT, shares TEXT, confirmed TEXT, application_day TEXT,
    PRIMARY KEY(plan,day), FOREIGN KEY(plan,version) REFERENCES plan_versions(plan,version)
"""


def subscription_fee(amount, rate, discount, fixed_fee=None):
    amount, rate, discount = map(decimal, (amount, rate, discount))
    if amount <= 0 or rate > 100 or discount > 10:
        raise ValueError("Invalid subscription input")
    if fixed_fee is not None:
        fee = decimal(fixed_fee)
        if fee >= amount:
            raise ValueError("Fixed subscription fee must be smaller than amount")
        return fee
    return amount - amount / (1 + rate * discount / 1000)


def subscription(amount, rate, discount, nav, fixed_fee=None):
    amount, nav = map(decimal, (amount, nav))
    if not nav:
        raise ValueError("净值必须大于零")
    fee = subscription_fee(amount, rate, discount, fixed_fee)
    return fee, round_shares((amount - fee) / nav)


def correction_amounts(amount, nav, shares, *, rate, discount, fixed_fee=None):
    """Calculate one missing order value using the original plan fee or an actual fixed fee."""
    values = tuple(None if value in ("", None) else decimal(value) for value in (amount, nav, shares))
    if values.count(None) != 1 or 0 in values:
        raise ValueError("请填写两项大于零的交易数据")
    amount, nav, shares = values
    if shares is not None:
        shares = positive_shares(shares)
    if amount is None:
        net = nav * shares
        if fixed_fee not in ("", None):
            fee = decimal(fixed_fee)
            return net + fee, nav, shares, fee
        rate, discount = map(decimal, (rate, discount))
        fee = net * rate * discount / 1000
        return net + fee, nav, shares, fee

    fixed = fixed_fee if fixed_fee not in ("", None) else None
    if nav is None:
        fee = subscription_fee(amount, rate, discount, fixed)
        return amount, (amount - fee) / shares, shares, fee
    fee, shares = subscription(amount, rate, discount, nav, fixed)
    return amount, nav, positive_shares(shares), fee


class Simulation:
    def __init__(self, store, *, direct_source=None):
        self.store = store
        self.direct_source = direct_source
        store.db.executescript(f"""
            CREATE TABLE IF NOT EXISTS executions ({EXECUTION_SCHEMA});
            CREATE TABLE IF NOT EXISTS market_days (
                fund TEXT NOT NULL REFERENCES funds(code), day TEXT NOT NULL,
                subscription_open INTEGER CHECK(subscription_open IN (0,1)),
                nav TEXT, PRIMARY KEY(fund,day)
            );
            CREATE TABLE IF NOT EXISTS quote_sources (
                fund TEXT NOT NULL, day TEXT NOT NULL, nav_source TEXT, status_source TEXT,
                published TEXT, updated TEXT NOT NULL, PRIMARY KEY(fund,day),
                FOREIGN KEY(fund,day) REFERENCES market_days(fund,day)
            );
            CREATE TABLE IF NOT EXISTS subscription_rules (
                fund TEXT NOT NULL REFERENCES funds(code) ON DELETE CASCADE,
                day TEXT NOT NULL, platform TEXT NOT NULL,
                state TEXT NOT NULL CHECK(state IN ('open','closed','limited')),
                daily_limit TEXT CHECK(daily_limit IS NULL OR state='limited'),
                source TEXT NOT NULL, observed_only INTEGER NOT NULL CHECK(observed_only IN (0,1)),
                PRIMARY KEY(fund,day,platform)
            );
        """)
        self.upgrade_executions()
        with store.write() as db:
            if "capped_amount" not in {row[1] for row in db.execute("PRAGMA table_info(executions)")}:
                db.execute("ALTER TABLE executions ADD COLUMN capped_amount TEXT")

    def upgrade_executions(self):
        db = self.store.db
        columns = {row[1] for row in db.execute("PRAGMA table_info(executions)")}
        if "confirmed" in columns:
            if "application_day" not in columns:
                with self.store.write():
                    self.add_application_day(db)
            return
        # Recreate the old status constraint while keeping primary keys for existing corrections.
        db.execute("PRAGMA foreign_keys = OFF")
        try:
            with self.store.write():
                if any(row[1] == "confirmed" for row in db.execute("PRAGMA table_info(executions)")):
                    self.add_application_day(db)
                    return
                db.execute(f"CREATE TABLE executions_new ({EXECUTION_SCHEMA})")
                db.execute("""
                    INSERT INTO executions_new(plan,day,version,status,nav,fee,shares,confirmed)
                    SELECT plan,day,version,status,nav,fee,shares,
                    CASE WHEN status='filled' THEN day END FROM executions
                """)
                db.execute("DROP TABLE executions")
                db.execute("ALTER TABLE executions_new RENAME TO executions")
                if db.execute("SELECT 1 FROM sqlite_master WHERE name='daily_snapshots'").fetchone():
                    db.execute("DELETE FROM daily_snapshots")
        finally:
            db.execute("PRAGMA foreign_keys = ON")

    @staticmethod
    def add_application_day(db):
        if not any(row[1] == "application_day" for row in db.execute("PRAGMA table_info(executions)")):
            db.execute("ALTER TABLE executions ADD COLUMN application_day TEXT")

    @staticmethod
    def confirmation_day(db, fund, day, through, delay, platform=""):
        if delay == 0:
            return day
        if delay == 2:
            current = date.fromisoformat(day)
            cutoff = date.fromisoformat(through)
            remaining = delay
            while current < cutoff:
                current += timedelta(days=1)
                if not exchange_closed(current):
                    remaining -= 1
                    if remaining == 0:
                        return current.isoformat()
            return None
        # An effective announcement sets terms but does not show that a later trading day has elapsed.
        observed = {row["day"] for row in db.execute("""
            SELECT m.day FROM market_days m LEFT JOIN quote_sources s USING(fund,day)
            WHERE m.fund=? AND m.day>? AND m.day<=?
                AND (m.nav IS NOT NULL OR (m.subscription_open=1 AND s.status_source IS NOT '手动'))
            UNION
            SELECT day FROM subscription_rules WHERE fund=? AND day>? AND day<=? AND platform IN ('',?)
                AND observed_only=0 AND state IN ('open','limited') AND source NOT LIKE '%官网公告'
        """, (fund, day, through, fund, day, through, platform))}
        live_days = db.execute("""
            SELECT day FROM subscription_rules
            WHERE fund=? AND platform=? AND platform!='' AND day>? AND day<=?
                AND observed_only=1 AND state IN ('open','limited')
        """, (fund, platform, day, through))
        observed.update(row["day"] for row in live_days if not exchange_closed(date.fromisoformat(row["day"])))
        days = sorted(observed)
        return days[delay - 1] if len(days) >= delay else None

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

    def subscription_open(self, db, terms, day, execution_day):
        fund, platform = terms["fund"], terms["platform"]
        explicit = terms["subscription_open"]
        rules = {row["platform"]: row for row in db.execute("""
            SELECT * FROM subscription_rules WHERE fund=? AND day=? AND platform IN ('',?)
        """, (fund, day, platform))}
        history, channel = rules.get(""), rules.get(platform)
        has_direct_source = self.direct_source is not None and self.direct_source(fund, platform) is not None
        requires_channel = has_direct_source or platform.strip().casefold() in PLATFORM_RULE_REQUIRED
        if any(rule is not None and rule["state"] == "closed" for rule in (history, channel)):
            return False
        if requires_channel and channel is None:
            return None
        if channel is not None and channel["observed_only"]:
            # A live sales page does not date its status. Require corroborating dated status
            # before applying its captured amount to a simulation.
            dated_state = history["state"] if history else {0: "closed", 1: "open"}.get(explicit)
            if channel["state"] != dated_state:
                return False if dated_state == "closed" and not has_direct_source else None
        amount = decimal(terms["amount"])
        rule = channel if channel is not None else history
        if rule is None:
            return amount if explicit else explicit
        for restriction in (history, channel):
            if restriction is None or restriction["state"] != "limited":
                continue
            if restriction["daily_limit"] is None:
                if restriction is history and channel is not None:
                    continue
                return None
            accepted = db.execute("""
                SELECT COALESCE(e.capped_amount,v.amount) amount FROM executions e JOIN plans p ON p.id=e.plan
                JOIN plan_versions v ON v.plan=e.plan AND v.version=e.version
                WHERE p.fund=? AND COALESCE(e.application_day,e.day)=?
                    AND (?='' OR v.platform=?) AND NOT (e.plan=? AND e.day=?)
                    AND e.status IN ('waiting_nav','waiting_confirmation','filled')
            """, (fund, day, restriction["platform"], restriction["platform"], terms["plan"], execution_day))
            total = sum(decimal(row["amount"]) for row in accepted)
            amount = min(amount, decimal(restriction["daily_limit"]) - total)
        return max(amount, 0)

    def check(self, plan, day, version, *, known_closed=False, through=None, scheduled=False):
        day = date.fromisoformat(day).isoformat()
        through = date.fromisoformat(str(through)).isoformat() if through is not None else day
        with self.store.write() as db:
            previous = db.execute("SELECT status,application_day FROM executions WHERE plan=? AND day=?",
                                  (plan, day)).fetchone()
            if scheduled and previous is None and db.execute(
                "SELECT 1 FROM plans WHERE id=? AND date(created,'+8 hours')<=?", (plan, day)
            ).fetchone() is None:
                return None
            application_day = (previous["application_day"] if previous else None) or day
            if through < application_day:
                raise ValueError("确认检查日期不能早于申购日期")
            if previous and previous["status"] in ("filled", "failed"):
                return previous["status"]
            terms = db.execute("""
                SELECT v.*, p.fund, m.nav,
                    CASE WHEN s.status_source IS NOT '手动' THEN m.subscription_open END subscription_open
                FROM plan_versions v JOIN plans p ON p.id=v.plan
                LEFT JOIN market_days m ON m.fund=p.fund AND m.day=?
                LEFT JOIN quote_sources s ON s.fund=m.fund AND s.day=m.day
                WHERE v.plan=? AND v.version=?
            """, (application_day, plan, version)).fetchone()
            if terms is None:
                raise ValueError("Unknown plan version")
            conflict_table = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='quote_conflicts'").fetchone()
            conflict = conflict_table and db.execute("""
                SELECT 1 FROM quote_conflicts c JOIN plans p ON p.fund=c.fund
                WHERE p.id=? AND c.day=?
            """, (plan, application_day)).fetchone()
            status = "pending"
            fee = shares = nav = confirmed = capped_amount = None
            opened = self.subscription_open(db, terms, application_day, day) if not conflict else None
            if not conflict and (opened == 0 or (opened is None and known_closed)):
                status = "failed"
            elif opened:
                if opened < decimal(terms["amount"]):
                    capped_amount = str(opened)
                status = "waiting_nav"
                if terms["nav"] is not None:
                    nav = terms["nav"]
                    fixed_fee = terms["fixed_fee"]
                    if fixed_fee is not None and decimal(fixed_fee) >= opened:
                        calculated_fee, quantity = None, 0
                    else:
                        calculated_fee, quantity = subscription(opened, terms["rate"], terms["discount"],
                                                                nav, fixed_fee)
                    if not quantity:
                        status = "failed"
                    else:
                        confirmed = self.confirmation_day(db, terms["fund"], application_day, through,
                                                          terms["confirmation_days"], terms["platform"])
                        status = "waiting_confirmation" if confirmed is None else "filled"
                        if confirmed is not None:
                            fee, shares = calculated_fee, quantity
            db.execute("""
                INSERT INTO executions(plan,day,version,status,nav,fee,shares,confirmed,capped_amount)
                VALUES (?,?,?,?,?,?,?,?,?)
                ON CONFLICT(plan,day) DO UPDATE SET
                    version=excluded.version,status=excluded.status,nav=excluded.nav,
                    fee=excluded.fee,shares=excluded.shares,confirmed=excluded.confirmed,
                    capped_amount=excluded.capped_amount
                WHERE executions.version IS NOT excluded.version OR executions.status IS NOT excluded.status
                   OR executions.nav IS NOT excluded.nav OR executions.fee IS NOT excluded.fee
                   OR executions.shares IS NOT excluded.shares OR executions.confirmed IS NOT excluded.confirmed
                   OR executions.capped_amount IS NOT excluded.capped_amount
            """, (plan, day, version, status, nav,
                  str(fee) if fee is not None else None, str(shares) if shares is not None else None, confirmed, capped_amount))
            return status
