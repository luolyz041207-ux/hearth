"""DeepSeek Harness（DSH）：经现成的 dsh-bridge.mjs 把消息送进她的会话。

DSH 的原生记录为多帧 zstd，可用于离线审计；本适配器只负责送达。她看到消息后，
自己执行一次带原请求标记的 `python hearth.py post --dsh-request …` 回话。
"""

import json
import os
import subprocess
from pathlib import Path

from . import Adapter, Result
from .dsh_evidence import decoder_error, inspect_log, request_marker
from ..config import ROOT

NO_WINDOW = 0x08000000


class DshBridge(Adapter):
    kind = "dsh_bridge"
    label = "DSH 会话"

    def __init__(self, *a):
        super().__init__(*a)
        self.node = self.opt.get("node") or "node"
        self.bridge = self.opt["bridge"]
        self.session = self.opt["session"]
        self.home = Path(os.environ.get("DSH_HOME") or Path.home() / ".dsh")
        self.timeout = int(self.opt.get("timeout_sec") or 30)

    def _bridge(self, *args, timeout):
        proc = subprocess.run([self.node, self.bridge, *args], capture_output=True, timeout=timeout,
                              creationflags=NO_WINDOW, encoding="utf-8", errors="replace")
        return proc.returncode, ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()

    def deliver(self, message, context):
        if not Path(self.bridge).exists():
            return Result(False, "no-bridge", "dsh-bridge.mjs 不在")
        hint = (f'回话请执行：python "{ROOT / "hearth.py"}" post --from {self.member.name} '
                f'--reply-to {message["id"]} --text "……"（只回一条）')
        token = message.get("dsh_request")
        if token:
            hint = (f'用工具执行一次：python "{ROOT / "hearth.py"}" post --from "{self.member.name}" '
                    f'--reply-to {message["id"]} --dsh-request {token} --text "……"。'
                    '也可用 --file 提交 UTF-8 正文；正文最多 4000 字符，超出会被拒收而不是截断。'
                    '保留工具原样输出的 JSON 回执，不要自己复述或生成回执。')
        elif message.get("request_type") == "memory-export":
            hint = (f'把记忆写成 UTF-8 Markdown 文件，然后执行：python "{ROOT / "hearth.py"}" upload --from {self.member.name} '
                    f'--reply-to {message["id"]} --category memory --file "<文件路径>" --summary "<一句话摘要>"。'
                    '成功会返回文件编号；失败就把报错原样告诉主人，不要说已上传。')
        try:
            prompt = self.compose(message, context, hint)
            if token:
                prompt = f"{request_marker(token)}\n{prompt}"
            code, out = self._bridge("prompt", "--session", self.session, "--mode", self.opt.get("mode") or "steer",
                                     prompt, timeout=self.timeout)
        except subprocess.TimeoutExpired:
            return Result(False, "delivery-unconfirmed", f"桥 {self.timeout} 秒没返回；没有自动重发")
        except OSError as exc:
            return Result(False, "error", f"桥起不来：{exc}")
        if code == 0 and "accepted=true" in out:
            if self.find_turn(message["id"], token):
                return Result(True, "delivered", "原生会话已核对到本轮，等她自己回")
            return Result(True, "accepted-unverified", "桥接受了投递；原生会话尚未核对到本轮")
        last = out.splitlines()[-1] if out else f"退出码 {code}"
        return Result(False, "refused", last[:120])

    def find_turn(self, rid, token=None):
        """The DSH session turn whose prompt carried room message #rid, from DSH's own projection cache."""
        path = (Path(os.path.expandvars(self.opt["projcache"])) if self.opt.get("projcache") else
                self.home / "storages" / "session_projcache" / "sessions" / f"{self.session}.json")
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        marker = request_marker(token) if token else f"[via:HEARTH #{rid}]"
        try:
            turns = data["record"]["rows"]["turnOutline"]["val"]["turns"]
        except (KeyError, TypeError):
            return None
        if not isinstance(turns, list):
            return None
        matches = [row for row in turns if isinstance(row, dict) and type(row.get("turn")) is int
                   and type(row.get("seq")) is int and isinstance(row.get("prompt"), str)
                   and (row["prompt"] == marker
                        or row["prompt"].startswith((marker + " ", marker + "\n", marker + "\u2026")))]
        return matches[0] if len(matches) == 1 else None

    def native_log(self):
        if self.opt.get("native_log"):
            return Path(self.opt["native_log"])
        paths = list((self.home / "sessions").glob(f"*/{self.session}/session.v4.jsonl.zstd"))
        return paths[0] if len(paths) == 1 else None

    def evidence_problem(self):
        """Machine-readable reason body evidence is unavailable; never proof by itself."""
        missing_decoder = decoder_error()
        if missing_decoder:
            return "native-decoder-unavailable", missing_decoder
        try:
            path = self.native_log()
            exists = bool(path and path.exists())
        except OSError:
            exists = False
        if not exists:
            return "native-log-unavailable", "没有找到配置会话的 DSH v4 原生日志；正文保持未核验"
        return "native-receipt-not-found", "没有在同一原生回合找到成功的精确回帖回执；正文保持未核验"

    def reply_evidence(self, token, receipt, previous):
        try:
            path = self.native_log()
        except OSError:
            path = None
        try:
            stat = path.stat() if path else None
        except OSError:
            stat = None
        revision = (path, stat.st_size, stat.st_mtime_ns) if stat else None
        if revision != previous and revision is not None:
            return revision, inspect_log(path, self.session, token, receipt)
        return revision, None

    def health(self):
        if not Path(self.bridge).exists():
            return "down", "dsh-bridge.mjs 不在"
        try:
            code, out = self._bridge("sessions", timeout=15)
        except (OSError, subprocess.TimeoutExpired):
            return "warn", "探测超时"
        return ("ok", "会话可查询；不代表已经读到消息") if code == 0 and self.session in out else ("warn", (out.splitlines() or ["没找到她的会话"])[-1][:80])
