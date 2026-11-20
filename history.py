from bisect import bisect_right
from dataclasses import dataclass
from datetime import date, timedelta
from itertools import groupby
from decimal import Decimal
import json

from ledger import ZERO, day_string

def uses_next_day_profit(name, kind):
    description = f"{name} {kind}".upper()
    return any(marker in description for marker in ("QDII", "海外", "纳斯达克", "NASDAQ"))


@dataclass(frozen=True)
class Snapshot:
    day: str
    shares: Decimal
    cost: Decimal
    average: Decimal | None
    nav: Decimal | None
    nav_day: str | None
    value: Decimal | None
    unrealized: Decimal | None
    unrealized_pct: Decimal | None
    invested: Decimal
    proceeds: Decimal
    dividends: Decimal
    realized: Decimal
    cumulative: Decimal | None
    cumulative_pct: Decimal | None
    holding_observed: bool
    daily_profit_observed: bool
    daily_profit: Decimal | None = None


@dataclass(frozen=True)
class NavProfit:
    day: str
    nav_day: str
    nav: Decimal
    previous_day: str | None
    previous_nav: Decimal | None
    updated: str | None
    profit: Decimal | None

    @property
    def return_pct(self):
        return ratio(self.nav - self.previous_nav, self.previous_nav) if self.previous_nav else None


def ratio(numerator, denominator):
    return numerator * 100 / denominator if numerator is not None and denominator > 0 else None


def daily_profit(previous_profits, current_profits, opening_accounts):
    if previous_profits is None or (opening_accounts and len(opening_accounts) == len(current_profits)):
        return None
    result = ZERO
    for key, after in current_profits.items():
        if key in opening_accounts:
            continue
        before = previous_profits.get(key, ZERO)
        if before is None or after is None:
            return None
        result += after - before
    return result


class History:
    def __init__(self, ledger):
        self.ledger = ledger
        self.store = ledger.store
        self.store.db.executescript("""
            CREATE TABLE IF NOT EXISTS daily_snapshots (
                day TEXT NOT NULL, fund TEXT NOT NULL, platform TEXT NOT NULL,
                payload TEXT NOT NULL, PRIMARY KEY(day,fund,platform)
            );
        """)
        for table in ("initial_holdings", "transactions", "executions", "execution_overrides", "market_days"):
            for action in ("INSERT", "UPDATE", "DELETE"):
                self.store.db.execute(f"""
                    CREATE TRIGGER IF NOT EXISTS invalidate_{table}_{action.lower()}
                    AFTER {action} ON {table}
                    BEGIN DELETE FROM daily_snapshots; END
                """)

    def earliest(self, default):
        value = self.store.db.execute("""
            SELECT min(day) FROM (
                SELECT min(day) day FROM market_days WHERE nav IS NOT NULL
                UNION ALL SELECT min(confirmed) FROM transactions
                UNION ALL SELECT min(day) FROM initial_holdings
                UNION ALL SELECT min(COALESCE(application_day,day)) FROM executions WHERE status='filled'
                UNION ALL SELECT min(day) FROM execution_overrides WHERE failed=0
            )
        """).fetchone()[0]
        return min(value, default) if value else default

    def series(self, start, end, *, fund=None, platform=None):
        """Yield daily snapshots from start, or from the first holding event when start is None."""
        end = day_string(end)
        events = self.ledger.events(fund=fund, platform=platform, through=end)
        start = day_string(start) if start is not None else (events[0]["confirmed"] if events else end)
        if start > end:
            raise ValueError("开始日期必须早于结束日期")
        groups = iter(groupby(events, key=lambda row: row["confirmed"]))
        pending = next(groups, None)
        db = self.store.db
        rules = {row["id"]: (row["basis"], json.loads(row["tiers"]))
                 for row in db.execute("SELECT * FROM fee_schedules")}
        qdii_funds = {
            code for code, name, kind in db.execute(
                "SELECT code,name,kind FROM funds WHERE ? IS NULL OR code=?", (fund, fund))
            if uses_next_day_profit(name, kind)
        }
        quotes = {}
        for code, day, nav in db.execute("""
            SELECT fund,day,nav FROM market_days WHERE nav IS NOT NULL AND day<=?
            AND (? IS NULL OR fund=?) ORDER BY day
        """, (end, fund, fund)):
            days, values = quotes.setdefault(code, ([], []))
            days.append(day)
            values.append(Decimal(nav))

        accounts = {}
        def quote(code, day):
            if day is None:
                return None, None
            days, values = quotes.get(code, ([], []))
            index = bisect_right(days, day) - 1
            return (values[index], days[index]) if index >= 0 else (None, None)

        start_date = date.fromisoformat(start)
        current = start_date - timedelta(days=1) if start_date > date.min else start_date
        finish = date.fromisoformat(end)
        previous_profits = None
        while current <= finish:
            day = current.isoformat()
            holding_observed = False
            opening_accounts = set()
            while pending and pending[0] <= day:
                is_current_day = pending[0] == day
                holding_observed |= is_current_day
                for event in pending[1]:
                    if is_current_day and event["kind"] == "initial":
                        opening_accounts.add((event["fund"], event["platform"]))
                    self.ledger.apply(event, accounts, rules, {})
                pending = next(groups, None)
            daily_profit_observed = holding_observed
            prior_day = (current - timedelta(days=1)).isoformat() if current > date.min else None
            nav, nav_day = quote(fund, day)
            shares = cost = value = invested = proceeds = dividends = realized = ZERO
            unpriced = False
            current_profits = {}
            for key, account in accounts.items():
                code, _ = key
                qty = account.shares
                shares += qty
                cost += account.cost
                invested += account.invested
                proceeds += account.proceeds
                dividends += account.dividends
                realized += account.realized
                price, price_day = quote(code, day) if qty else (ZERO, None)
                holding_observed |= price_day == day
                if price is None:
                    unpriced = True
                else:
                    value += qty * price

                profit_day = prior_day if code in qdii_funds else day
                profit_price, profit_quote_day = (quote(code, profit_day)
                                                  if qty and profit_day != day else (price, price_day))
                daily_profit_observed |= profit_quote_day is not None and profit_quote_day == profit_day
                current_profits[key] = (
                    qty * profit_price + account.proceeds + account.dividends - account.invested
                    if profit_price is not None else None
                )
            if current >= start_date:
                unrealized = None if unpriced else value - cost
                cumulative = None if unpriced else value + proceeds + dividends - invested
                yield Snapshot(day, shares, cost, cost / shares if shares else None, nav, nav_day,
                               None if unpriced else value, unrealized, ratio(unrealized, cost),
                               invested, proceeds, dividends, realized, cumulative,
                               ratio(cumulative, invested - proceeds), holding_observed, daily_profit_observed,
                               daily_profit(previous_profits, current_profits, opening_accounts))
            previous_profits = current_profits
            if current == finish:
                break
            current += timedelta(days=1)

    def at(self, day, **filters):
        return next(self.series(day, day, **filters))

    def nav_profits(self, end, *, fund, platform=None):
        """Value the ledger on successive published NAV dates, including intervening cash flows."""
        end = day_string(end)
        db = self.store.db
        profile = db.execute("SELECT name,kind FROM funds WHERE code=?", (fund,)).fetchone()
        next_day = profile is not None and uses_next_day_profit(*profile)
        quotes = db.execute("""
            SELECT m.day,m.nav,s.updated FROM market_days m LEFT JOIN quote_sources s USING(fund,day)
            WHERE m.fund=? AND m.day<=? AND m.nav IS NOT NULL
            ORDER BY m.day
        """, (fund, end)).fetchall()
        events = iter(self.ledger.events(fund=fund, platform=platform, through=end))
        event = next(events, None)
        rules = {row["id"]: (row["basis"], json.loads(row["tiers"]))
                 for row in db.execute("SELECT * FROM fee_schedules")}
        accounts, previous, fee_cache = {}, {}, {}
        previous_day = previous_nav = None
        for day, raw_nav, updated in quotes:
            reporting_date = date.fromisoformat(day)
            if next_day:
                reporting_date += timedelta(days=1)
                if reporting_date.weekday() >= 5:
                    reporting_date += timedelta(days=7 - reporting_date.weekday())
            profit_day = reporting_date.isoformat()
            if profit_day > end:
                break
            nav = Decimal(raw_nav)
            if not nav.is_finite() or nav <= 0:
                continue
            opening = set()
            while event is not None and event["confirmed"] <= day:
                if event["kind"] == "initial":
                    opening.add((event["fund"], event["platform"]))
                self.ledger.apply(event, accounts, rules, fee_cache)
                event = next(events, None)
            current = {key: account.shares * nav + account.proceeds + account.dividends - account.invested
                       for key, account in accounts.items()}
            if accounts:
                yield NavProfit(profit_day, day, nav, previous_day, previous_nav, updated,
                                daily_profit(previous if previous_day else None, current, opening))
            previous_day, previous_nav, previous = day, nav, current

    def rebuild(self, end, *, fund=None, platform=None):
        end = day_string(end)
        start = self.earliest(end)
        with self.store.write() as db:
            db.execute("DELETE FROM daily_snapshots WHERE fund=? AND platform=?", (fund or "", platform or ""))
            db.executemany("INSERT INTO daily_snapshots VALUES (?,?,?,?)",
                           ((row.day, fund or "", platform or "", json.dumps(vars(row), default=str))
                            for row in self.series(start, end, fund=fund, platform=platform)))

    def timeline(self, start, end, **filters):
        start = date.fromisoformat(day_string(start))
        end = date.fromisoformat(day_string(end))
        if start > end:
            raise ValueError("开始日期必须早于结束日期")
        baseline = start - timedelta(days=1) if start > date.min else start
        snapshots = self.series(baseline, end, **filters)
        previous = next(snapshots) if baseline < start else None
        for current in snapshots:
            differences = {}
            for key, field in (("nav", "nav"), ("unrealized", "unrealized"),
                               ("invested", "invested"),
                               ("investment_profit", "cumulative")):
                before, after = getattr(previous, field, None), getattr(current, field)
                differences[key] = after - before if before is not None and after is not None else None
            differences["daily_profit"] = current.daily_profit
            yield current, differences
            previous = current

    def changes(self, day, **filters):
        return next(self.timeline(day, day, **filters))[1]
