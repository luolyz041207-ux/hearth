"""接线层自检：不依赖真房间，用本机假后端跑三条分支。"""
import http.server
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import launcher as L


class _H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"messages": []}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def _serve(port):
    srv = http.server.HTTPServer(("127.0.0.1", port), _H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


class WiringTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = L.STATE
        L.STATE = Path(self.tmp.name) / "instance.json"

    def tearDown(self):
        L.STATE = self.state
        self.tmp.cleanup()

    def test_port_and_health(self):
        self.assertFalse(L.port_open("127.0.0.1", 7998))
        self.assertIsNone(L.healthy("http://127.0.0.1:7998/api/messages?after=0&room=family"))
        srv = _serve(7998)
        try:
            self.assertTrue(L.port_open("127.0.0.1", 7998))
            self.assertEqual(L.healthy("http://127.0.0.1:7998/api/messages?after=0&room=family"), 200)
        finally:
            srv.shutdown()

    def test_ensure_reuses_when_busy(self):
        srv = _serve(7997)
        try:
            res = L.ensure([sys.executable, "-c", "pass"], port=7997)
            self.assertEqual(res["status"], "reused")
            self.assertEqual(res["healthy"], 200)
        finally:
            srv.shutdown()

    def test_ensure_starts_when_free(self):
        dummy = Path(__file__).with_name("dummy.py")
        res = L.ensure([sys.executable, str(dummy), "7996"], port=7996)
        try:
            self.assertEqual(res["status"], "started")
            self.assertEqual(res["healthy"], 200)
            self.assertTrue(res["pid"])
            # 第二次必须复用，不能起第二个
            again = L.ensure([sys.executable, str(dummy), "7996"], port=7996)
            self.assertEqual(again["status"], "reused")
        finally:
            try:
                os.kill(res["pid"], 9)
            except Exception:
                pass

    def test_find_own_window_requires_hint(self):
        # 本进程没有标题含 Hearth 的窗口；给了 hints 就必须返回 None，不能乱抓别的窗
        self.assertIsNone(L.find_own_window(("Hearth", "家庭工程")))
        # 不给 hints 时才允许命中本进程任意可见窗口
        hit = L.find_own_window(())
        self.assertTrue(hit is None or isinstance(hit, tuple))

    def test_stop_backend_kills_started(self):
        dummy = Path(__file__).with_name("dummy.py")
        res = L.ensure([sys.executable, str(dummy), "7995"], port=7995)
        self.assertEqual(res["status"], "started")
        self.assertTrue(L.port_open("127.0.0.1", 7995))
        self.assertIn("started_at", L.load_state())
        self.assertTrue(L.stop_backend())
        time.sleep(0.8)
        self.assertFalse(L.port_open("127.0.0.1", 7995), "stop 之后端口必须释放")

    def test_stop_backend_rejects_stale_pid(self):
        dummy = Path(__file__).with_name("dummy.py")
        res = L.ensure([sys.executable, str(dummy), "7995"], port=7995)
        self.assertEqual(res["status"], "started")
        try:
            state = L.load_state()
            state["started_at"] -= 1
            self.assertFalse(L.stop_backend(state))
            self.assertTrue(L.port_open("127.0.0.1", 7995))
            self.assertFalse(L.stop_backend({"pid": res["pid"]}))
        finally:
            os.kill(res["pid"], 9)

    def test_waits_for_slow_backend(self):
        """后端晚 3 秒才监听，壳必须等到它真回 200 再返回 started。"""
        slow = Path(__file__).with_name("dummy_slow.py")
        t0 = time.monotonic()
        res = L.ensure([sys.executable, str(slow), "7993", "3"], port=7993)
        took = time.monotonic() - t0
        try:
            self.assertEqual(res["status"], "started")
            self.assertEqual(res["healthy"], 200)
            self.assertGreaterEqual(took, 3.0, "应至少等满 3 秒")
            self.assertLess(took, 20.0, "不该等到 40 秒超时")
        finally:
            L.stop_backend()

    def test_state_path_never_raises(self):
        self.assertTrue(str(L.STATE).endswith("instance.json"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
