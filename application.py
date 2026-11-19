from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
from tempfile import NamedTemporaryFile

from dca import Plans
from direct_sources import direct_source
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


def database_location_file():
    return default_db().with_name("database-location.json")


def preferred_db():
    try:
        location = Path(json.loads(database_location_file().read_text(encoding="utf-8"))["database"])
        if location.is_absolute():
            return location
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return default_db()


def remember_database(path):
    preference = database_location_file()
    preference.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(dir=preference.parent, mode="w", encoding="utf-8", delete=False) as file:
            temporary = Path(file.name)
            json.dump({"database": str(path)}, file, ensure_ascii=False)
        os.replace(temporary, preference)
    finally:
        if temporary:
            temporary.unlink(missing_ok=True)


def backup_directory(database, settings):
    return Path(settings.get("backup_dir") or Path(database).parent / "backups")


class Application:
    def __init__(self, path):
        self.path = path
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.store = Store(path)
        self.plans = Plans(self.store)
        self.simulation = Simulation(self.store, direct_source=direct_source)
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

    def relocate(self, destination):
        destination = Path(destination).resolve()
        if self.path != ":memory:" and destination == Path(self.path).resolve():
            return None
        try:
            destination.touch(exist_ok=False)
        except FileExistsError as error:
            raise ValueError("这个位置已有文件。请选择新文件名，现有文件会保留。") from error
        try:
            with closing(sqlite3.connect(destination)) as copied:
                self.store.db.backup(copied)
                if copied.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise ValueError("复制后的数据库完整性检查失败")
                if copied.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    raise ValueError("复制后的数据库关联检查失败")
            remember_database(destination)
        except (OSError, sqlite3.Error, ValueError):
            destination.unlink(missing_ok=True)
            raise
        return destination

    def close(self):
        self.store.db.close()
