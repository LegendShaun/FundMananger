from html import unescape
import re

from issuer_sources import ChinaAmcDirect, EFundsDirect, SouthernDirect
from market import Feed, PurchaseRule, download
from morgan import MorganDirect
from scheduler import today


class DachengDirect:
    name = "大成基金官网"
    platform = "大成基金"
    code = "000834"
    codes = {code}
    url = "https://www.dcfund.com.cn/main/home/index.shtml"

    def fetch(self, code, start, end):
        day = today().isoformat()
        if code != self.code or not start <= day <= end:
            return Feed(self.name, [])

        card = re.search(
            rf"""<li\b[^>]*\bdata-value-fund_code\s*=\s*["']{code}["'][^>]*>(.*?)</li>""",
            download(self.url), re.DOTALL,
        )
        if not card:
            return Feed(self.name, [])

        text = re.sub(r"\s+", "", unescape(re.sub(r"<[^>]+>", " ", card[1])))
        if "暂停定投" in text or "暂停申购" in text:
            rule = PurchaseRule(code, day, self.platform, "closed", observed_only=True)
        else:
            cap = re.search(r"(?:各|单日|日累计)?限额(?:为)?([0-9,]+(?:\.[0-9]+)?)元", text)
            if cap is None or "支持日定投" not in text:
                return Feed(self.name, [])
            rule = PurchaseRule(code, day, self.platform, "limited", cap[1].replace(",", ""), observed_only=True)
        return Feed(self.name, [], purchase_rules=[rule])


DIRECT_SOURCES = {
    DachengDirect: {"大成", "大成基金", "大成基金app", "大成基金直销", "大成基金官网", "大成直销"},
    MorganDirect: {"摩根资产管理", "摩根资产管理app", "摩根资产管理官网", "摩根基金", "摩根基金app", "摩根基金直销"},
    ChinaAmcDirect: {"华夏", "华夏基金", "华夏基金app", "华夏基金官网", "华夏直销", "华夏基金直销"},
    SouthernDirect: {"南方", "南方基金", "南方基金app", "南方基金官网", "南方直销", "南方基金直销"},
    EFundsDirect: {"易方达", "易方达e钱包", "易方达基金", "易方达基金app", "易方达官网", "易方达基金官网", "易方达直销"},
}


def direct_source(code, platform):
    for source_type, aliases in DIRECT_SOURCES.items():
        if code in source_type.codes and platform and platform.strip().casefold() in aliases:
            source = source_type()
            source.platform = platform.strip()
            return source
    return None


def plan_sources(db):
    sources = {}
    for code, platform in db.execute("""
        SELECT DISTINCT p.fund,v.platform FROM plans p JOIN plan_versions v ON v.plan=p.id
        WHERE (p.state!='ended' AND v.version=(SELECT MAX(version) FROM plan_versions WHERE plan=p.id))
            OR EXISTS (
                SELECT 1 FROM executions e WHERE e.plan=v.plan AND e.version=v.version
                AND e.status IN ('pending','waiting_nav','waiting_confirmation')
            )
    """):
        source = direct_source(code, platform)
        if isinstance(source, EFundsDirect):
            source.pending_days = {
                row[0] for row in db.execute("""
                    SELECT DISTINCT COALESCE(e.application_day,e.day)
                    FROM executions e JOIN plans p ON p.id=e.plan
                    JOIN plan_versions v ON v.plan=e.plan AND v.version=e.version
                    LEFT JOIN subscription_rules r ON r.fund=p.fund AND r.day=COALESCE(e.application_day,e.day)
                        AND r.platform=v.platform AND r.source=? AND r.observed_only=0
                        AND (r.state!='limited' OR r.daily_limit IS NOT NULL)
                    WHERE p.fund=? AND v.platform=? AND r.fund IS NULL
                    AND e.status IN ('pending','waiting_nav','waiting_confirmation')
                """, (source.name, code, platform))
            }
        if source is not None:
            sources.setdefault(code, []).append(source)
    return sources
