import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


BRIDGE = Path(__file__).resolve().parents[1] / "data" / "agents" / "豆包"


class DoubaoBridgeTest(unittest.TestCase):
    def test_existing_ledger_does_not_advance_cursor_while_member_is_unregistered(self):
        if not BRIDGE.exists():
            self.skipTest("豆包桥接脚本不在仓库内（成员数据目录），跳过")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ("hb_common.py", "hb_inbox.py"):
                shutil.copy2(BRIDGE / name, root / name)
            (root / "baseline.json").write_text('{"baseline": 30}', encoding="utf-8")
            (root / "cursor.json").write_text('{"last_seen_id": 45}', encoding="utf-8")
            script = (
                "import sys\n"
                "sys.path.insert(0, sys.argv[1])\n"
                "import hb_inbox as inbox\n"
                "inbox.hb.http = lambda path: (200, {'ok': True})\n"
                "inbox.hb.registered = lambda: False\n"
                "inbox.hb.load_messages = lambda start: [{'id': 60}]\n"
                "sys.argv = ['hb_inbox.py']\n"
                "inbox.main()\n"
            )
            run = subprocess.run(
                [sys.executable, "-X", "utf8", "-c", script, str(root)],
                capture_output=True, text=True, encoding="utf-8", timeout=10,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            self.assertEqual(run.returncode, 0, run.stderr)
            result = json.loads(run.stdout)
            self.assertEqual(result["last_seen"], 45)
            self.assertEqual(result["latest_room_id"], 60)
            self.assertEqual(json.loads((root / "cursor.json").read_text(encoding="utf-8"))["last_seen_id"], 45)
            self.assertFalse((root / "ledger.jsonl").exists())
