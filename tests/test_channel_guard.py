import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from hearth.channel_guard import inspect


class BindingGuardTest(unittest.TestCase):
    def test_uncertain_delivery_never_counts_as_ready(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            qwen = root / "agents" / "千问"
            qwen.mkdir(parents=True)
            (qwen / "qwenwork-session.json").write_text(json.dumps({
                "session_path": "/app/chat/11111111-1111-1111-1111-111111111111"}), encoding="utf-8")
            (qwen / "qwenwork-turn-4.json").write_text('{"state":"unconfirmed"}', encoding="utf-8")
            config = SimpleNamespace(data_dir=root, members=[SimpleNamespace(
                name="千问", adapter="qwenwork_webview", options={})])
            status = inspect(config, {"千问": {"state": "ok"}})["千问"]
            self.assertTrue(status["bound"])
            self.assertTrue(status["uncertain_delivery"])
            self.assertFalse(status["ready"])
            (qwen / "qwenwork-turn-4.json").write_text('{"state":"completed"}', encoding="utf-8")
            self.assertTrue(inspect(config, {"千问": {"state": "ok"}})["千问"]["ready"])
