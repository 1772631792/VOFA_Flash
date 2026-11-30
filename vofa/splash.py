"""轻量启动画面：只依赖 PySide6，先于 numpy / pyqtgraph 显示。"""

from __future__ import annotations

from PySide6.QtCore import (
    QEasingCurve,
    QPropertyAnimation,
    QRectF,
    Qt,
    QTimer,
    Property,
)
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)

from . import __version__
from .settings import load_dark_setting


class _SplashMark(QWidget):
    """自绘的 V 标志：不套白色方块，直接融进启动卡片。"""

    def __init__(self, dark: bool, parent=None):
        super().__init__(parent)
        self.dark = bool(dark)
        self.setFixedSize(92, 92)

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self.rect()

        painter.setPen(Qt.PenStyle.NoPen)
        circle_color = (
            QColor(255, 255, 255, 22) if self.dark else QColor(10, 132, 232, 20)
        )
        painter.setBrush(circle_color)
        painter.drawEllipse(rect.adjusted(4, 4, 4, 4))

        w, h = rect.width(), rect.height()
        path = QPainterPath()
        path.moveTo(w * 0.22, h * 0.18)
        path.lineTo(w * 0.38, h * 0.18)
        path.lineTo(w * 0.50, h * 0.55)
        path.lineTo(w * 0.62, h * 0.18)
        path.lineTo(w * 0.78, h * 0.18)
        path.lineTo(w * 0.50, h * 0.86)
        path.closeSubpath()

        gradient = QLinearGradient(0, 0, 0, h)
        gradient.setColorAt(0.0, QColor("#8FD0FF"))
        gradient.setColorAt(0.55, QColor("#2D9BFF"))
        gradient.setColorAt(1.0, QColor("#0A72D8"))
        painter.fillPath(path, gradient)


class _LoadingBar(QWidget):
    """一条循环扫过的细进度条，用 QPropertyAnimation 驱动。"""

    def __init__(self, dark: bool, parent=None):
        super().__init__(parent)
        self.dark = bool(dark)
        self.setFixedHeight(4)
        self._phase = 0.0
        self._anim = QPropertyAnimation(self, b"loadingPhase")
        self._anim.setDuration(900)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.setLoopCount(-1)
        self._anim.setEasingCurve(QEasingCurve.InOutSine)

    def get_loadingPhase(self) -> float:  # noqa: N802
        return self._phase

    def set_loadingPhase(self, value: float) -> None:  # noqa: N802
        self._phase = float(value)
        self.update()

    loadingPhase = Property(float, get_loadingPhase, set_loadingPhase)

    def start(self) -> None:
        self._anim.start()

    def stop(self) -> None:
        self._anim.stop()

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(0, 0, self.width(), self.height())
        track = QPainterPath()
        track.addRoundedRect(rect, rect.height() / 2, rect.height() / 2)
        track_color = (
            QColor(255, 255, 255, 54) if self.dark else QColor("#DCEAF9")
        )
        painter.fillPath(track, track_color)

        width = max(28.0, self.width() * 0.32)
        travel = self.width() + width
        x = -width + self._phase * travel
        highlight = QRectF(x, 0, width, rect.height())
        gradient = QLinearGradient(highlight.left(), 0, highlight.right(), 0)
        gradient.setColorAt(0.0, QColor("#0A84E8"))
        gradient.setColorAt(0.5, QColor("#75C8FF"))
        gradient.setColorAt(1.0, QColor("#0A84E8"))
        pen = QPen()
        pen.setWidthF(0)
        painter.setPen(pen)
        painter.setBrush(gradient)
        path = QPainterPath()
        path.addRoundedRect(highlight, rect.height() / 2, rect.height() / 2)
        painter.drawPath(path)


class SplashScreen(QWidget):
    """毛玻璃圆角卡片：大号 V 标志 + 名称 + 版本 + 快速扫光。"""

    def __init__(self, version: str = __version__, dark: bool | None = None):
        super().__init__()
        self.dark = load_dark_setting() if dark is None else bool(dark)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedSize(420, 268)
        self.setWindowOpacity(0.0)

        shadow_host = QFrame(self)
        shadow_host.setObjectName("splashCard")
        shadow_host.setGeometry(14, 14, 392, 240)
        if self.dark:
            card_style = (
                "#splashCard {"
                " background: qlineargradient(x1:0, y1:0, x2:1, y2:1,"
                " stop:0 #22344C, stop:1 #16243A);"
                " border: 1px solid rgba(255,255,255,26);"
                " border-radius: 20px;"
                "}"
            )
            shadow_color = QColor(8, 18, 34, 90)
        else:
            card_style = (
                "#splashCard {"
                " background: qlineargradient(x1:0, y1:0, x2:1, y2:1,"
                " stop:0 #FFFFFF, stop:1 #F2F7FF);"
                " border: 1px solid #DCE7F5;"
                " border-radius: 20px;"
                "}"
            )
            shadow_color = QColor(20, 54, 96, 46)
        shadow_host.setStyleSheet(card_style)
        shadow = QGraphicsDropShadowEffect(shadow_host)
        shadow.setBlurRadius(32)
        shadow.setOffset(0, 8)
        shadow.setColor(shadow_color)
        shadow_host.setGraphicsEffect(shadow)

        lay = QVBoxLayout(shadow_host)
        lay.setContentsMargins(24, 18, 24, 20)
        lay.setSpacing(0)

        mark = _SplashMark(self.dark, shadow_host)
        lay.addWidget(mark, 0, Qt.AlignmentFlag.AlignHCenter)

        title = QLabel("VOFA+ Flash")
        title.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        title_font = QFont("Microsoft YaHei UI")
        title_font.setPointSize(21)
        title_font.setBold(True)
        title.setFont(title_font)
        title.setStyleSheet("color:#F3F8FF;" if self.dark else "color:#17324F;")
        lay.addSpacing(4)
        lay.addWidget(title)

        version_row = QHBoxLayout()
        version_row.setContentsMargins(0, 0, 0, 0)
        version_row.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        version_label = QLabel(f"v{version}")
        version_style = (
            "font-family:Consolas;font-size:12px;border-radius:9px;padding:2px 10px;"
        )
        version_label.setStyleSheet(
            version_style
            + (
                "color:#9CCBFF;background:rgba(120,190,255,28);"
                if self.dark
                else "color:#5C7189;background:rgba(10,132,232,12);"
            )
        )
        version_row.addWidget(version_label)
        lay.addLayout(version_row)
        lay.addSpacing(16)

        self._bar = _LoadingBar(self.dark, shadow_host)
        lay.addWidget(self._bar)

        screen = QApplication.primaryScreen()
        if screen is not None:
            center = screen.availableGeometry().center()
            self.move(center.x() - self.width() // 2, center.y() - self.height() // 2)

        self._fade_in = QPropertyAnimation(self, b"windowOpacity")
        self._fade_in.setDuration(180)
        self._fade_in.setStartValue(0.0)
        self._fade_in.setEndValue(1.0)
        self._fade_in.setEasingCurve(QEasingCurve.OutCubic)

        self._fade_out = QPropertyAnimation(self, b"windowOpacity")
        self._fade_out.setDuration(220)
        self._fade_out.setStartValue(1.0)
        self._fade_out.setEndValue(0.0)
        self._fade_out.setEasingCurve(QEasingCurve.InCubic)
        self._fade_out.finished.connect(self._on_fade_out_done)
        self._on_done = None
        self._drag_pos = None
        self._closing = False
        self._closed = False

    def start(self) -> None:
        self.show()
        self.raise_()
        QApplication.processEvents()
        self._fade_in.start()
        self._bar.start()

    def finish(self, window: QWidget | None = None, on_done=None) -> None:
        if self._closing:
            return
        self._closing = True
        self._on_done = on_done
        self._fade_in.stop()
        self._bar.stop()
        self._fade_out.stop()
        if window is not None:
            window.raise_()
            window.activateWindow()
        # 重模块导入后事件循环可能很忙，立刻隐藏，避免卡在启动画面
        self.hide()
        QTimer.singleShot(0, self._on_fade_out_done)

    def _on_fade_out_done(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.close()
        if self._on_done is not None:
            callback, self._on_done = self._on_done, None
            QTimer.singleShot(0, callback)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_pos = (
                event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            )
            event.accept()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._drag_pos is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_pos)
            event.accept()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        self._drag_pos = None
        super().mouseReleaseEvent(event)
