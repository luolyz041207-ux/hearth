"""Safe, repeatable checks for Hearth's existing member channels.

Never sends a room message, replays a prompt, restarts an app, or clears state.
Run once with `python recover_channels.py` or monitor with `--watch`.
"""

import argparse
import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.request
from collections import deque
from pathlib import Path
from urllib.parse import urlparse

from hearth.adapters import build
from hearth.config import load

NO_WINDOW = 0x08000000 if os.name == "nt" else 0
NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def room_busy(cfg):
    url = f"http://{cfg.host}:{cfg.port}/api/busy"
    with NO_PROXY.open(url, timeout=5) as response:
        return json.load(response)["busy"]


def tcp_open(host, port):
    try:
        with socket.create_connection((host, port), timeout=1):
            return True
    except OSError:
        return False


def dsh_check(member, idle, runner=subprocess.run):
    opt = member.options
    bridge = Path(opt["bridge"])
    port_file = bridge.parent / ".runtime" / "dsh-web-port.txt"
    paused = bridge.parent / ".runtime" / "PAUSED"
    if paused.exists():
        return {"state": "blocked", "reason": "DSH PAUSED; not cleared automatically"}
    result = runner([opt["node"], str(bridge), "probe", "--session", opt["session"]],
                    capture_output=True, encoding="utf-8", errors="replace",
                    timeout=55, creationflags=NO_WINDOW)
    match = re.search(r"^session=(\S+) port=(\d+)$", result.stdout or "", re.M)
    if result.returncode or not match or match.group(1) != opt["session"]:
        return {"state": "down", "reason": (result.stderr or result.stdout or "DSH probe failed")[-180:]}
    port = int(match.group(2))
    if not 1 <= port <= 65535:
        return {"state": "down", "reason": "DSH returned an invalid port"}
    current = port_file.read_text(encoding="ascii").strip() if port_file.exists() else ""
    if current != str(port) and idle:
        port_file.parent.mkdir(parents=True, exist_ok=True)
        temp = port_file.with_name(port_file.name + ".hearth-tmp")
        temp.write_text(str(port) + "\n", encoding="ascii")
        os.replace(temp, port_file)
        return {"state": "recovered", "action": "updated_verified_dsh_port", "port": port}
    return {"state": "ok", "port": port,
            **({"note": "stale port cache; room busy, no change"} if current != str(port) else {})}


def workbuddy_check(adapter, idle):
    result = adapter.selftest()
    if not result.get("ok"):
        return {"state": "down", "reason": str(result.get("detail") or result.get("code"))[:180]}
    state = result.get("state")
    in_progress = (result.get("has_running_background_tasks")
                   or result.get("has_active_child_agents")
                   or result.get("queued_requests"))
    if in_progress:
        return {"state": "busy", "session_state": state,
                "reason": "native background work/child agent/queue still active; no recovery attempted"}
    if state == "error" and result.get("connection_state") == "connected" and result.get("has_live_worker"):
        return {"state": "runtime-ready", "session_state": state,
                "reason": "worker connected; prior turn failed; no model turn probed"}
    if state == "error" and idle:
        workdir = getattr(adapter, "workdir", None)
        marker = workdir / "idle-recovery-marker.txt" if isinstance(workdir, Path) else None
        if marker:
            receipts = list(workdir.glob("receipt-*.json"))
            latest = max(receipts, key=lambda p: p.stat().st_mtime_ns) if receipts else None
            options = getattr(adapter, "opt", {})
            session_id = options.get("session_id", "") if isinstance(options, dict) else ""
            fingerprint = f"{session_id}:{latest.name}:{latest.stat().st_mtime_ns}" if latest else f"{session_id}:none"
            if marker.exists() and marker.read_text(encoding="utf-8") == fingerprint:
                return {"state": "degraded", "session_state": state,
                        "reason": "runtime wakeup already attempted for this failed turn; awaiting original evidence"}
        recovered = adapter._call("recover")
        if recovered.get("ok") and marker:
            marker.write_text(fingerprint, encoding="utf-8")
        return {"state": "runtime-ready" if recovered.get("ok") else "blocked",
                "session_state": state,
                "action": "woke_idle_runtime" if recovered.get("ok") else None,
                "reason": recovered.get("detail", "")[:180]}
    return {"state": "ok" if state == "idle" else "busy", "session_state": state,
            "mode": result.get("mode")}


def grok_check(member, adapter):
    state, detail = adapter.health()
    if state != "ok":
        return {"state": state, "reason": detail}
    proxy = (member.options.get("network_env") or {}).get("GROK_PROXY")
    if proxy:
        parsed = urlparse(proxy)
        if not parsed.hostname or not parsed.port or not tcp_open(parsed.hostname, parsed.port):
            return {"state": "down", "reason": "GROK_PROXY is not reachable; no process restarted"}
    return {"state": "local-ready", "note": "CLI and local proxy only; model service not probed"}


def last_room_failures(cfg):
    path = cfg.data_dir / f"{cfg.room_id}.jsonl"
    if not path.exists():
        return {}
    with path.open(encoding="utf-8", errors="replace") as history:
        lines = deque(history, maxlen=160)
    messages = []
    for line in lines:
        try:
            messages.append(json.loads(line))
        except ValueError:
            continue
    owners = [m["id"] for m in messages if m.get("from") == cfg.owner
              and m.get("kind") == "say" and isinstance(m.get("id"), int)]
    if not owners:
        return {}
    rid = owners[-1]
    failures = {}
    for message in messages:
        if message.get("reply_to") != rid:
            continue
        if message.get("seat") and message.get("state") in {"failed", "unconfirmed", "noreply"}:
            failures[message["seat"]] = message.get("code") or message["state"]
        if message.get("kind") == "say":
            failures.pop(message.get("from"), None)
    return failures


def grok_app_snapshot(base=None):
    """Read the App's own session index and last connection event; no UI control."""
    base = base or Path(os.environ.get("APPDATA", "")) / "grokapp" / "grok-app" / "data"
    settings_file, index_file = base / "settings.json", base / "sessions_index.json"
    if not settings_file.exists() or not index_file.exists():
        return {"state": "unavailable"}
    settings = json.loads(settings_file.read_text(encoding="utf-8"))
    sessions = json.loads(index_file.read_text(encoding="utf-8"))
    session_id = settings.get("lastSessionId")
    session = next((s for s in sessions if s.get("id") == session_id), None)
    result = {"state": "unknown", "indexed_agent": bool(session and session.get("agentSessionId")),
              "indexed_sessions": len(sessions)}
    logs = sorted((base / "logs").glob("app.log.*"))
    if session_id and logs:
        for line in logs[-1].read_text(encoding="utf-8", errors="replace").splitlines():
            if f"session={session_id}" not in line:
                continue
            if "session_open_fail" in line:
                result["state"] = "recorded-failure"
                result["last_event_at"] = line[:27]
            elif "session_open_ok" in line:
                result["state"] = "recorded-connected"
                result["last_event_at"] = line[:27]
    return result


def check_all(cfg=None):
    cfg = cfg or load()
    report = {"room": {}, "members": {}, "actions": []}
    try:
        report["grok_app"] = grok_app_snapshot()
    except (OSError, ValueError, TypeError) as exc:
        report["grok_app"] = {"state": "unknown", "reason": str(exc)[:120]}
    try:
        busy = room_busy(cfg)
        report["room"] = {"state": "busy" if busy else "ok"}
    except (OSError, ValueError, KeyError) as exc:
        # An unreachable server can still have work in progress. Do not
        # restart it or recycle member sessions without a reliable busy check.
        report["room"] = {"state": "unknown", "reason": str(exc)[:180]}
        busy = True
    seats = {}
    try:
        with NO_PROXY.open(f"http://{cfg.host}:{cfg.port}/api/presence", timeout=5) as response:
            seats = json.load(response).get("seats") or {}
    except (OSError, ValueError):
        pass
    try:
        failures = last_room_failures(cfg)
    except OSError:
        failures = {}
    for member in cfg.members:
        try:
            adapter = build(member, cfg, cfg.data_dir / "agents" / member.name)
            if member.adapter == "dsh_bridge":
                item = dsh_check(member, not busy)
            elif member.adapter == "workbuddy_native":
                item = workbuddy_check(adapter, not busy)
            elif member.adapter == "grok_cli":
                item = grok_check(member, adapter)
            else:
                state, detail = adapter.health()
                item = {"state": state, "reason": detail}
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            item = {"state": "down", "reason": str(exc)[:180]}
        last = (seats.get(member.name) or {}).get("detail", "")
        if "上轮未完成" in last and item["state"] == "local-ready":
            item["state"] = "degraded"
            item["reason"] = last[:180]
        if member.name in failures:
            item["last_room_failure"] = failures[member.name]
            if item["state"] in {"ok", "local-ready", "runtime-ready"}:
                item["state"] = "degraded"
        report["members"][member.name] = item
        if item.get("action"):
            report["actions"].append({"member": member.name, "action": item["action"]})
    return report


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--watch", action="store_true", help="check repeatedly without sending messages")
    parser.add_argument("--interval", type=int, default=120, help="seconds between checks (minimum 60)")
    args = parser.parse_args()
    if args.interval < 60:
        parser.error("--interval must be at least 60 seconds")
    log_path = load().data_dir / "logs" / "channel-recovery.jsonl"
    while True:
        line = json.dumps({"checked_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                           **check_all()}, ensure_ascii=False)
        print(line, flush=True)
        if args.watch:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            with log_path.open("a", encoding="utf-8") as log:
                log.write(line + "\n")
        if not args.watch:
            break
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
