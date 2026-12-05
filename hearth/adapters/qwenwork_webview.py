"""Opt-in QwenWork desktop App adapter via its official remote-control web UI.

The worker is bundled with Hearth; no provider model API, browser debug port,
app login file, or separately installed CLI is used.
"""

import atexit
import hashlib
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import Adapter, CHAT_ACTION_STYLE, Result, response_mode
from ..config import ROOT
from ..qwenwork_native_evidence import completed, completed_by_marker
from ..persona import persona_block, persona_revision
from ..qwenwork_remote_protocol import HOST, SESSION


class QwenWorkWebview(Adapter):
    kind = "qwenwork_webview"
    label = "QwenWork desktop remote UI (experimental)"
    MAX_PROMPT_CHARS = 4500

    @staticmethod
    def _excerpt(text, limit):
        text = text or ""
        return text if len(text) <= limit else text[:limit] + "\n[其余共享资料请查看群文件]"

    def __init__(self, *args):
        super().__init__(*args)
        self._lock = threading.Lock()
        self._process = None
        self._responses = queue.Queue()
        self._session_file = self.workdir / "qwenwork-session.json"
        self._blocked = bool(self._blocking_records())
        session = self._read(self._session_file)
        self._session_path = session.get("session_path", "")
        self._last_request_marker = session.get("last_request_marker", "")
        atexit.register(self.close)

    @staticmethod
    def _read(path):
        try:
            obj = json.loads(path.read_text(encoding="utf-8"))
            return obj if isinstance(obj, dict) else {}
        except (OSError, ValueError):
            return {}

    @staticmethod
    def _save(path, value):
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        os.replace(temp, path)

    RESERVED_GRACE_SEC = 120
    UNCONFIRMED_GRACE_SEC = 600

    def _room_limit(self, message):
        if message.get("request_type") == "memory-daily":
            return 900
        if message.get("kind") == "collection":
            return 600
        try:
            generation = max(30, min(180, int(self.opt.get("timeout_sec") or 180)))
        except (TypeError, ValueError):
            generation = 180
        return max(self.cfg.reply_timeout, min(300, generation + 150))

    def _persona_due(self, key):
        marker = self.workdir / "persona-session.txt"
        try:
            return marker.read_text(encoding="utf-8").strip() != f"{key}|{persona_revision(self)}"
        except OSError:
            return True

    def _mark_persona(self, key):
        if key:
            (self.workdir / "persona-session.txt").write_text(
                f"{key}|{persona_revision(self)}", encoding="utf-8")

    def _blocking_records(self):
        """Journals that may mean a prompt was really submitted.

        A "reserved" record is written before the worker clicks send and is only
        upgraded to "clicked" once the worker confirms the click. Without that
        receipt the prompt was never submitted, so it must not lock the channel.
        """
        now = time.time()
        blocking = []
        for path in self.workdir.glob("qwenwork-turn-*.json"):
            record = self._read(path)
            state = record.get("state")
            if state not in ("reserved", "clicked", "unconfirmed"):
                continue
            if state == "reserved":
                try:
                    age = now - path.stat().st_mtime
                except OSError:
                    age = 0
                if age > self.RESERVED_GRACE_SEC:
                    marker = record.get("request_marker") or ""
                    if re.fullmatch(r"HEARTH-REQUEST-[0-9a-f]{24}", marker):
                        # The worker died after minting markers: submission state is
                        # genuinely unknown, so this is an unconfirmed round, not a
                        # proven non-delivery. The standard verification window and
                        # the read-only recovery path apply from here. Keep the file
                        # age anchored at the original delivery attempt.
                        stamped = path.stat().st_mtime
                        self._save(path, dict(record, state="unconfirmed",
                                              resolution={"reason": "投递中途失去回执；提示可能已提交，按未确认处理",
                                                          "resolved_at": time.strftime("%Y-%m-%dT%H:%M:%S")}))
                        try:
                            os.utime(path, (stamped, stamped))
                        except OSError:
                            pass
                        blocking.append(path)
                        continue
                    self._save(path, dict(record, state="not-sent",
                                          resolution={"reason": "预留后没有收到点击回执，提示未提交",
                                                      "resolved_at": time.strftime("%Y-%m-%dT%H:%M:%S")}))
                    continue
            if state in ("clicked", "unconfirmed"):
                try:
                    age = now - path.stat().st_mtime
                except OSError:
                    age = 0
                evidence = (record.get("receipt") or {}).get("evidence") or {}
                marker = evidence.get("request_marker") or record.get("request_marker") or ""
                session_path = evidence.get("session_path") or record.get("session_path") or ""
                if age > self.UNCONFIRMED_GRACE_SEC:
                    # The verification window is over: the body can no longer be read back,
                    # so this round is closed as "not posted" and the seat must not stay
                    # muted for the rest of the session. Record whether the desktop did
                    # finish the turn, so the file stays honest about what happened.
                    native = None
                    if marker:
                        if SESSION.fullmatch(session_path):
                            native = completed(session_path, marker, self.opt.get("native_log_dir"))
                        if not native:
                            located = completed_by_marker(marker, self.opt.get("native_log_dir"))
                            if located:
                                session_path = located["session_path"]
                                native = located["native"]
                    if session_path and session_path != record.get("session_path"):
                        record = dict(record, session_path=session_path)
                    self._save(path, dict(record, state="released",
                                          resolution={"reason": "核验窗口已过，桌面正文无法再回读，本席放行；该轮不补发",
                                                      "native_completed": bool(native),
                                                      "native_turn_id": (native or {}).get("native_turn_id"),
                                                      "resolved_at": time.strftime("%Y-%m-%dT%H:%M:%S")}))
                    continue
            blocking.append(path)
        return blocking

    def _start(self):
        if self._process and self._process.poll() is None:
            return
        cmd = ([sys.executable, "--qwen-remote-worker"] if getattr(sys, "frozen", False)
               else [sys.executable, "-m", "hearth.qwenwork_remote_worker"])
        env = dict(os.environ, HEARTH_QWENWORK_DEVICE=str(self.opt["device_name"]))
        self._responses = queue.Queue()
        self._process = subprocess.Popen(
            cmd, cwd=str(self.workdir if getattr(sys, "frozen", False) else ROOT),
            env=env, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, encoding="utf-8",
            errors="replace", bufsize=1, creationflags=0x08000000 if os.name == "nt" else 0)
        threading.Thread(target=self._read_output, args=(self._process,), daemon=True).start()

    def _read_output(self, process):
        try:
            for line in process.stdout:
                try:
                    item = json.loads(line)
                    if item.get("protocol") == "hearth-qwenwork-v1":
                        self._responses.put(item)
                except (TypeError, ValueError, AttributeError):
                    continue
        finally:
            self._responses.put(None)

    def _call(self, action, request_id, seconds, journal=None, **fields):
        process = self._process
        if not process or process.poll() is not None:
            raise OSError("background web view is not running")
        process.stdin.write(json.dumps({"action": action, "id": request_id, **fields},
                                       ensure_ascii=True) + "\n")
        process.stdin.flush()
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            try:
                result = self._responses.get(timeout=min(1, max(0.01, deadline - time.monotonic())))
            except queue.Empty:
                if process.poll() is not None:
                    break
                continue
            if result is None:
                break
            if result.get("id") != request_id:
                raise ValueError("web worker returned another request's receipt")
            if result.get("kind") == "prepared" and journal:
                # The worker minted its markers and may submit at any moment now.
                # Recording the marker before the click receipt means a crash
                # mid-transport never looks like "nothing was sent".
                record = self._read(journal)
                if record.get("state") in (None, "reserved") and not record.get("request_marker"):
                    record["request_marker"] = result.get("marker")
                    self._save(journal, record)
            if result.get("kind") == "ack" and journal:
                record = self._read(journal)
                record.update({"state": "clicked", "request_marker": result.get("marker")})
                self._save(journal, record)
            if result.get("kind") == "receipt":
                return result
        raise TimeoutError("web worker completion is unconfirmed")

    def deliver(self, message, context):
        if not self.opt.get("enabled") or not self.opt.get("device_name"):
            return Result(False, "no-engine", "QwenWork remote UI is not enabled or bound to a desktop")
        if os.name != "nt":
            return Result(False, "no-engine", "QwenWork WebView2 worker requires Windows")
        request_id = message["id"]
        if self.stop_requested(request_id):
            return Result(False, "stopped-before-send", "主人已要求停止；本条没有投递")
        journal = self.workdir / f"qwenwork-turn-{request_id}.json"
        room_limit = self._room_limit(message)
        try:
            enqueued_at = time.mktime(time.strptime(message.get("ts") or "",
                                                    "%Y-%m-%dT%H:%M:%S"))
            elapsed = max(0, time.time() - enqueued_at)
        except (TypeError, ValueError):
            elapsed = 0
        room_deadline = time.monotonic() + max(0, room_limit - elapsed)
        with self._lock:
            previous = self._read(journal)
            safe_retry = False
            if previous:
                if previous.get("state") == "completed":
                    receipt = previous.get("receipt") or {}
                    reply = receipt.get("reply")
                    evidence = receipt.get("evidence") or {}
                    if (isinstance(reply, str) and reply.strip()
                            and SESSION.fullmatch(evidence.get("session_path") or "")
                            and re.fullmatch(r"HEARTH-REQUEST-[0-9a-f]{24}",
                                             evidence.get("request_marker") or "")
                            and evidence.get("native_completed") is True
                            and evidence.get("final_block") is True
                            and hashlib.sha256(reply.strip().encode("utf-8")).hexdigest()
                            == evidence.get("reply_sha256")):
                        return Result(True, "replied", "之前已核验的本人正文；没有再次投递",
                                      reply=reply, evidence=evidence)
                if previous.get("state") == "reserved":
                    try:
                        reserved_age = time.time() - journal.stat().st_mtime
                    except OSError:
                        reserved_age = 0
                    if reserved_age <= self.RESERVED_GRACE_SEC:
                        return Result(False, "delivery-unconfirmed", "该消息有投递记录；不会重复发送")
                    self._save(journal, dict(previous, state="not-sent",
                                             resolution={"reason": "预留后没有收到点击回执，提示未提交",
                                                         "resolved_at": time.strftime("%Y-%m-%dT%H:%M:%S")}))
                if previous.get("state") == "not-sent":
                    # The file explicitly proves the prompt never reached the client,
                    # so resuming this same request id is its first real delivery.
                    safe_retry = True
                    previous = {}
                if previous:
                    return Result(False, "delivery-unconfirmed", "该消息有投递记录；不会重复发送")
            # Re-check the journals every round: the release rules are time based, so a
            # cached flag would keep this seat muted long after the window has closed.
            self._blocked = bool(self._blocking_records())
            if self._blocked:
                return Result(False, "delivery-paused", "上一条消息去向未确认，已暂停此通道；本轮没有投递")
            if self.stop_requested(request_id):
                return Result(False, "stopped-before-send", "主人已要求停止；本条没有投递")
            if time.monotonic() >= room_deadline:
                return Result(False, "no-engine", "已超过房间回复时限；本条没有投递")
            # A desktop recovery or another room process may have refreshed the
            # binding while this backend remained alive. Do not keep using the
            # session path captured only at process startup.
            binding = self._read(self._session_file)
            path = binding.get("session_path")
            marker = binding.get("last_request_marker")
            if (isinstance(path, str) and SESSION.fullmatch(path)
                    and isinstance(marker, str)
                    and (not marker or re.fullmatch(r"HEARTH-REQUEST-[0-9a-f]{24}", marker))):
                self._session_path = path
                self._last_request_marker = marker
            try:
                self._start()
                status = self._call("status", request_id, 125, session_path=self._session_path,
                                    last_request_marker=self._last_request_marker)
                if (not status.get("ok")
                        and status.get("detail") in ("home-desktop-not-ready", "awaiting manual review")
                        and (safe_retry or not journal.exists())):
                    self.close()
                    deadline = time.monotonic() + 5
                    while (self._process and self._process.poll() is None
                           and time.monotonic() < deadline):
                        time.sleep(0.2)
                    if self._process and self._process.poll() is None:
                        return Result(False, "no-engine", "千问网页未就绪；旧检查窗口未退出，没有发送")
                    time.sleep(1)
                    self._start()
                    status = self._call("status", request_id, 125, session_path=self._session_path,
                                        last_request_marker=self._last_request_marker)
                if (not status.get("ok")
                        and status.get("detail") in ("session-not-in-task-list",
                                                     "last-request-not-in-session",
                                                     "missing-session-evidence")
                        and (safe_retry or not journal.exists())
                        and re.fullmatch(r"HEARTH-REQUEST-[0-9a-f]{24}",
                                         self._last_request_marker or "")):
                    # The binding file can outlive the chat that produced it. Use the
                    # client's own logs to find the session that really owns this marker
                    # before deciding that the stored marker is unusable.
                    located = completed_by_marker(self._last_request_marker,
                                                  self.opt.get("native_log_dir"))
                    if located:
                        self._session_path = located["session_path"]
                        status = self._call("status", request_id, 125,
                                            session_path=self._session_path,
                                            last_request_marker=self._last_request_marker)
                        if status.get("ok"):
                            self._save(self._session_file,
                                       {"session_path": self._session_path,
                                        "last_request_marker": self._last_request_marker})
                if (not status.get("ok")
                        and status.get("detail") in ("last-request-not-in-session",
                                                     "missing-session-evidence")
                        and (safe_retry or not journal.exists())):
                    # The stored marker belongs to a request the client never received.
                    # Rebind to the same chat without it instead of failing every round.
                    rebound = self._call("status", request_id, 125, session_path=self._session_path,
                                         last_request_marker="", allow_rebind=True)
                    if rebound.get("ok"):
                        self._last_request_marker = ""
                        self._save(self._session_file, {"session_path": self._session_path,
                                                        "last_request_marker": ""})
                        status = rebound
                    else:
                        # Report the result of the safe, read-only rebind attempt.
                        # The initial missing marker is not the current blocker.
                        status = rebound
                if not status.get("ok"):
                    reason = status.get("detail")
                    if not isinstance(reason, str) or not reason.isascii() or len(reason) > 60:
                        reason = "desktop-not-ready"
                    return Result(False, "no-engine",
                                  f"网页版未核对到已授权桌面或原会话：{reason}")
                if self.stop_requested(request_id):
                    return Result(False, "stopped-before-send", "主人已要求停止；本条没有投递")
                mode = response_mode(message)
                persona = ""
                if mode == "chat":
                    persona_key = self._session_path or "new-session"
                    persona = persona_block(self) if self._persona_due(persona_key) else ""
                if mode == "chat" and self._session_path:
                    style = ("按自己的语气自然接话；设定只在语气里，不复述人设或外形，"
                             "也别给普通闲聊加【完成】之类的工程标签。")
                    parts = [persona] if persona else []
                    if message.get("group_brief_fresh") and message.get("group_brief"):
                        parts.append("Hearth 群共享记忆（节选）：\n" +
                                     self._excerpt(message["group_brief"], 900))
                    if message.get("group_context"):
                        parts.append("本轮群文件上下文（节选）：\n" +
                                     self._excerpt(message["group_context"], 600))
                    peers = [m for m in context[-6:] if m.get("kind") == "say"
                             and m.get("from") not in (self.cfg.owner, self.member.name)]
                    if peers:
                        parts.append("群友最近发言：\n" + "\n".join(
                            f"{m['from']}：{m['text'][:120]}" for m in peers[-2:]))
                    prompt = "\n\n".join([*parts, style, message["text"]])
                    if len(prompt) > self.MAX_PROMPT_CHARS:
                        prompt = "\n\n".join([*([persona] if persona else []), style, message["text"]])
                    if len(prompt) + len(CHAT_ACTION_STYLE) + 2 <= self.MAX_PROMPT_CHARS:
                        prompt += "\n\n" + CHAT_ACTION_STYLE
                else:
                    bounded = dict(message, group_brief=self._excerpt(message.get("group_brief"), 900),
                                   group_context=self._excerpt(message.get("group_context"), 600))
                    if message.get("collaboration_turn") and len(message["text"]) > 2600:
                        bounded["text"] = (message["text"][:1300] +
                                           "\n[中间协作记录省略，请以群记录为准]\n" +
                                           message["text"][-1300:])
                    recent = [dict(m, text=self._excerpt(m.get("text"), 300)) for m in context[-2:]]
                    prompt = self.compose(bounded, recent)
                if len(prompt) > self.MAX_PROMPT_CHARS:
                    return Result(False, "prompt-too-long", "千问网页输入上限内无法完整放下本轮要求；发送前停止")
                if self.stop_requested(request_id):
                    return Result(False, "stopped-before-send", "主人已要求停止；本条没有投递")
                remaining = int(room_deadline - time.monotonic())
                try:
                    configured = int(self.opt.get("timeout_sec") or 180)
                except (TypeError, ValueError):
                    configured = 180
                limit = min(configured, self.cfg.reply_timeout - 5, remaining - 30)
                if limit < 30:
                    return Result(False, "no-engine",
                                  "房间时限前不足以完成点击确认和正文核验；本条没有投递")
                self._save(journal, {"state": "reserved", "session_path": self._session_path})
                if self.stop_requested(request_id):
                    self._save(journal, {"state": "not-sent",
                                         "receipt": {"code": "stopped-before-send",
                                                     "detail": "主人已要求停止；本条没有投递"}})
                    return Result(False, "stopped-before-send", "主人已要求停止；本条没有投递")
                receipt = self._call("deliver", request_id, limit + 30, journal=journal,
                                     prompt=prompt, session_path=self._session_path, timeout_sec=limit)
                if self.stop_requested(request_id):
                    return Result(False, "stopped-before-send",
                                  "主人已要求停止；已返回的旧正文不会回群")
            except (OSError, ValueError, TimeoutError, BrokenPipeError):
                state = self._read(journal).get("state") if journal.exists() else None
                if state in (None, "reserved"):
                    # No click receipt: the prompt was never submitted, so this round
                    # never happened and the channel has to stay usable.
                    if journal.exists():
                        self._save(journal, {"state": "not-sent",
                                             "receipt": {"code": "no-engine",
                                                         "detail": "worker 未确认点击，提示未提交"}})
                    self._blocked = bool(self._blocking_records())
                    return Result(False, "no-engine", "WebView2 未确认提交；本回合未送达，可重试")
                self._blocked = True
                return Result(False, "delivery-unconfirmed", "WebView2 未确认此回合；不能自动重试")
            evidence = receipt.get("evidence") or {}
            session_path = evidence.get("session_path") or ""
            if session_path and SESSION.fullmatch(session_path):
                # Only a verified turn may become this chat's "last request": a marker
                # the client never received must not poison the binding for every later round.
                if receipt.get("ok") and receipt.get("code") == "replied" and locals().get("persona"):
                    self._mark_persona(session_path)
                self._session_path = session_path
                self._save(self._session_file, {"session_path": session_path,
                                                "last_request_marker": self._last_request_marker})
            reply = receipt.get("reply")
            if not (receipt.get("ok") and receipt.get("code") == "replied"
                    and isinstance(reply, str) and reply.strip() and SESSION.fullmatch(session_path)
                    and evidence.get("final_block") is True and evidence.get("finished") is True
                    and evidence.get("request_marker")):
                if evidence.get("native_failed") is True:
                    state = "failed"
                else:
                    state = ("unconfirmed" if evidence.get("request_marker")
                             or receipt.get("code") == "delivery-unconfirmed" else "not-sent")
                self._save(journal, {"state": state, "receipt": receipt})
                self._blocked = state == "unconfirmed"
                return Result(False, receipt.get("code") or "delivery-unconfirmed",
                              receipt.get("detail") or "没有可核验的最终正文",
                              evidence=evidence or None)
            native = None
            until = time.monotonic() + 8
            while time.monotonic() < until:
                native = completed(session_path, evidence["request_marker"],
                                   self.opt.get("native_log_dir"))
                if native:
                    break
                time.sleep(1)
            if not native:
                self._save(journal, {"state": "unconfirmed", "receipt": receipt})
                self._blocked = True
                return Result(False, "delivery-unconfirmed",
                              "网页正文可见，但桌面客户端完成回执未核实；没有贴入群聊",
                              evidence=evidence)
            evidence = dict(evidence, source="qwenwork-remote-webview2",
                            reply_sha256=hashlib.sha256(reply.strip().encode("utf-8")).hexdigest(),
                            **native)
            self._last_request_marker = evidence.get("request_marker") or self._last_request_marker
            self._save(self._session_file, {"session_path": session_path,
                                            "last_request_marker": self._last_request_marker})
            self._save(journal, {"state": "completed",
                                 "receipt": {"reply": reply, "evidence": evidence}})
            return Result(True, "replied", "千问办公桌面远程会话已结束并核验正文",
                          reply=reply, evidence=evidence)

    def stop_requested(self, message_id):
        return (self.workdir / f"interrupt-{message_id}.json").is_file()

    def request_interrupt(self, message_id, control_id):
        if type(message_id) is not int or message_id <= 0:
            raise ValueError("需要有效的原消息编号")
        marker = self.workdir / f"interrupt-{message_id}.json"
        if marker.exists():
            return False
        temporary = marker.with_suffix(".tmp")
        temporary.write_text(json.dumps({"message_id": message_id, "control_id": control_id}),
                             encoding="utf-8")
        os.replace(temporary, marker)
        return True

    def interrupt(self, message_id):
        if not self.stop_requested(message_id):
            return Result(False, "interrupt-refused", "没有主人的停止标记，未触碰原会话")
        self.close()
        return Result(False, "interrupt-unconfirmed",
                      "已断开房间后台窗口；桌面原生任务是否取消未获确认，旧正文不会回群")

    def recover_unconfirmed(self, request_id):
        journal = self.workdir / f"qwenwork-turn-{request_id}.json"
        if self.stop_requested(request_id):
            return Result(False, "stopped-before-send", "主人已要求停止；不回写旧正文")
        with self._lock:
            self._blocked = bool(self._blocking_records())
            previous = self._read(journal)
            if previous.get("state") == "completed":
                receipt = previous.get("receipt") or {}
                reply = receipt.get("reply")
                evidence = receipt.get("evidence") or {}
                if (isinstance(reply, str) and reply.strip()
                        and SESSION.fullmatch(evidence.get("session_path") or "")
                        and re.fullmatch(r"HEARTH-REQUEST-[0-9a-f]{24}",
                                         evidence.get("request_marker") or "")
                        and evidence.get("native_completed") is True
                        and evidence.get("final_block") is True
                        and hashlib.sha256(reply.strip().encode("utf-8")).hexdigest() == evidence.get("reply_sha256")):
                    return Result(True, "replied", "之前已核验的本人正文；没有再次投递",
                                  reply=reply, evidence=evidence)
            state = previous.get("state")
            try:
                fresh_release = time.time() - journal.stat().st_mtime <= self.RESERVED_GRACE_SEC
            except OSError:
                fresh_release = False
            retry_released = (state == "released" and fresh_release
                              and not (previous.get("resolution") or {}).get("recovery_attempted"))
            if state not in ("unconfirmed", "clicked") and not retry_released:
                return Result(False, "delivery-unconfirmed", "没有可只读恢复的未确认回合")

            def released_attempt_failed(reason):
                if state != "released":
                    return
                resolution = dict(previous.get("resolution") or {}, recovery_attempted=True,
                                  recovery_error=reason)
                self._save(journal, dict(previous, resolution=resolution))

            recorded = (previous.get("receipt") or {}).get("evidence") or {}
            session_path = (recorded.get("session_path") or previous.get("session_path")
                            or self._session_path or "")
            marker = (recorded.get("request_marker") or previous.get("request_marker") or "")
            if not isinstance(marker, str) or not re.fullmatch(r"HEARTH-REQUEST-[0-9a-f]{24}", marker):
                released_attempt_failed("原会话或桌面完成记录未核实")
                return Result(False, "delivery-unconfirmed", "原会话或桌面完成记录未核实；没有再次投递")
            native = None
            if SESSION.fullmatch(session_path):
                native = completed(session_path, marker, self.opt.get("native_log_dir"))
            if not native:
                located = completed_by_marker(marker, self.opt.get("native_log_dir"))
                if located:
                    session_path = located["session_path"]
                    native = located["native"]
            if not native:
                released_attempt_failed("原会话或桌面完成记录未核实")
                return Result(False, "delivery-unconfirmed", "原会话或桌面完成记录未核实；没有再次投递")
            try:
                self._start()
                receipt = self._call("recover", request_id, 165,
                                     session_path=session_path, request_marker=marker)
            except (OSError, ValueError, TimeoutError, BrokenPipeError):
                released_attempt_failed("只读恢复失败")
                return Result(False, "delivery-unconfirmed", "只读恢复失败；没有再次投递")
            reply = receipt.get("reply")
            proof = receipt.get("evidence") or {}
            if (not receipt.get("ok") or receipt.get("code") != "replied"
                    or not isinstance(reply, str) or not reply.strip()
                    or proof.get("session_path") != session_path
                    or proof.get("request_marker") != marker
                    or proof.get("final_block") is not True
                    or proof.get("finished") is not True):
                released_attempt_failed("原任务最终回复未核实")
                return Result(False, "delivery-unconfirmed", "原任务最终回复未核实；没有再次投递")
            native = completed(session_path, marker, self.opt.get("native_log_dir"))
            if not native:
                released_attempt_failed("桌面完成记录不再可核实")
                return Result(False, "delivery-unconfirmed", "桌面完成记录不再可核实；没有再次投递")
            evidence = dict(proof, source="qwenwork-remote-webview2",
                            reply_sha256=hashlib.sha256(reply.strip().encode("utf-8")).hexdigest(),
                            **native)
            self._session_path = session_path
            self._last_request_marker = marker
            self._save(self._session_file, {"session_path": session_path,
                                            "last_request_marker": marker})
            self._save(journal, {"state": "completed", "receipt": {"reply": reply, "evidence": evidence}})
            self._blocked = bool(self._blocking_records())
            return Result(True, "replied", "原任务正文与桌面完成记录均已核验；没有再次投递",
                          reply=reply, evidence=evidence)

    def prewarm(self):
        if not self._lock.acquire(blocking=False):
            return False
        try:
            self._blocked = bool(self._blocking_records())
            if self._blocked or not self.opt.get("enabled") or not self.opt.get("device_name"):
                return False
            try:
                self._start()
                inspected = self._call("inspect", -1, 15)
                state = inspected.get("state") or {}
                return (inspected.get("ok") is True and state.get("host") == HOST
                        and state.get("target") is True)
            except (OSError, ValueError, TimeoutError, BrokenPipeError):
                self.close()
                return False
        finally:
            self._lock.release()

    def health(self):
        if not self.opt.get("enabled") or not self.opt.get("device_name"):
            return "down", "千问办公桌面远程通道尚未启用"
        if self._blocked:
            if self._lock.acquire(blocking=False):
                try:
                    self._blocked = bool(self._blocking_records())
                finally:
                    self._lock.release()
            if self._blocked:
                return "warn", "有未确认投递，原会话暂不续接；没有宣称在线"
        if self._session_path and not self._process:
            return "warn", "会话已绑定但后台窗口未起；没有宣称在线"
        return "warn", "需以真实回合确认在线；网页窗口存在不代表模型能回复"

    @staticmethod
    def _kill_tree(pid):
        """Kill a process together with its children."""
        if not pid:
            return
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                           capture_output=True, timeout=30,
                           creationflags=0x08000000)
        else:
            try:
                os.kill(pid, 15)
            except OSError:
                pass

    @staticmethod
    def _webview_children(pid):
        """PIDs of the WebView2 processes this worker owns."""
        if os.name != "nt" or not pid:
            return []
        query = ("Get-CimInstance Win32_Process -Filter \"ParentProcessId=%d\" | "
                 "ForEach-Object { $_.ProcessId }" % pid)
        try:
            out = subprocess.run(["powershell", "-NoProfile", "-Command", query],
                                 capture_output=True, text=True, encoding="utf-8",
                                 errors="replace", timeout=20,
                                 creationflags=0x08000000)
        except (OSError, subprocess.TimeoutExpired):
            return []
        return [int(x) for x in out.stdout.split() if x.isdigit()]

    def close(self):
        process = self._process
        if process and process.poll() is None:
            # Read the children before the worker exits: afterwards the WebView2 tree
            # is re-parented and can no longer be found.
            pid = getattr(process, "pid", None)
            children = self._webview_children(pid) if pid else []
            try:
                process.stdin.write('{"action":"stop"}\n')
                process.stdin.flush()
                process.wait(timeout=3)
            except (OSError, subprocess.TimeoutExpired):
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
            if pid and process.poll() is None:
                self._kill_tree(pid)
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
            # A surviving WebView2 tree keeps the Hearth profile locked, and the next
            # worker then fails with "Main window failed to start" for the whole session.
            for pid in children:
                self._kill_tree(pid)
            self._process = None
