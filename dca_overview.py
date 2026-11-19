from datetime import timedelta

from PySide6.QtWidgets import QLabel, QTabWidget, QVBoxLayout, QWidget

from fund_page import EXECUTION_HEADERS, STATE, execution_cells, execution_rows, execution_status, toolbar
from plan_form import FREQUENCIES, WEEKDAYS
from scheduler import today
from ui_common import button, display_time, fmt, populate, selected, table


class DcaOverview(QTabWidget):
    def __init__(self, app, open_fund, correct):
        super().__init__()
        self.app, self.open_fund, self.correct = app, open_fund, correct

        self.plans = table(["计划", "基金代码", "基金名称", "平台", "状态", "频率", "每期投入",
                            "确认周期", "今日任务", "下次计划日期"])
        self.plans.cellDoubleClicked.connect(lambda *_: self.open_selected_plan())
        self.empty_plans = self.add_page("定投计划", self.plans, button("打开所选基金的计划", self.open_selected_plan))
        self.executions = table(["基金代码", "基金名称", *EXECUTION_HEADERS])
        self.empty_executions = self.add_page("模拟定投记录", self.executions, button("修正所选模拟成交", self.correct_selected))
        self.plans_by_id, self.executions_by_key = {}, {}

    def add_page(self, title, grid, action):
        page = QWidget()
        layout = QVBoxLayout(page)
        empty = QLabel(f"暂无{title}")
        layout.addLayout(toolbar(action))
        layout.addWidget(empty)
        layout.addWidget(grid)
        self.addTab(page, title)
        return empty

    def refresh(self):
        plan_selection, execution_selection = selected(self.plans), selected(self.executions)
        db = self.app.store.db
        plans = db.execute("""
            SELECT p.id,p.fund,p.state,f.name,f.archived,v.*
            FROM plans p JOIN funds f ON f.code=p.fund
            JOIN plan_versions v ON v.plan=p.id AND v.version=(
                SELECT MAX(version) FROM plan_versions WHERE plan=p.id
            )
            ORDER BY p.id DESC
        """).fetchall()
        runs = execution_rows(db)
        today_date = today()
        today_text = today_date.isoformat()
        todays_runs = {r["plan"]: execution_status(r) for r in runs if r["day"] == today_text}
        plan_cells = []
        for plan in plans:
            status = STATE[plan["state"]]
            if plan["archived"]:
                status = "基金已归档 · " + status
            upcoming = None
            if plan["state"] == "running" and not plan["archived"]:
                future = today_date + timedelta(days=1)
                upcoming = next(self.app.scheduler.dates(plan["id"], future, future + timedelta(days=100)), None)
            frequency = self.frequency_label(plan)
            plan_cells.append((plan["id"], plan["fund"], plan["name"], plan["platform"], status,
                               frequency, fmt(plan["amount"]), f'T+{plan["confirmation_days"]}',
                               todays_runs.get(plan["id"]), display_time(upcoming[0].isoformat()) if upcoming else None))
        self.plans_by_id = {plan["id"]: plan for plan in plans}
        self.executions_by_key = {f'{row["plan"]}/{row["day"]}': row for row in runs}
        self.update_table(self.plans, plan_cells, list(self.plans_by_id), plan_selection)
        self.update_table(self.executions, [(row["fund"], row["fund_name"], *execution_cells(row))
                                           for row in runs], list(self.executions_by_key), execution_selection)
        self.empty_plans.setVisible(not plans)
        self.empty_executions.setVisible(not runs)

    @staticmethod
    def update_table(grid, rows, keys, selection):
        populate(grid, rows, keys)
        if selection in keys:
            grid.selectRow(keys.index(selection))

    @staticmethod
    def frequency_label(plan):
        if plan["frequency"] == "weekly":
            return "每" + WEEKDAYS[plan["day"] - 1]
        if plan["frequency"] == "monthly":
            return f'每月 {plan["day"]} 日'
        return next(label for label, key in FREQUENCIES.items() if key == plan["frequency"])

    def open_selected_plan(self):
        plan = self.plans_by_id.get(selected(self.plans))
        if plan is not None:
            self.open_fund(plan["fund"])

    def correct_selected(self):
        self.correct(self.executions_by_key.get(selected(self.executions)), self)

