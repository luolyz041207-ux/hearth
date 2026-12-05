"""Opt-in bridge to WorkBuddy's own conversation queue, not a second ACP writer.

This integration uses a private diagnostic API. It requires explicit local
configuration and is not a supported public WorkBuddy API.
"""

import glob
import hashlib
import json
import os
import subprocess
import threading
import time
from pathlib import Path

try:
    import psutil
except ImportError:
    psutil = None

from . import Adapter, CHAT_ACTION_STYLE, Result, TASK_ACTION_STYLE, response_mode
from ..config import ROOT
from ..guard import CODE_ROOTS
from ..persona import persona_block, persona_revision

NO_WINDOW = 0x08000000 if os.name == "nt" else 0


class WorkBuddyNative(Adapter):
    kind = "workbuddy_native"
    label = "WorkBuddy 群聊会话（实验）"

    def __init__(self, *args):
        super().__init__(*args)
        candidates = glob.glob(os.path.expandvars(
            r"%USERPROFILE%\.workbuddy\binaries\node\versions\*\node.exe"))
        self.node = self.opt.get("node") or (sorted(candidates)[-1] if candidates else "node")
        self.helper = Path(__file__).with_suffix(".mjs")
        self.timeout = int(self.opt.get("timeout_sec") or 180)

    def _persona_key(self):
        return self.opt.get("session_id") or self.opt.get("recovery_session_id") or ""

    def _persona_due(self):
        key = self._persona_key()
        if not key:
            return False
        marker = self.workdir / "persona-session.txt"
        try:
            return marker.read_text(encoding="utf-8").strip() != f"{key}|{persona_revision(self)}"
        except OSError:
            return True

    def _mark_persona(self):
        key = self._persona_key()
        if key:
            (self.workdir / "persona-session.txt").write_text(
                f"{key}|{persona_revision(self)}", encoding="utf-8")

    def _grant_memory_writes(self):
        """Explicit setup only: never mutate WorkBuddy's user settings while starting a room."""
        if not self.opt.get("memory_write_rules"):
            return
        settings = Path(os.path.expandvars(self.opt.get("settings_path") or r"%USERPROFILE%\.workbuddy\settings.json"))
        folders = [self.memory_dir, self.workdir / ".workbuddy" / "memory"]
        rules = []
        for folder in folders:
            folder.mkdir(parents=True, exist_ok=True)
            posix = str(folder.resolve()).replace("\\", "/")
            rules += [f"{tool}({prefix}{posix}/**)" for prefix in ("", "//") for tool in ("Write", "Edit")]
        if not settings.is_file():
            return
        data = json.loads(settings.read_text(encoding="utf-8-sig"))
        allow = data.setdefault("permissions", {}).setdefault("allow", [])
        deny = data["permissions"].setdefault("deny", [])
        code = []
        for root in CODE_ROOTS:
            posix = str((ROOT / root).resolve()).replace("\\", "/") + ("/**" if (ROOT / root).is_dir() else "")
            code += [f"{tool}({prefix}{posix})" for prefix in ("", "//") for tool in ("Write", "Edit")]
        missing = [rule for rule in rules if rule not in allow]
        missing_deny = [rule for rule in code if rule not in deny]
        if not missing and not missing_deny:
            return
        backup = settings.with_name(settings.name + ".hearth-backup")
        if not backup.exists():
            backup.write_bytes(settings.read_bytes())
        allow.extend(missing)
        deny.extend(missing_deny)
        temp = settings.with_name(settings.name + ".hearth-tmp")
        temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temp, settings)

    def _active_quota_fallback(self):
        path = self.workdir / "model-quota-state.json"
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
            until = float(state.get("fallback_until_ms") or 0)
        except (OSError, ValueError, TypeError):
            return None
        now = time.time() * 1000
        authorized = {self.opt.get("chat_fallback_model"), self.opt.get("task_fallback_model"),
                      self.opt.get("fallback_model")} - {None, ""}
        if (until <= now or until - now > 36 * 3600 * 1000
                or state.get("source") != "workbuddy-quota-reset"
                or state.get("to") not in authorized):
            return None
        return state

    def _record_quota_fallback(self, receipt):
        quota = ((receipt.get("evidence") or {}).get("quota_fallback") or {})
        reset_at = quota.get("reset_at")
        if not isinstance(reset_at, (int, float)) or reset_at <= time.time() * 1000:
            return
        first = quota.get("first") or {}
        state = {"fallback_until_ms": int(reset_at), "to": quota.get("to"),
                 "source": "workbuddy-quota-reset", "first_request_id": first.get("request_id"),
                 "first_error": str(first.get("error") or "")[:300]}
        try:
            (self.workdir / "model-quota-state.json").write_text(
                json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass

    def _call(self, action, **extra):
        if not self.opt.get("allow_debug_bridge"):
            raise ValueError("private WorkBuddy bridge requires allow_debug_bridge=true")
        limit = self.timeout
        if action == "deliver" and (extra.get("response_mode") == "task"
                                    or (extra.get("message") or {}).get("request_type") == "memory-export"):
            limit = max(limit, int(self.opt.get("task_timeout_sec") or 420))
        options = dict(self.opt, timeout_sec=limit)
        if action == "deliver" and self._active_quota_fallback():
            chat_fallback = options.get("chat_fallback_model") or options.get("fallback_model")
            task_fallback = options.get("task_fallback_model") or options.get("fallback_model")
            if chat_fallback:
                options["chat_model"] = chat_fallback
            if task_fallback:
                options["task_model"] = task_fallback
            options["quota_fallback_active"] = True
        target = (extra.get("message") or {}).get("id") if action == "deliver" else extra.get("target_message_id")
        if type(target) is int and target > 0:
            options["stop_marker"] = str(self.workdir / f"interrupt-{target}.json")
        if psutil is not None:
            daemons = []
            for process in psutil.process_iter(["name", "cmdline"]):
                try:
                    info = process.info
                    argv = info.get("cmdline") or []
                    if (str(info.get("name") or "").lower() == "workbuddy.exe"
                            and any("daemon-app-server-entry.js" in arg for arg in argv)
                            and "--stdio" in argv):
                        daemons.append(process.pid)
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue
            if len(daemons) == 1:
                options["daemon_pid"] = daemons[0]
        payload = {"action": action, "options": options, "member": self.member.name,
                   "room_url": f"http://{self.cfg.host}:{self.cfg.port}", **extra}
        proc = subprocess.run([self.node, str(self.helper)], input=json.dumps(payload),
                              capture_output=True, encoding="utf-8", errors="replace",
                              timeout=limit if action == "deliver" else 40,
                              creationflags=NO_WINDOW)
        try:
            result = json.loads(proc.stdout)
        except (TypeError, json.JSONDecodeError) as exc:
            if action == "deliver" and (extra.get("message") or {}).get("id") is not None:
                message_id = extra["message"]["id"]
                diagnostic = {
                    "message_id": message_id,
                    "client_request_id": f"hearth-{message_id}",
                    "exit_code": proc.returncode,
                    "stdout_tail": (proc.stdout or "")[-1000:],
                    "stderr_tail": (proc.stderr or "")[-2000:],
                    "delivery_unconfirmed": True,
                }
                try:
                    (self.workdir / f"bridge-failure-{message_id}.json").write_text(
                        json.dumps(diagnostic, ensure_ascii=False, indent=2), encoding="utf-8")
                except OSError:
                    pass
            raise ValueError(f"native bridge returned invalid JSON (exit {proc.returncode})") from exc
        if not isinstance(result, dict) or not isinstance(result.get("ok"), bool):
            raise ValueError("native bridge returned an invalid receipt")
        return result

    def _transcript_file(self):
        pattern = self.opt.get("transcript_glob")
        session = self.opt.get("session_id") or self.opt.get("recovery_session_id")
        if not pattern or not session:
            return None
        pattern = os.path.expandvars(pattern).replace("{session_id}", session)
        matches = [Path(path) for path in glob.glob(pattern)]
        matches = [path for path in matches if path.is_file()]
        return max(matches, key=lambda path: path.stat().st_mtime, default=None)

    def _transcript_position(self):
        path = self._transcript_file()
        if path is None:
            return None, 0
        try:
            return path, path.stat().st_size
        except OSError:
            return path, 0

    @staticmethod
    def _matches_original_prompt(text, prompt_text):
        if not prompt_text:
            return False
        if text == prompt_text:
            return True
        start = text.find("<user_query>")
        end = text.find("</user_query>", start)
        if start < 0 or end < 0:
            return False
        query = text[start + len("<user_query>"):end]
        if query == prompt_text or (query.startswith(prompt_text)
                                    and query[len(prompt_text):].startswith("\n")):
            return True
        # Native deliveries prepend persona/group context and append reply rules
        # inside the same user_query block. Require blank-line boundaries so a
        # longer or edited lookalike prompt cannot be accepted as the original.
        return (f"\n\n{prompt_text}\n\n" in query
                or query.endswith(f"\n\n{prompt_text}"))

    @staticmethod
    def _scan_request_lines(lines, request_id):
        wanted = request_id.encode("utf-8")
        found_state = None
        recovered = None
        for line in lines:
            if wanted not in line:
                continue
            try:
                row = json.loads(line)
            except (UnicodeDecodeError, json.JSONDecodeError):
                continue
            provider = row.get("providerData") or {}
            if provider.get("conversationRequestId") != request_id:
                continue
            row_type = row.get("type")
            if row_type in ("function_call", "function_call_result", "reasoning"):
                # A completed progress sentence before a tool is not the final
                # answer. Later tool/reasoning activity invalidates it unless a
                # newer completed assistant text ends the same native request.
                recovered = None
                continue
            if row_type != "message" or row.get("role") != "assistant":
                continue
            state = row.get("status")
            found_state = state or found_state
            if state != "completed":
                recovered = None
                continue
            parts = [block.get("text", "") for block in row.get("content") or []
                     if isinstance(block, dict) and block.get("type") == "output_text"]
            reply = "\n".join(part for part in parts if part).strip()
            if reply:
                evidence = {
                    "source": "workbuddy-transcript-reconcile",
                    "request_id": request_id,
                    "message_id": row.get("id"),
                    "state": state,
                    "reply_sha256": hashlib.sha256(reply.encode("utf-8")).hexdigest(),
                }
                recovered = (reply, evidence)
        result = {"request_id": request_id}
        if found_state:
            result["state"] = found_state
        return result, recovered

    @staticmethod
    def _scan_transcript_lines(lines, prompt_text, started_ms, request_id=None):
        if request_id is not None:
            return WorkBuddyNative._scan_request_lines(lines, request_id)
        needle = prompt_text.encode("utf-8")
        request_ids = []
        for line in lines:
            if needle not in line and b'"role":"user"' not in line and b'"role": "user"' not in line:
                continue
            try:
                row = json.loads(line)
            except (UnicodeDecodeError, json.JSONDecodeError):
                continue
            if row.get("type") != "message" or row.get("role") != "user":
                continue
            if int(row.get("timestamp") or 0) < started_ms - 1000:
                continue
            parts = row.get("content") or []
            text = "".join(str(block.get("text") or "") for block in parts
                           if isinstance(block, dict) and block.get("type") == "input_text")
            if not WorkBuddyNative._matches_original_prompt(text, prompt_text):
                continue
            provider = row.get("providerData") or {}
            found = provider.get("conversationRequestId")
            if found and found not in request_ids:
                request_ids.append(found)
        if not request_ids:
            return {"request_id": None}, None
        best_id = None
        best_state = None
        best_recovered = None
        for rid in request_ids:
            found, recovered = WorkBuddyNative._scan_request_lines(lines, rid)
            if recovered:
                best_id, best_state, best_recovered = rid, found.get("state"), recovered
            elif best_id is None:
                best_id, best_state = rid, found.get("state")
        result = {"request_id": best_id, "candidate_request_ids": request_ids}
        if best_state:
            result["state"] = best_state
        return result, best_recovered

    def _publish_recovered(self, message, recovered):
        if self.stop_requested(message["id"]):
            return False
        reply, evidence = recovered
        marker = self.workdir / f"reconcile-{message['id']}.json"
        try:
            # The marker is also the recovery evidence. Exclusive creation makes
            # concurrent restart scans/reconcile threads supplement the original
            # room message at most once instead of posting duplicate late replies.
            with marker.open("x", encoding="utf-8") as handle:
                json.dump({"group_message_id": message["id"], **evidence},
                          handle, ensure_ascii=False, indent=2)
        except FileExistsError:
            return False
        except OSError:
            pass
        if callable(self.late):
            self.late(message, reply, evidence)
        return True

    def scan_completed_delivery(self, message, tail_bytes=64 * 1024 * 1024):
        """Read-only transcript tail scan used after restart; never submits another prompt."""
        path = self._transcript_file()
        if not path or not message.get("text"):
            return None
        try:
            started_ms = time.mktime(time.strptime(message.get("ts", ""), "%Y-%m-%dT%H:%M:%S")) * 1000
        except (TypeError, ValueError, OverflowError):
            started_ms = time.time() * 1000 - 3600000
        try:
            size = path.stat().st_size
            with path.open("rb") as handle:
                handle.seek(max(0, size - tail_bytes))
                lines = handle.read().splitlines()
        except OSError:
            return None
        found, recovered = self._scan_transcript_lines(lines, message["text"], started_ms)
        if not found.get("request_id"):
            return None
        return recovered

    def recover_delivery(self, message):
        recovered = self.scan_completed_delivery(message)
        if recovered:
            self._publish_recovered(message, recovered)
        return bool(recovered)

    @staticmethod
    def _read_transcript_lines(path, state):
        try:
            size = path.stat().st_size
        except OSError:
            return []
        if size < state["position"]:
            state["position"] = 0
        with path.open("rb") as handle:
            handle.seek(state["position"])
            data = handle.read()
        cut = data.rfind(b"\n")
        if cut < 0:
            return []
        complete = data[:cut + 1]
        state["position"] += len(complete)
        return complete.splitlines()

    def _reconcile_delivery(self, message, started_ms, path, position):
        state = {"position": position, "carry": b""}
        request_ids = []
        limit = max(self.timeout, int(self.opt.get("task_timeout_sec") or 420)) + 90
        deadline = time.monotonic() + limit
        while time.monotonic() < deadline and not self.stop_requested(message["id"]):
            lines = self._read_transcript_lines(path, state) if path else []
            if lines:
                found, _ = self._scan_transcript_lines(lines, message["text"], started_ms)
                for rid in found.get("candidate_request_ids") or []:
                    if rid not in request_ids:
                        request_ids.append(rid)
                recovered = None
                for rid in request_ids:
                    _, candidate = self._scan_transcript_lines(
                        lines, message["text"], started_ms, rid)
                    if candidate:
                        recovered = candidate
                if recovered:
                    self._publish_recovered(message, recovered)
                    return
            time.sleep(2)

    def _schedule_reconcile(self, message, started_ms, path, position):
        if path is None or not callable(self.late):
            return
        threading.Thread(target=self._reconcile_delivery,
                         args=(message, started_ms, path, position),
                         daemon=True, name=f"wb-reconcile-{message['id']}").start()

    def deliver(self, message, context):
        if self.stop_requested(message["id"]):
            return Result(False, "stopped-before-send", "主人已要求停止；本条没有再次投递")
        started_ms = int(time.time() * 1000)
        transcript_path, transcript_position = self._transcript_position()
        persona = persona_block(self) if self._persona_due() else ""
        evidence = self.workdir / f"receipt-{message['id']}.json"
        prior_receipt = None
        try:
            prior_receipt = json.loads(evidence.read_text(encoding="utf-8"))
        except (OSError, ValueError, json.JSONDecodeError):
            pass
        if isinstance(prior_receipt, dict) and prior_receipt.get("code") == "delivery-unconfirmed":
            recovered = self.scan_completed_delivery(message)
            if recovered:
                self._publish_recovered(message, recovered)
            else:
                original_started = int(prior_receipt.get("started_ms") or started_ms)
                self._schedule_reconcile(message, original_started, transcript_path, transcript_position)
            return Result(False, "delivery-unconfirmed",
                          "同一消息已有送达未确认的原生投递；未再次提交，等待 transcript 核对")
        provisional = {
            "ok": False, "code": "delivery-unconfirmed", "owner_id": message["id"],
            "detail": "原生桥投递中；若房间重启，只用 transcript 只读核对，不重发",
            "delivery_in_progress": True, "started_ms": started_ms,
        }
        prior_has_native_evidence = bool(isinstance(prior_receipt, dict)
                                         and (prior_receipt.get("request_id")
                                              or (prior_receipt.get("evidence") or {}).get("request_id")))
        if not prior_has_native_evidence:
            try:
                evidence.write_text(json.dumps(provisional, ensure_ascii=False, indent=2), encoding="utf-8")
            except OSError:
                pass
        try:
            mode = response_mode(message)
            action_style = ("" if message.get("request_type") == "memory-export" else
                            CHAT_ACTION_STYLE if mode == "chat" else TASK_ACTION_STYLE)
            receipt = self._call("deliver", message=message,
                                 prompt=message["text"], response_mode=mode,
                                 persona=persona, action_style=action_style)
        except subprocess.TimeoutExpired:
            uncertain = dict(provisional, delivery_in_progress=False,
                             detail="等待原会话超时；没有自动重发，原任务可能仍在运行")
            try:
                evidence.write_text(json.dumps(uncertain, ensure_ascii=False, indent=2), encoding="utf-8")
            except OSError:
                pass
            self._schedule_reconcile(message, started_ms, transcript_path, transcript_position)
            return Result(False, "delivery-unconfirmed", uncertain["detail"])
        except ValueError as exc:
            uncertain = dict(provisional, delivery_in_progress=False,
                             detail=f"原生桥未返回可核验回执，原任务可能仍在执行；未重发（{str(exc)[:100]}）")
            try:
                evidence.write_text(json.dumps(uncertain, ensure_ascii=False, indent=2), encoding="utf-8")
            except OSError:
                pass
            self._schedule_reconcile(message, started_ms, transcript_path, transcript_position)
            return Result(False, "delivery-unconfirmed", uncertain["detail"])
        except OSError as exc:
            try:
                evidence.write_text(json.dumps({
                    "ok": False, "code": "native-error", "owner_id": message["id"],
                    "detail": str(exc)[:180], "started_ms": started_ms,
                }, ensure_ascii=False, indent=2), encoding="utf-8")
            except OSError:
                pass
            return Result(False, "native-error", str(exc)[:180])
        preserve_prior = (receipt.get("code") == "already-replied" and isinstance(prior_receipt, dict)
                          and bool(prior_receipt.get("request_id")
                                   or (prior_receipt.get("evidence") or {}).get("request_id")))
        if preserve_prior:
            evidence.write_text(json.dumps(prior_receipt, ensure_ascii=False, indent=2), encoding="utf-8")
        else:
            evidence.write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")
        self._record_quota_fallback(receipt)
        if persona and (receipt.get("ok") or (receipt.get("evidence") or {}).get("request_id")):
            self._mark_persona()
        reply = receipt.get("reply")
        source = receipt.get("evidence") or {}
        if reply is not None:
            if (not isinstance(reply, str) or not reply.strip()
                    or source.get("state") != "completed" or not source.get("request_id")):
                return Result(False, "invalid-reply-evidence", "原会话没有提供完整结束和正式正文的证据")
            source["reply_sha256"] = hashlib.sha256(reply.strip().encode("utf-8")).hexdigest()
        if receipt.get("code") in ("delivery-unconfirmed", "native-bridge-error"):
            self._schedule_reconcile(message, started_ms, transcript_path, transcript_position)
        return Result(receipt["ok"], receipt.get("code", "native-error"),
                      receipt.get("detail", "原会话没有返回正式回答"),
                      reply=reply if receipt["ok"] else None, evidence=source or None)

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
        try:
            receipt = self._call("cancel", target_message_id=message_id)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return Result(False, "interrupt-unconfirmed", "中断调用未获回执；原任务可能仍在运行")
        return Result(receipt["ok"], receipt.get("code", "interrupt-unconfirmed"),
                      receipt.get("detail", "没有确认原请求已取消"),
                      evidence=receipt.get("evidence"))

    def version(self):
        package = Path(os.path.expandvars(r"%LOCALAPPDATA%\Programs\WorkBuddy\resources\app.asar.unpacked\cli\package.json"))
        try:
            return json.loads(package.read_text(encoding="utf-8")).get("version") or ""
        except (OSError, ValueError):
            return ""

    def selftest(self):
        """Attach and resolve the native bridge without sending any prompt."""
        try:
            return self._call("selftest")
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            return {"ok": False, "detail": str(exc)[:160]}

    def health(self):
        try:
            result = self._call("health")
            return ("ok" if result["ok"] else "down"), result.get("detail", "")
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return "warn", "WorkBuddy 后台探测失败；未发送探测消息"
