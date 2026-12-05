#!/usr/bin/env python3
"""Hearth 命令行。

  python hearth.py serve                      起房间服务（前台）
  python hearth.py app                        服务没在跑就在后台起，再打开聊天窗口
  python hearth.py post --from 团子 --reply-to 42 --text "……"   成员自己回话
  python hearth.py upload --from 团子 --category memory --file 记忆.md   上传家庭群文件
  python hearth.py approve --by 小满 --note "改了什么"            批准当前房间代码（仅主人/选定的主控/小满）
  python hearth.py restart                    等房间空闲后重启（不打断正在进行的回复）
  python hearth.py memory-daily               立即让各位整理今天的工程记忆
  python hearth.py doctor                     检查配置和每位成员的通道
"""

import argparse
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from hearth import __version__
from hearth import config as configmod

HERE = Path(__file__).resolve().parent
NOPROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
DETACHED_PROCESS = 0x00000008 if os.name == "nt" else 0


def base_url(cfg):
    return f"http://{cfg.host}:{cfg.port}"


def alive(cfg):
    try:
        with NOPROXY.open(base_url(cfg) + "/api/health", timeout=1.5) as r:
            return json.loads(r.read()).get("ok") is True
    except Exception:
        return False


def _serve_command(config_path):
    """Build the spawn command for the background service. In frozen (PyInstaller)
    mode sys.executable IS the room executable; otherwise fall back to pythonw +
    the script. The parent's --config is forwarded so custom deployments restart
    onto the same configuration instead of the default one."""
    if getattr(sys, "frozen", False):
        cmd = [sys.executable]
    else:
        pythonw = Path(sys.executable).with_name("pythonw.exe")
        cmd = [str(pythonw if pythonw.exists() else sys.executable), str(HERE / "hearth.py")]
    if config_path:
        cmd += ["--config", str(config_path)]
    cmd.append("serve")
    return cmd


def cmd_serve(args, cfg):
    from hearth.server import serve
    serve(cfg)


def cmd_app(args, cfg):
    if not alive(cfg):
        flags = 0x08000000 | 0x00000008 if os.name == "nt" else 0  # 无窗口、脱离当前控制台
        cwd = str(Path(sys.executable).resolve().parent) if getattr(sys, "frozen", False) else str(HERE)
        subprocess.Popen(_serve_command(getattr(args, "config", None)), cwd=cwd, creationflags=flags,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
        for _ in range(60):
            if alive(cfg):
                break
            time.sleep(0.25)
        else:
            raise SystemExit("房间服务没能起来，看 data/logs/hearth.log")
    url = base_url(cfg) + ("/rooms.html" if getattr(cfg, "room_links", None) else "/")
    edge = shutil.which("msedge") or r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
    if os.path.exists(edge):
        # 单独的浏览器配置目录：不加载主人日常浏览器里的扩展，也不影响它
        subprocess.Popen([edge, f"--app={url}", f"--user-data-dir={cfg.data_dir / 'browser'}", "--window-size=1180,780"])
    else:
        import webbrowser
        webbrowser.open(url)


def cmd_post(args, cfg):
    text = Path(args.file).read_text(encoding="utf-8") if args.file else args.text
    if not text:
        raise SystemExit("要给 --text 或 --file")
    body = {"from": args.sender, "kind": args.kind, "text": text}
    if args.reply_to is not None:
        body["reply_to"] = args.reply_to
    if args.dsh_request is not None:
        body["dsh_request"] = args.dsh_request
    headers = {"Content-Type": "application/json; charset=utf-8"}
    if cfg.post_token:
        headers["X-Hearth-Token"] = cfg.post_token
    req = urllib.request.Request(base_url(cfg) + "/api/post", data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                                 headers=headers, method="POST")
    for attempt in range(6):  # 房间重启的那几秒里别直接失败
        try:
            with NOPROXY.open(req, timeout=10) as r:
                print(r.read().decode("utf-8"))
                return
        except urllib.error.HTTPError as exc:
            raise SystemExit(f"房间拒收（HTTP {exc.code}）：{exc.read().decode('utf-8', 'replace')}")
        except OSError as exc:
            if attempt == 5:
                raise SystemExit(f"连不上房间 {base_url(cfg)}：{exc}")
            time.sleep(2)


def cmd_upload(args, cfg):
    path = Path(args.file)
    body = {"from": args.sender, "name": args.name or path.name, "category": args.category,
            "summary": args.summary or "", "scope": "family", "family_only": True, "redacted": True,
            "content_base64": base64.b64encode(path.read_bytes()).decode("ascii")}
    if args.reply_to is not None:
        body["reply_to"] = args.reply_to
    if args.replaces:
        body["replaces"] = args.replaces
    headers = {"Content-Type": "application/json; charset=utf-8"}
    if cfg.post_token:
        headers["X-Hearth-Token"] = cfg.post_token
    req = urllib.request.Request(base_url(cfg) + "/api/files", data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                                 headers=headers, method="POST")
    try:
        with NOPROXY.open(req, timeout=30) as r:
            print(r.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise SystemExit(f"群文件拒收（HTTP {exc.code}）：{exc.read().decode('utf-8', 'replace')}")


def api(cfg, path, body=None, timeout=10):
    req = urllib.request.Request(base_url(cfg) + path, method="POST" if body is not None else "GET",
                                 data=json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None,
                                 headers={"Content-Type": "application/json; charset=utf-8",
                                          **({"X-Hearth-Token": cfg.post_token} if cfg.post_token else {})})
    try:
        with NOPROXY.open(req, timeout=timeout) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as exc:
        raise SystemExit(f"房间拒绝（HTTP {exc.code}）：{exc.read().decode('utf-8', 'replace')}")


def cmd_file_manage(args, cfg):
    print(json.dumps(api(cfg, "/api/files/manage",
                         {"from": args.sender, "file_id": args.file_id, "action": args.cmd}),
                     ensure_ascii=False))


def cmd_approve(args, cfg):
    if args.by not in (*cfg.code_editors, cfg.owner):
        raise SystemExit(f"只有 {cfg.owner}、{'、'.join(cfg.code_editors)} 可以批准房间代码；其他人请在群里申请")
    if args.only:
        from hearth.guard import CodeGuard
        changed = CodeGuard(HERE, cfg.data_dir).approve(args.by, args.note or "", only=args.only)
        print(json.dumps({"ok": True, "changed": changed}, ensure_ascii=False))
        return
    if alive(cfg):
        print(json.dumps(api(cfg, "/api/code/approve", {"by": args.by, "note": args.note or ""}), ensure_ascii=False))
    else:
        from hearth.guard import CodeGuard
        print(json.dumps({"ok": True, "changed": CodeGuard(HERE, cfg.data_dir).approve(args.by, args.note or "")}, ensure_ascii=False))


def cmd_code_status(args, cfg):
    if alive(cfg):
        print(json.dumps(api(cfg, "/api/code"), ensure_ascii=False, indent=2))
    else:
        from hearth.guard import CodeGuard
        print(json.dumps({"diff": CodeGuard(HERE, cfg.data_dir).diff()}, ensure_ascii=False, indent=2))


def cmd_memory_daily(args, cfg):
    print(json.dumps(api(cfg, "/api/memory/daily", {}), ensure_ascii=False))


def _pid_running(pid):
    if not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == "nt":
        try:
            out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                                 capture_output=True, text=True, errors="replace", timeout=5,
                                 creationflags=CREATE_NO_WINDOW).stdout
        except (OSError, subprocess.TimeoutExpired):
            return False
        return re.search(rf'^"[^"]+","{pid}"', out, re.M) is not None
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _acquire_restart_lock(cfg, wait):
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    path = cfg.data_dir / "restart.lock"
    for _ in range(3):
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = {}
            try:
                pid = int(data.get("pid") or 0)
                created = float(data.get("created_at") or 0)
            except (TypeError, ValueError):
                pid, created = 0, 0
            if _pid_running(pid) and time.time() - created < wait + 30:
                return None
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            except OSError:
                return None
            continue
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump({"pid": os.getpid(), "created_at": time.time(), "wait": wait}, stream)
        return path
    return None


def _kill_service(pid):
    cmd = ["taskkill", "/PID", str(pid), "/F"] if os.name == "nt" else ["kill", str(pid)]
    kwargs = {"creationflags": CREATE_NO_WINDOW} if os.name == "nt" else {}
    subprocess.run(cmd, capture_output=True, timeout=15, **kwargs)


def _stop_running_services(cfg, rounds=8):
    killed, attempts = [], {}
    for _ in range(rounds):
        if not alive(cfg):
            return killed, True
        try:
            pid = int(api(cfg, "/api/health", timeout=2).get("pid") or 0)
        except (OSError, SystemExit, KeyError, TypeError, ValueError):
            time.sleep(0.3)
            continue
        if not pid:
            return killed, False
        attempts[pid] = attempts.get(pid, 0) + 1
        if attempts[pid] > 2:
            return killed, False
        if pid not in killed:
            killed.append(pid)
        try:
            _kill_service(pid)
        except (OSError, subprocess.TimeoutExpired):
            pass
        time.sleep(0.5)
    return killed, not alive(cfg)


def cmd_restart(args, cfg):
    lock = _acquire_restart_lock(cfg, args.wait)
    if lock is None:
        print(json.dumps({"ok": True, "skipped": "restart-already-running"}, ensure_ascii=False))
        return
    try:
        deadline = time.time() + args.wait
        while alive(cfg):
            busy = api(cfg, "/api/busy")
            if not busy["busy"] and not busy.get("open_rounds") and not busy.get("active_collaborations"):
                break
            if time.time() > deadline:
                raise SystemExit(f"房间仍有投递或未结束轮次（inflight={busy['inflight']}，"
                                 f"open_rounds={busy.get('open_rounds')}），没有重启")
            time.sleep(2)
        _, stopped = _stop_running_services(cfg)
        if not stopped:
            raise SystemExit("现有房间服务没有全部停下；没有启动新服务，避免多实例并存")
        flags = CREATE_NO_WINDOW | DETACHED_PROCESS if os.name == "nt" else 0
        cwd = str(Path(sys.executable).resolve().parent) if getattr(sys, "frozen", False) else str(HERE)
        subprocess.Popen(_serve_command(getattr(args, "config", None)), cwd=cwd,
                         creationflags=flags, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
        for _ in range(80):
            if alive(cfg):
                print(json.dumps(api(cfg, "/api/health"), ensure_ascii=False))
                return
            time.sleep(0.25)
        raise SystemExit("房间没能重新起来，看 data/logs/hearth.log")
    finally:
        try:
            lock.unlink()
        except FileNotFoundError:
            pass


def cmd_doctor(args, cfg):
    from hearth.adapters import build
    print(f"Hearth {__version__} · 配置 OK · 房间「{cfg.room_title}」· {base_url(cfg)} · 服务{'在跑' if alive(cfg) else '没在跑'}")
    for m in cfg.members:
        adapter = build(m, cfg, cfg.data_dir / "agents" / m.name)
        try:
            state, detail = adapter.health()
        except Exception as exc:
            state, detail = "down", str(exc)
        mark = {"ok": "✓", "warn": "!", "down": "✗"}.get(state, "?")
        print(f"  {mark} {m.name:<6} {adapter.label:<12} {detail}")


def cmd_recover(args, cfg):
    from hearth.adapters import build
    member = next((m for m in cfg.members if m.name == args.member), None)
    if not member or member.adapter != "workbuddy_native":
        raise SystemExit("目标不是已启用原生桥的 WorkBuddy 成员")
    adapter = build(member, cfg, cfg.data_dir / "agents" / member.name)
    if args.session and not re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", args.session):
        raise SystemExit("--session 必须是 WorkBuddy 会话编号（UUID）")
    result = adapter._call("recover", **({"session_id": args.session} if args.session else {}))
    print(json.dumps(result, ensure_ascii=False))
    if not result["ok"]:
        raise SystemExit(1)


def main():
    for stream in (sys.stdout, sys.stderr):  # Windows 控制台默认 GBK，打不出 ✓ 这类字符
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(prog="hearth", description="Hearth（家里的聊天室）")
    parser.add_argument("--config", help="配置文件，默认是仓库根目录的 config.json")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve", help="起房间服务（前台运行）")
    sub.add_parser("app", help="起服务（如需要）并打开聊天窗口")
    sub.add_parser("doctor", help="检查配置和每位成员的通道")
    recovery = sub.add_parser("recover", help="仅恢复配置指定的空闲 WorkBuddy 会话；不重启客户端、不重发任务")
    recovery.add_argument("--member", required=True)
    recovery.add_argument("--session", help="要恢复的 WorkBuddy 会话编号；默认是配置里的 recovery_session_id")
    up = sub.add_parser("upload", help="以成员身份上传家庭群文件（仅家庭资料、已脱敏）")
    up.add_argument("--from", dest="sender", required=True)
    up.add_argument("--file", required=True)
    up.add_argument("--category", choices=["memory", "document"], default="document")
    up.add_argument("--summary")
    up.add_argument("--name")
    up.add_argument("--reply-to", type=int)
    up.add_argument("--replaces", help="要替换的本人旧文件编号；旧版仍可从历史消息访问")
    for action in ("archive", "restore"):
        manage = sub.add_parser(action, help="归档或恢复自己上传的群文件（不删除历史原件）")
        manage.add_argument("--from", dest="sender", required=True)
        manage.add_argument("--file-id", required=True)
    ap = sub.add_parser("approve", help="批准当前房间代码（仅主人、选定的主控、小满）")
    ap.add_argument("--by", required=True)
    ap.add_argument("--note")
    ap.add_argument("--only", nargs="+", metavar="PATH", help="仅审批指定路径，保留其他未审批改动")
    sub.add_parser("code-status", help="查看房间代码有没有未审批的改动")
    rs = sub.add_parser("restart", help="等房间空闲后重启")
    rs.add_argument("--wait", type=int, default=600)
    sub.add_parser("memory-daily", help="立即让各位整理今天的工程记忆")
    p = sub.add_parser("post", help="以成员身份回话")
    p.add_argument("--from", dest="sender", required=True)
    p.add_argument("--reply-to", type=int)
    p.add_argument("--dsh-request", help="DSH request marker supplied with the original prompt")
    p.add_argument("--kind", choices=["say", "status"], default="say")
    p.add_argument("--text")
    p.add_argument("--file")
    args = parser.parse_args()
    cfg = configmod.load(args.config)
    {"serve": cmd_serve, "app": cmd_app, "post": cmd_post, "doctor": cmd_doctor, "upload": cmd_upload,
     "approve": cmd_approve, "code-status": cmd_code_status, "restart": cmd_restart, "memory-daily": cmd_memory_daily,
     "recover": cmd_recover, "archive": cmd_file_manage, "restore": cmd_file_manage}[args.cmd](args, cfg)


if __name__ == "__main__":
    main()
