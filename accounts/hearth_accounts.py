"""Hearth account authority. This service has no room routes or room data access."""

import argparse
import asyncio
import hashlib
import re
import secrets
import sqlite3
import ssl
import time
import uuid
from pathlib import Path

from aiohttp import web
from cryptography.exceptions import InvalidKey
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id

SESSION_SECONDS = 30 * 86400
HANDLE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{2,31}", re.ASCII)
BEARER = re.compile(r"Bearer ([A-Za-z0-9_-]{43})", re.ASCII)
LOOPBACK_HOSTS = {"127.0.0.1", "::1"}
STORE = web.AppKey("accounts", sqlite3.Connection)
SERVICE = web.AppKey("account_service", object)


class AuthError(Exception):
    def __init__(self, status, code, *, retry_after=None):
        super().__init__(code)
        self.status, self.code, self.retry_after = status, code, retry_after


class Attempts:
    """Bounded, per-process fixed windows. Only used on the event-loop thread."""

    def __init__(self):
        self.windows = {}
        self.next_sweep = 0

    def take(self, key, limit, seconds):
        now = time.monotonic()
        if now >= self.next_sweep:
            self.windows = {k: v for k, v in self.windows.items() if v[1] > now}
            self.next_sweep = now + 60
        count, until = self.windows.get(key, (0, 0))
        if until <= now:
            count, until = 0, now + seconds
        if count >= limit or (key not in self.windows and len(self.windows) >= 12000):
            raise AuthError(429, "rate_limited", retry_after=max(1, round(until - now)))
        self.windows[key] = (count + 1, until)


def password_hash(password):
    return Argon2id(salt=secrets.token_bytes(16), length=32, iterations=3, lanes=1, memory_cost=32768
                    ).derive_phc_encoded(password.encode("utf-8"))


def verify_password(password, stored):
    try:
        Argon2id.verify_phc_encoded(password.encode("utf-8"), stored)
        return True
    except InvalidKey:
        return False


def token_digest(token):
    return hashlib.sha256(token.encode("ascii")).digest()


def make_db(path):
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS sessions (
            digest BLOB PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id),
            created INTEGER NOT NULL,
            expires INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS sessions_by_user ON sessions(user_id, created);
        CREATE INDEX IF NOT EXISTS sessions_by_expiry ON sessions(expires);
    """)
    return db


class Accounts:
    def __init__(self, db, allow_registration, session_seconds):
        self.db = db
        self.allow_registration = allow_registration
        self.session_seconds = session_seconds
        self.attempts = Attempts()
        self.hash_slots = asyncio.Semaphore(4)
        self.dummy_hash = password_hash(secrets.token_urlsafe(32))

    async def slow(self, function, *args):
        if self.hash_slots.locked():
            raise AuthError(503, "server_busy", retry_after=2)
        async with self.hash_slots:
            return await asyncio.to_thread(function, *args)

    @staticmethod
    async def credentials(request, *, creating):
        if request.content_type != "application/json":
            raise AuthError(415, "json_required")
        try:
            data = await request.json()
        except (ValueError, UnicodeError, LookupError):
            raise AuthError(400, "invalid_request") from None
        if not isinstance(data, dict) or set(data) != {"username", "password"}:
            raise AuthError(400, "invalid_request")
        name, password = data["username"], data["password"]
        reason = "invalid_credentials" if not creating else "invalid_username"
        if not isinstance(name, str) or not HANDLE.fullmatch(name):
            raise AuthError(400 if creating else 401, reason)
        valid = (isinstance(password, str) and (12 if creating else 1) <= len(password) <= 128
                 and (not creating or not password.isspace()))
        if valid:
            try:
                password.encode("utf-8")
            except UnicodeEncodeError:
                valid = False
        if not valid:
            raise AuthError(400 if creating else 401, "invalid_password" if creating else "invalid_credentials")
        return name.lower(), password

    def issue(self, user_id, name):
        now = int(time.time())
        expires = now + self.session_seconds
        token = secrets.token_urlsafe(32)
        with self.db:
            self.db.execute("DELETE FROM sessions WHERE expires <= ?", (now,))
            self.db.execute("INSERT INTO sessions VALUES (?, ?, ?, ?)",
                            (token_digest(token), user_id, now, expires))
            self.db.execute("""
                DELETE FROM sessions WHERE digest IN
                    (SELECT digest FROM sessions WHERE user_id = ?
                     ORDER BY created DESC, rowid DESC LIMIT -1 OFFSET 20)
                """, (user_id,))
        return {"ok": True, "user": {"id": user_id, "username": name}, "token": token, "expires_at": expires}

    async def register(self, request):
        if not self.allow_registration:
            raise AuthError(403, "registration_closed")
        ip = request.remote or "unknown"
        self.attempts.take(("register", ip), 6, 3600)
        name, password = await self.credentials(request, creating=True)
        verifier = await self.slow(password_hash, password)
        user_id = uuid.uuid4().hex
        try:
            with self.db:
                self.db.execute("INSERT INTO users VALUES (?, ?, ?)", (user_id, name, verifier))
        except sqlite3.IntegrityError:
            raise AuthError(409, "username_unavailable") from None
        return web.json_response(self.issue(user_id, name), status=201)

    async def login(self, request):
        ip = request.remote or "unknown"
        self.attempts.take(("login", ip), 30, 300)
        name, password = await self.credentials(request, creating=False)
        key = ("login-pair", ip, name)
        self.attempts.take(key, 6, 300)
        self.attempts.take(("login-name", name), 25, 300)
        user = self.db.execute("SELECT * FROM users WHERE name = ?", (name,)).fetchone()
        valid = await self.slow(verify_password, password, user["password_hash"] if user else self.dummy_hash)
        if not user or not valid:
            raise AuthError(401, "invalid_credentials")
        return web.json_response(self.issue(user["id"], user["name"]))

    def active(self, request):
        match = BEARER.fullmatch(request.headers.get("Authorization", ""))
        if not match or len(request.headers.getall("Authorization", [])) != 1:
            raise AuthError(401, "session_invalid")
        row = self.db.execute("""
            SELECT u.id, u.name, s.expires, s.digest FROM sessions s JOIN users u ON s.user_id = u.id
            WHERE s.digest = ? AND s.expires > ?
            """, (token_digest(match[1]), int(time.time()))).fetchone()
        if not row:
            raise AuthError(401, "session_invalid")
        return row

    async def me(self, request):
        row = self.active(request)
        return web.json_response({"ok": True, "user": {"id": row["id"], "username": row["name"]},
                                  "expires_at": row["expires"]})

    async def logout(self, request):
        row = self.active(request)
        with self.db:
            self.db.execute("DELETE FROM sessions WHERE digest = ?", (row["digest"],))
        return web.json_response({"ok": True})

    async def logout_all(self, request):
        row = self.active(request)
        with self.db:
            self.db.execute("DELETE FROM sessions WHERE user_id = ?", (row["id"],))
        return web.json_response({"ok": True})


@web.middleware
async def response_policy(request, handler):
    try:
        if "Origin" in request.headers:
            raise AuthError(403, "browser_origin_not_allowed")
        response = await handler(request)
    except AuthError as error:
        response = web.json_response({"ok": False, "error": error.code}, status=error.status)
        if error.retry_after:
            response.headers["Retry-After"] = str(error.retry_after)
        if error.status == 401:
            response.headers["WWW-Authenticate"] = "Bearer"
    except web.HTTPException as error:
        response = web.json_response({"ok": False, "error": "invalid_request"}, status=error.status)
        if "Allow" in error.headers:
            response.headers["Allow"] = error.headers["Allow"]
    response.headers.update({"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})
    return response


def create_app(path, *, allow_registration=False, session_seconds=SESSION_SECONDS):
    app = web.Application(middlewares=[response_policy], client_max_size=8192)
    app[STORE] = db = make_db(path)
    app[SERVICE] = service = Accounts(db, allow_registration, session_seconds)

    async def health(_request):
        return web.json_response({"ok": True, "service": "hearth-accounts", "version": 1})

    async def close(_app):
        db.close()

    app.on_cleanup.append(close)
    app.add_routes([
        web.get("/v1/health", health),
        web.post("/v1/auth/register", service.register),
        web.post("/v1/auth/login", service.login),
        web.get("/v1/auth/me", service.me),
        web.post("/v1/auth/logout", service.logout),
        web.post("/v1/auth/logout-all", service.logout_all),
    ])
    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=7941)
    parser.add_argument("--allow-registration", action="store_true")
    parser.add_argument("--dev-http", action="store_true", help="allow HTTP bound to loopback only")
    parser.add_argument("--cert", type=Path, help="TLS certificate chain PEM")
    parser.add_argument("--key", type=Path, help="TLS private key PEM")
    args = parser.parse_args()
    if args.dev_http:
        if args.host not in LOOPBACK_HOSTS or args.cert or args.key:
            parser.error("--dev-http is loopback only and cannot be combined with TLS options")
        context = None
    elif args.cert and args.key:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(args.cert, args.key)
    else:
        parser.error("TLS is required (supply --cert and --key), or use --dev-http for local testing")
    if not args.db.parent.is_dir():
        parser.error("create the private account data directory first")
    web.run_app(create_app(args.db, allow_registration=args.allow_registration), host=args.host, port=args.port,
                ssl_context=context, access_log=None)


if __name__ == "__main__":
    main()
