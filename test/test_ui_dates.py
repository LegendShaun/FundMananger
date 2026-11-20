from datetime import date
import os
import unittest
from unittest.mock import patch

from PySide6.QtWidgets import QApplication

from application import Application
from dashboard import Dashboard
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
    def test_home_combines_latest_known_profits_and_keeps_actual_nav_dates(self):
        with patch.dict(os.environ, {"QT_QPA_PLATFORM": "offscreen"}):
            qt = QApplication.instance() or QApplication([])
        app = Application(":memory:")
        self.addCleanup(app.close)
        code = "000001"
        app.store.save_fund(code, "Fund", holdings=[("A", "2026-11-18", 10, 10, 1)])
        other = "000002"
        app.store.save_fund(other, "QDII Fund", holdings=[("B", "2026-11-18", 10, 10, 1)])
        for day, nav in (("2026-11-18", "1"), ("2026-11-19", "1.5")):
            app.market.manual(code, day, nav=nav)
            app.market.manual(other, day, nav=nav)

        with patch("dashboard.today", return_value=date(2026, 11, 20)) as clock:
            home = Dashboard(app)
            self.addCleanup(home.close)
            home.refresh()
            self.assertEqual(home.daily_profit_caption.text(), "各基金最新日收益合计")
            self.assertEqual(home.metrics["daily_profit"].text(), "10.00")
            self.assertEqual(home.daily_table.item(0, 0).text(), "2026年11月19日")
            clock.return_value = date(2026, 11, 21)
            home.render()
            self.assertEqual(home.daily_table.item(0, 0).text(), "2026年11月19日")

            app.market.manual(code, "2026-11-20", nav="2.5")
            home.render()
            self.assertEqual(home.metrics["daily_profit"].text(), "15.00")
            self.assertEqual(home.daily_table.item(0, 0).text(), "2026年11月20日")
            self.assertEqual(home.daily_table.item(0, 1).text(), "10.00")
            home.fund.setCurrentIndex(home.fund.findData(other))
            home.render()
            self.assertEqual(home.daily_profit_caption.text(), "日收益（2026年11月19日）")
            self.assertEqual(home.metrics["daily_profit"].text(), "5.00")
        qt.processEvents()
