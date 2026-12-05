"""One Qt window; each room owns its connection, conversation and draft."""

import re
from datetime import datetime

from PySide6.QtCore import (QAbstractAnimation, QEvent, QEasingCurve, QPoint, QPropertyAnimation, QSize,
                            Qt, QTimer, QUrl, Signal)
from PySide6.QtGui import QDesktopServices, QImage, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (QApplication, QButtonGroup, QCheckBox, QComboBox, QFileDialog, QFrame,
                               QHBoxLayout, QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QMenu, QMessageBox,
                               QPlainTextEdit, QPushButton, QSizePolicy, QSpinBox, QStackedWidget, QSystemTrayIcon,
                               QVBoxLayout, QWidget)

try:
    from PySide6.QtWebEngineWidgets import QWebEngineView
except ImportError:  # 精简构建不含 WebEngine 时静默降级——点脸无反应，其余无恙
    QWebEngineView = None

from account_dialog import AccountDialog
from imageviewer import ImageViewer
from room_api import PAGE_SIZE, RequestError, RoomClient, file_route
from theme import (STYLE, Avatar, AvatarPool, ElidedLabel, Typing, combo_arrow_path, fade_in, fade_window, glyph, glow,
                   label, SilkCombo)
from timeline import Timeline, button
from transfers import (Attachment, FILE_FILTER, IMAGE_SUFFIXES, FilePreview, RoomFiles, confirmation, show_error,
                       size_text, upload)

MODES = (("自动判断", "auto"), ("快速闲聊", "chat"), ("认真任务", "task"), ("讨论", "discuss"), ("协作", "collaborate"))
ROOMS = {"family": ("家庭工程", "家庭"), "company": ("公司工程", "公司")}
# 有官方 Live2D 皮的成员：点侧栏名字，右栏开脸（与网页版行为一致）
L2D_MODELS = {"米粒": "nyamu", "青柠": "青柠"}
L2D_URL = "http://127.0.0.1:8321/index.html?char={key}&bare=1"
MENTION = re.compile(r"(?<![a-zA-Z0-9_./@＠])[@＠]([\w-]+)(?![\w./@-])")
AT_CURSOR = re.compile(r"(?<![a-zA-Z0-9_./@＠])[@＠][\w-]*$")
AT_QUERY = re.compile(r"(?<![A-Za-z0-9_./@])[@＠]([\w-]*)$")


class MentionPopup(QFrame):
    """Floating '@' completion list, mirroring the web mention menu."""

    picked = Signal(str)

    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("mentionPopup")
        self.layout = QVBoxLayout(self)
        self.layout.setContentsMargins(5, 5, 5, 5)
        self.layout.setSpacing(1)
        self.buttons = []
        self.names = []
        self.index = 0
        self.hide()

    def set_choices(self, choices):
        while self.layout.count():
            item = self.layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self.buttons = []
        self.names = [name for name, _ in choices]
        self.index = 0
        row_height = self.fontMetrics().lineSpacing() + 14
        for i, (name, title) in enumerate(choices):
            entry = QPushButton(f"@{name} · {title}" if title else "@" + name)
            entry.setObjectName("mentionItem")
            entry.setCursor(Qt.CursorShape.PointingHandCursor)
            entry.setFixedHeight(row_height)
            entry.clicked.connect(lambda _checked=False, member=name: self.picked.emit(member))
            entry.setProperty("selected", i == 0)
            self.layout.addWidget(entry)
            self.buttons.append(entry)
        self.setFixedSize(280, row_height * len(self.buttons) + 12)

    def move_selection(self, delta):
        if not self.buttons:
            return
        self.index = (self.index + delta + len(self.buttons)) % len(self.buttons)
        for i, entry in enumerate(self.buttons):
            entry.setProperty("selected", i == self.index)
            entry.style().unpolish(entry)
            entry.style().polish(entry)

    def current(self):
        return self.names[self.index] if 0 <= self.index < len(self.names) else ""
CODE = re.compile(r"```[\s\S]*?```|`[^`\n]*`")
PRESENCE = {"ok": ("#55d396", "通道可用"), "warn": ("#f5b94a", "待确认"), "down": ("#f2706b", "未连接")}


class ComposeEdit(QPlainTextEdit):
    files_added = Signal(list)
    focus_changed = Signal(bool)
    send_requested = Signal()

    def __init__(self):
        super().__init__()
        self.document().setDocumentMargin(0)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.textChanged.connect(self.fit_height)
        self._vshift = 0
        QTimer.singleShot(0, self.fit_height)

    def fit_height(self):
        """Measure after the layout pass, then grow like the web textarea: one line when empty, capped near eight lines."""
        if self.viewport().width() > 0:
            self._apply_height()
        else:
            QTimer.singleShot(0, self._apply_height)

    def _apply_height(self):
        metrics = self.fontMetrics()
        line = metrics.lineSpacing()
        pad = 4  # stylesheet padding-top; text starts this many pixels below the frame edge
        # Measure the laid-out document itself instead of estimating wraps from font
        # metrics: QPlainTextDocumentLayout.documentSize().height() is the true count
        # of visual (post-wrap) lines, exact for mixed CJK/emoji text. The old estimate
        # undercounted wrapped lines, the box stayed too short, and the cursor-following
        # scroll pushed line 1 out of view.
        lines = max(1, int(self.document().documentLayout().documentSize().height()))
        capped = int(line * 8 + pad * 2)
        height = int(min(lines * line + pad * 2, capped))
        if lines == 1:
            # Single line: match the side buttons and centre the visible ink on the
            # button centreline (QQ/Slack-style pill). Line-box centring alone is not
            # enough: glyph ink sits slightly low inside the line box, so the box must
            # ride ~2px high. Calibrated by pixel measurement with the real app font
            # (lineSpacing 19, baseline 16px into the line box, mixed-script ink 14px).
            height = max(height, 34)
            shift = max(0, round((height - line) / 2 - pad) - 2)
        else:
            shift = 0
        if shift != self._vshift:
            self._vshift = shift
            self.setViewportMargins(0, shift, 0, 0)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded if height >= capped
                                        else Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        if abs(height - self.height()) > 2:
            from theme import reduced_motion
            if reduced_motion() or not self.isVisible():
                self.setFixedHeight(height)
                return
            # Slack-style growth: tween the height over ~110ms instead of snapping
            # when a new line appears. Retargeted per keystroke, like the wheel scroll.
            animation = getattr(self, "_grow", None)
            if animation is None:
                from PySide6.QtCore import QVariantAnimation
                animation = QVariantAnimation(self)
                animation.setEasingCurve(QEasingCurve.Type.OutCubic)
                animation.valueChanged.connect(lambda value: self.setFixedHeight(int(value)))
                self._grow = animation
            animation.stop()
            animation.setStartValue(float(self.height()))
            animation.setEndValue(float(height))
            animation.setDuration(110)
            animation.start()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit_height()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if event.modifiers() & (Qt.KeyboardModifier.ShiftModifier | Qt.KeyboardModifier.ControlModifier):
                super().keyPressEvent(event)
            else:
                self.send_requested.emit()
            return
        super().keyPressEvent(event)

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self.focus_changed.emit(True)

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self.focus_changed.emit(False)

    def canInsertFromMimeData(self, source):
        return any(url.isLocalFile() for url in source.urls()) or super().canInsertFromMimeData(source)

    def insertFromMimeData(self, source):
        paths = [url.toLocalFile() for url in source.urls() if url.isLocalFile()]
        if paths:
            self.files_added.emit(paths)
        else:
            super().insertFromMimeData(source)


class RoomCard(QPushButton):
    def __init__(self, title, activate):
        super().__init__()
        self.setObjectName("room")
        self.setCheckable(True)
        self.setFixedHeight(54)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 6, 10, 6)
        layout.setSpacing(10)
        self.badge = label(title[:1])
        self.badge.setFixedSize(34, 34)
        self.badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.badge)
        names = QVBoxLayout()
        names.setSpacing(0)
        self.title = label()
        self.subtitle = label()
        self.subtitle.setObjectName("subtle")
        for text in (self.title, self.subtitle):
            text.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            names.addWidget(text)
        layout.addLayout(names, 1)
        for child in (self.badge, self.title, self.subtitle):
            child.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.clicked.connect(lambda: activate())
        self.toggled.connect(self.paint_badge)
        self.paint_badge(False)
        self.describe(title, "正在连接…")

    def paint_badge(self, active):
        background = ("qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 #4a86ff,stop:1 #2f63da)"
                      if active else "#23252b")
        self.badge.setStyleSheet(f"background: {background}; border-radius: 10px; "
                                 f"color: {'#fff' if active else '#9a9ca5'}; font-weight: 600;")

    def describe(self, title, status):
        self.badge.setText(title[:1])
        self.title.setText(title)
        self.subtitle.setText(status)
        self.setAccessibleName(f"{title}，{status}")


class RoomPage(QWidget):
    summary = Signal(str)
    activity = Signal(int)
    l2d_requested = Signal(str)

    def __init__(self, endpoint, parent=None):
        super().__init__(parent)
        self.setObjectName("page")
        self.room_id = endpoint.room_id
        title, self.scope = ROOMS[self.room_id]
        self.client = RoomClient(endpoint, self)
        self.avatars = AvatarPool(self.client, self)
        self.members = {}
        self.presence_rows = {}
        self.owner = ""
        self.connected = False
        self.connected_label = "正在连接…"
        self.sending = False
        self.oldest_reached = False
        self.older_pending = False
        self.topic = 0
        self.topic_limit = 0
        self.active_work = []
        self.code_diff = {}
        self.attachments = []

        self.roster = QListWidget()
        self.roster.setObjectName("roster")
        self.roster.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.roster.itemClicked.connect(lambda item: self.open_l2d(item.data(Qt.ItemDataRole.UserRole)))
        self.roster.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.roster.customContextMenuRequested.connect(self.open_roster_contact)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        header = QFrame()
        header.setObjectName("header")
        line = QHBoxLayout(header)
        line.setContentsMargins(24, 10, 24, 10)
        line.setSpacing(12)
        header.setMinimumHeight(64)
        titles = QVBoxLayout()
        titles.setSpacing(1)
        self.title = label(title)
        self.title.setObjectName("title")
        self.subtitle = label("独立房间 · 正在连接", muted=True, wrap=True)
        self.subtitle.setObjectName("subtle")
        titles.addWidget(self.title)
        titles.addWidget(self.subtitle)
        line.addLayout(titles, 3)
        self.search = QLineEdit()
        self.search.setObjectName("search")
        self.search.setAccessibleName("搜索消息")
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText("搜索消息  Ctrl+K")
        self.search.setFixedHeight(36)
        self.search.setMaximumWidth(240)
        self.search.addAction(glyph("search"), QLineEdit.ActionPosition.LeadingPosition)
        line.addWidget(self.search, 2)
        self.file_btn = button("群文件", self.open_files, "filesButton")
        self.help_btn = button("导引", self.open_guide, "filesButton")
        self.file_btn.setFixedHeight(36)
        self.file_btn.setIcon(glyph("files"))
        line.addWidget(self.file_btn)
        line.addWidget(self.help_btn)
        root.addWidget(header)

        self.approval = QFrame()
        self.approval.setObjectName("banner")
        bar = QHBoxLayout(self.approval)
        self.code_text = label(wrap=True)
        self.code_text.setObjectName("notice")
        bar.addWidget(self.code_text, 1)
        self.approve = button("批准", lambda: self.code_action("approve"))
        self.revert = button("恢复已批准版本", lambda: self.code_action("revert"))
        self.auto_stop = button("关闭自动批准", lambda: self.code_action("auto-stop"))
        for control in (self.approve, self.revert, self.auto_stop):
            bar.addWidget(control)
        notice = QHBoxLayout()
        notice.setContentsMargins(24, 0, 24, 0)
        notice.addWidget(self.approval)
        root.addLayout(notice)
        self.approval.hide()

        self.timeline = Timeline(self.avatars)
        self.timeline.mention.connect(self.mention)
        self.timeline.quote.connect(self.insert_quote)
        self.timeline.follow.connect(self.set_topic)
        self.timeline.preview.connect(self.open_preview)
        self.timeline.older.connect(self.load_older)
        self.timeline.history_needed.connect(self.history_load)
        self.timeline.image_loader = self.load_image
        self._want_history = False
        self.search.textChanged.connect(self.timeline.search)
        root.addWidget(self.timeline, 1)

        composer = QFrame()
        composer.setObjectName("dock")
        composer.setMaximumWidth(928)
        self.form = QVBoxLayout(composer)
        self.form.setContentsMargins(0, 0, 0, 0)
        self.form.setSpacing(6)
        work = QHBoxLayout()
        self.work_status = label(muted=True, wrap=True)
        self.work_status.hide()
        work.addWidget(self.work_status, 1)
        self.stop_work = button("停止协作…", self.open_work)
        self.stop_work.hide()
        work.addWidget(self.stop_work)
        self.form.addLayout(work)
        self.waiting = Typing()
        self.timeline.waiting.connect(self.waiting.set_base)
        self.form.addWidget(self.waiting)
        self.wheel = label(muted=True)
        self.wheel.setObjectName("subtle")
        self.wheel.hide()
        self.timeline.wheel.connect(lambda text: self._show_label(self.wheel, text))
        self.form.addWidget(self.wheel)
        topic = QHBoxLayout()
        self.topic_label = label(muted=True)
        self.exit_topic = button("退出话题", lambda: self.set_topic(0, 0))
        topic.addWidget(self.topic_label, 1)
        topic.addWidget(self.exit_topic)
        self.form.addLayout(topic)
        self.topic_label.hide()
        self.exit_topic.hide()
        self.error = label(wrap=True)
        self.error.setObjectName("error")
        self.error.hide()
        self.form.addWidget(self.error)

        self.attachment_box = QWidget()
        attachments = QVBoxLayout(self.attachment_box)
        attachments.setContentsMargins(0, 0, 0, 0)
        attachments.setSpacing(4)
        self.attachment_list = QListWidget()
        self.attachment_list.setMaximumHeight(66)
        self.attachment_list.itemDoubleClicked.connect(self.remove_attachment)
        attachments.addWidget(self.attachment_list)
        checks = QHBoxLayout()
        self.scope_check = QCheckBox(f"仅含{self.scope}资料")
        self.secret_check = QCheckBox("已去除凭据")
        self.scope_check.toggled.connect(self.update_send)
        self.secret_check.toggled.connect(self.update_send)
        checks.addWidget(self.scope_check)
        checks.addWidget(self.secret_check)
        checks.addStretch()
        self.clear_files = button("移除全部", self.clear_attachments)
        checks.addWidget(self.clear_files)
        attachments.addLayout(checks)
        self.attachment_box.hide()
        self.form.addWidget(self.attachment_box)

        entry = QFrame()
        entry.setObjectName("composer")
        compose = QHBoxLayout(entry)
        compose.setContentsMargins(16, 9, 10, 9)
        compose.setSpacing(10)
        self.clip = button("+", self.choose_files, "attachButton")
        self.clip.setFixedSize(34, 34)
        self.clip.setAccessibleName("添加文件")
        self.clip.setToolTip("添加文件；也支持拖到输入框")
        self.at = button("@", self.open_mentions, "mentionButton")
        self.at.setFixedSize(34, 34)
        self.at.setAccessibleName("点名")
        self.at.setToolTip("只点名一位或几位成员")
        self.input = ComposeEdit()
        self.input.setObjectName("messageInput")
        self.input.setAccessibleName("输入消息")
        self.input.setPlaceholderText("给大家说点什么… 输入 @ 可只叫一位或几位")
        self.input.files_added.connect(self.stage_files)
        self.input.focus_changed.connect(lambda on: self._focus_frame(entry, on))
        self.input.textChanged.connect(self.update_send)
        self.input.send_requested.connect(self.send)
        self.input.installEventFilter(self)
        self.input.textChanged.connect(self.update_mention_popup)
        self.input.cursorPositionChanged.connect(self.update_mention_popup)
        self.mention_popup = MentionPopup(self)
        self.mention_popup.picked.connect(self.mention)
        self.send_btn = button("", self.send, "send")
        self.send_btn.setIcon(glyph("send"))
        self.send_btn.setIconSize(QSize(23, 23))
        self.send_btn.setFixedSize(38, 38)
        self.send_btn.setAccessibleName("发送")
        self.send_btn.setToolTip("Enter 发送 · Shift+Enter 换行")
        self._glows = [glow(self.clip, 10), glow(self.at, 10), glow(self.send_btn, 12)]
        for control in (self.clip, self.at):
            compose.addWidget(control, 0, Qt.AlignmentFlag.AlignBottom)
        compose.addWidget(self.input, 1, Qt.AlignmentFlag.AlignBottom)
        compose.addWidget(self.send_btn, 0, Qt.AlignmentFlag.AlignBottom)
        self.form.addWidget(entry)

        options = QHBoxLayout()
        options.setContentsMargins(6, 0, 6, 0)
        self.recipients = label(muted=True, wrap=True)
        self.recipients.setObjectName("subtle")
        options.addWidget(self.recipients, 1)
        self.rounds = QSpinBox()
        self.rounds.setRange(1, 50)
        self.rounds.setValue(3)
        self.rounds.setSuffix(" 轮")
        self.rounds.setToolTip("最多协作轮数")
        self.rounds.hide()
        options.addWidget(self.rounds)
        self.mode = SilkCombo()
        self.mode.setAccessibleName("回复模式")
        for caption, value in MODES:
            self.mode.addItem(caption, value)
        self.mode.setCurrentIndex(0)
        self.mode.currentIndexChanged.connect(self.update_send)
        options.addWidget(self.mode)
        self.form.addLayout(options)
        outer = QVBoxLayout()
        outer.setContentsMargins(24, 4, 24, 14)
        outer.addWidget(composer)
        root.addLayout(outer)

        self.client.metadata.connect(self.identify)
        self.client.messages.connect(self.ingest)
        self.client.connection.connect(self.connection)
        self.status_timer = QTimer(self)
        self.status_timer.setInterval(18000)
        self.status_timer.timeout.connect(self.refresh_status)
        self.refresh_timer = QTimer(self)
        self.refresh_timer.setSingleShot(True)
        self.refresh_timer.timeout.connect(self.refresh_status)
        self.update_send()

    @staticmethod
    def _focus_frame(frame, on):
        frame.setProperty("focused", "true" if on else "false")
        frame.style().unpolish(frame)
        frame.style().polish(frame)

    @staticmethod
    def _show_label(widget, text):
        widget.setText(text)
        widget.setVisible(bool(text))

    def start(self):
        self.client.start()
        self.status_timer.start()

    def identify(self, data):
        info = data.get("room") or {}
        self.title.setText(info.get("title") or ROOMS[self.room_id][0])
        self.subtitle.setText(info.get("subtitle") or "独立房间 · 不共享记录")
        self.owner = data.get("owner") or "主人"
        self.timeline.owner = self.owner
        members = {member["name"]: member for member in data.get("members") or []}
        if members == self.members:
            return
        self.members = self.timeline.members = members
        self.roster.clear()
        self.presence_rows.clear()
        for name, member in members.items():
            row = QWidget()
            layout = QHBoxLayout(row)
            layout.setContentsMargins(10, 3, 8, 3)
            layout.setSpacing(10)
            layout.addWidget(Avatar(member, self.avatars, 32))
            sub = QVBoxLayout()
            sub.setSpacing(0)
            sub.addWidget(label(name))
            caps = member.get("capabilities") or []
            text_only = bool(caps) and all(cap == "text" for cap in caps)
            caption = (member.get("title") or member.get("adapter") or "") + (" · 纯文本" if text_only else "")
            channel = ElidedLabel(caption)
            channel.setObjectName("subtle")
            channel.setProperty("muted", True)
            channel.setMinimumWidth(0)
            channel.setToolTip(caption)
            sub.addWidget(channel)
            layout.addLayout(sub, 1)
            dot = label()
            dot.setFixedSize(8, 8)
            self.status_color(dot, "#777985")
            layout.addWidget(dot)
            self.presence_rows[name] = (row, dot)
            item = QListWidgetItem()
            item.setSizeHint(QSize(0, 47))
            item.setData(Qt.ItemDataRole.UserRole, name)
            self.roster.addItem(item)
            self.roster.setItemWidget(item, row)
        self.update_send()

    def connection(self, online, text):
        self.connected, self.connected_label = online, text
        self.summary.emit(text)
        self.file_btn.setEnabled(online)
        self.timeline.more.setEnabled(online and not self.oldest_reached and not self.older_pending)
        for widget in (self.approve, self.revert, self.auto_stop, self.stop_work):
            widget.setEnabled(online)
        if online:
            self.refresh_status()
        else:
            for _, dot in self.presence_rows.values():
                self.status_color(dot, "#777985")
                dot.setToolTip("房间未连接，保留历史")
        self.update_send()

    def refresh_status(self):
        if self.connected:
            self.client.request("/api/presence", self._presence)
            self.client.request("/api/busy", self._busy)
            self.client.request("/api/code", self._approval)

    def _presence(self, data, error):
        if error or not self.connected:
            return
        for name, (widget, dot) in self.presence_rows.items():
            info = (data.get("seats") or {}).get(name, {})
            color, text = PRESENCE.get(info.get("state"), ("#777985", "未知"))
            self.status_color(dot, color)
            detail = " · ".join(part for part in (text, info.get("detail")) if part)
            dot.setToolTip(detail)
            widget.setToolTip(f"点击 @{name}\n{detail}")

    @staticmethod
    def status_color(dot, color):
        dot.setStyleSheet(f"background: {color}; border-radius: 4px;")

    def _busy(self, data, error):
        if error or not self.connected:
            return
        self.active_work = [topic for topic in data.get("active_collaborations") or [] if type(topic) is int]
        self.stop_work.setVisible(bool(self.active_work))
        self._show_label(self.work_status, ("进行中的协作  " + "、".join(f"#{topic}" for topic in self.active_work))
                         if self.active_work else "")

    def _approval(self, data, error):
        if error or not self.connected:
            return
        self.code_diff = data.get("diff") or {}
        files = self._changed_files(self.code_diff)
        window = data.get("auto_window") or {}
        active = bool(window.get("active"))
        expires = window.get("expires_at")
        notes = []
        if files:
            notes.append(f"{len(files)} 个房间文件待批准")
        if active:
            until = datetime.fromtimestamp(expires).strftime("%H:%M") if expires else ""
            notes.append("自动批准开启" + (f" · 至 {until}" if until else ""))
        self.code_text.setText("  /  ".join(notes))
        self.code_text.setToolTip("\n".join(files))
        self.approve.setVisible(bool(files))
        self.revert.setVisible(bool(files))
        self.auto_stop.setVisible(active)
        self.approval.setVisible(bool(notes))

    @staticmethod
    def _changed_files(diff):
        return [f"{caption} {path}" for key, caption in (("changed", "修改"), ("added", "新增"), ("removed", "删除"))
                for path in diff.get(key) or []]

    def code_action(self, action):
        files = self._changed_files(self.code_diff)
        title, note = {
            "approve": ("批准房间改动", "只批准本次改动，不开启自动批准。"),
            "revert": ("恢复已批准版本", "备份未通过的改动并恢复房间代码；批准版本以外的文件可能从运行目录移出。"),
            "auto-stop": ("关闭自动批准", "结束当前房间的自动批准窗口。"),
        }[action]
        extra = "\n".join(files[:12])
        if len(files) > 12:
            extra += f"\n另有 {len(files) - 12} 项。"
        if not confirmation(self, title, f"{self.title.text()}\n{note}\n{extra if action != 'auto-stop' else ''}"):
            return

        def verified(data, error):
            if error:
                self._show_label(self.error, show_error(error))
            elif action != "auto-stop" and self._changed_files(data.get("diff") or {}) != files:
                self._show_label(self.error, "待批准列表已变化，请重新检查。")
                self._approval(data, None)
            else:
                self.client.request(f"/api/code/{action}", self._action_done,
                                    body={"by": self.owner, "note": "主人在原生客户端确认"})

        self.client.request("/api/code", verified)

    def _action_done(self, _data, error):
        self._show_label(self.error, show_error(error) if error else "")
        self.refresh_status()

    def open_work(self):
        menu = QMenu(self)
        for topic in self.active_work:
            menu.addAction(f"停止协作 #{topic}", lambda _checked=False, root=topic: self.stop_topic(root))
        menu.exec(self.stop_work.mapToGlobal(self.stop_work.rect().bottomLeft()))

    def stop_topic(self, root):
        if confirmation(self, "停止协作", f"停止{self.title.text()}协作 #{root}？已执行的操作不能撤回。"):
            self.client.request("/api/collaboration/stop", self._action_done, body={"thread": root})

    def ingest(self, rows, source):
        fresh = self.timeline.append(rows, live=source in ("live", "catchup"))
        if source == "initial":
            self.oldest_reached = len(rows) < PAGE_SIZE or min(self.timeline.records, default=1) <= 1
            self.timeline.to_end()
        if source in ("live", "catchup"):
            if any(item.get("kind") in ("say", "discuss", "chore", "file") or item.get("code") for item in fresh):
                self.refresh_timer.start(650)
            for item in fresh:
                if item.get("code") in ("collaborate-stop", "collaborate-done") and item.get("thread") == self.topic:
                    self.set_topic(0, 0)
        if source == "live":
            count = sum(item.get("kind") in ("say", "file") and item.get("from") != self.owner for item in fresh)
            if count:
                self.activity.emit(count)

    def load_image(self, file_id, done):
        def finished(raw, error):
            if error or not raw or len(raw) > 8 * 1024 * 1024:
                done(None)
                return
            image = QImage.fromData(raw)
            done(None if image.isNull() else QPixmap.fromImage(image))

        self.client.request(f"/api/files/{file_id}/view", finished, binary=True)

    def history_load(self, wanted):
        self._want_history = wanted
        if wanted:
            self.load_older()

    def load_older(self):
        if not self.connected or self.oldest_reached or self.older_pending:
            return
        before = min(self.timeline.records, default=1)
        self.older_pending = True
        self.timeline.more.setEnabled(False)

        def done(data, error):
            self.older_pending = False
            if error:
                self._show_label(self.error, show_error(error))
            else:
                rows = data.get("messages") or []
                self.oldest_reached = len(rows) < PAGE_SIZE or any(item.get("id") == 1 for item in rows)
                self.timeline.append(rows)
                if self.oldest_reached:
                    self.timeline.more.setText("已到最早记录")
            self.timeline.more.setEnabled(self.connected and not self.oldest_reached)
            if not error and self._want_history and not self.oldest_reached:
                self.load_older()

        self.client.request(f"/api/messages?before={before}&limit={PAGE_SIZE}", done)

    def set_topic(self, root, limit):
        self.topic, self.topic_limit = root, limit
        self._show_label(self.topic_label, f"{'补充协作' if limit else '继续讨论'} #{root}" if root else "")
        self.exit_topic.setVisible(bool(root))
        self.update_send()
        if self.isVisible():
            self.input.setFocus()

    def at_query(self):
        cursor = self.input.textCursor()
        before = self.input.toPlainText()[:cursor.position()]
        match = AT_QUERY.search(before)
        if not match or cursor.hasSelection():
            return None
        return match.start(1) - 1, match[1]

    def update_mention_popup(self):
        popup = getattr(self, "mention_popup", None)
        if popup is None:
            return
        found = self.at_query()
        query = found[1] if found else None
        choices = [] if query is None else [(name, self.members.get(name, {}).get("title") or "")
                                            for name in self.members
                                            if name.casefold().startswith(query.casefold())]
        if not choices:
            popup.hide()
            return
        popup.set_choices(choices)
        anchor = self.input.mapTo(self, QPoint(0, 0))
        popup.move(max(8, anchor.x() - 24), max(4, anchor.y() - popup.height() - 8))
        popup.show()
        popup.raise_()

    def eventFilter(self, watched, event):
        if watched is self.input and event.type() == QEvent.Type.KeyPress:
            popup = getattr(self, "mention_popup", None)
            if popup is not None and popup.isVisible():
                key = event.key()
                if key in (Qt.Key.Key_Down, Qt.Key.Key_Up):
                    popup.move_selection(1 if key == Qt.Key.Key_Down else -1)
                    return True
                if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Tab) and popup.current():
                    self.mention(popup.current())
                    return True
                if key == Qt.Key.Key_Escape:
                    popup.hide()
                    return True
        return super().eventFilter(watched, event)

    def open_roster_contact(self, pos):
        item = self.roster.itemAt(pos)
        if item is None:
            return
        name = item.data(Qt.ItemDataRole.UserRole)
        if name not in self.members:
            return
        menu = QMenu(self)
        menu.addAction(f"@ {name}，只让点名的成员回复", lambda: self.mention(name))
        menu.exec(self.roster.mapToGlobal(pos))

    def open_l2d(self, name):
        if name in L2D_MODELS:
            self.l2d_requested.emit(name)

    def mention(self, name):
        if self.sending or name not in self.members:
            return
        popup = getattr(self, "mention_popup", None)
        if popup is not None:
            popup.hide()
        cursor = self.input.textCursor()
        text = self.input.toPlainText()
        before = text[:cursor.position()]
        match = AT_QUERY.search(before)
        if match and not cursor.hasSelection():
            cursor.setPosition(match.start(1) - 1, cursor.MoveMode.KeepAnchor)
            cursor.insertText(f"@{name} ")
        else:
            spacer = " " if before and not before[-1].isspace() else ""
            cursor.insertText(f"{spacer}@{name} ")
        self.input.setTextCursor(cursor)
        self.input.setFocus()

    def open_mentions(self):
        menu = QMenu(self)
        for name in self.members:
            menu.addAction("@" + name, lambda _checked=False, member=name: self.mention(member))
        menu.exec(self.at.mapToGlobal(self.at.rect().topLeft()))

    def insert_quote(self, author, excerpt):
        if self.sending:
            return
        popup = getattr(self, "mention_popup", None)
        if popup is not None:
            popup.hide()
        cursor = self.input.textCursor()
        prefix = f"@{author} " if author in self.members else ""
        cursor.insertText(f"{prefix}「{author}：{excerpt}」 ")
        self.input.setTextCursor(cursor)
        self.input.setFocus()

    def choose_files(self):
        paths, _ = QFileDialog.getOpenFileNames(self, f"添加{self.scope}附件", "", FILE_FILTER)
        self.stage_files(paths)

    def stage_files(self, paths):
        if not paths or self.sending:
            return
        if len(paths) + len(self.attachments) > 8:
            self._show_label(self.error, "一次最多添加 8 个附件。")
            return
        try:
            added = [Attachment.read(path) for path in paths]
        except (OSError, ValueError) as error:
            self._show_label(self.error, str(error))
            return
        self.attachments.extend(added)
        self.clear_checks()
        self.paint_attachments()
        self._show_label(self.error, "")

    def clear_checks(self):
        self.scope_check.setChecked(False)
        self.secret_check.setChecked(False)

    def clear_attachments(self):
        self.attachments.clear()
        self.clear_checks()
        self.paint_attachments()

    def remove_attachment(self, item):
        if not self.sending:
            self.attachments.pop(self.attachment_list.row(item))
            self.paint_attachments()

    def paint_attachments(self):
        self.attachment_list.clear()
        for attachment in self.attachments:
            suffix = " · 已入群（移除不撤回）" if attachment.file_id else ""
            self.attachment_list.addItem(f"{attachment.name} · {size_text(len(attachment.data))}{suffix}")
        self.attachment_list.setToolTip("双击从待发送列表移除")
        self.attachment_box.setVisible(bool(self.attachments))
        self.update_send()

    def update_send(self):
        text = self.input.toPlainText().strip()
        names = list(dict.fromkeys(MENTION.findall(CODE.sub(" ", text))))
        unknown = next((name for name in names if name not in self.members), "")
        confirmed = not self.attachments or (self.scope_check.isChecked() and self.secret_check.isChecked())
        tip = (f"找不到 @{unknown}，请从左栏选择" if unknown else
               "消息最多 2000 字" if len(text) > 2000 else
               "请确认附件范围与脱敏" if not confirmed else
               f"继续当前话题 #{self.topic}" if self.topic else
               "仅分享文件 · 不派发问答" if self.attachments and not text else
               "只通知 " + "、".join("@" + n for n in names) if names else "未点名 · 全员可回复")
        if len(text) > 1500 and not unknown:
            tip += f"　{len(text)} / 2000"
        self.recipients.setText(tip)
        self.send_btn.setEnabled(bool(self.connected and not self.sending and confirmed
                                      and not unknown and len(text) <= 2000 and (text or self.attachments)))
        self.file_btn.setEnabled(self.connected)
        self.mode.setEnabled(not self.topic and not self.sending)
        self.rounds.setVisible(not self.topic and self.mode.currentData() == "collaborate")
        for widget in (self.input, self.at, self.clip, self.rounds, self.clear_files, self.attachment_list,
                       self.scope_check, self.secret_check, self.exit_topic):
            widget.setEnabled(not self.sending)

    def send(self):
        if not self.send_btn.isEnabled():
            return
        text = self.input.toPlainText().strip()
        payload = {"text": text, "mode": self.mode.currentData()}
        if self.topic:
            payload["topic"] = self.topic
        elif payload["mode"] == "collaborate":
            payload["rounds"] = self.rounds.value()
        self.sending = True
        self.update_send()
        self._show_label(self.error, "")

        def finish(data, error):
            self.sending = False
            if error:
                count = sum(bool(item.file_id) for item in self.attachments)
                prefix = f"{count} 个附件已入群。 " if count else ""
                self._show_label(self.error, prefix + show_error(error))
                self.paint_attachments()
                return
            if data.get("collaboration_topic") and not self.topic:
                self.set_topic(data["collaboration_topic"], payload.get("rounds", 1))
            self.input.clear()
            self.clear_attachments()
            self.timeline.to_end()
            if self.isVisible():
                self.input.setFocus()

        def next_upload(info=None, error=None):
            if error:
                finish(None, error)
                return
            if info:
                self.timeline.remember_files([info])
                self.paint_attachments()
            pending = next((item for item in self.attachments if not item.file_id), None)
            if pending:
                upload(self.client, pending, next_upload)
            elif text:
                payload["file_ids"] = [item.file_id for item in self.attachments]

                def sent(data, error):
                    if not error and type(data.get("id")) is not int:
                        error = RequestError("没有收到消息编号", uncertain=True)
                    finish(data, error)

                self.client.request("/api/master", sent, body=payload)
            else:
                finish({}, None)

        next_upload()

    def open_guide(self):
        """Open the trilingual onboarding guide: bundled beside the exe in
        production, source tree in development."""
        import sys as _sys
        from pathlib import Path as _Path
        candidates = []
        base = getattr(_sys, "_MEIPASS", None)
        if base:
            candidates.append(_Path(base) / "guide.html")
        exe = _Path(_sys.executable).resolve()
        candidates += [exe.parent / "guide.html", exe.parent / "_internal" / "guide.html",
                       _Path(__file__).resolve().parent / "guide.html"]
        for path in candidates:
            if path.exists():
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
                return
        QMessageBox.information(self, "导引", "没有找到 guide.html，请检查安装包完整性。")

    def open_files(self):
        if getattr(self, "_drawer", None) is not None:
            return
        dimmer = QWidget(self)
        dimmer.setObjectName("drawerDimmer")
        dimmer.setGeometry(self.rect())
        dimmer.show()
        drawer = RoomFiles(self, self.client, self.scope)
        width = min(500, max(360, int(self.width() * 0.42)))
        drawer.setFixedWidth(width)
        drawer.setGeometry(self.width(), 0, width, self.height())
        drawer.show()
        drawer.raise_()
        dimmer.stackUnder(drawer)
        self._drawer, self._dimmer = drawer, dimmer

        dimmer.mousePressEvent = lambda _event: drawer.dismiss()
        drawer.dismissed.connect(lambda: self._slide_drawer(False))
        drawer.destroyed.connect(self._drawer_gone)
        self._slide_drawer(True)

    def _slide_drawer(self, opening):
        drawer = getattr(self, "_drawer", None)
        if drawer is None:
            return
        width = drawer.width()
        target_x = self.width() - width if opening else self.width()
        animation = QPropertyAnimation(drawer, b"pos", self)
        animation.setDuration(180)
        animation.setStartValue(drawer.pos())
        animation.setEndValue(QPoint(target_x, 0))
        animation.setEasingCurve(QEasingCurve.Type.OutCubic if opening else QEasingCurve.Type.InCubic)
        if not opening:
            def cleanup():
                self.timeline.remember_files(drawer.items)
                drawer.deleteLater()
            animation.finished.connect(cleanup)
        animation.start(QAbstractAnimation.DeletionPolicy.DeleteWhenStopped)
        if opening:
            drawer.setFocus(Qt.FocusReason.OtherFocusReason)

    def _drawer_gone(self, *_args):
        dimmer = getattr(self, "_dimmer", None)
        if dimmer is not None:
            dimmer.deleteLater()
        self._drawer = self._dimmer = None

    def _reposition_drawer(self):
        drawer = getattr(self, "_drawer", None)
        if drawer is None:
            return
        dimmer = getattr(self, "_dimmer", None)
        if dimmer is not None:
            dimmer.setGeometry(self.rect())
        width = drawer.width()
        drawer.setGeometry(max(0, self.width() - width), 0, width, self.height())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._reposition_drawer()

    def open_preview(self, info):
        name = (info.get("name") or "").lower()
        if Path(name).suffix in IMAGE_SUFFIXES and info.get("id"):
            self._open_image_viewer(info)
            return
        dialog = FilePreview(self, self.client, info)
        dialog.exec()
        dialog.deleteLater()

    def _open_image_viewer(self, info):
        holder = {}

        def loaded(raw, error):
            if error or not raw:
                dialog = FilePreview(self, self.client, info)
                dialog.exec()
                dialog.deleteLater()
                return
            image = QImage.fromData(raw)
            if image.isNull():
                return
            viewer = ImageViewer(self, QPixmap.fromImage(image), info.get("name") or "")
            ids = [fid for fid in (info.get("gallery") or []) if fid in self.timeline.image_cache]
            if len(ids) > 1 and info.get("id") in ids:
                state = {"pos": ids.index(info["id"])}

                def navigate(delta, _ids=ids, _state=state, _viewer=viewer):
                    _state["pos"] = (_state["pos"] + delta) % len(_ids)
                    fid = _ids[_state["pos"]]
                    finfo = self.timeline.files.get(fid, {})
                    _viewer.set_image(self.timeline.image_cache[fid], finfo.get("name") or "")

                viewer.on_navigate = navigate
            holder["viewer"] = viewer
            viewer.exec()
            holder.pop("viewer", None)
            viewer.deleteLater()

        try:
            self.client.request(file_route(info["id"], "view"), loaded, binary=True)
        except (ValueError, KeyError) as error:
            dialog = FilePreview(self, self.client, info)
            dialog.exec()
            dialog.deleteLater()


class MainWindow(QMainWindow):
    def __init__(self, endpoints, settings, icon, *, use_tray=True, account=None):
        super().__init__()
        self.settings = settings
        self.current = ""
        self.pages = {}
        self.l2d_dock = None
        self.l2d_view = None
        self.l2d_title = None
        self.cards = {}
        self.unread = {}
        self._quitting = False
        self.setWindowTitle("Hearth")
        self.setWindowIcon(icon)
        self.setMinimumSize(760, 550)
        self.resize(1180, 780)
        self.setStyleSheet(STYLE.replace("@COMBO_ARROW@", combo_arrow_path()))
        if geometry := self.settings.value("window/geometry"):
            self.restoreGeometry(geometry)
        shell = QWidget()
        frame = QHBoxLayout(shell)
        frame.setContentsMargins(0, 0, 0, 0)
        frame.setSpacing(0)
        self.setCentralWidget(shell)
        self.sidebar = QFrame()
        self.sidebar.setObjectName("sidebar")
        self.sidebar.setFixedWidth(256)
        left = QVBoxLayout(self.sidebar)
        left.setContentsMargins(12, 18, 12, 12)
        left.setSpacing(4)
        brand = QHBoxLayout()
        brand.setContentsMargins(8, 0, 8, 0)
        brand.setSpacing(10)
        symbol = label()
        symbol.setPixmap(icon.pixmap(34, 34))
        brand.addWidget(symbol)
        branding = QVBoxLayout()
        branding.setSpacing(0)
        name = label("Hearth")
        name.setObjectName("brand")
        branding.addWidget(name)
        brand_subtitle = label("家里的聊天室")
        brand_subtitle.setObjectName("subtle")
        branding.addWidget(brand_subtitle)
        brand.addLayout(branding)
        brand.addStretch()
        left.addLayout(brand)
        left.addSpacing(12)
        rooms = label("会话")
        rooms.setObjectName("section")
        left.addWidget(rooms)
        group = QButtonGroup(self)
        self.stack = QStackedWidget()
        self.rosters = QStackedWidget()
        for endpoint in endpoints:
            rid = endpoint.room_id
            page = RoomPage(endpoint, self)
            card = RoomCard(ROOMS[rid][0], lambda room=rid: self.switch(room))
            group.addButton(card)
            left.addWidget(card)
            self.pages[rid], self.cards[rid], self.unread[rid] = page, card, 0
            self.stack.addWidget(page)
            self.rosters.addWidget(page.roster)
            page.l2d_requested.connect(self.show_l2d)
            page.summary.connect(lambda text, room=rid: self.room_status(room, text))
            page.activity.connect(lambda count, room=rid: self.room_activity(room, count))
            page.client.metadata.connect(lambda _data, room=rid: self.room_status(room, self.pages[room].connected_label))
        left.addSpacing(8)
        members = label("成员")
        members.setObjectName("section")
        left.addWidget(members)
        left.addWidget(self.rosters, 1)
        owner_panel = QFrame()
        owner_panel.setObjectName("ownerPanel")
        owner_row = QHBoxLayout(owner_panel)
        owner_row.setContentsMargins(8, 10, 8, 4)
        owner_row.setSpacing(10)
        self.owner_badge = label("主")
        self.owner_badge.setObjectName("ownerBadge")
        self.owner_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.owner_badge.setFixedSize(32, 32)
        owner_row.addWidget(self.owner_badge)
        owner_column = QVBoxLayout()
        owner_column.setSpacing(1)
        self.owner_name = label("主人")
        self.footer = label(wrap=True)
        self.footer.setObjectName("subtle")
        owner_column.addWidget(self.owner_name)
        owner_column.addWidget(self.footer)
        owner_row.addLayout(owner_column, 1)
        left.addWidget(owner_panel)
        self.account_dialog = None
        if account is not None:
            origin, root, dev_http = account
            self.account_dialog = AccountDialog(self, origin, root, settings, dev_http)
            account_button = button("Hearth 账号", self._open_account)
            self.account_dialog.account_changed.connect(
                lambda name: account_button.setText(f"账号 · @{name}" if name else "Hearth 账号"))
            left.addWidget(account_button)
            self.account_dialog.restore()
        frame.addWidget(self.sidebar)
        frame.addWidget(self.stack, 1)
        self.search_shortcut = QShortcut(QKeySequence("Ctrl+K"), self)
        self.search_shortcut.activated.connect(lambda: self.pages[self.current].search.setFocus())
        self.tray = None
        if use_tray and QSystemTrayIcon.isSystemTrayAvailable():
            self._make_tray(icon)
        self.switch("family")

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if getattr(self, "sidebar", None):
            self.sidebar.setFixedWidth(196 if event.size().width() < 850 else 256)

    def _open_account(self):
        self.account_dialog.refresh()
        self.account_dialog.exec()

    def _make_tray(self, icon):
        self.tray = QSystemTrayIcon(icon, self)
        self.tray.setToolTip("Hearth")
        menu = QMenu(self)
        menu.addAction("显示窗口", self.show_window)
        self.keep_running = menu.addAction("关闭窗口时留在托盘")
        self.keep_running.setCheckable(True)
        self.keep_running.setChecked(self.settings.value("tray/resident", True, type=bool))
        self.keep_running.toggled.connect(lambda value: self.settings.setValue("tray/resident", value))
        self.notify = menu.addAction("通知（不显示消息正文）")
        self.notify.setCheckable(True)
        self.notify.setChecked(self.settings.value("tray/notify", False, type=bool))
        self.notify.toggled.connect(lambda value: self.settings.setValue("tray/notify", value))
        menu.addSeparator()
        menu.addAction("退出客户端", self.quit)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._tray_click)
        self.tray.messageClicked.connect(self._notify_click)
        self._notify_room = ""
        self.tray.show()

    def _notify_click(self):
        self.show_window()
        rid = self._notify_room
        if rid in self.pages and rid != self.current:
            self.switch(rid)

    def _tray_click(self, reason):
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self.show_window()

    def show_window(self):
        self.show()
        if self.isMinimized():
            self.showNormal()
        self.raise_()
        self.activateWindow()

    def _offer_guide(self):
        # Non-modal on purpose: a blocking QMessageBox.question would hang any
        # automated or scripted launch (tests, check-output, remote deployment).
        box = QMessageBox(self)
        box.setWindowTitle("欢迎使用 Hearth")
        box.setText("第一次使用？接入导引（简体/繁體/EN）带你在本机部署独立房间，约 15 分钟跑通。现在打开吗？")
        box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        box.setDefaultButton(QMessageBox.StandardButton.Yes)
        box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)

        def answered(result):
            if result == QMessageBox.StandardButton.Yes:
                page = self.pages.get("family") or next(iter(self.pages.values()), None)
                if page is not None:
                    page.open_guide()

        box.finished.connect(answered)
        box.open()

    def start(self):
        if not self.settings.value("guide_prompted", False, type=bool):
            self.settings.setValue("guide_prompted", True)
            QTimer.singleShot(1500, self._offer_guide)
        for page in self.pages.values():
            page.start()

    def show_l2d(self, name):
        key = L2D_MODELS.get(name)
        if not key or QWebEngineView is None:
            return
        if self.l2d_dock is None:
            dock = QFrame()
            dock.setObjectName("l2dDock")
            dock.setFixedWidth(340)
            lay = QVBoxLayout(dock)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(0)
            bar = QHBoxLayout()
            bar.setContentsMargins(12, 8, 8, 4)
            self.l2d_title = label()
            self.l2d_title.setObjectName("section")
            bar.addWidget(self.l2d_title, 1)
            close = button("×", lambda: dock.hide(), "filesButton")
            close.setFixedSize(28, 28)
            close.setAccessibleName("关闭 Live2D 面板")
            bar.addWidget(close)
            lay.addLayout(bar)
            self.l2d_view = QWebEngineView(dock)
            lay.addWidget(self.l2d_view, 1)
            self.centralWidget().layout().addWidget(dock)
            dock.hide()
            self.l2d_dock = dock
        self.l2d_title.setText(name)
        self.l2d_view.setUrl(QUrl(L2D_URL.format(key=key)))
        self.l2d_dock.show()

    def switch(self, rid):
        self.current = rid
        page = self.pages[rid]
        self.unread[rid] = 0
        self._update_title()
        self.cards[rid].setChecked(True)
        if self.stack.currentWidget() is not page and self.isVisible():
            fade_in(page, 170)
        self.stack.setCurrentWidget(page)
        self.rosters.setCurrentWidget(page.roster)
        self.room_status(rid, page.connected_label)

    def room_status(self, rid, text):
        page = self.pages[rid]
        count = self.unread[rid]
        status = ("实时连接" if page.connected else "等待连接") if not count else f"{count} 条未读"
        self.cards[rid].describe(page.title.text(), status)
        self.cards[rid].setToolTip(text)
        if rid == self.current:
            owner = page.owner or "主人"
            self.owner_badge.setText(owner[:1])
            self.owner_name.setText(owner)
            self.footer.setText(text)

    def _update_title(self):
        total = sum(self.unread.values())
        self.setWindowTitle(f"Hearth — {total} 条未读" if total else "Hearth")

    def room_activity(self, rid, count):
        if rid != self.current or not self.isVisible() or self.isMinimized():
            self.unread[rid] += count
            self.room_status(rid, self.pages[rid].connected_label)
            self._update_title()
            if not self.isActiveWindow():
                QApplication.alert(self, 3000)
            if self.tray and self.notify.isChecked():
                self._notify_room = rid
                self.tray.showMessage("Hearth", f"{ROOMS[rid][0]}有新消息")

    def quit(self):
        if any(page.sending for page in self.pages.values()) and not confirmation(
                self, "退出客户端", "有消息或文件正在发送。退出不会撤销已提交的内容。仍要退出？"):
            return
        self._quitting = True
        self.close()
        QApplication.instance().quit()

    def closeEvent(self, event):
        self.settings.setValue("window/geometry", self.saveGeometry())
        self.settings.sync()
        if not self._quitting and self.tray and self.keep_running.isChecked():
            self.hide()
            event.ignore()
            return
        if (not self._quitting and any(page.sending for page in self.pages.values())
                and not confirmation(self, "退出客户端", "有请求正在发送。退出不会撤销已提交的内容。仍要退出？")):
            event.ignore()
            return
        if self.tray:
            self.tray.hide()
        for page in self.pages.values():
            page.client.stop()
        event.accept()
