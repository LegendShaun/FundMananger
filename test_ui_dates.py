import unittest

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

