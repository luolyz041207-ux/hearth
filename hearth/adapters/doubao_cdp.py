"""Opt-in Doubao desktop bridge through its own CDP chat channel.

This is a private, non-official integration. It sends the Hearth prompt through
the signed-in client's own chat SSE endpoint and accepts only a completed,
marker-bound final text stream as proof.
"""

import glob
import hashlib
import json
import os
import subprocess
import threading
import time
from pathlib import Path

from . import Adapter, Result, response_mode
from ..persona import persona_block, persona_revision


NO_WINDOW = 0x08000000 if os.name == "nt" else 0
MARKER = "HEARTH-REQUEST-[0-9a-f]{24}"
TERMINAL_STATES = {"completed", "not-sent"}


class DoubaoCdp(Adapter):
    kind = "doubao_cdp"
    label = "豆包桌面 CDP 实验桥"
    # The CDP bridge protocol sends one text prompt only; renderer.js explicitly
    # rejects image/attachment blocks and there is no file-tool result to verify.
    capabilities = frozenset({"text"})
    MAX_PROMPT_CHARS = 12000

    def __init__(self, *args):
        super().__init__(*args)
        candidates = glob.glob(os.path.expandvars(
            r"%USERPROFILE%\.workbuddy\binaries\node\versions\*\node.exe"))
        candidates += glob.glob(os.path.expandvars(
            r"%LOCALAPPDATA%\Doubao\User Data\sandbox_runtime\bases\*\node\node.exe"))
        self.node = self.opt.get("node") or (sorted(candidates)[-1] if candidates else "node")
        self.helper = Path(__file__).with_name("doubao_cdp_bridge.mjs")
        self.timeout = int(self.opt.get("timeout_sec") or 120)
        self._status_lock = threading.Lock()
        self._status_cache = None

    @staticmethod
    def _read(path):
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
            return value if isinstance(value, dict) else {}
        except (OSError, ValueError):
            return {}

    @staticmethod
    def _write(path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name(path.name + f".tmp-{os.getpid()}")
        temp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temp, path)

    def _receipt_path(self, message_id):
        return self.workdir / f"receipt-{message_id}.json"

    def _call(self, action, timeout=40, **extra):
        if not self.opt.get("allow_debug_bridge"):
            raise ValueError("Doubao CDP bridge requires allow_debug_bridge=true")
        payload = {
            "action": action,
            "endpoint": self.opt.get("endpoint") or "http://127.0.0.1:19226",
            "model": self.opt.get("model") or "0",
            "timeout_sec": self.timeout,
            "started_ms": int(time.time() * 1000),
            **extra,
        }
        proc = subprocess.run([self.node, str(self.helper)], input=json.dumps(payload, ensure_ascii=False),
                              capture_output=True, encoding="utf-8", errors="replace",
                              timeout=timeout, creationflags=NO_WINDOW)
        try:
            result = json.loads(proc.stdout)
        except (TypeError, json.JSONDecodeError) as exc:
            raise ValueError(f"doubao cdp bridge returned invalid JSON (exit {proc.returncode})") from exc
        if not isinstance(result, dict) or not isinstance(result.get("ok"), bool):
            raise ValueError("doubao cdp bridge returned an invalid receipt")
        return result

    def _marker(self, message):
        digest = hashlib.sha256(f"{self.member.name}:{message['id']}:{message.get('ts','')}".encode("utf-8")).hexdigest()
        return "HEARTH-REQUEST-" + digest[:24]

    def _prompt(self, message, context):
        marker = self._marker(message)
        bounded_message = message
        bounded_context = context
        if response_mode(message) == "chat":
            bounded_message = dict(message,
                                    group_brief=(message.get("group_brief") or "")[:900],
                                    group_context=(message.get("group_context") or "")[:600])
            bounded_context = [dict(m, text=(m.get("text") or "")[:300])
                               for m in (context or [])[-4:]]
        prompt = self.compose(bounded_message, bounded_context,
                              include_brief=True, include_persona=True)
        prompt += (f"\n【房间工程标记 {marker}；它只用于回帖核验，不要在正文里复述。】")
        if len(prompt) > self.MAX_PROMPT_CHARS:
            prompt = "\n".join([
                f"[via:HEARTH #{message['id']}] 这是「{self.cfg.room_title}」群聊里的一条新消息。你是群里的「{self.member.name}」。",
                f"{self.cfg.owner}刚刚说：{(message.get('text') or '')[:4000]}",
                "像群里的人自然接住这句话，长短随内容，不复述设定，不替别人说话，不编数据。",
                f"【房间工程标记 {marker}；它只用于回帖核验，不要在正文里复述。】",
            ])
        if len(prompt) > self.MAX_PROMPT_CHARS:
            return None, marker
        return prompt, marker

    @staticmethod
    def _valid_completed(receipt):
        reply = receipt.get("reply")
        evidence = receipt.get("evidence") or {}
        return (isinstance(reply, str) and reply.strip()
                and receipt.get("code") == "replied"
                and evidence.get("state") == "completed"
                and evidence.get("native_completed") is True
                and evidence.get("final_block") is True
                and evidence.get("source") == "doubao-desktop-cdp-sse"
                and evidence.get("request_marker"))

    def _prior_result(self, receipt):
        state = receipt.get("state")
        if state == "completed" and self._valid_completed(receipt):
            evidence = dict(receipt.get("evidence") or {})
            evidence["reply_sha256"] = hashlib.sha256(receipt["reply"].strip().encode("utf-8")).hexdigest()
            return Result(True, "replied", "豆包 CDP 已核验的本人正文；没有再次投递",
                          reply=receipt["reply"].strip(), evidence=evidence)
        if state == "not-sent":
            code = receipt.get("code")
            if code in {"prompt-too-long", "model-unavailable"}:
                return Result(False, code, receipt.get("detail") or "本条没有投递")
            return None
        return Result(False, "delivery-unconfirmed",
                      receipt.get("detail") or "同一请求已有未完成的豆包投递；不会重复提交",
                      evidence=receipt.get("evidence") or None)

    def deliver(self, message, context):
        if self.stop_requested(message["id"]):
            return Result(False, "stopped-before-send", "主人已要求停止；本条没有投递")
        receipt_path = self._receipt_path(message["id"])
        prior = self._read(receipt_path)
        if prior:
            result = self._prior_result(prior)
            if result is not None:
                return result
        prompt, marker = self._prompt(message, context)
        if prompt is None:
            receipt = {"ok": False, "code": "prompt-too-long", "owner_id": message["id"],
                       "state": "not-sent", "delivery_in_progress": False,
                       "detail": "房间上下文超出本桥安全上限；没有投递", "started_ms": int(time.time() * 1000)}
            self._write(receipt_path, receipt)
            return Result(False, "prompt-too-long", receipt["detail"])
        receipt = {"ok": False, "code": "reserved", "owner_id": message["id"], "state": "reserved",
                   "delivery_in_progress": True, "detail": "豆包 CDP 投递前记录；不重复提交",
                   "started_ms": int(time.time() * 1000), "request_marker": marker}
        self._write(receipt_path, receipt)
        try:
            result = self._call("deliver", timeout=max(30, self.timeout + 20),
                                prompt=prompt, request_marker=marker,
                                owner_id=message["id"], journal_path=str(receipt_path),
                                stop_marker=str(self.workdir / f"interrupt-{message['id']}.json"))
        except subprocess.TimeoutExpired:
            result = self._read(receipt_path)
            if result.get("state") == "completed" and self._valid_completed(result):
                return self._prior_result(result)
            return Result(False, "delivery-unconfirmed", "等待豆包 SSE 超时；上游结果不明，不会自动重发",
                          evidence=result.get("evidence") or None)
        except (OSError, ValueError) as exc:
            current = self._read(receipt_path)
            state = current.get("state")
            if state == "reserved":
                current.update({"state": "not-sent", "delivery_in_progress": False,
                                "code": "native-error", "detail": f"豆包 CDP 桥未进入发送前检查：{str(exc)[:120]}"})
                self._write(receipt_path, current)
                return Result(False, "native-error", current["detail"])
            if state in {"preflight", "submitted", "unconfirmed"}:
                return Result(False, "delivery-unconfirmed",
                              f"豆包桥异常退出，投递状态不明；不会自动重发（{str(exc)[:100]}）",
                              evidence=current.get("evidence") or None)
            return Result(False, "native-error", f"豆包 CDP 桥启动失败：{str(exc)[:160]}")
        saved = self._read(receipt_path)
        if saved.get("state") == "completed" and self._valid_completed(saved):
            self._write(receipt_path, saved)
            return self._prior_result(saved)
        if saved.get("state") == "not-sent":
            return Result(False, saved.get("code") or "native-error", saved.get("detail") or "没有投递")
        return Result(False, result.get("code") or "delivery-unconfirmed",
                      result.get("detail") or "豆包 CDP 投递未完成核验", evidence=result.get("evidence") or None)

    def recover_delivery(self, message):
        receipt = self._read(self._receipt_path(message["id"]))
        if (receipt.get("state") != "completed" or not self._valid_completed(receipt)
                or self.stop_requested(message["id"])):
            return False
        reply = receipt["reply"].strip()
        evidence = dict(receipt.get("evidence") or {})
        evidence["reply_sha256"] = hashlib.sha256(reply.encode("utf-8")).hexdigest()
        try:
            self._write(self.workdir / f"reconcile-{message['id']}.json",
                        {"group_message_id": message["id"], **evidence})
        except OSError:
            pass
        if callable(self.late):
            self.late(message, reply, evidence)
        return True

    def stop_requested(self, message_id):
        return (self.workdir / f"interrupt-{message_id}.json").is_file()

    def request_interrupt(self, message_id, control_id):
        if type(message_id) is not int or message_id <= 0:
            raise ValueError("需要有效的原消息编号")
        marker = self.workdir / f"interrupt-{message_id}.json"
        if marker.exists():
            return False
        temp = marker.with_suffix(".tmp")
        temp.write_text(json.dumps({"message_id": message_id, "control_id": control_id}), encoding="utf-8")
        os.replace(temp, marker)
        return True

    def interrupt(self, message_id):
        if not self.stop_requested(message_id):
            return Result(False, "interrupt-refused", "没有主人的停止标记，未触碰原会话")
        receipt = self._read(self._receipt_path(message_id))
        state = receipt.get("state")
        if state == "completed":
            return Result(True, "already-completed", "原请求已经完成；停止标记不会改写已核验正文")
        if state == "not-sent":
            return Result(True, "stopped-before-send", "原请求尚未提交；停止标记已生效")
        return Result(False, "interrupt-unconfirmed",
                      "已写停止标记；正在运行的 CDP 请求会收到取消信号，但上游取消结果未确认")

    def health(self):
        if not self.opt.get("enabled"):
            return "down", "豆包 CDP 实验桥未启用"
        if not self.opt.get("allow_debug_bridge"):
            return "warn", "豆包 CDP 桥已配置但未授权 allow_debug_bridge"
        now = time.time()
        with self._status_lock:
            if self._status_cache and now - self._status_cache[0] < 30:
                result = self._status_cache[1]
            else:
                try:
                    result = self._call("status", timeout=18)
                except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
                    result = {"ok": False, "detail": str(exc)[:160]}
                self._status_cache = (now, result)
        if result.get("ok") and result.get("logged_in") and result.get("model_available"):
            return "warn", "CDP 通道和登录状态可读；在线仍以真实回合为准"
        return "down", result.get("detail") or "豆包 CDP 通道不可用"
