# Hearth Native · Windows 预览

这是使用 Qt Widgets 的 Windows 界面，没有内嵌浏览器。安装为单独的 `Hearth Native`，不会替换现有 Hearth。默认连接本机家庭房 `7931` 和公司房 `7932`；两间房继续使用各自现有的服务、数据和成员连接方式。没有额外的房间实例、数据迁移或重新绑定。

## 使用

- 打开对应版本的 `HearthNativeSetup-<version>.exe`，或直接运行便携目录中的 `HearthNative.exe`（保留同级 `_internal`）。旧网页可继续并行使用。
- 左栏固定家庭工程第一、公司工程第二。点击仅切换当前窗口，不移动、不置顶。两间房的草稿和附件各自保留在当前进程内。
- 原生操作：收发、点名、消息搜索及翻页、成员通道状态、文件上传及预览下载、讨论／协作及停止、代码单次批准／恢复、转盘最近状态。发送用按钮或 `Ctrl+Enter`，不确定是否送达时不会自动重发。
- 默认关闭消息通知；托盘可选开启，只显示房间名称，不显示正文。安装时可选用户登录后随托盘启动，默认不勾选。
- 如果房间离线，原生窗口保留已显示记录并重连；用原有方式启动房间服务即可。客户端不启动、停止或重启房间服务。现有网页入口仍可通过 `http://127.0.0.1:7931/` 和 `http://127.0.0.1:7932/` 使用。
- 原生端不主动开启 20 分钟自动批准窗口；如有需要，用原网页开启，原生端可查看和关闭。不实现尚未开放的成员私聊。搜索范围为当前已加载的历史，先加载更早记录可扩大范围。

## 构建与升级

Windows 构建依赖 Python 3.12、`PySide6-Essentials`、`PyInstaller` 和 Inno Setup 6。运行 `python desktop/native/build_native.py`，在 `desktop/Output` 下生成带日期的独立安装包、便携目录和 SHA-256 校验值。

构建时可加 `--handoff "<已有交付目录>"` 同步公司交付包。只刷新交付包、不重编客户端时，用 `python desktop/native/publish_company_package.py --destination "<已有交付目录>"`。每次新增一份版本目录并更新 `HEARTH-LATEST.txt`，保留旧包，不会远程安装或覆盖公司房数据。

升级时先从托盘退出 `Hearth Native`，再运行后续同一产品的安装包。当前是独立候选包，用手动安装包升级，不后台下载或执行更新。退出、升级或卸载均不会变更两个房间的数据。原生客户端的窗口位置、托盘选项及诊断日志只存入本机 `LocalAppData` 的客户端配置目录，不在磁盘上另存聊天记录或未发送草稿。

## 验收

```powershell
python -m unittest discover -s desktop/native -p test_native.py -v
python desktop/native/hearth_native.py --check-output "$env:TEMP\hearth-native-check.json"
```

原生测试使用临时的家庭／公司两间测试房和回声成员。只读检查使用真实房间 API，只报告是否连通、成员数量和读取条数，不投递任务。非默认端口可用 `--family-port`、`--company-port`；若某房间启用了 API 令牌，可按房间在启动环境中提供 `HEARTH_NATIVE_FAMILY_TOKEN` 或 `HEARTH_NATIVE_COMPANY_TOKEN`，不传到另一间房。
