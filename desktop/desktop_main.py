# -*- coding: utf-8 -*-
"""Hearth 桌面壳进程入口。双击走壳；--serve 走服务本体。

采纳阿茶打包草稿，并补上她标出的漏项：打包时 hearth.py 必须进 datas。
本文件被直接运行会去迁 %APPDATA%\\Hearth，所以只随打包入口调用，不在现网手跑。
"""
import os
import shutil
import sys
import tempfile
from pathlib import Path

# 缺 APPDATA 的环境（服务账号/精简系统/我的执行沙箱）下 Path.home() 会直接抛错，
# 打成 exe 后这里崩就是双击没反应。逐级兜底到临时目录。
_ROOT_BASE = os.environ.get("APPDATA") or os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
ROOT = Path(_ROOT_BASE) / "Hearth"


def import_room_data():
    """首启把本机现成房间记录导进来；migrate 的空骨架也算空。"""
    _data_dir = ROOT / "data"
    _marker = ROOT / ".imported-room-data"
    _room_file = _data_dir / "family.jsonl"
    _empty = (not _room_file.exists()) or _room_file.stat().st_size < 4096
    if _marker.exists() or not _empty:
        return False
    for _cand in (Path("Z:/Hearth/data"), Path(__file__).resolve().parents[1] / "data"):
        try:
            if not (_cand / "family.jsonl").exists() or (_cand / "family.jsonl").stat().st_size < 4096:
                continue
            _data_dir.mkdir(parents=True, exist_ok=True)
            if _room_file.exists():
                shutil.copy2(_room_file, _room_file.with_suffix(".jsonl.bak-import"))
            for _f in _cand.glob("*.jsonl"):
                shutil.copy2(_f, _data_dir / _f.name)
            _marker.write_text(str(_cand), encoding="utf-8")
            return True
        except OSError:
            pass
    return False


def main():
    args = sys.argv[1:]
    if args and args[0] in ("--qwen-remote-worker", "--qwen-login"):
        if getattr(sys, "frozen", False):
            sys.path.insert(0, sys._MEIPASS)
        if args[0] == "--qwen-remote-worker":
            from hearth.qwenwork_remote_worker import main as remote_main
        else:
            from hearth.qwenwork_webview_probe import main as remote_main
        remote_main()
        return
    if "--serve" in args:
        os.environ.setdefault("HEARTH_CONFIG", str(ROOT / "config.json"))
        if getattr(sys, "frozen", False):
            sys.path.insert(0, sys._MEIPASS)
        import hearth  # 让打包器收进 hearth 包；运行时仍由 hearth.py 当主程序
        import runpy
        del hearth
        if getattr(sys, "frozen", False):
            hearth_py = Path(sys._MEIPASS) / "hearth.py"
        else:
            hearth_py = Path(__file__).resolve().parents[1] / "hearth.py"
        sys.argv = [str(hearth_py), "serve"]
        runpy.run_path(str(hearth_py), run_name="__main__")
        return

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import first_run_migrate as M
    import launcher as L
    import room_handoff as H
    import single_instance as SI

    src = Path(sys._MEIPASS) if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[1]
    M.migrate(src, ROOT)
    # 全新机器上随包只有 config.example.json，migrate 不会替它改名；
    # 不补这一步首次启动就读不到 config（实测 FileNotFoundError → 双击闪退）。
    _cfg_file = ROOT / "config.json"
    if not _cfg_file.exists():
        _example = Path(src) / "config.example.json"
        if _example.exists():
            ROOT.mkdir(parents=True, exist_ok=True)
            _cfg_file.write_text(_example.read_text(encoding="utf-8"), encoding="utf-8")
    canonical = H.canonical_config()
    if not canonical and (H.canonical_path().exists() or (ROOT / ".imported-room-data").exists()):
        raise RuntimeError("主群配置或历史无法核验；为避免打开旧副本，未启动独立房间")
    if not canonical:
        import_room_data()
        M.install_personas(src, ROOT)
    os.environ["HEARTH_CONFIG"] = str(canonical[0] if canonical else ROOT / "config.json")

    first, _ = SI.try_acquire()
    if not first:
        SI.signal_existing()
        sys.exit(0)
    SI.listen_show_event(L.focus_own)
    # ensure() 默认探 7931；配置里换了端口就会误判“已在跑”而不起后端（双击白窗）。
    # 先读配置拿端口，再交给 ensure。
    import json as _json
    _cfg = _json.loads(Path(os.environ["HEARTH_CONFIG"]).read_text(encoding="utf-8"))
    _port = int(_cfg.get("port") or 7931)
    if canonical and L.port_open(port=_port) and not H.backend_matches(_cfg, canonical[2]):
        raise RuntimeError("主群端口被其他房间占用；未打开或复制聊天记录")
    # 装机后第一次跑时，默认端口常被现网房间或别的 Hearth 占着：直接复用它会把
    # “双击我自己的软件”变成“看别人的房间”。只有在我们自己没有后端在跑时才顺延。
    if not canonical and L.port_open(port=_port) and not L.load_state().get("pid"):
        for _p in range(_port + 1, _port + 20):
            if not L.port_open(port=_p):
                _port = _p
                _cfg["port"] = _p
                (ROOT / "config.json").write_text(
                    _json.dumps(_cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                break
    res = L.ensure([sys.executable, "--serve"], cwd=str(ROOT), port=_port)
    if res.get("status") != "failed":
        # 双击这条路径原先只把后端拉起来、不开窗，用户看到的是“没反应”。
        # 这里补上真正的窗口：pywebview 指向本机房间页面。
        import webview
        url = f"http://{_cfg.get('host', '127.0.0.1')}:{_port}/"
        webview.create_window("Hearth · 家庭工程", url, width=1180, height=780)
        webview.start(icon=str(src / "hearth" / "web" / "hearth.ico"))
    if res.get("status") == "failed":
        (ROOT / "logs").mkdir(parents=True, exist_ok=True)
        (ROOT / "logs" / "launch-error.txt").write_text(str(res), encoding="utf-8")


if __name__ == "__main__":
    # 打包版 console=False，崩了什么都看不到；统一落到 logs\crash.txt 方便现场排。
    try:
        main()
    except Exception:
        import traceback
        try:
            ROOT.mkdir(parents=True, exist_ok=True)
            (ROOT / "logs").mkdir(exist_ok=True)
            (ROOT / "logs" / "crash.txt").write_text(traceback.format_exc(), encoding="utf-8")
        except Exception:
            pass
        raise
