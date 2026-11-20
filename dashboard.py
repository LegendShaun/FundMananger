from calendar import monthrange
from datetime import date

from PySide6.QtCore import QDate, QPointF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QComboBox, QGridLayout,
                               QLabel, QTabWidget, QVBoxLayout, QWidget)

from scheduler import today
from ui_common import ISO_DATE, attempt, button, date_editor, display_time, fmt, populate, table

COLORS = ("#54dfc0", "#78a6ff", "#f6bb79", "#be9fff", "#ed95ac")
DAILY_PROFIT_HINT = "按相邻有效净值日期计算，计入期间买入、赎回和分红。"


class Trend(QWidget):
    def __init__(self):
        super().__init__()
        self.setMinimumHeight(230)
        self.days, self.positions, self.lines = [], [], []

    def display(self, rows, lines):
        self.days = [row.day for row in rows]
        dates = [date.fromisoformat(day).toordinal() for day in self.days]
        span = dates[-1] - dates[0] if dates else 0
        self.positions = [(day - dates[0]) / span if span else 0.5 for day in dates]
        self.lines = [(label, [getattr(row, field) for row in rows]) for label, field in lines]
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor("#18232d"))
        values = [float(value) for _, line in self.lines for value in line if value is not None]
        if not values:
            painter.setPen(QColor("#b8c9d7"))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "此日期范围暂无可绘制数据")
            return
        low, high = min(values + [0]), max(values + [0])
        height, width = self.height() - 72, self.width() - 105
        if high == low:
            high = low + 1
        for index in range(5):
            y = 28 + index * height / 4
            painter.setPen(QColor("#2e4050"))
            painter.drawLine(QPointF(84, y), QPointF(84 + width, y))
            painter.setPen(QColor("#b8c9d7"))
            painter.drawText(QPointF(9, y + 4), f"{high - index * (high - low) / 4:,.2f}")
        for color, (label, line) in zip(COLORS, self.lines):
            path, previous = QPainterPath(), False
            painter.setPen(QPen(QColor(color), 2))
            for index, value in enumerate(line):
                if value is None:
                    previous = False
                    continue
                x = 84 + self.positions[index] * width
                y = 28 + height * (high - float(value)) / (high - low)
                if previous:
                    path.lineTo(x, y)
                else:
                    path.moveTo(x, y)
                    painter.drawEllipse(QPointF(x, y), 3, 3)
                previous = True
            painter.drawPath(path)
            start = 85 + self.lines.index((label, line)) * 117
            painter.drawText(QPointF(start, self.height() - 9), label)
        painter.setPen(QColor("#b8c9d7"))
        baseline = self.height() - 25
        if len(self.days) == 1:
            label = display_time(self.days[0])
            center = 84 + width / 2
            painter.drawText(QPointF(center - painter.fontMetrics().horizontalAdvance(label) / 2, baseline), label)
        else:
            painter.drawText(QPointF(84, baseline), display_time(self.days[0]))
            label = display_time(self.days[-1])
            painter.drawText(QPointF(84 + width - painter.fontMetrics().horizontalAdvance(label), baseline), label)


def months_ago(current, months):
    index = current.year * 12 + current.month - 1 - months
    year, month = divmod(index, 12)
    return date(year, month + 1, min(current.day, monthrange(year, month + 1)[1]))


class Dashboard(QWidget):
    def __init__(self, app, detail=False):
        super().__init__()
        self.app, self.detail = app, detail
        self.fund, self.platform, self.period = QComboBox(), QComboBox(), QComboBox()
        for label, value in (("近一个月", 1), ("近三个月", 3), ("近半年", 6), ("近一年", 12),
                             ("全部历史", 0), ("自定义", -1)):
            self.period.addItem(label, value)
        self.start = date_editor(months_ago(today(), 1).isoformat())
        self.end = date_editor()
        self.metrics = {}
        layout = QVBoxLayout(self)
        controls = QGridLayout()
        for i, (label, widget) in enumerate((("基金", self.fund), ("平台", self.platform),
                                             ("区间", self.period), ("起始", self.start), ("截止", self.end))):
            controls.addWidget(QLabel(label), 0, i)
            controls.addWidget(widget, 1, i)
        controls.addWidget(button("查询", lambda: attempt(self, self.render)), 1, 5)
        layout.addLayout(controls)
        self.line_mode = QComboBox()
        self.line_mode.addItem("持仓市值与累计投入", "assets")
        if detail:
            self.line_mode.addItem("持仓成本与持仓收益", "profit")
            self.line_mode.addItem("净值与平均成本", "price")
        self.line_mode.currentIndexChanged.connect(lambda: attempt(self, self.render))
        summary = QGridLayout()
        metric_rows = (
            (("value", "持仓市值"), ("cost", "持仓成本"), ("unrealized", "持仓收益"),
             ("unrealized_pct", "持仓收益率"), ("cumulative", "累计投资收益"), ("cumulative_pct", "累计收益率")),
            (("shares", "持有份额"), ("daily_profit", "日收益"), ("average", "平均成本"),
             ("nav", "单位净值"), ("realized", "已实现卖出收益")),
        )
        for row, metrics in enumerate(metric_rows):
            for column, (key, label) in enumerate(metrics):
                caption = QLabel(label)
                value = QLabel("—")
                value.setObjectName("metric")
                if key == "daily_profit":
                    self.daily_profit_caption = caption
                    value.setToolTip(DAILY_PROFIT_HINT)
                summary.addWidget(caption, row * 2, column)
                summary.addWidget(value, row * 2 + 1, column)
                self.metrics[key] = value
        layout.addLayout(summary)
        self.change = QLabel()
        self.change.setWordWrap(True)
        layout.addWidget(self.change)
        self.views = QTabWidget()
        trend_page = QWidget()
        trend_layout = QVBoxLayout(trend_page)
        self.chart = Trend()
        trend_layout.addWidget(self.line_mode)
        trend_layout.addWidget(self.chart, 1)
        self.views.addTab(trend_page, "持仓曲线")

        details_page = QWidget()
        details_layout = QVBoxLayout(details_page)
        self.daily_table = table(["日期", "当日收益（元）", "累计收益（元）", "当日投入（元）", "持仓市值（元）"])
        self.daily_table.horizontalHeaderItem(1).setToolTip(DAILY_PROFIT_HINT)
        self.daily_empty = QLabel("所选区间暂无每日收益记录。")
        details_layout.addWidget(self.daily_empty)
        details_layout.addWidget(self.daily_table, 1)
        self.views.addTab(details_page, "每日收益明细")
        layout.addWidget(self.views, 1)
        foot = QLabel("累计收益率分母为累计外部买入投入减累计卖出净入账，分母非正时显示 —。历史估值使用截至当日最近一次有效净值。")
        foot.setWordWrap(True)
        layout.addWidget(foot)
        self.period.currentIndexChanged.connect(self.set_dates)
        self.set_dates()

    def set_dates(self):
        use_custom = self.period.currentData() == -1
        self.start.setEnabled(use_custom)
        self.end.setEnabled(use_custom)

    def refresh(self, code=None):
        for combo, query, empty in (
                (self.fund, "SELECT code,name FROM funds ORDER BY position", "全部基金"),
                (self.platform, "SELECT name,name FROM platforms ORDER BY name", "全部平台")):
            old = code if combo is self.fund and code else combo.currentData()
            combo.clear()
            combo.addItem(empty, None)
            for key, name in self.app.store.db.execute(query):
                combo.addItem(f"{key} · {name}" if combo is self.fund else name, key)
            combo.setCurrentIndex(max(0, combo.findData(old)))
        self.fund.setEnabled(not self.detail)
        self.render()

    def render(self):
        period = self.period.currentData()
        last = today()
        if period == -1:
            start, end = (item.date().toString(ISO_DATE) for item in (self.start, self.end))
            if end > last.isoformat():
                raise ValueError("结束日期不能晚于今天")
        else:
            end = last.isoformat()
            start = months_ago(last, period).isoformat() if period else self.app.history.earliest(end)
            self.start.setDate(QDate.fromString(start, ISO_DATE))
            self.end.setDate(QDate.fromString(end, ISO_DATE))
        filters = dict(fund=self.fund.currentData(), platform=self.platform.currentData())
        timeline = list(self.app.history.timeline(start, end, **filters))
        row, changes = timeline[-1]
        fund, platform = filters["fund"], filters["platform"]
        first_holdings = {}
        for event in self.app.ledger.events(fund=fund, platform=platform, through=end):
            first_holdings.setdefault(event["fund"], event["confirmed"])
        codes = {fund} if fund else first_holdings.keys()
        by_day = {day: [] for day in first_holdings.values()}
        latest = []
        for code in codes:
            entries = [entry for entry in self.app.history.nav_profits(end, fund=code, platform=platform)
                       if date.fromisoformat(entry.day).weekday() < 5]
            if entries:
                latest.append(entries[-1])
            for entry in entries:
                if entry.profit is not None:
                    by_day.setdefault(entry.day, []).append(entry.profit)
        daily_profit = None
        caption = "日收益"
        if fund and latest:
            daily_profit = latest[0].profit
            caption = f"{caption}（{display_time(latest[0].day)}）"
        elif not fund:
            profit_day = end if period == -1 else max(
                (day for day, profits in by_day.items() if any(profit is not None for profit in profits)),
                default=None,
            )
            values = [profit for profit in by_day.get(profit_day, ()) if profit is not None]
            daily_profit = sum(values) if values else None
            if profit_day:
                caption = f"日收益（{display_time(profit_day)}）"
                pending = len(codes) - len(values)
                if pending:
                    caption += f" · {pending} 只基金待更新"
        self.daily_profit_caption.setText(caption)
        for key, metric in self.metrics.items():
            value = daily_profit if key == "daily_profit" else getattr(row, key)
            if key in {"shares", "average"} and filters["fund"] is None:
                value = None
            metric.setText(fmt(value, 4 if key in {"nav", "average"} else 2)
                           + ("%" if value is not None and key.endswith("_pct") else ""))
        nav_hint = ""
        if row.value is None:
            nav_hint = " · 有持仓缺少净值，暂无法估值。可在数据管理刷新"
        elif filters["fund"] is not None and row.nav is None:
            nav_hint = " · 暂无净值，可在数据管理刷新"
        if fund and latest:
            entry = latest[0]
            nav_hint += (f" · 日收益采用净值日期 {display_time(entry.nav_day)}"
                         f" · 上一有效净值 {fmt(entry.previous_nav, 4)}"
                         f" · 日收益率 {fmt(entry.return_pct)}"
                         + ("%" if entry.return_pct is not None else "")
                         + (f" · 最近数据更新时间 {display_time(entry.updated)}" if entry.updated else ""))
        self.change.setText(f"{display_time(end)}  净值变化 {fmt(changes['nav'], 4)} · 持仓收益变化 {fmt(changes['unrealized'])} · "
                            f"新增投入 {fmt(changes['invested'])}"
                            + (f" · 最近净值 {display_time(row.nav_day)}" if row.nav_day else "")
                            + ("（该日尚无新净值）" if row.nav_day and row.nav_day < end else "")
                            + nav_hint)
        lines = {
            "assets": [("持仓市值", "value"), ("累计投入", "invested")],
            "profit": [("持仓成本", "cost"), ("持仓收益", "unrealized")],
            "price": [("单位净值", "nav"), ("平均成本", "average")],
        }
        mode = self.line_mode.currentData()
        samples = [sample for sample, _ in timeline
                   if (sample.nav_day == sample.day if mode == "price" else sample.holding_observed)]
        self.chart.display(samples, lines[mode])
        daily_rows = []
        holding_start = first_holdings.get(fund)
        for sample, delta in reversed(timeline):
            if date.fromisoformat(sample.day).weekday() >= 5:
                continue
            if sample.day not in by_day and not (holding_start and sample.day >= holding_start):
                continue
            values = by_day.get(sample.day, ())
            profit = fmt(sum(values)) if values else "—"
            daily_rows.append((display_time(sample.day), profit, fmt(sample.cumulative),
                               fmt(delta["invested"]), fmt(sample.value)))
        populate(self.daily_table, daily_rows)
        self.daily_empty.setVisible(not daily_rows)
