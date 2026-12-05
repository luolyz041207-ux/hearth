"""端到端测试：在随机端口起一个真房间，用演示成员走完整的一轮。运行：python -m unittest -v"""

import base64
import json
import queue
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from dataclasses import replace
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from hearth.config import Config, Member  # noqa: E402
from hearth.adapters import Result  # noqa: E402
from hearth.server import Conflict, FileRejected, Room, make_handler  # noqa: E402
from hearth.guard import CodeGuard  # noqa: E402
from hearth.store import Store  # noqa: E402

NOPROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class RoomTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = Config(host="127.0.0.1", port=0, room_id="family", room_title="测试房间", room_subtitle="", owner="主人",
                          reply_timeout=1, context_messages=6, post_token="", data_dir=Path(self.tmp.name),
                          members=[Member("回声", "回", "#888", "echo"), Member("安静", "静", "#888", "silent")])
        self.room = Room(self.cfg)
        # Tests must not snapshot the live repository while another session edits it.
        code_root = Path(self.tmp.name) / "code-root"
        code_root.mkdir()
        (Path(self.tmp.name) / "code-approval").mkdir()
        self.room.guard = CodeGuard(code_root, self.cfg.data_dir)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.room))
        self.httpd.daemon_threads = True
        self.room.start()
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.tmp.cleanup()

    def call(self, path, body=None, headers=None):
        req = urllib.request.Request(self.base + path, method="POST" if body is not None else "GET",
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json", **(headers or {})})
        try:
            with NOPROXY.open(req, timeout=5) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def wait_for(self, pred, seconds=5):
        end = time.time() + seconds
        while time.time() < end:
            hit = [m for m in self.room.store.messages if pred(m)]
            if hit:
                return hit[0]
            time.sleep(0.05)
        self.fail("等不到预期的消息")

    def test_messages_page_returns_older_slices_in_order(self):
        for i in range(7):
            self.room.emit({"from": "system", "kind": "system", "text": f"m{i}"})
        latest = self.call("/api/messages?before=99999&limit=3")[1]["messages"]
        self.assertEqual([m["text"] for m in latest], ["m4", "m5", "m6"])
        older = self.call(f"/api/messages?before={latest[0]['id']}&limit=3")[1]["messages"]
        self.assertEqual([m["text"] for m in older], ["m1", "m2", "m3"])
        self.assertEqual(self.call("/api/messages?before=abc")[0], 400)

    def test_slow_stream_is_disconnected_without_losing_persisted_messages(self):
        stalled = queue.Queue(maxsize=1)
        self.room.listeners.add(stalled)
        first = self.room.emit({"from": "system", "kind": "system", "text": "first"})
        second = self.room.emit({"from": "system", "kind": "system", "text": "second"})
        self.assertNotIn(stalled, self.room.listeners)
        self.assertIsNone(stalled.get_nowait())
        self.assertEqual(self.room.store.find(lambda m: m["id"] == first["id"])["text"], "first")
        self.assertEqual(self.room.store.find(lambda m: m["id"] == second["id"])["text"], "second")

    def test_stream_connection_limit_does_not_start_another_stream(self):
        for _ in range(16):
            self.room.listeners.add(queue.Queue())
        code, result = self.call("/api/stream")
        self.assertEqual(code, 503)
        self.assertEqual(len(self.room.listeners), 16)

    def test_full_round(self):
        code, res = self.call("/api/master", {"text": "晚上好"})
        self.assertEqual(code, 200)
        rid = res["id"]
        self.assertEqual(self.room.store.find(lambda m: m["id"] == rid)["members"], ["回声", "安静"])
        echo = self.wait_for(lambda m: m.get("from") == "回声" and m.get("reply_to") == rid)
        self.assertEqual(echo["via"], "echo")
        delivered = self.wait_for(lambda m: m.get("seat") == "安静" and m.get("state") == "delivered")
        self.assertEqual(delivered["reply_to"], rid)
        self.wait_for(lambda m: m.get("seat") == "安静" and m.get("state") == "noreply", 4)
        closed = self.wait_for(lambda m: m.get("code") == "round-closed")
        self.assertIn("1/2 位已回复", closed["text"])

    def test_owner_authorized_member_invite_starts_bounded_collaboration(self):
        self.room.adapters["回声"].deliver = Mock(return_value=Result(True, "delivered", "waiting"))
        original = self.room.owner_say("@回声 请和安静一起处理任务", "task")
        self.room.member_say("回声", "@安静 一起处理这个任务", original["id"], "echo")
        delegated = self.wait_for(lambda m: m.get("delegated_from") == original["id"])
        self.assertEqual(delegated["members"], ["回声", "安静"])
        self.assertEqual(delegated["round_limit"], 3)
        self.assertIn("主人原交办", self.room._discussion_context(delegated["id"], delegated["id"]))
        self.assertEqual(self.room.threads[delegated["id"]]["root"], delegated["id"])

    def test_member_invite_requires_direct_owner_intent_and_cannot_cascade(self):
        self.room.adapters["回声"].deliver = Mock(return_value=Result(True, "delivered", "waiting"))
        plain = self.room.owner_say("@回声 你好", "chat")
        self.room.member_say("回声", "@安静 一起讨论", plain["id"], "echo")
        self.assertFalse(any(m.get("delegated") for m in self.room.store.after(0)))
        invited = self.room.owner_say("@回声 邀请安静讨论天气", "chat")
        self.assertFalse(invited.get("discuss"))
        self.room.member_say("回声", "@安静 一起讨论天气", invited["id"], "echo")
        delegated = self.wait_for(lambda m: m.get("delegated_from") == invited["id"])
        self.room.member_say("回声", "@安静 再次讨论", delegated["id"], "echo")
        self.assertEqual(len([m for m in self.room.store.after(0) if m.get("delegated")]), 1)

    def test_unverified_self_post_does_not_delegate(self):
        self.room.adapters["回声"].deliver = Mock(return_value=Result(True, "delivered", "waiting"))
        original = self.room.owner_say("@回声 和安静一起处理", "task")
        self.room.member_say("回声", "@安静 一起处理", original["id"], "self")
        self.assertFalse(any(m.get("delegated") for m in self.room.store.after(0)))

    def test_verified_member_chat_mention_starts_reciprocal_temporary_chat(self):
        self.room.adapters["回声"].deliver = Mock(return_value=Result(True, "delivered", "waiting"))
        original = self.room.owner_say("@回声 名字叫错了，请再说一次", "chat")
        reply = self.room.member_say("回声", "@安静 这次叫对了，来聊一句", original["id"], "echo")
        ping = self.wait_for(lambda m: m.get("peer_source") == original["id"])
        self.assertEqual(ping["members"], ["安静"])
        self.assertEqual(ping["peer_from"], "回声")
        self.assertEqual(ping["reply_to"], reply["id"])
        self.assertEqual(ping["mode"], "chat")
        self.assertEqual(ping["peer_round"], 1)
        self.assertIn("本轮发言者：@回声", ping["texts"]["安静"])
        prompt = self.room.adapters["安静"].compose(ping, [])
        self.assertIn("群友回声刚刚点名你", prompt)
        self.assertNotIn("主人刚刚说", prompt)
        self.room.member_say("安静", "@回声 换你接", ping["id"], "silent")
        follow = self.wait_for(lambda m: m.get("peer_parent") == ping["id"])
        self.assertEqual(follow["members"], ["回声"])
        self.assertEqual(follow["peer_round"], 2)
        self.assertEqual(follow["peer_root"], ping["id"])

    def test_peer_chat_stops_at_ten_replies_or_when_a_member_does_not_mention_back(self):
        self.room.adapters["回声"].deliver = Mock(return_value=Result(True, "delivered", "waiting"))
        original = self.room.owner_say("@回声 和安静聊聊", "chat")
        self.assertFalse(original.get("discuss"))
        self.room.member_say("回声", "@安静 你好", original["id"], "echo")
        ping = self.wait_for(lambda m: m.get("peer_source") == original["id"])
        for n in range(2, 11):
            sender = ping["members"][0]
            target = ping["peer_from"]
            self.room.member_say(sender, f"@{target} 第{n}轮", ping["id"], self.room.adapters[sender].kind)
            ping = self.wait_for(lambda m: m.get("peer_parent") == ping["id"])
            self.assertEqual(ping["peer_round"], n)
        self.room.member_say(ping["members"][0], f"@{ping['peer_from']} 再聊", ping["id"],
                             self.room.adapters[ping["members"][0]].kind)
        self.assertEqual(len([m for m in self.room.store.after(0) if m.get("peer_ping")]), 10)
        self.assertTrue(any(m.get("code") == "peer-round-closed" for m in self.room.store.after(0)))
        other = self.room.owner_say("@回声 和安静聊聊", "chat")
        self.room.member_say("回声", "@安静 你好", other["id"], "echo")
        stop = self.wait_for(lambda m: m.get("peer_source") == other["id"])
        self.room.member_say("安静", "到这儿就好", stop["id"], "silent")
        self.assertFalse(any(m.get("peer_parent") == stop["id"] for m in self.room.store.after(0)))

    def test_peer_reply_cannot_mention_a_third_member(self):
        self.room.adapters["回声"].deliver = Mock(return_value=Result(True, "delivered", "waiting"))
        original = self.room.owner_say("@回声 聊聊", "chat")
        self.room.member_say("回声", "@安静 你好", original["id"], "echo")
        ping = self.wait_for(lambda m: m.get("peer_source") == original["id"])
        self.room.member_say("安静", "@回声 @不存在的人 你好", ping["id"], "silent")
        self.assertFalse(any(m.get("peer_parent") == ping["id"] for m in self.room.store.after(0)))

    def test_restart_resumes_only_unanswered_peer_ping(self):
        self.room.adapters["回声"].deliver = Mock(return_value=Result(True, "delivered", "waiting"))
        original = self.room.owner_say("@回声 叫安静聊天", "chat")
        self.room.member_say("回声", "@安静 你好", original["id"], "echo")
        ping = self.wait_for(lambda m: m.get("peer_source") == original["id"])
        pending = Room(self.cfg)
        pending._resume()
        self.assertIn(ping["id"], pending.rounds)
        self.room.member_say("安静", "聊完了", ping["id"], "silent")
        closed = Room(self.cfg)
        closed._resume()
        self.assertNotIn(ping["id"], closed.rounds)

    def test_multi_member_peer_chat_waits_for_everyone_and_never_forks(self):
        cfg = replace(self.cfg, data_dir=Path(self.tmp.name) / "multi",
                      members=[Member(n, n, "#888", "echo") for n in ("甲", "乙", "丙", "丁")])
        room = Room(cfg)
        original = room.owner_say("@甲 艾特乙丙一起讨论聊天", "auto")
        self.assertFalse(original.get("discuss"))
        room.member_say("甲", "@乙 @丙 来一起聊天", original["id"], "echo")
        first = room.store.find(lambda m: m.get("peer_source") == original["id"])
        self.assertEqual(first["members"], ["乙", "丙"])
        self.assertEqual(first["peer_group"], ["甲", "乙", "丙"])
        self.assertFalse(first.get("discuss"))
        room.member_say("乙", "@丁 我找外面的人", first["id"], "echo")
        self.assertFalse(room.store.find(lambda m: m.get("peer_parent") == first["id"]))
        room.member_say("丙", "@甲 我接话", first["id"], "echo")
        second = room.store.find(lambda m: m.get("peer_parent") == first["id"])
        self.assertEqual(second["members"], ["甲"])
        self.assertNotIn("丁", second["members"])
        self.assertEqual(second["peer_round"], 2)
        self.assertIn("本轮发言者：@丙", second["texts"]["甲"])
        self.assertIn("@乙", second["texts"]["甲"])
        self.assertNotIn("我找外面的人", second["texts"]["甲"])
        room.member_say("甲", "@乙 @丙 有新话题", second["id"], "echo")
        third = [m for m in room.store.after(0) if m.get("peer_parent") == second["id"]]
        self.assertEqual(len(third), 1)
        self.assertEqual(third[0]["peer_round"], 3)
        third = third[0]
        room.member_say("乙", "@甲 请说你的看法", third["id"], "echo")
        self.assertFalse(room.store.find(lambda m: m.get("peer_parent") == third["id"]))
        room.member_say("丙", "@乙 我想问你一件事", third["id"], "echo")
        fourth = room.store.find(lambda m: m.get("peer_parent") == third["id"])
        self.assertEqual(fourth["members"], ["甲", "乙"])
        self.assertIn("请说你的看法", fourth["texts"]["甲"])
        self.assertNotIn("我想问你一件事", fourth["texts"]["甲"])
        self.assertIn("我想问你一件事", fourth["texts"]["乙"])

    def test_member_chat_mention_ignores_unverified_and_code_quoted_names(self):
        self.room.adapters["回声"].deliver = Mock(return_value=Result(True, "delivered", "waiting"))
        original = self.room.owner_say("@回声 再来一次", "chat")
        self.room.member_say("回声", "`@安静` 只是代码", original["id"], "echo")
        self.assertFalse(any(m.get("peer_ping") for m in self.room.store.after(0)))
        second = self.room.owner_say("@回声 再来一次", "chat")
        self.room.member_say("回声", "@安静 你好", second["id"], "self")
        self.assertFalse(any(m.get("peer_ping") for m in self.room.store.after(0)))

    def test_verified_self_post_peer_mention_routes_after_native_evidence(self):
        adapter = self.room.adapters["回声"]
        adapter.deliver = Mock(return_value=Result(True, "delivered", "waiting"))
        text = "@安静 借头一用，主人点名的"
        adapter.kind = "dsh_bridge"
        adapter.session = "test-session"
        adapter.reply_evidence = Mock(return_value=(1, {
            "contains_reply": True, "turn": 1, "seq": 1, "native_request": 2, "native_request_id": "test",
            "native_call": 3, "native_result": 4,
        }))
        original = self.room.owner_say("@回声 去艾特安静", "chat")
        self.wait_for(lambda m: m.get("state") == "delivered" and m.get("reply_to") == original["id"])
        token = adapter.deliver.call_args.args[0]["dsh_request"]
        self.room.member_say("回声", text, original["id"], "self", dsh_request=token)
        ping = self.wait_for(lambda m: m.get("peer_source") == original["id"])
        self.assertEqual(ping["members"], ["安静"])
        self.assertEqual(len([m for m in self.room.store.after(0) if m.get("peer_ping")]), 1)

    def test_workbuddy_native_reply_peer_mention_routes(self):
        adapter = self.room.adapters["回声"]
        adapter.deliver = Mock(return_value=Result(True, "delivered", "waiting"))
        adapter.kind = "workbuddy_native"
        original = self.room.owner_say("@回声 去艾特安静", "chat")
        self.room.member_say("回声", "@安静 你怎么看", original["id"], "workbuddy_native")
        self.assertEqual(self.wait_for(lambda m: m.get("peer_source") == original["id"])["members"], ["安静"])

    def test_member_can_invite_everyone_to_discuss_without_recruiting_from_history(self):
        self.room.adapters["回声"].deliver = Mock(return_value=Result(True, "delivered", "waiting"))
        original = self.room.owner_say("@回声 请叫大家一起讨论天气", "auto")
        self.assertFalse(original.get("discuss"))
        self.room.member_say("回声", "@全员 一起讨论天气吧", original["id"], "echo")
        delegated = self.wait_for(lambda m: m.get("delegated_from") == original["id"])
        self.assertEqual(delegated["members"], ["回声", "安静"])
        self.assertNotIn("round_limit", delegated)
        self.assertEqual(delegated["mode"], "chat")
        resumed = Room(self.cfg)
        resumed._resume()
        self.assertIn(delegated["id"], resumed.threads)
        self.assertEqual(resumed._targets(delegated), delegated["members"])

    def test_task_progress_is_room_status_not_a_member_reply(self):
        def deliver(message, context):
            self.room.adapters["回声"].progress("read")
            self.room.adapters["回声"].progress("read")
            self.room.adapters["回声"].progress("execute")
            return Result(True, "replied", "done", reply="查完了")

        self.room.adapters["回声"].deliver = Mock(side_effect=deliver)
        original = self.room.owner_say("@回声 检查配置", "task")
        self.wait_for(lambda m: m.get("reply_to") == original["id"] and m.get("text") == "查完了")
        progress = [m for m in self.room.store.after(0)
                    if m.get("kind") == "progress" and m.get("reply_to") == original["id"]]
        self.assertEqual([m["stage"] for m in progress], ["start", "read", "execute"])
        self.assertTrue(all(m["from"] == "system" and m["seat"] == "回声" for m in progress))
        self.assertFalse(any(m.get("kind") == "say" and m.get("text") == "正在查阅资料"
                             for m in self.room.store.after(0)))

    def test_work_progress_rotates_by_member_and_stage_without_counting_duplicates(self):
        with self.room.lock:
            for rid in range(100, 104):
                self.room.rounds[rid] = {"小满": "sending", "Claude": "sending"}
                self.room._work_progress(rid, "小满", "wait")
                self.room._work_progress(rid, "小满", "wait")
                self.room._work_progress(rid, "小满", "read")
            self.room._work_progress(103, "Claude", "wait")
        events = [m for m in self.room.store.after(0) if m.get("kind") == "progress"]
        ani_wait = [m["text"] for m in events if m["seat"] == "小满" and m["stage"] == "wait"]
        self.assertEqual(len(ani_wait), 4)
        self.assertEqual(len(set(ani_wait[:3])), 3)
        self.assertEqual(ani_wait[0], ani_wait[3])
        self.assertIn("杂鱼客户端", ani_wait[0])
        self.assertIn("吊人胃口", events[-1]["text"])

    def test_paused_delivery_closes_its_seat_without_waiting_for_a_reply(self):
        paused = self.room.adapters["安静"]
        paused.deliver = Mock(return_value=Result(False, "delivery-paused", "上条去向未确认；本轮未投递"))
        _, sent = self.call("/api/master", {"text": "只做一轮"})
        rid = sent["id"]
        status = self.wait_for(lambda m: m.get("seat") == "安静" and m.get("reply_to") == rid)
        self.assertEqual((status["state"], status["code"]), ("failed", "delivery-paused"))
        self.wait_for(lambda m: m.get("code") == "round-closed" and m.get("reply_to") == rid)
        self.assertFalse(any(m.get("from") == "安静" and m.get("kind") == "say"
                             and m.get("reply_to") == rid for m in self.room.store.messages))
        paused.deliver.assert_called_once()

    def test_mentions_route_only_to_named_members_and_survive_resume(self):
        code, res = self.call("/api/master", {"text": "@回声 过来聊聊", "mode": "chat"})
        self.assertEqual(code, 200)
        rid = res["id"]
        root = self.room.store.find(lambda m: m["id"] == rid)
        self.assertEqual(root["members"], ["回声"])
        self.assertEqual(self.room._targets(root), ["回声"])
        self.wait_for(lambda m: m.get("from") == "回声" and m.get("reply_to") == rid)
        self.assertEqual(list(self.room.rounds[rid]), ["回声"])
        self.assertFalse(any(m.get("seat") == "安静" and m.get("reply_to") == rid
                             for m in self.room.store.messages))
        self.assertEqual(self.call("/api/post", {"from": "安静", "reply_to": rid, "text": "我也回复"})[0], 409)
        self.assertFalse(any(m.get("from") == "安静" and m.get("reply_to") == rid
                             for m in self.room.store.messages))
        restarted = Room(self.cfg)
        self.assertEqual(restarted._targets(root, restarted.store.after(0)), ["回声"])

        code, res = self.call("/api/master", {"text": "@安静，@回声 一起看", "mode": "chat"})
        self.assertEqual(code, 200)
        self.assertEqual(self.room.store.find(lambda m: m["id"] == res["id"])["members"],
                         ["回声", "安静"])
        self.assertEqual(set(self.room.rounds[res["id"]]), {"回声", "安静"})

    def test_unknown_or_ambiguous_mentions_do_not_broadcast(self):
        before = len(self.room.store.messages)
        for text in ("@陌生人 你好", "@回声 @陌生人 你好", "@回声@安静 你好", "@回声帮忙"):
            self.assertEqual(self.call("/api/master", {"text": text})[0], 400)
        self.assertEqual(len(self.room.store.messages), before)
        code, res = self.call("/api/master", {"text": "邮件 user@example.com 和代码 `@陌生人`"})
        self.assertEqual(code, 200)
        self.assertEqual(self.room.store.find(lambda m: m["id"] == res["id"])["members"],
                         ["回声", "安静"])

    def test_mentioned_discussion_never_recruits_unmentioned_lead(self):
        self.cfg.discussion_lead = "安静"
        code, res = self.call("/api/master", {"text": "@回声 讨论一下方案", "mode": "discuss"})
        self.assertEqual(code, 200)
        rid = res["id"]
        summary = self.wait_for(lambda m: m.get("stage") == "summary" and m.get("thread") == rid)
        self.assertEqual(summary["members"], ["回声"])
        self.assertFalse(any(m.get("seat") == "安静" and m.get("reply_to") == rid
                             for m in self.room.store.messages))
        self.assertEqual(self.call("/api/master", {"text": "@安静 换个对象", "topic": rid})[0], 400)

    def test_mentioned_collaboration_keeps_same_roster_in_later_rounds(self):
        code, res = self.call("/api/master", {"text": "@回声 一起做", "mode": "collaborate", "rounds": 2})
        self.assertEqual(code, 200)
        rid = res["id"]
        self.wait_for(lambda m: m.get("code") == "collaborate-done" and m.get("reply_to") == rid)
        rounds = [m for m in self.room.store.messages if m.get("thread") == rid and m.get("kind") == "discuss"]
        self.assertTrue(rounds)
        self.assertTrue(all(m["members"] == ["回声"] for m in rounds))

    def test_thread_rounds_receive_recent_context_and_status_questions_get_excerpt(self):
        seen = {}
        adapter = self.room.adapters["回声"]
        original = adapter.deliver

        def spy(message, context):
            seen.setdefault(message["id"], (dict(message), list(context)))
            return original(message, context)

        adapter.deliver = spy
        self.call("/api/master", {"text": "先聊一句别的"})
        self.wait_for(lambda m: m.get("from") == "回声" and m.get("kind") == "say")
        self.call("/api/master", {"text": "@回声 讨论刷机方案", "mode": "discuss"})
        first = self.wait_for(lambda m: m.get("from") == "回声" and m.get("kind") == "say"
                                and "刷机" in str(m.get("text") or ""))
        root1 = first["reply_to"]
        self.assertTrue(any(m.get("text") == "先聊一句别的" for m in seen[root1][1]),
                        "线程第 1 轮也应收到最近群上文")
        code, res = self.call("/api/master", {"text": "你们现在讨论的什么情况", "mode": "discuss"})
        self.assertEqual(code, 200)
        rid2 = res["id"]
        self.wait_for(lambda m: m.get("from") == "回声" and m.get("reply_to") == rid2)
        message, context = seen[rid2]
        self.assertTrue(any(m.get("text") == "@回声 讨论刷机方案" for m in context))
        excerpt = message.get("recent_discussion")
        self.assertIsNotNone(excerpt, "状态问询的讨论轮也应附最近讨论摘录")
        self.assertIn("讨论刷机方案", excerpt["text"])

    def test_avatar_webp_is_served_as_an_image(self):
        with NOPROXY.open(self.base + "/qwen-avatar.webp", timeout=5) as response:
            self.assertEqual(response.status, 200)
            self.assertTrue(response.headers["Content-Type"].startswith("image/webp"))
            self.assertEqual(response.read(4), b"RIFF")

    def test_resume_never_adds_newcomer_to_legacy_round(self):
        cfg = replace(self.cfg, members=[*self.cfg.members, Member("新人", "新", "#888", "silent")])
        restarted = Room(cfg)
        prior = {"id": 17, "from": cfg.owner, "kind": "say", "members": ["回声", "安静"]}
        old = {key: value for key, value in prior.items() if key != "members"}
        history = [{"reply_to": 17, "seat": "回声", "state": "replied"}]
        self.assertEqual(restarted._targets(prior, history), ["回声", "安静"])
        self.assertEqual(restarted._targets(old, history), ["回声"])

    def test_qwen_readiness_does_not_extend_other_members_deadlines(self):
        cfg = replace(self.cfg, members=[
            *self.cfg.members,
            Member("千问", "问", "#888", "qwenwork_webview",
                   {"enabled": False, "timeout_sec": 150}),
        ])
        room = Room(cfg)
        with patch("hearth.server.threading.Timer") as timer:
            room._enqueue({"id": 42, "kind": "say"}, ["回声", "千问"])
        self.assertEqual([call.args[0] for call in timer.call_args_list],
                         [cfg.reply_timeout, 300])

    def test_recovered_qwen_receipt_is_auto_recorded_once(self):
        cfg = replace(self.cfg, members=[
            Member("千问", "问", "#888", "qwenwork_webview",
                   {"enabled": False, "device_name": "test-device"}),
        ])
        room = Room(cfg)
        original = room.emit({"from": cfg.owner, "kind": "say", "text": "original request",
                              "members": ["千问"]})
        adapter = room.adapters["千问"]
        journal = adapter.workdir / f"qwenwork-turn-{original['id']}.json"
        journal.write_text('{"state":"unconfirmed"}', encoding="utf-8")
        proof = {"native_completed": True, "final_block": True, "reply_sha256": "verified"}
        adapter.recover_unconfirmed = Mock(return_value=Result(
            True, "replied", "verified recovery", reply="original reply", evidence=proof))
        room._recover_qwen_receipts()
        room._recover_qwen_receipts()
        replies = [m for m in room.store.after(0)
                   if m.get("kind") == "say" and m.get("from") == "千问"]
        self.assertEqual(len(replies), 1)
        self.assertEqual(replies[0]["reply_to"], original["id"])
        self.assertEqual(replies[0]["evidence"], proof)
        adapter.recover_unconfirmed.assert_called_once_with(original["id"])

    def test_qwen_recovery_does_not_post_after_late_interrupt_marker(self):
        cfg = replace(self.cfg, members=[
            Member("千问", "问", "#888", "qwenwork_webview",
                   {"enabled": False, "device_name": "test-device"}),
        ])
        room = Room(cfg)
        original = room.emit({"from": cfg.owner, "kind": "say", "text": "original request",
                              "members": ["千问"]})
        adapter = room.adapters["千问"]
        journal = adapter.workdir / f"qwenwork-turn-{original['id']}.json"
        journal.write_text('{"state":"unconfirmed"}', encoding="utf-8")
        proof = {"native_completed": True, "final_block": True, "reply_sha256": "verified"}

        def recover(_rid):
            adapter.request_interrupt(original["id"], 999)
            return Result(True, "replied", "verified recovery",
                          reply="stale recovered reply", evidence=proof)

        adapter.recover_unconfirmed = Mock(side_effect=recover)
        room._recover_qwen_receipts()
        self.assertFalse(any(m.get("kind") == "say" and m.get("from") == "千问"
                             and m.get("reply_to") == original["id"]
                             for m in room.store.messages))

    def test_qwen_stop_command_marks_request_without_sending_a_prompt(self):
        cfg = replace(self.cfg, members=[
            Member("千问", "问", "#888", "qwenwork_webview",
                   {"enabled": False, "device_name": "test-device"}),
        ])
        room = Room(cfg)
        original = room.emit({"from": cfg.owner, "kind": "say", "text": "original request",
                              "members": ["千问"]})
        adapter = room.adapters["千问"]
        called = threading.Event()
        adapter.interrupt = Mock(side_effect=lambda _rid: (
            called.set(), Result(False, "interrupt-unconfirmed", "not confirmed"))[1])
        room.inflight["千问"] = original["id"]
        item = room.owner_say("@千问 停一下")
        self.assertEqual(item["control"], "interrupt")
        self.assertEqual(item["target_id"], original["id"])
        self.assertTrue(called.wait(2))
        self.assertTrue((adapter.workdir / f"interrupt-{original['id']}.json").exists())
        self.assertTrue(room.lanes["千问"].empty())
        with self.assertRaises(Conflict):
            room.member_say("千问", "停止后到达的旧正文", original["id"], "qwenwork_webview")
        self.assertFalse(any(m.get("reply_to") == item["id"]
                             for m in room.store.messages if m.get("from") == "千问"))

    def test_interrupt_marker_also_blocks_memory_collection_archive(self):
        cfg = replace(self.cfg, members=[
            Member("千问", "问", "#888", "qwenwork_webview",
                   {"enabled": False, "device_name": "test-device"}),
        ])
        room = Room(cfg)
        item = room.request_memories(["千问"])
        adapter = room.adapters["千问"]
        adapter.request_interrupt(item["id"], 999)
        doc = ("# 千问的家庭工程记忆\n\n## 范围\n家庭群工程\n\n## 来源\n本人会话\n\n"
               "## 事实与约定\n" + "内容" * 40)
        with self.assertRaises(Conflict):
            room.member_say("千问", doc, item["id"], "qwenwork_webview")
        with self.assertRaises(FileRejected):
            room.add_file(name="late.md", raw=b"late", author="千问",
                          category="memory", reply_to=item["id"])
        self.assertFalse(any(m.get("kind") == "file" and m.get("reply_to") == item["id"]
                             for m in room.store.messages))

    def test_stop_all_marks_a_queued_qwen_request_before_the_lane_sends(self):
        cfg = replace(self.cfg, members=[
            Member("千问", "问", "#888", "qwenwork_webview",
                   {"enabled": False, "device_name": "test-device"}),
        ])
        room = Room(cfg)
        original = room.emit({"from": cfg.owner, "kind": "say", "text": "queued request",
                              "members": ["千问"]})
        room._enqueue(original, ["千问"])
        item = room.owner_say("停，所有人都停")
        adapter = room.adapters["千问"]
        self.assertTrue((adapter.workdir / f"interrupt-{original['id']}.json").exists())
        self.assertEqual(room.rounds[original["id"]]["千问"], "noreply")
        status = room.store.find(lambda m: m.get("seat") == "千问"
                                 and m.get("reply_to") == original["id"])
        self.assertEqual(status["code"], "stopped-before-send")
        self.assertTrue(any(m.get("code") == "stop-all-recorded" and m.get("reply_to") == item["id"]
                            for m in room.store.messages))

    def test_workbuddy_unconfirmed_receipt_recovers_late_original_once(self):
        room = self.room
        original = room.emit({"from": self.cfg.owner, "kind": "say", "text": "original request",
                              "members": ["安静"]})
        adapter = room.adapters["安静"]
        (adapter.workdir / f"receipt-{original['id']}.json").write_text(
            '{"code":"delivery-unconfirmed"}', encoding="utf-8")
        proof = {"source": "workbuddy-transcript-reconcile", "request_id": "native-id",
                 "state": "completed", "reply_sha256": "verified"}

        def recover(message):
            (adapter.workdir / f"reconcile-{message['id']}.json").write_text(
                json.dumps({"message_id": message["id"], **proof}), encoding="utf-8")
            adapter.late(message, "核到的迟到原回复", proof)
            return True

        adapter.recover_delivery = Mock(side_effect=recover)
        room._recover_workbuddy_receipts()
        room._recover_workbuddy_receipts()
        replies = [m for m in room.store.after(0)
                   if m.get("kind") == "say" and m.get("from") == "安静"
                   and m.get("reply_to") == original["id"]]
        self.assertEqual(len(replies), 1)
        self.assertEqual(replies[0]["text"], "核到的迟到原回复")
        self.assertEqual(replies[0]["evidence"], proof)
        adapter.recover_delivery.assert_called_once_with(original)

    def test_completed_receipt_is_recoverable_after_room_restart(self):
        room = self.room
        original = room.emit({"from": self.cfg.owner, "kind": "say", "text": "completed before crash",
                              "members": ["安静"]})
        adapter = room.adapters["安静"]
        (adapter.workdir / f"receipt-{original['id']}.json").write_text(
            json.dumps({"code": "replied", "state": "completed", "reply": "迟到正文"}), encoding="utf-8")
        proof = {"source": "doubao-desktop-cdp-sse", "request_id": "native-id",
                 "state": "completed", "reply_sha256": "verified"}

        def recover(message):
            (adapter.workdir / f"reconcile-{message['id']}.json").write_text(
                json.dumps({"message_id": message["id"], **proof}), encoding="utf-8")
            adapter.late(message, "迟到正文", proof)
            return True

        adapter.recover_delivery = Mock(side_effect=recover)
        room._recover_workbuddy_receipts()
        replies = [m for m in room.store.after(0)
                   if m.get("kind") == "say" and m.get("from") == "安静"
                   and m.get("reply_to") == original["id"]]
        self.assertEqual(len(replies), 1)
        self.assertEqual(replies[0]["text"], "迟到正文")
        adapter.recover_delivery.assert_called_once_with(original)

    def test_workbuddy_receipt_recovery_is_bounded_without_repeating_forever(self):
        room = self.room
        original = room.emit({"from": self.cfg.owner, "kind": "say", "text": "never arrived",
                              "members": ["安静"]})
        adapter = room.adapters["安静"]
        (adapter.workdir / f"receipt-{original['id']}.json").write_text(
            '{"code":"delivery-unconfirmed"}', encoding="utf-8")
        adapter.recover_delivery = Mock(return_value=False)
        for _ in range(16):
            room._recover_workbuddy_receipts()
        self.assertEqual(adapter.recover_delivery.call_count, 15)
        scan = json.loads((adapter.workdir / f"reconcile-scan-{original['id']}.json").read_text(encoding="utf-8"))
        self.assertEqual(scan["attempts"], 15)

    def test_completed_native_turn_can_arrive_after_round_deadline(self):
        _, res = self.call("/api/master", {"text": "检查后再答"})
        rid = res["id"]
        self.wait_for(lambda m: m.get("code") == "round-closed" and m.get("reply_to") == rid, 4)
        self.room.member_say("安静", "原会话完成后的正文", rid, "workbuddy_native",
                             {"source": "workbuddy-native-runPrompt", "request_id": "native-id"})
        late = self.room.store.find(lambda m: m.get("from") == "安静" and m.get("reply_to") == rid
                                    and m.get("kind") == "say")
        self.assertEqual(late["text"], "原会话完成后的正文")
        self.assertEqual(late["evidence"]["request_id"], "native-id")

    def test_member_reply_and_duplicate(self):
        _, res = self.call("/api/master", {"text": "安静，回我一句"})
        rid = res["id"]
        self.assertEqual(self.call("/api/post", {"from": "安静", "reply_to": rid, "text": "我在"})[0], 200)
        self.assertEqual(self.call("/api/post", {"from": "安静", "reply_to": rid, "text": "再说一遍"})[0], 409)
        self.assertEqual(self.call("/api/post", {"from": "陌生人", "reply_to": rid, "text": "冒充"})[0], 400)
        self.assertEqual(self.call("/api/post", {"from": "安静", "reply_to": rid, "text": "x", "room": "别的房间"})[0], 403)

    def test_rejects_other_sites(self):
        code, _ = self.call("/api/master", {"text": "跨站"}, {"Origin": "http://evil.example"})
        self.assertEqual(code, 403)
        self.assertEqual(self.call("/api/master", {"text": "   "})[0], 400)

    def test_history_survives_restart(self):
        self.call("/api/master", {"text": "记住这句"})
        self.wait_for(lambda m: m.get("from") == "回声")
        again = Store(self.cfg.data_dir / "family.jsonl")
        self.assertEqual(len(again.messages), len(self.room.store.messages))
        self.assertEqual(again.next_id, self.room.store.next_id)

    def test_members_see_each_other(self):
        self.call("/api/master", {"text": "第一句"})
        self.wait_for(lambda m: m.get("from") == "回声")
        adapter = self.room.adapters["安静"]
        prompt = adapter.compose({"id": 99, "text": "第二句"}, self.room.store.recent(6))
        self.assertIn("回声：", prompt)
        self.assertIn("[via:HEARTH #99]", prompt)

    def upload(self, **extra):
        doc = "# 家庭记忆\n\n## 范围\n家里的聊天室\n\n## 来源\n本人会话\n".encode()
        body = {"name": "家庭记忆.md", "content_base64": base64.b64encode(doc).decode(), "category": "memory",
                "summary": "测试", "scope": "family", "family_only": True, "redacted": True, **extra}
        return self.call("/api/files", body, {"Origin": self.base})

    def test_group_file_upload_preview_download_and_brief(self):
        code, res = self.upload()
        self.assertEqual(code, 201)
        fid = res["file"]["id"]
        self.assertEqual(res["file"]["author"], "主人")
        self.assertFalse(self.upload()[1]["created"])
        _, listing = self.call("/api/files")
        self.assertEqual(listing["files"][0]["id"], fid)
        self.assertIn("## 范围", self.call(f"/api/files/{fid}/preview")[1]["text"])
        with NOPROXY.open(self.base + f"/api/files/{fid}/download", timeout=5) as r:
            self.assertIn("attachment", r.headers["Content-Disposition"])
            self.assertTrue(r.read().startswith("# 家庭记忆".encode()))
        self.wait_for(lambda m: m.get("kind") == "file" and m.get("file_id") == fid)
        brief = self.room.files.brief(self.room.last_said())
        self.assertIn("回声", brief)
        self.assertIn(fid, brief)
        self.assertIn(str(self.room.adapters["回声"].memory_dir), brief)

    def test_member_can_replace_and_archive_own_file_without_breaking_history(self):
        def member_upload(text, **extra):
            body = {"from": "回声", "name": "进度.md",
                    "content_base64": base64.b64encode(text.encode()).decode(),
                    "category": "document", "summary": "本人的进度",
                    "scope": "family", "family_only": True, "redacted": True, **extra}
            return self.call("/api/files", body)

        code, first = member_upload("# 第一版")
        self.assertEqual(code, 201)
        old = first["file"]["id"]
        _, owner_file = self.upload()
        self.assertEqual(member_upload("# 冒用", replaces=owner_file["file"]["id"])[0], 422)
        self.assertEqual(member_upload("# 第二版", replaces="f" * 32)[0], 422)
        self.assertEqual(self.call("/api/files/manage", {
            "from": "安静", "file_id": old, "action": "archive"})[0], 422)
        code, second = member_upload("# 第二版", replaces=old)
        self.assertEqual(code, 201)
        newest = second["file"]["id"]
        self.assertEqual(second["file"]["replaces"], old)
        self.assertEqual({f["id"] for f in self.room.files.list()},
                         {newest, owner_file["file"]["id"]})
        self.assertEqual(self.call(f"/api/files/{old}/preview")[1]["text"], "# 第一版")
        self.assertEqual({f["id"] for f in Room(self.cfg).files.list()},
                         {newest, owner_file["file"]["id"]})
        self.assertEqual(member_upload("# 第二版", replaces=old)[0], 422)
        self.assertEqual(self.call("/api/files/manage", {
            "from": "回声", "file_id": newest, "action": "archive"})[0], 200)
        self.assertEqual([f["id"] for f in self.room.files.list()], [owner_file["file"]["id"]])
        self.assertEqual([f["id"] for f in Room(self.cfg).files.list()], [owner_file["file"]["id"]])
        self.assertEqual(self.room.files.path(newest).read_text(encoding="utf-8"), "# 第二版")
        self.assertEqual(self.call("/api/files/manage", {
            "from": "回声", "file_id": newest, "action": "restore"})[0], 200)
        self.assertEqual({f["id"] for f in Room(self.cfg).files.list()},
                         {newest, owner_file["file"]["id"]})

    def test_legacy_memory_versions_only_show_latest_without_losing_old_links(self):
        def upload_memory(text):
            return self.call("/api/files", {
                "from": "回声", "name": "回声-记忆.md", "category": "memory",
                "content_base64": base64.b64encode(text.encode()).decode(),
                "scope": "family", "family_only": True, "redacted": True})

        _, first = upload_memory("# 旧版")
        _, second = upload_memory("# 新版")
        old_id, new_id = first["file"]["id"], second["file"]["id"]
        self.assertEqual([f["id"] for f in self.room.files.list()], [new_id])
        self.assertEqual(self.call(f"/api/files/{old_id}/preview")[1]["text"], "# 旧版")
        self.assertEqual([f["id"] for f in Room(self.cfg).files.list()], [new_id])
        self.assertEqual(self.call("/api/files/manage", {
            "from": "回声", "file_id": new_id, "action": "archive"})[0], 200)
        self.assertEqual(self.room.files.list(), [])
        self.assertEqual(self.call("/api/files/manage", {
            "from": "回声", "file_id": old_id, "action": "restore"})[0], 422)
        self.assertEqual(self.call("/api/files/manage", {
            "from": "回声", "file_id": new_id, "action": "restore"})[0], 200)
        self.assertEqual([f["id"] for f in self.room.files.list()], [new_id])

    def test_dragged_image_can_be_shared_and_previewed_without_notifying_other_seats(self):
        image = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Y9B7f0AAAAASUVORK5CYII=")
        body = {"name": "小图.png", "content_base64": base64.b64encode(image).decode(),
                "category": "document", "scope": "family", "family_only": True, "redacted": True}
        code, uploaded = self.call("/api/files", body, {"Origin": self.base})
        self.assertEqual(code, 201)
        fid = uploaded["file"]["id"]
        with NOPROXY.open(self.base + f"/api/files/{fid}/view", timeout=5) as response:
            self.assertEqual(response.headers["Content-Type"], "image/png")
            self.assertIn("inline", response.headers["Content-Disposition"])
            self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
            self.assertEqual(response.read(), image)
        self.wait_for(lambda m: m.get("kind") == "file" and m.get("file_id") == fid)
        code, sent = self.call("/api/master", {"text": "@回声 看一下附件", "file_ids": [fid]})
        self.assertEqual(code, 200)
        original = self.room.store.find(lambda m: m["id"] == sent["id"])
        self.assertEqual(original["members"], ["回声"])
        self.assertEqual(original["file_ids"], [fid])
        self.assertIn("非文本附件", self.room.files.context(original))
        self.assertEqual(list(self.room.rounds[sent["id"]]), ["回声"])

    def test_group_file_rejections(self):
        self.assertEqual(self.upload(family_only=False)[0], 422)
        self.assertEqual(self.upload(name="x.html")[0], 422)
        self.assertEqual(self.upload(name="../x.md")[0], 422)
        self.assertEqual(self.upload(name="假图片.png")[0], 422)
        secret = base64.b64encode("password: hunter2hunter2".encode()).decode()
        self.assertEqual(self.upload(content_base64=secret)[0], 422)
        body = {"name": "a.md", "content_base64": "eA==", "scope": "family", "family_only": True, "redacted": True}
        self.assertEqual(self.call("/api/files", body, {"Origin": "http://evil.example"})[0], 403)
        code, res = self.upload()
        self.assertEqual(code, 201)
        self.assertEqual(self.call(f"/api/files/{res['file']['id']}/view")[0], 415)

    def test_memory_collection_archives_only_real_documents(self):
        code, res = self.call("/api/files/collect", {"members": ["安静"], "focus": "当前协作 #42 的移交进度"}, {"Origin": self.base})
        self.assertEqual(code, 202)
        rid = res["id"]
        self.assertIn("当前协作 #42 的移交进度", self.room.store.find(lambda m: m["id"] == rid)["text"])
        self.assertEqual(self.call("/api/post", {"from": "安静", "reply_to": rid, "text": "已上传"})[0], 422)
        doc = ("# 安静的家庭工程记忆\n\n## 范围\n家里的聊天室\n\n## 来源\n本人会话\n\n## 事实与约定\n"
               + "内容" * 40 + "\npassword: hunter2hunter2")
        self.assertEqual(self.call("/api/post", {"from": "安静", "reply_to": rid, "text": doc})[0], 200)
        item = self.wait_for(lambda m: m.get("kind") == "file" and m.get("reply_to") == rid)
        self.assertEqual(item["from"], "安静")
        self.assertNotIn("hunter2", self.room.files.text(item["file_id"]))
        self.wait_for(lambda m: m.get("code") == "round-closed" and m.get("reply_to") == rid)
        self.assertEqual(self.call("/api/post", {"from": "回声", "reply_to": rid, "text": doc})[0], 422)

    def test_restart_resumes_unfinished_round(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cfg = Config(host="127.0.0.1", port=0, room_id="family", room_title="测试房间", room_subtitle="", owner="主人",
                     reply_timeout=30, context_messages=6, post_token="", data_dir=Path(tmp.name),
                     members=[Member("回声", "回", "#888", "echo")])
        before = Store(Path(tmp.name) / "family.jsonl").append({
            "from": "主人", "kind": "say", "text": "重启前的话", "mode": "chat",
            "members": ["回声"],
        })
        room = Room(cfg)
        room.start(background=False)
        end = time.time() + 5
        while time.time() < end and not any(m.get("from") == "回声" and m.get("reply_to") == before["id"] for m in room.store.messages):
            time.sleep(0.05)
        self.assertTrue(any(m.get("code") == "round-resumed" and m.get("reply_to") == before["id"] for m in room.store.messages))
        self.assertTrue(any(m.get("from") == "回声" and m.get("reply_to") == before["id"] for m in room.store.messages))

    def test_daily_memory_round_is_checked(self):
        item = self.room.daily_memory("2026-01-01")
        self.assertIn("回声", item["texts"])
        self.assertIn(str(self.room.adapters["回声"].memory_dir), item["texts"]["回声"])
        self.wait_for(lambda m: m.get("from") == "回声" and m.get("reply_to") == item["id"])
        self.assertEqual(self.call("/api/post", {"from": "安静", "reply_to": item["id"], "text": "写好了"})[0], 200)
        check = self.wait_for(lambda m: m.get("code") == "memory-daily-checked" and m.get("reply_to") == item["id"], 6)
        self.assertIn("回声：记忆目录没有更新", check["text"])

    def test_digest_keeps_engineering_and_drops_chat(self):
        from hearth.memory_jobs import digest
        self.call("/api/master", {"text": "随便聊聊天气", "mode": "chat"})
        self.call("/api/master", {"text": "把网关通道修一下", "mode": "task"})
        day = time.strftime("%Y-%m-%d")
        text = digest(self.room.store, "主人", day, Path(self.tmp.name) / "digests").read_text(encoding="utf-8")
        self.assertIn("把网关通道修一下", text)
        self.assertNotIn("随便聊聊天气", text)

    def test_brief_puts_owner_facts_first_and_pinned_memory_only_for_owner(self):
        pinned = Path(self.tmp.name) / "pinned.md"
        pinned.write_text("置顶内容：先叫主人", encoding="utf-8")
        self.cfg.owner_facts = ["192.168.1.7 是 MateBook"]
        self.cfg.members[0].options["pinned_memory"] = str(pinned)
        mine = self.room.files.brief({}, member="回声")
        other = self.room.files.brief({}, member="安静")
        self.assertLess(mine.index("192.168.1.7 是 MateBook"), mine.index("群成员名单"))
        self.assertIn("置顶内容：先叫主人", mine)
        self.assertNotIn("置顶内容：先叫主人", other)
        synced = self.room.files.sync_pinned()
        self.assertTrue(any(item.get("pinned") for item in synced))
        self.assertTrue(self.room.files.list()[0]["pinned"])
        old = next(item for item in synced if item.get("name") == "回声-置顶记忆-pinned.md")
        pinned.write_text("新版置顶内容", encoding="utf-8")
        new = next(item for item in self.room.files.sync_pinned()
                   if item.get("name") == "回声-置顶记忆-pinned.md")
        self.assertEqual(new["replaces"], old["id"])
        self.assertEqual([item["id"] for item in self.room.files.list()
                          if item["name"] == new["name"]], [new["id"]])
        self.assertEqual(self.room.files.text(old["id"]), "置顶内容：先叫主人")
        self.assertEqual(self.room.files.text(new["id"]), "新版置顶内容")

    def test_old_persona_upload_is_not_automatic_memory_but_remains_accessible(self):
        old, _ = self.room.files.upload(
            "回声-人设提示词.md", "# 旧草稿\n禁止暧昧".encode(), "回声", "memory",
            family_only=True, redacted=True)
        memory, _ = self.room.files.upload(
            "回声-家庭记忆.md", "# 事实\n豆包住在家里".encode(), "回声", "memory",
            family_only=True, redacted=True)
        self.assertEqual({f["id"] for f in self.room.files.list()}, {old["id"], memory["id"]})
        brief = self.room.files.brief({}, member="回声")
        self.assertNotIn(old["id"], brief)
        self.assertNotIn("禁止暧昧", brief)
        self.assertIn(memory["id"], brief)
        index = self.room.files.context({"text": ""}, include_index=True)
        self.assertNotIn(old["id"], index)
        self.assertIn(memory["id"], index)
        self.assertNotIn(old["id"], self.room.files.context({"text": "旧草稿禁止暧昧是什么规矩"}))
        explicit = self.room.files.context({"text": "", "file_ids": [old["id"]]})
        self.assertIn("禁止暧昧", explicit)

    def test_code_approval_endpoints_require_an_approver(self):
        self.assertEqual(self.call("/api/code/approve", {"by": "团子"})[0], 403)
        code, res = self.call("/api/code")
        self.assertEqual(code, 200)
        self.assertIn("小满", res["editors"])

    def test_manual_owner_approval_opens_bounded_auto_window(self):
        self.room._spawn_restart = Mock()
        target = self.room.guard.root / "hearth.py"
        target.write_text("first", encoding="utf-8")
        self.assertEqual(self.call("/api/code/approve", {"by": self.cfg.owner})[0], 200)
        self.assertFalse(self.room.guard.auto_window()["active"])
        target.write_text("owner clicked", encoding="utf-8")
        code, approved = self.call("/api/code/approve", {"note": "owner clicked", "auto_approve_20m": True},
                                   {"Origin": self.base})
        self.assertEqual(code, 200)
        self.assertEqual(approved["changed"], ["hearth.py"])
        expires = self.room.guard.auto_window()["expires_at"]
        self.assertTrue(expires > time.time())
        target.write_text("not finished", encoding="utf-8")
        start = time.time()
        self.room._check_code_changes(now=start)
        target.write_text("final version", encoding="utf-8")
        self.room._check_code_changes(now=start + 20)
        self.assertEqual(self.room.guard.diff()["changed"], ["hearth.py"])
        self.room._check_code_changes(now=start + 40)
        self.assertEqual(self.room.guard.diff()["changed"], [])
        self.assertEqual(target.read_text(encoding="utf-8"), "final version")
        self.assertEqual(self.room.guard.auto_window()["expires_at"], expires)
        self.assertEqual(self.room.guard.manifest()["approved_by"], self.cfg.owner)
        self.assertEqual(self.room._spawn_restart.call_count, 3)

    def test_auto_window_never_approves_file_removal(self):
        self.room._spawn_restart = Mock()
        a = self.room.guard.root / "hearth.py"
        b = self.room.guard.root / "config.json"
        a.write_text("a", encoding="utf-8")
        b.write_text("b", encoding="utf-8")
        self.call("/api/code/approve", {"auto_approve_20m": True}, {"Origin": self.base})
        a.write_text("updated", encoding="utf-8")
        b.unlink()
        start = time.time()
        self.room._check_code_changes(now=start)
        self.room._check_code_changes(now=start + 20)
        self.assertEqual(self.room.guard.diff(), {
            "changed": [], "added": [], "removed": ["config.json"],
        })

    def test_other_editor_cannot_start_window_and_owner_can_stop_or_revert(self):
        self.room._spawn_restart = Mock()
        target = self.room.guard.root / "hearth.py"
        target.write_text("a", encoding="utf-8")
        self.assertEqual(self.call("/api/code/approve", {"by": "小满"})[0], 200)
        self.assertFalse(self.room.guard.auto_window()["active"])
        target.write_text("b", encoding="utf-8")
        self.assertEqual(self.call("/api/code/approve", {"auto_approve_20m": True},
                                   {"Origin": self.base})[0], 200)
        self.assertTrue(self.call("/api/code")[1]["auto_window"]["active"])
        self.assertEqual(self.call("/api/code/auto-stop", {"by": "小满"})[0], 403)
        self.assertEqual(self.call("/api/code/auto-stop", {}, {"Origin": self.base})[1]["stopped"], True)
        self.assertFalse(self.room.guard.auto_window()["active"])
        target.write_text("pending", encoding="utf-8")
        self.assertEqual(self.call("/api/code/approve", {"auto_approve_20m": True},
                                   {"Origin": self.base})[0], 200)
        target.write_text("not approved", encoding="utf-8")
        self.assertEqual(self.call("/api/code/revert", {}, {"Origin": self.base})[0], 200)
        self.assertFalse(self.room.guard.auto_window()["active"])
        self.assertEqual(target.read_text(encoding="utf-8"), "pending")

    def test_question_about_recent_discussion_is_chat_with_cited_topic(self):
        root = self.room.store.append({"from": "主人", "kind": "say",
                                       "text": "讨论小米智能屏 X8F 刷机", "discuss": True})
        turn = self.room.store.append({"from": "system", "kind": "discuss", "thread": root["id"]})
        reply = self.room.store.append({"from": "回声", "kind": "say", "reply_to": turn["id"],
                                        "text": "COM4 曾经握手成功；现在缺现场设备。"})
        old_question = self.room.store.append({"from": "主人", "kind": "say",
                                               "text": "你们现在讨论的什么情况", "discuss": True})
        summary_turn = self.room.store.append({"from": "system", "kind": "discuss",
                                               "thread": old_question["id"]})
        summary = self.room.store.append({"from": "回声", "kind": "say", "reply_to": summary_turn["id"],
                                          "text": "更正：先只读核对 COM4 日志，不刷写。"})
        question = self.room.owner_say("你们现在讨论的什么情况", "auto")
        self.assertFalse(question.get("discuss"))
        excerpt = self.room._recent_discussion_excerpt(question["id"])
        self.assertEqual(excerpt["ids"], [root["id"], reply["id"], summary["id"]])
        self.assertIn("X8F", excerpt["text"])
        self.assertIn("更正：先只读核对 COM4", excerpt["text"])
        self.assertTrue(self.room.owner_say("你们讨论一下怎么刷 X8F", "auto").get("discuss"))

    def test_discussion_runs_rounds_then_summary(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cfg = Config(host="127.0.0.1", port=0, room_id="family", room_title="测试房间", room_subtitle="", owner="主人",
                     reply_timeout=30, context_messages=6, post_token="", data_dir=Path(tmp.name),
                     members=[Member("甲", "甲", "#888", "echo"), Member("乙", "乙", "#888", "echo")], discussion_rounds=2)
        room = Room(cfg)
        room.start(background=False)
        root = room.owner_say("你们讨论一下界面怎么改", "auto")
        end = time.time() + 8
        while time.time() < end and not any(m.get("code") == "discuss-done" for m in room.store.messages):
            time.sleep(0.05)
        kinds = [m for m in room.store.messages if m.get("kind") == "discuss"]
        self.assertTrue(any(m.get("round") == 2 and "乙：" in m["texts"]["甲"] for m in kinds))
        self.assertTrue(any(m.get("stage") == "summary" and m["thread"] == root["id"] for m in kinds))
        self.assertTrue(any(m.get("code") == "discuss-done" for m in room.store.messages))

    def test_spoken_debate_in_quick_chat_assigns_sides_and_rebuts_peer(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cfg = Config(host="127.0.0.1", port=0, room_id="family", room_title="测试房间", room_subtitle="", owner="主人",
                     reply_timeout=30, context_messages=6, post_token="", data_dir=Path(tmp.name),
                     members=[Member("甲", "甲", "#888", "echo"), Member("乙", "乙", "#888", "echo")])
        room = Room(cfg)
        room.start(background=False)
        root = room.owner_say("@甲 @乙 你们俩辩论一下这个话题，正方第一种，反方第二种，自己选不要冲突", "chat")
        self.assertEqual(root["members"], ["甲", "乙"])
        self.assertEqual(root["debate_roles"], {"甲": "正方", "乙": "反方"})
        end = time.time() + 8
        while time.time() < end and not any(m.get("code") == "debate-done" for m in room.store.messages):
            time.sleep(0.05)
        first = {m["from"]: m for m in room.store.messages
                 if m.get("kind") == "say" and m.get("reply_to") == root["id"] and m.get("from") in ("甲", "乙")}
        self.assertEqual(set(first), {"甲", "乙"})
        round_two = next(m for m in room.store.messages if m.get("kind") == "discuss" and m.get("debate"))
        self.assertIn(f"#{first['乙']['id']} 乙：", round_two["texts"]["甲"])
        self.assertIn(f"#{first['甲']['id']} 甲：", round_two["texts"]["乙"])
        self.assertEqual(round_two["debate_roles"], root["debate_roles"])
        self.assertTrue(any(m.get("code") == "debate-done" for m in room.store.messages))
        self.assertFalse(any(m.get("stage") == "summary" and m.get("thread") == root["id"]
                             for m in room.store.messages))

    def test_spoken_role_correction_follows_debate_but_casual_chat_does_not(self):
        root = self.room.owner_say("@回声 @安静 你们辩论一下，正方甲反方乙", "chat")
        self.assertTrue(root["debate"])
        corrected = self.room.owner_say("@回声 @安静 你俩冲突了，安静正方，回声反方", "chat")
        self.assertEqual(corrected["thread"], root["id"])
        self.assertEqual(corrected["debate_roles"], {"回声": "反方", "安静": "正方"})
        self.assertIn(root["text"], self.room._discussion_context(root["id"], corrected["id"]))
        casual = self.room.owner_say("@回声 @安静 晚上好，讨论一下今天的天气", "chat")
        self.assertFalse(casual.get("discuss"))
        self.assertIsNone(casual.get("thread"))
        no_debate = self.room.owner_say("@回声 @安静 别辩论了，喝口水", "chat")
        self.assertFalse(no_debate.get("debate"))

    def test_discussion_follow_up_supersedes_old_round_and_uses_same_topic(self):
        self.assertEqual(self.call("/api/master", {"text": "补充", "topic": 99999})[0], 400)
        _, root = self.call("/api/master", {"text": "设计房间首页", "mode": "discuss"})
        self.wait_for(lambda m: m.get("from") == "回声" and m.get("reply_to") == root["id"])
        self.call("/api/master", {"text": "不相关的闲聊", "mode": "chat"})
        code, turn = self.call("/api/master", {"text": "优先照顾手机用户", "topic": root["id"]})
        self.assertEqual(code, 200)
        self.wait_for(lambda m: m.get("from") == "回声" and m.get("reply_to") == turn["id"])
        self.call("/api/post", {"from": "安静", "reply_to": root["id"], "text": "旧要求的看法"})
        summary = self.wait_for(lambda m: m.get("stage") == "summary" and m.get("discussion_turn") == turn["id"])
        self.assertEqual(summary["thread"], root["id"])
        self.assertIn("设计房间首页", summary["text"])
        self.assertIn("优先照顾手机用户", summary["text"])
        self.assertNotIn("不相关的闲聊", summary["text"])
        self.assertFalse(any(m.get("discussion_parent") == root["id"] for m in self.room.store.after(0)))

    def test_collaboration_stop_marker_blocks_restart_resume(self):
        with tempfile.TemporaryDirectory() as directory:
            cfg = replace(self.cfg, data_dir=Path(directory))
            first = Room(cfg)
            root = first.owner_say("一起做", "collaborate", rounds=3)["id"]
            first.store.append({"from": "system", "kind": "system", "code": "collaborate-stop",
                                "thread": root, "discussion_turn": root, "text": "停止协作"})
            resumed = Room(cfg)
            resumed._resume()
            original = resumed.store.find(lambda m: m["id"] == root)
            self.assertIsNone(resumed._targets(original))
            self.assertNotIn(root, resumed.rounds)
            self.assertEqual(resumed.lanes["回声"].qsize(), 0)
            self.assertIsNone(resumed.store.find(lambda m: m.get("discussion_parent") == root))

    def test_stop_active_collaboration_from_owner_ui(self):
        _, accepted = self.call("/api/master", {"text": "一起做", "mode": "collaborate", "rounds": 3})
        root = accepted["id"]
        self.assertIn(root, self.call("/api/busy")[1]["active_collaborations"])
        code, result = self.call("/api/collaboration/stop", {"thread": root})
        self.assertEqual(code, 200)
        self.assertTrue(result["stopped"])
        self.assertEqual(self.call("/api/busy")[1]["active_collaborations"], [])
        self.assertEqual(self.call("/api/busy")[1]["open_rounds"], [])
        self.assertFalse(self.call("/api/collaboration/stop", {"thread": root})[1]["stopped"])
        self.assertEqual(self.call("/api/post", {"from": "安静", "reply_to": root, "text": "迟到回复"})[0], 409)
        self.assertIsNone(self.room.store.find(lambda m: m.get("discussion_parent") == root))

    def test_workbuddy_stop_command_bypasses_the_delivery_lane(self):
        with tempfile.TemporaryDirectory() as directory:
            cfg = replace(self.cfg, data_dir=Path(directory), members=[
                Member("阿茶", "腾", "#888", "workbuddy_native", {"session_id": "local"})])
            room = Room(cfg)
            adapter = room.adapters["阿茶"]
            adapter.request_interrupt = Mock(return_value=True)
            adapter.interrupt = Mock(return_value=Result(
                True, "interrupt-confirmed", "原请求已取消",
                evidence={"state": "cancelled", "request_id": "native"}))
            original = room.emit({"from": cfg.owner, "kind": "say", "text": "安装", "members": ["阿茶"]})
            room.rounds[original["id"]] = {"阿茶": "sending"}
            room.inflight["阿茶"] = original["id"]
            control = room.owner_say("@阿茶 停止当前任务")
            self.assertEqual(control["target_id"], original["id"])
            self.assertEqual(control["members"], [])
            self.assertEqual(room.lanes["阿茶"].qsize(), 0)
            adapter.request_interrupt.assert_called_once_with(original["id"], control["id"])
            end = time.time() + 2
            while time.time() < end and not room.store.find(
                    lambda m: m.get("code") == "interrupt-confirmed"):
                time.sleep(0.01)
            status = room.store.find(lambda m: m.get("code") == "interrupt-confirmed")
            self.assertEqual(status["reply_to"], control["id"])
            self.assertEqual(status["evidence"]["state"], "cancelled")
            self.assertFalse(any(m.get("from") == "阿茶" for m in room.store.after(0)))

    def test_workbuddy_stop_without_active_request_never_sends_a_prompt(self):
        with tempfile.TemporaryDirectory() as directory:
            cfg = replace(self.cfg, data_dir=Path(directory), members=[
                Member("阿茶", "腾", "#888", "workbuddy_native", {"session_id": "local"})])
            room = Room(cfg)
            adapter = room.adapters["阿茶"]
            adapter.request_interrupt = Mock()
            control = room.owner_say("@阿茶 停止当前任务")
            adapter.request_interrupt.assert_not_called()
            self.assertEqual(room.lanes["阿茶"].qsize(), 0)
            self.assertIsNotNone(room.store.find(
                lambda m: m.get("reply_to") == control["id"]
                and m.get("code") == "interrupt-not-active"))

    def test_owner_all_stop_does_not_queue_new_model_work(self):
        original = {n: lane.qsize() for n, lane in self.room.lanes.items()}
        control = self.room.owner_say("停，所有人都停，你们都卡死了")
        self.assertEqual(control["members"], [])
        self.assertEqual(control["control"], "stop-all")
        self.assertEqual({n: lane.qsize() for n, lane in self.room.lanes.items()}, original)

    def test_collaboration_stops_only_on_all_reports_or_round_limit(self):
        for value in (None, 0, True, 51, "2"):
            self.assertEqual(self.call("/api/master", {"text": "一起工作", "mode": "collaborate", "rounds": value})[0], 400)
        code, accepted = self.call("/api/master", {"text": "五十轮验收", "mode": "collaborate", "rounds": 50})
        self.assertEqual(code, 200)
        self.assertEqual(accepted["collaboration_topic"], accepted["id"])
        self.assertEqual(self.room.store.find(lambda m: m["id"] == accepted["id"])["round_limit"], 50)

        for last_report, expected_pending in (("【完成】\n交付乙，核验通过", []), ("【进行中】还差验证", ["安静"])):
            with self.subTest(last_report=last_report), tempfile.TemporaryDirectory() as directory:
                cfg = Config(host="127.0.0.1", port=0, room_id="family", room_title="测试", room_subtitle="", owner="主人",
                             reply_timeout=30, context_messages=6, post_token="", data_dir=Path(directory),
                             members=self.cfg.members)
                room = Room(cfg)
                root = room.owner_say("一起做两项任务", "collaborate", rounds=2 if expected_pending else 3)
                room.member_say("回声", "【完成】\n交付甲，核验通过", root["id"], "echo")
                room.member_say("安静", "【同意】", root["id"], "echo")
                second = room.store.find(lambda m: m.get("discussion_parent") == root["id"])
                self.assertEqual(second["members"], ["安静"])
                self.assertEqual(second["mode"], "task")
                self.assertIn("交付甲", second["texts"]["安静"])
                room.member_say("安静", last_report, second["id"], "echo")
                summary = room.store.find(lambda m: m.get("discussion_parent") == second["id"])
                self.assertEqual(summary["stage"], "summary")
                self.assertEqual(summary["work_pending"], expected_pending)
                room.member_say(summary["members"][0], "汇总文字", summary["id"], "echo")
                outcome = room.store.find(lambda m: m.get("code") == "collaborate-done")
                self.assertEqual(outcome["work_pending"], expected_pending)
                self.assertEqual("协作未完成" in outcome["text"], bool(expected_pending))

    def test_collaboration_supplements_do_not_restart_or_reset_work(self):
        _, res = self.call("/api/master", {"text": "一起做", "mode": "collaborate", "rounds": 3})
        root = res["id"]
        self.assertEqual(res["collaboration_topic"], root)
        for attach in ({"topic": root}, {"mode": "collaborate", "rounds": 8}):
            code, res = self.call("/api/master", {"text": "优先移动端", **attach})
            self.assertEqual(code, 200)
            self.assertEqual(res["collaboration_topic"], root)
            note = self.room.store.find(lambda m: m["id"] == res["id"])
            self.assertTrue(note["collaboration_note"])
            self.assertNotIn(note["id"], self.room.rounds)
            self.assertIsNone(self.room._targets(note))
        child = self.wait_for(lambda m: m.get("discussion_parent") == root)
        self.assertEqual(child["round"], 2)
        self.assertEqual(child["round_limit"], 3)
        self.assertIn("优先移动端", child["texts"]["安静"])

    def test_collaboration_late_supplement_is_saved_without_reopening(self):
        with tempfile.TemporaryDirectory() as directory:
            cfg = Config(host="127.0.0.1", port=0, room_id="family", room_title="测试", room_subtitle="", owner="主人",
                         reply_timeout=30, context_messages=6, post_token="", data_dir=Path(directory),
                         members=self.cfg.members)
            room = Room(cfg)
            root = room.owner_say("一起做", "collaborate", rounds=1)["id"]
            for name in room.names:
                room.member_say(name, "【完成】\n核验通过", root, "echo")
            summary = room.store.find(lambda m: m.get("stage") == "summary")
            note = room.owner_say("新约束", topic=root)
            self.assertTrue(note["during_summary"])
            self.assertNotIn(note["id"], room.rounds)
            room.member_say(summary["members"][0], "汇总", summary["id"], "echo")
            outcome = room.store.find(lambda m: m.get("code") == "collaborate-done")
            self.assertIn("未纳入本次汇总", outcome["text"])
            with self.assertRaisesRegex(ValueError, "已结束"):
                room.owner_say("不要重开", topic=root)

    def test_collaboration_skips_members_waiting_for_permission(self):
        _, res = self.call("/api/master", {"text": "一起做", "mode": "collaborate", "rounds": 3})
        root = res["id"]
        self.assertEqual(self.call("/api/post", {"from": "安静", "reply_to": root,
                                               "text": "【待授权】需要批准生产发布"})[0], 200)
        child = self.wait_for(lambda m: m.get("discussion_parent") == root)
        self.assertEqual(child["members"], ["回声"])
        self.assertIn("安静", child["work_waiting"])
        self.assertIn("安静", child["work_pending"])


class ShareWheelRoomTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = Config(host="127.0.0.1", port=0, room_id="family", room_title="测试房间", room_subtitle="", owner="主人",
                          reply_timeout=1, context_messages=6, post_token="", data_dir=Path(self.tmp.name),
                          members=[Member("Alice", "爱", "#888", "echo"), Member("Bob", "波", "#888", "echo"),
                                   Member("Cindy", "辛", "#888", "silent")])
        self.room = Room(self.cfg)
        code_root = Path(self.tmp.name) / "code-root"
        code_root.mkdir()
        (Path(self.tmp.name) / "code-approval").mkdir()
        self.room.guard = CodeGuard(code_root, self.cfg.data_dir)
        self.room.start()

    def tearDown(self):
        self.tmp.cleanup()

    def wait_for(self, pred, seconds=5):
        end = time.time() + seconds
        while time.time() < end:
            hit = [m for m in self.room.store.messages if pred(m)]
            if hit:
                return hit[0]
            time.sleep(0.05)
        self.fail("等不到预期消息")

    def test_share_reply_is_normal_member_say_and_invites_two_peers(self):
        choices = iter(["Alice", "bilibili", 2, "Bob", "Cindy"])
        with patch("hearth.server.secrets.choice", side_effect=lambda seq: next(choices)):
            item = self.room.spin_share_wheel(force=True)
        self.assertEqual(item["share_sharer"], "Alice")
        self.assertEqual(item["share_discussants"], ["Bob", "Cindy"])
        self.assertEqual(list(self.room.rounds[item["id"]]), ["Alice"])
        share = self.wait_for(lambda m: m.get("reply_to") == item["id"] and m.get("from") == "Alice")
        self.assertEqual(share["kind"], "say")
        self.assertNotIn("share_wheel", share)
        ping = self.wait_for(lambda m: m.get("peer_ping") and m.get("share_wheel"))
        self.assertEqual(ping["peer_group"], ["Alice", "Bob", "Cindy"])
        self.assertEqual(ping["members"], ["Bob", "Cindy"])
        self.assertEqual(ping["peer_round"], 1)
        self.assertIn("Alice", ping["text"])
        prompt = ping["texts"]["Bob"]
        self.assertIn("自然地接一两句", prompt)
        self.assertNotIn("群友点名", prompt)
        self.assertNotIn("第 1/10 轮", prompt)
        self.assertNotIn("讨论", prompt)

    def test_share_prompts_forbid_fake_links_credentials_and_file_work(self):
        for topic in ("weather", "news", "bilibili"):
            prompt = self.room._share_prompt(topic)
            self.assertIn("不要改文件", prompt)
            self.assertIn("不要说自己是被抽中", prompt)
            self.assertNotIn("轮到你", prompt)
            self.assertNotIn("转盘", prompt)
            self.assertNotIn("登录态", prompt) if topic != "bilibili" else self.assertIn("不要使用账号登录态", prompt)
        self.assertIn("不要编 AV/BV 号", self.room._share_prompt("bilibili"))
        self.assertIn("不要编新闻", self.room._share_prompt("news"))


    def test_share_sharer_rotates_before_repeating(self):
        self.room.store.append({"from": "system", "kind": "chore", "request_type": "share-wheel",
                                "share_sharer": "Alice", "share_topic": "weather"})
        choices = iter(["Bob", "news", 1, "Cindy"])
        with patch("hearth.server.secrets.choice", side_effect=lambda seq: next(choices)):
            item = self.room.spin_share_wheel(force=True)
        self.assertEqual(item["share_sharer"], "Bob")
        self.assertNotEqual(item["share_sharer"], "Alice")

    def test_consecutive_duplicate_share_is_voided_and_redrawn(self):
        for sharer in ("Cindy", "Bob", "Alice"):
            self.room.store.append({"from": "system", "kind": "chore", "request_type": "share-wheel",
                                    "share_sharer": sharer, "share_topic": "weather"})
        before = sum(1 for m in self.room.store.messages if m.get("request_type") == "share-wheel")
        choices = iter(["Alice", "Bob", "news", 1, "Cindy"])
        with patch("hearth.server.secrets.choice", side_effect=lambda seq: next(choices)):
            item = self.room.spin_share_wheel(force=True)
        after = sum(1 for m in self.room.store.messages if m.get("request_type") == "share-wheel")
        self.assertEqual(item["share_sharer"], "Bob")
        self.assertEqual(after, before + 1)

    def test_failed_share_respins_without_failed_member(self):
        choices = iter(["Cindy", "weather", 1, "Alice",
                        "Alice", "news", 1, "Bob"])
        with patch("hearth.server.secrets.choice", side_effect=lambda seq: next(choices)):
            item = self.room.spin_share_wheel(force=True)
            self.assertEqual(item["share_sharer"], "Cindy")
            retry = self.wait_for(lambda m: m.get("request_type") == "share-wheel"
                                  and m.get("share_retry") == 1)
        self.assertEqual(retry["share_sharer"], "Alice")
        self.assertIn("Cindy", retry["share_excluded"])

    def test_company_scope_wording_uses_room_scope(self):
        self.cfg.room_scope = "公司"
        brief = self.room.files.brief({}, member="Alice")
        self.assertIn("公司群档案", brief)
        self.assertIn("公司工程记忆", brief)
        self.assertNotIn("家庭群档案", brief)

    def test_spin_waits_when_room_is_busy(self):
        busy = self.room.owner_say("@Alice 说一句", "chat")
        self.assertIsNone(self.room.spin_share_wheel())


if __name__ == "__main__":
    unittest.main()


class DolaCapabilityRoomTest(unittest.TestCase):
    """Synthetic dola routing fixtures; the native CDP call is always mocked."""

    def make_room(self, tmp):
        cfg = Config(host="127.0.0.1", port=0, room_id="family", room_title="测试房间", room_subtitle="", owner="主人",
                     reply_timeout=30, context_messages=6, post_token="", data_dir=Path(tmp) / "data",
                     members=[Member("dola", "豆", "#d00", "doubao_cdp",
                                     {"enabled": True, "allow_debug_bridge": True, "timeout_sec": 30})])
        room = Room(cfg)
        code_root = Path(tmp) / "code-root"
        code_root.mkdir()
        (cfg.data_dir / "code-approval").mkdir(parents=True)
        room.guard = CodeGuard(code_root, cfg.data_dir)
        room.start(background=False)
        return room

    def wait_for(self, room, pred, seconds=4):
        end = time.time() + seconds
        while time.time() < end:
            hit = [m for m in room.store.messages if pred(m)]
            if hit:
                return hit[0]
            time.sleep(0.03)
        self.fail("等不到预期的消息")

    def test_room_api_publicly_marks_dola_as_text_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            room = self.make_room(tmp)
            httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(room))
            httpd.daemon_threads = True
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            try:
                with NOPROXY.open(f"http://127.0.0.1:{httpd.server_address[1]}/api/room", timeout=5) as response:
                    payload = json.loads(response.read())
            finally:
                httpd.shutdown()
                httpd.server_close()
            member = next(m for m in payload["members"] if m["name"] == "dola")
            self.assertEqual(member["capabilities"], ["text"])

    def test_text_task_dispatches_to_dola_and_returns_native_final_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            room = self.make_room(tmp)
            adapter = room.adapters["dola"]

            def fake_call(action, **kwargs):
                receipt = {
                    "ok": True, "code": "replied", "reply": "文本总结完成", "state": "completed",
                    "delivery_in_progress": False,
                    "evidence": {"source": "doubao-desktop-cdp-sse", "state": "completed",
                                  "native_completed": True, "final_block": True,
                                  "request_marker": kwargs["request_marker"], "conversation_id": "conv-test"},
                }
                adapter._write(Path(kwargs["journal_path"]), receipt)
                return receipt

            with patch.object(adapter, "_call", side_effect=fake_call) as call:
                item = room.owner_say("@dola 请用一句话总结这段文字", "task")
                reply = self.wait_for(room, lambda m: m.get("from") == "dola" and m.get("reply_to") == item["id"])

            self.assertEqual(reply["via"], "doubao_cdp")
            self.assertEqual(reply["text"], "文本总结完成")
            self.assertTrue(reply["evidence"]["native_completed"])
            self.assertEqual(call.call_count, 1)
            self.assertIn("请用一句话总结这段文字", call.call_args.kwargs["prompt"])
            self.assertNotIn("required_capabilities", room.store.find(lambda m: m["id"] == item["id"]))

    def test_obvious_file_write_task_is_rejected_before_dola_delivery(self):
        with tempfile.TemporaryDirectory() as tmp:
            room = self.make_room(tmp)
            adapter = room.adapters["dola"]
            adapter.deliver = Mock(side_effect=AssertionError("must not deliver"))
            item = room.owner_say("@dola 请创建一个 result.txt 文件并写入结果", "task")
            status = self.wait_for(room, lambda m: m.get("reply_to") == item["id"]
                                   and m.get("code") == "unsupported-capability")

            self.assertEqual(status["state"], "unsupported")
            self.assertIn("创建或修改文件", status["text"])
            self.assertIn("不会假报原生完成", status["text"])
            self.assertIn("file-output", item["required_capabilities"])
            self.wait_for(room, lambda m: m.get("code") == "round-closed" and m.get("reply_to") == item["id"])
            adapter.deliver.assert_not_called()
            self.assertFalse((adapter.workdir / f"receipt-{item['id']}.json").exists())
            self.assertFalse(any(m.get("from") == "dola" and m.get("kind") == "say"
                                 and m.get("reply_to") == item["id"] for m in room.store.messages))

    def test_attachment_task_is_rejected_before_dola_delivery(self):
        with tempfile.TemporaryDirectory() as tmp:
            room = self.make_room(tmp)
            adapter = room.adapters["dola"]
            adapter.deliver = Mock(side_effect=AssertionError("must not deliver"))
            file_item, created = room.files.upload("说明.md", "# 说明\n".encode(), room.cfg.owner, "document",
                                                   family_only=True, redacted=True)
            self.assertTrue(created)
            item = room.owner_say("@dola 看一下附件", "chat", [file_item["id"]])
            status = self.wait_for(room, lambda m: m.get("reply_to") == item["id"]
                                   and m.get("code") == "unsupported-capability")

            self.assertEqual(status["state"], "unsupported")
            self.assertIn("读取附件或文件", status["text"])
            self.assertIn("file-input", item["required_capabilities"])
            self.wait_for(room, lambda m: m.get("code") == "round-closed" and m.get("reply_to") == item["id"])
            adapter.deliver.assert_not_called()
            self.assertFalse((adapter.workdir / f"receipt-{item['id']}.json").exists())

    def test_legacy_file_task_without_persisted_requirement_is_blocked_before_delivery(self):
        with tempfile.TemporaryDirectory() as tmp:
            room = self.make_room(tmp)
            adapter = room.adapters["dola"]
            adapter.deliver = Mock(side_effect=AssertionError("must not deliver"))
            item = room.emit({"from": room.cfg.owner, "kind": "say", "mode": "task",
                              "members": ["dola"], "text": "@dola 请创建一个 legacy.txt 文件"})
            room._enqueue(item, ["dola"])
            status = self.wait_for(room, lambda m: m.get("reply_to") == item["id"]
                                   and m.get("code") == "unsupported-capability")

            self.assertEqual(status["state"], "unsupported")
            self.assertNotIn("required_capabilities", item)
            self.wait_for(room, lambda m: m.get("code") == "round-closed" and m.get("reply_to") == item["id"])
            adapter.deliver.assert_not_called()

    def test_file_capability_follows_root_into_later_discussion_rounds(self):
        with tempfile.TemporaryDirectory() as tmp:
            room = self.make_room(tmp)
            adapter = room.adapters["dola"]
            adapter.deliver = Mock(side_effect=AssertionError("must not deliver"))
            file_item, _ = room.files.upload("说明.md", "# 说明\n".encode(), room.cfg.owner, "document",
                                             family_only=True, redacted=True)
            root = room.owner_say("@dola 讨论一下附件", "discuss", [file_item["id"]])
            self.wait_for(room, lambda m: m.get("reply_to") == root["id"]
                          and m.get("code") == "unsupported-capability")
            # Simulate an in-flight legacy root that predates the persisted field:
            # the lane must still inherit the requirement from the root attachment.
            root.pop("required_capabilities", None)
            child = room.emit({"from": "system", "kind": "discuss", "thread": root["id"],
                               "discussion_turn": root["id"], "members": ["dola"], "mode": "chat",
                               "text": "讨论第 2 轮", "texts": {"dola": "继续讨论附件"}})
            room._track_discussion(child)
            room._enqueue(child, ["dola"])
            status = self.wait_for(room, lambda m: m.get("reply_to") == child["id"]
                                   and m.get("code") == "unsupported-capability")
            self.wait_for(room, lambda m: m.get("code") == "discuss-done"
                          and m.get("discussion_parent") == child["id"])

            self.assertEqual(status["state"], "unsupported")
            self.assertNotIn("required_capabilities", child)
            adapter.deliver.assert_not_called()

    def test_room_memory_file_collection_is_not_sent_to_text_only_dola(self):
        with tempfile.TemporaryDirectory() as tmp:
            room = self.make_room(tmp)
            adapter = room.adapters["dola"]
            adapter.deliver = Mock(side_effect=AssertionError("must not deliver"))
            item = room.request_memories(["dola"])
            status = self.wait_for(room, lambda m: m.get("reply_to") == item["id"]
                                   and m.get("code") == "unsupported-capability")

            self.assertEqual(status["state"], "unsupported")
            self.assertIn("创建或修改文件", status["text"])
            self.wait_for(room, lambda m: m.get("code") == "round-closed" and m.get("reply_to") == item["id"])
            adapter.deliver.assert_not_called()
            self.assertFalse((adapter.workdir / f"receipt-{item['id']}.json").exists())


if __name__ == "__main__":
    unittest.main()
