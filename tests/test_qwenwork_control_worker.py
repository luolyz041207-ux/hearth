"""Tests for the desktop-control QwenWork worker (control API + agents.db)."""
import io
import json
import os
import sqlite3
import tempfile
import threading
import time
import unittest
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from hearth.qwenwork_remote_worker import (Worker, cut_reply, failed_turn, read_turn,
                                           resolve_control_session, verified_reply)
from hearth.qwenwork_native_evidence import completed_in_db

CHAT = "65587406-5b1b-4c7a-9d5e-e5404509b09f"
SESSION_PATH = "/app/chat/" + CHAT
CONTROL_SESSION = "mwxc0xtjzqi1jc8o"


def make_db(root):
    """Minimal agents.db copy with the schema columns the worker reads."""
    data = Path(root) / "data"
    data.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(data / "agents.db"))
    db.execute("CREATE TABLE sub_chats (id TEXT, name TEXT, chat_id TEXT, session_id TEXT,"
               " mode TEXT, messages TEXT, created_at INTEGER, updated_at INTEGER)")
    db.execute("CREATE TABLE messages (id TEXT, message_id TEXT, chat_id TEXT, sub_chat_id TEXT,"
               " sequence INTEGER, role TEXT, parts TEXT, metadata TEXT, searchable_text TEXT,"
               " search_status TEXT, created_at INTEGER, updated_at INTEGER)")
    db.execute("INSERT INTO sub_chats (id, chat_id, updated_at) VALUES (?, ?, 1)",
               (CONTROL_SESSION, CHAT))
    db.commit()
    return db


def write_control_endpoint(root, port, instance="inst123"):
    """Write the rotating endpoint/token pair for a synthetic QwenWorkCN root."""
    token_dir = Path(root) / "cli-control" / instance
    token_dir.mkdir(parents=True, exist_ok=True)
    (token_dir / "token").write_text("t" * 64, encoding="utf-8")
    (Path(root) / "cli-control" / "endpoint.json").write_text(
        json.dumps({"protocol": "qwenwork.desktop.v1", "port": port,
                    "instance_id": instance}), encoding="utf-8")


def add_turn(db, marker, reply_inner, status="completed", with_final_id=True):
    nonce = marker.replace("HEARTH-REQUEST-", "")
    start = "HEARTH-FINAL-START-" + nonce
    end = "HEARTH-FINAL-END-" + nonce
    seq_user = db.execute("SELECT COALESCE(MAX(sequence), 0) + 1 FROM messages").fetchone()[0]
    db.execute("INSERT INTO messages (id, message_id, chat_id, sequence, role, parts, metadata,"
               " searchable_text) VALUES (?, ?, ?, ?, 'user', ?, '{}', ?)",
               ("u" + str(seq_user), str(uuid.uuid4()), CHAT, seq_user,
                json.dumps([{"type": "text", "text": "prompt"}]),
                marker + "\nactual prompt"))
    final_text = "%s\n%s\n%s" % (start, reply_inner, end)
    part_id = "msg_final1"
    parts = [{"type": "tool-Thinking", "input": {"text": "thinking..."}},
             {"type": "text", "id": part_id, "text": final_text}]
    metadata = {"status": status, "taskStatus": status,
                "requestSetId": str(uuid.uuid4())}
    if with_final_id:
        metadata["finalTextId"] = part_id
    seq = seq_user + 1
    db.execute("INSERT INTO messages (id, message_id, chat_id, sequence, role, parts, metadata,"
               " searchable_text) VALUES (?, ?, ?, ?, 'assistant', ?, ?, ?)",
               ("a" + str(seq), str(uuid.uuid4()), CHAT, seq,
                json.dumps(parts), json.dumps(metadata), final_text))
    db.commit()
    return final_text


class FakeControl(BaseHTTPRequestHandler):
    """Scriptable fake of the desktop control service."""
    responses = {}
    calls = []

    def log_message(self, *args):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        type(self).calls.append(body)
        method = body.get("method")
        script = type(self).responses.get(method)
        if script is None:
            payload = {"ok": False, "data": None,
                       "error": {"code": "UNSUPPORTED", "message": "nope", "retryable": False}}
        elif callable(script):
            payload = script(body.get("params") or {})
        else:
            payload = script
        blob = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(blob)))
        self.end_headers()
        self.wfile.write(blob)


class WorkerCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = make_db(self.root)
        # control endpoint files
        self.server = HTTPServer(("127.0.0.1", 0), FakeControl)
        FakeControl.responses = {}
        FakeControl.calls = []
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        write_control_endpoint(self.root, self.server.server_port)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.db.close()
        self.tmp.cleanup()

    def run_worker(self, commands):
        inp = io.StringIO("".join(json.dumps(c) + "\n" for c in commands))
        out = io.StringIO()
        Worker(inp, out, base=self.root).run()
        frames = [json.loads(line) for line in out.getvalue().splitlines() if line.strip()]
        return frames

    def ok(self, data):
        return {"ok": True, "data": data, "error": None}

    # -- status -----------------------------------------------------------------

    def test_status_ready(self):
        FakeControl.responses = {
            "desktop.status": self.ok({"authenticated": True}),
            "session.get": self.ok({"session": {"session_id": CONTROL_SESSION}}),
        }
        frames = self.run_worker([{"action": "status", "id": 1, "session_path": SESSION_PATH,
                                   "last_request_marker": ""}])
        self.assertTrue(frames[0]["ok"], frames)
        self.assertEqual(frames[0]["evidence"]["session_path"], SESSION_PATH)

    def test_status_control_down_fast_fail(self):
        self.server.shutdown()
        self.server.server_close()
        import time
        start = time.monotonic()
        frames = self.run_worker([{"action": "status", "id": 1, "session_path": SESSION_PATH,
                                   "last_request_marker": ""}])
        self.assertFalse(frames[0]["ok"])
        self.assertEqual(frames[0]["detail"], "control-api-unreachable")
        self.assertLess(time.monotonic() - start, 15)

    def test_status_session_missing(self):
        FakeControl.responses = {
            "desktop.status": self.ok({}),
            "session.get": {"ok": False, "data": None,
                            "error": {"code": "SESSION_NOT_FOUND", "message": "x", "retryable": False}},
        }
        frames = self.run_worker([{"action": "status", "id": 1, "session_path": SESSION_PATH,
                                   "last_request_marker": ""}])
        self.assertFalse(frames[0]["ok"])
        self.assertEqual(frames[0]["detail"], "session-not-in-task-list")

    def test_status_marker_binding_missing(self):
        FakeControl.responses = {
            "desktop.status": self.ok({}),
            "session.get": self.ok({"session": {}}),
        }
        frames = self.run_worker([{"action": "status", "id": 1, "session_path": SESSION_PATH,
                                   "last_request_marker": "HEARTH-REQUEST-" + "a" * 24}])
        self.assertFalse(frames[0]["ok"])
        self.assertEqual(frames[0]["detail"], "last-request-not-in-session")

    def test_status_marker_binding_present(self):
        marker = "HEARTH-REQUEST-" + "b" * 24
        add_turn(self.db, marker, "hi")
        FakeControl.responses = {
            "desktop.status": self.ok({}),
            "session.get": self.ok({"session": {}}),
        }
        frames = self.run_worker([{"action": "status", "id": 1, "session_path": SESSION_PATH,
                                   "last_request_marker": marker}])
        self.assertTrue(frames[0]["ok"], frames)

    # -- deliver ------------------------------------------------------------------

    def test_deliver_happy_path(self):
        submitted = {}

        def on_submit(params):
            submitted.update(params)
            return self.ok({"task": {"task_id": "task-1", "state": "running"}})

        FakeControl.responses = {
            "task.submit": on_submit,
            "task.get": self.ok({"task": {"task_id": "task-1", "state": "running"}}),
        }
        frames = self.run_worker([{"action": "deliver", "id": 7, "prompt": "hello there",
                                   "session_path": SESSION_PATH, "timeout_sec": 6}])
        kinds = [f.get("kind") for f in frames]
        self.assertIn("prepared", kinds)
        self.assertIn("ack", kinds)
        self.assertEqual(kinds[-1], "receipt")
        receipt = frames[-1]
        # The turn is not in the db (fake db has no completion), so this must
        # fail closed as unconfirmed with the marker on record.
        self.assertFalse(receipt["ok"])
        self.assertEqual(receipt["code"], "delivery-unconfirmed")
        self.assertTrue(receipt["evidence"]["request_marker"].startswith("HEARTH-REQUEST-"))
        # prepared frame must carry the same marker, and the submit carried it too
        prepared = [f for f in frames if f.get("kind") == "prepared"][0]
        self.assertEqual(prepared["marker"], receipt["evidence"]["request_marker"])
        self.assertIn(prepared["marker"], submitted.get("prompt", ""))
        self.assertIn("hello there", submitted.get("prompt", ""))

    def test_deliver_completes_when_db_has_turn(self):
        captured = {}

        def on_submit(params):
            captured["params"] = params
            return self.ok({"task": {"task_id": "task-9", "state": "running"}})

        def on_get(params):
            # Simulate the desktop finishing: write the completed turn into the db
            # using the marker that was actually submitted.
            import re
            match = re.search(r"HEARTH-REQUEST-[0-9a-f]{24}", captured["params"]["prompt"])
            if match and not getattr(on_get, "done", False):
                on_get.done = True
                fresh = sqlite3.connect(str(self.root / "data" / "agents.db"))
                add_turn(fresh, match.group(0), "你好，主人")
                fresh.close()
            return self.ok({"task": {"task_id": "task-9", "state": "completed"}})

        FakeControl.responses = {"task.submit": on_submit, "task.get": on_get}
        frames = self.run_worker([{"action": "deliver", "id": 8, "prompt": "打个招呼",
                                   "session_path": SESSION_PATH, "timeout_sec": 6}])
        receipt = frames[-1]
        self.assertTrue(receipt["ok"], frames)
        self.assertEqual(receipt["code"], "replied")
        self.assertEqual(receipt["reply"], "你好，主人")
        evidence = receipt["evidence"]
        self.assertEqual(evidence["session_path"], SESSION_PATH)
        self.assertIs(evidence["final_block"], True)
        self.assertIs(evidence["finished"], True)
        self.assertEqual(evidence["transport"], "qwenwork-desktop-control")

    def test_adapter_deliver_task_mode_fixture_with_cited_request_marker(self):
        """Adapter -> worker subprocess -> fake control API/db, all synthetic.

        This is the fixture-level mode=task validation: APPDATA points at a
        disposable QwenWorkCN tree and the only control endpoint is FakeControl
        on localhost. The real QwenWork desktop and external services are not
        touched.
        """
        if os.name != "nt":
            self.skipTest("QwenWork desktop adapter is Windows-only")
        import re

        from hearth.adapters.qwenwork_webview import QwenWorkWebview

        appdata = Path(self.tmp.name) / "fixture-appdata"
        qwen_root = appdata / "QwenWorkCN"
        fixture_db = make_db(qwen_root)
        fixture_db.close()
        write_control_endpoint(qwen_root, self.server.server_port, instance="fixture")

        workdir = Path(self.tmp.name) / "adapter-work"
        workdir.mkdir()
        (workdir / "qwenwork-session.json").write_text(json.dumps({
            "session_path": SESSION_PATH, "last_request_marker": ""}, ensure_ascii=False),
            encoding="utf-8")

        submitted = []

        def on_submit(params):
            submitted.append(dict(params))
            match = re.search(r"HEARTH-REQUEST-[0-9a-f]{24}", params["prompt"])
            if match:
                marker = match.group(0)
                fresh = sqlite3.connect(str(qwen_root / "data" / "agents.db"))
                try:
                    add_turn(fresh, marker,
                             "【完成】\n正文引用 `%s` 核对链路，结论成立" % marker)
                finally:
                    fresh.close()
            return self.ok({"task": {"task_id": "task-fixture", "state": "running"}})

        def on_get(params):
            return self.ok({"task": {"task_id": "task-fixture", "state": "completed"}})

        FakeControl.responses = {
            "desktop.status": self.ok({"authenticated": True}),
            "session.get": self.ok({"session": {"session_id": CONTROL_SESSION}}),
            "task.submit": on_submit,
            "task.get": on_get,
        }
        member = SimpleNamespace(name="千问", options={
            "enabled": True, "device_name": "fixture-device", "timeout_sec": 35})
        cfg = SimpleNamespace(room_title="测试房", owner="主人", reply_timeout=90)
        adapter = QwenWorkWebview(member, cfg, workdir)
        message = {"id": 501, "mode": "task",
                   "text": "排查并修复 cut_reply nonce 拒收问题",
                   "ts": time.strftime("%Y-%m-%dT%H:%M:%S")}
        process = None
        try:
            with patch.dict(os.environ, {"APPDATA": str(appdata)}):
                result = adapter.deliver(message, [])
                again = adapter.deliver(message, [])
                process = adapter._process
        finally:
            adapter.close()
            if process is not None:
                for stream in (process.stdin, process.stdout):
                    try:
                        stream.close()
                    except (OSError, ValueError):
                        pass

        expected = "【完成】\n正文引用 `` 核对链路，结论成立"
        self.assertTrue(result.ok, result)
        self.assertEqual(result.code, "replied")
        self.assertEqual(result.reply, expected)
        self.assertNotIn("HEARTH-REQUEST", result.reply)
        self.assertIs(result.evidence["native_completed"], True)
        self.assertEqual(result.evidence["native_source"], "agents-db")
        self.assertEqual(len(submitted), 1)
        prompt = submitted[0]["prompt"]
        self.assertIn("[via:HEARTH #501]", prompt)
        self.assertIn("先报结果和核验", prompt)
        self.assertIn("HEARTH-REQUEST-", prompt)
        # The completed journal is idempotent: a repeated delivery request reuses
        # the verified reply instead of submitting the same room message twice.
        self.assertTrue(again.ok, again)
        self.assertEqual(again.reply, result.reply)
        self.assertEqual(len(submitted), 1)

    def test_deliver_busy_is_safe_retry(self):
        FakeControl.responses = {
            "task.submit": {"ok": False, "data": None,
                            "error": {"code": "SESSION_BUSY", "message": "busy", "retryable": True}},
        }
        frames = self.run_worker([{"action": "deliver", "id": 9, "prompt": "x",
                                   "session_path": SESSION_PATH, "timeout_sec": 6}])
        receipt = frames[-1]
        self.assertFalse(receipt["ok"])
        self.assertEqual(receipt["code"], "no-engine")
        self.assertEqual(receipt["detail"], "desktop-busy")
        self.assertNotIn("evidence", receipt)  # nothing submitted: no marker on record

    def test_deliver_session_busy_only_once(self):
        FakeControl.responses = {
            "task.submit": {"ok": False, "data": None,
                            "error": {"code": "SESSION_BUSY", "message": "busy", "retryable": True}},
        }
        self.run_worker([{"action": "deliver", "id": 10, "prompt": "x",
                          "session_path": SESSION_PATH, "timeout_sec": 6}])
        submits = [c for c in FakeControl.calls if c.get("method") == "task.submit"]
        self.assertEqual(len(submits), 1)  # deterministic rejection: never retried

    def test_deliver_transport_error_is_unconfirmed(self):
        self.server.shutdown()
        self.server.server_close()
        frames = self.run_worker([{"action": "deliver", "id": 11, "prompt": "x",
                                   "session_path": SESSION_PATH, "timeout_sec": 6}])
        receipt = frames[-1]
        self.assertFalse(receipt["ok"])
        self.assertEqual(receipt["code"], "delivery-unconfirmed")
        self.assertIn("request_marker", receipt.get("evidence") or {})

    def test_deliver_idempotent_retry_same_request_id(self):
        attempts = []

        def flaky(params):
            attempts.append(params)
            if len(attempts) == 1:
                raise ConnectionResetError("boom")
            return self.ok({"task": {"task_id": "t", "state": "running"}})

        class FlakyControl(FakeControl):
            pass

        # simpler: close server after first call is overkill; instead emulate with
        # a script that fails transport once is not possible in-process. Validate
        # the retry contract at the submit level instead:
        from hearth.qwenwork_remote_worker import control_call
        FakeControl.responses = {"task.submit": flaky}
        worker = Worker(io.StringIO(), io.StringIO(), base=self.root)
        task, error = worker.submit(CONTROL_SESSION, "prompt")
        # first call raises inside the fake handler -> transport error -> retried
        self.assertIsNotNone(task)
        if len(attempts) == 2:
            self.assertEqual(attempts[0]["request_id"], attempts[1]["request_id"])
            self.assertEqual(attempts[0]["prompt"], attempts[1]["prompt"])

    def test_deliver_failure_state_is_unconfirmed_not_replied(self):
        def on_submit(params):
            return self.ok({"task": {"task_id": "task-f", "state": "running"}})

        FakeControl.responses = {
            "task.submit": on_submit,
            "task.get": self.ok({"task": {"task_id": "task-f", "state": "failed"}}),
        }
        frames = self.run_worker([{"action": "deliver", "id": 12, "prompt": "x",
                                   "session_path": SESSION_PATH, "timeout_sec": 6}])
        receipt = frames[-1]
        self.assertFalse(receipt["ok"])
        self.assertNotEqual(receipt["code"], "replied")
        self.assertIn("request_marker", (receipt.get("evidence") or {}))

    def test_deliver_failed_native_turn_fails_fast(self):
        import re
        captured = {}

        def on_submit(params):
            captured["params"] = params
            match = re.search(r"HEARTH-REQUEST-[0-9a-f]{24}", params["prompt"])
            self.assertIsNotNone(match)
            fresh = sqlite3.connect(str(self.root / "data" / "agents.db"))
            try:
                add_turn(fresh, match.group(0), "", status="failed", with_final_id=False)
            finally:
                fresh.close()
            return self.ok({"task": {"task_id": "task-db-f", "state": "running"}})

        FakeControl.responses = {
            "task.submit": on_submit,
            "task.get": self.ok({"task": {"task_id": "task-db-f", "state": "running"}}),
        }
        started = time.monotonic()
        frames = self.run_worker([{"action": "deliver", "id": 16, "prompt": "x",
                                   "session_path": SESSION_PATH, "timeout_sec": 30}])
        receipt = frames[-1]
        self.assertFalse(receipt["ok"])
        self.assertEqual(receipt["code"], "native-error")
        self.assertLess(time.monotonic() - started, 10)
        evidence = receipt.get("evidence") or {}
        self.assertIs(evidence.get("native_failed"), True)
        self.assertEqual(evidence.get("native_source"), "agents-db")
        self.assertEqual(evidence.get("native_status"), "failed")
        self.assertIn("request_marker", evidence)

    def test_failed_native_turn_releases_adapter_channel(self):
        if os.name != "nt":
            self.skipTest("QwenWork desktop adapter is Windows-only")
        from hearth.adapters.qwenwork_webview import QwenWorkWebview

        workdir = Path(self.tmp.name) / "adapter-work"
        workdir.mkdir()
        (workdir / "qwenwork-session.json").write_text(json.dumps({
            "session_path": SESSION_PATH, "last_request_marker": ""}, ensure_ascii=False),
            encoding="utf-8")
        member = SimpleNamespace(name="千问", options={
            "enabled": True, "device_name": "fixture-device", "timeout_sec": 35})
        cfg = SimpleNamespace(room_title="测试房", owner="主人", reply_timeout=90)
        adapter = QwenWorkWebview(member, cfg, workdir)
        receipt = {"ok": False, "code": "native-error",
                   "detail": "原会话任务已终止：failed",
                   "evidence": {"session_path": SESSION_PATH,
                                "request_marker": "HEARTH-REQUEST-" + "a" * 24,
                                "native_failed": True,
                                "native_status": "failed"}}
        adapter._start = Mock()
        adapter._call = Mock(side_effect=[
            {"ok": True, "code": "ready"}, receipt,
            {"ok": True, "code": "ready"}, dict(receipt),
        ])
        try:
            first = adapter.deliver({"id": 501, "mode": "task", "text": "检查额度状态",
                                     "ts": time.strftime("%Y-%m-%dT%H:%M:%S")}, [])
            second = adapter.deliver({"id": 502, "mode": "task", "text": "再试一次",
                                      "ts": time.strftime("%Y-%m-%dT%H:%M:%S")}, [])
        finally:
            adapter.close()
        self.assertEqual(first.code, "native-error")
        self.assertEqual(second.code, "native-error")
        journal = json.loads((workdir / "qwenwork-turn-501.json").read_text(encoding="utf-8"))
        self.assertEqual(journal["state"], "failed")
        self.assertEqual(adapter._call.call_count, 4)
        self.assertEqual(adapter._blocking_records(), [])

    # -- recover --------------------------------------------------------------------

    def test_recover_completed_turn(self):
        marker = "HEARTH-REQUEST-" + "c" * 24
        add_turn(self.db, marker, "回收到的正文")
        frames = self.run_worker([{"action": "recover", "id": 13, "session_path": SESSION_PATH,
                                   "request_marker": marker}])
        receipt = frames[-1]
        self.assertTrue(receipt["ok"], frames)
        self.assertEqual(receipt["reply"], "回收到的正文")
        self.assertEqual(receipt["evidence"]["request_marker"], marker)

    def test_recover_completed_turn_with_request_marker_cited_in_prose(self):
        marker = "HEARTH-REQUEST-" + "a" * 24
        add_turn(self.db, marker, "正文引用 `%s` 核对链路，结论成立" % marker)
        frames = self.run_worker([{"action": "recover", "id": 15, "session_path": SESSION_PATH,
                                   "request_marker": marker}])
        receipt = frames[-1]
        self.assertTrue(receipt["ok"], frames)
        self.assertEqual(receipt["reply"], "正文引用 `` 核对链路，结论成立")
        self.assertNotIn(marker, receipt["reply"])
        self.assertEqual(receipt["evidence"]["request_marker"], marker)

    def test_recover_missing_turn(self):
        frames = self.run_worker([{"action": "recover", "id": 14, "session_path": SESSION_PATH,
                                   "request_marker": "HEARTH-REQUEST-" + "d" * 24}])
        self.assertFalse(frames[-1]["ok"])

    # -- extraction -----------------------------------------------------------------

    def test_cut_reply_basic(self):
        nonce = "e" * 24
        markers = {"request": "HEARTH-REQUEST-" + nonce,
                   "start": "HEARTH-FINAL-START-" + nonce,
                   "end": "HEARTH-FINAL-END-" + nonce}
        body = "%s\n答案是 42\n%s" % (markers["start"], markers["end"])
        self.assertEqual(cut_reply(body, markers), "答案是 42")

    def test_cut_reply_strips_stray_marker_echo_lines(self):
        nonce = "f" * 24
        markers = {"request": "HEARTH-REQUEST-" + nonce,
                   "start": "HEARTH-FINAL-START-" + nonce,
                   "end": "HEARTH-FINAL-END-" + nonce}
        body = "%s\nOK\n%s\n%s" % (markers["start"], markers["request"], markers["end"])
        self.assertEqual(cut_reply(body, markers), "OK")

    def test_cut_reply_rejects_instruction_echo(self):
        nonce = "0" * 24
        markers = {"request": "HEARTH-REQUEST-" + nonce,
                   "start": "HEARTH-FINAL-START-" + nonce,
                   "end": "HEARTH-FINAL-END-" + nonce}
        body = ("%s, write only your actual answer, and finish it with token %s"
                % (markers["start"], markers["end"]))
        self.assertIsNone(cut_reply(body, markers))

    def test_cut_reply_rejects_marker_residue(self):
        nonce = "1" * 24
        markers = {"request": "HEARTH-REQUEST-" + nonce,
                   "start": "HEARTH-FINAL-START-" + nonce,
                   "end": "HEARTH-FINAL-END-" + nonce}
        body = "%s\n正文里混入%s尾巴\n%s" % (markers["start"], markers["start"], markers["end"])
        self.assertIsNone(cut_reply(body, markers))

    def test_read_turn_requires_completed_status(self):
        marker = "HEARTH-REQUEST-" + "2" * 24
        add_turn(self.db, marker, "x", status="streaming")
        self.assertIsNone(read_turn(self.db, CHAT, marker))

    def test_read_turn_requires_final_id(self):
        marker = "HEARTH-REQUEST-" + "3" * 24
        add_turn(self.db, marker, "x", with_final_id=False)
        self.assertIsNone(read_turn(self.db, CHAT, marker))

    def test_verified_reply_roundtrip(self):
        marker = "HEARTH-REQUEST-" + "4" * 24
        add_turn(self.db, marker, "最终答案")
        nonce = marker.replace("HEARTH-REQUEST-", "")
        markers = {"request": marker,
                   "start": "HEARTH-FINAL-START-" + nonce,
                   "end": "HEARTH-FINAL-END-" + nonce}
        reply, evidence = verified_reply(self.db, CHAT, markers, SESSION_PATH)
        self.assertEqual(reply, "最终答案")
        self.assertEqual(evidence["session_path"], SESSION_PATH)

    def test_cut_reply_request_marker_cited_in_prose_5902(self):
        # Regression for round #5902: the model cited the request nonce inside a
        # real sentence; the strict residue check rejected the finished answer
        # for 40s and the round was lost. The nonce is noise, the prose is not.
        nonce = "61b26e30332a5d0903ee680b"
        markers = {"request": "HEARTH-REQUEST-" + nonce,
                   "start": "HEARTH-FINAL-START-" + nonce,
                   "end": "HEARTH-FINAL-END-" + nonce}
        body = (markers["start"] + "\n正文含 `" + markers["request"]
                + "` 已核对，结论是成立\n" + markers["end"])
        reply = cut_reply(body, markers)
        self.assertEqual(reply, "正文含 `` 已核对，结论是成立")
        self.assertNotIn("HEARTH-REQUEST", reply)

    def test_cut_reply_still_rejects_structural_residue(self):
        nonce = "9" * 24
        markers = {"request": "HEARTH-REQUEST-" + nonce,
                   "start": "HEARTH-FINAL-START-" + nonce,
                   "end": "HEARTH-FINAL-END-" + nonce}
        residue = {
            "start": "start the answer with token " + markers["start"],
            "end": "finish it with token " + markers["end"],
        }
        for label, fragment in residue.items():
            with self.subTest(marker=label):
                body = (markers["start"] + "\n正文引用了 " + fragment
                        + "\n" + markers["end"])
                self.assertIsNone(cut_reply(body, markers))

    # -- native evidence ------------------------------------------------------------

    def test_native_completed_in_db(self):
        marker = "HEARTH-REQUEST-" + "5" * 24
        add_turn(self.db, marker, "正文")
        db_file = str(self.root / "data" / "agents.db")
        self.db.close()
        try:
            found = completed_in_db(SESSION_PATH, marker, db_file)
        finally:
            self.db = sqlite3.connect(str(self.root / "data" / "agents.db"))
        self.assertIsNotNone(found)
        self.assertTrue(found["native_completed"])
        self.assertEqual(found["native_source"], "agents-db")

    def test_native_db_rejects_wrong_marker(self):
        marker = "HEARTH-REQUEST-" + "6" * 24
        add_turn(self.db, marker, "正文")
        db_file = str(self.root / "data" / "agents.db")
        self.db.close()
        try:
            found = completed_in_db(SESSION_PATH, "HEARTH-REQUEST-" + "7" * 24, db_file)
        finally:
            self.db = sqlite3.connect(str(self.root / "data" / "agents.db"))
        self.assertIsNone(found)

    def test_native_db_rejects_foreign_chat(self):
        marker = "HEARTH-REQUEST-" + "8" * 24
        add_turn(self.db, marker, "正文")
        db_file = str(self.root / "data" / "agents.db")
        self.db.close()
        try:
            found = completed_in_db("/app/chat/" + "0" * 8 + "-0000-0000-0000-000000000000",
                                    marker, db_file)
        finally:
            self.db = sqlite3.connect(str(self.root / "data" / "agents.db"))
        self.assertIsNone(found)

    # -- misc -------------------------------------------------------------------------

    def test_resolve_control_session(self):
        self.assertEqual(resolve_control_session(CHAT, self.root), CONTROL_SESSION)
        self.assertIsNone(resolve_control_session("0" * 36, self.root))


if __name__ == "__main__":
    unittest.main()
