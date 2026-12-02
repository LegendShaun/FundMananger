from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal, DecimalException
from io import BytesIO
import json
import re
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

from pypdf import PdfReader
from pypdf.errors import PyPdfError

from fund_store import decimal
from ledger import day_string
from scheduler import CHINA, today
from simulation import subscription

MAX_RESPONSE = 8_000_000
PURCHASE_STATES = {
    "开放申购": "open", "限制大额申购": "limited", "限大额": "limited",
    "暂停申购": "closed", "封闭期": "closed", "不开放申购": "closed", "暂停开放": "closed",
}
PUBLIC_PURCHASE_SOURCE = "天天基金申购状态列表"


@dataclass(frozen=True)
class Quote:
    code: str
    day: str
    nav: str | None = None
    open: bool | None = None
    published: str | None = None


@dataclass(frozen=True)
class PurchaseRule:
    code: str
    day: str
    platform: str
    state: str
    daily_limit: str | None = None
    observed_only: bool = False
    announcement: bool = False


@dataclass
class Feed:
    name: str
    quotes: list
    name_of_fund: str = ""
    kind: str = ""
    purchase_rules: list = field(default_factory=list)


def download_bytes(url, timeout=8, *, data=None, headers=None):
    if urlsplit(url).scheme not in {"http", "https"}:
        raise ValueError("数据源必须为 HTTP 或 HTTPS")
    request = Request(url, data=data, headers={
        "User-Agent": "Mozilla/5.0", "Referer": "https://fundf10.eastmoney.com/", **(headers or {}),
    })
    with urlopen(request, timeout=timeout) as response:
        data = response.read(MAX_RESPONSE + 1)
    if len(data) > MAX_RESPONSE:
        raise ValueError("数据源响应过大")
    return data


def download(url, timeout=8):
    return download_bytes(url, timeout).decode("utf-8-sig")


def public_pdf_text(url):
    try:
        with BytesIO(download_bytes(url)) as file:
            document = PdfReader(file)
            if len(document.pages) > 8:
                raise ValueError("基金公告页数超出预期")
            return "".join(page.extract_text() for page in document.pages)
    except PyPdfError as error:
        raise ValueError("无法读取基金公告 PDF") from error


class Eastmoney:
    name = "天天基金历史净值"
    source = "https://api.fund.eastmoney.com/f10/lsjz"

    def profile(self, code):
        if not re.fullmatch(r"[0-9]{6}", code):
            raise ValueError("请输入六位基金代码")
        text = download(f"https://fund.eastmoney.com/pingzhongdata/{code}.js")
        fields = dict(re.findall(r'\b(fS_code|fS_name)\s*=\s*("(?:[^"\\]|\\.)*")', text))
        if json.loads(fields.get("fS_code", '""')) != code:
            raise ValueError("档案基金代码不符")
        return json.loads(fields["fS_name"]), ""

    def fetch(self, code, start, end):
        page = 1
        quotes, rules = [], []
        while True:
            params = urlencode(dict(fundCode=code, startDate=start, endDate=end, pageSize=100, pageIndex=page))
            payload = json.loads(download(f"{self.source}?{params}"))
            data = payload.get("Data")
            if payload.get("ErrCode") != 0 or not isinstance(data, dict):
                raise ValueError("历史净值接口暂不可用")
            for row in data["LSJZList"]:
                state = PURCHASE_STATES.get(row.get("SGZT"))
                status = {"open": True, "closed": False}.get(state)
                if state is not None:
                    rules.append(PurchaseRule(code, row["FSRQ"], "", state))
                nav = row.get("DWJZ")
                if data.get("SYType") == "1" or row.get("NAVTYPE") in ("2", 2):
                    nav = None
                if nav not in (None, "", "--") or status is not None:
                    quotes.append(Quote(code, row["FSRQ"], nav if nav not in ("", "--") else None, status))
            if page * 100 >= int(payload["TotalCount"]):
                return Feed(self.name, quotes, purchase_rules=rules)
            if page >= 250:
                raise ValueError("净值数据分页超限")
            page += 1


class EastmoneyPurchaseList:
    url = "https://fund.eastmoney.com/Data/Fund_JJJZ_Data.aspx"
    # The list uses this threshold for its "无限额" display.
    unlimited = Decimal("800000000")

    def fetch(self, codes, day):
        page = 1
        remaining = set(codes)
        rules = []
        while remaining:
            params = urlencode(dict(t=8, page=f"{page},20000", js="reData", sort="fcode,asc"))
            response = download(f"{self.url}?{params}")
            match = re.fullmatch(
                r'\s*var\s+reData\s*=\s*\{datas:(\[.*\]),record:"\d+",'
                r'pages:"(\d+)",curpage:"(\d+)",showday:\[[^\]]*\]\}\s*;?\s*', response, re.DOTALL)
            if not match or int(match[3]) != page:
                raise ValueError("公开申购状态列表结构无效")
            for row in json.loads(match[1]):
                if row[0] not in remaining:
                    continue
                remaining.remove(row[0])
                state = PURCHASE_STATES.get(row[5])
                if state is None:
                    continue
                limit = None
                if state != "closed" and re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", str(row[9])):
                    amount = decimal(row[9])
                    if 0 < amount < self.unlimited:
                        state, limit = "limited", str(amount)
                rules.append(PurchaseRule(row[0], day, "天天基金", state, limit, observed_only=True))
            if page >= int(match[2]):
                return rules
            if page >= 10:
                raise ValueError("公开申购状态列表分页超限")
            page += 1
        return rules


class EastmoneyArchive(Eastmoney):
    name = "天天基金净值走势"

    def fetch(self, code, start, end):
        if not re.fullmatch(r"[0-9]{6}", code):
            raise ValueError("基金代码无效")
        content = download(f"https://fund.eastmoney.com/pingzhongdata/{code}.js")
        match = re.search(r'\bfS_code\s*=\s*"([0-9]{6})"', content)
        if not match or match[1] != code:
            raise ValueError("走势基金代码不符")
        if re.search(r'\bishb\s*=\s*true', content):
            return Feed(self.name, [])
        trend = re.search(r"\bData_netWorthTrend\s*=\s*(\[[^;]*\]);", content)
        if not trend:
            raise ValueError("未找到单位净值走势")
        quotes = []
        for point in json.loads(trend[1], parse_float=str):
            day = datetime.fromtimestamp(int(point["x"]) // 1000, CHINA).date().isoformat()
            if start <= day <= end and point["y"] is not None:
                quotes.append(Quote(code, day, str(point["y"])))
        return Feed(self.name, quotes)


class JsonSource:
    def __init__(self, endpoint):
        self.endpoint = endpoint
        self.name = "备用 JSON"

    def fetch(self, code, start, end):
        separator = "&" if "?" in self.endpoint else "?"
        query = urlencode(dict(code=code, start=start, end=end))
        data = json.loads(download(self.endpoint + separator + query), parse_float=str)
        if data["code"] != code:
            raise ValueError("返回基金代码不符")
        quotes = []
        for row in data["quotes"]:
            if row.get("code", code) != code:
                raise ValueError("记录基金代码不符")
            trading, opened = row.get("trading"), row.get("open")
            if trading is not None and type(trading) is not bool:
                raise ValueError("交易日状态必须是布尔值")
            if trading is False:
                if opened is True:
                    raise ValueError("非交易日不能同时开放申购")
                opened = False
            quotes.append(Quote(code, row["day"], row.get("nav"), opened, row.get("published")))
        rules = [
            PurchaseRule(code, row["day"], row["platform"].strip(), row["state"], row.get("daily_limit"))
            for row in data.get("purchase_rules", [])
        ]
        if any(not rule.platform for rule in rules):
            raise ValueError("备用 JSON 的申购规则必须指定购买平台")
        return Feed(self.name, quotes, data.get("name", ""), data.get("kind", ""), rules)


class Market:
    def __init__(self, ledger):
        self.ledger = ledger
        self.store = ledger.store
        self.store.db.executescript("""
            CREATE TABLE IF NOT EXISTS quote_conflicts (
                fund TEXT NOT NULL REFERENCES funds(code), day TEXT NOT NULL,
                detail TEXT NOT NULL, detected TEXT NOT NULL, PRIMARY KEY(fund,day)
            );
        """)

    @staticmethod
    def validated(feed, code, start, end):
        records = {}
        for item in feed.quotes:
            day = day_string(item.day)
            if item.code != code or not start <= day <= end or day > today().isoformat() or day in records:
                raise ValueError("基金代码、日期范围或重复净值校验失败")
            nav = decimal(item.nav) if item.nav is not None else None
            if nav == 0 or (item.open is not None and type(item.open) is not bool):
                raise ValueError("无效的单位净值或申购状态")
            if item.published:
                published = datetime.fromisoformat(item.published)
                if (published.tzinfo is None or published > datetime.now(timezone.utc)
                        or published.astimezone(CHINA).date().isoformat() < day):
                    raise ValueError("净值公布时间与净值日期不相符")
            records[day] = Quote(code, day, str(nav) if nav is not None else None, item.open, item.published)
        return records

    @staticmethod
    def validated_rules(feed, code, start, end):
        rules = {}
        for rule in feed.purchase_rules:
            day = day_string(rule.day)
            key = (code, day, rule.platform)
            limit = decimal(rule.daily_limit) if rule.daily_limit is not None else None
            if (rule.code != code or not start <= day <= end or key in rules
                    or rule.state not in {"open", "closed", "limited"}
                    or (limit is not None and (limit <= 0 or rule.state != "limited"))):
                raise ValueError("申购状态或限额无效")
            rules[key] = (rule.state, str(limit.normalize()) if limit is not None else None,
                          rule.observed_only, rule.announcement)
        return rules

    @staticmethod
    def save_purchase_rule(db, code, day, platform, state, limit, source, *,
                           observed_only=False, announcement=False):
        db.execute("""
            INSERT INTO subscription_rules VALUES (?,?,?,?,?,?,?)
            ON CONFLICT(fund,day,platform) DO UPDATE SET
                state=excluded.state,daily_limit=excluded.daily_limit,source=excluded.source,
                observed_only=excluded.observed_only
            WHERE subscription_rules.observed_only=1 OR excluded.observed_only=0 OR ?
        """, (code, day, platform, state, limit, source, int(observed_only), announcement))

    @classmethod
    def lookup_nav(cls, code, day, sources):
        values = set()
        for source in sources:
            try:
                feed = source.fetch(code, day, day)
                record = cls.validated(feed, code, day, day).get(day)
                if record and record.nav is not None:
                    values.add(Decimal(record.nav))
            except (OSError, ValueError, TypeError, AttributeError, KeyError, DecimalException):
                continue
        if len(values) > 1:
            raise ValueError("数据源的申购日净值不一致，请核对后手动填写")
        return str(next(iter(values))) if values else None

    def refresh(self, code, start, end, sources, *, direct=()):
        errors, feeds, purchase_rules = [], [], {}
        direct = tuple(direct)
        direct_names = {source.name for source in direct}
        direct_by_platform = {source.platform: source.name for source in direct}
        for source in (*direct, *sources):
            try:
                feed = source.fetch(code, start, end)
                records = self.validated(feed, code, start, end)
                rules = self.validated_rules(feed, code, start, end)
                is_direct = source in direct
                if is_direct and any(key[2] != source.platform for key in rules):
                    raise ValueError("官网来源返回了不匹配的申购平台")
                feeds.append((feed.name, records, is_direct))
                for key, (state, limit, observed_only, announcement) in rules.items():
                    announcement = is_direct and announcement
                    priority = (not announcement, observed_only, not is_direct)
                    label = f"{feed.name}公告" if announcement else feed.name
                    purchase_rules.setdefault(key, {}).setdefault(priority, {})[(state, limit)] = label
            except (OSError, ValueError, TypeError, AttributeError, KeyError, DecimalException) as error:
                errors.append(f"{source.name}: {error}")
        with self.store.write() as db:
            for day in sorted({day for _, records, _ in feeds for day in records}):
                observations = [(name, records[day], is_direct)
                                for name, records, is_direct in feeds if day in records]
                navs = [(name, item) for name, item, _ in observations if item.nav is not None]
                direct_navs = [(name, item) for name, item, is_direct in observations
                               if is_direct and item.nav is not None]
                statuses = [(name, item) for name, item, is_direct in observations
                            if not is_direct and item.open is not None]
                old = self.metadata(db, code, day)
                cached_direct_nav = old and old["nav"] is not None and old["nav_source"] in direct_names
                if direct_navs or cached_direct_nav:
                    navs = direct_navs
                status_conflict = (len({item.open for _, item in statuses}) > 1
                                   or bool(old and old["subscription_open"] is not None
                                           and old["status_source"] != "手动"
                                           and any(item.open != bool(old["subscription_open"]) for _, item in statuses)))
                if status_conflict:
                    # Fund-level status conflicts do not invalidate NAV or platform announcements.
                    db.execute("UPDATE market_days SET subscription_open=NULL WHERE fund=? AND day=?", (code, day))
                    db.execute("UPDATE quote_sources SET status_source=NULL WHERE fund=? AND day=?", (code, day))
                    statuses = []
                    errors.append(f"{code} / {day} 通用申购状态来源不一致")
                nav_conflict = (len({Decimal(item.nav) for _, item in navs}) > 1
                                or bool(old and old["nav"] is not None and old["nav_source"] != "手动"
                                        and (not direct_navs or cached_direct_nav)
                                        and any(Decimal(item.nav) != Decimal(old["nav"]) for _, item in navs)))
                if nav_conflict:
                    detail = json.dumps([(name, item.nav, item.open) for name, item, _ in observations],
                                        ensure_ascii=False)
                    db.execute("INSERT OR REPLACE INTO quote_conflicts VALUES (?,?,?,?)",
                               (code, day, detail, self.now()))
                    errors.append(f"{code} / {day} 数据来源不一致")
                    continue
                nav_source, nav = navs[0] if navs else (None, None)
                status_source, status = statuses[0] if statuses else (None, None)
                self.save(db, code, day, nav.nav if nav else None, status.open if status else None,
                          nav_source, status_source, nav.published if nav else None)
                db.execute("DELETE FROM quote_conflicts WHERE fund=? AND day=?", (code, day))
            for key, candidates in purchase_rules.items():
                priority = min(candidates)
                no_announcement, observed_only, _ = priority
                direct_name = direct_by_platform.get(key[2])
                if direct_name:
                    cached = db.execute("""
                        SELECT source,observed_only FROM subscription_rules WHERE fund=? AND day=? AND platform=?
                    """, key).fetchone()
                    if cached:
                        cached_announcement = cached["source"] in {
                            f"{direct_name}公告", f'{direct_name.removesuffix("官网")}公告及交易日安排',
                        }
                        cached_priority = (not cached_announcement, cached["observed_only"],
                                           cached["source"] != direct_name and not cached_announcement)
                        if cached_priority < priority:
                            continue
                comparable = candidates[priority]
                if len(comparable) > 1:
                    db.execute("DELETE FROM subscription_rules WHERE fund=? AND day=? AND platform=?", key)
                    errors.append(f"{code} / {key[1]} 申购规则来源不一致")
                    continue
                ((state, limit), source), = comparable.items()
                self.save_purchase_rule(db, *key, state, limit, source, observed_only=observed_only,
                                        announcement=not no_announcement)
        return errors

    @staticmethod
    def now():
        return datetime.now(timezone.utc).isoformat()

    @staticmethod
    def metadata(db, code, day):
        return db.execute("""
            SELECT m.*,s.nav_source,s.status_source,s.updated,s.published
            FROM market_days m LEFT JOIN quote_sources s USING(fund,day)
            WHERE m.fund=? AND m.day=?
        """, (code, day)).fetchone()

    def save(self, db, code, day, nav, opened, nav_source, status_source, published):
        previous = self.metadata(db, code, day)
        if previous:
            if nav is None or (previous["nav_source"] == "手动" and nav_source != "手动"):
                nav, nav_source, published = previous["nav"], previous["nav_source"], previous["published"]
            if opened is None:
                opened, status_source = previous["subscription_open"], previous["status_source"]
        db.execute("""
            INSERT INTO market_days VALUES (?,?,?,?) ON CONFLICT(fund,day) DO UPDATE
            SET nav=excluded.nav,subscription_open=excluded.subscription_open
            WHERE market_days.nav IS NOT excluded.nav
               OR market_days.subscription_open IS NOT excluded.subscription_open
        """, (code, day, opened, nav))
        updated = self.now()
        if previous and previous["updated"] and nav is not None and previous["nav"] is not None:
            if Decimal(nav) == Decimal(previous["nav"]):
                updated = previous["updated"]
        db.execute("""
            INSERT INTO quote_sources VALUES (?,?,?,?,?,?) ON CONFLICT(fund,day) DO UPDATE SET
            nav_source=excluded.nav_source,status_source=excluded.status_source,
            published=excluded.published,updated=excluded.updated
            WHERE quote_sources.nav_source IS NOT excluded.nav_source
               OR quote_sources.status_source IS NOT excluded.status_source
               OR quote_sources.published IS NOT excluded.published
               OR quote_sources.updated IS NOT excluded.updated
        """, (code, day, nav_source, status_source, published, updated))

    def manual(self, code, day, *, nav):
        if nav in ("", None):
            raise ValueError("请输入单位净值")
        today_string = today().isoformat()
        quote = self.validated(Feed("手动", [Quote(code, day_string(day), nav)]),
                               code, "0001-01-01", today_string)[day_string(day)]
        with self.store.write() as db:
            old = self.metadata(db, code, quote.day)
            self.save(db, code, quote.day, quote.nav, None, "手动", None, None)
            if quote.nav is not None:
                fills = db.execute("""
                    SELECT e.*,COALESCE(e.capped_amount,v.amount) amount,v.rate,v.discount,v.fixed_fee FROM executions e
                    JOIN plans p ON p.id=e.plan
                    JOIN plan_versions v ON v.plan=e.plan AND v.version=e.version
                    WHERE p.fund=? AND COALESCE(e.application_day,e.day)=? AND e.status='filled'
                """, (code, quote.day)).fetchall()
                for fill in fills:
                    if Decimal(fill["nav"]) == Decimal(quote.nav):
                        continue
                    fee, shares = subscription(fill["amount"], fill["rate"], fill["discount"],
                                               quote.nav, fill["fixed_fee"])
                    if not shares:
                        raise ValueError("修正后的净值使模拟成交不足 0.01 份，请先核对该笔成交")
                    db.execute("UPDATE executions SET nav=?,fee=?,shares=? WHERE plan=? AND day=?",
                               (quote.nav, str(fee), str(shares), fill["plan"], fill["day"]))
                    self.ledger.audit(db, "simulation_nav", f'{fill["plan"]}/{fill["day"]}', dict(fill),
                                      dict(nav=quote.nav, fee=str(fee), shares=str(shares)))
            self.ledger.replay(fund=code)
            db.execute("DELETE FROM quote_conflicts WHERE fund=? AND day=?", (code, quote.day))
            self.ledger.audit(db, "nav", f"{code}/{quote.day}", dict(old) if old else None,
                              dict(self.metadata(db, code, quote.day)))

    def update_all(self, sources, end=None, *, codes=None, direct_sources=None, on_fund_updated=None):
        end = end or today()
        cutoff = (end - timedelta(days=30)).isoformat()
        sources = tuple(sources)
        direct_sources = direct_sources or {}
        errors = []
        selected_codes = [row[0] for row in self.store.db.execute("SELECT code FROM funds ORDER BY position")
                          if codes is None or row[0] in codes]
        if end == today() and selected_codes and any(type(source) is Eastmoney for source in sources):
            try:
                rules = EastmoneyPurchaseList().fetch(selected_codes, end.isoformat())
                with self.store.write() as db:
                    db.executemany("""
                        DELETE FROM subscription_rules
                        WHERE fund=? AND day=? AND platform='天天基金' AND observed_only=1
                    """, ((code, end.isoformat()) for code in selected_codes))
                    for rule in rules:
                        self.save_purchase_rule(db, rule.code, rule.day, rule.platform, rule.state,
                                                rule.daily_limit, PUBLIC_PURCHASE_SOURCE, observed_only=True)
            except (OSError, ValueError, TypeError, KeyError, IndexError, DecimalException) as error:
                errors.append(f"{PUBLIC_PURCHASE_SOURCE}: {error}")
        for code in selected_codes:
            starts = self.store.db.execute("""
                SELECT MIN(day) FROM (
                    SELECT day FROM initial_holdings WHERE fund=?
                    UNION ALL SELECT day FROM transactions WHERE fund=?
                    UNION ALL SELECT date(created,'+8 hours') FROM plans WHERE fund=?
                    UNION ALL SELECT day FROM market_days WHERE fund=?
                    UNION ALL SELECT COALESCE(e.application_day,e.day)
                        FROM executions e JOIN plans p ON p.id=e.plan
                        WHERE p.fund=? AND e.status IN ('pending','waiting_nav','waiting_confirmation')
                )
            """, (code, code, code, code, code)).fetchone()
            changes = self.store.db.total_changes
            errors.extend(self.refresh(code, min(starts[0] or cutoff, cutoff), end.isoformat(), sources,
                                       direct=direct_sources.get(code, ())))
            if on_fund_updated is not None and self.store.db.total_changes != changes:
                on_fund_updated()
        return errors
