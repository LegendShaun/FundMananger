from contextlib import contextmanager
from datetime import date
from decimal import Decimal
import sqlite3


def decimal(value, minimum=0):
    result = Decimal(str(value))
    if not result.is_finite() or result < minimum:
        raise ValueError("Invalid numeric value")
    return result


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
            for platform, day, shares, cost, average in holdings:
                platform = platform.strip()
                shares, cost = decimal(shares), decimal(cost)
                if not platform or shares <= 0 or cost <= 0:
                    raise ValueError("Platform, positive shares and cost are required")
                if average not in ("", None) and abs(decimal(average) - cost / shares) > Decimal("0.0001"):
                    raise ValueError("Average cost does not match shares and cost")
                db.execute("INSERT OR IGNORE INTO platforms VALUES (?)", (platform,))
                db.execute("INSERT INTO initial_holdings VALUES (?,?,?,?,?)",
                           (code, platform, date.fromisoformat(day).isoformat(), str(shares), str(cost)))

    def funds(self, archived=False):
        return self.db.execute("SELECT * FROM funds WHERE archived=? ORDER BY position, code",
                               (int(archived),)).fetchall()

    def archive(self, code, archived=True):
        with self.write() as db:
            db.execute("UPDATE funds SET archived=? WHERE code=?", (int(archived), code))

    def move(self, code, offset):
        with self.write() as db:
            fund = db.execute("SELECT * FROM funds WHERE code=?", (code,)).fetchone()
            codes = [row["code"] for row in self.funds(bool(fund["archived"]))]
            index = codes.index(code)
            target = index + offset
            if 0 <= target < len(codes):
                codes[index], codes[target] = codes[target], codes[index]
                db.executemany("UPDATE funds SET position=? WHERE code=?", enumerate(codes, 1))

    def delete(self, code):
        with self.write() as db:
            if db.execute("SELECT 1 FROM initial_holdings WHERE fund=?", (code,)).fetchone():
                raise ValueError("Archive funds with holding history")
            db.execute("DELETE FROM funds WHERE code=?", (code,))
