"""暗色沉浸式图片查看器。

对照 Telegram/QQ 的习惯：滚轮以光标为锚缩放、拖动平移、双击在适应窗口和
实际大小之间切换、Esc 或点击空白处关闭。不用系统标题栏，整张图就是界面。
"""

from PySide6.QtCore import QEasingCurve, QPointF, QPropertyAnimation, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QLabel


class ImageViewer(QDialog):
    def __init__(self, parent, pixmap, name=""):
        super().__init__(parent, Qt.WindowType.FramelessWindowHint | Qt.WindowType.Dialog)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setModal(True)
        self.pixmap = pixmap
        self.name = name
        self.zoom = 1.0
        self.offset = QPointF(0, 0)
        self.drag_start = None
        self.fit_zoom = 1.0
        self.on_navigate = None
        self.hint_base = "滚轮缩放 · 拖动平移 · 双击 适应/原大 · ←/→ 切换 · Ctrl+S 保存 · Ctrl+C 复制 · Esc 关闭"
        self.hint = QLabel(self.hint_base, self)
        self.hint.setStyleSheet("color: rgba(255,255,255,150); font-size: 12px; padding: 6px 12px;"
                                "background: rgba(20,20,24,120); border-radius: 10px;")
        self.hint.adjustSize()
        screen = parent.geometry() if parent else None
        if screen:
            self.resize(int(screen.width() * 0.92), int(screen.height() * 0.92))
        else:
            self.resize(900, 700)
        self._fit()
        self.hint.move(16, self.height() - self.hint.height() - 14)
        self.hint.show()

    def _fit(self):
        if self.pixmap.isNull():
            return
        w = max(1, self.width() - 40)
        h = max(1, self.height() - 40)
        self.fit_zoom = min(w / self.pixmap.width(), h / self.pixmap.height(), 1.0)
        self.zoom = self.fit_zoom
        self.offset = QPointF(0, 0)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit()
        self.hint.move(16, self.height() - self.hint.height() - 14)

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.fillRect(self.rect(), QColor(10, 10, 14, 242))
        if self.pixmap.isNull():
            return
        cw, ch = self.width() / 2, self.height() / 2
        w = self.pixmap.width() * self.zoom
        h = self.pixmap.height() * self.zoom
        target = QRectF(cw - w / 2 + self.offset.x(), ch - h / 2 + self.offset.y(), w, h)
        painter.drawPixmap(target, self.pixmap, QRectF(self.pixmap.rect()))
        painter.end()

    def _zoom_text(self):
        return f"{round(self.zoom * 100)}%"

    def wheelEvent(self, event):
        if self.pixmap.isNull():
            return
        factor = 1.15 if event.angleDelta().y() > 0 else 1 / 1.15
        old = self.zoom
        self.zoom = max(0.05, min(self.zoom * factor, 12.0))
        if abs(self.zoom - old) < 1e-9:
            return
        # 以光标为锚：缩放前后光标下的图点不动
        pos = event.position()
        cw, ch = self.width() / 2, self.height() / 2
        ratio = self.zoom / old
        self.offset = QPointF(pos.x() - cw - (pos.x() - cw - self.offset.x()) * ratio,
                              pos.y() - ch - (pos.y() - ch - self.offset.y()) * ratio)
        self.hint.setText(f"{self.hint_base}    {self._zoom_text()}")
        self.hint.adjustSize()
        self.update()

    def _image_rect(self):
        if self.pixmap.isNull():
            return QRectF()
        cw, ch = self.width() / 2, self.height() / 2
        w = self.pixmap.width() * self.zoom
        h = self.pixmap.height() * self.zoom
        return QRectF(cw - w / 2 + self.offset.x(), ch - h / 2 + self.offset.y(), w, h)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            if not self._image_rect().contains(event.position()):
                self.accept()
                return
            self.drag_start = event.position() - self.offset
            self.setCursor(Qt.CursorShape.ClosedHandCursor)

    def mouseMoveEvent(self, event):
        if self.drag_start is not None:
            self.offset = event.position() - self.drag_start
            self.update()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.drag_start = None
            self.unsetCursor()

    def mouseDoubleClickEvent(self, event):
        if abs(self.zoom - self.fit_zoom) < 0.02:
            self.zoom = 1.0
        else:
            self.zoom = self.fit_zoom
        self.offset = QPointF(0, 0)
        self.update()

    def showEvent(self, event):
        super().showEvent(event)
        self.setWindowOpacity(0.0)
        self._fade = QPropertyAnimation(self, b"windowOpacity", self)
        self._fade.setDuration(160)
        self._fade.setStartValue(0.0)
        self._fade.setEndValue(1.0)
        self._fade.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._fade.start()

    def _save(self):
        if self.pixmap.isNull():
            return
        name = self.name or "image.png"
        path, _selected = QFileDialog.getSaveFileName(self, "保存图片", name, "图片 (*.png *.jpg *.webp)")
        if path:
            self.pixmap.save(path)

    def set_image(self, pixmap, name=""):
        self.pixmap = pixmap
        self.name = name
        self._fit()
        self.update()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.accept()
        elif event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right) and self.on_navigate:
            self.on_navigate(-1 if event.key() == Qt.Key.Key_Left else 1)
        elif event.key() == Qt.Key.Key_S and event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self._save()
        elif event.key() == Qt.Key.Key_C and event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            if not self.pixmap.isNull():
                QApplication.clipboard().setPixmap(self.pixmap)
        else:
            super().keyPressEvent(event)
