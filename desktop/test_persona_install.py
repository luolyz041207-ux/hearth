import tempfile
import unittest
from pathlib import Path

from first_run_migrate import install_personas


class PersonaInstallTest(unittest.TestCase):
    def test_bundled_personas_do_not_replace_existing_member_style(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "bundle"
            target = Path(tmp) / "user"
            for member in ("小满", "千问"):
                path = source / "data" / "agents" / member
                path.mkdir(parents=True)
                (path / "persona.md").write_text(member + " bundled", encoding="utf-8")
            own = target / "data" / "agents" / "小满"
            own.mkdir(parents=True)
            (own / "persona.md").write_text("owner's changes", encoding="utf-8")
            self.assertEqual(install_personas(source, target), ["千问"])
            self.assertEqual(install_personas(source, target), [])
            self.assertEqual((own / "persona.md").read_text(encoding="utf-8"), "owner's changes")
            self.assertEqual((target / "data" / "agents" / "千问" / "persona.md").read_text(
                encoding="utf-8"), "千问 bundled")
