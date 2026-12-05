"""proxyfix 自愈逻辑单测——重点是网关 fallback（HEARTH_PROXY_FALLBACK）。"""

import os
import unittest
from unittest import mock

from hearth.adapters import proxyfix

FB = "192.0.2.1"  # RFC 5737 文档示例网段，不指向任何真实主机


def env(port=7890, host="127.0.0.1"):
    return {
        "HTTP_PROXY": f"http://{host}:{port}",
        "HTTPS_PROXY": f"http://{host}:{port}",
        "ALL_PROXY": f"socks5://{host}:{port}",
        "GROK_PROXY": f"http://{host}:{port}",
        "NO_PROXY": "localhost",
    }


class EnsureLiveProxyTest(unittest.TestCase):
    def setUp(self):
        proxyfix._cache.clear()
        self._saved_fb = os.environ.get("HEARTH_PROXY_FALLBACK")

    def tearDown(self):
        if self._saved_fb is None:
            os.environ.pop("HEARTH_PROXY_FALLBACK", None)
        elif self._saved_fb is not None:
            os.environ["HEARTH_PROXY_FALLBACK"] = self._saved_fb

    def fake_probe(self, alive):
        def probe(h, p, timeout=0.6):
            return (h, p) in alive
        return mock.patch.object(proxyfix, "_port_alive", side_effect=probe)

    def test_local_alive_untouched(self):
        with self.fake_probe({("127.0.0.1", 7890)}):
            fixed, note = proxyfix.ensure_live_proxy(env(), candidates=(7890, 7892), now=1000.0)
        self.assertEqual(fixed["HTTP_PROXY"], "http://127.0.0.1:7890")
        self.assertEqual(note, "")

    def test_candidate_takeover(self):
        with self.fake_probe({("127.0.0.1", 7892)}):
            fixed, note = proxyfix.ensure_live_proxy(env(), candidates=(7890, 7892), now=1000.0)
        self.assertEqual(fixed["HTTP_PROXY"], "http://127.0.0.1:7892")
        self.assertEqual(fixed["ALL_PROXY"], "socks5://127.0.0.1:7892")
        self.assertIn("7892", note)
        self.assertNotIn(FB, fixed["HTTP_PROXY"])

    def test_fallback_to_bypass_router(self):
        os.environ["HEARTH_PROXY_FALLBACK"] = f"{FB}:7890"
        with self.fake_probe({(FB, 7890)}):
            fixed, note = proxyfix.ensure_live_proxy(env(), candidates=(7890, 7892), now=1000.0)
        self.assertEqual(fixed["HTTP_PROXY"], f"http://{FB}:7890")
        self.assertEqual(fixed["ALL_PROXY"], f"socks5://{FB}:7890")
        self.assertEqual(fixed["GROK_PROXY"], f"http://{FB}:7890")
        self.assertEqual(fixed["NO_PROXY"], "localhost")
        self.assertIn("网关", note)

    def test_everything_dead_passthrough(self):
        os.environ.pop("HEARTH_PROXY_FALLBACK", None)
        with self.fake_probe(set()):
            original = env()
            fixed, note = proxyfix.ensure_live_proxy(original, candidates=(7890, 7892), now=1000.0)
        self.assertEqual(fixed["HTTP_PROXY"], "http://127.0.0.1:7890")
        self.assertIn("全部不存活", note)

    def test_remote_config_not_touched(self):
        # 本来就配的远程代理：不在自愈范围，连探测都不该发生
        with mock.patch.object(proxyfix, "_port_alive", side_effect=AssertionError("不该探测")):
            fixed, note = proxyfix.ensure_live_proxy(env(host="10.0.0.2"), now=1000.0)
        self.assertEqual(fixed["HTTP_PROXY"], "http://10.0.0.2:7890")
        self.assertEqual(note, "")

    def test_original_dict_not_mutated(self):
        original = env()
        snapshot = dict(original)
        os.environ["HEARTH_PROXY_FALLBACK"] = f"{FB}:7890"
        with self.fake_probe({(FB, 7890)}):
            proxyfix.ensure_live_proxy(original, candidates=(7890,), now=1000.0)
        self.assertEqual(original, snapshot)

    def test_empty_env(self):
        fixed, note = proxyfix.ensure_live_proxy({}, now=1000.0)
        self.assertEqual((fixed, note), ({}, ""))


if __name__ == "__main__":
    unittest.main()
