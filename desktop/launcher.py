"""Hearth 桌面壳 · 接线层 v2

比 v1 多三样：
  1) 健康检查走 HTTP（不是只看端口通不通）
  2) 记住自己的窗口句柄，复用实例时优先按句柄拉前台；标题匹配降为兜底
  3) started 分支可测（dummy 后端），不用动真房间

shortcut: 句柄按进程 pid 存 %APPDATA%\\Hearth\\instance.json；pid 复用时可能误认，后续换互斥体方案
"""
from __future__ import annotations

import ctypes
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

try:
    import psutil
except ImportError:
    psutil = None

import single_instance as SI

HOST, PORT = "127.0.0.1", 7931
HEALTH = f"http://{HOST}:{PORT}/api/messages?after=0&room=family"
# 壳要在缺 APPDATA / HOME 的畸形环境里也不崩：逐级兜底到临时目录
_STATE_ROOT = os.environ.get("APPDATA") or os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
STATE = Path(_STATE_ROOT) / "Hearth" / "instance.json"


def port_open(host: str = HOST, port: int = PORT, timeout: float = 0.3) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        return s.connect_ex((host, port)) == 0


def healthy(url: str = HEALTH, timeout: float = 1.5) -> int | None:
    """返回 HTTP 状态码；连不上返回 None。"""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except Exception:
        return None


def wait_healthy(url: str = HEALTH, limit: float = 40.0) -> bool:
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        if healthy(url) == 200:
            return True
        time.sleep(0.25)
    return False


def _user32():
    return ctypes.windll.user32


def find_own_window(hints=("Hearth", "家庭工程")) -> tuple[int, str] | None:
    """按本进程 pid 找可见窗口；给了 hints 就同时要求标题命中，避免抓到同进程的别的窗。"""
    if sys.platform != "win32":
        return None
    u = _user32()
    pid = os.getpid()
    got: list[tuple[int, str]] = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def _cb(hwnd, _l):
        if not u.IsWindowVisible(hwnd):
            return True
        owner = ctypes.c_ulong()
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value != pid:
            return True
        n = u.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(n + 1)
        u.GetWindowTextW(hwnd, buf, n + 1)
        if hints and not any(h in buf.value for h in hints):
            return True
        got.append((hwnd, buf.value))
        return True

    u.EnumWindows(_cb, None)
    return got[0] if got else None


def focus_own() -> str | None:
    """pid + 标题双条件精确找；再退 pid-only；最后退标题匹配。"""
    u = _user32()
    for hints in (("Hearth", "家庭工程"), ()):
        hit = find_own_window(hints)
        if hit:
            hwnd, title = hit
            u.ShowWindow(hwnd, 9)
            u.SetForegroundWindow(hwnd)
            return title
    return focus_by_title()


def focus_by_title(hints=("Hearth", "家庭工程")) -> str | None:
    if sys.platform != "win32":
        return None
    u = _user32()
    found: list[str] = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def _cb(hwnd, _l):
        if not u.IsWindowVisible(hwnd):
            return True
        n = u.GetWindowTextLengthW(hwnd)
        if not n:
            return True
        buf = ctypes.create_unicode_buffer(n + 1)
        u.GetWindowTextW(hwnd, buf, n + 1)
        if any(h in buf.value for h in hints):
            found.append(buf.value)
            u.ShowWindow(hwnd, 9)
            u.SetForegroundWindow(hwnd)
        return True

    u.EnumWindows(_cb, None)
    return found[0] if found else None


def _process_identity(pid: int) -> tuple[float, str] | None:
    if psutil is None:
        return None
    try:
        process = psutil.Process(pid)
        return process.create_time(), os.path.normcase(os.path.abspath(process.exe()))
    except (psutil.Error, OSError, ValueError):
        return None


def save_state(pid: int, title: str | None) -> None:
    identity = _process_identity(pid)
    state = {"pid": pid, "title": title}
    if identity:
        state.update(started_at=identity[0], executable=identity[1])
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")


def load_state() -> dict:
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def stop_backend(pstate: dict | None = None) -> bool:
    """Only stop the same process we started; a saved PID may have been reused."""
    st = pstate if pstate is not None else load_state()
    pid = st.get("pid")
    if not isinstance(pid, int) or pid <= 0:
        return False
    identity = _process_identity(pid)
    if (identity is None or identity[0] != st.get("started_at")
            or identity[1] != st.get("executable")):
        return False
    if sys.platform == "win32":
        result = subprocess.run(["taskkill", "/PID", str(pid), "/F"],
                                capture_output=True, creationflags=0x08000000)
        if result.returncode:
            return False
    else:
        try:
            os.kill(pid, 15)
        except OSError:
            return False
    STATE.unlink(missing_ok=True)
    return True


def ensure(start_cmd: list[str], cwd: str | None = None, port: int = PORT) -> dict:
    """返回 {status, healthy, focused, pid}。status: reused / started / failed。"""
    url = f"http://{HOST}:{port}/api/messages?after=0&room=family"
    if port_open(HOST, port):
        code = healthy(url)
        title = focus_by_title() or load_state().get("title")
        if title and not focus_by_title((title,)):
            focus_by_title()
        return {"status": "reused", "healthy": code, "focused": title, "pid": load_state().get("pid")}
    # 后端必须脱离壳的控制台，否则壳一退出它就被带走
    # shortcut: Windows 专用标志；跨平台要另行处理
    flags = 0
    if sys.platform == "win32":
        flags = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    proc = subprocess.Popen(start_cmd, cwd=cwd, creationflags=flags,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    ok = wait_healthy(url, limit=40)
    title = focus_by_title() if ok else None
    if ok:
        save_state(proc.pid, title)
        st = load_state(); st["port"] = port
        STATE.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
    return {"status": "started" if ok else "failed", "healthy": healthy(url), "focused": title, "pid": proc.pid}


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=PORT)
    repo = Path(__file__).resolve().parents[1]
    ap.add_argument("--start", nargs="*", default=[sys.executable, str(repo / "hearth.py"), "serve"])
    ap.add_argument("--cwd", default=str(repo))
    ap.add_argument("--hold", type=float, default=0.0, help="自测用：拿住实例锁 N 秒")
    ap.add_argument("--stop", action="store_true", help="关掉自己拉起过的后端")
    a = ap.parse_args()
    if a.stop:
        print(json.dumps({"stopped": stop_backend()}, ensure_ascii=False))
        sys.exit(0)
    first, _h = SI.try_acquire()
    if not first:
        ok = SI.signal_existing()
        print(json.dumps({"status": "already-running", "signaled": ok}, ensure_ascii=False))
        sys.exit(0)
    SI.listen_show_event(focus_own)
    res = ensure(a.start, cwd=a.cwd, port=a.port)
    print(json.dumps(res, ensure_ascii=False), flush=True)
    if a.hold:
        time.sleep(a.hold)
