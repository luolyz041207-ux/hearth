# Hearth 桌面壳 · 接线层（团子交付）

给做壳/打包的人用。这里只负责"把房间跑起来并把窗口摆到人眼前"，不含界面、不含打包。

## 三个文件

| 文件 | 干什么 |
|---|---|
| `launcher.py` | 接线主入口：探端口 / 复用实例 / 拉后端 / 拉前台 / 停止 |
| `single_instance.py` | Windows 命名互斥体 + 命名事件，保证只跑一份 |
| `test_*.py` `dummy.py` | 自检，`python -m unittest discover -p "test_*.py"` |

## 壳里怎么调

```python
import launcher as L

first, _ = SI.try_acquire()          # 已有实例？
if not first:
    SI.signal_existing()             # 唤醒它拉前台
    sys.exit(0)

SI.listen_show_event(L.focus_own)    # 后台线程等"被唤醒"
res = L.ensure([python, "hearth.py", "serve"], cwd=r"Z:\Hearth")
# res = {"status": "reused|started|failed", "healthy": 200, "focused": 标题, "pid": pid}

# 关窗/退出时
L.stop_backend()
```

## 四条保证（都有用例）

1. 端口上已经有服务 → `reused`，不另起第二个进程
2. 端口空着 → 自拉后端，等到 `/api/messages` 真回 200 才返回
3. 第二个实例 → `already-running` + 唤醒第一个，自己退出
4. `stop_backend()` 之后端口必须释放（DETACHED 进程也能杀干净）

## 已知限制（写明，别踩）

- 只做了 Windows；`Local\` 前缀的命名对象跨用户不互斥
- 拉前台是 pid + 标题双条件；主人把页面标题改成不含 Hearth 的词会退化成 pid-only
- `stop_backend` 用 `taskkill /F` 硬杀；后端若正在写 `family.jsonl` 可能留半行
- 数据目录、`HEARTH_CONFIG`、首启迁移不在这里，见阿茶的`桌面软件化-数据迁移与打包规格-v1.md`
