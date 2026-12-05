"""HTTP integration tests against a throwaway account database."""

import hashlib
import tempfile
import time
import unittest
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer

from hearth_accounts import STORE, create_app

PASSWORD = "a candle stays warm"


class AccountTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        data = tempfile.TemporaryDirectory()
        self.addCleanup(data.cleanup)
        self.db_path = Path(data.name) / "isolated.sqlite"
        self.client = await self.start()

    async def start(self, allow_registration=True):
        app = create_app(self.db_path, allow_registration=allow_registration)
        client = TestClient(TestServer(app))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        return client

    @staticmethod
    def auth(token):
        return {"Authorization": f"Bearer {token}"}

    async def call(self, method, action, *, expected=200, token=None, **kwargs):
        response = await self.client.request(method, f"/v1/auth/{action}", headers=self.auth(token) if token else {},
                                             **kwargs)
        payload = await response.json()
        self.assertEqual(response.status, expected, payload.get("error"))
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        return payload, response.headers

    async def register(self, name="Pilot_01", expected=201, password=PASSWORD):
        return (await self.call("POST", "register", expected=expected,
                                json={"username": name, "password": password}))[0]

    async def login(self, name="PILOT_01", expected=200, password=PASSWORD):
        return (await self.call("POST", "login", expected=expected,
                                json={"username": name, "password": password}))[0]

    async def test_two_devices_same_account_and_token_survives_restart(self):
        windows, android = await self.register(), await self.login()
        self.assertEqual(windows["user"], android["user"])
        self.assertNotEqual(windows["token"], android["token"])
        self.assertGreater(windows["expires_at"], time.time())
        db = self.client.app[STORE]
        verifier, = db.execute("SELECT password_hash FROM users").fetchone()
        self.assertTrue(verifier.startswith("$argon2id$"))
        self.assertNotIn(PASSWORD, verifier)
        digests = {row[0] for row in db.execute("SELECT digest FROM sessions")}
        self.assertEqual(digests, {hashlib.sha256(s["token"].encode()).digest() for s in (windows, android)})
        await self.client.close()
        self.client = await self.start(allow_registration=False)
        restored, _ = await self.call("GET", "me", token=android["token"])
        self.assertEqual(restored["user"], windows["user"])
        self.assertNotIn("token", restored)

    async def test_logout_this_device_then_all_devices_isolated_by_account(self):
        windows, android = await self.register(), await self.login()
        other = await self.register("Other_Account")
        await self.call("POST", "logout", token=windows["token"])
        await self.call("GET", "me", token=windows["token"], expected=401)
        await self.call("GET", "me", token=android["token"])
        third = await self.login()
        await self.call("POST", "logout-all", token=android["token"])
        for session in (android, third):
            await self.call("GET", "me", token=session["token"], expected=401)
        await self.call("GET", "me", token=other["token"])

    async def test_invalid_expired_and_unrelated_room_endpoints(self):
        user = await self.register()
        invalid, headers = await self.call("GET", "me", expected=401)
        self.assertEqual(invalid["error"], "session_invalid")
        self.assertEqual(headers["WWW-Authenticate"], "Bearer")
        with self.client.app[STORE] as db:
            db.execute("UPDATE sessions SET expires = 0")
        await self.call("GET", "me", token=user["token"], expected=401)
        for method, route in (("GET", "/api/messages"), ("POST", "/api/master"), ("GET", "/api/room")):
            response = await self.client.request(method, route, headers=self.auth(user["token"]))
            self.assertEqual(response.status, 404)

    async def test_registration_policy_validation_and_case_insensitive_uniqueness(self):
        self.assertEqual((await self.register("x", 400))["error"], "invalid_username")
        self.assertEqual((await self.register(expected=400, password="short"))["error"], "invalid_password")
        self.assertEqual((await self.register(expected=400, password=" " * 15))["error"], "invalid_password")
        await self.register()
        self.assertEqual((await self.register("pilot_01", 409))["error"], "username_unavailable")
        await self.client.close()
        self.client = await self.start(allow_registration=False)
        self.assertEqual((await self.register("New_Account", 403))["error"], "registration_closed")
        await self.login()

    async def test_wrong_password_and_missing_user_same_error_then_rate_limit(self):
        await self.register()
        known = await self.login(expected=401, password="not-the-password")
        unknown = await self.login(name="no_such_user", expected=401, password="not-the-password")
        self.assertEqual(known, unknown)
        for _ in range(5):
            await self.login(expected=401, password="not-the-password")
        limited, headers = await self.call("POST", "login", expected=429,
                                           json={"username": "pilot_01", "password": PASSWORD})
        self.assertEqual(limited["error"], "rate_limited")
        self.assertGreater(int(headers["Retry-After"]), 0)

    async def test_no_browser_origin_or_non_json_credential_submission(self):
        response = await self.client.post("/v1/auth/register", headers={"Origin": "https://invalid.example"},
                                          json={"username": "pilot_01", "password": PASSWORD})
        self.assertEqual(response.status, 403)
        await self.call("POST", "register", expected=415, data=b"username=test")
        response = await self.client.post("/v1/auth/register", headers={"Content-Type": "application/json"},
                                          data=b"[" + b" " * 9000)
        self.assertEqual(response.status, 413)
        await self.register()


if __name__ == "__main__":
    unittest.main()
