"""ACP（Agent Client Protocol）over HTTP，适配 WorkBuddy / CodeBuddy 这类桌面智能体。

WorkBuddy 给每个打开的会话起一个 `codebuddy --serve --session-id <会话>` 引擎，端口每次都变。
这里直接按进程找到这个引擎的端口（找不到再问可选的网关），把消息送进她的会话，
等这一轮结束后，从她自己的会话记录里读出这一轮最后那条回答——逐字搬运，不拼流式碎片。
"""

import glob
import json
import os
import subprocess
import threading
import time
import urllib.request

from . import Adapter, Result, text_of

NO_WINDOW = 0x08000000
NOPROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _post(url, body, headers=None, timeout=5):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", **(headers or {})})
    return NOPROXY.open(req, timeout=timeout)


class AcpHttp(Adapter):
    kind = "acp_http"
    label = "WorkBuddy 会话"

    def __init__(self, *a):
        super().__init__(*a)
        self.sid = self.opt["session_id"]
        self.cwd = self.opt.get("cwd") or ""
        self.process = self.opt.get("engine_process") or "WorkBuddy.exe"
        self.timeout = int(self.opt.get("timeout_sec") or 190)
        self.port = None

    # ---- 找引擎 ----
    def _engine_ports(self):
        ps = (f"Get-CimInstance Win32_Process -Filter \"Name='{self.process}'\" | "
              f"Where-Object {{ $_.CommandLine -like '*--session-id {self.sid}*' }} | ForEach-Object ProcessId")
        try:
            pids = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True,
                                  timeout=15, creationflags=NO_WINDOW).stdout.split()
            if not pids:
                return []
            net = subprocess.run(["netstat", "-ano", "-p", "tcp"], capture_output=True, text=True, timeout=10,
                                 creationflags=NO_WINDOW).stdout
        except (OSError, subprocess.TimeoutExpired):
            return []
        ports = []
        for line in net.splitlines():
            parts = line.split()
            if len(parts) >= 5 and parts[3] == "LISTENING" and parts[4] in pids and parts[1].startswith("127.0.0.1:"):
                ports.append(int(parts[1].rsplit(":", 1)[1]))
        return ports

    def _gateway_port(self):
        url = self.opt.get("gateway_health")
        if not url:
            return None
        try:
            with NOPROXY.open(url, timeout=3) as r:  # 网关以前会挂住调用方，这里硬性 3 秒
                return int(json.loads(r.read()).get("acpPort") or 0) or None
        except Exception:
            return None

    def _connect(self, port):
        try:
            with _post(f"http://127.0.0.1:{port}/api/v1/acp/connect", {}, timeout=3) as r:
                return json.loads(r.read()).get("connectionId")
        except Exception:
            return None

    def _find(self):
        candidates = ([self.port] if self.port else []) + self._engine_ports()
        for port in dict.fromkeys(candidates):
            cid = self._connect(port)
            if cid:
                self.port = port
                return port, cid
        # A global gateway may point at another session's engine. Never silently
        # route this room through it without verifying its session identity.
        self.port = None
        return None, None

    # ---- JSON-RPC（响应是 SSE 流，读到同 id 的 result 为止）----
    def _rpc(self, port, cid, rid, method, params, timeout):
        headers = {"Accept": "application/json, text/event-stream", "acp-connection-id": cid}
        deadline = time.time() + timeout
        with _post(f"http://127.0.0.1:{port}/api/v1/acp", {"jsonrpc": "2.0", "id": rid, "method": method, "params": params},
                   headers, timeout=timeout) as resp:
            for raw in resp:
                if time.time() > deadline:
                    raise TimeoutError(method)
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    if line.startswith("{"):
                        obj = json.loads(line)
                        if obj.get("id") == rid:
                            return obj
                    continue
                try:
                    obj = json.loads(line[5:])
                except json.JSONDecodeError:
                    continue
                if obj.get("id") == rid and ("result" in obj or "error" in obj):
                    return obj
        raise ConnectionError(f"{method}: stream ended without a matching result")

    # ---- 从她自己的会话记录里读这一轮的最后回答 ----
    def _read_answer(self, marker):
        pattern = self.opt.get("transcript_glob") or os.path.expandvars(r"%USERPROFILE%\.workbuddy\projects\*\{session_id}.jsonl")
        files = glob.glob(pattern.replace("{session_id}", self.sid))
        if not files:
            return None
        path = max(files, key=os.path.getmtime)
        size = os.path.getsize(path)
        with open(path, "rb") as fh:
            offset = max(0, size - 800_000)
            fh.seek(offset)
            if offset:
                fh.readline()
            rows = []
            for raw in fh.read().split(b"\n"):
                try:
                    row = json.loads(raw)
                    if isinstance(row, dict):
                        rows.append(row)
                except json.JSONDecodeError:
                    pass
        start = next((i for i in range(len(rows) - 1, -1, -1)
                      if rows[i].get("role") == "user" and marker in text_of(rows[i].get("content"))), None)
        if start is None:
            return None
        turn = []
        for row in rows[start + 1:]:
            if row.get("role") == "user":
                break
            turn.append(row)
        answers = [text_of(r.get("content")).strip() for r in turn
                   if r.get("role") == "assistant" and r.get("type") == "message"
                   and r.get("status") == "completed"]
        answers = [a for a in answers if a]
        return answers[-1] if answers else None

    def _watch(self, message, marker, minutes=20):
        # 她这一轮还没轮到或还没结束：在后台盯她的会话记录，出现回答就补贴进房间
        def run():
            for _ in range(minutes * 3):
                time.sleep(20)
                answer = self._read_answer(marker)
                if answer:
                    if self.late:
                        self.late(message, answer)
                    return
        threading.Thread(target=run, daemon=True, name=f"late-{self.member.name}").start()

    def deliver(self, message, context):
        port, cid = self._find()
        if not port:
            return Result(False, "no-engine", f"{self.member.name}的会话没开着（WorkBuddy 里没有在跑这个会话的引擎）")
        marker = f"[via:HEARTH #{message['id']}]"
        try:
            init = self._rpc(port, cid, "i1", "initialize", {"protocolVersion": 1, "clientCapabilities": {}}, 15)
            if init.get("error"):
                return Result(False, "initialize-rejected", "会话引擎拒绝初始化，未发送消息")
            resumed = self._rpc(port, cid, "r1", "session/resume", {"sessionId": self.sid, "cwd": self.cwd, "mcpServers": []}, 20)
            if resumed.get("error"):
                return Result(False, "resume-rejected", "会话引擎拒绝恢复目标会话，未发送消息")
            res = self._rpc(port, cid, "p1", "session/prompt",
                            {"sessionId": self.sid, "prompt": [{"type": "text", "text": self.compose(message, context)}]}, self.timeout)
        except TimeoutError:
            return Result(False, "delivery-unconfirmed", "请求超时，无法确认送达；未自动重发")
        except Exception as exc:
            return Result(False, "refused", f"送进会话时出错：{str(exc)[:80]}")
        if res and res.get("error"):
            return Result(False, "refused", f"她的会话拒收：{str(res['error'])[:80]}")
        time.sleep(1.0)  # 会话记录是随写随落盘的，留一点余量
        answer = self._read_answer(marker)
        if answer:
            return Result(True, "replied", "这一轮结束后从她的会话记录里读到", reply=answer)
        self._watch(message, marker)
        return Result(True, "delivered", "已送到；还没在她的会话记录里看到回答，出来后会自动贴进房间")

    def health(self):
        ports = self._engine_ports()
        return ("ok", "目标引擎进程在；未确认读到消息") if ports else ("warn", "目标引擎未启动或已休眠；不等同客户端离线")
