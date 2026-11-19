from decimal import Decimal
import unittest
from unittest.mock import patch

from dca import Plans
from fund_store import Store
from ledger import Ledger
from market import Eastmoney, Feed, JsonSource, Market, Quote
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
        market.manual("000001", day, nav="2", opened=True)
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

        from datetime import date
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
