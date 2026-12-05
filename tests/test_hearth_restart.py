import importlib.util
import json
import os
import tempfile
import unittest
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from hearth.server import HearthHTTPServer

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("hearth_cli", ROOT / "hearth.py")
hearth_cli = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hearth_cli)


class SilentHandler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass


class RestartSafetyTest(unittest.TestCase):
    def test_windows_server_rejects_a_duplicate_bind(self):
        if os.name == "nt":
            self.assertFalse(HearthHTTPServer.allow_reuse_address)
        first = HearthHTTPServer(("127.0.0.1", 0), SilentHandler)
        try:
            with self.assertRaises(OSError):
                HearthHTTPServer(("127.0.0.1", first.server_address[1]), SilentHandler)
        finally:
            first.server_close()

    def test_restart_lock_allows_only_one_waiter(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = SimpleNamespace(data_dir=Path(tmp))
            first = hearth_cli._acquire_restart_lock(cfg, 30)
            self.assertIsNotNone(first)
            try:
                self.assertIsNone(hearth_cli._acquire_restart_lock(cfg, 30))
            finally:
                first.unlink()
            second = hearth_cli._acquire_restart_lock(cfg, 30)
            self.assertIsNotNone(second)
            second.unlink()

    def test_stale_restart_lock_is_replaced(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = SimpleNamespace(data_dir=Path(tmp))
            stale = Path(tmp) / "restart.lock"
            stale.write_text(json.dumps({"pid": 99999999, "created_at": 1}), encoding="utf-8")
            acquired = hearth_cli._acquire_restart_lock(cfg, 30)
            self.assertEqual(acquired, stale)
            acquired.unlink()

    def test_stop_running_services_kills_each_listener_until_port_is_empty(self):
        cfg = SimpleNamespace()
        killed = []
        state = {"alive": True, "index": 0}

        def fake_alive(_cfg):
            return state["alive"]

        def fake_api(_cfg, path, timeout=10):
            self.assertEqual(path, "/api/health")
            return {"pid": (101, 102)[min(state["index"], 1)]}

        def fake_kill(pid):
            killed.append(pid)
            state["index"] += 1
            if len(killed) == 2:
                state["alive"] = False

        with patch.object(hearth_cli, "alive", side_effect=fake_alive), patch.object(
                hearth_cli, "api", side_effect=fake_api), patch.object(
                hearth_cli, "_kill_service", side_effect=fake_kill), patch.object(
                hearth_cli.time, "sleep", return_value=None):
            self.assertEqual(hearth_cli._stop_running_services(cfg), ([101, 102], True))


if __name__ == "__main__":
    unittest.main()
