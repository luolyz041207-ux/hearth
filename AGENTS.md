# Hearth 项目规则（AI 成员开工前必读）

- **房间代码**（`hearth/`、`hearth.py`、`Hearth.pyw`、`config*.json`、`tests/`、`docs/`、`README*`、`AGENTS.md`）只有主人选定的主控成员可以直接改。其他成员要改，先在群里提申请，**主人批准**后才能动手。
- 主控不在时由主人指定的维护成员接手。改完必须依次：
  1. `python -m unittest discover -s tests -q` 全部通过；
  2. `python hearth.py approve --by <成员名> --note "改了什么"`；
  3. `python hearth.py restart`（等房间空闲再重启，不打断正在进行的回复）。
- 未经批准的改动会被房间检测出来并在群里提示，主人可以一键批准或恢复。
- 家庭工程项目范围见 `config.json` 的 `project_dirs`；成员在这些目录里有最高权限。公司项目不在范围内。
- 每位成员的记忆目录：`data/agents/<成员>/memory/`（本人可写，其他人可读）。开工前先读自己的记忆目录和群档案；主人确认的事实（`owner_facts`）优先级最高。
- 不要直接连 WorkBuddy 的引擎端口；不要替其他成员发言。
