"""silent 外部轮询席位的诚实送达语义测试。"""

import json
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from hearth.adapters.echo import Silent  # noqa: E402
from hearth.config import Config, Member  # noqa: E402
from hearth.server import Room, make_handler  # noqa: E402

NOPROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class SilentExternalPollTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = Config(host="127.0.0.1", port=0, room_id="family", room_title="测试房间", room_subtitle="", owner="主人",
                          reply_timeout=1, context_messages=6, post_token="", data_dir=Path(self.tmp.name),
                          members=[Member("安静", "静", "#888", "silent", {"external_poll": True})])
        self.room = Room(self.cfg)
        self.room.start(False)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.room))
        self.httpd.daemon_threads = True
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.tmp.cleanup()

    def call(self, path, body=None):
        req = urllib.request.Request(self.base + path, method="POST" if body is not None else "GET",
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json"})
        try:
            with NOPROXY.open(req, timeout=5) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def wait_for(self, pred, seconds=5):
        end = time.time() + seconds
        while time.time() < end:
            hit = [m for m in self.room.store.messages if pred(m)]
            if hit:
                return hit[0]
            time.sleep(0.05)
        self.fail("等不到预期的消息")

    def test_external_poll_silent_is_unconfirmed_not_delivered(self):
        code, res = self.call("/api/master", {"text": "只测送达语义"})
        self.assertEqual(code, 200)
        rid = res["id"]
        status = self.wait_for(lambda m: m.get("seat") == "安静" and m.get("reply_to") == rid)
        self.assertEqual(status["state"], "unconfirmed")
        self.assertEqual(status["code"], "accepted-unverified")
        self.assertIn("未送入原生会话", status["text"])
        self.assertIn("尚未确认原生收到", status["text"])
        state, detail = self.room.adapters["安静"].health()
        self.assertEqual(state, "warn")
        self.assertIn("无原生实时通道", detail)
        self.assertEqual(self.room.adapters["安静"].label, "外部轮询")

    def test_plain_silent_fixture_keeps_legacy_delivered_semantics(self):
        with tempfile.TemporaryDirectory() as tmp:
            adapter = Silent(Member("普通", "普", "#888", "silent"), SimpleNamespace(), Path(tmp))
            result = adapter.deliver({"id": 1, "text": "演示"}, [])
            self.assertEqual(result.code, "delivered")
            self.assertEqual(adapter.health(), ("ok", ""))


if __name__ == "__main__":
    unittest.main()
