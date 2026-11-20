from contextlib import contextmanager
from datetime import date, datetime, timezone
from decimal import Decimal, DecimalException, ROUND_HALF_UP
import sqlite3


def decimal(value, minimum=0):
    result = Decimal(str(value))
    if not result.is_finite() or result < minimum:
        raise ValueError("Invalid numeric value")
    return result


def round_shares(value):
    return decimal(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def positive_shares(value):
    quantity = round_shares(value)
    if not quantity:
        raise ValueError("份额四舍五入后必须至少为 0.01 份")
    return quantity


def holding_amounts(shares, cost, unit_cost):
    try:
        values = tuple(None if value in ("", None) else decimal(value)
                       for value in (shares, cost, unit_cost))
    except (ValueError, DecimalException) as error:
        raise ValueError("请填写有效的持有份额、持仓成本和持仓单价") from error
    if values.count(None) > 1:
        raise ValueError("持有份额、持仓成本、持仓单价至少填写两项")
    if 0 in values:
        raise ValueError("持有份额、持仓成本和持仓单价必须大于零")
    shares, cost, unit_cost = values
    shares = positive_shares(cost / unit_cost if shares is None else shares)
    if cost is None:
        cost = shares * unit_cost
    elif unit_cost is None:
        unit_cost = cost / shares
    elif round_shares(cost / unit_cost) != shares and abs(unit_cost - cost / shares) > Decimal("0.0001"):
        raise ValueError("持仓单价与持有份额、持仓成本不一致")
    return shares, cost, unit_cost


def initial_values(holding):
    platform, day, shares, cost, unit_cost = holding
    platform = platform.strip()
    if not platform:
        raise ValueError("请选择或输入销售平台")
    shares, cost, _ = holding_amounts(shares, cost, unit_cost)
    return platform, date.fromisoformat(day).isoformat(), str(shares), str(cost)


class Store:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS funds (
                code TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL,
                added TEXT NOT NULL, archived INTEGER NOT NULL DEFAULT 0,
                position INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS platforms (name TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS initial_holdings (
                fund TEXT REFERENCES funds(code) ON DELETE CASCADE,
                platform TEXT REFERENCES platforms(name), day TEXT NOT NULL,
                shares TEXT NOT NULL, cost TEXT NOT NULL, PRIMARY KEY(fund, platform)
            );
        """)

    @contextmanager
    def write(self):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            yield self.db

    def save_fund(self, code, name, kind="", holdings=(), *, edit=False):
        if len(code) != 6 or not code.isascii() or not code.isdigit() or not name.strip():
            raise ValueError("Enter a six-digit code and a fund name")
        with self.write() as db:
            if edit:
                if not db.execute("UPDATE funds SET name=?, kind=? WHERE code=?",
                                  (name.strip(), kind, code)).rowcount:
                    raise ValueError("Unknown fund")
            else:
                db.execute("""INSERT INTO funds(code,name,kind,added,position)
                              SELECT ?,?,?,?,COALESCE(MAX(position),0)+1 FROM funds""",
                           (code, name.strip(), kind, date.today().isoformat()))
            for holding in holdings:
                platform, day, shares, cost = initial_values(holding)
                if db.execute("SELECT 1 FROM initial_holdings WHERE fund=? AND platform=?",
                              (code, platform)).fetchone():
                    raise ValueError("该平台已有这只基金的初始持仓")
                db.execute("INSERT OR IGNORE INTO platforms VALUES (?)", (platform,))
                db.execute("INSERT INTO initial_holdings VALUES (?,?,?,?,?)",
                           (code, platform, day, shares, cost))

    def funds(self, archived=False):
        return self.db.execute("""
            SELECT f.*, (SELECT MIN(h.day) FROM initial_holdings h WHERE h.fund=f.code) AS initial_day
            FROM funds f WHERE archived=? ORDER BY position, code
        """, (int(archived),)).fetchall()

    def archive(self, code, archived=True):
        with self.write() as db:
            db.execute("UPDATE funds SET archived=? WHERE code=?", (int(archived), code))
            if archived and db.execute("SELECT 1 FROM sqlite_master WHERE name='plan_events'").fetchone():
                plans = db.execute("SELECT id FROM plans WHERE fund=? AND state='running'", (code,)).fetchall()
                for plan in plans:
                    db.execute("UPDATE plans SET state='paused' WHERE id=?", (plan["id"],))
                    db.execute("INSERT INTO plan_events(plan,effective,state) VALUES (?,?,'paused')",
                               (plan["id"], datetime.now(timezone.utc).isoformat()))

    def move(self, code, offset):
        with self.write() as db:
            fund = db.execute("SELECT * FROM funds WHERE code=?", (code,)).fetchone()
            rows = self.funds(bool(fund["archived"]))
            index = next(i for i, row in enumerate(rows) if row["code"] == code)
            target = index + offset
            if 0 <= target < len(rows):
                ordered = db.execute("SELECT code FROM funds ORDER BY position,code").fetchall()
                all_codes = [row["code"] for row in ordered]
                first, second = all_codes.index(code), all_codes.index(rows[target]["code"])
                all_codes[first], all_codes[second] = all_codes[second], all_codes[first]
                db.executemany("UPDATE funds SET position=? WHERE code=?", enumerate(all_codes, 1))

    def delete(self, code):
        with self.write() as db:
            if db.execute("SELECT 1 FROM initial_holdings WHERE fund=?", (code,)).fetchone():
                raise ValueError("Archive funds with holding history")
            try:
                db.execute("DELETE FROM funds WHERE code=?", (code,))
            except sqlite3.IntegrityError as error:
                raise ValueError("已有计划、交易或净值历史，请归档基金") from error
