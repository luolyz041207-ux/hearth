import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from room_handoff import backend_matches, canonical_config


class HandoffTest(unittest.TestCase):
    def test_existing_room_and_files_are_selected_without_copying(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / "data"
            (data / "group-files").mkdir(parents=True)
            (data / "agents").mkdir()
            (data / "group-files" / "index.jsonl").write_text('{"id":"file"}\n', encoding="utf-8")
            last = {"id": 37, "kind": "say", "from": "千问", "text": "真回复"}
            (data / "family.jsonl").write_text(json.dumps(last, ensure_ascii=False) + "\n", encoding="utf-8")
            cfg = {"host": "127.0.0.1", "room": {"id": "family"}, "owner": "主人",
                   "members": [{"name": n} for n in ("小满", "阿茶", "团子", "Devin", "千问", "dola")]}
            path = root / "config.json"
            path.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
            with patch.dict("os.environ", {"HEARTH_CANONICAL_CONFIG": str(path)}):
                selected = canonical_config()
            self.assertEqual(selected[0], path)
            self.assertEqual(selected[2], data)

            served_members = list(cfg["members"])

            class Handler(BaseHTTPRequestHandler):
                def do_GET(self):
                    payload = ({"room": {"id": "family"}, "owner": "主人",
                                "members": served_members} if self.path == "/api/room"
                               else {"messages": [last]})
                    raw = json.dumps(payload, ensure_ascii=False).encode()
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)

                def log_message(self, *_args):
                    pass

            server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                cfg["port"] = server.server_port
                self.assertTrue(backend_matches(cfg, data))
                cfg["members"] = cfg["members"][:-1]
                self.assertFalse(backend_matches(cfg, data))
                cfg["members"] = served_members
                (data / "family.jsonl").write_text('{"id":37,"text":"另一份历史"}\n', encoding="utf-8")
                self.assertFalse(backend_matches(cfg, data))
            finally:
                server.shutdown()
                server.server_close()
