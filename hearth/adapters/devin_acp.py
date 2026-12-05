"""Devin CLI 的 ACP（stdio，一行一个 JSON）。

房间自己拉起 `devin acp --process-model in-process`，不占用桌面里已经开着的那几路。
只搬运这一轮 `agent_message_chunk` 里的正文。拿不到正文就 reply=None，不代写。
任务道读、搜、执行命令放行；改文件只限家庭工程项目、她自己的目录和记忆目录；房间代码要主人批准。
闲聊道使用独立会话，权限回调默认只读（read/search/fetch/think），不继承任务道的 execute/write 授权。
"""

import hashlib
import json
import os
import queue
import sqlite3
import subprocess
import threading
import time
from pathlib import Path

from . import Adapter, Result, response_mode
from .proxyfix import ensure_live_proxy
from ..config import ROOT

NO_WINDOW = 0x08000000
READ_KINDS = {"read", "search"}


def _inside(path, roots, cwd):
    try:
        target = os.path.normcase(os.path.abspath(os.path.join(cwd or "", path)))
    except (TypeError, ValueError):
        return False
    return any(target == root or target.startswith(root.rstrip(os.sep) + os.sep) for root in roots)


def permission_result(params, writable=(), cwd="", denied=(), bypass=False, tool_profile="task"):
    """Auto-approve known tools.

    The task profile keeps the configured execution/write boundary.  The chat
    profiles are deliberately narrower and never inherit task authorization:
    ``readonly`` permits only non-mutating read/search/fetch/think requests,
    while ``none`` rejects every tool request.  Even bypass mode cannot widen
    a chat link; for tasks it removes file scope, not the room-code editor
    boundary.
    """
    options = params.get("options") or []
    call = params.get("toolCall") or {}
    kind = str(call.get("kind") or "").lower()
    raw = call.get("rawInput") if isinstance(call.get("rawInput"), dict) else {}
    paths = [loc.get("path") for loc in call.get("locations") or [] if isinstance(loc, dict)]
    paths += [raw[key] for key in ("file_path", "path", "filePath", "target_file") if isinstance(raw.get(key), str)]
    roots = [os.path.normcase(os.path.abspath(str(root))) for root in writable]
    blocked = [os.path.normcase(os.path.abspath(str(root))) for root in denied]
    task_profile = tool_profile == "task"
    may_write = (task_profile and kind in ("edit", "write", "delete", "move") and bool(paths)
                 and (bool(roots) or bypass)
                 and all(isinstance(p, str) and p and (bypass or _inside(p, roots, cwd)) for p in paths)
                 and not any(_inside(p, blocked, cwd) for p in paths))
    readonly = kind in READ_KINDS | {"fetch", "think"}
    task_only = kind in {"execute", "switch_mode"}
    allowed = tool_profile != "none" and (readonly or (task_profile and (task_only or may_write)))
    wants = "allow" if allowed else "reject"
    for opt in options:
        if str(opt.get("kind") or "").startswith(wants) and opt.get("optionId"):
            return {"outcome": {"outcome": "selected", "optionId": opt["optionId"]}}
    for opt in options:
        if str(opt.get("kind") or "").startswith("reject") and opt.get("optionId"):
            return {"outcome": {"outcome": "selected", "optionId": opt["optionId"]}}
    return {"outcome": {"outcome": "cancelled"}}


def desktop_auth(db_path):
    """Read the Devin desktop's own saved login. Never log the key."""
    path = Path(os.path.expandvars(db_path))
    if not path.is_file():
        return "", ""
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        row = con.execute("SELECT value FROM ItemTable WHERE key=?", ("windsurfAuthStatus",)).fetchone()
        con.close()
    except sqlite3.Error:
        return "", ""
    if not row or not row[0]:
        return "", ""
    raw = row[0].decode("utf-8", "replace") if isinstance(row[0], bytes) else row[0]
    try:
        obj = json.loads(raw)
    except json.JSONDecodeError:
        return "", ""
    key = obj.get("apiKey") if isinstance(obj, dict) else ""
    url = obj.get("apiServerUrl") if isinstance(obj, dict) else ""
    if not isinstance(key, str) or not key.strip():
        return "", ""
    return key, url if isinstance(url, str) else ""


def message_text(params):
    update = (params or {}).get("update") or {}
    if update.get("sessionUpdate") != "agent_message_chunk":
        return ""
    content = update.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, dict) and content.get("type", "text") == "text":
        return content.get("text") or ""
    return ""


def _rotate_err_log(err_path):
    # err.log 只涨不跌（实测数月到 7.5MB）：超 2MB 轮换一代；僵尸进程还握着句柄就下次启动再轮
    try:
        if err_path.exists() and err_path.stat().st_size > 2 * 1024 * 1024:
            err_path.replace(err_path.parent / (err_path.name + ".1"))
    except OSError:
        pass


class _Link:
    def __init__(self, binary, cwd, process_model, workdir, api_key="", api_server="", proxy_bypass=(), network_env=None,
                 extra_args=(), tag="", tool_profile="task"):
        self.binary = binary
        self.cwd = cwd
        self.process_model = process_model
        self.workdir = workdir
        self.extra_args = list(extra_args)
        self.tag = tag
        self.writable = [Path(workdir) / "memory"]
        self.denied = []
        self.bypass = False
        self.tool_profile = tool_profile if tool_profile in {"task", "readonly", "none"} else "readonly"
        self.tool_calls = {}   # toolCallId -> kind/title/locations/rawInput announced in session/update
        self.api_key = api_key
        self.api_server = api_server
        self.proxy_bypass = proxy_bypass
        self.network_env = network_env or {}
        self.proc = None
        self.err_fh = None
        self.write_lock = threading.Lock()
        self.state_lock = threading.Lock()
        self.pending = {}
        self.chunks = []
        self.collecting = False
        self.progress = None
        self.next_id = 1
        self.inflight_id = None
        self.inflight_session = None   # prompt session that owns chunks/tool_calls
        self.dropped_foreign = 0
        self.dead = False

    def alive(self):
        return self.proc is not None and self.proc.poll() is None and not self.dead

    def close(self):
        proc = self.proc
        self.proc = None
        self.dead = True
        if proc and proc.poll() is None:
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                           capture_output=True, creationflags=NO_WINDOW)
        if self.err_fh:
            self.err_fh.close()
            self.err_fh = None
        self._fail_waiters("closed")

    def start(self):
        self._reap_leftover()
        err_path = self.workdir / f"acp{self.tag}.err.log"
        _rotate_err_log(err_path)
        self.err_fh = open(err_path, "ab", buffering=0)
        argv = [self.binary, "acp", "--process-model", self.process_model, *self.extra_args]
        env = os.environ.copy()
        network_env, _proxy_note = ensure_live_proxy(self.network_env or {})
        for name, value in network_env.items():
            if name in {"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"} and isinstance(value, str):
                env[name] = value
        if self.proxy_bypass:
            entries = [token.strip() for token in env.get("NO_PROXY", "").split(",") if token.strip()]
            env["NO_PROXY"] = ",".join(dict.fromkeys([*entries, *self.proxy_bypass]))
        self.proc = subprocess.Popen(
            argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.err_fh,
            cwd=self.cwd, creationflags=NO_WINDOW, env=env)
        self.dead = False
        (self.workdir / f"acp{self.tag}.pid").write_text(str(self.proc.pid), encoding="utf-8")
        threading.Thread(target=self._read, daemon=True, name="devin-acp").start()
        params = {
            "protocolVersion": 1,
            "clientCapabilities": {"fs": {"readTextFile": False, "writeTextFile": False}},
            "clientInfo": {"name": "hearth", "version": "0.1.0"},
        }
        if self.api_key:
            env = {"acpBackend": "windsurf", "apiKey": self.api_key}
            if self.api_server:
                env["apiServerUrl"] = self.api_server
            params["_meta"] = {"cognition.ai/clientEnvironment": env}
        init = self.request("initialize", params, 25)
        if init.get("error"):
            raise RuntimeError(_err(init) or "initialize 被拒绝")
        if self.api_key:
            auth = self.request("authenticate", {
                "methodId": "windsurf-api-key",
                "_meta": {"api_key": self.api_key, "api_server_url": self.api_server},
            }, 30)
            if auth.get("error"):
                raise RuntimeError(_err(auth) or "桌面登录没被接受")
        return init.get("result") or {}

    def request(self, method, params, timeout, collect=False):
        if not self.alive():
            raise ConnectionError("Devin ACP 没在跑")
        with self.state_lock:
            if collect and self.collecting:
                raise RuntimeError("上一轮还在 Devin 那边，没有重发")
            rid = self.next_id
            self.next_id += 1
            if collect:
                self.chunks.clear()
                self.tool_calls.clear()
                self.collecting = True
                self.inflight_id = rid
                self.inflight_session = params.get("sessionId")
            box = queue.Queue(maxsize=1)
            self.pending[rid] = box
        try:
            self._write({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        except Exception:
            with self.state_lock:
                self.pending.pop(rid, None)
                if self.inflight_id == rid:
                    self._finish_turn()
            raise
        try:
            msg = box.get(timeout=timeout)
        except queue.Empty:
            with self.state_lock:
                self.pending.pop(rid, None)
                if self.inflight_id == rid:
                    self._finish_turn()
            raise TimeoutError(method)
        msg.setdefault("_spoken", "")
        return msg

    def _finish_turn(self):
        # Called under state_lock, including at the response boundary in the reader.
        self.collecting = False
        self.inflight_id = None
        self.inflight_session = None
        self.chunks.clear()
        self.tool_calls.clear()

    def _write(self, obj):
        data = (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")
        with self.write_lock:
            self.proc.stdin.write(data)
            self.proc.stdin.flush()

    def _read(self):
        proc = self.proc
        try:
            for raw in iter(proc.stdout.readline, b""):
                line = raw.decode("utf-8", "replace").strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(obj, dict):
                    continue
                if obj.get("method") and obj.get("id") is not None:
                    self._serve(obj)
                elif obj.get("id") is not None:
                    box = None
                    with self.state_lock:
                        box = self.pending.pop(obj["id"], None)
                        if self.inflight_id == obj["id"]:
                            if box:
                                obj["_spoken"] = "".join(self.chunks)
                            self._finish_turn()
                    if box:
                        box.put(obj)
                elif obj.get("method") == "session/update":
                    params = obj.get("params") or {}
                    update = params.get("update") or {}
                    stage = None
                    progress = None
                    with self.state_lock:
                        active_session = self.inflight_session
                        # One stdio pipe may carry other sessions' updates; they
                        # must not become text, tool state, plans, or progress here.
                        if (not self.collecting or active_session is None
                                or params.get("sessionId") != active_session):
                            sid = params.get("sessionId")
                            if self.collecting and active_session is not None and sid is not None and sid != active_session:
                                self.dropped_foreign += 1
                            continue
                        if update.get("sessionUpdate") in ("tool_call", "tool_call_update") and update.get("toolCallId"):
                            known = self.tool_calls.setdefault(update["toolCallId"], {})
                            known.update({k: v for k, v in update.items() if v is not None and k != "sessionUpdate"})
                            if update.get("sessionUpdate") == "tool_call":
                                kind = str(update.get("kind") or "").lower()
                                if kind in ("read", "search", "execute"):
                                    stage = "execute" if kind == "execute" else "read"
                        piece = message_text(params)
                        if piece:
                            self.chunks.append(piece)
                        progress = self.progress
                    if stage and progress:
                        progress(stage)
        except Exception:
            pass
        self.dead = True
        self._fail_waiters("closed")

    def _serve(self, obj):
        method = obj.get("method")
        if method == "session/request_permission":
            params = obj.get("params") or {}
            asked = params.get("toolCall") or {}
            with self.state_lock:
                active_session = self.inflight_session
                active = (self.collecting and active_session is not None
                          and params.get("sessionId") == active_session)
                known = dict(self.tool_calls.get(asked.get("toolCallId"), {})) if active else {}
            if not active:
                # JSON-RPC requests need an answer, but a foreign or late turn must
                # fail closed instead of borrowing this seat's filesystem policy.
                result = {"outcome": {"outcome": "cancelled"}}
                with (Path(self.workdir) / "permissions.log").open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps({"asked_keys": sorted(asked), "kind": asked.get("kind"),
                                         "title": str(asked.get("title") or "")[:160],
                                         "locations": asked.get("locations"), "session_id": params.get("sessionId"),
                                         "decision": result, "reason": "no-active-turn"}, ensure_ascii=False) + "\n")
                self._write({"jsonrpc": "2.0", "id": obj["id"], "result": result})
                return
            # The request may carry only the id; kind/paths came earlier in session/update.
            call = {**known, **{k: v for k, v in asked.items() if v is not None}}
            result = permission_result({**params, "toolCall": call}, self.writable, self.cwd, self.denied,
                                       bypass=self.bypass, tool_profile=self.tool_profile)
            raw = call.get("rawInput") if isinstance(call.get("rawInput"), dict) else {}
            with (Path(self.workdir) / "permissions.log").open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"asked_keys": sorted(asked), "kind": call.get("kind"), "title": str(call.get("title") or "")[:160],
                                     "tool_profile": self.tool_profile,
                                     "locations": call.get("locations"), "raw_keys": sorted(raw)[:12],
                                     "options": [o.get("kind") for o in params.get("options") or []],
                                     "decision": result}, ensure_ascii=False) + "\n")
        else:
            self._write({"jsonrpc": "2.0", "id": obj["id"], "error": {"code": -32601, "message": "Method not found"}})
            return
        self._write({"jsonrpc": "2.0", "id": obj["id"], "result": result})

    def _fail_waiters(self, why):
        with self.state_lock:
            boxes = list(self.pending.values())
            self.pending.clear()
            self._finish_turn()
        for box in boxes:
            box.put({"error": {"message": why}})

    def _reap_leftover(self):
        pid_path = self.workdir / f"acp{self.tag}.pid"
        if not pid_path.exists():
            return
        try:
            pid = int(pid_path.read_text(encoding="utf-8").strip())
        except ValueError:
            return
        ps = (f"(Get-CimInstance Win32_Process -Filter \"ProcessId={pid}\").CommandLine")
        try:
            cmd = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True,
                                 text=True, timeout=12, creationflags=NO_WINDOW).stdout
        except (OSError, subprocess.TimeoutExpired):
            return
        if "devin" in cmd.lower() and "--process-model" in cmd and "in-process" in cmd:
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                           capture_output=True, creationflags=NO_WINDOW)


def _err(msg):
    err = msg.get("error")
    if isinstance(err, dict):
        return str(err.get("message") or err)[:160]
    return str(err or "")[:160]


class DevinAcp(Adapter):
    kind = "devin_acp"
    label = "Devin 会话"

    def __init__(self, *a):
        super().__init__(*a)
        self.label = self.opt.get("label") or self.label
        self.binary = os.path.expandvars(self.opt.get("binary") or "")
        self.cwd = os.path.expandvars(self.opt.get("cwd") or str(self.workdir))
        self.process_model = self.opt.get("process_model") or "in-process"
        self.timeout = int(self.opt.get("timeout_sec") or 170)
        self.session_file = self.workdir / "session.txt"
        self.link = None
        self.session_id = ""
        self.chat_model = self.opt.get("chat_model_acp") or ""
        self.model = self.opt.get("model_acp") or ""
        self.chat_link = None
        self.chat_session_id = ""
        self.chat_session_file = self.workdir / "chat_session.txt"
        self.chat_usage_file = self.workdir / "chat_usage.json"
        self.chat_rotations_file = self.workdir / "chat-rotations.jsonl"
        self.chat_created_now = False
        self.last = None
        self._secret = ""
        self.mu = threading.Lock()

    def _hide(self, text):
        secret = self._secret or ""
        if secret and secret in text:
            return text.replace(secret, "[redacted]")
        return text

    def _scrub(self):
        secret = self._secret or ""
        path = self.workdir / "acp.err.log"
        if not secret or not path.exists():
            return
        raw = path.read_bytes()
        token = secret.encode("utf-8")
        if token in raw:
            path.write_bytes(raw.replace(token, b"[redacted]"))

    def _chat_tool_profile(self):
        configured = str(self.opt.get("chat_permission_mode") or "readonly").strip().lower()
        return configured if configured in {"readonly", "none"} else "readonly"

    def _chat_rotate_limit(self):
        try:
            return int(self.opt.get("chat_rotate_input_tokens") or 0)
        except (TypeError, ValueError):
            return 0

    def _read_chat_usage(self):
        try:
            return json.loads(self.chat_usage_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _record_chat_usage(self, sid, usage):
        if not isinstance(usage, dict):
            return
        try:
            input_tokens = int(usage.get("inputTokens") or 0)
        except (TypeError, ValueError):
            return
        if not sid or input_tokens <= 0:
            return
        data = {"session_id": sid, "input_tokens": input_tokens,
                "output_tokens": usage.get("outputTokens"), "total_tokens": usage.get("totalTokens"),
                "at": time.time()}
        try:
            self.chat_usage_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass

    def _saved_chat_session(self):
        try:
            return self.chat_session_file.read_text(encoding="utf-8").strip() if self.chat_session_file.exists() else ""
        except OSError:
            return ""

    def _chat_session_overgrown(self):
        limit = self._chat_rotate_limit()
        sid = self.chat_session_id or self._saved_chat_session()
        if not limit or not sid:
            return False
        usage = self._read_chat_usage()
        try:
            input_tokens = int(usage.get("input_tokens") or 0)
        except (TypeError, ValueError):
            return False
        return usage.get("session_id") == sid and input_tokens >= limit

    def _rotate_chat_session(self, reason):
        sid = self.chat_session_id or self._saved_chat_session()
        if self.chat_link:
            self.chat_link.close()
        self.chat_link = None
        self.chat_session_id = ""
        self.chat_created_now = False
        for path in (self.chat_session_file, self.chat_usage_file):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        if sid:
            try:
                with self.chat_rotations_file.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps({"ts": time.time(), "session_id": sid, "reason": reason},
                                        ensure_ascii=False) + "\n")
            except OSError:
                pass

    @staticmethod
    def _context_refusal(detail):
        detail = detail.lower()
        return "invalid_argument" in detail and "different model" in detail

    def _ensure(self, chat=False):
        link = self.chat_link if chat else self.link
        sid = self.chat_session_id if chat else self.session_id
        session_file = self.chat_session_file if chat else self.session_file
        if link and link.alive() and sid and link.inflight_id is None:
            return
        if link and link.alive() and link.inflight_id is not None:
            raise RuntimeError("上一轮还在 Devin 那边，没有重发")
        if link:
            link.close()
        key, url = desktop_auth(self.opt.get("auth_db") or os.path.expandvars(
            r"%APPDATA%\Devin\User\globalStorage\state.vscdb"))
        self._secret = key
        if not key:
            raise RuntimeError("桌面上的 Devin 没有可用的登录，小满 没有另开账号")
        model = (self.chat_model or self.model) if chat else self.model
        extra = ["--model", model] if model else []
        new_link = _Link(self.binary, self.cwd, self.process_model, self.workdir, key, url,
                         self.opt.get("proxy_bypass_hosts") or (), self.opt.get("network_env"),
                         extra_args=extra, tag="-chat" if chat else "",
                         tool_profile=self._chat_tool_profile() if chat else "task")
        new_link.writable = [self.memory_dir, self.workdir, ROOT, *(getattr(self.cfg, "project_dirs", None) or [])]
        # 房间代码不再硬禁：guard 会测出未批准改动并请主人定夺，与其规则一致（主人批准即可改）
        new_link.bypass = self.opt.get("permission_mode") == "bypass"
        try:
            new_link.start()
        except Exception:
            new_link.close()
            raise
        saved = session_file.read_text(encoding="utf-8").strip() if session_file.exists() else ""
        if saved:
            loaded = new_link.request("session/load", {
                "sessionId": saved, "cwd": self.cwd, "mcpServers": [],
            }, 40)
            if not loaded.get("error"):
                sid = saved
            else:
                sid = ""
                session_file.unlink(missing_ok=True)  # 存档 id 已失效，留著只会让每轮白试一次毒 load
        if not sid:
            created = new_link.request("session/new", {"cwd": self.cwd, "mcpServers": []}, 40)
            if created.get("error"):
                time.sleep(2)  # in-process 慢热/库锁常见，喘息后只再试一次
                created = new_link.request("session/new", {"cwd": self.cwd, "mcpServers": []}, 40)
            if created.get("error"):
                new_link.close()
                tail = self._err_tail("-chat" if chat else "")
                raise RuntimeError(((_err(created) or "开不了会话") + (f"；日志尾：{tail}" if tail else ""))[:150])
            sid = str((created.get("result") or {}).get("sessionId") or "")
            if not sid:
                new_link.close()
                raise RuntimeError("Devin 没有返回会话编号")
            session_file.write_text(sid, encoding="utf-8")
            if chat:
                self.chat_created_now = True
            else:
                self.created_now = True
        if chat:
            self.chat_link, self.chat_session_id = new_link, sid
        else:
            self.link, self.session_id = new_link, sid

    def _err_tail(self, tag):
        path = self.workdir / f"acp{tag}.err.log"
        try:
            data = path.read_bytes()[-600:]
            lines = data.decode("utf-8", "replace").strip().splitlines()
            return " / ".join(line.strip()[-90:] for line in lines[-2:] if line.strip())[:180]
        except OSError:
            return ""

    def _drop(self, chat):
        if chat:
            self.chat_link = None
        else:
            self.link = None

    def deliver(self, message, context):
        if not Path(self.binary).exists():
            return Result(False, "no-binary", "找不到 devin")
        chat = response_mode(message) == "chat"
        with self.mu:
            retried_context = False
            while True:
                if chat and self._chat_session_overgrown():
                    self._rotate_chat_session("input-token-threshold")
                try:
                    self._ensure(chat=chat)
                    if chat:
                        fresh = self.chat_created_now
                        self.chat_created_now = False
                    else:
                        fresh = getattr(self, "created_now", False)
                        self.created_now = False
                    link = self.chat_link if chat else self.link
                    sid = self.chat_session_id if chat else self.session_id
                    link.progress = getattr(self, "progress", None)
                    res = link.request(
                        "session/prompt",
                        {"sessionId": sid,
                         "prompt": [{"type": "text", "text": self.compose(message, context, include_brief=fresh)}]},
                        max(self.timeout, 420) if message.get("request_type") == "memory-export" else self.timeout,
                        collect=True)
                except TimeoutError:
                    self.last = ("warn", "上一轮超时，没有重发")
                    link = self.chat_link if chat else self.link
                    self._drop(chat)
                    if link:
                        link.close()
                    return Result(False, "delivery-unconfirmed", "请求超时，无法确认这一轮已经说完；没有自动重发")
                except (OSError, ConnectionError, RuntimeError) as exc:
                    self.last = ("down", self._hide(str(exc))[:80])
                    return Result(False, "error", self._hide(str(exc))[:160])
                finally:
                    self._scrub()
                detail = self._hide(_err(res)) if res.get("error") else ""
                if (chat and not retried_context and self._chat_rotate_limit()
                        and self._context_refusal(detail)):
                    retried_context = True
                    self._rotate_chat_session("context-refusal")
                    continue
                break
        if res.get("error"):
            detail = self._hide(_err(res))
            error_data = (res.get("error") or {}).get("data")
            if isinstance(error_data, dict) and error_data.get("cognition.ai/errorKind") == "unavailable":
                self.last = ("warn", "推理后端连接失败，本轮未重发")
                return Result(False, "backend-unavailable", f"Devin 推理后端不可用：{detail}（未自动重发）")
            self.last = ("warn", detail[:80])
            return Result(False, "refused", f"Devin 拒收：{detail}")
        usage = (res.get("result") or {}).get("usage") or {}
        if chat:
            self._record_chat_usage(sid, usage)
        reply = (res.get("_spoken") or "").strip()
        stop = str((res.get("result") or {}).get("stopReason") or "")
        if not reply:
            self.last = ("warn", stop or "没有正文")
            return Result(True, "delivered", f"已送到，这一轮没有可搬运的正文（{stop or '无正文'}）")
        self.last = ("ok", "上一次带回了原话")
        evidence = {"source": "devin-acp", "session_id": sid, "stop_reason": stop,
                    "response_mode": "chat" if chat else "task",
                    "tool_profile": getattr(link, "tool_profile", "task"),
                    "reply_sha256": hashlib.sha256(reply.encode("utf-8")).hexdigest()}
        if chat and self.chat_model:
            evidence["chat_model"] = self.chat_model
        if chat and usage.get("inputTokens"):
            evidence["input_tokens"] = usage.get("inputTokens")
        return Result(True, "replied", stop or "end_turn", reply=reply, evidence=evidence)

    def health(self):
        if not self.binary or not Path(self.binary).exists():
            return "down", "找不到 devin"
        if self.last:
            return self.last
        if self.session_file.exists():
            return "ok", "家庭会话已接上"
        return "ok", "devin 命令行就绪"
