"""Regression coverage for wrong-turn and incomplete WorkBuddy replies."""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from hearth.adapters.acp_http import AcpHttp


class TranscriptTest(unittest.TestCase):
    def read(self, rows):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "session.jsonl"
            path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
            member = SimpleNamespace(options={"session_id": "session",
                                             "transcript_glob": str(path)})
            adapter = AcpHttp(member, None, Path(root) / "state")
            return adapter._read_answer("[via:HEARTH #10]")

    def test_keeps_first_record_in_small_file(self):
        self.assertEqual(self.read([
            {"role": "user", "content": "[via:HEARTH #10] hello"},
            {"type": "message", "role": "assistant", "status": "completed",
             "content": "This turn"},
        ]), "This turn")

    def test_does_not_use_next_turn_answer(self):
        self.assertIsNone(self.read([
            {"role": "user", "content": "[via:HEARTH #10] hello"},
            {"role": "user", "content": "[via:HEARTH #11] other"},
            {"type": "message", "role": "assistant", "status": "completed",
             "content": "Other turn"},
        ]))

    def test_does_not_publish_partial_answer(self):
        self.assertIsNone(self.read([
            {"role": "user", "content": "[via:HEARTH #10] hello"},
            {"type": "message", "role": "assistant", "status": "in_progress",
             "content": "Still working"},
        ]))

    def test_only_current_turn_final_text(self):
        self.assertEqual(self.read([
            {"role": "user", "content": "[via:HEARTH #10] hello"},
            {"type": "reasoning", "content": "Private thought"},
            {"type": "message", "role": "assistant", "status": "completed",
             "content": "Current turn"},
            {"role": "user", "content": "Next turn"},
            {"type": "message", "role": "assistant", "status": "completed",
             "content": "Wrong answer"},
        ]), "Current turn")
