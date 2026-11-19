from datetime import date, timedelta
from decimal import Decimal
from html import unescape
import json
import re
from urllib.parse import urlencode, urljoin, urlsplit

from exchange_calendar import exchange_closed
from market import Feed, PurchaseRule, Quote, download, download_bytes, public_pdf_text


MONEY = r"([0-9,]+(?:\.[0-9]+)?)\s*(亿|万)?\s*元"


def yuan(amount, unit):
    multiplier = {None: 1, "万": 10_000, "亿": 100_000_000}[unit]
    return str(Decimal(amount.replace(",", "")) * multiplier)


class ChinaAmcDirect:
    name = "华夏基金官网"
    platform = "华夏基金"
    codes = {"008701"}
    announcement_index = "https://fund.chinaamc.com/product/publishGgList.do"
    nav_url = "https://m.chinaamc.com/fund/{code}/JzzsData.js"

    def fetch(self, code, start, end):
        if code not in self.codes:
            return Feed(self.name, [])

        page = download(self.nav_url.format(code=code))
        data = re.search(r"""oneMonthNavList:\s*\{\s*['"]time['"]:(\[[^]]*\]),['"]value['"]:(\[[^]]*\])""", page)
        if not data:
            raise ValueError("未识别到华夏官网近一个月净值")
        days, navs = (json.loads(field.replace("'", '"')) for field in data.groups())
        quotes = [Quote(code, day, nav) for day, nav in zip(days, navs, strict=True) if start <= day <= end and nav]

        rules = []
        if quotes:
            effective, limit = self.latest_limit(code, end)
            rules = [PurchaseRule(code, q.day, self.platform, "limited", limit, observed_only=True, announcement=True)
                     for q in quotes if q.day >= effective]
        return Feed(self.name, quotes, purchase_rules=rules)

    def latest_limit(self, code, end):
        index = f"{self.announcement_index}?{urlencode(dict(fundcode=code))}"
        notices = []
        for href, label in re.findall(r"""<a\b[^>]*href=["']([^"']+)["'][^>]*>(.*?)</a>""", download(index), re.DOTALL):
            title = unescape(re.sub(r"<[^>]*>", "", label))
            path = re.fullmatch(r"\.\./c/(\d{4}-\d{2}-\d{2})/\d+\.shtml", href)
            if (path and path[1] <= end and "申购" in title and "节假日" not in title
                    and any(word in title for word in ("上限", "限额", "大额", "暂停申购", "恢复申购"))):
                notices.append((path[1], urljoin(index, href)))
        if not notices:
            raise ValueError("华夏官网未找到该区间的限额公告")
        published, url = max(notices)
        link = re.search(r"""href=["'](/upload/resources/file/[^"']+\.pdf)["']""", download(url))
        if not link or urlsplit(urljoin(url, link[1])).netloc != "fund.chinaamc.com":
            raise ValueError("华夏限额公告附件格式无效")
        effective, limit = self.parse_limit(public_pdf_text(urljoin(url, link[1])), code)
        return max(published, effective), limit

    @staticmethod
    def parse_limit(text, code):
        compact = re.sub(r"\s+", "", text)
        match = re.search(
            r"自(20\d{2})年(\d{1,2})月(\d{1,2})日起[^。]*单个投资人单日累计申购"
            r"[^。]*各类别均应不超过人民币" + MONEY, compact,
        )
        if not match or code not in compact:
            raise ValueError("华夏最新公告的定投限额需要核实")
        return date(*(int(value) for value in match.groups()[:3])).isoformat(), yuan(*match.groups()[3:])


class SouthernDirect:
    name = "南方基金官网"
    platform = "南方基金"
    codes = {"019700"}
    url = "https://www.nffund.com/nfwebApi/customer/subscriptionAndRedemptionStatus"
    page_url = "https://www.nffund.com/new/transaction-guide/product-status-and-limits.html"

    def fetch(self, code, start, end):
        if code not in self.codes:
            return Feed(self.name, [])
        payload = json.loads(download_bytes(self.url, data=b"", headers={
            "Referer": self.page_url, "X-Requested-With": "XMLHttpRequest",
        }))
        if payload.get("code") != "ETS-5BP00000":
            raise ValueError("南方官网产品状态查询失败")
        data = payload["data"]
        stamp = re.fullmatch(r"(\d{4})[年-](\d{1,2})[月-](\d{1,2})日?", data["currentDate"])
        if not stamp:
            raise ValueError("未识别到南方官网状态日期")
        day = date(*(int(value) for value in stamp.groups())).isoformat()
        if day < start:
            return Feed(self.name, [])
        row = next((item for item in data["fundlist"] if item.get("fundCode") == code), None)
        if row is None:
            return Feed(self.name, [])
        subscription, scheduled = str(row.get("sgStatus")), str(row.get("dtStatus"))
        if "0" in (subscription, scheduled) or str(row.get("transactionState")) == "10":
            rule = PurchaseRule(code, day, self.platform, "closed", observed_only=True)
        elif subscription == scheduled == "1":
            remark = row.get("remark") or ""
            notice = re.search(
                r"自(20\d{2})年(\d{1,2})月(\d{1,2})日(?:起|开始)[^。；]*"
                r"申购[^。；]*(?:定投|定期定额)[^。；]*限额(?:调整|设置)?为\s*" + MONEY, remark,
            )
            if notice:
                year, month, day_of_month, amount, unit = notice.groups()
                effective = date(int(year), int(month), int(day_of_month))
                first = max(date.fromisoformat(start), effective)
                last = date.fromisoformat(min(day, end))
                if first <= last:
                    cap = yuan(amount, unit)
                    days = (first + timedelta(days=offset) for offset in range((last - first).days + 1))
                    return Feed(self.name, [], purchase_rules=[
                        PurchaseRule(code, eligible.isoformat(), self.platform, "limited", cap, announcement=True)
                        for eligible in days if not exchange_closed(eligible)
                    ])
            cap = re.search(r"限额(?:调整|设置)?为\s*" + MONEY, remark)
            state = "limited" if "限额" in remark or "大额申购" in remark else "open"
            rule = PurchaseRule(code, day, self.platform, state, yuan(*cap.groups()) if cap else None, observed_only=True)
        else:
            return Feed(self.name, [])
        return Feed(self.name, [], purchase_rules=[rule] if day <= end else [])


class EFundsDirect:
    name = "易方达基金官网"
    platform = "易方达e钱包"
    codes = {"009051", "110020", "110026"}
    trade_url = "https://api.efunds.com.cn/xcowch/front/fund/tradestatus/{code}"
    nav_url = "https://cdn.efunds.com.cn/market/2.0/{code}_1y.js"

    def __init__(self):
        self.pending_days = set()

    def fetch(self, code, start, end):
        if code not in self.codes:
            return Feed(self.name, [])

        data = re.fullmatch(rf'\s*mk_{code}_1y="0_1_2_3_4;([^"]*)";\s*', download(self.nav_url.format(code=code)))
        if not data:
            raise ValueError("未识别到易方达官网历史净值")
        quotes = []
        for row in data[1].strip(";").split(";"):
            raw_date, _, nav, _, _ = row.split("_")
            day = date.fromisoformat(raw_date).isoformat()
            if start <= day <= end and nav:
                quotes.append(Quote(code, day, nav))

        url = self.trade_url.format(code=code)
        dates = json.loads(download(f"{url}/dates"))["data"]
        available = sorted({day for day in dates if start <= day <= end})
        selected = self.pending_days.union(available[-5:])
        rules = []
        for day in available:
            if day not in selected:
                continue
            result = json.loads(download(f"{url}?{urlencode(dict(date=day))}"))["data"]
            online = next((row for row in result.get("individual", ())
                           if row.get("agencyName") in {"网上交易", "网上直销"}), None)
            if online is None:
                continue
            status = self.platform_state(online)
            if status is not None:
                state, limit = status
                rules.append(PurchaseRule(code, day, self.platform, state, limit))
        return Feed(self.name, quotes, purchase_rules=rules)

    @staticmethod
    def platform_state(row):
        status = row.get("subscription"), row.get("sip")
        if any(value is False for value in status):
            return "closed", None
        if not all(value is True for value in status):
            return None
        cap_text = (row.get("limit") or "").strip()
        if cap_text in {"", "-", "无限额", "无"} and not row.get("quotaRemark") and not row.get("quotaType"):
            return "open", None
        cap = re.fullmatch(MONEY, cap_text)
        return "limited", yuan(*cap.groups()) if cap else None
