"""Room-code approval: detect, approve and revert unapproved changes."""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from hearth.guard import CodeGuard  # noqa: E402


class GuardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "repo"
        (self.root / "hearth").mkdir(parents=True)
        (self.root / "hearth" / "a.py").write_text("original", encoding="utf-8")
        (self.root / "config.json").write_text("{}", encoding="utf-8")
        self.guard = CodeGuard(self.root, Path(self.tmp.name) / "data")

    def tearDown(self):
        self.tmp.cleanup()

    def test_detect_and_revert_unapproved_change(self):
        self.guard.approve("选定的主控", "baseline")
        self.assertEqual(self.guard.diff(), {"changed": [], "added": [], "removed": []})
        (self.root / "hearth" / "a.py").write_text("tampered", encoding="utf-8")
        (self.root / "hearth" / "new.py").write_text("extra", encoding="utf-8")
        (self.root / "config.json").unlink()
        diff = self.guard.diff()
        self.assertEqual(diff, {"changed": ["hearth/a.py"], "added": ["hearth/new.py"], "removed": ["config.json"]})
        self.guard.revert("主人")
        self.assertEqual((self.root / "hearth" / "a.py").read_text(encoding="utf-8"), "original")
        self.assertTrue((self.root / "config.json").exists())
        self.assertFalse((self.root / "hearth" / "new.py").exists())
        stash = next((Path(self.tmp.name) / "data" / "code-approval" / "rejected").iterdir())
        self.assertEqual((stash / "hearth" / "a.py").read_text(encoding="utf-8"), "tampered")
        self.assertEqual(self.guard.diff(), {"changed": [], "added": [], "removed": []})

    def test_vendored_js_and_package_files_are_room_code(self):
        self.guard.approve("选定的主控", "baseline")
        vendor = self.root / "hearth" / "vendor" / "demo"
        vendor.mkdir(parents=True)
        (vendor / "bridge.js").write_text("export {}", encoding="utf-8")
        (vendor / "package.json").write_text('{"type":"module"}', encoding="utf-8")
        (vendor / "LICENSE.demo").write_text("MIT", encoding="utf-8")
        self.assertEqual(self.guard.diff()["added"], [
            "hearth/vendor/demo/LICENSE.demo", "hearth/vendor/demo/bridge.js",
            "hearth/vendor/demo/package.json"])

    def test_approve_records_changed_files(self):
        self.guard.approve("选定的主控")
        (self.root / "hearth" / "a.py").write_text("v2", encoding="utf-8")
        self.assertEqual(self.guard.approve("小满", "update"), ["hearth/a.py"])
        self.assertEqual(self.guard.manifest()["approved_by"], "小满")

    def test_selected_approval_preserves_other_unapproved_files(self):
        self.guard.approve("选定的主控", "baseline")
        (self.root / "hearth" / "a.py").write_text("approved update", encoding="utf-8")
        (self.root / "config.json").write_text('{"pending": true}', encoding="utf-8")
        (self.root / "hearth" / "new.py").write_text("pending", encoding="utf-8")
        self.assertEqual(self.guard.approve("选定的主控", "only a", only=["hearth/a.py"]), ["hearth/a.py"])
        self.assertEqual(self.guard.diff(), {
            "changed": ["config.json"], "added": ["hearth/new.py"], "removed": [],
        })
        snapshot = Path(self.guard.manifest()["snapshot"])
        self.assertEqual((snapshot / "hearth" / "a.py").read_text(encoding="utf-8"), "approved update")
        self.assertEqual((snapshot / "config.json").read_text(encoding="utf-8"), "{}")
        self.assertFalse((snapshot / "hearth" / "new.py").exists())
        with self.assertRaises(ValueError):
            self.guard.approve("选定的主控", only=["hearth/unknown.py"])
        self.guard.revert("主人")
        self.assertEqual((self.root / "hearth" / "a.py").read_text(encoding="utf-8"), "approved update")
        self.assertEqual((self.root / "config.json").read_text(encoding="utf-8"), "{}")
        self.assertFalse((self.root / "hearth" / "new.py").exists())

    def test_approval_baselines_are_scoped_by_root(self):
        self.guard.approve("选定的主控", "repo baseline")
        package = Path(self.tmp.name) / "package"
        (package / "hearth").mkdir(parents=True)
        (package / "hearth" / "a.py").write_text("packaged", encoding="utf-8")
        packaged = CodeGuard(package, Path(self.tmp.name) / "data")
        self.assertIsNone(packaged.manifest())
        self.assertIsNone(packaged.diff())
        packaged.approve("选定的主控", "packaged baseline")
        self.assertEqual(packaged.diff(), {"changed": [], "added": [], "removed": []})
        self.assertEqual(self.guard.diff(), {"changed": [], "added": [], "removed": []})
        (self.root / "hearth" / "a.py").write_text("repo changed", encoding="utf-8")
        self.assertEqual(self.guard.diff()["changed"], ["hearth/a.py"])
        self.assertEqual(packaged.diff(), {"changed": [], "added": [], "removed": []})

    def test_auto_window_survives_restart_and_expires_without_renewal(self):
        self.guard.approve("选定的主控")
        expires = self.guard.open_auto_window("主人", now=1000)
        reloaded = CodeGuard(self.root, Path(self.tmp.name) / "data")
        self.assertEqual(expires, 2200)
        self.assertTrue(reloaded.auto_window(now=2199)["active"])
        self.assertFalse(reloaded.auto_window(now=2200)["active"])
        other = Path(self.tmp.name) / "other-repo"
        other.mkdir()
        self.assertFalse(CodeGuard(other, Path(self.tmp.name) / "data").auto_window(now=1000)["active"])
        reloaded.open_auto_window("主人")
        self.assertTrue(reloaded.close_auto_window("主人"))
        self.assertFalse(self.guard.auto_window()["active"])

    def test_auto_approval_rejects_files_changed_after_stable_scan(self):
        self.guard.approve("选定的主控")
        target = self.root / "hearth" / "a.py"
        target.write_text("stable", encoding="utf-8")
        expected = self.guard.current()
        target.write_text("changed at approval time", encoding="utf-8")
        with self.assertRaises(OSError):
            self.guard.approve("主人", expected_files=expected)
        self.assertEqual(self.guard.diff()["changed"], ["hearth/a.py"])


if __name__ == "__main__":
    unittest.main()
