import json
import tempfile
import unittest
from pathlib import Path

from hearth.config import load


class RoomLinksTest(unittest.TestCase):
    def test_loads_loopback_room_links_and_public_payload(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps({
                "room": {"id": "family", "title": "家庭工程"},
                "members": [{"name": "小满", "adapter": "echo"}],
                "room_links": [
                    {"id": "family", "title": "家庭工程", "url": "http://127.0.0.1:7931"},
                    {"id": "company", "title": "公司工程", "url": "http://127.0.0.1:7932"},
                    {"id": "bad", "title": "外部", "url": "https://example.invalid"},
                ],
            }, ensure_ascii=False), encoding="utf-8")
            cfg = load(path)
        self.assertEqual([x["id"] for x in cfg.room_links], ["family", "company"])
        self.assertEqual(cfg.public()["roomLinks"], cfg.room_links)

    def test_sidebar_contains_dynamic_room_switching(self):
        root = Path(__file__).resolve().parents[1]
        index = (root / "hearth" / "web" / "index.html").read_text(encoding="utf-8")
        script = (root / "hearth" / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn("roomList", index)
        self.assertIn("roomLinks", script)
        self.assertIn("location.href", script)


if __name__ == "__main__":
    unittest.main()
