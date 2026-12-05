"""Record Grok App child exit codes without attaching to or restarting its sessions."""

import json
import os
import subprocess
import sys
import threading
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

import psutil

LOG = Path(__file__).resolve().parent / "data" / "logs" / "grok-app-exits.jsonl"
LOCK = threading.Lock()
RECENT = deque(maxlen=90)


def app_killed(pid, observed, app_log):
    try:
        with app_log.open(encoding="utf-8", errors="replace") as source:
            source.seek(max(0, app_log.stat().st_size - 16000))
            for line in source:
                if (f"pid={pid}" not in line
                        or not ("kill_process_tree: taskkill ok" in line or "child.kill ok" in line)):
                    continue
                try:
                    stamp = datetime.strptime(line[:27], "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc)
                except ValueError:
                    continue
                if abs((stamp - datetime.fromisoformat(observed)).total_seconds()) <= 2:
                    return True
    except (OSError, ValueError):
        pass
    return False


def record(event):
    event["observed_at"] = datetime.now(timezone.utc).isoformat()
    time.sleep(1)
    app_log = (Path(os.environ.get("APPDATA", "")) / "grokapp" / "grok-app" / "data"
               / "logs" / f"app.log.{datetime.now(timezone.utc):%Y-%m-%d}")
    event["app_initiated_kill"] = app_killed(event["pid"], event["observed_at"], app_log)
    with LOCK:
        event["host_samples_before_exit"] = list(RECENT)
        with LOG.open("a", encoding="utf-8") as log:
            log.write(json.dumps(event) + "\n")


def wait_for_exit(pid, created):
    try:
        process = psutil.Process(pid)
        if process.create_time() != created:
            return
        code = process.wait()
        record({"pid": pid, "started_at": created, "exit_code": code})
    except (psutil.NoSuchProcess, psutil.AccessDenied) as exc:
        record({"pid": pid, "started_at": created, "exit_unobserved": type(exc).__name__})


def watch():
    seen = set()
    psutil.cpu_percent(interval=None)
    while True:
        try:
            with LOCK:
                RECENT.append({"at": time.time(), "cpu_percent": psutil.cpu_percent(interval=None),
                               "free_memory_mb": round(psutil.virtual_memory().available / 1048576)})
            processes = list(psutil.process_iter(["pid", "ppid", "name", "create_time"]))
            apps = {p.pid for p in processes if (p.info.get("name") or "").lower() == "grok-app.exe"}
            for process in processes:
                info = process.info
                if (info.get("name") or "").lower() != "grok.exe" or info.get("ppid") not in apps:
                    continue
                key = (process.pid, info.get("create_time"))
                if key not in seen:
                    seen.add(key)
                    threading.Thread(target=wait_for_exit, args=key, daemon=True).start()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
        time.sleep(1)


def selftest():
    child_code = "import time; time.sleep(0.6); raise SystemExit(73)"
    parent_code = ("import subprocess,sys,time; p=subprocess.Popen([sys.executable,"
                   f"'-c',{child_code!r}]); print(p.pid,flush=True); time.sleep(1)")
    parent = subprocess.Popen([sys.executable, "-c", parent_code], stdout=subprocess.PIPE, text=True)
    try:
        pid = int(parent.stdout.readline())
        code = psutil.Process(pid).wait(timeout=4)
        print(json.dumps({"non_child_exit_code": code, "ok": code == 73}))
        return 0 if code == 73 else 1
    finally:
        parent.wait(timeout=5)


if __name__ == "__main__":
    sys.exit(selftest()) if "--selftest" in sys.argv else watch()
