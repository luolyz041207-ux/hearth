"""DSH self-post evidence: find the session turn that received a room message."""

import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from hearth.adapters.dsh_bridge import DshBridge  # noqa: E402
from hearth.adapters.dsh_evidence import digest, inspect_events, inspect_log, reply_receipt, request_marker  # noqa: E402
from hearth.config import Config, Member  # noqa: E402
from hearth.server import Conflict, FileRejected, Room, make_handler  # noqa: E402

TOKEN = "a" * 32


def capture(receipt, token=TOKEN, turn=7, start=41):
    def event(kind, offset, **fields):
        return {"type": kind, "seq": start + offset, "data": {"turn": turn, **fields}}

    response = {"ok": True, "id": receipt["reply"], "dsh_receipt": receipt}
    return [
        event("turn/start", 0),
        event("user/message", 1, source={"kind": "user", "rpcId": "bridge-id"},
              content=[{"type": "text", "text": request_marker(token) + "\nrequest"}]),
        event("tool/call", 2, callId="call", step=2),
        dict(event("tool/result", 3, step=2, message={"role": "tool", "toolCallId": "call", "isError": False,
                   "content": [{"type": "text", "text": "Output:\n" + json.dumps(response)}]}),
             sourceEventSeqs=[start + 2]),
        event("turn/end", 4),
    ]


def projection(path, turns):
    path.write_text(json.dumps({"version": 1, "record": {"rows": {
        "turnOutline": {"val": {"turns": turns}}
    }}}), encoding="utf-8")


class DshEvidenceTest(unittest.TestCase):
    def test_find_turn_by_room_message_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "cache.json"
            projection(cache, [
                {"turn": 4, "seq": 9, "prompt": "[via:HEARTH #41] 别的", "response": "x"},
                {"turn": 5, "seq": 12, "prompt": "[via:HEARTH #42] 这是群聊", "response": "已发（Hearth #43）"},
                {"turn": 6, "seq": 13, "prompt": "quoted [via:HEARTH #42]"},
                {"turn": 7, "seq": 14, "prompt": request_marker(TOKEN) + " [via:HEARTH #99] 已归一化",
                 "response": "即使预览等于正文也不是正文核验"},
            ])
            member = SimpleNamespace(name="团子", options={"bridge": "bridge.mjs", "session": "s", "projcache": str(cache)})
            adapter = DshBridge(member, None, Path(tmp) / "agent")
            self.assertEqual(adapter.find_turn(42)["turn"], 5)
            self.assertIsNone(adapter.find_turn(99))
            self.assertEqual(adapter.find_turn(99, TOKEN)["turn"], 7)
            self.assertIsNone(adapter.find_turn(99, "b" * 32))

    def test_bridge_acceptance_is_not_native_session_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = Path(tmp) / "bridge.mjs"
            bridge.write_text("", encoding="utf-8")
            member = SimpleNamespace(name="团子", options={"bridge": str(bridge), "session": "s"})
            adapter = DshBridge(member, SimpleNamespace(room_title="家", owner="主人"), Path(tmp) / "agent")
            adapter._bridge = Mock(return_value=(0, "accepted=true"))
            adapter.compose = Mock(return_value="hello")
            adapter.find_turn = Mock(return_value=None)
            result = adapter.deliver({"id": 42, "text": "hi"}, [])
            self.assertEqual(result.code, "accepted-unverified")
            self.assertIn("尚未核对", result.detail)
            adapter.find_turn.return_value = {"turn": 5}
            self.assertEqual(adapter.deliver({"id": 43, "text": "hi"}, []).code, "delivered")
            adapter.deliver({"id": 44, "text": "hi", "dsh_request": TOKEN}, [])
            sent_prompt = adapter._bridge.call_args.args[-1]
            self.assertTrue(sent_prompt.startswith(request_marker(TOKEN) + "\n"))
            adapter.find_turn.assert_called_with(44, TOKEN)

    def test_multiframe_native_receipt_verifies_long_body_without_preview(self):
        try:
            import zstandard
        except ImportError:
            self.skipTest("native log decoder not installed")
        body = "first line\n" * 280 + "tail"
        self.assertGreater(len(body), 3000)
        receipt = reply_receipt(42, {"id": 43, "text": body}, "commit-nonce")
        events = capture(receipt)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "session.v4.jsonl.zstd"
            compressor = zstandard.ZstdCompressor()
            rows = [{"type": "session", "version": 4, "id": "test-session"}, *events]
            path.write_bytes(b"".join(compressor.compress(json.dumps(row).encode() + b"\n") for row in rows))
            proof = inspect_log(path, "test-session", TOKEN, receipt)
            self.assertIsNone(inspect_log(path, "other-session", TOKEN, receipt))
        self.assertEqual(proof, {"turn": 7, "seq": 41, "native_request": 42, "native_request_id": "bridge-id",
                                 "native_call": 43, "native_result": 44, "contains_reply": True})
        other_body = dict(receipt, sha256=digest(body[:-1] + "!"))
        self.assertFalse(inspect_events(events, TOKEN, other_body)["contains_reply"])
        for field, wrong in (("request", 99), ("reply", 99), ("nonce", "0" * 32)):
            wrong_receipt = dict(receipt, **{field: wrong})
            self.assertFalse(inspect_events(events, TOKEN, wrong_receipt)["contains_reply"], field)

    def test_missing_zstandard_and_clipped_luring_preview_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            member = Member("Fish", "F", "#888", "dsh_bridge", {
                "bridge": "unused.mjs", "session": "test-session", "projcache": str(home / "projection.json"),
                "native_log": str(home / "missing.zstd"),
            })
            cfg = Config("127.0.0.1", 0, "dsh-test", "Test", "", "Owner", 60, 0, "", home, [member])
            room = Room(cfg)
            adapter = room.adapters["Fish"]
            rid = room.owner_say("@Fish original", "task")["id"]
            token = room._bind_dsh(rid, "Fish", adapter)
            body = "exact body prefix " + "x" * 200
            with patch.object(room, "_dsh_evidence"):
                item = room.member_say("Fish", body, rid, "self", dsh_request=token)
            # This preview is exactly the sort of truncated assistant prose that must not upgrade body evidence.
            preview = (body[:24] + f" … 已发（Hearth #{item['id']}）")[:120]
            projection(home / "projection.json", [{"turn": 7, "seq": 41, "prompt": request_marker(token),
                       "response": preview}])
            with patch("hearth.adapters.dsh_evidence.zstandard", None):
                room._dsh_evidence("Fish", adapter, item, token, item["dsh_receipt"], attempts=1)
            proof = room.store.find(lambda m: m.get("ref") == item["id"])
            self.assertTrue(proof["request_confirmed"])
            self.assertEqual(proof["body_status"], "unverified")
            self.assertEqual(proof["body_status_reason"], "native-decoder-unavailable")
            self.assertEqual(proof["native_decoder"], "unavailable")
            self.assertNotIn("contains_reply", proof)
            self.assertIn("原请求已核对", proof["text"])

    def test_api_returns_exact_receipt_once_without_persisting_token_or_nonce(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            member = Member("Fish", "F", "#888", "dsh_bridge", {
                "bridge": "unused.mjs", "session": "test-session", "projcache": str(home / "projection.json"),
                "native_log": str(home / "missing.zstd"),
            })
            cfg = Config("127.0.0.1", 0, "dsh-test", "Test", "", "Owner", 60, 0, "", home, [member])
            room = Room(cfg)
            rid = room.owner_say("@Fish original", "task")["id"]
            token = room._bind_dsh(rid, "Fish", room.adapters["Fish"])
            httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(room))
            httpd.daemon_threads = True
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            url = f"http://127.0.0.1:{httpd.server_address[1]}/api/post"

            def post(body):
                req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST",
                                             headers={"Content-Type": "application/json"})
                try:
                    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=5) as res:
                        return res.status, json.loads(res.read())
                except urllib.error.HTTPError as exc:
                    return exc.code, json.loads(exc.read())

            try:
                too_long, _ = post({"from": "Fish", "kind": "say", "reply_to": rid,
                                    "dsh_request": token, "text": "x" * 4001})
                self.assertEqual(too_long, 422)
                body = "exact api body" + "x" * 100
                with patch.object(room, "_dsh_evidence"):
                    status, response = post({"from": "Fish", "kind": "say", "reply_to": rid,
                                             "dsh_request": token, "text": body})
                self.assertEqual(status, 200)
                self.assertTrue(response["ok"])
                receipt = response["dsh_receipt"]
                self.assertEqual((receipt["request"], receipt["reply"]), (rid, response["id"]))
                self.assertEqual(receipt["sha256"], digest(body))
                self.assertRegex(receipt["nonce"], r"^[0-9a-f]{32}$")
                duplicate, _ = post({"from": "Fish", "kind": "say", "reply_to": rid,
                                     "dsh_request": token, "text": body})
                self.assertEqual(duplicate, 409)
                ledger = json.dumps(room.store.after(0), ensure_ascii=False)
                self.assertNotIn(token, ledger)
                self.assertNotIn(receipt["nonce"], ledger)
            finally:
                httpd.shutdown()
                httpd.server_close()

    def test_wrong_turn_wrong_call_and_ambiguous_delivery_do_not_verify(self):
        receipt = reply_receipt(42, {"id": 43, "text": "body"}, "commit-nonce")
        events = capture(receipt)
        wrong_turn = capture(receipt, token="b" * 32, turn=8, start=50)
        self.assertFalse(inspect_events(events[:2] + events[-1:] + wrong_turn, TOKEN, receipt)["contains_reply"])
        self.assertIsNone(inspect_events(events + capture(receipt, turn=8, start=50), TOKEN, receipt))
        self.assertFalse(inspect_events(events[:-1], TOKEN, receipt)["contains_reply"])
        self.assertFalse(inspect_events(events[:2] + events[3:], TOKEN, receipt)["contains_reply"])
        mixed = events[:2] + [wrong_turn[1]] + events[2:]
        self.assertIsNone(inspect_events(mixed, TOKEN, receipt))

    def test_late_reply_requires_original_binding_and_is_only_committed_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            member = Member("Fish", "F", "#888", "dsh_bridge", {
                "bridge": "unused.mjs", "session": "test-session", "projcache": str(home / "projection.json"),
                "native_log": str(home / "missing.zstd"),
            })
            cfg = Config("127.0.0.1", 0, "dsh-test", "Test", "", "Owner", 60, 0, "", home, [member])
            room = Room(cfg)
            adapter = room.adapters["Fish"]
            first = room.owner_say("@Fish original", "task")["id"]
            token = room._bind_dsh(first, "Fish", adapter)
            self.assertIsNone(room._bind_dsh(first, "Fish", adapter))
            room._timeout(first, "Fish")
            self.assertIn(first, room.closed)
            second = room.owner_say("@Fish next", "task")["id"]
            next_token = room._bind_dsh(second, "Fish", adapter)
            projection(home / "projection.json", [{"turn": 7, "seq": 41, "prompt": request_marker(token),
                       "response": "prefix of an unreliable 120-character preview"}])
            for rid, supplied in [(first, None), (second, token), (first, next_token), (999, token)]:
                with self.assertRaises(Conflict):
                    room.member_say("Fish", "misbound", rid, "self", dsh_request=supplied)
            with self.assertRaises(FileRejected):
                room.member_say("Fish", "x" * 4001, first, "self", dsh_request=token)

            def post_once():
                try:
                    return room.member_say("Fish", "prefix of an unreliable 120-character preview" * 40,
                                           first, "self", dsh_request=token)
                except Conflict:
                    return None

            with patch.object(room, "_dsh_evidence") as audit:
                with ThreadPoolExecutor(max_workers=2) as pool:
                    accepted = [result for result in pool.map(lambda _: post_once(), range(2)) if result]
            self.assertEqual(len(accepted), 1)
            item = accepted[0]
            self.assertEqual(item["dsh_receipt"]["sha256"], digest(item["text"]))
            self.assertEqual(item["reply_to"], first)
            self.assertTrue(item["dsh_late"])
            self.assertEqual(room.rounds[first]["Fish"], "noreply")
            room._dsh_evidence("Fish", adapter, item, token, item["dsh_receipt"], attempts=1)
            proof = room.store.find(lambda m: m.get("ref") == item["id"])
            self.assertTrue(proof["request_confirmed"])
            self.assertEqual(proof["body_status"], "unverified")
            self.assertNotIn("contains_reply", proof)
            self.assertNotIn("dsh_receipt", room.store.find(lambda m: m["id"] == item["id"]))
            self.assertEqual(room.rounds[second]["Fish"], "sending")
            self.assertEqual(sum(m.get("code") == "round-closed" for m in room.store.after(first)), 1)
            self.assertEqual(sum(m.get("kind") == "say" and m.get("reply_to") == first
                                 for m in room.store.after(first)), 1)
            reopened = Room(cfg)
            with self.assertRaises(Conflict):
                reopened.member_say("Fish", "duplicate after reload", first, "self", dsh_request=token)
            reopened._resume()
            self.assertTrue(reopened.lanes["Fish"].empty())
            self.assertEqual(reopened.rounds[second]["Fish"], "unconfirmed")

if __name__ == "__main__":
    unittest.main()
