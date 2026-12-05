"""Doubao CDP adapter tests; all native calls are mocked."""

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from hearth.adapters.doubao_cdp import DoubaoCdp  # noqa: E402
from hearth.config import Member  # noqa: E402


def make_adapter(tmp, **options):
    member = Member("dola", "豆", "#d00", "doubao_cdp",
                    {"enabled": True, "allow_debug_bridge": True, "timeout_sec": 30, **options})
    cfg = SimpleNamespace(room_title="测试房间", owner="主人", reply_timeout=200, port=7931,
                          data_dir=Path(tmp))
    return DoubaoCdp(member, cfg, Path(tmp) / "agent")


def completed_receipt(adapter, message, reply="收到"):
    marker = adapter._marker(message)
    evidence = {"source": "doubao-desktop-cdp-sse", "state": "completed",
                "native_completed": True, "final_block": True,
                "request_marker": marker, "conversation_id": "conv-1"}
    return {"ok": True, "code": "replied", "reply": reply, "state": "completed",
            "delivery_in_progress": False, "evidence": evidence}


class DoubaoCdpTest(unittest.TestCase):
    def test_adapter_declares_text_only_capabilities(self):
        with tempfile.TemporaryDirectory() as tmp:
            adapter = make_adapter(tmp)
            self.assertEqual(adapter.capabilities, frozenset({"text"}))
            self.assertTrue(adapter.supports("text"))
            self.assertFalse(adapter.supports("file-input"))
            self.assertFalse(adapter.supports("file-output"))

    def test_disabled_and_unauthorized_health_are_honest(self):
        with tempfile.TemporaryDirectory() as tmp:
            adapter = make_adapter(tmp, enabled=False)
            self.assertEqual(adapter.health()[0], "down")
            adapter = make_adapter(tmp, allow_debug_bridge=False)
            state, detail = adapter.health()
            self.assertEqual(state, "warn")
            self.assertIn("allow_debug_bridge", detail)

    def test_completed_receipt_is_reused_without_another_call(self):
        with tempfile.TemporaryDirectory() as tmp:
            adapter = make_adapter(tmp)
            message = {"id": 7, "text": "你好", "ts": "2026-11-28T12:00:00"}
            adapter._write(adapter._receipt_path(7), completed_receipt(adapter, message))
            with patch.object(adapter, "_call", side_effect=AssertionError("must not call")):
                result = adapter.deliver(message, [])
            self.assertTrue(result.ok)
            self.assertEqual(result.code, "replied")
            self.assertEqual(result.reply, "收到")
            self.assertEqual(result.evidence["conversation_id"], "conv-1")
            self.assertEqual(result.evidence["reply_sha256"],
                             hashlib.sha256("收到".encode("utf-8")).hexdigest())

    def test_unconfirmed_receipt_never_submits_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            adapter = make_adapter(tmp)
            message = {"id": 8, "text": "你好", "ts": "2026-11-28T12:00:00"}
            adapter._write(adapter._receipt_path(8), {
                "ok": False, "code": "delivery-unconfirmed", "state": "submitted",
                "detail": "上游已接受但未核验", "delivery_in_progress": False})
            with patch.object(adapter, "_call", side_effect=AssertionError("must not call")):
                result = adapter.deliver(message, [])
            self.assertFalse(result.ok)
            self.assertEqual(result.code, "delivery-unconfirmed")

    def test_success_requires_completed_journal_not_only_stdout(self):
        with tempfile.TemporaryDirectory() as tmp:
            adapter = make_adapter(tmp)
            message = {"id": 9, "text": "你好", "ts": "2026-11-28T12:00:00"}

            def fake_call(action, **kwargs):
                receipt = completed_receipt(adapter, message, "完成")
                adapter._write(Path(kwargs["journal_path"]), {**receipt, "state": "completed",
                                                            "owner_id": 9, "delivery_in_progress": False})
                return receipt

            with patch.object(adapter, "_call", side_effect=fake_call) as call:
                result = adapter.deliver(message, [])
            self.assertTrue(result.ok)
            self.assertEqual(result.reply, "完成")
            payload = call.call_args.kwargs
            self.assertEqual(payload["action"] if "action" in payload else "deliver", "deliver")
            self.assertRegex(payload["prompt"], r"HEARTH-REQUEST-[0-9a-f]{24}")
            self.assertTrue(Path(payload["journal_path"]).is_file())
            self.assertTrue(Path(payload["stop_marker"]).name.startswith("interrupt-9"))

    def test_chat_prompt_bounds_group_brief_and_context(self):
        with tempfile.TemporaryDirectory() as tmp:
            adapter = make_adapter(tmp)
            message = {"id": 12, "text": "在吗", "mode": "chat",
                       "group_brief": "长" * 20000, "group_context": "文" * 20000,
                       "ts": "2026-11-28T12:00:00"}
            context = [{"from": "主人", "text": "旧" * 5000, "kind": "say"}]
            prompt, marker = adapter._prompt(message, context)
            self.assertIsNotNone(prompt)
            self.assertLessEqual(len(prompt), adapter.MAX_PROMPT_CHARS)
            self.assertIn(marker, prompt)
            self.assertNotIn("长" * 5000, prompt)

    def test_stop_marker_blocks_before_send(self):
        with tempfile.TemporaryDirectory() as tmp:
            adapter = make_adapter(tmp)
            message = {"id": 10, "text": "停", "ts": "2026-11-28T12:00:00"}
            adapter.request_interrupt(10, 99)
            with patch.object(adapter, "_call", side_effect=AssertionError("must not call")):
                result = adapter.deliver(message, [])
            self.assertEqual(result.code, "stopped-before-send")

    def test_recover_delivery_only_publishes_completed_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            adapter = make_adapter(tmp)
            message = {"id": 11, "text": "你好", "ts": "2026-11-28T12:00:00"}
            posted = []
            adapter.late = lambda msg, reply, evidence=None: posted.append((msg["id"], reply, evidence))
            self.assertFalse(adapter.recover_delivery(message))
            adapter._write(adapter._receipt_path(11), completed_receipt(adapter, message, "恢复"))
            self.assertTrue(adapter.recover_delivery(message))
            self.assertEqual(posted, [(11, "恢复", posted[0][2])])
            self.assertEqual(posted[0][2]["conversation_id"], "conv-1")


if __name__ == "__main__":
    unittest.main()
