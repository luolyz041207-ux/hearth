"""单实例互斥 + 第二实例唤醒第一实例（Windows 命名内核对象）。

替掉 v2 里"记 pid / 猜窗口标题"的做法：
  第一实例：CreateMutexW 拿到锁，另起一个线程等命名事件
  第二实例：CreateMutexW 返回 ERROR_ALREADY_EXISTS → SetEvent 唤醒第一实例 → 自己退出
第一实例被唤醒后把窗口拉前台。

shortcut: 只做了 Windows；非 Windows 返回 (True, None)，让调用方自己决定
"""
from __future__ import annotations

import ctypes
import sys
import threading
from ctypes import wintypes

ERROR_ALREADY_EXISTS = 183
MUTEX_NAME = "Local\\Hearth.Desktop.SingleInstance"
EVENT_NAME = "Local\\Hearth.Desktop.Show"


class _Win:
    def __init__(self):
        self.k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.k32.CreateMutexW.restype = wintypes.HANDLE
        self.k32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        self.k32.CreateEventW.restype = wintypes.HANDLE
        self.k32.CreateEventW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
        self.k32.SetEvent.argtypes = [wintypes.HANDLE]
        self.k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        self.k32.CloseHandle.argtypes = [wintypes.HANDLE]


_win = _Win() if sys.platform == "win32" else None


def try_acquire():
    """返回 (is_first, handle)。第一个实例 True；已有实例 False。"""
    if _win is None:
        return True, None
    h = _win.k32.CreateMutexW(None, False, MUTEX_NAME)
    already = ctypes.get_last_error() == ERROR_ALREADY_EXISTS
    return (not already), h


def signal_existing():
    """第二实例调用：叫第一实例把自己拉前台。"""
    if _win is None:
        return False
    h = _win.k32.CreateEventW(None, False, False, EVENT_NAME)
    ok = bool(_win.k32.SetEvent(h))
    _win.k32.CloseHandle(h)
    return ok


def listen_show_event(callback, max_wait=1_000_000):
    """第一实例调用：后台线程等事件，收到就 callback()。"""
    if _win is None:
        return None

    def _loop():
        h = _win.k32.CreateEventW(None, False, False, EVENT_NAME)
        while True:
            if _win.k32.WaitForSingleObject(h, max_wait) == 0:
                try:
                    callback()
                except Exception:
                    pass

    t = threading.Thread(target=_loop, daemon=True)
    t.start()
    return t
