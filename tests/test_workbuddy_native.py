"""Private native bridge safety: raw input, final-turn evidence, no fake say."""

import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from hearth.adapters.workbuddy_native import WorkBuddyNative
from hearth.server import Room


class NativeBridgeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        member = SimpleNamespace(name="native", options={"session_id": "local"})
        self.adapter = WorkBuddyNative(member, None, Path(self.tmp.name))
        self.message = {"id": 12, "text": "Only this original owner message"}

    def tearDown(self):
        self.tmp.cleanup()

    def test_init_does_not_replace_shared_workbuddy_settings(self):
        settings = Path(self.tmp.name) / "settings.json"
        settings.write_text('{"permissions":{"allow":[],"deny":[]}}', encoding="utf-8")
        member = SimpleNamespace(name="native", options={
            "session_id": "local", "memory_write_rules": True, "settings_path": str(settings)})
        with patch("hearth.adapters.workbuddy_native.os.replace",
                   side_effect=PermissionError("settings are locked")):
            adapter = WorkBuddyNative(member, None, Path(self.tmp.name) / "another-agent")
        self.assertEqual(adapter.kind, "workbuddy_native")
        self.assertFalse(settings.with_name("settings.json.hearth-tmp").exists())
        self.assertEqual(settings.read_text(encoding="utf-8"),
                         '{"permissions":{"allow":[],"deny":[]}}')

    def test_sends_only_original_input_and_preserves_final_text(self):
        self.adapter._call = Mock(return_value={
            "ok": True, "code": "replied", "reply": "An actual final text",
            "evidence": {"state": "completed", "request_id": "native-request"},
        })
        result = self.adapter.deliver(self.message, [{"from": "other", "text": "Do not repeat history"}])
        self.assertEqual(result.reply, "An actual final text")
        self.assertEqual(self.adapter._call.call_args.kwargs["prompt"], self.message["text"])
        self.assertIn("reply_sha256", result.evidence)

    def test_does_not_publish_unfinished_native_output(self):
        self.adapter._call = Mock(return_value={
            "ok": True, "reply": "Partial output",
            "evidence": {"state": "running", "request_id": "native-request"},
        })
        result = self.adapter.deliver(self.message, [])
        self.assertFalse(result.ok)
        self.assertIsNone(result.reply)

    def test_failed_native_turn_does_not_replay_or_recycle(self):
        self.adapter._call = Mock(return_value={
            "ok": False, "code": "native-turn-failed",
            "terminal_error": {"message": "HTTP 400: Bad Request: Server not initialized"},
        })
        result = self.adapter.deliver(self.message, [])
        self.assertFalse(result.ok)
        self.assertIsNone(result.reply)
        self.adapter._call.assert_called_once()
        self.assertTrue((self.adapter.workdir / "receipt-12.json").exists())

    def test_busy_session_is_never_recycled_or_retried(self):
        self.adapter._call = Mock(return_value={
            "ok": False, "code": "session-busy",
            "detail": "Background task still running; prompt not submitted",
            "terminal_error": {"message": "Server not initialized"},
        })
        result = self.adapter.deliver(self.message, [])
        self.assertEqual(result.code, "session-busy")
        self.adapter._call.assert_called_once()

    def test_unconfirmed_prior_delivery_is_never_submitted_again(self):
        receipt = self.adapter.workdir / "receipt-12.json"
        receipt.write_text(json.dumps({
            "ok": False, "code": "delivery-unconfirmed", "owner_id": 12,
            "delivery_in_progress": True, "started_ms": 123456,
        }, ensure_ascii=False), encoding="utf-8")
        self.adapter._call = Mock(return_value={
            "ok": True, "code": "replied", "reply": "duplicate",
            "evidence": {"state": "completed", "request_id": "duplicate-request"},
        })
        with patch.object(self.adapter, "scan_completed_delivery", return_value=None) as scan, \
                patch.object(self.adapter, "_schedule_reconcile") as reconcile:
            result = self.adapter.deliver(self.message, [])
        self.assertEqual(result.code, "delivery-unconfirmed")
        self.assertIn("未再次提交", result.detail)
        self.adapter._call.assert_not_called()
        scan.assert_called_once_with(self.message)
        reconcile.assert_called_once()
        saved = json.loads(receipt.read_text(encoding="utf-8"))
        self.assertEqual(saved["started_ms"], 123456)

    def test_invalid_bridge_output_keeps_delivery_unconfirmed_and_exit_evidence(self):
        self.adapter.opt["allow_debug_bridge"] = True
        self.adapter.cfg = SimpleNamespace(host="127.0.0.1", port=7931)
        process = SimpleNamespace(stdout="", stderr="node bridge terminated", returncode=1)
        with patch("hearth.adapters.workbuddy_native.subprocess.run", return_value=process) as run:
            result = self.adapter.deliver(self.message, [])
        self.assertEqual(result.code, "delivery-unconfirmed")
        self.assertIsNone(result.reply)
        run.assert_called_once()
        record = json.loads((self.adapter.workdir / "bridge-failure-12.json").read_text(encoding="utf-8"))
        self.assertEqual(record["exit_code"], 1)
        self.assertEqual(record["stderr_tail"], "node bridge terminated")
        self.assertTrue(record["delivery_unconfirmed"])

    def test_owner_stop_marker_prevents_a_queued_prompt(self):
        self.adapter._call = Mock()
        self.assertTrue(self.adapter.request_interrupt(12, 70))
        self.assertFalse(self.adapter.request_interrupt(12, 70))
        marker = json.loads((self.adapter.workdir / "interrupt-12.json").read_text(encoding="utf-8"))
        self.assertEqual(marker, {"message_id": 12, "control_id": 70})
        result = self.adapter.deliver(self.message, [])
        self.assertEqual(result.code, "stopped-before-send")
        self.adapter._call.assert_not_called()

    def test_interrupt_requires_marker_and_never_submits_prompt(self):
        self.adapter._call = Mock(return_value={
            "ok": True, "code": "interrupt-confirmed",
            "detail": "Original request cancelled",
            "evidence": {"state": "cancelled", "request_id": "native-12"},
        })
        self.assertEqual(self.adapter.interrupt(12).code, "interrupt-refused")
        self.adapter._call.assert_not_called()
        self.adapter.request_interrupt(12, 70)
        result = self.adapter.interrupt(12)
        self.assertTrue(result.ok)
        self.assertEqual(result.evidence["state"], "cancelled")
        self.adapter._call.assert_called_once_with("cancel", target_message_id=12)

    def test_cancel_call_targets_only_marked_message(self):
        self.adapter.opt["allow_debug_bridge"] = True
        self.adapter.cfg = SimpleNamespace(host="127.0.0.1", port=7931)
        self.adapter.request_interrupt(12, 70)
        process = SimpleNamespace(stdout='{"ok":false,"code":"interrupt-refused"}', returncode=0)
        with patch("hearth.adapters.workbuddy_native.subprocess.run", return_value=process) as run:
            receipt = self.adapter._call("cancel", target_message_id=12)
        self.assertEqual(receipt["code"], "interrupt-refused")
        payload = json.loads(run.call_args.kwargs["input"])
        self.assertEqual(payload["options"]["stop_marker"],
                         str(self.adapter.workdir / "interrupt-12.json"))
        self.assertEqual(payload["target_message_id"], 12)
        self.assertNotIn("prompt", payload)
        self.assertEqual(run.call_args.kwargs["timeout"], 40)

    def test_native_cancel_never_touches_another_request_or_background_work(self):
        if not Path(self.adapter.node).is_file():
            self.skipTest("WorkBuddy's bundled Node is not installed")
        script = r"""
import {createRequire} from 'node:module';
import {pathToFileURL} from 'node:url';
process.mainModule = {require: createRequire(import.meta.url)};
globalThis.fetch = async () => ({ok: true, json: async () => [{
  title: 'daemon-app-server-entry.js', webSocketDebuggerUrl: 'ws://127.0.0.1:9229/mock',
}]});
const request = {id: 'native-12', clientRequestId: process.env.FAKE_CLIENT, state: 'streaming'};
const conversation = {
  info: {transport: 'local', state: 'working',
    hasRunningBackgroundTasks: process.env.FAKE_BACKGROUND === '1', hasActiveChildAgents: false},
  queueManager: {items: () => []},
  assembler: {currentId: 'native-12'},
  getRequestByClientRequestId: () => request,
};
const bridge = {
  get: async () => conversation,
  cancel: async () => {
    if (request.clientRequestId !== 'hearth-12' || conversation.info.hasRunningBackgroundTasks)
      throw Error('unsafe cancellation');
    request.state = 'cancelled';
  },
};
globalThis.WebSocket = class {
  static OPEN = 1;
  constructor() { this.readyState = 1; queueMicrotask(() => this.onopen()); }
  send(raw) {
    const {id, method, params} = JSON.parse(raw);
    queueMicrotask(async () => {
      try {
        let result;
        if (method === 'Runtime.evaluate') {
          result = params.expression === 'process.pid'
            ? {result: {value: 123}}
            : {result: {objectId: 'bridge'}};
        } else if (method === 'Runtime.callFunctionOn') {
          const fn = eval('(' + params.functionDeclaration + ')');
          const value = await fn.call([bridge], params.arguments[0].value);
          result = {result: {value}};
        }
        this.onmessage({data: JSON.stringify({id, result})});
      } catch (error) {
        this.onmessage({data: JSON.stringify({id, error: {message: String(error)}})});
      }
    });
  }
  close() { this.readyState = 3; }
};
await import(pathToFileURL(process.argv[1]).href);
"""
        self.adapter.request_interrupt(12, 70)
        for client, background, expected in (
                ("hearth-12", "0", "interrupt-confirmed"),
                ("hearth-13", "0", "interrupt-refused"),
                ("hearth-12", "1", "interrupt-refused")):
            with self.subTest(client=client, background=background):
                payload = {"action": "cancel", "options": {
                    "allow_debug_bridge": True, "session_id": "0be9e5df-8dea-4e78-b49b-b5f072f01338",
                    "daemon_pid": 123, "stop_marker": str(self.adapter.workdir / "interrupt-12.json"),
                    "timeout_sec": 20,
                }, "target_message_id": 12}
                proc = subprocess.run(
                    [self.adapter.node, "--input-type=module", "-e", script, str(self.adapter.helper)],
                    input=json.dumps(payload), capture_output=True, text=True, encoding="utf-8",
                    errors="replace", timeout=12,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    env=dict(os.environ, FAKE_CLIENT=client, FAKE_BACKGROUND=background))
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(json.loads(proc.stdout)["code"], expected)

    def test_quota_reset_is_recorded_from_fallback_evidence(self):
        reset_at = int((time.time() + 600) * 1000)
        self.adapter._call = Mock(return_value={
            "ok": True, "code": "replied", "reply": "fallback answer",
            "evidence": {"state": "completed", "request_id": "fallback-native",
                         "quota_fallback": {"to": "custom-local:deepseek-flash", "reset_at": reset_at}},
        })
        result = self.adapter.deliver(self.message, [])
        self.assertTrue(result.ok)
        state = json.loads((self.adapter.workdir / "model-quota-state.json").read_text(encoding="utf-8"))
        self.assertEqual(state["fallback_until_ms"], reset_at)
        self.assertEqual(state["to"], "custom-local:deepseek-flash")

    def test_active_quota_reset_state_selects_fallback_before_dispatch(self):
        self.adapter.opt.update(
            allow_debug_bridge=True,
            chat_model="hy4flash-free", chat_fallback_model="custom-local:deepseek-flash",
            task_model="hy4flash-free", task_fallback_model="custom-local:deepseek-flash")
        self.adapter.cfg = SimpleNamespace(host="127.0.0.1", port=7931)
        reset_at = int((time.time() + 600) * 1000)
        (self.adapter.workdir / "model-quota-state.json").write_text(
            json.dumps({"fallback_until_ms": reset_at, "to": "custom-local:deepseek-flash",
                        "source": "workbuddy-quota-reset"}),
            encoding="utf-8")
        process = SimpleNamespace(stdout='{"ok":true,"code":"replied"}', stderr="", returncode=0)
        with patch("hearth.adapters.workbuddy_native.subprocess.run", return_value=process) as run:
            self.adapter._call("deliver", message=self.message, response_mode="chat")
        payload = json.loads(run.call_args.kwargs["input"])
        self.assertEqual(payload["options"]["chat_model"], "custom-local:deepseek-flash")
        self.assertEqual(payload["options"]["task_model"], "custom-local:deepseek-flash")
        self.assertTrue(payload["options"]["quota_fallback_active"])

    def test_unverified_or_foreign_quota_state_does_not_authorize_fallback(self):
        self.adapter.opt.update(chat_fallback_model="custom-local:deepseek-flash",
                                task_fallback_model="custom-local:deepseek-flash")
        future = int((time.time() + 600) * 1000)
        for state in (
                {"fallback_until_ms": future, "to": "custom-local:deepseek-flash"},
                {"fallback_until_ms": future, "to": "custom-local:other-paid",
                 "source": "workbuddy-quota-reset"},
                {"fallback_until_ms": future + 40 * 3600 * 1000, "to": "custom-local:deepseek-flash",
                 "source": "workbuddy-quota-reset"}):
            with self.subTest(state=state):
                (self.adapter.workdir / "model-quota-state.json").write_text(
                    json.dumps(state), encoding="utf-8")
                self.assertIsNone(self.adapter._active_quota_fallback())

    def test_quota_fallback_retries_only_before_any_native_output(self):
        if not Path(self.adapter.node).is_file():
            self.skipTest("WorkBuddy's bundled Node is not installed")
        script = r"""
import {createRequire} from 'node:module';
import {pathToFileURL} from 'node:url';
const require = createRequire(import.meta.url);
process.mainModule = {require};
const state = {calls: [], models: []};
globalThis.fetch = async url => ({ok: true, json: async () => String(url).includes('/api/messages')
  ? {messages: []}
  : [{title: 'daemon-app-server-entry.js', webSocketDebuggerUrl: 'ws://127.0.0.1:9229/mock'}]});
const conversation = {
  info: {transport: 'local', state: process.env.FAKE_INFO_STATE || 'idle', hasRunningBackgroundTasks: false, hasActiveChildAgents: false},
  queueManager: {items: () => []},
  requestStore: {byId: new Map()},
  getRequestByClientRequestId: clientRequestId => state.primaryRequest?.clientRequestId === clientRequestId
    ? state.primaryRequest : null,
  acpSessionId: 'acp-session',
  connectionLifecycle: {current: {isConnected: true, hasLiveWorker: () => true, send: async () => ({})}},
  configManager: {
    mode: 'craft', model: 'hy4flash-free', permissionMode: 'bypassPermissions', _thoughtLevel: 'disabled',
    setMode: async value => { conversation.configManager.mode = value; },
    setThoughtLevel: async value => { conversation.configManager._thoughtLevel = value; },
    setModel: async value => { state.models.push(value); conversation.configManager.model = value; },
  },
};
const bridge = {
  get: async () => conversation,
  ensureRuntime: async () => {},
  runPrompt: async (sid, parts, options) => {
    state.calls.push(options.clientRequestId);
    if (state.calls.length === 1 && process.env.FAKE_SCENARIO !== 'active-fallback') {
      if (process.env.FAKE_SCENARIO.startsWith('thrown')) {
        state.primaryRequest = {clientRequestId: options.clientRequestId,
          requestId: 'primary-thrown', state: 'error',
          content: process.env.FAKE_SCENARIO === 'thrown-content' ? [{type: 'tool', text: 'tool ran'}] : []};
        throw Error('429 您的使用量已超出频率限制，将在 2026-11-26 16:37:34 UTC+8 重置');
      }
      const quota = process.env.FAKE_SCENARIO === 'server'
        ? 'HTTP 500: server unavailable' : 'HTTP 429: free quota exhausted';
      return {requestId: 'primary-error', state: 'error', terminalError: {message: quota},
        requestedModel: {id: 'hy4flash-free'},
        content: process.env.FAKE_SCENARIO === 'content' ? [{type: 'text', text: 'partial'}] : []};
    }
    return {requestId: 'fallback-complete', state: 'completed',
      requestedModel: {id: 'custom-local:deepseek-flash'}, responseModel: {id: 'deepseek-flash'},
      content: [{type: 'text', text: 'fallback answer'}]};
  },
};
globalThis.WebSocket = class {
  static OPEN = 1;
  constructor() { this.readyState = 1; queueMicrotask(() => this.onopen()); }
  send(raw) {
    const {id, method, params} = JSON.parse(raw);
    queueMicrotask(async () => {
      try {
        let result;
        if (method === 'Runtime.evaluate') {
          result = params.expression === 'process.pid'
            ? {result: {value: 123}}
            : {result: {objectId: 'bridge'}};
        } else if (method === 'Runtime.callFunctionOn') {
          const fn = eval('(' + params.functionDeclaration + ')');
          const value = await fn.call([bridge], params.arguments[0].value);
          result = {result: {value}};
        }
        this.onmessage({data: JSON.stringify({id, result})});
      } catch (error) {
        this.onmessage({data: JSON.stringify({id, error: {message: String(error)}})});
      }
    });
  }
  close() { this.readyState = 3; }
};
await import(pathToFileURL(process.argv[1]).href);
require('node:fs').writeFileSync(process.env.STATE_PATH, JSON.stringify(state));
"""
        for scenario, expected_code, expected_calls in (
                ("quota", "replied", ["hearth-12", "hearth-12-quota-fallback"]),
                ("thrown", "replied", ["hearth-12", "hearth-12-quota-fallback"]),
                ("thrown-content", "native-turn-failed", ["hearth-12"]),
                ("active-fallback", "replied", ["hearth-12"]),
                ("content", "native-turn-failed", ["hearth-12"]),
                ("server", "native-turn-failed", ["hearth-12"]),
                ("busy-working", "session-busy", [])):
            with self.subTest(scenario=scenario):
                state_path = Path(self.tmp.name) / f"state-{scenario}.json"
                payload = {"action": "deliver", "member": "native", "room_url": "http://127.0.0.1:7931",
                           "message": dict(self.message), "prompt": self.message["text"], "response_mode": "chat",
                           "persona": "", "options": {
                               "allow_debug_bridge": True, "session_id": "0be9e5df-8dea-4e78-b49b-b5f072f01338",
                               "daemon_pid": 123, "stop_marker": str(self.adapter.workdir / "missing-stop.json"),
                               "timeout_sec": 20, "busy_wait_ms": 50, "chat_model": "hy4flash-free",
                               "chat_fallback_model": "custom-local:deepseek-flash",
                               "chat_conversation_mode": "craft", "chat_thought_level": "disabled",
                               "permission_mode": "bypassPermissions", "require_free_model": True,
                               "free_models": ["hy4flash-free"],
                           }}
                if scenario == "active-fallback":
                    payload["options"].update(chat_model="custom-local:deepseek-flash",
                                              quota_fallback_active=True)
                proc = subprocess.run(
                    [self.adapter.node, "--input-type=module", "-e", script, str(self.adapter.helper)],
                    input=json.dumps(payload), capture_output=True, text=True, encoding="utf-8",
                    errors="replace", timeout=12,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    env=dict(os.environ, FAKE_SCENARIO=scenario, STATE_PATH=str(state_path),
                             FAKE_INFO_STATE="working" if scenario == "busy-working" else "idle"))
                self.assertEqual(proc.returncode, 0, proc.stderr)
                receipt = json.loads(proc.stdout)
                self.assertEqual(receipt["code"], expected_code)
                self.assertEqual(json.loads(state_path.read_text(encoding="utf-8"))["calls"], expected_calls)
                if scenario in ("quota", "thrown"):
                    self.assertEqual(receipt["reply"], "fallback answer")
                    fallback = receipt["evidence"]["quota_fallback"]
                    self.assertEqual(fallback["to"], "custom-local:deepseek-flash")
                    if scenario == "thrown":
                        self.assertEqual(fallback["first"]["state"], "error")
                        self.assertEqual(fallback["first"]["reset_at"], 1795682254000)
                else:
                    if scenario == "busy-working":
                        self.assertNotIn("evidence", receipt)
                    else:
                        self.assertIsNone(receipt["evidence"]["quota_fallback"])
                    if scenario == "active-fallback":
                        self.assertEqual(receipt["reply"], "fallback answer")
                    else:
                        self.assertIsNone(receipt.get("reply"))

    def test_receipt_without_reply_is_not_a_say(self):
        self.adapter._call = Mock(return_value={
            "ok": True, "code": "already-replied", "detail": "No second model call",
        })
        self.assertIsNone(self.adapter.deliver(self.message, []).reply)

    def test_long_task_waits_for_original_turn_without_replaying(self):
        self.adapter.opt.update(allow_debug_bridge=True, timeout_sec=190, task_timeout_sec=420)
        self.adapter.timeout = 190
        self.adapter.cfg = SimpleNamespace(host="127.0.0.1", port=7931)
        receipt = SimpleNamespace(stdout='{"ok":true}', returncode=0)
        with patch("hearth.adapters.workbuddy_native.subprocess.run", return_value=receipt) as run:
            self.adapter._call("deliver", message=self.message, response_mode="task")
            self.assertEqual(run.call_args.kwargs["timeout"], 420)
            payload = json.loads(run.call_args.kwargs["input"])
            self.assertEqual(payload["options"]["timeout_sec"], 420)
            self.adapter._call("deliver", message=self.message, response_mode="chat")
            self.assertEqual(run.call_args.kwargs["timeout"], 190)

    def test_room_timeout_covers_native_bridge_timeout(self):
        member = SimpleNamespace(name="阿茶", adapter="workbuddy_native",
                                 options={"timeout_sec": 190, "task_timeout_sec": 420})
        cfg = SimpleNamespace(reply_timeout=200, members=[member])
        roomish = SimpleNamespace(cfg=cfg)
        self.assertEqual(Room._limit(roomish, {"mode": "chat"}, "阿茶"), 220)
        self.assertEqual(Room._limit(roomish, {"mode": "task"}, "阿茶"), 450)
        member.adapter = "echo"
        self.assertEqual(Room._limit(roomish, {"mode": "task"}, "阿茶"), 200)

    def test_passes_verified_daemon_pid_without_powershell_discovery(self):
        self.adapter.opt["allow_debug_bridge"] = True
        self.adapter.cfg = SimpleNamespace(host="127.0.0.1", port=7931)
        process = SimpleNamespace(pid=1234, info={
            "name": "WorkBuddy.exe", "cmdline": ["daemon-app-server-entry.js", "--stdio"]})
        receipt = SimpleNamespace(stdout='{"ok":true}', returncode=0)
        with patch("hearth.adapters.workbuddy_native.psutil") as psutil, \
             patch("hearth.adapters.workbuddy_native.subprocess.run", return_value=receipt) as run:
            psutil.process_iter.return_value = [process]
            self.adapter._call("selftest")
        payload = json.loads(run.call_args.kwargs["input"])
        self.assertEqual(payload["options"]["daemon_pid"], 1234)

    def transcript_rows(self, prompt="Only this original owner message", status="completed"):
        user = {"type": "message", "role": "user", "timestamp": 2000,
                "content": [{"type": "input_text", "text": prompt}],
                "providerData": {"conversationRequestId": "native-uncertain"}}
        assistant = {"type": "message", "role": "assistant", "timestamp": 5000,
                     "id": "assistant-final", "status": status,
                     "content": [{"type": "output_text", "text": "late verified answer"}],
                     "providerData": {"conversationRequestId": "native-uncertain"}}
        return user, assistant

    def fixture_user_row(self, rid, timestamp, prompt=None, wrapped=False):
        prompt = self.message["text"] if prompt is None else prompt
        text = prompt
        if wrapped:
            text = ("<user_query>【家庭群档案】上下文\n\n"
                    + prompt + "\n\n你是阿茶，保持 Agent 模式。</user_query>")
        return {"type": "message", "role": "user", "timestamp": timestamp,
                "content": [{"type": "input_text", "text": text}],
                "providerData": {"conversationRequestId": rid}}

    @staticmethod
    def fixture_assistant_row(rid, timestamp, status, text, row_id=None):
        return {"type": "message", "role": "assistant", "timestamp": timestamp,
                "id": row_id or f"{rid}-assistant-{timestamp}", "status": status,
                "content": [{"type": "output_text", "text": text}],
                "providerData": {"conversationRequestId": rid}}

    @staticmethod
    def fixture_tool_row(kind, rid, timestamp):
        return {"type": kind, "timestamp": timestamp, "status": "completed",
                "providerData": {"conversationRequestId": rid}}

    @staticmethod
    def fixture_lines(rows):
        return [json.dumps(row, ensure_ascii=False).encode("utf-8") for row in rows]

    @staticmethod
    def write_fixture_file(path, rows):
        path.write_bytes(b"".join(json.dumps(row, ensure_ascii=False).encode("utf-8") + b"\n"
                                  for row in rows))

    def test_transcript_reconcile_matches_request_and_only_completed_final_text(self):
        user, assistant = self.transcript_rows()
        lines = [json.dumps(user, ensure_ascii=False).encode(),
                 json.dumps(assistant, ensure_ascii=False).encode()]
        found, _ = self.adapter._scan_transcript_lines(lines, self.message["text"], 1500)
        self.assertEqual(found["request_id"], "native-uncertain")
        found, recovered = self.adapter._scan_transcript_lines(
            lines, self.message["text"], 1500, "native-uncertain")
        self.assertEqual(found["state"], "completed")
        self.assertEqual(recovered[0], "late verified answer")
        self.assertEqual(recovered[1]["message_id"], "assistant-final")
        user, assistant = self.transcript_rows(status="streaming")
        lines[-1] = json.dumps(assistant).encode()
        _, recovered = self.adapter._scan_transcript_lines(
            lines, self.message["text"], 1500, "native-uncertain")
        self.assertIsNone(recovered)

    def test_transcript_reconcile_matches_native_user_query_wrapper_and_newlines(self):
        prompt = "第一行原文\n第二行原文"
        wrapped = ("<system-reminder>mode</system-reminder><user_query>【家庭群档案】共享上下文\n\n"
                   + prompt + "\n\n你是阿茶，保持 Agent 模式。</user_query>")
        user, assistant = self.transcript_rows(prompt=wrapped)
        lines = [json.dumps(user, ensure_ascii=False).encode(),
                 json.dumps(assistant, ensure_ascii=False).encode()]
        found, _ = self.adapter._scan_transcript_lines(lines, prompt, 1500)
        self.assertEqual(found["request_id"], "native-uncertain")
        other, _ = self.transcript_rows(prompt="<user_query>第一行原文\n第二行原文但更长</user_query>")
        lines[0] = json.dumps(other, ensure_ascii=False).encode()
        found, _ = self.adapter._scan_transcript_lines(lines, prompt, 1500)
        self.assertIsNone(found["request_id"])

    def test_transcript_reconcile_never_publishes_progress_before_tools_as_final(self):
        user, progress = self.transcript_rows()
        progress["id"] = "assistant-progress"
        progress["content"] = [{"type": "output_text", "text": "progress before tool"}]
        tool = {"type": "function_call", "id": "tool-call",
                "providerData": {"conversationRequestId": "native-uncertain"}}
        tool_result = {"type": "function_call_result", "id": "tool-result", "status": "completed",
                       "providerData": {"conversationRequestId": "native-uncertain"}}
        final = dict(progress)
        final["id"] = "assistant-final"
        final["content"] = [{"type": "output_text", "text": "actual final answer"}]
        rows = [user, progress, tool, tool_result, final]
        lines = [json.dumps(row, ensure_ascii=False).encode() for row in rows]
        _, recovered = self.adapter._scan_transcript_lines(
            lines, self.message["text"], 1500, "native-uncertain")
        self.assertEqual(recovered[0], "actual final answer")
        self.assertEqual(recovered[1]["message_id"], "assistant-final")
        lines = [json.dumps(row, ensure_ascii=False).encode() for row in rows[:-1]]
        _, recovered = self.adapter._scan_transcript_lines(
            lines, self.message["text"], 1500, "native-uncertain")
        self.assertIsNone(recovered)

    def test_transcript_scan_recovers_later_quota_fallback_request(self):
        rows = [
            self.fixture_user_row("native-primary", 2000, wrapped=True),
            self.fixture_assistant_row("native-primary", 2500, "error", "", "primary-error"),
            self.fixture_user_row("native-fallback", 3000, wrapped=True),
            self.fixture_assistant_row("native-fallback", 3500, "completed",
                                       "fallback final answer", "fallback-assistant"),
        ]
        found, recovered = self.adapter._scan_transcript_lines(
            self.fixture_lines(rows), self.message["text"], 1500)
        self.assertEqual(found["candidate_request_ids"], ["native-primary", "native-fallback"])
        self.assertEqual(found["request_id"], "native-fallback")
        self.assertEqual(recovered[0], "fallback final answer")
        self.assertEqual(recovered[1]["request_id"], "native-fallback")
        self.assertEqual(recovered[1]["message_id"], "fallback-assistant")

    def test_same_prompt_multi_request_scan_ignores_progress_only_primary(self):
        rows = [
            self.fixture_user_row("req-primary", 2000, wrapped=True),
            self.fixture_assistant_row("req-primary", 2100, "completed",
                                       "progress before tool", "primary-progress"),
            self.fixture_tool_row("function_call", "req-primary", 2200),
            self.fixture_tool_row("function_call_result", "req-primary", 2300),
            self.fixture_user_row("req-fallback", 3000, wrapped=True),
            self.fixture_assistant_row("req-fallback", 3100, "completed",
                                       "verified fallback final", "fallback-final"),
        ]
        found, recovered = self.adapter._scan_transcript_lines(
            self.fixture_lines(rows), self.message["text"], 1500)
        self.assertEqual(found["candidate_request_ids"], ["req-primary", "req-fallback"])
        self.assertEqual(found["request_id"], "req-fallback")
        self.assertEqual(recovered[0], "verified fallback final")
        self.assertNotEqual(recovered[1]["message_id"], "primary-progress")

    def test_same_prompt_multi_request_without_final_recovers_nothing(self):
        rows = [
            self.fixture_user_row("req-primary", 2000, wrapped=True),
            self.fixture_assistant_row("req-primary", 2100, "completed",
                                       "progress before tool", "primary-progress"),
            self.fixture_tool_row("function_call", "req-primary", 2200),
            self.fixture_user_row("req-fallback", 3000, wrapped=True),
            self.fixture_assistant_row("req-fallback", 3100, "streaming",
                                       "still running", "fallback-streaming"),
        ]
        found, recovered = self.adapter._scan_transcript_lines(
            self.fixture_lines(rows), self.message["text"], 1500)
        self.assertEqual(found["candidate_request_ids"], ["req-primary", "req-fallback"])
        self.assertIsNone(recovered)

    def test_transcript_scan_does_not_match_previous_round_or_other_prompt(self):
        rows = [
            self.fixture_user_row("req-old-same", 500, wrapped=True),
            self.fixture_assistant_row("req-old-same", 700, "completed",
                                       "OLD-SAME-PROMPT-ANSWER", "old-same-final"),
            self.fixture_user_row("req-old-other", 800, prompt="上一轮完全不同的问题", wrapped=True),
            self.fixture_assistant_row("req-old-other", 900, "completed",
                                       "OLD-OTHER-ANSWER", "old-other-final"),
            self.fixture_user_row("req-current", 2000, wrapped=True),
            self.fixture_assistant_row("req-current", 2400, "completed",
                                       "CURRENT-FINAL", "current-final"),
        ]
        without_current_final = rows[:-1]
        found, recovered = self.adapter._scan_transcript_lines(
            self.fixture_lines(without_current_final), self.message["text"], 1600)
        self.assertEqual(found["candidate_request_ids"], ["req-current"])
        self.assertIsNone(recovered)
        found, recovered = self.adapter._scan_transcript_lines(
            self.fixture_lines(rows), self.message["text"], 1600)
        self.assertEqual(found["candidate_request_ids"], ["req-current"])
        self.assertEqual(found["request_id"], "req-current")
        self.assertEqual(recovered[0], "CURRENT-FINAL")
        self.assertEqual(recovered[1]["request_id"], "req-current")

    def test_reconcile_delivery_scans_all_same_prompt_candidates(self):
        path = Path(self.tmp.name) / "reconcile-quota-fallback.jsonl"
        rows = [
            self.fixture_user_row("req-primary", 2000, wrapped=True),
            self.fixture_assistant_row("req-primary", 2500, "error", "", "primary-error"),
            self.fixture_user_row("req-fallback", 3000, wrapped=True),
            self.fixture_assistant_row("req-fallback", 3500, "completed",
                                       "fallback final answer", "fallback-final"),
        ]
        self.write_fixture_file(path, rows)
        self.adapter.late = Mock()
        self.adapter._reconcile_delivery(self.message, 1500, path, 0)
        self.adapter.late.assert_called_once()
        message, reply, evidence = self.adapter.late.call_args.args
        self.assertEqual(message["id"], self.message["id"])
        self.assertEqual(reply, "fallback final answer")
        self.assertEqual(evidence["request_id"], "req-fallback")
        self.assertTrue((self.adapter.workdir / "reconcile-12.json").exists())

    def test_timeout_delivery_never_resubmits_and_recovers_late_final_once(self):
        path = Path(self.tmp.name) / "timeout-transcript.jsonl"
        path.write_bytes(b"")
        self.adapter.opt["transcript_glob"] = str(path)
        base = int(time.time() * 1000)
        message = dict(self.message, id=42,
                       ts=time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(base / 1000)))
        self.adapter._call = Mock(side_effect=subprocess.TimeoutExpired(
            cmd="node workbuddy_native.mjs", timeout=1))
        self.adapter.late = Mock()
        with patch.object(self.adapter, "_schedule_reconcile") as reconcile:
            first = self.adapter.deliver(message, [])
        self.assertEqual(first.code, "delivery-unconfirmed")
        self.assertEqual(self.adapter._call.call_count, 1)
        reconcile.assert_called_once()

        rows = [
            self.fixture_user_row("req-primary", base + 100, wrapped=True),
            self.fixture_assistant_row("req-primary", base + 200, "error", "", "primary-error"),
            self.fixture_user_row("req-fallback", base + 300, wrapped=True),
            self.fixture_assistant_row("req-fallback", base + 400, "completed",
                                       "TIMEOUT-LATE-FINAL", "fallback-final"),
        ]
        self.write_fixture_file(path, rows)
        second = self.adapter.deliver(message, [])
        third = self.adapter.deliver(message, [])
        self.assertEqual(second.code, "delivery-unconfirmed")
        self.assertEqual(third.code, "delivery-unconfirmed")
        self.assertIn("未再次提交", second.detail)
        self.assertEqual(self.adapter._call.call_count, 1)
        self.assertEqual(self.adapter.late.call_count, 1)
        _, reply, evidence = self.adapter.late.call_args.args
        self.assertEqual(reply, "TIMEOUT-LATE-FINAL")
        self.assertEqual(evidence["request_id"], "req-fallback")
        record = json.loads((self.adapter.workdir / "reconcile-42.json").read_text(encoding="utf-8"))
        self.assertEqual(record["group_message_id"], 42)
        self.assertEqual(record["request_id"], "req-fallback")

    def test_restart_recovery_of_same_original_message_is_idempotent(self):
        path = Path(self.tmp.name) / "restart-transcript.jsonl"
        base = int(time.time() * 1000)
        message = dict(self.message, id=43,
                       ts=time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(base / 1000)))
        rows = [
            self.fixture_user_row("req-restart", base + 100, wrapped=True),
            self.fixture_assistant_row("req-restart", base + 200, "completed",
                                       "restart recovered final", "restart-final"),
        ]
        self.write_fixture_file(path, rows)
        self.adapter.opt["transcript_glob"] = str(path)
        self.adapter.late = Mock()
        self.assertTrue(self.adapter.recover_delivery(message))
        self.assertTrue(self.adapter.recover_delivery(message))
        self.assertEqual(self.adapter.late.call_count, 1)
        self.assertEqual(self.adapter.late.call_args.args[1], "restart recovered final")

    def test_transcript_reader_keeps_partial_line_for_next_append(self):
        path = Path(self.tmp.name) / "session.jsonl"
        user, assistant = self.transcript_rows()
        first = json.dumps(user).encode() + b"\n"
        second = json.dumps(assistant).encode() + b"\n"
        path.write_bytes(first + second[:31])
        state = {"position": 0, "carry": b""}
        lines = self.adapter._read_transcript_lines(path, state)
        self.assertEqual(len(lines), 1)
        with path.open("ab") as handle:
            handle.write(second[31:])
        lines = self.adapter._read_transcript_lines(path, state)
        self.assertEqual(len(lines), 1)
        found, recovered = self.adapter._scan_transcript_lines(
            lines, self.message["text"], 1500, "native-uncertain")
        self.assertIsNotNone(recovered)

    def test_reconcile_file_preserves_group_and_native_message_ids(self):
        seen = []
        self.adapter.late = lambda message, reply, evidence=None: seen.append((message["id"], reply, evidence))
        evidence = {"source": "workbuddy-transcript-reconcile", "request_id": "native-uncertain",
                    "message_id": "native-assistant-message", "state": "completed"}
        self.adapter._publish_recovered(self.message, ("late verified answer", evidence))
        record = json.loads((self.adapter.workdir / "reconcile-12.json").read_text(encoding="utf-8"))
        self.assertEqual(record["group_message_id"], 12)
        self.assertEqual(record["message_id"], "native-assistant-message")
        self.assertEqual(seen[0][0], 12)

    def test_uncertain_delivery_schedules_reconcile_but_proven_failure_does_not(self):
        self.adapter._schedule_reconcile = Mock()
        self.adapter._call = Mock(return_value={
            "ok": False, "code": "delivery-unconfirmed", "detail": "diagnostic disconnected"})
        self.assertEqual(self.adapter.deliver(self.message, []).code, "delivery-unconfirmed")
        self.adapter._schedule_reconcile.assert_called_once()
        self.adapter._schedule_reconcile.reset_mock()
        self.adapter._call = Mock(return_value={"ok": False, "code": "native-turn-failed"})
        self.adapter.deliver(dict(self.message, id=13), [])
        self.adapter._schedule_reconcile.assert_not_called()

    def test_invalid_bridge_output_leaves_recoverable_unconfirmed_receipt(self):
        self.adapter._schedule_reconcile = Mock()
        self.adapter._call = Mock(side_effect=ValueError("native bridge returned invalid JSON (exit 9)"))
        result = self.adapter.deliver(self.message, [])
        self.assertEqual(result.code, "delivery-unconfirmed")
        receipt = json.loads((self.adapter.workdir / "receipt-12.json").read_text(encoding="utf-8"))
        self.assertEqual(receipt["code"], "delivery-unconfirmed")
        self.assertFalse(receipt["delivery_in_progress"])
        self.assertIn("未重发", receipt["detail"])
        self.adapter._schedule_reconcile.assert_called_once()

    def test_already_replied_preserves_original_native_receipt_evidence(self):
        original = {"ok": True, "code": "replied", "request_id": "native-original",
                    "evidence": {"request_id": "native-original", "state": "completed"},
                    "reply": "first final answer"}
        (self.adapter.workdir / "receipt-12.json").write_text(
            json.dumps(original, ensure_ascii=False), encoding="utf-8")
        self.adapter._call = Mock(return_value={
            "ok": True, "code": "already-replied", "detail": "No second model call"})
        result = self.adapter.deliver(self.message, [])
        self.assertEqual(result.code, "already-replied")
        preserved = json.loads((self.adapter.workdir / "receipt-12.json").read_text(encoding="utf-8"))
        self.assertEqual(preserved, original)
