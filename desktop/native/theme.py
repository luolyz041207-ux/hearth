"""Native styling and motion, following the room's web look: dark panels, member colours, soft motion."""

import os
import re
from pathlib import Path

from PySide6.QtCore import (QAbstractAnimation, QEasingCurve, QEvent, QObject, QPoint, QPropertyAnimation, QSettings,
                            QTimer, QVariantAnimation, Qt, Signal)
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QFrame, QGraphicsDropShadowEffect, QGraphicsOpacityEffect, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget


def combo_arrow_path():
    """Draw the combo-box chevron once into the asset cache; stylesheets need a real file.
    The chevron fills the canvas edge-to-edge: stylesheet scaling uses the whole canvas,
    so padding inside the image would shrink the visible mark to a speck."""
    directory = Path(os.environ.get("LOCALAPPDATA") or ".") / "Hearth" / "cache"
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / "combo-down-v2.png"
    if not target.exists():
        scale = 4
        image = QPixmap(12 * scale, 12 * scale)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor("#9a9ca5"))
        pen.setWidthF(1.7 * scale)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        path = QPainterPath()
        path.moveTo(1.8 * scale, 3.2 * scale)
        path.lineTo(6 * scale, 7.6 * scale)
        path.lineTo(10.2 * scale, 3.2 * scale)
        painter.drawPath(path)
        painter.end()
        small = image.scaled(12, 12, Qt.AspectRatioMode.IgnoreAspectRatio,
                             Qt.TransformationMode.SmoothTransformation)
        small.save(str(target))
    return str(target).replace("\\", "/")

STYLE = """
QWidget { color: #eceae5; }
QMainWindow { background: #131418; }
QWidget#page, QWidget#timeline { background: #131418; }
QScrollArea { background: #131418; border: 0; }
QScrollArea > QWidget > QWidget { background: #131418; }
QFrame#sidebar { background: #17181c; border-right: 1px solid #262930; }
QFrame#header { background: #131418; border-bottom: 1px solid #262930; }
QFrame#ownerPanel { border-top: 1px solid #262930; }
QLabel#brand { font-size: 16px; font-weight: 650; }
QLabel#title { font-size: 16px; font-weight: 620; }
QLabel#section { color: #6c6f78; font-size: 12px; padding: 12px 10px 4px 10px; }
QLabel#subtle, QLabel[muted="true"] { color: #9a9ca5; font-size: 12px; }
QLabel#date { color: #6c6f78; font-size: 12px; padding: 6px 0 2px 0; }
QLabel#metaBadge { color: #9a9ca5; background: #1d1e23; border: 1px solid #2c2f38; border-radius: 6px;
    padding: 0 6px; font-size: 11px; }
QLabel#metaOk { color: #7fb98a; background: #1a241c; border: 1px solid #2c4531; border-radius: 6px;
    padding: 0 6px; font-size: 11px; }
QWidget#drawerDimmer { background: rgba(8, 9, 12, 150); }
QFrame#filesDrawer { background: #17181c; border-left: 1px solid #2c2f38; }
QFrame#filesDrawer QLabel#title { font-size: 15px; font-weight: 600; padding: 4px 2px; }
QPushButton#drawerClose { background: transparent; border: none; color: #9a9ca5; font-size: 18px;
    padding: 2px 8px; }
QPushButton#drawerClose:hover { color: #e8e8ec; background: #26272e; border-radius: 6px; }
QLabel#metaMiss { color: #c98a7f; background: #261c1a; border: 1px solid #45302c; border-radius: 6px;
    padding: 0 6px; font-size: 11px; }
QLabel#systemNote { color: #9a9ca5; background: #1a1b20; border: 1px dashed #2c2f38; border-radius: 12px;
    padding: 8px 12px; font-size: 12px; }
QLabel#roundState { color: #9a9ca5; font-size: 12px; padding: 0 2px; }
QLabel#chatImage { background: #23252b; border: 1px solid #3a3e4a; border-radius: 12px; }
QLabel#ownerBadge { background: qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 #f3c45a,stop:1 #d99a1f);
    color: #2a1d05; font-weight: 650; border-radius: 10px; }
QLabel#error { color: #ffaaa3; font-size: 12px; }
QLabel#notice { color: #ffd291; }
QFrame#banner { background: #2c2418; border: 1px solid #5f4d33; border-radius: 10px; }
QLineEdit#search { background: #1d1e23; border: 1px solid #2c2f38; border-radius: 10px; padding: 4px 10px;
    min-height: 26px; }
QLineEdit#search:focus { border-color: #5b8cff; }
QFrame#composer { background: #1d1e23; border: 1px solid #2f323b; border-radius: 16px; }
QFrame#composer[focused="true"] { border: 1px solid #5b8cff; }
QPlainTextEdit#messageInput { background: transparent; border: 0; padding: 4px 2px;
    selection-background-color: #3459a1; }
QListWidget#roster { background: transparent; border: none; outline: 0; }
QListWidget#roster::item { border-radius: 10px; }
QListWidget#roster::item:hover, QListWidget#roster::item:selected { background: #20232a; }
QPushButton { background: #23252b; border: 1px solid #2f323b; border-radius: 9px; padding: 6px 12px; }
QPushButton:hover { background: #2a2d36; border-color: #3c4150; }
QPushButton:pressed { background: #1f2127; }
QPushButton:focus { border-color: #5b8cff; }
QPushButton:disabled { color: #6c6f78; background: #1b1c21; border-color: #24262c; }
QPushButton#room { background: transparent; border: 1px solid transparent; border-left: 3px solid transparent;
    border-radius: 12px; padding: 0; text-align: left; }
QPushButton#room:hover { background: #1d1e23; }
QPushButton#room:checked { background: #242730; border-color: #2f3440; border-left: 3px solid #3d7bff; }
QPushButton#filesButton { background: #1d1e23; border: 1px solid #2c2f38; border-radius: 10px; padding: 0 12px; }
QPushButton#filesButton:hover { border-color: #4a5470; }
QPushButton#filesButton:disabled { color: #6c6f78; }
QPushButton#send { background: qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 #4a86ff,stop:1 #2f63da);
    border: 0; border-radius: 12px; padding: 0; }
QPushButton#send:hover { background: qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 #5b93ff,stop:1 #3a70e6); }
QPushButton#send:disabled { background: #272a33; border: 0; }
QPushButton#attachButton, QPushButton#mentionButton { background: #23252b; border: 1px solid #2f323b;
    border-radius: 10px; padding: 0; color: #9a9ca5; font-size: 15px; }
QPushButton#attachButton { color: #f0a24f; font-size: 18px; padding-bottom: 2px; }
QPushButton#attachButton:hover, QPushButton#mentionButton:hover { background: #2a2d36; border-color: #4a5470; }
QPushButton#attachButton:disabled, QPushButton#mentionButton:disabled { color: #6c6f78; background: #1b1c21; }
QPushButton#messageAttachment { text-align: left; background: #1f2127; border: 1px solid #2f323b;
    border-radius: 10px; padding: 6px 10px; }
QPushButton#messageAttachment:hover { border-color: #4a5470; }
QPushButton#quiet { background: transparent; border: 0; color: #8fb4ff; padding: 4px 8px; }
QPushButton#quiet:hover { background: #20232b; color: #b5ccff; }
QPushButton#quiet:disabled { color: #6c6f78; }
QPushButton#jump { background: #23252b; border: 1px solid #353842; border-radius: 13px; padding: 6px 14px;
    color: #eceae5; font-size: 12.5px; }
QPushButton#jump:hover { background: #2a2d36; border-color: #4a5470; }
QComboBox#replyMode { background: #23252b; border: 1px solid #2f323b; border-radius: 9px; padding: 3px 10px;
    min-height: 26px; font-size: 12px; }
QComboBox#replyMode:hover { border-color: #3c4150; }
QComboBox#replyMode::drop-down { border: 0; width: 20px; }
QComboBox#replyMode::down-arrow { image: url(@COMBO_ARROW@); width: 11px; height: 11px; }
QComboBox QAbstractItemView { background: #242731; border: 1px solid #3c4150; selection-background-color: #33476b; }
QTabWidget::pane { border: 1px solid #2c2f38; border-radius: 8px; background: #1a1b20; }
QTabBar::tab { background: #23252b; color: #9a9ca5; padding: 6px 14px; border: 1px solid #2c2f38;
    border-bottom: 0; border-top-left-radius: 8px; border-top-right-radius: 8px; }
QTabBar::tab:selected { background: #1a1b20; color: #eceae5; }
QTabBar::tab:hover { color: #eceae5; }
QTreeWidget { background: #17181c; border: 0; color: #eceae5; alternate-background-color: #1a1b20; }
QTreeWidget::item { padding: 3px 2px; }
QTreeWidget::item:selected { background: #33476b; }
QTreeWidget::item:hover { background: #23252b; }
QHeaderView::section { background: #1d1e23; color: #9a9ca5; border: 0; border-bottom: 1px solid #2c2f38;
    padding: 5px 6px; }
QSpinBox { background: #23252b; border: 1px solid #2f323b; border-radius: 9px; padding: 2px 6px; min-height: 26px; }
QCheckBox { color: #9a9ca5; spacing: 6px; }
QFrame#mentionPopup { background: #1d1e23; border: 1px solid #3a3e4a; border-radius: 12px; }
QPushButton#mentionItem { background: transparent; border: 0; border-radius: 8px; text-align: left;
    padding: 6px 10px; color: #eceae5; }
QPushButton#mentionItem:hover, QPushButton#mentionItem[selected="true"] { background: #242732; color: #f0c87a; }
QMenu { background: #242731; border: 1px solid #3c4150; border-radius: 8px; padding: 4px; }
QMenu::item { padding: 6px 18px; border-radius: 6px; }
QMenu::item:selected { background: #33476b; }
QLineEdit, QPlainTextEdit { background: #202127; border: 1px solid #2f323b; border-radius: 9px; padding: 5px;
    selection-background-color: #3459a1; }
QLineEdit:focus, QPlainTextEdit:focus { border-color: #5b8cff; }
QLineEdit:disabled, QPlainTextEdit:disabled { color: #6c6f78; }
QScrollBar:vertical { background: transparent; width: 10px; margin: 2px 2px 2px 0; }
QScrollBar::handle:vertical { background: #3a3d47; border-radius: 4px; min-height: 30px; }
QScrollBar::handle:vertical:hover { background: #4a4e5a; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QDialog, QMessageBox { background: #1a1b20; color: #eceae5; }
QToolTip { background: #23252b; color: #eceae5; border: 1px solid #353842; padding: 4px 8px; }
"""

COLORS = {
    "千问": ("#e1f5ff", "#b3dcfa", "#9ac7e6", "#152536"),
    "团子": ("#254983", "#14274d", "#46669c", "#f1f6ff"),
    "阿茶": ("#c5f3ce", "#8bd6aa", "#71b897", "#162d24"),
    "Devin": ("#ffffff", "#e6eaf1", "#d0d7e4", "#222734"),
    "Claude": ("#ffd4ad", "#f9a46d", "#df8857", "#352014"),
    "米粒": ("#aae9ff", "#f9cfeb", "#9ebbef", "#231b33"),
    "小满": ("#fff0af", "#eec265", "#cea04b", "#34230e"),
    "dola": ("#161822", "#0b0c10", "#4a4e59", "#f0f1f5"),
}


def glyph(name):
    image = QPixmap(48, 48)
    image.setDevicePixelRatio(2)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(QColor("#ffffff" if name == "send" else "#9a9ca5"))
    pen.setWidthF(1.8)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    path = QPainterPath()
    if name == "search":
        path.addEllipse(4.5, 4.5, 13, 13)
        path.moveTo(16, 16)
        path.lineTo(20, 20)
    elif name == "files":
        path.moveTo(4, 7)
        path.lineTo(10, 7)
        path.lineTo(12, 9)
        path.lineTo(20, 9)
        path.lineTo(20, 18)
        path.lineTo(4, 18)
        path.closeSubpath()
    else:
        path.moveTo(5, 12)
        path.lineTo(18, 12)
        path.moveTo(12, 6)
        path.lineTo(18, 12)
        path.lineTo(12, 18)
    painter.drawPath(path)
    painter.end()
    return QIcon(image)


def label(text="", *, muted=False, wrap=False):
    widget = QLabel(str(text))
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setWordWrap(wrap)
    if muted:
        widget.setProperty("muted", True)
    return widget


class ElidedLabel(QLabel):
    """Single-line label that ellipsises with '…' instead of clipping mid-character."""

    def __init__(self, text=""):
        super().__init__(text)
        self._full = str(text)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def setFullText(self, text):
        self._full = str(text)
        self._elide()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._elide()

    def _elide(self):
        width = self.width() - 2
        if width < 24:
            return
        elided = self.fontMetrics().elidedText(self._full, Qt.TextElideMode.ElideRight, width)
        if elided != self.text():
            self.setText(elided)


def color(value, fallback="#535a70"):
    return value if isinstance(value, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", value) else fallback


def bubble_colors(author, mine, member_color):
    if mine:
        return "#4a86ff", "#2f63da", "transparent", "#ffffff"
    if author in COLORS:
        return COLORS[author]
    if member_color:
        shade = color(member_color)
        c = QColor(shade)
        ink = "#171819" if (0.299 * c.red() + 0.587 * c.green() + 0.114 * c.blue()) > 145 else "#ffffff"
        return shade, shade, shade, ink
    return "#24262d", "#202127", "#343743", "#e3e3e8"


class AvatarPool(QObject):
    changed = Signal(str)
    asset = re.compile(r"(?:/avatars)?/[a-zA-Z0-9_.-]+\.(?:png|jpe?g|webp|gif)", re.I)

    def __init__(self, client, parent):
        super().__init__(parent)
        self.client = client
        self.cache = {}
        self.loading = set()

    def fetch(self, path):
        if not self.asset.fullmatch(path) or path in self.cache or path in self.loading:
            return
        self.loading.add(path)

        def done(raw, error):
            self.loading.discard(path)
            if not error and len(raw) <= 1024 * 1024:
                image = QImage.fromData(raw)
                if not image.isNull():
                    self.cache[path] = image
                    self.changed.emit(path)

        self.client.request(path, done, binary=True)


class Avatar(QLabel):
    def __init__(self, member, pool, size=32, *, owner=False):
        super().__init__()
        name = member.get("name") or "?"
        self.mark = str(member.get("avatar") or name[0])
        self.pool = pool
        self.radius = max(3, round(size * 0.31))
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setFixedSize(size, size)
        if owner:
            self.setObjectName("ownerBadge")
            self.setStyleSheet(f"border-radius: {self.radius}px;")
        else:
            self.setStyleSheet(f"background: {color(member.get('color'))}; color: white; border-radius: {self.radius}px; font-weight: 650;")
        if self.mark.startswith("/"):
            self.setText(name[0])
            pool.changed.connect(self.refresh)
            pool.fetch(self.mark)
            self.refresh(self.mark)
        else:
            self.setText(self.mark[:3])

    def refresh(self, path):
        image = self.pool.cache.get(path)
        if path != self.mark or image is None:
            return
        ratio = self.devicePixelRatioF()
        side = int(self.width() * ratio)
        thumb = image.scaled(side, side, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                             Qt.TransformationMode.SmoothTransformation)
        pixmap = QPixmap(side, side)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        clip = QPainterPath()
        clip.addRoundedRect(0, 0, side, side, self.radius * ratio, self.radius * ratio)
        painter.setClipPath(clip)
        painter.drawImage((side - thumb.width()) // 2, 0, thumb)
        painter.end()
        pixmap.setDevicePixelRatio(ratio)
        self.setPixmap(pixmap)


def _settle(widget, effect):
    def clear():
        try:
            if widget.graphicsEffect() is effect:
                widget.setGraphicsEffect(None)
        except RuntimeError:
            pass

    QTimer.singleShot(0, clear)


def fade_in(widget, duration=220):
    effect = QGraphicsOpacityEffect(widget)
    effect.setOpacity(0.0)
    widget.setGraphicsEffect(effect)
    animation = QPropertyAnimation(effect, b"opacity", widget)
    animation.setDuration(duration)
    animation.setStartValue(0.0)
    animation.setEndValue(1.0)
    animation.setEasingCurve(QEasingCurve.Type.OutCubic)
    animation.finished.connect(lambda: _settle(widget, effect))
    animation.start(QAbstractAnimation.DeletionPolicy.DeleteWhenStopped)
    return animation


def rise_in(widget, distance=5, duration=200):
    """New message: fade in while easing up. Emphasized-decelerate curve (Material
    motion guidance): purposeful, brief, no gratuitous bounce."""
    fade_in(widget, duration)
    layout = widget.layout()
    if layout is None:
        return
    shift = QVariantAnimation(widget)
    shift.setDuration(duration)
    shift.setStartValue(float(distance))
    shift.setEndValue(0.0)
    shift.setEasingCurve(QEasingCurve(QEasingCurve.Type.OutCubic))
    shift.valueChanged.connect(lambda value: layout.setContentsMargins(0, round(value), 0, 0))
    shift.finished.connect(lambda: layout.setContentsMargins(0, 0, 0, 0))
    shift.start(QAbstractAnimation.DeletionPolicy.DeleteWhenStopped)
    return shift


def fade_window(widget, duration=200):
    widget.setWindowOpacity(0.0)
    animation = QPropertyAnimation(widget, b"windowOpacity", widget)
    animation.setDuration(duration)
    animation.setStartValue(0.0)
    animation.setEndValue(1.0)
    animation.setEasingCurve(QEasingCurve.Type.OutCubic)
    animation.start(QAbstractAnimation.DeletionPolicy.DeleteWhenStopped)
    return animation


def pulse_label(widget, on):
    """Gentle breathing for a status line while a seat is still working."""
    animation = getattr(widget, "_pulse", None)
    if on and animation is None:
        effect = QGraphicsOpacityEffect(widget)
        widget.setGraphicsEffect(effect)
        animation = QPropertyAnimation(effect, b"opacity", widget)
        animation.setDuration(1200)
        animation.setKeyValueAt(0.0, 1.0)
        animation.setKeyValueAt(0.5, 0.45)
        animation.setKeyValueAt(1.0, 1.0)
        animation.setLoopCount(-1)
        animation.start()
        widget._pulse = animation
    elif not on and animation is not None:
        animation.stop()
        animation.deleteLater()
        widget._pulse = None
        widget.setGraphicsEffect(None)


class Typing(QLabel):
    """Waiting line with a slowly cycling ellipsis."""

    def __init__(self):
        super().__init__()
        self.setObjectName("subtle")
        self.setWordWrap(True)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.base = ""
        self.frames = 0
        self.timer = QTimer(self)
        self.timer.setInterval(420)
        self.timer.timeout.connect(self._tick)
        self.hide()

    def set_base(self, text):
        self.base = text
        self.frames = 0
        self.setVisible(bool(text))
        if text:
            self.timer.start()
        else:
            self.timer.stop()
        self._tick()

    def _tick(self):
        self.frames = (self.frames + 1) % 4
        self.setText(self.base + " ·" * self.frames if self.base else "")


_motion_cache = None


def reduced_motion():
    """Windows "show animations" setting (accessibility). Mirrors the web
    prefers-reduced-motion media query: when off, non-essential motion is skipped."""
    global _motion_cache
    if _motion_cache is None:
        value = QSettings(r"HKEY_CURRENT_USER\Control Panel\Desktop\WindowMetrics",
                          QSettings.Format.NativeFormat).value("MinAnimate", "1")
        _motion_cache = str(value) == "0"
    return _motion_cache


class HoverGlow(QObject):
    """Soft fade-in brightening on hover, painted as a translucent overlay child.
    Qt stylesheets apply hover states instantly, which reads as cheap next to
    QQ/Telegram/Discord where the highlight eases in ~120ms and out ~170ms.
    The overlay is transparent to mouse events, so interaction is untouched."""

    FADE_IN = 110
    FADE_OUT = 170

    def __init__(self, host, radius=8, alpha=15):
        super().__init__(host)
        self.host = host
        self.overlay = QWidget(host)
        self.overlay.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.overlay.setStyleSheet(
            f"background-color: rgba(255,255,255,{alpha}); border: none; border-radius: {radius}px;")
        self.effect = QGraphicsOpacityEffect(self.overlay)
        self.overlay.setGraphicsEffect(self.effect)
        self.effect.setOpacity(0.0)
        self.overlay.hide()
        self.animation = QPropertyAnimation(self.effect, b"opacity", self)
        self.animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.animation.finished.connect(self._settled)
        host.installEventFilter(self)
        self._sync()

    def _sync(self):
        try:
            self.overlay.setGeometry(0, 0, self.host.width(), self.host.height())
        except RuntimeError:
            pass

    def _fade(self, target, duration):
        self.animation.stop()
        if target > 0.0:
            self._sync()
            self.overlay.show()
            self.overlay.raise_()
        if reduced_motion() or duration <= 0:
            self.effect.setOpacity(float(target))
            self._settled()
            return
        self.animation.setStartValue(float(self.effect.opacity()))
        self.animation.setEndValue(float(target))
        self.animation.setDuration(int(duration * abs(target - self.effect.opacity())) or 30)
        self.animation.start()

    def _settled(self):
        try:
            if self.effect.opacity() <= 0.0 and self.animation.state() != QAbstractAnimation.State.Running:
                self.overlay.hide()
        except RuntimeError:
            pass

    def _leaving(self):
        try:
            if not self.host.underMouse():
                self._fade(0.0, self.FADE_OUT)
        except RuntimeError:
            pass

    def eventFilter(self, watched, event):
        try:
            if watched is not self.host:
                return False
            kind = event.type()
            if kind in (QEvent.Type.Resize, QEvent.Type.Show):
                self._sync()
            elif kind == QEvent.Type.Enter:
                self._fade(1.0, self.FADE_IN)
            elif kind == QEvent.Type.Leave:
                # Moving onto a child widget also fires Leave; settle state one turn later.
                QTimer.singleShot(0, self._leaving)
            elif kind == QEvent.Type.Hide:
                self.animation.stop()
                self.effect.setOpacity(0.0)
                self.overlay.hide()
        except RuntimeError:
            return False
        return False


def glow(widget, radius=8, alpha=15):
    """Attach a fading hover highlight; returns the keeper so callers may store it."""
    return HoverGlow(widget, radius, alpha)


class SilkCombo(QWidget):
    """QComboBox replacement with an animated popup. The native combo drop-down
    appears instantly with no transition, which reads as cheap; this one fades in
    while sliding a few pixels into place, like the menus in QQ/Telegram/Discord.
    Surface mirrors the bits of QComboBox the app uses: addItem, currentData,
    currentIndex, setCurrentIndex, setEnabled, currentIndexChanged."""

    currentIndexChanged = Signal(int)

    def __init__(self):
        super().__init__()
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.button = QPushButton()
        self.button.setObjectName("replyMode")
        self.button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.button.setStyleSheet(
            "QPushButton#replyMode { background: #23252b; border: 1px solid #2f323b; border-radius: 9px;"
            "    padding: 3px 10px; min-height: 26px; font-size: 12px; text-align: left; }"
            "QPushButton#replyMode:hover { border-color: #3c4150; }"
            "QPushButton#replyMode:disabled { color: #6c6f78; }")
        layout.addWidget(self.button)
        self.button.clicked.connect(self.toggle)
        self.items = []
        self.index = -1
        self.popup = None
        self._glow = glow(self.button, 9)

    def addItem(self, caption, value):
        self.items.append((caption, value))
        if self.index < 0:
            self.setCurrentIndex(0)

    def count(self):
        return len(self.items)

    def findData(self, value):
        for i, (_caption, data) in enumerate(self.items):
            if data == value:
                return i
        return -1

    def currentIndex(self):
        return self.index

    def currentData(self):
        return self.items[self.index][1] if 0 <= self.index < len(self.items) else None

    def setCurrentIndex(self, index):
        if not (0 <= index < len(self.items)) or index == self.index:
            return
        self.index = index
        self.button.setText(self.items[index][0] + "  ▾")
        self.currentIndexChanged.emit(index)

    def setEnabled(self, on):
        self.button.setEnabled(on)

    def isEnabled(self):
        return self.button.isEnabled()

    def toggle(self):
        if self.popup is not None:
            try:
                self.popup.close()
            except RuntimeError:
                pass
            self.popup = None
            return
        self._open()

    def _open(self):
        if not self.items:
            return
        popup = QWidget(None, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        popup.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        outer = QVBoxLayout(popup)
        outer.setContentsMargins(6, 6, 6, 8)
        panel = QFrame()
        panel.setObjectName("silkPanel")
        panel.setStyleSheet(
            "QFrame#silkPanel { background: #242731; border: 1px solid #3c4150; border-radius: 10px; }"
            "QPushButton#silkItem { background: transparent; border: 0; border-radius: 6px; color: #d7d9de;"
            "    padding: 5px 10px; text-align: left; font-size: 12px; min-height: 22px; }"
            "QPushButton#silkItem:hover { background: #33476b; }"
            "QPushButton#silkItem[current=\"true\"] { color: #8fb4ff; }")
        shadow = QGraphicsDropShadowEffect(popup)
        shadow.setBlurRadius(24)
        shadow.setOffset(0, 4)
        shadow.setColor(QColor(0, 0, 0, 120))
        panel.setGraphicsEffect(shadow)
        column = QVBoxLayout(panel)
        column.setContentsMargins(5, 5, 5, 5)
        column.setSpacing(1)
        width = max(self.button.width(), 96)
        for i, (caption, _value) in enumerate(self.items):
            mark = "✓  " if i == self.index else "    "
            entry = QPushButton(mark + caption)
            entry.setObjectName("silkItem")
            entry.setProperty("current", i == self.index)
            entry.setCursor(Qt.CursorShape.PointingHandCursor)
            entry.clicked.connect(lambda _c=False, pick=i: self._pick(pick))
            width = max(width, entry.fontMetrics().horizontalAdvance(mark + caption) + 34)
            column.addWidget(entry)
        outer.addWidget(panel)
        popup.setFixedWidth(width + 14)
        popup.adjustSize()
        origin = self.button.mapToGlobal(QPoint(0, 0))
        final = QPoint(origin.x(), origin.y() - popup.height() - 4)
        screen = self.button.screen()
        if screen is not None:
            available = screen.availableGeometry()
            final.setX(min(final.x(), available.right() - popup.width() - 4))
            if final.y() < available.top():
                final.setY(origin.y() + self.button.height() + 4)
        popup.move(final + QPoint(0, 6) if final.y() < origin.y() else final - QPoint(0, 6))
        popup.show()
        if reduced_motion():
            popup.move(final)
        else:
            animation = QPropertyAnimation(popup, b"pos", popup)
            animation.setDuration(140)
            animation.setStartValue(popup.pos())
            animation.setEndValue(final)
            animation.setEasingCurve(QEasingCurve.Type.OutCubic)
            animation.start(QAbstractAnimation.DeletionPolicy.DeleteWhenStopped)
            fade = QPropertyAnimation(popup, b"windowOpacity", popup)
            fade.setDuration(120)
            fade.setStartValue(0.0)
            fade.setEndValue(1.0)
            fade.setEasingCurve(QEasingCurve.Type.OutCubic)
            popup.setWindowOpacity(0.0)
            fade.start(QAbstractAnimation.DeletionPolicy.DeleteWhenStopped)
        self.popup = popup

    def _pick(self, index):
        self.setCurrentIndex(index)
        popup = self.popup
        self.popup = None
        if popup is not None:
            try:
                popup.close()
            except RuntimeError:
                pass
