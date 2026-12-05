"""Exercise the Qt client and Android HTTP class against an isolated account authority."""

import asyncio
import os
import queue
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

from aiohttp.test_utils import TestServer
from PySide6.QtCore import QSettings
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from hearth_accounts import create_app

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent / "desktop" / "native"))
from account_client import AccountVault, account_origin
from account_dialog import AccountDialog

ANDROID_SMOKE = """
package app.hearth.account;
public final class TransportSmoke {
  public static void main(String[] args) throws Exception {
    String origin = AccountHttp.origin(args[0], true);
    AccountHttp.Result login = AccountHttp.call(origin, AccountHttp.Action.LOGIN,
        "{\\"username\\":\\"PREVIEW_01\\",\\"password\\":\\"only for QA fixtures\\"}", null);
    if (login.status != 200 || !login.body.contains(args[1])) throw new AssertionError("login failed");
    java.util.regex.Matcher token = java.util.regex.Pattern.compile("[A-Za-z0-9_-]{43}").matcher(login.body);
    if (!token.find()) throw new AssertionError("missing token");
    String bearer = token.group();
    if (AccountHttp.call(origin, AccountHttp.Action.ME, null, bearer).status != 200)
      throw new AssertionError("session check failed");
    if (AccountHttp.call(origin, AccountHttp.Action.LOGOUT, null, bearer).status != 200
        || AccountHttp.call(origin, AccountHttp.Action.ME, null, bearer).status != 401)
      throw new AssertionError("device logout did not revoke session");
  }
}
"""


@unittest.skipUnless(os.name == "nt", "uses Windows DPAPI")
class ClientTests(unittest.TestCase):
    def test_origins_allow_only_https_or_explicit_local_preview(self):
        self.assertEqual(account_origin("https://Example.com:443/"), "https://example.com")
        self.assertEqual(account_origin("http://127.0.0.1:7941", dev_http=True), "http://127.0.0.1:7941")
        for value in ("http://127.0.0.1:7941", "http://192.0.2.1", "https://example.com/path",
                      "https://user@example.com", "https://example.com?query"):
            with self.assertRaises(ValueError, msg=value):
                account_origin(value)

    def test_register_restore_android_login_and_logout(self):
        app = QApplication.instance() or QApplication([])
        self.assertIsNotNone(app)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            startup = queue.Queue()

            async def serve():
                async with TestServer(create_app(root / "accounts.sqlite", allow_registration=True)) as server:
                    stop = asyncio.Event()
                    startup.put((str(server.make_url("")).rstrip("/"), asyncio.get_running_loop(), stop))
                    await stop.wait()

            thread = threading.Thread(target=lambda: asyncio.run(serve()), daemon=True)
            thread.start()
            origin, loop, stop = startup.get(timeout=8)
            try:
                settings = QSettings(str(root / "client.ini"), QSettings.Format.IniFormat)
                first = AccountDialog(None, origin, root, settings, True)
                first.switch_mode()
                first.username.setText("Preview_01")
                first.password.setText("only for QA fixtures")
                first.submit_button.click()
                self.wait_until(lambda: first.user is not None, first)
                self.assertEqual(first.user["username"], "preview_01")
                self.assertFalse(first.password.text())
                self.assertNotIn(first.token.encode(), first.vault.path.read_bytes())
                self.assertIsNone(AccountVault(root, "https://other.invalid").load())
                second = AccountDialog(None, origin, root, settings, True)
                second.restore()
                self.wait_until(lambda: second.user is not None, second)
                self.assertEqual(second.user, first.user)
                if java_home := os.environ.get("JAVA_HOME"):
                    jdk = Path(java_home) / "bin"
                    transport = ROOT / "android/app/src/main/java/app/hearth/account/AccountHttp.java"
                    source = root / "TransportSmoke.java"
                    source.write_text(ANDROID_SMOKE, encoding="ascii")
                    subprocess.run([jdk / "javac.exe", "--release", "8", "-d", root, transport, source],
                                   check=True, timeout=20)
                    subprocess.run([jdk / "java.exe", "-cp", root, "app.hearth.account.TransportSmoke",
                                    origin, first.user["id"]], check=True, timeout=20)
                second.refresh()
                self.wait_until(lambda: not second.pending, second)
                self.assertIsNotNone(second.user, "logging out Android must not revoke Windows")
                first.logout(True)
                self.wait_until(lambda: first.token is None, first)
                self.assertIsNone(first.vault.load())
                second.refresh()
                self.wait_until(lambda: second.token is None, second)
                self.assertIsNone(second.user)
                first.close()
                second.close()
            finally:
                loop.call_soon_threadsafe(stop.set)
                thread.join(timeout=5)

    def wait_until(self, done, dialog):
        for _ in range(150):
            if done():
                return
            QTest.qWait(30)
        self.fail(dialog.status.text())


if __name__ == "__main__":
    unittest.main()
