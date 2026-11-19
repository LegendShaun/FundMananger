from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from application import Application, backup_directory, default_db, preferred_db
from backup import Backups


class StorageLocationTests(unittest.TestCase):
    def test_relocation_preserves_data_and_remembers_the_new_file(self):
        with TemporaryDirectory() as directory, patch.dict("os.environ", {"LOCALAPPDATA": directory}):
            root = Path(directory)
            original = default_db()
            destination = root / "new location.sqlite3"
            backups = root / "backup folder"
            self.assertEqual(preferred_db(), original)
            app = Application(original)
            try:
                app.store.save_fund("000001", "Fund", holdings=[("A", "2026-01-01", 10, 12, "")])
                app.set_settings({"backup_dir": str(backups)})
                self.assertIsNone(app.relocate(original))
                self.assertEqual(app.relocate(destination), destination)
            finally:
                app.close()
            self.assertTrue(original.is_file())
            self.assertEqual(preferred_db(), destination)
            relocated = Application(preferred_db())
            try:
                self.assertEqual(relocated.history.at("2026-01-01", fund="000001").shares, 10)
                folder = backup_directory(relocated.path, relocated.settings())
                self.assertEqual(folder, backups)
                Backups(relocated).auto(folder)
                self.assertEqual(len(list(backups.glob("*.sqlite3"))), 1)
            finally:
                relocated.close()

    def test_existing_destination_is_not_replaced(self):
        with TemporaryDirectory() as directory, patch.dict("os.environ", {"LOCALAPPDATA": directory}):
            file = Path(directory) / "occupied.sqlite3"
            file.write_bytes(b"existing data")
            app = Application(default_db())
            try:
                with self.assertRaises(ValueError):
                    app.relocate(file)
                self.assertEqual(file.read_bytes(), b"existing data")
                self.assertEqual(preferred_db(), default_db())
            finally:
                app.close()
