from datetime import date
from decimal import Decimal
import unittest
from unittest.mock import patch

from application import Application
from dca import Plans
from direct_sources import DachengDirect, plan_sources
from fund_store import Store
from ledger import Ledger
from issuer_sources import EFundsDirect
from market import Eastmoney, Feed, JsonSource, Market, PurchaseRule, Quote
from morgan import MorganDirect
from simulation import Simulation


class Source:
    def __init__(self, name, nav):
        self.name, self.nav = name, nav

    def fetch(self, code, start, end):
        return Feed(self.name, [Quote(code, end, self.nav, True)])


class MarketTests(unittest.TestCase):
    def test_exact_day_lookup_requires_matching_sources(self):
        day = "2026-01-02"
        self.assertIsNone(Market.lookup_nav("000001", day, []))
        self.assertEqual(Decimal(Market.lookup_nav("000001", day, [Source("A", "2"), Source("B", "2.00")])), 2)
        with self.assertRaises(ValueError):
            Market.lookup_nav("000001", day, [Source("A", "2"), Source("B", "3")])

    def test_conflict_does_not_create_quote_and_manual_reprices_simulation(self):
        store = Store(":memory:")
        self.addCleanup(store.db.close)
        store.save_fund("000001", "Fund")
        plan = Plans(store).save("000001", platform="A", amount=100, confirmation_days=0)
        simulation = Simulation(store)
        ledger = Ledger(store)
        market = Market(ledger)
        day = "2026-01-02"
        errors = market.refresh("000001", day, day, [Source("A", "2"), Source("B", "3")])
        self.assertEqual(len(errors), 1)
        self.assertEqual(simulation.check(plan, day, 1), "pending")
        market.manual("000001", day, nav="2")
        simulation.record_market_day("000001", day, subscription_open=True)
        self.assertEqual(simulation.check(plan, day, 1), "filled")
        market.manual("000001", day, nav="2.5")
        self.assertEqual(ledger.replay()[0][("000001", "A")].shares, Decimal(40))
        self.assertFalse(market.refresh("000001", day, day, [Source("A", "1")]))
        self.assertEqual(market.metadata(store.db, "000001", day)["nav"], "2.5")

    def test_automatic_purchase_limits_match_platform_and_dated_status(self):
        store = Store(":memory:")
        self.addCleanup(store.db.close)
        day = "2026-11-20"
        for code in ("000001", "000002", "000003"):
            store.save_fund(code, code)
        plans, sim = Plans(store), Simulation(store)
        market = Market(Ledger(store))
        accepted = plans.save("000001", platform="天天基金", amount=10, confirmation_days=0)
        too_large = plans.save("000002", platform="天天基金", amount=11, confirmation_days=0)
        direct = plans.save("000003", platform="直销", amount=5, confirmation_days=0)

        def response(url):
            if "Fund_JJJZ_Data" in url:
                return """var reData={datas:[
                    ["000001","Fund","Type","2","11-20","限大额","","","10","10"],
                    ["000002","Fund","Type","2","11-20","限大额","","","10","10"],
                    ["000003","Fund","Type","2","11-20","限大额","","","10","10"]
                ],record:"3",pages:"1",curpage:"1",showday:["2026-11-20"]}"""
            return """{"ErrCode":0,"TotalCount":1,"Data":{"LSJZList":[
                {"FSRQ":"2026-11-20","DWJZ":"2","SGZT":"限制大额申购"}
            ]}}"""

        with patch("market.today", return_value=date.fromisoformat(day)), patch("market.download", side_effect=response):
            self.assertEqual(market.update_all([Eastmoney()]), [])
        self.assertEqual(sim.check(accepted, day, 1), "filled")
        self.assertEqual(sim.check(too_large, day, 1), "pending")
        self.assertEqual(sim.check(direct, day, 1), "pending")
        self.assertIsNone(store.db.execute(
            "SELECT daily_limit FROM subscription_rules WHERE fund='000003' AND platform=''").fetchone()[0])

        with patch("market.download", return_value="""{"code":"000003","quotes":[],"purchase_rules":[
            {"day":"2026-11-20","platform":"直销","state":"limited","daily_limit":"5"}
        ]}"""):
            self.assertEqual(market.refresh("000003", day, day, [JsonSource("https://example.test")]), [])
        self.assertEqual(sim.check(direct, day, 1), "filled")

    def test_morgan_rules_are_scoped_to_its_platform_and_notice_effective_date(self):
        source = MorganDirect()
        nav = """<Root>
          <Fund FundCode="017641" FundDate="2026-07-24" NetValue="1.5" FundState="正常开放"/>
          <Fund FundCode="017641" FundDate="2026-07-27" NetValue="2" FundState="正常开放"/>
          <Fund FundCode="017641" FundDate="2026-07-28" NetValue="3" FundState="暂停交易"/>
          <Fund FundCode="000001" FundDate="2026-07-27" NetValue="99" FundState="正常开放"/>
        </Root>"""
        notices = """<comment><items>
          <item time="2026.07.24" title="调整大额申购及定期定额投资限制金额"
                url="https://www.cifm.com/fund/017641/announce/202607/example.pdf"/>
        </items></comment>"""
        text = ("基金主代码 017641。本公司决定自 2026 年 7 月 27 日起对本基金申购、"
                "定期定额投资及转换转入业务进行限制。单个人民币份额类别的单日申购、"
                "定期定额投资及转换转入金额累计限额为 10.00 元。")
        with patch("morgan.download", side_effect=[nav, notices]), patch.object(
            source, "read_limit", return_value=source.parse_limit(text)
        ):
            feed = source.fetch("017641", "2026-07-24", "2026-07-28")
        self.assertEqual([item.nav for item in feed.quotes], ["1.5", "2", "3"])
        self.assertEqual({(rule.day, rule.platform, rule.state, rule.daily_limit) for rule in feed.purchase_rules}, {
            ("2026-07-27", "摩根资产管理", "limited", "10.00"),
            ("2026-07-28", "摩根资产管理", "closed", None),
        })
        with self.assertRaises(ValueError):
            source.parse_limit("017641 具体规则以交易页面为准")

    def test_official_sources_follow_saved_plan_fund_and_purchase_platform(self):
        app = Application(":memory:")
        self.addCleanup(app.close)
        for code in ("000834", "017641", "000001"):
            app.store.save_fund(code, code)
        platform = "大成基金APP"
        plan = app.plans.save("000834", platform=platform, amount=100)
        app.plans.save("017641", platform="支付宝", amount=10)
        app.plans.save("000001", platform="大成基金", amount=100)
        direct = plan_sources(app.store.db)
        self.assertEqual(set(direct), {"000834"})
        self.assertIsInstance(direct["000834"][0], DachengDirect)
        self.assertEqual(direct["000834"][0].platform, platform)

        app.plans.save("000834", plan=plan, platform="支付宝")
        self.assertEqual(plan_sources(app.store.db), {})
        plan = app.store.db.execute("SELECT id FROM plans WHERE fund='017641'").fetchone()[0]
        app.plans.save("017641", plan=plan, platform="摩根资产管理")
        self.assertIsInstance(plan_sources(app.store.db)["017641"][0], MorganDirect)

    def test_refresh_rechecks_cached_rules_against_the_plan_platform(self):
        app = Application(":memory:")
        self.addCleanup(app.close)
        code, day, platform = "009051", "2026-11-17", "易方达e钱包"
        end = date.fromisoformat(day)
        app.store.save_fund(code, code)
        plan = app.plans.save(code, start_day=day, platform=platform, amount=100, confirmation_days=0)
        public = Source("通用行情", "2")
        db = app.store.db

        with patch.object(EFundsDirect, "fetch", return_value=Feed(EFundsDirect.name, [])):
            self.assertFalse(app.market.update_all([public], end=end, direct_sources=plan_sources(db)))
        self.assertEqual(app.scheduler.run(end)[(plan, end)], "pending")
        self.assertEqual(app.market.metadata(db, code, day)["nav_source"], public.name)

        with app.store.write() as db:
            app.market.save_purchase_rule(db, code, day, platform, "closed", None, "旧规则来源")
        routes = plan_sources(db)
        self.assertEqual(routes[code][0].pending_days, {day})
        official = Feed(EFundsDirect.name, [Quote(code, day, nav="2.5")],
                        purchase_rules=[PurchaseRule(code, day, platform, "limited", "100")])
        competing = Feed(public.name, [Quote(code, day, "2", True)],
                         purchase_rules=[PurchaseRule(code, day, platform, "closed")])
        with patch.object(EFundsDirect, "fetch", return_value=official), patch.object(
            public, "fetch", return_value=competing
        ):
            self.assertFalse(app.market.update_all([public], end=end, direct_sources=routes))

        self.assertEqual(app.scheduler.run(end)[(plan, end)], "filled")
        self.assertEqual(app.market.metadata(db, code, day)["nav_source"], EFundsDirect.name)
        rule, = db.execute("SELECT * FROM subscription_rules").fetchall()
        self.assertEqual((rule["source"], Decimal(rule["daily_limit"])), (EFundsDirect.name, 100))
        self.assertEqual(Decimal(db.execute("SELECT shares FROM executions").fetchone()[0]), 40)

        with patch.object(EFundsDirect, "fetch", side_effect=OSError("offline")), patch.object(
            public, "fetch", return_value=competing
        ):
            self.assertEqual(len(app.market.update_all([public], end=end, direct_sources=plan_sources(db))), 1)
        self.assertEqual(app.market.metadata(db, code, day)["nav_source"], EFundsDirect.name)
        self.assertEqual(db.execute("SELECT source FROM subscription_rules").fetchone()[0], EFundsDirect.name)

    def test_announcement_takes_priority_over_legacy_manual_status_and_generic_sources(self):
        app = Application(":memory:")
        self.addCleanup(app.close)
        code, platform = "009051", "易方达e钱包"
        day, following = "2026-11-18", "2026-11-19"
        app.store.save_fund(code, code)
        plan = app.plans.save(code, start_day=day, platform=platform, amount=100, confirmation_days=1)
        with app.store.write() as db:
            app.market.save(db, code, day, "2", False, "历史净值", "手动", None)
            app.market.save(db, code, following, None, True, None, "手动", None)
        self.assertEqual(app.simulation.check(plan, day, 1), "pending")

        direct, = plan_sources(db)[code]
        public = Source("通用行情", "2")
        other = Source("备用行情", "2")
        notice = Feed(direct.name, [], purchase_rules=[
            PurchaseRule(code, date_text, platform, "limited", "100", announcement=True)
            for date_text in (day, following)
        ])
        rival = Feed(other.name, [Quote(code, day, "2", False)],
                     purchase_rules=[PurchaseRule(code, day, platform, "closed")])
        with patch.object(direct, "fetch", return_value=notice), patch.object(other, "fetch", return_value=rival):
            errors = app.market.refresh(code, day, following, [other], direct=[direct])
        self.assertFalse(errors)
        self.assertEqual(app.simulation.check(plan, day, 1, through=following), "waiting_confirmation")

        generic = Feed(public.name, [Quote(code, day, "2", True)])
        with patch.object(direct, "fetch", return_value=Feed(direct.name, [])), patch.object(
            public, "fetch", return_value=generic
        ), patch.object(other, "fetch", return_value=rival):
            errors = app.market.refresh(code, day, day, [public, other], direct=[direct])
        self.assertEqual(len(errors), 1)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM quote_conflicts").fetchone()[0], 0)
        self.assertEqual(db.execute("SELECT source FROM subscription_rules WHERE day=?", (day,)).fetchone()[0],
                         f"{direct.name}公告")
        app.simulation.record_market_day(code, following, nav=3)
        self.assertEqual(app.simulation.check(plan, day, 1, through=following), "filled")

    def test_dacheng_direct_limit_is_saved_for_the_query_day_only(self):
        app = Application(":memory:")
        self.addCleanup(app.close)
        code = "000834"
        day = date(2026, 11, 20)
        app.store.save_fund(code, code)
        plan = app.plans.save(code, platform="大成基金", amount=100, confirmation_days=0)
        markup = """<li data-value-fund_code="000835">A/C各限额10元，支持日定投</li>
                    <li data-value-fund_code="000834"><p>A/C各限额100元，支持日定投</p></li>"""
        with patch("direct_sources.today", return_value=day), patch("direct_sources.download", return_value=markup):
            self.assertFalse(app.market.update_all([], end=day, direct_sources=plan_sources(app.store.db)))
        db = app.store.db
        row, = db.execute("SELECT * FROM subscription_rules").fetchall()
        self.assertEqual((row["day"], row["platform"], row["source"], row["observed_only"]),
                         (day.isoformat(), "大成基金", "大成基金官网", 1))
        self.assertEqual(Decimal(row["daily_limit"]), 100)
        app.simulation.record_market_day(code, day.isoformat(), nav=5)
        self.assertEqual(app.simulation.check(plan, day.isoformat(), 1), "pending")
        with app.store.write() as db:
            app.market.save_purchase_rule(db, code, day.isoformat(), "", "limited", None, "Dated evidence")
        self.assertEqual(app.simulation.check(plan, day.isoformat(), 1), "filled")
