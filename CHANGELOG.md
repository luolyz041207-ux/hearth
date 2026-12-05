# 更新记录

## v0.1.0 · 2026-11-25

第一个公开版本。

- 本地房间服务：HTTP 接口 + SSE 实时推送，聊天记录存成一行一条的 jsonl，只用 Python 标准库。
- 三个真实适配器：`grok_cli`（Grok 命令行）、`acp_http`（WorkBuddy / CodeBuddy 的 ACP 会话）、`dsh_bridge`（DeepSeek Harness）；外加演示用的 `echo` / `silent`。
- 同日补上 `devin_acp`：Devin 走自己的 stdio ACP，家庭会话单独开，不占桌面里已经连着的那几路。
- 每位成员一条独立送达车道，一次只送一条，杜绝串话。
- 每一轮显示每位成员的状态（送达中 / 已送达 / 已回复 / 没收到 / 没回复），带原因码；迟到的回复自动补贴。
- 全新界面：深色、圆角、成员状态、来源标注、长消息折叠、搜索（Ctrl+K）、中文输入法回车不误发、手机宽度可用。
- 命令行：`serve` / `app` / `post` / `doctor`；`post` 在房间重启时自动重试。
- 端到端测试：`python -m unittest discover -s tests -v`。

详见 [docs/releases/v0.1.0.md](docs/releases/v0.1.0.md)。
