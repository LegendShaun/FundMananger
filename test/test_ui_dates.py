from datetime import datetime
import os
import unittest
from unittest.mock import patch

from PySide6.QtWidgets import QApplication

from application import Application
from dashboard import Dashboard
from scheduler import CHINA
from ui_common import display_time


class DisplayTimeTests(unittest.TestCase):
    def test_date_only_remains_date_only(self):
        self.assertEqual(display_time("2026-11-19"), "2026年11月19日")
        self.assertIsNone(display_time(None))
        self.assertEqual(display_time("尚未刷新"), "尚未刷新")

    def test_time_is_converted_to_beijing_and_displayed_to_the_minute(self):
        expected = "2026年11月19日 02:34"
        self.assertEqual(display_time("2026-11-18T18:34:59.123456+00:00"), expected)
        self.assertEqual(display_time("2026-11-18T18:34:59Z"), expected)
        self.assertEqual(display_time("2026-11-19T02:34+08:00"), expected)


class DashboardDailyProfitTests(unittest.TestCase):
    def test_home_profit_releases_today_at_beijing_22_and_keeps_existing_data_until_then(self):
        with patch.dict(os.environ, {"QT_QPA_PLATFORM": "offscreen"}):
            qt = QApplication.instance() or QApplication([])
        app = Application(":memory:")
        self.addCleanup(app.close)
        code = "000001"
        app.store.save_fund(code, "Fund", holdings=[("A", "2026-11-18", 10, 10, 1)])
        for day, nav in (("2026-11-18", "1"), ("2026-11-19", "1.5"), ("2026-11-20", "2.5")):
            app.market.manual(code, day, nav=nav)

        with patch("dashboard.datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime(2026, 11, 20, 2, 46, tzinfo=CHINA)
            home = Dashboard(app)
            self.addCleanup(home.close)
            home.refresh()
            self.assertEqual(home.daily_profit_caption.text(), "日收益（2026年11月19日）")
            self.assertEqual(home.metrics["daily_profit"].text(), "5.00")
            self.assertEqual(home.metrics["value"].text(), "25.00")
            self.assertEqual(home.daily_table.item(0, 0).text(), "2026年11月19日")
            self.assertTrue(home.profit_release_timer.isActive())
            self.assertEqual(home.profit_release_timer.interval(), (19 * 60 + 14) * 60_000)

            clock.now.return_value = datetime(2026, 11, 20, 21, 59, 59, tzinfo=CHINA)
            home.render()
            self.assertEqual(home.daily_profit_caption.text(), "日收益（2026年11月19日）")
            self.assertEqual(home.profit_release_timer.interval(), 1000)

            clock.now.return_value = datetime(2026, 11, 20, 22, tzinfo=CHINA)
            home.profit_release_timer.timeout.emit()
            self.assertEqual(home.daily_profit_caption.text(), "日收益（2026年11月20日）")
            self.assertEqual(home.metrics["daily_profit"].text(), "10.00")
            self.assertEqual(home.daily_table.item(0, 0).text(), "2026年11月20日")

            clock.now.return_value = datetime(2026, 11, 21, 22, tzinfo=CHINA)
            home.render()
            self.assertEqual(home.daily_profit_caption.text(), "日收益（2026年11月20日）")
            self.assertEqual(home.daily_table.item(0, 0).text(), "2026年11月20日")
        qt.processEvents()
