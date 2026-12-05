import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import desktop_main
import first_run_migrate
import launcher
import room_handoff
import single_instance
import webview


class DesktopMainTest(unittest.TestCase):
    def test_existing_five_member_room_uses_its_history_and_old_icon(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "app"
            root.mkdir()
            config = Path(tmp) / "canonical.json"
            config.write_text(json.dumps({"host": "127.0.0.1", "port": 7931}), encoding="utf-8")
            with patch.object(desktop_main, "ROOT", root), patch.object(
                    first_run_migrate, "migrate"), patch.object(
                    room_handoff, "canonical_config", return_value=(config, {}, root)), patch.object(
                    room_handoff, "backend_matches", return_value=True), patch.object(
                    desktop_main, "import_room_data") as copy_fork, patch.object(
                    single_instance, "try_acquire", return_value=(True, None)), patch.object(
                    single_instance, "listen_show_event"), patch.object(
                    launcher, "port_open", return_value=True), patch.object(
                    launcher, "ensure", return_value={"status": "reused"}) as ensure, patch.object(
                    webview, "create_window"), patch.object(webview, "start") as start, patch.dict(
                    os.environ, {}, clear=False), patch.object(desktop_main.sys, "argv", ["Hearth.exe"]):
                desktop_main.main()
                self.assertEqual(os.environ["HEARTH_CONFIG"], str(config))
            copy_fork.assert_not_called()
            self.assertEqual(ensure.call_args.kwargs["port"], 7931)
            self.assertEqual(start.call_args.kwargs["icon"],
                             str(Path(desktop_main.__file__).resolve().parents[1] / "hearth" / "web" / "hearth.ico"))

    def test_invalid_existing_main_room_does_not_start_old_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "app"
            root.mkdir()
            candidate = Path(tmp) / "canonical.json"
            candidate.write_text("invalid", encoding="utf-8")
            with patch.object(desktop_main, "ROOT", root), patch.object(
                    first_run_migrate, "migrate"), patch.object(
                    room_handoff, "canonical_path", return_value=candidate), patch.object(
                    room_handoff, "canonical_config", return_value=None), patch.object(
                    desktop_main, "import_room_data") as copy_fork, patch.object(
                    launcher, "ensure") as ensure, patch.object(
                    single_instance, "try_acquire") as lock:
                with self.assertRaisesRegex(RuntimeError, "主群配置或历史无法核验"):
                    desktop_main.main()
            copy_fork.assert_not_called()
            ensure.assert_not_called()
            lock.assert_not_called()
