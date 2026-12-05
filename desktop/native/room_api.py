"""Loopback transport for an existing Hearth room. No server or adapter imports."""

import json
import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from PySide6.QtCore import QObject, QTimer, QUrl, Signal
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkProxy, QNetworkRequest

PAGE_SIZE = 100
FILE_ID = re.compile(r"[0-9a-f]{32}")
MAX_EVENT = 2 * 1024 * 1024


@dataclass(frozen=True)
class Endpoint:
    room_id: str
    port: int
    token: str = field(default="", repr=False)
    host: str = "127.0.0.1"

    @property
    def base(self):
        return f"http://{self.host}:{self.port}"


class RequestError(Exception):
    def __init__(self, message, *, uncertain=False):
        super().__init__(message)
        self.uncertain = uncertain


def file_route(file_id, action):
    if not isinstance(file_id, str) or not FILE_ID.fullmatch(file_id):
        raise ValueError("无效的群文件编号")
    if action not in ("view", "preview", "download"):
        raise ValueError("无效的文件操作")
    return f"/api/files/{file_id}/{action}"


def events(items):
    return sorted((item for item in items if isinstance(item, dict)
                   and type(item.get("id")) is int and item["id"] > 0), key=lambda item: item["id"])


class SseDecoder:
    def __init__(self):
        self.buffer = b""
        self.data = []

    def feed(self, raw):
        self.buffer += raw
        if len(self.buffer) > MAX_EVENT:
            raise ValueError("实时消息超过大小限制")
        lines = self.buffer.split(b"\n")
        self.buffer = lines.pop()
        result = []
        for line in lines:
            line = line.rstrip(b"\r")
            if line.startswith(b"data:"):
                self.data.append(line[5:].removeprefix(b" "))
                if len(self.data) > 1000:
                    raise ValueError("实时消息超过行数限制")
            elif not line and self.data:
                result.append(json.loads(b"\n".join(self.data).decode("utf-8")))
                self.data.clear()
        return events(result)


class RoomClient(QObject):
    metadata = Signal(dict)
    messages = Signal(list, str)
    connection = Signal(bool, str)

    def __init__(self, endpoint, parent=None):
        super().__init__(parent)
        self.endpoint = endpoint
        self.manager = QNetworkAccessManager(self)
        self.manager.setProxy(QNetworkProxy(QNetworkProxy.ProxyType.NoProxy))
        self.info = {}
        self.online = False
        self.cursor = 0
        self._hydrated = False
        self._stopped = False
        self._stream = None
        self._reading_gap = False
        self._pending = {}
        self._delay = 1000
        self._retry = self._timer(self.start)
        self._watchdog = self._timer(lambda: self._disconnect("实时连接超时"))
        self._gap_timer = self._timer(self._catch_up)

    def _timer(self, slot):
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.timeout.connect(slot)
        return timer

    def _request(self, path, timeout=12000):
        parts = urlsplit(path)
        if not path.startswith("/") or path.startswith("//") or parts.netloc or parts.scheme or "\\" in path:
            raise ValueError("只接受房间内的相对路径")
        request = QNetworkRequest(QUrl(self.endpoint.base + path))
        request.setAttribute(QNetworkRequest.Attribute.RedirectPolicyAttribute,
                             QNetworkRequest.RedirectPolicy.ManualRedirectPolicy)
        request.setTransferTimeout(timeout)
        return request

    def request(self, path, callback, *, body=None, binary=False):
        if self._stopped or (path != "/api/room" and not self.info) or (body is not None and not self.online):
            callback(None, RequestError("房间尚未连接"))
            return
        request = self._request(path)
        request.setRawHeader(b"Accept", b"*/*" if binary else b"application/json")
        if body is None:
            reply = self.manager.get(request)
        else:
            request.setHeader(QNetworkRequest.KnownHeaders.ContentTypeHeader, "application/json; charset=utf-8")
            if self.endpoint.token:
                request.setRawHeader(b"X-Hearth-Token", self.endpoint.token.encode("utf-8"))
            reply = self.manager.post(request, json.dumps(
                {**body, "room": self.endpoint.room_id}, ensure_ascii=False).encode("utf-8"))

        def finish():
            raw = bytes(reply.readAll())
            status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
            network_error = reply.error()
            detail = reply.errorString()
            reply.deleteLater()
            if self._stopped:
                return
            ok = isinstance(status, int) and 200 <= status < 300
            payload = None
            if not binary or not ok:
                try:
                    parsed = json.loads(raw)
                    payload = parsed if isinstance(parsed, dict) else None
                except (ValueError, UnicodeError):
                    pass
            if ok and not network_error.value and (binary or (payload and payload.get("ok") is True)):
                callback(raw if binary else payload, None)
            else:
                message = (payload or {}).get("error") or (f"HTTP {status}" if status else detail)
                uncertain = body is not None and (not status or status >= 500 or (ok and not payload))
                callback(None, RequestError(str(message), uncertain=uncertain))

        reply.finished.connect(finish)

    def start(self):
        if self._stopped or self._stream is not None:
            return
        self._retry.stop()
        self.connection.emit(False, "正在连接本机房间…")
        self.request("/api/room", self._identified)

    def _identified(self, data, error):
        if error or (data.get("room") or {}).get("id") != self.endpoint.room_id:
            self._disconnect(str(error) if error else "端口返回的是另一个房间，已拒绝连接")
            return
        self.info = data
        self.metadata.emit(data)
        self._decoder = SseDecoder()
        self._stream = reply = self.manager.get(self._stream_request())
        reply.readyRead.connect(lambda: self._read_stream(reply))
        reply.finished.connect(lambda: self._stream_finished(reply))
        self._watchdog.start(40000)

    def _stream_request(self):
        request = self._request("/api/stream", timeout=0)
        request.setRawHeader(b"Accept", b"text/event-stream")
        return request

    def _read_stream(self, reply):
        if reply is not self._stream:
            return
        if (reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute) != 200
                or not bytes(reply.rawHeader("Content-Type")).lower().startswith(b"text/event-stream")):
            self._disconnect("房间实时接口暂不可用")
            return
        self._watchdog.start(40000)
        try:
            for item in self._decoder.feed(bytes(reply.readAll())):
                if item["id"] > self.cursor:
                    self._pending[item["id"]] = item
        except ValueError:
            self._disconnect("实时消息无法解析，正在补拉")
            return
        if not self.online:
            self._catch_up()
        elif not self._reading_gap:
            self._flush_pending()

    def _catch_up(self):
        if self._stream is None or self._reading_gap:
            return
        self._reading_gap = True
        stream = self._stream
        initial = not self._hydrated
        path = (f"/api/messages?before=9007199254740991&limit={PAGE_SIZE}" if initial
                else f"/api/messages?after={self.cursor}")

        def ready(data, error):
            if self._stream is not stream:
                return
            self._reading_gap = False
            if error or not isinstance(data.get("messages"), list):
                self._disconnect(str(error) if error else "聊天记录响应无效")
                return
            batch = [item for item in events(data["messages"]) if item["id"] > self.cursor]
            if batch:
                self.cursor = batch[-1]["id"]
            self.messages.emit(batch, "initial" if initial else "catchup")
            self._hydrated = True
            if not self.online:
                self.online = True
                self._delay = 1000
                self.connection.emit(True, "实时连接")
            self._flush_pending()

        self.request(path, ready)

    def _flush_pending(self):
        # The store assigns IDs before publishing. Concurrent producers may arrive out of order.
        self._pending = {n: item for n, item in self._pending.items() if n > self.cursor}
        batch = []
        while self.cursor + 1 in self._pending:
            self.cursor += 1
            batch.append(self._pending.pop(self.cursor))
        if batch:
            self.messages.emit(batch, "live")
        if self._pending and not self._gap_timer.isActive():
            self._gap_timer.start(350)

    def _stream_finished(self, reply):
        if self._stream is reply:
            self._disconnect("房间实时连接已断开")

    def _disconnect(self, reason):
        self._watchdog.stop()
        self._gap_timer.stop()
        stream, self._stream = self._stream, None
        self._reading_gap = False
        self._pending.clear()
        self.info = {}
        self.online = False
        if stream is not None:
            stream.abort()
            stream.deleteLater()
        if not self._stopped:
            self.connection.emit(False, reason + " · 将自动重连")
            self._retry.start(self._delay)
            self._delay = min(self._delay * 2, 15000)

    def stop(self):
        self._stopped = True
        self._retry.stop()
        self._disconnect("")
