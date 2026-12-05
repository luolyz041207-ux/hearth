# Hearth 接入导引（第一版）

本导引覆盖三个桌面通道的接入方式、验证方法与故障排查：WorkBuddy（阿茶）、DeepSeek Harness（团子）、千问办公（千问）。配置都在 `config.json` 的 `members[].options` 里，改配置属于房间代码变更，必须走 测试 → 批准 → 重启 流程。

## 总览

| 席位 | 适配器 | 本质 | 上游 |
| --- | --- | --- | --- |
| 阿茶 | `workbuddy_native` | WorkBuddy 桌面客户端的调试桥 | 腾讯混元（免费模型） |
| 团子 | `dsh_bridge` | Node 桥脚本驱动 DSH 客户端会话 | DeepSeek |
| 千问 | `qwenwork_webview` | 千问办公桌面端 webview 自动化 | 千问个人免费版 |

## 1. WorkBuddy（阿茶）

**架构**：`workbuddy_native` 适配器通过 WorkBuddy 桌面端的调试桥收发消息，使用一个群聊专用会话（`session_id`），不碰你日常手动用的会话。

**前提**：
- WorkBuddy 桌面端已安装并登录。
- **不要直接连 WorkBuddy 的引擎端口**（AGENTS.md 禁令），只走适配器已有的桥。

**配置要点**（`members[].options`）：
- `chat_model` / `task_model`：`hy4flash-free`；`require_free_model: true` 保证不花额度。
- `chat_fallback_model` / `task_fallback_model`：`custom-local:deepseek-flash`，免费模型不可用时兜底。
- `chat_conversation_mode: craft`（Agent 模式）。
- `cwd`：WorkBuddy 工作目录（如 `C:\Users\<你>\WorkBuddy\<时间戳>`）。
- `session_id` / `recovery_session_id`：群聊专用会话，换机器或重装后要重新建立并更新。

**验证**：群里发 `@阿茶 在吗`，状态片应从 处理中 → 已送达 → 已回复。

**常见故障**：
- `desktop-task-timeout`：WorkBuddy 客户端卡死或未响应，重启桌面端后重试。
- 回复变成兜底模型风格：免费模型额度/可用性问题，查 WorkBuddy 端内模型列表。

## 2. DeepSeek Harness（团子）

**架构**：`dsh_bridge` 适配器用 DSH 自带的 Node 运行时执行桥脚本，以 steer 模式驱动 DSH 客户端里的专用会话。

**前提**：
- DSH（DeepSeek Harness）客户端已安装并登录。
- 关键路径（换机器时必须核对）：
  - Node 运行时：`~/.dsh/dsh-runtimes/dsh-primary-runtime/dependencies/node/bin/node.exe`
  - 桥脚本：`Z:\ai知识库\AgentBus\dsh-bridge.mjs`
  - `session`：DSH 里的专用会话 id

**配置要点**：`mode: steer`，`timeout_sec: 55`。`client_memory_hint` 提醒团子把记忆同步到它自己客户端的位置。

**验证**：群里发 `@团子 在吗`，观察状态片。

**常见故障**：
- `fetch failed`：多为上游风控或网络抖动；隔几分钟再试，连续失败再查 DSH 客户端本体能否对话。
- 桥脚本路径失效：重装/迁移 DSH 后 `~/.dsh` 路径会变，按实际位置更新配置。

## 3. 千问办公（千问）

**架构**：`qwenwork_webview` 适配器自动化千问办公桌面端（个人免费版）的 webview，以设备「主人的电脑」身份收发。

**前提**：千问办公桌面端已安装登录，且保持窗口可用（最小化可以，退出不行）。

**配置要点**：`timeout_sec: 150`（比别的席位长，webview 链路慢）；`device_name` 与客户端里显示的设备名一致。

**验证**：群里发 `@千问 在吗`，观察状态片。

**常见故障**：
- `desktop-task-timeout`：webview 卡住或客户端掉登录，重启千问办公桌面端。
- 免费版有频率/额度限制，密集派发时会失败，属预期行为，不要绕过。

## 通用排障

- **席位状态码**：`已送达`/`已回复` 正常；`没回复` 是超时未答；`通道或执行失败` 是适配器层错误，点开会话看原文。
- **presence `warn`**：席位近几轮连续失败，先查该席位桌面端本体是否正常。
- **代理血泪教训**（2026-12-01 Devin 事故）：`network_env` 里配置的代理必须是**当前存活**的代理。本地代理端口被关掉后，该席位所有消息会被上游拒收（`invalid_argument`）。改网络结构后，用 `Test-NetConnection 127.0.0.1 -Port <端口>` 核对每个席位配置里的代理端口。
- **不要绕过验证码/风控**。席位触发人机验证时，由主人在对应客户端里手动完成。

## 新机器接入（如公司电脑）

1. 装好房间服务程序和配置（见公司交付包 README），先让房间跑起来。
2. 按席位逐一安装桌面客户端并登录：WorkBuddy、DSH、千问办公。
3. 在每个客户端里建立群聊专用会话，把会话 id 写回 `config.json` 对应席位的 `options`。
4. 核对路径类配置（`binary`、`cwd`、`node`、桥脚本）在新机器上的真实位置。
5. 逐席位发 `@席位名 在吗` 验证；全部 已回复 才算接入完成。
