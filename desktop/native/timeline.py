"""Room history: message rows, delivery chips and live motion."""

import re
from dataclasses import dataclass, field

_URL = re.compile(r"https?://[^\s<>\"'。，、；：（）【】「」！？]+")
_TRAILING = ".,;:!?)]}»"


def linkify(text):
    """纯文本转受限 HTML：转义后把 URL 包成锚点，剥掉句读尾巴。无 URL 返回空串。"""
    parts, cursor, found = [], 0, False
    for match in _URL.finditer(text):
        url = match.group(0).rstrip(_TRAILING)
        end = match.start() + len(url)
        if not url:
            continue
        found = True
        parts.append(_escape(text[cursor:match.start()]))
        parts.append(f'<a href="{url}" style="color:#8fb4ff">{_escape(url)}</a>')
        cursor = end
    if not found:
        return ""
    parts.append(_escape(text[cursor:]))
    return "".join(parts).replace("\n", "<br>")


def _escape(text):
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _cache_bytes(cache):
    return sum(pm.width() * pm.height() * 4 for pm in cache.values())

from PySide6.QtCore import (QAbstractAnimation, QEasingCurve, QEvent, QObject, QPoint, QPropertyAnimation, QRect,
                            QSize, Qt, QTimer, Signal)
from PySide6.QtGui import QColor, QImage, QPalette, QPixmap
from PySide6.QtWidgets import (QApplication, QFrame, QGraphicsDropShadowEffect, QHBoxLayout, QLabel, QLayout, QMenu,
                               QPushButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget)

from room_api import FILE_ID, events
from theme import Avatar, bubble_colors, fade_in, glow, label, pulse_label, reduced_motion, rise_in

STATES = {
    "sending": "处理中", "unconfirmed": "送达未确认", "delivered": "已送达", "replied": "已回复",
    "failed": "通道或执行失败", "unsupported": "不支持", "noreply": "没回复",
}
STATE_COLORS = {
    "sending": "#8a8f9c", "unconfirmed": "#f5b94a", "delivered": "#8fb4ff", "replied": "#55d396",
    "failed": "#f2706b", "unsupported": "#f5b94a", "noreply": "#f5b94a",
}
TERMINAL = {"replied", "failed", "unsupported", "noreply"}
VIA = {
    "grok_cli": "Grok 命令行", "acp_http": "会话记录", "workbuddy_native": "WorkBuddy 原会话",
    "dsh_bridge": "DSH", "devin_acp": "Devin 会话", "self": "本人发送", "pinned-sync": "自动同步",
    "echo": "演示", "qwenwork_webview": "千问", "doubao_cdp": "豆包",
}
TOPICS = {"weather": "天气", "news": "时事", "bilibili": "B 站视频"}


def button(text, slot, name="quiet"):
    widget = QPushButton(text)
    widget.setObjectName(name)
    widget.clicked.connect(lambda: slot())
    return widget


class SmoothWheel(QObject):
    """QQ/Telegram-style wheel scrolling: each notch retargets a short ease-out
    animation instead of jumping in fixed steps. Rapid successive notches
    accumulate onto the animation target, so fast scrolling stays fluid.
    Precision (pixel-delta) devices track 1:1 without animation lag."""

    NOTCH_PX = 132
    DURATION = 210

    def __init__(self, area):
        super().__init__(area)
        self.area = area
        self.bar = area.verticalScrollBar()
        self.animation = QPropertyAnimation(self.bar, b"value", self)
        self.animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.animation.setDuration(self.DURATION)
        area.viewport().installEventFilter(self)
        self.bar.sliderPressed.connect(self.stop)

    def stop(self):
        self.animation.stop()

    def eventFilter(self, watched, event):
        if event.type() != QEvent.Type.Wheel:
            return False
        try:
            if watched is not self.area.viewport():
                return False
        except RuntimeError:
            return False
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            return False
        pixels = event.pixelDelta()
        if pixels is not None and not pixels.isNull():
            self.stop()
            self.bar.setValue(self.bar.value() - pixels.y())
            return True
        degrees = event.angleDelta().y()
        if not degrees:
            return False
        if reduced_motion():
            return False
        delta = -degrees / 120.0 * self.NOTCH_PX
        running = self.animation.state() == QAbstractAnimation.State.Running
        base = self.animation.endValue() if running else self.bar.value()
        target = max(self.bar.minimum(), min(self.bar.maximum(), round(base + delta)))
        self.animation.stop()
        self.animation.setStartValue(float(self.bar.value()))
        self.animation.setEndValue(float(target))
        distance = abs(target - self.bar.value())
        self.animation.setDuration(min(self.DURATION, 90 + distance // 3) if distance > 30 else 110)
        self.animation.start()
        return True


def day_label(day):
    from datetime import date, timedelta
    today = date.today().isoformat()
    if day == today:
        return "今天"
    if day == (date.today() - timedelta(days=1)).isoformat():
        return "昨天"
    return day


class FlowLayout(QLayout):
    """Flex-wrap rows, right aligned like the web version's seat chips."""

    def __init__(self, parent=None, spacing=6):
        super().__init__(parent)
        self._items = []
        self.setSpacing(spacing)
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, index):
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index):
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._arrange(QRect(0, 0, width, 0), True)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._arrange(rect, False)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.sizeHint())
        return size

    def _rows(self, width):
        rows, current, current_w, row_h = [], [], 0, 0
        for item in self._items:
            hint = item.sizeHint()
            w, h = max(24, hint.width()), max(20, hint.height())
            need = w if not current else current_w + self.spacing() + w
            if current and need > width:
                rows.append((current, current_w, row_h))
                current, current_w, row_h = [], 0, 0
                need = w
            current.append((item, w, h))
            current_w = need
            row_h = max(row_h, h)
        if current:
            rows.append((current, current_w, row_h))
        return rows

    def _arrange(self, rect, test_only):
        spacing = self.spacing()
        width = max(80, rect.width())
        rows = self._rows(width)
        y = rect.y()
        for row_items, row_w, row_h in rows:
            x = rect.x() + max(0, width - row_w)
            for item, w, h in row_items:
                if not test_only:
                    item.setGeometry(QRect(QPoint(x, y + (row_h - h) // 2), QSize(w, h)))
                x += w + spacing
            y += row_h + spacing
        return max(0, y - rect.y() - spacing) if rows else 0


class SeatChip(QFrame):
    """One seat pill: member avatar, then '名字 状态' tinted by state, matching the web chips."""

    def __init__(self, name, state, detail, member, avatars):
        super().__init__()
        self.setObjectName("seatChip")
        tint = STATE_COLORS.get(state, "#9a9ca5")
        row = QHBoxLayout(self)
        row.setContentsMargins(3, 2, 9, 2)
        row.setSpacing(5)
        avatar = Avatar({"name": name, **member}, avatars, 20)
        row.addWidget(avatar)
        self.dot = QLabel("●")
        self.dot.setStyleSheet(f"color: {tint}; font-size: 7px; background: transparent; border: 0; padding: 0;")
        row.addWidget(self.dot)
        text = QLabel(f"{name} {STATES.get(state, state)}")
        text.setTextFormat(Qt.TextFormat.PlainText)
        text.setStyleSheet(f"color: {tint}; font-size: 12px; background: transparent; border: 0; padding: 0;")
        row.addWidget(text)
        self.setToolTip(f"{name}：{STATES.get(state, state)}" + (f" · {detail}" if detail else ""))
        self.setStyleSheet("QFrame#seatChip { background: #1d1e23; border: 1px solid #2c2f38; border-radius: 10px; }")
        pulse_label(self.dot, state == "sending")


class DoneChip(QFrame):
    def __init__(self, text):
        super().__init__()
        self.setObjectName("seatChip")
        row = QHBoxLayout(self)
        row.setContentsMargins(9, 2, 9, 2)
        row.setSpacing(0)
        caption = QLabel(text)
        caption.setTextFormat(Qt.TextFormat.PlainText)
        caption.setStyleSheet("color: #6c6f78; font-size: 12px; background: transparent; border: 0; padding: 0;")
        row.addWidget(caption)
        self.setStyleSheet("QFrame#seatChip { background: #1d1e23; border: 1px dashed #2c2f38; border-radius: 10px; }")


@dataclass
class Round:
    box: object
    timeline: object
    seats: dict = field(default_factory=dict)
    done: bool = False

    def update(self):
        layout = self.box.layout()
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        for name, (state, detail) in self.seats.items():
            layout.addWidget(SeatChip(name, state, detail, self.timeline.members.get(name, {}), self.timeline.avatars))
        if self.done:
            all_replied = bool(self.seats) and all(state == "replied" for state, _ in self.seats.values())
            layout.addWidget(DoneChip("全部已回复" if all_replied else "本轮等待结束"))
        self.box.setVisible(bool(self.seats) or self.done)


class Timeline(QWidget):
    older = Signal()
    preview = Signal(dict)
    follow = Signal(int, int)
    mention = Signal(str)
    quote = Signal(str, str)
    waiting = Signal(str)
    wheel = Signal(str)
    history_needed = Signal(bool)

    def __init__(self, avatars):
        super().__init__()
        self.avatars = avatars
        self.owner = "主人"
        self.members = {}
        self.records = {}
        self.files = {}
        self.widgets = []
        self.rounds = {}
        self.proofs = {}
        self.day = ""
        self.wheel_item = {}
        self.wheel_status = ""
        self.download_buttons = {}
        self.image_cache = {}
        self.gallery = []
        self.image_loading = set()
        self.image_loader = None
        self.query = ""
        self._animate = False
        self._jump_shown = False
        self._older_hint = False
        self._primed = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        bar = QHBoxLayout()
        bar.setContentsMargins(24, 6, 24, 0)
        self.more = button("加载更早消息", self.older.emit)
        self.more.setEnabled(False)
        bar.addWidget(self.more)
        bar.addStretch()
        layout.addLayout(bar)
        self.jump = button("回到最新 ↓", self.to_end, "jump")
        self.jump.setParent(self)
        self.jump.raise_()
        shadow = QGraphicsDropShadowEffect(self.jump)
        shadow.setBlurRadius(26)
        shadow.setOffset(0, 5)
        shadow.setColor(QColor(0, 0, 0, 130))
        self.jump.setGraphicsEffect(shadow)
        self.jump.setCursor(Qt.CursorShape.PointingHandCursor)
        self._jump_glow = glow(self.jump, 13)
        self._jump_anim = None
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.body = QWidget()
        self.body.setObjectName("timeline")
        band = QHBoxLayout(self.body)
        band.setContentsMargins(0, 0, 0, 0)
        band.setSpacing(0)
        column = QWidget()
        column.setMaximumWidth(880)
        band.addStretch()
        band.addWidget(column, 1)
        band.addStretch()
        self.rows = QVBoxLayout(column)
        self.rows.setContentsMargins(24, 8, 24, 16)
        self.rows.setSpacing(16)
        self.empty = label("正在读取聊天记录…", muted=True)
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.rows.addWidget(self.empty)
        self.rows.addStretch()
        self.scroll.setWidget(self.body)
        self.smooth = SmoothWheel(self.scroll)
        self.scroll.verticalScrollBar().valueChanged.connect(self._scroll_changed)
        self.scroll.verticalScrollBar().rangeChanged.connect(lambda *_: self._scroll_changed())
        self.jump.hide()
        layout.addWidget(self.scroll, 1)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.jump.adjustSize()
        self.jump.move(self.width() - self.jump.width() - 28, self.height() - self.jump.height() - 18)
        self.jump.raise_()

    def _scroll_changed(self):
        scroll = self.scroll.verticalScrollBar()
        shown = scroll.maximum() > scroll.value() + 48
        if shown != self._jump_shown:
            self._jump_shown = shown
            if self._jump_anim is not None:
                try:
                    self._jump_anim.stop()
                except RuntimeError:
                    # DeleteWhenStopped frees the C++ object once a previous
                    # animation finishes; the stale handle must never abort the
                    # hide logic again.
                    pass
                self._jump_anim = None
            if shown:
                self.jump.setVisible(True)
                # Rise 10px into place; opacity fading would evict the drop-shadow
                # effect (Qt allows only one graphics effect per widget).
                self.jump.adjustSize()
                x = self.width() - self.jump.width() - 28
                y = self.height() - self.jump.height() - 18
                if reduced_motion():
                    self.jump.move(x, y)
                    return
                self.jump.move(x, y + 10)
                animation = QPropertyAnimation(self.jump, b"pos", self)
                animation.setDuration(170)
                animation.setStartValue(QPoint(x, y + 10))
                animation.setEndValue(QPoint(x, y))
                animation.setEasingCurve(QEasingCurve.Type.OutCubic)
                animation.start(QAbstractAnimation.DeletionPolicy.DeleteWhenStopped)
                self._jump_anim = animation
            elif reduced_motion():
                self.jump.hide()
            else:
                # Symmetric exit: sink 8px while accelerating away, then hide.
                animation = QPropertyAnimation(self.jump, b"pos", self)
                animation.setDuration(140)
                animation.setStartValue(self.jump.pos())
                animation.setEndValue(self.jump.pos() + QPoint(0, 8))
                animation.setEasingCurve(QEasingCurve.Type.InCubic)
                animation.finished.connect(self._jump_exit_done)
                animation.start(QAbstractAnimation.DeletionPolicy.DeleteWhenStopped)
                self._jump_anim = animation
        if scroll.maximum() > 0 and scroll.value() < 120 and self.more.isEnabled() and self._primed:
            if not self._older_hint:
                self._older_hint = True
                self.older.emit()
        elif scroll.value() >= 120:
            self._older_hint = False

    def _repin(self):
        scroll = self.scroll.verticalScrollBar()
        if scroll.maximum() - scroll.value() > 2 and self._primed:
            self.smooth.stop()
            scroll.setValue(scroll.maximum())

    def _jump_exit_done(self):
        if not self._jump_shown:
            self.jump.hide()

    def to_end(self, smooth=True):
        # Marks the timeline as intentionally positioned: the auto-load-older
        # trigger stays suppressed until the first bottom positioning lands,
        # so startup no longer cascades through the whole history upwards.
        self._primed = True
        self.smooth.stop()
        scroll = self.scroll.verticalScrollBar()
        target = scroll.maximum()
        distance = target - scroll.value()
        if not smooth or abs(distance) < 4 or reduced_motion():
            scroll.setValue(target)
            return
        from PySide6.QtCore import QAbstractAnimation, QEasingCurve, QPropertyAnimation
        animation = QPropertyAnimation(scroll, b"value", self)
        animation.setDuration(min(260, 120 + distance // 30))
        animation.setStartValue(float(scroll.value()))
        animation.setEndValue(float(target))
        animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        animation.finished.connect(lambda: scroll.setValue(scroll.maximum()))
        animation.start(QAbstractAnimation.DeletionPolicy.DeleteWhenStopped)

    def search(self, text):
        self.query = text.strip().casefold()
        self.history_needed.emit(bool(self.query))
        self._filter()

    def _filter(self):
        count = 0
        for widget, text, is_day in self.widgets:
            visible = (not self.query or (not is_day and self.query in text))
            widget.setVisible(visible)
            count += visible and not is_day
        self.empty.setVisible(not count)
        self.empty.setText("已加载记录中没有匹配消息，可加载更早记录继续找。" if self.query
                           else "还没有可显示的消息，和大家打声招呼吧。")

    def remember_files(self, items):
        for item in items:
            file_id = item.get("id")
            if file_id:
                self.files[file_id] = item
                for widget in self.download_buttons.get(file_id, ()):
                    self._attachment_title(widget, item.get("name") or file_id[:8])

    def append(self, batch, live=False):
        fresh = [item for item in events(batch) if item["id"] not in self.records]
        oldest = min(self.records, default=0)
        scroll = self.scroll.verticalScrollBar()
        position = scroll.value()
        previous_max = scroll.maximum()
        stick = previous_max - position <= 48
        last = max(self.records, default=0)
        for item in fresh:
            self.records[item["id"]] = item
        if not fresh:
            self._filter()
            return []
        if fresh[0]["id"] <= last:
            self._clear()
            for item in events(self.records.values()):
                self._render(item)
        else:
            self._animate = live and last > 0
            try:
                for item in fresh:
                    self._render(item)
            finally:
                self._animate = False
        self._filter()
        self._show_waiting()
        if not self.query:
            if oldest and fresh[-1]["id"] < oldest:
                self.smooth.stop()
                QTimer.singleShot(0, lambda: scroll.setValue(position + scroll.maximum() - previous_max))
            elif stick:
                QTimer.singleShot(0, self.to_end)
                if not live:
                    # Initial load keeps growing after the first pin: images and
                    # long bubbles finish layout late and push the bottom away.
                    # Re-pin a few times so the room opens settled on the latest
                    # message instead of stranded mid-history with the pill up.
                    for delay in (350, 900, 1800):
                        QTimer.singleShot(delay, self._repin)
        return fresh

    def _clear(self):
        for widget, _, _ in self.widgets:
            self.rows.removeWidget(widget)
            widget.hide()
            widget.deleteLater()
        self.widgets.clear()
        self.rounds.clear()
        self.proofs.clear()
        self.download_buttons.clear()
        self.day = ""

    def _place(self, widget, text, is_day=False):
        self.widgets.append((widget, text.casefold(), is_day))
        self.rows.insertWidget(self.rows.count() - 1, widget)
        if self._animate and not is_day:
            rise_in(widget)

    def _date(self, ts):
        day = str(ts or "")[:10]
        if day and day != self.day:
            widget = label(day_label(day))
            widget.setObjectName("date")
            widget.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._place(widget, day, True)
            self.day = day

    def _seat(self, rid, name, state, detail=""):
        entry = self.rounds.get(rid)
        if not entry or not name or name not in self.members:
            return False
        prior = entry.seats.get(name, ("", ""))[0]
        if prior not in TERMINAL or state == "replied":
            entry.seats[name] = (state, detail)
            entry.update()
        return True

    def _show_waiting(self):
        for rid in reversed(self.rounds):
            entry = self.rounds[rid]
            if not entry.done:
                names = [n for n, (state, _) in entry.seats.items() if state not in TERMINAL]
                if names:
                    self.waiting.emit(f"#{rid} · 等待 " + "、".join(names))
                    return
        self.waiting.emit("")

    def _round(self, item, layout):
        box = QWidget()
        box.setObjectName("seatRow")
        flow = FlowLayout(box, spacing=6)
        entry = Round(box, self, {name: ("sending", "") for name in item.get("members") or []})
        self.rounds[item["id"]] = entry
        layout.addWidget(box)
        entry.update()

    def _wheel(self, item, status):
        if item["id"] >= self.wheel_item.get("id", 0):
            self.wheel_item, self.wheel_status = item, status
            ts = str(item.get("ts") or "")[5:16].replace("T", " ")
            topic = TOPICS.get(item.get("share_topic"), "闲聊")
            self.wheel.emit(f"最近转盘 · {ts} · {item.get('share_sharer') or '?'} / {topic} · {status}")

    def _render(self, item):
        kind, code, rid = item.get("kind"), item.get("code"), item.get("reply_to")
        root = self.records.get(rid, {})
        wheel_start = root.get("request_type") == "share-wheel"
        if item.get("request_type") == "share-wheel":
            self._wheel(item, "等待分享")
            return
        if item.get("peer_ping") or code == "peer-round-closed":
            return
        if code == "dsh-request-bound":
            return
        if kind == "evidence":
            proof = self.proofs.get(item.get("ref"))
            if proof:
                missing = item.get("missing")
                turn = item.get("turn")
                proof.setText("未核对到" if missing else f"已核对 · DSH 第 {turn} 轮" if turn else "已核对")
                proof.setObjectName("metaMiss" if missing else "metaOk")
                proof.style().unpolish(proof)
                proof.style().polish(proof)
                proof.setToolTip(str(item.get("text") or ""))
                proof.show()
            return
        if code == "round-closed":
            if wheel_start:
                if self.wheel_item.get("id") == rid and self.wheel_status != "已分享":
                    self._wheel(root, "未开聊")
                return
            entry = self.rounds.get(rid)
            if entry:
                entry.done = True
                entry.update()
                return
        text = str(item.get("text") or "")
        if kind == "say":
            if wheel_start and item.get("from") == root.get("share_sharer"):
                self._wheel(root, "已分享")
            self._seat(rid, item.get("from"), "replied")
        elif kind == "file" and isinstance(item.get("file"), dict):
            file = item["file"]
            self.remember_files([file])
            self._seat(rid, item.get("from"), "replied")
            text = str(file.get("summary") or file.get("name") or "")
        elif kind != "progress" and item.get("seat"):
            state = item.get("state") or ("noreply" if code == "noreply" else "")
            if (state and self._seat(rid, item["seat"], state, text)) or wheel_start:
                return
        author = str((item.get("seat") if kind == "progress" else item.get("from")) or "system")
        if not text and not item.get("file_ids"):
            return
        self._date(item.get("ts"))
        if author == "system" and kind not in ("collection", "chore", "discuss"):
            note = label(text, muted=True, wrap=True)
            note.setObjectName("systemNote")
            note.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self._place(note, text)
            return
        self._message(item, author, text)

    @staticmethod
    def _attachment_title(widget, name):
        text = "附件 · " + str(name)
        widget.setText(widget.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, 210))
        widget.setToolTip(text)
        widget.setAccessibleName(text)

    def _set_image(self, holder, pixmap):
        if pixmap.isNull():
            return
        from PySide6.QtGui import QPainter, QPainterPath
        ratio = holder.devicePixelRatioF() or 1.0
        scaled = pixmap.scaled(int(320 * ratio), int(360 * ratio), Qt.AspectRatioMode.KeepAspectRatio,
                               Qt.TransformationMode.SmoothTransformation)
        w, h = scaled.width(), scaled.height()
        rounded = QPixmap(w, h)
        rounded.fill(Qt.GlobalColor.transparent)
        painter = QPainter(rounded)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        clip = QPainterPath()
        clip.addRoundedRect(0, 0, w, h, 11 * ratio, 11 * ratio)
        painter.setClipPath(clip)
        painter.drawPixmap(0, 0, scaled)
        painter.end()
        rounded.setDevicePixelRatio(ratio)
        holder.setPixmap(rounded)
        holder.setFixedSize(int(w / ratio), int(h / ratio))
        holder.show()

    def _load_image(self, file_id, holder):
        cached = self.image_cache.get(file_id)
        if cached is not None:
            self._set_image(holder, cached)
            return
        if not self.image_loader or file_id in self.image_loading:
            return
        self.image_loading.add(file_id)

        def done(pixmap):
            self.image_loading.discard(file_id)
            if pixmap is None:
                return
            self.image_cache[file_id] = pixmap
            # 全分辨率缓存只涨不跌：30 张或约 200MB 双闸，先进先出逐出（holder 已持缩放副本，逐出只影响回看重取）
            while len(self.image_cache) > 1 and (len(self.image_cache) > 30 or _cache_bytes(self.image_cache) > 200 * 1024 * 1024):
                self.image_cache.pop(next(iter(self.image_cache)))
            try:
                self._set_image(holder, pixmap)
                if not reduced_motion():
                    fade_in(holder, 200)
            except RuntimeError:
                pass

        self.image_loader(file_id, done)

    def _attachment(self, file_id, layout, mine):
        if not isinstance(file_id, str) or not FILE_ID.fullmatch(file_id):
            return
        initial = self.files.get(file_id, {})
        name = str(initial.get("name") or "")
        if re.search(r"\.(png|jpe?g|webp|gif)$", name, re.I):
            if file_id not in self.gallery:
                self.gallery.append(file_id)

            def emit_image(fid=file_id):
                info = dict(self.files.get(fid, {"id": fid}))
                info["gallery"] = list(self.gallery)
                self.preview.emit(info)

            holder = QLabel()
            holder.setObjectName("chatImage")
            holder.setCursor(Qt.CursorShape.PointingHandCursor)
            holder.setToolTip("点击预览 " + name)
            holder.mousePressEvent = lambda _event: emit_image()
            holder.hide()
            layout.addWidget(holder, 0, Qt.AlignmentFlag.AlignRight if mine else Qt.AlignmentFlag.AlignLeft)
            self._load_image(file_id, holder)
        widget = button("", lambda: self.preview.emit(self.files.get(file_id, {"id": file_id})), "messageAttachment")
        self._attachment_title(widget, initial.get("name") or file_id[:8])
        layout.addWidget(widget, 0, Qt.AlignmentFlag.AlignRight if mine else Qt.AlignmentFlag.AlignLeft)
        self.download_buttons.setdefault(file_id, []).append(widget)

    def _message(self, item, author, text):
        kind = item.get("kind")
        mine = author == self.owner
        member = self.members.get(author, {})
        display_name = author if author != "system" else "房间"
        row = QWidget()
        line = QHBoxLayout(row)
        line.setContentsMargins(0, 0, 0, 0)
        line.setSpacing(10)
        card = QWidget()
        card.setMaximumWidth(640)
        parts = QVBoxLayout(card)
        parts.setContentsMargins(0, 0, 0, 0)
        parts.setSpacing(5)
        avatar = Avatar({"name": display_name, **member}, self.avatars, 26, owner=mine)
        if member:
            avatar.setToolTip("双击 @" + author)
            avatar.mouseDoubleClickEvent = lambda _event: self.mention.emit(author)
        top = QHBoxLayout()
        top.setContentsMargins(2, 0, 2, 0)
        top.setSpacing(7)
        collab_note = item.get("collaboration_note")
        mode = ("工作动态" if kind == "progress" else "群文件" if kind == "file" else
                (f"补充到 #{item.get('thread')} · 已开始汇总" if item.get("during_summary")
                 else f"补充到协作 #{item.get('thread')}") if collab_note else
                f"协作 · 最多 {item['round_limit']} 轮" if item.get("round_limit") else
                "讨论" if item.get("discuss") or kind == "discuss" else
                "记忆征集" if kind == "collection" else "记忆整理" if kind == "chore" else
                "快速闲聊" if mine and item.get("mode") == "chat" else
                "认真任务" if mine and item.get("mode") == "task" else VIA.get(item.get("via"), ""))
        stamp = str(item.get("ts") or "")[11:16]
        meta = label("  ".join(s for s in (display_name, stamp) if s), muted=True, wrap=True)
        meta.setObjectName("meta")
        if kind == "progress":
            meta.setToolTip("由房间生成的工作动态，不是成员正式回复")
        if mine:
            top.addStretch()
        top.addWidget(meta)
        if mode:
            channel = label(mode)
            channel.setObjectName("metaBadge")
            top.addWidget(channel)
        proof = label(muted=True)
        proof.setObjectName("metaBadge")
        proof.hide()
        top.addWidget(proof)
        self.proofs[item["id"]] = proof
        if not mine:
            top.addStretch()
        parts.addLayout(top)

        fill, bottom, edge, ink = bubble_colors(author, mine, member.get("color"))
        box = QFrame()
        box.setObjectName("bubble")
        corner = "right" if mine else "left"
        box.setStyleSheet(f"QFrame#bubble {{ background: qlineargradient(x1:0,y1:0,x2:1,y2:1,"
                          f"stop:0 {fill},stop:1 {bottom}); border: 1px solid {edge}; border-radius: 14px;"
                          f"border-top-{corner}-radius: 4px; }}"
                          f"QLabel {{ color: {ink}; background: transparent; }}")
        body = QVBoxLayout(box)
        body.setContentsMargins(13, 9, 13, 9)
        content = label(wrap=True)
        content.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        content.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse |
                                        Qt.TextInteractionFlag.TextSelectableByKeyboard |
                                        Qt.TextInteractionFlag.LinksAccessibleByMouse)
        content.setOpenExternalLinks(True)
        body.addWidget(content)
        bubble_line = QHBoxLayout()
        bubble_line.setSpacing(0)
        if mine:
            bubble_line.addStretch()
        bubble_line.addWidget(box, 1)
        if not mine:
            bubble_line.addStretch()
        parts.addLayout(bubble_line)

        def show_text(value):
            rich = linkify(value)
            if rich:
                content.setTextFormat(Qt.TextFormat.RichText)
                content.setText(rich)
            else:
                content.setTextFormat(Qt.TextFormat.PlainText)
                content.setText(value)
            metrics = content.fontMetrics()
            width = max((metrics.horizontalAdvance(line[:400]) for line in value.splitlines()), default=0)
            box.setMaximumWidth(max(56, min(640, width + 34)))

        if len(text) > 420 or text.count("\n") > 9:
            clipped = "\n".join(text.splitlines()[:9])[:590].rstrip()
            short = clipped + "…" if len(clipped) < len(text) else clipped
            show_text(short)
            expand_state = {"on": False}

            def expand():
                expand_state["on"] = not expand_state["on"]
                show_text(text if expand_state["on"] else short)
                expand_btn.setText("收起" if expand_state["on"] else "展开全文")

            expand_btn = button("展开全文", expand)
            parts.addWidget(expand_btn, 0, Qt.AlignmentFlag.AlignRight if mine else Qt.AlignmentFlag.AlignLeft)
        else:
            show_text(text)
        for file_id in [*(item.get("file_ids") or []), (item.get("file") or {}).get("id")]:
            self._attachment(file_id, parts, mine)
        if mine and not item.get("collaboration_note") and item.get("discuss"):
            thread = item.get("thread")
            root = thread or item["id"]
            limit = item.get("round_limit") or 0
            caption = f"继续话题 #{root}" if thread else "补充要求"
            parts.addWidget(button(caption, lambda: self.follow.emit(root, limit)))
        if (mine and kind == "say" and not item.get("collaboration_note")) or kind in ("collection", "chore", "discuss"):
            self._round(item, parts)
        row.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)

        def contact(pos, member_name=author, source=row, body=text, who=author):
            menu = QMenu(source)
            if member_name in self.members or member_name == self.owner:
                menu.addAction(f"@ {member_name}", lambda: self.mention.emit(member_name))
            if body.strip():
                menu.addAction("复制内容", lambda: QApplication.clipboard().setText(body))
                excerpt = body.strip().replace("\n", " ")[:80]
                menu.addAction("引用回复", lambda: self.quote.emit(who, excerpt))
            menu.exec(source.mapToGlobal(pos))

        row.customContextMenuRequested.connect(contact)
        # 气泡可视区主要被 content/box 盖住，右键事件到不了 row——同样接线，各自映射坐标
        for part in (content, box):
            part.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            part.customContextMenuRequested.connect(lambda pos, src=part: contact(pos, source=src))
        if mine:
            line.addStretch(2)
            line.addWidget(card, 6)
            line.addWidget(avatar, 0, Qt.AlignmentFlag.AlignTop)
        else:
            line.addWidget(avatar, 0, Qt.AlignmentFlag.AlignTop)
            line.addWidget(card, 6)
            line.addStretch(2)
        self._place(row, f"{author} {mode} {text}")
