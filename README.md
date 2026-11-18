# 个人基金定投管理系统

Windows 桌面应用，支持基金多平台持仓、模拟定投、赎回与分红、收益分析和本地备份。

## 启动

运行打包生成的 `dist/FundManager.exe`，或在项目根目录通过 Python 启动。主函数是 `main.py` 中的 `main()`。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py
```

数据库默认保存在 `%LOCALAPPDATA%\FundManager\funds.sqlite3`。在“系统设置”点击“更改数据库位置”，可使用文件选择器为现有数据库选择新保存位置。程序会复制现有数据、切换到新文件，并在下次启动时继续使用该位置。原数据库保留，目标位置需要使用新文件名。运行 `main.py --database 路径` 可临时指定本次启动的数据库。默认自动备份目录在数据库旁的 `backups` 文件夹。在“系统设置”点击“选择备份目录”，使用文件夹选择器更改备份位置。保留份数和联网刷新可在设置中调整。

## 使用

- **首页**按基金、平台和日期筛选持仓与收益，支持总市值、累计投入和每日变化。持仓曲线只绘制有持仓流水或实际净值更新的日期，净值曲线只绘制实际公布或录入的净值。累计收益率采用“累计外部买入投入减卖出净入账”作为分母。
- **基金管理**建立和排序基金档案。新增基金时可用代码前缀、名称或拼音搜索，选中建议会填入代码、名称和类型。新增基金保存后会单独刷新该基金的净值，包括定时刷新关闭时。基金目录加载后会保存在数据库旁，离线仍可使用，目录不可用时可手动填写。新增基金时可为一个平台填写初始持仓表单，或仅保存档案。持有份额、持仓成本和持仓单价可填写任意两项，表单会实时推算剩下的一项。其他平台可在基金详情的“平台持仓批次”中逐个添加。“编辑档案”可选择平台修正初始份额、成本和起始日期，系统会保留修正记录并重新计算持仓和历史收益。基金列表显示持仓收益额和收益率，点击名称、市值、收益额或收益率列标题可排序，再点同一列切换顺序。用“恢复手动顺序”返回自定义排列，基金类型在基金详情查看。有业务历史的基金可归档。归档会暂停运行中的计划，重新启用基金后可手动恢复。
- **基金详情**查看总体收益曲线、平台持仓批次、定投历史版本、模拟执行、交易、分红和历史净值。支持外扣法申购费或指定固定费用，以及按持有天数配置 FIFO 赎回费。模拟成交及修正保留来源和记录。
- **数据管理**手动更新数据、生成历史快照、查看冲突和修正记录，以及导出或恢复 Excel、SQLite 备份。恢复前会另存当前 SQLite 数据库副本。Excel 的 `holding_lots` 为从原始流水推导的查询结果。
- **系统设置**可设置启动和每 30 分钟自动刷新、备用数据源和每日 SQLite 自动备份。关闭程序期间保留任务状态，重新启动时按计划历史补查。

## 数据源

默认使用天天基金历史净值和净值走势两个入口。走势接口提供单位净值补充，申购状态以带日期的状态数据为准。由于两个入口同属天天基金，可在系统设置中改用独立 JSON 备用数据源。基金档案查询失败时可手动填写。

备用服务以 GET 接收 `code`、`start`、`end`，日期使用 `YYYY-MM-DD`，返回示例：

```json
{
  "code": "000001",
  "name": "华夏成长混合",
  "kind": "混合型",
  "quotes": [
    {"day": "2026-11-14", "trading": false},
    {"day": "2026-11-17", "nav": "0.9510", "trading": true, "open": true}
  ]
}
```

可选的 `published` 字段使用带时区的 ISO 8601 时间。`trading=false` 可明确标记周末、节假日或特殊休市；`open=false` 可标记暂停申购。数据源只提供净值、没有该日记录或状态不明确时，任务保持待检查。在基金详情的“历史净值”页可手动补录或修正净值与申购状态。程序处理的是模拟成交和手工录入的实际流水。明确遵循上交所日历的基金可在“历史净值 → 交易日规则”开启周末与 2026 年节假日休市判断。开放日仍需要基金的实际申购状态。其他年份的节假日由带日期的数据源或手工记录提供。休市日期依据[上交所公告](https://www.sse.com.cn/disclosure/announcement/general/c/c_20251222_10802507.shtml)。

## 数据库

- `funds`、`platforms`、`initial_holdings` 保存基金档案、平台及初始批次。
- `plans`、`plan_versions`、`plan_events`、`executions` 保存定投计划、版本、状态事件和模拟执行结果。
- `transactions`、`fee_schedules`、`execution_overrides` 保存实际流水、历史费率和模拟成交修正。批次可按流水回放。
- `market_days`、`quote_sources`、`quote_conflicts`、`corrections`、`daily_snapshots` 保存行情、来源、冲突、审计及可重建快照。

## 测试与打包

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
.\.venv\Scripts\python.exe -m unittest
$env:QT_QPA_PLATFORM = 'offscreen'
.\.venv\Scripts\python.exe main.py --smoke-test
Remove-Item Env:QT_QPA_PLATFORM
.\build.ps1 -Verify
```

每个独立功能通过相关测试后单独提交到 Git。虚拟环境、本地数据库和打包输出由 Git 忽略。
