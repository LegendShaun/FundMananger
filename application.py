from pathlib import Path
import os

from dca import Plans
from exchange_calendar import closed_for_fund
from fund_store import Store
from history import History
from ledger import Ledger
from market import Market
from scheduler import Scheduler
from simulation import Simulation


def default_db():
    root = Path(os.environ.get("LOCALAPPDATA", Path.home()))
    return root / "FundManager" / "funds.sqlite3"


def backup_directory(database, settings):
    return Path(settings.get("backup_dir") or Path(database).parent / "backups")


class Application:
    def __init__(self, path):
        self.path = path
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.store = Store(path)
        self.plans = Plans(self.store)
        self.simulation = Simulation(self.store)
        self.ledger = Ledger(self.store)
        self.market = Market(self.ledger)
        self.history = History(self.ledger)
        self.store.db.execute("CREATE TABLE IF NOT EXISTS app_settings (key TEXT PRIMARY KEY,value TEXT NOT NULL)")
        self.scheduler = Scheduler(self.simulation, self.is_closed)

    def is_closed(self, code, day):
        return closed_for_fund(self.store.db, code, day)

    def settings(self):
        return dict(self.store.db.execute("SELECT key,value FROM app_settings"))

    def set_settings(self, values):
        with self.store.write() as db:
            db.executemany("INSERT OR REPLACE INTO app_settings VALUES (?,?)", values.items())

    def close(self):
        self.store.db.close()
