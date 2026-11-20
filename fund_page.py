from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from time import monotonic

from PySide6.QtCore import QCollator, QDate, QLocale, QSignalBlocker, Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QHBoxLayout, QLabel, QMessageBox,
                               QStackedWidget, QTabWidget, QVBoxLayout, QWidget)

from correction_form import CorrectionForm
from dashboard import Dashboard
from direct_sources import direct_source
from exchange_calendar import exchange_closed
from fund_catalog import CACHE_NAME, fetch_catalog, read_catalog
from fund_form import FundForm
from holding_form import InitialHoldingForm
from plan_form import FREQUENCIES, PlanForm
from scheduler import local_day, today
from ui_common import (ISO_DATE, Work, attempt, button, confirmed, date_editor, display_time,
                       fields, fmt, fmt_shares, iso, populate, selected, table)

STATE = {"running": "运行中", "paused": "已暂停", "ended": "已终止"}
STATUS = {"waiting_nav": "等待申购日净值", "waiting_confirmation": "等待份额确认",
          "failed": "模拟申购受限或未成交", "filled": "模拟已确认"}
KINDS = {"initial": "初始持仓", "buy": "买入", "sell": "卖出", "cash": "现金分红", "reinvest": "红利再投资"}
FUND_SORT_COLUMNS = dict(enumerate(
    ("code", "name", "value", "cost", "unrealized", "daily_profit", "unrealized_pct", "profit_day")
))
EXECUTION_HEADERS = ["计划", "版本", "计划日期", "申购日期", "确认日期", "平台",
                     "状态", "金额", "申购日净值", "费", "确认份额", "申购规则来源"]


def execution_status(row):
    if row["failed"]:
        return "已修正为未成交"
    if row["status"] == "failed" and row["actual_nav"] is not None:
        return "未成交（折算不足 0.01 份）"
    if row["status"] == "pending":
        if row["conflict"]:
            return "待核对行情来源"
        if row["channel_source"] is None and direct_source(row["fund"], row["platform"]) is not None:
            return "待获取平台申购规则"
        limit = row["channel_limit"]
        if limit is not None and Decimal(row["amount"]) > Decimal(limit):
            return f"待核实（超过平台限额 {fmt(limit)}）"
        if "limited" in (row["history_state"], row["channel_state"]) and limit is None:
            return "限大额（待核实购买平台限额）"
        if row["market_nav"] is not None:
            return "待核实申购状态"
        return "待获取当日申购状态和净值"
    return STATUS[row["status"]] + ("（已修正）" if row["overridden"] else "")


def execution_rows(db, fund=None):
    return db.execute("""
        SELECT p.fund, f.name fund_name, e.*, o.plan overridden, o.failed,
            COALESCE(o.day,e.application_day,e.day) actual_day,
            COALESCE(o.confirmed,o.day,e.confirmed,e.application_day,e.day) actual_confirmation,
            COALESCE(o.amount,v.amount) amount, COALESCE(o.platform,v.platform) platform,
            COALESCE(o.nav,e.nav) actual_nav, COALESCE(o.shares,e.shares) actual_shares,
            COALESCE(o.fee,e.fee) actual_fee, m.nav market_nav, x.day IS NOT NULL AS conflict,
            h.state history_state, r.state channel_state,
            h.source history_source, r.source channel_source,
            NULLIF(s.status_source,'手动') status_source,
            CASE WHEN r.observed_only=0 OR r.state=COALESCE(h.state,
                CASE WHEN s.status_source IS NOT '手动' THEN
                    CASE m.subscription_open WHEN 1 THEN 'open' WHEN 0 THEN 'closed' END
                END) THEN r.daily_limit END AS channel_limit,
            v.rate,v.discount,v.fixed_fee
        FROM plans p JOIN executions e ON p.id=e.plan
        JOIN funds f ON f.code=p.fund
        JOIN plan_versions v ON v.plan=e.plan AND v.version=e.version
        LEFT JOIN execution_overrides o ON o.plan=e.plan AND o.execution_day=e.day
        LEFT JOIN market_days m ON m.fund=p.fund AND m.day=COALESCE(o.day,e.application_day,e.day)
        LEFT JOIN quote_sources s ON s.fund=m.fund AND s.day=m.day
        LEFT JOIN quote_conflicts x ON x.fund=p.fund AND x.day=COALESCE(o.day,e.application_day,e.day)
        LEFT JOIN subscription_rules h ON h.fund=p.fund AND h.day=COALESCE(o.day,e.application_day,e.day)
            AND h.platform=''
        LEFT JOIN subscription_rules r ON r.fund=p.fund AND r.day=COALESCE(o.day,e.application_day,e.day)
            AND r.platform=COALESCE(o.platform,v.platform)
        WHERE (? IS NULL OR p.fund=?) ORDER BY e.day DESC,e.plan DESC
    """, (fund, fund)).fetchall()


def execution_cells(row):
    completed = row["status"] == "filled" and not row["failed"]
    purchased = row["actual_day"] != row["day"] or (row["status"] != "failed" and not row["failed"])
    nav = row["actual_nav"]
    if row["status"] in {"pending", "waiting_nav", "waiting_confirmation"}:
        nav = None if row["conflict"] else row["market_nav"] or nav
    rule_source = row["channel_source"]
    if rule_source is None and direct_source(row["fund"], row["platform"]) is None:
        rule_source = row["history_source"] or row["status_source"]
    return (
        row["plan"], row["version"], display_time(row["day"]),
        display_time(row["actual_day"]) if purchased else None,
        display_time(row["actual_confirmation"]) if completed else None,
        row["platform"], execution_status(row), fmt(row["amount"]),
        fmt(nav, 4), fmt(row["actual_fee"]), fmt_shares(row["actual_shares"]), rule_source,
    )


def toolbar(*widgets):
    layout = QHBoxLayout()
    for widget in widgets:
        layout.addWidget(widget)
    layout.addStretch()
    return layout


class FundPage(QStackedWidget):
    def __init__(self, app, lookup, on_change, on_quote_refresh, lookup_nav):
        super().__init__()
        self.detail_retry_after = {}
        self.app, self.lookup, self.on_change = app, lookup, on_change
        self.on_quote_refresh = on_quote_refresh
        self.catalog_path = None if app.path == ":memory:" else Path(app.path).parent / CACHE_NAME
        self.catalog = self.catalog_form = self.catalog_worker = None
        self.catalog_fresh = False
        listing = QWidget()
        layout = QVBoxLayout(listing)
        self.archived = QCheckBox("查看已归档")
        self.archived.toggled.connect(self.refresh)
        self.use_profit_date = QCheckBox("指定收益日期")
        self.profit_date = date_editor((date.fromisoformat(iso()) - timedelta(days=1)).isoformat())
        self.profit_date.setMaximumDate(QDate.fromString(iso(), ISO_DATE))
        self.profit_date.lineEdit().setReadOnly(True)
        self.use_profit_date.toggled.connect(self.refresh)
        self.profit_date.dateChanged.connect(self.apply_profit_date)
        self.platform_filter = QComboBox()
        self.platform_filter.currentIndexChanged.connect(self.refresh)
        self.list = table(["代码", "名称", "市值", "成本", "持仓收益", "日收益", "收益率", "收益日期"])
        self.sort_column, self.sort_descending = None, False
        self.name_collator = QCollator(QLocale("zh_CN"))
        self.name_collator.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        header = self.list.horizontalHeader()
        header.setSectionsClickable(True)
        header.sectionClicked.connect(self.sort_by_column)
        for column in FUND_SORT_COLUMNS:
            self.list.horizontalHeaderItem(column).setToolTip("点击排序，再点击切换升降序")
        self.list.cellDoubleClicked.connect(lambda *_: self.open_detail())
        self.default_order = button("恢复默认顺序", self.reset_sort)
        self.default_order.setEnabled(False)
        archive_button = button("归档／启用", self.archive)
        archive_button.setToolTip("归档会保留历史并暂停运行中的定投。启用后，定投仍需手动恢复。")
        delete_button = button("删除", self.delete)
        delete_button.setToolTip("永久移除基金档案。已有持仓、定投、交易或净值历史时，请使用归档。")
        layout.addLayout(toolbar(
            button("新增基金", self.create), button("编辑档案", self.edit),
            button("基金详情", self.open_detail), archive_button, delete_button,
            self.default_order, self.archived,
        ))
        layout.addLayout(toolbar(self.use_profit_date, self.profit_date, QLabel("平台"), self.platform_filter))
        layout.addWidget(self.list)
        self.addWidget(listing)
        self.detail = FundDetail(app, self.changed, on_quote_refresh, lookup_nav)
        self.detail.back.clicked.connect(lambda: self.setCurrentIndex(0))
        self.addWidget(self.detail)

    def apply_profit_date(self):
        if self.use_profit_date.isChecked():
            self.refresh()
        else:
            self.use_profit_date.setChecked(True)

    def refresh(self):
        old = selected(self.list)
        funds = self.app.store.funds(self.archived.isChecked())
        previous_platform = self.platform_filter.currentData()
        with QSignalBlocker(self.platform_filter):
            self.platform_filter.clear()
            self.platform_filter.addItem("全部平台", None)
            for name, in self.app.store.db.execute("SELECT name FROM platforms ORDER BY name"):
                self.platform_filter.addItem(name, name)
            self.platform_filter.setCurrentIndex(max(0, self.platform_filter.findData(previous_platform)))
        platform = self.platform_filter.currentData()
        day = iso()
        self.profit_date.setMaximumDate(QDate.fromString(day, ISO_DATE))
        selected_day = self.profit_date.date().toString(ISO_DATE) if self.use_profit_date.isChecked() else None
        records = []
        for row in funds:
            filters = dict(fund=row["code"], platform=platform)
            metric = self.app.history.at(day, **filters)
            if platform is not None and not metric.shares:
                continue
            latest_profit = None
            for entry in self.app.history.nav_profits(selected_day or day, **filters):
                if selected_day is None or entry.day == selected_day:
                    latest_profit = entry
            records.append((row, metric, latest_profit))
        if self.sort_column == 1:
            records.sort(key=lambda pair: self.name_collator.sortKey(pair[0]["name"]),
                         reverse=self.sort_descending)
        elif self.sort_column is not None:
            field = FUND_SORT_COLUMNS[self.sort_column]
            available, missing = [], []
            for record in records:
                row, metric, latest = record
                if field == "code":
                    value = row["code"]
                elif field == "daily_profit":
                    value = getattr(latest, "profit", None)
                elif field == "profit_day":
                    value = selected_day or getattr(latest, "day", None)
                else:
                    value = getattr(metric, field)
                if value is None:
                    missing.append(record)
                else:
                    available.append((value, record))
            available.sort(key=lambda item: item[0], reverse=self.sort_descending)
            records = [record for _, record in available] + missing
        keys = [row["code"] for row, _, _ in records]
        populate(self.list, [(row["code"], row["name"], fmt(metric.value), fmt(metric.cost),
                              fmt(metric.unrealized), fmt(latest.profit if latest else None),
                              fmt(metric.unrealized_pct) + ("%" if metric.unrealized_pct is not None else ""),
                              display_time(selected_day or (latest.day if latest else None)))
                             for row, metric, latest in records], keys)
        if old in keys:
            self.list.selectRow(keys.index(old))
        if self.currentIndex() == 1:
            self.detail.refresh()

    def sort_by_column(self, column):
        if column in FUND_SORT_COLUMNS:
            self.sort_descending = not self.sort_descending if self.sort_column == column else column not in (0, 1)
            self.sort_column = column
            self.refresh()
        self.update_sort_controls()

    def reset_sort(self):
        self.sort_column = None
        self.update_sort_controls()
        self.refresh()

    def update_sort_controls(self):
        sorting = self.sort_column is not None
        header = self.list.horizontalHeader()
        header.setSortIndicatorShown(sorting)
        if sorting:
            order = Qt.SortOrder.DescendingOrder if self.sort_descending else Qt.SortOrder.AscendingOrder
            header.setSortIndicator(self.sort_column, order)
        self.default_order.setEnabled(sorting)

    def changed(self):
        self.on_change()

    def create(self):
        if not self.catalog_fresh:
            cached, self.catalog_fresh = read_catalog(self.catalog_path)
            if self.catalog is None or cached.entries:
                self.catalog = cached
        available = self.app.settings().get("primary", "1") == "1"
        status = "输入代码、名称或拼音，点击建议或按 ↓、Enter 选中。"
        if available and not self.catalog_fresh:
            status = "正在加载基金目录。可以先输入搜索或手动填写。"
        elif not self.catalog.entries:
            status = "本地没有基金目录。可手动输入代码、名称和类型。"
        dialog = FundForm(self, self.catalog, status, self.fund_exists)
        self.catalog_form = dialog
        if available and not self.catalog_fresh and self.catalog_worker is None:
            self.catalog_worker = Work(self, lambda: fetch_catalog(self.catalog_path))
            self.catalog_worker.outcome.connect(self.catalog_loaded, Qt.ConnectionType.QueuedConnection)
            self.catalog_worker.finished.connect(self.catalog_finished)
            self.catalog_worker.start()
        try:
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return
            form = dialog.values()
        finally:
            self.catalog_form = None
            dialog.deleteLater()
        if form["name"]:
            self.create_with_holdings(form)
        else:
            self.lookup(form["code"], lambda name, kind: self.finish_lookup(form, name, kind))

    def fund_exists(self, code):
        return self.app.store.db.execute("SELECT 1 FROM funds WHERE code=?", (code,)).fetchone() is not None

    def catalog_loaded(self, catalog, error):
        if not error:
            self.catalog, self.catalog_fresh = catalog, True
            status = "输入代码、名称或拼音，点击建议或按 ↓、Enter 选中。"
        elif self.catalog.entries:
            status = "目录更新失败，当前使用本地基金目录。"
        else:
            status = "基金目录暂不可用，仍可手动填写。"
        if self.catalog_form is not None:
            self.catalog_form.update_catalog(self.catalog, status)

    def catalog_finished(self):
        worker, self.catalog_worker = self.catalog_worker, None
        worker.deleteLater()

    def finish_lookup(self, form, name, kind):
        entry = fields(self, "确认基金档案", [("name", "基金名称", name), ("kind", "基金类型", form["kind"] or kind)])
        if entry:
            self.create_with_holdings(dict(form, **entry))

    def create_with_holdings(self, form):
        db = self.app.store.db
        platforms = [row["name"] for row in db.execute("SELECT name FROM platforms ORDER BY name")]
        dialog = InitialHoldingForm(
            self, f'{form["code"]} · {form["name"]}', platforms,
            lambda holdings: self.app.store.save_fund(**form, holdings=holdings),
            allow_skip=True,
        )
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.on_quote_refresh(form["code"])
        dialog.deleteLater()

    def edit(self):
        code = selected(self.list)
        if not code:
            return
        db = self.app.store.db
        row = db.execute("SELECT * FROM funds WHERE code=?", (code,)).fetchone()
        holdings = {item["platform"]: item for item in db.execute("""
            SELECT * FROM initial_holdings WHERE fund=? ORDER BY platform
        """, (code,))}
        details = [("name", "基金名称", row["name"]), ("kind", "基金类型", row["kind"])]
        if holdings:
            choices = {"只编辑基本信息": None}
            choices.update({f"编辑 {platform} 的初始持仓": platform for platform in holdings})
            details.append(("platform", "初始持仓", choices))
        entry = fields(self, f"编辑基金 {code}", details)
        if not entry:
            return
        platform = entry.pop("platform", None)
        if platform is None:
            attempt(self, lambda: self.app.store.save_fund(code, **entry, edit=True), self.changed)
            return
        self.detail.edit_initial_holding(code, holdings[platform], parent=self, **entry)

    def open_detail(self):
        code = selected(self.list)
        if code:
            self.show_detail(code, self.detail.overview)

    def show_detail(self, code, page):
        self.detail.code = code
        self.detail.tabs.setCurrentWidget(page)
        self.setCurrentIndex(1)
        attempt(self, self.detail.refresh)
        if self.app.settings().get("auto_refresh", "1") == "1":
            attempt(self, lambda: self.refresh_missing_navs(code))

    def refresh_missing_navs(self, code):
        now = monotonic()
        if now < self.detail_retry_after.get(code, 0):
            return
        db = self.app.store.db
        start = db.execute("SELECT MIN(day) FROM initial_holdings WHERE fund=?", (code,)).fetchone()[0]
        if start is None:
            return
        last = today()
        available = {row[0] for row in db.execute("""
            SELECT day FROM market_days WHERE fund=? AND day BETWEEN ? AND ? AND nav IS NOT NULL
        """, (code, start, last.isoformat()))}
        current = date.fromisoformat(start)
        while current <= last:
            if not exchange_closed(current) and current.isoformat() not in available:
                self.detail_retry_after[code] = now + 30 * 60
                self.on_quote_refresh(code)
                return
            current += timedelta(days=1)

    def archive(self):
        code = selected(self.list)
        if code:
            attempt(self, lambda: self.app.store.archive(code, not self.archived.isChecked()), self.changed)

    def delete(self):
        code = selected(self.list)
        if code and confirmed(self, "删除基金", f"确定删除 {code}？有历史记录的基金可归档。"):
            attempt(self, lambda: self.app.store.delete(code), self.changed)


class FundDetail(QWidget):
    def __init__(self, app, changed, on_quote_refresh, lookup_nav):
        super().__init__()
        self.app, self.changed, self.on_quote_refresh = app, changed, on_quote_refresh
        self.lookup_nav = lookup_nav
        self.db, self.code = app.store.db, None
        layout = QVBoxLayout(self)
        self.back, self.title = button("返回基金列表", lambda: None), QLabel()
        self.title.setObjectName("heading")
        layout.addLayout(toolbar(self.back, self.title))
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs)
        self.overview = Dashboard(app, detail=True)
        self.tabs.addTab(self.overview, "整体持仓与图表")
        self.positions = table(["平台", "来源", "申请日期", "确认日期", "剩余份额", "剩余成本"])
        self.edit_initial_button = button("编辑初始持仓", self.edit_selected_initial)
        self.edit_initial_button.setEnabled(False)
        self.positions.itemSelectionChanged.connect(
            lambda: self.edit_initial_button.setEnabled(selected(self.positions) is not None))
        self.positions.cellDoubleClicked.connect(lambda *_: self.edit_selected_initial())
        self.tab("平台持仓批次", self.positions, button("添加平台初始持仓", self.initial), self.edit_initial_button)
        self.plans = table(["编号", "状态", "平台", "金额", "频率", "原费率", "折扣", "固定费", "生效日期", "确认周期"])
        self.preview = QLabel()
        self.preview.setWordWrap(True)
        self.execution_summary = QLabel()
        self.execution_summary.setWordWrap(True)
        self.plan_tab = self.tab("定投计划", self.plans, button("新建／编辑计划", self.plan),
                        button("暂停", lambda: self.state("paused")), button("恢复", lambda: self.state("running")),
                        button("终止", lambda: self.state("ended")),
                        button("查看模拟定投记录", lambda: self.tabs.setCurrentWidget(self.execution_tab)))
        self.plan_tab.layout().addWidget(self.execution_summary)
        self.plan_tab.layout().addWidget(self.preview)
        self.executions = table(EXECUTION_HEADERS)
        self.execution_tab = self.tab("模拟定投记录", self.executions, button("修正所选模拟成交", self.correct))
        self.transactions = table(["来源", "平台", "类型", "申请日期", "确认日期", "金额", "净值", "份额", "费用"])
        self.tab("交易与分红", self.transactions, *[button(KINDS[kind], lambda _, k=kind: self.trade(k))
                                             for kind in ("buy", "sell", "cash", "reinvest")],
                 button("设置赎回费率", self.redemption), button("查看赎回明细", self.sale_details))
        self.dividends = table(["流水", "平台", "方式", "权益登记日", "除息日", "确认日",
                                "分红金额", "到账／再投资", "净值", "新增份额"])
        self.tab("分红明细", self.dividends)
        self.quotes = table(["日期", "单位净值", "申购状态", "公开平台状态及限额", "净值来源", "状态来源", "公布时间", "最后更新", "状态"])
        self.tab("历史净值", self.quotes, button("修正净值", self.quote),
                 button("交易日规则", self.calendar))

    def tab(self, label, grid, *actions):
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.addLayout(toolbar(*actions))
        layout.addWidget(grid)
        self.tabs.addTab(widget, label)
        return widget

    def refresh(self):
        fund = self.db.execute("SELECT * FROM funds WHERE code=?", (self.code,)).fetchone()
        if fund is None:
            self.parentWidget().setCurrentIndex(0)
            return
        self.title.setText(f'{self.code} · {fund["name"]}  {fund["kind"]}')
        self.overview.refresh(self.code)
        accounts, self.sales = self.app.ledger.replay(fund=self.code, through=iso())
        selected_platform = selected(self.positions)
        lots = [(platform, lot) for (_, platform), account in accounts.items() for lot in account.lots]
        keys = [platform if lot.source == "initial" else None for platform, lot in lots]
        populate(self.positions, [(platform, "初始持仓" if lot.source == "initial" else lot.source,
                                   display_time(lot.day), display_time(lot.confirmed),
                                   fmt_shares(lot.shares), fmt(lot.cost)) for platform, lot in lots], keys)
        if selected_platform is not None and selected_platform in keys:
            self.positions.selectRow(keys.index(selected_platform))
        plans = self.db.execute("""
            SELECT p.state,p.created,v.* FROM plans p JOIN plan_versions v ON v.plan=p.id
            WHERE p.fund=? AND v.version=(SELECT MAX(version) FROM plan_versions WHERE plan=p.id)
            ORDER BY p.id DESC
        """, (self.code,)).fetchall()
        populate(self.plans, [(row["plan"], STATE[row["state"]], row["platform"], row["amount"],
                              next(label for label, key in FREQUENCIES.items() if key == row["frequency"]),
                              row["rate"] + "%", row["discount"] + " 折", row["fixed_fee"],
                              display_time(local_day(row["created"]).isoformat()), f'T+{row["confirmation_days"]}')
                             for row in plans], [row["plan"] for row in plans])
        active = next((row for row in plans if row["state"] == "running"), None)
        upcoming = []
        if active and not fund["archived"]:
            start = today() + timedelta(days=1)
            upcoming = [display_time(day.isoformat()) + ("（休市）" if self.app.is_closed(self.code, day) else "")
                        for day, _ in self.app.scheduler.dates(
                            active["plan"], start, start + timedelta(days=100))][:5]
        self.preview.setText("未来计划日期 " + ("、".join(upcoming) if upcoming else "—"))
        records = execution_rows(self.db, self.code)
        day = iso()
        recent = next((row for row in records if row["day"] == day), None)
        state = execution_status(recent) if recent else "今日未安排定投"
        self.execution_summary.setText(f"{display_time(day)} · {state}")
        self.execution_summary.setVisible(bool(plans))
        self.execution_rows = {f'{row["plan"]}/{row["day"]}': row for row in records}
        populate(self.executions, [execution_cells(row) for row in records], list(self.execution_rows))
        events = self.app.ledger.events(fund=self.code)
        populate(self.transactions, [(row["source"], row["platform"], KINDS[row["kind"]],
                                      display_time(row["day"]), display_time(row["confirmed"]),
                                      fmt(row["amount"]), fmt(row["nav"], 4),
                                      fmt_shares(sum(part["shares"] for part in self.sales[row["ordinal"]])
                                          if row["kind"] == "sell" and row["ordinal"] in self.sales else row["shares"]),
                                      fmt(sum(part["fee"] for part in self.sales[row["ordinal"]])
                                          if row["kind"] == "sell" and self.sales.get(row["ordinal"]) else row["fee"]))
                                     for row in reversed(events)],
                 [row["ordinal"] if row["kind"] == "sell" else None for row in reversed(events)])
        dividends = self.db.execute("""
            SELECT * FROM transactions WHERE fund=? AND kind IN ('cash','reinvest') ORDER BY confirmed DESC,id DESC
        """, (self.code,)).fetchall()
        populate(self.dividends, [(row["id"], row["platform"], KINDS[row["kind"]], display_time(row["record_day"]),
                                 display_time(row["ex_day"]), display_time(row["confirmed"]),
                                 fmt(row["declared"] or row["amount"]),
                                 fmt(row["amount"]), fmt(row["nav"], 4), fmt_shares(row["shares"])) for row in dividends])
        purchase_rules = {}
        for rule in self.db.execute("""
            SELECT * FROM subscription_rules WHERE fund=? AND (platform!='' OR state='limited')
            ORDER BY platform
        """, (self.code,)):
            state = {"open": "开放", "closed": "暂停", "limited": "限大额"}[rule["state"]]
            scope = rule["platform"] or "历史行情"
            if rule["daily_limit"] is not None:
                state += f' · 单日限额 {fmt(rule["daily_limit"])}'
            elif rule["state"] == "limited":
                state += " · 金额待核实"
            if rule["observed_only"]:
                scope += "（查询）"
            source = f' · {rule["source"]}' if rule["platform"] else ""
            purchase_rules.setdefault(rule["day"], []).append(f"{scope} {state}{source}")
        quotes = self.db.execute("""
            SELECT days.day, m.nav,s.nav_source,s.published,s.updated,c.detail,
                CASE WHEN s.status_source IS NOT '手动' THEN m.subscription_open END subscription_open,
                NULLIF(s.status_source,'手动') status_source
            FROM (SELECT day FROM market_days WHERE fund=? UNION SELECT day FROM quote_conflicts WHERE fund=?
                  UNION SELECT day FROM subscription_rules WHERE fund=?) days
            LEFT JOIN market_days m ON m.fund=? AND m.day=days.day
            LEFT JOIN quote_sources s ON s.fund=? AND s.day=days.day
            LEFT JOIN quote_conflicts c ON c.fund=? AND c.day=days.day ORDER BY days.day DESC
        """, (self.code,) * 6).fetchall()
        populate(self.quotes, [(display_time(row["day"]), row["nav"], {None: "未知", 0: "关闭", 1: "可申购"}[row["subscription_open"]],
                               "；".join(purchase_rules.get(row["day"], ())) or None, row["nav_source"], row["status_source"], display_time(row["published"]),
                               display_time(row["updated"]),
                               "来源冲突" if row["detail"] else "") for row in quotes],
                 [row["day"] for row in quotes])

    def initial(self):
        row = self.db.execute("SELECT name, kind FROM funds WHERE code=?", (self.code,)).fetchone()
        platforms = [item["name"] for item in self.db.execute("""
            SELECT name FROM platforms
            WHERE name NOT IN (SELECT platform FROM initial_holdings WHERE fund=?)
            ORDER BY name
        """, (self.code,))]
        dialog = InitialHoldingForm(
            self, f'{self.code} · {row["name"]}', platforms,
            lambda holdings: self.app.store.save_fund(
                self.code, row["name"], row["kind"], holdings, edit=True),
        )
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.changed()
        dialog.deleteLater()

    def edit_selected_initial(self):
        platform = selected(self.positions)
        if platform is None:
            return
        holding = self.db.execute("""
            SELECT h.*,f.name,f.kind FROM initial_holdings h JOIN funds f ON f.code=h.fund
            WHERE h.fund=? AND h.platform=?
        """, (self.code, platform)).fetchone()
        if holding is not None:
            self.edit_initial_holding(self.code, holding, name=holding["name"], kind=holding["kind"])

    def edit_initial_holding(self, code, holding, *, name, kind, parent=None):
        dialog = InitialHoldingForm(
            parent if parent is not None else self, f"{code} · {name}", [holding["platform"]],
            lambda rows: self.app.ledger.correct_initial(code, name, kind, rows[0]),
            existing=holding,
        )
        if dialog.exec() == QDialog.DialogCode.Accepted:
            if dialog.day.date().toString(ISO_DATE) != holding["day"]:
                if self.code == code:
                    self.overview.period.setCurrentIndex(self.overview.period.findData(0))
                self.on_quote_refresh(code)
            else:
                self.changed()
        dialog.deleteLater()

    def plan(self):
        previous = self.db.execute("""
            SELECT p.state,p.created,v.* FROM plans p JOIN plan_versions v ON v.plan=p.id
            WHERE p.fund=? ORDER BY (p.state!='ended') DESC,p.id DESC,v.version DESC LIMIT 1
        """, (self.code,)).fetchone()
        values = dict(previous) if previous else {}
        plan_id = values.get("plan") if values.get("state") != "ended" else None
        dialog = PlanForm(
            self, "修改定投计划" if plan_id else "创建定投计划", values,
            lambda entry: self.app.plans.save(self.code, plan=plan_id, **entry),
            start_day=local_day(values["created"]).isoformat() if plan_id else None, fund_code=self.code,
        )
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.on_quote_refresh(self.code)
        dialog.deleteLater()

    def state(self, state):
        plan = selected(self.plans)
        if plan is None:
            QMessageBox.information(self, "定投计划", "请先选中计划")
            return
        if state == "ended" and not confirmed(self, "结束定投计划", "确认永久终止所选计划？"):
            return
        attempt(self, lambda: self.app.plans.change_state(plan, state), self.changed)

    def correct(self):
        self.correct_record(self.execution_rows.get(selected(self.executions)), self)

    def correct_record(self, row, parent):
        if row is None or row["status"] != "filled":
            QMessageBox.information(parent, "模拟成交修正", "请选择一条已模拟成交的记录")
            return
        code = row["fund"]

        def local_nav(day):
            result = self.db.execute("""
                SELECT m.nav FROM market_days m
                WHERE m.fund=? AND m.day=? AND NOT EXISTS (
                    SELECT 1 FROM quote_conflicts c WHERE c.fund=m.fund AND c.day=m.day
                )
            """, (code, day)).fetchone()
            return result["nav"] if result else None

        dialog = CorrectionForm(
            parent, row, local_nav,
            lambda day, callback: self.lookup_nav(code, day, callback, platform=row["platform"]),
            lambda entry: self.app.ledger.correct_execution(row["plan"], row["day"], **entry),
        )
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.changed()
        dialog.deleteLater()

    def trade(self, kind):
        specs = [("platform", "平台", ""), ("day", "申请／分红日期", iso()),
                 ("confirmed", "确认日期", iso())]
        if kind in ("cash", "reinvest"):
            specs += [("record_day", "权益登记日", iso()), ("ex_day", "除息日", iso()),
                      ("declared", "本笔分红金额（选填）", "")]
        if kind != "sell":
            specs.append(("amount", "到账／再投资金额" if kind in ("cash", "reinvest") else "投入金额（含费）", ""))
        if kind != "cash":
            specs += [("nav", "确认单位净值", ""), ("shares", "确认份额" if kind == "sell" else "确认份额（选填）", "")]
        if kind in ("sell", "buy"):
            specs.append(("fee", "实际费用（赎回可留空按规则计算）" if kind == "sell" else "申购费", ""))
        entry = fields(self, f"录入{KINDS[kind]}", specs)
        if entry:
            attempt(self, lambda: self.app.ledger.record(
                self.code, entry.pop("platform"), kind, **entry), self.changed)

    def redemption(self):
        current = self.db.execute("SELECT * FROM fee_schedules WHERE fund=? ORDER BY id DESC LIMIT 1",
                                  (self.code,)).fetchone()
        import json
        tiers = "，".join(f"{day}:{rate}" for day, rate in json.loads(current["tiers"])) if current else ""
        options = {"赎回申请日": "request", "赎回确认日": "confirmation"}
        if current and current["basis"] == "confirmation":
            options = dict(reversed(list(options.items())))
        entry = fields(self, "赎回费率阶梯", [("tiers", "起始持有天数:费率%，逗号分隔", tiers),
                       ("basis", "持有期限截止日", options)])
        if entry:
            attempt(self, lambda: self.app.ledger.redemption_rules(
                self.code, [part.split(":") for part in entry["tiers"].replace("，", ",").split(",")],
                entry["basis"]), self.changed)

    def sale_details(self):
        sale = selected(self.transactions)
        if sale in self.sales:
            text = "\n".join(f'{display_time(part["day"])} · {fmt_shares(part["shares"])} 份 · {part["days"]} 天 · '
                             f'{fmt(part["rate"])}% · 费 {fmt(part["fee"])} · '
                             f'到账 {fmt(part["proceeds"])} · 收益 {fmt(part["realized"])}'
                             for part in self.sales[sale])
            QMessageBox.information(self, "FIFO 赎回批次", text)

    def calendar(self):
        key = f"sse_calendar:{self.code}"
        choices = {"按基金数据源或手工状态": "0", "按上交所休市规则补足休市日期": "1"}
        if self.app.settings().get(key) == "1":
            choices = dict(reversed(list(choices.items())))
        entry = fields(self, "交易日规则", [
            ("calendar", "仅为明确遵循上交所日历的基金启用", choices),
        ])
        if entry:
            attempt(self, lambda: self.app.set_settings({key: entry["calendar"]}), self.changed)

    def quote(self):
        day = selected(self.quotes) or iso()
        row = self.app.market.metadata(self.db, self.code, day)
        entry = fields(self, "修正净值", [("day", "交易日期", day),
                       ("nav", "单位净值", row["nav"] if row else "")])
        if entry:
            attempt(self, lambda: self.app.market.manual(self.code, **entry), self.changed)
