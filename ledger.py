from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
import json

from fund_store import decimal, initial_values, positive_shares, round_shares
from simulation import subscription

ZERO = Decimal(0)


def day_string(value):
    return date.fromisoformat(str(value)).isoformat()


@dataclass
class Lot:
    source: str
    day: str
    confirmed: str
    shares: Decimal
    cost: Decimal
    legacy_remaining: Decimal


@dataclass
class Account:
    lots: list
    invested: Decimal = ZERO
    proceeds: Decimal = ZERO
    dividends: Decimal = ZERO
    realized: Decimal = ZERO

    @property
    def shares(self):
        return sum((lot.shares for lot in self.lots), ZERO)

    @property
    def cost(self):
        return sum((lot.cost for lot in self.lots), ZERO)


class Ledger:
    def __init__(self, store):
        self.store = store
        store.db.executescript("""
            CREATE TABLE IF NOT EXISTS fee_schedules (
                id INTEGER PRIMARY KEY, fund TEXT NOT NULL REFERENCES funds(code),
                basis TEXT NOT NULL CHECK(basis IN ('request','confirmation')),
                tiers TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS transactions (
                id INTEGER PRIMARY KEY, fund TEXT NOT NULL REFERENCES funds(code),
                platform TEXT NOT NULL REFERENCES platforms(name),
                kind TEXT NOT NULL CHECK(kind IN ('buy','sell','cash','reinvest')),
                day TEXT NOT NULL, confirmed TEXT NOT NULL, amount TEXT,
                nav TEXT, shares TEXT, fee TEXT, record_day TEXT, ex_day TEXT,
                schedule INTEGER REFERENCES fee_schedules(id)
            );
            CREATE INDEX IF NOT EXISTS transaction_replay
                ON transactions(fund, platform, confirmed, id);
            CREATE TABLE IF NOT EXISTS execution_overrides (
                plan INTEGER NOT NULL, execution_day TEXT NOT NULL,
                platform TEXT NOT NULL REFERENCES platforms(name),
                day TEXT NOT NULL, amount TEXT NOT NULL, nav TEXT NOT NULL,
                shares TEXT NOT NULL, fee TEXT NOT NULL, failed INTEGER NOT NULL,
                PRIMARY KEY(plan, execution_day),
                FOREIGN KEY(plan, execution_day) REFERENCES executions(plan, day)
            );
            CREATE TABLE IF NOT EXISTS corrections (
                id INTEGER PRIMARY KEY, subject TEXT NOT NULL, target TEXT NOT NULL,
                changed TEXT NOT NULL, previous TEXT NOT NULL, replacement TEXT NOT NULL
            );
        """)
        with store.write() as db:
            columns = {row[1] for row in db.execute("PRAGMA table_info(transactions)")}
            if "declared" not in columns:
                db.execute("ALTER TABLE transactions ADD COLUMN declared TEXT")
            if "shares_rounded" not in columns:
                db.execute("""
                    ALTER TABLE transactions ADD COLUMN shares_rounded INTEGER
                    NOT NULL DEFAULT 0 CHECK(shares_rounded IN (0,1))
                """)
                if db.execute("SELECT 1 FROM sqlite_master WHERE name='daily_snapshots'").fetchone():
                    db.execute("DELETE FROM daily_snapshots")
            if not any(row[1] == "confirmed" for row in db.execute("PRAGMA table_info(execution_overrides)")):
                db.execute("ALTER TABLE execution_overrides ADD COLUMN confirmed TEXT")

    @staticmethod
    def audit(db, subject, target, before, after):
        db.execute("INSERT INTO corrections(subject,target,changed,previous,replacement) VALUES (?,?,?,?,?)",
                   (subject, target, datetime.now(timezone.utc).isoformat(),
                    json.dumps(before, ensure_ascii=False), json.dumps(after, ensure_ascii=False)))

    def correct_initial(self, fund, name, kind, holding):
        platform, day, shares, cost = initial_values(holding)
        name = name.strip()
        if not name:
            raise ValueError("请填写基金名称")
        with self.store.write() as db:
            before = db.execute("""
                SELECT * FROM initial_holdings WHERE fund=? AND platform=?
            """, (fund, platform)).fetchone()
            if before is None:
                raise ValueError("该平台没有可编辑的初始持仓")
            db.execute("UPDATE funds SET name=?,kind=? WHERE code=?", (name, kind, fund))
            after = dict(before, day=day, shares=shares, cost=cost)
            if dict(before) != after:
                db.execute("""
                    UPDATE initial_holdings SET day=?,shares=?,cost=? WHERE fund=? AND platform=?
                """, (day, shares, cost, fund, platform))
                self.replay(fund=fund, platform=platform)
                self.audit(db, "initial_holding", f"{fund}/{platform}", dict(before), after)

    def redemption_rules(self, fund, tiers, basis="request"):
        levels = [(int(days), decimal(rate)) for days, rate in tiers]
        if (not levels or levels[0][0] != 0
                or any(rate > 100 for _, rate in levels)
                or any(a[0] >= b[0] for a, b in zip(levels, levels[1:]))
                or basis not in {"request", "confirmation"}):
            raise ValueError("费率必须从 0 天开始，按天数递增，百分比在 0 至 100 之间")
        with self.store.write() as db:
            return db.execute("INSERT INTO fee_schedules(fund,basis,tiers) VALUES (?,?,?)",
                              (fund, basis, json.dumps([(days, str(rate)) for days, rate in levels]))).lastrowid

    def record(self, fund, platform, kind, day, *, confirmed=None, amount=None, nav=None,
               shares=None, fee=None, record_day=None, ex_day=None, declared=None):
        day, confirmed = day_string(day), day_string(confirmed or day)
        platform = platform.strip()
        if not platform or confirmed < day or kind not in {"buy", "sell", "cash", "reinvest"}:
            raise ValueError("请检查平台、交易类型和日期")
        amount, nav, shares, fee = (decimal(value) if value not in (None, "") else None
                                    for value in (amount, nav, shares, fee))
        if kind in {"buy", "cash", "reinvest"} and not amount:
            raise ValueError("请输入正数金额")
        if kind != "cash" and not nav:
            raise ValueError("请输入正数净值")
        if kind == "sell" and not shares:
            raise ValueError("请输入赎回份额")
        if kind == "buy":
            fee = fee or ZERO
            if fee >= amount:
                raise ValueError("申购费必须小于投入金额")
            shares = shares or (amount - fee) / nav
        if kind in {"cash", "reinvest"}:
            record_day, ex_day = day_string(record_day or day), day_string(ex_day or day)
            if not record_day <= ex_day <= confirmed:
                raise ValueError("请检查权益登记日、除息日和确认日")
            declared = decimal(declared) if declared not in (None, "") else amount
            if declared < amount:
                raise ValueError("实际到账或再投资金额不能超过该笔分红金额")
        if kind == "reinvest":
            shares = shares or amount / nav
        if kind != "cash":
            shares = positive_shares(shares)
        values = tuple(str(value) if value is not None else None for value in (amount, nav, shares, fee))
        with self.store.write() as db:
            db.execute("INSERT OR IGNORE INTO platforms VALUES (?)", (platform,))
            rule = db.execute("SELECT id FROM fee_schedules WHERE fund=? ORDER BY id DESC LIMIT 1",
                              (fund,)).fetchone() if kind == "sell" else None
            if kind == "sell" and rule is None and fee is None:
                raise ValueError("请配置赎回费率，或填写实际赎回费（含 0）")
            transaction = db.execute("""
                INSERT INTO transactions(fund,platform,kind,day,confirmed,amount,nav,shares,fee,
                                         record_day,ex_day,schedule,declared,shares_rounded)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,1)
            """, (fund, platform, kind, day, confirmed, *values, record_day, ex_day,
                  rule["id"] if rule else None, str(declared) if declared is not None else None)).lastrowid
            self.replay(fund=fund, platform=platform)
            return transaction

    def correct_execution(self, plan, execution_day, *, platform, day, amount, nav, shares, fee, failed,
                          confirmed=None):
        execution_day, day = day_string(execution_day), day_string(day)
        confirmed = day_string(confirmed or day)
        if confirmed < day:
            raise ValueError("份额确认日期不能早于申购日期")
        amount, nav, fee = map(decimal, (amount, nav, fee))
        shares = positive_shares(shares)
        platform = platform.strip()
        if not platform or not amount or not nav or not shares or fee >= amount:
            raise ValueError("请检查模拟成交修正输入")
        with self.store.write() as db:
            original = db.execute("""
                SELECT e.*, p.fund, v.platform, COALESCE(e.capped_amount,v.amount) amount FROM executions e
                JOIN plans p ON p.id=e.plan JOIN plan_versions v ON v.plan=e.plan AND v.version=e.version
                WHERE e.plan=? AND e.day=? AND e.status='filled'
            """, (plan, execution_day)).fetchone()
            if original is None:
                raise ValueError("请选择已模拟成交的记录")
            previous = db.execute("SELECT * FROM execution_overrides WHERE plan=? AND execution_day=?",
                                  (plan, execution_day)).fetchone()
            db.execute("INSERT OR IGNORE INTO platforms VALUES (?)", (platform,))
            replacement = dict(plan=plan, execution_day=execution_day, platform=platform, day=day,
                               amount=str(amount), nav=str(nav), shares=str(shares), fee=str(fee),
                               failed=int(bool(failed)), confirmed=confirmed)
            db.execute("""
                INSERT INTO execution_overrides VALUES (:plan,:execution_day,:platform,:day,
                                                        :amount,:nav,:shares,:fee,:failed,:confirmed)
                ON CONFLICT(plan,execution_day) DO UPDATE SET platform=excluded.platform,day=excluded.day,
                    amount=excluded.amount,nav=excluded.nav,shares=excluded.shares,
                    fee=excluded.fee,failed=excluded.failed,confirmed=excluded.confirmed
            """, replacement)
            self.replay(fund=original["fund"])
            self.audit(db, "simulation", f"{plan}/{execution_day}", dict(previous or original), replacement)

    def change_simulation_application_dates(self, day):
        day = day_string(day)
        with self.store.write() as db:
            rows = db.execute("""
                SELECT e.*,p.fund,COALESCE(e.capped_amount,v.amount) amount,v.rate,v.discount,v.fixed_fee,m.nav new_nav,x.day conflict,
                       o.day override_day,o.failed override_failed,o.confirmed override_confirmation,
                       o.amount override_amount,o.fee override_fee
                FROM executions e JOIN plans p ON p.id=e.plan
                JOIN plan_versions v ON v.plan=e.plan AND v.version=e.version
                LEFT JOIN execution_overrides o ON o.plan=e.plan AND o.execution_day=e.day
                LEFT JOIN market_days m ON m.fund=p.fund AND m.day=?
                LEFT JOIN quote_conflicts x ON x.fund=p.fund AND x.day=?
                WHERE COALESCE(o.day,e.application_day,e.day)<>?
            """, (day, day, day)).fetchall()
            for row in rows:
                self.move_simulation_application(db, row, day)
            for fund in {row["fund"] for row in rows}:
                self.replay(fund=fund)
            return len(rows)

    def move_simulation_application(self, db, row, day):
        key = row["plan"], row["day"]
        old_day = row["override_day"] or row["application_day"] or row["day"]
        if row["status"] == "filled":
            confirmed = ((row["override_confirmation"] or row["override_day"]) if row["override_day"]
                         else row["confirmed"] or old_day)
            if day > confirmed:
                raise ValueError(f'{row["fund"]} 的申购日期不能晚于原确认日期')
            if row["override_failed"]:
                db.execute("UPDATE execution_overrides SET day=?,confirmed=? WHERE plan=? AND execution_day=?",
                           (day, confirmed, *key))
            else:
                nav = row["new_nav"]
                if nav is None or row["conflict"]:
                    raise ValueError(f'{row["fund"]} 缺少 {day} 可用的单位净值')
                amount = row["override_amount"] if row["override_day"] else row["amount"]
                fixed_fee = row["override_fee"] if row["override_day"] else row["fixed_fee"]
                fee, shares = subscription(amount, row["rate"], row["discount"], nav, fixed_fee)
                shares = positive_shares(shares)
                if row["override_day"]:
                    db.execute("""
                        UPDATE execution_overrides SET day=?,nav=?,fee=?,shares=?,confirmed=?
                        WHERE plan=? AND execution_day=?
                    """, (day, nav, str(fee), str(shares), confirmed, *key))
                else:
                    db.execute("""
                        UPDATE executions SET application_day=?,nav=?,fee=?,shares=?,confirmed=?
                        WHERE plan=? AND day=?
                    """, (day, nav, str(fee), str(shares), confirmed, *key))
        elif row["status"] == "failed":
            db.execute("UPDATE executions SET application_day=? WHERE plan=? AND day=?", (day, *key))
        else:
            db.execute("""
                UPDATE executions SET application_day=?,status='pending',nav=NULL,fee=NULL,shares=NULL,confirmed=NULL,capped_amount=NULL
                WHERE plan=? AND day=?
            """, (day, *key))
        self.audit(db, "simulation_application_day", f"{key[0]}/{key[1]}", {"day": old_day}, {"day": day})

    def events(self, *, fund=None, platform=None, through="9999-12-31"):
        return self.store.db.execute("""
            WITH events AS (
                SELECT fund,platform,'initial' kind,day,day confirmed,cost amount,
                       NULL nav,shares,NULL fee,NULL schedule,0 ordinal,'initial' source,1 shares_rounded
                FROM initial_holdings
                UNION ALL
                SELECT p.fund,COALESCE(o.platform,v.platform),'buy',COALESCE(o.day,e.application_day,e.day),
                       COALESCE(o.confirmed,o.day,e.confirmed,e.application_day,e.day),COALESCE(o.amount,e.capped_amount,v.amount),COALESCE(o.nav,e.nav),
                       COALESCE(o.shares,e.shares),COALESCE(o.fee,e.fee),NULL,e.plan,
                       'simulation/'||e.plan||'/'||e.day,1
                FROM executions e JOIN plans p ON p.id=e.plan
                JOIN plan_versions v ON v.plan=e.plan AND v.version=e.version
                LEFT JOIN execution_overrides o ON o.plan=e.plan AND o.execution_day=e.day
                WHERE e.status='filled' AND COALESCE(o.failed,0)=0
                UNION ALL
                SELECT fund,platform,kind,day,confirmed,amount,nav,shares,fee,schedule,id,
                       'transaction/'||id,shares_rounded FROM transactions
            )
            SELECT * FROM events WHERE confirmed<=? AND (? IS NULL OR fund=?) AND (? IS NULL OR platform=?)
            ORDER BY confirmed, CASE WHEN kind='initial' THEN 0 ELSE 1 END, day, ordinal, source
        """, (through, fund, fund, platform, platform)).fetchall()

    def replay(self, *, fund=None, platform=None, through="9999-12-31", events=None):
        events = self.events(fund=fund, platform=platform, through=through) if events is None else events
        accounts, redemptions = {}, {}
        rules = {row["id"]: (row["basis"], json.loads(row["tiers"]))
                 for row in self.store.db.execute("SELECT * FROM fee_schedules")}
        for row in events:
            self.apply(row, accounts, rules, redemptions)
        return accounts, redemptions

    @staticmethod
    def match_redemption(row, lots):
        # Old redemptions keep their original FIFO allocation to close legacy lots.
        # Round the remaining balance before calculating proceeds or cost.
        legacy = not row["shares_rounded"]
        shares = decimal(row["shares"]) if legacy else positive_shares(row["shares"])
        eligible = sorted((lot for lot in lots if lot.confirmed <= row["day"]), key=lambda lot: lot.day)
        balances = [lot.legacy_remaining if legacy else lot.shares for lot in eligible]
        if sum(balances, ZERO) < shares:
            raise ValueError(f'{row["fund"]} / {row["platform"]} 在 {row["day"]} 可赎回份额不足')
        matches = []
        for lot, balance in zip(eligible, balances):
            used = min(balance, shares)
            if not used:
                continue
            shares -= used
            if legacy:
                lot.legacy_remaining -= used
                used = lot.shares - round_shares(lot.legacy_remaining)
            else:
                lot.legacy_remaining = max(ZERO, lot.legacy_remaining - used) if lot.shares > used else ZERO
            if used:
                matches.append((lot, used))
            if not shares:
                break
        return matches

    @staticmethod
    def apply(row, accounts, rules, redemptions):
        account = accounts.setdefault((row["fund"], row["platform"]), Account([]))
        kind = row["kind"]
        amount, shares = (decimal(row[key] or 0) for key in ("amount", "shares"))
        if kind == "cash":
            account.dividends += amount
            return
        if kind != "sell":
            quantity = round_shares(shares)
            account.lots.append(Lot(row["source"], row["day"], row["confirmed"],
                                    quantity, amount if quantity else ZERO, shares))
            if kind != "reinvest":
                account.invested += amount
            return
        matches = Ledger.match_redemption(row, account.lots)
        nav = decimal(row["nav"])
        basis, tiers = rules.get(row["schedule"], ("request", [(0, "0")]))
        cutoff = row["day"] if basis == "request" else row["confirmed"]
        fee_remaining = decimal(row["fee"] or 0)
        quantity = sum((used for _, used in matches), ZERO)
        allowed_fee_shares = quantity if row["shares_rounded"] else shares
        if fee_remaining > allowed_fee_shares * nav:
            raise ValueError("赎回费不能超过赎回金额")
        remaining = quantity
        breakdown = []
        for lot, used in matches:
            days = (date.fromisoformat(cutoff) - date.fromisoformat(lot.confirmed)).days
            rate = next(decimal(value) for lower, value in reversed(tiers) if days >= lower)
            cost = lot.cost if used == lot.shares else lot.cost * used / lot.shares
            if row["fee"] is None:
                fee = used * nav * rate / 100
            else:
                fee = fee_remaining if used == remaining else decimal(row["fee"]) * used / quantity
                fee_remaining -= fee
            income = used * nav - fee
            lot.shares -= used
            lot.cost -= cost
            remaining -= used
            account.proceeds += income
            account.realized += income - cost
            breakdown.append(dict(source=lot.source, day=lot.day, shares=used, days=days,
                                  rate=rate, fee=fee, proceeds=income, realized=income - cost))
        if not matches:
            account.proceeds -= fee_remaining
            account.realized -= fee_remaining
        redemptions[row["ordinal"]] = breakdown
