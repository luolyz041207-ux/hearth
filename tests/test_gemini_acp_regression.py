"""Gemini 席位视角的 ACP 回归：真房间 + 真 ACP 解析环路，stdio 对端是合成桩。

覆盖 #5912/#5920 复盘确认的四件事和一个已知限制：
- 三席并发、相同 JSON-RPC id 在各自独立管道上互不串席；
- 同一 stdio 流里外来 sessionId 的正文/工具动态不得记进 Gemini；
- 房间先超时、ACP 后完成时原请求只补回一次（RPC 层和房间回调层都去重）；
- ACP 自身超时后迟到字节不会自动回群，没有重发也没有假恢复；
- 反例保持：这一轮没有正文时房间不代写、不编造（对应 sample_missing.txt 反例）；
- 同一 session 内中途 chunk 与最终 chunk 无法可靠拆分（行为探针，不是修复）。

不连真实 Gemini/ACP 会话，不起子进程，不碰生产。
"""

import hashlib
import json
import queue
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from hearth.adapters import devin_acp  # noqa: E402
from hearth.config import Config, Member  # noqa: E402
from hearth.guard import CodeGuard  # noqa: E402
from hearth.server import Room  # noqa: E402


GEMINI, CLAUDE, DEVIN = "米粒", "Claude", "Devin"
MODELS = {
    GEMINI: ("gemini-3-8-flash-medium", "gemini-3-8-flash-medium"),
    CLAUDE: ("claude-haiku-5-5-medium", "claude-haiku-5-5-medium"),
    DEVIN: ("", "gpt-5-4-mini-low"),
}


class Peer:
    """合成 stdio 对端：write 收帧、readline 发帧，不连账号也不起子进程。"""

    def __init__(self, link, seat, pid):
        self.link, self.seat, self.pid = link, seat, pid
        self.sid = f"fixture-{seat}-{link.tag or 'task'}"
        self.stdin = self.stdout = self
        self.rx = queue.Queue()
        self.prompts = queue.Queue()
        self.prompt_count = 0
        self.killed = False
        self.eof = False
        self.reader = threading.Thread(target=link._read, daemon=True)

    def poll(self):
        return 0 if self.killed else None

    def readline(self):
        return self.rx.get(timeout=15)

    def flush(self):
        pass

    def write(self, wire):
        obj = json.loads(wire)
        method = obj["method"]
        if method in {"session/new", "session/load"}:
            self.frame(id=obj["id"], result={"sessionId": self.sid})
        elif method == "session/prompt":
            self.prompt_count += 1
            self.prompts.put(obj)
        else:
            raise AssertionError(method)

    def frame(self, **obj):
        self.rx.put((json.dumps({"jsonrpc": "2.0", **obj}) + "\n").encode())

    def update(self, event, *, session=None, **payload):
        self.frame(method="session/update", params={
            "sessionId": session or self.sid, "update": {"sessionUpdate": event, **payload},
        })

    def text(self, text, kind="agent_message_chunk", session=None):
        self.update(kind, session=session, content={"type": "text", "text": text})

    def end(self, request):
        self.frame(id=request["id"], result={"stopReason": "end_turn"})

    def finish_stream(self):
        if not self.eof:
            self.eof = True
            self.rx.put(b"")
            self.reader.join(3)
            assert not self.reader.is_alive()


class GeminiAcpRegression(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix=self._testMethodName + "-"))
        self.addCleanup(self.keep_fixture_only_on_failure)
        self.peers = queue.Queue()
        self.all_peers = []
        binary = str(Path(sys.executable).resolve())
        members = [Member(name, "fixture", "#888", "devin_acp", {
            "binary": binary, "model_acp": task, "chat_model_acp": chat,
        }) for name, (task, chat) in MODELS.items()]
        cfg = Config("127.0.0.1", 0, "fixture", "Offline fixture", "", "Owner",
                     10, 3, "", self.root, members)
        self.room = Room(cfg)
        code_root = self.root / "guard-root"
        code_root.mkdir()
        (self.root / "code-approval").mkdir()
        self.room.guard = CodeGuard(code_root, self.root)
        self.addCleanup(self.finish_streams)
        self.enterContext(patch.object(devin_acp, "desktop_auth", return_value=("fake-auth", "")))
        self.enterContext(patch.object(devin_acp._Link, "start", autospec=True, side_effect=self.start_peer))
        self.enterContext(patch.object(devin_acp.subprocess, "run", side_effect=self.kill_peer))
        self.room.start(background=False)

    def keep_fixture_only_on_failure(self):
        # 失败时保留 fixture.jsonl 时间线现场；通过则清理临时目录。
        if getattr(self._outcome, "success", True):
            shutil.rmtree(self.root, ignore_errors=True)
        else:
            print(f"fixture kept: {self.root / 'fixture.jsonl'}")

    def start_peer(self, link):
        peer = Peer(link, link.workdir.name, id(link))
        link.proc = peer
        self.all_peers.append(peer)
        peer.reader.start()
        self.peers.put(peer)
        return {}

    def kill_peer(self, argv, **kwargs):
        assert argv[0] == "taskkill"
        peer, = (p for p in self.all_peers if str(p.pid) == argv[2])
        peer.killed = True

    def finish_streams(self):
        for peer in self.all_peers:
            peer.finish_stream()

    def submit(self, seat, tag, mode="task", timeout=None):
        item = self.room.emit({"kind": "say", "from": "Owner", "text": tag,
                               "members": [seat], "mode": mode})
        self.room._enqueue(item, [seat], timeout=timeout)
        return item["id"]

    def wait_for(self, fn):
        until = time.monotonic() + 5
        while time.monotonic() < until:
            hit = fn()
            if hit:
                return hit
            time.sleep(0.01)
        self.fail(f"timed out: {self.root / 'fixture.jsonl'}")

    def reply_rows(self, rid):
        return [m for m in self.room.store.after(rid)
                if m.get("reply_to") == rid and m["kind"] == "say"]

    def assert_reply(self, rid, seat, peer, text):
        row, = self.wait_for(lambda: self.reply_rows(rid))
        self.assertEqual((row["from"], row["reply_to"], row["via"], row["text"]),
                         (seat, rid, "devin_acp", text))
        proof = row["evidence"]
        self.assertEqual((proof["session_id"], proof["stop_reason"], proof["reply_sha256"]),
                         (peer.sid, "end_turn", hashlib.sha256(text.encode()).hexdigest()))

    def test_three_seats_task_and_chat(self):
        dirs, session_ids = set(), set()
        for mode, ix in (("task", 0), ("chat", 1)):
            requests = {seat: self.submit(seat, f"request-{mode}-{seat}", mode) for seat in MODELS}
            peers = [self.peers.get(timeout=5) for _ in MODELS]
            self.assertEqual({p.seat for p in peers}, set(MODELS))
            pending = []
            for peer in peers:
                rid = requests[peer.seat]
                prompt = peer.prompts.get(timeout=5)
                self.assertEqual(prompt["id"], 2)  # Identical JSON-RPC ids on independent pipes.
                self.assertEqual(prompt["params"]["sessionId"], peer.sid)
                content, = prompt["params"]["prompt"]
                self.assertTrue(content["text"].startswith(f"[via:HEARTH #{rid}]"))
                self.assertIn(f"\nOwner刚刚说：request-{mode}-{peer.seat}\n", content["text"])
                model = MODELS[peer.seat][ix]
                self.assertEqual(peer.link.extra_args, ["--model", model] if model else [])
                filename = "chat_session.txt" if mode == "chat" else "session.txt"
                self.assertEqual((peer.link.workdir / filename).read_text(encoding="utf-8"), peer.sid)
                dirs.add(peer.link.workdir)
                session_ids.add(peer.sid)
                pending.append((peer, rid, prompt))
                peer.text("thought-not-for-room", "agent_thought_chunk")
                peer.update("tool_call", toolCallId="same-id", kind="read", title="tool-not-for-room")
                peer.text(f"result-{mode}-")
            for peer, rid, prompt in reversed(pending):
                peer.text(peer.seat)
                peer.end(prompt)
                self.assert_reply(rid, peer.seat, peer, f"result-{mode}-{peer.seat}")
                progress = [m for m in self.room.store.after(rid) if m.get("reply_to") == rid
                            and m.get("kind") == "progress"]
                self.assertEqual([m["stage"] for m in progress], ["start", "read"] if ix == 0 else [])
                self.assertTrue(all(m["seat"] == peer.seat for m in progress))
            self.assertTrue(all(peer.prompt_count == 1 for peer in peers))
        self.assertEqual((len(dirs), len(session_ids)), (3, 6))

    def test_room_timeout_then_original_prompt_completes_once(self):
        rid = self.submit(GEMINI, "recoverable", timeout=0.6)
        peer = self.peers.get(timeout=5)
        prompt = peer.prompts.get(timeout=5)
        self.wait_for(lambda: rid in self.room.closed)
        self.assertEqual(self.room.rounds[rid][GEMINI], "noreply")
        self.assertEqual(self.reply_rows(rid), [])
        peer.text("late original")
        peer.end(prompt)
        peer.end(prompt)
        self.assert_reply(rid, GEMINI, peer, "late original")
        # Replay the room's own late callback too, so deduplication isn't just RPC-level.
        self.room.adapters[GEMINI].late({"id": rid}, "duplicate")
        self.assertEqual(len(self.reply_rows(rid)), 1)
        self.assertEqual(peer.prompt_count, 1)
        self.assertEqual(self.room.rounds[rid][GEMINI], "replied")
        self.assertEqual(sum(m.get("code") == "round-closed" and m.get("reply_to") == rid
                             for m in self.room.store.after(rid)), 1)

    def test_room_and_adapter_timeout_loses_old_stream_without_replay(self):
        adapter = self.room.adapters[GEMINI]
        adapter.timeout = 1.8
        rid = self.submit(GEMINI, "too late", timeout=0.6)
        peer = self.peers.get(timeout=5)
        prompt = peer.prompts.get(timeout=5)
        self.wait_for(lambda: rid in self.room.closed)
        self.assertFalse(peer.killed)
        self.wait_for(lambda: peer.killed and GEMINI not in self.room.inflight)
        self.assertIsNone(adapter.link)
        self.assertFalse(any(hasattr(adapter, n) for n in ("recover_delivery", "recover_unconfirmed")))
        # Even queued tail bytes from the old process cannot complete the removed waiter.
        peer.text("too late for adapter")
        peer.end(prompt)
        peer.finish_stream()
        self.assertEqual(self.reply_rows(rid), [])
        self.assertEqual(self.room.rounds[rid][GEMINI], "noreply")
        self.assertEqual((len(self.all_peers), peer.prompt_count), (1, 1))

    def test_foreign_session_update_on_gemini_pipe(self):
        rid = self.submit(GEMINI, "foreign-session fault injection")
        peer = self.peers.get(timeout=5)
        prompt = peer.prompts.get(timeout=5)
        peer.text("foreign text", session="fixture-Claude-task")
        peer.update("tool_call", session="fixture-Claude-task",
                    toolCallId="foreign", kind="execute", title="foreign-tool")
        peer.text("Gemini only")
        peer.end(prompt)
        self.assert_reply(rid, GEMINI, peer, "Gemini only")
        self.assertNotIn("foreign", peer.link.tool_calls)
        self.assertFalse(any(m.get("stage") == "execute" for m in self.room.store.after(rid)))

    def test_missing_spoken_output_is_not_fabricated(self):
        # 缺失样本反例：这一轮没有正文时房间不代写。对应 #5912 里 sample_missing.txt
        # 真的不存在、原生链如实记录 not found——没人替 Gemini 编一份出来。
        rid = self.submit(GEMINI, "turn without spoken text", timeout=0.6)
        peer = self.peers.get(timeout=5)
        prompt = peer.prompts.get(timeout=5)
        peer.text("thought only, never spoken", "agent_thought_chunk")
        peer.update("tool_call", toolCallId="read-missing", kind="read", title="sample_missing.txt")
        peer.end(prompt)
        seat = self.wait_for(lambda: next((m for m in self.room.store.after(rid)
                                           if m.get("reply_to") == rid and m.get("seat") == GEMINI
                                           and m.get("state") == "delivered"), None))
        self.assertIn("没有可搬运的正文", seat["text"])
        self.assertEqual(self.reply_rows(rid), [])
        self.wait_for(lambda: rid in self.room.closed)
        self.assertEqual(self.room.rounds[rid][GEMINI], "noreply")
        self.assertEqual(self.reply_rows(rid), [])
        self.assertEqual(peer.prompt_count, 1)

    def test_same_session_intermediate_spoken_text_is_not_distinguished(self):
        # 已知限制的行为探针：同一 session 内中途 chunk 和最终 chunk 都会被拼进正文，
        # 适配器无法可靠拆分「开场白」和「终稿」。不要用启发式假修复，先如实记录。
        rid = self.submit(GEMINI, "intermediate spoken text probe")
        peer = self.peers.get(timeout=5)
        prompt = peer.prompts.get(timeout=5)
        peer.text("spoken preamble\n")
        peer.update("tool_call", toolCallId="read", kind="read")
        peer.text("final body")
        peer.end(prompt)
        self.assert_reply(rid, GEMINI, peer, "spoken preamble\nfinal body")


if __name__ == "__main__":
    unittest.main(verbosity=2)
