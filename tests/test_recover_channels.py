"""Recovery must only act on verified idle sessions and detected DSH ports."""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from recover_channels import dsh_check, grok_app_snapshot, last_room_failures, workbuddy_check


class RecoveryTest(unittest.TestCase):
    def test_dsh_port_is_updated_only_after_matching_session_probe(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = Path(tmp) / "dsh-bridge.mjs"
            bridge.touch()
            runtime = Path(tmp) / ".runtime"
            runtime.mkdir()
            cache = runtime / "dsh-web-port.txt"
            cache.write_text("12345\n", encoding="ascii")
            member = SimpleNamespace(options={"node": "node", "bridge": str(bridge), "session": "family"})
            runner = Mock(return_value=SimpleNamespace(
                returncode=0, stdout="session=family port=64014\n", stderr=""))
            self.assertEqual(dsh_check(member, False, runner)["state"], "ok")
            self.assertEqual(cache.read_text(encoding="ascii").strip(), "12345")
            self.assertEqual(dsh_check(member, True, runner)["action"], "updated_verified_dsh_port")
            self.assertEqual(cache.read_text(encoding="ascii").strip(), "64014")
            runner.return_value.stdout = "session=company port=64014\n"
            self.assertEqual(dsh_check(member, True, runner)["state"], "down")
            self.assertEqual(cache.read_text(encoding="ascii").strip(), "64014")

    def test_error_session_is_woken_only_when_room_idle(self):
        adapter = Mock()
        adapter.selftest.return_value = {"ok": True, "state": "error"}
        adapter._call.return_value = {"ok": True, "detail": "runtime connected"}
        self.assertEqual(workbuddy_check(adapter, False)["state"], "busy")
        adapter._call.assert_not_called()
        adapter.selftest.return_value["has_running_background_tasks"] = True
        self.assertEqual(workbuddy_check(adapter, True)["state"], "busy")
        adapter._call.assert_not_called()
        adapter.selftest.return_value["has_running_background_tasks"] = False
        self.assertEqual(workbuddy_check(adapter, True)["action"], "woke_idle_runtime")
        adapter._call.assert_called_once_with("recover")

    def test_connected_worker_with_last_turn_error_is_not_reset(self):
        adapter = Mock()
        adapter.selftest.return_value = {
            "ok": True, "state": "error", "connection_state": "connected", "has_live_worker": True,
        }
        result = workbuddy_check(adapter, True)
        self.assertEqual(result["state"], "runtime-ready")
        adapter._call.assert_not_called()

    def test_same_error_is_not_woken_repeatedly(self):
        with tempfile.TemporaryDirectory() as tmp:
            adapter = Mock()
            adapter.workdir = Path(tmp)
            adapter.opt = {"session_id": "family"}
            adapter.selftest.return_value = {"ok": True, "state": "error"}
            adapter._call.return_value = {"ok": True, "detail": "runtime connected"}
            receipt = adapter.workdir / "receipt-12.json"
            receipt.write_text("{}", encoding="utf-8")
            self.assertEqual(workbuddy_check(adapter, True)["state"], "runtime-ready")
            self.assertEqual(workbuddy_check(adapter, True)["state"], "degraded")
            adapter._call.assert_called_once_with("recover")
            (adapter.workdir / "receipt-13.json").write_text("{}", encoding="utf-8")
            self.assertEqual(workbuddy_check(adapter, True)["state"], "runtime-ready")
            self.assertEqual(adapter._call.call_count, 2)

    def test_late_reply_clears_only_its_own_recent_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = SimpleNamespace(data_dir=Path(tmp), room_id="family", owner="主人")
            events = [
                {"id": 1, "from": "主人", "kind": "say"},
                {"id": 2, "from": "system", "kind": "status", "seat": "团子",
                 "state": "failed", "code": "refused", "reply_to": 1},
                {"id": 3, "from": "system", "kind": "status", "seat": "小满",
                 "state": "failed", "code": "timeout", "reply_to": 1},
                {"id": 4, "from": "团子", "kind": "say", "reply_to": 1},
            ]
            (Path(tmp) / "family.jsonl").write_text(
                "".join(json.dumps(event, ensure_ascii=False) + "\n" for event in events),
                encoding="utf-8")
            self.assertEqual(last_room_failures(cfg), {"小满": "timeout"})

    def test_grok_app_snapshot_never_treats_an_indexed_agent_as_live(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "logs").mkdir()
            (root / "settings.json").write_text('{"lastSessionId":"app-1"}', encoding="utf-8")
            (root / "sessions_index.json").write_text(
                '[{"id":"app-1","agentSessionId":"agent-1"}]', encoding="utf-8")
            (root / "logs" / "app.log.2026-11-26").write_text(
                "2026-11-26T07:00:00.000000Z session: connect session_open_ok session=app-1\n"
                "2026-11-26T07:01:00.000000Z session: connect session_open_fail session=app-1\n",
                encoding="utf-8")
            result = grok_app_snapshot(root)
            self.assertEqual(result["state"], "recorded-failure")
            self.assertTrue(result["indexed_agent"])
