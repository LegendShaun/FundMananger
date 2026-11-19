from datetime import date
from decimal import Decimal
import json
import unittest
from unittest.mock import patch

from application import Application
from direct_sources import direct_source, plan_sources
from issuer_sources import ChinaAmcDirect, EFundsDirect, SouthernDirect


class IssuerSourcesTests(unittest.TestCase):
    def test_current_plan_platform_selects_the_issuer(self):
        app = Application(":memory:")
        self.addCleanup(app.close)
        cases = {
            "008701": ("华夏基金APP", ChinaAmcDirect),
            "019700": ("南方基金", SouthernDirect),
            "009051": ("易方达E钱包", EFundsDirect),
            "110020": ("易方达e钱包", EFundsDirect),
            "110026": ("易方达e钱包", EFundsDirect),
        }
        for code, (platform, _) in cases.items():
            app.store.save_fund(code, code)
            app.plans.save(code, platform=platform, amount=10)
        routes = plan_sources(app.store.db)
        self.assertEqual(routes.keys(), cases.keys())
        for code, (platform, expected) in cases.items():
            source, = routes[code]
            self.assertEqual(source.platform, platform)
            self.assertIsInstance(source, expected)
            self.assertIsNone(direct_source(code, "支付宝"))

    def test_southern_limit_keeps_the_issuer_update_date(self):
        api = {"code": "ETS-5BP00000", "data": {"currentDate": "2026年11月20日", "fundlist": [
            {"fundCode": "019700", "sgStatus": "1", "dtStatus": 1, "remark": "大额申购（含定投）限额调整为0.1万元。"}
        ]}}
        with patch("issuer_sources.download_bytes", return_value=json.dumps(api).encode()):
            source = SouthernDirect()
            self.assertFalse(source.fetch("019700", "2026-11-17", "2026-11-19").purchase_rules)
            rule, = source.fetch("019700", "2026-11-17", "2026-11-20").purchase_rules
        self.assertEqual((rule.day, rule.state, Decimal(rule.daily_limit), rule.observed_only),
                         ("2026-11-20", "limited", Decimal(1000), True))

    def test_southern_announcement_uses_effective_date_and_trading_days(self):
        api = {"code": "ETS-5BP00000", "data": {"currentDate": "2026年11月20日", "fundlist": [
            {"fundCode": "019700", "sgStatus": "1", "dtStatus": 1,
             "remark": "自2026年11月13日起，本基金各类份额的大额申购（含定投和转换转入）业务限额调整为1000元。"}
        ]}}
        with patch("issuer_sources.download_bytes", return_value=json.dumps(api).encode()):
            feed = SouthernDirect().fetch("019700", "2026-11-12", "2026-11-17")
        self.assertEqual([rule.day for rule in feed.purchase_rules], ["2026-11-13", "2026-11-16", "2026-11-17"])
        self.assertTrue(all(rule.announcement and not rule.observed_only and Decimal(rule.daily_limit) == 1000
                            for rule in feed.purchase_rules))

    def test_chinaamc_keeps_the_notice_effective_date_and_requires_dated_status(self):
        app = Application(":memory:")
        self.addCleanup(app.close)
        code = "008701"
        app.store.save_fund(code, code)
        plan = app.plans.save(code, start_day="2026-11-17", platform="华夏基金", amount=100,
                             confirmation_days=0)
        nav = "var JzzsDataObj={oneMonthNavList:{'time':['2026-11-17','2026-11-18'],'value':['2','3']}};"
        index = '<a href="../c/2026-11-18/11.shtml">调整申购、定期定额申购业务上限</a>'
        page = '<a href="/upload/resources/file/2026/11/18/11.pdf">公告附件</a>'
        notice = ("份额代码 008701。自2026年11月18日起，单个投资人单日累计申购（含定期定额申购）"
                  "各类别均应不超过人民币7,500万元。")
        with patch("issuer_sources.download", side_effect=[nav, index, page]), patch(
            "issuer_sources.public_pdf_text", return_value=notice
        ):
            self.assertFalse(app.market.update_all([], end=date(2026, 11, 19),
                                                   direct_sources=plan_sources(app.store.db)))
        row, = app.store.db.execute("SELECT * FROM subscription_rules").fetchall()
        self.assertEqual((row["day"], Decimal(row["daily_limit"]), row["observed_only"]),
                         ("2026-11-18", Decimal(75_000_000), 1))
        self.assertEqual(app.simulation.check(plan, "2026-11-18", 1), "pending")
        with app.store.write() as db:
            app.market.save_purchase_rule(db, code, "2026-11-18", "", "limited", None, "Dated")
        self.assertEqual(app.simulation.check(plan, "2026-11-18", 1), "filled")

    def test_efunds_uses_the_personal_online_channel_on_each_published_date(self):
        source = EFundsDirect()
        nav = 'mk_009051_1y="0_1_2_3_4;20261119_0.1_1.25_1.30_0.3;";'
        dates = json.dumps({"data": ["2026-11-18", "2026-11-19", "2026-11-20"]})
        result = json.dumps({"data": {"individual": [
            {"agencyName": "非直销机构", "subscription": True, "sip": True, "limit": "1元"},
            {"agencyName": "网上直销", "subscription": True, "sip": True, "limit": "2万元"},
        ], "organization": [{"agencyName": "网上直销", "subscription": False}]}})
        with patch("issuer_sources.download", side_effect=[nav, dates, result]) as fetch:
            feed = source.fetch("009051", "2026-11-19", "2026-11-19")
        rule, = feed.purchase_rules
        quote, = feed.quotes
        self.assertEqual((rule.day, rule.state, Decimal(rule.daily_limit), rule.observed_only),
                         ("2026-11-19", "limited", Decimal(20_000), False))
        self.assertEqual((quote.day, quote.nav), ("2026-11-19", "1.25"))
        self.assertTrue(fetch.call_args.args[0].endswith("date=2026-11-19"))
