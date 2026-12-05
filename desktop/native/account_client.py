"""Account transport and Windows user-bound storage, separate from room APIs."""

import ctypes
import json
import re
from ctypes import wintypes
from pathlib import Path
from urllib.parse import urlsplit

from PySide6.QtCore import QIODevice, QObject, QSaveFile, QUrl
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkProxy, QNetworkRequest

TOKEN = re.compile(r"[A-Za-z0-9_-]{43}", re.ASCII)
ROUTES = {"login": "POST", "register": "POST", "me": "GET", "logout": "POST", "logout-all": "POST"}


def account_origin(value, *, dev_http=False):
    if not value:
        return ""
    url = QUrl(value, QUrl.ParsingMode.StrictMode)
    parts = urlsplit(value)
    if (not url.isValid() or not url.host() or not parts.hostname or not parts.netloc
            or parts.username is not None or parts.password is not None or parts.path not in ("", "/")
            or "?" in value or "#" in value or "\\" in value or any(c.isspace() for c in value)
            or parts.port == 0):
        raise ValueError("账号地址必须是来源地址，不含路径、参数或凭据。")
    if not (parts.scheme == "https" or
            (dev_http and parts.scheme == "http" and parts.hostname in {"127.0.0.1", "::1"})):
        raise ValueError("账号服务必须使用 HTTPS；仅本机开发允许回环 HTTP。")
    url.setPath("")
    if url.scheme() == "https" and url.port() == 443:
        url.setPort(-1)
    return url.toString(QUrl.ComponentFormattingOption.FullyEncoded)


class DataBlob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]


def _dpapi(data, entropy, *, protect):
    if not hasattr(ctypes, "WinDLL"):
        raise OSError("Windows DPAPI is unavailable")
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    local_free = ctypes.WinDLL("kernel32").LocalFree
    local_free.argtypes = (ctypes.c_void_p,)
    local_free.restype = ctypes.c_void_p
    src_bytes = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    entropy_bytes = (ctypes.c_ubyte * len(entropy)).from_buffer_copy(entropy)
    src = DataBlob(len(data), src_bytes)
    binding = DataBlob(len(entropy), entropy_bytes)
    out = DataBlob()
    function = crypt.CryptProtectData if protect else crypt.CryptUnprotectData
    function.argtypes = (ctypes.POINTER(DataBlob), ctypes.c_void_p, ctypes.POINTER(DataBlob),
                         ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(DataBlob))
    function.restype = wintypes.BOOL
    try:
        # DPAPI defaults to the current user; never use CRYPTPROTECT_LOCAL_MACHINE.
        if not function(ctypes.byref(src), None, ctypes.byref(binding), None, None, 1, ctypes.byref(out)):
            raise ctypes.WinError(ctypes.get_last_error())
        return ctypes.string_at(out.data, out.size)
    finally:
        if out.data:
            if not protect:
                ctypes.memset(out.data, 0, out.size)
            local_free(out.data)
        ctypes.memset(src_bytes, 0, len(src_bytes))


class AccountVault:
    def __init__(self, root, origin):
        self.path = Path(root) / "account-session.dat"
        self.entropy = b"Hearth.Account.Session.v1:" + origin.encode("ascii")

    def load(self):
        try:
            with self.path.open("rb") as handle:
                data = handle.read(8193)
            if not 0 < len(data) <= 8192:
                return None
            token = _dpapi(data, self.entropy, protect=False).decode("ascii")
            return token if TOKEN.fullmatch(token) else None
        except (OSError, ValueError):
            return None

    def save(self, token):
        if not TOKEN.fullmatch(token):
            raise ValueError("invalid session token")
        encrypted = _dpapi(token.encode("ascii"), self.entropy, protect=True)
        file = QSaveFile(str(self.path))
        if not file.open(QIODevice.OpenModeFlag.WriteOnly) or file.write(encrypted) != len(encrypted) or not file.commit():
            raise OSError("could not save account session")

    def clear(self):
        self.path.unlink(missing_ok=True)


class AccountApi(QObject):
    def __init__(self, origin, parent=None):
        super().__init__(parent)
        self.origin = origin
        self.manager = QNetworkAccessManager(self)
        if origin.startswith("http:"):
            self.manager.setProxy(QNetworkProxy(QNetworkProxy.ProxyType.NoProxy))

    def call(self, action, callback, *, body=None, token=None):
        method = ROUTES[action]
        request = QNetworkRequest(QUrl(f"{self.origin}/v1/auth/{action}"))
        request.setAttribute(QNetworkRequest.Attribute.RedirectPolicyAttribute,
                             QNetworkRequest.RedirectPolicy.ManualRedirectPolicy)
        request.setTransferTimeout(12000)
        request.setRawHeader(b"Accept", b"application/json")
        if token and TOKEN.fullmatch(token):
            request.setRawHeader(b"Authorization", b"Bearer " + token.encode("ascii"))
        if method == "POST":
            request.setHeader(QNetworkRequest.KnownHeaders.ContentTypeHeader, "application/json; charset=utf-8")
            reply = self.manager.post(request, json.dumps(body or {}, ensure_ascii=False).encode("utf-8"))
        else:
            reply = self.manager.get(request)
        raw = bytearray()

        def read():
            raw.extend(bytes(reply.read(8193 - len(raw))))
            if len(raw) > 8192:
                reply.abort()

        def done():
            if reply.isOpen() and len(raw) <= 8192:
                raw.extend(bytes(reply.read(8193 - len(raw))))
            status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute) or 0
            network_error = reply.error().value
            try:
                parsed = json.loads(raw) if len(raw) <= 8192 else {}
                parsed = parsed if isinstance(parsed, dict) else {}
            except (ValueError, UnicodeError):
                parsed = {}
            reply.deleteLater()
            if 200 <= status < 300 and not network_error and parsed.get("ok") is True:
                callback(status, parsed, "")
            else:
                error = parsed.get("error")
                callback(status, {}, error if isinstance(error, str) else ("network" if not status else "invalid_response"))

        reply.readyRead.connect(read)
        reply.finished.connect(done)
