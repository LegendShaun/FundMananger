from datetime import date
from io import BytesIO
import re
from urllib.parse import urlsplit
from xml.etree import ElementTree

from pypdf import PdfReader
from pypdf.errors import PyPdfError

from market import Feed, PurchaseRule, Quote, download, download_bytes


class MorganDirect:
    name = "摩根资产管理官网"
    platform = "摩根资产管理"
    code = "017641"
    nav_url = "https://www.cifm.com/images/month/net_value_his30.xml"
    notice_url = "https://www.cifm.com/fund/017641/announce/data_2723.xml"

    def fetch(self, code, start, end):
        if code != self.code:
            return Feed(self.name, [])

        quotes = []
        open_days = set()
        purchase_rules = []
        for row in self.xml(self.nav_url).iter("Fund"):
            if row.get("FundCode") != code:
                continue
            day = row.attrib["FundDate"]
            if not start <= day <= end:
                continue
            nav = row.get("NetValue")
            if nav:
                quotes.append(Quote(code, day, nav))
            state = row.get("FundState")
            if state == "正常开放":
                open_days.add(day)
            elif state in {"暂停交易", "暂停申购"}:
                purchase_rules.append(PurchaseRule(code, day, self.platform, "closed"))

        if open_days:
            notice_day, url = self.latest_notice(end)
            effective, limit = self.read_limit(url)
            for day in sorted(open_days):
                if day >= max(notice_day, effective):
                    purchase_rules.append(PurchaseRule(code, day, self.platform, "limited", limit))
        return Feed(self.name, quotes, name_of_fund="摩根标普500指数(QDII)人民币A",
                    kind="指数型-海外股票", purchase_rules=purchase_rules)

    @staticmethod
    def xml(url):
        try:
            return ElementTree.fromstring(download(url))
        except ElementTree.ParseError as error:
            raise ValueError("摩根公开数据格式无效") from error

    def latest_notice(self, end):
        notices = []
        for item in self.xml(self.notice_url).iter("item"):
            title = item.get("title", "")
            if ("申购" not in title or "节假日" in title
                    or not any(word in title for word in ("大额", "限额", "暂停申购", "恢复申购"))):
                continue
            published = date.fromisoformat(item.attrib["time"].replace(".", "-")).isoformat()
            if published <= end:
                notices.append((published, item.attrib["url"]))
        if not notices:
            raise ValueError("摩根官网未提供该区间可读取的申购公告")
        return max(notices)

    def read_limit(self, url):
        location = urlsplit(url)
        if (location.scheme != "https" or location.netloc != "www.cifm.com"
                or not location.path.startswith(f"/fund/{self.code}/announce/")
                or not location.path.endswith(".pdf")):
            raise ValueError("摩根申购公告地址与基金档案不符")
        try:
            with BytesIO(download_bytes(url)) as file:
                document = PdfReader(file)
                if len(document.pages) > 8:
                    raise ValueError("摩根申购公告页数超出预期")
                text = "".join(page.extract_text() for page in document.pages)
        except PyPdfError as error:
            raise ValueError("无法读取摩根申购公告") from error
        return self.parse_limit(text)

    @classmethod
    def parse_limit(cls, text):
        compact = re.sub(r"\s+", "", text)
        if cls.code not in compact:
            raise ValueError("摩根申购公告未识别到对应基金代码")
        effective = re.search(r"自(20\d{2})年(\d{1,2})月(\d{1,2})日起[^。]*定期定额投资[^。]*限制", compact)
        amount = re.search(r"单个人民币份额类别的单日申购[^。]*定期定额投资[^。]*累计限额为([\d,.]+)元", compact)
        if not effective or not amount:
            raise ValueError("摩根最新申购公告的人民币定投限额需要核实")
        day = date(*(int(value) for value in effective.groups())).isoformat()
        return day, amount[1].replace(",", "")
