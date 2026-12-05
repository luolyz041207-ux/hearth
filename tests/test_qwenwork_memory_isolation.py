import json
import tempfile
import unittest
from pathlib import Path

import qwenwork_memory_isolation as qmi


class QwenWorkMemoryIsolationTest(unittest.TestCase):
    def make_root(self, root):
        root.mkdir(parents=True)
        (root / "memory").mkdir()
        (root / "MEMORY.md").write_text("家庭工程事实\ncompany fact\n", encoding="utf-8")
        (root / "USER.md").write_text("家庭偏好\n", encoding="utf-8")
        (root / "AGENTS.md").write_text("old agents\n", encoding="utf-8")
        (root / "memory" / "2026-11-30.md").write_text("家庭每日记忆\n", encoding="utf-8")
        (root / ".index.sqlite").write_bytes(b"index")
        (root / ".MEMORY.md.reflection-bak").write_text("家庭备份记忆\n", encoding="utf-8")
        (root / ".memory_evicted.log").write_text("家庭淘汰记忆\n", encoding="utf-8")

    def test_audit_reports_scope_hits_without_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "main"
            self.make_root(root)
            report = qmi.audit(root)
            memory = next(x for x in report if x["path"] == "MEMORY.md")
            self.assertGreaterEqual(memory["scope_hits"]["family"], 1)
            self.assertNotIn("家庭工程事实", json.dumps(report, ensure_ascii=False))

    def test_apply_backs_up_replaces_memory_and_restore_copies_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "main"
            backups = Path(tmp) / "backups"
            self.make_root(root)
            old_running = qmi.qwenwork_running
            qmi.qwenwork_running = lambda: False
            try:
                report = qmi.apply_isolation(root, backups)
            finally:
                qmi.qwenwork_running = old_running
            backup = Path(report["backup"])
            self.assertTrue((backup / "awareness-main" / "MEMORY.md").exists())
            self.assertIn("不保存家庭工程事实", (root / "MEMORY.md").read_text(encoding="utf-8"))
            self.assertFalse((root / ".index.sqlite").exists())
            self.assertFalse((root / ".MEMORY.md.reflection-bak").exists())
            self.assertFalse((root / ".memory_evicted.log").exists())
            self.assertEqual((root / "memory" / "2026-11-30.md").exists(), False)
            qmi.qwenwork_running = lambda: False
            try:
                restored = qmi.restore(root, backup)
            finally:
                qmi.qwenwork_running = old_running
            self.assertGreaterEqual(restored["restored_files"], 4)
            self.assertIn("家庭工程事实", (root / "MEMORY.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
