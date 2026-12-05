"""File handling via the room API, without opening or migrating room data."""

import base64
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QIODevice, QSaveFile, Qt, Signal
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QFileDialog, QFrame, QHBoxLayout, QLineEdit,
                               QMessageBox, QPlainTextEdit, QTabWidget, QTreeWidget, QTreeWidgetItem, QVBoxLayout)

from room_api import FILE_ID, RequestError, file_route
from theme import label
from timeline import STATES, button

FILE_LIMIT = 5 * 1024 * 1024
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
TEXT_SUFFIXES = {".md", ".txt", ".json", ".csv"}
SUFFIXES = IMAGE_SUFFIXES | TEXT_SUFFIXES | {".pdf", ".docx", ".xlsx", ".pptx"}
FILE_FILTER = "文档 / 图片 (" + " ".join("*" + suffix for suffix in sorted(SUFFIXES)) + ")"


@dataclass
class Attachment:
    name: str
    data: bytes
    file_id: str = ""

    @classmethod
    def read(cls, path):
        path = Path(path)
        if (path.suffix.lower() not in SUFFIXES or len(path.name) > 160
                or path.name.startswith(".") or any(c in path.name for c in "\r\n\\")):
            raise ValueError(f"{path.name} 不是支持的文档或图片。")
        with path.open("rb") as handle:
            data = handle.read(FILE_LIMIT + 1)
        if not 0 < len(data) <= FILE_LIMIT:
            raise ValueError(f"{path.name} 为空或超过 5 MiB。")
        return cls(path.name, data)


def size_text(size):
    size = int(size or 0)
    if size >= 1024 * 1024:
        return f"{size / (1024 * 1024):.1f} MiB"
    return f"{size / 1024:.1f} KiB" if size >= 1024 else f"{size} B"


def confirmation(parent, title, text):
    prompt = QMessageBox(parent)
    prompt.setWindowTitle(title)
    prompt.setTextFormat(Qt.TextFormat.PlainText)
    prompt.setText(text)
    prompt.setIcon(QMessageBox.Icon.Question)
    prompt.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
    prompt.setDefaultButton(QMessageBox.StandardButton.No)
    return prompt.exec() == QMessageBox.StandardButton.Yes


def show_error(error):
    return (f"{error} · 结果未确认，请先在当前房间核对，不会自动重发。"
            if getattr(error, "uncertain", False) else str(error))


def upload(client, attachment, done, *, category="document", summary="", replaces=""):
    if category == "memory" and (Path(attachment.name).suffix.lower() not in TEXT_SUFFIXES
                                 or len(attachment.data) > 256 * 1024):
        done(None, RequestError("成员记忆只接受不超过 256 KiB 的 Markdown、TXT、JSON 或 CSV。"))
        return
    # Both deployed room APIs use these legacy wire names; the room ID pins the destination.
    body = {"from": client.info.get("owner"), "name": attachment.name, "category": category, "summary": summary,
            "scope": "family", "family_only": True, "redacted": True,
            "content_base64": base64.b64encode(attachment.data).decode("ascii")}
    if replaces:
        body["replaces"] = replaces

    def received(response, error):
        if error:
            done(None, error)
            return
        info = response.get("file") or {}
        file_id = info.get("id")
        if not isinstance(file_id, str) or not FILE_ID.fullmatch(file_id):
            done(None, RequestError("服务器未返回有效的文件编号", uncertain=True))
            return
        attachment.file_id = file_id
        done(info, None)

    client.request("/api/files", received, body=body)


class FilePreview(QDialog):
    def __init__(self, parent, client, info):
        super().__init__(parent)
        self.client = client
        self.info = dict(info)
        self.closed = False
        self.finished.connect(self._closed)
        self.setWindowTitle("群文件预览")
        self.resize(620, 490)
        layout = QVBoxLayout(self)
        self.title = label(wrap=True)
        self.title.setObjectName("title")
        layout.addWidget(self.title)
        self.note = label("正在读取…", muted=True, wrap=True)
        layout.addWidget(self.note)
        self.image = label()
        self.image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image.hide()
        layout.addWidget(self.image, 1)
        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        self.text.hide()
        layout.addWidget(self.text, 1)
        layout.addStretch()
        actions = QHBoxLayout()
        actions.addStretch()
        actions.addWidget(button("下载原文件", self._download, ""))
        actions.addWidget(button("关闭", self.reject, ""))
        layout.addLayout(actions)
        self._title()
        try:
            client.request(file_route(info.get("id"), "preview"), self._preview)
        except ValueError as error:
            self.note.setText(str(error))

    def _closed(self, _result):
        self.closed = True

    def _title(self):
        self.title.setText(self.info.get("name") or "群文件")

    def _preview(self, result, error):
        if self.closed:
            return
        if error:
            self.note.setText(show_error(error))
            return
        self.info.update(result.get("file") or {})
        self._title()
        self.note.setText(f"{self.info.get('author') or ''} · {size_text(self.info.get('size'))}")
        if isinstance(result.get("text"), str):
            self.text.setPlainText(result["text"])
            self.text.show()
            if result.get("truncated"):
                self.note.setText("预览已截断，下载可获取完整文件。")
        elif Path(self.info.get("name") or "").suffix.lower() in IMAGE_SUFFIXES:
            self.client.request(file_route(self.info["id"], "view"), self._image, binary=True)
        else:
            self.note.setText("此格式请下载后用本机对应程序打开。")

    def _image(self, raw, error):
        if self.closed:
            return
        image = QImage.fromData(raw) if not error and len(raw) <= FILE_LIMIT else QImage()
        if image.isNull():
            self.note.setText(show_error(error) if error else "无法读取图片预览，可下载原文件。")
            return
        self.image.setPixmap(QPixmap.fromImage(image.scaled(570, 390, Qt.AspectRatioMode.KeepAspectRatio,
                                                           Qt.TransformationMode.SmoothTransformation)))
        self.image.show()

    def _download(self):
        try:
            route = file_route(self.info.get("id"), "download")
        except ValueError as error:
            self.note.setText(str(error))
            return
        name = Path(self.info.get("name") or "hearth-file").name
        path, _ = QFileDialog.getSaveFileName(self, "保存群文件", name)
        if not path:
            return

        def save(raw, error):
            if self.closed:
                return
            if error:
                self.note.setText(show_error(error))
                return
            target = QSaveFile(path)
            if (not target.open(QIODevice.OpenModeFlag.WriteOnly)
                    or target.write(raw) != len(raw) or not target.commit()):
                self.note.setText("保存失败：" + target.errorString())
                return
            self.note.setText("已保存到 " + path)

        self.client.request(route, save, binary=True)


class UploadDialog(QDialog):
    def __init__(self, parent, client, scope, replaceable):
        super().__init__(parent)
        self.client = client
        self.attachment = None
        self.busy = False
        self.setWindowTitle("上传到" + scope + "群文件")
        self.resize(490, 320)
        form = QVBoxLayout(self)
        self.pick = button("选择文档或图片 · 最大 5 MiB", self._pick, "")
        form.addWidget(self.pick)
        self.category = QComboBox()
        self.category.addItem("普通文件", "document")
        self.category.addItem(scope + "记忆", "memory")
        form.addWidget(self.category)
        self.summary = QLineEdit()
        self.summary.setMaxLength(300)
        self.summary.setPlaceholderText("一句话说明（可选）")
        form.addWidget(self.summary)
        self.replace = QComboBox()
        self.replace.addItem("新建文件，不替换", "")
        for file in replaceable:
            self.replace.addItem(str(file.get("name") or ""), file["id"])
        form.addWidget(self.replace)
        self.scope = QCheckBox(f"仅含{scope}资料，不混入其他房间的内容")
        self.redacted = QCheckBox("已检查并去掉密码、密钥和登录凭据")
        form.addWidget(self.scope)
        form.addWidget(self.redacted)
        self.note = label(wrap=True, muted=True)
        form.addWidget(self.note)
        row = QHBoxLayout()
        row.addStretch()
        self.submit = button("上传", self._submit, "send")
        row.addWidget(self.submit)
        self.cancel = button("取消", self.reject, "")
        row.addWidget(self.cancel)
        form.addLayout(row)
        self.redacted.toggled.connect(self._update)
        self.scope.toggled.connect(self._update)
        self._update()

    def _pick(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择群文件", "", FILE_FILTER)
        if not path:
            return
        self.scope.setChecked(False)
        self.redacted.setChecked(False)
        self.attachment = None
        try:
            self.attachment = Attachment.read(path)
            self.pick.setText(f"{self.attachment.name} · {size_text(len(self.attachment.data))}")
            self.note.clear()
        except (OSError, ValueError) as error:
            self.pick.setText("重新选择文件")
            self.note.setText(str(error))
        self._update()

    def _update(self):
        self.submit.setEnabled(bool(self.attachment and not self.busy and self.redacted.isChecked()
                                    and self.scope.isChecked()))
        for widget in (self.pick, self.category, self.summary, self.replace, self.scope, self.redacted, self.cancel):
            widget.setEnabled(not self.busy)

    def reject(self):
        if not self.busy:
            super().reject()

    def _submit(self):
        if not self.submit.isEnabled():
            return
        if self.replace.currentData() and not confirmation(self, "更新群文件", "旧版会从当前列表隐藏，历史引用仍可访问。继续？"):
            return
        self.busy = True
        self._update()
        self.note.setText("正在上传…")
        upload(self.client, self.attachment, self._done, category=self.category.currentData(),
               summary=self.summary.text().strip(), replaces=self.replace.currentData())

    def _done(self, _info, error):
        self.busy = False
        self._update()
        if error:
            self.note.setText(show_error(error))
        else:
            self.accept()


class RoomFiles(QFrame):
    changed = Signal()
    dismissed = Signal()

    def __init__(self, parent, client, scope):
        super().__init__(parent)
        self.client, self.scope = client, scope
        self.owner = client.info.get("owner")
        self.items = []
        self.closed = False
        self.setObjectName("filesDrawer")
        layout = QVBoxLayout(self)
        head = QHBoxLayout()
        title = label(scope + "群文件 · 仅当前房间可见")
        title.setObjectName("title")
        head.addWidget(title)
        head.addStretch()
        closer = button("×", self.dismiss, "drawerClose")
        head.addWidget(closer)
        layout.addLayout(head)
        tabs = QTabWidget()
        self.files = QTreeWidget()
        self.files.setHeaderLabels(["文件", "分类", "上传者", "大小"])
        self.files.setRootIsDecorated(False)
        self.files.setColumnWidth(0, 370)
        self.files.itemDoubleClicked.connect(lambda *_: self._preview())
        tabs.addTab(self.files, "当前文件")
        self.roster = QTreeWidget()
        self.roster.setHeaderLabels(["成员", "记忆", "状态", "说明"])
        self.roster.setRootIsDecorated(False)
        self.roster.itemDoubleClicked.connect(self._memory)
        tabs.addTab(self.roster, "成员记忆")
        layout.addWidget(tabs, 1)
        self.note = label(muted=True, wrap=True)
        layout.addWidget(self.note)
        actions = QHBoxLayout()
        actions.addWidget(button("上传文件", self._upload, ""))
        actions.addWidget(button("预览 / 下载", self._preview, ""))
        actions.addWidget(button("归档", self._archive))
        actions.addStretch()
        actions.addWidget(button("征集记忆", self._collect))
        if client.endpoint.room_id == "family":
            actions.addWidget(button("整理今日记忆", self._daily))
        actions.addWidget(button("刷新", self.refresh))
        layout.addLayout(actions)
        self.refresh()

    def dismiss(self, *_args):
        if self.closed:
            return
        self.closed = True
        self.dismissed.emit()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.dismiss()
        else:
            super().keyPressEvent(event)

    def refresh(self):
        self.client.request("/api/files", self._listed)

    def _listed(self, result, error):
        if self.closed:
            return
        if error:
            self.note.setText(show_error(error))
            return
        self.items = result.get("files") or []
        self.files.clear()
        for file in self.items:
            item = QTreeWidgetItem([str(file.get("name") or ""),
                                    "成员记忆" if file.get("category") == "memory" else "文件",
                                    str(file.get("author") or ""), size_text(file.get("size"))])
            item.setData(0, Qt.ItemDataRole.UserRole, file)
            item.setToolTip(0, str(file.get("summary") or file.get("name") or ""))
            self.files.addTopLevelItem(item)
        self.roster.clear()
        for member in result.get("members") or []:
            state = member.get("state")
            status = {"submitted": "已提交", "not-submitted": "未提交"}.get(state, STATES.get(state, state))
            item = QTreeWidgetItem([member["name"], str(member.get("memory_count") or 0),
                                    str(status or ""), str(member.get("detail") or "")])
            item.setData(0, Qt.ItemDataRole.UserRole, member.get("latest_file"))
            self.roster.addTopLevelItem(item)
        self.note.setText(f"{len(self.items)} 个当前文件 · 双击查看")

    def _selected(self):
        item = self.files.currentItem()
        return item.data(0, Qt.ItemDataRole.UserRole) if item else None

    def _preview(self):
        info = self._selected()
        if info:
            self._open_preview(info)
        else:
            self.note.setText("先选择一个文件。")

    def _open_preview(self, info):
        dialog = FilePreview(self, self.client, info)
        dialog.exec()
        dialog.deleteLater()

    def _memory(self, item, _column):
        if info := item.data(0, Qt.ItemDataRole.UserRole):
            self._open_preview(info)

    def _upload(self):
        replaceable = [file for file in self.items if file.get("author") == self.owner and not file.get("pinned")]
        dialog = UploadDialog(self, self.client, self.scope, replaceable)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.changed.emit()
            self.refresh()
        dialog.deleteLater()

    def _archive(self):
        info = self._selected()
        if not info or info.get("author") != self.owner or info.get("pinned"):
            self.note.setText("只能归档你自己上传且未置顶的文件。")
            return
        if confirmation(self, "归档群文件", f"归档「{info['name']}」？文件原件和历史引用仍会保留。"):
            self.client.request("/api/files/manage", self._mutated, body={
                "action": "archive", "file_id": info["id"], "from": self.owner})

    def _collect(self):
        if confirmation(self, "征集记忆", f"向{self.scope}房全员征集记忆？结果将存入当前房间群文件。"):
            self.client.request("/api/files/collect", self._mutated, body={})

    def _daily(self):
        if confirmation(self, "整理今日记忆", "现在请家庭房成员整理今日记录并同步自己的客户端？"):
            self.client.request("/api/memory/daily", self._mutated, body={})

    def _mutated(self, result, error):
        if self.closed:
            return
        if error:
            self.note.setText(show_error(error))
        else:
            self.changed.emit()
            self.refresh()
            if result.get("id"):
                self.note.setText(f"已发起 #{result['id']}，进度见聊天。")
