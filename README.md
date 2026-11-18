# 个人基金定投管理系统

在项目目录使用 PowerShell 创建并检查 Python 虚拟环境。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe --version
```

每个独立功能通过相关测试后单独提交到 Git。本地虚拟环境和数据库文件由 Git 忽略。

当前已实现 SQLite 基金档案、多平台初始持仓、定投计划版本与频率计算，以及按本地交易状态和净值确认模拟成交的业务接口。

运行测试： ` .\.venv\Scripts\python.exe -m unittest `。
