from datetime import date
import os
import unittest
from unittest.mock import patch

from PySide6.QtCore import QDate
from PySide6.QtWidgets import QApplication

from application import Application
from dashboard import Dashboard
from fund_page import FundPage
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
    def test_fund_list_sorts_only_profits_for_the_selected_day(self):
        with patch.dict(os.environ, {"QT_QPA_PLATFORM": "offscreen"}):
            qt = QApplication.instance() or QApplication([])
        app = Application(":memory:")
        self.addCleanup(app.close)
        start, selected_day = "2026-11-18", "2026-11-20"
        for code, nav, day in (("000001", 3, "2026-11-19"), ("000002", "0.8", selected_day),
                               ("000003", 1, selected_day), ("000004", "1.2", selected_day)):
            app.store.save_fund(code, code, holdings=[("A", start, 10, 10, 1)])
            app.market.manual(code, start, nav=1)
            app.market.manual(code, day, nav=nav)
        app.store.save_fund("000004", "000004", holdings=[("B", start, 20, 20, 1)], edit=True)
        app.store.save_fund("000005", "000005", holdings=[("B", start, 10, 10, 1)])

        with patch("fund_page.iso", return_value=selected_day):
            page = FundPage(app, None, None, None, None)
            self.addCleanup(page.close)
            self.assertTrue(page.profit_date.isEnabled())
            self.assertTrue(page.profit_date.lineEdit().isReadOnly())
            self.assertEqual(page.profit_date.date(), QDate(2026, 11, 19))
            page.profit_date.setDate(QDate(2026, 11, 20))
            self.assertTrue(page.use_profit_date.isChecked())
            self.assertEqual([page.list.horizontalHeaderItem(i).text() for i in range(page.list.columnCount())],
                             ["代码", "名称", "市值", "成本", "持仓收益", "日收益", "收益率", "收益日期"])
            page.platform_filter.setCurrentIndex(page.platform_filter.findData("A"))
            self.assertEqual(page.list.rowCount(), 4)
            page.sort_by_column(5)
            self.assertEqual(page.list.item(0, 2).text(), "12.00")
            self.assertEqual([page.list.item(row, 5).text() for row in range(4)],
                             ["2.00", "0.00", "-2.00", "—"])
            page.sort_by_column(5)
            self.assertEqual([page.list.item(row, 5).text() for row in range(4)],
                             ["-2.00", "0.00", "2.00", "—"])
        qt.processEvents()

    def test_home_totals_only_the_latest_date_with_calculated_profits(self):
        with patch.dict(os.environ, {"QT_QPA_PLATFORM": "offscreen"}):
            qt = QApplication.instance() or QApplication([])
        app = Application(":memory:")
        self.addCleanup(app.close)
        code = "000001"
        app.store.save_fund(code, "Fund", holdings=[("A", "2026-11-18", 10, 10, 1)])
        other = "000002"
        app.store.save_fund(other, "Other Fund", holdings=[("B", "2026-11-18", 10, 10, 1)])
        for day, nav in (("2026-11-18", "1"), ("2026-11-19", "1.5")):
            app.market.manual(code, day, nav=nav)
            app.market.manual(other, day, nav=nav)

        with patch("dashboard.today", return_value=date(2026, 11, 20)) as clock:
            home = Dashboard(app)
            self.addCleanup(home.close)
            home.refresh()
            self.assertEqual(home.daily_profit_caption.text(), "日收益（2026年11月19日）")
            self.assertEqual(home.metrics["daily_profit"].text(), "10.00")
            self.assertEqual(home.daily_table.item(0, 0).text(), "2026年11月19日")
            clock.return_value = date(2026, 11, 21)
            home.render()
            self.assertEqual(home.daily_table.item(0, 0).text(), "2026年11月19日")

            app.market.manual(code, "2026-11-20", nav="2.5")
            home.render()
            self.assertEqual(home.daily_profit_caption.text(), "日收益（2026年11月20日） · 1 只基金待更新")
            self.assertEqual(home.metrics["daily_profit"].text(), "10.00")
            self.assertEqual(home.daily_table.item(0, 0).text(), "2026年11月20日")
            self.assertEqual(home.daily_table.item(0, 1).text(), "10.00")
            home.fund.setCurrentIndex(home.fund.findData(other))
            home.render()
            self.assertEqual(home.daily_profit_caption.text(), "日收益（2026年11月19日）")
            self.assertEqual(home.metrics["daily_profit"].text(), "5.00")
            app.store.save_fund(other, "纳斯达克100", edit=True)
            clock.return_value = date(2026, 11, 20)
            home.render()
            self.assertEqual(home.daily_table.rowCount(), 3)
            self.assertEqual(home.daily_table.item(0, 0).text(), "2026年11月20日")
            self.assertEqual(home.daily_table.item(1, 0).text(), "2026年11月19日")
            self.assertEqual(home.daily_table.item(1, 1).text(), "—")
            self.assertEqual(home.daily_table.item(2, 0).text(), "2026年11月18日")
            self.assertEqual(home.daily_table.item(2, 1).text(), "—")
            app.market.manual(other, "2026-11-20", nav="2.5")
            clock.return_value = date(2026, 11, 23)
            home.render()
            self.assertEqual(home.daily_table.rowCount(), 4)
            self.assertEqual(home.daily_table.item(0, 0).text(), "2026年11月23日")
            self.assertEqual(home.daily_table.item(0, 1).text(), "10.00")
        qt.processEvents()
